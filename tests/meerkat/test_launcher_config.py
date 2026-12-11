# -*- coding: utf-8 -*-
"""Environment configuration for the Meerkat deployment launcher."""

import json
from pathlib import Path

import pytest

from meerkat import meerkat_config_from_env


def _env(tmp_path: Path) -> dict[str, str]:
    return {
        "MEERKAT_A2A_NAME": "concept-positioning-agent",
        "MEERKAT_A2A_VERSION": "1.0.0",
        "MEERKAT_A2A_URL": "http://fde.meerkatai.cn:18765",
        "MEERKAT_A2A_ALLOW_ANONYMOUS": "true",
        "MEERKAT_CALLER_TOKENS": json.dumps({"caller-token": "portal"}),
        "MEERKAT_MANAGEMENT_TOKEN": "management-token",
        "MEERKAT_NACOS_URL": "https://arc.meerkatai.cn",
        "MEERKAT_NACOS_NAMESPACE": "public",
        "MEERKAT_NACOS_USERNAME": "registry-user",
        "MEERKAT_NACOS_PASSWORD": "registry-password",
        "MEERKAT_PRICE_TABLE_PATH": str(tmp_path / "prices.toml"),
        "MEERKAT_CNY_PER_USD": "6.708",
    }


def test_config_from_env_uses_all_deployment_values(tmp_path: Path) -> None:
    """All deployment settings map into one Meerkat configuration."""
    config = meerkat_config_from_env(_env(tmp_path))

    assert config.a2a_name == "concept-positioning-agent"
    assert config.a2a_version == "1.0.0"
    assert config.a2a_url == "http://fde.meerkatai.cn:18765"
    assert config.a2a_allow_anonymous is True
    assert config.caller_tokens == {"caller-token": "portal"}
    assert config.management_token == "management-token"
    assert config.nacos_url == "https://arc.meerkatai.cn"
    assert config.nacos_namespace == "public"
    assert config.nacos_username == "registry-user"
    assert config.nacos_password == "registry-password"
    assert config.price_table_path == tmp_path / "prices.toml"
    assert config.cny_per_usd == 6.708


def test_nacos_requires_credentials_before_service_startup(
    tmp_path: Path,
) -> None:
    """A configured registry must not start without its password."""
    env = _env(tmp_path)
    del env["MEERKAT_NACOS_PASSWORD"]

    with pytest.raises(ValueError, match="MEERKAT_NACOS_PASSWORD"):
        meerkat_config_from_env(env)


def test_a2a_url_must_be_an_origin(tmp_path: Path) -> None:
    """The advertised A2A URL must not include the protocol path."""
    env = _env(tmp_path)
    env["MEERKAT_A2A_URL"] = "http://fde.meerkatai.cn:18765/a2a"

    with pytest.raises(ValueError, match="MEERKAT_A2A_URL"):
        meerkat_config_from_env(env)


def test_a2a_allow_anonymous_defaults_to_false(tmp_path: Path) -> None:
    """Anonymous A2A access stays off unless explicitly enabled."""
    env = _env(tmp_path)
    del env["MEERKAT_A2A_ALLOW_ANONYMOUS"]

    config = meerkat_config_from_env(env)

    assert config.a2a_allow_anonymous is False


def test_a2a_allow_anonymous_is_a_strict_bool(tmp_path: Path) -> None:
    """Only true/false are accepted for this security switch."""
    env = _env(tmp_path)
    env["MEERKAT_A2A_ALLOW_ANONYMOUS"] = "yes"

    with pytest.raises(
        ValueError,
        match="MEERKAT_A2A_ALLOW_ANONYMOUS must be true or false",
    ):
        meerkat_config_from_env(env)
