"""Job reader: normalize → structured asks → validated mapping text.

Qwen returns asks only (no card names, no prices). Code maps asks to the
rule table. Prices stay in the table.
"""

from __future__ import annotations

import contextvars
import json
import os
import re

import trade_synonyms as _trade_synonyms
import time
import traceback
from dataclasses import dataclass, field
from typing import Any, Optional

from scope_flags import MUD_COATS as _MUD_COATS

# Number words one–twenty plus twenty-one…twenty-nine compounds.
_ONES = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9,
}
_TEENS = {
    "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
}
NUMBER_WORDS = {
    "a": 1, "an": 1, **_ONES, **_TEENS, "twenty": 20,
    "dozen": 12, "half dozen": 6, "half a dozen": 6,
}
for _ones_word, _n in _ONES.items():
    NUMBER_WORDS[f"twenty {_ones_word}"] = 20 + _n
    NUMBER_WORDS[f"twenty-{_ones_word}"] = 20 + _n

_ITEM_SIZE_WORDS = (
    r"counter(?:[\s-]?tops?)?|tops?|backsplash|backslash|oven|sink|"
    r"cabinet|hood|cooktop|cook\s*top|faucet|disposal|vanity"
)
# Product sizes that "N by M" names instead of a room (doors, windows, tile, rugs …); only
# _canonicalize_room_sizes reads this list (review 2026-11-14).
_BY_PRODUCT_WORDS = (
    r"doors?|windows?|tiles?|subway|ceiling|rugs?|mirrors?|panels?|sheets?|planks?|shelf|shelves|"
    r"tubs?|shower|pavers?|mosaic|slab|island|beams?|joists?|studs?|lumber|boards?|openings?|vents?|registers?"
)
_ROOM_WORDS = (
    r"kitchen|bedroom|bath(?:room)?|hallway|hall|room|dining|living|"
    r"office|den|sunroom|family|"
    r"stairwell|stairway|stairs?|br\b|ba\b"
)
_AMP_VOLT = r"(?:-amp|\bamps?\b|\bvolts?\b|\bvac\b|\bvdc\b)"

READER_PROMPT = """You extract structured work asks from a remodeling job description.
Return ONLY JSON. Never name rate-card lines. Never set prices.

Schema:
{"asks":[{"action":"install|replace|remove|rough-in|haul|hang-and-set|paint|demo|rewire|repipe|patch|touch-up|upgrade|circuit","item":"short noun","count":null,"width":null,"height":null,"unit":"in|ft|sf|lf|load|each|amp|null","room":null,"negated":false,"new_location":false}],"living_sf":null,"negations":[]}

Rules:
- action is what the customer asked to do. item is the thing (cabinet boxes, ceiling fan, tub/shower valve, countertop, sink, faucet, disposal, range hood, cooktop, wall oven, backsplash, paint, haul, demolition, drywall hole, water heater, panel, 240v circuit, home-run circuit, appliance).
- count is a number when stated. Number words count.
- width/height/unit: a size typed next to an item. Counter, backsplash, cabinet, oven, sink sizes without inch marks are inches. Room/kitchen/bedroom sizes are feet.
- living_sf is house/living/sf/sq ft area. Never amps, volts, or model sizes (200A is not area).
- negated true when that item is "no X" / "without X" / "nothing torn out".
- new_location true for "no fixture now" / "where there isn't one" / new spot.
- haul of an old appliance is item "appliance" action "haul".
- Paint touch-up is action "touch-up" item "paint".
- Hang/set cabinets or boxes is action "hang-and-set" item "cabinet boxes".
"""

# Model picker "Off": this build reads the scope with code only, no Qwen.
# Set per Streamlit run (a context var, so one session's Off never leaks into
# another session's build). Not an env var: lab stays Qwen-on by default.
_QWEN_OFF: contextvars.ContextVar[bool] = contextvars.ContextVar("job_reader_qwen_off", default=False)


def set_qwen_off(off: bool) -> None:
    """Picker said Off (True) or a model (False) for the builds that follow."""
    _QWEN_OFF.set(bool(off))


def qwen_off() -> bool:
    return bool(_QWEN_OFF.get())


_CACHE: dict[str, "JobRead"] = {}
_CACHE_BY_PREP: dict[str, "JobRead"] = {}
LAST_READ: dict[str, Any] = {"seconds": None, "used_qwen": False, "error": None}


@dataclass
class Ask:
    action: str = ""
    item: str = ""
    count: Optional[float] = None
    width: Optional[float] = None
    height: Optional[float] = None
    unit: Optional[str] = None
    room: Optional[str] = None
    negated: bool = False
    new_location: bool = False

    def key(self) -> tuple:
        return (self.action.lower(), _norm_item(self.item), self.negated)


@dataclass
class JobRead:
    original: str
    normalized: str
    asks: list[Ask] = field(default_factory=list)
    living_sf: Optional[float] = None
    negations: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    text_for_engine: str = ""
    used_qwen: bool = False
    qwen_seconds: Optional[float] = None
    error: Optional[str] = None
    qwen_off: bool = False  # read while the picker said Off


def _norm_item(item: str, context: str = "") -> str:
    t = re.sub(r"[^a-z0-9]+", " ", (item or "").lower()).strip()
    if t == "fan" and context and _bare_fan_means_bath(context):
        return "bath exhaust fan"
    aliases = {
        "cabinets": "cabinet boxes",
        "cabinet": "cabinet boxes",
        "boxes": "cabinet boxes",
        "bx": "cabinet boxes",
        "tops": "countertop",
        "top": "countertop",
        "counters": "countertop",
        "counter tops": "countertop",
        "counter-top": "countertop",
        "backslash": "backsplash",
        "tub shower valve": "tub/shower valve",
        "shower valve": "tub/shower valve",
        "bath valve": "tub/shower valve",
        "tub shower faucet": "tub/shower faucet",
        "shower faucet": "tub/shower faucet",
        "bath faucet": "tub/shower faucet",
        "tub faucet": "tub/shower faucet",
        "fan": "ceiling fan",
        "bath fan": "bath exhaust fan",
        "bathroom fan": "bath exhaust fan",
        "fart fan": "bath exhaust fan",
        "exhaust fan": "bath exhaust fan",
        "vent fan": "bath exhaust fan",
        "vented fan": "bath exhaust fan",
        "vented bath fan": "bath exhaust fan",
        "bath exhaust": "bath exhaust fan",
        "bathroom exhaust": "bath exhaust fan",
        "bathroom exhaust fan": "bath exhaust fan",
        "bath exhaust fan": "bath exhaust fan",
        "garbage disposal": "disposal",
        "hood": "range hood",
        "gas cook top": "cooktop",
        "cook top": "cooktop",
        "old appliance": "appliance",
        "old oven": "appliance",
        "hwh": "water heater",
        "home run": "home-run circuit",
        "home-run": "home-run circuit",
        "home run circuit": "home-run circuit",
        "dedicated circuit": "home-run circuit",
        "cab mount oven": "wall oven",
        "cabinet mount oven": "wall oven",
        "cabinet mounted oven": "wall oven",
        "240 circuit": "240v circuit",
        "240v circuit": "240v circuit",
        "panel upgrade": "panel",
        "200a": "panel",
        "200 amp": "panel",
        "drywall holes": "drywall hole",
        "holes": "drywall hole",
        "dump": "haul",
        "dumpster": "haul",
    }
    return aliases.get(t, t)


def _bare_fan_means_bath(context: str) -> bool:
    """Bare item 'fan' is a bath fan when a bath/exhaust/vent word sits next to fan."""
    try:
        import pricing_engine as _pe
        return _pe._text_has_bath_fan(context or "")
    except Exception:
        return bool(
            re.search(
                r"\b(?:bath(?:room)?|fart|exhaust|vent(?:ed)?)\s+(?:\w+\s+){0,2}fans?\b",
                context or "",
                re.I,
            )
        )


def parse_number_phrase(raw: str) -> Optional[int]:
    t = (raw or "").strip().lower()
    if re.fullmatch(r"\d+", t):
        return int(t)
    return NUMBER_WORDS.get(t)


_FUZZY_MIN_LEN = 5
_VOCAB_CACHE: Optional[set[str]] = None
_ENGLISH_CACHE: Optional[frozenset[str]] = None
_DICT_PATHS = (
    "/usr/share/dict/words",
    "/usr/share/dict/american-english",
)
# Ordinary English in job text. Never rewrite these; they are not misspellings.
_FUZZY_SKIP = frozenset({
    "about", "after", "again", "along", "already", "also", "always", "among",
    "another", "anyone", "anything", "around", "because", "before", "being",
    "between", "coming", "could", "doing", "during", "every", "everything",
    "existing", "first", "going", "having", "included", "inside", "itself",
    "later", "leaving", "little", "making", "never", "nothing", "often",
    "other", "others", "owner", "place", "please", "rather", "really",
    "should", "small", "someone", "something", "staying", "still", "taking",
    "their", "there", "these", "thing", "things", "this", "those", "through",
    "touching", "truck", "under", "until", "using", "where", "which", "while",
    "without", "would", "story", "stories",
    # Round-4 false positives that fired paint/valve/patch/stack/etc.
    "point", "match", "value", "showed", "stock", "picked", "primer", "slides",
    "packed", "finish", "finished", "finishes", "customer", "nothing",
})
# Trade words that must not eat ordinary English via edit distance.
_FUZZY_RISKY_TARGETS = frozenset({
    "paint", "painting", "valve", "patch", "stack", "shower", "prime",
    "packed", "sides", "demo", "demolition",
})
# Explicit wrong pairs seen in wording smoke (even if dict is missing a word).
_FUZZY_BLOCKED_PAIRS = frozenset({
    ("point", "paint"),
    ("match", "patch"),
    ("value", "valve"),
    ("showed", "shower"),
    ("stock", "stack"),
    ("picked", "packed"),
    ("primer", "prime"),
    ("slides", "sides"),
})
# WxH separator: "x", "×", or "by".
_DIM_SEP = r"(?:[x×]|by)"
VAGUE_COUNT_WORDS = ("couple", "few", "some", "several", "handful", "bunch")
COUNT_NEEDED_NOTE = (
    "Load or hole count is needed; couple/few/some/several/handful/bunch is not a quantity."
)
_COUNT_ITEM = (
    r"loads?|runs?|trips?|dump(?:ster)?s?|holes?|boxes|bx|dumpsters?"
)
_COUNT_ADJ = (
    r"(?:(?:small|little|tiny|drywall|dump(?:ster)?|truck|junk|trash|yard)\s+)*"
)
_DEMO_VERB = (
    r"gutting|gutted|\bgut\b|tear(?:ing)?(?:\s+it)?\s+out|"
    r"tear(?:ing)?(?:\s+(?:it|the\s+\w+))?\s+to\s+(?:the\s+)?studs|"
    r"rip(?:ping)?\s+(?:\w+\s+){0,3}out|"
    r"strip(?:ping)?(?:\s+it)?\s+to\s+(?:the\s+)?studs|"
    r"strip(?:ping)?\s+(?:(?:the|a|an)\s+)?(?:room|kitchen|bath(?:room)?|basement|house|home|interior)|"
    r"knock(?:ing)?\s+out|"
    r"demo(?:lition)?"
)
_ROOM_OR_HOUSE = (
    r"kitchen|bath(?:room)?|basement|laundry(?:\s+room)?|room|house|home|interior|to\s+studs"
)
_NO_DEMO_PAT = (
    r"\b(?:no|without|skip(?:ping)?|exclud(?:e|ing))\s+(?:the\s+|any\s+)?demo(?:lition)?\b|"
    r"\b(?:don['’]?t|dont|do\s+not|not)\s+(?:do(?:ing)?|include|want|need)\s+(?:the\s+|any\s+)?(?:demo(?:lition)?|tear[\s-]?out)\b|"
    r"\bdemo(?:lition)?\s+(?:none|excluded|by\s+others?)\b|\bnothing to demo\b|"
    r"\b(?:no|without|skip(?:ping)?|exclud(?:e|ing))\s+(?:the\s+|any\s+)?tear[\s-]?out\b|"
    r"\bnothing torn out\b|\baren'?t tearing|"
    r"\bnothing to rip(?:\s+out)?\b|"
    r"\bclean[\s-]?outs?\s+only\b"
)


def _damerau(a: str, b: str, limit: int) -> int:
    """Damerau-Levenshtein distance, aborting past limit."""
    if a == b:
        return 0
    la, lb = len(a), len(b)
    if abs(la - lb) > limit:
        return limit + 1
    dist: dict[tuple[int, int], int] = {}
    for i in range(-1, la + 1):
        dist[(i, -1)] = i + 1
    for j in range(-1, lb + 1):
        dist[(-1, j)] = j + 1
    for i, ca in enumerate(a):
        row_min = limit + 1
        for j, cb in enumerate(b):
            cost = 0 if ca == cb else 1
            val = min(
                dist[(i - 1, j)] + 1,
                dist[(i, j - 1)] + 1,
                dist[(i - 1, j - 1)] + cost,
            )
            if i and j and ca == b[j - 1] and a[i - 1] == cb:
                val = min(val, dist[(i - 2, j - 2)] + 1)
            dist[(i, j)] = val
            if val < row_min:
                row_min = val
        if row_min > limit:
            return limit + 1
    return dist[(la - 1, lb - 1)]


