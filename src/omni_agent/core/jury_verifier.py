from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import statistics
import sys
from pathlib import Path
from typing import Any, Literal, Optional

import httpx
from pydantic import BaseModel, Field

from omni_agent.core.condition_grader import ConditionGrader
from omni_agent.core.landed_cost import LandedCostResult
from omni_agent.core.models import ChannelTrustTier, NormalizedOffer, ShoppingTask
from omni_agent.core.normalizer import (
    detect_kit_trap,
    extract_model_codes,
    is_accessory_or_part,
)
from omni_agent.core.vectorizer import (
    TextEmbeddingProvider,
    _detect_hard_conflicts,
    build_task_embedding_text,
    cosine_similarity,
)

JEV_QUESTION_IDS: tuple[str, ...] = (
    "is_main_product",
    "matches_target_device",
    "no_forbidden_variant",
    "specs_compatible",
)

DEFAULT_OLLAMA_CHAT_URL = "http://127.0.0.1:11434/api/chat"
DEFAULT_OLLAMA_MODEL = "gemma4:e2b"


def _clamp(val: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, float(val)))


def compute_verification_cache_key(
    task_id: str,
    offer_id: str,
    title: str,
    price_raw: float | int | str,
) -> str:
    """Compute deterministic SHA-256 key for offer verification caching."""
    try:
        price_norm = f"{float(price_raw):.4f}"
    except (TypeError, ValueError):
        price_norm = str(price_raw or "")
    raw = f"{task_id}|{offer_id}|{title}|{price_norm}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def check_battery_guard(min_battery_pct: int = 25) -> tuple[bool, str]:
    """
    Safe cross-platform battery guard before running local System-1 inference.
    Returns (True, "AC/OK") on Linux servers/VMs without batteries or when plugged in.
    """
    try:
        if sys.platform.startswith("linux"):
            ps_root = Path("/sys/class/power_supply")
            if not ps_root.exists():
                return True, "AC/OK"
            entries = list(ps_root.iterdir())
            bat_dirs = [p for p in entries if p.name.upper().startswith("BAT")]
            if not bat_dirs:
                return True, "AC/OK"

            for p in entries:
                if p.name.upper().startswith(("AC", "ADP", "MAINS", "USB")):
                    online_file = p / "online"
                    if online_file.exists() and online_file.read_text(encoding="utf-8").strip() == "1":
                        return True, "AC/OK"

            for bat in bat_dirs:
                status_file = bat / "status"
                status = status_file.read_text(encoding="utf-8").strip().lower() if status_file.exists() else ""
                if status in ("charging", "full", "not charging"):
                    return True, "AC/OK"
                cap_file = bat / "capacity"
                if cap_file.exists():
                    pct = int(cap_file.read_text(encoding="utf-8").strip())
                    if pct < min_battery_pct:
                        return False, f"Low battery {pct}% (< {min_battery_pct}%)"
                    return True, f"Battery {pct}% (>= {min_battery_pct}%)"
            return True, "AC/OK"

        if sys.platform == "win32":
            import ctypes

            class _SystemPowerStatus(ctypes.Structure):
                _fields_ = [
                    ("ACLineStatus", ctypes.c_ubyte),
                    ("BatteryFlag", ctypes.c_ubyte),
                    ("BatteryLifePercent", ctypes.c_ubyte),
                    ("SystemStatusFlag", ctypes.c_ubyte),
                    ("BatteryLifeTime", ctypes.c_ulong),
                    ("BatteryFullLifeTime", ctypes.c_ulong),
                ]

            status = _SystemPowerStatus()
            if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):  # type: ignore[attr-defined]
                if status.ACLineStatus == 1 or status.BatteryLifePercent == 255:
                    return True, "AC/OK"
                pct = int(status.BatteryLifePercent)
                if pct < min_battery_pct:
                    return False, f"Low battery {pct}% (< {min_battery_pct}%)"
                return True, f"Battery {pct}% (>= {min_battery_pct}%)"
            return True, "AC/OK"
    except Exception:
        return True, "AC/OK"

    return True, "AC/OK"


class JurorVerdict(BaseModel):
    juror_name: str
    p_junk: float = Field(..., ge=0.0, le=1.0)
    confidence: float = Field(..., ge=0.0, le=1.0)
    reason_uk: str = ""
    flags: list[str] = Field(default_factory=list)


class JuryDecision(BaseModel):
    verdict: Literal["PASS", "GREY_ZONE", "REJECT"]
    p_match: float = Field(..., ge=0.0, le=1.0)
    p_junk_consensus: float = Field(..., ge=0.0, le=1.0)
    rule_triggered: str
    soft_penalty: float = Field(0.0, ge=0.0, le=1.0)
    badge_uk: str
    juror_verdicts: list[JurorVerdict] = Field(default_factory=list)


