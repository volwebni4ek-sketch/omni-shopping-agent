from __future__ import annotations

import math
from typing import Any, Optional

from omni_agent.core.models import (
    ChannelTrustTier,
    ConditionCode,
    DealTierBadge,
    NormalizedOffer,
)


class ParetoTopsisEngine:
    """
    Multi-Criteria Decision Analysis Engine:
      1. Pareto Frontier computation (maximize effective_quality_score & channel_score,
         minimize realistic_landed_uah)
      2. Vector-normalized TOPSIS ranking with cost + benefit criteria
      3. Top-Chart Quartet builder & Hard Trade-Off dilemma generator
    """

    @staticmethod
    def compute_pareto_frontier(offers: list[NormalizedOffer]) -> list[NormalizedOffer]:
        """
        Marks offer.is_pareto = True for non-dominated offers.
        If offer.deal_badge == STANDARD_VALID and offer.is_pareto, upgrades to PARETO_OPTIMAL.
        Returns the list of Pareto-optimal offers.
        """
        frontier: list[NormalizedOffer] = []
        for i, cand in enumerate(offers):
            dominated = False
            for j, other in enumerate(offers):
                if i == j:
                    continue
                q_ok = other.effective_quality_score >= cand.effective_quality_score
                c_ok = other.channel_score >= cand.channel_score
                p_ok = other.landed_cost.realistic_landed_uah <= cand.landed_cost.realistic_landed_uah

                strictly_better = (
                    other.effective_quality_score > cand.effective_quality_score
                    or other.channel_score > cand.channel_score
                    or other.landed_cost.realistic_landed_uah < cand.landed_cost.realistic_landed_uah
                )
                if q_ok and c_ok and p_ok and strictly_better:
                    dominated = True
                    break

            cand.is_pareto = not dominated
            if cand.is_pareto:
                if cand.deal_badge == DealTierBadge.STANDARD_VALID:
                    cand.deal_badge = DealTierBadge.PARETO_OPTIMAL
                frontier.append(cand)
            else:
                if cand.deal_badge == DealTierBadge.PARETO_OPTIMAL:
                    cand.deal_badge = DealTierBadge.STANDARD_VALID

        return frontier

    @staticmethod
    def rank_with_topsis(
        offers: list[NormalizedOffer],
        price_weight: float = 0.35,
        quality_weight: float = 0.40,
        channel_weight: float = 0.25,
        relevance_weight: float = 0.0,
    ) -> list[NormalizedOffer]:
        """
        Vector-normalized TOPSIS where:
          - effective_quality_score: benefit (maximize)
          - channel_score: benefit (maximize)
          - realistic_landed_uah: cost (minimize)
          - relevance_score (optional 4th axis when relevance_weight > 0): benefit (maximize)
        Populates offer.topsis_score in [0.0, 1.0] and returns sorted descending.
        """
        if not offers:
            return []

        if len(offers) == 1:
            only = offers[0]
            only.topsis_score = round(
                min(
                    1.0,
                    max(
                        0.0,
                        (
                            quality_weight * (only.effective_quality_score / 100.0)
                            + channel_weight * (only.channel_score / 100.0)
                            + price_weight * 0.85
                            + relevance_weight * max(0.0, min(1.0, float(only.relevance_score)))
                        )
                        / max(1e-9, price_weight + quality_weight + channel_weight + relevance_weight),
                    ),
                ),
                4,
            )
            return [only]

        total_w = price_weight + quality_weight + channel_weight + max(0.0, relevance_weight)
        if total_w <= 0:
            w_p, w_q, w_c, w_r = 0.35, 0.40, 0.25, 0.0
        else:
            w_p = price_weight / total_w
            w_q = quality_weight / total_w
            w_c = channel_weight / total_w
            w_r = max(0.0, relevance_weight) / total_w

        prices = [max(1.0, float(o.landed_cost.realistic_landed_uah)) for o in offers]
        quals = [max(0.0, float(o.effective_quality_score)) for o in offers]
        chans = [max(0.0, float(o.channel_score)) for o in offers]
        rels = [max(0.01, float(o.relevance_score)) for o in offers]

        denom_p = math.sqrt(sum(v * v for v in prices)) or 1.0
        denom_q = math.sqrt(sum(v * v for v in quals)) or 1.0
        denom_c = math.sqrt(sum(v * v for v in chans)) or 1.0
        denom_r = math.sqrt(sum(v * v for v in rels)) or 1.0

        v_p = [(v / denom_p) * w_p for v in prices]
        v_q = [(v / denom_q) * w_q for v in quals]
        v_c = [(v / denom_c) * w_c for v in chans]
        v_r = [(v / denom_r) * w_r for v in rels]

        # Ideal best (A+): min cost for price, max benefit for quality, channel & relevance
        best_p, worst_p = min(v_p), max(v_p)
        best_q, worst_q = max(v_q), min(v_q)
        best_c, worst_c = max(v_c), min(v_c)
        best_r, worst_r = max(v_r), min(v_r)

        for idx, offer in enumerate(offers):
            d_best = math.sqrt(
                (v_p[idx] - best_p) ** 2
                + (v_q[idx] - best_q) ** 2
                + (v_c[idx] - best_c) ** 2
                + (v_r[idx] - best_r) ** 2
            )
            d_worst = math.sqrt(
                (v_p[idx] - worst_p) ** 2
                + (v_q[idx] - worst_q) ** 2
                + (v_c[idx] - worst_c) ** 2
                + (v_r[idx] - worst_r) ** 2
            )
            if (d_best + d_worst) == 0:
                score = 0.5
            else:
                score = d_worst / (d_best + d_worst)
            offer.topsis_score = round(score, 4)

        return sorted(offers, key=lambda o: (o.topsis_score, o.is_pareto, -o.landed_cost.realistic_landed_uah), reverse=True)

    @staticmethod
    def _build_tradeoff_summary(offer: NormalizedOffer, reference_median_uah: float) -> str:
        price = round(offer.landed_cost.realistic_landed_uah)
        parts = [
            f"Якість {offer.effective_quality_score:.1f}/100 ({offer.condition.code.value})",
            f"Канал {offer.channel_score:.0f}/100 ({offer.channel}, {offer.delivery_days} дн.)",
            f"Landed {price} ₴",
        ]
        if offer.discount_vs_median_pct >= 5.0 and reference_median_uah > 0:
            parts.append(f"вигода -{offer.discount_vs_median_pct:.1f}% від медіани")
        elif offer.discount_vs_median_pct <= -5.0 and reference_median_uah > 0:
            parts.append(f"+{abs(offer.discount_vs_median_pct):.1f}% до медіани")
        if offer.warranty_months > 0:
            parts.append(f"гарантія {offer.warranty_months} міс.")
        else:
            parts.append("без офіційної гарантії")
        return " · ".join(parts)

    @classmethod
    def build_top_chart_quartet(
        cls,
        ranked_offers: list[NormalizedOffer],
        human_review_deals: list[NormalizedOffer],
        reference_median_uah: float,
    ) -> dict[str, Any]:
        """
        Selects up to 4 distinct hero slots:
          - best_overall_topsis
          - verified_jackpot_or_import
          - best_buy_today_ua
          - smart_open_box_or_review
        Also builds hard_tradeoff_dilemmas whenever an import or Open-Box offer saves >= 15%
        vs the best local UA official offer.
        """
        all_pool = list(ranked_offers)
        for hr in human_review_deals:
            if all(o.offer_id != hr.offer_id for o in all_pool):
                all_pool.append(hr)

        for offer in all_pool:
            offer.tradeoff_summary_uk = cls._build_tradeoff_summary(offer, reference_median_uah)

        used_ids: set[str] = set()
        hero_slots: dict[str, Optional[NormalizedOffer]] = {
            "best_overall_topsis": None,
            "verified_jackpot_or_import": None,
            "best_buy_today_ua": None,
            "smart_open_box_or_review": None,
        }

        # 1. best_overall_topsis
        if ranked_offers:
            hero = ranked_offers[0]
            hero_slots["best_overall_topsis"] = hero
            used_ids.add(hero.offer_id)

        # 2. verified_jackpot_or_import
        jackpot_or_import = [
            o
            for o in ranked_offers
            if o.offer_id not in used_ids
            and (o.deal_badge == DealTierBadge.VERIFIED_JACKPOT or o.route_country.upper() != "UA")
        ]
        if jackpot_or_import:
            jackpot_or_import.sort(
                key=lambda o: (
                    o.deal_badge == DealTierBadge.VERIFIED_JACKPOT,
                    o.discount_vs_median_pct,
                    o.topsis_score,
                ),
                reverse=True,
            )
            pick = jackpot_or_import[0]
            hero_slots["verified_jackpot_or_import"] = pick
            used_ids.add(pick.offer_id)

        # 3. best_buy_today_ua (in-stock local UA official/tier1-2 fast delivery)
        ua_today_cands = [
            o
            for o in ranked_offers
            if o.offer_id not in used_ids
            and o.route_country.upper() == "UA"
            and o.condition.code == ConditionCode.BRAND_NEW
            and o.delivery_days <= 4
        ]
        if not ua_today_cands:
            ua_today_cands = [
                o
                for o in ranked_offers
                if o.offer_id not in used_ids and o.route_country.upper() == "UA"
            ]
        if ua_today_cands:
            ua_today_cands.sort(
                key=lambda o: (
                    o.trust_tier == ChannelTrustTier.TIER_1_OFFICIAL,
                    o.topsis_score,
                    -o.landed_cost.realistic_landed_uah,
                ),
                reverse=True,
            )
            pick = ua_today_cands[0]
            hero_slots["best_buy_today_ua"] = pick
            used_ids.add(pick.offer_id)

        # 4. smart_open_box_or_review
        review_or_openbox = [
            o
            for o in (list(human_review_deals) + list(ranked_offers))
            if o.offer_id not in used_ids
            and (
                o.deal_badge == DealTierBadge.HUMAN_REVIEW_DEAL
                or o.condition.code in (ConditionCode.OPEN_BOX, ConditionCode.REFURBISHED)
            )
        ]
        if review_or_openbox:
            review_or_openbox.sort(
                key=lambda o: (
                    o.deal_badge == DealTierBadge.HUMAN_REVIEW_DEAL,
                    o.discount_vs_median_pct,
                    o.topsis_score,
                ),
                reverse=True,
            )
            pick = review_or_openbox[0]
            hero_slots["smart_open_box_or_review"] = pick
            used_ids.add(pick.offer_id)

        # Build Hard Trade-Off Dilemmas: import or Open-Box saving >= 15% vs best local UA official offer
        ua_official_offers = [
            o
            for o in ranked_offers
            if o.route_country.upper() == "UA"
            and o.trust_tier == ChannelTrustTier.TIER_1_OFFICIAL
            and o.condition.code == ConditionCode.BRAND_NEW
        ]
        hard_tradeoff_dilemmas: list[dict[str, Any]] = []

        if ua_official_offers:
            best_ua = min(ua_official_offers, key=lambda o: o.landed_cost.realistic_landed_uah)
            ua_price = best_ua.landed_cost.realistic_landed_uah

            for alt in all_pool:
                if alt.offer_id == best_ua.offer_id:
                    continue
                is_import_or_openbox = (
                    alt.route_country.upper() != "UA"
                    or alt.condition.code in (ConditionCode.OPEN_BOX, ConditionCode.REFURBISHED)
                )
                if not is_import_or_openbox or ua_price <= 0:
                    continue

                alt_price = alt.landed_cost.realistic_landed_uah
                savings_uah = round(ua_price - alt_price, 2)
                savings_pct = round((savings_uah / ua_price) * 100.0, 1)

                if savings_pct >= 15.0:
                    extra_wait_days = max(0, alt.delivery_days - best_ua.delivery_days)
                    warranty_delta_months = alt.warranty_months - best_ua.warranty_months
                    hard_tradeoff_dilemmas.append(
                        {
                            "baseline_ua_offer_id": best_ua.offer_id,
                            "baseline_ua_title": best_ua.title,
                            "baseline_ua_price_uah": round(ua_price, 2),
                            "challenger_offer_id": alt.offer_id,
                            "challenger_title": alt.title,
                            "challenger_channel": alt.channel,
                            "challenger_route": alt.route_country,
                            "challenger_condition": alt.condition.code.value,
                            "challenger_price_uah": round(alt_price, 2),
                            "savings_uah": savings_uah,
                            "savings_pct": savings_pct,
                            "extra_wait_days": extra_wait_days,
                            "warranty_delta_months": warranty_delta_months,
                            "dilemma_uk": (
                                f"Економія {round(savings_uah)} ₴ (-{savings_pct:.1f}%) на {alt.channel} "
                                f"({alt.route_country}, {alt.condition.code.value}) vs офіційний UA ({best_ua.channel}): "
                                f"очікування +{extra_wait_days} дн., гарантія {alt.warranty_months} міс. vs {best_ua.warranty_months} міс."
                            ),
                        }
                    )

        hard_tradeoff_dilemmas.sort(key=lambda d: d["savings_uah"], reverse=True)

        return {
            "quartet": hero_slots,
            "hard_tradeoff_dilemmas": hard_tradeoff_dilemmas,
            "reference_median_uah": reference_median_uah,
        }


