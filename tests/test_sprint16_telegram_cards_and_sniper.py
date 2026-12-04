from __future__ import annotations

import asyncio
import json
import sys
import types
from pathlib import Path
from typing import Any

import httpx
import pytest

from omni_agent.remote.telegram_bot_daemon import TelegramRelayDaemon


def _make_offer(
    oid: str,
    cid: str,
    title: str,
    channel: str,
    price_uah: float,
    *,
    expert_score: float | None = None,
    expert_tier: str | None = None,
    expert_badge: str | None = None,
    expert_summary_uk: str = "",
) -> dict[str, Any]:
    specs: dict[str, Any] = {}
    if expert_score is not None:
        specs["expert_score"] = expert_score
    if expert_tier is not None:
        specs["expert_tier"] = expert_tier
    if expert_badge is not None:
        specs["expert_badge"] = expert_badge
    if expert_summary_uk:
        specs["expert_summary_uk"] = expert_summary_uk
    return {
        "offer_id": oid,
        "canonical_id": cid,
        "title": title,
        "channel": channel,
        "url": f"https://example.com/{oid}",
        "price_raw": price_uah,
        "currency": "UAH",
        "landed_cost": {"realistic_landed_uah": price_uah},
        "condition": {"code": "brand_new"},
        "specs": specs,
    }


def test_offer_line_and_multi_model_blockquote_cards_tiers_and_expandable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Single offer card formatting uses <blockquote> + <code> pills
    s_offer = _make_offer(
        "o_s1",
        "c_z2m",
        "Zaopin Z2 Mini Wireless Gaming Mouse PAW3395",
        "aliexpress",
        2150.0,
    )
    offer_html = TelegramRelayDaemon._format_offer_line_html(1, s_offer, median_uah=2500.0)
    assert offer_html.startswith("<blockquote>") and offer_html.endswith("</blockquote>")
    assert "<code>2 150 ₴</code>" in offer_html
    assert "<code>" in offer_html and "/100</code>" in offer_html
    assert "S-клас" in offer_html
    assert "💡" in offer_html

    # 2. Multi-model overview groups by S/A/B tiers and tucks >6 + C/D into <blockquote expandable>
    offers = [
        _make_offer("o1", "c1", "Zaopin Z2 Mini", "aliexpress", 2150.0, expert_score=93, expert_tier="S", expert_badge="🏆 S-клас", expert_summary_uk="Топ ерго міні"),
        _make_offer("o2", "c2", "Mchose L7 Pro", "aliexpress", 1980.0, expert_score=92, expert_tier="S", expert_badge="🏆 S-клас", expert_summary_uk="Ультралегка 39г"),
        _make_offer("o3", "c3", "Keychron M2 Mini", "rozetka", 2400.0, expert_score=86, expert_tier="A", expert_badge="🥇 A-клас", expert_summary_uk="Надійний BT"),
        _make_offer("o4", "c4", "Zaopin Z1 Pro", "aliexpress", 1850.0, expert_score=85, expert_tier="A", expert_badge="🥇 A-клас", expert_summary_uk="Яйцеподібна форма"),
        _make_offer("o5", "c5", "Incott G23", "aliexpress", 1950.0, expert_score=84, expert_tier="A", expert_badge="🥇 A-клас", expert_summary_uk="Hot-swap свічі"),
        _make_offer("o6", "c6", "Attack Shark X3", "prom", 1769.0, expert_score=77, expert_tier="B", expert_badge="🥈 B-клас", expert_summary_uk="Топ ціна/вага"),
        _make_offer("o7", "c7", "VXE R1", "aliexpress", 1450.0, expert_score=76, expert_tier="B", expert_badge="🥈 B-клас", expert_summary_uk="Бюджетний хіт"),
        _make_offer("o8", "c8", "A4Tech Bloody W90", "rozetka", 950.0, expert_score=55, expert_tier="C", expert_badge="🥉 C-клас", expert_summary_uk="Важка, старий сенсор"),
        _make_offer("o9", "c9", "Generic Mouse 100D", "prom", 450.0, expert_score=40, expert_tier="D", expert_badge="⚪ D-клас", expert_summary_uk="Ноунейм"),
    ]
    cps = [{"canonical_id": f"c{i}", "display_name": offers[i - 1]["title"] + " SEO Promo 2026"} for i in range(1, 10)]
    bundle = {
        "task_id": "TASK-MOUSE",
        "task": {"task_id": "TASK-MOUSE", "raw_query": "Ігрова мишка Bluetooth"},
        "ranked_offers": offers,
        "canonical_products": cps,
    }

    # Test with mocked market_radar.clean_model_display_name
    fake_mr = types.ModuleType("omni_agent.core.market_radar")
    fake_mr.clean_model_display_name = lambda name: str(name).replace(" SEO Promo 2026", "")  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "omni_agent.core.market_radar", fake_mr)

    html = TelegramRelayDaemon.format_task_results_html(bundle)
    assert "🏆 <b>S-КЛАС</b>" in html
    assert "🥇 <b>A-КЛАС</b>" in html
    assert "🥈 <b>B-КЛАС</b>" in html
    assert '<blockquote><b><u>1. <a href="https://example.com/o1">ZAOPIN Z2 MINI</a></u></b>' in html
    assert "SEO PROMO 2026" not in html
    assert "<code>2 150 ₴</code>" in html
    assert "<code>93/100</code>" in html
    assert "<blockquote expandable>" in html
    # 7th (VXE R1), 8th (Bloody), 9th (Generic) tucked inside expandable
    exp_part = html.split("<blockquote expandable>", 1)[1]
    assert "VXE R1" in exp_part
    assert "BLOODY" in exp_part
    assert "GENERIC" in exp_part
    assert "S-клас" in html
    assert "💡" in html
    assert "\n\n" in html


