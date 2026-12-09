from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

from pydantic import BaseModel, Field

from omni_agent.connectors.base import ManualCheckLink, build_manual_check_link
from omni_agent.core.compliance import ComplianceManager
from omni_agent.core.condition_grader import ConditionGrader
from omni_agent.core.landed_cost import LandedCostEngine
from omni_agent.core.models import (
    ChannelTrustTier,
    ConditionCode,
    CustomsMode,
    NormalizedOffer,
    ShoppingTask,
    VerificationStatus,
)
from omni_agent.core.normalizer import extract_model_codes, normalize_title

if TYPE_CHECKING:
    from omni_agent.orchestrator import OmniOrchestrator

DEFAULT_COUNTRY_CURRENCY: dict[str, str] = {
    "UA": "UAH",
    "DE": "EUR",
    "PL": "PLN",
    "CZ": "CZK",
    "FR": "EUR",
    "IT": "EUR",
    "ES": "EUR",
    "NL": "EUR",
    "GB": "GBP",
    "US": "USD",
    "CN": "USD",
}


class RelayOfferInput(BaseModel):
    offer_id: str = ""
    task_id: str = ""
    channel: str
    route_country: str = "UA"
    store_name: str = ""
    trust_tier: int = 2
    title: str
    url: str
    image_url: str = ""
    price_raw: float
    currency: str = ""
    shipping_raw: float = 0.0
    raw_price_snippet: str = ""
    raw_condition: str = ""
    in_stock: bool = True
    delivery_days: int = 3
    warranty_months: int = 12
    seller_rating: Optional[float] = None
    orders_or_reviews: int = 0
    location: str = ""
    verification_status: str = "VERIFIED"
    specs: dict[str, Any] = Field(default_factory=dict)


class RelayManualLinkInput(BaseModel):
    task_id: str = ""
    channel: str
    route_country: str = "UA"
    reason_status: str = "MANUAL_CHECK"
    breakeven_max_foreign_price: Optional[float] = None
    currency: str = "UAH"
    breakeven_hint_uk: str = ""
    direct_search_url: str


class RelayTaskBundle(BaseModel):
    task_id: str
    raw_query: str
    category: str = "general"
    canonical_mpns: list[str] = Field(default_factory=list)
    queries_i18n: dict[str, str] = Field(default_factory=dict)
    allowed_conditions: list[str] = Field(
        default_factory=lambda: ["brand_new", "open_box"]
    )
    min_budget_uah: Optional[float] = None
    min_budget_by_channel: dict[str, float] = Field(default_factory=dict)
    max_budget_uah: Optional[float] = None
    target_price_uah: Optional[float] = None
    urgency_days: int = 14
    estimated_weight_kg: float = 1.5
    volumetric_factor: float = 1.0
    customs_mode: str = "standard_150eur"
    pickup_regions: list[str] = Field(default_factory=list)
    require_local_pickup: bool = False
    min_ram_gb: Optional[int] = None
    channels: list[str] = Field(default_factory=list)
    exclude_keywords: list[str] = Field(default_factory=list)
    must_include_any: list[str] = Field(default_factory=list)
    expert_tiers: dict[str, Any] = Field(default_factory=dict)
    tier_summary_uk: str = ""
    target_device_id: Optional[str] = None
    offers: list[RelayOfferInput] = Field(default_factory=list)
    manual_links: list[RelayManualLinkInput] = Field(default_factory=list)
    channel_summary: dict[str, Any] = Field(default_factory=dict)


class RelayBundle(BaseModel):
    schema_version: str = "1.0"
    generated_at: str = ""
    source_ip_mode: str = "residential_local"
    elapsed_sec: float = 0.0
    tasks: list[RelayTaskBundle] = Field(default_factory=list)


def _infer_category(raw_query: str, category: str) -> str:
    if category and category != "general":
        return category
    from omni_agent.orchestrator import OmniOrchestrator

    return OmniOrchestrator.build_task_from_query(raw_query, category=category or "general").category


def relay_task_to_shopping_task(relay_task: RelayTaskBundle | dict[str, Any]) -> ShoppingTask:
    rt = relay_task if isinstance(relay_task, RelayTaskBundle) else RelayTaskBundle.model_validate(relay_task)

    allowed: list[ConditionCode] = []
    for c in rt.allowed_conditions:
        try:
            allowed.append(ConditionCode(str(c).strip().lower()))
        except ValueError:
            continue
    if not allowed:
        allowed = [ConditionCode.BRAND_NEW, ConditionCode.OPEN_BOX]

    try:
        customs = CustomsMode(str(rt.customs_mode).strip().lower())
    except ValueError:
        customs = CustomsMode.STANDARD_150EUR

    mpns = list(rt.canonical_mpns)
    if not mpns:
        mpns = extract_model_codes(rt.raw_query)

    queries_i18n = dict(rt.queries_i18n)
    if rt.raw_query:
        queries_i18n.setdefault("uk", rt.raw_query)
        queries_i18n.setdefault("en", rt.raw_query)

    return ShoppingTask(
        task_id=rt.task_id,
        raw_query=rt.raw_query,
        canonical_mpns=mpns,
        queries_i18n=queries_i18n,
        category=_infer_category(rt.raw_query, rt.category),
        allowed_conditions=allowed,
        max_budget_uah=rt.max_budget_uah,
        target_price_uah=rt.target_price_uah,
        urgency_days=rt.urgency_days,
        estimated_weight_kg=rt.estimated_weight_kg,
        volumetric_factor=rt.volumetric_factor,
        customs_mode=customs,
        pickup_regions=list(rt.pickup_regions),
        require_local_pickup=rt.require_local_pickup,
        min_ram_gb=rt.min_ram_gb,
    )


