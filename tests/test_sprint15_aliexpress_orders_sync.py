from __future__ import annotations

import builtins
import json
from pathlib import Path
from typing import Any

import pytest

from omni_agent.connectors.aliexpress_orders_sync import (
    AliExpressOrderItem,
    OrderSyncResult,
    fetch_aliexpress_orders_via_chrome,
    format_order_sync_html,
    match_orders_to_tasks,
    parse_aliexpress_orders_html,
    sync_aliexpress_orders,
)


def _sample_tasks() -> list[dict[str, Any]]:
    return [
        {
            "task_id": "TASK-OBD-010",
            "raw_query": "OBD2 сканер / читалка помилок для BMW F30 328i (Vgate vLinker BM+ / BMW ENET Wi-Fi / BMW ENET RJ45)",
            "canonical_mpns": ["vLinker BM+", "BMW ENET"],
            "search_queries": [
                "Vgate vLinker BM+ BMW",
                "BMW ENET WiFi adapter BimmerCode",
                "BMW ENET cable OBD2 F series",
            ],
            "exclude_keywords": [],
        },
        {
            "task_id": "TASK-SPOTW-009",
            "raw_query": "Точкова зварка 220В без АКБ ($70-$150): Glitter 801A/801B/801D, AWithZ UF20B, SUNKKO 737G",
            "canonical_mpns": ["801A", "801B", "801D", "UF20B", "737G"],
            "search_queries": [
                "AWithZ UF20B capacitor spot welder",
                "Glitter 801A spot welder",
            ],
            "exclude_keywords": ["FNIRSI", "SWM-10", "welding pen only", "circuit board"],
        },
        {
            "task_id": "TASK-GLASS-PIXEL10PRO",
            "raw_query": "Захисне скло Google Pixel 10 Pro (6.3\" НЕ XL, ультразвук): Nillkin / SmartDevil / Spigen EZ Fit",
            "canonical_mpns": ["AGL08442", "Nillkin", "SmartDevil", "Ibywind"],
            "search_queries": [
                "Nillkin Pixel 10 Pro tempered glass",
                "SmartDevil Pixel 10 Pro glass",
            ],
            "exclude_keywords": ["XL", "Pro XL", "10 Pro XL", "6.8", "camera lens", "case"],
        },
        {
            "task_id": "TASK-GLASS-IPHONE16PRO",
            "raw_query": "Захисне скло iPhone 16 Pro (6.3\" НЕ Max): Nillkin / SmartDevil / Spigen EZ Fit",
            "canonical_mpns": ["AGL07921", "Nillkin", "SmartDevil"],
            "search_queries": [
                "Nillkin iPhone 16 Pro tempered glass",
                "SmartDevil iPhone 16 Pro glass",
            ],
            "exclude_keywords": ["Pro Max", "Max", "Plus", "6.9", "camera lens", "case"],
        },
    ]


