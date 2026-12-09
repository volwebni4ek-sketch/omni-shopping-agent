# Omni Shopping Agent — Концепція, архітектурні принципи та робоча модель (Рівень 2)

> Трикратне розширення стратегічного плану [`01_VISION_AND_STRATEGY.md`](01_VISION_AND_STRATEGY.md). Актуально для версії **`v2.1` (Sprint 19–22)**. Розкриває ринкову проблему, Big 4 Reliability Ladder, декларативні тири, 3-рівневу модель даних, Dual-Panel Jury + Vision Gate, Blackout-Aware Power Manager, прозору телеметрію, підготовку до Mac Mini 24/7 та Legacy Freeze.
> Практичний гайд із налаштування Chrome Hub, резервних каналів і стандартів Telegram UX див. у [`05_RADAR_SNIPER_AND_CHROME_HUB.md`](05_RADAR_SNIPER_AND_CHROME_HUB.md).

---

## 1. Проблема, яку вирішує проєкт

Покупець в Україні працює з фрагментованим і викривленим ринком: один товар одночасно продається на **Rozetka**, **Prom.ua**, **Hotline**, вторинному ринку **OLX**, у магазинах ЄС (**Amazon.de**, **Idealo.de**, **Ceneo.pl**) та на **AliExpress**. Пряме порівняння вітринних цін не працює через шість бар'єрів:

1. **Ілюзія вітринної ціни.** Ціна у валюті не відображає реальний картковий курс продажу банку (Monobank `rateSell`), тариф форвардера (`NP Shopping / Meest`), митний ліміт `150 EUR` (понад який стягується 10% мита + 20% ПДВ), брокерський збір та можливість відняти європейський VAT (`-19%` у Німеччині).
2. **Шум, підміна SKU та фрод-пастки.** Видача підмішує кабелі, чохли без слова `case`, биті матриці, версії без АКБ (`Solo / Ohne Akku`), прилади на `110V`, фейкові вітальні знижки AliExpress (`Welcome Deal`), мульти-SKU пастки, SEO-спам і занадто дешевий демпінг неперевірених магазинів (`shop123456`).
3. **Домінування дешевого сміття у пошуку за ціною.** Сортування лише за мінімальною ціною виштовхує нагору ноунейм-товари класу C/D замість перевірених моделей класу S/A (наприклад, скло без олеофобки замість Spigen/FLOLAB або важку офісну мишку замість Zaopin Z2 Mini).
4. **Антибот-обмеження та локалізація цін.** Великі майданчики блокують хмарні IP і показують анонімним ботам завищені або неточні ціни без урахування регіону/валюти (`UAH` vs `USD`) акаунту.
5. **Блекаути та обмежений ресурс ноутбука (16 GB RAM).** Домашній ПК із Telegram-демоном та локальною Ollama (`gemma4:e2b` + `gemma4:e4b`) під час відключень світла швидко розряджає батарею або йде у swap при одночасному завантаженні обох моделей.
6. **Сліпі зони в пайплайні та втрата контексту покупок.** Без покрокової телеметрії фільтрів складно зрозуміти, на якому саме етапі відсіялись офери конкретного каналу, а без синхронізації замовлень куплені товари залишаються в активному моніторингу.

---

## 2. Двофазна архітектура (Wide Market Radar → Sniper Deep Dive) та 3-рівнева модель

### 2.1. Трирівнева ієрархія сутностей
- **Рівень 1 — Завдання (`ShoppingTask` / `task_id`):** закупівельний намір, цільові моделі (`canonical_mpns`), прив'язаний пристрій (`target_device_id` із `my_devices.json`), бюджет, вага, допустимі стани й виключення (`exclude_keywords`).
- **Рівень 2 — Конкретний товар (`CanonicalProduct` / `canonical_id`):** унікальна модель (наприклад, `Zaopin Z2 Mini` або `Spigen Glas.tR EZ Fit`), яка об'єднує всі згадки на різних маркетплейсах, має еталонне фото (`primary_image_url`), ціновий діапазон і зв'язки з аналогами (`similar_products`).
- **Рівень 3 — Конкретна пропозиція (`NormalizedOffer` / `offer_id`):** конкретний лот у магазині з повною вартістю `realistic_landed_uah`, ризик-скоригованою ціною `ralc_uah`, експертним рангом `S/A/B/C/D`, вердиктом Vision та історією змін ціни.

