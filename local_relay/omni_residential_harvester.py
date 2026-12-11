#!/usr/bin/env python3
"""
Omni Shopping Agent — Zero-Dependency Standalone Residential IP Relay Harvester.

Runs on ANY Windows / macOS / Linux machine with Python 3.9+ installed.
Uses ONLY Python 3 standard library modules (ZERO pip/uv dependencies).

Safety & Fail-Closed Compliance:
  - Never bypasses, solves, clicks through, or waits out CAPTCHAs / Cloudflare / AWS WAF.
  - On HTTP 403/429/503 or anti-bot challenge markers, immediately records
    `MANUAL_CHECK_LINK` with a direct search URL and moves on cleanly.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import gzip
import hashlib
import html as html_lib
import json
import math
import os
import random
import re
import shutil
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Optional


USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:130.0) Gecko/20100101 Firefox/130.0",
]

STRONG_ANTIBOT_MARKERS = (
    "cf-turnstile",
    "x5sec",
    "api-services-support@amazon.com",
    "datadome",
    "validatecaptcha",
    "_____tmd_____",
    "challenge-platform",
    "cf-challenge",
    "aws-waf",
    "awswaf",
)

ROZETKA_CATEGORY_SECTION_MAP = {
    "monitors_large_format": "80089",
    "ai_mini_pc": "80095",
}

POSSIBLE_CHROME_PATHS = [
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]

VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
}

_GENERIC_SEARCH_URL_PATTERNS = (
    "/search",
    "?q=",
    "&q=",
    "?text=",
    "&text=",
    "search_term=",
    "/sr/?",
    "/list/q-",
    "/q-",
    "/s?k=",
    "/w/wholesale-",
)
_ROZETKA_PRODUCT_RE = re.compile(r"/p\d+(?:/|$|\?)")
_PROM_PRODUCT_RE = re.compile(r"/(?:ua/)?[mp]-?[0-9a-zA-Z_-]+.*\.html")
_HOTLINE_NUMERIC_CAT_RE = re.compile(r"/\d+/?(?:\?.*)?$")
_HOTLINE_SLUG_WITH_LETTERS_RE = re.compile(r"/[a-zA-Z0-9_-]*[a-zA-Z][a-zA-Z0-9_-]*/?(?:\?.*)?$")


# ---------------------------------------------------------------------------
# Lightweight Stdlib DOM Tree Builder
# ---------------------------------------------------------------------------

class MiniNode:
    """Minimal DOM node built via stdlib html.parser."""

    def __init__(self, tag: str, attrs: Optional[dict[str, str]] = None) -> None:
        self.tag = tag.lower()
        self.attrs: dict[str, str] = attrs or {}
        self.children: list[MiniNode] = []
        self.text_chunks: list[str] = []
        self._order: list[tuple[str, Any]] = []

    def add_text(self, txt: str) -> None:
        if txt:
            self.text_chunks.append(txt)
            self._order.append(("t", txt))

    def add_child(self, node: "MiniNode") -> None:
        self.children.append(node)
        self._order.append(("c", node))

    def attr(self, name: str, default: str = "") -> str:
        return self.attrs.get(name, default)

    def classes(self) -> set[str]:
        raw = self.attrs.get("class", "")
        return {c.strip() for c in raw.split() if c.strip()}

    def has_class(self, cls_name: str) -> bool:
        return cls_name in self.classes()

    def iter_nodes(self) -> list["MiniNode"]:
        out: list[MiniNode] = []
        stack = list(reversed(self.children))
        while stack:
            node = stack.pop()
            out.append(node)
            if node.children:
                stack.extend(reversed(node.children))
        return out

    def find_all(
        self,
        tags: Optional[str | tuple[str, ...]] = None,
        attrs: Optional[dict[str, str]] = None,
        class_contains: Optional[str] = None,
        predicate: Optional[Any] = None,
    ) -> list["MiniNode"]:
        if isinstance(tags, str):
            tag_set: Optional[set[str]] = {tags.lower()}
        elif tags is not None:
            tag_set = {t.lower() for t in tags}
        else:
            tag_set = None

        matched: list[MiniNode] = []
        for node in self.iter_nodes():
            if tag_set is not None and node.tag not in tag_set:
                continue
            if attrs:
                ok = True
                for k, v in attrs.items():
                    if node.attrs.get(k) != v:
                        ok = False
                        break
                if not ok:
                    continue
            if class_contains is not None:
                cls_raw = node.attrs.get("class", "")
                if class_contains not in cls_raw:
                    continue
            if predicate is not None and not predicate(node):
                continue
            matched.append(node)
        return matched

    def find(
        self,
        tags: Optional[str | tuple[str, ...]] = None,
        attrs: Optional[dict[str, str]] = None,
        class_contains: Optional[str] = None,
        predicate: Optional[Any] = None,
    ) -> Optional["MiniNode"]:
        res = self.find_all(tags=tags, attrs=attrs, class_contains=class_contains, predicate=predicate)
        return res[0] if res else None

    def get_text(self, separator: str = " ", strip: bool = True) -> str:
        parts: list[str] = []
        self._collect_text(parts)
        joined = separator.join(parts)
        joined = re.sub(r"\s+", " ", joined)
        return joined.strip() if strip else joined

    def _collect_text(self, out: list[str]) -> None:
        for kind, val in self._order:
            if kind == "t":
                cleaned = val.strip()
                if cleaned:
                    out.append(cleaned)
            else:
                if val.tag not in ("script", "style"):
                    val._collect_text(out)

    def stripped_strings(self) -> list[str]:
        out: list[str] = []
        for kind, val in self._order:
            if kind == "t":
                s = re.sub(r"\s+", " ", val).strip()
                if s:
                    out.append(s)
            else:
                if val.tag not in ("script", "style"):
                    out.extend(val.stripped_strings())
        return out


class MiniHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = MiniNode("document")
        self.stack: list[MiniNode] = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        attr_dict = {k.lower(): (v if v is not None else "") for k, v in attrs}
        node = MiniNode(t, attr_dict)
        self.stack[-1].add_child(node)
        if t not in VOID_TAGS:
            self.stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        attr_dict = {k.lower(): (v if v is not None else "") for k, v in attrs}
        node = MiniNode(t, attr_dict)
        self.stack[-1].add_child(node)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        for idx in range(len(self.stack) - 1, 0, -1):
            if self.stack[idx].tag == t:
                del self.stack[idx:]
                break

    def handle_data(self, data: str) -> None:
        if data:
            self.stack[-1].add_text(data)


def parse_dom(html_text: str) -> MiniNode:
    parser = MiniHTMLParser()
    parser.feed(html_text or "")
    parser.close()
    return parser.root


# ---------------------------------------------------------------------------
# Helpers: Price Parsing, Anti-Bot Detection, Direct URL Verification
# ---------------------------------------------------------------------------

def is_antibot_challenge(status_code: int, body: str = "") -> bool:
    if status_code in (403, 429, 503):
        return True
    if not body:
        return False
    lower = body.lower()
    if any(marker in lower for marker in STRONG_ANTIBOT_MARKERS):
        return True
    if "punish" in lower and ("captcha" in lower or "rgv587_flag" in lower):
        return True
    if len(body) < 60_000 and "captcha" in lower:
        has_dom = (
            'data-qaid="product_block"' in lower
            or 'class="list-item' in lower
            or 'data-component-type="s-search-result"' in lower
            or 'data-cy="l-card"' in lower
        )
        if not has_dom:
            return True
    return False


def _parse_numeric_token(token: str) -> Optional[float]:
    s = token.strip().replace(" ", "").replace("'", "")
    if not s:
        return None
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        parts = s.split(",")
        if len(parts) == 2 and len(parts[1]) in (1, 2):
            s = s.replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "." in s:
        parts = s.split(".")
        if len(parts) == 2 and len(parts[1]) == 3 and len(parts[0]) >= 1:
            s = s.replace(".", "")
    try:
        return float(s)
    except ValueError:
        return None


def parse_price_value(raw_text: str) -> Optional[float]:
    if not raw_text:
        return None
    cleaned = raw_text.replace("\u00a0", " ").replace("\u202f", " ").strip()
    match = re.search(r"\d+(?:[\s.,']\d{3})*(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?", cleaned)
    if not match:
        return None
    return _parse_numeric_token(match.group(0))


def parse_price_range(raw_text: str) -> tuple[Optional[float], Optional[float]]:
    if not raw_text:
        return None, None
    cleaned = raw_text.replace("\u00a0", " ").replace("\u202f", " ").strip()
    matches = re.findall(r"\d+(?:[\s.,']\d{3})*(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?", cleaned)
    vals: list[float] = []
    for tok in matches:
        v = _parse_numeric_token(tok)
        if v is not None and v > 0:
            vals.append(v)
    if not vals:
        return None, None
    if len(vals) == 1:
        return vals[0], None
    return min(vals[0], vals[1]), max(vals[0], vals[1])


def is_direct_product_url(url: str, channel: str = "") -> bool:
    if not url or not isinstance(url, str):
        return False
    u_clean = url.strip()
    if not u_clean:
        return False
    u_low = u_clean.lower()
    if any(pat in u_low for pat in _GENERIC_SEARCH_URL_PATTERNS):
        return False
    ch = (channel or "").strip().lower()
    if ch == "rozetka":
        return bool(_ROZETKA_PRODUCT_RE.search(u_low))
    if ch == "olx":
        return "/d/" in u_low or "/obyavlenie/" in u_low
    if ch == "prom":
        return bool(_PROM_PRODUCT_RE.search(u_low))
    if ch == "hotline":
        if "/sr/" in u_low:
            return False
        path = re.sub(r"^https?://[^/]+", "", u_low).split("#")[0].split("?")[0]
        if not path or path == "/" or _HOTLINE_NUMERIC_CAT_RE.search(path):
            return False
        return bool(_HOTLINE_SLUG_WITH_LETTERS_RE.search(path))
    if ch == "aliexpress":
        return "/item/" in u_low
    if ch.startswith("amazon"):
        return "/dp/" in u_low or "/gp/product/" in u_low
    if ch == "idealo_de":
        return "/offersofproduct/" in u_low or "idealo.de/preisvergleich/" in u_low
    if ch == "ceneo_pl":
        return ";szukaj-" not in u_low and bool(re.search(r"ceneo\.pl/\d+", u_low))
    return True


def _sanitize_query(query: str) -> str:
    if not query:
        return ""
    s = re.sub(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b", " ", query)
    s = re.sub(r"(?:\+?\d[\s\-\(\)]*){9,15}", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _select_query(task: dict[str, Any], lang: str = "uk", prefer_mpn: bool = False) -> str:
    mpns = task.get("canonical_mpns") or []
    i18n = task.get("queries_i18n") or {}
    if prefer_mpn and mpns:
        q = str(mpns[0])
    elif lang and i18n.get(lang):
        q = str(i18n[lang])
    elif task.get("raw_query"):
        q = str(task["raw_query"])
    elif mpns:
        q = str(mpns[0])
    else:
        q = ""
    return _sanitize_query(q)


def _find_chrome_path() -> Optional[str]:
    for name in ("google-chrome", "chromium", "chromium-browser", "chrome", "msedge"):
        found = shutil.which(name)
        if found:
            return found
    for path in POSSIBLE_CHROME_PATHS:
        if os.path.exists(path):
            return path
    return None


_ACTIVE_CHROME_PROFILE: Optional[str] = None
_CHROME_PROFILE_LOCK = threading.Lock()
_CHROME_LOCK_MARKERS = ("SingletonLock", "SingletonSocket", "SingletonCookie", "lockfile")


def _is_chrome_profile_locked(profile_dir: Optional[str | Path]) -> bool:
    if not profile_dir:
        return False
    p = Path(profile_dir).expanduser()
    if not p.is_dir():
        return False
    for name in _CHROME_LOCK_MARKERS:
        candidate = p / name
        if candidate.exists() or candidate.is_symlink():
            return True
    return False


def _resolve_chrome_profile_dir(explicit: Optional[str] = None) -> Optional[str]:
    raw = (explicit if explicit is not None else (_ACTIVE_CHROME_PROFILE or os.environ.get("OMNI_CHROME_PROFILE_DIR", ""))).strip()
    if not raw:
        return None
    p = Path(raw).expanduser()
    if not p.is_dir():
        return None
    if _is_chrome_profile_locked(p):
        print(
            f"[chrome-lock] WARNING: Chrome profile '{p}' is locked by an open Chrome window — "
            "skipping profile to avoid lock conflict.",
            file=sys.stderr,
        )
        return None
    return str(p.resolve())


def _dump_dom_with_chrome(
    chrome_path: str,
    url: str,
    timeout: float = 20.0,
    user_data_dir: Optional[str] = None,
    virtual_time_budget_ms: int = 0,
) -> str:
    if not chrome_path:
        return ""
    if user_data_dir is not None and _is_chrome_profile_locked(user_data_dir):
        print(
            f"[chrome-lock] WARNING: Chrome profile '{user_data_dir}' is locked — "
            "skipping Chrome DOM dump on locked profile.",
            file=sys.stderr,
        )
        return ""
    profile_dir = _resolve_chrome_profile_dir(user_data_dir)
    cmd = [
        chrome_path,
        "--headless=new",
        "--disable-gpu",
        "--no-sandbox",
        "--disable-dev-shm-usage",
    ]
    if virtual_time_budget_ms > 0:
        cmd.append(f"--virtual-time-budget={int(virtual_time_budget_ms)}")
    if profile_dir:
        cmd.append(f"--user-data-dir={profile_dir}")
    cmd.extend(["--dump-dom", url])
    try:
        if profile_dir:
            with _CHROME_PROFILE_LOCK:
                proc = subprocess.run(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="ignore",
                    timeout=int(max(5, timeout)),
                )
        else:
            proc = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="ignore",
                timeout=int(max(5, timeout)),
            )
        if proc.returncode == 0 and len(proc.stdout) > 500:
            return proc.stdout
    except Exception:
        return ""
    return ""


def _decode_http_bytes(raw: bytes, content_encoding: str, content_type: str) -> str:
    enc_low = (content_encoding or "").lower()
    data = raw
    try:
        if "gzip" in enc_low:
            data = gzip.decompress(raw)
        elif "deflate" in enc_low:
            data = zlib.decompress(raw)
    except Exception:
        data = raw

    charset = "utf-8"
    m_cs = re.search(r"charset=([a-zA-Z0-9_\-]+)", content_type or "", re.IGNORECASE)
    if m_cs:
        charset = m_cs.group(1)
    try:
        return data.decode(charset, errors="replace")
    except LookupError:
        return data.decode("utf-8", errors="replace")


def http_get(
    url: str,
    *,
    headers: Optional[dict[str, str]] = None,
    cookies: Optional[dict[str, str]] = None,
    referer: Optional[str] = None,
    accept_language: str = "uk-UA,uk;q=0.9,en-US;q=0.8,en;q=0.7",
    timeout: float = 15.0,
) -> tuple[int, str, str]:
    req_headers = {
        "User-Agent": random.choice(USER_AGENTS),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": accept_language,
        "Accept-Encoding": "gzip, deflate",
        "Connection": "close",
    }
    if referer:
        req_headers["Referer"] = referer
    if headers:
        req_headers.update(headers)
    if cookies:
        cookie_str = "; ".join(f"{k}={v}" for k, v in cookies.items())
        req_headers["Cookie"] = cookie_str

    req = urllib.request.Request(url, headers=req_headers, method="GET")
    ctx = ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            status = getattr(resp, "status", 200)
            raw = resp.read()
            ce = resp.headers.get("Content-Encoding", "")
            ct = resp.headers.get("Content-Type", "")
            final_url = resp.geturl()
            return int(status), _decode_http_bytes(raw, ce, ct), str(final_url)
    except urllib.error.HTTPError as exc:
        raw = b""
        try:
            raw = exc.read()
        except Exception:
            pass
        ce = exc.headers.get("Content-Encoding", "") if exc.headers else ""
        ct = exc.headers.get("Content-Type", "") if exc.headers else ""
        return int(exc.code), _decode_http_bytes(raw, ce, ct), str(exc.geturl() or url)


def _make_manual_link(
    task: dict[str, Any],
    *,
    channel: str,
    route_country: str,
    currency: str,
    reason_status: str,
    direct_search_url: str,
    note: str = "",
) -> dict[str, Any]:
    target_uah = task.get("target_price_uah") or task.get("max_budget_uah")
    if route_country == "UA" and target_uah:
        hint = f"Орієнтир ціни ({channel}): до {float(target_uah):.0f} UAH за прямим посиланням"
    elif target_uah:
        hint = (
            f"Перевірте {channel} ({route_country}, {currency}) вручну — "
            f"цільовий бюджет у UA ≤ {float(target_uah):.0f} ₴"
        )
    else:
        hint = f"Перевірте наявність та ціну на {channel} ({route_country}) вручну за прямим посиланням"
    if note:
        hint = f"{hint} [{note}]"
    return {
        "task_id": task.get("task_id", ""),
        "channel": channel,
        "route_country": route_country,
        "reason_status": reason_status,
        "breakeven_max_foreign_price": float(target_uah) if (route_country == "UA" and target_uah) else None,
        "currency": currency,
        "breakeven_hint_uk": hint,
        "direct_search_url": direct_search_url,
    }


PAGINATED_CHANNELS = ("prom", "rozetka", "aliexpress", "amazon_de")


def clamp_max_pages(value: Any) -> int:
    """Clamp requested page count cleanly into 1..5."""
    try:
        n = int(value)
    except (TypeError, ValueError):
        return 1
    return max(1, min(5, n))


def resolve_effective_max_pages(task: dict[str, Any], max_pages: int = 1) -> int:
    """Resolve effective max_pages from CLI/caller value and optional task['max_pages']."""
    cli_pages = clamp_max_pages(max_pages)
    if cli_pages > 1:
        return cli_pages
    task_max = task.get("max_pages")
    if task_max is not None:
        return max(cli_pages, clamp_max_pages(task_max))
    return cli_pages


def build_paginated_search_url(channel: str, base_url: str, page: int) -> str:
    """Build a paginated search URL for page >= 2; returns base_url unchanged for page <= 1."""
    if not base_url:
        return base_url
    try:
        page_num = int(page)
    except (TypeError, ValueError):
        return base_url
    if page_num <= 1:
        return base_url

    ch = (channel or "").strip().lower()
    if ch not in PAGINATED_CHANNELS and "?" not in base_url:
        return base_url

    parts = urllib.parse.urlsplit(base_url)
    path = parts.path
    if ch == "prom":
        path = re.sub(r";page=\d+", "", path)

    qsl = [
        (k, v)
        for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
        if k.lower() != "page"
    ]
    qsl.append(("page", str(page_num)))
    new_query = urllib.parse.urlencode(qsl)
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path, new_query, parts.fragment))


def _normalize_dedup_url(url: str) -> str:
    u = (url or "").strip()
    if not u:
        return ""
    parts = urllib.parse.urlsplit(u)
    if parts.scheme and parts.netloc:
        return urllib.parse.urlunsplit(
            (parts.scheme.lower(), parts.netloc.lower(), parts.path, parts.query, "")
        )
    return u


def _dedup_append_offers(
    target_offers: list[dict[str, Any]],
    page_offers: list[dict[str, Any]],
    seen_ids: set[str],
    seen_urls: set[str],
) -> int:
    """Append unique offers (by normalized offer_id or url) and return count of new offers added."""
    added = 0
    for off in page_offers:
        oid = str(off.get("offer_id") or "").strip().lower()
        norm_url = _normalize_dedup_url(str(off.get("url") or ""))
        if oid and oid in seen_ids:
            continue
        if norm_url and norm_url in seen_urls:
            continue
        if oid:
            seen_ids.add(oid)
        if norm_url:
            seen_urls.add(norm_url)
        target_offers.append(off)
        added += 1
    return added


def _sleep_before_next_page(channel: str, page_delay_sec: Optional[float] = None) -> None:
    """Polite jittered delay before fetching page >= 2 (configurable/skip-able in tests)."""
    if page_delay_sec is not None:
        delay = float(page_delay_sec)
        if delay > 0:
            time.sleep(delay)
        return
    ch = (channel or "").strip().lower()
    if ch in ("aliexpress", "amazon_de"):
        time.sleep(random.uniform(2.5, 4.5))
    else:
        time.sleep(random.uniform(1.5, 3.0))


# ---------------------------------------------------------------------------
# Channel Parsers & Harvesters
# ---------------------------------------------------------------------------

def _infer_olx_region_slugs(task: dict[str, Any]) -> list[str]:
    explicit = task.get("olx_regions")
    if isinstance(explicit, list) and explicit:
        return [str(r).strip().strip("/") for r in explicit if str(r).strip()]
    regions = task.get("pickup_regions") or []
    if not regions and not task.get("require_local_pickup"):
        return [""]
    regions_low = [str(r).lower().strip() for r in regions if r and str(r).strip()]
    has_kyiv = any(
        k in r for r in regions_low for k in ("київ", "kyiv", "kiev", "бровар", "ірпін", "буча", "бориспіль", "вишнев")
    )
    has_zhytomyr = any("житомир" in r or "zhytomyr" in r for r in regions_low)
    slugs: list[str] = []
    if has_kyiv:
        slugs.append("ko")
    if has_zhytomyr:
        slugs.append("zhitomirskaya-oblast")
    return slugs or [""]


def build_olx_search_url(query: str, region_slug: str = "") -> str:
    clean_q = re.sub(r"[^\w\s-]", "", query, flags=re.UNICODE).strip()
    slug = re.sub(r"\s+", "-", clean_q)
    rc = (region_slug or "").strip().strip("/")
    if rc:
        return f"https://www.olx.ua/uk/list/{rc}/q-{slug}/"
    return f"https://www.olx.ua/uk/list/q-{slug}/"


def parse_olx_html(html_text: str, task: dict[str, Any], search_url: str) -> tuple[list[dict[str, Any]], Optional[dict[str, Any]]]:
    if not html_text or is_antibot_challenge(200, html_text):
        return [], _make_manual_link(
            task,
            channel="olx",
            route_country="UA",
            currency="UAH",
            reason_status="ANTIBOT_OR_AWS_WAF",
            direct_search_url=search_url,
        )

    dom = parse_dom(html_text)
    cards = dom.find_all(attrs={"data-cy": "l-card"})
    offers: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    task_id = task.get("task_id", "")

    for idx, card in enumerate(cards):
        strings = card.stripped_strings()
        if not strings:
            continue
        a_tag = card.find("a", predicate=lambda n: bool(n.attr("href")))
        href = a_tag.attr("href").strip() if a_tag else ""
        if not href:
            continue
        full_url = f"https://www.olx.ua{href}" if href.startswith("/") else href
        if not is_direct_product_url(full_url, "olx"):
            continue
        if full_url in seen_urls:
            continue
        seen_urls.add(full_url)

        h_tag = card.find(("h4", "h6", "h3"))
        title = h_tag.get_text(" ", strip=True) if h_tag else strings[0]
        if len(title) < 3:
            continue

        img_tag = card.find("img")
        img_url = ""
        if img_tag:
            img_url = (img_tag.attr("src") or img_tag.attr("data-src")).strip()

        raw_price_snippet = ""
        price_val: Optional[float] = None
        condition_raw = ""
        location = ""

        for s in strings:
            s_clean = s.replace("\xa0", " ").replace("\u202f", " ").strip()
            s_low = s_clean.lower()
            if ("грн" in s_low or "₴" in s_clean) and re.search(r"\d", s_clean):
                parsed = parse_price_value(s_clean)
                if parsed is not None and parsed > 50:
                    price_val = parsed
                    raw_price_snippet = s_clean
            elif s_low in ("нове", "новий", "нова"):
                condition_raw = "Нове"
            elif s_low in ("вживане", "б/в", "б/у", "вживаний"):
                condition_raw = "Вживане"
            elif " - " in s_clean:
                location = s_clean

        if price_val is None or not raw_price_snippet:
            continue

        match_id = re.search(r"ID([a-zA-Z0-9]+)", href)
        offer_id = (
            f"olx_{match_id.group(1)}"
            if match_id
            else f"olx_{hashlib.sha1(full_url.encode('utf-8')).hexdigest()[:10]}_{idx}"
        )

        offers.append(
            {
                "offer_id": offer_id,
                "task_id": task_id,
                "channel": "olx",
                "route_country": "UA",
                "store_name": f"OLX ({location})" if location else "Продавець OLX",
                "trust_tier": 2,
                "title": title,
                "url": full_url,
                "image_url": img_url,
                "price_raw": price_val,
                "currency": "UAH",
                "shipping_raw": 0.0,
                "raw_price_snippet": raw_price_snippet,
                "raw_condition": condition_raw,
                "in_stock": True,
                "delivery_days": 2,
                "warranty_months": 0,
                "location": location,
                "specs": {"location": location, "escrow": "OLX Доставка"},
            }
        )

    if not offers:
        # JSON-LD Product / ItemList fallback
        for obj in _extract_jsonld_objects(dom):
            otype = str(obj.get("@type") or "").lower()
            items_to_check: list[dict[str, Any]] = []
            if otype == "product":
                items_to_check.append(obj)
            elif otype == "itemlist" and isinstance(obj.get("itemListElement"), list):
                for el in obj["itemListElement"]:
                    if isinstance(el, dict):
                        item = el.get("item") if isinstance(el.get("item"), dict) else el
                        if isinstance(item, dict):
                            items_to_check.append(item)
            for idx, prod in enumerate(items_to_check):
                title = str(prod.get("name") or "").strip()
                url = str(prod.get("url") or "").strip()
                if url.startswith("/"):
                    url = f"https://www.olx.ua{url}"
                if not title or not is_direct_product_url(url, "olx") or url in seen_urls:
                    continue
                offers_blk = prod.get("offers")
                if isinstance(offers_blk, list) and offers_blk:
                    offers_blk = offers_blk[0]
                if not isinstance(offers_blk, dict):
                    continue
                low_raw = offers_blk.get("lowPrice") or offers_blk.get("price")
                price_val = parse_price_value(str(low_raw)) if low_raw is not None else None
                if price_val is None or price_val <= 50:
                    continue
                seen_urls.add(url)
                raw_img = prod.get("image")
                img_url = raw_img[0] if isinstance(raw_img, list) and raw_img else (raw_img if isinstance(raw_img, str) else "")
                match_id = re.search(r"ID([a-zA-Z0-9]+)", url)
                offer_id = (
                    f"olx_{match_id.group(1)}"
                    if match_id
                    else f"olx_ld_{hashlib.sha1(url.encode('utf-8')).hexdigest()[:10]}_{idx}"
                )
                snippet = f"{int(price_val) if float(price_val).is_integer() else price_val} ₴"
                offers.append(
                    {
                        "offer_id": offer_id,
                        "task_id": task_id,
                        "channel": "olx",
                        "route_country": "UA",
                        "store_name": "Продавець OLX",
                        "trust_tier": 2,
                        "title": title,
                        "url": url,
                        "image_url": str(img_url or ""),
                        "price_raw": price_val,
                        "currency": "UAH",
                        "shipping_raw": 0.0,
                        "raw_price_snippet": snippet,
                        "raw_condition": "",
                        "in_stock": True,
                        "delivery_days": 2,
                        "warranty_months": 0,
                        "location": "",
                        "specs": {"source": "json_ld", "escrow": "OLX Доставка"},
                    }
                )

    if not offers:
        return [], _make_manual_link(
            task,
            channel="olx",
            route_country="UA",
            currency="UAH",
            reason_status="EMPTY_DOM_OR_AWS_WAF",
            direct_search_url=search_url,
        )
    return offers, None


def harvest_olx(
    task: dict[str, Any],
    query: str,
    *,
    use_chrome: bool = False,
    chrome_path: Optional[str] = None,
    timeout: float = 15.0,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    region_slugs = _infer_olx_region_slugs(task)
    all_offers: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    manual_links: list[dict[str, Any]] = []
    profile_dir = _resolve_chrome_profile_dir() if (use_chrome and chrome_path) else None

    for region_slug in region_slugs:
        url = build_olx_search_url(query, region_slug=region_slug)
        html_text = ""
        used_chrome_already = False

        try:
            sc, body, final_url = http_get(url, referer="https://www.olx.ua/", timeout=timeout)
        except Exception as exc:
            if use_chrome and chrome_path:
                chrome_body = _dump_dom_with_chrome(
                    chrome_path,
                    url,
                    timeout=max(22.0, timeout),
                    user_data_dir=profile_dir,
                    virtual_time_budget_ms=5000,
                )
                if chrome_body and not is_antibot_challenge(200, chrome_body):
                    html_text = chrome_body
                    used_chrome_already = True
                else:
                    manual_links.append(
                        _make_manual_link(
                            task,
                            channel="olx",
                            route_country="UA",
                            currency="UAH",
                            reason_status="HTTP_ERROR",
                            direct_search_url=url,
                            note=str(exc),
                        )
                    )
                    continue
            else:
                manual_links.append(
                    _make_manual_link(
                        task,
                        channel="olx",
                        route_country="UA",
                        currency="UAH",
                        reason_status="HTTP_ERROR",
                        direct_search_url=url,
                        note=str(exc),
                    )
                )
                continue

        if not used_chrome_already:
            if is_antibot_challenge(sc, body):
                if sc not in (403, 429, 503) and use_chrome and chrome_path:
                    chrome_body = _dump_dom_with_chrome(
                        chrome_path,
                        url,
                        timeout=max(22.0, timeout),
                        user_data_dir=profile_dir,
                        virtual_time_budget_ms=5000,
                    )
                    used_chrome_already = True
                    if chrome_body and not is_antibot_challenge(200, chrome_body):
                        html_text = chrome_body
                    else:
                        manual_links.append(
                            _make_manual_link(
                                task,
                                channel="olx",
                                route_country="UA",
                                currency="UAH",
                                reason_status=f"ANTIBOT_HTTP_{sc}",
                                direct_search_url=final_url or url,
                            )
                        )
                        continue
                else:
                    manual_links.append(
                        _make_manual_link(
                            task,
                            channel="olx",
                            route_country="UA",
                            currency="UAH",
                            reason_status=f"ANTIBOT_HTTP_{sc}",
                            direct_search_url=final_url or url,
                        )
                    )
                    continue
            else:
                html_text = body
                url = final_url or url

        offers, mlink = parse_olx_html(html_text, task, url)
        if not offers and not used_chrome_already and use_chrome and chrome_path:
            chrome_body = _dump_dom_with_chrome(
                chrome_path,
                url,
                timeout=max(22.0, timeout),
                user_data_dir=profile_dir,
                virtual_time_budget_ms=5000,
            )
            if chrome_body:
                if is_antibot_challenge(200, chrome_body):
                    mlink = _make_manual_link(
                        task,
                        channel="olx",
                        route_country="UA",
                        currency="UAH",
                        reason_status="ANTIBOT_OR_AWS_WAF",
                        direct_search_url=url,
                    )
                else:
                    offers, mlink = parse_olx_html(chrome_body, task, url)

        for off in offers:
            if off["url"] not in seen_urls:
                seen_urls.add(off["url"])
                all_offers.append(off)
        if mlink and not offers:
            manual_links.append(mlink)

    if all_offers:
        return all_offers, []
    return [], manual_links[:1]


# ---------------------------------------------------------------------------
# Rozetka 2-step API
# ---------------------------------------------------------------------------

def build_rozetka_search_url(query: str) -> str:
    return f"https://rozetka.com.ua/ua/search/?text={urllib.parse.quote(query)}&seller=rozetka"


def build_rozetka_api_url(query: str, category: str = "") -> str:
    base = (
        "https://search.rozetka.com.ua/ua/search/api/v6/"
        f"?front-type=xl&country=UA&lang=ua&text={urllib.parse.quote(query)}"
    )
    sec = ROZETKA_CATEGORY_SECTION_MAP.get((category or "").strip().lower())
    return f"{base}&section_id={sec}" if sec else base


def parse_rozetka_goods(
    goods: list[dict[str, Any]],
    task: dict[str, Any],
    manual_search_url: str,
) -> tuple[list[dict[str, Any]], Optional[dict[str, Any]]]:
    offers: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    task_id = task.get("task_id", "")

    for item in goods:
        if not isinstance(item, dict):
            continue
        item_id = str(item.get("id") or "").strip()
        title = str(item.get("title") or item.get("name") or "").strip()
        if not item_id or not title or item_id in seen_ids:
            continue
        raw_price_val = item.get("price")
        if raw_price_val is None:
            continue
        try:
            price_val = float(raw_price_val)
        except (TypeError, ValueError):
            continue
        if price_val <= 0:
            continue

        seen_ids.add(item_id)
        price_pcs = f"{int(price_val) if price_val.is_integer() else price_val} ₴"
        href = str(item.get("href") or f"https://rozetka.com.ua/ua/p{item_id}/").strip()
        if href.startswith("/"):
            href = f"https://rozetka.com.ua{href}"
        if not is_direct_product_url(href, "rozetka"):
            href = f"https://rozetka.com.ua/ua/p{item_id}/"

        img_url = str(item.get("image_main") or item.get("image") or "").strip()
        seller_id = item.get("seller_id")
        raw_seller = item.get("seller")
        is_official = (
            seller_id == 5
            or str(seller_id) == "5"
            or item.get("is_rozetka_seller") is True
            or (isinstance(raw_seller, str) and "rozetka" in raw_seller.lower())
        )
        if is_official:
            store_name = "Rozetka.ua"
            trust_tier = 1
        elif seller_id is not None and not raw_seller:
            store_name = f"Rozetka Marketplace (#{seller_id})"
            trust_tier = 2
        else:
            store_name = str(raw_seller or item.get("brand") or "Rozetka Marketplace").strip()
            trust_tier = 2

        sell_status = str(item.get("sell_status") or "available").lower()
        in_stock = sell_status in ("available", "limited", "in_stock", "1", "true")

        rating_val = item.get("comments_mark") or item.get("rating")
        seller_rating: Optional[float] = None
        if rating_val is not None:
            try:
                seller_rating = round(float(rating_val), 2)
            except (TypeError, ValueError):
                seller_rating = None

        reviews_count = 0
        try:
            reviews_count = int(item.get("comments_amount") or 0)
        except (TypeError, ValueError):
            reviews_count = 0

        prod_obj = item.get("product") if isinstance(item.get("product"), dict) else {}
        state = str(prod_obj.get("state") or item.get("state") or "new").lower()
        if "refurb" in state:
            raw_condition = "Refurbished"
        elif "used" in state or "markdown" in state or item.get("is_markdown"):
            raw_condition = "Уцінка"
        else:
            raw_condition = "Нове"

        offers.append(
            {
                "offer_id": f"rozetka_{item_id}",
                "task_id": task_id,
                "channel": "rozetka",
                "route_country": "UA",
                "store_name": store_name,
                "trust_tier": trust_tier,
                "title": title,
                "url": href,
                "image_url": img_url,
                "price_raw": price_val,
                "currency": "UAH",
                "shipping_raw": 0.0,
                "raw_price_snippet": price_pcs,
                "raw_condition": raw_condition,
                "in_stock": in_stock,
                "delivery_days": 1 if is_official else 2,
                "warranty_months": 24 if is_official else 12,
                "seller_rating": seller_rating,
                "orders_or_reviews": reviews_count,
                "specs": {
                    "sell_status": sell_status,
                    "seller_id": seller_id,
                    "state": state,
                },
            }
        )

    if not offers:
        return [], _make_manual_link(
            task,
            channel="rozetka",
            route_country="UA",
            currency="UAH",
            reason_status="EMPTY_API_RESULT",
            direct_search_url=manual_search_url,
        )
    return offers, None


def harvest_rozetka(
    task: dict[str, Any],
    query: str,
    *,
    timeout: float = 15.0,
    max_hydrate: int = 24,
    max_pages: int = 1,
    page_delay_sec: Optional[float] = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    eff_pages = clamp_max_pages(max_pages)
    base_api_url = build_rozetka_api_url(query, category=str(task.get("category") or ""))
    base_manual_url = build_rozetka_search_url(query)
    headers = {"Accept": "application/json, text/plain, */*"}

    all_offers: list[dict[str, Any]] = []
    manual_links: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_urls: set[str] = set()

    for page in range(1, eff_pages + 1):
        if page >= 2:
            _sleep_before_next_page("rozetka", page_delay_sec)

        api_url = build_paginated_search_url("rozetka", base_api_url, page)
        manual_url = build_paginated_search_url("rozetka", base_manual_url, page)

        try:
            sc, body, _ = http_get(api_url, headers=headers, referer="https://rozetka.com.ua/", timeout=timeout)
        except Exception as exc:
            if page == 1:
                manual_links.append(
                    _make_manual_link(
                        task,
                        channel="rozetka",
                        route_country="UA",
                        currency="UAH",
                        reason_status="HTTP_ERROR",
                        direct_search_url=manual_url,
                        note=str(exc),
                    )
                )
            break

        if is_antibot_challenge(sc, body):
            if page == 1:
                manual_links.append(
                    _make_manual_link(
                        task,
                        channel="rozetka",
                        route_country="UA",
                        currency="UAH",
                        reason_status=f"ANTIBOT_HTTP_{sc}",
                        direct_search_url=manual_url,
                    )
                )
            break

        try:
            payload = json.loads(body)
        except Exception as exc:
            if page == 1:
                manual_links.append(
                    _make_manual_link(
                        task,
                        channel="rozetka",
                        route_country="UA",
                        currency="UAH",
                        reason_status="NON_JSON_OR_WAF",
                        direct_search_url=manual_url,
                        note=str(exc),
                    )
                )
            break

        data = payload.get("data") if isinstance(payload, dict) else None
        raw_goods = (data or {}).get("goods") if isinstance(data, dict) else None
        if not isinstance(raw_goods, list) or not raw_goods:
            if page == 1:
                manual_links.append(
                    _make_manual_link(
                        task,
                        channel="rozetka",
                        route_country="UA",
                        currency="UAH",
                        reason_status="EMPTY_API_RESULT",
                        direct_search_url=manual_url,
                    )
                )
            break

        hydrated: list[dict[str, Any]] = []
        stub_ids: list[str] = []
        for g in raw_goods:
            if not isinstance(g, dict):
                continue
            if (g.get("title") or g.get("name")) and g.get("price") is not None:
                hydrated.append(g)
            elif g.get("id") is not None and len(stub_ids) < max_hydrate:
                stub_ids.append(str(g["id"]))

        if stub_ids:
            def _fetch_stub(gid: str) -> Optional[dict[str, Any]]:
                p_url = (
                    "https://product-api.rozetka.com.ua/v4/goods/get-main"
                    f"?front-type=xl&country=UA&lang=ua&goodsId={gid}"
                )
                try:
                    psc, pbody, _ = http_get(p_url, headers=headers, referer="https://rozetka.com.ua/", timeout=timeout)
                    if psc != 200 or is_antibot_challenge(psc, pbody):
                        return None
                    parsed = json.loads(pbody)
                    item_data = parsed.get("data") if isinstance(parsed, dict) else None
                    if isinstance(item_data, dict):
                        item_data.setdefault("id", gid)
                        return item_data
                except Exception:
                    return None
                return None

            with concurrent.futures.ThreadPoolExecutor(max_workers=min(5, len(stub_ids))) as pool:
                for res in pool.map(_fetch_stub, stub_ids):
                    if res is not None:
                        hydrated.append(res)

        page_offers, mlink = parse_rozetka_goods(hydrated, task, manual_url)
        added = _dedup_append_offers(all_offers, page_offers, seen_ids, seen_urls)
        if added == 0:
            if page == 1 and mlink:
                manual_links.append(mlink)
            break

    return all_offers, manual_links


# ---------------------------------------------------------------------------
# Prom.ua
# ---------------------------------------------------------------------------

def build_prom_search_url(query: str) -> str:
    return f"https://prom.ua/ua/search?search_term={urllib.parse.quote_plus(query)}"


def parse_prom_html(html_text: str, task: dict[str, Any], search_url: str) -> tuple[list[dict[str, Any]], Optional[dict[str, Any]]]:
    if not html_text or is_antibot_challenge(200, html_text):
        return [], _make_manual_link(
            task,
            channel="prom",
            route_country="UA",
            currency="UAH",
            reason_status="ANTIBOT_OR_WAF_BLOCKED",
            direct_search_url=search_url,
        )

    dom = parse_dom(html_text)
    cards = dom.find_all(attrs={"data-qaid": "product_block"})
    offers: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    task_id = task.get("task_id", "")

    for idx, card in enumerate(cards):
        a_link = card.find(attrs={"data-qaid": "product_link"}) or card.find("a", predicate=lambda n: bool(n.attr("href")))
        if not a_link:
            continue
        href = a_link.attr("href").strip()
        if not href:
            continue
        full_url = f"https://prom.ua{href}" if href.startswith("/") else href
        if not is_direct_product_url(full_url, "prom"):
            continue
        if full_url in seen_urls:
            continue
        seen_urls.add(full_url)

        title_el = card.find(attrs={"data-qaid": "product_name"}) or a_link
        title = title_el.get_text(" ", strip=True) if title_el else ""
        if len(title) < 4:
            continue

        price_el = card.find(attrs={"data-qaid": "product_price"})
        raw_snippet = price_el.get_text(" ", strip=True) if price_el else ""
        price_val = parse_price_value(raw_snippet)
        if price_val is None or price_val <= 20:
            continue

        img_tag = card.find("img")
        img_url = (img_tag.attr("src") or img_tag.attr("data-src")).strip() if img_tag else ""

        comp_el = card.find(attrs={"data-qaid": "company_name"})
        company = comp_el.get_text(" ", strip=True) if comp_el else "Магазин Prom"

        pres_el = card.find(attrs={"data-qaid": "product_presence"})
        pres_txt = pres_el.get_text(" ", strip=True) if pres_el else "В наявності"
        in_stock = "немає" not in pres_txt.lower() and "відсутн" not in pres_txt.lower()

        t_low = title.lower()
        if any(w in t_low for w in ("б/у", "б/в", "вживан")):
            raw_cond = "Вживане"
        elif any(w in t_low for w in ("refurbished", "відновлен", "після сервісу")):
            raw_cond = "Відновлений"
        elif any(w in t_low for w in ("open box", "вітринн", "розпакован", "уцінка")):
            raw_cond = "Open Box"
        else:
            raw_cond = "Нове"

        match_id = re.search(r"p(\d+)", href) or re.search(r"m(\d+)", href)
        offer_id = (
            f"prom_{match_id.group(1)}"
            if match_id
            else f"prom_{hashlib.sha1(full_url.encode('utf-8')).hexdigest()[:10]}_{idx}"
        )

        offers.append(
            {
                "offer_id": offer_id,
                "task_id": task_id,
                "channel": "prom",
                "route_country": "UA",
                "store_name": company,
                "trust_tier": 2,
                "title": title,
                "url": full_url,
                "image_url": img_url,
                "price_raw": price_val,
                "currency": "UAH",
                "shipping_raw": 0.0,
                "raw_price_snippet": raw_snippet,
                "raw_condition": raw_cond,
                "in_stock": in_stock,
                "delivery_days": 2,
                "warranty_months": 12,
                "specs": {"presence": pres_txt, "escrow": "Prom-оплата"},
            }
        )

    if not offers:
        for obj in _extract_jsonld_objects(dom):
            otype = str(obj.get("@type") or "").lower()
            items_to_check: list[dict[str, Any]] = []
            if otype == "product":
                items_to_check.append(obj)
            elif otype == "itemlist" and isinstance(obj.get("itemListElement"), list):
                for el in obj["itemListElement"]:
                    if isinstance(el, dict):
                        item = el.get("item") if isinstance(el.get("item"), dict) else el
                        if isinstance(item, dict):
                            items_to_check.append(item)
            for idx, prod in enumerate(items_to_check):
                title = str(prod.get("name") or "").strip()
                url = str(prod.get("url") or "").strip()
                if url.startswith("/"):
                    url = f"https://prom.ua{url}"
                if not title or len(title) < 4 or not is_direct_product_url(url, "prom") or url in seen_urls:
                    continue
                offers_blk = prod.get("offers")
                if isinstance(offers_blk, list) and offers_blk:
                    offers_blk = offers_blk[0]
                if not isinstance(offers_blk, dict):
                    continue
                low_raw = offers_blk.get("lowPrice") or offers_blk.get("price")
                price_val = parse_price_value(str(low_raw)) if low_raw is not None else None
                if price_val is None or price_val <= 20:
                    continue
                seen_urls.add(url)
                raw_img = prod.get("image")
                img_url = raw_img[0] if isinstance(raw_img, list) and raw_img else (raw_img if isinstance(raw_img, str) else "")
                match_id = re.search(r"p(\d+)", url) or re.search(r"m(\d+)", url)
                offer_id = (
                    f"prom_{match_id.group(1)}"
                    if match_id
                    else f"prom_ld_{hashlib.sha1(url.encode('utf-8')).hexdigest()[:10]}_{idx}"
                )
                snippet = f"{int(price_val) if float(price_val).is_integer() else price_val} ₴"
                offers.append(
                    {
                        "offer_id": offer_id,
                        "task_id": task_id,
                        "channel": "prom",
                        "route_country": "UA",
                        "store_name": "Магазин Prom",
                        "trust_tier": 2,
                        "title": title,
                        "url": url,
                        "image_url": str(img_url or ""),
                        "price_raw": price_val,
                        "currency": "UAH",
                        "shipping_raw": 0.0,
                        "raw_price_snippet": snippet,
                        "raw_condition": "Нове",
                        "in_stock": True,
                        "delivery_days": 2,
                        "warranty_months": 12,
                        "specs": {"presence": "В наявності", "escrow": "Prom-оплата", "source": "json_ld"},
                    }
                )

    if not offers:
        return [], _make_manual_link(
            task,
            channel="prom",
            route_country="UA",
            currency="UAH",
            reason_status="EMPTY_DOM_OR_WAF",
            direct_search_url=search_url,
        )
    return offers, None


def harvest_prom(
    task: dict[str, Any],
    query: str,
    *,
    use_chrome: bool = False,
    chrome_path: Optional[str] = None,
    timeout: float = 15.0,
    max_pages: int = 1,
    page_delay_sec: Optional[float] = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    eff_pages = clamp_max_pages(max_pages)
    base_url = build_prom_search_url(query)
    all_offers: list[dict[str, Any]] = []
    manual_links: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_urls: set[str] = set()

    for page in range(1, eff_pages + 1):
        if page >= 2:
            _sleep_before_next_page("prom", page_delay_sec)

        url = build_paginated_search_url("prom", base_url, page)
        referer = "https://prom.ua/" if page == 1 else base_url
        try:
            sc, body, final_url = http_get(url, referer=referer, timeout=timeout)
        except Exception as exc:
            if page == 1 and use_chrome and chrome_path:
                chrome_body = _dump_dom_with_chrome(
                    chrome_path,
                    url,
                    timeout=max(22.0, timeout),
                    virtual_time_budget_ms=5000,
                )
                if chrome_body and not is_antibot_challenge(200, chrome_body):
                    page_offers, mlink = parse_prom_html(chrome_body, task, url)
                    added = _dedup_append_offers(all_offers, page_offers, seen_ids, seen_urls)
                    if added > 0:
                        continue
            if page == 1:
                manual_links.append(
                    _make_manual_link(
                        task,
                        channel="prom",
                        route_country="UA",
                        currency="UAH",
                        reason_status="HTTP_ERROR",
                        direct_search_url=url,
                        note=str(exc),
                    )
                )
            break

        if is_antibot_challenge(sc, body):
            if page == 1 and use_chrome and chrome_path and sc not in (403, 429, 503):
                chrome_body = _dump_dom_with_chrome(
                    chrome_path,
                    url,
                    timeout=max(22.0, timeout),
                    virtual_time_budget_ms=5000,
                )
                if chrome_body and not is_antibot_challenge(200, chrome_body):
                    page_offers, mlink = parse_prom_html(chrome_body, task, url)
                    added = _dedup_append_offers(all_offers, page_offers, seen_ids, seen_urls)
                    if added > 0:
                        continue
            if page == 1:
                manual_links.append(
                    _make_manual_link(
                        task,
                        channel="prom",
                        route_country="UA",
                        currency="UAH",
                        reason_status=f"ANTIBOT_HTTP_{sc}",
                        direct_search_url=final_url or url,
                    )
                )
            break

        page_offers, mlink = parse_prom_html(body, task, url)
        if not page_offers and page == 1 and use_chrome and chrome_path:
            chrome_body = _dump_dom_with_chrome(
                chrome_path,
                url,
                timeout=max(22.0, timeout),
                virtual_time_budget_ms=5000,
            )
            if chrome_body and not is_antibot_challenge(200, chrome_body):
                page_offers, mlink = parse_prom_html(chrome_body, task, url)
            elif chrome_body and is_antibot_challenge(200, chrome_body):
                mlink = _make_manual_link(
                    task,
                    channel="prom",
                    route_country="UA",
                    currency="UAH",
                    reason_status="ANTIBOT_OR_WAF_BLOCKED",
                    direct_search_url=final_url or url,
                )
        added = _dedup_append_offers(all_offers, page_offers, seen_ids, seen_urls)
        if added == 0:
            if page == 1 and mlink:
                manual_links.append(mlink)
            break

    return all_offers, manual_links


# ---------------------------------------------------------------------------
# Hotline.ua (JSON-LD + Search HTML)
# ---------------------------------------------------------------------------

def build_hotline_search_url(query: str) -> str:
    return f"https://hotline.ua/ua/sr/?q={urllib.parse.quote(query)}"


def _extract_jsonld_objects(dom: MiniNode) -> list[dict[str, Any]]:
    objs: list[dict[str, Any]] = []
    for script in dom.find_all("script", attrs={"type": "application/ld+json"}):
        raw = script.get_text(" ", strip=True)
        if not raw:
            continue
        try:
            parsed = json.loads(raw)
        except Exception:
            continue
        if isinstance(parsed, dict):
            objs.append(parsed)
        elif isinstance(parsed, list):
            objs.extend(item for item in parsed if isinstance(item, dict))
    return objs


def parse_hotline_html(html_text: str, task: dict[str, Any], search_url: str) -> tuple[list[dict[str, Any]], Optional[dict[str, Any]]]:
    if not html_text or is_antibot_challenge(200, html_text):
        return [], _make_manual_link(
            task,
            channel="hotline",
            route_country="UA",
            currency="UAH",
            reason_status="ANTIBOT_OR_WAF_BLOCKED",
            direct_search_url=search_url,
        )

    dom = parse_dom(html_text)
    offers: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    task_id = task.get("task_id", "")

    # 1. JSON-LD Product / ItemList extraction
    for obj in _extract_jsonld_objects(dom):
        otype = str(obj.get("@type") or "").lower()
        items_to_check: list[dict[str, Any]] = []
        if otype == "product":
            items_to_check.append(obj)
        elif otype == "itemlist" and isinstance(obj.get("itemListElement"), list):
            for el in obj["itemListElement"]:
                if isinstance(el, dict):
                    item = el.get("item") if isinstance(el.get("item"), dict) else el
                    if isinstance(item, dict):
                        items_to_check.append(item)

        for idx, prod in enumerate(items_to_check):
            title = str(prod.get("name") or "").strip()
            url = str(prod.get("url") or search_url).strip()
            if url.startswith("/"):
                url = f"https://hotline.ua{url}"
            if not title or not is_direct_product_url(url, "hotline") or url in seen_urls:
                continue

            offers_blk = prod.get("offers")
            if isinstance(offers_blk, list) and offers_blk:
                offers_blk = offers_blk[0]
            if not isinstance(offers_blk, dict):
                continue

            low_raw = offers_blk.get("lowPrice") or offers_blk.get("price")
            price_val = parse_price_value(str(low_raw)) if low_raw is not None else None
            if price_val is None or price_val <= 0:
                continue

            seen_urls.add(url)
            offer_count = 1
            try:
                offer_count = int(offers_blk.get("offerCount") or 1)
            except (TypeError, ValueError):
                offer_count = 1
            cur = str(offers_blk.get("priceCurrency") or "UAH").upper()
            snippet = f"{int(price_val) if price_val.is_integer() else price_val} ₴"
            offer_hash = hashlib.sha1(url.encode("utf-8")).hexdigest()[:10]
            offers.append(
                {
                    "offer_id": f"hotline_ld_{offer_hash}_{idx}",
                    "task_id": task_id,
                    "channel": "hotline",
                    "route_country": "UA",
                    "store_name": "Hotline Catalog (Official UA)",
                    "trust_tier": 1,
                    "title": title,
                    "url": url,
                    "image_url": str(prod.get("image") or "") if isinstance(prod.get("image"), str) else "",
                    "price_raw": price_val,
                    "currency": cur,
                    "shipping_raw": 0.0,
                    "raw_price_snippet": snippet,
                    "raw_condition": "Нове",
                    "in_stock": True,
                    "delivery_days": 1,
                    "warranty_months": 24,
                    "orders_or_reviews": offer_count,
                    "specs": {"offers_count": offer_count, "source": "json_ld"},
                }
            )

    # 2. Search HTML cards
    cards = dom.find_all(
        tags=("div", "li", "article"),
        predicate=lambda n: (
            n.has_class("list-item")
            or n.has_class("product-item")
            or n.has_class("item-info")
            or n.has_class("product-card")
            or bool(n.attr("data-product-id"))
        ),
    )
    if not cards:
        cards = dom.find_all(
            tags=("div", "li", "article"),
            predicate=lambda n: (
                ("грн" in n.get_text(" ", strip=True) or "₴" in n.get_text(" ", strip=True))
                and bool(n.find("a", predicate=lambda a: bool(a.attr("href"))))
                and 15 < len(n.get_text(" ", strip=True)) < 600
            ),
        )

    for idx, card in enumerate(cards):
        title_el = card.find(
            "a",
            predicate=lambda a: a.has_class("item-title") or bool(a.attr("href")),
        )
        if not title_el:
            continue
        title = title_el.get_text(" ", strip=True)
        href = title_el.attr("href").strip()
        if not title or len(title) < 4 or not href:
            continue
        full_url = f"https://hotline.ua{href}" if href.startswith("/") else href
        if not is_direct_product_url(full_url, "hotline") or full_url in seen_urls:
            continue

        price_el = card.find(
            tags=("span", "div", "p", "strong", "b"),
            predicate=lambda n: (
                any(
                    c in n.attrs.get("class", "")
                    for c in ("list-item__value-price", "price-md", "price__value", "product-item__price", "price")
                )
                or n.attr("data-qaid") == "product_price"
            ),
        )
        raw_snippet = price_el.get_text(" ", strip=True) if price_el else ""
        if not raw_snippet:
            for node in card.find_all(("span", "div", "p", "strong", "b")):
                nt = node.get_text(" ", strip=True)
                if ("грн" in nt.lower() or "₴" in nt) and re.search(r"\d", nt) and len(nt) <= 60:
                    raw_snippet = nt
                    break

        min_price, max_price = parse_price_range(raw_snippet)
        if min_price is None or min_price <= 0:
            continue

        seen_urls.add(full_url)
        img_tag = card.find("img")
        img_url = (img_tag.attr("src") or img_tag.attr("data-src")).strip() if img_tag else ""
        if img_url.startswith("//"):
            img_url = f"https:{img_url}"

        offers_cnt = 1
        cnt_el = card.find(predicate=lambda n: "offers-count" in n.attrs.get("class", ""))
        if cnt_el:
            m_cnt = re.search(r"(\d+)", cnt_el.get_text(" ", strip=True))
            if m_cnt:
                offers_cnt = int(m_cnt.group(1))

        specs: dict[str, Any] = {"offers_count": offers_cnt}
        if max_price is not None and max_price > min_price:
            specs["price_range_max_uah"] = max_price

        offer_hash = hashlib.sha1(full_url.encode("utf-8")).hexdigest()[:10]
        offers.append(
            {
                "offer_id": f"hotline_{offer_hash}_{idx}",
                "task_id": task_id,
                "channel": "hotline",
                "route_country": "UA",
                "store_name": "Hotline Catalog (Official UA)",
                "trust_tier": 1,
                "title": title,
                "url": full_url,
                "image_url": img_url,
                "price_raw": min_price,
                "currency": "UAH",
                "shipping_raw": 0.0,
                "raw_price_snippet": raw_snippet,
                "raw_condition": "Нове",
                "in_stock": True,
                "delivery_days": 1,
                "warranty_months": 24,
                "orders_or_reviews": offers_cnt,
                "specs": specs,
            }
        )

    if not offers:
        return [], _make_manual_link(
            task,
            channel="hotline",
            route_country="UA",
            currency="UAH",
            reason_status="EMPTY_DOM_OR_WAF",
            direct_search_url=search_url,
        )
    return offers, None


def harvest_hotline(
    task: dict[str, Any],
    query: str,
    *,
    use_chrome: bool = False,
    chrome_path: Optional[str] = None,
    timeout: float = 15.0,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    url = build_hotline_search_url(query)
    body = ""
    final_url = url
    tried_chrome = False
    if use_chrome and chrome_path:
        tried_chrome = True
        body = _dump_dom_with_chrome(
            chrome_path,
            url,
            timeout=max(25.0, timeout),
            virtual_time_budget_ms=8000,
        )
        if body:
            if is_antibot_challenge(200, body):
                offers, mlink = parse_hotline_html(body, task, url)
                return offers, ([mlink] if mlink else [])
            offers, mlink = parse_hotline_html(body, task, url)
            if offers:
                return offers, []
            low_b = body.lower()
            has_cards_or_price = any(
                m in low_b for m in ("list-item", "product-item", "product-card", "data-product-id")
            ) and ("грн" in low_b or "₴" in body)
            if not has_cards_or_price:
                body2 = _dump_dom_with_chrome(
                    chrome_path,
                    url,
                    timeout=max(30.0, timeout),
                    virtual_time_budget_ms=14000,
                )
                if body2:
                    body = body2
                    if is_antibot_challenge(200, body2):
                        offers, mlink = parse_hotline_html(body2, task, url)
                        return offers, ([mlink] if mlink else [])
                    offers, mlink = parse_hotline_html(body2, task, url)
                    if offers:
                        return offers, []

    try:
        sc, http_body, final_url = http_get(url, referer="https://hotline.ua/", timeout=timeout)
    except Exception as exc:
        if tried_chrome:
            return [], [
                _make_manual_link(
                    task,
                    channel="hotline",
                    route_country="UA",
                    currency="UAH",
                    reason_status="SPA_UNHYDRATED_EMPTY",
                    direct_search_url=url,
                    note=str(exc),
                )
            ]
        return [], [
            _make_manual_link(
                task,
                channel="hotline",
                route_country="UA",
                currency="UAH",
                reason_status="HTTP_ERROR",
                direct_search_url=url,
                note=str(exc),
            )
        ]

    if is_antibot_challenge(sc, http_body):
        return [], [
            _make_manual_link(
                task,
                channel="hotline",
                route_country="UA",
                currency="UAH",
                reason_status=f"ANTIBOT_HTTP_{sc}",
                direct_search_url=final_url or url,
            )
        ]

    offers, mlink = parse_hotline_html(http_body, task, final_url or url)
    if not offers and tried_chrome and mlink and mlink.get("reason_status") == "EMPTY_DOM_OR_WAF":
        mlink["reason_status"] = "SPA_UNHYDRATED_EMPTY"
    return offers, ([mlink] if mlink else [])


# ---------------------------------------------------------------------------
# AliExpress (Embedded JSON + HTML card fallback + x5sec fail-closed)
# ---------------------------------------------------------------------------

def build_aliexpress_search_url(query: str, sort_by: Optional[str] = None) -> str:
    url = f"https://www.aliexpress.com/wholesale?SearchText={urllib.parse.quote_plus(query)}"
    if sort_by == "orders":
        url += "&sortType=total_tranpro_desc"
    elif sort_by == "price_asc":
        url += "&sortType=price_asc"
    return url


def _extract_ali_init_json(html_text: str) -> Optional[dict[str, Any]]:
    markers = ("_init_data_=", "_init_data_ =", "window._d_c_.DCData=", "window.runParams=")
    decoder = json.JSONDecoder()
    for marker in markers:
        pos = 0
        while True:
            idx = html_text.find(marker, pos)
            if idx == -1:
                break
            pos = idx + len(marker)
            start = html_text.find("{", pos)
            if start == -1:
                continue
            try:
                obj, _ = decoder.raw_decode(html_text, start)
                if isinstance(obj, dict):
                    return obj
            except json.JSONDecodeError:
                pass
    return None


def _find_ali_item_list(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, dict):
        if "itemList" in data and isinstance(data["itemList"], dict):
            content = data["itemList"].get("content")
            if isinstance(content, list):
                return [item for item in content if isinstance(item, dict)]
        if "mods" in data and isinstance(data["mods"], dict):
            il = data["mods"].get("itemList")
            if isinstance(il, dict) and isinstance(il.get("content"), list):
                return [item for item in il["content"] if isinstance(item, dict)]
        for v in data.values():
            found = _find_ali_item_list(v)
            if found:
                return found
    elif isinstance(data, list):
        for entry in data:
            found = _find_ali_item_list(entry)
            if found:
                return found
    return []


def parse_aliexpress_html(
    html_text: str,
    task: dict[str, Any],
    search_url: str,
    *,
    route_country: str = "UA",
    currency: str = "USD",
) -> tuple[list[dict[str, Any]], Optional[dict[str, Any]]]:
    lower = (html_text or "").lower()
    if (
        not html_text
        or "punish" in lower
        or "x5sec" in lower
        or "_____tmd_____" in lower
        or is_antibot_challenge(200, html_text)
    ):
        return [], _make_manual_link(
            task,
            channel="aliexpress",
            route_country=route_country,
            currency=currency,
            reason_status="ANTIBOT_CHALLENGE_PUNISH",
            direct_search_url=search_url,
        )

    offers: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    task_id = task.get("task_id", "")

    payload = _extract_ali_init_json(html_text)
    if payload:
        for item in _find_ali_item_list(payload):
            pid = str(item.get("productId") or item.get("itemId") or "").strip()
            if not pid or pid in seen_ids:
                continue
            title_obj = item.get("title") or {}
            title = (
                str(title_obj.get("displayTitle") or title_obj.get("seoTitle") or "").strip()
                if isinstance(title_obj, dict)
                else str(title_obj).strip()
            )
            if not title:
                continue
            prices = item.get("prices") or {}
            sale_obj = prices.get("salePrice") or {}
            raw_p = sale_obj.get("minPrice") or sale_obj.get("formattedPrice") or item.get("salePrice")
            price_val = parse_price_value(str(raw_p)) if raw_p is not None else None
            if price_val is None or price_val <= 0:
                continue

            seen_ids.add(pid)
            fmt_p = str(sale_obj.get("formattedPrice") or "")
            raw_cc = str(sale_obj.get("currencyCode") or "").strip().upper()
            if raw_cc:
                item_cur = raw_cc
            elif any(tok in fmt_p.lower() for tok in ("uah", "грн", "₴")):
                item_cur = "UAH"
            elif "€" in fmt_p or "eur" in fmt_p.lower():
                item_cur = "EUR"
            else:
                item_cur = currency.upper()
            snippet = fmt_p or f"{price_val:.2f} {item_cur}"
            store_obj = item.get("store") or {}
            store_name = str(store_obj.get("storeName") or "AliExpress Store")
            is_official = any(k in store_name.lower() for k in ("official", "flagship", "choice", "brand"))

            selling_points = item.get("sellingPoints") or []
            is_choice = False
            free_shipping = False
            shipping_val = 0.0
            for sp in selling_points:
                if isinstance(sp, dict):
                    raw_tt = str(sp.get("tagContent", {}).get("tagText") or sp.get("text") or "")
                    tt = raw_tt.lower()
                    if "choice" in tt:
                        is_choice = True
                    if "free shipping" in tt or "free delivery" in tt or "безкоштовн" in tt:
                        free_shipping = True
                    elif any(k in tt for k in ("shipping", "delivery", "доставк", "економ", "freight")):
                        m_sh = re.search(r"(?:us\s*\$|\$|€|eur|usd)?\s*(\d+(?:[.,]\d{1,2})?)", raw_tt, re.IGNORECASE)
                        if m_sh:
                            try:
                                shipping_val = max(shipping_val, float(m_sh.group(1).replace(",", ".")))
                            except ValueError:
                                pass

            if shipping_val <= 0.0 and not free_shipping:
                for k_ship in ("logistics", "shipping", "freight"):
                    sh_obj = item.get(k_ship)
                    if isinstance(sh_obj, dict):
                        sh_txt = str(sh_obj.get("formattedPrice") or sh_obj.get("shippingFee") or sh_obj.get("text") or "")
                    elif isinstance(sh_obj, (str, int, float)):
                        sh_txt = str(sh_obj)
                    else:
                        sh_txt = ""
                    if sh_txt:
                        if "free" in sh_txt.lower() or "безкоштовн" in sh_txt.lower():
                            free_shipping = True
                        else:
                            m_sh = re.search(r"(\d+(?:[.,]\d{1,2})?)", sh_txt)
                            if m_sh:
                                try:
                                    shipping_val = max(shipping_val, float(m_sh.group(1).replace(",", ".")))
                                except ValueError:
                                    pass

            if is_choice and "choice" not in store_name.lower():
                store_name = f"{store_name} (Choice)"

            eval_obj = item.get("evaluation") or {}
            rating = parse_price_value(str(eval_obj.get("starRating") or item.get("starRating") or ""))
            if rating is not None and rating > 5.0:
                rating = 5.0

            trade_obj = item.get("trade") or {}
            orders = 0
            m_ord = re.search(r"([\d,]+)", str(trade_obj.get("tradeDesc") or item.get("orders") or ""))
            if m_ord:
                orders = int(m_ord.group(1).replace(",", ""))

            img_obj = item.get("image") or {}
            img_url = str(img_obj.get("imgUrl") or "")
            if img_url.startswith("//"):
                img_url = f"https:{img_url}"

            offers.append(
                {
                    "offer_id": f"ali_{route_country.lower()}_{pid}",
                    "task_id": task_id,
                    "channel": "aliexpress",
                    "route_country": route_country,
                    "store_name": store_name,
                    "trust_tier": 1 if (is_official or is_choice) else 2,
                    "title": title,
                    "url": f"https://www.aliexpress.com/item/{pid}.html",
                    "image_url": img_url,
                    "price_raw": price_val,
                    "currency": item_cur,
                    "shipping_raw": round(shipping_val, 2),
                    "raw_price_snippet": snippet,
                    "raw_condition": "New",
                    "in_stock": True,
                    "delivery_days": 14 if route_country == "UA" else 18,
                    "warranty_months": 12,
                    "seller_rating": rating,
                    "orders_or_reviews": orders,
                    "specs": {"free_shipping": free_shipping, "is_choice": is_choice},
                }
            )

    # Fallback HTML /item/<id>.html anchors if JSON missing
    if not offers:
        dom = parse_dom(html_text)
        for a in dom.find_all("a", predicate=lambda n: "/item/" in n.attr("href")):
            href = a.attr("href").strip()
            m_pid = re.search(r"/item/(\d+)\.html", href)
            if not m_pid:
                continue
            pid = m_pid.group(1)
            if pid in seen_ids:
                continue
            raw_card_text = a.get_text(" ", strip=True)
            if len(raw_card_text) < 6:
                continue
            card_currency = currency
            shown_price: Optional[float] = None
            m_uah_pre = re.search(
                r"(?:UAH|₴)\s*(\d[\d,\s\u00a0]*(?:[.,]\d{1,2})?)",
                raw_card_text,
                re.IGNORECASE,
            )
            m_uah_post = re.search(
                r"(\d[\d,\s\u00a0]*(?:[.,]\d{1,2})?)\s*(?:грн\.?|₴|UAH)\b",
                raw_card_text,
                re.IGNORECASE,
            )
            m_usd = re.search(
                r"(?:US\s*\$|\$|USD)\s*(\d[\d,\s\u00a0]*(?:[.,]\d{1,2})?)",
                raw_card_text,
                re.IGNORECASE,
            )
            m_eur = re.search(
                r"(?:€|EUR)\s*(\d[\d,\s\u00a0]*(?:[.,]\d{1,2})?)",
                raw_card_text,
                re.IGNORECASE,
            )
            if m_uah_pre:
                shown_price = parse_price_value(m_uah_pre.group(1))
                card_currency = "UAH"
            elif m_uah_post:
                shown_price = parse_price_value(m_uah_post.group(1))
                card_currency = "UAH"
            elif m_usd:
                shown_price = parse_price_value(m_usd.group(1))
                card_currency = "USD"
            elif m_eur:
                shown_price = parse_price_value(m_eur.group(1))
                card_currency = "EUR"
            if shown_price is None or shown_price <= 0:
                continue

            low_card = raw_card_text.lower()
            is_free_ship = any(
                k in low_card for k in ("free shipping", "free delivery", "безкоштовна доставка", "безкошт")
            )
            shipping_val = 0.0
            if not is_free_ship:
                m_ship = re.search(
                    r"(?:\+\s*)?(?:shipping|delivery|доставка|економ)\s*:?\s*(?:us\s*\$|\$|€|eur|usd|uah|₴)?\s*(\d[\d\s\u00a0]*(?:[.,]\d{1,2})?)",
                    raw_card_text,
                    re.IGNORECASE,
                )
                if m_ship:
                    sh_parsed = parse_price_value(m_ship.group(1))
                    if sh_parsed is not None and sh_parsed > 0:
                        shipping_val = sh_parsed
            specs: dict[str, Any] = {"free_shipping": is_free_ship}
            m_welcome = re.search(
                r"New\s+shoppers\s*(?:save|-)\s*(?:US\s*\$|\$)\s*(\d+(?:[.,]\d{1,2})?)",
                raw_card_text,
                re.IGNORECASE,
            )
            if m_welcome and card_currency == "USD":
                welcome_disc = float(m_welcome.group(1).replace(",", "."))
                est_existing = round(shown_price * 1.08, 2)
                price_val = shown_price
                raw_price_snippet = (
                    f"US ${shown_price:.2f} (Welcome Deal; ~${est_existing:.2f} існуючий акаунт до купонів)"
                )
                specs["welcome_price_usd"] = shown_price
                specs["welcome_discount_usd"] = welcome_disc
                specs["est_existing_price_usd"] = est_existing
                specs["is_welcome_deal_detected"] = True
            else:
                price_val = shown_price
                if card_currency == "UAH":
                    raw_price_snippet = f"{price_val:.2f} UAH"
                elif card_currency == "EUR":
                    raw_price_snippet = f"€{price_val:.2f}"
                else:
                    raw_price_snippet = f"US ${price_val:.2f}"

            # Clean title before price / UI chrome ("US $...", "UAH ...", "₴...", "See preview", "Similar items")
            clean_title = re.split(
                r"\s+(?:US\s*\$|\$|€|UAH|₴|See preview|Similar items|\d[\d\s\u00a0.,]*\s*(?:грн|₴)|\d[\d,]*\+?\s*(?:sold|продано))\b",
                raw_card_text,
                maxsplit=1,
                flags=re.IGNORECASE,
            )[0].strip()
            if len(clean_title) < 6:
                clean_title = raw_card_text[:120].strip()

            m_sold = re.search(r"(\d[\d,]*)\+?\s*(?:sold|продано)", raw_card_text, re.IGNORECASE)
            orders_cnt = int(m_sold.group(1).replace(",", "")) if m_sold else 0
            m_rating = (
                re.search(r"(?:^|\s)([45](?:\.\d)?)\s*[·•★*]?\s*\d[\d,]*\+?\s*(?:sold|продано)", raw_card_text, re.IGNORECASE)
                or re.search(r"\d[\d,]*\+?\s*(?:sold|продано)\s*[·•|]?\s*([45]\.\d)\b", raw_card_text, re.IGNORECASE)
                or re.search(r"(?:^|\s)([45]\.\d)\s*★", raw_card_text)
            )
            rating_val = float(m_rating.group(1)) if m_rating else None

            img_node = a.find("img")
            img_url = ""
            if img_node:
                raw_src = (img_node.attr("src") or img_node.attr("data-src") or "").strip()
                if raw_src.startswith("//"):
                    img_url = f"https:{raw_src}"
                elif raw_src.startswith("http"):
                    img_url = raw_src

            seen_ids.add(pid)
            offers.append(
                {
                    "offer_id": f"ali_{route_country.lower()}_{pid}",
                    "task_id": task_id,
                    "channel": "aliexpress",
                    "route_country": route_country,
                    "store_name": "AliExpress Store",
                    "trust_tier": 2,
                    "title": clean_title,
                    "url": f"https://www.aliexpress.com/item/{pid}.html",
                    "image_url": img_url,
                    "price_raw": price_val,
                    "currency": card_currency,
                    "shipping_raw": round(shipping_val, 2),
                    "raw_price_snippet": raw_price_snippet,
                    "raw_condition": "New",
                    "in_stock": True,
                    "delivery_days": 14,
                    "warranty_months": 12,
                    "seller_rating": rating_val,
                    "orders_or_reviews": orders_cnt,
                    "specs": specs,
                }
            )

    if not offers:
        return [], _make_manual_link(
            task,
            channel="aliexpress",
            route_country=route_country,
            currency=currency,
            reason_status="PARSE_JSON_MISSING",
            direct_search_url=search_url,
        )
    return offers, None


_ALIEXPRESS_LOCK = threading.Lock()
_ALIEXPRESS_LAST_TS = 0.0
_APIFY_TOKEN_CACHE: Optional[str] = None
_APIFY_LOW_BALANCE = False


def _get_apify_token() -> str:
    global _APIFY_TOKEN_CACHE
    if _APIFY_TOKEN_CACHE is not None:
        return _APIFY_TOKEN_CACHE
    tok = os.environ.get("APIFY_TOKEN", "").strip()
    if not tok:
        sd = Path(__file__).resolve().parent
        env_vars = _load_dotenv_vars([sd, sd.parent, Path.cwd()])
        tok = env_vars.get("APIFY_TOKEN", "").strip()
    _APIFY_TOKEN_CACHE = tok
    return tok


def check_apify_balance(token: str, timeout: float = 10.0) -> Optional[dict[str, Any]]:
    if not token:
        return None
    url = f"https://api.apify.com/v2/users/me/limits?token={urllib.parse.quote(token)}"
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout, context=ssl.create_default_context()) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace")).get("data") or {}
        limits = data.get("limits") or {}
        current = data.get("current") or {}
        max_usd = float(limits.get("maxMonthlyUsageUsd") or 5.0)
        used_usd = float(current.get("monthlyUsageUsd") or 0.0)
        rem_usd = round(max(0.0, max_usd - used_usd), 2)
        reset_at = str(data.get("monthlyUsageCycle", {}).get("endAt") or "")[:10]
        return {"max_usd": max_usd, "used_usd": round(used_usd, 2), "remaining_usd": rem_usd, "reset_at": reset_at}
    except Exception:
        return None


def _harvest_aliexpress_via_apify(
    task: dict[str, Any],
    query: str,
    token: str,
    *,
    timeout: float = 60.0,
) -> list[dict[str, Any]]:
    actor_id = os.environ.get("APIFY_ALIEXPRESS_ACTOR", "pintostudio~aliexpress-product-search").strip()
    endpoint = f"https://api.apify.com/v2/acts/{actor_id}/run-sync-get-dataset-items?token={urllib.parse.quote(token)}&timeout=55"
    payload = json.dumps({"query": query, "search": query, "maxItems": 30, "country": "UA", "currency": "USD"}).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=payload,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout, context=ssl.create_default_context()) as resp:
        items = json.loads(resp.read().decode("utf-8", errors="replace"))
    if not isinstance(items, list):
        return []
    offers: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    task_id = task.get("task_id", "")
    for it in items:
        if not isinstance(it, dict):
            continue
        raw_url = str(it.get("url") or it.get("productUrl") or it.get("link") or "")
        m_id = re.search(r"/item/(\d+)\.html", raw_url)
        pid = str(it.get("productId") or it.get("id") or (m_id.group(1) if m_id else ""))
        if not pid or pid in seen_ids:
            continue
        title = str(it.get("title") or it.get("subject") or it.get("name") or "").strip()
        price_val = parse_price_value(str(it.get("price") or it.get("salePrice") or it.get("minPrice") or ""))
        if not title or price_val is None or price_val <= 0:
            continue
        seen_ids.add(pid)
        sold = 0
        m_s = re.search(r"(\d[\d,]*)", str(it.get("orders") or it.get("sold") or it.get("tradeCount") or "0"))
        if m_s:
            sold = int(m_s.group(1).replace(",", ""))
        rating = None
        try:
            r_raw = it.get("rating") or it.get("starRating") or it.get("averageStar")
            if r_raw is not None:
                rating = float(r_raw)
        except Exception:
            pass
        offers.append(
            {
                "offer_id": f"ali_ua_{pid}",
                "task_id": task_id,
                "channel": "aliexpress",
                "route_country": "UA",
                "store_name": str(it.get("storeName") or "AliExpress (Apify)"),
                "trust_tier": 2,
                "title": title,
                "url": f"https://www.aliexpress.com/item/{pid}.html",
                "image_url": str(it.get("image") or it.get("imageUrl") or ""),
                "price_raw": price_val,
                "currency": "USD",
                "shipping_raw": 0.0,
                "raw_price_snippet": f"US ${price_val:.2f}",
                "raw_condition": "New",
                "in_stock": True,
                "delivery_days": 14,
                "warranty_months": 12,
                "seller_rating": rating,
                "orders_or_reviews": sold,
                "specs": {"source": "apify"},
            }
        )
    return offers


def harvest_aliexpress(
    task: dict[str, Any],
    query: str,
    *,
    use_chrome: bool = False,
    chrome_path: Optional[str] = None,
    timeout: float = 20.0,
    max_pages: int = 1,
    page_delay_sec: Optional[float] = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    global _ALIEXPRESS_LAST_TS, _APIFY_LOW_BALANCE
    eff_pages = clamp_max_pages(max_pages)
    sort_by = task.get("aliexpress_sort")
    base_url = build_aliexpress_search_url(query, sort_by=str(sort_by) if sort_by else None)
    apify_token = _get_apify_token()
    apify_first = os.environ.get("OMNI_APIFY_FIRST", "0").strip().lower() in ("1", "true", "yes")
    if apify_first and apify_token and not _APIFY_LOW_BALANCE:
        try:
            apify_offers = _harvest_aliexpress_via_apify(task, query, apify_token)
            if apify_offers:
                return apify_offers, []
        except Exception as exc:
            print(f"[apify] AliExpress fallback to local HTTP ({exc})", file=sys.stderr)

    cookies = {"aep_usuc_f": "site=glo&c_tp=USD&region=UA&b_locale=en_US"}
    all_offers: list[dict[str, Any]] = []
    manual_links: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_urls: set[str] = set()

    raw_prof = (_ACTIVE_CHROME_PROFILE or os.environ.get("OMNI_CHROME_PROFILE_DIR", "")).strip()
    profile_locked = bool(use_chrome and chrome_path and raw_prof and _is_chrome_profile_locked(raw_prof))
    profile_dir = _resolve_chrome_profile_dir() if (use_chrome and chrome_path) else None
    # When using a logged-in Chrome profile, stay strictly on page 1 (40-60 items/query)
    # and use slow human-paced 12-20s intervals so we never stress the user's session.
    ali_pages = 1 if profile_dir else eff_pages
    for page in range(1, ali_pages + 1):
        if page >= 2:
            _sleep_before_next_page("aliexpress", page_delay_sec)

        url = build_paginated_search_url("aliexpress", base_url, page)
        with _ALIEXPRESS_LOCK:
            if page_delay_sec is None:
                now = time.monotonic()
                if profile_dir:
                    d_min = float(os.environ.get("OMNI_ALI_SLOW_DELAY_MIN", "12") or 12)
                    d_max = float(os.environ.get("OMNI_ALI_SLOW_DELAY_MAX", "20") or 20)
                    delay_target = random.uniform(min(d_min, d_max), max(d_min, d_max))
                else:
                    delay_target = random.uniform(5.5, 8.5)
                if _ALIEXPRESS_LAST_TS > 0.0:
                    wait_s = (_ALIEXPRESS_LAST_TS + delay_target) - now
                    if wait_s > 0:
                        time.sleep(wait_s)
            _ALIEXPRESS_LAST_TS = time.monotonic()

            # Prefer the user's logged-in local Chrome profile (real UA account prices + fewer x5sec blocks)
            if page == 1 and profile_dir and chrome_path:
                chrome_body = _dump_dom_with_chrome(
                    chrome_path,
                    url,
                    timeout=max(25.0, timeout),
                    user_data_dir=profile_dir,
                )
                if chrome_body:
                    if is_antibot_challenge(200, chrome_body):
                        manual_links.append(
                            _make_manual_link(
                                task,
                                channel="aliexpress",
                                route_country="UA",
                                currency="USD",
                                reason_status="ANTIBOT_CHROME_PROFILE",
                                direct_search_url=url,
                            )
                        )
                        break
                    p_offs, p_ml = parse_aliexpress_html(chrome_body, task, url)
                    added_p = _dedup_append_offers(all_offers, p_offs, seen_ids, seen_urls)
                    if added_p > 0:
                        continue
                    if p_ml and "ANTIBOT" in str(p_ml.get("reason_status") or ""):
                        manual_links.append(p_ml)
                        break

            try:
                sc, body, final_url = http_get(
                    url,
                    cookies=cookies,
                    accept_language="en-US,en;q=0.9",
                    timeout=timeout,
                )
            except Exception as exc:
                if page == 1:
                    manual_links.append(
                        _make_manual_link(
                            task,
                            channel="aliexpress",
                            route_country="UA",
                            currency="USD",
                            reason_status="HTTP_ERROR",
                            direct_search_url=url,
                            note=str(exc),
                        )
                    )
                break

        if is_antibot_challenge(sc, body):
            if page == 1 and sc not in (403, 429, 503) and use_chrome and chrome_path:
                chrome_body = _dump_dom_with_chrome(chrome_path, url, timeout=max(20.0, timeout))
                if chrome_body and not is_antibot_challenge(200, chrome_body):
                    page_offers, mlink = parse_aliexpress_html(chrome_body, task, url)
                    added = _dedup_append_offers(all_offers, page_offers, seen_ids, seen_urls)
                    if added > 0:
                        continue
            if page == 1:
                manual_links.append(
                    _make_manual_link(
                        task,
                        channel="aliexpress",
                        route_country="UA",
                        currency="USD",
                        reason_status=f"ANTIBOT_HTTP_{sc}",
                        direct_search_url=final_url or url,
                    )
                )
            break

        page_offers, mlink = parse_aliexpress_html(body, task, url)
        if not page_offers and page == 1 and use_chrome and chrome_path and not (
            mlink and "ANTIBOT" in str(mlink.get("reason_status") or "")
        ):
            chrome_body = _dump_dom_with_chrome(chrome_path, url, timeout=max(20.0, timeout))
            if chrome_body and not is_antibot_challenge(200, chrome_body):
                page_offers, mlink = parse_aliexpress_html(chrome_body, task, url)

        if mlink and "ANTIBOT" in str(mlink.get("reason_status") or ""):
            if page == 1:
                manual_links.append(mlink)
            break

        added = _dedup_append_offers(all_offers, page_offers, seen_ids, seen_urls)
        if added == 0:
            if page == 1 and mlink:
                manual_links.append(mlink)
            break

    if not all_offers and not apify_first and apify_token and not _APIFY_LOW_BALANCE:
        try:
            apify_offers = _harvest_aliexpress_via_apify(task, query, apify_token)
            if apify_offers:
                return apify_offers, []
        except Exception as exc:
            print(f"[apify] AliExpress fallback failed ({exc})", file=sys.stderr)

    if profile_locked:
        if all_offers:
            for off in all_offers:
                sp = dict(off.get("specs") or {})
                sp["chrome_profile_locked_fallback"] = True
                off["specs"] = sp
        else:
            if manual_links:
                manual_links[0]["reason_status"] = "CHROME_PROFILE_LOCKED"
                manual_links[0]["breakeven_hint_uk"] = (
                    "Закрий вікно Chrome Hub (OPEN_OMNI_CHROME.bat) перед сканом для реальних цін AliExpress"
                )
            else:
                manual_links.append(
                    _make_manual_link(
                        task,
                        channel="aliexpress",
                        route_country="UA",
                        currency="USD",
                        reason_status="CHROME_PROFILE_LOCKED",
                        direct_search_url=base_url,
                        note="Закрий вікно Chrome Hub перед сканом",
                    )
                )

    return all_offers, manual_links


# ---------------------------------------------------------------------------
# Europe: Idealo.de, Ceneo.pl, Amazon.de
# ---------------------------------------------------------------------------

def build_idealo_search_url(query: str) -> str:
    return f"https://www.idealo.de/preisvergleich/MainSearchProductCategory.html?q={urllib.parse.quote_plus(query)}"


def parse_idealo_html(html_text: str, task: dict[str, Any], search_url: str) -> tuple[list[dict[str, Any]], Optional[dict[str, Any]]]:
    if not html_text or is_antibot_challenge(200, html_text):
        return [], _make_manual_link(
            task,
            channel="idealo_de",
            route_country="DE",
            currency="EUR",
            reason_status="ANTIBOT_CLOUDFLARE_OR_DATADOME",
            direct_search_url=search_url,
        )

    dom = parse_dom(html_text)
    cards = dom.find_all(
        tags=("div", "article", "li"),
        predicate=lambda n: (
            "sr-resultItemTile" in n.attrs.get("class", "")
            or "sr-resultList__item" in n.attrs.get("class", "")
            or "sr-resultItem" in n.attrs.get("class", "")
            or n.attr("data-testid") == "resultItem"
        ),
    )
    if not cards:
        cards = dom.find_all(
            tags=("div", "article", "li"),
            predicate=lambda n: (
                "€" in n.get_text(" ", strip=True)
                and bool(n.find("a", predicate=lambda a: bool(a.attr("href"))))
                and 15 < len(n.get_text(" ", strip=True)) < 500
            ),
        )

    offers: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    task_id = task.get("task_id", "")

    for idx, card in enumerate(cards):
        a_el = card.find(
            "a",
            predicate=lambda a: (
                "sr-resultItemLink" in a.attrs.get("class", "")
                or "sr-resultItemTile__link" in a.attrs.get("class", "")
                or bool(a.attr("href"))
            ),
        )
        if not a_el:
            continue
        href = a_el.attr("href").strip()
        title_el = card.find(predicate=lambda n: n.attr("data-testid") == "product-title") or a_el
        title = title_el.get_text(" ", strip=True)
        if not href or len(title) < 4:
            continue
        full_url = f"https://www.idealo.de{href}" if href.startswith("/") else href
        if not is_direct_product_url(full_url, "idealo_de") or full_url in seen_urls:
            continue

        raw_snippet = ""
        price_el = card.find(
            predicate=lambda n: (
                n.attr("data-testid") == "price"
                or "sr-detailedPriceInfo__price" in n.attrs.get("class", "")
                or "sr-resultItemTile__price" in n.attrs.get("class", "")
            )
        )
        if price_el:
            raw_snippet = price_el.get_text(" ", strip=True)
        if not raw_snippet:
            for node in card.find_all(("span", "div", "strong", "a")):
                nt = node.get_text(" ", strip=True)
                if "€" in nt and re.search(r"\d", nt) and len(nt) <= 45:
                    raw_snippet = nt
                    break

        m_eur = re.search(r"(\d+(?:\.\d{3})*(?:,\d{1,2})?)\s*€", raw_snippet)
        if m_eur:
            try:
                price_val: Optional[float] = float(m_eur.group(1).replace(".", "").replace(",", "."))
            except ValueError:
                price_val = parse_price_value(raw_snippet)
        else:
            price_val = parse_price_value(raw_snippet)
        if price_val is None or price_val <= 0:
            continue

        seen_urls.add(full_url)
        offer_hash = hashlib.sha1(full_url.encode("utf-8")).hexdigest()[:10]
        offers.append(
            {
                "offer_id": f"idealo_de_{offer_hash}_{idx}",
                "task_id": task_id,
                "channel": "idealo_de",
                "route_country": "DE",
                "store_name": "Idealo.de Catalog",
                "trust_tier": 1,
                "title": title,
                "url": full_url,
                "image_url": "",
                "price_raw": price_val,
                "currency": "EUR",
                "shipping_raw": 0.0,
                "raw_price_snippet": raw_snippet,
                "raw_condition": "Neu",
                "in_stock": True,
                "delivery_days": 8,
                "warranty_months": 24,
                "specs": {},
            }
        )

    if not offers:
        return [], _make_manual_link(
            task,
            channel="idealo_de",
            route_country="DE",
            currency="EUR",
            reason_status="EMPTY_DOM_OR_ANTIBOT",
            direct_search_url=search_url,
        )
    return offers, None


def harvest_idealo_de(task: dict[str, Any], query: str, *, timeout: float = 15.0) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    url = build_idealo_search_url(query)
    try:
        sc, body, final_url = http_get(
            url,
            referer="https://www.idealo.de/",
            accept_language="de-DE,de;q=0.9,en-US;q=0.8,en;q=0.7",
            timeout=timeout,
        )
    except Exception as exc:
        return [], [
            _make_manual_link(
                task,
                channel="idealo_de",
                route_country="DE",
                currency="EUR",
                reason_status="HTTP_ERROR",
                direct_search_url=url,
                note=str(exc),
            )
        ]

    if is_antibot_challenge(sc, body):
        return [], [
            _make_manual_link(
                task,
                channel="idealo_de",
                route_country="DE",
                currency="EUR",
                reason_status=f"ANTIBOT_HTTP_{sc}",
                direct_search_url=final_url or url,
            )
        ]

    offers, mlink = parse_idealo_html(body, task, url)
    return offers, ([mlink] if mlink else [])


def build_ceneo_search_url(query: str) -> str:
    return f"https://www.ceneo.pl/;szukaj-{urllib.parse.quote_plus(query)}"


def parse_ceneo_html(html_text: str, task: dict[str, Any], search_url: str) -> tuple[list[dict[str, Any]], Optional[dict[str, Any]]]:
    if not html_text or is_antibot_challenge(200, html_text):
        return [], _make_manual_link(
            task,
            channel="ceneo_pl",
            route_country="PL",
            currency="PLN",
            reason_status="ANTIBOT_CLOUDFLARE_OR_DATADOME",
            direct_search_url=search_url,
        )

    dom = parse_dom(html_text)
    cards = dom.find_all(
        tags=("div", "article"),
        predicate=lambda n: (
            n.has_class("cat-prod-row")
            or n.has_class("js_category-list-item")
            or n.has_class("cat-prod-box")
            or bool(n.attr("data-pid"))
        ),
    )
    offers: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    task_id = task.get("task_id", "")

    for idx, card in enumerate(cards):
        a_el = card.find(
            "a",
            predicate=lambda a: a.has_class("go-to-product") or bool(a.attr("href")),
        )
        if not a_el:
            continue
        href = a_el.attr("href").strip()
        title = a_el.get_text(" ", strip=True)
        if not href or len(title) < 4:
            continue
        full_url = f"https://www.ceneo.pl{href}" if href.startswith("/") else href
        if not is_direct_product_url(full_url, "ceneo_pl") or full_url in seen_urls:
            continue

        raw_snippet = ""
        for node in card.find_all(("span", "div", "strong", "a")):
            nt = node.get_text(" ", strip=True)
            if ("zł" in nt.lower() or "pln" in nt.lower()) and re.search(r"\d", nt) and len(nt) <= 45:
                raw_snippet = nt
                break
        price_val = parse_price_value(raw_snippet)
        if price_val is None or price_val <= 0:
            continue

        seen_urls.add(full_url)
        pid = card.attr("data-pid").strip()
        offer_id = f"ceneo_pl_{pid}" if pid else f"ceneo_pl_{hashlib.sha1(full_url.encode('utf-8')).hexdigest()[:10]}_{idx}"
        offers.append(
            {
                "offer_id": offer_id,
                "task_id": task_id,
                "channel": "ceneo_pl",
                "route_country": "PL",
                "store_name": "Ceneo.pl Catalog",
                "trust_tier": 1,
                "title": title,
                "url": full_url,
                "image_url": "",
                "price_raw": price_val,
                "currency": "PLN",
                "shipping_raw": 0.0,
                "raw_price_snippet": raw_snippet,
                "raw_condition": "Nowy",
                "in_stock": True,
                "delivery_days": 6,
                "warranty_months": 24,
                "specs": {},
            }
        )

    if not offers:
        return [], _make_manual_link(
            task,
            channel="ceneo_pl",
            route_country="PL",
            currency="PLN",
            reason_status="EMPTY_DOM_OR_ANTIBOT",
            direct_search_url=search_url,
        )
    return offers, None


def harvest_ceneo_pl(task: dict[str, Any], query: str, *, timeout: float = 15.0) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    url = build_ceneo_search_url(query)
    try:
        sc, body, final_url = http_get(
            url,
            referer="https://www.ceneo.pl/",
            accept_language="pl-PL,pl;q=0.9,en-US;q=0.8,en;q=0.7",
            timeout=timeout,
        )
    except Exception as exc:
        return [], [
            _make_manual_link(
                task,
                channel="ceneo_pl",
                route_country="PL",
                currency="PLN",
                reason_status="HTTP_ERROR",
                direct_search_url=url,
                note=str(exc),
            )
        ]

    if is_antibot_challenge(sc, body):
        return [], [
            _make_manual_link(
                task,
                channel="ceneo_pl",
                route_country="PL",
                currency="PLN",
                reason_status=f"ANTIBOT_HTTP_{sc}",
                direct_search_url=final_url or url,
            )
        ]

    offers, mlink = parse_ceneo_html(body, task, url)
    return offers, ([mlink] if mlink else [])


def build_amazon_de_search_url(query: str) -> str:
    return f"https://www.amazon.de/s?k={urllib.parse.quote_plus(query)}"


def parse_amazon_de_html(html_text: str, task: dict[str, Any], search_url: str) -> tuple[list[dict[str, Any]], Optional[dict[str, Any]]]:
    if not html_text or is_antibot_challenge(200, html_text):
        return [], _make_manual_link(
            task,
            channel="amazon_de",
            route_country="DE",
            currency="EUR",
            reason_status="ANTIBOT_AMAZON_CAPTCHA",
            direct_search_url=search_url,
        )

    dom = parse_dom(html_text)
    cards = dom.find_all("div", attrs={"data-component-type": "s-search-result"})
    offers: list[dict[str, Any]] = []
    seen_asins: set[str] = set()
    task_id = task.get("task_id", "")

    for card in cards:
        asin = card.attr("data-asin").strip()
        if not asin or asin in seen_asins:
            continue
        h2_candidates = card.find_all("h2")
        h2_el = None
        for cand in h2_candidates:
            if cand.find("a", predicate=lambda a: bool(a.attr("href"))):
                h2_el = cand
                break
        if not h2_el and h2_candidates:
            h2_el = max(h2_candidates, key=lambda c: len(c.get_text(" ", strip=True)))
        title = h2_el.get_text(" ", strip=True) if h2_el else ""
        if len(title) < 4:
            continue
        link_el = (h2_el.find("a", predicate=lambda a: bool(a.attr("href"))) if h2_el else None) or card.find(
            "a", predicate=lambda a: "/dp/" in a.attr("href")
        )
        href = link_el.attr("href").strip() if link_el else f"/dp/{asin}"
        full_url = f"https://www.amazon.de{href}" if href.startswith("/") else href
        if not is_direct_product_url(full_url, "amazon_de"):
            full_url = f"https://www.amazon.de/dp/{asin}"

        raw_snippet = ""
        offscreen = card.find("span", predicate=lambda n: n.has_class("a-offscreen"))
        if offscreen:
            raw_snippet = offscreen.get_text(" ", strip=True)
        price_val = parse_price_value(raw_snippet)
        if price_val is None or price_val <= 0:
            whole = card.find(predicate=lambda n: n.has_class("a-price-whole"))
            frac = card.find(predicate=lambda n: n.has_class("a-price-fraction"))
            if whole:
                w = re.sub(r"[^\d]", "", whole.get_text("", strip=True))
                f = re.sub(r"[^\d]", "", frac.get_text("", strip=True)) if frac else "00"
                if w:
                    price_val = float(f"{w}.{f or '00'}")
                    raw_snippet = f"{price_val:.2f} €"

        if price_val is None or price_val <= 0:
            continue

        img_node = card.find("img", predicate=lambda n: n.has_class("s-image")) or card.find("img")
        amz_img_url = ""
        if img_node:
            raw_src = (img_node.attr("src") or img_node.attr("data-src") or "").strip()
            if raw_src.startswith("http"):
                amz_img_url = raw_src

        seen_asins.add(asin)
        offers.append(
            {
                "offer_id": f"amz_de_{asin}",
                "task_id": task_id,
                "channel": "amazon_de",
                "route_country": "DE",
                "store_name": "Amazon DE",
                "trust_tier": 1,
                "title": title,
                "url": full_url,
                "image_url": amz_img_url,
                "price_raw": price_val,
                "currency": "EUR",
                "shipping_raw": 25.0,
                "raw_price_snippet": raw_snippet,
                "raw_condition": "New",
                "in_stock": True,
                "delivery_days": 8,
                "warranty_months": 24,
                "specs": {"asin": asin},
            }
        )

    if not offers:
        return [], _make_manual_link(
            task,
            channel="amazon_de",
            route_country="DE",
            currency="EUR",
            reason_status="EMPTY_DOM_OR_CAPTCHA",
            direct_search_url=search_url,
        )
    return offers, None


_AMAZON_DE_LOCK = threading.Lock()


def harvest_amazon_de(
    task: dict[str, Any],
    query: str,
    *,
    use_chrome: bool = False,
    chrome_path: Optional[str] = None,
    timeout: float = 15.0,
    max_pages: int = 1,
    page_delay_sec: Optional[float] = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    eff_pages = clamp_max_pages(max_pages)
    base_url = build_amazon_de_search_url(query)
    all_offers: list[dict[str, Any]] = []
    manual_links: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_urls: set[str] = set()

    for page in range(1, eff_pages + 1):
        if page >= 2:
            _sleep_before_next_page("amazon_de", page_delay_sec)

        url = build_paginated_search_url("amazon_de", base_url, page)
        body = ""
        final_url = url
        if use_chrome and chrome_path:
            body = _dump_dom_with_chrome(chrome_path, url, timeout=max(20.0, timeout))
        if not body:
            with _AMAZON_DE_LOCK:
                try:
                    sc, body, final_url = http_get(
                        url,
                        referer="https://www.amazon.de/",
                        accept_language="de-DE,de;q=0.9,en-US;q=0.8,en;q=0.7",
                        timeout=timeout,
                    )
                except Exception as exc:
                    if page == 1:
                        manual_links.append(
                            _make_manual_link(
                                task,
                                channel="amazon_de",
                                route_country="DE",
                                currency="EUR",
                                reason_status="HTTP_ERROR",
                                direct_search_url=url,
                                note=str(exc),
                            )
                        )
                    break

            if is_antibot_challenge(sc, body):
                if page == 1:
                    manual_links.append(
                        _make_manual_link(
                            task,
                            channel="amazon_de",
                            route_country="DE",
                            currency="EUR",
                            reason_status=f"ANTIBOT_HTTP_{sc}",
                            direct_search_url=final_url or url,
                        )
                    )
                break

        page_offers, mlink = parse_amazon_de_html(body, task, final_url or url)
        if mlink and "ANTIBOT" in str(mlink.get("reason_status") or ""):
            if page == 1:
                manual_links.append(mlink)
            break

        added = _dedup_append_offers(all_offers, page_offers, seen_ids, seen_urls)
        if added == 0:
            if page == 1 and mlink:
                manual_links.append(mlink)
            break

    return all_offers, manual_links


# ---------------------------------------------------------------------------
# Sprint 23: Declarative EU & Global Marketplace Engine (Zero-Duplication)
# ---------------------------------------------------------------------------

_INTERACTIVE_BROWSER_ENABLED: bool = os.environ.get("OMNI_INTERACTIVE_BROWSER", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)

DECLARATIVE_MARKETPLACES: dict[str, dict[str, Any]] = {
    "temu": {
        "store_name": "Temu",
        "base_url": "https://www.temu.com",
        "search_template": "https://www.temu.com/search_result.html?search_key={q}",
        "domain_markers": ("temu.com",),
        "currency": "USD",
        "route_country": "CN",
        "trust_tier": 2,
        "delivery_days": 10,
        "lang": "en",
        "needs_interactive": True,
        "product_href_re": r"(?:/goods\.html|/[^/]+-g-\d+\.html)",
    },
    "zalando_de": {
        "store_name": "Zalando.de (NP Shopping DE)",
        "base_url": "https://www.zalando.de",
        "search_template": "https://www.zalando.de/herren/?q={q}&order=sale",
        "domain_markers": ("zalando.de",),
        "currency": "EUR",
        "route_country": "DE",
        "trust_tier": 1,
        "delivery_days": 8,
        "lang": "de",
        "needs_interactive": True,
        "product_href_re": r"\.html(?:$|\?)",
    },
    "zalando_pl": {
        "store_name": "Zalando.pl (NP Shopping PL)",
        "base_url": "https://www.zalando.pl",
        "search_template": "https://www.zalando.pl/mezczyzni/?q={q}&order=sale",
        "domain_markers": ("zalando.pl",),
        "currency": "PLN",
        "route_country": "PL",
        "trust_tier": 1,
        "delivery_days": 6,
        "lang": "pl",
        "needs_interactive": True,
        "product_href_re": r"\.html(?:$|\?)",
    },
    "zalando_lounge": {
        "store_name": "Lounge by Zalando (DE Outlet)",
        "base_url": "https://www.zalando-lounge.de",
        "search_template": "https://www.zalando-lounge.de/campaigns?q={q}",
        "domain_markers": ("zalando-lounge.de", "zalando-lounge.pl", "lounge by zalando"),
        "currency": "EUR",
        "route_country": "DE",
        "trust_tier": 1,
        "delivery_days": 10,
        "lang": "de",
        "needs_interactive": True,
        "product_href_re": r"/(?:campaigns|articles)/",
    },
    "modivo_pl": {
        "store_name": "Modivo.pl (NP Shopping PL)",
        "base_url": "https://modivo.pl",
        "search_template": "https://modivo.pl/c/mezczyzni?q={q}&sort=discount_desc",
        "domain_markers": ("modivo.pl", "modivo.ua"),
        "currency": "PLN",
        "route_country": "PL",
        "trust_tier": 1,
        "delivery_days": 6,
        "lang": "pl",
        "needs_interactive": False,
        "product_href_re": r"/p/",
    },
    "eobuwie_pl": {
        "store_name": "Eobuwie.pl (NP Shopping PL)",
        "base_url": "https://eobuwie.com.pl",
        "search_template": "https://eobuwie.com.pl/c/meskie?q={q}&sort=discount_desc",
        "domain_markers": ("eobuwie.com.pl", "eobuv.com.ua"),
        "currency": "PLN",
        "route_country": "PL",
        "trust_tier": 1,
        "delivery_days": 6,
        "lang": "pl",
        "needs_interactive": False,
        "product_href_re": r"/p/",
    },
    "bergfreunde_de": {
        "store_name": "Bergfreunde.de (NP Shopping DE)",
        "base_url": "https://www.bergfreunde.de",
        "search_template": "https://www.bergfreunde.de/suche/?searchparam={q}&gender=maenner",
        "domain_markers": ("bergfreunde.de",),
        "currency": "EUR",
        "route_country": "DE",
        "trust_tier": 1,
        "delivery_days": 8,
        "lang": "de",
        "needs_interactive": False,
        "product_href_re": r"bergfreunde\.de/[a-z0-9-]+-[a-z0-9-]+/",
    },
    "bergzeit_de": {
        "store_name": "Bergzeit.de (NP Shopping DE)",
        "base_url": "https://www.bergzeit.de",
        "search_template": "https://www.bergzeit.de/suche/?q={q}",
        "domain_markers": ("bergzeit.de",),
        "currency": "EUR",
        "route_country": "DE",
        "trust_tier": 1,
        "delivery_days": 8,
        "lang": "de",
        "needs_interactive": False,
        "product_href_re": r"/p/",
    },
    "answear_pl": {
        "store_name": "Answear.pl (NP Shopping PL)",
        "base_url": "https://answear.com",
        "search_template": "https://answear.com/k/on?q={q}&sort=discount_desc",
        "domain_markers": ("answear.com", "answear.ua"),
        "currency": "PLN",
        "route_country": "PL",
        "trust_tier": 1,
        "delivery_days": 6,
        "lang": "pl",
        "needs_interactive": False,
        "product_href_re": r"/p/",
    },
    "bestsecret": {
        "store_name": "BestSecret (EU Outlet)",
        "base_url": "https://www.bestsecret.com",
        "search_template": "https://www.bestsecret.com/search.htm?q={q}&gender=MALE",
        "domain_markers": ("bestsecret.com",),
        "currency": "EUR",
        "route_country": "DE",
        "trust_tier": 1,
        "delivery_days": 9,
        "lang": "en",
        "needs_interactive": True,
        "product_href_re": r"/product\.htm",
    },
    "aboutyou_de": {
        "store_name": "AboutYou.de (NP Shopping DE)",
        "base_url": "https://www.aboutyou.de",
        "search_template": "https://www.aboutyou.de/suche?term={q}&category=20202",
        "domain_markers": ("aboutyou.de", "aboutyou.pl"),
        "currency": "EUR",
        "route_country": "DE",
        "trust_tier": 1,
        "delivery_days": 8,
        "lang": "de",
        "needs_interactive": False,
        "product_href_re": r"/p/",
    },
    "asos": {
        "store_name": "ASOS (Direct / EU)",
        "base_url": "https://www.asos.com",
        "search_template": "https://www.asos.com/de/herren/search/?q={q}&sort=pricedesc",
        "domain_markers": ("asos.com",),
        "currency": "EUR",
        "route_country": "DE",
        "trust_tier": 1,
        "delivery_days": 9,
        "lang": "en",
        "needs_interactive": True,
        "product_href_re": r"/prd/\d+",
    },
    "yoox": {
        "store_name": "YOOX (EU Outlet)",
        "base_url": "https://www.yoox.com",
        "search_template": "https://www.yoox.com/de/herren/shoponline?textsearch={q}",
        "domain_markers": ("yoox.com",),
        "currency": "EUR",
        "route_country": "DE",
        "trust_tier": 1,
        "delivery_days": 9,
        "lang": "en",
        "needs_interactive": False,
        "product_href_re": r"/item\.asp|/men/",
    },
    "vinted_pl": {
        "store_name": "Vinted.pl (NWT / Нове з бірками)",
        "base_url": "https://www.vinted.pl",
        "search_template": "https://www.vinted.pl/catalog?search_text={q}&status_ids[]=6&order=price_low_to_high",
        "domain_markers": ("vinted.pl", "vinted.de"),
        "currency": "PLN",
        "route_country": "PL",
        "trust_tier": 2,
        "delivery_days": 7,
        "lang": "pl",
        "needs_interactive": True,
        "product_href_re": r"/items/\d+",
    },
}

_DECL_PRICE_WITH_CUR_RE = re.compile(
    r"(?:(?:€|EUR)\s*(\d[\d\s.,]{0,8})|(\d[\d\s.,]{0,8})\s*(?:€|EUR|zł|PLN|USD|\$|₴|грн))",
    re.I,
)
_DECL_OLD_PRICE_RE = re.compile(
    r"(?:<(?:del|s)\b[^>]*>|(?:old-?price|uvp|rrp|was|regular-?price|original-?price|strikethrough)[^0-9]{0,25})([\d\s.,]{2,10})",
    re.I,
)


def _fetch_via_interactive_browser(
    url: str,
    channel: str,
    *,
    timeout_sec: float = 180.0,
) -> tuple[str, str]:
    """Invoke the local Playwright/CDP interactive bridge (with human CAPTCHA pause) via stdlib subprocess."""
    import tempfile

    tmp_path = Path(tempfile.gettempdir()) / f"omni_ib_{channel}_{abs(hash(url)) % 10_000_000}.html"
    try:
        cmd = [
            sys.executable,
            "-m",
            "omni_agent.core.interactive_browser",
            "--url",
            url,
            "--channel",
            channel,
            "--timeout",
            str(int(timeout_sec)),
            "--out-html",
            str(tmp_path),
        ]
        if _ACTIVE_CHROME_PROFILE:
            cmd.extend(["--profile", _ACTIVE_CHROME_PROFILE])
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_sec + 25.0,
        )
        meta: dict[str, Any] = {}
        for line in reversed((proc.stdout or "").splitlines()):
            line_s = line.strip()
            if line_s.startswith("{") and line_s.endswith("}"):
                try:
                    meta = json.loads(line_s)
                    break
                except Exception:
                    pass
        status = str(meta.get("status") or ("OK" if proc.returncode == 0 else "ERROR"))
        html_out = tmp_path.read_text(encoding="utf-8", errors="ignore") if tmp_path.exists() else ""
        return html_out, status
    except Exception:
        return "", "INTERACTIVE_BRIDGE_ERROR"
    finally:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except Exception:
            pass


def _extract_discount_and_rrp(snippet: str, cur_price: float) -> tuple[Optional[float], Optional[float]]:
    """Extract (original_price_raw, discount_pct) from an HTML snippet containing strikethrough/RRP price."""
    if not snippet or cur_price <= 0:
        return None, None
    m_old = _DECL_OLD_PRICE_RE.search(snippet)
    if m_old:
        orig = parse_price_value(m_old.group(1))
        if orig and orig > cur_price * 1.05 and orig <= cur_price * 6.0:
            pct = round((1.0 - cur_price / orig) * 100.0, 1)
            return orig, pct
    m_pct = re.search(r"-\s*(\d{2})\s*%", snippet)
    if m_pct:
        pct = float(m_pct.group(1))
        if 10.0 <= pct <= 85.0:
            orig = round(cur_price / (1.0 - pct / 100.0), 2)
            return orig, pct
    return None, None


def parse_declarative_marketplace_html(
    html_text: str,
    task: dict[str, Any],
    search_url: str,
    channel: str,
) -> tuple[list[dict[str, Any]], Optional[dict[str, Any]]]:
    """Universal zero-duplication parser for any marketplace in DECLARATIVE_MARKETPLACES."""
    import html as _html_mod

    spec = DECLARATIVE_MARKETPLACES.get(channel)
    if not spec:
        return [], None

    task_id = str(task.get("task_id") or "")
    base_url = spec["base_url"]
    default_cur = spec["currency"]
    route = spec["route_country"]
    store_name = spec["store_name"]
    trust_tier = int(spec.get("trust_tier", 1))
    delivery_days = int(spec.get("delivery_days", 8))

    if not html_text or is_antibot_challenge(200, html_text):
        return [], _make_manual_link(
            task,
            channel=channel,
            route_country=route,
            currency=default_cur,
            reason_status="INTERACTIVE_LOGIN_OR_CAPTCHA",
            direct_search_url=search_url,
        )

    offers: list[dict[str, Any]] = []
    seen_urls: set[str] = set()

    def _add_offer(
        title: str,
        url: str,
        price_val: float,
        currency: str,
        *,
        image_url: str = "",
        orig_price: Optional[float] = None,
        discount_pct: Optional[float] = None,
        source: str = "declarative_dom",
        raw_snippet: str = "",
    ) -> None:
        t_clean = re.sub(r"\s+", " ", _html_mod.unescape(title or "")).strip()
        if len(t_clean) < 4 or price_val <= 0:
            return
        u_clean = (url or "").strip()
        if u_clean.startswith("//"):
            u_clean = f"https:{u_clean}"
        elif u_clean.startswith("/"):
            u_clean = f"{base_url.rstrip('/')}{u_clean}"
        if not u_clean.startswith("http") or u_clean in seen_urls:
            return
        if not is_direct_product_url(u_clean, channel):
            return
        seen_urls.add(u_clean)
        cur_u = (currency or default_cur).strip().upper()
        if cur_u == "€":
            cur_u = "EUR"
        elif cur_u in ("ZŁ", "ZL"):
            cur_u = "PLN"
        elif cur_u == "$":
            cur_u = "USD"
        oid = f"{channel}_{hashlib.sha1(u_clean.encode('utf-8')).hexdigest()[:10]}"
        specs_d: dict[str, Any] = {"source": source, "forwarder_hint": f"NP Shopping {route}" if route in ("DE", "PL") else "Direct"}
        if orig_price and orig_price > price_val:
            specs_d["original_price_raw"] = round(orig_price, 2)
        if discount_pct and discount_pct > 0:
            specs_d["discount_pct"] = round(discount_pct, 1)
        offers.append(
            {
                "offer_id": oid,
                "task_id": task_id,
                "channel": channel,
                "route_country": route,
                "store_name": store_name,
                "trust_tier": trust_tier,
                "title": t_clean[:220],
                "url": u_clean,
                "image_url": image_url or "",
                "price_raw": round(float(price_val), 2),
                "currency": cur_u,
                "shipping_raw": 0.0,
                "raw_price_snippet": raw_snippet or f"{price_val:.2f} {cur_u}",
                "raw_condition": "Нове з бірками" if channel == "vinted_pl" else "Нове",
                "in_stock": True,
                "delivery_days": delivery_days,
                "warranty_months": 12 if trust_tier == 1 else 0,
                "specs": specs_d,
            }
        )

    # 1. Universal JSON-LD extractor (Product / ItemList)
    for m_ld in re.finditer(
        r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        html_text,
        re.I | re.S,
    ):
        try:
            payload = json.loads(_html_mod.unescape(m_ld.group(1)).strip())
        except Exception:
            continue
        nodes = payload if isinstance(payload, list) else [payload]
        expanded: list[dict[str, Any]] = []
        for nd in nodes:
            if not isinstance(nd, dict):
                continue
            if nd.get("@type") == "ItemList" and isinstance(nd.get("itemListElement"), list):
                for el in nd["itemListElement"]:
                    if isinstance(el, dict):
                        item = el.get("item") if isinstance(el.get("item"), dict) else el
                        if isinstance(item, dict):
                            expanded.append(item)
            elif isinstance(nd.get("@graph"), list):
                for g in nd["@graph"]:
                    if isinstance(g, dict):
                        expanded.append(g)
            else:
                expanded.append(nd)
        for item in expanded:
            if item.get("@type") not in ("Product", None):
                continue
            name = str(item.get("name") or "").strip()
            url = str(item.get("url") or "").strip()
            off_node = item.get("offers")
            if isinstance(off_node, list) and off_node:
                off_node = off_node[0]
            if not isinstance(off_node, dict):
                continue
            price_val = parse_price_value(str(off_node.get("price") or off_node.get("lowPrice") or ""))
            if not price_val or price_val <= 0:
                continue
            cur = str(off_node.get("priceCurrency") or default_cur)
            high_val = parse_price_value(str(off_node.get("highPrice") or off_node.get("originalPrice") or ""))
            disc_pct = round((1.0 - price_val / high_val) * 100.0, 1) if (high_val and high_val > price_val * 1.05) else None
            img = item.get("image")
            if isinstance(img, list):
                img = img[0] if img else ""
            if isinstance(img, dict):
                img = img.get("url") or ""
            _add_offer(
                name,
                url or str(off_node.get("url") or ""),
                price_val,
                cur,
                image_url=str(img or ""),
                orig_price=high_val if disc_pct else None,
                discount_pct=disc_pct,
                source="declarative_json_ld",
            )

    # 2. Universal DOM anchor + price + strikethrough RRP extractor
    if len(offers) < 4:
        href_re = re.compile(spec.get("product_href_re") or r"/", re.I)
        dom = parse_dom(html_text)
        parent_map: dict[int, Any] = {}
        stack = [dom]
        while stack:
            cur_n = stack.pop()
            for ch_n in getattr(cur_n, "children", ()):
                parent_map[id(ch_n)] = cur_n
                stack.append(ch_n)
        for a in dom.find_all("a", predicate=lambda n: bool(n.attr("href"))):
            href = a.attr("href").strip()
            if not href_re.search(href):
                continue
            par = parent_map.get(id(a))
            card_node = par if (par is not None and len(par.get_text(" ", strip=True)) < 500) else a
            card_text = card_node.get_text(" ", strip=True)
            if len(card_text) < 6:
                continue
            sale_prices: list[tuple[float, str]] = []
            old_prices: list[float] = []
            c_stack = [card_node]
            while c_stack:
                cn = c_stack.pop()
                cn_tag = (getattr(cn, "tag", "") or "").lower()
                cn_children = getattr(cn, "children", ()) or ()
                if cn_children:
                    for ch_c in cn_children:
                        c_stack.append(ch_c)
                    continue
                leaf_txt = cn.get_text(" ", strip=True)
                if not leaf_txt:
                    continue
                for m_p in _DECL_PRICE_WITH_CUR_RE.finditer(leaf_txt):
                    raw_num = m_p.group(1) or m_p.group(2) or ""
                    pv = parse_price_value(raw_num)
                    if not pv or pv <= 0:
                        continue
                    if cn_tag in ("del", "s", "strike"):
                        old_prices.append(pv)
                    else:
                        sale_prices.append((pv, m_p.group(0)))
            if not sale_prices:
                # Fallback if price is direct text on card_node
                for m_p in _DECL_PRICE_WITH_CUR_RE.finditer(card_text):
                    raw_num = m_p.group(1) or m_p.group(2) or ""
                    pv = parse_price_value(raw_num)
                    if pv and pv > 0:
                        sale_prices.append((pv, m_p.group(0)))
            if not sale_prices:
                continue
            sale_prices.sort(key=lambda x: x[0])
            p_val, p_snip = sale_prices[0]
            orig_p: Optional[float] = max(old_prices) if old_prices else None
            if orig_p is None and len(sale_prices) >= 2 and sale_prices[-1][0] > p_val * 1.05:
                orig_p = sale_prices[-1][0]
            disc_p: Optional[float] = (
                round((1.0 - p_val / orig_p) * 100.0, 1)
                if (orig_p and orig_p > p_val * 1.05 and orig_p <= p_val * 6.0)
                else None
            )
            if disc_p is None:
                orig_p, disc_p = _extract_discount_and_rrp(card_text, p_val)
            title_cand = a.attr("title") or a.attr("aria-label") or a.get_text(" ", strip=True) or card_text
            title_cand = _DECL_PRICE_WITH_CUR_RE.sub("", title_cand).strip(" -|•")
            if len(title_cand) < 4:
                title_cand = _DECL_PRICE_WITH_CUR_RE.sub("", card_text).strip(" -|•")[:140]
            img_node = card_node.find("img")
            img_u = (img_node.attr("src") or img_node.attr("data-src") or "") if img_node else ""
            _add_offer(
                title_cand,
                href,
                p_val,
                default_cur,
                image_url=img_u,
                orig_price=orig_p,
                discount_pct=disc_p,
                source="declarative_dom",
                raw_snippet=p_snip,
            )
            if len(offers) >= 30:
                break

    if not offers:
        return [], _make_manual_link(
            task,
            channel=channel,
            route_country=route,
            currency=default_cur,
            reason_status="EMPTY_OR_DYNAMIC_DOM",
            direct_search_url=search_url,
        )
    return offers, None


def harvest_declarative_marketplace(
    task: dict[str, Any],
    query: str,
    channel: str,
    *,
    use_chrome: bool = False,
    chrome_path: Optional[str] = None,
    timeout: float = 15.0,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Generic harvester for all EU wardrobe & Temu marketplaces with optional interactive browser pause."""
    spec = DECLARATIVE_MARKETPLACES.get(channel)
    if not spec:
        return [], []
    clean_q = _sanitize_query(query)
    if not clean_q:
        return [], []

    search_url = spec["search_template"].format(q=urllib.parse.quote_plus(clean_q))
    size_filters = task.get("size_filters") if isinstance(task.get("size_filters"), dict) else {}
    extra_qs = str(size_filters.get(channel) or "").strip()
    if extra_qs:
        sep = "&" if "?" in search_url else "?"
        search_url = f"{search_url}{sep}{extra_qs.lstrip('&?')}"

    html_body = ""
    interactive_on = _INTERACTIVE_BROWSER_ENABLED or os.environ.get("OMNI_INTERACTIVE_BROWSER", "0").strip().lower() in ("1", "true", "yes")

    # 1. If interactive browser is explicitly enabled AND channel requires live login/cookies, use it first
    if interactive_on and spec.get("needs_interactive"):
        html_body, ib_status = _fetch_via_interactive_browser(search_url, channel)
        if html_body and ib_status == "OK":
            offs, ml = parse_declarative_marketplace_html(html_body, task, search_url, channel)
            if offs:
                return offs, []

    # 2. Clean HTTP fetch (fast, zero-browser overhead for Bergfreunde/Modivo/Eobuwie/Answear/AboutYou/YOOX)
    http_err_reason = ""
    if not html_body:
        http_timeout = min(float(timeout), 8.0) if spec.get("needs_interactive") else float(timeout)
        try:
            status, body, _ = http_get(
                search_url,
                timeout=http_timeout,
                headers={"Accept-Language": "de-DE,de;q=0.9,pl;q=0.8,en;q=0.7"},
            )
            if status == 200 and body and not is_antibot_challenge(status, body):
                offs, ml = parse_declarative_marketplace_html(body, task, search_url, channel)
                if offs:
                    return offs, []
        except Exception as exc:
            err_s = f"{type(exc).__name__}: {exc}".lower()
            http_err_reason = "HTTP_TIMEOUT" if ("timeout" in err_s or "timed out" in err_s) else "HTTP_ERROR"

    # 3. Interactive browser fallback (if enabled) OR headless Chrome DOM fallback
    if interactive_on and not spec.get("needs_interactive"):
        ib_html, ib_status = _fetch_via_interactive_browser(search_url, channel)
        if ib_html and ib_status == "OK":
            offs, _ = parse_declarative_marketplace_html(ib_html, task, search_url, channel)
            if offs:
                return offs, []
    elif use_chrome and chrome_path:
        try:
            profile_dir = _resolve_chrome_profile_dir()
            dom_html = _dump_dom_with_chrome(
                search_url,
                chrome_path,
                timeout=max(timeout, 25.0),
                user_data_dir=profile_dir,
                virtual_time_budget_ms=6000,
            )
            if dom_html and not is_antibot_challenge(200, dom_html):
                offs, _ = parse_declarative_marketplace_html(dom_html, task, search_url, channel)
                if offs:
                    return offs, []
        except Exception:
            pass

    reason = (
        "INTERACTIVE_BROWSER_RECOMMENDED"
        if spec.get("needs_interactive")
        else (http_err_reason or "ANTIBOT_OR_EMPTY")
    )
    return [], [
        _make_manual_link(
            task,
            channel=channel,
            route_country=spec["route_country"],
            currency=spec["currency"],
            reason_status=reason,
            direct_search_url=search_url,
        )
    ]


