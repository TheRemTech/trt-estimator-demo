"""Draft invoice from a saved estimate. Lab only.

One estimate has one draft. A second tap within a few seconds is refused.
A later save from another window must carry the revision it loaded. The draft is not a company invoice
number and it is not open AR.

The file is ``<books_root>/_SYSTEM/draft-invoices.json``. Writes hold the
invoice-book lock. This module reads the customer list and does not write
customers.json. Nothing here emails, charges a card, allocates an invoice number, or opens
a GnuCash file.
"""

from __future__ import annotations

import copy
import json
import os
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Optional

from money import money

DOUBLE_TAP_SECONDS = 3
DOUBLE_TAP_MESSAGE = "That invoice was just saved."
STALE_MESSAGE = "This draft changed in another window — reload"
OUTSIDE_MESSAGE = "That estimate is outside the books folder."
MISSING_MESSAGE = "That estimate file is not on this computer."
PAY_METHODS = ("check", "bank", "card")
CUSTOMER_MISSING = "Customer not in list - add on Customers page"


class DraftInvoiceError(Exception):
    """A draft was refused. Nothing new was written for that action."""


def _now() -> str:
    """UTC. Local time repeats in the fall-back hour, so the double-tap window uses this."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _as_utc(value: datetime) -> datetime:
    """Naive stamps are read as UTC so a fall-back hour cannot look brand new."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _created_age_seconds(row: dict, *, now: datetime | None = None) -> float | None:
    stamp = str(row.get("created_at") or "").strip()
    if not stamp:
        return None
    try:
        then = _as_utc(datetime.fromisoformat(stamp))
    except ValueError:
        return None
    clock = _as_utc(now or datetime.now(timezone.utc))
    return (clock - then).total_seconds()


def _is_double_tap(row: dict, *, now: datetime | None = None) -> bool:
    """True when this row was saved within a couple of seconds.

 A negative age means the clock moved backward. That is not a double tap.
 """
    age = _created_age_seconds(row, now=now)
    if age is None:
        return False
    return 0 <= age <= DOUBLE_TAP_SECONDS


def _double_tap_match(rows: list[dict], *, now: datetime | None = None) -> dict | None:
    """The fresh row, if any match was saved within a couple of seconds."""
    for row in rows:
        if _is_double_tap(row, now=now):
            return row
    return None


def draft_invoice_enabled() -> bool:
    """The Draft invoice page stays off until the shop turns it on.

 Set TRT_DRAFT_INVOICE=1 and restart. Anything else, including a blank
 value, leaves the page and the Make draft invoice button off.
 """
    import env_switch

    return env_switch.on("TRT_DRAFT_INVOICE")


def customer_list_note(name: str) -> str:
    """Read the customer list. Never writes it.

 A person already on the list gets a blank note. A named person who is
 missing gets the Customers-page note. A blank name is not a person.
 The list is customer_store.customers_path, which honors
 TRT_CUSTOMERS_PATH.
 """
    who = _text(name)
    if not who:
        return ""
    import customer_store

    if customer_store.lookup(who):
        return ""
    return CUSTOMER_MISSING


def drafts_path(*, root: Optional[Path] = None) -> Path:
    import invoice_book

    return invoice_book._system_dir(root=root) / "draft-invoices.json"


def _load(root: Optional[Path] = None) -> dict:
    path = drafts_path(root=root)
    if not path.is_file():
        return {"drafts": []}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as exc:
        raise DraftInvoiceError(
            f"{path.name} is corrupt and was not changed. Restore the file before saving. ({exc})"
        ) from exc
    if not isinstance(raw, dict):
        raise DraftInvoiceError(
            f"{path.name} is corrupt and was not changed. Restore the file before saving."
        )
    rows = raw.get("drafts")
    return {"drafts": list(rows) if isinstance(rows, list) else []}


def _save(root: Optional[Path], payload: dict) -> None:
    import invoice_book

    invoice_book._atomic_write(drafts_path(root=root), payload)


