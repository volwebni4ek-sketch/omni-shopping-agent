"""Wardrobe Size-Aware Deal Radar, Daily Evening Digest & Instant Super-Deal Alerts (Sprint 24).

Evaluates harvested offers across wardrobe/monitored tasks using:
  1. Size compatibility against declarative `size_spec` in task JSON (zero hardcoded products!).
  2. Real discount percentage (from parsed crossed-out RRP price OR relative to task median landed price).
  3. Material-first quality (`expert_score`) + learned online `PreferenceLearner` delta.
  4. Deduplicated alert delivery (`sent_deal_alerts` in SQLite):
     - Instant Telegram alert when trusted channel + discount >= 45% + size matches.
     - Daily Evening Digest (Top-5 deals across wardrobe tasks) with 4 inline feedback buttons.
"""

from __future__ import annotations

import html as _html
import re
import statistics
from typing import Any, Optional

from omni_agent.core.preference_learner import PreferenceLearner
from omni_agent.storage.sqlite_store import SQLiteStore

# Channels treated as trusted retail / verified EU outlets for instant super-deal alerts
TRUSTED_DEAL_CHANNELS: frozenset[str] = frozenset(
    {
        "amazon_de",
        "idealo_de",
        "zalando_de",
        "zalando_pl",
        "zalando_lounge",
        "modivo_pl",
        "eobuwie_pl",
        "bergfreunde_de",
        "bergzeit_de",
        "answear_pl",
        "bestsecret",
        "aboutyou_de",
        "asos",
        "yoox",
        "rozetka",
        "hotline",
        "ceneo_pl",
    }
)

# Channels that are allowed in evening digest (including NWT Vinted / Prom / Temu)
DIGEST_ELIGIBLE_CHANNELS: frozenset[str] = TRUSTED_DEAL_CHANNELS | frozenset({"vinted_pl", "prom", "olx", "temu", "aliexpress"})

_WAIST_RE = re.compile(r"\bW\s*(\d{2})\b", re.I)
_WAIST_X_LEN_RE = re.compile(r"\b(\d{2})\s*[x×/]\s*(\d{2})\b", re.I)
_EU_SHOE_RE = re.compile(r"\b(?:EU|EUR|размер|розмір|size)?\s*(3[5-9]|4[0-8])(?:[.,]5)?\b", re.I)
_LETTER_SIZE_RE = re.compile(r"\b(?:size|gr\.?|rozmiar|розмір)?\s*(XXS|XS|XXL|XXXL|2XL|3XL|XL|S|M|L)\b")


def _esc(val: Any) -> str:
    return _html.escape(str(val or ""), quote=True)


def _fmt_uah(val: float) -> str:
    return f"{round(float(val)):,} ₴".replace(",", " ")


