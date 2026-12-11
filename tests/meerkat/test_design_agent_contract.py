# -*- coding: utf-8 -*-
"""End-to-end contract checks for the design-agent compatibility surface."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi import FastAPI
from fastapi.testclient import TestClient

from agentscope.app.storage import AgentData, AgentRecord
from agentscope.credential import OpenAICredential
from agentscope.message import AssistantMsg
from agentscope.skill import Skill
from agentscope.types import ReplyFinishedReason
from meerkat import MeerkatConfig, create_meerkat_app
from meerkat.config import AGENTSCOPE_USER_ID
from meerkat.surfaces.design_agent_compat import a2a as a2a_surface
from meerkat.surfaces.design_agent_compat import threads as threads_surface

ALICE = {"Authorization": "Bearer alice-token"}
BOB = {"Authorization": "Bearer bob-token"}
MANAGEMENT = {"Authorization": "Bearer management-token"}
USAGE_URN = "urn:design-agent:a2a:usage:v1"
PROGRESS_URN = "urn:design-agent:a2a:progress:v1"
MEERKAT_MODEL = "contract-model"
MEERKAT_MODEL_BASE_URL = "https://model.example.com/v1"
MEERKAT_MODEL_CREDENTIAL_ID = "meerkat-model"
MCP_TOML = """[servers.remote]
transport = "http"
url = "https://example.com/mcp"
"""

# Test names state the contract being checked.
# pylint: disable=missing-function-docstring


def _config(tmp_path: Path) -> MeerkatConfig:
    customization_dir = tmp_path / "customizations"
    customization_dir.mkdir()
    (customization_dir / "model.json").write_text(
        json.dumps(
            {
                "type": "openai_credential",
                "model": MEERKAT_MODEL,
                "base_url": MEERKAT_MODEL_BASE_URL,
                "credential_id": MEERKAT_MODEL_CREDENTIAL_ID,
            },
        ),
        encoding="utf-8",
    )
    return MeerkatConfig(
        a2a_name="meerkat",
        a2a_version="0.0.1",
        a2a_url="http://127.0.0.1:8000",
        caller_tokens={"alice": "alice-token", "bob": "bob-token"},
        management_token="management-token",
        nacos_url=None,
        nacos_namespace="",
        nacos_username=None,
        nacos_password=None,
        price_table_path=tmp_path / "prices.toml",
        cny_per_usd=6.0,
    )


def _client(tmp_path: Path) -> TestClient:
    storage = _Storage()
    app = FastAPI()
    app.state.storage = storage
    app.state.chat_service = _ChatService(storage)
    app.state.session_service = _SessionService()
    workspace = _CustomizationWorkspace()
    app.state.workspace_manager = _CustomizationWorkspaceManager(workspace)
    app.state.workspace_service = _CustomizationWorkspaceService(workspace)
    return TestClient(create_meerkat_app(app, _config(tmp_path)))


def _message() -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "SendMessage",
        "params": {
            "message": {
                "messageId": "message-1",
                "contextId": "context-1",
                "role": "ROLE_USER",
                "parts": [{"text": "hello"}],
            },
        },
    }


def _send(client: TestClient) -> dict[str, Any]:
    response = client.post(
        "/a2a",
        json=_message(),
        headers={"A2A-Version": "1.0", **ALICE},
    )
    assert response.status_code == 200
    return response.json()


def test_health_reports_agentscope_and_nacos_state(
    tmp_path: Path,
) -> None:
    response = _client(tmp_path).get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "ok": True,
        "sandbox": "agentscope",
        "nacos": {"registered": False, "error": None},
    }


def test_agent_card_is_public_and_matches_configured_agent(
    tmp_path: Path,
) -> None:
    response = _client(tmp_path).get("/.well-known/agent-card.json")

    assert response.status_code == 200
    card = response.json()
    assert card["name"] == "meerkat"
    assert card["version"] == "0.0.1"
    assert card["capabilities"]["streaming"] is True
    assert card["capabilities"]["pushNotifications"] is False
    assert card["supportedInterfaces"][0]["url"] == "http://127.0.0.1:8000"


def test_a2a_accepts_caller_token_and_completes_task(
    tmp_path: Path,
) -> None:
    client = _client(tmp_path)
    missing = client.post("/a2a", json=_message())
    caller_as_management = client.post(
        "/a2a",
        json=_message(),
        headers={"A2A-Version": "1.0", **MANAGEMENT},
    )
    accepted = _send(client)

    assert missing.status_code == 401
    assert caller_as_management.status_code == 401
    assert accepted["result"]["task"]["status"]["state"] == (
        "TASK_STATE_COMPLETED"
    )


def test_a2a_streaming_carries_usage_and_progress_metadata(
    tmp_path: Path,
) -> None:
    response = _client(tmp_path).post(
        "/a2a",
        json={**_message(), "method": "SendStreamingMessage"},
        headers={"A2A-Version": "1.0", "Accept": "text/event-stream", **ALICE},
    )
    events: list[dict[str, Any]] = [
        json.loads(line.removeprefix("data: "))
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]
    metadata = next(
        event["result"]["statusUpdate"]["metadata"]
        for event in events
        if "statusUpdate" in event.get("result", {})
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert metadata[USAGE_URN] == {
        "estimatedUsd": 0.0,
        "estimatedCny": 0.0,
        "cnyPerUsd": 6.0,
        "modelCalls": 0,
        "unpricedCalls": 0,
        "inputTokens": 0,
        "outputTokens": 0,
        "cacheReadTokens": 0,
        "cacheWriteTokens": 0,
    }
    assert metadata[PROGRESS_URN]["stepId"] == "a2a"
    assert metadata[PROGRESS_URN]["tool"] == "a2a"
    assert metadata[PROGRESS_URN]["state"] == "running"


class _Storage:
    def __init__(self) -> None:
        self.agents: dict[str, list[AgentRecord]] = {
            AGENTSCOPE_USER_ID: [
                AgentRecord(
                    id="agent-1",
                    user_id=AGENTSCOPE_USER_ID,
                    data=AgentData(id="agent-1", name="meerkat"),
                ),
            ],
        }
        self.credentials: dict[str, dict[str, OpenAICredential]] = {
            AGENTSCOPE_USER_ID: {
                MEERKAT_MODEL_CREDENTIAL_ID: OpenAICredential(
                    id=MEERKAT_MODEL_CREDENTIAL_ID,
                    name="Meerkat model",
                    api_key="contract-api-key",
                    base_url=MEERKAT_MODEL_BASE_URL,
                ),
            },
        }
        self.sessions: dict[tuple[str, str, str], SimpleNamespace] = {}
        self.messages: dict[tuple[str, str, str], AssistantMsg] = {}

    async def list_agents(self, owner: str) -> list[AgentRecord]:
        return self.agents[owner]

    async def get_agent(
        self,
        owner: str,
        agent_id: str,
    ) -> AgentRecord | None:
        return next(
            (agent for agent in self.agents[owner] if agent.id == agent_id),
            None,
        )

    async def upsert_agent(
        self,
        owner: str,
        agent: AgentRecord,
    ) -> AgentRecord:
        agents = self.agents.setdefault(owner, [])
        self.agents[owner] = [
            current if current.id != agent.id else agent for current in agents
        ]
        return agent

    async def get_credential(
        self,
        owner: str,
        credential_id: str,
    ) -> OpenAICredential | None:
        return self.credentials.get(owner, {}).get(credential_id)

    async def upsert_credential(
        self,
        owner: str,
        credential_data: OpenAICredential,
    ) -> str:
        credentials = self.credentials.setdefault(owner, {})
        credentials[credential_data.id] = credential_data
        return credential_data.id

    async def upsert_session(
        self,
        user_id: str,
        agent_id: str,
        config: object,
        state: object | None = None,
        session_id: str | None = None,
    ) -> SimpleNamespace:
        del state
        session_id = session_id or uuid4().hex
        key = (user_id, agent_id, session_id)
        if key not in self.sessions:
            self.sessions[key] = SimpleNamespace(
                id=session_id,
                agent_id=agent_id,
                config=config,
                state=SimpleNamespace(context=[], reply_id=""),
            )
        return self.sessions[key]

    async def get_session(
        self,
        owner: str,
        agent_id: str,
        session_id: str,
    ) -> SimpleNamespace | None:
        return self.sessions.get((owner, agent_id, session_id))

    async def upsert_message(
        self,
        owner: str,
        session_id: str,
        msg: AssistantMsg,
    ) -> None:
        self.messages[(owner, session_id, msg.id)] = msg

    async def get_message(
        self,
        owner: str,
        session_id: str,
        message_id: str,
    ) -> AssistantMsg | None:
        return self.messages.get((owner, session_id, message_id))


class _ChatService:
    def __init__(self, storage: _Storage) -> None:
        self.storage = storage

    async def run(
        self,
        user_id: str,
        session_id: str,
        agent_id: str,
        input_msg: object,
    ) -> None:
        del input_msg
        reply = AssistantMsg(
            name="agent",
            content="contract reply",
            finished_reason=ReplyFinishedReason.COMPLETED,
        )
        session = self.storage.sessions[(user_id, agent_id, session_id)]
        session.state.context.append(reply)
        session.state.reply_id = reply.id
        await self.storage.upsert_message(user_id, session_id, reply)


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


class _CustomizationWorkspace:
    def __init__(self) -> None:
        self.skills: list[Skill] = []

    async def list_skills(self, *, agent_id: str) -> list[Skill]:
        del agent_id
        return list(self.skills)

    async def remove_skill(
        self,
        name: str,
        *,
        agent_id: str,
    ) -> None:
        del agent_id
        self.skills = [skill for skill in self.skills if skill.name != name]


class _CustomizationWorkspaceManager:
    def __init__(self, workspace: _CustomizationWorkspace) -> None:
        self.workspace = workspace

    async def get_workspace(
        self,
        user_id: str,
        agent_id: str,
        session_id: str,
    ) -> _CustomizationWorkspace:
        del user_id, agent_id, session_id
        return self.workspace


class _CustomizationWorkspaceService:
    def __init__(self, workspace: _CustomizationWorkspace) -> None:
        self.workspace = workspace

    async def resolve(
        self,
        *_args: object,
        **_kwargs: object,
    ) -> _Workspace:
        return _Workspace()

    async def install_skill(
        self,
        workspace: _CustomizationWorkspace,
        stream: AsyncIterator[bytes],
        archive_format: str,
        name: str,
        *,
        agent_id: str,
    ) -> None:
        del archive_format, agent_id
        async for _chunk in stream:
            pass
        workspace.skills.append(
            Skill(
                name=name,
                description="Does work",
                dir="",
                markdown="",
                updated_at=0.0,
            ),
        )


class _RuntimeWorkspace:
    """Minimal workspace that records MCP mounting."""

    def __init__(self) -> None:
        self.mcps: dict[tuple[str, str], list[Any]] = {}
        self.events: list[tuple] = []

    async def list_mcps(
        self,
        *,
        agent_id: str,
        session_id: str,
    ) -> list[Any]:
        self.events.append(("list_mcps", agent_id, session_id))
        return self.mcps.setdefault((agent_id, session_id), [])

    async def add_mcp(
        self,
        client: Any,
        *,
        agent_id: str,
        session_id: str,
    ) -> Any:
        self.events.append(("add_mcp", client.name, agent_id, session_id))
        self.mcps.setdefault((agent_id, session_id), []).append(client)
        return client


class _RuntimeWorkspaceService:
    """Minimal workspace service that records runtime resolution."""

    def __init__(self) -> None:
        self.workspaces: dict[tuple[str, str], _RuntimeWorkspace] = {}

    async def resolve(
        self,
        user_id: str,
        agent_id: str,
        session_id: str,
    ) -> _RuntimeWorkspace:
        key = (agent_id, session_id)
        if key not in self.workspaces:
            self.workspaces[key] = _RuntimeWorkspace()
        self.workspaces[key].events.append(
            ("resolve", user_id, agent_id, session_id),
        )
        return self.workspaces[key]


def _thread_client(tmp_path: Path) -> TestClient:
    storage = _Storage()
    app = FastAPI()
    app.state.storage = storage
    app.state.chat_service = _ChatService(storage)
    app.state.session_service = _SessionService()
    app.state.workspace_service = _WorkspaceService()
    return TestClient(create_meerkat_app(app, _config(tmp_path)))


def test_threads_return_replies_and_isolate_owners(tmp_path: Path) -> None:
    client = _thread_client(tmp_path)
    response = client.post(
        "/threads/thread-1/messages",
        json={"text": "hello"},
        headers=ALICE,
    )
    other_owner = client.get("/threads/thread-1/updates", headers=BOB)

    assert response.status_code == 200
    assert response.json() == {
        "reply": "contract reply",
        "files": [],
        "working": False,
    }
    assert other_owner.status_code == 404


def _oversized_file(path: Path, size: int) -> None:
    path.touch()
    with path.open("r+b") as handle:
        handle.truncate(size)


def test_attachments_enforce_count_and_byte_limits(tmp_path: Path) -> None:
    client = _thread_client(tmp_path)
    eleven_files = [
        ("files", (f"file-{number}.txt", b"x", "text/plain"))
        for number in range(11)
    ]
    too_many = client.post(
        "/threads/thread-1/attachments",
        files=eleven_files,
        headers=ALICE,
    )
    accepted = client.post(
        "/threads/thread-1/attachments",
        files=eleven_files[:10],
        headers=ALICE,
    )
    oversized = tmp_path / "oversized.bin"
    _oversized_file(oversized, 200 * 1024 * 1024 + 1)
    with oversized.open("rb") as handle:
        too_large = client.post(
            "/threads/thread-1/attachments",
            files={"files": ("oversized.bin", handle)},
            headers=ALICE,
        )

    assert too_many.status_code == 413
    assert accepted.status_code == 200
    assert len(accepted.json()["paths"]) == 10
    assert too_large.status_code == 413


def _skill_zip(files: dict[str, bytes]) -> tuple[str, BytesIO, str]:
    archive = BytesIO()
    with ZipFile(archive, "w", ZIP_DEFLATED) as zip_file:
        for filename, content in files.items():
            zip_file.writestr(filename, content)
    archive.seek(0)
    return "skill.zip", archive, "application/zip"


def _skill_md(name: str) -> bytes:
    return (
        f"---\nname: {name}\ndescription: Does work\n---\n" "# Skill\n"
    ).encode("utf-8")


def test_skill_zips_enforce_size_and_file_count_limits(
    tmp_path: Path,
) -> None:
    client = _client(tmp_path)
    oversized = tmp_path / "skill.zip"
    _oversized_file(oversized, 64 * 1024 * 1024 + 1)
    with oversized.open("rb") as handle:
        too_large = client.put(
            "/api/customizations/skills/contract-skill",
            files={"file": ("skill.zip", handle, "application/zip")},
            headers=MANAGEMENT,
        )
    too_many_files = {
        **{f"file-{number}.txt": b"x" for number in range(512)},
        "SKILL.md": _skill_md("contract-skill"),
    }
    too_many = client.put(
        "/api/customizations/skills/contract-skill",
        files={"file": _skill_zip(too_many_files)},
        headers=MANAGEMENT,
    )
    valid = client.put(
        "/api/customizations/skills/contract-skill",
        files={"file": _skill_zip({"SKILL.md": _skill_md("contract-skill")})},
        headers=MANAGEMENT,
    )
    status = client.get("/api/customizations", headers=MANAGEMENT)

    assert too_large.status_code == 413
    assert too_many.status_code == 422
    assert valid.status_code == 200
    assert valid.json() == {"restart_required": True}
    assert status.json()["skills"] == [
        {
            "name": "contract-skill",
            "description": "Does work",
            "editable": True,
        },
    ]


def test_customizations_use_portal_and_admin_auth_boundaries(
    tmp_path: Path,
) -> None:
    client = _client(tmp_path)
    api_without_token = client.get("/api/customizations")
    admin_without_token = client.get("/admin/customizations")
    api_with_caller_token = client.get("/api/customizations", headers=ALICE)
    admin_with_caller_token = client.get(
        "/admin/customizations",
        headers=ALICE,
    )
    api_with_management = client.get("/api/customizations", headers=MANAGEMENT)
    admin_with_management = client.get(
        "/admin/customizations",
        headers=MANAGEMENT,
    )

    assert api_without_token.status_code == 200
    assert admin_without_token.status_code == 401
    assert api_with_caller_token.status_code == 200
    assert admin_with_caller_token.status_code == 401
    assert api_with_management.status_code == 200
    assert admin_with_management.status_code == 200
    assert api_with_management.json() == admin_with_management.json()


def test_customization_writes_report_restart_required(
    tmp_path: Path,
) -> None:
    client = _client(tmp_path)
    response = client.put(
        "/api/customizations/prompt",
        json={"text": "Answer carefully."},
        headers=MANAGEMENT,
    )
    admin_status = client.get("/admin/customizations", headers=MANAGEMENT)

    assert response.status_code == 200
    assert response.json() == {"restart_required": True}
    assert admin_status.json()["prompt"] == "Answer carefully."


def test_runtime_mounting_persists_across_new_sessions(
    tmp_path: Path,
) -> None:
    client = _client(tmp_path)
    service = _RuntimeWorkspaceService()
    client.app.state.workspace_service = service
    mcp = client.put(
        "/api/customizations/mcp",
        json={"text": MCP_TOML},
        headers=MANAGEMENT,
    )
    thread = client.post(
        "/threads/thread-1/messages",
        json={"text": "hello"},
        headers=ALICE,
    )
    a2a = _send(client)

    assert mcp.status_code == 200
    assert thread.status_code == 200
    assert a2a["result"]["task"]["status"]["state"] == ("TASK_STATE_COMPLETED")
    assert len(service.workspaces) == 2
    for workspace in service.workspaces.values():
        mounted_mcps = [
            mcp_client
            for mounted in workspace.mcps.values()
            for mcp_client in mounted
        ]
        assert [mcp_client.name for mcp_client in mounted_mcps] == [
            "remote",
        ]
    assert threads_surface.mount_runtime is a2a_surface.mount_runtime


def test_runtime_mounting_is_idempotent_for_repeated_runs(
    tmp_path: Path,
) -> None:
    client = _client(tmp_path)
    service = _RuntimeWorkspaceService()
    client.app.state.workspace_service = service
    mcp = client.put(
        "/api/customizations/mcp",
        json={"text": MCP_TOML},
        headers=MANAGEMENT,
    )
    first = client.post(
        "/threads/thread-1/messages",
        json={"text": "hello"},
        headers=ALICE,
    )
    second = client.post(
        "/threads/thread-1/messages",
        json={"text": "hello again"},
        headers=ALICE,
    )

    assert mcp.status_code == 200
    assert first.status_code == 200
    assert second.status_code == 200
    assert len(service.workspaces) == 1
    workspace = next(iter(service.workspaces.values()))
    session_id = next(iter(workspace.mcps))[1]
    assert len(next(iter(workspace.mcps.values()))) == 1
    assert (
        workspace.events.count(
            ("add_mcp", "remote", "agent-1", session_id),
        )
        == 1
    )


def test_http_thread_and_a2a_use_same_runtime_mounting_path() -> None:
    assert threads_surface.mount_runtime is a2a_surface.mount_runtime