def _new_id(existing: set[str]) -> str:
    for _ in range(6):
        draft_id = uuid.uuid4().hex[:12]
        if draft_id not in existing:
            return draft_id
    raise DraftInvoiceError("Could not assign a draft id. Try the save again.")


def _text(value: object) -> str:
    return " ".join(str(value or "").split())


def _money_text(value: Decimal) -> str:
    return f"{value:.2f}"


def normalize_line(item: dict) -> dict:
    """One billable line. Total is quantity times price."""
    if not isinstance(item, dict):
        raise DraftInvoiceError("Each line needs a description and a price.")
    description = _text(
        item.get("description") or item.get("name") or item.get("item") or ""
    )
    qty_raw = item.get("quantity")
    if qty_raw in (None, ""):
        qty_raw = 1
    qty = money(qty_raw)
    if qty is None:
        raise DraftInvoiceError("Quantity must be a number.")
    if qty < 0:
        raise DraftInvoiceError("Quantity cannot be negative.")
    price_raw = item.get("unit_price")
    if price_raw in (None, ""):
        price_raw = item.get("price")
    price = money(price_raw)
    if price is None:
        total_raw = money(item.get("total"))
        if total_raw is not None and qty != 0:
            price = money(total_raw / qty)
    if price is None:
        raise DraftInvoiceError("Each line needs a price.")
    # A negative price is a discount. Quantity stays zero or more.
    total = money(qty * price)
    if total is None:
        raise DraftInvoiceError("Each line needs a price.")
    return {
        "description": description,
        "quantity": _money_text(qty),
        "unit_price": _money_text(price),
        "total": _money_text(total),
    }


def lines_total(lines: list) -> Decimal:
    total = Decimal("0.00")
    for item in lines or []:
        total += Decimal(normalize_line(item)["total"])
    return money(total) or Decimal("0.00")


def _amount(value: object, *, label: str) -> Decimal:
    if value in (None, ""):
        return Decimal("0.00")
    parsed = money(value)
    if parsed is None:
        raise DraftInvoiceError(f"{label} must be a number.")
    return parsed


def split_amounts(lines: list, deposit: object = 0, progress: object = 0) -> dict:
    """Deposit and progress come off the line total. The fee is not part of this."""
    total = lines_total(lines)
    dep = _amount(deposit, label="Deposit")
    prog = _amount(progress, label="Progress")
    if dep < 0 or prog < 0:
        raise DraftInvoiceError("Deposit and progress cannot be negative.")
    ceiling = total if total >= 0 else Decimal("0.00")
    if dep + prog > ceiling:
        raise DraftInvoiceError("Deposit and progress cannot be more than the invoice.")
    balance = money(total - dep - prog) or Decimal("0.00")
    return {
        "lines_total": _money_text(total),
        "deposit": _money_text(dep),
        "progress": _money_text(prog),
        "balance": _money_text(balance),
    }


def card_fee_note(amount: object, method: object) -> str:
    """The 3% note for a credit card. Check and bank get no note. The fee is not added."""
    kind = _text(method).casefold()
    if kind != "card":
        return ""
    from pricing_engine import INVOICE_CARD_FEE_FOOTER
    from stripe_pay import card_fee_notice

    return (
        f"{INVOICE_CARD_FEE_FOOTER} {card_fee_notice(amount)} "
        "This fee is on the balance due and is not added to the draft."
    )


def _pay_method(method: object) -> str:
    kind = _text(method).casefold()
    if kind not in PAY_METHODS:
        raise DraftInvoiceError("Pay method is check, bank, or card.")
    return kind


def _as_revision(value: object) -> int | None:
    if value in (None, ""):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    if number < 1:
        return None
    return number


def _stored_revision(row: dict) -> int:
    """Drafts written before revisions existed count as revision 1."""
    return _as_revision(row.get("revision")) or 1


