# Omni Shopping Agent — Повний технічний довідник реалізації (Рівень 3)

> Поглиблений інженерний довідник (~15× обсягу стратегічного плану [`01_VISION_AND_STRATEGY.md`](01_VISION_AND_STRATEGY.md) та ~5× концепції [`02_ARCHITECTURE_AND_PRINCIPLES.md`](02_ARCHITECTURE_AND_PRINCIPLES.md)). Актуально для версії **`v1.8.0`**. Документ пояснює, **як саме реалізовано кожен принцип у коді**: модулі, 3-рівневу ієрархію сутностей, Monobank FX, формули, векторний шар, Telegram-демона, структури даних та CI/тести.

---

## 1. Огляд екосистеми та топологія репозиторіїв

Екосистема складається з основного продакшн-репозиторію **`omni-shopping-agent`** (Python ≥ 3.11, `uv`, `hatchling`, CLI `omni-agent`), історичного попередника **`aliexpress-deals-finder`** та когнітивних скілів Antigravity.

### 1.1. Карта модулів `omni-shopping-agent` (`v1.8.0`)

```text
omni-shopping-agent/
├── .github/workflows/ci.yml              # GitHub Actions CI: pytest (87 тестів) + local_relay --self-test
├── pyproject.toml                        # Залежності (httpx, bs4, pydantic, fastapi, uvicorn, rich) та entrypoint `omni-agent`
├── run_harvester.bat / run_portal.bat    # Windows-лаунчери для черги задач та локального HITL-порталу
├── google_apps_script/
│   ├── Code.gs                           # Fail-closed вебхук (doGet/doPost), setupMasterSpreadsheet(), W:Y + pull_human_decisions
│   └── appsscript.json                   # Маніфест Apps Script
├── local_relay/
│   ├── omni_residential_harvester.py     # Zero-dependency резидентний збирач (+ .sha256 підпис)
│   ├── START_LOCAL_HARVEST.bat           # JSON-валідований авто-пул задач + SHA-256 --update-code + каталог
│   ├── START_TELEGRAM_DAEMON.bat         # 1-клік запуск фонового Telegram-бота на домашньому ПК
│   ├── relay_tasks.json                  # Активний маніфест мультиканальних задач
│   ├── saved_pages/                      # Папка для вручну збережених браузером HTML-сторінок
│   └── the_pashyny/                      # Виділений воркспейс для командної форми (pashyny_tasks.json, roster_builder.html, assets/)
├── src/omni_agent/
│   ├── cli.py                            # CLI: search | run-queue | serve | ingest-relay | export-relay-tasks | telegram-daemon
│   ├── orchestrator.py                   # OmniOrchestrator: 2-хвильовий збір, векторизація, CanonicalProducts, og:image, звіти
│   ├── pure/                             # Спільний zero-dependency stdlib-шар
│   │   ├── rates_loader.py               # Завантаження rates.json + живі карткові курси Monobank (rateSell/rateCross) -> NBU fallback
│   │   └── landed_cost_pure.py           # Канонічний Landed Cost + партійний оптимізатор optimize_parcel_split_pure()
│   ├── config/
│   │   ├── rates.json                    # Єдине джерело правди для FX, EU VAT, форвардерів (9 країн), порогу 150 EUR, брокера
│   │   ├── routes_and_rates.py           # Pydantic-обгортка над rates.json
│   │   └── scoring_profiles/             # Декларативні JSON-профілі скорингу (tools, measuring, auto_diagnostics, custom_teamwear)
│   ├── core/
│   │   ├── models.py                     # 3 рівні: ShoppingTask -> CanonicalProduct -> NormalizedOffer (+ LandedCostResult)
│   │   ├── landed_cost.py                # LandedCostEngine: Monobank FX, партії quantity, optimize_parcel_split, breakeven
│   │   ├── normalizer.py                 # Очищення назв, витяг MPN, kit-aware аксесуари, kit traps, URL guard, RAM
│   │   ├── condition_grader.py           # 5-рівнева оцінка фізичного стану + лічильник пробігу
│   │   ├── compliance.py                 # GDPR-санітизація запитів + DOM Price Grounding
│   │   ├── spec_scorer.py                # DomainSpecScorer: вбудовані + декларативні JSON-профілі, channel_score
│   │   ├── funnel.py                     # StatisticalFunnelEngine: 3-етапна воронка + бімодальна MPN суб-кластеризація IQR
│   │   ├── canonicalizer.py              # Level-2 групування в CanonicalProduct, пріоритет фото, og:image, Substitute Discovery
│   │   ├── vectorizer.py                 # TextEmbeddingProvider (Gemini / local n-gram), SpecVectorizer, hard-conflict guard, Preference Vector
│   │   ├── pareto_topsis.py              # ParetoTopsisEngine: 3D/4D TOPSIS (+ relevance_weight), Парето, Quartet, Hard Trade-Offs
│   │   └── gemini_studio_opt.py          # OptionalGeminiReviewer: опціональний Gemini 2.5 Flash + SQLite SHA-256 кеш із TTL 48 год
│   ├── remote/
│   │   └── telegram_bot_daemon.py        # TelegramRelayDaemon: long-polling пульт (/status, /tasks, /add, /harvest, /stop)
│   ├── connectors/                       # Rozetka v6->v4, Hotline, Prom, OLX, AliExpress (+ RapidAPI/Apify + TelegramPromos), Amazon EU, Idealo, Ceneo, DeepLinks
│   ├── storage/
│   │   ├── sqlite_store.py               # SQLite WAL, міграції v1..v4, canonical_products, entity_embeddings, harvest_run_metrics, human_decisions
│   │   ├── relay_ingest.py               # Імпорт JSON-бандлів релею в аналітичне ядро
│   │   ├── gsheets_bridge.py             # Двосторонній міст Google Sheets (pull_pending_tasks, push_harvest_results, pull_human_decisions)
│   │   └── drive_backup.py               # Атомарний бекап SQLite через Connection.backup()
│   ├── reporting/
│   │   └── catalog_dashboard.py          # 5-канальний Zero-Hallucination HTML-каталог (з фото, CanonicalProducts і бандлами ядра)
│   └── ui/
│       ├── dashboard_app.py              # FastAPI HITL Portal
│       └── report_renderer.py            # Автономний HITL HTML-звіт із фото, canonical_id і слайдерами TOPSIS
└── tests/                                # 87 тестів у 11 спринтах (Sprint 1..11)
```

### 1.2. Наскрізний потік даних (`v1.8.0`)

