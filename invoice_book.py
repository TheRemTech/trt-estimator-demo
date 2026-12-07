"""Company-wide invoice ledger. Numbers never reuse, never go backward.

Path: <books_root>/_SYSTEM/invoice-book.json
Lock: invoice-book.lock (fcntl flock + atomic replace).
TEST* jobs never call allocate — callers must skip.

The invoice book is the source of truth for paid (status, amount_paid,
paid_date, paid_method, and processing_fee when a card fee was kept).
mark_paid writes that job's close.txt ``paid`` field: ``.bak`` first, then
a temp file, fsync, and os.replace. record_payment does the same write when
the payment brings the invoice to paid in full. A partial payment does not.
processing_fee is the card fee kept on this invoice. It is not added to
close.txt ``paid``. This module never reads or writes a GnuCash file.
GnuCash posting stays in the monthly close.

A check pickup is a to-do stored on the invoice (``check_pickup``). It is
not a payment. ``set_check_pickup`` and ``cancel_check_pickup`` do not write
close.txt and do not post GnuCash. ``record_payment`` with method check
drops the to-do. Cash, Venmo, and every other method leave it in place.
"""

from __future__ import annotations

import json
import os
import sys
import uuid
from datetime import date, datetime
from pathlib import Path
from typing import Optional

import payment_detail
from finance_start import finance_visible
from job_books import JobBooksError, books_root
from json_file import replace_json, with_file_lock


class ClosePaidSyncError(JobBooksError):
    """The invoice book is already saved. close.txt was not updated."""


def note_close_sync_error(where: str, exc: BaseException) -> None:
    """Log a close.txt miss after the invoice book was already saved.

 mark_void still raises ClosePaidSyncError for the desk Void button.
 Callers that must finish another job (a change-order settle, a failed
 card link, or a failed invoice-file save) call this and keep going.
 """
    print(f"{where}: {exc}", file=sys.stderr)


INVOICE_TYPES = ("deposit", "progress", "final", "service", "extra", "change")
INVOICE_STATUSES = ("open", "paid", "void", "refunded", "partially refunded")
# Stored on the invoice only. Recording a payment does not post GnuCash.
# Venmo, Zelle, Cash App, and Apple Cash are their own methods.
PAYMENT_METHODS = (
    "check",
    "cash",
    "card",
    "ach",
    "other",
    "venmo",
    "zelle",
    "cash_app",
    "apple_cash",
    "wallet",
)
PAYMENT_METHOD_LABELS = {
    "venmo": "Venmo",
    "zelle": "Zelle",
    "cash_app": "Cash App",
    "apple_cash": "Apple Cash",
}
# Who and where on a check pickup. The planned date is separate and required.
CHECK_PICKUP_TEXT_MAX = 80
AGING_BUCKETS = ("current", "30", "60", "90")
OVERDUE_BUCKETS = ("30", "60", "90")
FIRST_INVOICE = 1001
LOCK_TIMEOUT_SEC = 15.0
LIVE_PAY_FIELDS = (
    "pay_link_card_live",
    "pay_link_ach_live",
    "pay_link_card_id_live",
    "pay_link_ach_id_live",
    "pay_link_card_expires_live",
    "pay_link_amount_live",
    "pay_link_fee_live",
    "pay_link_off_failed_live",
    "pay_link_setup_intent_live",
    "pay_link_known_charges_live",
    "stripe_customer_id_live",
)


def payment_method_label(method: object) -> str:
    """Desk label. check, cash, card, ach, and other stay as stored."""
    key = str(method or "").strip().casefold()
    return PAYMENT_METHOD_LABELS.get(key, key)


def _system_dir(*, root: Optional[Path] = None) -> Path:
    base = root if root is not None else books_root(require=True)
    assert base is not None
    path = Path(base) / "_SYSTEM"
    path.mkdir(parents=True, exist_ok=True)
    return path


def book_path(*, root: Optional[Path] = None) -> Path:
    return _system_dir(root=root) / "invoice-book.json"


def lock_path(*, root: Optional[Path] = None) -> Path:
    return _system_dir(root=root) / "invoice-book.lock"


def test_book_path(*, root: Optional[Path] = None) -> Path:
    return _system_dir(root=root) / "invoice-book-test.json"


def test_lock_path(*, root: Optional[Path] = None) -> Path:
    return _system_dir(root=root) / "invoice-book-test.lock"


def test_books_root(*, create: bool = True) -> Path:
    """TEST-only books root: <TEST root>/estimator/books.

 A TEST invoice made on desk Money > New invoice gets its T- row in this root's
 ``_SYSTEM/invoice-book-test.json`` and its close.txt in this root's job folder. It is
 never the company books folder, and no company invoice-book.json lives in it.
 """
    from test_paths import test_root

    path = test_root() / "estimator" / "books"
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


def is_test_books_root(root: object) -> bool:
    """True when ``root`` is the TEST-only books root."""
    if root in (None, ""):
        return False
    try:
        return Path(str(root)).resolve() == test_books_root(create=False).resolve()
    except OSError:
        return False


def _test_root_book_file() -> Path:
    """The TEST-only book file. Built here so a read never creates a folder."""
    return test_books_root(create=False) / "_SYSTEM" / "invoice-book-test.json"


def list_test_root_rows(**filters) -> list[dict]:
    """T- rows of the TEST-only book, newest first. Empty when that book does not exist."""
    if not _test_root_book_file().is_file():
        return []
    return list_rows(root=test_books_root(create=False), **filters)


def _series_root(parsed: payment_detail.InvoiceNumber, root: Optional[Path]) -> Optional[Path]:
    """The books root that holds this number.

 A T- number that is not in the given root's TEST book is looked up in the TEST-only
 book under the TEST root. Company numbers and every other case keep ``root``.
 """
    if parsed.series != "test" or is_test_books_root(root):
        return root
    try:
        base = Path(root) if root is not None else books_root(require=False)
        if base is not None:
            here = Path(base) / "_SYSTEM" / "invoice-book-test.json"
            if here.is_file() and _find_numbered(_load_unlocked(here), parsed) is not None:
                return root
        there = _test_root_book_file()
        if there.is_file() and _find_numbered(_load_unlocked(there), parsed) is not None:
            return test_books_root(create=False)
    except (OSError, JobBooksError):
        return root
    return root


def parse_invoice_number(value: object) -> payment_detail.InvoiceNumber:
    try:
        return payment_detail.parse_invoice_number(value)
    except payment_detail.NumberError as exc:
        raise JobBooksError(str(exc)) from exc


def is_saved_number(value: object) -> bool:
    return payment_detail.is_saved_number(value)


def same_invoice_number(left: object, right: object) -> bool:
    try:
        a = parse_invoice_number(left)
        b = parse_invoice_number(right)
    except JobBooksError:
        return False
    return a.series == b.series and a.n == b.n


def parse_detail(raw: object, *, method: str = "", day: object = "", funding: str = "") -> payment_detail.PaymentDetail:
    return payment_detail.parse_detail(raw, method=method, day=day, funding=funding)


def detail_line(detail: payment_detail.PaymentDetail) -> str:
    return payment_detail.detail_line(detail)


def _empty_book() -> dict:
    return {"next_invoice": FIRST_INVOICE, "rows": []}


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
    next_n = raw.get("next_invoice", FIRST_INVOICE)
    try:
        next_n = int(next_n)
    except (TypeError, ValueError):
        next_n = FIRST_INVOICE
    if next_n < FIRST_INVOICE:
        next_n = FIRST_INVOICE
    rows = raw.get("rows") if isinstance(raw.get("rows"), list) else []
    book = {"next_invoice": next_n, "rows": list(rows)}
    pending = raw.get("pending_card_costs")
    if isinstance(pending, dict) and pending:
        book["pending_card_costs"] = pending
    return book


def _atomic_write(path: Path, payload: dict) -> None:
    replace_json(path, payload, backup=True)


def _with_lock(root: Optional[Path], fn):
    return with_file_lock(
        lock_path(root=root),
        fn,
        timeout=LOCK_TIMEOUT_SEC,
        busy="Invoice book is locked by another save — try again in a moment.",
    )


def read_book(*, root: Optional[Path] = None) -> dict:
    """Read ledger without allocating. Safe for UI list.

 In the TEST-only books root the ledger is that root's TEST book, so the
 close.txt and paid-off code that reads the book for a job sees its T- rows.
 """
    if is_test_books_root(root):
        return _load_unlocked(Path(str(root)) / "_SYSTEM" / "invoice-book-test.json")
    return _load_unlocked(book_path(root=root))


def list_rows(
    *,
    root: Optional[Path] = None,
    status: str = "all",
    inv_type: str = "all",
    year: object = None,
    search: str = "",
) -> list[dict]:
    rows = list(read_book(root=root).get("rows") or [])
    rows = [r for r in rows if finance_visible(r.get("date"))]
    filt = str(status or "all").strip().casefold()
    if filt and filt != "all":
        rows = [r for r in rows if str(r.get("status") or "").casefold() == filt]
    tfilt = str(inv_type or "all").strip().casefold()
    if tfilt and tfilt != "all":
        rows = [r for r in rows if str(r.get("type") or "").casefold() == tfilt]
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
                for k in ("job_key", "work", "notes", "number", "type", "sell")
            ).casefold()
        ]
    rows.sort(key=_number_order, reverse=True)
    return rows


def _number_order(row: dict) -> int:
    raw = row.get("number") if isinstance(row, dict) else None
    try:
        return int(raw or 0)
    except (TypeError, ValueError):
        pass
    try:
        return parse_invoice_number(raw).n  # T-1001 sorts as 1001
    except JobBooksError:
        return 0


def _row_is_test(row: dict) -> bool:
    from test_paths import job_is_test

    return job_is_test(
        row.get("job_key"),
        row.get("work"),
        row.get("customer_name"),
        row.get("customer"),
        row.get("name"),
    )


def _estimate_marks_test(root: Optional[Path], job_key: str, work: str, year: str) -> bool:
    from test_paths import job_is_test

    if root is None or not str(year or "").strip():
        return False
    try:
        import phone_job

        _base, folder = phone_job.locate_work_dir(
            job_key, year=year, work=work, root=str(root)
        )
        names = phone_job._names_in_work(folder)
    except Exception:
        return False
    return job_is_test(*names)


def _refuse_company_write_for_test(
    parsed: payment_detail.InvoiceNumber,
    row: dict,
    root: Optional[Path] = None,
) -> None:
    if parsed.series != "company":
        return
    year = str(row.get("date") or "")[:4]
    if _row_is_test(row) or _estimate_marks_test(
        root, str(row.get("job_key") or ""), str(row.get("work") or ""), year
    ):
        raise JobBooksError(
            "A TEST job cannot use a company invoice number. Nothing was written."
        )


def _find_numbered(book: dict, parsed: payment_detail.InvoiceNumber) -> Optional[dict]:
    for row in book.get("rows") or []:
        if not isinstance(row, dict):
            continue
        if same_invoice_number(row.get("number"), parsed.display if parsed.series == "test" else parsed.n):
            return row
    return None


def _with_series_lock(parsed: payment_detail.InvoiceNumber, root: Optional[Path], fn):
    if parsed.series == "test":
        return with_file_lock(
            test_lock_path(root=root),
            fn,
            timeout=LOCK_TIMEOUT_SEC,
            busy="Invoice book is locked by another save — try again in a moment.",
        )
    return _with_lock(root, fn)


def _series_book_path(parsed: payment_detail.InvoiceNumber, root: Optional[Path]) -> Path:
    if parsed.series == "test":
        return test_book_path(root=root)
    return book_path(root=root)


def _allocate_into_test_book(
    *,
    job_key: str,
    work: str,
    kind: str,
    amt: Optional[float],
    st: str,
    day: str,
    pdf_path: str,
    xlsx_path: str,
    notes: str,
    sell: str,
    estimate_quote: str,
    job_number: str,
    root: Optional[Path],
) -> dict:
    def _do() -> dict:
        path = test_book_path(root=root)
        book = _load_unlocked(path)
        number = _next_test_n(book, also_used=_other_test_numbers(root))
        row = {
            "number": f"T-{number}",
            "date": day,
            "job_key": str(job_key or "").strip(),
            "work": str(work or "").strip(),
            "type": kind,
            "amount": amt,
            "status": st,
            "pdf_path": str(pdf_path or "").strip(),
            "xlsx_path": str(xlsx_path or "").strip(),
            "notes": str(notes or "").strip(),
            "sell": str(sell or "").strip(),
            "estimate_quote": str(estimate_quote or "").strip(),
            "job_number": str(job_number or "").strip(),
            "amount_paid": 0.0 if st != "paid" else (amt if amt is not None else 0.0),
            "paid_date": day if st == "paid" else "",
            "paid_method": "",
        }
        book["rows"].append(row)
        book["next_invoice"] = number + 1
        _atomic_write(path, book)
        return dict(row)

    return with_file_lock(
        test_lock_path(root=root),
        _do,
        timeout=LOCK_TIMEOUT_SEC,
        busy="Invoice book is locked by another save — try again in a moment.",
    )


def _other_test_numbers(root: Optional[Path]) -> set[int]:
    """T- numbers in the configured books root's TEST book, for a save into the TEST-only root.

 A new #T-n in the TEST-only book then never repeats a T- number that book already
 handed out. Read only. Any other root, or a book that cannot be read, is an empty set.
 """
    if not is_test_books_root(root):
        return set()
    found: set[int] = set()
    try:
        base = books_root(require=False)
        path = Path(base) / "_SYSTEM" / "invoice-book-test.json" if base is not None else None
        if path is None or not path.is_file():
            return found
        for row in _load_unlocked(path).get("rows") or []:
            try:
                parsed = parse_invoice_number((row or {}).get("number"))
            except (JobBooksError, AttributeError):
                continue
            if parsed.series == "test":
                found.add(parsed.n)
    except (OSError, JobBooksError):
        return set()
    return found


def _next_test_n(book: dict, also_used: Optional[set] = None) -> int:
    number = int(book.get("next_invoice") or FIRST_INVOICE)
    if number < FIRST_INVOICE:
        number = FIRST_INVOICE
    used: set[int] = set(also_used or ())
    for row in book.get("rows") or []:
        if not isinstance(row, dict):
            continue
        try:
            parsed = parse_invoice_number(row.get("number"))
        except JobBooksError:
            continue
        if parsed.series == "test":
            used.add(parsed.n)
    while number in used:
        number += 1
    return number


def allocate_invoice(
    *,
    job_key: str = "",
    work: str = "",
    inv_type: str = "final",
    amount: object = None,
    status: str = "open",
    pdf_path: str = "",
    xlsx_path: str = "",
    notes: str = "",
    sell: str = "",
    estimate_quote: str = "",
    job_number: str = "",
    inv_date: object = None,
    customer: str = "",
    root: Optional[Path] = None,
) -> dict:
    """Assign the next company invoice number and append a ledger row.

 Deposit / progress / final each take a fresh number (no 1042-1).
 Void later keeps the number; callers must not re-allocate on open existing.
 """
    kind = str(inv_type or "final").strip().casefold()
    if kind not in INVOICE_TYPES:
        raise JobBooksError(f"Invoice type must be one of {', '.join(INVOICE_TYPES)}.")
    st = str(status or "open").strip().casefold()
    if st not in INVOICE_STATUSES:
        raise JobBooksError(f"Invoice status must be one of {', '.join(INVOICE_STATUSES)}.")
    if inv_date is None:
        day = date.today().isoformat()
    elif isinstance(inv_date, datetime):
        day = inv_date.date().isoformat()
    elif isinstance(inv_date, date):
        day = inv_date.isoformat()
    else:
        day = str(inv_date).strip()[:10] or date.today().isoformat()
    try:
        amt = None if amount in (None, "") else round(float(amount), 2)
    except (TypeError, ValueError):
        amt = None
    from test_paths import job_is_test

    if job_is_test(job_key, work, customer) or _estimate_marks_test(
        root, str(job_key or ""), str(work or ""), day[:4]
    ):
        test_saved = _allocate_into_test_book(
            job_key=job_key,
            work=work,
            kind=kind,
            amt=amt,
            st=st,
            day=day,
            pdf_path=pdf_path,
            xlsx_path=xlsx_path,
            notes=notes,
            sell=sell,
            estimate_quote=estimate_quote,
            job_number=job_number,
            root=root,
        )
        if is_test_books_root(root):
            # Same as a company save: a new open invoice reopens a paid-off TEST job.
            _reconcile_paid_close(test_saved, root=root)
        return test_saved

    def _do() -> dict:
        path = book_path(root=root)
        book = _load_unlocked(path)
        number = int(book["next_invoice"])
        if number < FIRST_INVOICE:
            number = FIRST_INVOICE
        used = {int(r.get("number") or 0) for r in book["rows"]}
        while number in used:
            number += 1
        row = {
            "number": number,
            "date": day,
            "job_key": str(job_key or "").strip(),
            "work": str(work or "").strip(),
            "type": kind,
            "amount": amt,
            "status": st,
            "pdf_path": str(pdf_path or "").strip(),
            "xlsx_path": str(xlsx_path or "").strip(),
            "notes": str(notes or "").strip(),
            "sell": str(sell or "").strip(),
            "estimate_quote": str(estimate_quote or "").strip(),
            "job_number": str(job_number or "").strip(),
            "amount_paid": 0.0 if st != "paid" else (amt if amt is not None else 0.0),
            "paid_date": day if st == "paid" else "",
            "paid_method": "",
        }
        book["rows"].append(row)
        book["next_invoice"] = number + 1
        _atomic_write(path, book)
        return dict(row)

    saved = _with_lock(root, _do)
    _reconcile_paid_close(saved, root=root)
    return saved


