from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from omni_agent.core.condition_grader import ConditionGrader
from omni_agent.core.landed_cost import LandedCostEngine
from omni_agent.core.models import ChannelTrustTier, NormalizedOffer, ShoppingTask
from omni_agent.core.vision_judge import (
    CRITICAL_VISION_TRAPS,
    MultimodalVisionJudge,
    RefillGateResult,
    VisionRefillGate,
    VisionVerdict,
    is_verdict_offline_fallback,
    should_reject_vision_verdict,
)


def _make_offer(
    oid: str,
    title: str = 'Смартфон Google Pixel 9 Pro 256GB Obsidian',
    price_uah: float = 36999.0,
    url: str | None = None,
    image_url: str = "",
) -> NormalizedOffer:
    engine = LandedCostEngine()
    return NormalizedOffer(
        offer_id=oid,
        task_id="T-S13",
        channel="prom",
        route_country="UA",
        trust_tier=ChannelTrustTier.TIER_2_ESCROW,
        title=title,
        url=url or f"https://shop.example.com/item/{oid}.html",
        image_url=image_url,
        price_raw=price_uah,
        currency="UAH",
        condition=ConditionGrader.grade(title),
        landed_cost=engine.calculate(price_uah, "UAH", "UA"),
    )


def _ollama_json_response(
    *,
    visual_match_prob: float = 0.90,
    spec_match_prob: float = 0.90,
    final_prob: float = 0.90,
    hidden_traps: list[str] | None = None,
    verdict_uk: str = "Відповідає запиту.",
    needs_human_check: bool = False,
) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "message": {
                "role": "assistant",
                "content": json.dumps(
                    {
                        "visual_match_prob": visual_match_prob,
                        "spec_match_prob": spec_match_prob,
                        "final_prob": final_prob,
                        "hidden_traps": hidden_traps or [],
                        "verdict_uk": verdict_uk,
                        "needs_human_check": needs_human_check,
                    }
                ),
            }
        },
    )


@pytest.mark.asyncio
async def test_refill_gate_skips_traps_low_prob_used_and_refills_to_100_percent(
    tmp_path: Path,
) -> None:
    ollama_calls = 0

    def ollama_handler(request: httpx.Request) -> httpx.Response:
        nonlocal ollama_calls
        ollama_calls += 1
        body = json.loads(request.content.decode("utf-8"))
        prompt = body["messages"][0]["content"]
        # Extract offer_id from prompt JSON
        if '"offer_id": "off_2"' in prompt:
            return _ollama_json_response(
                final_prob=0.88,
                hidden_traps=["camera_lens_only"],
                verdict_uk="Це захисне скло на камеру.",
                needs_human_check=True,
            )
        if '"offer_id": "off_4"' in prompt:
            return _ollama_json_response(
                visual_match_prob=0.35,
                spec_match_prob=0.35,
                final_prob=0.35,
                hidden_traps=[],
                verdict_uk="Низька імовірність відповідності.",
                needs_human_check=True,
            )
        if '"offer_id": "off_5"' in prompt:
            return _ollama_json_response(
                final_prob=0.85,
                hidden_traps=["used_or_refurbished"],
                verdict_uk="Товар був у використанні.",
                needs_human_check=True,
            )
        return _ollama_json_response(final_prob=0.92, hidden_traps=[])

    judge = MultimodalVisionJudge(
        db_path=tmp_path / "refill.db",
        image_cache_dir=tmp_path / "imgs",
        ollama_transport=httpx.MockTransport(ollama_handler),
    )
    gate = VisionRefillGate(
        judge=judge,
        min_final_prob=0.60,
        respect_battery_guard=False,
    )

    offers = [_make_offer(f"off_{i}") for i in range(1, 11)]
    task = ShoppingTask(task_id="T-S13-1", raw_query="Google Pixel 9 Pro 256GB")

    res = await gate.fill_verified_slots(task, offers, slots_needed=5, allow_used=False)
    assert isinstance(res, RefillGateResult)
    assert res.slots_requested == 5
    assert res.slots_verified == 5
    assert res.vision_status == "VERIFIED_100"
    assert res.accepted_offer_ids == ["off_1", "off_3", "off_6", "off_7", "off_8"]
    assert res.attempts_made == 8
    assert ollama_calls == 8
    assert len(res.rejected) == 3
    assert [r.offer_id for r in res.rejected] == ["off_2", "off_4", "off_5"]
    assert res.rejected[0].reason == "critical_trap:camera_lens_only"
    assert res.rejected[1].reason == "low_final_prob:0.35"
    assert res.rejected[2].reason == "used_or_refurbished_disallowed"
    assert res.unverified_fallback_ids == []
    assert res.offline_errors == 0
    assert set(res.verdicts_by_offer_id.keys()) == {f"off_{i}" for i in range(1, 9)}
    judge.close()


