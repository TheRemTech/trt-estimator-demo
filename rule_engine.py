"""Deterministic board from the rule table. Qwen never picks lines or sets prices.

Qwen may (a) turn messy wording into structured asks and (b) flag a finished
board. Goldens skip Qwen and take this same path.
"""

from __future__ import annotations

import re
from typing import Optional

import pricing_engine as pe
import rule_table as rt
from job_counts import (
    _SIZE_PAIR,
    count_doors,
    count_qualified_noun,
    stated_20a,
    stated_furring,
    stated_new_circuits,
    stated_knob_count,
    stated_light_fixture_count,
    stated_patch_sf,
    stated_three_way,
)

HANG_FILLERS_NOTE = rt.HANG_AND_SET_NOTE
HANG_ASSUMED_NOTE = rt.HANG_TIER_ASSUMED_NOTE
PUNCH_ONLY_NOTE = rt.PUNCH_ONLY_NOTE
GAS_PERMIT_NOTE = rt.GAS_PERMIT_NOTE
COUNT_NEEDED_NOTE = (
    "Load or hole count is needed; couple/few/some/several/handful/bunch is not a quantity."
)
PENT_ROOF_NEEDS_LENGTH_NOTE = "HOLD — pent roof needs length"
PAINT_WALLS_CEILING_NEEDS_SIZE_NOTE = "HOLD — paint walls/ceiling needs room size"
BACKSPLASH_NEEDS_SIZE_NOTE = "HOLD — Backsplash size needed to price"
# Named drywall patch area with no patch line. The card has no per-sf patch line.
PATCH_AREA_NEEDS_LINE_NOTE = "HOLD — drywall patch {sf} sf (patch, tape, mud, prime) needs a card line"
# Named 200A panel with no panel line. The rewire card says: separate each, or note panel extra.
PANEL_NOT_PRICED_NOTE = "HOLD — 200A panel upgrade named; not priced on this estimate"
# Named light fixtures, no Finish electric line. General has no per-fixture card line.
# Named door knobs with no door install or slab line (knob included there). No per-knob card.
OPEN_CLOSE_NEEDS_SCOPE_NOTE = (
    "HOLD — open-and-close needs its scope: the openings or patch sf to close after systems. "
    "No default package; no whole-house hang."
)
KNOBS_NEED_LINE_NOTE = "HOLD — {n} door knobs named; no per-knob card yet (Ed to set a price)"
# Only when the shop card has no "Install ceiling light fixture" line (wording).
LIGHT_FIXTURES_NEED_LINE_NOTE = "HOLD — {n} ceiling light fixtures named; no per-fixture card yet (Ed to set a price)"

PENT_ROOF_DESC = "Pent roof, 24 in projection (labor + materials)"
PENT_MASONRY_DESC = "Pent roof — masonry / brick ledger and reglet flashing"
PENT_LIFT_DESC = "Pent roof — lift / two-story access"
RELOCATE_DOWNSPOUT_DESC = "Relocate downspout"
PENT_EXTRA_PROJ_DESC = "Pent roof — extra projection over 24 in"


def _pid(rc: Optional[dict]) -> str:
    return str((rc or {}).get("profile") or "general")


def _row(desc: str, qty: float, unit: str, unit_price: float, notes: str = "") -> dict:
    q = float(qty)
    up = float(unit_price)
    return {
        "description": desc,
        "quantity": round(q, 2) if abs(q - round(q)) > 0.001 else (int(round(q)) if abs(q - int(q)) < 0.001 else round(q, 2)),
        "unit": unit,
        "unit_price": round(up, 2),
        "total": round(q * up, 2),
        "notes": notes,
    }


def _card_line(rc: Optional[dict], *needles: str, qty: float = 1.0, extra_notes: str = "") -> Optional[dict]:
    card = pe._card_find(rc, *needles)
    if not card:
        return None
    row = pe._line(card, qty, extra_notes=extra_notes)
    shop = _pid(rc)
    mid = rt.mid_for(str(card.get("item") or ""), shop)
    if mid is not None:
        q = float(row.get("quantity") or qty)
        row["unit_price"] = mid
        row["total"] = round(q * mid, 2)
    return row


def _cabinet_run_lf(job: str) -> Optional[float]:
    text = job or ""
    m = re.search(
        r"(\d+(?:\.\d+)?)\s*(?:lf|lin(?:ear)?\.?\s*(?:ft|feet))\b\s+(?:of\s+)?cabinets?\b",
        text,
        re.I,
    ) or re.search(
        r"\bcabinets?[^.;!\n\d]{0,24}(\d+(?:\.\d+)?)\s*(?:lf|lin(?:ear)?\.?\s*(?:ft|feet))\b"
        r"(?!\s+(?:of\s+)?(?:baseboard|casing|trim|crown|gutter|countertop|fence|wall|framing|pipe|wire)s?\b)",
        text,
        re.I,
    )
    if m:
        return float(m.group(1))
    return None


def _hang_tier(job: str) -> tuple[str, str, Optional[int]]:
    """Return (needle, source, box_count). needle is small | medium | large.

 Galley still sizes small. Those words stay out of the sell line.
 (11:38 AM ET, card ): an island no longer sizes large. It is its own $N / lf line
 (pe._kitchen_island_base), so the tier comes from the rest of the job and the island's lf is not the cabinet run.
 Box counts come from the prepared job (typos already mapped: cabnets→cabinets).
 """
    text = pe.without_island(pe.job_for_model(job or ""))
    total = pe._kitchen_total_boxes(text)
    if not total:
        counts = pe._kitchen_box_counts(text)
        if any(counts.values()):
            total = int(counts["wall"] + counts["base"] + counts["tall"])
    island = False
    if total:
        if island or total >= 18:
            return "large", "boxes", total
        if total <= 10:
            return "small", "boxes", total
        return "medium", "boxes", total
    lf = _cabinet_run_lf(text)
    if lf is not None:
        if island or lf > 30:
            return "large", "cabinet_lf", None
        if lf <= 15:
            return "small", "cabinet_lf", None
        return "medium", "cabinet_lf", None
    j = text.lower()
    kitchen_sents = [s for s in re.split(r"[.;!?\n]+", j) if re.search(r"\b(?:kitchen|cabinets?)\b", s)]
    for s in kitchen_sents:
        if island or re.search(
            r"\blarge\s+(?:\w+\s+){0,2}?(?:kitchen|cabinets?)\b|"
            r"\b(?:kitchen|cabinets?)(?:\s+(?:is|are|package|set|run|layout))?\s*(?:—|-|:|\()?\s*large\b",
            s,
        ):
            return "large", "words", None
    for s in kitchen_sents:
        if re.search(
            r"\b(?:small|galley)\s+(?:\w+\s+){0,2}?(?:kitchen|cabinets?)\b|"
            r"\b(?:kitchen|cabinets?)(?:\s+(?:is|are|package|set|run|layout))?\s*(?:—|-|:|\()?\s*(?:small|galley)\b|"
            r"\bgalley\b",
            s,
        ):
            return "small", "words", None
    living = pe._parse_living_sf(text)
    if living is not None:
        if living < 1200:
            return "small", "living_sf", None
        if living > 2500:
            return "large", "living_sf", None
        return "medium", "living_sf", None
    if island:
        return "large", "words", None
    return "medium", "default", None


def _job_asks_hang_and_set(job: str) -> bool:
    """Thin caller to the shared cabinet-ask check ( step 1)."""
    return pe.job_asks_for_cabinets(job)


def hang_and_set_rows(job: str, rc: Optional[dict]) -> tuple[list[dict], list[str]]:
    if not rc or not _job_asks_hang_and_set(job) or pe._per_box_only(job):
        return [], []
    cur = pe._CURRENT_TYPED_JOB.get()
    typed = cur if cur is not None else pe.raw_job_text(job or "")
    if (pe._island_only_lengths(typed) or pe._island_only_set_count(typed)) and pe._card_find_exact(rc, pe.ISLAND_SET_ITEM):
        return [], []
    # "Paint 22 cabinet doors. Install 12 new cabinets.": the painted door / drawer-front counts are never boxes.
    needle, source, boxes = _hang_tier(pe.without_cabinet_paint_counts(job))
    card = pe._card_hang_and_set(rc, needle)
    if not card:
        return [], []
    row = pe._line(card, 1)
    notes = [HANG_FILLERS_NOTE]
    if source == "living_sf":
        notes.append(HANG_ASSUMED_NOTE)
    extra: list[dict] = []
    if boxes and boxes > 18:
        n = boxes - 18
        note = ""
        try:
            note = rt.customer_note_for(
                "Kitchen cabinet hang and set — extra boxes over 18 (labor)"
            )
        except Exception:
            note = "Extra cabinet boxes over eighteen."
        extra.append(
            _row(
                "Kitchen cabinet hang and set — extra boxes over 18 (labor)",
                n,
                "each",
                rt.EXTRA_BOX_RATE,
                note,
            )
        )
    return [row] + extra, notes