# ---------------------------------------------------------------------------
# Task Execution & Output Rendering
# ---------------------------------------------------------------------------

CHANNEL_HARVESTERS = {
    "olx": lambda t, q, use_chrome, chrome_path, timeout, max_pages=1, page_delay_sec=None: harvest_olx(
        t, q, use_chrome=use_chrome, chrome_path=chrome_path, timeout=timeout
    ),
    "rozetka": lambda t, q, _uc, _cp, timeout, max_pages=1, page_delay_sec=None: harvest_rozetka(
        t, q, timeout=timeout, max_pages=max_pages, page_delay_sec=page_delay_sec
    ),
    "prom": lambda t, q, use_chrome, chrome_path, timeout, max_pages=1, page_delay_sec=None: harvest_prom(
        t, q, use_chrome=use_chrome, chrome_path=chrome_path, timeout=timeout, max_pages=max_pages, page_delay_sec=page_delay_sec
    ),
    "hotline": lambda t, q, use_chrome, chrome_path, timeout, max_pages=1, page_delay_sec=None: harvest_hotline(
        t, q, use_chrome=use_chrome, chrome_path=chrome_path, timeout=timeout
    ),
    "aliexpress": lambda t, q, use_chrome, chrome_path, timeout, max_pages=1, page_delay_sec=None: harvest_aliexpress(
        t, q, use_chrome=use_chrome, chrome_path=chrome_path, timeout=timeout, max_pages=max_pages, page_delay_sec=page_delay_sec
    ),
    "idealo_de": lambda t, q, _uc, _cp, timeout, max_pages=1, page_delay_sec=None: harvest_idealo_de(
        t, q, timeout=timeout
    ),
    "ceneo_pl": lambda t, q, _uc, _cp, timeout, max_pages=1, page_delay_sec=None: harvest_ceneo_pl(
        t, q, timeout=timeout
    ),
    "amazon_de": lambda t, q, use_chrome, chrome_path, timeout, max_pages=1, page_delay_sec=None: harvest_amazon_de(
        t, q, use_chrome=use_chrome, chrome_path=chrome_path, timeout=timeout, max_pages=max_pages, page_delay_sec=page_delay_sec
    ),
}

