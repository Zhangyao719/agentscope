# -*- coding: utf-8 -*-
"""Design-agent compatible HTTP thread API contract."""

from pathlib import Path
import asyncio
import json
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient

from agentscope.app.storage import AgentData, AgentRecord
from agentscope.message import AssistantMsg
from agentscope.types import ReplyFinishedReason
from meerkat import MeerkatConfig, create_meerkat_app
from meerkat.config import AGENTSCOPE_USER_ID

MEERKAT_MODEL_CREDENTIAL_ID = "meerkat-model"

ALICE = {"Authorization": "Bearer caller-token"}
BOB = {"Authorization": "Bearer bob-token"}


def _config(tmp_path: Path) -> MeerkatConfig:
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
        agent = AgentRecord(
            user_id=AGENTSCOPE_USER_ID,
            id="agent-1",
            data=AgentData(id="agent-1", name="Agent"),
        )
        self.agents = {AGENTSCOPE_USER_ID: [agent]}
        self.sessions = {}
        self.messages = {}
        self.credentials = {}
        self.session_upserts = 0

    async def list_agents(self, owner: str) -> list:
        return self.agents.get(owner, [])

    async def get_agent(
        self,
        user_id: str,
        agent_id: str,
    ) -> AgentRecord | None:
        return next(
            (
                agent
                for agent in self.agents.get(user_id, [])
                if agent.id == agent_id
            ),
            None,
        )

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
            if state is not None:
                self.sessions[key].state = state
        return self.sessions[key]

    async def upsert_agent(self, user_id: str, agent_record: AgentRecord):
        self.agents[user_id] = [agent_record]
        return agent_record.id

    async def upsert_credential(self, user_id: str, credential_data):
        self.credentials[(user_id, credential_data.id)] = (
            credential_data.model_dump(mode="json")
        )
        return credential_data.id

    async def get_credential(self, user_id: str, credential_id: str):
        return self.credentials.get((user_id, credential_id))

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
        config: MeerkatConfig,
        finished_reason: ReplyFinishedReason = (ReplyFinishedReason.COMPLETED),
    ) -> None:
        self.storage = storage
        self.config = config
        self.calls = []
        self.resolved_credentials = []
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
        model = session.config.chat_model_config
        self.models.append(model.model if model is not None else None)
        if model is not None:
            credential = await self.storage.get_credential(
                user_id,
                model.credential_id,
            )
            if credential is None:
                raise RuntimeError("model credential is not resolvable")
            self.resolved_credentials.append((user_id, model.credential_id))
        reply = AssistantMsg(
            name="agent",
            content="real reply",
            finished_reason=self.finished_reason,
        )
        session.state.context.append(reply)
        session.state.reply_id = reply.id
        await self.storage.upsert_message(user_id, session_id, reply)

        files = (
            self.config.price_table_path.parent
            / "meerkat-threads"
            / "alice"
            / "thread-1"
            / "workspace"
            / "files"
        )
        files.mkdir(parents=True, exist_ok=True)
        (files / "card%2Etxt").write_bytes(b"card")


class _BlockingChatService(_ChatService):
    def __init__(self, storage: _Storage, config: MeerkatConfig) -> None:
        super().__init__(storage, config)
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def run(
        self,
        user_id: str,
        session_id: str,
        agent_id: str,
        input_msg: object,
    ) -> None:
        self.calls.append((user_id, session_id, agent_id, input_msg))
        self.started.set()
        await self.release.wait()
        self.calls.pop()
        await super().run(user_id, session_id, agent_id, input_msg)


class _InstrumentedStorage(_Storage):
    def __init__(self) -> None:
        super().__init__()
        self.events: list[str] = []
        self.credential_read_started = asyncio.Event()

    async def get_credential(self, user_id: str, credential_id: str):
        if credential_id == MEERKAT_MODEL_CREDENTIAL_ID:
            self.events.append("credential-read-start")
            self.credential_read_started.set()
            await asyncio.sleep(0)
            self.events.append("credential-read-end")
        return await super().get_credential(user_id, credential_id)

    async def upsert_credential(self, user_id: str, credential_data):
        self.events.append("credential-write")
        return await super().upsert_credential(user_id, credential_data)


class _SessionService:
    async def get_session_status(self, *_args: object) -> str:
        return "idle"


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


