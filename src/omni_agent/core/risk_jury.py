from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import statistics
from pathlib import Path
from typing import Any, Literal, Optional, Sequence

import httpx
from pydantic import BaseModel, Field

from omni_agent.config.routes_and_rates import DEFAULT_FX_RATES_UAH
from omni_agent.core.jury_verifier import (
    DEFAULT_OLLAMA_CHAT_URL,
    DEFAULT_OLLAMA_MODEL,
    _clamp,
    _extract_task_context,
    check_battery_guard,
)
from omni_agent.core.models import ChannelTrustTier, NormalizedOffer, ShoppingTask

RISK_JEV_QUESTION_IDS: tuple[str, ...] = (
    "is_sku_bait_price",
    "is_counterfeit_or_clone_risk",
    "is_refurb_disguised_as_new",
    "is_region_or_spec_trap",
    "is_seller_or_listing_suspicious",
)

RiskProfile = Literal["LOW_RISK", "BALANCED_RALC", "AGGRESSIVE"]
RiskVerdictLiteral = Literal[
    "LOW_RISK_PASS",
    "MODERATE_RISK",
    "HIGH_RISK_REVIEW",
    "FRAUD_REJECT",
]


class RiskJurorVote(BaseModel):
    juror_name: str
    p_risk: float = Field(..., ge=0.0, le=1.0)
    confidence: float = Field(..., ge=0.0, le=1.0)
    reason_uk: str = ""
    flags: list[str] = Field(default_factory=list)


class RiskJuryDecision(BaseModel):
    verdict: RiskVerdictLiteral
    risk_score: float = Field(..., ge=0.0, le=1.0)
    ralc_uah: float = Field(..., ge=0.0)
    risk_profile: RiskProfile
    rule_triggered: str
    badge_uk: str
    requires_vision_check: bool = False
    requires_browser_check: bool = False
    juror_votes: list[RiskJurorVote] = Field(default_factory=list)
    flags: list[str] = Field(default_factory=list)


def compute_ralc(
    landed_uah: float,
    risk_score: float,
    risk_aversion_k: float = 0.45,
) -> float:
    """Deterministic Risk-Adjusted Landed Cost (RALC)."""
    return round(
        max(0.0, float(landed_uah))
        * (1.0 + max(0.0, float(risk_aversion_k)) * _clamp(risk_score)),
        2,
    )


def classify_risk_profile(risk_score: float) -> RiskProfile:
    """Classify scalar risk_score [0..1] into LOW_RISK / BALANCED_RALC / AGGRESSIVE."""
    score = _clamp(risk_score)
    if score < 0.28:
        return "LOW_RISK"
    if score <= 0.55:
        return "BALANCED_RALC"
    return "AGGRESSIVE"


def _cohort_median_bucket(cohort_median_uah: Optional[float]) -> str:
    if cohort_median_uah is None or float(cohort_median_uah) <= 0.0:
        return "0"
    val = float(cohort_median_uah)
    if val < 500.0:
        return str(int(round(val / 10.0) * 10))
    return str(int(round(val / 50.0) * 50))


