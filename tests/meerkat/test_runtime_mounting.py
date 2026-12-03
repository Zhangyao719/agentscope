# -*- coding: utf-8 -*-
"""Tests for persisted MCP runtime mounting."""

import asyncio
import logging
from collections.abc import AsyncIterator
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from agentscope.skill import Skill

from agentscope.mcp import HttpMCPConfig, MCPClient, StdioMCPConfig
from meerkat.config import MeerkatConfig
from meerkat.surfaces.design_agent_compat.runtime_mounting import (
    mount_runtime,
    mount_mcps,
    mount_skills,
    parse_mcp_config,
)
import test_a2a
import test_threads
from meerkat.config import AGENTSCOPE_USER_ID
from meerkat.surfaces.design_agent_compat import a2a as a2a_surface
from meerkat.surfaces.design_agent_compat import threads as threads_surface

from fastapi.testclient import TestClient


def test_parse_mcp_config_maps_http_sse_and_stdio() -> None:
    """HTTP, SSE, and STDIO servers map to AgentScope clients."""

    clients = parse_mcp_config(
        """
        [servers.http]
        transport = "http"
        url = "https://example.com/mcp"
        timeout = 30

        [servers.sse]
        transport = "sse"
        url = "https://example.com/sse"

        [servers.local]
        transport = "stdio"
        command = ["python", "-m", "example_mcp"]
        """,
    )

    assert [client.name for client in clients] == [
        "http",
        "sse",
        "local",
    ]
    assert isinstance(clients[0].mcp_config, HttpMCPConfig)
    assert clients[0].mcp_config.url == "https://example.com/mcp"
    assert clients[0].mcp_config.timeout == 30
    assert isinstance(clients[1].mcp_config, HttpMCPConfig)
    assert clients[1].mcp_config.url == "https://example.com/sse"
    assert isinstance(clients[2].mcp_config, StdioMCPConfig)
    assert clients[2].mcp_config.command == "python"
    assert clients[2].mcp_config.args == ["-m", "example_mcp"]


def test_parse_mcp_config_rejects_unknown_transport() -> None:
    """Unknown transports are rejected."""

    with pytest.raises(ValueError, match="unknown MCP transport 'ftp'"):
        parse_mcp_config(
            """
            [servers.remote]
            transport = "ftp"
            url = "https://example.com/mcp"
            """,
        )


class RecordingWorkspace:
    """Minimal workspace that records MCP calls."""

    def __init__(self, existing: list[MCPClient]) -> None:
        self.existing = existing
        self.added: list[MCPClient] = []
        self.listed_with: tuple[str, str] | None = None
        self.added_with: tuple[str, str] | None = None

    async def list_mcps(
        self,
        *,
        agent_id: str,
        session_id: str,
    ) -> list[MCPClient]:
        """Return the preconfigured MCP clients."""

        self.listed_with = (agent_id, session_id)
        return self.existing

    async def add_mcp(
        self,
        client: MCPClient,
        *,
        agent_id: str,
        session_id: str,
    ) -> MCPClient:
        """Record and accept a new MCP client."""

        self.added_with = (agent_id, session_id)
        self.added.append(client)
        return client


def test_mount_mcps_skips_existing_names() -> None:
    """Only MCP names missing from the workspace are mounted."""

    existing = MCPClient(
        name="http",
        is_stateful=False,
        mcp_config=HttpMCPConfig(url="https://old.example/mcp"),
    )
    new = MCPClient(
        name="local",
        is_stateful=True,
        mcp_config=StdioMCPConfig(command="python", args=["-m", "mcp"]),
    )
    workspace = RecordingWorkspace([existing])

    asyncio.run(
        mount_mcps(
            workspace,
            [existing, new],
            agent_id="agent",
            session_id="session",
        ),
    )

    assert workspace.listed_with == ("agent", "session")
    assert workspace.added_with == ("agent", "session")
    assert workspace.added == [new]


class RecordingSkillWorkspace:
    """Minimal workspace that records skill listing."""

    def __init__(self, existing: list[Skill]) -> None:
        self.existing = existing
        self.listed_with: str | None = None

    async def list_skills(self, *, agent_id: str) -> list[Skill]:
        """Return the preconfigured skills."""

        self.listed_with = agent_id
        return self.existing


class RecordingSkillService:
    """Minimal service that records skill installs."""

    def __init__(self) -> None:
        self.installed: list[tuple[bytes, str, str, str | None]] = []

    async def install_skill(
        self,
        _workspace: RecordingSkillWorkspace,
        stream: AsyncIterator[bytes],
        archive_format: str,
        name: str,
        *,
        agent_id: str | None = None,
    ) -> None:
        """Record the archive and installation arguments."""

        content = b""
        async for chunk in stream:
            content += chunk
        self.installed.append((content, archive_format, name, agent_id))


