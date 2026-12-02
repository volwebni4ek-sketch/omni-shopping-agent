from __future__ import annotations

import html
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Optional, Sequence

from bs4 import BeautifulSoup
from pydantic import BaseModel, Field

DEFAULT_ALIEXPRESS_ORDERS_URL = "https://www.aliexpress.com/p/order/index.html"

LOGIN_URL_MARKERS: tuple[str, ...] = (
    "passport.aliexpress",
    "login.aliexpress",
    "aliexpress.com/login",
)

ANTIBOT_MARKERS: tuple[str, ...] = (
    "x5sec",
    "_____tmd_____",
    "baxia",
    "punish",
    "cf-turnstile",
    "validatecaptcha",
)

INACTIVE_ORDER_STATUS_TOKENS: tuple[str, ...] = (
    "closed",
    "cancelled",
    "canceled",
    "unpaid",
    "refund",
)

STOP_WORDS: frozenset[str] = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "from",
        "into",
        "new",
        "hot",
        "sale",
        "original",
        "free",
        "shipping",
        "version",
        "edition",
        "model",
        "type",
        "set",
        "pcs",
        "piece",
        "pieces",
        "high",
        "quality",
        "для",
        "або",
        "та",
        "від",
        "під",
        "при",
        "без",
        "не",
        "на",
        "по",
        "із",
        "чи",
        "як",
        "це",
        "pro",  # wait: keep 'pro' for Pixel 10 Pro / iPhone 16 Pro matching? Let's NOT exclude 'pro'!
    }
    - {"pro"}
)

_PRICE_PATTERNS: list[tuple[re.Pattern[str], Optional[str]]] = [
    (re.compile(r"US\s*\$\s*(\d+(?:[.,]\d+)?)", re.IGNORECASE), "USD"),
    (re.compile(r"\$\s*(\d+(?:[.,]\d+)?)"), "USD"),
    (re.compile(r"(\d+(?:[.,]\d+)?)\s*USD\b", re.IGNORECASE), "USD"),
    (re.compile(r"€\s*(\d+(?:[.,]\d+)?)"), "EUR"),
    (re.compile(r"(\d+(?:[.,]\d+)?)\s*EUR\b", re.IGNORECASE), "EUR"),
    (re.compile(r"(\d+(?:[\s\u00a0]?\d+)*(?:[.,]\d+)?)\s*(?:UAH|грн\.?|₴)", re.IGNORECASE), "UAH"),
    (re.compile(r"₴\s*(\d+(?:[\s\u00a0]?\d+)*(?:[.,]\d+)?)"), "UAH"),
]

_ORDER_ID_RE = re.compile(
    r"(?:order\s*(?:id|no\.?|number|#)|замовлення\s*№?)\s*:?\s*(\d{8,24})",
    re.IGNORECASE,
)
_DATE_RE = re.compile(
    r"\b(\d{4}-\d{2}-\d{2}(?:\s+\d{2}:\d{2}(?::\d{2})?)?|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d{1,2},?\s+\d{4})\b",
    re.IGNORECASE,
)
_ORDER_KEY_RE = re.compile(r'"(?:orderList|orders|subOrderList|childOrderList)"\s*:\s*\[')
_TOKEN_RE = re.compile(r"[a-z0-9а-яіїєґ]+(?:[.+/-][a-z0-9а-яіїєґ]+)*", re.IGNORECASE)

_STATUS_KEYWORDS: tuple[str, ...] = (
    "awaiting shipment",
    "awaiting delivery",
    "to ship",
    "shipped",
    "in transit",
    "completed",
    "finished",
    "delivered",
    "closed",
    "cancelled",
    "canceled",
    "unpaid",
    "refund",
)

_DEVICE_ECOSYSTEM_TOKENS: frozenset[str] = frozenset(
    {
        "iphone",
        "pixel",
        "samsung",
        "galaxy",
        "xiaomi",
        "redmi",
        "poco",
        "oneplus",
        "huawei",
        "ipad",
        "macbook",
    }
)


class AliExpressOrderItem(BaseModel):
    order_id: str
    title: str
    price_raw: float = 0.0
    currency: str = "USD"
    order_date: str = ""
    order_status: str = ""
    product_url: str = ""
    store_name: str = ""


