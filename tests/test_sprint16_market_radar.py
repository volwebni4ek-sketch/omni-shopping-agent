from __future__ import annotations

import copy
from typing import Any

import httpx
import pytest

from omni_agent.core.market_radar import (
    build_market_radar_tiers,
    build_sniper_task,
    clean_model_display_name,
    fetch_web_market_context,
)


# ---------------------------------------------------------------------------
# 1. clean_model_display_name tests
# ---------------------------------------------------------------------------


def test_clean_model_display_name_strips_mouse_and_glass_seo_spam() -> None:
    mouse_ua = (
        "Бездротова ігрова мишка Zaopin Z2 Mini 4K 26000 DPI PAW3395 "
        "Superlight Tri-Mode Bluetooth для ПК Black/White/Чорна/Біла Новий 2026"
    )
    assert clean_model_display_name(mouse_ua) == "Zaopin Z2 Mini"

    mouse_en = (
        "Attack Shark X3 Wireless Gaming Mouse 26000 DPI PAW3395 "
        "Superlight 49g Black/Чорна New 2026"
    )
    assert clean_model_display_name(mouse_en) == "Attack Shark X3"

    glass_ua = "Захисне скло Spigen Glas.tR EZ Fit для iPhone 16 Pro (2 Pack)"
    assert clean_model_display_name(glass_ua) == "Spigen Glas.tR EZ Fit"

    glass_en = "Spigen Glas.tR EZ Fit Tempered Glass Screen Protector iPhone 16 Pro (2-Pack)"
    assert clean_model_display_name(glass_en) == "Spigen Glas.tR EZ Fit"


def test_clean_model_display_name_rejects_generic_canonical_and_caps_44_chars() -> None:
    raw = "Бездротова ігрова мишка Attack Shark X3 Max PAW3395 26000 DPI Black"
    assert clean_model_display_name(raw, canonical_name="PAW3395") == "Attack Shark X3 Max"
    assert clean_model_display_name(raw, canonical_name="X3MAX") == "Attack Shark X3 Max"
    assert clean_model_display_name(raw, canonical_name="prod_mouse_83921a") == "Attack Shark X3 Max"

    # Prefers clean meaningful canonical_name
    assert (
        clean_model_display_name(
            "Бездротова ігрова мишка Zaopin Z2 Mini 26000 DPI Чорна",
            canonical_name="Zaopin Z2 Mini",
        )
        == "Zaopin Z2 Mini"
    )

    # Enforces <= 44 chars even on very long non-spam titles
    long_title = "Custom Enthusiast Magnesium Edition Ultra Precision Flagship Series Alpha Beta Gamma"
    cleaned = clean_model_display_name(long_title)
    assert 0 < len(cleaned) <= 44

    # Non-empty fallback when title consists only of generic words
    fallback = clean_model_display_name("Захисне скло для iPhone 16 Pro 100D Чорне")
    assert 0 < len(fallback) <= 44


# ---------------------------------------------------------------------------
# 2. fetch_web_market_context tests
# ---------------------------------------------------------------------------


def test_fetch_web_market_context_extracts_clean_snippets_with_mock_client() -> None:
    long_body = (
        "Comprehensive review confirms Zaopin Z2 Mini is the best small wireless mouse "
        "with solid build quality, reliable Tri-Mode connection, and great value for money "
        "compared to pricier magnesium mice on Reddit."
    )
    ddg_html = f"""
    <html><body>
      <div class="result">
        <a class="result__a" href="https://example.com/1">Zaopin Z2 Mini Review</a>
        <a class="result__snippet">{long_body}</a>
      </div>
      <div class="result">
        <a class="result__a" href="https://example.com/2">Reddit MouseReview</a>
        <div class="result__snippet">Recommended top pick &amp; great QC overall.</div>
      </div>
      <div class="result">
        <a class="result__a" href="https://example.com/3">Duplicate Check</a>
        <div class="result__snippet">Recommended top pick &amp; great QC overall.</div>
      </div>
      <div class="result">
        <a class="result__a" href="https://example.com/4">RTINGS Lab</a>
        <div class="result__snippet">Solid sensor latency and crisp switches.</div>
      </div>
    </body></html>
    """

    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        return httpx.Response(200, text=ddg_html)

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport) as client:
        snippets = fetch_web_market_context("Zaopin Z2 Mini review", max_results=2, client=client)

    assert len(seen_urls) == 1
    assert "html.duckduckgo.com/html/" in seen_urls[0]
    assert "Zaopin+Z2+Mini+review" in seen_urls[0] or "Zaopin%20Z2%20Mini%20review" in seen_urls[0]
    assert len(snippets) == 2
    assert all(len(s) <= 160 for s in snippets)
    assert "Zaopin Z2 Mini" in snippets[0]
    assert "&amp;" not in snippets[1]


