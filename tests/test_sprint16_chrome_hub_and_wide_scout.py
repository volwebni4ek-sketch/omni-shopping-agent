from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from omni_agent.core.chrome_hub import OMNI_HUB_URLS, inspect_chrome_profile, is_chrome_profile_locked

REPO_ROOT = Path(__file__).resolve().parent.parent
RELAY_SCRIPT_PATH = REPO_ROOT / "local_relay" / "omni_residential_harvester.py"
OPEN_CHROME_BAT_PATH = REPO_ROOT / "local_relay" / "OPEN_OMNI_CHROME.bat"


def _load_relay_module():
    spec = importlib.util.spec_from_file_location("omni_residential_harvester", RELAY_SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["omni_residential_harvester"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_omni_hub_urls_definition() -> None:
    expected = [
        ("AliExpress", "https://www.aliexpress.com/"),
        ("Rozetka", "https://rozetka.com.ua/"),
        ("Prom.ua", "https://prom.ua/"),
        ("Amazon DE", "https://www.amazon.de/"),
        ("OLX", "https://www.olx.ua/"),
        ("Hotline", "https://hotline.ua/"),
    ]
    assert OMNI_HUB_URLS == expected


def test_inspect_chrome_profile_missing_ready_locked_and_no_secret_reads(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Missing directory
    missing_dir = tmp_path / "missing_profile"
    res_missing = inspect_chrome_profile(missing_dir)
    assert res_missing["exists"] is False
    assert res_missing["locked"] is False
    assert res_missing["has_cookies"] is False
    assert res_missing["last_updated_utc"] is None
    assert "не створено" in res_missing["status_uk"]
    assert "OPEN_OMNI_CHROME.bat" in res_missing["status_uk"]

    # 2. Empty existing profile (no cookies yet, not locked)
    empty_dir = tmp_path / "empty_profile"
    empty_dir.mkdir()
    res_empty = inspect_chrome_profile(empty_dir)
    assert res_empty["exists"] is True
    assert res_empty["locked"] is False
    assert res_empty["has_cookies"] is False
    assert res_empty["last_updated_utc"] is None
    assert "🟡" in res_empty["status_uk"]

    # 3. Ready profile with Default/Network/Cookies (never reads secret cookie bytes)
    ready_dir = tmp_path / "ready_profile"
    cookies_db = ready_dir / "Default" / "Network" / "Cookies"
    cookies_db.parent.mkdir(parents=True)
    secret_payload = b"SUPER_SECRET_SESSION_COOKIE_VALUE_DO_NOT_READ"
    cookies_db.write_bytes(secret_payload)
    fixed_ts = 1796299200.0  # 2026-12-03T12:00:00Z
    os.utime(cookies_db, (fixed_ts, fixed_ts))

    def _forbid_read(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("inspect_chrome_profile must NEVER open/read Cookies file!")

    monkeypatch.setattr(Path, "read_bytes", _forbid_read)
    monkeypatch.setattr(Path, "read_text", _forbid_read)

    res_ready = inspect_chrome_profile(ready_dir)
    assert res_ready["exists"] is True
    assert res_ready["locked"] is False
    assert res_ready["has_cookies"] is True
    expected_iso = dt.datetime.fromtimestamp(fixed_ts, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert res_ready["last_updated_utc"] == expected_iso
    assert "активний" in res_ready["status_uk"]
    assert "🟢" in res_ready["status_uk"]

    captured = capsys.readouterr()
    assert "SUPER_SECRET_SESSION_COOKIE_VALUE_DO_NOT_READ" not in (captured.out + captured.err)

    # 4. Legacy Default/Cookies location
    legacy_dir = tmp_path / "legacy_profile"
    legacy_cookies = legacy_dir / "Default" / "Cookies"
    legacy_cookies.parent.mkdir(parents=True)
    legacy_cookies.write_bytes(b"sqlite")
    res_legacy = inspect_chrome_profile(legacy_dir)
    assert res_legacy["has_cookies"] is True
    assert res_legacy["last_updated_utc"] is not None

    # 5. Locked profile across all Chrome lock marker files (including broken SingletonLock symlink)
    for lock_name in ("SingletonLock", "SingletonSocket", "SingletonCookie", "lockfile"):
        lock_dir = tmp_path / f"locked_{lock_name}"
        (lock_dir / "Default" / "Network").mkdir(parents=True)
        (lock_dir / "Default" / "Network" / "Cookies").write_bytes(b"sqlite")
        lock_path = lock_dir / lock_name
        if lock_name == "SingletonLock":
            lock_path.symlink_to("workstation-99999")
        else:
            lock_path.write_text("locked", encoding="utf-8")

        assert is_chrome_profile_locked(lock_dir) is True
        res_locked = inspect_chrome_profile(lock_dir)
        assert res_locked["exists"] is True
        assert res_locked["locked"] is True
        assert res_locked["has_cookies"] is True
        assert "закрий вікно" in res_locked["status_uk"]


def test_open_omni_chrome_bat_exists_crlf_and_urls() -> None:
    assert OPEN_CHROME_BAT_PATH.is_file()
    raw = OPEN_CHROME_BAT_PATH.read_bytes()
    assert b"\r\n" in raw, "OPEN_OMNI_CHROME.bat must use Windows CRLF line endings"
    assert b"\n" not in raw.replace(b"\r\n", b""), "OPEN_OMNI_CHROME.bat must not contain bare LF line endings"

    text = raw.decode("utf-8")
    assert "%ProgramFiles%" in text
    assert "%ProgramFiles(x86)%" in text
    assert "%LocalAppData%" in text
    assert "%~dp0.." in text
    assert r"data\chrome_profile" in text
    assert '--user-data-dir="%PROFILE_DIR%"' in text
    assert "Залогінься на потрібних площадках, вистав Україну/валюту, а потім ОБОВ'ЯЗКОВО ЗАКРИЙ це вікно Chrome перед запуском бота" in text
    for _name, url in OMNI_HUB_URLS:
        assert url in text


def test_wide_scout_selects_one_broad_query_per_channel_and_caps_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    relay = _load_relay_module()
    calls: list[tuple[str, str, int]] = []

    def _make_stub(ch_name: str):
        def _stub(
            task: dict[str, Any],
            query: str,
            _use_chrome: bool,
            _chrome_path: Any,
            _timeout: float,
            max_pages: int = 1,
            _page_delay_sec: Any = None,
        ):
            calls.append((ch_name, query, max_pages))
            return [], []

        return _stub

    stub_harvesters = {
        ch: _make_stub(ch)
        for ch in ("rozetka", "prom", "aliexpress", "amazon_de", "olx", "hotline", "idealo_de", "ceneo_pl")
    }
    monkeypatch.setattr(relay, "CHANNEL_HARVESTERS", stub_harvesters)

    task = {
        "task_id": "T-WIDE-1",
        "raw_query": "Захисне скло Google Pixel 10 Pro (6.3\" НЕ XL, ультразвук): Spigen EZ Fit / Ringke / Nillkin",
        "canonical_mpns": ["AGL08442", "Nillkin"],
        "queries_i18n": {
            "uk": "захисне скло Google Pixel 10 Pro",
            "en": "Google Pixel 10 Pro tempered glass ultrasonic",
            "de": "Google Pixel 10 Pro Panzerglas",
            "pl": "szklo hartowane Google Pixel 10 Pro",
        },
        "search_queries": ["q1", "q2", "q3", "q4", "q5"],
        "channel_queries": {
            "rozetka": ["rz1", "rz2", "rz3", "rz4", "rz5", "rz6"],
            "prom": ["pr1", "pr2", "pr3", "pr4", "pr5"],
            "aliexpress": ["al1", "al2", "al3", "al4", "al5"],
            "amazon_de": ["am1", "am2", "am3", "am4"],
        },
        "max_pages": 4,
        "channels": ["rozetka", "prom", "aliexpress", "amazon_de", "ceneo_pl"],
    }

    res = relay.run_task_harvest(task, max_pages=5, page_delay_sec=0, wide_scout=True)
    assert res["wide_scout"] is True
    assert res["pages_requested"] == 1
    assert len(calls) == 5

    by_ch = {ch: (q, mp) for ch, q, mp in calls}
    assert by_ch["rozetka"] == ("захисне скло Google Pixel 10 Pro", 1)
    assert by_ch["prom"] == ("захисне скло Google Pixel 10 Pro", 1)
    assert by_ch["aliexpress"] == ("Google Pixel 10 Pro tempered glass ultrasonic", 1)
    assert by_ch["amazon_de"] == ("Google Pixel 10 Pro Panzerglas", 1)
    assert by_ch["ceneo_pl"] == ("szklo hartowane Google Pixel 10 Pro", 1)
    for ch in task["channels"]:
        assert res["channel_summary"][ch]["pages_requested"] == 1

    # Fallback without queries_i18n: still 1 query per channel (simplified raw_query / first query), never all 5-7
    calls.clear()
    task_no_i18n = {
        "task_id": "T-WIDE-FALLBACK",
        "raw_query": "Зарядний пристрій GaN 100W (PD 3.1, компактний): Anker / Ugreen / Baseus",
        "channel_queries": {
            "prom": ["Anker 100W", "Ugreen 100W", "Baseus 100W", "Cuktech 100W", "Toocki 100W"],
            "aliexpress": ["Ugreen Nexode 100W GaN", "Anker Prime 100W", "Baseus 100W GaN"],
        },
        "channels": ["prom", "aliexpress"],
    }
    relay.run_task_harvest(task_no_i18n, max_pages=3, page_delay_sec=0, wide_scout=True)
    assert len(calls) == 2
    by_ch_fb = {ch: (q, mp) for ch, q, mp in calls}
    assert by_ch_fb["prom"] == ("Зарядний пристрій GaN 100W", 1)
    assert by_ch_fb["aliexpress"] == ("Ugreen Nexode 100W GaN", 1)

    # Normal wide_scout=False preserves multi-query expansion
    calls.clear()
    relay.run_task_harvest(task_no_i18n, max_pages=2, page_delay_sec=0, wide_scout=False)
    assert len(calls) == 8


def test_cli_wide_scout_and_chrome_profile_lock_detection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    relay = _load_relay_module()

    # 1. CLI --wide-scout flag parsing
    default_args = relay.parse_cli_args([])
    assert default_args.wide_scout is False

    ws_args = relay.parse_cli_args(["--wide-scout", "--pages", "5"])
    assert ws_args.wide_scout is True
    assert ws_args.pages == 1

    # 2. _is_chrome_profile_locked & _dump_dom_with_chrome lock guard
    unlocked_dir = tmp_path / "unlocked_prof"
    unlocked_dir.mkdir()
    assert relay._is_chrome_profile_locked(unlocked_dir) is False

    locked_dir = tmp_path / "locked_prof"
    locked_dir.mkdir()
    (locked_dir / "SingletonLock").write_text("12345", encoding="utf-8")
    assert relay._is_chrome_profile_locked(locked_dir) is True

    subprocess_calls: list[Any] = []
    monkeypatch.setattr(relay.subprocess, "run", lambda *a, **kw: subprocess_calls.append((a, kw)))
    out_dom = relay._dump_dom_with_chrome("/usr/bin/google-chrome", "https://www.aliexpress.com/", user_data_dir=str(locked_dir))
    assert out_dom == ""
    assert subprocess_calls == []
    err_out = capsys.readouterr().err
    assert "[chrome-lock]" in err_out

    # 3. _resolve_chrome_profile_dir refuses locked profile
    monkeypatch.setattr(relay, "_ACTIVE_CHROME_PROFILE", str(locked_dir))
    assert relay._resolve_chrome_profile_dir() is None
    assert "[chrome-lock]" in capsys.readouterr().err

    # 4. End-to-end main() with --wide-scout and locked --chrome-profile
    tasks_file = tmp_path / "tasks.json"
    tasks_file.write_text(
        json.dumps(
            {
                "tasks": [
                    {
                        "task_id": "T-MAIN-WS",
                        "raw_query": "Mini PC",
                        "queries_i18n": {"uk": "міні ПК"},
                        "channel_queries": {"prom": ["q1", "q2", "q3", "q4", "q5"]},
                        "channels": ["prom"],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    out_dir = tmp_path / "out"
    saved_dir = tmp_path / "saved"
    saved_dir.mkdir()

    seen_urls: list[str] = []
    monkeypatch.setattr(relay, "_get_apify_token", lambda: "")
    monkeypatch.setattr(relay, "_find_chrome_path", lambda: "/usr/bin/google-chrome")
    monkeypatch.setattr(relay.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        relay,
        "http_get",
        lambda url, **_kw: (
            seen_urls.append(url) or 200,
            '<html><body><div data-qaid="product_block"><a data-qaid="product_link" href="/ua/p123-pc.html"><span data-qaid="product_name">Mini PC Pro</span></a><span data-qaid="product_price">9900 ₴</span></div></body></html>',
            url,
        ),
    )

    rc = relay.main(
        [
            "--tasks",
            str(tasks_file),
            "--output-dir",
            str(out_dir),
            "--saved-dir",
            str(saved_dir),
            "--chrome",
            "--chrome-profile",
            str(locked_dir),
            "--wide-scout",
            "--pages",
            "5",
        ]
    )
    assert rc == 0
    assert subprocess_calls == []
    assert len(seen_urls) == 1
    assert "page=" not in seen_urls[0]

    captured = capsys.readouterr()
    assert "[chrome-lock]" in (captured.out + captured.err)

    bundle = json.loads((out_dir / "latest_relay_result.json").read_text(encoding="utf-8"))
    assert bundle["wide_scout"] is True
    assert bundle["tasks"][0]["wide_scout"] is True
    assert bundle["tasks"][0]["pages_requested"] == 1