def _paint_two_lines(job: str, rc: Optional[dict]) -> Optional[list]:
    if not rc or not pe._job_says_paint(job):
        return None
    if pe._is_paint_touch_job(job):
        return pe._paint_touch_items(job, rc)
    wall_sf, ceiling_sf = pe._scoped_paint_areas(job)
    if not wall_sf and not ceiling_sf:
        return None
    wall_coats = pe._paint_mat.coat_count(job, "walls", 2)
    ceil_coats = pe._paint_mat.coat_count(job, "ceilings", 2)
    out: list[dict] = []
    walls = pe._card_find(rc, "paint interior walls")
    ceiling = pe._card_find(rc, "paint ceiling")
    if walls and wall_sf:
        row = pe._line(walls, wall_sf)
        factor = pe._paint_mat.coat_factor(wall_coats)
        if factor != 1.0:
            row["unit_price"] = round(float(row["unit_price"]) * factor, 2)
            row["total"] = round(float(row["quantity"]) * float(row["unit_price"]), 2)
        out.append(row)
    if ceiling and ceiling_sf:
        row = pe._line(ceiling, ceiling_sf)
        factor = pe._paint_mat.coat_factor(ceil_coats)
        if factor != 1.0:
            row["unit_price"] = round(float(row["unit_price"]) * factor, 2)
            row["total"] = round(float(row["quantity"]) * float(row["unit_price"]), 2)
        out.append(row)
    return out or None


def _stated_trim_paint_lf(job: str) -> Optional[float]:
    text = job or ""
    # Both footages stated: paint the baseboard lf and the door-casing lf.
    # One footage keeps the first-match behavior below (do not invent the other).
    base_lf = pe._baseboard_explicit_lf(text)
    casing_lf = pe._casing_explicit_lf(text)
    if base_lf is not None and casing_lf is not None:
        return float(base_lf) + float(casing_lf)
    m = re.search(
        r"(\d+(?:\.\d+)?)\s*(?:lf|lin(?:ear)?\.?\s*(?:ft|feet)|l\.?\s*f\.?)\.?\s*(?:of\s+)?(?:trim|base\s*/\s*casing|casing|baseboard)\b|"
        r"\b(?:trim|base\s*/\s*casing|casing|baseboard)\b[^.]{0,40}?(\d+(?:\.\d+)?)\s*(?:lf|lin(?:ear)?\.?\s*(?:ft|feet)|l\.?\s*f\.?)",
        text,
        re.I,
    )
    if not m:
        return None
    raw = m.group(1) or m.group(2)
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


_CABINET_DOOR_COUNT = re.compile(
    r"(?i)\b\d+\s+(?:(?:kitchen|island|vanity|cabinet|upper|lower|base|wall|pantry)\s+){0,2}(?:doors?|drawers?(?:\s+fronts?)?|fronts?)\b|"
    r"\b(?:cabinet|vanity|island|pantry)\s+doors?\b|\b(?:doors?|drawers?)\s*[:=]\s*\d+\b")


def _without_cabinet_door_counts(job: str) -> str:
    """: with cabinet painting named, its counted pieces ("6 doors and 4 drawers", "16 cabinet
 doors", "vanity doors") are taken out of the text the interior-door paint count reads. Room-named doors ("3 bedroom
 doors", "3 interior doors") stay."""
    if not pe.cabinet_paint_named(job or ""):
        return job
    return _CABINET_DOOR_COUNT.sub(" pieces ", job or "")


_DOOR_LINEAR_SIZE = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:-?\s*(?:ft\.?|feet|foot|in\.?|inch(?:es)?)\b|['’′\"”″])",
    re.I,
)
_DOOR_REMOVE_ONLY = re.compile(r"\b(?:remov\w*|demo\w*|tear\w*\s+out|rip\w*\s+out|haul\w*)\b", re.I)
_DOOR_NON_PAINT_VERB = re.compile(r"\b(?:install\w*|replac\w*|remov\w*|demo\w*|hang\w*)\b", re.I)
_PAINT_DOOR_MOD = (
    r"(?:interior|closet|bedroom|bathroom|bath|hall|hallway|passage|linen|"
    r"laundry|basement|bi[\s-]?fold|wood|wooden|solid|hollow|solid[\s-]?core|hollow[\s-]?core|"
    r"panel|\d+[\s-]?panel|six[\s-]?panel|flush|french|pocket|pantry|utility|entry|front|"
    r"back|rear|side|garage|storm|screen|standard|regular|existing|old|new|primed|stained|"
    r"painted|unpainted|slab)"
)
_DOOR_NOT_TRIM = r"(?!\s+(?:casings?|trim|frames?|jambs?|knobs?|hardware))"
_PAINT_DOOR_COUNT_RE = re.compile(
    rf"\b(\d+)\s+(?:louvr?e[rd]?\s+|louvered\s+)?(?:{_PAINT_DOOR_MOD}\s+){{0,2}}doors?\b{_DOOR_NOT_TRIM}|"
    r"\b(\d+)\s+(?:(?:\d+|one|two|three|four|five|six|eight)[\s-]+(?:doors?|panels?)\s+)?bi[\s-]?folds?(?:\s+(?:closet\s+)?doors?)?\s+sets?\b|"
    rf"\b(?:louvr?e[rd]?\s+|louvered\s+|interior\s+|closet\s+)?doors?\b{_DOOR_NOT_TRIM}\s*[:=]?\s*(\d+)\b"
    r"(?!\s*(?:coats?|sides?|panels?|gallons?|gal\b|ft\b|feet\b|in\b|inch|lf\b|sf\b|[x×]\b))|"
    rf"\b(\d+)\s+(?:louvr?e[rd]?|louvered)\s+(?:closet\s+)?doors?\b{_DOOR_NOT_TRIM}|"
    rf"\b(one|a|an)\s+(?:louvr?e[rd]?|louvered)\s+(?:closet\s+)?doors?\b{_DOOR_NOT_TRIM}|"
    rf"\b(one|a|an)\s+(?:louvr?e[rd]?|louvered)\s+\w+\s+doors?\b{_DOOR_NOT_TRIM}",
    re.I,
)


def _paint_door_breakdown(job: str) -> tuple[int, int, int, int]:
    """Return (regular_doors, regular_sides, louver_doors, louver_sides).

 Sums all door counts across painted clauses, keeps louver rate scoped to louver matches,
 and keeps 'one side' / 'both sides' scoped to the door's own clause.
 """
    text = re.sub(r"\b(lf|ft|in|sq|sf|no|approx)\.", r"\1", (job or "").lower(), flags=re.I)
    # Door dimensions (28 x 78, 30x80, 6 ft, 4 ft, 32 in) are sizes, never door counts.
    sized = _DOOR_LINEAR_SIZE.sub(" ", _SIZE_PAIR.sub(" ", text))
    # Search clauses that name painting first so a painted-door count ("Paint... plus 2 bifold door sets")
    # wins over non-paint clauses, and skip remove/demo-only clauses on fallback.
    clauses = [c for c in re.split(r"[.;\n]+", sized) if c.strip()]
    paint_clauses = [c for c in clauses if re.search(r"\bpaint(?:ing|ed)?\b", c, re.I)]
    fallback = [
        c for c in clauses if not (_DOOR_REMOVE_ONLY.search(c) and not re.search(r"\bpaint(?:ing|ed)?\b", c, re.I))
    ]

    def _scan(clause_list: list[str]) -> tuple[int, int, int, int]:
        reg_d = reg_s = louv_d = louv_s = 0
        for clause in clause_list:
            one = bool(re.search(r"\b(?:one|1)\s+sides?\b", clause))
            both = bool(re.search(r"\bboth\s+sides?\b", clause))
            clause_sides = 1 if one and not both else 2
            for m in _PAINT_DOOR_COUNT_RE.finditer(clause):
                if _BIFOLD_WORD.search(clause) and re.match(
                    r"\s+(?:each|per\s+set|a\s+set|in\s+each)\b", clause[m.end() :], re.I
                ):
                    continue
                head = re.split(r",|\band\b|&", clause[: m.start()])[-1]
                if _DOOR_NON_PAINT_VERB.search(head) and not re.search(r"\bpaint(?:ing|ed)?\b", head, re.I):
                    continue
                n = 0
                for g in m.groups():
                    if not g:
                        continue
                    if str(g).lower() in ("one", "a", "an"):
                        n = 1
                        break
                    try:
                        n = int(g)
                        break
                    except ValueError:
                        continue
                if n <= 0:
                    continue
                is_louver = bool(re.search(r"\blouvr?e[rd]?\b|\blouvered\b", m.group(0)))
                sides = clause_sides
                if _BIFOLD_WORD.search(m.group(0)):
                    #a bifold door is painted one side at the per-side rate, and a bifold
                    # SET is 2 doors unless the job states the doors per set ("2 four-door bifold sets", "4 doors per set").
                    sides = 1
                    if _BIFOLD_SET_TAIL.match(clause[m.end() :]) or re.search(r"\bsets?\b", m.group(0), re.I):
                        per = _BIFOLD_DOORS_PER_SET.search(clause)
                        raw = (per.group(1) or per.group(2) or "").lower() if per else ""
                        per_set = _BIFOLD_NUM.get(raw) or (int(raw) if raw.isdigit() else 2)
                        n = n * max(1, per_set)
                if is_louver:
                    louv_d += n
                    louv_s += n * sides
                else:
                    reg_d += n
                    reg_s += n * sides
        return reg_d, reg_s, louv_d, louv_s

    reg_d, reg_s, louv_d, louv_s = _scan(paint_clauses)
    if reg_d + louv_d == 0:
        reg_d, reg_s, louv_d, louv_s = _scan(fallback)
    # "Paint the door" / "the interior door" is one door. Plural doors with no count ("Paint the
    # doors", "Paint the interior doors") is not a count, and "door casing" /
    # "door trim" is not a door.
    if reg_d + louv_d == 0:
        sing_re = re.compile(
            r"\b(?:louvr?e[rd]?|louvered|interior)\s+(?:\w+\s+){0,2}door\b(?!\s+(?:casings?|trim|frames?|jambs?|knobs?|hardware))|"
            r"\bpaint(?:ing)?\s+(?:the\s+)?door\b(?!\s+(?:casings?|trim|frames?|jambs?|knobs?|hardware))",
            re.I,
        )
        for clause in fallback:
            if sing_re.search(clause):
                one = bool(re.search(r"\b(?:one|1)\s+sides?\b", clause))
                both = bool(re.search(r"\bboth\s+sides?\b", clause))
                sides = 1 if one and not both else 2
                if re.search(r"\blouvr?e[rd]?\b|\blouvered\b", clause):
                    louv_d, louv_s = 1, sides
                else:
                    reg_d, reg_s = 1, sides
                break
    return reg_d, reg_s, louv_d, louv_s


