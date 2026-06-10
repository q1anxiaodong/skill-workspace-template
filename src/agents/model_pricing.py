"""
Model pricing configuration.

Supports different pricing schemes (DeepSeek, Claude, etc.).
Prices are in USD per 1M tokens. Customize MODEL_PRICING for your providers.
"""

# Pricing: USD / 1M tokens
# Add your own model pricing entries here or load from config/env.
MODEL_PRICING = {
    "deepseek-chat": {
        "input_cache_miss": 0.28 / 1_000_000,
        "input_cache_hit": 0.028 / 1_000_000,
        "output": 0.42 / 1_000_000,
    },
    "claude-opus-4.6": {
        "input": 5.00 / 1_000_000,
        "output": 25.00 / 1_000_000,
        "cache_write": 6.25 / 1_000_000,
        "cache_read": 0.50 / 1_000_000,
    },
    "claude-sonnet-4.6": {
        "input": 3.00 / 1_000_000,
        "output": 15.00 / 1_000_000,
        "cache_write": 3.75 / 1_000_000,
        "cache_read": 0.30 / 1_000_000,
    },
    "default": {
        "input_cache_miss": 0.0,
        "input_cache_hit": 0.0,
        "input": 0.0,
        "output": 0.0,
        "cache_write": 0.0,
        "cache_read": 0.0,
    },
}


def _resolve_pricing(model_name: str) -> dict:
    """Match by full model name first; unknown Claude models fall back by family."""
    if model_name in MODEL_PRICING:
        return MODEL_PRICING[model_name]

    model_lower = model_name.lower()
    if "claude" in model_lower:
        if "opus" in model_lower:
            return MODEL_PRICING["claude-opus-4.6"]
        if "sonnet" in model_lower or "haiku" in model_lower:
            return MODEL_PRICING["claude-sonnet-4.6"]

    return MODEL_PRICING["default"]


def _usage_value(usage_delta: dict, *keys: str) -> int | float:
    for key in keys:
        if key in usage_delta:
            return usage_delta.get(key, 0) or 0
    return 0


def calculate_cost(model_name: str, usage_delta: dict) -> float:
    """
    Calculate cost based on model and token usage.

    Args:
        model_name: Model name (e.g. "deepseek-chat")
        usage_delta: Token delta dict
            - input_tokens: total input tokens
            - cache_read_tokens: cached input tokens
            - output_tokens: output tokens

    Returns:
        Cost in USD.
    """
    pricing = _resolve_pricing(model_name)

    if "deepseek" in model_name.lower():
        input_total = usage_delta.get("input_tokens", 0)
        cache_read = _usage_value(
            usage_delta, "cache_read_tokens", "cache_read_input_tokens"
        )
        output_total = usage_delta.get("output_tokens", 0)

        cache_miss = input_total - cache_read

        cost = (
            cache_miss * pricing["input_cache_miss"]
            + cache_read * pricing["input_cache_hit"]
            + output_total * pricing["output"]
        )
        return cost

    elif "claude" in model_name.lower():
        input_tokens = usage_delta.get("input_tokens", 0)
        cache_creation = _usage_value(
            usage_delta, "cache_creation_tokens", "cache_creation_input_tokens"
        )
        cache_read = _usage_value(
            usage_delta, "cache_read_tokens", "cache_read_input_tokens"
        )
        output_tokens = usage_delta.get("output_tokens", 0)

        normal_input = max(input_tokens - cache_read - cache_creation, 0)

        cost = (
            normal_input * pricing["input"]
            + cache_creation * pricing["cache_write"]
            + cache_read * pricing["cache_read"]
            + output_tokens * pricing["output"]
        )
        return cost

    return 0.0


def get_pricing_info(model_name: str) -> dict:
    """Get pricing info for a model."""
    return _resolve_pricing(model_name)
