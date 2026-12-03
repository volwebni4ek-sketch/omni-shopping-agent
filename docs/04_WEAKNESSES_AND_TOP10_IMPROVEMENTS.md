# Omni Shopping Agent — Аудит слабких місць, статус реалізації та Топ-10 пріоритетів (`Sprint 13–16`)

> Живий аудит екосистеми `omni-shopping-agent`. Оновлено до актуального стану **`Sprint 13–16` (`185 passed` у `pytest`)**. Усі 10 критичних покращень першої хвилі (`v1.5.1 → v1.8.0`) та ключові компоненти хвилі `v1.9+` і `Sprint 13–16` (Dual-Panel Jury, Vision Gate, Power Manager, Chrome Hub, DuckDuckGo Market Radar, Blockquote UX, телеметрія воронки) **реалізовано й покрито тестами**. Нижче зафіксовано статус вирішеного, аудит припаркованих/недовикористаних модулів та актуальний Топ-10 пріоритетів наступного етапу.

---

## Частина 1. Статус реалізації (`v1.5.1 → Sprint 16`)

### 1.1. Первинні Топ-10 покращень (`v1.5.1 → v1.8.0`) — 10/10 закрито
1. **Єдиний контракт `Landed Cost` + курси Monobank (`NBU` fallback):** ✅ Готово (`pure/rates_loader.py`, `pure/landed_cost_pure.py`).
2. **Уніфікація 5-канального каталогу + фото:** ✅ Готово (`reporting/catalog_dashboard.py`, `core/canonicalizer.py`).
3. **Харденінг безпеки (`Code.gs` fail-closed + `.bat` SHA-256):** ✅ Готово.
4. **Двостороння синхронізація рішень `W:Y` (`Sheets ↔ SQLite ↔ relay_tasks.json`):** ✅ Готово.
5. **Суб-кластеризація по MPN у воронці (фікс бімодального IQR):** ✅ Готово (`core/funnel.py`).
6. **Спільний stdlib-шар `omni_agent/pure/`:** ✅ Готово.
7. **Партійна логістика (`quantity`) і оптимізатор розбиття посилок `≤ 150 EUR`:** ✅ Готово.
8. **Декларативні JSON-профілі скорингу (`config/scoring_profiles/`):** ✅ Готово.
9. **Резервні API-провайдери AliExpress + `TelegramPromoScraper` (у ядрі):** ✅ Готово на рівні ядра (у релеї — див. аудит у Частині 2).
10. **Телеметрія каналів, SQLite WAL + міграції, Gemini TTL 48h, CI:** ✅ Готово.

### 1.2. Реалізовано у `Sprint 12–16`

