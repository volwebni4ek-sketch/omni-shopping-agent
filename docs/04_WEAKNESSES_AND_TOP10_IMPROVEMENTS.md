# Omni Shopping Agent — Аудит слабких місць, статус реалізації та Пріоритети (`v2.1 · Sprint 19–22`)

> Живий аудит екосистеми `omni-shopping-agent`. Оновлено до актуального стану **`v2.1` (Sprint 19–22)**. Усі критичні болі, виявлені під час QA-сесії з користувачем (тихі нулі на Big 4, Apify-черга, декларативні тири без хардкоду, прозора воронка в Telegram, `saved_pages/` кнопка, заморозка зайвих UI), **виконано в Sprint 19–22**.

---

## Частина 1. Статус реалізації (`v1.5.1 → v2.1 / Sprint 22`)

### 1.1. Первинні Топ-10 покращень (`v1.5.1 → v1.8.0`) — 10/10 закрито
1. **Єдиний контракт `Landed Cost` + курси Monobank (`NBU` fallback):** ✅ Готово (`pure/rates_loader.py`, `pure/landed_cost_pure.py`).
2. **Уніфікація 5-канального каталогу + фото:** ✅ Готово (`reporting/catalog_dashboard.py`, `core/canonicalizer.py`).
3. **Харденінг безпеки (`Code.gs` fail-closed + `.bat` SHA-256):** ✅ Готово.
4. **Двостороння синхронізація рішень `W:Y` (`Sheets ↔ SQLite ↔ relay_tasks.json`):** ✅ Готово.
5. **Суб-кластеризація по MPN у воронці (фікс бімодального IQR):** ✅ Готово (`core/funnel.py`).
6. **Спільний stdlib-шар `omni_agent/pure/`:** ✅ Готово.
7. **Партійна логістика (`quantity`) і оптимізатор розбиття посилок `≤ 150 EUR`:** ✅ Готово.
8. **Декларативні JSON-профілі скорингу (`config/scoring_profiles/`):** ✅ Готово.
9. **Резервні API-провайдери AliExpress + `TelegramPromoScraper` (у ядрі):** ✅ Готово на рівні ядра.
10. **Телеметрія каналів, SQLite WAL + міграції, Gemini TTL 48h, CI:** ✅ Готово.

### 1.2. Реалізовано у `Sprint 12–18`
- **Smart Task Compiler (`remote/task_refiner.py`):** інтерв'ю + компіляція паспорта + `my_devices.json`.
- **Dual-Panel Jury (`Panel A` + `Panel B` + `RALC`) & `VisionRefillGate` (`gemma4:e4b`)** + **Blackout-Aware Power Manager (`40% → 100%`)**.
- **Logged-in Chrome Hub (`OPEN_OMNI_CHROME.bat` + `/sync_orders`)** + **2-Phase Radar → Sniper** + **Telegram Blockquote Card UX** + **Phase-2 AliExpress SKU Matrix Resolver (`window.runParams`)**.

### 1.3. Реалізовано у `Sprint 19–22` (QA Overhaul → `v2.1`)

| Напрям / Ініціатива | Статус | Реалізовано в коді |
| :--- | :---: | :--- |
| **Big 4 Reliability Fallbacks (`Prom`, `OLX`, `Hotline`, `AliExpress`)** | ✅ Вирішено | `harvest_prom` (Chrome DOM + JSON-LD fallback), `harvest_olx` (HTTP-first + профільний Chrome + JSON-LD fallback), `harvest_hotline` (SPA hydration retry 14s + `SPA_UNHYDRATED_EMPTY`), `harvest_aliexpress` (Apify строго fallback після Chrome/HTTP, явний `CHROME_PROFILE_LOCKED`) |
| **Декларативні `expert_tiers` і `must_include_any`** | ✅ Вирішено | `expert_ranker.py` (`_evaluate_declarative_tiers`, `get_tier_legend_uk(..., task=...)`, `get_tier_expansion_models(..., task=...)`), `spec_scorer.py` (збереження `expert_domain == "declarative"`), `pipeline_telemetry.py` (`tonometer`, `wifi_router`, `must_include_any`), `relay_ingest.py` |
| **Прозора воронка та `saved_pages/` у Telegram (`⚙️ Ще…`)** | ✅ Вирішено | `remote/funnel_diagnostics.py` + `telegram_bot_daemon.py`: строка `📡 Воронка` на картці, кнопка **`👀 Відсіяне`** (`drops:`), кнопка **`📥 Імпорт HTML`** (`import_saved:`), бейдж **`⚠️ ціна «від»`**, мапінг `idealo_de` / `ceneo_pl`, `OMNI_SKIP_LOCAL_AI=1`, `OMNI_SEND_CATALOG_HTML=0` |
| **Запуск `START_LOCAL_HARVEST.bat` + `playwright` + Mac Mini шляхи** | ✅ Вирішено | `START_LOCAL_HARVEST.bat` автоматично передає `--chrome-profile ..\data\chrome_profile` і підтримує `--parse-saved`; `pyproject.toml` має `[project.optional-dependencies] chrome`; `_find_local_chrome` знає macOS-шляхи Chrome/Edge |
| **Legacy Freeze другорядних інтерфейсів** | ✅ Вирішено | `ui/dashboard_app.py`, `storage/gsheets_bridge.py`, `reporting/catalog_dashboard.py` позначені як `LEGACY / FROZEN (v2.1)` без ламання тестів; `aliexpress-deals-finder` зафіксовано як read-only архів |

---

## Частина 2. Наступні пріоритети розвитку (`v2.2+`)

| # | Напрям | Вплив | Зусилля | Опис задачі |
| :-: | :--- | :---: | :---: | :--- |
| **1** | **Міграція на 24/7 Apple Mac Mini (`launchd`)** | Високий | Середні | Підняти `telegram-daemon` і локальний `Chrome Hub` на домашньому Apple Mac Mini (енергоефективний 24/7 аптайм без залежності від батареї та кришки ноутбука). |
| **2** | **Декомпозиція 4k-рядкових монолітів** | Високий | Середні | Розбити `telegram_bot_daemon.py` (`4.4k` LOC) і `omni_residential_harvester.py` (`4.5k` LOC) на чисті підмодулі та прибрати дублювання парсерів у `src/omni_agent/connectors/` (автозбірка або єдиний пакет). |
| **3** | **Фонові алерти на падіння цін та нові б/в лоти OLX** | Високий | Середні | На 24/7 Mac Mini увімкнути періодичні тихі перевірки обраних задач із пуш-повідомленням у Telegram тільки при реальному падінні ціни нижче `target_price_uah` або появі нового лоту. |
| **4** | **Опціональний хмарний `Gemini Flash` замість важкої Ollama** | Середній | Низькі | Винести фільтрацію/журі на швидкий хмарний API (для миттєвих прогонів без розігріву ноутбука), лишивши локальну Ollama резервом. |
| **5** | **Автоматична інтеграція `TelegramPromoScraper` у релей** | Середній | Низькі | Підтягувати актуальні купони AliExpress із `t.me/s/<channel>` прямо при складанні чартів у Telegram. |
