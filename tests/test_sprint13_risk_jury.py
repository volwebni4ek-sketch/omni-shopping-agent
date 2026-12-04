from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import httpx
import pytest

from omni_agent.core import risk_jury
from omni_agent.core.condition_grader import ConditionGrader
from omni_agent.core.landed_cost import LandedCostEngine
from omni_agent.core.models import (
    ChannelTrustTier,
    CustomsMode,
    LandedCostResult,
    NormalizedOffer,
    ShoppingTask,
)
from omni_agent.core.risk_jury import (
    RISK_JEV_QUESTION_IDS,
    BaitSwitchPriceJuror,
    FraudRiskJury,
    LogisticsCustomsRiskJuror,
    RiskJevAdapter,
    RiskJevJuror,
    RiskJuryDecision,
    RiskJurorVote,
    SellerReputationJuror,
    TitleSpamJuror,
    classify_risk_profile,
    compute_ralc,
    compute_risk_cache_key,
)


def _mk_offer(
    oid: str,
    title: str,
    price_raw: float,
    *,
    task_id: str = "TASK-PIXEL-GLASS",
    canonical_id: str = "CANON-SPIGEN-AGL08442",
    channel: str = "rozetka",
    route_country: str = "UA",
    currency: str = "UAH",
    store_name: str = "Rozetka",
    trust_tier: ChannelTrustTier = ChannelTrustTier.TIER_1_OFFICIAL,
    seller_rating: float | None = 4.9,
    orders_or_reviews: int = 240,
    mpn_codes: list[str] | None = None,
    specs: dict[str, Any] | None = None,
    landed_cost: LandedCostResult | None = None,
) -> NormalizedOffer:
    if landed_cost is None:
        engine = LandedCostEngine()
        landed_cost = engine.calculate(
            price_raw,
            currency,
            route_country=route_country,
            customs_mode=CustomsMode.STANDARD_150EUR,
        )
    return NormalizedOffer(
        offer_id=oid,
        task_id=task_id,
        canonical_id=canonical_id,
        channel=channel,
        route_country=route_country,
        store_name=store_name,
        trust_tier=trust_tier,
        title=title,
        mpn_codes=mpn_codes or [],
        url=f"https://example.com/offer/{oid}",
        price_raw=price_raw,
        currency=currency,
        seller_rating=seller_rating,
        orders_or_reviews=orders_or_reviews,
        condition=ConditionGrader.grade(title),
        landed_cost=landed_cost,
        specs=specs or {},
    )


def _sample_task() -> ShoppingTask:
    return ShoppingTask(
        task_id="TASK-PIXEL-GLASS",
        raw_query="Spigen Glas.tR EZ Fit Google Pixel 10 Pro AGL08442",
        canonical_mpns=["AGL08442"],
        category="accessory",
        target_price_uah=950.0,
        max_budget_uah=1800.0,
    )


