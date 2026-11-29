"""
Clean product_name and derive brand / model from messy marketplace titles.

    from product_parser import parse_product
    name, brand, model = parse_product(raw_name, category_name="TVs")
"""
import re
import sys
import unicodedata
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.cleaning.rules_loader import load_rules, resolve_category_correction
from src.config import get_category_id_to_name_safe as get_category_id_to_name
from src.config import get_category_name_to_id_safe as get_category_name_to_id

_RULES = load_rules()
_PARSER_RULES = _RULES["parser"]

BRANDS = list(_PARSER_RULES["brands"])
BRAND_ALIASES = dict(_PARSER_RULES["brand_aliases"])
HINT_JUNK = set(_PARSER_RULES["hint_junk"])
_CANON = {b.lower(): b for b in BRANDS}
_CANON.update(BRAND_ALIASES)
BRAND_PATTERNS = dict(_PARSER_RULES["brand_patterns"])
_NO_SEARCH = set(_PARSER_RULES["no_search_aliases"])
WEAK_BRANDS = set(_PARSER_RULES["weak_brands"])
_SEARCH = [(b, b) for b in BRANDS] + [
    (a, c) for a, c in BRAND_ALIASES.items()
    if a not in _NO_SEARCH and a not in {b.lower() for b in BRANDS}
]
PLATFORM_BRANDS = set(_PARSER_RULES["platform_brands"])
LINES = [tuple(pair) for pair in _PARSER_RULES["line_to_brand"]]
_HIGH_CONFIDENCE_LINES = [tuple(pair) for pair in _PARSER_RULES["high_confidence_brand_lines"]]

GENERIC = set(_PARSER_RULES["generic_words"])
COLORS = set(_PARSER_RULES["colors"])
_STOP_BRAND = GENERIC | COLORS | set(_PARSER_RULES["stop_brand_extra"])
NOT_A_BRAND = set(_PARSER_RULES["not_a_brand"])
_BAD = _STOP_BRAND | NOT_A_BRAND

PLATFORM_HOLDERS = set(_PARSER_RULES["platform_holders"])
GAME_PUBLISHERS = [tuple(pair) for pair in _PARSER_RULES["game_publishers"]]
_PLATFORM_TAIL = re.compile(r"(?i)[\s(\[-]\s*(?:ps[2345]|psp|xbox(?:\s+(?:one|series\s*[xs]|360))?|(?:nintendo\s+)?switch(?:\s*2)?)"
                            r"\)?(?:\s+(?:fr|fra|vf|pal|eur|eu))?\s*$")
_HARDWARE_WORDS = re.compile(r"(?i)\b(?:manettes?|joy-?con|controller|console|dock|chargeur|c[âa]bles?|support|casque|volant|station|"
                             r"[ée]tui|housse|coque|adaptateur|batterie|clavier|souris|tapis|pack|cam[ée]ra|grip|poign[ée]e|stick|"
                             r"gamepad|hub|carte|abonnement|ps\s?plus|dualsense|dualshock|joystick|pad|kit|prot[eè]ge|film|skin|"
                             r"[ée]cran|disque|lecteur|ventilateur|sac)\b")


def is_game_title(name: str, category: str = "") -> bool:
    """A game disc/cartridge: Gaming category, title ends with a platform tag, no accessory word in it."""
    return category in ("Gaming", "") and bool(_PLATFORM_TAIL.search(name)) and not _HARDWARE_WORDS.search(name)


def game_brand(name: str, brand: str) -> str:
    for pat, publisher in GAME_PUBLISHERS:
        if re.search(pat, name, re.I):
            return publisher
    # a real third-party brand that is actually written in the title (e.g. KontrolFreek) is kept
    if brand.lower() not in PLATFORM_HOLDERS and brand != "Unknown" and re.search(r"(?<!\w)" + re.escape(brand) + r"(?!\w)", name, re.I):
        return brand
    return "Unknown"                      # publisher not known: better empty than "Sony" / "Pearl" / "Arun"