class OrderTaskMatch(BaseModel):
    order: AliExpressOrderItem
    task_id: str
    task_query: str
    match_score: float = Field(..., ge=0.0, le=1.0)
    matched_tokens: list[str] = Field(default_factory=list)


class OrderSyncResult(BaseModel):
    status: Literal["OK", "NEEDS_LOGIN", "WAITING_HUMAN", "CHROME_UNAVAILABLE", "ERROR"]
    message_uk: str
    orders_found: list[AliExpressOrderItem] = Field(default_factory=list)
    new_purchases_logged: list[AliExpressOrderItem] = Field(default_factory=list)
    matched_tasks: list[OrderTaskMatch] = Field(default_factory=list)


def get_default_chrome_profile_dir() -> Path:
    return Path(os.environ.get("OMNI_CHROME_PROFILE_DIR", "data/chrome_profile"))


def _normalize_url(raw_url: Any) -> str:
    url = str(raw_url or "").strip()
    if not url:
        return ""
    if url.startswith("//"):
        return f"https:{url}"
    if url.startswith("/"):
        return f"https://www.aliexpress.com{url}"
    return url


def _parse_price_and_currency(value: Any, fallback_currency: str = "USD") -> tuple[float, str]:
    if value is None:
        return 0.0, fallback_currency

    if isinstance(value, (int, float)):
        return round(float(value), 2), fallback_currency

    if isinstance(value, dict):
        cur = str(
            value.get("currency")
            or value.get("currencyCode")
            or value.get("currencySymbol")
            or fallback_currency
        ).strip()
        if cur in ("$", "US$", "US $"):
            cur = "USD"
        elif cur == "€":
            cur = "EUR"
        elif cur in ("₴", "грн"):
            cur = "UAH"
        cur = cur.upper() if cur else fallback_currency

        for key in ("value", "amount", "price", "payAmount", "actualFee", "centAmount"):
            if key in value and value[key] is not None:
                parsed_val, parsed_cur = _parse_price_and_currency(value[key], cur)
                if parsed_val > 0 or isinstance(value[key], (int, float)):
                    return parsed_val, parsed_cur
        if "cent" in value and isinstance(value["cent"], (int, float)):
            return round(float(value["cent"]) / 100.0, 2), cur
        for key in ("formatedAmount", "formattedAmount", "display", "text"):
            if key in value and value[key]:
                return _parse_price_and_currency(value[key], cur)
        return 0.0, cur

    text = str(value).strip()
    if not text:
        return 0.0, fallback_currency

    for pattern, detected_cur in _PRICE_PATTERNS:
        m = pattern.search(text)
        if m:
            num_str = m.group(1).replace(" ", "").replace("\u00a0", "").replace(",", ".")
            try:
                return round(float(num_str), 2), detected_cur or fallback_currency
            except ValueError:
                continue

    plain = re.search(r"(\d+(?:[.,]\d+)?)", text.replace(" ", "").replace("\u00a0", ""))
    if plain:
        try:
            return round(float(plain.group(1).replace(",", ".")), 2), fallback_currency
        except ValueError:
            pass
    return 0.0, fallback_currency


def _first_nonempty(d: dict[str, Any], keys: Sequence[str]) -> Any:
    for key in keys:
        val = d.get(key)
        if val is not None and val != "":
            return val
    return None


def _extract_store_name(d: dict[str, Any]) -> str:
    raw = _first_nonempty(d, ("storeName", "shopName", "sellerName", "store"))
    if isinstance(raw, dict):
        return str(_first_nonempty(raw, ("storeName", "shopName", "name", "title")) or "").strip()
    return str(raw or "").strip()


