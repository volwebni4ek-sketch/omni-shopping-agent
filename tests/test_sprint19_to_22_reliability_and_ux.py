from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

from omni_agent.core.aliexpress_sku_resolver import resolve_aliexpress_offer_sku
from omni_agent.core.condition_grader import ConditionGrader
from omni_agent.core.expert_ranker import (
    build_tier_expansion_task,
    evaluate_offer_expertise,
    get_tier_legend_uk,
)
from omni_agent.core.models import (
    ChannelTrustTier,
    LandedCostResult,
    NormalizedOffer,
    ShoppingTask,
)
from omni_agent.core.pipeline_telemetry import (
    FunnelTracker,
    append_pipeline_trace,
    matches_positive_category_guard,
)
from omni_agent.core.spec_scorer import DomainSpecScorer
from omni_agent.remote.funnel_diagnostics import (
    format_channel_funnel_summary_html,
    format_dropped_offers_html,
)
from omni_agent.remote.telegram_bot_daemon import TelegramRelayDaemon
from omni_agent.storage.relay_ingest import ingest_relay_bundle

REPO_ROOT = Path(__file__).resolve().parent.parent
RELAY_SCRIPT_PATH = REPO_ROOT / "local_relay" / "omni_residential_harvester.py"


def _load_relay():
    spec = importlib.util.spec_from_file_location("omni_residential_harvester_s19", RELAY_SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["omni_residential_harvester_s19"] = mod
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# Sprint 19: Big 4 Reliability Overhaul
# ---------------------------------------------------------------------------

def test_prom_jsonld_and_chrome_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    relay = _load_relay()
    task = {"task_id": "T-PROM", "raw_query": "OMRON M7 Intelli IT"}

    # 1. parse_prom_html JSON-LD fallback when product_block cards are absent
    jsonld_html = """
    <html><head>
      <script type="application/ld+json">
        {"@type": "ItemList", "itemListElement": [
          {"@type": "Product", "name": "Тонометр OMRON M7 Intelli IT", "url": "https://prom.ua/p123456-omron-m7.html", "offers": {"@type": "Offer", "price": "3890"}}
        ]}
      </script>
    </head><body><div>No standard product_block here</div></body></html>
    """
    offers_ld, ml_ld = relay.parse_prom_html(jsonld_html, task, "https://prom.ua/ua/search?search_term=omron")
    assert ml_ld is None
    assert len(offers_ld) == 1
    assert offers_ld[0]["price_raw"] == 3890.0
    assert offers_ld[0]["specs"]["source"] == "json_ld"

    # 2. harvest_prom falls back to Chrome DOM when HTTP returns empty shell
    monkeypatch.setattr(relay, "http_get", lambda *_a, **_kw: (200, "<html><body>empty shell</body></html>", "https://prom.ua/"))
    chrome_calls: list[dict[str, Any]] = []

    def _fake_chrome(chrome_path: str, url: str, **kw: Any) -> str:
        chrome_calls.append({"chrome": chrome_path, "url": url, **kw})
        return '<div data-qaid="product_block"><a data-qaid="product_link" href="/p987654-tonometer.html"><span data-qaid="product_name">Тонометр OMRON M7</span></a><span data-qaid="product_price">3950 ₴</span></div>'

    monkeypatch.setattr(relay, "_dump_dom_with_chrome", _fake_chrome)
    offers_ch, mls_ch = relay.harvest_prom(
        task, "OMRON M7", use_chrome=True, chrome_path="/usr/bin/google-chrome", page_delay_sec=0
    )
    assert len(chrome_calls) == 1
    assert mls_ch == []
    assert len(offers_ch) == 1
    assert offers_ch[0]["price_raw"] == 3950.0


def test_olx_jsonld_and_chrome_profile_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    relay = _load_relay()
    prof_dir = tmp_path / "chrome_prof"
    prof_dir.mkdir()
    monkeypatch.setattr(relay, "_ACTIVE_CHROME_PROFILE", str(prof_dir))

    task = {"task_id": "T-OLX", "raw_query": "ASUS RT-AX86U"}
    monkeypatch.setattr(relay, "http_get", lambda *_a, **_kw: (200, "<html><body>js loading...</body></html>", "https://www.olx.ua/"))

    chrome_calls: list[dict[str, Any]] = []

    def _fake_chrome(chrome_path: str, url: str, **kw: Any) -> str:
        chrome_calls.append({"chrome": chrome_path, "url": url, **kw})
        return """
        <html><head><script type="application/ld+json">
          {"@type":"ItemList","itemListElement":[{"@type":"Product","name":"Роутер ASUS RT-AX86U Pro","url":"https://www.olx.ua/d/uk/obyavlenie/asus-rt-ax86u-IDxyz123.html","offers":{"price":"6200"}}]}
        </script></head><body></body></html>
        """

    monkeypatch.setattr(relay, "_dump_dom_with_chrome", _fake_chrome)
    offers, mls = relay.harvest_olx(task, "ASUS RT-AX86U", use_chrome=True, chrome_path="/usr/bin/google-chrome")
    assert len(chrome_calls) == 1
    assert chrome_calls[0]["user_data_dir"] == str(prof_dir.resolve())
    assert mls == []
    assert len(offers) == 1
    assert offers[0]["specs"]["source"] == "json_ld"
    assert offers[0]["price_raw"] == 6200.0


def test_hotline_spa_hydration_retry_and_unhydrated_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    relay = _load_relay()
    task = {"task_id": "T-HOT", "raw_query": "OMRON M7"}

    budgets: list[int] = []

    def _chrome_retry(_cp: str, _url: str, **kw: Any) -> str:
        b = int(kw.get("virtual_time_budget_ms") or 0)
        budgets.append(b)
        if b < 14000:
            return "<html><body><div id='__nuxt'>Loading...</div></body></html>"
        return '<div class="list-item"><a href="/ua/med-omron-m7-intelli-it/">OMRON M7 Intelli IT</a><span class="list-item__value-price">3 899 грн</span></div>'

    monkeypatch.setattr(relay, "_dump_dom_with_chrome", _chrome_retry)
    offers, mls = relay.harvest_hotline(task, "OMRON M7", use_chrome=True, chrome_path="/usr/bin/google-chrome")
    assert budgets == [8000, 14000]
    assert len(offers) == 1
    assert mls == []

    # When both Chrome attempts and HTTP fail to hydrate, reason_status is SPA_UNHYDRATED_EMPTY
    monkeypatch.setattr(relay, "_dump_dom_with_chrome", lambda *_a, **_kw: "<html><body><div id='__nuxt'></div></body></html>")
    monkeypatch.setattr(relay, "http_get", lambda *_a, **_kw: (200, "<html><body><div id='__nuxt'></div></body></html>", "https://hotline.ua/"))
    offers2, mls2 = relay.harvest_hotline(task, "OMRON M7", use_chrome=True, chrome_path="/usr/bin/google-chrome")
    assert offers2 == []
    assert len(mls2) == 1
    assert mls2[0]["reason_status"] == "SPA_UNHYDRATED_EMPTY"


def test_aliexpress_apify_is_fallback_and_locked_profile_telemetry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    relay = _load_relay()
    monkeypatch.delenv("OMNI_APIFY_FIRST", raising=False)
    monkeypatch.setattr(relay, "_get_apify_token", lambda: "apify_test_tok")
    monkeypatch.setattr(relay, "_APIFY_LOW_BALANCE", False)
    monkeypatch.setattr(relay.time, "sleep", lambda _s: None)

    apify_calls: list[str] = []

    def _fake_apify(task: dict[str, Any], query: str, _tok: str) -> list[dict[str, Any]]:
        apify_calls.append(query)
        return [{"offer_id": "ali_apify_1", "channel": "aliexpress", "title": "Mouse", "url": "https://www.aliexpress.com/item/1.html", "price_raw": 25.0, "currency": "USD", "specs": {"source": "apify"}}]

    monkeypatch.setattr(relay, "_harvest_aliexpress_via_apify", _fake_apify)

    # 1. Local HTTP succeeds -> Apify MUST NOT be called
    ok_html = '<html><body><a href="//www.aliexpress.com/item/100500111.html">Zaopin Z2 Mini Mouse 1 900 грн.</a></body></html>'
    monkeypatch.setattr(relay, "http_get", lambda *_a, **_kw: (200, ok_html, "https://www.aliexpress.com/"))
    offs1, mls1 = relay.harvest_aliexpress({"task_id": "T1"}, "Zaopin Z2 Mini", page_delay_sec=0)
    assert len(offs1) == 1
    assert apify_calls == []

    # 2. Local HTTP hits x5sec antibot -> Apify IS called as fallback
    monkeypatch.setattr(relay, "http_get", lambda *_a, **_kw: (200, "<html>x5sec punish captcha</html>", "https://www.aliexpress.com/"))
    offs2, mls2 = relay.harvest_aliexpress({"task_id": "T1"}, "Zaopin Z2 Mini", page_delay_sec=0)
    assert apify_calls == ["Zaopin Z2 Mini"]
    assert len(offs2) == 1
    assert offs2[0]["specs"]["source"] == "apify"

    # 3. Locked Chrome profile with Apify disabled -> returns CHROME_PROFILE_LOCKED manual link when anonymous fallback yields antibot/empty
    monkeypatch.setattr(relay, "_get_apify_token", lambda: "")
    locked_dir = tmp_path / "locked_prof"
    locked_dir.mkdir()
    (locked_dir / "SingletonLock").write_text("999", encoding="utf-8")
    monkeypatch.setattr(relay, "_ACTIVE_CHROME_PROFILE", str(locked_dir))
    monkeypatch.setattr(relay, "_dump_dom_with_chrome", lambda *_a, **_kw: "<html>x5sec punish captcha</html>")
    offs3, mls3 = relay.harvest_aliexpress(
        {"task_id": "T1"}, "Zaopin Z2 Mini", use_chrome=True, chrome_path="/usr/bin/google-chrome", page_delay_sec=0
    )
    assert offs3 == []
    assert len(mls3) == 1
    assert mls3[0]["reason_status"] == "CHROME_PROFILE_LOCKED"

    # 3b. Locked Chrome profile where anonymous Chrome succeeds -> tags chrome_profile_locked_fallback=True
    monkeypatch.setattr(relay, "_dump_dom_with_chrome", lambda *_a, **_kw: ok_html)
    offs3b, mls3b = relay.harvest_aliexpress(
        {"task_id": "T1"}, "Zaopin Z2 Mini", use_chrome=True, chrome_path="/usr/bin/google-chrome", page_delay_sec=0
    )
    assert len(offs3b) == 1
    assert offs3b[0]["specs"].get("chrome_profile_locked_fallback") is True

    # 4. SKU resolver also reports CHROME_PROFILE_LOCKED immediately on locked profile
    task_m = ShoppingTask(task_id="T1", raw_query="Mouse")
    offer_m = NormalizedOffer(
        offer_id="ali_1",
        task_id="T1",
        channel="aliexpress",
        title="Mouse",
        url="https://www.aliexpress.com/item/100500111.html",
        price_raw=20.0,
        currency="USD",
        condition=ConditionGrader.grade("New"),
        landed_cost=LandedCostResult(route_country="UA", item_price_raw=20.0, currency="USD", base_landed_uah=830.0, realistic_landed_uah=830.0),
    )
    sku_res = resolve_aliexpress_offer_sku(offer_m, task_m, chrome_profile_dir=locked_dir)
    assert sku_res["status"] == "CHROME_PROFILE_LOCKED"
    assert offer_m.specs["sku_resolver_status"] == "CHROME_PROFILE_LOCKED"


def test_run_task_harvest_channel_summary_reason_and_declarative_forward(monkeypatch: pytest.MonkeyPatch) -> None:
    relay = _load_relay()
    monkeypatch.setattr(
        relay,
        "CHANNEL_HARVESTERS",
        {
            "prom": lambda t, *_a, **_kw: ([{"offer_id": "p1", "channel": "prom", "url": "https://prom.ua/p1-x.html", "title": "X", "price_raw": 100.0}], []),
            "hotline": lambda t, *_a, **_kw: ([], [{"channel": "hotline", "reason_status": "SPA_UNHYDRATED_EMPTY", "direct_search_url": "https://hotline.ua/ua/sr/?q=x"}]),
        },
    )
    res = relay.run_task_harvest(
        {
            "task_id": "T-SUM",
            "raw_query": "Router",
            "channels": ["prom", "hotline"],
            "expert_tiers": {"S": ["RT-AX86U Pro"]},
            "tier_summary_uk": "S-клас",
            "must_include_any": ["asus"],
        },
        page_delay_sec=0,
    )
    assert res["channel_summary"]["prom"]["reason"] == "OK"
    assert res["channel_summary"]["hotline"]["reason"] == "SPA_UNHYDRATED_EMPTY"
    assert res["expert_tiers"] == {"S": ["RT-AX86U Pro"]}
    assert res["tier_summary_uk"] == "S-клас"
    assert res["must_include_any"] == ["asus"]


# ---------------------------------------------------------------------------
# Sprint 20: Declarative Tiers, Category Guards & SKU Accuracy
# ---------------------------------------------------------------------------

def test_declarative_tiers_in_expert_ranker_and_spec_scorer() -> None:
    tiers = {
        "S": [{"name": "OMRON X7 Smart", "pattern": r"\bx7\s*smart\b", "score": 94.0, "summary_uk": "ЄС-близнюк M7"}],
        "A": ["OMRON M6 Comfort"],
    }
    ev_s = evaluate_offer_expertise("Omron X7 Smart Blutdruckmessgerät", category="tonometer", task_tiers=tiers)
    assert ev_s["expert_domain"] == "declarative"
    assert ev_s["expert_tier"] == "S"
    assert ev_s["expert_score"] == 94.0
    assert "ЄС-близнюк" in ev_s["expert_summary_uk"]

    ev_a = evaluate_offer_expertise("Тонометр OMRON M6 Comfort", category="tonometer", task_tiers=tiers)
    assert ev_a["expert_tier"] == "A"
    assert ev_a["expert_domain"] == "declarative"

    legend = get_tier_legend_uk(task={"tier_summary_uk": "🏆 S-клас: OMRON M7 & X7 <test>"})
    assert "OMRON M7 &amp; X7 &lt;test&gt;" in legend

    expanded = build_tier_expansion_task(
        {"task_id": "T-TON", "category": "tonometer", "channels": ["prom", "amazon_de"], "expert_tiers": tiers},
        "S",
    )
    assert expanded["canonical_mpns"] == ["OMRON X7 Smart"]
    assert expanded["channel_queries"]["amazon_de"] == ["OMRON X7 Smart"]

    # DomainSpecScorer must preserve declarative expert_* instead of overwriting with 'general'
    task = ShoppingTask(task_id="T-TON", raw_query="OMRON", category="tonometer")
    offer = NormalizedOffer(
        offer_id="o1",
        task_id="T-TON",
        channel="amazon_de",
        title="OMRON X7 Smart",
        url="https://amazon.de/dp/B001",
        price_raw=80.0,
        currency="EUR",
        condition=ConditionGrader.grade("New"),
        landed_cost=LandedCostResult(route_country="DE", item_price_raw=80.0, currency="EUR", base_landed_uah=3600.0, realistic_landed_uah=3600.0),
        specs=dict(ev_s),
    )
    DomainSpecScorer.score_offer(offer, task)
    assert offer.specs["expert_tier"] == "S"
    assert offer.quality_score == 94.0


def test_category_guards_for_tonometer_router_and_must_include() -> None:
    assert matches_positive_category_guard("Тонометр OMRON M7 Intelli IT", "tonometer") is True
    assert matches_positive_category_guard("Смарт-годинник Apple Watch", "tonometer") is False
    assert matches_positive_category_guard("Маршрутизатор ASUS TUF-AX4200", "wifi_router") is True
    assert matches_positive_category_guard("Набір викруток Xiaomi", "wifi_router") is False
    assert matches_positive_category_guard("Тонометр OMRON M7 Intelli IT", "tonometer", must_include_any=["m7", "x7", "7361"]) is True
    assert matches_positive_category_guard("Тонометр OMRON M2 Basic", "tonometer", must_include_any=["m7", "x7", "7361"]) is False


@pytest.mark.asyncio
async def test_relay_ingest_skip_ai_declarative_tiers_and_unverified_sku_badge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OMNI_SKIP_LOCAL_AI", "1")
    bundle = {
        "tasks": [
            {
                "task_id": "T-DECL",
                "raw_query": "Тонометр OMRON M7 Intelli IT",
                "category": "tonometer",
                "channels": ["prom", "aliexpress"],
                "must_include_any": ["m7", "x7", "z2 mini"],
                "expert_tiers": {
                    "S": [{"name": "OMRON M7 Intelli IT", "pattern": r"\bm7\b", "score": 95.0, "summary_uk": "Флагман"}]
                },
                "tier_summary_uk": "🏆 S-клас: OMRON M7",
                "offers": [
                    {
                        "offer_id": "prom_1",
                        "channel": "prom",
                        "title": "Тонометр OMRON M7 Intelli IT",
                        "url": "https://prom.ua/p111-omron.html",
                        "price_raw": 3900.0,
                        "currency": "UAH",
                        "raw_price_snippet": "3900 UAH",
                    },
                    {
                        "offer_id": "prom_wrong",
                        "channel": "prom",
                        "title": "Тонометр OMRON M2 Basic",
                        "url": "https://prom.ua/p222-omron.html",
                        "price_raw": 1400.0,
                        "currency": "UAH",
                        "raw_price_snippet": "1400 UAH",
                    },
                    {
                        "offer_id": "ali_unverified",
                        "channel": "aliexpress",
                        "title": "Тонометр OMRON M7 з Китаю",
                        "url": "https://www.aliexpress.com/item/10050099.html",
                        "price_raw": 85.0,
                        "currency": "USD",
                        "raw_price_snippet": "85 USD",
                    },
                ],
                "manual_links": [],
            }
        ]
    }
    res = await ingest_relay_bundle(bundle, db_path=tmp_path / "hub.db", reports_dir=tmp_path / "reports", skip_local_ai=False)
    assert len(res) == 1
    ranked = res[0]["ranked_offers"]
    ids = {o["offer_id"] for o in ranked}
    assert "prom_1" in ids
    assert "prom_wrong" not in ids
    prom_o = next(o for o in ranked if o["offer_id"] == "prom_1")
    assert prom_o["specs"]["expert_tier"] == "S"
    assert prom_o["specs"]["expert_score"] == 95.0

    ali_o = next(o for o in ranked if o["offer_id"] == "ali_unverified")
    assert ali_o["specs"]["sku_unverified_from_price"] is True
    card_html = TelegramRelayDaemon._format_offer_line_html(1, ali_o, median_uah=3900.0)
    assert "⚠️ ціна «від»" in card_html


# ---------------------------------------------------------------------------
# Sprint 21: Lean Telegram UX, Funnel Diagnostics & saved_pages/ Import
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_funnel_diagnostics_callbacks_and_catalog_opt_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log_path = tmp_path / "logs" / "pipeline_runs.jsonl"
    tr = FunnelTracker("T-UX", "Тонометр OMRON M7")
    tr.record_stage("prom", "raw", 12)
    tr.record_stage("prom", "final_ranked", 4)
    tr.record_stage("olx", "raw", 5)
    tr.record_stage("olx", "final_ranked", 0)
    tr.record_drop("olx", "hard_exclude", "Манжета OMRON HEM-FL31")
    append_pipeline_trace(tr.build_trace(), log_path=log_path)

    summary_html = format_channel_funnel_summary_html(
        "T-UX",
        configured_channels=["prom", "olx", "hotline"],
        ranked_offers=[{"channel": "prom", "specs": {"chrome_profile_locked_fallback": True}}],
        manual_links=[{"channel": "hotline", "reason_status": "SPA_UNHYDRATED_EMPTY"}],
        log_path=log_path,
    )
    assert "📡 <b>Воронка:</b>" in summary_html
    assert "Prom <code>12→4</code>" in summary_html
    assert "OLX <code>5→0 (фільтр)</code>" in summary_html
    assert "Hotline <code>0 (SPA порожній)</code>" in summary_html
    assert "Вікно Chrome Hub відкрите" in summary_html

    drops_html = format_dropped_offers_html("T-UX", "Тонометр OMRON M7", log_path=log_path)
    assert "аксесуар / стоп-слово" in drops_html
    assert "Манжета OMRON HEM-FL31" in drops_html

    # Test TelegramRelayDaemon callbacks: drops:, import_saved:, _build_task_more_buttons, CATALOG_REPORT opt-in
    tasks_file = tmp_path / "relay_tasks.json"
    tasks_file.write_text(
        json.dumps({"manifest_version": "1.0", "tasks": [{"task_id": "T-UX", "raw_query": "Тонометр OMRON M7", "channels": ["prom", "ceneo_pl"]}]}),
        encoding="utf-8",
    )
    saved_dir = tmp_path / "saved_pages"
    saved_dir.mkdir()
    out_dir = tmp_path / "output"
    out_dir.mkdir()
    (out_dir / "CATALOG_REPORT.html").write_text("<html>legacy</html>", encoding="utf-8")

    sent_msgs: list[dict[str, Any]] = []
    sent_docs: list[Any] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/sendMessage"):
            sent_msgs.append(json.loads(req.content.decode("utf-8")))
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 100}})
        if req.url.path.endswith("/sendDocument"):
            sent_docs.append(req.url.path)
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 101}})
        return httpx.Response(200, json={"ok": True, "result": True})

    noop_harvester = tmp_path / "noop_h.py"
    noop_harvester.write_text("import sys; sys.exit(0)\n", encoding="utf-8")

    daemon = TelegramRelayDaemon(
        bot_token="123:ABC",
        allowed_chat_ids={42},
        tasks_path=tasks_file,
        harvester_script=noop_harvester,
        output_dir=out_dir,
        db_path=tmp_path / "hub.db",
        use_chrome=False,
        run_ingest=False,
        transport=httpx.MockTransport(handler),
    )

    bundle_stub = {"task_id": "T-UX", "task": {"task_id": "T-UX", "raw_query": "Тонометр OMRON M7", "channels": ["prom", "ceneo_pl"]}, "ranked_offers": []}
    assert len(daemon._build_task_card_buttons(bundle_stub)["inline_keyboard"]) <= 5
    more_cbs = [b["callback_data"] for row in daemon._build_task_more_buttons(bundle_stub)["inline_keyboard"] for b in row]
    assert "drops:T-UX" in more_cbs
    assert "import_saved:T-UX" in more_cbs
    assert "harvest_ch:ceneo_pl:T-UX" in more_cbs

    await daemon.handle_callback(42, "cb1", "drops:T-UX")
    assert any("Манжета OMRON HEM-FL31" in m["text"] for m in sent_msgs)

    # Empty saved_pages -> helpful instructions
    await daemon.handle_callback(42, "cb2", "import_saved:T-UX")
    assert any("saved_pages" in m["text"] for m in sent_msgs)

    # Populated saved_pages -> runs actual harvester --parse-saved and imports offer
    (saved_dir / "prom_m7.html").write_text(
        '<html><body><!-- prom.ua --><div data-qaid="product_block"><a data-qaid="product_link" href="https://prom.ua/p9911-omron.html"><span data-qaid="product_name">Тонометр OMRON M7</span></a><span data-qaid="product_price">3850 ₴</span></div></body></html>',
        encoding="utf-8",
    )
    daemon.harvester_script = RELAY_SCRIPT_PATH
    await daemon.handle_callback(42, "cb3", "import_saved:T-UX")
    assert any("Імпортовано <code>1</code>" in m["text"] for m in sent_msgs)

    # CATALOG_REPORT.html is NOT sent when OMNI_SEND_CATALOG_HTML is unset/0
    monkeypatch.delenv("OMNI_SEND_CATALOG_HTML", raising=False)
    daemon.harvester_script = noop_harvester
    await daemon._run_harvest_background(42, filter_task_id="T-UX", fast_scout=True)
    assert sent_docs == []


