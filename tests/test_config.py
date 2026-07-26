from decimal import Decimal

from prism.config import load_settings


def test_load_settings_reads_starter_pack():
    s = load_settings()
    assert s.pricing["alpha-small"]["input_per_1m"] == Decimal("0.15")
    assert s.pricing["beta-large"]["output_per_1m"] == Decimal("10.00")

    t = s.tenants["prism-sk-free-7g8h9i"]
    assert t.team == "free-tier"
    assert t.rpm_limit == 10
    assert t.monthly_budget_usd == Decimal("5")
    assert t.model_allowlist == ("fast",)
    assert t.cache_enabled and t.cache_similarity_threshold == 0.85

    research = s.tenants["prism-sk-research-4d5e6f"]
    assert research.cache_enabled is False

    assert s.providers["alpha"].base_url == "http://localhost:9001/v1"
    assert s.aliases["fast"].primary == "alpha-small"
    assert s.aliases["fast"].fallbacks == ("beta-small",)
    assert s.retry.max_attempts == 3

    assert s.chain_for("fast") == ["alpha-small", "beta-small"]
    assert s.chain_for("alpha-large") == ["alpha-large"]   # direct model name
    assert s.chain_for("no-such-model-xyz") is None
    assert s.provider_for_model("beta-small").name == "beta"