@pytest.mark.asyncio
async def test_sniper_interactive_selector_toggle_edit_and_launch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omni_agent.core.models import ShoppingTask
    from omni_agent.storage.sqlite_store import SQLiteStore

    db_path = tmp_path / "hub.db"
    tasks_file = tmp_path / "relay_tasks.json"
    out_dir = tmp_path / "out"
    tid = "TASK-SNIPER-1"

    task_dict = {
        "task_id": tid,
        "raw_query": "Ігрова мишка Bluetooth",
        "category": "gaming_mouse",
        "channels": ["aliexpress", "prom", "rozetka", "amazon_de"],
    }
    tasks_file.write_text(
        json.dumps({"manifest_version": "1.0", "tasks": [task_dict]}, ensure_ascii=False),
        encoding="utf-8",
    )

    offers = [
        _make_offer("o1", "c_z2m", "Zaopin Z2 Mini Wireless", "aliexpress", 2150.0, expert_score=93, expert_tier="S", expert_badge="🏆 S-клас", expert_summary_uk="Топ"),
        _make_offer("o2", "c_m2m", "Keychron M2 Mini", "rozetka", 2499.0, expert_score=86, expert_tier="A", expert_badge="🥇 A-клас", expert_summary_uk="Надійна"),
        _make_offer("o3", "c_x3", "Attack Shark X3", "prom", 1769.0, expert_score=77, expert_tier="B", expert_badge="🥈 B-клас", expert_summary_uk="Бюджет"),
    ]
    store = SQLiteStore(db_path)
    store.upsert_task(ShoppingTask(**task_dict))
    for o in offers:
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
                o["offer_id"],
                tid,
                o["canonical_id"],
                o["channel"],
                "UA",
                "Store",
                1,
                o["title"],
                o["url"],
                o["price_raw"],
                "UAH",
                o["landed_cost"]["realistic_landed_uah"],
                o["landed_cost"]["realistic_landed_uah"],
                0.9,
                0.9,
                0.9,
                0.9,
                1,
                "GOOD",
                0.0,
                "brand_new",
                12,
                5,
                "VERIFIED",
                json.dumps(o),
            ),
        )
    store.upsert_canonical_products(
        tid,
        [
            {"canonical_id": "c_z2m", "display_name": "Zaopin Z2 Mini"},
            {"canonical_id": "c_m2m", "display_name": "Keychron M2 Mini"},
            {"canonical_id": "c_x3", "display_name": "Attack Shark X3"},
        ],
    )
    store._conn.commit()
    store.close()

    sent_messages: list[dict[str, Any]] = []
    edited_messages: list[dict[str, Any]] = []
    callback_answers: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/sendMessage"):
            sent_messages.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 500 + len(sent_messages)}})
        if request.url.path.endswith("/editMessageText"):
            edited_messages.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"ok": True, "result": True})
        if request.url.path.endswith("/answerCallbackQuery"):
            callback_answers.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"ok": True, "result": True})
        return httpx.Response(200, json={"ok": True})

    noop_script = tmp_path / "harvester.py"
    noop_script.write_text("import sys; sys.exit(0)\n", encoding="utf-8")

    daemon = TelegramRelayDaemon(
        bot_token="123:ABC",
        allowed_chat_ids={12345},
        tasks_path=tasks_file,
        harvester_script=noop_script,
        output_dir=out_dir,
        db_path=db_path,
        use_chrome=False,
        run_ingest=False,
        transport=httpx.MockTransport(handler),
    )

    # 1. Task card button includes Sniper opener
    bundle = daemon._get_bundle_from_db(tid)
    assert bundle is not None
    card_kb = daemon._build_task_card_buttons(bundle)["inline_keyboard"]
    card_cbs = [b["callback_data"] for row in card_kb for b in row]
    assert f"sniper_open:{tid}" in card_cbs

    # 2. Open Sniper selector -> S/A models pre-selected, B unselected, all channels selected
    await daemon.handle_callback(12345, "cb_open", f"sniper_open:{tid}")
    assert 12345 in daemon._sniper_sessions
    sess = daemon._sniper_sessions[12345]
    assert len(sess["models"]) == 3
    # Attack Shark X3 (B-tier) not preselected; S & A models preselected
    assert len(sess["selected_models"]) == 2
    assert sess["selected_channels"] == {"aliexpress", "prom", "rozetka", "amazon_de"}
    assert len(sent_messages) == 1
    kb0 = sent_messages[0]["reply_markup"]["inline_keyboard"]
    flat0 = [b for row in kb0 for b in row]
    assert any(b["callback_data"] == "sniper_m:0" and b["text"].startswith("✅") for b in flat0)
    assert any(b["callback_data"] == "sniper_c:aliexpress" and "✅ Ali" in b["text"] for b in flat0)
    assert any(b["callback_data"] == "sniper_go" and "(2 мод. × 4 кан.)" in b["text"] for b in flat0)
    assert any(b["callback_data"] == f"show:{tid}" for b in flat0)

    # 3. Toggle model 2 (Attack Shark X3 ON) and channel rozetka/amazon_de OFF -> in-place editMessageText
    await daemon.handle_callback(12345, "cb_m2", "sniper_m:2")
    await daemon.handle_callback(12345, "cb_c1", "sniper_c:rozetka")
    await daemon.handle_callback(12345, "cb_c2", "sniper_c:amazon_de")
    assert len(edited_messages) == 3
    last_kb = edited_messages[-1]["reply_markup"]["inline_keyboard"]
    flat_last = [b for row in last_kb for b in row]
    assert any(b["callback_data"] == "sniper_go" and "(3 мод. × 2 кан.)" in b["text"] for b in flat_last)
    assert any(b["callback_data"] == "sniper_c:rozetka" and "⬜ Rozetka" in b["text"] for b in flat_last)

    # 4. Validation when 0 channels selected
    sess["selected_channels"].clear()
    await daemon.handle_callback(12345, "cb_empty", "sniper_go")
    assert "хоча б 1 канал" in callback_answers[-1]["text"].lower()
    sess["selected_channels"] = {"aliexpress", "prom"}

    # 5. Launch sniper_go -> writes _tg_sniper_<tid>.json and launches _run_harvest_background(fast_scout=False)
    captured_calls: list[dict[str, Any]] = []

    async def fake_bg(
        chat_id: int,
        filter_task_id: str | None = None,
        *,
        custom_manifest_path: Path | None = None,
        fast_scout: bool = False,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        captured_calls.append(
            {
                "chat_id": chat_id,
                "filter_task_id": filter_task_id,
                "custom_manifest_path": custom_manifest_path,
                "fast_scout": fast_scout,
            }
        )
        return []

    monkeypatch.setattr(daemon, "_run_harvest_background", fake_bg)
    await daemon.handle_callback(12345, "cb_go", "sniper_go")
    assert daemon._harvest_task is not None
    await daemon._harvest_task

    assert len(captured_calls) == 1
    call = captured_calls[0]
    assert call["filter_task_id"] == tid
    assert call["fast_scout"] is False
    sniper_manifest = call["custom_manifest_path"]
    assert sniper_manifest == out_dir / f"_tg_sniper_{tid}.json"
    assert sniper_manifest.exists()
    manifest_data = json.loads(sniper_manifest.read_text(encoding="utf-8"))
    t_narrow = manifest_data["tasks"][0]
    assert t_narrow["channels"] == ["aliexpress", "prom"]
    assert len(t_narrow["canonical_mpns"]) == 3


@pytest.mark.asyncio
async def test_sniper_toggle_falls_back_to_send_message_without_message_id(tmp_path: Path) -> None:
    sent_messages: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/sendMessage"):
            sent_messages.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"ok": True})  # No message_id returned!
        return httpx.Response(200, json={"ok": True})

    daemon = TelegramRelayDaemon(
        bot_token="123:ABC",
        allowed_chat_ids={12345},
        tasks_path=tmp_path / "tasks.json",
        output_dir=tmp_path / "out",
        db_path=tmp_path / "hub.db",
        transport=httpx.MockTransport(handler),
    )
    daemon._sniper_sessions[12345] = {
        "task_id": "T1",
        "raw_query": "Mouse",
        "models": [{"name": "Zaopin Z2 Mini", "full_name": "Zaopin Z2 Mini", "tier": "S", "min_uah": 2000.0}],
        "selected_models": {0},
        "channels": ["aliexpress", "prom"],
        "selected_channels": {"aliexpress", "prom"},
        "message_id": None,
    }

    await daemon.handle_callback(12345, "cb1", "sniper_m:0")
    assert len(sent_messages) == 1
    assert daemon._sniper_sessions[12345]["selected_models"] == set()


