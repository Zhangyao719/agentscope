# -*- coding: utf-8 -*-
"""A2A usage fallback contracts."""

# pylint: disable=protected-access

from dataclasses import dataclass
from pathlib import Path

from fastapi import FastAPI
from agentscope.message import Usage

from meerkat import MeerkatConfig
from meerkat.surfaces.design_agent_compat.a2a import MeerkatA2AExecutor
from meerkat.surfaces.design_agent_compat.metadata import USAGE_KEY


@dataclass
class _Reply:
    usage: Usage


def test_a2a_metadata_falls_back_to_reply_usage(tmp_path: Path) -> None:
    """Reply usage keeps token accounting when replay events are trimmed."""
    price_path = tmp_path / "prices.toml"
    price_path.write_text(
        '[models."qwen-plus"]\n'
        "input_usd_per_million = 0.4\n"
        "output_usd_per_million = 0.8\n",
        encoding="utf-8",
    )
    config = MeerkatConfig(
        a2a_name="meerkat",
        a2a_version="0.0.1",
        a2a_url="http://127.0.0.1:8000",
        caller_tokens={"alice": "caller-token"},
        management_token=None,
        nacos_url=None,
        nacos_namespace="",
        nacos_username=None,
        nacos_password=None,
        price_table_path=price_path,
        cny_per_usd=6.0,
    )
    executor = MeerkatA2AExecutor(config, FastAPI())
    reply = _Reply(
        Usage(
            input_tokens=1_000_000,
            output_tokens=500_000,
            cache_input_tokens=30,
            cache_creation_input_tokens=20,
        ),
    )

    metadata = executor._metadata(
        "completed",
        0.0,
        events=(),
        reply=reply,
        model_name="qwen-plus",
    )
    usage = metadata[USAGE_KEY]

    assert usage["modelCalls"] == 1
    assert usage["inputTokens"] == 1_000_000
    assert usage["outputTokens"] == 500_000
    assert usage["cacheReadTokens"] == 30
    assert usage["cacheWriteTokens"] == 20
    assert usage["estimatedUsd"] == 0.8
    assert round(usage["estimatedCny"], 10) == 4.8