def test_fetch_web_market_context_accepts_transport_and_async_client() -> None:
    html_lite = """
    <html><body><table>
      <tr><td class="result-snippet">Spigen Glas.tR EZ Fit is best rated for ultrasonic fingerprint</td></tr>
    </table></body></html>
    """
    transport = httpx.MockTransport(lambda req: httpx.Response(200, text=html_lite))

    # Passing MockTransport directly
    res1 = fetch_web_market_context("Spigen EZ Fit", client=transport)
    assert res1 == ["Spigen Glas.tR EZ Fit is best rated for ultrasonic fingerprint"]

    # Passing AsyncClient
    async_client = httpx.AsyncClient(transport=transport)
    try:
        res2 = fetch_web_market_context("Spigen EZ Fit", client=async_client)
        assert res2 == ["Spigen Glas.tR EZ Fit is best rated for ultrasonic fingerprint"]
    finally:
        import asyncio

        asyncio.run(async_client.aclose())


@pytest.mark.parametrize(
    "status_code,body",
    [
        (403, "<html>Forbidden</html>"),
        (429, "<html>Too Many Requests</html>"),
        (202, "<html>Accepted challenge</html>"),
        (200, '<div id="anomaly-modal">Please solve CAPTCHA to continue</div>'),
        (200, '<form class="challenge-form"><div class="g-recaptcha"></div></form>'),
        (200, "<html><body>Unfortunately, bots use DuckDuckGo too. Verify you are human.</body></html>"),
        (200, '<div class="cf-turnstile"></div>'),
    ],
)
def test_fetch_web_market_context_fail_open_on_non_200_and_captcha(status_code: int, body: str) -> None:
    transport = httpx.MockTransport(lambda req: httpx.Response(status_code, text=body))
    assert fetch_web_market_context("Zaopin Z2 Mini", client=transport) == []


def test_fetch_web_market_context_fail_open_on_timeout_and_empty_query() -> None:
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    transport = httpx.MockTransport(timeout_handler)
    assert fetch_web_market_context("Zaopin Z2 Mini", client=transport) == []
    assert fetch_web_market_context("   ", client=transport) == []
    assert fetch_web_market_context("Zaopin Z2 Mini", max_results=0, client=transport) == []


# ---------------------------------------------------------------------------
# 3. build_market_radar_tiers tests
# ---------------------------------------------------------------------------


