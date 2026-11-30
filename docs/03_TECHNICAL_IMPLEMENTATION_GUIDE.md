# Omni Shopping Agent — Повний технічний довідник реалізації (Рівень 3)

> Поглиблений інженерний довідник (~15× обсягу стратегічного плану [`01_VISION_AND_STRATEGY.md`](01_VISION_AND_STRATEGY.md) та ~5× концепції [`02_ARCHITECTURE_AND_PRINCIPLES.md`](02_ARCHITECTURE_AND_PRINCIPLES.md)). Документ пояснює, **як саме реалізовано кожен принцип у коді**: модулі, класи, методи, математичні формули, структури даних, порогові значення, потоки виконання та експлуатаційні сценарії.

---

## 1. Огляд екосистеми та топологія репозиторіїв

Екосистема складається з двох пов'язаних GitHub-репозиторіїв і набору когнітивних скілів платформи Antigravity:

1. **`omni-shopping-agent`** (основна продакшн-платформа, Python ≥ 3.11, пакетний менеджер `uv`, збірка `hatchling`, CLI `omni-agent`).
2. **`aliexpress-deals-finder`** (історичний попередник і спеціалізований прототип для AliExpress + Telegram promos + EU arbitrage, CLI `aliexpress-deals`).

### 1.1. Карта модулів `omni-shopping-agent`

```text
omni-shopping-agent/
├── pyproject.toml                        # Залежності (httpx, bs4, pydantic, fastapi, uvicorn, rich) та entrypoint `omni-agent`
├── run_harvester.bat / run_portal.bat    # Windows-лаунчери для черги задач та локального HITL-порталу
├── google_apps_script/
│   ├── Code.gs                           # Вебхук Google Sheets (doGet/doPost), setupMasterSpreadsheet(), захист W:Y
│   └── appsscript.json                   # Маніфест Apps Script
├── local_relay/
│   ├── omni_residential_harvester.py     # Zero-dependency резидентний збирач (3 257 рядків, тільки stdlib Python)
│   ├── START_LOCAL_HARVEST.bat           # Авто-оновлення + 1-клік запуск збору + відкриття HTML-каталогу
│   ├── relay_tasks.json                  # Активний маніфест мультиканальних задач (Wave 5)
│   ├── saved_pages/                      # Папка для вручну збережених браузером HTML-сторінок
│   └── the_pashyny/                      # Виділений воркспейс для командної форми (pashyny_tasks.json, roster_builder.html, assets/)
├── src/omni_agent/
│   ├── cli.py                            # CLI: search | run-queue | serve | ingest-relay
│   ├── orchestrator.py                   # OmniOrchestrator: 2-хвильовий живий збір, демо-режим, звітність
│   ├── config/
│   │   └── routes_and_rates.py           # Тарифи форвардерів (9 країн), EU VAT, курси FX, митний поріг 150 EUR
│   ├── core/
│   │   ├── models.py                     # Pydantic-схеми: ShoppingTask, NormalizedOffer, LandedCostResult тощо
│   │   ├── landed_cost.py                # LandedCostEngine: розрахунок повної ціни + бінарний пошук breakeven
│   │   ├── normalizer.py                 # Очищення назв, витяг MPN, kit-aware аксесуари, kit traps, URL guard, RAM
│   │   ├── condition_grader.py           # 5-рівнева оцінка фізичного стану + лічильник пробігу
│   │   ├── compliance.py                 # GDPR-санітизація запитів + DOM Price Grounding
│   │   ├── spec_scorer.py                # DomainSpecScorer: quality_score, effective_quality_score, channel_score
│   │   ├── funnel.py                     # StatisticalFunnelEngine: 3-етапна воронка (Sieve → IQR → 2D Jackpot Matrix)
│   │   ├── pareto_topsis.py              # ParetoTopsisEngine: Парето-фронт, TOPSIS, Quartet, Hard Trade-Offs
│   │   └── gemini_studio_opt.py          # OptionalGeminiReviewer: опціональний Gemini 2.5 Flash + SQLite SHA-256 кеш
│   ├── connectors/
│   │   ├── base.py                       # BaseConnector, polite_get, is_antibot_challenge, ManualCheckLink
│   │   ├── rozetka_smart.py              # RozetkaConnector: 2-етапна гідратація API v6 → product-api v4
│   │   ├── hotline.py                    # HotlineConnector: JSON-LD + парсинг діапазонів цін
│   │   ├── prom.py                       # PromConnector: HTML картки Prom.ua + Prom-оплата
│   │   ├── olx.py                        # OLXConnector: HTML + опціональний Headless Chrome + ескроу-комісія
│   │   ├── aliexpress.py                 # AliExpressConnector: _init_data_ / DCData + TelegramPromoScraper
│   │   ├── telegram_promos.py            # TelegramPromoScraper: парсинг публічних каналів t.me/s/<channel>
│   │   ├── amazon_eu.py                  # AmazonEUConnector: DE/PL/FR/IT/ES + подвійний маршрут + Warehouse
│   │   ├── idealo_de.py / ceneo_pl.py    # Прайс-агрегатори Німеччини та Польщі
│   │   └── deep_links.py                 # SmartDeepLinkGenerator: 7 UA secondary + 5 EU/US deep-links
│   ├── storage/
│   │   ├── sqlite_store.py               # SQLiteStore: 6 таблиць, історія цін, алерти, захист human_decisions
│   │   ├── relay_ingest.py               # Імпорт JSON-бандлів релею в аналітичне ядро
│   │   ├── gsheets_bridge.py             # Експорт 2D-масивів A:V і HTTP-міст до Code.gs
│   │   └── drive_backup.py               # Атомарний бекап SQLite через Connection.backup()
│   ├── reporting/
│   │   └── catalog_dashboard.py          # Детермінований генератор 5-канального HTML-каталогу (Zero-Hallucination)
│   └── ui/
│       ├── dashboard_app.py              # FastAPI HITL Portal (HTML + REST API /api/tasks, /api/search, /api/decisions)
│       └── report_renderer.py            # Генератор автономного HITL HTML-звіту з живими слайдерами TOPSIS
└── tests/                                # 69 тестів у 8 спринтах (Sprint 1..8)
```