def _make_app(
    tmp_path: Path,
    storage: _Storage,
    chat: _ChatService,
) -> FastAPI:
    app = FastAPI()
    app.state.storage = storage
    app.state.chat_service = chat
    app.state.session_service = _SessionService()
    app.state.workspace_service = _WorkspaceService()
    create_meerkat_app(app, _config(tmp_path))
    return app


def _client(
    tmp_path: Path,
    storage: _Storage | None = None,
    *,
    model: bool = True,
) -> tuple[TestClient, _Storage, _ChatService]:
    storage = storage or _Storage()
    if model:
        _set_model(tmp_path, storage)
    chat = _ChatService(storage, _config(tmp_path))
    app = _make_app(tmp_path, storage, chat)
    return (
        TestClient(app),
        storage,
        chat,
    )


def test_post_message_creates_thread_and_returns_design_agent_shape(
    tmp_path: Path,
):
    client, storage, chat = _client(tmp_path)

    response = client.post(
        "/threads/thread-1/messages",
        json={"text": "hello"},
        headers=ALICE,
    )

    assert response.status_code == 200
    assert response.json() == {
        "reply": "real reply",
        "files": ["card.txt"],
        "working": False,
    }
    assert chat.calls
    runtime_user_id, session_id, agent_id, message = chat.calls[0]
    assert runtime_user_id == AGENTSCOPE_USER_ID
    assert agent_id == "agent-1"
    assert message.role == "user"
    assert message.get_text_content() == "hello"
    assert (runtime_user_id, agent_id, session_id) in storage.sessions


def test_a2a_thread_prefix_is_reserved_from_ordinary_api(tmp_path: Path):
    client, storage, chat = _client(tmp_path)

    response = client.post(
        "/threads/a2a-reserved/messages",
        json={"text": "hello"},
        headers=ALICE,
    )

    assert response.status_code == 404
    assert storage.sessions == {}
    assert chat.calls == []


def test_length_reply_returns_deliverable_response(tmp_path: Path):
    client, _, chat = _client(tmp_path)
    chat.finished_reason = ReplyFinishedReason.LENGTH

    response = client.post(
        "/threads/thread-1/messages",
        json={"text": "hello"},
        headers=ALICE,
    )

    assert response.status_code == 200
    assert response.json()["reply"] == "real reply"


def test_thread_without_model_config_returns_503_and_creates_no_session(
    tmp_path: Path,
):
    client, storage, chat = _client(tmp_path, model=False)

    response = client.post(
        "/threads/thread-1/messages",
        json={"text": "hello"},
        headers=ALICE,
    )

    assert response.status_code == 503
    assert response.json() == {
        "detail": "Meerkat model configuration is unavailable",
    }
    assert storage.sessions == {}
    assert chat.calls == []


def test_thread_with_invalid_model_config_returns_503_and_creates_no_session(
    tmp_path: Path,
):
    client, storage, chat = _client(tmp_path, model=False)
    model_path = tmp_path / "customizations" / "model.json"
    model_path.parent.mkdir(parents=True)
    model_path.write_text(
        json.dumps({"credential_id": MEERKAT_MODEL_CREDENTIAL_ID}),
        encoding="utf-8",
    )

    response = client.post(
        "/threads/thread-1/messages",
        json={"text": "hello"},
        headers=ALICE,
    )

    assert response.status_code == 503
    assert storage.sessions == {}
    assert chat.calls == []


def test_thread_with_missing_model_credential_returns_503(
    tmp_path: Path,
):
    client, storage, _ = _client(tmp_path, model=False)
    model_path = tmp_path / "customizations" / "model.json"
    model_path.parent.mkdir(parents=True)
    model_path.write_text(
        json.dumps(
            {
                "type": "openai_credential",
                "model": "qwen-plus",
                "credential_id": MEERKAT_MODEL_CREDENTIAL_ID,
            },
        ),
        encoding="utf-8",
    )

    response = client.post(
        "/threads/thread-1/messages",
        json={"text": "hello"},
        headers=ALICE,
    )

    assert response.status_code == 503
    assert storage.sessions == {}


