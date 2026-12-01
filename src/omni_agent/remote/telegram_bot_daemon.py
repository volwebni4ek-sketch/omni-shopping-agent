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

from omni_agent.remote.task_refiner import refine_task_from_instructions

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
    "amazon_de": "Amazon DE 🇩🇪",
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
        self._awaiting_refine_chats: dict[int, str] = {}
        self._pending_quick_add: dict[int, str] = {}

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
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text[:4000],
            "disable_web_page_preview": True,
        }
        if parse_mode:
            payload["parse_mode"] = parse_mode
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        async with httpx.AsyncClient(timeout=15.0, transport=self.transport) as client:
            await client.post(f"{self.api_base}/sendMessage", json=payload)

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

    def _load_tasks_manifest(self) -> dict[str, Any]:
        if not self.tasks_path.exists():
            return {"manifest_version": "1.0", "tasks": []}
        return json.loads(self.tasks_path.read_text(encoding="utf-8"))

    def _save_tasks_manifest(self, data: dict[str, Any]) -> None:
        self.tasks_path.parent.mkdir(parents=True, exist_ok=True)
        self.tasks_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def _find_task_label(self, task_id: str) -> str:
        manifest = self._load_tasks_manifest()
        for t in manifest.get("tasks") or []:
            if str(t.get("task_id") or "") == task_id:
                return str(t.get("raw_query") or task_id)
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
        if mpns:
            lines.append(f"🏷 <b>Моделі:</b> {_esc(', '.join(mpns[:8]))}")
        if channels:
            lines.append(f"🏪 <b>Магазини:</b> {_esc(', '.join(channels))}")
        if sq:
            lines.append("🔎 <b>Запити:</b> " + _esc(" · ".join(sq[:5])))
        if excludes:
            lines.append(f"🚫 <b>Виключити:</b> {_esc(', '.join(excludes[:6]))}")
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
            return store.get_task_bundle(task_id)
        finally:
            store.close()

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
    def format_task_results_html(bundle: dict[str, Any], max_offers: int = 8) -> str:
        task = bundle.get("task") or {}
        tid = str(bundle.get("task_id") or task.get("task_id") or "")
        query = str(task.get("raw_query") or tid)
        ranked = bundle.get("ranked_offers") or []
        cps = bundle.get("canonical_products") or []

        lines = [f"🛍 <b>{_esc(query)}</b>"]

        if cps:
            cp_names = [
                f"{_esc(cp.get('display_name'))} (від {_fmt_uah(cp['min_landed_uah'])})"
                if cp.get("min_landed_uah")
                else _esc(cp.get("display_name"))
                for cp in cps[:4]
            ]
            lines.append("🏷 <b>Моделі:</b> " + " · ".join(cp_names))

        if not ranked:
            lines.append("\nПоки немає знайдених пропозицій. Натисніть «🔄 Оновити ціни» нижче.")
            return "\n".join(lines)

        lines.append("")
        for idx, off in enumerate(ranked[:max_offers], start=1):
            lc = off.get("landed_cost") or {}
            cond = off.get("condition") or {}
            landed = round(float(lc.get("realistic_landed_uah") or 0.0))
            ch_raw = str(off.get("channel") or "").lower()
            ch_label = CHANNEL_LABELS.get(ch_raw, ch_raw.upper() or "Магазин")
            title = str(off.get("title") or "Товар")[:72]
            url = str(off.get("url") or "")
            raw_p = float(off.get("price_raw") or 0.0)
            cur = str(off.get("currency") or "UAH").upper()

            meta_bits: list[str] = [ch_label]
            if cur != "UAH" and raw_p > 0:
                meta_bits.append(f"{raw_p:.2f} {cur}")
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

            prefix = MEDALS.get(idx, f"{idx}. ")
            link_part = f'<a href="{_esc(url)}">{_esc(title)}</a>' if url.startswith("http") else _esc(title)
            desc = str(off.get("tradeoff_summary_uk") or lc.get("notes_uk") or "").strip()
            desc_line = f"\n   <i>{_esc(desc[:120])}</i>" if desc else ""
            lines.append(
                f"{prefix}<b>{_fmt_uah(landed)}</b> — {link_part}\n"
                f"   {_esc(' · '.join(meta_bits))}{desc_line}"
            )

        return "\n".join(lines)

    @staticmethod
    def _build_task_card_buttons(bundle: dict[str, Any]) -> dict[str, Any]:
        tid = str(bundle.get("task_id") or (bundle.get("task") or {}).get("task_id") or "")
        rows: list[list[dict[str, str]]] = []
        ranked = bundle.get("ranked_offers") or []
        if ranked:
            top_oid = str(ranked[0].get("offer_id") or "")
            if top_oid and len(top_oid) <= 48:
                rows.append(
                    [
                        {"text": "✅ Купив (#1)", "callback_data": f"dec:APPROVE:{top_oid}"},
                        {"text": "👀 Слідкую (#1)", "callback_data": f"dec:WATCH:{top_oid}"},
                    ]
                )
        rows.append(
            [
                {"text": "🔄 Оновити ціни", "callback_data": f"harvest:{tid[:50]}"},
                {"text": "✏️ Переформувати", "callback_data": f"refine:{tid[:50]}"},
            ]
        )
        rows.append(
            [
                {"text": "⬅️ До списку товарів", "callback_data": "tasks"},
                {"text": "🗑 Видалити", "callback_data": f"delete:{tid[:50]}"},
            ]
        )
        return {"inline_keyboard": rows}

    async def send_task_card(self, chat_id: int, bundle: dict[str, Any], max_offers: int = 8) -> None:
        photo_url, model_label = self._pick_bundle_hero_photo(bundle)
        task = bundle.get("task") or {}
        query = str(task.get("raw_query") or model_label or "Товар")
        body_html = self.format_task_results_html(bundle, max_offers=max_offers)
        inline_kb = self._build_task_card_buttons(bundle)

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
            "Натисніть на товар, щоб подивитися фото й найкращі ціни, або 🔄 — щоб оновити його ціни:\n",
        ]
        for idx, t in enumerate(tasks[:15], start=1):
            tid = str(t.get("task_id") or "")
            raw_q = str(t.get("raw_query") or tid)
            short_label = raw_q[:30] + ("…" if len(raw_q) > 30 else "")
            bundle = self._get_bundle_from_db(tid)
            if bundle and (bundle.get("ranked_offers") or []):
                top = bundle["ranked_offers"][0]
                min_p = round(float((top.get("landed_cost") or {}).get("realistic_landed_uah") or 0))
                offers_cnt = len(bundle["ranked_offers"])
                btn_text = f"✅ {short_label} · {_fmt_uah(min_p)}"
                lines.append(f"{idx}. <b>{_esc(raw_q)}</b> — від <b>{_fmt_uah(min_p)}</b> ({offers_cnt} проп.)")
            else:
                btn_text = f"🔎 {short_label}"
                lines.append(f"{idx}. <b>{_esc(raw_q)}</b> — <i>ще не перевіряли</i>")

            inline_rows.append(
                [
                    {"text": btn_text[:60], "callback_data": f"show:{tid[:52]}"},
                    {"text": "🔄", "callback_data": f"harvest:{tid[:50]}"},
                ]
            )

        inline_rows.append(
            [
                {"text": "🔍 Оновити всі ціни", "callback_data": "harvest_all"},
                {"text": "➕ Додати товар", "callback_data": "add_prompt"},
            ]
        )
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

    async def _run_harvest_background(self, chat_id: int, filter_task_id: Optional[str] = None) -> None:
        self._stop_requested = False
        try:
            tasks_arg = self.tasks_path
            if filter_task_id:
                manifest = self._load_tasks_manifest()
                matched = [t for t in manifest.get("tasks", []) if t.get("task_id") == filter_task_id]
                if not matched:
                    await self.send_message(
                        chat_id,
                        "😕 Цей товар не знайдено у списку. Можливо, його вже видалили.",
                        reply_markup=MAIN_MENU_KEYBOARD,
                    )
                    return
                tmp_manifest = self.output_dir / f"_tg_{filter_task_id}.json"
                self.output_dir.mkdir(parents=True, exist_ok=True)
                tmp_manifest.write_text(
                    json.dumps({"manifest_version": "1.0", "tasks": matched}, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                tasks_arg = tmp_manifest

            cmd = [
                sys.executable,
                str(self.harvester_script),
                "--tasks",
                str(tasks_arg),
                "--output-dir",
                str(self.output_dir),
            ]
            if self.use_chrome:
                cmd.append("--chrome")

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
            out_text, _ = await asyncio.to_thread(self._active_proc.communicate)
            rc = self._active_proc.returncode
            self._active_proc = None

            if rc != 0:
                friendly_msg, detail = _diagnose_harvest_error(rc, out_text, stopped_by_user=self._stop_requested)
                now_str = datetime.now(timezone.utc).strftime("%H:%M UTC")
                self._last_run_summary = f"{friendly_msg} ({now_str})"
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
                return

            latest_json = self.output_dir / "latest_relay_result.json"
            now_str = datetime.now(timezone.utc).strftime("%H:%M UTC")
            if self.run_ingest and latest_json.exists():
                from omni_agent.storage.relay_ingest import ingest_relay_file

                bundles = await ingest_relay_file(latest_json, db_path=self.db_path)
                self._last_run_summary = f"✅ Оновлено ціни для {len(bundles)} товар(ів) о {now_str}"
                for b in bundles[:6]:
                    await self.send_task_card(chat_id, b, max_offers=6)
            else:
                self._last_run_summary = f"✅ Пошук цін завершено о {now_str}"
                await self.send_message(chat_id, self._last_run_summary, reply_markup=MAIN_MENU_KEYBOARD)

            catalog_html = self.output_dir / "CATALOG_REPORT.html"
            if catalog_html.exists():
                await self.send_document(chat_id, catalog_html, caption="📦 Повний каталог знайдених пропозицій")
        except Exception as exc:
            self._active_proc = None
            await self.send_message(
                chat_id,
                f"😕 Щось пішло не так під час пошуку цін.\n<i>{_esc(type(exc).__name__)}: {_esc(exc)}</i>",
                parse_mode="HTML",
                reply_markup=MAIN_MENU_KEYBOARD,
            )

    async def handle_callback(self, chat_id: int, callback_id: str, data: str) -> None:
        if not self.is_authorized(chat_id):
            await self.answer_callback(callback_id, "⛔ Доступ заборонено")
            return

        if data == "tasks":
            await self.answer_callback(callback_id)
            await self.send_tasks_menu(chat_id)
            return

        if data == "add_prompt":
            self._awaiting_add_chats.add(chat_id)
            await self.answer_callback(callback_id)
            await self.send_message(
                chat_id,
                "✍️ Напишіть назву товару, який шукаємо (наприклад: <b>UNI-T UT210E</b> або <b>Монітор LG 43 4K</b>):",
                parse_mode="HTML",
                reply_markup=MAIN_MENU_KEYBOARD,
            )
            return

        if data == "quick_add":
            pending = self._pending_quick_add.pop(chat_id, "")
            if not pending:
                await self.answer_callback(callback_id, "Напишіть назву товару ще раз")
                return
            added = self._add_task(pending)
            await self.answer_callback(callback_id, "✅ Додано! Шукаю ціни…")
            reply = await self.handle_command(chat_id, f"/harvest {added['task_id']}")
            if reply:
                await self.send_message(chat_id, reply, parse_mode="HTML", reply_markup=MAIN_MENU_KEYBOARD)
            return

        if data == "harvest_all":
            await self.answer_callback(callback_id, "🔍 Шукаю найкращі ціни…")
            reply = await self.handle_command(chat_id, "/harvest")
            if reply:
                await self.send_message(chat_id, reply, parse_mode="HTML", reply_markup=MAIN_MENU_KEYBOARD)
            return

        if data.startswith("show:"):
            tid = data.split(":", 1)[1]
            await self.answer_callback(callback_id)
            bundle = self._get_bundle_from_db(tid)
            if bundle is not None:
                await self.send_task_card(chat_id, bundle, max_offers=8)
            else:
                task_obj = self._get_task_from_manifest(tid)
                header = self._format_task_settings_html(task_obj) if task_obj else f"🛍 <b>{_esc(self._find_task_label(tid))}</b>"
                await self.send_message(
                    chat_id,
                    f"{header}\n\n🔎 Ще не перевіряли ціни. Можете одразу запустити пошук або змінити вимоги 👇",
                    parse_mode="HTML",
                    reply_markup={
                        "inline_keyboard": [
                            [
                                {"text": "🔍 Знайти ціни", "callback_data": f"harvest:{tid[:50]}"},
                                {"text": "✏️ Переформувати", "callback_data": f"refine:{tid[:50]}"},
                            ],
                            [
                                {"text": "⬅️ До списку товарів", "callback_data": "tasks"},
                                {"text": "🗑 Видалити", "callback_data": f"delete:{tid[:50]}"},
                            ],
                        ]
                    },
                )
            return

        if data.startswith("refine:"):
            tid = data.split(":", 1)[1]
            task_obj = self._get_task_from_manifest(tid)
            if not task_obj:
                await self.answer_callback(callback_id, "Товар не знайдено")
                return
            self._awaiting_add_chats.discard(chat_id)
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

        if data.startswith("harvest:"):
            tid = data.split(":", 1)[1]
            label = self._find_task_label(tid)
            await self.answer_callback(callback_id, f"🔍 Шукаю {label[:40]}…")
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

        if data.startswith("dec:"):
            parts = data.split(":", 2)
            if len(parts) == 3:
                _, decision, offer_id = parts
                from omni_agent.storage.sqlite_store import SQLiteStore

                store = SQLiteStore(self.db_path)
                try:
                    store.update_human_decision(offer_id=offer_id, decision=decision, notes="Via Telegram")
                finally:
                    store.close()
                nice_label = "✅ Позначено як куплене" if decision == "APPROVE" else "👀 Додано у відстеження"
                await self.answer_callback(callback_id, nice_label)
                await self.send_message(
                    chat_id,
                    f"{nice_label}! Я врахую ваш вибір у майбутніх рекомендаціях.",
                    reply_markup=MAIN_MENU_KEYBOARD,
                )
                return

        await self.answer_callback(callback_id)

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

        # If user tapped "➕ Додати товар" and now sent plain product name
        if chat_id in self._awaiting_add_chats and not clean.startswith("/"):
            self._awaiting_add_chats.discard(chat_id)
            added = self._add_task(clean)
            await self.send_message(
                chat_id,
                f"✅ Додано до списку:\n<b>{_esc(added['raw_query'])}</b>\n\nЗнайти найкращі ціни просто зараз?",
                parse_mode="HTML",
                reply_markup={
                    "inline_keyboard": [
                        [
                            {"text": "🔍 Знайти ціни зараз", "callback_data": f"harvest:{added['task_id'][:50]}"},
                            {"text": "🛍 Мої товари", "callback_data": "tasks"},
                        ]
                    ]
                },
            )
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
                "• <b>➕ Додати товар</b> — додати новий товар (або просто напишіть його назву в чат)\n"
                "• <b>📊 Стан</b> — перевірити, чи все працює на домашньому ПК\n"
                "• <b>⚙️ Оновити бота</b> — завантажити найсвіжішу версію",
                parse_mode="HTML",
                reply_markup=MAIN_MENU_KEYBOARD,
            )
            return ""

        if cmd == "/add_prompt":
            self._awaiting_add_chats.add(chat_id)
            await self.send_message(
                chat_id,
                "✍️ Напишіть назву товару, який шукаємо (наприклад: <b>UNI-T UT210E</b> або <b>Монітор LG 43 4K</b>):",
                parse_mode="HTML",
                reply_markup=MAIN_MENU_KEYBOARD,
            )
            return ""

        if cmd == "/status":
            running = self._harvest_task is not None and not self._harvest_task.done()
            manifest = self._load_tasks_manifest()
            t_count = len(manifest.get("tasks") or [])
            state_line = "🔄 Зараз шукаю ціни…" if running else "🟢 На звʼязку, готовий до роботи"
            return (
                f"📊 Стан помічника\n\n"
                f"• Робота: {state_line}\n"
                f"• Товарів у списку: {t_count}\n"
                f"• Останній пошук: {self._last_run_summary}"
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

        if cmd == "/add":
            if not arg:
                self._awaiting_add_chats.add(chat_id)
                return "✍️ Напишіть назву товару, який шукаємо (наприклад: UNI-T UT210E):"
            added = self._add_task(arg)
            await self.send_message(
                chat_id,
                f"✅ Додано до списку:\n<b>{_esc(added['raw_query'])}</b>\n\nЗнайти найкращі ціни просто зараз?",
                parse_mode="HTML",
                reply_markup={
                    "inline_keyboard": [
                        [
                            {"text": "🔍 Знайти ціни зараз", "callback_data": f"harvest:{added['task_id'][:50]}"},
                            {"text": "🛍 Мої товари", "callback_data": "tasks"},
                        ]
                    ]
                },
            )
            return ""

        if cmd == "/harvest":
            if self._harvest_task is not None and not self._harvest_task.done():
                return "⏳ Пошук цін уже триває. Зачекайте кілька хвилин або натисніть «⏹ Зупинити»."
            self._harvest_task = asyncio.create_task(
                self._run_harvest_background(chat_id, filter_task_id=arg or None)
            )
            if arg:
                label = self._find_task_label(arg)
                return f"🔍 Шукаю найкращі ціни для <b>{_esc(label)}</b>…\nЩойно закінчу — надішлю фото, ціни й посилання."
            return "🔍 Оновлюю ціни для всіх ваших товарів…\nЩойно закінчу — надішлю фото, найкращі пропозиції та каталог."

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
                    # Preserve any custom TG-* tasks added via Telegram before stashing
                    custom_tg_tasks = [
                        t
                        for t in (self._load_tasks_manifest().get("tasks") or [])
                        if str(t.get("task_id") or "").startswith("TG-")
                    ]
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
                    if proc.returncode == 0 and custom_tg_tasks:
                        manifest = self._load_tasks_manifest()
                        existing_ids = {str(t.get("task_id") or "") for t in (manifest.get("tasks") or [])}
                        added_back = [t for t in custom_tg_tasks if str(t.get("task_id") or "") not in existing_ids]
                        if added_back:
                            manifest.setdefault("tasks", []).extend(added_back)
                            self._save_tasks_manifest(manifest)
                    if proc.returncode == 0:
                        self._restart_requested = True
                        return "✅ Завантажив оновлення (локальні правки збережено в резерв)! Перезапускаю бота на кілька секунд…"

                if proc.returncode != 0:
                    return f"⚠️ Не вдалося оновити автоматично:\n{out[:500]}"
                self._restart_requested = True
                if "already up to date" in out.lower():
                    return "✅ У вас уже найсвіжіша версія. Перезапускаю бота про всяк випадок…"
                return "✅ Завантажив оновлення! Перезапускаю бота на кілька секунд…"
            except Exception as exc:
                return f"😕 Не вдалося оновити: {exc}"

        if cmd == "/stop":
            if self._active_proc is not None and self._active_proc.poll() is None:
                self._stop_requested = True
                self._active_proc.terminate()
                return "⏹ Зупиняю пошук цін…"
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
                cb_chat_id = ((cb.get("message") or {}).get("chat") or {}).get("id")
                if cb_chat_id is not None and cb_data:
                    await self.handle_callback(int(cb_chat_id), cb_id, cb_data)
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

    async def run_forever(self) -> int:
        while True:
            try:
                await self.poll_once()
                if self._restart_requested:
                    await self._ack_offset()
                    return RESTART_EXIT_CODE
            except asyncio.CancelledError:
                return 0
            except Exception:
                await asyncio.sleep(5.0)
