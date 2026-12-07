"""One money helper. Decimal, half-up, two decimal places."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Optional

_CENTS = Decimal("0.01")


def money(value: object) -> Optional[Decimal]:
    """Quantize to cents, half-up. ``None`` when the value is not a number.

 ``round(2.675, 2)`` is 2.67. ``money("2.675")`` is ``Decimal("2.68")``.
 """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        dec = value
    else:
        text = str(value).strip().replace("$", "").replace(",", "")
        if text == "":
            return None
        try:
            dec = Decimal(text)
        except (InvalidOperation, ValueError):
            return None
    if not dec.is_finite():
        return None
    try:
        return dec.quantize(_CENTS, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return None


def sum_line_totals(items) -> float:
    """Sum line totals, then half-up to cents once.

 This is the only line-total sum. ``money`` does the rounding.
 """
    acc = Decimal("0")
    for row in items or []:
        raw = (row or {}).get("total") or 0
        text = str(raw).strip().replace("$", "").replace(",", "")
        if text == "":
            continue
        try:
            amount = Decimal(text)
        except (InvalidOperation, ValueError):
            continue
        if not amount.is_finite():
            continue
        try:
            acc += amount
        except InvalidOperation:
            continue
    got = money(acc)
    return float(got) if got is not None else 0.0