def job_ids_from_siblings(rows: list, *, job_key: str, work: str) -> tuple[str, str]:
    """Job number and estimate quote from another invoice on the same job.

 A change-order invoice has no estimate of its own, so it borrows the
 first non-blank job number and quote already stored for this job and
 work. Returns blanks when no sibling has them.
 """
    key = str(job_key or "").strip()
    slug = str(work or "").strip()
    job_number = ""
    quote = ""
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        if str(row.get("job_key") or "").strip() != key:
            continue
        if str(row.get("work") or "").strip() != slug:
            continue
        if not job_number:
            job_number = str(row.get("job_number") or "").strip()
        if not quote:
            quote = str(row.get("estimate_quote") or "").strip()
        if job_number and quote:
            break
    return job_number, quote


def row_job_number(row: dict, rows: list) -> str:
    """This invoice's job number, or its job's number when the row is blank."""
    own = str((row or {}).get("job_number") or "").strip()
    if own:
        return own
    return job_ids_from_siblings(
        rows, job_key=(row or {}).get("job_key"), work=(row or {}).get("work")
    )[0]


def ensure_change_invoice(
    *,
    job_key: str,
    work: str,
    amount: object,
    pdf_path: str,
    change_order_number: int,
    root: Optional[Path] = None,
) -> dict:
    """One change invoice for this change-order number.

 The lookup and the insert share the invoice-book lock. A second call
 returns the row already stored for that number.
 """
    from test_paths import job_is_test

    if job_is_test(job_key, work):
        raise JobBooksError("A TEST job does not get a change-order invoice.")
    co_n = int(change_order_number)
    try:
        amt = round(float(amount), 2)
    except (TypeError, ValueError) as exc:
        raise JobBooksError("Change invoice amount must be a number.") from exc
    if amt <= 0:
        raise JobBooksError("Change invoice amount must be more than zero.")
    day = date.today().isoformat()
    created = {"yes": False}

    def _do() -> dict:
        path = book_path(root=root)
        book = _load_unlocked(path)
        for row in book["rows"]:
            if not isinstance(row, dict):
                continue
            try:
                if int(row.get("change_order_number") or 0) == co_n:
                    return dict(row)
            except (TypeError, ValueError):
                continue
        number = int(book["next_invoice"])
        if number < FIRST_INVOICE:
            number = FIRST_INVOICE
        used = {int(r.get("number") or 0) for r in book["rows"]}
        while number in used:
            number += 1
        sib_number, sib_quote = job_ids_from_siblings(
            book["rows"], job_key=job_key, work=work
        )
        row = {
            "number": number,
            "date": day,
            "job_key": str(job_key or "").strip(),
            "work": str(work or "").strip(),
            "type": "change",
            "amount": amt,
            "status": "open",
            "pdf_path": str(pdf_path or "").strip(),
            "xlsx_path": "",
            "notes": "",
            "sell": "",
            "estimate_quote": sib_quote,
            "job_number": sib_number,
            "amount_paid": 0.0,
            "paid_date": "",
            "paid_method": "",
            "change_order_number": co_n,
        }
        book["rows"].append(row)
        book["next_invoice"] = number + 1
        _atomic_write(path, book)
        created["yes"] = True
        return dict(row)

    saved = _with_lock(root, _do)
    if created["yes"]:
        _reconcile_paid_close(saved, root=root)
    return saved


def _reconcile_paid_close(row: dict, *, root: Optional[Path]) -> None:
    """A new open invoice reopens a paid-off job. A paid-off book closes it."""
    key = str((row or {}).get("job_key") or "").strip()
    work = str((row or {}).get("work") or "").strip()
    if not key or not work:
        return
    if str((row or {}).get("status") or "").casefold() != "void":
        _reopen_void_close(row, root=root)
    try:
        import job_auto_close

        job_auto_close.sync_paid_close(
            key,
            year=_row_year(row),
            work=work,
            root="" if root is None else str(root),
        )
    except Exception:
        return


def _as_money(value: object) -> Optional[float]:
    from money import money

    got = money(value)
    return None if got is None else float(got)


def _as_day(value: object) -> str:
    if value is None or value == "":
        return date.today().isoformat()
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()[:10]
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return date.today().isoformat()


def _co_credit_sum(row: dict):
    """Dollars already taken off this invoice by change-order credits."""
    from decimal import Decimal

    from money import money

    total = Decimal("0.00")
    raw = row.get("co_credits")
    if not isinstance(raw, list):
        return total
    for item in raw:
        if not isinstance(item, dict):
            continue
        got = money(item.get("amount"))
        if got is None or got <= 0:
            continue
        total += got
    quantized = money(total)
    return quantized if quantized is not None else Decimal("0.00")


def invoice_amount(row: dict | None) -> Optional[float]:
    """Gross amount minus change-order credits, never below zero.

 The stored ``amount`` stays the original bill. Credits live on ``co_credits``.
 """
    if not isinstance(row, dict):
        return None
    gross = _as_money(row.get("amount"))
    if gross is None:
        return None
    from decimal import Decimal

    from money import money

    net = money(Decimal(str(gross)) - _co_credit_sum(row))
    if net is None or net < 0:
        return 0.0
    return float(net)


def amount_paid(row: dict | None) -> float:
    if not isinstance(row, dict):
        return 0.0
    paid = _as_money(row.get("amount_paid"))
    if paid is not None:
        return max(0.0, paid)
    # Legacy rows marked paid with no amount_paid → treat as fully paid when amount known.
    if str(row.get("status") or "").casefold() == "paid":
        amt = invoice_amount(row)
        return float(amt) if amt is not None else 0.0
    return 0.0


def _payment_entries(row: dict) -> list[dict]:
    raw = row.get("payments")
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        amount = _as_money(item.get("amount"))
        if amount is None or amount < 0:
            continue
        entry = {
            "amount": amount,
            "date": str(item.get("date") or ""),
            "method": str(item.get("method") or ""),
            "source": str(item.get("source") or ""),
            "external_id": str(item.get("external_id") or ""),
            "payment_id": str(item.get("payment_id") or ""),
        }
        detail = payment_detail.parse_detail(
            item.get("detail"),
            method=entry["method"],
            day=entry["date"],
        )
        entry["detail"] = payment_detail.detail_to_dict(detail)
        if item.get("processing_fee") is not None:
            fee = _as_money(item.get("processing_fee"))
            if fee is not None:
                entry["processing_fee"] = fee
        if item.get("stripe_fee") is not None:
            cost = _as_money(item.get("stripe_fee"))
            if cost is not None:
                entry["stripe_fee"] = cost
        if "fee_cost_confirmed" in item:
            entry["fee_cost_confirmed"] = bool(item.get("fee_cost_confirmed"))
        charge_id = str(item.get("charge_id") or "").strip()
        if charge_id:
            entry["charge_id"] = charge_id
        if item.get("fee_refund_cents") is not None:
            try:
                entry["fee_refund_cents"] = int(item.get("fee_refund_cents") or 0)
            except (TypeError, ValueError):
                pass
        for key in ("fee_refund_id", "fee_refund_error"):
            text = str(item.get(key) or "").strip()
            if text:
                entry[key] = text
        out.append(entry)
    return out


def payments_for_display(row: dict | None) -> list[dict]:
    """Saved payments. An older paid total with no list is shown as one legacy payment."""
    if not isinstance(row, dict):
        return []
    stored = _payment_entries(row)
    if stored:
        return stored
    paid = _as_money(row.get("amount_paid"))
    if paid is None or paid <= 0:
        return []
    external_id = str(row.get("stripe_payment_intent") or "").strip()
    payment_id = ("stripe-" + external_id) if external_id else "legacy"
    return [
        {
            "amount": paid,
            "date": str(row.get("paid_date") or ""),
            "method": str(row.get("paid_method") or ""),
            "source": "legacy",
            "external_id": external_id,
            "payment_id": payment_id,
        }
    ]


def _sum_payments(entries: list[dict]) -> float:
    from money import money

    total = money(0)
    for item in entries:
        part = money(item.get("amount"))
        if part is not None and total is not None:
            total += part
    got = money(total)
    return 0.0 if got is None else float(got)


def _payment_is_stripe(entry: dict) -> bool:
    if str(entry.get("source") or "").casefold() == "stripe":
        return True
    return bool(str(entry.get("external_id") or "").strip())


def _payment_amount_for_external_id(row: dict, external_id: str):
    """Invoice dollars posted for one Stripe payment. None when it is not there."""
    from money import money

    key = str(external_id or "").strip()
    if not key:
        return None
    for entry in _payment_entries(row):
        if str(entry.get("external_id") or "").strip() == key:
            return money(entry.get("amount"))
    return None


def _invoice_refund_dollars(row: dict) -> float:
    """Invoice dollars refunded. A fee refund is not included.

 Lines and the charge watermark are the same money seen two ways.
 The larger of the two counts, and it cannot pass the payment itself.
 """
    from money import money

    buckets: dict[str, dict] = {}
    for item in (row or {}).get("stripe_refunds") or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("kind") or "invoice").strip().casefold() == "fee":
            continue
        part = money(item.get("amount"))
        if part is None or part <= 0:
            continue
        pi = str(item.get("payment_intent") or "").strip()
        bucket = buckets.get(pi)
        if bucket is None:
            bucket = {"lines": money(0), "watermark": money(0)}
            buckets[pi] = bucket
        ident = str(item.get("id") or "")
        if ident.startswith("charge:"):
            if part > bucket["watermark"]:
                bucket["watermark"] = part
        else:
            bucket["lines"] = bucket["lines"] + part
    total = money(0)
    for pi, bucket in buckets.items():
        used = bucket["lines"] if bucket["lines"] > bucket["watermark"] else bucket["watermark"]
        cap = _payment_amount_for_external_id(row, pi)
        if cap is not None and used > cap:
            used = cap
        if total is not None and used is not None:
            total = total + used
    got = money(total)
    return 0.0 if got is None else float(got)


def _store_amount_paid(row: dict, entries: list[dict] | None = None) -> float:
    """Store net paid: the payment list minus Stripe invoice refunds."""
    from money import money

    if entries is None:
        entries = _payment_entries(row)
    gross = money(_sum_payments(entries))
    refunded = money(_invoice_refund_dollars(row))
    if gross is None:
        gross = money(0)
    if refunded is None:
        refunded = money(0)
    net = gross - refunded
    if net is None or net < 0:
        net = money(0)
    row["amount_paid"] = 0.0 if net is None else float(net)
    return row["amount_paid"]


def _apply_paid_status(found: dict) -> None:
    """A covered invoice is paid. A refund shows refunded or partially refunded."""
    from money import money

    bal = remaining_balance(found)
    st_now = str(found.get("status") or "").casefold()
    if st_now == "void" or bal is None:
        return
    refunded = _invoice_refund_dollars(found)
    inv = invoice_amount(found)
    paid_now = amount_paid(found)
    if refunded > 0 and inv is not None:
        paid_m = money(paid_now)
        inv_m = money(inv)
        if paid_m is not None and paid_m <= 0:
            found["status"] = "refunded"
            return
        if paid_m is not None and inv_m is not None and paid_m < inv_m:
            found["status"] = "partially refunded"
            return
    if bal <= 0 and inv is not None:
        found["status"] = "paid"
        if not found.get("paid_date"):
            found["paid_date"] = date.today().isoformat()
        return
    if bal > 0 and st_now in {"paid", "refunded", "partially refunded"}:
        found["status"] = "open"


def _set_paid_total(
    found: dict,
    target: float,
    *,
    paid_date: str = "",
    method: str = "",
    source: str = "manual",
) -> None:
    """Make the payment list add up to ``target``. Never drops a saved payment."""
    from money import money

    entries = [dict(item) for item in payments_for_display(found)]
    want = money(target)
    have = money(_sum_payments(entries))
    if want is None or have is None:
        raise JobBooksError("Payment amount must be a number.")
    gap = money(want - have)
    if gap is None:
        raise JobBooksError("Payment amount must be a number.")
    if gap < 0:
        raise JobBooksError(
            "This invoice is already paid for more than that total. Edit or remove a payment."
        )
    if gap > 0:
        detail = None
        if method == "cash":
            detail = payment_detail.CashDetail(kind="cash", logged_at=payment_detail.now_eastern())
        elif method == "check":
            detail = payment_detail.CheckDetail(
                kind="check",
                logged_at=payment_detail.now_eastern(),
                check_number="",
            )
        _remember_payment(
            found,
            amount=float(gap),
            paid_date=paid_date,
            method=method,
            source=source,
            detail=detail,
        )
        return
    found["payments"] = entries
    _store_amount_paid(found, entries)


def merge_external_detail(
    number: object,
    stripe_payment_intent: str,
    detail: object,
    *,
    root: Optional[Path] = None,
) -> bool:
    parsed = parse_invoice_number(number)

    def _do() -> bool:
        path = _series_book_path(parsed, root)
        book = _load_unlocked(path)
        found = _find_numbered(book, parsed)
        if found is None:
            return False
        _refuse_company_write_for_test(parsed, found, root)
        changed = _merge_detail_on_external_id(found, stripe_payment_intent, detail)
        if changed:
            _atomic_write(path, book)
        return changed

    return _with_series_lock(parsed, root, _do)


def _merge_detail_on_external_id(row: dict, external_id: str, detail: object) -> bool:
    key = str(external_id or "").strip()
    if not key or detail is None:
        return False
    incoming = detail if isinstance(detail, payment_detail.PaymentDetail) else payment_detail.parse_detail(detail)
    entries = [dict(item) for item in _payment_entries(row)]
    changed = False
    for entry in entries:
        if str(entry.get("external_id") or "").strip() != key:
            continue
        current = payment_detail.parse_detail(
            entry.get("detail"),
            method=str(entry.get("method") or ""),
            day=str(entry.get("date") or ""),
        )
        filled = payment_detail.fill_detail(current, incoming)
        if filled is None:
            continue
        stored = payment_detail.detail_to_dict(filled)
        if stored != entry.get("detail"):
            entry["detail"] = stored
            changed = True
    if changed:
        row["payments"] = entries
    return changed


def _remember_payment(
    row: dict,
    *,
    amount: float,
    paid_date: str,
    method: str,
    source: str,
    external_id: str = "",
    processing_fee: object = None,
    stripe_fee: object = None,
    fee_cost_confirmed: Optional[bool] = None,
    charge_id: str = "",
    fee_refund_cents: Optional[int] = None,
    fee_refund_id: str = "",
    fee_refund_error: str = "",
    detail: object = None,
) -> None:
    """Append one payment. A prior total with no list is kept as the first entry.

 ``processing_fee`` is the fee kept from the customer. ``stripe_fee`` is
 Stripe's cost on this payment, including debit, prepaid, and ACH.
 Confirmation belongs to this payment, not the invoice.
 """
    ext = str(external_id or "").strip()
    if ext and _merge_detail_on_external_id(row, ext, detail):
        return
    if ext:
        for item in row.get("payments") or []:
            if isinstance(item, dict) and str(item.get("external_id") or "").strip() == ext:
                return
    entries = [dict(item) for item in payments_for_display(row)]
    entry = {
        "amount": float(amount),
        "date": paid_date,
        "method": method,
        "source": source,
        "external_id": external_id,
        "payment_id": ("stripe-" + external_id) if external_id else _new_payment_id(),
    }
    if detail is not None:
        parsed = detail if isinstance(detail, payment_detail.PaymentDetail) else payment_detail.parse_detail(
            detail, method=method, day=paid_date
        )
        entry["detail"] = payment_detail.detail_to_dict(parsed)
    if processing_fee is not None:
        entry["processing_fee"] = float(processing_fee)
    if stripe_fee is not None:
        entry["stripe_fee"] = float(stripe_fee)
    if fee_cost_confirmed is not None:
        entry["fee_cost_confirmed"] = bool(fee_cost_confirmed)
    if str(charge_id or "").strip():
        entry["charge_id"] = str(charge_id).strip()
    if fee_refund_cents is not None:
        entry["fee_refund_cents"] = int(fee_refund_cents)
    if str(fee_refund_id or "").strip():
        entry["fee_refund_id"] = str(fee_refund_id).strip()
    if str(fee_refund_error or "").strip():
        entry["fee_refund_error"] = str(fee_refund_error).strip()
    entries.append(entry)
    row["payments"] = entries
    _store_amount_paid(row, entries)