```mermaid
flowchart TD
    U["Користувач (ПК або телефон у Telegram)"] -->|"Telegram /add /harvest або Google Sheets"| TG["TelegramRelayDaemon / CLI"]
    TG --> M1["Гілка A: Локальний релей (home IP)\nomni_residential_harvester.py + image_url"]
    TG --> M2["Гілка B: Прямий збір ядром\nOmniOrchestrator._harvest_live() + TelegramPromos"]
    M1 -->|"latest_relay_result.json"| ING["storage/relay_ingest.py\n(Price Grounding + Monobank FX + Dedup)"]
    ING --> CORE["Аналітичне ядро:\nSpecScorer (JSON) -> Sub-Clustered Funnel -> Vectorizer (text+spec) -> 4D Pareto/TOPSIS"]
    M2 --> CORE
    CORE --> CAN["Canonicalizer (Level 2):\nCanonicalProduct + primary_image_url + Substitute Discovery"]
    CAN --> DB["SQLite WAL (shopping_hub.db):\ncanonical_products + entity_embeddings + Preference Vector + Channel Health"]
    DB --> HITL["HITL Portal + 5-канальний HTML-каталог (з фото) -> Telegram"]
    DB <-->|"A:V запис <-> W:Y рішення"| GS["GoogleSheetsBridge <-> Fail-Closed Code.gs"]
    DB --> BK["drive_backup.py (Google Drive)"]
```

---

## 2. Доменні моделі даних і контракти

Усі внутрішні контракти реалізовані на `Pydantic v2` у файлі `src/omni_agent/core/models.py`, що гарантує строгу типізацію, валідацію меж і детерміновану JSON-серіалізацію між модулями.

### 2.1. Базові перелічення (Enums)

- **`VerificationStatus`**:
  - `VERIFIED` — ціна документально підтверджена (`is_grounded=True`), посилання пряме;
  - `MANUAL_CHECK_LINK` — канал заблоковано антиботом або не вдалося підтвердити ціну;
  - `REJECTED_CONFIRMED` — підтверджено відхиленим.
- **`DealTierBadge`**:
  - `VERIFIED_JACKPOT` — знижка ≥ 30% від опорної медіани у каналі Tier 1;
  - `HUMAN_REVIEW_DEAL` — знижка ≥ 30% у каналі Tier 2 (ескроу/маркетплейс, потрібна перевірка людиною);
  - `PARETO_OPTIMAL` — недомінована пропозиція на 3D-фронті Парето;
  - `STANDARD_VALID` — валідний офер, що пройшов воронку;
  - `QUARANTINE_LOW_TRUST` — підозріло низька ціна (< 25% медіани) або неперевірений продавець Tier 3;
  - `PRUNED_OUTLIER` — відсіяно семантичним ситом або IQR-фільтром.
- **`ConditionCode`** і вбудована властивість `condition_factor`:
  - `BRAND_NEW` (`brand_new`) → `1.00`
  - `OPEN_BOX` (`open_box`) → `0.93`
  - `REFURBISHED` (`refurbished`) → `0.85`
  - `USED_GOOD` (`used_good`) → `0.72`
  - `FOR_PARTS` (`for_parts`) → `0.30`
- **`ChannelTrustTier`**: `TIER_1_OFFICIAL (1)` — офіційні ритейлери та великі прайс-агрегатори (Rozetka official, Hotline, Amazon, Idealo, Ceneo); `TIER_2_ESCROW (2)` — маркетплейси із захистом угоди (Prom-оплата, OLX Доставка, AliExpress, Rozetka Marketplace); `TIER_3_UNVERIFIED (3)` — неперевірені майданчики без гарантії угоди.
- **`CustomsMode`**: `STANDARD_150EUR` (стандартний безмитний поріг 150 EUR), `ENERGY_EXEMPT` (0% мито та ПДВ для енергообладнання/зарядних станцій), `NONE`.

### 2.2. Трирівнева ієрархія сутностей

Система оперує трьома строго розділеними рівнями даних:

1. **Рівень 1 — `ShoppingTask` (`task_id`):** описує намір закупівлі — `raw_query`, `canonical_mpns`, `queries_i18n`, `category`, `allowed_conditions`, `max_budget_uah`, `target_price_uah`, `urgency_days`, `estimated_weight_kg`, `volumetric_factor`, **`quantity: int = 1`** (для партійних замовлень), `customs_mode`, `pickup_regions`, `require_local_pickup`, `min_ram_gb`, `status`, `human_notes`.
2. **Рівень 2 — `CanonicalProduct` (`canonical_id`):** унікальний конкретний товар між задачею і оферами — `canonical_id` (наприклад `prod_lg_43sq700sw`), `task_id`, `brand`, `mpn`, `category`, `display_name`, `primary_image_url`, `local_image_path`, `min_landed_uah`, `offers_count`, `channels`, **`similar_products`** (список векторно знайдених аналогів із `price_delta_uah`), `specs`.
3. **Рівень 3 — `NormalizedOffer` (`offer_id`, `canonical_id`):** конкретна пропозиція продавця з повною бухгалтерією `LandedCostResult` (включно з `quantity` та `risk_flags`), `ConditionAssessment`, полями довіри (`verification_status`, `raw_price_snippet`, `is_grounded`), `image_url`, `specs` та метриками ранжування (`quality_score`, `effective_quality_score`, `channel_score`, **`relevance_score`**, **`preference_score`**, `topsis_score`, `is_pareto`, `deal_badge`).
4. **Транспорт релею:** `RelayBundle → RelayTaskBundle → RelayOfferInput / RelayManualLinkInput` (`storage/relay_ingest.py`).

---

## 3. Фінансовий рушій вартості «під ключ» (`LandedCostEngine` + `pure/`)

Фінансова математика винесена у спільний zero-dependency шар `src/omni_agent/pure/` (`rates_loader.py` + `landed_cost_pure.py`) та єдиний конфіг `src/omni_agent/config/rates.json`, який використовується і в `LandedCostEngine`, і в `local_relay/omni_residential_harvester.py`.

### 3.1. Єдиний `rates.json` та живі карткові курси Monobank (`pure/rates_loader.py`)

- **Тарифи форвардерів** (9 країн: `PL`, `CZ`, `DE`, `FR`, `NL`, `ES`, `IT`, `GB`, `US`), **ставки EU VAT** (`DE 19%` .. `PL 23%`) та фінансові константи (`150 EUR`, брокер `350 ₴`, FX-спред `1%` для USD/EUR та `2%` для інших) завантажуються з `rates.json` через `load_rates_config()`.
- **Живі курси валют (`get_live_fx_rates`)** орієнтовані на реальне списання з гривневої картки:
  1. **Первинне джерело — Monobank API** (`https://api.monobank.ua/bank/currency`): для `USD/EUR` береться картковий курс продажу **`rateSell`**, для `PLN/CZK/GBP` — `rateSell` або **`rateCross`** (`parse_monobank_rates_payload`).
  2. **Резервне джерело — НБУ API** (`parse_nbu_rates_payload`).
  3. **Кеш і офлайн-стійкість:** результати кешуються в `data/fx_cache.json` на `12 годин` (і автоматично підхоплюються локальним релеєм у `_load_shared_rates_cfg`); при 429/офлайні повертається останній кеш або дефолти `rates.json`.