def _paint_door_counts(job: str) -> tuple[int, int, bool]:
    """Return (doors, sides, is_louver). Default 2 sides unless one side is named."""
    text = (job or "").lower()
    reg_d, reg_s, louv_d, louv_s = _paint_door_breakdown(job)
    total_d = reg_d + louv_d
    if not total_d:
        return 0, 2, bool(re.search(r"\blouvr?e[rd]?\b|\blouvered\b", text))
    total_s = reg_s + louv_s
    if louv_d and not reg_d:
        return louv_d, max(1, louv_s // louv_d), True
    return total_d, max(1, total_s // total_d), False


_BIFOLD_WORD = re.compile(r"\bbi[\s-]?folds?\b", re.I)
_BIFOLD_SET_TAIL = re.compile(r"\s*(?:door\s+)?sets?\b", re.I)
_BIFOLD_NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "eight": 8}
_BIFOLD_DOORS_PER_SET = re.compile(
    r"\b(\d+|one|two|three|four|five|six|eight)[\s-]+(?:doors?|panels?)\s+bi[\s-]?folds?\b|"
    r"\b(\d+|one|two|three|four|five|six|eight)\s+(?:doors?|panels?)\s+(?:each|per\s+set|a\s+set|in\s+each)\b",
    re.I,
)


# A painted door, not its trim, casing, frame, jamb, or hardware.
_PAINTED_DOOR_RE = re.compile(
    r"\bdoors?\b(?!\s+(?:casings?|trim|frames?|jambs?|knobs?|levers?|locksets?|locks?|deadbolts?|latch(?:es)?|handles?|hardware|hinges?|stops?))",
    re.I,
)
_PAINTED_ONE_DOOR_RE = re.compile(
    r"\bdoor\b(?!\s+(?:casings?|trim|frames?|jambs?|knobs?|levers?|locksets?|locks?|deadbolts?|latch(?:es)?|handles?|hardware|hinges?|stops?))",
    re.I,
)


def _job_asks_door_paint(job: str) -> bool:
    """Door paint only when one clause names both paint and doors ("paint walls and doors",
 "paint 6 doors", "doors painted"). Trim is carpentry, not doors."""
    # "80 Lf. of trim and 1 louvre door": a unit abbreviation's period is not a sentence end.
    text = re.sub(r"\b(lf|ft|in|sq|sf|no|approx)\.", r"\1", job or "", flags=re.I)
    # P6: doors that are only the object of casing ("door casing on 4 doors",
    # "casing for 4 doors") are a casing ask, not a door-paint ask.
    text = re.sub(
        r"\b(?:door\s+)?(?:casings?|frames?|jambs?|trim)\s+(?:on|for|around|at)\s+(?:the\s+|all\s+)?(?:\d+|\w+)?\s*(?:interior\s+)?doors?\b",
        " casing ",
        text,
        flags=re.I,
    )
    try:
        import job_reader as _jr
        clauses = _jr._split_clauses(text)
    except Exception:
        clauses = re.split(r"[.;\n]", text)
    for clause in clauses:
        c = clause or ""
        if re.search(r"\bpaint(?:ing|ed)?\b|\bprime\s+and\s+paint\b", c, re.I) and (
            _PAINTED_DOOR_RE.search(c) or re.search(r"\bdoor\s+slabs?\b", c, re.I)
        ):
            return True
    # A painter's coat list: "Ceilings 1 coat, walls 2 coats, trim and 4 doors one side, 1 coat."
    return pe.coat_list_names(text, r"\bdoors?\b(?!\s+(?:casings?|trim|frames?|jambs?|knobs?|hardware))")


_COUNT_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "both": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
                "nine": 9, "ten": 10}
_COUNT_RE = r"(\d+|a|an|one|two|both|three|four|five|six|seven|eight|nine|ten)"
_CASING_OPENING_RE = re.compile(
    rf"\b{_COUNT_RE}\s+(?:interior\s+)?(?:door\s+)?(?:casings?|frames?|jambs?)\b|"
    rf"\b(?:door\s+)?(?:casings?|frames?|jambs?|trim)\s+(?:on|for|around|at)\s+(?:the\s+|all\s+)?{_COUNT_RE}\s+(?:interior\s+)?doors?\b", re.I)
# One frame with no count: "the door frame", "the door casing", "the door jamb". A plural with no count is not counted.
_ONE_CASING_RE = re.compile(r"\b(?:the|this|that)\s+(?:interior\s+|front\s+|back\s+|bedroom\s+|bathroom\s+|closet\s+)?door\s+(?:casing|frame|jamb)\b", re.I)
_ONE_WINDOW_RE = re.compile(r"\b(?:the|this|that)\s+(?:(?:bedroom|bathroom|kitchen|front|back|living\s+room)\s+)?window(?:\s+(?:sash|trim|casing|frame))?\b(?!\s*s\b)", re.I)
_WINDOW_PAINT_RE = re.compile(
    rf"\b{_COUNT_RE}\s+(?:(?:double[\s-]hung|single[\s-]hung|interior|exterior|wood|wooden|old|new|existing|"
    rf"bedroom|bathroom|bath|kitchen|living\s+room|dining\s+room|family\s+room|hall(?:way)?|basement|attic|"
    rf"laundry|garage|office|front|back|rear|side|upstairs|downstairs|bay|casement|picture|small|large|tall)\s+)*"
    rf"windows?(?:\s+(?:sash(?:es)?|trim|casings?|frames?))?\b",
    re.I,
)
_NOT_PAINT_WORK = re.compile(
    r"\b(?:install\w*|replac\w*|remov\w*|demo\w*|hang\w*|caulk\w*|wash\w*|clean\w*|"
    r"no|not|without|except|don['’]?t|do\s+not|skip\w*|exclud\w*)\b",
    re.I,
)
_PAINT_OR_OTHER_CUE = re.compile(
    r"(?P<paint>\bpaint(?:ing|ed)?(?:\s+and\s+caulk\w*)?\b|\bprime(?:d|ing)?\b)|"
    r"(?P<other>\b(?:install\w*|replac\w*|remov\w*|demo\w*|hang\w*|caulk\w*|wash\w*|clean\w*|"
    r"no|not|without|except|don['’]?t|do\s+not|skip\w*|exclud\w*)\b)",
    re.I,
)


def _count(word: str) -> int:
    return _COUNT_WORDS.get(str(word).lower()) or int(word)


def _paint_sentences(job: str) -> list:
    """Sentences that paint: the paint verb, or a painter's coat list in a job that says paint."""
    text = re.sub(r"\b(lf|ft|in|sq|sf|no|approx)\.", r"\1", job or "", flags=re.I)
    if not re.search(r"\bpaint", text, re.I):
        return []
    return [x for x in re.split(r"[.;\n]+", text)
            if re.search(r"\bpaint(?:ing|ed)?\b", x, re.I) or pe._COAT_LIST.search(x)]


def _is_painted_match(sentence: str, start: int) -> bool:
    """True when the work cue governing the token at `start` is paint (not install/replace/caulk-only/negation)."""
    last = None
    for m in _PAINT_OR_OTHER_CUE.finditer(sentence, 0, start):
        last = m
    if last is not None:
        return bool(last.group("paint"))
    return not _NOT_PAINT_WORK.search(sentence)


