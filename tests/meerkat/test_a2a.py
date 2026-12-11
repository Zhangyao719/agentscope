"""Design-agent compatible A2A server contract."""

import json
import importlib
import sys
import builtins
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from agentscope.app._bus_ops import publish_session_event
from agentscope.app.message_bus import InMemoryMessageBus
from agentscope.message import AssistantMsg
from agentscope.event import ModelCallEndEvent, ModelCallStartEvent
from agentscope.types import ReplyFinishedReason
from types import SimpleNamespace
from uuid import uuid4
from meerkat import MeerkatConfig, create_meerkat_app
from meerkat.config import AGENTSCOPE_USER_ID, ANONYMOUS_A2A_CALLER
from meerkat.surfaces.design_agent_compat.a2a import _thread_id
from meerkat.surfaces.design_agent_compat.threads import _disk_segment

MEERKAT_MODEL_CREDENTIAL_ID = "meerkat-model"
from meerkat.surfaces.design_agent_compat.metadata import (
    PROGRESS_KEY,
    USAGE_KEY,
)
from meerkat.surfaces.design_agent_compat.a2a import MeerkatA2AExecutor


def _config(tmp_path: Path, *, anonymous: bool = False) -> MeerkatConfig:
    return MeerkatConfig(
        a2a_name="meerkat",
        a2a_version="0.0.1",
        a2a_url="http://127.0.0.1:8000",
        caller_tokens={"alice": "caller-token", "bob": "bob-token"},
        management_token=None,
        nacos_url=None,
        nacos_namespace="",
        nacos_username=None,
        nacos_password=None,
        price_table_path=tmp_path / "prices.toml",
        cny_per_usd=6.0,
        a2a_allow_anonymous=anonymous,
    )


def _set_model(
    tmp_path: Path,
    storage: "_Storage",
    model: str = "qwen-plus",
    *,
    credential_id: str = MEERKAT_MODEL_CREDENTIAL_ID,
    model_type: str = "openai_credential",
) -> None:
    storage.credentials[(AGENTSCOPE_USER_ID, MEERKAT_MODEL_CREDENTIAL_ID)] = {
        "id": MEERKAT_MODEL_CREDENTIAL_ID
    }
    model_path = tmp_path / "customizations" / "model.json"
    model_path.parent.mkdir(parents=True, exist_ok=True)
    model_path.write_text(
        json.dumps(
            {
                "type": model_type,
                "model": model,
                "credential_id": credential_id,
            },
        ),
        encoding="utf-8",
    )


class _Storage:
    def __init__(self) -> None:
        self.agents = {
            AGENTSCOPE_USER_ID: [SimpleNamespace(id="agent-1")]
        }
        self.sessions = {}
        self.messages = {}
        self.credentials = {}
        self.session_upserts = 0

    async def list_agents(self, owner: str) -> list:
        return self.agents[owner]

    async def upsert_credential(self, user_id: str, credential_data):
        self.credentials[(user_id, credential_data.id)] = (
            credential_data.model_dump(mode="json")
        )
        return credential_data.id

    async def get_credential(self, user_id: str, credential_id: str):
        return self.credentials.get((user_id, credential_id))

    async def upsert_session(
        self,
        user_id: str,
        agent_id: str,
        config: object,
        state: object | None = None,
        session_id: str | None = None,
    ) -> object:
        self.session_upserts += 1
        session_id = session_id or uuid4().hex
        key = (user_id, agent_id, session_id)
        if key not in self.sessions:
            self.sessions[key] = SimpleNamespace(
                id=session_id,
                agent_id=agent_id,
                config=config,
                state=SimpleNamespace(context=[], reply_id=""),
            )
        else:
            self.sessions[key].config = config
        return self.sessions[key]

    async def get_session(
        self,
        owner: str,
        agent_id: str,
        session_id: str,
    ) -> object | None:
        return self.sessions.get((owner, agent_id, session_id))

    async def upsert_message(self, owner: str, session_id: str, msg: object):
        self.messages[(owner, session_id, msg.id)] = msg

    async def get_message(
        self,
        owner: str,
        session_id: str,
        message_id: str,
    ) -> object | None:
        return self.messages.get((owner, session_id, message_id))