def test_embedded_json_order_extraction_and_skip_closed_during_matching() -> None:
    payload = {
        "data": {
            "orderList": [
                {
                    "orderId": "8192000111222",
                    "orderStatus": "To ship",
                    "gmtCreate": "2026-12-01 18:19:00",
                    "storeName": "Vgate Official Store",
                    "subOrderList": [
                        {
                            "productName": "Vgate vLinker BM+ Bluetooth OBD2 Diagnostic Scanner for BMW F30",
                            "payAmount": {"value": 22.49, "currency": "USD"},
                            "productDetailUrl": "//www.aliexpress.com/item/100500123456.html",
                        }
                    ],
                },
                {
                    "orderId": "8192000333444",
                    "title": "AWithZ UF20B Farad Supercapacitor Spot Welder 220V EU Plug",
                    "payAmount": "US $92.59",
                    "orderStatus": "Shipped",
                    "orderTime": "2026-12-01 17:00:00",
                    "itemUrl": "https://www.aliexpress.com/item/100500999888.html",
                    "storeName": "AWithZ Direct Store",
                },
                {
                    "orderId": "8192000555666",
                    "productName": "Nillkin Tempered Glass Screen Protector for Google Pixel 10 Pro",
                    "amount": 6.80,
                    "currency": "USD",
                    "orderStatus": "Closed",
                    "gmtCreate": "2026-11-30 10:00:00",
                },
            ]
        }
    }
    html_text = f"""
    <html>
      <head><title>My Orders - AliExpress</title></head>
      <body>
        <script>
          window.__INIT_DATA__ = {json.dumps(payload)};
        </script>
      </body>
    </html>
    """

    status, orders = parse_aliexpress_orders_html(
        html_text, "https://www.aliexpress.com/p/order/index.html"
    )
    assert status == "OK"
    assert len(orders) == 3

    assert orders[0].order_id == "8192000111222"
    assert "Vgate vLinker BM+" in orders[0].title
    assert orders[0].price_raw == pytest.approx(22.49)
    assert orders[0].currency == "USD"
    assert orders[0].order_status == "To ship"
    assert orders[0].store_name == "Vgate Official Store"
    assert orders[0].product_url == "https://www.aliexpress.com/item/100500123456.html"

    assert orders[1].order_id == "8192000333444"
    assert orders[1].price_raw == pytest.approx(92.59)
    assert orders[1].order_status == "Shipped"

    assert orders[2].order_id == "8192000555666"
    assert orders[2].order_status == "Closed"

    matches = match_orders_to_tasks(orders, _sample_tasks())
    matched_task_ids = {m.task_id for m in matches}
    assert matched_task_ids == {"TASK-OBD-010", "TASK-SPOTW-009"}
    assert all(m.order.order_id != "8192000555666" for m in matches)


def test_dom_fallback_extraction() -> None:
    html_text = """
    <html>
      <body>
        <div class="order-list">
          <div class="order-item" data-order-id="8200012345678">
            <div class="order-header">
              <span class="store-name">Vgate Flagship Store</span>
              <span class="order-date">2026-12-01</span>
              <span class="order-status">Completed</span>
            </div>
            <div class="order-body">
              <a href="https://www.aliexpress.com/item/100500777111.html">
                Vgate vLinker BM+ OBD2 Scanner BMW F30 BimmerCode
              </a>
              <span class="order-price">$22.50</span>
            </div>
          </div>
          <div class="order-item" data-order-id="8200099999999">
            <div class="order-body">
              <a href="/item/100500888222.html">LAOA Flush Wire Cutter 5 Inch</a>
              <span class="order-price">US $7.45</span>
              <span class="order-status">Cancelled</span>
            </div>
          </div>
        </div>
      </body>
    </html>
    """

    status, orders = parse_aliexpress_orders_html(
        html_text, "https://www.aliexpress.com/p/order/index.html"
    )
    assert status == "OK"
    assert len(orders) == 2

    first = orders[0]
    assert first.order_id == "8200012345678"
    assert first.title == "Vgate vLinker BM+ OBD2 Scanner BMW F30 BimmerCode"
    assert first.price_raw == pytest.approx(22.50)
    assert first.currency == "USD"
    assert first.order_status == "Completed"
    assert first.order_date == "2026-12-01"
    assert first.store_name == "Vgate Flagship Store"
    assert first.product_url == "https://www.aliexpress.com/item/100500777111.html"

    second = orders[1]
    assert second.order_id == "8200099999999"
    assert second.price_raw == pytest.approx(7.45)
    assert second.product_url == "https://www.aliexpress.com/item/100500888222.html"


def test_login_redirect_and_antibot_fail_closed() -> None:
    status_login, orders_login = parse_aliexpress_orders_html(
        "<html><body><h1>Sign in / Register</h1></body></html>",
        "https://passport.aliexpress.com/login.htm?returnUrl=https%3A%2F%2Fwww.aliexpress.com",
    )
    assert status_login == "NEEDS_LOGIN"
    assert orders_login == []

    status_wall, orders_wall = parse_aliexpress_orders_html(
        "<html><body><div>Please Sign in or Register to view orders</div></body></html>",
        "https://www.aliexpress.com/p/order/index.html",
    )
    assert status_wall == "NEEDS_LOGIN"
    assert orders_wall == []

    for antibot_html in (
        "<html><script src='https://g.alicdn.com/secdev/x5sec/x5sec.js'></script></html>",
        "<html><body><div id='_____tmd_____'>baxia punish</div></body></html>",
        "<html><body><div class='cf-turnstile'></div>validatecaptcha</body></html>",
    ):
        status_bot, orders_bot = parse_aliexpress_orders_html(
            antibot_html, "https://www.aliexpress.com/p/order/index.html"
        )
        assert status_bot == "WAITING_HUMAN"
        assert orders_bot == []