_UA_MARKET_CHANNELS = frozenset({"rozetka", "prom", "hotline", "olx"})


def _offer_landed_price(offer: dict[str, Any]) -> float:
    lc = offer.get("landed_cost") or {}
    try:
        p = float(lc.get("realistic_landed_uah") or lc.get("base_price_uah") or 0.0)
        return p if p > 0 else 0.0
    except (TypeError, ValueError):
        return 0.0


def _offer_expert_info(offer: dict[str, Any]) -> tuple[str, float]:
    specs = offer.get("specs") if isinstance(offer.get("specs"), dict) else {}
    tier = str(specs.get("expert_tier") or "").upper()
    score = specs.get("expert_score")
    if tier in {"S", "A", "B", "C", "D"} and score is not None:
        try:
            return tier, float(score)
        except (TypeError, ValueError):
            pass
    from omni_agent.core.expert_ranker import evaluate_offer_expertise

    ev = evaluate_offer_expertise(
        str(offer.get("title") or ""),
        base_quality_score=float(offer.get("quality_score") or 0.0),
    )
    return str(ev.get("expert_tier") or "C").upper(), float(ev.get("expert_score") or 55.0)


def compute_diversified_market_stats(offers: list[dict[str, Any]]) -> dict[str, Any]:
    """
    Compute diversified market-median reference statistics across channels & sellers.
    Median confidence scales from 0..1 based on channel diversity, seller diversity,
    and sample size so narrow/single-seller cohorts never over-penalize real deals.
    """
    import statistics as _stats

    prices: list[float] = []
    ua_prices: list[float] = []
    channels: set[str] = set()
    sellers: set[str] = set()
    tier_buckets: dict[str, list[tuple[float, str, str]]] = {}

    for o in offers:
        p = _offer_landed_price(o)
        if p <= 0:
            continue
        ch = str(o.get("channel") or "").strip().lower()
        seller = str(o.get("store_name") or o.get("seller_name") or ch).strip().lower()
        prices.append(p)
        if ch:
            channels.add(ch)
        if seller:
            sellers.add(f"{ch}:{seller}")
        if ch in _UA_MARKET_CHANNELS:
            ua_prices.append(p)
        tier, _ = _offer_expert_info(o)
        tier_buckets.setdefault(tier, []).append((p, ch, f"{ch}:{seller}"))

    n = len(prices)
    overall_median = round(float(_stats.median(prices)), 2) if n else 0.0
    ua_median = round(float(_stats.median(ua_prices)), 2) if len(ua_prices) >= 2 else 0.0

    ch_factor = min(1.0, len(channels) / 2.0)
    seller_factor = min(1.0, len(sellers) / 4.0)
    size_factor = min(1.0, n / 6.0)
    confidence = round(0.40 * ch_factor + 0.35 * seller_factor + 0.25 * size_factor, 3)

    tier_stats: dict[str, dict[str, Any]] = {}
    for t_key, items in tier_buckets.items():
        if len(items) < 3:
            continue
        t_prices = [x[0] for x in items]
        t_chs = {x[1] for x in items if x[1]}
        t_sellers = {x[2] for x in items if x[2]}
        t_conf = round(
            0.40 * min(1.0, len(t_chs) / 2.0)
            + 0.35 * min(1.0, len(t_sellers) / 4.0)
            + 0.25 * min(1.0, len(items) / 5.0),
            3,
        )
        tier_stats[t_key] = {
            "median_uah": round(float(_stats.median(t_prices)), 2),
            "sample_size": len(items),
            "unique_channels": len(t_chs),
            "unique_sellers": len(t_sellers),
            "confidence": t_conf,
        }

    return {
        "overall_median_uah": overall_median,
        "ua_median_uah": ua_median,
        "sample_size": n,
        "unique_channels": len(channels),
        "unique_sellers": len(sellers),
        "median_confidence": confidence,
        "tier_stats": tier_stats,
    }