for _decl_ch in DECLARATIVE_MARKETPLACES:
    CHANNEL_HARVESTERS[_decl_ch] = (
        lambda t, q, use_chrome, chrome_path, timeout, max_pages=1, page_delay_sec=None, _ch=_decl_ch: harvest_declarative_marketplace(
            t, q, _ch, use_chrome=use_chrome, chrome_path=chrome_path, timeout=timeout
        )
    )


def _simplify_raw_query(raw_query: str) -> str:
    s = _sanitize_query(raw_query)
    if not s:
        return ""
    if ":" in s:
        head = s.split(":", 1)[0].strip()
        if len(head.split()) >= 2:
            s = head
    no_parens = re.sub(r"\([^)]*\)", " ", s)
    no_parens = re.sub(r"\s+", " ", no_parens).strip()
    if len(no_parens.split()) >= 2:
        s = no_parens
    return s


def _select_wide_scout_query(task: dict[str, Any], ch: str) -> str:
    """Pick at most 1 broad query for Phase-1 Wide-Scout mode for a given channel."""
    i18n = task.get("queries_i18n") or {}
    decl_spec = DECLARATIVE_MARKETPLACES.get(ch)
    if decl_spec:
        lang = str(decl_spec.get("lang") or "en")
    elif ch in ("idealo_de", "amazon_de"):
        lang = "de"
    elif ch == "ceneo_pl":
        lang = "pl"
    elif ch == "aliexpress":
        lang = "en"
    else:
        lang = "uk"

    if i18n.get(lang):
        return _sanitize_query(str(i18n[lang]))
    if (decl_spec or ch in ("idealo_de", "amazon_de", "ceneo_pl")) and i18n.get("en"):
        return _sanitize_query(str(i18n["en"]))

    channel_queries = task.get("channel_queries") or {}
    ch_specific = channel_queries.get(ch)
    sub_queries = task.get("search_queries") or []

    if decl_spec or ch in ("idealo_de", "amazon_de", "ceneo_pl", "aliexpress"):
        if isinstance(ch_specific, list) and ch_specific:
            return _sanitize_query(str(ch_specific[0]))
        if isinstance(ch_specific, str) and ch_specific.strip():
            return _sanitize_query(ch_specific)
        if sub_queries:
            return _sanitize_query(str(sub_queries[0]))
        if task.get("raw_query"):
            return _simplify_raw_query(str(task["raw_query"]))
    else:
        if task.get("raw_query"):
            return _simplify_raw_query(str(task["raw_query"]))
        if sub_queries:
            return _sanitize_query(str(sub_queries[0]))
        if isinstance(ch_specific, list) and ch_specific:
            return _sanitize_query(str(ch_specific[0]))
        if isinstance(ch_specific, str) and ch_specific.strip():
            return _sanitize_query(ch_specific)

    return _select_query(task, lang=lang, prefer_mpn=False)


