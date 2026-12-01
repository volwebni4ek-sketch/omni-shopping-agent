from __future__ import annotations

import html
import re
from html.parser import HTMLParser
from typing import Optional
from urllib.parse import urljoin

from pydantic import BaseModel, Field


class CleanedProductPage(BaseModel):
    url: str = ""
    title: str = ""
    description_excerpt: str = ""
    specs_kv: dict[str, str] = Field(default_factory=dict)
    price_hints: list[str] = Field(default_factory=list)
    shipping_hints: list[str] = Field(default_factory=list)
    detected_flags: list[str] = Field(default_factory=list)
    image_urls: list[str] = Field(default_factory=list)
    char_count: int = 0


_VOID_TAGS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)

_SKIP_TAGS = frozenset(
    {
        "script",
        "style",
        "noscript",
        "svg",
        "nav",
        "footer",
        "header",
        "template",
        "iframe",
    }
)

_BLOCK_TAGS = frozenset(
    {
        "address",
        "article",
        "aside",
        "blockquote",
        "br",
        "dd",
        "div",
        "dl",
        "dt",
        "figcaption",
        "figure",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "hr",
        "li",
        "main",
        "p",
        "pre",
        "section",
        "table",
        "td",
        "th",
        "tr",
    }
)

_COOKIE_BANNER_RE = re.compile(
    r"(?:^|[\s_\-])(?:"
    r"cookie(?:s)?[\s_\-]*(?:banner|bar|notice|consent|popup|modal|wall|policy|alert|box|wrapper|dialog)"
    r"|onetrust"
    r"|cybotcookie"
    r"|cookiebot"
    r"|gdpr[\s_\-]*(?:banner|consent|modal|notice|popup)"
    r"|cc[\-_]banner"
    r"|consent[\s_\-]*(?:banner|modal|popup|overlay|dialog)"
    r")(?:$|[\s_\-])",
    re.IGNORECASE,
)

_NOISE_IMG_RE = re.compile(
    r"(?:"
    r"1x1|pixel|spacer|blank\.|transparent\.|sprite|favicon|spinner|loading|placeholder"
    r"|(?:^|[/_\-])icons?(?:[/_\-.]|$)"
    r"|(?:^|[/_\-])logo(?:[/_\-.]|$)"
    r"|(?:^|[/_\-])flags?(?:[/_\-.]|$)"
    r"|(?:^|[/_\-])badges?(?:[/_\-.]|$)"
    r")",
    re.IGNORECASE,
)

_PRICE_HINT_RE = re.compile(
    r"(?:"
    r"(?:US\s*\$|\$|€|£|¥|₴|USD|EUR|UAH|PLN|GBP)\s*\d{1,3}(?:[ \u00a0.,]\d{3})*(?:[.,]\d{1,2})?"
    r"|\d{1,3}(?:[ \u00a0.,]\d{3})*(?:[.,]\d{1,2})?\s*(?:₴|грн\.?|UAH|USD|EUR|PLN|zł|zl|€|£|\$)"
    r")",
    re.IGNORECASE,
)

_SHIPPING_HINT_RE = re.compile(
    r"(?:"
    r"\bfree\s+(?:shipping|delivery)\b"
    r"|\b(?:shipping|delivery|dispatched?\s+from|ships?\s+from|estimated\s+delivery|choice\s+delivery|prime\s+delivery|express\s+delivery)\b"
    r"|безкоштовн\w*\s+доставк\w*"
    r"|бесплатн\w*\s+доставк\w*"
    r"|\bдоставк[аиу]\b"
    r"|\bвідправк[аи]\b"
    r"|\bотправк[аи]\b"
    r"|нова\s+пошта|новая\s+почта|укрпошта|самовивіз|самовывоз"
    r"|\b(?:versand|lieferung|dostawa|wysyłka)\b"
    r")",
    re.IGNORECASE,
)


def _norm_ws(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(text or "")).strip()


