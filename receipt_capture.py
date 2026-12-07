"""Cash and other-store receipt photos. Drafts only.

A receipt is a photo plus a JSON file in the job folder, same pair the
monthly books run already reads for Home Depot receipts:

 <books-root>/<year>/jobs/<JobKey>/receipts/<id>.json
 <books-root>/<year>/jobs/<JobKey>/receipts/<id>.jpg

Work folders sit one level deeper (``kitchen/receipts``). Overhead cash
goes under ``<year>/overhead/<bucket>/receipts``. A personal receipt, and
any personal line on a split receipt, is owner draw. Owner draw is not an
expense and is not a materials line. Fuel, repairs, insurance, and upkeep
for the main truck are owner draw too: that truck uses the IRS standard
mileage rate. The Ram dump truck is actual cost. Equipment fuel can stay
on a job.

Nothing here writes GnuCash, and nothing here writes ``close.txt``. The
monthly run picks the JSON up later. The books folder is the shared
resolver (``TRT_BOOKS_ROOT``, then ``books_config.json``).

A save re-reads the drafts under a lock before it writes. A second tap of
the same receipt within a few seconds is refused. A month file under
``_SYSTEM/receipt-review/`` uses the Home Depot receipt columns so the
drafts can be reviewed and imported later. That file is not dropped where
the monthly books run would read a Home Depot export.

The photo reader is ``tesseract`` on PATH when it is installed. An optional
reader is used only when both ``TRT_OCR_API_URL`` and ``TRT_OCR_API_KEY``
are set in the environment. The key is never stored on the receipt. When
neither reader is available, the page says so and the numbers are typed.
"""

from __future__ import annotations

import base64
import csv
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Optional

import job_books
from finance_start import finance_visible
from money import money

# job_books puts the shared books folder on sys.path before importing atomic_io.
import atomic_io

RECEIPTS_DIRNAME = "receipts"
OWNER_DRAW_BUCKET = "owner-draw"
DOUBLE_TAP_SECONDS = 3
DOUBLE_TAP_MESSAGE = "That receipt was just saved."
_LOCK_TIMEOUT_SEC = 8.0
_CSV_COLUMNS = (
    "date",
    "source",
    "invoice",
    "amount",
    "store",
    "description",
    "job",
    "zone",
)
_FORMULA_START = "=+-@"


def receipts_enabled() -> bool:
    """Cash receipt photos stay off until the shop turns them on.

 Live does not run this page yet. Set TRT_RECEIPTS to yes, true, on, or 1
 and restart. Anything else, including a blank value, leaves receipts off.
 """
    import env_switch

    return env_switch.on("TRT_RECEIPTS")
SCHEMA = "trt-receipt-1"
SOURCE = "Cash"
READER_MISSING = (
    "The receipt reader is not installed on this computer (tesseract is missing). "
    "Type the store, date, total, and tax. You can still save the draft."
)
_ID_RE = re.compile(r"^rcpt-[0-9a-f]{12}$")
_MAX_IMAGE = 8_000_000
_MAX_STORE = 80
_MAX_DESC = 80
_MAX_INVOICE = 40
_OVERHEAD_BUCKETS = frozenset(job_books.OVERHEAD_BUCKETS.values()) | {"cash"}
_IMAGE_KIND = {
    b"\xff\xd8\xff": ".jpg",
    b"\x89PNG\r\n\x1a\n": ".png",
    b"RIFF": ".webp",
}
_DATE_LINE = re.compile(
    r"\b(?P<y>\d{4})-(?P<m>\d{2})-(?P<d>\d{2})\b"
    r"|"
    r"\b(?P<mon>Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*"
    r"\s+(?P<md>\d{1,2}),?\s+(?P<my>\d{4})\b"
    r"|"
    r"\b(?P<n1>\d{1,2})[/-](?P<n2>\d{1,2})[/-](?P<n3>\d{2,4})\b",
    re.IGNORECASE,
)
_MONEY = re.compile(r"\$?\s*(\d{1,3}(?:,\d{3})*|\d+)\.(\d{2})\b")
_TOTAL_LINE = re.compile(
    r"(?i)\b(?:grand\s+total|amount\s+due|balance\s+due|total)\b(?!\s*tax)"
)
_SKIP_TOTAL = re.compile(r"(?i)subtotal|sub-total|\bchange\b|\bcash\s+tend")
_TAX_LINE = re.compile(r"(?i)\b(?:sales\s+tax|(?<!sub)tax)\b")
_SKIP_TAX = re.compile(r"(?i)taxable|tax\s+id|pretax|pre-tax")
_MONTHS = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}


