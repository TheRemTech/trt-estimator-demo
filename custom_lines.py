"""Blank estimate and custom one-off lines (Ed, Nov 21, 2026, 6:02 PM ET, ).

Ed OK'd the pricing rule: a board may hold custom (hand-priced) lines next to formula lines. The sell total is the
formula lines (card, then the ±2% nudge if used) plus the exact totals Ed typed. Custom lines never go through Qwen, the
rate card, the nudge or the materials markup.

This module holds the rules, with no Streamlit and no engine:
- What a press of the Build button with a blank scope (spaces ignored) does. The server decides from the submitted
 text, never from the button's label.
- A custom line: price_override (the existing hand-price flag) plus custom_line and a stable id. It must be above $N;
 a typed total stays exact. "Hand price" is a board tag only, never written into the line.
- A later scoped Build keeps custom lines by id, next to the new formula lines, and says so.
- Create estimate needs a priced line, and on a blank estimate (no formula lines) a Job name too (a separate box,
 never a scope). Ed, Nov 21, 7:03 PM ET: "Make Job name required only on blank estimates."
"""
from __future__ import annotations

import uuid
from decimal import Decimal, InvalidOperation
from typing import Optional

from money import money, sum_line_totals

BUILD_LABEL = "Build estimate"
BLANK_LABEL = "Start blank estimate"
BLANK_NOTE = "add your own lines and prices."
BOARD_KEPT = "Scope is blank, board kept"
PHONE_BLANK = "Blank estimates start on the computer."
STARTED = "Blank estimate started. Add your own lines and prices below."
HAND_TAG = "Hand price"
JOB_NAME_MISSING = "Type a Job name first, then Create estimate."
DESC_PROBLEM = "Type a description for the line."
QTY_PROBLEM = "Quantity must be above 0."
PRICE_PROBLEM = "Price must be above $0.00. No $0 or negative lines."
NUMBER_PROBLEM = "{field} must be a number, like 2 or 1.5 or 19.99."
DEFAULT_UNIT = "each"
BUILD_MODE = "custom"


def is_blank_scope(text: object) -> bool:
    """A blank press: nothing but spaces in the submitted scope text."""
    return not str(text or "").strip()


def blank_press(*, on_phone: bool, board_items: Optional[list], shop_rows: Optional[list] = None) -> str:
    """What a blank press does: "phone" (say so, change nothing), "keep" (a board with lines, or with Shop rows Ed
 added by hand, stays) or "start"."""
    if on_phone:
        return "phone"
    if [row for row in (board_items or []) if isinstance(row, dict)]:
        return "keep"
    if [row for row in (shop_rows or []) if isinstance(row, dict)]:
        return "keep"                    # ET review of a79d7fc: a second blank press must not wipe hand Shop rows
    return "start"


def new_line_id() -> str:
    return "cl-" + uuid.uuid4().hex[:12]


def is_custom(row: object) -> bool:
    return isinstance(row, dict) and row.get("custom_line") is True


def board_tag(row: object) -> str:
    """The tag the board shows next to a custom line. Never printed, never stored in the line."""
    return HAND_TAG if is_custom(row) else ""


def _decimal(value: object) -> Optional[Decimal]:
    if value is None or isinstance(value, bool) or str(value).strip() == "":
        return None
    try:
        number = Decimal(str(value).strip().replace("$", "").replace(",", ""))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None     #: typed text can say "nan" or "inf"


def unreadable_number(fields: dict) -> str:
    """: the quantity and price boxes take typed text. The first box whose text is not a number, as the
 problem to show ("" when every box is blank or a number)."""
    for name, text in fields.items():
        if str(text or "").strip() and _decimal(text) is None:
            return NUMBER_PROBLEM.format(field=name)
    return ""


def make_line(description: object, quantity: object, *, unit_price: object = None, total: object = None,
              unit: object = DEFAULT_UNIT, line_id: Optional[str] = None) -> tuple[Optional[dict], str]:
    """(line, "") or (None, why). ``total`` wins over ``unit_price`` when both are given (Ed typed the line total)."""
    desc = " ".join(str(description or "").split())
    if not desc:
        return None, DESC_PROBLEM
    qty = _decimal(quantity)
    if qty is None or qty <= 0:
        return None, QTY_PROBLEM
    typed_total = money(_decimal(total)) if _decimal(total) is not None else None
    typed_unit = money(_decimal(unit_price)) if _decimal(unit_price) is not None else None
    if typed_total is not None:
        if typed_total <= 0:
            return None, PRICE_PROBLEM
        line_total = typed_total                       #: the typed total stays exact
        try:
            each = money(typed_total / qty)
        except (InvalidOperation, ZeroDivisionError):
            return None, PRICE_PROBLEM
        if each is None or each < 0:
            return None, PRICE_PROBLEM
    elif typed_unit is not None:
        if typed_unit <= 0:
            return None, PRICE_PROBLEM
        each = typed_unit
        try:
            line_total = money(typed_unit * qty)
        except InvalidOperation:
            return None, PRICE_PROBLEM
        if line_total is None or line_total <= 0:
            return None, PRICE_PROBLEM
    else:
        return None, PRICE_PROBLEM
    return {
        "id": line_id or new_line_id(),
        "description": desc,
        "quantity": float(qty),
        "unit": " ".join(str(unit or "").split()) or DEFAULT_UNIT,
        "unit_price": float(each),
        "total": float(line_total),
        "notes": "",
        "price_override": True,
        "custom_line": True,
    }, ""