def _item_from_dict(
    item_dict: dict[str, Any],
    *,
    parent_order_id: str = "",
    parent_status: str = "",
    parent_date: str = "",
    parent_store: str = "",
    parent_currency: str = "USD",
    parent_price: float = 0.0,
) -> Optional[AliExpressOrderItem]:
    title = str(
        _first_nonempty(
            item_dict,
            ("productName", "title", "itemTitle", "subject", "skuTitle", "name"),
        )
        or ""
    ).strip()
    if not title:
        return None

    order_id = str(
        _first_nonempty(item_dict, ("orderId", "id", "parentOrderId", "bizOrderId", "subOrderId"))
        or parent_order_id
    ).strip()
    if not order_id:
        return None

    currency = str(
        _first_nonempty(item_dict, ("currency", "currencyCode")) or parent_currency or "USD"
    ).strip().upper()
    if currency in ("$", "US$", "US $"):
        currency = "USD"

    raw_price = _first_nonempty(
        item_dict,
        ("payAmount", "actualFee", "amount", "price", "totalAmount", "orderAmount", "unitPrice"),
    )
    price_raw, detected_currency = _parse_price_and_currency(raw_price, currency)
    if price_raw == 0.0 and parent_price > 0.0:
        price_raw = parent_price

    order_status = str(
        _first_nonempty(
            item_dict,
            ("orderStatus", "statusText", "orderStatusText", "viewStatus", "status"),
        )
        or parent_status
    ).strip()

    order_date = str(
        _first_nonempty(item_dict, ("gmtCreate", "orderTime", "createTime", "orderDate", "date"))
        or parent_date
    ).strip()

    product_url = _normalize_url(
        _first_nonempty(
            item_dict,
            ("productDetailUrl", "itemUrl", "productUrl", "detailUrl", "url"),
        )
    )

    store_name = _extract_store_name(item_dict) or parent_store

    return AliExpressOrderItem(
        order_id=order_id,
        title=title,
        price_raw=price_raw,
        currency=detected_currency,
        order_date=order_date,
        order_status=order_status,
        product_url=product_url,
        store_name=store_name,
    )


def _collect_orders_from_json_node(node: Any, out: list[AliExpressOrderItem]) -> None:
    if isinstance(node, list):
        for el in node:
            _collect_orders_from_json_node(el, out)
        return

    if not isinstance(node, dict):
        return

    for list_key in ("orderList", "orders"):
        raw_orders = node.get(list_key)
        if isinstance(raw_orders, list):
            for entry in raw_orders:
                if not isinstance(entry, dict):
                    continue
                parent_id = str(
                    _first_nonempty(entry, ("orderId", "id", "parentOrderId", "bizOrderId")) or ""
                ).strip()
                parent_status = str(
                    _first_nonempty(
                        entry,
                        ("orderStatus", "statusText", "orderStatusText", "viewStatus", "status"),
                    )
                    or ""
                ).strip()
                parent_date = str(
                    _first_nonempty(
                        entry, ("gmtCreate", "orderTime", "createTime", "orderDate", "date")
                    )
                    or ""
                ).strip()
                parent_store = _extract_store_name(entry)
                parent_cur = str(
                    _first_nonempty(entry, ("currency", "currencyCode")) or "USD"
                ).strip().upper()
                parent_price, parent_cur = _parse_price_and_currency(
                    _first_nonempty(
                        entry, ("payAmount", "actualFee", "amount", "price", "totalAmount")
                    ),
                    parent_cur,
                )

                sub_items_found = False
                for sub_key in ("subOrderList", "childOrderList", "orderLines", "productList", "items"):
                    sub_list = entry.get(sub_key)
                    if isinstance(sub_list, list) and sub_list:
                        for sub in sub_list:
                            if isinstance(sub, dict):
                                parsed = _item_from_dict(
                                    sub,
                                    parent_order_id=parent_id,
                                    parent_status=parent_status,
                                    parent_date=parent_date,
                                    parent_store=parent_store,
                                    parent_currency=parent_cur,
                                    parent_price=parent_price,
                                )
                                if parsed is not None:
                                    out.append(parsed)
                                    sub_items_found = True

                if not sub_items_found:
                    parsed = _item_from_dict(entry)
                    if parsed is not None:
                        out.append(parsed)

    for sub_key in ("subOrderList", "childOrderList"):
        raw_subs = node.get(sub_key)
        if isinstance(raw_subs, list):
            parent_id = str(
                _first_nonempty(node, ("orderId", "id", "parentOrderId", "bizOrderId")) or ""
            ).strip()
            parent_status = str(
                _first_nonempty(
                    node,
                    ("orderStatus", "statusText", "orderStatusText", "viewStatus", "status"),
                )
                or ""
            ).strip()
            parent_date = str(
                _first_nonempty(
                    node, ("gmtCreate", "orderTime", "createTime", "orderDate", "date")
                )
                or ""
            ).strip()
            parent_store = _extract_store_name(node)
            parent_cur = str(_first_nonempty(node, ("currency", "currencyCode")) or "USD").strip().upper()
            parent_price, parent_cur = _parse_price_and_currency(
                _first_nonempty(node, ("payAmount", "actualFee", "amount", "price", "totalAmount")),
                parent_cur,
            )
            for sub in raw_subs:
                if isinstance(sub, dict):
                    parsed = _item_from_dict(
                        sub,
                        parent_order_id=parent_id,
                        parent_status=parent_status,
                        parent_date=parent_date,
                        parent_store=parent_store,
                        parent_currency=parent_cur,
                        parent_price=parent_price,
                    )
                    if parsed is not None:
                        out.append(parsed)

    for k, v in node.items():
        if k not in ("orderList", "orders", "subOrderList", "childOrderList") and isinstance(
            v, (dict, list)
        ):
            _collect_orders_from_json_node(v, out)


