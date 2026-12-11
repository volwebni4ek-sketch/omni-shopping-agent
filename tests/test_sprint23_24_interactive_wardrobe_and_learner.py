"""Sprint 23 & 24 tests: Interactive Browser Hub (CAPTCHA pause), 14 Declarative EU/Temu
Marketplaces, Online PreferenceLearner, Wardrobe Size-Aware Deal Radar & Telegram Digest/Taste UX.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from omni_agent.core.deal_radar import (
    build_feedback_keyboard,
    check_size_compatibility,
    evaluate_wardrobe_deals,
    format_evening_digest_html,
    format_instant_deal_alert_html,
)
from omni_agent.core.interactive_browser import (
    detect_interactive_challenge,
    wait_for_human_challenge_resolution,
)
from omni_agent.core.preference_learner import PreferenceLearner, extract_offer_feature_tokens
from omni_agent.remote.telegram_bot_daemon import TelegramRelayDaemon
from omni_agent.storage.sqlite_store import SQLiteStore

REPO_ROOT = Path(__file__).resolve().parents[1]
HARVESTER_PATH = REPO_ROOT / "local_relay" / "omni_residential_harvester.py"


def _load_relay() -> Any:
    spec = importlib.util.spec_from_file_location("omni_relay_s2324", HARVESTER_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["omni_relay_s2324"] = mod
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# Sprint 23: Interactive Browser Hub & Human CAPTCHA Pause
# ---------------------------------------------------------------------------

def test_interactive_captcha_pause_and_auto_resume(tmp_path: Path) -> None:
    sig_path = tmp_path / "captcha_pause.json"
    paused_events: list[dict[str, Any]] = []
    resolved_events: list[dict[str, Any]] = []

    captcha_html = "<html><title>Verify you are human</title><body>Please solve cf-turnstile captcha</body></html>"
    ok_html = (
        '<html><script type="application/ld+json">'
        '{"@type":"ItemList","itemListElement":[{"@type":"Product","name":"Edwin Selvedge Jeans W32 L30",'
        '"url":"https://www.zalando.de/edwin-selvedge-123.html","offers":{"price":"79.95","priceCurrency":"EUR"}}]}'
        "</script><body>79,95 € 89,95 €</body></html>"
    )
    assert detect_interactive_challenge(captcha_html, "https://www.temu.com/search") is not None
    assert detect_interactive_challenge(ok_html, "https://www.zalando.de/herren/") is None

    snapshots = iter(
        [
            (captcha_html, "https://www.zalando.de/challenge"),
            (captcha_html, "https://www.zalando.de/challenge"),
            (ok_html, "https://www.zalando.de/herren/?q=edwin"),
        ]
    )

    def _snap() -> tuple[str, str]:
        return next(snapshots)

    res = wait_for_human_challenge_resolution(
        _snap,
        channel="zalando_de",
        url="https://www.zalando.de/herren/?q=edwin",
        timeout_sec=30.0,
        poll_interval_sec=0.01,
        pause_signal_path=sig_path,
        on_captcha_pause=paused_events.append,
        on_captcha_resolved=resolved_events.append,
        sleep_fn=lambda _s: None,
    )
    assert res.status == "OK"
    assert res.had_captcha is True
    assert "Edwin Selvedge Jeans" in res.html
    assert len(paused_events) == 1 and paused_events[0]["channel"] == "zalando_de"
    assert len(resolved_events) == 1
    assert not sig_path.exists()  # cleaned up after resolution


# ---------------------------------------------------------------------------
# Sprint 23: 14 Declarative EU/Temu Marketplaces + Universal Discount Parser
# ---------------------------------------------------------------------------

def test_declarative_marketplaces_registered_and_parse_jsonld_and_dom(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    relay = _load_relay()
    expected_channels = {
        "temu",
        "zalando_de",
        "zalando_pl",
        "zalando_lounge",
        "modivo_pl",
        "eobuwie_pl",
        "bergfreunde_de",
        "bergzeit_de",
        "answear_pl",
        "bestsecret",
        "aboutyou_de",
        "asos",
        "yoox",
        "vinted_pl",
    }
    assert expected_channels.issubset(set(relay.CHANNEL_HARVESTERS.keys()))

    # 1. JSON-LD with RRP highPrice -> computes discount_pct automatically
    bf_html = """
    <html><head><script type="application/ld+json">
    {
      "@type": "ItemList",
      "itemListElement": [
        {
          "@type": "Product",
          "name": "Patagonia Torrentshell 3L Jacket Herren M Gore-Tex",
          "url": "/patagonia-torrentshell-3l-jacket-herren/",
          "offers": {"price": "99.95", "highPrice": "200.00", "priceCurrency": "EUR"}
        }
      ]
    }
    </script></head><body>bergfreunde.de</body></html>
    """
    offs_bf, ml_bf = relay.parse_declarative_marketplace_html(
        bf_html, {"task_id": "T-J"}, "https://www.bergfreunde.de/suche/", "bergfreunde_de"
    )
    assert ml_bf is None
    assert len(offs_bf) == 1
    assert offs_bf[0]["price_raw"] == 99.95
    assert offs_bf[0]["currency"] == "EUR"
    assert offs_bf[0]["route_country"] == "DE"
    assert offs_bf[0]["specs"]["discount_pct"] == 50.0
    assert offs_bf[0]["specs"]["original_price_raw"] == 200.0

    # 2. DOM anchor + strikethrough <del> price fallback on Eobuwie.pl (PLN)
    eob_html = """
    <html><body>
      <div class="product-card">
        <a href="/p/salomon-x-ultra-4-gtx-41">Salomon X Ultra 4 GTX Vibram EU 41</a>
        <del>799,00 zł</del>
        <span>419,00 zł</span>
      </div>
    </body></html>
    """
    offs_eob, ml_eob = relay.parse_declarative_marketplace_html(
        eob_html, {"task_id": "T-S"}, "https://eobuwie.com.pl/c/meskie", "eobuwie_pl"
    )
    assert ml_eob is None
    assert len(offs_eob) == 1
    assert offs_eob[0]["currency"] == "PLN"
    assert offs_eob[0]["route_country"] == "PL"
    assert offs_eob[0]["price_raw"] == 419.0
    assert offs_eob[0]["specs"]["discount_pct"] >= 45.0

    # 3. Interactive browser routing + size_filters query param
    captured_urls: list[str] = []

    def _fake_ib(url: str, ch: str, timeout_sec: float = 180.0) -> tuple[str, str]:
        captured_urls.append(url)
        return (
            '<html><script type="application/ld+json">'
            '{"@type":"Product","name":"Edwin Made in Japan Selvedge Jeans W32 L30",'
            '"url":"https://www.zalando.de/edwin-mij-w32.html","offers":{"price":"85.00","highPrice":"170.00","priceCurrency":"EUR"}}'
            "</script></html>",
            "OK",
        )

    monkeypatch.setattr(relay, "_INTERACTIVE_BROWSER_ENABLED", True)
    monkeypatch.setattr(relay, "_fetch_via_interactive_browser", _fake_ib)
    offs_z, mls_z = relay.harvest_declarative_marketplace(
        {"task_id": "T-JEANS", "size_filters": {"zalando_de": "sizes=32x30.32x32"}},
        "Edwin Selvedge",
        "zalando_de",
    )
    assert len(offs_z) == 1
    assert mls_z == []
    assert "sizes=32x30.32x32" in captured_urls[0]

    # 4. Saved-pages auto-detection supports new channels (e.g. temu, bergfreunde_de)
    saved_dir = tmp_path / "saved"
    saved_dir.mkdir()
    (saved_dir / "bergfreunde_patagonia.html").write_text(bf_html, encoding="utf-8")
    imported = relay.parse_saved_pages_dir(saved_dir)
    assert "bergfreunde_de" in imported["channels"]
    assert len(imported["offers"]) == 1


# ---------------------------------------------------------------------------
# Sprint 24: Online PreferenceLearner + Wardrobe Deal Radar + Telegram UX
# ---------------------------------------------------------------------------

def test_preference_learner_and_size_aware_deal_radar(tmp_path: Path) -> None:
    db_path = tmp_path / "hub.db"
    store = SQLiteStore(db_path)
    try:
        learner = PreferenceLearner(store)
        toks = extract_offer_feature_tokens(
            title="Edwin Made in Japan Selvedge Straight Jeans Indigo W32 L30",
            brand="Edwin",
            channel="zalando_de",
        )
        assert "mat:selvedge" in toks
        assert "fit:straight" in toks
        assert "col:indigo_navy" in toks
        assert "brand:edwin" in toks

        # Train with 2 likes on Selvedge/Straight and 2 dislikes on Slim/Distressed + price ceiling
        for i in range(2):
            learner.record_feedback(
                offer_id=f"like_{i}",
                action="like",
                task_id="TASK-WARDROBE-JEANS",
                category="wardrobe_jeans",
                channel="zalando_de",
                title="Edwin Made in Japan Selvedge Straight Indigo Jeans",
                brand="Edwin",
                price_uah=3400.0,
            )
            learner.record_feedback(
                offer_id=f"dis_{i}",
                action="dislike_style",
                task_id="TASK-WARDROBE-JEANS",
                category="wardrobe_jeans",
                channel="asos",
                title="Generic Slim Fit Ripped Distressed Neon Jeans",
                brand="BadBrand",
                price_uah=2900.0,
            )

        good_score = learner.score_offer(
            {
                "offer_id": "new_edwin",
                "title": "Edwin Selvedge Regular Straight Jeans Indigo W32 L30",
                "channel": "zalando_de",
                "landed_cost": {"realistic_landed_uah": 3300.0},
                "specs": {"expert_brand": "Edwin"},
            },
            category="wardrobe_jeans",
        )
        bad_score = learner.score_offer(
            {
                "offer_id": "dis_0",
                "title": "BadBrand Slim Fit Ripped Distressed Jeans",
                "channel": "asos",
                "landed_cost": {"realistic_landed_uah": 2500.0},
                "specs": {"expert_brand": "BadBrand"},
            },
            category="wardrobe_jeans",
        )
        assert good_score["preference_delta"] > 2.5
        assert bad_score["preference_delta"] < -2.5
        assert bad_score["dismissed_by_user"] is True

        taste_txt = learner.summarize_taste_profile_uk()
        assert "Selvedge" in taste_txt

        # Size compatibility checks
        jeans_task = {
            "task_id": "TASK-WARDROBE-JEANS",
            "short_label": "Джинси W32 L30–32",
            "category": "wardrobe_jeans",
            "deal_radar": True,
            "size_spec": {"allowed_waists": [32], "allowed_lengths": [30, 32]},
        }
        assert check_size_compatibility({"title": "Levi's 501 W32 L30"}, jeans_task)[0] is True
        assert check_size_compatibility({"title": "Levi's 501 32x32"}, jeans_task)[0] is True
        assert check_size_compatibility({"title": "Levi's 501 W36 L34"}, jeans_task)[0] is False

        shoes_task = {
            "task_id": "TASK-WARDROBE-SHOES",
            "short_label": "Взуття 26–26.5см",
            "category": "wardrobe_shoes",
            "deal_radar": True,
            "size_spec": {"allowed_eu_sizes": [40.5, 41.0, 41.5]},
        }
        assert check_size_compatibility({"title": "Salomon X Ultra GTX EU 41"}, shoes_task)[0] is True
        assert check_size_compatibility({"title": "Salomon X Ultra GTX EU 45"}, shoes_task)[0] is False

        # Deal Radar: >=45% super-deal alert + Top-5 evening digest
        bundles = [
            {
                "task_id": "TASK-WARDROBE-JEANS",
                "task": jeans_task,
                "ranked_offers": [
                    {
                        "offer_id": "deal_super_edwin",
                        "title": "Edwin Made in Japan Selvedge Straight Jeans Indigo W32 L30",
                        "channel": "zalando_de",
                        "url": "https://www.zalando.de/edwin-mij.html",
                        "price_raw": 75.0,
                        "currency": "EUR",
                        "landed_cost": {"realistic_landed_uah": 3550.0},
                        "specs": {"expert_score": 96.0, "expert_badge": "🏆 S-клас", "expert_brand": "Edwin", "discount_pct": 52.0},
                    },
                    {
                        "offer_id": "deal_wrong_size",
                        "title": "Edwin Selvedge Jeans W38 L34",
                        "channel": "zalando_de",
                        "url": "https://www.zalando.de/edwin-w38.html",
                        "price_raw": 50.0,
                        "currency": "EUR",
                        "landed_cost": {"realistic_landed_uah": 2400.0},
                        "specs": {"expert_score": 96.0, "discount_pct": 65.0},
                    },
                ],
            }
        ]
        radar = evaluate_wardrobe_deals(bundles, store, instant_discount_min=45.0, top_n=5)
        assert len(radar["instant_super_deals"]) == 1
        assert radar["instant_super_deals"][0]["offer_id"] == "deal_super_edwin"
        assert len(radar["evening_digest_top"]) == 1

        # Alert deduplication
        ak = radar["instant_super_deals"][0]["alert_key"]
        store.mark_deal_alert_sent(alert_key=ak, offer_id="deal_super_edwin", task_id="TASK-WARDROBE-JEANS", discount_pct=52.0, landed_uah=3550.0)
        radar2 = evaluate_wardrobe_deals(bundles, store, instant_discount_min=45.0, top_n=5)
        assert radar2["instant_super_deals"] == []

        # HTML & Feedback keyboard formatting
        alert_html = format_instant_deal_alert_html(radar["instant_super_deals"][0])
        assert "-52%" in alert_html and "Edwin" in alert_html
        digest_html = format_evening_digest_html(radar["evening_digest_top"])
        assert "Вечірній дайджест" in digest_html
        kb = build_feedback_keyboard("deal_super_edwin", "TASK-WARDROBE-JEANS")
        cbs = [b["callback_data"] for row in kb["inline_keyboard"] for b in row]
        assert any(c.startswith("fb:like:") for c in cbs)
        assert any(c.startswith("fb:dislike_style:") for c in cbs)
    finally:
        store.close()


@pytest.mark.asyncio
async def test_telegram_feedback_callbacks_and_taste_digest_commands(tmp_path: Path) -> None:
    db_path = tmp_path / "tg.db"
    tasks_path = tmp_path / "relay_tasks.json"
    tasks_path.write_text(
        json.dumps(
            {
                "manifest_version": "1.0",
                "tasks": [
                    {
                        "task_id": "TASK-WARDROBE-JEANS",
                        "short_label": "Джинси W32 L30–32",
                        "raw_query": "Джинси W32 L30",
                        "category": "wardrobe_jeans",
                        "deal_radar": True,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    daemon = TelegramRelayDaemon(
        bot_token="123:test",
        allowed_chat_ids={99},
        tasks_path=tasks_path,
        db_path=db_path,
    )
    sent: list[dict[str, Any]] = []
    acks: list[str] = []

    async def _fake_send(chat_id: int, text: str, **kw: Any) -> dict[str, Any]:
        sent.append({"chat_id": chat_id, "text": text, **kw})
        return {"ok": True}

    async def _fake_ack(cb_id: str, text: str = "", **_kw: Any) -> dict[str, Any]:
        acks.append(text)
        return {"ok": True}

    daemon.send_message = _fake_send  # type: ignore[method-assign]
    daemon.answer_callback = _fake_ack  # type: ignore[method-assign]

    # Seed an offer in SQLite offers_current
    store = SQLiteStore(db_path)
    try:
        store._conn.execute(
            """
            INSERT INTO offers_current (
                offer_id, task_id, canonical_id, channel, route_country, store_name, trust_tier,
                title, url, price_raw, currency, base_landed_uah, realistic_landed_uah,
                condition_code, quality_score, effective_quality_score, channel_score,
                topsis_score, deal_badge, verification_status, offer_json
            ) VALUES (?, ?, '', ?, 'DE', 'Zalando', 1, ?, ?, 80.0, 'EUR', 3600.0, 3600.0,
                      'brand_new', 95.0, 95.0, 90.0, 92.0, 'VERIFIED_JACKPOT', 'VERIFIED', ?)
            """,
            (
                "z_edwin_1",
                "TASK-WARDROBE-JEANS",
                "zalando_de",
                "Edwin Made in Japan Selvedge Straight Jeans W32 L30",
                "https://www.zalando.de/edwin-1.html",
                json.dumps({"landed_cost": {"realistic_landed_uah": 3600.0}, "specs": {"expert_brand": "Edwin"}}),
            ),
        )
        store._conn.commit()
    finally:
        store.close()

    # 1. Tap 🔥 Цікаво callback
    await daemon.handle_callback(99, "cb1", "fb:like:z_edwin_1")
    assert any("Запам'ятав" in a for a in acks)

    # 2. Run /taste -> shows Selvedge / Edwin learned
    await daemon.handle_command(99, "/taste")
    assert any("Selvedge" in m["text"] or "Edwin" in m["text"] for m in sent)

    # 3. Run /digest -> renders digest gracefully
    await daemon.handle_command(99, "/digest")
    assert any("Вечірній дайджест" in m["text"] for m in sent)

    # 4. Tap fb_reset -> clears learned profile
    await daemon.handle_callback(99, "cb2", "fb_reset")
    assert any("очищено" in m["text"] for m in sent)


def test_wardrobe_tasks_and_cdp_launcher_config() -> None:
    manifest = json.loads((REPO_ROOT / "local_relay" / "relay_tasks.json").read_text(encoding="utf-8"))
    by_id = {t["task_id"]: t for t in manifest["tasks"]}

    # Paused tasks removed cleanly
    for removed in ("TASK-SMARTHOME-003", "TASK-AI-PC-002", "TASK-CUTTERS-011", "TASK-MESH-008", "TASK-MIDI-SYNTH"):
        assert removed not in by_id

    # 3 wardrobe tasks configured with exact sizes & declarative tiers
    for w_id in ("TASK-WARDROBE-JEANS", "TASK-WARDROBE-JACKET", "TASK-WARDROBE-SHOES"):
        t = by_id[w_id]
        assert t["deal_radar"] is True
        assert t.get("size_spec")
        assert t.get("short_label")
        assert t.get("expert_tiers") and "S" in t["expert_tiers"]
        assert len(t.get("channels") or []) >= 10

    assert by_id["TASK-WARDROBE-JEANS"]["size_spec"]["allowed_waists"] == [32]
    assert by_id["TASK-WARDROBE-JACKET"]["size_spec"]["allowed_letter_sizes"] == ["M", "S"]
    assert 41.0 in by_id["TASK-WARDROBE-SHOES"]["size_spec"]["allowed_eu_sizes"]

    # OPEN_OMNI_CHROME.bat preserves CRLF and enables CDP :9222
    bat_raw = (REPO_ROOT / "local_relay" / "OPEN_OMNI_CHROME.bat").read_bytes()
    assert b"\r\n" in bat_raw and b"\n" not in bat_raw.replace(b"\r\n", b"")
    bat_txt = bat_raw.decode("utf-8")
    assert "--remote-debugging-port=9222" in bat_txt
    assert "temu.com" in bat_txt and "zalando.de" in bat_txt and "bergfreunde.de" in bat_txt


def test_channel_timeout_is_isolated_and_does_not_crash_harvest(monkeypatch: pytest.MonkeyPatch) -> None:
    relay = _load_relay()
    monkeypatch.setattr(relay, "_INTERACTIVE_BROWSER_ENABLED", False)

    ok_html = (
        '<html><script type="application/ld+json">'
        '{"@type":"Product","name":"Edwin Selvedge Straight Jeans W32 L30",'
        '"url":"https://www.bergfreunde.de/edwin-jeans-w32/","offers":{"price":"79.00","priceCurrency":"EUR"}}'
        "</script></html>"
    )

    def _fake_http(url: str, **_kw: Any) -> tuple[int, str, str]:
        if "bestsecret.com" in url:
            raise TimeoutError("The read operation timed out")
        return 200, ok_html, url

    monkeypatch.setattr(relay, "http_get", _fake_http)

    res = relay.run_task_harvest(
        {
            "task_id": "T-ISO",
            "raw_query": "Edwin Selvedge W32",
            "channels": ["bestsecret", "bergfreunde_de"],
        },
        wide_scout=True,
        max_workers=2,
    )
    assert len(res["offers"]) == 1
    assert res["offers"][0]["channel"] == "bergfreunde_de"
    assert res["channel_summary"]["bergfreunde_de"]["status"] == "VERIFIED"
    assert res["channel_summary"]["bestsecret"]["status"] == "MANUAL_CHECK_LINK"
