# -*- coding: utf-8 -*-
"""Meerkat compatibility health surface."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from meerkat import MeerkatConfig, create_meerkat_app


def _test_agent_app() -> FastAPI:
    """Build a minimal app with AgentScope's native health route."""
    app = FastAPI()

    @app.get("/health")
    def agent_health() -> dict[str, str]:
        return {"status": "ok"}

    return app


def _test_config() -> MeerkatConfig:
    """Provide the smallest valid compatibility configuration."""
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
        price_table_path=Path("price.json"),
        cny_per_usd=1.0,
    )


def test_health_is_unauthenticated_and_agent_scope_shape() -> None:
    """Public health keeps the design-agent response shape."""
    app = create_meerkat_app(_test_agent_app(), _test_config())
    response = TestClient(app).get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "ok": True,
        "sandbox": "agentscope",
        "nacos": {"registered": False, "error": None},
    }


def test_health_with_user_header_includes_web_console_probe_fields() -> None:
    """Web Console probes receive the AgentScope health fields."""
    app = create_meerkat_app(_test_agent_app(), _test_config())
    response = TestClient(app).get(
        "/health",
        headers={"X-User-ID": "meerkat"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["sandbox"] == "agentscope"
    assert body["version"] == app.version
    assert body["components"]["storage"] == "not_ready"
