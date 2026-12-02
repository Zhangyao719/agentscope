"""Design-agent usage and progress metadata contracts."""

from pathlib import Path

import pytest
from agentscope.event import ModelCallEndEvent
from meerkat.surfaces.design_agent_compat.metadata import (
    PROGRESS_KEY,
    PricedModelCallEvent,
    USAGE_KEY,
    ModelCall,
    UsageSummary,
    progress_metadata,
    usage_metadata,
)


def _event(model_name: str = "qwen-plus") -> ModelCallEndEvent:
    return PricedModelCallEvent(
        reply_id="reply",
        model_name=model_name,
        input_tokens=1_000_000,
        output_tokens=500_000,
        cache_input_tokens=30,
        cache_creation_input_tokens=20,
    )


def _summary(path: Path, model_name: str = "qwen-plus") -> UsageSummary:
    return UsageSummary(
        calls=(ModelCall.from_event(_event(model_name)),),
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
            "estimatedCny": 0.8 * 6.0,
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


def test_malformed_price_entries_are_unpriced(tmp_path: Path):
    price_path = tmp_path / "prices.toml"
    price_path.write_text(
        '[models."qwen-plus"]\n'
        'input_usd_per_million = "bad"\n'
        "output_usd_per_million = 0.8\n",
        encoding="utf-8",
    )
    metadata = usage_metadata(_summary(price_path))

    assert metadata[USAGE_KEY]["unpricedCalls"] == 1
    assert metadata[USAGE_KEY]["estimatedUsd"] == 0.0


@pytest.mark.parametrize(
    "value",
    ["nan", "inf", "-inf", "true"],
)
def test_non_finite_or_boolean_prices_are_unpriced(
    tmp_path: Path,
    value: str,
):
    price_path = tmp_path / "prices.toml"
    price_path.write_text(
        '[models."qwen-plus"]\n'
        f"input_usd_per_million = {value}\n"
        "output_usd_per_million = 0.8\n",
        encoding="utf-8",
    )
    metadata = usage_metadata(_summary(price_path))

    assert metadata[USAGE_KEY]["unpricedCalls"] == 1
    assert metadata[USAGE_KEY]["estimatedUsd"] == 0.0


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


def test_estimated_cny_is_exact_usd_multiplication(tmp_path: Path):
    price_path = tmp_path / "prices.toml"
    price_path.write_text(
        '[models."qwen-plus"]\n'
        "input_usd_per_million = 0.1\n"
        "output_usd_per_million = 0.2\n",
        encoding="utf-8",
    )
    summary = UsageSummary(
        calls=(
            ModelCall.from_event(
                PricedModelCallEvent(
                    reply_id="reply",
                    model_name="qwen-plus",
                    input_tokens=1_000_000,
                    output_tokens=1_000_000,
                ),
            ),
        ),
        price_table_path=price_path,
        cny_per_usd=3.0,
    )
    usage = usage_metadata(summary)[USAGE_KEY]

    assert usage["estimatedUsd"] == 0.1 + 0.2
    assert usage["estimatedCny"] == (0.1 + 0.2) * 3.0


def test_model_call_reads_model_name_from_event():
    call = ModelCall.from_event(_event("qwen-plus"))

    assert call.model_name == "qwen-plus"