def remove(rows: Optional[list], line_id: object) -> list:
    """The board without the custom line that has this id. Nothing else moves."""
    key = str(line_id or "")
    return [row for row in (rows or []) if not (is_custom(row) and str(row.get("id") or "") == key)]


def for_reapply(prior: Optional[list]) -> list:
    """The prior lines the Build's reapply step may see. Custom lines are left out: they are kept by id (``keep``), so
 a card line with the same words is never repriced by them."""
    return [row for row in (prior or []) if not is_custom(row)]


def keep(rebuilt: Optional[list], prior: Optional[list]) -> tuple[list, int]:
    """(board, how many custom lines were carried over). Prior custom lines not on the new board (by id) are added
 after the new formula lines, unchanged."""
    rows = [dict(row) for row in (rebuilt or []) if isinstance(row, dict)]
    have = {str(row.get("id")) for row in rows if is_custom(row)}
    kept = 0
    for row in prior or []:
        if is_custom(row) and str(row.get("id")) not in have:
            rows.append(dict(row))
            have.add(str(row.get("id")))
            kept += 1
    return rows, kept


def kept_message(count: int) -> str:
    if count <= 0:
        return ""
    return f"{count} custom line{'' if count == 1 else 's'} kept, check for doubles"


def empty_sheet(*, customer_name: str, customer_address: str, customer_phone: str, customer_notes: str,
                job_name: str) -> dict:
    """The board a desk blank press opens: no lines, the customer kept, marked as a custom board."""
    return {
        "customer_name": customer_name or "",
        "customer_address": customer_address or "",
        "customer_phone": customer_phone or "",
        "job": "",
        "job_name": " ".join(str(job_name or "").split()),
        "items_formula": [],
        "items_index": None,
        "avg_formula": 0,
        "avg_index": None,
        "avg_blended": None,
        "customer_notes": customer_notes or "",
        "materials_rows": [],
        "materials_holds": [],
        "build_mode": BUILD_MODE,
        "blank_started": True,
    }


def with_lines(sheet: dict, rows: list) -> dict:
    """``sheet`` with these lines and its totals figured again (line totals added, half-up once)."""
    out = dict(sheet or {})
    out["items_formula"] = [dict(row) for row in rows or [] if isinstance(row, dict)]
    total = sum_line_totals(out["items_formula"]) if out["items_formula"] else 0
    out["avg_formula"] = total
    out["avg_blended"] = total if out["items_formula"] else None
    return out


def has_custom(rows: Optional[list]) -> bool:
    return any(is_custom(row) for row in rows or [])


def _is_hold(row: object) -> bool:
    return isinstance(row, dict) and str(row.get("description") or "").upper().startswith("HOLD")


def has_priced_lines(items: Optional[list]) -> bool:
    """ /: True when the board holds at least one priced (non-HOLD) line above $N."""
    rows = [row for row in (items or []) if isinstance(row, dict) and str(row.get("description") or "").strip()]
    if not rows or all(_is_hold(row) for row in rows):
        return False
    return sum_line_totals(rows) > 0


def has_formula(rows: Optional[list]) -> bool:
    """A line the Build made (a card line, even one Ed re-priced): any priced line that is not a custom line. The $N
 Minimum job charge line is not one (a blank estimate with hand lines now carries it, and still needs a
 Job name), and a $N HOLD row is not one."""
    from job_minimum import is_minimum_row

    return any(
        isinstance(row, dict) and not is_custom(row) and not is_minimum_row(row) and not _is_hold(row)
        for row in rows or []
    )


def should_keep_prior_board(formula_rows: Optional[list], prior_items: Optional[list]) -> bool:
    """Keep a prior custom-line board when a scoped Build returns no priced formula lines (empty or HOLD-only)."""
    return (not has_formula(formula_rows)) and has_custom(prior_items)


def needs_job_name(items: Optional[list], *, blank_started: bool = False) -> bool:
    """Ed, Nov 21, 7:03 PM ET: "Make Job name required only on blank estimates." The rule: a board with no formula lines
 that was started blank or holds custom lines only. A scoped Build has formula lines, so it (and a reopened old
 estimate) never needs one; a blank start that later gets a scoped Build has formula lines and stops needing one."""
    return not has_formula(items) and (bool(blank_started) or has_custom(items))


def create_block(items: Optional[list], *, built_job: str, scope_now: str, job_name: str,
                 blank_started: bool = False) -> str:
    """Why Create estimate stays off, or "". The Job name on a blank estimate (needs_job_name); then the existing
 empty / HOLD-only / changed-scope rules. On a board with custom lines a blank scope box is not a change (the scope
 box is for Builds only)."""
    from pricing_engine import create_estimate_block_reason

    if needs_job_name(items, blank_started=blank_started) and not " ".join(str(job_name or "").split()):
        return JOB_NAME_MISSING
    scope = str(scope_now or "")
    if has_custom(items) and is_blank_scope(scope):
        scope = str(built_job or "")
    reason = create_estimate_block_reason(items, str(built_job or ""), scope) or ""
    if reason:
        return reason
    if sum_line_totals(items) <= 0 or any(is_custom(row) and sum_line_totals([row]) <= 0 for row in (items or [])):
        return PRICE_PROBLEM
    return ""
