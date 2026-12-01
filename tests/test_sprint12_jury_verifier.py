from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import httpx
import pytest

from omni_agent.core.condition_grader import ConditionGrader
from omni_agent.core.jury_verifier import (
    DeviceConflictJuror,
    EnsembleJuryVerifier,
    JevDecisionAdapter,
    JevDecisionJuror,
    JurorVerdict,
    JuryDecision,
    LexicalAttributeJuror,
    PriceAnomalyJuror,
    VectorGeometryJuror,
    check_battery_guard,
    compute_verification_cache_key,
)
from omni_agent.core.landed_cost import LandedCostEngine
from omni_agent.core.models import ChannelTrustTier, NormalizedOffer, ShoppingTask


def _mk_offer(
    oid: str,
    title: str,
    price_uah: float,
    *,
    task_id: str = "TASK-GLASS-PIXEL10PRO",
    channel: str = "rozetka",
    route_country: str = "UA",
    currency: str = "UAH",
    specs: dict[str, Any] | None = None,
    mpn_codes: list[str] | None = None,
) -> NormalizedOffer:
    engine = LandedCostEngine()
    lc = engine.calculate(price_uah, currency, route_country)
    return NormalizedOffer(
        offer_id=oid,
        task_id=task_id,
        channel=channel,
        route_country=route_country,
        trust_tier=ChannelTrustTier.TIER_1_OFFICIAL,
        title=title,
        mpn_codes=mpn_codes or [],
        url=f"https://rozetka.com.ua/ua/p{oid}/",
        price_raw=price_uah,
        currency=currency,
        condition=ConditionGrader.grade(title),
        landed_cost=lc,
        specs=specs or {},
    )


def _pixel_glass_task() -> dict[str, Any]:
    return {
        "task_id": "TASK-GLASS-PIXEL10PRO",
        "target_device_id": "DEV-PHONE-PIXEL10PRO",
        "raw_query": 'Захисне скло Google Pixel 10 Pro (6.3" НЕ XL, від 500 ₴, ультразвук): Spigen EZ Fit AGL08442',
        "canonical_mpns": ["AGL08442", "Glas.tR EZ Fit", "AluminaCore"],
        "queries_i18n": {
            "uk": "захисне скло Spigen AGL08442 Pixel 10 Pro",
            "en": "Spigen Glas.tR EZ Fit Google Pixel 10 Pro AGL08442",
            "de": "Spigen Glas.tR EZ Fit Google Pixel 10 Pro Panzerglas",
        },
        "exclude_keywords": ["XL", "Pro XL", "Fold", "Privacy", "Sichtschutz", "camera protector", "Optik"],
        "min_budget_uah": 500.0,
        "min_budget_by_channel": {"aliexpress": 220.0},
        "max_budget_uah": 2400.0,
        "target_price_uah": 950.0,
    }


def test_device_conflict_juror_rules_and_hard_conflicts() -> None:
    juror = DeviceConflictJuror(devices_path="local_relay/my_devices.json")
    task = _pixel_glass_task()

    good = _mk_offer("1", "Захисне скло Spigen Glas.tR EZ Fit для Google Pixel 10 Pro (AGL08442)", 899.0)
    v_good = juror.evaluate(good, task)
    assert v_good.p_junk < 0.10
    assert v_good.flags == []

    # Device must_exclude ("XL")
    xl_bad = _mk_offer("2", "Захисне скло Spigen EZ Fit Google Pixel 10 Pro XL", 899.0)
    v_xl = juror.evaluate(xl_bad, task)
    assert v_xl.p_junk >= 0.98
    assert any("DEVICE_MUST_EXCLUDE" in f for f in v_xl.flags)

    # Missing compatible_aliases for target_device_id
    other_phone = _mk_offer("3", "Захисне скло Baseus для Honor Magic 6 Pro", 650.0)
    v_other = juror.evaluate(other_phone, task)
    assert v_other.p_junk >= 0.98
    assert any("DEVICE_ALIAS_MISSING" in f for f in v_other.flags)

    # Task exclude_keywords ("Optik")
    optik = _mk_offer("4", "Spigen Glas.tR Optik для Pixel 10 Pro", 750.0)
    v_optik = juror.evaluate(optik, task)
    assert v_optik.p_junk >= 0.98
    assert any("EXCLUDE_KEYWORD" in f for f in v_optik.flags)

    # _detect_hard_conflicts: RAM conflict & Capacity conflict
    ram_task = ShoppingTask(
        task_id="T-MAC",
        raw_query="Apple Mac Studio M4 Max 128GB",
        min_ram_gb=128,
    )
    mac_64 = _mk_offer("5", "Apple Mac Studio M4 Max 64GB 1TB SSD", 110000.0, task_id="T-MAC")
    v_ram = juror.evaluate(mac_64, ram_task)
    assert v_ram.p_junk >= 0.98
    assert any("RAM_CONFLICT" in f for f in v_ram.flags)

    ps_task = ShoppingTask(task_id="T-PS", raw_query="Зарядна станція EcoFlow DELTA 2 1024Wh")
    ps_max = _mk_offer("6", "Зарядна станція EcoFlow DELTA 2 Max 2048Wh", 54000.0, task_id="T-PS")
    v_ps = juror.evaluate(ps_max, ps_task)
    assert v_ps.p_junk >= 0.98
    assert any("CAPACITY_CONFLICT" in f for f in v_ps.flags)


