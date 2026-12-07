"""Official IRS business standard mileage rates, by date.

Business use only. A date that is not listed has no rate. Nothing here
is a guess. The mileage log still wins when a rate was saved for that date.

Sources, from the IRS standard mileage rates page:
- 2024, 67 cents. IR-2023-239.
- 2025, 70 cents. IR-2024-312.
- 2026 January 1 through June 30, 72.5 cents. IR-2025-128.
- 2026 July 1 through December 31, 76 cents. IR-2026-29
 (Announcement 2026-11, effective July 1, 2026).
"""

from __future__ import annotations

from decimal import Decimal

# Thousandths of a dollar per mile. 670 is 67 cents. 725 is 72.5 cents.
_BUSINESS = (
    ("2024-01-01", "2024-12-31", 670),
    ("2025-01-01", "2025-12-31", 700),
    ("2026-01-01", "2026-06-30", 725),
    ("2026-07-01", "2026-12-31", 760),
)


def business_rate_on(when: object) -> str:
    """Dollars per mile for that date, or blank when the IRS table has no rate."""
    iso = str(when or "")[:10]
    if len(iso) != 10 or iso[4] != "-" or iso[7] != "-":
        return ""
    for start, end, thousandths in _BUSINESS:
        if start <= iso <= end:
            amount = (Decimal(thousandths) / Decimal(1000)).quantize(Decimal("0.001"))
            return f"{amount:.3f}"
    return ""
