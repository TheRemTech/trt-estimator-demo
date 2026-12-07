"""Paint materials constants + gallon math. Shared by labor quotes and shop takeoff.

Finish paint: SuperPaint / Promar from SW.csv (charge account) when present.
Primer: Kilz PVA (Home Depot) only — never SW primers.
Labor rates stay on the rate card.
"""

from __future__ import annotations

import csv
import math
import re
from job_counts import doors_for_install_or_paint, strip_size_pairs
from dataclasses import dataclass
from pathlib import Path

# Coverage / kit — edit here when paint prices change.
WALL_CEIL_SF_PER_GAL = 375
TRIM_LF_PER_GAL = 450
DOOR_GAL_PER_SIDE = 0.25  # one door face
PAINT_USD_PER_GAL = 25  # fallback if SW.csv has no SuperPaint/Promar
KIT_USD = 30  # tape, plastic, caulk, paper, sundries
# the small kit when trim is the only paint. "$N small kit is approved", then "Raise it" to cover its parts
# (the owner's assistant's picks): Wooster 2 in sash brush $N + 3M 220-grit 6-pack $N + HDX rags $N + one FrogTape roll
# $N (a third of the $N 3-pack) = $N.
KIT_SMALL_USD = 15.0
SMALL_KIT_SKUS = ("paint-brush-wooster-2in-angle-sash-206848396", "sandpaper-3m-220-6pk-313353716", "rags-hdx-cotton-6ct",
                  "tape-frogtape-3pk-319527215")
MATERIALS_MARKUP = 1.15

# Kilz PVA drywall primer — Home Depot only. 1 gal PX01001 listed $N
# (HD internet 202837010, store SKU 632470, 2026-09). Not SW primer.
PRIMER_PRODUCT = "Kilz PVA"
PRIMER_SOURCE = "Home Depot"
PRIMER_USD_PER_GAL = 15.98
# (2:16 PM ET): "Primer: 400 sf per gallon plus 10%, buy a 5-gallon pail when cheaper."
PRIMER_SF_PER_GAL = 400
PRIMER_WASTE = 1.10
PRIMER_USD_PER_5GAL = 25.0  # KILZ PVA 5 gal in sku_book (paint-kilz-pva-primer-5gal)


def primer_gallons(area_sf: float) -> int:
    """Whole gallons of PVA for one coat: the area plus 10%, at 400 sf a gallon."""
    area = float(area_sf or 0)
    return math.ceil(round(area * PRIMER_WASTE / PRIMER_SF_PER_GAL, 6)) if area > 0 else 0