### 1.2. Наскрізний потік даних

```mermaid
flowchart TD
    U["Користувач / Когнітивний цикл (omni-iterative-research)"] --> T["Маніфест relay_tasks.json або 1_Task_Queue (Google Sheets)"]
    T --> M1["Гілка A: Локальний релей (home IP)\nomni_residential_harvester.py"]
    T --> M2["Гілка B: Прямий збір ядром\nOmniOrchestrator._harvest_live()"]
    M1 -->|"saved_pages/ + --chrome"| JSON["latest_relay_result.json\n+ CATALOG_REPORT.html + COPY_TO_ANTIGRAVITY.md"]
    JSON -->|"omni-agent ingest-relay"| ING["storage/relay_ingest.py\n(Price Grounding + LandedCost + Dedup)"]
    JSON -->|"catalog_dashboard.py"| CAT["5-канальний Zero-Hallucination Каталог"]
    ING --> CORE["Аналітичне ядро:\nDomainSpecScorer -> StatisticalFunnelEngine -> ParetoTopsisEngine"]
    M2 -->|"Wave 1 (UA) -> Wave 2 (Global)"| CORE
    CORE --> GEM["OptionalGeminiReviewer\n(0 LLM calls без ключа / SQLite кеш)"]
    CORE --> DB["SQLiteStore (shopping_hub.db)\n+ Price Drop Alerts + human_decisions"]
    DB --> HITL["FastAPI HITL Portal + latest_report.html + briefing.md"]
    DB --> GS["GoogleSheetsBridge -> Code.gs\n(A:V машинний запис, W:Y людські рішення)"]
    DB --> BK["drive_backup.py\n(атомарний backup на Google Drive)"]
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

### 2.2. Ключові структури

- **`ShoppingTask`** описує намір закупівлі: `task_id`, `raw_query`, `canonical_mpns` (список заводських артикулів), `queries_i18n` (`uk/en/de/pl/cz`), `category`, `allowed_conditions`, `max_budget_uah`, `target_price_uah`, `urgency_days` (дефолт `14`), `estimated_weight_kg` (`1.5`), `volumetric_factor` (`1.0`), `customs_mode`, `pickup_regions` (наприклад, `["Київ", "Житомир"]`), `require_local_pickup`, `min_ram_gb`, `status`, `human_notes`.
- **`LandedCostResult`** фіксує повну бухгалтерію ціни: `route_country`, `direct_to_ua_export`, `item_price_raw`, `currency`, `coupon_discount_raw`, `applied_coupon_code`, `vat_deducted_uah`, `origin_shipping_uah`, `forwarder_fee_uah`, `customs_duty_vat_uah`, `broker_fee_uah`, `fx_spread_uah`, `local_escrow_shipping_uah`, `base_landed_uah`, `realistic_landed_uah`, `billable_weight_kg`, `risk_flags`, `notes_uk`.
- **`NormalizedOffer`** об'єднує всі атрибути пропозиції: ідентифікатори (`offer_id`, `task_id`, `channel`, `route_country`, `store_name`, `trust_tier`), текстові дані (`title`, `normalized_title`, `mpn_codes`), комерційні параметри (`url`, `image_url`, `price_raw`, `currency`, `shipping_raw`, `in_stock`, `delivery_days`, `warranty_months`, `seller_rating`, `orders_or_reviews`, `coupons`), вкладені об'єкти `ConditionAssessment` та `LandedCostResult`, поля довіри (`verification_status`, `raw_price_snippet`, `is_grounded`), розширюваний словник `specs` та обчислені метрики ранжування (`quality_score`, `effective_quality_score`, `channel_score`, `topsis_score`, `is_pareto`, `deal_badge`, `discount_vs_median_pct`, `prune_reason`, `breakeven_hint_uk`, `tradeoff_summary_uk`).
- **`RelayBundle` → `RelayTaskBundle` → `RelayOfferInput` / `RelayManualLinkInput`** (`storage/relay_ingest.py`) — транспортна JSON-схема (`schema_version="1.0"`), якою локальний збирач передає результати в аналітичне ядро.

---

## 3. Фінансовий рушій вартості «під ключ» (`LandedCostEngine`)

Модуль `src/omni_agent/core/landed_cost.py` у парі з конфігурацією `src/omni_agent/config/routes_and_rates.py` забезпечує детерміноване перетворення будь-якої локальної чи закордонної ціни у гривні.

### 3.1. Довідникові параметри (`routes_and_rates.py`)

- **Тарифи форвардерів (`DEFAULT_FORWARDERS`)** описані моделлю `ForwarderRate(country_code, provider_name, base_fee_usd, per_kg_usd, min_weight_kg=0.5, delivery_days_est)`:
  - `PL` (Meest / NP Shopping PL): `$2.5 + $3.0/кг`, 6 дн.
  - `CZ` (NP Shopping CZ): `$3.0 + $3.5/кг`, 7 дн.
  - `DE` (Meest / NP Shopping DE): `$3.5 + $3.8/кг`, 8 дн.
  - `FR`, `NL`, `ES`, `IT`: `$4.0 + $4.5/кг`, 10–11 дн.
  - `GB`: `$4.5 + $5.0/кг`, 12 дн.
  - `US`: `$5.0 + $6.5/кг`, 14 дн.
- **Ставки ПДВ у ЄС (`EU_VAT_RATES`)**: `DE 19%`, `FR/GB 20%`, `CZ/ES/NL 21%`, `IT 22%`, `PL 23%`.
- **Базові курси (`DEFAULT_FX_RATES_UAH`)**: `USD=41.5`, `EUR=45.0`, `PLN=10.5`, `CZK=1.78`, `GBP=52.5`, `UAH=1.0`.
- **Фінансові константи**: `CUSTOMS_THRESHOLD_EUR = 150.0`, `DEFAULT_BROKER_FEE_UAH = 350.0`, `MAJOR_FX_SPREAD_PCT = 0.01` (1% для EUR/USD), `DEFAULT_FX_SPREAD_PCT = 0.02` (2% для PLN/CZK/GBP тощо).

### 3.2. Покроковий алгоритм `LandedCostEngine.calculate()`

1. **Автопідбір купона (`match_best_coupon`)**: для кожного купона з `coupons` суми `min_spend` і `discount_amount` конвертуються через крос-курс у валюту товару (`_convert_currency`). Якщо `item_price_raw >= min_spend_in_item_cur`, обирається купон із максимальною знижкою, обмеженою ціною товару:
   `discounted_gross_raw = max(0, item_price_raw - coupon_discount_raw)`.
2. **Конвертація базової ціни та доставки по країні відправлення**:
   `discounted_gross_uah = discounted_gross_raw * fx[cur]`,
   `origin_shipping_uah = max(0, shipping_raw) * fx[cur]`.
3. **Вирахування європейського VAT (прямий експорт)**: якщо `route != "UA"`, `direct_to_ua_export=True` і країна присутня в `EU_VAT_RATES`:
   $$P_{\text{net}} = \frac{P_{\text{gross}}}{1 + r_{\text{VAT}}}, \qquad \text{vat\_deducted} = P_{\text{gross}} - P_{\text{net}}$$
   Інакше `net_item_uah = discounted_gross_uah` і `vat_deducted_uah = 0`.
4. **Розрахунок форвардингу**:
   `billable_weight_kg = max(min_weight_kg, round(weight_kg * max(0.1, volumetric_factor), 3))`.
   Якщо `route != "UA"` і `direct_to_ua_export=False`:
   - для країни з `DEFAULT_FORWARDERS`: `forwarder_fee_usd = base_fee_usd + per_kg_usd * billable_weight_kg`;
   - для незареєстрованих країн (крім `CN`, звідки доставка вже сидить у `shipping_raw`): резервна формула `$4.0 + $4.0 * billable_weight_kg`.
5. **Українське розмитнення**: визначається еквівалент у євро `net_item_eur = net_item_uah / fx["EUR"]`. За умови `route != "UA"` та `customs_mode == STANDARD_150EUR`: якщо `net_item_eur > 150.0`, на суму перевищення `E = (net_item_eur - 150.0) * fx["EUR"]` нараховується мито `0.10 * E` та ПДВ `0.20 * (E + 0.10 * E) = 0.22 * E`, сумарно **32% від перевищення** (`customs_duty_vat_uah = 0.32 * E`). У режимі `ENERGY_EXEMPT` або `NONE` митні платежі дорівнюють `0`.
6. **Брокер та валютний спред**:
   - `broker_fee_uah = 350.0`, якщо `customs_duty_vat_uah > 0`, інакше `0.0`.
   - `fx_spread_uah`: якщо `cur != "UAH"`, застосовується до `(net_item_uah + origin_shipping_uah + forwarder_fee_uah)` зі ставкою `1%` для `EUR/USD` і `2%` для інших валют.
7. **Підсумкові показники**:
   $$\text{base\_landed\_uah} = P_{\text{net}} + S_{\text{origin}} + F_{\text{forwarder}} + C_{\text{customs}} + L_{\text{escrow}}$$
   $$\text{realistic\_landed\_uah} = \text{base\_landed\_uah} + B_{\text{broker}} + X_{\text{fx\_spread}}$$
8. **Автоматичні прапорці ризику (`risk_flags`)**:
   - `BORDERLINE_150EUR_FX_RISK` — коли `140.0 <= net_item_eur <= 155.0` у стандартному митному режимі (курс НБУ на день перетину кордону може перекинути посилку через ліміт);
   - `DOUBLE_VAT_WARNING` — коли товар іде з ЄС через форвардера (`direct_to_ua_export=False`) і при цьому перевищує `150 EUR` (покупець сплачує і європейський VAT, і українське розмитнення);
   - `DEAD_ZONE_UNPROFITABLE` — коли `net_item_uah < 1000 ₴`, а вартість форвардера перевищує 30% ціни самого товару.

### 3.3. Інверсний пошук точки беззбитковості (`calculate_foreign_breakeven_price`)

Коли іноземний канал заблокований антиботом або представлений лише deep-link посиланням, користувачу потрібно знати точний поріг: «за скільки євро/злотих/доларів ще є сенс купувати за кордоном?». Через кусково-лінійну функцію мита зі стрибком у `150 EUR` (де миттєво додається `broker_fee_uah = 350 ₴`) аналітичне обернення схильне до крайових похибок. Тому `LandedCostEngine` реалізує **монотонний бінарний пошук** (`60` ітерацій) на інтервалі `[0, (best_ua_uah / rate) * 2 + 100]`:

- Спочатку перевіряється `item_price_raw = 0.0`: якщо навіть гола доставка дорожча за `best_ua_uah`, повертається `max_foreign_price = 0.0` із поясненням «Невигідно».
- Після 60 кроків бісекції значення округлюється вниз до цента (`int(low * 100) / 100.0`) і додатковим циклом `while` гарантується суворе виконання нерівності `calculate(candidate).realistic_landed_uah <= best_ua_uah`.
- Результат форматується у зрозумілу підказку `hint_uk`, наприклад: *«Точка беззбитковості (DE Direct): до 412.85 EUR (еквівалент кращої ціни UA 18 999 ₴ з урахуванням доставки та мита)»*.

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
4. **`general` (`_score_general`, база `56.0`)**: бренд Tier A (`+14`) / Tier B (`+8`) / інші (`+2`), гарантія (`+8 / +6 / +3 / -5` за 0 міс), рейтинг (`+8` за ≥ 4.8 до `-6` за < 3.5), обсяг відгуків/замовлень (`+6` за ≥ 100, `+4` за ≥ 20, `+2` за ≥ 5).

### 5.2. Ефективна якість та оцінка каналу

- **Ефективна якість** поєднує інженерний рівень моделі з її фізичним станом:
  $$\text{effective\_quality\_score} = \text{round}(\text{quality\_score} \times \text{condition.factor},\ 1)$$
  Завдяки цьому вживаний (`0.72`) флагман LG 43UN700 може об'єктивно змагатися з новим (`1.00`) бюджетним VA-монітором без ручних підкруток.
- **Оцінка каналу (`compute_channel_score`)**: якщо `in_stock=False` → одразу `10.0`. Інакше стартовий бал визначається рівнем довіри (`Tier 1 = 92.0`, `Tier 2 = 78.0`, `Tier 3 = 50.0`), коригується швидкістю доставки проти `task.urgency_days` (`+4` за ≤ 2 дні, `+2` за ≤ половини терміну, або штраф `-2` за кожен прострочений день до `-20`) і гарантією (`+8` за ≥ 36 міс, `+6` за > 24 міс, `+4` за 12–24 міс, `-8` за 0 міс).

---

## 6. Триетапна статистична воронка (`StatisticalFunnelEngine`)

Реалізована в `src/omni_agent/core/funnel.py`, воронка перетворює сирий масив пропозицій на структурований `FunnelAuditReport`, де жоден відкинутий лот не зникає безслідно — кожен отримує українське пояснення `prune_reason` і потрапляє в аудит.

### 6.1. Stage 1 — Семантичне, технічне та антипасткове сито

Кожен офер перевіряється послідовно за 10 жорсткими правилами; перше порушення переводить його в `pruned_offers` із бейджем `PRUNED_OUTLIER`:

1. `verification_status != VERIFIED`.
2. URL не є прямою карткою товару (`is_direct_product_url`, із винятком для синтетичних тестових фікстур `https://example.com/...`).
3. `not in_stock` або `realistic_landed_uah <= 0`.
4. `is_accessory_or_part(offer.title, task.raw_query)` — відсікання кабелів/кронштейнів/чохлів.
5. `CROSS_CATEGORY_NOISE_MARKERS` (20 маркерів стороннього шуму на кшталт `відеоняня`, `мультиварка`, `4.3 дюйма`, `формат 4:3`, `stream controller`, `barebone`, `без озп`), якщо маркер відсутній у запиті користувача.
6. `offer.specs.get("variant_trap") is True` — пастка мульти-SKU варіанту (коли вітринна ціна вказана за дешевий аксесуар всередині картки).
7. `detect_kit_trap(offer.title)` — якщо задача явно не просить «тушку» (`_task_wants_body_only` шукає `solo / body only / без акумулятора / тушка`), відхиляються всі kit traps; але **пастки напруги/вилки (`110V / US plug`) блокуються завжди**, навіть якщо користувач шукає тушку.
8. `offer.condition.code not in set(task.allowed_conditions)`.
9. **Геофільтр самовивозу OLX**: якщо `task.require_local_pickup=True`, задано `task.pickup_regions` і `channel == "olx"`, перевіряється локація оголошення (`specs["location"]` / `store_name`); міста поза радіусом живого огляду відсіюються.
10. **Мінімальний RAM**: якщо `task.min_ram_gb` заданий і з назви або `specs["ram_gb"]` витягнуто менше значення, пропозиція відхиляється (критично для відсіювання 16–32 ГБ конфігурацій у пошуку AI-станцій на 64–128 ГБ).