@pytest.mark.asyncio
async def test_refill_gate_offline_fail_open_stops_after_max_consecutive_offline(
    tmp_path: Path,
) -> None:
    ollama_calls = 0

    def ollama_handler(request: httpx.Request) -> httpx.Response:
        nonlocal ollama_calls
        ollama_calls += 1
        raise httpx.ConnectError("Connection refused", request=request)

    judge = MultimodalVisionJudge(
        db_path=tmp_path / "offline.db",
        image_cache_dir=tmp_path / "imgs",
        ollama_transport=httpx.MockTransport(ollama_handler),
    )
    gate = VisionRefillGate(
        judge=judge,
        max_consecutive_offline=2,
        respect_battery_guard=False,
    )

    offers = [_make_offer(f"off_{i}") for i in range(1, 9)]
    task = {"task_id": "T-S13-OFFLINE", "raw_query": "Google Pixel 9 Pro"}

    res = await gate.fill_verified_slots(task, offers, slots_needed=5)
    assert ollama_calls == 2
    assert res.attempts_made == 2
    assert res.offline_errors == 2
    assert res.slots_verified == 0
    assert res.accepted_offer_ids == []
    assert res.vision_status == "UNVERIFIED_OFFLINE"
    assert res.unverified_fallback_ids == ["off_1", "off_2", "off_3", "off_4", "off_5"]

    # Verify offline helper behavior directly
    offline_verdict = judge._fail_open_verdict("off_1", None, "ConnectError")
    assert is_verdict_offline_fallback(offline_verdict) is True
    assert should_reject_vision_verdict(offline_verdict) == (False, "")
    judge.close()


