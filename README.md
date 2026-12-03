# Omni Shopping Agent

Мультиканальна інженерна система підтримки закупівель для пошуку, перевірки та порівняння товарів в Україні (`Rozetka`, `Prom`, `Hotline`, `OLX`), ЄС (`Amazon DE`, `Idealo.de`, `Ceneo.pl`) та на `AliExpress` із точним розрахунком повної вартості «під ключ» (`Landed Cost` + ризик-скоригований `RALC`), двофазним циклом **Wide Market Radar → Sniper Deep Dive**, локальним AI-журі на базі **Ollama (Gemma 4)**, контролем живлення при блекаутах та керуванням через **Telegram-бота**.

---

## Архітектура Sprint 13–16: ключові можливості

### 1. Двофазний контур закупівель (Радар → Вибір → Снайпер)
- **Phase 1 — Wide Market Radar (`⚡ Швидка розвідка`, `core/market_radar.py`):**
  - Швидке сканування (`1` сторінка на канал, без локального AI) + легкий fail-open веб-контекст через **DuckDuckGo HTML** (`fetch_web_market_context`) + опціональний Apify-резерв для виявлення реальних моделей на ринку.
  - **Ціно-незалежні експертні рівні `S / A / B / C / D`** (`core/expert_ranker.py` + `build_market_radar_tiers`) — очищають SEO-спам у назвах (`clean_model_display_name`), ранжують моделі за інженерною якістю незалежно від ціни та показують S/A/B картки окремо від згорнутого списку C/D.
- **Вибір моделі та каналу (HITL):**
  - Інтерактивний **`🎯 Снайпер`** (`build_sniper_task`) у Telegram або вибір моделі, режимів сортування (`🏆 Експерт`, `⚖️ RALC`, `🛡️ Безпечні`, `💸 Мін. ціна`) та кнопок точкового збору по окремих каналах (`🔎 Rozetka`, `🔎 Prom`, `🔎 Ali`, `🔎 AmzDE`, `🔎 Hotline`, `🔎 OLX`, `🔎 Idealo`).
- **Phase 2 — Sniper Deep Dive (`🔬 Глибока (AI)`):**
  - Багатосторінковий збір (`1–5` сторінок, `research_scheduler.py` з рівнями `S_QUICK / M_STANDARD / L_MARATHON`) лише по обраних моделях і каналах + залогінений локальний Chrome Hub (`data/chrome_profile`).
  - **Dual-Panel Jury (`relay_ingest.py`):**
    - **Panel A (Релевантність, `core/jury_verifier.py`):** 5 журі (`DeviceConflictJuror`, `PriceAnomalyJuror`, `VectorGeometryJuror`, `LexicalAttributeJuror`, `JevDecisionJuror` на `gemma4:e2b`) із детермінованим `short_circuit_veto`.
    - **Panel B (Антифрод і ризики, `core/risk_jury.py`):** 5 журі (`SellerReputationJuror`, `BaitSwitchPriceJuror`, `TitleSpamJuror`, `LogisticsCustomsRiskJuror`, `RiskJevJuror` на `gemma4:e2b`) та розрахунок **Risk-Adjusted Landed Cost (`RALC`)**: `RALC = Landed_UAH × (1 + k × risk_score)`.
  - **100% Vision-Verified Refill Gate (`core/vision_judge.py`):** мультимодальна перевірка фото й характеристик Топ-10 фіналістів на `gemma4:e4b` (з попереднім вивантаженням `gemma4:e2b` з RAM, дисковим кешем зображень у `data/product_images/` та SQLite-кешем `vision_verdicts`).