_TRIM_ON_DOORS_RE = re.compile(
    r"\b(?:door\s+)?(?:casings?|frames?|jambs?|trim)\s+(?:on|for|around|at)\s+(?:the\s+|all\s+)?(?:\d+|\w+)?\s*(?:interior\s+)?doors?\b", re.I)


def doors_only_locate_trim(job: str) -> bool:
    """"Paint the door frames on 4 doors.": every door in the text only says where the casing, frame, jamb or trim is.
 A job that installs or paints doors elsewhere ("install 3 doors, base, paint") is not this."""
    text = job or ""
    return bool(_TRIM_ON_DOORS_RE.search(text)) and not _PAINTED_DOOR_RE.search(_TRIM_ON_DOORS_RE.sub(" ", text))


def paint_casing_openings(job: str, painted_doors: int = 0) -> int:
    """Door openings whose casing / frame is painted. A counted casing, frame or jamb; else the painted door count when
 the job paints trim ("walls, trim and 2 doors": 2 openings)."""
    named = 0
    for x in _paint_sentences(job):
        found = [m for m in _CASING_OPENING_RE.finditer(x) if _is_painted_match(x, m.start())]
        for m in found:
            named += _count(m.group(1) or m.group(2))
        if not found:
            m1 = _ONE_CASING_RE.search(x)
            if m1 and _is_painted_match(x, m1.start()):
                named += 1      # "Paint the door frame." is one frame (it billed $N)
    if named:
        return named
    # A stated trim footage ("80 lf of trim and 1 louvre door") already carries its casing: no frame line on top.
    if not painted_doors or not pe._job_asks_trim_paint(job) or _stated_trim_paint_lf(job) is not None:
        return 0
    return int(painted_doors)


def paint_window_count(job: str) -> int:
    """Windows painted (sash and trim), each. A window installed, replaced or caulked-only is not painted here."""
    total = 0
    for x in _paint_sentences(job):
        found = [m for m in _WINDOW_PAINT_RE.finditer(x) if _is_painted_match(x, m.start())]
        total += sum(_count(m.group(1)) for m in found)
        if not found:
            m1 = _ONE_WINDOW_RE.search(x)
            if m1 and _is_painted_match(x, m1.start()):
                total += 1      # ET edge case / "Paint the window frame." is one window (it billed $N)
    return total


_SPOT_SPACKLE_RE = re.compile(
    r"\b(?:minor|spot|light|small)\s+spackl\w*|\bspackl\w*\s+(?:the\s+)?(?:minor\s+|small\s+)?(?:spots?|dings?|nail\s+holes?)|"
    r"\bminor\s+(?:spots?|dings?|repairs?)\b", re.I)
TRIM_ESTIMATE_SUFFIX = " — footage estimated from living area, confirmed at walkthrough"
_WHOLE_HOUSE_TRIM_RE = re.compile(
    r"\bwhole[\s-]?(?:house|home)\b|\bentire\s+(?:house|home)\b|\bfull\s+house\b|\bthroughout\b", re.I
)


def whole_house_trim_lf_estimate(job: str) -> Optional[float]:
    """Trim lf for "Whole house 1400 sf living. Paint walls and trim.": living x 0.32 (the baseboard estimate).

 None unless the job names the whole house (or "throughout") and states living sf. A named room, a stated
 trim lf, or a baseboard row on the board is read before this.
 """
    text = job or ""
    if not _WHOLE_HOUSE_TRIM_RE.search(text):
        return None
    living = pe._parse_living_sf(text)
    if not living:
        return None
    return float(round(float(living) * 0.32))


def _paint_extras(job: str, items: list, rc: Optional[dict]) -> list:
    """Trim paint, per-side door paint, and Paint & supplies on every shop with paint labor."""
    if not rc or not pe._job_says_paint(job):
        return items
    if pe._is_paint_touch_job(job) or pe._is_paint_punch_job(job):
        return items
    out = list(items or [])
    text = job or ""
    # Never stack trim paint with install+paint carpentry on same footage.
    has_install_paint_base = any(
        re.search(r"baseboard.*install\s*\+\s*paint|install\s*\+\s*paint.*baseboard|clam-shell",
                  str(r.get("description") or ""), re.I)
        for r in out
    )
    if pe._job_asks_trim_paint(job) and not has_install_paint_base:
        already = any(
            re.search(r"paint base\s*/\s*casing|\bpaint trim\b", str(r.get("description") or ""), re.I)
            for r in out
        )
        if not already:
            lf = _stated_trim_paint_lf(job)
            if lf is None:
                # The base on the board is the base that gets painted.
                base_rows = [r for r in out if pe._is_baseboard_board_row(r)]
                if base_rows:
                    lf = float(base_rows[0].get("quantity") or 0) or None
            estimated = False
            if lf is None:
                # ("best happy medium"): a whole-house job with living sf that names trim prices trim
                # paint from the same living x 0.32 baseboard estimate, marked for the walkthrough. Casing still
                # prices only from a door count.
                lf = whole_house_trim_lf_estimate(text)
                estimated = lf is not None
            if lf is None:
                # fall back to baseboard formula when rooms exist
                try:
                    rooms = pe._paint_mat.parse_rooms_ft(job)
                    if rooms:
                        peri = sum(2 * (w + l) for w, l in rooms)
                        lf = float(peri)
                except Exception:
                    lf = None
            if lf and lf > 0:
                row = _card_line(rc, "paint base / casing", qty=lf) or _card_line(
                    rc, "paint base", qty=lf
                )
                if row:
                    if estimated:
                        row["description"] = f"{row['description']}{TRIM_ESTIMATE_SUFFIX}"
                    out.append(row)

    # (12:52 AM ET): the doors / drawers counted with cabinet painting ("Paint the kitchen cabinets,
    # 6 doors and 4 drawers, and paint 3 bedroom doors.") never feed the interior-door count: 3 doors, not 6.
    job = _without_cabinet_door_counts(job)
    reg_d, reg_s, louv_d, louv_s = _paint_door_breakdown(job)
    doors = reg_d + louv_d
    if doors and not _job_asks_door_paint(job):
        reg_d = reg_s = louv_d = louv_s = doors = 0  # "Paint walls and trim" with doors named elsewhere is not door paint 
    elif not doors and _job_asks_door_paint(job):
        # "Install 3 prehung doors. Paint walls and doors." — the shared door count ( Q9b).
        # "Paint walls, ceiling, trim, and door" names one door and no count: no count means one
        # (miss #11; ). Plural "doors" with no count stays 0 rather than guessing.
        # "Paint the front door" is one painted door, not an entry-door install.
        doors = count_doors(job)
        if not doors and _PAINTED_ONE_DOOR_RE.search(job or "") and not _PAINTED_DOOR_RE.search(
            re.sub(r"\bdoor\b", " ", job or "", flags=re.I)
        ):
            doors = 1
        if doors:
            is_louver_fb = bool(re.search(r"\blouvr?e[rd]?\b|\blouvered\b", job or "", re.I))
            if is_louver_fb:
                louv_d, louv_s = doors, doors * 2
            else:
                reg_d, reg_s = doors, doors * 2
    if doors:
        has_package = any(
            re.search(
                r"paint\s+6\s+standard\s+door|15-lite|9-lite|door slabs?\s*\(both|"
                r"^paint doors$|\bpaint doors\b",
                str(r.get("description") or ""),
                re.I,
            )
            for r in out
        )
        already_door = any(
            re.search(
                r"paint interior door, regular|paint louver door|paint interior door slab",
                str(r.get("description") or ""),
                re.I,
            )
            for r in out
        )
        if not has_package and not already_door:
            if reg_s > 0:
                row = _card_line(rc, "paint interior door, regular — per side", qty=reg_s)
                if row:
                    out.append(row)
            if louv_s > 0:
                row = _card_line(rc, "paint louver door — per side", qty=louv_s)
                if row:
                    out.append(row)

    # (painted trim is three measured lines): door and window casing bill per opening, not as lf. One
    # Paint door casing / jamb per door when the job paints trim and counts its doors, or counts casings / frames / jambs;
    # one Paint window sash / trim per window painted.
    casings = paint_casing_openings(job, doors)
    if casings and not any("paint door casing" in str(r.get("description") or "").lower() for r in out):
        row = _card_line(rc, "paint door casing / jamb", qty=casings)
        if row:
            out.append(row)
    windows = paint_window_count(job)
    if windows and not any("paint window" in str(r.get("description") or "").lower() for r in out):
        row = _card_line(rc, "paint window sash / trim", qty=windows)
        if row:
            out.append(row)

    # Card merge: the Paint card's prep line comes over. "Minor spackle" / "spot spackle" on a paint job
    # with wall or ceiling paint is one Prep — spot spackle at the small-hole patch price. Not with a patch or hang line.
    if _SPOT_SPACKLE_RE.search(text) and any(
            re.search(r"paint interior walls|paint ceiling", str(r.get("description") or ""), re.I) for r in out) and not any(
            re.search(r"patch|sheetrock|spackle|skim", str(r.get("description") or ""), re.I) for r in out):
        prep = _card_line(rc, "patch drywall small hole", qty=1)
        if prep:
            prep["description"] = "Prep — spot spackle"
            prep["notes"] = "Minor spots / prep before paint."
            out.append(prep)

    # Paint & supplies whenever any paint labor is on the board.
    has_paint_labor = any(
        re.search(
            r"paint interior walls|paint ceiling|paint base\s*/\s*casing|paint trim|paint door casing|paint window sash|"
            r"paint interior door|paint louver door|paint touch-up|paint &\s*supplies",
            str(r.get("description") or ""),
            re.I,
        )
        for r in out
    )
    has_supplies = any(
        re.search(
            r"paint\s*(?:&|and)?\s*supplies",
            str(r.get("description") or ""),
            re.I,
        )
        for r in out
    )
    if has_paint_labor and not has_supplies:
        supplies = pe._paint_supplies_row(job, out, rc)
        if supplies:
            out.append(supplies)
    return out