def run_task_harvest(
    task: dict[str, Any],
    *,
    use_chrome: bool = False,
    chrome_path: Optional[str] = None,
    timeout: float = 15.0,
    max_workers: int = 4,
    max_pages: int = 1,
    page_delay_sec: Optional[float] = None,
    wide_scout: bool = False,
) -> dict[str, Any]:
    effective_max_pages = 1 if wide_scout else resolve_effective_max_pages(task, max_pages)
    channels = [str(c).strip().lower() for c in (task.get("channels") or ["olx", "rozetka", "prom", "hotline"])]
    sub_queries = task.get("search_queries") or []
    channel_queries = task.get("channel_queries") or {}
    if not sub_queries:
        sub_queries = []

    def _query_for_channel(ch: str, explicit_q: Optional[str] = None) -> str:
        if explicit_q:
            return _sanitize_query(explicit_q)
        decl_spec = DECLARATIVE_MARKETPLACES.get(ch)
        if decl_spec:
            return _select_query(task, lang=str(decl_spec.get("lang") or "en"), prefer_mpn=False)
        if ch in ("idealo_de", "amazon_de"):
            return _select_query(task, lang="de", prefer_mpn=bool(task.get("canonical_mpns")))
        if ch == "ceneo_pl":
            return _select_query(task, lang="pl", prefer_mpn=bool(task.get("canonical_mpns")))
        if ch == "aliexpress":
            return _select_query(task, lang="en", prefer_mpn=False)
        return _select_query(task, lang="uk", prefer_mpn=False)

    jobs: list[tuple[str, str]] = []
    if wide_scout:
        seen_wide_ch: set[str] = set()
        for ch in channels:
            if ch not in CHANNEL_HARVESTERS or ch in seen_wide_ch:
                continue
            seen_wide_ch.add(ch)
            jobs.append((ch, _select_wide_scout_query(task, ch)))
    else:
        for ch in channels:
            if ch not in CHANNEL_HARVESTERS:
                continue
            ch_specific = channel_queries.get(ch)
            if isinstance(ch_specific, list) and ch_specific:
                for sq in ch_specific:
                    jobs.append((ch, _query_for_channel(ch, str(sq))))
            elif isinstance(ch_specific, str) and ch_specific.strip():
                jobs.append((ch, _query_for_channel(ch, ch_specific)))
            elif sub_queries:
                for sq in sub_queries:
                    jobs.append((ch, _query_for_channel(ch, str(sq))))
            else:
                jobs.append((ch, _query_for_channel(ch)))

    offers: list[dict[str, Any]] = []
    manual_links: list[dict[str, Any]] = []
    seen_offer_keys: set[str] = set()
    seen_manual_urls: set[str] = set()
    first_ml_reason: dict[str, str] = {}
    channel_summary: dict[str, dict[str, Any]] = {
        ch: {
            "status": "PENDING",
            "offers_count": 0,
            "manual_links_count": 0,
            "pages_requested": effective_max_pages,
        }
        for ch in channels
    }

    _ch_locks = {"aliexpress": threading.Lock(), "amazon_de": threading.Lock()}
    _ch_last_ts: dict[str, float] = {}

    def _run_job(job: tuple[str, str]) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
        ch, q = job
        fn = CHANNEL_HARVESTERS[ch]
        lock = _ch_locks.get(ch)
        try:
            if lock is not None:
                with lock:
                    elapsed = time.time() - _ch_last_ts.get(ch, 0.0)
                    if _ch_last_ts.get(ch, 0.0) > 0.0 and elapsed < 2.5:
                        if page_delay_sec is None or page_delay_sec > 0:
                            time.sleep(2.5 - elapsed)
                    offs, mls = fn(task, q, use_chrome, chrome_path, timeout, effective_max_pages, page_delay_sec)
                    _ch_last_ts[ch] = time.time()
                    return ch, offs, mls
            offs, mls = fn(task, q, use_chrome, chrome_path, timeout, effective_max_pages, page_delay_sec)
            return ch, offs, mls
        except Exception as exc:
            err_s = f"{type(exc).__name__}: {exc}"
            print(f"[relay] WARNING: channel={ch} query={q!r} failed ({err_s}) — isolating error.", file=sys.stderr)
            low_e = err_s.lower()
            reason = "HTTP_TIMEOUT" if ("timeout" in low_e or "timed out" in low_e) else "CHANNEL_NETWORK_ERROR"
            decl = DECLARATIVE_MARKETPLACES.get(ch)
            route = decl["route_country"] if decl else ("DE" if ch.endswith("_de") else ("PL" if ch.endswith("_pl") else "UA"))
            cur = decl["currency"] if decl else ("EUR" if route == "DE" else ("PLN" if route == "PL" else "UAH"))
            search_u = (
                decl["search_template"].format(q=urllib.parse.quote_plus(q))
                if decl
                else f"https://www.google.com/search?q={urllib.parse.quote_plus(f'{ch} {q}')}"
            )
            return ch, [], [
                _make_manual_link(
                    task,
                    channel=ch,
                    route_country=route,
                    currency=cur,
                    reason_status=reason,
                    direct_search_url=search_u,
                )
            ]

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(jobs) or 1))) as pool:
        for ch, offs, mls in pool.map(_run_job, jobs):
            for off in offs:
                oid = str(off.get("offer_id") or "").strip().lower()
                norm_u = _normalize_dedup_url(str(off.get("url") or ""))
                key_id = f"{off.get('channel')}|{oid}" if oid else ""
                key_url = f"{off.get('channel')}|{norm_u}" if norm_u else ""
                if (key_id and key_id in seen_offer_keys) or (key_url and key_url in seen_offer_keys):
                    continue
                if key_id:
                    seen_offer_keys.add(key_id)
                if key_url:
                    seen_offer_keys.add(key_url)
                offers.append(off)
                channel_summary[ch]["offers_count"] += 1
            for ml in mls:
                u = ml.get("direct_search_url", "")
                if ch not in first_ml_reason and ml.get("reason_status"):
                    first_ml_reason[ch] = str(ml.get("reason_status") or "")
                if u and u not in seen_manual_urls:
                    seen_manual_urls.add(u)
                    manual_links.append(ml)
                    channel_summary[ch]["manual_links_count"] += 1

    for ch, stat in channel_summary.items():
        if stat["offers_count"] > 0:
            stat["status"] = "VERIFIED"
            stat["reason"] = "OK"
        elif stat["manual_links_count"] > 0:
            stat["status"] = "MANUAL_CHECK_LINK"
            stat["reason"] = first_ml_reason.get(ch) or "MANUAL_CHECK_LINK"
        else:
            stat["status"] = "EMPTY"
            stat["reason"] = "EMPTY"

    return {
        "task_id": task.get("task_id", ""),
        "raw_query": task.get("raw_query", ""),
        "category": task.get("category", "general"),
        "canonical_mpns": task.get("canonical_mpns") or [],
        "queries_i18n": task.get("queries_i18n") or {},
        "allowed_conditions": task.get("allowed_conditions") or ["brand_new", "open_box", "used_good", "refurbished"],
        "min_budget_uah": task.get("min_budget_uah") or task.get("min_price_uah"),
        "min_budget_by_channel": task.get("min_budget_by_channel") or {},
        "max_budget_uah": task.get("max_budget_uah"),
        "min_price_uah": task.get("min_price_uah"),
        "target_price_uah": task.get("target_price_uah"),
        "exclude_keywords": task.get("exclude_keywords") or [],
        "target_device_id": task.get("target_device_id"),
        "default_sort": task.get("default_sort"),
        "urgency_days": task.get("urgency_days", 14),
        "estimated_weight_kg": task.get("estimated_weight_kg", 1.5),
        "volumetric_factor": task.get("volumetric_factor", 1.0),
        "customs_mode": task.get("customs_mode", "standard_150eur"),
        "pickup_regions": task.get("pickup_regions") or [],
        "require_local_pickup": bool(task.get("require_local_pickup", False)),
        "min_ram_gb": task.get("min_ram_gb"),
        "must_include_any": task.get("must_include_any") or [],
        "exclude_terms": task.get("exclude_terms") or [],
        "expert_tiers": task.get("expert_tiers") or {},
        "tier_summary_uk": task.get("tier_summary_uk") or "",
        "channels": channels,
        "short_label": task.get("short_label") or "",
        "size_spec": task.get("size_spec") or {},
        "deal_radar": bool(task.get("deal_radar", False)),
        "pages_requested": effective_max_pages,
        "wide_scout": bool(wide_scout),
        "offers": offers,
        "manual_links": manual_links,
        "channel_summary": channel_summary,
    }