Усі вцілілі після Stage 1 проходять перерахунок `DomainSpecScorer.score_offer(offer, task)` (якщо `rescore_specs=True`).

### 6.2. Stage 2 — Робастна опорна медіана та IQR-відсікання із захистом преміуму

Щоб ціни на вживані лоти чи поодинокі аномалії не викривлювали ринковий орієнтир, `reference_median_uah` обчислюється за ієрархією якорів:
1. Якщо знайдено **≥ 2 нових українських оферів** у якірних каналах (`hotline`, `rozetka`, `prom` із `BRAND_NEW`) — медіана береться **тільки по них**.
2. Інакше — по всіх `BRAND_NEW` пропозиціях.
3. Інакше — по всіх вцілілих оферах.

Далі на відсортованому масиві всіх цін Stage 1 лінійною інтерполяцією (`_percentile`) рахуються квартилі $Q_1$ (`25%`), $Q_3$ (`75%`) та робастний міжквартильний розмах із нижньою підлогою 10% медіани (захист від нульового IQR при однакових цінах):
$$\text{IQR} = \max(Q_3 - Q_1,\ 0.10 \cdot M_{\text{ref}}), \qquad F_{\text{upper}} = Q_3 + 1.5 \cdot \text{IQR}$$

Для кожного офера обчислюється відносна знижка до медіани:
$$\text{discount\_vs\_median\_pct} = \frac{M_{\text{ref}} - P}{M_{\text{ref}}} \times 100\%$$

