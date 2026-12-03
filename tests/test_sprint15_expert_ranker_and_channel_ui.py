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
    card_cbs = [btn["callback_data"] for row in card_kb for btn in row]
    assert "chart_all:TASK-GLASS-IP16:all:expert" in card_cbs
    assert "harvest_ch:aliexpress:TASK-GLASS-IP16" in card_cbs
    assert "harvest_ch:rozetka:TASK-GLASS-IP16" in card_cbs
    assert "harvest_ch:prom:TASK-GLASS-IP16" in card_cbs
    assert "harvest_ch:amazon_de:TASK-GLASS-IP16" in card_cbs