def check_size_compatibility(offer: dict[str, Any], task: dict[str, Any]) -> tuple[bool, str]:
    """Check whether an offer conflicts with declarative `size_spec` in task JSON.

    Returns ``(is_compatible, reason)``. Missing size text in a search-card title is treated
    as ``(True, 'size_unlisted_verify')`` (not rejected blindly), whereas an *explicitly wrong*
    size in the title/specs (e.g., ``W36``, ``XXL``, ``EU 45``) is cleanly rejected.
    """
    size_spec = task.get("size_spec")
    if not isinstance(size_spec, dict) or not size_spec:
        return True, "no_size_spec"

    specs = offer.get("specs") or {}
    text = f"{offer.get('title') or ''} {specs.get('size') or ''} {' '.join(str(x) for x in (specs.get('matched_size_tokens') or []))}"
    low = text.lower()

    # 1. Waist/Length jeans spec (e.g. allowed_waists=[32], allowed_lengths=[30, 32])
    allowed_waists = {int(x) for x in (size_spec.get("allowed_waists") or [])}
    allowed_lengths = {int(x) for x in (size_spec.get("allowed_lengths") or [])}
    if allowed_waists:
        found_waists: set[int] = set()
        found_lengths: set[int] = set()
        for m in _WAIST_RE.finditer(text):
            found_waists.add(int(m.group(1)))
        for m in _WAIST_X_LEN_RE.finditer(text):
            w_v, l_v = int(m.group(1)), int(m.group(2))
            if 26 <= w_v <= 44 and 28 <= l_v <= 36:
                found_waists.add(w_v)
                found_lengths.add(l_v)
        if found_waists and not (found_waists & allowed_waists):
            return False, f"wrong_waist:{sorted(found_waists)}"
        if found_lengths and allowed_lengths and not (found_lengths & allowed_lengths):
            return False, f"wrong_length:{sorted(found_lengths)}"
        if found_waists & allowed_waists:
            return True, "exact_jeans_size"

    # 2. Shoe EU size spec (e.g. allowed_eu_sizes=[40.5, 41, 41.5])
    allowed_eu = {float(x) for x in (size_spec.get("allowed_eu_sizes") or [])}
    if allowed_eu:
        found_eu: set[float] = set()
        for m in re.finditer(r"\b(?:eu|eur|розмір|size)?\s*(3[5-9]|4[0-8])([.,]5)?\b", low):
            base = float(m.group(1))
            if m.group(2):
                base += 0.5
            found_eu.add(base)
        if found_eu and not (found_eu & allowed_eu):
            return False, f"wrong_eu_size:{sorted(found_eu)}"
        if found_eu & allowed_eu:
            return True, "exact_shoe_size"

    # 3. Letter apparel sizes (e.g. allowed_letter_sizes=["M", "S"])
    allowed_letters = {str(x).upper() for x in (size_spec.get("allowed_letter_sizes") or [])}
    if allowed_letters:
        explicit_letters: set[str] = set()
        for m in re.finditer(r"(?:\bsize\b|\bgr\.?\b|\brozmiar\b|\bрозмір\b|[\(\[,/])\s*(XXS|XS|XXL|XXXL|2XL|3XL|XL|S|M|L)\b", text, re.I):
            explicit_letters.add(m.group(1).upper())
        if explicit_letters and not (explicit_letters & allowed_letters):
            return False, f"wrong_letter_size:{sorted(explicit_letters)}"
        if explicit_letters & allowed_letters:
            return True, "exact_letter_size"

    return True, "size_unlisted_verify"


def estimate_effective_discount_pct(
    offer: dict[str, Any],
    *,
    median_landed_uah: float = 0.0,
) -> tuple[float, str]:
    """Return ``(discount_pct, basis)`` from parsed RRP price or relative to category median."""
    specs = offer.get("specs") or {}
    parsed_disc = specs.get("discount_pct")
    if parsed_disc is not None:
        try:
            d_val = float(parsed_disc)
            if 5.0 <= d_val <= 88.0:
                return round(d_val, 1), "rrp_sale"
        except Exception:
            pass

    orig_raw = specs.get("original_price_raw")
    cur_raw = float(offer.get("price_raw") or 0.0)
    if orig_raw and cur_raw > 0:
        try:
            o_val = float(orig_raw)
            if o_val > cur_raw * 1.05:
                pct = round((1.0 - cur_raw / o_val) * 100.0, 1)
                if 5.0 <= pct <= 88.0:
                    return pct, "rrp_computed"
        except Exception:
            pass

    landed = float((offer.get("landed_cost") or {}).get("realistic_landed_uah") or 0.0)
    if median_landed_uah > 0 and 0 < landed < median_landed_uah * 0.90:
        pct = round((1.0 - landed / median_landed_uah) * 100.0, 1)
        if 10.0 <= pct <= 75.0:
            return pct, "below_median"

    return 0.0, "none"


