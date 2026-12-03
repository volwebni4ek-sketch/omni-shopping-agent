from __future__ import annotations

import asyncio
import concurrent.futures
import copy
import html
import inspect
import re
from typing import Any, Optional

import httpx
from bs4 import BeautifulSoup

from omni_agent.core.expert_ranker import _score_to_tier, evaluate_offer_expertise
from omni_agent.core.normalizer import normalize_title

# ---------------------------------------------------------------------------
# 1. Model Display Name Cleaning
# ---------------------------------------------------------------------------

_GENERIC_CANONICAL_RE = re.compile(
    r"^(?:"
    r"prod_.*|_other|other|unknown|невідомо|модель|ноунейм|невідома\s+модель"
    r"|paw\s*\d{3,4}(?:\s*se)?|pmw\s*\d{3,4}|hero\s*\d*"
    r"|\d+\s*dpi|dpi|[1248]k|\d{3,4}\s*hz"
    r"|9h|\d{1,3}d|usb[\-\s]?c|type[\-\s]?c|bt|bluetooth|wireless|gaming|superlight|2\.4g|tri[\-\s]?mode|202\d"
    r")$",
    re.IGNORECASE,
)

# Bare smashed alphanumeric codes without spaces like "X3MAX", "Z2MINI", "AGL08442", "16PRO"
_BARE_CODE_NO_SPACE_RE = re.compile(r"^(?=.*\d)[A-Za-z0-9\-_+\.]{3,16}$")

# SEO / promo / marketplace clutter
_TITLE_NOISE_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Promo / status / year
    re.compile(
        r"\b(?:новий|нова|нове|новое|новинка|new|акція|акция|хіт|хит|скидка|знижка|"
        r"топ\s+продажів|топ\s+продаж|топ|top|оригінал|оригинал|original|офіційний|официальный|"
        r"розпродаж|распродажа|в\s+наявності|в\s+наличии|гарантія|гарантия|"
        r"безкоштовна\s+доставка|бесплатная\s+доставка|free\s+shipping|hot\s+sale|best\s+seller|choice|100%)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b202[0-9]\b"),
    re.compile(r"\[(?:id\s*)?[a-zA-Z0-9_\-\.\/]+\]", re.IGNORECASE),
    re.compile(r"\b(?:код\s*товар[уа]|арт(?:икул)?\.?)\s*:?\s*[a-zA-Z0-9_\-]+", re.IGNORECASE),
    # Mouse / peripheral spam
    re.compile(
        r"\b(?:бездротова|беспроводная|дротова|проводная|ігрова|игровая|комп['’]?ютерна|компьютерная|"
        r"оптична|оптическая|ультралегка|ультралегкая|легка|легкая|ергономічна|эргономичная|"
        r"мишка|миша|мышка|мышь|wireless|wired|ultralight|ultra[\-\s]?light|superlight|super[\-\s]?light|"
        r"lightweight|ergonomic|gaming|optical|esports|e[\-\s]?sports|mouse|mice)\b",
        re.IGNORECASE,
    ),
    # Screen protector spam (careful not to match "Glas.tR")
    re.compile(
        r"\b(?:захисне|защитное|загартоване|закаленное|броньоване|бронированное|"
        r"скло|стекло|tempered|glass|screen\s+protector|protector|panzerglas|schutzglas|displayschutz|"
        r"szkło|hartowane|ochronne|full\s+glue|full\s+cover|case\s+friendly|ultra\s+clear|hd\s+clear|"
        r"anti[\-\s]?scratch|anti[\-\s]?reflect(?:ive)?|антиблік\w*|антиблик\w*|олеофобн\w*|oleophobic|"
        r"ультразвук\w*|ultrasonic|auto[\-\s]?align(?:ment)?|installation\s+frame|"
        r"з\s+рамкою|с\s+рамкой|рамка|автопоклейк\w*|9h|2\.5d|3d|9d|10d|11d|21d|100d|999d)\b",
        re.IGNORECASE,
    ),
    # Technical spec clutter
    re.compile(r"\b\d+(?:[.,]\d+)?\s*(?:dpi|cpi|hz|khz|ghz|mhz|mah|мАг|мАч|gram|grams)\b", re.IGNORECASE),
    re.compile(r"\b\d{2,3}\s*(?:g|г|гр)\b", re.IGNORECASE),
    re.compile(r"\b(?:paw|pmw)\s*\d{3,4}(?:\s*se)?\b", re.IGNORECASE),
    re.compile(
        r"\b(?:[1248]k|tri[\-\s]?mode|3[\-\s]?mode|dual[\-\s]?mode|2\.4\s*g(?:hz)?|"
        r"bluetooth(?:\s*5\.\d)?|bt(?:\s*5\.\d)?|usb[\-\s]?c|type[\-\s]?c|hot[\-\s]?swap|hotswap|rgb|macro)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b\d+\s*[- ]?(?:pack|pcs|pc|шт\.?|уп\.?)\b", re.IGNORECASE),
    # Colors
    re.compile(
        r"\b(?:black|white|red|blue|pink|purple|green|orange|yellow|grey|gray|silver|gold|graphite|cyan|"
        r"clear|transparent|matte|glossy|чорн(?:ий|а|е|і)|біл(?:ий|а|е|і)|сір(?:ий|а|е)|"
        r"червон(?:ий|а|е)|син(?:ій|я|є)|рожев(?:ий|а|е)|прозор(?:ий|а|е)|"
        r"черн(?:ый|ая|ое)|бел(?:ый|ая|ое)|сер(?:ый|ая|ое)|прозрачн(?:ый|ая|ое)|"
        r"schwarz|weiß|weiss)\b",
        re.IGNORECASE,
    ),
)

