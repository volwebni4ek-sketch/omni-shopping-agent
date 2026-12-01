from __future__ import annotations

import base64
import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

import httpx
import pytest

from omni_agent.core.models import (
    ChannelTrustTier,
    NormalizedOffer,
    ShoppingTask,
)
from omni_agent.core.condition_grader import ConditionGrader
from omni_agent.core.landed_cost import LandedCostEngine
from omni_agent.core.page_cleaner import CleanedProductPage, clean_product_html
from omni_agent.core.vision_judge import MultimodalVisionJudge, VisionVerdict


PROM_UA_HTML = """<!DOCTYPE html>
<html lang="uk">
<head>
  <meta charset="utf-8" />
  <title>Паяльна станція FNIRSI DWS-200 купити на Prom.ua</title>
  <meta property="og:title" content="Паяльна станція FNIRSI DWS-200 200W 100-240V" />
  <meta property="og:image" content="https://images.prom.ua/fnirsi-dws200-main.jpg" />
  <meta property="product:price:amount" content="4299" />
  <meta property="product:price:currency" content="UAH" />
  <style>.hidden-css { color: red; }</style>
  <script>window.__PROM_DATA__ = {"secret": "strip_me_script"};</script>
</head>
<body>
  <header>Prom.ua Каталог Кабінет Кошик</header>
  <nav>Головна / Електроніка / Паяльне обладнання</nav>
  <div id="cookie-banner" class="cookie-consent-wrapper">
    Ми використовуємо cookies для аналітики та реклами. Прийняти все.
  </div>
  <main>
    <h1>Паяльна станція FNIRSI DWS-200 (оригінал, 200W, EU вилка)</h1>
    <img src="/assets/icons/pixel-1x1.png" width="1" height="1" alt="" />
    <img data-src="/media/dws200-kit.webp" alt="FNIRSI DWS-200 Kit" />
    <img src="https://images.prom.ua/logo.png" alt="store logo" />
    <p>Ціна: 4 299 грн. Потужна індукційна паяльна станція з кольоровим дисплеєм.</p>
    <p>Безкоштовна доставка Нова Пошта по Україні за 1-2 дні.</p>
    <p>Широка сумісність: підходить для ремонту електроніки, живлення 100-240V AC 50/60Hz (220V EU plug).</p>
    <table>
      <tr><th>Бренд</th><td>FNIRSI</td></tr>
      <tr><th>Потужність</th><td>200 Вт</td></tr>
      <tr><th>Напруга живлення</th><td>100-240 В</td></tr>
    </table>
    <svg><circle cx="10" cy="10" r="5" />strip_me_svg</svg>
  </main>
  <footer>© 2026 Prom.ua Всі права захищені. Політика конфіденційності.</footer>
  <noscript>Увімкніть JavaScript у браузері.</noscript>
</body>
</html>
"""

AMAZON_TRAP_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <title>Amazon.com: BrewMaster Espresso Machine 110V US Plug</title>
  <meta property="og:image" content="https://m.media-amazon.com/images/I/espresso-110v.jpg" />
</head>
<body>
  <header>Amazon Deliver to New York</header>
  <div class="onetrust-pc-dark-filter cookie-banner">Accept Cookies Privacy Policy</div>
  <main>
    <h1 id="productTitle">BrewMaster Espresso Maker 110V US Plug (Seller Refurbished)</h1>
    <img src="https://m.media-amazon.com/images/I/espresso-110v.jpg" />
    <div id="priceblock">$189.99</div>
    <div>FREE delivery Thursday, Dec 10 on orders shipped by Amazon.</div>
    <dl>
      <dt>Voltage</dt><dd>110V-120V AC Only (Not for 220V)</dd>
      <dt>Plug Type</dt><dd>US Plug (Type B)</dd>
      <dt>Condition</dt><dd>Refurbished - Good</dd>
    </dl>
    <p>Includes portafilter and steam wand. Designed strictly for 110V North American outlets.</p>
  </main>
  <footer>Conditions of Use &amp; Privacy Policy</footer>