def test_price_anomaly_juror_channel_floors_max_budget_and_iqr() -> None:
    juror = PriceAnomalyJuror()
    task = _pixel_glass_task()

    # AliExpress floor is 220 UAH, Rozetka floor is 500 UAH
    ali_ok = _mk_offer("10", "Nillkin Pixel 10 Pro Glass", 280.0, channel="aliexpress")
    assert juror.evaluate(ali_ok, task).p_junk < 0.20

    roz_below = _mk_offer("11", "Cheap Glass Pixel 10 Pro", 300.0, channel="rozetka")
    v_roz = juror.evaluate(roz_below, task)
    assert v_roz.p_junk >= 0.85
    assert "BELOW_MIN_BUDGET" in v_roz.flags

    ali_extreme_cheap = _mk_offer("12", "Cheap Sticker Pixel 10 Pro", 50.0, channel="aliexpress")
    v_cheap = juror.evaluate(ali_extreme_cheap, task)
    assert v_cheap.p_junk >= 0.95
    assert "BELOW_MIN_BUDGET_EXTREME" in v_cheap.flags

    # Wrong-category expensive trap (>= 2x max_budget_uah)
    phone_trap = _mk_offer("13", "Google Pixel 10 Pro 256GB Smartphone", 42000.0, channel="rozetka")
    v_exp = juror.evaluate(phone_trap, task)
    assert v_exp.p_junk >= 0.95
    assert "ABOVE_MAX_BUDGET_EXTREME" in v_exp.flags

    # Peer IQR fences without budget bounds
    no_budget_task = ShoppingTask(task_id="T-PEER", raw_query="UNI-T UT210E")
    peers = [1500.0, 1600.0, 1650.0, 1700.0, 1750.0]
    cheap_outlier = _mk_offer("14", "UNI-T UT210E Probe Cable", 120.0, task_id="T-PEER")
    v_peer_low = juror.evaluate(cheap_outlier, no_budget_task, peer_prices_uah=peers)
    assert v_peer_low.p_junk >= 0.95
    assert "PEER_EXTREME_CHEAP_OUTLIER" in v_peer_low.flags

    exp_outlier = _mk_offer("15", "Fluke Benchtop Multimeter Kit", 9500.0, task_id="T-PEER")
    v_peer_high = juror.evaluate(exp_outlier, no_budget_task, peer_prices_uah=peers)
    assert v_peer_high.p_junk >= 0.95
    assert "PEER_EXTREME_EXPENSIVE_OUTLIER" in v_peer_high.flags