**Захист преміального сегмента (Quality-Tier Protection):** звичайний IQR викинув би дорогий флагманський монітор або станцію більшої ємності, хоча його ціна обґрунтована вищою інженерною якістю. Тому обчислюється 90-й перцентиль `top_10_quality_cutoff`:
- Якщо $P > F_{\text{upper}}$, офер **залишається у вибірці**, якщо він входить у топ-10% за `effective_quality_score`, немає іншого офера з не гіршою якістю дешевшого за `0.80 * P`, і він не є спекулянтом того ж самого MPN (`> 1.8 * reference_median`).
- Якщо ж існує дешевша (< 80% ціни) альтернатива рівної чи кращої якості або точний збіг MPN (`_shares_exact_mpn`) за ціною понад `1.8×` медіани — офер відсіюється як `PRUNED_OUTLIER` із фіксацією причини.

### 6.3. Stage 3 — Двовимірна матриця аномалій і джекпотів (`Discount % × Trust Tier`)

Вцілілі після Stage 2 класифікуються у чотири кошики:

| Умова ціни / знижки | Tier 1 (Official) | Tier 2 (Escrow) | Tier 3 (Unverified) |
| :--- | :--- | :--- | :--- |
| $P < 0.25 \cdot M_{\text{ref}}$ (підозріло дешево) | `QUARANTINE_LOW_TRUST` | `QUARANTINE_LOW_TRUST` | `QUARANTINE_LOW_TRUST` |
| $\text{discount} \ge 30\%$ | **`VERIFIED_JACKPOT`** (у `valid_candidates` + `jackpots`) | **`HUMAN_REVIEW_DEAL`** (у `valid_candidates` + `human_review_deals`) | `QUARANTINE_LOW_TRUST` |
| $\text{discount} < 30\%$ | **`STANDARD_VALID`** (у `valid_candidates`) | **`STANDARD_VALID`** (у `valid_candidates`) | `QUARANTINE_LOW_TRUST` |

