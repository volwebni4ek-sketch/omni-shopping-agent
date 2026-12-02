from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import sys
import urllib.parse
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
RELAY_SCRIPT_PATH = REPO_ROOT / "local_relay" / "omni_residential_harvester.py"
RELAY_SHA256_PATH = REPO_ROOT / "local_relay" / "omni_residential_harvester.py.sha256"


def _load_relay_module():
    spec = importlib.util.spec_from_file_location("omni_residential_harvester", RELAY_SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["omni_residential_harvester"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_build_paginated_search_url_all_supported_channels() -> None:
    relay = _load_relay_module()

    # Page <= 1 must return base_url unchanged
    prom_base = "https://prom.ua/ua/search?search_term=LG+43UN700"
    assert relay.build_paginated_search_url("prom", prom_base, 1) == prom_base
    assert relay.build_paginated_search_url("prom", prom_base, 0) == prom_base
    assert relay.build_paginated_search_url("prom", prom_base, -2) == prom_base

    # Prom.ua query-param and ;page=N replacement
    prom_p2 = relay.build_paginated_search_url("prom", prom_base, 2)
    assert urllib.parse.parse_qs(urllib.parse.urlsplit(prom_p2).query)["page"] == ["2"]
    assert urllib.parse.parse_qs(urllib.parse.urlsplit(prom_p2).query)["search_term"] == ["LG 43UN700"]

    prom_replace = relay.build_paginated_search_url("prom", f"{prom_base}&page=1", 3)
    qs_prom_replace = urllib.parse.parse_qs(urllib.parse.urlsplit(prom_replace).query)
    assert qs_prom_replace["page"] == ["3"]
    assert prom_replace.count("page=") == 1

    prom_semi = relay.build_paginated_search_url("prom", "https://prom.ua/ua/Monitory;page=1", 2)
    assert ";page=" not in prom_semi
    assert urllib.parse.parse_qs(urllib.parse.urlsplit(prom_semi).query)["page"] == ["2"]

    # Rozetka search URL & API v6 URL
    rz_base = "https://rozetka.com.ua/ua/search/?text=Mac+Studio&seller=rozetka"
    assert relay.build_paginated_search_url("rozetka", rz_base, 1) == rz_base
    rz_p2 = relay.build_paginated_search_url("rozetka", rz_base, 2)
    assert urllib.parse.parse_qs(urllib.parse.urlsplit(rz_p2).query)["page"] == ["2"]
    rz_p3 = relay.build_paginated_search_url("rozetka", rz_p2, 3)
    assert urllib.parse.parse_qs(urllib.parse.urlsplit(rz_p3).query)["page"] == ["3"]
    assert rz_p3.count("page=") == 1

    rz_api = "https://search.rozetka.com.ua/ua/search/api/v6/?front-type=xl&country=UA&lang=ua&text=LG"
    rz_api_p2 = relay.build_paginated_search_url("rozetka", rz_api, 2)
    assert urllib.parse.parse_qs(urllib.parse.urlsplit(rz_api_p2).query)["page"] == ["2"]

    # AliExpress (/wholesale and /w/wholesale-....html)
    ali_base = "https://www.aliexpress.com/wholesale?SearchText=SLZB-06&sortType=total_tranpro_desc"
    assert relay.build_paginated_search_url("aliexpress", ali_base, 1) == ali_base
    ali_p2 = relay.build_paginated_search_url("aliexpress", ali_base, 2)
    qs_ali = urllib.parse.parse_qs(urllib.parse.urlsplit(ali_p2).query)
    assert qs_ali["page"] == ["2"]
    assert qs_ali["SearchText"] == ["SLZB-06"]
    assert qs_ali["sortType"] == ["total_tranpro_desc"]

    ali_slug_no_q = "https://www.aliexpress.com/w/wholesale-mini-pc.html"
    ali_slug_p2 = relay.build_paginated_search_url("aliexpress", ali_slug_no_q, 2)
    assert ali_slug_p2 == "https://www.aliexpress.com/w/wholesale-mini-pc.html?page=2"
    ali_slug_p3 = relay.build_paginated_search_url("aliexpress", f"{ali_slug_p2}&g=y", 3)
    qs_slug = urllib.parse.parse_qs(urllib.parse.urlsplit(ali_slug_p3).query)
    assert qs_slug["page"] == ["3"]
    assert qs_slug["g"] == ["y"]
    assert ali_slug_p3.count("page=") == 1

    # Amazon DE
    amz_base = "https://www.amazon.de/s?k=Beelink+SER8"
    assert relay.build_paginated_search_url("amazon_de", amz_base, 1) == amz_base
    amz_p2 = relay.build_paginated_search_url("amazon_de", f"{amz_base}&page=1", 2)
    qs_amz = urllib.parse.parse_qs(urllib.parse.urlsplit(amz_p2).query)
    assert qs_amz["page"] == ["2"]
    assert qs_amz["k"] == ["Beelink SER8"]
    assert amz_p2.count("page=") == 1

    # Other channels: only modify if '?' is present
    assert relay.build_paginated_search_url("hotline", "https://hotline.ua/ua/sr/?q=LG", 2) == "https://hotline.ua/ua/sr/?q=LG&page=2"
    assert relay.build_paginated_search_url("ceneo_pl", "https://www.ceneo.pl/;szukaj-LG", 2) == "https://www.ceneo.pl/;szukaj-LG"


def _prom_page_html(items: list[tuple[str, str, int]]) -> str:
    blocks = []
    for pid, title, price in items:
        blocks.append(
            f'<div data-qaid="product_block">'
            f'  <a data-qaid="product_link" href="/ua/p{pid}-item.html">'
            f'    <span data-qaid="product_name">{title}</span>'
            f'  </a>'
            f'  <span data-qaid="product_price">{price} ₴</span>'
            f'  <span data-qaid="company_name">Shop {pid}</span>'
            f'  <span data-qaid="product_presence">В наявності</span>'
            f'</div>'
        )
    return f"<html><body>{''.join(blocks)}</body></html>"


def _amz_page_html(items: list[tuple[str, str, str, str]]) -> str:
    cards = []
    for asin, href, title, price in items:
        cards.append(
            f'<div data-component-type="s-search-result" data-asin="{asin}">'
            f'  <h2><a href="{href}">{title}</a></h2>'
            f'  <span class="a-offscreen">{price}</span>'
            f'</div>'
        )
    return f"<html><body>{''.join(cards)}</body></html>"


def _ali_page_html(items: list[tuple[str, str, float]]) -> str:
    content = [
        {
            "productId": pid,
            "title": {"displayTitle": title},
            "prices": {"salePrice": {"minPrice": price, "formattedPrice": f"${price:.2f}", "currencyCode": "USD"}},
            "store": {"storeName": "Choice Store"},
            "sellingPoints": [{"tagContent": {"tagText": "Free shipping"}}],
        }
        for pid, title, price in items
    ]
    payload = json.dumps({"mods": {"itemList": {"content": content}}})
    return f"<html><body><script>window._init_data_={payload};</script></body></html>"


def test_multipage_collection_dedup_and_early_stop_empty_page(monkeypatch: pytest.MonkeyPatch) -> None:
    relay = _load_relay_module()
    task = {"task_id": "T-MULTI-1", "raw_query": "LG 43UN700"}

    # 1. Prom: 3 pages, overlapping sponsored item p1001 on page 1 and 2, unique p1003 on page 3
    prom_calls: list[str] = []

    def fake_prom_http(url: str, **_kwargs: Any) -> tuple[int, str, str]:
        prom_calls.append(url)
        page = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("page", ["1"])[0]
        if page == "1":
            return 200, _prom_page_html([("1001", "Monitor LG A", 15000), ("1002", "Monitor LG B", 16000)]), url
        if page == "2":
            return 200, _prom_page_html([("1001", "Monitor LG A", 15000), ("1003", "Monitor LG C", 17000)]), url
        # Page 3 returns only duplicate of page 1 -> yields 0 new items -> stops before page 4
        if page == "3":
            return 200, _prom_page_html([("1002", "Monitor LG B", 16000)]), url
        raise AssertionError(f"Should not fetch page {page} after 0-new-item early stop!")

    monkeypatch.setattr(relay, "http_get", fake_prom_http)

    # Default max_pages=1 fetches ONLY page 1
    offers_single, mls_single = relay.harvest_prom(task, "LG 43UN700", page_delay_sec=0)
    assert mls_single == []
    assert len(offers_single) == 2
    assert len(prom_calls) == 1

    # max_pages=5 fetches pages 1, 2, 3 and stops cleanly on page 3 (0 new items)
    prom_calls.clear()
    offers_multi, mls_multi = relay.harvest_prom(task, "LG 43UN700", max_pages=5, page_delay_sec=0)
    assert mls_multi == []
    assert len(prom_calls) == 3
    assert [o["offer_id"] for o in offers_multi] == ["prom_1001", "prom_1002", "prom_1003"]

    # 2. Amazon DE: deduplicates by offer_id even when sponsored ?ref= URL differs across pages
    amz_calls: list[str] = []

    def fake_amz_http(url: str, **_kwargs: Any) -> tuple[int, str, str]:
        amz_calls.append(url)
        page = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("page", ["1"])[0]
        if page == "1":
            return 200, _amz_page_html([("B001", "/dp/B001?ref=sr_1_1", "Beelink SER8 32GB", "499,00 €")]), url
        if page == "2":
            return 200, _amz_page_html([
                ("B001", "/dp/B001?ref=sr_2_1_sponsored", "Beelink SER8 32GB", "499,00 €"),
                ("B002", "/dp/B002?ref=sr_2_2", "Minisforum UM790 Pro", "549,00 €"),
            ]), url
        return 200, _amz_page_html([("B003", "/dp/B003?ref=sr_3_1", "GMKtec K8 Plus", "519,00 €")]), url

    monkeypatch.setattr(relay, "http_get", fake_amz_http)
    amz_offers, amz_mls = relay.harvest_amazon_de(task, "Beelink SER8", max_pages=3, page_delay_sec=0)
    assert amz_mls == []
    assert len(amz_calls) == 3
    assert [o["offer_id"] for o in amz_offers] == ["amz_de_B001", "amz_de_B002", "amz_de_B003"]

    # 3. Rozetka: multi-page collection across pages 1..2 + early stop on empty page 3
    rz_calls: list[str] = []

    def fake_rz_http(url: str, **_kwargs: Any) -> tuple[int, str, str]:
        rz_calls.append(url)
        page = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("page", ["1"])[0]
        if page == "1":
            return 200, json.dumps({
                "data": {"goods": [{"id": 101, "title": "Monitor 101", "price": 12000, "href": "https://rozetka.com.ua/ua/m101/p101/"}]}
            }), url
        if page == "2":
            return 200, json.dumps({
                "data": {"goods": [
                    {"id": 101, "title": "Monitor 101", "price": 12000, "href": "https://rozetka.com.ua/ua/m101/p101/"},
                    {"id": 102, "title": "Monitor 102", "price": 13500, "href": "https://rozetka.com.ua/ua/m102/p102/"},
                ]}
            }), url
        return 200, json.dumps({"data": {"goods": []}}), url

    monkeypatch.setattr(relay, "http_get", fake_rz_http)
    rz_offers, rz_mls = relay.harvest_rozetka(task, "Monitor", max_pages=4, page_delay_sec=0)
    assert rz_mls == []
    assert len(rz_calls) == 3
    assert [o["offer_id"] for o in rz_offers] == ["rozetka_101", "rozetka_102"]


def test_early_stop_on_antibot_preserves_page1_and_never_fetches_page3(monkeypatch: pytest.MonkeyPatch) -> None:
    relay = _load_relay_module()
    monkeypatch.setattr(relay, "_get_apify_token", lambda: "")
    task = {"task_id": "T-ANTIBOT", "raw_query": "SLZB-06"}

    # 1. AliExpress: page 1 succeeds, page 2 returns x5sec (ANTIBOT_HTTP_200) -> stop immediately, never fetch page 3
    ali_pages_fetched: list[str] = []

    def fake_ali_http(url: str, **_kwargs: Any) -> tuple[int, str, str]:
        page = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("page", ["1"])[0]
        ali_pages_fetched.append(page)
        if page == "1":
            return 200, _ali_page_html([("1005001", "SLZB-06 Coordinator", 29.5)]), url
        if page == "2":
            return 200, "<html><body><script>var x5sec = 'punish';</script></body></html>", url
        raise AssertionError("Page 3 must NEVER be fetched after page 2 anti-bot challenge!")

    monkeypatch.setattr(relay, "http_get", fake_ali_http)
    ali_offers, ali_mls = relay.harvest_aliexpress(task, "SLZB-06", max_pages=4, page_delay_sec=0)
    assert ali_pages_fetched == ["1", "2"]
    assert len(ali_offers) == 1
    assert ali_offers[0]["offer_id"] == "ali_ua_1005001"
    assert ali_mls == []

    # 2. Prom: page 1 succeeds, page 2 returns HTTP 403 -> stop immediately, never fetch page 3
    prom_pages_fetched: list[str] = []

    def fake_prom_403(url: str, **_kwargs: Any) -> tuple[int, str, str]:
        page = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("page", ["1"])[0]
        prom_pages_fetched.append(page)
        if page == "1":
            return 200, _prom_page_html([("777", "SLZB-06 PoE", 1450)]), url
        if page == "2":
            return 403, "Cloudflare cf-turnstile block", url
        raise AssertionError("Page 3 must NEVER be fetched after page 2 HTTP 403!")

    monkeypatch.setattr(relay, "http_get", fake_prom_403)
    prom_offers, prom_mls = relay.harvest_prom(task, "SLZB-06", max_pages=3, page_delay_sec=0)
    assert prom_pages_fetched == ["1", "2"]
    assert len(prom_offers) == 1
    assert prom_offers[0]["offer_id"] == "prom_777"
    assert prom_mls == []

    # 3. Page 1 fails with HTTP 403 -> stops immediately (never fetches page 2) & preserves manual_link
    p1_fail_pages: list[str] = []

    def fake_p1_403(url: str, **_kwargs: Any) -> tuple[int, str, str]:
        page = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("page", ["1"])[0]
        p1_fail_pages.append(page)
        return 403, "Access Denied", url

    monkeypatch.setattr(relay, "http_get", fake_p1_403)
    fail_offers, fail_mls = relay.harvest_amazon_de(task, "SLZB-06", max_pages=3, page_delay_sec=0)
    assert p1_fail_pages == ["1"]
    assert fail_offers == []
    assert len(fail_mls) == 1
    assert fail_mls[0]["reason_status"] == "ANTIBOT_HTTP_403"
    assert "amazon.de/s?k=" in fail_mls[0]["direct_search_url"]


def test_polite_sleep_before_page_2_and_run_task_harvest_observability(monkeypatch: pytest.MonkeyPatch) -> None:
    relay = _load_relay_module()
    sleep_calls: list[float] = []
    monkeypatch.setattr(relay.time, "sleep", lambda sec: sleep_calls.append(sec))

    def fake_prom_http(url: str, **_kwargs: Any) -> tuple[int, str, str]:
        page = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("page", ["1"])[0]
        if page == "1":
            return 200, _prom_page_html([("201", "Product Page 1", 1000)]), url
        if page == "2":
            return 200, _prom_page_html([("202", "Product Page 2", 1100)]), url
        return 200, _prom_page_html([]), url

    monkeypatch.setattr(relay, "http_get", fake_prom_http)

    # With page_delay_sec=None, polite jittered delay (1.5..3.0s for prom) runs before page 2
    res_jitter = relay.run_task_harvest(
        {"task_id": "T-OBS", "raw_query": "Product", "channels": ["prom"]},
        max_pages=2,
        page_delay_sec=None,
    )
    assert len(sleep_calls) == 1
    assert 1.5 <= sleep_calls[0] <= 3.0
    assert res_jitter["pages_requested"] == 2
    assert res_jitter["channel_summary"]["prom"]["pages_requested"] == 2
    assert res_jitter["channel_summary"]["prom"]["offers_count"] == 2

    # Per-task manifest "max_pages" override when CLI max_pages=1, and CLI > 1 precedence
    sleep_calls.clear()
    res_task_override = relay.run_task_harvest(
        {"task_id": "T-TASK-MAX", "raw_query": "Product", "channels": ["prom"], "max_pages": 99},
        max_pages=1,
        page_delay_sec=0,
    )
    assert res_task_override["pages_requested"] == 5
    assert res_task_override["channel_summary"]["prom"]["pages_requested"] == 5

    res_cli_precedence = relay.run_task_harvest(
        {"task_id": "T-CLI-WIN", "raw_query": "Product", "channels": ["prom"], "max_pages": 4},
        max_pages=2,
        page_delay_sec=0,
    )
    assert res_cli_precedence["pages_requested"] == 2
    assert res_cli_precedence["channel_summary"]["prom"]["pages_requested"] == 2


def test_cli_pages_parsing_and_clamping(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    relay = _load_relay_module()

    assert relay.parse_cli_args([]).pages == 1
    assert relay.parse_cli_args(["--pages", "0"]).pages == 1
    assert relay.parse_cli_args(["--pages", "-3"]).pages == 1
    assert relay.parse_cli_args(["--pages", "3"]).pages == 3
    assert relay.parse_cli_args(["--pages", "99"]).pages == 5

    # End-to-end main() check with --pages 99 clamped to 5
    tasks_file = tmp_path / "tasks.json"
    tasks_file.write_text(
        json.dumps({"tasks": [{"task_id": "T-CLI", "raw_query": "LG Monitor", "channels": ["prom"]}]}),
        encoding="utf-8",
    )
    out_dir = tmp_path / "out"
    saved_dir = tmp_path / "saved"
    saved_dir.mkdir()

    monkeypatch.setattr(relay, "_get_apify_token", lambda: "")
    monkeypatch.setattr(relay.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        relay,
        "http_get",
        lambda url, **_kw: (
            200,
            _prom_page_html([("901", "LG Monitor 4K", 18000)]) if "page=" not in url else _prom_page_html([]),
            url,
        ),
    )

    rc = relay.main([
        "--tasks", str(tasks_file),
        "--output-dir", str(out_dir),
        "--saved-dir", str(saved_dir),
        "--pages", "99",
    ])
    assert rc == 0
    bundle = json.loads((out_dir / "latest_relay_result.json").read_text(encoding="utf-8"))
    assert bundle["tasks"][0]["pages_requested"] == 5
    assert bundle["tasks"][0]["channel_summary"]["prom"]["pages_requested"] == 5


def test_harvester_sha256_matches_and_stdlib_only() -> None:
    expected = RELAY_SHA256_PATH.read_text(encoding="utf-8").strip().split()[0].lower()
    normalized_bytes = RELAY_SCRIPT_PATH.read_bytes().replace(b"\r\n", b"\n")
    actual = hashlib.sha256(normalized_bytes).hexdigest().lower()
    assert actual == expected, f"SHA-256 mismatch: {actual} != {expected}"

    # Verify zero third-party imports in omni_residential_harvester.py
    tree = ast.parse(RELAY_SCRIPT_PATH.read_text(encoding="utf-8"))
    stdlib_names = sys.stdlib_module_names
    imported_roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_roots.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_roots.add(node.module.split(".")[0])
    non_stdlib = sorted(m for m in imported_roots if m not in stdlib_names)
    assert non_stdlib == [], f"Third-party imports forbidden in harvester: {non_stdlib}"
