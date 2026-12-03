# Omni Shopping Agent — Phase 1 Radar, Phase 2 Sniper, Chrome Hub та аудит резервних каналів

> Практичний довідник архітектури **Sprint 13–16**: як працює двофазний пошук **Wide Market Radar → Sniper Deep Dive** (`core/market_radar.py`), як налаштувати й безпечно експлуатувати **Logged-in Omni Chrome Hub** (`OPEN_OMNI_CHROME.bat`, `data/chrome_profile`, `core/chrome_hub.py`), повний **інвентар та аудит усіх резервних/дискавері-каналів** у репозиторії та **стандарти Telegram Blockquote Card UX**.

---

## 1. Двофазний контур: Phase 1 Wide Market Radar → Phase 2 Sniper Deep Dive

Замість того щоб одразу витрачати час і локальний GPU/батарею на 50 випадкових лотів, система ділить закупівлю на два чіткі етапи з контрольною точкою людини (**HITL**):

| Параметр | Phase 1: Wide Market Radar (`⚡ Швидка розвідка`) | Phase 2: Sniper Deep Dive (`🔬 Глибока (AI)` / `🎯 Снайпер`) |
| :--- | :--- | :--- |
| **Мета** | Зрозуміти реальні моделі на ринку, їхню якість і діапазон цін | Знайти найнадійніший і найдешевший «під ключ» лот обраної моделі |
| **Глибина збору** | `1` широкий запит на канал (`pages=1`, `fast_scout=True`) | `1–5` сторінок (`OMNI_HARVEST_PAGES` / `ResearchTier`), звужені `channel_queries` (`build_sniper_task`) |
| **Допоміжні джерела** | DuckDuckGo HTML контекст (`fetch_web_market_context`), `omni-iterative-research`, опціонально Apify / EU-радари / Gemini | Logged-in Chrome Hub (`data/chrome_profile`), `saved_pages/` fallback, промо-купони |
| **Оцінка якості** | Ціно-незалежний **Expert Ranker (`S / A / B / C / D`)** (`core/expert_ranker.py` + `build_market_radar_tiers`) | **Dual-Panel Jury** (Panel A + Panel B + `RALC`) + **Gemma 4 Vision** (`gemma4:e4b`) |
| **AI-навантаження** | Мінімальне (`skip_local_ai=True`, 0 викликів Ollama) | Повний контур (`gemma4:e2b` → unload → `gemma4:e4b`), керований `BlackoutPowerManager` |
| **Дія користувача** | Обрати цільові моделі й канали через `🎯 Снайпер` або сортування `🏆 Експерт` | Обрати точковий канал (`🔎 Ali` / `🔎 Prom`) або зафіксувати покупку (`✅ Купив` / `/sync_orders`) |

---

## 2. Logged-in Omni Chrome Hub (`OPEN_OMNI_CHROME.bat` + `data/chrome_profile`)

Анонімний HTTP-парсинг AliExpress часто отримує урізані `Welcome Deal`-ціни для нових акаунтів або жорстку перевірку `x5sec`. Локальний **Omni Chrome Hub** вирішує це без передачі cookies у хмару.

### 2.1. Конфігурація, запуск та діагностика
- **Каталог профілю:** `data/chrome_profile` (налаштовується змінною `OMNI_CHROME_PROFILE_DIR=data/chrome_profile` у `.env`; каталог `data/` додано у `.gitignore`, тому cookies ніколи не потрапляють у Git).
- **Перший логін (1 клік на Windows):**
  1. Запустіть `local_relay/OPEN_OMNI_CHROME.bat` — скрипт створить `data\chrome_profile` (якщо ще не існує) і відкриє звичайне вікно Chrome одразу на `AliExpress`, `Rozetka`, `Prom.ua`, `Amazon DE`, `OLX` та `Hotline`.
  2. Увійдіть у потрібні акаунти (передусім **AliExpress** і за бажанням **OLX**), виставте країну доставки **Ukraine** і потрібну валюту.
  3. **Обов'язково повністю закрийте це вікно Chrome** після завершення входу.
