"""Typed invoice lines for desk Money > New invoice.

The New invoice screen took job words and one amount. These helpers turn the rows typed in its line editor
(description, quantity, unit price) into the ``line_items`` create_standalone_invoice prints, and say what must
be fixed before a save. No pricing rule lives here: a line's total is quantity x unit price, to the cent.
"""
from __future__ import annotations

from money import money


def _number(value: object):
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def clean_invoice_lines(rows: list | None) -> tuple[list[dict], list[str]]:
    """(lines, warnings) from the editor rows.

 A blank row (no description and no price) is ignored. A row with a description needs a quantity above zero and
 a unit price above zero; a price with no description is a warning too. Lines with a warning are left out of
 ``lines``; the screen does not save while there is any warning.
 """
    lines: list[dict] = []
    warnings: list[str] = []
    for index, raw in enumerate(rows or [], start=1):
        row = raw if isinstance(raw, dict) else {}
        desc = " ".join(str(row.get("description") or "").split())
        qty = _number(row.get("quantity"))
        price = _number(row.get("unit_price"))
        if not desc and not price:
            continue  # blank row
        if not desc:
            warnings.append(f"Line {index} has a price but no description.")
            continue
        if qty is None:
            qty = 1.0
        if qty <= 0:
            warnings.append(f"Line {index} ({desc}) has a zero or negative quantity.")
            continue
        if price is None or price <= 0:
            warnings.append(f"Line {index} ({desc}) has a zero or negative price.")
            continue
        total = money(qty * price)
        lines.append({
            "description": desc,
            "quantity": int(qty) if float(qty).is_integer() else qty,
            "unit_price": float(money(price)),
            "total": float(total),
        })
    return lines, warnings


def lines_total(lines: list | None) -> float:
    """Sum of the line totals, to the cent."""
    total = money(0)
    for line in lines or []:
        got = money((line or {}).get("total"))
        if got is not None:
            total += got
    return float(total)


ZERO_AMOUNT_MESSAGE = ("Amount is $0.00. Enter the invoice amount, or pick a job with priced lines. "
                       "Nothing was saved.")


def amount_problem(amount: object) -> str:
    """ New invoice saved a $N invoice (T-1004) with no warning; it could take no payment
 and sat open on the job. A new invoice must be above $N. Returns the message, or "" when the amount is fine.
 The amount is checked to the cent (money), so $N is $N."""
    value = money(amount)
    if value is None or value <= 0:
        return ZERO_AMOUNT_MESSAGE
    return ""