def score_offer_multifactor(
    offer: dict[str, Any],
    market_stats: dict[str, Any],
    *,
    urgency: str = "relaxed",
) -> dict[str, Any]:
    """
    Unified 6-factor offer score (0..100, higher is better):
      1. Expert quality tier/score (40%)
      2. Price vs diversified market median (30%) — rewards -10%..-70% deals;
         only flags extreme bait at <= -78% when median_confidence >= 0.45
      3. Risk jury & SKU verification (15%)
      4. Seller trust tier & social proof (10%)
      5. Cross-channel UA arbitrage & convenience (5%)
    """
    price = _offer_landed_price(offer)
    specs = offer.get("specs") if isinstance(offer.get("specs"), dict) else {}
    ralc_val = float(offer.get("risk_adjusted_landed_cost_uah") or specs.get("ralc_uah") or 0.0)
    if ralc_val <= 0:
        ralc_val = price if price > 0 else 9e9
    eff_price = price if price > 0 else ralc_val
    # Use RALC for value comparison when available so high-risk offers don't look artificially cheap
    value_price = ralc_val if ralc_val < 9e8 else eff_price

    tier, expert_score = _offer_expert_info(offer)
    ch = str(offer.get("channel") or "").strip().lower()

    tier_stat = (market_stats.get("tier_stats") or {}).get(tier)
    if tier_stat and float(tier_stat.get("median_uah") or 0.0) > 0:
        ref_median = float(tier_stat["median_uah"])
        med_conf = float(tier_stat.get("confidence") or 0.0)
        ref_channels = int(tier_stat.get("unique_channels") or 1)
    else:
        ref_median = float(market_stats.get("overall_median_uah") or 0.0)
        med_conf = float(market_stats.get("median_confidence") or 0.0)
        ref_channels = int(market_stats.get("unique_channels") or 1)

    delta_pct = 0.0
    is_extreme_bait = False
    is_verify_bargain = False
    if ref_median > 0 and eff_price > 0:
        delta_pct = round(((eff_price - ref_median) / ref_median) * 100.0, 1)
        drop_ratio = (ref_median - eff_price) / ref_median
        if med_conf >= 0.45 and drop_ratio >= 0.78:
            is_extreme_bait = True
        elif med_conf >= 0.45 and drop_ratio >= 0.70:
            is_verify_bargain = True

    # 1. Quality sub-score (0..100)
    q_sub = max(0.0, min(100.0, expert_score))

    # 2. Price-to-median value sub-score (0..100), weighted by median confidence
    if ref_median > 0 and value_price > 0:
        if is_extreme_bait:
            raw_val = 15.0  # Extreme -78%+ bait penalty
        else:
            # ratio=1.0 -> 65, ratio=0.70 (-30%) -> 87, ratio=0.50 (-50%) -> 98, ratio=1.50 (+50%) -> 35
            ratio = value_price / ref_median
            raw_val = max(10.0, min(100.0, 65.0 + (1.0 - ratio) * 70.0))
            if is_verify_bargain:
                raw_val = min(raw_val, 82.0)  # Cap slightly until verified, never kill
        val_sub = med_conf * raw_val + (1.0 - med_conf) * 60.0
    else:
        val_sub = 60.0

    # 3. Risk & verification sub-score (0..100)
    rj = offer.get("risk_jury") if isinstance(offer.get("risk_jury"), dict) else {}
    raw_risk = specs.get("risk_score")
    p_junk = float(raw_risk) if raw_risk is not None else float(rj.get("p_junk") or 0.15)
    sku_verified = bool(specs.get("sku_resolved") or specs.get("sku_variant_name"))
    risk_sub = max(0.0, min(100.0, (1.0 - p_junk) * 90.0 + (12.0 if sku_verified else 0.0)))
    if is_extreme_bait:
        risk_sub = min(risk_sub, 25.0)

    # 4. Seller trust & social proof sub-score (0..100)
    trust_tier = int(offer.get("trust_tier") or 2)
    trust_base = {1: 88.0, 2: 72.0, 3: 52.0}.get(trust_tier, 65.0)
    orders = int(offer.get("orders_or_reviews") or 0)
    social_bonus = min(14.0, math.log1p(max(0, orders)) * 2.5)
    trust_sub = min(100.0, trust_base + social_bonus)

    # 5. Cross-channel UA arbitrage & convenience sub-score (0..100)
    ua_median = float(market_stats.get("ua_median_uah") or 0.0)
    ua_arb_pct: Optional[float] = None
    arb_sub = 65.0
    if ua_median > 0 and eff_price > 0:
        ua_arb_pct = round(((ua_median - eff_price) / ua_median) * 100.0, 1)
        if ch not in _UA_MARKET_CHANNELS:
            if ua_arb_pct >= 25.0 and not is_extreme_bait:
                arb_sub = 95.0 if urgency != "urgent" else 78.0
            elif ua_arb_pct <= 12.0:
                arb_sub = 45.0  # Small savings vs UA -> UA local is better
        else:
            arb_sub = 85.0 if urgency == "urgent" else 75.0

    omni_score = round(
        0.40 * q_sub + 0.30 * val_sub + 0.15 * risk_sub + 0.10 * trust_sub + 0.05 * arb_sub,
        2,
    )

    badge_uk = ""
    if is_extreme_bait:
        badge_uk = f"⚠️ {delta_pct:+.0f}% від медіани ({ref_median:,.0f} ₴) — підозріла приманка".replace(",", " ")
    elif ref_median > 0 and med_conf >= 0.45 and delta_pct <= -15.0:
        ch_lbl = f" · {ref_channels} кан." if ref_channels >= 2 else ""
        badge_uk = f"📉 {delta_pct:+.0f}% від медіани ({ref_median:,.0f} ₴{ch_lbl})".replace(",", " ")
    elif ua_arb_pct is not None and ch not in _UA_MARKET_CHANNELS and ua_arb_pct >= 22.0 and not is_extreme_bait:
        badge_uk = f"🌍 -{ua_arb_pct:.0f}% vs УА ({ua_median:,.0f} ₴)".replace(",", " ")

    return {
        "omni_score": omni_score,
        "ref_median_uah": ref_median,
        "delta_vs_median_pct": delta_pct,
        "median_confidence": med_conf,
        "is_extreme_bait": is_extreme_bait,
        "is_verify_bargain": is_verify_bargain,
        "ua_arbitrage_pct": ua_arb_pct,
        "badge_uk": badge_uk,
    }

