from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from omni_agent.core.power_manager import (
    BlackoutPowerManager,
    ManualOverride,
    PowerMode,
    PowerReading,
    format_status_html,
    format_transition_alert_html,
    read_system_power_status,
)


def test_full_blackout_hysteresis_cycle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OMNI_ECO_VISION_SLOTS", raising=False)
    monkeypatch.delenv("OMNI_BATTERY_CUTOFF_PCT", raising=False)
    monkeypatch.delenv("OMNI_BATTERY_RESUME_PCT", raising=False)

    current = PowerReading(on_ac=True, battery_pct=95, has_battery=True, raw_status="AC 95%")
    pm = BlackoutPowerManager(
        db_path=tmp_path / "power.db",
        reader=lambda: current,
    )

    # 1. Start AC 95% -> AC_FULL
    profile, transition = pm.evaluate()
    assert profile.mode == PowerMode.AC_FULL
    assert profile.allow_ai is True
    assert profile.allow_jev_e2b is True
    assert profile.allow_vision_e4b is True
    assert profile.ollama_threads == 6
    assert profile.keep_alive == "2m"
    assert profile.vision_slots == 10
    assert profile.harvest_pages == 2
    assert profile.allow_bg_marathon is True
    assert profile.polite_delay_multiplier == 1.0
    assert transition is None

    # 2. Power out (battery 65%) -> transition to BATTERY_ECO
    current = PowerReading(on_ac=False, battery_pct=65, has_battery=True, raw_status="Battery 65%")
    profile, transition = pm.evaluate()
    assert profile.mode == PowerMode.BATTERY_ECO
    assert profile.allow_ai is True
    assert profile.allow_jev_e2b is True
    assert profile.ollama_threads == 3
    assert profile.allow_bg_marathon is False
    assert profile.harvest_pages == 1
    assert profile.keep_alive == "30s"
    assert profile.vision_slots == 0
    assert profile.allow_vision_e4b is False
    assert transition is not None
    assert transition.prev_mode == PowerMode.AC_FULL
    assert transition.new_mode == PowerMode.BATTERY_ECO
    assert transition.recharge_lock is False
    assert transition.should_unload_ollama is False

    # 3. Battery drops to 39% -> PAUSED_LOW_BAT, recharge_lock=True, should_unload_ollama=True
    current = PowerReading(on_ac=False, battery_pct=39, has_battery=True, raw_status="Battery 39%")
    profile, transition = pm.evaluate()
    assert profile.mode == PowerMode.PAUSED_LOW_BAT
    assert profile.allow_ai is False
    assert profile.keep_alive == "0"
    assert profile.vision_slots == 0
    assert transition is not None
    assert transition.prev_mode == PowerMode.BATTERY_ECO
    assert transition.new_mode == PowerMode.PAUSED_LOW_BAT
    assert transition.recharge_lock is True
    assert transition.should_unload_ollama is True

    # 4. Power returns at 45% -> RECHARGING_LOCKED (still locked! allow_ai=False)
    current = PowerReading(on_ac=True, battery_pct=45, has_battery=True, raw_status="AC 45%")
    profile, transition = pm.evaluate()
    assert profile.mode == PowerMode.RECHARGING_LOCKED
    assert profile.allow_ai is False
    assert profile.allow_jev_e2b is False
    assert profile.allow_vision_e4b is False
    assert profile.keep_alive == "0"
    assert transition is not None
    assert transition.prev_mode == PowerMode.PAUSED_LOW_BAT
    assert transition.new_mode == PowerMode.RECHARGING_LOCKED
    assert transition.recharge_lock is True
    assert transition.should_unload_ollama is True

    # 5. Still charging at 99% -> stays RECHARGING_LOCKED (allow_ai=False)
    current = PowerReading(on_ac=True, battery_pct=99, has_battery=True, raw_status="AC 99%")
    profile, transition = pm.evaluate()
    assert profile.mode == PowerMode.RECHARGING_LOCKED
    assert profile.allow_ai is False
    assert transition is None

    # 6. Reaches 100% -> unlocks (recharge_lock=False) and transitions to AC_FULL
    current = PowerReading(on_ac=True, battery_pct=100, has_battery=True, raw_status="AC 100%")
    profile, transition = pm.evaluate()
    assert profile.mode == PowerMode.AC_FULL
    assert profile.allow_ai is True
    assert profile.allow_bg_marathon is True
    assert transition is not None
    assert transition.prev_mode == PowerMode.RECHARGING_LOCKED
    assert transition.new_mode == PowerMode.AC_FULL
    assert transition.recharge_lock is False
    assert transition.should_unload_ollama is False

    pm.close()