def test_vector_geometry_juror_and_lexical_attribute_juror() -> None:
    vec_juror = VectorGeometryJuror()
    lex_juror = LexicalAttributeJuror()
    task = _pixel_glass_task()

    clean_offer = _mk_offer("20", "Захисне скло Spigen Glas.tR EZ Fit Google Pixel 10 Pro AGL08442", 950.0)
    assert vec_juror.evaluate(clean_offer, task).p_junk < 0.25
    assert lex_juror.evaluate(clean_offer, task).p_junk < 0.20

    # Cross-lingual English tempered glass offer should not false-positive
    nillkin_en = _mk_offer("21", "Nillkin Tempered Glass Screen Protector for Google Pixel 10 Pro", 350.0, channel="aliexpress")
    assert vec_juror.evaluate(nillkin_en, task).p_junk < 0.30
    assert lex_juror.evaluate(nillkin_en, task).p_junk < 0.20

    # Orthogonal noise item
    noise_offer = _mk_offer("22", "Бокорізи Knipex 78 61 125 для електроніки", 1200.0)
    assert vec_juror.evaluate(noise_offer, task).p_junk >= 0.95
    assert lex_juror.evaluate(noise_offer, task).p_junk >= 0.85

    # Lexical traps: 110V, Sichtschutz, Privacy, camera protector, only pen
    for idx, trap_title, expected_flag in [
        ("23", "AWithZ UF20B Spot Welder 110V US Plug", "LEXICAL_VOLTAGE_TRAP"),
        ("24", "Spigen Panzerglas Sichtschutz Google Pixel 10 Pro", "LEXICAL_PRIVACY_TRAP"),
        ("25", "Spigen Privacy Tempered Glass Google Pixel 10 Pro", "LEXICAL_PRIVACY_TRAP"),
        ("26", "Spigen Camera Protector Lens Glass Google Pixel 10 Pro", "LEXICAL_CAMERA_LENS_TRAP"),
        ("27", "Spot Welder Soldering Pen Only Pen Accessory", "LEXICAL_PARTIAL_ONLY_TRAP"),
    ]:
        trap_task = task if "Pixel" in trap_title else ShoppingTask(task_id="T-TOOL", raw_query="AWithZ UF20B Spot Welder 220V")
        v_trap = lex_juror.evaluate(_mk_offer(idx, trap_title, 900.0), trap_task)
        assert v_trap.p_junk >= 0.95, f"Expected >=0.95 for {trap_title}, got {v_trap.p_junk}"
        assert expected_flag in v_trap.flags


@pytest.mark.asyncio
async def test_jev_adapter_ollama_strands_and_fail_open() -> None:
    task = _pixel_glass_task()
    offer = _mk_offer("30", "Spigen Glas.tR EZ Fit Google Pixel 10 Pro AGL08442", 920.0)

    # 1. Mock Ollama /api/chat
    captured_ollama: dict[str, Any] = {}

    def ollama_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/chat"
        body = json.loads(request.content.decode("utf-8"))
        captured_ollama.update(body)
        return httpx.Response(
            200,
            json={
                "model": "gemma4:e2b",
                "message": {
                    "role": "assistant",
                    "content": json.dumps(
                        {
                            "is_main_product": {"answer": "yes", "confidence": 0.96},
                            "matches_target_device": {"answer": "yes", "confidence": 0.95},
                            "no_forbidden_variant": {"answer": "yes", "confidence": 0.94},
                            "specs_compatible": {"answer": "yes", "confidence": 0.92},
                        }
                    ),
                },
            },
        )

    adapter_ollama = JevDecisionAdapter(
        decider_url="",
        transport=httpx.MockTransport(ollama_handler),
    )
    res_ok = await adapter_ollama.evaluate(offer, task)
    assert res_ok is not None
    assert captured_ollama["model"] == "gemma4:e2b"
    assert captured_ollama["format"] == "json"
    assert captured_ollama["keep_alive"] == "2m"
    assert captured_ollama["options"] == {"num_thread": 6, "temperature": 0.0}
    assert res_ok["source"] == "ollama_local"
    assert res_ok["p_match"] > 0.85
    assert res_ok["p_junk"] < 0.15

    # 2. Mock Strands Decider v2 /v1/decisions (negative decision)
    captured_strands: dict[str, Any] = {}

    def strands_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/decisions"
        body = json.loads(request.content.decode("utf-8"))
        captured_strands.update(body)
        return httpx.Response(
            200,
            json={
                "model": "strands-decider-v2",
                "decisions": {
                    "is_main_product": {"answer": "yes", "probability": 0.90},
                    "matches_target_device": {"answer": "no", "probability": 0.95},
                    "no_forbidden_variant": {"answer": "no", "probability": 0.92},
                    "specs_compatible": {"answer": "yes", "probability": 0.80},
                },
            },
        )

    adapter_strands = JevDecisionAdapter(
        decider_url="http://127.0.0.1:8090",
        transport=httpx.MockTransport(strands_handler),
    )
    juror_strands = JevDecisionJuror(adapter=adapter_strands)
    v_strands = await juror_strands.evaluate(offer, task)
    assert "state" in captured_strands
    assert [q["type"] for q in captured_strands["questions"]] == ["noul", "noul", "noul", "noul"]
    assert v_strands.p_junk >= 0.75
    assert "JEV_FAIL:matches_target_device" in v_strands.flags

    # 3. Fail-open offline mode (ConnectError, HTTP 500, disabled)
    def offline_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Connection refused", request=request)

    adapter_offline = JevDecisionAdapter(transport=httpx.MockTransport(offline_handler))
    assert await adapter_offline.evaluate(offer, task) is None

    v_abstain = await JevDecisionJuror(adapter=adapter_offline).evaluate(offer, task)
    assert v_abstain.p_junk == 0.5
    assert v_abstain.confidence == 0.0
    assert "JEV_OFFLINE_ABSTAIN" in v_abstain.flags

    adapter_disabled = JevDecisionAdapter(enabled=False, transport=httpx.MockTransport(ollama_handler))
    assert await adapter_disabled.evaluate(offer, task) is None