@pytest.mark.asyncio
async def test_wide_scout_flag_and_chrome_hub_diag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tasks_file = tmp_path / "relay_tasks.json"
    tasks_file.write_text(
        json.dumps({"manifest_version": "1.0", "tasks": [{"task_id": "T-WS", "raw_query": "Test", "channels": ["aliexpress"]}]}),
        encoding="utf-8",
    )
    script = tmp_path / "noop.py"
    script.write_text("import sys; sys.exit(0)\n", encoding="utf-8")

    spawned_cmds: list[list[str]] = []

    class FakeProc:
        def __init__(self, cmd: list[str]) -> None:
            spawned_cmds.append(list(cmd))
            self.returncode = 0

        def communicate(self) -> tuple[str, None]:
            return ("", None)

    monkeypatch.setattr("omni_agent.remote.telegram_bot_daemon.subprocess.Popen", lambda cmd, **kw: FakeProc(cmd))

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    daemon = TelegramRelayDaemon(
        bot_token="123:ABC",
        allowed_chat_ids={12345},
        tasks_path=tasks_file,
        harvester_script=script,
        output_dir=tmp_path / "out",
        db_path=tmp_path / "hub.db",
        use_chrome=False,
        run_ingest=False,
        transport=httpx.MockTransport(handler),
    )

    # fast_scout=True & only_channel=None -> --wide-scout present
    await daemon._run_harvest_background(12345, filter_task_id="T-WS", fast_scout=True, silent_no_change=True)
    assert "--wide-scout" in spawned_cmds[-1]

    # fast_scout=True & only_channel="aliexpress" -> --wide-scout NOT present
    await daemon._run_harvest_background(12345, filter_task_id="T-WS", fast_scout=True, only_channel="aliexpress", silent_no_change=True)
    assert "--wide-scout" not in spawned_cmds[-1]

    # Diag includes Chrome-профіль line (fallback when chrome_hub absent, and custom when chrome_hub present)
    diag_fallback = await daemon._build_local_ai_diag_html()
    assert "Chrome-профіль:" in diag_fallback

    fake_ch = types.ModuleType("omni_agent.core.chrome_hub")
    fake_ch.inspect_chrome_profile = lambda p: {"summary_uk": "🟢 CDP активний · AliExpress ✅"}  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "omni_agent.core.chrome_hub", fake_ch)

    diag_chrome = await daemon._build_local_ai_diag_html()
    assert "Chrome-профіль:" in diag_chrome
    assert "CDP активний" in diag_chrome