def _resolve_trust_tier(raw_tier: int, channel: str) -> ChannelTrustTier:
    if raw_tier in (1, 2, 3):
        return ChannelTrustTier(raw_tier)
    ch = channel.lower()
    if ch in ("hotline", "idealo_de", "ceneo_pl") or ch.startswith("amazon"):
        return ChannelTrustTier.TIER_1_OFFICIAL
    return ChannelTrustTier.TIER_2_ESCROW


def relay_offer_to_normalized_offer(
    raw_offer: RelayOfferInput | dict[str, Any],
    task: ShoppingTask,
    *,
    landed_engine: Optional[LandedCostEngine] = None,
) -> NormalizedOffer:
    ro = raw_offer if isinstance(raw_offer, RelayOfferInput) else RelayOfferInput.model_validate(raw_offer)
    engine = landed_engine or LandedCostEngine()

    channel = (ro.channel or "unknown").strip().lower()
    route = (ro.route_country or "UA").strip().upper()
    currency = (ro.currency or DEFAULT_COUNTRY_CURRENCY.get(route, "UAH")).strip().upper()

    specs = dict(ro.specs or {})
    if ro.location and not specs.get("location"):
        specs["location"] = ro.location

    raw_snippet = (ro.raw_price_snippet or "").strip()
    if (not raw_snippet or re.fullmatch(r"0+(?:[.,]0+)?(?:\s*(?:₴|грн\.?|uah|usd|eur|\$|€))?", raw_snippet, re.IGNORECASE)) and ro.price_raw > 0:
        raw_snippet = f"{int(ro.price_raw) if float(ro.price_raw).is_integer() else ro.price_raw} {currency}"

    grounded, _ = ComplianceManager.verify_price_grounding(ro.price_raw, raw_snippet)
    if not grounded and ro.price_raw > 0 and raw_snippet.isdigit() is False:
        # Handle Rozetka/relay snippets like "2 099 ₴" with HTML/Unicode separators or integer vs float formatting
        import html as _html
        import re as _re

        norm_snippet = _re.sub(r"[\u00a0\u2007\u2009\u200a\u202f\s]+", " ", _html.unescape(raw_snippet)).strip()
        grounded, _ = ComplianceManager.verify_price_grounding(ro.price_raw, norm_snippet)
        if grounded:
            raw_snippet = norm_snippet

    cond = ConditionGrader.grade(
        ro.title,
        description=str(specs.get("presence") or specs.get("location") or ""),
        raw_condition=ro.raw_condition,
    )

    local_escrow_uah = 0.0
    direct_to_ua_export = False
    calc_route = route
    is_aliexpress_cn = channel == "aliexpress"

    if channel == "olx":
        local_escrow_uah = round(max(120.0, ro.price_raw * 0.015 + 100.0), 2)
    elif channel == "prom":
        local_escrow_uah = 70.0
    elif channel == "aliexpress":
        direct_to_ua_export = route == "UA"
        calc_route = "CN" if direct_to_ua_export else route

    if channel.startswith("amazon") and route == "DE":
        direct_ship = ro.shipping_raw if ro.shipping_raw > 0 else 25.0
        direct_lc = engine.calculate(
            item_price_raw=ro.price_raw,
            currency=currency,
            route_country="DE",
            shipping_raw=direct_ship,
            weight_kg=task.estimated_weight_kg,
            volumetric_factor=task.volumetric_factor,
            customs_mode=task.customs_mode,
            direct_to_ua_export=True,
        )
        fw_lc = engine.calculate(
            item_price_raw=ro.price_raw,
            currency=currency,
            route_country="DE",
            shipping_raw=0.0,
            weight_kg=task.estimated_weight_kg,
            volumetric_factor=task.volumetric_factor,
            customs_mode=task.customs_mode,
            direct_to_ua_export=False,
        )
        landed = direct_lc if direct_lc.realistic_landed_uah <= fw_lc.realistic_landed_uah else fw_lc
        shipping_raw = direct_ship if landed.direct_to_ua_export else 0.0
        specs.setdefault(
            "dual_route_comparison",
            {
                "direct_export_uah": direct_lc.realistic_landed_uah,
                "forwarder_uah": fw_lc.realistic_landed_uah,
                "chosen_mode": "direct_export" if landed is direct_lc else "forwarder_de",
                "savings_uah": round(abs(fw_lc.realistic_landed_uah - direct_lc.realistic_landed_uah), 2),
            },
        )
    else:
        shipping_raw = ro.shipping_raw
        if (
            is_aliexpress_cn
            and shipping_raw <= 0.0
            and not bool(specs.get("free_shipping"))
            and not bool(specs.get("is_choice"))
        ):
            wt = max(0.1, float(task.estimated_weight_kg or 1.0))
            shipping_raw = round(max(8.0, wt * 9.5), 2) if wt >= 1.0 else round(max(2.5, wt * 6.0), 2)
            specs["shipping_estimated"] = True
            specs["estimated_shipping_raw"] = shipping_raw
        landed = engine.calculate(
            item_price_raw=ro.price_raw,
            currency=currency,
            route_country=calc_route,
            shipping_raw=shipping_raw,
            weight_kg=task.estimated_weight_kg,
            volumetric_factor=task.volumetric_factor,
            customs_mode=task.customs_mode,
            direct_to_ua_export=direct_to_ua_export,
            local_escrow_shipping_uah=local_escrow_uah,
            is_aliexpress_cn=is_aliexpress_cn,
        )
        landed.route_country = route

    offer_id = (ro.offer_id or "").strip()
    if not offer_id:
        digest = hashlib.sha1(f"{channel}|{ro.url}".encode("utf-8")).hexdigest()[:10]
        offer_id = f"{channel}_{digest}"

    try:
        v_status = VerificationStatus(ro.verification_status)
    except ValueError:
        v_status = VerificationStatus.VERIFIED
    if not grounded:
        v_status = VerificationStatus.MANUAL_CHECK_LINK

    return NormalizedOffer(
        offer_id=offer_id,
        task_id=task.task_id,
        channel=channel,
        route_country=route,
        store_name=ro.store_name or channel.upper(),
        trust_tier=_resolve_trust_tier(ro.trust_tier, channel),
        title=ro.title,
        normalized_title=normalize_title(ro.title),
        mpn_codes=extract_model_codes(ro.title),
        url=ro.url,
        image_url=ro.image_url,
        price_raw=ro.price_raw,
        currency=currency,
        shipping_raw=shipping_raw,
        in_stock=ro.in_stock,
        delivery_days=ro.delivery_days,
        warranty_months=ro.warranty_months,
        seller_rating=ro.seller_rating,
        orders_or_reviews=ro.orders_or_reviews,
        condition=cond,
        landed_cost=landed,
        verification_status=v_status,
        raw_price_snippet=raw_snippet,
        is_grounded=grounded,
        specs=specs,
    )


