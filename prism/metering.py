from decimal import Decimal

_PER = Decimal(1_000_000)
_Q = Decimal("0.00000001")


def compute_cost(model: str, prompt_tokens: int, completion_tokens: int, pricing: dict) -> Decimal:
    p = pricing[model]
    raw = (prompt_tokens * p["input_per_1m"] + completion_tokens * p["output_per_1m"]) / _PER
    return raw.quantize(_Q).normalize() if raw else Decimal("0")


def format_cost(c: Decimal) -> str:
    return format(c, "f")