def _skill_config(tmp_path: Path) -> MeerkatConfig:
    return MeerkatConfig(
        a2a_name="meerkat",
        a2a_version="0.0.1",
        a2a_url="http://127.0.0.1:8000",
        caller_tokens={},
        management_token=None,
        nacos_url=None,
        nacos_namespace="",
        nacos_username=None,
        nacos_password=None,
        price_table_path=tmp_path / "prices.toml",
        cny_per_usd=6.0,
    )


def _write_skill_zip(folder: Path, name: str) -> bytes:
    archive = BytesIO()
    with ZipFile(archive, "w", ZIP_DEFLATED) as zip_file:
        zip_file.writestr(
            f"{name}/SKILL.md",
            f"---\nname: {name}\ndescription: Does work\n---\n".encode(),
        )
    content = archive.getvalue()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.zip").write_bytes(content)
    return content


def test_mount_skills_installs_new_customization_zips(
    tmp_path: Path,
) -> None:
    """Only skill ZIP names missing from the workspace are installed."""

    folder = tmp_path / "customizations" / "skills"
    first = _write_skill_zip(folder, "first-skill")
    second = _write_skill_zip(folder, "second-skill")
    _write_skill_zip(folder, "existing-skill")
    workspace = RecordingSkillWorkspace(
        [
            Skill(
                name="existing-skill",
                description="",
                dir="",
                markdown="",
                updated_at=0.0,
            ),
        ],
    )
    service = RecordingSkillService()

    asyncio.run(
        mount_skills(
            service,
            workspace,
            _skill_config(tmp_path),
            agent_id="agent",
        ),
    )

    assert workspace.listed_with == "agent"
    assert [
        (item[0], item[1], item[2], item[3]) for item in service.installed
    ] == [
        (first, "zip", "first-skill", "agent"),
        (second, "zip", "second-skill", "agent"),
    ]


class RuntimeRecordingWorkspace:
    """Record mounting calls while satisfying the workspace boundary."""

    def __init__(self, events: list) -> None:
        self.events = events

    async def list_mcps(
        self,
        *,
        agent_id: str,
        session_id: str,
    ) -> list[MCPClient]:
        self.events.append(("list_mcps", agent_id, session_id))
        return []

    async def add_mcp(
        self,
        client: MCPClient,
        *,
        agent_id: str,
        session_id: str,
    ) -> MCPClient:
        self.events.append(("add_mcp", client.name, agent_id, session_id))
        return client

    async def list_skills(self, *, agent_id: str) -> list[Skill]:
        self.events.append(("list_skills", agent_id))
        return []


class RuntimeRecordingService:
    """Record workspace resolution and skill installation."""

    def __init__(self, events: list) -> None:
        self.events = events
        self.workspaces: dict[
            tuple[str, str],
            RuntimeRecordingWorkspace,
        ] = {}

    async def resolve(
        self,
        user_id: str,
        agent_id: str,
        session_id: str,
    ) -> RuntimeRecordingWorkspace:
        key = (agent_id, session_id)
        if key not in self.workspaces:
            self.workspaces[key] = RuntimeRecordingWorkspace(self.events)
        self.workspaces[key].events.append(
            ("resolve", user_id, agent_id, session_id),
        )
        return self.workspaces[key]

    async def install_skill(
        self,
        workspace: RuntimeRecordingWorkspace,
        stream: AsyncIterator[bytes],
        archive_format: str,
        name: str,
        *,
        agent_id: str,
    ) -> None:
        async for _chunk in stream:
            pass
        workspace.events.append(
            ("install_skill", archive_format, name, agent_id),
        )


def _write_runtime_customizations(config: MeerkatConfig) -> None:
    folder = config.price_table_path.parent / "customizations"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "mcp.toml").write_text(
        """
        [servers.remote]
        transport = "http"
        url = "https://example.com/mcp"
        """,
        encoding="utf-8",
    )
    _write_skill_zip(folder / "skills", "runtime-skill")


def _record_run(chat: object, events: list) -> None:
    original = chat.run

    async def run(*args: object, **kwargs: object) -> None:
        events.append("run")
        await original(*args, **kwargs)

    chat.run = run


def test_http_thread_mounts_runtime_before_chat_service_run(
    tmp_path: Path,
) -> None:
    client, _storage, chat = test_threads._client(tmp_path)
    config = client.app.state.meerkat_config
    _write_runtime_customizations(config)
    events: list = []
    client.app.state.workspace_service = RuntimeRecordingService(events)
    _record_run(chat, events)

    assert threads_surface.mount_runtime is a2a_surface.mount_runtime
    response = client.post(
        "/threads/thread-1/messages",
        json={"text": "hello"},
        headers=test_threads.ALICE,
    )

    assert response.status_code == 200
    session_id = chat.calls[0][1]
    assert events == [
        (
            "resolve",
            AGENTSCOPE_USER_ID,
            "agent-1",
            session_id,
        ),
        ("list_mcps", "agent-1", session_id),
        ("add_mcp", "remote", "agent-1", session_id),
        ("list_skills", "agent-1"),
        ("install_skill", "zip", "runtime-skill", "agent-1"),
        "run",
    ]