def relay_manual_link_to_model(
    raw_link: RelayManualLinkInput | dict[str, Any],
    task: ShoppingTask,
    *,
    best_ua_uah: Optional[float] = None,
    landed_engine: Optional[LandedCostEngine] = None,
) -> ManualCheckLink:
    rl = raw_link if isinstance(raw_link, RelayManualLinkInput) else RelayManualLinkInput.model_validate(raw_link)
    route = (rl.route_country or "UA").strip().upper()
    currency = (rl.currency or DEFAULT_COUNTRY_CURRENCY.get(route, "UAH")).strip().upper()

    if rl.breakeven_max_foreign_price is not None and rl.breakeven_hint_uk:
        return ManualCheckLink(
            task_id=task.task_id,
            channel=rl.channel,
            route_country=route,
            reason_status=rl.reason_status,
            breakeven_max_foreign_price=rl.breakeven_max_foreign_price,
            currency=currency,
            breakeven_hint_uk=rl.breakeven_hint_uk,
            direct_search_url=rl.direct_search_url,
        )

    built = build_manual_check_link(
        task=task,
        channel=rl.channel,
        route_country=route,
        currency=currency,
        direct_search_url=rl.direct_search_url,
        reason_status=rl.reason_status,
        best_ua_uah=best_ua_uah,
        direct_to_ua_export=(route == "DE" and rl.channel.startswith("amazon")) or (route == "UA"),
        landed_cost_engine=landed_engine,
    )
    if rl.breakeven_hint_uk and not built.breakeven_max_foreign_price:
        built.breakeven_hint_uk = rl.breakeven_hint_uk
    return built


def _load_device_rules(
    device_id: str,
    registry_path: str | Path = "local_relay/my_devices.json",
) -> tuple[list[str], list[str]]:
    """Return (compatible_aliases, must_exclude) for a device from my_devices.json."""
    p = Path(registry_path)
    if not p.exists():
        return [], []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        for dev in data.get("devices") or []:
            if str(dev.get("device_id") or "") == device_id:
                aliases = [str(x).strip() for x in (dev.get("compatible_aliases") or []) if str(x).strip()]
                excludes = [str(x).strip() for x in (dev.get("must_exclude") or []) if str(x).strip()]
                return aliases, excludes
    except Exception:
        pass
    return [], []


_PRODUCT_HARD_EXCLUDE_HINTS = (
    "camera",
    "камер",
    "optik",
    "lens",
    "case",
    "чохол",
    "чехол",
    "privacy",
    "sichtschutz",
    "антишпіон",
    "антишпион",
    "hydrogel",
    "гідрогел",
    "гидрогел",
    "плівк",
    "пленк",
    "film",
    "смартфон",
    "телефон",
    "smartphone",
    "128gb",
    "256gb",
    "512gb",
    "1tb",
    "battery",
    "акумулятор",
    "портативн",
    "circuit board",
    "плата",
    "welding pen",
    "welding pins",
    "електрод",
    "стрічк",
    "манжет",
    "cuff",
    "manschette",
    "блок живлення",
    "netzteil",
    "футляр",
    "tasche",
    "кронштейн",
    "wall mount",
    "bracket",
    "репітер",
    "repeater",
    "usb-ax",
    "pce-ax",
)


def _is_product_hard_exclude(kw: str) -> bool:
    low = (kw or "").strip().lower()
    return any(h in low for h in _PRODUCT_HARD_EXCLUDE_HINTS)