def test_persistence_across_restart(tmp_path: Path) -> None:
    db_file = tmp_path / "shopping_hub.db"

    pm1 = BlackoutPowerManager(db_path=db_file)
    # Trigger lock below 40%
    p1, tr1 = pm1.evaluate(
        PowerReading(on_ac=False, battery_pct=35, has_battery=True, raw_status="Battery 35%")
    )
    assert p1.mode == PowerMode.PAUSED_LOW_BAT
    assert tr1 is not None and tr1.recharge_lock is True

    # Power returns at 45% -> RECHARGING_LOCKED
    p2, tr2 = pm1.evaluate(
        PowerReading(on_ac=True, battery_pct=45, has_battery=True, raw_status="AC 45%")
    )
    assert p2.mode == PowerMode.RECHARGING_LOCKED
    assert tr2 is not None and tr2.recharge_lock is True
    pm1.close()

    # Simulate daemon restart with brand-new instance pointing to same SQLite db_path
    pm2 = BlackoutPowerManager(
        db_path=db_file,
        reader=lambda: PowerReading(
            on_ac=True, battery_pct=60, has_battery=True, raw_status="AC 60%"
        ),
    )
    profile_after_restart, transition_after_restart = pm2.evaluate()
    assert profile_after_restart.mode == PowerMode.RECHARGING_LOCKED
    assert profile_after_restart.allow_ai is False
    assert transition_after_restart is None
    assert pm2.get_state()["recharge_lock"] is True
    pm2.close()


def test_custom_resume_pct_80_cap(tmp_path: Path) -> None:
    pm = BlackoutPowerManager(db_path=tmp_path / "asus_cap.db", cutoff_pct=40, resume_pct=80)

    # Drop below 40% to engage lock
    p1, _ = pm.evaluate(PowerReading(on_ac=False, battery_pct=38, has_battery=True))
    assert p1.mode == PowerMode.PAUSED_LOW_BAT

    # Charging at 79% -> still locked
    p2, tr2 = pm.evaluate(PowerReading(on_ac=True, battery_pct=79, has_battery=True))
    assert p2.mode == PowerMode.RECHARGING_LOCKED
    assert p2.allow_ai is False
    assert tr2 is not None and tr2.recharge_lock is True

    # Reaches 80% -> unlocks cleanly to AC_FULL
    p3, tr3 = pm.evaluate(PowerReading(on_ac=True, battery_pct=80, has_battery=True))
    assert p3.mode == PowerMode.AC_FULL
    assert p3.allow_ai is True
    assert tr3 is not None
    assert tr3.prev_mode == PowerMode.RECHARGING_LOCKED
    assert tr3.new_mode == PowerMode.AC_FULL
    assert tr3.recharge_lock is False
    pm.close()