def _english_words() -> frozenset[str]:
    """System English word list. A real dictionary word is never a typo."""
    global _ENGLISH_CACHE
    if _ENGLISH_CACHE is not None:
        return _ENGLISH_CACHE
    words: set[str] = set()
    for path in _DICT_PATHS:
        try:
            with open(path, encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    w = line.strip().lower()
                    if w.isalpha() and len(w) >= _FUZZY_MIN_LEN:
                        words.add(w)
        except OSError:
            continue
        if words:
            break
    _ENGLISH_CACHE = frozenset(words)
    return _ENGLISH_CACHE


def _reader_vocab() -> set[str]:
    """Canonical whole words from the reader and the rule table. Not misspellings."""
    global _VOCAB_CACHE
    if _VOCAB_CACHE is not None:
        return _VOCAB_CACHE
    words: set[str] = set()

    def add_from(text: str) -> None:
        for w in re.findall(r"[a-z]{5,}", (text or "").lower()):
            words.add(w)

    add_from(READER_PROMPT)
    add_from(_ITEM_SIZE_WORDS)
    add_from(_ROOM_WORDS)
    add_from(_DEMO_VERB)
    try:
        for sample in (
            "cabinets", "cabinet", "boxes", "tops", "counters", "backslash",
            "fan", "hood", "disposal", "faucet", "valve", "oven", "heater",
            "dumpster", "demolition", "drywall", "sheetrock", "circuit",
            "panel", "flooring", "granite", "quartz", "laminate", "shower",
        ):
            add_from(sample)
            add_from(_norm_item(sample))
    except Exception:
        pass
    try:
        import rule_table as _rt
        for row in _rt.load_rows():
            for key in ("line_name", "norm"):
                add_from(str(row.get(key) or ""))
    except Exception:
        pass
    _VOCAB_CACHE = {w for w in words if len(w) >= _FUZZY_MIN_LEN}
    return _VOCAB_CACHE


def _fuzzy_target_ok(src: str, dst: str) -> bool:
    """True when mapping src→dst will not invent a wrong trade category."""
    if (src, dst) in _FUZZY_BLOCKED_PAIRS:
        return False
    if dst not in _FUZZY_RISKY_TARGETS:
        return True
    # Risky trade word: allow transposition misspellings (vavle→valve) and
    # same-stem typos, but not point→paint / value→valve / primer→prime.
    if sorted(src) == sorted(dst):
        return True
    if src.startswith(dst) or dst.startswith(src):
        return False
    if len(src) >= 4 and len(dst) >= 4 and src[:4] == dst[:4]:
        return True
    return False


def _fuzzy_correct_text(text: str) -> str:
    """Map misspelled whole words onto reader/rule-table vocab by small edit distance."""
    vocab = _reader_vocab()
    parts = re.split(r"(\b[a-zA-Z]{5,}\b)", text or "")
    out: list[str] = []
    for part in parts:
        if not re.fullmatch(r"[a-zA-Z]{5,}", part or ""):
            out.append(part)
            continue
        low = part.lower()
        english = _english_words()
        if (
            low in vocab
            or low in NUMBER_WORDS
            or low in _FUZZY_SKIP
            or (english and low in english)
            or (low.endswith("s") and low[:-1] in vocab)
            or (low + "s") in vocab
        ):
            out.append(part)
            continue
        if not english:
            # No system dictionary — do not guess; wrong-category fires are worse
            # than leaving a typo for Qwen / the short allowlist.
            out.append(part)
            continue
        limit = 1 if len(low) < 8 else 2
        scored: list[tuple[int, str]] = []
        for w in vocab:
            if abs(len(w) - len(low)) > limit:
                continue
            if not _fuzzy_target_ok(low, w):
                continue
            d = _damerau(low, w, limit)
            if d <= limit:
                scored.append((d, w))
        if not scored:
            out.append(part)
            continue
        min_d = min(d for d, _ in scored)
        uniq = sorted({w for d, w in scored if d == min_d})
        if len(uniq) > 1:
            same_len = [w for w in uniq if len(w) == len(low)]
            uniq = same_len if len(same_len) == 1 else []
        if len(uniq) == 1:
            fixed = uniq[0]
            if part.isupper():
                out.append(fixed.upper())
            elif part[0].isupper():
                out.append(fixed.capitalize())
            else:
                out.append(fixed)
        else:
            out.append(part)
    return "".join(out)


def trailing_x_count(text: str, item_pat: str) -> Optional[int]:
    """Count after the item: ``x2``, ``x 2``, or ``×2``, with up to two words between.

 ``toilet set x2`` is 2. A length after the number (``x2 ft``) is not a count.
 """
    from job_counts import strip_size_pairs as _strip_sizes

    src = _strip_sizes(text or "")
    item = item_pat or _COUNT_ITEM
    tok = NUMBER_WORDS_TOKEN()
    adj = _COUNT_ADJ
    match = re.search(
        rf"{adj}(?:{item})(?:\s+[A-Za-z]+){{0,2}}\s*[x×]\s*({tok})\b",
        src,
        re.I,
    )
    if not match:
        return None
    span_after = src[match.end(): match.end() + 8]
    if re.match(r"\s*(?:ft|feet|foot|inches?\b|[\"”])", span_after, re.I):
        return None
    count = parse_number_phrase(match.group(1))
    return int(count) if count else None


def leading_x_count(text: str, item_pat: str) -> Optional[int]:
    """Count before the item: ``2x toilet`` or ``2 x toilet``.

 Up to two words may sit between the x and the item (``2x double vanity``).
 A length after the item (``2x toilet ft``) is not a count.
 """
    from job_counts import strip_size_pairs as _strip_sizes

    src = _strip_sizes(text or "")
    item = item_pat or _COUNT_ITEM
    tok = NUMBER_WORDS_TOKEN()
    adj = _COUNT_ADJ
    match = re.search(
        rf"\b({tok})\s*[x×]\s+{adj}(?:[A-Za-z]+\s+){{0,2}}(?:{item})",
        src,
        re.I,
    )
    if not match:
        return None
    span_after = src[match.end(): match.end() + 8]
    if re.match(r"\s*(?:ft|feet|foot|inches?\b|[\"”])", span_after, re.I):
        return None
    count = parse_number_phrase(match.group(1))
    return int(count) if count else None


def parse_stated_count(text: str, item_pat: Optional[str] = None) -> Optional[int]:
    """One count parser: digits, number words, 2x, x4, x 4, pair(s) of, a load (=1), ~3.

 Skips a number that is a length (ft/in) for the matched item.
 Additive forms ("one more load", "N total") are canonicalized first.
 """
    from job_counts import strip_size_pairs as _strip_sizes

    src = _strip_sizes(text or "")
    item = item_pat or _COUNT_ITEM
    tok = NUMBER_WORDS_TOKEN()
    adj = _COUNT_ADJ
    # N pairs of X → 2N (allow a short noun before the item: "little anchor holes")
    m_pairs = re.search(
        rf"\b({tok})\s+pairs?\s+of\s+{adj}(?:\w+\s+){{0,3}}(?:{item})\b",
        src,
        re.I,
    )
    if m_pairs:
        n = parse_number_phrase(m_pairs.group(1))
        if n:
            return int(n) * 2
    if re.search(rf"\bpair\s+of\s+{adj}(?:\w+\s+){{0,3}}(?:{item})\b", src, re.I):
        return 2
    # "loads … 4 total" / "4 total … loads"
    m_tot = re.search(
        rf"(?:{item}).{{0,48}}\b({tok})\s+total\b|"
        rf"\b({tok})\s+total\b.{{0,48}}(?:{item})",
        src,
        re.I,
    )
    if m_tot:
        raw = m_tot.group(1) or m_tot.group(2)
        n = parse_number_phrase(raw)
        if n:
            return int(n)
    if re.search(
        rf"\ba(?:n)?\s+{adj}(?:\w+\s+){{0,2}}(?:{item})\b", src, re.I
    ) and not re.search(rf"\b(?:{tok})\s+{adj}(?:\w+\s+){{0,2}}(?:{item})\b", src, re.I):
        return 1
    for pat in (
        rf"\b({tok})\s*x\s+{adj}(?:{item})\b",
        rf"{adj}(?:{item})\s*x\s*({tok})\b",
        rf"\bx\s*({tok})\s+{adj}(?:{item})\b",
        rf"~\s*({tok})\s+{adj}(?:{item})\b",
        rf"\b({tok})\s+{adj}(?:\w+\s+){{0,2}}(?:{item})\b",
        rf"{adj}(?:{item})\s*[-:]?\s*(?:qty\s*)?({tok})\b",
    ):
        m = re.search(pat, src, re.I)
        if not m:
            continue
        span_after = src[m.end(): m.end() + 8]
        if re.match(r"\s*(?:ft|feet|foot|inches?\b|[\"”])", span_after, re.I):
            continue
        n = parse_number_phrase(m.group(1))
        if n:
            return int(n)
    trailed = trailing_x_count(src, item)
    if trailed:
        return trailed
    return None


def NUMBER_WORDS_TOKEN() -> str:
    return (
        r"zero|one|two|three|four|five|six|seven|eight|nine|ten|"
        r"eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|"
        r"eighteen|nineteen|twenty|\d+"
    )


def count_is_vague(text: str, item_pat: Optional[str] = None) -> bool:
    item = item_pat or _COUNT_ITEM
    vague = "|".join(VAGUE_COUNT_WORDS)
    adj = _COUNT_ADJ
    return bool(
        re.search(
            rf"\b(?:{vague})\s+(?:of\s+)?{adj}(?:\w+\s+){{0,2}}(?:{item})\b|"
            rf"\b(?:a|an)\s+(?:{vague})\s+(?:of\s+)?{adj}(?:\w+\s+){{0,2}}(?:{item})\b|"
            rf"\b(?:{item})\s+(?:of\s+)?(?:{vague})\b",
            text or "",
            re.I,
        )
    )


def _canonicalize_counts(text: str) -> str:
    """Rewrite count forms the rest of the engine already reads as digits."""
    out = text or ""
    adj = _COUNT_ADJ
    item = _COUNT_ITEM

    def _n(raw: str) -> str:
        parsed = parse_number_phrase(raw)
        return str(parsed) if parsed else raw

    # half a dozen / a dozen before other number-word passes (also in NUMBER_WORDS)
    out = re.sub(r"\bhalf\s+an?\s+dozen\b", "6", out, flags=re.I)
    out = re.sub(r"\bhalf[\s-]dozen\b", "6", out, flags=re.I)
    out = re.sub(r"\ba\s+dozen\b", "12", out, flags=re.I)

    out = re.sub(
        rf"\b({NUMBER_WORDS_TOKEN()}|\d+)\s+pairs?\s+of\s+({adj}(?:\w+\s+){{0,3}}(?:{item}))\b",
        lambda m: f"{int(parse_number_phrase(m.group(1)) or 0) * 2} {m.group(2)}",
        out,
        flags=re.I,
    )
    out = re.sub(
        rf"\bpair\s+of\s+({adj}(?:\w+\s+){{0,3}}(?:{item}))\b",
        lambda m: f"2 {m.group(1)}",
        out,
        flags=re.I,
    )
    out = re.sub(
        rf"\b({NUMBER_WORDS_TOKEN()}|\d+)\s*x\s+({adj}{item})\b",
        lambda m: f"{_n(m.group(1))} {m.group(2)}",
        out,
        flags=re.I,
    )
    out = re.sub(
        rf"({item})\s*x\s*({NUMBER_WORDS_TOKEN()}|\d+)\b",
        lambda m: f"{_n(m.group(2))} {m.group(1)}",
        out,
        flags=re.I,
    )
    out = re.sub(
        rf"\bx\s*({NUMBER_WORDS_TOKEN()}|\d+)\s+({adj}{item})\b",
        lambda m: f"{_n(m.group(1))} {m.group(2)}",
        out,
        flags=re.I,
    )
    out = re.sub(
        rf"~\s*({NUMBER_WORDS_TOKEN()}|\d+)\s+({adj}{item})\b",
        lambda m: f"{_n(m.group(1))} {m.group(2)}",
        out,
        flags=re.I,
    )
    # "1 load … and one more load" → "2 loads" (keep the trailing clause)
    def _sum_more(m: re.Match) -> str:
        n = int(parse_number_phrase(m.group(1)) or 1)
        return f"{n + 1} loads{m.group(2)}"

    out = re.sub(
        rf"\b({NUMBER_WORDS_TOKEN()}|\d+)\s+loads?\b(.{{0,80}}?)\b(?:and\s+)?(?:one|1)\s+more\s+loads?\b",
        _sum_more,
        out,
        flags=re.I,
    )
    # "loads to the dump, 4 total" → "4 loads to the dump"
    out = re.sub(
        rf"\b(?:dumps?\s+)?(?:{item})\b([^.]{{0,40}}?)\b({NUMBER_WORDS_TOKEN()}|\d+)\s+total\b",
        lambda m: f"{_n(m.group(2))} loads{m.group(1)}",
        out,
        flags=re.I,
    )
    return out


def _replace_number_words(text: str) -> str:
    out = text or ""
    for phrase, n in sorted(NUMBER_WORDS.items(), key=lambda kv: -len(kv[0])):
        if phrase in {"a", "an"}:
            continue
        out = re.sub(rf"\b{re.escape(phrase)}\b", str(n), out, flags=re.I)
    return out
# ET (Ed 8:32 PM ET Nov 23): a count before "cabinet" + a part word counts the parts (knobs, pulls, doors, bumpers,...),
# never cabinet boxes.
_CABINET_PART_AFTER = (
    r"(?!\s+(?:doors?|drawers?|fronts?|faces?|pulls?|knobs?|handles?|hinges?|hardware|shel(?:f|ves)|bumpers?|locks?|"
    r"latch(?:es)?|catch(?:es)?|slides?)\b)"
)




def normalize_job(text: str) -> str:
    """Deterministic easy-case normalizer in front of Qwen."""
    out = text or ""
    out = out.replace("&", " and ")
    out = re.sub(r"\s+", " ", out)
    #..47: trade synonyms read as the engine's words (shared with the Shop takeoff).
    out = _trade_synonyms.canonical_trade_words(out)
    out = re.sub(r"\br\s+and\s+r\b", "remove and replace", out, flags=re.I)
    out = _fuzzy_correct_text(out)
    out = re.sub(r"\bhwh\b", "water heater", out, flags=re.I)
    out = re.sub(r"\bhot\s+water\s+tanks?\b", "water heater", out, flags=re.I)
    out = re.sub(r"\bWH\b", "water heater", out)
    out = re.sub(r"\bDW\b", "dishwasher", out)
    out = re.sub(r"\bGFIs?\b", "GFCI", out)
    out = re.sub(r"\brecepticles?\b", "receptacles", out, flags=re.I)
    # Wall plugs = outlets when install/add/replace is asked (not "unplug").
    out = re.sub(
        r"\b((?:add|put in|install|replace|new|move)\s+(?:\d+\s+)?)plugs?\b",
        lambda m: m.group(0).lower().replace("plug", "outlet"),
        out,
        flags=re.I,
    )
    out = re.sub(r"\bOTR\s+microwaves?\b", "microwave", out, flags=re.I)
    out = re.sub(
        r"\bover[\s-]?the[\s-]?range\s+microwaves?\b",
        "microwave",
        out,
        flags=re.I,
    )
    out = re.sub(r"\b(?:the\s+)?owner'?s?\s+new\s+micro\b", "new microwave", out, flags=re.I)
    out = re.sub(r"\bmount(?:ing)?\s+(?:the\s+)?(?:owner'?s?\s+)?micro\b", "mount microwave", out, flags=re.I)
    # Short typos the 5-letter floor skips.
    out = re.sub(r"\btlie\b", "tile", out, flags=re.I)
    out = re.sub(r"\bgruot\b", "grout", out, flags=re.I)
    out = re.sub(
        r"\bcab(?:inet)?[\s-]?mount(?:ed)?\s+ovens?\b",
        "cabinet-mount oven",
        out,
        flags=re.I,
    )
    # Fan "in place of old one" is a replace, not an appliance haul.
    out = re.sub(
        r"\b(?:in place of|instead of)\s+(?:the\s+)?old one\b",
        "replacing the existing fan",
        out,
        flags=re.I,
    )
    out = re.sub(
        r"\b(?:take|haul)\s+(?:the\s+)?old one\s+away\b",
        "haul away the old appliance",
        out,
        flags=re.I,
    )
    out = _replace_number_words(out)

    out = re.sub(r"\bbx\b", "boxes", out, flags=re.I)
    out = re.sub(
        # ET (Ed 8:32 PM ET Nov 23): "Install 12 cabinet knobs" counts knobs, not 12 boxes (the same part words as below).
        r"\b(hang(?:ing)?|set|install(?:ing)?)\s+(\d+)\s+(kitchen\s+)?cabinets?\b" + _CABINET_PART_AFTER,
        r"\1 \2 \3cabinet boxes",
        out,
        flags=re.I,
    )
    out = re.sub(
        # (10:50 PM ET): "30 cabinet pulls" / "22 cabinet doors" count hardware pieces or doors, not boxes.
        r"\b(\d+)\s+cabinets?\b(?![\s-]+mount)" + _CABINET_PART_AFTER,
        r"\1 cabinet boxes",
        out,
        flags=re.I,
    )

    out = re.sub(r"\brough\s+in\b", "rough-in", out, flags=re.I)
    out = re.sub(r"\bhome\s+run\b", "home-run", out, flags=re.I)

    out = re.sub(r"\b(\d+)\s*-?\s*amp(?:ere)?s?\b", r"\1-amp", out, flags=re.I)
    out = re.sub(r"\b(\d+)\s*a\b", r"\1-amp", out, flags=re.I)

    out = _canonicalize_counts(out)
    # Ceiling/walls-only scope — pin before Qwen can expand "just the ceiling" to walls.
    out = re.sub(
        r"\bpaint(?:ing)?\s+(?:just|only)\s+(?:the\s+)?ceilings?\b|"
        r"\bre-?paint\s+(?:just|only)\s+(?:the\s+)?ceilings?\b",
        "paint the ceiling only, no walls",
        out,
        flags=re.I,
    )
    out = re.sub(
        r"\bpaint(?:ing)?\s+(?:just|only)\s+(?:the\s+)?walls?\b",
        "paint the walls only, no ceiling",
        out,
        flags=re.I,
    )
    # Inch-marked "N by M" is WxH inches, same as N x M.
    # Never rewrite when the inch mark is the inches of a feet-inches token (9'6" by 11'0").
    def _inch_by_inch(m: re.Match) -> str:
        start = m.start()
        prefix = out[max(0, start - 4) : start]
        if re.search(r"\d\s*['’′]\s*$", prefix):
            return m.group(0)
        return f'{m.group(1)}" x {m.group(3)}"'

    out = re.sub(
        r'(\d+(?:\.\d+)?)\s*(["”″]|in(?:ch(?:es)?)?)\s+by\s+(\d+(?:\.\d+)?)\s*(["”″]|in(?:ch(?:es)?)?)?',
        _inch_by_inch,
        out,
        flags=re.I,
    )
    out = _canonicalize_room_sizes(out)
    # "demo none" → no demo before negation expand (else EXCLUDE_CUE appends a second "no demo").
    out = re.sub(r"\bdemo(?:lition)?\s+none\b", "no demo", out, flags=re.I)
    out = _expand_negations(out)

    # "2 loads of yard junk hauled away" → dump haul (not Trash removal; not demo).
    out = re.sub(
        r"\b(\d+)\s+loads?\s+of\s+(?:\w+\s+){0,3}(?:trash|junk|debris)\s+"
        r"haul(?:ed|ing)?\s+away\b",
        r"haul \1 loads to the dump",
        out,
        flags=re.I,
    )
    out = re.sub(
        r"\bloads?\s+of\s+(?:\w+\s+){0,3}(?:trash|junk|debris)\s+"
        r"haul(?:ed|ing)?\s+away\b",
        "haul loads to the dump",
        out,
        flags=re.I,
    )
    out = re.sub(
        r"\bhaul\s*[-:]?\s*(?:qty\s*)?(\d+)\s+loads?\b(?!\s+to\s+(?:the\s+)?dump)",
        r"haul \1 loads to the dump",
        out,
        flags=re.I,
    )
    # Drop leftover "of trash/junk to dump" after the rewrite above.
    out = re.sub(
        r"\b(haul\s+\d+\s+loads\s+to\s+the\s+dump)\s+of\s+(?:trash|junk|debris)\s+to\s+(?:the\s+)?dump\b",
        r"\1",
        out,
        flags=re.I,
    )
    out = re.sub(r"\b(\d+)\s+truck\s+loads?\b", r"haul \1 loads to the dump", out, flags=re.I)
    out = re.sub(r"\bdumpster\s+runs?\b", "dump loads", out, flags=re.I)
    out = re.sub(r"\bdump\s+runs?\b", "dump loads", out, flags=re.I)
    # Keep a leading count: "dump 3 trips" → "3 dump loads"
    out = re.sub(
        r"\b(?:dump\s+)?(\d+)\s+trips?\b",
        r"\1 dump loads",
        out,
        flags=re.I,
    )
    out = re.sub(r"\bdump\s+trips?\b", "dump loads", out, flags=re.I)
    out = re.sub(r"\btrips?\s+to\s+(?:the\s+)?dump\b", "dump loads", out, flags=re.I)
    out = re.sub(r"\ba\s+single\s+(load|run|trip|hole)s?\b", r"1 \1", out, flags=re.I)
    out = re.sub(r"\bnothing torn out\b", "no demo", out, flags=re.I)
    out = re.sub(r"\bno\s+demolition\b", "no demo", out, flags=re.I)
    out = re.sub(r"\bnothing to rip(?:\s+out)?\b", "no demo", out, flags=re.I)
    out = re.sub(r"\bdemo(?:lition)?\s+none\b", "no demo", out, flags=re.I)
    out = re.sub(
        r"\bclean[\s-]?outs?\s+only\b",
        "clean-out only, no demo",
        out,
        flags=re.I,
    )
    out = re.sub(
        r"\b(\d+)\s+(?:little|tiny)\s+holes?\b",
        r"\1 small holes",
        out,
        flags=re.I,
    )
    out = re.sub(
        r"\b(?:get rid of|take away)\s+(?:the\s+)?old\s+(\w+)",
        r"haul away the old \1",
        out,
        flags=re.I,
    )
    out = _room_gut_to_demo(out)

    out = re.sub(r"\bbr\b", "bedroom", out, flags=re.I)
    out = _mark_item_inches(out)
    out = _protect_living_sf(out)
    return out.strip()


def _canonicalize_room_sizes(text: str) -> str:
    """Kitchen/bedroom/bath/room WxH is feet, same as 12x12. Never an item size."""
    out = text or ""

    def feet(a: str, b: str) -> str:
        return f"{a}' x {b}'"

    # Feet-inches joined by "by": 9'6" by 11'0" → keep marks, use x.
    out = re.sub(
        rf"(\d+(?:\.\d+)?\s*['’′]\s*\d*(?:\.\d+)?\s*[\"”″]?)\s+by\s+"
        rf"(\d+(?:\.\d+)?\s*['’′]\s*\d*(?:\.\d+)?\s*[\"”″]?)",
        r"\1 x \2",
        out,
        flags=re.I,
    )

    out = re.sub(
        r"\(\s*(\d+(?:\.\d+)?)\s*[x×]\s*(\d+(?:\.\d+)?)\s*(?:ft|feet|foot)\s*\)",
        lambda m: feet(m.group(1), m.group(2)),
        out,
        flags=re.I,
    )
    out = re.sub(
        r"(\d+(?:\.\d+)?)\s*(?:ft|feet|foot)\s*[x×]\s*(\d+(?:\.\d+)?)\s*(?:ft|feet|foot)?",
        lambda m: feet(m.group(1), m.group(2)),
        out,
        flags=re.I,
    )

    def _by_near_room(m: re.Match) -> str:
        before = out[max(0, m.start() - 48): m.start()]
        after = out[m.end(): m.end() + 48]
        window = f"{before} {m.group(0)} {after}"
        # Inches are '"', "inch(es)", or "in" right after a number ("12 in"), never the word "in"
        # in "Install LVP in the bedroom" (review 2026-11-14).
        if re.search(r'["”]|\binch(?:es)?\b|\d\s*in\b\.?', window, re.I):
            return m.group(0)
        item = re.search(rf"\b(?:{_ITEM_SIZE_WORDS}|{_BY_PRODUCT_WORDS})", window, re.I)
        room = re.search(_ROOM_WORDS, window, re.I)
        if item and (room is None or abs(item.start() - len(before) - 1) <= abs(room.start() - len(before) - 1)):
            return m.group(0)
        if room:
            return feet(m.group(1), m.group(2))
        return m.group(0)

    # "12 ft by 12 ft" is feet wherever it sits (review 2026-11-14).
    out = re.sub(
        r"(\d+(?:\.\d+)?)\s*(?:ft\.?|feet|foot)\s+by\s+(\d+(?:\.\d+)?)(?:\s*(?:ft\.?|feet|foot)\b)?",
        lambda m: feet(m.group(1), m.group(2)),
        out,
        flags=re.I,
    )
    out = re.sub(
        r"(\d+(?:\.\d+)?)\s+by\s+(\d+(?:\.\d+)?)",
        _by_near_room,
        out,
        flags=re.I,
    )
    return out


def _split_negation_parts(body: str) -> list[str]:
    parts = re.split(
        r"\s*/\s*|,\s*(?:and\s+|or\s+)?|\s+or\s+|\s+and\s+",
        body or "",
    )
    cleaned = []
    for p in parts:
        p = re.sub(r"^(?:the|a|an)\s+", "", p.strip(" ."), flags=re.I)
        if p and p.lower() not in {"and", "or", "the", "a", "an"}:
            cleaned.append(p)
    return cleaned


_CLAUSE_BREAK = re.compile(
    # Split on "+ install/…" and "and install/…" so remove-X + install-Y
    # are separate clauses — but never on bare "+" (paint walls + trim) or
    # "and replace" inside "remove and replace".
    # Semicolon also separates tasks: "pull the oven; put in a range".
    # "and new" splits before "new" (lookahead below) so the next clause keeps its
    # install word: "new faucet and new countertop 10 LF" -> "new countertop 10 LF".
    r"(?<=\S)(?:\.\s+|!\s+|;\s+|\s+\bthen\b\s+"
    r"|\s*\+\s*(?=install|replac|swap|mount|hang|put\b|new\s|r&r\b)"
    r"|\s+\band\s+(?=install|mount|hang|put\b|new\s))",
    re.I,
)
_TASK_COMMA = re.compile(
    r",\s+(?=new\s|install|replace|hang|rough|put\b|paint|haul|rewire|"
    r"patch|plus\b|also\b|and then\b)",
    re.I,
)
_EXCLUDE_CUE = re.compile(
    r"\b(?:by others|by owner|someone else(?:'?s)?|not ours|not our job|"
    r"electricians?'?s?\s+(?:job|scope)|is fine|are fine|working fine|"
    r"covers by owner|"
    r"is painting after|will paint|owner is painting|"
    r"nothing to demo|no tear[\s-]?out|nothing to rip(?:\s+out)?|"
    r"no\s+demo(?:lition)?|"
    r"aren'?t tearing(?:\s+out)?(?:\s+anything)?|"
    r"we(?:'re| are) not tearing|"
    r"excluded|not applicable|\bN/?A\b|handles?)\b",
    re.I,
)
_ITEM_STEMS = (
    r"paint(?:ing)?|floors?|flooring|demo(?:lition)?|tear[\s-]?out|"
    r"faucets?|outlets?|plugs?|gfci|gfis?|receptacles?|circuits?|"
    r"kitchen|bath(?:room)?s?|trim|"
    r"cabinets?|boxes|counters?|countertops?|backsplash|backslash|"
    r"(?:range\s+)?hoods?|sinks?|fans?|disposals?|dishwashers?"
)


_EXCLUDE_COMMA_NON_SUBJECT = re.compile(
    r"\b(?:the|a|an|is|are|was|were|be|been|being|will|has|have|had|"
    r"done|handled|performed|completed|supplied|provided|furnished|bought|purchased|"
    r"work|all|both|that|which|it|they|them|this|these|those|and|or)\b",
    re.I,
)
_EXCLUDE_COMMA_LEFT_WORK = re.compile(
    r"\b(?:install(?:ing)?|replac(?:e|ed|es|ing)|swap(?:ped|ping|s)?|"
    r"mount(?:ing)?|put\s+in|hang(?:ing)?|new|remove\s+and\s+replace|r&r|"
    r"change(?:[\s-]?outs?)?|set(?:ting)?|add(?:ing)?|build(?:ing)?|"
    r"re-?pip(?:e|ing)|rewir(?:e|ing)|tile|tiling|paint(?:ing)?|"
    r"demo(?:lish)?|remov(?:e|ing)|upgrad(?:e|ing)|"
    r"goes\s+back|comes\s+back|gets?\s+swapped|gets?\s+replaced)\b",
    re.I,
)
_EXCLUDE_COMMA_NEG_START = re.compile(
    r"^\s*(?:no|not|without|skip(?:ping)?|exclud(?:e|ed|ing)|don['’]?t|do\s+not)\b",
    re.I,
)


def _split_exclude_commas(chunk: str) -> list[str]:
    """Keep '<work item>, <other thing> by others' as two clauses so the exclusion drops only
 <other thing>. Never splits ', by owner' (no subject after the comma: 'Change the single
 vanity to a double, by owner.') or noun lists without a work verb ('Water heater, toilet by others.')."""
    if "," not in chunk or not _EXCLUDE_CUE.search(chunk):
        return [chunk]
    parts = chunk.split(",")
    out: list[str] = [parts[0]]
    for nxt in parts[1:]:
        cur = out[-1]
        m = _EXCLUDE_CUE.search(nxt)
        if (
            m
            and not _EXCLUDE_CUE.search(cur)
            and not _EXCLUDE_COMMA_NEG_START.match(cur)
            and _EXCLUDE_COMMA_LEFT_WORK.search(_mask_compound_mount(cur))
        ):
            before = _EXCLUDE_COMMA_NON_SUBJECT.sub(" ", nxt[: m.start()])
            if re.search(r"[a-z0-9]", before, re.I):
                out.append(nxt)
                continue
        out[-1] = f"{cur},{nxt}"
    return out


def _split_clauses(text: str) -> list[str]:
    """A negation covers only its clause. Stop at. ! then, 'and new', a task comma, or a
 comma-separated '<other thing> by others' exclusion."""
    chunks: list[str] = []
    for piece in _CLAUSE_BREAK.split(text or ""):
        for sub in _TASK_COMMA.split(piece):
            chunks.extend(_split_exclude_commas(sub))
    return [c.strip(" ,") for c in chunks if c.strip(" ,")]


_WORK_ASK = (
    r"\b(?:install(?:ing)?|replac(?:e|ed|es|ing)|swap(?:ped|ping|s)?|"
    r"mount(?:ing)?|put\s+in|"
    r"hang(?:ing)?|new|remove and replace|r&r|"
    r"change(?:[\s-]?outs?)?|"
    r"goes\s+back|comes\s+back|gets?\s+swapped|gets?\s+replaced)\b"
)


_POSITIVE_INSTALL_ASK = (
    r"\b(?:install(?:ing)?|replac(?:e|ed|es|ing)|swap(?:ped|ping|s)?|"
    r"mount(?:ing)?|put\s+in|"
    r"hang(?:ing)?|remove and replace|r&r|"
    r"change(?:[\s-]?outs?)?|"
    r"goes\s+back|comes\s+back|gets?\s+swapped|gets?\s+replaced)\b"
)

# wall/cabinet + mount = kind of oven/microwave (or other appliance), NEVER the
# install verb "mount". Also mask other adjective compounds.
_COMPOUND_MOUNT = re.compile(
    r"\b(?:cabinet|wall|cab|flush|surface|ceiling|floor|panel|rack)"
    r"[-\s]?mount(?:ed)?\b",
    re.I,
)
# Explicit wall/cabinet forms Ed named — oven or microwave.
_WALL_CABINET_MOUNT_KIND = re.compile(
    r"\b(?:wall|cabinet|cab)[-\s]?mount(?:ed)?\b",
    re.I,
)


def _mask_compound_mount(clause: str) -> str:
    """Strip wall-/cabinet-mount adjectives before scanning install verbs.

 Category rule: when mount is paired with wall or cabinet
 (wall mount / cabinet mount / wall-mount / cabinet-mount), it describes the
 kind of oven or microwave — never an install verb.
 """
    text = clause or ""
    text = _WALL_CABINET_MOUNT_KIND.sub(" ", text)
    return _COMPOUND_MOUNT.sub(" ", text)


_REMOVE_ONLY_VERB = re.compile(
    r"\b(?:remove|tear[\s-]?out|rip(?:\s+out)?|haul\s+away|pull(?:\s+out)?)\b",
    re.I,
)
# R&R / replace / install — not remove-only.
_REPLACE_OR_INSTALL = re.compile(
    r"\b(?:remove\s+and\s+replace|r&r|replac(?:e|ed|es|ing)|swap(?:ped|ping|s)?|"
    r"install(?:ing)?|mount(?:ing)?|put\s+in|hang(?:ing)?|new|"
    r"change(?:[\s-]?outs?)?|gets?\s+swapped|gets?\s+replaced)\b",
    re.I,
)


def _clause_is_remove_only_for_item(clause: str, item_pat: str) -> bool:
    """True when the named item is only being removed (not R&R / install)."""
    if not re.search(item_pat, clause or "", re.I):
        return False
    work = _mask_compound_mount(clause or "")
    if not _REMOVE_ONLY_VERB.search(work):
        return False
    # "remove and replace X" is install, not remove-only.
    if re.search(r"\bremove\s+and\s+replace\b|\br&r\b", work, re.I):
        return False
    # Any replace/install/swap/new verb in the same (post-split) clause → not remove-only.
    if _REPLACE_OR_INSTALL.search(work):
        return False
    return True


_NEGATION_WORD = re.compile(r"\b(?:no|without|skip|exclud(?:e|ing))\b", re.I)
# "no toilet", "without the toilet", "no new toilets", "no tub or toilet", "exclude water heater",
# "do not replace the toilet", "don't replace the vanity": the negation governs the item.
# A list joins with or/and only; a verb in between ("no demo, install toilet") is not a negation of the item.
_NEG_MODS = (
    r"(?:(?:\d+(?:\.\d+)?[\s-]*(?:gal(?:lon)?s?|in(?:ch)?(?:es)?|\"|lf|ft)\s+)|"
    r"(?:the|a|an|any|new|old|existing|current|our|this|that|both|two|three|"
    r"gas|electric|tankless|single|double|kitchen|bath(?:room)?|hall|master|guest|half|full|main|primary|"
    r"upstairs|downstairs|basement|center|centre)\s+)*"
)
_NEG_LIST = rf"(?:[\w-]+\s+(?:or|and)\s+{_NEG_MODS}){{0,3}}"
_NEG_LEAD = (
    rf"\b(?:no|without|skip|exclud(?:e|ing))\s+{_NEG_MODS}{_NEG_LIST}"
)
_NEG_VERB_LEAD = (
    r"\b(?:do\s+not|don['’]?t|dont|never|not)\s+"
    r"(?:(?:do|doing|touch|touching|replace|replacing|install|installing|"
    r"swap|swapping|set|setting|put(?:ting)?\s+in|change|changing|add|adding|"
    r"hang|hanging|mount|mounting|upgrade|upgrading|need|want|include|including)\s+)?"
    rf"{_NEG_MODS}{_NEG_LIST}"
)
_KEEP_LEAVE_LEAD = (
    rf"\b(?:keep(?:ing)?|leav(?:e|ing)|retain(?:ing)?|reus(?:e|ing))\s+{_NEG_MODS}{_NEG_LIST}"
)


def item_only_negated(text: str, item_pat: str) -> bool:
    """True when every mention of the item is under no/without/skip/exclude/do-not-<verb> (Ed Nov 28).

 "New vanity, no toilet" -> True for toilets. "Replace toilet. No toilet seat." -> False
 when the item pattern excludes parts. Text is read with the shared trade words.
 """
    body = _trade_synonyms.canonical_trade_words(text or "")
    neg = re.compile(rf"(?:{_NEG_LEAD}|{_NEG_VERB_LEAD})(?:{item_pat})", re.I)
    if not neg.search(body):
        return False
    return not re.search(item_pat, neg.sub(" ", body), re.I)


def item_only_kept(text: str, item_pat: str) -> bool:
    """True when every mention of the item is under keep/leave/retain/reuse."""
    body = _trade_synonyms.canonical_trade_words(text or "")
    kept = re.compile(rf"{_KEEP_LEAVE_LEAD}(?:{item_pat})", re.I)
    if not kept.search(body):
        return False
    return not re.search(item_pat, kept.sub(" ", body), re.I)


def _negation_reaches_item(clause: str, item_pat: str) -> bool:
    """True when a no/without/skip/exclude sits in the same comma part as the item.

 "new countertop 10 LF, without disposal": the "without" belongs to the disposal,
 so the countertop keeps its "new". "No new range" still blocks the range.
 """
    if not _NEGATION_WORD.search(clause or ""):
        return False
    parts = [p for p in re.split(r",", clause or "") if re.search(item_pat, p, re.I)]
    if not parts:
        return True
    return any(_NEGATION_WORD.search(p) for p in parts)


from scope_flags import mask_appliance_circuits  # noqa: E402 


def _clause_asks_install(text: str, item_pat: str, *, skip_kept: bool = False) -> bool:
    """True when a clause names the item AND asks to install/replace/mount it.

 Bare 'new' inside a negation ('no new range') is not an install ask.
 Compound adjectives (cabinet-mount oven) are not the verb mount.
 Remove-only of the item (even next to install of something else) is not install.
 """
    for clause in _split_clauses(text or ""):
        clause = mask_appliance_circuits(clause)
        if not re.search(item_pat, clause, re.I):
            continue
        if _EXCLUDE_CUE.search(clause):
            continue
        if item_only_negated(clause, item_pat):
            #"Install vanity without toilet" — the install verb is the vanity's.
            continue
        if skip_kept and item_only_kept(clause, item_pat):
            continue
        if _clause_is_remove_only_for_item(clause, item_pat):
            continue
        work_clause = _mask_compound_mount(clause)
        if _negation_reaches_item(clause, item_pat):
            # "No new range" / "without cooktop" — not install unless a positive verb.
            if not re.search(_POSITIVE_INSTALL_ASK, work_clause, re.I):
                continue
        if re.search(_WORK_ASK, work_clause, re.I):
            return True
    return False


def _expand_negations(text: str) -> str:
    """Exclusions apply to the named item in their own clause only."""
    clauses = _split_clauses(text or "")
    expanded = [_expand_one_clause(c) for c in clauses]
    return ". ".join(expanded)


def _expand_one_clause(clause: str) -> str:
    out = clause or ""

    def _expand_no_list(m: re.Match) -> str:
        parts = _split_negation_parts(m.group(1))
        return "no " + ", no ".join(parts) if parts else m.group(0)

    out = re.sub(r"\bdemo(?:lition)?\s+none\b", "no demo", out, flags=re.I)

    # Do not treat "no box there now" / "no fixture there" as an item ban.
    out = re.sub(
        r"\bno\s+(?:box|fixture)\s+there(?:\s+now)?\b",
        "new location no fixture now",
        out,
        flags=re.I,
    )
    out = re.sub(
        r"\bthere(?:'?s| is)\s+no\s+(?:box|fixture)\s+there(?:\s+now)?\b",
        "new location no fixture now",
        out,
        flags=re.I,
    )

    out = re.sub(
        r"\bno\s+((?:[a-z][\w\s-]*?(?:\s*/\s*|,\s*(?:and\s+|or\s+)?|\s+or\s+))+[a-z][\w\s-]*?)\b",
        _expand_no_list,
        out,
        flags=re.I,
    )

    def _expand_not_list(m: re.Match) -> str:
        body = m.group(1)
        parts = [p for p in re.split(r"\s+/+\s*|,\s*|\s+or\s+|\s+and\s+|\s+", body) if p.strip()]
        parts = [
            p.strip(" .")
            for p in parts
            if p.strip().lower() not in {"and", "or", "the", "a", "an"}
        ]
        return "no " + ", no ".join(parts) if parts else m.group(0)

    out = re.sub(
        r"\b(?:not doing|dont do|don't do|do not do|"
        r"we(?:'re| are) not touching|not touching)\s+"
        r"([a-z][\w\s/,.-]*?)(?=\s*[.!]|$)",
        _expand_not_list,
        out,
        flags=re.I,
    )
    out = re.sub(
        r"\bminus\s+(the\s+)?(paint(?:ing)?|floors?|flooring|kitchen|bath(?:room)?s?|"
        r"trim|counters?|demo(?:lition)?)\b",
        r"no \2",
        out,
        flags=re.I,
    )
    out = re.sub(
        r"\bowner (?:will|is)\s+(?:the\s+)?(paint(?:ing)?|floors?|flooring|demo(?:lition)?|haul)\b",
        r"no \1",
        out,
        flags=re.I,
    )
    out = re.sub(
        r"\bis painting after\b",
        "no paint",
        out,
        flags=re.I,
    )
    out = re.sub(
        r"\b(?:dont|don't|do not)\s+need\s+a?\s*new\s+circuits?\b",
        "no new circuit",
        out,
        flags=re.I,
    )
    out = re.sub(
        r"\b(?:the\s+)?(?:\w+\s+)?circuit is already there\b",
        "no new circuit",
        out,
        flags=re.I,
    )
    out = re.sub(r"\bno new circuits?\b", "no new circuit", out, flags=re.I)
    out = re.sub(r"\bskip(?:ping)?(?:\s+the)?\s+floors?\b", "no flooring", out, flags=re.I)
    out = re.sub(
        r"\b(?:dont|don't|do not)\s+touch(?:\s+the)?\s+floors?\b",
        "no flooring",
        out,
        flags=re.I,
    )
    out = re.sub(r"\bno floor work\b", "no flooring", out, flags=re.I)
    out = re.sub(r"\bskip(?:ping)?\s+(?:the\s+)?trim\b", "no trim", out, flags=re.I)
    out = re.sub(
        r"\b(?:dont|don't|do not)\s+touch(?:\s+the)?\s+trim\b",
        "no trim",
        out,
        flags=re.I,
    )
    out = re.sub(
        r"\bwe aren'?t tearing anything out\b|"
        r"\bnothing to demo\b|"
        r"\bnothing to rip(?:\s+out)?\b|"
        r"\bno tear[\s-]?out\b|"
        r"\bno\s+demolition\b|"
        r"\bwe(?:'re| are) not tearing(?:\s+out)?(?:\s+anything)?\b",
        "no demo",
        out,
        flags=re.I,
    )
    # "X excluded" / "X is N/A" / "GC handles the X and the Y"
    out = re.sub(
        r"\b((?:range\s+)?hoods?|backsplash|backslash|disposals?|dishwashers?|"
        r"countertops?|counters?|cabinets?|faucets?|(?:ceiling\s+)?fans?|"
        r"paint(?:ing)?|floors?|flooring|trim|outlets?|plugs?|gfci|gfis?|"
        r"receptacles?)\s+(?:is\s+|are\s+)?(?:excluded|not applicable|N/?A)\b",
        r"no \1",
        out,
        flags=re.I,
    )
    out = re.sub(
        r"\b(?:GC|general\s+contractor)\s+handles?\s+(?:the\s+)?"
        r"([^.!;]+)",
        lambda m: (
            "no " + ", no ".join(_split_negation_parts(m.group(1)))
            if _split_negation_parts(m.group(1))
            else m.group(0)
        ),
        out,
        flags=re.I,
    )
    out = re.sub(
        r"\b((?:ceiling\s+)?fan(?:\s+swap)?|paint(?:ing)?|haul)\s+by\s+the\s+"
        r"(?:tenant|owner|gc|electrician)\b",
        r"no \1",
        out,
        flags=re.I,
    )
    if _EXCLUDE_CUE.search(out):
        found = []
        stem_pat = rf"\b(?:{_ITEM_STEMS})\b"
        scope = re.search(
            rf"\bfor(?:\s+the)?\s+((?:{_ITEM_STEMS})(?:\s*(?:,|and|or)\s*(?:{_ITEM_STEMS}))*)\b",
            out,
            re.I,
        )
        scan = scope.group(1) if scope else out
        for m in re.finditer(stem_pat, scan, re.I):
            stem = m.group(0).lower()
            if stem in {"tear", "tearing"}:
                found.append("demo")
            else:
                found.append(stem)
        # Don't re-append stems already negated in this clause ("no demo" → not "no demo no demo").
        found = [
            n for n in found
            if not re.search(rf"\b(?:no|without|skip)\s+{re.escape(n)}\b", out, re.I)
        ]
        if found:
            nos = " ".join(f"no {n}" for n in found)
            out = f"{out} {nos}"
    return out


def _room_gut_to_demo(text: str) -> str:
    """Gut/gutting/tear out/rip out/strip/knock out of a room or house = demolition."""
    out = text or ""
    out = re.sub(
        r"\b(?:full\s+)?gutting\s+(?:of\s+|the\s+)?(kitchen|bath(?:room)?|basement|laundry(?:\s+room)?|room)s?\b",
        r"demolition \1",
        out,
        flags=re.I,
    )
    out = re.sub(
        r"\b(?:full\s+)?gut\s+of\s+(?:the\s+)?(kitchen|bath(?:room)?|basement|laundry(?:\s+room)?|room)s?\b",
        r"demolition \1",
        out,
        flags=re.I,
    )
    out = re.sub(
        r"\bgut\s+(?:the\s+)?(kitchen|bath(?:room)?|basement|laundry(?:\s+room)?|room)s?\b",
        r"demolition \1",
        out,
        flags=re.I,
    )
    out = re.sub(
        r"\btear(?:ing)?\s+it\s+out\b",
        "demolition",
        out,
        flags=re.I,
    )
    out = re.sub(
        r"\b(?:rip(?:ping)?|tear(?:ing)?)\s+(?:\w+\s+){0,3}out\b",
        "demolition",
        out,
        flags=re.I,
    )
    out = re.sub(
        r"\b(?:tear(?:ing)?|strip(?:ping)?)\s+(?:(?:it|the\s+(?:house|home|interior|kitchen|bath(?:room)?|basement|laundry(?:\s+room)?|room))\s+)?to\s+(?:the\s+)?studs\b",
        "demolition to studs",
        out,
        flags=re.I,
    )
    out = re.sub(
        r"\bstrip(?:ping)?\s+(?:(?:the|a|an)\s+)?(kitchen|bath(?:room)?|basement|laundry(?:\s+room)?|room|house|home|interior)\b",
        r"demolition \1",
        out,
        flags=re.I,
    )
    out = re.sub(
        r"\bknock(?:ing)?\s+out\s+(?:(?:the|a|an)\s+)?(kitchen|bath(?:room)?|basement|laundry(?:\s+room)?|room)\b",
        r"demolition \1",
        out,
        flags=re.I,
    )
    if re.search(r"\b(?:kitchen|bath(?:room)?|basement|laundry|room)\b", out, re.I):
        out = re.sub(r"\bgut it\b", "demolition", out, flags=re.I)
    return out


def _nearest_label(text: str, start: int, end: int, pat: str) -> tuple[Optional[re.Match], int]:
    best = None
    best_dist = 10**9
    for lab in re.finditer(pat, text, re.I):
        dist = min(abs(lab.start() - end), abs(start - lab.end()))
        lo, hi = min(lab.end(), end), max(lab.start(), start)
        if hi - lo > 48:
            continue
        if dist < best_dist:
            best_dist = dist
            best = lab
    return best, best_dist


def _mark_item_inches(text: str) -> str:
    """Unmarked WxH next to a fixture/top item is inches, not a room in feet."""

    def repl(m: re.Match) -> str:
        a, b = m.group(1), m.group(2)
        span = m.group(0)
        if re.search(r"\b(?:ft|feet|foot)\b", span, re.I) or "'" in span or "′" in span:
            return span
        try:
            fa, fb = float(a), float(b)
        except ValueError:
            return span
        room, rdist = _nearest_label(text, m.start(), m.end(), _ROOM_WORDS)
        item, idist = _nearest_label(text, m.start(), m.end(), _ITEM_SIZE_WORDS)
        roomish = 7 <= min(fa, fb) <= 20 and 7 <= max(fa, fb) <= 24
        if roomish and re.search(_ROOM_WORDS, text, re.I) and (item is None or idist > 8):
            return span
        if room and (item is None or rdist <= idist):
            return span
        if item:
            if '"' in span or re.search(r"\bin(?:ch(?:es)?)?\b", span, re.I):
                return span
            return f'{a}" x {b}"'
        return span

    return re.sub(
        rf"(\d+(?:\.\d+)?)\s*(?:['’′]|ft|feet|foot|in(?:ch(?:es)?)?|[\"”])?\s*{_DIM_SEP}\s*"
        r"(\d+(?:\.\d+)?)\s*(?:['’′]|ft|feet|foot|in(?:ch(?:es)?)?|[\"”])?",
        repl,
        text,
        flags=re.I,
    )


def _protect_living_sf(text: str) -> str:
    """N sf / sq ft / house size is living area. Twin/house counts. Not amps."""

    def repl(m: re.Match) -> str:
        n = m.group(1)
        rest = m.group(0)
        after = text[m.end(): m.end() + 24]
        if re.search(r"living|house|home|twin", rest, re.I):
            if "living" in rest.lower():
                return rest
            return f"{n} sf living"
        if re.match(r"\s*living\b", after, re.I):
            return rest
        if re.search(r"\b(?:twin|house|home|living)\b", after, re.I):
            return f"{n} sf living"
        if re.search(r"walls?|ceil", rest, re.I):
            return rest
        if 400 <= float(n.replace(",", "")) <= 20000:
            if re.search(r"\b(?:twin|house|home|living)\b", text, re.I):
                return f"{n} sf living"
        return rest

    return re.sub(
        r"(\d{1,3}(?:,\d{3})+|\d{3,5})\s*(?:sf|sq\.?\s*ft)\b",
        repl,
        text,
        flags=re.I,
    )


def _called_from_unittest() -> bool:
    if os.environ.get("JOB_READER_NO_QWEN") == "1":
        return True
    for frame in traceback.extract_stack():
        if "unittest" in (frame.filename or "").replace("\\", "/"):
            return True
    return False


def _extract_json(raw: str) -> Optional[dict]:
    text = (raw or "").strip()
    if not text:
        return None
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if fence:
        text = fence.group(1)
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start: end + 1])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _ask_from_dict(row: dict) -> Optional[Ask]:
    if not isinstance(row, dict):
        return None
    raw_item = row.get("item")
    if isinstance(raw_item, dict):
        return None
    action = str(row.get("action") or "").strip().lower()
    item = str(raw_item or "").strip()
    if not action and not item:
        return None
    count = row.get("count")
    try:
        count_f = float(count) if count is not None and count != "" else None
    except (TypeError, ValueError):
        count_f = None
    def _num(key: str) -> Optional[float]:
        v = row.get(key)
        try:
            return float(v) if v is not None and v != "" else None
        except (TypeError, ValueError):
            return None
    return Ask(
        action=action,
        item=item,
        count=count_f,
        width=_num("width"),
        height=_num("height"),
        unit=(str(row.get("unit") or "").strip().lower() or None),
        room=(str(row.get("room") or "").strip().lower() or None),
        negated=bool(row.get("negated")),
        new_location=bool(row.get("new_location")),
    )