### 2.2. Двофазний контур закупівель
1. **Phase 1 — Wide Market Radar (`core/market_radar.py`):**
   - **Мета:** за 15–40 секунд зрозуміти ландшафт ринку, знайти реальні моделі та відсіяти явний шум без витрати ресурсів на важкий AI.
   - **Механізм:** кнопка `⚡ Швидка розвідка` (`fast_scout=True`, 1 сторінка на канал, `skip_local_ai=True`) + fail-open веб-контекст **DuckDuckGo HTML** (`fetch_web_market_context`, ніколи не обходить капчі) + `omni-iterative-research` та опціональний резерв (`Apify` / `OptionalGeminiReviewer`).
   - **Ціно-незалежний експертний рейтинг (`core/expert_ranker.py` + `build_market_radar_tiers`):** очищає SEO-спам у назвах (`clean_model_display_name`), оцінює моделі за якістю (`0..100` → рівні **`S / A / B / C / D`**) із урахуванням веб-консенсусу відгуків (`±2` бали) і формує чисті картки моделей.
2. **HITL-півот (Вибір користувача):**
   - Користувач у Telegram переглядає згруповані моделі (видимі S/A/B картки в `<blockquote>` + згорнутий `<blockquote expandable>` для C/D), перемикає режими сортування (`🏆 Експерт`, `⚖️ RALC`, `🛡️ Безпечні`, `💸 Мін. ціна`), запускає **`🎯 Снайпер`** (`build_sniper_task`), уточнює вимоги через `✏️ Переформувати` (`remote/task_refiner.py`) або сканує окремий канал (`🔎 Rozetka`, `🔎 Prom`, `🔎 Ali`, `🔎 AmzDE`, `🔎 Hotline`, `🔎 OLX`, `🔎 Idealo`).
3. **Phase 2 — Sniper Deep Dive (Прицільна глибока перевірка):**
   - **Мета:** знайти максимально безпечний та вигідний лот лише для обраних моделей і каналів (`harvest_phase="sniper_deep"`).
   - **Механізм:** кнопка `🔬 Глибока (AI)` або `🎯 Снайпер` запускає багатосторінковий збір (`1..5` сторінок за бюджетом у `research_scheduler.py`), залучає **Logged-in Omni Chrome Hub** (`OPEN_OMNI_CHROME.bat` + `--chrome-profile data/chrome_profile`), пропускає дані через **Dual-Panel Jury** та **100% Vision Refill Gate**, і виводить перевірених фіналістів.

---

## 3. Шість узгоджених шарів екосистеми

1. **Спільне pure-stdlib ядро (`omni_agent/pure/` + `config/rates.json`):** синхронізує математику `LandedCost` та живі карткові курси Monobank (`NBU` fallback) між бекендом і резидентним збирачем.
2. **Аналітичний, векторний та AI-контур (`omni_agent/core/`):**
   - *Детермінований фільтр і воронка:* `matches_positive_category_guard` (захист категорій на кшталт `screen_protector` від безіменних чохлів), `LandedCostEngine`, `DomainSpecScorer`, `expert_ranker.py`, `market_radar.py`, суб-кластеризований `StatisticalFunnelEngine`, двопросторова векторизація (`text + spec`) і 4D `Pareto / TOPSIS`.
   - *Panel A — Relevance Jury (`jury_verifier.py`):* 5 журі (`DeviceConflictJuror`, `PriceAnomalyJuror`, `VectorGeometryJuror`, `LexicalAttributeJuror`, `JevDecisionJuror` через Ollama `gemma4:e2b` або Strands Decider) із режимом `GREY_ZONE` та детермінованим `short_circuit_veto`.
   - *Panel B — Fraud & Risk Jury + RALC (`risk_jury.py`):* 5 журі (`SellerReputationJuror`, `BaitSwitchPriceJuror`, `TitleSpamJuror`, `LogisticsCustomsRiskJuror`, `RiskJevJuror` через `gemma4:e2b`), кеш у SQLite (`offer_risk_verdicts`, TTL 7 днів) і розрахунок `RALC = landed_uah × (1 + k × risk_score)` (`k = 0.45`).
   - *100% Vision Refill Gate (`vision_judge.py`):* оцінює Топ-N лідерів за `RALC` мультимодальною `gemma4:e4b` (попередньо вивантажуючи `gemma4:e2b` із RAM), відсіює візуальні пастки (`camera_lens_only`, `privacy_filter`, `110V`, `parts_only`) і добирає наступних кандидатів, доки не заповнить усі слоти.