Таким чином, неперевірений продавець Tier 3 **ніколи** не може стати автоматичним переможцем рейтингу, а наднизькі ціни (< 25% ринку, типові для шахрайства або помилок прайсу) автоматично ізолюються в карантин для ручного аудиту.

---

## 7. Багатокритеріальна оптимізація Pareto та TOPSIS (`ParetoTopsisEngine`)

Модуль `src/omni_agent/core/pareto_topsis.py` вирішує задачу багатокритеріального вибору (MCDA) над `audit.valid_candidates` у тривимірному просторі критеріїв:
- `effective_quality_score` — **критерій вигоди (максимізувати)**;
- `channel_score` — **критерій вигоди (максимізувати)**;
- `realistic_landed_uah` — **критерій витрат (мінімізувати)**.

### 7.1. Фронт Парето (`compute_pareto_frontier`)

Для кожного кандидата $i$ виконується попарна перевірка домінування $O(N^2)$: пропозиція $j$ домінує $i$, якщо $Q_j \ge Q_i$, $C_j \ge C_i$, $P_j \le P_i$ та принаймні одна нерівність є строгою. Недоміновані пропозиції отримують `is_pareto = True`, а їхній статус `STANDARD_VALID` підвищується до `PARETO_OPTIMAL` (статуси `VERIFIED_JACKPOT` та `HUMAN_REVIEW_DEAL` при цьому зберігаються).

### 7.2. Векторно-нормалізований TOPSIS (`rank_with_topsis`)

За замовчуванням використовуються ваги `price_weight = 0.35`, `quality_weight = 0.40`, `channel_weight = 0.25` (нормалізуються до суми `1.0`). Кожен вектор критерію нормується $L_2$-нормою і множиться на відповідну вагу:
$$v_{p,i} = w_p \frac{P_i}{\sqrt{\sum_k P_k^2}}, \qquad v_{q,i} = w_q \frac{Q_i}{\sqrt{\sum_k Q_k^2}}, \qquad v_{c,i} = w_c \frac{C_i}{\sqrt{\sum_k C_k^2}}$$