### 3.2. Покроковий алгоритм `LandedCostEngine.calculate()` та партійне розбиття

1. **Автопідбір купона (`match_best_coupon`)** застосовується до повної суми партії `total_item_raw = item_price_raw * quantity`.
2. **Конвертація й прямий експорт із ЄС (`-VAT`)**: при `direct_to_ua_export=True` віднімається місцевий ПДВ: $P_{\text{net}} = P_{\text{gross}} / (1 + r_{\text{VAT}})$.
3. **Форвардинг і вага партії**: `total_weight_kg = weight_kg * quantity`, `billable_weight_kg = max(min_weight_kg, total_weight_kg * volumetric_factor)`.
4. **Митниця (> 150 EUR)**: у режимі `STANDARD_150EUR` на перевищення понад `150 EUR` нараховується **32%** (10% мито + 20% ПДВ) + брокер `350 ₴`. У режимі `ENERGY_EXEMPT` мито = `0 ₴`.
5. **Прапорці ризику (`risk_flags`)**: `BORDERLINE_150EUR_FX_RISK` (`140–155 EUR`), `DOUBLE_VAT_WARNING` (форвардер ЄС + мито >150 EUR), `DEAD_ZONE_UNPROFITABLE` (доставка >30% дешевого товару), **`COMMERCIAL_BATCH_RISK`** (`quantity >= 5` в одній міжнародній посилці).
6. **Оптимізатор розбиття партії (`optimize_parcel_split` / `optimize_parcel_split_pure`)**: для `quantity > 1` автоматично порівнює відправлення 1 великою посилкою (з розмитненням) проти розбиття на $K \in [2..15]$ безмитних посилок `≤ 150 EUR` і повертає `recommended_parcels`, `units_per_parcel` та економію `savings_uah`.

### 3.3. Інверсний пошук точки беззбитковості (`calculate_foreign_breakeven_price`)

Монотонний бінарний пошук (`60` ітерацій із верифікацією округлення до цента) знаходить максимальну ціну `max_foreign_price` в іноземній валюті, за якої `realistic_landed_uah <= best_ua_uah`, і формує зрозумілу підказку `hint_uk` для всіх `ManualCheckLink`.

---

## 4. Нормалізація, класифікація стану та комплаєнс

### 4.1. Семантична нормалізація та антипасткові евристики (`core/normalizer.py`)

Модуль очищує сирі заголовки з різних мов (`UK / RU / EN / DE / PL`) і надає шість критичних утиліт:

1. **`normalize_title(raw_title)`** — виконує Unicode NFC-нормалізацію, видаляє 34 маркетингові шумові шаблони (`акція`, `хіт`, `топ продажів`, `100%`, `гарантія 12 міс`, `пром-оплата`, `olx доставка`, внутрішні коди магазинів `[id ...]`, `код товару: ...`), прибирає типові категорійні префікси та очищає дужки з внутрішніми SKU-артикулами, зберігаючи технічні параметри у дужках (`TECH_SPEC_BRACKET_RE`: `Wh`, `Hz`, `ms`, `dB`, `LiFePO4` тощо).
2. **`extract_model_codes(title)`** — витягує заводські артикули (MPN), як-от `43SQ700S-W`, `U4323QE`, `ECAM22.110`, `UT210E`, `DL24P`. Спочатку шукає розділені пробілом коди з крапкою (`SPACED_MPN_RE`, наприклад `ECAM 22.110`, щоб не чіпляти `LG 2026`), далі сканує ASCII-токени довжиною ≥ 4 символи, які містять **і літери, і цифри**. Обов'язковий фільтр `UNIT_OR_SPEC_TOKEN_RE` відсіює фізичні одиниці (`100W`, `60Hz`, `32GB`, `2048Wh`, `4K`, `1080p`, `USB3`, `DDR5`, `H265`), щоб технічні характеристики ніколи не плуталися з MPN.
3. **`is_accessory_or_part(title, canonical_query)`** — перевіряє заголовок проти 45 багатомовних патернів аксесуарів і запчастин (`кронштейн`, `кабель`, `блок живлення`, `матриця для`, `чохол`, `плівка`, `жало`, `підставка`, `wall mount`, `stand only`, `ersatzteil`, `uchwyt` тощо). Ключове інженерне вдосконалення v1.3 — **kit-aware захист (`_BUNDLE_KIT_INDICATORS`)**: якщо заголовок явно описує повноцінний комплект головного пристрою з аксесуаром (наприклад, *«Набір паяльник FNIRSI HS-02A + блок живлення 100W + футляр»* або *«kit with 65W charger»*), і слово-аксесуар стоїть не на початку назви, пропозиція **не відсіюється** як порожній аксесуар. Так само слово ігнорується, якщо користувач сам шукав цей аксесуар у `canonical_query`.
4. **`detect_kit_trap(title)`** — відловлює 8 небезпечних комплектацій, які штучно занижують ціну: `Solo / Sologerät`, `Body only / Tool only / Bare tool`, `Ohne Akku`, `Bez akumulatora`, `без акумулятора / АКБ / ЗП`, а також несумісні з українською мережею `230V` варіанти `110V`, `US plug`, `американська вилка`.
5. **`calculate_title_similarity(canonical_title, candidate_title)`** — гібридна метрика `[0.0, 1.0]`: якщо кандидат є аксесуаром → `0.0`; якщо обидва заголовки мають MPN і вони збігаються (або один є підрядком іншого довжиною ≥ 5) → `0.95`, якщо MPN різні без перетину → `0.20`; інакше рахується коефіцієнт Жаккара по токенах без стоп-слів із бонусом `+0.35` (до `0.90`) при збігу бренду та ≥ 2 спільних слів.
6. **`is_direct_product_url(url, channel)`** — жорсткий гейт проти посилань на пошукову видачу. Спочатку блокує 11 універсальних маркерів пошуку (`/search`, `?q=`, `?text=`, `search_term=`, `/sr/?`, `/list/q-`, `/s?k=`, `/w/wholesale-`), а далі перевіряє канальну сигнатуру: Rozetka (`/p\d+`), OLX (`/d/` або `/obyavlenie/`), Prom (`/(ua/)?[mp]-...html`), Hotline (нечисловий slug-шлях без `/sr/`), AliExpress (`/item/`), Amazon (`/dp/` або `/gp/product/`).
7. **`extract_ram_gb(title)`** — спеціалізований парсер обсягу оперативної/об'єднаної пам'яті (`_VALID_RAM_CAPACITIES_GB` від 4 до 512 ГБ) для `ai_mini_pc`: розпізнає пари `RAM/Storage` (`24/1TB`, `96GB/2TB`), явні підписи (`128GB Unified Memory`, `64Gb RAM`) та ізольовані токени `GB/ГБ`, відкидаючи накопичувачі поруч із `SSD/NVMe/HDD/ROM` і неоднозначне `512GB` без явного маркера `RAM/Unified`.