class _ChatService:
    def __init__(
        self,
        storage: _Storage,
        bus: InMemoryMessageBus,
        finished_reason: ReplyFinishedReason = (
            ReplyFinishedReason.COMPLETED
        ),
    ):
        self.storage = storage
        self.bus = bus
        self.calls = []
        self.models = []
        self.finished_reason = finished_reason

    async def run(
        self,
        user_id: str,
        session_id: str,
        agent_id: str,
        input_msg: object,
    ) -> None:
        self.calls.append((user_id, session_id, agent_id, input_msg))
        session = self.storage.sessions[(user_id, agent_id, session_id)]
        model_config = session.config.chat_model_config
        self.models.append(
            model_config.model if model_config is not None else None,
        )
        reply = AssistantMsg(
            name="agent",
            content="real a2a reply",
            finished_reason=self.finished_reason,
        )
        session = self.storage.sessions[(user_id, agent_id, session_id)]
        session.state.context.append(reply)
        session.state.reply_id = reply.id
        await self.storage.upsert_message(user_id, session_id, reply)
        for event in (
            ModelCallStartEvent(
                reply_id=reply.id,
                model_name="qwen-plus",
            ),
            ModelCallEndEvent(
                reply_id=reply.id,
                input_tokens=1,
                output_tokens=2,
                cache_input_tokens=3,
                cache_creation_input_tokens=4,
            ),
        ):
            await publish_session_event(
                self.bus,
                session_id,
                event.model_dump(mode="json"),
            )


class _Workspace:
    async def list_mcps(self, *_args: object, **_kwargs: object) -> list:
        return []

    async def list_skills(self, *_args: object, **_kwargs: object) -> list:
        return []


class _WorkspaceService:
    async def resolve(
        self,
        *_args: object,
        **_kwargs: object,
    ) -> _Workspace:
        return _Workspace()


def _app(
    tmp_path: Path,
    *,
    model: bool = True,
    anonymous: bool = False,
) -> tuple[FastAPI, _Storage, _ChatService]:
    (tmp_path / "prices.toml").write_text(
        '[models."qwen-plus"]\n'
        "input_usd_per_million = 0.0\n"
        "output_usd_per_million = 0.0\n",
        encoding="utf-8",
    )
    app = FastAPI()
    storage = _Storage()
    bus = InMemoryMessageBus()
    chat = _ChatService(storage, bus)
    app.state.storage = storage
    app.state.message_bus = bus
    app.state.chat_service = chat
    app.state.session_service = SimpleNamespace()
    app.state.workspace_service = _WorkspaceService()
    if model:
        _set_model(tmp_path, storage)
    create_meerkat_app(app, _config(tmp_path, anonymous=anonymous))
    return app, storage, chat


def _client(tmp_path: Path, *, anonymous: bool = False) -> TestClient:
    app, _, _ = _app(tmp_path, anonymous=anonymous)
    return TestClient(app)


def _headers(token: str = "caller-token") -> dict[str, str]:
    return {
        "A2A-Version": "1.0",
        "Authorization": f"Bearer {token}",
    }


def _message(text: str = "hello", **part: object) -> dict[str, object]:
    part = part or {"text": text}
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "SendMessage",
        "params": {
            "message": {
                "messageId": "message-1",
                "contextId": "context-1",
                "role": "ROLE_USER",
                "parts": [part],
            }
        },
    }


def _send(client: TestClient, body: dict[str, object]) -> dict[str, object]:
    response = client.post("/a2a", json=body, headers=_headers())
    assert response.status_code == 200
    return response.json()


def _list_tasks(
    client: TestClient,
    params: dict[str, object],
) -> dict[str, object]:
    response = client.post(
        "/a2a",
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "ListTasks",
            "params": params,
        },
        headers=_headers(),
    )
    assert response.status_code == 200
    return response.json()["result"]


def test_agent_card_is_public_and_has_design_agent_shape(tmp_path: Path):
    response = _client(tmp_path).get("/.well-known/agent-card.json")

    assert response.status_code == 200
    card = response.json()
    assert card["name"] == "meerkat"
    assert card["version"] == "0.0.1"
    assert card["capabilities"] == {
        "streaming": True,
        "pushNotifications": False,
    }
    assert card["supportedInterfaces"] == [
        {
            "url": "http://127.0.0.1:8000",
            "protocolBinding": "JSONRPC",
            "protocolVersion": "1.0",
        }
    ]
    assert card["defaultInputModes"] == ["text/plain"]
    assert card["defaultOutputModes"] == ["text/plain"]
    assert card["securitySchemes"]["bearer"]["httpAuthSecurityScheme"] == {
        "scheme": "bearer"
    }
    assert card["securityRequirements"] == [{"schemes": {"bearer": {}}}]


