from __future__ import annotations

import copy
import json
import os
import re
from typing import Any

import httpx

ALLOWED_CHANNELS = {
    "aliexpress",
    "prom",
    "rozetka",
    "hotline",
    "olx",
    "amazon_de",
    "idealo_de",
    "ceneo_pl",
}

CHANNEL_PATTERNS: list[tuple[str, str]] = [
    (r"\b(аліекспрес\w*|алі\b|алиэкспресс\w*|али\b|aliexpress)", "aliexpress"),
    (r"\b(пром\w*|prom(?:\.ua)?)", "prom"),
    (r"\b(розетк\w*|rozetka)", "rozetka"),
    (r"\b(хотлайн\w*|hotline)", "hotline"),
    (r"\b(олх|olx)", "olx"),
    (r"\b(амазон\w*|amazon)", "amazon_de"),
    (r"\b(ідеало|idealo)", "idealo_de"),
    (r"\b(ценео|ceneo)", "ceneo_pl"),
]

# Tokens that look alphanumeric with digits but are specs/units rather than model MPNs
_SPEC_TOKEN_RE = re.compile(
    r"^(?:\d+(?:v|в|w|вт|a|а|ah|mah|wh|kw|квт|mm|мм|cm|см|kg|кг|gb|tb|hz|гц|k|p|s|pack|шт|eur|usd|uah)|18650|21700|26650|32650|32700|220v|230v|110v|12v|24v|48v)$",
    re.IGNORECASE,
)

# Brand + model (e.g. "SUNKKO 737G+", "GLITTER 801D", "UNI-T UT210E", "LG 43SQ700S-W")
_BRAND_MODEL_RE = re.compile(
    r"\b([A-Za-z][A-Za-z0-9\-]{1,14})\s+([A-Za-z0-9]{1,8}[0-9][A-Za-z0-9\-\+]{0,12})(?![A-Za-z0-9])"
)
# Standalone model codes (e.g. "737G+", "801D", "709AD+", "UT210E")
_MPN_TOKEN_RE = re.compile(
    r"\b(?=[A-Za-z0-9\-\+]*\d)(?=[A-Za-z0-9\-\+]*[A-Za-z])[A-Za-z0-9][A-Za-z0-9\-\+]{2,14}(?![A-Za-z0-9])"
)

_EXCLUDE_CLAUSE_RE = re.compile(
    r"(?:без|крім|виключити|не\s+треба|не\s+потрібн\w*)\s+([а-яіїєґa-z0-9\s\-]{3,40})",
    re.IGNORECASE,
)


def _extract_channels(text: str) -> list[str]:
    found: list[str] = []
    low = text.lower()
    for pat, ch in CHANNEL_PATTERNS:
        if re.search(pat, low) and ch not in found:
            found.append(ch)
    return found


def _extract_models_and_mpns(text: str) -> tuple[list[str], list[str]]:
    """Return (brand_models, mpns) extracted from user instructions."""
    brand_models: list[str] = []
    mpns: list[str] = []
    seen_bm: set[str] = set()
    seen_mpn: set[str] = set()

    for m in _BRAND_MODEL_RE.finditer(text):
        brand, model = m.group(1).strip(), m.group(2).strip()
        if _SPEC_TOKEN_RE.match(model):
            continue
        if brand.lower() in ("for", "and", "the", "with", "from", "max", "min", "ac", "dc"):
            continue
        bm = f"{brand} {model}"
        if bm.lower() not in seen_bm:
            seen_bm.add(bm.lower())
            brand_models.append(bm)
        if model.lower() not in seen_mpn:
            seen_mpn.add(model.lower())
            mpns.append(model)

    for m in _MPN_TOKEN_RE.finditer(text):
        tok = m.group(0).strip()
        if _SPEC_TOKEN_RE.match(tok):
            continue
        if tok.lower() not in seen_mpn:
            seen_mpn.add(tok.lower())
            mpns.append(tok)

    return brand_models, mpns


_NAIVE_EXCLUDE_WORDS: frozenset[str] = frozenset({
    "cheap", "broken", "no-name", "noname", "no name", "bad", "fake", "low quality",
    "accessory", "accessories", "дешевий", "поганий", "зламаний", "ноунейм",
    "з пошуку", "чого точно не підходить", "не підходить", "обмежень",
})


def _sanitize_exclude_keywords(items: list[Any]) -> list[str]:
    clean: list[str] = []
    seen: set[str] = set()
    for raw in items:
        s = re.sub(r"\s+", " ", str(raw or "")).strip(" .,;:-")
        low = s.lower()
        if not s or len(s) < 2 or len(s) > 36:
            continue
        if low in _NAIVE_EXCLUDE_WORDS or any(bad in low for bad in ("чого точно", "з пошуку", "не підходить")):
            continue
        if low not in seen:
            seen.add(low)
            clean.append(s)
    return clean


def _extract_excludes(text: str) -> list[str]:
    excludes: list[str] = []
    seen: set[str] = set()
    for m in _EXCLUDE_CLAUSE_RE.finditer(text):
        phrase = m.group(1).strip(" .,;:")
        # Cut at conjunctions/punctuation
        phrase = re.split(r"[,.;!?\n]|\bта\b|\bі\b|\bале\b|\bособливо\b|\bшука", phrase, maxsplit=1)[0].strip()
        if len(phrase) >= 3 and phrase.lower() not in seen:
            seen.add(phrase.lower())
            excludes.append(phrase)
    return _sanitize_exclude_keywords(excludes)


