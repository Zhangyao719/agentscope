# -*- coding: utf-8 -*-
"""The Meerkat AgentScope deployment launcher."""

import importlib.util
import json
import sys
import types
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pytest import MonkeyPatch


_LAUNCHER = (
    Path(__file__).parents[2]
    / "examples"
    / "agent_service"
    / "meerkat_main.py"
)


def test_meerkat_main_wraps_the_agent_scope_app(
    monkeypatch: MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The launcher installs Meerkat routes on the AgentScope app."""
    fake_main = types.ModuleType("main")
    fake_main.app = FastAPI()
    monkeypatch.setitem(sys.modules, "main", fake_main)
    monkeypatch.setenv("MEERKAT_A2A_NAME", "concept-positioning-agent")
    monkeypatch.setenv("MEERKAT_A2A_VERSION", "1.0.0")
    monkeypatch.setenv("MEERKAT_A2A_URL", "http://127.0.0.1:8766")
    monkeypatch.setenv(
        "MEERKAT_CALLER_TOKENS",
        json.dumps({"caller-token": "portal"}),
    )
    monkeypatch.setenv(
        "MEERKAT_PRICE_TABLE_PATH",
        str(tmp_path / "prices.toml"),
    )

    spec = importlib.util.spec_from_file_location(
        "meerkat_main_test",
        _LAUNCHER,
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert module.app is fake_main.app
    paths = {
        route.path for route in module.app.routes if hasattr(route, "path")
    }
    assert "/a2a" in paths

    response = TestClient(module.app).get("/health")
    assert response.status_code == 200
    assert response.json() == {
        "ok": True,
        "sandbox": "agentscope",
        "nacos": {"registered": False, "error": None},
    }
