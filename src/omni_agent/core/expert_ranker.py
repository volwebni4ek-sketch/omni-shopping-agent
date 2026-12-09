from __future__ import annotations

import re
from typing import Any


# (regex_pattern, display_brand, base_score, short_uk_verdict)
_SCREEN_PROTECTOR_BRANDS: tuple[tuple[re.Pattern[str], str, float, str], ...] = (
    (re.compile(r"\bflolab\b", re.I), "FLOLAB", 95.0, "Еталон преміуму: топ AR-антиблік, олеофобка, сканер без затримок"),
    (re.compile(r"\bwhitestone\b", re.I), "Whitestone Dome", 94.0, "Преміум UV/клейове скло: ідеальна прозорість і робота ультразвуку"),
    (re.compile(r"\bspigen\b", re.I), "Spigen", 92.0, "Еталон якості: рамка авто-поклейки EZ Fit, топова олеофобка"),
    (re.compile(r"\btorras\b", re.I), "TORRAS", 92.0, "Преміум-клас: міцне загартоване скло, точна рамка, чудова олеофобка"),
    (re.compile(r"\bzagg\b", re.I), "ZAGG", 91.0, "Флагманський бренд США: висока ударостійкість, преміум-покриття"),
    (re.compile(r"\bbelkin\b", re.I), "Belkin", 90.0, "Офіційний партнер Apple: ідеальна геометрія, тонке й прозоре"),
    (re.compile(r"\bblueo\b", re.I), "Blueo", 86.0, "Сильний преміум-мідл: якісне алюмосилікатне скло, часто з AR"),
    (re.compile(r"\bbenks\b", re.I), "Benks", 86.0, "Міцний преміум-мідл: скло Corning/алюмосилікат, гарна олеофобка"),
    (re.compile(r"\bhoda\b", re.I), "Hoda", 85.0, "Тайванський преміум-мідл: якісний AR-шар і сумісність зі сканером"),
    (re.compile(r"\bimbzbk\b", re.I), "IMBZBK", 85.0, "Хіт для Google Pixel: рамка авто-поклейки, 100% робота ультразвуку, 3–4 шт"),
    (re.compile(r"\besr\b", re.I), "ESR", 85.0, "Надійний бренд: зручна рамка, міцні краї, гарне співвідношення"),
    (re.compile(r"\bringke\b", re.I), "Ringke", 85.0, "Корейський бренд: Easy Slide рамка, тонкі чорні рамки, стабільне"),
    (re.compile(r"\bdbrand\b", re.I), "dbrand", 86.0, "Преміум-клас: Prism 2.0 із простою поклейкою та міцними краями"),
    (re.compile(r"\bpanzerglass\b", re.I), "PanzerGlass", 84.0, "Європейський бренд: висока ударостійкість, але інколи товстіше"),
    (re.compile(r"\bamfilm\b", re.I), "amFilm", 84.0, "Хіт Amazon: рамка OneTouch, стабільна якість, часто 2–3 шт"),
    (re.compile(r"\bwsken\b", re.I), "WSKEN", 83.0, "Добротний Китай-преміум: авто-рамка з пиловидаленням, гарна олеофобка"),
    (re.compile(r"\bultraglass\b", re.I), "UltraGlass", 83.0, "Хіт Amazon: висока міцність, зручний бокс для поклейки"),
    (re.compile(r"\bsmartdevil\b", re.I), "SmartDevil", 77.0, "Народний хіт Ali: гарне скло й рамка, але олеофобка слабша за Spigen"),
    (re.compile(r"\bnillkin\b", re.I), "Nillkin", 76.0, "Перевірений класичний Китай: H+Pro/CP+Pro міцні, без вау-олеофобки"),
    (re.compile(r"\bibywind\b", re.I), "Ibywind", 75.0, "Добрий бюджетний хіт: є рамка, часто 2 шт, стабільний ультразвук"),
    (re.compile(r"\b3mk\b", re.I), "3mk", 74.0, "Польський бренд: непогане гібридне/загартоване скло, середній клас"),
    (re.compile(r"\bugreen\b", re.I), "Ugreen", 72.0, "Акуратний базовий мідл: чесне скло без переплати"),
    (re.compile(r"\bbaseus\b", re.I), "Baseus", 70.0, "Базовий мас-маркет: нормальне на старті, олеофобка сходить за 2–3 міс"),
    (re.compile(r"\bmocolo\b", re.I), "Mocolo", 64.0, "Бюджетний Китай: прийнятне за свою ціну, але крихкі краї"),
    (re.compile(r"\bt[\-\s]?max\b", re.I), "T-Max", 62.0, "Бюджетне UV-скло: потребує акуратної поклейки, середня олеофобка"),
    (re.compile(r"\barmorstandart\b", re.I), "ArmorStandart", 58.0, "Локальний OEM-бюджет: базовий захист, посередня олеофобка"),
    (re.compile(r"\bhoco\b", re.I), "Hoco", 58.0, "Базовий бюджет: швидко збирає відбитки, тонке загартування"),
    (re.compile(r"\bbecover\b", re.I), "BeCover", 56.0, "Локальний OEM-бюджет: базове скло без преміум-покриття"),
    (re.compile(r"\bremax\b", re.I), "Remax", 56.0, "Бюджетний клас: базовий захист, олеофобка швидко затирається"),
    (re.compile(r"\bmakefuture\b", re.I), "MakeFuture", 56.0, "Локальний OEM-бюджет: прийнятне як тимчасовий варіант"),
    (re.compile(r"\bdeexe\b", re.I), "Deexe", 55.0, "Локальний OEM-бюджет: базове скло, часто бувають відклеювання країв"),
    (re.compile(r"\bgelius\b", re.I), "Gelius", 55.0, "Локальний OEM-бюджет: базовий захист, середня якість"),
    (re.compile(r"\b2e\b", re.I), "2E", 55.0, "Бюджетний OEM: базове скло без просунутого олеофобного шару"),
    (re.compile(r"\bcolorway\b", re.I), "ColorWay", 54.0, "Бюджетний OEM: базове скло, швидше затирається"),
)