3. **Blackout-Aware Power Manager (`core/power_manager.py`) та планувальник хвиль (`core/research_scheduler.py`):**
   - Керує режимами `AC_FULL`, `BATTERY_ECO`, `RECHARGING_LOCKED`, `PAUSED_LOW_BAT` із гістерезисом **`40% → 100%`** (`OMNI_BATTERY_CUTOFF_PCT=40`, `OMNI_BATTERY_RESUME_PCT=100`).
   - При переході в паузу примусово вивантажує моделі Ollama (`keep_alive=0`); у `BATTERY_ECO` обмежує потоки (`3`), вимикає Vision (`OMNI_ECO_VISION_SLOTS=0`), знижує батчі (`Panel A ≤ 12`, `Panel B ≤ 10`), вимикає фоновий марафон і тримає `harvest_pages=1`.
   - Бюджетний планувальник ділить задачі на `S_QUICK` (< 1 500 ₴), `M_STANDARD` (1 500–8 000 ₴) та `L_MARATHON` (> 8 000 ₴).
4. **Резидентний релей та Chrome Hub (`local_relay/` + `core/chrome_hub.py`):** `omni_residential_harvester.py` працює з домашнього IP без зовнішніх залежностей, `OPEN_OMNI_CHROME.bat` готує залогінений профіль `data/chrome_profile`, `inspect_chrome_profile()` контролює lock-файли (`SingletonLock`) і cookies для `/diag`, плюс підтримуються `saved_pages/` (`--parse-saved`), `Apify` backup і воркспейси (`the_pashyny`).
5. **Віддалений Telegram-пульт і синхронізація (`remote/` + `connectors/aliexpress_orders_sync.py`):**
   - Pull-демон `telegram_bot_daemon.py` із живим оновленням прогресу в одному повідомленні (`⏳ [1/4]` → `✅ Готово`), картками `<blockquote>` / `<blockquote expandable>`, індикатором `⚠️ ціна «від»` та модулем діагностики `remote/funnel_diagnostics.py` (`📡 Воронка`, кнопка `👀 Відсіяне`, кнопка `📥 Імпорт HTML`).
   - Смарт-компілятор задач `task_refiner.py` + підтримка декларативних полів `expert_tiers`, `tier_summary_uk` і `must_include_any` у `relay_tasks.json`.
   - Локальна синхронізація покупок AliExpress (`/sync_orders`) з авто-архівацією задач у `archived_tasks.json`.
6. **Шар збереження, телеметрії та заморожений Legacy-шар (`storage/`, `core/pipeline_telemetry.py`, `reporting/`):**
   - SQLite WAL (`shopping_hub.db` з таблицями оферів, векторів, кешів журі, Vision та стану живлення).
   - `data/logs/pipeline_runs.jsonl` (покрокова статистика воронки по 9 етапах для кожного каналу) + безпечний `/report` у гілку `inbox/laptop` (`remote/inbox_sync.py`).
   - **Legacy Freeze (`v2.1`):** Web HITL Portal (`ui/dashboard_app.py`), Google Sheets міст (`storage/gsheets_bridge.py`, `W:Y`), `CATALOG_REPORT.html` (`reporting/catalog_dashboard.py`, тепер opt-in через `OMNI_SEND_CATALOG_HTML=1`) та `aliexpress-deals-finder` переведено в режим замороженої зворотної сумісності.

---

## 4. Сім фундаментальних принципів

### Принцип 1. Нуль галюцинацій, `Price Grounding` та Big 4 Reliability Ladder
Кожна ціна звіряється з сирим фрагментом сторінки (`UAH / грн. / ₴`, `USD`, `EUR`), а канали Big 4 (`AliExpress`, `Prom.ua`, `Hotline`, `OLX`) використовують чітку драбину фолбеків: `Prom`/`OLX` (`HTTP → Chrome DOM → JSON-LD`), `Hotline` (`Chrome SPA 8s → retry 14s → HTTP fallback → SPA_UNHYDRATED_EMPTY`), `AliExpress` (`Chrome Hub / HTTP → Apify fallback`, із явним попередженням `CHROME_PROFILE_LOCKED` при відкритому вікні Chrome та міткою `⚠️ ціна «від»` для неверифікованих SKU).