def _extract_orders_from_scripts(soup: BeautifulSoup) -> list[AliExpressOrderItem]:
    extracted: list[AliExpressOrderItem] = []
    decoder = json.JSONDecoder()

    for script in soup.find_all("script"):
        text = script.string or script.get_text() or ""
        if not text.strip():
            continue

        stripped = text.strip()
        if stripped.startswith("{") or stripped.startswith("["):
            try:
                data = json.loads(stripped)
                _collect_orders_from_json_node(data, extracted)
                continue
            except json.JSONDecodeError:
                pass

        # Decode top-level JSON objects assigned to JS variables (e.g. window.runParams = {...})
        before_count = len(extracted)
        for m in re.finditer(r"=\s*(\{)", text):
            try:
                obj, _ = decoder.raw_decode(text, m.start(1))
                _collect_orders_from_json_node(obj, extracted)
            except json.JSONDecodeError:
                continue

        # Fallback: locate "orderList": [...] or "orders": [...] directly inside JS objects
        if len(extracted) == before_count:
            for m in _ORDER_KEY_RE.finditer(text):
                bracket_idx = m.end() - 1
                key_name = m.group(0).split('"')[1]
                try:
                    arr, _ = decoder.raw_decode(text, bracket_idx)
                    if isinstance(arr, list):
                        _collect_orders_from_json_node({key_name: arr}, extracted)
                except json.JSONDecodeError:
                    continue

    return extracted


def _extract_orders_from_dom(soup: BeautifulSoup) -> list[AliExpressOrderItem]:
    extracted: list[AliExpressOrderItem] = []
    containers = soup.select(
        ".order-item, [data-order-id], .order-card, .order-list-item, [class*='order-item'], [class*='order-card']"
    )

    seen_elements: set[int] = set()
    candidate_blocks: list[Any] = []
    for el in containers:
        if id(el) not in seen_elements:
            seen_elements.add(id(el))
            candidate_blocks.append(el)

    if not candidate_blocks:
        for link in soup.select('a[href*="/item/"]'):
            parent = link.find_parent(["li", "tr", "article", "section", "div"])
            block = parent if parent is not None else link
            if id(block) not in seen_elements:
                seen_elements.add(id(block))
                candidate_blocks.append(block)

    for idx, block in enumerate(candidate_blocks, start=1):
        block_text = " ".join(block.get_text(" ", strip=True).split())
        if not block_text:
            continue

        link = block.select_one('a[href*="/item/"]')
        if link is None and getattr(block, "name", "") == "a":
            link = block

        title = ""
        product_url = ""
        if link is not None:
            product_url = _normalize_url(link.get("href"))
            title = link.get_text(" ", strip=True) or str(link.get("title") or "").strip()

        if not title:
            title_el = block.select_one(
                ".product-title, .item-title, [class*='product-title'], [class*='item-title'], h3, h4"
            )
            if title_el is not None:
                title = title_el.get_text(" ", strip=True)
        if not title:
            img = block.select_one("img[alt]")
            if img is not None:
                title = str(img.get("alt") or "").strip()
        if not title:
            continue

        order_id = str(block.get("data-order-id") or block.get("data-id") or "").strip()
        if not order_id:
            id_holder = block.select_one("[data-order-id]")
            if id_holder is not None:
                order_id = str(id_holder.get("data-order-id") or "").strip()
        if not order_id:
            m_id = _ORDER_ID_RE.search(block_text)
            if m_id:
                order_id = m_id.group(1)
        if not order_id and product_url:
            m_item = re.search(r"/item/(\d+)\.html", product_url)
            if m_item:
                order_id = f"item_{m_item.group(1)}_{idx}"
        if not order_id:
            order_id = f"dom_order_{idx}"

        price_raw, currency = _parse_price_and_currency(block_text, "USD")

        order_status = ""
        status_el = block.select_one(".order-status, [data-status], [class*='status']")
        if status_el is not None:
            order_status = status_el.get_text(" ", strip=True) or str(
                status_el.get("data-status") or ""
            ).strip()
        if not order_status:
            lower_block = block_text.lower()
            for kw in _STATUS_KEYWORDS:
                if kw in lower_block:
                    order_status = kw.title()
                    break

        order_date = ""
        date_el = block.select_one(".order-date, .order-time, [class*='date'], [class*='time']")
        if date_el is not None:
            order_date = date_el.get_text(" ", strip=True)
        if not order_date:
            m_date = _DATE_RE.search(block_text)
            if m_date:
                order_date = m_date.group(1)

        store_name = ""
        store_el = block.select_one('.store-name, [class*="store"], a[href*="/store/"]')
        if store_el is not None:
            store_name = store_el.get_text(" ", strip=True)

        extracted.append(
            AliExpressOrderItem(
                order_id=order_id,
                title=title,
                price_raw=price_raw,
                currency=currency,
                order_date=order_date,
                order_status=order_status,
                product_url=product_url,
                store_name=store_name,
            )
        )

    return extracted