_COLOR_WORDS = (r"silver|green|blue|gold|orange|white|black|violet|lavender|pistachio|cyan|sunset|aurora|"
                r"sapphire|olive|amber|twilight|pop|awesome|dark|classic|titanium|purple|pink|red|yellow|gr[ae]y|"
                r"midnight|starlight|natural|desert|cosmic|noir|blanc|gris|rouge|bleu|vert|jaune|rose|mauve|argent|or")

_SPEC_STOP = re.compile(
    r"""(?ix)
    \s[-]\s | [,(\[|] |
    \s(?:intel|amd|core|ryzen|celeron|athlon|snapdragon|mediatek|processeur|i[3579][\s-]|ultra\s\d) |
    \s\d{1,3}(?:[.,]\d)?(?:\s?"|\s?(?:pouces?|po|inch)\b) | (?<=\w)/(?=\w{5,}) |
    \s\d+\s?(?:go|gb|to|tb)\b | \s\d+\s?\+\s?\d+ | \s\d+\s?g(?:/|\b) | \s\d+\s?ssd | \s\d+en\d+ | \s3-en-1 |
    \sw1[01]\b | \s(?:rtx|gtx)\b | \smfp\b | \s\d+\s?mm\b | \s\d[\d ]*pages | \s\d+\s?ppm | \s\d+x\d+ | \s\d+-en-\d+ | \s\d+\s?[eè]me\b | \s[gG][ée]n\b | \s\d+(?:st|nd|rd|th)\b | -(?=(?:core|ram|hdd|ssd|intel|amd|i[3579])\b) | \s/\s | \s(?:neuf|renewed|reconditionn[ée]s?|occasion|remis|gaming\s+laptop|gamer)\b | \s(?:r[ée]servoirs?|rèservoires|wireless|tout-en-un|jet|rechargeables?|st[ée]r[ée]o)\b |
    \s(?:full\s?hd|fhd|uhd|hd\b|4k|8k|qled|mini\s?led|oled|led\b|android|google\s+tv|tizen|wifi|wi-fi|bluetooth|
        windows|smartphone|ordinateur|écran|ecran|imprimante|multifonction|monochrome|laser|couleur|compatible|
        pour|avec|""" + _COLOR_WORDS + r""")\b
    """
)
_CODE = re.compile(r"(?<![\w.])(?=[A-Za-z0-9\-.+]*\d)(?=[A-Za-z0-9\-.+]*[A-Za-z])[A-Za-z0-9][A-Za-z0-9\-.+]{2,}(?![\w])")
_CODE_DENY = re.compile(
    r"(?i)^(?:\d+(?:[.,]\d+)?(?:go|gb|to|tb|g|k|hz|w|mm|cm|m|mah|ppm|ppp|fhd|uhd|p|v|a|va|mp|ghz|mhz|dpi|ml|kg|pages)"
    r"|(?:ps|xbox|dc|usb|hdr|dvb|rj|win|w1|ddr|lpddr|wifi|bt|ac|dp|3ds|dsi|2ds|ip|hdmi|rgb|i[3579]|rtx|gtx)\d.*"
    r"|\d+x\d+(?:x\d+)?|\d+\+\d+.*|\d+g/\d+g|\d+[.,]\d+|\d{1,2}[a-z]|[a-z]\d{1,2}|2en1|3en1|3-en-1|2-en-1|v\d{1,2}pro?|3ds|2ds|dsi|\d+v(?:/\d+a)?|t2/s2|(?:dvb|hdr)[-\d].*|i[3579]-\d+\w*)$"
)
_ACRONYMS = set(_PARSER_RULES["acronyms"])
_SMALL = set(_PARSER_RULES["small_words"])
_WORD = r"[A-Za-zÀ-ÿ][\w'-]+"


def fix_mojibake(text: str) -> str:
    """Fix mojibake (double-encoded UTF-8 as Latin-1/CP1252) like Ã©, Ã¨, Ã , etc."""
    if not text or not isinstance(text, str):
        return "" if text is None else str(text)

    if not any(c in text for c in ("Ã", "Â", "â", "Å")):
        return text

    # Try standard round-trip decode
    for enc in ("cp1252", "latin1"):
        try:
            candidate = text.encode(enc).decode("utf-8")
            if "Ã" not in candidate and "Â" not in candidate:
                return candidate
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass

    # Direct mapping fallback for mixed / partial mojibake
    mojibake_map = _PARSER_RULES["mojibake_map"]
    for bad, good in mojibake_map.items():
        if bad in text:
            text = text.replace(bad, good)
    return text