_GAMING_MOUSE_MODELS: tuple[tuple[re.Pattern[str], str, float, str], ...] = (
    (re.compile(r"\bwlmouse\b", re.I), "WLmouse", 94.0, "Флагман магнієвий: ультралегка ~39г, топ-сенсор, преміум-збірка"),
    (re.compile(r"\bzaopin\s+z2\s*mini\b", re.I), "Zaopin Z2 Mini", 93.0, "Топ міні-ерго під праву руку: PAW3395, hot-swap свічі, Tri-Mode BT"),
    (re.compile(r"\bmchose\s+l7\b", re.I), "Mchose L7 Pro", 92.0, "Ультралегкий компакт (~39г): PAW3395/3950, Tri-Mode BT, топ-начинка"),
    (re.compile(r"\bharpe\s+ace\s+mini\b", re.I), "ROG Harpe Ace Mini", 92.0, "Преміум компакт (49г): топ-сенсор AimPoint Pro, Tri-Mode BT"),
    (re.compile(r"\bkeris\s+ii\s+ace\b", re.I), "ROG Keris II Ace", 91.0, "Преміум ерго (54г): опто-свічі, AimPoint Pro, Tri-Mode BT"),
    (re.compile(r"\blamzu\b", re.I), "Lamzu", 92.0, "Еталон ентузіаст-мишок: топова збірка, PAW3395/3950, легка вага"),
    (re.compile(r"\bpulsar\b", re.I), "Pulsar", 92.0, "Корейський топ: чудова форма для малої долоні (Mini), висока якість"),
    (re.compile(r"\bzaopin\s+z2\b", re.I), "Zaopin Z2", 88.0, "Ерго під праву руку з hot-swap свічами і BT, але трохи більша за Mini"),
    (re.compile(r"\bvxe\s+mad\s*r\b", re.I), "VXE MAD R", 87.0, "Ультралегка (~36г): PAW3395/3950, опто-свічі, але перевір наявність BT"),
    (re.compile(r"\bkeychron\s+m2\s*mini\b", re.I), "Keychron M2 Mini", 86.0, "Надійне міні-ерго (50г): PAW3395, Tri-Mode BT, офіційна гарантія"),
    (re.compile(r"\bzaopin\s+z1\s*pro\b", re.I), "Zaopin Z1 Pro", 86.0, "Хіт для малої долоні (~46г яйце): PAW3395, Tri-Mode BT, топ-збірка"),
    (re.compile(r"\bkeychron\s+m3\s*mini\b", re.I), "Keychron M3 Mini", 85.0, "Компактна симетрія (~55г): PAW3395, Tri-Mode BT, стабільна прошивка"),
    (re.compile(r"\bincott\s+g23\b", re.I), "Incott G23", 85.0, "Hot-swap свічі + PAW3395: крута збірка, але розмір ближче до середнього"),
    (re.compile(r"\bvxe\s+r1\s*pro\b", re.I), "VXE R1 Pro", 84.0, "Народний хіт (48г): PAW3395, гарне покриття (уточни BT — у Pro часто 2.4G)"),
    (re.compile(r"\brazer\s+orochi\s+v2\b", re.I), "Razer Orochi V2", 81.0, "Класика для малої долоні + BT, але на батарейці AA/AAA (~65–72г)"),
    (re.compile(r"\bdarmoshark\s+m3s\b", re.I), "Darmoshark M3s", 81.0, "Компактна (54г): PAW3395, Tri-Mode BT, гарний баланс ціни"),
    (re.compile(r"\battack\s+shark\s+x3\b", re.I), "Attack Shark X3", 77.0, "Топ ціна/вага (49г, PAW3395, BT), але простіше покриття й софт"),
    (re.compile(r"\bvxe\s+r1\b", re.I), "VXE R1", 76.0, "Бюджетний хіт (51г): PAW3395 + BT (у R1 SE+ сенсор простіший 3395 SE)"),
    (re.compile(r"\bajazz\b", re.I), "Ajazz", 75.0, "Бюджетний Китай із PAW3395: хороші спеки, але плаває контроль якості"),
    (re.compile(r"\battack\s+shark\s+r1\b", re.I), "Attack Shark R1", 74.0, "Бюджетне праве ерго + BT, але простіший сенсор PAW3311"),
    (re.compile(r"\blogitech\s+g305\b", re.I), "Logitech G305", 74.0, "Надійна класика, але важкувата (~99г) і без Bluetooth"),
    (re.compile(r"\bhator\b", re.I), "Hator", 66.0, "Локальний бренд з гарантією, але зазвичай важча і простіша збірка"),
    (re.compile(r"\bredragon\b", re.I), "Redragon", 60.0, "Базовий бюджет: важка, простіший сенсор"),
    (re.compile(r"\bbloody\b|\ba4tech\b", re.I), "Bloody / A4Tech", 55.0, "Застарілий мас-маркет: важка, слабкий сенсор для сучасних ігор"),
)