_SCREEN_PROTECTOR_HINT_RE = re.compile(
    r"\b(?:захисне\s+скло|защитное\s+стекло|скло\s+для|стекло\s+для|screen\s+protector|"
    r"tempered\s+glass|panzerglas|schutzglas|glas\.tr|ez\s*fit|easy\s*slide|armorite|onetouch|"
    r"smartdevil|ibywind|wsken|aluminacore|whitestone)\b",
    re.IGNORECASE,
)

_COMPAT_SUFFIX_RE = re.compile(
    r"\b(?:для|під|под|на|for|für|do|compatible\s+with)\s+"
    r"(?:пк|ноутбука|геймерів|ігор|игр|правої\s+руки|правую\s+руку|pc|laptop|mac|gaming|"
    r"(?:apple\s+)?iphone\s+\d+[^,\|\(\)\[\]]*|(?:google\s+)?pixel\s+\d+[^,\|\(\)\[\]]*|"
    r"(?:samsung\s+)?galaxy\s+[a-z0-9]+[^,\|\(\)\[\]]*)",
    re.IGNORECASE,
)

_DEVICE_MENTION_IN_ACCESSORY_RE = re.compile(
    r"\b(?:(?:apple\s+)?iphone\s+\d{1,2}(?:\s+(?:pro\s+max|pro|plus|mini|air|e))?|"
    r"(?:google\s+)?pixel\s+\d{1,2}(?:\s+(?:pro\s+xl|pro\s+fold|pro|a))?|"
    r"(?:samsung\s+)?galaxy\s+[a-z]\d{1,2}(?:\s+(?:ultra|plus|\+|fe))?)\b",
    re.IGNORECASE,
)