def test_build_market_radar_tiers_avoids_generic_mpn_collision_and_sorts_by_tier() -> None:
    bundle: dict[str, Any] = {
        "task": {"task_id": "TASK-MOUSE", "category": "gaming_mouse", "raw_query": "Ігрова мишка Bluetooth"},
        "canonical_products": [
            {"canonical_id": "prod_paw3395", "display_name": "PAW3395"},
        ],
        "ranked_offers": [
            # Expensive S-tier Zaopin Z2 Mini colliding on generic canonical_id "prod_paw3395"
            {
                "offer_id": "o_z2m_ali",
                "canonical_id": "prod_paw3395",
                "title": "Бездротова ігрова мишка Zaopin Z2 Mini 4K PAW3395 Bluetooth Black",
                "channel": "aliexpress",
                "landed_cost": {"realistic_landed_uah": 2450.0},
                "topsis_score": 0.81,
            },
            {
                "offer_id": "o_z2m_prom",
                "canonical_id": "prod_paw3395",
                "title": "Zaopin Z2 Mini Wireless Gaming Mouse PAW3395 Bluetooth",
                "channel": "prom",
                "landed_cost": {"realistic_landed_uah": 2990.0},
                "topsis_score": 0.72,
            },
            # Cheap B-tier Attack Shark X3 ALSO tagged with generic "prod_paw3395"
            {
                "offer_id": "o_x3_prom",
                "canonical_id": "prod_paw3395",
                "title": "Attack Shark X3 Wireless Gaming Mouse PAW3395 26000 DPI White",
                "channel": "prom",
                "landed_cost": {"realistic_landed_uah": 1650.0},
                "topsis_score": 0.85,
            },
            {
                "offer_id": "o_x3_ali",
                "canonical_id": "prod_paw3395",
                "title": "Attack Shark X3 Superlight PAW3395 Bluetooth",
                "channel": "aliexpress",
                "landed_cost": {"realistic_landed_uah": 1490.0},
                "topsis_score": 0.88,
            },
            # C-tier Bloody
            {
                "offer_id": "o_bloody",
                "canonical_id": "c_bloody_w90",
                "title": "A4Tech Bloody W90 Max Gaming Mouse",
                "channel": "rozetka",
                "landed_cost": {"realistic_landed_uah": 999.0},
                "topsis_score": 0.55,
            },
        ],
    }

    cards = build_market_radar_tiers(bundle)

    # Zaopin Z2 Mini and Attack Shark X3 must NOT collide under prod_paw3395
    assert len(cards) == 3
    assert [c["idx"] for c in cards] == [0, 1, 2]
    assert [c["clean_name"] for c in cards] == [
        "Zaopin Z2 Mini",
        "Attack Shark X3",
        "A4Tech Bloody W90 Max",
    ]
    assert cards[0]["expert_tier"] == "S"
    assert cards[1]["expert_tier"] in {"A", "B"}
    assert cards[2]["expert_tier"] == "C"
    assert cards[0]["expert_score"] > cards[1]["expert_score"] > cards[2]["expert_score"]

    # Check price stats, channel_counts, and offer sorting (landed asc)
    z2m = cards[0]
    assert z2m["min_uah"] == 2450.0
    assert z2m["median_uah"] == 2720.0
    assert z2m["offers_count"] == 2
    assert z2m["channel_counts"] == {"aliexpress": 1, "prom": 1}
    assert [o["offer_id"] for o in z2m["offers"]] == ["o_z2m_ali", "o_z2m_prom"]

    x3 = cards[1]
    assert x3["min_uah"] == 1490.0
    assert [o["offer_id"] for o in x3["offers"]] == ["o_x3_ali", "o_x3_prom"]

    required_keys = {
        "idx",
        "canonical_id",
        "display_name",
        "clean_name",
        "expert_tier",
        "expert_badge",
        "expert_score",
        "expert_summary_uk",
        "min_uah",
        "median_uah",
        "offers_count",
        "channel_counts",
        "offers",
    }
    for card in cards:
        assert required_keys.issubset(card.keys())
        assert isinstance(card["expert_score"], float)


