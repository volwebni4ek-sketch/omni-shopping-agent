from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx
import pytest

from omni_agent.cli import export_active_tasks_to_relay_json
from omni_agent.core.condition_grader import ConditionGrader
from omni_agent.core.funnel import StatisticalFunnelEngine
from omni_agent.core.gemini_studio_opt import OptionalGeminiReviewer
from omni_agent.core.landed_cost import LandedCostEngine
from omni_agent.core.models import (
    ChannelTrustTier,
    CustomsMode,
    NormalizedOffer,
    ShoppingTask,
    VerificationStatus,
)
from omni_agent.core.spec_scorer import DomainSpecScorer
from omni_agent.pure.landed_cost_pure import calculate_landed_cost_pure
from omni_agent.pure.rates_loader import get_live_fx_rates, parse_monobank_rates_payload, parse_nbu_rates_payload
from omni_agent.reporting.catalog_dashboard import build_catalog_payload_from_bundles
from omni_agent.storage.gsheets_bridge import GoogleSheetsBridge
from omni_agent.storage.sqlite_store import SQLiteStore


def test_landed_cost_parity_between_core_pure_and_relay() -> None:
    relay_dir = Path(__file__).resolve().parent.parent / "local_relay"
    if str(relay_dir) not in sys.path:
        sys.path.insert(0, str(relay_dir))
    import omni_residential_harvester as relay  # type: ignore

    engine = LandedCostEngine()

    # 1. AliExpress over 150 EUR
    core_ali = engine.calculate(
        item_price_raw=220.0,
        currency="USD",
        route_country="CN",
        weight_kg=1.0,
        direct_to_ua_export=True,
        is_aliexpress_cn=True,
    )
    pure_ali = calculate_landed_cost_pure(
        item_price_raw=220.0,
        currency="USD",
        route_country="CN",
        weight_kg=1.0,
        direct_to_ua_export=True,
        is_aliexpress_cn=True,
    )
    relay_ali_uah, _, _ = relay._estimate_landed_uah_local(
        {"channel": "aliexpress", "price_raw": 220.0, "currency": "USD"},
        weight_kg=1.0,
    )
    assert round(core_ali.realistic_landed_uah) == round(pure_ali["realistic_landed_uah"])
    assert abs(round(core_ali.realistic_landed_uah) - relay_ali_uah) <= 1

    # 2. Energy exempt mode
    relay_exempt_uah, _, note_ex = relay._estimate_landed_uah_local(
        {"channel": "aliexpress", "price_raw": 220.0, "currency": "USD"},
        weight_kg=1.0,
        customs_mode="energy_exempt",
    )
    core_exempt = engine.calculate(
        item_price_raw=220.0,
        currency="USD",
        route_country="CN",
        weight_kg=1.0,
        customs_mode=CustomsMode.ENERGY_EXEMPT,
        direct_to_ua_export=True,
        is_aliexpress_cn=True,
    )
    assert "пільга" in note_ex
    assert abs(round(core_exempt.realistic_landed_uah) - relay_exempt_uah) <= 1


def test_live_nbu_fx_parser_and_cache(tmp_path: Path) -> None:
    sample_mono = [
        {"currencyCodeA": 840, "currencyCodeB": 980, "rateBuy": 41.20, "rateSell": 41.75},
        {"currencyCodeA": 978, "currencyCodeB": 980, "rateBuy": 44.60, "rateSell": 45.35},
        {"currencyCodeA": 985, "currencyCodeB": 980, "rateCross": 10.68},
        {"currencyCodeA": 826, "currencyCodeB": 980, "rateCross": 53.10},
        {"currencyCodeA": 978, "currencyCodeB": 840, "rateBuy": 1.08, "rateSell": 1.09},
    ]
    mono_parsed = parse_monobank_rates_payload(sample_mono, {"USD": 41.5, "EUR": 45.0, "UAH": 1.0})
    assert mono_parsed["USD"] == 41.75
    assert mono_parsed["EUR"] == 45.35
    assert mono_parsed["PLN"] == 10.68
    assert mono_parsed["GBP"] == 53.10
    assert mono_parsed["UAH"] == 1.0

    sample_nbu = [
        {"cc": "USD", "rate": 41.85},
        {"cc": "EUR", "rate": 45.20},
        {"cc": "PLN", "rate": 10.62},
    ]
    parsed = parse_nbu_rates_payload(sample_nbu, {"USD": 41.5, "EUR": 45.0, "UAH": 1.0})
    assert parsed["USD"] == 41.85
    assert parsed["EUR"] == 45.20
    assert parsed["UAH"] == 1.0

    # Offline cache read
    cache_file = tmp_path / "fx_cache.json"
    from datetime import datetime, timezone

    cache_file.write_text(
        json.dumps(
            {
                "source": "monobank",
                "fetched_at_utc": datetime.now(timezone.utc).isoformat(),
                "rates": {"USD": 41.75, "EUR": 45.35},
            }
        ),
        encoding="utf-8",
    )
    loaded = get_live_fx_rates(cache_path=cache_file, ttl_hours=12.0, allow_network=False)
    assert loaded["USD"] == 41.75
    assert loaded["EUR"] == 45.35


