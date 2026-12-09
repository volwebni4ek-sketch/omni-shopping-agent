from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from pydantic import BaseModel, Field

DEFAULT_LOG_PATH = Path("data/logs/pipeline_runs.jsonl")

_VALID_FUNNEL_STAGES: frozenset[str] = frozenset(
    {
        "raw",
        "after_category",
        "after_device",
        "after_excludes",
        "after_price_bounds",
        "after_panel_a_jury",
        "after_panel_b_risk",
        "after_vision_gate",
        "final_ranked",
    }
)

SCREEN_PROTECTOR_POSITIVE_KEYWORDS: tuple[str, ...] = (
    "скло",
    "стекло",
    "glass",
    "panzerglas",
    "schutzglas",
    "szkło",
    "screen protector",
    "tempered",
    "displayschutz",
    "glas.tr",
    "aluminacore",
    "easy slide",
    "armorite",
    "onetouch",
    "dome",
)

_AUTH_HEADER_RE = re.compile(
    r"(?i)\b(authorization)\s*:\s*(?:(?:bearer|basic|token)\s+)?[^\r\n,;]+"
)
_HEADER_KEY_RE = re.compile(
    r"(?i)\b(x-api-key|x-auth-token)\s*:\s*[^\s,;\"']+"
)
_BEARER_RE = re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{8,}")
_KV_SECRET_RE = re.compile(
    r"(?i)\b(token|access_token|refresh_token|auth_token|api_key|apikey|secret|client_secret|app_secret|password|passwd|session_id|cookie)\s*([:=])\s*(?:\"[^\"]*\"|'[^']*'|[^\s&,;\"']+)"
)
_PROVIDER_KEY_RE = re.compile(
    r"(?:AIza[0-9A-Za-z_-]{20,}|sk-[A-Za-z0-9_-]{16,}|gh[po]_[A-Za-z0-9]{20,}|bot\d{5,}:[A-Za-z0-9_-]{20,})"
)


class ChannelFunnelStats(BaseModel):
    raw: int = 0
    after_category: int = 0
    after_device: int = 0
    after_excludes: int = 0
    after_price_bounds: int = 0
    after_panel_a_jury: int = 0
    after_panel_b_risk: int = 0
    after_vision_gate: int = 0
    final_ranked: int = 0
    drop_reasons: dict[str, int] = Field(default_factory=dict)
    drop_samples: dict[str, list[str]] = Field(default_factory=dict)


class PipelineRunTrace(BaseModel):
    run_id: str
    timestamp_utc: str
    task_id: str
    raw_query: str = ""
    timings_sec: dict[str, float] = Field(default_factory=dict)
    channels: dict[str, ChannelFunnelStats] = Field(default_factory=dict)
    vision_gate_status: str = ""
    power_mode: str = ""
    notes: list[str] = Field(default_factory=list)


