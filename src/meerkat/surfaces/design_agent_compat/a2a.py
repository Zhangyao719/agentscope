# -*- coding: utf-8 -*-
"""Design-agent compatible A2A 1.0 server."""

import hashlib
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Annotated, Any

from a2a.server.agent_execution import (
    AgentExecutor,
    RequestContext,
    SimpleRequestContextBuilder,
)
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import (
    DefaultServerCallContextBuilder,
    add_a2a_routes_to_fastapi,
    create_agent_card_routes,
    create_jsonrpc_routes,
)
from a2a.server.tasks import TaskStore, TaskUpdater
from a2a.types import (
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    AgentSkill,
    InvalidParamsError,
    ListTasksRequest,
    ListTasksResponse,
    Message,
    Part,
    Role,
    Task,
    TaskNotCancelableError,
    TaskState,
    TaskStatus,
)
from a2a.types.a2a_pb2 import Task as TaskProto
from fastapi import FastAPI
from google.protobuf.json_format import MessageToDict, ParseDict
from pydantic import Field, TypeAdapter
from starlette.requests import Request

from agentscope.app.message_bus import MessageBusKeys
from agentscope.event import (
    AgentEvent,
    ModelCallEndEvent,
    ModelCallStartEvent,
    ToolCallStartEvent,
)
from agentscope.message import UserMsg
from agentscope.types import ReplyFinishedReason

from meerkat.config import (
    AGENTSCOPE_USER_ID,
    ANONYMOUS_A2A_CALLER,
    MeerkatConfig,
)
from meerkat.surfaces.design_agent_compat.auth import verify_caller_token
from meerkat.surfaces.design_agent_compat.metadata import (
    ModelCall,
    PricedModelCallEvent,
    UsageSummary,
    progress_metadata,
    usage_metadata,
)
from meerkat.surfaces.design_agent_compat.store import (
    MeerkatStore,
    TaskRecord,
)
from meerkat.surfaces.design_agent_compat.locks import thread_lock
from meerkat.surfaces.design_agent_compat.runtime_mounting import mount_runtime
from meerkat.surfaces.design_agent_compat.threads import (
    apply_customizations,
    ensure_thread,
)

_EVENT_ADAPTER = TypeAdapter(
    Annotated[AgentEvent, Field(discriminator="type")],
)


class _CallerContextBuilder(DefaultServerCallContextBuilder):
    """Attach the authenticated caller to SDK request handlers."""

    def __init__(self, config: MeerkatConfig) -> None:
        self._config = config

    def build(self, request: Request) -> Any:
        """Attach the caller identity to the SDK request context."""
        context = super().build(request)
        if self._config.a2a_allow_anonymous:
            context.state["owner"] = ANONYMOUS_A2A_CALLER
        else:
            context.state["owner"] = verify_caller_token(
                request.headers.get("authorization"),
            )
        return context


def _thread_id(owner: str, context_id: str) -> str:
    """Derive a caller-scoped thread id from an A2A context."""
    value = f"{len(owner)}:{owner}{context_id}".encode("utf-8")
    return "a2a-" + hashlib.sha256(value).hexdigest()


class _MeerkatTaskStore(TaskStore):
    """Persist A2A task snapshots through MeerkatStore."""

    def __init__(self, path: Path) -> None:
        self._path = path

    async def save(self, task: Task, context: Any) -> None:
        """Persist one A2A task snapshot."""
        owner = context.state["owner"]
        thread_id = _thread_id(owner, task.context_id)
        store = MeerkatStore(self._path)
        try:
            await store.save_task(
                TaskRecord(
                    task_id=task.id,
                    thread_id=thread_id,
                    owner=owner,
                    status=TaskState.Name(task.status.state),
                    payload=MessageToDict(
                        task,
                        preserving_proto_field_name=False,
                    ),
                ),
            )
        finally:
            store.close()

    async def get(self, task_id: str, context: Any) -> Task | None:
        """Return one caller-owned A2A task."""
        store = MeerkatStore(self._path)
        try:
            record = await store.get_task(task_id, context.state["owner"])
        finally:
            store.close()
        if record is None:
            return None
        return ParseDict(record.payload, TaskProto())

    async def list(
        self,
        params: ListTasksRequest,
        context: Any,
    ) -> ListTasksResponse:
        """List caller-owned A2A tasks."""
        # shortcut: MeerkatStore has no list API yet; move this query there
        # once Task 5 needs the same listing.
        store = MeerkatStore(self._path)
        try:
            rows = store.list_tasks(context.state["owner"])
        finally:
            store.close()
        tasks = [ParseDict(row, TaskProto()) for row in rows]
        if params.context_id:
            tasks = [
                task for task in tasks if task.context_id == params.context_id
            ]
        if params.status:
            tasks = [
                task for task in tasks if task.status.state == params.status
            ]

        start = int(params.page_token or 0)
        end = (
            start + params.page_size if params.HasField("page_size") else None
        )
        page = tasks[start:end]
        next_page_token = (
            str(end) if end is not None and end < len(tasks) else ""
        )
        return ListTasksResponse(
            tasks=page,
            next_page_token=next_page_token,
            page_size=len(page),
            total_size=len(tasks),
        )

    async def delete(self, task_id: str, context: Any) -> None:
        """Delete one caller-owned A2A task."""
        # shortcut: A2A does not expose deletion; keep the SDK contract only.
        store = MeerkatStore(self._path)
        try:
            store.delete_task(task_id, context.state["owner"])
        finally:
            store.close()


