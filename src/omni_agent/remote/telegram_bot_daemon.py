from __future__ import annotations

import asyncio
import hashlib
import html as html_lib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import httpx

from omni_agent.remote.inbox_sync import (
    append_inbox_report,
    build_task_diagnostic_snapshot,
    push_inbox_to_git_branch,
)
from omni_agent.remote.task_refiner import (
    compile_new_task_from_prompt,
    compile_task_from_interview,
    format_interview_html,
    format_passport_preview_html,
    generate_clarifying_interview,
    refine_task_from_instructions,
)

RESTART_EXIT_CODE = 42

MAIN_MENU_KEYBOARD: dict[str, Any] = {
    "keyboard": [
        [{"text": "🛍 Мої товари"}, {"text": "🔍 Оновити всі ціни"}],
        [{"text": "➕ Додати товар"}, {"text": "📊 Стан"}],
        [{"text": "⚙️ Оновити бота"}, {"text": "⏹ Зупинити"}],
    ],
    "resize_keyboard": True,
    "is_persistent": True,
}

BUTTON_TO_CMD: dict[str, str] = {
    # Current friendly labels
    "🛍 мої товари": "/tasks",
    "🔍 оновити всі ціни": "/harvest",
    "➕ додати товар": "/add_prompt",
    "📊 стан": "/status",
    "⚙️ оновити бота": "/update",
    "⏹ зупинити": "/stop",
    # Backward-compatible legacy labels
    "📋 задачі": "/tasks",
    "🚀 харвест всіх": "/harvest",
    "📡 статус": "/status",
    "➕ додати задачу": "/add_prompt",
    "🔄 оновити бота": "/update",
    "🛑 стоп": "/stop",
}

CHANNEL_LABELS: dict[str, str] = {
    "rozetka": "Rozetka 🇺🇦",
    "prom": "Prom.ua 🇺🇦",
    "hotline": "Hotline 🇺🇦",
    "olx": "OLX 🇺🇦",
    "aliexpress": "AliExpress 🇨🇳",
    "temu": "Temu 🟠",
    "amazon_de": "Amazon DE 🇩🇪",
    "idealo_de": "Idealo DE 🇩🇪",
    "ceneo_pl": "Ceneo PL 🇵🇱",
    "zalando_de": "Zalando DE 🇩🇪",
    "zalando_pl": "Zalando PL 🇵🇱",
    "zalando_lounge": "Zalando Lounge 🇩🇪",
    "modivo_pl": "Modivo PL 🇵🇱",
    "eobuwie_pl": "Eobuwie PL 🇵🇱",
    "bergfreunde_de": "Bergfreunde DE 🇩🇪",
    "bergzeit_de": "Bergzeit DE 🇩🇪",
    "answear_pl": "Answear PL 🇵🇱",
    "bestsecret": "BestSecret 🇪🇺",
    "aboutyou_de": "AboutYou DE 🇩🇪",
    "asos": "ASOS 🇪🇺",
    "yoox": "YOOX 🇮🇹",
    "vinted_pl": "Vinted PL (NWT) 🇵🇱",
    "allegro": "Allegro 🇵🇱",
    "ebay": "eBay 🌍",
    "telegram_promo": "Telegram 🇺🇦",
}

CONDITION_LABELS: dict[str, str] = {
    "brand_new": "",
    "open_box": "відкрита коробка",
    "refurbished": "відновлений",
    "used_like_new": "б/в як новий",
    "used_good": "б/в",
    "parts_only": "на запчастини",
}

MEDALS = {1: "🥇 ", 2: "🥈 ", 3: "🥉 "}


def _esc(val: Any) -> str:
    return html_lib.escape(str(val or ""), quote=True)


def _fmt_uah(amount: float | int) -> str:
    return f"{round(float(amount)):,} ₴".replace(",", " ")


def _extract_last_error_line(output: str) -> str:
    lines = [ln.strip() for ln in (output or "").splitlines() if ln.strip()]
    if not lines:
        return ""
    for ln in reversed(lines):
        low = ln.lower()
        if any(k in low for k in ("error", "exception", "traceback", "failed", "errno", "unicod")):
            return ln[:220]
    return lines[-1][:220]


def _diagnose_harvest_error(rc: int, output: str, stopped_by_user: bool = False) -> tuple[str, str]:
    if stopped_by_user:
        return "⏹ Пошук цін зупинено за вашою командою.", ""
    text = output or ""
    low = text.lower()
    detail = _extract_last_error_line(text)

    if "tasks file not found" in low or "no tasks found" in low:
        return "📭 У списку поки немає товарів для пошуку. Натисніть «➕ Додати товар».", ""
    if "unicodeencodeerror" in low or "charmap" in low:
        return "⚠️ Сталася помилка кодування тексту на ПК. Спробуйте ще раз або оновіть бота.", detail
    if any(k in low for k in ("getaddrinfo", "nameresolutionerror", "connectionerror", "timed out", "timeout")):
        return "🌐 Не вдалося звʼязатися з магазинами (проблема з інтернетом або сайт не відповів). Спробуйте трохи пізніше.", detail
    if "modulenotfounderror" in low or "no module named" in low:
        return "🧩 На домашньому ПК бракує потрібного компонента Python.", detail
    return f"😕 Не вдалося завершити пошук цін (код {rc}).", detail


