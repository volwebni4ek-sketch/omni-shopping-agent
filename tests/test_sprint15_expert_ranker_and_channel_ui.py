from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from omni_agent.core.expert_ranker import evaluate_offer_expertise
from omni_agent.remote.telegram_bot_daemon import TelegramRelayDaemon


def test_expert_ranker_screen_protector_tiers_independent_of_price() -> None:
    spigen = evaluate_offer_expertise(
        "Spigen Glas.tR EZ Fit Tempered Glass 2-Pack for iPhone 16 Pro",
        category="screen_protector",
    )
    blueo = evaluate_offer_expertise(
        "Blueo AR Anti-Reflective Tempered Glass iPhone 16 Pro",
        category="screen_protector",
    )
    smartdevil = evaluate_offer_expertise(
        "SmartDevil Tempered Glass Screen Protector iPhone 16 Pro",
        category="screen_protector",
    )
    hoco = evaluate_offer_expertise(
        "Захисне скло Hoco G1 для iPhone 16 Pro",
        category="screen_protector",
    )
    noname = evaluate_offer_expertise(
        "100D Super Glass Full Glue iPhone 16 Pro",
        category="screen_protector",
    )

    assert spigen["expert_tier"] == "S"
    assert blueo["expert_tier"] in {"S", "A"}
    assert smartdevil["expert_tier"] == "B"
    assert hoco["expert_tier"] == "C"
    assert noname["expert_tier"] == "D"
    assert spigen["expert_score"] > smartdevil["expert_score"] > hoco["expert_score"] > noname["expert_score"]
    assert "EZ Fit" in spigen["expert_summary_uk"] or "рамка" in spigen["expert_summary_uk"]


def test_expert_ranker_gaming_mouse_tiers() -> None:
    z2m = evaluate_offer_expertise("Zaopin Z2 Mini Wireless Gaming Mouse PAW3395 Tri-Mode Bluetooth")
    m2m = evaluate_offer_expertise("Keychron M2 Mini Wireless Gaming Mouse PAW3395 Bluetooth")
    x3 = evaluate_offer_expertise("Attack Shark X3 Wireless Gaming Mouse PAW3395")
    bloody = evaluate_offer_expertise("A4Tech Bloody W90 Gaming Mouse")

    assert z2m["expert_tier"] == "S"
    assert m2m["expert_tier"] in {"S", "A"}
    assert x3["expert_tier"] in {"A", "B"}
    assert bloody["expert_tier"] == "C"
    assert z2m["expert_score"] > x3["expert_score"] > bloody["expert_score"]


def test_telegram_sort_mode_expert_ranks_quality_independent_of_price() -> None:
    offers = [
        {
            "offer_id": "cheap_noname",
            "title": "100D Tempered Glass Screen Protector iPhone 16 Pro",
            "channel": "prom",
            "landed_cost": {"realistic_landed_uah": 120.0},
            "specs": {},
        },
        {
            "offer_id": "mid_smartdevil",
            "title": "SmartDevil Tempered Glass iPhone 16 Pro",
            "channel": "aliexpress",
            "landed_cost": {"realistic_landed_uah": 290.0},
            "specs": {},
        },
        {
            "offer_id": "top_spigen",
            "title": "Spigen Glas.tR EZ Fit iPhone 16 Pro (2 Pack)",
            "channel": "rozetka",
            "landed_cost": {"realistic_landed_uah": 899.0},
            "specs": {},
        },
    ]

    by_expert = TelegramRelayDaemon._sort_offers_by_mode(offers, sort_mode="expert")
    assert [o["offer_id"] for o in by_expert] == ["top_spigen", "mid_smartdevil", "cheap_noname"]

    by_price = TelegramRelayDaemon._sort_offers_by_mode(offers, sort_mode="price")
    assert [o["offer_id"] for o in by_price] == ["cheap_noname", "mid_smartdevil", "top_spigen"]

    # Offer line HTML includes expert badge & Ukrainian explanation
    line = TelegramRelayDaemon._format_offer_line_html(1, offers[2], median_uah=500.0)
    assert "S-клас" in line
    assert "💡" in line


