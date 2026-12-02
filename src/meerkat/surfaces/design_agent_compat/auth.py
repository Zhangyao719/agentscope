"""Bearer authentication for design-agent compatible surfaces."""

from contextvars import ContextVar
from secrets import compare_digest

from fastapi import FastAPI, Header, HTTPException, Request
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response

from meerkat.config import MeerkatConfig

_CONFIG: ContextVar[MeerkatConfig | None] = ContextVar(
    "meerkat_config",
    default=None,
)


def install_auth(app: FastAPI, config: MeerkatConfig) -> None:
    """Bind authentication configuration to requests handled by ``app``."""

    @app.middleware("http")
    async def bind_config(
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        token = _CONFIG.set(config)
        try:
            return await call_next(request)
        finally:
            _CONFIG.reset(token)


def _token(authorization: str | None) -> str | None:
    if authorization is None:
        return None
    scheme, _, token = authorization.partition(" ")
    return token if scheme.lower() == "bearer" and token else None


def _matches(token: str, expected_token: str) -> bool:
    return (
        token.isascii()
        and expected_token.isascii()
        and compare_digest(token, expected_token)
    )


def verify_caller_token(
    authorization: str | None = Header(default=None),
) -> str:
    """Return the caller bound to a valid Bearer caller token."""
    config = _CONFIG.get()
    token = _token(authorization)
    if config is None or token is None:
        raise HTTPException(status_code=401)

    for caller, expected_token in config.caller_tokens.items():
        if _matches(token, expected_token):
            return caller
    raise HTTPException(status_code=401)


def verify_management_token(
    authorization: str | None = Header(default=None),
) -> None:
    """Require the instance management Bearer token."""
    config = _CONFIG.get()
    token = _token(authorization)
    if (
        config is None
        or token is None
        or config.management_token is None
        or not _matches(token, config.management_token)
    ):
        raise HTTPException(status_code=401)