def is_laptop(text: str) -> bool:
    """Check if the text represents an actual laptop PC rather than a standalone accessory."""
    s = fix_mojibake(text or "").lower()
    # Check for accessories that are purely for laptops
    is_pure_accessory = bool(
        re.search(r"^(?:sac|sacoche|housse|backpack|sleeve|étui|etui|support|refroidisseur|chargeur|adaptateur|batterie|clavier|souris|tapis|ecran\s+de\s+protection|coque)\s+(?:pour|de|compatible)\b", s)
        or re.search(r"\b(?:sacoche|housse|backpack|sleeve)\s+pour\s+(?:pc|ordinateur|laptop)\b", s)
    )
    if is_pure_accessory:
        return False

    has_cpu = bool(re.search(r"\b(?:core\s*i[3579]|i[3579][-–\s]*\d{3,5}|ryzen\s*[3579]|celeron|pentium|m[1-5]\s*(?:pro|max)?|ultra\s*[579])\b", s, re.I))
    has_laptop_line = bool(re.search(r"\b(?:thinkpad|probook|latitude|elitebook|macbook|ideapad|vivobook|zenbook|yoga|pavilion|envy|spectre|expertbook|vostro|aspire|swift|tuf|victus|omen|loq|xps|precision|lifebook)\b", s, re.I))
    has_laptop_word = bool(re.search(r"\b(?:pc\s*portable|ordinateur\s*portable|laptop|notebook|ultrabook)\b", s, re.I))
    has_ram_storage = bool(re.search(r"\b\d+\s*(?:go|gb)\s*(?:ram|\+|ssd|hdd)", s, re.I))

    if (has_laptop_line or has_laptop_word) and (has_cpu or has_ram_storage or has_laptop_line):
        return True
    if has_cpu and has_ram_storage:
        return True
    return False


PRODUCT_CASE = dict(_PARSER_RULES["product_case"])


def clean_name(raw: str) -> str:
    s = fix_mojibake(raw or "")
    s = unicodedata.normalize("NFC", s)
    s = (s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"').replace("″", '"')
          .replace("′", "'").replace("''", '"').replace("\u00a0", " ")
          .replace("®", "").replace("™", "").replace("©", ""))
    s = re.sub(r"[‐‑‒–—―]", "-", s)                 # every dash type -> "-"
    s = re.sub(r"\?{2,}", " ", s)                   # '????' = lost non-latin chars in the scrape
    s = re.sub(r"\s*\|+\s*", " ", s)                # "|NOIR|" artefacts
    s = re.sub(r"\s+-\s+|\s+-(?=\S)|(?<=\S)-\s+", " - ", s) if re.search(r"\s-|-\s", s) else s
    s = re.sub(r"\s+,", ",", s)
    s = re.sub(r"\s+", " ", s).strip(" -,;:.")
    letters = [c for c in s if c.isalpha() and c.isascii()]
    if letters and sum(c.isupper() for c in letters) / len(letters) > 0.7:
        s = _smart_title(s)
    s = re.sub(r"(?i)\b([A-Za-zÀ-ÿ][\w]+)\s+\1\b", r"\1", s)      # "Asus Asus Vivobook" -> "Asus Vivobook"
    for wrong, right in PRODUCT_CASE.items():
        s = re.sub(r"(?<!\w)" + wrong + r"(?!\w)", right, s, flags=re.I)
    return s


