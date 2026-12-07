"""On-site job folder: photos, punch notes, signed change orders, a typed estimate, a deposit.

Files land in that job's work folder. The folder comes from the shared
books-root resolver (``job_books.resolve_books_root``). Nothing here sends
email or SMS, and nothing writes GnuCash or close.txt.

The same ``client_id`` filed twice is one save, in ``field-sync.json``.
The phone screen uses that same file. A signed change order is a US Letter
PDF plus a JSON file under ``change-orders/``. A real job gets one row in
the change-order book, and the signature settles it onto the contract. A
TEST job does not. The save does not post GnuCash.

Job-site camera photos are a separate save. They stay off until
``TRT_JOB_PHOTOS`` is on. The original file then goes in the existing books
job folder ``<year>/jobs/<JobKey>/photos/``, with a JPEG thumbnail in
``photos/.thumbs/``. That path does not create the job folder and does not
write GnuCash, close.txt, customers.json, or mileage.json.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Optional

from PIL import Image, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError

import change_order_book
import invoice_book
import job_books
import job_costing
import job_ops
import saved_estimates
import stripe_pay
from job_books import atomic_write_bytes, atomic_write_text, job_lock
from money import money
from test_paths import is_test_label, job_is_test

MAX_IMAGE_BYTES = 8 * 1024 * 1024
JOB_PHOTO_MAX_BYTES = 15 * 1024 * 1024
MAX_EDGE = 8000
MAX_PIXELS = 24_000_000
MAX_BATCH = 30
MAX_TEXT = 2000
MAX_CAPTION = 500
CLIENT_ID_OK = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")
INDEX_NAME = "field-sync.json"
PHOTO_DIR = "photos"
CHANGE_DIR = "change-orders"
_LETTER = (612, 792)
_LETTER_MARGIN = 36
ESTIMATE_DIR = "quick-estimates"
DEPOSIT_DIR = "deposits"
_LOG = logging.getLogger("phone_job")


class PhoneJobError(Exception):
    """The phone save did not land. The message is safe to show."""


_PHOTO_READ_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
_PHOTO_READ_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif")
_HEIF_BRANDS = {b"heic", b"heix", b"hevc", b"hevx", b"heif", b"mif1", b"msf1"}
THUMB_DIR = ".thumbs"
THUMB_EDGE = 480


def job_photos_enabled() -> bool:
    """Job-site camera stays off until the shop turns it on.

 Set TRT_JOB_PHOTOS to yes, true, on, or 1 and restart. Anything else,
 including a blank value, leaves the camera off.
 """
    import env_switch

    return env_switch.on("TRT_JOB_PHOTOS")


def _photo_now() -> datetime:
    return datetime.now()


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _client_id(value: object) -> str:
    text = str(value or "").strip()
    if not 8 <= len(text) <= 80 or any(ch not in CLIENT_ID_OK for ch in text):
        raise PhoneJobError("That item id is not one this phone can file.")
    return text


def _clip(value: object, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def _root(explicit: str = "") -> Path:
    """Books folder from the shared resolver. Does not create it."""
    try:
        path = job_books.resolve_books_root(str(explicit or ""))
    except job_books.JobBooksError as exc:
        raise PhoneJobError(str(exc)) from exc
    if job_books.is_gnucash_path(path):
        raise PhoneJobError("Refusing to write a GnuCash file.")
    return path.resolve()


def _job_key(job_key: str) -> str:
    try:
        key = job_books._require_job_key(job_key)
    except job_books.JobBooksError as exc:
        raise PhoneJobError(str(exc)) from exc
    if job_books.overhead_bucket(key):
        raise PhoneJobError("A customer job is required, not an overhead bucket.")
    return key


def _work_slug(work: str) -> str:
    slug = job_books._normalize_work_slug(work)
    if not slug:
        raise PhoneJobError("Pick a work folder such as kitchen or bathroom.")
    return slug


def _inside(root: Path, path: Path) -> Path:
    """Resolved path must stay under the books folder and off GnuCash."""
    if path.is_symlink():
        raise PhoneJobError("Refusing to follow a shortcut out of the job folder.")
    resolved = path.resolve()
    root_r = root.resolve()
    if resolved != root_r and root_r not in resolved.parents:
        raise PhoneJobError("That file would sit outside the books folder.")
    if job_books.is_gnucash_path(resolved):
        raise PhoneJobError("Refusing to write a GnuCash file.")
    return resolved


def locate_work_dir(
    job_key: str,
    *,
    year: object,
    work: str,
    root: str = "",
) -> tuple[Path, Path]:
    """``(books root, work folder)``. Does not create the job folder."""
    base = _root(root)
    key = _job_key(job_key)
    try:
        yyyy = job_books.year_from_job_key(key, year=year)
    except job_books.JobBooksError as exc:
        raise PhoneJobError(str(exc)) from exc
    slug = _work_slug(work)
    folder = _inside(base, base / yyyy / "jobs" / key / slug)
    return base, folder


def _estimate_contract_total(
    work_dir: Path,
    *,
    root: Path | str | None = None,
    job_key: str = "",
    work: str = "",
):
    """Whole-job contract for this work folder, or None when no estimate is saved.

 ``job_key`` and ``work`` are the folder this file already lives in.
 Change orders counted by the desk roll-up stay in the contract.
 """
    folder = Path(work_dir) / "estimates"
    if not folder.is_dir():
        return None
    try:
        names = list(folder.glob("*.xlsx"))
    except OSError:
        return None
    files: list[Path] = []
    for path in names:
        if not path.is_file() or path.is_symlink() or path.name.startswith("."):
            continue
        if path.name.casefold().endswith(".emc.xlsx"):
            continue
        files.append(path)
    estimates = [path for path in files if path.name.casefold().startswith("estimate")]
    pool = estimates or files
    if not pool:
        return None
    want_key = str(job_key or "").strip()
    want_work = str(work or "").strip().casefold()
    chosen = None
    for path in sorted(pool, key=lambda item: (item.stat().st_mtime, item.name), reverse=True):
        try:
            snap = saved_estimates.read_snapshot(path)
        except (OSError, ValueError):
            snap = {}
        if not isinstance(snap, dict):
            snap = {}
        snap_key = str(snap.get("job_key") or "").strip()
        if want_key and snap_key and snap_key != want_key:
            continue
        snap_work = str(snap.get("work") or "").strip().casefold()
        if want_work and snap_work and snap_work != want_work:
            continue
        if str(snap.get("doc_kind") or "").casefold() == "change_order":
            continue
        chosen = path
        break
    if chosen is None:
        return None
    base = Path(root) if root is not None else None
    try:
        card = job_costing.roll_up_for_xlsx(chosen, root=base)
    except Exception:
        card = None
    if isinstance(card, dict):
        total = money(card.get("contract"))
        if total is not None:
            return total
    try:
        return job_ops.sold_total_from_snapshot(saved_estimates.read_snapshot(chosen))
    except (OSError, ValueError):
        return None


def _sum_cleared_for_job(
    base: Path,
    job_key: str,
    work: str,
    work_dir: Path,
    year: object = None,
) -> tuple:
    """Contract paid on this job, and the last purpose (blank on this screen).

 Deposit, progress, final, and change-order invoices count. A service
 invoice is separate work and does not. Paid is the amount already
 recorded on those invoices. It is not the open balance. A missing
 book is zero and does not create the file.
 """
    from decimal import Decimal

    import pay_rules

    paid = Decimal("0.00")
    year_s = str(year or "").strip()
    if not year_s and work_dir is not None:
        try:
            year_s = Path(work_dir).resolve().relative_to(Path(base).resolve()).parts[0]
        except (OSError, ValueError, IndexError):
            year_s = ""
    try:
        book = invoice_book.read_book(root=base)
    except Exception:
        return paid, ""
    rows = book.get("rows") if isinstance(book, dict) else None
    if not isinstance(rows, list):
        return paid, ""
    figures = pay_rules.contract_money(
        rows,
        job_key=str(job_key or ""),
        work=str(work or ""),
        year=year_s,
    )
    return figures.paid, ""


def _service_invoice_standin(rows, *, job_key: str, work: str, year: str):
    """Service invoices as the bill when this job has no contract invoices.

 Returns ``(contract, paid, leftover)`` or None. The sum of the service
 invoice amounts is the contract. Paid is what is recorded on those
 invoices, capped at each one. Leftover is what is still open on them.
 A deposit, progress, final, or change invoice means this is not an
 invoice-only job, and None leaves the estimate summary alone. Extra
 work is not included. A void service invoice is not included.
 """
    from decimal import Decimal

    import pay_rules

    key = pay_rules.screen_key(job_key, work, year)
    service_rows: list[dict] = []
    for row in rows or []:
        if not isinstance(row, dict) or not pay_rules._same_contract(row, key):
            continue
        if pay_rules.is_contract(row) and str(row.get("status") or "").casefold() != "void":
            return None
        if pay_rules.invoice_type(row) != "service":
            continue
        if str(row.get("status") or "").casefold() == "void":
            continue
        service_rows.append(row)
    if not service_rows:
        return None
    contract = Decimal("0.00")
    paid = Decimal("0.00")
    leftover = Decimal("0.00")
    has_amount = False
    for row in service_rows:
        amt = money(invoice_book.invoice_amount(row))
        if amt is None:
            continue
        has_amount = True
        contract += amt
        got = money(invoice_book.amount_paid(row)) or Decimal("0.00")
        if got > amt:
            got = amt
        paid += got
        if pay_rules._open_balance(row):
            left = money(invoice_book.remaining_balance(row))
            if left is not None and left > 0:
                leftover += left
    if not has_amount or contract <= 0:
        return None
    return money(contract), money(paid), money(leftover)


def schedule_summary(
    job_key: str,
    *,
    year: object = None,
    work: str = "",
    root: str = "",
    work_dir: Optional[Path] = None,
    base: Optional[Path] = None,
) -> dict:
    """Contract, paid to date, and leftover for the phone payment card.

 Contract is the signed estimate plus approved change orders. Paid to
 date is money applied to contract invoices, capped at each invoice.
 Leftover is the open contract invoices. A stored extra credit is its
 own line. Unbilled contract money stays on ``unbilled``.

 A job with no estimate and no contract invoice uses its service
 invoices as that contract. The sum of those invoices is the contract
 total, and the payments recorded on them are paid to date. An estimate
 contract does not pick up service invoices.
 """
    from decimal import Decimal

    import pay_rules

    if work_dir is None or base is None:
        base, work_dir = locate_work_dir(job_key, year=year, work=work, root=root)
    exists = work_dir.is_dir()

    year_s = str(year or "").strip()
    if not year_s and work_dir is not None:
        try:
            year_s = Path(work_dir).resolve().relative_to(Path(base).resolve()).parts[0]
        except (OSError, ValueError, IndexError):
            year_s = ""
    rows: list = []
    try:
        book = invoice_book.read_book(root=base)
        loaded = book.get("rows") if isinstance(book, dict) else None
        if isinstance(loaded, list):
            rows = loaded
    except Exception:
        rows = []
    figures = pay_rules.contract_money(
        rows,
        job_key=str(job_key or ""),
        work=str(work or ""),
        year=year_s,
        root=base,
    )
    contract = figures.contract
    contract_source = "estimate" if contract is not None else ""
    if contract is None and exists:
        contract = _estimate_contract_total(
            work_dir, root=base, job_key=job_key, work=work
        )
        if contract is not None:
            contract_source = "estimate"
    paid = figures.paid
    leftover = figures.balance
    billed_for_gap = figures.billed
    if contract is None:
        standin = _service_invoice_standin(
            rows,
            job_key=str(job_key or ""),
            work=str(work or ""),
            year=year_s,
        )
        if standin is not None:
            contract, paid, leftover = standin
            billed_for_gap = contract
            contract_source = "service"
    if contract is None and work_dir is not None:
        # (Ed, Nov 22, 9:06 AM ET): no contract total, so Paid to date counts every non-void invoice (the
        # same all-invoice figures close.txt uses, invoice_book.mixed_no_contract_totals; Ed's 9:07 PM rule). Only a
        # job that mixes contract-type and service/extra invoices differs; a one-kind job already counts them all.
        mixed = invoice_book.mixed_no_contract_totals(
            rows, key=str(job_key or ""), work=str(work or ""), year=year_s,
            close_path=Path(work_dir) / "close.txt", root=base,
        )
        if mixed is not None:
            billed_all, paid = mixed
            leftover = money(max(Decimal("0.00"), billed_all - paid))
            contract_source = "all_invoices"
    owed = figures.extra_paid
    held = pay_rules.customer_credit_total(
        rows, job_key=str(job_key or ""), work=str(work or ""), year=year_s
    )
    unbilled = None
    not_billed = None
    if contract is not None:
        unbilled = money(max(Decimal("0.00"), contract - paid))
        gap = contract - billed_for_gap
        if gap < 0:
            gap = Decimal("0.00")
        not_billed = money(gap)
    return {
        "contract_total": f"{contract:.2f}" if contract is not None else "",
        "paid_to_date": f"{paid:.2f}",
        "leftover": f"{leftover:.2f}",
        "unbilled": f"{unbilled:.2f}" if unbilled is not None else "",
        "not_billed": f"{not_billed:.2f}" if not_billed is not None else "",
        "last_purpose": "",
        "credit_owed": f"{owed:.2f}",
        "credit_owed_label": pay_rules.extra_paid_label(owed),
        "customer_credit": f"{held:.2f}",
        "customer_credit_label": pay_rules.customer_credit_label(held),
        "contract_source": contract_source,
    }


def ensure_work_dir(
    job_key: str,
    *,
    year: object,
    work: str,
    root: str = "",
) -> tuple[Path, Path]:
    """Create the work folder the same way a spreadsheet save does.

 ``job_folder`` makes estimates/ and invoices/ only. Photos and change
 orders are created later, when something is actually filed.
 """
    base, _folder = locate_work_dir(job_key, year=year, work=work, root=root)
    key = _job_key(job_key)
    slug = _work_slug(work)
    try:
        made = job_books.job_folder(key, root=base, year=year, work=slug)
    except job_books.JobBooksError as exc:
        raise PhoneJobError(str(exc)) from exc
    return base, _inside(base, made)


def context_from_xlsx(xlsx_path: Path) -> dict:
    """Job key, year, and work for the On site page. Reads the snapshot, then the path."""
    path = Path(xlsx_path)
    work_dir = job_ops.work_folder_from_xlsx(path)
    house = job_ops.house_folder_from_work(work_dir)
    try:
        snap = saved_estimates.read_snapshot(path)
    except (OSError, ValueError):
        snap = {}
    if not isinstance(snap, dict):
        snap = {}
    year = str(snap.get("year") or "").strip()
    if not year and house.parent.name == "jobs":
        year = house.parent.parent.name
    work = str(snap.get("work") or "").strip()
    if not work and work_dir != house:
        work = work_dir.name
    key = str(snap.get("job_key") or house.name or "").strip()
    return {"job_key": key, "year": year, "work": work}


def _index_path(work_dir: Path) -> Path:
    return Path(work_dir) / INDEX_NAME


def _load_index(work_dir: Path) -> dict:
    path = _index_path(work_dir)
    if not path.is_file():
        return {"items": {}}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as exc:
        raise PhoneJobError(
            "field-sync.json is unreadable and was not changed."
        ) from exc
    if not isinstance(raw, dict) or not isinstance(raw.get("items"), dict):
        raise PhoneJobError("field-sync.json is unreadable and was not changed.")
    return raw


def _save_index(root: Path, work_dir: Path, index: dict) -> None:
    # ``_remember`` is the only caller, and it already holds the job lock.
    _write_text(root, _index_path(work_dir), json.dumps(index, indent=2) + "\n", held=True)


def _stored(index: dict, client_id: str) -> Optional[dict]:
    row = index.get("items", {}).get(client_id)
    if isinstance(row, dict) and row.get("done") and isinstance(row.get("result"), dict):
        result = dict(row["result"])
        result["duplicate"] = True
        return result
    return None


def _remember(root: Path, index: dict, work_dir: Path, client_id: str, result: dict) -> dict:
    index.setdefault("items", {})[client_id] = {
        "kind": result.get("kind") or "",
        "done": True,
        "result": result,
    }
    _save_index(root, work_dir, index)
    fresh = dict(result)
    fresh["duplicate"] = False
    return fresh


def _fail(client_id: str, kind: str, error: str, *, retry: bool) -> dict:
    return {
        "ok": False,
        "client_id": client_id,
        "kind": kind,
        "error": error,
        "retry": retry,
        "duplicate": False,
    }


def _decode_image(raw_b64: object) -> Image.Image:
    text = "".join(str(raw_b64 or "").split())
    if text.lower().startswith("data:") and "," in text:
        text = text.split(",", 1)[1]
    try:
        blob = base64.b64decode(text, validate=False)
    except (ValueError, TypeError) as exc:
        raise PhoneJobError("That image could not be read.") from exc
    if not blob:
        raise PhoneJobError("That image is empty.")
    if len(blob) > MAX_IMAGE_BYTES:
        raise PhoneJobError("That image is too large.")
    old_max = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    try:
        try:
            img = Image.open(BytesIO(blob))
            img = ImageOps.exif_transpose(img)
            img.load()
        except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
            raise PhoneJobError("Use a JPEG or PNG photo.") from exc
    finally:
        Image.MAX_IMAGE_PIXELS = old_max
    if img.width > MAX_EDGE or img.height > MAX_EDGE:
        raise PhoneJobError("That image is too large.")
    return img


def _jpeg_bytes(img: Image.Image) -> bytes:
    rgb = img.convert("RGB")
    buf = BytesIO()
    rgb.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _dir(root: Path, work_dir: Path, name: str) -> Path:
    folder = work_dir / name
    if folder.is_symlink():
        raise PhoneJobError("Refusing to follow a shortcut out of the job folder.")
    folder.mkdir(parents=True, exist_ok=True)
    return _inside(root, folder)


def _write_bytes(root: Path, path: Path, data: bytes, *, held: bool) -> None:
    """Write bytes. ``held`` means this process already has the job lock.

 fcntl is per process. Taking the lock again would drop it when the inner
 write finished, so a caller that already locked passes ``held=True``.
 """
    if path.is_symlink():
        raise PhoneJobError("Refusing to follow a shortcut out of the job folder.")
    _inside(root, path)
    atomic_write_bytes(path, data, locked=held)


def _write_text(root: Path, path: Path, text: str, *, held: bool) -> None:
    if path.is_symlink():
        raise PhoneJobError("Refusing to follow a shortcut out of the job folder.")
    _inside(root, path)
    atomic_write_text(path, text, locked=held)


def deposit_quote(amount: object) -> dict:
    """Fee math for the screen. Does not write a file or call Stripe.

 The 3% line is a credit card only. Debit, ACH, and check stay at the
 deposit amount. ``enabled`` is false until the key for this mode is
 set. Test mode reads ``STRIPE_SECRET_KEY``. Live mode reads
 ``STRIPE_SECRET_KEY_LIVE``. The key itself is never returned.
 """
    status = stripe_pay.pay_links_status()
    base = money(amount)
    shared = {
        "enabled": bool(status.get("enabled")),
        "reason": str(status.get("reason") or ""),
        "disclaimer": stripe_pay.CREDIT_CARD_FEE_DISCLAIMER,
        "fee_applies_to": "credit card",
        "no_fee_on": "debit cards, bank transfer (ACH), or check",
    }
    if base is None or base <= 0:
        return {"ok": False, "error": "Enter a deposit amount.", **shared}
    fee = stripe_pay.credit_card_fee(base)
    card_total = money(base + fee)
    if card_total is None:
        card_total = base
    return {
        "ok": True,
        "amount": f"{base:.2f}",
        "fee": f"{fee:.2f}",
        "card_total": f"{card_total:.2f}",
        "no_fee_total": f"{base:.2f}",
        **shared,
    }


def _apply_photo(root: Path, work_dir: Path, item: dict, client_id: str) -> dict:
    caption = _clip(item.get("caption"), MAX_CAPTION)
    img = _decode_image(item.get("image_b64"))
    folder = _dir(root, work_dir, PHOTO_DIR)
    jpg = folder / f"{client_id}.jpg"
    side = folder / f"{client_id}.json"
    _write_bytes(root, jpg, _jpeg_bytes(img), held=True)
    payload = {
        "client_id": client_id,
        "caption": caption,
        "file": f"{PHOTO_DIR}/{client_id}.jpg",
        "saved_at": _now(),
    }
    _write_text(root, side, json.dumps(payload, indent=2) + "\n", held=True)
    return {
        "ok": True,
        "client_id": client_id,
        "kind": "photo",
        "caption": caption,
        "file": payload["file"],
        "retry": False,
    }


def _apply_punch(work_dir: Path, item: dict, client_id: str) -> dict:
    text = _clip(item.get("text") or item.get("note"), MAX_TEXT)
    if not text:
        raise PhoneJobError("Enter the punch note.")
    due_raw = _clip(item.get("due_on"), 32)
    due = None
    if due_raw:
        due = saved_estimates.parse_follow_up_on(due_raw)
        if due is None:
            raise PhoneJobError("Due date must be YYYY-MM-DD.")
    try:
        saved = job_ops.add_punch_item(work_dir, text, due_on=due)
    except ValueError as exc:
        raise PhoneJobError(str(exc)) from exc
    return {
        "ok": True,
        "client_id": client_id,
        "kind": "punch",
        "punch_id": saved.get("id") or "",
        "text": saved.get("text") or text,
        "retry": False,
    }


def _apply_punch_done(work_dir: Path, item: dict, client_id: str) -> dict:
    punch_id = _clip(item.get("punch_id"), 40)
    if not punch_id:
        raise PhoneJobError("That punch item is missing an id.")
    found = job_ops.set_punch_done(work_dir, punch_id, True)
    if found is None:
        raise PhoneJobError("That punch item is not on this job.")
    return {
        "ok": True,
        "client_id": client_id,
        "kind": "punch_done",
        "punch_id": punch_id,
        "retry": False,
    }


def _wrap(text: str, limit: int) -> list[str]:
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        trial = word if not current else f"{current} {word}"
        if len(trial) > limit and current:
            lines.append(current)
            current = word
        else:
            current = trial
    if current:
        lines.append(current)
    return lines or [""]


def _signer_name(value: object) -> str:
    name = _clip(value, 80)
    if len(name.split()) < 2 or not any(ch.isalpha() for ch in name):
        raise PhoneJobError("Enter a first and last name.")
    return name


def _signed_when(value: object) -> str:
    text = str(value or "").strip()
    if not text:
        return _now()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise PhoneJobError("Sign time must be a date and time.") from exc
    return parsed.replace(microsecond=0).isoformat(timespec="seconds")


def _change_amount(value: object) -> str:
    if value in (None, ""):
        return ""
    parsed = money(value)
    if parsed is None:
        raise PhoneJobError("Change order amount must be a number.")
    if parsed == 0:
        raise PhoneJobError("Change order amount cannot be zero.")
    return f"{parsed:.2f}"


def _change_order_art(
    *,
    job_key: str,
    work: str,
    description: str,
    amount: str,
    signed_name: str,
    signed_at: str,
    signature: Image.Image,
    photo: Optional[Image.Image],
) -> Image.Image:
    """Draw the page at US Letter. 612 by 792 points, half-inch margin."""
    page = Image.new("RGB", _LETTER, "white")
    draw = ImageDraw.Draw(page)
    try:
        title = ImageFont.load_default(size=18)
        body = ImageFont.load_default(size=12)
    except TypeError:  # pragma: no cover - Pillow 10+ takes size
        title = ImageFont.load_default()
        body = title
    x = _LETTER_MARGIN
    right = _LETTER[0] - _LETTER_MARGIN
    bottom = _LETTER[1] - _LETTER_MARGIN
    y = _LETTER_MARGIN
    draw.text((x, y), "Change order", fill="#1C1B19", font=title)
    y += 26
    draw.rectangle((x, y, right, y + 2), fill="#C4A35A")
    y += 12
    price = f"Price change ${amount}" if amount else "Price change not entered"
    lines = [
        f"Job {job_key}",
        f"Work {work}",
        price,
        f"Signed by {signed_name}",
        f"Signed {signed_at.replace('T', ' ')}",
        "Signed with a finger.",
        "This signature is on the contract.",
    ]
    parsed_amount = money(amount) if amount else None
    if parsed_amount is not None and parsed_amount < 0:
        lines.append("Nothing is refunded automatically.")
    lines.append("Nothing was emailed or texted. GnuCash was not changed.")
    for line in lines:
        if y > bottom - 16:
            break
        draw.text((x, y), line, fill="#1C1B19", font=body)
        y += 16
    y += 6
    if y <= bottom - 16:
        draw.text((x, y), "What changed", fill="#1C1B19", font=body)
        y += 16
    for line in _wrap(description, 48)[:6]:
        if y > bottom - 16:
            break
        draw.text((x, y), line, fill="#1C1B19", font=body)
        y += 15
    y += 8
    if y <= bottom - 20:
        draw.text((x, y), "Signature", fill="#6E6A62", font=body)
        y += 16
    sig = signature.convert("RGBA")
    plate = Image.new("RGB", sig.size, "white")
    plate.paste(sig, mask=sig.split()[-1])
    photo_room = 130 if photo is not None else 0
    sig_max_h = max(36, min(140, bottom - y - photo_room))
    sig_max_w = right - x
    scale = min(sig_max_w / plate.width, sig_max_h / plate.height, 1)
    resized = plate.resize((max(1, int(plate.width * scale)), max(1, int(plate.height * scale))))
    if y + resized.height <= bottom:
        page.paste(resized, (x, y))
        y += resized.height + 8
    if photo is not None and y <= bottom - 20:
        draw.text((x, y), "Photo", fill="#6E6A62", font=body)
        y += 16
        shot = photo.convert("RGB")
        shot.thumbnail((right - x, max(1, bottom - y)))
        if y + shot.height <= bottom:
            page.paste(shot, (x, y))
    return page


def render_signed_change_order_pdf(
    *,
    job_key: str,
    work: str,
    description: str,
    amount: str,
    signed_name: str,
    signed_at: str,
    signature: Image.Image,
    photo: Optional[Image.Image] = None,
) -> bytes:
    """One letter-size PDF for a desk save and a phone save.

 The page is drawn at 612 by 792 points. Pillow then stores that image
 at 72 dpi, so the PDF page is US Letter without a second shrink.
 """
    art = _change_order_art(
        job_key=job_key,
        work=work,
        description=description,
        amount=amount,
        signed_name=signed_name,
        signed_at=signed_at,
        signature=signature,
        photo=photo,
    )
    buf = BytesIO()
    art.save(buf, format="PDF", resolution=72.0)
    return buf.getvalue()


def _find_tagged_row(rows: list, token: str, job_key: str) -> Optional[dict]:
    for row in rows:
        if not isinstance(row, dict):
            continue
        if token not in str(row.get("notes") or ""):
            continue
        if str(row.get("job_key") or "").strip() != job_key:
            continue
        return row
    return None


def _ledger_note(source: str, client_id: str) -> str:
    """Who filed this row. The same source and client id is one number."""
    label = str(source or "").strip().casefold()
    if label not in {"desk", "phone"}:
        raise PhoneJobError("That change order has no source.")
    return f"{label}:{client_id}"


def _company_change_order(
    root: Path,
    *,
    job_key: str,
    work: str,
    client_id: str,
    description: str,
    amount: str,
    pdf_path: Path,
    source: str,
) -> Optional[int]:
    """Draft row in the change-order book. TEST jobs skip it. Numbers are not reused."""
    if is_test_label(job_key):
        return None
    token = _ledger_note(source, client_id)
    try:
        existing = _find_tagged_row(
            list(change_order_book.read_book(root=root).get("rows") or []),
            token,
            job_key,
        )
        if existing is not None:
            return int(existing.get("number") or 0)
        row = change_order_book.allocate_change_order(
            job_key=job_key,
            work=work,
            amount=amount or None,
            status="draft",
            description=description,
            notes=token,
            pdf_path=str(pdf_path),
            root=root,
        )
    except (job_books.JobBooksError, TypeError, ValueError) as exc:
        raise PhoneJobError(str(exc)) from exc
    return int(row.get("number") or 0)


def save_signed_change_order(
    root: Path,
    work_dir: Path,
    item: dict,
    client_id: str,
    *,
    job_key: str,
    work: str,
    source: str,
) -> dict:
    """File one signed change order. Desk and phone both call this.

 The PDF is US Letter. The JSON records the typed signer and that the
 signature was a finger. A real job gets one row, then the signature
 settles it onto the contract. A TEST job does not. GnuCash is not posted.
 The caller must not already hold the job lock. The book has its own lock.
 """
    description = _clip(item.get("description"), MAX_TEXT)
    if not description:
        raise PhoneJobError("Enter what changed.")
    amount = _change_amount(item.get("amount"))
    signed_name = _signer_name(item.get("signed_name") or item.get("signed_by"))
    signed_at = _signed_when(item.get("signed_at"))
    signature = _decode_image(item.get("signature_png_b64"))
    if signature.width < 2 or signature.height < 2:
        raise PhoneJobError("Sign with your finger first.")
    photo = None
    photo_rel = ""
    raw_photo = item.get("image_b64") or item.get("photo_b64")
    if str(raw_photo or "").strip():
        photo = _decode_image(raw_photo)
    pdf_bytes = render_signed_change_order_pdf(
        job_key=job_key,
        work=work,
        description=description,
        amount=amount,
        signed_name=signed_name,
        signed_at=signed_at,
        signature=signature,
        photo=photo,
    )
    folder = _dir(root, work_dir, CHANGE_DIR)
    pdf_path = folder / f"{client_id}.pdf"
    meta_path = folder / f"{client_id}.json"
    photo_path = folder / f"{client_id}-photo.jpg"
    _write_bytes(root, pdf_path, pdf_bytes, held=False)
    if photo is not None:
        _write_bytes(root, photo_path, _jpeg_bytes(photo), held=False)
        photo_rel = f"{CHANGE_DIR}/{client_id}-photo.jpg"
    number = _company_change_order(
        root,
        job_key=job_key,
        work=work,
        client_id=client_id,
        description=description,
        amount=amount,
        pdf_path=pdf_path,
        source=source,
    )
    applied = False
    changes_invoice = False
    if number:
        import change_order_settle

        try:
            settled = change_order_settle.settle(
                root, change_order_settle.Sign(int(number))
            )
        except change_order_settle.ChangeOrderSettleError as exc:
            raise PhoneJobError(str(exc)) from exc
        applied = bool(settled.get("applied"))
        changes_invoice = bool(settled.get("changes_invoice"))
    payload = {
        "client_id": client_id,
        "kind": "change_order",
        "source": _ledger_note(source, client_id).split(":", 1)[0],
        "job_key": job_key,
        "work": work,
        "description": description,
        "amount": amount,
        "signed_name": signed_name,
        "signed_by": signed_name,
        "signature_method": "finger",
        "signed_at": signed_at,
        "pdf": f"{CHANGE_DIR}/{client_id}.pdf",
        "photo": photo_rel,
        "company_number": number,
        "applied": applied,
        "emailed": False,
        "sms": False,
        "posted_to_gnucash": False,
        "changes_estimate": False,
        "changes_invoice": changes_invoice,
    }
    _write_text(root, meta_path, json.dumps(payload, indent=2) + "\n", held=False)
    return {
        "ok": True,
        "client_id": client_id,
        "kind": "change_order",
        "pdf": payload["pdf"],
        "json": f"{CHANGE_DIR}/{client_id}.json",
        "company_number": number,
        "amount": amount,
        "signed_name": signed_name,
        "signed_at": signed_at,
        "duplicate": False,
        "retry": False,
    }


def _apply_change_order(
    root: Path,
    work_dir: Path,
    item: dict,
    client_id: str,
    *,
    job_key: str,
    work: str,
) -> dict:
    return save_signed_change_order(
        root,
        work_dir,
        item,
        client_id,
        job_key=job_key,
        work=work,
        source="desk",
    )


def _apply_estimate(
    root: Path,
    work_dir: Path,
    item: dict,
    client_id: str,
    *,
    job_key: str,
    work: str,
) -> dict:
    description = _clip(item.get("description"), MAX_TEXT)
    if not description:
        raise PhoneJobError("Enter what the estimate is for.")
    parsed = money(item.get("amount"))
    if parsed is None or parsed < 0:
        raise PhoneJobError("Enter the amount for this estimate.")
    payload = {
        "client_id": client_id,
        "kind": "quick_estimate",
        "job_key": job_key,
        "work": work,
        "description": description,
        "amount": f"{parsed:.2f}",
        "note": "Typed on the phone. Not a rate-card price.",
        "saved_at": _now(),
        "emailed": False,
        "sms": False,
        "posted_to_gnucash": False,
    }
    folder = _dir(root, work_dir, ESTIMATE_DIR)
    path = folder / f"{client_id}.json"
    _write_text(root, path, json.dumps(payload, indent=2) + "\n", held=True)
    return {
        "ok": True,
        "client_id": client_id,
        "kind": "estimate",
        "amount": payload["amount"],
        "description": description,
        "file": f"{ESTIMATE_DIR}/{client_id}.json",
        "retry": False,
    }


def _names_in_work(work_dir: Path) -> list:
    """Customer and last name on the estimate in this folder. Read only."""
    folder = work_dir / "estimates"
    if not folder.is_dir():
        return []
    import saved_estimates

    found: list = []
    for path in sorted(folder.glob("*.xlsx")):
        try:
            snap = saved_estimates.read_snapshot(path)
        except Exception:
            continue
        if not isinstance(snap, dict):
            continue
        found.append(snap.get("customer_name"))
        found.append(snap.get("last_name"))
        break
    return found


def deposit_blocked(job_key: str, work: str, work_dir: Path | None = None) -> bool:
    """True when this job is TEST, so it does not get a deposit.

 The job key, the work folder, and the customer name on the estimate
 all count. A smoke job that does not start with TEST is not blocked.
 """
    parts: list = [job_key, work]
    if work_dir is not None:
        try:
            parts.extend(_names_in_work(work_dir))
        except Exception:
            pass
    return job_is_test(*parts)


def _deposit_invoice(
    root: Path,
    *,
    job_key: str,
    work: str,
    client_id: str,
    amount: str,
    work_dir: Path | None = None,
) -> dict:
    if deposit_blocked(job_key, work, work_dir):
        raise PhoneJobError("A TEST job does not get a deposit invoice.")
    token = f"phone-deposit:{client_id}"
    try:
        existing = _find_tagged_row(
            list(invoice_book.read_book(root=root).get("rows") or []),
            token,
            job_key,
        )
        if existing is not None:
            return existing
        return invoice_book.allocate_invoice(
            job_key=job_key,
            work=work,
            inv_type="deposit",
            amount=amount,
            status="open",
            notes=token,
            root=root,
        )
    except job_books.JobBooksError as exc:
        raise PhoneJobError(str(exc)) from exc


def iter_deposit_files(root: Path):
    """Deposit JSON files under a books root. Shortcuts are not followed."""
    base = Path(root)
    if not base.is_dir() or base.is_symlink():
        return
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        current = Path(dirpath)
        kept = []
        for name in dirnames:
            child = current / name
            if child.is_symlink():
                continue
            kept.append(name)
        dirnames[:] = kept
        if current.name != DEPOSIT_DIR or current.is_symlink():
            continue
        for name in filenames:
            if not name.endswith(".json") or name.startswith("."):
                continue
            path = current / name
            if path.is_symlink() or not path.is_file():
                continue
            yield path


def _read_deposit(path: Path) -> Optional[dict]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict):
        return None
    return raw


def _invoice_number_of(data: dict) -> int:
    try:
        return int(data.get("invoice_number") or 0)
    except (TypeError, ValueError):
        return 0


def _deposit_cleared(data: dict) -> bool:
    """A paid or posted deposit file is not reused for the next tap."""
    if data.get("paid") is True:
        return True
    if str(data.get("paid") or "").strip().casefold() in {"true", "yes", "1"}:
        return True
    if data.get("posted_to_gnucash") is True:
        return True
    if str(data.get("books_status") or "").strip().upper() == "POSTED":
        return True
    return False


def _deposit_session_match(
    data: dict,
    *,
    invoice_number: int,
    session_id: str,
    card_url: str,
) -> bool:
    if _invoice_number_of(data) != int(invoice_number):
        return False
    session = str(data.get("card_session_id") or "").strip()
    url = str(data.get("card_url") or "").strip()
    wanted_session = str(session_id or "").strip()
    wanted_url = str(card_url or "").strip()
    if wanted_session and session and session == wanted_session:
        return True
    if wanted_url and url and url == wanted_url:
        return True
    return False


def find_deposit_for_session(
    root: Path,
    work_dir: Path,
    *,
    invoice_number: int,
    session_id: str = "",
    card_url: str = "",
) -> Optional[dict]:
    """The deposit file already saved for this invoice and checkout session."""
    folder = Path(work_dir) / DEPOSIT_DIR
    if not folder.is_dir() or folder.is_symlink():
        return None
    found = None
    for path in sorted(folder.glob("*.json")):
        if path.is_symlink() or not path.is_file() or path.name.startswith("."):
            continue
        try:
            _inside(root, path)
        except PhoneJobError:
            continue
        data = _read_deposit(path)
        if data is None or _deposit_cleared(data):
            continue
        if not _deposit_session_match(
            data,
            invoice_number=invoice_number,
            session_id=session_id,
            card_url=card_url,
        ):
            continue
        stamp = str(data.get("saved_at") or "9999")
        if found is None or stamp < str(found.get("saved_at") or "9999"):
            data = dict(data)
            data["_path"] = str(path)
            found = data
    return found


def save_deposit_file(root: Path, work_dir: Path, payload: dict, *, reused: bool) -> dict:
    """Write one deposit file. A reused checkout session keeps the file it already has."""
    body = dict(payload)
    client_id = str(body.get("client_id") or "").strip()
    if reused:
        existing = find_deposit_for_session(
            root,
            work_dir,
            invoice_number=_invoice_number_of(body),
            session_id=str(body.get("card_session_id") or ""),
            card_url=str(body.get("card_url") or ""),
        )
        if existing is not None:
            path = Path(str(existing.pop("_path")))
            shown = dict(existing)
            shown["reused_deposit"] = True
            shown["client_id"] = client_id or shown.get("client_id")
            try:
                rel = path.resolve().relative_to(Path(work_dir).resolve())
                shown["file"] = str(rel)
            except ValueError:
                shown["file"] = f"{DEPOSIT_DIR}/{path.name}"
            return shown
    folder = _dir(root, work_dir, DEPOSIT_DIR)
    path = folder / f"{client_id}.json"
    _write_text(root, path, json.dumps(body, indent=2) + "\n", held=False)
    shown = dict(body)
    shown["reused_deposit"] = False
    shown["file"] = f"{DEPOSIT_DIR}/{client_id}.json"
    return shown


def mark_schedule_deposit_paid(
    meta: dict,
    *,
    root: Path,
    invoice_number: int,
    payment_intent: str,
    paid_date: str = "",
    books_status: str = "",
    session_id: str = "",
    card_url: str = "",
    expect_file: bool = False,
) -> dict:
    """Mark Pay deposit files paid for this tap, or for this invoice and session.

 The same payment id marked twice does not add a second file. A phone
 clear that matches nothing is logged. The invoice book is not written.
 """
    info = dict(meta or {})
    client_id = str(info.get("phone_client_id") or "").strip()
    wanted_session = str(session_id or info.get("checkout_session_id") or info.get("card_session_id") or "").strip()
    wanted_url = str(card_url or "").strip()
    try:
        number = int(invoice_number)
    except (TypeError, ValueError):
        number = 0
    pi = str(payment_intent or "").strip()
    status = str(books_status or "").strip()
    updated: list[str] = []
    base = Path(root)
    for path in iter_deposit_files(base):
        try:
            _inside(base, path)
        except PhoneJobError:
            continue
        data = _read_deposit(path)
        if data is None:
            continue
        file_client = str(data.get("client_id") or "").strip()
        client_hit = bool(client_id) and file_client == client_id and (
            not number or _invoice_number_of(data) in {0, number}
        )
        session_hit = _deposit_session_match(
            data,
            invoice_number=number,
            session_id=wanted_session,
            card_url=wanted_url,
        )
        if not client_hit and not session_hit:
            continue
        already = (
            bool(data.get("paid"))
            and str(data.get("payment_intent") or "").strip() == pi
            and (not status or str(data.get("books_status") or "").strip() == status)
        )
        if not already:
            data["paid"] = True
            data["payment_intent"] = pi
            data["paid_date"] = str(paid_date or "")[:10]
            if status:
                data["books_status"] = status
            if status.upper() == "POSTED":
                data["posted_to_gnucash"] = True
            try:
                _write_text(base, path, json.dumps(data, indent=2) + "\n", held=False)
            except PhoneJobError as exc:
                _LOG.warning("Pay deposit file was not marked paid: %s (%s)", path, exc)
                continue
        updated.append(str(path))
    if expect_file and not updated:
        _LOG.warning(
            "No Pay deposit file matched invoice %s client %s session %s",
            number or "",
            client_id or "-",
            wanted_session or "-",
        )
    return {"updated": updated, "matched": len(updated)}


def _apply_deposit(
    root: Path,
    work_dir: Path,
    item: dict,
    client_id: str,
    *,
    job_key: str,
    work: str,
    stripe_client=None,
) -> dict:
    if deposit_blocked(job_key, work, work_dir):
        raise PhoneJobError("A TEST job does not get a deposit invoice.")
    if item.get("fee_shown") is not True:
        raise PhoneJobError("Show the credit card fee before creating a pay link.")
    quote = deposit_quote(item.get("amount"))
    if not quote.get("ok"):
        raise PhoneJobError(str(quote.get("error") or "Enter a deposit amount."))
    if not quote.get("enabled"):
        raise PhoneJobError(str(quote.get("reason") or "Pay links are off."))
    row = _deposit_invoice(
        root,
        job_key=job_key,
        work=work,
        client_id=client_id,
        amount=quote["amount"],
        work_dir=work_dir,
    )
    number = int(row.get("number") or 0)
    try:
        links = stripe_pay.create_pay_links(
            number,
            root=root,
            client=stripe_client,
            phone_meta={
                "phone_client_id": client_id,
                "job_key": job_key,
                "work": work,
                "purpose": "deposit",
            },
        )
    except stripe_pay.PayLinkError as exc:
        raise PhoneJobError(str(exc)) from exc
    payload = {
        "client_id": client_id,
        "job_key": job_key,
        "work": work,
        "invoice_number": number,
        "amount": links.get("amount") or quote["amount"],
        "fee": links.get("fee") or quote["fee"],
        "card_total": quote["card_total"],
        "disclaimer": stripe_pay.CREDIT_CARD_FEE_DISCLAIMER,
        "fee_applies_to": "credit card",
        "card_url": links.get("card_url") or "",
        "ach_url": links.get("ach_url") or "",
        "card_session_id": links.get("card_session_id") or "",
        "saved_at": _now(),
        "emailed": False,
        "sms": False,
        "paid": False,
        "payment_intent": "",
        "paid_date": "",
        "posted_to_gnucash": False,
    }
    stored = save_deposit_file(root, work_dir, payload, reused=bool(links.get("reused")))
    return {
        "ok": True,
        "client_id": client_id,
        "kind": "deposit",
        "invoice_number": number,
        "amount": stored.get("amount") or payload["amount"],
        "fee": stored.get("fee") or payload["fee"],
        "card_total": stored.get("card_total") or payload["card_total"],
        "disclaimer": stored.get("disclaimer") or payload["disclaimer"],
        "card_url": stored.get("card_url") or payload["card_url"],
        "ach_url": stored.get("ach_url") or payload["ach_url"],
        "file": stored.get("file") or f"{DEPOSIT_DIR}/{client_id}.json",
        "reused_deposit": bool(stored.get("reused_deposit")),
        "retry": False,
    }


def _permanent(message: str) -> bool:
    return (
        message.startswith("Show the credit card fee")
        or message.startswith("Enter ")
        or message.startswith("Use a ")
        or message.startswith("That image")
        or message.startswith("Sign ")
        or message.startswith("Due date")
        or message.startswith("Change order amount")
        or message.startswith("That punch")
        or message.startswith("A TEST job")
        or message.startswith("Refusing ")
        or message.startswith("That file would")
        or "must be" in message
    )


def _apply_one(
    root: Path,
    work_dir: Path,
    item: dict,
    *,
    job_key: str,
    work: str,
    stripe_client=None,
) -> dict:
    """File one item. The job lock is not held across the invoice or change-order book."""
    kind = str(item.get("kind") or "").strip().casefold()
    if kind == "note":
        kind = "punch"
    try:
        client_id = _client_id(item.get("client_id"))
    except PhoneJobError as exc:
        return _fail("", kind, str(exc), retry=False)

    def _existing() -> Optional[dict]:
        with job_lock(work_dir):
            return _stored(_load_index(work_dir), client_id)

    try:
        prior = _existing()
    except PhoneJobError as exc:
        if "field-sync.json" in str(exc):
            raise
        return _fail(client_id, kind, str(exc), retry=True)
    if prior is not None:
        return prior

    def _local(index: dict) -> dict:
        if kind == "photo":
            made = _apply_photo(root, work_dir, item, client_id)
        elif kind == "punch":
            made = _apply_punch(work_dir, item, client_id)
        elif kind == "punch_done":
            made = _apply_punch_done(work_dir, item, client_id)
        elif kind in ("estimate", "quick_estimate"):
            made = _apply_estimate(
                root, work_dir, item, client_id, job_key=job_key, work=work
            )
        else:
            raise PhoneJobError("That item is not a photo, note, change order, estimate, or deposit.")
        return _remember(root, index, work_dir, client_id, made)

    if kind in {"photo", "punch", "punch_done", "estimate"}:
        try:
            with job_lock(work_dir):
                index = _load_index(work_dir)
                again = _stored(index, client_id)
                if again is not None:
                    return again
                return _local(index)
        except PhoneJobError as exc:
            if "field-sync.json" in str(exc):
                raise
            return _fail(client_id, kind, str(exc), retry=not _permanent(str(exc)))

    try:
        if kind == "change_order":
            result = _apply_change_order(
                root, work_dir, item, client_id, job_key=job_key, work=work
            )
        elif kind == "deposit":
            import phone_job_view

            refusal = phone_job_view.refuse_money_tap(
                item,
                job_key=job_key,
                client_id=client_id,
                root=root,
            )
            if refusal is not None:
                return refusal
            result = _apply_deposit(
                root,
                work_dir,
                item,
                client_id,
                job_key=job_key,
                work=work,
                stripe_client=stripe_client,
            )
        else:
            return _fail(
                client_id,
                kind,
                "That item is not a photo, note, change order, estimate, or deposit.",
                retry=False,
            )
    except PhoneJobError as exc:
        return _fail(client_id, kind, str(exc), retry=not _permanent(str(exc)))

    with job_lock(work_dir):
        index = _load_index(work_dir)
        again = _stored(index, client_id)
        if again is not None:
            return again
        return _remember(root, index, work_dir, client_id, result)


def sync_items(
    job_key: str,
    *,
    year: object,
    work: str,
    items: list,
    root: str = "",
    stripe_client=None,
) -> dict:
    """File a batch into the job folder. Same ``client_id`` does not write twice."""
    key = _job_key(job_key)
    slug = _work_slug(work)
    base, folder = ensure_work_dir(key, year=year, work=slug, root=root)
    batch = list(items or [])
    extra = batch[MAX_BATCH:]
    batch = batch[:MAX_BATCH]
    results: list[dict] = []
    for raw in batch:
        if not isinstance(raw, dict):
            results.append(_fail("", "", "That item was not a record.", retry=False))
            continue
        results.append(
            _apply_one(
                base,
                folder,
                raw,
                job_key=key,
                work=slug,
                stripe_client=stripe_client,
            )
        )
    for raw in extra:
        cid = ""
        kind = ""
        if isinstance(raw, dict):
            cid = str(raw.get("client_id") or "")
            kind = str(raw.get("kind") or "")
        results.append(_fail(cid, kind, "Send up to 30 items at a time.", retry=True))
    return {
        "ok": True,
        "job_key": key,
        "work": slug,
        "results": results,
        "filed": sum(1 for row in results if row.get("ok")),
    }


def _caption_for(path: Path) -> str:
    side = path.with_suffix(".json")
    if not side.is_file() or side.is_symlink():
        return ""
    try:
        raw = json.loads(side.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError):
        return ""
    if not isinstance(raw, dict):
        return ""
    return _clip(raw.get("caption"), MAX_CAPTION)


def list_photos(work_dir: Path) -> list[dict]:
    rows = []
    for photo in job_ops.list_job_photos(work_dir):
        path = Path(photo["path"])
        rows.append(
            {
                "name": photo["name"],
                "file": f"{PHOTO_DIR}/{photo['name']}",
                "caption": _caption_for(path),
            }
        )
    return rows


def _image_suffix(blob: bytes) -> str:
    """File type from the bytes, not the name the phone sent."""
    if blob.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if blob.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if len(blob) >= 12 and blob[:4] == b"RIFF" and blob[8:12] == b"WEBP":
        return ".webp"
    if len(blob) >= 12 and blob[4:8] == b"ftyp" and blob[8:12] in _HEIF_BRANDS:
        return ".heic"
    raise PhoneJobError("Use a JPEG, PNG, WebP, or HEIC photo.")


def _refuse_tree(path: Path) -> None:
    """Backup trees, the estimator jobs dir, and external-drive media folders stay untouched."""
    parts = [part.casefold() for part in Path(path).parts]
    if "backups" in parts:
        raise PhoneJobError("Refusing to write a backup folder.")
    if "work/videos" in "/".join(parts):
        raise PhoneJobError("Refusing to write under Work/Videos.")
    for index in range(len(parts) - 1):
        if parts[index] == "estimator" and parts[index + 1] == "jobs":
            raise PhoneJobError("Photos go in the books job folder.")


def _existing_house(job_key: str, *, year: object, root: str = "") -> tuple[Path, Path]:
    """``(books root, <year>/jobs/<JobKey>)``. Does not create the job folder.

 The lookup is ``job_books.find_job_folder``. Photos are not filed under a
 work slug and not under ``estimator/jobs``.
 """
    base = _root(root)
    _refuse_tree(base)
    key = _job_key(job_key)
    found = job_books.find_job_folder(key, year=year, work="", root=base)
    if found is None or found.is_symlink() or not found.is_dir():
        raise PhoneJobError("That job folder is not on this computer.")
    house = _inside(base, found)
    try:
        parts = house.relative_to(base.resolve()).parts
    except ValueError as exc:
        raise PhoneJobError("That job folder is not on this computer.") from exc
    if len(parts) != 3 or parts[1] != "jobs" or parts[2] != key or not re.fullmatch(r"\d{4}", parts[0]):
        raise PhoneJobError("That job folder is not on this computer.")
    _refuse_tree(house)
    return base, house


def _photos_dir(root: Path, house: Path) -> Path:
    """Create ``photos/`` inside a job folder that already exists."""
    folder = house / PHOTO_DIR
    if folder.is_symlink():
        raise PhoneJobError("Refusing to follow a shortcut out of the job folder.")
    if folder.exists() and not folder.is_dir():
        raise PhoneJobError("That photo folder is not a folder.")
    try:
        folder.mkdir(exist_ok=True)
    except FileNotFoundError as exc:
        raise PhoneJobError("That job folder is not on this computer.") from exc
    return _inside(root, folder)


def _thumbs_dir(root: Path, photos: Path) -> Path:
    folder = photos / THUMB_DIR
    if folder.is_symlink():
        raise PhoneJobError("Refusing to follow a shortcut out of the job folder.")
    try:
        folder.mkdir(exist_ok=True)
    except FileNotFoundError as exc:
        raise PhoneJobError("That job folder is not on this computer.") from exc
    resolved = _inside(root, folder)
    if resolved.parent != photos.resolve():
        raise PhoneJobError("Refusing to follow a shortcut out of the job folder.")
    return resolved


def _thumb_name(original: str) -> str:
    return f"{original}.jpg"


def _thumbnail_jpeg(blob: bytes, suffix: str) -> bytes:
    """Small JPEG for the phone list. HEIC uses pillow-heif."""
    if suffix in {".heic", ".heif"}:
        try:
            import pillow_heif
        except ImportError as exc:
            raise PhoneJobError("HEIC photos need pillow-heif on this computer.") from exc
        pillow_heif.register_heif_opener()
    old_max = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    try:
        try:
            img = Image.open(BytesIO(blob))
            img = ImageOps.exif_transpose(img)
            img.load()
        except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
            raise PhoneJobError("That photo could not be read.") from exc
    finally:
        Image.MAX_IMAGE_PIXELS = old_max
    if img.width > MAX_EDGE or img.height > MAX_EDGE:
        raise PhoneJobError("That image is too large.")
    thumb = img.copy()
    thumb.thumbnail((THUMB_EDGE, THUMB_EDGE))
    buf = BytesIO()
    thumb.convert("RGB").save(buf, format="JPEG", quality=80)
    return buf.getvalue()


def _photo_read_name(name: str) -> str:
    text = str(name or "").strip()
    if Path(text).name != text or not _PHOTO_READ_NAME.fullmatch(text):
        raise PhoneJobError("That photo name is not on this job.")
    if Path(text).suffix.casefold() not in _PHOTO_READ_SUFFIXES:
        raise PhoneJobError("That photo name is not on this job.")
    lowered = text.casefold()
    if lowered in {"customers.json", "mileage.json"} or lowered.endswith(".gnucash"):
        raise PhoneJobError("That photo name is not on this job.")
    return text


def _name_taken(path: Path) -> bool:
    return path.exists() or path.is_symlink()


def _photo_stamp_name(folder: Path, when: datetime, suffix: str) -> str:
    """``YYYYMMDD-HHMMSS.ext``, then ``-2`` upward. Never replaces a file."""
    stamp = when.strftime("%Y%m%d-%H%M%S")
    candidates = [f"{stamp}{suffix}"]
    candidates.extend(f"{stamp}-{n}{suffix}" for n in range(2, 100))
    for name in candidates:
        if not _name_taken(folder / name):
            return name
    raise PhoneJobError("Too many photos in that same second.")


def _photo_pair(raw: object) -> tuple[str, bytes]:
    label = "photo"
    blob = b""
    if isinstance(raw, (bytes, bytearray)):
        blob = bytes(raw)
    elif isinstance(raw, (tuple, list)) and len(raw) >= 2:
        label = str(raw[0] or "photo").strip() or "photo"
        if isinstance(raw[1], (bytes, bytearray)):
            blob = bytes(raw[1])
    return label, blob


def save_job_photos(
    job_key: str,
    *,
    year: object,
    work: str,
    files: list,
    root: str = "",
) -> dict:
    """Keep original photo bytes in ``<year>/jobs/<JobKey>/photos/``.

 ``work`` is the open phone job and is not part of the path. The job folder
 must already exist. A JPEG thumbnail is written beside it in ``.thumbs``.
 An existing file is never replaced.
 """
    del work
    if not job_photos_enabled():
        raise PhoneJobError("Job photos are off.")
    base, house = _existing_house(job_key, year=year, root=root)
    batch = list(files or [])
    if not batch:
        raise PhoneJobError("Snap a photo first.")
    if len(batch) > MAX_BATCH:
        raise PhoneJobError("Send up to 30 photos at a time.")
    ready: list[tuple[str, bytes, str, bytes]] = []
    errors: list[str] = []
    for raw in batch:
        label, blob = _photo_pair(raw)
        try:
            if not blob:
                raise PhoneJobError("That image is empty.")
            if len(blob) > JOB_PHOTO_MAX_BYTES:
                raise PhoneJobError("That image is over 15 MB.")
            suffix = _image_suffix(blob)
            thumb = _thumbnail_jpeg(blob, suffix)
        except PhoneJobError as exc:
            errors.append(f"{label}: {exc}")
            continue
        ready.append((label, blob, suffix, thumb))
    if not ready:
        raise PhoneJobError(errors[0] if errors else "Snap a photo first.")
    photos = _photos_dir(base, house)
    saved: list[dict] = []
    when = _photo_now()
    with job_lock(house):
        thumbs = _thumbs_dir(base, photos)
        for label, blob, suffix, thumb in ready:
            path: Optional[Path] = None
            try:
                name = _photo_stamp_name(photos, when, suffix)
                path = photos / name
                thumb_path = thumbs / _thumb_name(name)
                if _name_taken(path) or _name_taken(thumb_path):
                    raise PhoneJobError("That photo name is already in this job.")
                _write_bytes(base, path, blob, held=True)
                try:
                    _write_bytes(base, thumb_path, thumb, held=True)
                except PhoneJobError:
                    if path.is_file() and not path.is_symlink():
                        path.unlink()
                    raise
            except PhoneJobError as exc:
                errors.append(f"{label}: {exc}")
                continue
            saved.append(
                {"name": name, "file": f"{PHOTO_DIR}/{name}", "bytes": len(blob)}
            )
    if not saved:
        raise PhoneJobError(errors[0] if errors else "Snap a photo first.")
    return {"saved": saved, "errors": errors}


def list_job_site_photos(
    job_key: str,
    *,
    year: object,
    work: str,
    root: str = "",
) -> list[dict]:
    """Names of photos in the job folder. Does not create the folder."""
    del work
    _base, house = _existing_house(job_key, year=year, root=root)
    photos = house / PHOTO_DIR
    if photos.is_symlink() or not photos.is_dir():
        return []
    rows = []
    try:
        children = list(photos.iterdir())
    except OSError:
        return []
    for path in children:
        if path.is_symlink() or not path.is_file() or path.name.startswith("."):
            continue
        if path.suffix.casefold() not in _PHOTO_READ_SUFFIXES:
            continue
        rows.append({"name": path.name, "file": f"{PHOTO_DIR}/{path.name}"})
    rows.sort(key=lambda row: row["name"].casefold())
    return rows


def _read_house_photo(base: Path, house: Path, name: str) -> tuple[Path, Path, str]:
    text = _photo_read_name(name)
    photos = house / PHOTO_DIR
    path = photos / text
    if path.is_symlink() or not path.is_file():
        raise PhoneJobError("That photo is not on this job.")
    resolved = _inside(base, path)
    if not photos.is_dir() or photos.is_symlink() or _inside(base, photos) not in resolved.parents:
        raise PhoneJobError("That photo is not on this job.")
    try:
        size = resolved.stat().st_size
    except OSError as exc:
        raise PhoneJobError("That photo is not on this job.") from exc
    if size > JOB_PHOTO_MAX_BYTES:
        raise PhoneJobError("That image is over 15 MB.")
    return resolved, photos, text


def read_job_photo(
    job_key: str,
    *,
    year: object,
    work: str,
    name: str,
    root: str = "",
) -> bytes:
    """Original bytes of one photo already in this job's photos folder."""
    del work
    base, house = _existing_house(job_key, year=year, root=root)
    resolved, _photos, _text = _read_house_photo(base, house, name)
    return resolved.read_bytes()


