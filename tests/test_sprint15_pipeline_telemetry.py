from __future__ import annotations

import json
from pathlib import Path

import pytest

from omni_agent.core.pipeline_telemetry import (
    ChannelFunnelStats,
    FunnelTracker,
    PipelineRunTrace,
    append_pipeline_trace,
    load_latest_trace_for_task,
    matches_positive_category_guard,
    sanitize_harvester_log_tail,
)


def test_funnel_tracker_stages_drops_and_timings() -> None:
    tracker = FunnelTracker(task_id="task-pixel-glass", raw_query="Spigen glass Pixel 10 Pro")

    tracker.record_stage("AliExpress", "raw", 40)
    tracker.record_stage("aliexpress", "after_category", 28)
    tracker.record_stage("ALIEXPRESS", "after_device", 22)
    tracker.record_stage("aliexpress", "after_excludes", 18)
    tracker.record_stage("aliexpress", "after_price_bounds", 15)
    tracker.record_stage("aliexpress", "after_panel_a_jury", 10)
    tracker.record_stage("aliexpress", "after_panel_b_risk", 8)
    tracker.record_stage("aliexpress", "after_vision_gate", 6)
    tracker.record_stage("aliexpress", "final_ranked", 5)

    long_title = "NILLKIN Super Frosted Shield Case For Pixel 10 Pro " + ("X" * 80)
    tracker.record_drop("AliExpress", "exclude:case", long_title)
    tracker.record_drop("aliexpress", "exclude:case", long_title)  # duplicate sample should not repeat
    tracker.record_drop("aliexpress", "exclude:case", "Second Case Drop Title")
    tracker.record_drop("aliexpress", "exclude:case", "Third Case Drop Title")
    tracker.record_drop("aliexpress", "exclude:case", "Fourth Case Drop Title Should Not Be Sampled")
    tracker.record_drop("olx", "min_floor", "Cheap Screen Film 20 UAH")

    tracker.set_timing("panel_a_s", 1.25)
    tracker.set_timing("panel_b_s", 0.42)
    tracker.set_timing("vision_s", 2.8)
    tracker.set_timing("total_ingest_s", 5.1)

    trace = tracker.build_trace(
        vision_gate_status="VERIFIED",
        power_mode="AC_FULL",
        notes=["vision gate passed", "top 5 ranked"],
    )

    assert isinstance(trace, PipelineRunTrace)
    assert trace.run_id
    assert trace.timestamp_utc
    assert trace.task_id == "task-pixel-glass"
    assert trace.raw_query == "Spigen glass Pixel 10 Pro"
    assert trace.vision_gate_status == "VERIFIED"
    assert trace.power_mode == "AC_FULL"
    assert trace.notes == ["vision gate passed", "top 5 ranked"]
    assert trace.timings_sec == {
        "panel_a_s": 1.25,
        "panel_b_s": 0.42,
        "vision_s": 2.8,
        "total_ingest_s": 5.1,
    }

    ali = trace.channels["aliexpress"]
    assert isinstance(ali, ChannelFunnelStats)
    assert ali.raw == 40
    assert ali.after_category == 28
    assert ali.after_device == 22
    assert ali.after_excludes == 18
    assert ali.after_price_bounds == 15
    assert ali.after_panel_a_jury == 10
    assert ali.after_panel_b_risk == 8
    assert ali.after_vision_gate == 6
    assert ali.final_ranked == 5
    assert ali.drop_reasons == {"exclude:case": 5}

    samples = ali.drop_samples["exclude:case"]
    assert len(samples) == 3
    assert len(samples[0]) == 90
    assert samples[0] == long_title[:90]
    assert samples[1] == "Second Case Drop Title"
    assert samples[2] == "Third Case Drop Title"

    olx = trace.channels["olx"]
    assert olx.drop_reasons == {"min_floor": 1}
    assert olx.drop_samples == {"min_floor": ["Cheap Screen Film 20 UAH"]}


