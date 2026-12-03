from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

OMNI_HUB_URLS: list[tuple[str, str]] = [
    ("AliExpress", "https://www.aliexpress.com/"),
    ("Rozetka", "https://rozetka.com.ua/"),
    ("Prom.ua", "https://prom.ua/"),
    ("Amazon DE", "https://www.amazon.de/"),
    ("OLX", "https://www.olx.ua/"),
    ("Hotline", "https://hotline.ua/"),
]

_CHROME_LOCK_FILES = (
    "SingletonLock",
    "SingletonSocket",
    "SingletonCookie",
    "lockfile",
)

_COOKIE_DB_RELPATHS = (
    Path("Default") / "Network" / "Cookies",
    Path("Default") / "Cookies",
)


def is_chrome_profile_locked(profile_dir: str | Path) -> bool:
    """Return True if Chrome lock markers exist inside profile_dir."""
    p = Path(profile_dir).expanduser()
    if not p.is_dir():
        return False
    for name in _CHROME_LOCK_FILES:
        candidate = p / name
        if candidate.exists() or candidate.is_symlink():
            return True
    return False


def inspect_chrome_profile(profile_dir: str | Path) -> dict[str, Any]:
    """
    Inspect a Chrome user-data-dir safely without reading any cookie contents.

    Only checks directory existence, Chrome lock files, and cookies DB existence/mtime.
    """
    p = Path(profile_dir).expanduser()
    exists = p.is_dir()
    if not exists:
        return {
            "profile_dir": str(p),
            "exists": False,
            "locked": False,
            "has_cookies": False,
            "last_updated_utc": None,
            "status_uk": "⚪ Профіль ще не створено (запусти OPEN_OMNI_CHROME.bat)",
        }

    locked = is_chrome_profile_locked(p)
    cookie_mtimes: list[float] = []
    for rel in _COOKIE_DB_RELPATHS:
        db_path = p / rel
        if db_path.is_file():
            try:
                cookie_mtimes.append(db_path.stat().st_mtime)
            except OSError:
                pass

    has_cookies = bool(cookie_mtimes)
    last_updated_utc: str | None = None
    if cookie_mtimes:
        latest_mtime = max(cookie_mtimes)
        last_updated_utc = dt.datetime.fromtimestamp(latest_mtime, tz=dt.timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )

    if locked:
        status_uk = "⚠️ Профіль відкрито у вікні Chrome — закрий вікно перед скануванням"
    elif has_cookies:
        status_uk = "🟢 Профіль активний (готовий)"
    else:
        status_uk = "🟡 Профіль створено, але cookies ще немає (запусти OPEN_OMNI_CHROME.bat і залогінься)"

    return {
        "profile_dir": str(p),
        "exists": True,
        "locked": locked,
        "has_cookies": has_cookies,
        "last_updated_utc": last_updated_utc,
        "status_uk": status_uk,
    }