def _has_standalone_device_alias(title: str, aliases: list[str]) -> bool:
    """
    True if `title` explicitly mentions a compatible device alias NOT immediately
    followed by a conflicting size/variant suffix (XL, Max, Plus, Fold, Ultra, etc.).
    Allows AliExpress multi-SKU titles like 'For Pixel 10 Pro / 10 Pro XL' or
    'For iPhone 16 Pro / 16 Pro Max' while rejecting 'For Pixel 10 Pro XL Only'.
    """
    if not title or not aliases:
        return False
    low = title.lower()
    for alias in aliases:
        a = str(alias or "").strip().lower()
        if not a:
            continue
        pattern = rf"(?<![a-z0-9]){re.escape(a)}(?!\s*(?:pro\s+)?(?:xl|max|plus|fold|mini|ultra|fe|lite|e\b))(?![a-z0-9])"
        if re.search(pattern, low):
            return True
    return False


def _matches_device_aliases(title: str, aliases: list[str]) -> bool:
    if not aliases:
        return True
    if not title:
        return False
    low_title = title.lower()
    for alias in aliases:
        a = str(alias or "").strip().lower()
        if a and a in low_title:
            return True
    return False


def _matches_exclude_keywords(title: str, excludes: list[str]) -> bool:
    if not title or not excludes:
        return False
    low_title = title.lower()
    # Strip compatibility prepositional phrases ("для смартфона", "на телефон", "for smartphone")
    # so accessory listings aren't falsely excluded as being the phone itself.
    compat_stripped = re.sub(
        r"\b(?:для|на|до|під|for)\s+(?:смартфон\w*|телефон\w*|smartphone\w*|phone\w*)",
        " ",
        low_title,
        flags=re.IGNORECASE,
    )
    for kw in excludes:
        k = str(kw or "").strip().lower()
        if not k:
            continue
        target = compat_stripped if k in {"смартфон", "телефон", "smartphone", "phone"} else low_title
        if len(k) <= 3 and k.isascii():
            # Word-boundary match for short tokens like "xl", "9a", "10a"
            if re.search(rf"(?<![a-z0-9]){re.escape(k)}(?![a-z0-9])", target):
                return True
        else:
            if k in target:
                return True
    return False