def _ceiling_fan_new_location_cue(text: str) -> bool:
    """New-location ceiling fan. `add a (ceiling)? fan` ignores a bath/exhaust/vent clause."""
    cue = (
        r"new location|new spot|where there is none|"
        r"no fixture now|there isn'?t one|where there is no fixture|"
        r"no box there now|no fixture there|no box there"
    )
    add_fan = r"add(?: a)? (?:ceiling )?fan"
    bath_word = r"\b(?:bath|bathroom|exhaust|vent|vented|fart)\b"
    for clause in re.split(r"[.!?;\n]+", text or ""):
        has_bath = bool(re.search(bath_word, clause, re.I))
        has_ceiling = bool(re.search(r"ceil(?:ing|ng)\s+fans?", clause, re.I))
        if has_bath and not has_ceiling:
            continue
        if has_bath and has_ceiling:
            if re.search(cue, clause, re.I):
                return True
            continue
        if re.search(cue, clause, re.I) or re.search(add_fan, clause, re.I):
            return True
    return False


def _ceiling_fan_needs_home_run(text: str) -> bool:
    """True when a home-run / new circuit ask belongs to the ceiling fan (not separate counted circuits)."""
    if pe._job_says_no_new_circuit(text):
        return False
    cue = r"home-?run|new circuit|dedicated circuit|from the panel"
    for src in (text or "", pe.raw_job_text(text or "")):
        for sent in re.split(r"[.!?\n;]+", src):
            if re.search(r"\bfans?\b", sent, re.I) and re.search(cue, sent, re.I):
                return True
    # Standalone home-run / dedicated circuit sentence with no separate counted circuits.
    if not stated_new_circuits(text).total and re.search(cue, text or "", re.I):
        return True
    return False


def _apply_new_named_lines(job: str, items: list, rc: Optional[dict]) -> list:
    """New 2026-09-29 lines: fan new location, drywall patch visit, valve extras, wall-oven extras."""
    if not rc:
        return items
    out = list(items or [])
    pid = _pid(rc)
    text = job or ""

    if pe._job_asks_ceiling_fan(job):
        new_loc = _ceiling_fan_new_location_cue(text) and not re.search(
            r"remove and replace|replace.{0,24}ceiling fan|swap.{0,24}ceiling fan|"
            r"in place of|instead of|replacing the existing",
            text,
            re.I,
        )
        if new_loc:
            fan_qty = float(count_qualified_noun(text, r"ceil(?:ing|ng)\s+fans?\b", max_words=4) or 1)
            out = [r for r in out if "ceiling fan" not in str(r.get("description") or "").lower()]
            row = _card_line(rc, "install ceiling fan — new location", qty=fan_qty) or _card_line(
                rc, "install ceiling fan", "new location", qty=fan_qty
            )
            if row:
                out.append(row)
            if _ceiling_fan_needs_home_run(text):
                add = _card_line(rc, "new home-run circuit")
                if add:
                    out.append(add)
        else:
            # keep Replace ceiling fan from named-task helper
            pass

    import scope_flags as _sf

    _patch_item = r"\bpatch(?:es|ed|ing)?\b|\bholes?\b"
    patch_text = _sf.strip_excluded_item_clauses(text, _patch_item)
    patch_only = bool(
        re.search(r"patch-?only|patch(?:ing)? only visit|small drywall patch", patch_text, re.I)
    ) or (
        re.search(r"\bpatch\b.{0,40}\bholes?\b|\bholes?\b.{0,40}\bpatch\b", patch_text, re.I)
        and not pe._job_says_paint(job)
        and not pe._is_paint_touch_job(job)
    )
    already_done = bool(re.search(r"patch(?:ing|ed)?\s+by\s+others", text, re.I))
    # (6:49 PM ET): counted drywall holes bill the hole lines on Full home too (nail holes are paint prep).
    import approved_lines as _al

    full_home_holes = pid == "full_home" and _al.drywall_holes_asked(
        _sf.strip_excluded_item_clauses(pe.raw_job_text(job or ""), _patch_item)
    )
    if ((patch_only and pid == "general") or full_home_holes) and not already_done:
        count = None
        if pe._is_paint_punch_job(text):
            count = None
        else:
            from job_counts import strip_size_pairs as _strip_sizes

            hole_text = _strip_sizes(patch_text)
            try:
                import job_reader as _jr
                if _jr.count_is_vague(hole_text, r"holes?"):
                    count = None
                else:
                    count = _jr.parse_stated_count(
                        hole_text, r"(?:(?:small|little|tiny)\s+)*(?:drywall\s+)?holes?"
                    )
            except Exception:
                count = pe._job_count(
                    hole_text, r"\b(\d+)\s+(?:(?:small|little|tiny)\s+)?(?:drywall\s+)?holes?"
                ) or None
            if not count and re.search(r"\b(one|a|first)\b.{0,24}hole", hole_text, re.I):
                count = 1
        if count and count >= 1:
            has_first = any(
                "small drywall patch" in str(r.get("description") or "").lower()
                and "first hole" in str(r.get("description") or "").lower()
                for r in out
            )
            if not has_first:
                first = _card_line(rc, "small drywall patch", "first hole")
                if first:
                    out.append(first)
            if count >= 2:
                has_extra = any(
                    "small drywall patch" in str(r.get("description") or "").lower()
                    and "additional hole" in str(r.get("description") or "").lower()
                    for r in out
                )
                if not has_extra:
                    extra = _card_line(rc, "small drywall patch", "additional hole", qty=count - 1)
                    if extra:
                        out.append(extra)

    if re.search(r"\bvalve\s+relocate\b|\brelocate\b[^.;!\n]{0,24}\bvalve\b|\bmove\b[^.;!\n]{0,24}\bvalve\b", text, re.I):
        if not any("valve relocate" in str(r.get("description") or "").lower() for r in out):
            add = _card_line(rc, "tub/shower valve relocate")
            if add:
                out.append(add)
            rough = _card_line(rc, "tub/shower valve rough-in")
            if rough and not any("valve rough-in" in str(r.get("description") or "").lower() for r in out):
                out.append(rough)

    if pe._job_asks_wall_oven(job):
        if not pe._job_says_no_new_circuit(text) and re.search(
            r"240|new circuit|dedicated circuit|new power", text, re.I
        ):
            add = _card_line(rc, "wall oven", "240")
            if add and not any("240" in str(r.get("description") or "").lower() for r in out):
                out.append(add)
        if re.search(r"gas line|run gas", text, re.I):
            add = _card_line(rc, "wall oven", "gas line", extra_notes=GAS_PERMIT_NOTE)
            if add and not any("gas line" in str(r.get("description") or "").lower() for r in out):
                out.append(add)
        if re.search(r"modif(?:y|ying) (?:the )?cabinet|cabinet opening", text, re.I):
            add = _card_line(rc, "modify", "oven cabinet")
            if add:
                out.append(add)
        haul_app = bool(
            re.search(
                r"haul away.{0,24}(?:old )?(?:oven|appliance)|take away the old|"
                r"take the old one away|haul(?:ing)?\s+old\s+\w+\s+away|"
                r"get rid of (?:the )?old|"
                r"(?:old )?(?:oven|appliance).{0,24}haul away",
                text,
                re.I,
            )
        )
        if haul_app and not pe._mentions_demo(job):
            already = any(
                "haul away old appliance" in str(r.get("description") or "").lower()
                for r in out
            )
            add = _card_line(rc, "haul away old appliance")
            if add and not already:
                out.append(add)

    if re.search(r"valve rough-?in|new tub/shower valve|new shower valve", text, re.I):
        if not any("valve rough-in" in str(r.get("description") or "").lower() for r in out):
            add = _card_line(rc, "tub/shower valve rough-in")
            if add:
                out.append(add)

    # P7 + P1: priming new/bare drywall the job did NOT hang is its own prime line
    # (the rock card already includes PVA prime when the job hangs rock).
    if re.search(r"\bprim(?:e|ing)\b", text, re.I) and re.search(
        r"\b(?:new|bare)\s+(?:drywall|sheetrock|wallboard)\b", text, re.I
    ) and not any(
        re.search(r"sheetrock|prime new drywall", str(r.get("description") or ""), re.I) for r in out
    ):
        try:
            prime_sf = pe._paint_mat.parse_explicit_paint_sf(text)[0]
        except Exception:
            prime_sf = 0.0
        if prime_sf:
            add = _card_line(rc, "prime new drywall", qty=float(prime_sf))
            if add:
                out.append(add)

    # Named knobs / levers on existing doors ($N each on the card). Not beside a
    # prehung install or slab hang line, which already include the knob.
    knobs_n = stated_knob_count(text)
    if knobs_n and not any(
        re.search(r"door install|door slab|prehung|pre-hung|knob", str(r.get("description") or ""), re.I) for r in out
    ):
        add = _card_line(rc, "install door knob/lever", qty=float(knobs_n))
        if add:
            out.append(add)

    # Named ceiling light fixtures ($N each on the card). Not when the
    # Finish electric package covers fixtures; never vanity bar, bath light, wafer, or fan lines.
    fixtures_n = stated_light_fixture_count(text)
    if fixtures_n and not pe._job_asks_whole_finish_electric(text) and not any(
        re.search(r"finish electric|ceiling light fixture", str(r.get("description") or ""), re.I) for r in out
    ):
        add = _card_line(rc, "install ceiling light fixture", qty=float(fixtures_n))
        if add:
            out.append(add)

    # A stated patch area takes the place of the per-hole lines. Small holes with no sf keep them.
    patch_sf = stated_patch_sf(text)
    if patch_sf:
        # job_reader may append "Patch-only visit. N small drywall hole(s)." — that is not a stated count.
        typed = re.sub(r"Patch-only visit\.\s*\d+\s+small drywall holes?\.", " ", text, flags=re.I)
        if not re.search(r"\b\d+\s+(?:small\s+|little\s+|tiny\s+)*(?:drywall\s+)?holes?\b", typed, re.I):
            # The patch area is the line; per-hole visit lines are for hole counts with no sf.
            out = [
                r for r in out
                if not re.search(r"small drywall patch", str(r.get("description") or ""), re.I)
            ]
        # (5:38 PM ET): a measured patch never falls back to the sheetrock card. It is the $N/sf line
        # (pricing_engine.apply_approved_lines); a card without that line gets the "needs a card line" HOLD.

    out = _apply_ed17_lines(text, out, rc)
    out = _apply_general_permit_line(text, out, rc)
    out = _apply_pent_roof_lines(job, out, rc)
    return out