def evaluate_wardrobe_deals(
    bundles: list[dict[str, Any]],
    store: SQLiteStore,
    *,
    instant_discount_min: float = 45.0,
    digest_discount_min: float = 20.0,
    top_n: int = 5,
    only_wardrobe: bool = True,
) -> dict[str, Any]:
    """Score deals across task bundles and return instant super-deals (>=45%) & evening digest Top-5."""
    learner = PreferenceLearner(store)
    candidates: list[dict[str, Any]] = []
    instant_alerts: list[dict[str, Any]] = []

    for bundle in bundles:
        task = bundle.get("task") or {}
        tid = str(bundle.get("task_id") or task.get("task_id") or "")
        cat = str(task.get("category") or "general").lower()
        is_wardrobe = cat.startswith("wardrobe_") or bool(task.get("size_spec")) or bool(task.get("deal_radar"))
        if only_wardrobe and not is_wardrobe:
            continue

        ranked = bundle.get("ranked_offers") or []
        if not ranked:
            continue

        prices = [
            float((o.get("landed_cost") or {}).get("realistic_landed_uah") or 0.0)
            for o in ranked
            if float((o.get("landed_cost") or {}).get("realistic_landed_uah") or 0.0) > 0
        ]
        median_uah = statistics.median(prices) if len(prices) >= 3 else 0.0

        for off in ranked:
            ch = str(off.get("channel") or "").lower()
            if ch not in DIGEST_ELIGIBLE_CHANNELS:
                continue

            size_ok, size_note = check_size_compatibility(off, task)
            if not size_ok:
                continue

            pref = learner.score_offer(off, category=cat)
            if pref["dismissed_by_user"]:
                continue

            disc_pct, disc_basis = estimate_effective_discount_pct(off, median_landed_uah=median_uah)
            specs = off.get("specs") or {}
            exp_score = float(specs.get("expert_score") or off.get("quality_score") or 60.0)
            landed_uah = float((off.get("landed_cost") or {}).get("realistic_landed_uah") or 0.0)
            if landed_uah <= 0:
                continue

            # Composite deal-hunter rank: Material quality + real discount + learned taste
            deal_rank_score = round(exp_score * 0.55 + min(disc_pct, 70.0) * 0.75 + pref["preference_delta"], 2)
            enriched = {
                "offer_id": str(off.get("offer_id") or ""),
                "task_id": tid,
                "task_label": str(task.get("short_label") or task.get("raw_query") or tid),
                "category": cat,
                "channel": ch,
                "trusted_channel": ch in TRUSTED_DEAL_CHANNELS,
                "title": str(off.get("title") or ""),
                "url": str(off.get("url") or ""),
                "price_raw": float(off.get("price_raw") or 0.0),
                "currency": str(off.get("currency") or "EUR"),
                "landed_uah": landed_uah,
                "discount_pct": disc_pct,
                "discount_basis": disc_basis,
                "expert_badge": str(specs.get("expert_badge") or ""),
                "expert_score": exp_score,
                "expert_brand": str(specs.get("expert_brand") or ""),
                "expert_summary_uk": str(specs.get("expert_summary_uk") or ""),
                "size_note": size_note,
                "preference_delta": pref["preference_delta"],
                "preference_reasons": pref["preference_reasons"],
                "deal_rank_score": deal_rank_score,
            }
            candidates.append(enriched)

            alert_key = f"instant:{tid}:{enriched['offer_id']}"
            if (
                enriched["trusted_channel"]
                and disc_pct >= instant_discount_min
                and not store.has_deal_alert_been_sent(alert_key, ttl_hours=72)
            ):
                instant_alerts.append({**enriched, "alert_key": alert_key})

    # Rank candidates for evening digest: prefer >= digest_discount_min, diversify across tasks
    candidates.sort(key=lambda x: (x["discount_pct"] >= digest_discount_min, x["deal_rank_score"]), reverse=True)
    digest_top: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    per_task_cap: dict[str, int] = {}
    for c in candidates:
        u = c["url"].split("?", 1)[0].lower()
        if u and u in seen_urls:
            continue
        if per_task_cap.get(c["task_id"], 0) >= 2 and len(candidates) > top_n:
            continue
        if u:
            seen_urls.add(u)
        per_task_cap[c["task_id"]] = per_task_cap.get(c["task_id"], 0) + 1
        digest_top.append(c)
        if len(digest_top) >= top_n:
            break

    instant_alerts.sort(key=lambda x: (x["discount_pct"], x["deal_rank_score"]), reverse=True)
    return {
        "instant_super_deals": instant_alerts[:3],
        "evening_digest_top": digest_top,
        "total_evaluated": len(candidates),
    }


