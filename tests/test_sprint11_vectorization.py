from __future__ import annotations

from pathlib import Path

import pytest

from omni_agent.core.canonicalizer import group_offers_into_canonical_products
from omni_agent.core.condition_grader import ConditionGrader
from omni_agent.core.landed_cost import LandedCostEngine
from omni_agent.core.models import (
    ChannelTrustTier,
    NormalizedOffer,
    ShoppingTask,
)
from omni_agent.core.pareto_topsis import ParetoTopsisEngine
from omni_agent.core.vectorizer import (
    SpecVectorizer,
    TextEmbeddingProvider,
    compare_offers_vectorized,
    cosine_similarity,
    pack_vector,
    unpack_vector,
)
from omni_agent.orchestrator import OmniOrchestrator
from omni_agent.storage.sqlite_store import SQLiteStore


def _mk_offer(oid: str, title: str, price_uah: float, channel: str = "rozetka", specs: dict | None = None) -> NormalizedOffer:
    engine = LandedCostEngine()
    return NormalizedOffer(
        offer_id=oid,
        task_id="T-VEC",
        channel=channel,
        route_country="UA",
        trust_tier=ChannelTrustTier.TIER_1_OFFICIAL,
        title=title,
        url=f"https://rozetka.com.ua/ua/p{oid}/",
        price_raw=price_uah,
        currency="UAH",
        warranty_months=24,
        condition=ConditionGrader.grade(title),
        landed_cost=engine.calculate(price_uah, "UAH", "UA"),
        specs=specs or {},
    )


def test_local_ngram_embeddings_and_pack_unpack() -> None:
    prov = TextEmbeddingProvider(use_api=False, local_dim=256)
    v1 = prov.embed_sync('Монітор 42.5" LG 43SQ700S-W 4K IPS USB-C')
    v2 = prov.embed_sync('Монітор LG 43SQ700S-W 4K UHD IPS Flicker-Safe')
    v_noise = prov.embed_sync("Бокорізи Knipex 78 61 125 для електроніки")

    assert len(v1) == 256
    assert cosine_similarity(v1, v2) > cosine_similarity(v1, v_noise)

    blob = pack_vector(v1)
    unpacked = unpack_vector(blob)
    assert len(unpacked) == len(v1)
    assert cosine_similarity(v1, unpacked) > 0.9999


def test_hard_conflict_guard_prevents_merging_adjacent_skus() -> None:
    # 1. Same family, different RAM: 64GB vs 128GB -> SIMILAR_ANALOG, NOT IDENTICAL_MODEL
    mac_64 = _mk_offer("1", "Apple Mac Studio M4 Max 64GB 1TB SSD", 110000.0)
    mac_128 = _mk_offer("2", "Apple Mac Studio M4 Max 128GB 1TB SSD", 145000.0)
    cmp_ram = compare_offers_vectorized(mac_64, mac_128)
    assert cmp_ram["relation"] == "SIMILAR_ANALOG"
    assert any("RAM_CONFLICT" in c for c in cmp_ram["hard_conflicts"])

    # 2. EcoFlow DELTA 2 vs DELTA 2 Max -> capacity + tier qualifier conflict
    d2 = _mk_offer("3", "Зарядна станція EcoFlow DELTA 2 1024Wh LiFePO4", 32000.0)
    d2m = _mk_offer("4", "Зарядна станція EcoFlow DELTA 2 Max 2048Wh LiFePO4", 54000.0)
    cmp_ps = compare_offers_vectorized(d2, d2m)
    assert cmp_ps["relation"] != "IDENTICAL_MODEL"
    assert any("CAPACITY_CONFLICT" in c for c in cmp_ps["hard_conflicts"])

    # 3. Same exact MPN across different titles -> IDENTICAL_MODEL
    lg_a = _mk_offer("5", 'Монітор 42.5" LG 43SQ700S-W 4K IPS', 18999.0)
    lg_b = _mk_offer("6", "LG 43SQ700S-W Smart Monitor 4K UHD IPS", 19500.0)
    cmp_lg = compare_offers_vectorized(lg_a, lg_b)
    assert cmp_lg["relation"] == "IDENTICAL_MODEL"
    assert cmp_lg["hard_conflicts"] == []