def primer_cost(gallons: float) -> float:
    """The cheapest 1 gal / 5 gal mix that covers the gallons (2,320 sf: 1 pail + 2 gal, $N, not 7 x 1 gal)."""
    need = int(math.ceil(float(gallons or 0)))
    if need <= 0:
        return 0.0
    return round(min(n * PRIMER_USD_PER_5GAL + max(0, need - 5 * n) * PRIMER_USD_PER_GAL for n in range(0, need // 5 + 2)), 2)
PRIMER_HD_INTERNET = "202837010"
PRIMER_HD_MODEL = "PX01001"

WALL_PRODUCT = "SuperPaint (SW)"
CEIL_PRODUCT = "Promar ceiling (SW)"
TRIM_PRODUCT = "SuperPaint gloss (SW)"
PRIMER_LABEL = "Kilz PVA (HD)"

_PVA_RE = re.compile(
    r"\bprime\b|new drywall|bare (?:rock|drywall|sheetrock)|"
    r"hang (?:and finish )?(?:drywall|sheetrock)|new (?:rock|sheetrock)",
    re.I,
)

HALL_LF_DEFAULT = 20.0
STAIR_WALL_LF_DEFAULT = 12.0
CASING_LF_PER_DOOR = 34.0
CASING_LF_PER_WINDOW = 21.0
DOOR_OPENING_SF = 20.0  # kept for callers; openings are not deducted
WINDOW_OPENING_SF = 15.0
HEIGHT_FT = 8.0
STAIR_HEIGHT_FT = 12.0
# (ET review of the door-count fix): "Paint 2 hall doors." paints doors; "hall" naming the doors is not a
# hall to paint (no default hall wall).
_HALL_NAMED = r"\bhalls?\b(?!\s+doors?\b)"
MIN_ROOM_FT = 3.0  # 3x10 hallway; skip 2x4 lumber
_ROOM_WORD = (
    r"hallway|stairwells?|stair\s*walls?|stairways?|stairs?|"
    r"halls?\b|kitchens?|bathrooms?|baths?\b|bedrooms?|"
    r"living|dining|family|offices?|dens?\b|sunrooms?|foyers?|rooms?"
)
_ITEM_SIZE_NEAR = (
    r"counter(?:[\s-]?tops?)?|\btops?\b|backsplash|backslash|oven|sink|"
    r"cabinet|hood|cooktop|cook\s*top|faucet|disposal|vanity|"
    r"prehung|colonist|cutouts?|door\s+slabs?|\bjambs?\b"
)


def _job_count(job: str, pattern: str) -> int:
    match = re.search(pattern, (job or "").lower())
    if not match:
        return 0
    for group in match.groups():
        if group:
            return int(group)
    return 0


def parse_paint_doors(job: str) -> tuple[int, int]:
    """(count, sides). sides is 1 (one side) or 2 (both).

 Stated N wins. Else room formula (2/bed + 2/full bath + 3 common) when doors/trim asked.
 """
    text = strip_size_pairs(job or "").lower()
    explicit = (
        _job_count(text, r"\b(\d+)\s+doors")
        or _job_count(text, r"\b(\d+)\s+interior doors")
        or _job_count(text, r"\b(\d+)\s+door slabs")
    )
    n = explicit or doors_for_install_or_paint(job)
    one = bool(re.search(r"\b(?:one|1)\s+sides?\b", text))
    both = bool(re.search(r"\bboth\s+sides?\b", text))
    sides = 1 if one and not both else 2
    return n, sides


def _is_lumber_dim(width: float, length: float) -> bool:
    a, b = sorted((width, length))
    return a <= 2.5 and b <= 6.5


def parse_rooms_ft(job: str) -> list[tuple[float, float]]:
    """W×L paint rooms. Room word or foot marks required; 2x4 lumber does not count."""
    return [(width, length) for width, length, _kind in parse_paint_room_rects(job)]


_PAINTS_A_SURFACE = re.compile(r"(?i)\b(?:re-?)?paint(?:ing|ed)?\b[^.;\n]*\b(?:c(?:ei|ie)lings?|walls?)\b[^.;\n]*$")


def _size_of_a_painted_surface(text: str, start: int) -> bool:
    """"Paint the ceiling, 12x12" billed $N. A W x L with no room word and no foot mark is the
 room's size when its own sentence paints the ceiling or the walls before it ("Paint the ceiling, 12x12", "Patch the
 ceiling 4 sf and paint the ceiling, 12x12."). Sizes next to a counter, cabinet or other item are still left out by
 the caller."""
    clause = re.split(r"[.;\n]", text[:start])[-1]
    return bool(_PAINTS_A_SURFACE.search(clause))


def parse_paint_room_rects(job: str) -> list[tuple[float, float, str]]:
    """(width, length, kind). Room dims come from a room word or foot marks.

 Unmarked WxH next to a counter, backsplash, cabinet, oven, or sink is inches,
 not a paint room. Mixed feet-inches (10'6\" x 12') count as feet.
 """
    from room_size import parse_room_ft

    text = (job or "").lower()
    # Keep (pos, width, length, kind) so identical dimensions in distinct rooms are preserved
    # while overlapping matches on the same text span are never double-counted.
    found: list[tuple[int, float, float, str]] = []
    covered: list[tuple[int, int]] = []

    def _overlaps(start: int, end: int) -> bool:
        return any(a < end and start < b for a, b in covered)

    def _add(width: float, length: float, kind: str, start: int, end: int) -> None:
        if min(width, length) < MIN_ROOM_FT or _is_lumber_dim(width, length):
            return
        if _overlaps(start, end):
            return
        kind = kind or ""
        covered.append((start, end))
        # g03 follow-up (2026-12-05): the same room said twice ("Paint the 12x12 bedroom walls. Install a fan in
        # the 12x12 bedroom.") is one room; distinct rooms of the same size ("kitchen 12x12 and bedroom 12x12") stay two.
        # Rooms named in the same sentence ("master bedroom 12x12 and guest bedroom 12x12") stay two.
        k_norm = re.sub(r"s$", "", kind.lower())
        if any(w == width and ln == length and (re.sub(r"s$", "", k.lower()) == k_norm or not k or not kind)
               and re.search(r"[.;!?\n]", text[min(p0, start):max(p0, start)])
               for p0, w, ln, k in found):
            return
        found.append((start, width, length, kind))

    def _is_inch_span(span: str) -> bool:
        # Pure inch WxH. Feet-inches like 10'6" still have a foot mark.
        if re.search(r"['’′]|\b(?:ft|feet|foot)\b", span, re.I):
            return False
        return bool(re.search(r'["”]|\bin(?:ch(?:es)?)?\b', span))

    def _is_insulation_size(start: int, end: int) -> bool:
        """The W x H is a batt size: an insulation word just before it, or an R-value just after it.

 The engine text has no line breaks, so this reads the words next to the size, not the clause.
 "Insulate the 12' x 14' bedroom": a room word right after the size keeps it a room.
 """
        if re.match(r"\s*(?:ft|feet|foot)?\s*(?:" + _ROOM_WORD + r")", text[end:end + 24], re.I):
            return False
        before = text[max(0, start - 40):start]
        after = text[end:end + 16]
        named_before = re.search(r"(?:\binsulat\w*|\bbatts?)\b[^\d.;\n]*$", before, re.I)
        return bool(named_before or re.match(r"\s*(?:of\s+)?r-?\s?\d{1,2}\b", after, re.I))

    def _is_opening_size(start: int, end: int) -> bool:
        """Unmarked WxH immediately naming a door or window ('30x80 door', '36x60 window') is an opening size, not a room."""
        after = text[end:end + 40]
        if re.match(
            r"\s*(?:(?:interior|exterior|entry|front|back|closet|bedroom|bathroom|bath|hall|bifold|pocket|"
            r"sliding|french|hollow[\s-]?core|solid[\s-]?core|steel|fiberglass|wood|vinyl|double[\s-]?hung|"
            r"casement|egress|basement|new|old|existing|pre[\s-]?hung)\s+){0,3}(?:doors?|windows?)\b",
            after,
            re.I,
        ):
            return True
        before = text[max(0, start - 24):start]
        return bool(re.search(r"\b(?:door|window)\s*(?:size\s*)?[:\-]?\s*$", before, re.I))

    def _nearest(start: int, end: int, pat: str):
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

    # Parse every mixed feet-and-inches room (e.g. 10'6" x 12', 11'6" x 14', 12' x 10'6").
    _inch_unit = r'(?:["”″]|in(?:ch(?:es)?)?)'
    _mixed_re = re.compile(
        rf"(?P<lf>\d+(?:\.\d+)?)\s*['’′]\s*(?P<li_>\d+(?:\.\d+)?)\s*{_inch_unit}\s*(?:[x×]|by)\s*"
        rf"(?P<rf>\d+(?:\.\d+)?)(?:\s*['’′]\s*(?P<ri>\d+(?:\.\d+)?)\s*{_inch_unit}|\s*(?:['’′]|ft|feet|foot))?"
        rf"(?!\s*{_inch_unit})"
        rf"|(?P<lf2>\d+(?:\.\d+)?)\s*(?:['’′]|ft|feet|foot)?\s*(?:[x×]|by)\s*"
        rf"(?P<rf2>\d+(?:\.\d+)?)\s*['’′]\s*(?P<ri2>\d+(?:\.\d+)?)\s*{_inch_unit}",
        re.I,
    )
    for m in _mixed_re.finditer(text):
        if _is_insulation_size(m.start(), m.end()):
            continue
        if m.group("lf") is not None:
            w = round(float(m.group("lf")) + float(m.group("li_")) / 12.0, 2)
            l = round(float(m.group("rf")) + (float(m.group("ri")) / 12.0 if m.group("ri") else 0.0), 2)
        else:
            w = round(float(m.group("lf2")), 2)
            l = round(float(m.group("rf2")) + float(m.group("ri2")) / 12.0, 2)
        room, _rdist = _nearest(m.start(), m.end(), _ROOM_WORD)
        kind = (room.group(0) if room else "").strip()
        _add(w, l, kind, m.start(), m.end())

    for match in re.finditer(
        r"(\d+(?:\.\d+)?)\s*(['’′]|ft|feet|foot)?\s*(?:[x×]|by)\s*"
        r"(\d+(?:\.\d+)?)\s*(['’′]|ft|feet|foot)?"
        r"(?:\s*(?:ft|feet|foot))?",
        text,
        re.I,
    ):
        if _overlaps(match.start(), match.end()):
            continue
        span = match.group(0)
        if _is_inch_span(span):
            continue
        if _is_insulation_size(match.start(), match.end()):
            continue  # "Insulate walls 120' x 8' R-13" is the batt size, not a room to paint
        # Skip spans already covered via mixed feet-inches parse.
        if re.search(r"['’′]\s*\d", span):
            continue
        has_ft = bool(
            match.group(2)
            or match.group(4)
            or re.search(r"\b(?:ft|feet|foot)\b", span)
        )
        if not has_ft and _is_opening_size(match.start(), match.end()):
            continue
        room, rdist = _nearest(match.start(), match.end(), _ROOM_WORD)
        item, idist = _nearest(match.start(), match.end(), _ITEM_SIZE_NEAR)
        if item and (room is None or idist < rdist) and not has_ft:
            continue
        if room is None and not has_ft and not _size_of_a_painted_surface(text, match.start()):
            continue
        kind = (room.group(0) if room else "").strip()
        _add(float(match.group(1)), float(match.group(3)), kind, match.start(), match.end())

    # Fallback to shared parser for pure-inch rooms (e.g. 135" x 126") not already matched above.
    shared = parse_room_ft(text, min_ft=MIN_ROOM_FT)
    if shared and not any((round(w, 2), round(ln, 2)) == shared for _pos, w, ln, _k in found):
        dim_m = next(
            (
                m for m in re.finditer(
                    r"\d+(?:\.\d+)?\s*(?:['’′]|ft|feet|foot|[\"”″]|in(?:ch(?:es)?)?)?\s*(?:[x×]|by)\s*"
                    r"\d+(?:\.\d+)?\s*(?:['’′]|ft|feet|foot|[\"”″]|in(?:ch(?:es)?)?)?",
                    text,
                    re.I,
                )
                if not _overlaps(m.start(), m.end())
            ),
            None,
        )
        if dim_m and _is_insulation_size(dim_m.start(), dim_m.end()):
            dim_m = None
        if dim_m:
            room, rdist = _nearest(dim_m.start(), dim_m.end(), _ROOM_WORD)
            item, idist = _nearest(dim_m.start(), dim_m.end(), _ITEM_SIZE_NEAR)
            has_ft = bool(re.search(r"['’′]|\b(?:ft|feet|foot)\b", dim_m.group(0), re.I))
            if not has_ft and _is_opening_size(dim_m.start(), dim_m.end()):
                dim_m = None
            elif not (item and (room is None or idist < rdist) and not has_ft):
                if room is not None or has_ft:
                    kind = (room.group(0) if room else "").strip()
                    _add(shared[0], shared[1], kind, dim_m.start(), dim_m.end())
    # Area-only room size: "132 sq ft kitchen" / "150 square feet bedroom".
    # Strip patch and skim-coat areas first so "Patch bedroom ceiling 120 sf" never invents a room.
    area_text = _without_patch_sf(job).lower()
    _AREA = r"(?:sf|sq\.?\s*ft|square\s+feet|square\s+foot)"
    had_room_dims = bool(found)
    area_covered: list[tuple[int, int]] = []

    def _add_area(width: float, length: float, kind: str, start: int, end: int) -> None:
        if any(a < end and start < b for a, b in area_covered):
            return
        area_covered.append((start, end))
        found.append((len(text) + start, width, length, kind or ""))

    def _not_a_room_area(match) -> bool:
        """ P8: the tail of 1,400, a living area, or a patch area is not a room size."""
        start = match.start()
        if start >= 2 and re.match(r"\d,", area_text[start - 2:start]):
            return True
        tail = area_text[match.end(): match.end() + 40]
        return bool(re.match(r"\s*(?:living\b(?!\s+room)|(?:of\s+)?(?:[\w/.-]+\s+){0,4}?patch)", tail, re.I))

    for match in re.finditer(
        rf"(\d+(?:\.\d+)?)\s*{_AREA}\s+({_ROOM_WORD})",
        area_text,
        re.I,
    ):
        if _not_a_room_area(match):
            continue
        area = float(match.group(1))
        if 40 <= area <= 800:
            side = area ** 0.5
            _add_area(side, side, (match.group(2) or "").strip(), match.start(), match.end())
    for match in re.finditer(
        rf"({_ROOM_WORD})\s+(\d+(?:\.\d+)?)\s*{_AREA}",
        area_text,
        re.I,
    ):
        area = float(match.group(2))
        if 40 <= area <= 800:
            side = area ** 0.5
            _add_area(side, side, (match.group(1) or "").strip(), match.start(), match.end())
    # "150 square feet" with a nearby room word (comma/clause between). Not when a real room
    # size is stated, and never a living or patch area ( P8).
    for match in re.finditer(rf"(\d+(?:\.\d+)?)\s*{_AREA}\b", area_text, re.I):
        if had_room_dims or _not_a_room_area(match):
            continue
        area = float(match.group(1))
        if not (40 <= area <= 800):
            continue
        window = area_text[max(0, match.start() - 40) : match.end() + 40]
        room = re.search(_ROOM_WORD, window, re.I)
        if room:
            side = area ** 0.5
            _add_area(side, side, room.group(0).strip(), match.start(), match.end())
    found.sort(key=lambda item: item[0])
    return [(w, ln, k) for _pos, w, ln, k in found]


_SF_UNIT = r"(?:sf|sq\.?\s*ft|sq\.?\s*feet|square\s+f(?:ee|oo)t)\b"
_SF_NUMBER = re.compile(rf"(?i)(?<![\d./x×])\d[\d,]*(?:\.\d+)?\s*-?\s*{_SF_UNIT}\.?")
# The work words an sf can belong to. "paint-ready", "peeling paint" and "where the paint is" are not painting.
_SF_WORK = re.compile(
    r"(?i)(?P<patch>\b(?:re-?)?patch(?:es|ed|ing)?\b)|(?P<skim>\bskim(?:[\s-]?coat(?:s|ed|ing)?)?\b)|"
    r"(?P<paint>(?<!\bpeeling\s)(?<!\bthe\s)(?<!\bold\s)\b(?:re-?)?paint(?:s|ed|ing)?\b(?![\s-]*ready)|\bprim(?:e|ed|ing)\b)")
_PAINT_THEN_PATCH = re.compile(r"(?i)\b(?:paint|prime)(?:ing)?\s*(?:and|&|/|\+|,)\s*(?:and\s+)?$")


_PAINT_SURFACE = r"(?i)\b(?:walls?|ceilings?)\b"


def _split_patch_sf(job: str) -> tuple[str, list[tuple]]:
    """: a patch size is never the paint area, in any wording.

 (evening): the same for a skim coat size. An sf belongs to the nearest patch / skim / paint word before it in its sentence ("Patch the walls 9 sf and paint the walls"),
 or to the patch right after it ("9 sf wall patch"). "Patch and paint walls 400 sf", "Paint and patch walls 400 sf" (one
 object) and "400 sf walls, 2 coats" are paint.
 """
    text = re.sub(r"(?i)\bsq\.\s*(?=f(?:t|eet)\b)", "sq ", job or "")
    out: list[str] = []
    patches: list[tuple] = []

    def _patch(match: re.Match, gap: str, after: str) -> str:
        patches.append((float(re.match(r"[\d,]*(?:\.\d+)?", match.group(0)).group(0).replace(",", "")), gap, after))
        return " "

    for part in re.split(r"([;\n]|\.(?!\d))", text):
        works = list(_SF_WORK.finditer(part))
        if not any(w.lastgroup in ("patch", "skim") for w in works):
            out.append(part)
            continue

        def _keep(match: re.Match) -> str:
            after = part[match.end():]
            if re.match(r"(?i)\s*(?:of\s+)?(?:living|house|home|total\s+living|floor\s*(?:area|space)|footprint)\b", after):
                return match.group(0)  # "1,400 sf living" is the house
            if re.match(r"(?i)\s*(?:of\s+)?skim(?:[\s-]?coat)?\b", after):
                return " "  # "300 sf of skim coat" sizes the skim
            if re.match(r"(?i)\s*(?:of\s+)?(?:new\s+)?(?:\d/\d\s*(?:inch|in\.?|\")?\s+)?(?:(?:drywall|sheetrock|plaster|walls?|ceilings?)\s+){0,2}patch(?:es|ing)?\b", after):
                return _patch(match, "", after)
            before = [w for w in works if w.end() <= match.start()]
            if not before or before[-1].lastgroup == "paint":
                return match.group(0)
            skim = before[-1].lastgroup == "skim"  # a skim size is not the paint area either
            if _PAINT_THEN_PATCH.search(part[:before[-1].start()]):
                return match.group(0)  # "Paint and patch walls 400 sf"
            if re.match(r"(?i)\s*(?:of\s+)?(?:(?:the\s+)?(?:walls?|ceilings?)\s*)?,?\s*\d\s+(?:finish\s+)?coats?\b", after):
                return match.group(0)
            # "Patch holes, walls 400 sf": a patch with no surface of its own, then a listed surface. "Patch the walls, 9 sf,"
            # is still the patch.
            since = part[before[-1].end():match.start()]
            own, comma, _rest = since.partition(",")
            item = since.rsplit(",", 1)[-1] + " " + re.split(r",|\band\b", after, maxsplit=1)[0]
            if comma and re.search(_PAINT_SURFACE, item) and not re.search(_PAINT_SURFACE, own):
                return match.group(0)
            return " " if skim else _patch(match, since, after)

        out.append(_SF_NUMBER.sub(_keep, part))
    return "".join(out), patches


def _without_patch_sf(job: str) -> str:
    return _split_patch_sf(job)[0]


def patch_sf_values(job: str) -> list[tuple]:
    """(sf, the words from "patch" to it, the words after it) for each sf that sizes a patch, in order."""
    return _split_patch_sf(job)[1]


_EXPLICIT_SF_NUM = r"(?<![\d,])((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)"


def parse_explicit_paint_sf(job: str) -> tuple[float, float]:
    """Wall sf, ceiling sf when Ed writes '10000 sf walls' / '30 sf ceilings'.

 Also accepts area-only next to a ceiling/walls-only ask:
 'repaint just the ceiling, 95 sf office' → ceiling 95.
 """
    text = _without_patch_sf(job)
    wall = 0.0
    ceil = 0.0
    for match in re.finditer(
        # "400 sf walls", "1,200 sf walls", and "400 sf of new drywall walls" ( P7).
        rf"{_EXPLICIT_SF_NUM}\s*(?:sf|sq\.?\s*ft|sq\.?\s*f(?:ee|oo)t|square\s+f(?:ee|oo)t)\b\.?\s+(?:of\s+)?(?:(?:new|bare|existing|primed)\s+)?"
        r"(?:(?:drywall|sheetrock|wallboard)\s+)?walls?",
        text,
        re.I,
    ):
        wall += float(match.group(1).replace(",", ""))
    for match in re.finditer(
        rf"{_EXPLICIT_SF_NUM}\s*(?:sf|sq\.?\s*ft|sq\.?\s*f(?:ee|oo)t|square\s+f(?:ee|oo)t)\b\.?\s+(?:of\s+)?"
        r"(?:(?:new|bare|existing|primed|stained|textured|popcorn|smooth|flat)\s+)?"
        r"(?:(?:drywall|sheetrock|wallboard|plaster)\s+)?ceil(?:ing)?s?",
        text,
        re.I,
    ):
        ceil += float(match.group(1).replace(",", ""))
    for match in re.finditer(
        rf"walls?\s+{_EXPLICIT_SF_NUM}\s*(?:sf|sq\.?\s*ft|sq\.?\s*f(?:ee|oo)t|square\s+f(?:ee|oo)t)\b\.?",
        text,
        re.I,
    ):
        wall += float(match.group(1).replace(",", ""))
    for match in re.finditer(
        rf"ceil(?:ing)?s?\s+{_EXPLICIT_SF_NUM}\s*(?:sf|sq\.?\s*ft|sq\.?\s*f(?:ee|oo)t|square\s+f(?:ee|oo)t)\b\.?",
        text,
        re.I,
    ):
        ceil += float(match.group(1).replace(",", ""))
    if wall or ceil:
        return wall, ceil
    # Area-only with ceiling-only / walls-only scope (room word optional).
    job_l = text.lower()
    area_m = re.search(
        rf"{_EXPLICIT_SF_NUM}\s*(?:sf|sq\.?\s*ft|sq\.?\s*f(?:ee|oo)t|square\s+feet|square\s+foot)\b",
        text,
        re.I,
    )
    if not area_m:
        return 0.0, 0.0
    area = float(area_m.group(1).replace(",", ""))
    if not (20 <= area <= 800):
        return 0.0, 0.0
    ceil_only = bool(
        re.search(
            r"\b(?:just|only)\s+(?:the\s+)?ceilings?\b|\bceilings?\s+only\b|"
            r"\bno\s+walls?\b|\bwalls?\s+stay\b",
            job_l,
        )
    )
    walls_only = bool(
        re.search(
            r"\b(?:just|only)\s+(?:the\s+)?walls?\b|\bwalls?\s+only\b|"
            r"\bno\s+ceilings?\b|\bceilings?\s+stay\b",
            job_l,
        )
    )
    if ceil_only and not walls_only:
        return 0.0, area
    if walls_only and not ceil_only:
        return area, 0.0
    return 0.0, 0.0


_FT = r"(?:ft\b\.?|feet\b|foot\b|'|’|′)"
# A height in digits or words: "9 ft", "9.5 ft", "nine foot", "ten-foot" (ET review of d5a58be: number words).
_HEIGHT_WORDS = {"seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
                 "fifteen": 15, "sixteen": 16, "eighteen": 18, "twenty": 20}
# "9 1/2 ft" and "9-1/2 ft" are nine and a half (it read as 2 ft). A number that is the
# bottom of a fraction is never a height by itself.
_HNUM = r"(?:(?<![\d/.])\d{1,2}(?:\.\d+)?(?:\s*-?\s*1/2)?(?![\d/])|" + "|".join(_HEIGHT_WORDS) + r")"
_HEIGHT_ROOM = (r"(?:(?:master\s+|guest\s+|kids?'?\s+)?bed\s*rooms?|bath\s*rooms?|kitchens?|living\s+rooms?|dining\s+rooms?|family\s+rooms?|"
                r"great\s+rooms?|offices?|dens?|laundry(?:\s+rooms?)?|foyers?|basements?|hall(?:way)?s?|stair\s?wells?|rooms?)")
_STATED_HEIGHT = re.compile(
    rf"(?i)\b({_HNUM})\s*(?:-\s*)?{_FT}\s*(?:-\s*)?(?:(?:high|tall)\s+)?c(?:ei|ie)lings?\b"                  # 9 ft / 9' / 9-foot ceilings
    rf"|\bc(?:ei|ie)lings?\s+(?:height|ht\.?)\s*(?:is|are|of|:|=|at)?\s*(?:about\s+)?({_HNUM})\s*(?:-\s*)?{_FT}"  # ceiling height 9 ft
    rf"|\bc(?:ei|ie)lings?\s+(?:is|are|at)\s+(?:about\s+)?({_HNUM})\s*(?:-\s*)?{_FT}"                        # ceilings are 9 ft
    rf"|\b({_HNUM})\s*(?:-\s*)?{_FT}\s*(?:-\s*)?(?:high|tall)\s+(?:walls?|rooms?)\b"                          # 10 ft high walls
    rf"|\bc(?:ei|ie)lings?\s+({_HNUM})\s*(?:-\s*)?(?:ft\b\.?|feet\b|foot\b)"                                  # ceilings 10 ft
    rf"|\b({_HNUM})\s*(?:ft\b\.?|feet\b|foot\b)\s*height\b"                                                  # 10 ft height
    # "'12 ft living room walls' (height before the room) gets the 12 ft factor for that room."
    # Never the second number of a room size ("10' x 12' kitchen" is a 10 x 12 kitchen, not a 12 ft one).
    rf"|(?<![x×]\s)(?<![x×])(?<!by\s)\b({_HNUM})\s*(?:-\s*)?{_FT}\s*(?:-\s*)?(?:(?:high|tall)\s+)?(?={_HEIGHT_ROOM}\b)")


def _height_value(text: str) -> float:
    word = str(text or "").strip().lower()
    if word in _HEIGHT_WORDS:
        return float(_HEIGHT_WORDS[word])
    half = re.fullmatch(r"(\d{1,2})\s*-?\s*1/2", word)
    return float(half.group(1)) + 0.5 if half else float(word)


def stated_ceiling_height_ft(job: str) -> Optional[float]:
    """The ceiling height the text states, in feet; None when it states none. With several, the highest.

 the height drives the paint labor factor (paint_height). The forms are the ones he named
 for the 8:03 AM ruling: 9 ft ceilings, 9' ceilings, ceiling height 9 ft, 9-foot ceilings."""
    found = [_height_value(next(g for g in m.groups() if g)) for m in _STATED_HEIGHT.finditer(job or "")]
    found = [h for h in found if 6.0 <= h <= 40.0]
    return max(found) if found else None


SHAPE_VAULTED = re.compile(r"(?i)\b(?:vaulted|cathedral)\b")
# A two-story space: "two-story foyer", "2 story great room", "two-story walls", "the foyer is two-story". A two-story
# house only says how big the house is ("Paint two story house walls... in 12x12 room" is an 8 ft room).
_SPACE_NOUN = (r"(?:foyers?|entry(?:way)?s?|great\s+rooms?|living\s+rooms?|family\s+rooms?|dining\s+rooms?|rooms?|halls?|hallways?|"
               r"stair\s?wells?|stairs?|stairways?|walls?|ceilings?|spaces?|atrium|lobby)")
_TWO = r"(?:(?:two|2)[\s-]*stor(?:y|ey|ies)|double[\s-]height)"
SHAPE_TWO_STORY = re.compile(
    rf"(?i)\b{_TWO}\s+(?:(?!house|home|building|town\s?house|row\s?home|colonial|duplex|addition|property)[\w-]+\s+){{0,2}}?{_SPACE_NOUN}\b"
    rf"|\b{_SPACE_NOUN}\s+(?:is|are|that\s+is|that's)\s+(?:a\s+)?{_TWO}\b"
    # ET edge case: a trailing ", two story" after a room ("great room walls, 14x16, two story.") is that room's shape.
    rf"|(?<=,)\s*{_TWO}\b(?=\s*(?:[.,;]|$))")
_EVERY_ROOM = re.compile(r"(?i)\b(?:both|all|each|every|throughout)\b")
_STAIR_NAMED = r"\bstairs?\b|\bstairwell|\bstair\s+wall"


_SPACE_NAMES = (("bedroom", r"(?:master\s+|guest\s+|kids?'?\s+)?bed\s*rooms?"), ("bathroom", r"bath\s*rooms?|\bbaths?\b"),
                ("kitchen", r"kitchens?"), ("living room", r"living\s+rooms?"), ("dining room", r"dining\s+rooms?"),
                ("family room", r"family\s+rooms?"), ("great room", r"great\s+rooms?"), ("office", r"offices?"),
                ("den", r"\bdens?\b"), ("laundry", r"laundry(?:\s+rooms?)?"), ("foyer", r"foyers?"),
                ("basement", r"basements?"), ("hall", r"hall(?:way)?s?\b"), ("stair", r"stair\s?wells?|stair\s+walls?|stairways?|stairs?"))
_SPACE_NAME_RE = re.compile("|".join(f"(?P<n{i}>{pat})" for i, (_label, pat) in enumerate(_SPACE_NAMES)), re.I)


def _space_names(low: str, lo: int, hi: int) -> list:
    """[(position, end, name)] for the room names written in low[lo:hi]."""
    return [(m.start(), m.end(), _SPACE_NAMES[int(m.lastgroup[1:])][0]) for m in _SPACE_NAME_RE.finditer(low, lo, hi)]


def _name_spaces(low: str, spaces: list, sentence) -> None:
    """Give each space the room name it is written with ("name"), so a height that names a room can find it.

 "the bedroom and living room walls, 12x12 and 14x16": the names in order are the sizes in order. Otherwise a size
 takes the last name written before it, after the size before it; else the name right after it."""
    bounds: dict = {}
    for space in spaces:
        if space["kind"] != "room":
            space["name"] = space["kind"]
            continue
        space["name"] = ""
        if space["span"] is not None:
            bounds.setdefault(sentence(space["span"][0]), []).append(space)
    for group in bounds.values():
        group.sort(key=lambda sp: sp["span"][0])
        lo = max([m.end() for m in re.finditer(r"[.;\n]", low) if m.end() <= group[0]["span"][0]] or [0])
        named = _space_names(low, lo, group[0]["span"][0])
        if len(group) > 1 and len(named) == len(group):
            for space, (_pos, _end, name) in zip(group, named):   # a list of rooms, then the list of their sizes
                space["name"] = name
            continue
        prev = lo
        for space in group:
            before = _space_names(low, prev, space["span"][0])
            after = _space_names(low, space["span"][1], space["span"][1] + 24)
            if before:
                space["name"] = before[-1][2]
            elif after and not re.search(r"[,.;]|\band\b", low[space["span"][1]:after[0][0]]):
                space["name"] = after[0][2]
            prev = space["span"][1]


def _rooms_a_mark_names(low: str, start: int, end: int, lo: int, hi: int, sentence_has_rooms: bool) -> set:
    """The room names a height / shape mark is said about: "... in the living room" right after it, or the rooms named
 in its own sentence when that sentence sizes no room ("The living room has 12 ft ceilings.")."""
    after = re.match(r"\s*(?:high\s+|tall\s+)?(?:c(?:ei|ie)lings?\s+)?(?:in|for|at|on)\s+(?:the\s+)?", low[end:hi])
    if after:
        hit = _SPACE_NAME_RE.match(low, end + after.end())
        if hit:
            return {_SPACE_NAMES[int(hit.lastgroup[1:])][0]}
    if sentence_has_rooms:
        return set()
    return {name for _pos, _end, name in _space_names(low, lo, hi)}


# Ed's locked paint-area rule (ET brief paint-area-sized-spaces-FINAL; cards,,,
#,; chat ):
# 1. A sized space counts toward paint area only if the job says to paint, stain, seal or coat it (walls, ceiling or
# floor). 2. Power wash, clean, repair, replace, build, install or tile on their own never count, and neither does a
# size with no such word. 3. A deck or patio is never walls or ceiling: painted / stained / sealed / coated, only its
# floor (L x W) counts, as its own surface. 4. A garage counts like a room; a named garage floor is the floor only.
# 5. Walls are perimeter x 8 ft unless a height is given. 6. A sized space that is not clearly painted is left out with
# the note "Not counted as paint: <size> <space>." (no HOLD; wash-only and other work get no note). 7. Everything
# else stays as it was (the ceiling rule for a painted room, jobs with no sizes).
PAINT_WORK = re.compile(
    r"(?i)\b(?:re-?)?paint(?:s|ed|ing)?\b(?![\s-]*ready)|(?<!\bwater\s)\bstain(?:s|ed|ing)?\b(?!\s+(?:on|in|from)\b)|"
    r"\bseal(?:s|ed|ing)?\b(?!\s*(?:ant|er))|(?<!\bskim\s)(?<!\bskim-)\bcoat(?:s|ed|ing)?\b|\bprim(?:e|ed|ing)\b|\bprimer\b")
_OTHER_WORK = re.compile(
    r"(?i)\b(?:power|pressure)[\s-]*wash\w*|\bwash\w*|\bclean\w*|\brepair\w*|\breplac\w*|\bbuild\w*|\bbuilt\b|"
    r"\binstall\w*|\btil(?:e|es|ed|ing)\b|\blvp\b|\blvt\b|\bcarpet\w*|\bepoxy\w*|\bdemo\w*|\bremov\w*|\btear\w*|"
    r"\brefinish\w*|\bsand(?:s|ed|ing)?\b|\bfram(?:e|es|ed|ing)\b|\binsulat\w*|\bhang\w*|\bpatch\w*|\bskim\w*|"
    r"\bdrywall\b|\bsheet\s*rock\b|\blay\b|\blaying\b|\bput\b|\bresurfac\w*|\bpour\w*|\bgrind\w*")
_CLAUSE_VERB = (r"(?:paint|repaint|stain|seal|coat|prime|install|lay|put|tile|epoxy|power|pressure|wash|clean|replace|"
                r"repair|build|refinish|carpet|demo|remove|tear|freshen|sand|frame|insulate|hang|patch|skim|redo|fix)")
_CLAUSE_JOIN = re.compile(rf"(?i)(?:,\s*|\s+)(?:and|then|plus)\s+(?={_CLAUSE_VERB}\b)|,\s*(?={_CLAUSE_VERB}\b)")
OUTDOOR_FLOOR = re.compile(r"(?i)^(?:decks?|patios?|porch(?:es)?)$")
_SPACE_NOUN = (r"decks?|patios?|porch(?:es)?|garages?|basements?|attics?|closets?|alcoves?|nooks?|laundry|mudrooms?|"
               r"hallways?|halls?|stairwells?|stairways?|stairs?|kitchens?|bathrooms?|baths?|bedrooms?|living|dining|"
               r"family|offices?|dens?|sunrooms?|foyers?|rooms?|sheds?|lofts?|pantr(?:y|ies)|entry(?:way)?")
_SPACE_NOUN_RE = re.compile(rf"(?i)\b(?:{_SPACE_NOUN})\b")
_SIZE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(['’′]|ft|feet|foot)?\s*(?:[x×]|by)\s*(\d+(?:\.\d+)?)\s*(['’′]|ft|feet|foot)?", re.I)


def _clause_bounds(text: str, pos: int) -> tuple[int, int]:
    """The clause around ``pos``: its sentence ([.;!?] or a line break), cut again where a new task verb starts."""
    stop = r"[.;!?\n|](?!\d)|:\s|\s[-–—]\s"
    left = max([m.end() for m in re.finditer(stop, text[:pos])] + [0])
    right_m = re.search(stop, text[pos:])
    right = pos + right_m.start() if right_m else len(text)
    for m in _CLAUSE_JOIN.finditer(text, left, right):
        if m.end() <= pos:
            left = max(left, m.end())
        elif m.start() >= pos:
            right = min(right, m.start())
            break
    return left, right


def _clauses(text: str) -> list[tuple[int, int]]:
    """Every clause as (start, end): sentences, cut again where a new task verb starts (see _clause_bounds)."""
    cuts = {0, len(text)}
    for m in re.finditer(r"[.;!?\n|](?!\d)|:\s|\s[-–—]\s", text):
        cuts.update((m.start(), m.end()))
    for m in _CLAUSE_JOIN.finditer(text):
        cuts.update((m.start(), m.end()))
    points = sorted(cuts)
    return [(a, b) for a, b in zip(points, points[1:]) if text[a:b].strip(" ,.;:|-–—\n")]


def _own_noun(text: str, start: int, end: int) -> str:
    """The space a W x L names: the word right after it ("20x30 deck"), else the word right before it ("Bathroom 12x5",
 "closet 4x6"), else one describing word after it ("20x30 wood deck"), never across and / plus / with / or."""
    unit = r"\s*(?:['’′]|ft\b|feet\b|foot\b)?\.?\s*"
    after = re.match(unit + r"(" + _SPACE_NOUN + r")\b", text[end:], re.I)
    if after:
        return after.group(1).lower()
    before = re.search(r"(?:^|\W)(" + _SPACE_NOUN + r")\s*(?:\(\s*)?(?:is\s+|at\s+|of\s+|,\s*)?$", text[max(0, start - 24):start], re.I)
    if before:
        return before.group(1).lower()
    skip = re.match(unit + r"(?!(?:and|plus|with|or|then)\b)[a-z-]+\s+(" + _SPACE_NOUN + r")\b", text[end:], re.I)
    return skip.group(1).lower() if skip else ""


def has_paint_ask(job: str) -> bool:
    return bool(PAINT_WORK.search(job or ""))


def _room_name(word: str) -> str:
    """The room name a single space word maps to ("bath" -> "bathroom", "basement"), or "" ("closet", "room", "living")."""
    hit = _SPACE_NAME_RE.fullmatch((word or "").strip())
    return _SPACE_NAMES[int(hit.lastgroup[1:])][0] if hit else ""


def sized_space_status(job: str, spans=(), labels=None) -> list:
    """Ed's locked rule, per sized space: dicts with size ("20x30"), noun ("deck"), width, length, span and status:
 "room" (walls / ceiling as before), "floor" (its L x W floor only: a deck / patio, or a named garage floor), "quiet"
 (other work on it and no paint ask covers it: wash, install, tile...; left out, no note) or "note" (no work word and
 no paint ask covers it; left out with "Not counted as paint: <size> <space>."). ``spans`` are the room spans
 paint_spaces found (``labels`` maps a span to its room-word label); every other W x L that names a space (garage,
 deck, patio, basement...) is read too. Empty when the job has no paint ask."""
    text = job or ""
    if not has_paint_ask(text):
        return []
    labels = labels or {}
    paint_clauses = [(a, b) for a, b in _clauses(text) if PAINT_WORK.search(text[a:b])]
    cands: list = []
    for m in _SIZE_RE.finditer(text):
        span = (m.start(), m.end())
        noun = _own_noun(text, *span)
        hit_sp = next((sp for sp in spans if sp and sp[0] < span[1] and span[0] < sp[1]), None)
        known = hit_sp is not None
        if not known and not noun:
            continue
        w, l = float(m.group(1)), float(m.group(3))
        if min(w, l) < MIN_ROOM_FT or _is_lumber_dim(w, l):
            continue
        cands.append({"size": f"{w:g}x{l:g}", "noun": noun, "width": w, "length": l, "span": span, "known": known,
                      "label": str(labels.get(hit_sp) or "") if known else ""})
    generic = [(a, b) for a, b in paint_clauses
               if not _SPACE_NOUN_RE.search(text[a:b]) and not _SIZE_RE.search(text[a:b])]
    for cand in cands:
        start, end = cand["span"]
        left, right = _clause_bounds(text, start)
        # The words that govern the size come before it ("Stain the 20x30 deck", "Paint the living room walls, 14x16").
        # Other work governs it only inside its own comma phrase: a size after a comma describes the job ("Paint walls and
        # replace switch plates, 12x12 bedroom.").
        lead = text[left:start]
        own_phrase = text[max(left, text.rfind(",", left, start) + 1):start]
        noun = cand["noun"]
        label = cand["label"]
        outdoor = bool(OUTDOOR_FLOOR.match(noun))
        garage = noun.startswith("garage")
        if PAINT_WORK.search(lead):
            cover = text[left:right]
        else:
            # ET review of 814bce68: check paint coverage first. Other work on a space (install LVP, replace the window,
            # hang drywall...) never cancels a paint ask that covers it: "Install LVP in the 12x12 bedroom. Paint the
            # bedroom walls and ceiling." is 384 / 144. A size with no space word of its own ("Tile the bathroom floor
            # 5x8") is the room its room-word label names, when that word is written in the size's own clause.
            other = bool(_OTHER_WORK.search(own_phrase))
            word = noun or (label if label and re.search(rf"(?i)\b{re.escape(label.rstrip('s'))}", text[left:right]) else "")
            named = [text[a:b] for a, b in paint_clauses if word and re.search(rf"(?i)\b{re.escape(word.rstrip('s'))}", text[a:b])]
            if named:
                cover = named[0]
            elif generic and not outdoor and not other:
                cover = text[generic[0][0]:generic[0][1]]
            elif generic and len(generic) == len(paint_clauses) and not outdoor and word and not (garage and re.search(r"(?i)\bgarages?\s+floors?\b", text[left:right])) \
                    and not (_room_name(noun) and _room_name(label) and _room_name(noun) != _room_name(label)):
                # A paint ask that names no space anywhere ("Paint the walls and ceiling.", "... and paint it.",
                # "sheetrock, paint") paints the sized room the other work is in. A paint ask that names a room ("Paint the
                # 11x11 kitchen walls and ceiling. Install LVP in the 12x14 bedroom.") covers only that room, also when the
                # reader adds its own "Paint walls and ceiling, 2 coats." line. Never a deck / patio / porch or a garage
                # floor, never a size that names no space ("Hang drywall 4x8 sheet", "Patch the wall 4x8"), and never a
                # room the room words never found (its label is another room: "11x11 kitchen. Paint walls 900 sf. Install
                # LVP in the 20x20 basement." keeps the basement out of the paint cap allowance).
                cover = text[generic[0][0]:generic[0][1]]
            else:
                cand["status"] = "quiet" if other else "note"
                continue
        floor_only = bool(re.search(r"(?i)\bfloors?\b", cover)) and not re.search(r"(?i)\b(?:walls?|c(?:ei|ie)lings?)\b", cover)
        cand["status"] = "floor" if outdoor or (garage and floor_only) else "room"
    return cands


def not_counted_as_paint_notes(job: str) -> list:
    """Rule 6: "Not counted as paint: <size> <space>." for each sized space with no work word that no paint ask covers."""
    rooms = [sp for sp in paint_spaces(job, paint_ask=False) if sp.get("span")]
    return [f"Not counted as paint: {c['size']} {c['noun'] or 'space'}."
            for c in sized_space_status(job, [sp["span"] for sp in rooms], {sp["span"]: sp.get("label") for sp in rooms})
            if c.get("status") == "note"]


def painted_floor_surfaces(job: str) -> list:
    """Rule 3 / 4: (size, noun, floor sf, the work word) for a painted / stained / sealed / coated deck, patio or named
 garage floor, plus (Ed's coating rates, Dec 1 2026) a stated-sf deck / patio / garage floor. Its own surface: never
 walls or ceiling. An epoxy-only garage floor is not paint (coating_surfaces has it for its card line)."""
    return [(c["size"], c["noun"], c["sf"], c["word"]) for c in coating_surfaces(job)
            if not ("epoxy" in c["words"] and c["words"] <= {"epoxy", "coat"})]


# --- Ed's coating rates (ET chat, Dec 1 2026 12:20 PM ET: "go coating rates"). Rates Ed picked 11:19 AM ET; the
# wording map Ed 11:20 AM ET: "Yes, as recommended: plain coat/seal uses the paint rate, epoxy only when it says epoxy,
# patio stain uses sealer rate". Deck: stain / seal $N/sf, paint $N/sf, $N minimum. Patio: sealer $N/sf, paint
# $N/sf, $N minimum. Garage floor: paint $N/sf, $N minimum; epoxy $N/sf, $N minimum. A wording the map
# does not settle (two finishes, prime, a garage-floor stain, a porch) keeps its HOLD; nothing is guessed.
DECK_STAIN_LINE = "Deck stain or seal, floor only (labor + coating)"
DECK_PAINT_LINE = "Deck paint, floor only (labor + coating)"
PATIO_SEAL_LINE = "Patio sealer, floor only (labor + coating)"
PATIO_PAINT_LINE = "Patio paint or coating, floor only (labor + coating)"
GARAGE_PAINT_LINE = "Garage floor paint (labor + coating)"
GARAGE_EPOXY_LINE = "Garage floor epoxy, 2-part (labor + coating)"
COATING_LINES = (DECK_STAIN_LINE, DECK_PAINT_LINE, PATIO_SEAL_LINE, PATIO_PAINT_LINE, GARAGE_PAINT_LINE, GARAGE_EPOXY_LINE)
TWO_FINISHES = "two finishes named: which one?"
NO_CARD_LINE = "no card line for this surface"
_EPOXY_WORD = re.compile(r"(?i)\bepoxy\w*")
# "2 coats", "two coats", "a second coat", "clear coat": a coat count or a product, not the work word.
_COAT_NOUN = re.compile(r"(?i)\b(?:\d+|one|two|three|four|a|an|second|third|final|top|base|finish|clear|extra|another)\s+coats?\b$")
_BARE_VERBS = re.compile(r"(?i)^[\s,&/]*(?:(?:re-?)?(?:paint|stain|seal|coat|prime|epoxy)\w*[\s,&/]*(?:(?:and|or|then|plus)\b[\s,&/]*)?)+$")
_SF_UNIT = r"(?:sf|sq\.?\s*ft\.?|sqft|square\s+f(?:ee|oo)t)(?![a-z])"
_SF_NUM = r"(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)"
_SF_SKIP = (r"(?:(?:the|a|an|my|our|their|his|her|wood|wooden|concrete|composite|cedar|pt|treated|back|front|rear|side|old|"
            r"existing|attached|detached|one-car|two-car|1-car|2-car|single|double|whole|entire)\s+)*")
_STATED_FWD = re.compile(rf"(?i)(?<![\d.,]){_SF_NUM}\s*{_SF_UNIT}\s+(?:of\s+)?{_SF_SKIP}(decks?|patios?|garage\s+floors?|garages?)\b")
_STATED_REV = re.compile(rf"(?i)\b(decks?|patios?|garage\s+floors?)\s*(?:\(\s*|,\s*|-\s*|:\s*|is\s+|of\s+|at\s+|=\s*)?"
                         rf"(?:about\s+|approx\.?\s+|approximately\s+|around\s+)?{_SF_NUM}\s*{_SF_UNIT}")


def _surface_kind(noun: str) -> str:
    low = (noun or "").lower()
    for kind in ("deck", "patio", "garage", "porch"):
        if low.startswith(kind):
            return kind
    return ""


def _finish_words_in(fragment: str) -> set:
    """The finish words of a stretch of text: paint / stain / seal / coat / prime / epoxy, as their base word."""
    words = set()
    for m in PAINT_WORK.finditer(fragment or ""):
        token = m.group(0).lower()
        if token.startswith("coat") or token.startswith("re-coat") or token.startswith("recoat"):
            if _COAT_NOUN.search(fragment[:m.end()]) and token.rstrip("s") == "coat":
                continue
        base = re.match(r"(?:re-?)?(paint|stain|seal|coat|prim)", token)
        if base:
            words.add("prime" if base.group(1) == "prim" else base.group(1))
    if _EPOXY_WORD.search(fragment or ""):
        words.add("epoxy")
    return words


def _finish_words(text: str, start: int, own_start: int, noun: str, end: int = -1) -> set:
    """The finish words that govern a surface: its clause up to the surface (cut after any other space or size named
 before it), plus a bare verb run the clause split off ("Paint and seal the 12x16 deck."). A finish written after the
 surface in its clause counts too ("Paint the 20x20 garage floor with epoxy paint." is paint and epoxy). When none
 are written there, the first clause that names the same surface with a finish word ("20x30 deck. Stain the deck.")."""
    left, right = _clause_bounds(text, start)
    lead = text[left:own_start]
    cut = max([m.end() for m in _SPACE_NOUN_RE.finditer(lead)] + [m.end() for m in _SIZE_RE.finditer(lead)] + [0])
    words = _finish_words_in(lead[cut:])
    if words and end > start:
        # After the surface: past its own noun ("deck", "garage floor"), up to the next space or size the clause names.
        tail = text[end:right]
        own = re.match(rf"(?i)\s*(?:['’′]|ft\b|feet\b|foot\b)?\.?\s*(?:[a-z-]+\s+)?(?:{_SPACE_NOUN})(?:\s+floors?)?\b", tail)
        tail = tail[own.end():] if own else tail
        stop = [m.start() for m in _SPACE_NOUN_RE.finditer(tail)] + [m.start() for m in _SIZE_RE.finditer(tail)]
        words |= _finish_words_in(tail[:min(stop)] if stop else tail)
    if not cut:
        stop = r"[.;!?\n|](?!\d)|:\s|\s[-–—]\s"
        sent_left = max([m.end() for m in re.finditer(stop, text[:left])] + [0])
        prev = text[sent_left:left]
        if prev.strip() and _BARE_VERBS.match(prev):
            words |= _finish_words_in(prev)
    if words:
        return words
    kind = _surface_kind(noun)
    for a, b in _clauses(text):
        if a <= start < b or not kind:
            continue
        frag = text[a:b]
        if re.search(rf"(?i)\b{kind}", frag):
            found = _finish_words_in(frag)
            if found:
                return found
    return _finish_words_in(text[left:right])


def coating_line(noun: str, words) -> tuple:
    """(card line, "") for a surface and its finish words, else ("", why) and the surface keeps its HOLD."""
    kind = _surface_kind(noun)
    words = set(words or ())
    if kind not in ("deck", "patio", "garage") or not words:
        return "", NO_CARD_LINE
    if "prime" in words:
        return "", NO_CARD_LINE
    if kind == "garage":
        if "epoxy" in words:
            return (GARAGE_EPOXY_LINE, "") if words <= {"epoxy", "coat"} else ("", TWO_FINISHES)
        if "stain" in words:
            return "", NO_CARD_LINE
        return GARAGE_PAINT_LINE, ""
    if "epoxy" in words:
        return "", NO_CARD_LINE
    clear = words & {"stain", "seal"}
    color = words & {"paint", "coat"}
    if clear and color:
        return "", TWO_FINISHES
    if kind == "deck":
        return (DECK_STAIN_LINE if clear else DECK_PAINT_LINE), ""
    return (PATIO_SEAL_LINE if clear else PATIO_PAINT_LINE), ""


def _own_noun_start(text: str, start: int, noun: str) -> int:
    """Where the surface's own words start: its noun when the noun comes before the size ("the deck 20x30"), else the size."""
    if not noun:
        return start
    hit = None
    for m in re.finditer(rf"(?i)\b{re.escape(noun)}\b", text[max(0, start - 24):start]):
        hit = m
    return max(0, start - 24) + hit.start() if hit else start


def coating_surfaces(job: str) -> list:
    """Every deck / patio / garage floor surface the job coats, in text order: dicts with size ("20x30" or "400 sf"),
 noun, sf, word (the first finish verb of its clause, as before), words (every finish word that governs it) and span.
 The W x L ones are the rule 3 / 4 floors (sized_space_status). Ed's coating rates add a stated sf ("a 400 sf garage
 floor", "the deck, 300 sf") and a garage floor the job says to epoxy (not a paint word, so not a paint ask)."""
    text = job or ""
    out: list = []
    rooms = [sp for sp in paint_spaces(text, paint_ask=False) if sp.get("span")]
    for c in sized_space_status(text, [sp["span"] for sp in rooms], {sp["span"]: sp.get("label") for sp in rooms}):
        if c.get("status") != "floor":
            continue
        left, right = _clause_bounds(text, c["span"][0])
        verb = PAINT_WORK.search(text[left:right])
        noun = c["noun"] or "floor"
        out.append({"size": c["size"], "noun": noun, "sf": round(c["width"] * c["length"], 2),
                    "word": verb.group(0).lower() if verb else "paint", "span": c["span"],
                    "words": _finish_words(text, c["span"][0], _own_noun_start(text, c["span"][0], c["noun"]), noun,
                                          c["span"][1])})
    taken = [c["span"] for c in out]

    def free(span) -> bool:
        return not any(a < span[1] and span[0] < b for a, b in taken)

    def add(size: str, noun: str, sf: float, span, own_start: int, need_floor: bool) -> None:
        words = _finish_words(text, span[0], own_start, noun, span[1])
        left, right = _clause_bounds(text, span[0])
        if not words or (need_floor and "epoxy" not in words):
            return
        if any(o["noun"][:4] == noun[:4] and _clause_bounds(text, o["span"][0]) == (left, right) for o in out):
            return  # the clause's W x L already names this surface ("the 12x16 deck, 192 sf")
        verb = PAINT_WORK.search(text[left:right]) or _EPOXY_WORD.search(text[left:right])
        out.append({"size": size, "noun": noun, "sf": round(sf, 2), "word": verb.group(0).lower() if verb else "paint",
                    "span": span, "words": words})
        taken.append(span)

    # A W x L garage the job says to epoxy (epoxy is a floor product): its floor only.
    for m in _SIZE_RE.finditer(text):
        span = (m.start(), m.end())
        noun = _own_noun(text, *span)
        if not noun.startswith("garage") or not free(span):
            continue
        w, l = float(m.group(1)), float(m.group(3))
        if min(w, l) < MIN_ROOM_FT or _is_lumber_dim(w, l):
            continue
        add(f"{w:g}x{l:g}", noun, w * l, span, _own_noun_start(text, span[0], noun), True)
    # A stated sf: "a 400 sf garage floor", "Stain the deck, 300 sf".
    for m in _STATED_FWD.finditer(text):
        span = (m.start(), m.end())
        if not free(span):
            continue
        sf = float(m.group(1).replace(",", ""))
        noun = re.sub(r"\s+", " ", m.group(2).lower())
        if sf <= 0:
            continue
        add(f"{sf:g} sf", noun.split()[0], sf, span, span[0], not noun.startswith(("deck", "patio", "garage floor")))
    for m in _STATED_REV.finditer(text):
        span = (m.start(), m.end())
        if not free(span):
            continue
        sf = float(m.group(2).replace(",", ""))
        if sf <= 0:
            continue
        add(f"{sf:g} sf", m.group(1).lower().split()[0], sf, span, span[0], False)
    out.sort(key=lambda c: c["span"][0])
    return out


def paint_spaces(job: str, *, paint_ask: bool = True) -> list:
    """Every painted space with its own height: the sized rooms (parse_paint_room_rects order), then a named hall and a
 named stair wall with no size. Each is a dict: kind, stair, n, height (for the area), stated (the height the text
 gives this space, or None), vaulted, two_story, wall_sf, ceil_sf.

 10:27 / 10:39 AM ET: each room gets its own height factor, and a room with no stated height prices at
 8 ft. A height, "vaulted" / "cathedral" or "two-story" belongs to
 - the one room it is written with ("the living room walls 14x16 with 12 ft ceilings": no comma between them), else
 - the rooms of its sentence ("Paint the living room walls, 14x16, 12 ft ceilings." / "..., both 12 ft ceilings"), else
 - every room, when its sentence names no room ("Ceilings are 9 ft.").
 A room none of those reach is 8 ft (a stair wall 12 ft, as before)."""
    text = job or ""
    low = text.lower()
    rects = parse_paint_room_rects(text)
    bounds = [0] + [m.end() for m in re.finditer(r"[.;\n]", text)] + [len(text) + 1]

    def sentence(pos: int) -> int:
        return next(i for i in range(len(bounds) - 1) if bounds[i] <= pos < bounds[i + 1])

    # ET review of 7e8fade: a stair wall beside a big room ("the basement walls 20x30 and the stair wall", "the family
    # room walls, 20x30. Paint the stairwell walls.") made the room the stairwell: 12 ft and x1.32. A sized room is the
    # stairwell only when the stair word is the size's own, or the job names no other room at all.
    only_stair = bool(re.search(r"\bstair", low)) and not bool(
        re.search(r"\b(?:hallway|hall\b|kitchen|bath|bedroom|living|dining|family|great\s+room|basement|foyer|den\b|office|"
                  r"laundry|garage|sunroom|closet|rooms?\b)", low))
    spaces: list = []
    used: set = set()

    def stair_owns(span) -> bool:
        before = re.split(r"[.;\n,]|\band\b|&", low[:span[0]])[-1]
        return bool(re.search(_STAIR_NAMED, before) or re.match(rf"\s*(?:ft\s+|feet\s+)?(?:{_STAIR_NAMED})", low[span[1]:]))

    for width, length, kind in rects:
        size = (rf"(?i)(?<![\d.])(?:{width:g}\s*(?:'|’|ft|feet|foot)?\s*(?:x|×|by)\s*{length:g}"
                rf"|{length:g}\s*(?:'|’|ft|feet|foot)?\s*(?:x|×|by)\s*{width:g})(?!\.?\d)")
        hit = next((m for m in re.finditer(size, text) if m.start() not in used), None)
        if hit is not None:
            used.add(hit.start())
        spaces.append({"kind": "room", "label": kind, "width": width, "length": length,
                       "n": room_rect_count(text, width, length),      # "3 bedrooms 12x12" is three rooms
                       "stair": ("stair" in kind and (hit is None or stair_owns(hit.span()))) or (only_stair and len(rects) == 1),
                       "span": hit.span() if hit is not None else None})
    if paint_ask:
        # Ed's locked paint-area rule: only the sized spaces the job paints are walls / ceiling (sized_space_status).
        status = sized_space_status(text, [sp["span"] for sp in spaces if sp["span"]],
                                    {sp["span"]: sp.get("label") for sp in spaces if sp["span"]})
        by_span = {c["span"]: c for c in status}
        kept = []
        for sp in spaces:
            hit_c = next((c for c in status if sp["span"] and c["span"][0] < sp["span"][1] and sp["span"][0] < c["span"][1]), None)
            if hit_c is None or hit_c.get("status") == "room":
                kept.append(sp)
        # ET review of 814bce68: one written size is one space. The room words can read a size twice ("Kitchen 11x11
        # with tile floor and dining nook 6x8": a kitchen 6x8 on the text and a dining 6x8 with no place in it); the
        # copy with no place is dropped when the size it repeats is counted.
        dims = lambda sp: tuple(sorted((sp.get("width") or 0, sp.get("length") or 0)))
        counted = {dims(sp) for sp in kept if sp.get("span")}
        kept = [sp for sp in kept if sp.get("span") or dims(sp) not in counted]
        for c in status:          # rule 4: a sized garage counts like a room (the room words never had it)
            if c.get("status") == "room" and c["noun"].startswith("garage") and not any(sp["span"] and c["span"][0] < sp["span"][1] and sp["span"][0] < c["span"][1]
                                                     for sp in spaces):
                kept.append({"kind": "room", "label": c["noun"], "width": c["width"], "length": c["length"],
                             "n": 1, "stair": False, "span": c["span"]})
        del by_span
        spaces = kept
    hall = re.search(_HALL_NAMED, low)
    if hall and not any("hall" in k for *_, k in rects):
        spaces.append({"kind": "hall", "label": "hall", "n": 1, "stair": False, "span": hall.span()})
    stairs = re.search(_STAIR_NAMED, low)
    if stairs and not any(space["stair"] for space in spaces):
        spaces.append({"kind": "stair", "label": "stair", "n": 1, "stair": True, "span": stairs.span()})
    _name_spaces(low, spaces, sentence)

    marks = [(m.start(), m.end(), "stated", _height_value(next(g for g in m.groups() if g))) for m in _STATED_HEIGHT.finditer(text)]
    marks = [m for m in marks if 6.0 <= m[3] <= 40.0]
    marks += [(m.start(), m.end(), "vaulted", True) for m in SHAPE_VAULTED.finditer(text)]
    marks += [(m.start(), m.end(), "two_story", True) for m in SHAPE_TWO_STORY.finditer(text)]
    placed = [(i, sp["span"]) for i, sp in enumerate(spaces) if sp["span"]]
    own: dict = {}      # (space, what) -> [(distance, value)]
    shared: dict = {}   # (sentence, what) -> [(position, value)]
    loose: dict = {}    # what -> [value]
    for start, end, what, value in marks:
        here = [(i, span) for i, span in placed if sentence(span[0]) == sentence(start)]
        every = bool(_EVERY_ROOM.search(text[max(0, start - 18):end + 18]))
        # ET review of 7e8fade (2): a height that names its room is that room's, wherever it is written ("The living
        # room has 12 ft ceilings.", "..., 12 ft ceilings in the living room").
        said = _rooms_a_mark_names(low, start, end, bounds[sentence(start)], bounds[sentence(start) + 1], bool(here))
        named = [i for i, sp in enumerate(spaces) if sp.get("name") and sp["name"] in said and sp["span"]]
        if named and not every:
            for i in named:
                own.setdefault((i, what), []).append((0, value))
            continue
        if not here:
            loose.setdefault(what, []).append(value)
            continue
        target = None
        if not every:
            before = [(i, span) for i, span in here if span[1] <= start]
            after = [(i, span) for i, span in here if span[0] >= end]
            joined = lambda gap: "," not in gap and not re.search(r"(?i)\band\b|&|\bplus\b", gap)
            if what == "two_story" and after and (not before or not joined(text[before[-1][1][1]:start])):
                target = after[0][0]            # "the two story great room walls, 14x16": it leads into its room
            elif before and joined(text[before[-1][1][1]:start]):
                target = before[-1][0]
            elif after and joined(text[end:after[0][1][0]]):
                target = after[0][0]
            elif before and after:
                # (3) a height after ONE room and before the next ("12x12, 10 ft ceilings, and the living room walls
                # 14x16") is that room's. Ed 12:51 PM ET: only a height after the last room covers them all.
                target = before[-1][0]
        if target is None:
            shared.setdefault((sentence(start), what), []).append((start, value))
        else:
            own.setdefault((target, what), []).append((abs(start - spaces[target]["span"][0]), value))
    everything = {what: [v for *_, w, v in marks if w == what] for what in ("stated", "vaulted", "two_story")}
    for index, space in enumerate(spaces):
        for what in ("stated", "vaulted", "two_story"):
            if space["span"] is None:                     # a room the text cannot be matched to: the job's own, as before
                found = everything[what]
                value = (max(found) if what == "stated" else True) if found else None
            elif (index, what) in own:
                value = min(own[(index, what)])[1]
            elif what != "stated" and (index, "stated") in own:
                # ET edge case: a trailing ", vaulted ceiling" does not override the height a room was given by itself
                # ("the living room walls 14x16 with 12 ft ceilings and the den walls 10x10, vaulted ceiling").
                value = None
            else:
                near = shared.get((sentence(space["span"][0]), what))
                if near:
                    value = min((abs(pos - space["span"][0]), v) for pos, v in near)[1]
                else:
                    value = (max(loose[what]) if what == "stated" else True) if loose.get(what) else None
            space[what] = value if what == "stated" else bool(value)
        space["height"] = space["stated"] or float(STAIR_HEIGHT_FT if space["stair"] else HEIGHT_FT)
        if space["kind"] == "room":
            space["wall_sf"] = 2 * (space["width"] + space["length"]) * space["height"] * space["n"]
            space["ceil_sf"] = space["width"] * space["length"] * space["n"]
        else:
            space["wall_sf"] = (HALL_LF_DEFAULT if space["kind"] == "hall" else STAIR_WALL_LF_DEFAULT) * space["height"]
            space["ceil_sf"] = 0.0
    return spaces


def rect_heights(job: str) -> list:
    """The height each sized room is measured at, in parse_paint_room_rects order (paint_spaces)."""
    return [space["height"] for space in paint_spaces(job) if space["kind"] == "room"]


def parse_ceiling_height_ft(job: str, *, stair: bool = False) -> float:
    """8 ft default, 12 ft on stairs, unless Ed writes 10 ft / 12 ft ceilings."""
    text = job or ""
    stated = stated_ceiling_height_ft(text)
    if stated:
        return stated  # "9-foot ceilings" and "ceiling height 9 ft" read 8 ft before 
    match = re.search(
        r"(\d+(?:\.\d+)?)\s*(?:ft|foot|feet)\s*(?:ceil|height)|"
        r"ceil(?:ing)?s?\s+(\d+(?:\.\d+)?)\s*(?:ft|foot|feet)|"
        r"(\d+(?:\.\d+)?)\s*['’]\s*ceil",
        text,
        re.I,
    )
    if match:
        return float(next(g for g in match.groups() if g))
    if stair:
        return float(STAIR_HEIGHT_FT)
    return float(HEIGHT_FT)


def coat_factor(coats: int) -> float:
    """2-coat card is the unit. 1 coat same color = half. Do not ×3 for 3 coats."""
    if coats <= 1:
        return 0.5
    return 1.0


_COUNT_WORDS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
_ROOM_NOUN = r"(?:bed\s*rooms?|bedrooms?|baths?|bathrooms?|rooms?|offices?|dens?|closets?)"


def _num(raw: str) -> int:
    raw = (raw or "").lower()
    return int(raw) if raw.isdigit() else _COUNT_WORDS.get(raw, 0)


def room_rect_count(job: str, width: float, length: float) -> int:
    """How many rooms one W x L stands for: "3 bedrooms 12x12" / "3 12x12 bedrooms" → 3. Else 1.

 The count has to sit right on the room noun and the size: "3 bedrooms, one 12x12" stays 1.
 """
    text = (job or "").lower()
    num = r"(\d{1,2}|" + "|".join(_COUNT_WORDS) + r")"
    w, l = (f"{v:g}" for v in (width, length))
    size = rf"(?:{w}|{l})\s*(?:['’′]|ft|feet)?\s*(?:x|×|by)\s*(?:{l}|{w})\b"
    for pat in (
        # "2 bedrooms walls 12x12" / "two bedrooms' walls and ceilings, 12x12": the painted surface may sit between.
        # The number is a count, never a height: "10 ft bedroom walls, 12x12" is one bedroom.
        rf"\b{num}\s+(?!ft\b|feet\b|foot\b)(?:[a-z]+\s+)?{_ROOM_NOUN}'?\s*,?\s*(?:(?:walls?|ceilings?)(?:\s+and\s+(?:walls?|ceilings?))?\s*,?\s*)?"
        rf"(?:at\s+|each\s+|@\s*)?(?:\(\s*)?{size}",
        rf"\b{num}\s+(?:\(\s*)?{size}\s*\)?\s*(?:[a-z]+\s+)?{_ROOM_NOUN}",
    ):
        m = re.search(pat, text)
        if m:
            n = _num(m.group(1))
            if 1 < n <= 10:
                return n
    return 1


_PAINT_ROOM_TYPES = (
    # (label, room words in the scope, the word a sized room's kind carries)
    ("bedroom", r"bed\s*rooms?", r"bed"),
    ("bathroom", r"bath\s*rooms?|\bbaths?\b", r"bath"),
    ("kitchen", r"kitchens?", r"kitchen"),
    ("living room", r"living\s+rooms?", r"living"),
    ("dining room", r"dining\s+rooms?", r"dining"),
    ("family room", r"family\s+rooms?", r"family"),
    ("office", r"offices?", r"office"),
    ("den", r"\bdens?\b", r"\bden"),
    ("laundry room", r"laundry(?:\s+rooms?)?", r"laundry"),
)


def unsized_paint_rooms(job: str, *, beside_priced_paint: bool = True) -> list[tuple[str, int]]:
    """Named rooms with no size: [("bedroom", 3)] for "Paint 3 bedrooms and the hall".

 A hall or stair wall has its own default length, so it is never unsized here. A room sized once with a count
 ("3 bedrooms 12x12") is fully sized. "3 bedrooms, one is 12x12" leaves 2 unsized. A stated paint sf sizes the
 job. A size is never read as a room count ("11 x 11 kitchen" is one kitchen).
 """
    text = (job or "").lower()
    explicit_w, explicit_c = parse_explicit_paint_sf(job)
    if explicit_w or explicit_c:
        return []
    num = r"(\d{1,2}|" + "|".join(_COUNT_WORDS) + r")"
    rects = parse_paint_room_rects(job)
    types_named = [t for t in _PAINT_ROOM_TYPES if re.search(rf"(?:{t[1]})", text)]
    out: list[tuple[str, int]] = []
    for label, pat, kind_word in types_named:
        named = 1
        # A count, not a size: no x / by / foot mark next to the number.
        m = re.search(rf"(?<![\dx×'’\"″.])(?<![x×]\s)(?<!by\s)\b{num}\s+(?!x\b|×|by\b|ft\b|feet\b)"
                      rf"(?:[a-z]+\s+)?(?:{pat})", text)
        if m:
            named = max(1, _num(m.group(1)))
        sized = 0
        for w, l, kind in rects:
            # A rect labelled "room" (or unlabelled) belongs to the one room type the scope names.
            if (kind and re.search(kind_word, kind)) or (len(types_named) == 1 and (not kind or kind.startswith("room"))):
                sized += room_rect_count(job, w, l)
        if sized < named:
            out.append((label, named - sized))
    if out and len(types_named) > 1:
        # ET review of 7e8fade (4): three rooms, three sizes, and the labels next to the sizes were "den", "den" and
        # "room". The label is only the nearest word. When the job gives at least as many room sizes as it names
        # rooms, every room is sized.
        total_named = 0
        for _label, pat, _word in types_named:
            counted = re.search(rf"(?<![\dx×'’\"″.])(?<![x×]\s)(?<!by\s)\b{num}\s+(?!x\b|×|by\b|ft\b|feet\b)(?:[a-z]+\s+)?(?:{pat})", text)
            total_named += max(1, _num(counted.group(1))) if counted else 1
        total_sized = sum(room_rect_count(job, w, l) for w, l, kind in rects if "stair" not in kind and "hall" not in kind)
        if total_sized >= total_named:
            return []
    if out:
        # ET review of 85bce36: "Paint the bedroom walls and the stair wall, 12x12." priced the bedroom at 12x12 and
        # still asked for the bedroom's size: the 12x12 was labelled "stair wall", the nearest word. paint_spaces
        # already says which sized rooms are rooms; when they cover every named room, nothing is unsized.
        rooms = sum(space["n"] for space in paint_spaces(job) if space["kind"] == "room" and not space["stair"])
        if rooms >= sum(n for _label, n in out) + sum(
                room_rect_count(job, w, l) for w, l, kind in rects
                if any(kind and re.search(word, kind) for _l, _p, word in types_named)):
            return []
    if out and len(types_named) > 1:
        # ET review of ae6fa68: "Paint the bedroom walls, 12x12. Paint the living room walls, 14x16." asked for the
        # living room's size. Its 14x16 is labelled "room" (the word next to the size), which no room type claimed.
        # A sized room with no type of its own fills a named room that is still unsized.
        claimed = lambda kind: any(re.search(word, kind) for _label, _pat, word in types_named)
        spare = sum(room_rect_count(job, w, l) for w, l, kind in rects if not kind or not claimed(kind))
        left = []
        for label, short in out:
            take = min(short, spare)
            spare -= take
            if short - take:
                left.append((label, short - take))
        out = left
    if not out:
        return out
    # Only beside paint that prices (a sized room or the hall / stair default). With nothing priced, the board's
    # "paint walls/ceiling needs room size" HOLD already asks. beside_priced_paint=False (6:22 PM ET):
    # the caller has other priced work and no paint line, so the unsized rooms are asked for here.
    if not beside_priced_paint:
        return out
    wall_sf, ceil_sf = wall_and_ceiling_sf(job)
    return out if (wall_sf or ceil_sf) else []


_CEIL_HEIGHT = re.compile(
    r"(?i)\b\d+(?:\.\d+)?\s*(?:['’′]|-?\s*f(?:oo|ee)?t\.?)\s*(?:(?:high|tall)\s+)?c(?:ei|ie)lings?\b|\bc(?:ei|ie)lings?\s+(?:height|(?:are|is)\s+\d+)\b")
_PAINT_VERB = re.compile(r"(?i)\b(?:re-?)?paint(?:ing)?\b(?!\s*(?:&|and)\s*supplies)")
_PAINT_MOD = (
    r"(?!and\b|or\b|but\b|with\b|plus\b|in\b|on\b|at\b|from\b|to\b|by\b|for\b|"
    r"around\b|near\b|under\b|over\b|above\b|below\b|into\b|except\b|walls?\b)[\w'’\"″′×-]+"
)
_CEIL_NOUN = r"c(?:ei|ie)lings?\b(?!\s+(?:fans?|lights?|fixtures?|tiles?|grids?|joists?)\b)"
_CEIL_OBJECT = re.compile(rf"(?i)^\s*(?:{_PAINT_MOD}\s+){{0,7}}{_CEIL_NOUN}")
_NOT_WALL_OBJECT = re.compile(
    rf"(?i)^\s*(?:{_PAINT_MOD}\s+){{0,7}}(?:{_CEIL_NOUN}|trim\b|doors?\b|base\s?boards?\b|casings?\b|windows?\b|"
    r"cabinets?\b|vanity\b|crown\b|mou?lding\b|closet\s+doors?\b|it\b|them\b)")
_WHOLE_OBJECT = re.compile(
    r"(?i)\b(?:walls?|everything|whole|entire\s+(?:room|house|bath\w*|kitchen)|all\s+(?:surfaces|rooms)|rest|throughout|accent)\b")
# A wall something else is done to ("Patch the wall and paint the ceiling") is not painted.
_WALL_OTHER_WORK = re.compile(
    r"(?i)\b(?:patch|repair|remov|tile|tiling|install|demo|fram|insulat|hang|cut|open|build|mov|relocat|mount|attach|no|not|without|stay)\w*\b")


def _typed(job: str) -> str:
    """The job as typed: the reader may add its own "paint walls and ceiling" sentence."""
    try:
        from pricing_engine import raw_job_text

        return raw_job_text(job or "")
    except Exception:  # pragma: no cover
        return job or ""


def paints_only_pieces(job: str) -> bool:
    """Every paint verb's object is trim, doors, baseboard or another piece: no wall, room or ceiling is painted."""
    text = re.sub(r"(?i)\b\d[\d,./-]*\s*(?:lf|lin(?:ear)?\.?\s*(?:ft|feet)|in(?:ch)?|\")\.?\s*(?:of\s+)?|\b\d+-1/4\s*", " ", job or "")
    found = _paint_objects(text)
    return found is False and bool(_PAINT_VERB.search(text))


def paints_named_pieces_only(job: str) -> bool:
    """`paints_only_pieces`, and no paint verb's object is a pronoun ("Paint it in the hall." paints the hall)."""
    return paints_only_pieces(job) and not re.search(r"(?i)\bpaint(?:ing|ed)?\s+(?:it|them|that|this|those|these|same)\b", job or "")


def paints_only_the_ceiling(job: str) -> bool:
    """"Paint the ceiling." (trim, doors or cabinets may be painted too): the ceiling is the only room surface painted.

 False unless every paint verb's object is a ceiling or a piece that is not a wall, and no wall, room or "everything"
 is painted anywhere in the job. For the paint reads only; a drywall hang keeps its own walls.
 """
    return _paint_objects(job) is True


def _paint_objects(job: str) -> Optional[bool]:
    """None when a wall, room or "everything" is painted; else whether a ceiling is."""
    # "Paint the 8 ft ceiling in the bedroom" is ceiling only. The height on the ceiling that
    # is painted stays in the object ("the 8 ft ceiling"); a height that only describes the room is taken out.
    text = without_ceiling_height(job or "")
    # "Ceiling paint." / "Ceiling to be painted." / "Ceiling needs paint." is painting the ceiling.
    text = re.sub(r"(?i)\b(c(?:ei|ie)lings?)\s*:?\s*(?:(?:to\s+be|needs?(?:\s+to\s+be)?|gets?|is|are)\s+)?(?:re-?)?paint(?:ed|ing)?\b"
                  r"(?!\s*(?:&|and)\s*supplies)", r"paint \1", text)
    sentences = [s for s in re.split(r"[;\n!?]+|\.(?!\d)", text) if s.strip()]
    if re.search(r"(?i)\b(?:no|not|don['’]?t|except|excluding|without|skip|leave|but\s+not)\b[^.;,\n]{0,24}\bc(?:ei|ie)lings?\b|"
                 r"\bc(?:ei|ie)lings?\s+(?:stays?|excluded|not\s+included|by\s+others?)\b", text):
        return None
    ceiling = False
    for sentence in sentences:
        verbs = list(_PAINT_VERB.finditer(sentence))
        for i, verb in enumerate(verbs):
            end = verbs[i + 1].start() if i + 1 < len(verbs) else len(sentence)
            obj = sentence[verb.end():end]
            if not _NOT_WALL_OBJECT.match(obj):
                return None
            ceiling = ceiling or bool(_CEIL_OBJECT.match(obj)) or bool(re.search(r"(?i)\bc(?:ei|ie)lings?\b", obj))
            # "Paint the ceiling and the bathroom": a room after the ceiling is painted too.
            if re.search(r"(?i)(?:,|\band|&)\s*(?:the\s+|all\s+)?(?:\w+\s+)?(?:bath(?:room)?|bedrooms?|kitchen|hall(?:way)?|rooms?|basement)"
                         # g03 follow-up (2026-12-05): "Paint the island cabinets and the bedroom 12x12" paints the bedroom.
                         r"(?:\s+\d+(?:\.\d+)?\s*['’′]?\s*(?:[x×]|by)\s*\d+(?:\.\d+)?\s*['’′]?)?\s*(?:$|,|\band\b)", obj):
                return None
        for clause in re.split(r",|\band\b|&|\bthen\b", sentence):
            if _WHOLE_OBJECT.search(clause) and not (re.search(r"(?i)\bwalls?\b", clause) and _WALL_OTHER_WORK.search(clause)):
                return None
    return ceiling


def wall_and_ceiling_sf(job: str, *, paint_ask: bool = True) -> tuple[float, float]:
    """Industry surfaces. Explicit sf wins. No door/window deducts.

 "paint just the ceiling" / "ceilings only" zeros walls; "just the walls" zeros ceiling.
 """
    explicit_w, explicit_c = parse_explicit_paint_sf(job)
    if explicit_w or explicit_c:
        return round(explicit_w, 1), round(explicit_c, 1)
    job_l = (job or "").lower()
    # 10:27 / 10:39 AM ET: each room at its own height (paint_spaces); a hall or stair wall with no size
    # keeps its default length.
    spaces = paint_spaces(job, paint_ask=paint_ask)  # drywall asks with paint_ask=False (rule 7)
    wall_sf = sum(space["wall_sf"] for space in spaces)
    ceil_sf = sum(space["ceil_sf"] for space in spaces)
    # Surface scope: ceiling-only / walls-only. "no walls" still contains the word walls.
    no_walls = bool(re.search(r"\b(?:no|without|skip)\s+(?:paint(?:ing)?\s+(?:on\s+)?)?(?:the\s+)?walls?\b|\bwalls?\s+stay\b", job_l))
    no_ceil = bool(re.search(r"\b(?:no|without|skip)\s+(?:paint(?:ing)?\s+(?:on\s+)?)?(?:the\s+)?ceilings?\b|\bceilings?\s+stay\b", job_l))
    ceil_only = no_walls or bool(
        re.search(r"\b(?:just|only)\s+(?:the\s+)?ceilings?\b|\bceilings?\s+only\b", job_l)
    )
    walls_only = no_ceil or bool(
        re.search(r"\b(?:just|only)\s+(?:the\s+)?walls?\b|\bwalls?\s+only\b", job_l)
    )
    if ceil_only and not walls_only:
        wall_sf = 0.0
    if walls_only and not ceil_only:
        ceil_sf = 0.0
    if wall_sf <= 0 and ceil_sf <= 0:
        return 0.0, 0.0
    return round(wall_sf, 1), round(ceil_sf, 1)


_DROP_CEILING_RE = re.compile(
    r"\bdrop\s*-?\s*ceilings?\b|"
    r"\bsuspended\s+ceilings?\b|"
    r"\bacoustic\s+ceilings?\b|"
    r"\bceiling\s+tiles?\b",
    re.I,
)
_DROP_CEILING_NEG_RE = re.compile(
    r"\b(?:no|without)\s+(?:a\s+|the\s+)?"
    r"(?:drop\s*-?\s*ceilings?|suspended\s+ceilings?|acoustic\s+ceilings?|ceiling\s+tiles?)\b",
    re.I,
)
_WALL_HEIGHT_RE = re.compile(
    r"\bwalls?\s+(\d+(?:\.\d+)?)\s*['’′]?\s*"
    r"(?:lf|lin(?:ear)?\.?\s*(?:ft|feet))?\s*[x×]\s*"
    r"(\d+(?:\.\d+)?)\s*['’′]?",
    re.I,
)
_WALLS_AROUND_LF_RE = re.compile(
    r"\bwalls?\s+around\s+(\d+(?:\.\d+)?)\s*(?:lf|lin(?:ear)?\.?\s*(?:ft|feet))\b",
    re.I,
)
_CEIL = r"c(?:ei|ie)l(?:ing|ings|ng)"
_CEILING_PAINT_RE = re.compile(
    rf"\bpaint(?:ing)?\b[^.\n]{{0,160}}\b{_CEIL}\b|"
    rf"\b{_CEIL}\b[^.\n]{{0,80}}\b(?:paint(?:ing)?|coats?)\b|"
    rf"\bwalls?\s+(?:and|n|&|\+)\s+{_CEIL}\b",
    re.I,
)
_PAINT_SURFACE_RE = re.compile(
    r"\bpaint(?:ing)?\b[^.\n]{0,120}\b(?:walls?|trim|doors?|base(?:board)?s?|casing)\b|"
    r"\b(?:walls?|trim|base(?:board)?s?|casing|doors?)\b[^.\n]{0,60}\bpaint(?:ing)?\b|"
    r"\b(?:walls?|trim)\s+\d+\s+coats?\b",
    re.I,
)
_STOCK_CEILING_SENTENCE = "paint walls and ceiling, 2 coats"


def job_has_drop_ceiling(job: str) -> bool:
    """Drop, suspended, acoustic, or ceiling tiles. A 'no' in front of it does not count."""
    text = job or ""
    if _DROP_CEILING_NEG_RE.search(text):
        return False
    return bool(_DROP_CEILING_RE.search(text))


def _wall_height_pair(job: str) -> tuple[float, float] | None:
    """'walls 120' x 8'' is wall length times height, not a floor."""
    match = _WALL_HEIGHT_RE.search(job or "")
    if not match:
        return None
    left, right = float(match.group(1)), float(match.group(2))
    short, long = (left, right) if left <= right else (right, left)
    if 6 <= short <= 14 and long >= 8:
        return (round(left, 2), round(right, 2))
    return None


def drop_ceiling_room(job: str) -> tuple[float, float] | None:
    """Floor width and length. A wall-height pair is not the room."""
    from room_size import parse_room_ft

    room = parse_room_ft(job or "", min_ft=4.0)
    if not room:
        return None
    wall = _wall_height_pair(job)
    if wall and tuple(sorted(round(n, 2) for n in room)) == tuple(sorted(wall)):
        return None
    width, length = float(room[0]), float(room[1])
    if width < 4 or length < 4:
        return None
    return (round(width, 2), round(length, 2))


def drop_ceiling_wall_sf(job: str) -> float | None:
    """Wall area when the ceiling is a grid. Stated wall size wins, else the room perimeter."""
    wall = _wall_height_pair(job)
    if wall:
        return round(wall[0] * wall[1], 1)
    match = _WALLS_AROUND_LF_RE.search(job or "")
    if match:
        return round(float(match.group(1)) * HEIGHT_FT, 1)
    room = drop_ceiling_room(job)
    if not room:
        return None
    height = parse_ceiling_height_ft(job, stair=False)
    return round(2 * (room[0] + room[1]) * height, 1)


def paint_text_without_stock_sentence(job: str) -> str:
    """Drop the reader's stock 'Paint walls and ceiling' line when the job already says paint.

 The reader appends that sentence for every paint ask. It is not the customer naming the ceiling.
 """
    kept: list[str] = []
    saw_paint = False
    for line in (job or "").splitlines():
        bare = line.strip().lower().rstrip(".")
        if bare == _STOCK_CEILING_SENTENCE and saw_paint:
            continue
        kept.append(line)
        if re.search(r"\bpaint\b", line, re.I):
            saw_paint = True
    return "\n".join(kept)


def _paint_asked(job: str) -> bool:
    import scope_flags

    return bool(scope_flags.parse_scope_flags(job or "").wants_paint)


def ceiling_is_named(job: str) -> bool:
    """The customer named a ceiling, including the typos cieling and ceilng.

 The word ceiling by itself still counts. Shop lists already hold ceiling paint
 when a ceiling fan is in a paint job, and those lists stay.
 """
    # a ceiling height ("8 ft ceilings") does not name a ceiling to paint.
    text = paint_text_without_stock_sentence(without_ceiling_height(job))
    if _CEILING_PAINT_RE.search(text):
        return True
    return bool(re.search(r"\bceiling", text, re.I))


_HEIGHT_NUMBER = _HNUM + r"\s*(?:-\s*)?(?:ft\b\.?|feet\b|foot\b|'|’|′)(?:\s*\d{1,2}\s*(?:in\b\.?|inch(?:es)?\b|\"|”|″))?"
# The height in front of the word ("8 ft ceilings"), and the height after it ("ceiling height 8 ft", "ceilings are 8 ft").
_HEIGHT_THEN_CEILING = re.compile(
    rf"(?i)\b{_HEIGHT_NUMBER}\s*(?:-\s*)?(?:high\s+|tall\s+)?c(?:ei|ie)lings?(?:\s+height)?\b")
_CEILING_THEN_HEIGHT = re.compile(
    rf"(?i)\bc(?:ei|ie)lings?\s+(?:height|ht\.?)\s*(?:is|are|of|:|=|at)?\s*(?:about\s+)?{_HEIGHT_NUMBER}"
    rf"|\bc(?:ei|ie)lings?\s+(?:is|are)\s+(?:about\s+)?{_HEIGHT_NUMBER}(?:\s*(?:high|tall))?")
# "Yes, 'Paint the 8 ft ceiling' bills ceiling paint." The ceiling is the thing being painted
# when the height phrase is what the paint verb, an "and" or a "the" in a paint clause leads into.
# "Paint the bedroom 8 ft ceiling": the room's name may sit between the verb and the height (ET review of 7e8fade, 5).
_LEAD_ROOM = (r"(?:(?:master|guest|kids?'?|main|hall|front|back)\s+)?(?:bed\s?rooms?|bath\s?rooms?|baths?|living\s+rooms?|dining\s+rooms?|"
              r"family\s+rooms?|great\s+rooms?|kitchens?|hall(?:way)?s?|foyers?|basements?|offices?|dens?|laundry|rooms?)(?:'s)?")
_PAINT_LEADS_IN = re.compile(r"(?i)(?:\b(?:re-?)?paint(?:ing|ed)?|\band|&|\+|\bplus|\balso)\s+(?:(?:the|all|both|a|an|that|this)\s+)*"
                             rf"(?:{_LEAD_ROOM}\s+)?$")
_THE_LEADS_IN = re.compile(r"(?i)\b(?:the|that|this)\s+$")
_CLAUSE_PAINTS = re.compile(r"(?i)\b(?:re-?)?paint(?:ing|ed)?\b")


_CEILING_SHAPE = re.compile(
    r"(?i)\b(?:vaulted|cathedral|high|tall|sloped|two[\s-]*stor(?:y|ey)|2[\s-]*stor(?:y|ey)|double[\s-]height)\s+c(?:ei|ie)lings?\b"
    r"|\bc(?:ei|ie)lings?\s+(?:is|are)\s+(?:vaulted|cathedral|high|tall|sloped)\b")


def _ceiling_is_the_paint_object(text: str, start: int) -> bool:
    """The height phrase starting at ``start`` names the ceiling being painted ("paint the 8 ft ceiling", "walls and
 the 8 ft ceiling"), not the room's height ("..., 12x12, 8 ft ceilings")."""
    clause = re.split(r"[.;\n]", text[:start])[-1]
    if _PAINT_LEADS_IN.search(clause):
        return True
    return bool(_THE_LEADS_IN.search(clause) and _CLAUSE_PAINTS.search(clause))


def without_ceiling_height(job: str) -> str:
    """The job with ceiling-height phrases taken out: they give a height, not a ceiling to
 paint. "Paint the ceiling", "walls and ceilings" and a ceiling with its own size are left as they are.

 Ed 9:53 AM ET: a height phrase where the ceiling is the thing being painted stays ("Paint the 8 ft ceiling", "walls
 and the 8 ft ceiling", "paint the 10' ceiling"), and so does "the ceiling at 9 ft". Only a phrase where nothing paints
 the ceiling ("8 ft ceilings", "ceilings are 8 ft", "ceiling height 8 ft") is height only."""
    text = job or ""
    text = _HEIGHT_THEN_CEILING.sub(lambda m: m.group(0) if _ceiling_is_the_paint_object(text, m.start()) else " ", text)
    text = _CEILING_THEN_HEIGHT.sub(" ", text)
    # ET review of 7e20d0a: a ceiling's shape or height in words ("vaulted ceiling", "cathedral ceilings", "high
    # ceilings") describes the room the same way "8 ft ceilings" does. It is not a ceiling to paint unless it is the
    # paint object ("Paint the vaulted ceiling", "walls and the vaulted ceiling").
    shaped = text
    return _CEILING_SHAPE.sub(lambda m: m.group(0) if _ceiling_is_the_paint_object(shaped, m.start()) else " ", shaped)


def wants_ceiling_paint(job: str) -> bool:
    """Ceiling paint only when the ceiling is named, or the whole room is painted.

 A drop ceiling is never painted. Listing walls, trim, or doors without the ceiling
 does not paint the ceiling. "No paint" is not a paint ask. The reader's stock
 ceiling sentence does not count.
 """
    # a ceiling height ("8 ft ceilings", "8' ceilings", "ceiling height 8 ft", "8-foot
    # ceilings") is a height, not a paint request. It is taken out before the ceiling is looked for.
    job = without_ceiling_height(job)
    # "Paint 400 sq. ft. of walls." was cut into three sentences at the periods of "sq. ft.", and the first, "Paint 400
    # sq", read as a whole-room paint ask: Full home billed a 400 sf ceiling (found with Ed's 2:03 PM Full home ruling).
    job = re.sub(r"(?i)\bsq\.\s*(ft|feet|foot)\b\.?", r"sq \1", job or "")
    if paints_only_the_ceiling(_typed(job)):
        return True  # "Ceiling to be painted.": its walls are not billed, so the ceiling is
    if job_has_drop_ceiling(job):
        return False
    if not _paint_asked(job):
        return False
    import scope_flags as _sf

    text = _sf.strip_not_in_scope_clauses(paint_text_without_stock_sentence(job))
    text = re.sub(
        r"\b(?:no|without|skip(?:ping)?)\s+(?:(?:the|new|interior|exterior)\s+){0,2}"
        r"(?:(?:paint(?:ing)?|drywall|sheet\s*rock)\s+(?:on\s+)?)?(?:the\s+)?ceilings?\b",
        " ",
        text,
        flags=re.I,
    )
    if re.search(r"\b(?:no|without|skip)\s+(?:paint(?:ing)?\s+(?:on\s+)?)?(?:the\s+)?ceilings?\b|\bceilings?\s+stay\b", job or "", re.I):
        if not _CEILING_PAINT_RE.search(text):
            return False
    if _CEILING_PAINT_RE.search(text):
        return True
    if _PAINT_SURFACE_RE.search(text):
        return False
    return bool(re.search(r"\bpaint\b", text, re.I))


def exclude_note(job: str) -> str:
    match = re.search(
        r"(?:doesn'?t include|does not include|exclude[sd]?|not including)\s+([^.;]+)",
        job or "",
        re.I,
    )
    if not match:
        return ""
    return f"Excludes {match.group(1).strip().rstrip('.')}."


_COAT_SURF = r"(?:walls?|ceilings?|trim|baseboards?|casings?|doors?)"
_COAT_JOIN = rf"(?:(?:\s*,\s*{_COAT_SURF})*\s*,?\s+(?:and|&|\+)\s+{_COAT_SURF})?"
_NON_PAINT_COATS = re.compile(
    r"\b(?:prim(?:e|ed|ing|er)|mud(?:ding)?|spackle[ds]?|spackling|compound|skim(?:\s+coat)?|"
    r"plaster(?:ing)?|tape\s+(?:and|&)\s+mud|waterproof(?:ing)?|redgard)\s+"
    r"(?:\w+\s+){0,2}?\d+\s+(?:finish\s+)?coats?\b"
    r"|\b\d+\s+(?:finish\s+)?coats?\s+(?:of\s+)?"
    r"(?:(?:drywall|sheetrock|joint|skim|pva|kilz|stain[\s-]?blocking|shellac|oil|latex|acrylic)\s+){0,2}"
    r"(?:mud|spackle|compound|skim(?:\s+coat)?|plaster|primer|waterproofing|redgard|sealer|poly(?:urethane)?|stain)\b",
    re.I,
)


def coat_count(job: str, kind: str, default: int = 2) -> int:
    text = _NON_PAINT_COATS.sub(" ", _typed(job).lower())
    pats = {
        "walls": rf"\bwalls?{_COAT_JOIN}[\s,]+(\d+)\s+(?:finish\s+)?coats?\b",
        "ceilings": rf"\bceilings?{_COAT_JOIN}[\s,]+(\d+)\s+(?:finish\s+)?coats?\b",
        "trim": r"\b(?:trim|baseboards?|casings?)(?:\s+and\s+doors?)?[\s,]+(\d+)\s+(?:finish\s+)?coats?\b",
        "doors": r"\bdoors?[\s,]+(\d+)\s+(?:finish\s+)?coats?\b",
        "cabinets": r"\bcabinets?[\s,]+(\d+)\s+(?:finish\s+)?coats?\b",
    }
    rev_pats = {
        "walls": r"\b(\d+)\s+(?:finish\s+)?coats?\s+(?:on|for|to|of)\s+(?:the\s+)?walls?\b",
        "ceilings": r"\b(\d+)\s+(?:finish\s+)?coats?\s+(?:on|for|to|of)\s+(?:the\s+)?ceilings?\b",
        "trim": r"\b(\d+)\s+(?:finish\s+)?coats?\s+(?:on|for|to|of)\s+(?:the\s+)?(?:trim|baseboards?|casings?)\b",
        "doors": r"\b(\d+)\s+(?:finish\s+)?coats?\s+(?:on|for|to|of)\s+(?:the\s+)?doors?\b",
        "cabinets": r"\b(\d+)\s+(?:finish\s+)?coats?\s+(?:on|for|to|of)\s+(?:the\s+)?cabinets?\b",
    }
    match = re.search(rev_pats.get(kind) or "", text)
    if match:
        return max(1, int(match.group(1)))
    scoped = text
    for k, pat in rev_pats.items():
        if k != kind:
            scoped = re.sub(pat, " ", scoped)
    match = re.search(pats.get(kind) or "", scoped)
    if match:
        return max(1, int(match.group(1)))
    if kind in {"walls", "ceilings"}:
        other = scoped
        for k, pat in pats.items():
            if k != kind:
                other = re.sub(pat, " ", other)
        match = re.search(r"(\d+)\s+(?:finish\s+)?coats?", other)
        if match:
            return max(1, int(match.group(1)))
    return default


def is_paint_only_job(job: str) -> bool:
    """Interior paint/spackle job — not basement finish, kitchen remodel, or water."""
    text = (job or "").lower()
    if not re.search(r"\bpaint|\bspackle|\bprime\b", text):
        return False
    # P7: "new drywall walls" as the painted surface does not veto a paint job.
    try:
        import scope_flags as _sf
        if _sf.drywall_is_only_paint_surface(text):
            text = _sf.PAINTED_DRYWALL_SURFACE.sub(" walls ", text)
    except Exception:
        pass
    if re.search(
        r"water damage|flood(?:ed|ing)?|extract(?:ion)?|air movers?|"
        r"finished basement|finish basement|typical kitchen|kitchen remodel|"
        r"\bfram(?:e|ing)\b|\blvp\b|luxury vinyl|"
        r"\bgut\b|\bdemo(?:lition)?\b|tear(?:ing)?\s+out|rip(?:ping)?\s+out|"
        r"\bhardie\b|cement\s*board|\bbacker\b|"
        r"\bsheetrock\b|\bdrywall\b|\btile\b|"
        r"\bshower\b|\btub\b|\bvanit|\btoilet\b",
        text,
    ):
        return False
    return True


def wants_pva(job: str) -> bool:
    """True when new/bare rock or the job says prime."""
    import scope_flags as _sf

    return bool(_PVA_RE.search(_sf.strip_negated_finish_phrases(job or "")))


def new_drywall_sf(job: str, wall_sf: float, ceil_sf: float) -> float:
    """PVA area when new/bare rock or the job says prime. Else 0."""
    if not wants_pva(job):
        return 0.0
    return float(wall_sf) + float(ceil_sf)


def _unit_price(qty: float, price: float) -> float | None:
    if qty <= 0 or price <= 0:
        return None
    unit = price / qty
    if 12 <= unit <= 90:
        return round(unit, 2)
    if qty == 1 and unit > 90:
        five = unit / 5.0
        if 12 <= five <= 90:
            return round(five, 2)
    return None


def _sw_csv_paths(books_root: Path | None = None) -> list[Path]:
    """the shop computer master SW.csv under RemediationTech/<YYYY>/Finances/Sherwin-Williams/.

 Explicit books_root is isolated (tests). Otherwise job_books live root, then
 ~/Documents/RemediationTech.
 """
    if books_root is not None:
        roots = [Path(books_root)]
    else:
        roots = []
        try:
            import job_books

            live = job_books.books_root(require=False)
            if live:
                roots.append(Path(live))
        except Exception:
            pass
        import os as _os

        _trial = _os.environ.get("ESTIMATOR_TRIAL", "").strip().lower() in {
            "1",
            "true",
            "yes",
        } or _os.environ.get("ESTIMATOR_STAGING", "").strip().lower() in {"1", "true", "yes"}
        if not _trial:
            home = Path.home() / "Documents" / "RemediationTech"
            if home not in roots:
                roots.append(home)
    found: list[Path] = []
    seen: set[Path] = set()
    for root in roots:
        for year_dir in sorted(root.glob("20*"), reverse=True):
            path = year_dir / "Finances" / "Sherwin-Williams" / "SW.csv"
            if path.is_file() and path not in seen:
                found.append(path)
                seen.add(path)
    return found


def _blob(row: dict) -> str:
    return f"{row.get('Product Name') or ''} {row.get('Product/REX Number') or ''}".lower()


def _is_superpaint_gloss(blob: str) -> bool:
    """Interior SuperPaint gloss or SG (trim). Not Duration. Not exterior."""
    if "duration" in blob:
        return False
    if re.search(r"\bspr ext\b", blob):
        return False
    if re.search(r"\bspr int (?:sg|gl)\b", blob):
        return True
    if "superpaint" in blob and re.search(r"\bgloss\b|\bsemi[-\s]?gloss\b|\bsg\b", blob):
        return True
    return False


def _is_superpaint_wall(blob: str) -> bool:
    """Interior SuperPaint (not Duration, not gloss/SG, not exterior)."""
    if "duration" in blob:
        return False
    if re.search(r"\bspr ext\b", blob):
        return False
    if _is_superpaint_gloss(blob):
        return False
    return bool(re.search(r"\bspr int\b|superpaint", blob))


def _is_promar_ceil(blob: str) -> bool:
    return "promar" in blob and "ceil" in blob


def load_sw_finish_prices(books_root: Path | None = None) -> dict[str, float | str]:
    """Latest SuperPaint wall / SuperPaint gloss / Promar ceiling $/gal from SW.csv.

 Price column is treated as extended (line total). Unit = Price/Qty.
 Missing match → omitted (caller uses PAINT_USD_PER_GAL). Never reads primers.
 """
    best: dict[str, tuple[str, float]] = {}
    for path in _sw_csv_paths(books_root):
        try:
            with path.open(encoding="utf-8", errors="replace") as fh:
                rows = list(csv.DictReader(fh))
        except OSError:
            continue
        last_date = ""
        for row in rows:
            date = (row.get("Order Date") or "").strip() or last_date
            if (row.get("Order Date") or "").strip():
                last_date = date.strip()
            blob = _blob(row)
            if not blob.strip() or "prmr" in blob or "primer" in blob:
                continue
            try:
                qty = float(row.get("Quantity") or 0)
                price = float(row.get("Price") or 0)
            except (TypeError, ValueError):
                continue
            unit = _unit_price(qty, price)
            if unit is None:
                continue
            kind = ""
            if _is_promar_ceil(blob):
                kind = "ceil"
            elif _is_superpaint_gloss(blob):
                kind = "trim"
            elif _is_superpaint_wall(blob):
                kind = "wall"
            if not kind:
                continue
            prev = best.get(kind)
            if prev is None or date >= prev[0]:
                best[kind] = (date, unit)
    out: dict[str, float | str] = {}
    for kind, (date, unit) in best.items():
        out[kind] = unit
        out[f"{kind}_date"] = date
        out[f"{kind}_source"] = "SW.csv"
    return out


def sw_or_fallback(prices: dict | None, kind: str) -> tuple[float, str]:
    prices = prices or {}
    raw = prices.get(kind)
    try:
        val = float(raw) if raw not in (None, "") else 0.0
    except (TypeError, ValueError):
        val = 0.0
    if val > 0:
        return val, str(prices.get(f"{kind}_source") or "SW.csv")
    return float(PAINT_USD_PER_GAL), "fallback"


@dataclass
class PaintTakeoff:
    wall_sf: float
    ceil_sf: float
    peri_lf: float
    base_lf: float
    casing_lf: float
    trim_lf: float
    doors: int
    door_sides: int
    windows: int
    wall_coats: int
    ceil_coats: int
    trim_coats: int
    exclude_note: str
    wall_gal: int
    ceil_gal: int
    trim_gal: int
    door_gal: float
    pva_gal: int
    wall_ceil_gal: int  # wall_gal + ceil_gal (compat)
    total_gal: int
    materials_usd: float
    doors_unspecified: bool
    wall_price: float = 0.0
    ceil_price: float = 0.0
    trim_price: float = 0.0
    wall_price_src: str = "fallback"
    ceil_price_src: str = "fallback"
    trim_price_src: str = "fallback"


def measure_paint_job(
    job: str,
    *,
    sw_prices: dict | None = None,
    books_root: Path | None = None,
) -> PaintTakeoff | None:
    job_l = (job or "").lower()
    wall_sf, floor_sf = wall_and_ceiling_sf(job)
    if floor_sf > 0 and paints_only_the_ceiling(_typed(job)):
        wall_sf = 0.0
    if paints_named_pieces_only(_typed(job)):
        wall_sf = 0.0  # trim, doors or baseboard only: no wall paint is bought
    rooms = parse_rooms_ft(job)
    rects = parse_paint_room_rects(job)
    peri = sum(2 * (w + l) * room_rect_count(job, w, l) for w, l in rooms)
    sized_hall = any("hall" in k for *_, k in rects)
    sized_stair = any("stair" in k for *_, k in rects)
    if re.search(_HALL_NAMED, job_l) and not sized_hall:
        peri += HALL_LF_DEFAULT
    if re.search(r"\bstairs?\b|\bstairwell", job_l) and not sized_stair:
        peri += STAIR_WALL_LF_DEFAULT
    if wall_sf <= 0 and floor_sf <= 0 and peri <= 0 and not rooms:
        return None
    doors, sides = parse_paint_doors(job)
    clean_l = strip_size_pairs(job or "").lower()
    windows = _job_count(clean_l, r"\b(\d+)\s*(?:small\s+)?windows")
    trim_wanted = bool(re.search(r"\btrim\b|\bbase(?:board)?\b|\bcasing\b|\bdoors?\b", job_l))
    base_lf = peri
    casing_lf = 0.0
    if trim_wanted:
        casing_lf = doors * CASING_LF_PER_DOOR + windows * CASING_LF_PER_WINDOW
    trim_lf = base_lf + casing_lf
    # No door/window deducts — cut-in vs openings washes.
    wall_gal = math.ceil(wall_sf / WALL_CEIL_SF_PER_GAL) if wall_sf else 0
    ceil_gal = math.ceil(floor_sf / WALL_CEIL_SF_PER_GAL) if floor_sf else 0
    trim_gal = math.ceil(trim_lf / TRIM_LF_PER_GAL) if trim_lf and trim_wanted else 0
    door_gal = doors * sides * DOOR_GAL_PER_SIDE
    pva_area = new_drywall_sf(job, wall_sf, floor_sf)
    pva_gal = primer_gallons(pva_area)
    prices = sw_prices if sw_prices is not None else load_sw_finish_prices(books_root)
    wall_p, wall_src = sw_or_fallback(prices, "wall")
    ceil_p, ceil_src = sw_or_fallback(prices, "ceil")
    trim_p, trim_src = sw_or_fallback(prices, "trim")
    materials_usd = materials_cost(
        wall_gal=wall_gal,
        ceil_gal=ceil_gal,
        trim_and_door_gal=trim_gal + door_gal,
        pva_gal=pva_gal,
        prices=prices,
        kit=kit_usd(wall_gal=wall_gal, ceil_gal=ceil_gal, trim_gal=trim_gal, door_gal=door_gal, pva_gal=pva_gal),
    )
    total_gal = int(wall_gal + ceil_gal + trim_gal + math.ceil(door_gal) + pva_gal)
    explicit_doors = bool(
        _job_count(clean_l, r"\b(\d+)\s+doors")
        or _job_count(clean_l, r"\b(\d+)\s+interior doors")
        or _job_count(clean_l, r"\b(\d+)\s+door slabs")
        or _job_count(clean_l, r"\b(\d+)\s+prehung")
        or _job_count(clean_l, r"\b(\d+)\s+pre[\s-]?hung")
    )
    unspecified = bool(re.search(r"\bdoors?\b", job_l)) and not explicit_doors
    return PaintTakeoff(
        wall_sf=round(wall_sf, 1),
        ceil_sf=round(floor_sf, 1),
        peri_lf=round(peri, 1),
        base_lf=round(base_lf, 1),
        casing_lf=round(casing_lf, 1),
        trim_lf=round(trim_lf, 1),
        doors=doors,
        door_sides=sides,
        windows=windows,
        wall_coats=coat_count(job, "walls", 2),
        ceil_coats=coat_count(job, "ceilings", 2),
        trim_coats=coat_count(job, "trim", 1),
        exclude_note=exclude_note(job),
        wall_gal=int(wall_gal),
        ceil_gal=int(ceil_gal),
        trim_gal=int(trim_gal),
        door_gal=float(door_gal),
        pva_gal=int(pva_gal),
        wall_ceil_gal=int(wall_gal + ceil_gal),
        total_gal=total_gal,
        materials_usd=materials_usd,
        doors_unspecified=unspecified,
        wall_price=wall_p,
        ceil_price=ceil_p,
        trim_price=trim_p,
        wall_price_src=wall_src,
        ceil_price_src=ceil_src,
        trim_price_src=trim_src,
    )


def split_wall_ceil_cans(gallons: int) -> tuple[int, int]:
    """(5-gal buckets, 1-gal cans). Use 5-gal when gallons >= 5."""
    n = max(0, int(gallons))
    if n >= 5:
        return n // 5, n % 5
    return 0, n


def enamel_gallons(trim_gal: int, door_gal: float) -> int:
    return max(1, math.ceil(trim_gal + door_gal)) if (trim_gal or door_gal) else 0


def kit_usd(*, wall_gal: float = 0, ceil_gal: float = 0, trim_gal: float = 0, door_gal: float = 0, pva_gal: float = 0) -> float:
    """The small kit when trim (baseboard / casing) is the only paint; the full kit with walls, ceilings, doors or primer."""
    only_trim = trim_gal and not (wall_gal or ceil_gal or door_gal or pva_gal)
    return KIT_SMALL_USD if only_trim else KIT_USD


def materials_cost(
    *,
    wall_gal: float = 0,
    ceil_gal: float = 0,
    trim_and_door_gal: float = 0,
    pva_gal: float = 0,
    prices: dict | None = None,
    kit: float = KIT_USD,
) -> float:
    """Kit + gallons, then MATERIALS_MARKUP. Round cents. Missing SW → $N/gal."""
    wall_p, _ = sw_or_fallback(prices, "wall")
    ceil_p, _ = sw_or_fallback(prices, "ceil")
    trim_p, _ = sw_or_fallback(prices, "trim")
    cost = (
        kit
        + wall_gal * wall_p
        + ceil_gal * ceil_p
        + trim_and_door_gal * trim_p
        + primer_cost(pva_gal)
    )
    return round(cost * MATERIALS_MARKUP, 2)


def _price_bit(label: str, gal: float, price: float, src: str) -> str:
    tag = " fallback" if src == "fallback" else f" {src}"
    return f"{label} {gal:g} gal @ ${price:.2f}{tag}"


def _kit_of(m: PaintTakeoff) -> float:
    return kit_usd(wall_gal=m.wall_gal, ceil_gal=m.ceil_gal, trim_gal=m.trim_gal, door_gal=m.door_gal, pva_gal=m.pva_gal)


def materials_line_note(m: PaintTakeoff) -> str:
    """One-line shop note: SuperPaint / Promar / Kilz PVA. No markup wording."""
    parts = [f"Kit ${_kit_of(m):g}"]
    if m.wall_gal:
        parts.append(_price_bit(WALL_PRODUCT, m.wall_gal, m.wall_price, m.wall_price_src))
    if m.ceil_gal:
        parts.append(_price_bit(CEIL_PRODUCT, m.ceil_gal, m.ceil_price, m.ceil_price_src))
    gloss = m.trim_gal + m.door_gal
    if gloss:
        parts.append(_price_bit(TRIM_PRODUCT, gloss, m.trim_price, m.trim_price_src))
    if m.pva_gal:
        parts.append(
            f"{PRIMER_LABEL} {m.pva_gal} gal @ ${PRIMER_USD_PER_GAL:.2f} {PRIMER_SOURCE}"
        )
    return (
        f"{' + '.join(parts)}. "
        f"Coverage {int(WALL_CEIL_SF_PER_GAL)} sf/gal walls+ceil, "
        f"{int(TRIM_LF_PER_GAL)} lf/gal trim."
    )


def shop_list(m: PaintTakeoff) -> list[tuple[int, str, str]]:
    """Takeoff rows: (qty, name, note). 5-gal buckets when gallons >= 5. No framing."""
    rows: list[tuple[int, str, str]] = []
    specs = (
        (
            int(m.wall_gal),
            WALL_PRODUCT,
            f"Walls {m.wall_gal} gal. SW charge account. "
            f"{m.wall_price_src} ${m.wall_price:.2f}/gal.",
        ),
        (
            int(m.ceil_gal),
            CEIL_PRODUCT,
            f"Ceilings {m.ceil_gal} gal. SW charge account. "
            f"{m.ceil_price_src} ${m.ceil_price:.2f}/gal.",
        ),
        (
            enamel_gallons(m.trim_gal, m.door_gal),
            TRIM_PRODUCT,
            f"Trim {m.trim_gal} gal + doors {m.door_gal:g} gal. SW charge account. "
            f"{m.trim_price_src} ${m.trim_price:.2f}/gal.",
        ),
        (
            int(m.pva_gal),
            PRIMER_LABEL,
            f"New/bare drywall primer. Home Depot only. "
            f"${PRIMER_USD_PER_GAL:.2f}/gal ({PRIMER_HD_MODEL}). Not SW primer.",
        ),
    )
    for gal, name, note in specs:
        if gal <= 0:
            continue
        fives, ones = split_wall_ceil_cans(gal)
        if fives:
            rows.append((fives, f"{name} 5-gal", note))
        if ones:
            rows.append((ones, f"{name} 1-gal", note))
    rows.append((
        1,
        "Paint kit (tape, plastic, caulk, paper, sundries)",
        f"${_kit_of(m):g} kit. Markup {MATERIALS_MARKUP} on kit+gallons.",
    ))
    if m.exclude_note:
        rows.append((1, m.exclude_note, "Honor exclude — do not add that area."))
    return rows