def remaining_balance(row: dict | None) -> Optional[float]:
    """Invoice amount minus ledger amount_paid. Void → 0. Unknown amount → None."""
    if not isinstance(row, dict):
        return None
    if str(row.get("status") or "").casefold() == "void":
        return 0.0
    amt = invoice_amount(row)
    if amt is None:
        return None
    from money import money

    bal = money(amt - amount_paid(row))
    if bal is None:
        return None
    return 0.0 if bal < 0 else float(bal)


def aging_bucket(row: dict | None, *, as_of: object = None, rows: list | None = None) -> str:
    """Simple AR bucket for open balance: current / 30 / 60 / 90.

 Paid or zero balance → ``paid``. Void → ``void``. Missing invoice date → ``—``.
 A change order ages from the progress or final it rides with. With no
 final yet, it stays current.
 """
    if not isinstance(row, dict):
        return "—"
    st = str(row.get("status") or "").casefold()
    if st == "void":
        return "void"
    bal = remaining_balance(row)
    if bal is not None and bal <= 0:
        return "paid"
    if st == "paid":
        return "paid"
    inv_day = None
    if str(row.get("type") or "").casefold() == "change":
        import pay_rules

        inv_day = pay_rules.invoice_due_day(rows or [], row)
        if inv_day is None:
            return "current"
    if inv_day is None:
        day_txt = str(row.get("date") or "").strip()[:10]
        try:
            inv_day = date.fromisoformat(day_txt)
        except ValueError:
            return "—"
    if as_of is None or as_of == "":
        today = date.today()
    elif isinstance(as_of, datetime):
        today = as_of.date()
    elif isinstance(as_of, date):
        today = as_of
    else:
        try:
            today = date.fromisoformat(str(as_of).strip()[:10])
        except ValueError:
            today = date.today()
    age = (today - inv_day).days
    if age < 30:
        return "current"
    if age < 60:
        return "30"
    if age < 90:
        return "60"
    return "90"


def status_read(row: dict | None) -> dict:
    """Desk invoice status. Void wins over a zero balance.

 A void row is Void and the balance is 0. It is not paid.
 A paid row stays paid so the Books paid line can stay.
 """
    if not isinstance(row, dict):
        return {"label": "Open", "balance": None, "void": False, "paid": False}
    token = " ".join(str(row.get("status") or "").split()).casefold()
    if token == "void":
        return {"label": "Void", "balance": 0.0, "void": True, "paid": False}
    paid = token == "paid"
    label = "Paid" if paid else ("Open" if token in {"", "open"} else token)
    return {"label": label, "balance": remaining_balance(row), "void": False, "paid": paid}


def status_lines(row: dict | None, *, close_paid: str = "", rows: list | None = None) -> dict:
    """Captions on one desk invoice card.

 Void shows Void and balance 0. It does not say Paid, and it does not
 take the Books paid line. A paid row keeps the Paid amount line and,
 when close.txt has a paid amount, Books paid.
 """
    read = status_read(row if isinstance(row, dict) else None)
    if read["void"]:
        return {"age": "Void", "money": "balance $0.00", "status": "Void", "books": ""}
    bal = remaining_balance(row if isinstance(row, dict) else None)
    if isinstance(bal, (int, float)):
        bal_txt = f"${float(bal):,.2f}"
    else:
        bal_txt = "—"
    paid_amt = amount_paid(row if isinstance(row, dict) else None)
    books = f"Books: paid {close_paid}" if close_paid else ""
    status = str(row.get("status") or "open") if isinstance(row, dict) else "open"
    return {
        "age": aging_bucket(row if isinstance(row, dict) else None, rows=rows),
        # (2026-11-18): "balance", the same word as close.txt's balance= field (was "bal").
        "money": f"Paid ${paid_amt:,.2f} · balance {bal_txt}",
        "status": status,
        "books": books,
    }


def open_ar_summary(rows: list | None, *, as_of: object = None) -> dict:
    """The Invoices total and the Today owed tile.

 Pass every invoice row. Dates before 2026 are left out inside
 aging_summary. A year filter on the invoice list does not change this.
 """
    return aging_summary(rows, as_of=as_of)


def aging_summary(rows: list | None, *, as_of: object = None) -> dict:
    """Sum remaining balances by aging bucket (open AR only)."""
    out = {b: 0.0 for b in AGING_BUCKETS}
    out["paid_count"] = 0
    out["void_count"] = 0
    out["open_count"] = 0
    out["open_total"] = 0.0
    for row in rows or []:
        if not isinstance(row, dict) or not finance_visible(row.get("date")):
            continue
        bucket = aging_bucket(row, as_of=as_of, rows=rows)
        if bucket == "void":
            out["void_count"] += 1
            continue
        if bucket == "paid":
            out["paid_count"] += 1
            continue
        bal = remaining_balance(row)
        if bal is None:
            continue
        out["open_count"] += 1
        out["open_total"] = round(out["open_total"] + bal, 2)
        if bucket in out:
            out[bucket] = round(float(out[bucket]) + bal, 2)
    return out


def overdue_rows(rows: list | None, *, as_of: object = None) -> list[dict]:
    """Open invoices in the 30, 60, or 90 bucket, oldest invoice date first.

 The bucket comes from aging_bucket. Paid, void, current, and zero
 balances stay off this list.
 """
    found: list[dict] = []
    for row in rows or []:
        if not isinstance(row, dict) or not finance_visible(row.get("date")):
            continue
        if aging_bucket(row, as_of=as_of, rows=rows) not in OVERDUE_BUCKETS:
            continue
        found.append(row)

    def _oldest(row: dict) -> tuple:
        try:
            number = int(row.get("number") or 0)
        except (TypeError, ValueError):
            number = 0
        return (str(row.get("date") or ""), number)

    found.sort(key=_oldest)
    return found


def update_row(
    number: int,
    *,
    status: Optional[str] = None,
    sell: Optional[str] = None,
    notes: Optional[str] = None,
    pdf_path: Optional[str] = None,
    xlsx_path: Optional[str] = None,
    amount_paid: object = None,
    paid_date: object = None,
    paid_method: Optional[str] = None,
    pay_link_card: Optional[str] = None,
    pay_link_ach: Optional[str] = None,
    pay_link_amount: Optional[str] = None,
    pay_link_fee: Optional[str] = None,
    pay_link_card_id: Optional[str] = None,
    pay_link_ach_id: Optional[str] = None,
    pay_link_card_expires: Optional[str] = None,
    pay_link_off_failed: Optional[str] = None,
    pay_link_setup_intent: Optional[str] = None,
    pay_link_known_charges: Optional[str] = None,
    stripe_customer_id: Optional[str] = None,
    root: Optional[Path] = None,
    sync_close_when_paid: bool = False,
    **fields,
) -> dict:
    """Update an existing ledger row. Void never frees the number.

 close.txt is written only when ``sync_close_when_paid`` is set and the
 row's status is paid after the save.
 """
    n = int(number)
    unknown = sorted(set(fields) - set(LIVE_PAY_FIELDS))
    if unknown:
        raise JobBooksError("Unknown invoice field: " + ", ".join(unknown))

    def _do() -> dict:
        path = book_path(root=root)
        book = _load_unlocked(path)
        found = None
        for row in book["rows"]:
            if int(row.get("number") or 0) == n:
                found = row
                break
        if found is None:
            raise JobBooksError(f"Invoice #{n} is not in the book.")
        if status is not None:
            st = str(status).strip().casefold()
            if st not in INVOICE_STATUSES:
                raise JobBooksError(
                    f"Invoice status must be one of {', '.join(INVOICE_STATUSES)}."
                )
            found["status"] = st
        if sell is not None:
            found["sell"] = str(sell).strip()
        if notes is not None:
            found["notes"] = str(notes).strip()
        if pdf_path is not None:
            found["pdf_path"] = str(pdf_path).strip()
        if xlsx_path is not None:
            found["xlsx_path"] = str(xlsx_path).strip()
        paid_target = None
        if amount_paid is not None:
            paid_target = _as_money(amount_paid)
            if paid_target is None:
                raise JobBooksError("amount_paid must be a number.")
            if paid_target < 0:
                raise JobBooksError("amount_paid cannot be negative.")
        if paid_date is not None:
            found["paid_date"] = _as_day(paid_date) if paid_date != "" else ""
        if paid_method is not None:
            method = str(paid_method or "").strip().casefold()
            if method and method not in PAYMENT_METHODS:
                raise JobBooksError(
                    f"Payment method must be one of {', '.join(PAYMENT_METHODS)}."
                )
            found["paid_method"] = method
        if paid_target is not None:
            source = "manual" if _payment_entries(found) else "legacy"
            _set_paid_total(
                found,
                paid_target,
                paid_date=str(found.get("paid_date") or ""),
                method=str(found.get("paid_method") or ""),
                source=source,
            )
        if pay_link_card is not None:
            found["pay_link_card"] = str(pay_link_card or "").strip()
        if pay_link_ach is not None:
            found["pay_link_ach"] = str(pay_link_ach or "").strip()
        if pay_link_amount is not None:
            found["pay_link_amount"] = str(pay_link_amount or "").strip()
        if pay_link_fee is not None:
            found["pay_link_fee"] = str(pay_link_fee or "").strip()
        if pay_link_card_id is not None:
            found["pay_link_card_id"] = str(pay_link_card_id or "").strip()
        if pay_link_ach_id is not None:
            found["pay_link_ach_id"] = str(pay_link_ach_id or "").strip()
        if pay_link_card_expires is not None:
            found["pay_link_card_expires"] = str(pay_link_card_expires or "").strip()
        if pay_link_off_failed is not None:
            found["pay_link_off_failed"] = str(pay_link_off_failed or "").strip()
        if pay_link_setup_intent is not None:
            found["pay_link_setup_intent"] = str(pay_link_setup_intent or "").strip()
        if pay_link_known_charges is not None:
            found["pay_link_known_charges"] = str(pay_link_known_charges or "").strip()
        if stripe_customer_id is not None:
            found["stripe_customer_id"] = str(stripe_customer_id or "").strip()
        for key in LIVE_PAY_FIELDS:
            if key not in fields or fields[key] is None:
                continue
            found[key] = str(fields[key] or "").strip()
        _apply_paid_status(found)
        _atomic_write(path, book)
        if sync_close_when_paid and str(found.get("status") or "").casefold() == "paid":
            _sync_close_or_explain(found, book["rows"], root=root)
        return dict(found)

    return _with_lock(root, _do)


def set_row_files(
    number: object,
    *,
    xlsx_path: Optional[str] = None,
    pdf_path: Optional[str] = None,
    root: Optional[Path] = None,
) -> dict:
    """Store the saved workbook and PDF paths on a row. Company or T- series."""
    parsed = parse_invoice_number(number)
    root = _series_root(parsed, root)

    def _do() -> dict:
        path = _series_book_path(parsed, root)
        book = _load_unlocked(path)
        found = _find_numbered(book, parsed)
        if found is None:
            raise JobBooksError(f"Invoice #{parsed.display} is not in the book.")
        if xlsx_path is not None:
            found["xlsx_path"] = str(xlsx_path).strip()
        if pdf_path is not None:
            found["pdf_path"] = str(pdf_path).strip()
        _atomic_write(path, book)
        return dict(found)

    return _with_series_lock(parsed, root, _do)


def revise_invoice(number: int, mutator, *, root: Optional[Path] = None) -> dict:
    """Change one invoice under the book lock, then save it.

 ``mutator`` receives the row dict and may set fields. The book is
 written once, after the mutator returns.
 """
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
            raise JobBooksError(f"Invoice #{n} is not in the book.")
        mutator(found)
        _atomic_write(path, book)
        return dict(found)

    return _with_lock(root, _do)


def _planned_day(value: object) -> str:
    """A required YYYY-MM-DD. Blank and junk are errors, not today's date."""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value or "").strip()
    if not text:
        raise JobBooksError("Planned date is required.")
    if len(text) != 10 or text[4] != "-" or text[7] != "-":
        raise JobBooksError("Planned date must be a real date, like 2026-11-03.")
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        raise JobBooksError("Planned date must be a real date, like 2026-11-03.") from None


def _pickup_text(value: object, label: str) -> str:
    text = " ".join(str(value or "").split())
    if len(text) > CHECK_PICKUP_TEXT_MAX:
        raise JobBooksError(
            f"{label} must be {CHECK_PICKUP_TEXT_MAX} characters or less."
        )
    return text


def check_pickup(row: dict | None) -> Optional[dict]:
    """The open check-pickup to-do on this invoice, or None."""
    if not isinstance(row, dict):
        return None
    raw = row.get("check_pickup")
    if not isinstance(raw, dict):
        return None
    try:
        day = _planned_day(raw.get("date"))
    except JobBooksError:
        return None
    return {
        "date": day,
        "who": " ".join(str(raw.get("who") or "").split())[:CHECK_PICKUP_TEXT_MAX],
        "where": " ".join(str(raw.get("where") or "").split())[:CHECK_PICKUP_TEXT_MAX],
    }


def check_pickup_line(row: dict | None) -> str:
    """One line for the invoice row. Blank when there is no open pickup."""
    pickup = check_pickup(row)
    if not pickup:
        return ""
    bits = ["Check pickup", pickup["date"]]
    if pickup["who"]:
        bits.append(pickup["who"])
    if pickup["where"]:
        bits.append(pickup["where"])
    return " · ".join(bits)


def _find_invoice(book: dict, number: int) -> dict:
    for row in book["rows"]:
        if int(row.get("number") or 0) == number:
            return row
    raise JobBooksError(f"Invoice #{number} is not in the book.")


def set_check_pickup(
    number: int,
    *,
    planned_date: object,
    who: object = "",
    where: object = "",
    root: Optional[Path] = None,
) -> dict:
    """Add or replace the check-pickup to-do on an invoice that still has a balance.

 Planned date is required. Who and where are optional short text.
 This does not record a payment, write close.txt, or post GnuCash.
 """
    day = _planned_day(planned_date)
    who_txt = _pickup_text(who, "Who")
    where_txt = _pickup_text(where, "Where")
    n = int(number)
    pickup = {"date": day, "who": who_txt, "where": where_txt}

    def _do() -> dict:
        path = book_path(root=root)
        book = _load_unlocked(path)
        found = _find_invoice(book, n)
        bal = remaining_balance(found)
        if bal is None or bal <= 0:
            raise JobBooksError(
                "Check pickup is only for an invoice that still has a balance."
            )
        found["check_pickup"] = pickup
        _atomic_write(path, book)
        return dict(found)

    return _with_lock(root, _do)


def cancel_check_pickup(number: int, *, root: Optional[Path] = None) -> dict:
    """Drop the check-pickup to-do. No payment is written."""
    n = int(number)

    def _do() -> dict:
        path = book_path(root=root)
        book = _load_unlocked(path)
        found = _find_invoice(book, n)
        if "check_pickup" not in found:
            return dict(found)
        found.pop("check_pickup", None)
        _atomic_write(path, book)
        return dict(found)

    return _with_lock(root, _do)


def _manual_detail(method: str, check_number: str = ""):
    if method == "cash":
        return payment_detail.CashDetail(kind="cash", logged_at=payment_detail.now_eastern())
    if method == "check":
        try:
            number = payment_detail.clean_check_number(check_number)
        except payment_detail.NumberError as exc:
            raise JobBooksError(str(exc)) from exc
        return payment_detail.CheckDetail(
            kind="check",
            logged_at=payment_detail.now_eastern(),
            check_number=number,
        )
    if str(check_number or "").strip():
        raise JobBooksError("A check number is only for a check.")
    return None


def record_payment(
    number: object,
    *,
    amount: object,
    paid_date: object = None,
    method: str = "",
    reservation_id: str = "",
    check_number: str = "",
    root: Optional[Path] = None,
) -> dict:
    """Append one payment. ``amount_paid`` is the sum of the payment history.

 close.txt ``paid`` is rewritten from the book with the same helper the
 Stripe webhook uses. It sets the job total from the book, so running it
 twice never double-counts. A payment that pays the invoice in full
 always writes it. A partial payment writes it only when close.txt
 already matched the book before this payment, so a blank paid line or
 an amount typed into close.txt by hand is never overwritten. With
 TRT_PAID_ONE_PLACE on, a partial payment leaves close.txt alone.
 A check payment, any amount, also drops a check-pickup to-do on this
 invoice. Cash, Venmo, and every other method leave that to-do in place.
 """
    paid = _as_money(amount)
    if paid is None:
        raise JobBooksError("Payment amount must be a number.")
    if paid <= 0:
        raise JobBooksError("Enter the amount of this payment.")
    method_n = str(method or "").strip().casefold()
    if method_n and method_n not in PAYMENT_METHODS:
        raise JobBooksError(
            f"Payment method must be one of {', '.join(PAYMENT_METHODS)}."
        )
    day = _as_day(paid_date)
    parsed = parse_invoice_number(number)
    root = _series_root(parsed, root)
    detail = _manual_detail(method_n, check_number)
    label = parsed.display

    def _do() -> dict:
        path = _series_book_path(parsed, root)
        book = _load_unlocked(path)
        found = _find_numbered(book, parsed)
        if found is None:
            raise JobBooksError(f"Invoice #{label} is not in the book.")
        _refuse_company_write_for_test(parsed, found, root)
        close_follows_book = _close_follows_book(found, book["rows"], root=root)
        _remember_payment(
            found,
            amount=paid,
            paid_date=day,
            method=method_n,
            source="manual",
            detail=detail,
        )
        _consume_pending(found, paid, reservation_id=reservation_id)
        found["paid_date"] = day
        if method_n:
            found["paid_method"] = method_n
        if method_n == "check":
            found.pop("check_pickup", None)
        _apply_paid_status(found)
        _atomic_write(path, book)
        if close_follows_book or str(found.get("status") or "").casefold() == "paid":
            _sync_close_or_explain(found, book["rows"], root=root)
        _note_paid_activity(found, root)
        try:
            import phone_job_view as _phone_board

            _phone_board.note_board_write()
        except Exception:
            pass
        return dict(found)

    return _with_series_lock(parsed, root, _do)