@pytest.mark.asyncio
async def test_tasks_menu_has_fast_and_deep_buttons_and_task_card_has_channel_harvest(tmp_path: Path) -> None:
    tasks_file = tmp_path / "relay_tasks.json"
    tasks_file.write_text(
        json.dumps(
            {
                "manifest_version": "1.0",
                "tasks": [
                    {
                        "task_id": "TASK-GLASS-IP16",
                        "raw_query": "Захисне скло iPhone 16 Pro",
                        "category": "screen_protector",
                        "channels": ["rozetka", "prom", "aliexpress", "amazon_de"],
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    sent_messages: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/sendMessage"):
            sent_messages.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 42}})

    daemon = TelegramRelayDaemon(
        bot_token="123:ABC",
        allowed_chat_ids={12345},
        tasks_path=tasks_file,
        harvester_script=tmp_path / "noop.py",
        output_dir=tmp_path / "out",
        db_path=tmp_path / "hub.db",
        use_chrome=False,
        run_ingest=False,
        transport=httpx.MockTransport(handler),
    )

    await daemon.send_tasks_menu(12345)
    assert len(sent_messages) == 1
    kb = sent_messages[0]["reply_markup"]["inline_keyboard"]
    all_cbs = [btn["callback_data"] for row in kb for btn in row]
    assert "show:TASK-GLASS-IP16" in all_cbs
    assert "harvest_fast:TASK-GLASS-IP16" in all_cbs
    assert "harvest:TASK-GLASS-IP16" in all_cbs
    assert "harvest_fast_all" in all_cbs
    assert "harvest_all" in all_cbs

    # Task card buttons include expert ranking + per-channel manual harvest
    bundle = {
        "task_id": "TASK-GLASS-IP16",
        "task": {
            "task_id": "TASK-GLASS-IP16",
            "raw_query": "Захисне скло iPhone 16 Pro",
            "channels": ["rozetka", "prom", "aliexpress", "amazon_de"],
        },
        "ranked_offers": [
            {
                "offer_id": "off-1",
                "title": "Spigen Glas.tR EZ Fit iPhone 16 Pro",
                "channel": "rozetka",
                "landed_cost": {"realistic_landed_uah": 850.0},
                "specs": {},
            }
        ],
    }
    card_kb = daemon._build_task_card_buttons(bundle)["inline_keyboard"]
    assert len(card_kb) <= 5
    card_cbs = [btn["callback_data"] for row in card_kb for btn in row]
    assert "chart_all:TASK-GLASS-IP16:all:expert" in card_cbs
    assert "task_more:TASK-GLASS-IP16" in card_cbs
    assert "tasks" not in card_cbs

    more_kb = daemon._build_task_more_buttons(bundle)["inline_keyboard"]
    more_cbs = [btn["callback_data"] for row in more_kb for btn in row]
    assert "harvest_ch:aliexpress:TASK-GLASS-IP16" in more_cbs
    assert "harvest_ch:rozetka:TASK-GLASS-IP16" in more_cbs
    assert "harvest_ch:prom:TASK-GLASS-IP16" in more_cbs
    assert "harvest_ch:amazon_de:TASK-GLASS-IP16" in more_cbs


def test_aliexpress_dom_parser_supports_uah_and_ignores_model_numbers() -> None:
    import importlib.util

    harvester_path = Path(__file__).resolve().parent.parent / "local_relay" / "omni_residential_harvester.py"
    spec = importlib.util.spec_from_file_location("omni_harvester_uah_test", harvester_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    html = """
    <html><body>
      <a href="//www.aliexpress.com/item/1005009999001.html">
        Zaopin Z2 Mini 8K 4K Tri Mode Wireless Gaming Mouse Bluetooth 2 150,40 грн. 500+ продано
      </a>
      <a href="//www.aliexpress.com/item/1005009999002.html">
        Mchose L7 Pro PAW3395 Wireless Mouse UAH 1,980.00 Free shipping
      </a>
      <a href="//www.aliexpress.com/item/1005009999003.html">
        Gaming Mouse 1000DPI Wired No Price Shown Here
      </a>
    </body></html>
    """
    offers, _ = mod.parse_aliexpress_html(
        html,
        {"task_id": "TASK-MOUSE-GAMING", "raw_query": "Zaopin Z2 Mini"},
        "https://www.aliexpress.com/w/wholesale-zaopin-z2-mini.html",
    )
    assert len(offers) == 2
    o1 = next(o for o in offers if "1005009999001" in o["url"])
    assert o1["currency"] == "UAH"
    assert abs(o1["price_raw"] - 2150.40) < 0.01
    o2 = next(o for o in offers if "1005009999002" in o["url"])
    assert o2["currency"] == "UAH"
    assert abs(o2["price_raw"] - 1980.0) < 0.01


def test_multi_model_task_overview_shows_tiers_and_spacing() -> None:
    bundle = {
        "task_id": "TASK-MOUSE-GAMING",
        "task": {"task_id": "TASK-MOUSE-GAMING", "raw_query": "Ігрова мишка Bluetooth"},
        "ranked_offers": [
            {
                "offer_id": "o1",
                "canonical_id": "c_z2m",
                "title": "Zaopin Z2 Mini 4K PAW3395 Bluetooth",
                "channel": "prom",
                "landed_cost": {"realistic_landed_uah": 2919.0},
                "specs": {},
            },
            {
                "offer_id": "o2",
                "canonical_id": "c_x3",
                "title": "Attack Shark X3 Wireless PAW3395 Bluetooth",
                "channel": "prom",
                "landed_cost": {"realistic_landed_uah": 1769.0},
                "specs": {},
            },
        ],
        "canonical_products": [
            {"canonical_id": "c_z2m", "display_name": "Zaopin Z2 Mini"},
            {"canonical_id": "c_x3", "display_name": "Attack Shark X3"},
        ],
    }
    html = TelegramRelayDaemon.format_task_results_html(bundle)
    assert "<b><u>1. " in html
    assert "S-клас" in html
    assert "💡" in html
    assert "\n\n" in html


@pytest.mark.asyncio
async def test_targeted_tier_expansion_s_a_b(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from omni_agent.core.expert_ranker import build_tier_expansion_task, get_tier_expansion_models

    s_mice = get_tier_expansion_models("S", raw_query="Ігрова мишка Bluetooth")
    a_mice = get_tier_expansion_models("A", raw_query="Ігрова мишка Bluetooth")
    assert "Zaopin Z2 Mini" in s_mice
    assert "Keychron M2 Mini" in a_mice
    assert "Attack Shark X3" not in s_mice

    base_mouse = {
        "task_id": "TASK-MOUSE-GAMING",
        "raw_query": "Ігрова мишка під невелику праву долоню Bluetooth",
        "category": "general",
        "channels": ["rozetka", "hotline", "aliexpress"],
    }
    s_task = build_tier_expansion_task(base_mouse, "S")
    assert s_task["tier_expansion_target"] == "S"
    assert any("Zaopin Z2 Mini" in q for q in s_task["channel_queries"]["aliexpress"])
    assert not any("Attack Shark" in q for q in s_task["channel_queries"]["aliexpress"])

    # Telegram expand_tiers: opens S/A/B/ALL picker, and expand_tier:S: writes narrowed manifest & enqueues
    tasks_file = tmp_path / "relay_tasks.json"
    tasks_file.write_text(json.dumps({"manifest_version": "1.0", "tasks": [base_mouse]}), encoding="utf-8")
    sent_messages: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/sendMessage"):
            sent_messages.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 7}})

    daemon = TelegramRelayDaemon(
        bot_token="123:ABC",
        allowed_chat_ids={12345},
        tasks_path=tasks_file,
        harvester_script=tmp_path / "noop.py",
        output_dir=tmp_path / "out",
        db_path=tmp_path / "hub.db",
        use_chrome=False,
        run_ingest=False,
        transport=httpx.MockTransport(handler),
    )

    await daemon.handle_callback(12345, "cb1", "expand_tiers:TASK-MOUSE-GAMING")
    assert len(sent_messages) == 1
    picker_cbs = [b["callback_data"] for r in sent_messages[0]["reply_markup"]["inline_keyboard"] for b in r]
    assert "expand_tier:S:TASK-MOUSE-GAMING" in picker_cbs
    assert "expand_tier:A:TASK-MOUSE-GAMING" in picker_cbs
    assert "expand_tier:B:TASK-MOUSE-GAMING" in picker_cbs
    assert "expand_tier:ALL:TASK-MOUSE-GAMING" in picker_cbs

    captured: list[dict] = []

    async def fake_run(chat_id: int, **kwargs) -> list[dict]:
        captured.append(kwargs)
        return []

    monkeypatch.setattr(daemon, "_run_harvest_background", fake_run)
    await daemon.handle_callback(12345, "cb2", "expand_tier:S:TASK-MOUSE-GAMING")
    assert daemon._harvest_task is not None
    await daemon._harvest_task
    assert len(captured) == 1
    assert captured[0]["fast_scout"] is True
    assert captured[0]["wide_scout"] is False
    mp = captured[0]["custom_manifest_path"]
    assert mp is not None and mp.exists()
    written = json.loads(mp.read_text(encoding="utf-8"))["tasks"][0]
    assert written["tier_expansion_target"] == "S"


def test_quality_weighted_ralc_ranks_ab_tier_above_similar_price_d_tier() -> None:
    offers = [
        {
            "offer_id": "d_tier_junk",
            "title": "Unknown Optical Wireless Mouse 2.4GHz 1600DPI",
            "channel": "aliexpress",
            "landed_cost": {"realistic_landed_uah": 1180.0},
            "specs": {},
        },
        {
            "offer_id": "a_tier_x3max",
            "title": "ATTACK SHARK X3 MAX PAW3950 Tri-Mode Bluetooth Gaming Mouse",
            "channel": "aliexpress",
            "landed_cost": {"realistic_landed_uah": 1601.0},
            "specs": {},
        },
        {
            "offer_id": "b_tier_x3",
            "title": "ATTACK SHARK X3 PAW3395 Tri-Mode Wireless Gaming Mouse",
            "channel": "aliexpress",
            "landed_cost": {"realistic_landed_uah": 1274.0},
            "specs": {},
        },
    ]

    by_ralc = TelegramRelayDaemon._sort_offers_by_mode(offers, sort_mode="ralc")
    assert by_ralc[0]["offer_id"] in {"b_tier_x3", "a_tier_x3max"}
    assert by_ralc[-1]["offer_id"] == "d_tier_junk"

    by_price = TelegramRelayDaemon._sort_offers_by_mode(offers, sort_mode="price")
    assert by_price[0]["offer_id"] == "d_tier_junk"


def test_gaming_mouse_category_guard_and_brand_grouping() -> None:
    from omni_agent.core.pipeline_telemetry import matches_positive_category_guard

    assert matches_positive_category_guard("SONOFF Dongle-M Zigbee USB", "gaming_mouse") is False
    assert matches_positive_category_guard("XIAOMI BN57 Battery 5000mAh", "gaming_mouse") is False
    assert matches_positive_category_guard("Zaopin Z2 Mini Wireless Gaming Mouse", "gaming_mouse") is True
    assert matches_positive_category_guard("Ігрова мишка Attack Shark X3", "gaming_mouse") is True

    bundle = {
        "task_id": "TASK-MOUSE-GAMING",
        "task": {
            "task_id": "TASK-MOUSE-GAMING",
            "raw_query": "Ігрова мишка Bluetooth PAW3395",
            "category": "gaming_mouse",
        },
        "canonical_products": [{"canonical_id": "c_3395", "display_name": "PAW3395"}],
        "ranked_offers": [
            {
                "offer_id": "o1",
                "canonical_id": "c_3395",
                "title": "Zaopin Z2 Mini PAW3395 Wireless Gaming Mouse",
                "channel": "aliexpress",
                "landed_cost": {"realistic_landed_uah": 2862.0},
                "specs": {},
            },
            {
                "offer_id": "o2",
                "canonical_id": "c_3395",
                "title": "Attack Shark X3 PAW3395 Wireless Gaming Mouse",
                "channel": "aliexpress",
                "landed_cost": {"realistic_landed_uah": 1274.0},
                "specs": {},
            },
        ],
    }
    groups = TelegramRelayDaemon._group_offers_by_model(bundle)
    names = {g["display_name"] for g in groups}
    assert "PAW3395" not in names
    assert any("Zaopin" in n for n in names)
    assert any("Attack Shark" in n for n in names)


def test_multifactor_omniscore_rewards_real_deals_and_only_flags_extreme_bait() -> None:
    from omni_agent.core.pareto_topsis import compute_diversified_market_stats, score_offer_multifactor

    offers = [
        {"offer_id": "ua1", "title": "Attack Shark X3 PAW3395 Mouse", "channel": "rozetka", "store_name": "Rozetka", "trust_tier": 1, "landed_cost": {"realistic_landed_uah": 1999.0}, "specs": {}},
        {"offer_id": "ua2", "title": "Attack Shark X3 PAW3395 Mouse", "channel": "prom", "store_name": "ShopA", "trust_tier": 2, "landed_cost": {"realistic_landed_uah": 1950.0}, "specs": {}},
        {"offer_id": "ua3", "title": "Attack Shark X3 PAW3395 Mouse", "channel": "prom", "store_name": "ShopB", "trust_tier": 2, "landed_cost": {"realistic_landed_uah": 1899.0}, "specs": {}},
        {"offer_id": "ua4", "title": "Attack Shark X3 PAW3395 Mouse", "channel": "hotline", "store_name": "Hotline", "trust_tier": 1, "landed_cost": {"realistic_landed_uah": 2050.0}, "specs": {}},
        {"offer_id": "ali_deal", "title": "Attack Shark X3 PAW3395 Mouse", "channel": "aliexpress", "store_name": "ChoiceStore", "trust_tier": 2, "orders_or_reviews": 500, "landed_cost": {"realistic_landed_uah": 1200.0}, "specs": {"sku_resolved": True}},
        {"offer_id": "ali_bait", "title": "Attack Shark X3 PAW3395 Mouse", "channel": "aliexpress", "store_name": "Shop999", "trust_tier": 3, "orders_or_reviews": 0, "landed_cost": {"realistic_landed_uah": 290.0}, "specs": {}},
    ]
    stats = compute_diversified_market_stats(offers)
    assert stats["unique_channels"] >= 3
    assert stats["median_confidence"] >= 0.8

    s_deal = score_offer_multifactor(offers[4], stats)
    s_bait = score_offer_multifactor(offers[5], stats)
    assert s_deal["is_extreme_bait"] is False
    assert s_bait["is_extreme_bait"] is True
    assert s_deal["omni_score"] > s_bait["omni_score"] + 20.0
    assert "медіани" in s_deal["badge_uk"]


def test_archived_tasks_never_reappear_in_load_tasks_manifest(tmp_path: Path) -> None:
    tasks_file = tmp_path / "relay_tasks.json"
    archive_file = tmp_path / "archived_tasks.json"
    tasks_file.write_text(
        json.dumps(
            {
                "manifest_version": "1.0",
                "tasks": [
                    {"task_id": "TASK-GLASS-IPHONE16PRO", "raw_query": "Скло iPhone 16 Pro"},
                    {"task_id": "TASK-MOUSE-GAMING", "raw_query": "Ігрова мишка"},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    archive_file.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "archived_tasks": [{"task_id": "TASK-GLASS-IPHONE16PRO", "archive_reason": "purchased"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    daemon = TelegramRelayDaemon(
        bot_token="123:ABC",
        allowed_chat_ids={12345},
        tasks_path=tasks_file,
        harvester_script=tmp_path / "noop.py",
        output_dir=tmp_path / "out",
        db_path=tmp_path / "hub.db",
        use_chrome=False,
        run_ingest=False,
    )
    loaded = daemon._load_tasks_manifest()
    ids = [t["task_id"] for t in loaded["tasks"]]
    assert ids == ["TASK-MOUSE-GAMING"]

    # Unarchive restores the task back into active relay_tasks.json
    assert daemon._unarchive_task("TASK-GLASS-IPHONE16PRO") is True
    loaded_after = daemon._load_tasks_manifest()
    assert "TASK-GLASS-IPHONE16PRO" in [t["task_id"] for t in loaded_after["tasks"]]


def test_laser_level_expert_tiers_and_expansion() -> None:
    from omni_agent.core.expert_ranker import get_tier_expansion_models, get_tier_legend_uk
    from omni_agent.core.pipeline_telemetry import matches_positive_category_guard

    s_lvl = evaluate_offer_expertise("Huepar S04CG 4D 16 Lines Green Laser Level OSRAM Type-C", category="laser_level")
    a_lvl = evaluate_offer_expertise("Clubiona IE16 4D 16 Lines Green Laser Level Li-ion", category="laser_level")
    b_lvl = evaluate_offer_expertise("Hilda 4D 16 Lines Green Laser Level", category="laser_level")
    c_lvl = evaluate_offer_expertise("Bosch Quigo 2 Lines Red Beam Cross Line Laser", category="laser_level")

    assert s_lvl["expert_tier"] == "S"
    assert a_lvl["expert_tier"] in {"S", "A"}
    assert b_lvl["expert_tier"] == "B"
    assert c_lvl["expert_tier"] in {"C", "D"}
    assert s_lvl["expert_score"] > a_lvl["expert_score"] > b_lvl["expert_score"] > c_lvl["expert_score"]

    assert "Huepar S04CG" in get_tier_expansion_models("S", category="laser_level")
    assert "Clubiona IE16" in get_tier_expansion_models("A", category="laser_level")
    assert "Huepar" in get_tier_legend_uk(category="laser_level")

    assert matches_positive_category_guard("Штатив алюмінієвий 1.5м", "laser_level") is False
    assert matches_positive_category_guard("Лазерний рівень Huepar 903CG 3D зелений", "laser_level") is True