def _strip_noise_from_text(text: str) -> str:
    t = re.sub(r"[|•—–;]+", " ", text)
    # Remove parenthesized/bracketed spec/pack/color/compat noise
    def _clean_paren(m: re.Match[str]) -> str:
        inner = m.group(1).strip()
        cleaned_inner = inner
        for pat in _TITLE_NOISE_PATTERNS:
            cleaned_inner = pat.sub(" ", cleaned_inner)
        cleaned_inner = _COMPAT_SUFFIX_RE.sub(" ", cleaned_inner)
        cleaned_inner = re.sub(r"[\s/\-,+]+", " ", cleaned_inner).strip()
        if not cleaned_inner or len(cleaned_inner) <= 1:
            return " "
        if re.match(r"^(?:не\s+xl|не\s+max|6\.\d\"?|\d+\s*\"?)$", cleaned_inner, re.IGNORECASE):
            return " "
        return f" ({cleaned_inner}) "

    t = re.sub(r"\(([^)]*)\)", _clean_paren, t)
    t = re.sub(r"\[([^\]]*)\]", _clean_paren, t)

    is_glass = bool(_SCREEN_PROTECTOR_HINT_RE.search(t))

    # Strip compatibility clauses like "для ПК", "для iPhone 16 Pro", "for Google Pixel 10 Pro"
    t = _COMPAT_SUFFIX_RE.sub(" ", t)
    if is_glass:
        t = _DEVICE_MENTION_IN_ACCESSORY_RE.sub(" ", t)

    for pat in _TITLE_NOISE_PATTERNS:
        t = pat.sub(" ", t)

    # Clean orphan slashes / dashes / empty parens
    t = re.sub(r"\(\s*\)", " ", t)
    t = re.sub(r"(?:^|\s)[/\-+,:]+(?=\s|$)", " ", t)
    t = re.sub(r"/{2,}", " ", t)
    t = re.sub(r"(?<=\S)/(?=\s|$)|(?:^|(?<=\s))/(?=\S)", " ", t)
    t = re.sub(r"\s*/\s*", " ", t)
    t = re.sub(r"\s+", " ", t).strip(" \t\r\n/-+,.:;")
    return t


def _is_clean_canonical_name(name: str) -> bool:
    c = (name or "").strip()
    if not c or len(c) < 3 or len(c) > 44:
        return False
    if _GENERIC_CANONICAL_RE.match(c):
        return False
    if " " not in c and _BARE_CODE_NO_SPACE_RE.match(c):
        return False
    # Check if canonical_name itself has obvious SEO spam
    cleaned = _strip_noise_from_text(c)
    if not cleaned or len(cleaned) < max(3, int(len(c) * 0.7)):
        return False
    return True


def _truncate_clean(text: str, limit: int = 44) -> str:
    s = " ".join((text or "").split()).strip(" \t\r\n/-+,.:;")
    if len(s) <= limit:
        return s
    cut = s[:limit].rsplit(" ", 1)[0].strip(" \t\r\n/-+,.:;")
    if len(cut) >= 14:
        return cut
    return s[:limit].strip(" \t\r\n/-+,.:;")


def clean_model_display_name(raw_title: str, canonical_name: str = "") -> str:
    """
    Strip SEO spam & repetitive specs from Ukrainian/English marketplace titles
    so Telegram cards show crisp model names (<= 44 chars).
    """
    canon = " ".join((canonical_name or "").split()).strip()
    cleaned_raw = _strip_noise_from_text(raw_title or "")

    if _is_clean_canonical_name(canon):
        # If canonical_name is just a single brand word (e.g. "Spigen") while cleaned_raw
        # starts with it and has the fuller crisp model name (e.g. "Spigen Glas.tR EZ Fit"),
        # prefer the fuller crisp name.
        if (
            " " not in canon
            and cleaned_raw
            and len(cleaned_raw) <= 44
            and cleaned_raw.lower().startswith(canon.lower() + " ")
        ):
            return _truncate_clean(cleaned_raw, 44)
        return _truncate_clean(canon, 44)

    if cleaned_raw:
        return _truncate_clean(cleaned_raw, 44)

    fallback = normalize_title(raw_title or "") or (raw_title or "").strip() or canon
    return _truncate_clean(fallback, 44)


# ---------------------------------------------------------------------------
# 2. Fail-Open Web Market Context Fetcher (DuckDuckGo HTML / Lite)
# ---------------------------------------------------------------------------

_DDG_HTML_URL = "https://html.duckduckgo.com/html/"

