# -*- coding: utf-8 -*-
"""Nacos registration lifecycle contracts."""

import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
from urllib.parse import parse_qs
from typing import AsyncIterator, Callable

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pytest import MonkeyPatch

from meerkat import MeerkatConfig, create_meerkat_app
from meerkat.surfaces.design_agent_compat import nacos
from meerkat.surfaces.design_agent_compat.nacos import NacosRegistry


def _config(
    tmp_path: Path,
    *,
    nacos_url: str | None = "https://nacos.example",
) -> MeerkatConfig:
    return MeerkatConfig(
        a2a_name="meerkat",
        a2a_version="0.0.1",
        a2a_url="http://agent.example",
        caller_tokens={},
        management_token=None,
        nacos_url=nacos_url,
        nacos_namespace="test-namespace",
        nacos_username="application",
        nacos_password="test-only-password",
        price_table_path=tmp_path / "prices.toml",
        cny_per_usd=6.0,
    )


async def _registry_with_transport(
    config: MeerkatConfig,
    handler: Callable[[httpx.Request], httpx.Response],
) -> NacosRegistry:
    """Build a registry whose only replaced boundary is HTTP transport."""
    # pylint: disable=protected-access
    registry = NacosRegistry(config)
    await registry._client.aclose()
    registry._client = httpx.AsyncClient(
        base_url=registry._base_url,
        transport=httpx.MockTransport(handler),
    )
    return registry


def test_nacos_not_configured_keeps_health_ok(tmp_path: Path) -> None:
    """A missing Nacos URL leaves the local health endpoint usable."""
    app = create_meerkat_app(FastAPI(), _config(tmp_path, nacos_url=None))

    response = TestClient(app).get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "ok": True,
        "sandbox": "agentscope",
        "nacos": {"registered": False, "error": None},
    }


def test_nacos_error_is_reported_but_does_not_kill_app(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Nacos failures are reported without stopping the Agent service."""

    class FailingRegistry:
        """Registry double carrying an already-observed Nacos error."""

        def __init__(self, config: MeerkatConfig) -> None:
            self.config = config
            self.registered = False
            self.last_error = "NacosError:503"
            self.closed = False

        async def start(self) -> None:
            """Keep the lifecycle no-op for this app-level contract."""

        async def aclose(self) -> None:
            """Mark normal shutdown."""
            self.closed = True

    monkeypatch.setattr(nacos, "NacosRegistry", FailingRegistry)
    app = create_meerkat_app(FastAPI(), _config(tmp_path))

    with TestClient(app) as client:
        response = client.get("/health")

        assert response.status_code == 200
        assert response.json()["ok"] is True
        assert response.json()["nacos"] == {
            "registered": False,
            "error": "NacosError:503",
        }

        def unavailable(request: httpx.Request) -> httpx.Response:
            del request
            return httpx.Response(503, json={"code": 503})

        async def run() -> None:
            """Observe the real loop catching a Nacos outage."""
            registry = await _registry_with_transport(
                _config(tmp_path),
                unavailable,
            )
            await registry.start()
            for _ in range(100):
                if registry.last_error is not None:
                    break
                await asyncio.sleep(0)
            await registry.aclose()

            assert registry.registered is False
            assert registry.last_error == "NacosError:503"

        asyncio.run(run())


def test_register_publishes_agent_card_and_endpoint(
    tmp_path: Path,
) -> None:
    """Publish the AgentCard and register the exact JSONRPC endpoint."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        form = {
            key: values[0]
            for key, values in parse_qs(request.content.decode()).items()
        }
        if request.url.path == "/nacos/v3/auth/user/login":
            assert form == {
                "username": "application",
                "password": "test-only-password",
            }
            return httpx.Response(
                200,
                json={"accessToken": "registry-token", "tokenTtl": 60},
            )
        assert request.headers["accessToken"] == "registry-token"
        assert request.headers["Request-Module"] == "AI"
        if (
            request.method == "GET"
            and request.url.path == "/nacos/v3/client/ai/agents"
        ):
            return httpx.Response(404, json={"code": 404})
        if (
            request.method == "POST"
            and request.url.path == "/nacos/v3/client/ai/agents"
        ):
            interfaces = json.loads(form["callInterfaces"])
            assert interfaces[0]["protocol"] == "a2a"
            assert interfaces[0]["endpointSourceOrder"] == [
                "RUNTIME",
                "DECLARED",
            ]
            assert interfaces[0]["nativeDescriptor"]["name"] == "meerkat"
            assert (
                interfaces[0]["nativeDescriptor"]["supportedInterfaces"][0][
                    "url"
                ]
                == "http://agent.example"
            )
            return httpx.Response(
                200,
                json={"code": 0, "data": {"status": "online"}},
            )
        if request.method == "POST":
            assert form["namespaceId"] == "test-namespace"
            assert form["agentName"] == "meerkat"
            assert form["runtimeVersion"] == "0.0.1"
            assert form["versionRange"] == "[0.0.1]"
            assert json.loads(form["endpoints"]) == [
                {
                    "uri": "http://agent.example/a2a",
                    "transport": "JSONRPC",
                    "priority": 0,
                    "weight": 1.0,
                    "metadata": {},
                },
            ]
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {"heartbeatIntervalMillis": 250},
                },
            )
        return httpx.Response(
            200,
            json={"code": 0, "data": {"heartbeatIntervalMillis": 250}},
        )

    async def run() -> None:
        registry = await _registry_with_transport(
            _config(tmp_path),
            handler,
        )
        try:
            await registry.publish()
            await registry.register()
            await registry.heartbeat()

            assert registry.registered is True
            assert registry.interval == 0.25
            assert registry.last_error is None
        finally:
            await registry.aclose()

        heartbeat = [r for r in requests if r.method == "PUT"]
        assert len(heartbeat) == 1
        assert len({r.headers["X-Nacos-Client-Id"] for r in requests[1:]}) == 1

    asyncio.run(run())


