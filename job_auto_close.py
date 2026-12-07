"""Lab phone auto-close when paid-in-full + tipping books are posted.

Writes close.txt only (status=closed to match existing closed lab jobs).
Does not reverse GnuCash. Live / RemediationTech paths are never opened here.
"""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Optional

from money import money

import job_books
import phone_job

CLOSED_STATUS = "closed"
OPEN_STATUS = "open"
COSTS_INCOMPLETE_WARNING = (
    "Costs incomplete — add receipts / job costs when you can. "
    "Close is not blocked."
)


def _dec(value) -> Decimal:
    amt = money(value)
    return amt if amt is not None else Decimal("0.00")


def job_has_costs(work_dir: Path, *, root: Path) -> bool:
    """True when materials/other on close.txt or an existing receipts summary/files."""
    close_path = Path(work_dir) / "close.txt"
    if close_path.is_file() and not close_path.is_symlink():
        fields = job_books.read_close_txt(close_path)
        if (fields.get("materials") or "").strip() or (fields.get("other") or "").strip():
            return True
    try:
        receipts = phone_job.receipts_view(Path(root), Path(work_dir))
    except Exception:
        receipts = {}
    if receipts.get("linked") and receipts.get("summary"):
        return True
    for name in ("receipts", "costs"):
        folder = Path(work_dir) / name
        if not folder.is_dir() or folder.is_symlink():
            continue
        try:
            for path in folder.iterdir():
                if path.is_file() and not path.is_symlink() and path.suffix.casefold() == ".json":
                    if not path.name.startswith("."):
                        return True
        except OSError:
            continue
    return False


def income_fees_summary(work_dir: Path, *, root: Path) -> dict:
    """Income (gross cleared) + disclosed/stored Stripe fees on paid phone rows."""
    income = Decimal("0.00")
    fees = Decimal("0.00")
    base = Path(root)
    folder = Path(work_dir)
    for row in phone_job._read_json_dir(base, folder / phone_job.DEPOSIT_DIR):
        if str(row.get("status") or "").strip().casefold() != "paid":
            continue
        income += _dec(row.get("amount"))
        fees += _dec(row.get("fee"))
    payments_name = getattr(phone_job, "PAYMENTS_DIR", "")
    if payments_name:
        for row in phone_job._read_json_dir(base, folder / payments_name):
            if str(row.get("status") or "").strip().casefold() not in {"logged", "paid"}:
                continue
            income += _dec(row.get("amount"))
    return {
        "income_total": f"{income:.2f}",
        "stripe_fees_total": f"{fees:.2f}",
    }