def append_customer_credit(
    number: object,
    *,
    amount: object,
    customer: str = "",
    job_key: str = "",
    payment_id: str = "",
    root: Optional[Path] = None,
) -> dict:
    """Append one overpay credit on this invoice. Does not post books or send mail.

 The list is ``customer_credits``. It is not ``extra_credit`` and it does
 not change ``credit_owed``. Old rows that lack the key stay valid. A
 repeat of the same payment id does not add a second credit.
 """
    from money import money

    credit = money(amount)
    if credit is None or credit <= 0:
        raise JobBooksError("Customer credit must be more than zero.")
    parsed = parse_invoice_number(number)
    root = _series_root(parsed, root)
    pay_id = str(payment_id or "").strip()
    entry = {
        "amount": f"{credit:.2f}",
        "customer": str(customer or "").strip(),
        "job_key": str(job_key or "").strip(),
        "invoice_number": parsed.display,
        "payment_id": pay_id,
    }

    def _do() -> dict:
        path = _series_book_path(parsed, root)
        book = _load_unlocked(path)
        found = _find_numbered(book, parsed)
        if found is None:
            raise JobBooksError(f"Invoice #{parsed.display} is not in the book.")
        credits = [
            dict(item)
            for item in (found.get("customer_credits") or [])
            if isinstance(item, dict)
        ]
        if pay_id and any(str(item.get("payment_id") or "") == pay_id for item in credits):
            return dict(found)
        credits.append(entry)
        found["customer_credits"] = credits
        _atomic_write(path, book)
        return dict(found)

    return _with_series_lock(parsed, root, _do)


def _note_paid_activity(found: dict, root: Optional[Path]) -> None:
    key = str((found or {}).get("job_key") or "").strip()
    if not key:
        return
    try:
        import saved_estimates

        saved_estimates.note_paid(
            root,
            job_key=key,
            year=_row_year(found),
            work=str(found.get("work") or ""),
        )
    except OSError:
        return


def _new_payment_id() -> str:
    return "pay-" + uuid.uuid4().hex[:12]


def _ensure_payment_ids(entries: list[dict]) -> list[dict]:
    out = []
    for item in entries:
        row = dict(item)
        if not str(row.get("payment_id") or "").strip():
            ext = str(row.get("external_id") or "").strip()
            row["payment_id"] = ("stripe-" + ext) if ext else _new_payment_id()
        out.append(row)
    return out


def _payment_by_id(found: dict, payment_id: str) -> tuple[list[dict], dict]:
    entries = _ensure_payment_ids([dict(item) for item in payments_for_display(found)])
    key = str(payment_id or "").strip()
    for entry in entries:
        if str(entry.get("payment_id") or "") == key:
            return entries, entry
    raise JobBooksError("That payment is not on this invoice.")


def set_bank_status(number: int, status: str, *, root: Optional[Path] = None) -> dict:
    """Remember a bank payment that has not cleared. Does not change the balance."""
    status_n = str(status or "").strip().casefold()
    if status_n not in {"", "processing", "failed"}:
        raise JobBooksError("Bank status must be processing, failed, or blank.")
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
            raise JobBooksError(f"Invoice #{n} is not in the book.")
        if status_n:
            found["bank_status"] = status_n
        else:
            found.pop("bank_status", None)
        _atomic_write(path, book)
        return dict(found)

    return _with_lock(root, _do)


def assign_payment_ids(number: int, *, root: Optional[Path] = None) -> dict:
    """Give every saved payment an id so Edit and Remove do not use list position."""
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
            raise JobBooksError(f"Invoice #{n} is not in the book.")
        stored = [dict(item) for item in _payment_entries(found)]
        if not stored:
            return dict(found)
        entries = _ensure_payment_ids(stored)
        missing = any(
            not str(item.get("payment_id") or "").strip() for item in stored
        )
        if not missing:
            return dict(found)
        found["payments"] = entries
        _atomic_write(path, book)
        return dict(found)

    return _with_lock(root, _do)


def edit_payment(
    number: int,
    payment_id: str,
    *,
    amount: object,
    paid_date: object = None,
    method: Optional[str] = None,
    confirm: bool = False,
    confirm_stripe: bool = False,
    root: Optional[Path] = None,
) -> dict:
    """Correct one saved payment. The list is the paid total."""
    if not confirm:
        raise JobBooksError("Confirm before changing a payment.")
    paid = _as_money(amount)
    if paid is None or paid <= 0:
        raise JobBooksError("Enter the amount of this payment.")
    method_n = None
    if method is not None:
        method_n = str(method or "").strip().casefold()
        if method_n and method_n not in PAYMENT_METHODS:
            raise JobBooksError(
                f"Payment method must be one of {', '.join(PAYMENT_METHODS)}."
            )
    n = int(number)
    key = str(payment_id or "").strip()

    def _do() -> dict:
        path = book_path(root=root)
        book = _load_unlocked(path)
        found = None
        for row in book["rows"]:
            if int(row.get("number") or 0) == n:
                found = row
                break
        if found is None:
            raise JobBooksError(f"Invoice #{n} is not in the book.")
        was_paid = str(found.get("status") or "").casefold() == "paid"
        close_follows_book = _close_follows_book(found, book["rows"], root=root)
        entries, entry = _payment_by_id(found, key)
        if _payment_is_stripe(entry) and not confirm_stripe:
            raise JobBooksError("Confirm again before changing a Stripe payment.")
        entry["amount"] = float(paid)
        if paid_date is not None:
            entry["date"] = _as_day(paid_date) if paid_date != "" else ""
        if method_n is not None:
            entry["method"] = method_n
        found["payments"] = entries
        _store_amount_paid(found, entries)
        _apply_paid_status(found)
        _atomic_write(path, book)
        now_paid = str(found.get("status") or "").casefold() == "paid"
        if was_paid or now_paid or close_follows_book:
            _sync_close_or_explain(found, book["rows"], root=root)
        return dict(found)

    return _with_lock(root, _do)


def delete_payment(
    number: int,
    payment_id: str,
    *,
    confirm: bool = False,
    confirm_stripe: bool = False,
    root: Optional[Path] = None,
) -> dict:
    """Remove one saved payment. A Stripe id stays, so a retry is not paid again."""
    if not confirm:
        raise JobBooksError("Confirm before removing a payment.")
    n = int(number)
    key = str(payment_id or "").strip()

    def _do() -> dict:
        path = book_path(root=root)
        book = _load_unlocked(path)
        found = None
        for row in book["rows"]:
            if int(row.get("number") or 0) == n:
                found = row
                break
        if found is None:
            raise JobBooksError(f"Invoice #{n} is not in the book.")
        was_paid = str(found.get("status") or "").casefold() == "paid"
        close_follows_book = _close_follows_book(found, book["rows"], root=root)
        entries, entry = _payment_by_id(found, key)
        if _payment_is_stripe(entry) and not confirm_stripe:
            raise JobBooksError(
                "Confirm again before removing a Stripe payment. The card charge is not refunded."
            )
        entries = [item for item in entries if str(item.get("payment_id") or "") != key]
        found["payments"] = entries
        _store_amount_paid(found, entries)
        _apply_paid_status(found)
        _atomic_write(path, book)
        now_paid = str(found.get("status") or "").casefold() == "paid"
        if was_paid or now_paid or close_follows_book:
            _sync_close_or_explain(found, book["rows"], root=root)
        return dict(found)

    return _with_lock(root, _do)


def _stripe_ids(row: dict) -> list[str]:
    seen: list[str] = []
    for item in row.get("stripe_payment_intents") or []:
        text = str(item or "").strip()
        if text and text not in seen:
            seen.append(text)
    legacy = str(row.get("stripe_payment_intent") or "").strip()
    if legacy and legacy not in seen:
        seen.append(legacy)
    return seen


def _note_stripe_event(row: dict, event_id: str) -> None:
    text = str(event_id or "").strip()
    if not text:
        return
    ids = [str(item) for item in (row.get("stripe_event_ids") or []) if str(item or "").strip()]
    if text not in ids:
        ids.append(text)
    row["stripe_event_ids"] = ids


def apply_external_payment(
    number: object,
    *,
    amount: object,
    paid_date: object = None,
    method: str = "",
    processing_fee: object = 0,
    card_funding: str = "",
    stripe_payment_intent: str = "",
    stripe_event_id: str = "",
    fee_cost_confirmed: bool = False,
    fee_refund_cents: int = 0,
    fee_refund_id: str = "",
    fee_refund_error: str = "",
    reservation_id: str = "",
    stripe_fee: object = None,
    charge_id: str = "",
    detail: object = None,
    root: Optional[Path] = None,
) -> dict:
    """Add a Stripe payment onto the shared paid record.

 ``amount`` is the invoice portion (not the card fee). It is added to
 ``amount_paid`` and capped at the remaining balance. ``processing_fee``
 is the fee kept from the customer. ``stripe_fee`` is Stripe's cost.
 Both are stored on this payment entry. The row also keeps the latest
 kept fee. Neither fee is written to close.txt.

 The same Stripe payment id is a no-op, except a later refund id can be
 filled in, and a blank brand, last 4, or clock can be filled. close.txt
 is updated when the invoice is paid in full.
 """
    parsed = parse_invoice_number(number)
    label = parsed.display
    added = _as_money(amount)
    if added is None:
        raise JobBooksError("Payment amount must be a number.")
    if added < 0:
        raise JobBooksError("Payment amount cannot be negative.")
    fee = _as_money(0 if processing_fee is None else processing_fee)
    if fee is None:
        raise JobBooksError("Processing fee must be a number.")
    if fee < 0:
        raise JobBooksError("Processing fee cannot be negative.")
    cost = None if stripe_fee is None else _as_money(stripe_fee)
    if stripe_fee is not None and cost is None:
        raise JobBooksError("Stripe fee must be a number.")
    if cost is not None and cost < 0:
        raise JobBooksError("Stripe fee cannot be negative.")
    method_n = str(method or "").strip().casefold()
    if method_n and method_n not in PAYMENT_METHODS:
        raise JobBooksError(
            f"Payment method must be one of {', '.join(PAYMENT_METHODS)}."
        )
    pi = str(stripe_payment_intent or "").strip()
    if not pi:
        raise JobBooksError("Stripe payment id is missing.")
    try:
        refund_cents = int(fee_refund_cents or 0)
    except (TypeError, ValueError) as exc:
        raise JobBooksError("Fee refund must be a whole number of cents.") from exc
    if refund_cents < 0:
        raise JobBooksError("Fee refund cannot be negative.")

    def _do() -> dict:
        from money import money

        path = _series_book_path(parsed, root)
        book = _load_unlocked(path)
        found = _find_numbered(book, parsed)
        if found is None:
            raise JobBooksError(f"Invoice #{label} is not in the book.")
        _refuse_company_write_for_test(parsed, found, root)
        if str(found.get("status") or "").casefold() == "void":
            raise JobBooksError(f"Invoice #{label} is void.")
        seen = _stripe_ids(found)
        if pi in seen:
            _merge_detail_on_external_id(found, pi, detail)
            _note_stripe_event(found, stripe_event_id)
            if fee_refund_id and not str(found.get("fee_refund_id") or "").strip():
                found["fee_refund_id"] = str(fee_refund_id).strip()
            if fee_refund_error:
                found["fee_refund_error"] = str(fee_refund_error).strip()
            _atomic_write(path, book)
            if str(found.get("status") or "").casefold() == "paid":
                _sync_close_or_explain(found, book["rows"], root=root)
            return {
                "applied": False,
                "duplicate": True,
                "reason": "already recorded",
                "excess": 0.0,
                "row": dict(found),
            }
        room = remaining_balance(found)
        if room is None:
            raise JobBooksError(f"Invoice #{label} has no amount.")
        room_m = money(room)
        added_m = money(added)
        if room_m is None or added_m is None:
            raise JobBooksError(f"Invoice #{label} has no amount.")
        if room_m <= 0:
            seen.append(pi)
            found["stripe_payment_intents"] = seen
            _note_stripe_event(found, stripe_event_id)
            _atomic_write(path, book)
            return {
                "applied": False,
                "duplicate": True,
                "reason": "invoice already paid",
                "excess": float(added_m),
                "row": dict(found),
            }
        applied_m = added_m if added_m <= room_m else room_m
        excess_m = added_m - applied_m
        _remember_payment(
            found,
            amount=float(applied_m),
            paid_date=_as_day(paid_date),
            method=method_n,
            source="stripe",
            external_id=pi,
            processing_fee=float(fee),
            stripe_fee=None if cost is None else float(cost),
            fee_cost_confirmed=bool(fee_cost_confirmed),
            charge_id=str(charge_id or "").strip(),
            fee_refund_cents=refund_cents,
            fee_refund_id=str(fee_refund_id or "").strip(),
            fee_refund_error=str(fee_refund_error or "").strip(),
            detail=detail,
        )
        _consume_pending(found, applied_m, reservation_id=reservation_id)
        found["paid_date"] = _as_day(paid_date)
        if method_n:
            found["paid_method"] = method_n
        found["bank_status"] = ""
        found["processing_fee"] = float(fee)
        found["card_funding"] = str(card_funding or "").strip().casefold()[:32]
        found["fee_cost_confirmed"] = bool(fee_cost_confirmed)
        found["fee_refund_cents"] = refund_cents
        found["fee_refund_id"] = str(fee_refund_id or "").strip()
        found["fee_refund_error"] = str(fee_refund_error or "").strip()
        seen.append(pi)
        found["stripe_payment_intents"] = seen
        found["stripe_payment_intent"] = pi
        _note_stripe_event(found, stripe_event_id)
        _apply_paid_status(found)
        _atomic_write(path, book)
        if str(found.get("status") or "").casefold() == "paid":
            _sync_close_or_explain(found, book["rows"], root=root)
        _note_paid_activity(found, root)
        return {
            "applied": True,
            "duplicate": False,
            "reason": "",
            "excess": float(excess_m),
            "row": dict(found),
        }

    return _with_series_lock(parsed, root, _do)


def _payment_by_external_id(row: dict, payment_intent: str) -> Optional[dict]:
    wanted = str(payment_intent or "").strip()
    if not wanted:
        return None
    for item in row.get("payments") or []:
        if isinstance(item, dict) and str(item.get("external_id") or "").strip() == wanted:
            return item
    return None


def confirm_card_cost(
    number: int,
    *,
    stripe_payment_intent: str = "",
    processing_fee: object = 0,
    stripe_fee: object = None,
    fee_refund_cents: int = 0,
    fee_refund_id: str = "",
    fee_refund_error: str = "",
    charge_id: str = "",
    root: Optional[Path] = None,
) -> dict:
    """Record Stripe's card cost on one payment.

 The confirmed flag and the fee live on that payment's charge id.
 Another charge on the same invoice is left alone. amount_paid is
 left as it is. close.txt is not written. A second call for the same
 payment does not write again.
 """
    n = int(number)
    pi = str(stripe_payment_intent or "").strip()
    if not pi:
        raise JobBooksError("Stripe payment id is missing.")
    fee = _as_money(0 if processing_fee is None else processing_fee)
    if fee is None:
        raise JobBooksError("Processing fee must be a number.")
    if fee < 0:
        raise JobBooksError("Processing fee cannot be negative.")
    cost = None if stripe_fee is None else _as_money(stripe_fee)
    if stripe_fee is not None and cost is None:
        raise JobBooksError("Stripe fee must be a number.")
    if cost is not None and cost < 0:
        raise JobBooksError("Stripe fee cannot be negative.")
    try:
        refund_cents = int(fee_refund_cents or 0)
    except (TypeError, ValueError) as exc:
        raise JobBooksError("Fee refund must be a whole number of cents.") from exc

    def _do() -> dict:
        path = book_path(root=root)
        book = _load_unlocked(path)
        found = None
        for row in book["rows"]:
            if int(row.get("number") or 0) == n:
                found = row
                break
        if found is None:
            raise JobBooksError(f"Invoice #{n} is not in the book.")
        target = _payment_by_external_id(found, pi)
        if target is None:
            return {"updated": False, "missing": True, "row": dict(found)}
        if bool(target.get("fee_cost_confirmed")):
            return {"updated": False, "row": dict(found)}
        paid_before = amount_paid(found)
        target["processing_fee"] = float(fee)
        target["fee_cost_confirmed"] = True
        if cost is not None:
            target["stripe_fee"] = float(cost)
        if str(charge_id or "").strip():
            target["charge_id"] = str(charge_id).strip()
        target["fee_refund_cents"] = refund_cents
        if fee_refund_id:
            target["fee_refund_id"] = str(fee_refund_id).strip()
        if fee_refund_error:
            target["fee_refund_error"] = str(fee_refund_error).strip()
        if str(found.get("stripe_payment_intent") or "").strip() == pi:
            found["processing_fee"] = float(fee)
            found["fee_cost_confirmed"] = True
            found["fee_refund_cents"] = refund_cents
            if fee_refund_id:
                found["fee_refund_id"] = str(fee_refund_id).strip()
            if fee_refund_error:
                found["fee_refund_error"] = str(fee_refund_error).strip()
        if amount_paid(found) != paid_before:
            raise JobBooksError("Confirming the card cost changed the paid amount.")
        _atomic_write(path, book)
        return {"updated": True, "row": dict(found)}

    return _with_lock(root, _do)


