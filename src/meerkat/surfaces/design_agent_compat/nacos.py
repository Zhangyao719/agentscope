# -*- coding: utf-8 -*-
"""Nacos 3.3 HTTP Agent registration lifecycle."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from typing import Any, AsyncIterator
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from a2a.server.request_handlers.response_helpers import agent_card_to_dict
from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from meerkat.config import MeerkatConfig
from meerkat.surfaces.design_agent_compat.a2a import _agent_card


_LOGGER = logging.getLogger(__name__)
_AGENTS = "/v3/client/ai/agents"


class NacosError(RuntimeError):
    """A Nacos response error identified only by its safe code."""

    def __init__(self, code: int) -> None:
        self.code = code
        super().__init__(f"Nacos request failed (code {code})")


def _response_json(response: httpx.Response) -> Any:
    """Decode JSON without exposing provider parser errors to shutdown."""
    try:
        return response.json()
    except ValueError as error:
        raise NacosError(response.status_code) from error


def _public_base(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("Nacos URL must be an http(s) origin")
    if not parsed.hostname:
        raise ValueError("Nacos URL must be an http(s) origin")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("Nacos URL must be an http(s) origin")
    if parsed.path not in {"", "/"}:
        raise ValueError("Nacos URL must be an http(s) origin")
    return url.rstrip("/")


class NacosRegistry:
    """Publish and maintain one Meerkat A2A endpoint in Nacos."""

    def __init__(self, config: MeerkatConfig) -> None:
        self.config = config
        self.card = _agent_card(config)
        self.client_id = str(uuid4())
        self._base_url = _public_base(config.nacos_url or "") + "/nacos"
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            timeout=15,
        )
        self.token = ""
        self.expires = 0.0
        self._auth_lock = asyncio.Lock()
        self.interval = 5.0
        self.registered = False
        self.last_error: str | None = None
        self._runner: asyncio.Task[None] | None = None

    async def _login(self) -> None:
        async with self._auth_lock:
            if self.token and time.monotonic() < self.expires:
                return
            response = await self._client.post(
                "/v3/auth/user/login",
                data={
                    "username": self.config.nacos_username or "",
                    "password": self.config.nacos_password or "",
                },
            )
            if response.status_code != 200:
                raise NacosError(response.status_code)
            data = _response_json(response)
            if not data.get("accessToken"):
                raise NacosError(int(data.get("code", -1)))
            self.token = data["accessToken"]
            self.expires = time.monotonic() + max(
                1,
                float(data.get("tokenTtl", 18000)) * 0.8,
            )

    async def request(
        self,
        method: str,
        path: str,
        *,
        data: dict[str, str] | None = None,
        params: dict[str, str] | None = None,
    ) -> Any:
        """Send one authenticated Nacos request, refreshing auth once."""
        for attempt in range(2):
            await self._login()
            response = await self._client.request(
                method,
                path,
                data=data,
                params=params,
                headers={
                    "accessToken": self.token,
                    "X-Nacos-Client-Id": self.client_id,
                    "Request-Module": "AI",
                },
            )
            body = (
                _response_json(response)
                if "json" in response.headers.get("content-type", "")
                else {}
            )
            code = int(body.get("code", response.status_code))
            if (
                response.status_code in {401, 403} or code in {401, 403}
            ) and attempt == 0:
                self.token = ""
                continue
            if response.is_error or code != 0:
                raise NacosError(code)
            return body.get("data")
        raise NacosError(403)

    def interfaces(self) -> list[dict[str, Any]]:
        """Return the Nacos AI interface descriptor for this AgentCard."""
        return [
            {
                "protocol": "a2a",
                "protocolVersion": "1.0",
                "descriptorMediaType": "application/json",
                "nativeDescriptor": agent_card_to_dict(self.card),
                "endpointSourceOrder": ["RUNTIME", "DECLARED"],
                "endpointSets": [],
            },
        ]

    async def publish(self) -> None:
        """Publish the immutable Agent definition when it is absent."""
        query = {
            "namespaceId": self.config.nacos_namespace,
            "agentName": self.config.a2a_name,
            "version": self.config.a2a_version,
        }
        try:
            existing = await self.request("GET", _AGENTS, params=query)
        except NacosError as error:
            if error.code not in {404, 20004, 30004}:
                raise
        else:
            interfaces = existing.get("callInterfaces", [])
            if (
                not interfaces
                or interfaces[0].get("nativeDescriptor")
                != self.interfaces()[0]["nativeDescriptor"]
            ):
                raise ValueError(
                    "Published Agent version differs; choose a new version",
                )
            return
        published = await self.request(
            "POST",
            _AGENTS,
            data={
                **query,
                "callInterfaces": json.dumps(self.interfaces()),
                "author": "agentscope",
                "changeDescription": "A2A interface",
                "autoSubmit": "true",
            },
        )
        if published.get("status") != "online":
            raise ValueError("Nacos definition is awaiting publication")

    async def register(self) -> None:
        """Register this process's complete /a2a endpoint batch."""
        info = await self.request(
            "POST",
            _AGENTS + "/endpoints",
            data={
                "namespaceId": self.config.nacos_namespace,
                "agentName": self.config.a2a_name,
                "protocol": "a2a",
                "runtimeVersion": self.config.a2a_version,
                "versionRange": f"[{self.config.a2a_version}]",
                "endpoints": json.dumps(
                    [
                        {
                            "uri": (
                                _public_base(self.config.a2a_url) + "/a2a"
                            ),
                            "transport": "JSONRPC",
                            "priority": 0,
                            "weight": 1.0,
                            "metadata": {},
                        },
                    ],
                ),
            },
        )
        self._liveness(info)
        self.registered = True
        self.last_error = None

    def _liveness(self, info: dict[str, Any]) -> None:
        interval = float(info["heartbeatIntervalMillis"]) / 1000
        if interval <= 0:
            raise ValueError("Invalid Nacos heartbeat interval")
        self.interval = interval

    async def heartbeat(self) -> None:
        """Refresh liveness and restore the endpoint after client loss."""
        try:
            self._liveness(
                await self.request("PUT", _AGENTS + "/endpoints/heartbeat"),
            )
        except NacosError as error:
            if error.code != 50404:
                raise
            await self.register()
        self.registered = True
        self.last_error = None

    async def deregister(self) -> None:
        """Withdraw this process's dynamic endpoint batch."""
        await self.request(
            "DELETE",
            _AGENTS + "/endpoints",
            params={
                "namespaceId": self.config.nacos_namespace,
                "agentName": self.config.a2a_name,
                "protocol": "a2a",
            },
        )
        self.registered = False

    async def start(self) -> None:
        """Start the background registration and heartbeat loop."""
        self._runner = asyncio.create_task(
            self._run(),
            name="nacos-registration",
        )

    async def _run(self) -> None:
        published = False
        retry = 1.0
        while True:
            try:
                if not published:
                    await self.publish()
                    published = True
                if not self.registered:
                    await self.register()
                else:
                    await self.heartbeat()
                retry = 1.0
                await asyncio.sleep(self.interval)
            except Exception as error:  # noqa: BLE001
                self.registered = False
                self.last_error = (
                    f"NacosError:{error.code}"
                    if isinstance(error, NacosError)
                    else type(error).__name__
                )
                _LOGGER.warning(
                    "Nacos registration unavailable: %s",
                    self.last_error,
                )
                await asyncio.sleep(retry)
                retry = min(retry * 2, 30)

    async def aclose(self) -> None:
        """Stop the loop, deregister, and close the Nacos client."""
        if self._runner:
            self._runner.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._runner
        try:
            await self.deregister()
        except (httpx.HTTPError, NacosError):
            _LOGGER.warning(
                "Nacos deregistration failed; endpoint will expire",
            )
        finally:
            await self._client.aclose()


