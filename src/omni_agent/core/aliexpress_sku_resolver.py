from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable, Optional

from omni_agent.core.chrome_hub import is_chrome_profile_locked
from omni_agent.core.landed_cost import LandedCostEngine
from omni_agent.core.models import NormalizedOffer, ShoppingTask

_ANTIBOT_MARKERS = (
    "x5sec",
    "punish",
    "baxia-dialog",
    "captcha",
    "verify you are human",
    "slider",
    "passport.aliexpress.com",
)

_SKU_ACCESSORY_TRAPS = (
    "grip tape",
    "glides",
    "skates",
    "feet only",
    "dongle only",
    "receiver only",
    "cable only",
    "camera lens",
    "lens protector",
    "back film",
    "hydrogel",
    "privacy",
    "anti-spy",
    "antispy",
    "peep",
    "phone case",
    "bumper",
    "wipe only",
)


def _extract_balanced_json_after(text: str, marker_regex: str) -> Optional[dict[str, Any]]:
    """Find `marker_regex` followed by `{...}` and parse the balanced JSON object."""
    m = re.search(marker_regex, text)
    if not m:
        return None
    start = text.find("{", m.end() - 1)
    if start < 0:
        return None
    depth = 0
    in_str = False
    esc = False
    for idx in range(start, min(len(text), start + 1_500_000)):
        ch = text[idx]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                blob = text[start : idx + 1]
                try:
                    parsed = json.loads(blob)
                    return parsed if isinstance(parsed, dict) else None
                except Exception:
                    return None
    return None


def _parse_numeric_price(val: Any) -> Optional[float]:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        return f if f > 0 else None
    s = str(val).strip()
    if not s:
        return None
    # Strip currency symbols and spaces
    cleaned = re.sub(r"[^\d.,]", "", s)
    if not cleaned:
        return None
    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        parts = cleaned.split(",")
        if len(parts[-1]) in (1, 2):
            cleaned = "".join(parts[:-1]) + "." + parts[-1]
        else:
            cleaned = cleaned.replace(",", "")
    try:
        f = float(cleaned)
        return f if f > 0 else None
    except ValueError:
        return None


def _infer_currency(raw_cur: Any, formatted: str = "") -> str:
    c = str(raw_cur or "").strip().upper()
    if c in {"UAH", "USD", "EUR", "PLN", "GBP"}:
        return c
    low = (formatted or "").lower()
    if any(k in low for k in ("uah", "грн", "₴")):
        return "UAH"
    if "€" in low or "eur" in low:
        return "EUR"
    return "USD"