_LASER_LEVEL_MODELS: tuple[tuple[re.Pattern[str], str, float, str], ...] = (
    (re.compile(r"\bleica\s+lino\b", re.I), "Leica Lino", 96.0, "Профі-еталон: швейцарська оптика, точність ±2 мм/10 м, IP54/IP65"),
    (re.compile(r"\bbosch\s+gll\s*3[\-\s]?80\s*g\b", re.I), "Bosch GLL 3-80 G", 95.0, "Профі-еталон: 3×360° зелений промінь, ударостійкий корпус, офіційна гарантія"),
    (re.compile(r"\bdewalt\s+(?:dw|dce)089", re.I), "DeWalt 3x360 Green", 94.0, "Профі-клас: невбивний корпус, акумулятор 12V/18V XR, топ-яскравість"),
    (re.compile(r"\bhuepar\s+s04cg\b|\bhuepar\s+s03cg\b", re.I), "Huepar S04CG/S03CG", 91.0, "Флагман Huepar: 4D/3D OSRAM зелений, LCD-дисплей, Bluetooth/пульт, метал-башти, Type-C"),
    (re.compile(r"\bbosch\s+gll\b", re.I), "Bosch Professional GLL", 89.0, "Профі-серія Bosch: висока надійність, але часто 2 лінії у молодших моделях"),
    (re.compile(r"\bdewalt\b", re.I), "DeWalt", 89.0, "Профі-інструмент: надійний маятник і захист від падінь"),
    (re.compile(r"\bhuepar\s+(?:903cg|902cg|b03cg|603cg|gf360g|p04cg)\b", re.I), "Huepar Pro 3D/4D", 86.0, "Золотий стандарт Ali/UA: яскравий OSRAM зелений, Li-ion + Type-C, пульс-режим"),
    (re.compile(r"\bfukuda\s+mw[\-\s]?94d|\bfukuda\s+mw[\-\s]?93t", re.I), "Fukuda 4D/3D", 85.0, "Хіт майстрів: тонкий яскравий промінь Sharp/OSRAM, точність ±2 мм/10 м, 2 АКБ"),
    (re.compile(r"\bclubiona\s+(?:ie16|ie12|zk12g|md16g)\b", re.I), "Clubiona 4D/3D", 84.0, "Надійний заводський бренд: якісний діод OSRAM, чесний Li-ion, гарна комплектація"),
    (re.compile(r"\bfirecore\s+(?:f94t|f93t|g30)\b", re.I), "Firecore 4D/3D", 83.0, "Сильний A-клас: OSRAM зелений, гарна збірка, стабільне самовирівнювання"),
    (re.compile(r"\bkapro\b", re.I), "Kapro", 83.0, "Ізраїльський бренд: точна оптика та надійний маятник"),
    (re.compile(r"\bhuepar\b", re.I), "Huepar", 82.0, "Перевірений бренд #1 на AliExpress: стабільна точність і сервіс"),
    (re.compile(r"\bfukuda\b", re.I), "Fukuda", 81.0, "Перевірений китайський профі-мідл: яскравий зелений діод, гарна збірка"),
    (re.compile(r"\bclubiona\b", re.I), "Clubiona", 80.0, "Перевірений заводський Китай: якісний промінь, але перевіряй комплектацію"),
    (re.compile(r"\bfirecore\b", re.I), "Firecore", 79.0, "Надійний мідл: чесна точність ±3 мм/10 м, яскравий зелений промінь"),
    (re.compile(r"\bada\s+(?:cube|proliner)\b", re.I), "ADA Instruments", 78.0, "Добрий будівельний бренд: точна заводська юстировка, але дорожчий за Ali"),
    (re.compile(r"\bdnipro[\-\s]?m\b", re.I), "Dnipro-M", 75.0, "Зручна гарантія 3 роки в Україні, але по начинці це OEM рівня B-класу"),
    (re.compile(r"\bcigman\b", re.I), "Cigman", 74.0, "Популярний Amazon/Ali 3D-рівень: непогана збірка, 360° зелений промінь"),
    (re.compile(r"\bdekopro\b|\bdeko\s+(?:dkll|ll12)", re.I), "DEKO / Dekopro", 73.0, "Народний ремонтний 3D/4D: гарна комплектація, але точність ~±3 мм/10 м"),
    (re.compile(r"\bhilda\b", re.I), "Hilda", 71.0, "Бюджетний 4D 16 ліній: 2 АКБ і кейс за малі гроші, але пластикові башти"),
    (re.compile(r"\bpracmanu\b", re.I), "Pracmanu", 69.0, "Бюджетний 4D з Ali: норм для дому/ремонту, але буває розбіг калібрування"),
    (re.compile(r"\bintertool\b|\bsigma\b|\byato\b", re.I), "Intertool / Yato", 67.0, "Базовий локальний бренд: гарантія в УА, але часто менше ліній за ту ж ціну"),
    (re.compile(r"\bbosch\s+(?:quigo|universallevel)\b", re.I), "Bosch Побутовий", 62.0, "Побутова зелена серія: лише простий хрест 2 лінії, слабкий вдень"),
)