def qwen_read_asks(normalized: str, model_name: Optional[str] = None) -> tuple[Optional[dict], Optional[str], float]:
    """One stateless Qwen call, temperature 0. Returns (data, error, seconds)."""
    t0 = time.monotonic()
    try:
        import pricing_engine as pe
        raw = pe.call_model(
            READER_PROMPT,
            f"Job description:\n{normalized}\n",
            model_name or os.environ.get("ESTIMATOR_MODEL", "Qwen3.5-9B-Q4_K_M.gguf"),
            temperature=0.0,
        )
    except Exception as exc:
        return None, repr(exc), round(time.monotonic() - t0, 3)
    data = _extract_json(raw)
    if data is None:
        return None, "qwen returned non-JSON", round(time.monotonic() - t0, 3)
    return data, None, round(time.monotonic() - t0, 3)


def _negated(negations: list[str], *names: str) -> bool:
    for n in negations:
        for name in names:
            if n == name or n.startswith(name) or name.startswith(n):
                return True
    return False


def code_parse_asks(normalized: str) -> tuple[list[Ask], Optional[float], list[str]]:
    """General ask parse from normalized text. Not fitted to one job's wording."""
    text = normalized or ""
    asks: list[Ask] = []
    negations: list[str] = []

    for m in re.finditer(
        r"\b(?:no|without|skip)\s+(?:the\s+)?([a-z][a-z0-9-]{1,24})",
        text,
        re.I,
    ):
        negations.append(m.group(1).strip().lower())
    if re.search(
        r"\bno demo\b|\bno demolition\b|\bnothing torn out\b|\bnothing else\b|"
        r"\bnothing to demo\b|\bnothing to rip(?:\s+out)?\b|\bno tear[\s-]?out\b|"
        r"\bclean[\s-]?outs?\s+only\b",
        text,
        re.I,
    ):
        negations.append("demo")
    if re.search(r"\bno new circuit\b", text, re.I):
        negations.append("circuit")
        negations.append("240v circuit")
        negations.append("home-run circuit")

    def add(**kwargs: Any) -> None:
        asks.append(Ask(**kwargs))

    boxes = None
    m = re.search(r"\b(\d+)\s+(?:kitchen\s+)?(?:cabinet\s+)?boxes\b", text, re.I)
    if m:
        boxes = int(m.group(1))
    uppers = re.search(r"\b(\d+)\s+uppers?\b", text, re.I)
    lowers = re.search(r"\b(\d+)\s+lowers?\b", text, re.I)
    if uppers or lowers:
        boxes = (int(uppers.group(1)) if uppers else 0) + (int(lowers.group(1)) if lowers else 0)
    try:
        import pricing_engine as _pe_cab
        asks_cab = _pe_cab.job_asks_for_cabinets(text) and not _pe_cab._per_box_only(text)
        asks_isl = asks_cab and bool(_pe_cab._island_pieces(text))
    except Exception:
        asks_cab = False
        asks_isl = False
    if asks_cab and (asks_isl or not _negated(negations, "cabinet", "cabinets", "boxes", "hang-and-set")):
        add(action="hang-and-set", item="cabinet boxes", count=boxes)

    if asks_isl and not _negated(negations, "island", "islands"):
        add(action="hang-and-set", item="island", count=1)

    try:
        ct_text = _pe_cab.mask_island_countertop(text)
    except Exception:
        ct_text = text
    if re.search(r"counter(?:[\s-]?top)?|quartz|granite|laminate\s+top", ct_text, re.I) and not any(
        n.startswith("counter") for n in negations
    ):
        # Remove/tear-out alone is demo — only seed Install on install|replace|new|R&R.
        if _clause_asks_install(
            ct_text,
            r"counter(?:[\s-]?tops?)?|counters?|(?:quartz|granite|solid[\s-]?surface|laminate|stone)\s+(?:tops?|counters?)",
        ):
            pair = _nearest_size(ct_text, r"counter|quartz|granite|laminate")
            add(
                action="install",
                item="countertop",
                width=pair[0] if pair else None,
                height=pair[1] if pair else None,
                unit="in" if pair else None,
            )

    sink_text = re.sub(r"sink\s+faucets?", " ", text, flags=re.I)
    # "sink vanity" / bath sink is a vanity, not a freestanding kitchen Sink.
    vanity_sink = bool(
        re.search(
            r"\b(?:bath(?:room)?|vanity)\s+sinks?\b|"
            r"\bsinks?\b.{0,24}\b(?:bath(?:room)?|vanity)\b|"
            r"\bsink\s+vanit(?:y|ies)\b|"
            r"\bvanit(?:y|ies)\s+sinks?\b",
            sink_text,
            re.I,
        )
    )
    explicit_kitchen_sink = bool(
        re.search(
            r"\bkitchen\s+sinks?\b|(?:under[\s-]?mount|drop[\s-]?in)\s+sinks?\b",
            sink_text,
            re.I,
        )
    )
    if (
        re.search(r"\bsink\b", sink_text, re.I)
        and not _negated(negations, "sink")
        and (explicit_kitchen_sink or not vanity_sink)
        and _clause_asks_install(
            sink_text,
            r"(?:kitchen\s+)?sinks?|(?:under[\s-]?mount|drop[\s-]?in)\s+sinks?",
        )
    ):
        add(action="install", item="sink", count=1)
    if re.search(r"\bfaucets?\b", text, re.I) and not _negated(negations, "faucet"):
        action = "replace" if re.search(
            r"(?:replace|swap|change[\s-]?out)\b.{0,32}\bfaucets?",
            text,
            re.I,
        ) else "install"
        import approved_lines as _al

        tub_text = re.sub(
            r"(?:bath(?:room)?\s+)?sink\s+faucets?",
            " ",
            _al.faucet_text(text),  # "master bath faucet" is a sink faucet; "caulk the tub" is not a tub faucet
            flags=re.I,
        )
        # (3:31 PM ET): "bathroom faucet" is the lav / vanity faucet; tub, shower and a plain "bath
        # faucet" (the tub) are the tub/shower faucet.
        tub = bool(
            re.search(
                r"(?:\bbath\b(?!room)|bathtub|shower|\btub).{0,48}\bfaucets?\b|"
                r"\bfaucets?\b.{0,48}(?:\bbath\b(?!room)|bathtub|shower|\btub\b)|"
                r"\b(?:shower|tub|bath)\s+faucets?\b",
                tub_text,
                re.I,
            )
        )
        add(action=action, item="tub/shower faucet" if tub else "faucet", count=1)
    import scope_flags as _sf

    if _sf._asks_fixture(text, "disposal"):
        add(action="install", item="disposal", count=1)
    if re.search(r"\b(?:range\s+)?hoods?\b", text, re.I):
        add(action="install", item="range hood", count=1)
    # Over-the-range / OTR microwave is a microwave mount, not a range/cooktop.
    text_no_hood = re.sub(r"range\s+hoods?", " ", text, flags=re.I)
    text_no_hood = re.sub(
        r"\bover[\s-]?the[\s-]?range\b|\botr\b",
        " ",
        text_no_hood,
        flags=re.I,
    )
    if re.search(r"\bcook\s*tops?\b|\branges?\b", text_no_hood, re.I):
        add(action="replace" if re.search(r"replace|swap|change out", text, re.I) else "install", item="cooktop", count=1)
    if re.search(
        r"wall\s+oven|cabinet[\s-]?mount(?:ed)? oven|cab[\s-]?mount oven|"
        r"in-cabinet oven|built-in oven",
        text,
        re.I,
    ):
        add(action="install", item="wall oven", count=1)
    if re.search(r"backsplash|backslash", text, re.I):
        pair = _nearest_size(text, r"backsplash|backslash")
        add(
            action="install",
            item="backsplash",
            width=pair[0] if pair else None,
            height=pair[1] if pair else None,
            unit="in" if pair else None,
        )

    if re.search(r"ceiling\s+fan", text, re.I):
        new_loc = bool(
            re.search(
                r"new location|new spot|no fixture now|there isn'?t one|"
                r"where there is none|where there is no fixture|"
                r"no box there now|no fixture there|no box there",
                text,
                re.I,
            )
        )
        action = "replace" if re.search(r"\b(?:replace|swap|change out)\b.{0,40}fan|fan.{0,24}\b(?:replace|swap)", text, re.I) and not new_loc else "install"
        add(action=action, item="ceiling fan", count=1, new_location=new_loc)
    try:
        import pricing_engine as _pe
        for mode, qty in _pe._bath_fan_plan(text):
            if mode == "combo" or qty is None:
                continue
            add(
                action="replace" if mode == "replace" else "install",
                item="bath exhaust fan",
                count=qty,
            )
    except Exception:
        pass
    no_circuit = _negated(negations, "circuit", "240v circuit", "home-run circuit")
    if not no_circuit and re.search(r"home-?run|dedicated circuit|from the panel", text, re.I):
        add(action="circuit", item="home-run circuit", count=1)
    if not no_circuit and re.search(r"240\s*v?(?:olt)?|new circuit", text, re.I) and re.search(r"oven", text, re.I):
        add(action="circuit", item="240v circuit", count=1)

    if re.search(r"valve", text, re.I) and re.search(r"rough-?in", text, re.I):
        add(action="rough-in", item="tub/shower valve", count=1)

    demo_ask = (
        "demo" not in negations
        and _job_has_demo_verb(text)
    )
    haul_ask = bool(
        re.search(
            r"haul .{0,24}loads?|dump loads?|haul to (?:the )?dump|dumpster|"
            r"loads?.{0,24}\b(?:dump|junk|trash|debris)\b|\bto the dump\b|"
            r"junk .{0,24}dump|trash .{0,24}dump|debris .{0,24}dump|"
            r"dump\s+trips?|trips?\s+(?:to\s+(?:the\s+)?)?dump",
            text,
            re.I,
        )
    )
    if demo_ask:
        if count_is_vague(text, r"loads?|runs?|trips?|dump(?:ster)?s?"):
            pass
        else:
            loads = parse_stated_count(text, r"loads?|runs?|trips?|dump(?:ster)?s?") or 1
            add(action="demo", item="demolition", count=loads)
    elif haul_ask:
        if count_is_vague(text, r"loads?|runs?|trips?|dump(?:ster)?s?"):
            pass
        else:
            loads = parse_stated_count(text, r"loads?|runs?|trips?|dump(?:ster)?s?") or 1
            add(action="haul", item="dump", count=loads)

    if re.search(
        r"haul(?:ing)?\s+old|haul old .{0,20} away|"
        r"take the old (?:one|appliance) away|"
        r"haul away (?:the )?(?:old )?(?:oven|appliance)|take away the old|"
        r"haul old \w+ away|get rid of (?:the )?old",
        text,
        re.I,
    ):
        add(action="haul", item="appliance", count=1)

    if re.search(r"touch[-\s]?up", text, re.I) and not re.search(r"full(?:-|\s)?room|whole(?:-|\s)?house", text, re.I):
        add(action="touch-up", item="paint", count=1)
    else:
        _paint_text = _sf.strip_not_in_scope_clauses(text)
        _paint_text = re.sub(
            rf"(?:{_sf._NO_NOT_COND}|\b(?:without|skip(?:ping)?|minus|exclud(?:e|ed|ing))\b)\s+"
            rf"(?:{_sf._FINISH_QUAL}\s+){{0,3}}paint(?:ing)?\b{_sf._NEG_SCOPE_TAIL}|"
            r"\b(?:home)?owner\s+(?:will|is)\s+(?:be\s+)?(?:the\s+)?paint(?:ing)?\b|"
            r"\bis\s+painting\s+after\b|"
            r"\bpaint(?:ing)?\s+(?:later|excluded|out\s+of\s+scope|not\s+included|by\s+others)\b",
            " ",
            _paint_text,
            flags=re.I,
        )
        if (
            re.search(r"\bpaint\b", _paint_text, re.I)
            or (
                re.search(r"\bcoats?\b", _MUD_COATS.sub(" ", _paint_text), re.I)
                and re.search(r"\b(?:walls?|ceilings?)\b", _paint_text, re.I)
            )
        ):
            add(action="paint", item="paint")

    _patch_text = _sf.strip_excluded_item_clauses(text, r"\bpatch(?:es|ed|ing)?\b|\bholes?\b")
    if (
        re.search(r"\b(?:drywall\s+)?holes?\b", _patch_text, re.I)
        and re.search(r"\bpatch|spackle|sheetrock", _patch_text, re.I)
        and not re.search(r"by others|access-?holes?", _patch_text, re.I)
    ):
        if not count_is_vague(_patch_text, r"holes?"):
            n = parse_stated_count(
                _patch_text, r"(?:(?:small|little|tiny)\s+)*(?:drywall\s+)?holes?"
            )
            add(action="patch", item="drywall hole", count=n or 1)

    _rewire_text = _sf.strip_excluded_item_clauses(
        _sf.strip_not_in_scope_clauses(text),
        r"\bre-?wir(?:e|ed|ing)\b|\bwhole[-\s]?house\s+electric(?:al)?\b",
    )
    if re.search(r"\brewire\b", _rewire_text, re.I):
        add(action="rewire", item="house")
    try:
        import pricing_engine as _pe_rp
        asks_repipe = _pe_rp.job_asks_for_repipe(text)
    except Exception:
        asks_repipe = False
    if asks_repipe and not _negated(negations, "repipe", "re-pipe"):
        add(action="repipe", item="supply")
    if re.search(
        r"200-amp|200\s*-?\s*a(?:mps?)?\b|panel upgrade|new panel|"
        r"service upgrade|service / panel|\b200-amp service\b|\bamp service\b",
        text,
        re.I,
    ):
        add(action="upgrade", item="panel", count=1)
    _wh_pat = r"\bwater\s*heaters?\b|\bhwh\b|\bhot\s+water\s+tanks?\b"
    if (
        any(
            re.search(_wh_pat, c, re.I)
            and not _EXCLUDE_CUE.search(c)
            and not item_only_negated(c, _wh_pat)
            and not item_only_kept(c, _wh_pat)
            and not _clause_is_remove_only_for_item(c, _wh_pat)
            for c in _split_clauses(text)
        )
        and not _negated(negations, "water heater")
    ):
        add(action="replace", item="water heater", count=1)
    if _clause_asks_install(text, r"\bdishwashers?\b|\bDW\b", skip_kept=True) and not _negated(negations, "dishwasher"):
        add(action="install", item="dishwasher", count=1)
    if _clause_asks_install(text, r"\btoilets?\b", skip_kept=True) and not _negated(negations, "toilet"):
        add(action="install", item="toilet", count=1)
    vanity_text = re.sub(
        r"\bvanit(?:y|ies)\s+(?:faucets?|lights?|light\s+bars?|mirrors?|tops?)\b",
        " ",
        text,
        flags=re.I,
    )
    if _clause_asks_install(vanity_text, r"\bvanit(?:y|ies)\b", skip_kept=True) and not _negated(negations, "vanity"):
        add(action="install", item="vanity", count=1)
    if _clause_asks_install(text, r"\bmicrowaves?\b|\bOTR\b|\bmicro\b", skip_kept=True) and not _negated(
        negations, "microwave"
    ):
        add(action="install", item="microwave", count=1)
    if _clause_asks_install(text, r"floor\s+tile|ceramic\s+floor|porcelain\s+floor") and not _negated(
        negations, "tile", "floor tile"
    ):
        add(action="install", item="floor tile")
    from scope_flags import _BASEBOARD_HEATER_RE

    if _clause_asks_install(_BASEBOARD_HEATER_RE.sub(" ", text), r"\bbaseboards?\b") and not _negated(
        negations, "baseboard"
    ):
        # Only lf tied to baseboard; "Frame walls around 120LF" is not baseboard.
        from job_counts import stated_baseboard_lf

        lf = stated_baseboard_lf(text)
        add(action="install", item="baseboard", count=lf, unit="lf" if lf else None)

    living = _living_sf_from_text(text)
    return asks, living, negations


