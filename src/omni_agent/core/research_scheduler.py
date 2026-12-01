from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Iterable

from pydantic import BaseModel, Field


class ResearchTier(str, Enum):
    S_QUICK = "S_QUICK"
    M_STANDARD = "M_STANDARD"
    L_MARATHON = "L_MARATHON"


class ResearchJobStatus(str, Enum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    WAITING_HUMAN = "WAITING_HUMAN"
    PAUSED_BATTERY = "PAUSED_BATTERY"
    MONITORING = "MONITORING"
    COMPLETED = "COMPLETED"


class ResearchTierConfig(BaseModel):
    tier: ResearchTier
    label_uk: str
    max_waves: int = Field(..., ge=1)
    wave_interval_hours: float = Field(..., ge=0.0)
    polite_delay_sec: float = Field(..., gt=0.0)
    vision_top_n: int = Field(..., ge=0)
    browser_top_n: int = Field(..., ge=0)
    price_drop_alert_pct: float = Field(..., ge=0.0)
    allow_background_marathon: bool
    min_battery_pct: int = Field(..., ge=0, le=100)


_TIER_CONFIGS: dict[ResearchTier, ResearchTierConfig] = {
    ResearchTier.S_QUICK: ResearchTierConfig(
        tier=ResearchTier.S_QUICK,
        label_uk="S: Швидкий пошук (< 1 500 ₴)",
        max_waves=1,
        wave_interval_hours=0.0,
        polite_delay_sec=2.5,
        vision_top_n=3,
        browser_top_n=0,
        price_drop_alert_pct=15.0,
        allow_background_marathon=False,
        min_battery_pct=15,
    ),
    ResearchTier.M_STANDARD: ResearchTierConfig(
        tier=ResearchTier.M_STANDARD,
        label_uk="M: Стандартний пошук (1 500–8 000 ₴)",
        max_waves=3,
        wave_interval_hours=48.0,
        polite_delay_sec=4.0,
        vision_top_n=8,
        browser_top_n=5,
        price_drop_alert_pct=12.0,
        allow_background_marathon=True,
        min_battery_pct=30,
    ),
    ResearchTier.L_MARATHON: ResearchTierConfig(
        tier=ResearchTier.L_MARATHON,
        label_uk="L: Марафон-моніторинг (> 8 000 ₴)",
        max_waves=10,
        wave_interval_hours=24.0,
        polite_delay_sec=6.0,
        vision_top_n=10,
        browser_top_n=10,
        price_drop_alert_pct=10.0,
        allow_background_marathon=True,
        min_battery_pct=50,
    ),
}


def compute_research_tier(
    max_budget_uah: float | None,
    override_tier: str | None = None,
) -> ResearchTierConfig:
    """
    Map task budget (in UAH) or explicit tier override to a ResearchTierConfig.

    - < 1500 UAH (or None) -> S_QUICK
    - 1500 <= budget <= 8000 UAH -> M_STANDARD
    - > 8000 UAH -> L_MARATHON
    """
    if override_tier is not None and str(override_tier).strip():
        norm = str(override_tier).strip().upper()
        alias_map = {
            "S": ResearchTier.S_QUICK,
            "S_QUICK": ResearchTier.S_QUICK,
            "M": ResearchTier.M_STANDARD,
            "M_STANDARD": ResearchTier.M_STANDARD,
            "L": ResearchTier.L_MARATHON,
            "L_MARATHON": ResearchTier.L_MARATHON,
        }
        if norm not in alias_map:
            raise ValueError(f"Unsupported research tier override: {override_tier!r}")
        return _TIER_CONFIGS[alias_map[norm]].model_copy()

    if max_budget_uah is None or float(max_budget_uah) < 1500.0:
        return _TIER_CONFIGS[ResearchTier.S_QUICK].model_copy()
    if float(max_budget_uah) <= 8000.0:
        return _TIER_CONFIGS[ResearchTier.M_STANDARD].model_copy()
    return _TIER_CONFIGS[ResearchTier.L_MARATHON].model_copy()


_CHANNEL_LANG: dict[str, str] = {
    "rozetka": "uk",
    "prom": "uk",
    "hotline": "uk",
    "olx": "uk",
    "telegram_promos": "uk",
    "amazon_de": "de",
    "idealo_de": "de",
    "ceneo_pl": "pl",
    "aliexpress": "en",
}

_CATEGORY_SYNONYMS: dict[str, dict[str, list[str]]] = {
    "smartphone": {
        "uk": ["смартфон", "телефон"],
        "en": ["smartphone", "mobile phone"],
        "de": ["Smartphone", "Handy"],
        "pl": ["smartfon", "telefon"],
    },
    "screen_protector": {
        "uk": ["захисне скло", "скло на екран"],
        "en": ["tempered glass", "screen protector"],
        "de": ["Panzerglas", "Schutzglas"],
        "pl": ["szkło hartowane", "szkło ochronne"],
    },
    "monitor": {
        "uk": ["монітор", "дисплей"],
        "en": ["monitor", "display"],
        "de": ["Monitor", "Bildschirm"],
        "pl": ["monitor", "ekran"],
    },
    "mini_pc": {
        "uk": ["міні-ПК", "неттоп"],
        "en": ["mini PC", "desktop workstation"],
        "de": ["Mini PC", "Kompakt-PC"],
        "pl": ["mini PC", "komputer mini"],
    },
    "laptop": {
        "uk": ["ноутбук", "ультрабук"],
        "en": ["laptop", "notebook"],
        "de": ["Laptop", "Notebook"],
        "pl": ["laptop", "notebook"],
    },
    "tool": {
        "uk": ["інструмент", "монтажний інструмент"],
        "en": ["hand tool", "workshop tool"],
        "de": ["Werkzeug", "Profi-Werkzeug"],
        "pl": ["narzędzie", "narzędzia"],
    },
    "networking": {
        "uk": ["маршрутизатор", "Wi-Fi роутер", "Mesh система"],
        "en": ["WiFi router", "mesh system"],
        "de": ["WLAN Router", "Mesh System"],
        "pl": ["router WiFi", "system mesh"],
    },
    "car": {
        "uk": ["автосканер", "діагностичний адаптер"],
        "en": ["OBD2 scanner", "diagnostic adapter"],
        "de": ["OBD2 Diagnosegerät", "Adapter"],
        "pl": ["skaner OBD2", "interfejs diagnostyczny"],
    },
    "euc": {
        "uk": ["моноколесо", "запчастини моноколеса"],
        "en": ["electric unicycle", "EUC accessory"],
        "de": ["Elektro-Einrad", "EUC Zubehör"],
        "pl": ["monocykl elektryczny", "akcesoria EUC"],
    },
    "power_station": {
        "uk": ["зарядна станція", "акумулятор"],
        "en": ["portable power station", "battery"],
        "de": ["Powerstation", "Akku"],
        "pl": ["stacja zasilania", "akumulator"],
    },
}

_SPEC_TOKEN_RE = re.compile(
    r"\b(?:"
    r"\d+(?:\.\d+)?\s*(?:GB|TB|MB|Wh|mAh|W|kW|V|A|Hz|GHz|MHz|mm|cm|in|inch|\")"
    r"|4K|8K|QHD|UHD|FHD|IPS|OLED|AMOLED|MiniLED|VA"
    r"|USB-C|Type-C|PD\d*|Thunderbolt|HDMI\s*2\.\d"
    r"|Wi-?Fi\s*[67E]?|BLE|BT\s*5\.\d"
    r"|LiFePO4|18650|21700|ENET|OBD2|AC/DC|True\s*RMS|CNC"
    r")\b",
    re.IGNORECASE,
)


def _dedup_queries(queries: Iterable[str], limit: int = 8) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in queries:
        cleaned = " ".join(str(raw or "").split()).strip(" ,;|")
        if not cleaned:
            continue
        key = cleaned.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(cleaned)
        if len(out) >= limit:
            break
    return out


def _load_device_record(
    device_id: str | None,
    devices_path: str | Path = "local_relay/my_devices.json",
) -> dict[str, Any] | None:
    if not device_id:
        return None
    p = Path(devices_path)
    if not p.exists():
        return None
    try:
        payload = json.loads(p.read_text(encoding="utf-8"))
        for dev in payload.get("devices") or []:
            if str(dev.get("device_id") or "") == str(device_id):
                return dev
    except Exception:
        return None
    return None


def _infer_category_key(task: dict[str, Any], device: dict[str, Any] | None = None) -> str:
    raw_cat = str(task.get("category") or "").strip().lower()
    raw_text = " ".join(
        [
            str(task.get("raw_query") or ""),
            " ".join(str(q) for q in (task.get("search_queries") or [])),
            raw_cat,
        ]
    ).lower()

    if any(k in raw_text for k in ("скло", "tempered glass", "panzerglas", "screen protector")):
        return "screen_protector"
    if any(k in raw_text for k in ("монітор", "monitor", "bildschirm", "43sq", "43un")):
        return "monitor"
    if any(k in raw_text for k in ("mini pc", "міні-пк", "mac studio", "workstation", "неттоп")):
        return "mini_pc"
    if any(k in raw_text for k in ("obd", "enet", "bimmercode", "сканер")):
        return "car"
    if any(k in raw_text for k in ("mesh", "router", "роутер", "wi-fi", "wifi")):
        return "networking"
    if any(k in raw_text for k in ("зарядна станція", "power station", "ecoflow", "lifepo4", "18650")):
        return "power_station"
    if any(k in raw_text for k in ("бокорізи", "кусачки", "cutter", "spot welder", "мультиметр", "crimper")):
        return "tool"

    if raw_cat and raw_cat != "general" and raw_cat in _CATEGORY_SYNONYMS:
        return raw_cat
    if device and str(device.get("category") or "").lower() in _CATEGORY_SYNONYMS:
        return str(device.get("category") or "").lower()
    return raw_cat or "general"


def _extract_brands(task: dict[str, Any], device: dict[str, Any] | None = None) -> list[str]:
    brands: list[str] = []
    seen: set[str] = set()

    def _add(b: str) -> None:
        clean = b.strip()
        if clean and clean.lower() not in seen:
            seen.add(clean.lower())
            brands.append(clean)

    if task.get("brand"):
        _add(str(task["brand"]))
    for b in task.get("brands") or []:
        _add(str(b))
    if device and device.get("brand"):
        _add(str(device["brand"]))

    # Heuristic from search_queries / canonical_mpns leading title-case brand tokens
    stop_words = {
        "custom", "tempered", "glass", "screen", "protector", "wireless",
        "smart", "mini", "pro", "max", "ultra", "usb", "wifi", "the", "for",
    }
    for q in list(task.get("search_queries") or [])[:4]:
        first = str(q).strip().split(" ", 1)[0]
        if (
            len(first) >= 2
            and first[0].isupper()
            and first.isascii()
            and first.lower() not in stop_words
            and not any(c.isdigit() for c in first)
        ):
            _add(first)
    return brands[:4]


def _extract_spec_tokens(task: dict[str, Any], device: dict[str, Any] | None = None) -> list[str]:
    tokens: list[str] = []
    seen: set[str] = set()

    def _add(tok: str) -> None:
        clean = " ".join(str(tok or "").split()).strip()
        if clean and len(clean) >= 2 and clean.lower() not in seen:
            seen.add(clean.lower())
            tokens.append(clean)

    for field_name in ("spec_tokens", "specs", "required_specs", "key_specs"):
        val = task.get(field_name)
        if isinstance(val, dict):
            for k, v in val.items():
                if isinstance(v, bool):
                    if v:
                        _add(k.replace("_", " "))
                elif v is not None:
                    _add(f"{v}")
        elif isinstance(val, list):
            for item in val:
                _add(str(item))

    if device and isinstance(device.get("key_specs"), dict):
        for k, v in device["key_specs"].items():
            if k == "notes" or k == "acquired_date":
                continue
            if isinstance(v, (str, int, float)):
                _add(str(v))

    text_blob = " ".join(
        [
            str(task.get("raw_query") or ""),
            " ".join(str(q) for q in (task.get("search_queries") or [])),
            " ".join(str(v) for v in (task.get("queries_i18n") or {}).values()),
        ]
    )
    for match in _SPEC_TOKEN_RE.findall(text_blob):
        _add(match)
    return tokens[:8]


def _core_term_for_lang(task: dict[str, Any], lang: str) -> str:
    q_i18n = {str(k).lower(): str(v).strip() for k, v in (task.get("queries_i18n") or {}).items() if str(v).strip()}
    if lang in q_i18n:
        return q_i18n[lang]
    if "en" in q_i18n:
        return q_i18n["en"]
    if "uk" in q_i18n:
        return q_i18n["uk"]
    sq = [str(q).strip() for q in (task.get("search_queries") or []) if str(q).strip()]
    if sq:
        return sq[0]
    mpns = [str(m).strip() for m in (task.get("canonical_mpns") or []) if str(m).strip()]
    if mpns:
        return mpns[0]
    raw = str(task.get("raw_query") or "").strip()
    return raw[:70]


def expand_wide_spectrum_queries(
    task: dict[str, Any],
    wave_index: int = 0,
    *,
    devices_path: str | Path = "local_relay/my_devices.json",
) -> dict[str, list[str]]:
    """
    Generate deduplicated channel-specific query lists per research wave:
      - Wave 0: primary exact channel_queries / search_queries / canonical_mpns.
      - Wave 1: localized synonym & brand+category expansions (uk/en/de) + compatible device aliases.
      - Wave 2: cross-border EU/CN & open-box/warehouse/promo expansions
                (amazon_de, idealo_de, ceneo_pl, aliexpress, olx).
      - Wave 3+: substitute / competitor angle queries combining category + key spec tokens.
    """
    wave = max(0, int(wave_index))
    raw_channels = [str(c).strip() for c in (task.get("channels") or []) if str(c).strip()]
    channel_queries_map = task.get("channel_queries") or {}
    base_channels = _dedup_queries(
        [*raw_channels, *list(channel_queries_map.keys())]
        or ["rozetka", "prom", "aliexpress", "amazon_de"],
        limit=12,
    )
    search_queries = [str(q).strip() for q in (task.get("search_queries") or []) if str(q).strip()]
    mpns = [str(m).strip() for m in (task.get("canonical_mpns") or []) if str(m).strip()]
    q_i18n = {str(k).lower(): str(v).strip() for k, v in (task.get("queries_i18n") or {}).items() if str(v).strip()}

    device = _load_device_record(task.get("target_device_id"), devices_path=devices_path)
    cat_key = _infer_category_key(task, device=device)
    brands = _extract_brands(task, device=device)
    spec_tokens = _extract_spec_tokens(task, device=device)

    result: dict[str, list[str]] = {}

    if wave == 0:
        for ch in base_channels:
            lang = _CHANNEL_LANG.get(ch, "en")
            ch_specific = [str(q).strip() for q in (channel_queries_map.get(ch) or []) if str(q).strip()]
            candidates: list[str] = []
            candidates.extend(ch_specific)
            candidates.extend(search_queries)
            candidates.extend(mpns)
            if not candidates and lang in q_i18n:
                candidates.append(q_i18n[lang])
            if not candidates and task.get("raw_query"):
                candidates.append(str(task["raw_query"])[:80])
            result[ch] = _dedup_queries(candidates, limit=8)
        return result

    if wave == 1:
        # Localized synonym + brand+category + device compatible_aliases
        aliases: list[str] = []
        primary_model = ""
        if device:
            primary_model = str(device.get("model") or "").strip()
            raw_aliases = [str(a).strip() for a in (device.get("compatible_aliases") or []) if str(a).strip()]
            # Put non-primary compatible aliases first so Wave 1 actually broadens recall beyond Wave 0's primary model
            secondary = [a for a in raw_aliases if a.lower() != primary_model.lower()]
            primary = [a for a in raw_aliases if a.lower() == primary_model.lower()]
            aliases = secondary + primary

        for ch in base_channels:
            lang = _CHANNEL_LANG.get(ch, "en")
            candidates: list[str] = []

            # Localized i18n seed
            if lang in q_i18n:
                candidates.append(q_i18n[lang])

            # Localized synonyms + brand + category
            syns = _CATEGORY_SYNONYMS.get(cat_key, {}).get(lang) or _CATEGORY_SYNONYMS.get(cat_key, {}).get("en") or []
            if not syns and cat_key and cat_key != "general":
                syns = [cat_key.replace("_", " ")]

            primary_syn = syns[0] if syns else ""
            if primary_syn:
                for br in brands[:2]:
                    candidates.append(f"{br} {primary_syn}")
                if mpns:
                    candidates.append(f"{primary_syn} {mpns[0]}")

            # Device compatible aliases injection (1 crisp query per alias first)
            if aliases:
                seed_term = q_i18n.get(lang) or (search_queries[0] if search_queries else "")
                for alias in aliases[:4]:
                    if primary_model and primary_model.lower() in seed_term.lower():
                        swapped = re.sub(re.escape(primary_model), alias, seed_term, flags=re.IGNORECASE)
                        candidates.append(swapped)
                    elif primary_syn and alias.lower() not in primary_syn.lower():
                        candidates.append(f"{primary_syn} {alias}" if lang == "uk" else f"{alias} {primary_syn}")
                    elif brands and brands[0].lower() not in alias.lower():
                        candidates.append(f"{brands[0]} {alias}")
                    else:
                        candidates.append(alias)

            # Secondary synonyms & cross-language fallback
            for syn in syns[1:2]:
                for br in brands[:2]:
                    candidates.append(f"{br} {syn}")
            for extra_lang in ("uk", "en", "de"):
                if extra_lang != lang and extra_lang in q_i18n and (lang == "pl" or extra_lang == "en"):
                    candidates.append(q_i18n[extra_lang])

            result[ch] = _dedup_queries(candidates, limit=10)
        return result

    if wave == 2:
        # Cross-border EU/CN & open-box/warehouse/promo expansions
        target_channels = _dedup_queries(
            ["amazon_de", "idealo_de", "ceneo_pl", "aliexpress", "olx", *base_channels],
            limit=12,
        )
        core_de = _core_term_for_lang(task, "de")
        core_en = _core_term_for_lang(task, "en")
        core_uk = _core_term_for_lang(task, "uk")
        mpn_head = mpns[0] if mpns else (brands[0] if brands else core_en.split(" ")[0])

        for ch in target_channels:
            candidates = []
            if ch == "amazon_de":
                candidates.extend(
                    [
                        f"{core_de} Warehouse",
                        f"{core_de} B-Ware",
                        f"{core_de} Retoure",
                        f"{core_de} Angebot",
                        f"{mpn_head} Amazon DE" if mpn_head else "",
                    ]
                )
            elif ch == "idealo_de":
                candidates.extend(
                    [
                        f"{core_de} Preisvergleich",
                        f"{core_de} günstig",
                        f"{mpn_head} idealo" if mpn_head else "",
                        f"{core_en} Deal DE",
                    ]
                )
            elif ch == "ceneo_pl":
                candidates.extend(
                    [
                        f"{core_en} ceneo",
                        f"{core_en} promocja",
                        f"{core_en} outlet",
                        f"{mpn_head} cena PL" if mpn_head else "",
                    ]
                )
            elif ch == "aliexpress":
                candidates.extend(
                    [
                        f"{core_en} choice",
                        f"{core_en} official store",
                        f"{core_en} promo coupon",
                        f"{mpn_head} aliexpress" if mpn_head else "",
                    ]
                )
            elif ch == "olx":
                candidates.extend(
                    [
                        f"{core_uk} open box",
                        f"{core_uk} б/в",
                        f"{core_uk} розпродаж",
                        f"{core_uk} новий",
                    ]
                )
            else:
                lang = _CHANNEL_LANG.get(ch, "en")
                core = _core_term_for_lang(task, lang)
                modifiers = ["уцінка", "акція", "open box"] if lang == "uk" else ["promo", "warehouse", "deal"]
                candidates.extend(f"{core} {mod}" for mod in modifiers)

            result[ch] = _dedup_queries(candidates, limit=8)
        return result

    # Wave 3+: substitute / competitor angle combining category + key spec tokens
    wave3_channels = _dedup_queries([*base_channels, "hotline"], limit=10)
    spec_slice = spec_tokens[:4] or ([mpns[0]] if mpns else [])
    angle_offset = wave - 3

    for ch in wave3_channels:
        lang = _CHANNEL_LANG.get(ch, "en")
        syns = _CATEGORY_SYNONYMS.get(cat_key, {}).get(lang) or _CATEGORY_SYNONYMS.get(cat_key, {}).get("en") or []
        cat_label = syns[0] if syns else (cat_key.replace("_", " ") if cat_key != "general" else _core_term_for_lang(task, lang).split(" ")[0])

        candidates: list[str] = []
        if spec_slice:
            joined_all = " ".join(spec_slice[:3])
            candidates.append(f"{cat_label} {joined_all}")
            for i in range(len(spec_slice)):
                tok = spec_slice[(i + angle_offset) % len(spec_slice)]
                if lang == "uk":
                    candidates.append(f"{cat_label} {tok} аналог")
                elif lang == "de":
                    candidates.append(f"{cat_label} {tok} Alternative")
                else:
                    candidates.append(f"{cat_label} {tok} alternative")
            if len(spec_slice) >= 2:
                candidates.append(f"{cat_label} {spec_slice[0]} {spec_slice[-1]} competitor")
        else:
            core = _core_term_for_lang(task, lang)
            suffix = "аналог" if lang == "uk" else ("Alternative" if lang == "de" else "alternative")
            candidates.extend([f"{cat_label} {suffix}", f"{core} {suffix}"])

        result[ch] = _dedup_queries(candidates, limit=8)
    return result


def _parse_utc(dt_val: datetime | str | None) -> datetime:
    if dt_val is None:
        return datetime.now(timezone.utc)
    if isinstance(dt_val, str):
        parsed = datetime.fromisoformat(dt_val.replace("Z", "+00:00"))
    else:
        parsed = dt_val
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _format_utc(dt_val: datetime) -> str:
    return dt_val.astimezone(timezone.utc).isoformat()


class ResearchJobQueue:
    """
    SQLite WAL job queue managing budget-proportional multi-wave research tasks,
    battery gating, CAPTCHA/HITL pauses, and price-drop alert detection.
    """

    def __init__(self, db_path: str | Path = "data/shopping_hub.db") -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        if self.db_path != ":memory:":
            self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._init_schema()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> ResearchJobQueue:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def _init_schema(self) -> None:
        with self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS research_jobs (
                    task_id TEXT PRIMARY KEY,
                    tier TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'QUEUED',
                    waves_completed INTEGER NOT NULL DEFAULT 0,
                    max_waves INTEGER NOT NULL DEFAULT 1,
                    wave_interval_hours REAL NOT NULL DEFAULT 0.0,
                    price_drop_alert_pct REAL NOT NULL DEFAULT 15.0,
                    allow_background_marathon INTEGER NOT NULL DEFAULT 0,
                    min_battery_pct INTEGER NOT NULL DEFAULT 15,
                    max_budget_uah REAL,
                    next_run_at TEXT NOT NULL,
                    best_seen_landed_uah REAL,
                    median_landed_uah REAL,
                    last_error TEXT,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_research_jobs_due
                    ON research_jobs(status, next_run_at);
                """
            )

    def _row_to_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["allow_background_marathon"] = bool(d.get("allow_background_marathon"))
        return d

    def get_job(self, task_id: str) -> dict[str, Any] | None:
        cur = self._conn.execute(
            "SELECT * FROM research_jobs WHERE task_id = ?",
            (task_id,),
        )
        row = cur.fetchone()
        return self._row_to_dict(row) if row is not None else None

    def enqueue_or_update(
        self,
        task_dict: dict[str, Any],
        override_tier: str | None = None,
        now_utc: datetime | str | None = None,
    ) -> dict[str, Any]:
        task_id = str(task_dict["task_id"])
        raw_budget = task_dict.get("max_budget_uah")
        max_budget = float(raw_budget) if raw_budget is not None else None
        cfg = compute_research_tier(max_budget, override_tier=override_tier)
        now_iso = _format_utc(_parse_utc(now_utc))

        existing = self.get_job(task_id)
        with self._conn:
            if existing is None:
                self._conn.execute(
                    """
                    INSERT INTO research_jobs (
                        task_id, tier, status, waves_completed, max_waves,
                        wave_interval_hours, price_drop_alert_pct,
                        allow_background_marathon, min_battery_pct,
                        max_budget_uah, next_run_at, best_seen_landed_uah,
                        median_landed_uah, last_error, updated_at
                    ) VALUES (?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL, ?)
                    """,
                    (
                        task_id,
                        cfg.tier.value,
                        ResearchJobStatus.QUEUED.value,
                        cfg.max_waves,
                        cfg.wave_interval_hours,
                        cfg.price_drop_alert_pct,
                        int(cfg.allow_background_marathon),
                        cfg.min_battery_pct,
                        max_budget,
                        now_iso,
                        now_iso,
                    ),
                )
            else:
                new_status = existing["status"]
                next_run = existing["next_run_at"]
                if (
                    existing["status"] == ResearchJobStatus.COMPLETED.value
                    and cfg.max_waves > int(existing["waves_completed"])
                ):
                    new_status = ResearchJobStatus.QUEUED.value
                    next_run = now_iso
                self._conn.execute(
                    """
                    UPDATE research_jobs
                    SET tier = ?,
                        status = ?,
                        max_waves = ?,
                        wave_interval_hours = ?,
                        price_drop_alert_pct = ?,
                        allow_background_marathon = ?,
                        min_battery_pct = ?,
                        max_budget_uah = ?,
                        next_run_at = ?,
                        updated_at = ?
                    WHERE task_id = ?
                    """,
                    (
                        cfg.tier.value,
                        new_status,
                        cfg.max_waves,
                        cfg.wave_interval_hours,
                        cfg.price_drop_alert_pct,
                        int(cfg.allow_background_marathon),
                        cfg.min_battery_pct,
                        max_budget,
                        next_run,
                        now_iso,
                        task_id,
                    ),
                )
        job = self.get_job(task_id)
        assert job is not None
        return job

    def get_due_jobs(
        self,
        now_utc: datetime | str | None = None,
        battery_ok: bool = True,
    ) -> list[dict[str, Any]]:
        now_dt = _parse_utc(now_utc)
        now_iso = _format_utc(now_dt)
        eligible_statuses = (
            ResearchJobStatus.QUEUED.value,
            ResearchJobStatus.MONITORING.value,
            ResearchJobStatus.PAUSED_BATTERY.value,
        )
        placeholders = ",".join("?" for _ in eligible_statuses)
        rows = self._conn.execute(
            f"""
            SELECT * FROM research_jobs
            WHERE status IN ({placeholders})
            ORDER BY next_run_at ASC, task_id ASC
            """,
            eligible_statuses,
        ).fetchall()

        due: list[dict[str, Any]] = []
        paused_ids: list[str] = []
        resumed_ids: list[str] = []

        for row in rows:
            job = self._row_to_dict(row)
            if _parse_utc(job["next_run_at"]) > now_dt:
                continue

            is_heavy = bool(job["allow_background_marathon"]) or job["tier"] in (
                ResearchTier.M_STANDARD.value,
                ResearchTier.L_MARATHON.value,
            )
            if not battery_ok and is_heavy:
                if job["status"] != ResearchJobStatus.PAUSED_BATTERY.value:
                    paused_ids.append(job["task_id"])
                continue

            if battery_ok and job["status"] == ResearchJobStatus.PAUSED_BATTERY.value:
                resumed_ids.append(job["task_id"])
                job["status"] = (
                    ResearchJobStatus.MONITORING.value
                    if int(job["waves_completed"]) > 0
                    else ResearchJobStatus.QUEUED.value
                )
            due.append(job)

        if paused_ids or resumed_ids:
            with self._conn:
                for tid in paused_ids:
                    self._conn.execute(
                        "UPDATE research_jobs SET status = ?, updated_at = ? WHERE task_id = ?",
                        (ResearchJobStatus.PAUSED_BATTERY.value, now_iso, tid),
                    )
                for tid in resumed_ids:
                    cur_job = next(j for j in due if j["task_id"] == tid)
                    self._conn.execute(
                        "UPDATE research_jobs SET status = ?, updated_at = ? WHERE task_id = ?",
                        (cur_job["status"], now_iso, tid),
                    )
        return due

    def mark_wave_done(
        self,
        task_id: str,
        best_landed_uah: float | None,
        median_uah: float | None,
        now_utc: datetime | str | None = None,
    ) -> dict[str, Any]:
        existing = self.get_job(task_id)
        if existing is None:
            raise KeyError(f"Unknown research job task_id={task_id!r}")

        now_dt = _parse_utc(now_utc)
        now_iso = _format_utc(now_dt)
        new_waves = int(existing["waves_completed"]) + 1
        max_waves = int(existing["max_waves"])
        alert_pct = float(existing["price_drop_alert_pct"])

        prev_best = existing.get("best_seen_landed_uah")
        prev_median = existing.get("median_landed_uah")

        drop_pct = 0.0
        is_price_drop_alert = False
        if best_landed_uah is not None and float(best_landed_uah) > 0:
            curr_best = float(best_landed_uah)
            candidates_pct: list[float] = []
            if prev_best is not None and float(prev_best) > 0:
                candidates_pct.append(((float(prev_best) - curr_best) / float(prev_best)) * 100.0)
            if prev_median is not None and float(prev_median) > 0:
                candidates_pct.append(((float(prev_median) - curr_best) / float(prev_median)) * 100.0)
            if median_uah is not None and float(median_uah) > 0:
                candidates_pct.append(((float(median_uah) - curr_best) / float(median_uah)) * 100.0)
            if candidates_pct:
                drop_pct = round(max(candidates_pct), 2)
                is_price_drop_alert = drop_pct >= alert_pct

            if prev_best is not None:
                updated_best = min(float(prev_best), curr_best)
            else:
                updated_best = curr_best
        else:
            updated_best = float(prev_best) if prev_best is not None else None

        updated_median = (
            float(median_uah)
            if median_uah is not None
            else (float(prev_median) if prev_median is not None else None)
        )

        if new_waves >= max_waves:
            new_status = ResearchJobStatus.COMPLETED.value
            next_run_iso = now_iso
        else:
            new_status = ResearchJobStatus.MONITORING.value
            interval_h = float(existing["wave_interval_hours"])
            next_run_iso = _format_utc(now_dt + timedelta(hours=interval_h))

        with self._conn:
            self._conn.execute(
                """
                UPDATE research_jobs
                SET status = ?,
                    waves_completed = ?,
                    next_run_at = ?,
                    best_seen_landed_uah = ?,
                    median_landed_uah = ?,
                    last_error = NULL,
                    updated_at = ?
                WHERE task_id = ?
                """,
                (
                    new_status,
                    new_waves,
                    next_run_iso,
                    updated_best,
                    updated_median,
                    now_iso,
                    task_id,
                ),
            )

        updated = self.get_job(task_id)
        assert updated is not None
        updated["is_price_drop_alert"] = is_price_drop_alert
        updated["drop_pct"] = drop_pct
        return updated

    def mark_waiting_human(
        self,
        task_id: str,
        reason: str,
        now_utc: datetime | str | None = None,
    ) -> dict[str, Any]:
        existing = self.get_job(task_id)
        if existing is None:
            raise KeyError(f"Unknown research job task_id={task_id!r}")
        now_iso = _format_utc(_parse_utc(now_utc))
        with self._conn:
            self._conn.execute(
                """
                UPDATE research_jobs
                SET status = ?,
                    last_error = ?,
                    updated_at = ?
                WHERE task_id = ?
                """,
                (ResearchJobStatus.WAITING_HUMAN.value, str(reason), now_iso, task_id),
            )
        updated = self.get_job(task_id)
        assert updated is not None
        return updated

    def list_jobs(self, status: str | None = None) -> list[dict[str, Any]]:
        if status is not None:
            rows = self._conn.execute(
                "SELECT * FROM research_jobs WHERE status = ? ORDER BY updated_at DESC, task_id ASC",
                (str(status),),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM research_jobs ORDER BY updated_at DESC, task_id ASC"
            ).fetchall()
        return [self._row_to_dict(r) for r in rows]