def close_view_for_phone(
    job_key: str,
    *,
    year: object,
    work: str,
    root: str = "",
) -> dict:
    """Phone closed-invoice summary. Safe when the job is still open."""
    base, work_dir = phone_job.locate_work_dir(job_key, year=year, work=work, root=root)
    sched = phone_job.schedule_summary(
        job_key, year=year, work=work, root=root, work_dir=work_dir, base=base
    )
    close_path = work_dir / "close.txt"
    fields = job_books.read_close_txt(close_path) if close_path.is_file() else {}
    status = str(fields.get("status") or OPEN_STATUS).strip() or OPEN_STATUS
    is_closed = status.casefold() == CLOSED_STATUS
    paid = _dec(sched.get("paid_to_date") or fields.get("paid") or "0")
    if not str(sched.get("contract_total") or "").strip() and str(fields.get("paid") or "").strip():
        # follow-up: with no contract total, close.txt carries paid on the all-invoices basis (a final plus
        # a service invoice counts both); the schedule counts contract-type invoices only.
        paid = _dec(fields.get("paid"))
    contract_raw = sched.get("contract_total") or ""
    contract = _dec(contract_raw) if str(contract_raw).strip() else None
    leftover = Decimal("0.00") if is_closed or (contract is not None and paid >= contract) else _dec(
        sched.get("leftover") or "0"
    )
    has_costs = job_has_costs(work_dir, root=base) if work_dir.is_dir() else False
    money_bits = income_fees_summary(work_dir, root=base) if work_dir.is_dir() else {
        "income_total": "0.00",
        "stripe_fees_total": "0.00",
    }
    note = ""
    if close_path.is_file():
        try:
            for line in close_path.read_text(encoding="utf-8").splitlines():
                if line.startswith("note="):
                    note = line.split("=", 1)[1].strip()
                    break
        except OSError:
            note = ""
    return {
        "close_status": status,
        "is_closed": is_closed,
        "billed": str(fields.get("billed") or "").strip(),
        "paid_to_date": f"{paid:.2f}",
        "contract_total": f"{contract:.2f}" if contract is not None else str(contract_raw or ""),
        "leftover": f"{leftover:.2f}",
        "overpay": "",
        "overpay_note": str(sched.get("customer_credit_label") or "").strip(),
        "customer_credit_label": str(sched.get("customer_credit_label") or "").strip(),
        "income_total": money_bits["income_total"],
        "stripe_fees_total": money_bits["stripe_fees_total"],
        "has_costs": has_costs,
        "costs_incomplete": bool(is_closed and not has_costs),
        "costs_warning": COSTS_INCOMPLETE_WARNING if (is_closed and not has_costs) else "",
        "close_note": note,
        "display_status": "Done" if is_closed else status,
    }


def _open_invoice(base: Path, job_key: str, work: str, year: object):
    """True when any invoice on this job still has a balance. None if the book cannot be read."""
    import invoice_book
    import pay_rules

    try:
        book = invoice_book.read_book(root=Path(base))
    except Exception:
        return None
    rows = book.get("rows") if isinstance(book, dict) else None
    if not isinstance(rows, list):
        return None
    key = pay_rules.screen_key(job_key, work, year)
    for row in rows:
        if isinstance(row, dict) and pay_rules._same_contract(row, key) and pay_rules._open_balance(row):
            return True
    return False


def _all_invoices_paid(base: Path, job_key: str, work: str, year: object) -> tuple[bool, Decimal, Decimal]:
    """ (Ed, Nov 21, 7:15 PM ET: "Close a job with no contract total once all its invoices are paid.").

 (paid off, billed, paid) from the invoice book, read only. Every non-void invoice on this job must be paid in
 full: each has no balance left, and the paid sum is at least the billed sum, which is above $N. Void invoices do
 not count. A job with no non-void invoice is not paid off."""
    import invoice_book
    import pay_rules

    try:
        book = invoice_book.read_book(root=Path(base))
    except Exception:
        return False, Decimal("0.00"), Decimal("0.00")
    key = pay_rules.screen_key(job_key, work, year)
    billed = paid = Decimal("0.00")
    count = 0
    for row in (book.get("rows") if isinstance(book, dict) else None) or []:
        if not isinstance(row, dict) or not pay_rules._same_contract(row, key):
            continue
        if str(row.get("status") or "").casefold() == "void":
            continue
        amount = money(invoice_book.invoice_amount(row))
        left = money(invoice_book.remaining_balance(row))
        if amount is None or left is None or left > 0:
            return False, billed, paid
        count += 1
        billed += amount
        got = money(invoice_book.amount_paid(row)) or Decimal("0.00")
        paid += min(got, amount) if amount > 0 else got        # up to each invoice, as contract_money counts
    return (count > 0 and billed > 0 and paid >= billed), billed, paid


