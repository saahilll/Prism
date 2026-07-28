import json
import os
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Optional


@dataclass(frozen=True)
class Tenant:
    virtual_key: str
    team: str
    monthly_budget_usd: Decimal
    rpm_limit: int
    model_allowlist: tuple
    cache_enabled: bool
    cache_similarity_threshold: Optional[float]
    status: str = "active"

    @classmethod
    def from_row(cls, row) -> "Tenant":
        return cls(
            virtual_key=row["virtual_key"],
            team=row["team"],
            monthly_budget_usd=row["monthly_budget_usd"],
            rpm_limit=row["rpm_limit"],
            model_allowlist=tuple(row["model_allowlist"]),
            cache_enabled=row["cache_enabled"],
            cache_similarity_threshold=row["cache_similarity_threshold"],
            status=row["status"],
        )


@dataclass(frozen=True)
class ProviderCfg:
    name: str
    base_url: str
    api_key: str


@dataclass(frozen=True)
class AliasCfg:
    alias: str
    primary: str
    fallbacks: tuple


@dataclass(frozen=True)
class RetryCfg:
    max_attempts: int
    initial_backoff_ms: int
    backoff_multiplier: float


@dataclass(frozen=True)
class Settings:
    pricing: dict
    tenants: dict
    providers: dict
    aliases: dict
    retry: RetryCfg
    database_url: str
    redis_url: str
    admin_token: str

    def provider_for_model(self, model: str) -> ProviderCfg:
        for name, cfg in self.providers.items():
            if model.startswith(name + "-"):
                return cfg
        raise KeyError(f"no provider serves model {model!r}")

    def chain_for(self, alias_or_model: str):
        a = self.aliases.get(alias_or_model)
        if a is not None:
            return [a.primary, *a.fallbacks]
        if alias_or_model in self.pricing:
            return [alias_or_model]
        return None


def _load_json(path: Path):
    with open(path) as f:
        return json.load(f)


def load_settings() -> Settings:
    data_dir = Path(os.getenv("PRISM_DATA_DIR", "data"))
    gw_path = Path(os.getenv("PRISM_GATEWAY_CONFIG", str(data_dir / "gateway_config.sample.json")))

    pricing = {
        model: {k: Decimal(str(v)) for k, v in p.items()}
        for model, p in _load_json(data_dir / "model_pricing.json").items()
        if not model.startswith("_")
    }

    tenants = {}
    for t in _load_json(data_dir / "seed_keys.json")["tenants"]:
        cache = t.get("semantic_cache", {})
        tenants[t["virtual_key"]] = Tenant(
            virtual_key=t["virtual_key"],
            team=t["team"],
            monthly_budget_usd=Decimal(str(t["monthly_budget_usd"])),
            rpm_limit=int(t["rate_limit"]["requests_per_minute"]),
            model_allowlist=tuple(t["model_allowlist"]),
            cache_enabled=bool(cache.get("enabled", False)),
            cache_similarity_threshold=cache.get("similarity_threshold"),
        )

    gw = _load_json(gw_path)
    providers = {p["name"]: ProviderCfg(p["name"], p["base_url"], p["api_key"]) for p in gw["providers"]}
    aliases = {
        name: AliasCfg(name, a["primary"], tuple(a.get("fallbacks", ())))
        for name, a in gw["model_aliases"].items()
        if "primary" in a  # `auto` has no primary; it resolves via the router
    }
    r = gw["retry"]
    retry = RetryCfg(int(r["max_attempts"]), int(r["initial_backoff_ms"]), float(r["backoff_multiplier"]))

    return Settings(
        pricing=pricing,
        tenants=tenants,
        providers=providers,
        aliases=aliases,
        retry=retry,
        database_url=os.getenv("DATABASE_URL", "postgresql://postgres:prism@localhost:5432/prism"),
        redis_url=os.getenv("REDIS_URL", "redis://localhost:6379/0"),
        admin_token=os.getenv("PRISM_ADMIN_TOKEN", "prism-admin-demo"),
    )