### Принцип 2. Чесна економіка «під ключ» + `RALC`
Єдиний `rates.json` + живі курси Monobank дають ідентичний розрахунок у ядрі та релеї (подвійний маршрут DE `-19% VAT` vs форвардер, `energy_exempt`, `optimize_parcel_split`), а Panel B додає `RALC` як справедливий штраф за ризик продавця чи логістики.

### Принцип 3. Fail-Closed комплаєнс та локальна приватність
Жодного обходу CAPTCHA/WAF/`x5sec`: при перешкоді парсер або `/sync_orders` зупиняється (`MANUAL_CHECK_LINK` / `WAITING_HUMAN`), передаючи керування людині (плюс швидкий імпорт `saved_pages/` прямо через кнопку `📥 Імпорт HTML` у Telegram). Локальний профіль Chrome (`data/chrome_profile`) зберігається тільки на ПК користувача; авто-оновлення релею перевіряється по `SHA-256`.

### Принцип 4. Декларативний захист від шуму (Guards → Funnel → Panel A/B → Vision)
Позитивні категорійні гарди (`tonometer`, `wifi_router`, `wifi_mesh`, `screen_protector`, `gaming_mouse`, `laser_level`, `midi_synth`), токенний фільтр `must_include_any`, жорсткі анти-аксесуарні виключення (`манжет`, `кронштейн`, `repeater`) та декларативні `expert_tiers` (збережені через `spec_scorer.py`) захищають видачу ще до запуску AI.

### Принцип 5. Людина в контурі (`Human-in-the-Loop`)
Агент не здійснює оплату автоматично. Робочий цикл **«Чат з агентом (налаштування паспорта задачі) → Telegram-пульт (Оновити → Топ → Купив)»** дає людині повний контроль над покупкою та фіксацією в `purchase_log.json` / `archived_tasks.json`.

### Принцип 6. Швидке детерміноване ядро, енергосвідомість та шлях на 24/7 Mac Mini
Пайплайн може працювати повністю без блокуючого локального AI (`OMNI_SKIP_LOCAL_AI=1` або `⚡ Швидка`); на Windows-ноутбуці `BlackoutPowerManager` береже батарею (`40% → 100%`). Крос-платформена підтримка macOS Chrome/Edge шляхів закладає базу для міграції на цілодобовий енергоефективний **Apple Mac Mini**.

### Принцип 7. Спостережуваність і гібридна автономність за 0 ₴
Кожен прогін записує 9-етапний слід у `pipeline_runs.jsonl`, виводить рядок `📡 Воронка` прямо на картці в Telegram та розкриває деталі по кнопці `👀 Відсіяне` й `/report`. Базове ядро, харвестер, SQLite WAL та Telegram-пульт працюють за 0 ₴; `Gemini` та `Apify` (строго fallback) є опціональними.

---

## 5. Операційний контур (`v2.1`)

1. **Підготовка паспорта задачі (Чат-Агент або `/add`):** узгодження моделей `expert_tiers`, `must_include_any`, `min_price_uah` і каналів у `local_relay/relay_tasks.json` + `/update` у Telegram.
2. **Оновлення та збір (Big 4 + ЄС):** натискання `⚡ Швидка` або `🔬 Глибока` запускає резидентний харвестер із домашнього IP + `data/chrome_profile` (із прозорою діагностикою блокувань).
3. **Аналітичний конвеєр (`relay_ingest.py`):**
   `Raw Offers → Category/Must-Include/Device/Excludes/Budget Guards → Declarative Expert Tiers → [Optional Panel A + AliExpress SKU Resolver] → Panel B (Fraud Jury + RALC) → [Optional Gemma 4 Vision] → StatisticalFunnel + 4D TOPSIS → SQLite WAL + pipeline_runs.jsonl`.
4. **Рішення та закриття покупки:** Telegram показує чисту картку з `📡 Воронка`, `👀 Відсіяне` та `📥 Імпорт HTML`; після оплати `/sync_orders` або `✅ Купив` фіксує лот у `purchase_log.json` і архівує задачу.

Детальна інженерна реалізація базових модулів описана у [`03_TECHNICAL_IMPLEMENTATION_GUIDE.md`](03_TECHNICAL_IMPLEMENTATION_GUIDE.md), а практична інструкція щодо Phase 1/2, Chrome Hub, резервних каналів та Telegram-карток — у [`05_RADAR_SNIPER_AND_CHROME_HUB.md`](05_RADAR_SNIPER_AND_CHROME_HUB.md).
