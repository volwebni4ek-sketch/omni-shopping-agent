from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import httpx


class TelegramRelayDaemon:
    """
    Zero-port-forwarding Telegram Bot pull-daemon for remote residential harvesting.
    Runs on the home PC/mini-PC and polls Telegram Bot API (`getUpdates`).
    Only whitelisted `allowed_chat_ids` can trigger `/harvest`, `/add`, `/stop`, etc.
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

    @property
    def api_base(self) -> str:
        return f"https://api.telegram.org/bot{self.bot_token}"

    def is_authorized(self, chat_id: int) -> bool:
        return bool(self.allowed_chat_ids) and chat_id in self.allowed_chat_ids

    async def send_message(self, chat_id: int, text: str) -> None:
        if not self.bot_token:
            return
        async with httpx.AsyncClient(timeout=15.0, transport=self.transport) as client:
            await client.post(
                f"{self.api_base}/sendMessage",
                json={"chat_id": chat_id, "text": text[:4000], "disable_web_page_preview": True},
            )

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
                # Write temporary single-task manifest if filtering by task_id
                manifest = self._load_tasks_manifest()
                matched = [t for t in manifest.get("tasks", []) if t.get("task_id") == filter_task_id]
                if not matched:
                    await self.send_message(chat_id, f"❌ Задачу `{filter_task_id}` не знайдено у {self.tasks_path.name}.")
                    return
                tmp_manifest = self.output_dir / f"_tg_{filter_task_id}.json"
                self.output_dir.mkdir(parents=True, exist_ok=True)
                tmp_manifest.write_text(json.dumps({"manifest_version": "1.0", "tasks": matched}, ensure_ascii=False, indent=2), encoding="utf-8")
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
                lines = [f"✅ Харвест та аналітика завершені ({len(bundles)} задач):"]
                for b in bundles[:10]:
                    ranked = b.get("ranked_offers") or []
                    if ranked:
                        top = ranked[0]
                        lines.append(
                            f"• {b['task_id']}: {round(top['landed_cost']['realistic_landed_uah'])} ₴ "
                            f"({top['channel']}) — {top['title'][:45]}"
                        )
                    else:
                        lines.append(f"• {b['task_id']}: 0 валідних оферів")
                self._last_run_summary = "\n".join(lines)
                await self.send_message(chat_id, self._last_run_summary)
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
                "/tasks — список задач у черзі\n"
                "/add <запит> — додати нову задачу\n"
                "/harvest [task_id] — запустити збір з домашнього IP\n"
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

        if cmd == "/tasks":
            manifest = self._load_tasks_manifest()
            tasks = manifest.get("tasks") or []
            if not tasks:
                return "📭 Черга задач порожня."
            lines = [f"📋 Задачі ({len(tasks)}):"]
            for t in tasks[:15]:
                lines.append(f"• `{t.get('task_id')}`: {str(t.get('raw_query', ''))[:60]}")
            return "\n".join(lines)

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
            return f"🚀 Запущено домашній харвест для {target}. Після завершення надішлю звіт та HTML-каталог."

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

    async def run_forever(self) -> None:
        while True:
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                break
            except Exception:
                await asyncio.sleep(5.0)
