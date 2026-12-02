from __future__ import annotations

import html
import os
import sqlite3
import sys
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

import httpx
from pydantic import BaseModel, Field


class PowerMode(str, Enum):
    AC_FULL = "AC_FULL"
    BATTERY_ECO = "BATTERY_ECO"
    RECHARGING_LOCKED = "RECHARGING_LOCKED"
    PAUSED_LOW_BAT = "PAUSED_LOW_BAT"


class ManualOverride(str, Enum):
    AUTO = "AUTO"
    FORCE_ECO = "FORCE_ECO"
    FORCE_PAUSE = "FORCE_PAUSE"


class PowerReading(BaseModel):
    on_ac: bool
    battery_pct: Optional[int] = Field(default=None, ge=0, le=100)
    has_battery: bool = False
    raw_status: str = "AC/OK"


class PowerProfileConfig(BaseModel):
    mode: PowerMode
    label_uk: str
    allow_ai: bool
    allow_jev_e2b: bool
    allow_vision_e4b: bool
    ollama_threads: int = Field(..., ge=0)
    keep_alive: str
    vision_slots: int = Field(..., ge=0)
    harvest_pages: int = Field(..., ge=1)
    allow_bg_marathon: bool
    polite_delay_multiplier: float = Field(..., gt=0.0)


class PowerTransition(BaseModel):
    prev_mode: PowerMode
    new_mode: PowerMode
    reading: PowerReading
    recharge_lock: bool
    reason_uk: str
    should_unload_ollama: bool = False


def _now_utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_int_env(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def _clamp_int(val: int, lo: int, hi: int) -> int:
    return max(lo, min(hi, int(val)))


def read_system_power_status() -> PowerReading:
    """
    Zero-CPU cross-platform OS power reader (Windows kernel32 / Linux sysfs).
    Never raises; falls back safely to desktop AC mode on errors or missing batteries.
    """
    try:
        if sys.platform == "win32":
            import ctypes

            class _SystemPowerStatus(ctypes.Structure):
                _fields_ = [
                    ("ACLineStatus", ctypes.c_ubyte),
                    ("BatteryFlag", ctypes.c_ubyte),
                    ("BatteryLifePercent", ctypes.c_ubyte),
                    ("SystemStatusFlag", ctypes.c_ubyte),
                    ("BatteryLifeTime", ctypes.c_ulong),
                    ("BatteryFullLifeTime", ctypes.c_ulong),
                ]

            status = _SystemPowerStatus()
            if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):  # type: ignore[attr-defined]
                return PowerReading(
                    on_ac=True,
                    battery_pct=None,
                    has_battery=False,
                    raw_status="AC/Fallback",
                )
            if (status.BatteryFlag & 128) or status.BatteryLifePercent == 255:
                return PowerReading(
                    on_ac=True,
                    battery_pct=None,
                    has_battery=False,
                    raw_status="AC/Desktop",
                )
            on_ac = status.ACLineStatus == 1
            pct = min(100, max(0, int(status.BatteryLifePercent)))
            return PowerReading(
                on_ac=on_ac,
                battery_pct=pct,
                has_battery=True,
                raw_status=f"{'AC' if on_ac else 'Battery'} {pct}%",
            )

        if sys.platform.startswith("linux"):
            ps_root = Path("/sys/class/power_supply")
            if not ps_root.exists():
                return PowerReading(
                    on_ac=True,
                    battery_pct=None,
                    has_battery=False,
                    raw_status="AC/Desktop",
                )
            entries = sorted(ps_root.iterdir(), key=lambda p: p.name)
            bat_dirs = [p for p in entries if p.name.upper().startswith("BAT")]
            if not bat_dirs:
                return PowerReading(
                    on_ac=True,
                    battery_pct=None,
                    has_battery=False,
                    raw_status="AC/Desktop",
                )

            ac_online: Optional[bool] = None
            for p in entries:
                if p.name.upper().startswith(("AC", "ADP", "MAINS", "USB")):
                    online_file = p / "online"
                    if online_file.exists():
                        val = online_file.read_text(encoding="utf-8").strip()
                        if val == "1":
                            ac_online = True
                            break
                        if val == "0":
                            ac_online = False

            for bat in bat_dirs:
                status_file = bat / "status"
                bat_status = (
                    status_file.read_text(encoding="utf-8").strip().lower()
                    if status_file.exists()
                    else ""
                )
                cap_file = bat / "capacity"
                if not cap_file.exists():
                    continue
                pct = min(100, max(0, int(cap_file.read_text(encoding="utf-8").strip())))
                if ac_online is not None:
                    on_ac = ac_online
                else:
                    on_ac = bat_status in ("charging", "full", "not charging")
                if bat_status == "charging":
                    on_ac = True
                elif bat_status == "discharging" and ac_online is None:
                    on_ac = False
                return PowerReading(
                    on_ac=on_ac,
                    battery_pct=pct,
                    has_battery=True,
                    raw_status=f"{'AC' if on_ac else 'Battery'} {pct}% ({bat_status or 'unknown'})",
                )

            return PowerReading(
                on_ac=True,
                battery_pct=None,
                has_battery=False,
                raw_status="AC/Desktop",
            )
    except Exception:
        return PowerReading(
            on_ac=True,
            battery_pct=None,
            has_battery=False,
            raw_status="AC/Fallback",
        )

    return PowerReading(
        on_ac=True,
        battery_pct=None,
        has_battery=False,
        raw_status="AC/Desktop",
    )