def test_all_five_voting_rules() -> None:
    def _v(name: str, p_junk: float, conf: float = 0.90) -> JurorVerdict:
        return JurorVerdict(juror_name=name, p_junk=p_junk, confidence=conf, reason_uk=name)

    # 1. HARD_DEVICE_VETO
    d1 = EnsembleJuryVerifier.apply_voting_rules([
        _v("DeviceConflictJuror", 0.985),
        _v("PriceAnomalyJuror", 0.05),
        _v("VectorGeometryJuror", 0.05),
        _v("JevDecisionJuror", 0.05),
        _v("LexicalAttributeJuror", 0.05),
    ])
    assert d1.verdict == "REJECT"
    assert d1.rule_triggered == "HARD_DEVICE_VETO"

    # 2. DOUBLE_HIGH_CONF_VETO (>= 2 jurors >= 0.95 without device >= 0.98)
    d2 = EnsembleJuryVerifier.apply_voting_rules([
        _v("DeviceConflictJuror", 0.10),
        _v("PriceAnomalyJuror", 0.96),
        _v("VectorGeometryJuror", 0.10),
        _v("JevDecisionJuror", 0.10),
        _v("LexicalAttributeJuror", 0.95),
    ])
    assert d2.verdict == "REJECT"
    assert d2.rule_triggered == "DOUBLE_HIGH_CONF_VETO"

    # 3. MAJORITY_JUNK_CONSENSUS (>= 3 jurors >= 0.70)
    d3 = EnsembleJuryVerifier.apply_voting_rules([
        _v("DeviceConflictJuror", 0.10),
        _v("PriceAnomalyJuror", 0.72),
        _v("VectorGeometryJuror", 0.75),
        _v("JevDecisionJuror", 0.71),
        _v("LexicalAttributeJuror", 0.10),
    ])
    assert d3.verdict == "REJECT"
    assert d3.rule_triggered == "MAJORITY_JUNK_CONSENSUS"

    # 4. GREY_ZONE_SOFT_PENALTY (>= 1 juror >= 0.65 without triggering reject)
    d4 = EnsembleJuryVerifier.apply_voting_rules([
        _v("DeviceConflictJuror", 0.05),
        _v("PriceAnomalyJuror", 0.68),
        _v("VectorGeometryJuror", 0.10),
        _v("JevDecisionJuror", 0.50, conf=0.0),
        _v("LexicalAttributeJuror", 0.05),
    ])
    assert d4.verdict == "GREY_ZONE"
    assert d4.rule_triggered == "GREY_ZONE_SOFT_PENALTY"
    assert 0.10 <= d4.soft_penalty <= 0.25
    assert "⚠️" in d4.badge_uk

    # 5. CLEAN_PASS
    d5 = EnsembleJuryVerifier.apply_voting_rules([
        _v("DeviceConflictJuror", 0.02),
        _v("PriceAnomalyJuror", 0.05),
        _v("VectorGeometryJuror", 0.08),
        _v("JevDecisionJuror", 0.05),
        _v("LexicalAttributeJuror", 0.04),
    ])
    assert d5.verdict == "PASS"
    assert d5.rule_triggered == "CLEAN_PASS"
    assert d5.soft_penalty == 0.0
    assert "✅" in d5.badge_uk


