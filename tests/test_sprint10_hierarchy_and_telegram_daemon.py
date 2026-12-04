from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from omni_agent.core.canonicalizer import (
    build_canonical_product_id,
    group_offers_into_canonical_products,
)
from omni_agent.core.condition_grader import ConditionGrader
from omni_agent.core.landed_cost import LandedCostEngine
from omni_agent.core.models import (
    ChannelTrustTier,
    NormalizedOffer,
    ShoppingTask,
)
from omni_agent.orchestrator import OmniOrchestrator
from omni_agent.remote.telegram_bot_daemon import TelegramRelayDaemon
from omni_agent.reporting.catalog_dashboard import build_catalog_payload_from_bundles


def test_canonical_id_determinism_and_fallback() -> None:
    cid1, brand1, mpn1, _ = build_canonical_product_id(
        'Монітор 42.5" LG 43SQ700S-W 4K IPS',
        category="monitors_large_format",
    )
    cid2, brand2, mpn2, _ = build_canonical_product_id(
        "LG Electronics 43SQ700S-W Smart Monitor UHD",
        category="monitors_large_format",
    )
    assert cid1 == cid2 == "prod_lg_43sq700sw"
    assert brand1 == "lg"
    assert mpn1.upper() == "43SQ700S-W"

    # Non-MPN fallback (e.g., teamwear)
    cid_apparel, _, mpn_apparel, _ = build_canonical_product_id(
        "Custom Football Jersey Sorona Breathable",
        category="custom_teamwear",
    )
    assert cid_apparel.startswith("prod_custom_teamwear_")
    assert mpn_apparel == ""


def test_group_offers_into_canonical_products_and_image_priority() -> None:
    task = ShoppingTask(
        task_id="T-UNI",
        raw_query="UNI-T UT210E",
        canonical_mpns=["UT210E"],
    )
    engine = LandedCostEngine()
    offers = [
        NormalizedOffer(
            offer_id="ali_1",
            task_id="T-UNI",
            channel="aliexpress",
            route_country="UA",
            title="UNI-T UT210E Mini Clamp Meter",
            url="https://www.aliexpress.com/item/111.html",
            image_url="https://ae01.alicdn.com/kf/ali_ut210e.jpg",
            price_raw=42.0,
            currency="USD",
            condition=ConditionGrader.grade("New"),
            landed_cost=engine.calculate(42.0, "USD", "CN", direct_to_ua_export=True, is_aliexpress_cn=True),
        ),
        NormalizedOffer(
            offer_id="roz_1",
            task_id="T-UNI",
            channel="rozetka",
            route_country="UA",
            trust_tier=ChannelTrustTier.TIER_1_OFFICIAL,
            title="Струмові кліщі UNI-T UT210E True RMS",
            url="https://rozetka.com.ua/ua/p222/",
            image_url="https://content.rozetka.com.ua/goods/images/big/ut210e.jpg",
            price_raw=2150.0,
            currency="UAH",
            condition=ConditionGrader.grade("New"),
            landed_cost=engine.calculate(2150.0, "UAH", "UA"),
        ),
        NormalizedOffer(
            offer_id="prom_other",
            task_id="T-UNI",
            channel="prom",
            route_country="UA",
            title="Мультиметр UNI-T UT139C",
            url="https://prom.ua/ua/p333.html",
            image_url="https://images.prom.ua/ut139c.jpg",
            price_raw=1850.0,
            currency="UAH",
            condition=ConditionGrader.grade("New"),
            landed_cost=engine.calculate(1850.0, "UAH", "UA"),
        ),
    ]
    products = group_offers_into_canonical_products(offers, task=task)
    assert len(products) == 2

    by_id = {p.canonical_id: p for p in products}
    assert "prod_unit_ut210e" in by_id
    assert "prod_unit_ut139c" in by_id

    ut210e = by_id["prod_unit_ut210e"]
    assert ut210e.offers_count == 2
    assert set(ut210e.channels) == {"aliexpress", "rozetka"}
    # Rozetka image takes priority over AliExpress
    assert ut210e.primary_image_url == "https://content.rozetka.com.ua/goods/images/big/ut210e.jpg"
    assert offers[0].canonical_id == offers[1].canonical_id == "prod_unit_ut210e"