def format_status_html(
    profile: PowerProfileConfig,
    reading: PowerReading,
    recharge_lock: bool,
    manual_override: ManualOverride,
) -> str:
    if reading.has_battery and reading.battery_pct is not None:
        src_icon = "🔌" if reading.on_ac else "🔋"
        src_text = "Мережа (AC)" if reading.on_ac else "Батарея"
        power_line = f"{src_icon} {src_text} · <b>{reading.battery_pct}%</b>"
    else:
        power_line = "🖥️ Стаціонарне живлення (AC, без батареї)"

    lock_text = "🔒 Активний (очікування заряду)" if recharge_lock else "🔓 Знято"
    override_labels = {
        ManualOverride.AUTO: "AUTO (автоматично)",
        ManualOverride.FORCE_ECO: "FORCE_ECO (примусово еко)",
        ManualOverride.FORCE_PAUSE: "FORCE_PAUSE (примусова пауза)",
    }
    override_text = override_labels.get(manual_override, manual_override.value)

    ai_text = "✅ Дозволено" if profile.allow_ai else "⛔ На паузі"
    jev_text = "✅" if profile.allow_jev_e2b else "⛔"
    vision_text = f"✅ ({profile.vision_slots} сл.)" if profile.allow_vision_e4b else "⛔ (0 сл.)"
    marathon_text = "✅ Так" if profile.allow_bg_marathon else "⏸️ Ні"

    lines = [
        "⚡ <b>Стан живлення та AI-профіль</b>",
        f"• <b>Режим:</b> {html.escape(profile.label_uk)}",
        f"• <b>Джерело:</b> {power_line}",
        f"• <b>Гістерезис-блокування:</b> {lock_text}",
        f"• <b>Керування:</b> <code>{html.escape(override_text)}</code>",
        f"• <b>Локальний AI:</b> {ai_text} · Jev E2B: {jev_text} · Vision E4B: {vision_text}",
        (
            f"• <b>Ресурси:</b> threads={profile.ollama_threads} · "
            f"keep_alive=<code>{html.escape(profile.keep_alive)}</code> · "
            f"harvest_pages={profile.harvest_pages} · "
            f"delay×{profile.polite_delay_multiplier:.1f} · марафон: {marathon_text}"
        ),
    ]
    return "\n".join(lines)


def format_transition_alert_html(transition: PowerTransition) -> str:
    reading = transition.reading
    if reading.has_battery and reading.battery_pct is not None:
        src = "🔌 AC" if reading.on_ac else "🔋 Батарея"
        bat_info = f"{src} ({reading.battery_pct}%)"
    else:
        bat_info = "🖥️ AC (без батареї)"

    lines = [
        "⚡ <b>Зміна режиму живлення</b>",
        f"• <b>Перехід:</b> <code>{html.escape(transition.prev_mode.value)}</code> → <code>{html.escape(transition.new_mode.value)}</code>",
        f"• <b>Живлення:</b> {bat_info}",
        f"• <b>Блокування зарядки:</b> {'🔒 Так' if transition.recharge_lock else '🔓 Ні'}",
        f"• <b>Причина:</b> {html.escape(transition.reason_uk)}",
    ]
    if transition.should_unload_ollama:
        lines.append(
            "• <b>Ollama:</b> 🧹 Моделі вивантажено з RAM (<code>keep_alive=0</code>) для збереження заряду"
        )
    return "\n".join(lines)