_CHALLENGE_MARKERS: tuple[str, ...] = (
    "anomaly-modal",
    "g-recaptcha",
    "h-captcha",
    "hcaptcha",
    "cf-turnstile",
    "challenge-form",
    "verify you are human",
    "are you a robot",
    "unusual traffic",
    "bots use duckduckgo",
    "ddg-captcha",
    "please complete the security check",
    "enable javascript to continue",
)

_DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9,uk;q=0.8",
}


def _truncate_snippet(text: str, limit: int = 160) -> str:
    clean = " ".join(html.unescape(text or "").split()).strip()
    if len(clean) <= limit:
        return clean
    cut = clean[: limit - 1].rsplit(" ", 1)[0].strip()
    if len(cut) >= 80:
        return f"{cut}…"
    return f"{clean[: limit - 1].rstrip()}…"


def _parse_ddg_snippets(raw_html: str, max_results: int) -> list[str]:
    if not raw_html or max_results <= 0:
        return []
    low = raw_html.lower()
    if any(marker in low for marker in _CHALLENGE_MARKERS):
        return []

    soup = BeautifulSoup(raw_html, "html.parser")
    snippets: list[str] = []
    seen: set[str] = set()

    def _push(candidate: str) -> None:
        s = _truncate_snippet(candidate, 160)
        if len(s) < 8:
            return
        key = s.lower()
        if key not in seen:
            seen.add(key)
            snippets.append(s)

    # Try structured result containers first so title + snippet stay paired
    containers = soup.select(".result, .web-result")
    for box in containers:
        snip_el = box.select_one(".result__snippet, .result-snippet")
        title_el = box.select_one(".result__a, .result-link")
        snip_txt = " ".join(snip_el.get_text(" ", strip=True).split()) if snip_el else ""
        title_txt = " ".join(title_el.get_text(" ", strip=True).split()) if title_el else ""
        if snip_txt and title_txt:
            if title_txt.lower() in snip_txt.lower():
                _push(snip_txt)
            elif len(title_txt) <= 65:
                _push(f"{title_txt}: {snip_txt}")
            else:
                _push(snip_txt)
        elif snip_txt:
            _push(snip_txt)
        elif title_txt:
            _push(title_txt)
        if len(snippets) >= max_results:
            return snippets

    # Fallback: direct snippet/title elements (e.g. DuckDuckGo Lite tables)
    if not snippets:
        for el in soup.select(".result__snippet, .result-snippet, .result__a, .result-link"):
            _push(el.get_text(" ", strip=True))
            if len(snippets) >= max_results:
                break

    return snippets[:max_results]


def _execute_get(client: Any, url: str, params: dict[str, str], timeout_s: float) -> httpx.Response | None:
    if client is None:
        with httpx.Client(timeout=timeout_s, follow_redirects=True) as sync_client:
            return sync_client.get(url, params=params, headers=_DEFAULT_HEADERS)

    if isinstance(client, httpx.BaseTransport):
        with httpx.Client(transport=client, timeout=timeout_s, follow_redirects=True) as sync_client:
            return sync_client.get(url, params=params, headers=_DEFAULT_HEADERS)

    if isinstance(client, httpx.AsyncClient) or inspect.iscoroutinefunction(getattr(client, "get", None)):
        async def _do_async() -> httpx.Response:
            return await client.get(url, params=params, headers=_DEFAULT_HEADERS)

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(_do_async())
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, _do_async()).result(timeout=timeout_s + 2.0)

    return client.get(url, params=params, headers=_DEFAULT_HEADERS)


def fetch_web_market_context(
    query: str,
    *,
    max_results: int = 5,
    timeout_s: float = 5.0,
    client: Any = None,
) -> list[str]:
    """
    Fail-open lightweight web search context fetcher using DuckDuckGo HTML endpoint.
    Never bypasses CAPTCHAs; returns [] immediately on HTTP != 200, challenge pages,
    timeouts, or network errors.
    """
    clean_q = " ".join((query or "").split()).strip()
    if not clean_q or max_results <= 0:
        return []

    try:
        resp = _execute_get(client, _DDG_HTML_URL, {"q": clean_q}, timeout_s)
        if resp is None or getattr(resp, "status_code", None) != 200:
            return []
        body = resp.text or ""
        return _parse_ddg_snippets(body, max_results=max_results)
    except Exception:
        return []


