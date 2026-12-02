"""Design-agent usage and progress metadata."""

import tomllib
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agentscope.event import ModelCallEndEvent

USAGE_KEY = "urn:design-agent:a2a:usage:v1"
PROGRESS_KEY = "urn:design-agent:a2a:progress:v1"


class PricedModelCallEvent(ModelCallEndEvent):
    """A model-call end event with the model name needed for pricing."""

    model_name: str


@dataclass(frozen=True)
class ModelCall:
    """The model fields needed to price one model call."""

    model_name: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int

    @classmethod
    def from_event(cls, event: PricedModelCallEvent) -> "ModelCall":
        return cls(
            model_name=event.model_name,
            input_tokens=event.input_tokens,
            output_tokens=event.output_tokens,
            cache_read_tokens=event.cache_input_tokens,
            cache_write_tokens=event.cache_creation_input_tokens,
        )


@dataclass(frozen=True)
class UsageSummary:
    """Model calls plus the instance-level pricing configuration."""

    calls: tuple[ModelCall, ...]
    price_table_path: Path
    cny_per_usd: float = 6.708


def _prices(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as file:
            return tomllib.load(file).get("models", {})
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def usage_metadata(calls: UsageSummary) -> dict:
    prices = _prices(calls.price_table_path)
    estimated_usd = 0.0
    unpriced_calls = 0
    input_tokens = 0
    output_tokens = 0
    cache_read_tokens = 0
    cache_write_tokens = 0

    for call in calls.calls:
        input_tokens += call.input_tokens
        output_tokens += call.output_tokens
        cache_read_tokens += call.cache_read_tokens
        cache_write_tokens += call.cache_write_tokens
        price = prices.get(call.model_name)
        try:
            raw_input = price["input_usd_per_million"]
            raw_output = price["output_usd_per_million"]
            if isinstance(raw_input, bool) or isinstance(raw_output, bool):
                raise ValueError
            input_usd = float(raw_input)
            output_usd = float(raw_output)
            if (
                input_usd < 0
                or output_usd < 0
                or not math.isfinite(input_usd)
                or not math.isfinite(output_usd)
            ):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            unpriced_calls += 1
            continue
        estimated_usd += (
            call.input_tokens * input_usd / 1_000_000
            + call.output_tokens * output_usd / 1_000_000
        )

    return {
        USAGE_KEY: {
            "estimatedUsd": estimated_usd,
            "estimatedCny": estimated_usd * calls.cny_per_usd,
            "cnyPerUsd": calls.cny_per_usd,
            "modelCalls": len(calls.calls),
            "unpricedCalls": unpriced_calls,
            "inputTokens": input_tokens,
            "outputTokens": output_tokens,
            "cacheReadTokens": cache_read_tokens,
            "cacheWriteTokens": cache_write_tokens,
        },
    }


def progress_metadata(
    step_id: str,
    tool: str,
    state: str,
    elapsed_seconds: float,
) -> dict:
    return {
        PROGRESS_KEY: {
            "stepId": step_id,
            "tool": tool,
            "state": state,
            "elapsedSeconds": elapsed_seconds,
        },
    }
