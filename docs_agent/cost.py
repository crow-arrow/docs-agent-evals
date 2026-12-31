"""Turns token counts into US dollars. The prices are per million tokens."""

import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

PRICES_FILE = Path(__file__).resolve().parent / "prices.toml"
PER_MILLION = 1_000_000
BATCH_DISCOUNT = 0.5
KINDS = ("input", "output", "cache_write", "cache_read")


@dataclass(frozen=True)
class Usage:
    input_tokens: int
    output_tokens: int
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0

    @classmethod
    def from_response(cls, usage) -> "Usage":
        return cls(
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cache_write_tokens=usage.cache_creation_input_tokens or 0,
            cache_read_tokens=usage.cache_read_input_tokens or 0,
        )


def load_prices(model: str, extra: dict | None = None) -> dict:
    models = tomllib.loads(PRICES_FILE.read_text(encoding="utf-8"))["models"] | (extra or {})
    if model not in models:
        raise SystemExit(
            f"No price for {model}. Known: {', '.join(models)}. "
            f'Add others to docs-agent.toml under [prices."{model}"].'
        )
    missing = [kind for kind in KINDS if kind not in models[model]]
    if missing:
        raise SystemExit(f"The price of {model} needs {', '.join(missing)}.")
    return models[model]


def cost_usd(usage: Usage, prices: dict) -> float:
    """The cost of one request. A long prompt can have its own, higher prices."""
    prompt = usage.input_tokens + usage.cache_write_tokens + usage.cache_read_tokens
    long_prompt = prices.get("long_prompt")
    if long_prompt and prompt > long_prompt["above_tokens"]:
        prices = long_prompt
    return (
        usage.input_tokens * prices["input"]
        + usage.output_tokens * prices["output"]
        + usage.cache_write_tokens * prices["cache_write"]
        + usage.cache_read_tokens * prices["cache_read"]
    ) / PER_MILLION


def total_usd(requests: Sequence[Usage], prices: dict) -> float:
    return sum(cost_usd(usage, prices) for usage in requests)