def test_manual_overrides_and_resume_from_lock(tmp_path: Path) -> None:
    current = PowerReading(on_ac=True, battery_pct=55, has_battery=True, raw_status="AC 55%")
    pm = BlackoutPowerManager(
        db_path=tmp_path / "manual.db",
        reader=lambda: current,
    )

    # Lock via low battery then plug back in at 55%
    current = PowerReading(on_ac=False, battery_pct=30, has_battery=True, raw_status="Battery 30%")
    pm.evaluate()
    current = PowerReading(on_ac=True, battery_pct=55, has_battery=True, raw_status="AC 55%")
    p_locked, _ = pm.evaluate()
    assert p_locked.mode == PowerMode.RECHARGING_LOCKED

    # resume_from_lock() unlocks early at 55% AC -> AC_FULL
    p_resumed, tr_resumed = pm.resume_from_lock()
    assert p_resumed.mode == PowerMode.AC_FULL
    assert p_resumed.allow_ai is True
    assert tr_resumed is not None
    assert tr_resumed.prev_mode == PowerMode.RECHARGING_LOCKED
    assert tr_resumed.new_mode == PowerMode.AC_FULL
    assert tr_resumed.recharge_lock is False

    # FORCE_ECO forces BATTERY_ECO even on AC
    p_eco, tr_eco = pm.set_manual_override(ManualOverride.FORCE_ECO)
    assert p_eco.mode == PowerMode.BATTERY_ECO
    assert tr_eco is not None
    assert tr_eco.prev_mode == PowerMode.AC_FULL
    assert tr_eco.new_mode == PowerMode.BATTERY_ECO

    # FORCE_PAUSE pauses AI even on AC
    p_pause, tr_pause = pm.set_manual_override(ManualOverride.FORCE_PAUSE)
    assert p_pause.mode == PowerMode.PAUSED_LOW_BAT
    assert p_pause.allow_ai is False
    assert tr_pause is not None
    assert tr_pause.should_unload_ollama is True

    # AUTO restores automatic control (55% AC without lock -> AC_FULL)
    p_auto, tr_auto = pm.set_manual_override(ManualOverride.AUTO)
    assert p_auto.mode == PowerMode.AC_FULL
    assert p_auto.allow_ai is True
    assert tr_auto is not None
    assert tr_auto.prev_mode == PowerMode.PAUSED_LOW_BAT
    assert tr_auto.new_mode == PowerMode.AC_FULL
    pm.close()


