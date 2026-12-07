"""One materials markup percent on an estimate. It stays inside material prices.

A new estimate starts at 15%. The desk can set 0% through 25%. A hand-set
line price stays. The rate card is not written, and the percent is not printed.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from money import money

DEFAULT = 15
MIN_PERCENT = Decimal("0")
MAX_PERCENT = Decimal("25")
NATIVE = Decimal("15")
REFUSED = "Markup must be 0% to 25%."

_MATERIAL_RE = re.compile(
    r"paint\s*&\s*supplies|paint\s+materials|\(materials\)|\bmaterials\b",
    re.I,
)
_LABOR_RE = re.compile(r"\(labor\)", re.I)


def parse_percent(raw: object) -> tuple[Decimal | None, str]:
    """Return the percent, or the refusal sentence when it is outside 0% to 25%."""
    if raw is None or isinstance(raw, bool):
        return None, REFUSED
    if isinstance(raw, Decimal):
        got = raw
    elif isinstance(raw, (int, float)):
        got = Decimal(str(raw))
    else:
        text = str(raw).strip().replace(" ", "")
        if text.endswith("%"):
            text = text[:-1]
        if not text:
            return None, REFUSED
        try:
            got = Decimal(text)
        except (InvalidOperation, ValueError):
            return None, REFUSED
    if got < MIN_PERCENT or got > MAX_PERCENT:
        return None, REFUSED
    return got, ""


def store_percent(percent: Decimal) -> int | str:
    if percent == percent.to_integral_value():
        return int(percent)
    return format(percent, "f")


def format_percent(percent: object) -> str:
    got, message = parse_percent(percent)
    if message or got is None:
        return str(DEFAULT)
    return str(store_percent(got))


def stored_percent(sheet: dict | None) -> Decimal | None:
    if not isinstance(sheet, dict) or "materials_markup" not in sheet:
        return None
    got, message = parse_percent(sheet.get("materials_markup"))
    if message:
        return None
    return got


def is_material_line(row: dict | None) -> bool:
    """Paint & supplies and other material lines. A labor line stays labor."""
    if not isinstance(row, dict):
        return False
    if row.get("material") is True or str(row.get("kind") or "") == "material":
        return True
    desc = str(row.get("description") or "")
    if _LABOR_RE.search(desc) and not _MATERIAL_RE.search(desc):
        return False
    return bool(_MATERIAL_RE.search(desc))


def board_total(items: list | None) -> float:
    """Sum line totals, then half-up to cents once. Same rule as the desk total."""
    acc = Decimal("0")
    for row in items or []:
        raw = (row or {}).get("total") or 0
        try:
            acc += Decimal(str(raw).replace("$", "").replace(",", ""))
        except (InvalidOperation, ValueError):
            continue
    got = money(acc)
    return float(got) if got is not None else 0.0


def _factor(percent: Decimal) -> Decimal:
    return Decimal(1) + (percent / Decimal("100"))


def _qty(row: dict) -> Decimal:
    raw = row.get("quantity")
    if raw in (None, ""):
        return Decimal("0")
    try:
        return Decimal(str(raw).replace("$", "").replace(",", ""))
    except (InvalidOperation, ValueError):
        return Decimal("0")


def price_items(items: list | None, percent: object, *, from_percent: object | None = None) -> list:
    """Reprice material lines at ``percent``. Hand-set prices stay as they are.

 Prices already include ``from_percent`` (15% when the engine just built them).
 The pre-markup base is kept on the line so a later percent does not drift.
 Returning to 15% puts the engine cents back.
 """
    target, message = parse_percent(percent)
    if message or target is None:
        return [dict(row) for row in (items or []) if isinstance(row, dict)]
    origin, origin_message = parse_percent(NATIVE if from_percent is None else from_percent)
    if origin_message or origin is None:
        origin = NATIVE
    out = []
    for row in items or []:
        if not isinstance(row, dict):
            continue
        fresh = dict(row)
        if fresh.get("price_override") or not is_material_line(fresh):
            out.append(fresh)
            continue
        if target == origin:
            out.append(fresh)
            continue
        if target == NATIVE and fresh.get("material_native_unit") not in (None, ""):
            unit = money(fresh.get("material_native_unit"))
            total = money(unit * _qty(fresh)) if unit is not None else None
            if unit is not None:
                fresh["unit_price"] = float(unit)
            if total is not None:
                fresh["total"] = float(total)
            fresh.pop("material_base", None)
            fresh.pop("material_native_unit", None)
            fresh.pop("material_native_total", None)
            out.append(fresh)
            continue
        base_text = fresh.get("material_base")
        if base_text in (None, ""):
            unit_now = money(fresh.get("unit_price"))
            if unit_now is None:
                out.append(fresh)
                continue
            base = Decimal(unit_now) / _factor(origin)
            if origin == NATIVE:
                fresh["material_native_unit"] = float(unit_now)
            fresh["material_base"] = format(base, "f")
        else:
            base = Decimal(str(base_text))
        unit = money(base * _factor(target))
        total = money(unit * _qty(fresh)) if unit is not None else None
        if unit is not None:
            fresh["unit_price"] = float(unit)
        if total is not None:
            fresh["total"] = float(total)
        fresh["material_base"] = format(base, "f")
        out.append(fresh)
    return out


def _priced_option(option: dict, percent: object, origin: Decimal) -> dict:
    copied = dict(option)
    rows = price_items(option.get("items"), percent, from_percent=origin)
    copied["items"] = rows
    copied["total"] = board_total(rows)
    return copied


def apply_to_estimate(sheet: dict | None, percent: object, adjusted: dict | None = None) -> tuple[dict, dict | None]:
    """One percent on every option of this estimate. Other estimates are not passed in."""
    origin = stored_percent(sheet)
    if origin is None:
        origin = NATIVE
    fresh = dict(sheet or {})
    rows = price_items(fresh.get("items_formula"), percent, from_percent=origin)
    fresh["items_formula"] = rows
    fresh["avg_formula"] = board_total(rows)
    if fresh.get("avg_blended") is not None:
        fresh["avg_blended"] = fresh["avg_formula"]
    if fresh.get("options"):
        fresh["options"] = [
            _priced_option(opt, percent, origin) if isinstance(opt, dict) else opt
            for opt in fresh["options"]
        ]
    target, _message = parse_percent(percent)
    fresh["materials_markup"] = store_percent(target if target is not None else NATIVE)
    new_adj = None
    if isinstance(adjusted, dict) and adjusted.get("items"):
        new_adj = _priced_option(adjusted, percent, origin)
    return fresh, new_adj


def commit_percent(sheet: dict, raw: object, adjusted: dict | None = None) -> tuple[dict, dict | None, str]:
    """Save a percent in range. Anything outside 0% to 25% is not saved."""
    percent, message = parse_percent(raw)
    if message or percent is None:
        return sheet, adjusted, REFUSED
    updated, new_adj = apply_to_estimate(sheet, percent, adjusted)
    return updated, new_adj, ""