def estimate_in_books(estimate_path: Path | str, *, root: Optional[Path] = None) -> Path:
    """The estimate file, resolved, and only when it sits inside the books folder.

 ``..`` and a symlink that lands outside the folder are refused.
 """
    import job_books

    books = Path(root) if root is not None else job_books.books_root()
    try:
        books_resolved = Path(books).resolve()
        resolved = Path(estimate_path).resolve()
    except OSError as exc:
        raise DraftInvoiceError(OUTSIDE_MESSAGE) from exc
    try:
        resolved.relative_to(books_resolved)
    except ValueError as exc:
        raise DraftInvoiceError(OUTSIDE_MESSAGE) from exc
    if resolved == books_resolved or not resolved.is_file():
        raise DraftInvoiceError(MISSING_MESSAGE)
    return resolved


def _align_lines(lines: list[dict], estimate_total: object) -> list[dict]:
    """Move the last price so the lines add up to the estimate's rounded total.

 Only a gap under one dollar moves. A changed price is left alone.
 """
    norm = [normalize_line(item) for item in lines]
    target = money(estimate_total)
    if target is None or not norm:
        return norm
    current = sum((Decimal(line["total"]) for line in norm), Decimal("0.00"))
    gap = money(target - current)
    if gap is None or gap == 0 or abs(gap) >= Decimal("1.00"):
        return norm
    last = dict(norm[-1])
    new_total = money(Decimal(last["total"]) + gap)
    qty = Decimal(last["quantity"])
    if new_total is None or qty == 0:
        return norm
    price = money(new_total / qty)
    if price is None or money(qty * price) != new_total:
        return norm
    last["unit_price"] = _money_text(price)
    last["total"] = _money_text(new_total)
    norm[-1] = last
    return norm


def _view_from_estimate(estimate_path: Path | str, *, root: Optional[Path] = None) -> dict:
    """Customer, job address, and lines from the saved estimate."""
    from saved_estimates import hydrate_record, record_from_xlsx

    path = estimate_in_books(estimate_path, root=root)
    rec = hydrate_record(record_from_xlsx(path))
    source = [
        normalize_line(item)
        for item in (rec.get("items") or [])
        if isinstance(item, dict)
    ]
    lines = _align_lines(source, rec.get("total"))
    target = money(rec.get("total"))
    return {
        "estimate_path": str(path),
        "customer_name": _text(rec.get("customer_name")),
        "customer_address": _text(rec.get("customer_address")),
        "customer_phone": _text(rec.get("customer_phone")),
        "job": _text(rec.get("job")),
        "lines": lines,
        "source_lines": source,
        "estimate_total": _money_text(target) if target is not None else "",
        "deposit": "0.00",
        "progress": "0.00",
        "pay_method": "check",
        "status": str(rec.get("status") or "open"),
    }


def prefill_from_estimate(estimate_path: Path | str, *, root: Optional[Path] = None) -> dict:
    """Customer, job address, and lines from the saved estimate."""
    view = _view_from_estimate(estimate_path, root=root)
    view.pop("source_lines", None)
    return view


def _link_snapshot(xlsx_path: Path, draft_id: str) -> None:
    """Point the estimate at this draft. The estimate status stays as it was.

 The read and the write share the job lock other estimate edits use, so a
 note saved in that window is still there afterward.
 """
    import json

    from job_books import mirror_to_documents
    from saved_estimates import read_snapshot, snapshot_path
    from vendor.atomic_io import atomic_write_text, job_lock

    snap_path = snapshot_path(xlsx_path)
    with job_lock(snap_path):
        snap = read_snapshot(xlsx_path)
        snap["draft_invoice_id"] = draft_id
        ids = [str(item) for item in (snap.get("draft_invoice_ids") or []) if str(item)]
        if draft_id not in ids:
            ids.append(draft_id)
        snap["draft_invoice_ids"] = ids
        snap.setdefault("updated_at", datetime.now().isoformat(timespec="seconds"))
        atomic_write_text(snap_path, json.dumps(snap, indent=2) + "\n", locked=True)
    mirror_to_documents(snap_path)


def _matching(rows: list[dict], estimate_path: str) -> list[dict]:
    return [row for row in rows if str(row.get("estimate_path") or "") == estimate_path]