Визначаються ідеальна точка $A^+ = (\min v_p,\ \max v_q,\ \max v_c)$ і антиідеальна $A^- = (\max v_p,\ \min v_q,\ \min v_c)$, після чого обчислюються евклідові відстані $d_i^+$ та $d_i^-$ й індекс відносної близькості:
$$\text{topsis\_score}_i = \frac{d_i^-}{d_i^+ + d_i^-} \in [0,\ 1]$$
Для виродженого випадку одного кандидата використовується пряма формула зваженої оцінки. Сортування виконується за кортежем `(topsis_score DESC, is_pareto DESC, realistic_landed_uah ASC)`.

### 7.3. Top-Chart Quartet та Hard Trade-Off Dilemmas (`build_top_chart_quartet`)

Щоб користувач одразу бачив стратегічні ролі кандидатів, будуються до 4 унікальних hero-слотів без дублювання `offer_id`:
1. **`best_overall_topsis`** — безумовний лідер за `topsis_score`.
2. **`verified_jackpot_or_import`** — найкращий `VERIFIED_JACKPOT` або найвигідніша закордонна пропозиція (`route_country != "UA"`).
3. **`best_buy_today_ua`** — новий локальний український товар із доставкою `≤ 4` днів і пріоритетом `TIER_1_OFFICIAL`.
4. **`smart_open_box_or_review`** — найкраща угода зі статусом `HUMAN_REVIEW_DEAL` або станом `OPEN_BOX / REFURBISHED`.

Окремо алгоритм порівнює всі імпортні та Open-Box/Refurbished пропозиції з найдешевшим новим офіційним UA-офером (`TIER_1_OFFICIAL`, `BRAND_NEW`). Якщо економія становить **`>= 15.0%`**, формується картка **`Hard Trade-Off Dilemma`** із точними значеннями `savings_uah`, `savings_pct`, `extra_wait_days`, `warranty_delta_months` та готовим українським формулюванням вибору.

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
- **Авто-оновлення та вихідні артефакти (`START_LOCAL_HARVEST.bat`)**: Windows-лаунчер автоматично підтягує свіжі `relay_tasks.json` (з Google Drive) та `omni_residential_harvester.py` (з GitHub), виконує збір із `--chrome`, зберігає `output/latest_relay_result.json`, `output/COPY_TO_ANTIGRAVITY.md`, зведений `output/CATALOG_REPORT.html` та потоварні HTML-звіти, після чого автоматично відкриває каталог у браузері.

### 9.2. Виділений воркспейс `local_relay/the_pashyny/`

Окремий підпроєкт для партійної закупівлі командної форми демонструє розширюваність платформи:
- містить власний маніфест `pashyny_tasks.json` (Wave 2: футбольні, бейсбольні, кіберспортивні/поло-джерсі та бавовняні футболки на AliExpress + український бенчмарк на Prom), конфігуратор ростера й розмірів (`roster_and_sizes.json`, `roster_builder.html`) та структуру графічних асетів `assets/` (`crest/`, `3d/`, `print_ready/`);
- задіює в `omni_residential_harvester.py` спеціалізований скорер `_extract_quality_signals()` (витяг тегів `Sorona`, щільності `180–340g/gsm`, `Combed/Heavy`, `Plus/Oversize`, `Custom`, `Choice`, плюс логарифмічний скор продажів `min(35, log10(sold + 1) * 11.5)` і рейтинг до `45` балів);
- обчислює **Reliable-Tier Pareto Front** у `_prepare_catalog_products()`: спочатку фільтрує надійних продавців (`sold >= 30` або `rating >= 4.7` і `sold >= 15`), а потім маркує недоміновані за `(landed_uah ↑, qscore ↓)` позиції для сортування `default_sort: "pareto"`.

### 9.3. Імпорт результатів релею в ядро (`storage/relay_ingest.py`)

Команда `omni-agent ingest-relay <json>` викликає `ingest_relay_bundle()`, яка:
1. Конвертує `RelayTaskBundle → ShoppingTask` (`relay_task_to_shopping_task`), інферує категорію та MPN.
2. Перетворює кожен `RelayOfferInput → NormalizedOffer` (`relay_offer_to_normalized_offer`): виконує `ComplianceManager.verify_price_grounding()`, `ConditionGrader.grade()`, розраховує `LandedCostEngine` (включно з подвійним маршрутом DE для Amazon і комісіями ескроу OLX/Prom).
3. Виконує дедуплікацію як всередині задачі, так і крос-задачно (`seen_global_offer_ids` додає префікс `{task_id}__`, щоб однакові товари з різних задач не конфліктували по `PRIMARY KEY (offer_id)` у SQLite).
4. Передає очищені офери та `manual_links` в `OmniOrchestrator.run_task(injected_offers=...)`.

---

## 10. Оркестрація, LLM-аудит, сховище та синхронізація

### 10.1. Оркестратор (`src/omni_agent/orchestrator.py`)

`OmniOrchestrator` керує повним життєвим циклом задачі у методі `run_task()`:
- **Двохвильовий живий збір (`_harvest_live`)**:
  - *Wave 1 (UA Anchors)* — паралельний `asyncio.gather()` по `Hotline`, `Rozetka`, `Prom`, `OLX` (при `include_used=True` додаються окремі запити з суфіксом `б/в` для OLX і Prom). Зібрані офери збагачують `enriched_task.canonical_mpns` знайденими артикулами й визначають опорну ціну `best_ua_uah`.
  - *Wave 2 (Global, якщо `ua_only=False`)* — паралельний збір по `AliExpress`, `Amazon DE`, `Idealo DE`, `Ceneo PL` уже зі збагаченими MPN і передачею `best_ua_uah` для точного розрахунку `breakeven` у разі антиботу, плюс генерація `SmartDeepLinkGenerator`.
