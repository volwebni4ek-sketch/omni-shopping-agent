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
    return excludes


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
    Refines a shopping task using Gemini (when GEMINI_API_KEY is available and use_llm=True),
    with automatic deterministic fallback. Returns (updated_task, mode_used).
    """
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if use_llm and api_key:
        try:
            llm_task = await _refine_with_gemini(task, instructions, api_key)
            if llm_task is not None:
                return llm_task, "gemini"
        except Exception:
            pass
    return refine_task_deterministic(task, instructions), "deterministic"


async def _refine_with_gemini(
    task: dict[str, Any],
    instructions: str,
    api_key: str,
) -> dict[str, Any] | None:
    prompt = (
        "Ти — експерт із підбору техніки та формування пошукових запитів для маркетплейсів "
        "(AliExpress, Prom.ua, Rozetka, Hotline, OLX, Amazon.de).\n"
        "Користувач хоче ПЕРЕФОРМУВАТИ існуючу задачу пошуку товару за новими вимогами.\n\n"
        f"Поточна задача (JSON):\n{json.dumps(task, ensure_ascii=False)}\n\n"
        f"Нові вимоги користувача:\n{instructions}\n\n"
        "Поверни ТІЛЬКИ валідний JSON-об'єкт з такими ключами:\n"
        "- raw_query: зрозуміла коротка українська назва задачі з новими вимогами і моделями\n"
        "- canonical_mpns: масив конкретних реальних кодів моделей (MPN), які точно відповідають вимогам (прибери непідходящі старі моделі!)\n"
        "- queries_i18n: об'єкт {\"uk\": \"...\", \"en\": \"...\"}\n"
        "- search_queries: масив 3-6 точних пошукових запитів (англійською для міжнародних моделей)\n"
        "- channel_queries: об'єкт, напр. {\"aliexpress\": [...], \"prom\": [...]} з оптимальними запитами під кожен канал\n"
        "- channels: масив каналів зі списку [\"aliexpress\", \"prom\", \"rozetka\", \"hotline\", \"olx\", \"amazon_de\", \"idealo_de\", \"ceneo_pl\"]\n"
        "- exclude_keywords: масив слів/моделей, які треба виключити\n"
    )
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent?key={api_key}"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2},
    }
    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.post(url, json=payload)
        if resp.status_code != 200:
            return None
        data = resp.json()
    text = (
        ((data.get("candidates") or [{}])[0].get("content") or {})
        .get("parts", [{}])[0]
        .get("text", "")
        .strip()
    )
    if not text:
        return None
    parsed = json.loads(text)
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
        updated["exclude_keywords"] = [str(x).strip() for x in parsed["exclude_keywords"] if str(x).strip()][:15]
    return updated