def _job_has_demo_verb(text: str) -> bool:
    """Gut/gutting/tear out/rip out/strip/knock out/to studs/demo on a room or the house."""
    src = text or ""
    if re.search(_NO_DEMO_PAT, src, re.I):
        return False
    if re.search(r"\bdemo(?:lition)?\b", src, re.I):
        return True
    if re.search(
        rf"(?:{_DEMO_VERB}).{{0,40}}(?:{_ROOM_OR_HOUSE})|"
        rf"(?:{_ROOM_OR_HOUSE}).{{0,40}}(?:{_DEMO_VERB})",
        src,
        re.I,
    ):
        return True
    return bool(
        re.search(
            r"\bgutting\b|\bfull gut\b|\bgut it\b|"
            r"\btear(?:ing)?\s+it\s+out\b|"
            r"\btear(?:ing)?\s+out\b|"
            r"\brip(?:ping)?\s+(?:\w+\s+){0,3}out\b|"
            r"\bstrip(?:ping)?\s+(?:(?:the|a|an)\s+)?(?:room|kitchen|bath|basement|house|home)\b|"
            r"\bknock(?:ing)?\s+out\b|"
            r"\bto\s+(?:the\s+)?studs\b",
            src,
            re.I,
        )
    )


def _nearest_size(text: str, item_pat: str) -> Optional[tuple[float, float]]:
    """WxH belonging to the item, before OR after the item word.

 Room sizes (ft / foot marks / nearer room word) are never an item size.
 """
    best = None
    best_dist = 10**9
    for im in re.finditer(item_pat, text, re.I):
        center = (im.start() + im.end()) // 2
        for sm in re.finditer(
            r"(\d+(?:\.\d+)?)\s*(?:['’′]|ft|feet|foot|in(?:ch(?:es)?)?|[\"”])?\s*"
            rf"(?:long\s+)?{_DIM_SEP}\s*"
            r"(\d+(?:\.\d+)?)\s*(?:['’′]|ft|feet|foot|in(?:ch(?:es)?)?|[\"”])?"
            r"(?:\s*deep)?",
            text,
            re.I,
        ):
            span = sm.group(0)
            if re.search(r"['’′]|\b(?:ft|feet|foot)\b", span, re.I):
                continue
            room, rdist = _nearest_label(text, sm.start(), sm.end(), _ROOM_WORDS)
            if room and rdist < min(abs(sm.start() - im.end()), abs(im.start() - sm.end())):
                continue
            dist = min(abs(sm.start() - im.end()), abs(im.start() - sm.end()), abs(sm.start() - center))
            gap = text[min(sm.end(), im.end()): max(sm.start(), im.start())]
            if len(gap) > 48:
                continue
            if dist < best_dist:
                best_dist = dist
                best = (float(sm.group(1)), float(sm.group(2)))
        for sm in re.finditer(
            r'(\d+(?:\.\d+)?)\s*(?:["”]|in(?:ch(?:es)?)?)?\s*long\b'
            r'.{0,40}?(\d+(?:\.\d+)?)\s*(?:["”]|in(?:ch(?:es)?)?)?\s*deep',
            text,
            re.I | re.S,
        ):
            dist = min(abs(sm.start() - im.end()), abs(im.start() - sm.end()), abs(sm.start() - center))
            if dist < best_dist and dist <= 48:
                best_dist = dist
                best = (float(sm.group(1)), float(sm.group(2)))
    return best