def test_shutdown_deregisters_endpoint(tmp_path: Path) -> None:
    """Normal shutdown withdraws this publisher's endpoint batch."""
    deleted: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/nacos/v3/auth/user/login":
            return httpx.Response(200, json={"accessToken": "registry-token"})
        if request.method == "DELETE":
            deleted.append(request)
            return httpx.Response(200, json={"code": 0, "data": None})
        if request.method == "GET":
            return httpx.Response(404, json={"code": 404})
        return httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "status": "online",
                    "heartbeatIntervalMillis": 60_000,
                },
            },
        )

    async def run() -> None:
        registry = await _registry_with_transport(
            _config(tmp_path),
            handler,
        )
        try:
            await registry.publish()
            await registry.register()
            assert registry.registered is True
        finally:
            await registry.aclose()

        assert registry.registered is False
        assert len(deleted) == 1
        assert deleted[0].url.params["namespaceId"] == "test-namespace"
        assert deleted[0].url.params["agentName"] == "meerkat"
        assert deleted[0].url.params["protocol"] == "a2a"

    asyncio.run(run())


def test_malformed_json_deregistration_does_not_break_aclose(
    tmp_path: Path,
) -> None:
    """Malformed deregistration JSON cannot escape normal shutdown."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/nacos/v3/auth/user/login":
            return httpx.Response(
                200,
                json={"accessToken": "registry-token"},
            )
        assert request.method == "DELETE"
        return httpx.Response(
            200,
            content=b"{",
            headers={"Content-Type": "application/json"},
        )

    async def run() -> None:
        registry = await _registry_with_transport(
            _config(tmp_path),
            handler,
        )
        registry.registered = True
        await registry.aclose()

    asyncio.run(run())


def test_nacos_starts_when_agent_scope_has_custom_lifespan(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Nacos starts even when the wrapped app owns a custom lifespan."""

    class RecordingRegistry:
        """Registry double that records lifecycle calls."""

        def __init__(self, config: MeerkatConfig) -> None:
            self.config = config
            self.started = False
            self.closed = False
            self.registered = False
            self.last_error = None

        async def start(self) -> None:
            """Mark startup."""
            self.started = True

        async def aclose(self) -> None:
            """Mark shutdown."""
            self.closed = True

    @asynccontextmanager
    async def agent_scope_lifespan(app: FastAPI) -> AsyncIterator[None]:
        del app
        yield

    monkeypatch.setattr(nacos, "NacosRegistry", RecordingRegistry)
    app = FastAPI(lifespan=agent_scope_lifespan)

    wrapped = create_meerkat_app(app, _config(tmp_path))
    registry = wrapped.state.meerkat_nacos_registry
    assert isinstance(registry, RecordingRegistry)

    with TestClient(wrapped) as client:
        response = client.get("/health")

        assert response.status_code == 200
        assert registry.started is True
        assert registry.closed is False

    assert registry.closed is True