### 4.2. Класифікація стану товару (`core/condition_grader.py`)

`ConditionGrader.grade(title, description, raw_condition)` працює як детермінований 6-рівневий каскад пріоритетів:

1. **Дефекти / На запчастини (`FOR_PARTS`, оцінка `2.0/10`, коефіцієнт `0.30`)**: 21 патерн (`на запчастини`, `під ремонт`, `бита матриця`, `смуги на матриці`, `for parts`, `defekt`, `bastler`, `uszkodzon*`).
2. **Витяг лічильника напрацювання (`usage_counter`)**: регулярний пошук `пробіг N чаш/порц` (актуально для кавомашин і вживаної техніки).
3. **Open Box / Вітрина (`OPEN_BOX`, оцінка `9.2–9.5/10`, коефіцієнт `0.93`)**: 21 маркер (`amazon return/warehouse`, `retourenkauf`, `open box`, `вітринн*`, `стан нового`, `пошкоджена упаковка`, `wie neu`, `powystawow*`), або малий пробіг `<= 350` без ознак ремонту. Якщо пробіг `<= 100` або є явний `open box / warehouse / retourenkauf` — оцінка `9.5`, інакше `9.2`.
4. **Відновлений (`REFURBISHED`, оцінка `8.5/10`, коефіцієнт `0.85`)**: 15 патернів (`refurbished`, `certified/amazon renewed`, `generalüberholt`, `odnowion*`, `декальцинація`, `після ТО`, `перебран*`).
5. **Новий (`BRAND_NEW`, оцінка `10.0/10`, коефіцієнт `1.00`)**: якщо немає маркерів вживаності (`вживан`, `б/в`, `б/у`, `gebraucht`, `używan`) і є явний маркер новизни (`factory sealed`, `neuware`, `офіційна гарантія`) або порожній `raw_condition` на чистому ритейл-лістингу.
6. **Вживаний у хорошому стані (`USED_GOOD`, оцінка `7.5/10` або `6.8/10` при пробігу `> 4000`, коефіцієнт `0.72`)**: фінальний fallback для вживаних оголошень.

### 4.3. GDPR та верифікація цін (`core/compliance.py`)

- **`ComplianceManager.sanitize_gdpr_query(query)`** вирізає з пошукових запитів перед їх відправкою на зовнішні сайти email-адреси (`EMAIL_RE`), 16-значні номери платіжних карток (`CARD_RE`), телефонні номери (`PHONE_RE`, 9–15 цифр), вуличні адреси (`STREET_ADDRESS_RE`: `вул.`, `просп.`, `кв.`, `str.`, `ul.`) та поштові індекси з містами (`POSTAL_CITY_RE`).
- **`ComplianceManager.verify_price_grounding(parsed_price, raw_price_snippet)`** реалізує принцип «нуль галюцинацій»:
  1. Відхиляє непозитивні ціни та порожні сніпети.
  2. Декодує HTML-сутності (`&nbsp;`, `&#160;`) і замінює нерозривні/тонкі пробіли (`\u00a0`, `\u2007`, `\u2009`, `\u200a`, `\u202f`) на звичайні.
  3. Витягує всі числові токени й парсить їх через `_parse_numeric_token()`, коректно розрізняючи європейський формат (`1.299,99`), американський (`1,299.99`) і роздільник тисяч (`1.299`).
  4. Повертає `(True, "GROUNDED...")`, лише якщо серед знайдених чисел є хоча б одне з відхиленням `|cand - parsed_price| <= 1.0`. Якщо grounding провалено, `relay_ingest.py` примусово понижує статус офера до `MANUAL_CHECK_LINK`.

---

## 5. Доменний скоринг якості та надійності каналу (`DomainSpecScorer`)

Модуль `src/omni_agent/core/spec_scorer.py` перетворює неструктуровані характеристики пропозиції на три нормалізовані метрики `[0..100]`: `quality_score`, `effective_quality_score` і `channel_score`.

### 5.1. Автодетекція профілю та формули `quality_score`

Метод `detect_profile(offer, task)` перевіряє спочатку явне поле `task.category`, а потім ключові слова у `category + raw_query + human_notes + offer.title` і маршрутизує товар в один із 4 скорерів:

1. **`monitors_large_format` (`_score_monitor`, база `38.0`)**:
   - **Здоров'я очей і тип матриці**: `IPS Black` (`+18`), `IPS` (`+14`), `VA/MVA/SVA` (`+6`). Для `OLED/QD-OLED/WOLED` застосовується контекстна логіка: якщо задача не суто геймерська (`eye_health_prioritized=True`), OLED отримує штраф `-4` через ризик вигорання й субпіксельне мерехтіння тексту; у суто ігрових задачах — `+10`. Наявність апаратного захисту очей (`ComfortView Plus`, `Flicker-Free/Safe`, `TÜV`, `Hardware Low Blue Light`) додає `+10`.
   - **Діагональ та формат** (`_extract_diagonal_inches` вміє читати як дюйми, так і префікси MPN `U43xx`, `43UN`, `38WR`, `U40xx`): 41.5–44" 4K 16:9 (`+12`), 37.5–40.5" WQHD+/5K2K (`+12`), 31.5"+ 4K (`+6`), а вузькі 34" 21:9 при запиті великого кіно/текстового формату отримують штраф `-8`.
   - **Ергономіка й порти**: `USB-C / PD 65W-90W / KVM / регулювання висоти / пульт` (`+6`).
   - **Бренд, гарантія, рейтинг**: `TIER_A_BRANDS` (23 бренди: Dell, LG, Apple, Sony, EIZO, EcoFlow тощо) `+8`, `TIER_B_BRANDS` `+4`; гарантія ≥ 36 міс `+4`, ≥ 24 міс `+2`; рейтинг ≥ 4.6 `+2`.