class BlackoutPowerManager:
    """
    Persistent blackout-aware power manager with SQLite WAL state and
    hysteresis lock (e.g., 40% cutoff -> locked until 100% recharge).
    """

    format_status_html = staticmethod(format_status_html)
    format_transition_alert_html = staticmethod(format_transition_alert_html)

    def __init__(
        self,
        db_path: str | Path = "data/shopping_hub.db",
        cutoff_pct: Optional[int] = None,
        resume_pct: Optional[int] = None,
        eco_vision_slots: Optional[int] = None,
        reader: Optional[Callable[[], PowerReading]] = None,
        ollama_transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        raw_cutoff = (
            cutoff_pct
            if cutoff_pct is not None
            else _parse_int_env("OMNI_BATTERY_CUTOFF_PCT", 40)
        )
        self.cutoff_pct = _clamp_int(raw_cutoff, 10, 95)

        raw_resume = (
            resume_pct
            if resume_pct is not None
            else _parse_int_env("OMNI_BATTERY_RESUME_PCT", 100)
        )
        self.resume_pct = _clamp_int(raw_resume, self.cutoff_pct + 5, 100)

        raw_eco_vision = (
            eco_vision_slots
            if eco_vision_slots is not None
            else _parse_int_env("OMNI_ECO_VISION_SLOTS", 0)
        )
        self.eco_vision_slots = _clamp_int(raw_eco_vision, 0, 5)

        self._reader: Callable[[], PowerReading] = reader or read_system_power_status
        self.ollama_transport = ollama_transport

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

    def __enter__(self) -> BlackoutPowerManager:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def _init_schema(self) -> None:
        now_iso = _now_utc_iso()
        with self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS power_manager_state (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    current_mode TEXT NOT NULL,
                    recharge_lock INTEGER NOT NULL DEFAULT 0,
                    manual_override TEXT NOT NULL DEFAULT 'AUTO',
                    last_battery_pct INTEGER,
                    last_on_ac INTEGER,
                    updated_at TEXT NOT NULL
                );
                """
            )
            self._conn.execute(
                """
                INSERT OR IGNORE INTO power_manager_state (
                    id, current_mode, recharge_lock, manual_override,
                    last_battery_pct, last_on_ac, updated_at
                ) VALUES (1, ?, 0, ?, NULL, NULL, ?)
                """,
                (PowerMode.AC_FULL.value, ManualOverride.AUTO.value, now_iso),
            )

    def get_state(self) -> dict[str, Any]:
        row = self._conn.execute(
            "SELECT * FROM power_manager_state WHERE id = 1"
        ).fetchone()
        assert row is not None
        d = dict(row)
        d["recharge_lock"] = bool(d.get("recharge_lock"))
        if d.get("last_on_ac") is not None:
            d["last_on_ac"] = bool(d["last_on_ac"])
        return d

    def get_profile(self, mode: PowerMode) -> PowerProfileConfig:
        if mode == PowerMode.AC_FULL:
            return PowerProfileConfig(
                mode=PowerMode.AC_FULL,
                label_uk="🟢 AC_FULL (повна потужність)",
                allow_ai=True,
                allow_jev_e2b=True,
                allow_vision_e4b=True,
                ollama_threads=6,
                keep_alive="2m",
                vision_slots=10,
                harvest_pages=2,
                allow_bg_marathon=True,
                polite_delay_multiplier=1.0,
            )
        if mode == PowerMode.BATTERY_ECO:
            return PowerProfileConfig(
                mode=PowerMode.BATTERY_ECO,
                label_uk="🟡 BATTERY_ECO (економія заряду)",
                allow_ai=True,
                allow_jev_e2b=True,
                allow_vision_e4b=self.eco_vision_slots > 0,
                ollama_threads=3,
                keep_alive="30s",
                vision_slots=self.eco_vision_slots,
                harvest_pages=1,
                allow_bg_marathon=False,
                polite_delay_multiplier=1.5,
            )
        if mode == PowerMode.RECHARGING_LOCKED:
            return PowerProfileConfig(
                mode=PowerMode.RECHARGING_LOCKED,
                label_uk=f"🔌🔒 RECHARGING_LOCKED (зарядка до {self.resume_pct}%)",
                allow_ai=False,
                allow_jev_e2b=False,
                allow_vision_e4b=False,
                ollama_threads=0,
                keep_alive="0",
                vision_slots=0,
                harvest_pages=1,
                allow_bg_marathon=False,
                polite_delay_multiplier=2.0,
            )
        return PowerProfileConfig(
            mode=PowerMode.PAUSED_LOW_BAT,
            label_uk="🔴 PAUSED_LOW_BAT (AI на паузі)",
            allow_ai=False,
            allow_jev_e2b=False,
            allow_vision_e4b=False,
            ollama_threads=0,
            keep_alive="0",
            vision_slots=0,
            harvest_pages=1,
            allow_bg_marathon=False,
            polite_delay_multiplier=2.0,
        )

    def _build_reason_uk(
        self,
        *,
        prev_mode: PowerMode,
        new_mode: PowerMode,
        prev_lock: bool,
        recharge_lock: bool,
        manual_override: ManualOverride,
        reading: PowerReading,
    ) -> str:
        pct = reading.battery_pct
        if manual_override == ManualOverride.FORCE_PAUSE and new_mode == PowerMode.PAUSED_LOW_BAT:
            return "Ручна пауза AI (/power pause)"
        if new_mode == PowerMode.PAUSED_LOW_BAT:
            if pct is not None and pct < self.cutoff_pct:
                return (
                    f"Низький заряд батареї ({pct}% < {self.cutoff_pct}%) — "
                    f"активовано блокування до {self.resume_pct}%"
                )
            return (
                f"Робота від батареї ({pct}%) під час дії блокування "
                f"до {self.resume_pct}%"
            )
        if new_mode == PowerMode.RECHARGING_LOCKED:
            return (
                f"Мережа повернулась ({pct}%), але діє гістерезис-блокування "
                f"до {self.resume_pct}% для швидкої зарядки"
            )
        if new_mode == PowerMode.BATTERY_ECO:
            if manual_override == ManualOverride.FORCE_ECO:
                return "Ручний економ-режим (/power eco)"
            return (
                f"Живлення від батареї ({pct}% >= {self.cutoff_pct}%) — "
                "увімкнено економ-режим"
            )
        # AC_FULL
        if prev_lock and not recharge_lock and pct is not None:
            return (
                f"Заряд досяг {pct}% (>= {self.resume_pct}%) — "
                "блокування знято, відновлено повну потужність"
            )
        if not reading.has_battery or pct is None:
            return "Стаціонарне живлення від мережі (без батареї)"
        if prev_mode in (PowerMode.RECHARGING_LOCKED, PowerMode.PAUSED_LOW_BAT):
            return "Гістерезис-блокування знято — відновлено повну потужність (AC)"
        return "Живлення від мережі (AC) — відновлено повну потужність"

    def evaluate(
        self,
        reading: Optional[PowerReading] = None,
    ) -> tuple[PowerProfileConfig, Optional[PowerTransition]]:
        active_reading = reading if reading is not None else self._reader()
        state = self.get_state()

        prev_mode = PowerMode(state["current_mode"])
        prev_lock = bool(state["recharge_lock"])
        manual_override = ManualOverride(state["manual_override"])
        recharge_lock = prev_lock

        if manual_override == ManualOverride.FORCE_PAUSE:
            new_mode = PowerMode.PAUSED_LOW_BAT
        elif not active_reading.has_battery or active_reading.battery_pct is None:
            recharge_lock = False
            new_mode = (
                PowerMode.BATTERY_ECO
                if manual_override == ManualOverride.FORCE_ECO
                else PowerMode.AC_FULL
            )
        else:
            pct = active_reading.battery_pct
            if pct < self.cutoff_pct:
                recharge_lock = True
            elif recharge_lock and pct >= self.resume_pct:
                recharge_lock = False

            if recharge_lock:
                if active_reading.on_ac:
                    new_mode = PowerMode.RECHARGING_LOCKED
                else:
                    new_mode = PowerMode.PAUSED_LOW_BAT
            else:
                if manual_override == ManualOverride.FORCE_ECO:
                    new_mode = PowerMode.BATTERY_ECO
                elif active_reading.on_ac:
                    new_mode = PowerMode.AC_FULL
                else:
                    new_mode = PowerMode.BATTERY_ECO

        now_iso = _now_utc_iso()
        with self._conn:
            self._conn.execute(
                """
                UPDATE power_manager_state
                SET current_mode = ?,
                    recharge_lock = ?,
                    manual_override = ?,
                    last_battery_pct = ?,
                    last_on_ac = ?,
                    updated_at = ?
                WHERE id = 1
                """,
                (
                    new_mode.value,
                    int(recharge_lock),
                    manual_override.value,
                    active_reading.battery_pct,
                    int(active_reading.on_ac),
                    now_iso,
                ),
            )

        profile = self.get_profile(new_mode)
        if new_mode != prev_mode:
            reason_uk = self._build_reason_uk(
                prev_mode=prev_mode,
                new_mode=new_mode,
                prev_lock=prev_lock,
                recharge_lock=recharge_lock,
                manual_override=manual_override,
                reading=active_reading,
            )
            transition = PowerTransition(
                prev_mode=prev_mode,
                new_mode=new_mode,
                reading=active_reading,
                recharge_lock=recharge_lock,
                reason_uk=reason_uk,
                should_unload_ollama=new_mode
                in (PowerMode.PAUSED_LOW_BAT, PowerMode.RECHARGING_LOCKED),
            )
            return profile, transition

        return profile, None

    def set_manual_override(
        self,
        override: ManualOverride,
    ) -> tuple[PowerProfileConfig, Optional[PowerTransition]]:
        norm_override = ManualOverride(override)
        now_iso = _now_utc_iso()
        with self._conn:
            self._conn.execute(
                """
                UPDATE power_manager_state
                SET manual_override = ?,
                    updated_at = ?
                WHERE id = 1
                """,
                (norm_override.value, now_iso),
            )
        return self.evaluate()

    def resume_from_lock(self) -> tuple[PowerProfileConfig, Optional[PowerTransition]]:
        now_iso = _now_utc_iso()
        with self._conn:
            self._conn.execute(
                """
                UPDATE power_manager_state
                SET recharge_lock = 0,
                    manual_override = ?,
                    updated_at = ?
                WHERE id = 1
                """,
                (ManualOverride.AUTO.value, now_iso),
            )
        return self.evaluate()

    async def unload_ollama_models(
        self,
        models: Optional[Sequence[str]] = None,
    ) -> list[str]:
        raw_base = os.environ.get("OMNI_LOCAL_VERIFIER_URL", "").strip()
        if not raw_base:
            return []
        base_url = raw_base.rstrip("/")
        for suffix in ("/api/chat", "/api/generate"):
            if base_url.endswith(suffix):
                base_url = base_url[: -len(suffix)].rstrip("/")
                break

        if models is None:
            candidates: list[str] = [
                os.environ.get("OMNI_JEV_MODEL", "").strip() or "gemma4:e2b",
                os.environ.get("OMNI_VISION_MODEL", "").strip() or "gemma4:e4b",
            ]
        else:
            candidates = [str(m).strip() for m in models if str(m).strip()]

        dedup_models: list[str] = []
        seen: set[str] = set()
        for m in candidates:
            if m not in seen:
                seen.add(m)
                dedup_models.append(m)

        if not dedup_models:
            return []

        unloaded: list[str] = []
        try:
            async with httpx.AsyncClient(
                timeout=4.0,
                transport=self.ollama_transport,
            ) as client:
                for model_name in dedup_models:
                    try:
                        resp = await client.post(
                            f"{base_url}/api/generate",
                            json={"model": model_name, "prompt": "", "keep_alive": 0},
                        )
                        resp.raise_for_status()
                        unloaded.append(model_name)
                    except Exception:
                        continue
        except Exception:
            return unloaded

        return unloaded