@pytest.mark.asyncio
async def test_html_splitter_prevents_broken_blockquote_and_falls_back_on_400(tmp_path: Path) -> None:
    cards = [
        f'<blockquote><b><u>{i}. <a href="https://www.aliexpress.com/item/{1005000 + i}.html">Zaopin Z2 Mini Wireless Gaming Mouse</a></u></b>\n'
        f"💰 <code>2 150 ₴</code> · 🏆 S-клас <code>93/100</code>\n"
        f"<i>💡 Топ міні-ерго під праву руку з hot-swap свічами і Tri-Mode Bluetooth</i></blockquote>"
        for i in range(1, 22)
    ]
    big_html = "🏆 <b>Топ-20</b>\n\n" + "\n\n".join(cards)
    assert len(big_html) > 4000

    chunks = TelegramRelayDaemon._split_telegram_html(big_html, limit=3850)
    assert len(chunks) >= 2
    for ch in chunks:
        assert len(ch) <= 3850
        assert ch.count("<blockquote") == ch.count("</blockquote>")
        assert ch.count("<a ") == ch.count("</a>")

    # Verify plain-text fallback when Telegram returns 400 on HTML parse error
    payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        payloads.append(body)
        if body.get("parse_mode") == "HTML":
            return httpx.Response(400, json={"ok": False, "description": "Bad Request: can't parse entities"})
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 99}})

    daemon = TelegramRelayDaemon(
        bot_token="123:ABC",
        allowed_chat_ids={12345},
        tasks_path=tmp_path / "t.json",
        harvester_script=tmp_path / "noop.py",
        output_dir=tmp_path / "out",
        db_path=tmp_path / "hub.db",
        use_chrome=False,
        run_ingest=False,
        transport=httpx.MockTransport(handler),
    )
    await daemon.send_message(12345, "<blockquote><b>Test</b></blockquote>", parse_mode="HTML")
    assert len(payloads) == 2
    assert payloads[0].get("parse_mode") == "HTML"
    assert "parse_mode" not in payloads[1]
    assert "Test" in payloads[1]["text"]