@pytest.mark.asyncio
async def test_unload_ollama_models_and_fail_open(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        calls.append(
            {
                "method": request.method,
                "url": str(request.url),
                "body": json.loads(request.content.decode("utf-8")),
            }
        )
        return httpx.Response(200, json={"done": True})

    monkeypatch.setenv("OMNI_LOCAL_VERIFIER_URL", "http://127.0.0.1:11434/")
    monkeypatch.setenv("OMNI_JEV_MODEL", "gemma4:e2b")
    monkeypatch.setenv("OMNI_VISION_MODEL", "gemma4:e4b")

    pm = BlackoutPowerManager(
        db_path=tmp_path / "ollama_ok.db",
        ollama_transport=httpx.MockTransport(_ok_handler),
    )
    unloaded = await pm.unload_ollama_models()
    assert unloaded == ["gemma4:e2b", "gemma4:e4b"]
    assert len(calls) == 2
    for idx, model_name in enumerate(["gemma4:e2b", "gemma4:e4b"]):
        assert calls[idx]["method"] == "POST"
        assert calls[idx]["url"] == "http://127.0.0.1:11434/api/generate"
        assert calls[idx]["body"] == {"model": model_name, "prompt": "", "keep_alive": 0}
    pm.close()

    # Fail-open when Ollama is offline / raises ConnectError
    def _offline_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Connection refused", request=request)

    pm_offline = BlackoutPowerManager(
        db_path=tmp_path / "ollama_offline.db",
        ollama_transport=httpx.MockTransport(_offline_handler),
    )
    unloaded_offline = await pm_offline.unload_ollama_models()
    assert unloaded_offline == []
    pm_offline.close()

    # Empty OMNI_LOCAL_VERIFIER_URL returns [] immediately
    monkeypatch.delenv("OMNI_LOCAL_VERIFIER_URL", raising=False)
    pm_unset = BlackoutPowerManager(db_path=tmp_path / "ollama_unset.db")
    assert await pm_unset.unload_ollama_models() == []
    pm_unset.close()


def test_desktop_no_battery_stays_ac_full(tmp_path: Path) -> None:
    pm = BlackoutPowerManager(
        db_path=tmp_path / "desktop.db",
        reader=lambda: PowerReading(
            on_ac=True,
            battery_pct=None,
            has_battery=False,
            raw_status="AC/Desktop",
        ),
    )
    profile, transition = pm.evaluate()
    assert profile.mode == PowerMode.AC_FULL
    assert profile.allow_ai is True
    assert profile.allow_bg_marathon is True
    assert transition is None
    assert pm.get_state()["recharge_lock"] is False
    pm.close()


def test_eco_vision_slots_env_and_ukrainian_html_helpers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OMNI_ECO_VISION_SLOTS", "2")
    pm = BlackoutPowerManager(db_path=tmp_path / "eco_vision.db")

    reading = PowerReading(on_ac=False, battery_pct=70, has_battery=True, raw_status="Battery 70%")
    profile, transition = pm.evaluate(reading)
    assert profile.mode == PowerMode.BATTERY_ECO
    assert profile.vision_slots == 2
    assert profile.allow_vision_e4b is True
    assert transition is not None

    status_html = format_status_html(profile, reading, False, ManualOverride.AUTO)
    assert "BATTERY_ECO" in status_html
    assert "70%" in status_html
    assert "Стан живлення" in status_html

    alert_html = format_transition_alert_html(transition)
    assert "AC_FULL" in alert_html
    assert "BATTERY_ECO" in alert_html
    assert "Зміна режиму живлення" in alert_html

    # Verify zero-CPU OS power reader never raises on current machine
    sys_reading = read_system_power_status()
    assert isinstance(sys_reading, PowerReading)
    pm.close()


@pytest.mark.asyncio
async def test_telegram_daemon_power_command_and_transition_push_alert(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omni_agent.remote.telegram_bot_daemon import TelegramRelayDaemon

    sent_messages: list[dict[str, Any]] = []
    unload_calls: list[dict[str, Any]] = []

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/api/generate"):
            unload_calls.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"done": True})
        if "/sendMessage" in url:
            sent_messages.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"ok": True, "result": {"message_id": len(sent_messages)}})
        return httpx.Response(200, json={"ok": True, "result": []})

    monkeypatch.setenv("OMNI_LOCAL_VERIFIER_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("OMNI_JEV_MODEL", "gemma4:e2b")
    monkeypatch.setenv("OMNI_VISION_MODEL", "gemma4:e4b")

    state_box = {
        "reading": PowerReading(on_ac=True, battery_pct=95, has_battery=True, raw_status="AC 95%")
    }

    daemon = TelegramRelayDaemon(
        bot_token="TEST_TOKEN",
        allowed_chat_ids={999},
        tasks_path=tmp_path / "tasks.json",
        db_path=tmp_path / "hub.db",
        output_dir=tmp_path / "out",
        transport=httpx.MockTransport(_mock_handler),
    )
    daemon._power_reader = lambda: state_box["reading"]

    # Initial tick at AC 95% -> no transition
    assert await daemon._tick_power_manager(force=True) is None
    assert sent_messages == []

    # Blackout drops battery to 35% -> PAUSED_LOW_BAT + unload Ollama + Telegram push alert
    state_box["reading"] = PowerReading(on_ac=False, battery_pct=35, has_battery=True, raw_status="Battery 35%")
    tr = await daemon._tick_power_manager(force=True)
    assert tr is not None
    assert tr.new_mode == PowerMode.PAUSED_LOW_BAT
    assert tr.recharge_lock is True
    assert len(unload_calls) == 2
    assert all(c["keep_alive"] == 0 for c in unload_calls)
    assert len(sent_messages) == 1
    assert "PAUSED_LOW_BAT" in sent_messages[0]["text"]

    # /status shows recharge_lock and PAUSED_LOW_BAT
    status_reply = await daemon.handle_command(999, "/status")
    assert "PAUSED_LOW_BAT" in status_reply
    assert "recharge_lock" in status_reply

    # AC returns at 50% -> RECHARGING_LOCKED; manual /power resume unlocks back to AC_FULL
    state_box["reading"] = PowerReading(on_ac=True, battery_pct=50, has_battery=True, raw_status="AC 50%")
    tr2 = await daemon._tick_power_manager(force=True)
    assert tr2 is not None
    assert tr2.new_mode == PowerMode.RECHARGING_LOCKED

    resume_reply = await daemon.handle_command(999, "/power resume")
    assert "AC_FULL" in resume_reply
    assert "Знято" in resume_reply