def _living_sf_from_text(text: str) -> Optional[float]:
    """House/living/twin area. A kitchen/bedroom WxH or '300 sf living room' is never living sf."""
    if not re.search(r"\bliving\b(?!\s+room\b)|\bhouse\b|\bhome\b|\btwin\b|\bopa\b", text or "", re.I):
        return None
    generic = r"(?<![\d,])(\d{1,3}(?:,\d{3})+|\d{3,5})\s*(?:sf|sq\.?\s*ft)\b"
    for pat in (
        r"(?<![\d,])(\d{1,3}(?:,\d{3})+|\d{3,5})\s*(?:sf|sq\.?\s*ft)\s*(?:living(?!\s+room\b)|liv\.?\b|house|home|twin)",
        r"living(?!\s+room\b)(?:\s+area|\s+sf)?[^\d]{0,24}(?<![\d,])(\d{1,3}(?:,\d{3})+|\d{3,5})\s*(?:sf|sq)",
        generic,
    ):
        for m in re.finditer(pat, text, re.I):
            raw = m.group(1)
            n = float(raw.replace(",", ""))
            after = text[m.end(): m.end() + 40]
            before = text[max(0, m.start() - 8): m.start()]
            if re.search(r"^\s*(?:-?amp|\ba\b|volts?\b)", after[:12], re.I) or re.search(r"-\s*amp", before + after[:12], re.I):
                continue
            if pat == generic and re.match(
                r"\s*(?:of\s+)?(?:\w+\s+){0,3}?(?:walls?|ceilings?|trim|patch(?:es)?|skim(?:[\s-]?coat)?|drywall|sheetrock|tiles?|living\s+room)\b",
                after,
                re.I,
            ):
                continue
            if 200 <= n <= 20000:
                return n
    return None