### 2. Локальний залогінений Chrome Hub (`OPEN_OMNI_CHROME.bat` + `core/chrome_hub.py`)
- **`local_relay/OPEN_OMNI_CHROME.bat`:** однокліковий запуск Chrome із ізольованим локальним профілем `data/chrome_profile` (`OMNI_CHROME_PROFILE_DIR`, у `.gitignore`) для авторизації на AliExpress, Rozetka, Prom.ua, Amazon DE, OLX та Hotline.
- **`core/chrome_hub.py` + `/diag`:** безпечна діагностика наявності cookies та lock-файлів (`SingletonLock`) без читання секретів, автоматична передача `--chrome-profile` у `telegram_bot_daemon.py` і парсинг цін `UAH / грн. / ₴`, `USD`, `EUR`.
- Повільний щадний пейсинг (`12–20 с`, строго 1 сторінка на AliExpress у режимі профілю) для захисту сесії.
- **`/sync_orders`** (`connectors/aliexpress_orders_sync.py`): читає локальну історію замовлень AliExpress, додає активні покупки в `local_relay/purchase_log.json` і автоматично архівує закриті задачі в `local_relay/archived_tasks.json`.

### 3. Blackout-Aware Power Manager (`core/power_manager.py`)
- Автоматичний моніторинг живлення ПК (Windows `kernel32` / Linux `sysfs`) із **гістерезис-блокуванням `40% → 100%`** (`OMNI_BATTERY_CUTOFF_PCT=40`, `OMNI_BATTERY_RESUME_PCT=100`, можна поставити `80` для ASUS battery cap).
- **4 режими:** `AC_FULL` → `BATTERY_ECO` (ліміти на батчі AI: Jev ≤ 12, Risk-Jev ≤ 10, `vision_slots=0`, `harvest_pages=1`, 3 потоки) → `PAUSED_LOW_BAT` / `RECHARGING_LOCKED` (автоматичне вивантаження моделей Ollama через `keep_alive=0`).
- Керування з Telegram: `/power auto|eco|pause|resume`.

### 4. Телеметрія воронки, діагностика та Telegram Blockquote Card UX
- **Pipeline Funnel Telemetry (`core/pipeline_telemetry.py`):** логування всіх 9 стадій фільтрації по кожному каналу, причин дропів (`funnel_audit` + `quarantine`) і таймінгів у `data/logs/pipeline_runs.jsonl`.
- **Однокліковий репорт (`🐛 Репорт / Ревʼю` + `remote/inbox_sync.py`):** збирає конфіг, Топ-15 оферів, `pipeline_funnel` і санітизований від токенів хвіст логу харвестера у `local_relay/agent_inbox.json` та пушить в ізольовану гілку `inbox/laptop`.
- **Telegram-демон (`remote/telegram_bot_daemon.py`):** єдине редаговане повідомлення живого прогресу, картки оферів у `<blockquote>`, згорнуті другорядні списки C/D у `<blockquote expandable>`, 3-рядковий F-патерн, команди `/tasks`, `/harvest`, `/add`, `/sync_orders`, `/archive`, `/diag`, `/power`, `/update`, `/stop`.

### 5. Фінансова точність, Fail-Closed комплаєнс та HITL
- **Чесний `Landed Cost` (`pure/landed_cost_pure.py` + `rates.json`):** живі карткові курси Monobank (`NBU` fallback), подвійний маршрут DE (`-19% VAT` vs форвардер), митний ліміт `150 EUR` (`10% мито + 20% ПДВ`) або `energy_exempt` (`0%`), оптимізатор розбиття партій (`optimize_parcel_split`).
- **Fail-Closed комплаєнс:** жодного обходу CAPTCHA/WAF/x5sec — при блокуванні повертається `MANUAL_CHECK_LINK` з точкою беззбитковості або використовується ручний імпорт збережених HTML (`local_relay/saved_pages/`).
- **Синхронізація та бекапи:** SQLite WAL (`data/shopping_hub.db`) + атомарний бекап на Google Drive + двосторонній міст Google Sheets (`google_apps_script/Code.gs`, колонки `W:Y` захищено від перезатирання) + веб-портал (`HITL Portal`).

---

## Документація (`docs/`)

