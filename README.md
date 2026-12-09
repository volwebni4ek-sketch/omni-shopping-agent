# Omni Shopping Agent

Мультиканальна інженерна система підтримки закупівель для пошуку, перевірки та порівняння товарів в Україні (**Big 4: `AliExpress`, `Prom.ua`, `Hotline`, `OLX`** + `Rozetka`), ЄС (`Amazon DE`, `Idealo.de`, `Ceneo.pl`) із точним розрахунком повної вартості «під ключ» (`Landed Cost` + ризик-скоригований `RALC`), двофазним циклом **Wide Market Radar → Sniper Deep Dive**, декларативними експертними тирами `S/A/B/C/D`, локальним AI-журі на базі **Ollama (Gemma 4)**, контролем живлення при блекаутах та керуванням через **Telegram-бота** (як головний щоденний пульт).

---

## Що нового у `v2.2` (Sprint 23–24)

- **Interactive Browser Hub із живою паузою на капчу (Sprint 23, `core/interactive_browser.py`):**
  - `local_relay/OPEN_OMNI_CHROME.bat` запускає Chrome із `--remote-debugging-port=9222` та профілем `data/chrome_profile`: Playwright підключається по CDP без `CHROME_PROFILE_LOCKED`, а сесії/cookies залишаються живими.
  - При появі капчі чи запиту входу харвестер ставить паузу, шле миттєве повідомлення в Telegram (*«⏸ Потрібна капча на …»*), пасивно чекає доки ви пройдете її у вікні Chrome, і **сам забирає DOM прямо з пам'яті браузера (без ручного Ctrl+S)**!
- **14 декларативних EU/Temu маркетплейсів без дублювання коду (Sprint 23):**
  - Єдиний універсальний рушій `DECLARATIVE_MARKETPLACES` у `local_relay/omni_residential_harvester.py` (stdlib-only) підтримує `temu`, `zalando_de`, `zalando_pl`, `zalando_lounge`, `modivo_pl`, `eobuwie_pl`, `bergfreunde_de`, `bergzeit_de`, `answear_pl`, `bestsecret`, `aboutyou_de`, `asos`, `yoox`, `vinted_pl` (NWT only) із JSON-LD / DOM-парсингом, автоматичним розрахунком `discount_pct` та фільтрами розмірів `size_filters`.
- **Wardrobe Deal Radar + Online PreferenceLearner (Sprint 24, `core/deal_radar.py`, `core/preference_learner.py`):**
  - Персональні задачі гардеробу з точними параметрами розмірів (`size_spec`) і пріоритетом якості матеріалів (`Selvedge / 100% бавовна`, `Gore-Tex / 700–800 fill пух / вощена бавовна`, `Gore-Tex / Vibram / натуральна шкіра`).
  - **Миттєвий Telegram-алерт** при супер-знижці **≥45%** на надійному каналі + **щоденний вечірній дайджест Топ-5 о 20:00** (`/digest`, `OMNI_DIGEST_HOUR=20`).
  - **Навчання на ваших відповідях:** 4 inline-кнопки (`🔥 Цікаво`, `👎 Не стиль`, `📏 Не розмір`, `🏷 Дорого`) зберігаються у SQLite (`user_preference_feedback`) і динамічно коригують рейтинг брендів, матеріалів, крою, кольорів та ціни. Прозорий перегляд і скидання профілю: `/taste`.

---

## Що нового у `v2.1` (Sprint 19–22)

- **Big 4 Reliability Overhaul (Sprint 19):**
  - `Prom.ua` та `OLX`: Chrome DOM-фолбек + JSON-LD (`Product` / `ItemList`) фолбек, а також передача залогіненого локального Chrome-профілю в `harvest_olx`.
  - `Hotline`: 2-етапне очікування гідратації SPA (`8 с → 14 с`) + HTTP fallback і чесна діагностика `SPA_UNHYDRATED_EMPTY`.
  - `AliExpress`: `Apify` переведено строго в режим fallback після локального Chrome/HTTP (`OMNI_APIFY_FIRST=0`); явне попередження `CHROME_PROFILE_LOCKED`, коли відкрите вікно Chrome Hub, замість тихого падіння в анонімний `Welcome Deal`.