def refine_task_deterministic(task: dict[str, Any], instructions: str) -> dict[str, Any]:
    """
    Deterministically rebuilds a task's queries, models, channels, and exclusions
    from plain Ukrainian/English user instructions (zero external API required).
    """
    updated = copy.deepcopy(task)
    clean_instr = (instructions or "").strip()
    if not clean_instr:
        return updated

    # 1. Channels: if user explicitly specified channels, use them; otherwise keep existing
    explicit_channels = _extract_channels(clean_instr)
    if explicit_channels:
        updated["channels"] = explicit_channels
    elif not updated.get("channels"):
        updated["channels"] = ["aliexpress", "prom", "rozetka"]

    # 2. Extract concrete models & MPNs
    brand_models, mpns = _extract_models_and_mpns(clean_instr)
    if mpns:
        updated["canonical_mpns"] = mpns[:10]

    # 3. Extract negative constraints
    excludes = _extract_excludes(clean_instr)
    if excludes:
        prev_ex = [str(x) for x in (updated.get("exclude_keywords") or []) if str(x).strip()]
        merged_ex = list(dict.fromkeys(prev_ex + excludes))
        updated["exclude_keywords"] = merged_ex[:12]

    # 4. Build base subject from previous raw_query (strip old parenthetical model lists)
    old_raw = str(updated.get("raw_query") or "").strip()
    base_subject = re.split(r"[\(:]", old_raw, maxsplit=1)[0].strip() or old_raw

    # Clean requirement note (keep concise)
    short_instr = re.sub(r"\s+", " ", clean_instr)[:160]
    if brand_models:
        updated["raw_query"] = f"{base_subject} ({', '.join(brand_models[:6])})"
    else:
        updated["raw_query"] = f"{base_subject} — {short_instr}"

    # 5. Rebuild search_queries & queries_i18n
    new_search_queries: list[str] = []
    if brand_models:
        for bm in brand_models[:6]:
            new_search_queries.append(bm)
    elif mpns:
        for mpn in mpns[:6]:
            new_search_queries.append(f"{base_subject} {mpn}".strip())
    else:
        new_search_queries.append(f"{base_subject} {short_instr[:70]}".strip())

    updated["search_queries"] = new_search_queries
    uk_q = f"{base_subject} {' '.join(brand_models[:2] or mpns[:2])}".strip() if (brand_models or mpns) else f"{base_subject} {short_instr[:60]}".strip()
    en_q = " ".join(brand_models[:2]) if brand_models else (new_search_queries[0] if new_search_queries else uk_q)
    updated["queries_i18n"] = {"uk": uk_q[:120], "en": en_q[:120]}

    # Rebuild channel_queries cleanly so stale channel-specific queries are replaced
    ch_queries: dict[str, list[str]] = {}
    if "aliexpress" in updated["channels"]:
        ch_queries["aliexpress"] = list(new_search_queries)
    if "prom" in updated["channels"]:
        ch_queries["prom"] = [
            f"{base_subject} {q}".strip() if base_subject.lower() not in q.lower() else q
            for q in new_search_queries
        ]
    if ch_queries:
        updated["channel_queries"] = ch_queries
    else:
        updated.pop("channel_queries", None)

    return updated


async def refine_task_from_instructions(
    task: dict[str, Any],
    instructions: str,
    *,
    use_llm: bool = True,
) -> tuple[dict[str, Any], str]:
    """
    Refines a shopping task using local Ollama (Gemma 4 E4B when OMNI_LOCAL_VERIFIER_URL is set),
    then Gemini API (when GEMINI_API_KEY is set), with automatic deterministic fallback.
    """
    if use_llm:
        ollama_url = os.environ.get("OMNI_LOCAL_VERIFIER_URL", "").strip()
        if ollama_url:
            try:
                ollama_task = await _refine_with_ollama(task, instructions, ollama_url)
                if ollama_task is not None:
                    return ollama_task, "ollama"
            except Exception:
                pass

        api_key = os.environ.get("GEMINI_API_KEY", "").strip()
        if api_key:
            try:
                llm_task = await _refine_with_gemini(task, instructions, api_key)
                if llm_task is not None:
                    return llm_task, "gemini"
            except Exception:
                pass
    return refine_task_deterministic(task, instructions), "deterministic"


def _build_refinement_prompt(task: dict[str, Any], instructions: str) -> str:
    return (
        "Ти — експерт із підбору техніки та формування пошукових запитів для маркетплейсів "
        "(AliExpress, Prom.ua, Rozetka, Hotline, OLX, Amazon.de).\n"
        "Користувач хоче СФОРМУВАТИ або ПЕРЕФОРМУВАТИ задачу пошуку товару за вимогами.\n\n"
        f"Поточна задача (JSON):\n{json.dumps(task, ensure_ascii=False)}\n\n"
        f"Вимоги користувача:\n{instructions}\n\n"
        "Поверни ТІЛЬКИ валідний JSON-об'єкт з такими ключами:\n"
        "- raw_query: зрозуміла коротка українська назва задачі з вимогами і моделями\n"
        "- canonical_mpns: масив конкретних реальних кодів моделей (MPN), які точно відповідають вимогам (прибери непідходящі старі моделі!)\n"
        "- queries_i18n: об'єкт {\"uk\": \"...\", \"en\": \"...\"}\n"
        "- search_queries: масив 3-6 точних пошукових запитів (англійською для міжнародних моделей)\n"
        "- channel_queries: об'єкт, напр. {\"aliexpress\": [...], \"prom\": [...]} з оптимальними запитами під кожен канал\n"
        "- channels: масив каналів зі списку [\"aliexpress\", \"prom\", \"rozetka\", \"hotline\", \"olx\", \"amazon_de\", \"idealo_de\", \"ceneo_pl\"]\n"
        "- exclude_keywords: масив слів/моделей, які треба виключити (для аксесуарів обов'язково виключи самі смартфони/пристрої та чужі варіанти як XL!)\n"
        "- max_budget_uah: число (максимальний бюджет у грн, якщо вказано або логічно для категорії)\n"
        "- target_price_uah: число (цільова хороша ціна у грн)\n"
        "- next_tier_benefit_uk: 1-2 коротких речення українською: який реальний практичний бенефіт дає наступна сходинка бюджету вище (що кращого можна отримати, якщо додати трохи грошей)\n"
    )


