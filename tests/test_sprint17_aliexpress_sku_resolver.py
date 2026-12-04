from __future__ import annotations

import json

from omni_agent.core.aliexpress_sku_resolver import (
    extract_aliexpress_sku_matrix,
    resolve_aliexpress_offer_sku,
    select_best_sku_variant,
)
from omni_agent.core.condition_grader import ConditionGrader
from omni_agent.core.models import (
    ChannelTrustTier,
    LandedCostResult,
    NormalizedOffer,
    ShoppingTask,
)
from omni_agent.remote.telegram_bot_daemon import TelegramRelayDaemon


def _sample_runparams_html() -> str:
    payload = {
        "data": {
            "skuComponent": {
                "productSKUPropertyList": [
                    {
                        "skuPropertyId": 14,
                        "skuPropertyName": "Model",
                        "skuPropertyValues": [
                            {
                                "propertyValueId": 101,
                                "propertyValueDisplayName": "iPhone 16 Pro Max",
                                "skuPropertyImagePath": "//ae01.alicdn.com/kf/max.jpg",
                            },
                            {
                                "propertyValueId": 102,
                                "propertyValueDisplayName": "iPhone 16 Pro",
                                "skuPropertyImagePath": "//ae01.alicdn.com/kf/16pro.jpg",
                            },
                        ],
                    },
                    {
                        "skuPropertyId": 5,
                        "skuPropertyName": "Type",
                        "skuPropertyValues": [
                            {"propertyValueId": 201, "propertyValueDisplayName": "Camera Lens Only"},
                            {"propertyValueId": 202, "propertyValueDisplayName": "Privacy Anti-Spy"},
                            {"propertyValueId": 203, "propertyValueDisplayName": "2PCS HD Clear"},
                        ],
                    },
                ]
            },
            "priceComponent": {
                "skuPriceList": [
                    {
                        "skuIdStr": "sku_decoy_lens",
                        "skuAttr": "14:102#iPhone 16 Pro;5:201#Camera Lens Only",
                        "skuVal": {
                            "availQuantity": 99,
                            "skuActivityAmount": {"value": 120.0, "currency": "UAH", "formatedAmount": "120,00 грн."},
                        },
                    },
                    {
                        "skuIdStr": "sku_privacy",
                        "skuAttr": "14:102#iPhone 16 Pro;5:202#Privacy Anti-Spy",
                        "skuVal": {
                            "availQuantity": 50,
                            "skuActivityAmount": {"value": 390.0, "currency": "UAH", "formatedAmount": "390,00 грн."},
                        },
                    },
                    {
                        "skuIdStr": "sku_max",
                        "skuAttr": "14:101#iPhone 16 Pro Max;5:203#2PCS HD Clear",
                        "skuVal": {
                            "availQuantity": 40,
                            "skuActivityAmount": {"value": 450.0, "currency": "UAH", "formatedAmount": "450,00 грн."},
                        },
                    },
                    {
                        "skuIdStr": "sku_target_16pro",
                        "skuAttr": "14:102#iPhone 16 Pro;5:203#2PCS HD Clear",
                        "skuVal": {
                            "availQuantity": 17,
                            "skuActivityAmount": {"value": 485.5, "currency": "UAH", "formatedAmount": "485,50 грн."},
                        },
                    },
                ]
            },
        }
    }
    return f"<html><head></head><body><script>window.runParams = {json.dumps(payload)};</script></body></html>"


def test_extract_and_select_best_sku_rejects_decoys_and_picks_exact_variant() -> None:
    html = _sample_runparams_html()
    matrix = extract_aliexpress_sku_matrix(html)
    assert matrix["status"] == "OK"
    assert len(matrix["variants"]) == 4

    best = select_best_sku_variant(
        matrix["variants"],
        target_aliases=["iPhone 16 Pro"],
        hard_excludes=["Privacy", "camera lens"],
        variant_excludes=["Pro Max", "Max"],
        category="screen_protector",
    )
    assert best is not None
    assert best["sku_id"] == "sku_target_16pro"
    assert best["price_val"] == 485.5
    assert best["currency"] == "UAH"
    assert best["avail_qty"] == 17
    assert best["image_url"] == "https://ae01.alicdn.com/kf/16pro.jpg"
    assert "iPhone 16 Pro" in best["label"]
    assert "2PCS HD Clear" in best["label"]