def detect_saved_page_channel(html_text: str, filename: str = "") -> str:
    low_html = (html_text or "").lower()
    low_name = (filename or "").lower()
    combined = f"{low_name}\n{low_html}"

    if "olx.ua" in combined or 'data-cy="l-card"' in low_html or "data-cy='l-card'" in low_html:
        return "olx"
    if "aliexpress.com" in combined or "/item/" in combined:
        return "aliexpress"
    if "prom.ua" in combined:
        return "prom"
    if "hotline.ua" in combined:
        return "hotline"
    if "amazon.de" in combined or "/dp/" in combined:
        return "amazon_de"
    if "rozetka.com.ua" in combined:
        return "rozetka"
    if "idealo.de" in combined:
        return "idealo_de"
    if "ceneo.pl" in combined:
        return "ceneo_pl"
    for decl_ch, spec in DECLARATIVE_MARKETPLACES.items():
        markers = spec.get("domain_markers") or ()
        if any(m in combined for m in markers):
            return decl_ch
    return "unknown"


def _parse_rozetka_saved_html(
    html_text: str,
    task: dict[str, Any],
    search_url: str,
) -> tuple[list[dict[str, Any]], Optional[dict[str, Any]]]:
    if not html_text or is_antibot_challenge(200, html_text):
        return [], _make_manual_link(
            task,
            channel="rozetka",
            route_country="UA",
            currency="UAH",
            reason_status="ANTIBOT_OR_EMPTY",
            direct_search_url=search_url,
        )
    dom = parse_dom(html_text)
    offers: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    task_id = task.get("task_id", "")

    for idx, a in enumerate(dom.find_all("a", predicate=lambda n: bool(n.attr("href")))):
        href = a.attr("href").strip()
        full_url = f"https://rozetka.com.ua{href}" if href.startswith("/") else href
        if not is_direct_product_url(full_url, "rozetka") or full_url in seen_urls:
            continue
        title = a.get_text(" ", strip=True)
        if len(title) < 4:
            continue
        # Try to find a nearby price in the anchor text
        price_val = parse_price_value(title)
        if price_val is None or price_val <= 0:
            continue
        seen_urls.add(full_url)
        m_id = re.search(r"/p(\d+)", full_url)
        oid = f"rozetka_{m_id.group(1)}" if m_id else f"rozetka_saved_{idx}"
        offers.append(
            {
                "offer_id": oid,
                "task_id": task_id,
                "channel": "rozetka",
                "route_country": "UA",
                "store_name": "Rozetka.ua (Saved Page)",
                "trust_tier": 1,
                "title": title,
                "url": full_url,
                "image_url": "",
                "price_raw": price_val,
                "currency": "UAH",
                "shipping_raw": 0.0,
                "raw_price_snippet": f"{int(price_val) if price_val.is_integer() else price_val} ₴",
                "raw_condition": "Нове",
                "in_stock": True,
                "delivery_days": 1,
                "warranty_months": 24,
                "specs": {"source": "saved_browser_page"},
            }
        )
    if not offers:
        return [], _make_manual_link(
            task,
            channel="rozetka",
            route_country="UA",
            currency="UAH",
            reason_status="EMPTY_SAVED_HTML",
            direct_search_url=search_url,
        )
    return offers, None


