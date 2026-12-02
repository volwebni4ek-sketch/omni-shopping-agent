from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from omni_agent.remote.telegram_bot_daemon import TelegramRelayDaemon
from omni_agent.storage.relay_ingest import ingest_relay_bundle


@pytest.mark.asyncio
async def test_relay_ingest_runs_panel_b_fraud_jury_and_ralc_offline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Even when Ollama is offline, Panel B deterministic jurors compute RALC & reject extreme fraud."""
    monkeypatch.delenv("OMNI_LOCAL_VERIFIER_URL", raising=False)
    monkeypatch.delenv("OMNI_JEV_DECIDER_URL", raising=False)
    monkeypatch.delenv("OMNI_RISK_JEV_URL", raising=False)

    bundle = {
        "schema_version": "1.0",
        "tasks": [
            {
                "task_id": "TASK-S13-RISK",
                "raw_query": "Spigen Glas.tR Pixel 10 Pro",
                "category": "screen_protector",
                "canonical_mpns": ["AGL08442"],
                "max_budget_uah": 2000,
                "channels": ["rozetka", "aliexpress"],
                "offers": [
                    {
                        "offer_id": "clean_rozetka_1",
                        "channel": "rozetka",
                        "route_country": "UA",
                        "store_name": "Rozetka Official",
                        "trust_tier": 1,
                        "title": "Захисне скло Spigen Glas.tR EZ Fit AGL08442 для Google Pixel 10 Pro",
                        "url": "https://rozetka.com.ua/p100001/",
                        "price_raw": 1199,
                        "currency": "UAH",
                        "seller_rating": 4.9,
                        "orders_or_reviews": 180,
                    },
                    {
                        "offer_id": "clean_rozetka_2",
                        "channel": "rozetka",
                        "route_country": "UA",
                        "store_name": "Spigen Ukraine Official",
                        "trust_tier": 1,
                        "title": "Spigen Glas.tR AGL08442 Google Pixel 10 Pro 2-Pack",
                        "url": "https://rozetka.com.ua/p100002/",
                        "price_raw": 1250,
                        "currency": "UAH",
                        "seller_rating": 4.8,
                        "orders_or_reviews": 95,
                    },
                    {
                        "offer_id": "fraud_bait_1",
                        "channel": "aliexpress",
                        "route_country": "UA",
                        "store_name": "Shop1103948271",
                        "trust_tier": 3,
                        "title": "Universal Glass iPhone 15 16 Samsung S24 S25 Xiaomi Redmi Poco Pixel 9 10 Pro 110V 220V",
                        "url": "https://www.aliexpress.com/item/1005009999999.html",
                        "price_raw": 4.0,
                        "currency": "USD",
                        "seller_rating": 2.9,
                        "orders_or_reviews": 0,
                        "specs": {"shipping_estimated": True},
                    },
                ],
            }
        ],
    }

    db_path = tmp_path / "hub.db"
    results = await ingest_relay_bundle(
        bundle,
        db_path=db_path,
        reports_dir=tmp_path / "reports",
    )
    assert len(results) == 1
    ranked = results[0]["ranked_offers"]
    ranked_ids = [o["offer_id"] for o in ranked]

    # Fraud bait offer should be filtered out by Panel B FraudRiskJury
    assert "fraud_bait_1" not in ranked_ids
    assert "clean_rozetka_1" in ranked_ids

    # Deterministic RALC and risk profile metadata must be attached
    for off in ranked:
        sp = off.get("specs") or {}
        assert "risk_score" in sp
        assert "ralc_uah" in sp
        assert sp["risk_profile"] in ("LOW_RISK", "BALANCED_RALC", "AGGRESSIVE")
        assert float(sp["ralc_uah"]) >= float(off["landed_cost"]["realistic_landed_uah"])


@pytest.mark.asyncio
async def test_telegram_chart_sort_modes_vision_banner_and_diag_command(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent_messages: list[dict[str, Any]] = []

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/api/tags"):
            return httpx.Response(
                200,
                json={
                    "models": [
                        {"name": "gemma4:e2b"},
                        {"name": "gemma4:e4b"},
                    ]
                },
            )
        if "/sendMessage" in url:
            sent_messages.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"ok": True, "result": {"message_id": len(sent_messages)}})
        if "/answerCallbackQuery" in url:
            return httpx.Response(200, json={"ok": True, "result": True})
        return httpx.Response(200, json={"ok": True, "result": []})

    monkeypatch.setenv("OMNI_LOCAL_VERIFIER_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("OMNI_JEV_MODEL", "gemma4:e2b")
    monkeypatch.setenv("OMNI_VISION_MODEL", "gemma4:e4b")

    daemon = TelegramRelayDaemon(
        bot_token="TEST_TOKEN",
        allowed_chat_ids={777},
        tasks_path=tmp_path / "tasks.json",
        db_path=tmp_path / "hub.db",
        output_dir=tmp_path / "out",
        transport=httpx.MockTransport(_mock_handler),
    )

    # 1. /diag verifies Ollama tags + Gemma 4 e2b/e4b readiness
    diag_reply = await daemon.handle_command(777, "/diag")
    assert "Ollama" in diag_reply
    assert "Онлайн" in diag_reply
    assert "gemma4:e2b" in diag_reply
    assert "gemma4:e4b" in diag_reply
    assert "✅ готово" in diag_reply

    # 2. Sort modes (ralc vs safe vs price) + 100% Vision banner in combined chart
    bundle = {
        "task_id": "TASK-S13-UI",
        "task": {"task_id": "TASK-S13-UI", "raw_query": "Spigen Pixel 10 Pro"},
        "canonical_products": [],
        "ranked_offers": [
            {
                "offer_id": "cheap_risky",
                "channel": "aliexpress",
                "title": "Risky Glass Offer",
                "url": "https://www.aliexpress.com/item/1.html",
                "price_raw": 20,
                "currency": "USD",
                "landed_cost": {"realistic_landed_uah": 900.0},
                "condition": {"code": "brand_new"},
                "specs": {
                    "risk_score": 0.65,
                    "ralc_uah": 1163.25,
                    "risk_profile": "AGGRESSIVE",
                    "vision_prob": 0.85,
                    "vision_verified": True,
                    "vision_gate_status": "VERIFIED_100",
                },
            },
            {
                "offer_id": "safe_optimal",
                "channel": "rozetka",
                "title": "Official Safe Glass Offer",
                "url": "https://rozetka.com.ua/p1/",
                "price_raw": 1000,
                "currency": "UAH",
                "landed_cost": {"realistic_landed_uah": 1000.0},
                "condition": {"code": "brand_new"},
                "specs": {
                    "risk_score": 0.08,
                    "ralc_uah": 1036.0,
                    "risk_profile": "LOW_RISK",
                    "vision_prob": 0.96,
                    "vision_verified": True,
                    "vision_gate_status": "VERIFIED_100",
                },
            },
        ],
    }

    # In default RALC mode, safe_optimal (RALC 1036) ranks #1 ahead of cheap_risky (RALC 1163)
    await daemon.send_all_models_chart(777, bundle, channel="all", sort_mode="ralc")
    ralc_msg = sent_messages[-1]["text"]
    assert "Візуальний контроль Gemma 4:" in ralc_msg
    assert "2/2 (100%)" in ralc_msg
    assert ralc_msg.index("Official Safe Glass Offer") < ralc_msg.index("Risky Glass Offer")
    assert "🛡️ Низький ризик" in ralc_msg
    assert "RALC ~" in ralc_msg

    # In raw price mode, cheap_risky (900 UAH) ranks #1 ahead of safe_optimal (1000 UAH)
    await daemon.send_all_models_chart(777, bundle, channel="all", sort_mode="price")
    price_msg = sent_messages[-1]["text"]
    assert price_msg.index("Risky Glass Offer") < price_msg.index("Official Safe Glass Offer")


@pytest.mark.asyncio
async def test_purchase_approval_auto_archives_task_and_clears_active_menu(tmp_path: Path) -> None:
    from omni_agent.storage.sqlite_store import SQLiteStore

    tasks_file = tmp_path / "relay_tasks.json"
    tasks_file.write_text(
        json.dumps(
            {
                "manifest_version": "1.0",
                "tasks": [
                    {"task_id": "TASK-BOUGHT-1", "raw_query": "OBD2 Vgate vLinker BM+"},
                    {"task_id": "TASK-ACTIVE-2", "raw_query": "Spigen Pixel 10 Pro"},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    db_path = tmp_path / "hub.db"
    store = SQLiteStore(db_path)
    store._conn.execute(
        """
        INSERT INTO offers_current (
            offer_id, task_id, canonical_id, channel, route_country, store_name,
            trust_tier, title, url, price_raw, currency, realistic_landed_uah,
            base_landed_uah, effective_quality_score, quality_score, channel_score,
            topsis_score, is_pareto, deal_badge, discount_vs_median_pct,
            condition_code, warranty_months, delivery_days, verification_status, offer_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "off_vlinker_1",
            "TASK-BOUGHT-1",
            "prod_vlinker",
            "aliexpress",
            "UA",
            "Vgate Official",
            2,
            "Vgate vLinker BM+ BMW F30",
            "https://www.aliexpress.com/item/1005001.html",
            22.0,
            "USD",
            920.0,
            920.0,
            0.9,
            0.9,
            0.85,
            0.88,
            1,
            "GOOD",
            0.0,
            "brand_new",
            12,
            14,
            "VERIFIED",
            json.dumps(
                {
                    "offer_id": "off_vlinker_1",
                    "task_id": "TASK-BOUGHT-1",
                    "title": "Vgate vLinker BM+ BMW F30",
                    "channel": "aliexpress",
                    "price_raw": 22.0,
                    "currency": "USD",
                    "landed_cost": {"realistic_landed_uah": 920.0},
                }
            ),
        ),
    )
    store._conn.commit()
    store.close()

    sent: list[dict[str, Any]] = []

    def _mock(request: httpx.Request) -> httpx.Response:
        if "/sendMessage" in str(request.url):
            sent.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"ok": True, "result": True})

    daemon = TelegramRelayDaemon(
        bot_token="TEST_TOKEN",
        allowed_chat_ids={777},
        tasks_path=tasks_file,
        db_path=db_path,
        output_dir=tmp_path / "out",
        transport=httpx.MockTransport(_mock),
    )

    await daemon.handle_callback(777, "cb1", "dec:APPROVE:off_vlinker_1")

    # Active manifest no longer contains TASK-BOUGHT-1
    remaining = json.loads(tasks_file.read_text(encoding="utf-8"))["tasks"]
    assert [t["task_id"] for t in remaining] == ["TASK-ACTIVE-2"]

    # Archived manifest contains TASK-BOUGHT-1 with purchased_title
    arch_file = tmp_path / "archived_tasks.json"
    assert arch_file.exists()
    archived = json.loads(arch_file.read_text(encoding="utf-8"))["archived_tasks"]
    assert [t["task_id"] for t in archived] == ["TASK-BOUGHT-1"]
    assert archived[0]["archive_reason"] == "purchased"

    # /archive displays the purchased item
    arch_reply = await daemon.handle_command(777, "/archive")
    assert "Vgate vLinker BM+" in arch_reply