2. **`power_stations` (`_score_power_station`, база `45.0`)**:
   - **Хімія АКБ**: `Semi-Solid` (`+20`), `LiFePO4/LFP` (`+18`), застарілі `NMC/Li-Ion` (`-5`).
   - **Ресурс циклів**: ≥ 4000 (`+8`), ≥ 3000 (`+5`), ≥ 2000 (`+2`).
   - **Ємність**: ≥ 2000 Wh (`+10`), ≥ 1000 Wh (`+7`), ≥ 500 Wh (`+4`).
   - **Швидкість UPS**: ≤ 10 ms (`+10`), ≤ 20 ms (`+7`), > 25 ms (`-5`).
   - **Акустичний шум**: ≤ 35 dB (`+8`), ≤ 45 dB (`+4`), > 55 dB (`-6`), плюс бонус бренду.
3. **`ai_mini_pc` (`_score_ai_mini_pc`, база `45.0`, clamp `[15..100]`)**:
   - **Обсяг Unified Memory / RAM** (через `specs["ram_gb"]` або `extract_ram_gb`): ≥ 192 ГБ (`+30`), ≥ 128 ГБ (`+26`), ≥ 96 ГБ (`+20`), ≥ 64 ГБ (`+15`), ≥ 48 ГБ (`+9`), ≥ 32 ГБ (`+4`), ≤ 24 ГБ (`-8`).
   - **Архітектура та пропускна здатність пам'яті**: `M1/M2/M3 Ultra` (`+16`), `M2/M3/M4/M5 Max` (`+13`), `AMD AI Max+ 395 / Strix Halo` (`+12`), `M4/M5 Pro / GB10 / DGX Spark` (`+10`), `HX 370 / 8845HS` (`+3`).
   - **Серверні інтерфейси**: `10GbE` (`+5`), `Thunderbolt 5 / USB4` (`+4`), `Proxmox / ECC / PCIe` (`+3`).
4. **Декларативні JSON-профілі (`config/scoring_profiles/*.json`)**: після перевірки трьох вбудованих профілів `detect_profile()` зіставляє `category_aliases` та `keywords` із завантаженими JSON-конфігами й обчислює бал через `_score_declarative_profile()` (базовий бал, `brand_tiers.tier_a/tier_b`, regex-правила `rules[].pattern/delta`, рейтинг і кількість відгуків). У продакшні активні 4 профілі: `tools_hand_electric.json` (Knipex/LAOA/FNIRSI/суперконденсаторні спот-зварювачі), `measuring_instruments.json` (UNI-T/True RMS/AC-DC/Kelvin 4-wire/OMRON), `auto_diagnostics.json` (Vgate vLinker/BMW ENET/штраф за ELM327 v2.1) та `custom_teamwear.json` (Sorona, 220–340g GSM, Combed, Plus Size, Custom, Choice).
5. **`general` (`_score_general`, база `56.0`)**: резервний профіль за брендом, гарантією, рейтингом і кількістю відгуків.

### 5.2. Ефективна якість та оцінка каналу

- **Ефективна якість** поєднує інженерний рівень моделі з її фізичним станом:
  $$\text{effective\_quality\_score} = \text{round}(\text{quality\_score} \times \text{condition.factor},\ 1)$$
- **Оцінка каналу (`compute_channel_score`)**: `in_stock=False → 10.0`; інакше стартовий бал за `trust_tier` (`92 / 78 / 50`) ± швидкість доставки проти `task.urgency_days` ± гарантія.

---

## 6. Триетапна статистична воронка (`StatisticalFunnelEngine`)

Реалізована в `src/omni_agent/core/funnel.py`, воронка перетворює сирий масив пропозицій на структурований `FunnelAuditReport`, де кожен відкинутий лот отримує українське пояснення `prune_reason`.

### 6.1. Stage 1 — Семантичне, технічне та антипасткове сито

10 жорстких правил: `VERIFIED`, прямий URL (`is_direct_product_url`), `in_stock` + `realistic_landed_uah > 0`, `is_accessory_or_part` (kit-aware), `CROSS_CATEGORY_NOISE_MARKERS`, `variant_trap`, `detect_kit_trap` (`110V/US plug` блокуються завжди), `allowed_conditions`, геофільтр OLX (`pickup_regions`) та `min_ram_gb`. Усі вцілілі проходять `DomainSpecScorer.score_offer()`.

### 6.2. Stage 2 — Робастна медіана, бімодальна MPN суб-кластеризація та IQR із захистом преміуму

Опорна медіана `reference_median_uah` обчислюється за ієрархією якорів (`≥ 2` нових UA-оферів у `hotline/rozetka/prom` → всі `BRAND_NEW` → всі вцілілі).
- **Бімодальна MPN суб-кластеризація (`v1.6.0`):** якщо `task.canonical_mpns` містить `≥ 2` канонічних токенів, які утворюють підкластери по `≥ 2` офери з розкидом медіан `≥ 1.8×` (наприклад, бюджетний `LAOA` проти преміального `Knipex`), кожен підкластер отримує власну локальну медіану та межу IQR `c_q3 + 1.5 * max(c_q3 - c_q1, 0.15 * c_med)`, а в `offer.specs["subcluster_key"]` фіксується назва кластера. Це повністю усуває хибне відсікання преміальних брендів і хибні джекпоти для бюджетних.
- **Захист преміального сегмента:** офер дорожчий за `local_upper_fence` залишається у вибірці, якщо входить у топ-10% за `effective_quality_score`, не має дешевшої (`< 80%`) альтернативи тієї ж підгрупи з не гіршою якістю і не є спекулянтом того ж MPN (`> 1.8×` локальної медіани).

### 6.3. Stage 3 — Двовимірна матриця аномалій і джекпотів (`Discount % × Trust Tier`)

| Умова ціни / знижки (проти локальної медіани) | Tier 1 (Official) | Tier 2 (Escrow) | Tier 3 (Unverified) |
| :--- | :--- | :--- | :--- |
| $P < 0.25 \cdot M_{\text{local}}$ (підозріло дешево) | `QUARANTINE_LOW_TRUST` | `QUARANTINE_LOW_TRUST` | `QUARANTINE_LOW_TRUST` |
| $\text{discount} \ge 30\%$ | **`VERIFIED_JACKPOT`** | **`HUMAN_REVIEW_DEAL`** | `QUARANTINE_LOW_TRUST` |
| $\text{discount} < 30\%$ | **`STANDARD_VALID`** | **`STANDARD_VALID`** | `QUARANTINE_LOW_TRUST` |

---

## 7. Чотиривимірний Pareto/TOPSIS, Канонізація (Рівень 2) та Векторний шар

### 7.1. Фронт Парето та 4D TOPSIS (`core/pareto_topsis.py`)

