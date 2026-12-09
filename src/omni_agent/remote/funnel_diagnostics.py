from __future__ import annotations

import html as html_lib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional

from omni_agent.core.pipeline_telemetry import DEFAULT_LOG_PATH, load_latest_trace_for_task

_SHORT_CH_NAMES: dict[str, str] = {
    "rozetka": "Rozetka",
    "prom": "Prom",
    "hotline": "Hotline",
    "olx": "OLX",
    "aliexpress": "Ali",
    "amazon_de": "AmzDE",
    "idealo_de": "Idealo",
    "ceneo_pl": "Ceneo",
}

_DROP_REASON_LABELS_UK: tuple[tuple[str, str], ...] = (
    ("category_guard", "не та категорія"),
    ("must_include_missing", "немає обов'язкової моделі/токена"),
    ("device_alias_missing", "не підходить під пристрій"),
    ("hard_exclude", "аксесуар / стоп-слово"),
    ("variant_exclude", "інша модифікація"),
    ("min_floor", "нижче мін. ціни"),
    ("max_ceiling", "вище макс. бюджету"),
    ("sku_incompatible_or_oos", "немає потрібного SKU / OOS"),
    ("jury:", "AI-журі відхилило"),
    ("risk:", "антифрод / ризик"),
    ("vision:", "Vision перевірка"),
    ("quarantine:", "карантин довіри / ціни"),
    ("funnel:", "статистична воронка"),
)


def _esc(val: Any) -> str:
    return html_lib.escape(str(val or ""), quote=True)


def _short_reason_uk(reason_status: str) -> str:
    up = (reason_status or "").strip().upper()
    if not up:
        return "порожньо"
    if "CHROME_PROFILE_LOCKED" in up:
        return "Chrome відкритий"
    if "SPA_UNHYDRATED" in up:
        return "SPA порожній"
    if any(tok in up for tok in ("ANTIBOT", "CAPTCHA", "403", "429", "503", "WAF")):
        return "антибот"
    if "HTTP_ERROR" in up:
        return "мережа"
    if "EMPTY" in up:
        return "порожньо"
    return up[:24].lower()


def _human_drop_reason_uk(raw_reason: str) -> str:
    low = (raw_reason or "").strip().lower()
    for prefix, label in _DROP_REASON_LABELS_UK:
        if prefix in low:
            return label
    return raw_reason[:48]


def format_channel_funnel_summary_html(
    task_id: str,
    configured_channels: list[str],
    ranked_offers: list[dict[str, Any]],
    manual_links: list[dict[str, Any]],
    *,
    log_path: str | Path = DEFAULT_LOG_PATH,
    channel_labels: Optional[dict[str, str]] = None,
) -> str:
    """
    Build a compact 1-2 line HTML summary of channel harvest & funnel survival:
    e.g. ``📡 <b>Воронка:</b> Prom <code>24→5</code> · OLX <code>0 (антибот)</code>``.
    Returns empty string when there is no telemetry trace, no manual_links, and no lock warning
    so simple cards remain uncluttered.
    """
    trace = load_latest_trace_for_task(task_id, log_path=log_path) if task_id else None
    trace_channels: dict[str, Any] = (trace or {}).get("channels") or {}

    ranked_counts: dict[str, int] = {}
    chrome_locked_fallback = False
    for off in ranked_offers or []:
        ch = str(off.get("channel") or "").strip().lower()
        if ch:
            ranked_counts[ch] = ranked_counts.get(ch, 0) + 1
        sp = off.get("specs") or {}
        if sp.get("chrome_profile_locked_fallback"):
            chrome_locked_fallback = True

    reason_by_ch: dict[str, str] = {}
    chrome_locked_manual = False
    for ml in manual_links or []:
        ch = str(ml.get("channel") or "").strip().lower()
        rs = str(ml.get("reason_status") or "").strip()
        if "CHROME_PROFILE_LOCKED" in rs.upper():
            chrome_locked_manual = True
        if ch and ch not in reason_by_ch and rs:
            reason_by_ch[ch] = rs

    if not trace_channels and not reason_by_ch and not chrome_locked_fallback:
        return ""

    ordered_chs: list[str] = []
    for source_list in (
        configured_channels or [],
        list(trace_channels.keys()),
        list(ranked_counts.keys()),
        list(reason_by_ch.keys()),
    ):
        for ch in source_list:
            c = str(ch or "").strip().lower()
            if c and c not in ordered_chs:
                ordered_chs.append(c)

    if not ordered_chs:
        return ""

    pills: list[str] = []
    for ch in ordered_chs:
        short_lbl = _SHORT_CH_NAMES.get(
            ch,
            (channel_labels or {}).get(ch, ch.upper()).split()[0],
        )
        t_stat = trace_channels.get(ch) or {}
        raw_cnt = int(t_stat.get("raw") or 0)
        final_cnt = max(int(t_stat.get("final_ranked") or 0), ranked_counts.get(ch, 0))
        if raw_cnt > 0 and final_cnt > 0:
            pills.append(f"{_esc(short_lbl)} <code>{raw_cnt}→{final_cnt}</code>")
        elif raw_cnt > 0 and final_cnt == 0:
            pills.append(f"{_esc(short_lbl)} <code>{raw_cnt}→0 (фільтр)</code>")
        elif final_cnt > 0:
            pills.append(f"{_esc(short_lbl)} <code>{final_cnt}</code>")
        elif ch in reason_by_ch:
            pills.append(f"{_esc(short_lbl)} <code>0 ({_esc(_short_reason_uk(reason_by_ch[ch]))})</code>")
        else:
            pills.append(f"{_esc(short_lbl)} <code>0</code>")

    lines = [f"📡 <b>Воронка:</b> {' · '.join(pills)}"]
    if chrome_locked_manual or chrome_locked_fallback:
        lines.append(
            "⚠️ <i>Вікно Chrome Hub відкрите — закрий його перед сканом для реальних цін AliExpress.</i>"
        )
    return "\n".join(lines)