@pytest.mark.asyncio
async def test_clean_trusted_official_offer_low_risk_pass(tmp_path: Path) -> None:
    def ollama_ok(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/chat"
        return httpx.Response(
            200,
            json={
                "model": "gemma4:e2b",
                "message": {
                    "role": "assistant",
                    "content": json.dumps(
                        {
                            qid: {"answer": "no", "confidence": 0.94}
                            for qid in RISK_JEV_QUESTION_IDS
                        }
                    ),
                },
            },
        )

    jury = FraudRiskJury(
        db_path=tmp_path / "risk.db",
        transport=httpx.MockTransport(ollama_ok),
    )
    task = _sample_task()

    official = _mk_offer(
        "off-1",
        "Захисне скло Spigen Glas.tR EZ Fit Google Pixel 10 Pro (AGL08442)",
        950.0,
        channel="rozetka",
        store_name="Rozetka Official",
        trust_tier=ChannelTrustTier.TIER_1_OFFICIAL,
        seller_rating=4.95,
        orders_or_reviews=310,
        mpn_codes=["AGL08442"],
    )
    peer1 = _mk_offer("off-2", "Spigen Glas.tR EZ Fit Pixel 10 Pro AGL08442", 990.0)
    peer2 = _mk_offer("off-3", "Spigen Glas.tR EZ Fit Pixel 10 Pro AGL08442", 920.0)

    decisions = await jury.evaluate_offers([official, peer1, peer2], task)
    dec = decisions["off-1"]

    assert isinstance(dec, RiskJuryDecision)
    assert dec.verdict == "LOW_RISK_PASS"
    assert dec.risk_profile == "LOW_RISK"
    assert dec.risk_score < 0.28
    assert dec.requires_vision_check is False
    assert dec.requires_browser_check is False
    assert "🛡️" in dec.badge_uk
    assert "official_or_tier1_trusted" in dec.flags
    assert dec.ralc_uah == compute_ralc(official.landed_cost.realistic_landed_uah, dec.risk_score)
    assert dec.ralc_uah < official.landed_cost.realistic_landed_uah * 1.05


@pytest.mark.asyncio
async def test_extreme_bait_and_switch_burner_spam_fraud_reject(tmp_path: Path) -> None:
    def offline_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    jury = FraudRiskJury(
        db_path=tmp_path / "risk_fraud.db",
        transport=httpx.MockTransport(offline_handler),
    )
    task = _sample_task()

    peers = [
        _mk_offer("p1", "Spigen Glas.tR EZ Fit Pixel 10 Pro AGL08442", 980.0),
        _mk_offer("p2", "Spigen Glas.tR EZ Fit Pixel 10 Pro AGL08442", 950.0),
        _mk_offer("p3", "Spigen Glas.tR EZ Fit Pixel 10 Pro AGL08442", 1020.0),
    ]
    # -80% below ~980 median -> ~190 UAH, burner store Shop99123456 with 0 orders, multi-brand SEO spam
    scam_offer = _mk_offer(
        "scam-1",
        "Tempered Glass iPhone 15 16 Samsung S24 S25 Pixel 9 10 Xiaomi Redmi Universal for all models",
        190.0,
        channel="aliexpress",
        route_country="CN",
        store_name="Shop99123456",
        trust_tier=ChannelTrustTier.TIER_3_UNVERIFIED,
        seller_rating=None,
        orders_or_reviews=0,
        mpn_codes=[],
        specs={"shipping_estimated": True},
    )

    decisions = await jury.evaluate_offers(peers + [scam_offer], task)
    dec = decisions["scam-1"]

    assert dec.verdict == "FRAUD_REJECT"
    assert dec.rule_triggered in ("DOUBLE_HIGH_RISK_VETO", "MAJORITY_FRAUD_CONSENSUS")
    assert "🚫" in dec.badge_uk
    assert dec.requires_vision_check is True
    assert dec.requires_browser_check is True
    assert "burner_shop_name" in dec.flags
    assert "zero_orders_unverified" in dec.flags
    assert "extreme_bait_price_drop" in dec.flags
    assert "multi_brand_stuffing" in dec.flags
    assert "seo_title_spam" in dec.flags
    assert "risk_jev_offline" in dec.flags


@pytest.mark.asyncio
async def test_risk_jev_adapter_ollama_and_strands_decider(monkeypatch: pytest.MonkeyPatch) -> None:
    task = _sample_task()
    offer = _mk_offer(
        "o-jev",
        "Spigen Glas.tR EZ Fit Google Pixel 10 Pro AGL08442",
        910.0,
        mpn_codes=["AGL08442"],
    )

    # 1. Mock Ollama /api/chat JSON
    captured_ollama: dict[str, Any] = {}

    def ollama_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/chat"
        captured_ollama.update(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "model": "gemma4:e2b",
                "message": {
                    "role": "assistant",
                    "content": json.dumps(
                        {
                            "is_sku_bait_price": {"answer": "no", "confidence": 0.95},
                            "is_counterfeit_or_clone_risk": {"answer": "no", "confidence": 0.92},
                            "is_refurb_disguised_as_new": {"answer": "no", "confidence": 0.96},
                            "is_region_or_spec_trap": {"answer": "no", "confidence": 0.94},
                            "is_seller_or_listing_suspicious": {"answer": "no", "confidence": 0.93},
                        }
                    ),
                },
            },
        )

    adapter_ollama = RiskJevAdapter(
        decider_url="",
        transport=httpx.MockTransport(ollama_handler),
    )
    res_ollama = await adapter_ollama.evaluate(offer, task, cohort_median_uah=950.0)
    assert res_ollama is not None
    assert captured_ollama["model"] == "gemma4:e2b"
    assert captured_ollama["format"] == "json"
    assert captured_ollama["keep_alive"] == "2m"
    assert captured_ollama["options"] == {"num_thread": 6, "temperature": 0.0}
    assert res_ollama["source"] == "ollama_local"
    assert res_ollama["p_risk"] < 0.15
    assert res_ollama["flags"] == []

    # 2. Mock Strands Decider /v1/decisions with noul probabilities (high risk detected)
    captured_strands: dict[str, Any] = {}

    def strands_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/decisions"
        captured_strands.update(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "model": "strands-risk-jev-v2",
                "decisions": {
                    "is_sku_bait_price": {"answer": "yes", "probability": 0.95},
                    "is_counterfeit_or_clone_risk": {"answer": "yes", "probability": 0.92},
                    "is_refurb_disguised_as_new": {"answer": "no", "probability": 0.90},
                    "is_region_or_spec_trap": {"answer": "no", "probability": 0.91},
                    "is_seller_or_listing_suspicious": {"answer": "yes", "probability": 0.89},
                },
            },
        )

    adapter_strands = RiskJevAdapter(
        decider_url="http://127.0.0.1:8091",
        transport=httpx.MockTransport(strands_handler),
    )
    juror_strands = RiskJevJuror(adapter=adapter_strands)
    vote = await juror_strands.evaluate(offer, task, cohort_median_uah=950.0)

    assert "state" in captured_strands
    assert [q["id"] for q in captured_strands["questions"]] == list(RISK_JEV_QUESTION_IDS)
    assert all(q["type"] == "noul" for q in captured_strands["questions"])
    assert vote.p_risk >= 0.78
    assert "RISK_JEV:is_sku_bait_price" in vote.flags
    assert "RISK_JEV:is_counterfeit_or_clone_risk" in vote.flags
    assert "RISK_JEV:is_seller_or_listing_suspicious" in vote.flags

    # 3. Respects check_battery_guard()
    monkeypatch.setattr(risk_jury, "check_battery_guard", lambda min_pct=25: (False, "Low battery 12%"))
    res_bat = await adapter_ollama.evaluate(offer, task)
    assert res_bat is not None
    assert res_bat["confidence"] == 0.0
    assert res_bat["p_risk"] == 0.5
    vote_bat = await RiskJevJuror(adapter=adapter_ollama).evaluate(offer, task)
    assert vote_bat.confidence == 0.0
    assert vote_bat.p_risk == 0.25
    assert "risk_jev_battery_guard" in vote_bat.flags