def parse_saved_pages_dir(saved_dir: Path) -> dict[str, Any]:
    task: dict[str, Any] = {
        "task_id": "SAVED_BROWSER_IMPORT",
        "raw_query": "Збережені сторінки з вашого залогіненого браузера (Ctrl+S)",
        "category": "general",
        "canonical_mpns": [],
        "queries_i18n": {},
        "allowed_conditions": ["brand_new", "open_box", "used_good", "refurbished"],
        "urgency_days": 14,
        "estimated_weight_kg": 1.5,
        "volumetric_factor": 1.0,
        "customs_mode": "standard_150eur",
        "pickup_regions": [],
        "require_local_pickup": False,
        "min_ram_gb": None,
        "channels": [],
    }

    offers: list[dict[str, Any]] = []
    manual_links: list[dict[str, Any]] = []
    seen_offer_keys: set[str] = set()
    seen_manual_urls: set[str] = set()
    channel_summary: dict[str, dict[str, Any]] = {}

    if not saved_dir.is_dir():
        return {
            **task,
            "offers": [],
            "manual_links": [],
            "channel_summary": {},
        }

    html_files = sorted(
        p
        for p in saved_dir.iterdir()
        if p.is_file() and p.suffix.lower() in (".html", ".htm")
    )

    for html_file in html_files:
        try:
            html_text = html_file.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue

        ch = detect_saved_page_channel(html_text, html_file.name)
        if ch == "unknown":
            continue

        if ch not in task["channels"]:
            task["channels"].append(ch)
        if ch not in channel_summary:
            channel_summary[ch] = {"status": "PENDING", "offers_count": 0, "manual_links_count": 0}

        source_ref = html_file.name
        parsed_offers: list[dict[str, Any]] = []
        parsed_ml: Optional[dict[str, Any]] = None

        if ch == "olx":
            parsed_offers, parsed_ml = parse_olx_html(html_text, task, f"https://www.olx.ua/uk/list/ ({source_ref})")
        elif ch == "aliexpress":
            parsed_offers, parsed_ml = parse_aliexpress_html(
                html_text, task, f"https://www.aliexpress.com/wholesale ({source_ref})"
            )
        elif ch == "prom":
            parsed_offers, parsed_ml = parse_prom_html(html_text, task, f"https://prom.ua/ua/search ({source_ref})")
        elif ch == "hotline":
            parsed_offers, parsed_ml = parse_hotline_html(html_text, task, f"https://hotline.ua/ua/sr/ ({source_ref})")
        elif ch == "amazon_de":
            parsed_offers, parsed_ml = parse_amazon_de_html(html_text, task, f"https://www.amazon.de/s ({source_ref})")
        elif ch == "idealo_de":
            parsed_offers, parsed_ml = parse_idealo_html(
                html_text, task, f"https://www.idealo.de/preisvergleich/ ({source_ref})"
            )
        elif ch == "ceneo_pl":
            parsed_offers, parsed_ml = parse_ceneo_html(html_text, task, f"https://www.ceneo.pl/ ({source_ref})")
        elif ch == "rozetka":
            parsed_offers, parsed_ml = _parse_rozetka_saved_html(
                html_text, task, f"https://rozetka.com.ua/ ({source_ref})"
            )
        elif ch in DECLARATIVE_MARKETPLACES:
            spec = DECLARATIVE_MARKETPLACES[ch]
            parsed_offers, parsed_ml = parse_declarative_marketplace_html(
                html_text, task, f"{spec['base_url']}/ ({source_ref})", ch
            )

        for off in parsed_offers:
            specs = dict(off.get("specs") or {})
            specs.setdefault("saved_file", html_file.name)
            off["specs"] = specs
            key = f"{off.get('channel')}|{off.get('url')}"
            if key not in seen_offer_keys:
                seen_offer_keys.add(key)
                offers.append(off)
                channel_summary[ch]["offers_count"] += 1

        if parsed_ml and not parsed_offers:
            u = parsed_ml.get("direct_search_url", "")
            if u and u not in seen_manual_urls:
                seen_manual_urls.add(u)
                manual_links.append(parsed_ml)
                channel_summary[ch]["manual_links_count"] += 1

    for ch, stat in channel_summary.items():
        if stat["offers_count"] > 0:
            stat["status"] = "VERIFIED"
        elif stat["manual_links_count"] > 0:
            stat["status"] = "MANUAL_CHECK_LINK"
        else:
            stat["status"] = "EMPTY"

    return {
        **task,
        "offers": offers,
        "manual_links": manual_links,
        "channel_summary": channel_summary,
    }


def build_copy_to_antigravity_markdown(bundle: dict[str, Any]) -> str:
    lines = [
        "# 📦 Omni Residential IP Relay — Результати локального збору",
        f"- **Час генерації:** `{bundle.get('generated_at', '')}`",
        f"- **Режим IP:** `{bundle.get('source_ip_mode', 'residential_local')}`",
        f"- **Задач оброблено:** {len(bundle.get('tasks') or [])}",
        "",
        "> Скопіюйте весь цей файл (`Ctrl+A` → `Ctrl+C`) і вставте у чат Antigravity або завантажте `latest_relay_result.json`.",
        "",
    ]

    for t in bundle.get("tasks") or []:
        tid = t.get("task_id", "")
        raw_q = t.get("raw_query", "")
        lines.append(f"## 🎯 {tid}: {raw_q}")
        meta_parts = [f"Категорія: `{t.get('category', 'general')}`"]
        if t.get("pickup_regions"):
            meta_parts.append(f"Самовивіз: {', '.join(t['pickup_regions'])}")
        if t.get("min_ram_gb"):
            meta_parts.append(f"RAM ≥ {t['min_ram_gb']} ГБ")
        if t.get("target_price_uah"):
            meta_parts.append(f"Ціль: ≤ {round(float(t['target_price_uah']))} ₴")
        lines.append(f"- {' | '.join(meta_parts)}")

        summary = t.get("channel_summary") or {}
        if summary:
            ch_badges = []
            for ch, st in summary.items():
                status = st.get("status", "")
                cnt = st.get("offers_count", 0)
                icon = "✅" if status == "VERIFIED" else ("🔗" if status == "MANUAL_CHECK_LINK" else "⚪")
                ch_badges.append(f"{icon} `{ch}` ({cnt})")
            lines.append(f"- **Канали:** {' · '.join(ch_badges)}")
        lines.append("")

        offers = t.get("offers") or []
        if offers:
            lines.append("### Прямі пропозиції (товарні картки)")
            for idx, off in enumerate(offers[:25], start=1):
                price_raw = off.get("price_raw", 0)
                cur = off.get("currency", "UAH")
                price_str = f"{int(price_raw) if float(price_raw).is_integer() else price_raw} {cur}"
                specs = off.get("specs") or {}
                welcome_tag = ""
                if specs.get("is_welcome_deal_detected") and specs.get("est_existing_price_usd") is not None:
                    est_p = float(specs["est_existing_price_usd"])
                    welcome_tag = f" (Welcome Deal; для існуючого акаунта орієнтовно ~${est_p:.2f} до купонів)"
                loc = off.get("location") or specs.get("location") or ""
                loc_str = f" · 📍 {loc}" if loc else ""
                cond_str = f" · {off.get('raw_condition')}" if off.get("raw_condition") else ""
                lines.append(
                    f"{idx}. **[{off.get('channel')}]** [{off.get('title')}]({off.get('url')}) — "
                    f"**{price_str}**{welcome_tag} ({off.get('store_name', '')}{loc_str}{cond_str})"
                )
            lines.append("")
        else:
            lines.append("_Прямих карток не знайдено (див. ручні посилання нижче)._")
            lines.append("")

        mls = t.get("manual_links") or []
        if mls:
            lines.append("### Посилання для ручної перевірки (WAF / Anti-bot / Резерв)")
            for ml in mls:
                lines.append(
                    f"- **{ml.get('channel')}** (`{ml.get('reason_status')}`): "
                    f"{ml.get('breakeven_hint_uk', '')} → [Відкрити пошук]({ml.get('direct_search_url')})"
                )
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"


_SHARED_RATES_CACHE: Optional[dict[str, Any]] = None


def _load_shared_rates_cfg() -> dict[str, Any]:
    global _SHARED_RATES_CACHE
    if _SHARED_RATES_CACHE is not None:
        return _SHARED_RATES_CACHE
    here = Path(__file__).resolve()
    candidates = [
        here.parent / "rates.json",
        here.parent.parent / "src" / "omni_agent" / "config" / "rates.json",
    ]
    for cand in candidates:
        if cand.exists():
            try:
                data = json.loads(cand.read_text(encoding="utf-8"))
                if isinstance(data, dict) and "fx_rates_uah" in data:
                    for fx_cand in (here.parent / "data" / "fx_cache.json", here.parent.parent / "data" / "fx_cache.json"):
                        if fx_cand.exists():
                            try:
                                cached_fx = json.loads(fx_cand.read_text(encoding="utf-8"))
                                if isinstance(cached_fx.get("rates"), dict):
                                    data["fx_rates_uah"].update(cached_fx["rates"])
                                    break
                            except Exception:
                                pass
                    _SHARED_RATES_CACHE = data
                    return data
            except Exception:
                continue
    _SHARED_RATES_CACHE = {
        "fx_rates_uah": {"UAH": 1.0, "USD": 41.5, "EUR": 45.0, "PLN": 10.5, "CZK": 1.78, "GBP": 52.5},
        "fx_spread_pct": 0.02,
        "major_fx_spread_pct": 0.01,
        "customs_threshold_eur": 150.0,
        "default_broker_fee_uah": 350.0,
        "eu_vat_rates": {"DE": 0.19, "PL": 0.23},
        "forwarders": {"DE": {"base_fee_usd": 3.5, "per_kg_usd": 3.8, "min_weight_kg": 0.5}},
    }
    return _SHARED_RATES_CACHE