# Ed (2026-11-15): "Yes, add the $N permit line to General." Same trigger as the
# Full home pin (pe._MENTIONED_EACH_PINS "permits"): a permit is named, not "no permits" /
# "customer pulls permits". Also off when the job says permits are not included.
_PERMIT_NOT_INCLUDED = re.compile(pe.PERMIT_NOT_INCLUDED_RE, re.I)


def _apply_general_permit_line(text: str, items: list, rc: Optional[dict]) -> list:
    """General (and KBB, which prices off General): $N permit service (pull permits, meet inspectors) when a permit is named."""
    out = list(items or [])
    if _pid(rc) not in {"general", "kitchen_bath_basement"}:
        return out
    pin = next((p for p in pe._MENTIONED_EACH_PINS if p[0] == "permits"), None)
    if pin is None:
        return out
    _sid, want, refuse, present, needles, qty, _unit = pin
    if not pe._job_mentions(text, want, refuse) or _PERMIT_NOT_INCLUDED.search(text or ""):
        return out
    if _has_row(out, present):
        return out
    add = _card_line(
        rc, "permit service",
        qty=float(qty or 1.0),
        extra_notes="Pinned — job named a permit (Ed t727s3553: permit line on General).",
    )
    if add:
        out.append(add)
    return out


# The ceiling line never says "overhead": _is_summary_row drops any row with that word.
_FURRING_NEEDLES = {
    "walls": ("furring strips on walls",),
    "brick": ("furring strips on brick",),
    "ceiling": ("furring strips on ceiling",),
}


def _has_row(out: list, pattern: str) -> bool:
    return any(re.search(pattern, str((r or {}).get("description") or ""), re.I) for r in out)


def _apply_ed17_lines(text: str, items: list, rc: Optional[dict]) -> list:
    """: 20A circuit / breaker, 3-way switch / dimmer, furring by surface.

 Only on a card that has these lines (Full home). Counts come from job_counts; no count
 means no line here (labor_slices adds the $N HOLD). Prices come from the rule table.
 """
    out = list(items or [])
    rewire = _has_row(out, r"whole-house rewire")
    finish_pkg = _has_row(out, r"^finish electric")

    amps = stated_20a(text)
    # Ed (2026-11-18): "20 and 15 amp same price". A new circuit at 15A, at 20A, or with no amps given is
    # the one circuit line, per circuit. Fan-clause circuits are excluded in stated_new_circuits, so a ceiling fan
    # home-run add-on never suppresses separate counted circuits.
    circuits = stated_new_circuits(text)
    if circuits.total and not rewire and not _has_row(out, r"20a breaker \+ circuit"):
        # One card line, one price (Ed ). labor_slices.label_circuit_rows splits it by amps at the end.
        add = _card_line(rc, "new 20a breaker + circuit", qty=float(circuits.total))
        if add:
            out.append(add)
    if amps.breakers and not rewire and not _has_row(out, r"replace 20a breaker"):
        add = _card_line(rc, "replace 20a breaker only", qty=float(amps.breakers))
        if add:
            out.append(add)

    three = stated_three_way(text)
    switch_card = pe._card_find(rc, "3-way switch (labor)")
    # Ed /: a 3-way dimmer bills $N in place of the switch at its own
    # location, never both. stated_three_way.switches is already the remaining
    # regular switches (the dimmer is not subtracted twice).
    switches = int(three.switches)
    if switch_card and switches and not rewire and not finish_pkg and not _has_row(out, r"^3-way switch \(labor\)"):
        #the 3-way switches already left Add new switch (pe.single_pole_switch_qty).
        add = _card_line(rc, "3-way switch (labor)", qty=float(switches))
        if add:
            out.append(add)
    if three.dimmers and not rewire and not finish_pkg and not _has_row(out, r"3-way dimmer"):
        add = _card_line(rc, "3-way dimmer", qty=float(three.dimmers))
        if add:
            out.append(add)

    areas, _need_sf = stated_furring(text)
    for surface in ("walls", "brick", "ceiling"):
        sf = areas.get(surface)
        needles = _FURRING_NEEDLES[surface]
        if sf and not _has_row(out, needles[0]):
            add = _card_line(rc, *needles, qty=float(sf))
            if add:
                out.append(add)
    return out


def _job_asks_pent_roof(job: str) -> bool:
    return bool(re.search(r"\bpent\b", job or "", re.I))


_PENT_UNIT = r"(?:(?:lf|lin(?:ear)?\.?\s*(?:ft|feet)|ft|feet|foot)\b|['’](?!\w))"
_OTHER_LINEAR_TRADE = re.compile(
    r"\b(?:baseboards?|casing|trim|crown|gutters?|countertops?|cabinets?|fenc\w*|decks?|walls?)\b",
    re.I,
)


def _parse_pent_lf(job: str) -> Optional[float]:
    """Stated pent length (lf). Never invent — None when missing."""
    text = job or ""
    if not _job_asks_pent_roof(text):
        return None
    pent_patterns = (
        rf"(\d+(?:\.\d+)?)\s*-?\s*{_PENT_UNIT}\s*(?:of\s+)?(?:(?:new|shingle|metal)\s+)*pent\b",
        rf"\bpent(?:\s+roof)?[^.;!\n\d]{{0,48}}(\d+(?:\.\d+)?)\s*-?\s*{_PENT_UNIT}(?!\s+projection\b)",
    )
    for pat in pent_patterns:
        m = re.search(pat, text, re.I)
        if m:
            try:
                v = float(m.group(1))
            except (TypeError, ValueError):
                continue
            if v > 0:
                return v
    sents = re.split(r"[.;!?\n]+", text)
    # "48 ft long × 2 ft projection" may sit on the line after "Shingle pent roof..."
    for sent in sents:
        if not _job_asks_pent_roof(sent) and _OTHER_LINEAR_TRADE.search(sent):
            continue
        m = re.search(r"(\d+(?:\.\d+)?)\s*-?\s*(?:ft|feet|foot)\s+long\b", sent, re.I)
        if m:
            try:
                v = float(m.group(1))
            except (TypeError, ValueError):
                continue
            if v > 0:
                return v
    # Only read bare lf / trailing feet mark inside a sentence that mentions pent.
    for sent in sents:
        if not _job_asks_pent_roof(sent):
            continue
        m = re.search(
            r"(\d+(?:\.\d+)?)\s*(?:(?:lf|lin(?:ear)?\.?\s*(?:ft|feet))\b|['’](?!\w))"
            r"(?!\s*(?:of\s+)?(?:baseboards?|casing|trim|crown|gutters?|countertops?|cabinets?|projection)\b)",
            sent,
            re.I,
        )
        if m:
            try:
                v = float(m.group(1))
            except (TypeError, ValueError):
                continue
            if v > 0:
                return v
    return None