@pytest.mark.asyncio
async def test_ensemble_end_to_end_and_sqlite_cache(tmp_path: Path) -> None:
    db_path = tmp_path / "jury_cache.db"
    call_counter = {"count": 0}

    def ollama_handler(request: httpx.Request) -> httpx.Response:
        call_counter["count"] += 1
        body = json.loads(request.content.decode("utf-8"))
        title = json.loads(body["messages"][1]["content"])["offer"]["title"].lower()
        is_bad = "xl" in title or "sichtschutz" in title
        ans = "no" if is_bad else "yes"
        return httpx.Response(
            200,
            json={
                "model": "gemma4:e2b",
                "message": {
                    "role": "assistant",
                    "content": json.dumps(
                        {
                            "is_main_product": {"answer": "yes", "confidence": 0.92},
                            "matches_target_device": {"answer": ans, "confidence": 0.94},
                            "no_forbidden_variant": {"answer": ans, "confidence": 0.94},
                            "specs_compatible": {"answer": "yes", "confidence": 0.90},
                        }
                    ),
                },
            },
        )

    verifier = EnsembleJuryVerifier(
        db_path=db_path,
        devices_path="local_relay/my_devices.json",
        transport=httpx.MockTransport(ollama_handler),
    )
    task = _pixel_glass_task()

    clean = _mk_offer("100", "Захисне скло Spigen Glas.tR EZ Fit Google Pixel 10 Pro AGL08442", 890.0)
    grey = _mk_offer("101", "Захисне скло Whitestone Dome Google Pixel 10 Pro", 2650.0)  # slightly > max_budget 2400 -> GREY_ZONE
    xl_reject = _mk_offer("102", "Захисне скло Spigen EZ Fit Google Pixel 10 Pro XL", 890.0)

    decisions = await verifier.verify_offers([clean, grey, xl_reject], task)
    assert isinstance(decisions["100"], JuryDecision)
    assert decisions["100"].verdict == "PASS"
    assert "✅" in decisions["100"].badge_uk
    assert decisions["101"].verdict == "GREY_ZONE"
    assert 0.10 <= decisions["101"].soft_penalty <= 0.25
    assert "⚠️" in decisions["101"].badge_uk
    assert decisions["102"].verdict == "REJECT"
    assert decisions["102"].rule_triggered == "HARD_DEVICE_VETO"
    assert call_counter["count"] == 3

    # Cache hit on repeated verification -> no new HTTP call
    cached_dec = await verifier.verify_offer(clean, task)
    assert verifier.last_cache_hit is True
    assert cached_dec.verdict == "PASS"
    assert call_counter["count"] == 3

    # Cache miss when price changes (SHA-256 key includes task_id + offer_id + title + price_raw)
    clean_repriced = _mk_offer("100", "Захисне скло Spigen Glas.tR EZ Fit Google Pixel 10 Pro AGL08442", 910.0)
    await verifier.verify_offer(clean_repriced, task)
    assert verifier.last_cache_hit is False
    assert call_counter["count"] == 4

    # Verify SQLite table `offer_verifications` and 7-day TTL expiration
    key_clean = compute_verification_cache_key(task["task_id"], clean.offer_id, clean.title, clean.price_raw)
    conn = sqlite3.connect(db_path)
    row = conn.execute("SELECT verdict FROM offer_verifications WHERE cache_key = ?", (key_clean,)).fetchone()
    assert row is not None and row[0] == "PASS"
    # Backdate created_at beyond 7 days TTL -> next call must miss cache
    conn.execute(
        "UPDATE offer_verifications SET created_at = datetime('now', '-8 days') WHERE cache_key = ?",
        (key_clean,),
    )
    conn.commit()
    conn.close()

    await verifier.verify_offer(clean, task)
    assert verifier.last_cache_hit is False
    assert call_counter["count"] == 5

    # Battery guard returns safe tuple on Linux / plugged in
    ok, msg = check_battery_guard(min_battery_pct=25)
    assert isinstance(ok, bool) and ok is True
    assert isinstance(msg, str) and len(msg) > 0