def test_batch_quantity_and_split_parcel_optimizer() -> None:
    engine = LandedCostEngine()
    batch = engine.calculate(
        item_price_raw=25.0,
        currency="EUR",
        route_country="DE",
        weight_kg=0.25,
        quantity=10,
    )
    assert batch.quantity == 10
    assert "COMMERCIAL_BATCH_RISK" in batch.risk_flags
    assert batch.customs_duty_vat_uah > 0

    split = engine.optimize_parcel_split(
        unit_price_raw=25.0,
        quantity=10,
        currency="EUR",
        route_country="DE",
        unit_weight_kg=0.25,
    )
    assert split["recommended_parcels"] >= 2
    assert split["best_total_uah"] < split["single_parcel_uah"]
    assert split["savings_uah"] > 0


def test_funnel_bimodal_mpn_subclustering() -> None:
    task = ShoppingTask(
        task_id="TASK-CUTTERS",
        raw_query="Бокорізи Knipex 78 61 125 або LAOA",
        canonical_mpns=["LAOA", "Knipex"],
    )
    engine = LandedCostEngine()

    def _mk(oid: str, title: str, price: float, ch: str = "prom") -> NormalizedOffer:
        lc = engine.calculate(item_price_raw=price, currency="UAH", route_country="UA")
        return NormalizedOffer(
            offer_id=oid,
            task_id=task.task_id,
            channel=ch,
            route_country="UA",
            trust_tier=ChannelTrustTier.TIER_1_OFFICIAL,
            title=title,
            url=f"https://prom.ua/ua/p{oid}.html",
            price_raw=price,
            currency="UAH",
            condition=ConditionGrader.grade(title),
            landed_cost=lc,
            verification_status=VerificationStatus.VERIFIED,
            raw_price_snippet=f"{price} ₴",
        )

    offers = [
        _mk("1", "Бокорізи LAOA LA320106", 340.0),
        _mk("2", "Бокорізи LAOA Mini 125mm", 360.0),
        _mk("3", "Бокорізи LAOA Pro", 380.0),
        _mk("4", "Бокорізи Knipex 78 61 125", 1750.0),
        _mk("5", "Бокорізи Knipex 78 61 125 Electronic", 1850.0),
    ]
    report = StatisticalFunnelEngine.run(offers, task)
    surviving_ids = {o.offer_id for o in report.valid_candidates}
    assert {"1", "2", "3", "4", "5"}.issubset(surviving_ids)
    knipex_offer = next(o for o in report.valid_candidates if o.offer_id == "4")
    assert knipex_offer.specs.get("subcluster_key") == "KNIPEX"


def test_declarative_scoring_profiles() -> None:
    task_jersey = ShoppingTask(
        task_id="PASHYNY-1",
        raw_query="Custom team jersey Sorona name number",
        category="custom_teamwear",
    )
    engine = LandedCostEngine()
    offer_sorona = NormalizedOffer(
        offer_id="j1",
        task_id=task_jersey.task_id,
        channel="aliexpress",
        route_country="UA",
        store_name="Choice Team Store",
        trust_tier=ChannelTrustTier.TIER_2_ESCROW,
        title="Custom Football Jersey Sorona 260g Combed Plus Size Name Number",
        url="https://www.aliexpress.com/item/1005001.html",
        price_raw=14.0,
        currency="USD",
        seller_rating=4.9,
        orders_or_reviews=350,
        condition=ConditionGrader.grade("New"),
        landed_cost=engine.calculate(14.0, "USD", "CN", direct_to_ua_export=True, is_aliexpress_cn=True),
    )
    scored = DomainSpecScorer.score_offer(offer_sorona, task_jersey)
    assert DomainSpecScorer.detect_profile(offer_sorona, task_jersey) == "custom_teamwear"
    assert scored.quality_score >= 90.0