def _deduplicate_orders(orders: Sequence[AliExpressOrderItem]) -> list[AliExpressOrderItem]:
    seen: set[tuple[str, str]] = set()
    unique: list[AliExpressOrderItem] = []
    for order in orders:
        key = (order.order_id.strip(), order.title[:40].lower().strip())
        if key in seen:
            continue
        seen.add(key)
        unique.append(order)
    return unique


def parse_aliexpress_orders_html(
    html_text: str, final_url: str = ""
) -> tuple[str, list[AliExpressOrderItem]]:
    """
    Parse AliExpress order history HTML/JSON into normalized AliExpressOrderItem objects.

    Security/compliance fail-closed checks:
    - Login walls (`passport.aliexpress`, `login.aliexpress`, `aliexpress.com/login`, or sign-in wall) -> ("NEEDS_LOGIN", [])
    - Anti-bot / CAPTCHA gates (`x5sec`, `baxia`, `punish`, `cf-turnstile`, `validatecaptcha`, `_____tmd_____`) -> ("WAITING_HUMAN", [])
    """
    url_lower = (final_url or "").lower()
    html_lower = (html_text or "").lower()

    if any(marker in url_lower for marker in LOGIN_URL_MARKERS):
        return ("NEEDS_LOGIN", [])

    if any(marker in url_lower for marker in ANTIBOT_MARKERS) or any(
        marker in html_lower for marker in ANTIBOT_MARKERS
    ):
        return ("WAITING_HUMAN", [])

    if not (html_text or "").strip():
        return ("OK", [])

    soup = BeautifulSoup(html_text, "html.parser")
    orders = _extract_orders_from_scripts(soup)
    if not orders:
        orders = _extract_orders_from_dom(soup)
    orders = _deduplicate_orders(orders)

    if any(marker in html_lower for marker in LOGIN_URL_MARKERS):
        if not orders or "<form" in html_lower or "sign in" in html_lower:
            return ("NEEDS_LOGIN", [])

    if not orders and (
        ("sign in" in html_lower and "register" in html_lower)
        or "sign in to view" in html_lower
        or "please sign in" in html_lower
    ):
        return ("NEEDS_LOGIN", [])

    return ("OK", orders)


def is_active_order(order: AliExpressOrderItem) -> bool:
    status_lower = (order.order_status or "").lower()
    return not any(tok in status_lower for tok in INACTIVE_ORDER_STATUS_TOKENS)