def test_build_market_radar_tiers_web_consensus_adjustment_and_clamping() -> None:
    bundle: dict[str, Any] = {
        "task": {"category": "gaming_mouse", "raw_query": "Wireless mouse"},
        "ranked_offers": [
            {
                "offer_id": "o1",
                "canonical_id": "c_wlm",
                "title": "WLmouse Beast X PAW3950 Tri-Mode Hot-Swap",  # base 94 + 3.5 + 1.5 + 1.5 = 99 (clamped)
                "channel": "aliexpress",
                "landed_cost": {"realistic_landed_uah": 5200.0},
            },
            {
                "offer_id": "o2",
                "canonical_id": "c_x3",
                "title": "Attack Shark X3 Wireless Gaming Mouse",  # base 77.0
                "channel": "prom",
                "landed_cost": {"realistic_landed_uah": 1600.0},
            },
            {
                "offer_id": "o3",
                "canonical_id": "c_z2m",
                "title": "Zaopin Z2 Mini Wireless Mouse",  # base 93.0
                "channel": "prom",
                "landed_cost": {"realistic_landed_uah": 2500.0},
            },
        ],
    }

    base_cards = {c["clean_name"]: c for c in build_market_radar_tiers(bundle)}
    snippets = [
        "Zaopin Z2 Mini is the best small mouse, great solid value and recommended",
        "Attack Shark X3: avoid due to double click and qc issue reports",
        "WLmouse Beast X is top recommended magnesium mouse",
    ]
    enriched_cards = {c["clean_name"]: c for c in build_market_radar_tiers(bundle, web_snippets=snippets)}

    # Positive adjustment +2.0
    assert enriched_cards["Zaopin Z2 Mini"]["expert_score"] == base_cards["Zaopin Z2 Mini"]["expert_score"] + 2.0
    assert "веб-відгуки +" in enriched_cards["Zaopin Z2 Mini"]["expert_summary_uk"]

    # Warning adjustment -2.0
    assert enriched_cards["Attack Shark X3"]["expert_score"] == base_cards["Attack Shark X3"]["expert_score"] - 2.0
    assert "веб-відгуки" in enriched_cards["Attack Shark X3"]["expert_summary_uk"]

    # Clamped at <= 99.0
    wlm = next(c for name, c in enriched_cards.items() if "WLmouse" in name)
    assert wlm["expert_score"] <= 99.0

    # Empty bundle returns []
    assert build_market_radar_tiers({}) == []


# ---------------------------------------------------------------------------
# 4. build_sniper_task tests
# ---------------------------------------------------------------------------


def test_build_sniper_task_preserves_device_context_and_narrows_models_and_channels() -> None:
    base_task = {
        "task_id": "TASK-GLASS-IP16",
        "target_device_id": "DEV-PHONE-IPHONE16PRO",
        "category": "screen_protector",
        "raw_query": "Захисне скло iPhone 16 Pro: Spigen / Benks / Baseus / Hoco",
        "canonical_mpns": ["Spigen", "Benks", "Baseus", "Hoco"],
        "channels": ["rozetka", "prom", "aliexpress", "amazon_de"],
        "search_queries": [
            "Spigen iPhone 16 Pro",
            "Baseus iPhone 16 Pro",
            "Hoco iPhone 16 Pro",
        ],
        "channel_queries": {
            "rozetka": ["захисне скло Baseus iPhone 16 Pro", "захисне скло Hoco iPhone 16 Pro"],
            "amazon_de": ["Spigen iPhone 16 Pro Panzerglas"],
        },
        "exclude_keywords": ["Pro Max", "Privacy"],
    }
    original_snapshot = copy.deepcopy(base_task)

    sniper = build_sniper_task(
        base_task,
        selected_models=["Spigen Glas.tR EZ Fit", "Benks"],
        selected_channels=["rozetka", "aliexpress"],
    )

    # Does not mutate base_task
    assert base_task == original_snapshot

    assert sniper["harvest_phase"] == "sniper_deep"
    assert sniper["channels"] == ["rozetka", "aliexpress"]
    assert sniper["canonical_mpns"] == ["Spigen Glas.tR EZ Fit", "Benks"]

    # Unselected models & unselected channels must be completely absent
    assert set(sniper["channel_queries"].keys()) == {"rozetka", "aliexpress"}
    all_queries_text = " ".join(
        sniper["search_queries"]
        + sniper["channel_queries"]["rozetka"]
        + sniper["channel_queries"]["aliexpress"]
    )
    assert "Baseus" not in all_queries_text
    assert "Hoco" not in all_queries_text

    # Preserves iPhone 16 Pro device context across all focused queries
    for q in sniper["search_queries"]:
        assert "iPhone 16 Pro" in q
    for q in sniper["channel_queries"]["rozetka"]:
        assert "iPhone 16 Pro" in q
        assert "захисне скло" in q.lower()
    for q in sniper["channel_queries"]["aliexpress"]:
        assert "iPhone 16 Pro" in q
        assert "tempered glass" in q.lower()

    assert sniper["exclude_keywords"] == ["Pro Max", "Privacy"]