def test_tier_cards_have_links_sa_expanded_by_default_and_collapsible_all() -> None:
    offers = [
        _make_offer("o1", "c_z2m", "Zaopin Z2 Mini", "prom", 2919.0, expert_score=93, expert_tier="S", expert_badge="🏆 S-клас", expert_summary_uk="Топ ерго"),
        _make_offer("o2", "c_m2m", "Keychron M2 Mini", "prom", 2490.0, expert_score=86, expert_tier="A", expert_badge="🥇 A-клас", expert_summary_uk="Надійний BT"),
        _make_offer("o3", "c_x3", "Attack Shark X3", "prom", 1769.0, expert_score=77, expert_tier="B", expert_badge="🥈 B-клас", expert_summary_uk="Топ ціна/вага"),
    ]
    bundle = {
        "task_id": "TASK-MOUSE-GAMING",
        "task": {"task_id": "TASK-MOUSE-GAMING", "raw_query": "Ігрова мишка Bluetooth", "channels": ["aliexpress", "prom"]},
        "ranked_offers": offers,
        "canonical_products": [
            {"canonical_id": "c_z2m", "display_name": "Zaopin Z2 Mini"},
            {"canonical_id": "c_m2m", "display_name": "Keychron M2 Mini"},
            {"canonical_id": "c_x3", "display_name": "Attack Shark X3"},
        ],
    }
    default_html = TelegramRelayDaemon.format_task_results_html(bundle, collapse_all_tiers=False)
    # Direct links present inside tier cards
    assert '<a href="https://example.com/o1">' in default_html
    assert '<a href="https://example.com/o2">' in default_html
    assert '<a href="https://example.com/o3">' in default_html
    # S and A are expanded (<blockquote>), while B is collapsed (<blockquote expandable>)
    assert "🏆 <b>S-КЛАС</b>\n<blockquote>" in default_html
    assert "🥇 <b>A-КЛАС</b>\n<blockquote>" in default_html
    assert "<blockquote expandable>🥈 <b>B-КЛАС</b>" in default_html

    collapsed_html = TelegramRelayDaemon.format_task_results_html(bundle, collapse_all_tiers=True)
    assert "<blockquote expandable>🏆 <b>S-КЛАС</b>" in collapsed_html
    assert "<blockquote expandable>🥇 <b>A-КЛАС</b>" in collapsed_html

    kb_default = TelegramRelayDaemon._build_task_card_buttons(bundle, collapse_all_tiers=False)["inline_keyboard"]
    cbs_def = [b["callback_data"] for r in kb_default for b in r]
    assert f"tiers_view:{bundle['task_id']}:col" in cbs_def
    assert f"expand_tiers:{bundle['task_id']}" in cbs_def