def _contains_boundary_phrase(text: str, phrase: str) -> bool:
    cleaned = " ".join((phrase or "").strip().split())
    if not cleaned:
        return False
    parts = [re.escape(part) for part in cleaned.split(" ")]
    joined = r"\s+".join(parts)
    has_ascii_alnum = bool(re.search(r"[a-z0-9]", cleaned, re.IGNORECASE))
    if not has_ascii_alnum:
        pattern = rf"(?<![a-zа-яіїєґ0-9]){joined}"
    else:
        pattern = rf"(?<![a-z0-9]){joined}(?![a-z0-9])"
    return bool(re.search(pattern, text, re.IGNORECASE))


def _tokenize(text: str) -> list[str]:
    tokens: list[str] = []
    seen: set[str] = set()
    for match in _TOKEN_RE.finditer((text or "").lower()):
        tok = match.group(0).strip(".-/+")
        if not tok:
            continue
        if len(tok) < 3 and not tok.isdigit():
            continue
        if tok in STOP_WORDS:
            continue
        if tok not in seen:
            seen.add(tok)
            tokens.append(tok)
    return tokens


def match_orders_to_tasks(
    orders: Sequence[AliExpressOrderItem],
    tasks: Sequence[dict[str, Any]],
    *,
    min_score: float = 0.55,
) -> list[OrderTaskMatch]:
    matches: list[OrderTaskMatch] = []

    for order in orders:
        if not is_active_order(order):
            continue

        order_tokens = _tokenize(order.title)
        order_token_set = set(order_tokens)

        best_match: Optional[OrderTaskMatch] = None
        for task in tasks:
            task_id = str(task.get("task_id") or "").strip()
            if not task_id:
                continue

            exclude_keywords = task.get("exclude_keywords") or []
            if any(_contains_boundary_phrase(order.title, str(kw)) for kw in exclude_keywords):
                continue

            raw_query = str(task.get("raw_query") or "").strip()
            search_queries = [str(q) for q in (task.get("search_queries") or []) if q]
            canonical_mpns = [str(m) for m in (task.get("canonical_mpns") or []) if m]

            mpn_hits = [
                mpn
                for mpn in canonical_mpns
                if len(mpn.strip()) >= 3 and _contains_boundary_phrase(order.title, mpn)
            ]

            task_text = " ".join([raw_query, *search_queries, *canonical_mpns])
            task_token_set = set(_tokenize(task_text))

            order_devices = order_token_set & _DEVICE_ECOSYSTEM_TOKENS
            task_devices = task_token_set & _DEVICE_ECOSYSTEM_TOKENS
            if order_devices and task_devices and not (order_devices & task_devices):
                continue

            overlap_tokens = [tok for tok in order_tokens if tok in task_token_set]
            overlap_ratio = len(overlap_tokens) / max(len(order_token_set), 1)

            if mpn_hits:
                score = min(1.0, 0.55 + 0.45 * overlap_ratio)
            else:
                score = min(1.0, 0.75 * overlap_ratio)

            if score < min_score:
                continue

            combined_matched: list[str] = []
            seen_matched: set[str] = set()
            for tok in [*mpn_hits, *overlap_tokens]:
                norm = tok.lower()
                if norm not in seen_matched:
                    seen_matched.add(norm)
                    combined_matched.append(tok)

            candidate = OrderTaskMatch(
                order=order,
                task_id=task_id,
                task_query=raw_query or (search_queries[0] if search_queries else task_id),
                match_score=round(score, 4),
                matched_tokens=combined_matched,
            )
            if best_match is None or candidate.match_score > best_match.match_score:
                best_match = candidate

        if best_match is not None:
            matches.append(best_match)

    return matches


