"""Meerkat caller and management token authentication."""

from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from meerkat import MeerkatConfig
from meerkat.surfaces.design_agent_compat.auth import (
    install_auth,
    verify_caller_token,
    verify_management_token,
)


def _config() -> MeerkatConfig:
    return MeerkatConfig(
        a2a_name="meerkat",
        a2a_version="0.0.1",
        a2a_url="http://127.0.0.1:8000",
        caller_tokens={"alice": "caller-token"},
        management_token="management-token",
        nacos_url=None,
        nacos_namespace="",
        nacos_username=None,
        nacos_password=None,
        price_table_path=Path("price.json"),
        cny_per_usd=1.0,
    )


def _client() -> TestClient:
    app = FastAPI()
    install_auth(app, _config())

    @app.get("/caller")
    def caller(caller: str = Depends(verify_caller_token)) -> dict[str, str]:
        return {"caller": caller}

    @app.get("/management")
    def management(
        _: None = Depends(verify_management_token),
    ) -> dict[str, bool]:
        return {"ok": True}

    return TestClient(app)


def test_missing_caller_token_returns_401():
    response = _client().get("/caller")

    assert response.status_code == 401
    assert "caller-token" not in response.text


def test_invalid_caller_token_returns_401():
    response = _client().get(
        "/caller",
        headers={"Authorization": "Bearer wrong-token"},
    )

    assert response.status_code == 401
    assert "wrong-token" not in response.text


def test_non_ascii_caller_token_returns_401():
    response = _client().get(
        "/caller",
        headers={b"Authorization": b"Bearer \xff"},
    )

    assert response.status_code == 401
    assert "ÿ" not in response.text


def test_valid_caller_token_returns_caller():
    response = _client().get(
        "/caller",
        headers={"Authorization": "Bearer caller-token"},
    )

    assert response.status_code == 200
    assert response.json() == {"caller": "alice"}


def test_missing_management_token_returns_401():
    response = _client().get("/management")

    assert response.status_code == 401
    assert "management-token" not in response.text


def test_invalid_management_token_returns_401():
    response = _client().get(
        "/management",
        headers={"Authorization": "Bearer wrong-management-token"},
    )

    assert response.status_code == 401
    assert "wrong-management-token" not in response.text


def test_management_token_is_separate_from_caller_token():
    client = _client()

    with_management_on_caller = client.get(
        "/caller",
        headers={"Authorization": "Bearer management-token"},
    )
    with_caller_on_management = client.get(
        "/management",
        headers={"Authorization": "Bearer caller-token"},
    )
    with_management = client.get(
        "/management",
        headers={"Authorization": "Bearer management-token"},
    )

    assert with_management_on_caller.status_code == 401
    assert with_caller_on_management.status_code == 401
    assert with_management.status_code == 200