# ---------------------------------------------------------------------------
# Sprint 22: Tasks & Launcher Config Verification
# ---------------------------------------------------------------------------

def test_tasks_manifest_omron_asus_and_bat_crlf() -> None:
    manifest = json.loads((REPO_ROOT / "local_relay" / "relay_tasks.json").read_text(encoding="utf-8"))
    by_id = {t["task_id"]: t for t in manifest["tasks"]}

    tonom = by_id["TASK-TONOM-007"]
    assert tonom["category"] == "tonometer"
    assert "aliexpress" not in tonom["channels"]
    assert "olx" in tonom["channels"] and "hotline" in tonom["channels"]
    assert "X7 Smart" in tonom["canonical_mpns"]
    assert tonom["min_price_uah"] == 2200.0
    assert "m7" in tonom["must_include_any"]
    assert "S" in tonom["expert_tiers"]

    assert "TASK-MESH-008" not in by_id
    asus = by_id["TASK-ROUTER-ASUS"]
    assert asus["category"] == "wifi_router"
    assert "RT-AX86U Pro" in asus["canonical_mpns"]
    assert "S" in asus["expert_tiers"] and "A" in asus["expert_tiers"]

    # Every active task must be self-contained & declarative (no Python label/tier crutches)
    assert "TASK-MIDI-SYNTH" not in by_id
    arch = json.loads((REPO_ROOT / "local_relay" / "archived_tasks.json").read_text(encoding="utf-8"))
    assert any(t.get("task_id") == "TASK-MIDI-SYNTH" for t in arch.get("archived_tasks", []))
    for tid, t in by_id.items():
        assert t.get("short_label"), f"Missing short_label on {tid}"
        assert t.get("channel_queries"), f"Missing channel_queries on {tid}"
        assert t.get("expert_tiers"), f"Missing expert_tiers on {tid}"

    # Generic _compact_task_label respects declarative short_label without product-specific regexes
    assert TelegramRelayDaemon._compact_task_label("Довга назва (з дужками): модель 1", short_label="Мій товар") == "Мій товар"
    assert TelegramRelayDaemon._compact_task_label("Джинси Levi's 501 (W32 L32): прямі") == "Джинси Levi's 501"

    bat_raw = (REPO_ROOT / "local_relay" / "START_LOCAL_HARVEST.bat").read_bytes()
    assert b"\r\n" in bat_raw and b"\n" not in bat_raw.replace(b"\r\n", b"")
    bat_txt = bat_raw.decode("utf-8")
    assert "--chrome-profile" in bat_txt
    assert "--parse-saved" in bat_txt