def test_rozetka_zero_price_pcs_and_dlya_smartfona_regression() -> None:
    from omni_agent.core.models import ShoppingTask, VerificationStatus
    from omni_agent.storage.relay_ingest import _matches_exclude_keywords, relay_offer_to_normalized_offer

    task = ShoppingTask(task_id="T-RZ", raw_query="Захисне скло Google Pixel 10 Pro", category="screen_protector")
    off = relay_offer_to_normalized_offer(
        {
            "offer_id": "rozetka_12345",
            "channel": "rozetka",
            "route_country": "UA",
            "title": "Захисне скло для смартфона Google Pixel 10 Pro Spigen EZ Fit",
            "url": "https://rozetka.com.ua/ua/p12345/",
            "price_raw": 699.0,
            "currency": "UAH",
            "raw_price_snippet": "0",
        },
        task,
    )
    assert off.verification_status == VerificationStatus.VERIFIED
    assert off.is_grounded is True

    # "для смартфона" must NOT trigger "смартфон" exclude, while real phone listing MUST trigger it
    assert _matches_exclude_keywords("Захисне скло для смартфона Google Pixel 10 Pro", ["смартфон", "телефон"]) is False
    assert _matches_exclude_keywords("Смартфон Google Pixel 10 Pro 256GB Obsidian", ["смартфон", "телефон"]) is True


@pytest.mark.asyncio
async def test_fifo_harvest_queue_runs_sequentially_dedups_and_stops_cleanly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    tasks_file = tmp_path / "relay_tasks.json"
    tasks_file.write_text(
        json.dumps(
            {
                "manifest_version": "1.0",
                "tasks": [
                    {"task_id": "T1", "raw_query": "Захисне скло Google Pixel 10 Pro"},
                    {"task_id": "T2", "raw_query": "Ігрова мишка Bluetooth"},
                    {"task_id": "T3", "raw_query": "Гідравлічна обжимка YQK-70"},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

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

    gate = asyncio.Event()
    executed: list[str] = []

    async def fake_run(chat_id: int, filter_task_id: str | None = None, **kwargs: Any) -> list[dict[str, Any]]:
        executed.append(str(filter_task_id or "ALL"))
        if filter_task_id == "T1":
            await gate.wait()
        return []

    monkeypatch.setattr(daemon, "_run_harvest_background", fake_run)

    # Enqueue T1 (starts immediately), then T2, duplicate T2, and T3
    p1, d1 = daemon._enqueue_harvest(12345, filter_task_id="T1", fast_scout=True)
    assert (p1, d1) == (0, False)
    await asyncio.sleep(0)  # Let T1 enter fake_run and block on gate

    p2, d2 = daemon._enqueue_harvest(12345, filter_task_id="T2", fast_scout=True)
    assert (p2, d2) == (1, False)
    p2_dup, d2_dup = daemon._enqueue_harvest(12345, filter_task_id="T2", fast_scout=True)
    assert (p2_dup, d2_dup) == (1, True)
    p3, d3 = daemon._enqueue_harvest(12345, filter_task_id="T3", fast_scout=False)
    assert (p3, d3) == (2, False)

    # /status displays active job + 2 queued jobs
    status_txt = await daemon.handle_command(12345, "/status")
    assert "У черзі (2)" in status_txt

    # Release gate -> runs T1 -> T2 -> T3 strictly in order
    gate.set()
    assert daemon._harvest_task is not None
    await daemon._harvest_task
    assert executed == ["T1", "T2", "T3"]
    assert daemon._harvest_queue == []

    # /stop clears queued jobs cleanly
    gate.clear()
    daemon._enqueue_harvest(12345, filter_task_id="T1", fast_scout=True)
    await asyncio.sleep(0)
    daemon._enqueue_harvest(12345, filter_task_id="T2", fast_scout=True)
    stop_txt = await daemon.handle_command(12345, "/stop")
    assert "очищено чергу: 1" in stop_txt
    assert daemon._harvest_queue == []
    gate.set()
    await daemon._harvest_task