def _is_valid_kv(key: str, val: str) -> bool:
    k = key.strip(" :-\u2013\u2014\t")
    v = val.strip()
    if not k or not v:
        return False
    if len(k) < 2 or len(k) > 70 or len(v) > 220:
        return False
    k_low = k.lower()
    if k_low.startswith(("http", "https", "www.")):
        return False
    if not re.search(r"[a-zA-Zа-яА-ЯіїєґІЇЄҐ]", k):
        return False
    return True


def _add_kv(specs_kv: dict[str, str], key: str, val: str) -> None:
    k = _norm_ws(key).rstrip(":-\u2013\u2014 ").strip()
    v = _norm_ws(val)
    if _is_valid_kv(k, v) and k not in specs_kv:
        specs_kv[k] = v


class _ProductHTMLParser(HTMLParser):
    def __init__(self, base_url: str = "") -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url

        self._skip_stack: list[str] = []
        self._in_title = False
        self._title_parts: list[str] = []

        self._in_h1 = False
        self._current_h1: list[str] = []
        self.h1_candidates: list[str] = []

        self.og_title: str = ""
        self.meta_description: str = ""
        self.og_images: list[str] = []
        self.img_urls: list[str] = []
        self.meta_price_amount: str = ""
        self.meta_price_currency: str = ""

        self._text_chunks: list[str] = []
        self.specs_kv: dict[str, str] = {}

        # Table parsing state
        self._in_tr = False
        self._in_cell = False
        self._cell_parts: list[str] = []
        self._row_cells: list[str] = []

        # Definition list state
        self._in_dt = False
        self._dt_parts: list[str] = []
        self._last_dt: str = ""
        self._in_dd = False
        self._dd_parts: list[str] = []

        # List item state
        self._li_depth = 0
        self._li_parts: list[str] = []
        self._li_segment_tag: Optional[str] = None
        self._li_segment_parts: list[str] = []
        self._li_segments: list[str] = []

    def _is_skipped(self) -> bool:
        return bool(self._skip_stack)

    def _resolve_img(self, raw_url: str) -> Optional[str]:
        candidate = (raw_url or "").strip()
        if not candidate or candidate.startswith(("data:", "javascript:", "#")):
            return None
        if self.base_url:
            candidate = urljoin(self.base_url, candidate)
        if not candidate.startswith(("http://", "https://", "/")):
            return None
        low = candidate.lower()
        if low.endswith(".svg") or ".svg?" in low:
            return None
        if _NOISE_IMG_RE.search(low):
            return None
        return candidate

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        tag_l = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}

        if self._is_skipped():
            if tag_l not in _VOID_TAGS:
                self._skip_stack.append(tag_l)
            return

        # Check skip tags or cookie banners
        if tag_l in _SKIP_TAGS:
            self._skip_stack.append(tag_l)
            return

        id_class = f"{attr_map.get('id', '')} {attr_map.get('class', '')}"
        if tag_l not in _VOID_TAGS and tag_l not in ("html", "body", "main") and id_class.strip():
            if _COOKIE_BANNER_RE.search(id_class):
                self._skip_stack.append(tag_l)
                return

        if tag_l == "meta":
            prop = (attr_map.get("property") or attr_map.get("name") or "").strip().lower()
            content = (attr_map.get("content") or "").strip()
            if content:
                if prop == "og:title" and not self.og_title:
                    self.og_title = _norm_ws(content)
                elif prop in ("og:image", "og:image:url", "og:image:secure_url", "twitter:image"):
                    resolved = self._resolve_img(content)
                    if resolved and resolved not in self.og_images:
                        self.og_images.append(resolved)
                elif prop in ("description", "og:description") and not self.meta_description:
                    self.meta_description = _norm_ws(content)
                elif prop in ("product:price:amount", "og:price:amount"):
                    self.meta_price_amount = content
                elif prop in ("product:price:currency", "og:price:currency"):
                    self.meta_price_currency = content
            return

        if tag_l == "title":
            self._in_title = True
            return

        if tag_l == "h1":
            self._in_h1 = True
            self._current_h1 = []

        if tag_l == "img":
            w_raw = attr_map.get("width", "").strip()
            h_raw = attr_map.get("height", "").strip()
            if w_raw.isdigit() and h_raw.isdigit() and int(w_raw) <= 24 and int(h_raw) <= 24:
                return
            for key in (
                "data-zoom-image",
                "data-large-image",
                "data-original",
                "data-src",
                "data-lazy-src",
                "src",
            ):
                val = attr_map.get(key, "")
                if val:
                    resolved = self._resolve_img(val)
                    if resolved and resolved not in self.img_urls:
                        self.img_urls.append(resolved)
                    break
            else:
                srcset = attr_map.get("srcset", "")
                if srcset:
                    first_entry = srcset.split(",")[0].strip().split()[0]
                    resolved = self._resolve_img(first_entry)
                    if resolved and resolved not in self.img_urls:
                        self.img_urls.append(resolved)
            return

        if tag_l == "br":
            self._text_chunks.append("\n")
            return

        # Table KV tracking
        if tag_l == "tr":
            self._in_tr = True
            self._row_cells = []
        elif tag_l in ("td", "th") and self._in_tr:
            self._in_cell = True
            self._cell_parts = []

        # DL KV tracking
        if tag_l == "dt":
            self._in_dt = True
            self._dt_parts = []
        elif tag_l == "dd":
            self._in_dd = True
            self._dd_parts = []

        # LI KV tracking
        if tag_l == "li":
            self._li_depth += 1
            if self._li_depth == 1:
                self._li_parts = []
                self._li_segments = []
                self._li_segment_tag = None
                self._li_segment_parts = []
        elif self._li_depth == 1 and tag_l in ("span", "strong", "b", "label") and self._li_segment_tag is None:
            self._li_segment_tag = tag_l
            self._li_segment_parts = []

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        if tag_l in _VOID_TAGS:
            return

        if self._skip_stack:
            if tag_l in self._skip_stack:
                while self._skip_stack:
                    popped = self._skip_stack.pop()
                    if popped == tag_l:
                        break
            return

        if tag_l == "title":
            self._in_title = False
            return

        if tag_l == "h1" and self._in_h1:
            self._in_h1 = False
            h1_txt = _norm_ws("".join(self._current_h1))
            if h1_txt:
                self.h1_candidates.append(h1_txt)
            self._current_h1 = []

        # Table cell/row close
        if tag_l in ("td", "th") and self._in_cell:
            self._in_cell = False
            cell_txt = _norm_ws("".join(self._cell_parts))
            self._row_cells.append(cell_txt)
            self._cell_parts = []
        elif tag_l == "tr" and self._in_tr:
            self._in_tr = False
            if len(self._row_cells) == 2:
                _add_kv(self.specs_kv, self._row_cells[0], self._row_cells[1])
            self._row_cells = []

        # DL close
        if tag_l == "dt" and self._in_dt:
            self._in_dt = False
            self._last_dt = _norm_ws("".join(self._dt_parts))
            self._dt_parts = []
        elif tag_l == "dd" and self._in_dd:
            self._in_dd = False
            dd_txt = _norm_ws("".join(self._dd_parts))
            if self._last_dt and dd_txt:
                _add_kv(self.specs_kv, self._last_dt, dd_txt)
            self._last_dt = ""
            self._dd_parts = []

        # LI close
        if self._li_depth == 1 and tag_l == self._li_segment_tag:
            seg_txt = _norm_ws("".join(self._li_segment_parts))
            if seg_txt:
                self._li_segments.append(seg_txt)
            self._li_segment_tag = None
            self._li_segment_parts = []
        elif tag_l == "li" and self._li_depth > 0:
            if self._li_depth == 1:
                full_li = _norm_ws("".join(self._li_parts))
                if len(self._li_segments) == 2:
                    _add_kv(self.specs_kv, self._li_segments[0], self._li_segments[1])
                elif full_li:
                    # Match "Key: Value" without breaking URLs like https://
                    m = re.match(r"^([^:]{2,70}?)\s*:\s*(?!//)(.+)$", full_li)
                    if m:
                        _add_kv(self.specs_kv, m.group(1), m.group(2))
                self._li_parts = []
                self._li_segments = []
            self._li_depth -= 1

        if tag_l in _BLOCK_TAGS:
            self._text_chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if self._is_skipped() or not data:
            return

        if self._in_title:
            self._title_parts.append(data)
            return

        if self._in_h1:
            self._current_h1.append(data)
        if self._in_cell:
            self._cell_parts.append(data)
        if self._in_dt:
            self._dt_parts.append(data)
        if self._in_dd:
            self._dd_parts.append(data)
        if self._li_depth >= 1:
            self._li_parts.append(data)
            if self._li_segment_tag is not None:
                self._li_segment_parts.append(data)

        self._text_chunks.append(data)

    @property
    def title_tag(self) -> str:
        return _norm_ws("".join(self._title_parts))

    @property
    def cleaned_text(self) -> str:
        raw = html.unescape("".join(self._text_chunks))
        lines: list[str] = []
        prev_line = ""
        for line in raw.splitlines():
            clean_line = re.sub(r"[ \t\r\f\v]+", " ", line).strip()
            if clean_line and clean_line != prev_line:
                lines.append(clean_line)
                prev_line = clean_line
        return "\n".join(lines)


