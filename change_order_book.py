"""Company-wide change-order ledger. Numbers never reuse, never go backward.

Path: <books_root>/_SYSTEM/change-order-book.json
Lock: change-order-book.lock (fcntl flock + atomic replace).
TEST* jobs never call allocate — callers must skip.
Approve / void / invoice-from-CO do not write close.txt.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from typing import Optional

from job_books import JobBooksError, books_root
from json_file import replace_json, with_file_lock

CO_STATUSES = ("draft", "approved", "invoiced", "void")
FIRST_CO = 1
LOCK_TIMEOUT_SEC = 15.0


def _system_dir(*, root: Optional[Path] = None) -> Path:
    base = root if root is not None else books_root(require=True)
    assert base is not None
    path = Path(base) / "_SYSTEM"
    path.mkdir(parents=True, exist_ok=True)
    return path


def book_path(*, root: Optional[Path] = None) -> Path:
    return _system_dir(root=root) / "change-order-book.json"


def lock_path(*, root: Optional[Path] = None) -> Path:
    return _system_dir(root=root) / "change-order-book.lock"


def _empty_book() -> dict:
    return {"next_co": FIRST_CO, "rows": []}


def _load_unlocked(path: Path) -> dict:
    if not path.is_file():
        return _empty_book()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as exc:
        raise JobBooksError(
            f"{path.name} is corrupt and was not changed. Restore the file before saving. ({exc})"
        ) from exc
    if not isinstance(raw, dict):
        raise JobBooksError(
            f"{path.name} is corrupt and was not changed. Restore the file before saving."
        )
    next_n = raw.get("next_co", FIRST_CO)
    try:
        next_n = int(next_n)
    except (TypeError, ValueError):
        next_n = FIRST_CO
    if next_n < FIRST_CO:
        next_n = FIRST_CO
    rows = raw.get("rows") if isinstance(raw.get("rows"), list) else []
    return {"next_co": next_n, "rows": list(rows)}


def _atomic_write(path: Path, payload: dict) -> None:
    replace_json(path, payload, backup=True)


def _with_lock(root: Optional[Path], fn):
    return with_file_lock(
        lock_path(root=root),
        fn,
        timeout=LOCK_TIMEOUT_SEC,
        busy="Change-order book is locked by another save — try again in a moment.",
    )


def read_book(*, root: Optional[Path] = None) -> dict:
    """Read ledger without allocating. Safe for UI list."""
    return _load_unlocked(book_path(root=root))


def list_rows(
    *,
    root: Optional[Path] = None,
    status: str = "all",
    job_key: str = "",
    year: object = None,
    search: str = "",
) -> list[dict]:
    rows = list(read_book(root=root).get("rows") or [])
    filt = str(status or "all").strip().casefold()
    if filt and filt != "all":
        rows = [r for r in rows if str(r.get("status") or "").casefold() == filt]
    key = str(job_key or "").strip()
    if key:
        rows = [r for r in rows if str(r.get("job_key") or "").strip() == key]
    if year not in (None, "", "all"):
        y = str(year).strip()
        rows = [r for r in rows if str(r.get("date") or "").startswith(y)]
    q = " ".join(str(search or "").split()).casefold()
    if q:
        rows = [
            r
            for r in rows
            if q
            in " ".join(
                str(r.get(k) or "")
                for k in (
                    "job_key",
                    "work",
                    "notes",
                    "number",
                    "description",
                    "base_estimate",
                    "estimate_quote",
                )
            ).casefold()
        ]
    rows.sort(key=lambda r: int(r.get("number") or 0), reverse=True)
    return rows


def allocate_change_order(
    *,
    job_key: str = "",
    work: str = "",
    amount: object = None,
    status: str = "draft",
    description: str = "",
    notes: str = "",
    base_estimate: str = "",
    estimate_quote: str = "",
    job_number: str = "",
    pdf_path: str = "",
    xlsx_path: str = "",
    co_date: object = None,
    root: Optional[Path] = None,
) -> dict:
    """Assign the next company change-order number and append a ledger row."""
    st = str(status or "draft").strip().casefold()
    if st not in CO_STATUSES:
        raise JobBooksError(f"Change-order status must be one of {', '.join(CO_STATUSES)}.")
    if co_date is None:
        day = date.today().isoformat()
    elif isinstance(co_date, datetime):
        day = co_date.date().isoformat()
    elif isinstance(co_date, date):
        day = co_date.isoformat()
    else:
        day = str(co_date).strip()[:10] or date.today().isoformat()
    try:
        amt = None if amount in (None, "") else round(float(amount), 2)
    except (TypeError, ValueError):
        amt = None

    def _do() -> dict:
        path = book_path(root=root)
        book = _load_unlocked(path)
        number = int(book["next_co"])
        if number < FIRST_CO:
            number = FIRST_CO
        used = {int(r.get("number") or 0) for r in book["rows"]}
        while number in used:
            number += 1
        row = {
            "number": number,
            "date": day,
            "job_key": str(job_key or "").strip(),
            "work": str(work or "").strip(),
            "amount": amt,
            "status": st,
            "description": str(description or "").strip(),
            "notes": str(notes or "").strip(),
            "base_estimate": str(base_estimate or "").strip(),
            "estimate_quote": str(estimate_quote or "").strip(),
            "job_number": str(job_number or "").strip(),
            "pdf_path": str(pdf_path or "").strip(),
            "xlsx_path": str(xlsx_path or "").strip(),
            "invoice_number": None,
            "invoice_path": "",
        }
        book["rows"].append(row)
        book["next_co"] = number + 1
        _atomic_write(path, book)
        return dict(row)

    return _with_lock(root, _do)


def update_row(
    number: int,
    *,
    status: Optional[str] = None,
    notes: Optional[str] = None,
    description: Optional[str] = None,
    pdf_path: Optional[str] = None,
    xlsx_path: Optional[str] = None,
    invoice_number: Optional[object] = None,
    invoice_path: Optional[str] = None,
    amount: Optional[object] = None,
    root: Optional[Path] = None,
) -> dict:
    """Update an existing ledger row. Void never frees the number."""
    n = int(number)

    def _do() -> dict:
        path = book_path(root=root)
        book = _load_unlocked(path)
        found = None
        for row in book["rows"]:
            if int(row.get("number") or 0) == n:
                found = row
                break
        if found is None:
            raise JobBooksError(f"Change order #{n} is not in the book.")
        if status is not None:
            st = str(status).strip().casefold()
            if st not in CO_STATUSES:
                raise JobBooksError(
                    f"Change-order status must be one of {', '.join(CO_STATUSES)}."
                )
            found["status"] = st
        if notes is not None:
            found["notes"] = str(notes).strip()
        if description is not None:
            found["description"] = str(description).strip()
        if pdf_path is not None:
            found["pdf_path"] = str(pdf_path).strip()
        if xlsx_path is not None:
            found["xlsx_path"] = str(xlsx_path).strip()
        if invoice_path is not None:
            found["invoice_path"] = str(invoice_path).strip()
        if invoice_number is not None:
            if invoice_number in ("", None):
                found["invoice_number"] = None
            else:
                found["invoice_number"] = int(invoice_number)
        if amount is not None:
            try:
                found["amount"] = None if amount == "" else round(float(amount), 2)
            except (TypeError, ValueError) as exc:
                raise JobBooksError("Change-order amount must be a number.") from exc
        _atomic_write(path, book)
        return dict(found)

    return _with_lock(root, _do)


def mark_approved(number: int, *, root: Optional[Path] = None) -> dict:
    row = get_row(number, root=root)
    if row and str(row.get("status") or "").casefold() == "void":
        raise JobBooksError(f"Change order #{int(number)} is void and cannot be approved.")
    if row and str(row.get("status") or "").casefold() == "invoiced":
        raise JobBooksError(f"Change order #{int(number)} is already invoiced.")
    return update_row(number, status="approved", root=root)


def mark_void(number: int, *, root: Optional[Path] = None) -> dict:
    """Void stays in the book; number is never reused."""
    row = get_row(number, root=root)
    if row and str(row.get("status") or "").casefold() == "invoiced":
        raise JobBooksError(
            f"Change order #{int(number)} is invoiced — void the invoice instead."
        )
    return update_row(number, status="void", root=root)


def mark_invoiced(
    number: int,
    *,
    invoice_number: object,
    invoice_path: str = "",
    root: Optional[Path] = None,
) -> dict:
    return update_row(
        number,
        status="invoiced",
        invoice_number=invoice_number,
        invoice_path=invoice_path,
        root=root,
    )


def get_row(number: int, *, root: Optional[Path] = None) -> Optional[dict]:
    n = int(number)
    for row in read_book(root=root).get("rows") or []:
        if int(row.get("number") or 0) == n:
            return dict(row)
    return None


def change_order_title(number: object) -> str:
    """Customer-facing spreadsheet/PDF title. No job key / job number."""
    try:
        n = int(number)
    except (TypeError, ValueError):
        return "Change Order"
    return f"Change Order #{n}"