- **Точність SKU та декларативні тири (Sprint 20):**
  - Декларативні `expert_tiers` (`S/A/B/C/D`), `tier_summary_uk` та `must_include_any` прямо в `local_relay/relay_tasks.json` без потреби правити Python-код під кожен новий товар.
  - Позначка **`⚠️ ціна «від»`** на Telegram-картках AliExpress, якщо точний варіант ще не пройшов Phase-2 SKU-верифікацію, плюс швидкий режим `OMNI_SKIP_LOCAL_AI=1` (без блокуючого очікування Ollama/Vision).
- **Lean Telegram UX & Прозорість воронки (Sprint 21):**
  - Офіційний робочий контур **«Чат з агентом (налаштування паспорта задачі) → Telegram-пульт (Оновити → Топ → Купив)»**.
  - Компактна строка воронки `📡 Воронка: Prom 24→5 · OLX 0 (антибот)` на картці товару, кнопка **`👀 Відсіяне`** (топ причин дропу й приклади назв із `pipeline_runs.jsonl`) та кнопка **`📥 Імпорт HTML`** у меню `⚙️ Ще…` для 1-клікового підхоплення `local_relay/saved_pages/`.
  - Імпорт застарілого `CATALOG_REPORT.html` у Telegram вимкнено за замовчуванням (`OMNI_SEND_CATALOG_HTML=0`).
- **Зачистка та підготовка до 24/7 Mac Mini (Sprint 22):**
  - Заморожено (Legacy Freeze `v2.1`) другорядні модулі без видалення зворотної сумісності: Web HITL Portal (`ui/dashboard_app.py`), Google Sheets sync (`storage/gsheets_bridge.py`), HTML-генератор (`reporting/catalog_dashboard.py`) та архівний `aliexpress-deals-finder`.
  - Додано macOS-шляхи Chrome/Edge (`_find_local_chrome` у `aliexpress_sku_resolver.py` та `omni_residential_harvester.py`) для майбутньої міграції бота з Windows-ноутбука на енергоефективний 24/7 сервер **Apple Mac Mini**.
  - `START_LOCAL_HARVEST.bat` автоматично підхоплює `--chrome-profile ..\data\chrome_profile` та підтримує прапорець `--parse-saved`; `playwright` оголошено в `[project.optional-dependencies] chrome`.

---

## Архітектура Sprint 13–22: ключові можливості

### 1. Двофазний контур закупівель (Радар → Вибір → Снайпер)
- **Phase 1 — Wide Market Radar (`⚡ Швидка розвідка`, `core/market_radar.py`):**
  - Швидке сканування (`1` сторінка на канал, без локального AI) + легкий fail-open веб-контекст через **DuckDuckGo HTML** (`fetch_web_market_context`) + опціональний Apify-резерв.
  - **Ціно-незалежні експертні рівні `S / A / B / C / D`** (`core/expert_ranker.py` + декларативні `expert_tiers` у `relay_tasks.json`) — очищають SEO-спам (`clean_model_display_name`), ранжують моделі за інженерною якістю незалежно від ціни та показують S/A картки окремо від згорнутих B/C/D.
- **Вибір моделі та каналу (HITL):**
  - Інтерактивний **`🎯 Снайпер`** (`build_sniper_task`) у Telegram або вибір моделі, режимів сортування (`🏆 Експерт`, `⚖️ RALC`, `🛡️ Безпечні`, `💸 Мін. ціна`) та кнопок точкового збору по окремих каналах (`🔎 Prom`, `🔎 Hotline`, `🔎 OLX`, `🔎 Ali`, `🔎 Rozetka`, `🔎 AmzDE`, `🔎 Idealo`, `🔎 Ceneo`).