@pytest.mark.asyncio
async def test_refill_gate_battery_guard_pauses_without_calling_ollama(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ollama_calls = 0

    def ollama_handler(request: httpx.Request) -> httpx.Response:
        nonlocal ollama_calls
        ollama_calls += 1
        return _ollama_json_response()

    monkeypatch.setattr(
        "omni_agent.core.jury_verifier.check_battery_guard",
        lambda min_pct=25: (False, "Low battery 12% (< 25%)"),
    )

    judge = MultimodalVisionJudge(
        db_path=tmp_path / "battery.db",
        image_cache_dir=tmp_path / "imgs",
        ollama_transport=httpx.MockTransport(ollama_handler),
    )
    gate = VisionRefillGate(
        judge=judge,
        min_battery_pct=25,
        respect_battery_guard=True,
    )

    offers = [_make_offer(f"off_{i}") for i in range(1, 8)]
    res = await gate.fill_verified_slots(
        {"task_id": "T-BAT", "raw_query": "Espresso Machine"},
        offers,
        slots_needed=4,
    )
    assert ollama_calls == 0
    assert res.attempts_made == 0
    assert res.slots_verified == 0
    assert res.accepted_offer_ids == []
    assert res.vision_status == "PAUSED_BATTERY"
    assert res.unverified_fallback_ids == ["off_1", "off_2", "off_3", "off_4"]
    judge.close()


@pytest.mark.asyncio
async def test_refill_gate_fetch_product_html_detects_traps_and_respects_antibot(
    tmp_path: Path,
) -> None:
    html_pages = {
        "https://shop.example.com/item/110v.html": (
            200,
            "<html><body><h1>Espresso Maker 110V Only North America</h1></body></html>",
        ),
        "https://shop.example.com/item/privacy.html": (
            200,
            "<html><body><h1>27 inch Monitor Privacy Glass Anti-Spy Filter</h1></body></html>",
        ),
        "https://shop.example.com/item/antibot.html": (
            200,
            '<html><body><div class="cf-turnstile" data-sitekey="abc">Verify</div></body></html>',
        ),
        "https://shop.example.com/item/good1.html": (
            200,
            "<html><body><h1>DeLonghi Magnifica 220V EU Plug</h1><p>220-240V AC</p></body></html>",
        ),
        "https://shop.example.com/item/good2.html": (
            200,
            "<html><body><h1>DeLonghi Dedica 220V</h1><p>220V European plug</p></body></html>",
        ),
    }

    def page_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        status, body = html_pages.get(url, (404, "Not found"))
        return httpx.Response(status, text=body, headers={"Content-Type": "text/html"})

    def ollama_handler(request: httpx.Request) -> httpx.Response:
        # Even if LLM fails to notice the trap in JSON, clean_product_html flags merge in!
        return _ollama_json_response(
            visual_match_prob=0.9,
            spec_match_prob=0.9,
            final_prob=0.9,
            hidden_traps=[],
        )

    judge = MultimodalVisionJudge(
        db_path=tmp_path / "html_fetch.db",
        image_cache_dir=tmp_path / "imgs",
        ollama_transport=httpx.MockTransport(ollama_handler),
    )
    gate = VisionRefillGate(
        judge=judge,
        fetch_product_html=True,
        page_transport=httpx.MockTransport(page_handler),
        respect_battery_guard=False,
    )

    # Antibot page must return None cleanly without attempting any bypass
    antibot_cleaned = await gate._maybe_fetch_cleaned_page("https://shop.example.com/item/antibot.html")
    assert antibot_cleaned is None

    offers = [
        _make_offer("off_110v", url="https://shop.example.com/item/110v.html"),
        _make_offer("off_priv", url="https://shop.example.com/item/privacy.html"),
        _make_offer("off_antibot", url="https://shop.example.com/item/antibot.html"),
        _make_offer("off_good1", url="https://shop.example.com/item/good1.html"),
        _make_offer("off_good2", url="https://shop.example.com/item/good2.html"),
    ]
    res = await gate.fill_verified_slots(
        {"task_id": "T-HTML", "raw_query": "DeLonghi Espresso 220V"},
        offers,
        slots_needed=3,
    )
    assert res.vision_status == "VERIFIED_100"
    assert res.slots_verified == 3
    assert res.accepted_offer_ids == ["off_antibot", "off_good1", "off_good2"]
    assert [r.offer_id for r in res.rejected] == ["off_110v", "off_priv"]
    assert res.rejected[0].reason == "critical_trap:voltage_110v_only"
    assert res.rejected[1].reason == "critical_trap:privacy_filter"
    assert "voltage_110v_only" in res.verdicts_by_offer_id["off_110v"].hidden_traps
    assert "privacy_filter" in res.verdicts_by_offer_id["off_priv"].hidden_traps
    judge.close()


@pytest.mark.asyncio
async def test_refill_gate_allow_used_permits_refurbished_above_threshold(
    tmp_path: Path,
) -> None:
    def ollama_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        prompt = body["messages"][0]["content"]
        if '"offer_id": "off_used_ok"' in prompt:
            return _ollama_json_response(
                final_prob=0.80,
                hidden_traps=["used_or_refurbished"],
                verdict_uk="Вживаний, але в робочому стані.",
            )
        if '"offer_id": "off_used_low"' in prompt:
            return _ollama_json_response(
                final_prob=0.45,
                hidden_traps=["used_or_refurbished"],
                verdict_uk="Вживаний, низька відповідність.",
            )
        if '"offer_id": "off_used_trap"' in prompt:
            return _ollama_json_response(
                final_prob=0.85,
                hidden_traps=["used_or_refurbished", "accessory_or_part_only"],
                verdict_uk="Тільки запчастина.",
            )
        return _ollama_json_response(final_prob=0.90)

    judge = MultimodalVisionJudge(
        db_path=tmp_path / "used.db",
        image_cache_dir=tmp_path / "imgs",
        ollama_transport=httpx.MockTransport(ollama_handler),
    )
    gate = VisionRefillGate(
        judge=judge,
        min_final_prob=0.60,
        respect_battery_guard=False,
    )

    offers = [
        _make_offer("off_used_ok", title="Pixel 8 Pro Used"),
        _make_offer("off_used_low", title="Pixel 8 Pro Used Low"),
        _make_offer("off_used_trap", title="Pixel 8 Pro Shell Only Used"),
        _make_offer("off_new", title="Pixel 8 Pro New"),
    ]

    res = await gate.fill_verified_slots(
        {"task_id": "T-USED", "raw_query": "Pixel 8 Pro"},
        offers,
        slots_needed=2,
        allow_used=True,
    )
    assert res.vision_status == "VERIFIED_100"
    assert res.slots_verified == 2
    assert res.accepted_offer_ids == ["off_used_ok", "off_new"]
    assert [r.offer_id for r in res.rejected] == ["off_used_low", "off_used_trap"]
    assert res.rejected[0].reason == "low_final_prob:0.45"
    assert res.rejected[1].reason == "critical_trap:accessory_or_part_only"

    # Sanity check CRITICAL_VISION_TRAPS contents
    assert CRITICAL_VISION_TRAPS == frozenset(
        {
            "camera_lens_only",
            "privacy_filter",
            "voltage_110v_only",
            "accessory_or_part_only",
            "battery_powered_not_mains",
        }
    )
    judge.close()