class MeerkatA2AExecutor(AgentExecutor):
    """Run one design-agent A2A task and publish status metadata."""

    def __init__(
        self,
        config: MeerkatConfig,
        app: FastAPI,
    ) -> None:
        """Bind the compatibility config and AgentScope app."""
        self._config = config
        self._app = app

    def usage_metadata_from_events(
        self,
        events: Iterable[Any],
    ) -> dict[str, Any]:
        """Price model calls by matching start and end on reply_id."""
        model_names: dict[str, str] = {}
        calls: list[ModelCall] = []
        for event in events:
            if isinstance(event, ModelCallStartEvent):
                model_names[event.reply_id] = event.model_name
            elif isinstance(event, ModelCallEndEvent):
                model_name = model_names.get(event.reply_id)
                if model_name is None:
                    continue
                calls.append(
                    ModelCall.from_event(
                        PricedModelCallEvent(
                            reply_id=event.reply_id,
                            model_name=model_name,
                            input_tokens=event.input_tokens,
                            output_tokens=event.output_tokens,
                            cache_input_tokens=event.cache_input_tokens,
                            cache_creation_input_tokens=(
                                event.cache_creation_input_tokens
                            ),
                        ),
                    ),
                )
        return usage_metadata(
            UsageSummary(
                calls=tuple(calls),
                price_table_path=self._config.price_table_path,
                cny_per_usd=self._config.cny_per_usd,
            ),
        )

    def _metadata(
        self,
        state: str,
        started: float,
        events: Iterable[Any] = (),
        reply: Any = None,
        model_name: str | None = None,
    ) -> dict[str, Any]:
        events = tuple(events)
        tool = next(
            (
                event.tool_call_name
                for event in reversed(events)
                if isinstance(event, ToolCallStartEvent)
            ),
            "a2a",
        )
        usage = self.usage_metadata_from_events(events)
        if (
            not any(isinstance(event, ModelCallEndEvent) for event in events)
            and reply is not None
            and reply.usage is not None
        ):
            usage = usage_metadata(
                UsageSummary(
                    calls=(
                        ModelCall(
                            model_name=model_name or "",
                            input_tokens=reply.usage.input_tokens,
                            output_tokens=reply.usage.output_tokens,
                            cache_read_tokens=(reply.usage.cache_input_tokens),
                            cache_write_tokens=(
                                reply.usage.cache_creation_input_tokens
                            ),
                        ),
                    ),
                    price_table_path=self._config.price_table_path,
                    cny_per_usd=self._config.cny_per_usd,
                ),
            )
        return usage | progress_metadata(
            "a2a",
            tool,
            state,
            time.monotonic() - started,
        )

    async def _events_since(
        self,
        session_id: str,
        cursor: str | None,
    ) -> tuple[AgentEvent, ...]:
        """Read session events emitted after a cursor."""
        bus = getattr(self._app.state, "message_bus", None)
        if bus is None:
            return ()
        entries = await bus.log_read(
            MessageBusKeys.session_events(session_id),
            since=cursor,
            max_count=10_000,
        )
        return tuple(
            _EVENT_ADAPTER.validate_python(payload) for _, payload in entries
        )

    async def execute(
        self,
        context: RequestContext,
        event_queue: EventQueue,
    ) -> None:
        """Run one A2A task through AgentScope."""
        message = context.message
        if (
            message is None
            or message.role != Role.ROLE_USER
            or not message.parts
            or any(
                part.WhichOneof("content") != "text" for part in message.parts
            )
        ):
            raise InvalidParamsError(
                message="Only ROLE_USER text parts are accepted",
            )

        text = context.get_user_input()
        if not 1 <= len(text) <= 20_000:
            raise InvalidParamsError(
                message="Text length must be between 1 and 20000",
            )

        assert context.task_id is not None
        assert context.context_id is not None
        started = time.monotonic()
        owner = context.call_context.state["owner"]
        thread_id = _thread_id(owner, context.context_id)
        await event_queue.enqueue_event(
            Task(
                id=context.task_id,
                context_id=context.context_id,
                status=TaskStatus(state=TaskState.TASK_STATE_SUBMITTED),
            ),
        )
        updater = TaskUpdater(
            event_queue=event_queue,
            task_id=context.task_id,
            context_id=context.context_id,
        )
        await updater.update_status(
            TaskState.TASK_STATE_WORKING,
            metadata=self._metadata("running", started),
        )
        store = MeerkatStore(
            self._config.price_table_path.parent / "meerkat.sqlite",
        )
        try:
            async with thread_lock(
                self._config.price_table_path.parent,
                owner,
                thread_id,
            ):
                record = await ensure_thread(
                    self._app,
                    store,
                    thread_id,
                    owner,
                    create=True,
                )
                bus = getattr(self._app.state, "message_bus", None)
                before = (
                    await bus.log_read(
                        MessageBusKeys.session_events(record.session_id),
                        max_count=10_000,
                    )
                    if bus is not None
                    else []
                )
                cursor = before[-1][0] if before else None
                agent_id = await self._app.state.storage.list_agents(
                    AGENTSCOPE_USER_ID,
                )
                if len(agent_id) != 1:
                    raise RuntimeError("Meerkat requires one agent")
                await apply_customizations(
                    self._app,
                    self._config,
                    agent_id[0].id,
                    record.session_id,
                )
                await mount_runtime(
                    self._app,
                    self._config,
                    agent_id=agent_id[0].id,
                    session_id=record.session_id,
                )
                await self._app.state.chat_service.run(
                    user_id=AGENTSCOPE_USER_ID,
                    session_id=record.session_id,
                    agent_id=agent_id[0].id,
                    input_msg=UserMsg(
                        name=AGENTSCOPE_USER_ID,
                        content=text,
                    ),
                )
                events = await self._events_since(
                    record.session_id,
                    cursor,
                )
                session = await self._app.state.storage.get_session(
                    AGENTSCOPE_USER_ID,
                    agent_id[0].id,
                    record.session_id,
                )
                reply = (
                    await self._app.state.storage.get_message(
                        AGENTSCOPE_USER_ID,
                        record.session_id,
                        session.state.reply_id,
                    )
                    if session is not None
                    else None
                )
                model_name = (
                    getattr(
                        getattr(
                            session.config,
                            "chat_model_config",
                            None,
                        ),
                        "model",
                        None,
                    )
                    if session is not None
                    else None
                )
        finally:
            store.close()
        if (
            reply is None
            or reply.finished_reason
            not in (
                ReplyFinishedReason.COMPLETED,
                ReplyFinishedReason.LENGTH,
            )
        ):
            raise RuntimeError("AgentScope did not complete the reply")

        reply_text = reply.get_text_content()
        await updater.add_artifact(
            [Part(text=reply_text)],
            artifact_id=f"{context.task_id}-reply",
            last_chunk=True,
            metadata=self._metadata(
                "completed",
                started,
                events,
                reply,
                model_name,
            ),
        )
        await updater.update_status(
            TaskState.TASK_STATE_COMPLETED,
            message=Message(
                message_id=f"{context.task_id}-reply",
                role=Role.ROLE_AGENT,
                task_id=context.task_id,
                context_id=context.context_id,
                parts=[Part(text=reply_text)],
            ),
            metadata=self._metadata(
                "completed",
                started,
                events,
                reply,
                model_name,
            ),
        )

    async def cancel(
        self,
        context: RequestContext,
        event_queue: EventQueue,
    ) -> None:
        """Reject cancellation because AgentScope runs are not cancelable."""
        del context, event_queue
        raise TaskNotCancelableError