- **Перевірка готовності у Telegram (`/diag`):** `core/chrome_hub.py` (`inspect_chrome_profile`) перевіряє наявність бази cookies (`Default/Network/Cookies`) та lock-файлів, **ніколи не читаючи самі cookies**, і показує статус:
  - `🟢 Профіль активний (готовий)`
  - `⚠️ Профіль відкрито у вікні Chrome — закрий вікно перед скануванням`
  - `🟡 Профіль створено, але cookies ще немає`
  - `⚪ Профіль ще не створено (запусти OPEN_OMNI_CHROME.bat)`

### 2.2. Lock Hygiene (гігієна блокувань профілю)
Chrome створює системні маркери блокування (`SingletonLock`, `SingletonSocket`, `SingletonCookie`, `lockfile`) у `user-data-dir`. Якщо вікно Chrome Hub залишити відкритим, фоновий `--headless=new --dump-dom` або Playwright `launch_persistent_context` не зможуть отримати доступ до того самого профілю.
- **Правило 1:** перед запуском `START_TELEGRAM_DAEMON.bat`, `START_LOCAL_HARVEST.bat` або `/sync_orders` завжди закривайте вікно `OPEN_OMNI_CHROME.bat`.
- **Правило 2:** усередині `omni_residential_harvester.py` доступ до профілю серіалізовано через `_CHROME_PROFILE_LOCK` (`threading.Lock()`), щоб паралельні воркери каналів не конфліктували.
- **Правило 3 (захист сесії AliExpress):** коли активний `--chrome-profile`, `harvest_aliexpress` автоматично переходить у щадний режим: **суворо 1 сторінка** (`ali_pages = 1`, 40–60 товарів) із випадковою затримкою **12–20 секунд** (`OMNI_ALI_SLOW_DELAY_MIN=12`, `OMNI_ALI_SLOW_DELAY_MAX=20`). При появі `x5sec` або капчі скрипт негайно зупиняється без обходу та формує клікабельний `MANUAL_CHECK_LINK`.

### 2.3. Currency Handling (обробка UAH / USD / EUR)
Залогінений український акаунт AliExpress часто віддає вітринні ціни у гривні (`2 150,40 грн.`, `₴1,980`, `UAH 1,980.00`), тоді як анонімний HTTP — у `USD`.
- `parse_aliexpress_html()` у `local_relay/omni_residential_harvester.py` розпізнає префіксні та постфіксні формати **`UAH / ₴ / грн.`**, **`USD / $ / US $`** та **`EUR / €`**, виставляє точний `currency` для кожної картки та очищує назву товару перед ціною, не чіпаючи цифри моделей (наприклад, `8K 4K` або `PAW3395`).
- `aliexpress_orders_sync.py` аналогічно парсить валюти замовлень (`USD`, `EUR`, `UAH`), щоб у `purchase_log.json` потрапляла точна фактична сума оплати.
- Для стабільного порівняння без «вітальних» цін рекомендується тримати в профілі залогінену сесію з регіоном **Ukraine**, а конвертацію у гривні довірити `LandedCostEngine` (картковий курс Monobank).

---

## 3. Інвентар та аудит резервних і Market-Discovery каналів

Нижче наведено реальний стан усіх допоміжних і припаркованих модулів у репозиторії та їхню точну роль у двофазній архітектурі.