def _smart_title(s: str) -> str:
    out = []
    for i, tok in enumerate(s.split(" ")):
        core = tok.strip(",.;:()")
        low = core.lower()
        if low in _CANON:
            out.append(tok.replace(core, _CANON[low]))
        elif low in _ACRONYMS:
            out.append(tok.replace(core, core.upper()))
        elif re.fullmatch(r"[iI][3579]", core):
            out.append(tok.replace(core, core.lower()))
        elif any(ch.isdigit() for ch in tok):
            out.append(tok)
        elif low in _SMALL and i > 0:
            out.append(tok.lower())
        else:
            out.append(tok[:1].upper() + tok[1:].lower())
    return " ".join(out)


def _head(s: str) -> str:
    m = re.search(r"\b(?:pour|compatibles?|for)\b", s, re.I)
    h = s[:m.start()].strip() if m else s
    return h if len(h) >= 4 else s


def _strip_generic(tokens):
    i = 0
    while i < len(tokens) and (tokens[i].lower().strip(",.") in _BAD
                               or not re.search(r"[A-Za-z]", tokens[i]) or re.fullmatch(r"\d+", tokens[i])):
        i += 1
    return tokens[i:]


def _canon(w):
    return _CANON.get(w.lower(), w)


def clean_hint(hint, name: str = "") -> str:
    """Use the scraper's own brand column only when it really looks like a brand."""
    h = str(hint or "").strip()
    if not h or h.lower() in {"nan", "none", "unknown"} or h.lower() in HINT_JUNK:
        return ""
    if re.fullmatch(r"[\d\W]+", h) or not re.search(r"[A-Za-zÀ-ÿ]", h):
        return ""
    if h.lower() in _BAD and h.lower() != "generic":
        return ""
    if h.lower() in _CANON:
        return _CANON[h.lower()]
    if name and h.lower() not in _head(name).lower() and h.lower() in name.lower():
        return ""                                         # only mentioned as "compatible with ..."
    if name and name.lower().startswith(h.lower()):      # scraper just took the first word -> not trustworthy
        return ""
    return h.upper() if (h.isupper() and len(h) <= 3) else h.title() if (h.isupper() or h.islower()) else h


