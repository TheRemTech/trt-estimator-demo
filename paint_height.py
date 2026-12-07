"""High-ceiling paint labor.

Ed: "when the text states a ceiling height above 8 ft, multiply the paint LABOR (measured paintable sf) by the factor
below. Materials scale only with area. Don't add any per-room % adders."

- Walls: 9 ft x1.08, 10 ft x1.15, 12-13 ft x1.25, 14 ft+ or two-story x1.32, vaulted / cathedral x1.32.
- Ceiling (only when the ceiling itself is painted): 9 ft x1.05, 10 ft x1.20, 12 ft+ flat x1.35, vaulted / cathedral
 x1.40.
- In-between heights use the tier at or below the height (11 ft uses the 10 ft tier).
- 8 ft or no height stated: no change.
- Staging: one line per job, $N / day, when any room is 12 ft+, vaulted / cathedral, a two-story foyer, or a
 stairwell paint job. 1 day unless days are stated. Not at 9-10 ft.
- The factor shows in the line's note ("walls, 10 ft ceilings x1.15").

The line's quantity stays the painted sf, so Paint & supplies still follows area only. No price lives here but the
factors; the staging price is the card row's.
"""

from __future__ import annotations

import re
from typing import Optional

import paint_materials

STAGING = "Staging / scaffold for high paint work (per day)"
WALL_TIERS = ((14.0, 1.32), (12.0, 1.25), (10.0, 1.15), (9.0, 1.08))      # at or above the height, highest first
CEILING_TIERS = ((12.0, 1.35), (10.0, 1.20), (9.0, 1.05))
VAULTED_WALLS = 1.32
VAULTED_CEILING = 1.40
TWO_STORY_WALLS = 1.32
STAGING_FROM_FT = 12.0

_VAULTED = paint_materials.SHAPE_VAULTED
_TWO_STORY = paint_materials.SHAPE_TWO_STORY          # a two-story space, never a two-story house
_STAIRWELL = re.compile(r"(?i)\bstair\s?wells?\b|\bstair\s+walls?\b|\bstairway\b")
_PAINT = re.compile(r"(?i)\b(?:re-?)?paint(?:ing|ed)?\b")
_COUNT = r"(\d{1,2}|one|two|three|four|five|six|seven)"
_DAYS = re.compile(rf"(?i)\b{_COUNT}\s*(?:-\s*)?days?\s+(?:of\s+)?(?:staging|scaffold(?:ing)?)\b"
                   rf"|\b(?:staging|scaffold(?:ing)?)\s+(?:for\s+|x\s*)?{_COUNT}\s*(?:-\s*)?days?\b")
_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7}


def _tier(height: float, tiers: tuple) -> float:
    for floor, factor in tiers:
        if height >= floor:
            return factor
    return 1.0


def read(job: str) -> dict:
    """What the text says about height: {"height": ft or None, "vaulted": bool, "two_story": bool}."""
    text = job or ""
    return {"height": paint_materials.stated_ceiling_height_ft(text),
            "vaulted": bool(_VAULTED.search(text)), "two_story": bool(_TWO_STORY.search(text))}


STAIRWELL_WALLS = 1.32   # a stairwell with no height stated takes the two-story wall factor


def _one_wall(seen: dict, height: Optional[float], stair: bool = False) -> tuple[float, str]:
    if seen["vaulted"]:
        return VAULTED_WALLS, "vaulted / cathedral, gable ends in the measured sf"
    if seen["two_story"]:
        return TWO_STORY_WALLS, "two-story"
    if stair and not height:
        return STAIRWELL_WALLS, "stairwell"
    factor = _tier(height, WALL_TIERS) if height else 1.0
    return factor, (f"{height:g} ft ceilings" if factor != 1.0 else "")


def _one_ceiling(seen: dict, height: Optional[float]) -> tuple[float, str]:
    if seen["vaulted"]:
        return VAULTED_CEILING, "vaulted / cathedral, sloped area"
    if seen["two_story"] and not (height and height >= CEILING_TIERS[0][0]):
        return CEILING_TIERS[0][1], "two-story"     # "A two-story painted ceiling is +35%."
    factor = _tier(height, CEILING_TIERS) if height else 1.0
    return factor, (f"{height:g} ft ceilings" if factor != 1.0 else "")