@pytest.mark.asyncio
async def test_gsheets_pull_decisions_and_export_active_tasks(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("action") == "pull_human_decisions":
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "decisions": [
                        {
                            "task_id": "t_closed",
                            "offer_id": "off_1",
                            "decision": "APPROVE",
                            "target_price_uah": 1500.0,
                            "notes": "Куплено",
                        }
                    ],
                },
            )
        return httpx.Response(200, json={"ok": True})

    db_path = tmp_path / "hub.db"
    store = SQLiteStore(db_path)
    engine = LandedCostEngine()

    t1 = ShoppingTask(task_id="t_closed", raw_query="Item 1")
    t2 = ShoppingTask(task_id="t_open", raw_query="Item 2")
    store.upsert_task(t1)
    store.upsert_task(t2)

    off1 = NormalizedOffer(
        offer_id="off_1",
        task_id="t_closed",
        channel="prom",
        title="Item 1",
        url="https://prom.ua/ua/p1.html",
        price_raw=1500.0,
        condition=ConditionGrader.grade("New"),
        landed_cost=engine.calculate(1500.0, "UAH", "UA"),
    )
    from omni_agent.core.funnel import StatisticalFunnelEngine

    audit1 = StatisticalFunnelEngine.run([off1], t1)
    store.save_task_results("t_closed", audit1.valid_candidates, [], audit1, {"quartet": {}})

    bridge = GoogleSheetsBridge(
        webapp_url="https://script.google.com/macros/s/demo/exec",
        sync_secret="sec",
        transport=httpx.MockTransport(handler),
    )
    synced = await bridge.sync_human_decisions_to_store(store)
    assert synced == 1
    store.close()

    out_json = tmp_path / "relay_tasks.json"
    exported_count = export_active_tasks_to_relay_json(db_path, out_json)
    assert exported_count == 1
    exported = json.loads(out_json.read_text(encoding="utf-8"))
    assert [t["task_id"] for t in exported["tasks"]] == ["t_open"]


def test_unified_catalog_from_bundles_and_sqlite_health(tmp_path: Path) -> None:
    db_path = tmp_path / "metrics.db"
    store = SQLiteStore(db_path)
    # Check WAL mode on file DB
    mode = store._conn.execute("PRAGMA journal_mode").fetchone()[0]
    assert mode.lower() == "wal"

    # 3 consecutive empty HTTP 200 -> SELECTOR_DRIFT
    for i in range(3):
        store.record_channel_metric(task_id=f"t{i}", channel="prom", status_code=200, offers_raw=0)
    health = store.get_channel_health(lookback=3)
    assert health["prom"]["status"] == "SELECTOR_DRIFT"
    store.close()

    # Unified catalog from bundles
    payload = build_catalog_payload_from_bundles(
        [
            {
                "task_id": "t_demo",
                "task": {"task_id": "t_demo", "raw_query": "Test Product", "estimated_weight_kg": 1.0},
                "ranked_offers": [
                    {
                        "offer_id": "o1",
                        "channel": "rozetka",
                        "title": "Test Product",
                        "url": "https://rozetka.com.ua/ua/p123/",
                        "price_raw": 1000.0,
                        "currency": "UAH",
                        "landed_cost": {"realistic_landed_uah": 1000.0, "notes_uk": "UA", "risk_flags": []},
                        "condition": {"badge": "Новий"},
                        "deal_badge": "PARETO_OPTIMAL",
                        "is_pareto": True,
                        "topsis_score": 0.91,
                    }
                ],
                "manual_links": [],
                "audit": {"pruned_summary_uk": "Оброблено 1"},
            }
        ]
    )
    assert payload["total_products"] == 1
    assert payload["products"][0]["channels"]["rozetka"]["count"] == 1
    assert payload["products"][0]["channels"]["rozetka"]["items"][0]["is_pareto"] is True


def test_code_gs_fail_closed_and_gemini_ttl() -> None:
    code_gs = (Path(__file__).resolve().parent.parent / "google_apps_script" / "Code.gs").read_text(encoding="utf-8")
    assert "if (!expected) return false;" in code_gs
    assert "pull_human_decisions" in code_gs

    reviewer = OptionalGeminiReviewer(api_key="", db_path=":memory:", cache_ttl_hours=24)
    assert reviewer.cache_ttl_hours == 24
