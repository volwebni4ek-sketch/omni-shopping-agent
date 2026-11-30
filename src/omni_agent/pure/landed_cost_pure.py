from __future__ import annotations

import math
from typing import Any, Optional

from omni_agent.pure.rates_loader import load_rates_config


def calculate_landed_cost_pure(
    *,
    item_price_raw: float,
    currency: str,
    route_country: str = "UA",
    shipping_raw: float = 0.0,
    weight_kg: float = 1.5,
    volumetric_factor: float = 1.0,
    customs_mode: str = "standard_150eur",
    direct_to_ua_export: bool = False,
    coupon_discount_raw: float = 0.0,
    local_escrow_shipping_uah: float = 0.0,
    is_aliexpress_cn: bool = False,
    quantity: int = 1,
    fx_rates_uah: Optional[dict[str, float]] = None,
    rates_cfg: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """
    Zero-dependency canonical Landed Cost calculation shared by core engine & local_relay.
    Supports single items and batch quantities (`quantity >= 1`).
    """
    cfg = rates_cfg or load_rates_config()
    fx = {k.upper(): float(v) for k, v in (fx_rates_uah or cfg["fx_rates_uah"]).items()}
    eu_vat = {k.upper(): float(v) for k, v in cfg["eu_vat_rates"].items()}
    forwarders = {k.upper(): v for k, v in cfg["forwarders"].items()}
    customs_threshold_eur = float(cfg.get("customs_threshold_eur", 150.0))
    broker_fee_default = float(cfg.get("default_broker_fee_uah", 350.0))
    major_spread = float(cfg.get("major_fx_spread_pct", 0.01))
    default_spread = float(cfg.get("fx_spread_pct", 0.02))

    qty = max(1, int(quantity))
    route = (route_country or "UA").upper()
    cur = (currency or "UAH").upper()
    mode = (customs_mode or "standard_150eur").lower()

    rate = fx.get(cur)
    if rate is None:
        raise ValueError(f"Unsupported currency: {currency}")

    total_raw = max(0.0, float(item_price_raw) * qty - max(0.0, float(coupon_discount_raw)))
    discounted_gross_uah = total_raw * rate
    origin_shipping_uah = max(0.0, float(shipping_raw)) * rate

    vat_deducted_uah = 0.0
    net_item_uah = discounted_gross_uah

    if route != "UA" and direct_to_ua_export and route in eu_vat:
        vat_rate = eu_vat[route]
        net_item_uah = discounted_gross_uah / (1.0 + vat_rate)
        vat_deducted_uah = discounted_gross_uah - net_item_uah

    total_weight_kg = max(0.0, float(weight_kg)) * qty
    billable_weight_kg = max(0.5, round(total_weight_kg * max(0.1, float(volumetric_factor)), 3))
    forwarder_fee_uah = 0.0

    if route != "UA" and not direct_to_ua_export:
        fw = forwarders.get(route)
        if fw is not None:
            min_w = float(fw.get("min_weight_kg", 0.5))
            billable_weight_kg = max(min_w, round(total_weight_kg * max(0.1, float(volumetric_factor)), 3))
            forwarder_fee_usd = float(fw["base_fee_usd"]) + float(fw["per_kg_usd"]) * billable_weight_kg
            forwarder_fee_uah = forwarder_fee_usd * fx["USD"]
        elif route not in ("CN",):
            forwarder_fee_usd = 4.0 + 4.0 * billable_weight_kg
            forwarder_fee_uah = forwarder_fee_usd * fx["USD"]

    eur_rate = fx["EUR"]
    net_item_eur = net_item_uah / eur_rate
    customs_duty_vat_uah = 0.0

    if route != "UA" and mode == "standard_150eur" and net_item_eur > customs_threshold_eur:
        excess_uah = (net_item_eur - customs_threshold_eur) * eur_rate
        duty_uah = excess_uah * 0.10
        vat_uah = (excess_uah + duty_uah) * 0.20
        customs_duty_vat_uah = duty_uah + vat_uah

    broker_fee_uah = broker_fee_default if customs_duty_vat_uah > 0 else 0.0

    fx_spread_uah = 0.0
    foreign_spend_uah = net_item_uah + origin_shipping_uah + forwarder_fee_uah
    if cur != "UAH":
        spread = major_spread if cur in ("EUR", "USD") else default_spread
        fx_spread_uah = foreign_spend_uah * spread

    local_escrow_uah = max(0.0, float(local_escrow_shipping_uah))

    base_landed_uah = (
        net_item_uah
        + origin_shipping_uah
        + forwarder_fee_uah
        + customs_duty_vat_uah
        + local_escrow_uah
    )
    realistic_landed_uah = base_landed_uah + broker_fee_uah + fx_spread_uah

    risk_flags: list[str] = []
    if route != "UA" and mode == "standard_150eur" and 140.0 <= net_item_eur <= 155.0:
        risk_flags.append("BORDERLINE_150EUR_FX_RISK")
    if route in eu_vat and not direct_to_ua_export and customs_duty_vat_uah > 0 and not is_aliexpress_cn:
        risk_flags.append("DOUBLE_VAT_WARNING")
    if route != "UA" and forwarder_fee_uah > 0 and net_item_uah < 1000.0 and forwarder_fee_uah > 0.30 * net_item_uah:
        risk_flags.append("DEAD_ZONE_UNPROFITABLE")
    if route != "UA" and qty >= 5:
        risk_flags.append("COMMERCIAL_BATCH_RISK")

    return {
        "route_country": route,
        "direct_to_ua_export": direct_to_ua_export,
        "quantity": qty,
        "vat_deducted_uah": round(vat_deducted_uah, 2),
        "origin_shipping_uah": round(origin_shipping_uah, 2),
        "forwarder_fee_uah": round(forwarder_fee_uah, 2),
        "customs_duty_vat_uah": round(customs_duty_vat_uah, 2),
        "broker_fee_uah": round(broker_fee_uah, 2),
        "fx_spread_uah": round(fx_spread_uah, 2),
        "local_escrow_shipping_uah": round(local_escrow_uah, 2),
        "base_landed_uah": round(base_landed_uah, 2),
        "realistic_landed_uah": round(realistic_landed_uah, 2),
        "billable_weight_kg": billable_weight_kg,
        "risk_flags": risk_flags,
        "net_item_eur": round(net_item_eur, 2),
    }


def optimize_parcel_split_pure(
    *,
    unit_price_raw: float,
    quantity: int,
    currency: str,
    route_country: str = "DE",
    unit_weight_kg: float = 0.5,
    volumetric_factor: float = 1.0,
    customs_mode: str = "standard_150eur",
    direct_to_ua_export: bool = False,
    shipping_per_parcel_raw: float = 0.0,
    fx_rates_uah: Optional[dict[str, float]] = None,
    rates_cfg: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """
    Compare shipping all `quantity` units in 1 parcel vs splitting across K parcels
    (up to `quantity` parcels) to minimize realistic_landed_uah.
    """
    qty = max(1, int(quantity))
    single = calculate_landed_cost_pure(
        item_price_raw=unit_price_raw,
        currency=currency,
        route_country=route_country,
        shipping_raw=shipping_per_parcel_raw,
        weight_kg=unit_weight_kg,
        volumetric_factor=volumetric_factor,
        customs_mode=customs_mode,
        direct_to_ua_export=direct_to_ua_export,
        quantity=qty,
        fx_rates_uah=fx_rates_uah,
        rates_cfg=rates_cfg,
    )
    if qty == 1 or route_country.upper() == "UA":
        return {
            "recommended_parcels": 1,
            "units_per_parcel": [qty],
            "single_parcel_uah": single["realistic_landed_uah"],
            "best_total_uah": single["realistic_landed_uah"],
            "savings_uah": 0.0,
            "note_uk": "Один лот або локальна доставка — розбиття не потрібне.",
        }

    best_k = 1
    best_total = single["realistic_landed_uah"]
    best_split = [qty]

    max_k = min(qty, 15)
    for k in range(2, max_k + 1):
        base_q, rem = divmod(qty, k)
        counts = [base_q + (1 if i < rem else 0) for i in range(k)]
        total_k = 0.0
        for c in counts:
            res = calculate_landed_cost_pure(
                item_price_raw=unit_price_raw,
                currency=currency,
                route_country=route_country,
                shipping_raw=shipping_per_parcel_raw,
                weight_kg=unit_weight_kg,
                volumetric_factor=volumetric_factor,
                customs_mode=customs_mode,
                direct_to_ua_export=direct_to_ua_export,
                quantity=c,
                fx_rates_uah=fx_rates_uah,
                rates_cfg=rates_cfg,
            )
            total_k += res["realistic_landed_uah"]
        total_k = round(total_k, 2)
        if total_k < best_total:
            best_total = total_k
            best_k = k
            best_split = counts

    savings = round(single["realistic_landed_uah"] - best_total, 2)
    if best_k > 1 and savings > 0:
        note = (
            f"Вигідніше розбити {qty} шт. на {best_k} посилки ({best_split}): "
            f"економія {round(savings)} ₴ ({round(best_total)} ₴ замість {round(single['realistic_landed_uah'])} ₴)."
        )
    else:
        note = f"Оптимально везти 1 посилкою ({round(single['realistic_landed_uah'])} ₴)."

    return {
        "recommended_parcels": best_k,
        "units_per_parcel": best_split,
        "single_parcel_uah": single["realistic_landed_uah"],
        "best_total_uah": best_total,
        "savings_uah": max(0.0, savings),
        "note_uk": note,
    }