| Канал / Модуль | Де знаходиться в репо | Поточний статус (аудит) | Роль у Phase 1 Radar vs Phase 2 Sniper |
| :--- | :--- | :--- | :--- |
| **Apify (`APIFY_TOKEN`)** | `local_relay/omni_residential_harvester.py` (`_harvest_aliexpress_via_apify`, `check_apify_balance`); заглушка в `src/omni_agent/connectors/aliexpress.py` | **Працює в релеї, недороблено в ядрі.** У харвестері є контроль балансу (`< $0.10` вимикає Apify), але він викликається *до* локального HTTP/Chrome, витрачаючи кредит замість фолбеку. У `connectors/aliexpress.py` перевірка `APIFY_TOKEN` є, але HTTP-виклику немає. | **Phase 1 Radar Backup:** швидкий збір моделей і ринкових цін AliExpress, коли домашній IP / Chrome ловить rate-limit або `x5sec`. |
| **DuckDuckGo Web Context Enrichment** | `src/omni_agent/core/market_radar.py` (`fetch_web_market_context`, `_parse_ddg_snippets`, `_evaluate_web_consensus`) + `omni-iterative-research` | **Реалізовано у Sprint 16 (fail-open).** Запитує `https://html.duckduckgo.com/html/` без API-ключів, миттєво повертає `[]` при капчі/challenge, дає `±2` бали до `expert_score` у `build_market_radar_tiers()`. | **Phase 1 Radar:** формування консенсусу відгуків (Reddit, огляди, QC-проблеми) для `S/A/B/C/D` тирів до запуску Phase 2. |
| **Optional Gemini Studio Reviewer** | `src/omni_agent/core/gemini_studio_opt.py` (`gemini-2.5-flash`), `src/omni_agent/remote/task_refiner.py` (`gemini-2.0-flash`), `core/vectorizer.py` (`text-embedding-004`) | **Готово, але частково припарковано.** `OptionalGeminiReviewer` має SQLite-кеш (48 год) і ліміт 5 викликів/задачу (0 ₴ без `GEMINI_API_KEY`). У `task_refiner.py` працює після Ollama; `use_api=True` в `orchestrator.py` вимкнено. | **Phase 1–2 Підсилювач:** компіляція точних MPN/виключень (коли Ollama офлайн) + короткий аудит шортлиста та крос-мовний `text-embedding-004`. |
| **Local `saved_pages/` HTML Importer** | `local_relay/omni_residential_harvester.py` (`parse_saved_pages_dir`, `--parse-saved`), `local_relay/saved_pages/PUT_SAVED_HTML_HERE.txt` | **Повністю робочий.** Автоматично визначає й парсить **8 каналів** (`olx`, `aliexpress`, `prom`, `hotline`, `amazon_de`, `idealo_de`, `ceneo_pl`, `rozetka`) навіть під час звичайного запуску, якщо в теці є `.html/.htm`. Не винесено в окрему кнопку `.bat` / Telegram. | **Phase 2 Sniper (Zero-Block Backup):** ручний `Ctrl+S` із залогіненого браузера гарантовано пробиває будь-який Cloudflare / DataDome / `x5sec` без обходу захисту. |
| **EU Price Radars (`Idealo.de`, `Ceneo.pl`)** | `src/omni_agent/connectors/idealo_de.py`, `ceneo_pl.py`, `omni_residential_harvester.py` (`harvest_idealo_de`, `harvest_ceneo_pl`) | **Інтегровано в оркестратор і харвестер, частково припарковано в UI.** Обидва конектори працюють, але у `task_refiner.py` не входять у дефолтні канали, а в `telegram_bot_daemon.py` (`short_ch_labels` / `CHANNEL_LABELS`) додано лише `idealo_de`, без `ceneo_pl`. | **Phase 1 Radar (EU-бенчмарк):** перевірка реальних європейських цін DE/PL, виявлення моделей і підготовка маршруту `-19% VAT` / Meest / NP Shopping. |
| **Telegram Promo Scraper** | `src/omni_agent/connectors/telegram_promos.py` (`TelegramPromoScraper`), підключений у `src/omni_agent/orchestrator.py` | **Припарковано через env і відсутнє в релеї.** Читає публічні `t.me/s/<channel>` без API-ключа (купони `$X off $Y`, промокоди), але вимагає змінної `OMNI_TELEGRAM_PROMO_CHANNELS` (якої немає у `.env.example`) і не викликається в `local_relay/`. | **Phase 2 Sniper (Price-Drop / Купони):** автоматичне врахування актуальних купонів AliExpress і сигналів розпродажів перед фінальною покупкою. |
| **Local AliExpress Order Sync** | `src/omni_agent/connectors/aliexpress_orders_sync.py` (`/sync_orders` у `telegram_bot_daemon.py`) | **Працює (Sprint 15A).** Потребує локального `playwright` (поки ставиться вручну) та залогіненого `data/chrome_profile`. Автоматично доповнює `purchase_log.json` і переносить куплені задачі в `archived_tasks.json`. | **Post-Phase 2 Loop Closure:** прибирає вже куплені товари з «Мої товари», накопичує базу фактичних цін і формує `Preference Vector`. |

