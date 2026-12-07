"""One paid record, behind TRT_PAID_ONE_PLACE (off unless yes, true, on, or 1).

The invoice book lives in <books>/_SYSTEM/invoice-book.json, next to
job-quote-book.json. Seeding writes an empty book. Past jobs are never
filled in. A close.txt import is a dry-run report and does not write.

When close.txt paid and the ledger differ, the invoices page can offer
"use close.txt amount". That copies the close.txt figure onto the ledger
after the existing invoice-book backup. It does not change close.txt.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Optional

from job_books import JobBooksError, is_gnucash_path


def enabled() -> bool:
    """On when TRT_PAID_ONE_PLACE is yes, true, on, or 1."""
    import env_switch

    return env_switch.on("TRT_PAID_ONE_PLACE")


def _require_flag() -> None:
    if not enabled():
        raise JobBooksError("Paid in one place is off.")


def _root(root: Path) -> Path:
    base = Path(root)
    if not base.is_dir():
        raise JobBooksError(f"Books root is not a folder: {base}")
    if is_gnucash_path(base):
        raise JobBooksError("Refusing to read or write a GnuCash file.")
    return base


def ensure_empty_invoice_book(*, root: Path) -> Optional[Path]:
    """Create an empty invoice book beside the job-quote book.

 Does nothing when the flag is off. An existing book is left as it is.
 close.txt files are not read into the book.
 """
    if not enabled():
        return None
    import invoice_book

    base = _root(root)
    system = base / "_SYSTEM"
    if is_gnucash_path(system):
        raise JobBooksError("Refusing to read or write a GnuCash file.")
    system.mkdir(exist_ok=True)
    path = system / "invoice-book.json"
    if is_gnucash_path(path):
        raise JobBooksError("Refusing to read or write a GnuCash file.")
    if path.is_file():
        return path
    invoice_book._atomic_write(path, invoice_book._empty_book())
    return path


def import_dry_run(root: Path, *, confirm: bool = False) -> dict:
    """Report proposed rows from close.txt. Never writes the invoice book.

 ``confirm`` is accepted and ignored. An import stays a dry run.
 """
    _require_flag()
    import invoice_book

    base = _root(root)
    book = base / "_SYSTEM" / "invoice-book.json"
    before = book.read_bytes() if book.is_file() else None
    rows = invoice_book.propose_invoice_backfill(base)
    after = book.read_bytes() if book.is_file() else None
    if before != after:
        raise JobBooksError("Import changed the invoice book.")
    return {
        "dry_run": True,
        "wrote": False,
        "confirm_ignored": bool(confirm),
        "rows": rows,
    }


def _close_path(row: dict, root: Path):
    import invoice_book

    key = str(row.get("job_key") or "").strip()
    return invoice_book.resolve_close_txt(
        key,
        work=str(row.get("work") or ""),
        year=str(row.get("date") or "")[:4],
        root=root,
        create=False,
    )


def _close_extra(path: Optional[Path]) -> dict:
    """paid_date= and method= on close.txt. A date= line is not a payment date."""
    found = {"paid_date": "", "method": ""}
    if path is None or not Path(path).is_file():
        return found
    for raw in Path(path).read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip().casefold()
        value = value.strip()
        if key == "paid_date" and not found["paid_date"]:
            found["paid_date"] = value[:10]
        elif key == "method" and not found["method"]:
            found["method"] = value.casefold()
    return found


def _real_day(value: object) -> str:
    text = str(value or "").strip()[:10]
    if not text:
        return ""
    try:
        return datetime.strptime(text, "%Y-%m-%d").date().isoformat()
    except ValueError:
        return ""


def _real_method(value: object) -> str:
    import invoice_book

    text = str(value or "").strip().casefold()
    return text if text in invoice_book.PAYMENT_METHODS else ""


def _timestamped_book_backup(path: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    dest = path.with_name(f"{path.name}.{stamp}.bak")
    dest.write_bytes(path.read_bytes())
    return dest


def _payment_rows(found: dict) -> list:
    """Saved payment dicts, including a row that has no amount."""
    import invoice_book

    stored = found.get("payments") if isinstance(found, dict) else None
    if isinstance(stored, list) and stored:
        return [dict(item) if isinstance(item, dict) else item for item in stored]
    return [dict(item) for item in invoice_book.payments_for_display(found)]


def _stripe_payment_total(entries: list):
    import invoice_book
    from money import money

    total = money(0)
    for entry in entries:
        if not isinstance(entry, dict) or not invoice_book._payment_is_stripe(entry):
            continue
        part = money(entry.get("amount"))
        if part is not None and total is not None:
            total += part
    return money(total)


def _shrink_manual_payments(entries: list, remove):
    """Reduce manual payments from the end.

 A Stripe payment is copied unchanged, including its fee fields. An entry
 with no amount is kept. Returns the new list and whatever is still left
 to remove. A leftover above zero means the manual payments were not enough.
 """
    import invoice_book
    from money import money

    left = money(remove)
    if left is None:
        raise JobBooksError("Payment amount must be a number.")
    kept_rev: list = []
    for entry in reversed(entries):
        if not isinstance(entry, dict):
            kept_rev.append(entry)
            continue
        if invoice_book._payment_is_stripe(entry) or left <= 0:
            kept_rev.append(dict(entry))
            continue
        amt = money(entry.get("amount"))
        if amt is None:
            kept_rev.append(dict(entry))
            continue
        if amt <= left:
            left = money(left - amt)
            continue
        shrunk = dict(entry)
        shrunk["amount"] = float(money(amt - left))
        left = money(0)
        kept_rev.append(shrunk)
    kept_rev.reverse()
    return kept_rev, left


def _date_and_method(extra: dict, paid_date: object, method: object) -> tuple[str, str]:
    """Use close.txt or the page. A disagreement is a conflict, not a silent pick."""
    close_day = _real_day(extra.get("paid_date"))
    typed_day = _real_day(paid_date)
    close_method = _real_method(extra.get("method"))
    typed_method = _real_method(method)
    problems: list[str] = []
    if close_day and typed_day and close_day != typed_day:
        problems.append(
            f"Payment date on close.txt is {close_day}. "
            f"The date you entered is {typed_day}."
        )
    if close_method and typed_method and close_method != typed_method:
        problems.append(
            f"Payment method on close.txt is {close_method}. "
            f"The method you entered is {typed_method}."
        )
    if problems:
        raise JobBooksError(" ".join(problems) + " Nothing was written.")
    day = close_day or typed_day
    how = close_method or typed_method
    if not day:
        raise JobBooksError(
            "Enter the payment date. close.txt has no paid date, "
            "and today's date was not used."
        )
    if not how:
        raise JobBooksError("Enter the payment method. It was not stored.")
    return day, how


def use_close_txt_amount(
    number: int,
    *,
    root: Path,
    paid_date: object = None,
    method: object = None,
) -> dict:
    """Set this invoice's payments so the job matches close.txt.

 The payment list is what later payments add to. A close.txt total above
 this invoice is refused. A lower total reduces manual payments only.
 A Stripe payment is never reduced, and a target under the Stripe total
 is refused. The new payment's date is ``paid_date=`` on close.txt or the
 date entered on the page. A ``date=`` line is not a payment date. When
 both dates or both methods are present and they differ, nothing is written.
 Today's date is not filled in. A timestamped copy of the invoice book is
 taken first. close.txt is not written.
 """
    _require_flag()
    import invoice_book
    from money import money

    n = int(number)
    base = _root(root)

    def _do() -> dict:
        path = invoice_book.book_path(root=base)
        if is_gnucash_path(path):
            raise JobBooksError("Refusing to read or write a GnuCash file.")
        book = invoice_book._load_unlocked(path)
        found = None
        for row in book["rows"]:
            if int(row.get("number") or 0) == n:
                found = row
                break
        if found is None:
            raise JobBooksError(f"Invoice #{n} is not in the book.")
        key = str(found.get("job_key") or "").strip()
        work = str(found.get("work") or "")
        year = str(found.get("date") or "")[:4]
        close_paid, _billed = invoice_book.peek_close_paid_and_billed(
            key, work=work, year=year, root=base
        )
        target = money(close_paid) if str(close_paid or "").strip() else None
        if target is None:
            raise JobBooksError("close.txt has no paid amount to use.")
        extra = _close_extra(_close_path(found, base))
        rows = list(book["rows"])
        ledger = invoice_book.ledger_paid_view(rows, job_key=key, work=work, year=year)
        have = money(ledger.get("amount_paid"))
        if have is None:
            raise JobBooksError("Payment amount must be a number.")
        gap = money(target - have)
        if gap is None:
            raise JobBooksError("Payment amount must be a number.")
        if gap == 0:
            return dict(found)
        row_paid = money(invoice_book.amount_paid(found))
        if row_paid is None:
            raise JobBooksError("Payment amount must be a number.")
        new_paid = money(row_paid + gap)
        if new_paid is None or new_paid < 0:
            raise JobBooksError(
                "close.txt paid is less than the other invoices on this job."
            )
        invoice_total = money(found.get("amount"))
        if invoice_total is None:
            raise JobBooksError(f"Invoice #{n} has no amount.")
        if new_paid > invoice_total:
            raise JobBooksError(
                f"close.txt paid {target} is above invoice #{n} total {invoice_total}. "
                "Nothing was written."
            )
        if gap > 0:
            day, how = _date_and_method(extra, paid_date, method)
            _timestamped_book_backup(path)
            invoice_book._remember_payment(
                found,
                amount=float(gap),
                paid_date=day,
                method=how,
                source="close.txt",
            )
            found["paid_date"] = day
            found["paid_method"] = how
        else:
            entries = _payment_rows(found)
            stripe_total = _stripe_payment_total(entries)
            if stripe_total is None or new_paid < stripe_total:
                raise JobBooksError(
                    f"close.txt paid {target} is below the Stripe payments "
                    f"of {stripe_total}. A Stripe payment was not reduced. "
                    "Nothing was written."
                )
            kept, leftover = _shrink_manual_payments(entries, money(-gap))
            if leftover is None or leftover > 0:
                raise JobBooksError(
                    f"close.txt paid {target} is below the Stripe payments "
                    f"of {stripe_total}. A Stripe payment was not reduced. "
                    "Nothing was written."
                )
            _timestamped_book_backup(path)
            found["payments"] = kept
            invoice_book._store_amount_paid(found, kept)
        invoice_book._apply_paid_status(found)
        invoice_book._atomic_write(path, book)
        return dict(found)

    return invoice_book._with_lock(base, _do)