def remember_pending_card_cost(
    payment_intent: str,
    *,
    stripe_fee: object,
    charge_id: str = "",
    root: Optional[Path] = None,
) -> None:
    """Keep a card cost that arrived before the payment was recorded."""
    pi = str(payment_intent or "").strip()
    if not pi:
        raise JobBooksError("Stripe payment id is missing.")
    cost = _as_money(stripe_fee)
    if cost is None or cost < 0:
        raise JobBooksError("Stripe fee must be a number.")

    def _do() -> None:
        path = book_path(root=root)
        book = _load_unlocked(path)
        pending = dict(book.get("pending_card_costs") or {})
        pending[pi] = {
            "stripe_fee": float(cost),
            "charge_id": str(charge_id or "").strip(),
        }
        book["pending_card_costs"] = pending
        _atomic_write(path, book)

    _with_lock(root, _do)


def peek_pending_card_cost(payment_intent: str, *, root: Optional[Path] = None) -> dict:
    """The stashed card cost for this payment, or an empty dict."""
    pi = str(payment_intent or "").strip()
    if not pi:
        return {}

    def _do() -> dict:
        book = _load_unlocked(book_path(root=root))
        item = (book.get("pending_card_costs") or {}).get(pi)
        return dict(item) if isinstance(item, dict) else {}

    return _with_lock(root, _do)


def drop_pending_card_cost(
    payment_intent: str,
    *,
    stripe_fee: object = None,
    root: Optional[Path] = None,
) -> None:
    """Drop a stashed cost after it is applied. A newer fee is left in place."""
    pi = str(payment_intent or "").strip()
    if not pi:
        return

    def _do() -> None:
        path = book_path(root=root)
        book = _load_unlocked(path)
        pending = dict(book.get("pending_card_costs") or {})
        item = pending.get(pi)
        if not isinstance(item, dict):
            return
        if stripe_fee is not None:
            have = _as_money(item.get("stripe_fee"))
            want = _as_money(stripe_fee)
            if have is None or want is None or have != want:
                return
        pending.pop(pi, None)
        if pending:
            book["pending_card_costs"] = pending
        else:
            book.pop("pending_card_costs", None)
        _atomic_write(path, book)

    _with_lock(root, _do)



def _drop_charge_rows_already_listed(refunds: list[dict]) -> list[dict]:
    """Drop a charge watermark when a refund id already lists that money.

 charge.refunded and refund.created are the same refund. The paid amount
 uses the larger of the two, so the list should keep the refund id only.
 A watermark that is larger than the refund ids stays, so a charge total
 with no matching refund id is still recorded.
 """
    from money import money

    covered: dict[str, object] = {}
    for item in refunds:
        if str(item.get("kind") or "invoice").strip().casefold() == "fee":
            continue
        if str(item.get("id") or "").startswith("charge:"):
            continue
        part = money(item.get("amount"))
        if part is None or part <= 0:
            continue
        key = str(item.get("payment_intent") or "").strip()
        have = covered.get(key)
        covered[key] = part if have is None else have + part
    kept: list[dict] = []
    for item in refunds:
        ident = str(item.get("id") or "")
        kind = str(item.get("kind") or "invoice").strip().casefold()
        if ident.startswith("charge:") and kind != "fee":
            part = money(item.get("amount"))
            key = str(item.get("payment_intent") or "").strip()
            have = covered.get(key)
            if part is not None and have is not None and have >= part:
                continue
        kept.append(item)
    return kept


def record_stripe_refund(
    number: int,
    *,
    refund_id: str,
    amount: object,
    payment_intent: str,
    charge_id: str = "",
    kind: str = "invoice",
    root: Optional[Path] = None,
) -> dict:
    """Record one Stripe refund on the invoice. The same id applies once.

 An invoice refund lowers the paid amount. The invoice then shows
 refunded or partially refunded. A fee refund does not. A charge
 watermark with the same id grows when Stripe reports a larger total,
 and a replay of the same total does not.
 """
    from money import money

    n = int(number)
    ident = str(refund_id or "").strip()
    if not ident:
        raise JobBooksError("Stripe refund id is missing.")
    pi = str(payment_intent or "").strip()
    if not pi:
        raise JobBooksError("Stripe payment id is missing.")
    dollars = _as_money(amount)
    if dollars is None or dollars < 0:
        raise JobBooksError("Refund amount must be a number.")
    kind_n = "fee" if str(kind or "").strip().casefold() == "fee" else "invoice"
    charge = str(charge_id or "").strip()

    def _do() -> dict:
        path = book_path(root=root)
        book = _load_unlocked(path)
        found = None
        for row in book["rows"]:
            if int(row.get("number") or 0) == n:
                found = row
                break
        if found is None:
            raise JobBooksError(f"Invoice #{n} is not in the book.")
        if dollars == 0:
            return {
                "applied": False,
                "duplicate": True,
                "reason": "nothing to refund",
                "row": dict(found),
            }
        refunds = [
            dict(item)
            for item in (found.get("stripe_refunds") or [])
            if isinstance(item, dict)
        ]
        before = [dict(item) for item in refunds]
        current = None
        for item in refunds:
            if str(item.get("id") or "") == ident:
                current = item
                break
        new_amount = float(dollars)
        if current is None:
            refunds.append(
                {
                    "id": ident,
                    "amount": new_amount,
                    "payment_intent": pi,
                    "charge": charge,
                    "kind": kind_n,
                }
            )
        else:
            old = money(current.get("amount"))
            new = money(new_amount)
            if old is None:
                old = money(0)
            if new is not None and old is not None and new > old:
                current["amount"] = new_amount
                current["kind"] = kind_n
                current["payment_intent"] = pi or str(current.get("payment_intent") or "")
                if charge:
                    current["charge"] = charge
        refunds = _drop_charge_rows_already_listed(refunds)
        if refunds == before:
            return {
                "applied": False,
                "duplicate": True,
                "reason": "refund already recorded",
                "row": dict(found),
            }
        was_status = str(found.get("status") or "").casefold()
        was_amount = amount_paid(found)
        found["stripe_refunds"] = refunds
        _store_amount_paid(found)
        if was_status != "void":
            _apply_paid_status(found)
        _atomic_write(path, book)
        now_amount = amount_paid(found)
        now_status = str(found.get("status") or "").casefold()
        tracked = {"paid", "partially refunded", "refunded"}
        if was_amount != now_amount and (was_status in tracked or now_status == "paid"):
            _sync_close_or_explain(found, book["rows"], root=root)
        return {
            "applied": True,
            "duplicate": False,
            "reason": str(found.get("status") or ""),
            "row": dict(found),
        }

    return _with_lock(root, _do)



def mark_paid(
    number: object,
    *,
    amount: object = None,
    paid_date: object = None,
    method: str = "",
    root: Optional[Path] = None,
) -> dict:
    """Mark paid in the invoice book, then set that job's close.txt ``paid``.

 Optional amount defaults to the full invoice amount. The close.txt value
 is the sum of amount_paid for non-void invoices on the same job, work,
 and year. A partial payment stays status open and still updates close.txt.
 """
    parsed = parse_invoice_number(number)
    root = _series_root(parsed, root)
    label = parsed.display

    def _do() -> dict:
        path = _series_book_path(parsed, root)
        book = _load_unlocked(path)
        found = _find_numbered(book, parsed)
        if found is None:
            raise JobBooksError(f"Invoice #{label} is not in the book.")
        _refuse_company_write_for_test(parsed, found, root)
        if str(found.get("status") or "").casefold() == "void":
            raise JobBooksError(f"Invoice #{label} is void.")
        inv_amt = invoice_amount(found)
        if amount in (None, ""):
            paid = inv_amt if inv_amt is not None else amount_paid(found)
        else:
            paid = _as_money(amount)
            if paid is None:
                raise JobBooksError("Payment amount must be a number.")
        if paid is None:
            paid = 0.0
        day = _as_day(paid_date)
        method_n = str(method or "").strip().casefold()
        if method_n and method_n not in PAYMENT_METHODS:
            raise JobBooksError(
                f"Payment method must be one of {', '.join(PAYMENT_METHODS)}."
            )
        _set_paid_total(
            found,
            float(paid),
            paid_date=day,
            method=method_n,
            source="manual",
        )
        found["paid_date"] = day
        if method_n:
            found["paid_method"] = method_n
        _apply_paid_status(found)
        _atomic_write(path, book)
        _sync_close_or_explain(found, book["rows"], root=root)
        return dict(found)

    return _with_series_lock(parsed, root, _do)


def held_payments(row: dict | None) -> list[dict]:
    """Payments that arrived but were not posted. Empty when there are none."""
    if not isinstance(row, dict):
        return []
    items = row.get("held_payments")
    if not isinstance(items, list):
        return []
    return [dict(item) for item in items if isinstance(item, dict)]


def _dispute_rows(row: dict | None) -> list[dict]:
    """Disputes stored on the invoice, one row per Stripe dispute id."""
    if not isinstance(row, dict):
        return []
    raw = row.get("disputes")
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        ident = str(item.get("dispute_id") or "").strip()
        state = str(item.get("status") or "").strip().casefold()
        if not ident or state not in {"open", "closed"}:
            continue
        out.append(
            {
                "dispute_id": ident,
                "status": state,
                "outcome": str(item.get("outcome") or "").strip(),
            }
        )
    return out


def dispute_flag_text(row: dict | None) -> str:
    """List every dispute. An open one stays visible after another dispute closes."""
    items = _dispute_rows(row)
    if not items:
        return ""
    parts = []
    for item in items:
        ident = item["dispute_id"]
        if item["status"] == "open":
            parts.append(f"{ident} open — the paid amount was not changed")
        else:
            outcome = item["outcome"] or "closed"
            parts.append(f"{ident} closed ({outcome}) — the paid amount was not changed")
    if any(item["status"] == "open" for item in items):
        return "card dispute open — " + "; ".join(parts)
    return "card dispute closed — " + "; ".join(parts)


def held_review_note(row: dict | None) -> str:
    """One line for the invoice card when a payment is waiting on review."""
    bits = []
    for item in held_payments(row):
        amount = str(item.get("amount") or "").strip()
        method = str(item.get("method") or "").strip()
        reason = str(item.get("reason") or "needs review").strip()
        money_bit = f"${amount}" if amount else "payment"
        method_bit = f" {method}" if method else ""
        bits.append(f"{money_bit}{method_bit} — {reason}")
    dispute = dispute_flag_text(row)
    if dispute:
        bits.append(dispute)
    if not bits:
        return ""
    return "Held for review: " + "; ".join(bits)


def find_invoice_number_for_stripe(payment_id: str, *, root: Optional[Path] = None) -> Optional[int]:
    """Invoice whose saved Stripe id matches. Does not create or change a row."""
    key = str(payment_id or "").strip()
    if not key:
        return None
    for row in list_rows(root=root):
        if key in _stripe_ids(row):
            return int(row["number"])
        for item in _payment_entries(row):
            if str(item.get("external_id") or "").strip() == key:
                return int(row["number"])
    return None


def flag_dispute(
    number: int,
    *,
    dispute_id: str,
    status: str,
    outcome: str = "",
    root: Optional[Path] = None,
) -> dict:
    """Flag a card dispute. Does not change the paid amount, the payments, or the status."""
    n = int(number)
    dispute = str(dispute_id or "").strip()
    if not dispute:
        raise JobBooksError("Stripe dispute id is missing.")
    state = str(status or "").strip().casefold()
    if state not in {"open", "closed"}:
        raise JobBooksError("Dispute status must be open or closed.")
    why = " ".join(str(outcome or "").split())

    def _do() -> dict:
        path = book_path(root=root)
        book = _load_unlocked(path)
        found = None
        for row in book["rows"]:
            if int(row.get("number") or 0) == n:
                found = row
                break
        if found is None:
            raise JobBooksError(f"Invoice #{n} is not in the book.")
        rows = _dispute_rows(found)
        current = None
        for item in rows:
            if item["dispute_id"] == dispute:
                current = item
                break
        if current is None:
            rows.append({"dispute_id": dispute, "status": state, "outcome": why})
        elif current["status"] == "closed" and state == "open":
            pass
        else:
            current["status"] = state
            current["outcome"] = why
        found["disputes"] = rows
        _atomic_write(path, book)
        return dict(found)

    return _with_lock(root, _do)


def drop_held_payment(
    number: int,
    payment_intent: str,
    *,
    reason_contains: str = "",
    root: Optional[Path] = None,
) -> dict:
    """Remove one held row for this Stripe id. The paid total is not changed.

 ``reason_contains`` keeps other holds for the same id, such as a decline.
 """
    n = int(number)
    key = str(payment_intent or "").strip()
    needle = " ".join(str(reason_contains or "").casefold().split())
    if not key:
        raise JobBooksError("Stripe payment id is missing.")

    def _do() -> dict:
        path = book_path(root=root)
        book = _load_unlocked(path)
        found = None
        for row in book["rows"]:
            if int(row.get("number") or 0) == n:
                found = row
                break
        if found is None:
            raise JobBooksError(f"Invoice #{n} is not in the book.")
        kept = []
        removed = False
        for item in held_payments(found):
            same = str(item.get("payment_intent") or "").strip() == key
            reason = str(item.get("reason") or "").casefold()
            if same and (not needle or needle in reason):
                removed = True
                continue
            kept.append(item)
        if not removed:
            return dict(found)
        found["held_payments"] = kept
        _atomic_write(path, book)
        return dict(found)

    return _with_lock(root, _do)


def record_held_payment(
    number: int,
    *,
    amount: object,
    paid_date: object = None,
    method: str = "",
    processing_fee: object = 0,
    card_funding: str = "",
    stripe_payment_intent: str = "",
    reason: str = "",
    root: Optional[Path] = None,
) -> dict:
    """Remember a Stripe payment that must not be posted.

 The same payment id is a no-op. ``amount_paid`` is not changed. Void and
 amount-less invoices are accepted so a webhook retry can return cleanly.
 """
    n = int(number)
    added = _as_money(amount)
    if added is None:
        raise JobBooksError("Payment amount must be a number.")
    if added < 0:
        raise JobBooksError("Payment amount cannot be negative.")
    fee = _as_money(0 if processing_fee is None else processing_fee)
    if fee is None:
        raise JobBooksError("Processing fee must be a number.")
    if fee < 0:
        raise JobBooksError("Processing fee cannot be negative.")
    pi = str(stripe_payment_intent or "").strip()
    if not pi:
        raise JobBooksError("Stripe payment id is missing.")
    method_n = str(method or "").strip().casefold()
    why = " ".join(str(reason or "").split()) or "Needs review."

    def _do() -> dict:
        path = book_path(root=root)
        book = _load_unlocked(path)
        found = None
        for row in book["rows"]:
            if int(row.get("number") or 0) == n:
                found = row
                break
        if found is None:
            raise JobBooksError(f"Invoice #{n} is not in the book.")
        held = held_payments(found)
        for item in held:
            if str(item.get("payment_intent") or "").strip() == pi:
                return {
                    "applied": False,
                    "duplicate": True,
                    "reason": "already recorded",
                    "row": dict(found),
                }
        held.append(
            {
                "payment_intent": pi,
                "amount": f"{added:.2f}",
                "date": _as_day(paid_date) if paid_date else "",
                "method": method_n,
                "fee": f"{fee:.2f}",
                "card_funding": str(card_funding or "").strip().casefold()[:32],
                "reason": why,
            }
        )
        found["held_payments"] = held
        _atomic_write(path, book)
        return {
            "applied": True,
            "duplicate": False,
            "reason": why,
            "row": dict(found),
        }

    return _with_lock(root, _do)