### Практичні правила застосування резервів
1. **Не спалюйте Apify дарма:** тримайте `APIFY_TOKEN` як страховку для Phase 1 Radar (широкий пошук по AliExpress, коли домашній IP ловить капчу); контролюйте поріг `$0.10` у логах харвестера.
2. **Використовуйте `saved_pages/` при жорсткому антиботі:** відкрийте потрібний пошук у Chrome Hub → `Ctrl+S` → збережіть у `local_relay/saved_pages/` → запустіть `python local_relay/omni_residential_harvester.py --parse-saved` (або звичайний харвест).
3. **Підключайте EU-радари точково:** для електроніки й комплектуючих явно додавайте `idealo_de` та `ceneo_pl` у список `channels` задачі, щоб бачити європейську медіану до замовлення в Україні чи Китаї.
4. **Синхронізуйте покупки після замовлення:** після оплати на AliExpress запускайте `/sync_orders` у Telegram-боті (при закритому вікні `OPEN_OMNI_CHROME.bat`), щоб бот переніс задачу в `archived_tasks.json`.

---

## 4. Стандарти Telegram UI / UX (Blockquote Card UX + Live Progress)

Інтерфейс Telegram (`src/omni_agent/remote/telegram_bot_daemon.py`) спроєктовано під швидке читання з екрана смартфона однією рукою (**F-патерн сканування**):

### 4.1. Правило 3-рядкової картки (`3-Line Card Rule`)
Кожна пропозиція або модель подається у **3 компактні рядки всередині `<blockquote>`**, відділені порожнім рядком (`\n\n`) для візуального «повітря»:
1. **Рядок 1 (Якір і дія):** Медаль/номер + жирний підкреслений клікабельний заголовок (`🥇 <b><u><a href="...">Назва товару</a></u></b>`).
2. **Рядок 2 (Економіка та перевірка):** Повна ціна «під ключ» ліворуч (`💰 <code>2 150 ₴</code>`), бейдж знижки (`🔥<b>-18%</b>`), експертний клас (`🏆 S-клас <code>92/100</code>`), канал, доставка/мито, профіль ризику/`RALC` та статус Vision (`👁️✅ 91%`).
3. **Рядок 3 (Інженерний вердикт):** Коротка підказка курсивом (`<i>💡 Еталон якості: рамка авто-поклейки EZ Fit, топова олеофобка</i>`).

### 4.2. Семантика HTML-тегів Telegram
- **`<blockquote>`:** картки Топ-оферів та моделей `S / A / B` класу в огляді, щоб кожен кандидат мав чітку візуальну рамку без зливання тексту.
- **`<blockquote expandable>`:** другорядні списки (`📦 C/D-клас та інші моделі`), розширені технічні або митні деталі, щоб головний екран залишався чистим і поміщався на одному екрані смартфона.
- **`<code>`:** ціни (`<code>2 150 ₴</code>`), медіани, експертні бали (`<code>92/100</code>`), MPN, `task_id`, `order_id` та команди (`/power`, `/diag`, `/sync_orders`) — легко зчитуються і копіюються одним тапом.

### 4.3. Живий прогрес в одному повідомленні (Single-Message Live Progress)
Щоб не засмічувати чат серією службових сповіщень, `_run_harvest_background()` створює **одне** статус-повідомлення (`send_status_message`) і оновлює його через `edit_message_text`:
1. `⏳ [1/4] Збираю пропозиції на магазинах (стор.: 2)…`
2. `📦 [2/4] Харвест завершено (зібрано N проп.). Запускаю фільтри й аналіз…`
3. `🧠 [2/4] Панель A (релевантність): перевіряю N пропозицій…`
4. `🛡️ [3/4] Панель B (антифрод + RALC, з Risk-Jev): N пропозицій…`
5. `👁️ [4/4] Gemma 4 Vision перевіряє фото й характеристики Топ-10…`
6. `✅ Готово за Xs! Відібрано M пропозицій.` → одразу після цього надсилається чиста картка моделі/чарту з фото та inline-кнопками (`🎯 Снайпер`, режими сортування, вибір каналу).