- **Phase 2 — Sniper Deep Dive (`🔬 Глибока (AI)`):**
  - Багатосторінковий збір (`1–5` сторінок, `research_scheduler.py` з рівнями `S_QUICK / M_STANDARD / L_MARATHON`) + залогінений локальний Chrome Hub (`data/chrome_profile`) + точний резолвер опцій AliExpress (`core/aliexpress_sku_resolver.py`).
  - **Dual-Panel Jury (`relay_ingest.py`):** Panel A (`core/jury_verifier.py`) + Panel B (`core/risk_jury.py`, розрахунок `RALC = Landed_UAH × (1 + k × risk_score)`). Можна повністю пропустити важкий AI прапорцем `OMNI_SKIP_LOCAL_AI=1`.
  - **100% Vision-Verified Refill Gate (`core/vision_judge.py`):** мультимодальна перевірка фото й характеристик Топ-10 фіналістів на `gemma4:e4b` (з попереднім вивантаженням `gemma4:e2b` з RAM, дисковим кешем у `data/product_images/` та SQLite-кешем `vision_verdicts`).

### 2. Локальний залогінений Chrome Hub (`OPEN_OMNI_CHROME.bat` + `core/chrome_hub.py`)
- **`local_relay/OPEN_OMNI_CHROME.bat`:** однокліковий запуск Chrome із ізольованим локальним профілем `data/chrome_profile` (`OMNI_CHROME_PROFILE_DIR`, у `.gitignore`) для авторизації на AliExpress, OLX, Prom.ua, Rozetka, Amazon DE та Hotline.
- **`core/chrome_hub.py` + `/diag`:** безпечна діагностика cookies та lock-файлів (`SingletonLock`) без читання секретів; при відкритому вікні Chrome Hub харвестер і Telegram чесно попереджають про `CHROME_PROFILE_LOCKED`.
- Повільний щадний пейсинг (`12–20 с`, строго 1 сторінка на AliExpress у режимі профілю) для захисту сесії.
- **`/sync_orders`** (`connectors/aliexpress_orders_sync.py`): читає локальну історію замовлень AliExpress, додає покупки в `local_relay/purchase_log.json` і архівує закриті задачі в `local_relay/archived_tasks.json`.

### 3. Blackout-Aware Power Manager (`core/power_manager.py`)
- Автоматичний моніторинг живлення ПК (Windows `kernel32` / Linux `sysfs`) із **гістерезис-блокуванням `40% → 100%`** (`OMNI_BATTERY_CUTOFF_PCT=40`, `OMNI_BATTERY_RESUME_PCT=100`, можна поставити `80` для ASUS battery cap).
- **4 режими:** `AC_FULL` → `BATTERY_ECO` → `PAUSED_LOW_BAT` / `RECHARGING_LOCKED` (автоматичне вивантаження моделей Ollama через `keep_alive=0`).
- Керування з Telegram: `/power auto|eco|pause|resume`.

### 4. Телеметрія воронки, діагностика та Telegram Blockquote Card UX
- **Pipeline Funnel Telemetry (`core/pipeline_telemetry.py` + `remote/funnel_diagnostics.py`):** логування всіх 9 стадій фільтрації по кожному каналу, компактна строка воронки на картці товару, кнопка **`👀 Відсіяне`** та **`📥 Імпорт HTML`**.
- **Однокліковий репорт (`🐛 Репорт` + `remote/inbox_sync.py`):** збирає конфіг, Топ-15 оферів, `pipeline_funnel` і санітизований від токенів хвіст логу харвестера у `local_relay/agent_inbox.json` та пушить у гілку `inbox/laptop`.
- **Telegram-демон (`remote/telegram_bot_daemon.py`):** єдине редаговане повідомлення живого прогресу, картки оферів у `<blockquote>`, згорнуті списки у `<blockquote expandable>`, команди `/tasks`, `/harvest`, `/add`, `/sync_orders`, `/archive`, `/diag`, `/power`, `/update`, `/stop`.

### 5. Фінансова точність, Fail-Closed комплаєнс та заморожений Legacy-шар
- **Чесний `Landed Cost` (`pure/landed_cost_pure.py` + `rates.json`):** живі карткові курси Monobank (`NBU` fallback), подвійний маршрут DE (`-19% VAT` vs форвардер), митний ліміт `150 EUR` або `energy_exempt`.
- **Fail-Closed комплаєнс:** жодного обходу CAPTCHA/WAF/x5sec — при блокуванні повертається `MANUAL_CHECK_LINK` або працює імпорт збережених HTML (`local_relay/saved_pages/` через кнопку `📥 Імпорт HTML`).
- **Legacy Freeze (`v2.1`):** Web HITL Portal (`ui/dashboard_app.py`), Google Sheets (`storage/gsheets_bridge.py`, `google_apps_script/Code.gs`) та `reporting/catalog_dashboard.py` заморожено в режимі зворотної сумісності — увесь розвиток сфокусовано на Telegram-боті та локальному харвестері.

