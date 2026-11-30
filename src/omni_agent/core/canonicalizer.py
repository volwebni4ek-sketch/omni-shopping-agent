from __future__ import annotations

import hashlib
import re
from typing import Any, Optional

import httpx

from omni_agent.core.models import CanonicalProduct, NormalizedOffer, ShoppingTask
from omni_agent.core.normalizer import STOPWORDS, extract_model_codes, normalize_title

KNOWN_BRANDS: tuple[str, ...] = (
    "dell", "lg", "apple", "sony", "bosch", "miele", "delonghi", "ecoflow",
    "bluetti", "anker", "samsung", "asus", "benq", "dyson", "makita", "dewalt",
    "philips", "braun", "kitchenaid", "eizo", "hp", "siemens", "garmin",
    "knipex", "laoa", "tsunoda", "wera", "wiha", "fluke", "fnirsi",
    "uni-t", "atorch", "omron", "vgate", "tp-link", "ubiquiti", "mikrotik",
    "xiaomi", "lenovo", "acer", "aoc", "gigabyte", "msi", "jackery",
    "oukitel", "fossibot", "dabbsson", "minisforum", "gmktec", "beelink",
    "sorona", "nike", "adidas", "joma", "macron",
)

# Priority order for picking the cleanest studio/product image across channels
IMAGE_CHANNEL_PRIORITY: dict[str, int] = {
    "rozetka": 100,
    "hotline": 95,
    "amazon_de": 90,
    "amazon_pl": 88,
    "amazon_fr": 86,
    "amazon_it": 85,
    "amazon_es": 84,
    "idealo_de": 80,
    "ceneo_pl": 78,
    "prom": 65,
    "aliexpress": 55,
    "olx": 40,
}

_OG_IMAGE_RE = re.compile(
    r'<meta[^>]+(?:property|name)=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
    re.IGNORECASE,
)
_OG_IMAGE_REV_RE = re.compile(
    r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\']og:image["\']',
    re.IGNORECASE,
)


def detect_brand(title: str, specs: Optional[dict[str, Any]] = None) -> str:
    if specs and specs.get("brand"):
        b = str(specs["brand"]).strip().lower()
        if b:
            return b
    t_low = (title or "").lower()
    for b in KNOWN_BRANDS:
        if re.search(rf"\b{re.escape(b)}\b", t_low):
            return b
    return ""


def _slugify_alnum(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower())


def build_canonical_product_id(
    title: str,
    *,
    category: str = "general",
    mpn_codes: Optional[list[str]] = None,
    specs: Optional[dict[str, Any]] = None,
    task_canonical_mpns: Optional[list[str]] = None,
) -> tuple[str, str, str, str]:
    """
    Compute deterministic Level-2 CanonicalProduct identity:
      returns (canonical_id, brand, primary_mpn, display_name).
    """
    norm_title = normalize_title(title) or (title or "").strip()
    brand = detect_brand(norm_title, specs=specs)
    codes = list(mpn_codes or []) or extract_model_codes(norm_title)

    # Prefer matching a canonical MPN from the task if present in title
    primary_mpn = ""
    if task_canonical_mpns and codes:
        task_set = {_slugify_alnum(m): m for m in task_canonical_mpns if m}
        for c in codes:
            c_slug = _slugify_alnum(c)
            if c_slug in task_set:
                primary_mpn = c
                break
    if not primary_mpn and codes:
        primary_mpn = codes[0]

    if primary_mpn:
        mpn_slug = _slugify_alnum(primary_mpn)
        brand_slug = _slugify_alnum(brand)
        if brand_slug and not mpn_slug.startswith(brand_slug):
            cid = f"prod_{brand_slug}_{mpn_slug}"
        else:
            cid = f"prod_{mpn_slug}"
        display_name = f"{brand.upper()} {primary_mpn}".strip() if brand else primary_mpn
        return cid, brand, primary_mpn, display_name

    # Fallback for non-MPN products (e.g., custom teamwear, apparel, generic items)
    words = [
        w
        for w in re.sub(r"[^\w\s]", " ", norm_title.lower()).split()
        if len(w) > 2 and w not in STOPWORDS
    ]
    sig_tokens = sorted(set(words[:6]))
    sig_str = "|".join(sig_tokens) or norm_title.lower()
    cat_slug = re.sub(r"[^a-z0-9]+", "_", (category or "general").lower()).strip("_") or "gen"
    digest = hashlib.sha1(sig_str.encode("utf-8")).hexdigest()[:10]
    cid = f"prod_{cat_slug}_{digest}"
    return cid, brand, "", norm_title[:100]


def normalize_image_url(url: str) -> str:
    clean = (url or "").strip()
    if not clean:
        return ""
    if clean.startswith("//"):
        return f"https:{clean}"
    if clean.startswith("http://") or clean.startswith("https://"):
        return clean
    return ""


def select_best_image_url(offers: list[NormalizedOffer]) -> str:
    best_url = ""
    best_prio = -1
    for off in offers:
        img = normalize_image_url(off.image_url)
        if not img:
            continue
        ch = (off.channel or "").lower()
        prio = IMAGE_CHANNEL_PRIORITY.get(ch, 50)
        if prio > best_prio:
            best_prio = prio
            best_url = img
    return best_url