@pytest.mark.asyncio
async def test_risk_jev_fail_open_on_unreachable_timeout_and_malformed_json(tmp_path: Path) -> None:
    task = _sample_task()
    offer = _mk_offer(
        "o-safe",
        "Spigen Glas.tR EZ Fit Google Pixel 10 Pro AGL08442",
        930.0,
        mpn_codes=["AGL08442"],
    )

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout", request=request)

    def malformed_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"message": {"content": "not valid json {{{"}})

    def connect_err_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    for handler in (timeout_handler, malformed_handler, connect_err_handler):
        adapter = RiskJevAdapter(decider_url="", transport=httpx.MockTransport(handler))
        assert await adapter.evaluate(offer, task) is None
        vote = await RiskJevJuror(adapter=adapter).evaluate(offer, task)
        assert vote.p_risk == 0.25
        assert vote.confidence == 0.0
        assert "risk_jev_offline" in vote.flags

    # Full jury still evaluates deterministically without crashing
    jury = FraudRiskJury(
        db_path=tmp_path / "fail_open.db",
        transport=httpx.MockTransport(timeout_handler),
    )
    decision = await jury.evaluate_offer(offer, task, cohort_median_uah=950.0)
    assert decision.verdict == "LOW_RISK_PASS"
    assert "risk_jev_offline" in decision.flags