def _apply_parsed_llm_task(task: dict[str, Any], parsed: Any) -> dict[str, Any] | None:
    if not isinstance(parsed, dict) or not parsed.get("raw_query"):
        return None
    updated = copy.deepcopy(task)
    updated["raw_query"] = str(parsed["raw_query"]).strip()[:200]
    if isinstance(parsed.get("canonical_mpns"), list):
        updated["canonical_mpns"] = [str(x).strip() for x in parsed["canonical_mpns"] if str(x).strip()][:12]
    if isinstance(parsed.get("queries_i18n"), dict):
        updated["queries_i18n"] = {
            str(k): str(v).strip()[:140]
            for k, v in parsed["queries_i18n"].items()
            if str(v).strip()
        }
    if isinstance(parsed.get("search_queries"), list) and parsed["search_queries"]:
        updated["search_queries"] = [str(x).strip()[:120] for x in parsed["search_queries"] if str(x).strip()][:8]
    if isinstance(parsed.get("channels"), list):
        valid_ch = [str(c).strip().lower() for c in parsed["channels"] if str(c).strip().lower() in ALLOWED_CHANNELS]
        if valid_ch:
            updated["channels"] = list(dict.fromkeys(valid_ch))
    if isinstance(parsed.get("channel_queries"), dict):
        clean_cq: dict[str, list[str]] = {}
        for ch, qs in parsed["channel_queries"].items():
            ch_l = str(ch).strip().lower()
            if ch_l in ALLOWED_CHANNELS and isinstance(qs, list):
                clean_list = [str(q).strip()[:120] for q in qs if str(q).strip()][:6]
                if clean_list:
                    clean_cq[ch_l] = clean_list
        if clean_cq:
            updated["channel_queries"] = clean_cq
    if isinstance(parsed.get("exclude_keywords"), list):
        updated["exclude_keywords"] = _sanitize_exclude_keywords(parsed["exclude_keywords"])[:20]
    for k_num in ("max_budget_uah", "target_price_uah"):
        val = parsed.get(k_num)
        if isinstance(val, (int, float)) and val > 0:
            updated[k_num] = round(float(val), 2)
    if parsed.get("category") and str(parsed["category"]).strip():
        updated["category"] = re.sub(r"[^a-z0-9_]+", "_", str(parsed["category"]).strip().lower()).strip("_") or "general"
    if parsed.get("tier_summary_uk"):
        updated["tier_summary_uk"] = str(parsed["tier_summary_uk"]).strip()[:900]
    if parsed.get("next_tier_benefit_uk"):
        updated["next_tier_benefit_uk"] = str(parsed["next_tier_benefit_uk"]).strip()[:320]
    return updated


def _extract_json_object(raw_text: str) -> dict[str, Any] | None:
    """Robustly parse a JSON object even if wrapped in markdown fences or thinking preamble."""
    txt = (raw_text or "").strip()
    if not txt:
        return None
    # Strip <think>...</think> blocks if any model emitted inline tags
    txt = re.sub(r"<think>.*?</think>", "", txt, flags=re.DOTALL | re.IGNORECASE).strip()
    # Strip markdown code fences
    m_fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", txt, flags=re.DOTALL)
    if m_fence:
        txt = m_fence.group(1).strip()
    try:
        parsed = json.loads(txt)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        pass
    start = txt.find("{")
    end = txt.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(txt[start : end + 1])
            return parsed if isinstance(parsed, dict) else None
        except Exception:
            return None
    return None


async def _unload_small_ollama_model(base_url: str, target_model: str, transport: Any = None) -> None:
    """Best-effort unload of smaller JEV model (e.g. gemma4:e2b) before heavy thinking on 16GB laptops."""
    jev_model = (os.environ.get("OMNI_JEV_MODEL") or "gemma4:e2b").strip()
    if not jev_model or jev_model == target_model:
        return
    try:
        async with httpx.AsyncClient(timeout=5.0, transport=transport) as client:
            await client.post(
                f"{base_url.rstrip('/')}/api/generate",
                json={"model": jev_model, "prompt": "", "keep_alive": 0},
            )
    except Exception:
        pass