_WIFI_MESH_MODELS: tuple[tuple[re.Pattern[str], str, float, str], ...] = (
    (re.compile(r"\bzenwifi\s+(?:bt8|bt10|bq16|et12|xt9|xt8)\b", re.I), "ASUS ZenWiFi Pro/Tri-Band", 95.0, "Флагман Mesh: Wi-Fi 7/6E Tri-Band, 2.5G порти, WireGuard VPN і AiProtection без підписок"),
    (re.compile(r"\bdeco\s+(?:be65|be85|be25)\b", re.I), "TP-Link Deco BE25/BE65", 92.0, "Топ Wi-Fi 7 Mesh: MLO, два 2.5G порти, висока швидкість backhaul, часто €135–160 в ЄС"),
    (re.compile(r"\bdeco\s+xe75\b", re.I), "TP-Link Deco XE75", 90.0, "Wi-Fi 6E Tri-Band: окремий чистий канал 6 ГГц для зв'язку між вузлами"),
    (re.compile(r"\bzenwifi\s+bd4\b", re.I), "ASUS ZenWiFi BD4", 89.0, "Wi-Fi 7 Dual-Band з 2.5G портами, AiMesh та безкоштовним WireGuard VPN"),
    (re.compile(r"\bzenwifi\s+(?:xd5|xd6|xt)\b", re.I), "ASUS ZenWiFi XD5", 85.0, "Золотий стандарт компактного Mesh: Wi-Fi 6 AX3000, AiMesh + WireGuard без підписок"),
    (re.compile(r"\bdeco\s+x50\b", re.I), "TP-Link Deco X50", 85.0, "Народний хіт ЄС/УА: Wi-Fi 6 AX3000, 3× Gigabit на вузлі, ідеал без мита (~€100–125)"),
    (re.compile(r"\bdeco\s+x55\b", re.I), "TP-Link Deco X55", 84.0, "Аналог Deco X50 (AX3000, 3× Gigabit), часто на знижках Amazon DE ~€95–115"),
    (re.compile(r"\bcudy\s+m3000\b", re.I), "Cudy M3000", 82.0, "Топ ціна/фічі: AX3000, 2.5G WAN, WireGuard/OpenVPN з коробки (~€75–95 в ЄС)"),
    (re.compile(r"\bdeco\s+x60\b", re.I), "TP-Link Deco X60", 82.0, "Надійний Wi-Fi 6 AX3000/AX5400 із 4–6 потоками"),
    (re.compile(r"\bhalo\s+h80x\b", re.I), "Mercusys Halo H80X", 76.0, "Бюджетна версія Deco X50 від суббренду TP-Link (AX3000, 3× Gigabit)"),
    (re.compile(r"\bdeco\s+(?:x20|x10)\b", re.I), "TP-Link Deco X20/X10", 74.0, "Базовий Wi-Fi 6 (AX1800/AX1500): стабільний, але повільніший за X50"),
    (re.compile(r"\bxiaomi\s+mesh\s+system\s+ax3000\b", re.I), "Xiaomi Mesh AX3000", 73.0, "Добрий сигнал і ціна, але бідніший софт і менше налаштувань VPN"),
    (re.compile(r"\btenda\s+nova\b", re.I), "Tenda Nova", 66.0, "Бюджетний Mesh: базове покриття, простіший софт"),
    (re.compile(r"\bdeco\s+(?:m4|s4|e4|m5)\b", re.I), "TP-Link Deco M4/E4", 54.0, "Застарілий Wi-Fi 5 (у E4 ще й 100 Мбіт порти) — краще додати на X50/X55"),
)


def _score_to_tier(score: float) -> tuple[str, str]:
    if score >= 88.0:
        return "S", "🏆 S-клас"
    if score >= 79.0:
        return "A", "🥇 A-клас"
    if score >= 68.0:
        return "B", "🥈 B-клас"
    if score >= 52.0:
        return "C", "🥉 C-клас"
    return "D", "⚪ D-клас"


def _detect_expert_domain(category: str, raw_query: str, title: str) -> str:
    cat = (category or "").strip().lower()
    if cat == "screen_protector":
        return "screen_protector"
    if cat in {"gaming_mouse", "mouse"}:
        return "gaming_mouse"
    if cat == "laser_level":
        return "laser_level"
    if cat == "wifi_mesh":
        return "wifi_mesh"
    combined = f"{cat} {raw_query} {title}".lower()
    if any(
        k in combined
        for k in (
            "захисне скло",
            "защитное стекло",
            "скло для",
            "стекло для",
            "screen protector",
            "tempered glass",
            "panzerglas",
            "schutzglas",
            "glas.tr",
            "ez fit",
            "easy slide",
            "aluminacore",
            "whitestone dome",
            "smartdevil",
            "ibywind",
        )
    ):
        return "screen_protector"
    if any(k in combined for k in ("мишк", "мышк", "gaming mouse", "wireless mouse", "zaopin", "mchose", "vxe r1", "attack shark", "keychron m2", "keychron m3", "paw3395")):
        return "gaming_mouse"
    if any(k in combined for k in ("лазерний рівень", "лазерный уровень", "нівелір", "нивелир", "laser level", "huepar", "clubiona", "fukuda", "firecore", "dkll12", "gll 3-80")):
        return "laser_level"
    if any(k in combined for k in ("mesh", "deco x", "deco be", "deco xe", "zenwifi", "halo h80", "cudy m3000")):
        return "wifi_mesh"
    return "general"


_TIER_DEFAULT_SCORES: dict[str, float] = {
    "S": 93.0,
    "A": 84.0,
    "B": 74.0,
    "C": 58.0,
    "D": 42.0,
}