def group_offers_into_canonical_products(
    offers: list[NormalizedOffer],
    task: Optional[ShoppingTask] = None,
    *,
    use_vector_grouping: bool = True,
) -> list[CanonicalProduct]:
    """
    Assigns `offer.canonical_id` to every offer and groups offers into Level-2 CanonicalProduct objects.
    Uses vector-assisted merging for non-MPN offers and computes `similar_products` (Substitute Discovery)
    using hybrid text + spec vectors with hard-conflict guards.
    """
    from omni_agent.core.vectorizer import TextEmbeddingProvider, compare_offers_vectorized

    groups: dict[str, dict[str, Any]] = {}
    task_id = task.task_id if task else ""
    cat = task.category if task else "general"
    task_mpns = task.canonical_mpns if task else []
    provider = TextEmbeddingProvider(use_api=False)

    for off in offers:
        cid, brand, mpn, display_name = build_canonical_product_id(
            off.title,
            category=cat,
            mpn_codes=off.mpn_codes,
            specs=off.specs,
            task_canonical_mpns=task_mpns,
        )

        # For non-MPN items, check if vector comparison finds an IDENTICAL_MODEL existing group
        if use_vector_grouping and not mpn and cid not in groups:
            for existing_cid, existing_group in groups.items():
                if existing_group["mpn"]:
                    continue
                rep_offer = existing_group["offers"][0]
                cmp = compare_offers_vectorized(off, rep_offer, provider=provider)
                if cmp["relation"] == "IDENTICAL_MODEL":
                    cid = existing_cid
                    break

        off.canonical_id = cid
        if cid not in groups:
            groups[cid] = {
                "canonical_id": cid,
                "task_id": task_id or off.task_id,
                "brand": brand,
                "mpn": mpn,
                "category": cat,
                "display_name": display_name,
                "offers": [],
            }
        groups[cid]["offers"].append(off)

    products: list[CanonicalProduct] = []
    rep_by_cid: dict[str, NormalizedOffer] = {}
    for g in groups.values():
        g_offers: list[NormalizedOffer] = g["offers"]
        rep_by_cid[g["canonical_id"]] = g_offers[0]
        prices = [
            o.landed_cost.realistic_landed_uah
            for o in g_offers
            if o.landed_cost.realistic_landed_uah > 0
        ]
        channels = sorted({o.channel for o in g_offers if o.channel})
        products.append(
            CanonicalProduct(
                canonical_id=g["canonical_id"],
                task_id=g["task_id"],
                brand=g["brand"],
                mpn=g["mpn"],
                category=g["category"],
                display_name=g["display_name"],
                primary_image_url=select_best_image_url(g_offers),
                min_landed_uah=round(min(prices), 2) if prices else None,
                offers_count=len(g_offers),
                channels=channels,
            )
        )

    # Substitute Discovery: link SIMILAR_ANALOG canonical products by specs/text vectors
    if use_vector_grouping and len(products) >= 2:
        for i, p_a in enumerate(products):
            rep_a = rep_by_cid[p_a.canonical_id]
            similars: list[dict[str, Any]] = []
            for j, p_b in enumerate(products):
                if i == j:
                    continue
                rep_b = rep_by_cid[p_b.canonical_id]
                cmp = compare_offers_vectorized(rep_a, rep_b, provider=provider)
                if cmp["relation"] in ("SIMILAR_ANALOG", "IDENTICAL_MODEL"):
                    delta_uah = None
                    if p_a.min_landed_uah is not None and p_b.min_landed_uah is not None:
                        delta_uah = round(p_b.min_landed_uah - p_a.min_landed_uah, 2)
                    similars.append(
                        {
                            "canonical_id": p_b.canonical_id,
                            "display_name": p_b.display_name,
                            "relation": cmp["relation"],
                            "text_similarity": cmp["text_similarity"],
                            "spec_similarity": cmp["spec_similarity"],
                            "combined_similarity": cmp["combined_similarity"],
                            "min_landed_uah": p_b.min_landed_uah,
                            "price_delta_uah": delta_uah,
                        }
                    )
            similars.sort(key=lambda x: x["combined_similarity"], reverse=True)
            p_a.similar_products = similars[:5]

    products.sort(key=lambda p: (p.min_landed_uah if p.min_landed_uah is not None else float("inf")))
    return products


async def enrich_missing_image_via_og(url: str, timeout: float = 6.0) -> str:
    """Best-effort OpenGraph image extraction for a product page when listing cards lacked an image."""
    if not url or not url.startswith("http"):
        return ""
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            resp = await client.get(url, headers={"User-Agent": "Mozilla/5.0"})
            if resp.status_code != 200:
                return ""
            html = resp.text[:60_000]
            m = _OG_IMAGE_RE.search(html) or _OG_IMAGE_REV_RE.search(html)
            if m:
                return normalize_image_url(m.group(1))
    except Exception:
        return ""
    return ""
