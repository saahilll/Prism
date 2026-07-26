from decimal import Decimal

from prism.config import load_settings
from prism.metering import compute_cost, format_cost


def test_cost_matches_price_table():
    pricing = load_settings().pricing
    # 13 prompt + 25 completion tokens on alpha-small: (13*0.15 + 25*0.60)/1e6
    c = compute_cost("alpha-small", 13, 25, pricing)
    assert c == Decimal("0.00001695")
    assert compute_cost("beta-large", 100, 200, pricing) == Decimal("0.00225000")


def test_zero_tokens_zero_cost():
    pricing = load_settings().pricing
    assert compute_cost("alpha-small", 0, 0, pricing) == Decimal("0")


def test_format_cost_never_scientific():
    assert format_cost(Decimal("0.00001695")) == "0.00001695"
    assert float(format_cost(Decimal("0.00001695"))) == 1.695e-05
    assert format_cost(Decimal("0")) == "0"