async def fetch_aliexpress_orders_via_chrome(
    profile_dir: Path,
    *,
    headless: bool = True,
    timeout_ms: int = 25000,
) -> tuple[str, str, str]:
    """
    Read-only local Chrome profile fetcher for AliExpress order history.
    Never uploads cookies/tokens anywhere and never bypasses CAPTCHAs.
    """
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        return (
            "CHROME_UNAVAILABLE",
            "",
            "Playwright не встановлено. Виконайте: uv pip install playwright",
        )

    profile_path = Path(profile_dir)
    profile_path.mkdir(parents=True, exist_ok=True)

    try:
        async with async_playwright() as p:
            context = None
            try:
                context = await p.chromium.launch_persistent_context(
                    user_data_dir=str(profile_path),
                    channel="chrome",
                    headless=headless,
                )
            except Exception:
                try:
                    context = await p.chromium.launch_persistent_context(
                        user_data_dir=str(profile_path),
                        headless=headless,
                    )
                except Exception as exc:
                    return (
                        "CHROME_UNAVAILABLE",
                        "",
                        f"Локальний Chrome/Chromium недоступний: {exc}",
                    )

            try:
                page = context.pages[0] if context.pages else await context.new_page()
                await page.goto(
                    DEFAULT_ALIEXPRESS_ORDERS_URL,
                    wait_until="domcontentloaded",
                    timeout=timeout_ms,
                )
                try:
                    await page.wait_for_load_state("networkidle", timeout=min(timeout_ms, 8000))
                except Exception:
                    pass
                try:
                    await page.wait_for_selector("body", timeout=5000)
                except Exception:
                    pass

                final_url = str(page.url or DEFAULT_ALIEXPRESS_ORDERS_URL)
                html_text = await page.content()
                return ("OK", html_text, final_url)
            finally:
                await context.close()
    except Exception as exc:
        return ("ERROR", "", f"Помилка читання історії замовлень AliExpress: {exc}")


def _load_tasks(tasks_path: Path) -> list[dict[str, Any]]:
    if not tasks_path.exists():
        return []
    try:
        data = json.loads(tasks_path.read_text(encoding="utf-8"))
    except Exception:
        return []
    if isinstance(data, dict):
        tasks = data.get("tasks") or []
        return [t for t in tasks if isinstance(t, dict)]
    if isinstance(data, list):
        return [t for t in data if isinstance(t, dict)]
    return []


