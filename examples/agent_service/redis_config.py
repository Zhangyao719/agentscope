# -*- coding: utf-8 -*-
"""Redis connection options for the agent service."""

import os
from collections.abc import Mapping
from typing import Any


def redis_options_from_env(
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Read Redis connection settings, requiring an explicit database."""
    env = os.environ if env is None else env

    db_raw = env.get("AGENTSCOPE_REDIS_DB", "").strip()
    if not db_raw:
        raise RuntimeError("AGENTSCOPE_REDIS_DB is required")
    try:
        db = int(db_raw)
    except ValueError as exc:
        raise RuntimeError(
            "AGENTSCOPE_REDIS_DB must be an integer between 0 and 15, "
            f"got '{db_raw}'",
        ) from exc
    if not 0 <= db <= 15:
        raise RuntimeError(
            "AGENTSCOPE_REDIS_DB must be an integer between 0 and 15, "
            f"got '{db_raw}'",
        )

    port_raw = env.get("AGENTSCOPE_REDIS_PORT", "6379").strip()
    try:
        port = int(port_raw)
    except ValueError as exc:
        raise RuntimeError(
            f"AGENTSCOPE_REDIS_PORT must be an integer, got '{port_raw}'",
        ) from exc

    return {
        "host": env.get("AGENTSCOPE_REDIS_HOST", "localhost").strip(),
        "port": port,
        "db": db,
        "password": env.get("AGENTSCOPE_REDIS_PASSWORD") or None,
    }