def _select_title(parser: _ProductHTMLParser) -> str:
    for cand in parser.h1_candidates:
        if len(cand) >= 4:
            return cand
    if parser.og_title:
        return parser.og_title
    if parser.title_tag:
        return parser.title_tag
    return parser.h1_candidates[0] if parser.h1_candidates else ""


def _extract_price_hints(
    text: str,
    title: str,
    meta_amount: str,
    meta_currency: str,
) -> list[str]:
    hints: list[str] = []
    seen: set[str] = set()

    if meta_amount:
        meta_str = f"{meta_amount} {meta_currency}".strip() if meta_currency else meta_amount
        hints.append(meta_str)
        seen.add(meta_str.lower())

    for src in (title, text):
        for m in _PRICE_HINT_RE.finditer(src):
            val = re.sub(r"\s+", " ", m.group(0)).strip()
            key = val.lower()
            if val and key not in seen:
                seen.add(key)
                hints.append(val)
                if len(hints) >= 12:
                    return hints
    return hints


def _extract_shipping_hints(text: str) -> list[str]:
    hints: list[str] = []
    seen: set[str] = set()

    for line in text.splitlines():
        for clause in re.split(r"[;|•]+", line):
            c = clause.strip()
            if not c or len(c) > 180:
                continue
            if _SHIPPING_HINT_RE.search(c):
                key = c.lower()
                if key not in seen:
                    seen.add(key)
                    hints.append(c)
                    if len(hints) >= 10:
                        return hints
    return hints