# ---------------------------------------------------------------------------
# 3. Phase-1 Market Radar Tiers Builder
# ---------------------------------------------------------------------------

_GENERIC_CID_RE = re.compile(
    r"^(?:prod_)?(?:"
    r"(?:[a-z0-9]+_)?(?:paw|pmw)\d{3,4}(?:se)?"
    r"|hero\d*|dpi|\d+dpi|[1248]k|\d{3,4}hz"
    r"|9h|\d{1,3}d|bluetooth|wireless|gaming|mouse|glass|temperedglass"
    r")$",
    re.IGNORECASE,
)

_POSITIVE_WEB_WORDS: tuple[str, ...] = (
    "best",
    "top",
    "recommended",
    "recommend",
    "great",
    "solid",
    "value",
    "excellent",
    "favorite",
    "favourite",
    "reliable",
    "worth it",
    "найкращ",
    "рекоменду",
    "чудов",
)

_WARNING_WEB_WORDS: tuple[str, ...] = (
    "avoid",
    "qc issue",
    "qc issues",
    "double click",
    "double-click",
    "peeling",
    "bad",
    "terrible",
    "awful",
    "defective",
    "poor quality",
    "не рекоменду",
    "брак",
    "відклею",
)


def _is_generic_canonical_id(cid: str) -> bool:
    c = (cid or "").strip().lower()
    if not c or c in {"_other", "other", "unknown", "none"}:
        return True
    if _GENERIC_CID_RE.match(c):
        return True
    return False


def _calc_median(values: list[float]) -> float:
    vals = sorted(v for v in values if v > 0)
    if not vals:
        return 0.0
    n = len(vals)
    mid = n // 2
    return vals[mid] if n % 2 == 1 else (vals[mid - 1] + vals[mid]) / 2.0


def _snippet_mentions_model(snippet_low: str, clean_name: str, expert_brand: str) -> bool:
    terms: list[str] = []
    if clean_name:
        terms.append(clean_name.lower())
    if expert_brand and expert_brand not in {"Ноунейм", "Невідома модель"}:
        eb_low = expert_brand.lower()
        if eb_low not in terms:
            terms.append(eb_low)

    for term in terms:
        if not term:
            continue
        # Guard against "Zaopin Z2" matching "Zaopin Z2 Mini"
        if not term.endswith("mini") and re.search(rf"\b{re.escape(term)}\b(?!\s+mini\b)", snippet_low):
            return True
        if term.endswith("mini") and re.search(rf"\b{re.escape(term)}\b", snippet_low):
            return True

    # For 3+ word clean names like "Spigen Glas.tR EZ Fit", also match if brand + model token appear
    tokens = [t for t in re.split(r"\s+", clean_name.lower()) if len(t) >= 2]
    if len(tokens) >= 3:
        if tokens[0] in snippet_low and any(tok in snippet_low for tok in tokens[1:]):
            return True
    return False


def _evaluate_web_consensus(
    clean_name: str,
    expert_brand: str,
    web_snippets: Optional[list[str]],
) -> tuple[float, str]:
    if not web_snippets:
        return 0.0, ""
    pos_hits = 0
    neg_hits = 0
    for raw_snip in web_snippets:
        snip_low = (raw_snip or "").lower()
        if not snip_low:
            continue
        if not _snippet_mentions_model(snip_low, clean_name, expert_brand):
            continue
        if any(re.search(rf"\b{re.escape(w)}", snip_low) for w in _POSITIVE_WEB_WORDS):
            pos_hits += 1
        if any(re.search(rf"\b{re.escape(w)}", snip_low) for w in _WARNING_WEB_WORDS):
            neg_hits += 1

    if pos_hits > neg_hits:
        return 2.0, "веб-відгуки +"
    if neg_hits > pos_hits:
        return -2.0, "веб-відгуки ⚠️"
    return 0.0, ""


