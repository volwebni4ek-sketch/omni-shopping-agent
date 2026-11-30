from __future__ import annotations

from pydantic import BaseModel

from omni_agent.pure.rates_loader import load_rates_config


class ForwarderRate(BaseModel):
    country_code: str
    provider_name: str
    base_fee_usd: float
    per_kg_usd: float
    min_weight_kg: float = 0.5
    delivery_days_est: int = 10


_RATES_CFG = load_rates_config()

DEFAULT_FORWARDERS: dict[str, ForwarderRate] = {
    k.upper(): ForwarderRate.model_validate(v)
    for k, v in _RATES_CFG["forwarders"].items()
}

EU_VAT_RATES: dict[str, float] = {
    k.upper(): float(v) for k, v in _RATES_CFG["eu_vat_rates"].items()
}

DEFAULT_FX_RATES_UAH: dict[str, float] = {
    k.upper(): float(v) for k, v in _RATES_CFG["fx_rates_uah"].items()
}

DEFAULT_FX_SPREAD_PCT: float = float(_RATES_CFG.get("fx_spread_pct", 0.02))
MAJOR_FX_SPREAD_PCT: float = float(_RATES_CFG.get("major_fx_spread_pct", 0.01))
CUSTOMS_THRESHOLD_EUR: float = float(_RATES_CFG.get("customs_threshold_eur", 150.0))
DEFAULT_BROKER_FEE_UAH: float = float(_RATES_CFG.get("default_broker_fee_uah", 350.0))