def detect_brand(name: str, hint: str = "", category: str = "") -> str:
    m = re.search(r"\bmarque\s+(" + _WORD + ")", name, re.I)
    if m:
        return _canon(m.group(1)) if m.group(1).lower() in _CANON else m.group(1).title()

    # High-confidence product line brand rules (overrides misleading bundle hints)
    n_low = name.lower()
    for pat, resolved_brand in _HIGH_CONFIDENCE_LINES:
        if re.search(pat, n_low):
            return resolved_brand

    head = _head(name)

    # 1. known brand, earliest occurrence in the head
    best, platform, weak = None, None, None
    for term, canon in _SEARCH:
        mm = re.search(r"(?<!\w)(?:" + BRAND_PATTERNS.get(term, re.escape(term)) + r")(?!\w)", head, re.I)
        if not mm:
            continue
        if canon.lower() in PLATFORM_BRANDS and mm.start() > 1:
            platform = platform or canon
            continue
        if canon.lower() in WEAK_BRANDS:
            if mm.start() <= 1:
                weak = weak or canon
            continue
        if best is None or mm.start() < best[0]:
            best = (mm.start(), _CANON.get(canon.lower(), canon) if canon.lower() in ("redmi", "poco") else canon)
    if best:
        if best[0] > 12:                       # brand only mentioned deep in the title: trust the scraper's own brand if valid
            h0 = clean_hint(hint, name)
            if h0 and h0 != best[1]:
                return h0
        return best[1]

    # 2. product line -> brand (head only, so "compatible iPhone" does not count)
    if re.match(r"(?i)macbook", name):
        return "Apple"
    for pat, b in LINES:
        if re.search(pat, head, re.I):
            return b

    # 2b. Trailing brand segment after ' - ': e.g. 'Support ... pour Xbox Series X - Miraz' -> Miraz
    full_segs = [x.strip() for x in re.split(r"\s-\s", name) if x.strip()]
    if len(full_segs) >= 2:
        last_seg = full_segs[-1].strip(",.()\"")
        last_toks = last_seg.split()
        if 1 <= len(last_toks) <= 2:
            cand = last_toks[0].lower()
            if cand in _CANON and cand not in _BAD and cand not in PLATFORM_HOLDERS:
                return _CANON[cand]

    h = clean_hint(hint, name)
    if h:
        return h
    if weak:
        return weak

    # 3. "Type - BRAND - specs" / "BRAND - Type" / "Type ... - BRAND" (ALL-CAPS only)
    segs = [x.strip() for x in re.split(r"\s-\s", head) if x.strip()]
    if len(segs) >= 2:
        first_clean = _strip_generic(segs[0].split())
        if not first_clean:
            w = segs[1].split()
            cand = w[0].strip(",") if w else ""
            if re.fullmatch(_WORD, cand) and not any(c.isdigit() for c in cand) and cand.lower() not in _BAD:
                return _canon(cand)
        elif len(segs[0].split()) == 1 and re.fullmatch(_WORD, first_clean[0]) \
                and first_clean[0].lower() not in _BAD:
            return _canon(first_clean[0])
        last = segs[-1].split()
        if 1 <= len(last) <= 2 and re.fullmatch(_WORD, last[0]) and last[0].isupper() \
                and last[0].lower() not in _BAD and not any(c.isdigit() for c in last[0]):
            return _canon(last[0])

    # 4. brand-first titles: "Daiko TV ...", "Gainscha Imprimante ..."
    toks = head.replace(" - ", " ").split()
    if len(toks) >= 2 and re.fullmatch(_WORD, toks[0]) and toks[0].lower() not in _BAD \
            and len(toks[0]) >= 3 and toks[1].lower().strip(",.") in (GENERIC | {"tv"}):
        return _canon(toks[0])

    # 5. an ALL-CAPS word that is not an acronym / generic
    for t in head.split():
        t = t.strip(",.()\"")
        if t.isupper() and t.isalpha() and len(t) >= 3 and t.lower() not in _BAD \
                and t.lower() not in _ACRONYMS:
            return _canon(t)

    if platform:
        return platform

    # 6. Generic unbranded fallback for accessories / cables / adapters
    GENERIC_STARTERS = tuple(_PARSER_RULES["generic_starters"])
    h_low = head.lower().strip()
    if (
        any(h_low.startswith(p) for p in GENERIC_STARTERS)
        or re.match(r"^\d{2}\s*(?:\"|\s*(?:smart\s+tv|hd\b|qled|led|tv\b|téléviseur))", h_low)
        or category in ("Computer Accessories", "Computer Components")
    ):
        return "Generic"

    return "Unknown"


def _pick_code(name: str, brand: str):
    for c in _CODE.findall(name):
        c = c.strip(".-/")
        if len(c) < 3 or _CODE_DENY.match(c) or c.lower() == brand.lower() or re.fullmatch(r"\d{4}", c):
            continue
        return c
    return ""


BRAND_VARIANTS = dict(_PARSER_RULES["brand_variants"])