def _truncate_text(text: str, max_chars: int) -> str:
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text
    if max_chars <= 3:
        return text[:max_chars]
    cutoff = max_chars - 3
    snippet = text[:cutoff]
    last_space = snippet.rfind(" ")
    if last_space >= int(cutoff * 0.75):
        snippet = snippet[:last_space]
    return snippet.rstrip() + "..."


def _detect_traps(title: str, full_text: str, specs_kv: dict[str, str]) -> list[str]:
    specs_text = " ".join(f"{k}: {v}" for k, v in specs_kv.items())
    combined = f"{title}\n{specs_text}\n{full_text}"
    title_low = (title or "").lower()
    combined_low = combined.lower()

    flags: list[str] = []

    # 1. voltage_110v_only
    explicit_110_only = re.search(
        r"(?:"
        r"\b110\s*v\s*only\b|\b120\s*v\s*only\b|\bonly\s*110\s*v\b"
        r"|\bnot\s+(?:for\s+)?220\s*v\b|\bnot\s+220\s*[-/]?\s*240\s*v\b"
        r"|тільки\s+110\s*[вv]|только\s+110\s*[вv]"
        r")",
        combined_low,
    )
    has_110v = re.search(r"\b(?:ac\s*)?1[12]0\s*(?:[-/]\s*120\s*)?[vв]\b", combined_low)
    has_universal_or_220v = re.search(
        r"(?:100|110)\s*[-~/–]\s*(?:220|230|240)\s*[vв]\b|\b2[234]0\s*[vв]\b",
        combined_low,
    )
    if explicit_110_only or (has_110v and not has_universal_or_220v):
        flags.append("voltage_110v_only")

    # 2. us_plug
    if re.search(
        r"(?:"
        r"\bus[\s\-_]*plug\b"
        r"|\bplug(?:\s*type)?\s*[:\-]\s*us\b"
        r"|\bamerican\s+plug\b"
        r"|\btype\s+[ab]\s+plug\b"
        r"|\bnema\s*[15]-15\b"
        r"|американськ\w*\s+вилк\w*"
        r"|американск\w*\s+вилк\w*"
        r"|вилка\s+сша"
        r")",
        combined_low,
    ):
        flags.append("us_plug")

    # 3. privacy_filter
    title_has_privacy = bool(
        re.search(r"\bprivacy\b", title_low) and not re.search(r"\bprivacy\s+policy\b", title_low)
    )
    text_has_privacy = bool(
        re.search(
            r"(?:"
            r"\bprivacy\s+(?:screen|filter|protector|glass|film|shield|guard|display|panel)\b"
            r"|\b(?:anti[\s\-]?spy|anti[\s\-]?peep\w*|peep[\s\-]?proof)\b"
            r"|антишпигун\w*|антишпион\w*|blickschutz\w*"
            r"|приватн\w*\s+(?:скл[оа]|плівк\w*|фільтр\w*)"
            r"|фільтр\s+приватност\w*|фильтр\s+приватности"
            r"|захист\s+від\s+підглядан\w*|защит\w+\s+от\s+подглядыван\w*"
            r")",
            combined_low,
        )
    )
    if title_has_privacy or text_has_privacy:
        flags.append("privacy_filter")

    # 4. camera_lens_only
    if re.search(
        r"(?:"
        r"\bcamera\s+(?:lens\s+)?(?:protector|glass|film|cover|shield|guard|ring|only)\b"
        r"|\blens\s+(?:protector|film|guard|cover|only)\b"
        r"|скл[оа]\s+(?:на|для)\s+камер\w*"
        r"|стекл[оа]\s+(?:на|для)\s+камер\w*"
        r"|плівк\w*\s+(?:на|для)\s+камер\w*"
        r"|захист\s+камер\w*|защита\s+камер\w*"
        r"|szkło\s+na\s+aparat|kamera\s+schutzglas"
        r")",
        combined_low,
    ):
        flags.append("camera_lens_only")

    # 5. accessory_or_part_only
    if re.search(
        r"(?:"
        r"\b(?:welding\s+pen|spot\s+welder\s+pen|pen|handle|tip|nozzle|probe|blade|case|cover|stand|mount|bracket|dock|cable|charger|adapter|strap|band|remote|shell|housing|body|tool|unit|host|box)\s+only\b"
        r"|\bonly\s+(?:welding\s+pen|handle|case|cover|stand|cable|charger|adapter|shell|box)\b"
        r"|\b(?:bare\s+tool|solo|sologer[aä]t|ohne\s+akku|bez\s+akumulatora)\b"
        r"|\b(?:replacement|spare)\s+(?:part|tip|cable|handle|pen|shell|housing|screen|fan|nozzle|probe)\b"
        r"|\bfor\s+parts\b"
        r"|без\s+(?:акумулятора|акб|батареї|зарядного)"
        r"|тільки\s+(?:ручка|чохол|кабель|жало|насадка)"
        r"|только\s+(?:ручка|чехол|кабель|жало|насадка)"
        r"|на\s+запчастини|по\s+запчастям"
        r")",
        combined_low,
    ):
        flags.append("accessory_or_part_only")

    # 6. single_item_pack
    if re.search(
        r"(?:"
        r"\b1\s*(?:pc|pcs|piece|pack|unit|шт\.?|штук\w*)\b"
        r"|\b(?:single|1)[\s\-]*(?:pack|piece|pc|item)\b"
        r"|(?:sold|priced)\s+(?:individually|per\s+piece|singly)"
        r"|(?:ціна|цена)\s+за\s+1\s*(?:шт|од|штуку)?"
        r"|поштучно"
        r")",
        combined_low,
    ):
        flags.append("single_item_pack")

    # 7. used_or_refurbished
    if re.search(
        r"(?:"
        r"\b(?:refurbished|seller\s+refurbished|manufacturer\s+refurbished|renewed|pre[\s\-]?owned|second[\s\-]?hand|open[\s\-]?box|reconditioned|recertified|b[\s\-]?stock|demo\s+unit|display\s+unit)\b"
        r"|\bcondition\s*[:\-]\s*(?:used|refurbished|renewed|pre[\s\-]?owned|open\s*box|good|acceptable|б/[ув]|вживан\w*)"
        r"|(?<!can be )(?<!widely )(?<!commonly )(?<!is )(?<!are )(?<!was )(?<!be )\bused\b(?!\s+(?:for|to|in|as|with|by|during|when|on|at))"
        r"|\bб\s*/\s*[ув]\b"
        r"|вживан\w*|відновлен\w*|восстановлен\w*|уцінк\w*|уценк\w*"
        r"|\b(?:gebraucht|generalüberholt|używan\w*|odnowion\w*|powystawow\w*)\b"
        r")",
        combined_low,
    ):
        flags.append("used_or_refurbished")

    # 8. battery_powered_not_mains
    has_dual_power = bool(
        re.search(
            r"\b(?:mains|ac)\s*(?:and|&|or|/)\s*battery\b|від\s+мережі\s+(?:та|і)\s+акумулятора",
            combined_low,
        )
    )
    if not has_dual_power and re.search(
        r"(?:"
        r"\bbattery[\s\-]*(?:powered|operated|only)\b"
        r"|\bruns\s+on\s+(?:aa|aaa|batteries)\b"
        r"|\brequires\s+(?:\d+\s+)?(?:aa|aaa)\s+batteries\b"
        r"|\b(?:not\s+mains\s+powered|no\s+ac\s+adapter|cordless\s+only|usb\s+powered\s+only)\b"
        r"|живлення\s+від\s+батарей\w*|питание\s+от\s+батаре\w*|на\s+батарейках"
        r"|не\s+від\s+мережі|без\s+мережевого\s+живлення|тільки\s+від\s+батаре\w*|только\s+от\s+батаре\w*"
        r"|\b(?:akku[\-\s]?betrieb|batteriebetrieben)\b"
        r")",
        combined_low,
    ):
        flags.append("battery_powered_not_mains")

    return flags