def sync_paid_close(
    job_key: str,
    *,
    year: object,
    work: str,
    root: str = "",
    payment_date: str = "",
) -> dict:
    """Close when the contract is paid off. Reopen when a balance is open again.

 Cash, check, and the card webhook all call this. It writes close.txt only.
 A second call with the same balances leaves the file as it is. A TEST job
 is skipped, except in the TEST-only books root, where its close.txt
 follows the TEST book the same way.
 """
    import invoice_book as _invoice_book

    if phone_job.is_test_label(job_key) and not _invoice_book.is_test_books_root(root):
        return {"ok": True, "closed": False, "reopened": False, "reason": "test job"}
    try:
        base, work_dir = phone_job.locate_work_dir(job_key, year=year, work=work, root=root)
    except phone_job.PhoneJobError as exc:
        return {"ok": False, "closed": False, "reopened": False, "reason": str(exc)}
    if not work_dir.is_dir():
        return {"ok": False, "closed": False, "reopened": False, "reason": "job folder missing"}
    close_path = work_dir / "close.txt"
    fields = job_books.read_close_txt(close_path) if close_path.is_file() else {}
    is_closed = str(fields.get("status") or "").strip().casefold() == CLOSED_STATUS
    open_invoice = _open_invoice(base, job_key, work, year)
    if open_invoice is None:
        return {"ok": False, "closed": is_closed, "reopened": False, "reason": "invoice book unreadable"}
    sched = phone_job.schedule_summary(
        job_key, year=year, work=work, root=root, work_dir=work_dir, base=base
    )
    contract = money(sched.get("contract_total"))
    paid = _dec(sched.get("paid_to_date"))
    credit = money(sched.get("credit_owed")) or Decimal("0.00")
    if credit > 0:
        return {
            "ok": True,
            "closed": False,
            "reopened": False,
            "reason": "credit owed",
            "paid_to_date": f"{paid:.2f}",
            "contract_total": f"{contract:.2f}" if contract is not None else "",
        }
    no_contract = contract is None or contract <= 0
    if no_contract:
        # (Ed, Nov 21): no contract total -> paid off once every non-void invoice is paid in full.
        all_paid, billed_sum, paid_sum = _all_invoices_paid(base, job_key, work, year)
        paid_off = all_paid and not open_invoice
        if paid_off:
            paid = paid_sum
    else:
        paid_off = (
            contract is not None
            and contract > 0
            and paid >= contract
            and not open_invoice
        )
    if paid_off and is_closed:
        view = close_view_for_phone(job_key, year=year, work=work, root=root)
        return {
            "ok": True,
            "closed": True,
            "already_closed": True,
            "reopened": False,
            "reason": "already closed",
            "view": view,
        }
    if paid_off:
        tip_day = str(payment_date or "").strip()[:10]
        if not tip_day:
            tip_day = str(phone_job._now())[:10]
        if no_contract:
            note_bits = [
                f"Auto-closed when every invoice was paid {tip_day} "
                f"(paid ${paid:.2f} / billed ${billed_sum:.2f}, no contract total)"
            ]
        else:
            note_bits = [
                f"Auto-closed on final payment {tip_day} (paid ${paid:.2f} / contract ${contract:.2f})"
            ]
        updates = {
            "status": CLOSED_STATUS,
            "paid": f"{paid:.2f}",
            "balance": "0.00",
            "remainder": "0.00",
            "note": "; ".join(note_bits),
        }
        if not close_path.is_file():
            updates["job_key"] = f"{job_key}/{work}" if work else str(job_key)
            updates["last_name"] = str(job_key).split("_", 1)[0]
        try:
            import invoice_book
            import pay_rules

            book_rows = invoice_book.read_book(root=Path(base)).get("rows") or []
            figures = pay_rules.contract_money(
                book_rows,
                job_key=str(job_key),
                work=str(work or ""),
                year=str(year or ""),
            )
        except Exception:
            figures = None
        if no_contract:
            # follow-up: billed and paid on one basis, every non-void invoice on the job (the same sums
            # invoice_book.sync_close_paid writes afterwards), so the next sync does not move paid.
            updates["billed"] = f"{billed_sum:.2f}"
        elif figures is not None and figures.has_amount:
            updates["billed"] = f"{figures.billed:.2f}"
        try:
            job_books.patch_close_fields(close_path, updates)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "closed": False, "reopened": False, "reason": f"close.txt patch failed: {exc}"}
        view = close_view_for_phone(job_key, year=year, work=work, root=root)
        return {
            "ok": True,
            "closed": True,
            "already_closed": False,
            "reopened": False,
            "reason": "auto-closed",
            "billed": updates.get("billed", ""),
            "overpay": "",
            "view": view,
        }
    if is_closed:
        opened = reopen_job(job_key, year=year, work=work, root=root)
        opened["closed"] = False
        return opened
    if contract is None or contract <= 0:
        #with no contract total the job stays open while an invoice is unpaid (or there is none yet).
        return {"ok": False, "closed": False, "reopened": False, "reason": "no contract total"}
    if open_invoice and paid >= contract:
        return {
            "ok": True,
            "closed": False,
            "reopened": False,
            "reason": "an invoice is still open",
            "paid_to_date": f"{paid:.2f}",
            "contract_total": f"{contract:.2f}",
        }
    return {
        "ok": True,
        "closed": False,
        "reopened": False,
        "reason": "paid-to-date below contract (deposit-only stays open)",
        "paid_to_date": f"{paid:.2f}",
        "contract_total": f"{contract:.2f}",
    }