def detect_model(name: str, brand: str, category: str = "") -> str:
    code = _pick_code(name, brand)
    if category == "TVs":                    # TVs: the model IS the reference code
        return code

    # Special handling for GPUs / Graphic Cards in Computer Components / Gaming:
    gpu_match = re.search(r'\b((?:RTX|GTX|RX|Radeon\s+RX)\s*\d{3,4}(?:\s*(?:Ti|Super|XT|XTX))?)\b', name, re.I)
    if gpu_match and (category in ("Computer Components", "Gaming") or "carte" in name.lower() or "geforce" in name.lower() or "radeon" in name.lower()):
        base_gpu = gpu_match.group(1).upper()
        after_gpu = name[gpu_match.end():]
        series_m = re.search(r'^\s*(?:[A-Za-z0-9\-]+\s*){0,2}(?:Ventus|StormX|Eagle|Gaming\s*X|TUF|Dual|Windforce|Aero|Ghost|Twin\s*Edge|Pulse|Nitro|Fighter|Hellhound|Swift|Speedster|Shadow|Armor|Gaming|OC)\b(?:\s*(?:2X|3X|V\d|OC))?', after_gpu, re.I)
        if series_m and series_m.group(0).strip():
            cleaned_series = re.sub(r'\b\d+\s*(?:go|gb|g)\b', '', series_m.group(0), flags=re.I).strip()
            if cleaned_series:
                return f"{base_gpu} {cleaned_series}"
        return base_gpu

    # Special handling for Pre-built Desktop Gaming PCs:
    if category == "Desktop Computers" and brand in ("NextLevelPC", "Setup Game", "SG", "Nova", "Generic", "Unknown"):
        cfg_m = re.search(r'\b((?:(?:AMD\s+)?Ryzen\s+\d\s+\d{4}[A-Z]*|(?:Intel\s+)?Core\s+i[3579](?:-\d+[A-Z]*)?)\s+(?:RTX|GTX|RX|Radeon)\s*\d{3,4}(?:\s*(?:Ti|Super|XT))?)\b', name, re.I)
        if cfg_m:
            return cfg_m.group(1).strip()

    # Special handling for Sony Gaming Controllers:
    if brand == "Sony" and category == "Gaming":
        if re.search(r"\bdualsense\s+edge\b", name, re.I):
            return "DualSense Edge"
        if re.search(r"\bdualsense\b", name, re.I):
            return "DualSense"
        if re.search(r"\bdualshock\s*4\b", name, re.I):
            return "DualShock 4"

    s = re.sub(r"(?i)smart\s+tank", "Smart-Tank", name)
    if brand and brand not in ("Unknown", "Generic"):
        pat = BRAND_VARIANTS.get(brand, re.escape(brand))
        s = re.sub(r"(?<!\w)(?:" + pat + r")(?!\w)", " ", s, flags=re.I)
    s = re.sub(r"\b(?:pour|compatibles?|for)\b.*$", "", s, flags=re.I)
    s = re.sub(r"\s+", " ", s).strip(" -,")
    toks = s.split()
    i = 0
    while i < len(toks) and (toks[i].lower().strip(",.") in GENERIC or toks[i] in {"-", "&", "+"}
                             or toks[i].endswith("-") and len(toks[i]) <= 2):
        i += 1
    rest = " ".join(toks[i:])
    m = _SPEC_STOP.search(" " + rest)
    model = (" " + rest)[:m.start()].strip() if m else rest
    model = model.replace("Smart-Tank", "Smart Tank")
    words = model.split()
    # model names don't contain plain lowercase French words: cut at the first one
    for k, w in enumerate(words):
        if k > 0 and re.fullmatch(r"[a-zà-ÿ]+", w):
            words = words[:k]
            break
    while words and (words[-1].lower() in GENERIC or words[-1].lower() in COLORS or words[-1] in {"-", "+", "&"}):
        words.pop()
    model = " ".join(words).strip(" -,.")
    if brand in {"Redmi", "Poco"} and model and not model.lower().startswith(brand.lower()):
        model = f"{brand} {model}"

    words = model.split()
    # Normalize model tokens
    model = re.sub(r"(?i)\bGalaxy\s*S(\d{2})\s*FE\b", r"Galaxy S\1 FE", model)
    model = re.sub(r"(?i)\bGalaxyS(\d{2})\b", r"Galaxy S\1", model)
    model = re.sub(r"(?i)\bReno\s*(\d{1,2})F\b", r"Reno\1 F", model)
    model = re.sub(r"(?i)\s*-\s*Gaming\b", "", model)

    # Preserve laptop generation / model suffixes (e.g. ProBook 650 G5, ThinkPad L13 Gen 2, T480s)
    if (category == "Laptops" or is_laptop(name)) and model:
        gen_m = re.search(r"\b(G[1-9]|Gen\s*\d)\b", name, re.I)
        if gen_m and not re.search(r"\b" + re.escape(gen_m.group(1)) + r"\b", model, re.I):
            model = f"{model} {gen_m.group(1).upper()}"
        if re.search(r"\bT\d{3}s\b", name, re.I) and not model.lower().endswith("s"):
            model = model + "s"

        LAPTOP_CASE = _PARSER_RULES["laptop_case"]
        for k, v in LAPTOP_CASE.items():
            model = re.sub(r"(?i)\b" + k + r"\b", v, model)

    # Discard descriptive French junk words as model names
    JUNK_MODELS = set(_PARSER_RULES["junk_models"])
    if model.lower().strip(" -,.") in JUNK_MODELS:
        model = ""
        words = []

    is_phone_or_tablet = category in ("Smartphones", "Tablets")
    is_valid_phone_num = (
        is_phone_or_tablet
        and words
        and (re.fullmatch(r"\d{1,4}[a-zA-Z]{0,2}", words[0]) is not None)
    )

    junk = (not words
            or (re.fullmatch(r"[a-zà-ÿ]{7,}", words[0]) is not None and re.search(r"(?:eux|ement|ique|iques|able|ants?|ents?|ées?|ions?|ifs?)$", words[0]))
            or (not is_valid_phone_num and category != "Laptops" and all(w.lower() in _STOP_BRAND or re.fullmatch(r"\d{1,3}", w) for w in words))
            or (category == "Laptops" and all(w.lower() in _STOP_BRAND for w in words))
            or (not is_valid_phone_num and category != "Laptops" and re.fullmatch(r"\d+(?:[.,]\d+)?", words[0]) is not None)
            or re.fullmatch(r"(?:\d+(?:[.,]\d+)?\s?[WVAwva]{1,2}\s?/?\s?)+", model) is not None
            or (not is_valid_phone_num and re.fullmatch(r"\d+[a-zA-Z]{1,2}", words[0]) is not None)
            or re.fullmatch(r"(?i)i[3579]-\d+\w*", words[0]) is not None
            or re.search(r"[\u0600-\u06FF]", model) is not None
            or (len(model) <= 2 and not re.search(r"\d", model)))

    if brand in {"Unknown", "Generic"}:
        if code:
            return code
        # For Generic products, extract clean concise product title instead of blank
        # e.g. "Tapis de Souris XXL", "Câble HDMI 5m", "Support Ordinateur Portable"
        c_words = [w for w in name.split() if w.lower() not in ("pour", "avec", "et", "de", "du", "des", "la", "le")][:3]
        return " ".join(c_words) if c_words else ""

    if not model and category == "Laptops":
        cpu_m = re.search(r'\b(Core\s+i[3579]|i[3579]-[\w\d]+|Ryzen\s+[3579]|Ultra\s+\d)\b', name, re.I)
        screen_m = re.search(r'(\d{2}(?:[.,]\d)?)\s*(?:pouces?|"|po\b)', name, re.I)
        parts = []
        if screen_m:
            parts.append(f'{screen_m.group(1)}"')
        if cpu_m:
            parts.append(cpu_m.group(1).title())
        if parts:
            return " ".join(parts)

    if junk or len(words) > 5:
        if code:
            return code
        return "" if junk else " ".join(words[:3])

    return model


