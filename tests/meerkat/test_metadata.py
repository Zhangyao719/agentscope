"""Design-agent usage and progress metadata contracts."""

from pathlib import Path

from agentscope.event import ModelCallEndEvent
from meerkat.surfaces.design_agent_compat.metadata import (
    PROGRESS_KEY,
    USAGE_KEY,
    ModelCall,
    UsageSummary,
    progress_metadata,
    usage_metadata,
)


def _event() -> ModelCallEndEvent:
    return ModelCallEndEvent(
        reply_id="reply",
        input_tokens=1_000_000,
        output_tokens=500_000,
        cache_input_tokens=30,
        cache_creation_input_tokens=20,
    )


def _summary(path: Path, model_name: str = "qwen-plus") -> UsageSummary:
    return UsageSummary(
        calls=(ModelCall.from_event(model_name, _event()),),
        price_table_path=path,
        cny_per_usd=6.0,
    )


def test_usage_metadata_matches_design_agent_contract(tmp_path: Path):
    price_path = tmp_path / "prices.toml"
    price_path.write_text(
        '[models."qwen-plus"]\n'
        "input_usd_per_million = 0.4\n"
        "output_usd_per_million = 0.8\n",
        encoding="utf-8",
    )
    metadata = usage_metadata(_summary(price_path))

    assert metadata == {
        USAGE_KEY: {
            "estimatedUsd": 0.8,
            "estimatedCny": 4.8,
            "cnyPerUsd": 6.0,
            "modelCalls": 1,
            "unpricedCalls": 0,
            "inputTokens": 1_000_000,
            "outputTokens": 500_000,
            "cacheReadTokens": 30,
            "cacheWriteTokens": 20,
        },
    }


def test_unpriced_call_increments_unpriced_calls(tmp_path: Path):
    metadata = usage_metadata(_summary(tmp_path / "prices.toml", "unknown"))

    assert metadata[USAGE_KEY]["unpricedCalls"] == 1
    assert metadata[USAGE_KEY]["estimatedUsd"] == 0.0
    assert metadata[USAGE_KEY]["estimatedCny"] == 0.0


def test_progress_metadata_matches_design_agent_contract():
    metadata = progress_metadata("step", "search", "running", 1.5)

    assert metadata == {
        PROGRESS_KEY: {
            "stepId": "step",
            "tool": "search",
            "state": "running",
            "elapsedSeconds": 1.5,
        },
    }


def test_missing_price_table_does_not_crash(tmp_path: Path):
    metadata = usage_metadata(_summary(tmp_path / "missing.toml"))

    assert metadata[USAGE_KEY]["unpricedCalls"] == 1
    assert metadata[USAGE_KEY]["modelCalls"] == 1