# Item patterns for install-class asks. Remove-only never keeps an install ask.
_INSTALL_CLAUSE_PAT = {
    "countertop": (
        r"counter[\s-]?tops?|counters?\b|"
        r"(?:quartz|granite|solid[\s-]?surface|laminate|stone)\s+(?:tops?|counters?)"
    ),
    "sink": r"(?:kitchen\s+)?sinks?|(?:under[\s-]?mount|drop[\s-]?in)\s+sinks?",
    "faucet": r"faucets?",
    "tub/shower faucet": r"(?:tub|shower|\bbath\b(?!room)).{0,24}faucets?|faucets?.{0,24}(?:tub|shower|\bbath\b(?!room))",
    "disposal": r"disposals?",
    "range hood": r"(?:range\s+)?hoods?|microwave[\s-]?hood",
    "cooktop": r"cook\s*tops?|\branges?\b|\bstoves?\b",
    "wall oven": r"(?:wall\s+)?ovens?|cab(?:inet)?[\s-]?mount",
    "backsplash": r"backsplash|backslash|splash",
    "ceiling fan": r"ceil(?:ing|ng)\s+fans?",
    "bath exhaust fan": (
        r"vented\s+bath\s+fans?|bath(?:room)?\s+exhaust(?:\s+fans?)?|"
        r"bath(?:room)?\s+fans?|fart\s+fans?|exhaust\s+fans?|vented\s+fans?|vent\s+fans?"
    ),
    "dishwasher": r"dishwashers?",
    "toilet": r"toilets?",
    "vanity": r"vanit(?:y|ies)",
    "microwave": r"microwaves?",
}


_CABINET_INSTALL_TYPED = re.compile(
    r"\b(?:install\w*|hang\w*|set|replac\w*|put\s+in|add\w*|order\w*)\s+(?:(?:the|new|our|all|some|kitchen|upper|lower|base|"
    r"wall|\d+)\s+)*(?:cabinets?|cabinetry|boxes|uppers?|lowers?)\b|\bnew\s+(?:kitchen\s+)?(?:cabinets?|cabinetry)\b|"
    r"\bhang[\s-]+and[\s-]+set\b|\bnew\s+ones\b", re.I)
def _drop_existing_place_asks(original: str, asks: list) -> list:
    """Ed 8:32 PM ET Nov 23 (via ET): "Replace gas wall oven in existing cabinet and gas cooktop in existing
 countertop" asks for no countertop and no cabinets. A countertop or cabinet-box install ask whose only countertop /
 cabinet word in the typed job is a place ("in / on / under the existing...") is dropped (code and Qwen asks).: also drop a countertop install ask whose only countertop mention is an
 island-attached countertop length ('Install two islands with 8 ft of countertop each.')."""
    try:
        import pricing_engine as _pe
    except Exception:  # pragma: no cover
        return asks
    typed = original or ""
    left = _pe.mask_island_countertop(_pe.mask_existing_place(typed))
    if left == typed:
        return asks
    drop = set()
    if not re.search(r"(?i)counter(?:[\s-]?tops?)?|\btops?\b|quartz|granite|laminate", left):
        drop.add("countertop")
    if _pe.EXISTING_PLACE.search(typed) and not _pe.job_asks_for_cabinets(left):
        drop.add("cabinet boxes")
    return [a for a in asks if not (_norm_item(a.item) in drop
                                    and str(a.action or "").lower() in {"install", "hang-and-set", "set", "replace"})]




def _drop_cabinet_install_not_asked(original: str, asks: list) -> list:
    """ / / / / step 1: drop any cabinet-box or island install / hang-and-set ask
 when the shared cabinet-ask check (pricing_engine.job_asks_for_cabinets) says the typed job does not ask for
 cabinets (reinstall existing, already-in, painted island, bare island / stays / no island / remove island,
 hang-and-set drywall / doors, etc.)."""
    try:
        import pricing_engine as _pe
    except Exception:  # pragma: no cover
        return asks
    typed = original or ""
    if _pe.job_asks_for_cabinets(typed) or _pe.job_asks_for_cabinets(normalize_job(typed)):
        return asks
    return [a for a in asks if not (_norm_item(a.item) in {"cabinet boxes", "island"}
                                    and str(a.action or "").lower() in {"install", "hang-and-set", "set", "replace"})]


_COUNT_WORDS = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight", 9: "nine",
                10: "ten", 11: "eleven", 12: "twelve", 13: "thirteen", 14: "fourteen", 15: "fifteen", 16: "sixteen",
                17: "seventeen", 18: "eighteen", 19: "nineteen", 20: "twenty"}


def _box_count_typed(normalized: str, count: object, unit: object = None) -> bool:
    """True when the typed job (islands and their lengths taken out) states this cabinet box count."""
    if str(unit or "").strip().lower().rstrip(".") in {"lf", "ft", "feet", "foot", "in", "inch", "inches", "sf"}:
        return False  # a length is never a box count (the model put the island's 8 lf on the cabinet ask)
    if not re.search(r"(?i)\bislands?\b", normalized or ""):
        return True  # scope only: no island in the job, keep the model's count (e.g. 6 uppers + 6 lowers = 12)
    try:
        n = int(float(count))
    except (TypeError, ValueError):
        return True
    try:
        import pricing_engine as _pe
        # the island count itself ("2 islands", "two new islands") is never a box count
        text = re.sub(r"(?i)\b(?:\d+|one|two|three|four|five|six|both|a\s+pair\s+of)\s+((?:(?:new|kitchen|center|centre)\s+)*"
                      r"islands?)\b", r"\1", normalized or "")
        text = _pe.without_island(text)  # already prepared; never job_for_model (it re-enters the reader)
    except Exception:
        return True  # fail open: keep the model's count rather than guess
    word = _COUNT_WORDS.get(n)
    pat = rf"(?<![\d.]){n}(?![\d.])" + (rf"|\b{word}\b" if word else "")
    if re.search(pat, text, re.I):
        return True
    # any other cabinet count still typed once the islands are out (a sum like "4 uppers + 4 lowers") keeps it
    return bool(re.search(r"(?i)(?<![\d.])\d+(?![\d.])|\b(?:%s|dozen)\b" % "|".join(_COUNT_WORDS.values()), text))


