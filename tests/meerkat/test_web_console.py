# -*- coding: utf-8 -*-
"""Web Console compatibility route contract."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pytest import MonkeyPatch

from meerkat import MeerkatConfig, create_meerkat_app


def _config() -> MeerkatConfig:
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


def test_web_console_returns_html_redirect(
    monkeypatch: MonkeyPatch,
) -> None:
    """Portal receives an HTML entry that forwards to the Web Console."""
    monkeypatch.setenv(
        "MEERKAT_WEB_CONSOLE_URL",
        "http://console.example/",
    )
    app = create_meerkat_app(FastAPI(), _config())

    response = TestClient(app).get("/web_console")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "http://console.example/" in response.text