def test_build_sniper_task_pixel10_and_empty_channels_fallback() -> None:
    base_task = {
        "task_id": "TASK-GLASS-PIXEL10PRO",
        "target_device_id": "DEV-PHONE-PIXEL10PRO",
        "category": "screen_protector",
        "raw_query": "Захисне скло Google Pixel 10 Pro (6.3\" НЕ XL)",
        "channels": ["rozetka", "prom", "amazon_de"],
        "canonical_mpns": ["Nillkin", "SmartDevil", "Spigen"],
    }

    sniper = build_sniper_task(base_task, selected_models=["Spigen Glas.tR EZ Fit"], selected_channels=[])
    assert sniper["channels"] == ["rozetka", "prom", "amazon_de"]
    assert sniper["canonical_mpns"] == ["Spigen Glas.tR EZ Fit"]
    assert sniper["harvest_phase"] == "sniper_deep"
    assert any("Pixel 10 Pro" in q for q in sniper["search_queries"])
    assert any("Panzerglas" in q and "Pixel 10 Pro" in q for q in sniper["channel_queries"]["amazon_de"])


def test_clean_model_extra_variants_and_sniper_mouse_task() -> None:
    assert (
        clean_model_display_name(
            "Keychron M2 Mini Bluetooth 5.1 2.4GHz Wireless Gaming Mouse 50g Black"
        )
        == "Keychron M2 Mini"
    )
    assert clean_model_display_name("Mchose L7 Pro 8K PAW3950 Superlight 39g White") == "Mchose L7 Pro"

    # Tie-breaker sort by min_uah when expert_score is equal
    bundle = {
        "task": {"category": "screen_protector"},
        "ranked_offers": [
            {
                "offer_id": "o_torras",
                "canonical_id": "c_torras",
                "title": "TORRAS Tempered Glass iPhone 16 Pro",  # 92.0
                "channel": "amazon_de",
                "landed_cost": {"realistic_landed_uah": 1150.0},
            },
            {
                "offer_id": "o_spigen",
                "canonical_id": "c_spigen",
                "title": "Spigen Tempered Glass iPhone 16 Pro",  # 92.0
                "channel": "rozetka",
                "landed_cost": {"realistic_landed_uah": 890.0},
            },
        ],
    }
    cards = build_market_radar_tiers(bundle)
    assert [c["clean_name"] for c in cards] == ["Spigen", "TORRAS"]
    assert [c["min_uah"] for c in cards] == [890.0, 1150.0]

    # Gaming mouse sniper task without screen_protector context
    mouse_task = {
        "task_id": "TASK-MOUSE",
        "category": "gaming_mouse",
        "raw_query": "Ігрова мишка Bluetooth",
        "channels": ["rozetka", "prom", "aliexpress"],
        "canonical_mpns": ["Zaopin Z2 Mini", "Attack Shark X3", "Bloody W90"],
    }
    sniper = build_sniper_task(
        mouse_task,
        selected_models=["Zaopin Z2 Mini", "Mchose L7 Pro"],
        selected_channels=["aliexpress", "prom"],
    )
    assert sniper["channels"] == ["aliexpress", "prom"]
    assert sniper["canonical_mpns"] == ["Zaopin Z2 Mini", "Mchose L7 Pro"]
    assert sniper["search_queries"] == ["Zaopin Z2 Mini", "Mchose L7 Pro"]
    assert sniper["channel_queries"] == {
        "aliexpress": ["Zaopin Z2 Mini", "Mchose L7 Pro"],
        "prom": ["Zaopin Z2 Mini", "Mchose L7 Pro"],
    }
    assert sniper["harvest_phase"] == "sniper_deep"

