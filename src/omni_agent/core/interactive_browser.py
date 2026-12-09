"""Interactive Local Browser Hub (Playwright / Chrome CDP) with Human CAPTCHA Pause (Sprint 23).

Runs strictly on the user's local machine (Windows laptop or future 24/7 Mac Mini):
  - Connects to an already-open Chrome window via CDP (``http://127.0.0.1:9222``, launched by
    ``OPEN_OMNI_CHROME.bat``) OR launches a visible persistent Chromium context using
    ``data/chrome_profile`` so cookies & logins (Temu, Zalando, BestSecret, Vinted, AliExpress)
    stay alive with ZERO ``CHROME_PROFILE_LOCKED`` failures.
  - NEVER attempts to solve or bypass CAPTCHAs automatically. When an anti-bot / login gate is
    detected, writes an atomic JSON signal to ``data/captcha_pause.json`` (watched by the
    Telegram bot to ping the user immediately) and waits passively until the human completes the
    challenge in the browser window.
  - Captures ``page.content()`` directly from browser memory once real product DOM appears —
    ZERO manual Ctrl+S page saving required!
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

DEFAULT_CDP_URL = os.environ.get("OMNI_CHROME_CDP_URL", "http://127.0.0.1:9222")
DEFAULT_PAUSE_SIGNAL_PATH = Path("data/captcha_pause.json")

_CHALLENGE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"x5sec|punish\?x5secdata|_____tmd_____", re.I),
    re.compile(r"captcha|verify\s+you\s+are\s+human|are\s+you\s+a\s+human|robot\s+check", re.I),
    re.compile(r"cf-turnstile|challenges\.cloudflare\.com|just\s+a\s+moment\.\.\.", re.I),
    re.compile(r"geo\.captcha-delivery\.com|datadome", re.I),
    re.compile(r"perimeterx|_pxcaptcha|px-captcha", re.I),
    re.compile(r"bui_verify|temu.*verify|security\s+verification", re.I),
    re.compile(r"access\s+denied.*akamai|reference\s+#\d+\.\w+", re.I),
    re.compile(r"please\s+sign\s+in|log\s+in\s+to\s+continue|anmelden\s+um\s+fortzufahren", re.I),
)

_PRODUCT_READY_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r'"@type"\s*:\s*"(?:Product|ItemList)"', re.I),
    re.compile(r"(?:€|eur|zł|pln|\$|usd|₴|грн)\s*\d|\d[\d\s,.]{1,8}\s*(?:€|zł|₴|грн|eur|pln)", re.I),
)


@dataclass
class InteractiveFetchResult:
    status: str  # "OK", "CAPTCHA_TIMEOUT", "PLAYWRIGHT_UNAVAILABLE", "ERROR"
    html: str = ""
    final_url: str = ""
    had_captcha: bool = False
    cookies_persisted: bool = True
    error: str = ""


def detect_interactive_challenge(html_text: str, page_url: str = "") -> Optional[str]:
    """Return a short challenge reason code if the page is currently gated by CAPTCHA or login."""
    if not html_text or len(html_text.strip()) < 80:
        return "EMPTY_OR_LOADING"
    low_url = (page_url or "").lower()
    if any(k in low_url for k in ("/login", "/signin", "/ap/signin", "punish", "captcha", "challenge")):
        return "LOGIN_OR_CAPTCHA_URL"

    # If the page already contains structured product schema + prices, it is NOT blocked
    has_product_ld = bool(_PRODUCT_READY_PATTERNS[0].search(html_text))
    price_hits = len(_PRODUCT_READY_PATTERNS[1].findall(html_text[:80_000]))
    if has_product_ld and price_hits >= 2:
        return None

    head_sample = html_text[:40_000]
    for pat in _CHALLENGE_PATTERNS:
        if pat.search(head_sample) and price_hits < 3:
            return "CAPTCHA_OR_LOGIN_GATE"
    return None


def _write_pause_signal(path: Path, payload: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    except Exception:
        pass


def _clear_pause_signal(path: Path) -> None:
    try:
        if path.exists():
            path.unlink()
    except Exception:
        pass


def wait_for_human_challenge_resolution(
    get_snapshot: Callable[[], tuple[str, str]],
    *,
    channel: str,
    url: str,
    timeout_sec: float = 180.0,
    poll_interval_sec: float = 2.0,
    pause_signal_path: Path = DEFAULT_PAUSE_SIGNAL_PATH,
    on_captcha_pause: Optional[Callable[[dict[str, Any]], None]] = None,
    on_captcha_resolved: Optional[Callable[[dict[str, Any]], None]] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> InteractiveFetchResult:
    """Passively wait until the human solves CAPTCHA/login in their local browser, then capture DOM."""
    html_text, final_url = get_snapshot()
    reason = detect_interactive_challenge(html_text, final_url)
    if reason is None:
        return InteractiveFetchResult(status="OK", html=html_text, final_url=final_url, had_captcha=False)

    started = time.time()
    signal_payload = {
        "status": "WAITING_FOR_HUMAN",
        "channel": channel,
        "url": final_url or url,
        "reason": reason,
        "started_at": started,
        "timeout_sec": timeout_sec,
    }
    _write_pause_signal(pause_signal_path, signal_payload)
    if on_captcha_pause is not None:
        try:
            on_captcha_pause(signal_payload)
        except Exception:
            pass

    try:
        while (time.time() - started) < timeout_sec:
            sleep_fn(poll_interval_sec)
            html_text, final_url = get_snapshot()
            cur_reason = detect_interactive_challenge(html_text, final_url)
            if cur_reason is None:
                resolved_payload = {
                    "status": "RESOLVED",
                    "channel": channel,
                    "url": final_url or url,
                    "elapsed_sec": round(time.time() - started, 1),
                }
                _clear_pause_signal(pause_signal_path)
                if on_captcha_resolved is not None:
                    try:
                        on_captcha_resolved(resolved_payload)
                    except Exception:
                        pass
                return InteractiveFetchResult(
                    status="OK",
                    html=html_text,
                    final_url=final_url,
                    had_captcha=True,
                )
    finally:
        _clear_pause_signal(pause_signal_path)

    return InteractiveFetchResult(
        status="CAPTCHA_TIMEOUT",
        html=html_text,
        final_url=final_url,
        had_captcha=True,
        error=f"Timed out after {int(timeout_sec)}s waiting for manual {reason} on {channel}",
    )


def fetch_page_interactive(
    url: str,
    *,
    channel: str,
    profile_dir: Optional[str | Path] = None,
    cdp_url: Optional[str] = None,
    timeout_sec: float = 180.0,
    hydrate_wait_sec: float = 3.5,
    pause_signal_path: Path = DEFAULT_PAUSE_SIGNAL_PATH,
    on_captcha_pause: Optional[Callable[[dict[str, Any]], None]] = None,
    on_captcha_resolved: Optional[Callable[[dict[str, Any]], None]] = None,
) -> InteractiveFetchResult:
    """Fetch a live page via local Chrome CDP or visible Playwright persistent context.

    Never solves CAPTCHAs; pauses and lets the user solve in Chrome while preserving cookies,
    then captures full DOM directly in memory without manual Ctrl+S saving.
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return InteractiveFetchResult(
            status="PLAYWRIGHT_UNAVAILABLE",
            error="Playwright is not installed. Run: uv sync --extra chrome && uv run playwright install chromium",
        )

    eff_cdp = (cdp_url or os.environ.get("OMNI_CHROME_CDP_URL") or DEFAULT_CDP_URL).strip()
    eff_profile = Path(profile_dir or os.environ.get("OMNI_CHROME_PROFILE") or "data/chrome_profile")

    try:
        with sync_playwright() as p:
            browser = None
            context = None
            own_context = False

            # 1. Prefer attaching to user's already-open Chrome Hub (zero profile-lock conflict!)
            if eff_cdp:
                try:
                    browser = p.chromium.connect_over_cdp(eff_cdp, timeout=4000)
                    context = browser.contexts[0] if browser.contexts else browser.new_context()
                except Exception:
                    browser = None
                    context = None

            # 2. Fallback: launch visible persistent Chromium window with user profile
            if context is None:
                eff_profile.mkdir(parents=True, exist_ok=True)
                context = p.chromium.launch_persistent_context(
                    user_data_dir=str(eff_profile),
                    headless=False,
                    viewport={"width": 1366, "height": 900},
                )
                own_context = True

            page = context.new_page()
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=35000)
                time.sleep(max(0.5, hydrate_wait_sec))
                # Gentle scroll to trigger lazy-loaded product cards
                try:
                    page.evaluate("window.scrollBy(0, Math.min(900, document.body.scrollHeight * 0.35))")
                    time.sleep(0.8)
                except Exception:
                    pass

                def _snap() -> tuple[str, str]:
                    try:
                        return page.content() or "", page.url or url
                    except Exception:
                        return "", url

                return wait_for_human_challenge_resolution(
                    _snap,
                    channel=channel,
                    url=url,
                    timeout_sec=timeout_sec,
                    pause_signal_path=pause_signal_path,
                    on_captcha_pause=on_captcha_pause,
                    on_captcha_resolved=on_captcha_resolved,
                )
            finally:
                try:
                    page.close()
                except Exception:
                    pass
                if own_context and context is not None:
                    try:
                        context.close()
                    except Exception:
                        pass
                elif browser is not None:
                    try:
                        browser.close()
                    except Exception:
                        pass
    except Exception as exc:
        return InteractiveFetchResult(status="ERROR", error=str(exc))


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="OMNI Interactive Browser Hub (CDP / Playwright)")
    ap.add_argument("--url", required=True)
    ap.add_argument("--channel", required=True)
    ap.add_argument("--profile", default=os.environ.get("OMNI_CHROME_PROFILE", "data/chrome_profile"))
    ap.add_argument("--cdp-url", default=os.environ.get("OMNI_CHROME_CDP_URL", DEFAULT_CDP_URL))
    ap.add_argument("--timeout", type=float, default=180.0)
    ap.add_argument("--pause-signal", default=str(DEFAULT_PAUSE_SIGNAL_PATH))
    ap.add_argument("--out-html", default="")
    args = ap.parse_args(argv)

    res = fetch_page_interactive(
        args.url,
        channel=args.channel,
        profile_dir=args.profile,
        cdp_url=args.cdp_url,
        timeout_sec=args.timeout,
        pause_signal_path=Path(args.pause_signal),
    )
    if args.out_html and res.html:
        Path(args.out_html).write_text(res.html, encoding="utf-8")
    meta = {
        "status": res.status,
        "final_url": res.final_url,
        "had_captcha": res.had_captcha,
        "html_len": len(res.html),
        "error": res.error,
    }
    print(json.dumps(meta, ensure_ascii=False))
    return 0 if res.status == "OK" else 2


if __name__ == "__main__":
    raise SystemExit(main())