def parts(job: str) -> tuple[list, list]:
    """(wall parts, ceiling parts), each a list of (sf, factor, why): one a room, plus a named hall or stair wall.

 10:27 / 10:39 AM ET: "each room gets its own height factor"; a stated height, "vaulted" or "two-story"
 applies only to the room it is written with, and a room with none prices at 8 ft. The spaces, their areas and their
 heights are paint_materials.paint_spaces, the same ones the line's sf is added from."""
    walls, ceilings = [], []
    for space in paint_materials.paint_spaces(job or ""):
        walls.append((space["wall_sf"],) + _one_wall(space, space["stated"], space["stair"]))
        if space["ceil_sf"]:
            ceilings.append((space["ceil_sf"],) + _one_ceiling(space, space["stated"]))
    return walls, ceilings


def _blend(rows: list, fallback: tuple) -> tuple[float, str]:
    rows = [r for r in rows if r[0] > 0]
    if not rows:
        return fallback
    factors = {round(f, 4) for _, f, _ in rows}
    if len(factors) == 1:
        return rows[0][1], next((why for _, f, why in rows if why), "")
    area = sum(sf for sf, _, _ in rows)
    blended = sum(sf * f for sf, f, _ in rows) / area
    return blended, "by room: " + " + ".join(f"{sf:g} sf x{f:.2f}" for sf, f, _ in rows)


def wall_factor(job: str) -> tuple[float, str]:
    """(factor, why) for the wall paint labor line. (1.0, "") at 8 ft or with no height stated. With rooms at
 different heights the factor is the sf-weighted blend and the note lists each room."""
    seen = read(job)
    return _blend(parts(job)[0], _one_wall(seen, seen["height"]))


def ceiling_factor(job: str) -> tuple[float, str]:
    """(factor, why) for ceiling paint labor, used only on a ceiling line that is on the board."""
    seen = read(job)
    return _blend(parts(job)[1], _one_ceiling(seen, seen["height"]))


def staging_days(job: str) -> int:
    """Days of staging the job needs: 0 when none. One line a job, 1 day unless the text states days."""
    text = job or ""
    if not _PAINT.search(text):
        return 0
    seen = read(text)
    high = bool(seen["height"] and seen["height"] >= STAGING_FROM_FT)
    if not (high or seen["vaulted"] or seen["two_story"] or _STAIRWELL.search(text)):
        return 0
    stated = _DAYS.search(text)
    if stated:
        word = next(g for g in stated.groups() if g).lower()
        return max(1, int(word) if word.isdigit() else _WORDS.get(word, 1))
    return 1


def _kind(description: object) -> str:
    desc = str(description or "").strip().lower()
    if desc.startswith("paint interior walls"):
        return "walls"
    if desc.startswith("paint ceiling"):
        return "ceiling"
    return ""


def scale_rows(job: str, rows: list) -> list:
    """The board with wall and ceiling paint labor multiplied for a stated height. Quantity is untouched.

 Safe to run again on its own output: a line is marked with the factor and the unit price it produced, and is left
 alone while it still carries that price."""
    out = []
    for row in rows or []:
        kind = _kind((row or {}).get("description"))
        if not kind or not isinstance(row, dict):
            out.append(row)
            continue
        factor, why = (wall_factor if kind == "walls" else ceiling_factor)(job)
        unit = float(row.get("unit_price") or 0)
        done = row.get("height_factor")
        if done and abs(float(row.get("height_unit_price") or 0) - unit) < 1e-9:
            if abs(float(done) - factor) < 1e-9:
                out.append(row)
                continue
            unit = float(row.get("height_base_unit_price") or unit)   # the text's height changed: start from the card price
        if factor == 1.0 or unit <= 0:
            clean = {k: v for k, v in row.items() if not k.startswith("height_")}
            if done:
                clean["unit_price"] = unit
                clean["total"] = round(float(row.get("quantity") or 0) * unit, 2)
                clean["notes"] = _without_note(str(row.get("notes") or ""))
            out.append(clean)
            continue
        new = dict(row)
        scaled = round(unit * factor, 6)
        new["unit_price"] = scaled
        new["total"] = round(float(row.get("quantity") or 0) * unit * factor, 2)
        new["height_factor"] = factor
        new["height_base_unit_price"] = unit
        new["height_unit_price"] = scaled
        note = f"{kind}, {why}" + ("" if why.startswith("by room") else f" x{factor:.2f}")
        base = _without_note(str(row.get("notes") or ""))
        new["notes"] = f"{base} · {note}" if base else note
        out.append(new)
    return out


_NOTE = re.compile(r"(?:\s*·\s*)?(?:walls|ceiling), [^·]*?x\d\.\d\d\s*$")


def _without_note(notes: str) -> str:
    return _NOTE.sub("", notes or "").strip()