def extract_aliexpress_sku_matrix(html_text: str) -> dict[str, Any]:
    """
    Extract all SKU variants (label, exact price, currency, avail_qty, image_url)
    from an AliExpress product page HTML (`window.runParams` / `skuComponent` + `priceComponent`).
    Fail-closed on anti-bot / login challenges (never bypasses CAPTCHAs).
    """
    if not html_text:
        return {"status": "EMPTY", "variants": []}

    low_head = html_text[:60000].lower()
    if any(m in low_head for m in _ANTIBOT_MARKERS) and "skupricelist" not in html_text.lower():
        return {"status": "ANTIBOT_BLOCKED", "variants": []}

    if len(html_text) < 200:
        return {"status": "EMPTY", "variants": []}

    run_params = _extract_balanced_json_after(html_text, r"window\.runParams\s*=\s*\{")
    data_root: dict[str, Any] = {}
    if isinstance(run_params, dict):
        data_root = run_params.get("data") if isinstance(run_params.get("data"), dict) else run_params

    sku_comp = data_root.get("skuComponent") or data_root.get("skuModule")
    price_comp = data_root.get("priceComponent") or data_root.get("priceModule")

    if not isinstance(sku_comp, dict):
        sku_comp = _extract_balanced_json_after(html_text, r'"skuComponent"\s*:\s*\{') or _extract_balanced_json_after(
            html_text, r'"skuModule"\s*:\s*\{'
        )
    if not isinstance(price_comp, dict):
        price_comp = _extract_balanced_json_after(html_text, r'"priceComponent"\s*:\s*\{') or {}

    if not isinstance(sku_comp, dict):
        return {"status": "NO_SKU_JSON", "variants": []}

    prop_list = sku_comp.get("productSKUPropertyList") or []
    price_list = (
        (price_comp.get("skuPriceList") if isinstance(price_comp, dict) else None)
        or sku_comp.get("skuPriceList")
        or []
    )
    if not isinstance(price_list, list) or not price_list:
        return {"status": "NO_SKU_PRICES", "variants": []}

    # Map "propId:valId" -> {prop_name, val_name, image_url}
    prop_map: dict[str, dict[str, str]] = {}
    for prop in prop_list:
        if not isinstance(prop, dict):
            continue
        pid = str(prop.get("skuPropertyId") or "").strip()
        pname = str(prop.get("skuPropertyName") or "").strip()
        for val in prop.get("skuPropertyValues") or []:
            if not isinstance(val, dict):
                continue
            vid = str(val.get("propertyValueId") or val.get("propertyValueIdLong") or "").strip()
            vname = str(
                val.get("propertyValueDisplayName")
                or val.get("propertyValueName")
                or val.get("skuPropertyTips")
                or ""
            ).strip()
            img = str(val.get("skuPropertyImagePath") or val.get("skuPropertyImageSummPath") or "").strip()
            if img.startswith("//"):
                img = f"https:{img}"
            if pid and vid:
                prop_map[f"{pid}:{vid}"] = {
                    "prop_name": pname,
                    "val_name": vname,
                    "image_url": img,
                }

    variants: list[dict[str, Any]] = []
    for entry in price_list:
        if not isinstance(entry, dict):
            continue
        sku_id = str(entry.get("skuIdStr") or entry.get("skuId") or "").strip()
        sku_attr = str(entry.get("skuAttr") or "").strip()
        sku_val = entry.get("skuVal") if isinstance(entry.get("skuVal"), dict) else {}

        # Extract availability
        avail_raw = sku_val.get("availQuantity")
        if avail_raw is None:
            avail_raw = sku_val.get("inventory")
        try:
            avail_qty = int(avail_raw) if avail_raw is not None else 1
        except (TypeError, ValueError):
            avail_qty = 1

        # Extract price (prefer active/sale price over crossed-out original price)
        act_obj = sku_val.get("skuActivityAmount") if isinstance(sku_val.get("skuActivityAmount"), dict) else {}
        base_obj = sku_val.get("skuAmount") if isinstance(sku_val.get("skuAmount"), dict) else {}
        price_val = (
            _parse_numeric_price(act_obj.get("value"))
            or _parse_numeric_price(sku_val.get("actSkuCalPrice"))
            or _parse_numeric_price(base_obj.get("value"))
            or _parse_numeric_price(sku_val.get("skuCalPrice"))
            or _parse_numeric_price(act_obj.get("formatedAmount"))
            or _parse_numeric_price(base_obj.get("formatedAmount"))
        )
        if price_val is None or price_val <= 0:
            continue

        fmt_amount = str(act_obj.get("formatedAmount") or base_obj.get("formatedAmount") or "")
        currency = _infer_currency(
            act_obj.get("currency") or base_obj.get("currency"),
            formatted=fmt_amount,
        )

        # Decode skuAttr like "14:193#iPhone 16 Pro;5:361386#2PCS HD"
        parts_labels: list[str] = []
        image_url = ""
        for token in [t.strip() for t in sku_attr.split(";") if t.strip()]:
            id_part, _, hash_label = token.partition("#")
            meta = prop_map.get(id_part.strip())
            if meta:
                lbl = meta["val_name"] or hash_label.strip()
                if meta["image_url"] and not image_url:
                    image_url = meta["image_url"]
            else:
                lbl = hash_label.strip()
            if lbl and lbl.lower() not in {"china", "cn"}:
                parts_labels.append(lbl)

        label = " · ".join(parts_labels) if parts_labels else (sku_attr[:60] or f"SKU #{sku_id}")
        variants.append(
            {
                "sku_id": sku_id,
                "sku_attr": sku_attr,
                "label": label,
                "price_val": round(float(price_val), 2),
                "currency": currency,
                "formatted_price": fmt_amount or f"{price_val:.2f} {currency}",
                "avail_qty": avail_qty,
                "image_url": image_url,
            }
        )

    return {"status": "OK" if variants else "NO_VALID_VARIANTS", "variants": variants}


