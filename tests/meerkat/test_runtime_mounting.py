# -*- coding: utf-8 -*-
"""Tests for persisted MCP runtime mounting."""

import asyncio
from collections.abc import AsyncIterator
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from agentscope.skill import Skill

from agentscope.mcp import HttpMCPConfig, MCPClient, StdioMCPConfig
from meerkat.config import MeerkatConfig
from meerkat.surfaces.design_agent_compat.runtime_mounting import (
    mount_mcps,
    mount_skills,
    parse_mcp_config,
)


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