def maybe_auto_close(
    job_key: str,
    *,
    year: object,
    work: str,
    root: str = "",
    tipping_payment_date: str = "",
    tipping_books_posted: bool = False,
) -> dict:
    """Close after a card post once the tipping books are posted.

 The write itself is sync_paid_close. Deposit-only clears leave the job open.
 """
    if not tipping_books_posted:
        return {"ok": False, "closed": False, "reason": "tipping payment books not posted"}
    return sync_paid_close(
        job_key,
        year=year,
        work=work,
        root=root,
        payment_date=tipping_payment_date,
    )


def reopen_job(
    job_key: str,
    *,
    year: object,
    work: str,
    root: str = "",
) -> dict:
    """Clear status/billed/close flip only. Does not reverse GnuCash posts."""
    base, work_dir = phone_job.locate_work_dir(job_key, year=year, work=work, root=root)
    close_path = work_dir / "close.txt"
    if not close_path.is_file():
        return {"ok": False, "reopened": False, "reason": "close.txt missing"}
    fields = job_books.read_close_txt(close_path)
    if str(fields.get("status") or "").strip().casefold() != CLOSED_STATUS:
        view = close_view_for_phone(job_key, year=year, work=work, root=root)
        return {
            "ok": True,
            "reopened": False,
            "reason": "job was not closed",
            "view": view,
        }
    try:
        job_books.patch_close_fields(
            close_path,
            {
                "status": OPEN_STATUS,
                "billed": "",
                "balance": "",
                "note": "Reopened on phone (status only; GnuCash unchanged)",
            },
        )
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "reopened": False, "reason": f"close.txt patch failed: {exc}"}
    view = close_view_for_phone(job_key, year=year, work=work, root=root)
    return {"ok": True, "reopened": True, "reason": "reopened", "view": view}


def apply_reopen_item(
    root: Path,
    work_dir: Path,
    item: dict,
    client_id: str,
    *,
    job_key: str,
    work: str,
    year: object = "",
) -> dict:
    """Sync wrapper for phone reopen."""
    if phone_job.is_test_label(job_key):
        raise phone_job.PhoneJobError("A TEST job does not use auto-close / reopen.")
    yr = year or item.get("year") or ""
    result = reopen_job(job_key, year=yr, work=work, root=str(root))
    return {
        "ok": bool(result.get("ok")),
        "client_id": client_id,
        "kind": "reopen",
        "reopened": bool(result.get("reopened")),
        "reason": str(result.get("reason") or ""),
        "close_view": result.get("view") or {},
        "retry": False,
    }