def _evaluate_declarative_tiers(title: str, task_tiers: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Evaluate an offer title against task-level declarative expert_tiers (S/A/B/C/D)."""
    t = (title or "").strip()
    if not t or not isinstance(task_tiers, dict):
        return None
    for tier_code in ("S", "A", "B", "C", "D"):
        entries = task_tiers.get(tier_code) or task_tiers.get(tier_code.lower()) or []
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if isinstance(entry, dict):
                name = str(entry.get("name") or entry.get("model") or "").strip()
                raw_pat = str(entry.get("pattern") or "").strip()
                score_val = float(entry.get("score") or _TIER_DEFAULT_SCORES[tier_code])
                summary = str(entry.get("summary_uk") or "").strip()
            else:
                name = str(entry or "").strip()
                raw_pat = ""
                score_val = _TIER_DEFAULT_SCORES[tier_code]
                summary = ""
            if not name and not raw_pat:
                continue
            if raw_pat:
                try:
                    matched = bool(re.search(raw_pat, t, re.IGNORECASE))
                except re.error:
                    matched = raw_pat.lower() in t.lower()
            else:
                tokens = [re.escape(tok) for tok in re.split(r"\s+", name) if tok]
                flex_pat = r"\b" + r"[\s\-_/]+".join(tokens) + r"\b" if tokens else ""
                matched = bool(flex_pat and re.search(flex_pat, t, re.IGNORECASE)) or (name.lower() in t.lower())
            if matched:
                t_norm, badge = _score_to_tier(score_val)
                if not summary:
                    summary = f"Модель із паспорта задачі ({badge}: {name or raw_pat})"
                return {
                    "expert_domain": "declarative",
                    "expert_score": round(max(10.0, min(99.0, score_val)), 1),
                    "expert_tier": t_norm,
                    "expert_badge": badge,
                    "expert_brand": name or raw_pat,
                    "expert_summary_uk": summary,
                }
    return None


def evaluate_offer_expertise(
    title: str,
    *,
    category: str = "",
    raw_query: str = "",
    base_quality_score: float = 0.0,
    task_tiers: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """
    Price-independent expert quality & brand ranking for an offer.
    Returns expert_score (0..100), expert_tier (S/A/B/C/D), expert_badge,
    expert_brand, and a concise Ukrainian explanation (expert_summary_uk).
    """
    t = (title or "").strip()
    if task_tiers:
        decl = _evaluate_declarative_tiers(t, task_tiers)
        if decl is not None:
            return decl
    t_low = t.lower()
    domain = _detect_expert_domain(category, raw_query, t)

    if domain == "screen_protector":
        brand = "Ноунейм"
        score = 44.0
        summary = "Невідомий бренд — високий ризик слабкої олеофобки або відклеювання"
        for rx, b_name, b_score, b_desc in _SCREEN_PROTECTOR_BRANDS:
            if rx.search(t):
                brand = b_name
                score = b_score
                summary = b_desc
                break

        bonuses: list[str] = []
        if re.search(r"\b(?:ez\s*fit|easy\s*slide|onetouch|auto[\-\s]?align|рамк\w*|applicator|alignment)\b", t_low):
            score += 3.0
            bonuses.append("рамка")
        if re.search(r"\b(?:ar\b|anti[\-\s]?reflect|антиблік|антиблик)\b", t_low):
            score += 3.0
            bonuses.append("AR-антиблік")
        if re.search(r"\b(?:ultrasonic|ультразвук|aluminacore|corning|sapphire)\b", t_low):
            score += 2.0
            bonuses.append("преміум-скло")
        if re.search(r"\b(?:2[\-\s]?(?:pack|pcs|шт)|3[\-\s]?(?:pack|pcs|шт))\b", t_low):
            score += 1.5
            bonuses.append("2+ шт")
        if brand == "Ноунейм" and re.search(r"\b(?:9d|10d|11d|21d|100d|999d)\b", t_low):
            score -= 4.0

        score = round(max(10.0, min(99.0, score)), 1)
        tier, badge = _score_to_tier(score)
        if bonuses:
            summary = f"{summary} (+{', '.join(bonuses[:2])})"
        return {
            "expert_domain": domain,
            "expert_score": score,
            "expert_tier": tier,
            "expert_badge": badge,
            "expert_brand": brand,
            "expert_summary_uk": summary,
        }

    if domain == "gaming_mouse":
        brand = "Невідома модель"
        score = 48.0
        summary = "Модель поза перевіреним списком — уточни сенсор, вагу та Bluetooth"
        for rx, b_name, b_score, b_desc in _GAMING_MOUSE_MODELS:
            if rx.search(t):
                brand = b_name
                score = b_score
                summary = b_desc
                break

        bonuses = []
        if re.search(r"\bpaw\s*3950\b", t_low):
            score += 3.5
            bonuses.append("PAW3950")
        elif re.search(r"\bpaw\s*3395\b", t_low):
            score += 2.0
            bonuses.append("PAW3395")
        if re.search(r"\b(?:bluetooth|tri[\-\s]?mode|3[\-\s]?mode)\b", t_low):
            score += 1.5
            bonuses.append("BT Tri-Mode")
        if re.search(r"\b(?:hot[\-\s]?swap|hotswap)\b", t_low):
            score += 1.5
            bonuses.append("hot-swap")

        score = round(max(10.0, min(99.0, score)), 1)
        tier, badge = _score_to_tier(score)
        if bonuses:
            summary = f"{summary} (+{', '.join(bonuses[:2])})"
        return {
            "expert_domain": domain,
            "expert_score": score,
            "expert_tier": tier,
            "expert_badge": badge,
            "expert_brand": brand,
            "expert_summary_uk": summary,
        }

    if domain == "laser_level":
        brand = ""
        score = 52.0
        summary = "Невідомий OEM-рівень — перевіряй точність, башти та реальні відгуки"
        for pat, bname, bscore, bsummary in _LASER_LEVEL_MODELS:
            if pat.search(t):
                brand = bname
                score = bscore
                summary = bsummary
                break

        bonuses = []
        if re.search(r"\b(?:4d|16\s*lin|16\s*лін|16\s*лин|4\s*[x×]\s*360)", t_low):
            score += 3.0
            bonuses.append("4D 16 ліній")
        elif re.search(r"\b(?:3d|12\s*lin|12\s*лін|12\s*лин|3\s*[x×]\s*360)", t_low):
            score += 2.0
            bonuses.append("3D 12 ліній")
        elif re.search(r"\b(?:2\s*lin|2\s*лін|2\s*лин|1v1h|cross\s*line)\b", t_low):
            score -= 6.0

        if re.search(r"\b(?:osram|sharp)\b", t_low):
            score += 2.5
            bonuses.append("діод OSRAM/Sharp")
        if re.search(r"\b(?:type[\-\s]?c|usb[\-\s]?c|li[\-\s]?ion|літій|акумулятор|battery)\b", t_low):
            score += 1.5
            bonuses.append("Li-ion")
        if re.search(r"\b(?:green|зелен|grün)\b", t_low):
            score += 1.5
        elif re.search(r"\b(?:red\s+beam|червон|красн)\b", t_low):
            score -= 5.0

        score = round(max(10.0, min(99.0, score)), 1)
        tier, badge = _score_to_tier(score)
        if bonuses:
            summary = f"{summary} (+{', '.join(bonuses[:2])})"
        return {
            "expert_domain": domain,
            "expert_score": score,
            "expert_tier": tier,
            "expert_badge": badge,
            "expert_brand": brand,
            "expert_summary_uk": summary,
        }

    if domain == "wifi_mesh":
        brand = ""
        score = 58.0
        summary = "Mesh-система поза основним списком — уточни стандарт Wi-Fi, порти та кількість вузлів"
        for pat, bname, bscore, bsummary in _WIFI_MESH_MODELS:
            if pat.search(t):
                brand = bname
                score = bscore
                summary = bsummary
                break

        bonuses = []
        if re.search(r"\b(?:wi[\-\s]?fi\s*7|be\d{4,5})\b", t_low):
            score += 3.0
            bonuses.append("Wi-Fi 7")
        elif re.search(r"\b(?:wi[\-\s]?fi\s*6e|6\s*ghz|6\s*ггц)\b", t_low):
            score += 2.5
            bonuses.append("Wi-Fi 6E")
        elif re.search(r"\b(?:wi[\-\s]?fi\s*6|ax\d{4})\b", t_low):
            score += 1.5
        if re.search(r"\b2\.5\s*g", t_low):
            score += 2.0
            bonuses.append("2.5G порт")
        if re.search(r"\b(?:2[\-\s]?pack|2er\s*set|2\s*шт|3[\-\s]?pack|3er\s*set)\b", t_low):
            score += 1.5
            bonuses.append("комплект 2+")

        score = round(max(10.0, min(99.0, score)), 1)
        tier, badge = _score_to_tier(score)
        if bonuses:
            summary = f"{summary} (+{', '.join(bonuses[:2])})"
        return {
            "expert_domain": domain,
            "expert_score": score,
            "expert_tier": tier,
            "expert_badge": badge,
            "expert_brand": brand,
            "expert_summary_uk": summary,
        }

    # Universal fallback based on DomainSpecScorer quality_score
    q_val = float(base_quality_score or 0.0)
    score = round(max(10.0, min(99.0, q_val if q_val > 0 else 65.0)), 1)
    tier, badge = _score_to_tier(score)
    tier_desc = {
        "S": "Топовий рівень якості та характеристик у категорії",
        "A": "Високий клас: надійний бренд і сильні характеристики",
        "B": "Збалансований середній клас",
        "C": "Базовий бюджетний варіант",
        "D": "Мінімальний клас — перевір відгуки перед покупкою",
    }[tier]
    return {
        "expert_domain": "general",
        "expert_score": score,
        "expert_tier": tier,
        "expert_badge": badge,
        "expert_brand": "",
        "expert_summary_uk": tier_desc,
    }


def get_tier_legend_uk(
    category: str = "",
    raw_query: str = "",
    *,
    task: Optional[dict[str, Any]] = None,
) -> str:
    """Return a concise Ukrainian explanation of S/A/B/C/D tier criteria & typical price ranges for this product."""
    if isinstance(task, dict):
        tsum = str(task.get("tier_summary_uk") or "").strip()
        if tsum:
            import html as _html

            return _html.escape(tsum, quote=False)
    domain = _detect_expert_domain(category, raw_query, "")
    if domain == "gaming_mouse":
        return (
            "🏆 <b>S-клас (~2 200–3 800 ₴):</b> топ-збірка, 39–55 г, PAW3395/3950, Tri-Mode BT, hot-swap або магній "
            "(Zaopin Z2 Mini, Mchose L7 Pro, Lamzu, Pulsar)\n"
            "🥇 <b>A-клас (~1 800–2 800 ₴):</b> перевірені хіти з PAW3395 і BT, стабільний софт "
            "(Keychron M2/M3 Mini, Zaopin Z1 Pro, VXE R1 Pro)\n"
            "🥈 <b>B-клас (~1 200–2 000 ₴):</b> топ ціна/вага (PAW3395 + BT), але простіше покриття й софт "
            "(Attack Shark X3, VXE R1, Ajazz)\n"
            "🥉 <b>C/D-клас (&lt;1 200 ₴):</b> важкі (&gt;75 г), старий сенсор або без BT (Bloody, Redragon, ноунейм)"
        )
    if domain == "screen_protector":
        return (
            "🏆 <b>S-клас (~700–1 500 ₴):</b> еталонна олеофобка, авто-рамка, AR / ідеальний ультразвук "
            "(Spigen EZ Fit, FLOLAB, TORRAS, Whitestone)\n"
            "🥇 <b>A-клас (~400–850 ₴):</b> міцний преміум-мідл з рамкою або AR "
            "(Ringke Easy Slide, Benks, ESR Armorite, IMBZBK, Hoda, Blueo, WSKEN)\n"
            "🥈 <b>B-клас (~280–500 ₴):</b> народний хіт Ali/UA, чесне скло без вау-олеофобки "
            "(Nillkin H+/CP+ Pro, SmartDevil, Ibywind)\n"
            "🥉 <b>C/D-клас (&lt;300 ₴):</b> OEM-бюджет або ноунейм «100D», швидко затирається (Hoco, Baseus, 2E)"
        )
    if domain == "laser_level":
        return (
            "🏆 <b>S-клас (~5 500–15 000+ ₴):</b> профі-еталон, ±2 мм/10 м, OSRAM зелений, метал-башти/IP54, BT/LCD "
            "(Huepar S04CG, Bosch GLL 3-80 G, DeWalt 089G, Leica Lino)\n"
            "🥇 <b>A-клас (~2 500–5 500 ₴):</b> золотий стандарт 3D/4D (12–16 ліній), OSRAM/Sharp зелений, Li-ion + Type-C "
            "(Huepar 903CG/B03CG, Clubiona IE16, Fukuda MW-94D-4GX, Firecore F94T)\n"
            "🥈 <b>B-клас (~1 200–2 500 ₴):</b> добрий ремонтний 3D/4D зелений, 2 АКБ і кейс, ±3 мм/10 м "
            "(DEKO/Dekopro, Hilda 4D, Cigman, Dnipro-M ML-330G)\n"
            "🥉 <b>C/D-клас (&lt;1 200 ₴):</b> 2-лінійний хрест, червоний промінь, AA-батарейки або ноунейм без калібрування"
        )
    if domain == "wifi_mesh":
        return (
            "🏆 <b>S-клас (~6 500–10 500 ₴ / €145–230):</b> Wi-Fi 7 або 6E Tri-Band, 2.5G порти, сильний backhaul "
            "(TP-Link Deco BE25, Deco XE75, ASUS ZenWiFi BD4/XT8)\n"
            "🥇 <b>A-клас (~4 200–6 500 ₴ / €95–145 — без мита з ЄС!):</b> Wi-Fi 6 AX3000, 3× Gigabit або WireGuard VPN "
            "(TP-Link Deco X50/X55, ASUS ZenWiFi XD5, Cudy M3000)\n"
            "🥈 <b>B-клас (~2 600–4 200 ₴ / €60–95):</b> базовий Wi-Fi 6 для 2–3 кімнат "
            "(Mercusys Halo H80X, Deco X20/X10, Xiaomi Mesh AX3000)\n"
            "🥉 <b>C/D-клас (&lt;2 600 ₴):</b> старий Wi-Fi 5 або 100 Мбіт порти (Deco M4/E4)"
        )
    return (
        "🏆 <b>S-клас (88+):</b> флагманські характеристики та топові бренди\n"
        "🥇 <b>A-клас (79–87):</b> оптимальна золота середина за якістю\n"
        "🥈 <b>B-клас (68–78):</b> добротний середній клас за помірну ціну\n"
        "🥉 <b>C/D-клас (&lt;68):</b> базовий бюджет або неперевірені OEM-моделі"
    )


_TIER_EXPANSION_CATALOG: dict[str, dict[str, tuple[str, ...]]] = {
    "gaming_mouse": {
        "S": (
            "Zaopin Z2 Mini",
            "Mchose L7 Pro",
            "Lamzu Atlantis Mini",
            "Pulsar Xlite V3 Mini",
            "ASUS ROG Harpe Ace Mini",
        ),
        "A": (
            "Keychron M2 Mini",
            "Keychron M3 Mini",
            "Zaopin Z1 Pro",
            "Incott G23",
            "Darmoshark M3s",
            "VXE R1 Pro",
        ),
        "B": (
            "Attack Shark X3",
            "VXE R1",
            "Ajazz AJ159",
            "Kysona M600",
            "Attack Shark R1",
        ),
    },
    "screen_protector": {
        "S": (
            "Spigen Glas.tR EZ Fit",
            "TORRAS",
            "FLOLAB",
            "Whitestone Dome",
        ),
        "A": (
            "Ringke Easy Slide",
            "Benks",
            "ESR Armorite",
            "IMBZBK",
            "Hoda AR",
            "Blueo AR",
            "WSKEN",
        ),
        "B": (
            "Nillkin H+ Pro",
            "SmartDevil",
            "Ibywind",
            "3mk",
        ),
    },
    "laser_level": {
        "S": (
            "Huepar S04CG",
            "Huepar S03CG",
            "Bosch GLL 3-80 G",
            "DeWalt DW089LG",
            "Leica Lino L2P5G",
        ),
        "A": (
            "Huepar 903CG",
            "Huepar B03CG",
            "Clubiona IE16",
            "Fukuda MW-94D-4GX",
            "Firecore F94T-XG",
        ),
        "B": (
            "Dekopro DKLL12PB2",
            "Hilda 4D 16 lines",
            "Cigman CM-701",
            "Dnipro-M ML-330G",
            "Pracmanu 4D 16 lines",
        ),
    },
    "wifi_mesh": {
        "S": (
            "TP-Link Deco BE25 2-pack",
            "TP-Link Deco XE75 2-pack",
            "ASUS ZenWiFi BD4 2-pack",
            "ASUS ZenWiFi XT8 2-pack",
        ),
        "A": (
            "TP-Link Deco X50 2-pack",
            "TP-Link Deco X55 2-pack",
            "ASUS ZenWiFi XD5 2-pack",
            "Cudy M3000 2-pack",
        ),
        "B": (
            "Mercusys Halo H80X 2-pack",
            "TP-Link Deco X20 2-pack",
            "Xiaomi Mesh System AX3000 2-pack",
        ),
    },
}


def get_tier_expansion_models(
    tier: str,
    *,
    category: str = "",
    raw_query: str = "",
    limit: int = 5,
    task: Optional[dict[str, Any]] = None,
) -> list[str]:
    """Return curated model/brand names strictly for the requested tier ('S', 'A', or 'B')."""
    t_code = (tier or "").strip().upper()
    if isinstance(task, dict) and isinstance(task.get("expert_tiers"), dict):
        decl_entries = task["expert_tiers"].get(t_code) or task["expert_tiers"].get(t_code.lower()) or []
        if isinstance(decl_entries, list) and decl_entries:
            decl_models: list[str] = []
            for entry in decl_entries:
                if isinstance(entry, dict):
                    nm = str(entry.get("name") or entry.get("model") or "").strip()
                else:
                    nm = str(entry or "").strip()
                if nm and nm not in decl_models:
                    decl_models.append(nm)
            if decl_models:
                return decl_models[: max(1, int(limit))]
    domain = _detect_expert_domain(category, raw_query, "")
    dom_map = _TIER_EXPANSION_CATALOG.get(domain) or {}
    models = list(dom_map.get(t_code) or ())
    return models[: max(1, int(limit))]


def build_tier_expansion_task(base_task: dict[str, Any], tier: str) -> dict[str, Any]:
    """
    Create a focused task manifest copy that searches ONLY models from the requested tier ('S'/'A'/'B').
    For tier='ALL' or domains without a curated catalog, returns a shallow copy of base_task.
    """
    import copy

    t_code = (tier or "ALL").strip().upper()
    task_copy = copy.deepcopy(base_task)
    if t_code not in {"S", "A", "B"}:
        return task_copy

    cat = str(task_copy.get("category") or "")
    raw_q = str(task_copy.get("raw_query") or "")
    domain = _detect_expert_domain(cat, raw_q, "")
    models = get_tier_expansion_models(t_code, category=cat, raw_query=raw_q, limit=5, task=task_copy)
    if not models:
        return task_copy

    # Extract device suffix for screen protectors (e.g., "Pixel 10 Pro", "iPhone 16 Pro")
    dev_ctx = ""
    if domain == "screen_protector":
        m_dev = re.search(
            r"\b(?:Google\s+Pixel\s+\d+\s*(?:Pro)?|Pixel\s+\d+\s*(?:Pro)?|iPhone\s+\d+\s*(?:Pro)?|Galaxy\s+S\d+\s*(?:Ultra|Plus)?)\b",
            raw_q,
            re.IGNORECASE,
        )
        if m_dev:
            dev_ctx = m_dev.group(0).strip()

    channels = [str(c).strip().lower() for c in (task_copy.get("channels") or []) if str(c).strip()]
    if not channels:
        channels = ["rozetka", "prom", "aliexpress", "amazon_de"]

    ch_queries: dict[str, list[str]] = {}
    all_search_queries: list[str] = []
    for ch in channels:
        q_list: list[str] = []
        for m in models:
            if domain == "screen_protector":
                if ch in {"rozetka", "prom", "hotline", "olx"}:
                    q_s = f"захисне скло {m} {dev_ctx}".strip()
                elif ch in {"amazon_de", "idealo_de"}:
                    q_s = f"{m} {dev_ctx} Panzerglas".strip()
                else:
                    q_s = f"{m} {dev_ctx} tempered glass".strip()
            elif domain == "gaming_mouse":
                if ch == "aliexpress":
                    q_s = f"{m} wireless gaming mouse"
                else:
                    q_s = m
            elif domain == "laser_level":
                if ch == "aliexpress":
                    q_s = f"{m} green laser level"
                elif ch in {"rozetka", "prom", "hotline"}:
                    q_s = f"лазерний рівень {m}"
                else:
                    q_s = f"{m} Laser"
            elif domain == "wifi_mesh":
                if ch in {"amazon_de", "idealo_de"}:
                    q_s = m.replace("2-pack", "2er Set")
                else:
                    q_s = m
            else:
                q_s = m
            q_list.append(q_s)
            if q_s not in all_search_queries:
                all_search_queries.append(q_s)
        ch_queries[ch] = q_list

    task_copy["canonical_mpns"] = list(models)
    task_copy["search_queries"] = all_search_queries[:8]
    task_copy["channel_queries"] = ch_queries
    task_copy["tier_expansion_target"] = t_code
    return task_copy