def build_market_radar_tiers(
    bundle: dict[str, Any],
    *,
    web_snippets: Optional[list[str]] = None,
) -> list[dict[str, Any]]:
    """
    Group bundle['ranked_offers'] into deduplicated model buckets, evaluate each
    via price-independent expert ranking + optional web review context, and sort
    by (-expert_score, min_uah).
    """
    ranked_offers = list((bundle or {}).get("ranked_offers") or [])
    if not ranked_offers:
        return []

    task = (bundle or {}).get("task") or {}
    category = str((bundle or {}).get("category") or task.get("category") or "")
    raw_query = str((bundle or {}).get("raw_query") or task.get("raw_query") or "")
    cp_by_id: dict[str, dict[str, Any]] = {
        str(cp.get("canonical_id") or ""): cp
        for cp in ((bundle or {}).get("canonical_products") or [])
        if isinstance(cp, dict) and cp.get("canonical_id")
    }

    evaluated: list[tuple[dict[str, Any], str, str, dict[str, Any], str, bool]] = []
    brands_per_cid: dict[str, set[str]] = {}

    for off in ranked_offers:
        if not isinstance(off, dict):
            continue
        title = str(off.get("title") or "").strip()
        raw_cid = str(off.get("canonical_id") or "").strip()
        exp = evaluate_offer_expertise(
            title,
            category=category,
            raw_query=raw_query,
            base_quality_score=float(off.get("quality_score") or 0.0),
        )
        exp_brand = str(exp.get("expert_brand") or "").strip()
        is_known_brand = bool(exp_brand and exp_brand not in {"Ноунейм", "Невідома модель"})
        if raw_cid and not _is_generic_canonical_id(raw_cid) and is_known_brand:
            brands_per_cid.setdefault(raw_cid, set()).add(exp_brand.lower())
        evaluated.append((off, title, raw_cid, exp, exp_brand, is_known_brand))

    buckets: dict[str, dict[str, Any]] = {}

    for off, title, raw_cid, exp, exp_brand, is_known_brand in evaluated:
        has_valid_cid = bool(raw_cid and not _is_generic_canonical_id(raw_cid))
        cid_collides = len(brands_per_cid.get(raw_cid, set())) > 1 if has_valid_cid else False

        if has_valid_cid and not cid_collides:
            group_key = f"cid:{raw_cid}"
            keep_raw_cid = True
        elif is_known_brand:
            group_key = f"brand:{exp_brand.lower()}"
            keep_raw_cid = False
        else:
            cleaned = clean_model_display_name(title)
            group_key = f"title:{cleaned.lower()}"
            keep_raw_cid = False

        if group_key not in buckets:
            buckets[group_key] = {
                "raw_cid": raw_cid if keep_raw_cid else "",
                "group_key": group_key,
                "offers": [],
                "evals": [],
            }
        buckets[group_key]["offers"].append(off)
        buckets[group_key]["evals"].append((exp, title))

    # Detect if two distinct brands shared a raw_cid so we keep their canonical_ids distinct
    raw_cid_counts: dict[str, int] = {}
    for b in buckets.values():
        rcid = b["raw_cid"]
        if rcid:
            raw_cid_counts[rcid] = raw_cid_counts.get(rcid, 0) + 1

    cards: list[dict[str, Any]] = []
    for b in buckets.values():
        offs: list[dict[str, Any]] = b["offers"]
        sorted_offs = sorted(
            offs,
            key=lambda o: (
                float((o.get("landed_cost") or {}).get("realistic_landed_uah") or 0.0)
                if float((o.get("landed_cost") or {}).get("realistic_landed_uah") or 0.0) > 0
                else float("inf"),
                -float(o.get("topsis_score") or 0.0),
            ),
        )

        # Pick strongest expert evaluation in the group (price-independent)
        best_eval, rep_title = max(
            b["evals"],
            key=lambda item: (
                float(item[0].get("expert_score") or 0.0),
                1 if item[0].get("expert_brand") not in {"", "Ноунейм", "Невідома модель"} else 0,
            ),
        )

        raw_cid = b["raw_cid"]
        cp_name = ""
        if raw_cid and raw_cid in cp_by_id:
            cp_name = str(cp_by_id[raw_cid].get("display_name") or "").strip()

        clean_name = clean_model_display_name(rep_title, canonical_name=cp_name)
        expert_brand = str(best_eval.get("expert_brand") or "").strip()

        if raw_cid and raw_cid_counts.get(raw_cid, 0) == 1:
            out_cid = raw_cid
        else:
            slug = re.sub(r"[^a-z0-9]+", "_", clean_name.lower()).strip("_") or "model"
            out_cid = f"radar_{slug}"

        base_score = float(best_eval.get("expert_score") or 50.0)
        delta, web_note = _evaluate_web_consensus(clean_name, expert_brand, web_snippets)
        final_score = round(max(10.0, min(99.0, base_score + delta)), 1)
        tier, badge = _score_to_tier(final_score)

        summary_uk = str(best_eval.get("expert_summary_uk") or "").strip()
        if web_note:
            summary_uk = f"{summary_uk} · {web_note}" if summary_uk else web_note

        prices = [
            float((o.get("landed_cost") or {}).get("realistic_landed_uah") or 0.0)
            for o in sorted_offs
            if float((o.get("landed_cost") or {}).get("realistic_landed_uah") or 0.0) > 0
        ]
        min_uah = round(min(prices), 2) if prices else 0.0
        median_uah = round(_calc_median(prices), 2) if prices else 0.0

        channel_counts: dict[str, int] = {}
        for o in sorted_offs:
            ch = str(o.get("channel") or "unknown").strip().lower() or "unknown"
            channel_counts[ch] = channel_counts.get(ch, 0) + 1

        cards.append(
            {
                "idx": 0,
                "canonical_id": out_cid,
                "display_name": clean_name,
                "clean_name": clean_name,
                "expert_tier": tier,
                "expert_badge": badge,
                "expert_score": final_score,
                "expert_summary_uk": summary_uk,
                "min_uah": min_uah,
                "median_uah": median_uah,
                "offers_count": len(sorted_offs),
                "channel_counts": channel_counts,
                "offers": sorted_offs,
            }
        )

    cards.sort(
        key=lambda c: (
            -float(c["expert_score"]),
            float(c["min_uah"]) if float(c["min_uah"]) > 0 else float("inf"),
        )
    )
    for i, card in enumerate(cards):
        card["idx"] = i

    return cards