def validate_asks(
    normalized: str,
    asks: list[Ask],
    living_sf: Optional[float],
    negations: list[str],
) -> tuple[list[Ask], Optional[float], list[str]]:
    """Sanity checks in code. Drop ungrounded asks. Cap living_sf vs amps."""
    notes: list[str] = []
    text = (normalized or "").lower()
    if count_is_vague(normalized):
        notes.append(COUNT_NEEDED_NOTE)
    else:
        try:
            import pricing_engine as _pe
            if _pe._bath_fan_count_is_vague(normalized) and COUNT_NEEDED_NOTE not in notes:
                notes.append(COUNT_NEEDED_NOTE)
        except Exception:
            pass
    drop_loads = count_is_vague(normalized, r"loads?|runs?|trips?|dump(?:ster)?s?")
    drop_holes = count_is_vague(normalized, r"holes?")
    _pe_punch = None
    try:
        import pricing_engine as _pe_punch
        rehang_punch = bool(_pe_punch._is_kitchen_punch(normalized)) and not _pe_punch._hang_and_set_phrase_asked(normalized)
    except Exception:
        rehang_punch = False
    grounded: list[Ask] = []
    for ask in asks:
        if ask.negated:
            grounded.append(ask)
            continue
        item = _norm_item(ask.item, text)
        if item == "bath exhaust fan" and _norm_item(ask.item) == "ceiling fan":
            ask.item = "bath exhaust fan"
            ask.new_location = False
        if drop_loads and item in {"dump", "haul", "demolition"}:
            continue
        if drop_holes and item == "drywall hole":
            continue
        if _ask_is_negated(item, negations):
            continue
        if ask.action == "hang-and-set":
            # Qwen sometimes labels hang rock as hang-and-set (cabinet action). Remap to install
            # when the item is sheetrock/drywall/rock; otherwise drop unless the job is cabinets.
            if re.search(r"sheet\s*rock|drywall|\brock\b", str(ask.item or ""), re.I):
                ask.action = "install"
            elif rehang_punch and item in {"cabinet boxes", "island"}:
                #"Rehang two kitchen cabinets" is the per-box punch (Hang wall /
                # Set base). A hang-and-set sentence here wiped the per-box line -> no quote.
                continue
            elif _pe_punch is not None and not _pe_punch.job_asks_for_cabinets(normalized):
                continue
        if ask.action == "repipe" and _pe_punch is not None and not _pe_punch.job_asks_for_repipe(normalized):
            continue
        if not _grounded_in_text(text, ask):
            continue
        # the model moved the island count onto the cabinet ask
        # ("Install new cabinets and two islands." read as "Hang and set 2 cabinet boxes."), so 2 boxes sized the small
        # package. A cabinet box count is kept only when the typed job states one (islands taken out first).
        if item == "cabinet boxes" and ask.count and not _box_count_typed(normalized, ask.count, ask.unit):
            ask.count = None
        # Remove-only never seeds Install/Replace — need install|replace|new|R&R in-clause.
        if (ask.action or "").lower() in {"install", "replace", "new", "swap", "mount"}:
            item_pat = _INSTALL_CLAUSE_PAT.get(item)
            if item_pat and not _clause_asks_install(normalized, item_pat):
                # New-location ceiling fan still needs the words "ceiling fan".
                # A bare bath-fan synonym is the new-install line with no verb.
                keep_ceiling_new = (
                    item == "ceiling fan"
                    and ask.new_location
                    and re.search(r"ceil(?:ing|ng)\s+fans?", normalized or "", re.I)
                )
                keep_bare_bath = item == "bath exhaust fan"
                if not (keep_ceiling_new or keep_bare_bath):
                    continue
        if ask.unit in {"amp", "volt", "a", "v"}:
            ask.width = None
            ask.height = None
            ask.unit = None
        if ask.item and _norm_item(ask.item) in {
            "countertop", "backsplash", "cabinet boxes", "wall oven", "sink",
        }:
            if ask.width and ask.height and (ask.unit in {None, "in", "inch", "inches"}):
                ask.unit = "in"
        grounded.append(ask)

    has_full_paint = any(
        a.action == "paint" and not a.negated and _norm_item(a.item) == "paint"
        for a in grounded
    ) or bool(re.search(r"\bpaint\b.{0,40}\b(?:walls?|ceiling)", text, re.I) and re.search(r"\bcoats?\b", text, re.I))
    if has_full_paint:
        grounded = [
            a for a in grounded
            if not (a.action == "touch-up" or (a.action == "paint" and a.item and "touch" in a.item.lower()))
        ]

    if living_sf is not None:
        if living_sf in {200.0} and re.search(r"200-amp|200amp|\b200\s*a\b", text):
            alt = _living_sf_from_text(normalized)
            if alt and alt != 200:
                living_sf = alt
            elif alt is None:
                living_sf = None
                notes.append("Living area not read from amps or volts.")
        if living_sf is not None and not re.search(
            r"\bliving\b(?!\s+room\b)|\bhouse\b|\bhome\b|\btwin\b|\bopa\b", text, re.I
        ):
            living_sf = None
        if living_sf is not None:
            for m in re.finditer(
                rf"(\d+(?:\.\d+)?)\s*['’′]?\s*[x×]\s*(\d+(?:\.\d+)?)\s*['’′]?",
                normalized or "",
            ):
                area = float(m.group(1)) * float(m.group(2))
                if abs(area - living_sf) < 1.5 and re.search(
                    _ROOM_WORDS,
                    (normalized or "")[max(0, m.start() - 48): m.end() + 48],
                    re.I,
                ):
                    if not re.search(r"\bliving\b(?!\s+room\b)|\btwin\b|\bopa\b", text, re.I):
                        living_sf = None
                        break
    no_circuit = "circuit" in {n.split()[0] for n in negations} or any(
        "circuit" in n for n in negations
    )
    if no_circuit:
        grounded = [
            a for a in grounded
            if _norm_item(a.item) not in {"240v circuit", "home-run circuit"}
        ]
    return grounded, living_sf, notes


def _ask_is_negated(item: str, negations: list[str]) -> bool:
    item = (item or "").lower()
    item_toks = set(item.split())
    aliases = {
        "cabinet": "cabinet boxes",
        "cabinets": "cabinet boxes",
        "boxes": "cabinet boxes",
        "floor": "flooring",
        "floors": "flooring",
        "paint": "paint",
        "circuit": "circuit",
    }
    for n in negations:
        if not n:
            continue
        n = n.lower().strip()
        # Exact item / leading phrase only — never "demo" vs "dump".
        if n == item or n.split()[0] == item:
            return True
        if item in {n, n.split()[0]}:
            return True
        n_tok = n.split()[0]
        if n_tok in item_toks or aliases.get(n_tok) == item:
            return True
        if "circuit" in n and "circuit" in item:
            return True
        if n_tok in {"cabinet", "cabinets", "boxes"} and item == "cabinet boxes":
            if "there" in n or "fixture" in n:
                continue
            return True
        if n_tok in {"demo", "demolition"} and item in {"demolition", "demo"}:
            return True
    return False


def _grounded_in_text(text: str, ask: Ask) -> bool:
    item = _norm_item(ask.item, text or "")
    text = text or ""
    if item == "bath exhaust fan":
        try:
            import pricing_engine as _pe
            return _pe._text_has_bath_fan(text)
        except Exception:
            return bool(re.search(r"bath|exhaust|fart|vent", text, re.I))
    if item == "ceiling fan":
        if re.search(r"ceil(?:ing|ng)\s+fans?", text, re.I):
            return True
        try:
            import pricing_engine as _pe
            stripped = _pe._mask_non_bath_fans(text)
            if _pe._BATH_FAN_WORD_RE.search(stripped):
                return False
            return bool(re.search(r"\bfans?\b", stripped, re.I))
        except Exception:
            return bool(re.search(r"ceiling\s+fan", text, re.I))
    if item == "cabinet boxes":
        text = re.sub(r"cabinet[\s-]?mount(?:ed)?\s+ovens?", " ", text, flags=re.I)
        text = re.sub(r"cab[\s-]?mount(?:ed)?\s+ovens?", " ", text, flags=re.I)
    if item == "cooktop":
        text = re.sub(r"\bover[\s-]?the[\s-]?range\b|\botr\b", " ", text, flags=re.I)
        text = re.sub(r"range\s+hoods?", " ", text, flags=re.I)
    if item == "paint":
        # Mud coats are drywall finish, not paint coats.
        text = _MUD_COATS.sub(" ", text)
    tokens = {
        "cabinet boxes": r"cabinets?|boxes|bx|island|uppers?|lowers?|hang\s+and\s+set",
        "island": r"island",
        "countertop": r"counter|quartz|granite|laminate|tops?\b",
        "sink": r"\bsink",
        "faucet": r"faucet",
        "tub/shower faucet": r"faucet",
        "disposal": r"disposal",
        "range hood": r"hood",
        "cooktop": r"cook\s*top|\brange\b",
        "wall oven": r"oven|cab(?:inet)?[\s-]?mount",
        "backsplash": r"backsplash|backslash",
        "ceiling fan": r"ceil(?:ing|ng)\s+fans?",
        "bath exhaust fan": (
            r"bath(?:room)?\s+fans?|bath(?:room)?\s+exhaust|fart\s+fans?|"
            r"exhaust\s+fans?|vent\s+fans?|vented\s+fans?"
        ),
        "home-run circuit": r"home-?run|dedicated circuit|from the panel|new circuit",
        "240v circuit": r"240|new circuit|dedicated",
        "tub/shower valve": r"valve",
        "demolition": r"demo|tear[\s-]?out|\bgut|\brip(?:ping)?\s+(?:\w+\s+){0,3}out|\bstrip|\bknock(?:ing)?\s+out|\bstuds\b",
        "dump": r"dump|haul|load|run|trip|junk|trash|debris",
        "haul": r"dump|haul|load|run|trip|junk|trash|debris",
        "appliance": r"appliance|oven|old one|haul old|get rid of",
        # "prime the patches" alone is not paint (no paint unless the job says paint).
        "paint": r"paint|touch[-\s]?up|\bcoats?\b",
        "drywall hole": r"hole|patch|spackle|sheetrock",
        "house": r"rewire|house|home",
        "supply": r"re-?pipe|pex|supply",
        "panel": r"panel upgrade|200-amp|new panel|service",
        "water heater": r"water\s*heater|\bhwh\b",
        "dishwasher": r"dishwashers?",
        "toilet": r"toilets?",
        "vanity": r"vanit(?:y|ies)",
        "microwave": r"microwaves?",
        "floor tile": r"floor\s+tile|ceramic\s+floor|porcelain\s+floor",
        "baseboard": r"baseboards?",
    }
    pat = tokens.get(item)
    if pat:
        return bool(re.search(pat, text, re.I))
    return bool(item) and item.split()[0] in text


def _is_install_action(action: Optional[str]) -> bool:
    """True for install|replace|new|R&R-class actions. Bare remove/tear-out is not."""
    a = (action or "").lower().strip()
    if not a or a in {"remove", "tear-out", "tear out", "demo", "demolish", "haul"}:
        return False
    return a in {
        "install", "replace", "new", "swap", "mount", "hang", "set",
        "remove and replace", "r&r",
    } or a.startswith("install") or a.startswith("replace")


def _plural(n: int, singular: str, plural: Optional[str] = None) -> str:
    """'1 dump load' / '2 dump loads'. n is already an int count."""
    word = singular if n == 1 else (plural or f"{singular}s")
    return f"{n} {word}"


# the Qwen read can tag fixture rough-in work ("rough wiring for 3
# recessed lights", "run new supply and drain lines for a toilet") as rewire / repipe. Those
# render as whole-house living-sf lines, flip the job to systems-only, and empty a General
# board. A whole-house sentence needs whole-house words in the job, the same words the
# no-Qwen read keys on, or an ask item that is the house itself.
_WHOLE_HOUSE_TEXT = {
    "rewire": re.compile(
        r"\bre-?wire\b|\bwhole[\s-]?(?:house|home)\s+(?:electric(?:al)?|wiring)|"
        r"\b(?:all\s+new|new)\s+wiring\s+throughout|\bwiring\s+throughout",
        re.I,
    ),
    "repipe": re.compile(
        r"\bre-?pipe|\brepipe|\bpex\b|\bwhole[\s-]?(?:house|home)\s+(?:plumbing|supply)|"
        r"\b(?:all\s+new|new)\s+(?:supply\s+)?plumbing\s+throughout",
        re.I,
    ),
}
_WHOLE_HOUSE_ITEM = re.compile(r"^(?:the\s+)?(?:whole\s+|entire\s+)?(?:house|home|building|supply)$", re.I)


def _whole_house_system_ask(kind: str, ask: "Ask", text: str) -> bool:
    if _WHOLE_HOUSE_TEXT[kind].search(text or ""):
        return True
    return bool(_WHOLE_HOUSE_ITEM.match(str(ask.item or "").strip()))