def format_dropped_offers_html(
    task_id: str,
    raw_query: str,
    *,
    log_path: str | Path = DEFAULT_LOG_PATH,
    channel_labels: Optional[dict[str, str]] = None,
) -> str:
    """Format top drop reasons & sample titles per channel from pipeline_runs.jsonl."""
    trace = load_latest_trace_for_task(task_id, log_path=log_path) if task_id else None
    header = f"👀 <b>Відсіяні пропозиції</b>\n📦 <u>{_esc(raw_query[:80] or task_id)}</u>"
    if not trace:
        return (
            f"{header}\n\n"
            "ℹ️ Поки немає телеметрії відсіву для цього товару. "
            "Запустіть пошук («⚡ Швидка» або «🔬 Глибока»)."
        )

    channels: dict[str, Any] = trace.get("channels") or {}
    blocks: list[str] = []
    for ch, stats in channels.items():
        drop_reasons: dict[str, int] = stats.get("drop_reasons") or {}
        if not drop_reasons:
            continue
        drop_samples: dict[str, list[str]] = stats.get("drop_samples") or {}
        ch_lbl = (channel_labels or {}).get(ch, _SHORT_CH_NAMES.get(ch, ch.upper()))
        raw_n = int(stats.get("raw") or 0)
        final_n = int(stats.get("final_ranked") or 0)
        lines = [f"<b>{_esc(ch_lbl)}</b> (зібрано: <code>{raw_n}</code> → фінал: <code>{final_n}</code>)"]
        sorted_reasons = sorted(drop_reasons.items(), key=lambda kv: -int(kv[1]))[:5]
        for reason_key, cnt in sorted_reasons:
            r_uk = _human_drop_reason_uk(reason_key)
            samples = [str(s)[:48] for s in (drop_samples.get(reason_key) or [])[:2] if str(s).strip()]
            sample_txt = f" — <i>{_esc('; '.join(samples))}</i>" if samples else ""
            lines.append(f"• {_esc(r_uk)}: <code>{int(cnt)}</code>{sample_txt}")
        blocks.append("<blockquote>" + "\n".join(lines) + "</blockquote>")

    if not blocks:
        return f"{header}\n\n✅ В останньому запуску жодної пропозиції не відсіяно фільтрами."

    return f"{header}\n\n" + "\n\n".join(blocks[:6])


def import_saved_pages_for_task(
    saved_dir: Path,
    harvester_script: Path,
    task_obj: dict[str, Any],
    output_dir: Path,
) -> tuple[Optional[Path], int, str]:
    """
    Parse manually saved browser HTML pages from ``saved_dir`` via ``harvester_script --parse-saved``
    and rebind parsed offers to ``task_obj`` into a ready-to-ingest JSON manifest.
    """
    if not saved_dir.is_dir():
        return None, 0, "NO_HTML_FILES"
    html_files = sorted(
        p for p in saved_dir.iterdir() if p.is_file() and p.suffix.lower() in (".html", ".htm")
    )
    if not html_files:
        return None, 0, "NO_HTML_FILES"

    saved_out = output_dir / "_saved_import"
    saved_out.mkdir(parents=True, exist_ok=True)

    proc = subprocess.run(
        [
            sys.executable,
            str(harvester_script),
            "--parse-saved",
            "--saved-dir",
            str(saved_dir),
            "--output-dir",
            str(saved_out),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    latest_path = saved_out / "latest_relay_result.json"
    if proc.returncode != 0 or not latest_path.exists():
        return None, 0, f"HARVESTER_ERROR_{proc.returncode}"

    raw_bundle = json.loads(latest_path.read_text(encoding="utf-8"))
    raw_tasks = raw_bundle.get("tasks") or []
    offers: list[dict[str, Any]] = []
    manual_links: list[dict[str, Any]] = []
    tid = str(task_obj.get("task_id") or "SAVED_IMPORT")
    for rt in raw_tasks:
        for off in rt.get("offers") or []:
            off_copy = dict(off)
            off_copy["task_id"] = tid
            offers.append(off_copy)
        for ml in rt.get("manual_links") or []:
            ml_copy = dict(ml)
            ml_copy["task_id"] = tid
            manual_links.append(ml_copy)

    if not offers:
        return None, 0, "NO_PARSED_OFFERS"

    rebound_task = {
        **task_obj,
        "offers": offers,
        "manual_links": manual_links,
    }
    safe_tid = re.sub(r"[^a-zA-Z0-9_.-]+", "_", tid) or "task"
    out_json = output_dir / f"_tg_saved_{safe_tid}.json"
    out_json.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "generated_at": raw_bundle.get("generated_at", ""),
                "source_ip_mode": "saved_browser_html",
                "tasks": [rebound_task],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return out_json, len(offers), "OK"
