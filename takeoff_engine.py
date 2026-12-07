"""Commodity takeoff for The Remediation Tech. Lists only. Never checkout."""

# Do not scrape Home Depot. The only exception is hd_refresh/hd_refresh.py.


from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from datetime import date
from io import BytesIO
from pathlib import Path
from typing import Optional

import trade_synonyms as _trade_synonyms
import sys

_RATE_CARDS = Path(__file__).resolve().parent
if str(_RATE_CARDS) not in sys.path:
    sys.path.insert(0, str(_RATE_CARDS))
try:
    from room_size import parse_room_ft as _shared_parse_room_ft
except ImportError:  # pragma: no cover
    _shared_parse_room_ft = None  # type: ignore
try:
    from job_counts import count_can_lights as _shared_count_cans
    from job_counts import count_doors as _shared_count_doors
    from job_counts import wall_lf_for_job as _shared_wall_lf
    from job_counts import stated_elec_counts as _shared_elec_counts
    from job_counts import GFCI_WORD as _JC_GFCI_WORD
    from job_counts import PLAIN_OUTLET_WORD as _JC_PLAIN_OUTLET_WORD
    from job_counts import normalize_elec_text as _jc_normalize_elec
except ImportError:  # pragma: no cover
    _shared_count_cans = None  # type: ignore
    _shared_count_doors = None  # type: ignore
    _shared_wall_lf = None  # type: ignore
    _shared_elec_counts = None  # type: ignore
    _JC_GFCI_WORD = r"(?:gfci|gfi)(?:s|'s|s')?"  # type: ignore
    _JC_PLAIN_OUTLET_WORD = r"(?:out\s+let|outlet|plug|receptacle)(?:s|'s|s')?"  # type: ignore
    def _jc_normalize_elec(job: str) -> str:  # type: ignore
        return (job or "").lower()
try:
    from job_counts import _NUMBER_WORDS as _JC_NUMBER_WORDS
    from job_counts import _SIZE_PAIR as _JC_SIZE_PAIR
    from job_counts import strip_size_pairs as _jc_strip_size_pairs
except ImportError:  # pragma: no cover
    _JC_NUMBER_WORDS = {"one": 1, "two": 2, "three": 3}  # type: ignore
    _JC_SIZE_PAIR = re.compile(r"\b\d+\s*[x×]\s*\d+\b")  # type: ignore
    def _jc_strip_size_pairs(text: str) -> str:  # type: ignore
        return _JC_SIZE_PAIR.sub(" ", text or "")
try:
    from job_counts import names_new_wall as _names_new_wall
except ImportError:  # pragma: no cover
    def _names_new_wall(job: str) -> bool:  # type: ignore
        return False
try:
    from job_counts import installing_prehung_doors, stated_knob_count, stated_light_fixture_count
except ImportError:  # pragma: no cover
    def stated_knob_count(job: str) -> int:  # type: ignore
        return 0

    def installing_prehung_doors(job: str) -> bool:  # type: ignore
        return True

    def stated_light_fixture_count(job: str) -> int:  # type: ignore
        return 0
try:
    from job_counts import stated_drywall_sf, stated_frame_lf, stated_lvp_sf, stated_patch_sf
    from job_counts import stated_insulation_sf
except ImportError:  # pragma: no cover
    def stated_frame_lf(job: str):  # type: ignore
        return None

    def stated_insulation_sf(job: str):  # type: ignore
        return None

    def stated_lvp_sf(job: str):  # type: ignore
        return None

    def stated_patch_sf(job: str):  # type: ignore
        return None

    def stated_drywall_sf(job: str):  # type: ignore
        return None
try:
    import paint_materials as _paint_mat
except ImportError:  # pragma: no cover
    _paint_mat = None  # type: ignore
try:
    from pricing_engine import _parse_living_sf as _pe_living_sf
    from pricing_engine import _parse_stories as _pe_stories
    from pricing_engine import _BATH_FAN_WORD_RE
    from pricing_engine import _bath_fan_plan
    from pricing_engine import _bath_fan_grille_only, _bath_fan_grille_qty
    from pricing_engine import _text_has_bath_fan
    from pricing_engine import _baseboard_explicit_lf as _pe_base_lf
    from pricing_engine import _door_casing_stated_lf as _pe_casing_lf
    from pricing_engine import _living_sf_drywall_multiplier as _pe_drywall_factor
except ImportError:  # pragma: no cover
    _pe_drywall_factor = None  # type: ignore
    _pe_base_lf = None  # type: ignore
    _pe_casing_lf = None  # type: ignore
    _pe_living_sf = None  # type: ignore
    _pe_stories = None  # type: ignore
    _BATH_FAN_WORD_RE = None  # type: ignore
    _bath_fan_plan = None  # type: ignore
    _bath_fan_grille_only = None  # type: ignore
    _bath_fan_grille_qty = None  # type: ignore
    _text_has_bath_fan = None  # type: ignore

try:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, Side
except ImportError:  # pragma: no cover
    Workbook = None  # type: ignore
    Alignment = Border = Font = Side = None  # type: ignore

BASE = Path(__file__).resolve().parent
BOOK_PATH = BASE / "sample_sku_book.json"
# No permanent takeoffs/ archive. Standalone exports (if any) go to TEST.
OUT_DIR = Path.home() / "Documents" / "TEST" / "takeoff"

ALLOWED_INTERNETS: set[str] = set()

# stays-wire 2026-10-09: wire these book rows only when the scope names them.
_WAFER_WORD_RE = re.compile(
    r"\bwafers?\b|\bcan\s*lights?\b|\bcans\b|\brecessed\b|\bpot\s*lights?\b|\bslim\s*led", re.I,
)
_THREE_WAY_RE = re.compile(r"\b(?:3|three)[-\s]?ways?\b", re.I)
_SMOKE_CO_RE = re.compile(
    r"\bsmoke\s*(?:/\s*co\s*|and\s+co\s+|&\s*co\s+)?(?:detectors?|alarms?)\b|\bsmoke\s*(?:/|and|&)\s*co\b|"
    r"\bco\s+(?:detectors?|alarms?)\b|\bcarbon\s+monoxide\b",
    re.I,
)
_PREHUNG_WORD_RE = re.compile(r"\bpre-?hung\b", re.I)
_SLAB_DOOR_RE = re.compile(r"\bdoor\s+slabs?\b|\bslab\s+doors?\b", re.I)


_TOILET_PARTS = r"supply|supplies|seat|flange|paper|flapper|fill|handle"
_TOILET_NOT_PART = rf"(?!\s*(?:{_TOILET_PARTS}|tank\s+parts))"
_NEW_TOILET_NOT_PART = rf"(?!\s*(?:{_TOILET_PARTS}))"
_TOILET_SET_RE = re.compile(
    r"\b(?:set|sets|setting|reset|resetting|install|installs|installing|replace|replacing|swap|swapping)\b"
    rf"[^.;,]{{0,30}}?\btoilets?\b{_TOILET_NOT_PART}|"
    r"\btoilets?\s+(?:set|reset|install(?:ation)?|replacement|swap)\b|"
    rf"\bnew\s+toilets?\b{_NEW_TOILET_NOT_PART}",
    re.I,
)
_TOILET_NOUN = rf"toilets?\b{_TOILET_NOT_PART}"
_COUNT_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "a": 1, "an": 1}
_GALLON_SIZE = r"\d+\s*(?:-\s*\d+\s*)?gal(?:lon)?s?\s+"
_COUNT_GAP = (
    r"(?:new\s+|builder[-\s]grade\s+|"
    r"(?:customer|owner|homeowner|client)[-\s](?:supplied|provided)\s+|"
    r"single\s+|double(?:[-\s]sink)?\s+|"
    + _GALLON_SIZE
    + r")*"
)


def _fixture_count(text: str, noun: str) -> int:
    from job_counts import count_qualified_noun

    counted = count_qualified_noun(text or "", noun, max_words=4)
    if counted:
        return max(1, counted)
    import job_reader as _jr

    led = _jr.leading_x_count(text or "", noun)
    if led:
        return int(led)
    trailed = _jr.trailing_x_count(text or "", noun)
    return int(trailed or 0)


def _toilet_excluded(job: str) -> bool:
    """: every toilet mention is under no/without/skip ("New vanity, no toilet")."""
    import job_reader as _jr

    return _jr.item_only_negated(job or "", _TOILET_NOUN)


def _toilet_set_count(job: str) -> int:
    """Toilets set / installed in the scope (owner-supplied included). 0 when none is named."""
    import approved_lines as _al_supply

    # ET review of 8032674: "the supply lines on 2 toilets" names lines, not 2 toilets to set.
    text = _al_supply.without_toilet_supply_lines(job or "")
    if _toilet_excluded(text):
        return 0
    counted = _fixture_count(text, _TOILET_NOUN)
    if counted:
        return counted
    if not _TOILET_SET_RE.search(text):
        return 0
    return 1


# (10:01 / 10:04 / 10:12 AM ET): pull the existing toilet and set it back. Two full-home card
# lines, Toilet remove and reset (labor) — on site $N / — standalone $N (Ed-set; not demo + set). Shop: a wax ring kit per
# reset, never a new toilet. Plain "new toilet" / "install toilet" stays on Toilet set.
_RESET_WORD = r"re-?set(?:s|ting)?"
_RESET_COUNT = r"(?:(?:\d+|one|two|three|four|five|six)\s+)?(?:(?:the|an?|both)\s+)?(?:(?:existing|old|same)\s+)?"
#the noun form on a list, "Toilet reset" / "toilet re-set" / "2 toilet resets". "No toilet reset",
# "toilet reset by others" and "toilet reset flange" are not it.
_TOILET_RESET_NOUN = (
    r"(?<!\bno\s)(?<!\bwithout\s)\b(?:(?:\d+|one|two|three|four|five|six|both)\s+)?(?:(?:existing|old|same)\s+)?"
    rf"toilets?\s*(?:[-–—:]\s*)?(?:(?:is|are|to|be|gets?|will)\s+)*{_RESET_WORD}\b"
    r"(?!\s+(?:(?:the|a|toilet|closet)\s+)*flanges?\b|\s+by\s+(?:others?|owner|plumber)\b)"
)
_TOILET_RESET_RE = re.compile(
    # "remove and reset toilet", "pull & reset 2 toilets", "remove and reset the existing toilet"
    rf"\b(?:remove|removing|pull|pulling|lift|lifting)\s+(?:and|&|/|n)\s+{_RESET_WORD}\s+(?:the\s+)?"
    rf"{_RESET_COUNT}toilets?\b{_TOILET_NOT_PART}|"
    # "reset existing toilet", "reset the existing toilet", "reset 2 existing toilets"; and the bare wordings (Ed GO
    # 1:08 PM ET): "reset toilet", "reset the toilet", "reset 2 toilets" are a reset too, never Toilet set.
    rf"\b{_RESET_WORD}\s+(?:the\s+|both\s+|an?\s+|(?:\d+|one|two|three|four|five|six)\s+)?"
    rf"(?:(?:existing|same|old)\s+)?toilets?\b{_TOILET_NOT_PART}|"
    # "pull the toilet and reset it", "remove existing toilet and reset"
    rf"\b(?:remove|pull|lift)\s+{_RESET_COUNT}toilets?\s+(?:and|&)\s+{_RESET_WORD}\b(?:\s+(?:it|them))?|"
    # "toilet remove and reset", "toilet pull & reset"
    rf"\btoilets?\s+(?:remove|pull)\s+(?:and|&|/|n)\s+{_RESET_WORD}\b|"
    + _TOILET_RESET_NOUN,
    re.I,
)
_TOILET_RESET_NOUN_RE = re.compile(_TOILET_RESET_NOUN, re.I)
_RESET_NUMBER = re.compile(r"\b(\d+|one|two|three|four|five|six|both)\s+(?:(?:existing|old|same)\s+)?toilets?\b", re.I)


def _reset_phrase_total(text: str) -> int:
    """Resets the phrases count. A bare "Toilet reset" beside another reset phrase is that same toilet."""
    total, bare_noun = 0, 0
    for match in _TOILET_RESET_RE.finditer(text):
        found = _RESET_NUMBER.search(match.group(0))
        if not found:
            if _TOILET_RESET_NOUN_RE.fullmatch(match.group(0)):
                bare_noun = 1
            else:
                total += 1
            continue
        word = found.group(1).lower()
        total += int(word) if word.isdigit() else (2 if word == "both" else _COUNT_WORDS.get(word, 1))
    return total or bare_noun


def _named_toilet_reset_count(job: str) -> int:
    """Resets named in the job's own words (no flange-implied reset)."""
    text = job or ""
    total = _reset_phrase_total(text)
    return total


def mask_toilet_flange(job: str) -> str:
    """ET review of 291348e: in "replace the toilet flange" the toilet only names the flange. "toilet flange(s)" reads
 as "flange(s)", so no new-toilet reader takes it for a toilet replacement."""
    return re.sub(r"(?i)\b(?:toilet|closet)\s+(flanges?)\b", r"\1", job or "")


def _toilet_reset_count(job: str) -> int:
    """: toilets pulled and reset (the existing toilet goes back). 0 when none is named."""
    text = job or ""
    if _toilet_excluded(text):
        return 0
    total = _reset_phrase_total(text)
    if not total:
        # (3:20 PM ET): flange work pulls the toilet. With no reset or new toilet named, the toilet is
        # reset for it ("Reset toilet flange" is the standalone reset plus the flange add-on).
        kind, flanges = toilet_flange_work(text)
        if kind and not _toilet_set_count(mask_toilet_flange(text)):
            total = flanges
    return total


# (3:20 PM ET, card ): toilet flange add-ons. Replacement wins when both are named (never both on
# one toilet). Slab, cast iron and subfloor work are not read here.
_FLANGE = r"(?:(?:the|a|an|both|\d+|two|three|four|five|six)\s+)?(?:(?:toilet|closet|old|broken|cracked)\s+){0,2}flanges?\b"
_FLANGE_REPLACE_RE = re.compile(
    rf"\b(?:replac(?:e|es|ed|ing)|new|swap)\s+{_FLANGE}|\bflanges?\s+(?:replacement|replaced|swap)\b|"
    rf"\bnew\s+(?:toilet\s+|closet\s+)?flanges?\b|"
    # "Replace the toilet and the flange", "Replace wax ring and flange" (ET review of 291348e)
    r"\b(?:replac(?:e|es|ed|ing)|new|swap)\b[^.;,]{0,40}?\b(?:and|&|plus)\s+(?:the\s+|a\s+|new\s+)?"
    r"(?:toilet\s+|closet\s+)?flanges?\b",
    re.I,
)
_FLANGE_REPAIR_RE = re.compile(
    rf"\b(?:re-?set(?:s|ting)?|repair(?:s|ed|ing)?|fix(?:es|ed|ing)?)\s+{_FLANGE}|\bflanges?\s+repairs?\b|"
    rf"\b(?:broken|cracked)\s+(?:toilet\s+|closet\s+)?flanges?\b",
    re.I,
)
_FLANGE_COUNT_RE = re.compile(r"\b(\d+|one|two|three|four|five|six|both)\s+(?:toilet\s+|closet\s+)?flanges?\b", re.I)


def toilet_flange_work(job: str) -> tuple[str, int]:
    """("replace" | "repair" | "", count) for the toilet flange add-on. One per toilet unless a count is named."""
    text = job or ""
    if re.search(r"\b(?:no|without|skip)\b[^.;,]{0,24}\bflanges?\b", text, re.I):
        return "", 0
    if _FLANGE_REPLACE_RE.search(text):
        kind = "replace"
    elif _FLANGE_REPAIR_RE.search(text):
        kind = "repair"
    else:
        return "", 0
    found = _FLANGE_COUNT_RE.search(text)
    if not found:
        # ET review of 291348e: one per toilet. With no flange count named, the toilets named (resets and new
        # toilets), at least one.
        resets = _named_toilet_reset_count(text)
        rest = mask_toilet_flange(mask_toilet_reset(text) if resets else text)
        return kind, max(1, resets + _toilet_set_count(rest))
    word = found.group(1).lower()
    return kind, int(word) if word.isdigit() else (2 if word == "both" else _COUNT_WORDS.get(word, 1))


_FLANGE_PART = {"repair": "plumbing-flange-repair-danco-hydroseat", "replace": "plumbing-flange-oatey-fastset-3x4"}


# ET review of d563e1c: a room word (bath, bathroom, hall bath, powder room, half bath) is where the reset is, not
# plumbing work. A bath remodel / gut is.
_OTHER_PLUMBING_OR_BATH = re.compile(
    r"\b(?:toilets?|commodes?|vanit(?:y|ies)|faucets?|sinks?|plumbing|copper|pipes?|pex|tubs?|bathtubs?|showers?|"
    r"drains?|lav(?:atory)?\s+(?:sink|faucet)s?|water\s+heaters?|disposals?|dishwashers?)\b|"
    r"\bbath(?:room)?s?\s+(?:remodel|reno|renovation|gut|demo)\w*|\bgut(?:ted|ting)?\b",
    re.I,
)


def _toilet_reset_only_plumbing(job: str) -> bool:
    """(2:11 PM ET): the only plumbing or bath work in the job is toilet resets (and their flange add-on,
 3:20 PM, which has its own part)."""
    rest = re.sub(r"(?i)\b(?:toilet\s+|closet\s+)?flanges?\b", " ", mask_toilet_reset(job))
    return bool(_toilet_reset_count(job)) and not _OTHER_PLUMBING_OR_BATH.search(rest)


def mask_toilet_reset(job: str) -> str:
    """The job with each remove-and-reset toilet phrase blanked, so the other toilet readers do not see it."""
    return _TOILET_RESET_RE.sub(" ", job or "")


def _toilet_new_set_count(job: str) -> int:
    """Toilets set / installed other than the ones reset. Same as _toilet_set_count with no reset."""
    if not _toilet_reset_count(job):
        return _toilet_set_count(job)
    return _toilet_set_count(mask_toilet_reset(job))


_TOILET_SUPPLY_NAME = "Toilet supply + angle stop"
_TOILET_SUPPLY_NOTE = (
    "Finish. Only book angle stop is the Apollo 20-pack jar (312538172, $76.31); not put on the line."
)


def _add_toilet_supply(lines: list, scope: "Scope") -> None:
    """One supply and angle stop per toilet. The customer supplies the toilet, not this line."""
    if any(line.name == _TOILET_SUPPLY_NAME for line in lines):
        return
    # (2:11 PM ET): a reset keeps only its wax ring kit; the supply and angle stop are for a new toilet.
    counted = _toilet_new_set_count(scope.raw or "")
    if counted <= 0:
        return
    _name_only(lines, max(1, counted), _TOILET_SUPPLY_NAME, _TOILET_SUPPLY_NOTE)


def _small_trim_kit_job(job: str) -> bool:
    """ET review of 8032674: the takeoff kit follows the billed kit (paint_materials.kit_usd). The small kit's parts only when
 trim is the only paint: baseboard, casing, frames or windows, and no door, wall or ceiling ("Paint 2 doors." keeps the
 room kit, as its Paint & supplies bills the $N kit)."""
    if not _paint_mat.paints_only_pieces(job):
        return False
    import rule_engine

    return not rule_engine._job_asks_door_paint(job)


def _supply_lines_only_plumbing(job: str) -> bool:
    """the only plumbing in the job is supply lines replaced on a toilet or a sink. No drain fittings, primer,
 toilet, faucet or disposal is shopped for that."""
    import approved_lines as al

    if not any(al.supply_line_counts(job)):
        return False
    # A drain or trap change keeps its drain fittings and primer (test_bare_bathroom_20261118: "Bathroom:
    # replace the sink drain" keeps PVC), so only a supply-line-only job drops them.
    rest = al._SINK_SUPPLY.sub(" ", al._TOILET_SUPPLY.sub(" ", job or ""))
    return not _OTHER_PLUMBING_OR_BATH.search(rest)


def _add_supply_lines(lines: list, catalog: dict, scope: "Scope") -> None:
    """"Supply lines can apply to toilets or sinks, just make sure it's the right sku for the proper line in
 take off." A toilet supply line is the BrassCraft toilet supply; a sink's is the BrassCraft faucet supply. A vanity's
 drains and supply lines are a 1-1/4 in P-trap and 2 faucet supply lines per vanity."""
    import approved_lines as al

    job = scope.raw or ""
    toilet, sink = al.supply_line_counts(job)
    _no_lines = al.without_toilet_supply_lines(job)
    if toilet and not _toilet_set_count(_no_lines) and not _toilet_reset_count(_no_lines):
        _add_id(lines, catalog, al.TOILET_SUPPLY_SKU, toilet, "1 per toilet supply line replaced")
    vanities = al.vanity_parts_count(job)
    # "Install Bathroom sinks should buy 1-1/4 traps, or change drain and trap."
    traps = al.lav_trap_count(job)
    if traps:
        _add_id(lines, catalog, al.LAV_TRAP_SKU, traps, "1 per bathroom sink installed, drain / trap changed, or vanity drains replaced")
    # (2:02 PM ET, then "Go" / "Overflows."): a drain and P-trap replacement buys its pop-up drain too.
    drains = al.bath_sink_drain_changes(job)
    if drains:
        _add_id(lines, catalog, al.popup_drain_sku(job), drains, "1 per sink drain and P-trap replacement")
    # 4:34 / 4:43 PM ET: a sink install (pedestal / wall-hung) buys 2 Plumbshop braided stainless supply
    # lines per sink, hot and cold. Never the BrassCraft polymer line.
    installs = al.bath_sink_installs(job)
    if installs:
        _add_id(lines, catalog, al.SINK_INSTALL_SUPPLY_SKU, 2 * installs, "2 per sink install (hot and cold)")
        # Ed GO 5:11 PM ET: silicone and putty per sink, and a pack of lags per wall-hung sink.
        _add_id(lines, catalog, al.SINK_SILICONE_SKU, installs, "1 per sink install")
        _add_id(lines, catalog, al.SINK_PUTTY_SKU, installs, "1 per sink install")
        wall_hung = al.bath_sink_install_kinds(job)[1]
        if wall_hung:
            _add_id(lines, catalog, al.WALL_HUNG_LAG_SKU, wall_hung, "1 pack per wall-hung sink")
        sink = 0  # the install includes its supply lines
    faucet = sink + 2 * vanities
    if faucet:
        _add_id(lines, catalog, al.FAUCET_SUPPLY_SKU, faucet, "sink supply lines replaced; 2 per vanity (hot and cold)")


def _toilet_wax_count(job: str) -> int:
    """Toilets that get a wax ring: each set / install, plus each remove and reset."""
    reset = _toilet_reset_count(job)
    if not reset:
        return _toilet_set_count(job)
    return _toilet_new_set_count(job) + reset


def _add_wax_rings(lines: list, catalog: dict, scope: "Scope") -> None:
    """#16: 1 wax ring kit per toilet set / install, even when the owner supplies the toilet."""
    wax_note = "1 per toilet set / install / reset" if _toilet_reset_count(scope.raw or "") else "1 per toilet set / install"
    _add_id(lines, catalog, "plumbing-wax-ring-kit", _toilet_wax_count(scope.raw or ""), wax_note)
    _add_toilet_supply(lines, scope)
    _add_supply_lines(lines, catalog, scope)
    # (3:20 PM ET): 1 flange part per flange add-on (repair: DANCO HydroSeat; replacement: Oatey 3x4).
    kind, flanges = toilet_flange_work(scope.raw or "")
    if kind:
        note = "1 per Toilet flange " + ("replacement" if kind == "replace" else "repair") + " add-on"
        _add_id(lines, catalog, _FLANGE_PART[kind], flanges, note)


def _smoke_co_count(job: str) -> int:
    m = re.search(
        r"\b(\d+)\s+(?:new\s+)?(?:(?:combo|combination|hardwired|hard-wired)\s+)*(?:smoke|co\b|carbon)",
        job or "", re.I,
    )
    return max(1, int(m.group(1))) if m else 1


def load_book(path: Path = BOOK_PATH) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    ALLOWED_INTERNETS.clear()
    for item in data.get("items") or []:
        num = str(item.get("internet") or "").strip()
        if num:
            ALLOWED_INTERNETS.add(num)
    return data


class _SampleCatalog(dict):
    """The demo ships a small sample book. A SKU the engine asks for that the sample book lacks comes back as a
 plainly labeled placeholder instead of an error, so every scope still produces a takeoff."""

    def __missing__(self, key):
        return {"id": key, "name": f"(not in the sample SKU book: {key})", "group": "sample", "hand_select": False}


def _by_id(book: dict) -> dict[str, dict]:
    return _SampleCatalog((item["id"], item) for item in book.get("items") or [])


def _ceil(n: float) -> int:
    return int(math.ceil(n - 1e-9))


def _stated_living_sf(text: str) -> Optional[float]:
    """Living area the job actually states. The 1,200 default is not a trim signal."""
    if _pe_living_sf is not None:
        parsed = _pe_living_sf(text or "")
        if parsed:
            return float(parsed)
    return None


def _caulk_trim_lf(scope: "Scope") -> float:
    """Baseboard lf plus door/window casing. Else a crude wall allowance, or 100 lf (2 tubes)."""
    base = float(scope.wall_lf or 0)
    casing = float(scope.windows or 0) * 21.0 + float(scope.doors or 0) * 34.0
    if base > 0 or casing > 0:
        return base + casing
    living = _stated_living_sf(scope.raw or "")
    # No trim size, or a small / tiny floor: 2 tubes. Not the old 4-tube floor.
    if living is None or living < 1000:
        return 100.0
    # Close-in wall allowance is living × 2 sf. At 8 ft that is living/4 of base.
    return living * 0.25


CAULK_TUBE_ID = "caulk-dap-alex-plus-10oz"  # painter's caulk: painted trim, single tubes ( #14)
SILICONE_TUBE_ID = "caulk-ge-akb-clear-10oz"  # Ed 2026-11-17: tile / wet surfaces, single tubes


def _caulk_line(trim_lf: float) -> tuple[str, int, str]:
    """Painter's caulk single tubes by trim lf, 55 lf per tube. Never a 12-pack ( #14)."""
    tubes = max(1, _ceil(float(trim_lf) / 55.0))
    return (CAULK_TUBE_ID, tubes, "Single tubes (Ed: never the 12-pack).")


def _waste(count: float, pct: float = 0.15) -> int:
    return max(1, _ceil(count * (1.0 + pct)))


@dataclass
class Line:
    qty: int
    name: str
    internet: str = ""
    last_price: str = ""
    hand_select: bool = False
    notes: str = ""
    # Set only on policy-built rows (framing nails). Other rows keep their old keys.
    sku_id: str = ""
    status: str = ""
    boxes: Optional[list] = None  # mixed-box framing nail row: per-box breakdown

    def as_row(self) -> dict:
        internet = self.internet if self.internet in ALLOWED_INTERNETS else ""
        ticket = "HAND-SELECT / SEPARATE TICKET" if self.hand_select else ""
        notes = " · ".join(p for p in (ticket, self.notes) if p)
        unit = _parse_money(self.last_price)
        ext = round(self.qty * unit, 2) if unit is not None else None
        row = {
            "qty": self.qty,
            "name": self.name,
            "internet #": internet or "(name only)",
            "last known HD price": self.last_price,
            "extended": f"${ext:.2f}" if ext is not None else "",
            "notes": notes,
        }
        if self.sku_id:
            row["sku_id"] = self.sku_id
        if self.status:
            row["status"] = self.status
        if self.boxes:
            row["boxes"] = [dict(box) for box in self.boxes]
        return row


@dataclass
class Scope:
    width: Optional[float] = None
    length: Optional[float] = None
    height: float = 8.0
    doors: int = 0
    windows: int = 0
    recs: int = 0
    cans: int = 0
    switches: int = 0
    basement: bool = False
    framing: bool = False
    drywall: bool = False
    insulation: bool = False
    electrical: bool = False
    plumbing: bool = False
    bath: bool = False
    stucco: bool = False
    masonry: bool = False
    exterior_door: bool = False
    paint: bool = False
    epoxy: bool = False
    soffit: bool = False
    baseboard: bool = False
    renovation: bool = False
    customer_supplies_toilet: bool = False
    dump_haul: bool = False
    kitchen: bool = False
    systems: bool = False
    close_in: bool = False
    open_close: bool = False
    finish: bool = False
    panel_upgrade: bool = False
    heat: bool = False
    roof_coat: bool = False
    rewire: bool = False
    repipe: bool = False
    # Deck, steps, porch, exterior framing, PT / treated lumber, or a PT sill on slab.
    # Routes framing nails to the galvanized family.
    exterior_framing: bool = False
    # Sum of the wall lengths the job states outright ("20 lf wall"). Used only when no room size is given.
    stated_wall_lf: Optional[float] = None
    raw: str = ""

    @property
    def floor_sf(self) -> float:
        if self.width and self.length:
            return self.width * self.length
        return 0.0

    @property
    def perimeter_lf(self) -> float:
        if self.width and self.length:
            return 2 * (self.width + self.length)
        return 0.0

    def _wall_plan(self) -> tuple[float, str]:
        peri = self.perimeter_lf
        if peri and (self.basement or self.renovation) and _shared_wall_lf is not None:
            return _shared_wall_lf(peri, self.raw)
        if peri and (self.basement or self.renovation):
            return peri, f"Perimeter only ({peri:.0f} lf; open / no partitions)."
        if not peri and self.stated_wall_lf:
            return self.stated_wall_lf, f"Stated wall length ({self.stated_wall_lf:g} lf)."
        return peri, ""

    @property
    def wall_lf(self) -> float:
        return self._wall_plan()[0]

    @property
    def wall_lf_note(self) -> str:
        return self._wall_plan()[1]


def _is_area_reno_job(job: str) -> bool:
    """Finished basement or large-area renovation. Matches pricing_engine._is_area_reno."""
    text = (job or "").lower()
    if re.search(
        r"\b(finish|finished|finishing)\b.{0,40}\bbasement\b|"
        r"\bbasement\b.{0,40}\b(finish|finished|living area)\b|"
        r"finished basement|finish basement",
        text,
    ):
        return True
    if re.search(r"\b(epoxy|lvp|lvt|hardwood|tile)\s+floor\b", text) and not re.search(
        r"renovat|remodel|rehab|gut|whole floor|entire floor|full floor", text
    ):
        return False
    if re.search(r"\b(whole|entire|full|complete)\s+floor\b", text):
        return True
    if re.search(r"\b(first|1st|second|2nd|third|3rd|main|ground)\s+floor\b", text) and re.search(
        r"renovat|remodel|rehab|gut|finish", text
    ):
        return True
    if re.search(r"\bfloor\s+(renovat|remodel|rehab)", text):
        return True
    whole_house_text = re.sub(
        r"\b(?:whole(?:[ -])?house|entire\s+house|full\s+house|whole(?:[ -])?home)\s+"
        r"(?:rewir\w*|re-?pip\w*|electric(?:al)?|plumbing)\b",
        " ",
        text,
    )
    if re.search(r"\bwhole(?:[ -])?house\b|\bentire house\b|\bfull house\b|\bwhole(?:[ -])?home\b", whole_house_text):
        return True
    if re.search(r"renovat|remodel|rehab", text):
        dim = re.search(r"(\d+(?:\.\d+)?)\s*[x×]\s*(\d+(?:\.\d+)?)", text)
        if dim:
            width = float(dim.group(1))
            length = float(dim.group(2))
            if _unmarked_pair_is_floor(width, length) and width * length >= 400:
                return True
        sf = re.search(r"(\d{3,5})\s*(?:sf|sq\.?\s*ft)\b", text)
        if sf and float(sf.group(1)) >= 400:
            return True
    return False


def _customer_supplies_toilet(job: str) -> bool:
    text = (job or "").lower()
    # 2026-11-18: the owner / homeowner / client supplying it counts the same as the customer.
    who = r"(?:customer|owner|homeowner|client)(?:['’]s)?"
    if re.search(
        rf"{who}[-\s]?(?:suppl(?:y|ies|ied)|provid(?:es|ed)|bought|furnish(?:es|ed)).{{0,40}}\btoilets?\b|"
        rf"\btoilets?.{{0,40}}{who}[-\s]?(?:suppl|provid|bought|furnish)",
        text,
    ):
        return True
    if re.search(rf"labor[\s-]?only.{{0,80}}{who}[-\s]?suppl", text) and re.search(r"\btoilets?\b", text):
        return True
    return False


_BAN_ITEM = (
    r"(?:the\s+)?(?:kitchens?|bath(?:room)?s?|flooring|floors?|paint(?:ing)?|drywall|sheetrock|cabinets?|tile|"
    r"framing|trim)\b(?:\s+work\b)?"
)
_BAN_LIST_RE = re.compile(
    rf"\b(?:no|not\s+doing|not\s+touching|without|skip(?:ping)?|minus|excluding)\s+{_BAN_ITEM}"
    rf"(?:\s*(?:,|/|\s)\s*(?:(?:or|and)\s+)?{_BAN_ITEM})*",
    re.I,
)


def shop_strip_no_lists(text: str) -> str:
    """Drop "no / not doing / without..." lists: they name what is NOT in the job (smoke 2026-11-17).

 "no kitchen or bath, no flooring, no paint", "not doing kitchen bath floors or paint" and
 "no kitchen/bath/floors/paint" all come out, then the board's own ban-list reader
 (scope_flags.strip_negated_finish_phrases) runs for its other wordings ("owner is painting after").
 """
    out = _BAN_LIST_RE.sub(" ", text or "")
    try:
        from scope_flags import strip_negated_finish_phrases

        return strip_negated_finish_phrases(out)
    except Exception:  # pragma: no cover
        return out


def _is_systems_job(job: str) -> bool:
    """Systems / rough MEP only: MEP + cleanout/roof coat, not finish remodel."""
    phase = _explicit_phase(job)
    if phase == "systems":
        return True
    if phase in {"close_in", "finish"}:
        return False
    text = (job or "").lower()
    if re.search(r"\bphase\s*1\b|\bsystems?\s*only\b|\bmep\b", text):
        return True
    systems_cues = bool(re.search(
        r"\brewire\b|\bre-?wire\b|\bre-?pipe\b|\brepipe\b|"
        r"\b200\s*a\b|\b200a\b|\bpanel\s*upgrade\b|\bservice\s*(?:upgrade|entrance)\b|"
        r"\bboiler\b|\bwater\s*heaters?\b|\bsilver\s*coat\b|\baluminum\s*coat\b|"
        r"\broof\s*(?:coat|coating)\b",
        text,
    ))
    # Smoke 2026-11-17: "no kitchen or bath, no flooring, no paint" names what is NOT in the job. A "no..."
    # list is not a finish cue (the board's own ban-list reader, scope_flags.strip_negated_finish_phrases).
    finish_text = shop_strip_no_lists(text)
    finish_cues = bool(re.search(
        r"\bkitchen\s+remodel\b|\bbath(?:room)?\s+remodel\b|\bfinish(?:ed)?\s+basement\b|"
        r"\bcabinets?\b|\bflooring\b|\bdrywall\b|\bfram(?:e|ing)\b|\bstuds?\b",
        finish_text,
    ))
    if systems_cues and not finish_cues:
        return True
    if systems_cues and re.search(r"\bphase\s*1\b|\bcleanout\b", text) and not re.search(
        r"\bfram(?:e|ing)\b|\bdrywall\b|\bcabinets?\b", text
    ):
        return True
    return False



def _sf_open_then_close() -> str:
    import scope_flags as _sf
    return _sf.OPEN_THEN_CLOSE


def _is_open_and_close_job(job: str) -> bool:
    """Patch/cover after MEP — not a gut, not full-house Close-in hang.

 Requires real patch / open-and-close language. "Not a gut" alone is not enough
 (systems jobs say that too).
 """
    text = (job or "").lower()
    has_patch_lang = bool(re.search(
        r"open[\s-]?and[\s-]?close|open[\s/]+patch[\s/]+close|"
        + _sf_open_then_close() + r"|"
        r"patch\s+after\s+(?:systems|mep|rough)|"
        r"cover(?:ing)?\s*/\s*conceal|conceal\s+rough|"
        r"fish\s+and\s+patch|selective\s+(?:drywall\s+)?patch|"
        r"patch\s+rock\s+where\s+opened|"
        r"patch\s+only|"
        r"no\s+full[\s-]?house\s+(?:insulation|drywall|hang)",
        text,
    ))
    if not has_patch_lang:
        return False
    # Positive full-hang ask beats open-and-close (not "no full-house insulation")
    if re.search(
        r"(?<!no\s)(?<!not\s)(?<!without\s)full[\s-]?house\s+(?:insulation|drywall|hang)|"
        r"full\s+close[\s-]?in\s+hang",
        text,
    ) and not re.search(
        r"no\s+full[\s-]?house|not\s+a\s+gut|open[\s-]?and[\s-]?close|patch\s+only",
        text,
    ):
        return False
    return True



def _explicit_phase(job: str) -> str | None:
    """Return systems|close_in|finish|open_close from shape words only. No Phase 1/2/3 mapping."""
    text = scope_close_in_wording(job or "").lower()  
    # Open-and-close / patch-after-MEP first when patch language is present
    if _is_open_and_close_job(job):
        return "open_close"
    # Shape words only — bare "Phase 1/2/3" is ignored on purpose
    if re.search(r"\bclose[\s-]?in\b", text) and not re.search(r"open[\s-]?and[\s-]?close", text):
        return "close_in"
    if re.search(
        r"\btrim[\s-]?out\b|"
        r"\bfinish(?:ing)?\s*/\s*trim|"
        r"\bfinish(?:ing)?\s+(?:electric|electrical|plumb|paint|trim)\b|"
        r"\bfinish\s+only\b",
        text,
    ):
        return "finish"
    # A closet / storage / shelving system is a fixture, not the systems (MEP) phase (2026-11-12).
    # Only when no LVP or build/finish trade is asked does a bare closet/organizer system keep
    # the systems-phase skip (no consumable rows, review 2026-11-12).
    if re.search(
        r"\b(?:closet|storage|shelving|shelf|organi[sz]er|organi[sz]ation|garage\s+storage)\s+systems?\b",
        text,
    ) and not re.search(
        r"\b(?:lvp|lvt|luxury\s+vinyl|vinyl\s+planks?|nu[\s-]?core|"
        r"fram(?:e|ing)|drywall|sheetrock|insulat\w*|paint\w*|tile|cabinets?|baseboard|"
        r"flooring|carpet|hardwood|doors?|windows?|vanit(?:y|ies)|toilets?|showers?|tubs?)\b",
        text,
    ):
        return "systems"
    if re.search(
        r"\brough[\s-]?in\b|"
        r"\bsystems?\s*(?:/\s*(?:mep|rough)|only|phase)\b|"
        r"\bsystems\s*[:\-–—]|"
        r"(?:^|[\n.;])\s*(?:phase\s*1\s+|full\s+home\s+)?systems\b|"
        r"\bmep\s+only\b|"
        r"\brough\s+mep\b",
        text,
    ):
        return "systems"
    return None



def _is_close_in_job(job: str) -> bool:
    """Full close-in: insulation, drywall, doors/windows, floors, tile, cabinets.

 "install trim" or "install baseboard" by itself is trim carpentry. Those
 words are the full package only when the job also names other close-in work.

 A vanity is a set fixture, not close-in work: "Install vanity" must not open the
 whole-house hang (151 sheets + mud/tape/screws + KILZ). "Install new vanity" never
 matched only because "new" sat between the words (Shop leftover, 2026-11-09).

 "Install doors" and "Install cabinets" follow the same rule as install trim/baseboard:
 by themselves they are a door or cabinet job, not the whole-house hang (151 sheets +
 3x KILZ, plus 6 prehung doors for doors). They are full close-in only when the job
 also names wall work (insulation, drywall, sheetrock, hang and tape, cement board).
 Doors, cabinets, trim, and baseboard do not count as that wall work for each other.
 "Install new doors/cabinets" never matched only because "new" sat between the words
 (Shop leftover, 2026-11-09).

 (2026-11-10): "Tile a bathroom floor and walls. Install cement board backer." is a tile
 job. Cement board / Hardie backer alone no longer opens the whole-house hang (151 sheets +
 Mold Tough + mud/tape/screws + 3x KILZ); it needs insulation, drywall, or sheetrock named too.
 """
    job = scope_close_in_wording(job)  #: "close in" names the house or rooms
    phase = _explicit_phase(job)
    if phase == "close_in":
        return True
    if phase in {"systems", "finish"}:
        return False
    text = (job or "").lower()
    if re.search(
        r"\bclose[\s-]?in\b|"
        r"\binsulat(?:e|ion)\b.*\b(?:drywall|sheet\s*rock)\b|\b(?:drywall|sheet\s*rock)\b.*\binsulat|"
        r"\bhang(?:ing)?\s+(?:and\s+)?(?:tape|mud|finish)\b|"
        r"\btape\s+and\s+mud\b",
        text,
    ):
        return True
    #cement board / Hardie backer is tile prep. By itself (or with tile) it is not the
    # whole-house hang; it is close-in only when the job also names wall work.
    if re.search(r"\bcement\s*board\b|\bhardie\s*backer\b", text):
        return bool(re.search(r"\binsulat|\bdrywall\b|\bsheet\s*rock\b", text))
    if not re.search(r"\binstall(?:ing)?\s+(?:trim|baseboard|doors?|cabinets?)\b", text):
        return False
    return bool(re.search(
        r"\binsulat|\bdrywall\b|\bsheet\s*rock\b|"
        r"\bhang(?:ing)?\s+(?:and\s+)?(?:tape|mud|finish)\b|"
        r"\bclose[\s-]?in\b|\bcement\s*board\b|\bhardie",
        text,
    ))


def _narrow_paint_takeoff(job: str) -> bool:
    """Paint or spackle only. A named finish device, faucet, or trim-out stays on the finish pack."""
    if _paint_mat is None or not _paint_mat.is_paint_only_job(job):
        return False
    if re.search(
        r"\btrim[\s-]?out\b|"
        r"\bfinish(?:ing)?\s+(?:electric|electrical|plumb|paint|trim)\b|"
        r"\bfinish\s+only\b|"
        r"\bdevices?\b|\binstall\s+devices\b|"
        r"\boutlets?\b|\breceptacles?\b|\bswitches?\b|"
        r"\brecessed\b|\bwafers?\b|"
        r"\bfaucets?\b|\btoilets?\b|\bregisters?\b|\bthermostats?\b|\bknobs?\b",
        job or "",
        re.I,
    ):
        return False
    return True


def _is_existing_gfci_replace_only(scope: Scope) -> bool:
    """Replace/swap of an existing GFCI with no other trade. Shop is device + nuts only."""
    if any((
        scope.kitchen, scope.paint, scope.drywall, scope.insulation, scope.framing,
        scope.plumbing, scope.bath, scope.doors, scope.exterior_door,
        scope.systems, scope.open_close, scope.close_in, scope.finish,
        scope.baseboard,
    )):
        return False
    try:
        from pricing_engine import replaced_existing_gfci_count
        replaced = replaced_existing_gfci_count(scope.raw or "")
    except Exception:
        return False
    if not replaced:
        return False
    _counts, (rec, gfci, sw, cans) = _ours_elec_from_job(scope.raw or "")
    return gfci <= replaced and not rec and not sw and not cans


def _is_narrow_trim_scope(scope: Scope) -> bool:
    """Install trim or baseboard with no other trade. The jobsite bag tail is not that work."""
    if scope.systems or scope.open_close or scope.close_in or scope.finish:
        return False
    if any((
        scope.paint, scope.drywall, scope.insulation, scope.framing,
        scope.electrical, scope.plumbing, scope.kitchen, scope.bath,
        scope.doors, scope.exterior_door,
    )):
        return False
    return bool(re.search(r"\binstall(?:ing)?\s+(?:trim|baseboard)\b", scope.raw or "", re.I))


def _is_finish_job(job: str) -> bool:
    """Finish / trim-out: paint, devices, finish plumbing, registers, hardware, punch."""
    phase = _explicit_phase(job)
    if phase == "finish":
        return True
    if phase in {"systems", "close_in"}:
        return False
    text = (job or "").lower()
    return bool(re.search(
        r"\btrim[\s-]?out\b|\bpunch\s*list\b|"
        r"\bfinish(?:ing)?\s+(?:electric|electrical|plumb|paint)\b|"
        r"\bpaint\s+(?:interior|whole|walls)\b|"
        r"\bdevices?\s+and\s+covers\b|\binstall\s+devices\b|"
        r"\bregisters?\b.*\bthermostat\b|\bthermostat\b.*\bregisters?\b",
        text,
    ))


# Fixture words keep today's DWV/toilet kit. Fan-only bath wording does not.
_BATH_KIT_FIXTURE_RE = re.compile(
    r"\b(?:toilets?|vanit(?:y|ies)|sinks?|faucets?|showers?|shower-?heads?|"
    r"(?:bath)?tubs?|surrounds?|valves?|drain(?:s|ed|ing)?|traps?|"
    r"(?:re-?)?til(?:e|es|ed|ing)|remodel(?:s|ed|led|ing|ling)?|"
    r"gut(?:s|ted|ting)?)\b",
    re.I,
)
_BATH_FAN_LOC_RE = re.compile(
    r"\b(?:in|to|for|at|over|above|inside|of)\s+"
    r"(?:the\s+|a\s+|each\s+|both\s+|every\s+)?"
    r"(?:[a-z0-9'-]+\s+){0,2}?"
    r"bath(?:room)?s?\b",
    re.I,
)
_BATH_WALL_CAP_RE = re.compile(
    r"\b(?:wall\s+cap|wall\s+vent|wall\s+jack|side\s+wall|exterior\s+wall|outside\s+wall)\b"
    r"|\b(?:out|through|thru)\s+(?:the\s+)?(?:(?:side|exterior|outside)\s+)?wall\b",
    re.I,
)
_BATH_ROOF_WORD_RE = re.compile(r"\broof\b", re.I)
_BATH_DUCT_LEN_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(?:ft|feet|foot)\b(?:\W+\w+){0,6}\W*(?:ducts?|flex|runs?)"
    r"|(?:ducts?|flex|runs?)\W+(?:\w+\W+){0,6}?(\d+(?:\.\d+)?)\s*(?:ft|feet|foot)\b",
    re.I,
)
_BATH_FAN_NAME = (
    "SKU needed — Bath exhaust fan, mid-grade 80–110 CFM, 4 in duct, with housing"
)
_BATH_DUCT_NAME = "SKU needed — 4 in insulated flexible duct, 12 ft roll"
_BATH_ROOF_CAP_NAME = "SKU needed — 4 in roof vent cap with damper (flat roof)"
_BATH_WALL_CAP_NAME = "SKU needed — 4 in exterior wall vent cap with damper"
_BATH_FOIL_NAME = "SKU needed — Foil HVAC duct tape (UL 181)"
_BATH_PLATE_NAME = "SKU needed — 1-gang toggle wall plate, white"
_BATH_COMBO_NAME = "SKU needed — Bath exhaust fan/light combo unit, mid-grade"
_BATH_FAN_ID = "hvac-bath-fan-80-110cfm"
_BATH_DUCT_ID = "hvac-flex-duct-4in-insulated"
_BATH_ROOF_CAP_ID = "hvac-roof-cap-4in"
_BATH_WALL_CAP_ID = "hvac-wall-cap-4in"
_BATH_FOIL_ID = "hvac-foil-tape-ul181"
_BATH_PLATE_ID = "electric-plate-1g-toggle-white"
_BATH_COMBO_ID = "hvac-bath-fan-light-combo"
# grille-only scope. Default universal Broan-NuTone grille (fan model not named).
_BATH_GRILLE_ID = "hvac-bath-fan-grille-fg701"
_BATH_GRILLE_NAME = "SKU needed — Bath exhaust fan grille / cover (match fan brand)"
_BATH_DUCT_NOTE = "Length: 12 ft roll per fan; confirm run on site."
_BATH_CAP_BOTH_NOTE = "Roof and wall both named; confirm cap."


def _bath_kit_text(job: str) -> str:
    """Plumbing/bath flag text. Every other parser keeps the original sentence."""
    if (
        _bath_fan_grille_only is not None
        and _bath_fan_grille_only(job or "")
        and not _BATH_KIT_FIXTURE_RE.search((job or "").lower())
    ):
        # A grille swap alone is not a bath kit, even when it says "bathroom".
        return re.sub(r"\bbath(?:room)?s?\b|\bgrilles?\b|\bgrills?\b", " ", job or "", flags=re.I)
    if _text_has_bath_fan is None or not _text_has_bath_fan(job or ""):
        return job
    low = (job or "").lower()
    if _BATH_KIT_FIXTURE_RE.search(low):
        return job
    stripped = low
    if _BATH_FAN_WORD_RE is not None:
        stripped = _BATH_FAN_WORD_RE.sub(" ", stripped)
    return _BATH_FAN_LOC_RE.sub(" ", stripped)


def _bath_duct_note(text: str) -> str:
    match = _BATH_DUCT_LEN_RE.search(text or "")
    if not match:
        return _BATH_DUCT_NOTE
    stated = match.group(1) or match.group(2)
    return f"Length: 12 ft roll per fan; scope states {stated} ft; confirm run on site."


def _bath_cap_name_and_note(text: str) -> tuple[str, str, str]:
    wall = bool(_BATH_WALL_CAP_RE.search(text or ""))
    roof = bool(_BATH_ROOF_WORD_RE.search(text or ""))
    if wall and roof:
        return _BATH_ROOF_CAP_NAME, _BATH_CAP_BOTH_NOTE, _BATH_ROOF_CAP_ID
    if wall:
        return _BATH_WALL_CAP_NAME, "", _BATH_WALL_CAP_ID
    return _BATH_ROOF_CAP_NAME, "", _BATH_ROOF_CAP_ID


def _bath_plan_qty(qty: Optional[float]) -> int:
    if qty is None:
        return 0
    try:
        n = int(qty)
    except (TypeError, ValueError):
        return 0
    return n if n > 0 else 0


def _door_inch_pair(width: float, length: float) -> bool:
    """30x80 is a door slab, not a room."""
    short, long = sorted((float(width), float(length)))
    return long in (80.0, 84.0) and 18.0 <= short <= 36.0


def _unmarked_pair_is_floor(width: float, length: float) -> bool:
    """Feet, both sides at least 8, and not a door size or an unmarked pair over 40."""
    if _door_inch_pair(width, length):
        return False
    if max(width, length) > 40:
        return False
    return width >= 8 and length >= 8


_WALL_ADJ = (
    r"(?:(?:a|an|the|new|interior|exterior|inside|outside|outdoors?|outer|partition|stud|framed|2x4|2x6|knee|pony|hip|"
    r"straight|non[- ]?load[- ]?bearing|load[- ]?bearing)\s+){0,4}"
)
_LF_UNIT = r"(?:lf|l\.f\.|lin\.?\s*f(?:ee)?t|linear\s+f(?:ee|oo)t)"
_FT_UNIT = r"(?:ft\.?|feet|foot|'|’)"
_STATED_WALL_RES = (
    # "20 lf wall", "20 lf of interior wall", "20 linear feet of walls"
    re.compile(r"\b(\d+(?:\.\d+)?)\s*-?\s*" + _LF_UNIT + r"\s+(?:long\s+)?(?:of\s+)?" + _WALL_ADJ + r"walls?\b"),
    # "20 ft interior wall", "20-foot wall", "20' wall" (singular only; never "high" / "tall")
    re.compile(r"\b(\d+(?:\.\d+)?)\s*-?\s*" + _FT_UNIT + r"\s*(?:long\s+)?(?:of\s+)?" + _WALL_ADJ + r"wall\b"),
    # "wall 20 lf long", "wall that is 20 ft long", "wall, 20 lf"
    re.compile(r"\bwall\s*(?:that\s+is\s+|is\s+|,\s*)?(\d+(?:\.\d+)?)\s*-?\s*" + _LF_UNIT + r"(?!\s*(?:high|tall))"),
    re.compile(r"\bwall\s*(?:that\s+is\s+|is\s+|,\s*)?(\d+(?:\.\d+)?)\s*-?\s*" + _FT_UNIT + r"\s*long\b"),
)


def new_wall_length_held(job: str) -> bool:
    """ET narrow round of bf620b65 (Nov 30 2026): the job names a new wall or a reframe (job_counts.names_new_wall) and
 the shared reader (job_counts.stated_frame_lf) states no length. The board shows "HOLD — framing: how many lf of new
 wall?", so the Shop buys no studs, plates or ready nails for it: the framing row and the nails HOLD too."""
    return bool(_names_new_wall(job) and not stated_frame_lf(job))


def _room_walls_held(scope) -> bool:
    """ (ET round on 91e1781): "Build a 10 x 12 room with new walls." HOLDs the new-wall length on the board. A room
 size is not a wall length, so the Shop frames nothing and counts no nails from the room perimeter: it holds with the
 board, as "Build a 10 ft x 12 ft room with new walls." already does. A job that names framing by the word keeps its
 wall plan."""
    raw = getattr(scope, "raw", "") or ""
    return bool(new_wall_length_held(raw) and not _FRAMING_NAMED.search(raw))


def _stated_wall_lf(job: str) -> Optional[float]:
    """Total of the wall lengths the job states outright. No height, no area.

 Each stated run counts once. Two patterns that hit the same number in the
 text are one run (deduped by the number's position, not its value), so
 "20 lf interior wall and a 20 lf exterior wall" is 40 lf.
 """
    runs: dict[tuple[int, int], float] = {}
    for pattern in _STATED_WALL_RES:
        for match in pattern.finditer(job or ""):
            value = float(match.group(1))
            if 0 < value <= 1000 and math.isfinite(value):
                runs[match.span(1)] = value
    total = sum(runs.values())
    return total if runs and total <= 1000 else None


#words that name a basement trade. A job that names any of these, and does not ask for the
# whole basement build (finish / remodel / build-out / close-in / gut), gets only what it names.
_BASEMENT_TRADE_WORDS = re.compile(
    r"\blvp\b|luxury\s+vinyl|\bfloor(?:ing|s)?\b|\bcarpet|\bhardwood|\btile\b|"
    r"\bpaint|\bprim(?:e|er|ing)\b|\bkilz\b|\binsulat|\bbatts?\b|"
    r"\bdrop\s+ceiling|\bsuspended\s+ceiling|\bbaseboards?\b|\bdoors?\b|"
    r"\bdrywall\b|\bsheetrock\b|\bfram(?:e|ing|ed)\b|\bstuds?\b|"
    r"\boutlets?\b|\breceptacles?\b|\brecessed\b|\bcans?\b|\bswitch|\blights?\b|"
    r"\bcircuits?\b|\belectric|\brewire\b|\bplumb|\btoilets?\b|\bsinks?\b|\bfaucets?\b|"
    r"\bshower|\bvanit|\bepoxy\b|\bsoffit"
)
_BASEMENT_WHOLE_BUILD = re.compile(
    r"finish(?:ed|ing)?\s+(?:the\s+|a\s+|out\s+(?:the\s+)?)?basement|"
    r"basement\s+(?:finish|remodel|build[\s-]?out|renovat|reno\b|conversion)|"
    r"close[\s-]?in|open[\s-]?and[\s-]?close|\bgut\b|rough[\s-]?build|full\s+build"
)


def _basement_names_trades_only(job: str) -> bool:
    """Basement job that names its trades and no whole-basement build."""
    text = (job or "").lower()
    if _BASEMENT_WHOLE_BUILD.search(text):
        return False
    return bool(_BASEMENT_TRADE_WORDS.search(text))


_BATH_FIXTURE_OR_REMODEL = re.compile(
    r"\btoilets?\b|\bcommodes?\b|\bvanit|\btubs?\b|\bshowers?\b|\bfaucets?\b|\bsinks?\b|\blav\b|"
    r"\bremodel|\breno\b|\brenovat|\bgut\b|\brebuild|\bfixtures?\b|\bfans?\b|\bexhaust\b|"
    r"\bdrains?\b|\bplumb|\bgrab\b|\bmedicine\b|\bmirror|\btowel|\bbidet|\bwax\b|\bdwv\b|\bvent\b|"
    r"\bwhole\b|\bfull\b",
    re.I,
)
_BATH_LOCATION_TASK = re.compile(r"\btil(?:e|es|ed|ing)\b|\bpex\b|\bre-?pipe\b|\brepipe\b|\bfloor(?:s|ing)?\b|\blvp\b", re.I)


_BATH_REMODEL_RE = re.compile(r"\bremodel\w*|\breno\b|\brenovat\w*|\bgut\b|\brebuild\w*|\brehab\w*|\b(?:whole|full)\s+bath", re.I)
_BATH_PLUMBING_RE = re.compile(
    r"\btoilets?\b|\bcommodes?\b|\bplumb\w*|\bpvc\b|\bdrains?\b|\bdwv\b|\bp-?traps?\b|\bwax\s+rings?\b|"
    # The verb acts on the fixture: up to 3 words between ("replace the bathroom vanity"), not a sentence away
    # ("move the bath fan to over the shower" is a fan job).
    r"\b(?:install\w*|replac\w*|new|set|swap\w*|r\s*&\s*r|put\s+in|hook\s*up|move|relocat\w*)\s+"
    r"(?:[a-z0-9'’-]+\s+){0,3}?(?:sinks?|vanit(?:y|ies)|tubs?|bathtubs?|showers?|lav(?:atory|atories)?|bidets?)\b",
    re.I,
)


def bath_plumbing_named(job: str) -> bool:
    """toilet and PVC rows only when the scope names plumbing work or a bath remodel.

 A toilet, a drain / PVC / DWV / trap, or installing / replacing a sink, vanity, tub or shower counts; so does a
 remodel / gut / reno / full bath. "Paint the bathroom", "Caulk the tub" and "Tile the bathroom floor" do not.
 """
    text = job or ""
    return bool(_BATH_REMODEL_RE.search(text) or _BATH_PLUMBING_RE.search(text))


def _bath_is_location_only(job: str) -> bool:
    """The bath word names where a tile / floor / PEX task goes, with no fixture or remodel ask."""
    text = job or ""
    return bool(_BATH_LOCATION_TASK.search(text)) and not _BATH_FIXTURE_OR_REMODEL.search(text)


def parse_scope(text: str) -> Scope:
    #..47: same trade words the quote reads (job_reader.normalize_job).
    text = scope_close_in_wording(_trade_synonyms.canonical_trade_words(text or ""))  
    job = (text or "").lower()
    scope = Scope(raw=text or "")
    scope.stated_wall_lf = _stated_wall_lf(job)
    if new_wall_length_held(text or ""):
        # ET narrow round of bf620b65: the board HOLDs a named new wall's length ("Build a new 8 ft tall wall.", "Wall off
        # the furnace room."), so no other length reader buys studs, plates or ready nails beside that HOLD.
        scope.stated_wall_lf = None
    parsed = None
    if _shared_parse_room_ft is not None:
        parsed = _shared_parse_room_ft(text or "", min_ft=8.0)
    if parsed:
        scope.width, scope.length = parsed
    else:
        inch = re.search(
            r'(\d+(?:\.\d+)?)\s*(?:["”″]|in(?:ch(?:es)?)?)\s*[x×]\s*(\d+(?:\.\d+)?)'
            r'\s*(?:["”″]|in(?:ch(?:es)?)?)?',
            scope.raw or "",
            re.I,
        )
        if inch and re.match(r"(?i)\s*(?:[a-z]+\s+)?(?:tiles?|subway|mosaic|pavers?|backsplash)\b", (scope.raw or "")[inch.end():inch.end() + 30]):
            inch = None  # '12"x24" tile' is the tile's size 
        if inch:
            width = float(inch.group(1)) / 12.0
            length = float(inch.group(2)) / 12.0
            if width >= 8 and length >= 8:
                scope.width = width
                scope.length = length
        else:
            dim = re.search(
                r"(\d+(?:\.\d+)?)\s*['’′]?\s*[x×]\s*(\d+(?:\.\d+)?)\s*['’′]?",
                job,
            )
            from room_size import size_names_a_product as _product_size
            if dim and _product_size(dim.group(1), dim.group(2), job[dim.end():dim.end() + 30]):
                dim = None  # a product's size, never the room (9:47 PM, answer 7)
            if dim:
                width = float(dim.group(1))
                length = float(dim.group(2))
                if width >= 80 and length >= 80:
                    width, length = width / 12.0, length / 12.0
                # Skip lumber/sheet sizes (2x4, 2x6, 4x8) and door slabs (30x80).
                if _unmarked_pair_is_floor(width, length):
                    scope.width = width
                    scope.length = length
    def _count(pattern: str, default: int = 0) -> int:
        match = re.search(pattern, job)
        if match:
            return int(match.group(1))
        return default
    if _shared_count_doors is not None:
        scope.doors = _shared_count_doors(job)
    elif re.search(r"\bdoor\s+slabs?\b|\bslab\s+doors?\b", job):
        scope.doors = 0
    else:
        scope.doors = _count(r"(\d+)\s*(?:pre[\s-]?hung)(?:\s+interior)?\s+doors") or _count(
            r"(\d+)\s+interior doors"
        ) or _count(r"(\d+)\s+doors")
    scope.windows = _count(r"(\d+)\s*(?:small\s+)?windows")
    scope.recs = _count(r"(\d+)\s*(?:recs|receptacles|outlets)")
    if _shared_count_cans is not None:
        scope.cans = _shared_count_cans(job)
    else:
        scope.cans = _count(
            r"(\d+)\s*(?:can\s+lights?|cans?|recessed(?:\s+lights?|\s+cans?)?|"
            r"recess\s+(?:lights?|cans?)|"
            r"wafer\s+lights?|wafers?|puck\s+lights?|pucks?|"
            r"slim\s+led(?:s|\s+lights?)?|pot\s+lights?)"
        )
    scope.switches = _count(r"(\d+)\s*switches")
    if _shared_elec_counts is not None:
        # Shop uses the board's counts (2026-11-11): cover plates and devices named only where
        # other work happens are stripped the same way, with no fallback to a raw count.
        try:
            import pricing_engine as _pe_cov
            _elec_text = _pe_cov.strip_outlet_cover_text(scope.raw or job)
        except ImportError:  # pragma: no cover
            _elec_text = scope.raw or job
        _elec = _shared_elec_counts(_elec_text)
        scope.recs = _elec.outlets
        scope.switches = _elec.switches
        if _elec.recessed:
            scope.cans = _elec.recessed
    scope.basement = _mentioned_basement(job)
    scope.renovation = _is_area_reno_job(job) and not scope.basement
    scope.customer_supplies_toilet = _customer_supplies_toilet(job)
    scope.stucco = bool(re.search(r"\bstucco\b", job))
    scope.masonry = bool(re.search(r"\bmasonry\b|\bbrick\b|\bcinder blocks?\b|\bmortar\b", job))
    #a basement defaults to the rough build (studs, batts, rock) only when the job does not
    # name its trades. "Basement 30x14, install LVP" is a floor job, not a framed basement.
    basement_rough = scope.basement and not _basement_names_trades_only(job)
    scope.drywall = bool(re.search(r"\bdrywall\b|\bsheet\s*rock\b|\brock\b", job)) or basement_rough or scope.renovation
    scope.framing = (
        bool(re.search(r"\bfram(?:e|ing|ed)\b|\bstuds?\b|\bsill\b|\binfill\b", job))
        or _builds_knee_wall(job)
        or _names_new_wall(job)  # Ed card: "build a new 10 lf wall", "put up a new wall", "reframe the wall"
        or basement_rough
        or scope.stucco
        or scope.renovation
    )
    scope.insulation = bool(re.search(r"\binsul", job)) or basement_rough or (
        # 43: "Fiberglass batts R-13" names insulation without the word.
        bool(re.search(r"\bbatts?\b", job)) and _close_in_names_insulation(job)
    )
    _elec_job = _jc_normalize_elec(job)
    try:
        #same appliance-plug wording labor ignores ("plugs in", "unplug", "appliance plug").
        from pricing_engine import strip_appliance_plug_text as _strip_plug
        _elec_job = _strip_plug(_elec_job)
    except Exception:
        pass
    scope.electrical = bool(
        re.search(
            r"\belectric|\brecs?\b|\breceptacles?\b|\boutlets?\b|\bout\s+lets?'?|"
            # miss 75: "2 new plugs" counts as outlets for labor, so Shop must see it too.
            # Appliance-plug wording was blanked above, the same check labor uses.
            r"\bplugs?\b(?![\s-]?ins?\b)|"
            # (2026-11-16): "switches?" only matched the plural, so "add a new switch" /
            # "Install 1 single-pole switch" had no Shop pack. Switch plates / covers and an
            # existing switch ("off the existing switch") are not switch work.
            r"\bcans?\b|(?<!existing )(?<!current )(?<!old )\bswitch(?:es)?\b(?!\s+(?:plates?|covers?)\b)|"
            r"\blighting\b|\brecessed\b|\brecess\s+(?:lights?|cans?)|"
            r"\bwafer|\bpucks?\b|\bpot lights?\b|\bslim led|"
            rf"\b(?:{_JC_GFCI_WORD})\b",
            _elec_job,
        )
    ) or scope.basement
    # Never match the "bath" inside "basement".
    # Fan-only bath wording uses the stripped text. Fixture words keep the original.
    kit_job = _bath_kit_text(job)
    scope.plumbing = bool(re.search(r"\bplumb|\bpvc\b|\bdrains?\b|\btoilets?\b|\bbathrooms?\b|\bbath\b", kit_job))
    scope.bath = bool(re.search(r"\bbathrooms?\b|\bbath\b|\btoilets?\b", kit_job))
    if scope.basement and not re.search(r"\bbathrooms?\b|\bbath\b|\btoilets?\b", kit_job):
        scope.bath = False
        if not re.search(r"\bplumb|\bpvc\b|\bdrains?\b", kit_job):
            scope.plumbing = False
    if (scope.bath or scope.plumbing) and not bath_plumbing_named(kit_job):
        # (same as the bare-kitchen rule): the word "bathroom" alone buys no toilet or PVC.
        # "Paint the bathroom and recaulk the tub" names the room, not plumbing work.
        scope.bath = False
        scope.plumbing = False
    if scope.bath and _bath_is_location_only(kit_job):
        # "Tile bathroom floor" / "re-pipe the bathroom" name the room, not a
        # toilet or DWV. Fixture words keep the bath kit.
        scope.bath = False
        if not re.search(r"\bplumb|\bpvc\b|\bdrains?\b", kit_job):
            scope.plumbing = False
    # "no paint" / "No kitchen, bath, flooring, or paint work" is a ban list, not a paint ask.
    scope.paint = bool(re.search(r"\bpaint", shop_strip_no_lists(job)))
    scope.epoxy = bool(re.search(r"\bepoxy\b", job))
    scope.soffit = bool(re.search(r"\bsoffit", job))
    scope.baseboard = bool(re.search(r"baseboard|3-1/4|3-14|3\.25\s*inch|\bbase\b", job))
    scope.exterior_door = bool(re.search(r"exterior door|entry door|garage-door|garage door", job))
    scope.dump_haul = bool(re.search(
        r"haul(?:ing)?\s+to\s+(?:the\s+)?dump|haul(?:ing)?\s+away|take\s+to\s+(?:the\s+)?dump|"
        r"dump\s+runs?|dump\s+loads?|\bdumpster\b|\bdemo(?:lition)?\b|\btear[\s-]?out\b|"
        r"kitchen dump|demo kitchen",
        job,
    ))
    scope.kitchen = bool(re.search(r"\bkitchen\b", job))
    if "lighting" in job and scope.cans == 0:
        scope.cans = max(scope.cans, 1)
    scope.systems = _is_systems_job(job)
    scope.rewire = bool(re.search(r"\brewire\b|\bre-?wire\b|whole[ -]?house\s+rewire", job))
    scope.repipe = bool(re.search(r"\bre-?pipe\b|\brepipe\b|\bpex\b|major\s+supply", job))
    scope.panel_upgrade = bool(re.search(
        r"\b200\s*a\b|\b200a\b|\bpanel\s*upgrade\b|\bservice\s*(?:upgrade|entrance)|\bmain\s*breaker\b",
        job,
    ))
    scope.heat = bool(re.search(r"\bboiler\b|\bfurnace\b|\bwater\s*heaters?\b|\bwh\b", job))
    scope.roof_coat = bool(re.search(
        r"\bsilver\s*coat\b|\baluminum\s*coat\b|\broof\s*(?:coat|coating)\b",
        job,
    ))
    if scope.rewire or scope.panel_upgrade or re.search(r"\bnm-?b\b|\bromex\b", job):
        scope.electrical = True
    if scope.repipe or re.search(r"\bpex-?b\b|\bsupply\s+re", job):
        scope.plumbing = True
    scope.close_in = _is_close_in_job(job)
    scope.open_close = _is_open_and_close_job(job)
    scope.finish = _is_finish_job(job)
    # Explicit phase wins if detectors overlap
    phase = _explicit_phase(job)
    if phase == "systems":
        scope.systems, scope.close_in, scope.open_close, scope.finish = True, False, False, False
    elif phase == "open_close":
        scope.systems, scope.close_in, scope.open_close, scope.finish = False, False, True, False
    elif phase == "close_in":
        scope.systems, scope.close_in, scope.open_close, scope.finish = False, True, False, False
    elif phase == "finish":
        scope.systems, scope.close_in, scope.open_close, scope.finish = False, False, False, True
    if scope.systems:
        scope.framing = False
        scope.drywall = False
        scope.insulation = False
        scope.renovation = False
        scope.kitchen = False
        if not re.search(r"\bbath(?:room)?\s+remodel\b|\binstall\s+toilet\b", job):
            scope.bath = False
        if re.search(r"\bcleanout\b|\bdumpster\b|\bhaul\b", job):
            scope.dump_haul = True
    if scope.open_close:
        scope.systems = False
        scope.close_in = False
        scope.finish = False
        scope.rewire = False
        scope.repipe = False
        scope.panel_upgrade = False
        scope.heat = False
        scope.roof_coat = False
        scope.framing = False
        scope.insulation = False  # not full-house batts
        scope.drywall = True      # patch rock only (builder uses small qty)
        scope.doors = 0
        scope.baseboard = False
        if not re.search(r"\bpaint\b", job):
            scope.paint = False
    if scope.close_in:
        # Hard gates: not rough MEP, not finish paint/devices unless asked
        scope.systems = False
        scope.open_close = False
        scope.finish = False
        scope.rewire = False
        scope.repipe = False
        scope.panel_upgrade = False
        scope.heat = False
        scope.roof_coat = False
        scope.framing = False
        if not re.search(r"\bpaint\b", job):
            scope.paint = False
        # Default Close-in package when phase-labeled (full hang)
        if phase == "close_in" or (
            re.search(r"\bclose[\s-]?in\b", job) and not _is_open_and_close_job(job)
        ):
            scope.insulation = True
            scope.drywall = True
            # Baseboard only when trim / baseboard is named; a door gets casing, not base.
            if re.search(r"\btrim\b|\bbaseboards?\b", job):
                scope.baseboard = True
            if scope.doors == 0 and _close_in_interior_door_ask(job):
                scope.doors = 6  # whole-house allowance; confirm on site (needs a door ask, )
    if scope.finish:
        scope.systems = False
        scope.close_in = False
        scope.rewire = False
        scope.repipe = False
        scope.panel_upgrade = False
        scope.framing = False
        # Keep hang rock when the job asks for it (Sheetrock / drywall / sheet rock).
        # Paint alone must not wipe a named hang off the Shop list.
        if not re.search(
            r"\b(?:drywall|sheet\s*rock)\b|\bhang\s+rock\b|"
            r"\btape\s*(?:and|/)?\s*mud\b|\bfinish\s+rock\b|"
            r"\bfull\s+close[\s-]?in\b|\bclose[\s-]?in\b",
            job,
            re.I,
        ):
            scope.drywall = False
        else:
            scope.drywall = True
        scope.insulation = False
        # Finish / trim-out is not a paint order. Paint only when the job says paint.
    scope.exterior_framing = (
        bool(_EXTERIOR_FRAMING_RE.search(job))
        or _exterior_wall_cue(job)
        or _pt_sill_on_slab(scope)
    )
    if is_caulk_only_job(job):
        #"Caulk the kitchen and the bathroom." names rooms to caulk, not a kitchen or bath job. The room
        # words set the kitchen / bath / plumbing flags and shopped PVC fittings, primer and a toilet.
        scope.kitchen = scope.bath = scope.plumbing = False
    return scope


_CAULK_WORK_RE = re.compile(r"\b(?:re-?\s?)?(?:caulk(?:ed|ing|s)?|silicone)\b", re.I)
# Any other work word means the job is more than caulk ("paint and recaulk the tub", "replace the sink and caulk").
_OTHER_WORK_RE = re.compile(
    r"\b(?:install\w*|replac\w*|remov\w*|paint\w*|prim(?:e|er|ing)|til(?:e|ed|ing)|grout\w*|repair\w*|patch\w*|"
    r"add|adding|new|swap\w*|set|hang\w*|fram(?:e|ing)|demo\w*|gut|remodel\w*|renovat\w*|rehab\w*|build\w*|"
    r"mount\w*|run|rewire|re-?pipe|plumb\w*|drywall|sheetrock|trim\s*out|finish\w*|refinish\w*|fix\w*|"
    r"r\s*&\s*r|rough[\s-]?in|hook\s*up|tear\w*|rip\w*|pull\w*|clean\s*out|haul\w*|snake|unclog)\b",
    re.I,
)


def is_caulk_only_job(job: str) -> bool:
    """The whole scope is caulking: caulk / re-caulk / silicone is named and no other work word is."""
    text = job or ""
    return bool(_CAULK_WORK_RE.search(text)) and not _OTHER_WORK_RE.search(text)


_EXTERIOR_FRAMING_RE = re.compile(
    r"\bdecks?\b|\bsteps?\b|\bporch(?:es)?\b|\bexterior\s+framing\b|\bpt\b|"
    r"\bpressure[\s-]+treated\b|\btreated\b"
)
# Outside framing named by location: "exterior wall", "outside stud wall", "wall outside".
_OUTSIDE = r"(?:exterior|outside|outdoors?|outer)"
_FRAME_PART = r"(?:walls?|fram(?:e|es|ed|ing)|studs?|plates?|sills?|headers?|sheathing|knee\s+walls?|pony\s+walls?)"
_EXTERIOR_WALL_RE = re.compile(
    r"\b" + _OUTSIDE + r"\s+(?:[\w-]+\s+){0,2}" + _FRAME_PART + r"\b|"
    r"\b" + _FRAME_PART + r"\s+(?:on\s+the\s+|on\s+|to\s+the\s+)?" + _OUTSIDE + r"\b"
)
# "no exterior work", "without outside walls": a stated negative is not a cue.
_NEGATED_OUTSIDE_RE = re.compile(
    r"\b(?:no|not|without|excluding|except|exclude)\s+(?:any\s+|the\s+|new\s+)*" + _OUTSIDE + r"\b[^.;,\n]*"
)


def _exterior_wall_cue(job: str) -> bool:
    return bool(_EXTERIOR_WALL_RE.search(_NEGATED_OUTSIDE_RE.sub(" ", job or "")))


def _pt_sill_on_slab(scope: Scope) -> bool:
    """The framed-wall path puts a PT sill on a basement slab or masonry."""
    return bool(
        scope.framing
        and scope.wall_lf
        and (scope.basement or re.search(r"\bslab\b|\bmasonry\b", (scope.raw or "").lower()))
    )


def _wall_stud_count(scope: Scope, wall_lf: float) -> tuple[int, int, int]:
    """(studs, extra soffit studs, door header 2x4s) for the framed-wall stud row."""
    floor_sf = scope.floor_sf
    extra_studs = 0
    if scope.soffit and floor_sf:
        if floor_sf < 500:
            extra_studs = 8
        elif floor_sf > 1000:
            extra_studs = 14
        else:
            extra_studs = int(round(8 + (floor_sf - 500) / 500 * 6))
    header_2x4 = (scope.doors * 2) if scope.doors else 0
    studs = _ceil(wall_lf / (16.0 / 12.0)) + 8 + extra_studs + header_2x4
    return studs, extra_studs, header_2x4


_FALLBACK_STUDS = 8   # hip / pony wall / beam support when no wall lf is known
_FALLBACK_PLATES = 4


def framing_nail_counts(scope: Scope) -> dict:
    """Real takeoff counts for the framing nail formula.

 A framed wall gives wall lf and the stud row count. The no-lf framing
 fallback gives its fixed 8 studs and 4 plates and no lf. Otherwise empty.
 """
    wall_lf = scope.wall_lf if scope.framing else 0.0
    if scope.framing:
        # A stated frame length is the framing length on any job.
        wall_lf = float(stated_frame_lf(scope.raw or "") or 0.0) or (0.0 if _room_walls_held(scope) else wall_lf)
    if not scope.framing and not scope.systems:
        # close-in, finish, and open-and-close force framing off, but a
        # stated frame length still adds the framing rows (close-in builder, or the any-shape
        # build_materials pass). The nails count from that same length.
        wall_lf = float(stated_frame_lf(scope.raw or "") or 0.0)
    if scope.framing and not wall_lf:
        return {"fallback": True, "studs": _FALLBACK_STUDS, "plates": _FALLBACK_PLATES}
    if not wall_lf:
        return {}
    studs = _wall_stud_count(scope, wall_lf)[0]
    return {
        "wall_lf": wall_lf,
        "studs": studs,
        "doors": int(scope.doors or 0),
        "on_slab": _pt_sill_on_slab(scope),
    }


def _format_book_price(raw) -> str:
    """Turn sku_book last_price into a display string like $N."""
    if raw is None or raw == "":
        return ""
    if isinstance(raw, (int, float)):
        return f"${float(raw):.2f}"
    s = str(raw).strip()
    if not s:
        return ""
    if s.startswith("$"):
        return s
    try:
        return f"${float(s.replace(',', '')):.2f}"
    except ValueError:
        return s


def _parse_money(raw) -> float | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    s = str(raw).strip().replace("$", "").replace(",", "")
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _is_blank_cell(value) -> bool:
    """True for an empty editor cell, including NaN and the strings nan / $nan."""
    if value is None:
        return True
    if isinstance(value, str):
        text = value.strip().lower()
        return (not text) or text in {"nan", "$nan", "none", "<na>"}
    if type(value).__name__ in ("NAType", "NaTType"):
        return True
    if isinstance(value, bool):
        return False
    if isinstance(value, float) or type(value).__module__ == "numpy":
        try:
            return math.isnan(float(value))
        except (TypeError, ValueError):
            return False
    return False


def _finite_money(raw) -> float | None:
    """A real price. Blank, NaN, and infinity count as no price."""
    if _is_blank_cell(raw):
        return None
    value = _parse_money(raw)
    if value is None or not math.isfinite(value):
        return None
    return value


def _add(lines: list[Line], catalog: dict, item_id: str, qty: int, extra: str = "") -> None:
    if qty <= 0:
        return
    item = catalog[item_id]
    internet = str(item.get("internet") or "").strip()
    if internet and internet not in ALLOWED_INTERNETS:
        internet = ""
    last_price = _format_book_price(item.get("last_price"))
    lines.append(
        Line(
            qty=int(qty),
            name=item["name"],
            internet=internet,
            last_price=last_price,
            hand_select=bool(item.get("hand_select")),
            notes=" · ".join(p for p in (_book_note(item, priced=bool(last_price)), extra) if p),
        )
    )


# (2026-11-10): book notes written before a price landed still say "No book price yet."
# (10/3 NM-B showed $N beside it after the HD apply). A priced row drops that phrase.
_NO_BOOK_PRICE_YET = re.compile(r"\s*\bNo book price yet\.?", re.I)


def _book_note(item: dict, *, priced: bool) -> str:
    note = str(item.get("notes") or "")
    if not priced or not _NO_BOOK_PRICE_YET.search(note):
        return note
    note = _NO_BOOK_PRICE_YET.sub("", note)
    note = re.sub(r"\s{2,}", " ", note)
    note = re.sub(r"^\s*·\s*|\s*·\s*$", "", note)
    return note.strip()


def _name_only(lines: list[Line], qty: int, name: str, extra: str = "") -> None:
    if qty <= 0:
        return
    lines.append(Line(qty=int(qty), name=name, notes=extra))


def _add_id(lines: list[Line], catalog: dict, item_id: str, qty: int, extra: str = "") -> None:
    if qty <= 0:
        return
    if item_id in catalog:
        _add(lines, catalog, item_id, qty, extra)
    else:
        _name_only(lines, qty, item_id, extra or "missing from sku_book")


def _systems_living_and_stories(scope: Scope) -> tuple[float, float]:
    job = scope.raw or ""
    living = 1200.0
    if _pe_living_sf is not None:
        parsed = _pe_living_sf(job)
        if parsed:
            living = float(parsed)
    else:
        m = re.search(r"(\d{1,3}(?:,\d{3})+|\d{3,5})\s*(?:sf|sq|living_sf)", job, re.I)
        if m:
            living = float(m.group(1).replace(",", ""))
    stories = 1.0
    if _pe_stories is not None:
        s = _pe_stories(job)
        if s:
            stories = float(s)
    elif re.search(r"\b(?:2|two)[\s-]?stor", job, re.I):
        stories = 2.0
    return living, max(1.0, stories)


_WH40 = {
    ("gas", "short"): "plumbing-wh-40-gas-short-xg40s06ec34u0",
    ("gas", "tall"): "plumbing-wh-40-gas-tall-xg40t06ec36u1",
    ("electric", "medium"): "plumbing-wh-40-elec-medium-xe40m06st45u1",
    ("electric", "tall"): "plumbing-wh-40-elec-tall-xe40t06st45u1",  # standard model 
}


_ELECTRIC_HEATER_RE = re.compile(
    r"\belectric\s+(?:\w+\s+){0,4}?(?:water\s*heaters?|wh)\b|"
    r"\b(?:water\s*heaters?|wh)\b[^.]{0,30}?\belectric\b",
    re.I,
)


def _pick_40_gal_heater(job: str, fuel: str) -> tuple[str, str]:
    """Fuel and height when stated. Defaults: gas short, electric medium (noted on the row)."""
    notes = []
    if not fuel:
        fuel = "gas"
        notes.append("Fuel not stated: gas (existing default).")
    text = job or ""
    if re.search(r"\btall\b", text, re.I):
        height = "tall"
    elif re.search(r"\b(?:short|lowboy|low[-\s]?boy|medium)\b", text, re.I):
        height = "short" if fuel == "gas" else "medium"
    else:
        height = "short" if fuel == "gas" else "medium"
        notes.append(f"Height not stated: {height} (default for {fuel}).")
    notes.append("Reference price, local shelf not confirmed.")
    return _WH40[(fuel, height)], " ".join(notes)


def _named_water_heater_fuel(job: str) -> str:
    """'gas' / 'electric' when the job states the heater fuel, else ''."""
    text = job or ""
    if re.search(
        r"\belectric\s+(?:[\w-]+\s+){0,3}?(?:water\s*heaters?|wh)\b|"
        r"(?:water\s*heaters?|wh)\b[^.]{0,25}\belectric\b",
        text,
        re.I,
    ):
        return "electric"
    if re.search(
        r"\b(?:gas|natural\s+gas|propane|lp)\s+(?:[\w-]+\s+){0,3}?(?:water\s*heaters?|wh)\b|"
        r"(?:water\s*heaters?|wh)\b[^.]{0,25}\b(?:gas|natural\s+gas|propane|lp)\b",
        text,
        re.I,
    ):
        return "gas"
    return ""


def _named_water_heater_gal(job: str) -> int:
    """'40 gal gas water heater' / '40-gallon water heater' → 40. 0 when no size is named."""
    m = re.search(r"\b(\d{2,3})\s*-?\s*(?:gal(?:lon)?s?\.?)\s+(?:[\w-]+\s+){0,3}?(?:water\s*heaters?|wh)\b", job or "", re.I)
    if not m:
        # "replace water heater, electric, 40 gal tall": the size after the heater, same sentence.
        m = re.search(r"\b(?:water\s*heaters?|wh)\b[^.;]{0,40}?\b(\d{2,3})\s*-?\s*gal(?:lon)?s?\b", job or "", re.I)
    return int(m.group(1)) if m else 0


# Re-pipe trunk rule (documented): 3/4 in PEX-B trunk = living sf / 10 ft total,
# split half cold (blue) and half hot (red), bought in 100 ft rolls. A stated 3/4 length wins.
PEX_TRUNK_SF_PER_FT = 10.0
_PEX_34_LEN = (
    re.compile(r"(\d+(?:\.\d+)?)\s*(?:ft|feet|lf|')\s+(?:of\s+)?3\s*/\s*4", re.I),
    re.compile(r"3\s*/\s*4(?:\s*(?:in(?:ch)?|\"))?\s+(?:pex(?:-b)?\s+)?(?:trunk|main)s?[^.;\d]{0,12}(\d+(?:\.\d+)?)\s*(?:ft|feet|lf|')", re.I),
)


def _stated_pex_trunk_ft(job: str) -> Optional[float]:
    for pat in _PEX_34_LEN:
        m = pat.search(job or "")
        if m:
            return float(m.group(1))
    return None


def _add_pex_trunk(lines: list, catalog: dict, job: str, living: float) -> None:
    stated = _stated_pex_trunk_ft(job)
    total = stated if stated else living / PEX_TRUNK_SF_PER_FT
    basis = f"{total:g} ft stated" if stated else f"living {living:g} sf / {PEX_TRUNK_SF_PER_FT:g} = {total:g} ft"
    half = total / 2.0
    _add_id(lines, catalog, "plumbing-pex-b-3-4-100-blue", max(1, _ceil(half / 100.0)),
            f"3/4 in trunk, cold ({basis}, half cold)")
    _add_id(lines, catalog, "plumbing-pex-b-3-4-100-red", max(1, _ceil(half / 100.0)),
            f"3/4 in trunk, hot ({basis}, half hot)")
    _name_only(lines, 1, "3/4 in PEX-B trunk fittings (elbows, tees, crimp rings)",
               "No 3/4 in crimp fittings in the book. 3/4 ball valves are the row below. Count on site.")


def _stated_count(job: str, pattern: str) -> int:
    m = re.search(r"\b(\d+)\s+(?:new\s+)?" + pattern + r"\b", job or "", re.I)
    return int(m.group(1)) if m else 0


def _add_rewire_breakers(lines: list, catalog: dict, job: str, living: float) -> None:
    """Breakers for a rewire with no full electrical formula. Documented formula,
 same circuit math as electric_formula:
 15A AFCI (general lighting/receptacle) = max(3, ceil(living sf x 3 / 1440))
 20A dual-function = 2 kitchen small-appliance + laundry (living >= 900) + 1 per full bath
 (stated, else 1) + basement (named) + outdoor (living >= 1200)
 20A standard = 2 kitchen dedicated.
 Stated counts ("N circuits" / "N AFCI breakers" / "N breakers") win."""
    stated_afci = _stated_count(job, r"(?:15\s*a(?:mp)?\s+)?afci(?:\s+breakers?)?") or _stated_count(job, r"(?:general\s+)?circuits")
    stated_dual = _stated_count(job, r"(?:dual[-\s]function|dual)(?:\s+breakers?)?")
    baths = _pipe_baths(job)
    full = int(math.floor(baths + 1e-9)) if baths else 1
    general = stated_afci or max(3, _rolls(living * 3.0 / 1440.0, 1))
    dual = stated_dual or (2 + (1 if living >= 900 else 0) + full
                           + (1 if _mentioned_basement(job) else 0) + (1 if living >= 1200 else 0))
    basis = "stated" if stated_afci else f"max(3, ceil({living:g} sf x 3 / 1440))"
    if standard_breaker_named(job):  # "standard breaker" named; general circuits are never appliance
        add_new_circuit_breakers(lines, catalog, job, "15", general, f"General lighting/receptacle circuits: {basis}.",
                                 standard=True)
    else:
        _add_id(lines, catalog, "electric-hom115pcafic", general, f"General lighting/receptacle circuits: {basis}.")
    dual_basis = "stated" if stated_dual else (
        f"2 kitchen + laundry + {full} bath{'' if baths else ' (not stated: 1)'} + basement + outdoor")
    _add_id(lines, catalog, "electric-hom120pdfc", dual, f"20A dual-function: {dual_basis}.")
    # Ed: kitchen dedicated-circuit breakers bill the $N standard-breaker allowance too.
    _add_ed17_breaker_allowance(lines, catalog, 2, "20A standard: 2 kitchen dedicated circuits.")


def _add_rewire_smoke_co(lines: list, catalog: dict, job: str) -> None:
    """Smoke / CO for a rewire, code-required and flagged.
 PA / IRC R314 baseline: one smoke in each bedroom, one outside each sleeping area, one per
 level including the basement (the outside-sleeping-area alarm covers its level).
 R315: CO outside sleeping areas when there is a fuel-burning appliance or an attached garage.
 Bedroom and level counts only when stated; else the stated minimum with "count on site".
 Stated alarm counts win."""
    stated_smoke = _stated_count(job, r"(?:smoke(?:\s*/\s*co)?|combo)\s+(?:detectors?|alarms?)")
    beds = _pipe_bedrooms(job)
    stories = _pe_stories(job) if _pe_stories else None
    basement = _mentioned_basement(job)
    levels = (int(stories) if stories else 0) + (1 if basement else 0)
    if stated_smoke:
        smokes, note = stated_smoke, "stated count"
    else:
        b = beds or 1
        lv = max(1, levels)
        smokes = b + lv
        known = []
        if beds:
            known.append(f"{beds} bedrooms")
        if levels:
            known.append(f"{levels} levels")
        note = (f"{b} bedroom + {lv} level/outside-sleeping-area alarms"
                + ("" if beds and levels else " — stated minimum, count on site")
                + (f" ({', '.join(known)} stated)" if known else ""))
    _add_id(lines, catalog, "electric-firstalert-sc9120b", smokes,
            f"Code-required (PA / IRC R314). Combo smoke/CO. {note}.")
    fuel = bool(re.search(r"\bgas\b|\boil\b|\bpropane\b|\bboiler\b|\bfurnace\b|\battached\s+garage\b", job or "", re.I))
    if fuel:
        _add_id(lines, catalog, "hvac-21030863", 1,
                "Code-required (IRC R315): CO outside sleeping areas — fuel appliance or attached garage named. Count on site.")


def _is_partial_rewire(job: str) -> bool:
    """: "Rewire basement" / "rewire the kitchen" — a room, not the whole house, no living sf."""
    text = job or ""
    if not re.search(r"\bre-?wire\b", text, re.I) or _living_is_stated(text):
        return False
    if re.search(r"\b(?:whole|entire|full|complete)\b|\bhouse\b|\bhome\b|\bpanel\b|\b200\s*a", text, re.I):
        return False
    return bool(re.search(
        r"\bre-?wire\s+(?:the\s+)?(?:basement|kitchen|bath(?:room)?|bedroom|room|garage|attic|addition|laundry)\b",
        text, re.I,
    ))


def _build_systems_materials(scope: Scope, book: dict) -> list[Line]:
    """Systems / rough MEP commodity list. No framing, Paslode, or PVC DWV starter."""
    catalog = _by_id(book)
    lines: list[Line] = []
    job = (scope.raw or "").lower()
    living, stories = _systems_living_and_stories(scope)

    #"electric water heater" names the heater's fuel, not electrical work. Strip it
    # before looking for an electrical ask, so a heater swap gets no whole-house wire pack.
    elec_text = _ELECTRIC_HEATER_RE.sub(" ", job)
    electrical_ask = scope.rewire or scope.panel_upgrade or bool(re.search(
        r"\belectric|\bre-?wire\b|\bromex\b|\bnm-?b\b|"
        r"\b(?:(?:electric(?:al)?|breaker|service|main|sub|load|fuse|distribution|meter|"
        r"\d{2,3}\s*-?\s*a(?:mp)?|homeline|square\s*d|siemens|eaton|ge)\s*[-]?\s*panel|"
        r"subpanel|panel\s*(?:upgrade|swap|change(?:-?out)?|replac\w*|board|box))\b|"
        r"\breceptacles?\b|\boutlets?\b|\bcans?\b|\bswitches?\b|"
        r"\blighting\b|\brecessed\b|\bwafer|\bpucks?\b|\bpot lights?\b|\bslim led",
        elec_text,
    ))
    formula_inputs = _pipe_inputs(scope.raw or "")
    formula_pipe = bool(formula_inputs) and _is_full_house_repipe(scope.raw or "")
    formula_elec = bool(formula_inputs) and _is_electrical_formula_job(scope.raw or "")
    #a room / basement rewire is not the whole house. Size it to the stated room
    # (else the minimum counts) and skip the service-entrance and grounding rows.
    partial_rewire = _is_partial_rewire(scope.raw or "")
    if partial_rewire:
        living = float(scope.floor_sf or 0) or 400.0
    if electrical_ask and not formula_elec:
        _add_id(lines, catalog, "nm-12-2-250", max(2, _ceil(living / 400.0)))
        _add_id(lines, catalog, "electric-28827469", max(3, _ceil(living / 300.0)))
        _add_id(
            lines, catalog, "electric-b122a-upc",
            max(20, _ceil(living / 50.0)),
            "New-work boxes",
        )
        _add_id(
            lines, catalog, "electric-b120r",
            max(8, _ceil(living / 120.0)),
            "Old-work boxes",
        )
        _add_id(lines, catalog, "electric-esa-50", 1, "wire nuts")
        _add_id(
            lines, catalog, "electric-nm-staples-500",
            max(1, _ceil(living / 800.0)),
            "NM staples, not coax",
        )
        _add_id(lines, catalog, "electric-1700-1pk-bb40", 1, "tape")
        if not partial_rewire:
            _add_id(lines, catalog, "electric-611380upc", 1, "ground rod")
            _add_id(lines, catalog, "electric-ground-clamp-1-2", 1, "ground clamp")

    if scope.panel_upgrade and not formula_elec:
        _add_id(lines, catalog, "electric-hom4080m200pc", 1, "Homeline 200A")
    if (scope.panel_upgrade or scope.rewire) and not formula_elec:
        # breaker counts from the circuits the electrical formula counts
        # (replaces the fixed 6 + 4 starter pack). Stated counts win.
        _add_rewire_breakers(lines, catalog, scope.raw or "", living)
    if scope.rewire and not formula_elec:
        _add_rewire_smoke_co(lines, catalog, scope.raw or "")
        if not partial_rewire:
            _add_id(
                lines, catalog, "electric-ser-4-0-al", 50,
                "qty is feet — buy ~40–50 ft cut at desk, not 250 ft spool",
            )
            _add_id(lines, catalog, "electric-58020", 1, "SE cap")
            _add_id(lines, catalog, "electric-101-a5", 1, "mast brace")

    if scope.repipe and not formula_pipe:
        if "plumbing-pex-b-1-2-300-blue" in catalog:
            _add_id(
                lines, catalog, "plumbing-pex-b-1-2-300-blue",
                max(1, _ceil(living / 800.0)),
                "1/2 in PEX-B blue (not PEX-A)",
            )
        else:
            _add_id(
                lines, catalog, "plumbing-pex-b-1-2-100-blue",
                max(3, _ceil(living / 350.0)),
                "1/2 in PEX-B blue (not PEX-A)",
            )
        _add_id(
            lines, catalog, "plumbing-pex-b-1-2-100-red",
            max(2, _ceil(living / 500.0)),
            "1/2 in PEX-B red",
        )
        # 3/4 in PEX-B trunk on every re-pipe. 1/2 in stays the branch default.
        _add_pex_trunk(lines, catalog, scope.raw or "", living)
        _add_id(lines, catalog, "plumbing-pex-b-elbow-40pk", 1)
        _add_id(lines, catalog, "plumbing-apxt1225jr", 1, "tees 25pk")
        _add_id(lines, catalog, "plumbing-apxc1240jr", 1, "couplings 40pk")
        _add_id(lines, catalog, "plumbing-apxcr12100jr", 1, "crimp rings 100")
        _add_id(lines, catalog, "plumbing-pxpc1210pk", 2, "pinch clamps")
        _add_id(lines, catalog, "plumbing-107-403eb", 4, "ball valve shutoffs")
        _add_id(lines, catalog, "plumbing-116-2-34-eb", 2, "ball valve shutoffs")
        _add_id(lines, catalog, "plumbing-33530", max(2, _ceil(living / 400.0)), "hangers")
        _add_id(lines, catalog, "plumbing-302483", 1, "primer/cement for PVC adapters only")
        if re.search(r"\bmanifold\b|\bhome[-\s]?run\b", job):
            _add_id(lines, catalog, "plumbing-pex-b-manifold-16", 1)
    elif scope.repipe and re.search(r"\bmanifold\b|\bhome[-\s]?run\b", job):
        _add_id(lines, catalog, "plumbing-pex-b-manifold-16", 1)

    if scope.heat:
        # A named size other than 50 gal is not the 50 gal Rheem. No other WH SKU in the book.
        raw_heat = scope.raw or ""
        wh_named = bool(re.search(r"\bwater\s*heaters?\b|\bwh\b", raw_heat, re.I))
        boiler_named = bool(re.search(r"\bboiler\b|\bfurnace\b|\bchimney\b|\bflue\b", raw_heat, re.I))
        fuel = _named_water_heater_fuel(raw_heat) if wh_named else ""
        if wh_named:
            wh_gal = _named_water_heater_gal(raw_heat)
            wh_qty = max(1, _fixture_count(raw_heat, r"water\s*heaters?\b"))  # g09b to1-3: stated count of heaters
            if wh_gal == 40:
                # (round 4): four 40 gal book heaters by fuel and height.
                entry, pick_note = _pick_40_gal_heater(raw_heat, fuel)
                hold = (catalog.get(entry) or {}).get("hold")
                if hold:
                    pick_note = pick_note.replace("Reference price, local shelf not confirmed.", f"HOLD — {hold}.")
                elif (catalog.get(entry) or {}).get("local_confirmed") is True:
                    # the gas 40 gal models carry a the sample store shelf price.
                    pick_note = pick_note.replace("Reference price, local shelf not confirmed.", "local-confirmed shelf price.")
                #the model leads the Shop row's notes (the book has no Internet # for these and
                # none is invented; the SKU column stays "(name only)" so purchase orders skip it).
                model = str((catalog.get(entry) or {}).get("model") or "").strip()
                _add_id(lines, catalog, entry, wh_qty, pick_note)
                if model and lines and lines[-1].name == (catalog.get(entry) or {}).get("name"):
                    lines[-1].notes = f"Model {model} — " + (lines[-1].notes or "")
            elif fuel == "electric":
                size_label = f"{wh_gal} gal " if wh_gal else ""
                row_name = f"{wh_gal} gal electric water heater (no SKU in book)" if wh_gal else "Electric water heater (no SKU in book)"
                _name_only(
                    lines, wh_qty, row_name,
                    f"No {size_label}electric water heater SKU in the book; only 40 gal electric models are in the book. Confirm model before buying.",
                )
            elif wh_gal and wh_gal != 50:
                _name_only(
                    lines, wh_qty, f"{wh_gal} gal gas water heater (named size)",
                    f"No {wh_gal} gal SKU in the book; the book heater is 50 gal (#204697785). Confirm size before buying.",
                )
            else:
                _add_id(lines, catalog, "plumbing-xg50t12he40u0", wh_qty, "50 gal gas WH")
            _add_id(lines, catalog, "plumbing-ebwc-07rb-24", wh_qty)
            if fuel != "electric":
                # Gas-only parts stay off any stated electric water heater.
                _add_id(lines, catalog, "plumbing-ebwcb-07-18gkita", wh_qty)
                _add_id(lines, catalog, "hvac-vgv1lhb3eb", wh_qty, "gas valve")
        fuel_burning = (wh_named and fuel != "electric") or (
            boiler_named and not re.search(r"\belectric\s+(?:boiler|furnace)\b", raw_heat, re.I)
        )
        if fuel_burning and not any(l.name.startswith("Kidde Firex Carbon Monoxide") for l in lines):
            _add_id(lines, catalog, "hvac-21030863", 1, "CO detector")
        # A water heater is not a boiler: boiler rows only when a boiler is named.
        if boiler_named:
            _name_only(lines, 1, "Gas boiler like-for-like (supply house — not HD)")
            _name_only(lines, 1, "Boiler vent / chimney parts (supply house)")

    if scope.roof_coat:
        roof_sf = living / stories
        gal = roof_sf * 0.04
        pails = max(2, _ceil(gal / 4.75))
        _add_id(lines, catalog, "roofing-he555019", pails, f"~{roof_sf:.0f} sf roof × 2 coats")
        _add_id(lines, catalog, "roofing-he208142", 1, "wet patch")
        _add_id(lines, catalog, "roofing-0hr2210090", 1, "roller cover")
        _add_id(lines, catalog, "roofing-b7roof01", 1, "brush")
        #. Kit qty is 1. No sf rule for these four.
        # No roof primer. Wall/drywall primer stays on the paint paths.
        _add_id(lines, catalog, "roof-henry-181-fabric-4in-150ft", 1, "roof coat kit")
        _add_id(
            lines, catalog, "roof-henry-505-flashing-cement-0.9gal", 1,
            "ship-to-store, not stocked at local",
        )
        _add_id(lines, catalog, "roof-anvil-6in-roof-brush", 1, "roof coat kit")
        _add_id(lines, catalog, "roof-anvil-60in-ext-pole", 1, "roof coat kit")

    if scope.dump_haul:
        _add_id(lines, catalog, "jobsite-husky-42gal-bags-50", 1, "cleanout")
        _add_id(lines, catalog, "jobsite-ridgid-vf3502-bags", 1, "cleanout")
    return lines




_DOOR_WIDTHS = {18, 24, 26, 28, 30, 32, 36}
_KNOB_PRIVACY_ID = "hardware-knob-privacy-defiant-brandywine"
_KNOB_PASSAGE_ID = "hardware-knob-passage-defiant-brandywine"
_DOOR_PRIVACY_RE = re.compile(r"\bbath|\bbed(?:room)?s?\b|\bpowder\b|\bmaster\b|\bprimary\b", re.I)
_DOOR_OTHER_ROOM_RE = re.compile(
    r"\bhall|\bcloset|\bkitchen|\bliving\b|\bdining\b|\bpantry|\blaundry|\bbasement|\boffice|\bden\b|\butility",
    re.I,
)
_DOOR_OWNER_RE = re.compile(
    r"\b(?:owner|customer|client|homeowner)[-\s]+(?:supplied|provided|furnished)"
    r"(?:\s+(?!and\b|plus\b|with\b|toilets?\b|vanit)[\w\"-]+){0,3}?\s+(?:doors?|slabs?)\b|"
    r"\b(?:doors?|slabs?)\b[^.;]{0,30}?\b(?:owner|customer|client|homeowner)[-\s]+(?:supplied|provided|furnished)\b"
    r"(?!\s+(?:toilets?|vanit\w*|tile|fixtures?|faucets?|cabinets?)\b)|"
    r"\b(?:owner|customer|client|homeowner)\s+(?:supplies|provides|furnishes|bought|buys|has)\b[^.]{0,40}\bdoors?\b",
    re.I,
)
_DOOR_CLAUSE_SPLIT_RE = re.compile(r"[,;.:]|\band\b|\bplus\b", re.I)


def _door_clause(text: str, start: int, end: int) -> str:
    """The clause around one door size (between commas / 'and' / periods)."""
    left = 0
    for m in _DOOR_CLAUSE_SPLIT_RE.finditer(text, 0, start):
        left = m.end()
    m = _DOOR_CLAUSE_SPLIT_RE.search(text, end)
    right = m.start() if m else len(text)
    return text[left:right]


def _door_owner_supplied(job: str) -> bool:
    return bool(_DOOR_OWNER_RE.search(job or ""))


def _parse_door_specs_detailed(job: str, door_count: int) -> list[tuple[int, str, str, bool]]:
    """(width_in, lh|rh, confirm-note, privacy) per door from job text.

 Width + hand stated: that row, no confirm note. Width only: LH + 'confirm hand'.
 No width: 30x80 LH + 'confirm size and hand' (Ed's existing default).
 Privacy (bath / bed) comes from the clause around each size.
 """
    text = job or ""
    specs: list[tuple[int, str, str, bool]] = []
    taken: list[tuple[int, int]] = []
    # Patterns like: 2x 30" LH, 3 @ 28x80 RH, 32x80 RH, 30-in LH
    # Do not let `32x` in `32x80` match as a leading quantity prefix.
    for m in re.finditer(
        r"(?:\b(\d+)\s*(?:[x×](?!\s*80\b)|@)\s*)?\b(\d{2})\s*(?:\"|(?:-?\s*in(?:ch(?:es)?)?\b\.?))?\s*"
        r"(?:[x×]\s*80(?:\s*(?:\"|in\b\.?))?)?\s*"
        r"(?:(?:new|prehung|interior|hollow|6[-\s]panel|colonist)\s+)*(?:doors?\s+)?"
        r"(left[-\s]?hand(?:ed)?|right[-\s]?hand(?:ed)?|\bLH\b|\bRH\b)",
        text,
        re.I,
    ):
        qty = int(m.group(1) or 1)
        width = int(m.group(2))
        if width not in _DOOR_WIDTHS:
            continue
        hand_raw = (m.group(3) or "").lower()
        hand = "rh" if ("right" in hand_raw or hand_raw == "rh") else "lh"
        privacy = bool(_DOOR_PRIVACY_RE.search(_door_clause(text, m.start(), m.end())))
        taken.append((m.start(), m.end()))
        for _ in range(max(1, qty)):
            specs.append((width, hand, "", privacy))

    # Width with no hand: "a 28 in prehung door", "two 32\" doors", "30x80 prehung"
    for m in re.finditer(
        r"(?:\b(\d+)\s*(?:[x×](?!\s*80\b)|@)\s*)?\b(\d{2})(\s*(?:\"|-?\s*in(?:ch(?:es)?)?\b\.?))?"
        r"(\s*[x×]\s*80(?:\s*(?:\"|in\b\.?))?)?\s*"
        r"((?:(?:new|prehung|interior|hollow|6[-\s]panel|colonist)\s+)*)doors?\b",
        text,
        re.I,
    ):
        if any(a <= m.start() < b or a < m.end() <= b for a, b in taken):
            continue
        width = int(m.group(2))
        if width not in _DOOR_WIDTHS:
            continue
        if not (m.group(3) or m.group(4) or "prehung" in (m.group(5) or "").lower()):
            continue
        qty = int(m.group(1) or 1)
        privacy = bool(_DOOR_PRIVACY_RE.search(_door_clause(text, m.start(), m.end())))
        for _ in range(max(1, qty)):
            specs.append((width, "lh", "confirm hand", privacy))

    # Also: "doors: 30, 28, 24 LH" comma lists after doors keyword
    mlist = re.search(
        r"doors?\s*[:=]\s*([0-9,\s\"'x×LHRlhrightlefthand\-]+)",
        text,
        re.I,
    )
    if mlist and not specs:
        chunk = mlist.group(1)
        for part in re.split(r"[,+/]|and", chunk):
            part = part.strip()
            if not part:
                continue
            wm = re.search(r"(\d{2})", part)
            if not wm:
                continue
            width = int(wm.group(1))
            if width not in _DOOR_WIDTHS:
                continue
            if re.search(r"right|\bRH\b", part, re.I):
                specs.append((width, "rh", "", False))
            elif re.search(r"left|\bLH\b", part, re.I):
                specs.append((width, "lh", "", False))
            else:
                specs.append((width, "lh", "confirm hand", False))

    if specs:
        return specs
    # No sizes named — default 30x80 LH × door_count
    n = max(0, int(door_count or 0))
    privacy = bool(_DOOR_PRIVACY_RE.search(text)) and not _DOOR_OTHER_ROOM_RE.search(text)
    return [(30, "lh", "confirm size and hand", privacy) for _ in range(n)]


def _parse_close_in_door_specs(job: str, door_count: int) -> list[tuple[int, str]]:
    """Return list of (width_in, handing lh|rh) from job text.

 Ed lists sizes in the estimator prompt. If doors are needed but no size
 is named, default each to 30x80 LH (usually stocked Colonist).
 """
    return [(w, h) for w, h, _note, _privacy in _parse_door_specs_detailed(job, door_count)]


def _knob_names(catalog: dict) -> set:
    return {(catalog.get(i) or {}).get("name") for i in (_KNOB_PRIVACY_ID, _KNOB_PASSAGE_ID)} - {None, ""}


def _add_door_knobs(lines: list, catalog: dict, privacy_n: int, passage_n: int, extra: str = "") -> None:
    """Exactly one knob per door. Privacy for bath / bed, passage otherwise.

 Idempotent: when knob rows are already on the list (another phase or path
 added them for the same doors), add none, so close-in + finish never double-add.
 """
    names = _knob_names(catalog)
    if any(getattr(line, "name", None) in names for line in lines):
        return
    _add_id(lines, catalog, _KNOB_PRIVACY_ID, privacy_n, "1 per bath / bed door")
    _add_id(lines, catalog, _KNOB_PASSAGE_ID, passage_n, " · ".join(p for p in ("1 per door", extra) if p))


def _dedupe_door_knobs(lines: list, catalog: dict) -> list:
    """Cross-phase guard: keep the first row of each knob; never sum duplicates."""
    names = _knob_names(catalog)
    seen: set = set()
    out = []
    for line in lines:
        name = getattr(line, "name", None)
        if name in names:
            if name in seen:
                continue
            seen.add(name)
        out.append(line)
    return out


def _add_door_rows(lines: list, catalog: dict, specs: list[tuple[int, str, str, bool]], job: str) -> None:
    from collections import Counter
    counts = Counter((w, h, note) for w, h, note, _privacy in specs)
    for (width, hand, note), qty in sorted(counts.items()):
        item_id = f"door-colonist-{width}-80-{hand}"
        label = f"{width}x80 {hand.upper()}"
        if note == "confirm size and hand":
            extra = f"default {label} — confirm size and hand"
        elif note:
            extra = f"{label} — {note}"
        else:
            extra = label
        if item_id in catalog:
            _add_id(lines, catalog, item_id, qty, extra)
        elif width == 18 and hand == "rh":
            # No 18 RH in Colonist line — fall back to 18 LH with note
            _add_id(lines, catalog, "door-colonist-18-80-lh", qty, "no 18 RH in Colonist — using LH; confirm hand")
        else:
            _name_only(lines, qty, f"Prehung Colonist {label}", "missing from sku_book")


def _door_knob_split(specs: list[tuple[int, str, str, bool]], job: str) -> tuple[int, int, str]:
    privacy = sum(1 for s in specs if s[3])
    passage = len(specs) - privacy
    extra = ""
    if passage and not any(s[3] for s in specs) and _DOOR_PRIVACY_RE.search(job or ""):
        extra = "confirm privacy count for bath / bed doors"
    elif passage and len(specs) > 2 and not privacy:
        extra = "confirm privacy count for bath / bed doors"
    return privacy, passage, extra


CASING_HOLD_NAME = "Door casing (existing doors)"
CASING_HOLD_NOTE = "HOLD — casing named; no casing lf or door count. Give the lf or the doors."
EXTERIOR_DOOR_ROW_NAME = "Exterior prehung entry door"
EXTERIOR_DOOR_ROW_NOTE = (
    "HOLD — no exterior door SKU in the book (rate card: door unit by owner). "
    "Size, swing, and style picked on the job. Not the interior Colonist."
)


def _interior_door_job(job: str) -> tuple[Optional[str], int]:
    """: (text for the interior-door reads, exterior doors to install).

 The text is None when the only door asked is the exterior / entry door.
 """
    try:
        import pricing_engine as _pe
    except ImportError:  # pragma: no cover
        return job, 0
    return _pe._interior_door_text(job), _pe.exterior_door_install_count(job)


_INTERIOR_DOOR_ASK = re.compile(
    r"\b(?:install(?:ing)?|hang(?:ing)?|replac(?:e|ing)|new)\s+(?:\d+\s+|the\s+|all\s+(?:the\s+)?)?"
    r"(?:new\s+)?(?:interior\s+|pre[-\s]?hung\s+)?doors?\b"
    r"(?!\s+(?:casings?|trim|frames?|jambs?|knobs?|levers?|locksets?|handles?|hardware|hinges?|stops?|bumpers?|slabs?))",
    re.I,
)


_CASING_OBJECT_DOORS = re.compile(
    r"\b(?:door\s+)?(?:casings?|trim)\s+(?:on|for|around|at)\s+(?:the\s+|all\s+(?:the\s+)?)?"
    r"(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)?\s*(?:interior\s+)?doors?\b",
    re.I,
)
_STATED_DOOR_COUNT = re.compile(
    r"\b(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\s+"
    r"(?:new\s+)?(?:interior\s+|pre[-\s]?hung\s+|hollow\s+|6[-\s]panel\s+)*doors?\b"
    r"(?!\s+(?:casings?|trim|frames?|jambs?|knobs?|levers?|locksets?|handles?|hardware|hinges?|stops?|slabs?))",
)


# paint / prime / stain, then (within the clause, before any install / hang / replace / new / then)
# a counted door: that count is the painted doors.
_PAINTED_DOOR_COUNT = re.compile(
    r"\b(?:paint(?:s|ed|ing)?|prime|primed|priming|stain(?:s|ed|ing)?)\b"
    r"(?:(?!\b(?:install(?:ing)?|hang(?:ing)?|replac(?:e|ing)|new|then|pre[-\s]?hung)\b)[^.;\n]){0,40}?"
    r"\b(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\s+"
    r"(?:(?:interior|hollow|6[-\s]panel|closet|louvr?e[rd]?|louvered)\s+)*doors?\b",
    re.I,
)


def _close_in_interior_door_ask(job: str) -> bool:
    """interior doors are asked when install / hang / replace / new names doors.

 Door trim, casing, frames, jambs, and hardware are not doors. An entry / front / exterior door
 is the exterior entry-door rule, never the interior 6-door allowance. A painted door
 is an existing door.
 """
    try:
        import pricing_engine as _pe
        text = _pe.strip_exterior_door_words(job or "")
    except ImportError:  # pragma: no cover
        text = job or ""
    if _INTERIOR_DOOR_ASK.search(text) or installing_prehung_doors(text):
        return True
    # A stated door count is the door ask ("Close-in the house with 8 doors", "2 prehung doors"),
    # unless the doors are only the object of casing / trim ("casing on 8 doors").
    text = _CASING_OBJECT_DOORS.sub(" ", text)
    # A painted door is an existing door: a door count that is the object of paint / prime / stain
    # ("Paint 4 doors.", "paint the walls and 4 doors") is not a door ask. Paint that names other
    # surfaces ("with 8 doors and paint the walls") keeps the count.
    text = _PAINTED_DOOR_COUNT.sub(" ", text)
    return bool(_STATED_DOOR_COUNT.search(_JC_SIZE_PAIR.sub(" ", text.lower())))


def _names_entry_door(job: str) -> bool:
    """An exterior / entry / front door is named and not refused (pricing_engine words)."""
    try:
        from pricing_engine import _EXTERIOR_DOOR_RE, _EXTERIOR_DOOR_REFUSED
    except ImportError:  # pragma: no cover
        return bool(re.search(r"\b(?:exterior|entry|front)\s+doors?\b", job or "", re.I))
    return bool(_EXTERIOR_DOOR_RE.search(job or "")) and not _EXTERIOR_DOOR_REFUSED.search(job or "")


def _add_exterior_door_rows(lines: list, catalog: dict, scope: "Scope") -> None:
    """: exterior / entry door install kit and the name-only HOLD row (no book SKU)."""
    ext_install = _interior_door_job(scope.raw or "")[1]
    # (2026-11-16): the kit follows an entry / exterior / front door a card can bill (the
    # install count, or the Full home entry-door line on "exterior door" with no verb). A
    # garage door is no card line: "Garage door 16x7" names an opening, so no kit.
    if ext_install or _names_entry_door(scope.raw or ""):
        _add(lines, catalog, "shims", 1)
        _add(lines, catalog, "great-stuff", 1)
        _add(lines, catalog, "drip-cap", 1)
        _add(lines, catalog, "pl-door", 1)
    if ext_install:
        #no exterior prehung door in the book. Card: door unit by owner. Never a Colonist.
        _name_only(lines, ext_install, EXTERIOR_DOOR_ROW_NAME, EXTERIOR_DOOR_ROW_NOTE)


def _add_prehung_doors(lines: list, catalog: dict, job: str, door_count: int, pad: bool = True) -> int:
    """Colonist prehung rows + one knob per door. Owner-supplied doors keep no door row."""
    specs = _parse_door_specs_detailed(job, door_count)
    if pad:
        default_privacy = bool(_DOOR_PRIVACY_RE.search(job or "")) and not _DOOR_OTHER_ROOM_RE.search(job or "")
        while len(specs) < door_count:
            specs.append((30, "lh", "confirm size and hand", default_privacy and not specs))
    if door_count and len(specs) > door_count:
        specs = specs[:door_count]
    if not specs:
        return 0
    if _door_owner_supplied(job):
        # Owner-supplied: no door row and no knob row. 'confirm hardware' is an assumption line.
        return len(specs)
    _add_door_rows(lines, catalog, specs, job)
    privacy, passage, extra = _door_knob_split(specs, job)
    _add_door_knobs(lines, catalog, privacy, passage, extra)
    return len(specs)


def _add_close_in_doors(lines: list, catalog: dict, scope: "Scope", job: str) -> int:
    """Add Colonist prehung doors from prompt sizes; default 30x80 LH."""
    doors = scope.doors or (6 if re.search(r"\bdoor", job) else 0)
    if doors <= 0 and not re.search(r"\bdoor", job):
        return 0
    if doors <= 0:
        doors = 6
    specs = _parse_door_specs_detailed(job, doors)
    # If parser found fewer than door count (e.g. one size mentioned once), pad with 30 LH
    # If parser over-counted from noise, trim to door count when scope.doors was explicit
    if not scope.doors:
        doors = max(doors, len(specs))
    return _add_prehung_doors(lines, catalog, job, doors)



OPEN_CLOSE_SCOPE_HOLD_NAME = "Open-and-close patch materials"
OPEN_CLOSE_SCOPE_HOLD_NOTE = "HOLD — scope needed: the openings or patch sf to close after systems."
_HOLE_COUNT = re.compile(
    r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\s+"
    r"(?:(?:small|little|tiny|nail|drywall)\s+)*holes?\b",
    re.I,
)
_NOT_PATCH_ONLY = re.compile(
    r"open[\s-]?and[\s-]?close|after\s+(?:the\s+)?(?:systems|mep|rough)|\brough\b|re-?wire|re-?pipe|"
    r"where\s+opened|\bsheet\s*rock\s+(?:the\s+)?(?:walls?|ceilings?)|\bhang\b",
    re.I,
)


def _patch_only_hole_count(job: str) -> int:
    """A patch-only visit: a stated small-hole count and no open-and-close / systems scope."""
    m = _HOLE_COUNT.search(job or "")
    if not m or _NOT_PATCH_ONLY.search(job or "") or not re.search(r"\bpatch", job or "", re.I):
        return 0
    raw = m.group(1).lower()
    return int(raw) if raw.isdigit() else _JC_NUMBER_WORDS.get(raw, 1)


def _add_small_hole_kit(lines: list, catalog: dict, job: str, holes: int) -> list:
    """Patch-only visit: sized from the hole count, not a whole-house patch allowance.

 One 4x8 sheet covers up to 8 small holes; one bag of setting mud, one roll of tape, one box of
 screws. No zipper wall, no corner bead (no corners named), no full-room plastic beyond one pack.
 """
    sheets = max(1, _ceil(holes / 8.0))
    note = f"patch-only visit: {holes} small hole(s), 1 sheet per up to 8 holes"
    _add_id(lines, catalog, "drywall-12-4x8", sheets, note)
    _add_id(lines, catalog, "easy-sand-5", 1, "patch mud")
    _add_id(lines, catalog, "fiba-tape", 1)
    _add_id(lines, catalog, "dw-screw-6-114", 1)
    _add_id(lines, catalog, "plastic-hdx-9x12-3pk", 1, "Dust-control plastic.")
    _name_only(lines, 1, "Painters caulk / patch sanding supplies", "Name-only")
    return lines

def _open_close_explicit_hang(job: str) -> tuple:
    """: an open-and-close that explicitly asks to hang rock, with the quote's area.

 Same trigger as the quote's hang line (pricing_engine._job_wants_hang_sheetrock). A bare
 open-and-close, or patch-only wording, is (None, "").
 """
    try:
        import pricing_engine as _pe
        if not _pe._job_wants_hang_sheetrock(job):
            return None, ""
    except Exception:
        return None, ""
    return _quote_rock_geometry(job)


def _build_open_and_close_materials(scope: Scope, book: dict) -> list[Line]:
    """Patch/cover after MEP — small rock/mud/tape pack, no full-house batts or doors."""
    catalog = _by_id(book)
    lines: list[Line] = []
    living, _stories = _systems_living_and_stories(scope)
    raw = scope.raw or ""
    try:
        import scope_flags as _sf_oc
        bare = _sf_oc.bare_open_and_close(raw)
    except Exception:
        bare = False
    if bare:
        # no scope beyond the size -> HOLD and ask. No default package, no hang.
        _name_only(lines, 1, OPEN_CLOSE_SCOPE_HOLD_NAME, OPEN_CLOSE_SCOPE_HOLD_NOTE)
        return lines
    holes = _patch_only_hole_count(raw)
    if holes and not stated_patch_sf(raw):
        return _add_small_hole_kit(lines, catalog, raw, holes)
    patch_sf = stated_patch_sf(scope.raw or "")
    hang_sf, hang_note = _open_close_explicit_hang(scope.raw or "")
    if hang_sf and not patch_sf:
        # 18c: the job explicitly asks to sheetrock walls / ceilings. Shop rock follows the
        # quote's hang line area, and primer is the itemized KILZ 5 gal at 1 pail per 1,500 sf
        # ( P3, ). Open-and-close alone never adds a whole-house hang.
        waste = float((book.get("rules") or {}).get("waste_sheet_goods") or 0.15)
        sheets = max(1, _waste(hang_sf / 32.0, waste))
        note = f"~{hang_sf:g} sf stated sheetrock scope, same area as the quote ({hang_note}) + {waste:.0%} waste"
        if re.search(r"\bprim(?:e|er|ing)\b", scope.raw or "", re.I):
            _add_kilz_primer(lines, catalog, hang_sf, "drywall primer")
    elif patch_sf:
        # Stated patch area wins: sheets = sf / 32 plus sheet-goods waste.
        waste = float((book.get("rules") or {}).get("waste_sheet_goods") or 0.15)
        sheets = max(1, _waste(patch_sf / 32.0, waste))
        note = f"~{patch_sf:g} sf stated patch area — not full hang"
    else:
        # Rough patch allowance: ~8–12% of a full hang, floored for small jobs
        sheets = max(8, min(40, _ceil(living / 80.0)))  # ~15 sheets on 1242 sf
        note = "patch where opened for systems — not full hang"
    _add_id(lines, catalog, "drywall-12-4x8", sheets, note)
    _add_id(lines, catalog, "easy-sand-5", max(2, _ceil(sheets / 6)))
    _add_id(lines, catalog, "plus3-ready-mix", max(1, _ceil(sheets / 15)), "patch mud")
    _add_id(lines, catalog, "fiba-tape", max(1, _ceil(sheets / 10)))
    _add_id(lines, catalog, "corner-bead-8", max(2, _ceil(sheets / 8)), "only if corners opened")
    _add_id(lines, catalog, "dw-screw-6-114", max(1, _ceil(sheets / 15)))
    _add_id(lines, catalog, "plastic-hdx-9x12-3pk", 1, "Dust-control plastic.")
    _name_only(lines, 1, "Zipper walls / dust-control doors", "Name-only. No zipper-wall SKU in book.")
    _name_only(lines, 1, "Painters caulk / patch sanding supplies", "Name-only")
    if re.search(r"\binsulat", (scope.raw or "").lower()) and not re.search(
        r"no\s+(?:full[\s-]?house\s+)?insulat|without\s+insulat",
        (scope.raw or "").lower(),
    ):
        _add_id(lines, catalog, "r15-batt", max(6, _ceil(living / 400.0)), "patch batts in opened bays only")
    return lines


# flooring comes from local supplier, not Home Depot. 10% flooring
# waste. Name-only until a style is picked on the job. Reference prices are notes only.
FLOORING_WASTE = 0.10
#, his 2026-11-14 profile, and ("fix the paint rule to be consistent"):
# primer is one coat at printed coverage + 10% waste, rounded up to whole gallons, and the
# 5 gal pail only when it is cheaper than the 1 gal cans needed. This replaces the
# 2026-11-08 "1 pail per 1,500 sf" rule, which bought a $N pail where two $N cans cover.
# Printed coverage: KILZ PVA "up to 400 sq ft/gal" (KILZ/HD page); Ed confirmed 400 sf/gal (2026-11-14).
KILZ_PRINTED_SF_PER_GAL = 400.0
PRIMER_WASTE = 0.10
KILZ_1GAL = "paint-kilz-pva-primer-1gal"
KILZ_5GAL = "paint-kilz-pva-primer-5gal"


def kilz_gallons(primed_sf: float) -> int:
    """Whole gallons of KILZ PVA for one coat on primed_sf, +10% waste. At least 1."""
    return max(1, _ceil(float(primed_sf or 0) * (1.0 + PRIMER_WASTE) / KILZ_PRINTED_SF_PER_GAL))


def kilz_containers(catalog: dict, gallons: int) -> list[tuple[str, int]]:
    """Cheapest 1 gal / 5 gal mix covering gallons, from book prices (shop_materials.pack_choice)."""
    import shop_materials

    one, five = catalog.get(KILZ_1GAL), catalog.get(KILZ_5GAL)
    if not one:
        return [(KILZ_5GAL, max(1, _ceil(gallons / 5.0)))] if five else []
    small = dict(one, pack_family="coating:kilz-pva", pack_count=one.get("container_gallons", 1))
    bulk = dict(five, pack_family="coating:kilz-pva", pack_count=five.get("container_gallons", 5)) if five else None
    try:
        picks = shop_materials.pack_choice(gallons, small, bulk)
    except ValueError:
        return [(KILZ_1GAL, int(gallons))]
    return [(item["id"], int(n)) for item, n in picks]


# Ed (2026-11-14): kitchen Shop PL Premium is 1 tube unless 20 cabinets or more.
PL_PREMIUM_TWO_TUBE_CABINETS = 20


_KITCHEN_BUILD_RE = re.compile(
    r"\bcab(?:inet|net)s?\b(?![\s-]+mount(?:ed)?\b)|\bcab(?:inet)?\s+boxes\b|\b\d+\s*(?:bx|boxes)\b|"
    r"\bhang\s*(?:&|and|n)\s*set\b|\bremodel\w*|\brenovat\w*|\breno\b|\bredo\b|\brehab\w*|\bgut\b",
    re.I,
)


def kitchen_cabinets_or_remodel(job: str) -> bool:
    """the word "kitchen" alone buys no shims, PL Premium or framing nails. Cabinets or a remodel do.

 "Paint the kitchen" and "Install kitchen faucet" get none. "Hang 12 cabinets", "kitchen remodel", "gut the
 kitchen" keep them. A cabinet-mount oven is an appliance, not cabinet work.
 """
    return bool(_KITCHEN_BUILD_RE.search(job or ""))


def kitchen_cabinet_count(job: str) -> int:
    """Stated cabinet count: a total ("24 cabinet boxes", "24 bx", "twenty four boxes"), else
 wall + base + tall. Reads the job_reader-normalized text, the same count the kitchen tier uses;
 an oven size ("24 x 39 cabinet mount oven") is not a cabinet count."""
    try:
        import pricing_engine as _pe
    except ImportError:  # pragma: no cover
        return 0
    text = _formula_job_text(job or "")
    total = _pe._kitchen_total_boxes(text)
    if total:
        return int(total)
    counts = _pe._kitchen_box_counts(text)
    return int(counts.get("wall", 0) + counts.get("base", 0) + counts.get("tall", 0))


def pl_premium_tubes(cabinets: int) -> int:
    """1 pl-prem-10 tube; 2 when the job states 20 or more cabinets."""
    return 2 if int(cabinets or 0) >= PL_PREMIUM_TWO_TUBE_CABINETS else 1


def _add_kilz_primer(lines: list, catalog: dict, primed_sf: float, why: str) -> None:
    gal = kilz_gallons(primed_sf)
    note = (f"{why}: {float(primed_sf or 0):g} sf primed, 1 coat + 10% / {KILZ_PRINTED_SF_PER_GAL:g} sf/gal = "
            f"{gal} gal. 5 gal only when cheaper. Single Shop primer (KILZ).")
    for sku, qty in kilz_containers(catalog, gal):
        _add_id(lines, catalog, sku, qty, note)
FLOORING_STORE = "local supplier"
LVP_ROW_NAME = "LVP flooring — local supplier NuCore rigid-core LVP (6.5mm, cork pad)"
LLP_ROW_NAME = "LLP flooring — local supplier AquaGuard Performance waterproof laminate"
FLOORING_REFERENCE_NOTE = "sample web reference, not store-confirmed"
TRANSITION_ROW_NAME = (
    "Schluter Vinpro metal transition (reducer / T-mold / end cap; flooring slides into or "
    "under the track) - local supplier"
)
# Brand-match keywords ("Add Schluter as a brand"): these words in the scope
# map to the transition row even when no LVP or LLP is named.
TRANSITION_BRAND_WORDS = re.compile(
    r"\bschluter\b|\bvinpro\b|\btransition\s+strips?\b|\bschluter\s+transitions?\b", re.I
)
_LLP_WORD = re.compile(
    r"\bllp\b|\baqua\s*guard\b|\blaminate\s+(?:floor(?:ing)?|planks?)\b|"
    r"\blaminate\b(?!\s+(?:counter|countertop|top|cabinet|door|shel))",
    re.I,
)
_LLP_SF = re.compile(
    r"(?:\bllp\b|\baqua\s*guard\b|\blaminate\b)(?:\s+(?:flooring|floor|planks?))?[^.;\d]{0,16}?"
    r"(\d[\d,]*(?:\.\d+)?)\s*(?:sf|sq\.?\s*ft|square\s+feet)\b"
    r"|(\d[\d,]*(?:\.\d+)?)\s*(?:sf|sq\.?\s*ft|square\s+feet)\s+(?:of\s+)?(?:llp|aqua\s*guard|laminate)\b",
    re.I,
)


def _flooring_sf_note(sf: Optional[float], basis: str = "stated") -> str:
    if not sf:
        return "sf not stated — measure on site, add 10% waste"
    return f"{sf:g} sf {basis} + 10% waste = {_ceil(sf * (1.0 + FLOORING_WASTE)):g} sf"


def _lvp_room_area(scope: "Scope") -> Optional[tuple]:
    """(sf, basis) for LVP with no stated sf: the stated room(s), never a living-sf default.

 One room is its floor. Two or more stated rooms are their sum, so the first room is never
 claimed as the whole floor. A stated living sf gives None (living path).
 """
    raw = scope.raw or ""
    # Two or more sized rooms named by the LVP ask come first, as on the board: a bare "244 sf"
    # beside the rooms ("… and bedroom, 244 sf.") is not a living-sf floor (2026-11-11).
    try:
        import pricing_engine as _pe_rooms
        multi = _pe_rooms.lvp_room_area_typed(raw)  # Shop reads the job as typed (2026-11-12)
    except ImportError:  # pragma: no cover
        multi = None
    if multi:
        return float(multi[0]), str(multi[1])
    try:
        house_rooms = _pe_rooms.lvp_house_sized_rooms_sf(raw)
    except Exception:  # pragma: no cover
        house_rooms = None
    if house_rooms:
        return float(house_rooms[0]), str(house_rooms[1])  #, 9:47 PM, answer 6
    try:
        thru = _pe_rooms._lvp_house_throughout_sf(raw)
    except Exception:  # pragma: no cover
        thru = None
    if thru:
        return float(thru), f"the house ({float(thru):g} sf), LVP throughout"  #, 8:36 PM
    if _living_is_stated(raw):
        # the ask names one sized room ("1200 sf house. Bedroom 12' x 12'. Install LVP
        # in the bedroom.") — that room, as the board bills on both cards.
        try:
            one = _pe_rooms._lvp_named_sized_room(raw)
        except Exception:  # pragma: no cover
            one = None
        if one:
            return float(one[1]), f"the {one[0]} ({float(one[1]):g} sf)"
        return None
    if scope.width and scope.length and not _pe_rooms._size_is_opening_only(raw):
        # a door / window opening size is never the LVP floor (review of 97298c8, item 9)
        return float(scope.width) * float(scope.length), f"room floor ({float(scope.width):g}x{float(scope.length):g})"
    # One sized room the scope reader does not size ("Bedroom 10 by 10.", "Kitchen approximately
    # 12x12.") is that room, as the board reads it (review 2026-11-14).
    try:
        rooms = _pe_rooms._sized_rooms(_pe_rooms.lvp_room_text(raw))
    except Exception:  # pragma: no cover
        rooms = []
    if len(rooms) == 1 and rooms[0][1]:
        return float(rooms[0][1]), f"for the {_pe_rooms.lvp_room_label(rooms[0][0])}"
    return None


FLOORING_OWNER_RE = re.compile(
    r"\b(?:owner|customer|client|homeowner|they|ho)\b[^.;\n]{0,40}?\b(?:bought|buys?|suppl\w*|provid\w*|furnish\w*|has|have|picked\s+up)\b"
    r"[^.;\n]{0,30}?\b(?:flooring|floors?|lvp|lvt|planks?|vinyl)\b|"
    r"\b(?:flooring|floors?|lvp|lvt|planks?)\b[^.;\n]{0,30}?\b(?:owner|customer|client|homeowner)[-\s]+(?:supplied|provided|bought|furnished)\b|"
    r"\b(?:owner|customer|client|homeowner)[-\s]+(?:supplied|provided|bought|furnished)\s+(?:\w+\s+){0,2}(?:flooring|lvp|lvt|planks?)\b",
    re.I,
)
FLOORING_OWNER_NOTE = "Owner supplied — do not buy. Install only:"


def _add_flooring_name_only(lines: list, job: str, room: Optional[tuple] = None) -> bool:
    """Named LVP / LLP as name-only local supplier rows (no book case size, no price).

 `room` is (sf, basis) from _lvp_room_area. With no LVP sf stated, LVP is that area, the same
 area the quote bills (Ed's 76 lf basement, 2026-11-11). A stated LVP sf wins.
 """
    added = False
    lvp_sf = stated_lvp_sf(job)
    try:
        import pricing_engine as _pe_big
        if _pe_big.room_larger_than_house(job):
            lvp_sf = None  # (9:47 PM, answer 8): held on the board, not bought
    except Exception:  # pragma: no cover
        pass
    if lvp_sf:
        # A stated area inside a held "both rooms" sentence (Rule A) is not bought: the
        # board holds it (review 2026-11-14, seventh pass).
        try:
            import pricing_engine as _pe_held
            if _pe_held.lvp_both_rooms_held(job):
                rest = " ".join(p for p in re.split(r"(?<=[.;!?\n])", job or "")
                                if not re.search(r"(?i)\bboth\s+(?:of\s+the\s+)?rooms\b|\bthe\s+two\s+rooms\b", p))
                lvp_sf = stated_lvp_sf(rest)
        except Exception:  # pragma: no cover
            pass
    asks_lvp = bool(lvp_sf) or (_scope_flags_wants_lvp(job))
    lvp_basis = "stated"
    if asks_lvp and not lvp_sf and room and room[0]:
        lvp_sf, lvp_basis = float(room[0]), str(room[1])
    if asks_lvp:
        if FLOORING_OWNER_RE.search(job or ""):
            # (#91i): the owner bought the flooring. The row keeps the billed area for the install and
            # says not to buy it.
            _name_only(
                lines, 1, LVP_ROW_NAME,
                f"{FLOORING_OWNER_NOTE} {_flooring_sf_note(lvp_sf, lvp_basis)}.",
            )
        else:
            _name_only(
                lines, 1, LVP_ROW_NAME,
                f"{_flooring_sf_note(lvp_sf, lvp_basis)}. {FLOORING_STORE}. Product not locked; style picked on the job. "
                f"{FLOORING_REFERENCE_NOTE}.",
            )
        added = True
    if _LLP_WORD.search(job or "") and not re.search(r"\b(?:no|without)\s+(?:llp|laminate)\b", job or "", re.I):
        m = _LLP_SF.search(job or "")
        llp_sf = float((m.group(1) or m.group(2)).replace(",", "")) if m else None
        _name_only(
            lines, 1, LLP_ROW_NAME,
            f"{_flooring_sf_note(llp_sf)}. local supplier, Aquaguard preferred for LLP, product not locked. "
            f"{FLOORING_REFERENCE_NOTE}.",
        )
        added = True
    return added


def _scope_flags_wants_lvp(job: str) -> bool:
    try:
        import scope_flags
        return bool(scope_flags.parse_scope_flags(job or "").wants_lvp)
    except Exception:
        return False


def _transition_count(job: str) -> int:
    """Stated doorway / transition / threshold count. Sizes (30x80) are never counts."""
    text = _JC_SIZE_PAIR.sub(" ", (job or "").lower())
    m = re.search(
        r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\s+"
        r"(?:\w+\s+)?(?:doorways?|transitions?|thresholds?)\b",
        text,
    )
    if not m:
        return 0
    raw = m.group(1)
    return int(raw) if raw.isdigit() else _JC_NUMBER_WORDS[raw]


def _add_transition_name_only(lines: list, job: str) -> None:
    if _tile_edge_only(job):
        _name_only(lines, 1, TILE_EDGE_ROW_NAME, TILE_EDGE_NOTE)
        return
    n = _transition_count(job)
    if n:
        _name_only(lines, n, TRANSITION_ROW_NAME, "Stated count. Name-only, no price.")
    else:
        _name_only(lines, 1, TRANSITION_ROW_NAME, "count transitions on site")


def _close_in_names_insulation(job: str) -> bool:
    """Insulation is named: insulate / insulation / batts / R-value. 'No insulation' is not."""
    text = job or ""
    if re.search(r"\b(?:no|without|skip)\s+(?:\w+\s+){0,2}insulat", text, re.I):
        return False
    return bool(re.search(r"\binsulat|\bbatts?\b|\br-?\s*(?:11|13|15|19|21|30|38)\b", text, re.I))


def _living_is_stated(job: str) -> bool:
    """The job types a living sf (the 1,200 default is not stated)."""
    try:
        return _pe_living_sf(job) is not None
    except Exception:
        return False


def _quote_rock_geometry(job: str) -> tuple:
    """: the quote's sheetrock area for this job text, or (None, "") when it states none."""
    try:
        import pricing_engine as _pe
        sf, note = _pe._sheetrock_surface_sf(job)
    except Exception:
        return None, ""
    return (float(sf), note) if sf else (None, "")


def _build_close_in_materials(scope: Scope, book: dict) -> list[Line]:
    """Full close-in: insulation, drywall hang/tape/mud, trim, cement board. No rough MEP."""
    catalog = _by_id(book)
    lines: list[Line] = []
    job = (scope.raw or "").lower()
    living, stories = _systems_living_and_stories(scope)
    waste = float((book.get("rules") or {}).get("waste_sheet_goods") or 0.15)
    # A stated hang area wins. Whole-house allowance only when none is stated.
    stated_rock = stated_drywall_sf(scope.raw or "")
    rock_hold = False
    if stated_rock:
        rock_sf = stated_rock
        sheets = _waste(rock_sf / 32.0, waste)
        rock_note = f"~{rock_sf:g} sf stated rock"
    else:
        geom_sf, geom_note = _quote_rock_geometry(scope.raw or "")
        if geom_sf and not _living_is_stated(scope.raw or ""):
            #no living sf, but the job states the room or wall geometry. Use the quote's
            # own area (pricing_engine._sheetrock_surface_sf), not the 1,200 sf default.
            rock_sf = geom_sf
            stated_rock = geom_sf  # scale the sheet-goods allowances from this area, not whole-house
            sheets = max(1, _waste(rock_sf / 32.0, waste))
            rock_note = f"~{rock_sf:g} sf rock, same area as the quote ({geom_note}) + {waste:.0%} waste"
        elif not _living_is_stated(scope.raw or ""):
            #no drywall sf, no room geometry and no living sf. HOLD the drywall
            # and ask for the area, the way framing HOLDs with no wall length. Never the 1,200 sf default.
            rock_hold = True
            rock_sf, sheets, rock_note = 0.0, 0, DRYWALL_HOLD_NOTE
        else:
            # "lock 3.5 for both": same living x 3.5 (height-adjusted) as the quote.
            # 3.5 is surface with no waste in it, so the book's sheet-goods waste is applied once.
            factor = _pe_drywall_factor(scope.raw or "") if _pe_drywall_factor else 3.5
            rock_sf = living * factor
            sheets = max(20, _waste(rock_sf / 32.0, waste))
            rock_note = f"~{rock_sf:.0f} sf rock allowance (living × {factor:g}, same as quote) + {waste:.0%} waste"
    wall_sf = living * 2.0
    insul_basis = ""
    stated_insul = stated_insulation_sf(scope.raw or "")
    if stated_insul:
        wall_sf = stated_insul
    elif not _living_is_stated(scope.raw or ""):
        # No insulation sf and no living sf (miss #31): size batts from the stated room, not the
        # 1,200 sf default. A framed-wall length never sizes insulation (test_td_followup).
        height = float(scope.height or 8.0)
        if scope.width and scope.length:
            perim = 2.0 * (float(scope.width) + float(scope.length))
            wall_sf = perim * height
            insul_basis = f"~{wall_sf:g} sf wall ({perim:g} lf room perimeter × {height:g} ft)"

    # Insulation only when the job names it.
    if _close_in_names_insulation(job):
        has_r30 = bool(re.search(r"\br-?\s*30\b|\battic\b|\bunfaced\b|\b(?:floor|ceiling)\s+insulat", job))
        wall_insul_asked = (
            not has_r30
            or bool(re.search(
                r"\br-?\s*(?:11|13|15|19|21)\b|"
                r"\b(?:exterior|interior|perimeter|basement|stud)\s+walls?\b|"
                r"\binsulat\w*\s+(?:the\s+)?(?:exterior\s+|interior\s+|basement\s+)?walls?\b|"
                r"\bwalls?\s+(?:batt|insulat|(?:and|&)\s+(?:attic|ceiling|floor))",
                job,
            ))
        )
        if wall_insul_asked:
            if re.search(r"\br-?\s*13\b", job) and "r13-roll" in catalog:
                # Knauf R-13 15 in x 32 ft roll = 40 sf
                rolls = max(1, _waste(wall_sf / 40.0, waste))
                basis = f"{wall_sf:g} sf stated" if stated_insul else (insul_basis or f"~{wall_sf:.0f} sf wall allowance @ living {living:.0f}")
                _add_id(lines, catalog, "r13-roll", rolls, f"R-13 named · {basis}")
            else:
                # One r15-batt unit covers 67.81 sf (book coverage_sf). Units = ceil(sf / coverage).
                cover = float((catalog.get("r15-batt") or {}).get("coverage_sf") or 67.81)
                units = max(1, _ceil(wall_sf / cover))
                basis = f"{wall_sf:g} sf stated" if stated_insul else (insul_basis or f"~{wall_sf:.0f} sf wall allowance @ living {living:.0f}")
                _add_id(lines, catalog, "r15-batt", units, f"{basis} · {cover:g} sf per unit")
        if has_r30:
            _add_id(
                lines, catalog, "insul-knauf-r30-unfaced-roll", 1,
                "Unfaced attic / floor. Confirm R-value on site. Qty 1 roll.",
            )

    # Drywall hang + tape/mud
    if rock_hold:
        # The HOLD row stands for the sheets and their mud, tape, bead, screws and primer.
        _name_only(lines, 1, DRYWALL_HOLD_NAME, DRYWALL_HOLD_NOTE)
    else:
        _add_id(lines, catalog, "drywall-12-4x8", sheets, rock_note)
        if re.search(r"\bbath|\bwet|\bmold", job):
            _add_id(lines, catalog, "drywall-mold-4x8", max(4, _ceil(sheets * 0.1)), "wet areas")
        # Whole-house floors apply to the allowance only; a stated area scales from its sheets.
        whole = not stated_rock
        _add_id(lines, catalog, "easy-sand-5", max(4 if whole else 1, _ceil(sheets / 8)))
        _add_id(lines, catalog, "plus3-ready-mix", max(2 if whole else 1, _ceil(sheets / 25)), "topping / embed")
        _add_id(lines, catalog, "fiba-tape", max(2 if whole else 1, _ceil(sheets / 10)))
        _add_id(lines, catalog, "corner-bead-8", max(12 if whole else 1, _ceil(sheets / 8)))
        _add_id(lines, catalog, "dw-screw-6-114", max(3 if whole else 1, _ceil(sheets / 15)), "1 lb boxes")
        # P3 (Ed: "Kilz i guess"): KILZ PVA is the single Shop primer. Existing book item and
        # price. Primed area = the stated rock sf, or living x 3.5 (the shared drywall factor).
        _add_kilz_primer(lines, catalog, rock_sf, "drywall primer")

    # Named wall framing with a stated length: same studs/plates/PT/Tapcons as the general path.
    frame_lf = stated_frame_lf(scope.raw or "")
    if frame_lf:
        _add_wall_framing(lines, catalog, scope, frame_lf, scope.floor_sf)

    # Named LVP / LLP: local supplier name-only rows, 10% waste, plus a Schluter
    # Vinpro transition row. Schluter / Vinpro / transition strip words add the transition row too.
    has_floor = _add_flooring_name_only(lines, scope.raw or "", _lvp_room_area(scope))
    if has_floor or TRANSITION_BRAND_WORDS.search(scope.raw or ""):
        _add_transition_name_only(lines, scope.raw or "")

    # Cement board when tile / bath / wet called out
    if re.search(r"\btile\b|\bcement\s*board\b|\bhardie\b|\bbacker\b|\bshower\b|\bbath", job):
        _add_id(lines, catalog, "hardie-3x5", max(6, _ceil(living / 400.0)), "wet walls / floor underlayment — confirm count")
        _add_id(lines, catalog, "cbu-screw-158", 2)
        _add_id(lines, catalog, "hardieblade", 1)

    # Trim / doors (Close-in hang; paint later)
    if scope.baseboard or re.search(r"\btrim\b|\bbaseboards?\b", job):
        # Rough lf: perimeter-ish from living
        stated_base = _pe_base_lf(scope.raw or "") if _pe_base_lf else None
        room_perim = (
            2.0 * (float(scope.width) + float(scope.length))
            if scope.width and scope.length and not _living_is_stated(scope.raw or "") else 0.0
        )
        if stated_base:
            base_lf = float(stated_base)
            base_note = f"{base_lf:g} lf stated base"
        elif room_perim:
            # No base lf stated: the stated room's perimeter, not the 1,200 sf default. A framed-wall
            # length never sizes base (test_td_followup).
            base_lf = room_perim
            base_note = f"{base_lf:g} lf base from the {scope.width:g}x{scope.length:g} room perimeter"
        else:
            perim = 2 * (living / max(stories, 1.0)) ** 0.5 * 4  # crude
            base_lf = max(80.0, perim * stories * 0.85)
            base_note = f"~{base_lf:.0f} lf base allowance"
        packs = max(1, _ceil((base_lf * (1.0 + waste)) / 120.0))
        _add_id(lines, catalog, "base-propack-l623", packs, base_note)
    # the 6-door interior allowance needs an interior door ask (install / hang /
    # replace / new doors). Trim- or casing-only asks and painted doors are existing doors. An
    # entry / front door is the exterior entry-door rule, not this allowance.
    door_ask = _close_in_interior_door_ask(scope.raw or "")
    doors = (scope.doors or 6) if door_ask else 0
    if not doors and re.search(r"\bcasing\b", job):
        # Casing for existing doors: a stated casing lf or door count, else a HOLD. No prehung.
        stated_casing = _pe_casing_lf(scope.raw or "") if _pe_casing_lf else None
        casing_lf = float(stated_casing) if stated_casing else float(scope.doors or 0) * 34
        if casing_lf:
            packs = max(1, _ceil((casing_lf * (1.0 + waste)) / 35.0))
            note = f"{casing_lf:g} lf stated casing" if stated_casing else f"{scope.doors} doors × 34 lf casing"
            _add_id(lines, catalog, "casing-propack-366", packs, note)
        else:
            _name_only(lines, 1, CASING_HOLD_NAME, CASING_HOLD_NOTE)
    _add_exterior_door_rows(lines, catalog, scope)
    if doors:
        stated_casing = _pe_casing_lf(scope.raw or "") if _pe_casing_lf else None
        casing_lf = float(stated_casing) if stated_casing else doors * 34
        packs = max(1, _ceil((casing_lf * (1.0 + waste)) / 35.0))
        casing_note = (
            f"{casing_lf:g} lf stated casing" if stated_casing else f"{doors} doors casing allowance"
        )
        _add_id(lines, catalog, "casing-propack-366", packs, casing_note)
        _add_id(lines, catalog, "shims", max(1, _ceil(doors / 6)))
        door_n = _add_close_in_doors(lines, catalog, scope, job)
        if door_n:
            doors = door_n

    if re.search(r"\bcabinet|\bvanit|\bcounter", job):
        _name_only(lines, 1, "Cabinets / vanities / tops", "Name-only — supply house or special order; not HD commodity")

    # HARD GATE note lines — never add Romex/PEX/panel on a close-in phase. A job that names its own
    # new outlets / switches / lights in the same text ("Run 1 20-amp breaker line with 6 outlets,
    # 2 3-way switches and 6 recessed lights") gets the same named-electric rows as the general
    # path, from stated counts and book items (Ed's 76 lf basement, 2026-11-11).
    if (
        scope.electrical
        and (scope.recs or scope.switches or scope.cans)
        and not re.search(r"\bclose[\s-]?in\b", job)
    ):
        stated_circuits = bool(_CIRCUIT_COUNT.search(scope.raw or "") or _BREAKER_LINE_COUNT.search(scope.raw or ""))
        drop_ceiling = bool(_paint_mat and _paint_mat.job_has_drop_ceiling(scope.raw or ""))
        _add_named_room_electrical(lines, catalog, scope, wire=not stated_circuits, wafers=not drop_ceiling)
    return lines


def _paint_names_ceilings(job: str) -> bool:
    """A clause names paint and ceilings. 'Ceiling light fixtures' or a ceiling fan is not a ceiling."""
    import paint_materials as _pm

    job = _pm.without_ceiling_height(job)  # "8 ft ceilings" is a height, not a ceiling
    for clause in re.split(r"[.;\n]", job or ""):
        if re.search(r"\bpaint|\bprime", clause, re.I) and re.search(
            r"\bceilings?\b(?!\s+(?:light|fan|fixture|tile|box))", clause, re.I
        ):
            return True
    return False


def _add_finish_trim_stock(lines: list, catalog: dict, scope: "Scope", book: dict) -> None:
    """Base packs from a stated baseboard lf; casing packs from a stated casing lf or 34 lf per door."""
    raw = scope.raw or ""
    waste = float((book.get("rules") or {}).get("waste_sheet_goods") or 0.15)
    base_lf = _pe_base_lf(raw) if _pe_base_lf else None
    if base_lf:
        packs = max(1, _ceil((float(base_lf) * (1.0 + waste)) / 120.0))
        _add_id(lines, catalog, "base-propack-l623", packs, f"{float(base_lf):g} lf stated base")
    if re.search(r"\bcasing\b", raw, re.I):
        casing_lf = _pe_casing_lf(raw) if _pe_casing_lf else None
        note = f"{float(casing_lf):g} lf stated casing" if casing_lf else ""
        if not casing_lf and scope.doors:
            casing_lf = scope.doors * 34
            note = f"{scope.doors} doors × 34 lf casing"
        if casing_lf:
            packs = max(1, _ceil((float(casing_lf) * (1.0 + waste)) / 35.0))
            _add_id(lines, catalog, "casing-propack-366", packs, note)


def _stated_named_count(job: str, pattern: str) -> int:
    """'2 vanity faucets' → 2 for pattern 'vanity faucets'. Number words count; sizes never."""
    text = _JC_SIZE_PAIR.sub(" ", (job or "").lower())
    m = re.search(
        r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\s+(?:new\s+)?" + pattern + r"\b",
        text,
    )
    if not m:
        return 0
    raw = m.group(1)
    return int(raw) if raw.isdigit() else _JC_NUMBER_WORDS[raw]


def _build_finish_materials(scope: Scope, book: dict) -> list[Line]:
    """Finish / trim-out: paint, devices, finish plumbing trim-out, registers, hardware. No hang rock / no rough MEP."""
    catalog = _by_id(book)
    lines: list[Line] = []
    job = (scope.raw or "").lower()
    living, stories = _systems_living_and_stories(scope)

    # Paint only when the job says paint. A finish list of doors and devices is not paint.
    if scope.paint:
        wall_gal = max(2, _ceil(living / 350.0))
        _name_only(lines, wall_gal, "SuperPaint (SW) — walls", "SW charge account. Tint at SW. Do not lock a color SKU.")
        _name_only(lines, max(1, _ceil(living / 1200.0)), "SuperPaint gloss white (SW) — trim", "SW charge account")
        # Ceiling paint only when ceilings are named (misses #28 rule).
        if _paint_names_ceilings(scope.raw or ""):
            _name_only(lines, max(1, _ceil(living / 800.0)), "ProMar (SW) — ceilings", "SW charge account")
        sku, qty, note = _caulk_line(_caulk_trim_lf(scope))
        _add_id(lines, catalog, sku, qty, note)
        _add_id(lines, catalog, "tape-scotchblue-2090-6pk", 1, "Blue painter's tape")
        _add_id(lines, catalog, "plastic-hdx-9x12-3pk", 1, "Drop cloth")
        # PVA only when the job says prime / primer / PVA (misses #7: one prime line).
        if re.search(r"\bprim(?:e|er|ing)\b|\bpva\b", scope.raw or "", re.I):
            primed = stated_drywall_sf(scope.raw or "") or living * (
                _pe_drywall_factor(scope.raw or "") if _pe_drywall_factor else 3.5)
            _add_kilz_primer(lines, catalog, primed, "only if Close-in skipped PVA")

    # Paint walls is not the device, faucet, and knob pack.
    if _narrow_paint_takeoff(scope.raw or ""):
        return lines

    # "Door casing on 8 doors" or knobs alone do not keep a prehung (casing rule).
    if scope.doors and installing_prehung_doors(scope.raw or ""):
        _add_close_in_doors(lines, catalog, scope, job)

    # finish devices only when named or the Finish electric package is on the board;
    # faucets / toilet supplies / stops only when named or the Finish plumbing package is.
    raw_text = scope.raw or ""
    try:
        import pricing_engine as _pe_pkg
        elec_pkg = _pe_pkg._job_asks_whole_finish_electric(raw_text)
        plumb_pkg = _pe_pkg._job_asks_whole_finish_plumbing(raw_text)
    except Exception:
        elec_pkg = plumb_pkg = False
    devices_named = bool(scope.recs or scope.switches or re.search(
        r"\boutlets?\b|\breceptacles?\b|\bswitch(?:es)?\b|\bgfci\b|\bgfis?\b|\bdevices?\b", job))
    if devices_named or elec_pkg:
        _add_finish_devices(lines, catalog, scope, job, living, elec_pkg=elec_pkg)
    _add_finish_lights_and_smoke(lines, catalog, scope, job, living, elec_pkg=elec_pkg)
    faucets_named = bool(re.search(r"\bfaucets?\b", job))
    counted = _toilet_set_count(raw_text)
    if plumb_pkg:
        # The finish plumbing package keeps its faucet allowance (2 lavatory + 1 kitchen, or the stated counts).
        lav_n = _stated_named_count(job, r"(?:vanity|lav(?:atory)?|bath(?:room)?)\s+(?:sink\s+)?faucets?")
        kit_n = _stated_named_count(job, r"kitchen\s+(?:sink\s+)?faucets?")
        _name_only(lines, lav_n or 2, "Lavatory faucet", "Finish trim — supply house or HD; confirm model")
        _name_only(lines, kit_n or 1, "Kitchen faucet", "Finish trim — confirm model")
    # A named faucet is left to _add_named_faucets (#91a): the kitchen, lavatory or tub faucet the
    # job names, not 2 lavatory faucets on a kitchen.
    # Tub/shower trim kit only when a tub or shower is named.
    if re.search(r"\btub\b|\bshower\b", job):
        _name_only(lines, 1, "Tub/shower trim kit", "Valve rough was systems/rough MEP; trim only here")
    if counted or plumb_pkg:
        toilets = max(1, counted) if counted else max(1, _ceil(living / 800.0))
        _name_only(lines, toilets, _TOILET_SUPPLY_NAME, _TOILET_SUPPLY_NOTE)
    if faucets_named or counted or plumb_pkg:
        _name_only(lines, 4, "Supply stop / escutcheon misc", "Finish")
    return _finish_tail(lines, catalog, scope, book, job)


def _add_finish_devices(
    lines: list, catalog: dict, scope: Scope, job: str, living: float, *, elec_pkg: bool = True
) -> None:
    # Finish electric — devices only (no NM coils / no panel)
    gfci_named = bool(re.search(r"\bgfci\b|\bgfis?\b", job))
    whole_devices = elec_pkg or bool(re.search(r"\bdevices?\b", job))
    if whole_devices:
        recs = scope.recs or max(12, _ceil(living / 100.0))
        switches = scope.switches or max(8, _ceil(living / 150.0))
        if scope.recs:
            #stated receptacles are the total. Code-required GFCI (bath/kitchen/laundry) is
            # counted inside them, not added on top, and flagged when the job did not name GFCI.
            gfci_n = min(recs, max(4, _ceil(recs * 0.15)))
            duplex_n = recs - gfci_n
            gfci_note = "Bath/kitchen/laundry" + (
                "" if gfci_named else f" — code-required, not named; counted inside the {recs} receptacles"
            )
        else:
            gfci_n = max(4, _ceil(recs * 0.15))
            duplex_n = recs
            gfci_note = "Bath/kitchen/laundry"
        three_n = max(2, _ceil(switches * 0.15))
    else:
        # Narrow named-device finish ask: only buy the named device types, never a whole-house backfill.
        _counts, (rec_n, gfci_n, switch_n, _lights) = _ours_elec_from_job(scope.raw)
        recs_named = bool(scope.recs or rec_n or re.search(r"\boutlets?\b|\breceptacles?\b", job))
        switches_named = bool(scope.switches or switch_n or re.search(r"\bswitch(?:es)?\b", job))
        duplex_n = rec_n or (scope.recs if (recs_named and not gfci_n) else (1 if (recs_named and not gfci_named) else 0))
        if gfci_named and not gfci_n:
            gfci_n = 1
        gfci_note = "Named GFCI receptacles"
        switches = switch_n or scope.switches or (1 if switches_named else 0)
        three_n = 0
        if _THREE_WAY_RE.search(job):
            try:
                from job_counts import stated_three_way
                three_n = int(stated_three_way(scope.raw or "").switches) or 1
            except Exception:
                three_n = 1
            if switches >= three_n and not re.search(r"\bsingle[-\s]?pole\b", job):
                switches = max(0, switches - three_n)
    if duplex_n:
        if whole_devices or duplex_n >= 10 or "electric-leviton-5320-w" not in catalog:
            _add_id(lines, catalog, "electric-leviton-5320-wmp", _ceil(duplex_n / 10.0), "Finish duplex. 10-pack.")
        else:
            _add_id(lines, catalog, "electric-leviton-5320-w", duplex_n, "Named duplex receptacles")
    if gfci_n:
        _add_id(lines, catalog, "electric-leviton-gfnt1-kw", gfci_n, gfci_note)
    if switches:
        _add_id(lines, catalog, "electric-leviton-1451-2w", switches, "Finish devices")
    if three_n:
        if _THREE_WAY_RE.search(job):
            _add_id(lines, catalog, "electric-leviton-1453-2w", three_n, "Stairs / halls — confirm count")
        else:
            _name_only(lines, three_n, "3-way switch 15A", "Stairs / halls — confirm count")
    if duplex_n:
        _add_id(lines, catalog, "electric-leviton-pj8-wm", _ceil(duplex_n / 10.0), "Duplex plates. 10-pack.")
    if switches + three_n:
        _add_id(
            lines, catalog, "electric-plate-1g-toggle-white", switches + three_n,
            "Toggle plates for single-pole + 3-way switches.",
        )
    if gfci_n:
        _name_only(
            lines,
            gfci_n,
            "GFCI device plates",
            "Aisle-pick at the sample store. Duplex and toggle plates are the lines above.",
        )


_LIGHTS_NAMED_RE = re.compile(r"\blights?\b|\blighting\b|\bfixtures?\b|\bsconces?\b|\bpendants?\b", re.I)


def _add_finish_lights_and_smoke(
    lines: list, catalog: dict, scope: Scope, job: str, living: float, *, elec_pkg: bool = True
) -> None:
    wafer_n = max(4, scope.cans or _ceil(living / 250.0))
    fixtures_n = stated_light_fixture_count(scope.raw or "")
    if _WAFER_WORD_RE.search(job):
        _add_id(lines, catalog, "ce-6in-wafer", wafer_n, "Finish fixtures — confirm count")
    elif fixtures_n:
        # Stated light fixtures win over the living-area wafer guess. No fixture SKU in book.
        _name_only(lines, fixtures_n, "Ceiling light fixture", "Stated count. Confirm model / owner supply")
    elif elec_pkg or _LIGHTS_NAMED_RE.search(job) or _HOUSE_OR_ROOMS.search(scope.raw or ""):
        # follow-up: the can-trim allowance on a finish of the house or rooms, or when
        # lights or the finish electric package are named. A stairs / wall trim-out gets none (it got 5).
        _name_only(lines, wafer_n, "LED wafer / can light trim", "Finish fixtures — confirm count")
    if _SMOKE_CO_RE.search(job):
        _add_id(lines, catalog, "electric-firstalert-sc9120b", _smoke_co_count(job), "Match AHJ — confirm count")
    else:
        # Code-required, not named: kept and flagged.
        _name_only(lines, 1, "Smoke / CO detectors as required", "Code-required check (not named in the job) — match AHJ")


def _finish_tail(lines: list, catalog: dict, scope: Scope, book: dict, job: str) -> list:
    living, _stories = _systems_living_and_stories(scope)
    # HVAC registers / thermostat only when named. A bath fan grille is not an HVAC
    # register (F7, ): it is the FG701 grille row from _add_bath_fan_materials.
    hvac_text = job
    if _bath_fan_grille_only is not None and _bath_fan_grille_only(job):
        hvac_text = re.sub(
            r"\b(?:(?:bath(?:room)?|exhaust|vent(?:ed)?)\s+)?(?:exhaust\s+)?(?:fans?\s+)?grilles?\b", " ", job, flags=re.I,
        )
    if re.search(r"\bregisters?\b|\bgrilles?\b|\bhvac\b|\bduct", hvac_text):
        _name_only(lines, max(6, _ceil(living / 200.0)), "Supply register / return grille", "Finish — sizes on site")
    if re.search(r"\bthermostats?\b|\bhvac\b", job):
        _name_only(lines, 1, "Thermostat", "Finish — match system")

    # Trim stock from the stated footage. Same packs and waste as the close-in trim rows.
    _add_finish_trim_stock(lines, catalog, scope, book)

    # Hardware / punch
    # One knob per door: stated knob count, else stated door count, else sized doors in
    # the text, else the 6-door allowance.
    knob_specs = _parse_door_specs_detailed(job, 0)
    # (miss #91b): knobs and door stops only when the job names doors, knobs or hardware, or is a
    # whole-house finish (the 6-door allowance, ). A kitchen, a bath, stairs or a wall is not a door job.
    doors_named = bool(
        stated_knob_count(scope.raw or "") or scope.doors or knob_specs
        or re.search(r"\bdoors?\b|\bknobs?\b|\blever(?:set)?s?\b|\bdoor\s+hardware\b|\bhardware\b", job)
        or _WHOLE_HOUSE_RE.search(scope.raw or "")
    )
    if doors_named:
        knob_n = stated_knob_count(scope.raw or "") or scope.doors or len(knob_specs) or 6
        knob_specs = knob_specs[:knob_n]
        while len(knob_specs) < knob_n:
            knob_specs.append((30, "lh", "confirm size and hand", False))
        if not _door_owner_supplied(job):
            privacy, passage, _extra = _door_knob_split(knob_specs, job)
            _add_door_knobs(lines, catalog, privacy, passage, "confirm privacy count for bath / bed doors")
        _name_only(lines, 1, "Door stops / bumpers assortment", "Punch")
    _name_only(lines, 1, "Touch-up / punch materials", "Caulk, spackle, fasteners")

    return lines


def _add_bath_item(
    lines: list[Line],
    catalog: dict,
    item_id: str,
    fallback_name: str,
    qty: int,
    extra: str = "",
) -> None:
    """Book row when the id is in the catalog. Otherwise the name-only fallback."""
    if item_id in catalog:
        _add(lines, catalog, item_id, qty, extra)
    else:
        _name_only(lines, qty, fallback_name, extra)


def _add_bath_fan_materials(lines: list[Line], catalog: dict, scope: Scope) -> None:
    """Rows from the same plan as the bath-fan sell line. Empty plan adds nothing."""
    if _bath_fan_plan is None:
        return
    if _bath_fan_grille_only is not None and _bath_fan_grille_only(scope.raw or ""):
        qty = _bath_plan_qty(_bath_fan_grille_qty(scope.raw or "")) or 1
        _add_bath_item(
            lines, catalog, _BATH_GRILLE_ID, _BATH_GRILLE_NAME, qty,
            "Universal fit Broan / NuTone; confirm fan brand on site.",
        )
        return
    plan = _bath_fan_plan(scope.raw or "")
    actionable = [(mode, _bath_plan_qty(qty)) for mode, qty in plan]
    actionable = [(mode, n) for mode, n in actionable if n > 0]
    if not actionable:
        return
    text = scope.raw or ""
    if any(mode == "combo" for mode, _n in actionable):
        qty = next(n for mode, n in actionable if mode == "combo")
        _add_bath_item(lines, catalog, _BATH_COMBO_ID, _BATH_COMBO_NAME, qty)
        return
    new_n = sum(n for mode, n in actionable if mode == "new")
    repl_n = sum(n for mode, n in actionable if mode == "replace")
    if new_n:
        cap_name, cap_note, cap_id = _bath_cap_name_and_note(text)
        _add_bath_item(lines, catalog, _BATH_FAN_ID, _BATH_FAN_NAME, new_n)
        _add_bath_item(
            lines, catalog, _BATH_DUCT_ID, _BATH_DUCT_NAME, new_n, _bath_duct_note(text),
        )
        _add_bath_item(lines, catalog, cap_id, cap_name, new_n, cap_note)
    if repl_n:
        _add_bath_item(lines, catalog, _BATH_FAN_ID, _BATH_FAN_NAME, repl_n)
    if new_n or repl_n:
        _add_bath_item(lines, catalog, _BATH_FOIL_ID, _BATH_FOIL_NAME, 1)
    if new_n:
        _add_id(
            lines, catalog, "electric-leviton-1451-2w", new_n,
            "Bath fan switch. Fed from existing circuit.",
        )
        _add_id(
            lines, catalog, "electric-b120r", new_n,
            "Old-work box. Finished wall.",
        )
        _add_id(
            lines, catalog, "electric-esa-50", 1,
            "Wire nuts for bath fan switch + fan.",
        )
        _add_bath_item(lines, catalog, _BATH_PLATE_ID, _BATH_PLATE_NAME, new_n)


# "PT bottom plate" / "pressure-treated bottom plate": the PT sill is the bottom plate.
_PT_BOTTOM_PLATE = re.compile(
    r"\b(?:pt|pressure[\s-]?treated)\s+(?:bottom\s+|sole\s+)?plates?\b", re.I
)


def _add_wall_framing(
    lines: list, catalog: dict, scope: "Scope", wall_lf: float, floor_sf: float,
    usage_config=None, policy_inputs=None,
) -> None:
    """Studs, plates, PT sill, Tapcons, nails for wall_lf of 2x4 wall. Doors are added by the caller.

 Integration ( + ): 's shared helper (close-in reuses it; PT bottom plate rule),
 with 's stud count and 's framing nail family (pack_choice / HOLD).
 """
    raw = scope.raw or ""
    if scope.basement or re.search(r"\bslab\b|\bmasonry\b", raw.lower()):
        sill_lf = scope.perimeter_lf or wall_lf
        _add(lines, catalog, "pt-2x4-12", max(1, _ceil(sill_lf / 12.0)), "PT sill on slab / masonry")
        _add(lines, catalog, "sill-gasket", max(1, _ceil(sill_lf / 50.0)))
        tapcons = _ceil(sill_lf * 12.0 / 16.0)  # one every 16 in
        _add(lines, catalog, "tapcon-14-234", max(1, _ceil(tapcons / 25.0)), "25-pc boxes")
    studs, extra_studs, header_2x4 = _wall_stud_count(scope, wall_lf)
    note = "includes door headers as extra 2x4s" if header_2x4 else ""
    if extra_studs:
        note = (note + " · " if note else "") + f"includes {extra_studs} extra studs for soffit scraps"
    _add(lines, catalog, "stud-8-2x4", studs, note)
    # Double top plate: 16 ft boards, less waste than 8 ft
    _add(lines, catalog, "2x4-16", max(1, _ceil((wall_lf * 2) / 16.0)), "double top plate")
    interior_lf = max(0.0, wall_lf - (scope.perimeter_lf or 0.0))
    if _PT_BOTTOM_PLATE.search(raw) and (scope.basement or re.search(r"\bslab\b|\bmasonry\b|\bconcrete\b", raw, re.I)):
        interior_lf = 0.0  # the PT sill is the bottom plate 
    if interior_lf:
        _add(lines, catalog, "stud-8-2x4-prem", max(1, _ceil(interior_lf / 8.0)), "interior bottom plates")
    _add_framing_nails(lines, catalog, scope, usage_config, policy_inputs)


def _add_framing_nails(
    lines: list[Line], catalog: dict, scope: Scope, usage_config=None, policy_inputs=None
) -> None:
    """One framing nail family per job, through shop_materials.pack_choice.

 While the usage formula is off this is one HOLD row with no dollars.
 """
    import shop_materials

    marks = set(shop_materials.FRAMING_NAIL_IDS) | set(shop_materials.FRAMING_NAIL_FAMILIES)
    if any(line.sku_id in marks for line in lines):
        return
    config = shop_materials.load_config() if usage_config is None else usage_config
    measured = shop_materials.parse_inputs(scope.raw or "")
    measured.update(policy_inputs or {})
    for row in shop_materials.framing_nail_rows(
        scope, catalog, config, framing_nail_counts(scope), measured
    ):
        internet = str(row.get("internet #") or "")
        lines.append(
            Line(
                qty=int(row.get("qty") or 0),
                name=row["name"],
                internet="" if internet == "(name only)" else internet,
                last_price=row.get("last known HD price") or "",
                notes=row.get("notes") or "",
                sku_id=row.get("sku_id") or "",
                status=row.get("status") or "",
                boxes=row.get("boxes"),
            )
        )


def build_materials(
    scope: Scope, book: dict, *, usage_config=None, policy_inputs=None
) -> list[Line]:
    """Shape builder, then the any-shape rows Ed asked for on 2026-11-08 (TD batch 2)."""
    lines = _build_materials_core(scope, book, usage_config=usage_config, policy_inputs=policy_inputs)
    catalog = _by_id(book)
    raw = scope.raw or ""
    # NuCore / AquaGuard + Schluter Vinpro rows on every shape, systems included.
    _add_named_flooring_any_shape(lines, raw, _lvp_room_area(scope))
    if not scope.systems:
        _add_named_framing_or_hold(lines, catalog, scope, usage_config, policy_inputs)
        _add_named_backer_any_shape(lines, catalog, raw)
        _add_named_tile_floor_any_shape(lines, catalog, raw)
        _add_named_wall_tile_hold(lines, raw)
        _add_paint_consumables(lines, catalog, raw)
        _add_named_primer_any_shape(lines, catalog, raw)
    _add_named_circuits_any_shape(lines, catalog, raw)
    _add_named_fixtures_any_shape(lines, raw)
    _add_ed17_shop_any_shape(lines, catalog, raw)
    _add_named_furring_hold(lines, raw)
    _add_named_cover_rows(lines, catalog, raw)
    _hold_named_rocker_switches(lines, raw, catalog)
    # 1 marble threshold (book SKU) per Install threshold (labor) line.
    import approved_lines as _approved

    if _approved.THRESHOLD_SKU in catalog:
        _add_id(lines, catalog, _approved.THRESHOLD_SKU, _approved.threshold_material_count(raw),
                "1 per Install threshold (labor)")
    return lines


# Shop (Ed -, HD the sample store, verified by Ed). Existing book SKUs only;
# no 20A breaker, dimmer, or masonry-anchor SKU until one is verified.
ED17_FURRING_ID = "furring-1x3"
ED17_THREE_WAY_ID = "electric-leviton-1453-2w"
ED17_TOGGLE_PLATE_ID = "electric-plate-1g-toggle-white"
ED17_CIRCUIT_MIN_FT = 50
ED17_FURRING_SF_PER_STRIP = 10.0
ED17_FURRING_WASTE = 0.10
_ED17_RUN_FT = re.compile(
    r"\b(\d{2,4})\s*(?:ft\.?|feet|foot|')\s*(?:of\s+)?(?:home\s*)?(?:run|wire|12\s*[-/]?\s*2|romex|nm-?b)\b"
    r"|\b(?:run|wire|12\s*[-/]?\s*2|romex)\b[^.;\n]{0,20}?\b(\d{2,4})\s*(?:ft\.?|feet|foot|')(?![a-z])",
    re.I,
)
_ED17_EACH = re.compile(r"\b(?:each|per\s+circuit|apiece)\b", re.I)


def ed17_furring_strips(sf: float) -> int:
    """1 strip per 10 sf, rounded up, plus 10% waste, rounded up: 200 sf -> 22 (Ed -)."""
    if not sf or sf <= 0:
        return 0
    base = _ceil(float(sf) / ED17_FURRING_SF_PER_STRIP)
    return _ceil(round(base * (1.0 + ED17_FURRING_WASTE), 6))


def ed17_circuit_wire_ft(job: str, circuits: int) -> int:
    """12-2 footage for N new 20A circuits: 50 ft minimum each; a longer stated run wins.
 'each' / 'per circuit' makes a stated run per circuit, otherwise it is the total."""
    if circuits <= 0:
        return 0
    floor = ED17_CIRCUIT_MIN_FT * circuits
    stated = [int(m.group(1) or m.group(2)) for m in _ED17_RUN_FT.finditer(job or "")]
    if not stated:
        return floor
    run = max(stated)
    total = run * circuits if _ED17_EACH.search(job or "") else run
    return max(floor, total)


def _add_ed17_shop_any_shape(lines: list, catalog: dict, job: str) -> None:
    try:
        from job_counts import stated_furring, stated_three_way, stated_20a
    except ImportError:  # pragma: no cover
        return
    names = " | ".join(str(getattr(l, "name", "") or "") for l in lines).lower()
    # 1) Furring: any surface, 1 per 10 sf + 10% waste.
    areas, _need = stated_furring(job)
    sf = sum(float(v or 0) for v in (areas or {}).values())
    if sf > 0 and "furring" not in names and ED17_FURRING_ID in catalog:
        note = f": {sf:g} sf of furring at 1 strip per 10 sf + 10% waste."
        if float((areas or {}).get("brick") or 0) > 0:
            note += " Brick / masonry may need masonry anchors (Tapcon) — no verified SKU; aisle-pick on the job."
        _add(lines, catalog, ED17_FURRING_ID, ed17_furring_strips(sf), note)
    # 2) 3-way: 1 toggle + 1 plate per remaining switch (a 3-way dimmer replaces one
    # switch at its own location, never both; Ed /). No dimmer SKU.
    three = stated_three_way(job)
    switches = int(three.switches)
    if switches and "1453" not in names and ED17_THREE_WAY_ID in catalog:
        _add(lines, catalog, ED17_THREE_WAY_ID, switches, f": {switches} 3-way switch(es), 1 device each.")
        if ED17_TOGGLE_PLATE_ID in catalog:
            _add(lines, catalog, ED17_TOGGLE_PLATE_ID, switches, ": one toggle plate per 3-way switch.")
    # 3) Wire for new circuits: 50 ft each minimum, cheapest roll mix (existing rule). Ed: Shop matches the
    # amps. 20A and no amps given get 12-2; 15A gets 14-2.
    amps = stated_20a(job)
    try:
        from job_counts import stated_new_circuits

        circuits = stated_new_circuits(job)
    except ImportError:  # pragma: no cover
        circuits = None
    n20 = (circuits.amp20 + circuits.unstated) if circuits else int(amps.circuits)
    n15 = circuits.amp15 if circuits else 0
    unstated = circuits.unstated if circuits else 0
    if n20 and not _lines_have_nm_12_2(lines):
        _add_nm_12_2_for_footage(lines, catalog, ed17_circuit_wire_ft(job, int(n20)))
        if unstated:
            _note_last_wire(lines, f"{unstated} new circuit(s) with no amps given: 20A materials (12-2).")
    if n15 and not _lines_have_nm_14_2(lines):
        _add_nm_14_2_for_footage(lines, catalog, ed17_circuit_wire_ft(job, int(n15)))
    # 4) Breakers. Standard 20A: flat $N allowance each, 1 per new 20A (or no-amps) circuit and 1 per 20A breaker
    # replacement (Ed /). 15A: the book's 15A Homeline breaker, 1 per new 15A circuit (Ed ).
    # Ordering only; labor lines are unchanged.
    if not has_breaker_rows(lines):
        note = ":"
        if unstated:
            note += f" {unstated} with no amps given: 20A materials."
        add_job_circuit_breakers(lines, catalog, job, note)
        # A breaker swap is not a new circuit: the standard 20A allowance, as before (Ed /).
        if int(amps.breakers):
            _add_ed17_breaker_allowance(lines, catalog, int(amps.breakers), ": 20A breaker replacement.")
        # Test & Docs: a swap is a standard breaker. 15A: HOM115CP (name-only where it is not in the book).
        # Amps not stated: a name-only HOLD row; 15A or 20A is asked, never guessed.
        from job_counts import other_breaker_swaps

        swaps = other_breaker_swaps(job)
        if int(swaps["amp15"]):
            if BREAKER_STANDARD["15"] in catalog:
                _add(lines, catalog, BREAKER_STANDARD["15"], int(swaps["amp15"]), "15A breaker replacement.")
            else:
                _name_only(lines, int(swaps["amp15"]), "Square D Homeline 15 Amp standard single-pole breaker (HOM115CP)",
                           "15A breaker replacement. HOLD — not in this book yet.")
        if int(swaps["unstated"]):
            _name_only(lines, int(swaps["unstated"]),
                       "Square D Homeline standard single-pole breaker (HOM115CP or HOM120CP)",
                       "Breaker replacement. HOLD — amps not stated: 15A or 20A? Match the breaker being replaced.")


# (9:29 PM): new circuits get the AFCI breaker by default. The standard breaker only when the scope
# says "standard breaker" or the circuit is a dedicated appliance circuit. Same rule in every Shop path.
BREAKER_AFCI = {"15": "electric-hom115pcafic", "20": "electric-hom120pcafic"}
BREAKER_STANDARD = {"15": "electric-hom115cp", "20": "electric-hom120cp"}
_STANDARD_BREAKER_WORDS = re.compile(r"\bstandard\s+(?:single[\s-]?pole\s+)?breakers?\b|\bnon[\s-]?afci\b", re.I)
_APPLIANCE_CIRCUIT_WORDS = re.compile(
    # A fridge / appliance CIRCUIT. "refrigerator water line" or "install new appliances" is not one.
    r"\b(?:fridge|refrigerator|freezer)\b(?!\s+(?:water\s+)?(?:line|hose|box|valve|filter))"
    r"|\bappliance\s+(?:plug|outlet|circuit|receptacle)s?\b|\bfor\s+(?:the\s+|an?\s+)?appliance\b",
    re.I,
)
_CLAUSE_SPLIT = re.compile(r"[.;\n]+")


def standard_breaker_named(job: str) -> bool:
    return bool(_STANDARD_BREAKER_WORDS.search(job or ""))


def dedicated_appliance_circuit(text: str) -> bool:
    """This clause's circuit is for a range, dryer, fridge, microwave, dishwasher, disposal, washer, AC or an appliance
 plug. Read per clause (THAT circuit), never across the whole job."""
    return bool(_CIRCUIT_APPLIANCE.search(text or "") or _APPLIANCE_CIRCUIT_WORDS.search(text or ""))


_CIRCUIT_PIECE_SPLIT = re.compile(r",(?!\d)|:|\band\b|\bplus\b|\bthen\b", re.I)
_ONE_FOR = re.compile(r"^\s*(?:one|1|another|the\s+other)\s+(?:for|in|to)\b", re.I)


def new_circuit_breaker_groups(job: str) -> dict:
    """{(amps, standard): qty} for the job's new circuits, decided per circuit (ET reviews of 2f7ee47 and f2205bb).

 Sentences (split on.; and new lines) are cut again into circuit pieces on commas, colons, "and", "plus" and
 "then", so each circuit carries only its own room / appliance words. A piece's circuits take the standard
 breaker only when that piece names a dedicated appliance circuit or a standard breaker. "N circuits: one for the
 microwave and one for the bedroom" reads each "one for..." piece as one of the N circuits. A standard-breaker
 piece with no circuit of its own ("..., standard breakers") belongs to the circuit piece before it; a sentence
 that is only a standard-breaker statement ("Use standard breakers.") covers every circuit. The totals are the
 whole-job counts (job_counts.stated_new_circuits); pieces only decide which of them are standard. No amps is 20A.
 """
    from job_counts import stated_new_circuits

    total = stated_new_circuits(job)
    want = {"20": int(total.amp20 + total.unstated), "15": int(total.amp15)}
    sentences = [c for c in _CLAUSE_SPLIT.split(job or "") if c.strip()]
    everywhere = any(standard_breaker_named(c) and not stated_new_circuits(c).total for c in sentences)
    standard = {"20": 0, "15": 0}
    for sentence in sentences:
        last = None          # [amps20, amps15, already standard, says "circuit"] of the circuit piece before
        for piece in (p for p in _CIRCUIT_PIECE_SPLIT.split(sentence) if p.strip()):
            c = stated_new_circuits(piece)
            if c.total:
                n20, n15 = int(c.amp20 + c.unstated), int(c.amp15)
                std = everywhere or standard_breaker_named(piece) or dedicated_appliance_circuit(piece)
                if not std and re.search(r"\bfor\s+(?:it|them)\b", piece, re.I):
                    # "Install the dishwasher and add a dedicated 20A circuit for it": "it" is the appliance named
                    # earlier in the sentence.
                    std = dedicated_appliance_circuit(sentence[: sentence.find(piece)] if piece in sentence else "")
                if std:
                    standard["20"] += n20
                    standard["15"] += n15
                last = [n20, n15, std, bool(re.search(r"\bcircuits?\b", piece, re.I))]
            elif last is not None and _ONE_FOR.search(piece):
                # one of the counted circuits before it
                if dedicated_appliance_circuit(piece) or standard_breaker_named(piece):
                    standard["15" if last[1] and not last[0] else "20"] += 1
            elif (last is not None and not last[2] and not last[3] and re.search(r"\bcircuits?\b", piece, re.I)
                  and dedicated_appliance_circuit(piece)):
                # "Install a 20A breaker and a new circuit for the microwave": the counted breaker's own circuit
                standard["20"] += last[0]
                standard["15"] += last[1]
                last[2] = True
            elif last is not None and standard_breaker_named(piece) and not last[2]:
                # "..., standard breaker(s)" names the circuit(s) just before it
                standard["20"] += last[0]
                standard["15"] += last[1]
                last[2] = True
    out: dict = {}
    for amps in ("20", "15"):
        std = min(standard[amps], want[amps])
        if std:
            out[(amps, True)] = std
        if want[amps] - std:
            out[(amps, False)] = want[amps] - std
    return out


_BREAKER_ROW = re.compile(r"\bbreakers?\b|\bAFCI\b|Homeline \d+ Amp|HOM1\d\dC", re.I)
_BREAKER_IDS = {"electric-hom115pcafic", "electric-hom120pcafic", "electric-hom115cp", "electric-hom120cp",
                "electric-hom120pdfc"}


def has_breaker_rows(lines: list) -> bool:
    """Any breaker row already on the list (any path, any name), so one circuit never gets two breaker rows."""
    for line in lines:
        if str(getattr(line, "sku_id", "") or "") in _BREAKER_IDS or _BREAKER_ROW.search(str(getattr(line, "name", "") or "")):
            return True
    return False


def add_job_circuit_breakers(lines: list, catalog: dict, job: str, note: str = "") -> None:
    """All new-circuit breakers for the job, per circuit (AFCI by default), in one place. Skipped when any path
 already put a breaker row on the list."""
    if has_breaker_rows(lines):
        return
    for (amps, standard), qty in sorted(new_circuit_breaker_groups(job).items()):
        add_new_circuit_breakers(lines, catalog, job, amps, qty, note, standard=standard)


def add_new_circuit_breakers(
    lines: list, catalog: dict, job: str, amps: str, qty: int, note: str = "", *, standard: bool | None = None
) -> None:
    """Breakers for ``qty`` new ``amps`` (15 / 20) circuits under Ed's 9:29 PM rule.

 AFCI by default (15A HOM115PCAFIC, 20A HOM120PCAFIC). Standard (15A HOM115CP, 20A HOM120CP at the $N
 allowance) only when the scope says "standard breaker" or it is a dedicated appliance circuit. A standard 15A
 that is not in this book is a name-only row; no SKU or price is invented.
 """
    if qty <= 0:
        return
    amps = "15" if str(amps) == "15" else "20"
    if standard is None:
        standard = standard_breaker_named(job) or dedicated_appliance_circuit(job)
    why = ("standard breaker named" if standard_breaker_named(job) else "dedicated appliance circuit") if standard \
        else "AFCI by default"
    lead = (note + " " if note else "") + f"{qty} new {amps}A circuit(s): {why} (Ed 2026-11-18)."
    if standard and amps == "20":
        _add_ed17_breaker_allowance(lines, catalog, int(qty), lead)
        return
    sku = (BREAKER_STANDARD if standard else BREAKER_AFCI)[amps]
    if sku in catalog:
        _add(lines, catalog, sku, int(qty), lead + " Match the panel brand.")
    else:
        _name_only(lines, int(qty), "Square D Homeline 15 Amp standard single-pole breaker (HOM115CP)",
                   lead + " HOLD — not in this book yet.")


ED17_BREAKER_ID = "electric-hom120cp"
# The book's only 15A breaker. It is the AFCI model (no standard 15A single-pole is in the book yet).
ED17_BREAKER_15_ID = "electric-hom115pcafic"
ED17_BREAKER_ALLOWANCE = 15.0
ED17_BREAKER_ROW_NAME = "Standard 20A breaker — allowance"


def _add_ed17_breaker_allowance(lines: list, catalog: dict, qty: int, lead: str = "") -> None:
    """Standard 20A breaker at the flat Shop allowance (Ed /; kitchen too, )."""
    if qty <= 0:
        return
    if ED17_BREAKER_ID not in catalog:
        _name_only(lines, qty, ED17_BREAKER_ID, lead or "missing from sku_book")
        return
    item = catalog.get(ED17_BREAKER_ID) or {}
    try:
        allowance = float(item.get("shop_allowance") or ED17_BREAKER_ALLOWANCE)
    except (TypeError, ValueError):
        allowance = ED17_BREAKER_ALLOWANCE
    internet = str(item.get("internet") or "")
    ref = (
        f"Order: Square D Homeline 20A single-pole {item.get('model') or 'HOM120CP'}"
        f", HD local ${float(item.get('last_price') or 7.26):.2f}"
        f", internet {internet or '100045009'}, model {item.get('model') or 'HOM120CP'}"
        f", store SKU {item.get('store_sku') or '576387'}, UPC {item.get('upc') or '047569062711'}"
        f", aisle {str(item.get('aisle') or '06').lstrip('0') or '6'}."
    )
    lines.append(
        Line(
            qty=int(qty),
            name=ED17_BREAKER_ROW_NAME + " (Square D Homeline HOM120CP)",
            internet=internet if internet in ALLOWED_INTERNETS else "",
            last_price=_format_book_price(allowance),
            notes=(
                (f"{lead} " if lead else "")
                + f"${allowance:.2f} allowance per standard breaker, for ordering. "
                + ref
                + " Match the panel brand/type when ordering."
            ),
        )
    )


ROCKER_SWITCH_HOLD_NAME = "Rocker / decorator switch"


def _hold_named_rocker_switches(lines: list, job: str, catalog: Optional[dict] = None) -> None:
    """a named rocker / Decora switch is not the toggle (Leviton 1451-2W). Shop buys
 the book's Leviton 5601-2WS Decora single-pole when the book has it; otherwise the switch rows
 are a name-only HOLD. The default "Install 2 switches" / "light switches" path is unchanged."""
    if not re.search(r"\b(?:rocker|decora(?:tor)?)\s+switch(?:es)?\b(?!\s+(?:plates?|covers?))", job or "", re.I):
        return
    toggles = [line for line in lines if "1451-2W" in (line.name or "")]
    if not toggles:
        return
    total = sum(int(line.qty or 0) for line in toggles)
    # Only the counted rocker / Decora switches move off the toggle: "Install 2 switches and 1
    # rocker switch" is 2 toggles + 1 rocker. A rocker named with no count takes them all.
    counted = 0
    for m in re.finditer(r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|a|an)\s+"
                         r"(?:new\s+)?(?:rocker|decora(?:tor)?)\s+switch(?:es)?\b(?!\s+(?:plates?|covers?))",
                         job or "", re.I):
        word = m.group(1).lower()
        counted += int(word) if word.isdigit() else (_JC_NUMBER_WORDS.get(word) or 1)
    qty = min(total, counted) if counted else total
    for line in toggles:
        lines.remove(line)
    if total - qty > 0:
        _add_id(lines, catalog or {}, "electric-leviton-1451-2w", total - qty, "Named single-pole switches")
    if catalog and DECORA_SWITCH_ID in catalog:
        _add_id(lines, catalog, DECORA_SWITCH_ID, qty, f"{qty} rocker / Decora switches (not the toggle 1451-2W)")
        return
    _name_only(lines, qty, ROCKER_SWITCH_HOLD_NAME,
               "HOLD — rocker switch named; no verified local rocker SKU in the book yet. Not the toggle 1451-2W.")


COVER_HOLD_NAME = "Cover plates (GFCI / decorator / multi-gang)"
DECORA_PLATE_ID = "electric-leviton-80401-wmp"    # Leviton decorator / rocker plate, 10-pack
DECORA_SWITCH_ID = "electric-leviton-5601-2ws"    # Leviton Decora 15A single-pole rocker


def _add_named_cover_rows(lines: list, catalog: dict, job: str) -> None:
    """the standard HD cover only when the book has it; otherwise a HOLD row.

 Standard 1-gang duplex covers: the book's 10-pack (electric-leviton-pj8-wm). Standard 1-gang
 toggle switch plates: electric-plate-1g-toggle-white. GFCI / decorator, double / multi-gang,
 and atypical covers have no book SKU: a name-only HOLD, never an invented SKU.
 """
    try:
        import pricing_engine as _pe
        asks = _pe.cover_asks(job)
    except ImportError:  # pragma: no cover
        return
    if not asks:
        return
    duplex = sum(a["qty"] for a in asks if a["qty"] and not a["atypical"] and a["device"] == "outlet")
    toggle = sum(a["qty"] for a in asks if a["qty"] and not a["atypical"] and a["device"] == "switch")
    decora = sum(a["qty"] for a in asks if a["qty"] and not a["atypical"] and a["device"] == "decora")
    # GFCI and atypical / multi-gang covers have no book SKU: HOLD. Rocker / decora / decorator
    # plates buy the book's Leviton 80401 decorator 10-pack when the book has it,
    # else they stay a HOLD row.
    held = sum(a["qty"] for a in asks if a["qty"] and (a["atypical"] or a["device"] == "gfci"))
    if decora:
        if DECORA_PLATE_ID in catalog:
            _add_id(lines, catalog, DECORA_PLATE_ID, _ceil(decora / 10.0), f"{decora} rocker / decorator plates. 10-pack.")
        else:
            held += decora
    if duplex:
        if "electric-leviton-pj8-wm" in catalog:
            _add_id(lines, catalog, "electric-leviton-pj8-wm", _ceil(duplex / 10.0), f"{duplex} duplex covers. 10-pack.")
        else:
            held += duplex
    if toggle:
        if "electric-plate-1g-toggle-white" in catalog:
            _add_id(lines, catalog, "electric-plate-1g-toggle-white", toggle, f"{toggle} toggle switch plates")
        else:
            held += toggle
    if held:
        _name_only(lines, held, COVER_HOLD_NAME,
                   "HOLD — no book SKU for these covers (GFCI / decorator, multi-gang, or atypical). Pick at the sample store.")
    if any(a["qty"] is None for a in asks):
        _name_only(lines, 1, "Cover plates (count not stated)", "HOLD — covers named with no count. Count on site.")


FURRING_HOLD_NAME = "2x3 furring (book: 2x3x10 Prime Stud)"
_FURRING_NAMED = re.compile(r"\bfur\b|\bfurr(?:ing|ed)?\b|\bstrapping\b", re.I)


def _add_named_furring_hold(lines: list, job: str) -> None:
    """Named furring is a HOLD row, never silently dropped (Ed's 76 lf basement, 2026-11-11).

 No furring takeoff rule yet: how 14 ft runs are cut from the book's 10 ft 2x3 is Ed's call.
 """
    if not _FURRING_NAMED.search(job or ""):
        return
    if any(re.search(r"furr|2x3", line.name or "", re.I) for line in lines):
        return
    m = re.search(
        r"\b(\d+)\s+(?:ceiling\s+)?(?:rafters?|joists?)\b[^.;\n]{0,40}?\b(\d+(?:\.\d+)?)\s*(?:'|ft\b|feet\b)",
        job or "", re.I,
    )
    named = f"{m.group(1)} rafters × {m.group(2)} ft named. " if m else ""
    _name_only(lines, 1, FURRING_HOLD_NAME,
               f"HOLD — furring named; no furring takeoff rule yet. {named}Ed sets the stud count.")


TILE_EDGE_ROW_NAME = "Schluter tile edge profile (Schiene / Jolly)"
TILE_EDGE_NOTE = "HOLD — Schluter edge named on tile; no book SKU. Profile, height, and finish picked on the job. Not a Vinpro vinyl transition."


def _tile_edge_only(job: str) -> bool:
    """: Schluter named with tile and no LVP / LLP / transition strip: a tile edge, not Vinpro."""
    text = job or ""
    if not re.search(r"\bschluter\b", text, re.I) or not re.search(r"\btil(?:e|es|ed|ing)\b", text, re.I):
        return False
    if re.search(r"\bvinpro\b|\btransition", text, re.I) or _LLP_WORD.search(text):
        return False
    return not (stated_lvp_sf(text) or _scope_flags_wants_lvp(text))


def _floor_tile_sf(job: str) -> Optional[float]:
    try:
        import pricing_engine as _pe
    except ImportError:  # pragma: no cover
        return None
    # One answer with the labor line (2:11 PM ET). "Bathroom 12x24 tile floor. Bedroom 10' x 10'.": the
    # 12x24 is the tile's; another room's size is never the tile floor (Ed R3, review of 97298c8 item 6).
    sf = _pe.floor_tile_sf(job)
    return float(sf) if sf else None


def _add_named_tile_floor_any_shape(lines: list, catalog: dict, job: str) -> None:
    """: floor tile named → book tile allowance + thinset; grout and backer as HOLDs.

 Book: mid-grade 12x24 porcelain allowance ($/sf) + 10% waste, VersaBond 1 bag / ~40 sf.
 No floor grout in the book (Polyblend #381 unsanded is the wall-subway grout) and the backer
 depends on the subfloor, so both are name-only HOLDs. No floor size: one HOLD row.
 """
    try:
        import pricing_engine as _pe
    except ImportError:  # pragma: no cover
        return
    if not _pe._job_asks_floor_tile(job):
        return
    if any(re.search(r"floor tile|thin-?set", line.name or "", re.I) for line in lines):
        return
    sf = _floor_tile_sf(job)
    if not sf:
        _name_only(lines, 1, "Floor tile + thinset + grout", "HOLD — floor tile named, no floor size. Give the floor sf.")
        return
    _add_id(lines, catalog, "tile-midgrade-12x24-porcelain-avg", _ceil(sf * 1.10),
            f"{sf:g} sf stated + 10% waste. Allowance; tile picked on the job.")
    _add_id(lines, catalog, "thinset-versabond-50lb", max(1, _ceil(sf / 40.0)), "1 bag per ~40 sf floor")
    _name_only(lines, 1, "Floor grout (sanded, color picked on the job)",
               "HOLD — no floor grout in the book; Polyblend #381 unsanded is the wall-subway grout.")
    if not any("hardiebacker" in (line.name or "").lower() for line in lines):
        _name_only(lines, 1, "Floor tile underlayment / backer",
                   "HOLD — confirm the subfloor. HardieBacker 1/2 in 3x5 is in the book if backer is needed.")


HARDIE_SHEET_SF = 15.0  # HardieBacker 1/2 in 3x5 = 15 sf per sheet


def _add_named_backer_any_shape(lines: list, catalog: dict, job: str) -> None:
    """: cement board / Hardie backer named outside the close-in hang.

 Same book rows as the close-in backer rule (HardieBacker 3x5, #9 x 1-5/8 cement board
 screws x2, Diablo HardieBlade) plus the QEP backer scoring knife. Sheets come from the
 stated backer sf (15 sf per 3x5 sheet). No sf: the sheet count is a name-only HOLD, never a
 guessed count. The close-in hang already adds its own backer rows, so skip when present.
 """
    try:
        import pricing_engine as _pe
    except ImportError:  # pragma: no cover
        return
    if not _pe._job_asks_wet_board(job):
        return
    if any("hardiebacker" in (line.name or "").lower() for line in lines):
        return
    sf = _pe._wet_board_sf(job)
    if sf:
        _add_id(lines, catalog, "hardie-3x5", _ceil(float(sf) / HARDIE_SHEET_SF),
                f"{float(sf):g} sf backer stated / {HARDIE_SHEET_SF:g} sf per 3x5 sheet")
    else:
        _name_only(lines, 1, "HardieBacker 1/2 in 3x5 (sheet count)",
                   "HOLD — cement board named, no backer sf. Give the backer sf. Book item hardie-3x5 (100170507).")
    _add_id(lines, catalog, "cbu-screw-158", 2)
    _add_id(lines, catalog, "hardieblade", 1)
    _add_id(lines, catalog, "qep-knife", 1, "score-and-snap backer cuts")


def _add_named_wall_tile_hold(lines: list, job: str) -> None:
    """: wall tile named. No wall-tile takeoff rule in the book yet, so one visible HOLD."""
    try:
        import pricing_engine as _pe
    except ImportError:  # pragma: no cover
        return
    if not _pe.job_asks_wall_tile_any(job):
        return
    if any(re.search(r"wall tile|subway", line.name or "", re.I) for line in lines):
        return
    _name_only(lines, 1, "Wall tile + thinset + grout",
               "HOLD — wall tile named; no wall-tile takeoff rule yet. Give the wall-tile sf and the tile.")


def _add_named_primer_any_shape(lines: list, catalog: dict, job: str) -> None:
    """: prime / primer / KILZ named → KILZ PVA (one shared rule, ), else a HOLD."""
    try:
        import pricing_engine as _pe
    except ImportError:  # pragma: no cover
        return
    if not _pe.prime_walls_asked(job):
        return
    if any("kilz" in (line.name or "").lower() for line in lines):
        return
    wall_sf = _pe._room_paint_areas(job)[0]
    if wall_sf:
        _add_kilz_primer(lines, catalog, wall_sf, "primer on walls")
    else:
        _name_only(lines, 1, "KILZ PVA 5 Gal. primer", "HOLD — primer named, no room size or wall sf to count pails.")


_CIRCUIT_COUNT = re.compile(
    r"\b(?:run|add|install|new|pull)\b[^.;\n]{0,24}?\b(\d{1,2})\s+(?:new\s+)?(?:dedicated\s+)?circuits?\b"
    r"(?:[^.;\n]{0,12}?\b(15|20)\s*-?\s*(?:a|amps?)\b)?",
    re.I,
)


# "Run 1 20-amp breaker line" is one 20A circuit (Ed's 76 lf basement, 2026-11-11).
_BREAKER_LINE_COUNT = re.compile(
    r"\b(?:run|add|install|new|pull)\s+(\d{1,2})\s+(15|20)\s*-?\s*(?:a|amps?)\s+(?:breaker\s+)?lines?\b",
    re.I,
)


_CIRCUIT_APPLIANCE = _trade_synonyms.CIRCUIT_APPLIANCE


def _add_named_circuits_any_shape(lines: list, catalog: dict, job: str) -> None:
    """: "Run 2 circuits 15 amps" → 1 starter roll + N Homeline AFCI breakers. Stated count wins.

 15A → 14/2 roll + 15A AFCI; 20A or no amps → 12/2 roll + 20A AFCI. A fan circuit is the fan path.
 """
    m = _CIRCUIT_COUNT.search(job or "")
    line_m = None if m else _BREAKER_LINE_COUNT.search(job or "")
    if not (m or line_m) or re.search(r"\bfans?\b", job or "", re.I) or _CIRCUIT_APPLIANCE.search(job or ""):
        return
    n = int(m.group(1)) if m else int(line_m.group(1))
    if n <= 0 or any(re.search(r"homeline .*amp", line.name or "", re.I) for line in lines):
        return
    amps = (m.group(2) if m else line_m.group(2)) or "20"
    stated_amps = bool((m.group(2) if m else line_m.group(2)))
    # (9:29 PM): the wire follows the circuit count (50 ft each minimum, cheapest roll mix), the
    # same as the path, not one roll whichever count. Check gauge-specific rolls so mixed 15A+20A stay both.
    feet = ed17_circuit_wire_ft(job, n)
    if amps == "15":
        if not _lines_have_nm_14_2(lines):
            _add_nm_14_2_for_footage(lines, catalog, feet)
    else:
        if not _lines_have_nm_12_2(lines):
            _add_nm_12_2_for_footage(lines, catalog, feet)
            if not stated_amps:
                _note_last_wire(lines, f"{n} new circuit(s) with no amps given: 20A materials (12-2).")
    add_job_circuit_breakers(lines, catalog, job, f"{n} stated circuits.")


def _add_named_fixtures_any_shape(lines: list, job: str) -> None:
    """: N ceiling light fixtures (owner / listed) and N unsplit devices as name-only rows."""
    try:
        from job_counts import stated_light_fixture_count as _fixtures
    except ImportError:  # pragma: no cover
        return
    n = _fixtures(job or "")
    if n and not any("ceiling light fixture" in (line.name or "").lower() for line in lines):
        _name_only(lines, n, "Ceiling light fixture", "Stated count. Fixture by owner / picked on the job; no book SKU.")
    dev = re.search(r"\b(\d+)\s+(?:new\s+)?(?:electrical\s+)?devices\b", job or "", re.I)
    if dev and not any(re.search(r"receptacle|outlet|switch|device", line.name or "", re.I) for line in lines):
        _name_only(lines, 1, "Devices (outlets / switches) + boxes",
                   f"HOLD — {dev.group(1)} devices named, not split into outlets and switches.")


_FRAMING_NAMED = re.compile(r"\bfram(?:e|es|ed|ing)\b(?!\s+(?:a\s+)?(?:rough\s+)?opening)", re.I)
_NOT_WALL_FRAMING = re.compile(r"\b(?:door|window|picture|bed|drop[\s-]?ceiling|grid)\s+fram", re.I)
CAULK_SINGLE_NAME = "DAP Alex Plus 10.1 oz white (single tube)"
BASEBOARD_NAMED_RE = re.compile(r"\bbaseboards?\b|\bbase\s*(?:trim|board|molding|moulding)\b|\b3-1/4\b|\binstall\s+base\b", re.I)
FRAMING_NAMED_RE = re.compile(
    r"\bfram(?:e|es|ed|ing)\b|\bstuds?\b|\bblocking\b|\bsill\b|\binfill\b|\b(?:knee|pony|half|partition)\s+walls?\b|"
    r"\b(?:build|new)\s+(?:a\s+)?walls?\b|\bwall\s+(?:build|framing)\b|\bheaders?\b|\bstucco\b",
    re.I,
)
#"Gut to studs" / "down to the studs" is demo, not framing.
_GUT_TO_STUDS = re.compile(r"(?i)\b(?:gut(?:ted|ting)?|demo\w*|strip\w*|tear\w*|rip\w*)\b[^.;!?\n]{0,30}\b(?:to|down\s+to)\s+(?:the\s+)?studs\b")
_STUD_SKU_PREFIXES = ("stud-", "2x4-")


def frames_nothing(scope, sku_ids=()) -> bool:
    """Ed (Nov 29 2026, 6:19 AM ET, ): "Drop the nails." No Paslode / galvanized framing-nail row and no
 framing-nail HOLD unless the job names framing (frames_something: frame / build a wall, soffit, closet, pantry
 wall, wall off a room, blocking, knee wall, or studs bought for a wall plan). An exterior framing ask (deck, steps,
 porch) keeps its own nails. Replaces 's galvanized default on kitchen remodel / hang-and-set jobs; 's nail
 math is unchanged for jobs that name framing."""
    import shop_materials

    return not frames_something(scope, sku_ids) and not shop_materials.exterior_framing_request(scope)


def frames_something(scope, sku_ids=()) -> bool:
    """ (Nov 29 2026): the job builds framing. Framing is named ("Frame 20 lf of wall", a knee wall, blocking),
 or the takeoff buys studs or plates. A demo or gut ("Gut the kitchen", "Gut the basement", "gut to studs") or a
 cabinet hang and set frames nothing, so it gets no framing-nail row and no framing-nail HOLD."""
    if any(str(s or "").startswith(_STUD_SKU_PREFIXES) for s in sku_ids or ()):
        return True
    raw = _GUT_TO_STUDS.sub(" ", scope.raw or "")
    # ET review of bf98867: building a wall, closet or soffit is framing even when FRAMING_NAMED_RE misses the words
    # ("Gut the kitchen and build a new 10 lf wall.", "build a pantry wall", "Build a soffit.", "build two closets",
    # "wall off the furnace room").
    return bool(FRAMING_NAMED_RE.search(raw) or _BUILDS_FRAMING.search(raw) or _names_new_wall(raw))


# ET review of bf98867 (Nov 29 2026): a build / add / put up / erect ask that names a wall, closet, soffit, bulkhead or
# partition, or "wall off", within one clause. Wall fixtures (wall tile, a wall outlet, wall cabinets, a wall oven …)
# are not a wall to build.
_BUILDS_FRAMING = re.compile(
    r"(?i)\b(?:build(?:s|ing)?|built|add(?:s|ed|ing)?|put(?:ting)?\s+up|erect\w*|construct\w*)\b[^.;,!?\n]{0,40}?"
    r"\b(?:walls?|closets?|soffits?|bulkheads?|partitions?)\b"
    r"(?!\s+(?:tiles?|outlets?|cabinets?|ovens?|paint\w*|lights?|sconces?|switch\w*|plates?|shel(?:f|ves)|hooks?|mount\w*|art|tv|"
    r"heaters?|fans?|vents?|niches?|organizers?|doors?|rods?)\b)|"
    r"\bwall(?:s|ed|ing)?\s+off\b")
_KNEE_WALL_RE = re.compile(r"\b(?:knee|pony)\s+walls?\b", re.I)
_KNEE_WALL_BUILD_RE = re.compile(
    r"\b(?:build|add|new|construct|install|enclose|close\s+in|wall\s+off)\b[^.;\n]{0,60}\b(?:knee|pony)\s+walls?\b",
    re.I,
)


def _builds_knee_wall(job: str) -> bool:
    """A knee / pony wall to build is framing, with or without the word "frame" ( smoke, 2026-11-17).

 "Build a knee wall 6 ft long" or "close in the open side with a knee wall" counts; so does a knee wall
 with a stated length. "Paint the knee wall" / "cap the knee wall" (no build verb, no length) does not.
 """
    text = job or ""
    if not _KNEE_WALL_RE.search(text):
        return False
    if _KNEE_WALL_BUILD_RE.search(text):
        return True
    if re.search(r"\b(?:paint|cap|tile|trim|patch|repair|existing)\b[^.;\n]{0,25}\b(?:knee|pony)\s+walls?\b", text, re.I):
        return False  # work on a wall that is already there
    m = re.search(r"\b(?:knee|pony)\s+walls?\b[^.;\n]{0,40}", text, re.I)
    try:
        from job_counts import stated_frame_lf

        return bool(m and stated_frame_lf(m.group(0)))
    except Exception:
        return False


DRYWALL_HOLD_NAME = "Drywall (sheets, mud, tape, screws, bead, primer)"
DRYWALL_HOLD_NOTE = "HOLD — drywall named, no area. Give the drywall sf or the living sf; no area is assumed."
FRAMING_HOLD_NAME = "Wall framing (studs, plates, nails)"
FRAMING_HOLD_NOTE = "HOLD — framing named, no wall length. Give the wall lf; no length is assumed."


def _add_named_framing_or_hold(lines, catalog, scope, usage_config=None, policy_inputs=None) -> None:
    """ (Ed): framing named with no wall length is a HOLD row asking for wall lf.

 When the shape builder already added studs, nothing changes. A stated length on a shape that
 gates framing off (open-and-close) gets the same framing rows as close-in ( #32).
 """
    raw = scope.raw or ""
    named = _FRAMING_NAMED.search(raw) and not (
        _NOT_WALL_FRAMING.search(raw) and not re.search(r"\bframe\s+(?:the\s+)?walls?\b|\bframing\b", raw, re.I))
    if not named and not _names_new_wall(raw):  # Ed card: a new wall or a reframe is framing named
        return
    if any(re.search(r"\bstud\b|framing nails|Paslode 3 in", line.name or "", re.I) for line in lines):
        return
    if any(line.name == FRAMING_HOLD_NAME for line in lines):
        return
    frame_lf = stated_frame_lf(raw)
    if frame_lf:
        _add_wall_framing(lines, catalog, scope, frame_lf, scope.floor_sf, usage_config, policy_inputs)
        return
    _name_only(lines, 1, FRAMING_HOLD_NAME, FRAMING_HOLD_NOTE)


def _add_named_flooring_any_shape(lines: list, job: str, room: Optional[tuple] = None) -> None:
    """ (Ed): NuCore LVP / AquaGuard LLP and Schluter Vinpro name-only rows on any shape.

 ``room`` (sf, basis) from _lvp_room_area gives the LVP sf when no LVP sf is stated
 (Shop follows the billed sf; a stated sf still wins).
 """
    if any(line.name in (LVP_ROW_NAME, LLP_ROW_NAME, TRANSITION_ROW_NAME, TILE_EDGE_ROW_NAME) for line in lines):
        return
    has_floor = _add_flooring_name_only(lines, job, room)
    if has_floor or TRANSITION_BRAND_WORDS.search(job or ""):
        _add_transition_name_only(lines, job)


_PAINT_NAMED = re.compile(r"\bpaint(?:s|ed|ing)?\b", re.I)
_PAINT_SUPPLIED = re.compile(
    r"(?:owner|customer)[- ]suppl(?:ies|ied|y).{0,30}\bpaint\b|\bpaint\b.{0,30}(?:owner|customer)[- ]suppl|"
    r"\b(?:owner|customer|homeowner)\s+will\s+paint\b|\bno\s+paint",
    re.I,
)


def _add_paint_consumables(lines: list, catalog: dict, job: str) -> None:
    """when paint is named, the Shop list carries the caulk and plastic packs."""
    if not _PAINT_NAMED.search(job or "") or _PAINT_SUPPLIED.search(job or ""):
        return
    names = " | ".join((line.name or "").lower() for line in lines)
    if "caulk" not in names:
        _add_id(lines, catalog, CAULK_TUBE_ID, 1, "paint named — painter's caulk tube")
    if not re.search(r"plastic|drop cloth", names):
        _add_id(lines, catalog, "plastic-hdx-9x12-3pk", 1, "paint named — plastic / drop cloth pack")


def _add_book_or_hold(lines: list, catalog: dict, item_id: str, qty: int, label: str) -> None:
    """Add a book SKU, or a $N HOLD naming the device if the key is not in the book."""
    if qty <= 0:
        return
    if item_id in catalog:
        _add_id(lines, catalog, item_id, qty, label)
    else:
        _name_only(lines, qty, label, "HOLD — no matching SKU in the book")


def _add_named_elec_devices(lines: list, catalog: dict, rec_n: int, gfci_n: int, switch_n: int) -> None:
    """GFCI, switch, and duplex devices for stated counts. Existing sku_book keys only."""
    _add_book_or_hold(lines, catalog, "electric-leviton-5320-w", rec_n, "Named duplex receptacles")
    _add_book_or_hold(lines, catalog, "electric-leviton-gfnt1-kw", gfci_n, "Named GFCI receptacles")
    _add_book_or_hold(lines, catalog, "electric-leviton-1451-2w", switch_n, "Named single-pole switches")



_NM_12_2_ID_LEN = re.compile(r"^nm-12-2-(\d+)$", re.I)
_NM_12_2_NAME_LEN = re.compile(
    r"\b(\d+)\s*(?:ft\.?|foot|feet)\b[^\n]{0,40}\b12\s*[-/]?\s*2\b"
    r"|\b12\s*[-/]?\s*2\b[^\n]{0,40}\b(\d+)\s*(?:ft\.?|foot|feet)\b",
    re.I,
)


def _nm_12_2_roll_length(item_id: str, item: dict) -> int | None:
    """Footage of a 12-2 NM-B roll from the book id or name. None if it is not one."""
    m = _NM_12_2_ID_LEN.match(item_id or "")
    if m:
        return int(m.group(1))
    name = str((item or {}).get("name") or "")
    if not re.search(r"\b12\s*[-/]?\s*2\b", name, re.I):
        return None
    if not re.search(r"\bnm-?b\b|romex", name, re.I):
        return None
    m = _NM_12_2_NAME_LEN.search(name)
    if not m:
        return None
    return int(m.group(1) or m.group(2))


def _catalog_nm_12_2_rolls(catalog: dict) -> list[tuple[str, int, float | None]]:
    """Book 12-2 NM-B rolls as (id, length_ft, last_price or None). One SKU per length."""
    by_len: dict[int, tuple[str, int, float | None]] = {}
    for item_id, item in (catalog or {}).items():
        if not isinstance(item, dict):
            continue
        length = _nm_12_2_roll_length(str(item_id), item)
        if not length or length <= 0:
            continue
        raw = item.get("last_price")
        try:
            price = float(raw) if raw is not None and str(raw).strip() != "" else None
        except (TypeError, ValueError):
            price = None
        if price is not None and price <= 0:
            price = None
        cur = by_len.get(length)
        if cur is None or (price is not None and (cur[2] is None or price < cur[2])):
            by_len[length] = (str(item_id), length, price)
    return [by_len[k] for k in sorted(by_len)]


def _choose_nm_12_2_rolls(wire_ft: float, catalog: dict) -> list[tuple[str, int]]:
    """Cheapest book 12-2 mix that covers wire_ft; small rolls until a 250-ft is cheaper.

 Footage comes from the caller (non-kitchen path: max(50, devices * 20)).
 When every candidate has a last_price, minimize cost, then purchased feet,
 then roll count. When a price is missing, use up to two of the smallest
 roll, then the larger roll plus a small remainder — "footage is big."
 """
    need = max(0, _ceil(float(wire_ft or 0)))
    if need <= 0:
        return []
    rolls = _catalog_nm_12_2_rolls(catalog)
    if not rolls:
        return []
    priced = all(r[2] is not None for r in rolls)
    best: tuple | None = None
    counts_acc: list[int] = []

    def rec(i: int, covered: int, cost: float, purchased: int) -> None:
        nonlocal best
        if i == len(rolls):
            if covered < need:
                return
            n = sum(counts_acc)
            # Priced: cost first. Unpriced: treat as "footage is big" via the
            # quantity caps below, then minimize purchased feet.
            key = (cost if priced else purchased, purchased, n)
            if best is None or key < best[0]:
                best = (key, list(counts_acc))
            return
        _item_id, length, price = rolls[i]
        max_q = _ceil(need / length)
        if not priced:
            # At most two of the smallest roll; larger sizes fill the rest.
            if i == 0:
                max_q = min(max_q, 2)
        for q in range(0, max_q + 1):
            add = (price or 0.0) * q if priced else 0.0
            counts_acc.append(q)
            rec(i + 1, covered + length * q, cost + add, purchased + length * q)
            counts_acc.pop()

    rec(0, 0, 0.0, 0)
    if best is None:
        item_id, length, _price = rolls[-1]
        return [(item_id, max(1, _ceil(need / length)))]
    out = [(rolls[i][0], q) for i, q in enumerate(best[1]) if q]
    out.sort(key=lambda pair: -next(r[1] for r in rolls if r[0] == pair[0]))
    return out


def _lines_have_nm_12_2(lines: list) -> bool:
    """True when Shop already has a 12-2 NM-B roll, so a second path must not add another."""
    for line in lines:
        name = str(getattr(line, "name", "") or "")
        if re.search(r"\b12\s*[-/]?\s*2\b", name, re.I) and re.search(r"\bnm-?b\b|romex", name, re.I):
            return True
    return False


def _note_last_wire(lines: list, note: str) -> None:
    """Add a note to the most recent 12-2 / 14-2 roll row."""
    for line in reversed(lines):
        if re.search(r"\b1[24]\s*[-/]?\s*2\b", str(getattr(line, "name", "") or ""), re.I):
            line.notes = (f"{line.notes} · {note}" if line.notes else note)
            return


_NM_14_2_ROLLS = (("nm-14-2-50", 50), ("electric-28827469", 250))


def _lines_have_nm_14_2(lines: list) -> bool:
    for line in lines:
        name = str(getattr(line, "name", "") or "")
        if re.search(r"\b14\s*[-/]?\s*2\b", name, re.I) and re.search(r"\bnm-?b\b|romex", name, re.I):
            return True
    return False


def _add_nm_14_2_for_footage(lines: list, catalog: dict, wire_ft: float) -> None:
    """14-2 rolls for new 15A circuits (Ed ): the cheapest mix of the book's 50 ft and 250 ft rolls."""
    need = max(0, _ceil(float(wire_ft or 0)))
    rolls = [(i, n, (catalog.get(i) or {}).get("last_price")) for i, n in _NM_14_2_ROLLS if i in catalog]
    if need <= 0 or not rolls:
        return
    best = None
    small = [r for r in rolls if r[1] == 50]
    big = [r for r in rolls if r[1] == 250]
    for n_big in range(0, _ceil(need / 250.0) + 1):
        rest = max(0, need - 250 * n_big)
        n_small = _ceil(rest / 50.0)
        if n_big and not big or n_small and not small:
            continue
        cost = (n_big * float(big[0][2] or 0) if n_big else 0) + (n_small * float(small[0][2] or 0) if n_small else 0)
        key = (cost, 250 * n_big + 50 * n_small, n_big + n_small)
        if best is None or key < best[0]:
            best = (key, n_big, n_small)
    if not best:
        return
    if best[1]:
        _add(lines, catalog, big[0][0], best[1])
    if best[2]:
        _add(lines, catalog, small[0][0], best[2])


def _add_nm_12_2_for_footage(lines: list, catalog: dict, wire_ft: float) -> None:
    """Shop 12-2 rolls that cover wire_ft. Uses only SKUs already in the book.

 Kitchen pack and the non-kitchen electrical path both call this. If one
 already added a 12-2 mix, the second call is a no-op so Shop stays at
 one wire line (or one cheapest mix) total.
 """
    if _lines_have_nm_12_2(lines):
        return
    for item_id, qty in _choose_nm_12_2_rolls(wire_ft, catalog):
        _add(lines, catalog, item_id, qty)


def _add_elec_nuts_and_staples(lines: list, catalog: dict, *, box_qty: int, wire_ft: float) -> None:
    """Non-kitchen wire nuts and NM staples. Same sku_book keys as the kitchen pack.

 Quantities follow the electrical-formula shape: 4 nuts per box in 50-packs,
 staples at one per 4.5 ft of NM in 500-packs. At least one pack of each
 when the job has named electrical work. Typical small jobs stay at 1 pack
 each, the same as the kitchen pack; a second pack only appears at 13+ boxes
 or 2,250+ ft of wire.
 """
    if box_qty <= 0 and wire_ft <= 0:
        return
    nut_boxes = max(box_qty, 1)
    nut_packs = max(1, _ceil((nut_boxes * 4) / 50.0))
    staple_packs = max(1, _ceil((max(wire_ft, 50.0) / 4.5) / 500.0))
    _add_id(lines, catalog, "electric-esa-50", nut_packs, "wire nuts")
    _add_id(lines, catalog, "electric-nm-staples-500", staple_packs, "NM staples")


def _with_labor_switch_default(job: str, counts, qtys: tuple):
    """ (2026-11-16): a lone "add a new switch" bills 1 Add new switch on the board
 (pricing_engine._stated_switch_count, singular verb is 1) but Shop counted 0. Shop takes the
 same single-pole count labor bills, less the 3-way switches (their own line and pack)."""
    if counts is None or counts.switches:
        return counts, qtys
    from dataclasses import replace as _dc_replace
    from pricing_engine import _stated_switch_count
    from job_counts import stated_three_way
    n = max(0, int(_stated_switch_count(job) or 0) - int(stated_three_way(job).switches_as_switches or 0))
    if not n:
        return counts, qtys
    rec, gfci, _sw, cans = qtys
    return _dc_replace(counts, switches=n), (rec, gfci, n, cans)


def _ours_elec_from_job(job: str):
    """Labor-agreed counts, including a default of 1 when the job asks with no number."""
    try:
        from pricing_engine import ours_elec_counts, elec_labor_qtys
        counts, qtys = ours_elec_counts(job), elec_labor_qtys(job)
        return _with_labor_switch_default(job, counts, qtys)
    except Exception:
        if _shared_elec_counts is None:
            return None, (0, 0, 0, 0)
        c = _shared_elec_counts(job)
        return c, (c.outlets, c.gfci, c.switches, c.recessed)


def _add_named_room_electrical(
    lines: list, catalog: dict, scope: "Scope", *, wire: bool = True, wafers: bool = True
) -> None:
    """Non-kitchen named electric: 12-2 wire, new-work boxes, wafers, devices, nuts and staples.

 Stated counts only; existing book items only. The general path and close-in both use it.
 ``wire=False`` leaves the roll to _add_named_circuits_any_shape, which sizes it by the stated
 amps (15A -> 14/2, ). ``wafers=False`` on a drop ceiling: the lights are the grid's
 light lens, not wafers (test_hold_markup_narrow_scope).
 """
    counts, (rec_n, gfci_n, switch_n, recs_lights) = _ours_elec_from_job(scope.raw)
    recs = rec_n or scope.recs
    cans = recs_lights or scope.cans
    switches = switch_n or scope.switches
    box_qty = (counts.boxes if counts is not None else (recs + gfci_n + switches))
    # Ed 11:17 PM 2026-11-14: replacing an existing GFCI reuses the box.
    # Do not shop a new box, 12-2, or staples for those devices; new outlets still get them.
    try:
        from pricing_engine import replaced_existing_gfci_count
        replaced = min(replaced_existing_gfci_count(scope.raw or ""), gfci_n)
    except Exception:
        replaced = 0
    box_qty = max(0, box_qty - replaced)
    wire_devices = box_qty + cans
    if wire_devices and wire:
        # 20 ft per device/can, 50 ft floor (existing non-kitchen rule).
        # Pick the cheapest book 12-2 mix; 50-ft rolls on small jobs.
        wire_ft = max(50, wire_devices * 20)
        _add_nm_12_2_for_footage(lines, catalog, wire_ft)
    if box_qty:
        parts = []
        if recs:
            parts.append(f"{recs} outlet")
        new_gfci = max(0, gfci_n - replaced)
        if new_gfci:
            parts.append(f"{new_gfci} GFCI")
        if switches:
            parts.append(f"{switches} switch")
        box_note = " + ".join(parts) + " boxes" if parts else "Device boxes"
        _add(lines, catalog, "box-1gang-new", box_qty, box_note)
    if wafers and (cans or "lighting" in (scope.raw or "").lower()):
        _add(lines, catalog, "ce-6in-wafer", max(cans, 1))
    _add_named_elec_devices(lines, catalog, recs, gfci_n, switches)
    if wire_devices or box_qty or recs or gfci_n or switches:
        # non-kitchen electrical jobs get nuts and staples too.
        # Kitchen jobs use the pack below and must not hit this path.
        # Replace-existing-only: wire nuts, no staples (no new NM).
        if wire_devices or box_qty:
            wire_ft = max(50, wire_devices * 20) if wire_devices else 0
            _add_elec_nuts_and_staples(lines, catalog, box_qty=box_qty, wire_ft=wire_ft)
        else:
            _add_id(lines, catalog, "electric-esa-50", 1, "wire nuts")


def _build_materials_core(
    scope: Scope, book: dict, *, usage_config=None, policy_inputs=None
) -> list[Line]:
    catalog = _by_id(book)
    waste = float((book.get("rules") or {}).get("waste_sheet_goods") or 0.15)
    lines: list[Line] = []
    wall_lf = scope.wall_lf
    floor_sf = scope.floor_sf
    height = scope.height or 8.0
    paint_only = bool(_paint_mat and _paint_mat.is_paint_only_job(scope.raw))
    paint_meas = _paint_mat.measure_paint_job(scope.raw) if paint_only and _paint_mat else None

    if paint_only:
        scope.framing = False
        scope.drywall = False
        scope.insulation = False
        scope.electrical = False
        scope.plumbing = False
        scope.bath = False

    if scope.systems:
        lines = _build_systems_materials(scope, book)
        _add_wax_rings(lines, catalog, scope)
        _add_bath_fan_materials(lines, catalog, scope)
        return lines
    import shop_materials

    def exterior_nails(lines: list[Line]) -> list[Line]:
        # Deck / steps / porch / PT asks for galvanized nails even when scope.framing is off.
        # Nails only. No lumber is added for these words.
        if shop_materials.exterior_framing_request(scope):
            _add_framing_nails(lines, catalog, scope, usage_config, policy_inputs)
        return lines

    if scope.open_close:
        lines = _build_open_and_close_materials(scope, book)
        _add_wax_rings(lines, catalog, scope)
        _add_bath_fan_materials(lines, catalog, scope)
        return exterior_nails(lines)
    if scope.close_in:
        lines = _build_close_in_materials(scope, book)
        _add_wax_rings(lines, catalog, scope)
        _add_bath_fan_materials(lines, catalog, scope)
        return exterior_nails(lines)
    if scope.finish:
        lines = _build_finish_materials(scope, book)
        if scope.drywall:
            # Named hang rock on a paint/finish job: same sheets/mud/tape/screws as close-in.
            for line in _build_close_in_materials(scope, book):
                name = str(getattr(line, "name", "") or "")
                if re.search(
                    r"sheetrock|drywall|joint compound|fibatape|fiba\s*tape|corner bead|"
                    r"drywall screw|kilz|easy.?sand|plus.?3|ready-?mixed",
                    name,
                    re.I,
                ):
                    lines.append(line)
        if not _narrow_paint_takeoff(scope.raw or ""):
            _add_wax_rings(lines, catalog, scope)
            _add_bath_fan_materials(lines, catalog, scope)
        return exterior_nails(lines)

    #"Frame walls around 120LF" on its own: the stated frame length sizes the framing
    # rows only (it never becomes insulation, rock, or baseboard lf).
    # a stated frame length sizes the framing rows on any job (it wins over the
    # perimeter / room wall plan); it never feeds insulation, rock, or baseboard.
    stated_frame = float(stated_frame_lf(scope.raw or "") or 0.0) if scope.framing else 0.0
    frame_lf = stated_frame or wall_lf
    if not stated_frame and _room_walls_held(scope):
        frame_lf = 0.0
    # (miss #91e / #90d): the fallback studs and plates only when framing or blocking is named. A demo,
    # surround, cabinet or cleanout job that reads as a rough basement or a renovation buys no studs.
    small_frame = (
        (scope.framing or bool(re.search(r"\bblocking\b", scope.raw or "", re.I)))
        and not frame_lf and not paint_only
        and bool(FRAMING_NAMED_RE.search(_GUT_TO_STUDS.sub(" ", scope.raw or "")))   #: "gut to studs" is demo
        # ET narrow round of bf620b65: a new wall with no length ("Build a new wall.", "Wall off the furnace room.") is
        # the board's length HOLD; the Shop holds with it (FRAMING_HOLD_NAME), no fallback studs or plates. A job that
        # names framing by the word frame / framing keeps 's 8-stud fallback (test_no_length_stays_fallback,
        # "frame interior wall"); that pin is Ed's and is flagged to ET, not changed here.
        and not (new_wall_length_held(scope.raw or "") and not _FRAMING_NAMED.search(scope.raw or ""))
    )
    doors_done = False
    if small_frame:
        _add(lines, catalog, "stud-8-2x4", _FALLBACK_STUDS, "hip / pony wall / beam support — confirm count on site")
        _add(lines, catalog, "stud-8-2x4-prem", _FALLBACK_PLATES, "plates")
        _add_framing_nails(lines, catalog, scope, usage_config, policy_inputs)
        _add(lines, catalog, "shims", 1)

    if scope.framing and frame_lf:
        _add_wall_framing(lines, catalog, scope, frame_lf, floor_sf, usage_config, policy_inputs)
        if scope.doors:
            _add(lines, catalog, "shims", 1)
            if _add_prehung_doors(lines, catalog, scope.raw or "", scope.doors):
                doors_done = True

    if scope.insulation and wall_lf:
        wall_sf = wall_lf * height
        # Knauf R-13 15 in x 32 ft roll ≈ 40 sf
        rolls = _waste(wall_sf / 40.0, waste)
        _add(lines, catalog, "r13-roll", rolls)

    if scope.drywall:
        wall_sf = (wall_lf * height) if wall_lf else 0
        ceiling_sf = floor_sf
        drywall_sf = wall_sf + ceiling_sf
        extra_sheets = 0
        if scope.soffit:
            extra_sheets = 3 if floor_sf >= 700 else 2
        if re.search(r"(?<![-\d])\b(?:less than one sheet|one sheet|1 sheet)\b", scope.raw.lower()):
            sheets = 2
        elif drywall_sf:
            sheets = _waste(drywall_sf / 32.0, waste) + extra_sheets
        else:
            sheets = 0
        rock_note = f"includes {extra_sheets} extra sheets for soffit scraps" if extra_sheets else ""
        _add(lines, catalog, "drywall-12-4x8", sheets, rock_note)
        _add(lines, catalog, "easy-sand-5", max(2, _ceil(sheets / 8)))
        _add(lines, catalog, "fiba-tape", max(1, _ceil(sheets / 10)))
        if scope.basement:
            corners = 4 + (scope.doors * 2)
            if wall_lf and wall_lf > (scope.perimeter_lf or 0):
                corners += 4
            corners = max(8, corners)
        else:
            corners = max(2, 2 + scope.doors)
        _add(lines, catalog, "corner-bead-8", corners)
        _add(lines, catalog, "dw-screw-6-114", max(1, _ceil(sheets / 20)))

    if scope.electrical and not scope.kitchen:
        _add_named_room_electrical(lines, catalog, scope)
    elif scope.kitchen and (scope.cans or "lighting" in scope.raw.lower()) and not re.search(
        r"no cans|without cans|no lighting", scope.raw.lower()
    ):
        _add(lines, catalog, "ce-6in-wafer", max(scope.cans, 1))

    if (scope.plumbing or scope.bath) and not scope.systems:
        # (2:11 PM ET): a toilet reset needs only its wax ring kit; the PVC drain fittings and primer
        # are for other plumbing or bath work named in the job.
        if not _toilet_reset_only_plumbing(scope.raw or "") and not _supply_lines_only_plumbing(scope.raw or ""):
            _add(lines, catalog, "pvc-2-90", 2)
            _add(lines, catalog, "pvc-2-cpl", 2)
            _add(lines, catalog, "pvc-15-45", 1)
            _add_id(lines, catalog, "plumbing-302483", 1, "PVC primer + glue")
        # Ed 2:11 PM: a toilet part ("Reset toilet flange", "toilet seat") is not a toilet to buy.
        import approved_lines as _al_supply

        toilet_named = bool(re.search(rf"\b{_TOILET_NOUN}|\bcommodes?\b", _al_supply.without_toilet_supply_lines(scope.raw or ""), re.I)) or bool(
            _BATH_REMODEL_RE.search(scope.raw or ""))
        #a remove-and-reset toilet goes back; only a new toilet named elsewhere in the job is shopped.
        reset_only = bool(_toilet_reset_count(scope.raw or "")) and not _toilet_new_set_count(scope.raw or "")
        if (scope.bath and toilet_named and not reset_only and not scope.customer_supplies_toilet
                and not _toilet_excluded(scope.raw)):
            # a toilet only when a toilet or a bath remodel is named, never for a vanity or tub alone.
            _add_id(
                lines, catalog, "toilet-glacier-bay-n2428e",
                max(1, _toilet_new_set_count(scope.raw)),
                "Builder-grade toilet",
            )

    if scope.stucco and (wall_lf or floor_sf):
        wall_sf = wall_lf * height if wall_lf else 80
        _add(lines, catalog, "felt-15", max(1, _ceil((wall_sf * 2) / 432.0)), "2 layers under lath")
        _add(lines, catalog, "lath-27x96", _waste(wall_sf / 18.0, waste))
        _add(lines, catalog, "stucco-base", _waste(wall_sf / 22.0, waste), "Use Rapid Set if local is OOS")
        _add(lines, catalog, "rapid-set-50", 2, "Backup if Base Coat 113980 is OOS")
        _add(lines, catalog, "stucco-finish", max(2, _waste(wall_sf / 70.0, 0)))
        _add(lines, catalog, "j-bead", max(1, scope.doors + 1))
        _name_only(lines, 1, "Weep screed at slab", "No true HD weep-screed internet # at local")

    _add_exterior_door_rows(lines, catalog, scope)

    base_removal_only = bool(
        re.search(r"\b(?:remove|demo(?:lish)?|tear\s+out|rip\s+out|pull)\b", scope.raw or "", re.I)
        and not re.search(
            r"\b(?:install|replace|new|reinstall|put\s+(?:in|up|back)|finish|remodel|renovat|frame|sheetrock|drywall)\b",
            scope.raw or "",
            re.I,
        )
    )
    if scope.baseboard and not paint_only and not base_removal_only and not is_caulk_only_job(scope.raw or ""):
        # Stated baseboard footage wins over room perimeter (and removal-only / caulk-only buy none).
        stated_base = _pe_base_lf(scope.raw or "") if (_pe_base_lf and BASEBOARD_NAMED_RE.search(scope.raw or "")) else None
        if stated_base:
            packs = max(1, _ceil((float(stated_base) * (1.0 + waste)) / 120.0))
            _add(lines, catalog, "base-propack-l623", packs, f"{float(stated_base):g} lf stated base + waste. 120 lf/pack")
        elif wall_lf:
            packs = max(1, _ceil((wall_lf * (1.0 + waste)) / 120.0))
            _add(lines, catalog, "base-propack-l623", packs, f"{wall_lf:.0f} lf need + waste. 120 lf/pack")
    casing_lf = 0.0
    if scope.windows:
        casing_lf += scope.windows * 21
    if scope.doors:
        casing_lf += scope.doors * 34
    if casing_lf and not paint_only and not is_caulk_only_job(scope.raw or ""):  #: caulking trim buys no casing
        packs = max(1, _ceil((casing_lf * (1.0 + waste)) / 35.0))
        _add(lines, catalog, "casing-propack-366", packs, f"{casing_lf:.0f} lf door/window casing + waste. 35 lf/pack")
    if scope.paint and paint_meas and (paint_meas.total_gal or paint_meas.pva_gal):
        pva_5 = f"{_paint_mat.PRIMER_LABEL} 5-gal"
        pva_1 = f"{_paint_mat.PRIMER_LABEL} 1-gal"
        pva_added = False
        for qty, name, note in _paint_mat.shop_list(paint_meas):
            if name in (pva_5, pva_1):
                #the same KILZ rule as every other path (1 coat + 10%, 5 gal only when cheaper).
                if not pva_added:
                    pva_area = _paint_mat.new_drywall_sf(scope.raw, paint_meas.wall_sf, paint_meas.ceil_sf)
                    _add_kilz_primer(lines, catalog, pva_area, "New/bare drywall primer. Home Depot only. Not SW primer")
                    pva_added = True
            else:
                _name_only(lines, qty, name, note)
    elif scope.paint and not paint_only:
        _name_only(
            lines,
            1,
            "SuperPaint (SW) 5-gal",
            "Walls. SW charge account. Tint at SW. Do not lock a color SKU.",
        )
        _name_only(
            lines,
            1,
            "Promar ceiling (SW) 5-gal",
            "Ceilings. SW charge account.",
        )
        _name_only(
            lines,
            1,
            "SuperPaint gloss (SW) 1-gal",
            "Trim / doors. SW charge account.",
        )
        if _paint_mat and _paint_mat.wants_pva(scope.raw):
            _add_id(
                lines, catalog, "paint-kilz-pva-primer-1gal", 1,
                "New/bare drywall. Home Depot only. Not SW primer.",
            )
    job_l = scope.raw.lower()
    if re.search(r"\bcrown\b", job_l):
        lf = 6
        m = re.search(r"(\d+)\s*(?:lf|lin|linear)?\s*(?:ft|')?\s*of\s*crown|crown[^\d]{0,12}(\d+)", job_l)
        if m:
            lf = int(m.group(1) or m.group(2))
        _add(lines, catalog, "primelinx-1x4", max(1, _ceil(lf / 8.0)), "crown — confirm profile; primed 1x4 if no crown SKU")
    if re.search(r"\bscribe\b", job_l):
        lf = 8
        m = re.search(r"(\d+)\s*(?:lf|lin|linear)?\s*(?:ft|')?\s*of\s*scribe|scribe[^\d]{0,12}(\d+)", job_l)
        if m:
            lf = int(m.group(1) or m.group(2))
        _add(lines, catalog, "primelinx-1x4", max(1, _ceil(lf / 8.0)), "scribe / cap on hip wall")
    if scope.epoxy:
        sf = _ceil(floor_sf) or 1
        _add_id(
            lines, catalog, "epoxy-rustoleum-epoxyshield-1car", 1,
            f"Epoxy finish for {sf} sf concrete. Qty 1 car. No sf coverage rule.",
        )

    job_k = scope.raw.lower()
    kitchen_punch = bool(scope.kitchen) and bool(re.search(r"\brehang\b", job_k)) and not re.search(
        r"typical kitchen|full kitchen|kitchen remodel|kitchen renovation|demo kitchen",
        job_k,
    )
    kitchen_build = bool(scope.kitchen) and kitchen_cabinets_or_remodel(scope.raw or "")
    if (
        (
            scope.basement
            or scope.renovation
            or (kitchen_build and not kitchen_punch)
            or shop_materials.exterior_framing_request(scope)
        )
        and not scope.systems
        and not paint_only
        and not any("Paslode" in (line.name or "") for line in lines)
        # Ed (Nov 29 2026, ): "Drop the nails." Framing nails only when the job names framing or buys studs
        # (an exterior framing ask keeps its own nails); this replaces 's kitchen / basement galvanized default.
        and not frames_nothing(scope, [getattr(line, "sku_id", "") for line in lines])
    ):
        _add_framing_nails(lines, catalog, scope, usage_config, policy_inputs)

    if scope.kitchen:
        if kitchen_build:
            if not any("shims" in (line.name or "").lower() for line in lines):
                _add(lines, catalog, "shims", 1)
            # no PL Premium 2-pack; single 10 oz tubes (pl-prem-10).
            # Ed (2026-11-14): "1 tube unless 20 cabinets or more". No stated count = 1 tube.
            cabinets = kitchen_cabinet_count(scope.raw or "")
            _add(lines, catalog, "pl-prem-10", pl_premium_tubes(cabinets),
                 f"{cabinets} cabinets stated" if cabinets else "no cabinet count stated")
        punch = kitchen_punch
        sink_on_job = bool(re.search(r"\bsink\b", job_k)) or (
            not punch and re.search(r"typical kitchen|kitchen remodel|full kitchen|kitchen renovation", job_k)
        )
        if sink_on_job and _supply_lines_only_plumbing(scope.raw or ""):
            sink_on_job = False  # "kitchen sink supply lines" names the lines, not a sink to hook up
        if sink_on_job and not re.search(r"no disposal|without disposal|no sink", job_k):
            _add(lines, catalog, "insinkerator-badger-100", 1, "Kitchen sink on the estimate — disposal on the takeoff")
            _add(lines, catalog, "insinkerator-crd-00", 1, "Badger 100 has no power cord — cord kit on the takeoff")
            if not any("PVC" in (line.name or "") for line in lines):
                _add(lines, catalog, "pvc-2-90", 2)
                _add(lines, catalog, "pvc-2-cpl", 2)
                _add(lines, catalog, "pvc-15-45", 1)
                _add_id(lines, catalog, "plumbing-302483", 1, "PVC primer + glue")
        # Same gate labor uses: only when the job asks us to add/replace/move an outlet or GFCI.
        # "Kitchen remodel" / "typical kitchen" alone, or an outlet that is not ours, do not get the pack.
        from pricing_engine import _job_asks_ours_outlet, replaced_existing_gfci_count
        counts, (rec_n, gfci_n, switch_n, recs_lights) = _ours_elec_from_job(scope.raw)
        if _job_asks_ours_outlet(scope.raw):
            box_qty = (counts.boxes if counts is not None else (rec_n + gfci_n + switch_n)) or 1
            try:
                replaced = min(replaced_existing_gfci_count(scope.raw or ""), gfci_n)
            except Exception:
                replaced = 0
            if replaced:
                raw_boxes = counts.boxes if counts is not None else (rec_n + gfci_n + switch_n)
                box_qty = max(0, raw_boxes - replaced)
            # Same footage rule as the non-kitchen path: 20 ft per box or can, 50 ft floor.
            # A fixed 50-ft roll under-covered "Kitchen remodel, 6 outlets, 2 GFCIs" (8 × 20 = 160 ft).
            cans = recs_lights or 0
            wire_devices = box_qty + cans
            if wire_devices or box_qty:
                _add_nm_12_2_for_footage(lines, catalog, max(50, wire_devices * 20))
                _add_id(lines, catalog, "box-1gang-new", box_qty, "New-work nail-on. Not old-work B120R.")
            if box_qty or rec_n or gfci_n or switch_n or wire_devices:
                _add_id(lines, catalog, "electric-esa-50", 1, "wire nuts")
            if wire_devices or box_qty:
                _add_id(lines, catalog, "electric-nm-staples-500", 1, "NM staples")
        _add_named_elec_devices(lines, catalog, rec_n, gfci_n, switch_n)
        if not scope.paint and re.search(r"typical kitchen|kitchen remodel", job_k):
            _name_only(
                lines, 1, "SuperPaint (SW) 5-gal",
                "Walls. SW charge account. Tint at SW. Do not lock a color SKU.",
            )
            _name_only(
                lines, 1, "SuperPaint gloss (SW) 1-gal",
                "Trim. SW charge account.",
            )
            if _paint_mat and _paint_mat.wants_pva(scope.raw):
                _add_id(
                    lines, catalog, "paint-kilz-pva-primer-1gal", 1,
                    "New/bare drywall. Home Depot only. Not SW primer.",
                )
        if re.search(r"\btrim\b|baseboard|3-1/4", job_k) or re.search(r"typical kitchen|kitchen remodel", job_k):
            # (miss #91c / #90a): a base pack only when baseboard is named, not on a cabinet or
            # kitchen remodel. Casing stays with trim / the remodel. Never duplicate packs already added above.
            base_name = (catalog.get("base-propack-l623") or {}).get("name")
            casing_name = (catalog.get("casing-propack-366") or {}).get("name")
            if (
                BASEBOARD_NAMED_RE.search(job_k)
                and not base_removal_only
                and not any(getattr(l, "sku_id", "") == "base-propack-l623" or (base_name and l.name == base_name) for l in lines)
            ):
                _add(lines, catalog, "base-propack-l623", 1, "leftover-OK")
            if not any(getattr(l, "sku_id", "") == "casing-propack-366" or (casing_name and l.name == casing_name) for l in lines):
                _add(lines, catalog, "casing-propack-366", 1)
        if re.search(r"backsplash|splash", job_k):
            _name_only(lines, 1, BACKSPLASH_TILE_NAME, "Name-only. Do not invent a splash SKU")

    if scope.paint and _small_trim_kit_job(scope.raw or ""):
        # ("Raise it" / "Go"): a trim-only paint job buys the small trim kit's parts, not the room kit.
        for sku in _paint_mat.SMALL_KIT_SKUS:
            _add_id(lines, catalog, sku, 1, "Small trim kit" + (": one roll is the job's share" if "frogtape" in sku else ""))
    elif scope.paint:
        _add_id(lines, catalog, "plastic-hdx-9x12-3pk", 1, "Consumable over the canvas cloths on the truck.")
        _add_id(lines, catalog, "tape-scotchblue-2090-6pk", 1, "Blue painter's tape")
    if scope.paint or scope.baseboard or scope.doors:
        sku, qty, note = _caulk_line(_caulk_trim_lf(scope))
        _add_id(lines, catalog, sku, qty, note)
    if scope.drywall or scope.paint or _heavy_mud(scope):
        _add_id(lines, catalog, "n95-3m-8210-20pk", 1, "Sanding / dust.")
    raw_job = scope.raw or ""
    #"Install 2 interior doors" / "Hang 2 doors" are the prehung install the quote prices
    # (Colonist 30x80 LH by default), same as the word prehung.
    #an exterior / entry door is not an interior Colonist; read the rest of the job.
    door_job, ext_doors = _interior_door_job(raw_job)
    door_n = scope.doors
    if ext_doors and door_job and _shared_count_doors is not None:
        door_n = _shared_count_doors(door_job)
    if not doors_done and door_job and (
        _PREHUNG_WORD_RE.search(door_job) or (door_n and installing_prehung_doors(door_job))
    ):
        specs_n = len(_parse_door_specs_detailed(door_job, 0))
        _add_prehung_doors(lines, catalog, door_job, door_n or specs_n or 1)
    elif not doors_done and _SLAB_DOOR_RE.search(raw_job):
        m_slab = re.search(
            r"\b(\d+)\s+(?:new\s+)?(?:interior\s+)?(?:door\s+slabs?|slab\s+doors?)",
            _jc_strip_size_pairs(raw_job),
            re.I,
        )
        slab_n = int(m_slab.group(1)) if m_slab else (scope.doors or 1)
        privacy = slab_n if _DOOR_PRIVACY_RE.search(raw_job) and not _DOOR_OTHER_ROOM_RE.search(raw_job) else 0
        if not _door_owner_supplied(raw_job):
            _add_door_knobs(lines, catalog, privacy, slab_n - privacy, "slab door")
    if _SMOKE_CO_RE.search(raw_job) and not _is_electrical_formula_job(raw_job):
        _add_id(lines, catalog, "electric-firstalert-sc9120b", _smoke_co_count(raw_job), "Match AHJ — confirm count")
    _add_wax_rings(lines, catalog, scope)
    rows_before_fan = len(lines)
    _add_bath_fan_materials(lines, catalog, scope)
    # A grille swap alone is the grille row only: no bags, vac bags, or rags.
    # 11:17 PM: a replace of an existing GFCI is device + nuts only, no bag tail.
    grille_alone = (
        rows_before_fan == 0
        and _bath_fan_grille_only is not None
        and _bath_fan_grille_only(raw_job)
    )
    if lines and not grille_alone and not _is_narrow_trim_scope(scope) and not _is_existing_gfci_replace_only(scope):
        _add_id(lines, catalog, "jobsite-husky-42gal-bags-50", 1, "Most jobs.")
        _add_id(lines, catalog, "jobsite-ridgid-vf3502-bags", 1, "Consumable for the vac on the truck.")
        _add_id(lines, catalog, "rags-hdx-cotton-6ct", 1, "Rags only. Paper towels are the next line.")
        _name_only(
            lines, 1, "Paper towels",
            "Name-only. The rags SKU does not cover towels. "
            "Only HD bulk pack is a 20-roll carton ($68.86, ship-to-store); not put on the line.",
        )

    # Never emit banned stucco cement / mason mix
    banned = {"112571", "100318510", "100318484", "100318450"}
    cleaned = []
    for line in lines:
        if line.internet in banned:
            continue
        if line.internet and line.internet not in ALLOWED_INTERNETS:
            line.internet = ""
        cleaned.append(line)
    return cleaned


def _heavy_mud(scope: Scope) -> bool:
    """Stucco, masonry, or a lot of spackle — mixer and hose come off the truck."""
    if scope.stucco or scope.masonry:
        return True
    job = scope.raw.lower()
    if re.search(r"\bspackle|\bspackling|\btape and mud|\bhang and finish", job):
        return True
    return bool(scope.drywall and (scope.basement or scope.renovation))


def pack_list(scope: Scope) -> list[str]:
    tools: list[str] = []
    job = scope.raw.lower()
    if scope.systems:
        tools = [
            "drop cloths",
            "shop vac",
            "broom",
            "5-gal bucket",
            "extension cord / work light",
            "contractor bags",
        ]
        if scope.electrical or scope.rewire or scope.panel_upgrade:
            tools.extend([
                "wire strippers",
                "NM cutter",
                "voltage tester",
                "screwdrivers / nut drivers",
                "fish tape (if fishing)",
            ])
        if scope.panel_upgrade:
            tools.extend([
                "hammer drill (service / ground)",
                "channel locks",
                "knockout set / hacksaw (service)",
            ])
        if scope.plumbing or scope.repipe:
            tools.extend([
                "PEX-B crimp or cinch tool (owned)",
                "tubing cutter",
                "channel locks",
                "torch only if sweating adapters",
            ])
        if scope.heat:
            tools.extend([
                "gas wrench / pipe wrench",
                "combustion analyzer if you carry one",
                "bucket",
            ])
        if scope.roof_coat:
            tools.extend([
                "roof roller / brush (or buy on list)",
                "ladder / roof harness if needed",
            ])
        if scope.dump_haul:
            tools.extend(["dump run — trailer / straps", "demo bars"])
        seen: set[str] = set()
        out: list[str] = []
        for t in tools:
            if t not in seen:
                seen.add(t)
                out.append(t)
        return out
    if scope.open_close:
        tools = [
            "drop cloths",
            "shop vac",
            "broom",
            "5-gal bucket",
            "plastic / zipper if you carry it",
            "drywall T-square",
            "screw gun",
            "mud pan / knives",
            "utility knife",
            "6-ft ladder",
        ]
        seen = set(); out = []
        for x in tools:
            if x not in seen:
                seen.add(x); out.append(x)
        return out
    if scope.close_in:

        tools = [
            "drop cloths",
            "shop vac",
            "broom",
            "5-gal bucket",
            "extension cord / work light",
            "drywall T-square",
            "screw gun",
            "mud pan / knives",
            "utility knife",
            "6-ft ladder",
            "stilts or bench if you carry them",
        ]
        if scope.insulation:
            tools.append("utility knife / insulation bayonet")
        if scope.doors or scope.baseboard or re.search(r"\btrim\b", job):
            tools.extend(["finish nailer", "4-ft level", "shims", "miter saw (owned)"])
        if re.search(r"\btile\b|\bhardie\b|\bcement\s*board\b", job):
            tools.extend(["Hardieblade on circular saw", "tile trowel if setting tile"])
        seen = set(); out = []
        for t in tools:
            if t not in seen:
                seen.add(t); out.append(t)
        return out
    if scope.finish:
        tools = [
            "drop cloths",
            "shop vac",
            "broom",
            "5-gal bucket",
            "extension cord / work light",
            "caulk gun",
            "paint roller frames / trays (or buy)",
            "wire strippers",
            "voltage tester",
            "screwdrivers / nut drivers",
            "channel locks",
            "stud finder",
        ]
        seen = set(); out = []
        for t in tools:
            if t not in seen:
                seen.add(t); out.append(t)
        return out
    most = bool(

        scope.framing
        or scope.basement
        or scope.renovation
        or scope.drywall
        or scope.paint
        or scope.stucco
        or scope.masonry
        or scope.electrical
        or scope.doors
        or scope.baseboard
        or scope.plumbing
        or scope.bath
        or scope.epoxy
        or scope.exterior_door
    )
    if most:
        tools.extend(
            [
                "drop cloths",
                "shop vac",
                "leaf blower",
                "broom",
                "knee pads",
                "5-gal bucket",
                "extension cord / work light",
            ]
        )
    if scope.framing or scope.basement or scope.renovation:
        tools.extend(["circular saw", "speed square", "4-ft level", "hammer or Paslode (owned)", "chalk line"])
    if _heavy_mud(scope):
        tools.extend(["mixer (paddle)", "hose", "mixing tub"])
    if scope.stucco:
        tools.extend(["aviation snips", "hawk and trowel", "margin trowel", "extra buckets", "spray bottle"])
    if scope.framing or scope.stucco or scope.masonry:
        tools.extend(["hammer drill", "masonry bit"])
    if scope.drywall:
        tools.extend(["drywall T-square", "screw gun", "mud pan / knives"])
    trim_job = bool(
        scope.doors
        or scope.exterior_door
        or scope.baseboard
        or re.search(r"\btrim\b|\bcasing\b|\bdoor slabs?\b", job)
    )
    if trim_job:
        tools.extend(["finish nailer"])
    if scope.doors or scope.exterior_door:
        tools.extend(["shims", "4-ft level", "hole saw if lockset is not bored"])
    if scope.paint:
        tools.extend(["caulk gun"])
    if scope.bath or scope.plumbing:
        tools.extend(["channel locks", "wax ring on the list", "bucket"])
    if scope.electrical:
        tools.extend(["wire strippers", "voltage tester"])
        if not scope.kitchen or scope.cans or "lighting" in job:
            tools.extend(["hole saw for cans"])
    if scope.dump_haul:
        tools.extend(["dump run — trailer / straps"])
    if scope.kitchen:
        tools.extend(
            [
                "4-ft level",
                "drill",
                "hole saw",
                "jigsaw / oscillating tool",
                "PVC cutter",
                "channel locks",
                "caulk gun",
                "stud finder",
                "demo bars",
                "contractor bags",
            ]
        )
        if re.search(r"backsplash|splash", job):
            tools.extend(["tile trowel"])
        if re.search(r"outlet|gfci|electrical", job):
            tools.extend(["wire strippers", "voltage tester"])
    # unique, keep order
    seen = set()
    out = []
    for t in tools:
        if t not in seen:
            seen.add(t)
            out.append(t)
    return out


def assumptions(scope: Scope) -> list[str]:
    lines = [
        f"Store context: Home Depot the sample store. Live stock/price is the owner's assistant after this list.",
        "Never checkout from this app. Lumber is hand-select / separate ticket unless Ed says delivery.",
    ]
    if scope.close_in:
        lines.append(
            f"Full close-in takeoff @ ~{(_systems_living_and_stories(scope)[0]):.0f} sf living. "
            "Insulation + drywall hang/tape/mud + trim. No Romex/PEX/panel (that was systems/rough MEP)."
        )
    if scope.finish:
        lines.append(
            f"Finish / trim-out takeoff @ ~{(_systems_living_and_stories(scope)[0]):.0f} sf living. "
            "Paint, devices, finish plumbing trim, registers, hardware. No drywall hang / no rough MEP."
        )
    if scope.basement or re.search(r"\bslab\b", scope.raw.lower()):
        lines.append(
            f"2x4 walls 16 in OC, {scope.height:.0f} ft plates, PT sill + gasket + Tapcons at slab. "
            "Paslode nails on the buy list (gun owned)."
        )
    elif scope.renovation:
        lines.append(
            f"2x4 walls 16 in OC, {scope.height:.0f} ft plates. Lumber is HAND-SELECT / SEPARATE TICKET. "
            "Paslode nails on the buy list (gun owned)."
        )
    elif scope.framing:
        lines.append("Short framing punch: 2x4s for hip/pony wall or beam wrap. Confirm stud count on site.")
    if scope.floor_sf:
        lines.append(
            f"Takeoff used {scope.width:g}x{scope.length:g} = {scope.floor_sf:.0f} sf floor"
            + (f", ~{scope.wall_lf:.0f} lf walls" if scope.wall_lf else "")
            + (f" ({scope.wall_lf_note.rstrip('.')})." if scope.wall_lf_note else ".")
        )
    if scope.soffit:
        lines.append("Soffit is folded into extra 2x4s and 2–3 rock sheets (scraps). No separate soffit line.")
    if scope.stucco:
        lines.append("If Base Coat 113980 is OOS at local, use Rapid Set 50 lb 202207960 and mix small.")
    lines = lines[:6]
    if re.search(r"\bdoors?\b", scope.raw or "", re.I) and _door_owner_supplied(scope.raw or ""):
        lines.append("Owner-supplied door(s): no door or knob row on the list. Confirm hardware.")
    return lines


def unique_path(folder: Path, name: str) -> Path:
    path = folder / name
    if not path.exists():
        return path
    stem, suffix = path.stem, path.suffix
    n = 2
    while True:
        candidate = folder / f"{stem} ({n}){suffix}"
        if not candidate.exists():
            return candidate
        n += 1


def _write_takeoff_table(ws, row: int, rows: list[dict], bold, normal, thin, wrap) -> int:
    for col, heading in enumerate(["Qty", "Name", "Internet #", "Last HD $", "Extended", "Notes"], 1):
        cell = ws.cell(row=row, column=col, value=heading)
        cell.font = bold
        cell.border = thin
    row += 1
    for item in rows:
        ws.cell(row=row, column=1, value=item.get("qty")).font = normal
        ws.cell(row=row, column=1).alignment = Alignment(horizontal="center", vertical="top")
        name_cell = ws.cell(row=row, column=2, value=item.get("name") or "")
        name_cell.font = normal
        name_cell.alignment = wrap
        ws.cell(row=row, column=3, value=item.get("internet #") or "").font = normal
        ws.cell(row=row, column=4, value=item.get("last known HD price") or "").font = normal
        ws.cell(row=row, column=5, value=item.get("extended") or "").font = normal
        note_cell = ws.cell(row=row, column=6, value=item.get("notes") or "")
        note_cell.font = normal
        note_cell.alignment = wrap
        note = str(item.get("notes") or "")
        if len(note) > 40:
            ws.row_dimensions[row].height = 30
        row += 1
    return row

def add_takeoff_sheet(
    wb,
    rows: list[dict],
    tools: list[str],
    notes: list[str],
    job: str = "",
    totals: dict | None = None,
    *,
    use_active: bool = False,
    formula_rows: list[dict] | None = None,
    electric_rows: list[dict] | None = None,
):
    """Add a Shop takeoff worksheet. Not a customer quote. Never checkout."""
    if use_active:
        ws = wb.active
        ws.title = "Shop takeoff"
    else:
        for existing in list(wb.sheetnames):
            if existing.casefold() in {"takeoff", "shop takeoff"}:
                del wb[existing]
        ws = wb.create_sheet("Shop takeoff")
    ws.page_setup.paperSize = ws.PAPERSIZE_LETTER
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.page_margins.left = 0.5
    ws.page_margins.right = 0.5
    ws.page_margins.top = 0.5
    ws.page_margins.bottom = 0.5
    ws.column_dimensions["A"].width = 8
    ws.column_dimensions["B"].width = 48
    ws.column_dimensions["C"].width = 16
    ws.column_dimensions["D"].width = 14
    ws.column_dimensions["E"].width = 12
    ws.column_dimensions["F"].width = 48
    header_font = Font(name="Calibri", size=16, bold=True, color="006699")
    sub_font = Font(name="Calibri", size=9, color="555555")
    bold = Font(name="Calibri", size=11, bold=True)
    normal = Font(name="Calibri", size=10)
    thin = Border(bottom=Side(style="thin", color="AAAAAA"))
    wrap = Alignment(wrap_text=True, vertical="top")

    ws.merge_cells("A1:F1")
    ws["A1"] = "Shop takeoff"
    ws["A1"].font = header_font
    ws.merge_cells("A2:F2")
    import os as _os
    _trial = _os.environ.get("ESTIMATOR_TRIAL", "").strip().lower() in {"1", "true", "yes"} or _os.environ.get("ESTIMATOR_STAGING", "").strip().lower() in {"1", "true", "yes"}
    _lab_banner = Path(__file__).resolve().parent / "lab_shop_banner.py"
    _lab_text = ""
    if _lab_banner.is_file():
        try:
            _ns: dict = {}
            exec(_lab_banner.read_text(encoding="utf-8"), _ns)
            _lab_text = str(_ns.get("SHOP_LIST_BANNER") or "")
        except OSError:
            _lab_text = ""
    if _lab_text:
        ws["A2"] = _lab_text
    elif _trial:
        ws["A2"] = "Estimator Takeoff — shop list (trial · not a customer quote)"
    else:
        ws["A2"] = "The Remediation Tech — shop list (not a customer quote)"
    ws["A2"].font = sub_font
    ws.merge_cells("A3:F3")
    ws["A3"] = f"Home Depot the sample store  |  {date.today().isoformat()}  |  Do not checkout"
    ws["A3"].font = sub_font
    # (11:17 AM ET): Shop HOLDs warn, not block. HOLD rows print "Confirm before buying", with
    # one count line under the header (row 4 was blank, so no row below moves).
    import shop_materials as _shop_confirm

    rows, _to_confirm = _shop_confirm.confirm_before_buying(rows)
    if _to_confirm:
        ws.merge_cells("A4:F4")
        ws["A4"] = _shop_confirm.confirm_count_line(_to_confirm)
        ws["A4"].font = Font(name="Calibri", size=10, bold=True)

    row = 5
    if (job or "").strip():
        ws["A5"] = "Job"
        ws["A5"].font = bold
        ws.merge_cells("B5:F5")
        ws["B5"] = job.strip()
        ws["B5"].font = normal
        ws["B5"].alignment = wrap
        ws.row_dimensions[5].height = min(60, 15 + 12 * max(1, len(job) // 80))
        row = 7

    row = _write_takeoff_table(ws, row, rows, bold, normal, thin, wrap)

    if formula_rows:
        row += 1
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=6)
        title = ws.cell(
            row=row,
            column=1,
            value="PEX-B and PVC formula — this is the buy. The old coil starter is not repeated.",
        )
        title.font = bold
        row += 1
        row = _write_takeoff_table(ws, row, formula_rows, bold, normal, thin, wrap)

    if electric_rows:
        row += 1
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=6)
        title = ws.cell(
            row=row,
            column=1,
            value="Electrical formula — this is the buy. The old wire starter is not repeated.",
        )
        title.font = bold
        row += 1
        row = _write_takeoff_table(ws, row, electric_rows, bold, normal, thin, wrap)

    if totals:
        row += 1
        rate_pct = round(float(totals.get("tax_rate") or 0) * 100)
        ws.cell(row=row, column=4, value="Materials subtotal").font = bold
        ws.cell(row=row, column=5, value=f"${totals['materials_subtotal']:,.2f}").font = bold
        row += 1
        ws.cell(row=row, column=4, value=f"PA sales tax {rate_pct}%").font = normal
        ws.cell(row=row, column=5, value=f"${totals['tax']:,.2f}").font = normal
        row += 1
        ws.cell(row=row, column=4, value="Materials total").font = bold
        ws.cell(row=row, column=5, value=f"${totals['materials_total']:,.2f}").font = bold
        row += 1
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=6)
        tip = ws.cell(
            row=row,
            column=1,
            value=(
                f"Priced {totals['priced_lines']} lines; "
                f"{totals['unpriced_lines']} still need an HD look-up (not in $)."
            ),
        )
        tip.font = sub_font

    row += 1
    ws.cell(row=row, column=1, value="PACK THE TRUCK").font = bold
    row += 1
    for tool in tools:
        ws.cell(row=row, column=1, value="☐").font = normal
        ws.merge_cells(start_row=row, start_column=2, end_row=row, end_column=6)
        ws.cell(row=row, column=2, value=tool).font = normal
        row += 1

    row += 1
    ws.cell(row=row, column=1, value="NOTES / ASSUMPTIONS").font = bold
    row += 1
    for note in notes:
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=6)
        cell = ws.cell(row=row, column=1, value=f"• {note}")
        cell.font = normal
        cell.alignment = wrap
        ws.row_dimensions[row].height = 18
        row += 1

    row += 1
    ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=6)
    # Do not scrape Home Depot. The only exception is hd_refresh/hd_refresh.py.
    
    foot = ws.cell(row=row, column=1, value="Do not checkout. Do not scrape Home Depot. the owner's assistant checks live local stock.")
    foot.font = sub_font
    return ws

def create_spreadsheet(
    rows: list[dict],
    tools: list[str],
    notes: list[str],
    job: str = "",
    totals: dict | None = None,
    formula_rows: list[dict] | None = None,
    electric_rows: list[dict] | None = None,
) -> bytes:
    if Workbook is None:
        raise RuntimeError("pip install openpyxl")
    wb = Workbook()
    add_takeoff_sheet(
        wb, rows, tools, notes, job, totals=totals, use_active=True,
        formula_rows=formula_rows, electric_rows=electric_rows,
    )
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()

def _format_row_line(row: dict) -> str:
    return (
        f"{row['qty']}\t{row['name']}\t{row['internet #']}\t"
        f"{row.get('last known HD price') or ''}\t{row.get('extended') or ''}\t{row['notes']}"
    )

def format_text(
    rows: list[dict],
    tools: list[str],
    notes: list[str],
    totals: dict | None = None,
    formula_rows: list[dict] | None = None,
    electric_rows: list[dict] | None = None,
) -> str:
    out = ["Estimator Takeoff  |  The Remediation Tech shop list  |  " + date.today().isoformat(), ""]
    out.append("CURRENT LIST")
    out.append("QTY\tNAME\tINTERNET #\tLAST HD PRICE\tEXTENDED\tNOTES")
    for row in rows:
        out.append(_format_row_line(row))
    out.append("")
    if formula_rows:
        out.append("PEX-B AND PVC FORMULA — this is the buy. The old coil starter is not repeated.")
        out.append("QTY\tNAME\tINTERNET #\tLAST HD PRICE\tEXTENDED\tNOTES")
        for row in formula_rows:
            out.append(_format_row_line(row))
        out.append("")
    if electric_rows:
        out.append("ELECTRICAL FORMULA — this is the buy. The old wire starter is not repeated.")
        out.append("QTY\tNAME\tINTERNET #\tLAST HD PRICE\tEXTENDED\tNOTES")
        for row in electric_rows:
            out.append(_format_row_line(row))
        out.append("")
    if totals:
        rate_pct = round(float(totals.get("tax_rate") or 0) * 100)
        out.append(
            f"MATERIALS SUBTOTAL  ${totals['materials_subtotal']:,.2f}  "
            f"({totals['priced_lines']} priced / {totals['unpriced_lines']} unpriced)"
        )
        out.append(f"PA SALES TAX {rate_pct}%  ${totals['tax']:,.2f}")
        out.append(f"MATERIALS TOTAL  ${totals['materials_total']:,.2f}")
        out.append("")
    out.append("PACK THE TRUCK")
    for t in tools:
        out.append(f"- [ ] {t}")
    out.append("")
    out.append("ASSUMPTIONS")
    for n in notes:
        out.append(f"- {n}")
    out.append("")
    # Do not scrape Home Depot. The only exception is hd_refresh/hd_refresh.py.
    
    out.append("Do not checkout. Do not scrape Home Depot. the owner's assistant checks live local stock.")
    return "\n".join(out)


PA_SALES_TAX = 0.06  # PA state sales tax on materials


def materials_totals(rows: list[dict], tax_rate: float = PA_SALES_TAX) -> dict:
    """Sum extended from priced rows; tax on that subtotal. Unpriced lines stay out of the $."""
    from decimal import Decimal

    from money import money

    sub_acc = Decimal("0")
    priced = 0
    unpriced = 0
    for row in rows:
        if row.get("status") in {"HOLD", "review"} or row.get("from_inventory"):
            unpriced += 1
            continue
        ext = _finite_money(row.get("extended"))
        if ext is None:
            # try qty * unit if extended blank
            unit = _finite_money(row.get("last known HD price"))
            qty = row.get("qty")
            if (
                unit is not None
                and isinstance(qty, (int, float))
                and math.isfinite(float(qty))
            ):
                got_ext = money(Decimal(str(qty)) * Decimal(str(unit)))
                ext = None if got_ext is None else float(got_ext)
        cents = money(ext) if ext is not None else None
        if cents is None or not cents.is_finite():
            unpriced += 1
            continue
        sub_acc += cents
        priced += 1
    sub_dec = money(sub_acc) or Decimal("0.00")
    tax_dec = money(sub_dec * Decimal(str(tax_rate))) or Decimal("0.00")
    total_dec = money(sub_dec + tax_dec) or Decimal("0.00")
    sub = float(sub_dec)
    tax = float(tax_dec)
    total = float(total_dec)
    return {
        "materials_subtotal": sub,
        "tax_rate": tax_rate,
        "tax": tax,
        "materials_total": total,
        "priced_lines": priced,
        "unpriced_lines": unpriced,
    }


def _truthy_flag(value) -> bool:
    """True for a non-blank truthy boolean flag (never True for NaN/None/'')."""
    if _is_blank_cell(value):
        return False
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes"}
    return bool(value)


def normalize_materials_rows(rows: list | None) -> list[dict]:
    """Editor or takeoff rows → shop-list rows with recalculated extended.

 Accepts either takeoff keys (name / internet # / qty / last known HD price)
 or short editor keys (item / sku / qty / unit_price). Blank item rows drop.
 """
    out: list[dict] = []
    for raw in rows or []:
        if not isinstance(raw, dict):
            continue
        name = ""
        for key in ("name", "item", "description"):
            piece = raw.get(key)
            if _is_blank_cell(piece):
                continue
            piece = str(piece).strip()
            if piece:
                name = piece
                break
        if not name:
            continue
        sku = ""
        for key in ("internet #", "sku", "internet"):
            piece = raw.get(key)
            if _is_blank_cell(piece):
                continue
            piece = str(piece).strip()
            if piece:
                sku = piece
                break
        if not sku:
            sku = "(name only)"
        qty_raw = raw.get("qty")
        if qty_raw in (None, ""):
            qty_raw = raw.get("quantity")
        if _is_blank_cell(qty_raw):
            qty = 0.0
        else:
            try:
                qty = float(qty_raw)
            except (TypeError, ValueError):
                qty = 0.0
        if not math.isfinite(qty) or qty < 0:
            qty = 0.0
        # Prefer whole counts when the value is whole.
        qty_out: int | float = int(qty) if float(qty).is_integer() else round(qty, 2)
        hd_price = raw.get("last known HD price")
        if hd_price not in (None, "") and not _is_blank_cell(hd_price):
            unit = _finite_money(hd_price)
        else:
            unit = _finite_money(raw.get("unit_price"))
        price_str = ""
        if unit is not None:
            price_str = f"${unit:,.2f}"
        elif not _is_blank_cell(hd_price) and str(hd_price or "").strip():
            price_str = str(hd_price).strip()
        if raw.get("status") == "HOLD":
            # A HOLD carries no price. a caulk HOLD keeps its one-tube count (never qty 0).
            keep_count = str(raw.get("sku_id") or "") in (CAULK_TUBE_ID, SILICONE_TUBE_ID) or name == CAULK_SINGLE_NAME
            qty_out, unit, price_str = (qty_out if keep_count else 0), None, ""
        ext = round(float(qty_out) * unit, 2) if unit is not None else None
        notes_raw = raw.get("notes")
        notes = "" if _is_blank_cell(notes_raw) else str(notes_raw).strip()
        out.append(
            {
                "qty": qty_out,
                "name": name,
                "internet #": sku,
                "last known HD price": price_str,
                "extended": f"${ext:.2f}" if ext is not None else "",
                "notes": notes,
                **{k: raw[k] for k in ("sku_id", "billing_group", "status", "policy_version") if k in raw and not _is_blank_cell(raw[k])},
                **{k: True for k in ("covered_by_package", "from_inventory") if _truthy_flag(raw.get(k))},
            }
        )
    return out


def materials_editor_frame(rows: list | None) -> list[dict]:
    """Shop rows → short columns for the Streamlit materials editor."""
    frame: list[dict] = []
    for row in normalize_materials_rows(rows):
        unit = _finite_money(row.get("last known HD price"))
        frame.append(
            {
                "item": row.get("name") or "",
                "sku": row.get("internet #") or "",
                "qty": row.get("qty") if row.get("qty") not in (None, "") else 0,
                "unit_price": float(unit) if unit is not None else None,
                #a visible HOLD beside the (numeric) unit price for unpriced rows. Display
                # only: normalize_materials_rows drops it, so qty / totals / saved rows are unchanged.
                "price_flag": "HOLD" if unit is None or row.get("status") == "HOLD" else "",
                "notes": row.get("notes") or "",
                **{k: row[k] for k in ("sku_id", "billing_group", "status", "policy_version") if k in row},
                **{k: True for k in ("covered_by_package", "from_inventory") if _truthy_flag(row.get(k))},
            }
        )
    return frame


def clean_editor_records(records) -> list[dict]:
    """Copy editor rows. Blank and NaN cells become None. A NaN PO box becomes False."""
    cleaned: list[dict] = []
    for raw in records or []:
        if not isinstance(raw, dict):
            continue
        row: dict = {}
        for key, value in raw.items():
            if _is_blank_cell(value):
                row[key] = False if key == "po" else None
            else:
                row[key] = value
        cleaned.append(row)
    return cleaned


def apply_materials_edits(
    rows: list | None,
    *,
    tax_rate: float = PA_SALES_TAX,
    tools: list | None = None,
    assumptions: list | None = None,
    formula_rows: list | None = None,
    electric_rows: list | None = None,
    text: str = "",
) -> dict:
    """Normalize edited commodity rows and refresh materials totals."""
    normalized = normalize_materials_rows(rows)
    policy_info = {}
    if any(row.get("policy_version") for row in normalized):
        import shop_materials
        policy_info = {"policy_version": 1,
                       "holds": [row["notes"] + " — " + row["name"] for row in normalized if row.get("status") == "HOLD"],
                       "customer_consumables": shop_materials.customer_rollup(normalized)}
    f_rows = list(formula_rows or [])
    e_rows = list(electric_rows or [])
    totals = materials_totals(normalized + f_rows + e_rows, tax_rate=tax_rate)
    return {
        **policy_info,
        "rows": normalized,
        "formula_rows": f_rows,
        "electric_rows": e_rows,
        "tools": list(tools or []),
        "assumptions": list(assumptions or []),
        "text": text or "",
        **totals,
    }

def _pipe_living_sf(text: str) -> Optional[float]:
    """Stated square feet. No 1,200 default."""
    if _pe_living_sf is not None:
        parsed = _pe_living_sf(text)
        if parsed:
            return float(parsed)
    match = re.search(r"(\d{1,3}(?:,\d{3})+|\d{3,5})\s*(?:sq\.?\s*ft|sqft|sf|square\s*feet)\b", text or "", re.I)
    if not match:
        return None
    n = float(match.group(1).replace(",", ""))
    if 200 <= n <= 20000:
        return n
    return None


def _pipe_bedrooms(text: str) -> Optional[int]:
    match = re.search(r"(\d+)\s*-?\s*bed(?:room)?s?\b", text or "", re.I)
    if not match:
        return None
    n = int(match.group(1))
    return n if 1 <= n <= 12 else None


def _pipe_baths(text: str) -> Optional[float]:
    """1.5 bath, 2 bath, 2 full bathrooms, 2 1/2 bath, 2 full and 1 half bath, or 2 and a half bath."""
    raw = text or ""
    match = re.search(
        r"(\d+)\s+full(?:\s+bath(?:room)?s?)?\s*(?:,|and|&|\+)\s*(\d+)\s+(?:half|1\s*/\s*2)\s+bath(?:room)?s?\b",
        raw,
        re.I,
    )
    if match:
        n = float(match.group(1)) + 0.5 * float(match.group(2))
        return n if 0.5 <= n <= 12 else None
    match = re.search(
        r"(\d+)\s*(?:and\s+a\s+half|and\s+a\s+|[- ])\s*(?:1\s*/\s*2\s*)?bath(?:room)?s?\b",
        raw,
        re.I,
    )
    if match and re.search(r"half|1\s*/\s*2", match.group(0), re.I):
        return float(match.group(1)) + 0.5
    match = re.search(
        r"(\d+)\s*(?:and\s+a\s+|[- ])\s*1\s*/\s*2\s*bath(?:room)?s?\b",
        raw,
        re.I,
    )
    if match:
        return float(match.group(1)) + 0.5
    match = re.search(r"(\d+)\s+half\s+bath(?:room)?s?\b", raw, re.I)
    if match:
        n = 0.5 * float(match.group(1))
        return n if 0.5 <= n <= 12 else None
    match = re.search(r"(\d+(?:\.\d+)?)\s*-?\s*(?:full[\s-]+)?bath(?:room)?s?\b", raw, re.I)
    if not match:
        return None
    n = float(match.group(1))
    return n if 0.5 <= n <= 12 else None


def _mentioned_basement(text: str) -> bool:
    """Basement is on the job only when the sentence says so. Silence means no."""
    raw = text or ""
    if re.search(r"\bno\s+basement\b|\bwithout\s+(?:a\s+)?basement\b|\bbasement\s*:\s*no\b", raw, re.I):
        return False
    return bool(re.search(r"\bbasements?\b", raw, re.I))


def _pipe_basement(text: str) -> bool:
    return _mentioned_basement(text)


def _formula_job_text(text: str) -> str:
    """job_reader normalize so number words resolve; never invent counts."""
    raw = text or ""
    try:
        import job_reader as _jr
        cleaned = _jr.normalize_job(raw)
        if cleaned:
            return cleaned
    except Exception:
        pass
    return raw


def _pipe_inputs(text: str) -> Optional[dict]:
    cleaned = _formula_job_text(text)
    living = _pipe_living_sf(cleaned)
    beds = _pipe_bedrooms(cleaned)
    baths = _pipe_baths(cleaned)
    basement = _pipe_basement(cleaned)
    if living is None or beds is None or baths is None:
        return None
    return {"s": living, "n": beds, "b": baths, "basement": basement}


def _old_pipe_adapter(text: str, treated_as_repipe: bool) -> int:
    raw = text or ""
    new_build = bool(re.search(r"\bnew\s+construction\b|\bnew\s+build\b|\bground[-\s]?up\b", raw, re.I))
    repipe = bool(re.search(r"\bre-?pipe\b|\brepipe\b|\bpex\b", raw, re.I)) or treated_as_repipe
    rehab = bool(re.search(r"\brehab\b|\bremodel\b|\brenovat", raw, re.I))
    if new_build and not repipe and not rehab:
        return 0
    if repipe or rehab or treated_as_repipe:
        return 1
    return 0


def _buy_step(feet: float, step: int) -> int:
    if feet <= 0:
        return 0
    return int(math.ceil(feet / float(step) - 1e-9)) * step


def _cover_pex_fittings(count: float) -> tuple[int, int]:
    """Elbow 40-packs and tee 25-packs that cover the formula fitting count."""
    need = int(math.ceil(count - 1e-9))
    best: Optional[tuple] = None
    for elbows in range(0, need // 40 + 3):
        for tees in range(0, need // 25 + 3):
            pieces = elbows * 40 + tees * 25
            if pieces < need or (elbows + tees) == 0:
                continue
            key = (pieces - need, elbows + tees, elbows, tees)
            if best is None or key < best[0]:
                best = (key, elbows, tees)
    if best is None:
        return 0, 0
    return best[1], best[2]


def pipe_formula(text: str, *, treated_as_repipe: bool = False) -> Optional[dict]:
    """PEX-B trunk-and-branch and PVC DWV quantities. None when an input is missing."""
    inputs = _pipe_inputs(text)
    if inputs is None:
        return None
    s = float(inputs["s"])
    n = int(inputs["n"])
    b = float(inputs["b"])
    basement = bool(inputs["basement"])
    rooms = n + 3
    full = int(math.floor(b + 1e-9))
    half = 1 if abs(b - full - 0.5) < 0.05 else 0
    density = rooms / (s / 1000.0)
    scale = 1.0 + 0.04 * (s - 1500.0) / 1000.0
    scale = min(1.20, max(0.92, scale))
    tight = s < 1600 or density > 5
    large = b >= 3.0
    if large:
        bath_openings = 9 + 5 * (full - 1) + 3 * half
        lavs = full + half + 1
        toilets = full + half
        combos = full - 1
        extra_tubs = 1
        extra_showers = 1
    else:
        bath_openings = 5 * full + 3 * half
        lavs = full + half
        toilets = full + half
        combos = full
        extra_tubs = 0
        extra_showers = 0
    washer = 1 if (s >= 900 or n >= 2 or b >= 2 or basement) else 0
    hose = 1 if (s >= 1800 or n >= 4) else 0
    openings = bath_openings + 3 + (2 if washer else 0) + hose
    if s < 1200:
        feet_per_opening = 23
        feet_per_drain = 20
    elif s < 2000:
        feet_per_opening = 25
        feet_per_drain = 20
    elif s < 3200:
        feet_per_opening = 28
        feet_per_drain = 23
    else:
        feet_per_opening = 31
        feet_per_drain = 26
    if density > 5:
        pex_density = 1.08
        pvc_density = 1.12
    elif density > 3.5:
        pex_density = 1.04
        pvc_density = 1.06
    else:
        pex_density = 1.00
        pvc_density = 1.00
    pex_waste = 0.15 if tight else 0.09
    pvc_waste = 0.12 if tight else 0.08
    pex_base = 1.08 if basement else 1.00
    pvc_base = 1.15 if basement else 1.00
    pex_lf = openings * feet_per_opening * scale * pex_density * (1.0 + pex_waste) * pex_base + 12.0
    if s < 2200 or b <= 2:
        three_quarter_share = 0.35
    else:
        three_quarter_share = 0.45
    three_quarter = pex_lf * three_quarter_share
    half_inch = pex_lf * (1.0 - three_quarter_share)
    fit_each = 4.2 if tight else 3.2
    fit_add = 8 if tight else 4
    fittings = openings * fit_each + fit_add
    rings = fittings * 2.2 * 1.10
    drop_ears = lavs + toilets + washer
    valves = full + half + 3
    pex_hangers = 0.75 * pex_lf / 2.67 * 1.10
    drains = (
        lavs + toilets + combos + extra_tubs + extra_showers
        + 1 + 1 + washer + (1 if basement else 0)
    )
    pvc_lf = drains * feet_per_drain * scale * pvc_density * (1.0 + pvc_waste) * pvc_base
    if basement:
        pvc_lf += 8.0
    if b >= 3.5 or s >= 3200:
        shares = (("1-1/2", 0.50), ("2", 0.20), ("3", 0.25), ("4", 0.05))
    else:
        shares = (("1-1/2", 0.50), ("2", 0.20), ("3", 0.30), ("4", 0.0))
    pvc_sizes = []
    for label, share in shares:
        calc = pvc_lf * share
        buy = _buy_step(calc, 10)
        pvc_sizes.append({"size": label, "calc_ft": calc, "buy_ft": buy, "sticks": buy // 10})
    branch = drains * (6.5 if tight else 5.0)
    joints = branch * 1.8
    quarts = int(math.ceil(joints / 80.0 - 1e-9)) if joints > 0 else 0
    return {
        "s": s,
        "n": n,
        "b": b,
        "basement": basement,
        "rooms": rooms,
        "full": full,
        "half": half,
        "large_bath": large,
        "tight": tight,
        "density": density,
        "scale": scale,
        "openings": openings,
        "pex_lf": pex_lf,
        "pex_3_4_calc": three_quarter,
        "pex_1_2_calc": half_inch,
        "pex_3_4_buy": _buy_step(three_quarter, 100),
        "pex_1_2_buy": _buy_step(half_inch, 100),
        "fittings": fittings,
        "rings": rings,
        "drop_ears": drop_ears,
        "valves": valves,
        "pex_hangers": pex_hangers,
        "lavs": lavs,
        "toilets": toilets,
        "combos": combos,
        "extra_tubs": extra_tubs,
        "extra_showers": extra_showers,
        "washer": washer,
        "drains": drains,
        "pvc_lf": pvc_lf,
        "pvc_sizes": pvc_sizes,
        "branch": branch,
        "joints": joints,
        "quarts": quarts,
        "cleanouts": 2 + full + (1 if basement else 0),
        "adapter": _old_pipe_adapter(text, treated_as_repipe),
    }


def _coil_qty(buy_ft: int) -> tuple[int, int]:
    """300-ft coils, then 100-ft coils, for a footage already rounded to 100."""
    n300 = buy_ft // 300
    n100 = (buy_ft % 300) // 100
    return n300, n100


def pipe_formula_lines(formula: dict, catalog: dict) -> list[Line]:
    """Buy lines for the formula. Calculated footage stays in the notes."""
    lines: list[Line] = []
    pex_note = (
        f"calc {formula['pex_lf']:.0f} ft total, {formula['openings']} openings. "
        "Trunk-and-branch PEX-B. No manifold."
    )
    for size, calc_key, buy_key, id300, id100 in (
        ("3/4", "pex_3_4_calc", "pex_3_4_buy", "plumbing-pex-b-3-4-300-blue", "plumbing-pex-b-3-4-100-blue"),
        ("1/2", "pex_1_2_calc", "pex_1_2_buy", "plumbing-pex-b-1-2-300-blue", "plumbing-pex-b-1-2-100-blue"),
    ):
        buy = int(formula[buy_key])
        n300, n100 = _coil_qty(buy)
        note = f"calc {formula[calc_key]:.0f} ft; buy {buy} ft. {pex_note}"
        if n300:
            _add_id(lines, catalog, id300, n300, note)
        if n100:
            _add_id(lines, catalog, id100, n100, note)
    elbow_packs, tee_packs = _cover_pex_fittings(formula["fittings"])
    fit_note = f"formula fittings {formula['fittings']:.1f}. Packs cover that count."
    _add_id(lines, catalog, "plumbing-pex-b-elbow-40pk", elbow_packs, fit_note)
    _add_id(lines, catalog, "plumbing-apxt1225jr", tee_packs, fit_note)
    ring_count = int(math.ceil(formula["rings"] - 1e-9))
    _add_id(
        lines, catalog, "plumbing-apxcr12100jr",
        int(math.ceil(ring_count / 100.0)),
        f"formula rings/clamps {ring_count}",
    )
    _add_id(
        lines, catalog, "plumbing-apxdee12",
        int(formula["drop_ears"]),
        "lavs + toilets + washer. PEX-B barb, not SharkBite expansion",
    )
    _add_id(
        lines, catalog, "plumbing-107-403eb",
        int(formula["valves"]),
        "full baths + half baths + 3",
    )
    hanger_count = int(math.ceil(formula["pex_hangers"] - 1e-9))
    _add_id(
        lines, catalog, "plumbing-apollo-jhook-40pk",
        int(math.ceil(hanger_count / 40.0)),
        f"formula PEX hangers {hanger_count}. Packs of 40 (APXTALON40JR).",
    )
    stick_ids = {
        "1-1/2": "plumbing-pvc-15-10",
        "2": "plumbing-pvc-2-10",
        "3": "plumbing-pvc-3-10",
        "4": "plumbing-pvc-4-10",
    }
    for size in formula["pvc_sizes"]:
        if size["buy_ft"] <= 0:
            continue
        note = (
            f"calc {size['calc_ft']:.0f} ft; buy {size['buy_ft']} ft "
            f"({size['sticks']} sticks of 10 ft). Solid-wall Schedule 40. Not foam core."
        )
        _add_id(lines, catalog, stick_ids[size["size"]], int(size["sticks"]), note)
    branch_n = int(math.ceil(formula["branch"] - 1e-9))
    branch_half = int(math.ceil(branch_n / 2.0))
    branch_note = (
        f"formula branch fittings {formula['branch']:.1f} → {branch_n}; "
        f"ceil(N/2)={branch_half} of 90° hub×hub + ceil(N/2)={branch_half} of wye. "
        "1-1/2 sanitary tees are listed separately."
    )
    _add_id(lines, catalog, "plumbing-pvc-15-90-hub", branch_half, branch_note)
    _add_id(lines, catalog, "plumbing-pvc-15-wye", branch_half, branch_note)
    _add_id(lines, catalog, "plumbing-closet-flange-4x3", int(formula["toilets"]), "one per toilet")
    _add_id(lines, catalog, "plumbing-closet-bend-3x4", int(formula["toilets"]), "one per toilet")
    traps = int(formula["lavs"] + 1 + formula["washer"])
    _add_id(
        lines, catalog, "plumbing-sanitary-tee-15-203393640", traps,
        "lavs + kitchen sink + washer",
    )
    _add_id(lines, catalog, "plumbing-trap-adapter-15", traps, "lavs + kitchen sink + washer")
    _add_id(
        lines, catalog, "plumbing-ptrap-15-charlotte", traps,
        "lavs + kitchen sink + washer",
    )
    tubs = int(formula["combos"] + formula["extra_tubs"])
    _add_id(lines, catalog, "plumbing-tub-wo-everbilt", tubs, "formula tub waste and overflow")
    _add_id(
        lines, catalog, "shower-drain-oatey-2in-pvc",
        int(formula["extra_showers"]),
        "Aisle-pick at the sample store.",
    )
    _add_id(
        lines, catalog, "plumbing-washer-standpipe-ptrap-2",
        int(formula["washer"]),
        "Washer standpipe trap. Standpipe length from 2 in. pipe line 100348475.",
    )
    _add_id(lines, catalog, "plumbing-cleanout-3", int(formula["cleanouts"]), "3 in. cleanout with plug")
    _add_id(lines, catalog, "plumbing-roof-flashing-15-3", 1, "1-1/2 in. to 3 in. collar")
    adapter = int(formula["adapter"])
    _add_id(
        lines, catalog, "plumbing-fernco-donut-3", adapter,
        "Cast-iron hub. Buy this or the coupling below, whichever matches the stack.",
    )
    _add_id(
        lines, catalog, "plumbing-fernco-coupling-3", adapter,
        "Pipe-to-pipe. Buy this or the donut above, whichever matches the stack.",
    )
    _add_id(
        lines, catalog, "plumbing-oatey-primer-cement-32",
        int(formula["quarts"]),
        f"32 oz primer and 32 oz cement. One per 80 joints. Joints about {formula['joints']:.0f}.",
    )
    pvc_hangers = int(math.ceil(0.70 * formula["pvc_lf"] / 4.0 * 1.10 - 1e-9))
    _add_id(
        lines, catalog, "plumbing-oatey-jhook-15", pvc_hangers,
        "formula PVC hangers (1-1/2 in. DWV J-hook)",
    )
    return lines


def _is_electrical_formula_job(text: str) -> bool:
    """Whole-house electrical formula. Negation / limited scope never fire it."""
    raw = text or ""
    if re.search(
        r"\bno\s+re-?wire\b|\bwithout\s+re-?wire\b|\bno\s+electrical\b|"
        r"\bnot\s+(?:doing\s+)?(?:a\s+)?re-?wire\b",
        raw,
        re.I,
    ):
        return False
    if re.search(
        r"\b(?:electrical\s+)?panel\s+only\b|"
        r"\b(?:outlet|outlets|receptacle|receptacles|gfi|gfci)\s+only\b|"
        r"\breplace\s+(?:the\s+)?(?:kitchen\s+)?(?:outlets?|receptacles?|gfi|gfci)\b",
        raw,
        re.I,
    ):
        return False
    return bool(re.search(
        r"\bre-?wire\b|\brewire\b|"
        r"whole(?:[ -])?house\s+electric|whole(?:[ -])?house\s+re-?wire|"
        r"\bnm-?b\b|\bromex\b",
        raw,
        re.I,
    )) or (
        bool(re.search(r"\belectrical\b", raw, re.I))
        and bool(re.search(
            r"\b(?:whole(?:[ -])?house|full(?:[ -])?house|re-?wire)\b",
            raw,
            re.I,
        ))
    )


def _rolls(feet: float, roll: int) -> int:
    if feet <= 0 or roll <= 0:
        return 0
    return int(math.ceil(feet / float(roll) - 1e-9))


def electric_formula(text: str) -> Optional[dict]:
    """Whole-house device and NM counts. None when an input is missing."""
    inputs = _pipe_inputs(text)
    if inputs is None:
        return None
    s = float(inputs["s"])
    n = int(inputs["n"])
    b = float(inputs["b"])
    basement = bool(inputs["basement"])
    rooms = n + 3
    full = int(math.floor(b + 1e-9))
    half = 1 if abs(b - full - 0.5) < 0.05 else 0
    density = rooms / (s / 1000.0)
    scale = min(1.20, max(0.92, 1.0 + 0.04 * (s - 1500.0) / 1000.0))
    tight = s < 1600 or density > 5
    if density > 5:
        density_factor = 1.12
    elif density > 3.5:
        density_factor = 1.06
    else:
        density_factor = 1.00
    base_factor = 1.12 if basement else 1.00
    waste = 0.12 if tight else 0.08
    large = b >= 3.0
    laundry = 1 if (s >= 900 or n >= 2 or b >= 2 or basement) else 0
    exterior = 1 if s >= 1200 else 0
    receptacles = (
        4 * n + 8 + 8 + 2 * full + half + laundry
        + (6 if basement else 0) + exterior
    )
    gfci = (
        4 + full + (1 if large else 0) + half + laundry
        + (2 if basement else 0) + exterior
    )
    gfci = min(gfci, receptacles)
    standard = receptacles - gfci
    switches = rooms + full + half
    three_ways = 2 if (s >= 1200 or basement) else 0
    smokes = n + 1 + (1 if basement else 0)
    co = 1 + (1 if basement else 0)
    boxes = receptacles + switches + three_ways + smokes
    plates = receptacles + switches + three_ways
    general = max(3, _rolls(s * 3.0 / 1440.0, 1))
    kitchen_small = 2
    kitchen_dedicated = 2
    laundry_circuit = laundry
    bath_circuits = full
    basement_circuit = 1 if basement else 0
    outdoor_circuit = exterior
    dual_breakers = kitchen_small + laundry_circuit + bath_circuits + basement_circuit + outdoor_circuit
    nm = s * 1.70 * scale * density_factor * base_factor * (1.0 + waste)
    wire = {
        "14/2": nm * 0.55,
        "12/2": nm * 0.30,
        "14/3": nm * 0.10,
    }
    raw = text or ""
    dryer_or_range = bool(re.search(r"electric\s+(?:dryer|range|stove)", raw, re.I))
    range_job = bool(re.search(r"electric\s+(?:range|stove)", raw, re.I))
    hvac_job = bool(re.search(r"\bhvac\b|\bair\s*condition", raw, re.I))
    panel = bool(re.search(
        r"\bpanel\b|\bservice\s*(?:upgrade|entrance)\b|\b200\s*a\b|\b200a\b|\bmain\s*breaker\b",
        raw,
        re.I,
    ))
    other_panel = bool(re.search(
        r"\bnot\s+homeline\b|\bnon-?homeline\b|"
        r"\b(siemens|eaton|bryant|cutler[-\s]?hammer|qo\b|square\s*d\s*qo|"
        r"general\s+electric|\bge\s+panel\b)\b",
        raw,
        re.I,
    ))
    return {
        "s": s,
        "n": n,
        "b": b,
        "basement": basement,
        "rooms": rooms,
        "full": full,
        "half": half,
        "tight": tight,
        "large_bath": large,
        "receptacles": receptacles,
        "gfci": gfci,
        "standard": standard,
        "switches": switches,
        "three_ways": three_ways,
        "smokes": smokes,
        "co": co,
        "boxes": boxes,
        "plates": plates,
        "staples": nm / 4.5,
        "wire_nuts": boxes * 4,
        "general": general,
        "dual_breakers": dual_breakers,
        "standard_20a": kitchen_dedicated,
        "nm": nm,
        "wire": wire,
        "dryer_or_range": dryer_or_range,
        "range_job": range_job,
        "hvac_job": hvac_job,
        "panel": panel,
        "homeline": not other_panel,
    }


def electric_formula_lines(formula: dict, catalog: dict, smoke_named: bool = False, job: str = "") -> list[Line]:
    """Buy lines for the electrical formula. Current shop list is separate."""
    lines: list[Line] = []
    nm = formula["nm"]
    standard = int(formula["standard"])
    _add_id(
        lines, catalog, "electric-leviton-5320-wmp",
        int(math.ceil(standard / 10.0)) if standard else 0,
        f"formula standard receptacles {standard}. 10-pack. GFCI {formula['gfci']} already taken out.",
    )
    _add_id(
        lines, catalog, "electric-leviton-gfnt1-kw",
        int(formula["gfci"]),
        "Kitchen, baths, laundry, basement, exterior",
    )
    _add_id(lines, catalog, "electric-leviton-1451-2w", int(formula["switches"]), "single-pole")
    _add_id(lines, catalog, "electric-leviton-1453-2w", int(formula["three_ways"]), "one stair or hall pair")
    alarms = max(int(formula["smokes"]), int(formula["co"])) if smoke_named else 0
    _add_id(
        lines, catalog, "electric-firstalert-sc9120b",
        alarms,
        f"combo smoke/CO. Smoke spots {formula['smokes']}, CO spots {formula['co']}.",
    )
    _add_id(lines, catalog, "electric-1700-1pk-bb40", 1, "tape")
    _add_id(lines, catalog, "electric-611380upc", 1, "ground rod")
    _add_id(lines, catalog, "electric-ground-clamp-1-2", 1, "ground clamp")
    duplex_plates = int(math.ceil(int(formula["standard"]) / 10.0)) if formula["standard"] else 0
    _add_id(
        lines, catalog, "electric-leviton-pj8-wm", duplex_plates,
        f"Duplex plates for {formula['standard']} standard receptacles. 10-pack.",
    )
    _add_id(
        lines, catalog, "electric-plate-1g-toggle-white",
        int(formula["switches"]) + int(formula["three_ways"]),
        "Toggle plates for single-pole + 3-way switches.",
    )
    _name_only(
        lines, int(formula["gfci"]),
        "GFCI device plates",
        "Aisle-pick at the sample store. Duplex and toggle plates are the lines above.",
    )
    _add_id(
        lines, catalog, "electric-b122a-upc", int(formula["boxes"]),
        "formula boxes. New-work count; old-work is a site call",
    )
    staple_count = int(math.ceil(formula["staples"] - 1e-9))
    _add_id(
        lines, catalog, "electric-nm-staples-500",
        int(math.ceil(staple_count / 500.0)),
        f"formula staples {staple_count}",
    )
    nut_count = int(formula["wire_nuts"])
    _add_id(
        lines, catalog, "electric-esa-50",
        int(math.ceil(nut_count / 50.0)),
        f"formula wire nuts {nut_count}",
    )
    for label, sku in (("14/2", "electric-28827469"), ("12/2", "nm-12-2-250")):
        feet = formula["wire"][label]
        rolls = _rolls(feet, 250)
        _add_id(
            lines, catalog, sku, rolls,
            f"calc {feet:.0f} ft; buy {rolls * 250} ft in 250-ft rolls. NM total {nm:.0f} ft",
        )
    feet_14_3 = formula["wire"]["14/3"]
    rolls_14_3 = _rolls(feet_14_3, 250)
    _add_id(
        lines, catalog, "electric-nm-14-3-250", rolls_14_3,
        f"calc {feet_14_3:.0f} ft; buy {rolls_14_3 * 250} ft in 250-ft rolls. NM total {nm:.0f} ft",
    )
    if formula.get("homeline", True):
        if standard_breaker_named(job):
            # (9:29 PM): "standard breaker" named. Dual-function stays where code needs it.
            add_new_circuit_breakers(lines, catalog, job, "15", int(formula["general"]),
                                     "General lighting and receptacle circuits. Homeline.", standard=True)
        else:
            _add_id(
                lines, catalog, "electric-hom115pcafic", int(formula["general"]),
                "General lighting and receptacle circuits. Homeline.",
            )
        _add_id(
            lines, catalog, "electric-hom120pdfc", int(formula["dual_breakers"]),
            "20A dual-function: kitchen small-appliance, laundry, baths, basement, outdoor. Homeline.",
        )
    else:
        _name_only(
            lines, int(formula["general"]),
            "15A AFCI breaker",
            "Panel is not Homeline. Breakers stay name-only.",
        )
        _name_only(
            lines, int(formula["dual_breakers"]),
            "20A dual-function breaker",
            "Panel is not Homeline. Breakers stay name-only.",
        )
    if formula.get("homeline", True):
        # Ed: kitchen dedicated-circuit breakers bill the $N standard-breaker allowance too.
        _add_ed17_breaker_allowance(
            lines, catalog, int(formula["standard_20a"]), "Kitchen fridge and dishwasher. Homeline.",
        )
    else:
        _name_only(
            lines, int(formula["standard_20a"]),
            "20A standard breaker",
            "Kitchen fridge and dishwasher. Panel is not Homeline.",
        )
    if formula["dryer_or_range"]:
        _add_id(
            lines, catalog, "electric-nm-10-3-250", 1,
            "Sentence says electric dryer or range. One 250-ft roll. Footage is not calculated.",
        )
    if formula["range_job"]:
        _add_id(
            lines, catalog, "nm-6-3-25ft", 1,
            "Sentence says electric range. One 25-ft 6/3. Not stocked at local.",
        )
        _add_id(
            lines, catalog, "nm-8-3-50ft", 1,
            "Sentence says electric range. One 50-ft 8/3. Footage not in this formula.",
        )
    if formula["hvac_job"]:
        _name_only(lines, 1, "HVAC circuit", "Sentence says HVAC. Ampacity not in this formula. Name only")
    if formula["panel"] and formula.get("homeline", True):
        _add_id(lines, catalog, "electric-hom4080m200pc", 1, "Homeline 200A. One panel on this buy.")
        _add_id(
            lines, catalog, "electric-ser-4-0-al", 50,
            "qty is feet — buy ~40–50 ft cut at desk, not 250 ft spool",
        )
        _add_id(lines, catalog, "electric-58020", 1, "SE cap")
        _add_id(lines, catalog, "electric-101-a5", 1, "mast brace")
    elif formula["panel"]:
        _add_id(
            lines, catalog, "panel-siemens-sn-200a-40sp", 1,
            "Panel is not Homeline.",
        )
        _add_id(
            lines, catalog, "electric-ser-4-0-al", 50,
            "qty is feet — buy ~40–50 ft cut at desk, not 250 ft spool",
        )
        _add_id(lines, catalog, "electric-58020", 1, "SE cap")
        _add_id(lines, catalog, "electric-101-a5", 1, "mast brace")
    return lines


def _is_full_house_repipe(text: str) -> bool:
    """Whole-house supply rework. A kitchen PEX run or a bare re-pipe is not this."""
    raw = text or ""
    if re.search(r"\bno\s+(?:whole(?:[ -])?house\s+)?re-?pipe\b|\bwithout\s+re-?pipe\b", raw, re.I):
        return False
    house_job = bool(re.search(
        r"\bre-?pipe(?:\s+the)?\s+house\b|\brepipe\s+house\b|major\s+supply\s+rework",
        raw,
        re.I,
    ))
    whole = bool(re.search(
        r"\b(?:whole(?:[ -])?house|entire house|full(?:[ -])?house|whole(?:[ -])?home)\b",
        raw,
        re.I,
    ))
    repipe = bool(re.search(r"\bre-?pipe\b|\brepipe\b|major\s+supply\s+rework", raw, re.I))
    return house_job or (whole and repipe)


def _fill_prices_from_book(rows: list[dict], book: dict) -> list[dict]:
    """Apply sku_book last_price when a matching SKU already has one. Never invent."""
    catalog = _by_id(book)
    by_internet: dict[str, dict] = {}
    by_name: dict[str, dict] = {}
    for item in catalog.values():
        inet = str(item.get("internet") or "").strip()
        if inet:
            by_internet[inet] = item
        name = str(item.get("name") or "").strip().lower()
        if name and item.get("last_price") not in (None, ""):
            by_name[name] = item
    out: list[dict] = []
    for row in rows or []:
        r = dict(row)
        if r.get("status") == "HOLD":
            # A HOLD row is never priced and never gains a book SKU.
            r["qty"] = 0
            r["last known HD price"] = ""
            r["extended"] = ""
            out.append(r)
            continue
        if _parse_money(r.get("last known HD price")) is not None:
            # recompute extended if blank
            if _parse_money(r.get("extended")) is None:
                unit = _parse_money(r.get("last known HD price"))
                qty = r.get("qty")
                if unit is not None and isinstance(qty, (int, float)):
                    r["extended"] = f"${round(float(qty) * unit, 2):.2f}"
            out.append(r)
            continue
        inet = str(r.get("internet #") or "").strip()
        item = None
        if inet and inet != "(name only)":
            item = by_internet.get(inet)
        if item is None:
            item = by_name.get(str(r.get("name") or "").strip().lower())
        if item is None or item.get("last_price") in (None, ""):
            out.append(r)
            continue
        price = _format_book_price(item.get("last_price"))
        unit = _parse_money(price)
        r["last known HD price"] = price
        if unit is not None and isinstance(r.get("qty"), (int, float)):
            r["extended"] = f"${round(float(r['qty']) * unit, 2):.2f}"
        # keep internet from book when row was name-only
        if (not inet or inet == "(name only)") and item.get("internet"):
            r["internet #"] = str(item.get("internet"))
        out.append(r)
    return out



REWIRE_COVERED_NOTE = "covered by rewire package — informational (pack the truck), not billed"
PANEL_COVERED_NOTE = "covered by Service / panel upgrade line — informational, not billed"
_PANEL_PART_IDS = {"electric-hom4080m200pc", "electric-ser-4-0-al", "electric-58020", "electric-101-a5"}
_REWIRE_ALARM_IDS = {"electric-firstalert-sc9120b", "hvac-21030863"}


def _label_package_covered(rows: list, scope: "Scope", book: dict) -> None:
    """Rewire jobs only. Electrical Shop rows (wire, boxes, connectors, staples, tape, ground,
 branch breakers, smoke/CO) are covered by the rewire package; panel / SER / cap / mast by
 the panel line. Rows stay visible and keep their prices for the Shop total.

 (locked): breakers and smoke/CO are INSIDE the rewire package, never billed on top."""
    if not scope.rewire:
        return
    by_name = {i.get("name"): i for i in book.get("items", [])}
    for row in rows:
        item = by_name.get(row.get("name")) or {}
        if not item and str(row.get("name") or "").startswith(ED17_BREAKER_ROW_NAME):
            # Ed: the $N standard-breaker allowance row is still a branch breaker.
            item = next((i for i in book.get("items", []) if i.get("id") == ED17_BREAKER_ID), {})
        key = item.get("id", "")
        if key in _PANEL_PART_IDS and scope.panel_upgrade:
            label = PANEL_COVERED_NOTE
        elif item.get("group") in ("electric", "electrical") or key in _REWIRE_ALARM_IDS:
            label = REWIRE_COVERED_NOTE
        else:
            continue
        note = str(row.get("notes") or "")
        if label not in note:
            row["notes"] = f"{note} · {label}" if note else label
        row["covered_by_package"] = True



_CEILING_PAINT_HOLD = "Ceiling paint"


def _builder_sw_paint(row: dict, surface: str) -> bool:
    """ P4: the builder's name-only "(SW)" paint row for one surface."""
    name = str(row.get("name") or "")
    if not re.search(r"\(SW\)", name) or str(row.get("internet #") or "").strip() not in ("", "(name only)"):
        return False
    if re.search(r"promar|ceiling", name, re.I):
        return surface == "ceiling"
    if re.search(r"gloss|trim", name, re.I):
        return surface == "trim"
    return surface == "wall"


def _lab_shop_rows(itemized: list[dict], policy: dict, book: dict) -> list[dict]:
    """Lab Shop list (pick A).

 The policy rows carry lab's extras: the HOLD/ready status per row, the fastener and
 consumable rows (rags, caulk, tape / plastic packs, finish nails), the narrow-scope HOLDs,
 the drop-ceiling packs, and the framing nail family (shop_materials.framing_nail_rows).
 The integration's itemized rows own everything else, paint included: P3 (the itemized
 KILZ PVA is the one primer, 5 gal at 1 pail per 1,500 sf) and P4 (one paint owner per
 surface; the builder's ProMar row owns the ceiling).
 """
    import shop_materials

    catalog = _by_id(book)
    by_name = {item["name"]: item for item in catalog.values()}

    def is_paint(row: dict) -> bool:
        name = str(row.get("name") or "")
        item = catalog.get(row.get("sku_id")) or by_name.get(name, {})
        return not shop_materials.never_billed(name) and shop_materials._category(item, name) == "paint"

    paint = [dict(r) for r in itemized if is_paint(r)]
    policy_rows = [dict(r) for r in policy["rows"]]
    for surface, sku in (("wall", shop_materials.WALL_PAINT), ("trim", shop_materials.TRIM_PAINT)):
        if any(r.get("sku_id") == sku for r in policy_rows):
            paint = [r for r in paint if not _builder_sw_paint(r, surface)]
    has_kilz = any(re.search(r"\bKILZ\b.*\bPVA\b", str(r.get("name") or ""), re.I) for r in paint)
    has_ceiling = any(_builder_sw_paint(r, "ceiling") for r in paint)
    primer_ids = {shop_materials.PRIMER}
    bulk_primer = (catalog.get(shop_materials.PRIMER) or {}).get("bulk_paint_id")
    if bulk_primer:
        primer_ids.add(bulk_primer)
    out = []
    for row in policy_rows:
        if has_kilz and row.get("sku_id") in primer_ids:
            continue  # P3: the itemized KILZ owns primer (no policy KILZ 1 gal / 5 gal rows)
        if has_ceiling and row.get("name") == _CEILING_PAINT_HOLD and row.get("status") == "HOLD":
            continue  # P4: the builder's ProMar row owns the ceiling (the HOLD stays in the list)
        out.append(row)
    return out + paint


UNPRICED_HOLD_PREFIX = "HOLD — no price on the book; name-only."


def _mark_unpriced_hold(rows: list) -> None:
    """: a Shop row with no price says HOLD in its notes (the Shop table has no status column).

 Notes only: a status of HOLD would zero the row's quantity in the editor
 (normalize_materials_rows), and name-only rows keep their real counts and areas. Runs after
 the HOLD list is built, so these rows add no warnings.
 """
    for row in rows:
        if row.get("status") == "HOLD" or str(row.get("notes") or "").startswith("HOLD"):
            continue
        if _parse_money(row.get("last known HD price")) is None and _parse_money(row.get("extended")) is None:
            note = str(row.get("notes") or "").strip()
            row["notes"] = f"{UNPRICED_HOLD_PREFIX} {note}".strip()

def _lab_shop_holds(rows: list[dict], policy: dict) -> list[str]:
    """HOLD notes for the Shop rows, plus the ceiling-paint HOLD the P4 owner row replaced."""
    holds = [r["notes"] + " — " + r["name"] for r in rows if r.get("status") == "HOLD"]
    for note in policy.get("holds") or []:
        if note.endswith(" — " + _CEILING_PAINT_HOLD) and note not in holds:
            holds.append(note)
    return holds


def run_takeoff(text: str, book: Optional[dict] = None, *, usage_config=None, policy_inputs=None) -> dict:
    """Shop for a job as typed. Shop always has the typed job, so the board's prepared-text registry is
 never consulted while it runs: a typed job that reads exactly like another job's board text keeps
 its own reading (review 2026-11-13: run-order leak)."""
    try:
        import pricing_engine as _pe_typed
        token = _pe_typed._TEXT_IS_TYPED.set(True)
    except Exception:  # pragma: no cover
        _pe_typed, token = None, None
    try:
        if _pe_typed is not None:
            #Shop matches the board. Cabinet painting (lines or its HOLD) has no Shop rows of its own.
            text = _pe_typed.without_cabinet_paint_scope(text or "")
            #cabinets already in ("The kitchen just got new cabinets.") shop nothing (no install parts, no
            # materials HOLD); the board adds no hang-and-set for them either.
            text = re.sub(_pe_typed._CABINETS_ALREADY_IN, " ", text or "", flags=re.I)
        out = _run_takeoff_impl(text, book, usage_config=usage_config, policy_inputs=policy_inputs)
        if isinstance(out, dict) and out.get("rows") and is_caulk_only_job(text or ""):
            import shop_materials as _sm

            if not _sm.CAULK_ONLY_BILLS_CONSUMABLES:
                # Test & Docs (2026-11-19): a caulk-only board has no "Fasteners & consumables" add-on. The
                # tubes stay on the Shop list to buy; they are not a separate customer line.
                for row in out["rows"]:
                    if row.get("billing_group") == "consumables":
                        row["covered_by_package"] = True
        if isinstance(out, dict) and out.get("rows"):
            import shop_materials as _sm2

            # (10:32 PM ET): "fasteners only on toilet, flange and floor tile." The silicone tube
            # stays on the Shop list for other wet work (backsplash, a bath gut,...), but it is a customer
            # "Fasteners & consumables" line only on toilet, flange and floor-tile work.
            if not _sm2.silicone_bills(text or ""):
                for row in out["rows"]:
                    if row.get("sku_id") == _sm2.SILICONE and row.get("billing_group") == "consumables":
                        row["covered_by_package"] = True
        if _pe_typed is not None and isinstance(out, dict) and out.get("rows"):
            out["rows"] = _pe_typed.lvp_room_labels_back(out["rows"], keys=("name", "notes"))
        return out
    finally:
        if token is not None:
            _pe_typed._TEXT_IS_TYPED.reset(token)


_DISPOSAL_NAMED = re.compile(r"\b(?:garbage\s+)?disposal\b|\bdisposer\b|\binsinkerator\b|\bbadger\s+\d", re.I)
_DISPOSAL_NOT_OURS = re.compile(
    r"\b(?:no|without|skip|except)\s+(?:a\s+|the\s+|new\s+)*(?:garbage\s+)?disposal|"
    r"(?:garbage\s+)?disposal\s+(?:by\s+others|stays|is\s+staying|to\s+stay)|"
    r"\b(?:keep|reuse|existing)\s+(?:the\s+)?(?:existing\s+)?(?:garbage\s+)?disposal",
    re.I,
)


_HARDWARE_OWNER_RE = re.compile(
    r"\b(?:owner|customer|client|homeowner|they)\b[^.;\n]{0,40}?\b(?:suppl\w*|provid\w*|furnish\w*|bought|buys?|has|have)\b"
    r"[^.;\n]{0,40}?\b(?:hardware|knobs?|levers?|locksets?)\b|"
    r"\b(?:hardware|knobs?|levers?|locksets?)\b[^.;\n]{0,30}?\b(?:owner|customer|client|homeowner)[-\s]+(?:supplied|provided|furnished)\b",
    re.I,
)


_FAUCET_OWNER_RE = re.compile(
    r"\b(?:owner|customer|client|homeowner|they)\b[^.;\n]{0,40}?\b(?:suppl\w*|provid\w*|furnish\w*|bought|buys?|has|have|picked)\b"
    r"[^.;\n]{0,40}?\bfaucets?\b|"
    r"\bfaucets?\b[^.;\n]{0,30}?\b(?:owner|customer|client|homeowner)[-\s]+(?:supplied|provided|furnished)\b|"
    r"\b(?:owner|customer|client|homeowner)[-\s]+(?:supplied|provided|furnished)\s+(?:\w+\s+){0,2}faucets?\b",
    re.I,
)
FAUCET_NOTE = "Name-only. Faucet install billed on the board; confirm the model (owner pick or supply house)."


BACKSPLASH_TILE_NAME = "Backsplash tile (owner / listed)"
BACKSPLASH_GROUT_NAME = "Backsplash grout (unsanded, color picked on the job)"
BACKSPLASH_GROUT_NOTE = (
    "HOLD — grout named; color and bags picked on the job. The book's backsplash grout is Polyblend Plus #381 "
    "Bright White 10 lb unsanded (Internet #313296538)."
)


def _add_named_backsplash(lines: list, scope: "Scope") -> None:
    """A tile backsplash the board bills shops its tile and grout rows on any job shape (2026-11-18).

 The name-only tile row came only from the kitchen block, so "Install tile backsplash, 30 sf, grout and
 caulk." (no "kitchen") shopped a silicone tube and nothing else. A job with no kitchen word gets the row here. Grout rides along as a Shop row only when it
 is named: a name-only HOLD pointing at the book's backsplash grout, the same shape as the floor-grout row. No
 quantity or color is invented. Caulk is the silicone rule's (shop_materials: a kitchen gets the GE clear tube).
 """
    raw = scope.raw or ""
    try:
        import pricing_engine as _pe
    except ImportError:  # pragma: no cover
        return
    if not re.search(r"backsplash|backslash", raw, re.I) or not _pe._job_asks_backsplash_tile(raw):
        return
    if re.search(r"\b(?:remove|demo|tear\s+out|rip\s+out)\b", raw, re.I) and not re.search(
        r"\b(?:install|replace|new|tile|tiled|tiling|set)\b", raw, re.I
    ):
        return  # removal only
    # A job that names the kitchen keeps the kitchen block's own tile-row behavior (unchanged here).
    if not scope.kitchen and not any((line.name or "") == BACKSPLASH_TILE_NAME for line in lines):
        sf = _pe._backsplash_tile_sf(raw)
        note = "Name-only. Do not invent a splash SKU"
        if sf:
            note = f"{sf:g} sf on the board. {note}"
        _name_only(lines, 1, BACKSPLASH_TILE_NAME, note)
    if re.search(r"\bgrout", raw, re.I) and not any("grout" in (line.name or "").lower() for line in lines):
        _name_only(lines, 1, BACKSPLASH_GROUT_NAME, BACKSPLASH_GROUT_NOTE)


def _add_named_faucets(lines: list, scope: "Scope") -> None:
    """(miss #91a): a billed faucet install gets a name-only $N faucet row on the Shop list.

 The board's own faucet test (pricing_engine._job_asks_fixture) decides it, so the two lists agree. Kitchen,
 lavatory and tub / shower faucets each get their row from the stated count, else 1 for each one named.
 Owner-supplied faucets get none. Rows already on the list (the finish path) are left as they are.
 """
    raw = scope.raw or ""
    if any("faucet" in str(getattr(line, "name", "") or "").lower() for line in lines):
        return
    try:
        import pricing_engine as _pe
        asked = _pe._job_asks_fixture(raw, "faucet")
    except Exception:
        asked = False
    if not asked or _FAUCET_OWNER_RE.search(raw):
        return
    job = raw.lower()
    tub = bool(re.search(r"\b(?:tub|shower)\s*(?:/\s*(?:tub|shower)\s*)?faucets?\b", job))
    kit_n = _stated_named_count(job, r"kitchen\s+(?:sink\s+)?faucets?")
    lav_n = _stated_named_count(job, r"(?:vanity|lav(?:atory)?|bath(?:room)?)\s+(?:sink\s+)?faucets?")
    kitchen = kit_n or (1 if re.search(r"\bkitchen\b[^.;]{0,40}\bfaucets?\b|\bfaucets?\b[^.;]{0,20}\bkitchen\b", job) else 0)
    lav = lav_n or (1 if re.search(r"\b(?:vanity|lav(?:atory)?|bath(?:room)?|powder)\b[^.;]{0,40}\bfaucets?\b", job) else 0)
    if not kitchen and not lav and not tub:
        count = _stated_named_count(job, r"faucets?") or 1
        # A bare faucet: a kitchen job is a kitchen faucet, a bath job a lavatory faucet.
        if re.search(r"\bkitchen|\bsink\b", job) and not re.search(r"\bvanit|\bbath|\blav", job):
            kitchen = count
        elif re.search(r"\bvanit|\bbath|\blav|\bpowder", job):
            lav = count
        else:
            kitchen = count
    if kitchen:
        _name_only(lines, kitchen, "Kitchen faucet", FAUCET_NOTE)
    if lav:
        _name_only(lines, lav, "Lavatory faucet", FAUCET_NOTE)
    if tub:
        _name_only(lines, 1, "Tub/shower faucet trim kit", FAUCET_NOTE)


def _add_named_knobs(lines: list, catalog: dict, scope: "Scope") -> None:
    """(miss #91g): a stated knob count shops that many knobs on any job shape.

 "Install 8 interior passage knobs on the existing doors" billed 8 knob installs and shopped none. Privacy knobs
 are the stated privacy count; the rest are passage. Owner-supplied hardware shops none. Rows already on the
 list (a finish or close-in path) are left as they are.
 """
    raw = scope.raw or ""
    n = stated_knob_count(raw)
    if not n or _door_owner_supplied(raw.lower()) or _HARDWARE_OWNER_RE.search(raw):
        return
    privacy = 0
    m = re.search(r"\b(\d+|one|two|three|four|five|six)\s+(?:\w+\s+)?privacy\b", raw, re.I)
    if m:
        word = m.group(1).lower()
        privacy = min(n, int(word) if word.isdigit() else _JC_NUMBER_WORDS.get(word, 0))
    _add_door_knobs(lines, catalog, privacy, n - privacy, f"{n} knobs stated")


def _add_named_disposal(lines: list, catalog: dict, scope: "Scope") -> None:
    """a named garbage disposal shops the default InSinkErator Badger 100 + CRD-00 cord.

 "Install a garbage disposal." shopped nothing (the disposal rows lived only in the kitchen-sink branch).
 A kitchen sink job may keep adding them (allowed). No / without / existing / by-others disposal does not.
 """
    from scope_flags import mask_appliance_circuits

    raw = scope.raw or ""
    # (10:36 PM): "a dedicated circuit for the disposal" is wiring, not a disposal to buy.
    if not _DISPOSAL_NAMED.search(mask_appliance_circuits(raw)) or _DISPOSAL_NOT_OURS.search(raw):
        return
    names = " ".join(str(getattr(line, "name", "") or "") for line in lines).lower()
    if "badger" not in names:
        _add(lines, catalog, "insinkerator-badger-100", 1, "Garbage disposal named — default Badger 100")
    if "crd-00" not in names and "cord" not in names:
        _add(lines, catalog, "insinkerator-crd-00", 1, "Badger 100 has no power cord — cord kit on the takeoff")


#"close in" opens the whole-house close-in package only when the scope names the
# house or rooms. "Close in the open side with a sloped knee wall" is a small enclosure, not a house.
_CLOSE_IN_WORD = re.compile(r"\b(full\s+)?close[\s-]?in\b", re.I)
# A whole-house job (miss #91b): the house is named ("the 1242 sf house", "whole home", a rowhome,
# a twin, an apartment) or a living sf is stated. A kitchen or bath job counts only when it says the whole / entire
# full house. "Tenant home till 3" is not a house; "kitchen trim out, 1,400sf house" is a kitchen.
_HOUSE_NAMED_RE = re.compile(
    r"\b(?:house|rowhome|row\s+home|twin|duplex|apartment|condo)\b|"
    r"\b(?:the|whole|entire|full)\s+(?:home|unit)\b|\bwhole[\s-]+house\b",
    re.I,
)
_LIVING_SF_RE = re.compile(
    r"\d[\d,]*\s*(?:sf|sq\.?\s*ft|square\s+feet)\s+living\b|\bliving\s+(?:area\s+)?(?:of\s+)?\d", re.I,
)
_ROOM_JOB_RE = re.compile(r"\bkitchens?\b|\bbath(?:room)?s?\b|\bpowder\s+room\b", re.I)


class _WholeHouse:
    @staticmethod
    def search(text):
        text = text or ""
        if _ROOM_JOB_RE.search(text):
            # A kitchen or bath job in a house is still a kitchen or bath job, unless it says the whole house.
            return bool(re.search(r"\b(?:whole|entire|full)[\s-]+(?:house|home|unit)\b", text, re.I))
        return bool(_HOUSE_NAMED_RE.search(text) or _LIVING_SF_RE.search(text))


_WHOLE_HOUSE_RE = _WholeHouse()
_HOUSE_OR_ROOMS = re.compile(
    r"\b(?:house|home|rowhome|row\s+home|twin|duplex|apartment|condo|unit|addition|attic|garage|"
    r"rooms?|kitchen|bath(?:room)?s?|bedrooms?|living|den|office|hall(?:way)?s?|first\s+floor|"
    r"second\s+floor|third\s+floor|floors|stor(?:y|ies)|level|whole)\b|"
    r"\bbasement\b(?!\s+stair)",
    re.I,
)


def shop_reads_board_words(text: str) -> str:
    """The same typo and shorthand fixes the board reads (miss #91d / #91f): Shop follows the board.

 ``job_reader.normalize_job`` corrects misspelled words ("dispoasl", "faucit", "cieling") and a short list of
 shorthand ("r&r", "GFI", "recepticles", "HWH" / "WH", "DW") before pricing. The Shop takeoff read the words as
 typed, so a billed disposal or device on a typo scope had no Shop rows. Only those fixes are applied here:
 line breaks, number words and punctuation stay as typed (the takeoff splits clauses on them).
 """
    out = text or ""
    try:
        import job_reader as _jr
        out = _jr._fuzzy_correct_text(out)
    except Exception:
        pass
    out = re.sub(r"\br\s*(?:&|and)\s*r\b", "remove and replace", out, flags=re.I)
    out = re.sub(r"\bhwh\b", "water heater", out, flags=re.I)
    out = re.sub(r"\bhot\s+water\s+tanks?\b", "water heater", out, flags=re.I)
    out = re.sub(r"\bWH\b", "water heater", out)
    out = re.sub(r"\bDW\b", "dishwasher", out)
    out = re.sub(r"\bGFIs?\b", "GFCI", out)
    out = re.sub(r"\brecepticles?\b", "receptacles", out, flags=re.I)
    # The short typos the reader fixes by name (its 5-letter floor skips them): smoke 2026-11-17, "new floor tlie".
    out = re.sub(r"\btlie\b", "tile", out, flags=re.I)
    out = re.sub(r"\bgruot\b", "grout", out, flags=re.I)
    return out


def scope_close_in_wording(text: str) -> str:
    """Reword a "close in" that does not name the house or rooms to "enclose".

 "Full close-in" always stays. A heading ("Close-in." / "Close-in:") stays when the job names the
 house or rooms anywhere. "Close in <object>" stays when its own clause names the house or rooms
 ("Close-in the 1242 sf house", "close-in of a finished basement"). Otherwise it is a small
 enclosure: "Close in the open side with a sloped knee wall" reads as "Enclose the open side...".
 """
    raw = str(text or "")
    if not _CLOSE_IN_WORD.search(raw):
        return raw
    whole_job = bool(_HOUSE_OR_ROOMS.search(raw))

    def _keep(m: "re.Match") -> bool:
        if m.group(1):
            return True
        after = raw[m.end():]
        clause = re.split(r"[.;\n]", after, maxsplit=1)[0]
        if re.match(r"\s*(?:[:,.\-\u2014]|$)", after):
            return whole_job  # heading: the job as a whole names the house or rooms
        return bool(_HOUSE_OR_ROOMS.search(clause))

    out, last = [], 0
    for m in _CLOSE_IN_WORD.finditer(raw):
        if _keep(m):
            continue
        word = "Enclose" if m.group(0)[:1].isupper() else "enclose"
        out.append(raw[last:m.start()] + word)
        last = m.end()
    out.append(raw[last:])
    return "".join(out)


def _run_takeoff_impl(text: str, book: Optional[dict] = None, *, usage_config=None, policy_inputs=None) -> dict:
    book = book or load_book()
    text = _trade_synonyms.canonical_trade_words(text or "")
    text = shop_reads_board_words(text)
    text = scope_close_in_wording(text)
    scope = parse_scope(text)
    materials = _dedupe_door_knobs(
        build_materials(scope, book, usage_config=usage_config, policy_inputs=policy_inputs),
        _by_id(book),
    )
    _add_named_disposal(materials, _by_id(book), scope)
    _add_named_knobs(materials, _by_id(book), scope)
    _add_named_faucets(materials, scope)
    _add_named_backsplash(materials, scope)
    rows = [line.as_row() for line in materials]
    # on rewire jobs the Shop electrical rows are pack-the-truck only. The quote
    # uses the rewire package price alone (card: "labor + commodity allowance").
    _label_package_covered(rows, scope, book)
    import shop_materials

    # Lab Shop list (pick A). The policy rows own fasteners and consumables: a
    # HOLD/ready status per row, the rags / caulk / tape / plastic packs, the framing nail
    # family (shop_materials.framing_nail_rows), the narrow-scope HOLDs, and the drop-ceiling
    # packs. The integration's itemized paint rows own paint: P3 (KILZ 5 gal at 1 pail per
    # 1,500 sf of primed drywall) and P4 (one Shop paint owner per surface).
    policy = shop_materials.apply_policy(
        scope, rows, book, config=usage_config, inputs=policy_inputs
    )
    rows = _lab_shop_rows(rows, policy, book)
    holds = _lab_shop_holds(rows, policy)
    _mark_unpriced_hold(rows)
    catalog = _by_id(book)
    formula = None
    formula_rows: list[dict] = []
    if _is_full_house_repipe(text or ""):
        formula = pipe_formula(text or "", treated_as_repipe=True)
        if formula:
            formula_rows = [line.as_row() for line in pipe_formula_lines(formula, catalog)]
    electric = None
    electric_rows: list[dict] = []
    if _is_electrical_formula_job(text or ""):
        electric = electric_formula(text or "")
        if electric:
            electric_rows = [
                line.as_row()
                for line in electric_formula_lines(electric, catalog, bool(_SMOKE_CO_RE.search(text or "")), job=text or "")
            ]
    formula_rows = _fill_prices_from_book(formula_rows, book)
    electric_rows = _fill_prices_from_book(electric_rows, book)
    _label_package_covered(electric_rows, scope, book)
    tools = pack_list(scope)
    tools.extend(policy["inventory"])
    notes = assumptions(scope) + holds
    # Materials total includes formula rows (starters skipped when formula applies).
    totals = materials_totals(list(rows) + list(formula_rows) + list(electric_rows))
    return {
        "scope": scope,
        "policy_version": policy["version"],
        "holds": holds,
        "policy_rows": policy["rows"],
        "customer_consumables": shop_materials.customer_rollup(rows),
        "rows": rows,
        "formula": formula,
        "formula_rows": formula_rows,
        "electric": electric,
        "electric_rows": electric_rows,
        "tools": tools,
        "assumptions": notes,
        "text": format_text(
            rows, tools, notes, totals=totals,
            formula_rows=formula_rows, electric_rows=electric_rows,
        ),
        "xlsx": create_spreadsheet(
            rows, tools, notes, job=text or "", totals=totals,
            formula_rows=formula_rows, electric_rows=electric_rows,
        ),
        **totals,
    }