def test_thread_with_other_existing_model_credential_returns_503(
    tmp_path: Path,
):
    client, storage, chat = _client(tmp_path, model=False)
    storage.credentials[(AGENTSCOPE_USER_ID, "other-model")] = {
        "id": "other-model",
    }
    _set_model(tmp_path, storage, credential_id="other-model")

    response = client.post(
        "/threads/thread-1/messages",
        json={"text": "hello"},
        headers=ALICE,
    )

    assert response.status_code == 503
    assert response.json() == {
        "detail": "Meerkat model configuration is unavailable",
    }
    assert storage.sessions == {}
    assert chat.calls == []


def test_thread_with_invalid_model_type_returns_503(tmp_path: Path):
    client, storage, chat = _client(tmp_path, model=False)
    _set_model(tmp_path, storage, model_type="openai_chat")

    response = client.post(
        "/threads/thread-1/messages",
        json={"text": "hello"},
        headers=ALICE,
    )

    assert response.status_code == 503
    assert response.json() == {
        "detail": "Meerkat model configuration is unavailable",
    }
    assert storage.sessions == {}
    assert chat.calls == []


def test_thread_with_whitespace_model_returns_503(tmp_path: Path):
    client, storage, chat = _client(tmp_path, model=False)
    _set_model(tmp_path, storage, model="   ")

    response = client.post(
        "/threads/thread-1/messages",
        json={"text": "hello"},
        headers=ALICE,
    )

    assert response.status_code == 503
    assert response.json() == {
        "detail": "Meerkat model configuration is unavailable",
    }
    assert storage.sessions == {}
    assert chat.calls == []


def test_thread_creates_session_with_current_model_config(tmp_path: Path):
    client, storage, chat = _client(tmp_path)

    response = client.post(
        "/threads/thread-1/messages",
        json={"text": "hello"},
        headers=ALICE,
    )

    assert response.status_code == 200
    session = next(iter(storage.sessions.values()))
    model = session.config.chat_model_config
    assert model is not None
    assert model.model == "qwen-plus"
    assert model.type == "openai_credential"
    assert model.credential_id == MEERKAT_MODEL_CREDENTIAL_ID
    assert chat.models == ["qwen-plus"]


def test_thread_refreshes_existing_session_model_config_each_run(
    tmp_path: Path,
):
    client, storage, chat = _client(tmp_path)
    client.post(
        "/threads/thread-1/messages",
        json={"text": "first"},
        headers=ALICE,
    )
    _set_model(tmp_path, storage, model="qwen-plus-v2")

    response = client.post(
        "/threads/thread-1/messages",
        json={"text": "second"},
        headers=ALICE,
    )

    assert response.status_code == 200
    assert chat.models == ["qwen-plus", "qwen-plus-v2"]
    assert (
        chat.resolved_credentials
        == [
            (AGENTSCOPE_USER_ID, MEERKAT_MODEL_CREDENTIAL_ID),
        ]
        * 2
    )


def test_thread_does_not_mutate_session_when_model_config_becomes_unavailable(
    tmp_path: Path,
):
    client, storage, chat = _client(tmp_path)
    client.post(
        "/threads/thread-1/messages",
        json={"text": "first"},
        headers=ALICE,
    )
    session = next(iter(storage.sessions.values()))
    before_config = session.config
    before_state = session.state
    before_upserts = storage.session_upserts
    (tmp_path / "customizations" / "model.json").unlink()

    response = client.post(
        "/threads/thread-1/messages",
        json={"text": "second"},
        headers=ALICE,
    )

    assert response.status_code == 503
    assert response.json() == {
        "detail": "Meerkat model configuration is unavailable",
    }
    assert session.config is before_config
    assert session.state is before_state
    assert storage.session_upserts == before_upserts
    assert len(chat.calls) == 1


def test_model_read_serializes_credential_lookup_with_portal_put(
    tmp_path: Path,
):
    storage = _InstrumentedStorage()
    _set_model(tmp_path, storage)
    chat = _ChatService(storage, _config(tmp_path))
    app = _make_app(tmp_path, storage, chat)

    async def run() -> None:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            read_task = asyncio.create_task(
                client.post(
                    "/threads/thread-1/messages",
                    json={"text": "hello"},
                    headers=ALICE,
                ),
            )
            await storage.credential_read_started.wait()
            write_task = asyncio.create_task(
                client.put(
                    "/admin/customizations/model",
                    json={
                        "model": "qwen-plus-v2",
                        "base_url": "https://api.example.com/v2",
                        "api_key": "secret-api-key-v2",
                    },
                ),
            )
            await asyncio.gather(read_task, write_task)

    asyncio.run(run())
    first_read = storage.events.index("credential-read-start")
    second_read = storage.events.index("credential-read-end")
    write = storage.events.index("credential-write")
    assert first_read < second_read
    assert write > second_read


