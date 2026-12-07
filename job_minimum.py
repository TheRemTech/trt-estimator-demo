"""Job minimum for a bid job.

Ed: "$N is good for a one day job such as painting a bathroom." and "I'd like it to default for bid jobs." The measured
lines stay as priced; when a bid job's labor is under the minimum, one line, Minimum job charge, makes up the difference.

A service call is never a bid job: Ed's service call ($N first hour, $N per hour after) is for no-bid jobs done on the
spot and is left exactly as it is. A board with nothing priced (a HOLD, or empty) gets no minimum either.

 , Ed card: "Hand lines count toward the $N minimum: total is the larger of $N or
everything added up." A custom line Ed typed by hand keeps its exact total (it still skips the nudge and the markup) and
counts toward the minimum as labor, whatever its words say; the minimum line makes up only what is still short, and goes
away once the hand lines carry the job past $N. Before this, any hand line took the minimum line off, so a $N toilet
plus a $N hand line billed $N with the box still checked.

The line is added on the quote, beside the nudge. The pricing engine and its totals do not know about it.
"""

from __future__ import annotations

import re

DEFAULT_USD = 250.0
LINE = "Minimum job charge"
FLAG = "job_minimum"

_MATERIAL_RE = re.compile(r"paint\s*&\s*supplies|paint\s+materials|\(materials\)|\bmaterials\b", re.I)


def is_minimum_row(row: dict) -> bool:
    return bool((row or {}).get(FLAG)) or str((row or {}).get("description") or "").strip() == LINE


def _is_hold(row: dict) -> bool:
    return str((row or {}).get("description") or "").upper().startswith("HOLD")


def _is_material(row: dict) -> bool:
    row = row or {}
    return row.get("material") is True or str(row.get("kind") or "") == "material" or bool(
        _MATERIAL_RE.search(str(row.get("description") or "")))


def _is_service_call(row: dict) -> bool:
    return str((row or {}).get("description") or "").lower().startswith(("service call", "emergency service call"))


def _is_custom(row: dict) -> bool:
    return (row or {}).get("custom_line") is True


def without(items: list) -> list:
    return [dict(r) for r in (items or []) if not is_minimum_row(r)]


def labor_total(items: list) -> float:
    """Labor on the board: every priced line that is not materials, a HOLD or the minimum line itself. A hand-typed
 custom line always counts (Ed ), even when its words read like materials."""
    total = 0.0
    for row in items or []:
        if is_minimum_row(row):
            continue
        if not _is_custom(row) and (_is_hold(row) or _is_material(row)):
            continue
        try:
            total += float(row.get("total") or 0)
        except (TypeError, ValueError):
            continue
    return round(total, 2)


def is_bid_job(items: list) -> bool:
    """A priced board that is not a service call."""
    rows = [r for r in (items or []) if not is_minimum_row(r)]
    if any(_is_service_call(r) for r in rows):
        return False
    return labor_total(rows) > 0


def apply(items: list, *, on: bool = True, minimum: float = DEFAULT_USD) -> list:
    """The board with the minimum line put on, updated, or taken off. Never changes another line."""
    rows = without(items)
    if not on or not is_bid_job(rows):
        return rows
    short = round(float(minimum) - labor_total(rows), 2)
    if short <= 0:
        return rows
    return rows + [{
        "description": LINE,
        "quantity": 1,
        "unit": "each",
        "unit_price": short,
        "total": short,
        "notes": f"Bid job minimum ${float(minimum):,.0f} of labor: the lines total ${labor_total(rows):,.2f}.",
        FLAG: True,
    }]