class TelegramRelayDaemon:
    """
    Zero-port-forwarding Telegram Bot pull-daemon for remote residential shopping.
    Features friendly Ukrainian UI, persistent reply-keyboard navigation, inline product
    cards with model hero photos & clickable links, HITL decision buttons, and `/update` self-restart.
    """

    def __init__(
        self,
        *,
        bot_token: str = "",
        allowed_chat_ids: Optional[set[int]] = None,
        tasks_path: str | Path = "local_relay/relay_tasks.json",
        harvester_script: str | Path = "local_relay/omni_residential_harvester.py",
        output_dir: str | Path = "local_relay/output",
        db_path: str | Path = "data/shopping_hub.db",
        use_chrome: bool = True,
        run_ingest: bool = True,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self.bot_token = (bot_token or os.environ.get("OMNI_TG_BOT_TOKEN", "")).strip()
        if allowed_chat_ids is not None:
            self.allowed_chat_ids = set(allowed_chat_ids)
        else:
            raw_ids = os.environ.get("OMNI_TG_ALLOWED_CHAT_IDS", "").strip()
            self.allowed_chat_ids = {
                int(x.strip()) for x in raw_ids.split(",") if x.strip().lstrip("-").isdigit()
            }
        self.tasks_path = Path(tasks_path)
        self.harvester_script = Path(harvester_script)
        self.output_dir = Path(output_dir)
        self.db_path = Path(db_path)
        self.use_chrome = use_chrome
        self.run_ingest = run_ingest
        self.transport = transport

        self._offset_file = self.db_path.parent / "tg_offset.txt"
        self._offset: int = self._load_offset()
        self._active_proc: Optional[subprocess.Popen[str]] = None
        self._harvest_task: Optional[asyncio.Task[None]] = None
        self._stop_requested: bool = False
        self._last_run_summary: str = "Ще не запускався"
        self._restart_requested: bool = False
        self._awaiting_add_chats: set[int] = set()
        self._add_interview_sessions: dict[int, dict[str, Any]] = {}
        self._awaiting_refine_chats: dict[int, str] = {}
        self._awaiting_report_chats: dict[int, str] = {}
        self._awaiting_manual_buy_chats: dict[int, str] = {}
        self._pending_quick_add: dict[int, str] = {}
        self._last_bg_tick_ts: float = 0.0
        self._last_power_poll_ts: float = 0.0
        self._power_reader: Any = None
        self._last_harvester_log_tail: list[str] = []
        self._sniper_sessions: dict[int, dict[str, Any]] = {}
        self._harvest_queue: list[dict[str, Any]] = []
        self._current_harvest_label: str = ""

    def _load_offset(self) -> int:
        try:
            if self._offset_file.exists():
                val = int(self._offset_file.read_text(encoding="utf-8").strip())
                return max(0, val)
        except Exception:
            pass
        return 0

    def _save_offset(self) -> None:
        try:
            self._offset_file.parent.mkdir(parents=True, exist_ok=True)
            self._offset_file.write_text(str(self._offset), encoding="utf-8")
        except Exception:
            pass

    async def _ack_offset(self) -> None:
        """Confirm current offset to Telegram servers so updates are never replayed after restart."""
        if not self.bot_token or self._offset <= 0:
            return
        self._save_offset()
        try:
            async with httpx.AsyncClient(timeout=10.0, transport=self.transport) as client:
                await client.get(
                    f"{self.api_base}/getUpdates",
                    params={"offset": self._offset, "timeout": 0},
                )
        except Exception:
            pass

    @property
    def api_base(self) -> str:
        return f"https://api.telegram.org/bot{self.bot_token}"

    def is_authorized(self, chat_id: int) -> bool:
        return bool(self.allowed_chat_ids) and chat_id in self.allowed_chat_ids

    @staticmethod
    def _strip_html_tags(text: str) -> str:
        plain = re.sub(r"<[^>]+>", "", text or "")
        return (
            plain.replace("&amp;", "&")
            .replace("&lt;", "<")
            .replace("&gt;", ">")
            .replace("&quot;", '"')
        )

    @staticmethod
    def _split_telegram_html(text: str, limit: int = 3850) -> list[str]:
        """Split long Telegram HTML messages strictly on paragraph/card boundaries so tags never break."""
        if not text:
            return []
        if len(text) <= limit:
            return [text]

        # Split into top-level blocks separated by blank lines (never cutting inside <blockquote>...</blockquote>)
        blocks: list[str] = []
        buf: list[str] = []
        in_quote = False
        for line in text.splitlines():
            low = line.lower()
            if "<blockquote" in low:
                in_quote = True
            if not line.strip() and not in_quote:
                if buf:
                    blocks.append("\n".join(buf))
                    buf = []
                continue
            buf.append(line)
            if "</blockquote>" in low:
                in_quote = False
        if buf:
            blocks.append("\n".join(buf))

        chunks: list[str] = []
        cur = ""
        for blk in blocks:
            candidate = f"{cur}\n\n{blk}" if cur else blk
            if len(candidate) <= limit:
                cur = candidate
            else:
                if cur:
                    chunks.append(cur)
                if len(blk) <= limit:
                    cur = blk
                else:
                    # Single block > limit: fall back to safe plain-text split on lines
                    plain_blk = TelegramRelayDaemon._strip_html_tags(blk)
                    for i in range(0, len(plain_blk), limit):
                        chunks.append(plain_blk[i : i + limit])
                    cur = ""
        if cur:
            chunks.append(cur)
        return chunks or [text[:limit]]

    def _log_telegram_error(self, endpoint: str, status_code: int, body: str) -> None:
        try:
            msg = f"{datetime.now(timezone.utc).isoformat()} [{endpoint}] HTTP {status_code}: {body[:260]}"
            self._last_telegram_error = msg
            log_path = Path(self.db_path).parent / "logs" / "telegram_errors.log"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(msg + "\n")
        except Exception:
            pass

    async def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        parse_mode: Optional[str] = None,
        reply_markup: Optional[dict[str, Any]] = None,
    ) -> None:
        if not self.bot_token or not text:
            return
        chunks = (
            self._split_telegram_html(text, limit=3850)
            if (parse_mode or "").upper() == "HTML"
            else [text[i : i + 3900] for i in range(0, len(text), 3900)]
        )
        async with httpx.AsyncClient(timeout=15.0, transport=self.transport) as client:
            for idx, chunk in enumerate(chunks):
                is_last = idx == len(chunks) - 1
                payload: dict[str, Any] = {
                    "chat_id": chat_id,
                    "text": chunk,
                    "disable_web_page_preview": True,
                }
                if parse_mode:
                    payload["parse_mode"] = parse_mode
                if is_last and reply_markup is not None:
                    payload["reply_markup"] = reply_markup
                resp = await client.post(f"{self.api_base}/sendMessage", json=payload)
                ok_flag = True
                if resp.status_code >= 400:
                    ok_flag = False
                else:
                    try:
                        rj = resp.json()
                        if isinstance(rj, dict) and rj.get("ok") is False:
                            ok_flag = False
                    except Exception:
                        pass
                if not ok_flag:
                    self._log_telegram_error("sendMessage", resp.status_code, resp.text or "")
                    if parse_mode:
                        # Retry as clean plain text so message is never silently dropped
                        fallback_payload: dict[str, Any] = {
                            "chat_id": chat_id,
                            "text": self._strip_html_tags(chunk)[:3950],
                            "disable_web_page_preview": True,
                        }
                        if is_last and reply_markup is not None:
                            fallback_payload["reply_markup"] = reply_markup
                        await client.post(f"{self.api_base}/sendMessage", json=fallback_payload)

    async def send_status_message(
        self,
        chat_id: int,
        text: str,
        *,
        parse_mode: Optional[str] = "HTML",
        reply_markup: Optional[dict[str, Any]] = None,
    ) -> Optional[int]:
        if not self.bot_token or not text:
            return None
        safe_text = (
            self._split_telegram_html(text, limit=3850)[0]
            if (parse_mode or "").upper() == "HTML"
            else text[:3950]
        )
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": safe_text,
            "disable_web_page_preview": True,
        }
        if parse_mode:
            payload["parse_mode"] = parse_mode
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        try:
            async with httpx.AsyncClient(timeout=15.0, transport=self.transport) as client:
                resp = await client.post(f"{self.api_base}/sendMessage", json=payload)
                data = resp.json()
                if resp.status_code >= 400 or (isinstance(data, dict) and data.get("ok") is False):
                    self._log_telegram_error("sendStatus", resp.status_code, resp.text or "")
                res = data.get("result") if isinstance(data, dict) else None
                mid = res.get("message_id") if isinstance(res, dict) else None
                return int(mid) if mid is not None else None
        except Exception:
            return None

    async def edit_message_text(
        self,
        chat_id: int,
        message_id: Optional[int],
        text: str,
        *,
        parse_mode: Optional[str] = "HTML",
        reply_markup: Optional[dict[str, Any]] = None,
    ) -> None:
        if not self.bot_token or not message_id or not text:
            return
        safe_text = (
            self._split_telegram_html(text, limit=3850)[0]
            if (parse_mode or "").upper() == "HTML"
            else text[:3950]
        )
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": int(message_id),
            "text": safe_text,
            "disable_web_page_preview": True,
        }
        if parse_mode:
            payload["parse_mode"] = parse_mode
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        try:
            async with httpx.AsyncClient(timeout=10.0, transport=self.transport) as client:
                resp = await client.post(f"{self.api_base}/editMessageText", json=payload)
                if resp.status_code >= 400:
                    self._log_telegram_error("editMessageText", resp.status_code, resp.text or "")
        except Exception:
            pass

    async def answer_callback(self, callback_id: str, text: str = "") -> None:
        if not self.bot_token or not callback_id:
            return
        try:
            async with httpx.AsyncClient(timeout=10.0, transport=self.transport) as client:
                await client.post(
                    f"{self.api_base}/answerCallbackQuery",
                    json={"callback_query_id": callback_id, "text": text[:180]},
                )
        except Exception:
            pass

    async def send_photo(
        self,
        chat_id: int,
        photo_url: str,
        caption: str = "",
        *,
        parse_mode: Optional[str] = "HTML",
        reply_markup: Optional[dict[str, Any]] = None,
    ) -> bool:
        if not self.bot_token or not photo_url:
            return False
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "photo": photo_url,
            "caption": caption[:1000],
        }
        if parse_mode:
            payload["parse_mode"] = parse_mode
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        try:
            async with httpx.AsyncClient(timeout=20.0, transport=self.transport) as client:
                resp = await client.post(f"{self.api_base}/sendPhoto", json=payload)
                if resp.status_code == 200 and resp.json().get("ok"):
                    return True
        except Exception:
            pass
        return False

    async def send_document(self, chat_id: int, file_path: Path, caption: str = "") -> None:
        if not self.bot_token or not file_path.exists():
            return
        async with httpx.AsyncClient(timeout=30.0, transport=self.transport) as client:
            with file_path.open("rb") as fh:
                await client.post(
                    f"{self.api_base}/sendDocument",
                    data={"chat_id": str(chat_id), "caption": caption[:900]},
                    files={"document": (file_path.name, fh, "text/html")},
                )

    def _load_archived_task_ids(self) -> set[str]:
        archived_ids: set[str] = set()
        archive_path = self.tasks_path.parent / "archived_tasks.json"
        if archive_path.exists():
            try:
                payload = json.loads(archive_path.read_text(encoding="utf-8"))
                for entry in payload.get("archived_tasks") or []:
                    tid = str(entry.get("task_id") or "").strip()
                    if tid:
                        archived_ids.add(tid)
            except Exception:
                pass
        return archived_ids

    def _load_tasks_manifest(self, *, include_archived: bool = False) -> dict[str, Any]:
        if not self.tasks_path.exists():
            return {"manifest_version": "1.0", "tasks": []}
        data = json.loads(self.tasks_path.read_text(encoding="utf-8"))
        if not include_archived:
            archived_ids = self._load_archived_task_ids()
            if archived_ids and isinstance(data.get("tasks"), list):
                data["tasks"] = [
                    t for t in data["tasks"] if str(t.get("task_id") or "").strip() not in archived_ids
                ]
        return data

    def _save_tasks_manifest(self, data: dict[str, Any]) -> None:
        self.tasks_path.parent.mkdir(parents=True, exist_ok=True)
        self.tasks_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def _find_task_label(self, task_id: str) -> str:
        manifest = self._load_tasks_manifest()
        for t in manifest.get("tasks") or []:
            if str(t.get("task_id") or "") == task_id:
                return str(t.get("short_label") or t.get("raw_query") or task_id)
        return task_id

    def _delete_task(self, task_id: str) -> Optional[str]:
        manifest = self._load_tasks_manifest()
        tasks = manifest.get("tasks") or []
        removed_label: Optional[str] = None
        kept: list[dict[str, Any]] = []
        for t in tasks:
            if str(t.get("task_id") or "") == task_id:
                removed_label = str(t.get("raw_query") or task_id)
            else:
                kept.append(t)
        if removed_label is not None:
            manifest["tasks"] = kept
            self._save_tasks_manifest(manifest)
        return removed_label

    def _get_task_from_manifest(self, task_id: str) -> Optional[dict[str, Any]]:
        manifest = self._load_tasks_manifest()
        for t in manifest.get("tasks") or []:
            if str(t.get("task_id") or "") == task_id:
                return dict(t)
        return None

    def _update_task_in_manifest(self, task_id: str, updated_task: dict[str, Any]) -> bool:
        manifest = self._load_tasks_manifest()
        tasks = manifest.get("tasks") or []
        for idx, t in enumerate(tasks):
            if str(t.get("task_id") or "") == task_id:
                updated_task["task_id"] = task_id
                tasks[idx] = updated_task
                manifest["tasks"] = tasks
                self._save_tasks_manifest(manifest)
                return True
        return False

    def _clear_stale_task_results_in_db(self, task_id: str) -> None:
        if not self.db_path.exists():
            return
        from omni_agent.storage.sqlite_store import SQLiteStore

        store = SQLiteStore(self.db_path)
        try:
            with store._conn:
                store._conn.execute("DELETE FROM offers_current WHERE task_id = ?", (task_id,))
                store._conn.execute("DELETE FROM canonical_products WHERE task_id = ?", (task_id,))
                store._conn.execute("DELETE FROM manual_check_links WHERE task_id = ?", (task_id,))
        except Exception:
            pass
        finally:
            store.close()

    @staticmethod
    def _format_task_settings_html(task: dict[str, Any]) -> str:
        raw_q = str(task.get("raw_query") or task.get("task_id") or "Товар")
        mpns = [str(m) for m in (task.get("canonical_mpns") or []) if str(m).strip()]
        channels = [
            CHANNEL_LABELS.get(str(c).lower(), str(c))
            for c in (task.get("channels") or [])
            if str(c).strip()
        ]
        sq = [str(q) for q in (task.get("search_queries") or []) if str(q).strip()]
        excludes = [str(e) for e in (task.get("exclude_keywords") or []) if str(e).strip()]

        lines = [f"🛍 <b>{_esc(raw_q)}</b>"]
        if task.get("target_device_id"):
            lines.append(f"📱 <b>Пристрій:</b> <code>{_esc(task['target_device_id'])}</code>")
        if task.get("max_budget_uah"):
            from omni_agent.core.research_scheduler import compute_research_tier

            tier_cfg = compute_research_tier(float(task["max_budget_uah"]), task.get("research_tier"))
            lines.append(
                f"💰 <b>Бюджет:</b> до <b>{_fmt_uah(task['max_budget_uah'])}</b> · "
                f"<b>{_esc(tier_cfg.label_uk)}</b>"
            )
        if mpns:
            lines.append(f"🏷 <b>Моделі:</b> {_esc(', '.join(mpns[:8]))}")
        if channels:
            lines.append(f"🏪 <b>Магазини:</b> {_esc(', '.join(channels))}")
        if sq:
            lines.append("🔎 <b>Запити:</b> " + _esc(" · ".join(sq[:5])))
        if excludes:
            lines.append(f"🚫 <b>Виключити:</b> {_esc(', '.join(excludes[:8]))}")
        if task.get("next_tier_benefit_uk"):
            lines.append(f"\n💡 <b>Наступна сходинка бюджету:</b> <i>{_esc(task['next_tier_benefit_uk'])}</i>")
        return "\n".join(lines)

    def _get_bundle_from_db(self, task_id: str) -> Optional[dict[str, Any]]:
        if not self.db_path.exists():
            return None
        from omni_agent.storage.sqlite_store import SQLiteStore

        store = SQLiteStore(self.db_path)
        try:
            task = store.get_task(task_id)
            if task is None:
                return None
            bundle = store.get_task_bundle(task_id)
        finally:
            store.close()
        if bundle and isinstance(bundle.get("task"), dict):
            manifest_task = self._get_task_from_manifest(task_id)
            if manifest_task:
                t_dict = bundle["task"]
                for fld in (
                    "channels",
                    "expert_tiers",
                    "tier_summary_uk",
                    "next_tier_benefit_uk",
                    "must_include_any",
                    "short_label",
                    "size_spec",
                    "deal_radar",
                ):
                    if not t_dict.get(fld) and manifest_task.get(fld):
                        t_dict[fld] = manifest_task[fld]
        return bundle

    @staticmethod
    def _pick_bundle_hero_photo(bundle: dict[str, Any]) -> tuple[str, str]:
        cps = bundle.get("canonical_products") or []
        for cp in cps:
            img = str(cp.get("primary_image_url") or "").strip()
            if img.startswith("http"):
                label = str(cp.get("display_name") or "")
                return img, label
        for off in bundle.get("ranked_offers") or []:
            img = str(off.get("image_url") or "").strip()
            if img.startswith("http"):
                return img, str(off.get("title") or "")[:60]
        return "", ""

    @staticmethod
    def _calc_median(values: list[float]) -> float:
        vals = sorted(v for v in values if v > 0)
        if not vals:
            return 0.0
        n = len(vals)
        mid = n // 2
        return vals[mid] if n % 2 == 1 else (vals[mid - 1] + vals[mid]) / 2.0

    @staticmethod
    def _clean_model_name(raw_name: str, *, max_len: int = 44) -> str:
        txt = str(raw_name or "").strip()
        if not txt:
            return "Модель"
        try:
            from omni_agent.core.market_radar import clean_model_display_name

            cleaned = str(clean_model_display_name(txt) or "").strip()
            if cleaned:
                txt = cleaned
        except Exception:
            pass
        txt = re.sub(r"\s+", " ", txt).strip()
        if len(txt) > max_len:
            txt = txt[: max_len - 1].rstrip() + "…"
        return txt

    @staticmethod
    def _format_offer_line_html(idx: int, off: dict[str, Any], median_uah: float = 0.0) -> str:
        lc = off.get("landed_cost") or {}
        cond = off.get("condition") or {}
        specs = off.get("specs") or {}
        landed = round(float(lc.get("realistic_landed_uah") or 0.0))
        ch_raw = str(off.get("channel") or "").lower()
        ch_label = CHANNEL_LABELS.get(ch_raw, ch_raw.upper() or "Магазин")
        title = str(off.get("title") or "Товар")[:66]
        url = str(off.get("url") or "")
        raw_p = float(off.get("price_raw") or 0.0)
        cur = str(off.get("currency") or "UAH").upper()

        ship_uah = round(
            float(lc.get("origin_shipping_uah") or 0.0)
            + float(lc.get("forwarder_fee_uah") or 0.0)
            + float(lc.get("local_escrow_shipping_uah") or 0.0)
        )
        customs_uah = round(float(lc.get("customs_duty_vat_uah") or 0.0))

        cost_notes: list[str] = []
        if ship_uah > 0:
            if specs.get("shipping_estimated"):
                cost_notes.append(f"дост. ~{_fmt_uah(ship_uah)}")
            else:
                cost_notes.append(f"дост. +{_fmt_uah(ship_uah)}")
        elif specs.get("free_shipping") or specs.get("is_choice"):
            cost_notes.append("безкошт. дост.")
        if customs_uah > 0:
            cost_notes.append(f"мито +{_fmt_uah(customs_uah)}")

        disc_badge = ""
        if median_uah > 0 and landed > 0:
            pct = round((landed - median_uah) / median_uah * 100)
            if pct <= -8:
                disc_badge = f" 🔥<b>{pct}%</b>"

        meta_bits: list[str] = [ch_label]
        if cur != "UAH" and raw_p > 0:
            meta_bits.append(f"{raw_p:.2f} {cur}")
        if cost_notes:
            meta_bits.append(", ".join(cost_notes))
        cond_code = str(cond.get("code") or "")
        cond_label = CONDITION_LABELS.get(cond_code, "")
        if cond_label:
            meta_bits.append(cond_label)
        sold = int(off.get("orders_or_reviews") or 0)
        rating = off.get("seller_rating")
        if sold > 0:
            meta_bits.append(f"{sold} прод.")
        if rating:
            meta_bits.append(f"{rating}★")
        risk_profile = str(specs.get("risk_profile") or "")
        ralc_val = specs.get("ralc_uah")
        if risk_profile == "LOW_RISK":
            meta_bits.append("🛡️ Низький ризик")
        elif risk_profile == "BALANCED_RALC":
            meta_bits.append("⚖️ Помірний ризик")
        elif risk_profile == "AGGRESSIVE":
            meta_bits.append("🔥 Підвищ. ризик")
        if ralc_val is not None and landed > 0 and float(ralc_val) > landed * 1.03:
            meta_bits.append(f"RALC ~{_fmt_uah(float(ralc_val))}")
        if specs.get("vision_prob") is not None:
            vp = round(float(specs["vision_prob"]) * 100)
            v_icon = "👁️✅" if specs.get("vision_verified", vp >= 60) else "👁️⚠️"
            meta_bits.append(f"{v_icon} {vp}%")
        elif specs.get("jury_badge"):
            meta_bits.append(str(specs["jury_badge"]))
        if specs.get("multi_sku_select_model"):
            meta_bits.append("⚙️ обери модель")
        elif ch_raw == "aliexpress" and not specs.get("sku_resolved") and specs.get("sku_unverified_from_price"):
            meta_bits.append("⚠️ ціна «від»")
        traps = specs.get("vision_traps") or []
        if traps:
            meta_bits.append("пастка: " + ", ".join(str(t) for t in traps[:2]))

        # Price-independent expert quality/brand badge + short Ukrainian explanation
        exp_badge = str(specs.get("expert_badge") or "")
        exp_score = specs.get("expert_score")
        exp_summary = str(specs.get("expert_summary_uk") or "")
        if not exp_badge or exp_score is None:
            try:
                from omni_agent.core.expert_ranker import evaluate_offer_expertise

                exp = evaluate_offer_expertise(
                    str(off.get("title") or ""),
                    base_quality_score=float(off.get("quality_score") or 0.0),
                )
                exp_badge = str(exp.get("expert_badge") or "")
                exp_score = exp.get("expert_score")
                if not exp_summary and exp.get("expert_domain") not in {"", "generic", None}:
                    exp_summary = str(exp.get("expert_summary_uk") or "")
            except Exception:
                pass
        exp_pill = ""
        if exp_badge and exp_score is not None:
            exp_pill = f" · {_esc(exp_badge)} <code>{round(float(exp_score))}/100</code>"

        prefix = MEDALS.get(idx, f"{idx}. ")
        link_part = (
            f'<b><u><a href="{_esc(url)}">{_esc(title)}</a></u></b>'
            if url.startswith("http")
            else f"<b><u>{_esc(title)}</u></b>"
        )
        out = (
            f"{prefix}{link_part}\n"
            f"💰 <code>{_fmt_uah(landed)}</code>{disc_badge}{exp_pill} · {_esc(' · '.join(meta_bits))}"
        )
        sku_label = str(specs.get("sku_selected_label") or "").strip()
        if sku_label:
            avail_q = specs.get("sku_avail_qty")
            stock_s = f" (залишок: {int(avail_q)})" if avail_q is not None and int(avail_q) > 0 else ""
            out += f"\n🎯 <b>Опція на сайті:</b> <code>{_esc(sku_label[:64])}</code>{_esc(stock_s)}"
        omni_badge = str(specs.get("_omni_badge_uk") or "").strip()
        if omni_badge:
            out += f"\n📊 <b>{_esc(omni_badge)}</b>"
        if exp_summary:
            out += f"\n<i>💡 {_esc(exp_summary[:105])}</i>"
        return f"<blockquote>{out}</blockquote>"

    @staticmethod
    def _sort_offers_by_mode(offers: list[dict[str, Any]], sort_mode: str = "ralc") -> list[dict[str, Any]]:
        mode = (sort_mode or "ralc").strip().lower()

        def _landed(o: dict[str, Any]) -> float:
            return float((o.get("landed_cost") or {}).get("realistic_landed_uah") or 1e9)

        def _ralc(o: dict[str, Any]) -> float:
            sp = o.get("specs") or {}
            v = sp.get("ralc_uah")
            return float(v) if v is not None else _landed(o)

        def _risk(o: dict[str, Any]) -> float:
            sp = o.get("specs") or {}
            v = sp.get("risk_score")
            return float(v) if v is not None else 0.5

        def _expert(o: dict[str, Any]) -> float:
            sp = o.get("specs") or {}
            v = sp.get("expert_score")
            if v is not None:
                return float(v)
            try:
                from omni_agent.core.expert_ranker import evaluate_offer_expertise

                exp = evaluate_offer_expertise(
                    str(o.get("title") or ""),
                    base_quality_score=float(o.get("quality_score") or 0.0),
                )
                return float(exp.get("expert_score") or 0.0)
            except Exception:
                return float(o.get("quality_score") or 0.0)

        def _value_ralc(o: dict[str, Any]) -> float:
            q = max(30.0, min(99.0, _expert(o)))
            return _ralc(o) / ((q / 80.0) ** 1.35)

        if mode == "expert":
            return sorted(offers, key=lambda o: (-_expert(o), _landed(o)))
        if mode == "price":
            return sorted(offers, key=lambda o: (_landed(o), _risk(o), -float(o.get("topsis_score") or 0.0)))

        # Compute diversified multi-factor OmniScore (market median + arbitrage + risk + trust + expert quality)
        omni_scores: dict[int, float] = {}
        try:
            from omni_agent.core.pareto_topsis import compute_diversified_market_stats, score_offer_multifactor

            mstats = compute_diversified_market_stats(offers)
            for o in offers:
                res = score_offer_multifactor(o, mstats)
                omni_scores[id(o)] = float(res.get("omni_score") or 0.0)
                badge = str(res.get("badge_uk") or "").strip()
                if badge and isinstance(o.get("specs"), dict):
                    o["specs"]["_omni_badge_uk"] = badge
        except Exception:
            omni_scores = {}

        if mode == "safe":
            return sorted(offers, key=lambda o: (_risk(o), -omni_scores.get(id(o), 0.0), _value_ralc(o), _landed(o)))
        # default: Unified Multi-Factor OmniScore (diversified median + quality + risk + trust + arbitrage)
        return sorted(
            offers,
            key=lambda o: (-omni_scores.get(id(o), 0.0), _value_ralc(o), _ralc(o), -float(o.get("topsis_score") or 0.0)),
        )

    @staticmethod
    def _format_vision_banner(shown_offers: list[dict[str, Any]]) -> str:
        if not shown_offers:
            return ""
        total = len(shown_offers)
        verified = sum(
            1
            for o in shown_offers
            if bool((o.get("specs") or {}).get("vision_verified"))
            or (
                (o.get("specs") or {}).get("vision_prob") is not None
                and float((o.get("specs") or {}).get("vision_prob") or 0.0) >= 0.60
            )
        )
        statuses = {
            str((o.get("specs") or {}).get("vision_gate_status") or "")
            for o in shown_offers
            if (o.get("specs") or {}).get("vision_gate_status")
        }
        if verified == total and total > 0:
            return f"👁️ <b>Візуальний контроль Gemma 4:</b> ✅ {verified}/{total} (100%)"
        if verified > 0:
            return f"👁️ <b>Візуальний контроль Gemma 4:</b> {verified}/{total} перевірено"
        if "PAUSED_BATTERY" in statuses:
            return "🔋 <b>Візуальний контроль:</b> на паузі (низький заряд батареї ПК)"
        if "UNVERIFIED_OFFLINE" in statuses:
            return "👁️ <b>Візуальний контроль:</b> очікує локальний Ollama (fail-open)"
        return ""

    @staticmethod
    def _build_sort_mode_row(callback_prefix: str, active_sort: str = "ralc") -> list[dict[str, str]]:
        mode = (active_sort or "ralc").strip().lower()
        specs_btn = [
            ("expert", "🏆 Експерт"),
            ("ralc", "⚖️ RALC"),
            ("safe", "🛡️ Безпечні"),
            ("price", "💸 Мін. ціна"),
        ]
        return [
            {
                "text": (f"• {lbl}" if key == mode else lbl),
                "callback_data": f"{callback_prefix}:{key}",
            }
            for key, lbl in specs_btn
        ]

    @classmethod
    def _group_offers_by_model(cls, bundle: dict[str, Any]) -> list[dict[str, Any]]:
        """Group offers into separate per-model buckets sorted by landed price WITH shipping."""
        ranked = bundle.get("ranked_offers") or []
        task = bundle.get("task") or {}
        cat = str(task.get("category") or "").strip().lower()
        raw_q = str(task.get("raw_query") or "")
        cps = bundle.get("canonical_products") or []
        cp_by_id = {str(cp.get("canonical_id") or ""): cp for cp in cps if cp.get("canonical_id")}

        task_tiers = task.get("expert_tiers") if isinstance(task.get("expert_tiers"), dict) else None
        has_precomputed_brand = any(
            str((o.get("specs") or {}).get("expert_brand") or "").strip().lower()
            not in {"", "ноунейм", "невідома модель", "unknown"}
            for o in ranked
        )
        use_brand_grouping = bool(task_tiers) or has_precomputed_brand
        if not use_brand_grouping:
            try:
                from omni_agent.core.expert_ranker import _detect_expert_domain

                use_brand_grouping = _detect_expert_domain(cat, raw_q, "") != "generic"
            except Exception:
                use_brand_grouping = False
        buckets: dict[str, list[dict[str, Any]]] = {}
        brand_label_by_key: dict[str, str] = {}
        for off in ranked:
            cid = str(off.get("canonical_id") or "").strip() or "_other"
            if use_brand_grouping:
                sp = off.get("specs") or {}
                b_name = str(sp.get("expert_brand") or "").strip()
                if not b_name:
                    try:
                        from omni_agent.core.expert_ranker import evaluate_offer_expertise

                        exp = evaluate_offer_expertise(
                            str(off.get("title") or ""),
                            category=cat,
                            raw_query=raw_q,
                            base_quality_score=float(off.get("quality_score") or 0.0),
                            task_tiers=task_tiers,
                        )
                        b_name = str(exp.get("expert_brand") or "").strip()
                    except Exception:
                        b_name = ""
                if b_name and b_name.lower() not in {"ноунейм", "невідома модель", "unknown"}:
                    cid = f"brand_{re.sub(r'[^a-z0-9]+', '_', b_name.lower()).strip('_')}"
                    brand_label_by_key[cid] = b_name
            buckets.setdefault(cid, []).append(off)

        groups: list[dict[str, Any]] = []
        for cid, offs in buckets.items():
            # Sort strictly by total landed price WITH shipping + customs ascending
            sorted_offs = sorted(
                offs,
                key=lambda o: (
                    float((o.get("landed_cost") or {}).get("realistic_landed_uah") or 1e9),
                    -float(o.get("topsis_score") or 0.0),
                ),
            )
            cp = cp_by_id.get(cid) or {}
            name = brand_label_by_key.get(cid) or str(cp.get("display_name") or "").strip()
            if not name:
                name = str(sorted_offs[0].get("title") or "Модель")[:42] if cid != "_other" else "Інші пропозиції"
            photo = str(cp.get("primary_image_url") or "").strip()
            if not photo.startswith("http"):
                for o in sorted_offs:
                    img = str(o.get("image_url") or "").strip()
                    if img.startswith("http"):
                        photo = img
                        break
            prices = [float((o.get("landed_cost") or {}).get("realistic_landed_uah") or 0.0) for o in sorted_offs]
            groups.append(
                {
                    "canonical_id": cid,
                    "display_name": name,
                    "photo_url": photo,
                    "offers": sorted_offs,
                    "min_uah": min((p for p in prices if p > 0), default=0.0),
                    "median_uah": cls._calc_median(prices),
                }
            )

        # Sort model charts: most offers first, then cheapest min landed price
        groups.sort(key=lambda g: (-len(g["offers"]), g["min_uah"] or 1e9))
        return groups

    @classmethod
    def format_model_chart_html(
        cls,
        model_group: dict[str, Any],
        *,
        max_offers: int = 10,
        chart_index: int = 0,
        total_charts: int = 0,
    ) -> str:
        name = cls._clean_model_name(str(model_group.get("display_name") or "Модель"))
        offs = model_group.get("offers") or []
        med = float(model_group.get("median_uah") or 0.0)
        counter = f" ({chart_index}/{total_charts})" if total_charts > 1 and chart_index > 0 else ""

        lines = [f"📊 <b>{_esc(name)}</b>{counter} — Топ-{min(max_offers, len(offs))} з доставкою"]
        if med > 0:
            lines.append(f"📈 Медіана з доставкою: <code>{_fmt_uah(med)}</code> · Пропозицій: {len(offs)}")
        lines.append("")

        for idx, off in enumerate(offs[:max_offers], start=1):
            lines.append(cls._format_offer_line_html(idx, off, median_uah=med))
            lines.append("")

        return "\n".join(lines).strip()

    @staticmethod
    def _format_manual_links_html(bundle: dict[str, Any], present_chs: set[str]) -> str:
        """
        Render clickable direct search links for blocked/rate-limited channels (e.g. AliExpress x5sec)
        so the user can tap and open each search query directly in their phone app/browser.
        """
        from urllib.parse import parse_qs, unquote_plus, urlsplit

        manual_links = bundle.get("manual_links") or []
        if not manual_links:
            return ""

        grouped: dict[str, list[tuple[str, str]]] = {}
        seen_urls: set[str] = set()
        for ml in manual_links:
            mch = str(ml.get("channel") or "").lower()
            murl = str(ml.get("direct_search_url") or "").strip()
            reason = str(ml.get("reason_status") or "").upper()
            if not mch or not murl.startswith("http") or murl in seen_urls:
                continue
            # Always show ANTIBOT/CAPTCHA links (even if some other query on the same channel succeeded),
            # and show EMPTY links when the channel returned 0 offers overall.
            is_antibot = any(k in reason for k in ("ANTIBOT", "CAPTCHA", "403", "429", "HTTP_ERROR"))
            if not is_antibot and mch in present_chs:
                continue
            seen_urls.add(murl)

            # Extract readable query label from SearchText / text / k / q
            parsed = urlsplit(murl)
            qs = parse_qs(parsed.query)
            raw_q = (
                (qs.get("SearchText") or qs.get("text") or qs.get("k") or qs.get("q") or qs.get("search_term") or [""])[0]
            )
            label = unquote_plus(raw_q).strip()
            if not label:
                label = CHANNEL_LABELS.get(mch, mch.upper())
            elif len(label) > 34:
                label = label[:33] + "…"
            grouped.setdefault(mch, []).append((label, murl))

        if not grouped:
            return ""

        out_lines = ["\n🔗 <b>Відкрити напряму (антибот/ліміт):</b>"]
        for mch, items in grouped.items():
            ch_lbl = CHANNEL_LABELS.get(mch, mch.upper())
            links_s = " · ".join(f'<a href="{_esc(u)}">{_esc(lbl)}</a>' for lbl, u in items[:6])
            out_lines.append(f"• {_esc(ch_lbl)}: {links_s}")
        return "\n".join(out_lines)

    @staticmethod
    def _group_expert_info(g: dict[str, Any], task: dict[str, Any]) -> dict[str, Any]:
        offs = g.get("offers") or []
        best_exp: dict[str, Any] = {}
        best_score = -1.0
        cat = str(task.get("category") or "")
        raw_q = str(task.get("raw_query") or "")
        for o in offs[:5]:
            sp = o.get("specs") or {}
            sc = sp.get("expert_score")
            bd = sp.get("expert_badge")
            sm = sp.get("expert_summary_uk")
            if sc is not None and bd:
                tier_val = str(sp.get("expert_tier") or "").upper()
                if tier_val not in {"S", "A", "B", "C", "D"}:
                    fsc = float(sc)
                    tier_val = "S" if fsc >= 88 else ("A" if fsc >= 79 else ("B" if fsc >= 68 else ("C" if fsc >= 52 else "D")))
                cand = {
                    "expert_score": float(sc),
                    "expert_tier": tier_val,
                    "expert_badge": str(bd),
                    "expert_summary_uk": str(sm or ""),
                }
            else:
                try:
                    from omni_agent.core.expert_ranker import evaluate_offer_expertise

                    cand = evaluate_offer_expertise(
                        str(o.get("title") or g.get("display_name") or ""),
                        category=cat,
                        raw_query=raw_q,
                        base_quality_score=float(o.get("quality_score") or 0.0),
                        task_tiers=task.get("expert_tiers") if isinstance(task, dict) else None,
                    )
                except Exception:
                    cand = {}
            cand_sc = float(cand.get("expert_score") or 0.0)
            if cand_sc > best_score:
                best_score = cand_sc
                best_exp = cand
        return best_exp

    @classmethod
    def format_task_results_html(
        cls,
        bundle: dict[str, Any],
        max_offers: int = 10,
        *,
        collapse_all_tiers: bool = False,
        log_path: Optional[str | Path] = None,
    ) -> str:
        task = bundle.get("task") or {}
        tid = str(bundle.get("task_id") or task.get("task_id") or "")
        query = str(task.get("raw_query") or tid)
        ranked = bundle.get("ranked_offers") or []
        groups = cls._group_offers_by_model(bundle)

        lines = [f"🛍 <b><u>{_esc(query)}</u></b>"]

        funnel_summary_html = ""
        try:
            from omni_agent.remote.funnel_diagnostics import format_channel_funnel_summary_html

            funnel_summary_html = format_channel_funnel_summary_html(
                tid,
                configured_channels=list(task.get("channels") or []),
                ranked_offers=ranked,
                manual_links=list(bundle.get("manual_links") or []),
                log_path=log_path or Path("data/logs/pipeline_runs.jsonl"),
                channel_labels=CHANNEL_LABELS,
            )
        except Exception:
            funnel_summary_html = ""

        if not ranked:
            lines.append("")
            lines.append("Поки немає знайдених пропозицій. Натисніть «⚡ Швидка розвідка» або оберіть канал нижче.")
            if funnel_summary_html:
                lines.append("")
                lines.append(funnel_summary_html)
            ml_block = cls._format_manual_links_html(bundle, set())
            if ml_block:
                lines.append("")
                lines.append(ml_block)
            return "\n".join(lines)

        ch_counts = cls._channel_counts(ranked)
        present_chs = {ch for ch, _ in ch_counts}
        if ch_counts:
            ch_str = " · ".join(
                f"{CHANNEL_LABELS.get(ch, ch.upper())} ({cnt})" for ch, cnt in ch_counts
            )
            lines.append("")
            lines.append(f"🏪 <b>Канали:</b> {_esc(ch_str)}")
        if funnel_summary_html:
            lines.append(funnel_summary_html)

        if len(groups) == 1:
            g = groups[0]
            med = float(g.get("median_uah") or 0.0)
            if med > 0:
                lines.append(f"📈 Медіана з доставкою: <code>{_fmt_uah(med)}</code> · Пропозицій: {len(g['offers'])}")
            lines.append("")
            for idx, off in enumerate(g["offers"][:max_offers], start=1):
                lines.append(cls._format_offer_line_html(idx, off, median_uah=med))
                lines.append("")
            ml_block = cls._format_manual_links_html(bundle, present_chs)
            if ml_block:
                lines.append(ml_block)
            return "\n".join(lines).strip()

        lines.append("")
        lines.append(
            f"📊 Знайдено <b>{len(groups)}</b> моделей ({len(ranked)} пропозицій).\n"
            "Натисніть на назву моделі для перегляду товару, або оберіть 🎯 <b>Снайпер</b> / чарт нижче 👇"
        )
        lines.append("")

        enriched: list[tuple[int, dict[str, Any], dict[str, Any], str]] = []
        for orig_idx, g in enumerate(groups):
            exp = cls._group_expert_info(g, task)
            tier = str(exp.get("expert_tier") or "").upper()
            if tier not in {"S", "A", "B", "C", "D"}:
                sc_val = float(exp.get("expert_score") or 0.0)
                if sc_val >= 88.0:
                    tier = "S"
                elif sc_val >= 79.0:
                    tier = "A"
                elif sc_val >= 68.0:
                    tier = "B"
                elif sc_val >= 52.0:
                    tier = "C"
                else:
                    tier = "D"
            enriched.append((orig_idx, g, exp, tier))

        tier_rank = {"S": 0, "A": 1, "B": 2, "C": 3, "D": 4}
        enriched.sort(
            key=lambda item: (
                tier_rank.get(item[3], 9),
                -float(item[2].get("expert_score") or 0.0),
                item[0],
            )
        )

        def _model_title_html(idx_num: int, g_obj: dict[str, Any], max_len: int = 44) -> str:
            clean_name = cls._clean_model_name(str(g_obj.get("display_name") or "Модель"), max_len=max_len)
            best_url = ""
            for off in g_obj.get("offers") or []:
                u = str(off.get("url") or "").strip()
                if u.startswith("http"):
                    best_url = u
                    break
            if best_url:
                return f'<b><u>{idx_num}. <a href="{_esc(best_url)}">{_esc(clean_name.upper())}</a></u></b>'
            return f"<b><u>{idx_num}. {_esc(clean_name.upper())}</u></b>"

        tier_headers = {
            "S": "🏆 <b>S-КЛАС</b>",
            "A": "🥇 <b>A-КЛАС</b>",
            "B": "🥈 <b>B-КЛАС</b>",
        }

        sa_items = [item for item in enriched if item[3] in {"S", "A"}]
        b_items = [item for item in enriched if item[3] == "B"]
        cd_items = [item for item in enriched if item[3] in {"C", "D"}]

        visible_sa = sa_items[:6]
        overflow_items = sa_items[6:] + cd_items

        disp_idx = 0
        # Tier S and Tier A: expanded by default (collapsed only when collapse_all_tiers=True)
        for tier_code in ("S", "A"):
            tier_bucket = [it for it in visible_sa if it[3] == tier_code]
            if not tier_bucket:
                continue
            if collapse_all_tiers:
                t_lines = [f"{tier_headers[tier_code]} ({len(tier_bucket)})"]
                for _orig_idx, g, exp, _t in tier_bucket:
                    disp_idx += 1
                    min_s = _fmt_uah(g["min_uah"]) if g["min_uah"] > 0 else "—"
                    exp_badge = str(exp.get("expert_badge") or "")
                    exp_score = exp.get("expert_score")
                    score_part = (
                        f" · {_esc(exp_badge)} <code>{round(float(exp_score))}/100</code>"
                        if exp_badge and exp_score is not None
                        else ""
                    )
                    t_lines.append(
                        f"{_model_title_html(disp_idx, g, max_len=36)} · "
                        f"<code>{min_s}</code> ({len(g['offers'])} шт.){score_part}"
                    )
                    if exp.get("expert_summary_uk"):
                        t_lines.append(f"<i>💡 {_esc(str(exp['expert_summary_uk'])[:105])}</i>")
                lines.append("<blockquote expandable>" + "\n".join(t_lines) + "</blockquote>")
                lines.append("")
            else:
                lines.append(tier_headers[tier_code])
                for _orig_idx, g, exp, _t in tier_bucket:
                    disp_idx += 1
                    min_s = _fmt_uah(g["min_uah"]) if g["min_uah"] > 0 else "—"
                    med_s = f" · медіана <code>{_fmt_uah(g['median_uah'])}</code>" if g["median_uah"] > 0 else ""
                    exp_badge = str(exp.get("expert_badge") or "")
                    exp_score = exp.get("expert_score")
                    score_part = (
                        f" · {_esc(exp_badge)} <code>{round(float(exp_score))}/100</code>"
                        if exp_badge and exp_score is not None
                        else ""
                    )
                    g_chs = cls._channel_counts(g.get("offers") or [])
                    ch_hint = (
                        " · " + ", ".join(f"{CHANNEL_LABELS.get(c, c.upper())}({n})" for c, n in g_chs[:2])
                        if g_chs
                        else ""
                    )
                    card_lines = [
                        _model_title_html(disp_idx, g),
                        f"💰 від <code>{min_s}</code>{med_s} · {len(g['offers'])} шт.{_esc(ch_hint)}{score_part}",
                    ]
                    if exp.get("expert_summary_uk"):
                        card_lines.append(f"<i>💡 {_esc(str(exp['expert_summary_uk'])[:105])}</i>")
                    lines.append("<blockquote>" + "\n".join(card_lines) + "</blockquote>")
                lines.append("")

        # Tier B: collapsed by default (<blockquote expandable>)
        if b_items:
            b_lines = [f"{tier_headers['B']} ({len(b_items)} мод.)"]
            for _orig_idx, g, exp, _t in b_items[:6]:
                disp_idx += 1
                min_s = _fmt_uah(g["min_uah"]) if g["min_uah"] > 0 else "—"
                exp_badge = str(exp.get("expert_badge") or "")
                exp_score = exp.get("expert_score")
                score_part = (
                    f" · {_esc(exp_badge)} <code>{round(float(exp_score))}/100</code>"
                    if exp_badge and exp_score is not None
                    else ""
                )
                b_lines.append(
                    f"{_model_title_html(disp_idx, g, max_len=36)} · "
                    f"<code>{min_s}</code> ({len(g['offers'])} шт.){score_part}"
                )
                if exp.get("expert_summary_uk"):
                    b_lines.append(f"<i>💡 {_esc(str(exp['expert_summary_uk'])[:95])}</i>")
            if len(b_items) > 6:
                b_lines.append(f"<i>… та ще {len(b_items) - 6} моделей B-класу</i>")
            lines.append("<blockquote expandable>" + "\n".join(b_lines) + "</blockquote>")
            lines.append("")

        # Tier C/D & overflow: collapsed by default (<blockquote expandable>)
        if overflow_items:
            ov_lines = [f"📦 <b>C/D-клас та інші моделі ({len(overflow_items)})</b>"]
            for _orig_idx, g, exp, _t in overflow_items[:8]:
                disp_idx += 1
                min_s = _fmt_uah(g["min_uah"]) if g["min_uah"] > 0 else "—"
                exp_badge = str(exp.get("expert_badge") or "")
                exp_score = exp.get("expert_score")
                score_part = (
                    f" · {_esc(exp_badge)} <code>{round(float(exp_score))}/100</code>"
                    if exp_badge and exp_score is not None
                    else ""
                )
                ov_lines.append(
                    f"{_model_title_html(disp_idx, g, max_len=36)} · "
                    f"<code>{min_s}</code> ({len(g['offers'])} шт.){score_part}"
                )
                if disp_idx == 1 and exp.get("expert_summary_uk"):
                    ov_lines.append(f"<i>💡 {_esc(str(exp['expert_summary_uk'])[:105])}</i>")
            if len(overflow_items) > 8:
                ov_lines.append(f"<i>… та ще {len(overflow_items) - 8} моделей</i>")
            lines.append("<blockquote expandable>" + "\n".join(ov_lines) + "</blockquote>")
            lines.append("")

        try:
            from omni_agent.core.expert_ranker import get_tier_legend_uk

            legend_html = get_tier_legend_uk(
                category=str(task.get("category") or ""),
                raw_query=query,
                task=task,
            )
            if legend_html:
                lines.append(
                    "<blockquote expandable>"
                    "ℹ️ <b>Чим відрізняються тири (критерії й ціни):</b>\n"
                    f"{legend_html}"
                    "</blockquote>"
                )
                lines.append("")
        except Exception:
            pass

        ml_block = cls._format_manual_links_html(bundle, present_chs)
        if ml_block:
            lines.append(ml_block)
        return "\n".join(lines).strip()

    @staticmethod
    def _channel_counts(offers: list[dict[str, Any]]) -> list[tuple[str, int]]:
        counts: dict[str, int] = {}
        for off in offers:
            ch = str(off.get("channel") or "").strip().lower()
            if ch:
                counts[ch] = counts.get(ch, 0) + 1
        return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))

    @classmethod
    def _build_channel_filter_rows(
        cls,
        offers: list[dict[str, Any]],
        cb_prefix: str,
        active_channel: str = "",
    ) -> list[list[dict[str, str]]]:
        ch_counts = cls._channel_counts(offers)
        rows: list[list[dict[str, str]]] = []
        if not ch_counts:
            return rows
        all_label = f"{'✓ ' if active_channel == 'all' else ''}🏆 Топ-10 (усі канали · {len(offers)})"
        rows.append([{"text": all_label[:60], "callback_data": f"{cb_prefix}:all"}])
        if len(ch_counts) > 1 or active_channel != "all":
            buf: list[dict[str, str]] = []
            for ch, cnt in ch_counts[:6]:
                ch_name = CHANNEL_LABELS.get(ch, ch.upper())
                mark = "✓ " if active_channel == ch else ""
                buf.append({"text": f"{mark}{ch_name} ({cnt})"[:30], "callback_data": f"{cb_prefix}:{ch}"})
                if len(buf) == 2:
                    rows.append(buf)
                    buf = []
            if buf:
                rows.append(buf)
        return rows

    @classmethod
    def format_model_profile_html(cls, model_group: dict[str, Any]) -> str:
        name = str(model_group.get("display_name") or "Модель")
        offs = model_group.get("offers") or []
        min_p = float(model_group.get("min_uah") or 0.0)
        med_p = float(model_group.get("median_uah") or 0.0)
        prices = [float((o.get("landed_cost") or {}).get("realistic_landed_uah") or 0.0) for o in offs]
        max_p = max((p for p in prices if p > 0), default=0.0)

        lines = [f"🏷 <b>{_esc(name)}</b>"]
        if min_p > 0:
            price_line = f"💰 <b>Ціни з доставкою:</b> від <b>{_fmt_uah(min_p)}</b>"
            if med_p > 0:
                price_line += f" · медіана <b>{_fmt_uah(med_p)}</b>"
            if max_p > min_p:
                price_line += f" · до {_fmt_uah(max_p)}"
            lines.append(price_line)

        ch_counts = cls._channel_counts(offs)
        if ch_counts:
            ch_str = " · ".join(f"{CHANNEL_LABELS.get(ch, ch.upper())} ({cnt})" for ch, cnt in ch_counts)
            lines.append(f"🏪 <b>Де знайдено ({len(offs)} проп.):</b> {_esc(ch_str)}")

        # Aggregate human-readable specs / description from best offers
        top = offs[0] if offs else {}
        specs = top.get("specs") or {}
        spec_bits: list[str] = []
        skip_keys = {"free_shipping", "is_choice", "shipping_estimated", "estimated_shipping_raw", "dual_route_comparison", "welcome_price_usd", "welcome_discount_usd", "est_existing_price_usd", "is_welcome_deal_detected"}
        for k, v in specs.items():
            if k in skip_keys or v in (None, "", False):
                continue
            if isinstance(v, (str, int, float)):
                spec_bits.append(f"{k}: {v}")
        if spec_bits:
            lines.append(f"⚙️ <b>Характеристики:</b> {_esc(' · '.join(spec_bits[:6]))}")

        summary = str(top.get("tradeoff_summary_uk") or (top.get("landed_cost") or {}).get("notes_uk") or "").strip()
        if summary:
            lines.append(f"📝 <b>Опис:</b> <i>{_esc(summary[:220])}</i>")
        elif top.get("title"):
            lines.append(f"📝 <b>Топ-лот:</b> {_esc(str(top['title'])[:140])}")

        lines.append("\nОберіть чарт цін нижче 👇")
        return "\n".join(lines)

    @classmethod
    def _build_model_profile_buttons(cls, tid: str, model_idx: int, model_group: dict[str, Any]) -> dict[str, Any]:
        offs = model_group.get("offers") or []
        rows = cls._build_channel_filter_rows(offs, f"mchart:{tid[:36]}:{model_idx}")
        if offs:
            top_oid = str(offs[0].get("offer_id") or "")
            if top_oid and len(top_oid) <= 48:
                rows.append(
                    [
                        {"text": "✅ Купив (#1)", "callback_data": f"dec:APPROVE:{top_oid}"},
                        {"text": "👀 Слідкую (#1)", "callback_data": f"dec:WATCH:{top_oid}"},
                    ]
                )
        rows.append(
            [
                {"text": "⬅️ До всіх моделей", "callback_data": f"show:{tid[:52]}"},
                {"text": "🛍 Мої товари", "callback_data": "tasks"},
            ]
        )
        return {"inline_keyboard": rows}

    @classmethod
    def _build_model_chart_buttons(
        cls,
        tid: str,
        model_idx: int,
        model_group: dict[str, Any],
        active_channel: str = "all",
        active_sort: str = "ralc",
    ) -> dict[str, Any]:
        offs = model_group.get("offers") or []
        rows = cls._build_channel_filter_rows(offs, f"mchart:{tid[:28]}:{model_idx}", active_channel=active_channel)
        rows.append(cls._build_sort_mode_row(f"mchart:{tid[:28]}:{model_idx}:{active_channel[:10]}", active_sort=active_sort))
        rows.append([{"text": "🖼 Фото і характеристики", "callback_data": f"mview:{tid[:42]}:{model_idx}"}])
        filtered = offs if active_channel == "all" else [o for o in offs if str(o.get("channel") or "").lower() == active_channel]
        sorted_filtered = cls._sort_offers_by_mode(filtered, sort_mode=active_sort)
        if sorted_filtered:
            top_oid = str(sorted_filtered[0].get("offer_id") or "")
            if top_oid and len(top_oid) <= 48:
                rows.append(
                    [
                        {"text": "✅ Купив (#1)", "callback_data": f"dec:APPROVE:{top_oid}"},
                        {"text": "🛒 Інший (#2–#10)", "callback_data": f"pickbuy:{tid[:30]}:{model_idx}:{active_channel[:10]}"},
                    ]
                )
        rows.append(
            [
                {"text": "🐛 Репорт / Ревʼю", "callback_data": f"report:{tid[:50]}"},
                {"text": "⬅️ До всіх моделей", "callback_data": f"show:{tid[:52]}"},
            ]
        )
        rows.append([{"text": "🛍 Мої товари", "callback_data": "tasks"}])
        return {"inline_keyboard": rows}

    @staticmethod
    def _build_channel_harvest_rows(
        tid: str,
        channels: list[str] | None = None,
    ) -> list[list[dict[str, str]]]:
        """Build compact per-channel manual harvest buttons (callback: harvest_ch:<ch>:<tid>)."""
        short_ch_labels = {
            "rozetka": "🔎 Rozetka",
            "prom": "🔎 Prom",
            "aliexpress": "🔎 Ali",
            "amazon_de": "🔎 AmzDE",
            "hotline": "🔎 Hotline",
            "olx": "🔎 OLX",
            "idealo_de": "🔎 Idealo",
            "ceneo_pl": "🔎 Ceneo",
        }
        chs = [str(c).strip().lower() for c in (channels or []) if str(c).strip()]
        if not chs:
            chs = ["rozetka", "prom", "aliexpress", "amazon_de"]
        btns: list[dict[str, str]] = []
        seen: set[str] = set()
        for ch in chs:
            if ch in seen:
                continue
            seen.add(ch)
            lbl = short_ch_labels.get(ch, f"🔎 {ch[:10]}")
            btns.append({"text": lbl, "callback_data": f"harvest_ch:{ch[:10]}:{tid[:40]}"})
        rows: list[list[dict[str, str]]] = []
        for i in range(0, len(btns), 3):
            rows.append(btns[i : i + 3])
        return rows

    @classmethod
    def _build_task_card_buttons(
        cls,
        bundle: dict[str, Any],
        *,
        collapse_all_tiers: bool = False,
    ) -> dict[str, Any]:
        task_dict = bundle.get("task") or {}
        tid = str(bundle.get("task_id") or task_dict.get("task_id") or "")
        ranked = bundle.get("ranked_offers") or []
        groups = cls._group_offers_by_model(bundle)
        rows: list[list[dict[str, str]]] = []

        # Row 1: Primary charts (Top-10 RALC | Expert ranking independent of price)
        if ranked:
            rows.append(
                [
                    {"text": f"🏆 Топ-10 ({len(ranked)})", "callback_data": f"chart_all:{tid[:30]}:all:ralc"},
                    {"text": "🏆 Експерт", "callback_data": f"chart_all:{tid[:30]}:all:expert"},
                ]
            )
            # Row 2: Compact 1-row channel filter chips (only when 2+ channels have results)
            ch_counts = cls._channel_counts(ranked)
            if len(ch_counts) > 1:
                short_ch = {
                    "rozetka": "Rozetka",
                    "prom": "Prom",
                    "aliexpress": "Ali",
                    "amazon_de": "AmzDE",
                    "hotline": "Hotline",
                    "olx": "OLX",
                    "idealo_de": "Idealo",
                    "ceneo_pl": "Ceneo",
                }
                chips = [
                    {
                        "text": f"{short_ch.get(ch, ch[:7])} {cnt}",
                        "callback_data": f"chart_all:{tid[:30]}:{ch[:10]}",
                    }
                    for ch, cnt in ch_counts[:4]
                ]
                rows.append(chips)

        # Row 3: 2-Phase Radar -> Sniper & Expand Tiers
        if len(groups) >= 1:
            rows.append(
                [
                    {"text": "🎯 Снайпер", "callback_data": f"sniper_open:{tid[:45]}"},
                    {"text": "➕ Розширити тири", "callback_data": f"expand_tiers:{tid[:44]}"},
                ]
            )

        # Row 4: Scan depth + collapse/expand tiers toggle
        row_scan: list[dict[str, str]] = [
            {"text": "⚡ Швидка", "callback_data": f"harvest_fast:{tid[:45]}"},
            {"text": "🔬 Глибока (AI)", "callback_data": f"harvest:{tid[:50]}"},
        ]
        if len(groups) > 1:
            row_scan.append(
                {"text": "🔼 S і A", "callback_data": f"tiers_view:{tid[:44]}:def"}
                if collapse_all_tiers
                else {"text": "🔽 Тири", "callback_data": f"tiers_view:{tid[:44]}:col"}
            )
        rows.append(row_scan)

        # Row 5: Purchase, Report, More submenu (per-channel scan, models, refine, delete)
        rows.append(
            [
                {"text": "🛒 Купив", "callback_data": f"pickbuy_all:{tid[:34]}:all"},
                {"text": "🐛 Репорт", "callback_data": f"report:{tid[:50]}"},
                {"text": "⚙️ Ще…", "callback_data": f"task_more:{tid[:45]}"},
            ]
        )
        return {"inline_keyboard": rows}

    @classmethod
    def _build_task_more_buttons(cls, bundle: dict[str, Any]) -> dict[str, Any]:
        """Secondary submenu ('⚙️ Ще…'): per-channel manual scan, model profiles, drops, saved HTML, refine & delete."""
        task_dict = bundle.get("task") or {}
        tid = str(bundle.get("task_id") or task_dict.get("task_id") or "")
        groups = cls._group_offers_by_model(bundle)
        rows: list[list[dict[str, str]]] = []

        # Per-channel manual scan buttons
        rows.extend(cls._build_channel_harvest_rows(tid, task_dict.get("channels")))

        # Top-4 model photo/spec profiles (for quick drilldown without cluttering main card)
        if len(groups) > 1:
            buf: list[dict[str, str]] = []
            for idx, g in enumerate(groups[:4]):
                clean_lbl = cls._clean_model_name(str(g.get("display_name") or "Модель"), max_len=18)
                buf.append({"text": f"🏷 {clean_lbl}", "callback_data": f"mview:{tid[:42]}:{idx}"})
                if len(buf) == 2:
                    rows.append(buf)
                    buf = []
            if buf:
                rows.append(buf)

        rows.append(
            [
                {"text": "👀 Відсіяне", "callback_data": f"drops:{tid[:48]}"},
                {"text": "📥 Імпорт HTML", "callback_data": f"import_saved:{tid[:44]}"},
            ]
        )
        rows.append(
            [
                {"text": "✏️ Переформувати", "callback_data": f"refine:{tid[:50]}"},
                {"text": "🗑 Видалити", "callback_data": f"delete:{tid[:50]}"},
            ]
        )
        rows.append([{"text": "⬅️ Назад до картки", "callback_data": f"show:{tid[:52]}"}])
        return {"inline_keyboard": rows}

    @classmethod
    def _format_sniper_selector(cls, session: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        tid = str(session.get("task_id") or "")
        raw_q = str(session.get("raw_query") or tid)
        models: list[dict[str, Any]] = list(session.get("models") or [])
        sel_models: set[int] = set(session.get("selected_models") or set())
        channels: list[str] = list(session.get("channels") or [])
        sel_channels: set[str] = set(session.get("selected_channels") or set())

        short_ch_labels = {
            "aliexpress": "Ali",
            "prom": "Prom",
            "rozetka": "Rozetka",
            "amazon_de": "AmzDE",
            "hotline": "Hotline",
            "olx": "OLX",
            "idealo_de": "Idealo",
            "ceneo_pl": "Ceneo",
            "allegro": "Allegro",
            "ebay": "eBay",
        }

        chosen_names = [models[i]["name"] for i in sorted(sel_models) if 0 <= i < len(models)]
        chosen_chs = [short_ch_labels.get(c, c.upper()) for c in channels if c in sel_channels]

        lines = [
            "🎯 <b>Снайпер-конструктор (Фаза 2)</b>",
            f"📦 <u>{_esc(raw_q[:80])}</u>",
            "",
            "<blockquote>"
            f"🏷 <b>Обрано моделей:</b> <code>{len(chosen_names)}/{len(models)}</code>"
            + (
                f" — {_esc(', '.join(chosen_names[:4]))}" + ("…" if len(chosen_names) > 4 else "")
                if chosen_names
                else " <i>(не обрано)</i>"
            )
            + "\n"
            f"🏪 <b>Обрано каналів:</b> <code>{len(chosen_chs)}/{len(channels)}</code>"
            + (f" — {_esc(', '.join(chosen_chs))}" if chosen_chs else " <i>(не обрано)</i>")
            + "</blockquote>",
            "",
            "Натискайте кнопки нижче, щоб увімкнути/вимкнути моделі й магазини, а потім запустіть точковий Снайпер 👇",
        ]

        rows: list[list[dict[str, str]]] = []
        for idx, m in enumerate(models[:10]):
            mark = "✅" if idx in sel_models else "⬜"
            price_hint = f" · {_fmt_uah(m['min_uah'])}" if float(m.get("min_uah") or 0) > 0 else ""
            tier_hint = f" [{m['tier']}]" if m.get("tier") else ""
            btn_text = f"{mark} {m['name'][:26]}{tier_hint}{price_hint}"
            rows.append([{"text": btn_text[:60], "callback_data": f"sniper_m:{idx}"}])

        ch_row: list[dict[str, str]] = []
        for ch in channels:
            mark = "✅" if ch in sel_channels else "⬜"
            lbl = short_ch_labels.get(ch, ch.upper()[:8])
            ch_row.append({"text": f"{mark} {lbl}"[:24], "callback_data": f"sniper_c:{ch[:24]}"})
            if len(ch_row) == 4:
                rows.append(ch_row)
                ch_row = []
        if ch_row:
            rows.append(ch_row)

        rows.append(
            [
                {
                    "text": f"🔬 Запустити снайпер ({len(chosen_names)} мод. × {len(chosen_chs)} кан.)",
                    "callback_data": "sniper_go",
                }
            ]
        )
        rows.append([{"text": "⬅️ Назад до картки", "callback_data": f"show:{tid[:52]}"}])

        return "\n".join(lines), {"inline_keyboard": rows}

    async def send_model_profile(
        self,
        chat_id: int,
        tid: str,
        model_idx: int,
        model_group: dict[str, Any],
    ) -> None:
        photo_url = str(model_group.get("photo_url") or "")
        body_html = self.format_model_profile_html(model_group)
        inline_kb = self._build_model_profile_buttons(tid, model_idx, model_group)
        if photo_url and len(body_html) <= 950:
            ok = await self.send_photo(
                chat_id, photo_url, caption=body_html, parse_mode="HTML", reply_markup=inline_kb
            )
            if ok:
                return
        elif photo_url:
            await self.send_photo(chat_id, photo_url, caption=f"🖼 <b>{_esc(model_group.get('display_name') or 'Модель')}</b>", parse_mode="HTML")
        await self.send_message(chat_id, body_html, parse_mode="HTML", reply_markup=inline_kb)

    async def send_model_chart(
        self,
        chat_id: int,
        tid: str,
        model_idx: int,
        model_group: dict[str, Any],
        *,
        channel: str = "all",
        sort_mode: str = "ralc",
        max_offers: int = 10,
    ) -> None:
        all_offs = model_group.get("offers") or []
        ch_clean = (channel or "all").strip().lower()
        sort_clean = (sort_mode or "ralc").strip().lower()
        filtered = all_offs if ch_clean == "all" else [o for o in all_offs if str(o.get("channel") or "").lower() == ch_clean]
        offs = self._sort_offers_by_mode(filtered, sort_mode=sort_clean)
        prices = [float((o.get("landed_cost") or {}).get("realistic_landed_uah") or 0.0) for o in offs]
        med = self._calc_median(prices)
        ch_title = "усі канали" if ch_clean == "all" else CHANNEL_LABELS.get(ch_clean, ch_clean.upper())
        sort_labels = {
            "expert": "🏆 експертний рейтинг (поза ціною)",
            "ralc": "⚖️ оптимальний RALC",
            "safe": "🛡️ мінімум ризику",
            "price": "💸 мін. ціна",
        }
        sort_title = sort_labels.get(sort_clean, "⚖️ оптимальний RALC")
        name = self._clean_model_name(str(model_group.get("display_name") or "Модель"))

        shown = offs[:max_offers]
        lines = [f"📊 <b><u>{_esc(name.upper())}</u></b>", f"({ _esc(ch_title) } · {sort_title})"]
        if med > 0:
            lines.append("")
            lines.append(f"📈 Медіана з доставкою: <code>{_fmt_uah(med)}</code> · Пропозицій: {len(offs)}")
        v_banner = self._format_vision_banner(shown)
        if v_banner:
            lines.append(v_banner)
        lines.append("")
        if not shown:
            lines.append("ℹ️ У цьому каналі немає пропозицій для даної моделі.")
        else:
            for idx, off in enumerate(shown, start=1):
                lines.append(self._format_offer_line_html(idx, off, median_uah=med))
                lines.append("")

        inline_kb = self._build_model_chart_buttons(
            tid,
            model_idx,
            model_group,
            active_channel=ch_clean,
            active_sort=sort_clean,
        )
        await self.send_message(chat_id, "\n".join(lines).strip(), parse_mode="HTML", reply_markup=inline_kb)

    async def send_all_models_chart(
        self,
        chat_id: int,
        bundle: dict[str, Any],
        *,
        channel: str = "all",
        sort_mode: str = "ralc",
        max_offers: int = 10,
    ) -> None:
        tid = str(bundle.get("task_id") or (bundle.get("task") or {}).get("task_id") or "")
        task = bundle.get("task") or {}
        query = str(task.get("raw_query") or tid)
        ranked = bundle.get("ranked_offers") or []
        ch_clean = (channel or "all").strip().lower()
        sort_clean = (sort_mode or "ralc").strip().lower()
        filtered = ranked if ch_clean == "all" else [o for o in ranked if str(o.get("channel") or "").lower() == ch_clean]
        sorted_offs = self._sort_offers_by_mode(filtered, sort_mode=sort_clean)
        prices = [float((o.get("landed_cost") or {}).get("realistic_landed_uah") or 0.0) for o in sorted_offs]
        med = self._calc_median(prices)
        ch_title = "усі канали" if ch_clean == "all" else CHANNEL_LABELS.get(ch_clean, ch_clean.upper())
        sort_labels = {
            "expert": "🏆 експертний рейтинг (поза ціною)",
            "ralc": "⚖️ оптимальний RALC",
            "safe": "🛡️ мінімум ризику",
            "price": "💸 мін. ціна",
        }
        sort_title = sort_labels.get(sort_clean, "⚖️ оптимальний RALC")

        shown = sorted_offs[:max_offers]
        lines = [
            f"🏆 <b><u>{_esc(query[:65])}</u></b>",
            f"📊 Топ-{len(shown)} ({_esc(ch_title)} · {sort_title})",
        ]
        if med > 0:
            lines.append("")
            lines.append(f"📈 Загальна медіана: <code>{_fmt_uah(med)}</code> · Усього: {len(sorted_offs)} проп.")
        v_banner = self._format_vision_banner(shown)
        if v_banner:
            lines.append(v_banner)
        lines.append("")
        if not shown:
            lines.append("ℹ️ У цьому каналі поки немає пропозицій.")
        else:
            for idx, off in enumerate(shown, start=1):
                lines.append(self._format_offer_line_html(idx, off, median_uah=med))
                lines.append("")

        rows = self._build_channel_filter_rows(ranked, f"chart_all:{tid[:30]}", active_channel=ch_clean)
        rows.append(self._build_sort_mode_row(f"chart_all:{tid[:30]}:{ch_clean[:10]}", active_sort=sort_clean))
        if sorted_offs:
            top_oid = str(sorted_offs[0].get("offer_id") or "")
            if top_oid and len(top_oid) <= 48:
                rows.append(
                    [
                        {"text": "✅ Купив (#1)", "callback_data": f"dec:APPROVE:{top_oid}"},
                        {"text": "🛒 Інший (#2–#10)", "callback_data": f"pickbuy_all:{tid[:34]}:{ch_clean[:10]}"},
                    ]
                )
        rows.append(
            [
                {"text": "🐛 Репорт / Ревʼю", "callback_data": f"report:{tid[:50]}"},
                {"text": "⬅️ До всіх моделей", "callback_data": f"show:{tid[:52]}"},
            ]
        )
        rows.append([{"text": "🛍 Мої товари", "callback_data": "tasks"}])
        await self.send_message(chat_id, "\n".join(lines), parse_mode="HTML", reply_markup={"inline_keyboard": rows})

    async def send_task_card(
        self,
        chat_id: int,
        bundle: dict[str, Any],
        max_offers: int = 10,
        *,
        collapse_all_tiers: bool = False,
    ) -> None:
        """Send ONE clean overview message (no multi-message spam); user drills down on demand via buttons."""
        tid = str(bundle.get("task_id") or (bundle.get("task") or {}).get("task_id") or "")
        if tid and isinstance(bundle.get("task"), dict):
            manifest_task = self._get_task_from_manifest(tid)
            if manifest_task:
                t_dict = bundle["task"]
                for fld in ("channels", "expert_tiers", "tier_summary_uk", "next_tier_benefit_uk", "must_include_any"):
                    if not t_dict.get(fld) and manifest_task.get(fld):
                        t_dict[fld] = manifest_task[fld]
        groups = self._group_offers_by_model(bundle)
        log_file = self.db_path.parent / "logs" / "pipeline_runs.jsonl"
        body_html = self.format_task_results_html(
            bundle,
            max_offers=max_offers,
            collapse_all_tiers=collapse_all_tiers,
            log_path=log_file,
        )
        inline_kb = self._build_task_card_buttons(bundle, collapse_all_tiers=collapse_all_tiers)

        if len(groups) <= 1:
            photo_url, model_label = self._pick_bundle_hero_photo(bundle)
            task = bundle.get("task") or {}
            query = str(task.get("raw_query") or model_label or "Товар")
            if photo_url:
                if len(body_html) <= 950:
                    ok = await self.send_photo(
                        chat_id, photo_url, caption=body_html, parse_mode="HTML", reply_markup=inline_kb
                    )
                    if ok:
                        return
                else:
                    cap = f"🖼 <b>{_esc(model_label or query)}</b>"
                    await self.send_photo(chat_id, photo_url, caption=cap, parse_mode="HTML")

        await self.send_message(chat_id, body_html, parse_mode="HTML", reply_markup=inline_kb)

    @staticmethod
    def _compact_task_label(raw_query: str, max_len: int = 34, short_label: str = "") -> str:
        """Turn a task into a crisp button title using declarative `short_label` or generic smart truncation."""
        explicit = re.sub(r"\s+", " ", (short_label or "").strip())
        if explicit:
            if len(explicit) > max_len:
                return explicit[: max_len - 1].rstrip() + "…"
            return explicit
        q = (raw_query or "").strip()
        if not q:
            return "Товар"
        # Generic cleanup: strip everything after ':' (model brand lists) and parenthetical notes
        head = q.split(":", 1)[0].strip()
        head = re.sub(r"\([^)]*\)", "", head).strip()
        head = re.sub(r"\s+", " ", head).strip(" -–—,./")
        if len(head) > max_len:
            head = head[: max_len - 1].rstrip() + "…"
        return head or q[:max_len]

    async def send_tasks_menu(self, chat_id: int) -> None:
        manifest = self._load_tasks_manifest()
        tasks = manifest.get("tasks") or []
        if not tasks:
            await self.send_message(
                chat_id,
                "🛍 <b>Ваш список покупок порожній</b>\n\nНатисніть «➕ Додати товар» або просто напишіть назву товару в чат.",
                parse_mode="HTML",
                reply_markup=MAIN_MENU_KEYBOARD,
            )
            return

        inline_rows: list[list[dict[str, str]]] = []
        lines = [
            f"🛍 <b>Ваші товари ({len(tasks)})</b>",
            "Натисніть на назву товару, щоб відкрити тири й ціни, або одразу запустіть <b>⚡ Швидку</b> / <b>🎯 Снайпер</b>:\n",
        ]
        for idx, t in enumerate(tasks[:15], start=1):
            tid = str(t.get("task_id") or "")
            raw_q = str(t.get("raw_query") or tid)
            short_label = self._compact_task_label(raw_q, max_len=34, short_label=str(t.get("short_label") or ""))
            bundle = self._get_bundle_from_db(tid)
            has_offers = bool(bundle and (bundle.get("ranked_offers") or []))
            if has_offers:
                top = bundle["ranked_offers"][0]
                min_p = round(float((top.get("landed_cost") or {}).get("realistic_landed_uah") or 0))
                offers_cnt = len(bundle["ranked_offers"])
                btn_text = f"✅ {short_label} · {_fmt_uah(min_p)} ({offers_cnt})"
                lines.append(f"{idx}. <b>{_esc(short_label)}</b> — від <code>{_fmt_uah(min_p)}</code> ({offers_cnt} проп.)")
            else:
                btn_text = f"🔎 {short_label}"
                lines.append(f"{idx}. <b>{_esc(short_label)}</b> — <i>ще не перевіряли</i>")

            # Full-width title button (100% width so name is never crushed)
            inline_rows.append([{"text": btn_text[:60], "callback_data": f"show:{tid[:52]}"}])
            # Compact 2-button action pair right under the item
            second_btn = (
                {"text": "🎯 Снайпер", "callback_data": f"sniper_open:{tid[:45]}"}
                if has_offers
                else {"text": "🔬 Глибока", "callback_data": f"harvest:{tid[:50]}"}
            )
            inline_rows.append(
                [
                    {"text": "⚡ Швидка", "callback_data": f"harvest_fast:{tid[:45]}"},
                    second_btn,
                ]
            )

        inline_rows.append(
            [
                {"text": "⚡ Швидка (усі)", "callback_data": "harvest_fast_all"},
                {"text": "🔬 Глибока AI (усі)", "callback_data": "harvest_all"},
            ]
        )
        inline_rows.append([{"text": "➕ Додати товар", "callback_data": "add_prompt"}])
        await self.send_message(
            chat_id,
            "\n".join(lines),
            parse_mode="HTML",
            reply_markup={"inline_keyboard": inline_rows},
        )

    def _add_task(self, raw_query: str) -> dict[str, Any]:
        manifest = self._load_tasks_manifest()
        slug = re.sub(r"[^a-zA-Z0-9]+", "_", raw_query.lower()).strip("_")[:24] or "item"
        short_h = hashlib.sha1(raw_query.encode("utf-8")).hexdigest()[:6]
        task_id = f"TG-{slug.upper()}-{short_h.upper()}"
        new_task = {
            "task_id": task_id,
            "raw_query": raw_query.strip(),
            "canonical_mpns": [],
            "queries_i18n": {"uk": raw_query.strip(), "en": raw_query.strip()},
            "category": "general",
            "allowed_conditions": ["brand_new", "open_box"],
            "estimated_weight_kg": 1.0,
            "customs_mode": "standard_150eur",
            "channels": ["aliexpress", "prom", "rozetka", "hotline", "amazon_de"],
        }
        tasks = manifest.setdefault("tasks", [])
        tasks.append(new_task)
        self._save_tasks_manifest(manifest)
        return new_task

    async def _add_task_smart(self, raw_query: str) -> dict[str, Any]:
        manifest = self._load_tasks_manifest()
        slug = re.sub(r"[^a-zA-Z0-9]+", "_", raw_query.lower()).strip("_")[:24] or "item"
        short_h = hashlib.sha1(raw_query.encode("utf-8")).hexdigest()[:6]
        task_id = f"TG-{slug.upper()}-{short_h.upper()}"
        devices_path = str(self.tasks_path.parent / "my_devices.json")
        compiled, _mode = await compile_new_task_from_prompt(
            raw_query,
            task_id=task_id,
            devices_path=devices_path,
        )
        tasks = manifest.setdefault("tasks", [])
        tasks.append(compiled)
        self._save_tasks_manifest(manifest)
        return compiled

    async def _send_interview_step(self, chat_id: int, sess: dict[str, Any]) -> None:
        interview = sess.get("interview") or {}
        questions = interview.get("questions") or []
        q_idx = int(sess.get("q_idx") or 0)
        if q_idx >= len(questions):
            await self._finalize_interview_passport(chat_id, sess)
            return

        q = questions[q_idx]
        q_txt = str(q.get("question_uk") or "").strip()
        opts = [str(o).strip() for o in (q.get("options_uk") or []) if str(o).strip()][:4]
        opt_letters = ("а", "б", "в", "г")

        lines: list[str] = []
        if q_idx == 0:
            lines.append("🧠 <b>AI-Архітектор: уточнюємо задачу</b>")
            model_used = str(sess.get("interview_model") or "").strip()
            if model_used:
                lines.append(f"<i>Модель: {_esc(model_used)}</i>")
            goal = str(interview.get("understood_goal_uk") or "").strip()
            if goal:
                lines.append(f"\n🎯 {_esc(goal)}")
            prelim = interview.get("preliminary_models") or []
            if prelim:
                lines.append(f"🔎 <i>Орієнтири:</i> <code>{_esc(', '.join(str(m) for m in prelim[:5]))}</code>")
            lines.append("")

        q_block = f"<b>Питання {q_idx + 1}/{len(questions)}:</b> {_esc(q_txt)}"
        if opts:
            q_block += "\n" + "\n".join(f"  {opt_letters[i]}) {_esc(o)}" for i, o in enumerate(opts))
        lines.append(f"<blockquote>{q_block}</blockquote>")
        lines.append("\n<i>Оберіть варіант кнопкою нижче або напишіть свою відповідь текстом 👇</i>")

        kb_rows: list[list[dict[str, str]]] = []
        for i, opt in enumerate(opts):
            btn_lbl = f"{opt_letters[i]}) {opt}"
            kb_rows.append([{"text": btn_lbl[:60], "callback_data": f"add_q_opt:{q_idx}:{i}"}])
        kb_rows.append([{"text": "✍️ Свій варіант (написати текстом)", "callback_data": f"add_q_custom:{q_idx}"}])
        kb_rows.append(
            [
                {"text": "⏭ Пропустити інтерв'ю", "callback_data": "add_skip_interview"},
                {"text": "❌ Скасувати", "callback_data": "add_cancel"},
            ]
        )
        await self.send_message(
            chat_id,
            "\n".join(lines),
            parse_mode="HTML",
            reply_markup={"inline_keyboard": kb_rows},
        )

    async def _finalize_interview_passport(self, chat_id: int, sess: dict[str, Any]) -> None:
        raw_text = str(sess.get("raw_text") or "")
        qa_answers = list(sess.get("qa_answers") or [])
        extra = str(sess.get("extra_refine") or "").strip()
        merged_answers = "\n".join(qa_answers + ([f"Додаткові правки: {extra}"] if extra else [])).strip()
        sess["answers"] = merged_answers
        await self.send_message(
            chat_id,
            "🧠 <b>Обдумую ваші відповіді й формую запити під кожен магазин</b> (локальний thinking, ~30–90 с)…",
            parse_mode="HTML",
        )
        slug = re.sub(r"[^a-zA-Z0-9]+", "_", raw_text.lower()).strip("_")[:24] or "item"
        short_h = hashlib.sha1(raw_text.encode("utf-8")).hexdigest()[:6]
        tid = str(sess.get("task_id") or f"TG-{slug.upper()}-{short_h.upper()}")
        sess["task_id"] = tid
        compiled, model_used = await compile_task_from_interview(
            raw_text,
            sess.get("interview") or {},
            merged_answers,
            task_id=tid,
            devices_path=str(self.tasks_path.parent / "my_devices.json"),
        )
        sess["compiled_task"] = compiled
        sess["stage"] = "awaiting_confirm"
        preview_html = format_passport_preview_html(compiled, model_used=model_used)
        await self.send_message(
            chat_id,
            preview_html,
            parse_mode="HTML",
            reply_markup={
                "inline_keyboard": [
                    [{"text": "✅ Зберегти і в роботу", "callback_data": "add_confirm"}],
                    [
                        {"text": "💬 Доуточнити ще", "callback_data": "add_refine_more"},
                        {"text": "❌ Скасувати", "callback_data": "add_cancel"},
                    ],
                ]
            },
        )

    @staticmethod
    def _resolve_harvest_pages(task_obj: Optional[dict[str, Any]] = None) -> int:
        env_raw = os.environ.get("OMNI_HARVEST_PAGES", "").strip()
        if env_raw.isdigit():
            return max(1, min(5, int(env_raw)))
        if task_obj:
            explicit = task_obj.get("max_pages")
            if explicit is not None:
                try:
                    return max(1, min(5, int(explicit)))
                except (TypeError, ValueError):
                    pass
            try:
                from omni_agent.core.research_scheduler import ResearchTier, compute_research_tier

                tier_cfg = compute_research_tier(task_obj.get("max_budget_uah"))
                if tier_cfg.tier == ResearchTier.L_MARATHON:
                    return 3
                if tier_cfg.tier == ResearchTier.M_STANDARD:
                    return 2
            except Exception:
                pass
        return 1

    async def _build_local_ai_diag_html(self) -> str:
        """One-tap diagnostic of Ollama models, battery guard, SQLite AI caches, and ResearchJobQueue."""
        from omni_agent.core.jury_verifier import check_battery_guard
        from omni_agent.core.research_scheduler import ResearchJobQueue

        ollama_base = (os.environ.get("OMNI_LOCAL_VERIFIER_URL") or "").strip().rstrip("/")
        jev_model = (os.environ.get("OMNI_JEV_MODEL") or "gemma4:e2b").strip()
        risk_model = (os.environ.get("OMNI_RISK_JEV_MODEL") or jev_model).strip()
        vision_model = (os.environ.get("OMNI_VISION_MODEL") or "gemma4:e4b").strip()

        lines = ["🧪 <b>Діагностика локального AI-стеку (Sprint 13)</b>\n"]

        # 1. Ollama availability & installed models
        if not ollama_base:
            lines.append("• <b>Ollama:</b> ⚪ Не налаштовано (<code>OMNI_LOCAL_VERIFIER_URL</code> порожній)")
        else:
            try:
                async with httpx.AsyncClient(timeout=4.0, transport=self.transport) as client:
                    resp = await client.get(f"{ollama_base}/api/tags")
                    resp.raise_for_status()
                    payload = resp.json()
                models = [str(m.get("name") or "") for m in (payload.get("models") or []) if m.get("name")]
                has_jev = any(jev_model in m for m in models)
                has_vis = any(vision_model in m for m in models)
                lines.append(f"• <b>Ollama ({_esc(ollama_base)}):</b> 🟢 Онлайн ({len(models)} мод.)")
                lines.append(
                    f"  ├ Jev / Risk-Jev (<code>{_esc(jev_model)}</code> / <code>{_esc(risk_model)}</code>): "
                    + ("✅ готово" if has_jev else "⚠️ не завантажено")
                )
                lines.append(
                    f"  └ Vision Judge (<code>{_esc(vision_model)}</code>): "
                    + ("✅ готово" if has_vis else "⚠️ не завантажено")
                )
            except Exception as exc:
                lines.append(
                    f"• <b>Ollama ({_esc(ollama_base)}):</b> 🔴 Офлайн / недоступний "
                    f"(<i>{_esc(type(exc).__name__)}</i>) — працює fail-open"
                )

        # 2. Blackout-Aware Power Manager
        try:
            from omni_agent.core.power_manager import BlackoutPowerManager, read_system_power_status

            reading = self._power_reader() if callable(self._power_reader) else read_system_power_status()
            with BlackoutPowerManager(
                db_path=self.db_path,
                reader=(self._power_reader if callable(self._power_reader) else None),
                ollama_transport=self.transport,
            ) as pm:
                p_prof, _ = pm.evaluate(reading)
                p_st = pm.get_state()
            pct_str = f"{reading.battery_pct}%" if reading.battery_pct is not None else "AC"
            src_str = "🔌 мережа" if reading.on_ac else "🔋 батарея"
            lock_str = " · 🔒 recharge_lock" if p_st.get("recharge_lock") else ""
            lines.append(
                f"• <b>Живлення:</b> {_esc(p_prof.label_uk)} ({src_str}, {pct_str}{lock_str}) · "
                f"threads={p_prof.ollama_threads}, vision={p_prof.vision_slots}"
            )
        except Exception:
            batt_ok, batt_msg = check_battery_guard(min_battery_pct=25)
            allow_batt = os.environ.get("OMNI_ALLOW_BATTERY_AI", "0").strip().lower() in ("1", "true", "yes")
            b_icon = "🔋🟢" if batt_ok else ("🔋🟡 (примусово)" if allow_batt else "🔋🔴 (пауза AI)")
            lines.append(f"• <b>Живлення:</b> {b_icon} {_esc(batt_msg)}")

        # 3. SQLite verification caches
        import sqlite3 as _sqlite3

        counts: dict[str, int] = {}
        if self.db_path.exists():
            try:
                conn = _sqlite3.connect(str(self.db_path))
                for tbl in ("offer_verifications", "offer_risk_verdicts", "vision_verdicts"):
                    try:
                        cur = conn.execute(f"SELECT COUNT(*) FROM {tbl}")
                        counts[tbl] = int(cur.fetchone()[0])
                    except Exception:
                        counts[tbl] = 0
                conn.close()
            except Exception:
                pass
        lines.append(
            f"• <b>Кеш вердиктів:</b> Jury={counts.get('offer_verifications', 0)} · "
            f"Risk={counts.get('offer_risk_verdicts', 0)} · Vision={counts.get('vision_verdicts', 0)}"
        )

        # 4. ResearchJobQueue status
        try:
            with ResearchJobQueue(db_path=self.db_path) as q:
                jobs = q.list_jobs()
            if jobs:
                by_status: dict[str, int] = {}
                for j in jobs:
                    st = str(j.get("status") or "UNKNOWN")
                    by_status[st] = by_status.get(st, 0) + 1
                summary = ", ".join(f"{k}={v}" for k, v in sorted(by_status.items()))
                lines.append(f"• <b>Фонова черга хвиль:</b> {len(jobs)} ({_esc(summary)})")
            else:
                lines.append("• <b>Фонова черга хвиль:</b> порожня")
        except Exception:
            pass

        pages_env = os.environ.get("OMNI_HARVEST_PAGES", "").strip() or "авто за бюджетом (1–3)"
        bg_flag = os.environ.get("OMNI_ENABLE_BG_RESEARCH", "0").strip().lower() in ("1", "true", "yes")
        lines.append(f"• <b>Глибина сторінок:</b> {_esc(pages_env)} · <b>Фоновий марафон:</b> {'🟢 увімк.' if bg_flag else '⚪ вимк.'}")

        # 5. Chrome Hub profile diagnostic
        prof_raw = (os.environ.get("OMNI_CHROME_PROFILE_DIR") or "data/chrome_profile").strip()
        prof_path = Path(prof_raw).expanduser()
        chrome_line = ""
        try:
            from omni_agent.core.chrome_hub import inspect_chrome_profile

            try:
                info = inspect_chrome_profile(prof_path)
            except TypeError:
                info = inspect_chrome_profile()
            if isinstance(info, str) and info.strip():
                chrome_line = f"• <b>Chrome-профіль:</b> {_esc(info.strip())}"
            elif isinstance(info, dict):
                summary = str(info.get("summary_uk") or info.get("status_uk") or "").strip()
                if summary:
                    chrome_line = f"• <b>Chrome-профіль:</b> {_esc(summary)}"
                else:
                    exists = bool(info.get("exists", prof_path.is_dir()))
                    cdp_on = bool(info.get("cdp_running") or info.get("cdp_ready"))
                    sites = info.get("logged_in_sites") or info.get("sites") or []
                    sites_s = f" · сайти: {', '.join(str(s) for s in sites[:4])}" if sites else ""
                    cdp_s = " · CDP 🟢" if cdp_on else ""
                    icon = "🟢 готовий" if exists else "⚪ не створено"
                    chrome_line = f"• <b>Chrome-профіль:</b> {icon}{_esc(cdp_s)}{_esc(sites_s)}"
            elif info is not None:
                summary = str(getattr(info, "summary_uk", "") or getattr(info, "status_uk", "") or "").strip()
                if summary:
                    chrome_line = f"• <b>Chrome-профіль:</b> {_esc(summary)}"
        except Exception:
            pass
        if not chrome_line:
            icon = "🟢 знайдено" if prof_path.is_dir() else "⚪ не створено"
            chrome_line = f"• <b>Chrome-профіль:</b> {icon} (<code>{_esc(str(prof_path))}</code>)"
        lines.append(chrome_line)

        return "\n".join(lines)

    def _enqueue_harvest(
        self,
        chat_id: int,
        *,
        filter_task_id: Optional[str] = None,
        override_pages: Optional[int] = None,
        custom_manifest_path: Optional[Path] = None,
        silent_no_change: bool = False,
        fast_scout: bool = False,
        only_channel: Optional[str] = None,
        wide_scout: Optional[bool] = None,
        label: str = "",
    ) -> tuple[int, bool]:
        """
        Enqueue a harvest job into the sequential FIFO queue.
        Returns (queue_pos, already_queued):
          - queue_pos == 0 -> started immediately
          - queue_pos >= 1 -> queued behind active job(s)
        """
        ch_clean = (only_channel or "").strip().lower() or None
        dedup_key = (
            int(chat_id),
            str(filter_task_id or ""),
            bool(fast_scout),
            ch_clean,
            wide_scout,
            str(custom_manifest_path or ""),
        )
        for idx, existing in enumerate(self._harvest_queue, start=1):
            if existing.get("dedup_key") == dedup_key:
                return idx, True

        job_label = label.strip() or (
            self._compact_task_label(self._find_task_label(filter_task_id), max_len=28)
            if filter_task_id
            else "усі товари"
        )
        if ch_clean:
            job_label = f"{job_label} ({ch_clean})"
        mode_icon = "⚡" if fast_scout else "🔬"
        job = {
            "dedup_key": dedup_key,
            "chat_id": int(chat_id),
            "filter_task_id": filter_task_id,
            "override_pages": override_pages,
            "custom_manifest_path": custom_manifest_path,
            "silent_no_change": silent_no_change,
            "fast_scout": fast_scout,
            "only_channel": ch_clean,
            "wide_scout": wide_scout,
            "label": f"{mode_icon} {job_label}",
        }
        running = self._harvest_task is not None and not self._harvest_task.done()
        self._harvest_queue.append(job)
        if not running:
            self._stop_requested = False
            self._harvest_task = asyncio.create_task(self._drain_harvest_queue())
            return 0, False
        return len(self._harvest_queue), False

    async def _drain_harvest_queue(self) -> None:
        while self._harvest_queue and not self._stop_requested:
            job = self._harvest_queue.pop(0)
            self._current_harvest_label = str(job.get("label") or "")
            try:
                await self._run_harvest_background(
                    job["chat_id"],
                    filter_task_id=job["filter_task_id"],
                    override_pages=job["override_pages"],
                    custom_manifest_path=job["custom_manifest_path"],
                    silent_no_change=job["silent_no_change"],
                    fast_scout=job["fast_scout"],
                    only_channel=job["only_channel"],
                    wide_scout=job["wide_scout"],
                )
            except Exception:
                pass
            finally:
                self._current_harvest_label = ""
            if self._stop_requested:
                self._harvest_queue.clear()
                break

    async def _run_harvest_background(
        self,
        chat_id: int,
        filter_task_id: Optional[str] = None,
        *,
        override_pages: Optional[int] = None,
        custom_manifest_path: Optional[Path] = None,
        silent_no_change: bool = False,
        fast_scout: bool = False,
        only_channel: Optional[str] = None,
        wide_scout: Optional[bool] = None,
    ) -> list[dict[str, Any]]:
        import time as _time

        self._stop_requested = False
        started_ts = _time.monotonic()
        status_msg_id: Optional[int] = None
        ch_clean = (only_channel or "").strip().lower()
        use_wide_scout = (fast_scout and not ch_clean) if wide_scout is None else bool(wide_scout)
        ch_tag = f" ({CHANNEL_LABELS.get(ch_clean, ch_clean.upper())})" if ch_clean else ""
        if fast_scout and not use_wide_scout and not ch_clean:
            mode_tag = "➕ Розширення тирів (бренди)"
        else:
            mode_tag = ("⚡ Швидка розвідка" if fast_scout else "🔬 Глибока перевірка (AI)") + ch_tag
        label_short = _esc(self._find_task_label(filter_task_id)[:55]) if filter_task_id else "усіх товарів"

        async def _update_status(line: str) -> None:
            nonlocal status_msg_id
            if silent_no_change:
                return
            elapsed = round(_time.monotonic() - started_ts)
            text = f"{mode_tag} · <b>{label_short}</b>\n{line}\n<i>Минуло: {elapsed} с</i>"
            if status_msg_id is None:
                status_msg_id = await self.send_status_message(chat_id, text, parse_mode="HTML")
            else:
                await self.edit_message_text(chat_id, status_msg_id, text, parse_mode="HTML")

        try:
            tasks_arg = custom_manifest_path or self.tasks_path
            selected_task: Optional[dict[str, Any]] = None
            if custom_manifest_path is not None and custom_manifest_path.exists():
                try:
                    cm = json.loads(custom_manifest_path.read_text(encoding="utf-8"))
                    cm_tasks = cm.get("tasks") or []
                    if cm_tasks:
                        selected_task = dict(cm_tasks[0])
                except Exception:
                    pass
            if filter_task_id and custom_manifest_path is None:
                manifest = self._load_tasks_manifest()
                matched = [t for t in manifest.get("tasks", []) if t.get("task_id") == filter_task_id]
                if not matched:
                    if not silent_no_change:
                        await self.send_message(
                            chat_id,
                            "😕 Цей товар не знайдено у списку. Можливо, його вже видалили.",
                            reply_markup=MAIN_MENU_KEYBOARD,
                        )
                    return []
                task_payload = dict(matched[0])
                if ch_clean:
                    task_payload["channels"] = [ch_clean]
                selected_task = task_payload
                suffix = f"_{ch_clean}" if ch_clean else ""
                tmp_manifest = self.output_dir / f"_tg_{filter_task_id}{suffix}.json"
                self.output_dir.mkdir(parents=True, exist_ok=True)
                tmp_manifest.write_text(
                    json.dumps({"manifest_version": "1.0", "tasks": [task_payload]}, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                tasks_arg = tmp_manifest

            pages_n = (
                1
                if fast_scout
                else (
                    max(1, min(5, int(override_pages)))
                    if override_pages is not None
                    else self._resolve_harvest_pages(selected_task)
                )
            )
            ch_hint = CHANNEL_LABELS.get(ch_clean, ch_clean.upper()) if ch_clean else "магазинах"
            await _update_status(f"⏳ [1/4] Збираю пропозиції на {_esc(ch_hint)} (стор.: {pages_n})…")
            cmd = [
                sys.executable,
                str(self.harvester_script),
                "--tasks",
                str(tasks_arg),
                "--output-dir",
                str(self.output_dir),
                "--pages",
                str(pages_n),
            ]
            if use_wide_scout:
                cmd.append("--wide-scout")
            if self.use_chrome:
                cmd.append("--chrome")
                prof_raw = (os.environ.get("OMNI_CHROME_PROFILE_DIR") or "data/chrome_profile").strip()
                prof_path = Path(prof_raw).expanduser()
                if prof_path.is_dir():
                    cmd.extend(["--chrome-profile", str(prof_path.resolve())])
            if os.environ.get("OMNI_INTERACTIVE_BROWSER", "0").strip().lower() in ("1", "true", "yes", "on"):
                cmd.append("--interactive-browser")

            child_env = {
                **os.environ,
                "PYTHONUTF8": "1",
                "PYTHONIOENCODING": "utf-8",
            }
            self._active_proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=child_env,
            )

            pause_sig_path = Path(os.environ.get("OMNI_CAPTCHA_PAUSE_SIGNAL") or "data/captcha_pause.json")
            watcher_stop = asyncio.Event()

            async def _watch_captcha_pause() -> None:
                notified_key = ""
                while not watcher_stop.is_set():
                    try:
                        if pause_sig_path.exists():
                            sig = json.loads(pause_sig_path.read_text(encoding="utf-8"))
                            sig_key = f"{sig.get('channel')}|{sig.get('started_at')}"
                            if sig.get("status") == "WAITING_FOR_HUMAN" and sig_key != notified_key:
                                notified_key = sig_key
                                ch_n = CHANNEL_LABELS.get(str(sig.get("channel") or "").lower(), str(sig.get("channel") or ""))
                                await self.send_message(
                                    chat_id,
                                    f"⏸ <b>Потрібна капча / вхід на {_esc(ch_n)}</b>\n"
                                    "Відкрийте вікно <b>Chrome</b> на ноутбуці й пройдіть перевірку — "
                                    "щойно з'являться товари, бот сам забере сторінку (без Ctrl+S) і продовжить пошук!",
                                    parse_mode="HTML",
                                )
                        elif notified_key:
                            ch_prev = notified_key.split("|", 1)[0]
                            notified_key = ""
                            ch_n = CHANNEL_LABELS.get(ch_prev.lower(), ch_prev)
                            await self.send_message(
                                chat_id,
                                f"✅ <b>Капчу на {_esc(ch_n)} пройдено</b> — забираю результати і продовжую!",
                                parse_mode="HTML",
                            )
                    except Exception:
                        pass
                    try:
                        await asyncio.wait_for(watcher_stop.wait(), timeout=2.0)
                    except asyncio.TimeoutError:
                        pass

            watcher_task = asyncio.create_task(_watch_captcha_pause())
            try:
                out_text, _ = await asyncio.to_thread(self._active_proc.communicate)
                rc = self._active_proc.returncode
                self._active_proc = None
            finally:
                watcher_stop.set()
                try:
                    await watcher_task
                except Exception:
                    pass
            try:
                from omni_agent.core.pipeline_telemetry import sanitize_harvester_log_tail

                self._last_harvester_log_tail = sanitize_harvester_log_tail(out_text or "", max_lines=25)
            except Exception:
                self._last_harvester_log_tail = []

            if rc != 0:
                friendly_msg, detail = _diagnose_harvest_error(rc, out_text, stopped_by_user=self._stop_requested)
                now_str = datetime.now(timezone.utc).strftime("%H:%M UTC")
                self._last_run_summary = f"{friendly_msg} ({now_str})"
                if not silent_no_change:
                    body = f"{_esc(friendly_msg)}"
                    if detail:
                        body += f"\n\n<i>Причина: {_esc(detail)}</i>"
                    retry_cb = f"harvest:{filter_task_id[:50]}" if filter_task_id else "harvest_all"
                    await self.send_message(
                        chat_id,
                        body,
                        parse_mode="HTML",
                        reply_markup={
                            "inline_keyboard": [
                                [
                                    {"text": "🔄 Спробувати ще раз", "callback_data": retry_cb},
                                    {"text": "🛍 Мої товари", "callback_data": "tasks"},
                                ]
                            ]
                        },
                    )
                return []

            latest_json = self.output_dir / "latest_relay_result.json"
            now_str = datetime.now(timezone.utc).strftime("%H:%M UTC")
            bundles: list[dict[str, Any]] = []
            if self.run_ingest and latest_json.exists():
                from omni_agent.storage.relay_ingest import ingest_relay_file

                raw_count_hint = ""
                try:
                    raw_j = json.loads(latest_json.read_text(encoding="utf-8"))
                    total_raw = sum(len(t.get("offers") or []) for t in (raw_j.get("tasks") or []))
                    raw_count_hint = f" (зібрано {total_raw} проп.)"
                except Exception:
                    pass
                await _update_status(f"📦 [2/4] Харвест завершено{raw_count_hint}. Запускаю фільтри й аналіз…")

                bundles = await ingest_relay_file(
                    latest_json,
                    db_path=self.db_path,
                    skip_local_ai=fast_scout,
                    progress_callback=(None if silent_no_change else _update_status),
                )
                total_elapsed = round(_time.monotonic() - started_ts)
                total_final = sum(len(b.get("ranked_offers") or []) for b in bundles)
                await _update_status(f"✅ Готово за {total_elapsed} с! Відібрано {total_final} пропозицій.")
                self._last_run_summary = (
                    f"✅ {'Швидка розвідка' if fast_scout else 'Оновлено ціни'} для {len(bundles)} товар(ів) "
                    f"о {now_str} (стор.: {pages_n}, {total_elapsed}с)"
                )
                # Sprint 24: Instant super-deal alerts (>=45% off on trusted channels, size-checked)
                await self._dispatch_instant_super_deals(chat_id, bundles)
                if not silent_no_change:
                    for b in bundles[:6]:
                        await self.send_task_card(chat_id, b, max_offers=10)
                        b_ranked = b.get("ranked_offers") or []
                        if not b_ranked:
                            continue
                        if ch_clean:
                            # Single-channel manual scan -> immediately roll out Top-10 of that channel
                            await self.send_all_models_chart(
                                chat_id,
                                b,
                                channel=ch_clean,
                                sort_mode="ralc",
                                max_offers=10,
                            )
                        elif not fast_scout:
                            # Detailed / Sniper search -> automatically roll out Top-10 overall + Top-10 per scanned channel
                            await self.send_all_models_chart(
                                chat_id,
                                b,
                                channel="all",
                                sort_mode="ralc",
                                max_offers=10,
                            )
                            present_order = [c for c, _ in self._channel_counts(b_ranked)]
                            scanned_chs = [
                                str(c).strip().lower()
                                for c in ((selected_task or {}).get("channels") or (b.get("task") or {}).get("channels") or [])
                                if str(c).strip()
                            ]
                            ordered_chs = [c for c in scanned_chs if c in present_order] + [
                                c for c in present_order if c not in scanned_chs
                            ]
                            if len(ordered_chs) >= 2:
                                for scanned_ch in ordered_chs:
                                    await self.send_all_models_chart(
                                        chat_id,
                                        b,
                                        channel=scanned_ch,
                                        sort_mode="ralc",
                                        max_offers=10,
                                    )
            else:
                self._last_run_summary = f"✅ Пошук цін завершено о {now_str}"
                if not silent_no_change:
                    await self.send_message(chat_id, self._last_run_summary, reply_markup=MAIN_MENU_KEYBOARD)

            send_catalog_html = os.environ.get("OMNI_SEND_CATALOG_HTML", "0").strip().lower() in (
                "1", "true", "yes"
            )
            catalog_html = self.output_dir / "CATALOG_REPORT.html"
            if send_catalog_html and catalog_html.exists() and not silent_no_change:
                await self.send_document(chat_id, catalog_html, caption="📦 Повний каталог знайдених пропозицій")
            return bundles
        except Exception as exc:
            self._active_proc = None
            if not silent_no_change:
                await self.send_message(
                    chat_id,
                    f"😕 Щось пішло не так під час пошуку цін.\n<i>{_esc(type(exc).__name__)}: {_esc(exc)}</i>",
                    parse_mode="HTML",
                    reply_markup=MAIN_MENU_KEYBOARD,
                )
            return []

    async def handle_callback(
        self,
        chat_id: int,
        callback_id: str,
        data: str,
        *,
        message_id: Optional[int] = None,
    ) -> None:
        if not self.is_authorized(chat_id):
            await self.answer_callback(callback_id, "⛔ Доступ заборонено")
            return

        if data.startswith("sniper_open:"):
            tid_req = data.split(":", 1)[1].strip()
            task_obj = self._get_task_from_manifest(tid_req)
            if task_obj is None and tid_req:
                for t in self._load_tasks_manifest().get("tasks") or []:
                    cand_tid = str(t.get("task_id") or "")
                    if cand_tid.startswith(tid_req):
                        task_obj = dict(t)
                        tid_req = cand_tid
                        break
            tid = str((task_obj or {}).get("task_id") or tid_req)
            bundle = self._get_bundle_from_db(tid)
            groups = self._group_offers_by_model(bundle) if bundle is not None else []

            models: list[dict[str, Any]] = []
            task_ctx = task_obj or ((bundle or {}).get("task") if bundle else {}) or {}
            if groups:
                tier_rank = {"S": 0, "A": 1, "B": 2, "C": 3, "D": 4}
                enriched_models: list[tuple[int, float, int, dict[str, Any]]] = []
                for idx_g, g in enumerate(groups[:10]):
                    exp = self._group_expert_info(g, task_ctx)
                    tier = str(exp.get("expert_tier") or "").upper()
                    exp_sc = float(exp.get("expert_score") or 0.0)
                    full_name = str(g.get("display_name") or "Модель").strip()
                    clean_name = self._clean_model_name(full_name, max_len=28)
                    enriched_models.append(
                        (
                            tier_rank.get(tier, 9),
                            -exp_sc,
                            idx_g,
                            {
                                "name": clean_name,
                                "full_name": full_name,
                                "tier": tier,
                                "min_uah": float(g.get("min_uah") or 0.0),
                                "canonical_id": str(g.get("canonical_id") or ""),
                            },
                        )
                    )
                enriched_models.sort(key=lambda item: (item[0], item[1], item[2]))
                models = [item[3] for item in enriched_models]
            else:
                for mpn in (task_ctx.get("canonical_mpns") or [])[:10]:
                    s_mpn = str(mpn).strip()
                    if s_mpn:
                        models.append(
                            {
                                "name": self._clean_model_name(s_mpn, max_len=28),
                                "full_name": s_mpn,
                                "tier": "",
                                "min_uah": 0.0,
                                "canonical_id": "",
                            }
                        )

            if not models:
                await self.answer_callback(callback_id, "Спочатку зберіть моделі через швидку розвідку")
                return

            sa_idxs = [i for i, m in enumerate(models) if m.get("tier") in {"S", "A"}]
            pre_models = set(sa_idxs) if sa_idxs else set(range(min(2, len(models))))

            raw_channels = list(task_ctx.get("channels") or [])
            if not raw_channels and bundle:
                raw_channels = [ch for ch, _ in self._channel_counts(bundle.get("ranked_offers") or [])]
            if not raw_channels:
                raw_channels = ["aliexpress", "prom", "rozetka", "amazon_de"]
            channels: list[str] = []
            seen_ch: set[str] = set()
            for ch in raw_channels:
                c_low = str(ch).strip().lower()
                if c_low and c_low not in seen_ch:
                    seen_ch.add(c_low)
                    channels.append(c_low)

            session: dict[str, Any] = {
                "task_id": tid,
                "raw_query": str(task_ctx.get("raw_query") or tid),
                "models": models,
                "selected_models": pre_models,
                "channels": channels,
                "selected_channels": set(channels),
                "message_id": None,
            }
            self._sniper_sessions[chat_id] = session
            await self.answer_callback(callback_id)
            sel_text, sel_kb = self._format_sniper_selector(session)
            sent_mid = await self.send_status_message(chat_id, sel_text, parse_mode="HTML", reply_markup=sel_kb)
            if sent_mid is not None:
                session["message_id"] = sent_mid
            return

        if data.startswith("sniper_m:"):
            session = self._sniper_sessions.get(chat_id)
            if not session:
                await self.answer_callback(callback_id, "Сесія снайпера застаріла. Відкрийте картку ще раз.")
                return
            idx_str = data.split(":", 1)[1].strip()
            if not idx_str.isdigit():
                await self.answer_callback(callback_id, "Некоректний індекс моделі")
                return
            idx = int(idx_str)
            models = session.get("models") or []
            if not (0 <= idx < len(models)):
                await self.answer_callback(callback_id, "Модель не знайдено")
                return
            sel_models: set[int] = session.setdefault("selected_models", set())
            if idx in sel_models:
                sel_models.discard(idx)
            else:
                sel_models.add(idx)
            await self.answer_callback(callback_id)
            sel_text, sel_kb = self._format_sniper_selector(session)
            target_mid = message_id or session.get("message_id")
            if target_mid:
                session["message_id"] = int(target_mid)
                await self.edit_message_text(chat_id, int(target_mid), sel_text, parse_mode="HTML", reply_markup=sel_kb)
            else:
                await self.send_message(chat_id, sel_text, parse_mode="HTML", reply_markup=sel_kb)
            return

        if data.startswith("sniper_c:"):
            session = self._sniper_sessions.get(chat_id)
            if not session:
                await self.answer_callback(callback_id, "Сесія снайпера застаріла. Відкрийте картку ще раз.")
                return
            ch = data.split(":", 1)[1].strip().lower()
            if ch not in (session.get("channels") or []):
                await self.answer_callback(callback_id, "Канал не знайдено")
                return
            sel_chs: set[str] = session.setdefault("selected_channels", set())
            if ch in sel_chs:
                sel_chs.discard(ch)
            else:
                sel_chs.add(ch)
            await self.answer_callback(callback_id)
            sel_text, sel_kb = self._format_sniper_selector(session)
            target_mid = message_id or session.get("message_id")
            if target_mid:
                session["message_id"] = int(target_mid)
                await self.edit_message_text(chat_id, int(target_mid), sel_text, parse_mode="HTML", reply_markup=sel_kb)
            else:
                await self.send_message(chat_id, sel_text, parse_mode="HTML", reply_markup=sel_kb)
            return

        if data == "sniper_go":
            session = self._sniper_sessions.get(chat_id)
            if not session:
                await self.answer_callback(callback_id, "Сесія снайпера застаріла. Відкрийте картку ще раз.")
                return
            sel_m_idxs = sorted(i for i in (session.get("selected_models") or set()) if 0 <= i < len(session.get("models") or []))
            sel_channels = [c for c in (session.get("channels") or []) if c in (session.get("selected_channels") or set())]
            if not sel_m_idxs:
                await self.answer_callback(callback_id, "⚠️ Оберіть хоча б 1 модель")
                return
            if not sel_channels:
                await self.answer_callback(callback_id, "⚠️ Оберіть хоча б 1 канал")
                return

            tid = str(session.get("task_id") or "")
            models = session.get("models") or []
            selected_model_names = [str(models[i].get("full_name") or models[i].get("name") or "") for i in sel_m_idxs]
            base_task = self._get_task_from_manifest(tid) or {
                "task_id": tid,
                "raw_query": str(session.get("raw_query") or tid),
            }

            sniper_task: Optional[dict[str, Any]] = None
            try:
                from omni_agent.core.market_radar import build_sniper_task

                try:
                    sniper_task = build_sniper_task(
                        base_task,
                        selected_models=selected_model_names,
                        selected_channels=sel_channels,
                    )
                except TypeError:
                    sniper_task = build_sniper_task(base_task, selected_model_names, sel_channels)
            except Exception:
                sniper_task = None

            if not isinstance(sniper_task, dict):
                sniper_task = dict(base_task)
                sniper_task["task_id"] = tid
                sniper_task["channels"] = list(sel_channels)
                sniper_task["canonical_mpns"] = list(selected_model_names)
                sniper_task["search_queries"] = list(selected_model_names)
                sniper_task["queries_i18n"] = {
                    "uk": " ".join(selected_model_names[:3]) or str(base_task.get("raw_query") or tid),
                    "en": " ".join(selected_model_names[:3]) or str(base_task.get("raw_query") or tid),
                }
                sniper_task["channel_queries"] = {ch: list(selected_model_names) for ch in sel_channels}
                sniper_task["sniper_mode"] = True

            self.output_dir.mkdir(parents=True, exist_ok=True)
            safe_tid = re.sub(r"[^a-zA-Z0-9_.-]+", "_", tid) or "task"
            tmp_manifest = self.output_dir / f"_tg_sniper_{safe_tid}.json"
            tmp_manifest.write_text(
                json.dumps({"manifest_version": "1.0", "tasks": [sniper_task]}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            q_pos, dup = self._enqueue_harvest(
                chat_id,
                filter_task_id=tid,
                custom_manifest_path=tmp_manifest,
                fast_scout=False,
                label=f"🎯 Снайпер: {self._compact_task_label(str(session.get('raw_query') or tid), max_len=24)}",
            )
            if q_pos == 0:
                await self.answer_callback(
                    callback_id,
                    f"🔬 Запускаю снайпер ({len(selected_model_names)} мод. × {len(sel_channels)} кан.)…",
                )
            else:
                note = "вже в черзі" if dup else "додано в чергу"
                await self.answer_callback(callback_id, f"📋 Снайпер {note} (#{q_pos + 1})")
                await self.send_message(
                    chat_id,
                    f"📋 <b>Снайпер {note} (#{q_pos + 1})</b>: {_esc(self._compact_task_label(str(session.get('raw_query') or tid)))}\n"
                    f"<i>Запуститься автоматично після поточного пошуку.</i>",
                    parse_mode="HTML",
                )
            return

        if data == "diag_ai":
            await self.answer_callback(callback_id, "🧪 Перевіряю локальний AI…")
            diag_html = await self._build_local_ai_diag_html()
            await self.send_message(chat_id, diag_html, parse_mode="HTML", reply_markup=MAIN_MENU_KEYBOARD)
            return

        if data == "tasks":
            await self.answer_callback(callback_id)
            await self.send_tasks_menu(chat_id)
            return

        if data == "add_prompt":
            self._add_interview_sessions.pop(chat_id, None)
            self._awaiting_add_chats.add(chat_id)
            await self.answer_callback(callback_id)
            await self.send_message(
                chat_id,
                "✍️ <b>Що шукаємо?</b> Напишіть товар і приблизний бюджет у вільній формі.\n\n"
                "<i>Після цього AI-Архітектор (режим thinking) поставить 3–5 уточнюючих питань, "
                "щоб зібрати точні запити під кожен магазин без сміття.</i>",
                parse_mode="HTML",
                reply_markup=MAIN_MENU_KEYBOARD,
            )
            return

        if data == "add_cancel":
            self._awaiting_add_chats.discard(chat_id)
            self._add_interview_sessions.pop(chat_id, None)
            await self.answer_callback(callback_id, "Скасовано")
            await self.send_message(chat_id, "❌ Додавання товару скасовано.", reply_markup=MAIN_MENU_KEYBOARD)
            return

        if data == "add_skip_interview":
            sess = self._add_interview_sessions.pop(chat_id, None)
            await self.answer_callback(callback_id, "Компілюю без інтерв'ю…")
            if not sess or not sess.get("raw_text"):
                await self.send_message(chat_id, "😕 Сесія додавання застаріла. Натисніть «➕ Додати товар».", reply_markup=MAIN_MENU_KEYBOARD)
                return
            added = await self._add_task_smart(str(sess["raw_text"]))
            await self.send_message(
                chat_id,
                f"✅ <b>Додано до списку (без інтерв'ю):</b>\n\n{self._format_task_settings_html(added)}\n\nЗапустити пошук?",
                parse_mode="HTML",
                reply_markup={
                    "inline_keyboard": [
                        [
                            {"text": "⚡ Швидка", "callback_data": f"harvest_fast:{added['task_id'][:45]}"},
                            {"text": "🔬 Глибока", "callback_data": f"harvest:{added['task_id'][:50]}"},
                        ],
                        [{"text": "🛍 Мої товари", "callback_data": "tasks"}],
                    ]
                },
            )
            return

        if data.startswith("add_q_opt:"):
            parts = data.split(":")
            sess = self._add_interview_sessions.get(chat_id)
            if not sess or len(parts) != 3 or not parts[1].isdigit() or not parts[2].isdigit():
                await self.answer_callback(callback_id, "Сесія застаріла")
                return
            q_idx = int(parts[1])
            opt_idx = int(parts[2])
            questions = (sess.get("interview") or {}).get("questions") or []
            if 0 <= q_idx < len(questions):
                q = questions[q_idx]
                opts = [str(o).strip() for o in (q.get("options_uk") or []) if str(o).strip()]
                chosen = opts[opt_idx] if 0 <= opt_idx < len(opts) else f"Варіант {opt_idx + 1}"
                qa_list = list(sess.get("qa_answers") or [])
                qa_list.append(f"{q_idx + 1}. {q.get('question_uk')}: {chosen}")
                sess["qa_answers"] = qa_list
                sess["q_idx"] = q_idx + 1
                await self.answer_callback(callback_id, f"✅ {chosen[:40]}")
                await self._send_interview_step(chat_id, sess)
                return
            await self.answer_callback(callback_id)
            return

        if data.startswith("add_q_custom:"):
            parts = data.split(":")
            sess = self._add_interview_sessions.get(chat_id)
            await self.answer_callback(callback_id)
            if not sess or len(parts) != 2 or not parts[1].isdigit():
                await self.send_message(chat_id, "😕 Сесія додавання застаріла. Натисніть «➕ Додати товар».", reply_markup=MAIN_MENU_KEYBOARD)
                return
            q_idx = int(parts[1])
            sess["q_idx"] = q_idx
            sess["stage"] = "awaiting_answers"
            await self.send_message(
                chat_id,
                f"✍️ <b>Напишіть свій варіант відповіді на питання #{q_idx + 1}</b> одним повідомленням 👇",
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[{"text": "❌ Скасувати", "callback_data": "add_cancel"}]]},
            )
            return

        if data == "add_refine_more":
            sess = self._add_interview_sessions.get(chat_id)
            await self.answer_callback(callback_id)
            if not sess:
                await self.send_message(chat_id, "😕 Сесія додавання застаріла. Натисніть «➕ Додати товар».", reply_markup=MAIN_MENU_KEYBOARD)
                return
            sess["stage"] = "awaiting_extra_refine"
            await self.send_message(
                chat_id,
                "💬 <b>Що саме підправити або додати?</b>\nНапишіть одним повідомленням (нові вимоги, бюджет, моделі або канали) 👇",
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[{"text": "❌ Скасувати", "callback_data": "add_cancel"}]]},
            )
            return

        if data == "add_confirm":
            sess = self._add_interview_sessions.pop(chat_id, None)
            await self.answer_callback(callback_id, "✅ Збережено!")
            if not sess or not isinstance(sess.get("compiled_task"), dict):
                await self.send_message(chat_id, "😕 Чернетку не знайдено. Натисніть «➕ Додати товар».", reply_markup=MAIN_MENU_KEYBOARD)
                return
            compiled = dict(sess["compiled_task"])
            manifest = self._load_tasks_manifest(include_archived=True)
            tasks = [t for t in (manifest.get("tasks") or []) if str(t.get("task_id") or "") != str(compiled.get("task_id") or "")]
            tasks.insert(0, compiled)
            manifest["tasks"] = tasks
            self._save_tasks_manifest(manifest)
            tid = str(compiled["task_id"])
            await self.send_message(
                chat_id,
                f"✅ <b>Задачу збережено в «Мої товари»!</b>\n\n{self._format_task_settings_html(compiled)}\n\nЗапускаємо пошук зараз?",
                parse_mode="HTML",
                reply_markup={
                    "inline_keyboard": [
                        [
                            {"text": "⚡ Швидка розвідка", "callback_data": f"harvest_fast:{tid[:45]}"},
                            {"text": "🔬 Глибока (AI)", "callback_data": f"harvest:{tid[:50]}"},
                        ],
                        [{"text": "🛍 Мої товари", "callback_data": "tasks"}],
                    ]
                },
            )
            return

        if data == "quick_add":
            pending = self._pending_quick_add.pop(chat_id, "")
            if not pending:
                await self.answer_callback(callback_id, "Напишіть назву товару ще раз")
                return
            added = await self._add_task_smart(pending)
            await self.answer_callback(callback_id, "✅ Додано! Шукаю ціни…")
            await self.send_message(
                chat_id,
                f"✅ <b>Скомпільовано задачу:</b>\n\n{self._format_task_settings_html(added)}",
                parse_mode="HTML",
                reply_markup=MAIN_MENU_KEYBOARD,
            )
            reply = await self.handle_command(chat_id, f"/harvest {added['task_id']}")
            if reply:
                await self.send_message(chat_id, reply, parse_mode="HTML", reply_markup=MAIN_MENU_KEYBOARD)
            return

        if data == "harvest_fast_all":
            q_pos, dup = self._enqueue_harvest(chat_id, filter_task_id=None, fast_scout=True)
            if q_pos == 0:
                await self.answer_callback(callback_id, "⚡ Швидка розвідка по всіх товарах…")
            else:
                note = "вже в черзі" if dup else "додано в чергу"
                await self.answer_callback(callback_id, f"📋 Швидка (усі) {note} (#{q_pos + 1})")
                await self.send_message(
                    chat_id,
                    f"📋 <b>⚡ Швидка розвідка (усі) {note} (#{q_pos + 1})</b>",
                    parse_mode="HTML",
                )
            return

        if data == "harvest_all":
            await self.answer_callback(callback_id, "🔬 Глибока AI-перевірка всіх товарів…")
            reply = await self.handle_command(chat_id, "/harvest")
            if reply:
                await self.send_message(chat_id, reply, parse_mode="HTML", reply_markup=MAIN_MENU_KEYBOARD)
            return

        if data.startswith("mview:"):
            parts = data.split(":", 2)
            await self.answer_callback(callback_id)
            if len(parts) == 3 and parts[2].isdigit():
                _, tid, idx_str = parts
                idx = int(idx_str)
                bundle = self._get_bundle_from_db(tid)
                if bundle is not None:
                    groups = self._group_offers_by_model(bundle)
                    if 0 <= idx < len(groups):
                        await self.send_model_profile(chat_id, tid, idx, groups[idx])
                        return
            await self.send_message(chat_id, "😕 Цю модель не знайдено. Натисніть «🛍 Мої товари».", reply_markup=MAIN_MENU_KEYBOARD)
            return

        if data.startswith("mchart:"):
            parts = data.split(":", 4)
            await self.answer_callback(callback_id)
            if len(parts) >= 4 and parts[2].isdigit():
                tid = parts[1]
                idx = int(parts[2])
                ch = parts[3]
                sort_mode = parts[4] if len(parts) >= 5 else "ralc"
                bundle = self._get_bundle_from_db(tid)
                if bundle is not None:
                    groups = self._group_offers_by_model(bundle)
                    if 0 <= idx < len(groups):
                        await self.send_model_chart(
                            chat_id,
                            tid,
                            idx,
                            groups[idx],
                            channel=ch,
                            sort_mode=sort_mode,
                            max_offers=10,
                        )
                        return
            await self.send_message(chat_id, "😕 Чарт не знайдено. Натисніть «🛍 Мої товари».", reply_markup=MAIN_MENU_KEYBOARD)
            return

        if data.startswith("chart_all:"):
            parts = data.split(":", 3)
            await self.answer_callback(callback_id)
            if len(parts) >= 3:
                tid = parts[1]
                ch = parts[2]
                sort_mode = parts[3] if len(parts) >= 4 else "ralc"
                bundle = self._get_bundle_from_db(tid)
                if bundle is not None:
                    await self.send_all_models_chart(
                        chat_id,
                        bundle,
                        channel=ch,
                        sort_mode=sort_mode,
                        max_offers=10,
                    )
                    return
            await self.send_message(chat_id, "😕 Дані не знайдено. Натисніть «🛍 Мої товари».", reply_markup=MAIN_MENU_KEYBOARD)
            return

        if data.startswith("task_more:"):
            tid = data.split(":", 1)[1]
            await self.answer_callback(callback_id)
            bundle = self._get_bundle_from_db(tid)
            if bundle is None:
                task_obj = self._get_task_from_manifest(tid) or {"task_id": tid}
                bundle = {"task_id": tid, "task": task_obj, "ranked_offers": []}
            more_kb = self._build_task_more_buttons(bundle)
            label = self._find_task_label(tid)
            more_text = (
                f"⚙️ <b>Додаткові дії</b>\n"
                f"📦 <u>{_esc(label[:75])}</u>\n\n"
                "Оберіть ручний пошук по конкретному каналу, фото/характеристики моделі або редагування 👇"
            )
            await self.send_message(chat_id, more_text, parse_mode="HTML", reply_markup=more_kb)
            return

        if data.startswith("drops:"):
            tid = data.split(":", 1)[1].strip()
            await self.answer_callback(callback_id)
            from omni_agent.remote.funnel_diagnostics import format_dropped_offers_html

            label = self._find_task_label(tid)
            log_file = self.db_path.parent / "logs" / "pipeline_runs.jsonl"
            drops_html = format_dropped_offers_html(
                tid,
                label,
                log_path=log_file,
                channel_labels=CHANNEL_LABELS,
            )
            await self.send_message(
                chat_id,
                drops_html,
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[{"text": "⬅️ Назад до картки", "callback_data": f"show:{tid[:52]}"}]]},
            )
            return

        if data.startswith("import_saved:"):
            tid = data.split(":", 1)[1].strip()
            task_obj = self._get_task_from_manifest(tid) or {"task_id": tid, "raw_query": self._find_task_label(tid)}
            saved_dir = self.tasks_path.parent / "saved_pages"
            await self.answer_callback(callback_id, "📥 Шукаю збережені HTML…")
            from omni_agent.remote.funnel_diagnostics import import_saved_pages_for_task

            out_json, cnt, status = await asyncio.to_thread(
                import_saved_pages_for_task,
                saved_dir,
                self.harvester_script,
                task_obj,
                self.output_dir,
            )
            if status == "NO_HTML_FILES":
                await self.send_message(
                    chat_id,
                    "📥 <b>Імпорт збережених сторінок</b>\n\n"
                    f"У теці <code>{_esc(str(saved_dir))}</code> поки немає файлів <code>.html</code>.\n"
                    "1. Відкрийте потрібний пошук у браузері (<code>Ctrl+S</code>) → збережіть у <code>local_relay/saved_pages/</code>.\n"
                    "2. Натисніть <b>«📥 Імпорт HTML»</b> ще раз 👇",
                    parse_mode="HTML",
                    reply_markup={
                        "inline_keyboard": [
                            [{"text": "📥 Імпорт HTML", "callback_data": f"import_saved:{tid[:44]}"}],
                            [{"text": "⬅️ Назад до картки", "callback_data": f"show:{tid[:52]}"}],
                        ]
                    },
                )
                return
            if status != "OK" or out_json is None:
                await self.send_message(
                    chat_id,
                    f"😕 Не вдалося розпізнати товари у збережених HTML (<code>{_esc(status)}</code>).",
                    parse_mode="HTML",
                    reply_markup={"inline_keyboard": [[{"text": "⬅️ Назад до картки", "callback_data": f"show:{tid[:52]}"}]]},
                )
                return
            if self.run_ingest:
                from omni_agent.storage.relay_ingest import ingest_relay_file

                bundles = await ingest_relay_file(out_json, db_path=self.db_path, skip_local_ai=True)
                if bundles:
                    for b in bundles[:2]:
                        await self.send_task_card(chat_id, b, max_offers=10)
                    return
            await self.send_message(
                chat_id,
                f"✅ Імпортовано <code>{cnt}</code> пропозицій зі збережених HTML.",
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[{"text": "⬅️ Назад до картки", "callback_data": f"show:{tid[:52]}"}]]},
            )
            return

        if data.startswith("tiers_view:"):
            parts = data.split(":", 2)
            if len(parts) == 3:
                _, tid, mode = parts
                collapse_all = mode == "col"
                await self.answer_callback(
                    callback_id,
                    "🔽 Згортаю всі тири…" if collapse_all else "🔼 Розгортаю S і A…",
                )
                bundle = self._get_bundle_from_db(tid)
                if bundle is not None:
                    body_html = self.format_task_results_html(
                        bundle,
                        max_offers=10,
                        collapse_all_tiers=collapse_all,
                        log_path=self.db_path.parent / "logs" / "pipeline_runs.jsonl",
                    )
                    kb = self._build_task_card_buttons(bundle, collapse_all_tiers=collapse_all)
                    if message_id:
                        await self.edit_message_text(
                            chat_id, message_id, body_html, parse_mode="HTML", reply_markup=kb
                        )
                    else:
                        await self.send_message(chat_id, body_html, parse_mode="HTML", reply_markup=kb)
                    return
            await self.answer_callback(callback_id, "Дані не знайдено")
            return

        if data.startswith("expand_tiers:"):
            tid = data.split(":", 1)[1]
            await self.answer_callback(callback_id)
            task_obj = self._get_task_from_manifest(tid) or {"task_id": tid, "raw_query": self._find_task_label(tid)}
            cat = str(task_obj.get("category") or "")
            raw_q = str(task_obj.get("raw_query") or tid)
            short_lbl = self._compact_task_label(raw_q, max_len=36)
            preview_lines = [
                f"➕ <b>Розширити тири: {_esc(short_lbl)}</b>",
                "Оберіть, який саме клас моделей дошукати на ваших каналах 👇",
                "",
            ]
            try:
                from omni_agent.core.expert_ranker import get_tier_expansion_models

                for t_code, icon in (("S", "🏆"), ("A", "🥇"), ("B", "🥈")):
                    ms = get_tier_expansion_models(t_code, category=cat, raw_query=raw_q, limit=4, task=task_obj)
                    if ms:
                        preview_lines.append(f"{icon} <b>{t_code}-клас:</b> {_esc(', '.join(ms))}")
            except Exception:
                pass
            tier_kb = {
                "inline_keyboard": [
                    [
                        {"text": "🏆 Тільки S-клас", "callback_data": f"expand_tier:S:{tid[:42]}"},
                        {"text": "🥇 Тільки A-клас", "callback_data": f"expand_tier:A:{tid[:42]}"},
                    ],
                    [
                        {"text": "🥈 Тільки B-клас", "callback_data": f"expand_tier:B:{tid[:42]}"},
                        {"text": "🔄 Усі тири (S+A+B)", "callback_data": f"expand_tier:ALL:{tid[:42]}"},
                    ],
                    [{"text": "⬅️ Назад до картки", "callback_data": f"show:{tid[:52]}"}],
                ]
            }
            await self.send_message(chat_id, "\n".join(preview_lines), parse_mode="HTML", reply_markup=tier_kb)
            return

        if data.startswith("expand_tier:"):
            parts = data.split(":", 2)
            if len(parts) == 3:
                _, tier_req, tid = parts
                t_code = (tier_req or "ALL").strip().upper()
                short_lbl = self._compact_task_label(self._find_task_label(tid), max_len=28)
                tier_tag = f"{t_code}-клас" if t_code in {"S", "A", "B"} else "усі тири"
                custom_path: Optional[Path] = None
                if t_code in {"S", "A", "B"}:
                    base_task = self._get_task_from_manifest(tid)
                    if base_task:
                        try:
                            from omni_agent.core.expert_ranker import build_tier_expansion_task

                            tier_task = build_tier_expansion_task(base_task, t_code)
                            self.output_dir.mkdir(parents=True, exist_ok=True)
                            safe_tid = re.sub(r"[^a-zA-Z0-9_.-]+", "_", tid) or "task"
                            custom_path = self.output_dir / f"_tg_tier_{t_code}_{safe_tid}.json"
                            custom_path.write_text(
                                json.dumps({"manifest_version": "1.0", "tasks": [tier_task]}, ensure_ascii=False, indent=2),
                                encoding="utf-8",
                            )
                        except Exception:
                            custom_path = None
                q_pos, dup = self._enqueue_harvest(
                    chat_id,
                    filter_task_id=tid,
                    custom_manifest_path=custom_path,
                    fast_scout=True,
                    wide_scout=False,
                    label=f"➕ {tier_tag}: {short_lbl}",
                )
                if q_pos == 0:
                    await self.answer_callback(callback_id, f"➕ Дошукую {tier_tag}: {short_lbl}…")
                else:
                    note = "вже в черзі" if dup else "додано в чергу"
                    await self.answer_callback(callback_id, f"📋 {tier_tag} {note} (#{q_pos + 1})")
                    await self.send_message(
                        chat_id,
                        f"📋 <b>➕ Розширення ({_esc(tier_tag)}) {note} (#{q_pos + 1})</b>: {_esc(short_lbl)}",
                        parse_mode="HTML",
                    )
            else:
                await self.answer_callback(callback_id, "Некоректний тир")
            return

        if data.startswith("show:"):
            tid = data.split(":", 1)[1]
            await self.answer_callback(callback_id)
            bundle = self._get_bundle_from_db(tid)
            if bundle is not None:
                await self.send_task_card(chat_id, bundle, max_offers=10)
            else:
                task_obj = self._get_task_from_manifest(tid)
                header = self._format_task_settings_html(task_obj) if task_obj else f"🛍 <b>{_esc(self._find_task_label(tid))}</b>"
                unharvested_rows: list[list[dict[str, str]]] = [
                    [
                        {"text": "⚡ Швидка розвідка", "callback_data": f"harvest_fast:{tid[:45]}"},
                        {"text": "🔬 Глибока (AI)", "callback_data": f"harvest:{tid[:50]}"},
                    ],
                ]
                unharvested_rows.extend(
                    self._build_channel_harvest_rows(tid, (task_obj or {}).get("channels"))
                )
                unharvested_rows.extend(
                    [
                        [
                            {"text": "✏️ Переформувати", "callback_data": f"refine:{tid[:50]}"},
                            {"text": "🐛 Репорт / Ревʼю", "callback_data": f"report:{tid[:50]}"},
                        ],
                        [
                            {"text": "🛒 Купив (вручну)", "callback_data": f"manualbuy:{tid[:50]}"},
                            {"text": "🗑 Видалити", "callback_data": f"delete:{tid[:50]}"},
                        ],
                    ]
                )
                await self.send_message(
                    chat_id,
                    f"{header}\n\n🔎 Ще не перевіряли ціни. Оберіть швидку розвідку, глибокий AI-пошук або конкретний канал 👇",
                    parse_mode="HTML",
                    reply_markup={"inline_keyboard": unharvested_rows},
                )
            return

        if data.startswith("refine:"):
            tid = data.split(":", 1)[1]
            task_obj = self._get_task_from_manifest(tid)
            if not task_obj:
                await self.answer_callback(callback_id, "Товар не знайдено")
                return
            self._awaiting_add_chats.discard(chat_id)
            self._awaiting_report_chats.pop(chat_id, None)
            self._awaiting_refine_chats[chat_id] = tid
            await self.answer_callback(callback_id)
            await self.send_message(
                chat_id,
                f"✏️ <b>Переформувати пошук</b>\n\n"
                f"{self._format_task_settings_html(task_obj)}\n\n"
                "✍️ Напишіть нові вимоги простими словами — які моделі додати, що виключити і де шукати:\n"
                "<i>Наприклад: «тільки від мережі 220В, моделі SUNKKO 737G, GLITTER 801D, без акумулятора, шукати на AliExpress і Prom»</i>",
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[{"text": "❌ Скасувати", "callback_data": "cancel_refine"}]]},
            )
            return

        if data == "cancel_refine":
            self._awaiting_refine_chats.pop(chat_id, None)
            await self.answer_callback(callback_id, "Скасовано")
            await self.send_tasks_menu(chat_id)
            return

        if data.startswith("report:"):
            tid = data.split(":", 1)[1]
            self._awaiting_add_chats.discard(chat_id)
            self._awaiting_refine_chats.pop(chat_id, None)
            self._awaiting_report_chats[chat_id] = tid
            label = self._find_task_label(tid)
            await self.answer_callback(callback_id)
            await self.send_message(
                chat_id,
                f"🐛 <b>Репорт / Ревʼю для агента</b>\n"
                f"📦 {_esc(label[:90])}\n\n"
                "✍️ Напишіть коротко, що не так або що покращити "
                "(наприклад: <i>«Prom повернув 0, лізуть стекла XL, додай кращі моделі»</i>).\n\n"
                "Я прикріплю знімок результатів, помилок каналів і налаштувань та відправлю в GitHub (<code>inbox/laptop</code>) 👇",
                parse_mode="HTML",
                reply_markup={
                    "inline_keyboard": [
                        [{"text": "📤 Надіслати знімок без коментаря", "callback_data": f"report_send:{tid[:48]}"}],
                        [{"text": "❌ Скасувати", "callback_data": "cancel_report"}],
                    ]
                },
            )
            return

        if data.startswith("report_send:"):
            tid = data.split(":", 1)[1]
            self._awaiting_report_chats.pop(chat_id, None)
            await self.answer_callback(callback_id, "📤 Відправляю знімок…")
            await self._submit_inbox_report(chat_id, tid, user_note="(без коментаря)")
            return

        if data == "cancel_report":
            self._awaiting_report_chats.pop(chat_id, None)
            await self.answer_callback(callback_id, "Скасовано")
            await self.send_tasks_menu(chat_id)
            return

        if data.startswith("fb:"):
            parts = data.split(":", 2)
            if len(parts) == 3:
                _, action, oid = parts
                from omni_agent.core.preference_learner import PreferenceLearner
                from omni_agent.storage.sqlite_store import SQLiteStore

                store = SQLiteStore(self.db_path)
                try:
                    row = store._conn.execute(
                        "SELECT task_id, channel, title, offer_json FROM offers_current WHERE offer_id = ?",
                        (oid,),
                    ).fetchone()
                    tid = str(row["task_id"]) if row else ""
                    ch = str(row["channel"]) if row else ""
                    title = str(row["title"]) if row else oid
                    raw_obj = json.loads(row["offer_json"]) if (row and row["offer_json"]) else {}
                    specs = raw_obj.get("specs") or {}
                    landed_uah = float((raw_obj.get("landed_cost") or {}).get("realistic_landed_uah") or 0.0) or None
                    task_obj = self._get_task_from_manifest(tid) if tid else None
                    cat = str((task_obj or {}).get("category") or "general")
                    learner = PreferenceLearner(store)
                    learner.record_feedback(
                        offer_id=oid,
                        action=action,
                        task_id=tid,
                        category=cat,
                        channel=ch,
                        title=title,
                        brand=str(specs.get("expert_brand") or ""),
                        price_uah=landed_uah,
                        specs=specs,
                    )
                finally:
                    store.close()
                ack_map = {
                    "like": "🔥 Запам'ятав! Буду піднімати схожі матеріали й бренди",
                    "dislike_style": "👎 Запам'ятав — буду відсівати такий стиль",
                    "bad_size": "📏 Приховав і врахував по розміру",
                    "too_expensive": "🏷 Запам'ятав ціновий орієнтир",
                }
                await self.answer_callback(callback_id, ack_map.get(action, "✅ Враховано"))
                return

        if data == "fb_reset":
            from omni_agent.storage.sqlite_store import SQLiteStore

            store = SQLiteStore(self.db_path)
            try:
                cnt = store.clear_preference_feedback()
            finally:
                store.close()
            await self.answer_callback(callback_id, f"🗑 Скинуто {cnt} оцінок")
            await self.send_message(chat_id, f"🗑 Профіль смаку очищено (видалено <code>{cnt}</code> оцінок).", parse_mode="HTML")
            return

        if data.startswith("harvest_ch:"):
            parts = data.split(":", 2)
            if len(parts) == 3:
                _, ch_req, tid = parts
                ch_label = CHANNEL_LABELS.get(ch_req.lower(), ch_req.upper())
                short_lbl = self._compact_task_label(self._find_task_label(tid), max_len=24)
                q_pos, dup = self._enqueue_harvest(
                    chat_id,
                    filter_task_id=tid,
                    fast_scout=True,
                    only_channel=ch_req,
                    label=f"🔎 {ch_label}: {short_lbl}",
                )
                if q_pos == 0:
                    await self.answer_callback(callback_id, f"🔎 Сканую {ch_label}…")
                else:
                    note = "вже в черзі" if dup else "додано в чергу"
                    await self.answer_callback(callback_id, f"📋 {ch_label} {note} (#{q_pos + 1})")
                    await self.send_message(
                        chat_id,
                        f"📋 <b>🔎 {_esc(ch_label)} ({_esc(short_lbl)}) {note} (#{q_pos + 1})</b>",
                        parse_mode="HTML",
                    )
            else:
                await self.answer_callback(callback_id, "Некоректний канал")
            return

        if data.startswith("harvest_fast:"):
            tid = data.split(":", 1)[1]
            short_lbl = self._compact_task_label(self._find_task_label(tid), max_len=30)
            q_pos, dup = self._enqueue_harvest(chat_id, filter_task_id=tid, fast_scout=True)
            if q_pos == 0:
                await self.answer_callback(callback_id, f"⚡ Швидка розвідка: {short_lbl}…")
            else:
                note = "вже в черзі" if dup else "додано в чергу"
                await self.answer_callback(callback_id, f"📋 {note} (#{q_pos + 1})")
                await self.send_message(
                    chat_id,
                    f"📋 <b>⚡ Швидка розвідка {note} (#{q_pos + 1})</b>: {_esc(short_lbl)}\n"
                    f"<i>Запуститься автоматично після поточного пошуку.</i>",
                    parse_mode="HTML",
                )
            return

        if data.startswith("harvest:"):
            tid = data.split(":", 1)[1]
            label = self._find_task_label(tid)
            await self.answer_callback(callback_id, f"🔬 Глибокий пошук: {label[:35]}…")
            reply = await self.handle_command(chat_id, f"/harvest {tid}")
            if reply:
                await self.send_message(chat_id, reply, parse_mode="HTML", reply_markup=MAIN_MENU_KEYBOARD)
            return

        if data.startswith("delete:"):
            tid = data.split(":", 1)[1]
            removed = self._delete_task(tid)
            if removed:
                await self.answer_callback(callback_id, "🗑 Видалено")
                await self.send_message(
                    chat_id,
                    f"🗑 Видалено зі списку: <b>{_esc(removed)}</b>",
                    parse_mode="HTML",
                    reply_markup={"inline_keyboard": [[{"text": "🛍 Мої товари", "callback_data": "tasks"}]]},
                )
            else:
                await self.answer_callback(callback_id, "Вже видалено")
            return

        if data.startswith("pickbuy_all:"):
            parts = data.split(":", 2)
            await self.answer_callback(callback_id)
            if len(parts) == 3:
                _, tid, ch = parts
                bundle = self._get_bundle_from_db(tid)
                ranked = (bundle or {}).get("ranked_offers") or []
                ch_clean = (ch or "all").strip().lower()
                filtered = ranked if ch_clean == "all" else [o for o in ranked if str(o.get("channel") or "").lower() == ch_clean]
                sorted_offs = self._sort_offers_by_mode(filtered, sort_mode="ralc")
                btn_rows: list[list[dict[str, str]]] = []
                preview_lines = ["🛒 <b>Оберіть конкретний лот, який ви купили:</b>\n"]
                for r_idx, off in enumerate(sorted_offs[:8], start=1):
                    oid = str(off.get("offer_id") or "")
                    if not oid or len(oid) > 48:
                        continue
                    title_short = self._compact_task_label(str(off.get("title") or oid), max_len=28)
                    p_uah = round(float((off.get("landed_cost") or {}).get("realistic_landed_uah") or 0))
                    ch_short = CHANNEL_LABELS.get(str(off.get("channel") or "").lower(), str(off.get("channel") or "")).split()[0]
                    btn_label = f"{r_idx}. {title_short} · {_fmt_uah(p_uah)} ({ch_short})"
                    btn_rows.append([{"text": btn_label[:60], "callback_data": f"dec:APPROVE:{oid}"}])
                    preview_lines.append(f"{r_idx}. <b>{_esc(title_short)}</b> — <code>{_fmt_uah(p_uah)}</code> ({_esc(ch_short)})")
                btn_rows.append([{"text": "✍️ Інший товар / своє посилання (вручну)", "callback_data": f"manualbuy:{tid[:46]}"}])
                btn_rows.append([{"text": "⬅️ Назад", "callback_data": f"show:{tid[:52]}"}])
                await self.send_message(
                    chat_id,
                    "\n".join(preview_lines) + "\n\n<i>Натисніть потрібний лот нижче або впишіть покупку вручну 👇</i>",
                    parse_mode="HTML",
                    reply_markup={"inline_keyboard": btn_rows},
                )
                return
            await self.send_message(chat_id, "😕 Товар не знайдено.", reply_markup=MAIN_MENU_KEYBOARD)
            return

        if data.startswith("manualbuy:"):
            tid = data.split(":", 1)[1]
            self._awaiting_add_chats.discard(chat_id)
            self._awaiting_refine_chats.pop(chat_id, None)
            self._awaiting_report_chats.pop(chat_id, None)
            self._awaiting_manual_buy_chats[chat_id] = tid
            label = self._find_task_label(tid)
            await self.answer_callback(callback_id)
            await self.send_message(
                chat_id,
                f"✍️ <b>Записати покупку вручну</b>\n📦 {_esc(label[:90])}\n\n"
                "Напишіть модель, магазин і ціну (або просто скиньте посилання):",
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[{"text": "❌ Скасувати", "callback_data": "tasks"}]]},
            )
            return

        if data.startswith("pickbuy:"):
            parts = data.split(":", 3)
            await self.answer_callback(callback_id)
            if len(parts) == 4 and parts[2].isdigit():
                _, tid, idx_str, ch = parts
                idx = int(idx_str)
                bundle = self._get_bundle_from_db(tid)
                if bundle is not None:
                    groups = self._group_offers_by_model(bundle)
                    if 0 <= idx < len(groups):
                        offs = groups[idx].get("offers") or []
                        ch_clean = (ch or "all").strip().lower()
                        filtered = offs if ch_clean == "all" else [o for o in offs if str(o.get("channel") or "").lower() == ch_clean]
                        sorted_offs = self._sort_offers_by_mode(filtered, sort_mode="ralc")
                        btn_rows: list[list[dict[str, str]]] = []
                        preview_lines = ["🛒 <b>Оберіть конкретний лот, який ви купили:</b>\n"]
                        for r_idx, off in enumerate(sorted_offs[:8], start=1):
                            oid = str(off.get("offer_id") or "")
                            if not oid or len(oid) > 48:
                                continue
                            title_short = self._compact_task_label(str(off.get("title") or oid), max_len=28)
                            p_uah = round(float((off.get("landed_cost") or {}).get("realistic_landed_uah") or 0))
                            ch_short = CHANNEL_LABELS.get(str(off.get("channel") or "").lower(), str(off.get("channel") or "")).split()[0]
                            btn_label = f"{r_idx}. {title_short} · {_fmt_uah(p_uah)} ({ch_short})"
                            btn_rows.append([{"text": btn_label[:60], "callback_data": f"dec:APPROVE:{oid}"}])
                            preview_lines.append(f"{r_idx}. <b>{_esc(title_short)}</b> — <code>{_fmt_uah(p_uah)}</code> ({_esc(ch_short)})")
                        btn_rows.append([{"text": "✍️ Інший товар / своє посилання (вручну)", "callback_data": f"manualbuy:{tid[:46]}"}])
                        btn_rows.append([{"text": "⬅️ Назад до чарту", "callback_data": f"mchart:{tid[:36]}:{idx}:{ch_clean[:10]}"}])
                        await self.send_message(
                            chat_id,
                            "\n".join(preview_lines) + "\n\n<i>Натисніть потрібний лот нижче або впишіть покупку вручну 👇</i>",
                            parse_mode="HTML",
                            reply_markup={"inline_keyboard": btn_rows},
                        )
                        return
            await self.send_message(chat_id, "😕 Чарт не знайдено.", reply_markup=MAIN_MENU_KEYBOARD)
            return

        if data.startswith("unarchive:"):
            tid = data.split(":", 1)[1].strip()
            restored = self._unarchive_task(tid)
            await self.answer_callback(callback_id, "↩️ Повернуто в «Мої товари»" if restored else "Не знайдено в архіві")
            if restored:
                await self.send_message(
                    chat_id,
                    f"↩️ <b>Покупку скасовано</b> — задачу <code>{_esc(tid)}</code> повернуто в «Мої товари».",
                    parse_mode="HTML",
                    reply_markup={"inline_keyboard": [[{"text": "🛍 Мої товари", "callback_data": "tasks"}]]},
                )
            else:
                await self.send_message(chat_id, "😕 Задачу не знайдено в архіві.", reply_markup=MAIN_MENU_KEYBOARD)
            return

        if data.startswith("dec:"):
            parts = data.split(":", 2)
            if len(parts) == 3:
                _, decision, offer_id = parts
                from omni_agent.storage.sqlite_store import SQLiteStore

                store = SQLiteStore(self.db_path)
                offer_row: Optional[dict[str, Any]] = None
                offer_task_id = ""
                try:
                    store.update_human_decision(offer_id=offer_id, decision=decision, notes="Via Telegram")
                    row = store._conn.execute(
                        "SELECT task_id, offer_json FROM offers_current WHERE offer_id = ?", (offer_id,)
                    ).fetchone()
                    if row:
                        offer_task_id = str(row["task_id"] or "")
                        if row["offer_json"]:
                            offer_row = json.loads(row["offer_json"])
                            if not offer_task_id:
                                offer_task_id = str(offer_row.get("task_id") or "")
                finally:
                    store.close()
                if decision == "APPROVE":
                    if offer_row is not None and offer_task_id and not offer_row.get("task_id"):
                        offer_row["task_id"] = offer_task_id
                    self._record_purchase_log(offer_id, offer_row)
                    title_raw = str((offer_row or {}).get("title") or offer_id)
                    archived = self._archive_purchased_task(offer_task_id, purchased_title=title_raw)
                    await self.answer_callback(callback_id, "🎉 Куплено! Перенесено в архів")
                    title_s = _esc(title_raw)[:80]
                    arch_note = (
                        "📦 Задачу автоматично перенесено в <b>архів</b> (/archive) і прибрано з «Мої товари»."
                        if archived
                        else "📦 Запис збережено в <code>purchase_log.json</code> (/archive)."
                    )
                    kb_rows = [[{"text": "🛍 Мої товари", "callback_data": "tasks"}]]
                    if archived and offer_task_id:
                        kb_rows.append(
                            [{"text": "↩️ Помилка — скасувати й повернути задачу", "callback_data": f"unarchive:{offer_task_id[:50]}"}]
                        )
                    await self.send_message(
                        chat_id,
                        f"🎉 <b>Покупку зафіксовано в статистиці!</b>\n"
                        f"🛒 {title_s}\n\n"
                        f"{arch_note}",
                        parse_mode="HTML",
                        reply_markup={"inline_keyboard": kb_rows},
                    )
                else:
                    await self.answer_callback(callback_id, "👀 Додано у відстеження")
                    await self.send_message(
                        chat_id,
                        "👀 Додано у відстеження! Я врахую ваш інтерес у майбутніх рекомендаціях.",
                        reply_markup=MAIN_MENU_KEYBOARD,
                    )
                return

        await self.answer_callback(callback_id)

    def _archive_purchased_task(self, task_id: str, *, purchased_title: str = "") -> bool:
        """
        Move a purchased task out of active `relay_tasks.json` into `archived_tasks.json`
        and mark any background research job as COMPLETED so it never clutters 'Мої товари'.
        """
        tid = (task_id or "").strip()
        if not tid:
            return False

        manifest = self._load_tasks_manifest()
        tasks = manifest.get("tasks") or []
        archived_entry: Optional[dict[str, Any]] = None
        kept: list[dict[str, Any]] = []
        for t in tasks:
            if str(t.get("task_id") or "") == tid:
                archived_entry = dict(t)
            else:
                kept.append(t)

        if archived_entry is None:
            return False

        manifest["tasks"] = kept
        self._save_tasks_manifest(manifest)

        # Persist to sibling archived_tasks.json
        archive_path = self.tasks_path.parent / "archived_tasks.json"
        try:
            if archive_path.exists():
                arch_payload = json.loads(archive_path.read_text(encoding="utf-8"))
            else:
                arch_payload = {"schema_version": "1.0", "archived_tasks": []}
            arch_list = arch_payload.setdefault("archived_tasks", [])
            archived_entry["archived_at"] = datetime.now(timezone.utc).isoformat()
            archived_entry["archive_reason"] = "purchased"
            if purchased_title:
                archived_entry["purchased_title"] = purchased_title
            arch_list = [a for a in arch_list if str(a.get("task_id") or "") != tid]
            arch_list.append(archived_entry)
            arch_payload["archived_tasks"] = arch_list
            archive_path.parent.mkdir(parents=True, exist_ok=True)
            archive_path.write_text(json.dumps(arch_payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

        # Stop any background wave research job for this task
        try:
            import sqlite3 as _sqlite3

            if self.db_path.exists():
                conn = _sqlite3.connect(str(self.db_path))
                conn.execute(
                    "UPDATE research_jobs SET status = 'COMPLETED', updated_at = ? WHERE task_id = ?",
                    (datetime.now(timezone.utc).isoformat(), tid),
                )
                conn.commit()
                conn.close()
        except Exception:
            pass
        return True

    def _unarchive_task(self, task_id: str) -> bool:
        """Restore an archived task back into active `relay_tasks.json` and remove its accidental purchase record."""
        tid = (task_id or "").strip()
        if not tid:
            return False
        archive_path = self.tasks_path.parent / "archived_tasks.json"
        if not archive_path.exists():
            return False
        try:
            arch_payload = json.loads(archive_path.read_text(encoding="utf-8"))
        except Exception:
            return False
        arch_list = list(arch_payload.get("archived_tasks") or [])
        restored_entry: Optional[dict[str, Any]] = None
        remaining_arch: list[dict[str, Any]] = []
        for entry in arch_list:
            if str(entry.get("task_id") or "") == tid and restored_entry is None:
                restored_entry = dict(entry)
            else:
                remaining_arch.append(entry)
        if restored_entry is None:
            return False

        arch_payload["archived_tasks"] = remaining_arch
        archive_path.write_text(json.dumps(arch_payload, ensure_ascii=False, indent=2), encoding="utf-8")

        # Clean archive metadata before restoring to relay_tasks.json
        for k in ("archived_at", "archive_reason", "purchased_title", "purchased_url"):
            restored_entry.pop(k, None)

        manifest = self._load_tasks_manifest(include_archived=True)
        tasks = list(manifest.get("tasks") or [])
        if not any(str(t.get("task_id") or "") == tid for t in tasks):
            tasks.insert(0, restored_entry)
            manifest["tasks"] = tasks
            self._save_tasks_manifest(manifest)

        # Also remove latest matching purchase_log entry for this task_id if present
        plog_path = self.tasks_path.parent / "purchase_log.json"
        if plog_path.exists():
            try:
                plog = json.loads(plog_path.read_text(encoding="utf-8"))
                purchases = list(plog.get("purchases") or [])
                for i in range(len(purchases) - 1, -1, -1):
                    if str(purchases[i].get("task_id") or "") == tid:
                        purchases.pop(i)
                        break
                plog["purchases"] = purchases
                plog_path.write_text(json.dumps(plog, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception:
                pass
        return True

    def _format_archive_html(self) -> str:
        log_path = self.tasks_path.parent / "purchase_log.json"
        purchases: list[dict[str, Any]] = []
        if log_path.exists():
            try:
                purchases = list((json.loads(log_path.read_text(encoding="utf-8")).get("purchases") or []))
            except Exception:
                purchases = []

        if not purchases:
            return "📦 <b>Архів покупок порожній.</b>\nКоли ви натиснете «✅ Купив», товар автоматично перенесеться сюди."

        lines = [f"📦 <b>Архів покупок ({len(purchases)})</b>\n"]
        for idx, p in enumerate(reversed(purchases[-15:]), start=1):
            title = str(p.get("model") or p.get("title") or p.get("offer_id") or "Товар")[:75]
            ch = str(p.get("channel") or "").lower()
            ch_lbl = CHANNEL_LABELS.get(ch, ch.upper()) if ch else ""
            price_raw = float(p.get("price_raw") or 0.0)
            cur = str(p.get("currency") or "UAH").upper()
            landed = float(p.get("landed_uah") or 0.0)
            price_s = ""
            if landed > 0:
                price_s = f" — <b>{_fmt_uah(landed)}</b>"
            elif price_raw > 0:
                price_s = f" — <b>{price_raw:.2f} {cur}</b>"
            ch_s = f" ({_esc(ch_lbl)})" if ch_lbl else ""
            lines.append(f"{idx}. {_esc(title)}{price_s}{ch_s}")
        return "\n".join(lines)

    def _record_purchase_log(self, offer_id: str, offer_data: Optional[dict[str, Any]] = None) -> None:
        log_path = self.tasks_path.parent / "purchase_log.json"
        try:
            if log_path.exists():
                payload = json.loads(log_path.read_text(encoding="utf-8"))
            else:
                payload = {"schema_version": "1.0", "purchases": []}
            purchases = payload.setdefault("purchases", [])
            if any(str(p.get("offer_id") or "") == offer_id for p in purchases):
                return
            off = offer_data or {}
            lc = off.get("landed_cost") or {}
            purchases.append(
                {
                    "purchase_id": f"PUR-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M')}-{offer_id[:10]}",
                    "purchased_at": datetime.now(timezone.utc).isoformat(),
                    "offer_id": offer_id,
                    "task_id": str(off.get("task_id") or ""),
                    "canonical_id": str(off.get("canonical_id") or ""),
                    "title": str(off.get("title") or offer_id),
                    "channel": str(off.get("channel") or ""),
                    "url": str(off.get("url") or ""),
                    "price_raw": float(off.get("price_raw") or 0.0),
                    "currency": str(off.get("currency") or "UAH"),
                    "landed_uah": round(float(lc.get("realistic_landed_uah") or 0.0), 2),
                    "decision": "BOUGHT",
                }
            )
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    async def _submit_inbox_report(self, chat_id: int, task_id: str, user_note: str) -> None:
        task_cfg = self._get_task_from_manifest(task_id)
        bundle = self._get_bundle_from_db(task_id)
        purchase_log_path = self.tasks_path.parent / "purchase_log.json"
        inbox_path = self.tasks_path.parent / "agent_inbox.json"

        pipeline_funnel = None
        try:
            from omni_agent.core.pipeline_telemetry import load_latest_trace_for_task

            log_file = self.db_path.parent / "logs" / "pipeline_runs.jsonl"
            pipeline_funnel = load_latest_trace_for_task(task_id, log_path=log_file)
        except Exception:
            pipeline_funnel = None

        report = build_task_diagnostic_snapshot(
            task_id=task_id,
            user_note=user_note,
            task_config=task_cfg,
            bundle=bundle,
            last_run_summary=self._last_run_summary,
            purchase_log_path=purchase_log_path,
            pipeline_funnel=pipeline_funnel,
            harvester_log_tail=list(self._last_harvester_log_tail or []),
        )
        append_inbox_report(inbox_path, report)

        repo_root = self.tasks_path.resolve().parent.parent
        files_to_push = [inbox_path]
        if purchase_log_path.exists():
            files_to_push.append(purchase_log_path)

        ok, info = await asyncio.to_thread(
            push_inbox_to_git_branch,
            repo_root,
            files_to_push,
            branch="inbox/laptop",
            commit_message=f"inbox: report {task_id}",
        )
        if ok:
            await self.send_message(
                chat_id,
                f"✅ <b>Репорт відправлено на GitHub!</b> (<code>{_esc(info)}</code>)\n\n"
                f"📊 Прикріплено: {report['total_offers']} пропозицій, канали: <code>{_esc(json.dumps(report['channel_counts'], ensure_ascii=False))}</code>\n"
                f"💬 Коментар: <i>{_esc(user_note[:160])}</i>\n\n"
                "Тепер просто напишіть хмарному агенту в чат слово <b>«ревʼю»</b> — я одразу все побачу й пофікшу!",
                parse_mode="HTML",
                reply_markup=MAIN_MENU_KEYBOARD,
            )
        else:
            await self.send_message(
                chat_id,
                f"💾 <b>Знімок збережено локально</b> у <code>{_esc(inbox_path)}</code>, "
                f"але не вдалося запушити в GitHub:\n<i>{_esc(info[:300])}</i>\n\n"
                "Попросіть локального Windows-агента один раз налаштувати <code>git push</code> (<code>gh auth login</code>) у папці <code>C:\\omni-shopping-agent</code>.",
                parse_mode="HTML",
                reply_markup=MAIN_MENU_KEYBOARD,
            )

    async def handle_command(self, chat_id: int, text: str) -> str:
        clean = (text or "").strip()
        if not self.is_authorized(chat_id):
            if not self.allowed_chat_ids:
                return (
                    f"🔒 Доступ ще не налаштовано. Ваш chat_id: {chat_id}.\n"
                    f"Додайте OMNI_TG_ALLOWED_CHAT_IDS={chat_id} у файл .env на домашньому ПК."
                )
            return "⛔ Доступ заборонено."

        # Map persistent keyboard button labels to internal commands
        mapped = BUTTON_TO_CMD.get(clean.lower())
        if mapped:
            clean = mapped
            self._awaiting_refine_chats.pop(chat_id, None)
            self._awaiting_report_chats.pop(chat_id, None)
            self._awaiting_manual_buy_chats.pop(chat_id, None)

        # If user tapped "✍️ Вписати покупку вручну" and sent purchase details
        if chat_id in self._awaiting_manual_buy_chats and not clean.startswith("/"):
            tid = self._awaiting_manual_buy_chats.pop(chat_id)
            manual_oid = f"manual_{hashlib.sha1(f'{tid}|{clean}'.encode('utf-8')).hexdigest()[:10]}"
            self._record_purchase_log(
                manual_oid,
                {
                    "task_id": tid,
                    "title": clean,
                    "channel": "manual",
                },
            )
            archived = self._archive_purchased_task(tid, purchased_title=clean)
            arch_note = (
                "📦 Задачу автоматично перенесено в <b>архів</b> (/archive) і прибрано з «Мої товари»."
                if archived
                else "📦 Запис збережено в <code>purchase_log.json</code> (/archive)."
            )
            await self.send_message(
                chat_id,
                f"🎉 <b>Покупку записано в статистику!</b>\n"
                f"🛒 {_esc(clean[:140])}\n\n"
                f"{arch_note}",
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[{"text": "🛍 Мої товари", "callback_data": "tasks"}]]},
            )
            return ""

        # If user tapped "🐛 Репорт / Ревʼю" and sent problem description
        if chat_id in self._awaiting_report_chats and not clean.startswith("/"):
            tid = self._awaiting_report_chats.pop(chat_id)
            await self._submit_inbox_report(chat_id, tid, user_note=clean)
            return ""

        # If user tapped "✏️ Переформувати" and sent new requirements in plain language
        if chat_id in self._awaiting_refine_chats and not clean.startswith("/"):
            tid = self._awaiting_refine_chats.pop(chat_id)
            current_task = self._get_task_from_manifest(tid)
            if not current_task:
                return "😕 Цей товар не знайдено у списку."
            updated_task, _mode = await refine_task_from_instructions(current_task, clean)
            self._update_task_in_manifest(tid, updated_task)
            self._clear_stale_task_results_in_db(tid)
            await self.send_message(
                chat_id,
                f"✅ <b>Пошук оновлено за новими вимогами!</b>\n\n"
                f"{self._format_task_settings_html(updated_task)}\n\n"
                "Старі непідходящі результати очищено. Запустити новий пошук зараз?",
                parse_mode="HTML",
                reply_markup={
                    "inline_keyboard": [
                        [
                            {"text": "🔍 Шукати з новими вимогами", "callback_data": f"harvest:{tid[:50]}"},
                        ],
                        [
                            {"text": "✏️ Ще підправити", "callback_data": f"refine:{tid[:50]}"},
                            {"text": "🛍 Мої товари", "callback_data": "tasks"},
                        ],
                    ]
                },
            )
            return ""

        # Step 2b of AI Task Architect: extra refinement after seeing passport preview
        if (
            chat_id in self._add_interview_sessions
            and self._add_interview_sessions[chat_id].get("stage") == "awaiting_extra_refine"
            and not clean.startswith("/")
        ):
            sess = self._add_interview_sessions[chat_id]
            prev_extra = str(sess.get("extra_refine") or "").strip()
            sess["extra_refine"] = f"{prev_extra}\n{clean}".strip() if prev_extra else clean
            await self._finalize_interview_passport(chat_id, sess)
            return ""

        # Step 2a of AI Task Architect: user typed a custom answer for the current question
        if (
            chat_id in self._add_interview_sessions
            and self._add_interview_sessions[chat_id].get("stage") == "awaiting_answers"
            and not clean.startswith("/")
        ):
            sess = self._add_interview_sessions[chat_id]
            questions = (sess.get("interview") or {}).get("questions") or []
            q_idx = int(sess.get("q_idx") or 0)
            q_label = (
                str(questions[q_idx].get("question_uk") or f"Питання {q_idx + 1}")
                if 0 <= q_idx < len(questions)
                else f"Питання {q_idx + 1}"
            )
            qa_list = list(sess.get("qa_answers") or [])
            qa_list.append(f"{q_idx + 1}. {q_label}: {clean}")
            sess["qa_answers"] = qa_list
            sess["q_idx"] = q_idx + 1
            await self._send_interview_step(chat_id, sess)
            return ""

        # Step 1 of AI Task Architect: user tapped "➕ Додати товар" and sent initial description
        if chat_id in self._awaiting_add_chats and not clean.startswith("/"):
            self._awaiting_add_chats.discard(chat_id)
            await self.send_message(
                chat_id,
                "🧠 <b>Вивчаю категорію та готую уточнюючі питання</b> (локальний thinking + веб-контекст, ~20–60 с)…",
                parse_mode="HTML",
            )
            interview, model_used = await generate_clarifying_interview(clean)
            sess = {
                "stage": "awaiting_answers",
                "raw_text": clean,
                "interview": interview,
                "interview_model": model_used,
                "q_idx": 0,
                "qa_answers": [],
                "extra_refine": "",
            }
            self._add_interview_sessions[chat_id] = sess
            await self._send_interview_step(chat_id, sess)
            return ""

        parts = clean.split(maxsplit=1)
        cmd = parts[0].lower().split("@")[0]
        arg = parts[1].strip() if len(parts) > 1 else ""

        if cmd in ("/start", "/help", "/menu"):
            await self.send_message(
                chat_id,
                "👋 <b>Привіт! Я ваш помічник із покупок Omni</b>\n\n"
                "Ось що я вмію (просто тисніть кнопки нижче 👇):\n"
                "• <b>🛍 Мої товари</b> — список ваших товарів, фото та найкращі ціни\n"
                "• <b>🔍 Оновити всі ціни</b> — перевірити свіжі ціни по всіх магазинах\n"
                "• <b>➕ Додати товар</b> — AI-Архітектор із уточнюючими питаннями й запитами під кожен канал\n"
                "• <b>📦 /archive</b> — архів ваших покупок\n"
                "• <b>🔄 /sync_orders</b> — синхронізувати покупки з AliExpress (локальний Chrome)\n"
                "• <b>📊 Стан</b> — перевірити, чи все працює на домашньому ПК\n"
                "• <b>🧪 /diag</b> — перевірити локальний Ollama (Gemma 4), батарею та кеш AI\n"
                "• <b>⚡ /power</b> — керування живленням (авто / еко / пауза / resume)\n"
                "• <b>⚙️ Оновити бота</b> — завантажити найсвіжішу версію",
                parse_mode="HTML",
                reply_markup=MAIN_MENU_KEYBOARD,
            )
            return ""

        if cmd == "/add_prompt":
            self._add_interview_sessions.pop(chat_id, None)
            self._awaiting_add_chats.add(chat_id)
            await self.send_message(
                chat_id,
                "✍️ <b>Що шукаємо?</b> Напишіть товар і приблизний бюджет у вільній формі.\n\n"
                "<i>Після цього AI-Архітектор (режим thinking) поставить 3–5 уточнюючих питань, "
                "щоб зібрати точні запити під кожен магазин без сміття.</i>",
                parse_mode="HTML",
                reply_markup=MAIN_MENU_KEYBOARD,
            )
            return ""

        if cmd in ("/archive", "/purchases", "/bought"):
            return self._format_archive_html()

        if cmd in ("/sync_orders", "/orders"):
            from omni_agent.connectors.aliexpress_orders_sync import (
                format_order_sync_html,
                sync_aliexpress_orders,
            )

            await self.send_message(
                chat_id,
                "🔄 Перевіряю історію замовлень AliExpress через локальний Chrome-профіль…",
                reply_markup=MAIN_MENU_KEYBOARD,
            )
            res = await sync_aliexpress_orders(
                tasks_path=self.tasks_path,
                purchase_log_path=self.tasks_path.parent / "purchase_log.json",
            )
            archived_ids: list[str] = []
            for m in res.matched_tasks:
                if self._archive_purchased_task(m.task_id, purchased_title=m.order.title):
                    archived_ids.append(m.task_id)
            body = format_order_sync_html(res)
            if archived_ids:
                body += f"\n\n📦 <b>Авто-архівовано задач:</b> {len(archived_ids)} (прибрано з «Мої товари»)."
            return body

        if cmd in ("/diag", "/ai"):
            return await self._build_local_ai_diag_html()

        if cmd == "/power":
            from omni_agent.core.power_manager import (
                BlackoutPowerManager,
                ManualOverride,
                format_status_html,
                read_system_power_status,
            )

            sub = (arg or "status").strip().lower()
            reading = self._power_reader() if callable(self._power_reader) else read_system_power_status()
            with BlackoutPowerManager(
                db_path=self.db_path,
                reader=(self._power_reader if callable(self._power_reader) else None),
                ollama_transport=self.transport,
            ) as pm:
                transition = None
                if sub in ("resume", "unlock"):
                    profile, transition = pm.resume_from_lock()
                elif sub in ("auto", "default"):
                    profile, transition = pm.set_manual_override(ManualOverride.AUTO)
                elif sub in ("eco", "battery_eco"):
                    profile, transition = pm.set_manual_override(ManualOverride.FORCE_ECO)
                elif sub in ("pause", "stop", "off"):
                    profile, transition = pm.set_manual_override(ManualOverride.FORCE_PAUSE)
                else:
                    profile, transition = pm.evaluate(reading)
                st = pm.get_state()
                if transition is not None and transition.should_unload_ollama:
                    await pm.unload_ollama_models()

            override_enum = ManualOverride(str(st.get("manual_override") or ManualOverride.AUTO.value))
            body = format_status_html(
                profile,
                reading,
                bool(st.get("recharge_lock")),
                override_enum,
            )
            body += (
                "\n\n<i>Керування:</i> <code>/power auto</code> · "
                "<code>/power eco</code> · <code>/power pause</code> · <code>/power resume</code>"
            )
            return body

        if cmd == "/status":
            running = self._harvest_task is not None and not self._harvest_task.done()
            manifest = self._load_tasks_manifest()
            t_count = len(manifest.get("tasks") or [])
            if running:
                cur_s = f" ({self._current_harvest_label})" if self._current_harvest_label else ""
                state_line = f"🔄 Зараз шукаю ціни{cur_s}…"
            else:
                state_line = "🟢 На звʼязку, готовий до роботи"
            queue_line = ""
            if self._harvest_queue:
                q_names = ", ".join(str(j.get("label") or "?") for j in self._harvest_queue[:5])
                more_q = f" (+{len(self._harvest_queue) - 5})" if len(self._harvest_queue) > 5 else ""
                queue_line = f"\n• 📋 У черзі ({len(self._harvest_queue)}): {q_names}{more_q}"
            power_line = ""
            try:
                from omni_agent.core.power_manager import BlackoutPowerManager, read_system_power_status

                reading = self._power_reader() if callable(self._power_reader) else read_system_power_status()
                with BlackoutPowerManager(
                    db_path=self.db_path,
                    reader=(self._power_reader if callable(self._power_reader) else None),
                    ollama_transport=self.transport,
                ) as pm:
                    p_prof, _ = pm.evaluate(reading)
                    p_st = pm.get_state()
                pct_s = f"{reading.battery_pct}%" if reading.battery_pct is not None else "AC"
                lock_s = " · 🔒 recharge_lock" if p_st.get("recharge_lock") else ""
                power_line = f"\n• Живлення: {p_prof.label_uk} ({pct_s}{lock_s}) — /power"
            except Exception:
                pass
            return (
                f"📊 Стан помічника\n\n"
                f"• Робота: {state_line}"
                f"{queue_line}\n"
                f"• Товарів у списку: {t_count}\n"
                f"• Останній пошук: {self._last_run_summary}"
                f"{power_line}\n"
                f"• Перевірити локальний AI (Ollama/Gemma 4): /diag"
            )

        if cmd in ("/tasks", "/show"):
            if arg:
                bundle = self._get_bundle_from_db(arg)
                if bundle is not None:
                    await self.send_task_card(chat_id, bundle, max_offers=10)
                    return ""
                label = self._find_task_label(arg)
                return f"🔎 Для «{label}» ще немає знайдених цін. Натисніть «🛍 Мої товари» та оновіть ціни."
            await self.send_tasks_menu(chat_id)
            return ""

        if cmd == "/digest":
            await self.send_wardrobe_evening_digest(chat_id)
            return ""

        if cmd == "/taste":
            from omni_agent.core.preference_learner import PreferenceLearner
            from omni_agent.storage.sqlite_store import SQLiteStore

            store = SQLiteStore(self.db_path)
            try:
                summary = PreferenceLearner(store).summarize_taste_profile_uk()
            finally:
                store.close()
            await self.send_message(
                chat_id,
                summary,
                parse_mode="HTML",
                reply_markup={
                    "inline_keyboard": [
                        [{"text": "🌙 Топ-5 гардеробу зараз", "callback_data": "tasks"}],
                        [{"text": "🗑 Скинути профіль смаку", "callback_data": "fb_reset"}],
                    ]
                },
            )
            return ""

        if cmd == "/add":
            if not arg:
                self._awaiting_add_chats.add(chat_id)
                return "✍️ Напишіть товар, вимоги, заборони та бюджет (наприклад: Захисне скло Pixel 10 Pro, до 1500 грн, без XL):"
            added = await self._add_task_smart(arg)
            await self.send_message(
                chat_id,
                f"✅ <b>Додано до списку:</b>\n\n{self._format_task_settings_html(added)}\n\nЗнайти найкращі ціни просто зараз?",
                parse_mode="HTML",
                reply_markup={
                    "inline_keyboard": [
                        [
                            {"text": "🔍 Знайти ціни зараз", "callback_data": f"harvest:{added['task_id'][:50]}"},
                            {"text": "✏️ Підправити", "callback_data": f"refine:{added['task_id'][:50]}"},
                        ],
                        [{"text": "🛍 Мої товари", "callback_data": "tasks"}],
                    ]
                },
            )
            return ""

        if cmd == "/harvest":
            q_pos, dup = self._enqueue_harvest(chat_id, filter_task_id=arg or None, fast_scout=False)
            label = self._compact_task_label(self._find_task_label(arg), max_len=36) if arg else "усіх ваших товарів"
            if q_pos == 0:
                if arg:
                    return f"🔍 Шукаю найкращі ціни для <b>{_esc(label)}</b>…\nЩойно закінчу — надішлю фото, ціни й посилання."
                return "🔍 Оновлюю ціни для всіх ваших товарів…\nЩойно закінчу — надішлю фото, найкращі пропозиції та каталог."
            note = "вже в черзі" if dup else "додано в чергу"
            return (
                f"📋 <b>🔬 Глибокий пошук {note} (#{q_pos + 1})</b>: {_esc(label)}\n"
                f"<i>Запуститься автоматично після завершення поточного пошуку. Перевірити чергу: /status</i>"
            )

        if cmd == "/update":
            try:
                proc = subprocess.run(
                    ["git", "pull", "--ff-only", "origin", "main"],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                out = "\n".join(x for x in ((proc.stdout or "").strip(), (proc.stderr or "").strip()) if x)
                if proc.returncode != 0 and any(
                    k in out.lower() for k in ("would be overwritten", "local changes", "stash them")
                ):
                    # Preserve custom TG-* tasks, local archived tasks, and purchase_log before stashing
                    custom_tg_tasks = [
                        t
                        for t in (self._load_tasks_manifest().get("tasks") or [])
                        if str(t.get("task_id") or "").startswith("TG-")
                    ]
                    archive_path = self.tasks_path.parent / "archived_tasks.json"
                    local_archived_entries: list[dict[str, Any]] = []
                    if archive_path.exists():
                        try:
                            local_archived_entries = list(
                                json.loads(archive_path.read_text(encoding="utf-8")).get("archived_tasks") or []
                            )
                        except Exception:
                            local_archived_entries = []
                    plog_path = self.tasks_path.parent / "purchase_log.json"
                    local_purchases: list[dict[str, Any]] = []
                    if plog_path.exists():
                        try:
                            local_purchases = list(
                                json.loads(plog_path.read_text(encoding="utf-8")).get("purchases") or []
                            )
                        except Exception:
                            local_purchases = []

                    subprocess.run(
                        ["git", "stash", "push", "-m", "omni-tg-autoupdate"],
                        capture_output=True,
                        text=True,
                        timeout=15,
                    )
                    proc = subprocess.run(
                        ["git", "pull", "--ff-only", "origin", "main"],
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )
                    out = "\n".join(x for x in ((proc.stdout or "").strip(), (proc.stderr or "").strip()) if x)
                    if proc.returncode == 0:
                        # 1. Re-merge local archived_tasks.json
                        if local_archived_entries:
                            try:
                                remote_arch = (
                                    json.loads(archive_path.read_text(encoding="utf-8"))
                                    if archive_path.exists()
                                    else {"schema_version": "1.0", "archived_tasks": []}
                                )
                                arch_list = list(remote_arch.get("archived_tasks") or [])
                                seen_arch_ids = {str(x.get("task_id") or "") for x in arch_list}
                                added_arch = [
                                    x for x in local_archived_entries if str(x.get("task_id") or "") not in seen_arch_ids
                                ]
                                if added_arch:
                                    arch_list.extend(added_arch)
                                    remote_arch["archived_tasks"] = arch_list
                                    archive_path.write_text(
                                        json.dumps(remote_arch, ensure_ascii=False, indent=2), encoding="utf-8"
                                    )
                            except Exception:
                                pass
                        # 2. Re-merge local purchase_log.json
                        if local_purchases:
                            try:
                                remote_plog = (
                                    json.loads(plog_path.read_text(encoding="utf-8"))
                                    if plog_path.exists()
                                    else {"schema_version": "1.0", "purchases": []}
                                )
                                p_list = list(remote_plog.get("purchases") or [])
                                seen_p = {
                                    (str(x.get("offer_id") or ""), str(x.get("purchased_at") or "")) for x in p_list
                                }
                                added_p = [
                                    x
                                    for x in local_purchases
                                    if (str(x.get("offer_id") or ""), str(x.get("purchased_at") or "")) not in seen_p
                                ]
                                if added_p:
                                    p_list.extend(added_p)
                                    remote_plog["purchases"] = p_list
                                    plog_path.write_text(
                                        json.dumps(remote_plog, ensure_ascii=False, indent=2), encoding="utf-8"
                                    )
                            except Exception:
                                pass
                        # 3. Restore custom TG-* tasks and strip any archived task IDs from relay_tasks.json
                        manifest = self._load_tasks_manifest(include_archived=True)
                        archived_ids = self._load_archived_task_ids()
                        orig_tasks = list(manifest.get("tasks") or [])
                        filtered_tasks = [t for t in orig_tasks if str(t.get("task_id") or "") not in archived_ids]
                        existing_ids = {str(t.get("task_id") or "") for t in filtered_tasks}
                        added_back = [
                            t
                            for t in custom_tg_tasks
                            if str(t.get("task_id") or "") not in existing_ids
                            and str(t.get("task_id") or "") not in archived_ids
                        ]
                        if added_back or len(filtered_tasks) != len(orig_tasks):
                            manifest["tasks"] = filtered_tasks + added_back
                            self._save_tasks_manifest(manifest)

                        self._restart_requested = True
                        return "✅ Завантажив оновлення (покупки й архів збережено)! Перезапускаю бота на кілька секунд…"

                if proc.returncode != 0:
                    return f"⚠️ Не вдалося оновити автоматично:\n{out[:500]}"
                self._restart_requested = True
                if "already up to date" in out.lower():
                    return "✅ У вас уже найсвіжіша версія. Перезапускаю бота про всяк випадок…"
                return "✅ Завантажив оновлення! Перезапускаю бота на кілька секунд…"
            except Exception as exc:
                return f"😕 Не вдалося оновити: {exc}"

        if cmd == "/stop":
            cleared = len(self._harvest_queue)
            self._harvest_queue.clear()
            running = (self._active_proc is not None and self._active_proc.poll() is None) or (
                self._harvest_task is not None and not self._harvest_task.done()
            )
            if running:
                self._stop_requested = True
                if self._active_proc is not None and self._active_proc.poll() is None:
                    self._active_proc.terminate()
                q_msg = f" (та очищено чергу: {cleared})" if cleared > 0 else ""
                return f"⏹ Зупиняю пошук цін{q_msg}…"
            if cleared > 0:
                return f"⏹ Чергу пошуку очищено ({cleared})."
            return "ℹ️ Зараз пошук цін не виконується."

        # Plain text message that isn't a slash command: offer one-tap quick add!
        if not clean.startswith("/"):
            self._pending_quick_add[chat_id] = clean
            await self.send_message(
                chat_id,
                f"🤔 Додати <b>«{_esc(clean)}»</b> до вашого списку і знайти ціни?",
                parse_mode="HTML",
                reply_markup={
                    "inline_keyboard": [
                        [
                            {"text": "➕ Так, знайти ціни", "callback_data": "quick_add"},
                            {"text": "🛍 Мої товари", "callback_data": "tasks"},
                        ]
                    ]
                },
            )
            return ""

        return "🤔 Я не зрозумів цю команду. Скористайтеся кнопками меню нижче 👇"

    async def poll_once(self) -> int:
        if not self.bot_token:
            raise ValueError("OMNI_TG_BOT_TOKEN is not set")
        async with httpx.AsyncClient(timeout=35.0, transport=self.transport) as client:
            resp = await client.get(
                f"{self.api_base}/getUpdates",
                params={"offset": self._offset, "timeout": 25},
            )
            resp.raise_for_status()
            data = resp.json()

        updates = data.get("result") or []
        processed = 0
        if updates:
            max_uid = max(int(u.get("update_id") or 0) for u in updates)
            self._offset = max(self._offset, max_uid + 1)
            self._save_offset()

        for upd in updates:
            cb = upd.get("callback_query")
            if isinstance(cb, dict):
                cb_id = str(cb.get("id") or "")
                cb_data = str(cb.get("data") or "")
                cb_msg = cb.get("message") or {}
                cb_chat_id = (cb_msg.get("chat") or {}).get("id")
                cb_msg_id = cb_msg.get("message_id")
                if cb_chat_id is not None and cb_data:
                    await self.handle_callback(
                        int(cb_chat_id),
                        cb_id,
                        cb_data,
                        message_id=(int(cb_msg_id) if cb_msg_id is not None else None),
                    )
                    processed += 1
                continue

            msg = upd.get("message") or {}
            chat_id = (msg.get("chat") or {}).get("id")
            text = msg.get("text") or ""
            if chat_id is not None and text:
                reply = await self.handle_command(int(chat_id), str(text))
                if reply:
                    pm = "HTML" if ("<b>" in reply or "<i>" in reply) else None
                    await self.send_message(int(chat_id), reply, parse_mode=pm, reply_markup=MAIN_MENU_KEYBOARD)
                processed += 1
                if self._restart_requested:
                    break
        return processed

    async def _tick_power_manager(self, *, force: bool = False) -> Optional[Any]:
        """
        Zero-CPU periodic poll (default every 30s) of OS power status via BlackoutPowerManager.
        On mode transition: unloads Ollama models if entering PAUSED_LOW_BAT / RECHARGING_LOCKED
        and pushes a Telegram notification to all allowed chats.
        """
        import time as _time

        now_mono = _time.monotonic()
        poll_sec = float(os.environ.get("OMNI_POWER_POLL_SEC", "30") or 30)
        if not force and self._last_power_poll_ts > 0 and (now_mono - self._last_power_poll_ts) < poll_sec:
            return None
        self._last_power_poll_ts = now_mono

        try:
            from omni_agent.core.power_manager import (
                BlackoutPowerManager,
                format_transition_alert_html,
            )

            with BlackoutPowerManager(
                db_path=self.db_path,
                reader=(self._power_reader if callable(self._power_reader) else None),
                ollama_transport=self.transport,
            ) as pm:
                _profile, transition = pm.evaluate()
                if transition is None:
                    return None
                if transition.should_unload_ollama:
                    await pm.unload_ollama_models()

            alert_html = format_transition_alert_html(transition)
            for cid in sorted(self.allowed_chat_ids):
                try:
                    await self.send_message(
                        cid,
                        alert_html,
                        parse_mode="HTML",
                        reply_markup=MAIN_MENU_KEYBOARD,
                    )
                except Exception:
                    pass
            return transition
        except Exception:
            return None

    async def _dispatch_instant_super_deals(self, chat_id: int, bundles: list[dict[str, Any]]) -> int:
        """Send immediate Telegram alerts for >=45% super-deals on trusted channels with feedback buttons."""
        if not bundles:
            return 0
        try:
            from omni_agent.core.deal_radar import (
                build_feedback_keyboard,
                evaluate_wardrobe_deals,
                format_instant_deal_alert_html,
            )
            from omni_agent.storage.sqlite_store import SQLiteStore

            min_disc = float(os.environ.get("OMNI_INSTANT_DEAL_MIN_PCT", "45") or 45)
            store = SQLiteStore(self.db_path)
            sent_n = 0
            try:
                res = evaluate_wardrobe_deals(bundles, store, instant_discount_min=min_disc, only_wardrobe=True)
                for deal in res.get("instant_super_deals") or []:
                    await self.send_message(
                        chat_id,
                        format_instant_deal_alert_html(deal),
                        parse_mode="HTML",
                        reply_markup=build_feedback_keyboard(deal["offer_id"], deal["task_id"]),
                    )
                    store.mark_deal_alert_sent(
                        alert_key=deal["alert_key"],
                        offer_id=deal["offer_id"],
                        task_id=deal["task_id"],
                        alert_type="instant",
                        discount_pct=deal.get("discount_pct"),
                        landed_uah=deal.get("landed_uah"),
                    )
                    sent_n += 1
            finally:
                store.close()
            return sent_n
        except Exception:
            return 0

    async def send_wardrobe_evening_digest(self, chat_id: int, *, top_n: int = 5) -> int:
        """Compile Top-5 wardrobe deals across active wardrobe tasks and send evening digest with feedback buttons."""
        from omni_agent.core.deal_radar import (
            build_feedback_keyboard,
            evaluate_wardrobe_deals,
            format_evening_digest_html,
        )
        from omni_agent.storage.sqlite_store import SQLiteStore

        manifest = self._load_tasks_manifest()
        bundles: list[dict[str, Any]] = []
        for t in manifest.get("tasks") or []:
            tid = str(t.get("task_id") or "")
            if not tid:
                continue
            b = self._get_bundle_from_db(tid)
            if b:
                bundles.append(b)

        store = SQLiteStore(self.db_path)
        try:
            res = evaluate_wardrobe_deals(bundles, store, top_n=top_n, only_wardrobe=True)
            deals = res.get("evening_digest_top") or []
        finally:
            store.close()

        await self.send_message(
            chat_id,
            format_evening_digest_html(deals),
            parse_mode="HTML",
            reply_markup=MAIN_MENU_KEYBOARD,
        )
        # Send compact feedback keyboards for top deals so user can train the model in 1 tap
        for d in deals[:3]:
            btn_label = f"{d.get('task_label')}: {d.get('title', '')[:60]} ({_fmt_uah(d['landed_uah'])})"
            await self.send_message(
                chat_id,
                f"🎯 <b>Оцінка:</b> {_esc(btn_label)}",
                parse_mode="HTML",
                reply_markup=build_feedback_keyboard(d["offer_id"], d["task_id"]),
            )
        return len(deals)

    async def _maybe_send_evening_digest_tick(self) -> bool:
        """Fire once per local calendar day at OMNI_DIGEST_HOUR (default 20:00) if wardrobe deals exist."""
        if not self.allowed_chat_ids:
            return False
        if os.environ.get("OMNI_ENABLE_EVENING_DIGEST", "1").strip().lower() not in ("1", "true", "yes", "on"):
            return False
        now_local = datetime.now()
        target_hour = int(os.environ.get("OMNI_DIGEST_HOUR", "20") or 20)
        today_key = now_local.strftime("%Y-%m-%d")
        if now_local.hour < target_hour or getattr(self, "_last_evening_digest_date", "") == today_key:
            return False
        self._last_evening_digest_date = today_key
        primary_chat = sorted(self.allowed_chat_ids)[0]
        try:
            cnt = await self.send_wardrobe_evening_digest(primary_chat, top_n=5)
            return cnt > 0
        except Exception:
            return False

    async def _tick_research_scheduler(self) -> bool:
        """
        Periodically advance one background multi-wave research job from `ResearchJobQueue`
        when `OMNI_ENABLE_BG_RESEARCH=1`, no harvest is currently running, and Power Manager allows.
        Returns True if a background wave was triggered, False otherwise.
        """
        await self._maybe_send_evening_digest_tick()
        if os.environ.get("OMNI_ENABLE_BG_RESEARCH", "0").strip().lower() not in ("1", "true", "yes"):
            return False
        if not self.allowed_chat_ids:
            return False
        if self._harvest_task is not None and not self._harvest_task.done():
            return False

        import time as _time

        now_mono = _time.monotonic()
        interval_sec = float(os.environ.get("OMNI_BG_TICK_INTERVAL_SEC", "300") or 300)
        if self._last_bg_tick_ts > 0 and (now_mono - self._last_bg_tick_ts) < interval_sec:
            return False
        self._last_bg_tick_ts = now_mono

        try:
            from omni_agent.core.power_manager import BlackoutPowerManager
            from omni_agent.core.research_scheduler import (
                ResearchJobQueue,
                compute_research_tier,
                expand_wide_spectrum_queries,
            )

            allow_batt = os.environ.get("OMNI_ALLOW_BATTERY_AI", "0").strip().lower() in ("1", "true", "yes")
            with BlackoutPowerManager(
                db_path=self.db_path,
                reader=(self._power_reader if callable(self._power_reader) else None),
                ollama_transport=self.transport,
            ) as pm:
                p_prof, _ = pm.evaluate()
            effective_batt_ok = True if allow_batt else bool(p_prof.allow_bg_marathon)

            manifest = self._load_tasks_manifest()
            tasks_list = manifest.get("tasks") or []
            tasks_by_id = {str(t.get("task_id") or ""): t for t in tasks_list if t.get("task_id")}

            with ResearchJobQueue(db_path=self.db_path) as q:
                for tid, task_obj in tasks_by_id.items():
                    cfg = compute_research_tier(task_obj.get("max_budget_uah"))
                    if cfg.allow_background_marathon:
                        q.enqueue_or_update(task_obj)
                due_jobs = q.get_due_jobs(battery_ok=effective_batt_ok)

            if not due_jobs:
                return False

            job = due_jobs[0]
            tid = str(job["task_id"])
            task_obj = tasks_by_id.get(tid)
            if not task_obj:
                return False

            wave_idx = int(job.get("waves_completed") or 0)
            expanded_task = dict(task_obj)
            channels = list(expanded_task.get("channels") or ["rozetka", "prom", "aliexpress"])
            expanded_queries = expand_wide_spectrum_queries(
                expanded_task,
                wave=wave_idx,
                channels=channels,
            )
            if expanded_queries:
                expanded_task["channel_queries"] = expanded_queries

            self.output_dir.mkdir(parents=True, exist_ok=True)
            wave_manifest = self.output_dir / f"_bg_wave_{tid}_w{wave_idx}.json"
            wave_manifest.write_text(
                json.dumps({"manifest_version": "1.0", "tasks": [expanded_task]}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

            primary_chat = sorted(self.allowed_chat_ids)[0]
            pages_n = min(5, max(1, min(self._resolve_harvest_pages(expanded_task), p_prof.harvest_pages)))

            async def _run_wave() -> None:
                bundles = await self._run_harvest_background(
                    primary_chat,
                    filter_task_id=tid,
                    override_pages=pages_n,
                    custom_manifest_path=wave_manifest,
                    silent_no_change=True,
                )
                best_uah: Optional[float] = None
                med_uah: Optional[float] = None
                has_antibot = False
                if bundles:
                    b0 = bundles[0]
                    ranked = b0.get("ranked_offers") or []
                    prices = [
                        float((o.get("landed_cost") or {}).get("realistic_landed_uah") or 0.0)
                        for o in ranked
                        if float((o.get("landed_cost") or {}).get("realistic_landed_uah") or 0.0) > 0
                    ]
                    if prices:
                        best_uah = min(prices)
                        med_uah = self._calc_median(prices)
                    elif b0.get("manual_links"):
                        has_antibot = True

                with ResearchJobQueue(db_path=self.db_path) as q2:
                    if has_antibot and best_uah is None:
                        q2.mark_waiting_human(tid, "Антибот/CAPTCHA під час фонової хвилі")
                        await self.send_message(
                            primary_chat,
                            f"🛑 <b>Потрібна ваша перевірка (антибот)</b> для <b>{_esc(self._find_task_label(tid))}</b>.\n"
                            "Фоновий пошук поставлено на паузу (CAPTCHA ніколи не обходиться автоматично).",
                            parse_mode="HTML",
                            reply_markup={"inline_keyboard": [[{"text": "📦 Відкрити товар", "callback_data": f"show:{tid[:52]}"}]]},
                        )
                    else:
                        upd = q2.mark_wave_done(tid, best_landed_uah=best_uah, median_uah=med_uah)
                        if upd.get("is_price_drop_alert") and bundles:
                            drop = float(upd.get("drop_pct") or 0.0)
                            await self.send_message(
                                primary_chat,
                                f"📉 <b>Фоновий марафон знайшов знижку -{drop:.0f}%!</b>\n"
                                f"📦 {_esc(self._find_task_label(tid))} — від <b>{_fmt_uah(best_uah or 0)}</b> (хвиля #{wave_idx + 1})",
                                parse_mode="HTML",
                                reply_markup={"inline_keyboard": [[{"text": "🏆 Відкрити чарт", "callback_data": f"chart_all:{tid[:30]}:all:ralc"}]]},
                            )

            self._harvest_task = asyncio.create_task(_run_wave())
            return True
        except Exception:
            return False

    async def run_forever(self) -> int:
        update_flag = self.db_path.parent / "tg_just_updated.flag"
        if update_flag.exists():
            try:
                update_flag.unlink()
            except Exception:
                pass
            for cid in sorted(self.allowed_chat_ids):
                try:
                    await self.send_message(
                        cid,
                        "✅ <b>Бот оновлено і готовий до роботи!</b> Меню оновлено автоматично 👇",
                        parse_mode="HTML",
                        reply_markup=MAIN_MENU_KEYBOARD,
                    )
                except Exception:
                    pass

        while True:
            try:
                await self.poll_once()
                if self._restart_requested:
                    try:
                        update_flag.parent.mkdir(parents=True, exist_ok=True)
                        update_flag.write_text("1", encoding="utf-8")
                    except Exception:
                        pass
                    await self._ack_offset()
                    return RESTART_EXIT_CODE
                await self._tick_power_manager()
                await self._tick_research_scheduler()
            except asyncio.CancelledError:
                return 0
            except Exception:
                await asyncio.sleep(5.0)
