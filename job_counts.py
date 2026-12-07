"""Count doors and recessed lights the way Ed types them. Shared by labor + takeoff."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

# prehung / pre-hung / pre hung
PREHUNG = r"pre[\s-]?hung"

_NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
}
_COUNT = r"(\d+|" + "|".join(_NUMBER_WORDS) + r")"


# Same recessed-can / wafer line. Do not invent a new price.
# Bare "recessed" counts as a recessed light only when followed by a light noun or by
# end/punctuation/preposition (never "recessed medicine cabinets", "recessed shower niches",
# "recessed troffer", "recessed panel doors").
CAN_LIGHT = (
    r"\b(?:can\s+lights?|cans?|"
    r"recessed(?:\s+(?:(?:led|canless|ic[-\s]?rated|slim|dimmable)\s+)?(?:lights?|lighting|cans?|wafers?|pucks?|downlights?|fixtures?)\b|"
    r"(?=\s*(?:$|[,.;:!?/)]|\b(?:in|at|on|over|above|under|around|throughout|for|with|without|and|or|&|to|from|per|each|total|only|installed|added|new)\b)))|"
    r"recess\s+(?:lights?|cans?)|"
    r"wafer\s+lights?|wafers?|"
    r"puck\s+lights?|pucks?|"
    r"slim\s+led(?:s|\s+lights?)?|"
    r"pot\s+lights?)"
)


def job_count(job: str, pattern: str, default: int = 0) -> int:
    match = re.search(pattern, (job or "").lower())
    if not match:
        return default
    for group in match.groups():
        if group:
            return int(group)
    return default


def count_can_lights(job: str) -> int:
    """N cans / recessed lights / wafers / pucks / slim LEDs / pot lights.

 Light words between the count and the light keep the count: "4 LED recessed lights",
 "6 new IC-rated cans". Size pairs like "2x4" are stripped first.
 """
    return job_count(
        strip_size_pairs(strip_incidental_device_text(job)),
        rf"(?<![\d./-])\b(\d+)\s*(?:(?:new|additional|led|ic[-\s]?rated|canless|dimmable|slim|"
        rf"\d+(?:\.\d+)?\s*-?\s*(?:inch(?:es)?|in\.?|\"))\s+){{0,3}}{CAN_LIGHT}",
    )


# Outlet / GFCI typo and plural forms. Apostrophes are normalized to ASCII first.
PLAIN_OUTLET_WORD = r"(?:(?:out\s+let|outlet|plug|receptacle)(?:s|'s|s')?|recs\b)"
GFCI_WORD = r"(?:gfci|gfi)(?:s|'s|s')?"
GFCI_DEVICE_WORD = rf"(?:{GFCI_WORD})(?:\s+{PLAIN_OUTLET_WORD})?"
SWITCH_WORD = r"switch(?:es|'s|s')?"

_SUBSET_GFCI_RE = re.compile(
    r"\bincluding\b|\bincl\.?\b|\bof\s+which\b|\bof\s+them\b|"
    rf"\bwith\s+{_COUNT}\s+{GFCI_WORD}",
    re.I,
)


def normalize_elec_text(job: str) -> str:
    """Lowercase and flatten curly / backtick apostrophes so typo forms match."""
    text = (job or "").lower()
    for src in ("\u2019", "\u2018", "\u201b", "`", "\u00b4"):
        text = text.replace(src, "'")
    return re.sub(r"\s+", " ", text)


def _token_to_int(raw: str) -> int:
    raw = (raw or "").lower()
    if raw.isdigit():
        return int(raw)
    return _NUMBER_WORDS.get(raw, 0)


# Shared tolerant count reader: allow up to a few qualifier/adjective words (and measurement
# qualifiers like "40 gal", "52 inch", "20 amp") between a count and its noun without bleeding
# across conjunctions, prepositions, units, or verbs.
_QUAL_STOP = (
    r"and|or|to|for|with|without|from|in|on|at|by|of|into|onto|through|thru|per|plus|vs|than|then|"
    r"the|a|an|this|that|these|those|my|our|their|up|down|around|near|past|behind|beside|under|over|"
    r"between|across|along|until|toward|towards|after|before|during|since|where|when|while|"
    r"all|both|each|every|same|other|another|also|still|just|only|"
    r"no|not|skip|excluding|except|kept|stays?|remains?|"
    r"sf|sqft|lf|ft|feet|foot|inch|inches|gal|gallons?|amp|amps|volt|volts|v|w|watts?|btu|"
    r"coats?|sides?|days?|hours?|hrs?|"
    r"packs?|boxes?|rolls?|sheets?|bags?|tubes?|cans?|bottles?|"
    r"rooms?|walls?|ceilings?|floors?|houses?|homes?|apartments?|units?|stories?|story|"
    r"lvp|vinyl|tile|flooring|carpet|hardwood|laminate|drywall|sheetrock|baseboard|trim|casing|molding|"
    r"install\w*|replace\w*|remov\w*|paint\w*|patch\w*|hang\w*|mount\w*|set\w*|add\w*|run\w*|build\w*|frame\w*"
)
_QUAL_EXISTING = r"existing|old|current"


def _qual_gap_pattern(
    max_words: int = 4,
    *,
    allow_existing: bool = False,
    exclude_words: Optional[str] = None,
) -> str:
    stops = _QUAL_STOP
    if not allow_existing:
        stops = f"{stops}|{_QUAL_EXISTING}"
    if exclude_words:
        stops = f"{stops}|{exclude_words}"
    meas = r"\d+(?:[-.]\d+)?\s*(?:gal(?:lon)?s?|in(?:ch(?:es)?)?\.?|\"|amps?|a|w|watts?|btu)\b\.?"
    word = rf"(?!(?:{stops})\b)(?:[a-z][a-z0-9'/-]*|\d+(?:/\d+)?-[a-z][a-z0-9'-]*)"
    return rf"(?:(?:{meas}|{word})\s+){{0,{max_words}}}"


def count_qualified_noun(
    text: str,
    noun: str,
    *,
    max_words: int = 4,
    allow_existing: bool = False,
    exclude_words: Optional[str] = None,
    strip_sizes: bool = True,
    sum_all: bool = False,
    max_count: Optional[int] = None,
) -> int:
    """Read '<count> [<up to max_words qualifiers>] <noun>' safely.

 Strips WxH size pairs first (so '30x80 door' never reads 80), accepts digits or
 number words (one..twelve), and stops at conjunctions/prepositions/units/verbs
 so unrelated numbers never bleed across items.
 """
    src = strip_size_pairs(text or "") if strip_sizes else (text or "")
    gap = _qual_gap_pattern(
        max_words=max_words,
        allow_existing=allow_existing,
        exclude_words=exclude_words,
    )
    pat = re.compile(rf"(?<![\d./-])\b{_COUNT}\s+(?!\d+/\d+){gap}{noun}", re.I)
    total = 0
    # g02 follow-up (2026-12-05): a count never reaches across a line or sentence break
    # ("...with 2 new shutoffs\nNew water heater." is one heater, not 2); each piece is read on its own.
    pieces = re.split(r"[\n;!?]+|\.\s+(?=[A-Z])", src)
    for m in (m for piece in pieces for m in pat.finditer(piece)):
        n = _token_to_int(m.group(1))
        if n <= 0:
            continue
        if max_count is not None and n > max_count:
            continue
        if not sum_all:
            return n
        total += n
    return total


def _sum_numbered(text: str, word: str) -> int:
    """Sum every N + word mention (number words one–twelve too)."""
    pat = re.compile(rf"\b{_COUNT}\s+(?:new\s+|additional\s+)?{word}\b")
    total = 0
    for match in pat.finditer(text):
        total += _token_to_int(match.group(1))
    return total


@dataclass(frozen=True)
class ElecDeviceCounts:
    """Stated device counts. Labor and Shop must use the same numbers."""

    outlets: int = 0
    gfci: int = 0
    switches: int = 0
    recessed: int = 0
    gfci_is_additional: bool = True

    @property
    def boxes(self) -> int:
        extra = self.gfci if (self.gfci_is_additional or self.outlets == 0) else 0
        return self.outlets + extra + self.switches

    def with_defaults(self, *, outlets: Optional[int] = None, gfci: Optional[int] = None) -> "ElecDeviceCounts":
        return ElecDeviceCounts(
            outlets=self.outlets if outlets is None else outlets,
            gfci=self.gfci if gfci is None else gfci,
            switches=self.switches,
            recessed=self.recessed,
            gfci_is_additional=self.gfci_is_additional,
        )


# "appliance plugs in behind it" / "2 appliance plugs in there": how it connects.
# "in the kitchen" / "in each room" is a place, so the count stays.
_APPLIANCE_PLUGS_IN = re.compile(r"\s+in\b(?!\s+(?:the|a|an|each|every|both|kitchen|garage|basement)\b)", re.I)


_DEVICE_INSTALL_VERB = re.compile(
    r"\b(?:install(?:s|ed|ing)?|add(?:s|ed|ing)?|new|replac(?:e|es|ed|ing)|mov(?:e|es|ed|ing)|"
    r"relocat(?:e|es|ed|ing)|put\s+in|run(?:s|ning)?|wir(?:e|es|ed|ing)|rough(?:[-\s]?in)?|"
    r"hang(?:s|ing)?|mount(?:s|ed|ing)?|swap(?:s|ped|ping)?|upgrad(?:e|es|ed|ing))\b",
    re.I,
)
# A non-install work verb. A position word alone ("6 outlets around the basement", "GFCI outlet
# near the sink", "4 outlets under the windows") is where the device goes, not incidental (2026-11-11).
_DEVICE_INCIDENTAL = re.compile(
    r"\b(?:paint(?:s|ed|ing)?|patch(?:es|ed|ing)?|repair(?:s|ed|ing)?|caulk(?:s|ed|ing)?|clean(?:s|ed|ing)?|"
    r"tap(?:e|es|ed|ing)|mud(?:ded|ding)?|spackl(?:e|ed|ing)|sand(?:s|ed|ing)?|prim(?:e|es|ed|ing)|mask(?:s|ed|ing)?)\b",
    re.I,
)
_DEVICE_WORDS = re.compile(rf"\b(?:{PLAIN_OUTLET_WORD}|{GFCI_WORD}|{SWITCH_WORD})\b|{CAN_LIGHT}", re.I)


def strip_incidental_device_text(job: str) -> str:
    """Blank sentence pieces where a device is only where other work happens.

 "Paint around the 2 outlets", "Patch the drywall around 4 recessed lights", and "Paint the
 walls behind the GFCI" name a device in a piece with a non-install work verb (paint, patch,
 repair, caulk, clean, tape, mud, spackle, sand, prime, mask) and no install verb: no outlet,
 GFCI, switch, or light count. A position word alone does not blank a count ("6 outlets
 around the basement"). Bare lists and install asks are unchanged.
 """
    pieces = re.split(r"([.;,\n]+)", job or "")
    out = []
    for piece in pieces:
        if (
            _DEVICE_WORDS.search(piece)
            and _DEVICE_INCIDENTAL.search(piece)
            and not _DEVICE_INSTALL_VERB.search(piece)
        ):
            out.append(" ")
        else:
            out.append(piece)
    return "".join(out)


_OUTLET_REPLACE_BEFORE_RE = re.compile(
    r"\b(?:replace|replacing|swap|swapping|change|changing|upgrade|move|moving|relocate|fix|repair)\b[^.;,\n]{0,15}$|"
    r"\b(?:new\s+)?in\s+place\s+of\b[^.;,\n]{0,20}$",
    re.I,
)


def stated_elec_counts(job: str) -> ElecDeviceCounts:
    """Numbered outlets, GFCIs, switches, and recessed lights as typed.

 "6 outlets, 2 GFCIs" is two separate counts (GFCI is additional) unless
 the text says the GFCIs are a subset (including / of which / with N GFCIs).
 "GFCI outlet" / "GFI outlet" is one GFCI, not an outlet plus a GFCI.
 """
    text = normalize_elec_text(strip_incidental_device_text(job))
    #"2 new appliance plugs", "3 appliance outlets", "2 dedicated appliance plugs"
    # keep their count. "appliance plugs in behind it" is a connection, not a device.
    # Size / material words between the count and the device keep the count: "6 20-amp outlets",
    # "2 USB outlets", "4 tamper-resistant receptacles" (2026-11-11).
    # "existing" / "current" / "old" counts for plain outlets only when preceded by a replace/swap verb.
    adj = (
        r"(?:(?P<ex>existing|current|old)\s+)?"
        r"(?:(?:new|additional|dedicated|usb|tamper[-\s]?resistant|tr|waterproof|weather[-\s]?proof|"
        r"\d+\s*-?\s*(?:amps?|a))\s+){0,3}(?:kitchen\s+)?"
        r"(?:(?:new|dedicated)\s+)?(?P<app>appliance\s+)?"
    )
    # "existing" / "current" / "old" only on the GFCI pattern so "replace 2 existing
    # GFCIs" counts as 2. Kept existing GFCIs are stripped before this runs.
    gfci_adj = (
        r"(?:(?:new|additional|dedicated|existing|current|old)\s+){0,2}(?:kitchen\s+)?"
        r"(?:(?:new|dedicated|existing|current|old)\s+)?(?P<app>appliance\s+)?"
    )
    gfci_pat = re.compile(rf"\b{_COUNT}\s+{gfci_adj}{GFCI_DEVICE_WORD}\b")
    outlet_pat = re.compile(rf"\b{_COUNT}\s+{adj}{PLAIN_OUTLET_WORD}\b")

    def _device(m: re.Match) -> bool:
        return not (m.group("app") and _APPLIANCE_PLUGS_IN.match(text, m.end()))

    gfci_matches = [m for m in gfci_pat.finditer(text) if _device(m)]
    gfci_spans = [m.span() for m in gfci_matches]
    gfci = sum(_token_to_int(m.group(1)) for m in gfci_matches)
    # "6 outlets of which 2 are GFCIs" — the number sits before "are", not the word.
    if gfci == 0:
        gfci = _sum_numbered(text, rf"(?:are\s+|is\s+)" + GFCI_WORD)
    outlets = 0
    for match in outlet_pat.finditer(text):
        if not _device(match):
            continue
        if match.group("ex") and not _OUTLET_REPLACE_BEFORE_RE.search(text[max(0, match.start() - 30):match.start()]):
            continue
        if any(start <= match.start() and match.end() <= end for start, end in gfci_spans):
            continue
        outlets += _token_to_int(match.group(1))
    # "2 single-pole" in a mixed punch is 2 switches.
    # "2 rocker switches" / "2 decorator switches" keep their count.
    switches = _sum_numbered(text, rf"(?:(?:rocker|decora(?:tor)?|toggle)\s+)?{SWITCH_WORD}") + stated_single_pole_count(text)
    recessed = count_can_lights(text)
    additional = True
    if outlets and gfci and _SUBSET_GFCI_RE.search(text):
        additional = False
    return ElecDeviceCounts(
        outlets=outlets,
        gfci=gfci,
        switches=switches,
        recessed=recessed,
        gfci_is_additional=additional,
    )


def _slab_doors(job: str) -> bool:
    return bool(re.search(r"\bdoor\s+slabs?\b|\bslab\s+doors?\b", (job or "").lower()))


# A WxH size such as 30x80, 30 x 80, 30 by 80, 30"x80", 2'6"x6'8", 2-6 x 6-8, 2/6 x 6/8, 120' x 8' is a size, never a count.
_SIZE_UNIT_WORD = r"(?:(?:in|ft)\.?(?=\W|$)|(?:inch(?:es)?|feet|foot|lf)\b)"
_SIZE_DIM = (
    r"\d+(?:\.\d+)?"
    r"(?:"
    r"\s*['’′]\s*(?:\d+(?:\.\d+)?\s*(?:[\"”″]|" + _SIZE_UNIT_WORD + r")?)?"
    r"|[-/]\d+(?:\.\d+)?(?:\s*(?:[\"”″'’′]|" + _SIZE_UNIT_WORD + r"))?"
    r"|\s*(?:[\"”″]|" + _SIZE_UNIT_WORD + r")"
    r")?"
)
_SIZE_PAIR = re.compile(
    rf"\b{_SIZE_DIM}(?:\s*(?:[x×]|\bby\b)\s*{_SIZE_DIM})+(?!\w|-[A-Za-z])",
    re.I,
)


def strip_size_pairs(text: str) -> str:
    """Replace WxH / W by H / feet-inch size pairs with spaces so size numbers never read as counts."""
    return _SIZE_PAIR.sub(" ", text or "")


# Door types that have their own rules and must never count as interior prehung doors.
_NON_INTERIOR_DOOR_QUAL = (
    r"exterior|entry|front|back|rear|storm|screen|garage|patio|sliding|french|"
    r"bifold|bi-fold|pocket|barn|shower|cabinet|cab|louver|louvered|slab|"
    r"access|attic|crawlspace|pet|dog|cat|fire|security|glass"
)


def _door_count(text: str, pattern: str, *, max_words: int = 4) -> int:
    return count_qualified_noun(
        text,
        pattern,
        max_words=max_words,
        exclude_words=_NON_INTERIOR_DOOR_QUAL,
        strip_sizes=False,
    )


def count_doors(job: str) -> int:
    """Prehung count, then 'N interior doors' / 'N doors'. Door slabs → 0.

 A size like 30x80 is dropped before counting, so its 80 is never a count.
 Spelled-out counts (one … twelve) and qualifier words ("new", "solid-core") count
 for prehung / interior doors without grabbing paint-only "N wood/bedroom doors".
 """
    if _slab_doors(job):
        return 0
    text = strip_size_pairs(job).lower()
    return (
        _door_count(text, rf"{PREHUNG}\b")
        or _door_count(text, rf"interior\s+doors\b{_DOOR_NOT_A_DOOR}")
        or _door_count(text, rf"(?:new\s+)?doors\b{_DOOR_NOT_A_DOOR}", max_words=0)
    )


def install_door_count(job: str) -> int:
    """Count for the door install line: 'N [qualifiers] [prehung] [interior] door(s)'.

 Same size, qualifier, and number-word rules as count_doors. 0 when no count is stated.
 """
    if _slab_doors(job):
        return 0
    text = strip_size_pairs(job).lower()
    return (
        count_doors(job)
        or _door_count(text, rf"{PREHUNG}\b")
        or _door_count(text, rf"interior\s+doors?\b{_DOOR_NOT_A_DOOR}")
        or _door_count(text, rf"(?:new\s+)?doors?\b{_DOOR_NOT_A_DOOR}", max_words=0)
    )


# "Install trim and doors": the install verb carries over a short list of other finish items
# named first (trim, baseboard, cabinets), so the doors after them are still installed doors.
# One or more list items, each followed by "and" / "&" / a comma (2026-11-09 labor miss).
INSTALL_LIST_LEAD = (
    r"(?:(?:new\s+)?(?:trim|base\s*boards?|cabinets?)"
    r"(?:\s*,\s*(?:and\s+|&\s*)?|\s+and\s+|\s*&\s*))+"
)
_DOOR_NOT_A_DOOR = r"(?!\s+(?:casings?|slabs?|trim|frames?|jambs?|knobs?|levers?|locksets?|handles?|hardware|hinges?|stops?|bumpers?))"


def installing_prehung_doors(job: str) -> bool:
    """True when the scope says install doors / install prehung (any spelling).

 Also "install trim and doors" / "install baseboard, cabinets and doors": the verb
 carries over the list (INSTALL_LIST_LEAD). On that list path door casing / slabs /
 hardware are still not a door.
 """
    if _slab_doors(job):
        return False
    text = strip_size_pairs(job).lower()
    gap = _qual_gap_pattern(max_words=4, exclude_words=_NON_INTERIOR_DOOR_QUAL)
    if re.search(
        rf"\binstall(?:ing)?\s+(?:"
        rf"(?:(?:{_COUNT}|an?)\s+)?{gap}(?:{PREHUNG})(?:\s+interior)?(?:\s+doors?)?|"
        rf"(?:{_COUNT}|an?)\s+{gap}interior\s+doors?|"
        rf"(?:(?:{_COUNT}|an?)\s+)?(?:new\s+)?(?:interior\s+)?doors?"
        rf")\b{_DOOR_NOT_A_DOOR}",
        text,
    ):
        # "Install door casing" / "install door trim" is trim carpentry, not a door (2026-11-11).
        return True
    return install_list_names_doors(text)


def install_list_names_doors(job: str) -> bool:
    """"Install trim and doors" / "Install baseboard, cabinets and doors": doors named after
 other finish items under one install verb. Door casing / slabs / hardware are not a door."""
    if _slab_doors(job):
        return False
    text = strip_size_pairs(job).lower()
    gap = _qual_gap_pattern(max_words=4, exclude_words=_NON_INTERIOR_DOOR_QUAL)
    return bool(re.search(
        rf"\binstall(?:ing)?\s+{INSTALL_LIST_LEAD}(?:"
        rf"(?:(?:{_COUNT}|an?)\s+)?{gap}(?:{PREHUNG})(?:\s+interior)?(?:\s+doors?)?|"
        rf"(?:{_COUNT}|an?)\s+{gap}interior\s+doors?|"
        rf"(?:(?:{_COUNT}|an?)\s+)?(?:new\s+)?(?:interior\s+)?doors?"
        rf")\b{_DOOR_NOT_A_DOOR}",
        text,
    ))


_EXPLICIT_PARTITION_LF = (
    r"\+\s*(\d+(?:\.\d+)?)\s*(?:lf|lin\.?\s*ft|['’′])?\s*partitions?",
    r"partitions?\s+(\d+(?:\.\d+)?)\s*(?:lf|lin\.?\s*ft|['’′])?",
    r"interior\s+walls?\s+(\d+(?:\.\d+)?)\s*(?:lf|lin\.?\s*ft|['’′])?",
    r"partition\s+walls?\s+(\d+(?:\.\d+)?)\s*(?:lf|lin\.?\s*ft|['’′])?",
    r"(\d+(?:\.\d+)?)\s*(?:lf|lin\.?\s*ft|['’′])\s+(?:of\s+)?(?:partitions?|interior\s+walls?)",
)

_ROOM_WORDS = re.compile(
    r"\b(?:bedrooms?|bathrooms?|baths?|rooms?|partitions?|closets?|"
    r"offices?|dens?|laundry|finished rooms)\b",
    re.I,
)

_OPEN_PLAN = re.compile(r"\bno partitions?\b|\bopen(?:\s+concept|\s+basement)?\b", re.I)


def parse_partition_lf(job: str) -> float | None:
    """Typed interior/partition lf. None if they did not give a number."""
    text = job or ""
    for pat in _EXPLICIT_PARTITION_LF:
        match = re.search(pat, text, re.I)
        if not match:
            continue
        extra = float(match.group(1))
        if 1 <= extra <= 500:
            return extra
    return None


def rooms_implied(job: str) -> bool:
    return bool(_ROOM_WORDS.search(job or ""))


def open_plan(job: str) -> bool:
    return bool(_OPEN_PLAN.search(job or ""))


def wall_lf_for_job(peri: float, job: str) -> tuple[float, str]:
    """Perimeter + typed partition lf, or +30% if rooms implied, or peri only.

 Explicit lf wins. Open / no partitions forces peri only (beats room words).
 """
    peri = float(peri or 0)
    if peri <= 0:
        return 150.0, "no perimeter; default 150 lf"
    extra = parse_partition_lf(job)
    if extra is not None:
        total = peri + extra
        return total, f"Walls + partitions ({total:.0f} lf; +{extra:g} lf typed)."
    if open_plan(job):
        return peri, f"Perimeter only ({peri:.0f} lf; open / no partitions)."
    if rooms_implied(job):
        total = peri * 1.30
        return total, f"Walls + partitions ({total:.0f} lf; +30% peri, rooms implied)."
    return peri, f"Perimeter only ({peri:.0f} lf; open / no partitions)."


def _parse_bedroom_count(job: str) -> int:
    m = re.search(r"\b(\d+)\s*-?\s*bed(?:room)?s?\b", strip_size_pairs(job), re.I)
    if not m:
        return 0
    n = int(m.group(1))
    return n if 1 <= n <= 12 else 0


def _parse_full_bath_count(job: str) -> int:
    """Full baths only. Prefers 'N full bath'; else 'N bath' when not half-bath-only."""
    text = strip_size_pairs(job)
    m = re.search(r"\b(\d+)\s*full\s*bath(?:room)?s?\b", text, re.I)
    if m:
        n = int(m.group(1))
        return n if 1 <= n <= 8 else 0
    if re.search(r"\bhalf\s*-?\s*bath|\bpowder\s*room\b", text, re.I) and not re.search(
        r"\b(\d+)\s*bath(?:room)?s?\b", text, re.I
    ):
        return 0
    m = re.search(r"\b(\d+)\s*bath(?:room)?s?\b", text, re.I)
    if not m:
        return 0
    n = int(m.group(1))
    return n if 1 <= n <= 8 else 0


def _has_living_kitchen_dining_basement_zone(job: str) -> bool:
    text = job or ""
    if re.search(
        r"(\d{3,5})\s*(?:sf|sq)\s*living|living(?:\s+area|\s+sf)?[^\d]{0,24}\d{3,5}",
        text,
        re.I,
    ):
        return True
    return bool(
        re.search(
            r"\bkitchen\b|\bdining\b|\bliving\b|\bbasement\b|\bopen\s+plan\b",
            text,
            re.I,
        )
    )


def default_interior_door_count(job: str) -> int:
    """No door count: 2/bed + 2/full bath + 3 living/kitchen/dining/basement combined."""
    total = (
        2 * _parse_bedroom_count(job)
        + 2 * _parse_full_bath_count(job)
        + (3 if _has_living_kitchen_dining_basement_zone(job) else 0)
    )
    return total if total > 0 else 0


def job_wants_doors_or_trim(job: str) -> bool:
    return bool(
        re.search(
            r"\bdoors?\b|\btrim\b|\bcasing\b|\bprehung\b|\bpre[\s-]?hung\b|"
            r"paint(?:ing)?\s+doors?|doors?\s+paint",
            job or "",
            re.I,
        )
    )


def doors_for_install_or_paint(job: str) -> int:
    """Stated door count, else room formula when doors/trim/paint-doors are in scope."""
    n = count_doors(job)
    if n:
        return n
    # paint-style "N doors" already covered by count_doors; also door slabs
    n = job_count(strip_size_pairs(job), r"\b(\d+)\s+door\s+slabs")
    if n:
        return n
    if job_wants_doors_or_trim(job) or default_interior_door_count(job) > 0:
        # Apply formula whenever rooms imply doors (full-home close-in / paint doors).
        if job_wants_doors_or_trim(job):
            return default_interior_door_count(job) or 0
    return 0

_PATCH_SF = (
    re.compile(
        r"(\d[\d,]*(?:\.\d+)?)\s*(?:sf|sq\.?\s*ft|square\s+feet)\b[^.;]{0,40}?\bpatch(?:es|ing)?\b",
        re.I,
    ),
    re.compile(
        r"\bpatch(?:es|ing)?\b[^.;]{0,30}?(\d[\d,]*(?:\.\d+)?)\s*(?:sf|sq\.?\s*ft|square\s+feet)\b",
        re.I,
    ),
)


def stated_patch_sf(job: str) -> Optional[float]:
    """'about 120 sf of drywall patches' / 'patch 120 sf' → 120. Drywall words required."""
    text = job or ""
    if not re.search(r"\b(?:drywall|sheetrock|rock|plaster)\b", text, re.I):
        return None
    for pat in _PATCH_SF:
        m = pat.search(text)
        if m:
            sf = float(m.group(1).replace(",", ""))
            return sf if sf > 0 else None
    return None


_ROCK_WORD = r"(?:drywall|sheetrock|sheet\s*rock|gypsum|rock)"
_SF_UNIT = r"(?:sf|sq\.?\s*ft|square\s+feet)"
_ROCK_THICKNESS = r"(?:[\d/.]+\s*(?:-\s*|\s*)(?:inch(?:es)?|in\.?|\")\s+)"
# ruling 6: drywall stated in sheets (4x8 = 32 sf/sheet) converts to sf.
_DRYWALL_SHEET_SF = 32.0
_SHEET_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
    "fifteen": 15, "twenty": 20, "twenty-five": 25, "thirty": 30, "forty": 40, "fifty": 50,
}
_SHEET_NUM = r"(\d[\d,]*(?:\.\d+)?|" + "|".join(_SHEET_WORDS) + r")"
_ROCK_SHEET_QUAL = (
    r"(?:(?:moisture|mold|water)[\s-]*resistant\s+|"
    r"moisture\s*/\s*mold(?:[\s-]*resistant)?\s+|"
    r"mold\s+tough\s+|"
    r"fire[\s-]*rated\s+|type\s*x\s+|"
    r"standard\s+|regular\s+|ultralight\s+|"
    r"mr\s+)"
)
_ROCK_STD_QUAL = r"(?:fire[\s-]*rated\s+|type\s*x\s+|standard\s+|regular\s+|ultralight\s+)"
_ROCK_SHEET_NOUN = rf"(?:{_ROCK_WORD}|green\s*board|purple\s*board|mr\s+board|(?:moisture|mold)[\s-]*resistant\s+board)"
_ROCK_SHEET_SIZE = r"(?:4\s*[x×]\s*(?:8|10|12)\s+)"
_DRYWALL_SF = (
    # "70 sf of 1/2 inch drywall", "200 sf of 1/2-inch drywall" (standard rock only; moisture SF is
    # read by pricing_engine._moisture_wall_sf so split jobs keep their room-sized standard rock).
    re.compile(
        rf"(\d[\d,]*(?:\.\d+)?)\s*{_SF_UNIT}\s+(?:of\s+)?(?:(?:new|existing|old|damaged|water[\s-]?damaged)\s+)?(?:{_ROCK_THICKNESS})?{_ROCK_STD_QUAL}*(?:{_ROCK_THICKNESS})?{_ROCK_WORD}\b",
        re.I,
    ),
    # "1/2 inch drywall 70 sf", "hang sheetrock 400 sf"
    re.compile(rf"\b{_ROCK_WORD}\b[^.;\d]{{0,20}}?(\d[\d,]*(?:\.\d+)?)\s*{_SF_UNIT}\b", re.I),
)
_DRYWALL_SHEETS = (
    # "hang 20 sheets of drywall", "12 sheets of 1/2-inch sheetrock", "4 sheets of 4x8 drywall", "4 sheets mold-resistant drywall"
    re.compile(
        rf"\b{_SHEET_NUM}\s*(?:{_ROCK_SHEET_SIZE})?sheets?\s+(?:of\s+)?(?:new\s+)?(?:{_ROCK_SHEET_SIZE})?(?:{_ROCK_THICKNESS})?{_ROCK_SHEET_QUAL}*(?:{_ROCK_THICKNESS})?{_ROCK_SHEET_NOUN}\b",
        re.I,
    ),
    # "drywall 20 sheets", "hang sheetrock 12 sheets", "mold-resistant drywall 4 sheets"
    re.compile(
        rf"\b{_ROCK_SHEET_NOUN}\b[^.;\d]{{0,20}}?\b{_SHEET_NUM}\s*(?:{_ROCK_SHEET_SIZE})?sheets?\b",
        re.I,
    ),
)


def stated_drywall_sf(job: str) -> Optional[float]:
    """Stated hang area: '1/2 inch drywall 70 sf' -> 70; 'hang 20 sheets of drywall' -> 640 (32 sf/sheet)."""
    text = job or ""
    for pat in _DRYWALL_SF:
        for m in pat.finditer(text):
            tail = text[m.end(): m.end() + 12]
            if re.match(r"\s*(?:of\s+)?patch", tail, re.I):
                continue
            sf = float(m.group(1).replace(",", ""))
            if sf > 0:
                return sf
    for pat in _DRYWALL_SHEETS:
        for m in pat.finditer(text):
            head = text[max(0, m.start() - 24): m.start()]
            if re.search(r"\b(?:no|without|skip|exclud(?:e|ing))\s+(?:the\s+)?$", head, re.I):
                continue
            tail = text[m.end(): m.end() + 12]
            if re.match(r"\s*(?:of\s+)?patch", tail, re.I):
                continue
            raw_n = m.group(1).replace(",", "").lower()
            sheets = float(_SHEET_WORDS[raw_n]) if raw_n in _SHEET_WORDS else float(raw_n)
            if sheets > 0:
                return sheets * _DRYWALL_SHEET_SF
    return None


_LF_UNIT = r"(?:lf|lin(?:ear)?\.?\s*(?:ft|feet)|ft|feet)"
_FRAME_LF = (
    # "frame 14 lf of 2x4 wall", "frame about 20 ft of wall",
    #"Frame walls around 120LF", "frame the basement walls approx. 60 lf" (never a height)
    re.compile(
        rf"\bfram(?:e|ing)\s+(?:(?:the\s+)?(?:new\s+|interior\s+|exterior\s+|basement\s+)?walls?\s+)?"
        rf"(?:(?:around|about|approx\.?|approximately|roughly|~)\s*)?(\d+(?:\.\d+)?)\s*{_LF_UNIT}\b"
        rf"(?!\s*(?:high|tall|ceilings?))",
        re.I,
    ),
    # "14 lf of 2x4 wall framing", "20 lf wall framing"
    re.compile(rf"(\d+(?:\.\d+)?)\s*{_LF_UNIT}\s+(?:of\s+)?(?:2x[46]\s+)?(?:wall\s+)?framing\b", re.I),
    # Ed card (Nov 29 2026): a named new wall by its stated length frames like "frame walls".
    # "build a new 10 lf wall", "put up a new 12 ft wall", "add a 6 ft partition wall"
    re.compile(
        rf"\b(?:build|put\s+up|add|construct|erect)\w*\s+(?:(?:a|an|the|one|new|interior|partition|pantry|closet|2x[46])\s+){{0,4}}"
        rf"(\d+(?:\.\d+)?)\s*-?\s*{_LF_UNIT}\.?\s+(?:(?:long|new|interior|partition|pantry|closet|2x[46])\s+){{0,3}}walls?\b",
        re.I,
    ),
    # "build a new wall, 10 lf", "put up a new wall 12 ft long", "frame a partition wall, 12 lf", "wall off the furnace
    # room, 15 lf" (never a height: "8 ft high / tall / ceilings")
    re.compile(
        rf"\b(?:(?:build|put\s+up|add|construct|erect|(?:re)?fram(?:e|ing))\w*\s+(?:(?:a|an|the|one|new|interior|partition|"
        rf"pantry|closet|2x[46])\s+){{0,4}}walls?|wall(?:s|ed|ing)?\s+off\b[^.;!?\n\d]{{0,30}}?)\s*[,:(-]?\s*"
        rf"(?:(?:about|approx\.?|approximately|roughly|around|~)\s*)?(\d+(?:\.\d+)?)\s*-?\s*{_LF_UNIT}\b(?:\s+long)?"
        rf"(?!\s*(?:high|tall|ceilings?))",
        re.I,
    ),
)


#a knee / pony wall's stated length is its framing length.
# "sloped knee wall: 5'2\" long", "a 6 ft long pony wall", "knee wall 8 lf".
_KNEE_WALL = r"(?:knee|pony|half)\s+walls?"
_FEET_INCHES = r"(\d+(?:\.\d+)?)\s*(?:'|ft\.?|feet|foot)\s*(?:(\d+(?:\.\d+)?)\s*(?:\"|in\.?|inch(?:es)?))?"
_KNEE_WALL_LF = (
    re.compile(rf"\b{_KNEE_WALL}\b[^.;\d]{{0,24}}?{_FEET_INCHES}\s*(?:long|length|wide|run)\b", re.I),
    re.compile(rf"{_FEET_INCHES}\s*(?:long\s+)?{_KNEE_WALL}\b", re.I),
    re.compile(rf"\b{_KNEE_WALL}\b[^.;\d]{{0,24}}?(\d+(?:\.\d+)?)\s*lf\b()", re.I),
)


# Words that can stand between the verb and "wall" in a new-wall ask: articles, wall kinds, a room name, a stated size.
_NEW_WALL_WORD = (
    r"(?:a|an|the|one|two|three|four|[1-9](?![\d.])(?!\s*-?\s*(?:ft|feet|foot|lf|'|’))|new|interior|partition|dividing|divider|demising|"
    r"pantry|closet|bathroom|bath|shower|kitchen|basement|bedroom|hall(?:way)?|den|office|laundry|utility|furnace|"
    r"garage|living|dining|family|mud\s*room|master|guest|attic|storage|bonus|existing|old|2x[46]|"
    r"\d+(?:\.\d+)?\s*-?\s*(?:ft|feet|foot|lf|'|’)\.?(?:\s*(?:high|tall|long))?,?)"
)
# A length stands on its wall through these words too ("a 20 lf interior wall and a 20 lf exterior wall" is 40 lf).
_WALL_LEN_WORD = (rf"(?:{_NEW_WALL_WORD}|exterior|outside|inside|outer|stud|framed|straight|"
                  r"(?:non[- ]?)?load[- ]?bearing)")
_NOT_A_WALL_TO_BUILD = (
    r"(?!\s+(?:tiles?|outlets?|cabinets?|ovens?|paint\w*|lights?|sconces?|switch\w*|plates?|shel(?:f|ves)|hooks?|mount\w*|"
    r"art|tv|heaters?|fans?|vents?|niches?|organizers?|doors?|rods?|covering|panel\w*)\b)"
)
_NEW_WALL_LEN = r"\d+(?:\.\d+)?\s*-?\s*(?:lf|lin(?:ear)?\.?\s*(?:ft|feet|foot)|ft\.?|feet|foot|'|’)(?:\s*-?\s*long)?"
#finish work named with the framing verb, on the same new wall ("and drywall", ", drywall and paint",
# "and hang drywall on").
_FINISH_TOO = (r"(?:(?:\s*,\s*(?:and\s+)?|\s+and\s+)(?:drywall|sheet\s*rock|insulate|finish|hang|paint)"
               r"(?:\s+(?:drywall|sheet\s*rock))?(?:\s+on)?)")
NEW_WALL_ASK = re.compile(
    rf"(?i)\b(?:build|put\s+up|add|construct|erect|(?:re)?fram(?:e|ing))\w*"
    # item 2: "Frame and drywall a new 12 ft wall." names the new wall too.: "Frame and hang drywall on a
    # new 12 ft wall.", "Frame, drywall and paint a new 12 ft wall."
    # (the wider form only before "a / an new": "framing and paint the walls" is not a new wall).
    r"(?:\s+and\s+(?:drywall|sheet\s*rock|insulate|finish|hang)|"
    rf"{_FINISH_TOO}{{1,3}}(?=\s+(?:a|an)\s+new\b))?\s+"
    rf"(?:{_NEW_WALL_WORD}\s+){{0,4}}walls?\b{_NOT_A_WALL_TO_BUILD}|"
    #"Frame and drywall 12 ft of new wall." (a finish word after the verb; plain "Frame 12 ft of wall" is _FRAME_LF's)
    rf"\b(?:re)?fram(?:e|ing)\w*{_FINISH_TOO}{{1,3}}\s+{_NEW_WALL_LEN}\s+of\s+new\s+(?:{_NEW_WALL_WORD}\s+){{0,2}}walls?\b"
    rf"{_NOT_A_WALL_TO_BUILD}|"
    # item 3: "Reframe 8 lf of the bathroom wall."
    rf"\breframe\w*\s+{_NEW_WALL_LEN}\s+of\s+(?:{_NEW_WALL_WORD}\s+){{0,3}}wall\b{_NOT_A_WALL_TO_BUILD}|"
    # item 2: "Build a 10 ft x 12 ft room with new walls." (the room size is not a wall length: HOLD)
    r"\b(?:build|construct|frame|add|put\s+up)\w*\b[^.;!?\n]{0,40}?\bwith\s+(?:all\s+)?new\s+walls?\b|"
    # ET narrow round of bf620b65, item 4: "Wall off the furnace room." is a new wall (length or HOLD).
    r"\bwall(?:s|ed|ing)?\s+off\b|"
    # item 5: "Split the bedroom with a new 11 ft wall." (new + a stated length), "Build a closet with a 10 ft wall." (a
    # build verb earlier in the sentence). "Tile the floor and a 10 ft wall." is not a new wall. A height is not a length
    # ("a new 8 ft tall wall" is read by the first form).
    rf"\b(?:with|and)\s+(?:a|an|one|two|three)\s+new\s+{_NEW_WALL_LEN}\s+(?:(?:new|interior|partition)\s+)?walls?\b"
    rf"{_NOT_A_WALL_TO_BUILD}|"
    rf"\b(?:build|put\s+up|add|construct|erect)\w*\b[^.;!?\n]{{0,40}}?\b(?:with|and)\s+(?:a|an|one|two|three)\s+"
    rf"{_NEW_WALL_LEN}\s+(?:(?:new|interior|partition)\s+)?walls?\b{_NOT_A_WALL_TO_BUILD}")
_NO_WORD = re.compile(r"(?i)\b(?:no|not|don['’]?t|without|never)\b")


def _new_wall_sentences(job: str) -> list:
    """The sentences of the job that name a new wall to build or a wall to reframe, and do not say no."""
    text = job or ""
    if re.search(r"(?i)\b(?:knee|pony)\s+walls?\b", text):
        return []
    return [p for p in re.split(r"(?<=[.;!?])\s+|[;!?\n]+|\.$", text)
            if NEW_WALL_ASK.search(p) and not _NO_WORD.search(p)]


def names_new_wall(job: str) -> bool:
    """Ed card (Nov 29 2026): the job names a new wall to build or a wall to reframe ("build a new wall",
 "put up a new 12 ft wall", "Demo and reframe the bathroom wall", "reframe the shower wall", "wall off the furnace
 room"), in a sentence that does not say no. A knee / pony wall has its own reader. The board prices it by
 stated lf (or HOLDs for the length) and the Shop frames it."""
    return bool(_new_wall_sentences(job))


# A length in a new-wall sentence: "10 lf", "10 ft", "10 foot", "10 feet", "10'", "10' 6\"", "11 linear ft".
_WALL_LEN = re.compile(
    r"(?i)(?<![\d.x×])(\d+(?:\.\d+)?)\s*-?\s*(?:lf|lin(?:ear)?\.?\s*(?:ft|feet|foot)|ft\b\.?|feet\b|foot\b|'|’)"
    r"(?:\s*(\d+(?:\.\d+)?)\s*(?:\"|”|in\b\.?|inch(?:es)?\b))?")
_WALL_LEN_COUNT = {"two": 2, "three": 3, "four": 4, "2": 2, "3": 3, "4": 4}


def _sentence_new_wall_lf(sentence: str) -> Optional[float]:
    """ET narrow round of bf620b65 (Nov 30 2026): the wall length a new-wall sentence states, wherever it stands.

 "Build a closet with a 10 ft wall." -> 10; "Build a 10 ft long, 8 ft high wall." -> 10; "Build a new wall 8 ft high
 and 10 ft long." -> 10; "Build two 10 ft walls." -> 20; "Build two new walls, 10 ft and 12 ft." -> 22. A height,
 a room size (10x12), a ceiling and "N ft of <not a wall>" are not a wall length. When the sentence can't be read
 safely (two lengths on one wall, a count that doesn't match the lengths), None: the board HOLDs for the length and
 the Shop holds with it."""
    runs = []
    for m in _WALL_LEN.finditer(sentence):
        head = sentence[max(0, m.start() - 24): m.start()]
        tail = sentence[m.end():]
        if re.match(r"\s*(?:x|×|by)\s*\d", tail, re.I) or re.search(r"\d\s*(?:'|ft|feet)?\s*(?:x|×|by)\s*$", head, re.I):
            continue                                                          # a size: 10x12, 10 ft x 12 ft
        if re.match(r"\s*(?:-?\s*(?:high|tall|ceilings?|height|wide|deep|thick|o\.?\s*c\.?|on\s+cent(?:er|re))\b)", tail, re.I):
            continue                                                          # a height or a spacing
        if re.search(r"\b(?:ceilings?|height|high|tall)\s*(?:of|is|are|at|:)?\s*$", head, re.I):
            continue
        if (re.match(r"\s*(?:-?\s*long\s+)?of\s+(?!(?:(?:new|interior|partition|the|a)\s+)*walls?\b)", tail, re.I)
                and not re.match(rf"\s*of\s+(?:{_NEW_WALL_WORD}\s+){{0,3}}wall\b{_NOT_A_WALL_TO_BUILD}", tail, re.I)):
            continue                                                          # "20 ft of baseboard"
        if not re.match(rf"\s*(?:-?\s*long\b)?\s*(?:of\s+)?(?:[,.;:)]|$|and\b|&|(?:{_WALL_LEN_WORD}\s+){{0,3}}walls?\b)", tail, re.I):
            continue                                                          # "10 ft door", "8 ft studs"
        feet = float(m.group(1)) + (float(m.group(2)) / 12.0 if m.group(2) else 0.0)
        count = re.search(r"\b(two|three|four|[234])\s+(?:new\s+)?$", head, re.I)
        each = bool(count and re.match(r"\s*(?:-?\s*long\s+)?(?:\w+\s+){0,2}walls\b", tail, re.I))
        runs.append((round(feet, 2), _WALL_LEN_COUNT[count.group(1).lower()] if each else 1, m))
    if not runs or any(lf <= 0 for lf, _, _ in runs):
        return None
    if len(runs) == 1:
        lf, n, _ = runs[0]
        plural = re.search(r"(?i)\b(two|three|four|[234])\s+(?:new\s+)?walls\b", sentence)
        if n == 1 and plural:
            return None                                                       # "Build two new walls, 10 ft.": each or total?
        return round(lf * n, 2)
    count = re.search(r"(?i)\b(two|three|four|[234])\s+(?:new\s+)?walls\b", sentence)
    if count and len(runs) == _WALL_LEN_COUNT[count.group(1).lower()] and all(n == 1 for _, n, _ in runs):
        return round(sum(lf for lf, _, _ in runs), 2)                         # "two new walls, 10 ft and 12 ft"
    #"Reframe 8 lf of the bathroom wall and the 10 lf kitchen wall." is 18.
    if all(re.match(rf"\s*(?:-?\s*long\b)?\s*(?:of\s+)?(?:{_WALL_LEN_WORD}\s+){{0,3}}walls?\b{_NOT_A_WALL_TO_BUILD}",
                    sentence[m.end():], re.I)
           for _, _, m in runs):
        return round(sum(lf * n for lf, n, _ in runs), 2)                     # "a new 10 ft wall and a 12 ft wall"
    return None


# Ed card (Nov 30 2026, 9:37 AM ET): a wall the job removes, with its length ("Remove the 12 ft wall",
# "Demo the 12 ft wall", "Take down / Tear out the 12 ft wall"; the job reader writes tear out as "demolition").
#a room word may name the wall ("Demo the 12 ft bathroom wall"); a list removes each wall in it ("Remove the
# 12 ft wall and the 10 ft wall"). Wall cabinets, wall tile and the other wall fixtures are not a wall.
_REMOVE_VERB = (r"\b(?:remov(?:e|ed|ing)|demo(?:lish\w*|lition)?|take\s+down|took\s+down|tear\s+out|tore\s+out|rip\s+out|"
                r"knock\s+down|knock\s+out)\s+")
_REMOVED_ARTICLE = r"(?:(?:the|a|an|one|that|this|existing|old|current)\s+){0,3}"
_REMOVED_RUN = (
    r"(\d+(?:\.\d+)?)\s*-?\s*(?:lf|lin(?:ear)?\.?\s*(?:ft|feet|foot)|ft\b\.?|feet\b|foot\b|'|’)(?:\s*-?\s*long)?\s+"
    r"(?:(?:interior|partition|dividing|existing|old|non[- ]?load[- ]?bearing|pantry|closet|bathroom|bath|shower|kitchen|"
    r"basement|bedroom|hall(?:way)?|den|office|laundry|utility|furnace|garage|living|dining|family|mud\s*room|master|"
    r"guest|attic|storage|bonus)\s+){0,2}wall\b" + _NOT_A_WALL_TO_BUILD)
_REMOVED_WALL_LF = re.compile(r"(?i)" + _REMOVE_VERB + _REMOVED_ARTICLE + _REMOVED_RUN)
_REMOVED_WALL_MORE = re.compile(r"(?i)\s*(?:,\s*(?:and\s+|&\s+)?|\s+(?:and|&)\s+)" + _REMOVED_ARTICLE + _REMOVED_RUN)


def _removed_wall_groups(job: str) -> list:
    """(offset, [lf,...]) for each remove verb with its measured walls, in order ("Remove the 12 ft wall and the 10 ft
 wall" is one group of two)."""
    text = job or ""
    out = []
    for m in _REMOVED_WALL_LF.finditer(text):
        lfs = [float(m.group(1))]
        more = _REMOVED_WALL_MORE.match(text, m.end())
        while more:
            lfs.append(float(more.group(1)))
            more = _REMOVED_WALL_MORE.match(text, more.end())
        out.append((m.start(), lfs))
    return out


def _removed_walls(job: str) -> list:
    """(offset, lf) of each wall the job removes with its length, in order."""
    text = job or ""
    out = []
    for m in _REMOVED_WALL_LF.finditer(text):
        out.append((m.start(), float(m.group(1))))
        more = _REMOVED_WALL_MORE.match(text, m.end())
        while more:
            out.append((more.start(1), float(more.group(1))))
            more = _REMOVED_WALL_MORE.match(text, more.end())
    return out


def _removed_wall_lf(job: str) -> Optional[float]:
    """Ed card: the length of the one wall the job removes, or None (no removed wall with a length, or more
 than one removed wall: item 8, "Remove the 12 ft wall and the 10 ft wall and put up a new wall." HOLDs)."""
    found = _removed_walls(job)
    if len(found) != 1:
        return None
    lf = round(found[0][1], 2)
    return lf if lf > 0 else None


#one sentence can hold more than one ask ("Wall off the furnace room and build a 10 ft wall in the den.",
# "Replace the 10 ft wall cabinets and build a new wall."). A clause starts at "and" / "," / "then" before a new-wall verb;
# each new-wall clause reads its own length only.
_ASK_SPLIT = re.compile(
    r"(?i)(?:\s*,\s*(?:and\s+|&\s+)?|\s+(?:and|&)\s+)(?:then\s+)?"
    r"(?=(?:build|put\s+up|add|construct|erect|(?:re)?fram(?:e|ing)|wall(?:s|ed|ing)?\s+off)\b)")
# "Put up a new 12 ft wall and a new wall in the basement." is two asks; the second has no verb
# of its own ("and a new wall..."), so it was read as part of the first and its missing length never asked. A clause also
# starts at "and" / "," before "a / an / another new... wall", and that clause is an ask (length or the length HOLD).
_VERBLESS_NEW_WALL = (r"(?:a|an|another|one\s+more)\s+new\s+(?:(?:\d+(?:\.\d+)?\s*-?\s*(?:lf|ft\.?|feet|foot|'|’)|"
                      r"interior|partition|dividing|divider|2x[46])\s+){0,3}walls?\b" + _NOT_A_WALL_TO_BUILD)
_VERBLESS_SPLIT = re.compile(r"(?i)(?:\s*,\s*(?:and\s+|&\s+)?|\s+(?:and|&)\s+)(?=" + _VERBLESS_NEW_WALL + ")")
_VERBLESS_ASK = re.compile(r"(?i)^" + _VERBLESS_NEW_WALL)
# (ET round on 91e1781): an ask clause ends at "and" / "," before other work ("Put up a new wall and remove the 10 ft
# wall.", "Build a new wall and tile the 12 ft wall.", ", and replace the 10 ft wall cabinets"): that clause's length is
# not the new wall's. Not when the other work is on the new wall itself ("Frame, drywall and paint a new 12 ft wall.").
_OTHER_WORK_SPLIT = re.compile(
    r"(?i)(?:\s*,\s*(?:and\s+|&\s+)?|\s+(?:and|&)\s+)(?:then\s+)?"
    r"(?=(?:remov(?:e|ing)|demo(?:lish)?|paint|re-?tile|tile|replac(?:e|ing)|install|take\s+down|tear\s+out|rip\s+out|"
    r"knock\s+(?:down|out)|gut|patch)\b(?!\s+(?:a|an)\s+new\b))")
_SENTENCE_BREAK = re.compile(r"(?<=[.;!?])\s+|[;!?\n]+|\.$")
_WALL_OFF = re.compile(r"(?i)\bwall(?:s|ed|ing)?\s+off\b")


def _new_wall_asks(job: str) -> list:
    """(offset, clause) for each new-wall ask in the sentences _new_wall_sentences keeps."""
    text = job or ""
    if not _new_wall_sentences(text):
        return []
    asks = []
    pos = 0
    for brk in list(_SENTENCE_BREAK.finditer(text)) + [None]:
        stop = brk.start() if brk else len(text)
        sentence = text[pos:stop]
        if sentence and NEW_WALL_ASK.search(sentence) and not _NO_WORD.search(sentence):
            cut = sorted({0, len(sentence)} | {m.end() for m in _ASK_SPLIT.finditer(sentence)}
                         | {m.end() for m in _VERBLESS_SPLIT.finditer(sentence)}
                         | {m.end() for m in _OTHER_WORK_SPLIT.finditer(sentence)})
            parts = [(pos + a, sentence[a:b]) for a, b in zip(cut, cut[1:])]
            found = [(at, part) for at, part in parts if NEW_WALL_ASK.search(part) or _VERBLESS_ASK.search(part)]
            asks.extend(found or [(pos, sentence)])
        pos = brk.end() if brk else len(text)
    return asks


def new_wall_ask_lfs(job: str) -> list:
    """: the length of each new-wall ask, or None where it has none.

 Ed card (Nov 30 2026, 9:37 AM ET): a new wall with no length of its own takes the removed wall's length
 ("Remove the 12 ft wall and put up a new wall." is 12 lf, also after the job reader splits it into "Remove the 12 ft
 wall. put up a new wall."). Once only, and only for one new wall after the removal: a second unmeasured wall ("Build
 a new wall in the den."), new walls in the plural, and a wall-off (a new wall that closes a space, not the
 replacement) keep no length. Two removed walls give no length to carry.

 (ET round on 91e1781): the removed wall is the one named after the previous ask and before this one, so a
 removal after the new wall ("Put up a new wall and remove the 10 ft wall.") carries nothing, and each "remove the N ft
 wall and put up a new wall" pair takes its own length (12 and 10, never only the trailing 10). Two removals (or one
 removal of two walls) in that span carry nothing."""
    return [lf for _at, _clause, lf in _new_wall_ask_spans(job)]


def _new_wall_ask_spans(job: str) -> list:
    """(offset, clause, lf or None) for each new-wall ask; new_wall_ask_lfs is the lf column."""
    groups = _removed_wall_groups(job)
    out = []
    prev = -1
    for at, clause in _new_wall_asks(job):
        lf = _sentence_new_wall_lf(clause)
        span = [lfs for start, lfs in groups if prev < start < at]
        if (not lf and len(span) == 1 and len(span[0]) == 1 and span[0][0] > 0
                and not re.search(r"(?i)\bwalls\b", clause)
                and not _WALL_OFF.search(clause) and not _VERBLESS_ASK.search(clause)):   #: "and a new wall" is another wall
            lf = round(span[0][0], 2)
        out.append((at, clause, lf or None))
        prev = at
    return out


def stated_new_wall_lf(job: str) -> Optional[float]:
    """The stated length of the new walls the job names: the sum of the asks that have one (new_wall_ask_lfs). None
 when no ask has a length. An ask with no length is the board's length HOLD (new_wall_length_unread); the measured
 asks still bill and the Shop frames them."""
    total = sum(lf for lf in new_wall_ask_lfs(job) if lf)
    return round(total, 2) if total > 0 else None


def new_wall_length_unread(job: str) -> bool:
    """: some new-wall ask in the job has no length (the board asks for it)."""
    return any(lf is None for lf in new_wall_ask_lfs(job))


def with_other_new_walls(job: str, lf: Optional[float], at: int) -> Optional[float]:
    """ / (ET round on 91e1781): a length another reader finds at offset ``at`` inside a measured new-wall
 ask is only part of what the asks state. Then the framing length is all the measured asks (new_wall_ask_lfs): "Build
 a new 10 ft wall and a new 8 ft wall." is 18, "Reframe 8 lf of the bathroom wall and the 10 lf kitchen wall." is 18.
 A length outside every ask ("Frame 20 lf of wall. Build a new 10 ft wall.") stays as it is."""
    if not lf:
        return lf
    spans = _new_wall_ask_spans(job)
    if not any(a <= at < a + len(clause) and ask_lf for a, clause, ask_lf in spans):
        return lf
    total = round(sum(ask_lf for _a, _c, ask_lf in spans if ask_lf), 2)
    return total if total > lf else lf


def stated_frame_lf(job: str) -> Optional[float]:
    """Stated wall-framing length: 'frame 14 lf of 2x4 wall' → 14; 'knee wall: 5'2\" long' → 5.17."""
    for pat in _FRAME_LF:
        m = pat.search(job or "")
        if m:
            lf = float(m.group(1))
            return with_other_new_walls(job, lf, m.start(1)) if lf > 0 else None
    # ET narrow round of bf620b65: "foot", the ' mark, a room word before "wall", "wall off", or a length stated elsewhere
    # in the new-wall sentence.
    lf = stated_new_wall_lf(job)
    if lf:
        return lf
    for pat in _KNEE_WALL_LF:
        m = pat.search(job or "")
        if m:
            feet = float(m.group(1))
            inches = float(m.group(2)) if m.group(2) else 0.0
            lf = round(feet + inches / 12.0, 2)
            return lf if lf > 0 else None
    return None


_LVP_WORD = r"(?:lvp|lvt|luxury\s+vinyl(?:\s+plank)?|vinyl\s+plank)"
_LVP_NUM = r"(\d[\d,]*(?:\.\d+)?)"
_LIST_ROOM = r"(?:[a-z]+['’]?s?\s+)?[a-z]+(?:\s+room)?"
_LIST_ROOMS = (rf"(?:both\s+(?:of\s+the\s+)?(?:bed\s*)?rooms|all\s+(?:the\s+|of\s+the\s+)?(?:(?:two|three|four|2|3|4)\s+)?(?:bed\s*)?rooms|"
               rf"(?:the\s+)?(?:two|three|four|2|3|4)\s+(?:bed\s*)?rooms|the\s+(?:bed\s*)?rooms|every\s+room|each\s+room|"
               rf"(?:the\s+)?{_LIST_ROOM}(?:\s*,\s*(?:the\s+)?{_LIST_ROOM})*\s*,?\s+(?:and|&)\s+(?:the\s+)?{_LIST_ROOM})")
_LIST_SEP = (r"(?:\s+(?:after|before|once)\s+(?:removing|tearing\s+out|pulling\s+up)\s+(?:the\s+)?(?:old\s+|existing\s+)?(?:lvp|lvt|flooring|floors?))?"
             r"(?:\s*[.;]\s*(?:then\s+)?(?:remove|tear\s+out|pull\s+up|rip\s+out)\s+(?:the\s+)?(?:old\s+|existing\s+)?(?:lvp|lvt)(?:\s+flooring)?(?:\s+first)?)?"
             r"(?:\s*[.,;]?\s*(?:together\s+)?(?:it|that|which|they)(?:['’]s|['’]re|\s+is|\s+are|\s+measures?|\s+come\s+to|\s+total)\s+(?:together\s+)?"
             r"|\s*[.,;:]?\s*total(?:\s+is|\s*:)?\s+"
             r"|\s*(?:\(|,|;|:|\.|[-–—])?\s*)")
# "… in all three rooms except the hall. It is 250 sf.": the total is for the rooms left (review of 97298c8, item 5).
_LIST_EXCEPT = rf"(?:\s*,?\s+(?:except(?:\s+for)?|but\s+not|other\s+than|excluding)\s+(?:the\s+)?{_LIST_ROOM})?"
_LIST_AREA = (rf"(?:about\s+|approx\.?\s+|approximately\s+|~\s*|roughly\s+|around\s+|est\.?\s+)?{_LVP_NUM}\s*{_SF_UNIT}\b"
              r"(?!\s+of\s+(?!(?:new\s+|the\s+)?(?:lvp|lvt|luxury|vinyl|floor|flooring|planks?|space)\b))"
              r"(?!\s+(?:living|house|home|ranch|colonial|cape|condo|apartment|townhouse|basement|finished|split)\b)")
# "200 sf of owner-supplied LVP" states the area; who bought the planks does not hide it.
_LVP_OWNER_ADJ = (
    r"(?:owner|customer|client|homeowner)(?:['’]s)?(?:[\s-]+(?:supplied|provided|bought|purchased|furnished))?"
)
_LVP_SF = (
    # "600 sf of LVP", "300 sf of new LVP", "800 sf living of LVP" (job_for_model inserts "living").
    re.compile(
        rf"{_LVP_NUM}\s*{_SF_UNIT}(?:\s+living)?\s+(?:of\s+)?(?:(?:the|new|old|existing|{_LVP_OWNER_ADJ})\s+){{0,3}}{_LVP_WORD}\b", re.I
    ),
    # "Install LVP flooring 600 sf": the number after LVP, never across "and" or a sentence break.
    re.compile(
        rf"\b{_LVP_WORD}\b(?:\s+(?:flooring|floor|planks?))?(?:(?!\band\b)[^.;\d\n]){{0,16}}?{_LVP_NUM}\s*{_SF_UNIT}\b",
        re.I,
    ),
    # "LVP in both rooms, about 300 sf", "LVP in the bedroom and kitchen (300 sf total) /, 200 sf /. It is
    # 200 sf.", "LVP in the kitchen, bedroom and hall. It is 300 sf.": the total for the listed rooms (review
    # 2026-11-14; Ed 4:34 PM ruling 2 and 9:47 PM answers 1-2).
    re.compile(
        rf"\b{_LVP_WORD}\b(?:\s+(?:flooring|floor|planks?))?\s+(?:in|for|on|throughout)\s+{_LIST_ROOMS}{_LIST_EXCEPT}{_LIST_SEP}{_LIST_AREA}",
        re.I,
    ),
    # "The bedroom and kitchen get LVP. It is 200 sf."
    re.compile(
        rf"(?:^|(?<=[.;!?\n]))\s*(?:the\s+)?{_LIST_ROOMS}\s+(?:get|gets|need|needs|will\s+get|are\s+getting|to\s+get)\s+(?:new\s+)?{_LVP_WORD}\b"
        rf"(?:\s+(?:flooring|floors?))?{_LIST_SEP}{_LIST_AREA}",
        re.I,
    ),
)
# A removal verb in the area's clause. "old" / "existing" alone is not removal: "Replace 300 sf
# of existing LVP with new LVP" installs 300 sf.
_LVP_REMOVAL = re.compile(
    r"\b(?:remov(?:e|ed|ing|al)|tear(?:ing)?\s+(?:out|up)|demo(?:lish|lition)?|rip(?:ping)?\s+(?:out|up)|"
    r"pull(?:ing)?\s+(?:out|up)|take\s+(?:out|up))\b",
    re.I,
)


def stated_lvp_sf(job: str) -> Optional[float]:
    """Stated LVP area to install: '600 sf of LVP' / 'Install LVP flooring 600 sf' → 600.

 separate stated LVP areas add ("200 sf of LVP in the kitchen and 100 sf of
 LVP in the bedroom" → 300). An area in a removal clause ("Remove 144 sf of old LVP") is not
 installed; "Replace 300 sf of existing LVP with new LVP" is 300. "400 sf of LVP and 50 sf of tile" is 400: the number never comes from across "and".
 """
    text = job or ""
    found: dict[int, float] = {}
    for pi, pat in enumerate(_LVP_SF):
        for m in pat.finditer(text):
            start = m.start(1)
            if start in found:
                continue
            # The clause the area sits in: back to a sentence break or "and".
            head = re.split(r"[.;\n]|(?<!remove )\band\b(?!\s+replace)", text[: m.start()])[-1]
            body = m.group(0) if pi < 2 else _list_head(m)
            if _LVP_REMOVAL.search(head + " " + body) and not (
                    pi >= 2 and re.search(r"(?i)\b(?:remove\s+(?:and|&)\s+replace|r\s*&\s*r)\b", head + " " + body)):
                continue  # a remove-and-replace of the listed rooms installs the same total (review 2026-11-15, item 9)
            # "No LVP in the 200 sf bedroom" is a cut, never an area to install (review 2026-11-14).
            if re.search(r"(?i)\b(?:no|not|without|never|skip)\s+(?:(?:the|any|new|old)\s+)?$", head) and re.match(
                    r"(?i)\s+(?:[a-z]+['’]?s?\s+)?(?:bed\s*room|bedroom|kitchen|bath|bathroom|hall|hallway|closet|den|office|room|"
                    r"living|dining|family|laundry|great|sun|mud|basement|foyer|entry|pantry|loft|nook)", text[m.end():m.end() + 30]):
                continue  # only "No LVP in the 200 sf bedroom" (the area of the room cut)
            if pi >= 1 and re.search(r"(?i)\b(?:no|not|without|never|skip)\s+(?:(?:the|any|new|old)\s+)?$", head):
                continue  # "No LVP in the hall, 244 sf total.": a cut with its area, never an install area (review of 31cb601)
            sf = float(m.group(1).replace(",", ""))
            if pi >= 2 and _list_area_is_rooms(text, m, sf):
                continue  # the area is the last room's own, read by the room reader (review 2026-11-15)
            if pi >= 2 and _cut_after_total(text, m.end()):
                continue
            if pi >= 2 and sf > 0 and not re.search(r"(?i)\b(?:it|that|which|they)(?:['’]s|\s+(?:is|are|measures?|come|total))\b|total", m.group(0) + text[m.end():m.end() + 8]):
                # A bare total after a two-room list that equals the rooms' sum bills room by room ("Install
                # LVP in the kitchen and bedroom, 244 sf." = 144 + 100, 2026-11-13).
                try:
                    import itertools as _it
                    from pricing_engine import _sized_rooms as _pe_sized, lvp_room_text as _pe_rooms
                    areas = [a for _n, a in _pe_sized(_pe_rooms(text)) if a]
                    if any(abs(sum(c) - sf) < 0.5 for k in {2, len(areas)} if 2 <= k <= len(areas)
                           for c in _it.combinations(areas, k)):
                        continue
                except ImportError:  # pragma: no cover
                    pass
            if sf > 0:
                found[start] = sf
    total = sum(found.values())
    if total <= 0:
        # "Remove the LVP in the bedroom and kitchen. It is 200 sf. Install new LVP.": the rooms' total
        # covers a room-less install too (review 2026-11-14, eighth pass).
        carried = _list_total(text, removal=True)
        if carried and re.search(rf"(?i)(?:^|[.;!?\n]|\band\b)\s*(?:then\s+)?(?:install|lay|put\s+down|add)\s+(?:the\s+)?(?:new\s+)?{_LVP_WORD}"
                                 r"(?:\s+(?:flooring|floors?))?\s*(?:[.;!?\n]|$)", text):
            return carried
    return total if total > 0 else None


def _cut_after_total(text: str, end: int) -> bool:
    """A real LVP cut of a listed room after a list total ("… all three rooms. It is 300 sf. Not the hall." / "Skip
 the bedroom." / "No LVP in the kitchen." / "Do not install LVP in the kitchen."): the total includes the room
 cut, so it is not used; the rooms left bill at their own sizes (review of 97298c8, item 5). The whole sentence
 is the cut, and the room is one of the job's sized rooms: "Skip painting the bedroom.", "Not sure about the
 kitchen cabinets.", "Skip the hall closet." are no cut (review of 31cb601, item 1)."""
    try:
        from pricing_engine import _sized_rooms as _sized, lvp_reader_text as _reader
        rooms = {n for n, _a in _sized(_reader(text or "")) if _a}
    except ImportError:  # pragma: no cover
        return False
    if not rooms:
        return False
    names = "|".join(re.escape(n) for n in sorted(rooms, key=len, reverse=True))
    room = rf"(?:the\s+)?(?:{names})(?:\s+(?:floor|floors|area))?"
    lvp = rf"(?:new\s+|the\s+|any\s+)?{_LVP_WORD}(?:\s+(?:flooring|floors?))?"
    cut = re.compile(
        rf"(?i)\s*(?:but\s+)?(?:(?:not|skip|except|exclude|excluding|leave\s+out)\s+(?:in\s+|for\s+)?{room}"
        rf"|(?:no|without)\s+{lvp}\s+(?:in|for|on)\s+{room}"
        rf"|(?:do\s+not|don['’]t|dont)\s+(?:install|put(?:\s+down)?|lay|do)\s+{lvp}\s+(?:in|on|for)\s+{room}"
        rf"|(?:do\s+not|don['’]t|dont)\s+(?:do|include)\s+{room}"
        rf")\s*(?:,?\s*please|,?\s*(?:though|too))?\s*")
    return any(cut.fullmatch(sent) for sent in re.split(r"[.;!?\n]+", (text or "")[end:]) if sent.strip())


def _list_head(m) -> str:
    """A room-list match without its separator ("… in both rooms after removing the old LVP. It is 200 sf." → "…
 in both rooms"): the removal words of the separator do not make the install a removal."""
    k = m.start(1) - m.start()
    return re.split(r"(?i)\s+(?:after|before|once)\s+|[.;]\s*(?:then\s+)?(?:remove|tear|pull|rip)", m.group(0)[:k])[0]


def _list_area_is_rooms(text: str, m, sf: float) -> bool:
    """The list match's area is its last room's own area (pricing_engine.list_area_is_the_rooms)."""
    try:
        from pricing_engine import list_area_is_the_rooms as _own, _ROOM_VOCAB as _voc
    except ImportError:  # pragma: no cover
        return False
    seg = m.group(0)
    k = m.start(1) - m.start()
    rooms = list(re.finditer(rf"(?i)\b(?:{_voc})\b", seg[:k]))
    if not rooms or len(rooms) < 2 and not re.search(r"(?i)\b(?:and|&)\b", seg[:k]):
        return False
    return _own(text, m.start() + rooms[-1].start(), sf)


def _list_total(text: str, removal: bool) -> Optional[float]:
    """A stated total after a room list ("… in the bedroom and kitchen. It is 200 sf.") on the removal side
 (removal=True) or the install side."""
    try:
        from pricing_engine import lvp_both_rooms_held as _held
        held = _held(text or "")
    except ImportError:  # pragma: no cover
        held = False
    for pat in _LVP_SF[2:]:
        for m in pat.finditer(text or ""):
            if held and re.search(r"(?i)\bboth\b|\btwo\s+rooms\b", m.group(0)):
                continue  # a total inside a held "both rooms" piece (Ed A) is not carried
            head = re.split(r"[.;\n]|(?<!remove )\band\b(?!\s+replace)", text[: m.start()])[-1]
            if bool(_LVP_REMOVAL.search(head + " " + m.group(0))) == removal:
                sf = float(m.group(1).replace(",", ""))
                if sf > 0 and not _list_area_is_rooms(text, m, sf) and not _cut_after_total(text, m.end()):
                    return sf
    return None


_VERB_WORDS = (
    r"install(?:s|ed|ing)?|lay(?:ing)?|put|add(?:ing)?|replac(?:e|ing)|remov(?:e|ing)|tear(?:ing)?|"
    r"demo(?:lish|lition)?|rip(?:ping)?|pull(?:ing)?|take|haul(?:ing)?|paint(?:ing)?|prime|patch(?:ing)?|"
    r"frame|fur|insulate|sheetrock|hang|set|run|wire|repair|clean|sand|stain|dispose|"
    # "tile" is a verb only with a direct object: an article / possessive or a room ("tile the
    # bedroom", "tile bedroom", "tile the bath"). A lone "tile", "tile underneath", "tile walls",
    # "tile in / on..." is a noun (2026-11-11).
    r"tile(?=\s+(?:the|a|an|my|our|this|that|bed\s*rooms?|bedrooms?|baths?|bathrooms?|kitchens?|"
    r"showers?|halls?|hallways?|basement|foyer|entry|laundry|den|office|closets?)\b)"
)
_LEADING_VERB = re.compile(
    rf"^\s*(?:then\s+|also\s+|please\s+|we\s+will\s+|will\s+)?(?P<verb>(?:{_VERB_WORDS})\b(?:\s+(?:out|up|away|off|of))?)",
    re.I,
)
_PARTICLES = r"(?:out|up|away|off|of)"
_AND_ROOM_WORDS = (
    r"(?:living|dining|family|laundry|mud|powder|guest|master|primary|great|bonus|utility|front|back)?\s*"
    r"(?:rooms?|kitchen|bed\s*rooms?|bedrooms?|halls?|hallways?|baths?|bathrooms?|closets?|basement|den|office|"
    r"foyer|entry(?:way)?|attic|garage|porch|stairs?|landing|nook|pantry|study)"
)
_AND_ROOM_EXTRA = r"(?:laundry|dining(?:\s+area)?|sun\s*room|breakfast\s+nook|nook|living\s+area|great\s+room|loft)"
_SIZED_ROOM_NAME = re.compile(
    r"\b([a-z]+(?:\s+(?:room|area|nook))?)\s+\d+(?:\.\d+)?\s*(?:'|’|ft\.?|feet)\s*[x×]\s*\d", re.I
)


# A trade / device / finish noun means the piece is its own work item, not just more rooms.
_TRADE_NOUN = re.compile(
    r"\b(?:outlets?|recept[ia]cles?|plugs?|gfcis?|gfis?|switch(?:es)?|fans?|lights?|fixtures?|lamps?|cans?|"
    r"wafers?|carpet|baseboards?|base|trim|casing|moldings?|mouldings?|tiles?|paint|primer|cabinets?|vanit(?:y|ies)|"
    r"toilets?|sinks?|faucets?|tubs?|showers?|doors?|windows?|walls?|ceilings?|drywall|sheetrock|insulation|batts?|"
    r"lvp|lvt|laminate|hardwood|vinyl|countertops?|counters?|backsplash|shelv(?:es|ing)|blinds?|registers?|vents?)\b",
    re.I,
)


def _room_only_piece(piece: str, sized_names: list[str]) -> bool:
    """A verb-less piece that names a room and no trade / device / finish noun (2026-11-11).

 Any other modifier words may sit around the room ("a bedroom", "the whole bedroom",
 "throughout the bedroom", "bedroom 2", "the bedroom, too", "in the bedroom, 100 sf", "bedroom
 floors"). A "with..." tail is ignored ("bedroom with new baseboard"). "carpet in the bedroom",
 "2 outlets in the bedroom", "new baseboard in the bedroom" are their own work items.
 """
    head = re.split(r"\bwith\b", piece or "", maxsplit=1, flags=re.I)[0]
    names = [_AND_ROOM_WORDS, _AND_ROOM_EXTRA] + [re.escape(n) for n in sized_names]
    if not re.search(r"\b(?:" + "|".join(names) + r")\b", head, re.I):
        return False
    return not _TRADE_NOUN.search(head)


_LIST_FILLER = (r"(?:the|a|an|then|and|also|too|as\s+well\s+as|as\s+well|including|along\s+with|together\s+with|both|"
                r"in|into|next|finally|plus|please)")
_FILLER_ONLY = re.compile(rf"(?:\s|,|&|\b{_LIST_FILLER}\b)+", re.I)


def _room_list_sentence(sentence: str, sized_names: list[str]) -> bool:
    """A sentence that is only the rest of a room list (2026-11-12).

 Articles / fillers and room names, nothing else: "the bedroom" (what job_for_model leaves of
 "and then the bedroom"), "the bedroom and the hall", "Bedroom too". Any other word — a verb or
 copula ("is staying", "stays carpeted", "needs paint"), a negation ("not the bedroom"), a room
 size ("Bedroom 10' x 10'") — makes it its own sentence, so an excluded room never gets the work.
 """
    names = [_AND_ROOM_WORDS, _AND_ROOM_EXTRA] + [re.escape(n) for n in sized_names]
    room = r"(?:" + "|".join(names) + r")"
    if not re.search(rf"\b{room}\b", sentence, re.I):
        return False
    return bool(re.fullmatch(rf"(?:\s|,|&|\b{_LIST_FILLER}\b|\b{room}\b)+", sentence, re.I))


def _rooms_named(text: str, sized_names: list[str]) -> int:
    """How many room names the text holds (room words, the extra names, any sized room name)."""
    names = [re.escape(n) for n in sized_names] + [_AND_ROOM_EXTRA, _AND_ROOM_WORDS]
    return len(re.findall(r"\b(?:" + "|".join(names) + r")\b", text or "", re.I))


# Room words that are not where the work goes ("up to the stairs", "to match the hall", "transition
# at the hall", "room by room"), and the room sizes themselves ("bedroom 10' x 10', install LVP").
_NOT_PLACE = re.compile(r"\b(?:up\s+to|to\s+match|near|at|by|past)\s+(?:the\s+|a\s+|an\s+|each\s+)?[a-z]+\b", re.I)
_NOT_PLACE_FROM = re.compile(r"\bfrom\s+(?:the\s+|a\s+|an\s+)?[a-z]+\b", re.I)
_SIZE_PHRASE = re.compile(
    r"\b[a-z]+(?:\s+(?:room|area|nook))?\s+\d+(?:\.\d+)?\s*(?:'|’|ft\.?|feet)\s*[x×]\s*\d+(?:\.\d+)?\s*(?:'|’|ft\.?|feet)?",
    re.I,
)


def _names_sized_place(clause: str, sized_names: list[str]) -> bool:
    """The clause names a sized room as the place for the work (2026-11-12).

 With no sized room in the job, any room word counts (nothing can narrow). Otherwise a room size
 ("bedroom 10' x 10', install LVP") and a non-scope phrase ("up to the stairs", "to match the
 hall", "transition at the hall", "from the entry" on an install) do not name the place.
 """
    if not sized_names:
        return bool(_rooms_named(clause, sized_names))
    c = place_text(_SIZE_PHRASE.sub(" ", clause or ""))  # "Remove the old LVP from the kitchen" keeps it
    return bool(re.search(r"\b(?:" + "|".join(re.escape(n) for n in sized_names) + r")s?\b", c, re.I))


def _distinct_sized_rooms(text: str, sized_names: list[str]) -> int:
    """Distinct sized rooms the text lists. A compound is one room ("bedroom closet", "laundry
 room", "hall bath", "kitchen pantry", "master bedroom"); an unsized room never counts."""
    if not sized_names:
        return 0
    names = [re.escape(n) for n in sized_names] + [_AND_ROOM_EXTRA, _AND_ROOM_WORDS]
    groups: list[list[int]] = []
    for m in re.finditer(r"\b(?:" + "|".join(names) + r")\b", text or "", re.I):
        a = m.start() + (len(m.group(0)) - len(m.group(0).lstrip()))
        if groups and re.fullmatch(r"\s*", text[groups[-1][1]:a]):
            groups[-1][1] = m.end()
        else:
            groups.append([a, m.end()])
    found = set()
    for a, b in groups:
        g = re.sub(r"\s+", " ", text[a:b].strip().lower())
        if any(re.search(rf"\b{re.escape(n)}s?\b", g) for n in sized_names):
            found.add(g)
    return len(found)


_RANGE_END = r"(?:the\s+)?[a-z]+(?:\s+(?:room|area|nook))?(?:\s+(?:doorways?|doors?|thresholds?)\b)?"
_ROOM_RANGE = re.compile(
    rf"\bfrom\s+(?P<first>{_RANGE_END})(?P<rest>(?:\s*,?\s+(?:to|through|thru|into)\s+{_RANGE_END})"
    rf"(?:\s*,?\s+(?:(?:to|through|thru|into)\s+{_RANGE_END}|up\s+to\s+(?:the\s+)?[a-z]+(?:\s+(?:room|area|nook))?\s+(?:doorways?|doors?|thresholds?)\b))*)", re.I)


import contextvars as _contextvars

# The sized room names of the job being read, for the door-path "up to <room>" rule (set by the LVP
# readers that know them; None = not known, the room-word rule applies).
_RANGE_SIZED: "_contextvars.ContextVar" = _contextvars.ContextVar("_RANGE_SIZED", default=None)


class range_sized_scope:
    def __init__(self, names):
        self.names = {re.sub(r"\s+", " ", str(n).lower()) for n in (names or ())}

    def __enter__(self):
        self.token = _RANGE_SIZED.set(self.names)
        return self

    def __exit__(self, *exc):
        _RANGE_SIZED.reset(self.token)
        return False


_UPTO_ROOM = (r"(?:kitchen|bed\s*room|master\s+bedroom|guest\s+(?:bed)?room|hall(?:way)?|bath(?:room)?|living\s+room|dining\s+room|"
              r"family\s+room|great\s+room|den|office|study|laundry(?:\s+room)?|pantry|foyer|entry(?:way)?|basement|nook|"
              r"loft|sunroom|mud\s*room|closet|bonus\s+room)")


def _range_as_list(m: "re.Match") -> str:
    """ "from the kitchen through the hall to the bedroom" → "in the kitchen and the hall and the
 bedroom". A door at the far end is not a room ("from the kitchen to the bedroom door" → "in the
 kitchen"); a doorway on the way is the path ("through the hall doorway to the bedroom")."""
    ends = [m.group("first")] + re.findall(rf"(?:up\s+to|to|through|thru|into)\s+({_RANGE_END})", m.group("rest"), re.I)
    door = re.compile(r"\s+(?:doorways?|doors?|thresholds?)$", re.I)
    rooms = []
    # The door end is on the path only when " up to <another room>" follows ("… through the hall
    # doorway up to the bedroom"); "up to the carpet / the transition strip / the bedroom" (the same
    # room as the door) is not (review 2026-11-12).
    up = re.match(rf"\s*,?\s+up\s+to\s+(?:the\s+)?(?P<room>{_UPTO_ROOM})\b", m.string[m.end():], re.I)
    last = re.sub(r"^the\s+", "", ends[-1].strip(), flags=re.I) if ends else ""
    continues = bool(up) and not re.match(rf"{re.escape(up.group('room'))}s?\b", last, re.I)
    sized = _RANGE_SIZED.get()
    if continues and sized is not None:
        # Only a sized room continues the path ("up to the closet / den / hallway" with no size does not).
        continues = re.sub(r"\s+", " ", up.group("room").lower()) in sized
    for i, e in enumerate(ends):
        e = re.sub(r"^the\s+", "", e.strip(), flags=re.I)
        if door.search(e):
            if i == len(ends) - 1 and not continues:
                continue
            e = door.sub("", e)
        rooms.append(e)
    return ("in the " + " and the ".join(rooms)) if rooms else " "


_DOOR_PATH = re.compile(
    r"\b(?:through|thru|past)\s+(?:the\s+)?(?P<a>[a-z]+(?:\s+(?:room|area|nook))?)\s+(?:doorways?|doors?)\s+(?:and\s+)?"
    r"(?:into|to|through|thru)\s+(?:the\s+)?(?P<b>[a-z]+(?:\s+(?:room|area|nook))?)\b(?!\s+(?:doorways?|doors?|thresholds?)\b)", re.I)
_DOOR_TO_DOOR = re.compile(
    r"\b(?:through|thru|past)\s+(?:the\s+)?[a-z]+(?:\s+(?:room|area|nook))?\s+(?:doorways?|doors?)\s+(?=(?:up\s+)?(?:to|into|until)\s+"
    r"(?:the\s+)?[a-z]+(?:\s+(?:room|area|nook))?\s+(?:doorways?|doors?|thresholds?)\b)", re.I)
_DOOR_BOUNDARY = re.compile(
    # "up to the hall closet door": the door is the closet's (review 2026-11-14, seventh pass).
    r"\b(?:up\s+to|to|through|thru|into|until)\s+(?:the\s+)?(?:[a-z]+\s+)??(?P<room>[a-z]+(?:\s+(?:room|area|nook))?)\s+"
    r"(?:doorways?|doors?|thresholds?)\b", re.I)


def door_boundary_rooms(clause: str) -> list[str]:
    """Rooms named only as a door the work stops at ("Install LVP (up) to / through the bedroom
 doorway"): the room beyond the door is not part of the job (review 2026-11-12). Ranges
 ("from the kitchen to the bedroom door") are read first by place_text."""
    c = _DOOR_PATH.sub(" ", _DOOR_TO_DOOR.sub(" ", _ROOM_RANGE.sub(" ", clause or "")))
    rest = _DOOR_BOUNDARY.sub(" ", c)
    # A room the clause also names as a place ("in the kitchen through the bedroom door into the
    # bedroom", "… into the bedroom doorway and the bedroom") is not cut.
    return [m.group("room").lower() for m in _DOOR_BOUNDARY.finditer(c)
            if not re.search(rf"\b{re.escape(m.group('room'))}s?\b", rest, re.I)]


def place_text(clause: str) -> str:
    """The clause without room words that are not where the work goes ("transition at the hall",
 "to match the hall", "up to the stairs"; "from the entry" on an install). A range ("from the
 kitchen to / through / into the bedroom") names every room in it (2026-11-12)."""
    c = _ROOM_RANGE.sub(_range_as_list, clause or "")
    named_place = bool(re.search(rf"\b(?:in|from)\s+(?:the\s+)?(?:{_AND_ROOM_EXTRA}|{_AND_ROOM_WORDS.strip()})\b", c, re.I))
    # "… in the kitchen through the hall doorway to the bedroom doorway": the hall is on the way;
    # with no place named ("Install LVP through the hall doorway to the bedroom door") the job is
    # every room short of the door.
    c = _DOOR_TO_DOOR.sub((lambda m: " and in the " + re.sub(r"^(?:through|thru|past)\s+(?:the\s+)?", "", m.group(0), flags=re.I)
                           .split()[0] + " ") if named_place else " ", c)
    c = _DOOR_PATH.sub(lambda m: f"in the {m.group('a')} and the {m.group('b')}", c)
    c = _DOOR_BOUNDARY.sub(" ", c)
    c = _NOT_PLACE.sub(" ", c)
    return c if _LVP_REMOVAL.search(c) else _NOT_PLACE_FROM.sub(" ", c)


# job_for_model breaks a sentence at "then" and at a task comma (", install …"); raw text (Shop)
# is split the same way so both read the same clauses (2026-11-12).
_THEN_BREAK = re.compile(r"(?<=[^\s.;])\s*,?\s+then\b\s*", re.I)
_TASK_COMMA_BREAK = re.compile(r",\s+(?=(?:install|replace|hang|rough|put|paint|haul|rewire|patch)\b)", re.I)


def _continues(prev: str, more: str, sized_names: list[str]) -> bool:
    """A room list joins the clause before it only when that clause names a sized room as the
 place for the work, or the list limits the job to two or more distinct sized rooms ("Both the
 kitchen and the bedroom.").: "Including / As well as / And then [rooms]"
 after a room-less ask names rooms, it does not cut any: the ask stays job-wide."""
    if _names_sized_place(prev, sized_names):
        return True
    # "Install LVP through the bedroom door and into the closet": the doorway is the path.
    if re.search(r"\b(?:through|thru|past)\s+(?:the\s+)?[a-z]+\s+(?:doorways?|doors?)\s*$", prev or "", re.I):
        return True
    return bool(re.match(r"\s*both\b", more or "", re.I)) and _distinct_sized_rooms(more, sized_names) >= 2


def _sized_room_names(text: str) -> list[str]:
    return list(_sized_room_names_cached(text or ""))


import functools as _functools


@_functools.lru_cache(maxsize=8192)
def _sized_room_names_cached(text: str) -> tuple:
    """Sized room names, longest first; a leading "and" / "the" / "a" is never part of the name. Also
 the room-word forms the LVP room reader reads (pricing_engine._ROOM_SIZE_MORE / _ROOM_AREA:
 "Bedroom 10x10", "Kitchen: 12' x 12'", "the bedroom (200 sf)"), review 2026-11-13."""
    stop = ("with", "of", "and", "the", "a", "an", "is", "are", "measures", "measuring", "measured", "approximately", "roughly", "sized", "was", "be")
    out = set()
    for m in _SIZED_ROOM_NAME.finditer(text or ""):
        words = m.group(1).lower().split()
        if len(words) == 2 and words[0] in stop:
            words = words[1:]
        if words[0] not in stop:
            out.add(" ".join(words))
    try:
        from pricing_engine import _ROOM_SIZE_MORE, _ROOM_AREA
        for rx in (_ROOM_SIZE_MORE, _ROOM_AREA):
            for m in rx.finditer(text or ""):
                words = re.sub(r"\s+", " ", m.group(1).lower()).split()
                out.add(" ".join(words) if len(words) == 2 and words[1] in ("room", "area", "nook") else words[-1])
    except ImportError:  # pragma: no cover
        pass
    return tuple(sorted(out, key=len, reverse=True))


def and_clauses(text: str) -> list[str]:
    return _and_clauses(text)


def _room_groups(text: str, sized_names: list[str]) -> list[str]:
    """Room names in the text, a compound as one ("bedroom closet"), lower case."""
    names = [re.escape(n) for n in sized_names] + [_AND_ROOM_EXTRA, _AND_ROOM_WORDS]
    groups: list[list[int]] = []
    for m in re.finditer(r"\b(?:" + "|".join(names) + r")\b", text or "", re.I):
        a = m.start() + (len(m.group(0)) - len(m.group(0).lstrip()))
        if groups and re.fullmatch(r"\s*", text[groups[-1][1]:a]):
            groups[-1][1] = m.end()
        else:
            groups.append([a, m.end()])
    return [re.sub(r"\s+", " ", text[a:b].strip().lower()) for a, b in groups]


_FLOOR_NOUN = r"(?:\s+(?:carpet|carpeting|floors?|flooring|hardwood|vinyl|laminate))?"
_APOS = r"['’]?"


def _room_list_re(sized_names: list[str]) -> str:
    """Regex text for a room list: "the bedroom", "the hall or bedroom", "the bedroom closet"."""
    names = [re.escape(n) for n in sized_names] + [_AND_ROOM_EXTRA, _AND_ROOM_WORDS]
    room = r"(?:" + "|".join(names) + r")s?"
    one = rf"(?:either\s+|both\s+)?(?:the\s+|that\s+|this\s+)?{room}(?:\s+{room})*"
    return rf"{one}(?:\s*(?:,?\s*and\s+(?:no\s+)+|,\s*and|,\s*or|,\s*nor|,\s*(?:no\s+)+|,|and|or|nor|&|/)\s*{one})*"


# Words around a real cut that do not change it ("Kitchen only for now.", "Skip the bedroom please.",
# "Except the bedroom, which stays.", "… done by Friday."), 2026-11-12.
_CUT_TRAIL = re.compile(
    r"(?:\s*,?\s*(?:for\s+now|for\s+the\s+moment|for\s+this\s+job|please|(?:this|next)\s+(?:time|week|month|year)|though|right\s+now|at\s+this\s+time|"
    r"today|anymore|now|,\s*just\s+[a-z]+|which\s+stays?|that\s+stays?|it\s+stays?|by\s+[a-z]+|until\s+[a-z]+|before\s+[a-z]+))+\s*$", re.I)
_CUT_LEAD = re.compile(r"^\s*(?:please|also|and|but|so|ok(?:ay)?)\s*,?\s+", re.I)


# The LVP word in a cut, with the words the trade synonyms leave around it ("NuCore LVP",
# "waterproof LVP", "LVP flooring", 2026-11-12).
_CUT_LVP = (rf"(?:(?:nucore|nu-core|waterproof|rigid[\s-]core)\s+)*{_LVP_WORD}s?"
            r"(?:\s+(?:flooring|floors?|planks?|tiles?))?")


# A negated subject before the LVP work: "We / They / She / The customer / Homeowner's / I'm … not
# doing", "aren't / isn't / won't (be) …", "will not (be) …" (2026-11-12).
_NEG_SUBJ = (
    r"(?=[^.;]*(?:\bnot\b|n['’]t\b|\bwont\b))"
    r"(?:(?:the|she|he|i|we|they|customer|homeowner|owner|client|is|are|am|will|be|not|wont|"
    r"she['’]s|he['’]s|i['’]m|we['’]re|they['’]re|customer['’]s|homeowner['’]s|owner['’]s|client['’]s|"
    r"aren['’]t|isn['’]t|won['’]t|wasn['’]t|weren['’]t)\s+){1,5}"
)


def _scope_cut_patterns(sized_names: list[str]) -> tuple[list, list]:
    """(exclusion patterns, limit patterns), each matched against a whole sentence (2026-11-12).

 The sentence is matched after leading "please / and / but" and trailing filler ("for now",
 "please", "this time", "though", "which stays", "by Friday") are taken off. A cut is a sentence
 whose subject is the room itself: "The bedroom is staying", "The bedroom carpet is staying",
 "Bedroom stays carpeted", "Skip / Not / Except / Excluding / Not including / No the bedroom
 [floor]", "Everything / All rooms except the bedroom", "Leave the bedroom [carpet] alone / out /
 for later", "Leave out the bedroom", "(We are) not doing the bedroom", "No work in the bedroom",
 "Don't touch the bedroom", "The bedroom isn't part of this / is out of scope", "Bedroom N/A",
 "The bedroom later", and the LVP work itself negated ("Do not install LVP in the bedroom", "No
 LVP in / for the hall", "The bedroom does not get LVP"). A limit is "Only / Just (do) the
 kitchen [floor]", "Kitchen only", "… only wants / needs the kitchen done …". A sentence where the
 room is the setting for something else ("The kitchen cabinets are staying", "The bedroom has no
 closet", "The kitchen was just remodeled", "Only the bedroom has carpet") is neither.
 """
    rl = _room_list_re(sized_names)
    rlf = rf"{rl}{_FLOOR_NOUN}"
    n_t = rf"n{_APOS}t"
    lvp = rf"(?:(?:the\s+|any\s+|new\s+|old\s+|existing\s+)?(?:{_CUT_LVP}|flooring|floors?))"
    flags = re.I
    excl = [
        rf"{rlf}\s+(?:(?:is|are|will)\s+)?(?:staying|stays|stay)"
        rf"(?:\s+(?:as\s+is|as-is|as\s+it\s+is|carpeted|carpet|the\s+same|put|alone|untouched))?",
        rf"{rl}\s+(?:(?:is|are)\s+)?excluded",
        rf"{rl}\s+(?:is\s+not|are\s+not|is{n_t}|are{n_t}|not)\s+(?:included|in\s+(?:the\s+)?scope|"
        rf"part\s+of\s+(?:this|it|the)(?:\s+(?:job|scope|work|project))?)",
        rf"{rl}\s+(?:(?:is|are)\s+)?out\s+of\s+scope",
        rf"{rl}\s*[:,–—-]?\s*\(?(?:n/?a|no|not|not\s+included|later|not\s+now|skip|next\s+(?:week|month|year)|in\s+the\s+spring)\)?",
        rf"{rlf}\s+work",
        rf"no\s+{rlf}\s+work",
        rf"(?:skip|not(?:\s+including)?|except(?:\s+for)?|excluding|exclude|without|omit|no|no\s+work\s+in|nothing\s+in|leave\s+out|"
        rf"do{n_t}\s+touch|do\s+not\s+touch|do{n_t}\s+do|do\s+not\s+do|do{n_t}\s+include|do\s+not\s+include|not\s+in|"
        rf"(?:we\s+are\s+|we{_APOS}re\s+|we\s+will\s+)?not\s+doing|(?:we\s+are\s+|we{_APOS}re\s+)?skipping)\s+(?:in\s+)?{rlf}",
        rf"(?:we\s+are\s+|we{_APOS}re\s+|we\s+will\s+)?not\s+doing\s+{rlf}\s+yet",
        rf"(?:everything|everywhere|all(?:\s+(?:the|of\s+the))?\s+rooms?|all\s+of\s+it|the\s+rest)\s+"
        rf"(?:except(?:\s+for)?|but|excluding|other\s+than|besides)\s+(?:in\s+)?{rlf}",
        rf"leave\s+{rlf}(?:\s+(?:alone|as\s+is|as-is|out|untouched|for\s+later))?",
        # job_for_model writes "We are not doing the bedroom" as "We are no bedroom".
        rf"(?:we\s+are|we{_APOS}re|we\s+will\s+be)\s+no\s+{rlf}",
        # The LVP work itself, negated (another trade — "Do not paint the bedroom" — is not a cut).
        rf"(?:do\s+not|do{n_t})\s+(?:install|lay|put|do)\s+(?:{lvp}\s+|it\s+)?(?:in|on|for)\s+{rl}",
        # "No old LVP in the bedroom" is a condition note; "No old LVP flooring in the bedroom" is a cut (2026-11-12).
        rf"no\s+(?:new\s+)?(?:(?:old|existing|original)\s+(?={_LVP_WORD}s?\s+(?:flooring|floors?|planks?|tiles?)\b))?"
        rf"(?:{_CUT_LVP}|flooring|floors?)\s+(?:in|for|on)\s+{rl}",
        rf"{_NEG_SUBJ}(?:doing|putting|installing|laying|do|put|install|lay)\s+"
        rf"(?:any\s+|new\s+|the\s+|old\s+|existing\s+)?(?:{_CUT_LVP}|flooring|floors?)\s+(?:in|on|for)\s+{rl}(?:\s+(?:yet|ourselves|themselves))?",
        rf"there\s+(?:will\s+be\s+no|is\s+going\s+to\s+be\s+no|won{_APOS}t\s+be(?:\s+any)?|will\s+not\s+be(?:\s+any)?)\s+"
        rf"(?:new\s+)?(?:{_CUT_LVP}|flooring|floors?)\s+(?:in|for|on)\s+{rl}",
        rf"{rl}\s+(?:does\s+not|does{n_t}|is\s+not|is{n_t}|will\s+not|won{_APOS}t)\s+(?:get|getting|need|needing|be\s+getting)\s+"
        rf"(?:any\s+|new\s+)?(?:{_CUT_LVP}|flooring|floors?)",
    ]
    limit = [
        rf"(?:only|just)\s+(?:do\s+|doing\s+|in\s+)?{rlf}",
        rf"{rlf}\s+only",
        rf".*\b(?:only|just)\s+(?:wants?|needs?|doing)\s+{rlf}(?:\s+done(?:\s+.*)?)?",
    ]
    return [re.compile(x, flags) for x in excl], [re.compile(x, flags) for x in limit]


def _cut_rooms(sentence: str, sized_names: list[str]) -> list[str]:
    rooms = []
    compound_tail = ("closet", "closets", "bath", "bathroom", "pantry", "nook", "room", "area")
    for g in _room_groups(sentence, sized_names):
        words = g.split()
        last = words[-1]
        sized = lambda w: any(re.fullmatch(rf"{re.escape(n)}s?", w) for n in sized_names)
        if len(words) > 1 and last not in compound_tail and all(sized(w) for w in words):
            rooms += words  # "the hall bedroom" (job_for_model's "the hall or the bedroom") is two rooms
        elif sized(g) or sized(last):
            rooms += [g, last]  # "the bedroom closet" is the closet; "hall bath" is the bath
        elif last in ("closet", "closets"):
            rooms.append(g)  # an unsized "<room> closet": no HOLD for a closet that stays
    return rooms


def _without_synthetic_no_lines(text: str) -> str:
    """job_for_model appends "No bedroom." / "No kitchen." lines for "No bedroom furniture", "Skip the
 bedroom door", "no paint in the hall, no bedroom". Such a line is dropped only when the text
 before it has the phrase it came from ("no bedroom <word>", ", no bedroom", "skip / without the
 bedroom <word>", "we are no bedroom") and no "No bedroom." sentence of its own; a "No bedroom."
 the customer typed (its own line or sentence) is kept (2026-11-12)."""
    lines = (text or "").split("\n")
    keep: list = []
    for i, line in enumerate(lines):
        m = re.fullmatch(r"\s*no\s+([a-z]+)\s*\.?\s*", line, re.I)
        if m and i > 0:
            w = re.escape(m.group(1))
            before = "\n".join(lines[:i])
            trigger = re.search(rf"\bno\s+{w}\s+[a-z]|,\s*no\s+{w}\b|\b(?:skip|without|not\s+doing)\s+the\s+{w}\b|"
                                rf"\bwe(?:\s+are|['’]re)\s+no\s+{w}\b|\bno\s+[a-z]+\s+in\s+(?:the\s+)?[a-z]+,\s*(?:no\s+)*{w}\b", before, re.I)
            own = re.search(rf"(?:^|[.;!?\n]\s*)no\s+{w}\s*(?:[.;!?]|$)", before, re.I | re.M)
            if trigger and not own:
                continue
        keep.append(line)
    return "\n".join(keep)


def lvp_scope_cuts(text: str, drop_synthetic: bool = False) -> tuple[set, Optional[set], list]:
    with range_sized_scope(_sized_room_names(text or "")):
        out = _lvp_scope_cuts_impl(text, drop_synthetic)
    lvp_scope_cuts.include = _lvp_scope_cuts_impl.include
    return out


def _lvp_scope_cuts_impl(text: str, drop_synthetic: bool = False) -> tuple[set, Optional[set], list]:
    """(excluded rooms, limit rooms or None, the cut sentences) —.

 Only a sentence that is a true room exclusion or limit (see _scope_cut_patterns) cuts the LVP
 scope; site notes that merely mention a room do not. A limit may end ", not <rooms>" ("Only
 the kitchen, not the bedroom."). Room names are lower case; a compound stays whole ("bedroom
 closet"). The cut sentences are returned so the caller can keep them out of the LVP clauses ("No
 LVP in the hall" is not an ask for the hall)."""
    sized_names = _sized_room_names(text)
    excl_pats, limit_pats = _scope_cut_patterns(sized_names)
    rl = _room_list_re(sized_names)
    excluded: set = set()
    limit: Optional[set] = None
    include: set = set()
    cut_sentences: list = []
    src = _without_synthetic_no_lines(text) if drop_synthetic else (text or "")
    split_text = _TASK_COMMA_BREAK.sub(". ", _THEN_BREAK.sub(". ", src))
    sentences = re.split(r"[.;\n?!]+", split_text)
    for idx, sentence in enumerate(sentences):
        core = _CUT_TRAIL.sub("", _CUT_LEAD.sub("", sentence.strip().strip(","))).strip().strip(",")
        if not core or _SIZE_PHRASE.search(core):
            continue
        # "The kitchen stays put" is the kitchen staying in use, not a cut (review 2026-11-12).
        if re.fullmatch(r"(?:the\s+)?kitchen\s+(?:stays|will\s+stay|is\s+staying)\s+put", core, re.I):
            continue
        tail_cut: list = []
        m = re.search(rf",\s*(?:but\s+)?not\s+(?:in\s+)?(?P<rooms>{rl})\s*$", core, re.I)
        if m:
            tail_cut = _cut_rooms(m.group("rooms"), sized_names)
            core = core[:m.start()].strip()
        m = re.search(rf",\s*(?:just|only)\s+(?P<rooms>{rl})\s*$", core, re.I)
        if m:  # "We are not doing the bedroom, just the kitchen."
            limit = (limit or set()) | set(_cut_rooms(m.group("rooms"), sized_names))
            core = core[:m.start()].strip()
        rooms = _cut_rooms(core, sized_names)
        if not rooms:
            # "We are not doing LVP on the bedroom stairs.": an LVP negation is never an ask, even
            # when it names no sized room; it cuts nothing (2026-11-12).
            if re.fullmatch(rf"(?:{_NEG_SUBJ}(?:doing|putting|installing|laying|do|put|install|lay)|"
                            rf"(?:(?:the\s+)?(?:customer|owner|homeowner|client)\s+is\s+|they\s+are\s+|they{_APOS}re\s+|we\s+are\s+|we{_APOS}re\s+|we\s+)?no)"
                            rf"\s+(?:any\s+|new\s+|the\s+)?(?:{_CUT_LVP}|flooring|floors?)\s+(?:in|on|for)\s+.+", core, re.I) \
                    or re.fullmatch(rf"there\s+(?:will\s+be\s+no|is\s+going\s+to\s+be\s+no|won{_APOS}t\s+be(?:\s+any)?|will\s+not\s+be(?:\s+any)?)\s+"
                                    rf"(?:new\s+)?(?:{_CUT_LVP}|flooring|floors?)\s+(?:in|for|on)\s+.+", core, re.I):
                cut_sentences.append(sentence)
            continue
        if any(p.fullmatch(core) for p in limit_pats):
            # "… only wants the kitchen done first, then the bedroom" / "… done. Then the bedroom." /
            # "… done, plus the bedroom": a room named after the limit (not deferred, not another
            # material) means the job is not limited (review 2026-11-12).
            m_done = re.search(r"\bdone\b(?P<after>.*)$", core, re.I)
            after_rooms = _cut_rooms(m_done.group("after"), sized_names) if m_done else []
            if m_done:
                rooms = _cut_rooms(core[:m_done.start()], sized_names) or rooms
            nxt = next((x for x in sentences[idx + 1:] if x.strip()), "")
            nxt_core = _CUT_TRAIL.sub("", nxt.strip())
            later = re.search(r"\blater\b|\bnext\s+(?:week|month|year)\b|\buntil\b|\bin\s+the\s+spring\b|"
                              r"\bin\s+(?:carpet|tile|hardwood|vinyl|laminate)\b",
                              (m_done.group("after") if m_done else "") + " " + sentence + " " + nxt, re.I)
            same_floor = re.fullmatch(rf"(?:then\s+|and\s+|plus\s+)?(?:{_room_list_re(sized_names)})\s+in\s+(?:{_LVP_WORD})", nxt_core, re.I)
            nxt_rooms = (set(_cut_rooms(nxt_core, sized_names)) - set(rooms)
                         if (_room_list_sentence(nxt_core, sized_names) or same_floor) else set())
            more = (set(after_rooms) | nxt_rooms) - set(rooms)
            # An unsized "<room> closet" after the limit is added to it (a closet HOLD), not a cancel.
            closets = {r for r in more if r.endswith(" closet") and not any(re.fullmatch(rf"{re.escape(n)}s?", r) for n in sized_names)}
            if more - closets and not later:
                # "… done now, then the bedroom in LVP": the rooms of the cancelled limit still bill.
                include |= set(rooms) | (more - closets)
                continue
            limit = (limit or set()) | (set(rooms) - set(after_rooms)) | closets
            excluded |= set(tail_cut)
            cut_sentences.append(sentence)
        elif any(p.fullmatch(core) for p in excl_pats):
            excluded |= set(rooms) | set(tail_cut)
            cut_sentences.append(sentence)
    _lvp_scope_cuts_impl.include = include  # rooms a cancelled "done" limit still names (read right after the call)
    return excluded, limit, cut_sentences


def inline_not_rooms(clause: str, sized_names: list[str]) -> tuple[str, list[str]]:
    """An in-clause exclusion at the end of an LVP clause: (the clause without it, the rooms cut).

 ", not the hall", " but not (in) the bedroom", " except (for / in) the bedroom", " excluding the
 bedroom", "everywhere / everything / all rooms but the hall" (trailing "for now / please" ok)."""
    rl = _room_list_re(sized_names)
    c = _CUT_TRAIL.sub("", clause or "")
    m = re.search(
        rf"(?:,\s*(?:but\s+)?not|\s*,?\s+(?:but\s+)?no|\s*,?\s+but\s+not|\s*,?\s+except(?:\s+for)?|\s*,?\s+excluding|\s*,?\s+other\s+than|"
        rf"(?<=\b(?:everywhere|everything))\s+but|(?<=\brooms)\s+but)\s+(?:in\s+)?(?P<rooms>{rl}){_FLOOR_NOUN}\s*$", c, re.I)
    if not m:
        return clause, []
    return c[:m.start()], _cut_rooms(m.group("rooms"), sized_names)


def room_less_continuations(text: str) -> list[tuple[str, str]]:
    """(clause, room list) for each room list that followed a clause naming no sized room and so
 did not join it ("Install LVP. Including the bedroom closet."). The clause keeps the job-wide
 scope; the list may still name an area the sized rooms leave out (an unsized closet)."""
    skipped: list[tuple[str, str]] = []
    _and_clauses(text, skipped)
    return skipped


def _and_clauses(text: str, skipped: Optional[list] = None) -> list[str]:
    """Clauses split on sentence breaks and on "and" / "&", without orphaning pieces (2026-11-11).

 - A piece that names only room(s) joins the clause before it: "Install LVP in the kitchen and
 bedroom" / "and in the bedroom" / "and bedroom floors" / "and the bedroom too" / "and
 laundry" (any room the job sized) is one clause; "and bedroom with new baseboard" keeps the
 bedroom on it too.
 - A piece that is only a verb (or verb + particle: "Remove", "Demo", "Tear out") goes with the
 clause after it: "Remove and replace 50 sf of floor tile", "Demo and haul away...".
 - Any other piece without a leading verb ("the tile floor", "old tile", "carpet in the bedroom",
 "2 outlets in the bedroom") is its own clause and reuses the previous clause's verb:
 "Remove the vanity and the tile floor" → "Remove the vanity" / "Remove the tile floor";
 "Install LVP in the kitchen and carpet in the bedroom" never puts the bedroom on the LVP clause.
 - A piece with its own leading verb ("paint bedroom", "install 50 sf of floor tile") is its
 own clause. "tile" before a floor / tile noun is a noun, not a verb.
 """
    out: list[str] = []
    sized_names = _sized_room_names(text)
    text = _TASK_COMMA_BREAK.sub(". ", _THEN_BREAK.sub(". ", text or ""))
    for sentence in re.split(r"[.;\n]+", text):
        # A sentence that is only more of the room list continues the clause before it: job_for_model
        # turns "in the kitchen and then the bedroom" into "in the kitchen and. the bedroom". A
        # sentence that says anything else about a room ("The bedroom is staying as is.") does not.
        if sentence.strip() and _FILLER_ONLY.fullmatch(sentence):
            # "And" / "And then" / "Then" / "Also" alone (job_for_model turns ". And then the bedroom."
            # into ". And. the bedroom.") is not a clause; the room sentence after it still joins the
            # clause before (2026-11-12).
            continue
        if out and sentence.strip() and _room_list_sentence(sentence, sized_names):
            # A continuation adds rooms to a clause that already names a sized room as the place.
            # It never turns a room-less ask ("Install LVP. Including the bedroom.") into a one-room
            # ask: that stays job-wide, every sized room (2026-11-12). A list of two or more
            # distinct sized rooms still joins ("Install LVP. Both the kitchen and the bedroom.").
            if _continues(out[-1], sentence, sized_names):
                out[-1] = out[-1] + " and " + sentence
                continue
            if skipped is not None:
                skipped.append((out[-1], sentence))
        pieces = re.split(r"\band\b|&", sentence)
        merged: list[str] = []
        verbs: list[str] = []
        carry = ""
        for piece in pieces:
            if not piece.strip() and not carry:
                continue  # a trailing "and" ("in the kitchen and. the bedroom") is not a clause
            if carry:
                piece = carry + " and " + piece
                carry = ""
            lead = _LEADING_VERB.match(piece)
            if lead and re.fullmatch(rf"\s*(?:{_VERB_WORDS})(?:\s+{_PARTICLES})?\s*", lead.group(0) + piece[lead.end():], re.I):
                carry = piece.strip()  # a bare verb goes with the next piece
                continue
            if lead:
                merged.append(piece)
                verbs.append(lead.group("verb"))
            elif merged and _room_only_piece(piece, sized_names) and (
                    not _room_list_sentence(piece, sized_names) or _continues(merged[-1], piece, sized_names)):
                # The same rule inside a sentence: "Install LVP and then the bedroom" keeps the
                # job-wide scope (Shop reads the raw text, the board job_for_model's).
                merged[-1] = merged[-1] + " and " + piece
            elif merged and _room_list_sentence(piece, sized_names):
                if skipped is not None:
                    skipped.append((merged[-1], piece))
                merged.append(piece)  # its own clause, like a room-list sentence that did not join
                verbs.append("")
            elif merged and verbs[-1]:
                merged.append(verbs[-1] + " " + piece.strip())
                verbs.append(verbs[-1])
            else:
                merged.append(piece)
                verbs.append("")
        if carry:
            merged.append(carry)
        out.extend(m for m in merged if m.strip())
    return out


def stated_lvp_removal_sf(job: str) -> Optional[float]:
    """LVP area named in a removal clause: "Remove 144 sf of LVP" → 144. Areas add."""
    text = job or ""
    found: dict[int, float] = {}
    for pi, pat in enumerate(_LVP_SF):
        for m in pat.finditer(text):
            start = m.start(1)
            if start in found:
                continue
            head = re.split(r"[.;\n]|(?<!remove )\band\b(?!\s+replace)", text[: m.start()])[-1]
            if not _LVP_REMOVAL.search(head + " " + m.group(0)) and not re.search(r"(?i)\b(?:replace|r\s*&\s*r)\b", head):
                continue
            if pi >= 2 and _cut_after_total(text, m.end()):
                continue  # the total includes a room cut after it (review of 97298c8, item 5)
            sf = float(m.group(1).replace(",", ""))
            if sf > 0:
                found[start] = sf
    total = sum(found.values())
    if total <= 0:
        # "Install LVP in the bedroom and kitchen. It is 200 sf. Remove the old LVP.": the rooms' total covers
        # a room-less removal too (review 2026-11-14, eighth pass).
        carried = _list_total(text, removal=False)
        if carried and re.search(rf"(?i)(?:(?:^|[.;!?\n]|\band\b)\s*(?:then\s+)?(?:remove|tear\s+out|rip\s+out|pull\s+up)|\b(?:after|before|once)\s+(?:removing|tearing\s+out|pulling\s+up))"
                                 rf"\s+(?:the\s+)?(?:old\s+|existing\s+)?{_LVP_WORD}(?:\s+(?:flooring|floors?))?(?:\s+first)?\s*(?:[.;!?\n]|$|\.)", text):
            return carried
    return total if total > 0 else None


def lvp_named_for_removal(job: str) -> bool:
    """LVP / LVT in a clause with a removal verb ("Remove the old LVP", "Demolition of the old LVP")."""
    for clause in and_clauses(job or ""):
        if re.search(rf"\b{_LVP_WORD}\b", clause, re.I) and _LVP_REMOVAL.search(clause):
            return True
    return False


def stated_light_fixture_count(job: str) -> int:
    """'8 ceiling light fixtures' / 'eight light fixtures' → 8. Cans and wafers are not here."""
    text = _SIZE_PAIR.sub(" ", (job or "").lower())
    words = r"(?:new\s+)?(?:(?:ceiling|overhead)\s+light(?:\s+fixtures?|s)?\b|light\s+fixtures?\b)"
    #"2x ceiling light fixtures" / "ceiling light fixtures x2" are counts too. A size such
    # as 2x4 (digit right after the x) is never a count.
    prefix = re.search(rf"\b(\d+)\s*[x×]\s+{words}", text)
    if prefix:
        return int(prefix.group(1))
    suffix = re.search(rf"{words}\s*[x×]\s*(\d+)\b(?!\s*(?:in|inch|ft|feet|'|\")\b)", text)
    if suffix:
        return int(suffix.group(1))
    #"6 ceiling lights" / "6 overhead lights" count too. A count comes right before the
    # words, so "4 recessed lights", cans, wafers, and pucks are never counted here.
    return _door_count(text, words)


#light types that are not the $N ceiling fixture line. "recessed light fixtures",
# "vanity light fixture", "ceiling fan light fixture" never ask for a ceiling fixture count.
_OTHER_LIGHT_WORD = re.compile(
    r"(?:recessed|can|cans|wafer|wafers|puck|pucks|pot|vanity|bath|bathroom|fan|exterior|outdoor|"
    r"outside|porch|pendant|track|cabinet|under-cabinet|undercabinet|flood|security|motion|"
    r"emergency|closet|landscape|wall)[,.]?"
)
_LIGHT_INSTALL_VERB = re.compile(r"\b(?:install|replace|hang|put\s+up|swap|mount|add|new)\b")


def light_fixtures_need_count(job: str) -> bool:
    """: ceiling light fixtures to install, named with no stated count.

 'Install ceiling light fixtures' → True. A count is never invented (no qty 1); the desk
 gets a $N HOLD asking how many. Recessed, can, wafer, puck, vanity, fan and other light
 types are not this line, and a mention with no install verb in its sentence is not a request.
 """
    if stated_light_fixture_count(job):
        return False
    text = _SIZE_PAIR.sub(" ", (job or "").lower())
    words = r"(?:(?:ceiling|overhead)\s+light(?:\s+fixtures?|s)?\b|light\s+fixtures?\b)"
    for sentence in re.split(r"[.;!?\n]+", text):
        if not _LIGHT_INSTALL_VERB.search(sentence):
            continue
        for m in re.finditer(words, sentence):
            before = sentence[: m.start()].split()
            if before and _OTHER_LIGHT_WORD.fullmatch(before[-1]):
                continue
            return True
    return False


_SINK_FAUCET_COUNT = re.compile(
    r"\b(\d+|" + "|".join(_NUMBER_WORDS) + r")\s+(?:new\s+)?"
    r"(?:(?:kitchen|vanity|lav(?:atory)?|bath(?:room)?|bar|utility|laundry)\s+)?(?:sink\s+)?faucets?\b",
    re.I,
)


def stated_sink_faucet_count(job: str) -> int:
    """Sum of counted sink faucets: '2 vanity faucets and 1 kitchen faucet' → 3.

 Tub/shower faucets are their own line and are not counted. 0 when no count is typed.
 """
    text = _SIZE_PAIR.sub(" ", (job or "").lower())
    total = 0
    for m in _SINK_FAUCET_COUNT.finditer(text):
        raw = m.group(1).lower()
        total += int(raw) if raw.isdigit() else _NUMBER_WORDS[raw]
    return total


_LUMBER_SIZE = re.compile(
    r"\b2\s*(?:[x×]|\bby\b)\s*(?:3|4|6|8|10|12)\b(?!\s*(?:'|’|′|ft\.?|feet|foot|lf))",
    re.I,
)

_INSUL_SF = (
    re.compile(
        r"\b(?:insulat\w*|batts?)\b[^.;\d]{0,30}?(?:\br-?\s*\d{1,2}[^.;\d]{0,20}?)?"
        r"(?<![\d,])((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*(?:sf|sq\.?\s*ft\.?|sqft|square\s+f(?:ee|oo)t)\b",
        re.I,
    ),
    re.compile(
        r"(?<![\d,])((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*(?:sf|sq\.?\s*ft\.?|sqft|square\s+f(?:ee|oo)t)\s+"
        r"(?:of\s+)?(?:(?:wall|ceiling|attic|fiberglass|mineral|rock|wool|foam|rigid|faced|unfaced|batt|r-?\s*\d{1,2})\s+){0,4}"
        r"(?:batts?|insulation)\b",
        re.I,
    ),
)


#"Insulate walls 120' x 8' R-13" states the wall area (length x height).
#the same length x height after any insulation word in the clause: "Install insulation
# 120' x 8'", "Install batt insulation 120' x 8'", "Fiberglass batts R-13 120' x 8'". An R-value
# may sit between. No comma or sentence break in between, so a room size elsewhere never counts.
_INSUL_WALL_DIMS = re.compile(
    r"\b(?:insulat\w*|batts?)\b[^.,;\n\d]{0,40}?(?:\br-?\s*\d{1,2}[^.,;\n\d]{0,20}?)?"
    r"(\d+(?:\.\d+)?)\s*(?:'|’|ft\.?|feet|lf)?\s*(?:[x×]|\bby\b)\s*"
    r"(\d+(?:\.\d+)?)\s*(?:'|’|ft\.?|feet)?",
    re.I,
)


def stated_insulation_sf(job: str) -> Optional[float]:
    """'insulate 400 sf of wall' / '400 sf of insulation' → 400; "insulate walls 120' x 8'" → 960."""
    # Strip nominal lumber framing (2x4, 2x6, etc.) so it never matches as wall length x height.
    text = _LUMBER_SIZE.sub(" ", job or "")
    for pat in _INSUL_SF:
        m = pat.search(text)
        if m:
            sf = float(m.group(1).replace(",", ""))
            return sf if sf > 0 else None
    m = _INSUL_WALL_DIMS.search(text)
    if m:
        length, height = float(m.group(1)), float(m.group(2))
        if 0 < height <= 20 and 0 < length <= 1000:
            return length * height
    return None


def cabinet_knob_job(job: str) -> bool:
    """Knobs / handles / hinges that are cabinet hardware (a cabinet, drawer, pull or hole is named), not door knobs."""
    text = (job or "").lower()
    return bool(re.search(r"\bcabinets?\b|\bdrawers?\b|\bpulls?\b|\bholes?\b", text)) and not re.search(
        r"\bdoor\s*knobs?\b|\blevers?\b|\blocksets?\b|\bpassage\b|\bprivacy\b|\binterior\s+doors?\b", text)


def stated_knob_count(job: str) -> int:
    """'Install 8 interior passage knobs' → 8. Number words count; sizes never."""
    if cabinet_knob_job(job):
        return 0            # (10:50 PM ET): cabinet knobs are the cabinet hardware line, not door knobs
    text = _SIZE_PAIR.sub(" ", (job or "").lower())
    # "4 privacy knobs and 2 passage knobs" is 6. Counts of different knob kinds add up;
    # a second count of the same kind ("8 knobs... 2 of the knobs") does not.
    kinds: dict[str, int] = {}
    for m in re.finditer(
        rf"\b{_COUNT}\s*(?:new\s+)?((?:\w+\s+){{0,2}}?)(?:door\s+)?(?:knobs?|locksets?|levers?)\b", text
    ):
        kind = re.search(r"privacy|passage|dummy|entry|keyed", m.group(2) or "")
        if kind and kind.group(0) not in kinds:
            raw = m.group(1)
            kinds[kind.group(0)] = int(raw) if raw.isdigit() else _NUMBER_WORDS[raw]
    if len(kinds) > 1:
        return sum(kinds.values())
    counted = _door_count(text, r"(?:new\s+)?(?:\w+\s+){0,2}?(?:door\s+)?(?:knobs?|locksets?|levers?)\b")
    if counted:
        return counted
    #"door knobs on 8 existing doors" / "levers for 3 doors".
    m = re.search(
        rf"\b(?:door\s+)?(?:knobs?|locksets?|levers?)\s+(?:on|for)\s+(?:the\s+)?{_COUNT}\s+"
        r"(?:(?:existing|interior|old|bedroom|closet|hall)\s+)*doors?\b",
        text,
    )
    if not m:
        return 0
    raw = m.group(1)
    return int(raw) if raw.isdigit() else _NUMBER_WORDS[raw]


# (mid of the Philly ranges). Counts for the 20A circuit, 20A breaker,
# 3-way switch, 3-way dimmer, and furring lines. A count is never invented: no count and no
# single noun is a $N HOLD (labor_slices), never qty 1.
_AMP20 = r"20\s*-?\s*(?:a|amps?)\b"
_ONE = r"(?:a|an|one|1)"
_SINGLE_POLE = re.compile(
    rf"\b{_COUNT}\s+(?:new\s+)?single[\s-]?poles?\b(?!\s+(?:breakers?|dimmers?|\d))"
)


def _count_int(raw: Optional[str]) -> int:
    raw = (raw or "").lower()
    if raw in ("a", "an"):
        return 1
    return _token_to_int(raw)


def stated_single_pole_count(job: str) -> int:
    """'2 single-pole' / '2 single-pole switches' → 2. Breakers and dimmers are not switches."""
    text = normalize_elec_text(job)
    return sum(_token_to_int(m.group(1)) for m in _SINGLE_POLE.finditer(text))


@dataclass(frozen=True)
class ThreeWayCounts:
    """3-way asks. switches bill the 3-way switch line; dimmers bill the 3-way dimmer line.

 switches_as_switches: 3-way switches the plain switch count already holds
 ("N switches (3-way)" after trade_synonyms). They move off the single-pole line.
 """

    switches: int = 0
    dimmers: int = 0
    switches_as_switches: int = 0
    switches_need_count: bool = False


_THREE = r"(?:3|three)[\s-]?way"
_CNTA = r"(\d+|an|a|" + "|".join(_NUMBER_WORDS) + r")"
_TW_DIMMER = re.compile(rf"(?:\b{_CNTA}\s+)?(?:new\s+)?\b{_THREE}\s+dimmers?\b")
_TW_PAIRS = re.compile(
    rf"\b{_CNTA}\s+(?:new\s+)?{_THREE}\s+(?:switch\s+)?pairs?\b|"
    rf"\b{_CNTA}\s+pairs?\s+of\s+(?:new\s+)?{_THREE}(?:\s+{SWITCH_WORD})?"
)
# After trade_synonyms: "2 3-way switches" reads "2 switches (3-way)".
_TW_REWRITTEN = re.compile(rf"\b{_COUNT}\s+(?:new\s+|additional\s+)?{SWITCH_WORD}\s*\(3-way\)")
# "a single 3-way switch" is one switch (Ed /), not a single-pole.
_TW_SWITCHES = re.compile(
    rf"\b{_CNTA},?\s+(?:(?:new|single)\s+)?{_THREE}\s+{SWITCH_WORD}"
)
_TW_BARE = re.compile(rf"\b{_THREE}\b(?!\s+dimmers?)")
# One named place is one 3-way (two switches): "3-way switches at the stairs".
_TW_PLACE = re.compile(r"\b(?:stairs?|stairway|staircase|stairwell|landing|hall|hallway)\b")
# "plus its other end" / "and the other end of the 3-way" is one more switch.
_TW_OTHER_END = re.compile(
    rf"\b(?:its|the|an?)?\s*other\s+end(?:\s+of\s+(?:the\s+|an?\s+)?{_THREE})?",
    re.I,
)
# "both ends of the 3-way" is two switches; consume the trailing 3-way so it is not counted twice.
_TW_BOTH_ENDS = re.compile(
    rf"\bboth\s+ends(?:\s+of\s+(?:the\s+|an?\s+)?{_THREE})?",
    re.I,
)
# "a 3-way" / "the 3-way" (no switch/dimmer/pair word) is the circuit: two switches (Ed /).
_TW_A_CIRCUIT = re.compile(
    rf"\b(?:an?|the|one|1)\s+{_THREE}\b(?!\s+(?:switch|dimmer|pair))"
)


def stated_three_way(job: str) -> ThreeWayCounts:
    """'1 3-way pair' or 'a 3-way' → 2 switches; '2 3-way switches' → 2;
 '3-way switches at stairs' → 2; 'a 3-way switch' → 1.
 A pair / 'a 3-way' is two switches (Ed /).

 A named dimmer replaces one switch at its own location, never both. That
 subtraction applies only to both-ends inferences (a pair, 'a 3-way', a
 named place). An explicit 'other end' or a counted switch list is left alone.
 """
    text = normalize_elec_text(job)
    dimmers = 0
    for m in _TW_DIMMER.finditer(text):
        dimmers += _count_int(m.group(1)) or 1
    text_nd = _TW_DIMMER.sub(" ", text)
    both_ends = 0
    for m in _TW_PAIRS.finditer(text_nd):
        both_ends += 2 * _count_int(m.group(1) or m.group(2))
    text_np = _TW_PAIRS.sub(" ", text_nd)
    rewritten = sum(_token_to_int(m.group(1)) for m in _TW_REWRITTEN.finditer(text_np))
    text_nr = _TW_REWRITTEN.sub(" ", text_np)
    raw_switches = sum(_count_int(m.group(1)) for m in _TW_SWITCHES.finditer(text_nr))
    text_ns = _TW_SWITCHES.sub(" ", text_nr)
    explicit = rewritten + raw_switches
    # "both ends" is a both-ends unit; "other end" is the complementary switch only.
    # Require an actual 3-way mention in the job (and in the same sentence, or no non-electrical
    # trade in that sentence) so spatial phrases like "patch drywall at both ends of the hall"
    # never invent 3-way switches.
    if re.search(_THREE, text):
        raw_sents = re.split(r"[.;!?\n]+", text)
        ns_sents = re.split(r"[.;!?\n]+", text_ns)
        cleaned_sents = []
        for idx, ns_s in enumerate(ns_sents):
            raw_s = raw_sents[idx] if idx < len(raw_sents) else ns_s
            if re.search(_THREE, raw_s) or re.search(r"\b(?:switch(?:es)?|dimmers?)\b", raw_s):
                for _ in _TW_BOTH_ENDS.finditer(ns_s):
                    both_ends += 2
                ns_s = _TW_BOTH_ENDS.sub(" ", ns_s)
                other = sum(1 for _ in _TW_OTHER_END.finditer(ns_s))
                ns_s = _TW_OTHER_END.sub(" ", ns_s)
                explicit += other
            cleaned_sents.append(ns_s)
        text_ns = ". ".join(cleaned_sents)
    for m in _TW_A_CIRCUIT.finditer(text_ns):
        both_ends += 2
    text_ns = _TW_A_CIRCUIT.sub(" ", text_ns)
    # A 3-way left after the counted forms are removed has no count: one named place is two
    # switches; otherwise the count is asked for.
    need = False
    for clause in re.split(r"[.;\n]+", text_ns):
        if _TW_BARE.search(clause):
            if _TW_PLACE.search(clause):
                both_ends += 2
            else:
                need = True
    # A dimmer already counted occupies one end of a both-ends unit, never an explicit switch.
    both_ends = max(0, both_ends - dimmers)
    switches = explicit + both_ends
    return ThreeWayCounts(switches=switches, dimmers=dimmers, switches_as_switches=rewritten,
                          switches_need_count=need)



_CIRCUIT_NOUN = (
    r"(?:dedicated\s+)?(?:circuits?|home[\s-]?runs?|"
    #"a 20A breaker and a new circuit" — the article before "new circuit" is part of the same ask.
    # Lab port 2026-11-18: "two 20A breakers and two new circuits" — a count there too, and the plural breaker.
    rf"breakers?\s*(?:\+|and|&|with)?\s*(?:an?\s+|{_COUNT}\s+)?(?:new\s+)?(?:circuits?|lines?))"
)


def _amp_patterns(amp: str) -> dict:
    """The new-circuit / breaker patterns for one amperage (20A, and 15A for Ed )."""
    return {
        "counted": re.compile(
            rf"\b(?P<n>{_COUNT}|a|an)\s+(?:(?:new|dedicated|additional)\s+){{0,2}}{amp}\s+{_CIRCUIT_NOUN}"
        ),
        "after": re.compile(rf"\b(?P<n>{_COUNT})\s+(?:new\s+)?(?:dedicated\s+)?circuits?\s+(?:at\s+|of\s+)?{amp}"),
        "bare": re.compile(rf"\b(?:new|add|run|install)\s+(?:(?:new|dedicated)\s+){{0,2}}{amp}\s+{_CIRCUIT_NOUN}"),
        # "install a new 20A breaker" (not a replace) is a new breaker and circuit.
        "new_breaker": re.compile(
            rf"\b(?:install|add|put\s+in)\s+(?:an?\s+|(?P<n>{_COUNT})\s+)?(?:new\s+)?{amp}\s+"
            rf"(?:single[\s-]?pole\s+)?breakers?\b(?!\s*(?:lines?|circuits?|\+|and|&))"
        ),
        "replace": re.compile(
            rf"\b(?:replace|replacing|swap|change\s+out|change)\s+(?:the\s+|an?\s+|(?P<n>{_COUNT})\s+)?"
            rf"(?:(?:old|existing|bad|tripping|standard|regular)\s+){{0,2}}{amp}\s+(?:(?:standard|regular)\s+)?"
            rf"(?:single[\s-]?pole\s+)?(?P<noun>breakers?)\b"
            rf"(?!\s*(?:\+|and|&|with)\s*(?:an?\s+|{_COUNT}\s+)?(?:new\s+)?circuit)"
        ),
    }


_AMP15 = r"15\s*-?\s*(?:a|amps?)\b"
_P20 = _amp_patterns(_AMP20)
_P15 = _amp_patterns(_AMP15)
_C20_COUNTED, _C20_AFTER, _C20_BARE = _P20["counted"], _P20["after"], _P20["bare"]
_B20_NEW, _B20_REPLACE = _P20["new_breaker"], _P20["replace"]


@dataclass(frozen=True)
class Amp20Counts:
    circuits: int = 0
    breakers: int = 0
    circuits_need_count: bool = False
    breakers_need_count: bool = False


_CIRCUIT_NEG_BEFORE = re.compile(
    r"\b(?:no|not|without|never|dont|don'?t|do\s+not|doesn'?t|won'?t|skip\w*|exclud\w*)\b(?:\s+\w+){0,3}\s*$"
)
_CIRCUIT_EXISTING_BEFORE = re.compile(
    r"\b(?:existing|old|same|current|present|original)\b(?:\s+(?:the|a|an))?\s*$|"
    r"\b(?:tie\w*\s+into|tap\w*\s+(?:into|off)|reuse|reusing|fed\s+from|feed\s+from)\s+(?:the\s+|an?\s+)?(?:existing\s+|old\s+|same\s+)?$"
)


def _circuit_negated(text: str, start: int) -> bool:
    return bool(_CIRCUIT_NEG_BEFORE.search(text[max(0, start - 32):start]))


def _circuit_existing(text: str, start: int) -> bool:
    return bool(_CIRCUIT_EXISTING_BEFORE.search(text[max(0, start - 32):start]))


def _amp_counts(text: str, pats: dict, spans: list) -> tuple[int, int, bool, bool]:
    """(new circuits, breaker swaps, circuits need a count, breakers need a count) for one amperage."""
    def taken(m) -> bool:
        return any(s <= m.start() < e or m.start() <= s < m.end() for s, e in spans)

    circuits = 0
    for m in list(pats["counted"].finditer(text)) + list(pats["after"].finditer(text)):
        if taken(m):
            continue
        if _circuit_negated(text, m.start()) or (
            _circuit_existing(text, m.start()) and not re.search(r"\b(?:new|dedicated|additional)\b", m.group(0))
        ):
            spans.append(m.span())
            continue
        circuits += _count_int(m.group("n"))
        spans.append(m.span())
    need_c = False
    for m in pats["bare"].finditer(text):
        if taken(m):
            continue
        if _circuit_negated(text, m.start()):
            spans.append(m.span())
            continue
        if re.search(r"circuits|home[\s-]?runs|lines", m.group(0)):
            need_c = True
        else:
            circuits += 1
        spans.append(m.span())
    for m in pats["new_breaker"].finditer(text):
        if taken(m):
            continue
        if _circuit_negated(text, m.start()):
            spans.append(m.span())
            continue
        circuits += _count_int(m.group("n")) or 1
        spans.append(m.span())
    breakers = 0
    need_b = False
    for m in pats["replace"].finditer(text):
        if m.group("n"):
            breakers += _count_int(m.group("n"))
        elif m.group("noun").endswith("s"):
            need_b = True
        else:
            breakers += 1
    return circuits, breakers, need_c and not circuits, need_b and not breakers


def stated_20a(job: str) -> Amp20Counts:
    """'add a new 20A circuit' → 1 circuit; 'Run 1 20-amp breaker line' → 1 circuit;
 'replace 20A breaker' → 1 breaker only. A plural with no count asks for the count.
 'two 20A breakers and two new circuits' → 2 circuits (lab port 2026-11-18)."""
    c, b, need_c, need_b = _amp_counts(normalize_elec_text(job), _P20, [])
    return Amp20Counts(circuits=c, breakers=b, circuits_need_count=need_c, breakers_need_count=need_b)


_SWAP_NO_AMPS = re.compile(
    rf"\b(?:replace|replacing|swap|change\s+out|change)\s+(?:the\s+|an?\s+|(?P<n>{_COUNT})\s+)?"
    r"(?:(?:old|existing|bad|tripping|standard|regular|single[\s-]?pole)\s+){0,3}(?P<noun>breakers?)\b"
    r"(?!\s*(?:panels?|box(?:es)?)\b)"
    rf"(?!\s*(?:\+|and|&|with)\s*(?:an?\s+|{_COUNT}\s+)?(?:new\s+)?circuit)"
)


def other_breaker_swaps(job: str) -> dict:
    """Breaker swaps that are not the card's 20A line (Test & Docs, 2026-11-19): {"amp15": n, "unstated": n}.

 "Replace a 15A breaker" → amp15 1. "Replace a standard breaker" / "Replace the breaker" (no amps) → unstated 1:
 the board asks 15A or 20A and never guesses. A plural with no count is 1 here; the HOLD asks.
 """
    text = normalize_elec_text(job)
    amp15 = 0
    for m in _P15["replace"].finditer(text):
        amp15 += _count_int(m.group("n")) if m.group("n") else 1
    unstated = 0
    for m in _SWAP_NO_AMPS.finditer(text):
        unstated += _count_int(m.group("n")) if m.group("n") else 1
    return {"amp15": amp15, "unstated": unstated}


@dataclass(frozen=True)
class NewCircuitCounts:
    """New circuits by amperage (Ed, 2026-11-18: "20 and 15 amp same price").

 amp20 / amp15: stated amperage. unstated: no amps given (priced and shopped as 20A, said in the note).
 """

    amp20: int = 0
    amp15: int = 0
    unstated: int = 0
    need_count: bool = False

    @property
    def total(self) -> int:
        return self.amp20 + self.amp15 + self.unstated


_CN_TAIL = r"(?!\s*breakers?\b)(?!\s+(?:at\s+|of\s+)?(?:15|20)\s*-?\s*(?:a|amps?)\b)"
# A 120V appliance named before the noun is still a circuit: "Add a dishwasher circuit" (ET review of 5c57dc2).
_LIGHT_APPLIANCE = r"(?:dish\s*washers?|microwaves?|(?:garbage\s+)?disposals?|washers?|dryers?|fridges?|refrigerators?|freezers?)"
# Test & Docs 2026-11-19: a room named before the noun is still a circuit ("new bedroom circuit").
_CIRCUIT_ROOM = (r"(?:bed\s*rooms?|bath\s*rooms?|kitchen|garage|office|basement|attic|living\s+room|dining\s+room|"
                 r"family\s+room|laundry(?:\s+room)?|hall(?:way)?|den|nursery|closet|porch|deck|shed|shop|workshop)")
_CN_COUNTED = re.compile(
    rf"\b(?:run|add|install|new|pull|put\s+in|need|wire)\b[^.;\n]{{0,24}}?"
    rf"\b(?P<n>{_COUNT}|a|an)\s+(?:(?:new|dedicated|additional|separate|extra)\s+){{0,2}}"
    rf"(?:(?:{_LIGHT_APPLIANCE}|{_CIRCUIT_ROOM})\s+)?(?:circuits?|home[\s-]?runs?){_CN_TAIL}"
)
_CN_BREAKER_AND = re.compile(
    rf"\b(?P<n>{_COUNT}|a|an)\s+(?:new\s+)?breakers?\s*(?:\+|and|&|with)\s*(?:an?\s+|{_COUNT}\s+)?(?:new\s+)?"
    rf"circuits?\b{_CN_TAIL}"
)
# ET review 2026-11-18: a bare singular noun with no verb or count is one circuit: "new circuit",
# "New circuit for the bedroom", "15 amp circuit", "15 amp circuit for the bedroom". It needs "new" / "dedicated"
# (or an amperage, below), so "on the same circuit" or "the kitchen circuit" are not asks.
_CN_NOUN = re.compile(
    rf"\b(?:new|dedicated|additional|separate|extra)\s+(?:dedicated\s+)?(?:{_CIRCUIT_ROOM}\s+)?"
    rf"(?P<n>circuit|home[\s-]?run)\b(?!s){_CN_TAIL}"
)
_CN_NOUN_PLURAL = re.compile(rf"\b(?:new|dedicated|additional|separate|extra)\s+(?:dedicated\s+)?circuits\b{_CN_TAIL}")
def _amp_noun(amp: str):
    """'15 amp circuit' / 'new 20A circuit' with no count or verb: one circuit of that amperage."""
    return re.compile(
        rf"(?:\b(?:new|dedicated|additional)\s+){{0,2}}(?<![\d.])\b{amp}\s+(?:dedicated\s+)?(?P<n>circuit|home[\s-]?run)\b(?!s)"
        r"(?!\s*breakers?\b)"
    )


_CN_BARE = re.compile(
    rf"\b(?:run|add|install|need)\s+(?:(?:new|dedicated|additional|separate|extra)\s+){{1,2}}"
    rf"(?:circuits|home[\s-]?runs){_CN_TAIL}"
)


# The reader's echo of a home-run ask (job_reader.canonical_job). It restates a circuit the scope already named, so
# it counts only when the rest of the text names none (ET review of 5c57dc2: "Add a dedicated circuit for the
# bedroom" billed 2 x $N).
_HOME_RUN_ECHO = re.compile(r"\bnew home-run circuit from the panel\.?", re.I)
# The circuit for one of these is its own 240V path (Ed to call the no-amps price), never the unstated $N count.
# (11:37 PM): the dryer is one of them; washer, dishwasher, disposal, microwave and fridge are not.
_HEAVY_APPLIANCE = re.compile(
    r"\b(?:ovens?|ranges?|cooktops?|dryers?|a/?c|condensers?|mini[\s-]?splits?|ev|chargers?|hot\s+tubs?|spas?|"
    r"water\s+heaters?|240|220|volts?)\b",
    re.I,
)
_PIECE_BREAK = re.compile(r"[.;\n:]|,(?!\d)|\band\b|\bplus\b|\bthen\b", re.I)


def _piece_around(text: str, start: int, end: int) -> str:
    """The circuit piece a match sits in: from the break before it to the break after it."""
    before = [m.end() for m in _PIECE_BREAK.finditer(text, 0, start)]
    after = _PIECE_BREAK.search(text, end)
    return text[(before[-1] if before else 0):(after.start() if after else len(text))]


def stated_new_circuits(job: str) -> NewCircuitCounts:
    return _new_circuits_and_heavy(job)[0]


# A circuit with its own amps (not the 15A / 20A card line) and / or 240V: "50A 240V circuit", "240V circuit",
# "40A circuit", "240V 30A circuit". No card line; the board HOLDs it for Ed with what the text states.
_BIG_CIRCUIT = re.compile(
    r"(?<![\d.])(?:(?P<amps>\d{2,3})\s*-?\s*(?:a|amps?)\b[\s,/-]*(?:(?P<v>240|220)\s*-?\s*v(?:olts?)?\b)?"
    r"|(?P<v2>240|220)\s*-?\s*v(?:olts?)?\b[\s,/-]*(?:(?P<amps2>\d{2,3})\s*-?\s*(?:a|amps?)\b)?)"
    r"\s*(?:dedicated\s+)?(?:circuits?|lines?|home[\s-]?runs?)\b"
)
_V240_ECHO = re.compile(r"\bnew 240v circuit\.?", re.I)
_CIRCUIT_LOAD = re.compile(
    r"\b(wall\s+oven|oven|range|stove|cook\s*top|dryer|washer|a/?c|condenser|mini[\s-]?split|ev\s+charger|charger|"
    r"hot\s+tub|spa|water\s+heater|dish\s*washer|microwave|disposal|fridge|refrigerator|freezer)s?\b"
)
_FOR_IT = re.compile(r"\bfor\s+(?:it|them)\b")


def _load_named(text: str, start: int, end: int):
    """The appliance this circuit is for: named in its own piece, or "for it" → the one named before it in the
 sentence."""
    piece = _piece_around(text, start, end)
    m = _CIRCUIT_LOAD.search(piece)
    if m:
        return m.group(1)
    if _FOR_IT.search(piece):
        sent_start = max(text.rfind(ch, 0, start) for ch in ".;\n") + 1
        found = _CIRCUIT_LOAD.findall(text[sent_start:start])
        if found:
            return found[-1]
    return None


def heavy_circuit_asks(job: str) -> list:
    """New circuits that are not the $N card line: [{"load", "amps", "volts", "qty"}].

 A no-amps circuit for a range / oven / cooktop / AC / EV / water heater, any circuit with stated amps other than
 15A / 20A, and any stated 240V / 220V circuit. The board HOLDs each for Ed, worded from what the text states
 (ET reviews of 5c57dc2 and 7f05ab9). Negated asks ("no 240v circuit") do not count.
 """
    text = _HOME_RUN_ECHO.sub(" ", normalize_elec_text(job))
    out: list = []
    for m in _BIG_CIRCUIT.finditer(text):
        amps = m.group("amps") or m.group("amps2")
        volts = m.group("v") or m.group("v2")
        if amps in {"15", "20"} and not volts:
            continue
        if re.search(r"\b(?:no|not|without|dont|don'?t|do\s+not)\b(?:\s+\w+){0,2}\s*$", text[max(0, m.start() - 24):m.start()]):
            continue
        n = re.search(rf"\b({_COUNT})\s+(?:(?:new|dedicated|additional)\s+){{0,2}}$", text[max(0, m.start() - 30):m.start()])
        out.append({"load": _load_named(text, m.start(), m.end()), "amps": amps, "volts": volts,
                    "qty": _count_int(n.group(1)) if n else 1})
    for qty, start, end in _new_circuits_and_heavy(job)[1]:
        norm = normalize_elec_text(job)
        out.append({"load": _load_named(norm, start, end), "amps": None, "volts": None, "qty": qty})
    # The reader's "New 240V circuit." echo (or any bare restatement) adds nothing next to a named ask.
    if any(h["load"] or h["amps"] for h in out):
        out = [h for h in out if h["load"] or h["amps"]]
    seen: list = []
    for h in out:
        if not any((h["load"], h["amps"], h["volts"]) == (k["load"], k["amps"], k["volts"]) for k in seen):
            seen.append(h)
    return seen


def range_circuit_says_electric(job: str) -> bool:
    """Test & Docs (2026-11-19): a 240V / stated-amps circuit with the range means an electric range."""
    return any((h["volts"] or h["amps"]) and h["load"] in (None, "range", "stove") for h in heavy_circuit_asks(job))


def heavy_appliance_circuits(job: str) -> int:
    return sum(int(h["qty"]) for h in heavy_circuit_asks(job))


def _new_circuits_and_heavy(job: str) -> tuple:
    text = normalize_elec_text(re.sub(r"\s*\n+\s*", "; ", job or ""))
    if _HOME_RUN_ECHO.search(text):
        bare = _HOME_RUN_ECHO.sub(" ", text)
        rest = _stated_new_circuits(bare)
        # The echo restates a circuit already named, a 240V one included ("new 240v line from the panel").
        if rest[0].total or rest[1] or re.search(r"\b(?:240|220)\s*-?\s*v", bare):
            return rest
    return _stated_new_circuits(text)


def _stated_new_circuits(job: str) -> tuple:
    """New circuits at 20A, at 15A, and with no amps given. Ed: all three price as the one circuit line.

 A fan circuit is the ceiling-fan add-on, so it does not count as an unstated circuit here; a range / oven /
 cooktop / dryer / AC / EV / water-heater / 240V circuit is its own path and does not either (read per circuit piece).
 A dishwasher / microwave / disposal / washer / fridge circuit with no amps is one circuit at the
 20A materials (ET review of 5c57dc2, Ed ). Amperage-stated forms always count. A rewire is not a count.
 """
    text = normalize_elec_text(re.sub(r"\s*\n+\s*", "; ", job or ""))
    spans: list = []
    a20, _b20, need20, _nb20 = _amp_counts(text, _P20, spans)
    a15, _b15, need15, _nb15 = _amp_counts(text, _P15, spans)

    def _free(m) -> bool:
        return not any(s <= m.start() < e or m.start() <= s < m.end() for s, e in spans)

    # A bare "15 amp circuit" / "20A circuit" (no verb, no count) is one circuit of that amperage,
    # unless negated ("no 20A circuit") or referencing an existing circuit ("on existing 20A circuit").
    for amp_re, which in ((_AMP20, "20"), (_AMP15, "15")):
        for m in _amp_noun(amp_re).finditer(text):
            if _free(m):
                spans.append(m.span())
                if _circuit_negated(text, m.start()) or (
                    _circuit_existing(text, m.start())
                    and not re.search(r"\b(?:new|dedicated|additional)\b", m.group(0))
                ):
                    continue
                if which == "20":
                    a20 += 1
                else:
                    a15 += 1
    unstated = 0
    heavy: list = []
    need_u = False
    skip = bool(re.search(r"\bre-?wire\b", text))
    has_fan_any = bool(re.search(r"\bfans?\b", text))

    def _sentence_around(start: int, end: int) -> str:
        lo = max((text.rfind(ch, 0, start) for ch in ".;!\n"), default=-1) + 1
        hi_candidates = [idx for ch in ".;!\n" if (idx := text.find(ch, end)) != -1]
        hi = min(hi_candidates) if hi_candidates else len(text)
        return text[lo:hi]

    def _match_start(m) -> int:
        try:
            pos = m.start("n")
            if pos >= 0:
                return pos
        except IndexError:
            pass
        return m.start()

    def _for_fan(m, *, bare_singular: bool = False) -> bool:
        # Only skip circuits that belong to a fan sentence (or a bare uncounted singular
        # home-run/dedicated circuit sentence with no other load on a fan job).
        mstart = _match_start(m)
        sent = _sentence_around(mstart, m.end())
        piece = _piece_around(text, mstart, m.end())
        if _CIRCUIT_LOAD.search(piece) or (
            re.search(
                rf"\b(?:{_CIRCUIT_ROOM}|island|counter|outlets?|receptacles?|switches?|lights?|cans?|subpanel)\b",
                piece,
            )
            and not re.search(r"\bfans?\b", piece)
        ):
            return False
        if re.search(r"\bfans?\b", sent):
            return True
        if has_fan_any and bare_singular and not _CIRCUIT_LOAD.search(sent):
            if re.search(r"home[\s-]?run|(?:from|to)\s+(?:the\s+)?panel", sent) or _HOME_RUN_ECHO.search(sent):
                return True
            if not re.search(
                r"\b(?:bedroom|kitchen|bath(?:room)?|garage|basement|office|living|dining|laundry|"
                r"hall(?:way)?|island|counter|outlets?|receptacles?|switches?|lights?|cans?|subpanel)\b",
                sent,
            ):
                return True
        return False

    def _negated(m) -> bool:
        # "dont need a new circuit", "no new circuit" (the whole-job appliance skip used to hide these).
        return _circuit_negated(text, m.start())

    def _heavy(m) -> bool:
        # ET review of 5c57dc2: per circuit, not per job. A dishwasher / microwave / disposal / washer / dryer
        # circuit with no amps is the $N circuit (Ed ); a range / oven / AC / EV / 240V one stays its own path.
        piece = _piece_around(text, m.start(), m.end())
        if _HEAVY_APPLIANCE.search(piece):
            return True
        # "Install new range and add a dedicated circuit for it": "it" is the range.
        load = _load_named(text, m.start(), m.end()) if _FOR_IT.search(piece) else None
        return bool(load and _HEAVY_APPLIANCE.search(load))

    if not skip:
        for pat in (_CN_BREAKER_AND, _CN_COUNTED):
            for m in pat.finditer(text):
                if any(s <= m.start("n") < e or m.start("n") <= s < m.end() for s, e in spans):
                    continue
                if _negated(m) or _for_fan(m):
                    spans.append((m.start("n"), m.end()))
                    continue
                if _heavy(m):
                    spans.append((m.start("n"), m.end()))
                    heavy.append((_count_int(m.group("n")), m.start(), m.end()))
                    continue
                unstated += _count_int(m.group("n"))
                spans.append((m.start("n"), m.end()))
        for m in _CN_NOUN.finditer(text):
            # "install a 20A breaker. new circuit" (the reader splits "and" into sentences) is the breaker's own
            # circuit: a bare noun right after a counted breaker / circuit is the same ask.
            #only after a breaker. "new bedroom circuit and a dedicated circuit for the microwave" is two.
            joined = any(0 <= m.start() - e <= 8 and "breaker" in text[_s:e]
                         and re.fullmatch(r"[\s.,;]*(?:and|with|&|\+)?[\s.,;]*(?:an?\s*)?", text[e:m.start()])
                         for _s, e in spans)
            if _free(m) and not joined:
                spans.append(m.span())
                if _negated(m) or _for_fan(m, bare_singular=True):
                    continue
                if _heavy(m):
                    heavy.append((1, m.start(), m.end()))
                else:
                    unstated += 1
        for pat in (_CN_BARE, _CN_NOUN_PLURAL):
            for m in pat.finditer(text):
                if _free(m) and not _heavy(m) and not _negated(m) and not _for_fan(m):
                    need_u = True
    total = a20 + a15 + unstated
    return (NewCircuitCounts(amp20=a20, amp15=a15, unstated=unstated,
                             need_count=(need20 or need15 or need_u) and not total), heavy)


_FUR_WORD = re.compile(r"\bfur(?:r?ing|r?ed|s)?\b|\bfurr\b")
_FUR_SF = re.compile(
    r"(\d[\d,]*(?:\.\d+)?)\s*(?:sf\b|sq\.?\s*ft\.?|sqft\b|square\s+f(?:ee|oo)t\b)"
)
_FUR_BRICK = re.compile(r"\b(?:brick|masonry|block|cinder|concrete|stone|foundation|plaster\s+on\s+brick)\b")
_FUR_OVERHEAD = re.compile(r"\b(?:ceilings?|overhead|joists?|rafters?)\b")


def _fur_surface(window: str) -> Optional[str]:
    if _FUR_BRICK.search(window):
        return "brick"
    if _FUR_OVERHEAD.search(window):
        return "ceiling"
    if re.search(r"\b(?:walls?|studs?)\b", window):
        return "walls"
    return None


def stated_furring(job: str) -> tuple[dict, bool]:
    """Furring sf by surface: {'walls': sf, 'brick': sf, 'ceiling': sf}, and whether a furring
 ask had no sf. 'fur out 200 sf of walls' → walls 200; '150 sf brick furring' → brick 150;
 'fur 120 sf ceiling' → ceiling 120. Rafter or strip counts are not an area."""
    text = (job or "").lower()
    areas: dict = {}
    need = False
    for clause in re.split(r"[.;\n]+", text):
        if not _FUR_WORD.search(clause):
            continue
        hits = list(_FUR_SF.finditer(clause))
        if not hits:
            need = True
            continue
        for i, m in enumerate(hits):
            nxt = hits[i + 1].start() if i + 1 < len(hits) else len(clause)
            prv = hits[i - 1].end() if i else 0
            surface = _fur_surface(clause[m.end():nxt]) or _fur_surface(clause[prv:m.start()]) or "walls"
            sf = float(m.group(1).replace(",", ""))
            if sf > 0:
                areas[surface] = areas.get(surface, 0.0) + sf
    return areas, need and not areas


_BASEBOARD_LF_UNIT = r"(?:lf|lin(?:ear)?\.?\s*(?:ft|feet))"
# (Nov 28 2026): "30 ft of baseboard" is 30 lf of baseboard; a foot of trim is a linear foot. Only
# where the length sits right before the word baseboard: the loose "baseboard … N" form below stays lf-only, so a
# ceiling height near the word ("Install baseboard. 8 ft ceilings.") is never read as footage.
_BASEBOARD_FT_UNIT = r"(?:lf|lin(?:ear)?\.?\s*(?:ft|feet)|ft|feet|foot)"
_BASEBOARD_LF_PATTERNS = tuple(
    re.compile(pat, re.I)
    for pat in (
        rf"(\d+(?:\.\d+)?)\s*{_BASEBOARD_FT_UNIT}\b\.?(?:\s+of)?\s+(?:(?:3[\s-]?1/4|3\.25)\s*(?:-?\s*in(?:ch)?\b\.?|\")?\s+)?"
        rf"(?:(?:new|primed|pre-?painted|mdf|pine|poplar|wood|white|colonial|finger-?joint(?:ed)?)\s+){{0,2}}baseboards?\b",
        rf"\bbaseboards?\b[^\d]{{0,32}}(\d+(?:\.\d+)?)\s*{_BASEBOARD_LF_UNIT}\b"
        rf"(?!\s+of\s+door|\s+door\s+casing|\s+casing\b|\s+(?:of\s+)?wall\b)",
        rf"(\d+(?:\.\d+)?)\s*{_BASEBOARD_LF_UNIT}\b[^\d]{{0,32}}(?:3[\s\-./]*1/?4|3\.25)\s*(?:inch\s+)?base\b",
        rf"(?:3[\s\-./]*1/?4|3\.25)\s*(?:inch\s+)?base\b[^\d]{{0,32}}(\d+(?:\.\d+)?)\s*{_BASEBOARD_LF_UNIT}\b",
    )
)


def stated_baseboard_lf(text: str) -> Optional[float]:
    """Lf tied to baseboard. Frame/wall lf and door-casing lf are not baseboard footage.

 Shared by the board (pricing_engine._baseboard_explicit_lf) and the code reader
 (job_reader.code_parse_asks), so "Frame walls around 120LF... Install baseboard"
 does not read 120 as baseboard (baseboard is the room perimeter).
 """
    text = text or ""
    for pat in _BASEBOARD_LF_PATTERNS:
        for match in pat.finditer(text):
            span = text[match.start() : match.end()]
            if re.search(r"\b(?:re)?fram(?:e|ing|ed)?\b|\bdoor\s+casing\b", span, re.I):
                continue
            return float(match.group(1))
    return None


def stated_shower_door_count(job: str) -> int:
    """'Install 2 shower doors' → 2. Number words count. No stated count → 0 (the caller bills 1)."""
    m = re.search(
        rf"\b{_COUNT}\s+(?:new\s+)?(?:glass\s+|frameless\s+|sliding\s+)*"
        r"(?:(?:shower|tub)\s+(?:enclosure\s+)?doors?|shower\s+enclosures?)\b",
        (job or "").lower(),
    )
    if not m:
        return 0
    raw = m.group(1)
    return int(raw) if raw.isdigit() else _NUMBER_WORDS[raw]