def compute_risk_cache_key(
    task_id: str,
    offer_id: str,
    title: str,
    landed_uah: float | int | str,
    store_name: str = "",
    orders_or_reviews: int = 0,
    cohort_median_uah: Optional[float] = None,
) -> str:
    """Compute deterministic SHA-256 cache key for offer risk verdicts."""
    try:
        landed_norm = f"{float(landed_uah):.2f}"
    except (TypeError, ValueError):
        landed_norm = str(landed_uah or "0.00")
    bucket = _cohort_median_bucket(cohort_median_uah)
    raw = (
        f"{task_id}|{offer_id}|{title}|{landed_norm}|"
        f"{store_name or ''}|{int(orders_or_reviews or 0)}|{bucket}"
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class RiskJevAdapter:
    """
    Fail-open System-1 adapter for Fraud & Risk `noul` binary decisions via:
      1. Strands Decider (`OMNI_RISK_JEV_URL` or `OMNI_JEV_DECIDER_URL`, `/v1/decisions`).
      2. Local Ollama (`OMNI_LOCAL_VERIFIER_URL` or `OMNI_OLLAMA_URL`, default
         `http://127.0.0.1:11434/api/chat`, model `OMNI_RISK_JEV_MODEL` / `OMNI_JEV_MODEL` / `gemma4:e2b`).
    Respects `check_battery_guard()` and never crashes on network/timeout/malformed JSON.
    """

    def __init__(
        self,
        *,
        ollama_url: Optional[str] = None,
        ollama_model: Optional[str] = None,
        decider_url: Optional[str] = None,
        enabled: Optional[bool] = None,
        timeout_seconds: float = 8.0,
        num_thread: int = 6,
        keep_alive: str = "2m",
        use_battery_guard: bool = True,
        min_battery_pct: int = 25,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        if ollama_url is not None:
            raw_ollama = ollama_url.strip()
        else:
            raw_ollama = (
                os.environ.get("OMNI_LOCAL_VERIFIER_URL")
                or os.environ.get("OMNI_OLLAMA_URL")
                or DEFAULT_OLLAMA_CHAT_URL
            ).strip()
        if raw_ollama and not raw_ollama.endswith("/api/chat"):
            raw_ollama = raw_ollama.rstrip("/") + "/api/chat"
        self.ollama_url = raw_ollama or DEFAULT_OLLAMA_CHAT_URL

        if ollama_model is not None:
            raw_model = ollama_model.strip()
        else:
            raw_model = (
                os.environ.get("OMNI_RISK_JEV_MODEL")
                or os.environ.get("OMNI_JEV_MODEL")
                or DEFAULT_OLLAMA_MODEL
            ).strip()
        self.ollama_model = raw_model or DEFAULT_OLLAMA_MODEL

        if decider_url is not None:
            raw_decider = decider_url.strip()
        else:
            raw_decider = (
                os.environ.get("OMNI_RISK_JEV_URL")
                or os.environ.get("OMNI_JEV_DECIDER_URL")
                or ""
            ).strip()
        if raw_decider and not raw_decider.endswith("/v1/decisions"):
            raw_decider = raw_decider.rstrip("/") + "/v1/decisions"
        self.decider_url = raw_decider

        if enabled is not None:
            self.enabled = bool(enabled)
        else:
            env_flag = (
                os.environ.get("OMNI_RISK_JEV_ENABLED")
                or os.environ.get("OMNI_JEV_ENABLED")
                or "1"
            ).strip().lower()
            self.enabled = env_flag not in ("0", "false", "no", "off")

        self.timeout_seconds = float(timeout_seconds)
        self.num_thread = int(num_thread)
        self.keep_alive = keep_alive
        self.use_battery_guard = bool(use_battery_guard)
        self.min_battery_pct = int(min_battery_pct)
        self.transport = transport

    @staticmethod
    def _parse_noul_value(raw: Any) -> tuple[float, float]:
        """Parse a `noul` risk entry into (p_yes_risk_raw, confidence_raw)."""
        if isinstance(raw, bool):
            return (0.95 if raw else 0.05), 0.90
        if isinstance(raw, (int, float)):
            p = _clamp(float(raw))
            return p, _clamp(abs(p - 0.5) * 2.0, 0.4, 0.95)
        if isinstance(raw, str):
            s = raw.strip().lower()
            if s in ("yes", "true", "1", "так", "risk", "fraud"):
                return 0.92, 0.85
            if s in ("no", "false", "0", "ні", "clean", "safe"):
                return 0.08, 0.85
            try:
                p = _clamp(float(s))
                return p, _clamp(abs(p - 0.5) * 2.0, 0.4, 0.95)
            except ValueError:
                return 0.5, 0.0
        if isinstance(raw, dict):
            if "p_risk" in raw:
                p = _clamp(float(raw["p_risk"]))
                conf = _clamp(float(raw.get("confidence", max(0.5, abs(p - 0.5) * 2.0))))
                return p, conf
            if "p_yes" in raw:
                p = _clamp(float(raw["p_yes"]))
                conf = _clamp(float(raw.get("confidence", max(0.5, abs(p - 0.5) * 2.0))))
                return p, conf
            if "yes" in raw and isinstance(raw["yes"], (int, float)):
                p = _clamp(float(raw["yes"]))
                conf = _clamp(float(raw.get("confidence", max(0.5, abs(p - 0.5) * 2.0))))
                return p, conf

            ans = raw.get("answer", raw.get("value", raw.get("decision")))
            prob_val = raw.get("probability", raw.get("prob", raw.get("confidence")))
            if ans is not None:
                ans_yes, ans_conf = RiskJevAdapter._parse_noul_value(ans)
                if isinstance(prob_val, (int, float)):
                    pv = _clamp(float(prob_val))
                    if ans_yes >= 0.5:
                        p = pv if pv >= 0.5 else 1.0 - pv
                    else:
                        p = 1.0 - pv if pv >= 0.5 else pv
                    return _clamp(p), _clamp(max(pv, 1.0 - pv))
                return ans_yes, ans_conf
            if isinstance(prob_val, (int, float)):
                p = _clamp(float(prob_val))
                return p, _clamp(abs(p - 0.5) * 2.0, 0.4, 0.95)
        return 0.5, 0.0

    @classmethod
    def calibrate_noul_responses(
        cls,
        raw_answers: dict[str, Any],
        *,
        source: str,
        model: str,
    ) -> Optional[dict[str, Any]]:
        if not isinstance(raw_answers, dict) or not raw_answers:
            return None

        weights = {
            "is_sku_bait_price": 0.25,
            "is_counterfeit_or_clone_risk": 0.25,
            "is_refurb_disguised_as_new": 0.15,
            "is_region_or_spec_trap": 0.15,
            "is_seller_or_listing_suspicious": 0.20,
        }

        calibrated: dict[str, dict[str, float]] = {}
        weighted_sum = 0.0
        weight_total = 0.0
        probs: list[float] = []
        confs: list[float] = []
        flags: list[str] = []

        for qid in RISK_JEV_QUESTION_IDS:
            if qid not in raw_answers:
                continue
            p_raw, conf_raw = cls._parse_noul_value(raw_answers[qid])
            p_cal = round(0.02 + 0.96 * p_raw, 4)
            calibrated[qid] = {"p_risk": p_cal, "confidence": round(conf_raw, 4)}
            probs.append(p_cal)
            confs.append(conf_raw)
            w = weights.get(qid, 0.20)
            weighted_sum += p_cal * w
            weight_total += w
            if p_cal >= 0.70:
                flags.append(f"RISK_JEV:{qid}")

        if not probs or weight_total <= 0.0:
            return None

        weighted_mean = weighted_sum / weight_total
        max_p = max(probs)
        # Noisy-OR risk aggregation: max + weighted mean so a single severe fraud signal stands out
        p_risk = _clamp(
            0.75 * max_p + 0.25 * weighted_mean
            if max_p >= 0.70
            else 0.40 * max_p + 0.60 * weighted_mean
        )
        avg_conf = _clamp(sum(confs) / len(confs))

        return {
            "source": source,
            "model": model,
            "questions": calibrated,
            "p_risk": round(p_risk, 4),
            "confidence": round(avg_conf, 4),
            "flags": flags,
        }

    @staticmethod
    def _build_state_and_questions(
        offer: NormalizedOffer,
        task_ctx: dict[str, Any],
        *,
        cohort_median_uah: Optional[float] = None,
    ) -> tuple[dict[str, Any], list[dict[str, str]]]:
        landed_uah = float(offer.landed_cost.realistic_landed_uah or offer.price_raw or 0.0)
        discount_pct = None
        if cohort_median_uah and cohort_median_uah > 0:
            discount_pct = round(((cohort_median_uah - landed_uah) / cohort_median_uah) * 100.0, 1)

        state = {
            "task_id": task_ctx["task_id"],
            "query": task_ctx["raw_query"],
            "canonical_mpns": task_ctx["canonical_mpns"],
            "offer_id": offer.offer_id,
            "title": offer.title,
            "channel": offer.channel,
            "route_country": offer.route_country,
            "store_name": offer.store_name,
            "trust_tier": offer.trust_tier.value,
            "seller_rating": offer.seller_rating,
            "orders_or_reviews": offer.orders_or_reviews,
            "price_raw": offer.price_raw,
            "currency": offer.currency,
            "realistic_landed_uah": landed_uah,
            "cohort_median_uah": cohort_median_uah,
            "discount_vs_median_pct": discount_pct,
            "condition": offer.condition.code.value,
            "specs": offer.specs,
        }
        questions = [
            {
                "id": "is_sku_bait_price",
                "type": "noul",
                "prompt": "Is this listing's price suspiciously low bait-and-switch or wrong-SKU pricing compared to normal market value?",
            },
            {
                "id": "is_counterfeit_or_clone_risk",
                "type": "noul",
                "prompt": "Does this listing show signs of being a counterfeit, replica, fake, or unbranded clone?",
            },
            {
                "id": "is_refurb_disguised_as_new",
                "type": "noul",
                "prompt": "Is there a risk this offer is refurbished, used, or open-box disguised as brand new?",
            },
            {
                "id": "is_region_or_spec_trap",
                "type": "noul",
                "prompt": "Does this listing contain a region/voltage/plug/model specification trap (e.g. 110V, CN-only, multi-model spam)?",
            },
            {
                "id": "is_seller_or_listing_suspicious",
                "type": "noul",
                "prompt": "Is the seller or listing itself suspicious (burner shop name, zero orders, SEO spam, non-escrow prepayment)?",
            },
        ]
        return state, questions

    @staticmethod
    def _extract_decider_answers(data: Any) -> dict[str, Any]:
        if not isinstance(data, dict):
            return {}
        for key in ("decisions", "answers", "results"):
            container = data.get(key)
            if isinstance(container, dict):
                return container
            if isinstance(container, list):
                out: dict[str, Any] = {}
                for item in container:
                    if isinstance(item, dict) and item.get("id"):
                        out[str(item["id"])] = item
                if out:
                    return out
        return {qid: data[qid] for qid in RISK_JEV_QUESTION_IDS if qid in data}

    @staticmethod
    def _parse_json_content(text: str) -> Optional[dict[str, Any]]:
        cleaned = (text or "").strip()
        if not cleaned:
            return None
        if cleaned.startswith("```"):
            cleaned = re.sub(
                r"^```(?:json)?\s*|\s*```$",
                "",
                cleaned,
                flags=re.IGNORECASE | re.DOTALL,
            ).strip()
        try:
            parsed = json.loads(cleaned)
            return parsed if isinstance(parsed, dict) else None
        except json.JSONDecodeError:
            m = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
            if m:
                try:
                    parsed = json.loads(m.group(0))
                    return parsed if isinstance(parsed, dict) else None
                except json.JSONDecodeError:
                    return None
        return None

    async def evaluate(
        self,
        offer: NormalizedOffer,
        task: ShoppingTask | dict[str, Any],
        *,
        cohort_median_uah: Optional[float] = None,
        task_meta: Optional[dict[str, Any]] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> Optional[dict[str, Any]]:
        """
        Evaluate fraud/risk signals using Strands Decider or local Ollama.
        Strictly fail-open: returns None when disabled/unreachable/malformed,
        and neutral confidence=0.0 dict when battery guard triggers.
        """
        if not self.enabled:
            return None

        if self.use_battery_guard:
            battery_ok, battery_msg = check_battery_guard(self.min_battery_pct)
            if not battery_ok:
                return {
                    "source": "battery_guard",
                    "model": self.ollama_model,
                    "questions": {
                        qid: {"p_risk": 0.5, "confidence": 0.0}
                        for qid in RISK_JEV_QUESTION_IDS
                    },
                    "p_risk": 0.5,
                    "confidence": 0.0,
                    "flags": ["risk_jev_battery_guard"],
                    "reason": battery_msg,
                }

        task_ctx = _extract_task_context(task, task_meta=task_meta)
        active_transport = transport if transport is not None else self.transport
        state, questions = self._build_state_and_questions(
            offer,
            task_ctx,
            cohort_median_uah=cohort_median_uah,
        )

        try:
            async with httpx.AsyncClient(
                timeout=self.timeout_seconds,
                transport=active_transport,
            ) as client:
                if self.decider_url:
                    resp = await client.post(
                        self.decider_url,
                        json={"state": state, "questions": questions},
                    )
                    resp.raise_for_status()
                    data = resp.json()
                    answers = self._extract_decider_answers(data)
                    return self.calibrate_noul_responses(
                        answers,
                        source="strands_decider_v2",
                        model=str(data.get("model") or "strands-decider-v2"),
                    )

                prompt_payload = {
                    "task_state": {
                        "query": state["query"],
                        "canonical_mpns": state["canonical_mpns"],
                    },
                    "offer": {
                        "title": state["title"],
                        "channel": state["channel"],
                        "route_country": state["route_country"],
                        "store_name": state["store_name"],
                        "seller_rating": state["seller_rating"],
                        "orders_or_reviews": state["orders_or_reviews"],
                        "price_uah": state["realistic_landed_uah"],
                        "cohort_median_uah": state["cohort_median_uah"],
                        "discount_vs_median_pct": state["discount_vs_median_pct"],
                        "specs": state["specs"],
                    },
                    "noul_questions": [
                        {"id": q["id"], "type": q["type"], "question": q["prompt"]}
                        for q in questions
                    ],
                    "output_schema": {
                        qid: {"answer": "yes|no", "confidence": "0.0..1.0"}
                        for qid in RISK_JEV_QUESTION_IDS
                    },
                }
                ollama_body = {
                    "model": self.ollama_model,
                    "stream": False,
                    "format": "json",
                    "keep_alive": self.keep_alive,
                    "options": {
                        "num_thread": self.num_thread,
                        "temperature": 0.0,
                    },
                    "messages": [
                        {
                            "role": "system",
                            "content": (
                                "You are a strict System-1 e-commerce fraud & risk verifier. "
                                "Answer each typed `noul` (yes=risk present, no=safe) question in JSON format only."
                            ),
                        },
                        {
                            "role": "user",
                            "content": json.dumps(prompt_payload, ensure_ascii=False),
                        },
                    ],
                }
                resp = await client.post(self.ollama_url, json=ollama_body)
                resp.raise_for_status()
                data = resp.json()
                raw_text = (
                    (data.get("message") or {}).get("content")
                    or data.get("response")
                    or ""
                )
                parsed = self._parse_json_content(raw_text)
                if parsed is None:
                    return None
                answers = self._extract_decider_answers(parsed)
                return self.calibrate_noul_responses(
                    answers,
                    source="ollama_local",
                    model=str(data.get("model") or self.ollama_model),
                )
        except Exception:
            return None


class SellerReputationJuror:
    """
    Juror 1: Bayesian-smoothed seller trust from `seller_rating` (0..5 or 0..100%),
    `orders_or_reviews`, `trust_tier`, `store_name`, and `channel`.
    """

    name = "SellerReputationJuror"

    _BURNER_SHOP_RE = re.compile(
        r"\b(?:shop\d{5,}|store\d{5,}|global\d+)\b",
        re.IGNORECASE,
    )
    _OFFICIAL_STORE_TOKENS = (
        "official",
        "choice",
        "authorized",
        "brand store",
        "фірмовий",
        "офіційний",
    )
    _TIER1_CHANNELS = {"amazon_de", "amazon_us", "amazon_pl", "rozetka", "apple"}

    @staticmethod
    def _normalize_rating(seller_rating: Optional[float]) -> Optional[float]:
        if seller_rating is None:
            return None
        r = float(seller_rating)
        if r < 0.0:
            return 0.0
        if r <= 5.0:
            return _clamp(r / 5.0)
        return _clamp(r / 100.0)

    def evaluate(
        self,
        offer: NormalizedOffer,
        task: ShoppingTask | dict[str, Any],
    ) -> RiskJurorVote:
        del task
        ch = (offer.channel or "").strip().lower()
        store = (offer.store_name or "").strip()
        orders = max(0, int(offer.orders_or_reviews or 0))
        rating_norm = self._normalize_rating(offer.seller_rating)
        specs = offer.specs or {}

        if offer.trust_tier == ChannelTrustTier.TIER_1_OFFICIAL or ch in self._TIER1_CHANNELS:
            prior_trust = 0.88
            prior_weight = 15.0
        elif offer.trust_tier == ChannelTrustTier.TIER_2_ESCROW:
            prior_trust = 0.72
            prior_weight = 10.0
        else:
            prior_trust = 0.45
            prior_weight = 8.0

        obs_trust = rating_norm if rating_norm is not None else prior_trust
        n_eff = float(orders) if orders > 0 else (2.0 if rating_norm is not None else 0.0)
        smoothed_trust = (prior_weight * prior_trust + n_eff * obs_trust) / (prior_weight + n_eff)

        p_risk = _clamp(1.0 - smoothed_trust, 0.03, 0.90)
        confidence = 0.78 if (rating_norm is not None or orders > 0) else 0.68
        flags: list[str] = []
        reasons: list[str] = []

        is_burner = bool(store and self._BURNER_SHOP_RE.search(store))
        if is_burner:
            flags.append("burner_shop_name")
            p_risk = max(p_risk, 0.93 if orders == 0 else 0.78)
            confidence = max(confidence, 0.90)
            reasons.append(f"одноденна назва магазину ({store})")

        is_trusted_badge = (
            offer.trust_tier == ChannelTrustTier.TIER_1_OFFICIAL
            or ch in self._TIER1_CHANNELS
            or any(tok in store.lower() for tok in self._OFFICIAL_STORE_TOKENS)
            or bool(specs.get("is_official"))
            or bool(specs.get("is_choice"))
            or (
                offer.trust_tier == ChannelTrustTier.TIER_2_ESCROW
                and (orders >= 50 or bool(specs.get("prom_payment")))
                and (rating_norm is None or rating_norm >= 0.88)
            )
        )

        is_marketplace = "aliexpress" in ch or ch in ("temu", "ebay", "olx", "prom")
        if orders == 0 and not is_trusted_badge:
            if (not store and "aliexpress" in ch) or offer.trust_tier == ChannelTrustTier.TIER_3_UNVERIFIED or is_burner:
                flags.append("zero_orders_unverified")
                p_risk = max(p_risk, 0.93 if is_burner else 0.76)
                confidence = max(confidence, 0.86)
                reasons.append("нуль замовлень у неперевіреного продавця")
            elif is_marketplace:
                flags.append("zero_orders_unverified")
                p_risk = max(p_risk, 0.68)
                confidence = max(confidence, 0.80)
                reasons.append("продавець без підтверджених замовлень")

        low_rating_threshold = 0.88 if ("aliexpress" in ch or ch == "ebay") else 0.78
        if rating_norm is not None and rating_norm < low_rating_threshold:
            flags.append("low_seller_rating")
            if rating_norm < 0.70:
                p_risk = max(p_risk, 0.84)
            elif rating_norm < 0.80:
                p_risk = max(p_risk, 0.70)
            else:
                p_risk = max(p_risk, 0.58)
            confidence = max(confidence, 0.86)
            reasons.append(f"низький рейтинг продавця ({rating_norm:.0%})")

        if is_trusted_badge and "burner_shop_name" not in flags and "low_seller_rating" not in flags:
            flags.append("official_or_tier1_trusted")
            if offer.trust_tier == ChannelTrustTier.TIER_1_OFFICIAL or ch in self._TIER1_CHANNELS or bool(specs.get("is_official")):
                p_risk = min(p_risk, 0.12)
            else:
                p_risk = min(p_risk, 0.18)
            confidence = max(confidence, 0.90)
            reasons.append("офіційний або перевірений канал/магазин")

        reason_uk = "; ".join(reasons) if reasons else f"Репутація продавця в межах норми (ризик {p_risk:.2f})"
        return RiskJurorVote(
            juror_name=self.name,
            p_risk=round(_clamp(p_risk), 4),
            confidence=round(_clamp(confidence), 4),
            reason_uk=reason_uk,
            flags=flags,
        )


class BaitSwitchPriceJuror:
    """
    Juror 2: Compares `realistic_landed_uah` against cohort median price
    to detect extreme bait-and-switch pricing.
    """

    name = "BaitSwitchPriceJuror"

    def evaluate(
        self,
        offer: NormalizedOffer,
        task: ShoppingTask | dict[str, Any],
        *,
        cohort_median_uah: Optional[float] = None,
    ) -> RiskJurorVote:
        del task
        landed = float(offer.landed_cost.realistic_landed_uah or offer.price_raw or 0.0)
        if landed <= 0.0:
            return RiskJurorVote(
                juror_name=self.name,
                p_risk=0.95,
                confidence=0.95,
                reason_uk="Нульова або некоректна ціна доставки/товару",
                flags=["invalid_zero_price"],
            )

        if cohort_median_uah is None or float(cohort_median_uah) <= 0.0:
            return RiskJurorVote(
                juror_name=self.name,
                p_risk=0.12,
                confidence=0.45,
                reason_uk="Немає медіани когорти для перевірки демпінгу",
                flags=[],
            )

        median = float(cohort_median_uah)
        drop_pct = (median - landed) / median

        flags: list[str] = []
        if drop_pct >= 0.78:
            p_risk = 0.85 + 0.10 * _clamp((drop_pct - 0.78) / 0.12)
            confidence = 0.90
            flags.append("extreme_bait_price_drop")
            reason_uk = (
                f"Екстремальний ціновий демпінг (-{drop_pct:.0%} від медіани {median:.0f} ₴; "
                "високий ризик bait-and-switch)"
            )
        elif drop_pct >= 0.70:
            p_risk = 0.48 + 0.20 * _clamp((drop_pct - 0.70) / 0.08)
            confidence = 0.80
            flags.append("suspicious_low_price_bait")
            reason_uk = f"Підозріло низька ціна (-{drop_pct:.0%} від медіани {median:.0f} ₴ — потрібна верифікація)"
        elif drop_pct >= 0.15:
            p_risk = 0.06 + 0.12 * _clamp((drop_pct - 0.15) / 0.55)
            confidence = 0.80
            reason_uk = f"Вигідна знижка (-{drop_pct:.0%} від медіани {median:.0f} ₴)"
        else:
            p_risk = 0.05
            confidence = 0.82
            reason_uk = f"Ціна {landed:.0f} ₴ відповідає ринковій медіані ({median:.0f} ₴)"

        return RiskJurorVote(
            juror_name=self.name,
            p_risk=round(_clamp(p_risk), 4),
            confidence=round(_clamp(confidence), 4),
            reason_uk=reason_uk,
            flags=flags,
        )


class TitleSpamJuror:
    """
    Juror 3: Detects SEO keyword stuffing, multi-brand stuffing, conflicting specs,
    and missing expected MPNs in generic listings.
    """

    name = "TitleSpamJuror"

    _BRAND_FAMILIES: dict[str, tuple[str, ...]] = {
        "apple": ("apple", "iphone", "ipad", "macbook", "airpods"),
        "samsung": ("samsung", "galaxy"),
        "google": ("google", "pixel"),
        "xiaomi": ("xiaomi", "redmi", "poco"),
        "huawei": ("huawei", "honor"),
        "oneplus": ("oneplus",),
        "oppo": ("oppo",),
        "vivo": ("vivo",),
        "realme": ("realme",),
        "motorola": ("motorola", "moto"),
        "sony": ("sony", "xperia"),
        "nokia": ("nokia",),
        "asus": ("asus", "zenfone", "rog"),
        "lenovo": ("lenovo", "thinkpad"),
        "dell": ("dell",),
        "hp": ("hp",),
        "lg": ("lg",),
        "bosch": ("bosch",),
        "makita": ("makita",),
        "dewalt": ("dewalt",),
        "milwaukee": ("milwaukee",),
    }

    _MODEL_TOKEN_RE = re.compile(
        r"\b(?:iphone\s*\d+|galaxy\s*s?\d+|s\d{2}|pixel\s*\d+|redmi\s*(?:note\s*)?\d+|poco\s*[a-z]?\d+)\b",
        re.IGNORECASE,
    )
    _CONFLICT_VOLTAGE_RE = re.compile(
        r"(?=.*\b110\s*v\b)(?=.*\b220\s*v\b)(?!.*\b100\s*[-–/]\s*240\s*v\b)(?!.*\b110\s*[-–/]\s*240\s*v\b)",
        re.IGNORECASE,
    )
    _UNIVERSAL_SPAM_RE = re.compile(
        r"\b(?:universal\s+for\s+all|fit\s+all\s+models|for\s+all\s+phones|для\s+всіх\s+моделей|підходить\s+для\s+всіх)\b",
        re.IGNORECASE,
    )

    @staticmethod
    def _norm_mpn(text: str) -> str:
        return re.sub(r"[^A-Z0-9]", "", (text or "").upper())

    def evaluate(
        self,
        offer: NormalizedOffer,
        task: ShoppingTask | dict[str, Any],
    ) -> RiskJurorVote:
        task_ctx = _extract_task_context(task)
        title = offer.title or ""
        low = title.lower()

        flags: list[str] = []
        reasons: list[str] = []
        p_risk = 0.04
        confidence = 0.84

        # 1. Multi-brand / multi-device stuffing
        matched_brands: set[str] = set()
        for family, keywords in self._BRAND_FAMILIES.items():
            for kw in keywords:
                if re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", low):
                    matched_brands.add(family)
                    break

        model_hits = len(set(m.lower() for m in self._MODEL_TOKEN_RE.findall(title)))
        # Also count standalone numeric series like "15 16" after iPhone or "9 10" after Pixel
        series_nums = re.findall(r"(?<=\biphone\s)\d+(?:\s+\d+)+|(?<=\bpixel\s)\d+(?:\s+\d+)+", low)
        extra_models = sum(max(0, len(s.split()) - 1) for s in series_nums)
        total_model_mentions = model_hits + extra_models

        if len(matched_brands) >= 4 or (len(matched_brands) >= 3 and total_model_mentions >= 4):
            flags.append("multi_brand_stuffing")
            flags.append("seo_title_spam")
            p_risk = max(p_risk, 0.92 if (len(matched_brands) >= 4 and total_model_mentions >= 4) else 0.86)
            confidence = max(confidence, 0.88)
            reasons.append(f"набивання несумісних брендів/моделей ({len(matched_brands)} брендів)")

        # 2. Structural SEO title spam (separators, conflicting specs, universal claims, repeats)
        sep_count = title.count("/") + title.count("|") + title.count(",")
        words = re.findall(r"[a-zA-Zа-яіїєґА-ЯІЇЄҐ0-9]{4,}", low)
        max_word_repeat = max((words.count(w) for w in set(words)), default=0)

        has_conflict_spec = bool(self._CONFLICT_VOLTAGE_RE.search(title) or self._UNIVERSAL_SPAM_RE.search(title))
        if sep_count >= 6 or (sep_count >= 4 and len(title) > 150) or max_word_repeat >= 3 or has_conflict_spec:
            if "seo_title_spam" not in flags:
                flags.append("seo_title_spam")
            p_risk = max(p_risk, 0.82 if has_conflict_spec or sep_count >= 7 else 0.74)
            confidence = max(confidence, 0.84)
            reasons.append("SEO-спам або суперечливі характеристики у назві")

        # 3. Missing expected canonical MPN
        canonical_mpns = [str(m).strip() for m in (task_ctx.get("canonical_mpns") or []) if str(m).strip()]
        if canonical_mpns:
            title_norm = self._norm_mpn(title)
            offer_mpns_norm = {self._norm_mpn(m) for m in (offer.mpn_codes or []) if m}
            mpn_matched = False
            for mpn in canonical_mpns:
                m_low = mpn.lower()
                m_norm = self._norm_mpn(mpn)
                if m_low in low or (m_norm and (m_norm in title_norm or m_norm in offer_mpns_norm)):
                    mpn_matched = True
                    break
            if not mpn_matched:
                flags.append("missing_expected_mpn")
                has_any_alnum_code = bool(offer_mpns_norm or re.search(r"\b[A-Z]{2,}[-]?[A-Z0-9]*\d{2,}\b", title))
                p_risk = max(p_risk, 0.68 if not has_any_alnum_code else 0.52)
                confidence = max(confidence, 0.80)
                reasons.append("відсутній очікуваний MPN моделі")

        reason_uk = "; ".join(reasons) if reasons else "Назва без ознак SEO-спаму чи підміни MPN"
        return RiskJurorVote(
            juror_name=self.name,
            p_risk=round(_clamp(p_risk), 4),
            confidence=round(_clamp(confidence), 4),
            reason_uk=reason_uk,
            flags=flags,
        )


class LogisticsCustomsRiskJuror:
    """
    Juror 4: Evaluates shipping uncertainty, €150 customs cliff/duty,
    logistics overhead, and non-escrow prepayment risks.
    """

    name = "LogisticsCustomsRiskJuror"

    _CROSS_BORDER_CHANNELS = {
        "aliexpress",
        "amazon_de",
        "amazon_us",
        "amazon_pl",
        "ebay",
        "allegro",
        "temu",
    }

    def evaluate(
        self,
        offer: NormalizedOffer,
        task: ShoppingTask | dict[str, Any],
    ) -> RiskJurorVote:
        del task
        specs = offer.specs or {}
        lc = offer.landed_cost
        ch = (offer.channel or "").strip().lower()
        route = (offer.route_country or lc.route_country or "UA").strip().upper()
        risk_flags_lc = {str(f).upper() for f in (getattr(lc, "risk_flags", None) or [])}

        flags: list[str] = []
        reasons: list[str] = []
        p_risk = 0.05
        confidence = 0.86

        is_cross_border = route != "UA" or ch in self._CROSS_BORDER_CHANNELS

        # 1. Estimated / unverified shipping
        if bool(specs.get("shipping_estimated")):
            flags.append("shipping_estimated_unverified")
            p_risk = max(p_risk, 0.62 if is_cross_border else 0.45)
            confidence = max(confidence, 0.85)
            reasons.append("вартість доставки оціночна і не підтверджена")

        # 2. Customs duty / VAT and €150 customs cliff
        customs_duty_vat = float(getattr(lc, "customs_duty_vat_uah", 0.0) or 0.0)
        customs_duty_extra = float(getattr(lc, "customs_duty_uah", 0.0) or specs.get("customs_duty_uah", 0.0) or 0.0)
        customs_vat_extra = float(getattr(lc, "customs_vat_uah", 0.0) or specs.get("customs_vat_uah", 0.0) or 0.0)
        total_customs = max(customs_duty_vat, customs_duty_extra + customs_vat_extra)

        customs_risk_flag = getattr(lc, "customs_risk_flag", None) or specs.get("customs_risk_flag")
        if total_customs > 0.0:
            flags.append("customs_duty_applies")
            p_risk = max(p_risk, 0.68 if "DOUBLE_VAT_WARNING" in risk_flags_lc else 0.56)
            confidence = max(confidence, 0.88)
            reasons.append(f"застосовується мито/ПДВ понад 150€ ({total_customs:.0f} ₴)")

        eur_rate = float(DEFAULT_FX_RATES_UAH.get("EUR", 45.5))
        origin_shipping = float(getattr(lc, "origin_shipping_uah", 0.0) or 0.0)
        forwarder_fee = float(getattr(lc, "forwarder_fee_uah", 0.0) or 0.0)
        local_escrow_ship = float(getattr(lc, "local_escrow_shipping_uah", 0.0) or 0.0)
        broker_fee = float(getattr(lc, "broker_fee_uah", 0.0) or 0.0)
        total_logistics = float(
            getattr(lc, "total_logistics_uah", 0.0)
            or (origin_shipping + forwarder_fee + local_escrow_ship + broker_fee)
        )
        realistic = float(getattr(lc, "realistic_landed_uah", 0.0) or 0.0)
        item_uah = float(
            getattr(lc, "item_price_uah", 0.0)
            or max(0.0, realistic - total_logistics - total_customs)
        )
        est_eur = item_uah / eur_rate if eur_rate > 0 else 0.0

        if (
            "BORDERLINE_150EUR_FX_RISK" in risk_flags_lc
            or bool(customs_risk_flag)
            or (is_cross_border and total_customs <= 0.0 and 135.0 <= est_eur <= 155.0)
        ):
            flags.append("customs_cliff_warning")
            p_risk = max(p_risk, 0.58)
            confidence = max(confidence, 0.85)
            reasons.append("близько до митного порогу 150€ (ризик коливання курсу)")

        # 3. OLX / non-escrow prepayment risk
        prepayment_only = bool(specs.get("prepayment_only"))
        olx_escrow_ok = bool(specs.get("olx_delivery") or specs.get("escrow"))
        if ("olx" in ch and not olx_escrow_ok) or (
            prepayment_only and offer.trust_tier != ChannelTrustTier.TIER_1_OFFICIAL
        ):
            flags.append("no_escrow_risk")
            if prepayment_only and "olx" in ch:
                p_risk = max(p_risk, 0.84)
            elif prepayment_only or offer.trust_tier == ChannelTrustTier.TIER_3_UNVERIFIED:
                p_risk = max(p_risk, 0.74)
            else:
                p_risk = max(p_risk, 0.64)
            confidence = max(confidence, 0.88)
            reasons.append("ризик відсутності ескроу / передоплати (OLX або прямий переказ)")

        # 4. High logistics overhead
        if (item_uah > 0.0 and total_logistics > 0.40 * item_uah) or "DEAD_ZONE_UNPROFITABLE" in risk_flags_lc:
            flags.append("high_logistics_overhead")
            p_risk = max(p_risk, 0.52)
            reasons.append("висока частка логістики у повній вартості")

        # 5. Reward safe local UA escrow/official channels
        if (
            route == "UA"
            and "olx" not in ch
            and not prepayment_only
            and not bool(specs.get("shipping_estimated"))
            and offer.trust_tier in (ChannelTrustTier.TIER_1_OFFICIAL, ChannelTrustTier.TIER_2_ESCROW)
            and not flags
        ):
            flags.append("local_ua_escrow_safe")
            p_risk = min(p_risk, 0.06)
            confidence = max(confidence, 0.88)
            reasons.append("безпечна локальна доставка по Україні з гарантією/ескроу")

        reason_uk = "; ".join(reasons) if reasons else "Логістичні та митні ризики в межах норми"
        return RiskJurorVote(
            juror_name=self.name,
            p_risk=round(_clamp(p_risk), 4),
            confidence=round(_clamp(confidence), 4),
            reason_uk=reason_uk,
            flags=flags,
        )


class RiskJevJuror:
    """
    Juror 5: System-1 Risk-Jev `noul` juror via `RiskJevAdapter`.
    Fails open with neutral `p_risk=0.25, confidence=0.0, flags=["risk_jev_offline"]`
    whenever the adapter is offline, disabled, or blocked by Battery Guard.
    """

    name = "RiskJevJuror"

    def __init__(self, adapter: Optional[RiskJevAdapter] = None) -> None:
        self.adapter = adapter or RiskJevAdapter()

    async def evaluate(
        self,
        offer: NormalizedOffer,
        task: ShoppingTask | dict[str, Any],
        *,
        cohort_median_uah: Optional[float] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> RiskJurorVote:
        res = await self.adapter.evaluate(
            offer,
            task,
            cohort_median_uah=cohort_median_uah,
            transport=transport,
        )
        if res is None:
            return RiskJurorVote(
                juror_name=self.name,
                p_risk=0.25,
                confidence=0.0,
                reason_uk="Risk-Jev офлайн — нейтральне утримання (fail-open)",
                flags=["risk_jev_offline"],
            )

        if float(res.get("confidence", 0.0)) <= 0.0:
            flags = list(res.get("flags") or ["risk_jev_battery_guard"])
            return RiskJurorVote(
                juror_name=self.name,
                p_risk=0.25,
                confidence=0.0,
                reason_uk=f"Risk-Jev призупинено ({res.get('reason') or 'Battery Guard'})",
                flags=flags,
            )

        p_risk = float(res["p_risk"])
        confidence = float(res["confidence"])
        flags = list(res.get("flags") or [])
        src = res.get("source", "risk_jev")
        model = res.get("model", "")
        if flags:
            reason_uk = f"Risk-Jev ({src}/{model}): виявлено ризик ({', '.join(flags)})"
        else:
            reason_uk = f"Risk-Jev ({src}/{model}): усі 5 антифрод-перевірок пройдені (p_risk={p_risk:.2f})"

        return RiskJurorVote(
            juror_name=self.name,
            p_risk=round(_clamp(p_risk), 4),
            confidence=round(_clamp(confidence), 4),
            reason_uk=reason_uk,
            flags=flags,
        )


class FraudRiskJury:
    """
    Sprint 13 Panel B: 5-Juror Anti-Fraud & Risk Jury + Risk-Jev + RALC + SQLite WAL Cache.
    """

    def __init__(
        self,
        *,
        db_path: str | Path = Path("data") / "shopping_hub.db",
        risk_jev_adapter: Optional[RiskJevAdapter] = None,
        cache_ttl_days: int = 7,
        use_battery_guard: bool = True,
        min_battery_pct: int = 25,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self.db_path = str(db_path)
        self.cache_ttl_days = int(cache_ttl_days)
        self.use_battery_guard = bool(use_battery_guard)
        self.min_battery_pct = int(min_battery_pct)
        self.transport = transport
        self._mem_conn: Optional[sqlite3.Connection] = None

        self.seller_juror = SellerReputationJuror()
        self.bait_price_juror = BaitSwitchPriceJuror()
        self.title_spam_juror = TitleSpamJuror()
        self.logistics_juror = LogisticsCustomsRiskJuror()
        self.risk_jev_adapter = risk_jev_adapter or RiskJevAdapter(
            use_battery_guard=self.use_battery_guard,
            min_battery_pct=self.min_battery_pct,
            transport=transport,
        )
        self.risk_jev_juror = RiskJevJuror(adapter=self.risk_jev_adapter)

        self.last_cache_hit: bool = False
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        if self.db_path == ":memory:":
            if self._mem_conn is None:
                self._mem_conn = sqlite3.connect(":memory:", check_same_thread=False)
            return self._mem_conn
        conn = sqlite3.connect(self.db_path)
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def close(self) -> None:
        if self._mem_conn is not None:
            self._mem_conn.close()
            self._mem_conn = None

    def _init_db(self) -> None:
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        conn = self._connect()
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS offer_risk_verdicts (
                    cache_key TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    offer_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    landed_uah REAL NOT NULL,
                    store_name TEXT NOT NULL DEFAULT '',
                    orders_or_reviews INTEGER NOT NULL DEFAULT 0,
                    cohort_median_bucket TEXT NOT NULL DEFAULT '0',
                    verdict TEXT NOT NULL,
                    risk_score REAL NOT NULL,
                    ralc_uah REAL NOT NULL,
                    risk_profile TEXT NOT NULL,
                    rule_triggered TEXT NOT NULL,
                    badge_uk TEXT NOT NULL DEFAULT '',
                    decision_json TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            conn.commit()
        finally:
            if self.db_path != ":memory:":
                conn.close()

    def _get_cached(self, cache_key: str) -> Optional[RiskJuryDecision]:
        conn = self._connect()
        try:
            if self.cache_ttl_days > 0:
                cur = conn.execute(
                    """
                    SELECT decision_json FROM offer_risk_verdicts
                    WHERE cache_key = ?
                      AND created_at >= datetime('now', ?)
                    """,
                    (cache_key, f"-{int(self.cache_ttl_days)} days"),
                )
            else:
                cur = conn.execute(
                    "SELECT decision_json FROM offer_risk_verdicts WHERE cache_key = ?",
                    (cache_key,),
                )
            row = cur.fetchone()
            if row:
                return RiskJuryDecision.model_validate_json(row[0])
        except Exception:
            return None
        finally:
            if self.db_path != ":memory:":
                conn.close()
        return None

    def _set_cached(
        self,
        cache_key: str,
        offer: NormalizedOffer,
        task_id: str,
        landed_uah: float,
        cohort_median_uah: Optional[float],
        decision: RiskJuryDecision,
    ) -> None:
        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT OR REPLACE INTO offer_risk_verdicts (
                    cache_key, task_id, offer_id, title, landed_uah,
                    store_name, orders_or_reviews, cohort_median_bucket,
                    verdict, risk_score, ralc_uah, risk_profile,
                    rule_triggered, badge_uk, decision_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cache_key,
                    task_id,
                    offer.offer_id,
                    offer.title,
                    float(landed_uah),
                    offer.store_name or "",
                    int(offer.orders_or_reviews or 0),
                    _cohort_median_bucket(cohort_median_uah),
                    decision.verdict,
                    decision.risk_score,
                    decision.ralc_uah,
                    decision.risk_profile,
                    decision.rule_triggered,
                    decision.badge_uk,
                    decision.model_dump_json(),
                ),
            )
            conn.commit()
        finally:
            if self.db_path != ":memory:":
                conn.close()

    @staticmethod
    def apply_voting_rules(
        votes: list[RiskJurorVote],
        *,
        landed_uah: float,
        risk_aversion_k: float = 0.45,
    ) -> RiskJuryDecision:
        if not votes:
            risk_score = 0.25
            return RiskJuryDecision(
                verdict="LOW_RISK_PASS",
                risk_score=risk_score,
                ralc_uah=compute_ralc(landed_uah, risk_score, risk_aversion_k),
                risk_profile=classify_risk_profile(risk_score),
                rule_triggered="LOW_RISK_PASS",
                badge_uk="🛡️ Низький ризик",
                requires_vision_check=False,
                requires_browser_check=False,
                juror_votes=[],
                flags=[],
            )

        active = [v for v in votes if v.confidence > 0.0]
        if active:
            w_sum = sum(v.confidence for v in active)
            base_score = sum(v.p_risk * v.confidence for v in active) / w_sum
        else:
            base_score = sum(v.p_risk for v in votes) / len(votes)

        # Modest boost when BaitSwitchPriceJuror or RiskJevJuror detects high risk
        boost_candidates = [
            v.p_risk
            for v in active
            if v.juror_name in (BaitSwitchPriceJuror.name, RiskJevJuror.name)
            and v.p_risk >= 0.70
        ]
        boost = 0.08 * max(boost_candidates) if boost_candidates else 0.0
        risk_score = round(_clamp(base_score + boost), 4)
        ralc_uah = compute_ralc(landed_uah, risk_score, risk_aversion_k)
        risk_profile = classify_risk_profile(risk_score)

        all_flags: list[str] = []
        seen_flags: set[str] = set()
        for v in votes:
            for fl in v.flags:
                if fl not in seen_flags:
                    seen_flags.add(fl)
                    all_flags.append(fl)

        double_veto_count = sum(
            1 for v in votes if v.p_risk >= 0.92 and v.confidence >= 0.65
        )
        if double_veto_count >= 2:
            return RiskJuryDecision(
                verdict="FRAUD_REJECT",
                risk_score=risk_score,
                ralc_uah=ralc_uah,
                risk_profile=risk_profile,
                rule_triggered="DOUBLE_HIGH_RISK_VETO",
                badge_uk="🚫 Фрод/ризик відхилено",
                requires_vision_check=True,
                requires_browser_check=True,
                juror_votes=votes,
                flags=all_flags,
            )

        majority_fraud_count = sum(
            1 for v in votes if v.p_risk >= 0.70 and v.confidence >= 0.55
        )
        if majority_fraud_count >= 3:
            return RiskJuryDecision(
                verdict="FRAUD_REJECT",
                risk_score=risk_score,
                ralc_uah=ralc_uah,
                risk_profile=risk_profile,
                rule_triggered="MAJORITY_FRAUD_CONSENSUS",
                badge_uk="🚫 Фрод/ризик відхилено",
                requires_vision_check=True,
                requires_browser_check=True,
                juror_votes=votes,
                flags=all_flags,
            )

        single_high_risk = any(
            v.confidence > 0.0 and v.p_risk >= 0.85 for v in votes
        )
        if risk_score >= 0.55 or single_high_risk:
            return RiskJuryDecision(
                verdict="HIGH_RISK_REVIEW",
                risk_score=risk_score,
                ralc_uah=ralc_uah,
                risk_profile=risk_profile,
                rule_triggered="HIGH_RISK_REVIEW",
                badge_uk="🔥 Агресивний ризик",
                requires_vision_check=True,
                requires_browser_check=True,
                juror_votes=votes,
                flags=all_flags,
            )

        if risk_score >= 0.28:
            return RiskJuryDecision(
                verdict="MODERATE_RISK",
                risk_score=risk_score,
                ralc_uah=ralc_uah,
                risk_profile=risk_profile,
                rule_triggered="MODERATE_RISK",
                badge_uk="⚖️ Оптимальний RALC",
                requires_vision_check=True,
                requires_browser_check=False,
                juror_votes=votes,
                flags=all_flags,
            )

        return RiskJuryDecision(
            verdict="LOW_RISK_PASS",
            risk_score=risk_score,
            ralc_uah=ralc_uah,
            risk_profile=risk_profile,
            rule_triggered="LOW_RISK_PASS",
            badge_uk="🛡️ Низький ризик",
            requires_vision_check=False,
            requires_browser_check=False,
            juror_votes=votes,
            flags=all_flags,
        )

    async def evaluate_offer(
        self,
        offer: NormalizedOffer,
        task: ShoppingTask | dict[str, Any],
        *,
        cohort_median_uah: Optional[float] = None,
        risk_aversion_k: float = 0.45,
        force_refresh: bool = False,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        skip_risk_jev: bool = False,
        short_circuit_veto: bool = False,
    ) -> RiskJuryDecision:
        task_ctx = _extract_task_context(task)
        task_id = task_ctx["task_id"]
        landed_uah = float(offer.landed_cost.realistic_landed_uah or offer.price_raw or 0.0)
        cache_key = compute_risk_cache_key(
            task_id,
            offer.offer_id,
            offer.title,
            landed_uah,
            offer.store_name,
            offer.orders_or_reviews,
            cohort_median_uah,
        )

        if not force_refresh:
            cached = self._get_cached(cache_key)
            if cached is not None:
                self.last_cache_hit = True
                expected_ralc = compute_ralc(landed_uah, cached.risk_score, risk_aversion_k)
                if expected_ralc != cached.ralc_uah:
                    return cached.model_copy(update={"ralc_uah": expected_ralc})
                return cached
        self.last_cache_hit = False

        v_seller = self.seller_juror.evaluate(offer, task)
        v_bait = self.bait_price_juror.evaluate(
            offer,
            task,
            cohort_median_uah=cohort_median_uah,
        )
        v_title = self.title_spam_juror.evaluate(offer, task)
        v_logistics = self.logistics_juror.evaluate(offer, task)

        det_votes = [v_seller, v_bait, v_title, v_logistics]
        already_fraud = short_circuit_veto and (
            sum(1 for v in det_votes if v.p_risk >= 0.92 and v.confidence >= 0.65) >= 2
            or sum(1 for v in det_votes if v.p_risk >= 0.70 and v.confidence >= 0.55) >= 3
        )
        if already_fraud:
            v_jev = RiskJurorVote(
                juror_name=RiskJevJuror.name,
                p_risk=0.25,
                confidence=0.0,
                reason_uk="Risk-Jev пропущено: детерміноване антифрод-вето вже спрацювало",
                flags=["risk_jev_short_circuit_veto"],
            )
        elif skip_risk_jev:
            v_jev = RiskJurorVote(
                juror_name=RiskJevJuror.name,
                p_risk=0.25,
                confidence=0.0,
                reason_uk="Risk-Jev пропущено за лімітом батчу (поза ціновими лідерами)",
                flags=["risk_jev_batch_budget_skip"],
            )
        else:
            v_jev = await self.risk_jev_juror.evaluate(
                offer,
                task,
                cohort_median_uah=cohort_median_uah,
                transport=transport if transport is not None else self.transport,
            )

        votes = [v_seller, v_bait, v_title, v_logistics, v_jev]
        decision = self.apply_voting_rules(
            votes,
            landed_uah=landed_uah,
            risk_aversion_k=risk_aversion_k,
        )
        self._set_cached(
            cache_key,
            offer,
            task_id,
            landed_uah,
            cohort_median_uah,
            decision,
        )
        return decision

    async def evaluate_offers(
        self,
        offers: Sequence[NormalizedOffer],
        task: ShoppingTask | dict[str, Any],
        *,
        risk_aversion_k: float = 0.45,
        force_refresh: bool = False,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        max_risk_jev_calls: Optional[int] = None,
    ) -> dict[str, RiskJuryDecision]:
        by_canonical: dict[str, list[float]] = {}
        batch_prices: list[float] = []

        for offer in offers:
            price = float(offer.landed_cost.realistic_landed_uah or offer.price_raw or 0.0)
            if price <= 0.0:
                continue
            batch_prices.append(price)
            cid = (offer.canonical_id or "").strip()
            if cid:
                by_canonical.setdefault(cid, []).append(price)

        batch_median = statistics.median(batch_prices) if batch_prices else 0.0
        ordered = (
            sorted(
                offers,
                key=lambda o: float(o.landed_cost.realistic_landed_uah or o.price_raw or 1e9),
            )
            if max_risk_jev_calls is not None
            else offers
        )
        risk_jev_used = 0
        results: dict[str, RiskJuryDecision] = {}

        for offer in ordered:
            cid = (offer.canonical_id or "").strip()
            canon_prices = by_canonical.get(cid, [])
            if len(canon_prices) >= 2:
                cohort_median = statistics.median(canon_prices)
            else:
                cohort_median = batch_median

            skip_now = max_risk_jev_calls is not None and risk_jev_used >= max_risk_jev_calls
            dec = await self.evaluate_offer(
                offer,
                task,
                cohort_median_uah=cohort_median,
                risk_aversion_k=risk_aversion_k,
                force_refresh=force_refresh,
                transport=transport,
                skip_risk_jev=skip_now,
                short_circuit_veto=(max_risk_jev_calls is not None),
            )
            results[offer.offer_id] = dec
            if not self.last_cache_hit and not skip_now:
                rj_v = next((v for v in dec.juror_votes if v.juror_name == RiskJevJuror.name), None)
                if rj_v is not None and "risk_jev_short_circuit_veto" not in rj_v.flags:
                    risk_jev_used += 1

        return results