def test_customizations_apply_on_new_app_instance(tmp_path: Path):
    storage = _Storage()
    first, _, _ = _client(tmp_path, storage)
    first.put(
        "/admin/customizations/model",
        json={
            "model": "qwen-plus",
            "base_url": "https://api.example.com",
            "api_key": "secret-api-key",
        },
    )
    first.put(
        "/admin/customizations/prompt",
        json={"text": "Answer carefully."},
    )

    chat = _ChatService(storage, _config(tmp_path))
    second = TestClient(_make_app(tmp_path, storage, chat))
    response = second.post(
        "/threads/thread-1/messages",
        json={"text": "hello"},
        headers=ALICE,
    )

    assert response.status_code == 200
    agent = storage.agents[AGENTSCOPE_USER_ID][0]
    assert agent.data.system_prompt == "Answer carefully."
    session = next(iter(storage.sessions.values()))
    model = session.config.chat_model_config
    assert model is not None
    assert model.model == "qwen-plus"
    assert model.type == "openai_credential"
    assert model.credential_id == "meerkat-model"
    assert chat.resolved_credentials == [(AGENTSCOPE_USER_ID, "meerkat-model")]


def test_apply_customizations_ignores_prompt_file(tmp_path: Path):
    storage = _Storage()
    storage.agents[AGENTSCOPE_USER_ID][0].data.system_prompt = "Agent prompt"
    prompt_path = tmp_path / "customizations" / "prompt.txt"
    prompt_path.parent.mkdir(parents=True)
    prompt_path.write_text("Legacy prompt", encoding="utf-8")
    client, _, _ = _client(tmp_path, storage)

    response = client.post(
        "/threads/thread-1/messages",
        json={"text": "hello"},
        headers=ALICE,
    )

    assert response.status_code == 200
    assert storage.agents[AGENTSCOPE_USER_ID][0].data.system_prompt == (
        "Agent prompt"
    )


def test_file_lock_serializes_same_thread_across_app_instances(tmp_path: Path):
    storage = _Storage()
    _set_model(tmp_path, storage)
    first_chat = _BlockingChatService(storage, _config(tmp_path))
    second_chat = _BlockingChatService(storage, _config(tmp_path))
    first_app = _make_app(tmp_path, storage, first_chat)
    second_app = _make_app(tmp_path, storage, second_chat)

    async def run() -> None:
        async with (
            AsyncClient(
                transport=ASGITransport(app=first_app),
                base_url="http://first",
            ) as first_client,
            AsyncClient(
                transport=ASGITransport(app=second_app),
                base_url="http://second",
            ) as second_client,
        ):
            first_request = asyncio.create_task(
                first_client.post(
                    "/threads/thread-1/messages",
                    json={"text": "first"},
                    headers=ALICE,
                ),
            )
            await first_chat.started.wait()
            second_request = asyncio.create_task(
                second_client.post(
                    "/threads/thread-1/messages",
                    json={"text": "second"},
                    headers=ALICE,
                ),
            )
            await asyncio.sleep(0.2)
            assert not second_chat.calls
            first_chat.release.set()
            first = await first_request
            second_chat.release.set()
            second = await second_request
            assert first.status_code == 200
            assert second.status_code == 200

    asyncio.run(run())
    assert [call[3].get_text_content() for call in first_chat.calls] == [
        "first"
    ]
    assert [call[3].get_text_content() for call in second_chat.calls] == [
        "second"
    ]


def test_get_updates_returns_cursor(tmp_path: Path):
    client, _, _ = _client(tmp_path)
    client.post(
        "/threads/thread-1/messages",
        json={"text": "hello"},
        headers=ALICE,
    )

    first = client.get("/threads/thread-1/updates", headers=ALICE)
    second = client.get(
        "/threads/thread-1/updates?after=1",
        headers=ALICE,
    )

    assert first.status_code == 200
    assert first.json() == {"updates": ["real reply"], "cursor": 1}
    assert second.status_code == 200
    assert second.json() == {"updates": [], "cursor": 1}