def note_charge_started(
    number: int,
    setup_id: str,
    *,
    root: Optional[Path] = None,
) -> dict:
    """Remember that this card setup is about to be charged.

 The note is written before Stripe is called. A second delivery of the
 same setup id does not start another charge. A declined attempt stays
 noted so a retry does not charge again.
 """
    n = int(number)
    key = str(setup_id or "").strip()
    if not key:
        raise JobBooksError("Setup id is missing.")

    def _do() -> dict:
        path = book_path(root=root)
        book = _load_unlocked(path)
        found = None
        for row in book["rows"]:
            if int(row.get("number") or 0) == n:
                found = row
                break
        if found is None:
            raise JobBooksError(f"Invoice #{n} is not in the book.")
        started = [
            str(item).strip()
            for item in (found.get("card_charges_started") or [])
            if str(item).strip()
        ]
        if key in started:
            return {"started": False, "duplicate": True, "row": dict(found)}
        started.append(key)
        found["card_charges_started"] = started
        _atomic_write(path, book)
        return {"started": True, "duplicate": False, "row": dict(found)}

    return _with_lock(root, _do)


def _pending_rows(found: dict) -> list[dict]:
    raw = found.get("card_charges_pending") or []
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, dict) and str(item.get("id") or "").strip()]


def _pending_total(found: dict):
    from decimal import Decimal

    from money import money

    total = Decimal("0.00")
    for item in _pending_rows(found):
        amt = money(item.get("amount"))
        if amt is not None and amt > 0:
            total += amt
    return total


def _consume_pending(found: dict, paid: object, reservation_id: str = "") -> None:
    """A recorded payment covers the reservation with this charge id.

 Other reservations stay, even when they are older. A payment that does
 not name a reservation does not change the list.
 """
    from decimal import Decimal

    from money import money

    key = str(reservation_id or "").strip()
    left = money(paid)
    if not key or left is None or left <= 0:
        return
    kept: list[dict] = []
    for item in _pending_rows(found):
        if str(item.get("id") or "").strip() != key:
            kept.append(item)
            continue
        amt = money(item.get("amount")) or Decimal("0.00")
        if amt <= 0 or amt <= left:
            continue
        nxt = dict(item)
        nxt["amount"] = f"{(amt - left):.2f}"
        kept.append(nxt)
    found["card_charges_pending"] = kept


def begin_card_charge(
    number: int,
    setup_id: str,
    *,
    page_amount: object = None,
    paid_date: object = None,
    root: Optional[Path] = None,
) -> dict:
    """Decide the charge under the same lock that notes the setup id.

 The amount is the smaller of the pay-page amount and the balance still
 owed. When nothing is owed, the setup is held and no charge is started.
 A second delivery of the same setup id does not start another charge.
 """
    from decimal import Decimal

    from money import money

    n = int(number)
    key = str(setup_id or "").strip()
    if not key:
        raise JobBooksError("Setup id is missing.")
    page = money(page_amount) if page_amount not in (None, "") else None
    if page is not None and page < 0:
        page = None
    day = _as_day(paid_date) if paid_date else ""
    nothing_owed = "already paid — card saved, not charged"

    def _do() -> dict:
        path = book_path(root=root)
        book = _load_unlocked(path)
        found = None
        for row in book["rows"]:
            if int(row.get("number") or 0) == n:
                found = row
                break
        if found is None:
            raise JobBooksError(f"Invoice #{n} is not in the book.")
        started = [
            str(item).strip()
            for item in (found.get("card_charges_started") or [])
            if str(item).strip()
        ]
        if key in started:
            return {
                "started": False,
                "duplicate": True,
                "held": False,
                "amount": None,
                "reason": "charge already started",
                "row": dict(found),
            }
        balance = remaining_balance(found)
        owed = money(balance) if balance is not None else None
        pending = _pending_total(found)
        if owed is None:
            owed = Decimal("0.00")
        if pending:
            owed = owed - pending
            if owed < 0:
                owed = Decimal("0.00")
        charge = owed
        if page is not None and page < charge:
            charge = page
        if charge <= 0:
            why = (
                "a card charge is already pending — card saved, not charged"
                if pending > 0 and balance not in (None, 0, 0.0)
                else nothing_owed
            )
            held = held_payments(found)
            for item in held:
                if str(item.get("payment_intent") or "").strip() == key:
                    return {
                        "started": False,
                        "duplicate": True,
                        "held": True,
                        "amount": Decimal("0.00"),
                        "reason": str(item.get("reason") or why),
                        "row": dict(found),
                    }
            held.append(
                {
                    "payment_intent": key,
                    "amount": "0.00",
                    "date": day,
                    "method": "card",
                    "fee": "0.00",
                    "card_funding": "",
                    "reason": why,
                }
            )
            found["held_payments"] = held
            started.append(key)
            found["card_charges_started"] = started
            _atomic_write(path, book)
            return {
                "started": True,
                "duplicate": False,
                "held": True,
                "amount": Decimal("0.00"),
                "reason": why,
                "row": dict(found),
            }
        started.append(key)
        found["card_charges_started"] = started
        pending_rows = _pending_rows(found)
        pending_row = {"id": key, "amount": f"{charge:.2f}"}
        if day:
            pending_row["started"] = day
        pending_rows.append(pending_row)
        found["card_charges_pending"] = pending_rows
        _atomic_write(path, book)
        return {
            "started": True,
            "duplicate": False,
            "held": False,
            "amount": charge,
            "reason": "",
            "row": dict(found),
        }

    return _with_lock(root, _do)


def clear_card_reservation(
    number: int,
    setup_id: str,
    *,
    confirm: bool = False,
    root: Optional[Path] = None,
) -> dict:
    """Drop one stuck card reservation so a later card can be charged.

 Other reservations on the same invoice stay. Use this only after the
 Stripe dashboard shows that card was not charged. If Stripe shows it
 was charged, record it with Paid. Nothing is refunded here.
 """
    if not confirm:
        raise JobBooksError(
            "Confirm before clearing a card reservation. Check Stripe first."
        )
    key = str(setup_id or "").strip()
    if not key:
        raise JobBooksError("Say which reservation to clear.")
    released = release_pending_charge(number, key, root=root)
    if not released:
        raise JobBooksError("That reservation is not on this invoice.")
    n = int(number)

    def _do() -> dict:
        path = book_path(root=root)
        book = _load_unlocked(path)
        for row in book["rows"]:
            if int(row.get("number") or 0) == n:
                return dict(row)
        raise JobBooksError(f"Invoice #{n} is not in the book.")

    return _with_lock(root, _do)


def release_pending_charge(
    number: int,
    setup_id: str,
    *,
    root: Optional[Path] = None,
) -> bool:
    """Drop one reserved amount when that charge did not take the money.

 Returns True when that id was pending. Other reservations stay.
 The setup id stays in card_charges_started so that same event is not
 charged again. A different card page can still charge what is left.
 """
    n = int(number)
    key = str(setup_id or "").strip()
    if not key:
        return False

    def _do() -> bool:
        path = book_path(root=root)
        book = _load_unlocked(path)
        for row in book["rows"]:
            if int(row.get("number") or 0) != n:
                continue
            pending = _pending_rows(row)
            kept = [
                item for item in pending if str(item.get("id") or "").strip() != key
            ]
            if len(kept) == len(pending):
                return False
            row["card_charges_pending"] = kept
            _atomic_write(path, book)
            return True
        return False

    return bool(_with_lock(root, _do))


VOID_CLOSE_STATUS = "void"


def _void_blanks() -> dict:
    blanks = {
        "pay_link_card": "",
        "pay_link_ach": "",
        "pay_link_amount": "",
        "pay_link_fee": "",
        "pay_link_card_id": "",
        "pay_link_ach_id": "",
        "pay_link_card_expires": "",
        "pay_link_off_failed": "",
    }
    blanks.update({f"{name}_live": "" for name in list(blanks)})
    return blanks


def mark_void(number: object, *, clear_links: bool = True, root: Optional[Path] = None) -> dict:
    """Void stays in the book; number is never reused.

 Saved pay-link ids are cleared only when ``clear_links`` is set. That
 clears the test fields and the live fields. A failed Stripe turn-off
 leaves the ids in place so they can be turned off later.

 The job's close.txt is then recomputed from the invoices that are left
 (``sync_close_after_void``). A T- number is voided in its TEST book and
 recomputes the TEST close file. The row is void in the book before
 close.txt is touched: if that write fails, ClosePaidSyncError says so.
 """
    blanks = _void_blanks() if clear_links else {}
    try:
        parsed = parse_invoice_number(number)
    except JobBooksError:
        parsed = None
    if parsed is not None and parsed.series == "test":
        root = _series_root(parsed, root)

        def _do() -> tuple[dict, list]:
            path = _series_book_path(parsed, root)
            book = _load_unlocked(path)
            found = _find_numbered(book, parsed)
            if found is None:
                raise JobBooksError(f"Invoice #{parsed.display} is not in the book.")
            found["status"] = "void"
            found.update(blanks)
            _atomic_write(path, book)
            return dict(found), list(book["rows"])

        saved, rows = _with_series_lock(parsed, root, _do)
    else:
        saved = update_row(number, status="void", root=root, **blanks)
        rows = list(read_book(root=root).get("rows") or [])
    _sync_close_after_void_or_explain(saved, rows, root=root)
    return saved


def paid_void_refusal(row: dict | None) -> str:
    """Why the desk will not void this invoice, and what to do instead. Empty when nothing is paid on it.

 the desk Void button refuses an invoice that has a payment, the way
 void_if_unpaid does for a change order. mark_void itself is unchanged.
 """
    if not isinstance(row, dict):
        return ""
    paid = amount_paid(row)
    if paid <= 0:
        return ""
    # (8:52 PM card): say what to do instead. Money behavior is unchanged: still refused.
    return f"This invoice has ${paid:,.2f} paid. Record a refund of ${paid:,.2f} first, then Void."


def void_if_unpaid(number: int, *, root: Optional[Path] = None) -> dict:
    """Void this invoice only when nothing has been paid on it.

 A payment returns ``paid`` and leaves the row as it was. The check and
 the void share the invoice-book lock.
 """
    n = int(number)
    blanks = {
        "pay_link_card": "",
        "pay_link_ach": "",
        "pay_link_amount": "",
        "pay_link_fee": "",
        "pay_link_card_id": "",
        "pay_link_ach_id": "",
        "pay_link_card_expires": "",
        "pay_link_off_failed": "",
    }
    blanks.update({f"{name}_live": "" for name in list(blanks)})

    def _do() -> dict:
        path = book_path(root=root)
        book = _load_unlocked(path)
        found = None
        for row in book["rows"]:
            if not isinstance(row, dict):
                continue
            try:
                if int(row.get("number") or 0) == n:
                    found = row
                    break
            except (TypeError, ValueError):
                continue
        if found is None:
            return {"missing": True, "paid": False, "void": False}
        if amount_paid(found) > 0:
            return {"missing": False, "paid": True, "void": False, "row": dict(found)}
        newly = str(found.get("status") or "").casefold() != "void"
        if newly:
            found["status"] = "void"
            for key in blanks:
                found[key] = ""
            _atomic_write(path, book)
        return {
            "missing": False,
            "paid": False,
            "void": True,
            "row": dict(found),
            "_newly": newly,
            "_rows": list(book["rows"]),
        }

    result = _with_lock(root, _do)
    newly = bool(result.pop("_newly", False))
    rows = result.pop("_rows", None)
    if newly and rows is not None:
        # close.txt follows the void. The change-order settle that calls this goes on either way,
        # so a failed close.txt write is reported on the result and is not raised here.
        try:
            sync_close_after_void(result["row"], rows, root=root)
        except Exception as exc:  # noqa: BLE001
            if not isinstance(exc, OSError) and type(exc).__name__ != "JobBooksError":
                raise
            # Do not raise: change-order settle has to finish after the book is void.
            result["close_error"] = str(exc)
            note_close_sync_error("void_if_unpaid", exc)
    return result


def close_txt_paid_hint(
    job_key: str,
    *,
    work: str = "",
    year: object = None,
    root: Optional[Path] = None,
) -> str:
    """Read-only books ``paid`` from close.txt when present. Never writes."""
    key = str(job_key or "").strip()
    if not key:
        return ""
    try:
        from job_books import job_folder, read_close_txt

        folder = job_folder(key, root=root, year=year, work=work)
        close_path = folder / "close.txt"
        if not close_path.is_file() and work:
            # House-level close when inner has none
            house = job_folder(key, root=root, year=year, work="")
            close_path = house / "close.txt"
        if not close_path.is_file():
            return ""
        fields = read_close_txt(close_path)
        return str(fields.get("paid") or "").strip()
    except Exception:
        return ""


def invoice_title(number: object) -> str:
    """Customer-facing spreadsheet/PDF title. No job key / job number."""
    try:
        n = int(number)
    except (TypeError, ValueError):
        return "Invoice"
    return f"Invoice #{n}"


def _books_base(root: Optional[Path]) -> Optional[Path]:
    if root is not None:
        return Path(root)
    return books_root(require=False)


def _path_under(base: Path, path: Path) -> bool:
    try:
        Path(path).resolve().relative_to(Path(base).resolve())
    except (OSError, ValueError):
        return False
    return True


def _part_is_gnucash(name: str) -> bool:
    low = str(name or "").casefold()
    return low == "gnucash" or low.endswith(".gnucash")


def _row_year(row: dict | None, *, default_today: bool = False) -> str:
    text = str((row or {}).get("date") or "").strip()
    if len(text) >= 4 and text[:4].isdigit():
        return text[:4]
    if default_today:
        return date.today().isoformat()[:4]
    return ""


def _work_slug(work: str) -> str:
    from job_books import _normalize_work_slug

    return _normalize_work_slug(work)


def _money_dec(value: object):
    from decimal import Decimal

    from money import money

    got = money(value)
    if got is None:
        return Decimal("0.00")
    return got


def ledger_paid_view(
    rows: list | None,
    *,
    job_key: str,
    work: str = "",
    year: str = "",
) -> dict:
    """Non-void amount_paid and a status for one job, work, and year."""
    key = str(job_key or "").strip()
    slug = _work_slug(str(work or ""))
    year_s = str(year or "").strip()
    matched: list[dict] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        if str(row.get("job_key") or "").strip() != key:
            continue
        if _work_slug(str(row.get("work") or "")) != slug:
            continue
        if year_s and _row_year(row) != year_s:
            continue
        matched.append(row)
    nonvoid = [
        row for row in matched if str(row.get("status") or "").casefold() != "void"
    ]
    if not matched:
        status = "none"
    elif not nonvoid:
        status = "void"
    else:
        states = {str(row.get("status") or "").casefold() or "open" for row in nonvoid}
        if states == {"paid"}:
            status = "paid"
        elif states == {"open"}:
            status = "open"
        else:
            status = "mixed"
    total = _money_dec(0)
    for row in nonvoid:
        total += _money_dec(amount_paid(row))
    source = nonvoid or matched
    numbers: list[int] = []
    for row in source:
        try:
            number = int(row.get("number") or 0)
        except (TypeError, ValueError):
            continue
        if number:
            numbers.append(number)
    return {
        "status": status,
        "amount_paid": total,
        "invoice_numbers": [str(n) for n in sorted(set(numbers))],
    }


TIP_NOTE = "paid with extra (tip?)"


def _paid_amounts(close_paid: str, ledger: dict, close_billed: str = ""):
    """Parsed close paid, close billed (or None), ledger amount, and status."""
    from decimal import Decimal

    from money import money

    text = str(close_paid or "").strip()
    ledger_amt = ledger.get("amount_paid")
    if not isinstance(ledger_amt, Decimal):
        ledger_amt = _money_dec(ledger_amt)
    status = str(ledger.get("status") or "none")
    unparseable = bool(text) and money(text) is None
    close_amt = money(text) if text and not unparseable else Decimal("0.00")
    if close_amt is None:
        close_amt = Decimal("0.00")
    billed_text = str(close_billed or "").strip()
    billed_amt = money(billed_text) if billed_text else None
    return close_amt, billed_amt, ledger_amt, status, unparseable


def paid_extra_note(close_paid: str, close_billed: str, ledger: dict) -> str:
    """Note when paid is above billed and the invoice book still agrees.

 Agreement means the book recorded the billed amount as paid, or it
 recorded the higher paid amount (the tip included). Anything else stays
 a real mismatch.
 """
    close_amt, billed_amt, ledger_amt, status, unparseable = _paid_amounts(
        close_paid, ledger, close_billed
    )
    if unparseable or billed_amt is None or billed_amt <= 0 or close_amt <= billed_amt:
        return ""
    book_matches_billed = ledger_amt == billed_amt and status == "paid"
    book_matches_paid = ledger_amt == close_amt and status in {"paid", "mixed"}
    if book_matches_billed or book_matches_paid:
        return TIP_NOTE
    return ""