</body>
</html>
"""

ALIEXPRESS_CAMERA_TRAP_HTML = """<!DOCTYPE html>
<html>
<head>
  <meta property="og:title" content="HD Camera Lens Protector Glass for iPhone 16 Pro Max" />
  <meta property="og:image" content="https://ae01.alicdn.com/kf/cam-glass.jpg" />
</head>
<body>
  <div class="gdpr-consent-modal">Cookie settings</div>
  <h1 data-pl="product-title">Camera Protector Tempered Glass Ring for iPhone 16 Pro Max (1 pc)</h1>
  <p>US $2.49 | Choice delivery: Free shipping over US $10.</p>
  <ul>
    <li><span>Material</span><span>9H Tempered Glass</span></li>
    <li><span>Quantity:</span> 1 piece per pack</li>
    <li><span>Type:</span> Camera Lens Protector Ring</li>
  </ul>
</body>
</html>
"""

ALIEXPRESS_WELDING_PEN_HTML = """<!DOCTYPE html>
<html>
<body>
  <h1>Mini Spot Welder Welding Pen Only Replacement Handle Copper Probe</h1>
  <p>$11.50 — Shipping: $1.99 via AliExpress Standard Shipping</p>
  <p>Note: Welding pen only, spot welder battery host is NOT included! Price for 1 pc.</p>
  <p>Battery powered handheld unit requires 12V car battery when used with host.</p>
</body>
</html>
"""

PRIVACY_AND_BATTERY_HTML = """<!DOCTYPE html>
<html>
<body>
  <h1>27 inch Privacy Screen Filter Anti-Spy Protector for Monitor</h1>
  <p>€39.90 | Free delivery in Germany (Versandkostenfrei).</p>
  <p>Blocks side viewing angles > 30 degrees. Also check our battery powered LED strip (battery operated, requires 3 AA batteries, not mains powered).</p>