def parse_product(raw_name: str, category_name: str = "", brand_hint: str = ""):
    """-> (clean product_name, brand, model)"""
    name = clean_name(raw_name)
    brand = detect_brand(name, brand_hint, category_name)
    if is_game_title(name, category_name):      # game disc/cartridge -> publisher, not Sony/Nintendo/scraper junk
        brand = game_brand(name, brand)
    # "TCL QLED 75T6D TCL": retailer repeats the brand at the end
    if brand != "Unknown":
        name = re.sub(r"\s+" + re.escape(brand) + r"$", "", name, flags=re.I) if re.match(re.escape(brand), name, re.I) else name
    return name, brand, detect_model(name, brand, category_name)


def fix_category(name: str, url: str, current_cat_id=0, current_cat_name: str = ""):
    """
    Auto-correct misassigned categories using product name, URL path, and declarative rules.
    Addresses cross-retailer collector mapping issues using DB/fallback category mappings.
    """
    cat_name_to_id = get_category_name_to_id()
    return resolve_category_correction(
        name=name,
        url=url,
        current_cat_id=current_cat_id,
        current_cat_name=current_cat_name,
        is_laptop_fn=is_laptop,
        cat_name_to_id=cat_name_to_id,
    )


# --------------------------------------------------------------------------- #
# DataFrame / CSV entry points
# --------------------------------------------------------------------------- #
def clean_dataframe(df, name_col="product_name", category_col="category_name", brand_col="brand",
                    model_col="model", use_existing_brand_as_hint=True, keep_raw=False,
                    drop_empty_model=True):
    """Return a copy of df with product_name / brand / model cleaned, categories auto-corrected, and empty models dropped."""
    import pandas as pd
    out = df.copy()

    # 0. Fix mojibake / encoding across all text/object columns
    text_cols = [
        col for col in out.columns
        if pd.api.types.is_object_dtype(out[col]) or pd.api.types.is_string_dtype(out[col])
    ]
    for col in text_cols:
        out[col] = out[col].apply(lambda x: fix_mojibake(x) if isinstance(x, str) else x)

    # 1. Auto-correct misassigned category from product name & URL paths
    if category_col in out:
        has_cat_id = "category_id" in out.columns
        for idx in out.index:
            url = out.at[idx, "product_url"] if "product_url" in out.columns else ""
            pname = str(out.at[idx, name_col] or "")
            cat_name = str(out.at[idx, category_col] or "")
            cat_id = out.at[idx, "category_id"] if has_cat_id else 0
            new_id, new_name = fix_category(pname, url, cat_id, cat_name)
            if new_name != cat_name:
                out.at[idx, category_col] = new_name
                if has_cat_id:
                    out.at[idx, "category_id"] = new_id

    cats = out[category_col] if category_col in out else pd.Series([""] * len(out), index=out.index)
    hints = out[brand_col] if (use_existing_brand_as_hint and brand_col in out) else pd.Series([""] * len(out), index=out.index)

    if keep_raw:
        for c in (name_col, brand_col, model_col):
            if c in out:
                out[c + "_raw"] = out[c]

    parsed = [parse_product(n, c, h) for n, c, h in zip(out[name_col].fillna(""), cats.fillna(""), hints.fillna(""))]
    out[name_col] = [x[0] for x in parsed]
    out[brand_col] = [x[1] for x in parsed]
    out[model_col] = [x[2] for x in parsed]

    # 2. Remove rows with empty model
    if drop_empty_model and model_col in out:
        valid_model_mask = out[model_col].notna() & (out[model_col].astype(str).str.strip() != "")
        out = out[valid_model_mask].reset_index(drop=True)

    return out