@pytest.mark.asyncio
async def test_orchestrator_persists_3_level_hierarchy(tmp_path: Path) -> None:
    orch = OmniOrchestrator(
        db_path=tmp_path / "hub.db",
        reports_dir=tmp_path / "reports",
        demo_mode=True,
    )
    task = orch.build_task_from_query('Монітор 43" 4K IPS LG 43SQ700S-W 43UN700-B', include_used=True)
    bundle = await orch.run_task(task, ua_only=True, include_used=True, demo_mode=True)

    cps = bundle.get("canonical_products") or []
    assert len(cps) >= 2
    assert all(o.get("canonical_id") for o in bundle["ranked_offers"])

    catalog = build_catalog_payload_from_bundles([bundle])
    assert len(catalog["products"][0]["canonical_products"]) == len(cps)


@pytest.mark.asyncio
async def test_telegram_daemon_auth_tasks_add_and_polling(tmp_path: Path) -> None:
    tasks_file = tmp_path / "relay_tasks.json"
    tasks_file.write_text(
        json.dumps({"manifest_version": "1.0", "tasks": [{"task_id": "T1", "raw_query": "Test 1"}]}),
        encoding="utf-8",
    )

    sent_messages: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/getUpdates"):
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "result": [
                        {"update_id": 101, "message": {"chat": {"id": 99999}, "text": "/harvest"}},
                        {"update_id": 102, "message": {"chat": {"id": 12345}, "text": "/tasks"}},
                    ],
                },
            )
        if request.url.path.endswith("/sendMessage"):
            sent_messages.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(200, json={"ok": True})

    daemon = TelegramRelayDaemon(
        bot_token="123:ABC",
        allowed_chat_ids={12345},
        tasks_path=tasks_file,
        output_dir=tmp_path / "out",
        db_path=tmp_path / "hub.db",
        transport=httpx.MockTransport(handler),
    )

    # Direct command checks
    unauth = await daemon.handle_command(99999, "/harvest")
    assert "заборонено" in unauth.lower()

    await daemon.handle_command(12345, "/add UNI-T UT210E")
    assert any("Додано до списку" in m.get("text", "") for m in sent_messages)

    status_reply = await daemon.handle_command(12345, "/status")
    assert "Товарів у списку: 2" in status_reply

    # Polling test
    sent_messages.clear()
    processed = await daemon.poll_once()
    assert processed == 2
    assert len(sent_messages) == 2
    assert sent_messages[0]["chat_id"] == 99999
    assert "заборонено" in sent_messages[0]["text"].lower()
    assert sent_messages[1]["chat_id"] == 12345
    assert "Test 1" in sent_messages[1]["text"]
    assert "inline_keyboard" in (sent_messages[1].get("reply_markup") or {})