def test_logistics_customs_risk_juror_signals() -> None:
    juror = LogisticsCustomsRiskJuror()
    task = _sample_task()

    # 1. Estimated shipping on cross-border AliExpress + €150 customs duty
    lc_duty = LandedCostEngine().calculate(
        220.0,
        "EUR",
        route_country="DE",
        customs_mode=CustomsMode.STANDARD_150EUR,
    )
    cross_border = _mk_offer(
        "log-1",
        "Spigen Pixel 10 Pro Pack",
        220.0,
        channel="aliexpress",
        route_country="DE",
        currency="EUR",
        trust_tier=ChannelTrustTier.TIER_2_ESCROW,
        specs={"shipping_estimated": True},
        landed_cost=lc_duty,
    )
    v_cb = juror.evaluate(cross_border, task)
    assert "shipping_estimated_unverified" in v_cb.flags
    assert "customs_duty_applies" in v_cb.flags
    assert v_cb.p_risk >= 0.60

    # 2. Borderline €150 customs cliff warning
    lc_cliff = LandedCostEngine().calculate(
        148.0,
        "EUR",
        route_country="DE",
        customs_mode=CustomsMode.STANDARD_150EUR,
    )
    cliff_offer = _mk_offer(
        "log-2",
        "Hardware Item DE",
        148.0,
        channel="amazon_de",
        route_country="DE",
        currency="EUR",
        trust_tier=ChannelTrustTier.TIER_1_OFFICIAL,
        landed_cost=lc_cliff,
    )
    v_cliff = juror.evaluate(cliff_offer, task)
    assert "customs_cliff_warning" in v_cliff.flags
    assert v_cliff.p_risk >= 0.55

    # 3. OLX non-escrow prepayment risk
    olx_offer = _mk_offer(
        "log-3",
        "Spigen Pixel 10 Pro OLX",
        700.0,
        channel="olx",
        route_country="UA",
        trust_tier=ChannelTrustTier.TIER_3_UNVERIFIED,
        specs={"prepayment_only": True},
    )
    v_olx = juror.evaluate(olx_offer, task)
    assert "no_escrow_risk" in v_olx.flags
    assert v_olx.p_risk >= 0.80

    # 4. Safe local UA official/escrow offer
    ua_safe = _mk_offer(
        "log-4",
        "Spigen Pixel 10 Pro Rozetka",
        950.0,
        channel="rozetka",
        route_country="UA",
        trust_tier=ChannelTrustTier.TIER_1_OFFICIAL,
    )
    v_safe = juror.evaluate(ua_safe, task)
    assert "local_ua_escrow_safe" in v_safe.flags
    assert v_safe.p_risk <= 0.10