- **Офлайн демо-режим (`_generate_demo_harvest`)**: генерує реалістичні фікстури для моніторів 43" (LG IPS vs Samsung VA + Open Box + OLX + пастки кабелю й битої матриці) або зарядних станцій EcoFlow/Bluetti для перевірки пайплайну без інтернету.
- **Пайплайн обробки**: `StatisticalFunnelEngine.run()` → `ParetoTopsisEngine.compute_pareto_frontier()` → `rank_with_topsis()` → `build_top_chart_quartet()` → `OptionalGeminiReviewer.review_shortlist()` → `SQLiteStore.save_task_results()` → рендер `briefing.md`, `latest_report.html`, `<task_id>_report.html` → опціональні `push_to_gsheets` та `backup_to_drive`.

### 10.2. Опціональний AI-аудитор (`core/gemini_studio_opt.py`)

`OptionalGeminiReviewer` звертається до `gemini-2.5-flash:generateContent` через `httpx` із жорсткими запобіжниками вартості:
- якщо `GEMINI_API_KEY` порожній — повертає миттєвий `_deterministic_local_summary()` (`0` мережевих викликів, `0 грн`);
- перед запитом обчислюється `SHA-256` від `(task_id, prompt_payload)` і перевіряється таблиця `llm_eval_cache` в окремій SQLite-базі `llm_eval_cache.sqlite`;
- лічильник `_task_call_counts` накладає жорсткий ліміт `max_calls_per_task = 5`; при перевищенні або будь-якій HTTP-помилці система без збою повертається до локального детермінованого резюме.

### 10.3. Локальна база даних, алерти та атомарний бекап (`storage/sqlite_store.py`, `drive_backup.py`)

`SQLiteStore` підтримує 6 нормалізованих таблиць у `data/shopping_hub.db`:
1. `tasks` — метадані задач і повний `task_json`.
2. `offers_current` — актуальні ранжовані офери задачі (перезаписуються транзакційно при кожному новому прогоні).
3. `price_history_snapshots` — append-only журнал цін (`offer_id, task_id, channel, realistic_landed_uah, price_raw, currency, recorded_at`) для відстеження динаміки.
4. `funnel_audits` — зведене резюме воронки (`reference_median_uah`, `iqr`, `audit_json`, `top_chart_json`).
5. `manual_check_links` — активні посилання ручної перевірки з `breakeven`.
6. **`human_decisions`** — ізольована таблиця (`offer_id PK, decision, target_price_uah, notes, updated_at`), яка **ніколи не очищується** у `save_task_results()` і автоматично підмішується в `get_task_bundle()` (як у загальний список, так і в слоти `quartet`).

Під час `save_task_results()` порівнюється поточна ціна кожного офера з попереднім значенням (`offers_current` або останній запис `price_history_snapshots`) та `task.target_price_uah`, формуючи три типи алертів: `PRICE_DROP_AND_TARGET_HIT`, `PRICE_DROP_VS_PREVIOUS` і `TARGET_PRICE_REACHED`.

Для надійності `drive_backup.py` виконує **атомарне резервне копіювання**: шукає каталог Google Drive (`OMNI_DRIVE_BACKUP_DIR` або типові шляхи `G:/My Drive/OmniShoppingBackups`), копіює живу БД онлайн-методом `sqlite3.Connection.backup()` у тимчасовий файл `.shopping_hub_backup_<ts>.tmp.db` і виконує атомарний `tmp_path.replace(final_path)`.

### 10.4. Міст Google Sheets (`storage/gsheets_bridge.py` + `google_apps_script/Code.gs`)

`export_master_sheets_payload(bundle)` перетворює бандл задачі у 2D-масиви для трьох вкладок із жорсткою перевіркою `assert len(row) == 22` для `2_Top_Charts_And_Jackpots` (колонки `A:V`). На стороні Google Apps Script функція `setupMasterSpreadsheet()` ініціалізує 4 вкладки (`1_Task_Queue`, `2_Top_Charts_And_Jackpots`, `3_Manual_Check_Links`, `4_Funnel_Audit_And_Quarantine`), а вебхук `doGet / doPost` реалізує:
- `action=pull_pending_tasks` — зчитує рядки зі статусом `PENDING / READY` із `1_Task_Queue`;
- `action=push_harvest_results` — оновлює вкладки `2..4` по `task_id`, причому в `2_Top_Charts_And_Jackpots` індексує існуючі значення колонок **`W:Y` (`Human_Decision`, `Target_Price_UAH`, `Human_Notes`) за `offer_id` (колонка B)** і відновлює їх після перезапису `A:V`.

---

## 11. Шар візуалізації, CLI та когнітивні скіли

Проєкт має **два окремих інтерфейсних контури**, створених під різні сценарії роботи:

1. **Інтерактивний HITL-портал (`ui/dashboard_app.py` + `ui/report_renderer.py`)**:
   - FastAPI-сервер (`omni-agent serve --port 8765`) з ендпоінтами `GET /`, `GET /api/tasks`, `GET /api/tasks/{task_id}`, `POST /api/search`, `POST /api/decisions`.
   - Автономний HTML-звіт (`latest_report.html`), що працює навіть без сервера: відображає Top-Chart Quartet, Hard Trade-Off картки, клієнтські слайдери динамічного перерахунку ваг TOPSIS, бейджі воронки, аудит карантину та кнопки людських рішень (`APPROVE / WATCH / REJECT`).