# ---------------------------------------------------------------------------
# 4. Phase-2 Sniper Task Narrowing
# ---------------------------------------------------------------------------

_DEVICE_EXTRACTORS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:Apple\s+)?iPhone\s+\d{1,2}(?:\s+(?:Pro\s+Max|Pro|Plus|Mini|Air|e))?\b", re.IGNORECASE),
    re.compile(r"\b(?:Google\s+)?Pixel\s+\d{1,2}(?:\s+(?:Pro\s+XL|Pro\s+Fold|Pro|a))?\b", re.IGNORECASE),
    re.compile(r"\b(?:Samsung\s+)?Galaxy\s+[A-Z]\d{1,2}(?:\s+(?:Ultra|Plus|\+|FE))?\b", re.IGNORECASE),
    re.compile(r"\b(?:Xiaomi|Redmi|OnePlus|Nothing\s+Phone)\s+[A-Za-z0-9]+(?:\s+(?:Ultra|Pro|Plus|T|R))?\b", re.IGNORECASE),
    re.compile(r"\biPad\s+(?:Pro|Air|Mini)?(?:\s+\d{1,2}(?:\.\d)?)?\b", re.IGNORECASE),
    re.compile(r"\bMacBook\s+(?:Pro|Air)(?:\s+\d{2})?\b", re.IGNORECASE),
)