def _parse_pent_projection_in(job: str) -> Optional[float]:
    """Projection in inches when stated; None → default 24 in (no extra line)."""
    text = job or ""
    m = re.search(
        r"(\d+(?:\.\d+)?)\s*(?:in(?:ch(?:es)?)?|\"|″)\s+projection",
        text,
        re.I,
    )
    if m:
        return float(m.group(1))
    m = re.search(
        r"(?:×|x)\s*(\d+(?:\.\d+)?)\s*(?:ft|feet)\s+projection",
        text,
        re.I,
    )
    if m:
        return float(m.group(1)) * 12.0
    m = re.search(
        r"(\d+(?:\.\d+)?)\s*(?:ft|feet)\s+projection",
        text,
        re.I,
    )
    if m:
        return float(m.group(1)) * 12.0
    return None


def _rt_priced_row(
    desc: str,
    qty: float,
    unit: str,
    shop: str,
    *,
    minimum: Optional[float] = None,
    unit_price: Optional[float] = None,
) -> Optional[dict]:
    mid = rt.mid_for(desc, shop)
    if mid is None and unit_price is None:
        return None
    rate = float(unit_price if unit_price is not None else mid)
    q = float(qty)
    total = rate * q
    if minimum is not None:
        total = max(float(minimum), total)
    up = rate if (minimum is None or rate * q >= float(minimum) or q <= 0) else (total / q)
    row = _row(desc, q, unit, up)
    row["total"] = round(total, 2)
    row["unit_price"] = round(up, 2)
    row["notes"] = rt.customer_note_for(desc)
    return row


def _job_asks_pent_masonry(job: str) -> bool:
    return bool(
        re.search(r"\b(?:brick|masonry|block|rough\s+brick)\b", job or "", re.I)
    )


def _job_asks_pent_lift(job: str) -> bool:
    """Lift/boom/two-story access. Pent-gated by caller — paint two-story alone never reaches here."""
    return bool(
        re.search(
            r"\blift\b|\bboom\b|two[-\s]?stor(?:y|ies)|2[-\s]?stor(?:y|ies)",
            job or "",
            re.I,
        )
    )


def _relocate_downspout_qty(job: str) -> int:
    text = job or ""
    if not re.search(
        r"\b(?:relocate|move|offset)\b[^.;!\n]{0,48}\b(?:downspouts?|leaders?)\b|"
        r"\b(?:downspouts?|leaders?)\b[^.;!\n]{0,48}\b(?:relocate|move|offset)\b",
        text,
        re.I,
    ):
        return 0
    try:
        import job_reader as _jr

        n = _jr.parse_stated_count(text, r"(?:downspouts?|leaders?)")
        if n:
            return int(n)
    except Exception:
        pass
    m = re.search(
        r"(\d+|one|two|three|four|five|a|an)\s+(?:existing\s+)?(?:downspouts?|leaders?)",
        text,
        re.I,
    ) or re.search(
        r"\b(?:relocate|move|offset)\s+(\d+|one|two|three|four|five|a|an)\s+"
        r"(?:existing\s+)?(?:downspouts?|leaders?)",
        text,
        re.I,
    )
    if m:
        tok = str(m.group(1)).lower()
        if tok in {"a", "an", "one"}:
            return 1
        words = {"two": 2, "three": 3, "four": 4, "five": 5}
        if tok in words:
            return words[tok]
        try:
            return int(tok)
        except ValueError:
            pass
    return 1


