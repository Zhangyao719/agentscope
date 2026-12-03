# -*- coding: utf-8 -*-
"""Mount persisted MCP configuration into AgentScope workspaces."""

import tomllib
import logging
from collections.abc import AsyncIterator
from pathlib import Path
from urllib.parse import urlsplit

import aiofiles
from agentscope.app._service import WorkspaceService
from fastapi import FastAPI
from fastapi import HTTPException

from agentscope.mcp import (
    HttpMCPConfig,
    MCPClient,
    StdioMCPConfig,
)
from agentscope.workspace import WorkspaceBase
from meerkat.config import AGENTSCOPE_USER_ID, MeerkatConfig

_LOGGER = logging.getLogger(__name__)


def parse_mcp_config(text: str) -> list[MCPClient]:
    """Parse Meerkat MCP TOML into AgentScope clients."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError("MCP TOML is invalid") from exc
    servers = data.get("servers", {})
    if not isinstance(servers, dict):
        raise ValueError("MCP servers must be a TOML table")
    clients = []
    for name, config in servers.items():
        if not isinstance(config, dict):
            raise ValueError(f"MCP server {name!r} must be a TOML table")
        transport = config.get("transport")
        if not isinstance(transport, str) or transport not in {
            "http",
            "sse",
            "stdio",
        }:
            raise ValueError(f"unknown MCP transport {transport!r}")

        if transport == "stdio":
            command = config.get("command")
            if (
                not isinstance(command, list)
                or not command
                or not all(isinstance(part, str) and part for part in command)
            ):
                raise ValueError(f"MCP server {name!r} has an invalid command")
            command_name, *args = command
            mcp_config = StdioMCPConfig(command=command_name, args=args)
            client = MCPClient(
                name=name,
                is_stateful=True,
                mcp_config=mcp_config,
            )
        else:
            url = config.get("url")
            try:
                parsed_url = urlsplit(url)
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    f"MCP server {name!r} has an invalid URL",
                ) from exc
            if (
                not isinstance(url, str)
                or parsed_url.scheme not in {"http", "https"}
                or not parsed_url.hostname
            ):
                raise ValueError(f"MCP server {name!r} has an invalid URL")
            if "timeout" in config:
                timeout = config["timeout"]
                if (
                    isinstance(timeout, bool)
                    or not isinstance(timeout, (int, float))
                    or timeout <= 0
                ):
                    raise ValueError(
                        f"MCP server {name!r} has an invalid timeout",
                    )
            http_config = {"url": url}
            if "timeout" in config:
                http_config["timeout"] = config["timeout"]
            mcp_config = HttpMCPConfig(**http_config)
            client = MCPClient(
                name=name,
                is_stateful=False,
                mcp_config=mcp_config,
            )
        clients.append(client)
    return clients


async def mount_mcps(
    workspace: WorkspaceBase,
    clients: list[MCPClient],
    *,
    agent_id: str,
    session_id: str,
) -> None:
    """Mount clients that are not already declared for the session."""
    existing = {
        client.name
        for client in await workspace.list_mcps(
            agent_id=agent_id,
            session_id=session_id,
        )
    }
    for client in clients:
        if client.name not in existing:
            await workspace.add_mcp(
                client,
                agent_id=agent_id,
                session_id=session_id,
            )


async def _skill_stream(path: Path) -> AsyncIterator[bytes]:
    """Stream a skill archive without unpacking it."""
    async with aiofiles.open(path, "rb") as archive:
        while chunk := await archive.read(64 * 1024):
            yield chunk


async def mount_skills(
    workspace_service: WorkspaceService,
    workspace: WorkspaceBase,
    config: MeerkatConfig,
    *,
    agent_id: str,
) -> None:
    """Mount persisted skill ZIPs that the agent does not have yet."""
    folder = config.price_table_path.parent / "customizations" / "skills"
    existing = {
        skill.name for skill in await workspace.list_skills(agent_id=agent_id)
    }
    for path in sorted(folder.glob("*.zip")):
        name = path.stem
        if name in existing:
            continue
        try:
            from meerkat.surfaces.design_agent_compat.customizations import (
                _skill_description,
            )

            _skill_description(name, path.read_bytes())
        except (OSError, HTTPException) as exc:
            _LOGGER.warning(
                "Skipping unreadable or invalid skill ZIP %s: %s",
                path,
                exc,
            )
            continue
        await workspace_service.install_skill(
            workspace,
            _skill_stream(path),
            "zip",
            name,
            agent_id=agent_id,
        )


async def mount_runtime(
    app: FastAPI,
    config: MeerkatConfig,
    *,
    agent_id: str,
    session_id: str,
) -> None:
    """Mount persisted MCPs and skills for one chat run."""
    mcp_path = config.price_table_path.parent / "customizations" / "mcp.toml"
    clients = []
    if mcp_path.exists():
        try:
            clients = parse_mcp_config(
                mcp_path.read_text(encoding="utf-8"),
            )
        except (OSError, UnicodeError, ValueError) as exc:
            _LOGGER.warning(
                "Skipping unreadable or invalid MCP config %s: %s",
                mcp_path,
                exc,
            )
    workspace = await app.state.workspace_service.resolve(
        AGENTSCOPE_USER_ID,
        agent_id,
        session_id,
    )
    await mount_mcps(
        workspace,
        clients,
        agent_id=agent_id,
        session_id=session_id,
    )
    await mount_skills(
        app.state.workspace_service,
        workspace,
        config,
        agent_id=agent_id,
    )