def test_attachments_are_limited_to_10_files_and_200_mib(tmp_path: Path):
    client, _, _ = _client(tmp_path)
    eleven = [
        ("files", (f"file-{number}:draft.txt", b"x", "text/plain"))
        for number in range(11)
    ]

    too_many = client.post(
        "/threads/thread-1/attachments",
        files=eleven,
        headers=ALICE,
    )
    accepted = client.post(
        "/threads/thread-1/attachments",
        files=eleven[:10],
        headers=ALICE,
    )
    oversized = tmp_path / "oversized.bin"
    oversized.touch()
    with oversized.open("r+b") as handle:
        handle.truncate(200 * 1024 * 1024 + 1)
    handle = oversized.open("rb")
    too_large = client.post(
        "/threads/thread-1/attachments",
        files={"files": ("oversized.bin", handle)},
        headers=ALICE,
    )
    handle.close()

    assert too_many.status_code == 413
    assert accepted.status_code == 200
    assert accepted.json() == {
        "paths": [
            f"/workspace/attachments/file-{number}:draft.txt"
            for number in range(10)
        ]
    }
    assert too_large.status_code == 413
    target = (
        tmp_path
        / "meerkat-threads"
        / "alice"
        / "thread-1"
        / "workspace"
        / "attachments"
        / "oversized%2Ebin"
    )
    assert not target.exists()
    assert not target.with_name("oversized%2Ebin.part").exists()


def test_duplicate_attachment_names_are_rejected(tmp_path: Path):
    client, _, _ = _client(tmp_path)

    response = client.post(
        "/threads/thread-1/attachments",
        files=[
            ("files", ("same.txt", b"one", "text/plain")),
            ("files", ("same.txt", b"two", "text/plain")),
        ],
        headers=ALICE,
    )

    assert response.status_code == 409
    assert response.json() == {"detail": "file names must be unique"}


def test_long_thread_ids_use_short_disk_segments(tmp_path: Path):
    thread_id = "." * 128
    client, _, _ = _client(tmp_path)

    response = client.post(
        f"/threads/{thread_id}/attachments",
        files={"files": ("marker.txt", b"marker", "text/plain")},
        headers=ALICE,
    )

    assert response.status_code == 200
    segments = [
        path.name
        for path in (tmp_path / "meerkat-threads" / "alice").iterdir()
    ]
    assert segments
    assert all(len(segment) <= 32 for segment in segments)


def test_dotdot_thread_files_are_owner_scoped(tmp_path: Path):
    client, _, _ = _client(tmp_path)
    client.post(
        "/threads/%2E%2E/attachments",
        files={"files": ("marker.txt", b"alice", "text/plain")},
        headers=ALICE,
    )
    shared_files = tmp_path / "meerkat-threads" / "workspace" / "files"
    shared_files.mkdir(parents=True)
    (shared_files / "secret.txt").write_bytes(b"alice-secret")
    client.post(
        "/threads/%2E%2E/attachments",
        files={"files": ("marker.txt", b"bob", "text/plain")},
        headers=BOB,
    )

    response = client.get(
        "/threads/%2E%2E/files/secret.txt",
        headers=BOB,
    )

    assert response.status_code == 404


def test_colon_thread_attachments_work(tmp_path: Path):
    client, _, _ = _client(tmp_path)
    uploaded = client.post(
        "/threads/thread:1/attachments",
        files={"files": ("asset.txt", b"asset", "text/plain")},
        headers=ALICE,
    )

    assert uploaded.status_code == 200
    assert uploaded.json() == {"paths": ["/workspace/attachments/asset.txt"]}
    assert (
        tmp_path
        / "meerkat-threads"
        / "alice"
        / "thread%3A1"
        / "workspace"
        / "attachments"
        / "asset%2Etxt"
    ).is_file()


def test_file_download_is_owner_scoped(tmp_path: Path):
    client, _, _ = _client(tmp_path)
    client.post(
        "/threads/thread-1/messages",
        json={"text": "hello"},
        headers=ALICE,
    )

    owned = client.get("/threads/thread-1/files/card.txt", headers=ALICE)
    other = client.get("/threads/thread-1/files/card.txt", headers=BOB)
    traversal = client.get(
        "/threads/thread-1/files/..%2F..%2Fsecret.txt",
        headers=ALICE,
    )

    assert owned.status_code == 200
    assert owned.content == b"card"
    assert other.status_code == 404
    assert traversal.status_code == 404