---

## Документація (`docs/`)

- [`docs/01_VISION_AND_STRATEGY.md`](docs/01_VISION_AND_STRATEGY.md) — Стратегічний план `v2.1`: візія, мета, ціль, Telegram-first фокус та майбутній Mac Mini 24/7.
- [`docs/02_ARCHITECTURE_AND_PRINCIPLES.md`](docs/02_ARCHITECTURE_AND_PRINCIPLES.md) — Архітектурна концепція `v2.1`: Big 4 reliability, декларативні тири, Dual-Panel Jury, Power Manager, телеметрія та Legacy Freeze.
- [`docs/03_TECHNICAL_IMPLEMENTATION_GUIDE.md`](docs/03_TECHNICAL_IMPLEMENTATION_GUIDE.md) — Технічний довідник реалізації модулів, контрактів і формул.
- [`docs/04_WEAKNESSES_AND_TOP10_IMPROVEMENTS.md`](docs/04_WEAKNESSES_AND_TOP10_IMPROVEMENTS.md) — Аудит слабких місць, статус реалізації (`Sprint 13–22`) та пріоритети наступного етапу.
- [`docs/05_RADAR_SNIPER_AND_CHROME_HUB.md`](docs/05_RADAR_SNIPER_AND_CHROME_HUB.md) — Практичний посібник: Phase 1 Radar vs Phase 2 Sniper, Chrome Hub, резервні канали та Telegram Blockquote UX.

---

## Швидкий старт

### 1. Встановлення залежностей (через `uv`)

```bash
uv sync --extra dev
# Опціонально для /sync_orders (локальне читання історії замовлень AliExpress через Chrome):
uv sync --extra dev --extra chrome
```

Скопіюйте `.env.example` у `.env` та за потреби налаштуйте `OMNI_TG_BOT_TOKEN`, `OMNI_TG_ALLOWED_CHAT_IDS`, `OMNI_LOCAL_VERIFIER_URL` (Ollama) та `OMNI_CHROME_PROFILE_DIR`. Щоб запускати глибокий пошук без блокуючої локальної Ollama/Vision, виставте `OMNI_SKIP_LOCAL_AI=1`.

### 2. Офлайн демо-запуск (перевірка без інтернету)

```bash
uv run omni-agent search "Монітор 43 4K IPS LG 43SQ700S-W 43UN700-B" --ua-only --include-used --demo --budget 25000 --weight-kg 11.5
```

### 3. Локальний резидентний збір, Chrome Hub і Telegram-демон (Windows / macOS / Linux)

- `local_relay/OPEN_OMNI_CHROME.bat` — відкриває Chrome із локальним профілем `data/chrome_profile` для входу на AliExpress/Prom/OLX/Hotline/Rozetka/Amazon DE (після логіну закрийте вікно!).
- `local_relay/START_TELEGRAM_DAEMON.bat` — запускає Telegram-пульт (`omni-agent telegram-daemon --tasks local_relay/relay_tasks.json`) із підтримкою самоперезапуску після `/update` (exit code `42`).
- `local_relay/START_LOCAL_HARVEST.bat` — однокліковий локальний харвест із домашнього IP (автоматично передає `--chrome-profile ..\data\chrome_profile`, якщо тека існує; підтримує `--parse-saved` і `--update-code` із перевіркою SHA-256).
- `python local_relay/omni_residential_harvester.py --parse-saved` (або кнопка **`📥 Імпорт HTML`** у Telegram `⚙️ Ще…`) — офлайн-парсинг вручну збережених сторінок (`Ctrl+S`) із `local_relay/saved_pages/`.

---

## Тестування

```bash
uv run pytest -v
```

Увесь тестовий набір працює повністю автономно (без живих мережевих запитів і платних API).