`ParetoTopsisEngine` оптимізує пропозиції за критеріями: `effective_quality_score` (↑), `channel_score` (↑), `realistic_landed_uah` (↓) та опціональною **4-ю віссю `relevance_score`** (`relevance_weight`, у `OmniOrchestrator` активовано `0.10`), отриманою як косинусна близькість вектора офера до вектора задачі. `build_top_chart_quartet()` формує 4 унікальні hero-слоти (`best_overall_topsis`, `verified_jackpot_or_import`, `best_buy_today_ua`, `smart_open_box_or_review`) та картки **`Hard Trade-Off Dilemmas`** для імпорту/Open-Box з економією `≥ 15%`.

### 7.2. Двопросторова векторизація та захист від пастки сусідніх SKU (`core/vectorizer.py`)

Модуль реалізує повний векторний стек без обов'язкових зовнішніх векторних БД:
- **`TextEmbeddingProvider`**: підтримує `Gemini text-embedding-004` (`use_api=True` + `GEMINI_API_KEY`) із автоматичним fallback на детермінований zero-dependency **`embed_text_local_ngram(text, dim=256)`** (signed feature hashing по словах, морфологічних символьних 3–4-грамах для `UK/RU/EN/DE/PL`, біграмах і підсилених MPN-токенах).
- **`SpecVectorizer` (`SPEC_DIM = 12`)**: формує нормалізований числовий вектор вимірюваних ТТХ (`діагональ`, `Wh`, `RAM GB`, `IPS`, `VA`, `4K`, `USB-C`, `LiFePO4`, `Eye-Care`, гарантія, стан, якість).
- **`compare_offers_vectorized()` + `_detect_hard_conflicts()`**: захищає від типової пастки ембедингів, коли сусідні SKU (`Mac Studio 64GB` vs `128GB`, `EcoFlow DELTA 2` vs `DELTA 2 Max`, `Solo` vs `Kit`) мають `cos > 0.95`. Гейт перевіряє конфлікти явних MPN, RAM GB, ємності Wh (>15%), кваліфікаторів (`Max/Ultra/Pro/Plus/Mini/Lite/Air`) і kit traps, класифікуючи пару як **`IDENTICAL_MODEL`**, **`SIMILAR_ANALOG`** або **`DIFFERENT`**.
- **Персональний вектор смаку (`compute_preference_vector`)**: Rocchio-формула $v_{\text{pref}} = \text{norm}(\overline{v}_{\text{approved}} - 0.5 \cdot \overline{v}_{\text{rejected}})$ на основі минулих рішень користувача у `SQLiteStore.human_decisions`.

### 7.3. Класифікатор товарів Рівня 2, картинки та Substitute Discovery (`core/canonicalizer.py`)

- **`build_canonical_product_id()`**: формує детермінований ID `prod_<brand>_<mpn>` (наприклад `prod_unit_ut210e`), а для товарів без MPN — `prod_<category>_<sha1_10>`.
- **`group_offers_into_canonical_products()`**: групує офери в `CanonicalProduct`, виконує векторне злиття non-MPN товарів при `IDENTICAL_MODEL` і будує **`similar_products` (Substitute Discovery)** — список схожих аналогів (`SIMILAR_ANALOG`) із точним `spec_similarity` та `price_delta_uah`.
- **Еталонна картинка (`select_best_image_url` + `enrich_missing_image_via_og`)**: обирає найчистіше фото за пріоритетом каналу (`Rozetka 100 → Hotline 95 → Amazon 90 → Idealo/Ceneo 80 → Prom 65 → AliExpress 55 → OLX 40`), а для товарів без фото в живому режимі підтягує `<meta property="og:image">`.

---

## 8. Шар мережевих конекторів і Fail-Closed видобуток (`connectors/`)

### 8.1. Базова інфраструктура (`connectors/base.py`)

- **`polite_get()`** — асинхронний HTTP GET через `httpx.AsyncClient` із рандомізованими заголовками браузера (`USER_AGENTS`), `Accept-Language` та автоматичною санітизацією змінної середовища `NO_PROXY` (`_sanitize_no_proxy_env` прибирає `::1`, що запобігає крашам парсера IPv6 у `httpx`).
- **`is_antibot_challenge(status_code, html)`** — fail-closed детектор антиботу: миттєво спрацьовує на кодах `403/429/503`, сильних маркерах (`cf-turnstile`, `x5sec`, `datadome`, `validatecaptcha`, `_____tmd_____`, `aws-waf`), зв'язці `punish + (captcha | rgv587_flag)` або компактних сторінках `< 60 KB` зі словом `captcha` без DOM-карток товарів (`data-qaid="product_block"`, `data-cy="l-card"` тощо). Така перевірка уникає хибних спрацьовувань на великих SSR-сторінках Hotline/Prom, де згадується `/svc/recaptcha` у JS-конфігу.
- **`BaseConnector.make_manual_result()`** та **`build_manual_check_link()`** — при будь-якому блокуванні чи порожній видачі повертають `ChannelHarvestResult(status=MANUAL_CHECK_LINK)` із `ManualCheckLink`, що містить прямий URL пошуку та розраховану через `LandedCostEngine.calculate_foreign_breakeven_price()` точку беззбитковості.

### 8.2. Специфіка канальних конекторів