| Напрям / Ініціатива | Статус | Реалізовано в коді |
| :--- | :---: | :--- |
| **Smart Task Compiler (`/add`, `✏️ Переформувати`)** | ✅ Вирішено | `remote/task_refiner.py` (`compile_new_task_from_prompt`, `refine_task_from_instructions`: Ollama `gemma4:e4b` → Gemini → детермінований фолбек + авто-лінковка з `local_relay/my_devices.json`) |
| **Dual-Panel Jury (`Panel A` + `Panel B` + `RALC`)** | ✅ Вирішено | `core/jury_verifier.py` (5 журі релевантності + `JevDecisionJuror`), `core/risk_jury.py` (5 антифрод-журі + `RiskJevJuror` + `RALC = Landed × (1 + k × risk)`), `short_circuit_veto` |
| **100% Vision-Verified Refill Gate + кеш фото** | ✅ Вирішено | `core/vision_judge.py` (`MultimodalVisionJudge` + `VisionRefillGate` на `gemma4:e4b`, дисковий кеш `data/product_images/`, таблиця `vision_verdicts`, авто-вивантаження `gemma4:e2b` перед `e4b`) |
| **Blackout-Aware Power Manager (`40% → 100%`)** | ✅ Вирішено | `core/power_manager.py` (гістерезис `40% → 100%`, `AC_FULL / BATTERY_ECO / RECHARGING_LOCKED / PAUSED_LOW_BAT`, `keep_alive=0` unload, `BATTERY_ECO` батч-ліміти Jev≤12 / Risk-Jev≤10, `/power`) |
| **Multi-Page Recall & Budget-Proportional Waves** | ✅ Вирішено | `core/research_scheduler.py` (`S_QUICK / M_STANDARD / L_MARATHON`, таблиця `research_jobs`, `--pages 1..5`) |
| **Logged-in Chrome Hub (`OPEN_OMNI_CHROME.bat` + `/sync_orders`)** | ✅ Вирішено | `local_relay/OPEN_OMNI_CHROME.bat`, `core/chrome_hub.py` (`inspect_chrome_profile`, перевірка lock-файлів/cookies у `/diag`), `omni_residential_harvester.py` (`--chrome-profile`, UAH/USD/EUR DOM парсинг, 12–20s pacing), `aliexpress_orders_sync.py` (`purchase_log.json` + `archived_tasks.json`) |
| **2-Phase Flow: Wide Market Radar + DuckDuckGo + Sniper** | ✅ Вирішено | `core/expert_ranker.py` (S/A/B/C/D), `core/market_radar.py` (`clean_model_display_name`, fail-open `fetch_web_market_context` через DuckDuckGo HTML, `build_market_radar_tiers`, `build_sniper_task`), кнопки `⚡ Швидка розвідка`, `🎯 Снайпер`, `🔎 <канал>` |
| **Telegram Blockquote Card UX + Live Progress** | ✅ Вирішено | `telegram_bot_daemon.py` (`<blockquote>` для карток, `<blockquote expandable>` для C/D списків, `<code>` для цін/балів, 3-рядковий F-патерн, єдине оновлюване повідомлення прогресу) |
| **Pipeline Funnel Telemetry + `/report` Inbox Sync** | ✅ Вирішено | `core/pipeline_telemetry.py` (`data/logs/pipeline_runs.jsonl`, 9 стадій + `funnel_audit` дропи + `matches_positive_category_guard`), `remote/inbox_sync.py` (санітизовані логи + пуш у `inbox/laptop`) |
| **Пост-харвест Decision Advisor** | 🔄 Частково | Є `OptionalGeminiReviewer` + `expert_ranker` + вердикти Panel A/B; окремий фінальний синтез Топ-3 із чек-листом у Telegram ще формується |
| **Автозбірка `omni_residential_harvester.py` з ядра** | ⏳ Відкрито | Залишається точкою росту (див. Топ-10 нижче) |

---

## Частина 2. Аудит слабких місць, припаркованих модулів та Топ-10 пріоритетів (`Sprint 16+`)

Детальний аудит поточного коду (`src/omni_agent/` і `local_relay/`) виявив 10 конкретних розривів і точок росту, на які варто сфокусувати наступні ітерації:

