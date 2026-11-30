from __future__ import annotations

import json
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

NBU_EXCHANGE_URL = "https://bank.gov.ua/NBUStatService/v1/statdirectory/exchange?json"

FALLBACK_RATES_DATA: dict[str, Any] = {
    "fx_rates_uah": {
        "USD": 41.5,
        "EUR": 45.0,
        "PLN": 10.5,
        "CZK": 1.78,
        "GBP": 52.5,
        "UAH": 1.0,
    },
    "fx_spread_pct": 0.02,
    "major_fx_spread_pct": 0.01,
    "customs_threshold_eur": 150.0,
    "default_broker_fee_uah": 350.0,
    "eu_vat_rates": {
        "DE": 0.19,
        "PL": 0.23,
        "CZ": 0.21,
        "FR": 0.20,
        "IT": 0.22,
        "ES": 0.21,
        "NL": 0.21,
        "GB": 0.20,
    },
    "forwarders": {
        "PL": {"country_code": "PL", "provider_name": "Meest Poland / NP Shopping PL", "base_fee_usd": 2.5, "per_kg_usd": 3.0, "min_weight_kg": 0.5, "delivery_days_est": 6},
        "DE": {"country_code": "DE", "provider_name": "Meest Germany / NP Shopping DE", "base_fee_usd": 3.5, "per_kg_usd": 3.8, "min_weight_kg": 0.5, "delivery_days_est": 8},
        "CZ": {"country_code": "CZ", "provider_name": "NP Shopping CZ", "base_fee_usd": 3.0, "per_kg_usd": 3.5, "min_weight_kg": 0.5, "delivery_days_est": 7},
        "FR": {"country_code": "FR", "provider_name": "NP Shopping FR / Meest FR", "base_fee_usd": 4.0, "per_kg_usd": 4.5, "min_weight_kg": 0.5, "delivery_days_est": 10},
        "NL": {"country_code": "NL", "provider_name": "Meest / NP Shopping NL", "base_fee_usd": 4.0, "per_kg_usd": 4.5, "min_weight_kg": 0.5, "delivery_days_est": 10},
        "ES": {"country_code": "ES", "provider_name": "NP Shopping ES / Meest ES", "base_fee_usd": 4.0, "per_kg_usd": 4.5, "min_weight_kg": 0.5, "delivery_days_est": 11},
        "IT": {"country_code": "IT", "provider_name": "NP Shopping IT / Meest IT", "base_fee_usd": 4.0, "per_kg_usd": 4.5, "min_weight_kg": 0.5, "delivery_days_est": 11},
        "GB": {"country_code": "GB", "provider_name": "NP Shopping UK / Meest UK", "base_fee_usd": 4.5, "per_kg_usd": 5.0, "min_weight_kg": 0.5, "delivery_days_est": 12},
        "US": {"country_code": "US", "provider_name": "NP Shopping US / Meest US", "base_fee_usd": 5.0, "per_kg_usd": 6.5, "min_weight_kg": 0.5, "delivery_days_est": 14},
    },
}


def load_rates_config(config_path: Optional[str | Path] = None) -> dict[str, Any]:
    """Load shared rates.json from explicit path or standard repo locations, with safe fallback."""
    candidates: list[Path] = []
    if config_path:
        candidates.append(Path(config_path))
    here = Path(__file__).resolve()
    candidates.extend([
        here.parent.parent / "config" / "rates.json",
        Path.cwd() / "src" / "omni_agent" / "config" / "rates.json",
        Path.cwd() / "rates.json",
    ])
    for cand in candidates:
        if cand.exists():
            try:
                data = json.loads(cand.read_text(encoding="utf-8"))
                if isinstance(data, dict) and "fx_rates_uah" in data:
                    return data
            except Exception:
                continue
    return dict(FALLBACK_RATES_DATA)


def parse_nbu_rates_payload(payload: list[dict[str, Any]], base_rates: dict[str, float]) -> dict[str, float]:
    """Extract tracked currency rates from NBU JSON API list."""
    updated = dict(base_rates)
    tracked = {"USD", "EUR", "PLN", "CZK", "GBP"}
    for row in payload:
        cc = str(row.get("cc") or "").upper().strip()
        rate = row.get("rate")
        if cc in tracked and isinstance(rate, (int, float)) and rate > 0:
            updated[cc] = round(float(rate), 4)
    updated["UAH"] = 1.0
    return updated


def get_live_fx_rates(
    *,
    cache_path: str | Path = "data/fx_cache.json",
    ttl_hours: float = 12.0,
    timeout: float = 6.0,
    allow_network: bool = True,
    base_rates: Optional[dict[str, float]] = None,
) -> dict[str, float]:
    """
    Return FX rates in UAH using cached NBU rates if fresh, else fetch NBU API,
    always falling back cleanly to `rates.json` defaults offline.
    """
    defaults = dict(base_rates or load_rates_config().get("fx_rates_uah") or FALLBACK_RATES_DATA["fx_rates_uah"])
    cache_file = Path(cache_path)

    if cache_file.exists():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            ts_str = cached.get("fetched_at_utc", "")
            rates = cached.get("rates")
            if ts_str and isinstance(rates, dict):
                fetched_at = datetime.fromisoformat(ts_str)
                age_hours = (datetime.now(timezone.utc) - fetched_at).total_seconds() / 3600.0
                if age_hours <= ttl_hours:
                    merged = dict(defaults)
                    for k, v in rates.items():
                        if isinstance(v, (int, float)) and v > 0:
                            merged[k.upper()] = float(v)
                    return merged
        except Exception:
            pass

    if not allow_network:
        return defaults

    try:
        req = urllib.request.Request(NBU_EXCHANGE_URL, headers={"User-Agent": "OmniShoppingAgent/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
        payload = json.loads(raw)
        if isinstance(payload, list):
            fresh = parse_nbu_rates_payload(payload, defaults)
            try:
                cache_file.parent.mkdir(parents=True, exist_ok=True)
                cache_file.write_text(
                    json.dumps(
                        {
                            "source": "nbu",
                            "fetched_at_utc": datetime.now(timezone.utc).isoformat(),
                            "rates": fresh,
                        },
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )
            except Exception:
                pass
            return fresh
    except Exception:
        pass

    return defaults