def build_feedback_keyboard(offer_id: str, task_id: str = "") -> dict[str, Any]:
    """Return 4 inline feedback buttons to train PreferenceLearner from Telegram."""
    oid = (offer_id or "")[:44]
    return {
        "inline_keyboard": [
            [
                {"text": "🔥 Цікаво", "callback_data": f"fb:like:{oid}"},
                {"text": "👎 Не стиль", "callback_data": f"fb:dislike_style:{oid}"},
            ],
            [
                {"text": "📏 Не розмір", "callback_data": f"fb:bad_size:{oid}"},
                {"text": "🏷 Дорого", "callback_data": f"fb:too_expensive:{oid}"},
            ],
        ]
    }


def format_instant_deal_alert_html(deal: dict[str, Any]) -> str:
    """Format an immediate Telegram alert for a >=45% super-deal."""
    disc = round(float(deal.get("discount_pct") or 0))
    badge = f" · {_esc(deal['expert_badge'])}" if deal.get("expert_badge") else ""
    pref_d = float(deal.get("preference_delta") or 0.0)
    pref_txt = f"\n🧠 Смак моделі: <code>{'+' if pref_d > 0 else ''}{pref_d:.1f}</code> ({_esc(', '.join(deal.get('preference_reasons') or []))})" if pref_d else ""
    url = str(deal.get("url") or "")
    title = _esc(deal.get("title") or "Знахідка")
    link = f'<b><u><a href="{_esc(url)}">{title}</a></u></b>' if url.startswith("http") else f"<b>{title}</b>"
    return (
        f"🚨 <b>СУПЕР-ЗНИЖКА -{disc}%</b> · {_esc(deal.get('task_label'))}\n\n"
        f"{link}\n"
        f"💰 <b>{_fmt_uah(deal['landed_uah'])}</b> (у базі: {deal['price_raw']:.2f} {_esc(deal['currency'])}) · "
        f"<code>{_esc(deal['channel'])}</code>{badge}\n"
        f"📏 Розмір: <i>{_esc(deal.get('size_note') or 'перевірте наявність')}</i>{pref_txt}\n\n"
        "<i>Оцініть знахідку кнопками нижче — це навчає ваш персональний радар:</i>"
    )


def format_evening_digest_html(deals: list[dict[str, Any]]) -> str:
    """Format the daily evening Top-5 wardrobe digest for Telegram."""
    if not deals:
        return (
            "🌙 <b>Вечірній дайджест гардеробу</b>\n\n"
            "Сьогодні ще немає свіжих зібраних пропозицій за вашими розмірами.\n"
            "Запустіть <b>⚡ Швидку</b> або <b>🔬 Глибоку</b> перевірку по джинсах / куртці / взуттю."
        )
    medals = {1: "🥇", 2: "🥈", 3: "🥉", 4: "4️⃣", 5: "5️⃣"}
    lines = [
        f"🌙 <b>Вечірній дайджест гардеробу — Топ-{len(deals)} дня</b>",
        "<i>Сортування: якість матеріалів + реальна знижка + ваш профіль смаку</i>\n",
    ]
    for idx, d in enumerate(deals, 1):
        m = medals.get(idx, f"{idx}.")
        disc = round(float(d.get("discount_pct") or 0))
        disc_s = f" 🔥 <b>-{disc}%</b>" if disc >= 15 else ""
        badge = f" · {_esc(d['expert_badge'])}" if d.get("expert_badge") else ""
        url = str(d.get("url") or "")
        title = _esc(d.get("title") or "Товар")
        link = f'<b><u><a href="{_esc(url)}">{title}</a></u></b>' if url.startswith("http") else f"<b>{title}</b>"
        lines.append(
            f"{m} [{_esc(d.get('task_label'))}] {link}\n"
            f"   💰 <code>{_fmt_uah(d['landed_uah'])}</code>{disc_s} · <code>{_esc(d['channel'])}</code>{badge}"
        )
    lines.append("\n<i>Натисніть «🔥 / 👎 / 📏 / 🏷» під карткою товару або команду /taste, щоб бачити профіль смаку.</i>")
    return "\n".join(lines)