def _compose(
    *,
    lines: list,
    deposit: object,
    progress: object,
    pay_method: object,
    customer_name: str,
    customer_address: str,
    customer_phone: str,
    job: str,
    estimate_path: str,
    draft_id: str,
    created_at: str,
    revision: int,
    total_pin: Decimal | None = None,
) -> dict:
    norm_lines = [normalize_line(item) for item in lines]
    if not norm_lines:
        raise DraftInvoiceError("Add at least one line.")
    split = split_amounts(norm_lines, deposit, progress)
    if total_pin is not None:
        pinned = money(total_pin)
        if pinned is None:
            raise DraftInvoiceError("Each line needs a price.")
        dep = Decimal(split["deposit"])
        prog = Decimal(split["progress"])
        ceiling = pinned if pinned >= 0 else Decimal("0.00")
        if dep + prog > ceiling:
            raise DraftInvoiceError("Deposit and progress cannot be more than the invoice.")
        balance = money(pinned - dep - prog) or Decimal("0.00")
        split["lines_total"] = _money_text(pinned)
        split["balance"] = _money_text(balance)
    method = _pay_method(pay_method)
    return {
        "id": draft_id,
        "revision": revision,
        "estimate_path": estimate_path,
        "customer_name": customer_name,
        "customer_address": customer_address,
        "customer_phone": customer_phone,
        "job": job,
        "lines": norm_lines,
        "deposit": split["deposit"],
        "progress": split["progress"],
        "lines_total": split["lines_total"],
        "balance": split["balance"],
        "pay_method": method,
        "card_fee_note": card_fee_note(split["balance"], method),
        "created_at": created_at,
        "updated_at": _now(),
        "status": "draft",
    }


def create_draft(
    estimate_path: Path | str,
    *,
    lines: list | None = None,
    deposit: object = 0,
    progress: object = 0,
    pay_method: str = "check",
    customer_name: str | None = None,
    customer_address: str | None = None,
    customer_phone: str | None = None,
    job: str | None = None,
    expected_revision: object = None,
    root: Optional[Path] = None,
) -> dict:
    """Create the draft. A second save needs the revision it last saw.

 A tap within a few seconds is refused. A later tap from a tab that does
 not have the current revision is refused too, and the saved lines stay.
 """
    view = _view_from_estimate(estimate_path, root=root)
    path = Path(view["estimate_path"])
    name = view["customer_name"] if customer_name is None else _text(customer_name)
    address = view["customer_address"] if customer_address is None else _text(customer_address)
    phone = view["customer_phone"] if customer_phone is None else _text(customer_phone)
    job_text = view["job"] if job is None else _text(job)
    if lines is None:
        use_lines = list(view["lines"])
    else:
        submitted = [normalize_line(item) for item in lines]
        source = list(view.get("source_lines") or [])
        if submitted == source:
            use_lines = list(view["lines"])
        else:
            use_lines = submitted
    resolved = str(path)
    target = money(view.get("estimate_total"))
    current = sum((Decimal(line["total"]) for line in use_lines), Decimal("0.00"))
    total_pin = None
    untouched = lines is None or use_lines == list(view["lines"]) or use_lines == list(view.get("source_lines") or [])
    if (
        untouched
        and target is not None
        and current != target
        and abs(target - current) < Decimal("1.00")
    ):
        total_pin = target

    def _do() -> dict:
        book = _load(root)
        rows = list(book.get("drafts") or [])
        matches = _matching(rows, resolved)
        if _double_tap_match(matches):
            raise DraftInvoiceError(DOUBLE_TAP_MESSAGE)
        match_at = None
        for index, row in enumerate(rows):
            if str(row.get("estimate_path") or "") == resolved:
                match_at = index
        if match_at is not None:
            chosen = rows[match_at]
            if _as_revision(expected_revision) != _stored_revision(chosen):
                raise DraftInvoiceError(STALE_MESSAGE)
            draft = _compose(
                lines=use_lines,
                deposit=deposit,
                progress=progress,
                pay_method=pay_method,
                customer_name=name,
                customer_address=address,
                customer_phone=phone,
                job=job_text,
                estimate_path=resolved,
                draft_id=str(chosen.get("id") or ""),
                created_at=str(chosen.get("created_at") or _now()),
                revision=_stored_revision(chosen) + 1,
                total_pin=total_pin,
            )
            rows[match_at] = draft
            book["drafts"] = rows
            _save(root, book)
            _link_snapshot(path, draft["id"])
            return copy.deepcopy(draft)
        draft = _compose(
            lines=use_lines,
            deposit=deposit,
            progress=progress,
            pay_method=pay_method,
            customer_name=name,
            customer_address=address,
            customer_phone=phone,
            job=job_text,
            estimate_path=resolved,
            draft_id=_new_id({str(row.get("id") or "") for row in rows}),
            created_at=_now(),
            revision=1,
            total_pin=total_pin,
        )
        rows.append(draft)
        book["drafts"] = rows
        _save(root, book)
        _link_snapshot(path, draft["id"])
        return copy.deepcopy(draft)

    import invoice_book

    return invoice_book._with_lock(root, _do)