def test_match_orders_to_tasks_boosts_mpns_and_enforces_exclude_keywords() -> None:
    orders = [
        AliExpressOrderItem(
            order_id="1001",
            title="Vgate vLinker BM+ Bluetooth OBD2 Car Scanner for BMW F30",
            price_raw=22.0,
            order_status="Shipped",
        ),
        AliExpressOrderItem(
            order_id="1002",
            title="AWithZ UF20B Capacitor Spot Welder 220V EU",
            price_raw=92.59,
            order_status="To ship",
        ),
        AliExpressOrderItem(
            order_id="1003",
            title="Nillkin Tempered Glass Screen Protector for Google Pixel 10 Pro XL",
            price_raw=7.99,
            order_status="To ship",
        ),
        AliExpressOrderItem(
            order_id="1004",
            title="Nillkin Tempered Glass Screen Protector for Google Pixel 10 Pro",
            price_raw=7.99,
            order_status="To ship",
        ),
        AliExpressOrderItem(
            order_id="1005",
            title="AWithZ UF20B Capacitor Spot Welder 220V EU",
            price_raw=92.59,
            order_status="Unpaid",
        ),
    ]

    matches = match_orders_to_tasks(orders, _sample_tasks())
    by_order_id = {m.order.order_id: m for m in matches}

    assert by_order_id["1001"].task_id == "TASK-OBD-010"
    assert by_order_id["1001"].match_score >= 0.55
    assert "vLinker BM+" in by_order_id["1001"].matched_tokens

    assert by_order_id["1002"].task_id == "TASK-SPOTW-009"
    assert by_order_id["1002"].match_score >= 0.55
    assert "UF20B" in by_order_id["1002"].matched_tokens

    # Pixel 10 Pro XL MUST be rejected against non-XL TASK-GLASS-PIXEL10PRO
    assert "1003" not in by_order_id

    # Non-XL Pixel 10 Pro glass matches TASK-GLASS-PIXEL10PRO
    assert by_order_id["1004"].task_id == "TASK-GLASS-PIXEL10PRO"
    assert by_order_id["1004"].match_score >= 0.55

    # Unpaid order is skipped
    assert "1005" not in by_order_id


