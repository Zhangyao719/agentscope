"""Design-agent compatible health reporting."""

from fastapi import APIRouter, FastAPI
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from meerkat.config import MeerkatConfig


def install_health(app: FastAPI, config: MeerkatConfig) -> None:
    """Replace AgentScope health with the unauthenticated Meerkat report."""
    app.router.routes[:] = [
        route
        for route in app.router.routes
        if not (isinstance(route, APIRoute) and route.path == "/health")
    ]
    del config

    router = APIRouter(tags=["health"])

    @router.get("/health")
    def health() -> JSONResponse:
        return JSONResponse(
            {
                "ok": True,
                "sandbox": "agentscope",
                "nacos": {"registered": False, "error": None},
            }
        )

    app.include_router(router)