async def _call_best_architect_json(
    prompt: str,
    *,
    think: bool = True,
    timeout_ollama: float = 240.0,
    timeout_gemini: float = 60.0,
    transport: Any = None,
) -> tuple[dict[str, Any] | None, str]:
    """
    Call the architect LLM with thinking enabled.
    By default prefers local Ollama (gemma4:e4b with think=True) so everything runs locally
    at zero cost, falling back to Gemini when Ollama is unavailable (or first if
    OMNI_ARCHITECT_PREFER_GEMINI=1 is explicitly set).
    Returns (parsed_json_dict | None, model_label).
    """
    prefer_gemini = os.environ.get("OMNI_ARCHITECT_PREFER_GEMINI", "").strip() in {"1", "true", "yes"}

    async def _try_gemini() -> tuple[dict[str, Any] | None, str]:
        api_key = os.environ.get("GEMINI_API_KEY", "").strip()
        if not api_key:
            return None, ""
        gem_model = (os.environ.get("OMNI_ARCHITECT_GEMINI_MODEL") or "gemini-2.5-flash").strip()
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{gem_model}:generateContent?key={api_key}"
        gen_cfg: dict[str, Any] = {
            "responseMimeType": "application/json",
            "temperature": 0.25,
        }
        if think and "2.5" in gem_model:
            gen_cfg["thinkingConfig"] = {"thinkingBudget": 4096}
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": gen_cfg,
        }
        try:
            async with httpx.AsyncClient(timeout=timeout_gemini, transport=transport) as client:
                resp = await client.post(url, json=payload)
                if resp.status_code == 200:
                    data = resp.json()
                    parts = ((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
                    text_chunks = [str(p.get("text") or "") for p in parts if not p.get("thought")]
                    parsed = _extract_json_object("\n".join(text_chunks))
                    if parsed is not None:
                        return parsed, f"gemini ({gem_model})"
        except Exception:
            pass
        return None, ""

    async def _try_ollama() -> tuple[dict[str, Any] | None, str]:
        ollama_url = os.environ.get("OMNI_LOCAL_VERIFIER_URL", "").strip()
        if not ollama_url:
            return None, ""
        model = (
            os.environ.get("OMNI_ARCHITECT_MODEL")
            or os.environ.get("OMNI_VISION_MODEL")
            or "gemma4:e4b"
        ).strip()
        try:
            threads = max(1, int(os.environ.get("OMNI_OLLAMA_THREADS", "6")))
        except ValueError:
            threads = 6
        await _unload_small_ollama_model(ollama_url, model, transport=transport)
        endpoint = f"{ollama_url.rstrip('/')}/api/chat"
        base_payload: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
            "format": "json",
            "keep_alive": "3m",
            "options": {"num_thread": threads, "temperature": 0.25, "num_predict": 2048},
        }
        if think:
            base_payload["think"] = True
        try:
            async with httpx.AsyncClient(timeout=timeout_ollama, transport=transport) as client:
                resp = await client.post(endpoint, json=base_payload)
                if resp.status_code == 400 and think:
                    base_payload.pop("think", None)
                    resp = await client.post(endpoint, json=base_payload)
                if resp.status_code == 200:
                    data = resp.json()
                    msg = data.get("message") or {}
                    text = str(msg.get("content") or "").strip()
                    parsed = _extract_json_object(text)
                    if parsed is not None:
                        think_tag = " + thinking" if (think and msg.get("thinking")) else ""
                        return parsed, f"ollama ({model}{think_tag})"
        except Exception:
            pass
        return None, ""

    providers = (_try_gemini, _try_ollama) if prefer_gemini else (_try_ollama, _try_gemini)
    for fn in providers:
        parsed, label = await fn()
        if parsed is not None:
            return parsed, label

    return None, "deterministic"


async def _refine_with_ollama(
    task: dict[str, Any],
    instructions: str,
    base_url: str,
) -> dict[str, Any] | None:
    model = (
        os.environ.get("OMNI_ARCHITECT_MODEL")
        or os.environ.get("OMNI_VISION_MODEL")
        or "gemma4:e4b"
    ).strip()
    try:
        threads = max(1, int(os.environ.get("OMNI_OLLAMA_THREADS", "6")))
    except ValueError:
        threads = 6
    await _unload_small_ollama_model(base_url, model)
    payload: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": _build_refinement_prompt(task, instructions)}],
        "stream": False,
        "format": "json",
        "think": True,
        "keep_alive": "3m",
        "options": {"num_thread": threads, "temperature": 0.2, "num_predict": 2048},
    }
    endpoint = f"{base_url.rstrip('/')}/api/chat"
    async with httpx.AsyncClient(timeout=180.0) as client:
        resp = await client.post(endpoint, json=payload)
        if resp.status_code == 400:
            payload.pop("think", None)
            resp = await client.post(endpoint, json=payload)
        if resp.status_code != 200:
            return None
        data = resp.json()
    text = str(((data.get("message") or {}).get("content")) or "").strip()
    parsed = _extract_json_object(text)
    if parsed is None:
        return None
    return _apply_parsed_llm_task(task, parsed)