2. **Детермінований 5-канальний каталог (`reporting/catalog_dashboard.py` + вбудований генератор релею)**:
   - Реалізує жорсткий стандарт скілу **`omni-catalog-report`**: `1 товар = 1 уніфікована розгортувана картка`, суворе розділення 5 каналів (`AliExpress`, `Prom.ua`, `Rozetka`, `Hotline`, `Європа DE`), Топ-10 реальних оферів у наявності на канал, перемикачі `Ціна ↑ / Продажі ↓`, м'яка підсвітка мінімального `Landed Cost` і чесне відображення порожніх каналів.

### CLI-команди (`src/omni_agent/cli.py`)

- `omni-agent search "<query>" [--ua-only] [--include-used] [--category ...] [--budget ...] [--weight-kg ...] [--customs-mode ...] [--demo]`
- `omni-agent run-queue [--tasks-json ...] [--from-gsheets] [--push-gsheets] [--backup-drive]`
- `omni-agent serve [--host 127.0.0.1] [--port 8765]`
- `omni-agent ingest-relay <relay_json> [--ua-only] [--include-used] [--push-gsheets] [--backup-drive]`

### Когнітивний рівень (Antigravity Skills)

Два спеціалізовані скіли задають протокол взаємодії AI-агента з інженерним ядром:
- **`omni-iterative-research`**: при неоднозначних задачах запускає цикл `Аналіз інженерних компромісів → Рекомендація 2–3 точних MPN → Машинне звуження в relay_tasks.json (channel_queries, must_include_any, exclude_terms, min_price_uah, in_stock=true) → Обмеження AliExpress ≤ 4 запитів/прогін → Аудит якості` до моменту відмітки `✅ КУПЛЕНО`.
- **`omni-catalog-report`**: регламентує формат Zero-Hallucination презентації результатів з `relay_result_*.json`, забороняючи змішування товарів, приховування каналів і вигадування цін.

---

## 12. Спадщина `aliexpress-deals-finder` та стратегія тестування

### 12.1. Зв'язок із репозиторієм `aliexpress-deals-finder`

Репозиторій `aliexpress-deals-finder` є раннім попередником системи. Із нього в `omni-shopping-agent` перенесено і розвинено: парсинг SSR `_init_data_` на AliExpress, `TelegramPromoScraper` для `t.me/s/`, концепцію EU-арбітражу з тарифами форвардерів (FR/NL/ES/IT/GB/US/PL/DE) та моніторинг падіння цін у SQLite. Водночас у `aliexpress-deals-finder` залишилися компоненти, які ще не інтегровані в `omni-shopping-agent`:
- підключаємі провайдери `RapidAPIProvider` (`providers/rapidapi.py`) та `OfficialAliExpressProvider` (`providers/official.py` під офіційний Affiliate API);
- модуль готових пресетів обладнання (`presets.py`) та експортер у CSV/JSON (`exporter.py`).

### 12.2. Покриття тестами

Якість кодової бази контролюється трирівневим набором офлайн-тестів (без живих мережевих запитів):
- **`omni-shopping-agent/tests/` — 69 тестів у 8 спринтах**:
  - `test_sprint1_core_and_landed.py` — моделі, `LandedCostEngine`, `breakeven`, `ConditionGrader`, `Normalizer`, `ComplianceManager`;
  - `test_sprint2_and_3_connectors.py` — парсери всіх UA/EU/AliExpress конекторів, fail-closed антибот, `TelegramPromoScraper`, `SmartDeepLinkGenerator`;
  - `test_sprint4_funnel_pareto_topsis.py` — 3-етапна воронка, захист преміуму, Парето-фронт, TOPSIS, Quartet, Hard Trade-Offs, `OptionalGeminiReviewer`;
  - `test_sprint5_e2e_and_portal.py` — наскрізний `OmniOrchestrator`, `SQLiteStore`, алерти, збереження `human_decisions`, `GoogleSheetsBridge`, `drive_backup`, FastAPI HITL Portal;
  - `test_sprint6_url_geo_and_ai_pc.py` — прямі URL, 2-етапна гідратація Rozetka, геофільтр OLX Київ/Житомир, скоринг `ai_mini_pc` Unified Memory;
  - `test_sprint7_residential_relay.py` — резидентний релей та `ingest_relay_bundle`;
  - `test_sprint8_welcome_saved_and_kits.py` — AliExpress Welcome Deal un-masking, парсер `saved_pages/`, kit-aware фільтр аксесуарів і grounding.
- **`local_relay/omni_residential_harvester.py --self-test`** — вбудована автономна перевірка парсерів OLX, Rozetka, Prom, Hotline, AliExpress (Welcome Deal + `x5sec` fail-closed) і генерації Markdown без `pytest`.
- **`aliexpress-deals-finder/tests/` — 13 тестів** (фільтри, монітор, REST API, пресети, Telegram promos, EU arbitrage).

Детальний аудит архітектурних слабких місць і план оптимізації наведено у [`04_WEAKNESSES_AND_TOP10_IMPROVEMENTS.md`](04_WEAKNESSES_AND_TOP10_IMPROVEMENTS.md).