def clean_csv(path_in, path_out=None, drop_empty_model=True, **kwargs):
    """Read a scraper CSV, clean it, write <name>_clean.csv (or path_out). Returns the DataFrame."""
    import pandas as pd
    from pathlib import Path
    src = Path(path_in)
    try:
        raw_df = pd.read_csv(src, encoding="utf-8-sig")
    except UnicodeDecodeError:
        raw_df = pd.read_csv(src, encoding="latin1")
    df = clean_dataframe(raw_df, drop_empty_model=drop_empty_model, **kwargs)
    dst = Path(path_out) if path_out else src.with_name(src.stem + "_clean.csv")
    df.to_csv(dst, index=False, encoding="utf-8-sig")
    return df


def clean(data, drop_empty_model=True, **kwargs):
    """Accepts a DataFrame or a CSV path."""
    import pandas as pd
    return clean_dataframe(data, drop_empty_model=drop_empty_model, **kwargs) if isinstance(data, pd.DataFrame) else clean_csv(data, drop_empty_model=drop_empty_model, **kwargs)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Clean product_name / brand / model in scraper CSVs")
    ap.add_argument("files", nargs="+")
    ap.add_argument("-o", "--output", help="output path (single input only)")
    ap.add_argument("--no-hint", action="store_true", help="ignore the existing brand column")
    ap.add_argument("--keep-raw", action="store_true", help="add *_raw columns with the original values")
    a = ap.parse_args()
    for f in a.files:
        d = clean_csv(f, a.output if len(a.files) == 1 else None,
                      use_existing_brand_as_hint=not a.no_hint, keep_raw=a.keep_raw)
        print(f"{f}: {len(d)} rows, {(d['brand'] == 'Unknown').sum()} unknown brands")