- **`RozetkaConnector` (`rozetka_smart.py`)**: працює через двохетапну API-гідратацію. Крок 1 — запит до `search.rozetka.com.ua/ua/search/api/v6/` із автопідстановкою `section_id` (`CATEGORY_SECTION_MAP`: монітори `80089`, міні-ПК `80095`). Крок 2 — для знайдених ID викликається `product-api.rozetka.com.ua/v4/goods/get-main`, що повертає точну ціну, статус наявності (`sell_status`), стан товару (`is_markdown / refurb`) і продавця (`seller_id == 5` → `TIER_1_OFFICIAL`, інакше `TIER_2_ESCROW`).
- **`HotlineConnector` (`hotline.py`)**: парсить `JSON-LD` і DOM-картки агрегатора, витягуючи мінімальну/максимальну ціну (`parse_price_range`), кількість пропозицій магазинів та заводські MPN для подальшого збагачення запиту.
- **`PromConnector` (`prom.py`)**: аналізує блоки `data-qaid="product_block"`, додає фіксовану оцінку ескроу/доставки (`70 ₴`), позначає канал як `TIER_2_ESCROW`.
- **`OLXConnector` (`olx.py`)**: підтримує регіональні slug-пошуки (`build_search_url`), розраховує динамічну комісію OLX Доставки `_estimate_olx_escrow_fee(price) = max(base_fee, price * 0.015 + 100.0)` і має опціональний локальний fallback через `chrome --headless=new --dump-dom` для JS-рендерингу (без жодного обходу CAPTCHA).
- **`AliExpressConnector` (`aliexpress.py`)** + **`TelegramPromoScraper` (`telegram_promos.py`)**: витягує вбудований SSR JSON (`_init_data_` або `DCData`) із пошукової сторінки, розпізнає вбудовані купони (`_parse_inline_coupon`), паралельно збирає промокоди з публічних веб-дзеркал Telegram (`https://t.me/s/<channel>`) і застосовує найкращий купон через `LandedCostEngine`.
- **`AmazonEUConnector` (`amazon_eu.py`)**: підтримує 5 доменів (`DE`, `PL`, `FR`, `IT`, `ES`). Для `DE` реалізує **подвійний маршрут (`_compute_landed_with_dual_route`)**: автоматично рахує прямий експорт (`-19% VAT` + `~25 EUR` доставки) проти доставки на склад форвардера (`NP Shopping / Meest`, без повернення VAT), обирає дешевший варіант і зберігає порівняння в `specs["dual_route_comparison"]`. Додатково витягує вторинні ціни **Amazon Warehouse / Retourenkauf** (`_extract_secondary_warehouse_price`).
- **`IdealoDEConnector` (`idealo_de.py`)** і **`CeneoPLConnector` (`ceneo_pl.py`)**: прайс-агрегатори Німеччини (`EUR`) та Польщі (`PLN`), маршрутизовані через форвардерів `DE`/`PL`.
- **`SmartDeepLinkGenerator` (`deep_links.py`)**: генерує два набори структурованих `ManualCheckLink` із точками беззбитковості:
  - 7 українських secondary/outlet посилань (`OLX Київ`, `Prom б/в`, `Rozetka Уцінка`, `Telemart Refurb`, `CompBest`, `Hotline`, `IZI/Shafa`);
  - 5 закордонних партнерських deep-links (`Allegro.pl`, `Alza.cz`, `Heureka.cz`, `Amazon US`, `eBay US`).

---

## 9. Локальний резидентний релей та спеціалізовані воркспейси (`local_relay/`)

Оскільки хмарні IP масово отримують `403/x5sec/Cloudflare` на OLX, Prom, AliExpress і Amazon, система виносить мережевий збір у повністю автономний скрипт `local_relay/omni_residential_harvester.py` (3 257 рядків, **0 зовнішніх pip-залежностей** — виключно стандартна бібліотека Python 3).

### 9.1. Внутрішня будова `omni_residential_harvester.py`

- **Мікро-DOM рушій (`MiniNode`, `MiniHTMLParser`, `parse_dom`)**: власний легковаговий парсер HTML поверх `html.parser`, що підтримує пошук за тегами, класами й атрибутами без потреби встановлювати `BeautifulSoup` або `lxml` на ноутбуці користувача.
- **HTTP та антибот-політика**: `http_get()` працює через `urllib.request` з декодуванням `gzip/deflate`, ротацією `User-Agent`, cookies (`aep_usuc_f` для USD/UA на AliExpress) та ввічливим rate-limiting через глобальний м'ютекс `_ALIEXPRESS_LOCK` із паузою `4.5–6.5 с` між запитами.
- **Локальний `--chrome` DOM fallback**: `_find_chrome_path()` знаходить Chrome/Edge на Windows/Linux/macOS і при порожній SSR-видачі або JS-рендерингу викликає `_dump_dom_with_chrome()` для OLX, AliExpress, Amazon.de і Hotline. Якщо й Chrome повертає антибот — фіксується fail-closed `manual_link`.
- **Парсер вручну збережених сторінок (`saved_pages/`)**: `parse_saved_pages_dir()` сканує локальну папку з HTML-файлами (`Ctrl+S` із живого браузера), автоматично розпізнає канал (`detect_saved_page_channel`) і витягує реальні картки товарів, зокрема з живого DOM Rozetka (`_parse_rozetka_saved_html`).
- **Розмаскування AliExpress Welcome Deal**: при виявленні банера знижки нового покупця на картці AliExpress скрипт фіксує `welcome_price_usd`, `welcome_discount_usd`, розраховує оцінку для існуючого акаунта `est_existing_price_usd = shown_price * 1.08` і додає прозору примітку в `raw_price_snippet` та `specs`.
- **Маніфестні фільтри (`relay_tasks.json`)**: підтримуються канальні запити `channel_queries`, масиви `search_queries`, жорсткий гейт `in_stock` (відсікає `unavailable / out_of_stock / archive / limited_out`), а також пост-збірна фільтрація `_passes_relevance_filter()` за `min_price_uah`, `exclude_terms` і `must_include_any`.
- **Безпечне авто-оновлення та вихідні артефакти (`START_LOCAL_HARVEST.bat`)**: Windows-лаунчер за замовчуванням підтягує лише `relay_tasks.json` із обов'язковою JSON-валідацією; оновлення Python-коду `omni_residential_harvester.py` виконується **лише за явним прапором `--update-code` із перевіркою `SHA-256`** (`omni_residential_harvester.py.sha256`). Також скрипт збирає `image_url` по всіх каналах і використовує єдині курси з `rates.json` + кеш Monobank (`data/fx_cache.json`).

### 9.2. Виділений воркспейс `local_relay/the_pashyny/`

Окремий підпроєкт для партійної закупівлі командної форми (`pashyny_tasks.json`, `roster_and_sizes.json`, `roster_builder.html`, `assets/`), який поєднує Reliable-Tier Pareto Front із партійним оптимізатором `optimize_parcel_split`.

### 9.3. Імпорт результатів релею в ядро (`storage/relay_ingest.py`)

`omni-agent ingest-relay <json>` конвертує `RelayBundle → ShoppingTask / NormalizedOffer`, виконує `Price Grounding`, `ConditionGrader`, `LandedCostEngine`, крос-задачну дедуплікацію й запускає повний аналітичний конвеєр `OmniOrchestrator.run_task()`.

### 9.4. Віддалений Telegram-демон (`remote/telegram_bot_daemon.py`)

Для запуску харвесту з телефону без відкриття портів на роутері реалізовано **`TelegramRelayDaemon`** (long-polling до Telegram Bot API, whitelist за `OMNI_TG_ALLOWED_CHAT_IDS`, 1-клік лаунчер `local_relay/START_TELEGRAM_DAEMON.bat` і команда `omni-agent telegram-daemon`):
- `/status` — стан демона, кількість задач і підсумок останнього запуску;
- `/tasks` — список задач у `relay_tasks.json`;
- `/add <назва>` — додавання нової задачі прямо з телефону;
- `/harvest [task_id]` — фоновий запуск `omni_residential_harvester.py --chrome` + `ingest-relay` із надсиланням у чат короткого звіту та файлу `CATALOG_REPORT.html`;
- `/stop` — коректне переривання активного процесу.

