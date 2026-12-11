# -*- coding: utf-8 -*-
"""Meerkat compatibility configuration."""

import json
import math
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit


AGENTSCOPE_USER_ID = "meerkat"
ANONYMOUS_A2A_CALLER = "a2a-anonymous"


@dataclass(frozen=True)
class MeerkatConfig:
    """Configuration for Meerkat compatibility surfaces."""

    a2a_name: str
    a2a_version: str
    a2a_url: str
    caller_tokens: dict[str, str]
    management_token: str | None
    nacos_url: str | None
    nacos_namespace: str
    nacos_username: str | None
    nacos_password: str | None
    price_table_path: Path
    cny_per_usd: float
    a2a_allow_anonymous: bool = False


def _required(env: Mapping[str, str], key: str) -> str:
    value = env.get(key, "").strip()
    if not value:
        raise ValueError(f"{key} is required")
    return value


def _origin(env: Mapping[str, str], key: str) -> str:
    value = _required(env, key)
    parsed = urlsplit(value)
    has_credentials = bool(parsed.username or parsed.password)
    has_suffix = (
        parsed.path not in {"", "/"}
        or bool(parsed.query)
        or bool(parsed.fragment)
    )
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or has_credentials
        or has_suffix
    ):
        raise ValueError(f"{key} must be an http(s) origin without a path")
    return value.rstrip("/")


def _caller_tokens(env: Mapping[str, str]) -> dict[str, str]:
    raw = _required(env, "MEERKAT_CALLER_TOKENS")
    try:
        tokens = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("MEERKAT_CALLER_TOKENS must be JSON") from exc
    if not isinstance(tokens, dict) or not tokens:
        raise ValueError("MEERKAT_CALLER_TOKENS must be a non-empty object")
    result: dict[str, str] = {}
    for caller, token in tokens.items():
        if not isinstance(caller, str) or not caller.strip():
            raise ValueError("MEERKAT_CALLER_TOKENS callers must be non-empty")
        if not isinstance(token, str) or not token or not token.isascii():
            raise ValueError("MEERKAT_CALLER_TOKENS tokens must be ASCII")
        result[caller] = token
    return result


def _strict_bool(env: Mapping[str, str], key: str) -> bool:
    value = env.get(key, "false").strip().lower()
    if value not in {"true", "false"}:
        raise ValueError(f"{key} must be true or false")
    return value == "true"


def meerkat_config_from_env(
    env: Mapping[str, str] | None = None,
) -> MeerkatConfig:
    """Build deployment configuration from environment variables."""
    env = os.environ if env is None else env
    management_token = env.get("MEERKAT_MANAGEMENT_TOKEN", "").strip()
    if management_token and not management_token.isascii():
        raise ValueError("MEERKAT_MANAGEMENT_TOKEN must be ASCII")

    nacos_url = env.get("MEERKAT_NACOS_URL", "").strip() or None
    if nacos_url is not None:
        nacos_url = _origin(
            {"MEERKAT_NACOS_URL": nacos_url},
            "MEERKAT_NACOS_URL",
        )
        _required(env, "MEERKAT_NACOS_USERNAME")
        _required(env, "MEERKAT_NACOS_PASSWORD")
    nacos_namespace = env.get("MEERKAT_NACOS_NAMESPACE", "public").strip()
    if nacos_url and not nacos_namespace:
        raise ValueError("MEERKAT_NACOS_NAMESPACE must not be empty")

    try:
        cny_per_usd = float(env.get("MEERKAT_CNY_PER_USD", "6.708"))
    except ValueError as exc:
        raise ValueError("MEERKAT_CNY_PER_USD must be a number") from exc
    if not math.isfinite(cny_per_usd) or cny_per_usd <= 0:
        raise ValueError("MEERKAT_CNY_PER_USD must be positive")

    price_table = _required(env, "MEERKAT_PRICE_TABLE_PATH")
    return MeerkatConfig(
        a2a_name=_required(env, "MEERKAT_A2A_NAME"),
        a2a_version=_required(env, "MEERKAT_A2A_VERSION"),
        a2a_url=_origin(env, "MEERKAT_A2A_URL"),
        caller_tokens=_caller_tokens(env),
        management_token=management_token or None,
        nacos_url=nacos_url,
        nacos_namespace=nacos_namespace,
        nacos_username=env.get("MEERKAT_NACOS_USERNAME") or None,
        nacos_password=env.get("MEERKAT_NACOS_PASSWORD") or None,
        price_table_path=Path(price_table),
        cny_per_usd=cny_per_usd,
        a2a_allow_anonymous=_strict_bool(
            env,
            "MEERKAT_A2A_ALLOW_ANONYMOUS",
        ),
    )
