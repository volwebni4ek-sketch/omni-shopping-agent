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

RESTART_EXIT_CODE = 42


def _esc(val: Any) -> str:
    return html_lib.escape(str(val or ""), quote=True)


class TelegramRelayDaemon:
    """
    Zero-port-forwarding Telegram Bot pull-daemon for remote residential harvesting.
    Runs on the home PC/mini-PC and polls Telegram Bot API (`getUpdates`).
    Only whitelisted `allowed_chat_ids` can trigger `/harvest`, `/add`, `/tasks`, `/show`, `/update`, `/stop`.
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

        self._offset: int = 0
        self._active_proc: Optional[subprocess.Popen[str]] = None
        self._harvest_task: Optional[asyncio.Task[None]] = None
        self._last_run_summary: str = "Ще не запускався"
        self._restart_requested: bool = False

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
        async with httpx.AsyncClient(timeout=15.0, transport=self.transport) as client:
            await client.post(f"{self.api_base}/sendMessage", json=payload)

    async def send_photo(
        self,
        chat_id: int,
        photo_url: str,
        caption: str = "",
        *,
        parse_mode: Optional[str] = "HTML",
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
        """Return (image_url, model_label) from Level-2 CanonicalProducts or top ranked offer."""
        cps = bundle.get("canonical_products") or []
        for cp in cps:
            img = str(cp.get("primary_image_url") or "").strip()
            if img.startswith("http"):
                label = str(cp.get("display_name") or cp.get("canonical_id") or "")
                return img, label
        for off in bundle.get("ranked_offers") or []:
            img = str(off.get("image_url") or "").strip()
            if img.startswith("http"):
                return img, str(off.get("title") or "")[:60]
        return "", ""

    @staticmethod
    def format_task_results_html(bundle: dict[str, Any], max_offers: int = 8) -> str:
        """
        Format a task bundle as rich Telegram HTML with clickable links, landed cost,
        channel, condition/orders, and brief engineering tradeoff description.
        """
        task = bundle.get("task") or {}
        tid = str(bundle.get("task_id") or task.get("task_id") or "")
        query = str(task.get("raw_query") or tid)
        ranked = bundle.get("ranked_offers") or []
        cps = bundle.get("canonical_products") or []

        lines = [f"📦 <b>{_esc(query)}</b>", f"<code>{_esc(tid)}</code>"]

        if cps:
            cp_names = [
                f"{_esc(cp.get('display_name'))} ({round(cp['min_landed_uah'])} ₴)"
                if cp.get("min_landed_uah")
                else _esc(cp.get("display_name"))
                for cp in cps[:4]
            ]
            lines.append("🏷 Моделі: " + " · ".join(cp_names))

        if not ranked:
            lines.append("ℹ️ Поки немає збережених пропозицій. Надішліть <code>/harvest " + _esc(tid) + "</code>")
            return "\n".join(lines)

        lines.append("")
        for idx, off in enumerate(ranked[:max_offers], start=1):
            lc = off.get("landed_cost") or {}
            cond = off.get("condition") or {}
            landed = round(float(lc.get("realistic_landed_uah") or 0.0))
            ch = str(off.get("channel") or "").upper()
            route = str(off.get("route_country") or "UA").upper()
            title = str(off.get("title") or "Товар")[:75]
            url = str(off.get("url") or "")
            raw_p = float(off.get("price_raw") or 0.0)
            cur = str(off.get("currency") or "UAH").upper()
            orig_str = f"{round(raw_p)} ₴" if cur == "UAH" else f"{raw_p:.2f} {cur}"

            meta_bits: list[str] = [f"{ch}/{route}", orig_str]
            cond_code = str(cond.get("code") or "")
            if cond_code and cond_code != "brand_new":
                meta_bits.append(cond_code)
            sold = int(off.get("orders_or_reviews") or 0)
            rating = off.get("seller_rating")
            if sold > 0:
                meta_bits.append(f"{sold} прод.")
            if rating:
                meta_bits.append(f"{rating}★")

            star = "★ " if idx == 1 else ""
            link_part = f'<a href="{_esc(url)}">{_esc(title)}</a>' if url.startswith("http") else _esc(title)
            desc = str(off.get("tradeoff_summary_uk") or lc.get("notes_uk") or "").strip()
            desc_line = f"\n   <i>{_esc(desc[:140])}</i>" if desc else ""
            lines.append(
                f"{idx}. {star}<b>{landed:,} ₴</b> — {link_part}\n"
                f"   [{_esc(' · '.join(meta_bits))}]{desc_line}".replace(",", " ")
            )

        return "\n".join(lines)

    async def send_task_card(self, chat_id: int, bundle: dict[str, Any], max_offers: int = 8) -> None:
        """Send product hero photo first (if available), followed by clickable offer list."""
        photo_url, model_label = self._pick_bundle_hero_photo(bundle)
        task = bundle.get("task") or {}
        tid = str(bundle.get("task_id") or task.get("task_id") or "")
        body_html = self.format_task_results_html(bundle, max_offers=max_offers)

        if photo_url:
            # If body fits in Telegram's 1024-char photo caption, send as single rich photo card
            if len(body_html) <= 950:
                ok = await self.send_photo(chat_id, photo_url, caption=body_html, parse_mode="HTML")
                if ok:
                    return
            else:
                cap = f"🖼 <b>{_esc(model_label or tid)}</b> (<code>{_esc(tid)}</code>)"
                await self.send_photo(chat_id, photo_url, caption=cap, parse_mode="HTML")

        await self.send_message(chat_id, body_html, parse_mode="HTML")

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
        try:
            cmd = [sys.executable, str(self.harvester_script), "--tasks", str(self.tasks_path)]
            if self.use_chrome:
                cmd.append("--chrome")
            if filter_task_id:
                manifest = self._load_tasks_manifest()
                matched = [t for t in manifest.get("tasks", []) if t.get("task_id") == filter_task_id]
                if not matched:
                    await self.send_message(chat_id, f"❌ Задачу `{filter_task_id}` не знайдено у {self.tasks_path.name}.")
                    return
                tmp_manifest = self.output_dir / f"_tg_{filter_task_id}.json"
                self.output_dir.mkdir(parents=True, exist_ok=True)
                tmp_manifest.write_text(
                    json.dumps({"manifest_version": "1.0", "tasks": matched}, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                cmd[3] = str(tmp_manifest)

            self._active_proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            rc = await asyncio.to_thread(self._active_proc.wait)
            self._active_proc = None

            if rc != 0:
                self._last_run_summary = f"Помилка харвесту (exit={rc}) о {datetime.now(timezone.utc).strftime('%H:%M UTC')}"
                await self.send_message(chat_id, f"⚠️ Харвест завершився з кодом {rc}.")
                return

            latest_json = self.output_dir / "latest_relay_result.json"
            if self.run_ingest and latest_json.exists():
                from omni_agent.storage.relay_ingest import ingest_relay_file

                bundles = await ingest_relay_file(latest_json, db_path=self.db_path)
                self._last_run_summary = (
                    f"✅ Харвест завершено о {datetime.now(timezone.utc).strftime('%H:%M UTC')} "
                    f"({len(bundles)} задач)"
                )
                for b in bundles[:6]:
                    await self.send_task_card(chat_id, b, max_offers=6)
            else:
                self._last_run_summary = f"✅ Харвест завершено о {datetime.now(timezone.utc).strftime('%H:%M UTC')}"
                await self.send_message(chat_id, self._last_run_summary)

            catalog_html = self.output_dir / "CATALOG_REPORT.html"
            if catalog_html.exists():
                await self.send_document(chat_id, catalog_html, caption="📦 Оновлений 5-канальний каталог")
        except Exception as exc:
            self._active_proc = None
            await self.send_message(chat_id, f"❌ Помилка під час запуску: {type(exc).__name__}: {exc}")

    async def handle_command(self, chat_id: int, text: str) -> str:
        clean = (text or "").strip()
        if not self.is_authorized(chat_id):
            if not self.allowed_chat_ids:
                return (
                    f"🔒 Доступ не налаштовано. Ваш chat_id: `{chat_id}`.\n"
                    f"Додайте `OMNI_TG_ALLOWED_CHAT_IDS={chat_id}` у .env на домашньому ПК."
                )
            return "⛔ Доступ заборонено."

        parts = clean.split(maxsplit=1)
        cmd = parts[0].lower().split("@")[0]
        arg = parts[1].strip() if len(parts) > 1 else ""

        if cmd in ("/start", "/help"):
            return (
                "🤖 Omni Shopping Remote Harvester\n\n"
                "/status — стан демона та останній запуск\n"
                "/tasks — усі задачі з фото, посиланнями та пропозиціями\n"
                "/show <task_id> — детальна картка конкретного товару з фото й посиланнями\n"
                "/add <запит> — додати нову задачу\n"
                "/harvest [task_id] — запустити збір з домашнього IP\n"
                "/update — підтягнути оновлення коду з GitHub і перезапустити бота\n"
                "/stop — зупинити активний збір"
            )

        if cmd == "/status":
            running = self._harvest_task is not None and not self._harvest_task.done()
            manifest = self._load_tasks_manifest()
            t_count = len(manifest.get("tasks") or [])
            return (
                f"📡 Стан: {'🔄 ВИКОНУЄТЬСЯ ХАРВЕСТ' if running else '🟢 Очікую команд'}\n"
                f"📋 Задач у маніфесті: {t_count}\n"
                f"🕒 Останній результат:\n{self._last_run_summary}"
            )

        if cmd in ("/tasks", "/show"):
            if arg:
                bundle = self._get_bundle_from_db(arg)
                if bundle is not None:
                    await self.send_task_card(chat_id, bundle, max_offers=10)
                    return ""
                return f"ℹ️ Для `{arg}` ще немає зібраних пропозицій у базі. Запустіть `/harvest {arg}`."

            manifest = self._load_tasks_manifest()
            tasks = manifest.get("tasks") or []
            if not tasks:
                return "📭 Черга задач порожня."

            sent_cards = 0
            summary_lines = [f"📋 <b>Задачі ({len(tasks)}):</b>"]
            for t in tasks[:15]:
                tid = str(t.get("task_id") or "")
                q = str(t.get("raw_query") or "")[:65]
                bundle = self._get_bundle_from_db(tid)
                if bundle and (bundle.get("ranked_offers") or []):
                    top = bundle["ranked_offers"][0]
                    min_p = round(float((top.get("landed_cost") or {}).get("realistic_landed_uah") or 0))
                    summary_lines.append(
                        f"• <code>{_esc(tid)}</code> — від <b>{min_p:,} ₴</b> ({len(bundle['ranked_offers'])} оферів) — {_esc(q)}".replace(",", " ")
                    )
                    if sent_cards < 5:
                        await self.send_task_card(chat_id, bundle, max_offers=5)
                        sent_cards += 1
                else:
                    summary_lines.append(f"• <code>{_esc(tid)}</code> — ще не зібрано — {_esc(q)}")

            if sent_cards == 0:
                await self.send_message(chat_id, "\n".join(summary_lines), parse_mode="HTML")
                return ""
            summary_lines.append("\nДля деталей по будь-якій задачі: <code>/show TASK_ID</code>")
            await self.send_message(chat_id, "\n".join(summary_lines), parse_mode="HTML")
            return ""

        if cmd == "/add":
            if not arg:
                return "Використання: `/add UNI-T UT210E`"
            added = self._add_task(arg)
            return f"➕ Додано задачу `{added['task_id']}`: {added['raw_query']}"

        if cmd == "/harvest":
            if self._harvest_task is not None and not self._harvest_task.done():
                return "⏳ Харвест уже запущено. Дочекайтесь завершення або надішліть /stop."
            self._harvest_task = asyncio.create_task(
                self._run_harvest_background(chat_id, filter_task_id=arg or None)
            )
            target = f"задачі `{arg}`" if arg else "усіх задач"
            return f"🚀 Запущено домашній харвест для {target}. Після завершення надішлю фото, посилання та HTML-каталог."

        if cmd == "/update":
            try:
                proc = subprocess.run(
                    ["git", "pull", "--ff-only", "origin", "main"],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                out = (proc.stdout or proc.stderr or "").strip()
                if proc.returncode != 0:
                    return f"⚠️ Помилка git pull:\n{out[:500]}"
                self._restart_requested = True
                return f"🔄 Оновлення застосовано:\n{out[:400]}\n\nПерезапускаю бота..."
            except Exception as exc:
                return f"❌ Не вдалося оновити: {exc}"

        if cmd == "/stop":
            if self._active_proc is not None and self._active_proc.poll() is None:
                self._active_proc.terminate()
                return "🛑 Сигнал зупинки надіслано."
            return "ℹ️ Зараз немає активного процесу харвесту."

        return "Невідома команда. Надішліть /help."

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
        for upd in updates:
            uid = int(upd.get("update_id") or 0)
            self._offset = max(self._offset, uid + 1)
            msg = upd.get("message") or {}
            chat_id = (msg.get("chat") or {}).get("id")
            text = msg.get("text") or ""
            if chat_id is not None and text:
                reply = await self.handle_command(int(chat_id), str(text))
                if reply:
                    await self.send_message(int(chat_id), reply)
                processed += 1
        return processed

    async def run_forever(self) -> int:
        while True:
            try:
                await self.poll_once()
                if self._restart_requested:
                    return RESTART_EXIT_CODE
            except asyncio.CancelledError:
                return 0
            except Exception:
                await asyncio.sleep(5.0)