def test_extract_sku_matrix_fails_closed_on_antibot() -> None:
    blocked_html = "<html><body><div>x5sec punish slider captcha verify you are human</div></body></html>"
    res = extract_aliexpress_sku_matrix(blocked_html)
    assert res["status"] == "ANTIBOT_BLOCKED"
    assert res["variants"] == []


def test_resolve_aliexpress_offer_sku_updates_offer_and_renders_telegram_badge() -> None:
    task = ShoppingTask(
        task_id="TASK-GLASS-IPHONE16PRO",
        raw_query="Захисне скло iPhone 16 Pro",
        category="screen_protector",
        estimated_weight_kg=0.15,
    )
    offer = NormalizedOffer(
        offer_id="ali_1005001",
        task_id=task.task_id,
        channel="aliexpress",
        route_country="UA",
        trust_tier=ChannelTrustTier.TIER_2_ESCROW,
        title="SmartDevil Tempered Glass for iPhone 16 Pro / 16 Pro Max",
        url="https://www.aliexpress.com/item/1005001.html",
        price_raw=120.0,
        currency="UAH",
        condition=ConditionGrader.grade("New"),
        landed_cost=LandedCostResult(
            route_country="UA",
            item_price_raw=120.0,
            currency="UAH",
            base_landed_uah=120.0,
            realistic_landed_uah=120.0,
        ),
        specs={"multi_sku_select_model": True, "free_shipping": True},
    )

    res = resolve_aliexpress_offer_sku(
        offer,
        task,
        target_aliases=["iPhone 16 Pro"],
        hard_excludes=["Privacy", "camera lens"],
        variant_excludes=["Pro Max", "Max"],
        html_fetcher=lambda _u: _sample_runparams_html(),
    )
    assert res["status"] == "RESOLVED"
    assert offer.price_raw == 485.5
    assert offer.currency == "UAH"
    assert offer.image_url == "https://ae01.alicdn.com/kf/16pro.jpg"
    assert offer.specs["sku_resolved"] is True
    assert offer.specs["multi_sku_select_model"] is False
    assert "iPhone 16 Pro" in offer.specs["sku_selected_label"]

    card_html = TelegramRelayDaemon._format_offer_line_html(1, offer.model_dump(mode="json"), median_uah=500.0)
    assert "🎯 <b>Опція на сайті:</b>" in card_html
    assert "iPhone 16 Pro · 2PCS HD Clear" in card_html
    assert "залишок: 17" in card_html


def test_resolve_sku_marks_out_of_stock_when_no_compatible_variant() -> None:
    oos_html = _sample_runparams_html().replace('"availQuantity": 17', '"availQuantity": 0')
    task = ShoppingTask(task_id="T1", raw_query="Захисне скло iPhone 16 Pro", category="screen_protector")
    offer = NormalizedOffer(
        offer_id="ali_oos",
        task_id="T1",
        channel="aliexpress",
        route_country="UA",
        trust_tier=ChannelTrustTier.TIER_2_ESCROW,
        title="SmartDevil Glass iPhone 16 Pro / 16 Pro Max",
        url="https://www.aliexpress.com/item/1005002.html",
        price_raw=120.0,
        currency="UAH",
        condition=ConditionGrader.grade("New"),
        landed_cost=LandedCostResult(
            route_country="UA",
            item_price_raw=120.0,
            currency="UAH",
            base_landed_uah=120.0,
            realistic_landed_uah=120.0,
        ),
    )
    res = resolve_aliexpress_offer_sku(
        offer,
        task,
        target_aliases=["iPhone 16 Pro"],
        hard_excludes=["Privacy", "camera lens"],
        variant_excludes=["Pro Max", "Max"],
        html_fetcher=lambda _u: oos_html,
    )
    assert res["status"] == "NO_COMPATIBLE_IN_STOCK_SKU"
    assert offer.specs["sku_incompatible_or_oos"] is True
    assert offer.in_stock is False
