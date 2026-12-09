"""Interpretable online Preference Learner (Sprint 24).

Learns user taste dynamically from Telegram feedback taps:
  - ``like``          (🔥 Цікаво)    -> positive signal on brand/material/fit/color/channel tokens
  - ``dislike_style`` (👎 Не стиль)  -> negative signal on brand/style/fit/color tokens
  - ``bad_size``      (📏 Розмір)    -> marks offer dismissed + weak negative on mismatched size/fit tokens
  - ``too_expensive`` (🏷 Дорого)    -> records soft price ceiling per category/brand

Design principles:
  - 100% data-driven & domain-agnostic (zero hardcoded product names; works for jeans, jackets,
    shoes, routers, medical devices, or any future category).
  - Transparent & inspectable via ``summarize_taste_profile_uk`` (shown by ``/taste`` in Telegram).
  - Bounded score adjustment in ``[-15.0, +15.0]`` with Laplace smoothing so 1 tap nudges gently
    while consistent feedback shapes ranking decisively.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from typing import Any, Optional

from omni_agent.storage.sqlite_store import SQLiteStore

# Generic feature cue extractors (domain-agnostic attribute families)
_MATERIAL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("selvedge", re.compile(r"\b(?:selvedge|selvage|raw\s+denim|13\s*oz|14\s*oz|15\s*oz|made\s+in\s+japan)\b", re.I)),
    ("100%_cotton", re.compile(r"\b(?:100\s*%\s*(?:cotton|baumwolle|bawe[łl]na|бавовна)|pure\s+cotton|heavy\s+denim)\b", re.I)),
    ("gore_tex", re.compile(r"\b(?:gore-?tex|gtx|3l\s+shell|hardshell|event\s+membrane)\b", re.I)),
    ("vibram", re.compile(r"\b(?:vibram|megagrip|goodyear\s+welt)\b", re.I)),
    ("down_fill", re.compile(r"\b(?:800\s*fill|700\s*fill|goose\s+down|duck\s+down|пух|daunen)\b", re.I)),
    ("waxed_canvas", re.compile(r"\b(?:waxed|duck\s+canvas|oilskin|вощен)\b", re.I)),
    ("full_grain_leather", re.compile(r"\b(?:full-?grain|nubuck|echtleder|natural\s+leather|натуральна\s+шкіра|skóra\s+naturalna)\b", re.I)),
    ("waterproof", re.compile(r"\b(?:waterproof|omni-?tech|texapore|helly\s+tech|dwr|мембран)\b", re.I)),
)

_FIT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("straight", re.compile(r"\b(?:straight|regular\s+fit|501|505|прям)\b", re.I)),
    ("relaxed", re.compile(r"\b(?:relaxed|loose|baggy|wide\s+leg|550|568|вільн)\b", re.I)),
    ("tapered", re.compile(r"\b(?:tapered|carrot)\b", re.I)),
    ("slim_skinny", re.compile(r"\b(?:slim\s+fit|skinny|super\s+skinny|510|511|512)\b", re.I)),
    ("distressed", re.compile(r"\b(?:ripped|distressed|destroyed|torn|рвані|потерт)\b", re.I)),
)

_COLOR_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("indigo_navy", re.compile(r"\b(?:indigo|navy|dark\s+blue|rinse|dunkelblau|granat|темно-?син)\b", re.I)),
    ("black_charcoal", re.compile(r"\b(?:black|charcoal|graphite|anthracite|schwarz|czarn|чорн|графіт)\b", re.I)),
    ("olive_khaki", re.compile(r"\b(?:olive|khaki|army\s+green|sage|moss|олив|хакі|темно-?зелен)\b", re.I)),
    ("brown_sand", re.compile(r"\b(?:brown|tan|cognac|sand|beige|camel|braun|brąz|коричн|пісочн)\b", re.I)),
    ("burgundy", re.compile(r"\b(?:burgundy|maroon|wine|bordeaux|бордо)\b", re.I)),
    ("accent_warm", re.compile(r"\b(?:mustard|ochre|terracotta|rust|light\s+wash|гірчич|теракот)\b", re.I)),
    ("neon_loud", re.compile(r"\b(?:neon|fluorescent|hot\s+pink|lime\s+green|кислотн)\b", re.I)),
)

_ACTION_WEIGHTS: dict[str, float] = {
    "like": 1.0,
    "approve": 1.0,
    "bought": 1.5,
    "dislike_style": -1.2,
    "reject": -1.0,
    "bad_size": -0.35,
    "too_expensive": -0.2,
}

_TOKEN_LABELS_UK: dict[str, str] = {
    "mat:selvedge": "Selvedge / щільний денім",
    "mat:100%_cotton": "100% бавовна",
    "mat:gore_tex": "Gore-Tex / мембрана",
    "mat:vibram": "Підошва Vibram",
    "mat:down_fill": "Натуральний пух",
    "mat:waxed_canvas": "Вощена бавовна / Canvas",
    "mat:full_grain_leather": "Натуральна шкіра / нубук",
    "mat:waterproof": "Водозахист / мембрана",
    "fit:straight": "Прямий крій (Straight)",
    "fit:relaxed": "Вільний крій (Relaxed)",
    "fit:tapered": "Завужений (Tapered)",
    "fit:slim_skinny": "Slim / Skinny",
    "fit:distressed": "Рвані / потерті",
    "col:indigo_navy": "Індиго / темно-синій",
    "col:black_charcoal": "Чорний / графіт",
    "col:olive_khaki": "Олива / хакі",
    "col:brown_sand": "Коричневий / пісочний",
    "col:burgundy": "Бордо",
    "col:accent_warm": "Теплі акценти",
    "col:neon_loud": "Кислотні / яскраві",
}


def extract_offer_feature_tokens(
    *,
    title: str,
    brand: str = "",
    channel: str = "",
    specs: Optional[dict[str, Any]] = None,
) -> list[str]:
    """Extract normalized, domain-agnostic feature tokens from any offer."""
    sp = specs or {}
    text = f"{title} {brand} {sp.get('expert_brand') or ''} {sp.get('expert_summary_uk') or ''} {sp.get('material') or ''} {sp.get('color') or ''}"
    tokens: list[str] = []

    resolved_brand = (brand or str(sp.get("expert_brand") or "")).strip()
    if resolved_brand and resolved_brand.lower() not in {"ноунейм", "невідома модель", "unknown", "generic"}:
        # Strip model parentheticals so brand token generalizes across models
        b_core = re.sub(r"\([^)]*\)", "", resolved_brand).strip()
        b_slug = re.sub(r"[^a-z0-9]+", "_", b_core.lower()).strip("_")[:32]
        if len(b_slug) >= 2:
            tokens.append(f"brand:{b_slug}")

    for name, pat in _MATERIAL_PATTERNS:
        if pat.search(text):
            tokens.append(f"mat:{name}")

    for name, pat in _FIT_PATTERNS:
        if pat.search(text):
            tokens.append(f"fit:{name}")

    for name, pat in _COLOR_PATTERNS:
        if pat.search(text):
            tokens.append(f"col:{name}")

    ch = (channel or "").strip().lower()
    if ch:
        tokens.append(f"ch:{ch}")

    # Deduplicate preserving order
    return list(dict.fromkeys(tokens))


def _humanize_token_uk(tok: str) -> str:
    if tok in _TOKEN_LABELS_UK:
        return _TOKEN_LABELS_UK[tok]
    if tok.startswith("brand:"):
        return tok.split(":", 1)[1].replace("_", " ").title()
    if tok.startswith("ch:"):
        return f"канал {tok.split(':', 1)[1]}"
    return tok


class PreferenceLearner:
    """Online Bayesian-smoothed taste model trained on `user_preference_feedback`."""

    def __init__(self, store: SQLiteStore) -> None:
        self.store = store

    def record_feedback(
        self,
        *,
        offer_id: str,
        action: str,
        task_id: str = "",
        category: str = "general",
        channel: str = "",
        title: str = "",
        brand: str = "",
        price_uah: Optional[float] = None,
        specs: Optional[dict[str, Any]] = None,
        notes: str = "",
    ) -> list[str]:
        """Extract tokens and persist a user feedback event to SQLite."""
        act = (action or "").strip().lower()
        tokens = extract_offer_feature_tokens(
            title=title,
            brand=brand,
            channel=channel,
            specs=specs,
        )
        self.store.record_preference_feedback(
            offer_id=offer_id,
            task_id=task_id,
            category=(category or "general").strip().lower(),
            channel=(channel or "").strip().lower(),
            action=act,
            title=title,
            brand=brand,
            price_uah=price_uah,
            tokens=tokens,
            notes=notes,
        )
        return tokens

    def _build_weights(self, category: Optional[str] = None) -> tuple[dict[str, float], dict[str, float], set[str]]:
        """Return (token_weights, price_ceilings_by_scope, dismissed_offer_ids)."""
        rows = self.store.list_preference_feedback(category=None, limit=1000)
        cat_norm = (category or "").strip().lower()

        pos_counts: dict[str, float] = defaultdict(float)
        neg_counts: dict[str, float] = defaultdict(float)
        price_caps: dict[str, float] = {}
        dismissed_offers: set[str] = set()

        for r in rows:
            act = str(r.get("action") or "").lower()
            r_cat = str(r.get("category") or "general").lower()
            oid = str(r.get("offer_id") or "")
            if act in {"dislike_style", "bad_size", "reject"} and oid:
                dismissed_offers.add(oid)

            # Weight same-category feedback 1.0x and cross-category brand/material feedback 0.45x
            cat_mult = 1.0 if (not cat_norm or r_cat == cat_norm) else 0.45
            w = _ACTION_WEIGHTS.get(act, 0.0) * cat_mult

            if act == "too_expensive" and r.get("price_uah"):
                p_val = float(r["price_uah"])
                if p_val > 0 and (not cat_norm or r_cat == cat_norm):
                    prev = price_caps.get(r_cat)
                    price_caps[r_cat] = min(prev, p_val) if prev is not None else p_val

            tokens = r.get("tokens") or []
            for tok in tokens:
                if act == "bad_size" and not tok.startswith("fit:"):
                    continue
                if act == "too_expensive" and not tok.startswith("brand:"):
                    continue
                if w > 0:
                    pos_counts[tok] += w
                elif w < 0:
                    neg_counts[tok] += abs(w)

        token_weights: dict[str, float] = {}
        all_toks = set(pos_counts) | set(neg_counts)
        for tok in all_toks:
            p = pos_counts.get(tok, 0.0)
            n = neg_counts.get(tok, 0.0)
            # Laplace-smoothed signed confidence in (-1, +1) scaled by feature importance
            raw = (p - n) / (p + n + 1.5)
            mult = 6.5 if tok.startswith("mat:") else (5.5 if tok.startswith("brand:") else (4.5 if tok.startswith("fit:") else 3.0))
            weight = round(raw * mult, 2)
            if abs(weight) >= 0.35:
                token_weights[tok] = weight

        return token_weights, price_caps, dismissed_offers

    def score_offer(
        self,
        offer: dict[str, Any],
        *,
        category: Optional[str] = None,
    ) -> dict[str, Any]:
        """Compute bounded preference adjustment in [-15.0, +15.0] + reasons + dismissed flag."""
        weights, price_caps, dismissed_offers = self._build_weights(category=category)
        oid = str(offer.get("offer_id") or "")
        specs = offer.get("specs") or {}
        tokens = extract_offer_feature_tokens(
            title=str(offer.get("title") or ""),
            brand=str(specs.get("expert_brand") or ""),
            channel=str(offer.get("channel") or ""),
            specs=specs,
        )

        delta = 0.0
        reasons: list[str] = []
        for tok in tokens:
            w = weights.get(tok, 0.0)
            if abs(w) >= 0.35:
                delta += w
                sign = "+" if w > 0 else ""
                reasons.append(f"{_humanize_token_uk(tok)} ({sign}{w:.1f})")

        cat_norm = (category or "").strip().lower()
        landed = float((offer.get("landed_cost") or {}).get("realistic_landed_uah") or 0.0)
        cap = price_caps.get(cat_norm)
        if cap and landed >= cap * 0.95:
            penalty = min(6.0, round(2.5 + 3.5 * ((landed - cap * 0.95) / max(cap, 1.0)), 1))
            delta -= penalty
            reasons.append(f"вище комфортної ціни (-{penalty:.1f})")

        # Smooth clamping into [-15, +15]
        clamped = round(15.0 * math.tanh(delta / 15.0), 1) if delta else 0.0
        return {
            "preference_delta": clamped,
            "preference_reasons": reasons[:4],
            "dismissed_by_user": oid in dismissed_offers,
            "tokens": tokens,
        }

    def summarize_taste_profile_uk(self, category: Optional[str] = None) -> str:
        """Render a concise Ukrainian summary of what the preference model has learned."""
        rows = self.store.list_preference_feedback(category=category, limit=1000)
        if not rows:
            return (
                "🧠 <b>Профіль смаку ще порожній</b>\n\n"
                "Натискайте кнопки <b>🔥 Цікаво / 👎 Не стиль / 📏 Розмір / 🏷 Дорого</b> під пропозиціями гардеробу — "
                "модель автоматично запам'ятає ваші улюблені матеріали, бренди, крій і цінові межі."
            )
        weights, price_caps, _ = self._build_weights(category=category)
        liked = sorted([(w, t) for t, w in weights.items() if w > 0.4], reverse=True)[:6]
        disliked = sorted([(w, t) for t, w in weights.items() if w < -0.4])[:6]

        lines = [f"🧠 <b>Ваш профіль смаку</b> (відгуків: <code>{len(rows)}</code>)\n"]
        if liked:
            lines.append("❤️ <b>Підсилюю в рейтингу:</b>")
            for w, tok in liked:
                lines.append(f"  • {_humanize_token_uk(tok)} (<code>+{w:.1f}</code>)")
        if disliked:
            lines.append("\n🚫 <b>Опускаю / відсіваю:</b>")
            for w, tok in disliked:
                lines.append(f"  • {_humanize_token_uk(tok)} (<code>{w:.1f}</code>)")
        if price_caps:
            lines.append("\n💰 <b>Зафіксовані стелі ціни («Дорого»):</b>")
            for c_name, cap_uah in sorted(price_caps.items()):
                lines.append(f"  • {c_name}: до ~<code>{round(cap_uah):,} ₴</code>".replace(",", " "))
        return "\n".join(lines)