def install_nacos(app: FastAPI, config: MeerkatConfig) -> None:
    """Attach Nacos lifecycle and report its state through health."""
    registry: NacosRegistry | None = None
    startup_error: str | None = None
    if config.nacos_url:
        try:
            registry = NacosRegistry(config)
        except ValueError:
            startup_error = "ValueError"
    app.state.meerkat_nacos_registry = registry
    app.state.meerkat_nacos_startup_error = startup_error

    app.router.routes[:] = [
        route for route in app.router.routes if not _is_health_route(route)
    ]
    router = APIRouter(tags=["health"])

    @router.get("/health")
    def health(request: Request) -> JSONResponse:
        registry = app.state.meerkat_nacos_registry
        error = app.state.meerkat_nacos_startup_error
        if registry is not None:
            error = registry.last_error
            registered = registry.registered
        else:
            registered = False
        payload = {
            "ok": True,
            "sandbox": "agentscope",
            "nacos": {
                "registered": registered,
                "error": error,
            },
        }
        if request.headers.get("x-user-id"):
            component_names = (
                "storage",
                "message_bus",
                "workspace_manager",
                "background_task_manager",
                "chat_run_registry",
                "scheduler_manager",
                "resource_access_service",
                "chat_service",
                "session_service",
            )
            components = {
                name: (
                    "ok"
                    if getattr(app.state, name, None) is not None
                    else "not_ready"
                )
                for name in component_names
            }
            payload.update(
                status=(
                    "ok"
                    if all(value == "ok" for value in components.values())
                    else "not_ready"
                ),
                version=app.version,
                components=components,
            )
        return JSONResponse(payload)

    app.include_router(router)
    if registry is not None:
        original_lifespan = app.router.lifespan_context

        @contextlib.asynccontextmanager
        async def meerkat_nacos_lifespan(
            app: FastAPI,
        ) -> AsyncIterator[None]:
            async with original_lifespan(app):
                await registry.start()
                try:
                    yield
                finally:
                    await registry.aclose()

        app.router.lifespan_context = meerkat_nacos_lifespan


def _is_health_route(route: Any) -> bool:
    if isinstance(route, APIRoute):
        return route.path == "/health"
    original_router = getattr(route, "original_router", None)
    return any(
        isinstance(nested, APIRoute) and nested.path == "/health"
        for nested in getattr(original_router, "routes", [])
    )