def update_draft(
    draft_id: str,
    *,
    lines: list,
    deposit: object = 0,
    progress: object = 0,
    pay_method: str = "check",
    customer_name: str = "",
    customer_address: str = "",
    customer_phone: str = "",
    job: str = "",
    expected_revision: object = None,
    root: Optional[Path] = None,
) -> dict:
    """Replace the lines and the split on this draft. Does not mint a second draft.

 ``expected_revision`` is the revision this window loaded. A mismatch
 writes nothing.
 """
    wanted = _text(draft_id)
    if not wanted:
        raise DraftInvoiceError("That draft is not on this computer.")
    name = _text(customer_name)
    address = _text(customer_address)
    phone = _text(customer_phone)

    def _do() -> dict:
        book = _load(root)
        rows = list(book.get("drafts") or [])
        found = None
        for index, row in enumerate(rows):
            if str(row.get("id") or "") == wanted:
                found = index
                break
        if found is None:
            raise DraftInvoiceError("That draft is not on this computer.")
        prior = rows[found]
        if _as_revision(expected_revision) != _stored_revision(prior):
            raise DraftInvoiceError(STALE_MESSAGE)
        estimate = str(prior.get("estimate_path") or "")
        safe = None
        if estimate:
            try:
                safe = estimate_in_books(estimate, root=root)
            except DraftInvoiceError as exc:
                if str(exc) == OUTSIDE_MESSAGE:
                    raise
                safe = None
        draft = _compose(
            lines=lines,
            deposit=deposit,
            progress=progress,
            pay_method=pay_method,
            customer_name=name,
            customer_address=address,
            customer_phone=phone,
            job=_text(job),
            estimate_path=str(prior.get("estimate_path") or ""),
            draft_id=wanted,
            created_at=str(prior.get("created_at") or _now()),
            revision=_stored_revision(prior) + 1,
        )
        rows[found] = draft
        book["drafts"] = rows
        _save(root, book)
        if safe is not None:
            _link_snapshot(safe, wanted)
        return copy.deepcopy(draft)

    import invoice_book

    return invoice_book._with_lock(root, _do)


def draft_for_estimate(estimate_path: Path | str, *, root: Optional[Path] = None) -> dict | None:
    """The draft linked from the estimate, or the draft that names this file."""
    from saved_estimates import read_snapshot

    path = estimate_in_books(estimate_path, root=root)
    resolved = str(path)
    snap = read_snapshot(path)
    rows = list(_load(root).get("drafts") or [])
    wanted = str(snap.get("draft_invoice_id") or "")
    if wanted:
        for row in rows:
            if str(row.get("id") or "") == wanted:
                return copy.deepcopy(row)
    matches = _matching(rows, resolved)
    if matches:
        return copy.deepcopy(matches[-1])
    return None


def estimate_for_draft(draft_id: str, *, root: Optional[Path] = None) -> str:
    """The estimate file this draft was built from."""
    wanted = str(draft_id or "")
    for row in _load(root).get("drafts") or []:
        if str(row.get("id") or "") == wanted:
            return str(row.get("estimate_path") or "")
    return ""