def read_job_thumb(
    job_key: str,
    *,
    year: object,
    work: str,
    name: str,
    root: str = "",
) -> bytes:
    """JPEG thumbnail from ``photos/.thumbs``. Writes it on demand."""
    del work
    base, house = _existing_house(job_key, year=year, root=root)
    resolved, photos, text = _read_house_photo(base, house, name)
    thumb_path = photos / THUMB_DIR / _thumb_name(text)
    if thumb_path.is_symlink():
        raise PhoneJobError("Refusing to follow a shortcut out of the job folder.")
    if thumb_path.is_file():
        data = _inside(base, thumb_path).read_bytes()
        if data.startswith(b"\xff\xd8\xff") and len(data) <= JOB_PHOTO_MAX_BYTES:
            return data
    blob = resolved.read_bytes()
    thumb = _thumbnail_jpeg(blob, Path(text).suffix.casefold())
    with job_lock(house):
        if thumb_path.is_symlink():
            raise PhoneJobError("Refusing to follow a shortcut out of the job folder.")
        if not (thumb_path.is_file() and thumb_path.read_bytes().startswith(b"\xff\xd8\xff")):
            folder = _thumbs_dir(base, photos)
            dest = folder / _thumb_name(text)
            if dest.is_symlink():
                raise PhoneJobError("Refusing to follow a shortcut out of the job folder.")
            _write_bytes(base, dest, thumb, held=True)
    return thumb