def paid_mismatch_reason(close_paid: str, ledger: dict, close_billed: str = "") -> str:
    """Empty when close.txt paid agrees with the invoice-book status and amount.

 Paid above billed (a tip on top of the invoice) is not a mismatch when
 the book matches either figure. ``paid_extra_note`` carries that case.
 """
    close_amt, _billed_amt, ledger_amt, status, unparseable = _paid_amounts(
        close_paid, ledger, close_billed
    )
    if unparseable:
        return "close.txt paid is not a number"
    if paid_extra_note(close_paid, close_billed, ledger):
        return ""
    amount_diff = close_amt != ledger_amt
    close_positive = close_amt > 0
    status_diff = False
    if status == "paid" and (not close_positive or amount_diff):
        status_diff = True
    elif close_positive and status in {"none", "void", "open"} and ledger_amt == 0:
        status_diff = True
    if amount_diff and status_diff:
        return "amount and status differ"
    if amount_diff:
        return "amount differs"
    if status_diff:
        return "status differs"
    return ""


def resolve_close_txt(
    job_key: str,
    *,
    work: str = "",
    year: object = None,
    root: Optional[Path] = None,
    create: bool = False,
) -> Optional[Path]:
    """close.txt the invoices page reads for this job.

 Uses the work-folder file when it exists, otherwise the house file.
 ``create=True`` adds the work-folder file when neither exists.
 A read never creates a folder or file.
 """
    from job_books import (
        _job_key_ok,
        is_gnucash_path,
        job_folder,
        overhead_bucket,
    )

    key = str(job_key or "").strip()
    if not key or not _job_key_ok(key):
        return None
    base = _books_base(root)
    if base is None or not Path(base).is_dir():
        return None
    if is_gnucash_path(base):
        return None
    year_s = str(year or "").strip()
    if not (len(year_s) == 4 and year_s.isdigit()):
        return None
    slug = _work_slug(work)
    bucket = overhead_bucket(key)

    def _folder(work_slug: str) -> Optional[Path]:
        if bucket:
            folder = Path(base) / year_s / "overhead" / bucket
        else:
            folder = Path(base) / year_s / "jobs" / key
            if work_slug:
                folder = folder / work_slug
        if is_gnucash_path(folder) or not _path_under(base, folder):
            return None
        return folder

    primary = _folder("" if bucket else slug)
    candidates: list[Path] = []
    if primary is not None:
        candidates.append(primary / "close.txt")
    if slug and not bucket:
        house = _folder("")
        if house is not None:
            candidates.append(house / "close.txt")
    for cand in candidates:
        if cand.is_file() and _path_under(base, cand) and not is_gnucash_path(cand):
            return cand
    if not create or primary is None:
        return None
    if slug and not bucket:
        folder = job_folder(key, root=base, year=year_s, work=slug)
        target = folder / "close.txt"
    else:
        primary.mkdir(parents=True, exist_ok=True)
        target = primary / "close.txt"
    if is_gnucash_path(target) or not _path_under(base, target):
        return None
    return target


def peek_close_paid_and_billed(
    job_key: str,
    *,
    work: str = "",
    year: object = None,
    root: Optional[Path] = None,
) -> tuple[str, str]:
    """Read close.txt paid and billed. Does not create folders. Never opens GnuCash."""
    from job_books import is_gnucash_path, read_close_txt

    path = resolve_close_txt(job_key, work=work, year=year, root=root, create=False)
    if path is None or not path.is_file() or is_gnucash_path(path):
        return "", ""
    fields = read_close_txt(path)
    paid = str(fields.get("paid") or "").strip()
    billed = str(fields.get("billed") or "").strip()
    return paid, billed


def peek_close_paid(
    job_key: str,
    *,
    work: str = "",
    year: object = None,
    root: Optional[Path] = None,
) -> str:
    """Read close.txt paid. Does not create folders or files. Never opens GnuCash."""
    paid, _billed = peek_close_paid_and_billed(
        job_key, work=work, year=year, root=root
    )
    return paid


def sync_close_paid(row: dict, rows: list, *, root: Optional[Path] = None) -> Optional[Path]:
    """Write this job's summed amount_paid into close.txt. No GnuCash."""
    from job_books import _job_key_ok, set_close_paid

    if not isinstance(row, dict):
        return None
    key = str(row.get("job_key") or "").strip()
    if not key:
        return None
    if not _job_key_ok(key):
        raise JobBooksError("Job key is not a folder name, so close.txt was not updated.")
    year = _row_year(row, default_today=True)
    work = str(row.get("work") or "")
    path = resolve_close_txt(key, work=work, year=year, root=root, create=True)
    if path is None:
        raise JobBooksError("Could not find a close.txt for this job.")
    paid = _book_paid(rows, key=key, work=work, year=str(year), close_path=path, root=root)
    set_close_paid(path, f"{paid:.2f}")
    return path


def mixed_no_contract_totals(rows: list, *, key: str, work: str, year: str, close_path: Path,
                             root: Optional[Path]):
    """``(billed, paid)`` of every non-void invoice on a job with no estimate (no contract total) that has both
 contract-type (deposit, progress, final, change) and separate (service, extra) invoices; else None.

 follow-up (ET review of 85db8ff; Ed: "Close a job with no contract total once all its invoices are
 paid."; Nov 21, 9:07 PM ET: on jobs with no contract total, billed and paid count every non-void invoice all
 the time, open or fully paid): billed and paid stand on one basis, all its invoices, in close.txt (invoice save,
 payment sync, void) and in the paid-off check alike. A one-kind job already counts all its invoices. Payments count up to each invoice's amount, as contract_money counts them. A job with an estimate,
 or with only one kind of invoice, keeps its figures as before. Reads only."""
    from decimal import Decimal

    import pay_rules

    anchor = pay_rules.screen_key(key, work, year)
    left = [
        row for row in rows or []
        if isinstance(row, dict) and pay_rules._same_contract(row, anchor)
        and str(row.get("status") or "").casefold() != "void" and invoice_amount(row) is not None
    ]
    if {bool(pay_rules.is_contract(row)) for row in left} != {True, False}:
        return None
    if _has_estimate(close_path, key=key, work=work, root=root):
        return None
    from money import money as _money

    billed = paid = Decimal("0.00")
    for row in left:
        amount = _money(invoice_amount(row)) or Decimal("0.00")
        got = _money(amount_paid(row)) or Decimal("0.00")
        billed += amount
        paid += min(got, amount) if amount > 0 else got
    return billed, paid


def _book_paid(rows: list, *, key: str, work: str, year: str, close_path: Path, root: Optional[Path]):
    """Paid in the book for this job's close.txt.

 Payments on contract invoices. A job with no contract invoice and no estimate
 bills on its service invoices, like the phone schedule, so their payments are paid.
 """
    import pay_rules

    mixed = mixed_no_contract_totals(rows, key=key, work=work, year=year, close_path=close_path, root=root)
    if mixed is not None:
        return mixed[1]                       #: all invoices on a mixed job with no contract total
    figures = pay_rules.contract_money(rows, job_key=key, work=work, year=year)
    paid = figures.paid
    if figures.status == "none":
        paid = _service_only_paid(rows, key=key, work=work, year=str(year), close_path=close_path, root=root, default=paid)
    return paid


def _has_estimate(close_path: Path, *, key: str, work: str, root: Optional[Path]) -> bool:
    try:
        import phone_job

        return phone_job._estimate_contract_total(
            Path(close_path).parent, root=_books_base(root), job_key=key, work=work
        ) is not None
    except Exception:
        return False


def _billed_and_paid_left(rows: list, *, key: str, work: str, year: str, close_path: Path, root: Optional[Path]):
    """``(state, billed, paid)`` from the non-void invoices left on this job.

 ``ledger``: contract invoices (deposit, progress, final, change), or the service
 invoices of a job with no contract invoice and no estimate. The same figures
 sync_close_paid and the paid-off check use. ``leave``: invoices are left, but they
 are separate work on a job that bills another way, so billed is not theirs to set.
 ``none``: nothing billable is left.
 """
    from decimal import Decimal

    import pay_rules

    mixed = mixed_no_contract_totals(rows, key=key, work=work, year=year, close_path=close_path, root=root)
    if mixed is not None:
        return "ledger", mixed[0], mixed[1]   #: all invoices on a mixed job with no contract total
    figures = pay_rules.contract_money(rows, job_key=key, work=work, year=year)
    if figures.has_amount:
        return "ledger", figures.billed, figures.paid
    anchor = pay_rules.screen_key(key, work, year)
    left = [
        row
        for row in rows or []
        if isinstance(row, dict)
        and pay_rules._same_contract(row, anchor)
        and str(row.get("status") or "").casefold() != "void"
        and invoice_amount(row) is not None
    ]
    if not left:
        return "none", Decimal("0.00"), Decimal("0.00")
    try:
        import phone_job

        standin = phone_job._service_invoice_standin(rows, job_key=key, work=work, year=year)
    except ImportError:
        standin = None
    if standin is not None and not _has_estimate(close_path, key=key, work=work, root=root):
        return "ledger", standin[0], standin[1]
    return "leave", Decimal("0.00"), Decimal("0.00")


def sync_close_after_void(row: dict, rows: list, *, root: Optional[Path] = None) -> Optional[Path]:
    """Recompute this job's close.txt after a void, from the invoices that are left.

 The paid-off check first closes or reopens the job as it does after a payment.
 ``billed`` then becomes the sum of the remaining non-void invoices, ``paid`` what
 is recorded on them, and ``remainder`` billed less materials and other, as on an
 invoice save (a closed job keeps its remainder of 0.00). With nothing billable left the file reads billed=0.00 and
 remainder=0.00, and status=void unless the job still has a saved estimate (that
 job is still a quoted job and stays as it was). The next invoice on the job
 opens it again.

 close.txt is copied to close.txt.bak first. A job with no close.txt gets none,
 and a close.txt that never carried a billed amount is left alone when nothing is
 left. No job folder or invoice file is deleted. No GnuCash.
 """
    from decimal import Decimal

    from job_books import _job_key_ok, close_net, patch_close_fields, read_close_txt

    if not isinstance(row, dict):
        return None
    key = str(row.get("job_key") or "").strip()
    if not key or not _job_key_ok(key):
        return None
    year = _row_year(row, default_today=True)
    work = str(row.get("work") or "")
    path = resolve_close_txt(key, work=work, year=year, root=root, create=False)
    if path is None:
        return None
    state, billed, paid = _billed_and_paid_left(
        rows, key=key, work=work, year=str(year), close_path=path, root=root
    )
    if state == "leave":
        return path
    if state == "ledger":
        # Closed and no longer paid off reopens; still paid off stays closed.
        _reconcile_paid_close(row, root=root)
    before = read_close_txt(path)
    updates: dict[str, str] = {}
    if state == "none":
        if not str(before.get("billed") or "").strip():
            return path
        updates["billed"] = "0.00"
        updates["remainder"] = "0.00"
        if not _has_estimate(path, key=key, work=work, root=root):
            updates["status"] = VOID_CLOSE_STATUS
        elif str(before.get("status") or "").strip().casefold() == "closed":
            updates["status"] = "open"
        paid = Decimal("0.00")
    else:
        updates["billed"] = f"{billed:.2f}"
        net = close_net({**before, "billed": updates["billed"]})
        # A closed job keeps the remainder the paid-off close wrote (0.00).
        if net is not None and str(before.get("status") or "").strip().casefold() != "closed":
            updates["remainder"] = f"{net:.2f}"
    import paid_one_place

    if not paid_one_place.enabled() and (str(before.get("paid") or "").strip() or paid > 0):
        updates["paid"] = f"{paid:.2f}"
    if all(str(before.get(name) or "").strip() == value for name, value in updates.items()):
        return path
    patch_close_fields(path, updates)
    return path


def _sync_close_after_void_or_explain(row: dict, rows: list, *, root: Optional[Path] = None) -> None:
    """Recompute close.txt after a void. If that write fails, the book is already saved."""
    try:
        sync_close_after_void(row, rows, root=root)
    except Exception as exc:
        if not isinstance(exc, OSError) and type(exc).__name__ != "JobBooksError":
            raise
        label = str((row or {}).get("number") or "")
        raise ClosePaidSyncError(
            f"Invoice #{label} is void in the invoice book. "
            f"close.txt was not updated: {exc} "
            "Fix the job folder or the close.txt file. The next invoice, payment, or void "
            "on this job writes close.txt again."
        ) from exc


def _reopen_void_close(row: dict, *, root: Optional[Path]) -> None:
    """A new invoice on a job whose close.txt reads void opens it again."""
    key = str((row or {}).get("job_key") or "").strip()
    if not key:
        return
    try:
        from job_books import patch_close_fields, read_close_txt

        path = resolve_close_txt(
            key,
            work=str(row.get("work") or ""),
            year=_row_year(row, default_today=True),
            root=root,
            create=False,
        )
        if path is None:
            return
        if str(read_close_txt(path).get("status") or "").strip().casefold() != VOID_CLOSE_STATUS:
            return
        patch_close_fields(path, {"status": "open", "billed": "", "remainder": ""})
    except Exception:
        return


def _service_only_paid(rows: list, *, key: str, work: str, year: str, close_path: Path, root: Optional[Path], default):
    """Paid on service invoices when the job has no estimate. Otherwise ``default``."""
    try:
        import phone_job
    except ImportError:
        return default
    standin = phone_job._service_invoice_standin(rows, job_key=key, work=work, year=year)
    if standin is None:
        return default
    base = _books_base(root)
    try:
        estimate = phone_job._estimate_contract_total(
            Path(close_path).parent, root=base, job_key=key, work=work
        )
    except Exception:
        return default
    if estimate is not None:
        return default
    return standin[1]


def _close_follows_book(row: dict, rows: list, *, root: Optional[Path] = None) -> bool:
    """True when this job's close.txt paid should take the next payment.

 That is when its paid is blank (a first part payment shows right
 away) or equals the book's total now. A paid typed by hand that is not the book's
 is left alone. No close.txt, or paid in one place: False.
 """
    key = str((row or {}).get("job_key") or "").strip()
    if not key:
        return False
    try:
        year = _row_year(row, default_today=True)
        work = str(row.get("work") or "")
        have, _billed = peek_close_paid_and_billed(key, work=work, year=year, root=root)
    except Exception:
        return False
    import paid_one_place

    if paid_one_place.enabled():
        # Paid in one place: the book is the only paid record, close.txt
        # is left as it was.
        return False
    try:
        path = resolve_close_txt(key, work=work, year=year, root=root, create=False)
    except Exception:
        return False
    if path is None or not path.is_file():
        return False
    if not str(have or "").strip():
        return True
    # The figure sync_close_paid writes, so a service-only job follows the book
    # on a part payment the way a contract job does.
    want = _book_paid(rows, key=key, work=work, year=str(year), close_path=path, root=root)
    got = _as_money(have)
    return got is not None and abs(float(got) - float(want)) < 0.005


def _sync_close_or_explain(row: dict, rows: list, *, root: Optional[Path] = None) -> None:
    """Sync close.txt. If that write fails, the book is already saved.

 The error names the invoice, the saved status, and what to fix. It is
 not a quiet warning.
 """
    number = 0
    try:
        number = int((row or {}).get("number") or 0)
    except (TypeError, ValueError):
        number = 0
    try:
        sync_close_paid(row, rows, root=root)
    except Exception as exc:
        if not isinstance(exc, OSError) and type(exc).__name__ != "JobBooksError":
            raise
        status = str((row or {}).get("status") or "open")
        amt = amount_paid(row if isinstance(row, dict) else {})
        raise ClosePaidSyncError(
            f"Invoice #{number} is saved in the invoice book "
            f"(status {status}, paid ${amt:,.2f}). "
            f"close.txt was not updated: {exc} "
            "Fix the job folder or the close.txt file, then use Paid again "
            "so close.txt matches the invoice book."
        ) from exc


def paid_mismatch_message(
    row: dict,
    close_paid: str,
    *,
    close_billed: str = "",
    root: Optional[Path] = None,
    book_rows: list | None = None,
) -> str:
    """Warning text when this job's close.txt paid disagrees with the invoice book."""
    if not isinstance(row, dict):
        return ""
    key = str(row.get("job_key") or "").strip()
    if not key:
        return ""
    if book_rows is None:
        if root is None:
            book_rows = list(read_book().get("rows") or [])
        else:
            book_rows = load_invoice_rows_readonly(root)
    year = _row_year(row)
    ledger = ledger_paid_view(
        book_rows, job_key=key, work=str(row.get("work") or ""), year=year
    )
    if not paid_mismatch_reason(close_paid, ledger, close_billed):
        return ""
    shown = str(close_paid or "").strip()
    status = str(ledger.get("status") or "")
    # A partial payment stays open and does not write the job file.
    # That is normal. Do not warn about it.
    if status == "open" and not shown:
        return ""
    work = str(row.get("work") or "").strip()
    where = f"{key} / {work}" if work else key
    amt = f"${ledger['amount_paid']:.2f}"
    folder_says = shown or "nothing yet"
    return (
        f"Paid does not match for {where}. "
        f"The invoice book shows {amt} paid, and the invoice is {status}. "
        f"The job file says {folder_says}. "
        f"The invoice book is the record that counts."
    )


