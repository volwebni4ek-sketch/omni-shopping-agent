from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Optional, Sequence

import httpx
from pydantic import BaseModel, Field

from omni_agent.core import jury_verifier as _jury_verifier_mod
from omni_agent.core.jury_verifier import check_battery_guard
from omni_agent.core.models import NormalizedOffer, ShoppingTask
from omni_agent.core.page_cleaner import CleanedProductPage, clean_product_html

_ORIG_CHECK_BATTERY_GUARD = check_battery_guard

DEFAULT_LOCAL_VERIFIER_URL = "http://127.0.0.1:11434"
DEFAULT_VISION_MODEL = "gemma4:e4b"
MAX_IMAGE_BYTES = 4 * 1024 * 1024  # 4 MB
DEFAULT_IMAGE_TIMEOUT = 10.0
DEFAULT_LLM_TIMEOUT = 60.0
DEFAULT_CACHE_TTL_DAYS = 7


class VisionVerdict(BaseModel):
    offer_id: str
    visual_match_prob: float = Field(default=0.5, ge=0.0, le=1.0)
    spec_match_prob: float = Field(default=0.5, ge=0.0, le=1.0)
    final_prob: float = Field(default=0.5, ge=0.0, le=1.0)
    hidden_traps: list[str] = Field(default_factory=list)
    verdict_uk: str = ""
    needs_human_check: bool = False
    used_image: bool = False
    model_name: str = ""


def _clamp_prob(value: Any, default: float = 0.5) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    if num != num:  # NaN
        return default
    return round(max(0.0, min(1.0, num)), 4)


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("Empty response content")
    # Strip markdown code fences if a model adds them despite format="json"
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
        text = text.strip()
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("Expected JSON object")
    return parsed


def _normalize_task_dict(task: ShoppingTask | dict[str, Any]) -> dict[str, Any]:
    if isinstance(task, BaseModel):
        return task.model_dump(mode="json")
    return dict(task or {})


def _normalize_offer_dict(offer: NormalizedOffer | dict[str, Any]) -> dict[str, Any]:
    if isinstance(offer, BaseModel):
        return offer.model_dump(mode="json")
    return dict(offer or {})


