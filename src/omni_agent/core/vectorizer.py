from __future__ import annotations

import array
import hashlib
import math
import os
import re
from typing import Any, Optional

import httpx

from omni_agent.core.models import NormalizedOffer, ShoppingTask
from omni_agent.core.normalizer import (
    detect_kit_trap,
    extract_model_codes,
    extract_ram_gb,
    normalize_title,
)

GEMINI_EMBED_ENDPOINT = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    "text-embedding-004:embedContent"
)


def l2_normalize(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vec))
    if norm <= 1e-12:
        return [0.0 for _ in vec]
    return [v / norm for v in vec]


def cosine_similarity(vec_a: list[float], vec_b: list[float]) -> float:
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b))
    na = math.sqrt(sum(a * a for a in vec_a))
    nb = math.sqrt(sum(b * b for b in vec_b))
    if na <= 1e-12 or nb <= 1e-12:
        return 0.0
    return max(-1.0, min(1.0, dot / (na * nb)))


def pack_vector(vec: list[float]) -> bytes:
    arr = array.array("f", (float(v) for v in vec))
    return arr.tobytes()


def unpack_vector(blob: bytes) -> list[float]:
    if not blob:
        return []
    arr = array.array("f")
    arr.frombytes(blob)
    return list(arr)


def text_sha256(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def _signed_hash_index(token: str, dim: int) -> tuple[int, float]:
    h = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
    val = int.from_bytes(h[:4], "little")
    sign = 1.0 if (h[4] & 1) == 0 else -1.0
    return val % dim, sign


def embed_text_local_ngram(text: str, dim: int = 256) -> list[float]:
    """
    Deterministic zero-dependency multilingual embedding via signed feature hashing
    over word tokens, character 3-4 grams (morphological tolerance for UK/RU/EN/DE/PL),
    and boosted MPN / numeric tokens.
    """
    cleaned = re.sub(r"[^\w\s\-/.]", " ", (text or "").lower())
    words = [w for w in cleaned.split() if len(w) >= 2]
    vec = [0.0] * dim

    if not words:
        return vec

    for w in words:
        idx, sign = _signed_hash_index(f"w:{w}", dim)
        vec[idx] += sign * 2.0
        # Character 3-grams and 4-grams capture inflections across UA/RU/DE/PL
        padded = f"<{w}>"
        if len(padded) >= 4:
            for n in (3, 4):
                for i in range(len(padded) - n + 1):
                    g = padded[i : i + n]
                    gi, gs = _signed_hash_index(f"c{n}:{g}", dim)
                    vec[gi] += gs * 0.65

    # Word bigrams for phrase semantics
    for i in range(len(words) - 1):
        bi = f"bi:{words[i]}_{words[i + 1]}"
        idx, sign = _signed_hash_index(bi, dim)
        vec[idx] += sign * 1.25

    # Boost alphanumeric MPNs slightly for exact model sensitivity
    for code in extract_model_codes(text or ""):
        canon = re.sub(r"[^A-Z0-9]", "", code.upper())
        if canon:
            idx, sign = _signed_hash_index(f"mpn:{canon}", dim)
            vec[idx] += sign * 2.5

    return l2_normalize(vec)


class TextEmbeddingProvider:
    """
    Hybrid text embedding provider:
      - Uses Gemini `text-embedding-004` when `use_api=True` and `GEMINI_API_KEY` is configured.
      - Always falls back cleanly to deterministic zero-dependency `embed_text_local_ngram` offline.
    """

    def __init__(
        self,
        *,
        api_key: Optional[str] = None,
        use_api: bool = False,
        local_dim: int = 256,
        timeout: float = 10.0,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self.api_key = (api_key if api_key is not None else os.environ.get("GEMINI_API_KEY", "")).strip()
        self.use_api = bool(use_api and self.api_key)
        self.local_dim = local_dim
        self.timeout = timeout
        self.transport = transport

    @property
    def model_name(self) -> str:
        return "gemini-text-embedding-004" if self.use_api else f"local-ngram-hash-{self.local_dim}"

    def embed_sync(self, text: str) -> list[float]:
        return embed_text_local_ngram(text, dim=self.local_dim)

    async def embed_async(self, text: str) -> tuple[list[float], str]:
        if not self.use_api:
            return embed_text_local_ngram(text, dim=self.local_dim), self.model_name
        try:
            body = {"content": {"parts": [{"text": (text or "")[:2000]}]}}
            async with httpx.AsyncClient(timeout=self.timeout, transport=self.transport) as client:
                resp = await client.post(
                    GEMINI_EMBED_ENDPOINT,
                    params={"key": self.api_key},
                    json=body,
                )
                resp.raise_for_status()
                data = resp.json()
            values = (data.get("embedding") or {}).get("values")
            if isinstance(values, list) and values:
                return l2_normalize([float(v) for v in values]), "gemini-text-embedding-004"
        except Exception:
            pass
        return embed_text_local_ngram(text, dim=self.local_dim), f"local-ngram-hash-{self.local_dim}"


def _extract_capacity_wh(text: str, specs: dict[str, Any]) -> Optional[float]:
    if specs.get("capacity_wh") is not None:
        try:
            return float(specs["capacity_wh"])
        except (TypeError, ValueError):
            pass
    t = (text or "").lower()
    m_kwh = re.search(r"(\d+(?:[.,]\d+)?)\s*kwh\b", t)
    if m_kwh:
        return float(m_kwh.group(1).replace(",", ".")) * 1000.0
    m_wh = re.search(r"(\d+(?:[.,]\d+)?)\s*wh\b", t)
    if m_wh:
        return float(m_wh.group(1).replace(",", "."))
    return None


def _extract_diagonal(text: str, specs: dict[str, Any]) -> Optional[float]:
    for key in ("diagonal_inch", "screen_size_inch"):
        if specs.get(key) is not None:
            try:
                return float(specs[key])
            except (TypeError, ValueError):
                pass
    m = re.search(r"(\d{2}(?:[.,]\d)?)\s*(?:\"|''|дюйм\w*|inch)", text or "", re.IGNORECASE)
    if m:
        return float(m.group(1).replace(",", "."))
    return None


class SpecVectorizer:
    """
    Converts structured and regex-extracted technical characteristics into a fixed-length
    normalized numeric vector so two products can be compared strictly by engineering specs.
    """

    SPEC_DIM = 12

    @classmethod
    def vectorize_offer(cls, offer: NormalizedOffer) -> list[float]:
        title = offer.title or ""
        t_low = title.lower()
        specs = offer.specs or {}

        diag = _extract_diagonal(title, specs) or 0.0
        cap_wh = _extract_capacity_wh(title, specs) or 0.0
        ram_gb = float(specs.get("ram_gb") or extract_ram_gb(title) or 0.0)

        is_ips = 1.0 if ("ips" in t_low or str(specs.get("panel_type", "")).lower().startswith("ips")) else 0.0
        is_va = 1.0 if (re.search(r"\bva\b", t_low) or str(specs.get("panel_type", "")).lower() == "va") else 0.0
        is_4k = 1.0 if any(k in t_low for k in ("4k", "uhd", "3840x2160", "2160p")) else 0.0
        has_usbc = 1.0 if (any(k in t_low for k in ("usb-c", "type-c", "usb c", "pd")) or specs.get("usb_c")) else 0.0
        is_lifepo4 = 1.0 if ("lifepo4" in t_low or "lfp" in t_low or str(specs.get("battery_chemistry", "")).lower() == "lifepo4") else 0.0
        eye_care = 1.0 if (any(k in t_low for k in ("flicker", "comfortview", "low blue", "tuv")) or specs.get("flicker_free")) else 0.0

        warranty_norm = min(1.0, float(offer.warranty_months or 0) / 36.0)
        cond_factor = float(offer.condition.factor) if offer.condition else 1.0
        quality_norm = min(1.0, float(offer.quality_score or 50.0) / 100.0)

        raw = [
            min(1.0, diag / 50.0),
            min(1.0, cap_wh / 4000.0),
            min(1.0, ram_gb / 256.0),
            is_ips,
            is_va,
            is_4k,
            has_usbc,
            is_lifepo4,
            eye_care,
            warranty_norm,
            cond_factor,
            quality_norm,
        ]
        return l2_normalize(raw)


def _detect_hard_conflicts(offer_a: NormalizedOffer, offer_b: NormalizedOffer) -> list[str]:
    """
    Guard against the classic embedding trap where adjacent SKUs (e.g., 64GB vs 128GB,
    DELTA 2 vs DELTA 2 Max, UT210E vs UT210D) have cosine similarity > 0.95.
    """
    conflicts: list[str] = []

    # 1. Conflicting explicit MPNs
    mpns_a = {re.sub(r"[^A-Z0-9]", "", c.upper()) for c in (offer_a.mpn_codes or extract_model_codes(offer_a.title))}
    mpns_b = {re.sub(r"[^A-Z0-9]", "", c.upper()) for c in (offer_b.mpn_codes or extract_model_codes(offer_b.title))}
    if mpns_a and mpns_b and not (mpns_a & mpns_b):
        conflicts.append(f"MPN_CONFLICT:{sorted(mpns_a)[0]}!={sorted(mpns_b)[0]}")

    # 2. Conflicting RAM capacity
    ram_a = offer_a.specs.get("ram_gb") or extract_ram_gb(offer_a.title)
    ram_b = offer_b.specs.get("ram_gb") or extract_ram_gb(offer_b.title)
    if ram_a and ram_b and int(ram_a) != int(ram_b):
        conflicts.append(f"RAM_CONFLICT:{ram_a}GB!={ram_b}GB")

    # 3. Conflicting battery capacity (Wh) > 15% difference
    wh_a = _extract_capacity_wh(offer_a.title, offer_a.specs or {})
    wh_b = _extract_capacity_wh(offer_b.title, offer_b.specs or {})
    if wh_a and wh_b and abs(wh_a - wh_b) / max(wh_a, wh_b) > 0.15:
        conflicts.append(f"CAPACITY_CONFLICT:{round(wh_a)}Wh!={round(wh_b)}Wh")

    # 4. Conflicting tier qualifiers (Pro / Max / Ultra / Plus / Mini / Lite)
    qual_re = re.compile(r"\b(max|ultra|pro|plus|mini|lite|air)\b", re.IGNORECASE)
    qa = {m.group(1).lower() for m in qual_re.finditer(offer_a.title or "")}
    qb = {m.group(1).lower() for m in qual_re.finditer(offer_b.title or "")}
    if qa != qb and (qa or qb):
        conflicts.append(f"TIER_QUALIFIER_CONFLICT:{sorted(qa)}!={sorted(qb)}")

    # 5. Kit trap vs full kit
    trap_a = bool(detect_kit_trap(offer_a.title or ""))
    trap_b = bool(detect_kit_trap(offer_b.title or ""))
    if trap_a != trap_b:
        conflicts.append("KIT_TRAP_MISMATCH")

    return conflicts


def compare_offers_vectorized(
    offer_a: NormalizedOffer,
    offer_b: NormalizedOffer,
    *,
    provider: Optional[TextEmbeddingProvider] = None,
) -> dict[str, Any]:
    """
    Hybrid comparison combining text embeddings, numeric spec vectors, and hard-conflict guards.
    Returns relationship: 'IDENTICAL_MODEL' | 'SIMILAR_ANALOG' | 'DIFFERENT'.
    """
    prov = provider or TextEmbeddingProvider(use_api=False)
    ta = normalize_title(offer_a.title) or offer_a.title
    tb = normalize_title(offer_b.title) or offer_b.title

    va_text = prov.embed_sync(ta)
    vb_text = prov.embed_sync(tb)
    text_sim = round(cosine_similarity(va_text, vb_text), 4)

    va_spec = SpecVectorizer.vectorize_offer(offer_a)
    vb_spec = SpecVectorizer.vectorize_offer(offer_b)
    spec_sim = round(cosine_similarity(va_spec, vb_spec), 4)

    conflicts = _detect_hard_conflicts(offer_a, offer_b)

    mpns_a = {re.sub(r"[^A-Z0-9]", "", c.upper()) for c in (offer_a.mpn_codes or extract_model_codes(offer_a.title))}
    mpns_b = {re.sub(r"[^A-Z0-9]", "", c.upper()) for c in (offer_b.mpn_codes or extract_model_codes(offer_b.title))}
    exact_mpn_match = bool(mpns_a and mpns_b and (mpns_a & mpns_b))

    if not conflicts and (exact_mpn_match or text_sim >= 0.88):
        relation = "IDENTICAL_MODEL"
    elif spec_sim >= 0.88 or text_sim >= 0.65:
        relation = "SIMILAR_ANALOG"
    else:
        relation = "DIFFERENT"

    return {
        "relation": relation,
        "text_similarity": text_sim,
        "spec_similarity": spec_sim,
        "combined_similarity": round(0.6 * text_sim + 0.4 * spec_sim, 4),
        "hard_conflicts": conflicts,
    }


def compute_preference_vector(
    approved_vectors: list[list[float]],
    rejected_vectors: list[list[float]],
) -> list[float]:
    """
    Build a Rocchio-style user preference vector from past human decisions:
      v_pref = normalize(mean(approved) - 0.5 * mean(rejected)).
    """
    if not approved_vectors and not rejected_vectors:
        return []
    dim = len(approved_vectors[0]) if approved_vectors else len(rejected_vectors[0])
    pref = [0.0] * dim

    if approved_vectors:
        inv_a = 1.0 / len(approved_vectors)
        for v in approved_vectors:
            if len(v) == dim:
                for i in range(dim):
                    pref[i] += v[i] * inv_a

    if rejected_vectors:
        inv_r = 0.5 / len(rejected_vectors)
        for v in rejected_vectors:
            if len(v) == dim:
                for i in range(dim):
                    pref[i] -= v[i] * inv_r

    return l2_normalize(pref)


def build_task_embedding_text(task: ShoppingTask) -> str:
    parts = [task.raw_query]
    if task.canonical_mpns:
        parts.append(" ".join(task.canonical_mpns))
    for v in (task.queries_i18n or {}).values():
        if v and v not in parts:
            parts.append(v)
    return " ".join(p for p in parts if p)