| # | Слабке місце / Недовикористаний ресурс | Вплив | Зусилля | Діагноз за кодом та план виправлення |
| :-: | :--- | :---: | :---: | :--- |
| **1** | **Неузгодженість `APIFY_TOKEN` між релеєм і ядром** | Високий | Низькі | У `connectors/aliexpress.py` (`_try_api_fallback`) `APIFY_TOKEN` перевіряється в умові, але реальний HTTP-запит реалізовано лише для `RAPIDAPI_KEY`. Натомість у `omni_residential_harvester.py` Apify запускається *до* локального Chrome/HTTP, спалюючи квоту замість ролі **Phase 1 fallback** при антиботі. **Рішення:** перевести Apify в режим умовного fallback (після HTTP/Chrome-блокування або за прапором Radar) і задокументувати `APIFY_TOKEN` у `.env.example`. |
| **2** | **`START_LOCAL_HARVEST.bat` не передає `--chrome-profile` явно** | Середній | Низькі | `telegram_bot_daemon.py` вже передає `--chrome-profile data/chrome_profile` автоматично, але ручний запуск через `START_LOCAL_HARVEST.bat` викликає лише `--chrome` (покладаючись на `.env` змінну `OMNI_CHROME_PROFILE_DIR`). **Рішення:** передавати `--chrome-profile ..\data\chrome_profile` автоматично, якщо тека існує. |
| **3** | **Обмежене покриття категорій у `expert_ranker.py`** | Високий | Середні | Зараз детальні `S/A/B/C/D` бази моделей є лише для `screen_protector` і `gaming_mouse`; інші категорії (зарядні станції, інструменти, міні-ПК, монітори) падають у базовий `general` фолбек за `quality_score`. **Рішення:** розширити доменні профілі S–D і посилити автоматичне поєднання з `fetch_web_market_context()`. |
| **4** | **Припаркований `ceneo_pl` та від'єднаний `TelegramPromoScraper` у релеї** | Середній | Низькі | У `telegram_bot_daemon.py` у словниках `CHANNEL_LABELS` і `short_ch_labels` є `idealo_de`, але відсутній `ceneo_pl`; також `ceneo_pl` та `idealo_de` не входять у дефолтні канали `task_refiner.py`. Водночас `TelegramPromoScraper` працює лише в `orchestrator.py` (через `OMNI_TELEGRAM_PROMO_CHANNELS`) і не викликається в `omni_residential_harvester.py`. **Рішення:** додати кнопки й мапінг для `ceneo_pl`, винести `OMNI_TELEGRAM_PROMO_CHANNELS` у `.env.example` та підтягувати промокоди в релей. |
| **5** | **Ручний `saved_pages/` без швидкого тригера в `.bat` / Telegram** | Середній | Низькі | Парсер `parse_saved_pages_dir` (`--parse-saved`) підтримує 8 каналів і чудово рятує при жорсткому `x5sec` / DataDome, але потребує запуску вручну з консолі. **Рішення:** додати режим/кнопку `--parse-saved` у `START_LOCAL_HARVEST.bat` та в меню бота. |
| **6** | **Залежність `playwright` відсутня в `pyproject.toml`** | Середній | Низькі | Команда `/sync_orders` (`aliexpress_orders_sync.py`) покладається на `playwright`, але пакет не оголошений у `[project.optional-dependencies]`. **Рішення:** додати групу `chrome = ["playwright>=1.45.0"]` у `pyproject.toml`. |
| **7** | **Дублювання HTML-парсерів між `local_relay/` та `src/omni_agent/connectors/`** | Високий | Середні | Хоча `pure/` вже винесено, DOM-селектори (`aliexpress`, `olx`, `prom`, `hotline`, `idealo_de`, `ceneo_pl`) підтримуються у двох місцях. **Рішення:** автозбірка `omni_residential_harvester.py` (або `zipapp .pyz`) зі спільних модулів парсингу. |
| **8** | **Локальні n-gram ембединги замість мультимовних (`Gemini` / `ONNX`) у `OmniOrchestrator`** | Середній–Високий | Низькі | `OmniOrchestrator` передає `use_api=False` у `TextEmbeddingProvider`. Увімкнення `text-embedding-004` (з кешем в `entity_embeddings`) або легкого мультимовного ONNX суттєво покращить крос-мовне злиття `UK ↔ EN ↔ DE ↔ PL`. |
| **9** | **Автоматична прив'язка `fetch_web_market_context()` у живому `relay_ingest` / Telegram Radar** | Середній | Низькі | Модуль `core/market_radar.py` вже має `fetch_web_market_context()` і `build_market_radar_tiers(..., web_snippets=...)`, варто викликати їх автоматично при переході з Phase 1 у картку моделей, коли категорія малознайома. |
| **10** | **Візуальна дедуплікація OEM-клонів (CLIP/SigLIP) + Пост-харвест Decision Advisor + архівація `aliexpress-deals-finder`** | Середній | Середні | Додати фінальний інженерний чек-лист перед оплатою для Топ-3, групування однакових OEM-клонів за ембедингом фото та остаточно зафіксувати старий `aliexpress-deals-finder` як read-only архів. |