- [`docs/01_VISION_AND_STRATEGY.md`](docs/01_VISION_AND_STRATEGY.md) — Стратегічний план: візія, мета, ціль та принципи системи.
- [`docs/02_ARCHITECTURE_AND_PRINCIPLES.md`](docs/02_ARCHITECTURE_AND_PRINCIPLES.md) — Архітектурна концепція: 3-рівнева модель даних, двофазні закупівлі, Dual-Panel Jury, Power Manager і телеметрія.
- [`docs/03_TECHNICAL_IMPLEMENTATION_GUIDE.md`](docs/03_TECHNICAL_IMPLEMENTATION_GUIDE.md) — Повний технічний довідник реалізації модулів, контрактів і формул.
- [`docs/04_WEAKNESSES_AND_TOP10_IMPROVEMENTS.md`](docs/04_WEAKNESSES_AND_TOP10_IMPROVEMENTS.md) — Аудит слабких місць, статус виконаних спринтів та Топ-10 пріоритетів розвитку.
- [`docs/05_RADAR_SNIPER_AND_CHROME_HUB.md`](docs/05_RADAR_SNIPER_AND_CHROME_HUB.md) — Практичний посібник: **Phase 1 Radar vs Phase 2 Sniper**, **Omni Chrome Hub**, **повний аудит резервних каналів** та **стандарти Telegram Blockquote Card UX**.

---

## Швидкий старт

### 1. Встановлення залежностей (через `uv`)

```bash
uv sync --extra dev
# Опціонально для /sync_orders (локальне читання історії замовлень AliExpress через Chrome):
uv pip install playwright
```

Скопіюйте `.env.example` у `.env` та за потреби налаштуйте `OMNI_TG_BOT_TOKEN`, `OMNI_TG_ALLOWED_CHAT_IDS`, `OMNI_LOCAL_VERIFIER_URL` (Ollama) та `OMNI_CHROME_PROFILE_DIR`.

### 2. Офлайн демо-запуск (перевірка без інтернету)

```bash
uv run omni-agent search "Монітор 43 4K IPS LG 43SQ700S-W 43UN700-B" --ua-only --include-used --demo --budget 25000 --weight-kg 11.5
```

Артефакти результату:
- `reports/latest_report.html` — самодостатній інтерактивний HITL-звіт;
- `reports/<task_id>_briefing.md` — стислий Markdown-брифінг;
- `data/shopping_hub.db` — локальна SQLite WAL база.

### 3. Живий пошук, черга задач, релей і портал

```bash
# Лише Україна + б/в / Open-Box
uv run omni-agent search "LG 43SQ700S-W" --ua-only --include-used --weight-kg 11.5

# Повний глобальний пошук (UA + EU + AliExpress + Deep-Links)
uv run omni-agent search "EcoFlow DELTA 2 Max" --category power_stations --weight-kg 23 --customs-mode energy_exempt

# Запуск черги задач або FastAPI HITL Portal (http://127.0.0.1:8765)
uv run omni-agent run-queue --tasks-json tasks.json --ua-only --include-used --export-dir reports
uv run omni-agent serve --host 127.0.0.1 --port 8765

# Імпорт результатів резидентного релею
uv run omni-agent ingest-relay local_relay/output/latest_relay_result.json
```

### 4. Локальний резидентний збір, Chrome Hub і Telegram-демон (Windows / Linux)

- `local_relay/OPEN_OMNI_CHROME.bat` — відкриває Chrome із локальним профілем `data/chrome_profile` для входу на AliExpress/Rozetka/Prom/OLX/Amazon DE (після логіну закрийте вікно!).
- `local_relay/START_TELEGRAM_DAEMON.bat` — запускає цілодобовий Telegram-пульт (`omni-agent telegram-daemon --tasks local_relay/relay_tasks.json`) із підтримкою самоперезапуску після `/update` (exit code `42`).
- `local_relay/START_LOCAL_HARVEST.bat` — однокліковий локальний харвест із домашнього IP (з прапорцем `--chrome`; для авто-оновлення коду релею використовуйте `--update-code` із перевіркою SHA-256).
- `python local_relay/omni_residential_harvester.py --parse-saved` — офлайн-парсинг вручну збережених сторінок (`Ctrl+S`) із `local_relay/saved_pages/`.
- `run_harvester.bat` / `run_portal.bat` — запуск CLI черги або локального FastAPI порталу.

---

## Тестування

```bash
uv run pytest -v
```

Увесь тестовий набір (`185 passed`) працює повністю автономно (без живих мережевих запитів і платних API).