@pytest.mark.asyncio
async def test_sync_aliexpress_orders_logs_dedups_and_formats_html(tmp_path: Path) -> None:
    tasks_path = tmp_path / "relay_tasks.json"
    tasks_path.write_text(
        json.dumps({"manifest_version": "1.0", "tasks": _sample_tasks()}, ensure_ascii=False),
        encoding="utf-8",
    )

    purchase_log_path = tmp_path / "purchase_log.json"
    purchase_log_path.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "purchases": [
                    {
                        "purchase_id": "PUR-EXISTING-1",
                        "task_id": "TASK-EXISTING",
                        "title": "Existing Manual Purchase",
                        "channel": "prom",
                        "price_raw": 500.0,
                        "currency": "UAH",
                        "decision": "BOUGHT",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    html_override = """
    <html><body><script>
      window.runParams = {
        "orderList": [
          {
            "orderId": "8300111222333",
            "productName": "Vgate vLinker BM+ OBD2 Scanner BMW F30",
            "payAmount": "US $21.90",
            "orderStatus": "To ship",
            "gmtCreate": "2026-12-02T10:00:00Z",
            "productDetailUrl": "https://www.aliexpress.com/item/100500111222.html",
            "storeName": "Vgate Store"
          },
          {
            "orderId": "8300444555666",
            "productName": "AWithZ UF20B Spot Welder 220V EU",
            "payAmount": {"value": 89.50, "currency": "USD"},
            "orderStatus": "Shipped",
            "gmtCreate": "2026-12-02T11:00:00Z"
          },
          {
            "orderId": "8300777888999",
            "productName": "Cancelled Random Case",
            "payAmount": "US $5.00",
            "orderStatus": "Cancelled"
          }
        ]
      };
    </script></body></html>
    """

    # First run: logs 2 active orders, keeps existing entry intact, skips cancelled
    res1 = await sync_aliexpress_orders(
        tasks_path=tasks_path,
        purchase_log_path=purchase_log_path,
        profile_dir=tmp_path / "chrome_profile",
        html_override=html_override,
    )
    assert res1.status == "OK"
    assert len(res1.orders_found) == 3
    assert [o.order_id for o in res1.new_purchases_logged] == ["8300111222333", "8300444555666"]
    assert {m.task_id for m in res1.matched_tasks} == {"TASK-OBD-010", "TASK-SPOTW-009"}

    saved_log = json.loads(purchase_log_path.read_text(encoding="utf-8"))
    assert len(saved_log["purchases"]) == 3
    assert saved_log["purchases"][0]["purchase_id"] == "PUR-EXISTING-1"
    assert saved_log["purchases"][1]["offer_id"] == "ali_order_8300111222333"
    assert saved_log["purchases"][1]["task_id"] == "TASK-OBD-010"
    assert saved_log["purchases"][2]["order_id"] == "8300444555666"
    assert saved_log["purchases"][2]["task_id"] == "TASK-SPOTW-009"

    rendered_html = format_order_sync_html(res1)
    assert "Синхронізація замовлень AliExpress" in rendered_html
    assert "TASK-OBD-010" in rendered_html
    assert "TASK-SPOTW-009" in rendered_html
    assert "8300111222333" in rendered_html
    assert "21.90 USD" in rendered_html

    # Second run: deduplicates on order_id / ali_order_{order_id}, zero new logged
    res2 = await sync_aliexpress_orders(
        tasks_path=tasks_path,
        purchase_log_path=purchase_log_path,
        profile_dir=tmp_path / "chrome_profile",
        html_override=html_override,
    )
    assert res2.status == "OK"
    assert res2.new_purchases_logged == []
    saved_log_after = json.loads(purchase_log_path.read_text(encoding="utf-8"))
    assert len(saved_log_after["purchases"]) == 3


@pytest.mark.asyncio
async def test_sync_login_and_antibot_status_via_override_and_chrome_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    res_login = await sync_aliexpress_orders(
        tasks_path=tmp_path / "missing_tasks.json",
        purchase_log_path=tmp_path / "purchase_log.json",
        profile_dir=tmp_path / "chrome_profile",
        html_override="<html><body>Sign in</body></html>",
        url_override="https://passport.aliexpress.com/login.htm",
    )
    assert res_login.status == "NEEDS_LOGIN"
    assert "Chrome" in res_login.message_uk
    assert "NEEDS_LOGIN" in format_order_sync_html(res_login)

    res_bot = await sync_aliexpress_orders(
        tasks_path=tmp_path / "missing_tasks.json",
        purchase_log_path=tmp_path / "purchase_log.json",
        profile_dir=tmp_path / "chrome_profile",
        html_override="<html><body>x5sec challenge</body></html>",
    )
    assert res_bot.status == "WAITING_HUMAN"
    assert "CAPTCHA" in res_bot.message_uk
    assert "WAITING_HUMAN" in format_order_sync_html(res_bot)

    real_import = builtins.__import__

    def _fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name.startswith("playwright"):
            raise ImportError("No module named 'playwright'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _fake_import)
    chrome_status, chrome_html, chrome_msg = await fetch_aliexpress_orders_via_chrome(
        tmp_path / "chrome_profile"
    )
    assert chrome_status == "CHROME_UNAVAILABLE"
    assert chrome_html == ""
    assert "Playwright" in chrome_msg

    # Verify OrderSyncResult validation works cleanly
    err_html = format_order_sync_html(
        OrderSyncResult(status="CHROME_UNAVAILABLE", message_uk=chrome_msg)
    )
    assert "CHROME_UNAVAILABLE" in err_html