class FunnelTracker:
    """In-memory per-run funnel telemetry collector for multi-channel ingestion."""

    def __init__(self, task_id: str, raw_query: str = "") -> None:
        self.task_id = task_id
        self.raw_query = raw_query
        self.run_id = uuid.uuid4().hex[:12]
        self.channels: dict[str, ChannelFunnelStats] = {}
        self.timings_sec: dict[str, float] = {}

    def _get_channel_stats(self, channel: str) -> ChannelFunnelStats:
        key = (channel or "unknown").strip().lower() or "unknown"
        stats = self.channels.get(key)
        if stats is None:
            stats = ChannelFunnelStats()
            self.channels[key] = stats
        return stats

    def record_stage(self, channel: str, stage: str, count: int) -> None:
        stats = self._get_channel_stats(channel)
        if stage in _VALID_FUNNEL_STAGES:
            setattr(stats, stage, max(0, int(count)))

    def record_drop(self, channel: str, reason: str, title: str = "") -> None:
        stats = self._get_channel_stats(channel)
        reason_key = (reason or "unknown").strip() or "unknown"
        stats.drop_reasons[reason_key] = stats.drop_reasons.get(reason_key, 0) + 1

        if title:
            sample = title.replace("\r", " ").replace("\n", " ").strip()[:90]
            if sample:
                samples = stats.drop_samples.setdefault(reason_key, [])
                if len(samples) < 3 and sample not in samples:
                    samples.append(sample)

    def set_timing(self, name: str, seconds: float) -> None:
        key = (name or "").strip()
        if key:
            self.timings_sec[key] = round(max(0.0, float(seconds)), 6)

    def build_trace(
        self,
        *,
        vision_gate_status: str = "",
        power_mode: str = "",
        notes: Optional[list[str]] = None,
    ) -> PipelineRunTrace:
        return PipelineRunTrace(
            run_id=self.run_id,
            timestamp_utc=datetime.now(timezone.utc).isoformat(),
            task_id=self.task_id,
            raw_query=self.raw_query,
            timings_sec=dict(self.timings_sec),
            channels={k: v.model_copy(deep=True) for k, v in self.channels.items()},
            vision_gate_status=vision_gate_status,
            power_mode=power_mode,
            notes=list(notes) if notes else [],
        )