@pytest.mark.asyncio
async def test_ralc_deterministic_math_and_sqlite_wal_cache_hit(tmp_path: Path) -> None:
    db_path = tmp_path / "risk_cache.db"
    call_count = {"n": 0}

    def ollama_counter(request: httpx.Request) -> httpx.Response:
        call_count["n"] += 1
        return httpx.Response(
            200,
            json={
                "model": "gemma4:e2b",
                "message": {
                    "role": "assistant",
                    "content": json.dumps(
                        {
                            "is_sku_bait_price": {"answer": "no", "confidence": 0.90},
                            "is_counterfeit_or_clone_risk": {"answer": "no", "confidence": 0.90},
                            "is_refurb_disguised_as_new": {"answer": "no", "confidence": 0.92},
                            "is_region_or_spec_trap": {"answer": "no", "confidence": 0.91},
                            "is_seller_or_listing_suspicious": {"answer": "no", "confidence": 0.90},
                        }
                    ),
                },
            },
        )

    jury = FraudRiskJury(
        db_path=db_path,
        transport=httpx.MockTransport(ollama_counter),
    )
    task = _sample_task()

    offer = _mk_offer(
        "cache-1",
        "Spigen Glas.tR EZ Fit Google Pixel 10 Pro AGL08442",
        1000.0,
        mpn_codes=["AGL08442"],
    )
    landed = offer.landed_cost.realistic_landed_uah

    # Verify deterministic RALC & profile math directly
    assert compute_ralc(1000.0, 0.20, 0.45) == round(1000.0 * (1.0 + 0.45 * 0.20), 2)
    assert compute_ralc(1000.0, 0.0, 0.45) == 1000.0
    assert classify_risk_profile(0.27) == "LOW_RISK"
    assert classify_risk_profile(0.28) == "BALANCED_RALC"
    assert classify_risk_profile(0.55) == "BALANCED_RALC"
    assert classify_risk_profile(0.56) == "AGGRESSIVE"

    # First call -> miss, invokes transport once
    dec1 = await jury.evaluate_offer(offer, task, cohort_median_uah=1000.0, risk_aversion_k=0.45)
    assert jury.last_cache_hit is False
    assert call_count["n"] == 1
    assert dec1.ralc_uah == round(landed * (1.0 + 0.45 * dec1.risk_score), 2)

    # Second call -> SQLite cache hit, zero extra HTTP calls
    dec2 = await jury.evaluate_offer(offer, task, cohort_median_uah=1000.0, risk_aversion_k=0.45)
    assert jury.last_cache_hit is True
    assert call_count["n"] == 1
    assert dec2.risk_score == dec1.risk_score
    assert dec2.ralc_uah == dec1.ralc_uah

    # Verify WAL journal mode and 7-day TTL expiration in SQLite
    cache_key = compute_risk_cache_key(
        task.task_id,
        offer.offer_id,
        offer.title,
        landed,
        offer.store_name,
        offer.orders_or_reviews,
        1000.0,
    )
    conn = sqlite3.connect(db_path)
    mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    assert str(mode).lower() == "wal"
    row = conn.execute(
        "SELECT verdict FROM offer_risk_verdicts WHERE cache_key = ?",
        (cache_key,),
    ).fetchone()
    assert row is not None and row[0] == dec1.verdict
    conn.execute(
        "UPDATE offer_risk_verdicts SET created_at = datetime('now', '-8 days') WHERE cache_key = ?",
        (cache_key,),
    )
    conn.commit()
    conn.close()

    # After TTL expires -> cache miss, transport called again
    await jury.evaluate_offer(offer, task, cohort_median_uah=1000.0, risk_aversion_k=0.45)
    assert jury.last_cache_hit is False
    assert call_count["n"] == 2


