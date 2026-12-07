"""Finance views start on this day. Older rows stay in the files.

CRM rows (customers, notes, tasks, status, leads, history) do not use this.
Nothing here deletes or rewrites a book, a log, or a ledger.
"""

from __future__ import annotations

from datetime import date


FINANCE_START = "2026-01-01"


def finance_year() -> int:
    return int(FINANCE_START[:4])


def finance_scope_note() -> str:
    """One sentence for pages that start in the finance year."""
    return f"Shows {finance_year()} and later."


def finance_day(value: object) -> str:
    """YYYY-MM-DD when the value starts with a real date. Otherwise blank."""
    text = str(value or "").strip()[:10]
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return ""


def finance_visible(value: object) -> bool:
    """A dated finance row shows only on or after FINANCE_START.

 A row with no date stays visible. This does not decide CRM rows.
 """
    day = finance_day(value)
    if not day:
        return True
    return day >= FINANCE_START
