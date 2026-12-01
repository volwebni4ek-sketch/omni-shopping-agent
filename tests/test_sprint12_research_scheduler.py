from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from omni_agent.core.research_scheduler import (
    ResearchJobQueue,
    ResearchJobStatus,
    ResearchTier,
    ResearchTierConfig,
    compute_research_tier,
    expand_wide_spectrum_queries,
)


def test_compute_research_tier_budget_mapping_and_override() -> None:
    cfg_none = compute_research_tier(None)
    assert isinstance(cfg_none, ResearchTierConfig)
    assert cfg_none.tier == ResearchTier.S_QUICK

    cfg_s = compute_research_tier(800.0)
    assert cfg_s.tier == ResearchTier.S_QUICK
    assert cfg_s.max_waves == 1
    assert cfg_s.polite_delay_sec == 2.5
    assert cfg_s.vision_top_n == 3
    assert cfg_s.browser_top_n == 0
    assert cfg_s.allow_background_marathon is False

    assert compute_research_tier(1499.99).tier == ResearchTier.S_QUICK

    cfg_m_edge = compute_research_tier(1500.0)
    assert cfg_m_edge.tier == ResearchTier.M_STANDARD

    cfg_m = compute_research_tier(4500.0)
    assert cfg_m.tier == ResearchTier.M_STANDARD
    assert cfg_m.max_waves == 3
    assert cfg_m.wave_interval_hours == 48.0
    assert cfg_m.polite_delay_sec == 4.0
    assert cfg_m.vision_top_n == 8
    assert cfg_m.browser_top_n == 5
    assert cfg_m.price_drop_alert_pct == 12.0
    assert cfg_m.allow_background_marathon is True

    assert compute_research_tier(8000.0).tier == ResearchTier.M_STANDARD

    cfg_l = compute_research_tier(18000.0)
    assert cfg_l.tier == ResearchTier.L_MARATHON
    assert cfg_l.max_waves == 10
    assert cfg_l.wave_interval_hours == 24.0
    assert cfg_l.polite_delay_sec == 6.0
    assert cfg_l.vision_top_n == 10
    assert cfg_l.browser_top_n == 10
    assert cfg_l.price_drop_alert_pct == 10.0
    assert cfg_l.allow_background_marathon is True

    # Manual overrides beat budget bracket
    override_up = compute_research_tier(800.0, override_tier="L_MARATHON")
    assert override_up.tier == ResearchTier.L_MARATHON
    assert override_up.max_waves == 10

    override_down = compute_research_tier(50000.0, override_tier="s_quick")
    assert override_down.tier == ResearchTier.S_QUICK
    assert override_down.allow_background_marathon is False

    with pytest.raises(ValueError):
        compute_research_tier(2000.0, override_tier="XL_ULTRA")