def _estimate_landed_uah_local(
    offer: dict[str, Any],
    weight_kg: float,
    customs_mode: str = "standard_150eur",
    quantity: int = 1,
) -> tuple[int, str, str]:
    cfg = _load_shared_rates_cfg()
    fx = {k.upper(): float(v) for k, v in cfg["fx_rates_uah"].items()}
    eur_rate = fx["EUR"]
    usd_rate = fx["USD"]
    threshold_eur = float(cfg.get("customs_threshold_eur", 150.0))
    broker_default = float(cfg.get("default_broker_fee_uah", 350.0))
    major_spread = float(cfg.get("major_fx_spread_pct", 0.01))
    default_spread = float(cfg.get("fx_spread_pct", 0.02))

    ch = (offer.get("channel") or "").strip().lower()
    price = float(offer.get("price_raw") or 0.0)
    cur = (offer.get("currency") or "UAH").upper()
    rate = fx.get(cur, usd_rate)
    qty = max(1, int(quantity))
    mode = (customs_mode or "standard_150eur").lower()

    if ch in ("prom", "rozetka", "hotline", "olx"):
        total_uah = round(price * qty)
        return total_uah, f"{total_uah:,} ₴".replace(",", " "), "UA · 0 ₴ мито"

    def _calc_foreign(
        *,
        route: str,
        direct_export: bool,
        shipping_raw: float,
    ) -> tuple[float, float, float, float]:
        gross_uah = price * qty * rate
        ship_uah = max(0.0, shipping_raw) * rate
        vat_rate = float(cfg.get("eu_vat_rates", {}).get(route, 0.0))
        net_uah = (gross_uah / (1.0 + vat_rate)) if (direct_export and vat_rate > 0) else gross_uah
        fw_uah = 0.0
        if not direct_export and route != "CN":
            fw = cfg.get("forwarders", {}).get(route, {"base_fee_usd": 3.5, "per_kg_usd": 3.8, "min_weight_kg": 0.5})
            bw = max(float(fw.get("min_weight_kg", 0.5)), round(max(0.0, weight_kg) * qty, 3))
            fw_uah = (float(fw["base_fee_usd"]) + float(fw["per_kg_usd"]) * bw) * usd_rate
        net_eur = net_uah / eur_rate
        duty_uah = 0.0
        if mode == "standard_150eur" and net_eur > threshold_eur:
            duty_uah = (net_eur - threshold_eur) * eur_rate * 0.32
        broker_uah = broker_default if duty_uah > 0 else 0.0
        spread_pct = major_spread if cur in ("USD", "EUR") else default_spread
        fx_spread_uah = (net_uah + ship_uah + fw_uah) * spread_pct if cur != "UAH" else 0.0
        total = net_uah + ship_uah + fw_uah + duty_uah + broker_uah + fx_spread_uah
        return total, fw_uah, duty_uah, broker_uah

    if ch == "aliexpress":
        total, _, duty, broker = _calc_foreign(
            route="CN",
            direct_export=True,
            shipping_raw=float(offer.get("shipping_raw") or 0.0),
        )
        if mode == "energy_exempt":
            duty_note = "0 ₴ мито (пільга)"
        elif duty == 0:
            duty_note = "0 ₴ мито (≤€150)"
        else:
            duty_note = f"+{round(duty + broker):,} ₴ мито/ПДВ/брокер".replace(",", " ")
        return round(total), f"${price:.2f}", duty_note

    if ch in ("amazon_de", "idealo_de"):
        fw_total, fw_uah, fw_duty, fw_broker = _calc_foreign(
            route="DE",
            direct_export=False,
            shipping_raw=0.0,
        )
        chosen_total, chosen_duty, chosen_broker, is_direct = fw_total, fw_duty, fw_broker, False
        if ch == "amazon_de":
            dir_ship = float(offer.get("shipping_raw") or 0.0) or 25.0
            dir_total, _, dir_duty, dir_broker = _calc_foreign(
                route="DE",
                direct_export=True,
                shipping_raw=dir_ship,
            )
            if dir_total < fw_total:
                chosen_total, chosen_duty, chosen_broker, is_direct = dir_total, dir_duty, dir_broker, True

        if mode == "energy_exempt":
            duty_note = "0 ₴ мито (пільга)"
        elif chosen_duty == 0:
            duty_note = "0 ₴ мито (≤€150)"
        else:
            duty_note = f"+{round(chosen_duty + chosen_broker):,} ₴ мито/ПДВ/брокер".replace(",", " ")
        src = "Amazon.de" if ch == "amazon_de" else "Idealo.de"
        route_note = "Direct -19% VAT" if is_direct else f"NP Shopping ~{round(fw_uah)} ₴"
        return round(chosen_total), f"€{price:.2f} ({src})", f"{route_note} · {duty_note}"

    return round(price * qty * rate), f"{price} {cur}", cur


def _extract_quality_signals(o: dict[str, Any]) -> tuple[float, list[str]]:
    """Compute deterministic social-proof & fabric quality score (0..100) + objective tags from offer fields."""
    title_low = (o.get("title") or "").lower()
    store_low = (o.get("store_name") or "").lower()
    specs = o.get("specs") or {}
    tags: list[str] = []

    if "sorona" in title_low:
        tags.append("Sorona")
    m_gsm = re.search(r"\b(1[89]0|2[0-9]0|3[0-4]0)\s*(?:g|gsm|г/м)\b", title_low)
    gsm_val = int(m_gsm.group(1)) if m_gsm else 0
    if gsm_val:
        tags.append(f"{gsm_val}g")
    if re.search(r"(?:combed|ring[\s-]?spun|пеньє|пенье|компакт|heavyweight|heavy\s+cotton)", title_low):
        tags.append("Combed/Heavy")
    if re.search(r"(?:plus\s*size|3xl|4xl|5xl|6xl|oversize|великі\s+розміри|\b58\b)", title_low):
        tags.append("Plus/Oversize")
    if re.search(r"(?:custom|diy|name\s+number|нанесення|принт\s+номер)", title_low):
        tags.append("Custom")
    if specs.get("is_choice") or "choice" in store_low:
        tags.append("Choice")

    rating = o.get("seller_rating")
    sold = int(o.get("orders_or_reviews") or 0)
    score = 0.0
    if rating is not None:
        r = max(0.0, min(5.0, float(rating)))
        if r >= 4.9:
            score += 45.0
        elif r >= 4.7:
            score += 36.0
        elif r >= 4.5:
            score += 24.0
        else:
            score += max(0.0, (r - 3.5) * 12.0)
    if sold > 0:
        score += min(35.0, math.log10(sold + 1) * 11.5)
    if specs.get("is_choice") or int(o.get("trust_tier") or 2) == 1:
        score += 8.0
    if "Sorona" in tags:
        score += 7.0
    if gsm_val >= 220:
        score += 5.0
    return round(min(100.0, score), 1), tags


def _passes_relevance_filter(offer: dict[str, Any], task: dict[str, Any], landed_uah: int) -> bool:
    if not offer.get("in_stock", True):
        return False
    specs = offer.get("specs") or {}
    sell_st = str(specs.get("sell_status") or "").lower()
    if sell_st in ("unavailable", "out_of_stock", "archive", "limited_out"):
        return False
    min_uah = task.get("min_price_uah")
    if min_uah is not None and landed_uah < float(min_uah):
        return False
    title_low = (offer.get("title") or "").lower()
    excl = [str(x).strip().lower() for x in (task.get("exclude_terms") or []) if str(x).strip()]
    if any(term in title_low for term in excl):
        return False
    must_any = [str(x).strip().lower() for x in (task.get("must_include_any") or []) if str(x).strip()]
    if must_any and not any(term in title_low for term in must_any):
        return False
    return True


def _prepare_catalog_products(bundle: dict[str, Any]) -> list[list[Any]]:
    ch_order = [
        ("aliexpress", "AliExpress", "#f97316"),
        ("prom", "Prom.ua", "#8b5cf6"),
        ("rozetka", "Rozetka", "#10b981"),
        ("hotline", "Hotline", "#06b6d4"),
        ("europe_de", "Європа DE (NP Shopping)", "#3b82f6"),
    ]
    products = []
    for t in bundle.get("tasks") or []:
        tid = t.get("task_id", "TASK")
        title = t.get("raw_query", tid)
        weight_kg = float(t.get("estimated_weight_kg") or 1.0)
        customs_mode = str(t.get("customs_mode") or "standard_150eur")
        quantity = int(t.get("quantity") or 1)
        min_price_uah = float(t.get("min_price_uah") or 0.0)
        default_sort = str(t.get("default_sort") or "price")
        buckets: dict[str, list[dict[str, Any]]] = {k: [] for k, _, _ in ch_order}
        fallbacks: dict[str, list[str]] = {}
        for ml in t.get("manual_links") or []:
            c = (ml.get("channel") or "").lower()
            bk = "europe_de" if c in ("amazon_de", "idealo_de") else c
            if bk not in fallbacks:
                fallbacks[bk] = [ml.get("reason_status", "NO_RESULTS"), ml.get("direct_search_url", "")]
        for o in t.get("offers") or []:
            c = (o.get("channel") or "").lower()
            bk = "europe_de" if c in ("amazon_de", "idealo_de") else c
            if bk not in buckets:
                continue
            if bk == "europe_de" and float(o.get("price_raw") or 0) < 10.0:
                continue
            landed, orig, tax = _estimate_landed_uah_local(o, weight_kg, customs_mode=customs_mode, quantity=quantity)
            if not _passes_relevance_filter(o, t, landed):
                continue
            qscore, qtags = _extract_quality_signals(o)
            buckets[bk].append({
                "landed": landed,
                "orig": orig,
                "tax": tax,
                "sold": int(o.get("orders_or_reviews") or 0),
                "rating": o.get("seller_rating"),
                "qscore": qscore,
                "tags": qtags,
                "title": (o.get("title") or "").strip(),
                "url": o.get("url", ""),
            })
        ch_map = {}
        best_uah = None
        best_ch = None
        for ck, _, _ in ch_order:
            items = buckets[ck]
            items.sort(key=lambda x: (x["landed"], -x["qscore"], -x["sold"]))
            # Mark Reliable-Tier Pareto Front: cheapest offers that strictly improve quality/social-proof score
            reliable = [
                it for it in items
                if it["sold"] >= 30 or ((it["rating"] or 0.0) >= 4.7 and it["sold"] >= 15)
            ]
            if len(reliable) < 3:
                reliable = [it for it in items if it["sold"] >= 10 or (it["rating"] or 0.0) >= 4.6]
            best_q_so_far = -1.0
            for it in reliable:
                if it["qscore"] > best_q_so_far:
                    it["pareto"] = True
                    best_q_so_far = it["qscore"]
            min_u = items[0]["landed"] if items else None
            if min_u is not None and (best_uah is None or min_u < best_uah):
                best_uah = min_u
                best_ch = ck
            ch_map[ck] = [len(items), min_u, items, fallbacks.get(ck)]
        products.append([tid, title, weight_kg, best_ch, ch_map, default_sort])
    return products


def _render_catalog_page(
    products: list[list[Any]],
    *,
    gen_at: str,
    page_title: str,
    top_n: int = 10,
    is_single_product: bool = False,
) -> str:
    data_js = json.dumps(products, ensure_ascii=False).replace("</", "<\\/")
    single_js = "true" if is_single_product else "false"
    back_link = '<a href="../CATALOG_REPORT.html" class="btn" style="text-decoration:none">← Усі товари (Каталог)</a>' if is_single_product else ""
    controls = (
        f'<div style="display:flex;gap:8px;flex-wrap:wrap">{back_link}</div>'
        if is_single_product
        else '<div style="display:flex;gap:8px;flex-wrap:wrap"><input id="q" placeholder="Пошук товару..."><button class="btn" id="exp">Розгорнути всі</button><button class="btn" id="col">Згорнути всі</button></div>'
    )
    return f"""<!DOCTYPE html>
<html lang="uk"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html_lib.escape(page_title)}</title>
<style>
:root{{--bg:#0f172a;--card:#1e293b;--bd:#334155;--fg:#f1f5f9;--mut:#94a3b8;--lnk:#38bdf8;--hi:rgba(56,189,248,.12);--tag:#0ea5e9;--gold:#f59e0b}}
@media (prefers-color-scheme:light){{:root{{--bg:#f8fafc;--card:#ffffff;--bd:#e2e8f0;--fg:#0f172a;--mut:#64748b;--lnk:#0284c7;--hi:rgba(2,132,199,.09);--tag:#0369a1;--gold:#b45309}}}}
*{{box-sizing:border-box}}body{{margin:0;padding:20px;font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:var(--bg);color:var(--fg);font-size:14px;line-height:1.45}}
.wrap{{max-width:1280px;margin:0 auto}}.hdr{{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:flex-end;gap:12px;padding-bottom:14px;border-bottom:1px solid var(--bd);margin-bottom:16px}}
h1{{margin:4px 0 0;font-size:21px}}.mut{{color:var(--mut);font-size:12px}}.btn,input{{background:var(--card);color:var(--fg);border:1px solid var(--bd);border-radius:8px;padding:6px 11px;font-size:12px;cursor:pointer}}
.btn.act{{background:var(--lnk);color:#fff;border-color:var(--lnk)}}.card{{background:var(--card);border:1px solid var(--bd);border-radius:12px;margin-bottom:12px;overflow:hidden}}
.chdr{{padding:14px 16px;cursor:pointer;display:flex;flex-direction:column;gap:10px}}.chdr:hover{{background:var(--hi)}}
.row{{display:flex;justify-content:space-between;align-items:flex-start;gap:12px;flex-wrap:wrap}}.pills{{display:flex;flex-wrap:wrap;gap:6px}}
.pill{{display:inline-flex;align-items:center;gap:6px;padding:4px 9px;border-radius:8px;border:1px solid var(--bd);font-size:12px;background:var(--bg)}}
.pill.best{{border-color:var(--lnk);background:var(--hi);font-weight:700}}.dot{{width:8px;height:8px;border-radius:50%;display:inline-block}}
.body{{padding:16px;border-top:1px solid var(--bd);display:flex;flex-direction:column;gap:14px}}.tabs{{display:flex;flex-wrap:wrap;gap:6px;justify-content:space-between;align-items:center}}
.bars{{padding:10px 12px;border:1px solid var(--bd);border-radius:10px;background:var(--bg);display:flex;flex-direction:column;gap:6px}}
.brow{{display:flex;align-items:center;gap:10px;font-size:12px}}.btrack{{flex:1;height:14px;background:var(--card);border:1px solid var(--bd);border-radius:4px;overflow:hidden}}.bfill{{height:100%;border-radius:3px}}
table{{width:100%;border-collapse:collapse;font-size:12px}}th,td{{padding:7px 8px;border-top:1px solid var(--bd);text-align:left;vertical-align:top}}
th{{color:var(--mut);font-weight:600;background:var(--bg)}}tr.bestrow{{background:var(--hi)}}a{{color:var(--lnk);text-decoration:none}}a:hover{{text-decoration:underline}}
.tblbox{{border:1px solid var(--bd);border-radius:10px;overflow-x:auto}}.tblhdr{{padding:8px 12px;background:var(--bg);font-weight:700;font-size:12px;display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap}}
.tblftr{{padding:8px 12px;background:var(--bg);border-top:1px solid var(--bd);display:flex;justify-content:center;gap:8px}}
.fb{{padding:10px 12px;border:1px solid var(--bd);border-radius:8px;background:var(--bg);font-size:12px;display:flex;justify-content:space-between;flex-wrap:wrap;gap:8px}}
.mono{{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;white-space:nowrap}}
.qtag{{display:inline-block;padding:1px 6px;margin:2px 4px 0 0;border-radius:5px;font-size:10px;font-weight:600;background:var(--hi);color:var(--tag);border:1px solid var(--bd)}}
.qtag.par{{color:var(--gold);border-color:var(--gold);background:rgba(245,158,11,.12)}}
</style></head><body><div class="wrap">
<div class="hdr"><div><div class="mut">OMNI SHOPPING RELAY · {gen_at} · 100% VERIFIED DATA</div><h1>{html_lib.escape(page_title)}</h1></div>{controls}</div>
<div id="root"></div></div>
<script>
const CH=[["aliexpress","AliExpress","#f97316"],["prom","Prom.ua","#8b5cf6"],["rozetka","Rozetka","#10b981"],["hotline","Hotline","#06b6d4"],["europe_de","Європа DE (NP Shopping)","#3b82f6"]];
const DATA={data_js};
const IS_SINGLE={single_js};
const DEF_TOP={top_n};
const st={{q:"",open:new Set(IS_SINGLE?DATA.map(x=>x[0]):DATA.slice(0,2).map(x=>x[0])),tab:{{}},sort:{{}},lim:{{}}}};
const esc=s=>String(s||"").replace(/[&<>"']/g,m=>({{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}}[m]));
const fU=n=>n==null?"—":Number(n).toLocaleString("uk-UA")+" ₴";
function draw(){{
  const root=document.getElementById("root");root.innerHTML="";
  const q=st.q.trim().toLowerCase();
  DATA.forEach(([tid,title,w,bestCh,chs,defSort])=>{{
    if(q && !title.toLowerCase().includes(q) && !tid.toLowerCase().includes(q)) return;
    const isO=IS_SINGLE||st.open.has(tid), curT=st.tab[tid]||"all", curS=st.sort[tid]||defSort||"price";
    const pills=CH.map(([k,l,c])=>{{const [tot,minU]=chs[k]||[0,null];const b=bestCh===k&&minU!=null;return `<span class="pill ${{b?"best":""}}"><span class="dot" style="background:${{c}}"></span>${{l.split(" ")[0]}}: <span class="mono">${{minU!=null?fU(minU):"0 шт"}}</span>${{b?" ★":""}}</span>`;}}).join("");
    let body="";
    if(isO){{
      const mins=CH.map(([k])=>(chs[k]||[])[1]).filter(v=>v!=null);
      const maxM=mins.length?Math.max(...mins):1;
      const barsHtml=mins.length?`<div class="bars">${{CH.map(([k,l,c])=>{{const u=(chs[k]||[])[1];if(u==null)return"";const pct=Math.max(6,Math.round(u/maxM*100));const b=bestCh===k;return `<div class="brow"><span style="width:170px" class="mut">${{l}}</span><div class="btrack"><div class="bfill" style="width:${{pct}}%;background:${{c}};opacity:${{b?1:0.75}}"></div></div><span class="mono" style="width:105px;text-align:right;font-weight:${{b?700:400}}">${{fU(u)}}${{b?" ★":""}}</span></div>`;}}).join("")}}</div>`:"";
      const tBtns=[`<button class="btn ${{curT==="all"?"act":""}}" onclick="setT('${{tid}}','all')">Усі канали</button>`,...CH.map(([k,l])=>`<button class="btn ${{curT===k?"act":""}}" onclick="setT('${{tid}}','${{k}}')">${{l}} (${{(chs[k]||[0,null,[]])[0]}})</button>`)].join("");
      const sBtns=`<div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap"><span class="mut">Сортування:</span><button class="btn ${{curS==="pareto"?"act":""}}" onclick="setS('${{tid}}','pareto')">Парето ★</button><button class="btn ${{curS==="quality"?"act":""}}" onclick="setS('${{tid}}','quality')">Топ відгуки</button><button class="btn ${{curS==="sold"?"act":""}}" onclick="setS('${{tid}}','sold')">Продажі ↓</button><button class="btn ${{curS==="price"?"act":""}}" onclick="setS('${{tid}}','price')">Ціна ↑</button></div>`;
      const shown=curT==="all"?CH:CH.filter(x=>x[0]===curT);
      const tbls=shown.map(([k,l,c])=>{{
        const [tot,minU,raw,fb]=chs[k]||[0,null,[],null];
        let its=[...raw];
        if(curS==="pareto") its.sort((a,b)=>((b.pareto?1:0)-(a.pareto?1:0))||(a.landed-b.landed)||((b.qscore||0)-(a.qscore||0)));
        else if(curS==="price") its.sort((a,b)=>(a.landed-b.landed)||(b.sold-a.sold));
        else if(curS==="sold") its.sort((a,b)=>(b.sold-a.sold)||((b.rating||0)-(a.rating||0))||(a.landed-b.landed));
        else if(curS==="quality") its.sort((a,b)=>((b.qscore||0)-(a.qscore||0))||(b.sold-a.sold)||((b.rating||0)-(a.rating||0))||(a.landed-b.landed));
        if(!its.length) return `<div class="fb"><div><span class="dot" style="background:${{c}};margin-right:6px"></span><b>${{l}}</b> — 0 карток (${{fb?esc(fb[0]):"немає даних"}})</div>${{fb&&fb[1]?`<a href="${{esc(fb[1])}}" target="_blank">Прямий пошук ↗</a>`:""}}</div>`;
        const limKey=tid+"|"+k, curLim=st.lim[limKey]||DEF_TOP;
        const vis=its.slice(0,curLim);
        const rows=vis.map((it,i)=>{{
          const bm=(curS==="pareto"&&it.pareto)||(curS==="price"&&bestCh===k&&i===0)||(curS==="quality"&&i===0&&(it.qscore||0)>=60);
          const m=[];if(it.rating)m.push(it.rating+" ★");if(it.sold>0)m.push(it.sold+" продано");if(it.qscore)m.push("Score "+it.qscore);
          const pTag=it.pareto?`<span class="qtag par">★ Pareto</span>`:"";
          const tgs=pTag+(it.tags||[]).map(t=>`<span class="qtag">${{esc(t)}}</span>`).join("");
          const revLnk=(k==="aliexpress"&&it.url)?` <a href="${{esc(it.url)}}#nav-review" target="_blank" style="font-size:11px;margin-left:6px;opacity:.85">📷 Фото-відгуки</a>`:"";
          return `<tr class="${{bm?"bestrow":""}}"><td class="mono mut">${{i+1}}</td><td class="mono"><b>${{fU(it.landed)}}</b>${{bm?" ★":""}}</td><td class="mono mut">${{esc(it.orig)}}</td><td class="mut">${{esc(it.tax)}}</td><td class="mut">${{m.length?esc(m.join(" · ")):"—"}}</td><td><a href="${{esc(it.url)}}" target="_blank">${{esc(it.title)}} ↗</a>${{revLnk}}${{tgs?`<div>${{tgs}}</div>`:""}}</td></tr>`;
        }}).join("");
        const rem=its.length-vis.length;
        const ftr=rem>0?`<div class="tblftr"><button class="btn" onclick="more('${{limKey}}',20)">Підвантажити ще +20 (залишилось ${{rem}})</button><button class="btn" onclick="more('${{limKey}}',9999)">Показати всі ${{its.length}}</button></div>`:(its.length>DEF_TOP?`<div class="tblftr"><button class="btn" onclick="resetLim('${{limKey}}')">Згорнути до Топ-${{DEF_TOP}}</button></div>`:"");
        return `<div class="tblbox"><div class="tblhdr"><span><span class="dot" style="background:${{c}};margin-right:6px"></span>${{l}} — показано ${{vis.length}} з ${{tot}}</span>${{fb&&fb[1]?`<a href="${{esc(fb[1])}}" target="_blank" style="font-weight:500">Пошук на сайті ↗</a>`:""}}</div><table><thead><tr><th>#</th><th>Під ключ</th><th>Ориг. ціна</th><th>Доставка / Мито</th><th>Відгуки / Продажі</th><th>Товар</th></tr></thead><tbody>${{rows}}</tbody></table>${{ftr}}</div>`;
      }}).join("");
      body=`<div class="body">${{barsHtml}}<div class="tabs"><div style="display:flex;flex-wrap:wrap;gap:6px">${{tBtns}}</div>${{sBtns}}</div>${{tbls}}</div>`;
    }}
    const openLink=IS_SINGLE?"":`<a href="reports/${{encodeURIComponent(tid)}}.html" target="_blank" class="btn" onclick="event.stopPropagation()" style="text-decoration:none">Окремий звіт ↗</a>`;
    const togBtn=IS_SINGLE?"":`<span class="btn">${{isO?"▲ Згорнути":"▼ Розгорнути"}}</span>`;
    const d=document.createElement("div");d.className="card";
    d.innerHTML=`<div class="chdr" onclick="tog('${{tid}}')"><div class="row"><div><div class="mut mono">${{esc(tid)}} · ~${{w}} кг</div><div style="font-weight:700;font-size:15px;margin-top:2px">${{esc(title)}}</div></div><div style="display:flex;gap:6px;flex-wrap:wrap">${{openLink}}${{togBtn}}</div></div><div class="pills">${{pills}}</div></div>${{body}}`;
    root.appendChild(d);
  }});
}}
window.tog=id=>{{if(IS_SINGLE)return;if(st.open.has(id))st.open.delete(id);else st.open.add(id);draw();}};
window.setT=(id,t)=>{{st.tab[id]=t;draw();}};
window.setS=(id,s)=>{{st.sort[id]=s;draw();}};
window.more=(k,add)=>{{st.lim[k]=(st.lim[k]||DEF_TOP)+add;draw();}};
window.resetLim=k=>{{st.lim[k]=DEF_TOP;draw();}};
const qEl=document.getElementById("q");if(qEl)qEl.oninput=e=>{{st.q=e.target.value;draw();}};
const eEl=document.getElementById("exp");if(eEl)eEl.onclick=()=>{{DATA.forEach(x=>st.open.add(x[0]));draw();}};
const cEl=document.getElementById("col");if(cEl)cEl.onclick=()=>{{st.open.clear();draw();}};
draw();
</script></body></html>"""