@pytest.mark.asyncio
async def test_aliexpress_multi_sku_glass_listings_survive_while_single_xl_and_privacy_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OMNI_LOCAL_VERIFIER_URL", raising=False)
    monkeypatch.delenv("OMNI_JEV_DECIDER_URL", raising=False)
    monkeypatch.delenv("OMNI_RISK_JEV_URL", raising=False)

    bundle = {
        "schema_version": "1.0",
        "tasks": [
            {
                "task_id": "TASK-GLASS-PIXEL10PRO",
                "target_device_id": "DEV-PHONE-PIXEL10PRO",
                "raw_query": "Захисне скло Google Pixel 10 Pro",
                "category": "screen_protector",
                "canonical_mpns": ["Nillkin", "SmartDevil", "Ibywind"],
                "min_budget_uah": 250.0,
                "min_budget_by_channel": {"aliexpress": 130.0},
                "max_budget_uah": 2200.0,
                "exclude_keywords": ["XL", "Pro XL", "Privacy", "camera lens", "case"],
                "channels": ["aliexpress"],
                "offers": [
                    {
                        "offer_id": "ali_nillkin_multi",
                        "channel": "aliexpress",
                        "route_country": "UA",
                        "store_name": "Nillkin Official Store",
                        "trust_tier": 2,
                        "title": "Nillkin Amazing H+Pro Tempered Glass For Google Pixel 10 Pro / 10 Pro XL / 9 Pro",
                        "url": "https://www.aliexpress.com/item/100500111111.html",
                        "price_raw": 6.50,
                        "currency": "USD",
                        "seller_rating": 4.9,
                        "orders_or_reviews": 320,
                    },
                    {
                        "offer_id": "ali_xl_only",
                        "channel": "aliexpress",
                        "route_country": "UA",
                        "store_name": "Nillkin Official Store",
                        "trust_tier": 2,
                        "title": "Nillkin Tempered Glass For Google Pixel 10 Pro XL Only",
                        "url": "https://www.aliexpress.com/item/100500222222.html",
                        "price_raw": 6.50,
                        "currency": "USD",
                        "seller_rating": 4.9,
                        "orders_or_reviews": 120,
                    },
                    {
                        "offer_id": "ali_privacy_trap",
                        "channel": "aliexpress",
                        "route_country": "UA",
                        "store_name": "SmartDevil Official",
                        "trust_tier": 2,
                        "title": "SmartDevil Privacy Anti-Spy Glass For Google Pixel 10 Pro / 10 Pro XL",
                        "url": "https://www.aliexpress.com/item/100500333333.html",
                        "price_raw": 7.00,
                        "currency": "USD",
                        "seller_rating": 4.9,
                        "orders_or_reviews": 500,
                    },
                ],
            }
        ],
    }

    res = await ingest_relay_bundle(bundle, db_path=tmp_path / "hub.db", reports_dir=tmp_path / "rep")
    ranked = res[0]["ranked_offers"]
    ids = [o["offer_id"] for o in ranked]

    assert "ali_nillkin_multi" in ids
    assert "ali_xl_only" not in ids
    assert "ali_privacy_trap" not in ids
    assert ranked[0]["specs"].get("multi_sku_select_model") is True