def test_send_message_requires_bearer_token(tmp_path: Path):
    client = _client(tmp_path)
    missing = client.post("/a2a", json=_message())
    invalid = client.post(
        "/a2a",
        json=_message(),
        headers={"A2A-Version": "1.0", "Authorization": "Bearer wrong"},
    )

    assert missing.status_code == 401
    assert invalid.status_code == 401
    assert "wrong" not in invalid.text


def test_anonymous_mode_shares_caller_and_omits_card_security(
    tmp_path: Path,
):
    client = _client(tmp_path, anonymous=True)
    card = client.get("/.well-known/agent-card.json").json()

    sent = client.post(
        "/a2a",
        json=_message(),
        headers={"A2A-Version": "1.0"},
    )
    task = sent.json()["result"]["task"]
    fetched = client.post(
        "/a2a",
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "GetTask",
            "params": {"id": task["id"]},
        },
        headers=_headers("bob-token"),
    )
    listed = client.post(
        "/a2a",
        json={
            "jsonrpc": "2.0",
            "id": 3,
            "method": "ListTasks",
            "params": {},
        },
        headers={"A2A-Version": "1.0"},
    )
    streamed = client.post(
        "/a2a",
        json={**_message(), "id": 4, "method": "SendStreamingMessage"},
        headers={"A2A-Version": "1.0", "Accept": "text/event-stream"},
    )

    assert not card.get("securitySchemes")
    assert not card.get("securityRequirements")
    assert sent.status_code == 200
    assert fetched.json()["result"]["id"] == task["id"]
    assert listed.json()["result"]["tasks"]
    assert streamed.status_code == 200
    assert "TASK_STATE_COMPLETED" in streamed.text


def test_anonymous_files_are_public_but_ordinary_threads_stay_private(
    tmp_path: Path,
):
    client = _client(tmp_path, anonymous=True)
    sent = client.post(
        "/a2a",
        json=_message(),
        headers={"A2A-Version": "1.0"},
    )
    assert sent.status_code == 200
    thread_id = _thread_id(ANONYMOUS_A2A_CALLER, "context-1")
    files = (
        tmp_path
        / "meerkat-threads"
        / ANONYMOUS_A2A_CALLER
        / _disk_segment(thread_id)
        / "workspace"
        / "files"
    )
    files.mkdir(parents=True)
    (files / "card%2Etxt").write_bytes(b"card")

    anonymous_file = client.get(
        f"/threads/{thread_id}/files/card.txt",
    )
    ordinary_message = client.post(
        "/threads/plain/messages",
        json={"text": "hello"},
    )
    ordinary_file = client.get("/threads/plain/files/card.txt")

    assert anonymous_file.status_code == 200, anonymous_file.text
    assert anonymous_file.content == b"card"
    assert ordinary_message.status_code == 401
    assert ordinary_file.status_code == 401


def test_previous_authenticated_a2a_tasks_stay_private(tmp_path: Path):
    authenticated = _client(tmp_path)
    task_id = _send(authenticated, _message())["result"]["task"]["id"]
    anonymous = _client(tmp_path, anonymous=True)

    fetched = anonymous.post(
        "/a2a",
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "GetTask",
            "params": {"id": task_id},
        },
        headers={"A2A-Version": "1.0"},
    )
    listed = anonymous.post(
        "/a2a",
        json={
            "jsonrpc": "2.0",
            "id": 3,
            "method": "ListTasks",
            "params": {},
        },
        headers={"A2A-Version": "1.0"},
    )

    assert "result" not in fetched.json()
    assert listed.json()["result"]["tasks"] == []


def test_previous_authenticated_a2a_files_stay_private(tmp_path: Path):
    authenticated = _client(tmp_path)
    _send(authenticated, _message())
    thread_id = _thread_id("alice", "context-1")
    files = (
        tmp_path
        / "meerkat-threads"
        / "alice"
        / _disk_segment(thread_id)
        / "workspace"
        / "files"
    )
    files.mkdir(parents=True)
    (files / "card%2Etxt").write_bytes(b"card")
    anonymous = _client(tmp_path, anonymous=True)

    leaked = anonymous.get(f"/threads/{thread_id}/files/card.txt")
    authorized = authenticated.get(
        f"/threads/{thread_id}/files/card.txt",
        headers={"Authorization": "Bearer caller-token"},
    )

    assert leaked.status_code == 404
    assert authorized.status_code == 200
    assert authorized.content == b"card"