def test_a2a_mounts_runtime_before_chat_service_run(
    tmp_path: Path,
) -> None:
    app, _storage, chat = test_a2a._app(tmp_path)
    config = app.state.meerkat_config
    _write_runtime_customizations(config)
    events: list = []
    app.state.workspace_service = RuntimeRecordingService(events)
    _record_run(chat, events)

    assert threads_surface.mount_runtime is a2a_surface.mount_runtime
    result = test_a2a._send(TestClient(app), test_a2a._message())

    session_id = chat.calls[0][1]
    assert (
        result["result"]["task"]["status"]["state"] == "TASK_STATE_COMPLETED"
    )
    assert events == [
        (
            "resolve",
            AGENTSCOPE_USER_ID,
            "agent-1",
            session_id,
        ),
        ("list_mcps", "agent-1", session_id),
        ("add_mcp", "remote", "agent-1", session_id),
        ("list_skills", "agent-1"),
        ("install_skill", "zip", "runtime-skill", "agent-1"),
        "run",
    ]


def test_corrupted_mcp_config_does_not_block_chat(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    folder = tmp_path / "customizations"
    folder.mkdir(parents=True)
    (folder / "mcp.toml").write_text(
        '[servers.remote]\ntransport = "http"\n',
        encoding="utf-8",
    )
    with caplog.at_level(logging.WARNING):
        client, _storage, chat = test_threads._client(tmp_path)
    events: list = []
    client.app.state.workspace_service = RuntimeRecordingService(events)
    _record_run(chat, events)

    response = client.post(
        "/threads/thread-1/messages",
        json={"text": "hello"},
        headers=test_threads.ALICE,
    )

    assert response.status_code == 200
    assert "Skipping unreadable or invalid MCP config" in caplog.text
    assert "add_mcp" not in [event[0] for event in events if event != "run"]
    assert events[-1] == "run"


def test_corrupted_skill_zip_does_not_block_startup_or_chat(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    skill_folder = tmp_path / "customizations" / "skills"
    skill_folder.mkdir(parents=True)
    (skill_folder / "broken-skill.zip").write_bytes(b"not a zip")
    with caplog.at_level(logging.WARNING):
        client, _storage, chat = test_threads._client(tmp_path)
    events: list = []
    client.app.state.workspace_service = RuntimeRecordingService(events)
    _record_run(chat, events)

    response = client.post(
        "/threads/thread-1/messages",
        json={"text": "hello"},
        headers=test_threads.ALICE,
    )

    assert response.status_code == 200
    assert "Skipping unreadable or invalid skill ZIP" in caplog.text
    assert "install_skill" not in [
        event[0] for event in events if event != "run"
    ]
    assert events[-1] == "run"


def test_mount_runtime_propagates_add_mcp_backend_error(
    tmp_path: Path,
) -> None:
    config = _skill_config(tmp_path)
    _write_runtime_customizations(config)
    events: list = []
    service = RuntimeRecordingService(events)

    class FailingWorkspace(RuntimeRecordingWorkspace):
        async def add_mcp(
            self,
            *_args: object,
            **_kwargs: object,
        ) -> MCPClient:
            raise RuntimeError("add_mcp failed")

    service.workspaces[("agent", "session")] = FailingWorkspace(events)

    with pytest.raises(RuntimeError, match="add_mcp failed"):
        asyncio.run(
            mount_runtime(
                SimpleNamespace(
                    state=SimpleNamespace(workspace_service=service),
                ),
                config,
                agent_id="agent",
                session_id="session",
            ),
        )


def test_mount_runtime_propagates_install_skill_backend_error(
    tmp_path: Path,
) -> None:
    config = _skill_config(tmp_path)
    _write_runtime_customizations(config)
    events: list = []

    class FailingService(RuntimeRecordingService):
        async def install_skill(
            self,
            *_args: object,
            **_kwargs: object,
        ) -> None:
            raise RuntimeError("install_skill failed")

    with pytest.raises(RuntimeError, match="install_skill failed"):
        asyncio.run(
            mount_runtime(
                SimpleNamespace(
                    state=SimpleNamespace(
                        workspace_service=FailingService(events),
                    ),
                ),
                config,
                agent_id="agent",
                session_id="session",
            ),
        )