---

## 10. Оркестрація, LLM-аудит, векторне сховище та синхронізація

### 10.1. Оркестратор (`src/omni_agent/orchestrator.py`)

`OmniOrchestrator` виконує 2-хвильовий живий збір (`Wave 1 UA → Wave 2 Global` із `TelegramPromoScraper`, опціональним `RAPIDAPI_KEY / APIFY_TOKEN` fallback для AliExpress та записом телеметрії `record_channel_metric`), проганяє `StatisticalFunnelEngine` → векторизацію (`relevance_score`, `preference_score`) → 4D `ParetoTopsisEngine` (`relevance_weight=0.10`) → `Canonicalizer` (`CanonicalProduct` + `og:image` + `similar_products`) → збереження в SQLite (офери, канонічні товари, ембединги) → звіти та синхронізацію. У живих CLI-командах автоматично активовано `use_live_fx=True` (картковий Monobank).

### 10.2. Опціональний AI-аудитор (`core/gemini_studio_opt.py`)

`OptionalGeminiReviewer` звертається до `gemini-2.5-flash` лише за наявності `GEMINI_API_KEY`, кешує відповіді за `SHA-256` у SQLite з **TTL 48 годин** (`cache_ttl_hours=48`) та жорстким лімітом `max_calls_per_task=5`.

### 10.3. SQLite WAL, векторне сховище та телеметрія (`storage/sqlite_store.py`, `drive_backup.py`)

`SQLiteStore` працює в режимі **`PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON;`** із таблицею міграцій `schema_migrations` (`v1..v4`) та безпечною `ALTER TABLE`-міграцією для існуючих баз:
1. `tasks`, `offers_current` (з `canonical_id`), `price_history_snapshots`, `funnel_audits`, `manual_check_links`, `human_decisions` (не перезатирається).
2. **`canonical_products` (v3)** — Рівень 2 ієрархії (`canonical_id`, `display_name`, `primary_image_url`, `min_landed_uah`, `offers_count`, `channels_json`).
3. **`entity_embeddings` (v4)** — бінарне (`float32` `array('f')`) векторне сховище для `task`, `canonical_product` і `offer` у просторах `text` та `spec`, із методами `find_nearest_embeddings()` та `get_user_preference_vector()`.
4. **`harvest_run_metrics` (v2)** — телеметрія каналів; `get_channel_health()` автоматично виявляє **`SELECTOR_DRIFT`** (3 послідовних порожніх `HTTP 200`) або `ANTIBOT_BLOCKED`.

Атомарний бекап на Google Drive виконується через `sqlite3.Connection.backup()` у `drive_backup.py`.

### 10.4. Двосторонній міст Google Sheets (`gsheets_bridge.py` + `Code.gs`)

- **`Code.gs` fail-closed:** `_verifySecret()` повертає `false`, якщо `OMNI_SYNC_SECRET` не налаштовано в Script Properties (хелпер `setSyncSecret()`).
- **Двосторонній обмін:** `pull_pending_tasks` (з `1_Task_Queue`), `push_harvest_results` (пише `A:V` і зберігає `W:Y`), **`pull_human_decisions`** (`GoogleSheetsBridge.sync_human_decisions_to_store()` повертає вердикти з колонок `W:Y` назад у SQLite).

---

## 11. Шар візуалізації, CLI та когнітивні скіли

1. **Інтерактивний HITL-портал (`ui/dashboard_app.py` + `ui/report_renderer.py`)**: FastAPI-сервер + автономний HTML із мініатюрами фото `image_url`, бейджами `canonical_id`, 4-слотовим Quartet, Hard Trade-Offs і слайдерами TOPSIS.
2. **Уніфікований 5-канальний каталог (`reporting/catalog_dashboard.py`)**: `build_catalog_payload_from_bundles()` будує стандартний 5-канальний каталог поверх результатів ядра, рендерить панель Рівня 2 (`CanonicalProducts` із фото й цінами) та мініатюри товарів у таблицях.

### CLI-команди (`src/omni_agent/cli.py`)

- `omni-agent search "<query>" [--ua-only] [--include-used] [--budget ...] [--weight-kg ...] [--customs-mode ...] [--demo]`
- `omni-agent run-queue [--tasks-json ...] [--from-gsheets] [--sync-decisions] [--push-gsheets] [--backup-drive]`
- `omni-agent serve [--host 127.0.0.1] [--port 8765]`
- `omni-agent ingest-relay <relay_json> [--ua-only] [--include-used] [--push-gsheets] [--backup-drive]`
- `omni-agent export-relay-tasks [--db-path ...] [--out local_relay/relay_tasks.json]` (експорт лише активних некуплених задач)
- `omni-agent telegram-daemon [--tasks local_relay/relay_tasks.json]`

---

## 12. Тестування та GitHub Actions CI

- **GitHub Actions (`.github/workflows/ci.yml`)**: на кожен `push / PR` у `main` автоматично виконує `uv run python -m pytest -v` та `python3 local_relay/omni_residential_harvester.py --self-test`.
- **`omni-shopping-agent/tests/` — 87 тестів у 11 спринтах**:
  - Спринти 1–8 (69 тестів): ядро, `LandedCost`, конектори, воронка, TOPSIS, портал, URL/geo/AI-PC, релей, Welcome Deal, `saved_pages`, kit-aware фільтр.
  - **`test_sprint9_top10_improvements.py`** — паритет `LandedCost` ядра й релею, Monobank `rateSell/rateCross` + NBU кеш, партії + `optimize_parcel_split`, бімодальний IQR, декларативні JSON-профілі, `pull_human_decisions`, `export-relay-tasks`, SQLite WAL + `SELECTOR_DRIFT`, fail-closed `Code.gs`, Gemini TTL.
  - **`test_sprint10_hierarchy_and_telegram_daemon.py`** — 3-рівнева ієрархія, пріоритет фото, `ALTER TABLE` міграція старої SQLite БД, `TelegramRelayDaemon` (авторизація, `/add`, `/tasks`, `/status`, polling).
  - **`test_sprint11_vectorization.py`** — n-gram ембединги, `SpecVectorizer`, hard-conflict guard (`64GB` vs `128GB`, `DELTA 2` vs `DELTA 2 Max`), Substitute Discovery, 4-та вісь TOPSIS, `entity_embeddings` та `Preference Vector`.

Актуальний статус аудитів і наступні кроки розвитку наведено у [`04_WEAKNESSES_AND_TOP10_IMPROVEMENTS.md`](04_WEAKNESSES_AND_TOP10_IMPROVEMENTS.md).