def canonical_job(normalized: str, asks: list[Ask], living_sf: Optional[float], negations: list[str]) -> str:
    """Engine-facing text: normalized job plus canonical task sentences from asks."""
    asks = _dedupe_install_asks(asks)
    parts = [normalized.strip()]
    extra: list[str] = []
    if living_sf and not re.search(r"\bliving\b", normalized, re.I):
        extra.append(f"{int(living_sf) if living_sf == int(living_sf) else living_sf} sf living.")
    for n in negations:
        if not isinstance(n, str) or n.strip().startswith("{") or "action" in n:
            continue
        extra.append(f"No {n}.")
    for ask in asks:
        if not isinstance(ask.item, str) or str(ask.item).startswith("{"):
            continue
        if ask.negated:
            extra.append(f"No {ask.item}.")
            continue
        item = _norm_item(ask.item)
        action = ask.action
        size = ""
        if ask.width and ask.height:
            mark = '"' if (ask.unit or "in") in {"in", "inch", "inches"} else "'"
            size = f' {ask.width:g}{mark} x {ask.height:g}{mark}'
        if item == "cabinet boxes" and action in {"hang-and-set", "install", "set"}:
            n = int(ask.count or 0)
            if n:
                extra.append(f"Hang and set {n} cabinet boxes.")
            else:
                extra.append("Hang and set kitchen cabinets.")
        elif item == "island":
            extra.append("Kitchen island.")
        elif item == "countertop":
            # Remove-only asks must not seed Install (demo covers tear-out).
            if _is_install_action(action):
                extra.append(f"Install countertop{size}.")
        elif item == "sink":
            if _is_install_action(action):
                # Vanity jobs must not grow a kitchen-sink pin (that pin
                # used to invent bare Sink beside Install single vanity).
                has_vanity = any(
                    isinstance(getattr(a, "item", None), str)
                    and _norm_item(a.item) == "vanity"
                    and not getattr(a, "negated", False)
                    for a in asks
                )
                vanity_sink_text = bool(
                    re.search(
                        r"\b(?:bath(?:room)?|vanity)\s+sinks?\b|"
                        r"\bsinks?\b.{0,24}\b(?:bath(?:room)?|vanity)\b|"
                        r"\bsink\s+vanit(?:y|ies)\b|"
                        r"\bvanit(?:y|ies)\s+sinks?\b",
                        normalized or "",
                        re.I,
                    )
                )
                if not has_vanity and not vanity_sink_text:
                    extra.append("Install kitchen sink.")
        elif item == "tub/shower faucet":
            if _is_install_action(action):
                verb = "Replace" if (action or "").lower() == "replace" else "Install"
                extra.append(f"{verb} tub/shower faucet.")
        elif item == "faucet":
            if _is_install_action(action):
                verb = "Replace" if (action or "").lower() == "replace" else "Install"
                extra.append(f"{verb} faucet.")
        elif item == "disposal":
            if _is_install_action(action):
                extra.append("Install garbage disposal.")
        elif item == "range hood":
            if _is_install_action(action):
                extra.append("Install range hood.")
        elif item == "cooktop":
            if _is_install_action(action):
                # Freestanding range/stove install — never "Replace gas cook top".
                src = normalized or ""
                src_no_hood = re.sub(r"range\s+hoods?", " ", src, flags=re.I)
                src_no_hood = re.sub(
                    r"\bover[\s-]?the[\s-]?range\b|\botr\b", " ", src_no_hood, flags=re.I
                )
                if re.search(
                    r"freestanding\s+ranges?|(?:install|new|replace).{0,40}"
                    r"(?:gas|electric)?\s*(?:freestanding\s+)?(?:ranges?|stoves?)\b",
                    src_no_hood,
                    re.I,
                ) or (
                    re.search(r"\branges?\b|\bstoves?\b", src_no_hood, re.I)
                    and not re.search(r"cook\s*tops?", src_no_hood, re.I)
                ):
                    fuel = (
                        "electric"
                        if re.search(r"\belectric\b", src, re.I)
                        and not re.search(r"\bgas\b", src, re.I)
                        else "gas"
                    )
                    if fuel == "gas" and not re.search(r"\bgas\b", src, re.I):
                        #gas only when the scope says gas; a 240V / amps circuit for it means electric.
                        from job_counts import range_circuit_says_electric

                        if range_circuit_says_electric(src):
                            fuel = "electric"
                    sm = re.search(
                        r"\b(\d{2})\s*(?:[\"”]|in(?:ch(?:es)?)?)?\s*"
                        r"(?:gas|electric|freestanding)?\s*(?:freestanding\s+)?"
                        r"(?:gas|electric)?\s*(?:ranges?|stoves?)\b",
                        src_no_hood,
                        re.I,
                    )
                    if sm and 20 <= int(sm.group(1)) <= 48:
                        extra.append(f'Hook up new {int(sm.group(1))}" {fuel} range.')
                    else:
                        extra.append(f"Hook up new {fuel} range.")
                else:
                    extra.append("Hook up gas cooktop.")
        elif item == "wall oven":
            if _is_install_action(action):
                extra.append("Install wall oven in existing cabinet.")
        elif item == "backsplash":
            if _is_install_action(action) or (action or "").lower() in {"tile", "replace"}:
                extra.append(f"Tile backsplash{size}.")
        elif item == "ceiling fan":
            if _is_install_action(action) or ask.new_location:
                if ask.new_location:
                    extra.append("Install a ceiling fan in a new location.")
                else:
                    extra.append("Replace ceiling fan.")
        elif item == "bath exhaust fan":
            n = int(ask.count or 1) or 1
            action_l = (action or "").lower()
            # Qwen often adds a separate "remove" ask beside remove-and-replace.
            # That is not a new fan. The replace ask already states the sell line.
            if action_l == "remove":
                pass
            elif action_l in {"replace", "swap"}:
                if n == 1:
                    extra.append("Replace bathroom exhaust fan.")
                else:
                    extra.append(f"Replace {n} bathroom exhaust fans.")
            else:
                if n == 1:
                    extra.append("Install a new bathroom exhaust fan.")
                else:
                    extra.append(f"Install {n} new bathroom exhaust fans.")
        elif item == "home-run circuit":
            extra.append("New home-run circuit from the panel.")
        elif item == "240v circuit":
            extra.append("New 240V circuit.")
        elif item == "tub/shower valve":
            extra.append("Tub/shower valve rough-in in the same location, walls open.")
        elif item == "demolition":
            extra.append(f"Demolition with {_plural(int(ask.count or 1), 'dump load')}.")
        elif item == "dump":
            extra.append(f"Haul {_plural(int(ask.count or 1), 'load')} to the dump. No demo.")
        elif item == "appliance":
            extra.append("Haul away the old appliance.")
        elif action == "touch-up" or (item == "paint" and action == "touch-up"):
            extra.append("Touch up paint.")
        elif item == "paint" and action == "paint":
            extra.append("Paint walls and ceiling, 2 coats.")
        elif item == "drywall hole":
            hole_n = ask.count
            if (ask.unit or "") in {"ft", "feet", "foot", "lf", "in", "inch", "inches"}:
                hole_n = 1
            extra.append(
                f"Patch-only visit. {_plural(int(hole_n or 1), 'small drywall hole')}."
            )
        elif action == "rewire":
            if _whole_house_system_ask("rewire", ask, normalized):
                extra.append("Whole-house rewire.")
        elif action == "repipe":
            import pricing_engine as _pe_wh

            # (11:38 AM ET): a short re-pipe at the water heater is its own $N line, never the
            # whole-house re-pipe. step 2 + require job_asks_for_repipe(normalized) ("no re-pipe" excluded).
            if (_pe_wh.job_asks_for_repipe(normalized)
                    and _whole_house_system_ask("repipe", ask, normalized)
                    and _pe_wh.water_heater_plumbing_ask(normalized) not in {"short", "over"}):
                extra.append("Full supply re-pipe.")
        elif item == "panel":
            extra.append("New 200A panel.")
        elif item == "water heater":
            extra.append("New water heater.")
        elif item == "dishwasher":
            if _is_install_action(action):
                extra.append("Install dishwasher.")
        elif item == "toilet":
            if _is_install_action(action):
                extra.append("Install toilet.")
        elif item == "vanity":
            if _is_install_action(action):
                extra.append("Install vanity.")
        elif item == "microwave":
            if _is_install_action(action):
                extra.append("Mount microwave.")
        elif item == "floor tile":
            if _is_install_action(action):
                extra.append("Install ceramic floor tile.")
        elif item == "baseboard":
            if _is_install_action(action):
                # Only an lf the job ties to baseboard; a Qwen count from the frame lf is not one.
                from job_counts import stated_baseboard_lf

                n = stated_baseboard_lf(normalized)
                extra.append(
                    f"Install baseboard{f' {int(n) if n and n == int(n) else n} lf' if n else ''}."
                )
        if ask.new_location and item == "ceiling fan":
            extra.append("Where there is no fixture now.")
    # Keep order stable and unique. Seed from body so asks don't re-append
    # the same sentence (Install toilet + Install toilet.).
    def _dedupe_key(line: str) -> str:
        return re.sub(r"[.\s]+$", "", (line or "").strip().lower())

    seen: set[str] = set()
    for part in parts:
        for line in str(part).splitlines():
            key = _dedupe_key(line)
            if key:
                seen.add(key)
    for line in extra:
        key = _dedupe_key(line)
        if not key or key in seen:
            continue
        seen.add(key)
        parts.append(line)
    return "\n".join(parts)


def paint_area_cap_note(job: str, wall_sf: float, ceiling_sf: float) -> Optional[str]:
    """If paint area is larger than named-room math, callers drop paint to this note."""
    rooms = []
    for m in re.finditer(
        rf"(\d+(?:\.\d+)?)\s*['’′]?\s*[x×]\s*(\d+(?:\.\d+)?)\s*['’′]?\s*(?:ft|feet|foot)?\s*({_ROOM_WORDS})",
        job or "",
        re.I,
    ):
        rooms.append((float(m.group(1)), float(m.group(2))))
    for m in re.finditer(
        rf"({_ROOM_WORDS})\s+(\d+(?:\.\d+)?)\s*['’′]?\s*[x×]\s*(\d+(?:\.\d+)?)",
        job or "",
        re.I,
    ):
        rooms.append((float(m.group(2)), float(m.group(3))))
    if not rooms:
        return None
    allow_w = 0.0
    allow_c = 0.0
    for w, l in rooms:
        if min(w, l) < 3:
            continue
        allow_w += 2 * (w + l) * 8
        allow_c += w * l
    if allow_w <= 0:
        return None
    if wall_sf > allow_w * 1.15 or ceiling_sf > allow_c * 1.15:
        # A stated paint sf that is the room math itself ("Bathroom 12x5 plus 6x3 alcove": walls 416
        # sf, ceiling 78 sf from paint_materials.paint_spaces, which prices the board) is not larger than the rooms.
        # The note stays for a paint sf that really exceeds them (a stated sf, or a read's text that adds area).
        try:
            import paint_materials as _pm

            spaces = _pm.paint_spaces(job or "")   # Ed's locked paint-area rule: only the sized spaces the job paints
            room_w = sum(float(sp.get("wall_sf") or 0) for sp in spaces)
            room_c = sum(float(sp.get("ceil_sf") or 0) for sp in spaces)
        except Exception:
            room_w = room_c = 0.0
        if room_w > 0 and wall_sf <= room_w * 1.15 and ceiling_sf <= room_c * 1.15:
            return None
        return "Paint area larger than the named room math allows; walkthrough for paint sf."
    return None


def lookup_job(job: str) -> Optional[JobRead]:
    """Return a cached read without calling Qwen. Matches original or prepared text."""
    text = job or ""
    off = qwen_off()
    # An Off build never reuses a Qwen read, and a Qwen build never reuses an Off read.
    for cache in (_CACHE, _CACHE_BY_PREP):
        hit = cache.get(text)
        if hit is not None and bool(getattr(hit, "qwen_off", False)) == off:
            return hit
    return None


def read_job(job: str, *, use_qwen: Optional[bool] = None) -> JobRead:
    original = job or ""
    cached = lookup_job(original)
    if cached is not None:
        LAST_READ.update(
            seconds=cached.qwen_seconds,
            used_qwen=cached.used_qwen,
            error=cached.error,
        )
        return cached
    normalized = normalize_job(original)
    code_asks, living, negations = code_parse_asks(normalized)
    used_qwen = False
    qwen_seconds = None
    error = None
    qwen_asks: list[Ask] = []
    off = qwen_off()
    if use_qwen is None:
        use_qwen = not off and not _called_from_unittest()
    if use_qwen:
        data, error, qwen_seconds = qwen_read_asks(normalized)
        if data:
            used_qwen = True
            for row in data.get("asks") or []:
                ask = _ask_from_dict(row)
                if ask:
                    qwen_asks.append(ask)
            q_liv = data.get("living_sf")
            try:
                q_liv_f = float(q_liv) if q_liv not in (None, "") else None
            except (TypeError, ValueError):
                q_liv_f = None
            if q_liv_f and living is None:
                living = q_liv_f
            for n in data.get("negations") or []:
                if not isinstance(n, str) or not n.strip():
                    continue
                if n.lower() not in negations:
                    negations.append(n.lower())
    merged = _merge_asks(code_asks, qwen_asks)
    merged = _drop_cabinet_install_not_asked(original, merged)
    merged = _drop_existing_place_asks(original, merged)
    asks, living, notes = validate_asks(normalized, merged, living, negations)
    engine = canonical_job(normalized, asks, living, negations)
    result = JobRead(
        original=original,
        normalized=normalized,
        asks=asks,
        living_sf=living,
        negations=negations,
        notes=notes,
        text_for_engine=engine,
        used_qwen=used_qwen,
        qwen_seconds=qwen_seconds,
        error=error,
        qwen_off=off,
    )
    _CACHE[original] = result
    if result.text_for_engine:
        _CACHE_BY_PREP[result.text_for_engine] = result
    if result.normalized:
        _CACHE_BY_PREP[result.normalized] = result
    LAST_READ.update(seconds=qwen_seconds, used_qwen=used_qwen, error=error)
    return result


def _is_install_class_action(action: Optional[str]) -> bool:
    """install-class = _is_install_action OR action in {tile, replace}."""
    a = (action or "").lower().strip()
    return _is_install_action(a) or a in {"tile", "replace"}


def _ask_merge_key(ask: Ask) -> tuple:
    """Grouping key for merge/dedupe. Install-class actions share one
 bucket per (item, negated) so e.g. 'install' and 'tile' asks for the
 same item count as one ask — at most one install sentence per item."""
    if _is_install_class_action(ask.action):
        return ("__install__", _norm_item(ask.item), ask.negated)
    return ask.key()


def _fill_ask_from(existing: Ask, other: Ask) -> None:
    """Keep the richer size/count on `existing`; fill whichever is missing
 from `other` (whichever ask has the richer size/count wins)."""
    if existing.count is None:
        existing.count = other.count
    elif (
        other.count
        and existing.count == 1
        and other.count not in (None, 1)
        and (other.unit or "") not in {
            "ft", "feet", "foot", "in", "inch", "inches", "lf", "sf",
        }
    ):
        existing.count = other.count
    if existing.width is None and other.width is not None:
        existing.width = other.width
        existing.height = other.height
        existing.unit = existing.unit or other.unit
    elif existing.height is None and other.height is not None:
        existing.height = other.height
        existing.unit = existing.unit or other.unit
    if other.new_location:
        existing.new_location = True
    if not existing.action and other.action:
        existing.action = other.action


def _dedupe_install_asks(asks: list[Ask]) -> list[Ask]:
    """Collapse multiple install-class asks for the same (item, negated)
 into one, keeping the richer size/count. Safety net for canonical_job
 in case asks arrive pre-merged (or merged outside _merge_asks)."""
    out: list[Ask] = []
    index: dict[tuple, int] = {}
    for ask in asks:
        if _is_install_class_action(ask.action):
            k = _ask_merge_key(ask)
            if k in index:
                _fill_ask_from(out[index[k]], ask)
                continue
            index[k] = len(out)
        out.append(ask)
    return out


def _merge_asks(code: list[Ask], qwen: list[Ask]) -> list[Ask]:
    out = list(code)
    seen = {_ask_merge_key(a) for a in out}
    for ask in qwen:
        k = _ask_merge_key(ask)
        if k in seen:
            # Fill missing count/size from Qwen onto the matching code ask
            # (install-class actions match by item regardless of the exact
            # action word — install/tile/replace are the same ask).
            for existing in out:
                if _ask_merge_key(existing) == k:
                    _fill_ask_from(existing, ask)
                    break
            continue
        seen.add(k)
        out.append(ask)
    return _dedupe_install_asks(out)


def prepare_job(job: str) -> str:
    """Text the rest of the engine should read."""
    hit = lookup_job(job or "")
    if hit is not None:
        LAST_READ.update(
            seconds=hit.qwen_seconds,
            used_qwen=hit.used_qwen,
            error=hit.error,
        )
        return hit.text_for_engine
    return read_job(job).text_for_engine


def clear_cache() -> None:
    _CACHE.clear()
    _CACHE_BY_PREP.clear()