def select_best_sku_variant(
    variants: list[dict[str, Any]],
    *,
    target_aliases: list[str] | None = None,
    canonical_mpns: list[str] | None = None,
    hard_excludes: list[str] | None = None,
    variant_excludes: list[str] | None = None,
    category: str = "",
) -> Optional[dict[str, Any]]:
    """
    Pick the best in-stock SKU matching target device/model while rejecting
    decoy accessories (glides, grips, privacy, wrong device variant).
    """
    from omni_agent.storage.relay_ingest import _has_standalone_device_alias, _matches_exclude_keywords

    aliases = [str(a).strip() for a in (target_aliases or []) if str(a).strip()]
    mpns = [str(m).strip() for m in (canonical_mpns or []) if len(str(m).strip()) >= 3]
    hard_ex = [str(x).strip() for x in (hard_excludes or []) if str(x).strip()]
    var_ex = [str(x).strip() for x in (variant_excludes or []) if str(x).strip()]

    candidates: list[tuple[float, float, dict[str, Any]]] = []
    for v in variants:
        if int(v.get("avail_qty") or 0) <= 0:
            continue
        label = str(v.get("label") or "").strip()
        low = label.lower()
        price = float(v.get("price_val") or 0.0)
        if price <= 0:
            continue

        # Reject decoy accessories unless explicitly asked for in query/mpns
        if any(trap in low for trap in _SKU_ACCESSORY_TRAPS):
            continue
        if hard_ex and _matches_exclude_keywords(label, hard_ex):
            continue

        score = 0.0
        if aliases:
            if _has_standalone_device_alias(label, aliases):
                score += 50.0
            else:
                # If aliases exist and this SKU explicitly mentions another excluded variant (e.g., 16 Pro Max), reject!
                if var_ex and _matches_exclude_keywords(label, var_ex):
                    continue
                # Also reject if label mentions a clearly different model number (e.g., "iPhone 15", "Pixel 8")
                if re.search(r"\b(?:iphone|pixel|galaxy|redmi|oneplus)\s+\d+", low):
                    continue
                score -= 10.0

        if mpns:
            if any(m.lower() in low for m in mpns):
                score += 35.0
            elif var_ex and _matches_exclude_keywords(label, var_ex):
                continue

        # Positive value signals
        if re.search(r"\b(?:2\s*pcs?|2\s*pack|3\s*pcs?|hd|clear|ar\b|corning|4k|8k|tri[\-\s]?mode|bluetooth|pro)\b", low):
            score += 8.0
        if category == "screen_protector" and re.search(r"\b(?:1\s*pc|single)\b", low):
            score += 2.0

        if aliases and score < 0:
            continue
        candidates.append((score, -price, v))

    if not candidates:
        return None
    # Highest compatibility score first, then lowest real price
    candidates.sort(key=lambda item: (-item[0], -item[1]))
    return candidates[0][2]


def _find_local_chrome() -> Optional[str]:
    candidates = [
        os.environ.get("OMNI_CHROME_PATH", "").strip(),
        shutil.which("google-chrome") or "",
        shutil.which("chromium") or "",
        shutil.which("chrome") or "",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    for c in candidates:
        if c and Path(c).is_file():
            return c
    return None


def _fetch_page_via_chrome_dom(
    url: str,
    *,
    chrome_profile_dir: Optional[Path] = None,
    timeout_s: float = 18.0,
) -> str:
    chrome_bin = _find_local_chrome()
    if not chrome_bin:
        return ""
    cmd = [
        chrome_bin,
        "--headless=new",
        "--disable-gpu",
        "--no-first-run",
        "--no-default-browser-check",
        "--dump-dom",
    ]
    if chrome_profile_dir and chrome_profile_dir.is_dir():
        if is_chrome_profile_locked(chrome_profile_dir):
            return ""
        cmd.append(f"--user-data-dir={chrome_profile_dir.resolve()}")
    cmd.append(url)
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
        )
        return res.stdout or ""
    except Exception:
        return ""