class MultimodalVisionJudge:
    """
    Local multimodal vision & spec judge powered by Ollama (`/api/chat`, default `gemma4:e4b`).
    - Strictly limits vision evaluations to Top-N finalists (`judge_top_offers(..., top_n=10)`).
    - Downloads product images safely (<= 4 MB, 10s timeout) with SHA-1 disk cache under `data/product_images/`.
    - Caches successful verdicts in SQLite table `vision_verdicts` (TTL 7 days).
    - Strictly fails open when Ollama is offline or image download fails.
    """

    def __init__(
        self,
        *,
        base_url: Optional[str] = None,
        model_name: Optional[str] = None,
        db_path: str | Path = "data/shopping_hub.db",
        image_cache_dir: str | Path = "data/product_images",
        cache_ttl_days: int = DEFAULT_CACHE_TTL_DAYS,
        max_image_bytes: int = MAX_IMAGE_BYTES,
        image_timeout: float = DEFAULT_IMAGE_TIMEOUT,
        llm_timeout: float = DEFAULT_LLM_TIMEOUT,
        ollama_transport: Optional[httpx.AsyncBaseTransport] = None,
        image_transport: Optional[httpx.AsyncBaseTransport] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        env_url = os.environ.get("OMNI_LOCAL_VERIFIER_URL", DEFAULT_LOCAL_VERIFIER_URL).strip()
        env_model = os.environ.get("OMNI_VISION_MODEL", DEFAULT_VISION_MODEL).strip()
        self.base_url = (base_url or env_url or DEFAULT_LOCAL_VERIFIER_URL).rstrip("/")
        self.model_name = model_name or env_model or DEFAULT_VISION_MODEL
        self.db_path = str(db_path)
        self.image_cache_dir = Path(image_cache_dir)
        self.cache_ttl_days = int(cache_ttl_days)
        self.max_image_bytes = int(max_image_bytes)
        self.image_timeout = float(image_timeout)
        self.llm_timeout = float(llm_timeout)
        self._ollama_transport = ollama_transport if ollama_transport is not None else transport
        self._image_transport = image_transport if image_transport is not None else transport
        self._mem_conn: Optional[sqlite3.Connection] = None
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        if self.db_path == ":memory:":
            if self._mem_conn is None:
                self._mem_conn = sqlite3.connect(":memory:", check_same_thread=False)
            return self._mem_conn
        return sqlite3.connect(self.db_path)

    def _init_db(self) -> None:
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        conn = self._connect()
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS vision_verdicts (
                    cache_key TEXT PRIMARY KEY,
                    offer_id TEXT NOT NULL,
                    task_id TEXT NOT NULL DEFAULT '',
                    model_name TEXT NOT NULL,
                    verdict_json TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_vision_verdicts_offer ON vision_verdicts(offer_id)"
            )
            conn.commit()
        finally:
            if self.db_path != ":memory:":
                conn.close()

    def close(self) -> None:
        if self._mem_conn is not None:
            self._mem_conn.close()
            self._mem_conn = None

    def _compute_cache_key(
        self,
        task_dict: dict[str, Any],
        offer_dict: dict[str, Any],
        cleaned_page: Optional[CleanedProductPage],
    ) -> str:
        payload = {
            "model": self.model_name,
            "task_id": task_dict.get("task_id", ""),
            "raw_query": task_dict.get("raw_query", ""),
            "canonical_mpns": task_dict.get("canonical_mpns", []),
            "offer_id": offer_dict.get("offer_id", ""),
            "title": offer_dict.get("title", ""),
            "url": offer_dict.get("url", ""),
            "image_url": offer_dict.get("image_url", ""),
            "cleaned": (
                {
                    "title": cleaned_page.title,
                    "specs_kv": cleaned_page.specs_kv,
                    "detected_flags": cleaned_page.detected_flags,
                    "image_urls": cleaned_page.image_urls[:3],
                }
                if cleaned_page is not None
                else None
            ),
        }
        raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _get_cached_verdict(self, cache_key: str) -> Optional[VisionVerdict]:
        conn = self._connect()
        try:
            if self.cache_ttl_days > 0:
                cur = conn.execute(
                    """
                    SELECT verdict_json FROM vision_verdicts
                    WHERE cache_key = ?
                      AND created_at >= datetime('now', ?)
                    """,
                    (cache_key, f"-{self.cache_ttl_days} days"),
                )
            else:
                cur = conn.execute(
                    "SELECT verdict_json FROM vision_verdicts WHERE cache_key = ?",
                    (cache_key,),
                )
            row = cur.fetchone()
            if row:
                return VisionVerdict.model_validate_json(row[0])
        except (sqlite3.OperationalError, ValueError):
            return None
        finally:
            if self.db_path != ":memory:":
                conn.close()
        return None

    def _set_cached_verdict(
        self,
        cache_key: str,
        task_id: str,
        verdict: VisionVerdict,
    ) -> None:
        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT OR REPLACE INTO vision_verdicts
                    (cache_key, offer_id, task_id, model_name, verdict_json, created_at)
                VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                """,
                (
                    cache_key,
                    verdict.offer_id,
                    task_id,
                    verdict.model_name,
                    verdict.model_dump_json(),
                ),
            )
            conn.commit()
        finally:
            if self.db_path != ":memory:":
                conn.close()

    def _image_cache_path(self, image_url: str) -> Path:
        digest = hashlib.sha1(image_url.encode("utf-8")).hexdigest()
        return self.image_cache_dir / f"{digest}.img"

    async def _fetch_image_b64(self, image_url: str) -> Optional[str]:
        url = (image_url or "").strip()
        if not url or not url.startswith(("http://", "https://")):
            return None

        cache_file = self._image_cache_path(url)
        try:
            if cache_file.exists():
                size = cache_file.stat().st_size
                if 0 < size <= self.max_image_bytes:
                    return base64.b64encode(cache_file.read_bytes()).decode("ascii")
        except OSError:
            pass

        try:
            async with httpx.AsyncClient(
                timeout=self.image_timeout,
                follow_redirects=True,
                transport=self._image_transport,
            ) as client:
                async with client.stream("GET", url) as resp:
                    resp.raise_for_status()
                    content_type = (resp.headers.get("content-type") or "").lower()
                    if content_type.startswith(("text/", "application/json", "application/xml")):
                        return None
                    cl_raw = resp.headers.get("content-length")
                    if cl_raw and cl_raw.isdigit() and int(cl_raw) > self.max_image_bytes:
                        return None

                    buf = bytearray()
                    async for chunk in resp.aiter_bytes():
                        buf.extend(chunk)
                        if len(buf) > self.max_image_bytes:
                            return None

                    if not buf:
                        return None

                    raw_bytes = bytes(buf)
        except Exception:
            return None

        try:
            self.image_cache_dir.mkdir(parents=True, exist_ok=True)
            cache_file.write_bytes(raw_bytes)
        except OSError:
            pass

        return base64.b64encode(raw_bytes).decode("ascii")

    @staticmethod
    def _build_prompt(
        task_dict: dict[str, Any],
        offer_dict: dict[str, Any],
        cleaned_page: Optional[CleanedProductPage],
    ) -> str:
        task_summary = {
            "raw_query": task_dict.get("raw_query", ""),
            "canonical_mpns": task_dict.get("canonical_mpns", []),
            "category": task_dict.get("category", "general"),
            "human_notes": task_dict.get("human_notes", ""),
        }
        offer_summary = {
            "offer_id": offer_dict.get("offer_id", ""),
            "channel": offer_dict.get("channel", ""),
            "title": offer_dict.get("title", ""),
            "price_raw": offer_dict.get("price_raw"),
            "currency": offer_dict.get("currency", ""),
            "specs": offer_dict.get("specs", {}),
        }
        page_summary = (
            {
                "title": cleaned_page.title,
                "specs_kv": cleaned_page.specs_kv,
                "detected_flags": cleaned_page.detected_flags,
                "price_hints": cleaned_page.price_hints[:5],
                "shipping_hints": cleaned_page.shipping_hints[:5],
                "description_excerpt": cleaned_page.description_excerpt[:1000],
            }
            if cleaned_page is not None
            else None
        )

        return (
            "You are a multimodal procurement verification judge. "
            "Compare the target shopping task against the offer details, cleaned product page, "
            "and the attached product image (if provided). Check for model mismatch, accessories/parts-only traps, "
            "110V/US plug traps, privacy filters, camera lens protectors, single-item packs, or refurbished condition.\n"
            "Respond strictly in JSON with keys:\n"
            "  visual_match_prob (float 0..1),\n"
            "  spec_match_prob (float 0..1),\n"
            "  final_prob (float 0..1),\n"
            "  hidden_traps (array of strings),\n"
            "  verdict_uk (concise 1-2 sentence Ukrainian verdict),\n"
            "  needs_human_check (boolean).\n\n"
            f"TASK: {json.dumps(task_summary, ensure_ascii=False)}\n"
            f"OFFER: {json.dumps(offer_summary, ensure_ascii=False)}\n"
            f"CLEANED_PAGE: {json.dumps(page_summary, ensure_ascii=False)}"
        )

    def _fail_open_verdict(
        self,
        offer_id: str,
        cleaned_page: Optional[CleanedProductPage],
        reason: str,
    ) -> VisionVerdict:
        flags = list(cleaned_page.detected_flags) if cleaned_page is not None else []
        flag_note = f" Виявлені прапорці сторінки: {', '.join(flags)}." if flags else ""
        return VisionVerdict(
            offer_id=offer_id,
            visual_match_prob=0.5,
            spec_match_prob=0.5,
            final_prob=0.5,
            hidden_traps=flags,
            verdict_uk=(
                f"Локальна візуальна перевірка недоступна ({reason}; fail-open) — "
                f"рекомендована ручна перевірка.{flag_note}"
            ),
            needs_human_check=True,
            used_image=False,
            model_name=self.model_name,
        )

    async def judge_offer(
        self,
        task_dict: ShoppingTask | dict[str, Any],
        offer: NormalizedOffer | dict[str, Any],
        cleaned_page: Optional[CleanedProductPage] = None,
        force_refresh: bool = False,
    ) -> VisionVerdict:
        t_dict = _normalize_task_dict(task_dict)
        o_dict = _normalize_offer_dict(offer)
        offer_id = str(o_dict.get("offer_id") or "")
        task_id = str(t_dict.get("task_id") or o_dict.get("task_id") or "")

        cache_key = self._compute_cache_key(t_dict, o_dict, cleaned_page)
        if not force_refresh:
            cached = self._get_cached_verdict(cache_key)
            if cached is not None:
                return cached

        image_url = str(o_dict.get("image_url") or "").strip()
        if not image_url and cleaned_page is not None and cleaned_page.image_urls:
            image_url = cleaned_page.image_urls[0]

        image_b64 = await self._fetch_image_b64(image_url) if image_url else None
        used_image = bool(image_b64)

        prompt_text = self._build_prompt(t_dict, o_dict, cleaned_page)
        user_msg: dict[str, Any] = {
            "role": "user",
            "content": prompt_text,
        }
        if image_b64:
            user_msg["images"] = [image_b64]

        request_body = {
            "model": self.model_name,
            "messages": [user_msg],
            "stream": False,
            "format": "json",
            "keep_alive": "2m",
            "options": {
                "num_thread": 6,
                "temperature": 0.1,
            },
        }

        try:
            async with httpx.AsyncClient(
                timeout=self.llm_timeout,
                transport=self._ollama_transport,
            ) as client:
                resp = await client.post(
                    f"{self.base_url}/api/chat",
                    json=request_body,
                )
                resp.raise_for_status()
                body = resp.json()

            content = (
                (body.get("message") or {}).get("content")
                if isinstance(body, dict)
                else None
            )
            if not content and isinstance(body, dict):
                content = body.get("response")
            parsed = _extract_json_object(str(content or ""))
        except Exception as exc:
            return self._fail_open_verdict(
                offer_id=offer_id,
                cleaned_page=cleaned_page,
                reason=type(exc).__name__,
            )

        visual_prob = _clamp_prob(parsed.get("visual_match_prob"), 0.5)
        spec_prob = _clamp_prob(parsed.get("spec_match_prob"), 0.5)
        default_final = (
            round(0.45 * visual_prob + 0.55 * spec_prob, 4)
            if used_image
            else spec_prob
        )
        final_prob = _clamp_prob(parsed.get("final_prob"), default_final)

        raw_traps = parsed.get("hidden_traps") or []
        hidden_traps: list[str] = []
        if isinstance(raw_traps, list):
            for t in raw_traps:
                s = str(t).strip()
                if s and s not in hidden_traps:
                    hidden_traps.append(s)
        if cleaned_page is not None:
            for flag in cleaned_page.detected_flags:
                if flag not in hidden_traps:
                    hidden_traps.append(flag)

        verdict_uk = str(parsed.get("verdict_uk") or "").strip()
        if not verdict_uk:
            verdict_uk = (
                f"Імовірність відповідності {round(final_prob * 100)}%"
                + (f"; виявлено ризики: {', '.join(hidden_traps)}." if hidden_traps else ".")
            )

        needs_human = parsed.get("needs_human_check")
        if isinstance(needs_human, bool):
            needs_human_check = needs_human
        else:
            needs_human_check = bool(final_prob < 0.65 or hidden_traps)

        verdict = VisionVerdict(
            offer_id=offer_id,
            visual_match_prob=visual_prob,
            spec_match_prob=spec_prob,
            final_prob=final_prob,
            hidden_traps=hidden_traps,
            verdict_uk=verdict_uk,
            needs_human_check=needs_human_check,
            used_image=used_image,
            model_name=self.model_name,
        )
        self._set_cached_verdict(cache_key, task_id, verdict)
        return verdict

    async def judge_top_offers(
        self,
        task_dict: ShoppingTask | dict[str, Any],
        offers: Sequence[NormalizedOffer | dict[str, Any]],
        top_n: int = 10,
        cleaned_pages: Optional[dict[str, CleanedProductPage]] = None,
        force_refresh: bool = False,
    ) -> list[VisionVerdict]:
        """
        Evaluate at most `top_n` finalist offers using the multimodal vision judge.
        """
        cap = max(0, int(top_n))
        finalists = list(offers)[:cap]
        verdicts: list[VisionVerdict] = []

        for offer in finalists:
            o_dict = _normalize_offer_dict(offer)
            oid = str(o_dict.get("offer_id") or "")
            url = str(o_dict.get("url") or "")
            cleaned: Optional[CleanedProductPage] = None
            if cleaned_pages:
                cleaned = cleaned_pages.get(oid) or cleaned_pages.get(url)
            verdict = await self.judge_offer(
                task_dict=task_dict,
                offer=offer,
                cleaned_page=cleaned,
                force_refresh=force_refresh,
            )
            verdicts.append(verdict)

        return verdicts


CRITICAL_VISION_TRAPS: frozenset[str] = frozenset(
    {
        "camera_lens_only",
        "privacy_filter",
        "voltage_110v_only",
        "accessory_or_part_only",
        "battery_powered_not_mains",
    }
)

_ANTIBOT_MARKERS: tuple[str, ...] = (
    "cf-turnstile",
    "validatecaptcha",
    "x5sec",
    "datadome",
    "challenge-platform",
)


class VisionRejection(BaseModel):
    offer_id: str
    title: str = ""
    reason: str
    verdict: VisionVerdict


class RefillGateResult(BaseModel):
    accepted_offer_ids: list[str] = Field(default_factory=list)
    verdicts_by_offer_id: dict[str, VisionVerdict] = Field(default_factory=dict)
    rejected: list[VisionRejection] = Field(default_factory=list)
    unverified_fallback_ids: list[str] = Field(default_factory=list)
    slots_requested: int = 10
    slots_verified: int = 0
    attempts_made: int = 0
    vision_status: str = "VERIFIED_100"
    offline_errors: int = 0


def is_verdict_offline_fallback(verdict: VisionVerdict) -> bool:
    """
    Detect fail-open fallback verdicts produced when local Ollama is offline/unreachable.
    """
    if not verdict.needs_human_check or verdict.used_image:
        return False
    msg = (verdict.verdict_uk or "").lower()
    return (
        "недоступн" in msg
        or "fail-open" in msg
        or "offline" in msg
        or (verdict.model_name or "").strip() == ""
    )


def should_reject_vision_verdict(
    verdict: VisionVerdict,
    *,
    min_final_prob: float = 0.60,
    allow_used: bool = False,
    critical_traps: frozenset[str] = CRITICAL_VISION_TRAPS,
) -> tuple[bool, str]:
    """
    Decide whether a VisionVerdict should be rejected by the 100% Vision-Verified Refill Gate.
    Offline fail-open verdicts are handled separately and never falsely rejected.
    """
    if is_verdict_offline_fallback(verdict):
        return False, ""

    for trap in verdict.hidden_traps:
        if trap in critical_traps:
            return True, f"critical_trap:{trap}"

    if not allow_used and "used_or_refurbished" in verdict.hidden_traps:
        return True, "used_or_refurbished_disallowed"

    if verdict.final_prob < min_final_prob:
        return True, f"low_final_prob:{verdict.final_prob:.2f}"

    return False, ""


class VisionRefillGate:
    """
    100% Vision-Verified Refill Gate:
    Iterates ranked offers in order, rejecting critical traps / used items (unless allowed) /
    low final_prob verdicts and pulling subsequent candidates until `slots_needed` verified
    offers are filled (or attempt cap / pool exhaustion / offline fail-open / battery guard triggers).
    """

    def __init__(
        self,
        judge: MultimodalVisionJudge,
        min_final_prob: float = 0.60,
        max_attempts_multiplier: float = 3.0,
        max_consecutive_offline: int = 2,
        fetch_product_html: bool = False,
        page_transport: Optional[httpx.AsyncBaseTransport] = None,
        min_battery_pct: int = 25,
        respect_battery_guard: bool = True,
    ) -> None:
        self.judge = judge
        self.min_final_prob = float(min_final_prob)
        self.max_attempts_multiplier = float(max_attempts_multiplier)
        self.max_consecutive_offline = max(1, int(max_consecutive_offline))
        self.fetch_product_html = bool(fetch_product_html)
        self.page_transport = page_transport
        self.min_battery_pct = int(min_battery_pct)
        self.respect_battery_guard = bool(respect_battery_guard)

    async def _maybe_fetch_cleaned_page(self, url: str) -> Optional[CleanedProductPage]:
        if not self.fetch_product_html:
            return None
        target_url = (url or "").strip()
        if not target_url or not target_url.startswith(("http://", "https://")):
            return None

        headers = {
            "User-Agent": (
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        }
        try:
            async with httpx.AsyncClient(
                timeout=8.0,
                follow_redirects=True,
                transport=self.page_transport,
                headers=headers,
            ) as client:
                resp = await client.get(target_url)
        except Exception:
            return None

        if resp.status_code != 200:
            return None

        body = resp.text or ""
        body_low = body.lower()
        if any(marker in body_low for marker in _ANTIBOT_MARKERS):
            return None

        return clean_product_html(body, url=target_url)

    async def fill_verified_slots(
        self,
        task: ShoppingTask | dict[str, Any],
        ranked_offers: Sequence[NormalizedOffer | dict[str, Any]],
        *,
        slots_needed: int = 10,
        max_attempts: Optional[int] = None,
        cleaned_pages: Optional[dict[str, CleanedProductPage]] = None,
        allow_used: bool = False,
        force_refresh: bool = False,
    ) -> RefillGateResult:
        requested = max(0, int(slots_needed))
        offers_list = list(ranked_offers)

        if self.respect_battery_guard:
            guard_fn = (
                check_battery_guard
                if check_battery_guard is not _ORIG_CHECK_BATTERY_GUARD
                else _jury_verifier_mod.check_battery_guard
            )
            battery_ok, _ = guard_fn(self.min_battery_pct)
            if not battery_ok:
                fallback_ids = [
                    str(_normalize_offer_dict(o).get("offer_id") or "")
                    for o in offers_list[:requested]
                ]
                fallback_ids = [oid for oid in fallback_ids if oid]
                return RefillGateResult(
                    unverified_fallback_ids=fallback_ids,
                    slots_requested=requested,
                    slots_verified=0,
                    attempts_made=0,
                    vision_status="PAUSED_BATTERY",
                    offline_errors=0,
                )

        if requested == 0:
            return RefillGateResult(
                slots_requested=0,
                slots_verified=0,
                attempts_made=0,
                vision_status="VERIFIED_100",
                offline_errors=0,
            )

        cap = (
            max(0, int(max_attempts))
            if max_attempts is not None
            else max(requested, int(requested * self.max_attempts_multiplier))
        )

        accepted_offer_ids: list[str] = []
        accepted_set: set[str] = set()
        rejected: list[VisionRejection] = []
        rejected_set: set[str] = set()
        verdicts_by_offer_id: dict[str, VisionVerdict] = {}
        unverified_fallback_ids: list[str] = []

        attempts_made = 0
        consecutive_offline = 0
        offline_errors = 0
        offline_triggered = False

        for offer in offers_list[:cap]:
            if len(accepted_offer_ids) >= requested:
                break

            o_dict = _normalize_offer_dict(offer)
            oid = str(o_dict.get("offer_id") or "")
            title = str(o_dict.get("title") or "")
            url = str(o_dict.get("url") or "")

            cleaned: Optional[CleanedProductPage] = None
            if cleaned_pages:
                cleaned = cleaned_pages.get(oid) or cleaned_pages.get(url)
            if cleaned is None and self.fetch_product_html and url:
                cleaned = await self._maybe_fetch_cleaned_page(url)

            attempts_made += 1
            verdict = await self.judge.judge_offer(
                task,
                offer,
                cleaned_page=cleaned,
                force_refresh=force_refresh,
            )

            if is_verdict_offline_fallback(verdict):
                consecutive_offline += 1
                offline_errors += 1
                if consecutive_offline >= self.max_consecutive_offline:
                    offline_triggered = True
                    remaining = max(0, requested - len(accepted_offer_ids))
                    for cand in offers_list:
                        if len(unverified_fallback_ids) >= remaining:
                            break
                        cand_id = str(_normalize_offer_dict(cand).get("offer_id") or "")
                        if (
                            cand_id
                            and cand_id not in accepted_set
                            and cand_id not in rejected_set
                            and cand_id not in unverified_fallback_ids
                        ):
                            unverified_fallback_ids.append(cand_id)
                    break
            else:
                consecutive_offline = 0
                verdicts_by_offer_id[oid] = verdict
                is_rejected, reason = should_reject_vision_verdict(
                    verdict,
                    min_final_prob=self.min_final_prob,
                    allow_used=allow_used,
                )
                if is_rejected:
                    rejected.append(
                        VisionRejection(
                            offer_id=oid,
                            title=title,
                            reason=reason,
                            verdict=verdict,
                        )
                    )
                    if oid:
                        rejected_set.add(oid)
                else:
                    if oid:
                        accepted_offer_ids.append(oid)
                        accepted_set.add(oid)

        if (
            not offline_triggered
            and offline_errors > 0
            and len(accepted_offer_ids) == 0
            and len(rejected) == 0
        ):
            offline_triggered = True
            for cand in offers_list[:requested]:
                cand_id = str(_normalize_offer_dict(cand).get("offer_id") or "")
                if cand_id and cand_id not in unverified_fallback_ids:
                    unverified_fallback_ids.append(cand_id)

        if offline_triggered:
            vision_status = "UNVERIFIED_OFFLINE"
        elif (
            len(accepted_offer_ids) >= min(requested, len(offers_list))
            and len(accepted_offer_ids) > 0
        ):
            vision_status = "VERIFIED_100"
        else:
            vision_status = "PARTIAL_POOL_EXHAUSTED"

        return RefillGateResult(
            accepted_offer_ids=accepted_offer_ids,
            verdicts_by_offer_id=verdicts_by_offer_id,
            rejected=rejected,
            unverified_fallback_ids=unverified_fallback_ids,
            slots_requested=requested,
            slots_verified=len(accepted_offer_ids),
            attempts_made=attempts_made,
            vision_status=vision_status,
            offline_errors=offline_errors,
        )