def clean_product_html(
    html_text: str,
    url: str = "",
    max_desc_chars: int = 1500,
) -> CleanedProductPage:
    """
    Pure-Python product page cleaner using stdlib html.parser + regex.
    Strips boilerplate/scripts/nav/footer/cookie banners, extracts title, images,
    key-value specs, price & shipping hints, concise text excerpt, and practical trap flags.
    """
    raw_html = html_text or ""
    parser = _ProductHTMLParser(base_url=url)
    parser.feed(raw_html)
    parser.close()

    title = _select_title(parser)
    cleaned_text = parser.cleaned_text
    if not cleaned_text and parser.meta_description:
        cleaned_text = parser.meta_description

    image_urls: list[str] = []
    for img in parser.og_images + parser.img_urls:
        if img not in image_urls:
            image_urls.append(img)

    price_hints = _extract_price_hints(
        cleaned_text,
        title,
        parser.meta_price_amount,
        parser.meta_price_currency,
    )
    shipping_hints = _extract_shipping_hints(cleaned_text)
    detected_flags = _detect_traps(title, cleaned_text, parser.specs_kv)

    excerpt = _truncate_text(cleaned_text, max_desc_chars)

    return CleanedProductPage(
        url=url,
        title=title,
        description_excerpt=excerpt,
        specs_kv=parser.specs_kv,
        price_hints=price_hints,
        shipping_hints=shipping_hints,
        detected_flags=detected_flags,
        image_urls=image_urls,
        char_count=len(excerpt),
    )