def build_catalog_report_html(bundle: dict[str, Any], top_n: int = 10) -> str:
    """Build master offline HTML index with all products and full per-channel expandable offers."""
    products = _prepare_catalog_products(bundle)
    return _render_catalog_page(
        products,
        gen_at=bundle.get("generated_at", ""),
        page_title=f"Каталог товарів ({len(products)} позицій) — усі канали + окремі звіти",
        top_n=top_n,
        is_single_product=False,
    )


def write_per_task_html_reports(bundle: dict[str, Any], out_dir: Path, top_n: int = 10) -> list[Path]:
    """Write an individual standalone HTML report output/reports/<TASK_ID>.html for each product."""
    products = _prepare_catalog_products(bundle)
    reports_dir = out_dir / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    gen_at = bundle.get("generated_at", "")
    written: list[Path] = []
    for prod in products:
        tid = str(prod[0])
        title = str(prod[1])
        safe_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", tid)
        p_path = reports_dir / f"{safe_id}.html"
        p_path.write_text(
            _render_catalog_page(
                [prod],
                gen_at=gen_at,
                page_title=f"{tid}: {title}",
                top_n=top_n,
                is_single_product=True,
            ),
            encoding="utf-8",
        )
        written.append(p_path)
    return written


def _load_dotenv_vars(search_dirs: list[Path]) -> dict[str, str]:
    env_vars: dict[str, str] = {}
    for d in search_dirs:
        env_file = d / ".env"
        if not env_file.is_file():
            continue
        try:
            for raw_line in env_file.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k and k not in env_vars:
                    env_vars[k] = v
        except Exception:
            pass
    return env_vars


def push_bundle_to_webhook(bundle: dict[str, Any], webhook_url: str, sync_secret: str = "", timeout: float = 20.0) -> bool:
    if not webhook_url:
        return False
    payload = {
        "action": "ingest_relay_bundle",
        "secret": sync_secret,
        "bundle": bundle,
    }
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        webhook_url,
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    ctx = ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            return 200 <= getattr(resp, "status", 200) < 300
    except Exception as exc:
        print(f"[relay] Webhook push warning: {exc}", file=sys.stderr)
        return False


# ---------------------------------------------------------------------------
# Offline Self-Test (--self-test, zero network)
# ---------------------------------------------------------------------------

def run_self_test() -> int:
    print("[relay] Running offline --self-test on embedded HTML/JSON fixtures...")

    sample_task = {
        "task_id": "SELFTEST-001",
        "raw_query": 'Монітор 43" LG 43UN700-B',
        "category": "monitors_large_format",
        "pickup_regions": ["Київ", "Житомир"],
        "require_local_pickup": True,
        "target_price_uah": 18500,
    }

    # 1. OLX HTML fixture
    olx_html = """
    <html><body>
      <div data-cy="l-card">
        <a href="/d/uk/obyavlenie/monitor-lg-43un700-kyiv-IDTest123.html"><h4>Монітор LG 43UN700-B 4K IPS</h4></a>
        <p>13 500 грн</p>
        <span>Вживане</span>
        <span>Київ, Печерський - Сьогодні</span>
      </div>
    </body></html>
    """
    olx_offers, olx_ml = parse_olx_html(olx_html, sample_task, "https://www.olx.ua/uk/list/ko/q-LG/")
    assert len(olx_offers) == 1, f"Expected 1 OLX offer, got {len(olx_offers)}"
    assert olx_offers[0]["url"].endswith("/d/uk/obyavlenie/monitor-lg-43un700-kyiv-IDTest123.html")
    assert olx_offers[0]["price_raw"] == 13500.0
    assert olx_offers[0]["location"] == "Київ, Печерський - Сьогодні"
    assert olx_offers[0]["raw_condition"] == "Вживане"
    assert olx_ml is None

    # 2. Rozetka goods payload fixture
    rz_goods = [
        {
            "id": 389102002,
            "title": 'Монітор 42.5" LG 43SQ700S-W 4K IPS',
            "price": 18999,
            "price_pcs": "18 999 ₴",
            "href": "https://rozetka.com.ua/ua/lg-43sq700s-w/p389102002/",
            "seller_id": 5,
            "sell_status": "available",
            "product": {"state": "new"},
        }
    ]
    rz_offers, rz_ml = parse_rozetka_goods(rz_goods, sample_task, "https://rozetka.com.ua/ua/search/?text=LG")
    assert len(rz_offers) == 1
    assert rz_offers[0]["trust_tier"] == 1
    assert rz_offers[0]["store_name"] == "Rozetka.ua"
    assert rz_ml is None

    # 3. Prom HTML fixture
    prom_html = """
    <html><body>
      <div data-qaid="product_block">
        <a data-qaid="product_link" href="/ua/p9994301-lg-43sq700s.html">
          <span data-qaid="product_name">Монітор LG 43SQ700S-W 4K</span>
        </a>
        <span data-qaid="product_price">17 800 ₴</span>
        <span data-qaid="company_name">TechShop UA</span>
        <span data-qaid="product_presence">В наявності</span>
      </div>
    </body></html>
    """
    prom_offers, prom_ml = parse_prom_html(prom_html, sample_task, "https://prom.ua/ua/search?search_term=LG")
    assert len(prom_offers) == 1
    assert prom_offers[0]["url"] == "https://prom.ua/ua/p9994301-lg-43sq700s.html"
    assert prom_offers[0]["price_raw"] == 17800.0
    assert prom_ml is None

    # 4. Hotline JSON-LD fixture
    hotline_html = """
    <html><head>
      <script type="application/ld+json">
        {"@type": "Product", "name": "LG 43UN700-B", "url": "https://hotline.ua/ua/computer-monitory/lg-43un700-b/", "offers": {"lowPrice": "21999", "offerCount": 7, "priceCurrency": "UAH"}}
      </script>
    </head><body></body></html>
    """
    hl_offers, hl_ml = parse_hotline_html(hotline_html, sample_task, "https://hotline.ua/ua/sr/?q=LG")
    assert len(hl_offers) == 1
    assert hl_offers[0]["price_raw"] == 21999.0
    assert hl_offers[0]["orders_or_reviews"] == 7
    assert hl_ml is None

    # 5. AliExpress JSON + Welcome Deal un-masking + x5sec fail-closed fallback
    ali_good_html = (
        '<script>window._init_data_={"mods":{"itemList":{"content":[{"productId":"100500777",'
        '"title":{"displayTitle":"SMLIGHT SLZB-06 Zigbee PoE Coordinator"},'
        '"prices":{"salePrice":{"minPrice":29.5,"formattedPrice":"$29.50","currencyCode":"USD"}},'
        '"store":{"storeName":"SMLIGHT Official Store"},'
        '"sellingPoints":[{"tagContent":{"tagText":"Choice"}},{"tagContent":{"tagText":"Free shipping"}}]}]}}};</script>'
    )
    ali_offers, ali_ml = parse_aliexpress_html(ali_good_html, sample_task, "https://www.aliexpress.com/wholesale?SearchText=SLZB-06")
    assert len(ali_offers) == 1
    assert ali_offers[0]["url"] == "https://www.aliexpress.com/item/100500777.html"
    assert ali_ml is None

    ali_welcome_html = (
        '<html><body><a href="https://www.aliexpress.com/item/100500999888.html">'
        'ALIENTEK T90B Soldering Iron 140W US $33.09 New shoppers - US $8.13 500+ sold Free shipping'
        '</a></body></html>'
    )
    ali_w_offers, ali_w_ml = parse_aliexpress_html(
        ali_welcome_html, sample_task, "https://www.aliexpress.com/wholesale?SearchText=T90B"
    )
    assert len(ali_w_offers) == 1
    assert ali_w_offers[0]["price_raw"] == 33.09
    assert ali_w_offers[0]["specs"]["is_welcome_deal_detected"] is True
    assert ali_w_offers[0]["specs"]["welcome_price_usd"] == 33.09
    assert ali_w_offers[0]["specs"]["welcome_discount_usd"] == 8.13
    assert ali_w_offers[0]["specs"]["est_existing_price_usd"] == 35.74
    assert ali_w_ml is None

    ali_waf_html = "<html><body><script>var x5sec = 'punish_token';</script></body></html>"
    ali_waf_offers, ali_waf_ml = parse_aliexpress_html(ali_waf_html, sample_task, "https://www.aliexpress.com/wholesale?SearchText=SLZB-06")
    assert ali_waf_offers == []
    assert ali_waf_ml is not None
    assert ali_waf_ml["reason_status"] == "ANTIBOT_CHALLENGE_PUNISH"

    # 6. Markdown bundle generation
    bundle = {
        "schema_version": "1.0",
        "generated_at": "2026-11-25T16:40:00Z",
        "source_ip_mode": "residential_local",
        "tasks": [
            {
                **sample_task,
                "offers": olx_offers + rz_offers + prom_offers + hl_offers + ali_offers + ali_w_offers,
                "manual_links": [ali_waf_ml],
                "channel_summary": {
                    "olx": {"status": "VERIFIED", "offers_count": 1},
                    "rozetka": {"status": "VERIFIED", "offers_count": 1},
                    "prom": {"status": "VERIFIED", "offers_count": 1},
                    "hotline": {"status": "VERIFIED", "offers_count": 1},
                    "aliexpress": {"status": "MANUAL_CHECK_LINK", "offers_count": 1},
                },
            }
        ],
    }
    md = build_copy_to_antigravity_markdown(bundle)
    assert "SELFTEST-001" in md
    assert "https://www.olx.ua/d/uk/obyavlenie/monitor-lg-43un700-kyiv-IDTest123.html" in md
    assert "ANTIBOT_CHALLENGE_PUNISH" in md
    assert "Welcome Deal; для існуючого акаунта орієнтовно ~$35.74 до купонів" in md

    # 7. Pagination URL builder & clamping checks
    assert build_paginated_search_url("prom", "https://prom.ua/ua/search?search_term=LG", 1) == "https://prom.ua/ua/search?search_term=LG"
    assert build_paginated_search_url("prom", "https://prom.ua/ua/search?search_term=LG&page=1", 2) == "https://prom.ua/ua/search?search_term=LG&page=2"
    assert build_paginated_search_url("rozetka", "https://rozetka.com.ua/ua/search/?text=LG", 3) == "https://rozetka.com.ua/ua/search/?text=LG&page=3"
    assert build_paginated_search_url("aliexpress", "https://www.aliexpress.com/wholesale?SearchText=SLZB-06", 2) == "https://www.aliexpress.com/wholesale?SearchText=SLZB-06&page=2"
    assert build_paginated_search_url("amazon_de", "https://www.amazon.de/s?k=mini+pc", 2) == "https://www.amazon.de/s?k=mini+pc&page=2"
    assert clamp_max_pages(0) == 1
    assert clamp_max_pages(99) == 5

    # 8. Wide-Scout CLI & query selection + Chrome lock helper sanity check
    assert parse_cli_args([]).wide_scout is False
    ws_args = parse_cli_args(["--wide-scout", "--pages", "5"])
    assert ws_args.wide_scout is True
    assert ws_args.pages == 1
    assert _select_wide_scout_query(
        {"raw_query": "Long (details): A / B", "queries_i18n": {"uk": "Широкий запит", "en": "Broad query"}},
        "aliexpress",
    ) == "Broad query"
    assert _is_chrome_profile_locked("/nonexistent/omni/profile/path") is False

    print("[relay] --self-test PASSED (OLX, Rozetka, Prom, Hotline, AliExpress + Welcome Deal + x5sec fail-closed, Markdown, Pagination, Wide-Scout).")
    return 0


def merge_and_verify_with_link_bank(
    harvested_tasks: list[dict[str, Any]],
    bank_path: Path,
    now_iso: str,
) -> dict[str, Any]:
    """
    Two-stage Searcher -> Verifier + Persistent Link Bank:
      - Verifies every newly harvested offer against strict relevance & in_stock gates.
      - Tracks Verification Pass Rate (verified / raw); flags < 50% as LOW_PRECISION.
      - Persists verified offers into output/link_bank.json and reuses cached verified
        offers when a channel temporarily fails (CAPTCHA / 403) so good links are never lost.
    """
    bank: dict[str, dict[str, Any]] = {}
    if bank_path.is_file():
        try:
            loaded = json.loads(bank_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                bank = loaded
        except Exception:
            bank = {}

    summary: dict[str, Any] = {}
    for t in harvested_tasks:
        tid = t.get("task_id", "")
        if not tid or tid == "SAVED_BROWSER_IMPORT":
            continue
        weight_kg = float(t.get("estimated_weight_kg") or 1.0)
        raw_offers = list(t.get("offers") or [])
        verified_live: list[dict[str, Any]] = []
        live_urls: set[str] = set()
        live_channels_with_verified: set[str] = set()

        for o in raw_offers:
            landed, _, _ = _estimate_landed_uah_local(o, weight_kg)
            if _passes_relevance_filter(o, t, landed):
                o_copy = dict(o)
                specs = dict(o_copy.get("specs") or {})
                specs["verified_at"] = now_iso
                specs["from_link_bank"] = False
                o_copy["specs"] = specs
                verified_live.append(o_copy)
                u = o_copy.get("url", "")
                if u:
                    live_urls.add(u)
                    bank.setdefault(tid, {})[u] = o_copy
                live_channels_with_verified.add((o_copy.get("channel") or "").lower())

        raw_cnt = len(raw_offers)
        ver_cnt = len(verified_live)
        pass_rate = round((ver_cnt / raw_cnt) * 100.0, 1) if raw_cnt > 0 else 0.0
        v_status = "PASS" if (raw_cnt == 0 or pass_rate >= 50.0) else "LOW_PRECISION"

        reused_cached = 0
        for u, cached_offer in (bank.get(tid) or {}).items():
            if u in live_urls:
                continue
            ch = (cached_offer.get("channel") or "").lower()
            # Reuse cached verified offers for channels that returned 0 verified offers in this run
            if ch not in live_channels_with_verified:
                landed, _, _ = _estimate_landed_uah_local(cached_offer, weight_kg)
                if _passes_relevance_filter(cached_offer, t, landed):
                    c_copy = dict(cached_offer)
                    c_specs = dict(c_copy.get("specs") or {})
                    c_specs["from_link_bank"] = True
                    c_copy["specs"] = c_specs
                    t["offers"].append(c_copy)
                    reused_cached += 1

        v_rep = {
            "raw_count": raw_cnt,
            "verified_count": ver_cnt,
            "pass_rate_pct": pass_rate,
            "status": v_status,
            "cached_reused": reused_cached,
        }
        t["verifier_report"] = v_rep
        summary[tid] = v_rep
        flag = "OK" if v_status == "PASS" else "LOW_PRECISION (<50% — narrow query!)"
        print(
            f"[verifier] {tid}: {ver_cnt}/{raw_cnt} verified ({pass_rate}% {flag}) | Link Bank reused: {reused_cached}"
        )

    bank_path.parent.mkdir(parents=True, exist_ok=True)
    bank_path.write_text(json.dumps(bank, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def parse_cli_args(
    argv: Optional[list[str]] = None,
    *,
    script_dir: Optional[Path] = None,
) -> argparse.Namespace:
    base_dir = script_dir or Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(
        prog="omni_residential_harvester",
        description="Zero-dependency Residential IP Relay Harvester for Omni Shopping Agent",
    )
    parser.add_argument(
        "--tasks",
        default=str(base_dir / "relay_tasks.json"),
        help="Path to relay_tasks.json manifest",
    )
    parser.add_argument(
        "--output-dir",
        default=str(base_dir / "output"),
        help="Output directory for relay JSON and COPY_TO_ANTIGRAVITY.md",
    )
    parser.add_argument(
        "--saved-dir",
        default=str(base_dir / "saved_pages"),
        help="Directory with manually saved Chrome Ctrl+S HTML/HTM pages",
    )
    parser.add_argument(
        "--parse-saved",
        action="store_true",
        help="Parse only saved_pages/*.html|*.htm without hitting the network",
    )
    parser.add_argument("--chrome", action="store_true", help="Allow local Chrome/Edge --headless=new --dump-dom for OLX/AliExpress if available")
    parser.add_argument(
        "--chrome-profile",
        default=os.environ.get("OMNI_CHROME_PROFILE_DIR", ""),
        help="Optional local Chrome user-data-dir (e.g. data/chrome_profile) for logged-in prices",
    )
    parser.add_argument("--webhook-url", default="", help="Optional Google Apps Script / webhook URL for direct push")
    parser.add_argument("--timeout", type=float, default=15.0, help="HTTP timeout in seconds")
    parser.add_argument("--max-workers", type=int, default=4, help="Parallel channel workers per task")
    parser.add_argument(
        "--pages",
        type=int,
        default=1,
        help="Max result pages per query for supported channels (1..5, default: 1)",
    )
    parser.add_argument(
        "--wide-scout",
        action="store_true",
        default=False,
        help="Phase-1 Market Radar mode: execute at most 1 broad query per channel and 1 page",
    )
    parser.add_argument(
        "--interactive-browser",
        action="store_true",
        default=os.environ.get("OMNI_INTERACTIVE_BROWSER", "0").strip().lower() in ("1", "true", "yes", "on"),
        help="Use local Chrome CDP / Playwright persistent window with human CAPTCHA pause (no manual Ctrl+S)",
    )
    parser.add_argument("--self-test", action="store_true", help="Run offline parser sanity checks and exit")
    args = parser.parse_args(argv)
    args.pages = 1 if args.wide_scout else clamp_max_pages(args.pages)
    return args


def main(argv: Optional[list[str]] = None) -> int:
    global _APIFY_LOW_BALANCE, _ACTIVE_CHROME_PROFILE, _INTERACTIVE_BROWSER_ENABLED
    script_dir = Path(__file__).resolve().parent
    args = parse_cli_args(argv, script_dir=script_dir)
    _INTERACTIVE_BROWSER_ENABLED = bool(args.interactive_browser)
    raw_profile = (args.chrome_profile or "").strip()
    if raw_profile and _is_chrome_profile_locked(raw_profile):
        print(
            f"[chrome-lock] WARNING: Chrome profile '{raw_profile}' is currently locked by an open Chrome window — "
            "skipping profile to avoid lock hang and falling back cleanly.",
            file=sys.stderr,
        )
        _ACTIVE_CHROME_PROFILE = None
    else:
        _ACTIVE_CHROME_PROFILE = raw_profile or None

    if args.self_test:
        return run_self_test()

    apify_tok = _get_apify_token()
    if apify_tok:
        bal = check_apify_balance(apify_tok)
        if bal:
            print(
                f"[apify] Balance: ${bal['remaining_usd']:.2f} / ${bal['max_usd']:.2f} remaining "
                f"(used ${bal['used_usd']:.2f}, resets {bal['reset_at']})"
            )
            if bal["remaining_usd"] < 0.10:
                _APIFY_LOW_BALANCE = True
                print("[apify] WARNING: Balance < $0.10 — switching to local HTTP fallback.")
        else:
            print("[apify] Token found (balance check unavailable).")

    saved_dir = Path(args.saved_dir)
    started = time.time()
    harvested_tasks: list[dict[str, Any]] = []

    if args.parse_saved:
        print(f"[relay] Parsing manually saved browser pages from {saved_dir} (offline mode)...")
        saved_bundle_task = parse_saved_pages_dir(saved_dir)
        harvested_tasks.append(saved_bundle_task)
        print(
            f"[relay]   -> {len(saved_bundle_task['offers'])} direct offers, "
            f"{len(saved_bundle_task['manual_links'])} manual check link(s)."
        )
    else:
        tasks_path = Path(args.tasks)
        if not tasks_path.is_file():
            print(f"[relay] ERROR: Tasks file not found: {tasks_path}", file=sys.stderr)
            return 1

        raw_manifest = json.loads(tasks_path.read_text(encoding="utf-8"))
        raw_tasks = raw_manifest.get("tasks") if isinstance(raw_manifest, dict) else raw_manifest
        if not isinstance(raw_tasks, list) or not raw_tasks:
            print("[relay] ERROR: No tasks found in manifest.", file=sys.stderr)
            return 1

        if args.wide_scout:
            print("[relay] Mode: WIDE-SCOUT (Phase-1 Market Radar: max 1 broad query/channel, 1 page)")

        chrome_path = _find_chrome_path() if args.chrome else None
        if args.chrome:
            resolved_prof = _resolve_chrome_profile_dir()
            print(
                f"[relay] Local browser for DOM dump: {chrome_path or 'not found (HTTP fallback)'}"
                + (f" (profile: {resolved_prof})" if resolved_prof else "")
            )

        for t in raw_tasks:
            if not isinstance(t, dict):
                continue
            print(f"[relay] Harvesting {t.get('task_id', 'TASK')}: {t.get('raw_query', '')} ...")
            res = run_task_harvest(
                t,
                use_chrome=args.chrome,
                chrome_path=chrome_path,
                timeout=args.timeout,
                max_workers=args.max_workers,
                max_pages=args.pages,
                wide_scout=args.wide_scout,
            )
            harvested_tasks.append(res)
            print(
                f"[relay]   -> {len(res['offers'])} direct offers, {len(res['manual_links'])} manual check link(s)."
            )

        if saved_dir.is_dir():
            has_saved_html = any(
                p.is_file() and p.suffix.lower() in (".html", ".htm")
                for p in saved_dir.iterdir()
            )
            if has_saved_html:
                print(f"[relay] Found saved browser HTML pages in {saved_dir}, parsing...")
                saved_bundle_task = parse_saved_pages_dir(saved_dir)
                if saved_bundle_task["offers"] or saved_bundle_task["manual_links"]:
                    harvested_tasks.append(saved_bundle_task)
                    print(
                        f"[relay]   -> SAVED_BROWSER_IMPORT: {len(saved_bundle_task['offers'])} direct offers, "
                        f"{len(saved_bundle_task['manual_links'])} manual check link(s)."
                    )

    now_utc = dt.datetime.now(dt.timezone.utc)
    now_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    link_bank_path = out_dir / "link_bank.json"
    verifier_summary = merge_and_verify_with_link_bank(harvested_tasks, link_bank_path, now_iso)

    bundle = {
        "schema_version": "1.0",
        "generated_at": now_iso,
        "source_ip_mode": "saved_browser_html" if args.parse_saved else "residential_local",
        "wide_scout": bool(args.wide_scout),
        "elapsed_sec": round(time.time() - started, 2),
        "verifier_summary": verifier_summary,
        "tasks": harvested_tasks,
    }

    ts_name = now_utc.strftime("%Y%m%d_%H%M%S")
    timestamped_json = out_dir / f"relay_result_{ts_name}.json"
    latest_json = out_dir / "latest_relay_result.json"
    md_path = out_dir / "COPY_TO_ANTIGRAVITY.md"

    json_text = json.dumps(bundle, ensure_ascii=False, indent=2)
    timestamped_json.write_text(json_text, encoding="utf-8")
    latest_json.write_text(json_text, encoding="utf-8")

    md_text = build_copy_to_antigravity_markdown(bundle)
    md_path.write_text(md_text, encoding="utf-8")

    catalog_html_path = out_dir / "CATALOG_REPORT.html"
    catalog_html_path.write_text(build_catalog_report_html(bundle, top_n=10), encoding="utf-8")
    per_task_paths = write_per_task_html_reports(bundle, out_dir, top_n=10)

    env_vars = _load_dotenv_vars([script_dir, script_dir.parent, Path.cwd()])
    webhook_url = (
        args.webhook_url
        or os.environ.get("GSHEETS_WEBHOOK_URL", "")
        or os.environ.get("OMNI_GSHEETS_WEBAPP_URL", "")
        or env_vars.get("GSHEETS_WEBHOOK_URL", "")
        or env_vars.get("OMNI_GSHEETS_WEBAPP_URL", "")
    ).strip()
    sync_secret = (
        os.environ.get("OMNI_GSHEETS_SYNC_SECRET", "")
        or env_vars.get("OMNI_GSHEETS_SYNC_SECRET", "")
    ).strip()
    if webhook_url:
        pushed = push_bundle_to_webhook(bundle, webhook_url, sync_secret=sync_secret, timeout=args.timeout)
        print(f"[relay] Webhook push: {'OK' if pushed else 'FAILED (local files still saved)'}")

    print(f"[relay] Saved JSON: {latest_json}")
    print(f"[relay] Saved Link Bank: {link_bank_path}")
    print(f"[relay] Saved Markdown: {md_path}")
    print(f"[relay] Saved HTML Catalog: {catalog_html_path} (+{len(per_task_paths)} per-task reports)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