def _agent_card(config: MeerkatConfig) -> AgentCard:
    """Build the public design-agent compatible AgentCard."""
    card = AgentCard(
        name=config.a2a_name,
        description="AgentScope agent exposed by Meerkat",
        version=config.a2a_version,
        supported_interfaces=[
            AgentInterface(
                url=config.a2a_url,
                protocol_binding="JSONRPC",
                protocol_version="1.0",
            ),
        ],
        capabilities=AgentCapabilities(
            streaming=True,
            push_notifications=False,
        ),
        default_input_modes=["text/plain"],
        default_output_modes=["text/plain"],
        skills=[
            AgentSkill(
                id="chat",
                name="Chat",
                description="Send a text message to the agent",
                tags=["chat"],
            ),
        ],
    )
    if not config.a2a_allow_anonymous:
        card.security_schemes["bearer"].http_auth_security_scheme.scheme = (
            "bearer"
        )
        card.security_requirements.add().schemes["bearer"].SetInParent()
    return card


def install_a2a(app: FastAPI, config: MeerkatConfig) -> None:
    """Mount the public agent card and authenticated A2A JSON-RPC routes."""
    card = _agent_card(config)
    store = _MeerkatTaskStore(
        config.price_table_path.parent / "meerkat.sqlite",
    )
    context_builder = _CallerContextBuilder(config)
    handler = DefaultRequestHandler(
        agent_executor=MeerkatA2AExecutor(config, app),
        task_store=store,
        agent_card=card,
        request_context_builder=SimpleRequestContextBuilder(),
    )
    add_a2a_routes_to_fastapi(
        app,
        agent_card_routes=create_agent_card_routes(card),
        jsonrpc_routes=create_jsonrpc_routes(
            handler,
            rpc_url="/a2a",
            context_builder=context_builder,
        ),
    )
