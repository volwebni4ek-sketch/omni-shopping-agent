# Omni Shopping Agent — Аудит слабких місць, статус Топ-10 та наступна хвиля розвитку (`v1.8.0+`)

> Живий аудит екосистеми `omni-shopping-agent`. Оновлено до актуального стану **`v1.8.0`**. Усі 10 критичних покращень першої хвилі (виявлених під час первинного аудиту `v1.5.1`) **реалізовано й покрито тестами (87 passed)**; нижче зафіксовано їхній статус та сформовано наступну хвилю оптимізацій (`v1.9+`).

---

## Частина 1. Статус первинних Топ-10 покращень (`v1.5.1 → v1.8.0`)

| # | Покращення | Статус | Версія | Реалізовано в коді |
| :-: | :--- | :---: | :---: | :--- |
| **1** | **Єдиний контракт `Landed Cost` + живі карткові курси Monobank (`NBU` fallback)** | ✅ Готово | `v1.6.0` | `config/rates.json`, `pure/rates_loader.py` (`rateSell/rateCross`), паритет у `omni_residential_harvester.py` |
| **2** | **Уніфікація 5-канального каталогу поверх аналітичного ядра + фото** | ✅ Готово | `v1.6.0–v1.7.1` | `reporting/catalog_dashboard.py` (`build_catalog_payload_from_bundles`, панель `CanonicalProducts`, мініатюри) |
| **3** | **Харденінг безпеки (`Code.gs` fail-closed + `START_LOCAL_HARVEST.bat` SHA-256)** | ✅ Готово | `v1.6.0` | `Code.gs` (`_verifySecret` fail-closed + `setSyncSecret`), `.bat` (`--update-code` + `.sha256`) |
| **4** | **Двостороння синхронізація рішень `W:Y` (`Sheets ↔ SQLite ↔ relay_tasks.json`)** | ✅ Готово | `v1.6.0` | `Code.gs` (`pull_human_decisions`), `gsheets_bridge.py`, CLI `--sync-decisions` та `export-relay-tasks` |
| **5** | **Суб-кластеризація по MPN у воронці (фікс бімодального IQR)** | ✅ Готово | `v1.6.0` | `core/funnel.py` (автовиявлення бімодальних кластерів ≥ 1.8×) |
| **6** | **Виділення спільного stdlib-шару `omni_agent/pure/`** | ✅ Готово | `v1.6.0` | `pure/rates_loader.py`, `pure/landed_cost_pure.py` |
| **7** | **Партійна логістика (`quantity`) і оптимізатор розбиття посилок `≤ 150 EUR`** | ✅ Готово | `v1.6.0` | `LandedCostEngine.calculate(quantity=...)`, `optimize_parcel_split()`, `COMMERCIAL_BATCH_RISK` |
| **8** | **Декларативні JSON-профілі скорингу замість хардкоду** | ✅ Готово | `v1.6.0` | `config/scoring_profiles/` (`tools_hand_electric`, `measuring_instruments`, `auto_diagnostics`, `custom_teamwear`) |
| **9** | **Резервні API-провайдери AliExpress + підключення `TelegramPromoScraper`** | ✅ Готово | `v1.6.0` | `connectors/aliexpress.py` (`_try_api_fallback`), `orchestrator.py` (`OMNI_TELEGRAM_PROMO_CHANNELS`) |
| **10** | **Телеметрія каналів (`SELECTOR_DRIFT`), SQLite WAL + міграції, Gemini TTL, CI** | ✅ Готово | `v1.6.0–v1.7.1` | `sqlite_store.py` (WAL, v1..v4, `ALTER TABLE`, `get_channel_health`), `gemini_studio_opt.py` (TTL 48h), `.github/workflows/ci.yml` |

### Додатково реалізовано понад первинний план (`v1.7.0–v1.8.0`)
- **3-рівнева ієрархія сутностей:** `ShoppingTask → CanonicalProduct → NormalizedOffer` (`core/canonicalizer.py`, таблиця `canonical_products`, пріоритетне фото + `og:image`).
- **Незалежність від ноутбука:** `TelegramRelayDaemon` (`remote/telegram_bot_daemon.py`, `START_TELEGRAM_DAEMON.bat`) — віддалений запуск харвесту з телефону без відкриття портів.
- **Векторний шар (`v1.8.0`):** `core/vectorizer.py` (гібридний `TextEmbeddingProvider` + 12D `SpecVectorizer` + hard-conflict guard), Substitute Discovery (`similar_products`), 4-та вісь `relevance_weight` у `ParetoTopsisEngine`, векторне сховище `entity_embeddings` у SQLite та персональний `Preference Vector`.

---

## Частина 2. Залишкові слабкі місця та Топ-5 покращень наступної хвилі (`v1.9+`)

Після закриття базових інженерних ризиків залишилися 5 точок росту наступного рівня:

| # | Покращення (`v1.9+`) | Вплив | Зусилля | Суть |
| :-: | :--- | :---: | :---: | :--- |
| **1** | **Smart Task Compiler (`/plan_buy` у Telegram-боті через сильну LLM)** | Критичний | Середні | Користувач пише потребу своїми словами з телефону → LLM підбирає 2–3 MPN, формує `channel_queries`, `must_include_any`, `exclude_terms`, `weight_kg` і питає підтвердження перед `/harvest`. |
| **2** | **Повна автозбірка `omni_residential_harvester.py` (або `.pyz`) зі спільного ядра** | Високий | Середні | Зараз `pure/` уже винесено, але парсери HTML у релеї та `connectors/` усе ще оновлюються окремо; `zipapp` або build-скрипт усуне залишкове дублювання парсерів. |
| **3** | **Візуальні ембединги фото (`CLIP / SigLIP`) + локальний кеш картинок** | Високий | Середні | Завантаження `primary_image_url` у `data/product_images/<canonical_id>.webp` (захист від битих CDN) + детекція фото-пасток AliExpress (`IMAGE_OUTLIER_TRAP`) і злиття OEM-клонів з однаковими фото. |
| **4** | **Локальний Cross-Encoder Reranker + підключення `Gemini text-embedding-004` у живому оркестраторі** | Середній–Високий | Низькі | Зараз `OmniOrchestrator` викликає `TextEmbeddingProvider(use_api=False)` (локальний n-gram); вмикання мультимовних Gemini/ONNX ембедингів із кешем у `entity_embeddings` різко покращить крос-мовне злиття `UK ↔ EN ↔ DE`. |
| **5** | **Пост-харвест Decision Advisor у Telegram + архівація `aliexpress-deals-finder`** | Середній | Низькі | Після `/harvest` сильна LLM формує короткий інженерний вердикт по Топ-3 + чек-лист перед оплатою прямо в Telegram-чат; старий репозиторій `aliexpress-deals-finder` переводиться в read-only архів. |