def test_seller_bait_title_jurors_and_voting_rules() -> None:
    # SellerReputationJuror: 0..5 vs 0..100% scale normalization & Choice reward
    seller_j = SellerReputationJuror()
    task = _sample_task()

    ali_choice = _mk_offer(
        "s1",
        "Spigen Pixel 10 Pro AGL08442",
        900.0,
        channel="aliexpress",
        route_country="CN",
        store_name="Spigen Official Choice Store",
        trust_tier=ChannelTrustTier.TIER_2_ESCROW,
        seller_rating=98.5,
        orders_or_reviews=500,
    )
    v_choice = seller_j.evaluate(ali_choice, task)
    assert "official_or_tier1_trusted" in v_choice.flags
    assert v_choice.p_risk <= 0.18

    low_rated = _mk_offer(
        "s2",
        "Spigen Pixel 10 Pro",
        900.0,
        channel="aliexpress",
        route_country="CN",
        store_name="RandomTech",
        trust_tier=ChannelTrustTier.TIER_3_UNVERIFIED,
        seller_rating=3.2,
        orders_or_reviews=12,
    )
    v_low = seller_j.evaluate(low_rated, task)
    assert "low_seller_rating" in v_low.flags
    assert v_low.p_risk >= 0.75

    # BaitSwitchPriceJuror bands (relaxed: -40% is a real deal, -70%..78% verify, >=78% extreme bait)
    bait_j = BaitSwitchPriceJuror()
    normal_p = bait_j.evaluate(_mk_offer("b1", "Item", 600.0), task, cohort_median_uah=1000.0)
    assert 0.05 <= normal_p.p_risk <= 0.20
    assert normal_p.flags == []

    mod_p = bait_j.evaluate(_mk_offer("b2", "Item", 270.0), task, cohort_median_uah=1000.0)
    assert 0.48 <= mod_p.p_risk <= 0.68
    assert "suspicious_low_price_bait" in mod_p.flags

    ext_p = bait_j.evaluate(_mk_offer("b3", "Item", 180.0), task, cohort_median_uah=1000.0)
    assert 0.85 <= ext_p.p_risk <= 0.95
    assert "extreme_bait_price_drop" in ext_p.flags

    # TitleSpamJuror: conflicting voltage & missing MPN
    title_j = TitleSpamJuror()
    v_spam = title_j.evaluate(
        _mk_offer("t1", "Spot Welder 110V 220V Universal for all models", 900.0, mpn_codes=[]),
        task,
    )
    assert "seo_title_spam" in v_spam.flags
    assert "missing_expected_mpn" in v_spam.flags

    # Voting rules coverage
    def _vote(name: str, p_risk: float, conf: float = 0.90) -> RiskJurorVote:
        return RiskJurorVote(juror_name=name, p_risk=p_risk, confidence=conf, reason_uk=name)

    d_double = FraudRiskJury.apply_voting_rules(
        [
            _vote("SellerReputationJuror", 0.93, 0.85),
            _vote("BaitSwitchPriceJuror", 0.92, 0.80),
            _vote("TitleSpamJuror", 0.10),
            _vote("LogisticsCustomsRiskJuror", 0.10),
            _vote("RiskJevJuror", 0.25, 0.0),
        ],
        landed_uah=1000.0,
    )
    assert d_double.verdict == "FRAUD_REJECT"
    assert d_double.rule_triggered == "DOUBLE_HIGH_RISK_VETO"

    d_maj = FraudRiskJury.apply_voting_rules(
        [
            _vote("SellerReputationJuror", 0.75, 0.75),
            _vote("BaitSwitchPriceJuror", 0.72, 0.70),
            _vote("TitleSpamJuror", 0.78, 0.70),
            _vote("LogisticsCustomsRiskJuror", 0.10),
            _vote("RiskJevJuror", 0.10),
        ],
        landed_uah=1000.0,
    )
    assert d_maj.verdict == "FRAUD_REJECT"
    assert d_maj.rule_triggered == "MAJORITY_FRAUD_CONSENSUS"

    d_high = FraudRiskJury.apply_voting_rules(
        [
            _vote("SellerReputationJuror", 0.86, 0.90),
            _vote("BaitSwitchPriceJuror", 0.10),
            _vote("TitleSpamJuror", 0.10),
            _vote("LogisticsCustomsRiskJuror", 0.10),
            _vote("RiskJevJuror", 0.25, 0.0),
        ],
        landed_uah=1000.0,
    )
    assert d_high.verdict == "HIGH_RISK_REVIEW"
    assert d_high.requires_vision_check is True
    assert d_high.requires_browser_check is True

    d_mod = FraudRiskJury.apply_voting_rules(
        [
            _vote("SellerReputationJuror", 0.45, 0.85),
            _vote("BaitSwitchPriceJuror", 0.40, 0.85),
            _vote("TitleSpamJuror", 0.35, 0.85),
            _vote("LogisticsCustomsRiskJuror", 0.30, 0.85),
            _vote("RiskJevJuror", 0.25, 0.0),
        ],
        landed_uah=1000.0,
    )
    assert d_mod.verdict == "MODERATE_RISK"
    assert d_mod.risk_profile == "BALANCED_RALC"
    assert d_mod.requires_vision_check is True
    assert d_mod.requires_browser_check is False
