# -*- coding: utf-8 -*-
"""Mount persisted MCP configuration into AgentScope workspaces."""

import tomllib

from agentscope.mcp import (
    HttpMCPConfig,
    MCPClient,
    StdioMCPConfig,
)
from agentscope.workspace import WorkspaceBase


def parse_mcp_config(text: str) -> list[MCPClient]:
    """Parse Meerkat MCP TOML into AgentScope clients."""
    servers = tomllib.loads(text).get("servers", {})
    clients = []
    for name, config in servers.items():
        transport = config.get("transport")
        if transport not in {"http", "sse", "stdio"}:
            raise ValueError(f"unknown MCP transport {transport!r}")

        if transport == "stdio":
            command, *args = config["command"]
            mcp_config = StdioMCPConfig(command=command, args=args)
            client = MCPClient(
                name=name,
                is_stateful=True,
                mcp_config=mcp_config,
            )
        else:
            http_config = {"url": config["url"]}
            if "timeout" in config:
                http_config["timeout"] = config["timeout"]
            mcp_config = HttpMCPConfig(
                **http_config,
            )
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
