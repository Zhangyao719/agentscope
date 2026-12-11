# -*- coding: utf-8 -*-
"""Tests for Redis connection options in the agent service."""

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest


_MODULE = (
    Path(__file__).parents[2]
    / "examples"
    / "agent_service"
    / "redis_config.py"
)
_SERVICE = Path(__file__).parents[2] / "examples" / "agent_service"

_SUBPROCESS_CODE = """\
import json
import os

import agentscope.app.storage
from agentscope.app.storage import RedisStorage

captured = {}


def recording_storage(**kwargs):
    captured.update(kwargs)
    return RedisStorage(**kwargs)


agentscope.app.storage.RedisStorage = recording_storage
missing = ""
try:
    import main
except RuntimeError as exc:
    missing = str(exc)
else:
    raise AssertionError(
        "main import did not fail without AGENTSCOPE_REDIS_DB"
    )

os.environ["AGENTSCOPE_REDIS_DB"] = "3"
os.environ["AGENTSCOPE_REDIS_HOST"] = "redis.internal"
os.environ["AGENTSCOPE_REDIS_PORT"] = "6380"
import main

print(json.dumps({"missing": missing, "options": captured}))
"""


def _load_module() -> ModuleType:
    """Load the non-package example module by path."""
    spec = importlib.util.spec_from_file_location("redis_config_test", _MODULE)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_defaults_when_only_db_is_set() -> None:
    """Unset optional settings use the documented Redis defaults."""
    result = _load_module().redis_options_from_env(
        {"AGENTSCOPE_REDIS_DB": "0"},
    )

    assert result == {
        "host": "localhost",
        "port": 6379,
        "db": 0,
        "password": None,
    }


def test_reads_every_setting() -> None:
    """All Redis settings map to RedisStorage constructor arguments."""
    result = _load_module().redis_options_from_env(
        {
            "AGENTSCOPE_REDIS_HOST": "redis.internal",
            "AGENTSCOPE_REDIS_PORT": "6380",
            "AGENTSCOPE_REDIS_DB": "15",
            "AGENTSCOPE_REDIS_PASSWORD": "secret",
        },
    )

    assert result == {
        "host": "redis.internal",
        "port": 6380,
        "db": 15,
        "password": "secret",
    }


def test_blank_password_means_no_password() -> None:
    """A blank password must not be sent to Redis as a password."""
    result = _load_module().redis_options_from_env(
        {"AGENTSCOPE_REDIS_DB": "2", "AGENTSCOPE_REDIS_PASSWORD": ""},
    )

    assert result["password"] is None


def test_password_is_passed_through_verbatim() -> None:
    """Whitespace is part of an opaque Redis password."""
    result = _load_module().redis_options_from_env(
        {
            "AGENTSCOPE_REDIS_DB": "1",
            "AGENTSCOPE_REDIS_PASSWORD": "  secret  ",
        },
    )

    assert result["password"] == "  secret  "


@pytest.mark.parametrize("raw_db", [None, "", "   "])
def test_missing_db_fails(raw_db: str | None) -> None:
    """Redis requires an explicit logical database."""
    env = {} if raw_db is None else {"AGENTSCOPE_REDIS_DB": raw_db}

    with pytest.raises(RuntimeError, match="AGENTSCOPE_REDIS_DB is required"):
        _load_module().redis_options_from_env(env)


@pytest.mark.parametrize("raw_db", ["abc", "-1", "16"])
def test_invalid_db_fails(raw_db: str) -> None:
    """The logical database must be an integer from 0 through 15."""
    with pytest.raises(
        RuntimeError,
        match=("AGENTSCOPE_REDIS_DB must be an integer between 0 and 15"),
    ):
        _load_module().redis_options_from_env(
            {"AGENTSCOPE_REDIS_DB": raw_db},
        )


def test_invalid_port_fails() -> None:
    """A malformed port must fail startup and name the variable."""
    with pytest.raises(
        RuntimeError,
        match="AGENTSCOPE_REDIS_PORT must be an integer",
    ):
        _load_module().redis_options_from_env(
            {
                "AGENTSCOPE_REDIS_DB": "0",
                "AGENTSCOPE_REDIS_PORT": "63o0",
            },
        )


def test_reads_os_environ_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without an explicit mapping, settings come from the environment."""
    monkeypatch.setenv("AGENTSCOPE_REDIS_DB", "4")

    assert _load_module().redis_options_from_env()["db"] == 4


def test_main_builds_storage_from_environment() -> None:
    """main.py must pass parsed Redis options to its storage factory."""
    env = os.environ.copy()
    for key in list(env):
        if key.startswith("AGENTSCOPE_REDIS_"):
            del env[key]

    result = subprocess.run(
        [sys.executable, "-c", _SUBPROCESS_CODE],
        cwd=_SERVICE,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=180,
    )

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout.strip().splitlines()[-1])
    assert "AGENTSCOPE_REDIS_DB is required" in payload["missing"]
    assert payload["options"] == {
        "host": "redis.internal",
        "port": 6380,
        "db": 3,
        "password": None,
    }