def _extract_device_context(base_task: dict[str, Any]) -> str:
    candidates: list[str] = [
        str(base_task.get("raw_query") or ""),
        str((base_task.get("queries_i18n") or {}).get("en") or ""),
        str((base_task.get("queries_i18n") or {}).get("uk") or ""),
        " ".join(str(q) for q in (base_task.get("search_queries") or [])),
    ]
    combined = " ".join(candidates)
    for rx in _DEVICE_EXTRACTORS:
        m = rx.search(combined)
        if m:
            return " ".join(m.group(0).split()).strip()

    dev_id = str(base_task.get("target_device_id") or "").upper()
    if "IPHONE16PRO" in dev_id:
        return "iPhone 16 Pro"
    if "PIXEL10PRO" in dev_id:
        return "Google Pixel 10 Pro"
    if "PIXEL9PRO" in dev_id:
        return "Google Pixel 9 Pro"
    return ""


def _is_screen_protector_task(base_task: dict[str, Any]) -> bool:
    cat = str(base_task.get("category") or "").strip().lower()
    if cat == "screen_protector":
        return True
    combined = " ".join(
        [
            cat,
            str(base_task.get("raw_query") or ""),
            str((base_task.get("queries_i18n") or {}).get("uk") or ""),
            str((base_task.get("queries_i18n") or {}).get("en") or ""),
        ]
    ).lower()
    return any(k in combined for k in ("захисне скло", "защитное стекло", "screen protector", "tempered glass", "panzerglas"))


def _dedup_preserve(items: list[str], *, lower: bool = False) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in items:
        val = " ".join(str(raw or "").split()).strip()
        if not val:
            continue
        if lower:
            val = val.lower()
        key = val.lower()
        if key not in seen:
            seen.add(key)
            out.append(val)
    return out


def build_sniper_task(
    base_task: dict[str, Any],
    selected_models: list[str],
    selected_channels: list[str],
) -> dict[str, Any]:
    """
    Deep-copy base_task and narrow it for Phase-2 Sniper harvest:
    - channels = cleaned selected_channels (falling back to base_task channels if empty)
    - canonical_mpns = selected_models
    - focused search_queries and per-channel channel_queries containing ONLY selected_models
      (preserving device context for accessories such as screen_protector)
    - harvest_phase = "sniper_deep"
    """
    sniper = copy.deepcopy(base_task or {})

    cleaned_channels = _dedup_preserve(list(selected_channels or []), lower=True)
    if not cleaned_channels:
        cleaned_channels = _dedup_preserve(list(sniper.get("channels") or []), lower=True)
    sniper["channels"] = cleaned_channels

    cleaned_models = _dedup_preserve(list(selected_models or []), lower=False)
    sniper["canonical_mpns"] = cleaned_models

    is_glass = _is_screen_protector_task(sniper)
    device_ctx = _extract_device_context(sniper) if is_glass else ""

    def _model_with_ctx(model: str) -> str:
        if device_ctx and device_ctx.lower() not in model.lower():
            return f"{model} {device_ctx}".strip()
        return model

    search_queries: list[str] = []
    for model in cleaned_models:
        base_m = _model_with_ctx(model)
        if is_glass:
            search_queries.append(f"{base_m} tempered glass".strip())
        else:
            search_queries.append(base_m)

    channel_queries: dict[str, list[str]] = {}
    for ch in cleaned_channels:
        qs: list[str] = []
        for model in cleaned_models:
            base_m = _model_with_ctx(model)
            if ch in {"rozetka", "prom", "hotline", "olx"}:
                qs.append(f"захисне скло {base_m}".strip() if is_glass else base_m)
            elif ch == "aliexpress":
                qs.append(f"{base_m} tempered glass".strip() if is_glass else base_m)
            elif ch in {"amazon_de", "idealo_de"}:
                qs.append(f"{base_m} Panzerglas".strip() if is_glass else base_m)
            elif ch == "ceneo_pl":
                qs.append(f"{base_m} szkło hartowane".strip() if is_glass else base_m)
            else:
                qs.append(base_m)
        if qs:
            channel_queries[ch] = _dedup_preserve(qs)

    sniper["search_queries"] = _dedup_preserve(search_queries)
    sniper["channel_queries"] = channel_queries
    sniper["harvest_phase"] = "sniper_deep"
    return sniper