def _read_json_dir(root: Path, folder: Path) -> list[dict]:
    if not folder.is_dir() or folder.is_symlink():
        return []
    found = []
    try:
        children = list(folder.iterdir())
    except OSError:
        return []
    for path in children:
        if not path.is_file() or path.is_symlink() or path.suffix.casefold() != ".json":
            continue
        if path.name.startswith("."):
            continue
        try:
            _inside(root, path)
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (PhoneJobError, OSError, UnicodeError, ValueError, json.JSONDecodeError):
            continue
        if isinstance(raw, dict):
            found.append(raw)
    found.sort(key=lambda row: str(row.get("saved_at") or row.get("signed_at") or ""))
    return found


def receipts_view(root: Path, work_dir: Path) -> dict:
    """Read a receipts summary if Books already wrote one. Never creates it."""
    path = job_costing.receipts_summary_path(work_dir)
    if path.is_symlink():
        raise PhoneJobError("Refusing to follow a receipts shortcut.")
    if not path.is_file():
        return {
            "linked": False,
            "line": job_costing.RECEIPTS_LINE,
            "summary": None,
        }
    _inside(root, path)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError):
        return {
            "linked": True,
            "line": "Receipts summary is on the job but could not be read.",
            "summary": None,
        }
    summary = raw if isinstance(raw, dict) else {"value": raw}
    return {"linked": True, "line": "Receipts summary is on this job.", "summary": summary}


def summary(
    job_key: str,
    *,
    year: object,
    work: str,
    root: str = "",
) -> dict:
    """What the phone shows for one job. Does not create the folder."""
    base, folder = locate_work_dir(job_key, year=year, work=work, root=root)
    exists = folder.is_dir()
    pay = stripe_pay.pay_links_status()
    return {
        "job_key": _job_key(job_key),
        "work": _work_slug(work),
        "year": str(year),
        "folder_ready": exists,
        "photos": list_photos(folder) if exists else [],
        "punch": job_ops.load_punch_list(folder) if exists else [],
        "change_orders": _read_json_dir(base, folder / CHANGE_DIR) if exists else [],
        "estimates": _read_json_dir(base, folder / ESTIMATE_DIR) if exists else [],
        "deposits": _read_json_dir(base, folder / DEPOSIT_DIR) if exists else [],
        "receipts": receipts_view(base, folder),
        "pay_links_enabled": bool(pay.get("enabled")),
        "pay_links_reason": str(pay.get("reason") or ""),
        "disclaimer": stripe_pay.CREDIT_CARD_FEE_DISCLAIMER,
    }
