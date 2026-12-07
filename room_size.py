"""Parse room width x length from job text. Shared by labor estimator and takeoff."""
from __future__ import annotations

import re
from typing import Optional

# Feet: ascii ', Unicode right single ’, prime ′
# Inches: ascii ", right double ”, double prime ″
_FEET = r"['’′]"
_INCH = r'(?:["”″]|in(?:ch(?:es)?)?)'


def _feet_inches_to_ft(feet: str, inches: Optional[str] = None) -> float:
    """10'6\" → 10.5, 7' → 7.0."""
    total = float(feet)
    if inches:
        total += float(inches) / 12.0
    return round(total, 4)


def parse_ft_in_measure(text: str) -> Optional[float]:
    """One length in feet: 7'6\", 10.5', 90\", 108 in. Returns feet."""
    t = text or ""
    m = re.search(
        rf"(\d+(?:\.\d+)?)\s*{_FEET}\s*(\d+(?:\.\d+)?)\s*{_INCH}",
        t,
        re.I,
    )
    if m:
        return _feet_inches_to_ft(m.group(1), m.group(2))
    m = re.search(rf"(\d+(?:\.\d+)?)\s*{_FEET}(?!\s*\d)", t, re.I)
    if m:
        return _feet_inches_to_ft(m.group(1))
    m = re.search(
        rf"(\d+(?:\.\d+)?)\s*(?:in(?:ch(?:es)?)?|[\"”″])(?=\s|$|[^\w.])",
        t,
        re.I,
    )
    if m:
        return round(float(m.group(1)) / 12.0, 4)
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:ft|feet|foot)\b", t, re.I)
    if m:
        return float(m.group(1))
    return None


_TILE_FAMILY = r"(?:tiles?|subway|mosaic|pavers?|backsplash)"
_PRODUCT_WORD = r"(?:doors?|windows?|rugs?|mirrors?|panels?|sheets?|boards?|slabs?|shelf|shelves|tubs?|vanity|vanities|cabinets?|planks?)"


def size_names_a_product(a: str, b: str, after: str) -> bool:
    """An unmarked NxM is a product's size, never a room's: a door / window / mirror / shelf / tub / cabinet /
 plank right after it ("30x80 door", "24x36 mirror"; never "10x8 door opening", the opening's size), and
 any tile size with no foot marks (answer 7;, )."""
    try:
        fa, fb = float(a), float(b)
    except (TypeError, ValueError):
        return False
    # one room word may sit between ("the 24x36 bathroom mirror", review 2026-11-15, item 14)
    if re.match(rf"(?i)\s*(?:(?:bath(?:room)?|kitchen|bed\s*room|hall(?:way)?|closet|laundry|powder\s+room|entry)\s+)?{_PRODUCT_WORD}\b(?!\s+openings?\b)", after or ""):
        return True
    # (8:16 AM): "All tile sizes unless it's in proper footage format 12'x24'": any size
    # without foot marks next to tile is the tile's size (the caller only passes sizes with no foot marks).
    return bool(re.match(rf"(?i)\s*(?:[a-z]+\s+)?{_TILE_FAMILY}\b", after or ""))