def test_canonicalizer_substitute_discovery_between_similar_monitors() -> None:
    task = ShoppingTask(task_id="T-MON", raw_query='Монітор 43" 4K IPS')
    o1 = _mk_offer(
        "10",
        'Монітор 42.5" LG 43SQ700S-W 4K IPS Flicker-Safe USB-C',
        18999.0,
        specs={"panel_type": "IPS", "diagonal_inch": 42.5, "flicker_free": True, "usb_c": True},
    )
    o2 = _mk_offer(
        "11",
        'Монітор 42.5" LG 43UN700-B 4K IPS Flicker-Safe USB-C',
        23499.0,
        specs={"panel_type": "IPS", "diagonal_inch": 42.5, "flicker_free": True, "usb_c": True},
    )
    products = group_offers_into_canonical_products([o1, o2], task=task)
    assert len(products) == 2
    # Each monitor should discover the other as a SIMILAR_ANALOG substitute with price_delta_uah
    p_un700 = next(p for p in products if "43un700" in p.canonical_id)
    assert len(p_un700.similar_products) == 1
    assert "43sq700s" in p_un700.similar_products[0]["canonical_id"]
    assert p_un700.similar_products[0]["spec_similarity"] >= 0.95
    assert p_un700.similar_products[0]["price_delta_uah"] == -4500.0


def test_topsis_fourth_relevance_axis() -> None:
    o_exact = _mk_offer("20", "Exact Match Monitor", 19000.0)
    o_exact.effective_quality_score = 80.0
    o_exact.channel_score = 90.0
    o_exact.relevance_score = 0.95

    o_weak = _mk_offer("21", "Weak Match Monitor", 19000.0)
    o_weak.effective_quality_score = 80.0
    o_weak.channel_score = 90.0
    o_weak.relevance_score = 0.20

    ranked = ParetoTopsisEngine.rank_with_topsis([o_weak, o_exact], relevance_weight=0.20)
    assert ranked[0].offer_id == "20"
    assert ranked[0].topsis_score > ranked[1].topsis_score


@pytest.mark.asyncio
async def test_sqlite_vector_store_preference_vector_and_orchestrator(tmp_path: Path) -> None:
    db_path = tmp_path / "vec_hub.db"
    orch = OmniOrchestrator(
        db_path=db_path,
        reports_dir=tmp_path / "reports",
        demo_mode=True,
    )
    task = orch.build_task_from_query('Монітор 43" 4K IPS LG 43SQ700S-W 43UN700-B', include_used=True)
    bundle = await orch.run_task(task, ua_only=True, include_used=True, demo_mode=True)

    # Verify task, offer, and canonical_product embeddings were persisted
    store = SQLiteStore(db_path)
    task_emb = store.get_embedding(entity_type="task", entity_id=task.task_id, space="text")
    assert task_emb is not None and task_emb["dim"] == 256

    top_offer_id = bundle["ranked_offers"][0]["offer_id"]
    off_emb = store.get_embedding(entity_type="offer", entity_id=top_offer_id, space="text")
    spec_emb = store.get_embedding(entity_type="offer", entity_id=top_offer_id, space="spec")
    assert off_emb is not None and spec_emb is not None and spec_emb["dim"] == SpecVectorizer.SPEC_DIM

    # Nearest neighbor query across offers
    neighbors = store.find_nearest_embeddings(
        off_emb["vector"],
        entity_type="offer",
        space="text",
        top_k=3,
        exclude_entity_id=top_offer_id,
    )
    assert len(neighbors) >= 1

    # Preference vector from human decisions
    store.update_human_decision(top_offer_id, "APPROVE", notes="Great IPS monitor")
    pref = store.get_user_preference_vector(space="text")
    assert len(pref) == 256
    assert cosine_similarity(pref, off_emb["vector"]) > 0.99
    store.close()
