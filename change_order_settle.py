"""Settle a signed change order onto its contract.

One write approves the letter, bills a positive amount, applies a credit,
voids, or catches up drafts. Callers pass an intent. They do not sequence
those steps themselves.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from decimal import Decimal
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

import change_order_book
import invoice_book
import pay_rules
from money import money
from test_paths import job_is_test


class ChangeOrderSettleError(Exception):
    """The change order was not changed. The message is safe to show."""


@dataclass(frozen=True)
class Sign:
    company_number: int


@dataclass(frozen=True)
class Void:
    company_number: int


@dataclass(frozen=True)
class CatchUp:
    pass


def customer_credit(paid, contract) -> Decimal:
    """Paid minus contract when both are known and paid is greater. Else 0.

 This is the liability a later overpay guard can share. It does not
 refuse a payment and it does not write a file. The screen does not
 read this. A stored extra credit is the only credit the screen shows.
 """
    paid_n = money(paid)
    contract_n = money(contract)
    if paid_n is None or contract_n is None or paid_n <= contract_n:
        return Decimal("0.00")
    gap = money(paid_n - contract_n)
    return gap if gap is not None else Decimal("0.00")


def mark_extra_credit(number, amount, *, root) -> dict:
    """Store a display credit on one invoice.

 Amount, amount paid, status, and close.txt stay as they are.
 """
    amt = money(amount)
    if amt is None or amt <= 0:
        raise ChangeOrderSettleError("Credit amount must be more than zero.")
    wanted = int(number)
    try:
        import phone_job_view as _phone_board

        _phone_board.note_board_write()
    except Exception:
        pass

    def _do() -> dict:
        path = invoice_book.book_path(root=root)
        book = invoice_book._load_unlocked(path)
        found = None
        for row in book.get("rows") or []:
            if isinstance(row, dict) and int(row.get("number") or 0) == wanted:
                found = row
                break
        if found is None:
            raise ChangeOrderSettleError(f"Invoice #{wanted} is not in the book.")
        kept = (found.get("amount"), found.get("amount_paid"), found.get("status"))
        found["extra_credit"] = f"{amt:.2f}"
        found["extra_credit_kind"] = "paid"
        if (found.get("amount"), found.get("amount_paid"), found.get("status")) != kept:
            raise ChangeOrderSettleError("The invoice money was not changed.")
        invoice_book._atomic_write(path, book)
        return dict(found)

    return invoice_book._with_lock(root, _do)


def apply_extra_credit(
    source_number,
    target_number=None,
    *,
    root,
    new_invoice: dict | None = None,
    customer_job_keys=None,
) -> dict:
    """Put a stored credit on an invoice Ed picked. Nothing else calls this."""
    if (target_number is None) == (new_invoice is None):
        raise ChangeOrderSettleError("Pick one invoice.")
    source_n = int(source_number)
    rows = list(invoice_book.read_book(root=root).get("rows") or [])
    source = _invoice_number(rows, source_n)
    if source is None:
        raise ChangeOrderSettleError(f"Invoice #{source_n} is not in the book.")
    credit = money(source.get("extra_credit"))
    if credit is None or credit <= 0:
        raise ChangeOrderSettleError("No credit is stored on this invoice.")
    keys = {str(source.get("job_key") or "").strip()}
    for extra_key in customer_job_keys or []:
        text = str(extra_key or "").strip()
        if text:
            keys.add(text)
    made_type = ""
    if new_invoice is not None:
        job_key = str(new_invoice.get("job_key") or "").strip()
        if job_key not in keys:
            raise ChangeOrderSettleError("That invoice is for a different customer.")
        made_type = str(new_invoice.get("type") or "change").strip().casefold() or "change"
        made = invoice_book.allocate_invoice(
            job_key=job_key,
            work=str(new_invoice.get("work") or source.get("work") or ""),
            inv_type=made_type,
            amount=f"{credit:.2f}",
            root=root,
        )
        target_n = int(made["number"])
    else:
        target_n = int(target_number)
        target = _invoice_number(rows, target_n)
        if target is None:
            raise ChangeOrderSettleError(f"Invoice #{target_n} is not in the book.")
        if str(target.get("job_key") or "").strip() not in keys:
            raise ChangeOrderSettleError("That invoice is for a different customer.")
        if str(target.get("status") or "").casefold() != "open":
            raise ChangeOrderSettleError("That invoice is not open.")
        made_type = str(target.get("type") or "")

    def _do() -> dict:
        path = invoice_book.book_path(root=root)
        book = invoice_book._load_unlocked(path)
        book_rows = [row for row in book.get("rows") or [] if isinstance(row, dict)]
        fresh_source = _invoice_number(book_rows, source_n)
        fresh_target = _invoice_number(book_rows, target_n)
        if fresh_source is None or fresh_target is None:
            raise ChangeOrderSettleError("That invoice is not in the book.")
        fresh_credit = money(fresh_source.get("extra_credit"))
        if fresh_credit is None or fresh_credit <= 0:
            raise ChangeOrderSettleError("No credit is stored on this invoice.")
        room = money(invoice_book.remaining_balance(fresh_target))
        if room is None or room <= 0:
            raise ChangeOrderSettleError("That invoice is not open.")
        take = fresh_credit if fresh_credit < room else room
        lines = [
            dict(item)
            for item in (fresh_target.get("co_credits") or [])
            if isinstance(item, dict)
        ]
        lines.append({"extra_from": source_n, "amount": f"{take:.2f}"})
        fresh_target["co_credits"] = lines
        left = money(fresh_credit - take) or Decimal("0.00")
        if left <= 0:
            fresh_source.pop("extra_credit", None)
        else:
            fresh_source["extra_credit"] = f"{left:.2f}"
        invoice_book._atomic_write(path, book)
        return {
            "invoice": int(fresh_target.get("number") or 0),
            "applied": f"{take:.2f}",
            "type": str(fresh_target.get("type") or made_type),
        }

    return invoice_book._with_lock(root, _do)


def _invoice_number(rows: list, number: int) -> dict | None:
    for row in rows:
        if isinstance(row, dict) and int(row.get("number") or 0) == int(number):
            return row
    return None


def linked_company_number(root, invoice_number: int) -> int | None:
    """Company number of a non-void change order billed on this invoice."""
    try:
        wanted = int(invoice_number)
    except (TypeError, ValueError):
        return None
    for row in change_order_book.read_book(root=root).get("rows") or []:
        if not isinstance(row, dict):
            continue
        if str(row.get("status") or "").casefold() == "void":
            continue
        raw = row.get("invoice_number")
        if raw in (None, ""):
            continue
        try:
            if int(raw) == wanted:
                return int(row.get("number") or 0)
        except (TypeError, ValueError):
            continue
    return None


def settle(root, intent) -> dict:
    """Apply one intent. A second call with the same intent changes nothing."""
    try:
        import phone_job_view as _phone_board

        _phone_board.note_board_write()
    except Exception:
        pass
    base = Path(root)
    if isinstance(intent, Sign):
        return _sign(base, int(intent.company_number))
    if isinstance(intent, Void):
        return _void(base, int(intent.company_number))
    if isinstance(intent, CatchUp):
        return _catch_up(base)
    raise ChangeOrderSettleError("Unknown change-order action.")


def _sign(root: Path, number: int) -> dict:
    row = change_order_book.get_row(number, root=root)
    if row is None:
        raise ChangeOrderSettleError(f"Change order #{number} is not in the book.")
    kind, _parsed = _amount_kind(row)
    if kind == "blank":
        return _outcome(row)
    if kind == "bad":
        raise ChangeOrderSettleError("Change order amount must be a number.")
    if kind == "zero":
        raise ChangeOrderSettleError("Change order amount cannot be zero.")
    if str(row.get("status") or "").casefold() == "void":
        return _outcome(row)
    if kind == "credit":
        return _sign_credit(root, row)
    return _sign_positive(root, row)


def _sign_positive(root: Path, row: dict) -> dict:
    number = int(row["number"])
    invoice = invoice_book.ensure_change_invoice(
        job_key=str(row.get("job_key") or ""),
        work=str(row.get("work") or ""),
        amount=row.get("amount"),
        pdf_path=str(row.get("pdf_path") or ""),
        change_order_number=number,
        root=root,
    )
    current = change_order_book.get_row(number, root=root) or row
    try:
        same = int(current.get("invoice_number") or 0) == int(invoice["number"])
    except (TypeError, ValueError):
        same = False
    if str(current.get("status") or "").casefold() != "invoiced" or not same:
        current = change_order_book.mark_invoiced(
            number,
            invoice_number=invoice["number"],
            invoice_path=str(current.get("invoice_path") or ""),
            root=root,
        )
    _sync_letter(current)
    outcome = _outcome(current)
    outcome["line"] = _letter_line(current)
    return outcome


def _sign_credit(root: Path, row: dict) -> dict:
    number = int(row["number"])
    _attach_credit(root, row)
    _remember_unapplied_credit(root, row)
    current = change_order_book.get_row(number, root=root) or row
    if str(current.get("status") or "").casefold() == "draft":
        current = change_order_book.mark_approved(number, root=root)
    _sync_letter(current)
    outcome = _outcome(current)
    outcome["line"] = _letter_line(current)
    return outcome


def _void(root: Path, number: int) -> dict:
    row = change_order_book.get_row(number, root=root)
    if row is None:
        raise ChangeOrderSettleError(f"Change order #{number} is not in the book.")
    pdf = Path(str(row.get("pdf_path") or ""))
    if str(row.get("pdf_path") or "").strip() and pdf.is_symlink():
        raise ChangeOrderSettleError("Refusing to follow a shortcut for the letter PDF.")
    invoice = _find_invoice(root, row)
    if invoice is not None:
        _void_unpaid_invoice(root, number, invoice)
    parsed = money(row.get("amount"))
    if parsed is not None and parsed < 0:
        _remove_credit(root, number)
    current = change_order_book.get_row(number, root=root) or row
    if str(current.get("status") or "").casefold() != "void":
        current = change_order_book.update_row(number, status="void", root=root)
    _stamp_void(pdf)
    _sync_letter(current)
    return _outcome(current)


def _void_unpaid_invoice(root: Path, number: int, invoice: dict) -> None:
    """Turn the pay page off, then void the invoice, only while nothing is paid.

 A Stripe id that could not be turned off is put back after the void so
 a later retry can still see it. The stored URL does not come back.
 """
    invoice_number = int(invoice["number"])
    if invoice_book.amount_paid(invoice) > 0:
        raise ChangeOrderSettleError(
            f"Change order #{number} already has a payment on invoice #{invoice_number}. "
            "File a credit change order. Nothing was changed."
        )
    import stripe_pay

    turned = stripe_pay.deactivate_saved_links(invoice_number, root=root)
    result = invoice_book.void_if_unpaid(invoice_number, root=root)
    if result.get("paid"):
        raise ChangeOrderSettleError(
            f"Change order #{number} already has a payment on invoice #{invoice_number}. "
            "File a credit change order. Nothing was changed."
        )
    failed = {str(item) for item in (turned.get("failed") or []) if str(item).strip()}
    if not failed:
        return
    keep = {}
    for key, value in invoice.items():
        if not str(key).startswith("pay_link_"):
            continue
        if not (str(key).endswith("_id") or str(key).endswith("_id_live")):
            continue
        text = str(value or "").strip()
        if text in failed:
            keep[key] = text
    if keep:
        invoice_book.update_row(invoice_number, root=root, **keep)


def _catch_up(root: Path) -> dict:
    rows = list(change_order_book.read_book(root=root).get("rows") or [])
    numbers = [int(row["number"]) for row in rows if isinstance(row, dict) and _catch_row(row)]
    lines = []
    for number in numbers:
        outcome = _sign(root, number)
        if outcome.get("line"):
            lines.append(outcome["line"])
    return {"ok": True, "lines": lines}


def _catch_row(row: dict) -> bool:
    if str(row.get("status") or "").casefold() != "draft":
        return False
    notes = str(row.get("notes") or "").casefold()
    if not (notes.startswith("phone:") or notes.startswith("desk:")):
        return False
    if str(row.get("xlsx_path") or "").strip():
        return False
    if not str(row.get("pdf_path") or "").strip():
        return False
    if job_is_test(row.get("job_key"), row.get("work")):
        return False
    if row.get("amount") in (None, ""):
        return False
    return True


def _amount_kind(row: dict) -> tuple[str, Decimal | None]:
    raw = row.get("amount")
    if raw in (None, ""):
        return "blank", None
    parsed = money(raw)
    if parsed is None:
        return "bad", None
    if parsed == 0:
        return "zero", parsed
    if parsed < 0:
        return "credit", parsed
    return "bill", parsed


def _outcome(row: dict) -> dict:
    status = str(row.get("status") or "").casefold()
    raw = row.get("invoice_number")
    if raw in (None, ""):
        invoice_number = None
    else:
        try:
            invoice_number = int(raw)
        except (TypeError, ValueError):
            invoice_number = None
    return {
        "ok": True,
        "number": int(row.get("number") or 0),
        "status": status,
        "invoice_number": invoice_number,
        "applied": status in {"approved", "invoiced"},
        "changes_invoice": invoice_number is not None,
        "line": "",
    }


def _letter_line(row: dict) -> str:
    amount = money(row.get("amount"))
    shown = f"{amount:.2f}" if amount is not None else ""
    return (
        f"{str(row.get('job_key') or '').strip()} #{int(row.get('number') or 0)} "
        f"{str(row.get('description') or '').strip()} {shown}"
    ).strip()


def _find_invoice(root: Path, row: dict) -> dict | None:
    rows = list(invoice_book.read_book(root=root).get("rows") or [])
    try:
        co_n = int(row.get("number") or 0)
    except (TypeError, ValueError):
        co_n = 0
    for item in rows:
        if not isinstance(item, dict):
            continue
        try:
            if int(item.get("change_order_number") or 0) == co_n:
                return item
        except (TypeError, ValueError):
            continue
    raw = row.get("invoice_number")
    if raw in (None, ""):
        return None
    try:
        wanted = int(raw)
    except (TypeError, ValueError):
        return None
    for item in rows:
        if not isinstance(item, dict):
            continue
        try:
            if int(item.get("number") or 0) == wanted:
                return item
        except (TypeError, ValueError):
            continue
    return None


def _contract_key(row: dict) -> tuple[str, str, str]:
    return (
        str(row.get("job_key") or "").strip(),
        pay_rules.work_slug(row.get("work")),
        str(row.get("date") or "")[:4],
    )


def _attach_credit(root: Path, row: dict) -> None:
    co_n = int(row["number"])
    parsed = money(row.get("amount"))
    if parsed is None or parsed >= 0:
        return
    credit = money(abs(parsed)) or Decimal("0.00")

    def _do() -> None:
        path = invoice_book.book_path(root=root)
        book = invoice_book._load_unlocked(path)
        rows = [item for item in book.get("rows") or [] if isinstance(item, dict)]
        if _credit_host(rows, co_n) is not None:
            return
        host = _next_draw(rows, row)
        if host is None:
            return
        room = _room(host, co_n)
        take = credit if credit < room else room
        if take <= 0:
            return
        lines = [dict(item) for item in (host.get("co_credits") or []) if isinstance(item, dict)]
        lines.append({"co_number": co_n, "amount": f"{take:.2f}"})
        host["co_credits"] = lines
        invoice_book._atomic_write(path, book)

    invoice_book._with_lock(root, _do)


def _remember_unapplied_credit(root: Path, row: dict) -> None:
    """Keep the part of a credit change order that did not land on an invoice."""
    parsed = money(row.get("amount"))
    if parsed is None or parsed >= 0:
        return
    credit = money(abs(parsed)) or Decimal("0.00")
    attached = Decimal("0.00")
    co_n = int(row.get("number") or 0)
    for invoice in invoice_book.read_book(root=root).get("rows") or []:
        if not isinstance(invoice, dict):
            continue
        for item in invoice.get("co_credits") or []:
            if not isinstance(item, dict):
                continue
            try:
                same = int(item.get("co_number") or 0) == co_n
            except (TypeError, ValueError):
                same = False
            if not same:
                continue
            got = money(item.get("amount"))
            if got is not None and got > 0:
                attached += got
    left = money(credit - attached)
    if left is None or left <= 0:
        return

    def _do() -> None:
        path = invoice_book.book_path(root=root)
        book = invoice_book._load_unlocked(path)
        host = None
        for invoice in book.get("rows") or []:
            if not isinstance(invoice, dict):
                continue
            if str(invoice.get("job_key") or "").strip() != str(row.get("job_key") or "").strip():
                continue
            if pay_rules.work_slug(invoice.get("work")) != pay_rules.work_slug(row.get("work")):
                continue
            if str(invoice.get("status") or "").casefold() == "void":
                continue
            if not pay_rules.is_contract(invoice):
                continue
            host = invoice
        if host is None:
            return
        current = money(host.get("extra_credit")) or Decimal("0.00")
        host["extra_credit"] = f"{(current + left):.2f}"
        invoice_book._atomic_write(path, book)

    invoice_book._with_lock(root, _do)


def _remove_credit(root: Path, co_n: int) -> None:
    def _do() -> None:
        path = invoice_book.book_path(root=root)
        book = invoice_book._load_unlocked(path)
        changed = False
        for row in book.get("rows") or []:
            if not isinstance(row, dict):
                continue
            raw = row.get("co_credits")
            if not isinstance(raw, list):
                continue
            kept = []
            row_changed = False
            for item in raw:
                if not isinstance(item, dict):
                    kept.append(item)
                    continue
                try:
                    if int(item.get("co_number") or 0) == co_n:
                        row_changed = True
                        continue
                except (TypeError, ValueError):
                    pass
                kept.append(item)
            if not row_changed:
                continue
            changed = True
            if kept:
                row["co_credits"] = kept
            else:
                row.pop("co_credits", None)
        if changed:
            invoice_book._atomic_write(path, book)

    invoice_book._with_lock(root, _do)


def _credit_host(rows: list, co_n: int) -> dict | None:
    for row in rows:
        for item in row.get("co_credits") or []:
            if not isinstance(item, dict):
                continue
            try:
                if int(item.get("co_number") or 0) == co_n:
                    return row
            except (TypeError, ValueError):
                continue
    return None


def _next_draw(rows: list, co_row: dict) -> dict | None:
    key = _contract_key(co_row)
    found = [
        row
        for row in rows
        if pay_rules.invoice_type(row) in {"progress", "final"}
        and pay_rules._same_contract(row, key)
        and pay_rules._open_balance(row)
    ]
    if not found:
        return None
    return sorted(found, key=pay_rules.invoice_oldest)[0]


def _room(row: dict, co_n: int) -> Decimal:
    gross = money(row.get("amount")) or Decimal("0.00")
    paid = money(invoice_book.amount_paid(row)) or Decimal("0.00")
    other = Decimal("0.00")
    for item in row.get("co_credits") or []:
        if not isinstance(item, dict):
            continue
        try:
            if int(item.get("co_number") or 0) == co_n:
                continue
        except (TypeError, ValueError):
            continue
        got = money(item.get("amount"))
        if got is not None and got > 0:
            other += got
    room = gross - paid - other
    if room < 0:
        return Decimal("0.00")
    return money(room) or Decimal("0.00")


def _sync_letter(row: dict) -> None:
    pdf = Path(str(row.get("pdf_path") or ""))
    if pdf.suffix.casefold() != ".pdf":
        return
    meta_path = pdf.with_suffix(".json")
    if not meta_path.is_file() or meta_path.is_symlink():
        return
    try:
        raw = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError):
        return
    if not isinstance(raw, dict):
        return
    status = str(row.get("status") or "").casefold()
    raw["applied"] = status in {"approved", "invoiced"}
    raw["changes_estimate"] = False
    raw["changes_invoice"] = row.get("invoice_number") not in (None, "")
    raw["posted_to_gnucash"] = False
    meta_path.write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")


def _stamp_void(path: Path) -> None:
    """Draw VOID once on the original Pillow page.

 Pillow stores the letter as a JPEG and cannot reopen the PDF. The
 ``.base`` file keeps that unstamped PDF so a second stamp matches the first.
 """
    if not path.is_file() or path.is_symlink():
        return
    if path.name.casefold().endswith(".gnucash"):
        raise ChangeOrderSettleError("Refusing to stamp a GnuCash file.")
    base = Path(str(path) + ".base")
    if not base.exists():
        _replace_bytes(base, path.read_bytes())
    page = _pillow_page(base.read_bytes())
    image = Image.open(BytesIO(page)).convert("RGB")
    draw = ImageDraw.Draw(image)
    try:
        font = ImageFont.load_default(size=72)
    except TypeError:
        font = ImageFont.load_default()
    draw.text((80, 360), "VOID", fill="#9B2C2C", font=font)
    buf = BytesIO()
    image.save(buf, format="PDF", resolution=72.0)
    _replace_bytes(path, buf.getvalue())


def _pillow_page(pdf: bytes) -> bytes:
    marker = b"stream\n"
    start = pdf.find(marker)
    if start < 0:
        marker = b"stream\r\n"
        start = pdf.find(marker)
    if start < 0:
        raise ChangeOrderSettleError("The letter PDF has no page to stamp.")
    start += len(marker)
    end = pdf.find(b"endstream", start)
    if end < 0:
        raise ChangeOrderSettleError("The letter PDF has no page to stamp.")
    blob = pdf[start:end].strip(b"\r\n")
    if not blob.startswith(b"\xff\xd8\xff"):
        raise ChangeOrderSettleError("The letter PDF has no page to stamp.")
    return blob


def _replace_bytes(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)