def test_send_message_accepts_only_text_parts(tmp_path: Path):
    client = _client(tmp_path)
    valid = _send(client, _message())
    data_part = _send(client, _message(data={"value": 1}))
    wrong_role = _send(
        client,
        {
            **_message(),
            "params": {
                "message": {
                    **_message()["params"]["message"],
                    "role": "ROLE_AGENT",
                }
            },
        },
    )

    assert valid["result"]["task"]["status"]["state"] == "TASK_STATE_COMPLETED"
    assert data_part["error"]["code"] == -32602
    assert wrong_role["error"]["code"] == -32602


def test_stream_message_returns_sse(tmp_path: Path):
    response = _client(tmp_path).post(
        "/a2a",
        json={**_message(), "method": "SendStreamingMessage"},
        headers={**_headers(), "Accept": "text/event-stream"},
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = [
        json.loads(line.removeprefix("data: "))
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]
    assert events
    assert any(
        "task" in event["result"] and event["result"]["task"]["id"]
        for event in events
    )


def test_a2a_without_model_config_fails_task_and_creates_no_session(
    tmp_path: Path,
):
    app, storage, chat = _app(tmp_path, model=False)
    client = TestClient(app)

    response = client.post("/a2a", json=_message(), headers=_headers())

    assert response.status_code == 503
    assert response.json() == {
        "detail": "Meerkat model configuration is unavailable",
    }
    assert storage.sessions == {}
    assert chat.calls == []


def test_a2a_refreshes_existing_session_model_config_each_run(tmp_path: Path):
    app, storage, chat = _app(tmp_path)
    client = TestClient(app)
    _send(client, _message())
    _set_model(tmp_path, storage, model="qwen-plus-v2")

    response = client.post("/a2a", json=_message(), headers=_headers())

    assert response.status_code == 200
    assert chat.models == ["qwen-plus", "qwen-plus-v2"]


def test_a2a_does_not_mutate_session_when_model_config_becomes_unavailable(
    tmp_path: Path,
):
    app, storage, chat = _app(tmp_path)
    client = TestClient(app)
    _send(client, _message())
    session = next(iter(storage.sessions.values()))
    before_config = session.config
    before_state = session.state
    before_upserts = storage.session_upserts
    (tmp_path / "customizations" / "model.json").unlink()

    response = client.post("/a2a", json=_message(), headers=_headers())

    assert response.status_code == 503
    assert response.json() == {
        "detail": "Meerkat model configuration is unavailable",
    }
    assert session.config is before_config
    assert session.state is before_state
    assert storage.session_upserts == before_upserts
    assert len(chat.calls) == 1


def test_cancel_task_is_not_cancelable(tmp_path: Path):
    client = _client(tmp_path)
    task_id = _send(client, _message())["result"]["task"]["id"]
    response = client.post(
        "/a2a",
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "CancelTask",
            "params": {"id": task_id},
        },
        headers=_headers(),
    )

    assert response.json()["error"]["code"] == -32002
    assert response.json()["error"]["message"] == "Task cannot be canceled"


def test_task_persists_and_is_owner_scoped(tmp_path: Path):
    task_id = _send(_client(tmp_path), _message())["result"]["task"]["id"]
    reloaded = _client(tmp_path)
    response = reloaded.post(
        "/a2a",
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "GetTask",
            "params": {"id": task_id},
        },
        headers=_headers(),
    )
    other_owner = reloaded.post(
        "/a2a",
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "GetTask",
            "params": {"id": task_id},
        },
        headers={"A2A-Version": "1.0", "Authorization": "Bearer bob-token"},
    )

    assert response.json()["result"]["id"] == task_id
    assert "result" not in other_owner.json()


def test_list_tasks_returns_only_current_caller_tasks(tmp_path: Path):
    client = _client(tmp_path)
    _send(client, _message())
    response = client.post(
        "/a2a",
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "ListTasks",
            "params": {},
        },
        headers=_headers(),
    )

    result = response.json()["result"]
    assert result["tasks"]
    assert all(task["contextId"] == "context-1" for task in result["tasks"])


def test_list_tasks_returns_usable_next_page_token(tmp_path: Path):
    client = _client(tmp_path)
    _send(client, _message("first"))
    _send(client, _message("second"))

    first = _list_tasks(client, {"pageSize": 1})
    second = _list_tasks(
        client,
        {"pageSize": 1, "pageToken": first["nextPageToken"]},
    )

    assert len(first["tasks"]) == 1
    assert first["nextPageToken"] == "1"
    assert len(second["tasks"]) == 1
    assert second["tasks"][0]["id"] != first["tasks"][0]["id"]
    assert second["nextPageToken"] == ""