def load_invoice_rows_readonly(root: Optional[Path]) -> list:
    """Read invoice-book.json when it is already there. Does not create folders."""
    if root is None:
        return []
    path = Path(root) / "_SYSTEM" / "invoice-book.json"
    if not path.is_file():
        return []
    from job_books import is_gnucash_path

    if is_gnucash_path(path):
        raise JobBooksError("Refusing to read or write a GnuCash file.")
    if not _path_under(root, path):
        raise JobBooksError("Invoice book is outside the books root.")
    book = _load_unlocked(path)
    return [row for row in (book.get("rows") or []) if isinstance(row, dict)]


def _iter_close_files(root: Path) -> list[Path]:
    from job_books import is_gnucash_path

    found: list[Path] = []
    base = Path(root)
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [
            name
            for name in dirnames
            if not name.startswith(".") and not _part_is_gnucash(name)
        ]
        if "close.txt" not in filenames:
            continue
        path = Path(dirpath) / "close.txt"
        if is_gnucash_path(path) or not _path_under(base, path):
            continue
        found.append(path)
    return found


def _describe_close(root: Path, path: Path) -> Optional[dict]:
    import re

    from job_books import is_gnucash_path, job_key_from_folder, read_close_txt

    if is_gnucash_path(path) or not _path_under(root, path):
        return None
    try:
        parts = path.resolve().relative_to(Path(root).resolve()).parts
    except (OSError, ValueError):
        return None
    if len(parts) < 4 or not re.fullmatch(r"\d{4}", parts[0]) or parts[-1] != "close.txt":
        return None
    year = parts[0]
    if parts[1] == "jobs" and len(parts) == 4:
        key, work = parts[2], ""
    elif parts[1] == "jobs" and len(parts) == 5:
        key, work = parts[2], _work_slug(parts[3])
    elif parts[1] == "overhead" and len(parts) == 4:
        key, work = job_key_from_folder(path.parent), ""
    else:
        return None
    fields = read_close_txt(path)
    paid = str(fields.get("paid") or "").strip()
    billed = str(fields.get("billed") or "").strip()
    return {
        "year": year,
        "job_key": key,
        "work": work,
        "path": path,
        "paid": paid,
        "billed": billed,
    }


def scan_paid_records(root: Path) -> list[dict]:
    """Compare close.txt paid with the invoice book. Read-only. No GnuCash."""
    from job_books import _job_key_ok, is_gnucash_path, read_close_txt

    base = Path(root)
    if not base.is_dir():
        raise JobBooksError(f"Books root is not a folder: {base}")
    if is_gnucash_path(base):
        raise JobBooksError("Refusing to read or write a GnuCash file.")
    rows = load_invoice_rows_readonly(base)
    indexed: list[dict] = []
    by_resolved: dict[Path, dict] = {}
    for path in _iter_close_files(base):
        item = _describe_close(base, path)
        if item is None:
            continue
        indexed.append(item)
        by_resolved[path.resolve()] = item

    groups: set[tuple[str, str, str]] = set()
    for row in rows:
        key = str(row.get("job_key") or "").strip()
        if not key:
            continue
        groups.add((_row_year(row), key, _work_slug(str(row.get("work") or ""))))

    used: set[Path] = set()
    records: list[dict] = []

    def _add(year, key, work, paid_text, billed_text, path, ledger, reason, note) -> None:
        rel = ""
        if path is not None:
            try:
                rel = Path(path).resolve().relative_to(base.resolve()).as_posix()
            except (OSError, ValueError):
                rel = ""
        records.append(
            {
                "job_key": key,
                "work": work,
                "year": year,
                "close_txt": rel,
                "close_paid": paid_text,
                "close_billed": billed_text,
                "ledger_status": ledger["status"],
                "ledger_amount": f"{ledger['amount_paid']:.2f}",
                "invoice_numbers": " ".join(ledger["invoice_numbers"]),
                "reason": reason,
                "note": note,
                "mismatch": bool(reason),
            }
        )

    for year, key, work in sorted(groups):
        ledger = ledger_paid_view(rows, job_key=key, work=work, year=year)
        if not _job_key_ok(key):
            reason = ""
            if ledger["status"] == "paid" or ledger["amount_paid"] > 0:
                reason = "job key is not a folder name"
            _add(year, key, work, "", "", None, ledger, reason, "")
            continue
        path = resolve_close_txt(key, work=work, year=year, root=base, create=False)
        paid_text = ""
        billed_text = ""
        if path is not None:
            resolved = path.resolve()
            used.add(resolved)
            item = by_resolved.get(resolved)
            if item is not None:
                paid_text = item["paid"]
                billed_text = item["billed"]
            else:
                fields = read_close_txt(path)
                paid_text = str(fields.get("paid") or "").strip()
                billed_text = str(fields.get("billed") or "").strip()
        reason = paid_mismatch_reason(paid_text, ledger, billed_text)
        note = "" if reason else paid_extra_note(paid_text, billed_text, ledger)
        _add(year, key, work, paid_text, billed_text, path, ledger, reason, note)

    for item in indexed:
        resolved = item["path"].resolve()
        if resolved in used:
            continue
        ledger = ledger_paid_view(
            rows, job_key=item["job_key"], work=item["work"], year=item["year"]
        )
        reason = paid_mismatch_reason(item["paid"], ledger, item["billed"])
        note = "" if reason else paid_extra_note(item["paid"], item["billed"], ledger)
        _add(
            item["year"],
            item["job_key"],
            item["work"],
            item["paid"],
            item["billed"],
            item["path"],
            ledger,
            reason,
            note,
        )

    records.sort(key=lambda rec: (rec["year"], rec["job_key"], rec["work"], rec["close_txt"]))
    return records


def format_paid_report(records: list, root: Path, *, book_note: str = "") -> str:
    """Plain summary, then a ``---`` line, then CSV. No trailing files are written."""
    if book_note:
        lines = [
            "Paid mismatch report",
            f"Books root: {root}",
            book_note,
            "Checked: 0",
            "Mismatches: 0",
            "",
            "No GnuCash file was read or written.",
            "Nothing in the books root was changed.",
        ]
        summary = "\n".join(lines).rstrip() + "\n"
        return summary + "---\n" + _paid_csv([]) + "\n"

    mismatches = [rec for rec in records if rec.get("mismatch")]
    extras = [rec for rec in records if rec.get("note") and not rec.get("mismatch")]
    lines = [
        "Paid mismatch report",
        f"Books root: {root}",
        f"Checked: {len(records)}",
        f"Mismatches: {len(mismatches)}",
        "",
    ]
    if not mismatches:
        lines.append("No mismatches.")
        lines.append("")
    else:
        for rec in mismatches:
            lines.extend(_paid_summary_block(rec, rec["reason"]))
    if extras:
        lines.append("Paid with extra (tip?)")
        lines.append("")
        for rec in extras:
            lines.extend(_paid_summary_block(rec, TIP_NOTE))
    lines.append("No GnuCash file was read or written.")
    lines.append("Nothing in the books root was changed.")
    summary = "\n".join(lines).rstrip() + "\n"
    reported = list(mismatches) + list(extras)
    return summary + "---\n" + _paid_csv(reported) + "\n"


def _paid_summary_block(rec: dict, reason: str) -> list[str]:
    work = rec["work"] or "(house)"
    shown = rec["close_paid"] or "blank"
    nums = rec["invoice_numbers"] or "none"
    billed = rec.get("close_billed") or "blank"
    return [
        f"{rec['job_key']} / {work} / {rec['year']}",
        f"  close.txt paid: {shown}",
        f"  close.txt billed: {billed}",
        f"  invoice book: {rec['ledger_status']}, ${rec['ledger_amount']}, invoices {nums}",
        f"  {reason}",
        "",
    ]


def _paid_csv(records: list) -> str:
    import csv
    import io

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(
        [
            "job_key",
            "work",
            "year",
            "close_txt",
            "close_paid",
            "ledger_status",
            "ledger_amount_paid",
            "invoice_numbers",
            "reason",
        ]
    )
    for rec in records:
        writer.writerow(
            [
                rec["job_key"],
                rec["work"],
                rec["year"],
                rec["close_txt"],
                rec["close_paid"],
                rec["ledger_status"],
                rec["ledger_amount"],
                rec["invoice_numbers"],
                rec.get("note") or rec["reason"],
            ]
        )
    return buf.getvalue().rstrip("\n")


def invoice_book_state(root: Path) -> str:
    """``missing``, ``empty``, or ``ready``. Does not create folders.

 A missing file and a file with no invoice rows are both "no invoice book yet"
 for the mismatch report. A corrupt file still raises.
 """
    from job_books import is_gnucash_path

    path = Path(root) / "_SYSTEM" / "invoice-book.json"
    if is_gnucash_path(path):
        raise JobBooksError("Refusing to read or write a GnuCash file.")
    if not path.is_file():
        return "missing"
    if not _path_under(root, path):
        raise JobBooksError("Invoice book is outside the books root.")
    book = _load_unlocked(path)
    rows = [row for row in (book.get("rows") or []) if isinstance(row, dict)]
    if not rows:
        return "empty"
    return "ready"


_BACKFILL_DATE_KEYS = ("date", "invoice_date", "paid_date")


def _explicit_close_date(text: str) -> str:
    """First date=, invoice_date=, or paid_date= value that looks like a day."""
    found: dict[str, str] = {}
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip().casefold()
        value = value.strip()
        if key not in _BACKFILL_DATE_KEYS or len(value) < 10:
            continue
        day = value[:10]
        if len(day) == 10 and day[4] == "-" and day[7] == "-" and day[:4].isdigit():
            found[key] = day
    for key in _BACKFILL_DATE_KEYS:
        if key in found:
            return found[key]
    return ""


def propose_invoice_backfill(root: Path) -> list[dict]:
    """Proposed invoice rows from close.txt. Read-only. Does not seed the book.

 One row per close.txt that has a billed or paid value. Date comes from a
 date / invoice_date / paid_date line when one is present. The year column
 is the job folder year. GnuCash paths are skipped.
 """
    from decimal import Decimal

    from job_books import is_gnucash_path
    from money import money

    base = Path(root)
    if not base.is_dir():
        raise JobBooksError(f"Books root is not a folder: {base}")
    if is_gnucash_path(base):
        raise JobBooksError("Refusing to read or write a GnuCash file.")
    proposed: list[dict] = []
    for path in _iter_close_files(base):
        item = _describe_close(base, path)
        if item is None:
            continue
        billed_s = item["billed"]
        paid_s = item["paid"]
        if not billed_s and not paid_s:
            continue
        try:
            raw = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise JobBooksError(f"Could not read {path.name}: {exc}") from exc
        billed = money(billed_s) if billed_s else None
        paid = money(paid_s) if paid_s else None
        notes: list[str] = []
        if billed_s and billed is None:
            notes.append("billed is not a number")
        if paid_s and paid is None:
            notes.append("paid is not a number")
        day = _explicit_close_date(raw)
        if not day:
            notes.append("no date in close.txt")
        status = "open"
        if paid is not None and billed is not None and billed > 0 and paid > billed:
            status = "paid"
            notes.append(TIP_NOTE)
        elif paid is not None and billed is not None and paid >= billed and billed > 0:
            status = "paid"
        elif paid is not None and paid > 0 and billed is None:
            status = "paid"
            notes.append("no billed amount")
        try:
            rel = path.resolve().relative_to(base.resolve()).as_posix()
        except (OSError, ValueError):
            continue
        amount = f"{billed:.2f}" if isinstance(billed, Decimal) else ""
        amount_paid = f"{paid:.2f}" if isinstance(paid, Decimal) else ""
        proposed.append(
            {
                "job_key": item["job_key"],
                "work": item["work"],
                "year": item["year"],
                "billed": billed_s,
                "paid": paid_s,
                "date": day,
                "proposed_status": status,
                "proposed_amount": amount,
                "proposed_amount_paid": amount_paid,
                "close_txt": rel,
                "note": "; ".join(notes),
            }
        )
    proposed.sort(key=lambda row: (row["year"], row["job_key"], row["work"], row["close_txt"]))
    return proposed


def format_backfill_csv(rows: list) -> str:
    """CSV only. Does not write a file."""
    import csv
    import io

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(
        [
            "job_key",
            "work",
            "year",
            "billed",
            "paid",
            "date",
            "proposed_status",
            "proposed_amount",
            "proposed_amount_paid",
            "close_txt",
            "note",
        ]
    )
    for row in rows:
        writer.writerow(
            [
                row["job_key"],
                row["work"],
                row["year"],
                row["billed"],
                row["paid"],
                row["date"],
                row["proposed_status"],
                row["proposed_amount"],
                row["proposed_amount_paid"],
                row["close_txt"],
                row["note"],
            ]
        )
    return buf.getvalue().rstrip("\n") + "\n"


_PAST_TEST_INVOICE_IDS = frozenset(range(1003, 1011))
_PAST_TEST_NAME_FIELDS = ("job_key", "customer_name", "customer", "name")


def _past_test_markers(row: dict) -> tuple[str, ...]:
    """Work is not a marker. A company write still uses ``_row_is_test``."""
    from test_paths import is_test_label

    found: list[str] = []

    def add(token: object) -> None:
        text = " ".join(str(token or "").split())
        if text and text not in found:
            found.append(text)

    try:
        parsed = payment_detail.parse_invoice_number(row.get("number"))
    except payment_detail.NumberError:
        parsed = None
    if parsed is not None and parsed.series == "test":
        add(parsed.display)
    if parsed is not None and parsed.series == "company" and parsed.n in _PAST_TEST_INVOICE_IDS:
        add(parsed.display)
    for field in _PAST_TEST_NAME_FIELDS:
        text = row.get(field)
        if is_test_label(text):
            add(text)
    return tuple(found)


def _past_test_gnucash_keys(rows: list[dict]) -> list[str]:
    keys: list[str] = []
    for row in rows:
        for token in _past_test_markers(row):
            if token.isdigit() or len(token) < 4 or token in keys:
                continue
            keys.append(token)
    return keys


def test_record_report(root: Path) -> dict:
    base = Path(root).resolve()
    company_rows: list[dict] = []
    matched: list[dict] = []
    for path in (book_path(root=base), test_book_path(root=base)):
        if not path.is_file() or path.is_symlink() or not _path_under(base, path):
            continue
        for row in _load_unlocked(path).get("rows") or []:
            if not isinstance(row, dict) or not _past_test_markers(row):
                continue
            matched.append(row)
            customer = str(
                row.get("customer_name") or row.get("customer") or row.get("name") or ""
            ).strip()
            company_rows.append(
                {
                    "number": row.get("number"),
                    "job_key": str(row.get("job_key") or "").strip(),
                    "work": str(row.get("work") or "").strip(),
                    "customer": customer,
                    "date": str(row.get("date") or "")[:10],
                }
            )
    hits = _gnucash_hits(base, matched)
    return {"company_rows": company_rows, "gnucash_hits": hits}


def _gnucash_hits(base: Path, rows: list[dict]) -> list[dict]:
    keys = _past_test_gnucash_keys(rows)
    if not keys:
        return []
    found: list[dict] = []
    if not base.is_dir():
        return found
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        current = Path(dirpath)
        if current.is_symlink() or not _path_under(base, current):
            dirnames[:] = []
            continue
        dirnames[:] = [name for name in dirnames if not (current / name).is_symlink()]
        for name in filenames:
            if not name.casefold().endswith(".gnucash"):
                continue
            path = current / name
            if path.is_symlink() or not path.is_file() or not _path_under(base, path):
                continue
            if "RemediationTech" in str(path):
                continue
            for hit in _gnucash_file_hits(path, keys):
                try:
                    shown = str(path.resolve().relative_to(base))
                except ValueError:
                    continue
                hit["path"] = shown
                found.append(hit)
    return found


def _gnucash_file_hits(path: Path, keys: list[str]) -> list[dict]:
    import sqlite3

    hits: list[dict] = []
    try:
        uri = path.resolve().as_uri() + "?mode=ro&immutable=1"
        conn = sqlite3.connect(uri, uri=True)
    except (OSError, sqlite3.Error):
        conn = None
    if conn is not None:
        try:
            try:
                queried = conn.execute(
                    "SELECT t.description, IFNULL(s.memo, '') "
                    "FROM transactions t LEFT JOIN splits s ON s.tx_guid = t.guid"
                )
                pairs = [(str(desc or ""), str(memo or "")) for desc, memo in queried]
            except sqlite3.Error:
                pairs = []
        finally:
            conn.close()
        for desc, memo in pairs:
            blob = f"{desc} {memo}"
            for key in keys:
                if key and key in blob:
                    hits.append({"job_key": key, "description": desc or memo})
                    break
        if hits or pairs:
            return hits
    try:
        raw = path.read_bytes()
    except OSError:
        return []
    if raw[:2] == b"\x1f\x8b":
        import gzip

        try:
            raw = gzip.decompress(raw)
        except OSError:
            return []
    try:
        text = raw.decode("utf-8", errors="ignore")
    except Exception:
        return []
    for key in keys:
        if key and key in text:
            hits.append({"job_key": key, "description": key})
    return hits