async def ingest_relay_bundle(
    bundle_data: RelayBundle | dict[str, Any],
    *,
    orchestrator: Optional[OmniOrchestrator] = None,
    db_path: str | Path = "data/shopping_hub.db",
    reports_dir: str | Path = "reports",
    ua_only: bool = False,
    include_used: bool = False,
    push_to_gsheets: bool = False,
    backup_to_drive: bool = False,
    skip_local_ai: bool = False,
    progress_callback: Optional[Any] = None,
) -> list[dict[str, Any]]:
    relay_bundle = (
        bundle_data
        if isinstance(bundle_data, RelayBundle)
        else RelayBundle.model_validate(bundle_data)
    )
    if orchestrator is None:
        from omni_agent.orchestrator import OmniOrchestrator

        orch = OmniOrchestrator(db_path=db_path, reports_dir=reports_dir)
    else:
        orch = orchestrator
    engine = orch.landed_cost_engine

    results: list[dict[str, Any]] = []
    seen_global_offer_ids: set[str] = set()
    for r_task in relay_bundle.tasks:
        import time as _time
        from collections import Counter as _Counter
        from omni_agent.core.pipeline_telemetry import (
            FunnelTracker,
            append_pipeline_trace,
            matches_positive_category_guard,
        )

        t_ingest_start = _time.monotonic()
        task = relay_task_to_shopping_task(r_task)
        tracker = FunnelTracker(task_id=task.task_id, raw_query=task.raw_query)

        raw_offers = [
            relay_offer_to_normalized_offer(ro, task, landed_engine=engine)
            for ro in r_task.offers
        ]
        for ch_k, cnt in _Counter(str(o.channel or "").lower() for o in raw_offers).items():
            tracker.record_stage(ch_k, "raw", cnt)

        excludes = list(r_task.exclude_keywords or [])
        device_aliases: list[str] = []
        if r_task.target_device_id:
            dev_aliases, dev_excludes = _load_device_rules(r_task.target_device_id)
            device_aliases.extend(dev_aliases)
            excludes.extend(dev_excludes)

        hard_excludes = [kw for kw in excludes if _is_product_hard_exclude(kw)]
        variant_excludes = [kw for kw in excludes if not _is_product_hard_exclude(kw)]
        min_by_ch = {str(k).lower(): float(v) for k, v in (r_task.min_budget_by_channel or {}).items() if v}

        after_cat_cnt: dict[str, int] = {}
        after_dev_cnt: dict[str, int] = {}
        after_exc_cnt: dict[str, int] = {}
        deduped: dict[str, NormalizedOffer] = {}
        for o in raw_offers:
            if o.offer_id in deduped:
                continue
            ch_key = str(o.channel or "").lower()
            if not matches_positive_category_guard(o.title, task.category):
                tracker.record_drop(ch_key, f"category_guard:{task.category}", o.title)
                continue
            if r_task.must_include_any and not matches_positive_category_guard(
                o.title, "", must_include_any=r_task.must_include_any
            ):
                tracker.record_drop(ch_key, "must_include_missing", o.title)
                continue
            after_cat_cnt[ch_key] = after_cat_cnt.get(ch_key, 0) + 1

            if device_aliases and not _matches_device_aliases(o.title, device_aliases):
                tracker.record_drop(ch_key, "device_alias_missing", o.title)
                continue
            after_dev_cnt[ch_key] = after_dev_cnt.get(ch_key, 0) + 1

            if hard_excludes and _matches_exclude_keywords(o.title, hard_excludes):
                tracker.record_drop(ch_key, "hard_exclude", o.title)
                continue
            if variant_excludes and _matches_exclude_keywords(o.title, variant_excludes):
                has_standalone_target = bool(
                    device_aliases and _has_standalone_device_alias(o.title, device_aliases)
                )
                title_low_stripped = (o.title or "").strip().lower()
                starts_with_variant_ex = any(
                    title_low_stripped.startswith(str(kw).strip().lower())
                    for kw in variant_excludes
                    if str(kw).strip()
                )
                has_canonical_mpn = bool(
                    not device_aliases
                    and task.canonical_mpns
                    and not starts_with_variant_ex
                    and any(
                        str(mpn).strip().lower() in title_low_stripped
                        for mpn in task.canonical_mpns
                        if len(str(mpn).strip()) >= 3
                    )
                )
                if has_standalone_target:
                    o.specs["multi_sku_select_model"] = True
                    o.specs["soft_variant_warning"] = True
                elif has_canonical_mpn:
                    o.specs["soft_variant_warning"] = True
                else:
                    tracker.record_drop(ch_key, "variant_exclude", o.title)
                    continue
            after_exc_cnt[ch_key] = after_exc_cnt.get(ch_key, 0) + 1

            min_floor = min_by_ch.get(ch_key, r_task.min_budget_uah)
            if (
                min_floor
                and min_floor > 0
                and o.landed_cost.realistic_landed_uah < min_floor
            ):
                tracker.record_drop(ch_key, f"min_floor<{int(min_floor)}", o.title)
                continue
            if (
                task.max_budget_uah
                and task.max_budget_uah > 0
                and o.landed_cost.realistic_landed_uah > task.max_budget_uah * 2.5
            ):
                tracker.record_drop(ch_key, "max_ceiling", o.title)
                continue
            if o.offer_id in seen_global_offer_ids:
                o = o.model_copy(update={"offer_id": f"{task.task_id}__{o.offer_id}"})
            deduped[o.offer_id] = o
            seen_global_offer_ids.add(o.offer_id)

        for ch_k, cnt in after_cat_cnt.items():
            tracker.record_stage(ch_k, "after_category", cnt)
        for ch_k, cnt in after_dev_cnt.items():
            tracker.record_stage(ch_k, "after_device", cnt)
        for ch_k, cnt in after_exc_cnt.items():
            tracker.record_stage(ch_k, "after_excludes", cnt)

        offers = list(deduped.values())
        if ua_only:
            offers = [o for o in offers if o.route_country.upper() == "UA"]
        for ch_k, cnt in _Counter(str(o.channel or "").lower() for o in offers).items():
            tracker.record_stage(ch_k, "after_price_bounds", cnt)

        if r_task.expert_tiers and offers:
            from omni_agent.core.expert_ranker import evaluate_offer_expertise

            for o in offers:
                exp = evaluate_offer_expertise(
                    o.title,
                    category=task.category,
                    raw_query=task.raw_query,
                    task_tiers=r_task.expert_tiers,
                )
                if exp.get("expert_domain") == "declarative":
                    o.specs["expert_domain"] = "declarative"
                    o.specs["expert_score"] = exp["expert_score"]
                    o.specs["expert_tier"] = exp["expert_tier"]
                    o.specs["expert_badge"] = exp["expert_badge"]
                    o.specs["expert_brand"] = exp["expert_brand"]
                    o.specs["expert_summary_uk"] = exp["expert_summary_uk"]

        # Sprint 13/14 Dual-Panel Jury (Panel A Relevance + Panel B Fraud/Risk + RALC)
        # + 100% Vision-Verified Refill Gate, governed by BlackoutPowerManager (strict fail-open)
        import os as _os

        effective_skip_ai = bool(skip_local_ai) or (
            _os.environ.get("OMNI_SKIP_LOCAL_AI", "0").strip().lower() in ("1", "true", "yes")
        )
        sku_in_fast_mode = _os.environ.get("OMNI_SKU_IN_FAST_MODE", "0").strip().lower() in (
            "1", "true", "yes"
        )
        local_ai_enabled = bool(
            _os.environ.get("OMNI_LOCAL_VERIFIER_URL", "").strip()
            or _os.environ.get("OMNI_JEV_DECIDER_URL", "").strip()
            or _os.environ.get("OMNI_RISK_JEV_URL", "").strip()
        )
        allow_battery_ai = _os.environ.get("OMNI_ALLOW_BATTERY_AI", "0").strip().lower() in (
            "1",
            "true",
            "yes",
        )
        power_profile = None
        try:
            from omni_agent.core.power_manager import BlackoutPowerManager

            with BlackoutPowerManager(db_path=db_path) as pm:
                power_profile, _pm_tr = pm.evaluate()
        except Exception:
            power_profile = None

        ai_allowed_by_power = (
            True
            if (allow_battery_ai or power_profile is None)
            else bool(power_profile.allow_ai)
        )
        jev_allowed_by_power = (
            True
            if (allow_battery_ai or power_profile is None)
            else bool(power_profile.allow_ai and power_profile.allow_jev_e2b)
        )
        vision_allowed_by_power = (
            True
            if (allow_battery_ai or power_profile is None)
            else bool(power_profile.allow_ai and power_profile.allow_vision_e4b and power_profile.vision_slots > 0)
        )

        # Panel A: Relevance Jury (5 jurors + Jev) when local AI is configured & power allows
        t_pa = _time.monotonic()
        is_eco_mode = power_profile is not None and getattr(power_profile.mode, "value", "") == "BATTERY_ECO"
        if local_ai_enabled and jev_allowed_by_power and not effective_skip_ai and offers:
            if progress_callback is not None:
                await progress_callback(
                    f"🧠 [2/4] Панель A (релевантність): перевіряю {len(offers)} пропозицій…"
                )
            try:
                from omni_agent.core.jury_verifier import EnsembleJuryVerifier

                task_meta = {
                    "target_device_id": r_task.target_device_id,
                    "exclude_keywords": list(r_task.exclude_keywords or []),
                    "min_budget_uah": r_task.min_budget_uah,
                    "min_budget_by_channel": dict(r_task.min_budget_by_channel or {}),
                }
                default_jev = 12 if is_eco_mode else int(_os.environ.get("OMNI_JEV_MAX_CANDIDATES", "40") or 40)
                jury = EnsembleJuryVerifier(db_path=db_path)
                jury_map = await jury.verify_offers(
                    offers,
                    task,
                    task_meta=task_meta,
                    max_jev_calls=max(0, default_jev),
                )

                kept_after_jury: list[NormalizedOffer] = []
                for o in offers:
                    dec = jury_map.get(o.offer_id)
                    if dec is None:
                        kept_after_jury.append(o)
                        continue
                    if dec.verdict == "REJECT":
                        tracker.record_drop(str(o.channel or "").lower(), f"jury:{dec.rule_triggered}", o.title)
                        continue
                    o.specs["jury_verdict"] = dec.verdict
                    o.specs["jury_p_match"] = round(dec.p_match, 3)
                    o.specs["jury_badge"] = dec.badge_uk
                    o.specs["jury_rule"] = dec.rule_triggered
                    o.specs["jury_soft_penalty"] = dec.soft_penalty
                    kept_after_jury.append(o)
                if kept_after_jury:
                    offers = kept_after_jury
            except Exception:
                pass
        tracker.set_timing("panel_a_s", round(_time.monotonic() - t_pa, 2))
        for ch_k, cnt in _Counter(str(o.channel or "").lower() for o in offers).items():
            tracker.record_stage(ch_k, "after_panel_a_jury", cnt)

        # Phase-2 AliExpress SKU Price & Option Resolver (top-5 AliExpress offers when local Chrome profile exists)
        sku_resolver_enabled = _os.environ.get("OMNI_ENABLE_SKU_RESOLVER", "1").strip().lower() not in (
            "0", "false", "no", "off"
        )
        prof_dir = Path((_os.environ.get("OMNI_CHROME_PROFILE_DIR") or "data/chrome_profile").strip()).expanduser()
        if offers and (not skip_local_ai or sku_in_fast_mode) and sku_resolver_enabled and prof_dir.is_dir():
            ali_cands = [o for o in offers if str(o.channel or "").lower() == "aliexpress" and "/item/" in (o.url or "").lower()]
            if ali_cands:
                try:
                    import asyncio as _asyncio
                    from omni_agent.core.aliexpress_sku_resolver import resolve_aliexpress_offer_sku

                    # Prioritize multi-SKU listings first, then cheapest
                    ali_cands.sort(
                        key=lambda o: (
                            0 if o.specs.get("multi_sku_select_model") else 1,
                            float(o.landed_cost.realistic_landed_uah or 1e9),
                        )
                    )
                    max_sku = max(1, min(8, int(_os.environ.get("OMNI_SKU_MAX_OFFERS", "5") or 5)))
                    sku_delay = max(0.0, float(_os.environ.get("OMNI_SKU_DELAY_SEC", "6.0") or 6.0))
                    targets = ali_cands[:max_sku]
                    if progress_callback is not None:
                        await progress_callback(
                            f"🎯 [2.5/4] Уточнюю точні SKU-ціни на AliExpress ({len(targets)} лотів)…"
                        )
                    t_sku = _time.monotonic()
                    resolved_cnt = 0
                    for idx_s, ao in enumerate(targets):
                        if idx_s > 0 and sku_delay > 0:
                            await _asyncio.sleep(sku_delay)
                        res_sku = await _asyncio.to_thread(
                            resolve_aliexpress_offer_sku,
                            ao,
                            task,
                            target_aliases=device_aliases,
                            hard_excludes=hard_excludes,
                            variant_excludes=variant_excludes,
                            chrome_profile_dir=prof_dir,
                            landed_engine=engine,
                        )
                        if res_sku.get("status") == "RESOLVED":
                            resolved_cnt += 1
                        elif res_sku.get("status") == "ANTIBOT_BLOCKED":
                            break
                    tracker.set_timing("sku_resolve_s", round(_time.monotonic() - t_sku, 2))
                    # Drop offers proven incompatible or out-of-stock at SKU level
                    kept_sku: list[NormalizedOffer] = []
                    for o in offers:
                        if o.specs.get("sku_incompatible_or_oos"):
                            tracker.record_drop(str(o.channel or "").lower(), "sku_incompatible_or_oos", o.title)
                            continue
                        kept_sku.append(o)
                    if kept_sku:
                        offers = kept_sku
                except Exception:
                    pass

        for o in offers:
            if str(o.channel or "").lower() == "aliexpress" and not o.specs.get("sku_resolved"):
                o.specs["sku_unverified_from_price"] = True

        # Panel B: Fraud & Risk Jury (4 deterministic jurors ALWAYS + Risk-Jev when local AI & power allow) + RALC
        t_pb = _time.monotonic()
        if offers:
            if progress_callback is not None:
                mode_lbl = "детерміновано" if (effective_skip_ai or not local_ai_enabled) else "з Risk-Jev"
                await progress_callback(
                    f"🛡️ [3/4] Панель B (антифрод + RALC, {mode_lbl}): {len(offers)} пропозицій…"
                )
            try:
                from omni_agent.core.risk_jury import FraudRiskJury, RiskJevAdapter

                risk_k = float(_os.environ.get("OMNI_RALC_RISK_K", "0.45") or 0.45)
                default_risk_cand = 10 if is_eco_mode else int(_os.environ.get("OMNI_RISK_JEV_MAX_CANDIDATES", "30") or 30)
                eff_threads = power_profile.ollama_threads if power_profile is not None else 6
                eff_keep_alive = power_profile.keep_alive if power_profile is not None else "2m"
                risk_adapter = RiskJevAdapter(
                    enabled=bool(local_ai_enabled and jev_allowed_by_power and not effective_skip_ai),
                    num_thread=eff_threads,
                    keep_alive=eff_keep_alive,
                    use_battery_guard=not allow_battery_ai,
                )
                risk_jury = FraudRiskJury(
                    db_path=db_path,
                    risk_jev_adapter=risk_adapter,
                    use_battery_guard=not allow_battery_ai,
                )
                risk_map = await risk_jury.evaluate_offers(
                    offers,
                    task,
                    risk_aversion_k=risk_k,
                    max_risk_jev_calls=max(0, default_risk_cand),
                )
                kept_after_risk: list[NormalizedOffer] = []
                for o in offers:
                    r_dec = risk_map.get(o.offer_id)
                    if r_dec is None:
                        kept_after_risk.append(o)
                        continue
                    o.specs["risk_score"] = round(r_dec.risk_score, 4)
                    o.specs["ralc_uah"] = round(r_dec.ralc_uah, 2)
                    o.specs["risk_profile"] = r_dec.risk_profile
                    o.specs["risk_verdict"] = r_dec.verdict
                    o.specs["risk_badge"] = r_dec.badge_uk
                    o.specs["risk_flags"] = list(r_dec.flags or [])
                    o.specs["requires_browser_check"] = bool(r_dec.requires_browser_check)
                    if r_dec.verdict == "FRAUD_REJECT":
                        tracker.record_drop(str(o.channel or "").lower(), f"risk:{r_dec.rule_triggered}", o.title)
                        continue
                    kept_after_risk.append(o)
                if kept_after_risk:
                    offers = kept_after_risk
            except Exception:
                pass
        tracker.set_timing("panel_b_s", round(_time.monotonic() - t_pb, 2))
        for ch_k, cnt in _Counter(str(o.channel or "").lower() for o in offers).items():
            tracker.record_stage(ch_k, "after_panel_b_risk", cnt)

        # 100% Vision-Verified Refill Gate (Gemma 4 Vision) when local AI & power profile allow
        t_vis = _time.monotonic()
        vision_gate_status = "SKIPPED_FAST_SCOUT" if effective_skip_ai else ""
        if local_ai_enabled and not effective_skip_ai and offers:
            if not (ai_allowed_by_power and vision_allowed_by_power):
                vision_gate_status = "PAUSED_BATTERY"
                for o in offers[:10]:
                    o.specs["vision_verified"] = False
                    o.specs["vision_gate_status"] = "PAUSED_BATTERY"
            else:
                try:
                    if progress_callback is not None:
                        await progress_callback(
                            f"👁️ [4/4] Gemma 4 Vision перевіряє фото й характеристики Топ-10…"
                        )
                    # Free gemma4:e2b (~4.6 GB) before loading gemma4:e4b (~6.6 GB) to avoid swap on 16GB laptops
                    jev_m = (_os.environ.get("OMNI_JEV_MODEL") or "gemma4:e2b").strip()
                    vis_m = (_os.environ.get("OMNI_VISION_MODEL") or "gemma4:e4b").strip()
                    if jev_m and vis_m and jev_m != vis_m:
                        try:
                            from omni_agent.core.power_manager import BlackoutPowerManager

                            with BlackoutPowerManager(db_path=db_path) as pm_unload:
                                await pm_unload.unload_ollama_models([jev_m])
                        except Exception:
                            pass

                    from omni_agent.core.research_scheduler import compute_research_tier
                    from omni_agent.core.vision_judge import MultimodalVisionJudge, VisionRefillGate

                    tier_cfg = compute_research_tier(task.max_budget_uah)
                    slots_env = int(_os.environ.get("OMNI_VISION_SLOTS", "10") or 10)
                    slots_needed = max(slots_env, tier_cfg.vision_top_n)
                    if power_profile is not None and not allow_battery_ai:
                        slots_needed = min(slots_needed, max(0, int(power_profile.vision_slots)))
                    min_prob = float(_os.environ.get("OMNI_VISION_MIN_PROB", "0.60") or 0.60)
                    fetch_html = _os.environ.get("OMNI_VISION_FETCH_HTML", "0").strip().lower() in (
                        "1",
                        "true",
                        "yes",
                    )

                    ralc_leaders = sorted(
                        offers,
                        key=lambda x: (
                            float(x.specs.get("ralc_uah") or x.landed_cost.realistic_landed_uah or 1e9),
                            float(x.landed_cost.realistic_landed_uah or 1e9),
                        ),
                    )
                    v_judge = MultimodalVisionJudge(db_path=db_path)
                    gate = VisionRefillGate(
                        judge=v_judge,
                        min_final_prob=min_prob,
                        fetch_product_html=fetch_html,
                        min_battery_pct=tier_cfg.min_battery_pct,
                        respect_battery_guard=not allow_battery_ai,
                    )
                    gate_res = await gate.fill_verified_slots(
                        task,
                        ralc_leaders,
                        slots_needed=slots_needed,
                        allow_used=include_used,
                    )
                    vision_gate_status = gate_res.vision_status
                    rej_by_id = {r.offer_id: r.reason for r in gate_res.rejected}
                    accepted_ids = set(gate_res.accepted_offer_ids)
                    kept_after_vision: list[NormalizedOffer] = []
                    for o in offers:
                        if o.offer_id in rej_by_id:
                            tracker.record_drop(str(o.channel or "").lower(), f"vision:{rej_by_id[o.offer_id]}", o.title)
                            continue
                        vv = gate_res.verdicts_by_offer_id.get(o.offer_id)
                        if vv is not None:
                            o.specs["vision_prob"] = round(vv.final_prob, 3)
                            o.specs["vision_verdict_uk"] = vv.verdict_uk
                            o.specs["vision_traps"] = list(vv.hidden_traps or [])
                            o.specs["vision_used_image"] = vv.used_image
                            o.specs["vision_verified"] = o.offer_id in accepted_ids
                            o.specs["vision_gate_status"] = gate_res.vision_status
                        elif o.offer_id in gate_res.unverified_fallback_ids:
                            o.specs["vision_verified"] = False
                            o.specs["vision_gate_status"] = gate_res.vision_status
                        kept_after_vision.append(o)
                    if kept_after_vision:
                        offers = kept_after_vision
                except Exception:
                    # Strict fail-open: never block harvest ingestion if local AI runtime errors
                    pass
        tracker.set_timing("vision_s", round(_time.monotonic() - t_vis, 2))
        for ch_k, cnt in _Counter(str(o.channel or "").lower() for o in offers).items():
            tracker.record_stage(ch_k, "after_vision_gate", cnt)

        ua_new_prices = [
            o.landed_cost.realistic_landed_uah
            for o in offers
            if o.route_country == "UA" and o.condition.code == ConditionCode.BRAND_NEW and o.price_raw > 0
        ]
        best_ua_uah = min(ua_new_prices) if ua_new_prices else (task.target_price_uah or task.max_budget_uah)

        manual_links = [
            relay_manual_link_to_model(ml, task, best_ua_uah=best_ua_uah, landed_engine=engine)
            for ml in r_task.manual_links
        ]
        if ua_only:
            manual_links = [m for m in manual_links if m.route_country.upper() == "UA"]

        res = await orch.run_task(
            task,
            ua_only=ua_only,
            include_used=include_used,
            injected_offers=offers,
            injected_manual_links=manual_links,
            push_to_gsheets=push_to_gsheets,
            backup_to_drive=backup_to_drive,
        )
        # Capture StatisticalFunnelEngine prune & quarantine reasons so there is never a blind spot
        funnel_audit = res.get("funnel_audit") or {}
        for po in (funnel_audit.get("pruned_offers") or []):
            pch = str(po.get("channel") or "").lower()
            preason = str(po.get("prune_reason") or "pruned")[:48]
            ptitle = str(po.get("title") or "")
            if pch:
                tracker.record_drop(pch, f"funnel:{preason}", ptitle)
        for qo in (funnel_audit.get("quarantine_offers") or []):
            qch = str(qo.get("channel") or "").lower()
            qreason = str(qo.get("prune_reason") or "quarantine")[:48]
            qtitle = str(qo.get("title") or "")
            if qch:
                tracker.record_drop(qch, f"quarantine:{qreason}", qtitle)

        for ch_k, cnt in _Counter(str(o.get("channel") or "").lower() for o in (res.get("ranked_offers") or [])).items():
            tracker.record_stage(ch_k, "final_ranked", cnt)
        tracker.set_timing("total_ingest_s", round(_time.monotonic() - t_ingest_start, 2))
        try:
            log_file = Path(db_path).parent / "logs" / "pipeline_runs.jsonl"
            trace = tracker.build_trace(
                vision_gate_status=vision_gate_status,
                power_mode=(power_profile.mode.value if power_profile is not None else ""),
            )
            append_pipeline_trace(trace, log_path=log_file)
        except Exception:
            pass
        results.append(res)

    return results


async def ingest_relay_file(
    path: str | Path,
    *,
    orchestrator: Optional[OmniOrchestrator] = None,
    db_path: str | Path = "data/shopping_hub.db",
    reports_dir: str | Path = "reports",
    ua_only: bool = False,
    include_used: bool = False,
    push_to_gsheets: bool = False,
    backup_to_drive: bool = False,
    skip_local_ai: bool = False,
    progress_callback: Optional[Any] = None,
) -> list[dict[str, Any]]:
    relay_path = Path(path)
    raw = json.loads(relay_path.read_text(encoding="utf-8"))
    return await ingest_relay_bundle(
        raw,
        orchestrator=orchestrator,
        db_path=db_path,
        reports_dir=reports_dir,
        ua_only=ua_only,
        include_used=include_used,
        push_to_gsheets=push_to_gsheets,
        backup_to_drive=backup_to_drive,
        skip_local_ai=skip_local_ai,
        progress_callback=progress_callback,
    )