def test_append_and_load_latest_trace_with_trimming(tmp_path: Path) -> None:
    log_path = tmp_path / "logs" / "pipeline_runs.jsonl"

    assert load_latest_trace_for_task("task-1", log_path=log_path) is None

    for idx in range(5):
        t = FunnelTracker(task_id=f"task-{idx % 2}", raw_query=f"query-{idx}")
        t.record_stage("amazon_de", "raw", 10 + idx)
        t.set_timing("total_ingest_s", float(idx))
        trace = t.build_trace(notes=[f"run-{idx}"])
        written_path = append_pipeline_trace(trace, log_path=log_path, max_entries=3)
        assert written_path == log_path

    raw_lines = [line for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(raw_lines) == 3

    parsed = [json.loads(line) for line in raw_lines]
    assert [entry["raw_query"] for entry in parsed] == ["query-2", "query-3", "query-4"]

    latest_task_0 = load_latest_trace_for_task("task-0", log_path=log_path)
    assert latest_task_0 is not None
    assert latest_task_0["raw_query"] == "query-4"
    assert latest_task_0["channels"]["amazon_de"]["raw"] == 14

    latest_task_1 = load_latest_trace_for_task("task-1", log_path=log_path)
    assert latest_task_1 is not None
    assert latest_task_1["raw_query"] == "query-3"

    assert load_latest_trace_for_task("non-existent", log_path=log_path) is None


def test_sanitize_harvester_log_tail_redacts_secrets_and_keeps_relay_lines() -> None:
    raw_stdout = "\n".join(
        [
            "old line 1 should be dropped by max_lines",
            "",
            "[relay] connecting to bridge endpoint https://relay.local/feed?token=super_secret_tok_999&page=1",
            "   ",
            "DEBUG request header Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.abc.xyz",
            "Using api_key=my_live_api_key_12345 and secret='top-secret-value'",
            "Google key check AIzaSyDummyKeyValue1234567890abcdef",
            "[relay] page=1 channel=aliexpress raw_items=42 elapsed=2.14s",
            "[relay] saved relay_result_task42.json items=42",
        ]
    )

    tail = sanitize_harvester_log_tail(raw_stdout, max_lines=6)
    assert len(tail) == 6
    joined = "\n".join(tail)

    assert "old line 1" not in joined
    assert "super_secret_tok_999" not in joined
    assert "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9" not in joined
    assert "my_live_api_key_12345" not in joined
    assert "top-secret-value" not in joined
    assert "AIzaSyDummyKeyValue1234567890abcdef" not in joined

    assert "token=[REDACTED]&page=1" in tail[0]
    assert "Authorization: [REDACTED]" in tail[1]
    assert "api_key=[REDACTED]" in tail[2]
    assert "secret=[REDACTED]" in tail[2]
    assert "[REDACTED]" in tail[3]
    assert tail[4] == "[relay] page=1 channel=aliexpress raw_items=42 elapsed=2.14s"
    assert tail[5] == "[relay] saved relay_result_task42.json items=42"

    assert sanitize_harvester_log_tail("", max_lines=10) == []
    assert sanitize_harvester_log_tail("[relay] ok", max_lines=0) == []


@pytest.mark.parametrize(
    "title",
    [
        "Захисне скло Spigen Glas.tR EZ Fit для Google Pixel 10 Pro",
        "Защитное стекло Nillkin для iPhone 16 Pro Max",
        "Spigen Tempered Glass Screen Protector for Google Pixel 10 Pro XL",
        "ESR 3 Pack Panzerglas für iPhone 16 Pro mit Montagerahmen",
        "amFilm Schutzglas Displayschutzfolie für Pixel 10",
        "Szkło hartowane Spigen AluminaCore do Google Pixel 10 Pro",
        "TORRAS Armorite Screen Protector for iPhone 16 Pro",
        "ESR Easy Slide Tempered Film Kit",
        "Whitestone Dome UV Installation Kit",
        "OneTouch Auto-Align Privacy Protector",
    ],
)
def test_matches_positive_category_guard_accepts_real_screen_protectors(title: str) -> None:
    assert matches_positive_category_guard(title, "screen_protector") is True


def test_matches_positive_category_guard_rejects_ambiguous_case_and_allows_other_categories() -> None:
    nillkin_case = (
        "For Google Pixel 10 Pro/10 Pro XL, NILLKIN Super Frosted Shield, "
        "Military-Grade Protection, Magnetic Charging"
    )
    assert matches_positive_category_guard(nillkin_case, "screen_protector") is False
    assert matches_positive_category_guard("", "screen_protector") is False

    # Other categories bypass the screen_protector positive keyword guard
    assert matches_positive_category_guard(nillkin_case, "phone_case") is True
    assert matches_positive_category_guard("Anker 737 Power Bank 24000mAh", "power_station") is True


def test_is_accessory_or_part_allows_cross_language_screen_protectors() -> None:
    from omni_agent.core.normalizer import is_accessory_or_part

    uk_query = "Захисне скло iPhone 16 Pro (6.3, не Max)"
    assert is_accessory_or_part("SmartDevil Tempered Glass Screen Protector for iPhone 16 Pro", uk_query) is False
    assert is_accessory_or_part("WSKEN Protective Film Tempered Glass iPhone 16 Pro", uk_query) is False
    assert is_accessory_or_part("Spigen Szkło Folia Ochronna iPhone 16 Pro", uk_query) is False
    # Still blocks screen protectors when shopping for the phone itself
    assert is_accessory_or_part("SmartDevil Tempered Glass Screen Protector for iPhone 16 Pro", "Apple iPhone 16 Pro 256GB") is True
    # Still blocks cables/cases even when shopping for glass
    assert is_accessory_or_part("USB-C Cable 100W for iPhone 16 Pro", uk_query) is True


def test_soft_variant_stop_words_pass_multi_sku_and_bundles_across_all_channels() -> None:
    from omni_agent.core.condition_grader import ConditionGrader
    from omni_agent.core.jury_verifier import DeviceConflictJuror
    from omni_agent.core.models import (
        ChannelTrustTier,
        LandedCostResult,
        NormalizedOffer,
        ShoppingTask,
    )

    def _offer(channel: str, title: str, url: str = "https://rozetka.com.ua/ua/p123/") -> NormalizedOffer:
        return NormalizedOffer(
            offer_id="o1",
            task_id="T1",
            channel=channel,
            route_country="UA",
            trust_tier=ChannelTrustTier.TIER_1_OFFICIAL,
            title=title,
            url=url,
            price_raw=500.0,
            currency="UAH",
            condition=ConditionGrader.grade(title),
            landed_cost=LandedCostResult(
                route_country="UA",
                item_price_raw=500.0,
                currency="UAH",
                base_landed_uah=500.0,
                realistic_landed_uah=500.0,
            ),
        )

    juror = DeviceConflictJuror()
    glass_task = ShoppingTask(
        task_id="TASK-GLASS-IPHONE16PRO",
        raw_query="Захисне скло iPhone 16 Pro",
        category="screen_protector",
    )
    meta = {
        "target_device_id": "DEV-PHONE-IPHONE16PRO",
        "exclude_keywords": ["Pro Max", "Max", "Privacy", "чохол"],
    }

    # 1. Rozetka/OLX multi-SKU listing containing BOTH iPhone 16 Pro AND Pro Max -> soft advisory vote, NOT 0.99 veto!
    v_multi = juror.evaluate(
        _offer("rozetka", "Захисне скло Spigen Glas.tR EZ Fit для iPhone 16 Pro / 16 Pro Max"),
        glass_task,
        task_meta=meta,
    )
    assert v_multi.p_junk <= 0.30
    assert "MULTI_SKU_SOFT_WARNING" in v_multi.flags

    # 2. Max-only listing (no standalone iPhone 16 Pro) -> still hard-rejected!
    v_max_only = juror.evaluate(
        _offer("rozetka", "Захисне скло Spigen Glas.tR EZ Fit для iPhone 16 Pro Max"),
        glass_task,
        task_meta=meta,
    )
    assert v_max_only.p_junk >= 0.95

    # 3. Hard product exclude (Privacy / чохол) -> still hard-rejected even if iPhone 16 Pro is present!
    v_privacy = juror.evaluate(
        _offer("aliexpress", "Spigen Privacy Glass for iPhone 16 Pro / 16 Pro Max"),
        glass_task,
        task_meta=meta,
    )
    assert v_privacy.p_junk >= 0.95

    # 4. Mouse bundle with 4K receiver -> soft advisory vote; standalone receiver -> still hard-rejected!
    mouse_task = ShoppingTask(
        task_id="TASK-MOUSE-GAMING",
        raw_query="Ігрова мишка VXE R1 Pro",
        canonical_mpns=["VXE R1 Pro"],
        category="general",
    )
    mouse_meta = {"exclude_keywords": ["ресивер", "чохол"]}
    v_bundle = juror.evaluate(
        _offer("prom", "Ігрова миша VGN VXE R1 Pro PAW3395 бездротова чорна + 4К ресивер"),
        mouse_task,
        task_meta=mouse_meta,
    )
    assert v_bundle.p_junk <= 0.30
    v_dongle = juror.evaluate(
        _offer("prom", "Ресивер (донгл) VGN 4К для мишок VXE R1 Pro"),
        mouse_task,
        task_meta=mouse_meta,
    )
    assert v_dongle.p_junk >= 0.95