def _extract_task_context(
    task: ShoppingTask | dict[str, Any],
    task_meta: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Normalize ShoppingTask, RelayTaskBundle, or plain dict into a unified context dict."""
    meta = dict(task_meta or {})
    if isinstance(task, dict):
        data = dict(task)
    else:
        data = task.model_dump() if hasattr(task, "model_dump") else {}
        extra = getattr(task, "model_extra", None)
        if isinstance(extra, dict):
            for k, v in extra.items():
                data.setdefault(k, v)
        for attr in (
            "task_id",
            "raw_query",
            "canonical_mpns",
            "queries_i18n",
            "category",
            "max_budget_uah",
            "target_price_uah",
            "min_ram_gb",
            "human_notes",
            "allowed_conditions",
            "min_budget_uah",
            "min_budget_by_channel",
            "exclude_keywords",
            "target_device_id",
        ):
            val = getattr(task, attr, None)
            if val is not None and attr not in data:
                data[attr] = val

    for k, v in meta.items():
        if v is not None:
            data[k] = v

    task_id = str(data.get("task_id") or "TASK-UNKNOWN")
    raw_query = str(data.get("raw_query") or "")
    canonical_mpns = [str(x) for x in (data.get("canonical_mpns") or []) if str(x).strip()]
    queries_i18n = {
        str(k): str(v)
        for k, v in (data.get("queries_i18n") or {}).items()
        if str(v).strip()
    }
    min_by_ch = {
        str(k).strip().lower(): float(v)
        for k, v in (data.get("min_budget_by_channel") or {}).items()
        if v is not None
    }
    exclude_keywords = [
        str(x).strip() for x in (data.get("exclude_keywords") or []) if str(x).strip()
    ]

    shopping_task = ShoppingTask(
        task_id=task_id,
        raw_query=raw_query,
        canonical_mpns=canonical_mpns,
        queries_i18n=queries_i18n,
        category=str(data.get("category") or "general"),
        max_budget_uah=float(data["max_budget_uah"]) if data.get("max_budget_uah") is not None else None,
        target_price_uah=float(data["target_price_uah"]) if data.get("target_price_uah") is not None else None,
        min_ram_gb=int(data["min_ram_gb"]) if data.get("min_ram_gb") is not None else None,
        human_notes=str(data.get("human_notes") or ""),
    )

    return {
        "task_id": task_id,
        "raw_query": raw_query,
        "canonical_mpns": canonical_mpns,
        "queries_i18n": queries_i18n,
        "category": shopping_task.category,
        "max_budget_uah": shopping_task.max_budget_uah,
        "target_price_uah": shopping_task.target_price_uah,
        "min_ram_gb": shopping_task.min_ram_gb,
        "human_notes": shopping_task.human_notes,
        "min_budget_uah": float(data["min_budget_uah"]) if data.get("min_budget_uah") is not None else None,
        "min_budget_by_channel": min_by_ch,
        "exclude_keywords": exclude_keywords,
        "target_device_id": str(data["target_device_id"]).strip() if data.get("target_device_id") else None,
        "shopping_task": shopping_task,
    }


def _resolve_devices_path(devices_path: str | Path) -> Path:
    p = Path(devices_path)
    if p.exists():
        return p
    repo_candidate = Path(__file__).resolve().parents[3] / "local_relay" / "my_devices.json"
    if repo_candidate.exists() and str(devices_path) in ("local_relay/my_devices.json", "my_devices.json"):
        return repo_candidate
    return p


def _load_device_entry(
    device_id: Optional[str],
    devices_path: str | Path = "local_relay/my_devices.json",
) -> Optional[dict[str, Any]]:
    if not device_id:
        return None
    p = _resolve_devices_path(devices_path)
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        for dev in data.get("devices") or []:
            if str(dev.get("device_id") or "") == device_id:
                return dev
    except Exception:
        return None
    return None


def _matches_exclude_keywords(title: str, excludes: list[str]) -> list[str]:
    if not title or not excludes:
        return []
    low_title = title.lower()
    matched: list[str] = []
    for kw in excludes:
        k = str(kw or "").strip().lower()
        if not k:
            continue
        if len(k) <= 3 and k.isascii():
            if re.search(rf"(?<![a-z0-9]){re.escape(k)}(?![a-z0-9])", low_title):
                matched.append(kw)
        else:
            if k in low_title:
                matched.append(kw)
    return matched


def _matches_device_aliases(title: str, aliases: list[str]) -> bool:
    if not aliases:
        return True
    if not title:
        return False
    low_title = title.lower()
    return any(str(a or "").strip().lower() in low_title for a in aliases if str(a or "").strip())


class JevDecisionAdapter:
    """
    Fail-open adapter for System-1 binary (`noul`) decision inference via:
      1. Local Strands Decider v2 endpoint (`OMNI_JEV_DECIDER_URL`, `/v1/decisions`).
      2. Local Ollama `/api/chat` (`http://127.0.0.1:11434/api/chat`, `format="json"`,
         `keep_alive="2m"`, `options={"num_thread": 6, "temperature": 0.0}`, default `gemma4:e2b`).
    Strictly fail-open: returns `None` when disabled, unreachable, or malformed.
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
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        raw_ollama = (
            ollama_url
            if ollama_url is not None
            else os.environ.get("OMNI_OLLAMA_URL", DEFAULT_OLLAMA_CHAT_URL)
        ).strip()
        if raw_ollama and not raw_ollama.endswith("/api/chat"):
            raw_ollama = raw_ollama.rstrip("/") + "/api/chat"
        self.ollama_url = raw_ollama or DEFAULT_OLLAMA_CHAT_URL

        self.ollama_model = (
            ollama_model
            if ollama_model is not None
            else os.environ.get("OMNI_JEV_MODEL", DEFAULT_OLLAMA_MODEL)
        ).strip() or DEFAULT_OLLAMA_MODEL

        raw_decider = (
            decider_url
            if decider_url is not None
            else os.environ.get("OMNI_JEV_DECIDER_URL", "")
        ).strip()
        if raw_decider and not raw_decider.endswith("/v1/decisions"):
            raw_decider = raw_decider.rstrip("/") + "/v1/decisions"
        self.decider_url = raw_decider

        if enabled is not None:
            self.enabled = bool(enabled)
        else:
            env_flag = os.environ.get("OMNI_JEV_ENABLED", "1").strip().lower()
            self.enabled = env_flag not in ("0", "false", "no", "off")

        self.timeout_seconds = timeout_seconds
        self.num_thread = int(num_thread)
        self.keep_alive = keep_alive
        self.transport = transport

    @staticmethod
    def _parse_noul_value(raw: Any) -> tuple[float, float]:
        """Parse a noul response entry into (p_yes_raw, confidence_raw)."""
        if isinstance(raw, bool):
            return (0.95 if raw else 0.05), 0.90
        if isinstance(raw, (int, float)):
            p = _clamp(float(raw))
            return p, _clamp(abs(p - 0.5) * 2.0, 0.4, 0.95)
        if isinstance(raw, str):
            s = raw.strip().lower()
            if s in ("yes", "true", "1", "так", "ok", "pass"):
                return 0.92, 0.85
            if s in ("no", "false", "0", "ні", "reject", "fail"):
                return 0.08, 0.85
            try:
                p = _clamp(float(s))
                return p, _clamp(abs(p - 0.5) * 2.0, 0.4, 0.95)
            except ValueError:
                return 0.5, 0.0
        if isinstance(raw, dict):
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
                ans_yes, ans_conf = JevDecisionAdapter._parse_noul_value(ans)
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

        calibrated: dict[str, dict[str, float]] = {}
        weights = {
            "is_main_product": 0.35,
            "matches_target_device": 0.25,
            "no_forbidden_variant": 0.25,
            "specs_compatible": 0.15,
        }
        weighted_sum = 0.0
        weight_total = 0.0
        probs: list[float] = []
        confs: list[float] = []
        flags: list[str] = []

        for qid in JEV_QUESTION_IDS:
            if qid not in raw_answers:
                continue
            p_raw, conf_raw = cls._parse_noul_value(raw_answers[qid])
            # Shrink extreme raw LLM probabilities away from 0/1 for calibration stability
            p_cal = round(0.04 + 0.92 * p_raw, 4)
            calibrated[qid] = {"p_yes": p_cal, "confidence": round(conf_raw, 4)}
            probs.append(p_cal)
            confs.append(conf_raw)
            w = weights.get(qid, 0.25)
            weighted_sum += p_cal * w
            weight_total += w
            if p_cal < 0.40:
                flags.append(f"JEV_FAIL:{qid}")

        if not probs or weight_total <= 0.0:
            return None

        weighted_mean = weighted_sum / weight_total
        min_gate = min(probs)
        # Noisy-AND bottleneck: any clearly failed noul gate dominates match probability
        p_match = _clamp(0.80 * min_gate + 0.20 * weighted_mean if min_gate < 0.35 else 0.50 * min_gate + 0.50 * weighted_mean)
        p_junk = _clamp(1.0 - p_match)
        avg_conf = _clamp(sum(confs) / len(confs))

        return {
            "source": source,
            "model": model,
            "questions": calibrated,
            "p_match": round(p_match, 4),
            "p_junk": round(p_junk, 4),
            "confidence": round(avg_conf, 4),
            "flags": flags,
        }

    @staticmethod
    def _build_state_and_questions(
        offer: NormalizedOffer,
        task_ctx: dict[str, Any],
    ) -> tuple[dict[str, Any], list[dict[str, str]]]:
        state = {
            "task_id": task_ctx["task_id"],
            "query": task_ctx["raw_query"],
            "canonical_mpns": task_ctx["canonical_mpns"],
            "target_device_id": task_ctx.get("target_device_id"),
            "exclude_keywords": task_ctx.get("exclude_keywords", []),
            "offer_id": offer.offer_id,
            "title": offer.title,
            "channel": offer.channel,
            "price_raw": offer.price_raw,
            "currency": offer.currency,
            "realistic_landed_uah": offer.landed_cost.realistic_landed_uah,
            "specs": offer.specs,
        }
        questions = [
            {
                "id": "is_main_product",
                "type": "noul",
                "prompt": "Is this offer the actual requested product (and not an unrelated part, box, or wrong item)?",
            },
            {
                "id": "matches_target_device",
                "type": "noul",
                "prompt": "Does this offer match the target device/model (or have no device mismatch)?",
            },
            {
                "id": "no_forbidden_variant",
                "type": "noul",
                "prompt": "Is this offer free of forbidden variants (XL/Fold/110V/Privacy/Hydrogel/camera-lens trap)?",
            },
            {
                "id": "specs_compatible",
                "type": "noul",
                "prompt": "Are the listed technical specs compatible with the task requirements?",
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
        return {qid: data[qid] for qid in JEV_QUESTION_IDS if qid in data}

    @staticmethod
    def _parse_json_content(text: str) -> Optional[dict[str, Any]]:
        cleaned = (text or "").strip()
        if not cleaned:
            return None
        if cleaned.startswith("```"):
            cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE | re.DOTALL).strip()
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
        task_meta: Optional[dict[str, Any]] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> Optional[dict[str, Any]]:
        """
        Evaluate offer using Strands Decider v2 (if OMNI_JEV_DECIDER_URL set) or local Ollama.
        Strictly fail-open: returns None when disabled, offline, timed out, or unparseable.
        """
        if not self.enabled:
            return None

        task_ctx = _extract_task_context(task, task_meta=task_meta)
        active_transport = transport if transport is not None else self.transport
        state, questions = self._build_state_and_questions(offer, task_ctx)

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
                        "target_device_id": state["target_device_id"],
                        "exclude_keywords": state["exclude_keywords"],
                    },
                    "offer": {
                        "title": state["title"],
                        "channel": state["channel"],
                        "price_uah": state["realistic_landed_uah"],
                        "specs": state["specs"],
                    },
                    "noul_questions": [
                        {"id": q["id"], "type": q["type"], "question": q["prompt"]}
                        for q in questions
                    ],
                    "output_schema": {
                        qid: {"answer": "yes|no", "confidence": "0.0..1.0"}
                        for qid in JEV_QUESTION_IDS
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
                                "You are a strict System-1 e-commerce product verifier. "
                                "Answer each typed `noul` (yes/no) decision question in JSON format only."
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

    async def evaluate_async(
        self,
        offer: NormalizedOffer,
        task: ShoppingTask | dict[str, Any],
        *,
        task_meta: Optional[dict[str, Any]] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> Optional[dict[str, Any]]:
        return await self.evaluate(offer, task, task_meta=task_meta, transport=transport)


class DeviceConflictJuror:
    """
    Juror 1: Hard device & variant compatibility checker using:
      - `local_relay/my_devices.json` (`compatible_aliases` + `must_exclude`)
      - task `exclude_keywords`
      - `_detect_hard_conflicts` from `vectorizer.py`
    """

    name = "DeviceConflictJuror"

    def __init__(self, devices_path: str | Path = "local_relay/my_devices.json") -> None:
        self.devices_path = devices_path

    @staticmethod
    def _build_task_ref_offer(task_ctx: dict[str, Any]) -> NormalizedOffer:
        specs: dict[str, Any] = {}
        if task_ctx.get("min_ram_gb"):
            specs["ram_gb"] = int(task_ctx["min_ram_gb"])
        raw_query = task_ctx["raw_query"]
        return NormalizedOffer(
            offer_id="TASK_REF",
            task_id=task_ctx["task_id"],
            channel="ref",
            route_country="UA",
            trust_tier=ChannelTrustTier.TIER_1_OFFICIAL,
            title=raw_query,
            mpn_codes=list(task_ctx.get("canonical_mpns") or []),
            url="https://example.com/ref",
            price_raw=float(task_ctx.get("target_price_uah") or 1.0),
            currency="UAH",
            condition=ConditionGrader.grade(raw_query),
            landed_cost=LandedCostResult(
                route_country="UA",
                item_price_raw=1.0,
                currency="UAH",
                base_landed_uah=1.0,
                realistic_landed_uah=1.0,
            ),
            specs=specs,
        )

    def evaluate(
        self,
        offer: NormalizedOffer,
        task: ShoppingTask | dict[str, Any],
        *,
        task_meta: Optional[dict[str, Any]] = None,
    ) -> JurorVerdict:
        task_ctx = _extract_task_context(task, task_meta=task_meta)
        flags: list[str] = []
        p_junk = 0.02
        confidence = 0.85
        reasons: list[str] = []

        dev_alias_matched = False
        is_multi_sku = False
        dev_entry = _load_device_entry(task_ctx.get("target_device_id"), self.devices_path)
        if dev_entry is not None:
            aliases = [str(x).strip() for x in (dev_entry.get("compatible_aliases") or []) if str(x).strip()]
            must_exclude = [str(x).strip() for x in (dev_entry.get("must_exclude") or []) if str(x).strip()]

            if aliases:
                from omni_agent.storage.relay_ingest import _has_standalone_device_alias

                if _has_standalone_device_alias(offer.title, aliases):
                    is_multi_sku = True

            excluded_hits = _matches_exclude_keywords(offer.title, must_exclude)
            if excluded_hits and not is_multi_sku:
                p_junk = max(p_junk, 0.99)
                confidence = max(confidence, 0.99)
                flags.extend([f"DEVICE_MUST_EXCLUDE:{h}" for h in excluded_hits])
                reasons.append(f"заборонена модель/варіант пристрою: {', '.join(excluded_hits)}")
            elif excluded_hits and is_multi_sku:
                # Soft advisory vote only: listing explicitly includes target model alongside other variants
                p_junk = max(p_junk, 0.22)
                confidence = min(confidence, 0.55)
                flags.append("MULTI_SKU_SOFT_WARNING")
                if str(offer.channel or "").lower() == "aliexpress":
                    flags.append("ALIEXPRESS_MULTI_SKU_SELECT_MODEL")
                reasons.append(f"мульти-SKU (перевірити варіант, є сусідні моделі: {', '.join(excluded_hits[:3])})")

            if aliases:
                if _matches_device_aliases(offer.title, aliases):
                    dev_alias_matched = True
                    confidence = max(confidence, 0.95) if not excluded_hits else confidence
                else:
                    p_junk = max(p_junk, 0.985)
                    confidence = max(confidence, 0.96)
                    flags.append(f"DEVICE_ALIAS_MISSING:{task_ctx['target_device_id']}")
                    reasons.append(f"відсутній сумісний аліас пристрою ({task_ctx['target_device_id']})")

        task_excludes = list(task_ctx.get("exclude_keywords") or [])
        from omni_agent.storage.relay_ingest import _is_product_hard_exclude

        hard_task_excludes = [kw for kw in task_excludes if _is_product_hard_exclude(kw)]
        soft_task_excludes = [kw for kw in task_excludes if not _is_product_hard_exclude(kw)]

        hard_ex_hits = _matches_exclude_keywords(offer.title, hard_task_excludes)
        if hard_ex_hits:
            p_junk = max(p_junk, 0.99)
            confidence = max(confidence, 0.98)
            flags.extend([f"EXCLUDE_KEYWORD:{h}" for h in hard_ex_hits])
            reasons.append(f"стоп-слово типу товару: {', '.join(hard_ex_hits)}")

        soft_ex_hits = _matches_exclude_keywords(offer.title, soft_task_excludes)
        if soft_ex_hits:
            t_low_s = (offer.title or "").strip().lower()
            starts_with_soft = any(t_low_s.startswith(str(kw).strip().lower()) for kw in soft_task_excludes if str(kw).strip())
            has_mpn_match = bool(
                not dev_entry
                and task_ctx.get("canonical_mpns")
                and not starts_with_soft
                and any(
                    str(m).strip().lower() in t_low_s
                    for m in (task_ctx.get("canonical_mpns") or [])
                    if len(str(m).strip()) >= 3
                )
            )
            if is_multi_sku or has_mpn_match:
                p_junk = max(p_junk, 0.22)
                confidence = min(confidence, 0.55)
                flags.extend([f"SOFT_VARIANT_OVERLAP:{h}" for h in soft_ex_hits[:3]])
                reasons.append(f"м'який сигнал варіантів ({', '.join(soft_ex_hits[:3])}) — передано журі/AI")
            else:
                p_junk = max(p_junk, 0.99)
                confidence = max(confidence, 0.98)
                flags.extend([f"EXCLUDE_KEYWORD:{h}" for h in soft_ex_hits])
                reasons.append(f"стоп-слово задачі: {', '.join(soft_ex_hits)}")

        # Hard technical conflicts from vectorizer.py
        task_ref = self._build_task_ref_offer(task_ctx)
        conflicts = _detect_hard_conflicts(task_ref, offer)
        for c in conflicts:
            if c.startswith("RAM_CONFLICT"):
                p_junk = max(p_junk, 0.985)
                confidence = max(confidence, 0.96)
                flags.append(f"HARD_CONFLICT:{c}")
                reasons.append(f"конфлікт ОЗП ({c})")
            elif c.startswith("CAPACITY_CONFLICT"):
                p_junk = max(p_junk, 0.985)
                confidence = max(confidence, 0.96)
                flags.append(f"HARD_CONFLICT:{c}")
                reasons.append(f"конфлікт ємності ({c})")
            elif c == "KIT_TRAP_MISMATCH":
                # Only treat as conflict if the offer itself has a kit trap not requested by the task
                if detect_kit_trap(offer.title) and not detect_kit_trap(task_ctx["raw_query"]):
                    p_junk = max(p_junk, 0.96)
                    confidence = max(confidence, 0.92)
                    flags.append(f"HARD_CONFLICT:{c}")
                    reasons.append("неповна комплектація (kit trap)")
            elif c.startswith("TIER_QUALIFIER_CONFLICT"):
                # Do not penalize a validated compatible device alias (e.g. Pixel 10 vs Pixel 10 Pro)
                if not dev_alias_matched:
                    p_junk = max(p_junk, 0.98)
                    confidence = max(confidence, 0.93)
                    flags.append(f"HARD_CONFLICT:{c}")
                    reasons.append(f"конфлікт модифікації ({c})")
            elif c.startswith("MPN_CONFLICT"):
                # Only treat as hard MPN conflict when task has strict alphanumeric MPNs
                # and none of canonical_mpns appear directly in the offer title.
                raw_mpns = list(task_ctx.get("canonical_mpns") or [])
                direct_hit = any(m.lower() in (offer.title or "").lower() for m in raw_mpns if m)
                strict_mpns = [
                    m for m in raw_mpns
                    if " " not in m and any(ch.isalpha() for ch in m) and any(ch.isdigit() for ch in m)
                ]
                if strict_mpns and len(strict_mpns) <= 3 and not direct_hit and not dev_alias_matched:
                    p_junk = max(p_junk, 0.92)
                    confidence = max(confidence, 0.88)
                    flags.append(f"HARD_CONFLICT:{c}")
                    reasons.append(f"конфлікт моделі/MPN ({c})")

        reason_uk = (
            "; ".join(reasons)
            if reasons
            else "Сумісність із пристроєм та ключовими специфікаціями підтверджена"
        )
        return JurorVerdict(
            juror_name=self.name,
            p_junk=round(_clamp(p_junk), 4),
            confidence=round(_clamp(confidence), 4),
            reason_uk=reason_uk,
            flags=flags,
        )


class PriceAnomalyJuror:
    """
    Juror 2: Detects extreme cheap junk traps & wrong-category expensive traps via
      - `min_budget_by_channel` / `min_budget_uah`
      - `max_budget_uah`
      - Peer cohort median & IQR Tukey fences
    """

    name = "PriceAnomalyJuror"

    @staticmethod
    def _percentile(sorted_vals: list[float], pct: float) -> float:
        if not sorted_vals:
            return 0.0
        if len(sorted_vals) == 1:
            return float(sorted_vals[0])
        k = (len(sorted_vals) - 1) * pct
        f = int(k)
        c = min(f + 1, len(sorted_vals) - 1)
        if f == c:
            return float(sorted_vals[f])
        return float(sorted_vals[f] * (c - k) + sorted_vals[c] * (k - f))

    def evaluate(
        self,
        offer: NormalizedOffer,
        task: ShoppingTask | dict[str, Any],
        *,
        peer_prices_uah: Optional[list[float]] = None,
        task_meta: Optional[dict[str, Any]] = None,
    ) -> JurorVerdict:
        task_ctx = _extract_task_context(task, task_meta=task_meta)
        price_uah = float(offer.landed_cost.realistic_landed_uah or offer.price_raw or 0.0)
        ch_key = str(offer.channel or "").strip().lower()

        flags: list[str] = []
        reasons: list[str] = []
        p_junk = 0.04
        confidence = 0.72

        if price_uah <= 0.0:
            return JurorVerdict(
                juror_name=self.name,
                p_junk=0.98,
                confidence=0.98,
                reason_uk="Нульова або некоректна ціна",
                flags=["INVALID_ZERO_PRICE"],
            )

        min_by_ch = task_ctx.get("min_budget_by_channel") or {}
        min_floor = min_by_ch[ch_key] if ch_key in min_by_ch else task_ctx.get("min_budget_uah")
        if min_floor is not None and float(min_floor) > 0.0:
            confidence = max(confidence, 0.88)
            floor_val = float(min_floor)
            if price_uah < floor_val:
                ratio = price_uah / floor_val
                if ratio < 0.50:
                    p_junk = max(p_junk, 0.97)
                    confidence = max(confidence, 0.95)
                    flags.append("BELOW_MIN_BUDGET_EXTREME")
                    reasons.append(f"підозріло низька ціна {price_uah:.0f} ₴ < 50% порогу {floor_val:.0f} ₴")
                elif ratio < 0.85:
                    p_junk = max(p_junk, 0.90)
                    confidence = max(confidence, 0.92)
                    flags.append("BELOW_MIN_BUDGET")
                    reasons.append(f"ціна {price_uah:.0f} ₴ нижче порогу каналу {floor_val:.0f} ₴")
                else:
                    p_junk = max(p_junk, 0.72)
                    confidence = max(confidence, 0.85)
                    flags.append("BELOW_MIN_BUDGET_SOFT")
                    reasons.append(f"ціна {price_uah:.0f} ₴ трохи нижче порогу {floor_val:.0f} ₴")

        max_budget = task_ctx.get("max_budget_uah")
        if max_budget is not None and float(max_budget) > 0.0:
            confidence = max(confidence, 0.85)
            max_val = float(max_budget)
            if price_uah > max_val:
                ratio = price_uah / max_val
                if ratio >= 2.0:
                    p_junk = max(p_junk, 0.97)
                    confidence = max(confidence, 0.95)
                    flags.append("ABOVE_MAX_BUDGET_EXTREME")
                    reasons.append(f"аномально висока ціна {price_uah:.0f} ₴ >= 2x бюджету {max_val:.0f} ₴ (інша категорія)")
                elif ratio >= 1.35:
                    p_junk = max(p_junk, 0.85)
                    confidence = max(confidence, 0.88)
                    flags.append("ABOVE_MAX_BUDGET")
                    reasons.append(f"ціна {price_uah:.0f} ₴ перевищує бюджет {max_val:.0f} ₴")
                else:
                    p_junk = max(p_junk, 0.66)
                    confidence = max(confidence, 0.78)
                    flags.append("ABOVE_MAX_BUDGET_SOFT")
                    reasons.append(f"ціна {price_uah:.0f} ₴ дещо вище бюджету {max_val:.0f} ₴")

        valid_peers = sorted(float(p) for p in (peer_prices_uah or []) if p and float(p) > 0.0)
        if len(valid_peers) >= 3:
            confidence = max(confidence, 0.88)
            median = statistics.median(valid_peers)
            q1 = self._percentile(valid_peers, 0.25)
            q3 = self._percentile(valid_peers, 0.75)
            iqr = max(0.0, q3 - q1)

            lower_fence = max(0.0, q1 - 1.5 * iqr) if iqr > 0 else median * 0.45
            upper_fence = q3 + 2.5 * iqr if iqr > 0 else median * 2.5

            if price_uah < median * 0.25 or (iqr > 0 and price_uah < max(0.0, q1 - 2.0 * iqr) and price_uah < median * 0.40):
                p_junk = max(p_junk, 0.96)
                confidence = max(confidence, 0.93)
                flags.append("PEER_EXTREME_CHEAP_OUTLIER")
                reasons.append(f"екстремально дешевий викид ({price_uah:.0f} ₴ при медіані {median:.0f} ₴)")
            elif price_uah < min(lower_fence, median * 0.50):
                p_junk = max(p_junk, 0.76)
                confidence = max(confidence, 0.84)
                flags.append("PEER_CHEAP_OUTLIER")
                reasons.append(f"нижче IQR-межі ({price_uah:.0f} ₴ при медіані {median:.0f} ₴)")

            if price_uah > max(median * 3.0, upper_fence):
                p_junk = max(p_junk, 0.95)
                confidence = max(confidence, 0.91)
                flags.append("PEER_EXTREME_EXPENSIVE_OUTLIER")
                reasons.append(f"екстремально дорогий викид ({price_uah:.0f} ₴ при медіані {median:.0f} ₴)")
            elif iqr > 0 and price_uah > q3 + 1.5 * iqr and price_uah > median * 2.0:
                p_junk = max(p_junk, 0.70)
                confidence = max(confidence, 0.80)
                flags.append("PEER_EXPENSIVE_OUTLIER")
                reasons.append(f"вище IQR-межі ({price_uah:.0f} ₴ при медіані {median:.0f} ₴)")

        target_price = task_ctx.get("target_price_uah")
        if not flags and target_price and float(target_price) > 0 and price_uah < float(target_price) * 0.15:
            p_junk = max(p_junk, 0.92)
            confidence = max(confidence, 0.88)
            flags.append("FAR_BELOW_TARGET_PRICE")
            reasons.append(f"ціна {price_uah:.0f} ₴ < 15% цільової {float(target_price):.0f} ₴")

        reason_uk = "; ".join(reasons) if reasons else f"Ціна {price_uah:.0f} ₴ у межах нормального діапазону"
        return JurorVerdict(
            juror_name=self.name,
            p_junk=round(_clamp(p_junk), 4),
            confidence=round(_clamp(confidence), 4),
            reason_uk=reason_uk,
            flags=flags,
        )


class VectorGeometryJuror:
    """
    Juror 3: Semantic similarity via zero-cost local `TextEmbeddingProvider(use_api=False)`
    and `cosine_similarity` comparing offer title against task query + canonical MPNs.
    """

    name = "VectorGeometryJuror"

    def __init__(self, provider: Optional[TextEmbeddingProvider] = None) -> None:
        self.provider = provider or TextEmbeddingProvider(use_api=False)

    def evaluate(
        self,
        offer: NormalizedOffer,
        task: ShoppingTask | dict[str, Any],
        *,
        task_meta: Optional[dict[str, Any]] = None,
    ) -> JurorVerdict:
        task_ctx = _extract_task_context(task, task_meta=task_meta)
        shopping_task: ShoppingTask = task_ctx["shopping_task"]

        v_offer = self.provider.embed_sync(offer.title or "")
        ref_texts: list[str] = [build_task_embedding_text(shopping_task)]
        if task_ctx["raw_query"]:
            mpn_joined = " ".join(task_ctx.get("canonical_mpns") or [])
            ref_texts.append(f"{task_ctx['raw_query']} {mpn_joined}".strip())
        for v in (task_ctx.get("queries_i18n") or {}).values():
            if v:
                ref_texts.append(str(v))

        sims = [cosine_similarity(self.provider.embed_sync(rt), v_offer) for rt in ref_texts if rt]
        best_sim = max(sims) if sims else 0.0

        flags: list[str] = []
        if best_sim < 0.08:
            p_junk = 0.96
            confidence = 0.90
            flags.append("VECTOR_ORTHOGONAL_NOISE")
            reason_uk = f"Нульова векторна подібність до запиту (cos={best_sim:.2f})"
        elif best_sim < 0.16:
            p_junk = 0.78
            confidence = 0.80
            flags.append("VECTOR_LOW_SIMILARITY")
            reason_uk = f"Слабка векторна подібність до запиту (cos={best_sim:.2f})"
        elif best_sim < 0.24:
            p_junk = 0.66
            confidence = 0.72
            flags.append("VECTOR_BORDERLINE_SIMILARITY")
            reason_uk = f"Межова векторна подібність (cos={best_sim:.2f})"
        elif best_sim < 0.38:
            p_junk = 0.22
            confidence = 0.78
            reason_uk = f"Помірна векторна подібність (cos={best_sim:.2f})"
        else:
            p_junk = max(0.02, (1.0 - best_sim) * 0.25)
            confidence = min(0.95, 0.72 + best_sim * 0.25)
            reason_uk = f"Висока векторна відповідність запиту та MPN (cos={best_sim:.2f})"

        return JurorVerdict(
            juror_name=self.name,
            p_junk=round(_clamp(p_junk), 4),
            confidence=round(_clamp(confidence), 4),
            reason_uk=reason_uk,
            flags=flags,
        )


class JevDecisionJuror:
    """
    Juror 4: System-1 / Jev adapter juror (`gemma4:e2b` via local Ollama or Strands Decider v2).
    Gracefully abstains (`confidence=0.0`, `p_junk=0.5`) when offline or disabled.
    """

    name = "JevDecisionJuror"

    def __init__(self, adapter: Optional[JevDecisionAdapter] = None) -> None:
        self.adapter = adapter or JevDecisionAdapter()

    async def evaluate(
        self,
        offer: NormalizedOffer,
        task: ShoppingTask | dict[str, Any],
        *,
        task_meta: Optional[dict[str, Any]] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> JurorVerdict:
        res = await self.adapter.evaluate(
            offer,
            task,
            task_meta=task_meta,
            transport=transport,
        )
        if res is None:
            return JurorVerdict(
                juror_name=self.name,
                p_junk=0.5,
                confidence=0.0,
                reason_uk="Jev/System-1 офлайн — нейтральне утримання (fail-open)",
                flags=["JEV_OFFLINE_ABSTAIN"],
            )

        p_junk = float(res["p_junk"])
        confidence = float(res["confidence"])
        flags = list(res.get("flags") or [])
        src = res.get("source", "jev")
        model = res.get("model", "")
        if flags:
            reason_uk = f"System-1 ({src}/{model}): виявлено ризик ({', '.join(flags)})"
        else:
            reason_uk = f"System-1 ({src}/{model}): усі 4 noul-перевірки підтверджено (p_match={res.get('p_match', 1 - p_junk):.2f})"

        return JurorVerdict(
            juror_name=self.name,
            p_junk=round(_clamp(p_junk), 4),
            confidence=round(_clamp(confidence), 4),
            reason_uk=reason_uk,
            flags=flags,
        )


class LexicalAttributeJuror:
    """
    Juror 5: Weakly-correlated lexical & title-structure juror checking:
      - language/variant traps (`110V`, `Sichtschutz`, `Privacy`, `camera protector`, `only pen`, etc.)
      - accessory / spare-part indicator ratios
      - model token overlap
    """

    name = "LexicalAttributeJuror"

    _VOLTAGE_TRAP_RE = re.compile(
        r"\b(?:110\s*v|120\s*v|us\s*plug|американськ(?:а|ою)\s+вилк\w*)\b",
        re.IGNORECASE,
    )
    _PRIVACY_TRAP_RE = re.compile(
        r"\b(?:sichtschutz|privacy|anti[\-\s]?spy|антишпіон\w*|антишпион\w*|blickschutz\w*)\b",
        re.IGNORECASE,
    )
    _CAMERA_TRAP_RE = re.compile(
        r"(?:\bcamera\s+(?:lens\s+)?protector\b|\blens\s+protector\b|\bcamera\s+glass\b|\bkameraschutz\b|\bна\s+камеру\b|\bдля\s+камери\b|\bдля\s+камеры\b)",
        re.IGNORECASE,
    )
    _PARTIAL_ONLY_TRAP_RE = re.compile(
        r"\b(?:only\s+pen|pen\s+only|only\s+case|case\s+only|only\s+box|box\s+only|empty\s+box|stand\s+only|cable\s+only|порожня\s+коробка|коробка\s+від|тільки\s+(?:чохол|кабель|коробка|підставка))\b",
        re.IGNORECASE,
    )
    _HYDROGEL_TRAP_RE = re.compile(
        r"(?:гідрогел\w*|гидрогел\w*|\bhydrogel\b|\btpu\s+film\b|\bsoft\s+film\b)",
        re.IGNORECASE,
    )
    _ACCESSORY_INDICATORS = (
        "case", "cover", "strap", "cable", "mount", "bracket", "adapter", "charger",
        "filter", "replacement", "spare", "bag", "pouch", "film", "protector", "holder",
        "stand", "box", "manual", "tip", "nib", "pen", "ersatzteil", "hülle", "kabel",
        "чохол", "чехол", "кабель", "плівка", "пленка", "запчастин", "ремінець",
        "кріплення", "тримач", "перехідник", "коробка", "підставка",
    )

    @staticmethod
    def _content_tokens(text: str) -> set[str]:
        stop = {
            "для", "від", "при", "під", "про", "або", "та", "і", "the", "and",
            "for", "with", "from", "und", "für", "mit", "von", "не", "без",
        }
        tokens = set()
        for tok in re.findall(r"[a-zA-Zа-яіїєґА-ЯІЇЄҐ0-9]+", (text or "").lower()):
            if len(tok) >= 2 and tok not in stop:
                tokens.add(tok)
        return tokens

    def evaluate(
        self,
        offer: NormalizedOffer,
        task: ShoppingTask | dict[str, Any],
        *,
        task_meta: Optional[dict[str, Any]] = None,
    ) -> JurorVerdict:
        task_ctx = _extract_task_context(task, task_meta=task_meta)
        title = offer.title or ""
        q_full = " ".join(
            [task_ctx["raw_query"]] + list((task_ctx.get("queries_i18n") or {}).values())
        ).lower()

        flags: list[str] = []
        reasons: list[str] = []
        p_junk = 0.04
        confidence = 0.85

        # 1. Voltage / plug traps
        if self._VOLTAGE_TRAP_RE.search(title) and not self._VOLTAGE_TRAP_RE.search(q_full):
            p_junk = max(p_junk, 0.96)
            confidence = max(confidence, 0.95)
            flags.append("LEXICAL_VOLTAGE_TRAP")
            reasons.append("пастка напруги/вилки (110V / US plug)")

        # 2. Privacy / Sichtschutz glass trap
        if self._PRIVACY_TRAP_RE.search(title) and not self._PRIVACY_TRAP_RE.search(q_full):
            p_junk = max(p_junk, 0.96)
            confidence = max(confidence, 0.94)
            flags.append("LEXICAL_PRIVACY_TRAP")
            reasons.append("пастка Privacy / Sichtschutz (погіршує ультразвуковий сканер)")

        # 3. Camera lens protector trap
        if self._CAMERA_TRAP_RE.search(title) and not self._CAMERA_TRAP_RE.search(q_full):
            p_junk = max(p_junk, 0.96)
            confidence = max(confidence, 0.94)
            flags.append("LEXICAL_CAMERA_LENS_TRAP")
            reasons.append("захист на камеру замість основного товару")

        # 4. Partial item ("only pen", "empty box", etc.)
        if self._PARTIAL_ONLY_TRAP_RE.search(title) and not self._PARTIAL_ONLY_TRAP_RE.search(q_full):
            p_junk = max(p_junk, 0.96)
            confidence = max(confidence, 0.95)
            flags.append("LEXICAL_PARTIAL_ONLY_TRAP")
            reasons.append("неповний товар (only pen / box / case)")

        # 5. Hydrogel / soft film trap when tempered glass requested
        wants_glass = any(k in q_full for k in ("скло", "glass", "panzerglas", "стекло"))
        if wants_glass and self._HYDROGEL_TRAP_RE.search(title) and not self._HYDROGEL_TRAP_RE.search(q_full):
            p_junk = max(p_junk, 0.95)
            confidence = max(confidence, 0.92)
            flags.append("LEXICAL_HYDROGEL_TRAP")
            reasons.append("гідрогелева плівка замість загартованого скла")

        # 6. Kit trap check (solo / body only / ohne akku)
        kit_trap = detect_kit_trap(title)
        if kit_trap and not detect_kit_trap(q_full):
            p_junk = max(p_junk, 0.92)
            confidence = max(confidence, 0.90)
            flags.append("LEXICAL_KIT_TRAP")
            reasons.append(kit_trap)

        # 7. Accessory / spare-part indicator ratio (cross-lingual aware)
        q_wants_accessory = any(k in q_full for k in self._ACCESSORY_INDICATORS) or any(
            k in q_full for k in ("захисне скло", "скло", "стекло", "panzerglas", "tempered glass", "кабел", "чохол", "адаптер", "перехідник")
        )
        # If task specifically asks for screen glass, pass "screen protector" in title but reject cases/cables/mounts
        effective_query = (
            f"{task_ctx['raw_query']} screen protector"
            if wants_glass and "screen protector" not in q_full
            else task_ctx["raw_query"]
        )
        if is_accessory_or_part(title, effective_query) and (wants_glass or not q_wants_accessory):
            p_junk = max(p_junk, 0.92)
            confidence = max(confidence, 0.90)
            flags.append("LEXICAL_ACCESSORY_OR_PART")
            reasons.append("виявлено ознаки аксесуара або запчастини замість основного товару")

        title_tokens = self._content_tokens(title)
        if title_tokens and not q_wants_accessory:
            acc_hits = sum(1 for tok in title_tokens if any(ind in tok for ind in self._ACCESSORY_INDICATORS))
            acc_ratio = acc_hits / len(title_tokens)
            if acc_ratio >= 0.35:
                p_junk = max(p_junk, 0.80)
                confidence = max(confidence, 0.85)
                flags.append("LEXICAL_HIGH_ACCESSORY_RATIO")
                reasons.append(f"висока частка слів аксесуарів ({acc_ratio:.0%})")

        # 8. Model & subject token overlap
        task_tokens = self._content_tokens(q_full) | self._content_tokens(" ".join(task_ctx.get("canonical_mpns") or []))
        if len(title_tokens) < 2:
            p_junk = max(p_junk, 0.72)
            confidence = max(confidence, 0.78)
            flags.append("LEXICAL_SPARSE_TITLE")
            reasons.append("надто коротка або неінформативна назва")
        elif task_tokens:
            overlap = title_tokens & task_tokens
            overlap_ratio = len(overlap) / max(1, len(title_tokens))
            if not overlap:
                p_junk = max(p_junk, 0.88)
                confidence = max(confidence, 0.88)
                flags.append("LEXICAL_ZERO_TOKEN_OVERLAP")
                reasons.append("відсутній перетин токенів із запитом")
            elif len(overlap) == 1 and len(title_tokens) >= 6 and overlap_ratio < 0.15:
                p_junk = max(p_junk, 0.67)
                confidence = max(confidence, 0.76)
                flags.append("LEXICAL_LOW_TOKEN_OVERLAP")
                reasons.append("слабкий перетин ключових токенів із запитом")

        # 9. MPN token conflict check (only for strict single-token alphanumeric MPNs)
        raw_mpns = list(task_ctx.get("canonical_mpns") or [])
        direct_mpn_hit = any(m.lower() in title.lower() for m in raw_mpns if m)
        strict_task_mpns = {
            re.sub(r"[^A-Z0-9]", "", m.upper())
            for m in raw_mpns
            if " " not in m and any(ch.isalpha() for ch in m) and any(ch.isdigit() for ch in m)
        }
        offer_mpns = {re.sub(r"[^A-Z0-9]", "", m.upper()) for m in (offer.mpn_codes or extract_model_codes(title))}
        if strict_task_mpns and offer_mpns and len(strict_task_mpns) <= 3 and not direct_mpn_hit and not (strict_task_mpns & offer_mpns):
            has_partial = any((tm in om or om in tm) for tm in strict_task_mpns for om in offer_mpns if len(tm) >= 4 and len(om) >= 4)
            if not has_partial:
                p_junk = max(p_junk, 0.74)
                confidence = max(confidence, 0.82)
                flags.append("LEXICAL_MPN_MISMATCH")
                reasons.append("код моделі не збігається з цільовим MPN")

        reason_uk = "; ".join(reasons) if reasons else "Лексична структура та атрибути назви коректні"
        return JurorVerdict(
            juror_name=self.name,
            p_junk=round(_clamp(p_junk), 4),
            confidence=round(_clamp(confidence), 4),
            reason_uk=reason_uk,
            flags=flags,
        )


class EnsembleJuryVerifier:
    """
    5-Juror Ensemble Verifier with SQLite TTL caching and strict Jury Voting Rules:
      1. `HARD_DEVICE_VETO`: DeviceConflictJuror `p_junk >= 0.98` -> `REJECT`
      2. `DOUBLE_HIGH_CONF_VETO`: `>= 2` jurors with `p_junk >= 0.95` -> `REJECT`
      3. `MAJORITY_JUNK_CONSENSUS`: `>= 3` jurors with `p_junk >= 0.70` -> `REJECT`
      4. `GREY_ZONE_SOFT_PENALTY`: `>= 1` juror with `p_junk >= 0.65` -> `GREY_ZONE` (penalty `0.10..0.25`, `⚠️`)
      5. Otherwise -> `PASS` (`✅`)
    """

    def __init__(
        self,
        *,
        db_path: str | Path = Path("data") / "shopping_hub.db",
        devices_path: str | Path = Path("local_relay") / "my_devices.json",
        jev_adapter: Optional[JevDecisionAdapter] = None,
        embedding_provider: Optional[TextEmbeddingProvider] = None,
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

        self.device_juror = DeviceConflictJuror(devices_path=devices_path)
        self.price_juror = PriceAnomalyJuror()
        self.vector_juror = VectorGeometryJuror(provider=embedding_provider)
        self.jev_adapter = jev_adapter or JevDecisionAdapter(transport=transport)
        self.jev_juror = JevDecisionJuror(adapter=self.jev_adapter)
        self.lexical_juror = LexicalAttributeJuror()

        self.last_cache_hit: bool = False
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        if self.db_path == ":memory:":
            if self._mem_conn is None:
                self._mem_conn = sqlite3.connect(":memory:", check_same_thread=False)
            return self._mem_conn
        return sqlite3.connect(self.db_path)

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
                CREATE TABLE IF NOT EXISTS offer_verifications (
                    cache_key TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    offer_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    price_raw REAL NOT NULL,
                    verdict TEXT NOT NULL,
                    p_match REAL NOT NULL,
                    p_junk_consensus REAL NOT NULL,
                    rule_triggered TEXT NOT NULL,
                    soft_penalty REAL NOT NULL DEFAULT 0.0,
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

    def _get_cached(self, cache_key: str) -> Optional[JuryDecision]:
        conn = self._connect()
        try:
            if self.cache_ttl_days > 0:
                cur = conn.execute(
                    """
                    SELECT decision_json FROM offer_verifications
                    WHERE cache_key = ?
                      AND created_at >= datetime('now', ?)
                    """,
                    (cache_key, f"-{int(self.cache_ttl_days)} days"),
                )
            else:
                cur = conn.execute(
                    "SELECT decision_json FROM offer_verifications WHERE cache_key = ?",
                    (cache_key,),
                )
            row = cur.fetchone()
            if row:
                return JuryDecision.model_validate_json(row[0])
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
        decision: JuryDecision,
    ) -> None:
        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT OR REPLACE INTO offer_verifications (
                    cache_key, task_id, offer_id, title, price_raw,
                    verdict, p_match, p_junk_consensus, rule_triggered,
                    soft_penalty, badge_uk, decision_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cache_key,
                    task_id,
                    offer.offer_id,
                    offer.title,
                    float(offer.price_raw or 0.0),
                    decision.verdict,
                    decision.p_match,
                    decision.p_junk_consensus,
                    decision.rule_triggered,
                    decision.soft_penalty,
                    decision.badge_uk,
                    decision.model_dump_json(),
                ),
            )
            conn.commit()
        finally:
            if self.db_path != ":memory:":
                conn.close()

    @staticmethod
    def apply_voting_rules(verdicts: list[JurorVerdict]) -> JuryDecision:
        if not verdicts:
            return JuryDecision(
                verdict="PASS",
                p_match=0.5,
                p_junk_consensus=0.5,
                rule_triggered="CLEAN_PASS",
                soft_penalty=0.0,
                badge_uk="✅ Перевірено",
                juror_verdicts=[],
            )

        active = [v for v in verdicts if v.confidence > 0.0]
        if active:
            w_sum = sum(v.confidence for v in active)
            p_junk_consensus = sum(v.p_junk * v.confidence for v in active) / w_sum
        else:
            p_junk_consensus = sum(v.p_junk for v in verdicts) / len(verdicts)
        p_junk_consensus = round(_clamp(p_junk_consensus), 4)
        p_match = round(_clamp(1.0 - p_junk_consensus), 4)

        device_verdict = next((v for v in verdicts if v.juror_name == DeviceConflictJuror.name), None)
        if device_verdict is not None and device_verdict.p_junk >= 0.98:
            return JuryDecision(
                verdict="REJECT",
                p_match=p_match,
                p_junk_consensus=p_junk_consensus,
                rule_triggered="HARD_DEVICE_VETO",
                soft_penalty=0.0,
                badge_uk=f"🚫 Відхилено журі ({device_verdict.reason_uk})",
                juror_verdicts=verdicts,
            )

        high_conf_count = sum(1 for v in verdicts if v.p_junk >= 0.95)
        if high_conf_count >= 2:
            return JuryDecision(
                verdict="REJECT",
                p_match=p_match,
                p_junk_consensus=p_junk_consensus,
                rule_triggered="DOUBLE_HIGH_CONF_VETO",
                soft_penalty=0.0,
                badge_uk="🚫 Відхилено журі (подвійне вето >= 95%)",
                juror_verdicts=verdicts,
            )

        majority_count = sum(1 for v in verdicts if v.p_junk >= 0.70)
        if majority_count >= 3:
            return JuryDecision(
                verdict="REJECT",
                p_match=p_match,
                p_junk_consensus=p_junk_consensus,
                rule_triggered="MAJORITY_JUNK_CONSENSUS",
                soft_penalty=0.0,
                badge_uk="🚫 Відхилено журі (консенсус >= 3/5)",
                juror_verdicts=verdicts,
            )

        grey_jurors = [v for v in verdicts if v.p_junk >= 0.65]
        if grey_jurors:
            max_grey = max(v.p_junk for v in grey_jurors)
            ratio = _clamp((max_grey - 0.65) / 0.30)
            soft_penalty = round(0.10 + 0.15 * ratio, 4)
            flagged_names = ", ".join(v.juror_name for v in grey_jurors)
            return JuryDecision(
                verdict="GREY_ZONE",
                p_match=p_match,
                p_junk_consensus=p_junk_consensus,
                rule_triggered="GREY_ZONE_SOFT_PENALTY",
                soft_penalty=soft_penalty,
                badge_uk=f"⚠️ Сіра зона (право на помилку; штраф {soft_penalty:.2f}: {flagged_names})",
                juror_verdicts=verdicts,
            )

        return JuryDecision(
            verdict="PASS",
            p_match=p_match,
            p_junk_consensus=p_junk_consensus,
            rule_triggered="CLEAN_PASS",
            soft_penalty=0.0,
            badge_uk="✅ Підтверджено 5-журі верифікацією",
            juror_verdicts=verdicts,
        )

    async def verify_offer(
        self,
        offer: NormalizedOffer,
        task: ShoppingTask | dict[str, Any],
        *,
        peer_prices_uah: Optional[list[float]] = None,
        task_meta: Optional[dict[str, Any]] = None,
        bypass_cache: bool = False,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        skip_jev: bool = False,
        short_circuit_veto: bool = False,
    ) -> JuryDecision:
        task_ctx = _extract_task_context(task, task_meta=task_meta)
        task_id = task_ctx["task_id"]
        cache_key = compute_verification_cache_key(
            task_id,
            offer.offer_id,
            offer.title,
            offer.price_raw,
        )

        if not bypass_cache:
            cached = self._get_cached(cache_key)
            if cached is not None:
                self.last_cache_hit = True
                return cached
        self.last_cache_hit = False

        v_device = self.device_juror.evaluate(offer, task, task_meta=task_meta)
        v_price = self.price_juror.evaluate(
            offer,
            task,
            peer_prices_uah=peer_prices_uah,
            task_meta=task_meta,
        )
        v_vector = self.vector_juror.evaluate(offer, task, task_meta=task_meta)
        v_lexical = self.lexical_juror.evaluate(offer, task, task_meta=task_meta)

        det_verdicts = [v_device, v_price, v_vector, v_lexical]
        # Short-circuit LLM Jev call when batch optimization is enabled & deterministic veto already triggered
        already_vetoed = short_circuit_veto and (
            (v_device.p_junk >= 0.98 and v_device.confidence >= 0.85)
            or sum(1 for v in det_verdicts if v.p_junk >= 0.95 and v.confidence >= 0.70) >= 2
            or sum(1 for v in det_verdicts if v.p_junk >= 0.70 and v.confidence >= 0.55) >= 3
        )

        battery_ok = True
        battery_msg = "AC/OK"
        if self.use_battery_guard:
            battery_ok, battery_msg = check_battery_guard(self.min_battery_pct)

        if already_vetoed:
            v_jev = JurorVerdict(
                juror_name=JevDecisionJuror.name,
                p_junk=0.5,
                confidence=0.0,
                reason_uk="Jev пропущено: детерміноване вето вже спрацювало",
                flags=["JEV_SHORT_CIRCUIT_VETO"],
            )
        elif skip_jev:
            v_jev = JurorVerdict(
                juror_name=JevDecisionJuror.name,
                p_junk=0.5,
                confidence=0.0,
                reason_uk="Jev пропущено за лімітом батчу (поза ціновими лідерами)",
                flags=["JEV_BATCH_BUDGET_SKIP"],
            )
        elif battery_ok:
            v_jev = await self.jev_juror.evaluate(
                offer,
                task,
                task_meta=task_meta,
                transport=transport if transport is not None else self.transport,
            )
        else:
            v_jev = JurorVerdict(
                juror_name=JevDecisionJuror.name,
                p_junk=0.5,
                confidence=0.0,
                reason_uk=f"Jev вимкнено Battery Guard: {battery_msg}",
                flags=["JEV_BATTERY_GUARD_SKIP"],
            )

        verdicts = [v_device, v_price, v_vector, v_jev, v_lexical]
        decision = self.apply_voting_rules(verdicts)
        self._set_cached(cache_key, offer, task_id, decision)
        return decision

    async def verify_offers(
        self,
        offers: list[NormalizedOffer],
        task: ShoppingTask | dict[str, Any],
        *,
        task_meta: Optional[dict[str, Any]] = None,
        bypass_cache: bool = False,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        max_jev_calls: Optional[int] = None,
    ) -> dict[str, JuryDecision]:
        peer_prices = [
            float(o.landed_cost.realistic_landed_uah or o.price_raw)
            for o in offers
            if (o.landed_cost.realistic_landed_uah or o.price_raw) > 0
        ]
        ordered = (
            sorted(
                offers,
                key=lambda o: float(o.landed_cost.realistic_landed_uah or o.price_raw or 1e9),
            )
            if max_jev_calls is not None
            else offers
        )
        jev_used = 0
        results: dict[str, JuryDecision] = {}
        for offer in ordered:
            skip_now = max_jev_calls is not None and jev_used >= max_jev_calls
            dec = await self.verify_offer(
                offer,
                task,
                peer_prices_uah=peer_prices,
                task_meta=task_meta,
                bypass_cache=bypass_cache,
                transport=transport,
                skip_jev=skip_now,
                short_circuit_veto=(max_jev_calls is not None),
            )
            results[offer.offer_id] = dec
            if not self.last_cache_hit and not skip_now:
                jev_v = next((v for v in dec.juror_verdicts if v.juror_name == JevDecisionJuror.name), None)
                if jev_v is not None and "JEV_SHORT_CIRCUIT_VETO" not in jev_v.flags:
                    jev_used += 1
        return results
