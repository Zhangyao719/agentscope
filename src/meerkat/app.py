# -*- coding: utf-8 -*-
"""Application compatibility wrapper."""

import os

from fastapi import FastAPI
from fastapi.responses import HTMLResponse

from meerkat.config import MeerkatConfig
from meerkat.surfaces.design_agent_compat.health import install_health
from meerkat.surfaces.design_agent_compat.auth import install_auth
from meerkat.surfaces.design_agent_compat.customizations import (
    install_customizations,
)


def create_meerkat_app(agent_app: FastAPI, config: MeerkatConfig) -> FastAPI:
    """Install compatibility surfaces on an existing AgentScope app."""
    from meerkat.surfaces.design_agent_compat.threads import install_threads
    from meerkat.surfaces.design_agent_compat.a2a import install_a2a

    install_auth(agent_app, config)
    install_health(agent_app, config)
    install_threads(agent_app, config)
    install_a2a(agent_app, config)
    install_customizations(agent_app, config)

    web_console_url = os.getenv(
        "MEERKAT_WEB_CONSOLE_URL",
        "http://192.168.60.110:5173/",
    )

    @agent_app.get("/web_console", response_class=HTMLResponse)
    def web_console() -> HTMLResponse:
        return HTMLResponse(
            f"""
            <!doctype html>
            <meta http-equiv="refresh" content="0; url={web_console_url}">
            <p>Opening Web Console...</p>
            <a href="{web_console_url}">Open Web Console</a>
            """,
        )

    from meerkat.surfaces.design_agent_compat.nacos import install_nacos

    install_nacos(agent_app, config)
    return agent_app