def _append_purchases_to_log(
    purchase_log_path: Path,
    orders: Sequence[AliExpressOrderItem],
    matches_by_order: dict[tuple[str, str], OrderTaskMatch],
) -> list[AliExpressOrderItem]:
    if purchase_log_path.exists():
        try:
            payload = json.loads(purchase_log_path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                payload = {"schema_version": "1.0", "purchases": []}
        except Exception:
            payload = {"schema_version": "1.0", "purchases": []}
    else:
        payload = {
            "schema_version": "1.0",
            "description": "Постійний журнал підтверджених покупок користувача (не залежить від видалення активних задач із relay_tasks.json).",
            "purchases": [],
        }

    purchases = payload.setdefault("purchases", [])
    existing_ids: set[str] = set()
    for entry in purchases:
        if not isinstance(entry, dict):
            continue
        for field in ("order_id", "offer_id", "purchase_id"):
            val = str(entry.get(field) or "").strip()
            if val:
                existing_ids.add(val)

    newly_logged: list[AliExpressOrderItem] = []
    for order in orders:
        if not is_active_order(order):
            continue

        ali_offer_id = f"ali_order_{order.order_id}"
        if order.order_id in existing_ids or ali_offer_id in existing_ids:
            continue

        match = matches_by_order.get((order.order_id, order.title))
        purchases.append(
            {
                "purchase_id": ali_offer_id,
                "offer_id": ali_offer_id,
                "order_id": order.order_id,
                "purchased_at": order.order_date or datetime.now(timezone.utc).isoformat(),
                "task_id": match.task_id if match else "",
                "title": order.title,
                "channel": "aliexpress",
                "url": order.product_url,
                "price_raw": order.price_raw,
                "currency": order.currency,
                "order_status": order.order_status,
                "store_name": order.store_name,
                "decision": "BOUGHT",
                "source": "aliexpress_orders_sync",
                "notes": "Синхронізовано з локальної історії замовлень AliExpress.",
            }
        )
        existing_ids.add(order.order_id)
        existing_ids.add(ali_offer_id)
        newly_logged.append(order)

    if newly_logged or not purchase_log_path.exists():
        purchase_log_path.parent.mkdir(parents=True, exist_ok=True)
        purchase_log_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    return newly_logged


async def sync_aliexpress_orders(
    *,
    tasks_path: str | Path = "local_relay/relay_tasks.json",
    purchase_log_path: str | Path = "local_relay/purchase_log.json",
    profile_dir: Optional[str | Path] = None,
    html_override: Optional[str] = None,
    url_override: str = DEFAULT_ALIEXPRESS_ORDERS_URL,
) -> OrderSyncResult:
    resolved_profile = (
        Path(profile_dir) if profile_dir is not None else get_default_chrome_profile_dir()
    )

    if html_override is not None:
        html_text = html_override
        final_url = url_override
    else:
        fetch_status, html_text, detail = await fetch_aliexpress_orders_via_chrome(resolved_profile)
        if fetch_status != "OK":
            return OrderSyncResult(
                status=fetch_status,  # type: ignore[arg-type]
                message_uk=detail or "Не вдалося отримати сторінку замовлень AliExpress.",
            )
        final_url = detail or url_override

    parse_status, orders = parse_aliexpress_orders_html(html_text, final_url)
    if parse_status == "NEEDS_LOGIN":
        return OrderSyncResult(
            status="NEEDS_LOGIN",
            message_uk=(
                f"Потрібна авторизація в AliExpress. Відкрийте локальний профіль Chrome "
                f"({resolved_profile}) один раз, увійдіть у свій акаунт AliExpress та повторіть синхронізацію. "
                "Cookies та токени залишаються виключно локально."
            ),
        )
    if parse_status == "WAITING_HUMAN":
        return OrderSyncResult(
            status="WAITING_HUMAN",
            message_uk=(
                "AliExpress показав антибот/CAPTCHA-перевірку (x5sec / punish / baxia). "
                "Синхронізацію негайно зупинено без обходу захисту. Пройдіть перевірку вручну у локальному Chrome та повторіть запуск."
            ),
        )

    tasks = _load_tasks(Path(tasks_path))
    matches = match_orders_to_tasks(orders, tasks)
    matches_by_order = {(m.order.order_id, m.order.title): m for m in matches}

    newly_logged = _append_purchases_to_log(
        Path(purchase_log_path),
        orders,
        matches_by_order,
    )

    active_count = sum(1 for o in orders if is_active_order(o))
    if not orders:
        message_uk = "У локальній історії AliExpress не знайдено жодного замовлення."
    else:
        message_uk = (
            f"Знайдено замовлень AliExpress: {len(orders)} (активних: {active_count}). "
            f"Нових покупок додано в журнал: {len(newly_logged)}. "
            f"Зіставлено із задачами: {len(matches)}."
        )

    return OrderSyncResult(
        status="OK",
        message_uk=message_uk,
        orders_found=orders,
        new_purchases_logged=newly_logged,
        matched_tasks=matches,
    )


def format_order_sync_html(result: OrderSyncResult) -> str:
    esc = html.escape
    if result.status != "OK":
        icons = {
            "NEEDS_LOGIN": "🔐",
            "WAITING_HUMAN": "🛑",
            "CHROME_UNAVAILABLE": "⚠️",
            "ERROR": "❌",
        }
        icon = icons.get(result.status, "⚠️")
        return f"{icon} <b>AliExpress Order Sync ({esc(result.status)})</b>\n{esc(result.message_uk)}"

    lines = [
        "🛒 <b>Синхронізація замовлень AliExpress</b>",
        esc(result.message_uk),
    ]

    if result.new_purchases_logged:
        lines.append("")
        lines.append(f"🆕 <b>Нові покупки ({len(result.new_purchases_logged)}):</b>")
        for idx, order in enumerate(result.new_purchases_logged[:15], start=1):
            price_part = (
                f" — <b>{order.price_raw:.2f} {esc(order.currency)}</b>"
                if order.price_raw > 0
                else ""
            )
            status_part = f" [{esc(order.order_status)}]" if order.order_status else ""
            lines.append(
                f"{idx}. {esc(order.title[:80])}{price_part}{status_part} "
                f"(<code>{esc(order.order_id)}</code>)"
            )

    if result.matched_tasks:
        lines.append("")
        lines.append(f"🎯 <b>Зіставлено із задачами ({len(result.matched_tasks)}):</b>")
        for m in result.matched_tasks[:15]:
            lines.append(
                f"• <code>{esc(m.task_id)}</code> ← {esc(m.order.title[:65])} "
                f"(score: <b>{m.match_score:.2f}</b>)"
            )

    return "\n".join(lines)