def parse_room_ft(job: str, *, min_ft: float = 4.0) -> Optional[tuple[float, float]]:
    """Room width x length in feet. '34’ x 16’' and '34' x 16' are feet. 135\" x 126\" is inches.

 Mixed feet-inches (10'6\" x 12') become decimal feet (10.5 x 12).
 'by' is accepted as a joiner (9'6\" by 11'0\").
 """
    text = job or ""
    joiner = r"(?:[x×]|by)"
    # Mixed feet-inches on one or both sides. Inches digits require an inch mark
    # so "16'\\n2x4" never becomes 16'2".
    mixed = re.search(
        rf"(\d+(?:\.\d+)?)\s*{_FEET}(?:\s*(\d+(?:\.\d+)?)\s*{_INCH})?\s*{joiner}\s*"
        rf"(\d+(?:\.\d+)?)\s*{_FEET}(?:\s*(\d+(?:\.\d+)?)\s*{_INCH})?",
        text,
        re.I,
    )
    if mixed:
        width = _feet_inches_to_ft(mixed.group(1), mixed.group(2))
        length = _feet_inches_to_ft(mixed.group(3), mixed.group(4))
        if width >= min_ft and length >= min_ft:
            return round(width, 2), round(length, 2)
    # One side mixed feet-inches, other plain feet number: 10'6" x 12
    mixed_plain = re.search(
        rf"(\d+(?:\.\d+)?)\s*{_FEET}\s*(\d+(?:\.\d+)?)\s*{_INCH}\s*{joiner}\s*"
        rf"(\d+(?:\.\d+)?)\s*(?:{_FEET}|(?:ft|feet|foot)\b)?(?!\s*{_INCH})",
        text,
        re.I,
    )
    if mixed_plain:
        width = _feet_inches_to_ft(mixed_plain.group(1), mixed_plain.group(2))
        length = float(mixed_plain.group(3))
        if width >= min_ft and length >= min_ft:
            return round(width, 2), round(length, 2)
    inch = re.search(
        rf"(\d+(?:\.\d+)?)\s*{_INCH}\s*[x×]\s*(\d+(?:\.\d+)?)\s*{_INCH}?",
        text,
        re.I,
    )
    if inch:
        # Skip if this inch mark is the inches part of a feet-inches token (digit'N")
        start = inch.start()
        prefix = text[max(0, start - 4) : start]
        if not re.search(rf"\d\s*{_FEET}\s*$", prefix) and not re.match(rf"(?i)\s*(?:[a-z]+\s+)?{_TILE_FAMILY}\b", text[inch.end():inch.end() + 30]):
            # ('12"x24" tile' is the tile's size, )
            width = float(inch.group(1)) / 12.0
            length = float(inch.group(2)) / 12.0
            if width >= min_ft and length >= min_ft:
                return round(width, 2), round(length, 2)
    # Unmarked / foot-marked WxH — keep joiner as x/× only so "6 by 6 uppers"
    # never becomes a room. Feet-inches "by" is handled above.
    dim = re.search(
        rf"(\d+(?:\.\d+)?)\s*{_FEET}?\s*[x×]\s*(\d+(?:\.\d+)?)\s*{_FEET}?",
        text.lower(),
    )
    if not dim:
        return None
    span = dim.group(0)
    # An unmarked size right before a product is that product's size, never the room's
    # (size_names_a_product).
    if not re.search(_FEET, span) and size_names_a_product(dim.group(1), dim.group(2), text[dim.end():dim.end() + 30]):
        rest = parse_room_ft(text[dim.end():], min_ft=min_ft)
        return rest
    # Bare "96 x 25 in" is inches, not a 96×25 ft room.
    after = text[dim.end() : dim.end() + 8]
    if re.search(r"^\s*(?:in(?:ch(?:es)?)?|[\"”″])", after, re.I):
        width = float(dim.group(1)) / 12.0
        length = float(dim.group(2)) / 12.0
        if width >= min_ft and length >= min_ft:
            return round(width, 2), round(length, 2)
        return None
    # Unmarked WxH with no foot marks — only trust when both look like room feet
    # and not a cabinet/counter inch pair (e.g. 96 x 25).
    has_ft_mark = bool(re.search(_FEET, span))
    width = float(dim.group(1))
    length = float(dim.group(2))
    if not has_ft_mark:
        if width >= 80 and length >= 80:
            width, length = width / 12.0, length / 12.0
        elif max(width, length) > 40:
            # Likely item inches without a mark (96 x 25) — not a room.
            return None
    if min(width, length) < min_ft:
        return None
    if width >= 80 and length >= 80:
        width, length = width / 12.0, length / 12.0
    if width < min_ft or length < min_ft:
        return None
    return round(width, 2), round(length, 2)


# (Ed GO, Nov 22, 2026, 12:17 PM ET): "12x5 + 6x3 alcove" is one floor: the room plus its adjuncts. A piece joined
# by "+" / "plus" is added; one joined by "and" / "with" is added only when it is named as an alcove, nook, closet,
# bump-out, niche or landing (so "bedroom 12x12 and bath 5x8" stays two rooms). An adjunct may be smaller than a room
# (a 3 ft alcove), so it has its own 1 ft floor; the room itself keeps parse_room_ft's min_ft.
_ADJ_DIM = r"(\d+(?:\.\d+)?)\s*['’′]?\s*[x×]\s*(\d+(?:\.\d+)?)\s*['’′]?(?:\s*(?:ft|feet|foot)\b)?"
_ADJ_NAME = r"(?:alcove|nook|closet|bump[\s-]?out|niche|landing)"
_ADJ_MIN_FT = 1.0


def parse_room_area_sf(job: str, *, min_ft: float = 4.0) -> Optional[float]:
    """Room area in sf (width x length from parse_room_ft) plus any adjunct pieces joined to it. None with no room."""
    text = job or ""
    room = parse_room_ft(text, min_ft=min_ft)
    if not room:
        return None
    area = float(room[0]) * float(room[1])
    for match in re.finditer(_ADJ_DIM, text, re.I):
        a, b = float(match.group(1)), float(match.group(2))
        if {round(a, 2), round(b, 2)} != {round(room[0], 2), round(room[1], 2)}:
            continue
        # The room's own size: read the pieces chained right after it.
        pos = match.end()
        chain = re.compile(rf"\s*(\+|plus|and|with)\s*(?:an?\s+|the\s+)?{_ADJ_DIM}(\s*{_ADJ_NAME}\b)?", re.I)
        while True:
            piece = chain.match(text, pos)
            if not piece:
                break
            joiner = piece.group(1).lower()
            named = bool(piece.group(4))
            if joiner in ("and", "with") and not named:
                break
            w, l = float(piece.group(2)), float(piece.group(3))
            if w < _ADJ_MIN_FT or l < _ADJ_MIN_FT or max(w, l) > 40:
                break
            area += w * l
            pos = piece.end()
        break
    return round(area, 1)