def test_expand_wide_spectrum_queries_waves_dedup_and_device_aliases(tmp_path: Path) -> None:
    devices_file = tmp_path / "my_devices.json"
    devices_file.write_text(
        json.dumps(
            {
                "devices": [
                    {
                        "device_id": "DEV-PHONE-PIXEL10PRO",
                        "category": "smartphone",
                        "brand": "Google",
                        "model": "Pixel 10 Pro",
                        "compatible_aliases": [
                            "Pixel 10 Pro",
                            "Pixel 10",
                            "Pixel 9 Pro",
                            "Піксель 10",
                        ],
                        "must_exclude": ["XL", "Fold"],
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    task_glass = {
        "task_id": "TASK-GLASS-PIXEL10PRO",
        "target_device_id": "DEV-PHONE-PIXEL10PRO",
        "raw_query": "Захисне скло Google Pixel 10 Pro Spigen EZ Fit AGL08442",
        "brand": "Spigen",
        "canonical_mpns": ["AGL08442", "agl08442", "Glas.tR EZ Fit"],
        "queries_i18n": {
            "uk": "захисне скло Spigen AGL08442 Pixel 10 Pro",
            "en": "Spigen Glas.tR EZ Fit Pixel 10 Pro",
            "de": "Spigen Glas.tR EZ Fit Pixel 10 Pro Panzerglas",
        },
        "search_queries": [
            "Spigen AGL08442",
            "spigen agl08442",
            "Spigen Glas.tR EZ Fit Pixel 10 Pro",
        ],
        "channel_queries": {
            "rozetka": ["захисне скло Spigen AGL08442", "Захисне скло Spigen AGL08442"],
            "amazon_de": ["Spigen Glas.tR EZ Fit Pixel 10 Pro"],
            "aliexpress": ["Nillkin Pixel 10 Pro tempered glass"],
        },
        "channels": ["rozetka", "amazon_de", "aliexpress"],
    }

    # Wave 0: primary exact channel_queries / search_queries / canonical_mpns, deduplicated
    w0 = expand_wide_spectrum_queries(task_glass, wave_index=0, devices_path=devices_file)
    assert set(w0.keys()) == {"rozetka", "amazon_de", "aliexpress"}
    for ch, queries in w0.items():
        assert len(queries) > 0
        lowered = [q.lower() for q in queries]
        assert len(lowered) == len(set(lowered)), f"Duplicate queries found in Wave 0 {ch}: {queries}"
    assert "AGL08442" in w0["rozetka"]
    assert "Nillkin Pixel 10 Pro tempered glass" in w0["aliexpress"]

    # Wave 1: localized synonyms (uk/en/de), brand+category, and compatible device aliases
    w1 = expand_wide_spectrum_queries(task_glass, wave_index=1, devices_path=devices_file)
    assert any("Panzerglas" in q or "Schutzglas" in q for q in w1["amazon_de"])
    assert any("захисне скло" in q.lower() or "скло" in q.lower() for q in w1["rozetka"])
    # Compatible aliases from my_devices.json should be injected
    all_w1 = " | ".join(q for qs in w1.values() for q in qs)
    assert "Pixel 9 Pro" in all_w1
    assert "Pixel 10" in all_w1
    for ch, queries in w1.items():
        lowered = [q.lower() for q in queries]
        assert len(lowered) == len(set(lowered)), f"Duplicate queries found in Wave 1 {ch}: {queries}"

    # Wave 2: cross-border EU/CN & open-box/warehouse/promo expansions
    w2 = expand_wide_spectrum_queries(task_glass, wave_index=2, devices_path=devices_file)
    for required_ch in ("amazon_de", "idealo_de", "ceneo_pl", "aliexpress", "olx"):
        assert required_ch in w2 and len(w2[required_ch]) > 0
        lowered = [q.lower() for q in w2[required_ch]]
        assert len(lowered) == len(set(lowered))
    assert any("Warehouse" in q or "B-Ware" in q or "Angebot" in q for q in w2["amazon_de"])
    assert any("open box" in q.lower() or "б/в" in q.lower() for q in w2["olx"])
    assert any("choice" in q.lower() or "promo" in q.lower() for q in w2["aliexpress"])

    # Wave 3+: substitute / competitor angle combining category + key spec tokens
    task_monitor = {
        "task_id": "TASK-MON-43",
        "raw_query": 'Монітор 42.5" LG 43SQ700S-W 4K UHD IPS USB-C 65W',
        "category": "monitor",
        "canonical_mpns": ["43SQ700S-W"],
        "queries_i18n": {
            "uk": "Монітор 43 4K IPS USB-C",
            "en": "43 inch 4K IPS USB-C monitor",
            "de": "43 Zoll 4K IPS USB-C Monitor",
        },
        "specs": {"panel": "IPS", "resolution": "4K", "port": "USB-C"},
        "channels": ["rozetka", "amazon_de", "aliexpress"],
    }
    w3 = expand_wide_spectrum_queries(task_monitor, wave_index=3, devices_path=devices_file)
    assert len(w3["rozetka"]) > 0
    assert len(w3["amazon_de"]) > 0
    joined_w3_en = " ".join(w3["aliexpress"]).lower()
    assert "ips" in joined_w3_en and "4k" in joined_w3_en
    assert "alternative" in joined_w3_en or "competitor" in joined_w3_en
    joined_w3_uk = " ".join(w3["rozetka"]).lower()
    assert "монітор" in joined_w3_uk and "аналог" in joined_w3_uk


def test_research_job_queue_lifecycle_battery_alerts_and_hitl(tmp_path: Path) -> None:
    db_path = tmp_path / "scheduler_test.db"
    queue = ResearchJobQueue(db_path)

    # Verify WAL journal mode is active
    with sqlite3.connect(db_path) as raw_conn:
        mode = raw_conn.execute("PRAGMA journal_mode").fetchone()[0]
        assert str(mode).lower() == "wal"

    t0 = datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc)

    # Enqueue S_QUICK (800 UAH) and L_MARATHON (18000 UAH) and M_STANDARD (4500 UAH)
    j_quick = queue.enqueue_or_update({"task_id": "T-QUICK", "max_budget_uah": 800.0}, now_utc=t0)
    j_std = queue.enqueue_or_update({"task_id": "T-STD", "max_budget_uah": 4500.0}, now_utc=t0)
    j_mar = queue.enqueue_or_update({"task_id": "T-MAR", "max_budget_uah": 18000.0}, now_utc=t0)

    assert j_quick["tier"] == ResearchTier.S_QUICK.value
    assert j_quick["max_waves"] == 1
    assert j_std["tier"] == ResearchTier.M_STANDARD.value
    assert j_std["max_waves"] == 3
    assert j_mar["tier"] == ResearchTier.L_MARATHON.value
    assert j_mar["max_waves"] == 10

    # When battery_ok=False: heavy jobs (M_STANDARD, L_MARATHON) are paused & skipped; S_QUICK runs
    due_low_batt = queue.get_due_jobs(now_utc=t0, battery_ok=False)
    due_ids_low = [j["task_id"] for j in due_low_batt]
    assert due_ids_low == ["T-QUICK"]

    assert queue.get_job("T-MAR")["status"] == ResearchJobStatus.PAUSED_BATTERY.value
    assert queue.get_job("T-STD")["status"] == ResearchJobStatus.PAUSED_BATTERY.value

    # When battery_ok=True again: paused heavy jobs resume as due
    due_ok = queue.get_due_jobs(now_utc=t0 + timedelta(minutes=5), battery_ok=True)
    assert {j["task_id"] for j in due_ok} == {"T-QUICK", "T-STD", "T-MAR"}

    # Complete wave 1 for S_QUICK -> transitions straight to COMPLETED
    res_quick = queue.mark_wave_done(
        "T-QUICK", best_landed_uah=750.0, median_uah=800.0, now_utc=t0 + timedelta(minutes=10)
    )
    assert res_quick["status"] == ResearchJobStatus.COMPLETED.value
    assert res_quick["waves_completed"] == 1
    assert res_quick["is_price_drop_alert"] is False

    # Complete wave 1 for L_MARATHON -> transitions to MONITORING (+24h next_run_at)
    t1 = t0 + timedelta(minutes=15)
    res_mar_w1 = queue.mark_wave_done(
        "T-MAR", best_landed_uah=17500.0, median_uah=18500.0, now_utc=t1
    )
    assert res_mar_w1["status"] == ResearchJobStatus.MONITORING.value
    assert res_mar_w1["waves_completed"] == 1
    assert res_mar_w1["is_price_drop_alert"] is False  # ~5.4% below median < 10% threshold

    # Not due yet 12h later
    due_12h = queue.get_due_jobs(now_utc=t1 + timedelta(hours=12), battery_ok=True)
    assert "T-MAR" not in [j["task_id"] for j in due_12h]

    # Due 24h later
    t2 = t1 + timedelta(hours=24)
    due_24h = queue.get_due_jobs(now_utc=t2, battery_ok=True)
    assert "T-MAR" in [j["task_id"] for j in due_24h]

    # Wave 2 finds a >=10% price drop (17500 -> 15000 = 14.29% drop) -> triggers alert!
    res_mar_w2 = queue.mark_wave_done(
        "T-MAR", best_landed_uah=15000.0, median_uah=17800.0, now_utc=t2
    )
    assert res_mar_w2["status"] == ResearchJobStatus.MONITORING.value
    assert res_mar_w2["waves_completed"] == 2
    assert res_mar_w2["best_seen_landed_uah"] == 15000.0
    assert res_mar_w2["is_price_drop_alert"] is True
    assert res_mar_w2["drop_pct"] >= 10.0

    # Mark M_STANDARD job as WAITING_HUMAN due to CAPTCHA
    hitl = queue.mark_waiting_human("T-STD", "CAPTCHA challenge on amazon.de", now_utc=t2)
    assert hitl["status"] == ResearchJobStatus.WAITING_HUMAN.value
    assert "CAPTCHA" in (hitl["last_error"] or "")

    # WAITING_HUMAN and COMPLETED jobs must not appear in due jobs
    due_after_hitl = queue.get_due_jobs(now_utc=t2 + timedelta(days=3), battery_ok=True)
    assert [j["task_id"] for j in due_after_hitl] == ["T-MAR"]

    # list_jobs returns all 3 and supports status filter
    all_jobs = queue.list_jobs()
    assert len(all_jobs) == 3
    waiting_jobs = queue.list_jobs(status=ResearchJobStatus.WAITING_HUMAN.value)
    assert [j["task_id"] for j in waiting_jobs] == ["T-STD"]

    queue.close()