def test_sqlite_legacy_schema_alter_table_migration(tmp_path: Path) -> None:
    import sqlite3
    from omni_agent.storage.sqlite_store import SQLiteStore

    legacy_db = tmp_path / "legacy.db"
    conn = sqlite3.connect(legacy_db)
    conn.execute(
        """
        CREATE TABLE offers_current (
            offer_id TEXT PRIMARY KEY,
            task_id TEXT NOT NULL,
            channel TEXT NOT NULL,
            route_country TEXT NOT NULL,
            store_name TEXT NOT NULL DEFAULT '',
            trust_tier INTEGER NOT NULL,
            title TEXT NOT NULL,
            url TEXT NOT NULL,
            price_raw REAL NOT NULL,
            currency TEXT NOT NULL,
            realistic_landed_uah REAL NOT NULL,
            base_landed_uah REAL NOT NULL,
            effective_quality_score REAL NOT NULL,
            quality_score REAL NOT NULL,
            channel_score REAL NOT NULL,
            topsis_score REAL NOT NULL,
            is_pareto INTEGER NOT NULL DEFAULT 0,
            deal_badge TEXT NOT NULL,
            discount_vs_median_pct REAL NOT NULL DEFAULT 0.0,
            condition_code TEXT NOT NULL,
            warranty_months INTEGER NOT NULL DEFAULT 0,
            delivery_days INTEGER NOT NULL DEFAULT 0,
            verification_status TEXT NOT NULL,
            offer_json TEXT NOT NULL,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.commit()
    conn.close()

    store = SQLiteStore(legacy_db)
    cols = {r["name"] for r in store._conn.execute("PRAGMA table_info(offers_current)").fetchall()}
    assert "canonical_id" in cols
    store.close()


@pytest.mark.asyncio
async def test_telegram_daemon_button_navigation_photo_and_decision_callback(tmp_path: Path) -> None:
    db_path = tmp_path / "hub.db"
    orch = OmniOrchestrator(db_path=db_path, reports_dir=tmp_path / "reports", demo_mode=True)
    task = orch.build_task_from_query('Монітор 43" 4K IPS LG 43SQ700S-W', include_used=True)
    bundle = await orch.run_task(task, ua_only=True, include_used=True, demo_mode=True)

    from omni_agent.storage.sqlite_store import SQLiteStore

    store = SQLiteStore(db_path)
    cps = bundle["canonical_products"]
    for cp in cps:
        cp["primary_image_url"] = "https://content.rozetka.com.ua/goods/images/big/lg43.jpg"
    store.upsert_canonical_products(task.task_id, cps)
    store.close()

    tasks_file = tmp_path / "relay_tasks.json"
    tasks_file.write_text(
        json.dumps({"manifest_version": "1.0", "tasks": [{"task_id": task.task_id, "raw_query": task.raw_query}]}),
        encoding="utf-8",
    )

    sent_photos: list[dict] = []
    sent_messages: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/sendPhoto"):
            sent_photos.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"ok": True})
        if request.url.path.endswith("/sendMessage"):
            sent_messages.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(200, json={"ok": True})

    daemon = TelegramRelayDaemon(
        bot_token="123:ABC",
        allowed_chat_ids={12345},
        tasks_path=tasks_file,
        output_dir=tmp_path / "out",
        db_path=db_path,
        transport=httpx.MockTransport(handler),
    )

    # 1. Tap "📋 Задачі" button -> receives inline keyboard with task button
    await daemon.handle_command(12345, "📋 Задачі")
    assert len(sent_messages) == 1
    kb = sent_messages[0]["reply_markup"]["inline_keyboard"]
    assert kb[0][0]["callback_data"] == f"show:{task.task_id[:52]}"

    # 2. Tap inline task button -> receives ONE compact overview message (<= 5 button rows)
    await daemon.handle_callback(12345, "cb1", f"show:{task.task_id}")
    assert len(sent_messages) == 2
    overview_kb = sent_messages[1]["reply_markup"]["inline_keyboard"]
    assert len(overview_kb) <= 5
    flat_cbs = [btn["callback_data"] for row in overview_kb for btn in row]
    assert any(cb.startswith("chart_all:") for cb in flat_cbs)
    assert f"task_more:{task.task_id[:45]}" in flat_cbs

    # 2a. Open '⚙️ Ще…' submenu -> find model profile button (mview:)
    await daemon.handle_callback(12345, "cb1a", f"task_more:{task.task_id[:45]}")
    more_kb = sent_messages[-1]["reply_markup"]["inline_keyboard"]
    more_cbs = [btn["callback_data"] for row in more_kb for btn in row]
    mview_cb = next(cb for cb in more_cbs if cb.startswith("mview:"))

    # 2b. Tap model button -> receives model hero photo + specs card
    await daemon.handle_callback(12345, "cb1b", mview_cb)
    assert len(sent_photos) == 1
    assert sent_photos[0]["photo"] == "https://content.rozetka.com.ua/goods/images/big/lg43.jpg"

    # 2c. Tap combined Top-10 chart -> receives clickable links & landed UAH prices
    await daemon.handle_callback(12345, "cb1c", f"chart_all:{task.task_id}:all")
    chart_html = sent_messages[-1]["text"]
    assert "<a href=" in chart_html
    assert "₴" in chart_html

    # 3. Tap "✅ Купив (#1)" decision button -> persists APPROVE in SQLite
    top_oid = bundle["ranked_offers"][0]["offer_id"]
    await daemon.handle_callback(12345, "cb2", f"dec:APPROVE:{top_oid}")
    store = SQLiteStore(db_path)
    decs = store.get_human_decisions([top_oid])
    store.close()
    assert decs[top_oid]["decision"] == "APPROVE"


@pytest.mark.asyncio
async def test_telegram_daemon_friendly_errors_quick_add_and_delete(tmp_path: Path) -> None:
    tasks_file = tmp_path / "relay_tasks.json"
    tasks_file.write_text(
        json.dumps({"manifest_version": "1.0", "tasks": [{"task_id": "T-DEL", "raw_query": "Bosch GSR 12V-30"}]}),
        encoding="utf-8",
    )
    bad_script = tmp_path / "fail_harvester.py"
    bad_script.write_text(
        "import sys\nprint('[relay] ERROR: No tasks found in manifest.', file=sys.stderr)\nsys.exit(1)\n",
        encoding="utf-8",
    )

    sent_messages: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/sendMessage"):
            sent_messages.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"ok": True})

    daemon = TelegramRelayDaemon(
        bot_token="123:ABC",
        allowed_chat_ids={12345},
        tasks_path=tasks_file,
        harvester_script=bad_script,
        output_dir=tmp_path / "out",
        db_path=tmp_path / "hub.db",
        use_chrome=False,
        run_ingest=False,
        transport=httpx.MockTransport(handler),
    )

    # 1. Failing harvester (exit code 1) -> live progress message + friendly Ukrainian error + retry button
    await daemon._run_harvest_background(12345)
    assert len(sent_messages) >= 1
    assert "немає товарів" in sent_messages[-1]["text"].lower()
    assert "inline_keyboard" in (sent_messages[-1].get("reply_markup") or {})

    # 2. Plain text message -> offers one-tap quick add
    sent_messages.clear()
    await daemon.handle_command(12345, "DeWalt DCD791")
    assert len(sent_messages) == 1
    assert "DeWalt DCD791" in sent_messages[0]["text"]
    assert sent_messages[0]["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "quick_add"

    # 3. Delete item callback removes from manifest
    sent_messages.clear()
    await daemon.handle_callback(12345, "cb-del", "delete:T-DEL")
    assert any("Видалено" in m.get("text", "") for m in sent_messages)
    remaining = json.loads(tasks_file.read_text(encoding="utf-8"))["tasks"]
    assert remaining == []


@pytest.mark.asyncio
async def test_telegram_daemon_interactive_task_refinement(tmp_path: Path) -> None:
    db_path = tmp_path / "hub.db"
    orch = OmniOrchestrator(db_path=db_path, reports_dir=tmp_path / "reports", demo_mode=True)
    task = orch.build_task_from_query("Точкова зварка 18650 (FNIRSI SWM-10)", include_used=False)
    await orch.run_task(task, ua_only=True, include_used=False, demo_mode=True)

    tasks_file = tmp_path / "relay_tasks.json"
    tasks_file.write_text(
        json.dumps(
            {
                "manifest_version": "1.0",
                "tasks": [
                    {
                        "task_id": task.task_id,
                        "raw_query": "Точкова зварка 18650 (FNIRSI SWM-10)",
                        "canonical_mpns": ["SWM-10"],
                        "channels": ["rozetka", "prom"],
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
        return httpx.Response(200, json={"ok": True})

    daemon = TelegramRelayDaemon(
        bot_token="123:ABC",
        allowed_chat_ids={12345},
        tasks_path=tasks_file,
        output_dir=tmp_path / "out",
        db_path=db_path,
        transport=httpx.MockTransport(handler),
    )

    # 1. User taps "✏️ Переформувати"
    await daemon.handle_callback(12345, "cb-ref", f"refine:{task.task_id}")
    assert len(sent_messages) == 1
    assert "Переформувати пошук" in sent_messages[0]["text"]
    assert daemon._awaiting_refine_chats[12345] == task.task_id

    # 2. User sends new requirements in Ukrainian
    sent_messages.clear()
    await daemon.handle_command(
        12345,
        "Тільки від мережі 220В, без акумулятора, моделі SUNKKO 737G+, GLITTER 801D. Особливо шукаємо на AliExpress і Prom.",
    )
    assert len(sent_messages) == 1
    assert "Пошук оновлено" in sent_messages[0]["text"]
    assert "SUNKKO 737G+" in sent_messages[0]["text"]

    # 3. Verify manifest was rewritten with new models, channels, and exclusions
    updated_manifest = json.loads(tasks_file.read_text(encoding="utf-8"))
    t0 = updated_manifest["tasks"][0]
    assert set(t0["channels"]) == {"aliexpress", "prom"}
    assert "737G+" in t0["canonical_mpns"]
    assert "801D" in t0["canonical_mpns"]
    assert any("акумулятора" in ex.lower() for ex in t0.get("exclude_keywords", []))
    assert "aliexpress" in (t0.get("channel_queries") or {})
    assert "prom" in (t0.get("channel_queries") or {})

    # 4. Verify stale offers in SQLite were cleared
    from omni_agent.storage.sqlite_store import SQLiteStore

    store = SQLiteStore(db_path)
    bundle_after = store.get_task_bundle(task.task_id)
    store.close()
    assert bundle_after["ranked_offers"] == []


def test_inbox_sync_isolated_git_branch_push(tmp_path: Path) -> None:
    import subprocess
    from omni_agent.remote.inbox_sync import (
        append_inbox_report,
        build_task_diagnostic_snapshot,
        push_inbox_to_git_branch,
    )

    remote_repo = tmp_path / "remote.git"
    local_repo = tmp_path / "local"
    subprocess.run(["git", "init", "--bare", str(remote_repo)], check=True, capture_output=True)
    subprocess.run(["git", "init", "-b", "main", str(local_repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(local_repo), "config", "user.email", "test@omni.local"], check=True)
    subprocess.run(["git", "-C", str(local_repo), "config", "user.name", "Omni Test"], check=True)
    subprocess.run(["git", "-C", str(local_repo), "remote", "add", "origin", str(remote_repo)], check=True)

    (local_repo / "README.md").write_text("hello", encoding="utf-8")
    subprocess.run(["git", "-C", str(local_repo), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(local_repo), "commit", "-m", "init"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(local_repo), "push", "-u", "origin", "main"], check=True, capture_output=True)

    inbox_file = local_repo / "local_relay" / "agent_inbox.json"
    rep = build_task_diagnostic_snapshot(
        task_id="TASK-GLASS-PIXEL10PRO",
        user_note="Prom повернув 0, перевір парсер",
        task_config={"task_id": "TASK-GLASS-PIXEL10PRO"},
        bundle={"ranked_offers": [], "canonical_products": [], "manual_links": [{"channel": "prom", "reason_status": "EMPTY_DOM_OR_WAF"}]},
    )
    append_inbox_report(inbox_file, rep)

    ok, info = push_inbox_to_git_branch(local_repo, [inbox_file], branch="inbox/laptop")
    assert ok is True, info
    assert "inbox/laptop" in info

    # Verify remote has inbox/laptop with our JSON and main is untouched
    show_proc = subprocess.run(
        ["git", "--git-dir", str(remote_repo), "show", "refs/heads/inbox/laptop:local_relay/agent_inbox.json"],
        capture_output=True,
        text=True,
        check=True,
    )
    pushed_data = json.loads(show_proc.stdout)
    assert pushed_data["reports"][0]["user_note"] == "Prom повернув 0, перевір парсер"
    head_branch = subprocess.run(
        ["git", "-C", str(local_repo), "rev-parse", "--abbrev-ref", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert head_branch == "main"