class ReceiptError(ValueError):
    """A receipt the user can fix. Nothing was written when this is raised."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ARG002
        return None


def open_books_root(explicit: Path | None = None) -> Path:
    """Books folder from the shared resolver. Does not create it."""
    try:
        path = Path(explicit) if explicit is not None else job_books.resolve_books_root()
    except job_books.JobBooksError as exc:
        raise ReceiptError(str(exc)) from exc
    if not path.is_dir():
        raise ReceiptError(f"Books folder is not there: {path}")
    if job_books.is_gnucash_path(path):
        raise ReceiptError("Receipts are not written into GnuCash.")
    return path


def image_kind(data: bytes) -> str:
    """File suffix for a jpeg, png, or webp. Empty when the bytes are not a photo."""
    if not data or len(data) > _MAX_IMAGE:
        return ""
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return ".webp"
    for magic, suffix in _IMAGE_KIND.items():
        if magic == b"RIFF":
            continue
        if data.startswith(magic):
            return suffix
    return ""


def parse_receipt_text(text: str) -> dict[str, str]:
    """Store, date, total, and tax from receipt text. Missing fields stay blank.

 Totals skip subtotal and change. Tax is the sales-tax line, not the total.
 """
    raw_lines = [ln.strip() for ln in (text or "").splitlines()]
    return {
        "store": _store_from_lines(raw_lines),
        "date": _date_from_text(text or ""),
        "total": _labeled_money(raw_lines, _TOTAL_LINE, _SKIP_TOTAL),
        "tax": _labeled_money(raw_lines, _TAX_LINE, _SKIP_TAX),
    }


def read_receipt_image(data: bytes) -> dict[str, str]:
    """Read a photo. Local tesseract, or the optional env reader when both are set.

 The return includes ``text`` for the screen only. Save does not keep it.
 """
    kind = image_kind(data)
    if not kind:
        raise ReceiptError("Use a JPEG, PNG, or WebP photo, 8 MB or smaller.")
    note = ""
    text = ""
    try:
        text = _ocr_text(data, kind)
    except ReceiptError as exc:
        note = str(exc)
        text = ""
    fields = parse_receipt_text(text)
    if not text and not note:
        if reader_available():
            note = "The receipt reader did not find any words. Type the store, date, total, and tax."
        else:
            note = READER_MISSING
    elif text and not fields["total"]:
        note = "The photo was read, but the total was not found. Type it in."
    fields["note"] = note
    fields["text"] = text
    return fields


def split_tax(amounts: list, tax: object) -> list[str]:
    """Share of the receipt tax for each line. Last line takes the leftover cents.

 Tax is already inside the total. These shares are not added on top.
 """
    tax_m = money(tax if str(tax or "").strip() else "0")
    if tax_m is None or tax_m < 0:
        raise ReceiptError("Tax has to be a number, or blank.")
    parsed = []
    for amount in amounts:
        got = money(amount)
        if got is None:
            raise ReceiptError("Each split line needs an amount greater than zero.")
        parsed.append(got)
    if not parsed or tax_m == 0:
        return ["0.00"] * len(parsed)
    total = sum(parsed, Decimal("0"))
    shares = []
    used = Decimal("0")
    for amount in parsed[:-1]:
        share = money(tax_m * amount / total) or Decimal("0")
        if share < 0:
            share = Decimal("0")
        if used + share > tax_m:
            share = tax_m - used
        shares.append(share)
        used += share
    last = tax_m - used
    if last < 0:
        last = Decimal("0")
    shares.append(last)
    return [f"{part:.2f}" for part in shares]


def normalize_lines(
    lines: list[dict] | None,
    *,
    tag: str,
    total: str,
    store: str,
    date_value: str,
    invoice: str,
    job_key: str,
    work: str = "",
    tax: object = "0",
) -> list[dict]:
    """Split lines that add up to the total. Personal lines are owner draw.

 A line can name its own job. The photo still lives with the receipt.
 Tax is split across the lines by amount.
 """
    place = _tag(tag)
    rows_in = list(lines or [])
    if not rows_in:
        rows_in = [
            {
                "description": store or "Receipt",
                "amount": total,
                "bucket": _default_bucket(place),
            }
        ]
    out: list[dict] = []
    for raw in rows_in:
        if not isinstance(raw, dict):
            raise ReceiptError("Each split line needs a description and an amount.")
        bucket = _bucket(raw.get("bucket") or raw.get("where") or "", place)
        if place == "personal" and bucket != "owner_draw":
            raise ReceiptError("A personal receipt goes to owner draw, not an expense.")
        amount = money(raw.get("amount"))
        if amount is None or amount <= 0:
            raise ReceiptError("Each split line needs an amount greater than zero.")
        desc = " ".join(str(raw.get("description") or "").split())
        if not desc:
            desc = store or "Receipt"
        if len(desc) > _MAX_DESC:
            raise ReceiptError("A line description is too long.")
        use = normalize_use(raw.get("use") or raw.get("vehicle") or "")
        review_reason = ""
        if use != "not" and vehicle_operating(desc, use, store=store):
            if not use:
                review_reason = _REVIEW_VEHICLE
            elif use == "main":
                bucket = "owner_draw"
        elif not use and needs_vehicle(desc, store=store):
            review_reason = _REVIEW_VEHICLE
        line_key, line_work = _line_job(raw, bucket, job_key, work)
        if review_reason:
            close_zone = ""
            zone = "review"
            expense = False
        else:
            close_zone = "" if bucket == "owner_draw" else bucket
            zone = "owner_draw" if bucket == "owner_draw" else bucket
            expense = bucket != "owner_draw"
        out.append(
            {
                "description": desc,
                "amount": f"{amount:.2f}",
                "bucket": bucket,
                "zone": zone,
                "close_zone": close_zone,
                "expense": expense,
                "reason": review_reason,
                "date": date_value,
                "source": SOURCE,
                "invoice": invoice,
                "store": store,
                "job_key": line_key,
                "work": line_work,
                "use": use,
            }
        )
    got = money(sum(money(row["amount"]) or 0 for row in out))
    want = money(total)
    if got != want:
        raise ReceiptError(
            f"The lines add up to ${got:.2f}. The total is ${want:.2f}. They need to match."
        )
    for row, share in zip(out, split_tax([row["amount"] for row in out], tax)):
        row["tax"] = share
    return out


def save_receipt(
    *,
    image: bytes | None,
    store: str,
    date_value: str,
    total: object,
    tax: object = "0",
    tag: str,
    job_key: str = "",
    work: str = "",
    lines: list[dict] | None = None,
    invoice: str = "",
    overhead_bucket: str = "",
    confirmed: bool = False,
    force: bool = False,
    allow_without_photo: bool = False,
    receipt_id: str = "",
    root: Path | None = None,
) -> dict:
    """Write the photo and the JSON draft. Refuses GnuCash and close.txt."""
    try:
        import phone_job_view as _phone_board

        _phone_board.note_board_write()
    except Exception:
        pass
    if not confirmed:
        raise ReceiptError("Check the store, date, total, and tax, then save.")
    books = open_books_root(root)
    place = _tag(tag)
    day = _require_date(date_value)
    total_m = money(total)
    if total_m is None or total_m <= 0:
        raise ReceiptError("Enter the receipt total.")
    tax_m = money(tax if str(tax or "").strip() else "0")
    if tax_m is None or tax_m < 0:
        raise ReceiptError("Tax has to be a number, or blank.")
    if tax_m > total_m:
        raise ReceiptError("Tax cannot be more than the total.")
    store_s = _clean_store(store)
    inv = _clean_invoice(invoice)
    key = ""
    slug = ""
    bucket = ""
    if place == "job":
        try:
            key = job_books._require_job_key(job_key)
        except job_books.JobBooksError as exc:
            raise ReceiptError(
                "Pick a job, or type a job key like Sample_100-Example-St."
            ) from exc
        slug = job_books._normalize_work_slug(work)
    elif place == "overhead":
        bucket = _overhead_name(overhead_bucket)
    fields = normalize_lines(
        lines,
        tag=place,
        total=f"{total_m:.2f}",
        store=store_s,
        date_value=day,
        invoice=inv,
        job_key=key,
        work=slug,
        tax=f"{tax_m:.2f}",
    )
    rid = (receipt_id or "").strip() or f"rcpt-{uuid.uuid4().hex[:12]}"
    if _ID_RE.fullmatch(rid) is None:
        raise ReceiptError("That receipt id is not one this page saved.")
    folder = _folder(
        books,
        tag=place,
        job_key=key,
        work=slug,
        year=day[:4],
        overhead_bucket=bucket,
    )
    total_s = f"{total_m:.2f}"
    image_bytes = bytes(image) if image else None
    if image_bytes is not None and not image_kind(image_bytes):
        raise ReceiptError("Use a JPEG, PNG, or WebP photo, 8 MB or smaller.")
    if image_bytes is None and not allow_without_photo and not (receipt_id or "").strip():
        raise ReceiptError("Add a photo of the receipt.")

    def commit() -> dict:
        folder_now = _folder(
            books,
            tag=place,
            job_key=key,
            work=slug,
            year=day[:4],
            overhead_bucket=bucket,
        )
        if folder_now.resolve() != folder.resolve():
            raise ReceiptError("That folder is outside the books folder.")
        rows = _draft_rows(books)
        prior = next((row for row in rows if row.get("id") == rid), None)
        prior_path = Path(str(prior.get("path") or "")) if prior else None
        if prior_path is not None and prior_path.parent.resolve() != folder_now.resolve():
            raise ReceiptError("That receipt already lives in another folder.")
        if image_bytes is not None:
            suffix = image_kind(image_bytes) or ""
            if not suffix:
                raise ReceiptError("Use a JPEG, PNG, or WebP photo, 8 MB or smaller.")
        elif prior is None and not allow_without_photo:
            raise ReceiptError("Add a photo of the receipt.")
        elif prior is None or prior_path is None:
            suffix = ""
        else:
            suffix = _existing_suffix(prior_path)
        matches = [
            row
            for row in rows
            if row.get("id") != rid
            and _same_draft(
                row,
                store=store_s,
                day=day,
                total=total_s,
                job_key=key,
                tag=place,
            )
        ]
        if any(_is_double_tap(row.get("created_at")) for row in matches):
            raise ReceiptError(DOUBLE_TAP_MESSAGE)
        if matches and not force:
            raise ReceiptError(
                "A draft with this store, date, and total is already saved. "
                "Save anyway only if this is a second receipt."
            )
        image_name = f"{rid}{suffix}" if suffix else ""
        if image_name and Path(image_name).name != image_name:
            raise ReceiptError("That photo name is not a receipt file.")
        json_path = folder_now / f"{rid}.json"
        image_path = folder_now / image_name if image_name else None
        record = {
            "schema": SCHEMA,
            "id": rid,
            "status": "draft",
            "posted": False,
            "gnucash": False,
            "kind": "receipt",
            "source": SOURCE,
            "store": store_s,
            "date": day,
            "invoice": inv,
            "amount": total_s,
            "tax": f"{tax_m:.2f}",
            "tag": place,
            "job_key": key,
            "work": slug,
            "overhead_bucket": bucket,
            "image": image_name,
            "lines": fields,
            "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        folder_now.mkdir(parents=True, exist_ok=True)
        _guard(books, folder_now)
        _guard(books, json_path)
        if image_path is not None:
            _guard(books, image_path)
        if image_bytes is not None and image_path is not None:
            atomic_io.atomic_write_bytes(image_path, image_bytes, locked=True)
        atomic_io.atomic_write_text(
            json_path, json.dumps(record, indent=2) + "\n", encoding="utf-8", locked=True
        )
        _drop_lock(json_path)
        if image_path is not None:
            _drop_lock(image_path)
        if prior_path is not None and prior_path.resolve() != json_path.resolve():
            _unlink_quiet(prior_path)
            old_image = prior_path.with_name(_image_name_from_json(prior_path))
            if image_path is None or old_image.resolve() != image_path.resolve():
                _unlink_quiet(old_image)
        try:
            job_books.mirror_to_clone(json_path, root=books)
            if image_path is not None and image_path.is_file():
                job_books.mirror_to_clone(image_path, root=books)
        except job_books.LiveBooksWrite:
            raise
        except Exception:
            pass
        saved = dict(record)
        saved["path"] = str(json_path)
        saved["image_path"] = str(image_path) if image_path is not None else ""
        return saved

    return _with_receipt_lock(books, commit)


def list_receipts(root: Path | None = None, *, limit: int = 40) -> list[dict]:
    """Newest drafts first. Skips anything that is not a receipt draft."""
    books = open_books_root(root)
    rows: list[dict] = []
    for path in _receipt_json_files(books):
        rec = _read_record(path)
        if rec is None or not finance_visible(rec.get("date")):
            continue
        rec["path"] = str(path)
        rows.append(rec)
    rows.sort(key=lambda row: (row.get("date") or "", row.get("id") or ""), reverse=True)
    return rows[:limit]


def job_material_lines(
    root: Path | None,
    job_key: str,
    work: str = "",
) -> list[dict]:
    """Materials lines tagged to this job. Read only.

 Includes receipts already marked posted. Owner draw, review, other jobs,
 and lines with no job are left out. Does not create a file and does not
 open GnuCash.
 """
    key = str(job_key or "").strip()
    work_slug = str(work or "").strip()
    if root is None or not key:
        return []
    books = Path(root)
    if not books.is_dir():
        return []
    found: list[dict] = []
    for path in _receipt_json_files(books):
        rec = _read_record(path, include_posted=True)
        if not isinstance(rec, dict):
            continue
        posted = rec.get("posted") is True or rec.get("gnucash") is True
        for line in rec.get("lines") or []:
            if not isinstance(line, dict):
                continue
            if str(line.get("zone") or "").strip().casefold() != "materials":
                continue
            if str(line.get("job_key") or "").strip() != key:
                continue
            row_work = str(line.get("work") or "").strip()
            if work_slug and row_work and row_work != work_slug:
                continue
            amount = money(line.get("amount"))
            if amount is None or amount <= 0:
                continue
            day = str(line.get("date") or rec.get("date") or "")[:10]
            if not finance_visible(day):
                continue
            found.append({
                "amount": amount,
                "date": day,
                "posted": posted,
            })
    return found


def job_material_spend(
    root: Path | None,
    job_key: str,
    work: str = "",
) -> tuple[Optional[Decimal], int]:
    """Sum materials lines tagged to this job. Read only.

 Includes receipts already marked posted. Owner draw, review, other jobs,
 and lines with no job are left out. Returns no total when nothing is tagged.
 Does not create a file and does not open GnuCash.
 """
    lines = job_material_lines(root, job_key, work)
    if not lines:
        return None, 0
    summed = money(sum((row["amount"] for row in lines), Decimal("0")))
    if summed is None:
        return None, 0
    return summed, len(lines)


def month_draft_rows(root: Path, year: int, month: int) -> dict[str, list[dict]]:
    """Rows the monthly books run can pick up. Sum the lines, never the total.

 ``materials`` and ``expenses`` are the business rows. ``owner_draw`` is
 never copied into those two lists. A line whose category is not one of
 those goes on ``review`` so it is not dropped.
 """
    books = open_books_root(root)
    prefix = f"{int(year):04d}-{int(month):02d}"
    grouped: dict[str, list[dict]] = {
        "materials": [],
        "expenses": [],
        "owner_draw": [],
        "review": [],
    }
    for path in _receipt_json_files(books):
        rec = _read_record(path)
        if rec is None or not finance_visible(rec.get("date")) or not str(rec.get("date") or "").startswith(prefix):
            continue
        for line in rec.get("lines") or []:
            if not isinstance(line, dict):
                continue
            zone = str(line.get("zone") or "").strip().casefold()
            row = {
                "date": line.get("date") or rec.get("date") or "",
                "source": line.get("source") or SOURCE,
                "invoice": line.get("invoice") or rec.get("invoice") or "",
                "amount": line.get("amount") or "",
                "tax": line.get("tax") or "0.00",
                "store": line.get("store") or rec.get("store") or "",
                "description": line.get("description") or "",
                "job_key": line.get("job_key") or "",
                "work": line.get("work") or "",
                "overhead_bucket": rec.get("overhead_bucket") or "",
                "tag": rec.get("tag") or "",
                "zone": zone,
                "category": zone,
                "close_zone": line.get("close_zone") or "",
                "expense": bool(line.get("expense")),
                "draft": True,
                "receipt_id": rec.get("id") or "",
                "image": rec.get("image") or "",
                "path": str(path),
                "use": line.get("use") or "",
            }
            if zone == "review" or str(line.get("reason") or "").strip():
                row["reason"] = str(line.get("reason") or "").strip() or "Unknown category"
                grouped["review"].append(row)
                continue
            if zone == "owner_draw":
                row["expense"] = False
                row["close_zone"] = ""
                grouped["owner_draw"].append(row)
            elif zone == "materials":
                grouped["materials"].append(row)
            elif zone in {"other", "expense"}:
                row["zone"] = "other"
                row["category"] = "other"
                row["close_zone"] = "other"
                grouped["expenses"].append(row)
            else:
                row["reason"] = "Unknown category"
                grouped["review"].append(row)
    return grouped


def list_job_choices(root: Path | None = None) -> list[dict]:
    """Existing job folders for the picker. Does not create folders."""
    try:
        books = open_books_root(root)
    except ReceiptError:
        return []
    choices: list[dict] = []
    if not books.is_dir():
        return []
    for year_dir in sorted(books.iterdir()):
        if not year_dir.is_dir() or not re.fullmatch(r"\d{4}", year_dir.name):
            continue
        jobs = year_dir / "jobs"
        if not jobs.is_dir():
            continue
        for house in sorted(jobs.iterdir()):
            if not house.is_dir() or house.name.startswith("."):
                continue
            if not job_books._job_key_ok(house.name):
                continue
            choices.append(
                {
                    "label": house.name,
                    "job_key": house.name,
                    "work": "",
                    "year": year_dir.name,
                }
            )
            try:
                children = list(house.iterdir())
            except OSError:
                continue
            for child in sorted(children):
                if not child.is_dir() or child.name.startswith("."):
                    continue
                if child.name in job_books.JOB_FORBIDDEN_DRAWERS or child.name in {
                    "estimates",
                    "invoices",
                    "receipts",
                }:
                    continue
                slug = job_books._normalize_work_slug(child.name)
                if not slug:
                    continue
                choices.append(
                    {
                        "label": f"{house.name} · {slug}",
                        "job_key": house.name,
                        "work": slug,
                        "year": year_dir.name,
                    }
                )
    return choices


def suggest_job_match(text: str, jobs: list | None = None) -> dict:
    """A job the receipt might belong to. Does not save and does not pick it.

 The first hit in ``jobs`` wins. A name of 4 or more letters, or a street
 of 6 or more, has to appear in the receipt text. When nothing matches,
 the first job is offered as a recent job. The caller decides the order.
 """
    rows = [row for row in (jobs or []) if isinstance(row, dict)]
    blob = " ".join(str(text or "").split()).casefold()
    if blob:
        for row in rows:
            name = " ".join(str(row.get("customer_name") or row.get("name") or "").split())
            if len(name) >= 4 and name.casefold() in blob:
                return {
                    "kind": "mention",
                    "job": row,
                    "why": f"The receipt mentions {name}.",
                }
            address = " ".join(
                str(row.get("address") or row.get("customer_address") or "").split()
            )
            street = address.split(",")[0].strip()
            if len(street) >= 6 and street.casefold() in blob:
                return {
                    "kind": "mention",
                    "job": row,
                    "why": f"The receipt mentions {street}.",
                }
    for row in rows:
        label = str(row.get("label") or row.get("job_key") or "").strip()
        if not label:
            continue
        return {
            "kind": "recent",
            "job": row,
            "why": "This is a recent job. Nothing is saved until you save the receipt.",
        }
    return {}


def reader_available() -> bool:
    """True when local tesseract or both optional reader settings are present."""
    url = os.environ.get("TRT_OCR_API_URL", "").strip()
    key = os.environ.get("TRT_OCR_API_KEY", "").strip()
    if url and key:
        return True
    return shutil.which("tesseract") is not None


def _ocr_text(data: bytes, suffix: str) -> str:
    url = os.environ.get("TRT_OCR_API_URL", "").strip()
    key = os.environ.get("TRT_OCR_API_KEY", "").strip()
    if url and key:
        return _ocr_via_api(data, url, key)
    return _ocr_via_tesseract(data, suffix)


def _ocr_via_tesseract(data: bytes, suffix: str) -> str:
    if not shutil.which("tesseract"):
        return ""
    try:
        with tempfile.TemporaryDirectory() as tmp:
            img = Path(tmp) / f"receipt{suffix}"
            img.write_bytes(data)
            proc = subprocess.run(
                ["tesseract", str(img), "stdout", "--psm", "6"],
                capture_output=True,
                timeout=20,
                check=False,
            )
    except (OSError, subprocess.TimeoutExpired):
        raise ReceiptError("The receipt reader did not finish. Type the numbers.") from None
    if proc.returncode != 0 and not proc.stdout:
        raise ReceiptError("The receipt reader could not read that photo. Type the numbers.")
    return proc.stdout.decode("utf-8", errors="replace")


def _ocr_via_api(data: bytes, url: str, key: str) -> str:
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").casefold()
    if parsed.scheme == "http" and host not in {"127.0.0.1", "localhost"}:
        raise ReceiptError("The optional receipt reader must be on this computer or use https.")
    if parsed.scheme != "https" and not (parsed.scheme == "http" and host in {"127.0.0.1", "localhost"}):
        raise ReceiptError("The optional receipt reader must be on this computer or use https.")
    body = json.dumps({"image_base64": base64.b64encode(data).decode("ascii")}).encode("ascii")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + key,
        },
        method="POST",
    )
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=20) as resp:
            raw = resp.read(1_000_001)
    except (urllib.error.URLError, TimeoutError, OSError):
        raise ReceiptError("The optional receipt reader did not answer. Type the numbers.") from None
    try:
        payload = json.loads(raw.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        return ""
    if not isinstance(payload, dict):
        return ""
    return str(payload.get("text") or "")


def _store_from_lines(lines: list[str]) -> str:
    for line in lines:
        text = " ".join(line.split())
        if not text:
            continue
        if re.fullmatch(r"[\d\s().+\-]+", text):
            continue
        if _TOTAL_LINE.search(text) or _TAX_LINE.search(text) or _SKIP_TOTAL.search(text):
            continue
        if re.search(r"(?i)\b(visa|mastercard|amex|discover|debit|change)\b", text):
            continue
        if re.search(r"\d", text) and re.search(
            r"(?i)\b(st|street|ave|avenue|rd|road|blvd|pike|suite|ste|dr|drive)\b", text
        ):
            continue
        stripped = _DATE_LINE.sub(" ", text)
        if len(re.findall(r"[A-Za-z]", stripped)) < 2:
            continue
        return text[:_MAX_STORE]
    return ""


def _date_from_text(text: str) -> str:
    found = ""
    for match in _DATE_LINE.finditer(text or ""):
        iso = _date_match(match)
        if iso:
            found = iso
    return found


def _date_match(match: re.Match) -> str:
    if match.group("y"):
        return _iso(int(match.group("y")), int(match.group("m")), int(match.group("d")))
    if match.group("mon"):
        month = _MONTHS[match.group("mon")[:3].casefold()]
        return _iso(int(match.group("my")), month, int(match.group("md")))
    n1 = int(match.group("n1"))
    n2 = int(match.group("n2"))
    year = int(match.group("n3"))
    if year < 100:
        year += 2000 if year < 70 else 1900
    # US receipts are month/day.
    return _iso(year, n1, n2)


def _iso(year: int, month: int, day: int) -> str:
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return ""


def _labeled_money(lines: list[str], label: re.Pattern, skip: re.Pattern) -> str:
    found = ""
    for line in lines:
        if skip.search(line):
            continue
        if not label.search(line):
            continue
        match = None
        for match in _MONEY.finditer(line):
            pass
        if match is None:
            continue
        amount = money(match.group(0))
        if amount is None:
            continue
        found = f"{amount:.2f}"
    return found


def _require_date(value: str) -> str:
    text = str(value or "").strip()
    try:
        day = datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError as exc:
        raise ReceiptError("Date has to be a real date.") from exc
    if day.year < 2000 or day.year > 2100:
        raise ReceiptError("Date has to be a real date.")
    return day.isoformat()


def _clean_store(store: str) -> str:
    text = " ".join(str(store or "").split())
    if not text:
        raise ReceiptError("Enter the store.")
    if len(text) > _MAX_STORE:
        raise ReceiptError("The store name is too long.")
    return text


def _clean_invoice(invoice: str) -> str:
    text = " ".join(str(invoice or "").split())
    if len(text) > _MAX_INVOICE:
        raise ReceiptError("The receipt number is too long.")
    if text and re.search(r"[^\w\-]", text):
        raise ReceiptError("The receipt number can use letters, numbers, and dashes.")
    return text


def _tag(tag: str) -> str:
    text = str(tag or "").strip().casefold().replace("_", " ")
    if text in {"job", "customer", "house"}:
        return "job"
    if text in {"overhead", "expense", "business"}:
        return "overhead"
    if text in {"personal", "owner draw", "owner-draw"}:
        return "personal"
    raise ReceiptError("Tag the receipt to a job, overhead, or personal.")


def _default_bucket(tag: str) -> str:
    if tag == "job":
        return "materials"
    if tag == "overhead":
        return "other"
    return "owner_draw"


def _line_job(raw: dict, bucket: str, job_key: str, work: str) -> tuple[str, str]:
    """Job for one materials line. Personal and expense lines are not a job cost."""
    if bucket != "materials":
        return "", ""
    typed = str(raw.get("job_key") or "").strip()
    typed_work = str(raw.get("work") or "").strip()
    if typed:
        try:
            key = job_books._require_job_key(typed)
        except job_books.JobBooksError as exc:
            raise ReceiptError("A line job key looks like Sample_100-Example-St.") from exc
        return key, job_books._normalize_work_slug(typed_work)
    if not job_key:
        return "", ""
    slug = typed_work or work
    return job_key, job_books._normalize_work_slug(slug)


# A fuel seller is a store whose name starts with one of these, or says
# "gas station". "Marathon Plumbing Supply" does not qualify.
_FUEL_BRANDS = (
    "circle k",
    "quiktrip",
    "racetrac",
    "speedway",
    "sheetz",
    "sunoco",
    "exxon",
    "mobil",
    "shell",
    "chevron",
    "citgo",
    "gulf",
    "valero",
    "marathon",
    "getgo",
    "lukoil",
    "amoco",
    "texaco",
    "wawa",
    "pilot",
    "bp",
    "getty",
    "cumberland farms",
    "royal farms",
    "turkey hill",
)
# Ask, but do not pre-pick, when a line looks like a vehicle cost.
_ASK = re.compile(
    r"\b(?:gas|fuels?|gasoline|diesel|unleaded|unlead|fill[\s-]?up|"
    r"oil change|motor oil|antifreeze|coolant|washer fluid|transmission fluid|"
    r"upkeep|wipers?|tires?|brakes?|repairs?)\b",
    re.I,
)
# Diesel is not a pre-pick. Both trucks are Rams. The Main truck is the
# main truck (standard mileage). The Second truck is the dump-run truck.
_FUEL_SIGNAL = re.compile(
    r"\b(?:gas|fuels?|gasoline|unleaded|unlead|fill[\s-]?up)\b",
    re.I,
)
_DIESEL_LINE = re.compile(r"\b(?:diesel|dsl|ulsd)\b", re.I)
# A bare whole-gallon line can pre-pick. A decimal (8.4 gal) only asks.
_QTY_ONLY = re.compile(r"\d+\s*gal(?:lons)?\.?", re.I)
# "8.4 gal" or "Gallons: 12.5". Whole gallons (1 gal, 5 gal) are product sizes.
_DECIMAL_GALLONS = re.compile(
    r"(?:\d+\.\d+\s*gal(?:lons)?\b|\bgal(?:lons)?\s*:?\s*\d+\.\d+)",
    re.I,
)
# Gallon label, not "16g" nails or "15 g" glue.
_GALLON_AMOUNT = re.compile(r"\d+(?:\.\d+)?\s*gal(?:lons)?\b", re.I)
# "10.5G" on a pump slip. An integer "16g" or "15 g" is gauge or grams.
_DECIMAL_G = re.compile(r"\d+\.\d+\s*g\b", re.I)
_GRADE_OR_PUMP = re.compile(
    r"\b(?:regular|reg|pre|premium|unld|unl|unlead|plus|midgrade|mid|dsl|diesel|"
    r"ultimate|super|pump)\b|(?<![\d.])(?:93|89|87)\b",
    re.I,
)
# Pump-slip tokens. Integer "16g" is nail gauge, not a gallon amount.
_PUMP_ONLY = re.compile(
    r"\bunld\b|\bunl\b|\bdsl\b|\bgal(?:lons)?\b\s*@",
    re.I,
)
_SELF_SVC = re.compile(r"\bself[\s-]+svc\b", re.I)
# "Pump 4" and "PUMP# 04".
_HARD_PUMP = re.compile(r"\bpump\s*#?\s*\d", re.I)
# Pump volume is printed with three decimals (10.512). A price can match too.
_THREE_DECIMALS = re.compile(r"\d+\.\d{3}\b")
_ETHANOL_BLEND = re.compile(r"\be(?:10|15|85)\b", re.I)
_UNL_OCTANE = re.compile(r"\bunl\s*\d{2}\b", re.I)
_GL_AMOUNT = re.compile(r"\d+(?:\.\d+)?\s*gls?\b", re.I)
_SUPPLY_NAME = re.compile(
    r"\b(?:home depot|lowes|sherwin williams|ferguson|menards|true value)\b",
    re.I,
)
# "Lumber St" and "Plumbing Center Rd" are streets, not supply houses.
_SUPPLY_WORD = re.compile(
    r"\b(?:supply|lumber|plumbing|electric(?:al)?)\b"
    r"(?!\s+(?:center\s+)?(?:st|rd|ave|blvd|ln|dr|way|pike|hwy)\b)",
    re.I,
)
_FUEL_TOKEN = re.compile(
    r"(?:gas|gasoline|diesel|unleaded|unlead|fuel|fuels|"
    r"regular|plus|premium|midgrade|"
    r"gal|gals|gallon|gallons|"
    r"fill|up|fill-up|fillup|pump|"
    r"for|the|a|an|of|and|my|truck|"
    r"\d+(?:\.\d+)?)",
    re.I,
)
_INSURANCE = re.compile(r"\binsurance\b", re.I)
_VEHICLE_WORD = re.compile(r"\b(?:auto|truck|vehicle|car)\b", re.I)
_LINE_WHERES = ("Job materials", "Business expense", "Personal")
_PICK_ONE = "Pick one"
_NOT_A_VEHICLE = "Not a vehicle"
_REVIEW_VEHICLE = "Pick a vehicle, or mark this line not a vehicle."


def _truck_labels() -> tuple[str, ...]:
    """Trucks come from the mileage list. Equipment stays a receipt-only choice."""
    labels: list[str] = []
    try:
        import mileage_log

        for row in mileage_log.list_vehicles(include_retired=False):
            name = str(row.get("name") or "").strip()
            if name and name not in labels:
                labels.append(name)
    except Exception:
        labels = ["Main truck", "Second truck"]
    if not labels:
        labels = ["Main truck", "Second truck"]
    if "Equipment" not in labels:
        labels.append("Equipment")
    return tuple(labels)


def _vehicle_key(value: object) -> str:
    """Compare truck names with hyphens, underscores, and extra spaces the same way."""
    text = str(value or "").strip().casefold().replace("_", " ").replace("-", " ")
    return " ".join(text.split())


def _store_name(store: str) -> str:
    text = " ".join(str(store or "").casefold().replace("&", " ").split())
    if text.startswith("the "):
        text = text[4:]
    return text


def _fuel_seller(store: str) -> bool:
    """The store name starts with a fuel brand, or it says gas station.

 A brand later in the name does not count. Extra business words after
 the brand do not count either, so a lumber yard or a supply house is
 not a fuel seller.
 """
    text = _store_name(store)
    if not text:
        return False
    if re.search(r"\bgas station\b", text):
        return True
    for brand in sorted(_FUEL_BRANDS, key=len, reverse=True):
        if text == brand:
            return True
        prefix = brand + " "
        if not text.startswith(prefix):
            continue
        rest = text[len(prefix):].strip()
        if re.fullmatch(r"#?\d+", rest):
            return True
    return False


def _fuel_purchase(description: str) -> bool:
    """A tank of fuel, not a product that merely mentions gallons or fuel.

 A bare quantity counts. A line of fuel words counts. "2 gal of water"
 and "fuel stabilizer" do not.
 """
    line = " ".join(str(description or "").split())
    if not line:
        return False
    if _QTY_ONLY.fullmatch(line):
        return True
    if not _FUEL_SIGNAL.search(line):
        return False
    tokens = re.findall(r"[A-Za-z0-9]+(?:[.\-][A-Za-z0-9]+)?", line)
    return bool(tokens) and all(_FUEL_TOKEN.fullmatch(tok) for tok in tokens)


def _diesel_line(description: str) -> bool:
    """Diesel, DSL, or ULSD. Always a question. The Ram may burn diesel."""
    return bool(_DIESEL_LINE.search(str(description or "")))


def _clear_fuel(description: str, store: str = "") -> bool:
    """Pre-pick the main truck only for a fuel purchase at a fuel seller.

 A diesel line never pre-picks. Ed picks the truck.
 """
    if _diesel_line(description):
        return False
    return _fuel_seller(store) and _fuel_purchase(description)


def _decimal_gallons(description: str) -> bool:
    """A pump amount with a decimal: 8.4 gal or Gallons: 12.5. Does not pre-pick."""
    return bool(_DECIMAL_GALLONS.search(str(description or "")))


def _place_name(store: str) -> str:
    text = _store_name(store).replace("-", " ")
    for mark in ("'", "’", "‘", "`"):
        text = text.replace(mark, "")
    return " ".join(text.split())


def _gas_station_name(store: str) -> bool:
    """A fuel brand or 7-Eleven at the start, or a station word anywhere.

 This beats the supply-store list. "Wawa 100 Example St" is a station.
 """
    text = _place_name(store)
    if not text:
        return False
    if text == "7 eleven" or text.startswith("7 eleven "):
        return True
    if re.search(r"\b(?:gas|fuel|truck\s+stop)\b", text):
        return True
    if re.search(r"\btravel\s+(?:center|stop|plaza)\b", text):
        return True
    for brand in sorted(_FUEL_BRANDS, key=len, reverse=True):
        if text == brand or text.startswith(brand + " "):
            return True
    return False


def _supply_store(store: str) -> bool:
    """A building-supply seller. A gas-station name is not one.

 Home Depot, Lowe's, Sherwin-Williams, Ferguson, Menards, and True
 Value count. Ace counts only as the whole first word, and not when
 a gas word follows. Supply, lumber, plumbing, and electric count
 unless a street word follows.
 """
    text = _place_name(store)
    if not text or _gas_station_name(store):
        return False
    words = text.split()
    if words[0] == "ace" and not re.search(r"\bgas\b", text):
        return True
    return bool(_SUPPLY_NAME.search(text) or _SUPPLY_WORD.search(text))


def _fuelish(description: str) -> bool:
    """A grade, a pump number, a gallon amount, or a pump-slip token.

 Integer "16g" and "15 g" are nail gauge and grams, so they do not count.
 A three-decimal volume, ULSD, E10/E15/E85, UNL plus two digits, and GL
 after a number are pump slips. They ask. They do not pre-pick.
 """
    line = str(description or "")
    if _decimal_gallons(line) or _PUMP_ONLY.search(line) or _SELF_SVC.search(line):
        return True
    if _THREE_DECIMALS.search(line) or _ETHANOL_BLEND.search(line):
        return True
    if _UNL_OCTANE.search(line) or _GL_AMOUNT.search(line):
        return True
    if _GRADE_OR_PUMP.search(line) or _HARD_PUMP.search(line):
        return True
    return bool(_GALLON_AMOUNT.search(line) or _DECIMAL_G.search(line))


# A named product at a station is not a pump slip. Fuel grades are not in this list.
_NONFUEL_PRODUCT = re.compile(
    r"\b(?:water|coffee|soda|pop|cola|ice|snacks?|candy|chips?|hot\s*dogs?|"
    r"sandwich(?:es)?|food|drinks?|beer|milk|juice|donuts?|doughnuts?|pizza|"
    r"cigarettes?|tobacco|lottery|magazines?|newspapers?|"
    r"buckets?|paint|nails?|screws?|glue|tape)\b",
    re.I,
)


def _clear_nonfuel(description: str) -> bool:
    """The line names a product that is not fuel."""
    return bool(_NONFUEL_PRODUCT.search(str(description or "")))


def _station_question(description: str, store: str = "") -> bool:
    """At a gas-station name, ask unless the line names a non-fuel product."""
    if not _gas_station_name(store):
        return False
    line = " ".join(str(description or "").split())
    if not line or _clear_nonfuel(line):
        return False
    return True


def _pump_question(description: str, store: str = "") -> bool:
    """Ask, and do not pre-pick.

 A fuel-ish line asks at every store. A building-supply store asks
 only for a decimal gallon amount.
 """
    if _supply_store(store):
        return _decimal_gallons(description)
    return _fuelish(description)


def _main_truck_name() -> str:
    """The name on the mileage list, so a renamed truck still comes up for fuel."""
    try:
        import mileage_log

        for row in mileage_log.list_vehicles(include_retired=False):
            if row.get("main"):
                name = str(row.get("name") or "").strip()
                if name:
                    return name
    except Exception:
        pass
    return "Main truck"


def normalize_use(value: object) -> str:
    """main, ram, actual, equipment, or not. Blank stays blank.

 A standard-mileage truck from the mileage list is main (not deductible).
 An actual-cost truck keeps the line's own bucket.
 """
    text = _vehicle_key(value)
    if not text:
        return ""
    if text in {"pick one", "pick"}:
        return ""
    if text in {"not", "not a vehicle", "no vehicle", "none"}:
        return "not"
    if text in {"equipment", "equip"}:
        return "equipment"
    try:
        import mileage_log

        for row in mileage_log.list_vehicles():
            name = _vehicle_key(row.get("name"))
            vid = _vehicle_key(row.get("id"))
            if text not in {name, vid}:
                continue
            if str(row.get("method") or "") == "actual":
                if "ram" in name or "ram" in vid:
                    return "ram"
                return "actual"
            return "main"
    except Exception:
        pass
    if text in {"main", "main truck", "2019 ram", "standard", "standard mileage"}:
        return "main"
    if text in {
        "ram",
        "ram dump",
        "ram dump truck",
        "1999 ram",
        "dump truck",
        "dump",
        "actual",
        "actual cost",
    }:
        return "ram"
    return ""


def _vehicle_words(text: str) -> bool:
    return _VEHICLE_WORD.search(text) is not None


def vehicle_operating(description: str, use: str = "", store: str = "") -> bool:
    """A fuel purchase at a fuel seller, or a vehicle line Ed has already chosen.

 The main truck is the default only for that fuel purchase. Antifreeze,
 motor oil, a gas fitting, and a fill-up with no store stay a question
 until Ed picks. A fuel-ish line asks at every store except a
 building-supply seller, where only a decimal gallon amount asks.
 """
    kind = normalize_use(use)
    if kind == "not":
        return False
    if _clear_fuel(description, store):
        return True
    line = str(description or "")
    picked = kind in {"main", "ram", "equipment", "actual"}
    if picked and (_ASK.search(line) or _diesel_line(line) or _pump_question(line, store)):
        return True
    if not _INSURANCE.search(line):
        return False
    if kind == "main":
        return True
    return _vehicle_words(line)


def needs_vehicle(description: str, store: str = "") -> bool:
    """Ask which vehicle. Only a fuel purchase at a fuel seller is pre-picked.

 A fuel-ish line asks at every store. A building-supply store asks
 only for a decimal gallon amount, so paint, nails, and glue do not.
 A diesel line always asks, and a gas-station name is not a supply store.
 """
    line = str(description or "")
    if _diesel_line(line):
        return True
    if _station_question(line, store):
        return True
    if _clear_fuel(description, store) or _ASK.search(line):
        return True
    if _INSURANCE.search(line) and _vehicle_words(line):
        return True
    return _pump_question(line, store)


def vehicle_choices(description: str, store: str = "") -> tuple[str, ...]:
    """Every vehicle question starts with an empty Pick one, then Not a vehicle."""
    if not needs_vehicle(description, store=store):
        return ()
    return (_PICK_ONE, _NOT_A_VEHICLE) + _truck_labels()


def default_vehicle_label(description: str, store: str = "") -> str:
    """Main truck only for a fuel purchase at a fuel seller. Else Pick one."""
    if _clear_fuel(description, store):
        return _main_truck_name()
    if needs_vehicle(description, store=store):
        return _PICK_ONE
    return ""


def vehicle_choice_blank(description: str, use: str = "", store: str = "") -> bool:
    """Save waits until Ed picks. A blank clear-fuel line may use its default."""
    if not needs_vehicle(description, store=store):
        return False
    if normalize_use(use):
        return False
    if _vehicle_key(use) in {"pick one", "pick"}:
        return True
    return normalize_use(default_vehicle_label(description, store=store)) == ""


def line_where_choices(description: str, use: str = "", store: str = "") -> tuple[str, ...]:
    """A chosen main-truck operating cost cannot be job materials or a business expense."""
    kind = normalize_use(use)
    if kind == "main" and vehicle_operating(description, kind, store=store):
        return ("Personal",)
    return _LINE_WHERES


def _bucket(value: str, tag: str) -> str:
    text = str(value or "").strip().casefold().replace("_", " ")
    if text in {"", "this job", "job", "job materials", "materials"}:
        return _default_bucket(tag) if text == "" else "materials"
    if text in {"overhead", "business", "business expense", "expense", "other"}:
        return "other"
    if text in {"personal", "owner draw", "owner-draw", "owner_draw"}:
        return "owner_draw"
    raise ReceiptError("Each line is job materials, a business expense, or personal.")


def _overhead_name(name: str) -> str:
    text = str(name or "").strip().casefold()
    if not text:
        return "cash"
    if text not in _OVERHEAD_BUCKETS:
        raise ReceiptError("Pick an overhead folder, or leave it on cash.")
    return text


def _folder(
    root: Path,
    *,
    tag: str,
    job_key: str,
    work: str,
    year: str,
    overhead_bucket: str,
) -> Path:
    base = root / year
    if tag == "personal":
        folder = base / "overhead" / OWNER_DRAW_BUCKET / RECEIPTS_DIRNAME
    elif tag == "overhead":
        folder = base / "overhead" / overhead_bucket / RECEIPTS_DIRNAME
    else:
        folder = base / "jobs" / job_key
        if work:
            folder = folder / work
        folder = folder / RECEIPTS_DIRNAME
    return _guard(root, folder)


def _guard(root: Path, path: Path) -> Path:
    root_r = root.resolve()
    dest = path.resolve()
    try:
        dest.relative_to(root_r)
    except ValueError as exc:
        raise ReceiptError("That folder is outside the books folder.") from exc
    if job_books.is_gnucash_path(dest):
        raise ReceiptError("Receipts are not written into GnuCash.")
    if dest.suffix.casefold() == ".gnucash":
        raise ReceiptError("Receipts are not written into GnuCash.")
    job_books.guard_real_jobs_write(path)
    return path


_scan_depth = 0
_scan_cache: dict = {}


class remember_receipt_scans:
    def __enter__(self):
        global _scan_depth
        _scan_depth += 1
        return self

    def __exit__(self, *args):
        global _scan_depth
        _scan_depth -= 1
        if _scan_depth <= 0:
            _scan_depth = 0
            _scan_cache.clear()
        return False


def _file_stamp(paths: list[Path]) -> tuple:
    bits = []
    for path in paths:
        try:
            stat = path.stat()
            bits.append((str(path), int(stat.st_mtime_ns), int(stat.st_size)))
        except OSError:
            bits.append((str(path), 0, 0))
    return tuple(bits)


def _scan_receipt_tree(root: Path) -> tuple[list[Path], list[Path]]:
    found: list[Path] = []
    watched: list[Path] = []
    if not root.is_dir():
        return found, watched
    watched.append(root)
    for year_dir in root.iterdir():
        if not year_dir.is_dir() or not re.fullmatch(r"\d{4}", year_dir.name):
            continue
        watched.append(year_dir)
        for top in ("jobs", "overhead"):
            base = year_dir / top
            if not base.is_dir():
                continue
            watched.append(base)
            for path in base.rglob("*.json"):
                if path.parent.name != RECEIPTS_DIRNAME:
                    continue
                if job_books.is_gnucash_path(path):
                    continue
                try:
                    path.resolve().relative_to(root.resolve())
                except (OSError, ValueError):
                    continue
                watched.append(path.parent)
                found.append(path)
    return found, watched


def _receipt_json_files(root: Path) -> list[Path]:
    try:
        key = str(Path(root).resolve())
    except OSError:
        key = str(root)
    if _scan_depth and key in _scan_cache:
        files, watched, stamp = _scan_cache[key]
        if _file_stamp(list(files) + list(watched)) == stamp:
            return list(files)
    files, watched = _scan_receipt_tree(root)
    if _scan_depth:
        _scan_cache[key] = (list(files), list(watched), _file_stamp(list(files) + list(watched)))
    return list(files)


_RECEIPT_PARSE_CACHE: dict = {}


def _read_record(path: Path, *, include_posted: bool = False) -> Optional[dict]:
    key = None
    try:
        stat = path.stat()
        key = (str(path.resolve()), int(stat.st_mtime_ns), int(stat.st_size), bool(include_posted))
    except OSError:
        key = None
    if key is not None and key in _RECEIPT_PARSE_CACHE:
        cached = _RECEIPT_PARSE_CACHE[key]
        return None if cached is None else dict(cached)
    parsed = _read_record_fresh(path, include_posted=include_posted)
    if key is not None:
        _RECEIPT_PARSE_CACHE[key] = None if parsed is None else dict(parsed)
    return parsed


def _read_record_fresh(path: Path, *, include_posted: bool = False) -> Optional[dict]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict):
        return None
    if raw.get("schema") != SCHEMA or raw.get("kind") != "receipt":
        return None
    if not include_posted and (raw.get("gnucash") is True or raw.get("posted") is True):
        return None
    return raw


def _find(root: Path, receipt_id: str) -> Optional[Path]:
    if _ID_RE.fullmatch(receipt_id or "") is None:
        return None
    hits = [path for path in _receipt_json_files(root) if path.stem == receipt_id]
    if len(hits) != 1:
        return None
    return hits[0]


def _existing_suffix(path: Path) -> str:
    rec = _read_record(path) or {}
    name = str(rec.get("image") or "")
    if not name:
        return ""
    suffix = Path(name).suffix.casefold()
    if suffix in {".jpg", ".jpeg", ".png", ".webp"}:
        return ".jpg" if suffix == ".jpeg" else suffix
    return ".jpg"


def _image_name_from_json(path: Path) -> str:
    rec = _read_record(path) or {}
    name = Path(str(rec.get("image") or "")).name
    if name and name == Path(name).name and ".." not in name:
        return name
    return ""


def _drop_lock(path: Path) -> None:
    """The shared writer leaves an empty lock file beside the receipt. Drop it."""
    lock = path.with_name(path.name + ".lock")
    try:
        if lock.is_file() and lock.stat().st_size == 0:
            lock.unlink()
    except OSError:
        pass


def _unlink_quiet(path: Path) -> None:
    try:
        if path.is_file():
            path.unlink()
    except OSError:
        pass


def _with_receipt_lock(root: Path, fn):
    """Hold one books-folder lock for a re-read and a write."""
    import fcntl

    system = _guard(root, root / "_SYSTEM")
    system.mkdir(parents=True, exist_ok=True)
    _guard(root, system)
    lock_path = _guard(root, system / ".receipts.lock")
    deadline = time.monotonic() + _LOCK_TIMEOUT_SEC
    with open(lock_path, "a+", encoding="utf-8") as lock_f:
        while True:
            try:
                fcntl.flock(lock_f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise ReceiptError(
                        "Receipts are locked by another save — try again in a moment."
                    )
                time.sleep(0.05)
        try:
            return fn()
        finally:
            fcntl.flock(lock_f.fileno(), fcntl.LOCK_UN)


def _draft_rows(root: Path) -> list[dict]:
    """Receipt drafts on disk right now. Called again under the lock."""
    rows: list[dict] = []
    for path in _receipt_json_files(root):
        rec = _read_record(path)
        if rec is None:
            continue
        row = dict(rec)
        row["path"] = str(path)
        rows.append(row)
    return rows


def _stamp_utc(value: object) -> Optional[datetime]:
    text = str(value or "").strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    if not text:
        return None
    try:
        got = datetime.fromisoformat(text)
    except ValueError:
        return None
    if got.tzinfo is None:
        got = got.replace(tzinfo=timezone.utc)
    return got.astimezone(timezone.utc)


def _is_double_tap(stamp: object, *, now: datetime | None = None) -> bool:
    then = _stamp_utc(stamp)
    if then is None:
        return False
    current = now or datetime.now(timezone.utc)
    age = (current - then).total_seconds()
    return 0 <= age <= DOUBLE_TAP_SECONDS


def _same_draft(
    row: dict,
    *,
    store: str,
    day: str,
    total: str,
    job_key: str,
    tag: str,
) -> bool:
    if str(row.get("date") or "") != day:
        return False
    if str(row.get("amount") or "") != total:
        return False
    if str(row.get("store") or "").casefold() != store.casefold():
        return False
    if str(row.get("tag") or "") != tag:
        return False
    if str(row.get("job_key") or "") != job_key:
        return False
    return True


def _csv_text(value: object) -> str:
    """A leading space keeps a formula character from running in a spreadsheet.

 The Home Depot reader strips that space when it imports the file.
 """
    text = str(value or "")
    if text[:1] in _FORMULA_START:
        return " " + text
    return text


def _csv_zone(zone: str) -> str:
    text = str(zone or "").strip().casefold()
    if text == "materials":
        return "materials"
    if text == "owner_draw":
        return "owner_draw"
    if text in {"other", "expense"}:
        return "other"
    if text == "review":
        return "review"
    return "review"


def _review_folder(root: Path) -> Path:
    """Month files live here. Photos stay in the job receipts folder."""
    return _guard(root, root / "_SYSTEM" / "receipt-review")


def monthly_csv_text(root: Path | None, year: int, month: int) -> str:
    """One row per draft line, in the Home Depot receipt column order."""
    grouped = month_draft_rows(root if root is not None else open_books_root(None), year, month)
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=list(_CSV_COLUMNS), lineterminator="\n")
    writer.writeheader()
    buckets = (
        ("materials", "materials"),
        ("expenses", "other"),
        ("owner_draw", "owner_draw"),
        ("review", "review"),
    )
    for name, zone in buckets:
        for line in grouped.get(name) or []:
            if not isinstance(line, dict):
                continue
            amount = str(line.get("amount") or "").strip()
            day = str(line.get("date") or "").strip()
            if not amount or not day:
                continue
            writer.writerow(
                {
                    "date": day,
                    "source": _csv_text(line.get("source") or SOURCE),
                    "invoice": _csv_text(line.get("invoice") or ""),
                    "amount": amount,
                    "store": _csv_text(line.get("store") or ""),
                    "description": _csv_text(line.get("description") or ""),
                    "job": _csv_text(line.get("job_key") or ""),
                    "zone": _csv_zone(zone if name != "review" else str(line.get("zone") or zone)),
                }
            )
    return out.getvalue()


def write_monthly_csv(root: Path | None, year: int, month: int) -> Path:
    """Write the month file for review. Not a Home Depot drop, and not a post."""
    books = open_books_root(root)
    name = f"{int(year):04d}-{int(month):02d}-cash-receipts.csv"
    if "hd" in name.casefold():
        raise ReceiptError("The month file is not a Home Depot export.")

    def commit() -> Path:
        text = monthly_csv_text(books, year, month)
        folder = _review_folder(books)
        folder.mkdir(parents=True, exist_ok=True)
        path = _guard(books, folder / name)
        if path.name != name or "hd" in path.name.casefold():
            raise ReceiptError("The month file is not a Home Depot export.")
        atomic_io.atomic_write_text(path, text, encoding="utf-8", locked=True)
        return path

    return _with_receipt_lock(books, commit)