async def _refine_with_gemini(
    task: dict[str, Any],
    instructions: str,
    api_key: str,
) -> dict[str, Any] | None:
    prompt = _build_refinement_prompt(task, instructions)
    gem_model = (os.environ.get("OMNI_ARCHITECT_GEMINI_MODEL") or "gemini-2.5-flash").strip()
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{gem_model}:generateContent?key={api_key}"
    gen_cfg: dict[str, Any] = {"responseMimeType": "application/json", "temperature": 0.2}
    if "2.5" in gem_model:
        gen_cfg["thinkingConfig"] = {"thinkingBudget": 4096}
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": gen_cfg,
    }
    async with httpx.AsyncClient(timeout=60.0) as client:
        resp = await client.post(url, json=payload)
        if resp.status_code != 200:
            return None
        data = resp.json()
    parts = ((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
    text = "\n".join(str(p.get("text") or "") for p in parts if not p.get("thought")).strip()
    parsed = _extract_json_object(text)
    if parsed is None:
        return None
    return _apply_parsed_llm_task(task, parsed)


_ACCESSORY_KEYWORDS = (
    "скло",
    "стекло",
    "плівк",
    "пленк",
    "чохол",
    "чехол",
    "кабель",
    "ремінець",
    "ремешок",
    "накладка",
    "бампер",
    "screen protector",
    "tempered glass",
)


def _extract_budget_uah(text: str) -> tuple[float | None, float | None]:
    """Extract (target_uah, max_uah) from Ukrainian/English budget hints like 'до 1500 грн' or '70-150$'."""
    low = text.lower()
    # Range in USD/EUR: e.g. 70-150$ or 70-150 баксів
    m_usd_rng = re.search(r"(\d{2,5})\s*[-–]\s*(\d{2,5})\s*(?:\$|usd|бакс\w*|дол\w*)", low)
    if m_usd_rng:
        lo, hi = float(m_usd_rng.group(1)), float(m_usd_rng.group(2))
        return round(((lo + hi) / 2.0) * 42.5, 0), round(hi * 43.0, 0)
    # Single max in USD: e.g. до 100$ / бюджет 120 баксів
    m_usd = re.search(r"(?:до|бюджет|max|<=?)\s*\$?\s*(\d{2,5})\s*(?:\$|usd|бакс\w*|дол\w*)", low)
    if m_usd:
        hi = float(m_usd.group(1))
        return round(hi * 0.75 * 42.5, 0), round(hi * 43.0, 0)
    # Range in UAH: e.g. 500-1500 грн
    m_uah_rng = re.search(r"(\d{2,6})\s*[-–]\s*(\d{2,6})\s*(?:грн|₴|uah)", low)
    if m_uah_rng:
        lo, hi = float(m_uah_rng.group(1)), float(m_uah_rng.group(2))
        return round((lo + hi) / 2.0, 0), round(hi, 0)
    # Single max in UAH: e.g. до 1500 грн / бюджет 2000 ₴
    m_uah = re.search(r"(?:до|бюджет|max|<=?)\s*(\d{2,6})\s*(?:грн|₴|uah)", low)
    if m_uah:
        hi = float(m_uah.group(1))
        return round(hi * 0.7, 0), round(hi, 0)
    return None, None


def _match_owned_device(text: str, devices_path: str = "local_relay/my_devices.json") -> dict[str, Any] | None:
    from pathlib import Path

    p = Path(devices_path)
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        low = text.lower()
        for dev in data.get("devices") or []:
            candidates = [str(dev.get("model") or ""), f"{dev.get('brand', '')} {dev.get('model', '')}".strip()]
            candidates.extend(str(a) for a in (dev.get("compatible_aliases") or []))
            for alias in candidates:
                a_clean = alias.strip().lower()
                if len(a_clean) >= 4 and a_clean in low:
                    return dev
    except Exception:
        pass
    return None


def _clean_marketplace_query(raw_text: str) -> str:
    """Strip conversational requirement/budget/exclusion tails so marketplaces get crisp 3-7 word queries."""
    cleaned = re.split(
        r",?\s+(?:щоб\b|чтобы\b|бюджет\b|до\s+\d+|без\b|крім\b|виключити\b|не\s+треба\b)",
        raw_text.strip(),
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,.;:-")
    return cleaned[:90] or raw_text.strip()[:90]


async def compile_new_task_from_prompt(
    raw_text: str,
    *,
    task_id: str,
    devices_path: str = "local_relay/my_devices.json",
    use_llm: bool = True,
) -> tuple[dict[str, Any], str]:
    """
    Compiles a user's free-text product request (with requirements, exclusions, and budget)
    into a clean, guarded marketplace task with device auto-linking, accessory trap protection,
    and optional Gemini next-tier budget benefit advice.
    """
    clean_text = (raw_text or "").strip()
    short_q = _clean_marketplace_query(clean_text)
    explicit_channels = _extract_channels(clean_text)
    brand_models, mpns = _extract_models_and_mpns(clean_text)
    excludes = _extract_excludes(clean_text)
    target_uah, max_uah = _extract_budget_uah(clean_text)

    # Auto-link personal device from my_devices.json
    matched_dev = _match_owned_device(clean_text, devices_path=devices_path)
    target_device_id: str | None = None
    if matched_dev:
        target_device_id = str(matched_dev.get("device_id") or "")
        for ex in matched_dev.get("must_exclude") or []:
            if str(ex).strip() and str(ex).strip().lower() not in {e.lower() for e in excludes}:
                excludes.append(str(ex).strip())

    # Accessory-vs-main-device trap guard (prevents screen glass / case queries from returning smartphones!)
    low_all = clean_text.lower()
    is_accessory = any(k in low_all for k in _ACCESSORY_KEYWORDS)
    if is_accessory:
        for trap in ("смартфон", "телефон", "128GB", "256GB", "512GB"):
            if trap.lower() not in {e.lower() for e in excludes}:
                excludes.append(trap)
        if any(k in low_all for k in ("скло", "стекло", "screen protector", "tempered glass")):
            for cam_trap in ("на камеру", "для камери", "camera lens", "Optik", "чохол", "case"):
                if cam_trap.lower() not in {e.lower() for e in excludes}:
                    excludes.append(cam_trap)
        if max_uah is None:
            max_uah = 2200.0
            target_uah = 800.0

    channels = explicit_channels or ["aliexpress", "prom", "rozetka", "amazon_de"]
    search_queries = [short_q]
    if brand_models:
        for bm in brand_models[:4]:
            if bm.lower() not in short_q.lower():
                search_queries.append(bm)

    base_task: dict[str, Any] = {
        "task_id": task_id,
        "raw_query": clean_text[:180],
        "canonical_mpns": mpns[:8],
        "queries_i18n": {"uk": short_q, "en": short_q},
        "search_queries": search_queries,
        "exclude_keywords": excludes[:20],
        "category": "general",
        "allowed_conditions": ["brand_new", "open_box"],
        "estimated_weight_kg": 0.2 if is_accessory else 1.0,
        "customs_mode": "standard_150eur",
        "channels": channels,
    }
    if target_device_id:
        base_task["target_device_id"] = target_device_id
    if max_uah is not None:
        base_task["max_budget_uah"] = max_uah
    if target_uah is not None:
        base_task["target_price_uah"] = target_uah

    if use_llm:
        ollama_url = os.environ.get("OMNI_LOCAL_VERIFIER_URL", "").strip()
        if ollama_url:
            try:
                ollama_task = await _refine_with_ollama(base_task, clean_text, ollama_url)
                if ollama_task is not None:
                    merged_ex = list(dict.fromkeys((ollama_task.get("exclude_keywords") or []) + excludes))
                    ollama_task["exclude_keywords"] = merged_ex[:22]
                    if target_device_id and not ollama_task.get("target_device_id"):
                        ollama_task["target_device_id"] = target_device_id
                    return ollama_task, "ollama"
            except Exception:
                pass

        api_key = os.environ.get("GEMINI_API_KEY", "").strip()
        if api_key:
            try:
                llm_task = await _refine_with_gemini(base_task, clean_text, api_key)
                if llm_task is not None:
                    # Preserve hard device/accessory excludes even after LLM compilation
                    merged_ex = list(dict.fromkeys((llm_task.get("exclude_keywords") or []) + excludes))
                    llm_task["exclude_keywords"] = merged_ex[:22]
                    if target_device_id and not llm_task.get("target_device_id"):
                        llm_task["target_device_id"] = target_device_id
                    return llm_task, "gemini"
            except Exception:
                pass

    return base_task, "deterministic"


async def _fetch_architect_web_context(query: str) -> str:
    """Best-effort fail-open web market context (DuckDuckGo) so local LLMs know 2025-2026 hit models."""
    try:
        import asyncio
        from omni_agent.core.market_radar import fetch_web_market_context

        short_q = _clean_marketplace_query(query)
        snippets = await asyncio.to_thread(fetch_web_market_context, short_q, 5, 5.0)
        if not snippets:
            return ""
        lines = []
        for s in snippets[:5]:
            t = str(s.get("title") or "").strip()
            sn = str(s.get("snippet") or "").strip()
            if t or sn:
                lines.append(f"- {t}: {sn[:180]}")
        return "\n".join(lines)
    except Exception:
        return ""


def _fallback_clarifying_interview(raw_text: str) -> dict[str, Any]:
    """Deterministic fallback clarifying questions when LLM is offline."""
    short_q = _clean_marketplace_query(raw_text)
    target_uah, max_uah = _extract_budget_uah(raw_text)
    budget_note = f"до {int(max_uah)} ₴" if max_uah else "поки не вказано"
    return {
        "understood_goal_uk": f"Ви шукаєте: {short_q} (бюджет: {budget_note}).",
        "detected_category": "general",
        "preliminary_models": [],
        "questions": [
            {
                "id": 1,
                "question_uk": "Який головний сценарій використання та форм-фактор?",
                "options_uk": ["Для дому / хобі", "Напівпрофі / щоденна робота", "Максимально компактний / портативний"],
            },
            {
                "id": 2,
                "question_uk": "Які 2–3 характеристики обов'язкові (без чого точно не підходить)?",
                "options_uk": ["Живлення / автономність / USB-C", "Підключення (Bluetooth / MIDI / Wi-Fi)", "Конкретний бренд або стандарт"],
            },
            {
                "id": 3,
                "question_uk": "Де краще купувати і наскільки терміново?",
                "options_uk": ["AliExpress ок (дешевше, чекаю 2–3 тижні)", "Тільки Україна (Rozetka/Prom/Hotline, 1–2 дні)", "Порівняти і УА, і AliExpress, і Amazon DE"],
            },
            {
                "id": 4,
                "question_uk": "Що точно ВИКЛЮЧИТИ з пошуку (іграшки, аксесуари, б/в, інші версії)?",
                "options_uk": ["Виключити іграшки та дешевий ноунейм", "Тільки нове (без OLX / б/в)", "Немає особливих обмежень"],
            },
        ],
    }


async def generate_clarifying_interview(
    raw_text: str,
    *,
    use_web: bool = True,
    use_llm: bool = True,
    transport: Any = None,
) -> tuple[dict[str, Any], str]:
    """
    Mandatory Step 1 of AI Task Architect:
    Uses the best available thinking LLM (+ optional DuckDuckGo web context) to analyze
    the user's raw request and produce 3-5 sharp, domain-specific clarifying questions
    with concrete options BEFORE creating marketplace queries.
    """
    clean_text = (raw_text or "").strip()
    if not use_llm:
        return _fallback_clarifying_interview(clean_text), "deterministic"

    web_ctx = await _fetch_architect_web_context(clean_text) if use_web else ""
    web_block = f"\nСвіжий контекст ринку (веб-пошук):\n{web_ctx}\n" if web_ctx else ""

    prompt = (
        "Ти — старший AI-Архітектор закупівель (експерт по техніці, AliExpress, Rozetka, Prom, Hotline, Amazon DE).\n"
        "Користувач хоче додати нову задачу пошуку товару, але його опис може бути неповним або розмовним.\n"
        "Твоя задача на ЦЬОМУ кроці — НЕ створювати пошукові запити одразу, а глибоко проаналізувати семантику "
        "запиту й поставити 3–5 найважливіших уточнюючих питань українською мовою, щоб потім зібрати ідеальні "
        "запити під кожен маркетплейс без сміття й непорозумінь.\n\n"
        f"Запит користувача:\n{clean_text}\n"
        f"{web_block}\n"
        "Поверни ТІЛЬКИ валідний JSON-об'єкт з такими ключами:\n"
        '- "understood_goal_uk": 1-2 речення українською — як ти зрозумів задачу користувача\n'
        '- "detected_category": короткий snake_case код категорії англійською (напр. "midi_synth", "laser_level", "coffee_grinder")\n'
        '- "preliminary_models": масив 3-6 реальних популярних моделей-орієнтирів у цьому бюджеті (англійською, бренд + модель)\n'
        '- "questions": масив із 3-5 об\'єктів, де кожен має:\n'
        '    - "id": номер 1..5\n'
        '    - "question_uk": чітке практичне питання (чому це впливає на вибір моделі)\n'
        '    - "options_uk": масив із 2-4 коротких варіантів відповіді (щоб користувач міг відповісти навіть «1а, 2б»)\n'
    )

    parsed, model_used = await _call_best_architect_json(prompt, think=True, transport=transport)
    if parsed and isinstance(parsed.get("questions"), list) and parsed["questions"]:
        clean_qs: list[dict[str, Any]] = []
        for idx, q in enumerate(parsed["questions"][:5], start=1):
            if not isinstance(q, dict):
                continue
            q_txt = str(q.get("question_uk") or q.get("question") or "").strip()
            if not q_txt:
                continue
            opts = [str(o).strip() for o in (q.get("options_uk") or q.get("options") or []) if str(o).strip()][:4]
            clean_qs.append({"id": idx, "question_uk": q_txt[:220], "options_uk": opts})
        if clean_qs:
            return (
                {
                    "understood_goal_uk": str(parsed.get("understood_goal_uk") or "").strip()[:300],
                    "detected_category": re.sub(
                        r"[^a-z0-9_]+", "_", str(parsed.get("detected_category") or "general").strip().lower()
                    ).strip("_")
                    or "general",
                    "preliminary_models": [
                        str(m).strip()[:80] for m in (parsed.get("preliminary_models") or []) if str(m).strip()
                    ][:8],
                    "questions": clean_qs,
                    "web_context": web_ctx,
                },
                model_used,
            )

    return _fallback_clarifying_interview(clean_text), "deterministic"


async def compile_task_from_interview(
    raw_text: str,
    interview: dict[str, Any],
    user_answers: str,
    *,
    task_id: str,
    devices_path: str = "local_relay/my_devices.json",
    use_web: bool = True,
    use_llm: bool = True,
    transport: Any = None,
) -> tuple[dict[str, Any], str]:
    """
    Step 2 of AI Task Architect:
    Compiles the user's initial request + clarifying interview + user's answers into a
    high-precision Task Passport with clean per-channel marketplace queries, S/A/B tier map,
    exclusions, and budget. Never puts raw conversational sentences into search_queries.
    """
    combined_text = f"{(raw_text or '').strip()}\nУточнення: {(user_answers or '').strip()}".strip()
    base_task, _ = await compile_new_task_from_prompt(
        combined_text,
        task_id=task_id,
        devices_path=devices_path,
        use_llm=False,
    )
    if interview.get("detected_category"):
        base_task["category"] = str(interview["detected_category"])
    if interview.get("preliminary_models") and not base_task.get("canonical_mpns"):
        base_task["canonical_mpns"] = list(interview["preliminary_models"])[:8]

    if not use_llm:
        # Even in deterministic mode, make sure search_queries uses clean models if available
        if base_task.get("canonical_mpns"):
            base_task["search_queries"] = list(base_task["canonical_mpns"])[:6]
        base_task["interview_qa"] = {"answers": (user_answers or "").strip()[:500]}
        return base_task, "deterministic"

    web_ctx = str(interview.get("web_context") or "").strip()
    if use_web and not web_ctx:
        web_ctx = await _fetch_architect_web_context(f"{raw_text} {user_answers}")
    web_block = f"\nКонтекст ринку (веб-пошук):\n{web_ctx}\n" if web_ctx else ""

    qa_lines = []
    for q in interview.get("questions") or []:
        opts = " / ".join(q.get("options_uk") or [])
        qa_lines.append(f"{q.get('id')}. {q.get('question_uk')} [{opts}]")
    qa_block = "\n".join(qa_lines)

    prompt = (
        "Ти — старший AI-Архітектор закупівель. На основі початкового запиту, твоїх уточнюючих питань "
        "та відповідей користувача сформуй ІДЕАЛЬНИЙ ПАСПОРТ ЗАДАЧІ для автоматичного пошуку на маркетплейсах.\n\n"
        f"Початковий запит:\n{raw_text}\n\n"
        f"Уточнюючі питання:\n{qa_block}\n\n"
        f"Відповіді користувача:\n{user_answers}\n"
        f"{web_block}\n"
        "КРИТИЧНІ ПРАВИЛА ДЛЯ ПОШУКОВИХ ЗАПИТІВ:\n"
        "1. НІКОЛИ не пиши в search_queries чи channel_queries довгі розмовні речення («нам треба щось таке...»)! "
        "Тільки короткі чисті запити 2–5 слів (бренд + модель або точна назва категорії).\n"
        "2. Для 'aliexpress' та 'amazon_de' пиши запити АНГЛІЙСЬКОЮ з конкретними моделями (напр. 'Akai MPK Mini Mk3', 'M-VAVE SMK-25').\n"
        "3. Для 'rozetka', 'prom', 'hotline' пиши короткі запити українською або бренд+модель (напр. 'MIDI клавіатура Akai MPK Mini', 'синтезатор Arturia MiniLab 3').\n"
        "4. Обов'язково продумай exclude_keywords (чохли, кабелі, підставки, іграшки, дитячі, книги, тощо).\n\n"
        "Поверни ТІЛЬКИ валідний JSON-об'єкт з ключами:\n"
        '- "raw_query": чітка коротка українська назва задачі (до 110 символів, з головними вимогами)\n'
        '- "category": короткий snake_case код категорії англійською\n'
        '- "canonical_mpns": масив 5–8 конкретних реальних моделей (бренд + модель) у межах бюджету (від S до B класу)\n'
        '- "tier_summary_uk": короткий 3-рядковий опис тірів українською (🏆 S-клас / 🥇 A-клас / 🥈 B-клас з орієнтовними цінами та моделями)\n'
        '- "channels": масив каналів зі списку ["aliexpress", "rozetka", "prom", "hotline", "amazon_de", "olx"]\n'
        '- "search_queries": масив 4–6 коротких чистих запитів\n'
        '- "channel_queries": об\'єкт із 3–5 оптимізованими запитами під КОЖЕН обраний канал (напр. {"aliexpress": [...], "rozetka": [...], "prom": [...], "hotline": [...], "amazon_de": [...]})\n'
        '- "queries_i18n": {"uk": "короткий запит укр", "en": "short query en"}\n'
        '- "exclude_keywords": масив 5–12 слів-виключень\n'
        '- "max_budget_uah": число (макс. бюджет у грн)\n'
        '- "target_price_uah": число (оптимальна ціль у грн)\n'
        '- "next_tier_benefit_uk": 1–2 речення українською — що дає доплата до наступного тіру вище\n'
    )

    parsed, model_used = await _call_best_architect_json(prompt, think=True, transport=transport)
    if parsed is not None:
        applied = _apply_parsed_llm_task(base_task, parsed)
        if applied is not None:
            merged_ex = list(
                dict.fromkeys((applied.get("exclude_keywords") or []) + (base_task.get("exclude_keywords") or []))
            )
            applied["exclude_keywords"] = merged_ex[:22]
            if base_task.get("target_device_id") and not applied.get("target_device_id"):
                applied["target_device_id"] = base_task["target_device_id"]
            applied["interview_qa"] = {
                "original_prompt": (raw_text or "").strip()[:300],
                "answers": (user_answers or "").strip()[:500],
                "architect_model": model_used,
            }
            return applied, model_used

    base_task["interview_qa"] = {"answers": (user_answers or "").strip()[:500]}
    return base_task, "deterministic"


def format_interview_html(interview: dict[str, Any], *, model_used: str = "") -> str:
    """Format clarifying interview questions nicely for Telegram HTML."""
    import html as _html

    def _e(s: str) -> str:
        return _html.escape(str(s or ""))

    lines = ["🧠 <b>AI-Архітектор: уточнюємо задачу перед пошуком</b>"]
    if model_used:
        lines.append(f"<i>Модель: {_e(model_used)}</i>")
    goal = str(interview.get("understood_goal_uk") or "").strip()
    if goal:
        lines.append(f"\n🎯 {_e(goal)}")

    prelim = interview.get("preliminary_models") or []
    if prelim:
        lines.append(f"🔎 <i>Попередні орієнтири:</i> <code>{_e(', '.join(prelim[:5]))}</code>")

    lines.append("\n<b>Відповідайте одним повідомленням (можна коротко, напр. «1а, 2б, Алік ок»):</b>\n")
    for q in interview.get("questions") or []:
        qid = q.get("id") or ""
        qtxt = _e(str(q.get("question_uk") or ""))
        opts = q.get("options_uk") or []
        opt_letters = ("а", "б", "в", "г")
        block = f"<b>{qid}. {qtxt}</b>"
        if opts:
            opt_lines = [f"   {opt_letters[i]}) {_e(o)}" for i, o in enumerate(opts[:4])]
            block += "\n" + "\n".join(opt_lines)
        lines.append(f"<blockquote>{block}</blockquote>")

    return "\n".join(lines)


def format_passport_preview_html(task: dict[str, Any], *, model_used: str = "") -> str:
    """Format the compiled Task Passport preview (per-channel queries + tiers) before saving."""
    import html as _html

    def _e(s: str) -> str:
        return _html.escape(str(s or ""))

    lines = ["📋 <b>Паспорт задачі готовий — перевірте перед збереженням</b>"]
    if model_used:
        lines.append(f"<i>Скомпільовано: {_e(model_used)}</i>")

    lines.append(f"\n🛍 <b>{_e(str(task.get('raw_query') or ''))}</b>")
    cat = str(task.get("category") or "general")
    max_b = task.get("max_budget_uah")
    tgt_b = task.get("target_price_uah")
    b_parts = []
    if tgt_b:
        b_parts.append(f"ціль ~{round(float(tgt_b)):,} ₴".replace(",", " "))
    if max_b:
        b_parts.append(f"макс {round(float(max_b)):,} ₴".replace(",", " "))
    meta = f"📂 <code>{_e(cat)}</code>"
    if b_parts:
        meta += f" · 💰 {' / '.join(b_parts)}"
    lines.append(meta)

    tier_sum = str(task.get("tier_summary_uk") or "").strip()
    if tier_sum:
        lines.append(f"\n<blockquote>{_e(tier_sum)}</blockquote>")

    mpns = task.get("canonical_mpns") or []
    if mpns:
        lines.append(f"\n🎯 <b>Цільові моделі:</b> <code>{_e(', '.join(str(m) for m in mpns[:6]))}</code>")

    ch_q = task.get("channel_queries") or {}
    if isinstance(ch_q, dict) and ch_q:
        q_lines = ["🔍 <b>Запити по каналах:</b>"]
        for ch, qs in list(ch_q.items())[:5]:
            if isinstance(qs, list) and qs:
                q_lines.append(f"• <b>{_e(ch)}</b>: <code>{_e(' | '.join(str(x) for x in qs[:3]))}</code>")
        lines.append("\n" + "\n".join(q_lines))
    else:
        sqs = task.get("search_queries") or []
        if sqs:
            lines.append(f"\n🔍 <b>Запити:</b> <code>{_e(' | '.join(str(x) for x in sqs[:4]))}</code>")

    ex = task.get("exclude_keywords") or []
    if ex:
        lines.append(f"🚫 <b>Виключено:</b> <i>{_e(', '.join(str(x) for x in ex[:8]))}</i>")

    ntb = str(task.get("next_tier_benefit_uk") or "").strip()
    if ntb:
        lines.append(f"\n💡 <i>{_e(ntb)}</i>")

    return "\n".join(lines)