def resolve_aliexpress_offer_sku(
    offer: NormalizedOffer,
    task: ShoppingTask,
    *,
    target_aliases: list[str] | None = None,
    hard_excludes: list[str] | None = None,
    variant_excludes: list[str] | None = None,
    chrome_profile_dir: Optional[Path] = None,
    html_fetcher: Optional[Callable[[str], str]] = None,
    landed_engine: Optional[LandedCostEngine] = None,
    timeout_s: float = 18.0,
) -> dict[str, Any]:
    """
    Resolve exact SKU price, stock, and option label for an AliExpress offer in Phase 2.
    Updates `offer` in-place when a compatible in-stock SKU is found.
    """
    if (offer.channel or "").lower() != "aliexpress" or "/item/" not in (offer.url or "").lower():
        return {"status": "SKIPPED_NON_ALI"}

    if html_fetcher is None and chrome_profile_dir and chrome_profile_dir.is_dir():
        if is_chrome_profile_locked(chrome_profile_dir):
            offer.specs["sku_resolver_status"] = "CHROME_PROFILE_LOCKED"
            return {"status": "CHROME_PROFILE_LOCKED", "variants_count": 0}

    fetcher = html_fetcher or (
        lambda u: _fetch_page_via_chrome_dom(u, chrome_profile_dir=chrome_profile_dir, timeout_s=timeout_s)
    )
    html_text = fetcher(offer.url)
    matrix = extract_aliexpress_sku_matrix(html_text)
    status = matrix.get("status", "EMPTY")
    variants = matrix.get("variants") or []
    if status != "OK" or not variants:
        offer.specs["sku_resolver_status"] = status
        return {"status": status, "variants_count": len(variants)}

    best = select_best_sku_variant(
        variants,
        target_aliases=target_aliases,
        canonical_mpns=task.canonical_mpns,
        hard_excludes=hard_excludes,
        variant_excludes=variant_excludes,
        category=task.category,
    )
    if best is None:
        offer.specs["sku_resolved"] = True
        offer.specs["sku_resolver_status"] = "NO_COMPATIBLE_IN_STOCK_SKU"
        offer.specs["sku_incompatible_or_oos"] = True
        offer.in_stock = False
        return {"status": "NO_COMPATIBLE_IN_STOCK_SKU", "variants_count": len(variants)}

    engine = landed_engine or LandedCostEngine()
    new_price = float(best["price_val"])
    new_cur = str(best["currency"] or offer.currency or "USD").upper()
    route = (offer.route_country or "UA").upper()
    direct_to_ua_export = route == "UA"
    calc_route = "CN" if direct_to_ua_export else route

    landed = engine.calculate(
        item_price_raw=new_price,
        currency=new_cur,
        route_country=calc_route,
        shipping_raw=offer.shipping_raw,
        weight_kg=task.estimated_weight_kg,
        volumetric_factor=task.volumetric_factor,
        customs_mode=task.customs_mode,
        direct_to_ua_export=direct_to_ua_export,
        local_escrow_shipping_uah=0.0,
        is_aliexpress_cn=True,
    )
    landed.route_country = route

    offer.price_raw = new_price
    offer.currency = new_cur
    offer.raw_price_snippet = str(best.get("formatted_price") or f"{new_price:.2f} {new_cur}")
    offer.landed_cost = landed
    offer.in_stock = True
    if best.get("image_url"):
        offer.image_url = str(best["image_url"])

    offer.specs["sku_resolved"] = True
    offer.specs["sku_resolver_status"] = "RESOLVED"
    offer.specs["sku_selected_label"] = str(best["label"])
    offer.specs["sku_selected_id"] = str(best.get("sku_id") or "")
    offer.specs["sku_selected_price_raw"] = new_price
    offer.specs["sku_selected_currency"] = new_cur
    offer.specs["sku_avail_qty"] = int(best.get("avail_qty") or 1)
    offer.specs["multi_sku_select_model"] = False

    return {
        "status": "RESOLVED",
        "variants_count": len(variants),
        "selected": best,
        "new_landed_uah": landed.realistic_landed_uah,
    }