def test_meerkat_app_import_does_not_require_a2a(monkeypatch):
    monkeypatch.delitem(sys.modules, "meerkat.app")
    monkeypatch.delitem(
        sys.modules,
        "meerkat.surfaces.design_agent_compat.a2a",
    )
    real_import = builtins.__import__

    def import_without_a2a(
        name: str,
        globals_: object,
        locals_: object,
        fromlist: object,
        level: int,
    ) -> object:
        if name == "a2a" or name.startswith("a2a."):
            raise ImportError("a2a is not installed")
        return real_import(name, globals_, locals_, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", import_without_a2a)

    importlib.import_module("meerkat.app")


def test_push_notifications_are_unsupported(tmp_path: Path):
    response = _client(tmp_path).post(
        "/a2a",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "CreateTaskPushNotificationConfig",
            "params": {
                "taskId": "task-1",
                "id": "config-1",
                "url": "https://example.com/callback",
            },
        },
        headers=_headers(),
    )

    assert response.json()["error"]["code"] == -32003


def test_status_events_use_metadata_helpers(tmp_path: Path):
    response = _client(tmp_path).post(
        "/a2a",
        json={**_message(), "method": "SendStreamingMessage"},
        headers={**_headers(), "Accept": "text/event-stream"},
    )
    events = [
        json.loads(line.removeprefix("data: "))
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]
    status_events = [
        event for event in events if "statusUpdate" in event.get("result", {})
    ]
    metadata = status_events[0]["result"]["statusUpdate"]["metadata"]

    assert USAGE_KEY in metadata
    assert PROGRESS_KEY in metadata


def test_model_usage_correlates_start_and_end_by_reply_id(tmp_path: Path):
    executor = MeerkatA2AExecutor(_config(tmp_path), FastAPI())
    usage = executor.usage_metadata_from_events(
        [
            ModelCallStartEvent(
                reply_id="reply-1",
                model_name="qwen-plus",
            ),
            ModelCallEndEvent(
                reply_id="reply-1",
                input_tokens=1,
                output_tokens=2,
                cache_input_tokens=3,
                cache_creation_input_tokens=4,
            ),
        ]
    )

    assert usage[USAGE_KEY]["modelCalls"] == 1
    assert usage[USAGE_KEY]["inputTokens"] == 1
    assert usage[USAGE_KEY]["outputTokens"] == 2
    assert usage[USAGE_KEY]["cacheReadTokens"] == 3
    assert usage[USAGE_KEY]["cacheWriteTokens"] == 4


def test_a2a_calls_chat_service_and_reports_real_usage(tmp_path: Path):
    app, storage, chat = _app(tmp_path)
    client = TestClient(app)

    result = _send(client, _message())

    assert chat.calls
    runtime_user_id, session_id, agent_id, message = chat.calls[0]
    assert runtime_user_id == AGENTSCOPE_USER_ID
    assert message.get_text_content() == "hello"
    assert (runtime_user_id, agent_id, session_id) in storage.sessions
    task = result["result"]["task"]
    assert task["status"]["message"]["parts"] == [{"text": "real a2a reply"}]
    assert any(
        artifact["parts"] == [{"text": "real a2a reply"}]
        for artifact in task["artifacts"]
    )

    stream = client.post(
        "/a2a",
        json={**_message(), "method": "SendStreamingMessage"},
        headers={**_headers(), "Accept": "text/event-stream"},
    )
    events = [
        json.loads(line.removeprefix("data: "))
        for line in stream.text.splitlines()
        if line.startswith("data: ")
    ]
    usage = next(
        event["result"]["statusUpdate"]["metadata"][USAGE_KEY]
        for event in events
        if "statusUpdate" in event.get("result", {})
        and event["result"]["statusUpdate"]["metadata"][USAGE_KEY][
            "modelCalls"
        ]
        == 1
    )
    assert usage["inputTokens"] == 1
    assert usage["outputTokens"] == 2
    assert usage["cacheReadTokens"] == 3
    assert usage["cacheWriteTokens"] == 4


def test_length_reply_is_delivered_as_completed(tmp_path: Path):
    app, _, chat = _app(tmp_path)
    chat.finished_reason = ReplyFinishedReason.LENGTH
    client = TestClient(app)

    result = _send(client, _message())

    task = result["result"]["task"]
    assert task["status"]["state"] == "TASK_STATE_COMPLETED"
    assert any(
        artifact["parts"] == [{"text": "real a2a reply"}]
        for artifact in task["artifacts"]
    )