def append_pipeline_trace(
    trace: PipelineRunTrace,
    log_path: str | Path = DEFAULT_LOG_PATH,
    max_entries: int = 200,
) -> Path:
    """Append a trace as single-line JSONL and bound the file to max_entries newest lines."""
    path = Path(log_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    lines: list[str] = []
    if path.exists():
        lines = [
            line
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    lines.append(trace.model_dump_json())
    if max_entries > 0:
        lines = lines[-max_entries:]
    else:
        lines = []

    payload = "\n".join(lines) + ("\n" if lines else "")
    path.write_text(payload, encoding="utf-8")
    return path


def load_latest_trace_for_task(
    task_id: str,
    log_path: str | Path = DEFAULT_LOG_PATH,
) -> Optional[dict[str, Any]]:
    """Return the newest trace dict matching task_id from a JSONL log, or None."""
    path = Path(log_path)
    if not path.exists():
        return None

    raw_lines = path.read_text(encoding="utf-8").splitlines()
    for line in reversed(raw_lines):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and obj.get("task_id") == task_id:
            return obj
    return None


def _redact_secrets(line: str) -> str:
    redacted = _AUTH_HEADER_RE.sub(lambda m: f"{m.group(1)}: [REDACTED]", line)
    redacted = _HEADER_KEY_RE.sub(lambda m: f"{m.group(1)}: [REDACTED]", redacted)
    redacted = _BEARER_RE.sub(lambda m: f"{m.group(1)} [REDACTED]", redacted)
    redacted = _KV_SECRET_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}[REDACTED]", redacted)
    redacted = _PROVIDER_KEY_RE.sub("[REDACTED]", redacted)
    return redacted


def sanitize_harvester_log_tail(raw_stdout: str, max_lines: int = 25) -> list[str]:
    """Extract the last max_lines non-empty lines with credentials/tokens redacted."""
    if not raw_stdout or max_lines <= 0:
        return []

    non_empty = [line.strip() for line in raw_stdout.splitlines() if line.strip()]
    tail = non_empty[-max_lines:]
    return [_redact_secrets(line) for line in tail]


GAMING_MOUSE_POSITIVE_KEYWORDS: tuple[str, ...] = (
    "миш",
    "мыш",
    "mouse",
    "maus",
    "mysz",
)

LASER_LEVEL_POSITIVE_KEYWORDS: tuple[str, ...] = (
    "рівень",
    "уровень",
    "нівелір",
    "нивелир",
    "laser level",
    "лазерн",
    "linienlaser",
    "kreuzlinienlaser",
)

MIDI_SYNTH_POSITIVE_KEYWORDS: tuple[str, ...] = (
    "midi",
    "міді",
    "миди",
    "synth",
    "синтез",
    "keyboard",
    "клавіатур",
    "клавиатур",
    "piano",
    "піанін",
    "пианин",
    "drum pad",
    "drum machine",
    "драм",
    "groovebox",
    "sampler",
    "семплер",
    "smk-25",
    "smk-37",
    "smk-ⅱ",
    "smc-pad",
    "fm-1",
    "fm1",
    "mpk mini",
    "minilab",
    "launchkey",
    "starrykey",
    "starrypad",
    "medo",
    "volca",
)


WIFI_MESH_POSITIVE_KEYWORDS: tuple[str, ...] = (
    "mesh",
    "deco",
    "zenwifi",
    "orbi",
    "halo h",
    "cudy",
    "eero",
    "velox",
    "wi-fi",
    "wifi",
    "wlan",
    "роутер",
    "маршрутизатор",
    "router",
)


TONOMETER_POSITIVE_KEYWORDS: tuple[str, ...] = (
    "тонометр",
    "тиск",
    "давлен",
    "omron",
    "m7",
    "x7",
    "m6",
    "m4",
    "m3",
    "hem-7",
    "blutdruck",
    "blood pressure",
)

WIFI_ROUTER_POSITIVE_KEYWORDS: tuple[str, ...] = (
    "router",
    "роутер",
    "маршрутизатор",
    "rt-ax",
    "rt-be",
    "tuf-ax",
    "tuf gaming ax",
    "zenwifi",
    "mesh",
    "wi-fi",
    "wifi",
    "wlan",
    "ax4200",
    "ax6000",
    "ax86u",
    "ax59u",
    "be58u",
)


def matches_positive_category_guard(
    title: str,
    category: str,
    *,
    must_include_any: Optional[list[str]] = None,
) -> bool:
    """
    Require explicit positive category evidence for high-false-positive categories
    and optional task-level ``must_include_any`` tokens.

    For ``screen_protector``, rejects phone cases/covers that omit the word ``case``
    unless the title explicitly includes a known glass/protector keyword.
    For ``gaming_mouse``, rejects off-category hardware (dongles, batteries, chargers).
    For ``laser_level``, rejects standalone tripods, batteries, and unrelated accessories.
    For ``midi_synth``, rejects Bluetooth speakers, projectors, microphones, and guitar pedals.
    For ``wifi_mesh``, rejects wall mounts, brackets, and standalone power adapters.
    For ``tonometer``, rejects unrelated medical gear/cuffs/adapters without device cues.
    For ``wifi_router``, rejects USB dongles, PCIe cards, and unrelated brackets.
    """
    cat = (category or "").strip().lower()
    lowered = (title or "").lower()
    if must_include_any:
        tokens = [str(tok).strip().lower() for tok in must_include_any if str(tok).strip()]
        if tokens and not any(tok in lowered for tok in tokens):
            return False
    if cat == "screen_protector":
        return any(kw in lowered for kw in SCREEN_PROTECTOR_POSITIVE_KEYWORDS)
    if cat in {"gaming_mouse", "mouse"}:
        return any(kw in lowered for kw in GAMING_MOUSE_POSITIVE_KEYWORDS)
    if cat == "laser_level":
        return any(kw in lowered for kw in LASER_LEVEL_POSITIVE_KEYWORDS)
    if cat in {"midi_synth", "midi_synth_controller", "midi_controller"}:
        return any(kw in lowered for kw in MIDI_SYNTH_POSITIVE_KEYWORDS)
    if cat == "wifi_mesh":
        return any(kw in lowered for kw in WIFI_MESH_POSITIVE_KEYWORDS)
    if cat in {"tonometer", "blood_pressure"}:
        return any(kw in lowered for kw in TONOMETER_POSITIVE_KEYWORDS)
    if cat in {"wifi_router", "router"}:
        return any(kw in lowered for kw in WIFI_ROUTER_POSITIVE_KEYWORDS)
    return True