def _apply_pent_roof_lines(job: str, items: list, rc: Optional[dict]) -> list:
    """pent roof pack — prices from rule_table only."""
    if not rc:
        return items
    pid = _pid(rc)
    if pid not in {"general", "full_home"}:
        return items
    out = list(items or [])
    text = job or ""
    asks = _job_asks_pent_roof(text)
    lf = _parse_pent_lf(text) if asks else None

    # Drop any prior pent rows so re-apply is deterministic.
    out = [
        r
        for r in out
        if not re.search(
            r"pent roof|relocate downspout",
            str(r.get("description") or ""),
            re.I,
        )
    ]

    if asks and lf is not None:
        roof = _rt_priced_row(
            PENT_ROOF_DESC, lf, "lin ft", pid, minimum=rt.min_total_for(PENT_ROOF_DESC, pid)
        )
        if roof:
            out.append(roof)
        if _job_asks_pent_masonry(text):
            mas = _rt_priced_row(PENT_MASONRY_DESC, lf, "lin ft", pid)
            if mas:
                out.append(mas)
        if _job_asks_pent_lift(text):
            lift = _rt_priced_row(
                PENT_LIFT_DESC, lf, "lin ft", pid, minimum=rt.min_total_for(PENT_LIFT_DESC, pid)
            )
            if lift:
                out.append(lift)
        proj = _parse_pent_projection_in(text)
        if proj is not None and proj > 24:
            sixths = int((proj - 24) // 6)
            if sixths >= 1:
                rate = float(rt.mid_for(PENT_EXTRA_PROJ_DESC, pid) or 20.0) * sixths
                extra = _rt_priced_row(
                    PENT_EXTRA_PROJ_DESC, lf, "lin ft", pid, unit_price=rate
                )
                if extra:
                    out.append(extra)
    # asks + no lf → HOLD via extra_sheet_notes (never invent length)

    n_ds = _relocate_downspout_qty(text)
    if n_ds > 0:
        ds = _rt_priced_row(RELOCATE_DOWNSPOUT_DESC, float(n_ds), "each", pid)
        if ds:
            out.append(ds)
    return out


def _drop_never_stack(items: list) -> list:
    out = list(items or [])
    if any(pe._is_demo_labor_row(r) for r in out):
        out = [
            r
            for r in out
            if not re.search(
                r"haul to dump|kitchen dump|trash removal|haul trash|remove old|haul away old appliance",
                str(r.get("description") or ""),
                re.I,
            )
        ]
    if any(pe._is_flat_demo_row(r) or pe._is_dumpster_row(r) for r in out):
        out = [r for r in out if not pe._is_haul_and_dump_row(r)]
    kitchen_demo = [
        str(r.get("description") or "").lower()
        for r in out
        if str(r.get("description") or "").lower().startswith("kitchen demo")
    ]
    if any("sink and countertop" in name for name in kitchen_demo) and any(
        "sink and countertop" not in name for name in kitchen_demo
    ):
        out = [
            r for r in out
            if "sink and countertop" not in str(r.get("description") or "").lower()
        ]
    if any("haul away old appliance" in str(r.get("description") or "").lower() for r in out):
        out = [
            r
            for r in out
            if not re.search(r"haul to dump", str(r.get("description") or ""), re.I)
        ]
    visit_patch = any(
        "small drywall patch" in str(r.get("description") or "").lower()
        and ("first hole" in str(r.get("description") or "").lower()
             or "additional hole" in str(r.get("description") or "").lower())
        for r in out
    )
    if visit_patch:
        out = [r for r in out if not pe._is_patch_small_hole_row(r)]
    collapse = {
        "haul away old appliance (labor)",
        "patch drywall small hole (labor)",
    }
    seen_desc: set[str] = set()
    deduped_same = []
    for r in out:
        key = str(r.get("description") or "").strip().lower()
        if key in collapse and key in seen_desc:
            continue
        seen_desc.add(key)
        deduped_same.append(r)
    out = deduped_same
    hang = [r for r in out if pe._is_hang_and_set_row(r)]
    if hang:
        out = [r for r in out if not pe._is_per_box_cabinet_row(r)]
        kept_hang = False
        deduped = []
        for r in out:
            if pe._is_hang_and_set_row(r) and "extra boxes" not in str(r.get("description") or "").lower():
                if kept_hang:
                    continue
                kept_hang = True
            deduped.append(r)
        out = deduped

    has_pent = any(
        "pent roof, 24 in projection" in str(r.get("description") or "").lower()
        for r in out
    )
    has_pent_masonry = any(
        "masonry / brick ledger" in str(r.get("description") or "").lower()
        for r in out
    )
    has_relocate_ds = any(
        "relocate downspout" in str(r.get("description") or "").lower() for r in out
    )
    if has_pent:
        out = [
            r
            for r in out
            if not re.search(
                r"roof tear-off|roof silver|aluminum coat|"
                r"repoint brick|masonry repair",
                str(r.get("description") or ""),
                re.I,
            )
        ]
        # Demolition never stacks with pent unless demo was separately named on the job
        # (demo rows only appear when demo words fire — leave them; do not invent).
    if has_pent_masonry:
        out = [
            r
            for r in out
            if not re.search(
                r"repoint brick|masonry repair|cut\s*/\s*patch masonry",
                str(r.get("description") or ""),
                re.I,
            )
        ]
    if has_relocate_ds:
        out = [
            r
            for r in out
            if not re.search(
                r"clear downspouts",
                str(r.get("description") or ""),
                re.I,
            )
        ]
    return out


def _ensure_engine_made(job: str, items: list, rc: Optional[dict]) -> list:
    out = pe._strip_retired_quote_rows(job, list(items or []))
    fresh = pe.dump_fee_items(job, rc) or []
    if fresh:
        out = [
            row for row in out
            if not pe._is_flat_demo_row(row) and not pe._is_haul_and_dump_row(row)
        ]
        if any(pe._is_dumpster_row(row) for row in fresh):
            out = [row for row in out if not pe._is_dumpster_row(row)]
        elif any(pe._is_dumpster_row(row) for row in out):
            fresh = [
                row for row in fresh
                if not pe._is_dumpster_row(row) and not pe._is_haul_and_dump_row(row)
            ]
        have = " ".join(str(row.get("description") or "").lower() for row in out)
        for row in fresh:
            name = str(row.get("description") or "").lower()
            if name and name not in have:
                out.append(row)
                have = f"{have} {name}"
    out = pe._ensure_locked_trade_lines(job, out, rc)
    hang_rows, _notes = hang_and_set_rows(job, rc)
    if hang_rows:
        out = [r for r in out if not pe._is_hang_and_set_row(r) and not pe._is_per_box_cabinet_row(r)]
        extra_only = [r for r in hang_rows if "extra boxes" in str(r.get("description") or "").lower()]
        pkg = [r for r in hang_rows if "extra boxes" not in str(r.get("description") or "").lower()]
        out.extend(pkg)
        out.extend(extra_only)
    return out


@pe.typed_job
def build_board(job: str, rc: Optional[dict]) -> list:
    """One path: job text → structured asks → table rows. No golden short-circuit."""
    clean = pe.job_for_model(job or "")
    if not rc:
        return []
    if pe._should_apply_paint_punch(clean, rc) and pe._paint_punch_is_standalone(clean):
        priced = pe._paint_punch_items(clean, rc)
        return priced or []
    scoped = pe._profile_scope_hold(clean, rc)
    if scoped:
        return scoped
    items = pe.apply_package_rules(clean, [], rc) or []
    items = _ensure_engine_made(clean, items, rc)
    items = _apply_new_named_lines(clean, items, rc)
    items = _drop_never_stack(items)
    # Two paint card lines on mixed jobs (replace blended Paint lump).
    if (
        pe._job_says_paint(clean)
        and not pe._is_paint_touch_job(clean)
        and not pe._is_paint_punch_job(clean)
    ):
        has_takeoff = any(
            re.search(
                r"paint\s*&\s*supplies|paint trim|paint doors|paint base",
                str((r or {}).get("description") or ""),
                re.I,
            )
            for r in items
        )
        painted = _paint_two_lines(clean, rc)
        if painted and not has_takeoff:
            items = [r for r in items if not pe._is_surface_paint_row(r)]
            wall_sf, ceiling_sf = pe._room_paint_areas(clean)
            cap = None
            try:
                import job_reader as _jr
                cap = _jr.paint_area_cap_note(clean, wall_sf or 0.0, ceiling_sf or 0.0)
            except Exception:
                cap = None
            if not cap:
                items.extend(painted)
    items = _paint_extras(clean, items, rc)
    items = pe._pin_formula_card_prices(items, rc) or items
    items = pe._apply_customer_notes_only(items)
    items = rt.apply_min_qty(items, _pid(rc))
    # Keep engine-made rows the pin would drop.
    return pe._strip_retired_quote_rows(clean, items)



def _board_has_patch_or_rock(items: Optional[list]) -> bool:
    return any(
        re.search(r"patch|sheetrock|drywall", str((r or {}).get("description") or ""), re.I)
        for r in (items or [])
    )


def _panel_named_not_priced(job: str, items: Optional[list]) -> bool:
    """The job names a 200A panel and no board line is the panel (same regexes as the pin)."""
    for sid, want, refuse, present, *_rest in pe._MENTIONED_EACH_PINS:
        if sid == "panel_200a":
            return pe._job_mentions(job, want, refuse) and not pe._items_have(items or [], present)
    return False


def extra_sheet_notes(job: str, items: Optional[list], rc: Optional[dict]) -> list[str]:
    notes: list[str] = []
    clean = pe.job_for_model(job or "")
    if _job_asks_pent_roof(clean) and _parse_pent_lf(clean) is None:
        if PENT_ROOF_NEEDS_LENGTH_NOTE not in notes:
            notes.append(PENT_ROOF_NEEDS_LENGTH_NOTE)
    # Paint walls/ceiling asked but no room size — note only (no qty-1 invent).
    if pe._job_asks_paint_walls_or_ceiling(clean):
        wall_sf, ceiling_sf = pe._room_paint_areas(clean)
        # Ed's locked paint-area rule: a painted deck / patio / garage floor is its own floor surface (its HOLD names the
        # sf), so a job that paints only that surface does not ask for a room size.
        if not wall_sf and not ceiling_sf and not pe._paint_mat.painted_floor_surfaces(clean):
            if PAINT_WALLS_CEILING_NEEDS_SIZE_NOTE not in notes:
                notes.append(PAINT_WALLS_CEILING_NEEDS_SIZE_NOTE)
    # Rule 6: a sized space with no work word that no paint ask covers is left out of the paint area, with a note.
    for note in pe._paint_mat.not_counted_as_paint_notes(clean):
        if note not in notes:
            notes.append(note)
    if pe._should_apply_paint_punch(clean, rc) and not pe._paint_punch_items(clean, rc):
        notes.append(PUNCH_ONLY_NOTE)
    # Backsplash asked but no L×H / sf given — no 1 sf invented, note instead.
    if pe._job_asks_backsplash_tile(clean) and not pe._backsplash_tile_sf(clean):
        if BACKSPLASH_NEEDS_SIZE_NOTE not in notes:
            notes.append(BACKSPLASH_NEEDS_SIZE_NOTE)
    for note in pe.gutter_sheet_notes(clean):
        if note not in notes:
            notes.append(note)
    # Stated patch area, no patch or rock line: say so; do not price paint for it.
    patch_sf = stated_patch_sf(clean)
    if patch_sf and not _board_has_patch_or_rock(items):
        notes.append(PATCH_AREA_NEEDS_LINE_NOTE.format(sf=f"{patch_sf:g}"))
    if _panel_named_not_priced(clean, items):
        notes.append(PANEL_NOT_PRICED_NOTE)
    import scope_flags as _sf_oc
    if _sf_oc.bare_open_and_close(job or ""):
        notes.append(OPEN_CLOSE_NEEDS_SCOPE_NOTE)
    knobs_n = stated_knob_count(clean)
    #the card has the $N knob line now, so "no per-knob card yet" is only true
    # on a card without it. The desk banner can read an older board, so never claim a missing card.
    if knobs_n and not pe._card_find(rc, "install door knob/lever") and not any(
        re.search(r"door install|door slab|prehung|pre-hung|knob", str((r or {}).get("description") or ""), re.I)
        for r in (items or [])
    ):
        notes.append(KNOBS_NEED_LINE_NOTE.format(n=knobs_n))
    fixtures_n = stated_light_fixture_count(clean)
    if fixtures_n and not pe._card_find(rc, "install ceiling light fixture") and not any(
        re.search(r"finish electric|light fixture|light bar|bathroom light", str((r or {}).get("description") or ""), re.I)
        for r in (items or [])
    ):
        notes.append(LIGHT_FIXTURES_NEED_LINE_NOTE.format(n=fixtures_n))
    if any(pe._is_hang_and_set_row(r) for r in (items or [])):
        notes.append(HANG_FILLERS_NOTE)
        _needle, source, _boxes = _hang_tier(clean)
        if source == "living_sf":
            notes.append(HANG_ASSUMED_NOTE)
    if any("gas line" in str(r.get("description") or "").lower() for r in (items or [])):
        notes.append(GAS_PERMIT_NOTE)
    try:
        import job_reader as _jr
        if (
            _jr.count_is_vague(clean) or pe._bath_fan_count_is_vague(clean)
        ) and COUNT_NEEDED_NOTE not in notes:
            notes.append(COUNT_NEEDED_NOTE)
    except Exception:
        pass
    try:
        import job_reader as _jr
        read = _jr.lookup_job(clean)
        if read:
            for note in read.notes:
                if note and note not in notes:
                    notes.append(note)
            wall_sf, ceiling_sf = pe._room_paint_areas(read.text_for_engine or clean)
        else:
            wall_sf, ceiling_sf = pe._room_paint_areas(clean)
        cap = _jr.paint_area_cap_note(clean, wall_sf or 0.0, ceiling_sf or 0.0)
        if cap and cap not in notes:
            notes.append(cap)
    except Exception:
        pass
    return notes


def qwen_review_flags(job: str, items: list, rc: Optional[dict]) -> list[str]:
    """Python stand-in for (b) board review. Qwen may add flags later; never prices."""
    flags: list[str] = []
    if not items and not pe._should_apply_paint_punch(job, rc) and not pe._hold_sheet_notes(job, rc):
        flags.append("Board is empty — named tasks may be missing from the job text.")
    return flags