</body>
</html>
"""


def _make_offer(
    oid: str,
    title: str = 'Монітор 42.5" LG 43SQ700S-W 4K IPS',
    price_uah: float = 18999.0,
    image_url: str = "https://cdn.example.com/lg43.png",
) -> NormalizedOffer:
    engine = LandedCostEngine()
    return NormalizedOffer(
        offer_id=oid,
        task_id="T-S12",
        channel="prom",
        route_country="UA",
        trust_tier=ChannelTrustTier.TIER_2_ESCROW,
        title=title,
        url=f"https://prom.ua/p{oid}.html",
        image_url=image_url,
        price_raw=price_uah,
        currency="UAH",
        condition=ConditionGrader.grade(title),
        landed_cost=engine.calculate(price_uah, "UAH", "UA"),
    )


def test_clean_prom_html_strips_noise_extracts_specs_and_avoids_false_traps() -> None:
    page = clean_product_html(
        PROM_UA_HTML,
        url="https://prom.ua/p12345-fnirsi.html",
        max_desc_chars=1500,
    )
    assert isinstance(page, CleanedProductPage)
    assert "FNIRSI DWS-200" in page.title
    assert "strip_me_script" not in page.description_excerpt
    assert "strip_me_svg" not in page.description_excerpt
    assert "hidden-css" not in page.description_excerpt
    assert "Використовуємо cookies" not in page.description_excerpt.lower()
    assert "Увімкніть JavaScript" not in page.description_excerpt
    assert "Каталог Кабінет" not in page.description_excerpt

    # Specs extracted from table
    assert page.specs_kv["Бренд"] == "FNIRSI"
    assert page.specs_kv["Потужність"] == "200 Вт"
    assert page.specs_kv["Напруга живлення"] == "100-240 В"

    # Images: og:image first, relative lazy image resolved, icons/logos excluded
    assert page.image_urls[0] == "https://images.prom.ua/fnirsi-dws200-main.jpg"
    assert "https://prom.ua/media/dws200-kit.webp" in page.image_urls
    assert all("pixel-1x1" not in u and "logo.png" not in u for u in page.image_urls)

    # Price & shipping hints
    assert any("4299" in p or "4 299" in p for p in page.price_hints)
    assert any("Нова Пошта" in s for s in page.shipping_hints)

    # Universal 100-240V + "Політика конфіденційності" must NOT trigger 110V/privacy/used traps
    assert "voltage_110v_only" not in page.detected_flags
    assert "privacy_filter" not in page.detected_flags
    assert "used_or_refurbished" not in page.detected_flags
    assert page.char_count == len(page.description_excerpt)
    assert page.char_count <= 1500


def test_clean_html_detects_practical_traps_and_enforces_excerpt_cap() -> None:
    amz = clean_product_html(AMAZON_TRAP_HTML, url="https://amazon.com/dp/B0001")
    assert "voltage_110v_only" in amz.detected_flags
    assert "us_plug" in amz.detected_flags
    assert "used_or_refurbished" in amz.detected_flags
    assert amz.specs_kv["Voltage"] == "110V-120V AC Only (Not for 220V)"
    assert amz.specs_kv["Plug Type"] == "US Plug (Type B)"
    assert any("$189.99" in p for p in amz.price_hints)
    assert any("FREE delivery" in s for s in amz.shipping_hints)
    assert "Accept Cookies" not in amz.description_excerpt

    cam = clean_product_html(ALIEXPRESS_CAMERA_TRAP_HTML, url="https://aliexpress.com/item/1.html")
    assert "camera_lens_only" in cam.detected_flags
    assert "single_item_pack" in cam.detected_flags
    assert cam.specs_kv["Material"] == "9H Tempered Glass"
    assert cam.specs_kv["Quantity"] == "1 piece per pack"

    weld = clean_product_html(ALIEXPRESS_WELDING_PEN_HTML, url="https://aliexpress.com/item/2.html")
    assert "accessory_or_part_only" in weld.detected_flags
    assert "single_item_pack" in weld.detected_flags
    assert "battery_powered_not_mains" in weld.detected_flags

    priv = clean_product_html(PRIVACY_AND_BATTERY_HTML, url="https://amazon.de/dp/B999", max_desc_chars=80)
    assert "privacy_filter" in priv.detected_flags
    assert "battery_powered_not_mains" in priv.detected_flags
    assert priv.char_count == len(priv.description_excerpt)
    assert priv.char_count <= 80


@pytest.mark.asyncio
async def test_vision_judge_sends_base64_image_caches_disk_and_sqlite(tmp_path: Path) -> None:
    png_bytes = b"\x89PNG\r\n\x1a\nfake_png_payload_12345"
    expected_b64 = base64.b64encode(png_bytes).decode("ascii")

    image_calls = 0
    ollama_calls = 0
    captured_payloads: list[dict[str, Any]] = []

    def image_handler(request: httpx.Request) -> httpx.Response:
        nonlocal image_calls
        image_calls += 1
        return httpx.Response(200, content=png_bytes, headers={"Content-Type": "image/png"})

    def ollama_handler(request: httpx.Request) -> httpx.Response:
        nonlocal ollama_calls
        ollama_calls += 1
        assert request.url.path == "/api/chat"
        body = json.loads(request.content.decode("utf-8"))
        captured_payloads.append(body)
        return httpx.Response(
            200,
            json={
                "message": {
                    "role": "assistant",
                    "content": json.dumps(
                        {
                            "visual_match_prob": 0.92,
                            "spec_match_prob": 0.88,
                            "final_prob": 0.90,
                            "hidden_traps": [],
                            "verdict_uk": "Товар візуально та за характеристиками відповідає запиту.",
                            "needs_human_check": False,
                        }
                    ),
                }
            },
        )

    db_path = tmp_path / "vision_test.db"
    img_dir = tmp_path / "product_images"
    judge = MultimodalVisionJudge(
        base_url="http://127.0.0.1:11434",
        model_name="gemma4:e4b",
        db_path=db_path,
        image_cache_dir=img_dir,
        ollama_transport=httpx.MockTransport(ollama_handler),
        image_transport=httpx.MockTransport(image_handler),
    )

    task = ShoppingTask(task_id="T-S12", raw_query='Монітор 43" LG 43SQ700S-W 4K IPS')
    offer = _make_offer("off_1", image_url="https://cdn.example.com/lg43.png")
    cleaned = clean_product_html(PROM_UA_HTML, url=offer.url)

    v1 = await judge.judge_offer(task, offer, cleaned_page=cleaned)
    assert isinstance(v1, VisionVerdict)
    assert v1.offer_id == "off_1"
    assert v1.visual_match_prob == 0.92
    assert v1.spec_match_prob == 0.88
    assert v1.final_prob == 0.90
    assert v1.used_image is True
    assert v1.needs_human_check is False
    assert v1.model_name == "gemma4:e4b"
    assert ollama_calls == 1
    assert image_calls == 1

    # Verify Ollama /api/chat payload parameters and base64 image
    sent = captured_payloads[0]
    assert sent["model"] == "gemma4:e4b"
    assert sent["format"] == "json"
    assert sent["keep_alive"] == "2m"
    assert sent["options"] == {"num_thread": 6, "temperature": 0.1}
    assert sent["messages"][0]["images"] == [expected_b64]

    # Verify SHA-1 disk cache file exists
    sha1_name = hashlib.sha1(offer.image_url.encode("utf-8")).hexdigest() + ".img"
    assert (img_dir / sha1_name).exists()

    # Verify SQLite vision_verdicts cache hit avoids 2nd Ollama & image call
    v2 = await judge.judge_offer(task, offer, cleaned_page=cleaned)
    assert v2 == v1
    assert ollama_calls == 1
    assert image_calls == 1

    # Force refresh hits disk image cache (still 1 HTTP image call) and calls Ollama again
    v3 = await judge.judge_offer(task, offer, cleaned_page=cleaned, force_refresh=True)
    assert v3.used_image is True
    assert ollama_calls == 2
    assert image_calls == 1

    # Confirm table exists in SQLite
    with sqlite3.connect(db_path) as conn:
        cnt = conn.execute("SELECT COUNT(*) FROM vision_verdicts").fetchone()[0]
        assert cnt == 1


@pytest.mark.asyncio
async def test_judge_top_offers_enforces_top_n_cap_and_merges_page_flags(tmp_path: Path) -> None:
    ollama_calls = 0

    def image_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"JPEGDATA", headers={"Content-Type": "image/jpeg"})

    def ollama_handler(request: httpx.Request) -> httpx.Response:
        nonlocal ollama_calls
        ollama_calls += 1
        return httpx.Response(
            200,
            json={
                "message": {
                    "role": "assistant",
                    "content": json.dumps(
                        {
                            "visual_match_prob": 0.8,
                            "spec_match_prob": 0.85,
                            "final_prob": 0.82,
                            "hidden_traps": [],
                            "verdict_uk": "Відповідає опису.",
                            "needs_human_check": False,
                        }
                    ),
                }
            },
        )

    judge = MultimodalVisionJudge(
        db_path=tmp_path / "cap.db",
        image_cache_dir=tmp_path / "imgs",
        ollama_transport=httpx.MockTransport(ollama_handler),
        image_transport=httpx.MockTransport(image_handler),
    )

    offers = [_make_offer(f"off_{i}", image_url=f"https://cdn.example.com/{i}.jpg") for i in range(14)]
    trap_page = clean_product_html(AMAZON_TRAP_HTML, url=offers[0].url)

    verdicts = await judge.judge_top_offers(
        {"task_id": "T-CAP", "raw_query": "Espresso Maker 220V"},
        offers,
        top_n=10,
        cleaned_pages={"off_0": trap_page},
    )

    assert len(verdicts) == 10
    assert ollama_calls == 10
    assert [v.offer_id for v in verdicts] == [f"off_{i}" for i in range(10)]
    assert "voltage_110v_only" in verdicts[0].hidden_traps
    assert "us_plug" in verdicts[0].hidden_traps


@pytest.mark.asyncio
async def test_vision_judge_fail_open_when_ollama_offline_or_image_invalid(tmp_path: Path) -> None:
    # 1. Image exceeds 4 MB & Ollama offline -> fail open cleanly, do not cache offline failure
    oversized_bytes = b"x" * (5 * 1024 * 1024)
    ollama_online = False

    def image_handler(request: httpx.Request) -> httpx.Response:
        if "oversized" in str(request.url):
            return httpx.Response(200, content=oversized_bytes, headers={"Content-Type": "image/jpeg"})
        return httpx.Response(404)

    def ollama_handler(request: httpx.Request) -> httpx.Response:
        if not ollama_online:
            raise httpx.ConnectError("Connection refused", request=request)
        return httpx.Response(
            200,
            json={
                "message": {
                    "role": "assistant",
                    "content": json.dumps(
                        {
                            "visual_match_prob": 0.5,
                            "spec_match_prob": 0.75,
                            "final_prob": 0.75,
                            "hidden_traps": [],
                            "verdict_uk": "Перевірено за текстом без фото.",
                            "needs_human_check": False,
                        }
                    ),
                }
            },
        )

    db_path = tmp_path / "failopen.db"
    judge = MultimodalVisionJudge(
        db_path=db_path,
        image_cache_dir=tmp_path / "imgs",
        ollama_transport=httpx.MockTransport(ollama_handler),
        image_transport=httpx.MockTransport(image_handler),
    )

    offer = _make_offer("off_fail", image_url="https://cdn.example.com/oversized.jpg")
    trap_page = clean_product_html(ALIEXPRESS_CAMERA_TRAP_HTML, url=offer.url)

    verdict_down = await judge.judge_offer(
        {"task_id": "T-FAIL", "raw_query": "iPhone 16 Pro Max"},
        offer,
        cleaned_page=trap_page,
    )
    assert verdict_down.offer_id == "off_fail"
    assert verdict_down.used_image is False
    assert verdict_down.needs_human_check is True
    assert "camera_lens_only" in verdict_down.hidden_traps
    assert "fail-open" in verdict_down.verdict_uk.lower()

    # Offline fallback must NOT be cached in SQLite
    with sqlite3.connect(db_path) as conn:
        cnt = conn.execute("SELECT COUNT(*) FROM vision_verdicts").fetchone()[0]
        assert cnt == 0

    # Once Ollama comes online, next call succeeds (still used_image=False since image > 4MB)
    ollama_online = True
    verdict_up = await judge.judge_offer(
        {"task_id": "T-FAIL", "raw_query": "iPhone 16 Pro Max"},
        offer,
        cleaned_page=trap_page,
    )
    assert verdict_up.used_image is False
    assert verdict_up.spec_match_prob == 0.75
    assert "camera_lens_only" in verdict_up.hidden_traps


def test_vision_judge_respects_env_vars(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OMNI_LOCAL_VERIFIER_URL", "http://192.168.1.50:11434/")
    monkeypatch.setenv("OMNI_VISION_MODEL", "gemma4:e4b-custom")
    judge = MultimodalVisionJudge(db_path=":memory:")
    try:
        assert judge.base_url == "http://192.168.1.50:11434"
        assert judge.model_name == "gemma4:e4b-custom"
    finally:
        judge.close()
