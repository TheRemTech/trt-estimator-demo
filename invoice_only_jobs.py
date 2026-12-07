"""Done jobs read from invoice files.

Off until TRT_INVOICE_ONLY_JOBS is yes, true, on, or 1. A blank value
leaves the Jobs list as it is.

Reads the invoice file and a temp copy of the GnuCash book. Does not
write the book, the job folder, or the invoice file. A folder that
also has an estimate stays one row: the invoice date and total, done.
A won, lost, or closed status already on that estimate stays. With
the flag off, that folder stays on today's path.

A file named with "invoice" counts as an invoice even when the sheet
or the PDF says ESTIMATE. The filename decides.

Payment match, all of these:
- The book line is an income credit. GnuCash stores that as a negative
 amount. The dollars received are the positive opposite. This is the
 same copy-and-read the profit roll-up uses (schedule_c._book_splits).
- Those dollars equal the invoice total, to the cent (money.money).
- The transaction description or the split memo contains the customer
 last name as its own word, or the job key as its own token. The word
 test is the same shape as job costing: a last name does not match
 inside Sample_100-Example-St, and a shorter key does not match a longer one.
 The last name is the name on the invoice when it is at least three
 letters, otherwise the word before the underscore in the job key.
 Generic words (kitchen, test, and the rest of that list) are not a
 last name.
- The payment date is at most 30 days before the invoice date and at
 most 120 days after it. A deposit a month early still matches. A
 payment four months later still matches. Older or later does not.
- The invoice date and the payment date are on or after the 2026
 finance start. A row with no date is not a match.
- Up to three income credits pay one invoice when they sum to the
 invoice total, to the cent. One credit is still used only once.
 A single credit that equals the total wins over a split. If two
 invoices fit the same credits, the closer dates are Paid. The other
 stays "Done, payment not found".

An expense line is not a payment. A different amount is not a payment.
A printed date inside the invoice beats the file's modified time.
A sheet and a PDF of the same invoice are one row. A second invoice
in a folder that already has an estimate is listed under Skipped
(extra invoice). Those files move to their own folders by hand.
A backup, bak, pre-, copy, or old file is skipped. A PDF whose text
never says invoice is skipped, unless the file name starts with
Invoice. A PDF and a sheet with the same base name are one invoice,
and the PDF's printed date and total are used when the sheet does
not have them, whatever the PDF text says. A file is "same invoice
as sheet" only when the row already keeps that PDF's date. A file
with no total is skipped when the folder already has an invoice total.
A sheet with no labelled total adds the numbers under a Total,
Amount, or Line Total column through the used rows. A Subtotal or
Total footer stops that add, and the footer row stays out of it.
A Total label on the row below the number is the grand total, and
that number is not added again. When the sheet amount is only this
column sum and a PDF of the same invoice has a printed total, the
PDF total is the amount.
The customer name is a labelled name, then a name in the file name,
then one customers.json match, then the folder word. The file-name
name stops at the last name. Up to four words before it stay.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import zlib
from datetime import date, datetime, time
from itertools import combinations
from pathlib import Path
from typing import Optional

from finance_start import finance_visible, finance_year
from money import money

PAID = "Paid"
NOT_FOUND = "Done, payment not found"
FILE_DATE = "File date"
AMOUNT_NOT_READ = "amount not read"
PAYMENT_DAYS_BEFORE = 30
PAYMENT_DAYS_AFTER = 120
MAX_PAYMENTS = 3
SKIP_DRAFT = "draft"
SKIP_SKETCH = "sketch"
SKIP_ARCHIVE = "archive"
SKIP_EXTRA = "extra invoice"
SKIP_BACKUP = "backup"
SKIP_BAK = "bak"
SKIP_PRE = "pre-"
SKIP_COPY = "copy"
SKIP_OLD = "old"
SKIP_NOT_INVOICE = "not an invoice"
SKIP_SAME = "same invoice as sheet"
SKIP_NO_TOTAL = "no total, folder already has an invoice"
_BAK_TOKEN = re.compile(r"(?<![A-Za-z0-9])bak(?![A-Za-z0-9])", re.I)
_PRE_TOKEN = re.compile(r"(?<![A-Za-z0-9])pre-", re.I)
_COPY_TOKEN = re.compile(r"(?<![A-Za-z0-9])copy(?![A-Za-z0-9])", re.I)
_OLD_TOKEN = re.compile(r"(?<![A-Za-z0-9])old(?![A-Za-z0-9])", re.I)
_INVOICE_WORD = re.compile(r"\binvoice\b", re.I)
_NAME_LABEL = re.compile(r"^(bill to|customer|client|name)\s*:?\s*(.*)$", re.I)
_ARCHIVE_DIRS = frozenset({"_backups", "backups", "old-files", "archive"})

# Same generic words job costing refuses as a house name.
_TAG_SKIP = frozenset({
    "basement",
    "kitchen",
    "bathroom",
    "paint",
    "estimate",
    "test",
    "job",
})
_TOTAL_LABELS = {
    "total",
    "grand total",
    "amount due",
    "invoice total",
    "estimate total",
    "labor total",
}
_MONTHS = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "Sample": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}
_ISO_DATE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_MDY_DATE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b")
_MONTH_DATE = re.compile(
    r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})\b"
)
_AMOUNT = re.compile(r"\$?\s*(\d{1,3}(?:,\d{3})*|\d+)\.(\d{2})\b")


def enabled() -> bool:
    """True only when the shop turns invoice-only jobs on."""
    import env_switch

    return env_switch.on("TRT_INVOICE_ONLY_JOBS")


def list_records(root: Path, *, now: Optional[datetime] = None) -> list[dict]:
    """Invoice rows under this books root. Empty when the flag is off.

 ``now`` is unused. The activity date is the invoice date.
 """
    del now
    records, _skipped = collect(root)
    return records


def skipped(root: Path) -> list[dict]:
    """Files and folders this scan skipped, with the rule name."""
    _records, found = collect(root)
    return found


def skipped_view(rows: list[dict]) -> dict:
    """One archive line, then each other file with its job folder."""
    archives = [row for row in rows if str(row.get("rule") or "") == SKIP_ARCHIVE]
    lines: list[str] = []
    if archives:
        names: list[str] = []
        for row in archives:
            name = str(row.get("name") or "").strip()
            if name and name not in names:
                names.append(name)
        noun = "folder" if len(archives) == 1 else "folders"
        lines.append(
            f"{len(archives)} archive {noun} skipped ({', '.join(names)})"
        )
    for row in rows:
        if str(row.get("rule") or "") == SKIP_ARCHIVE:
            continue
        job = str(row.get("job_key") or "").strip()
        name = str(row.get("name") or "File").strip() or "File"
        rule = str(row.get("rule") or "").strip()
        lines.append(" · ".join(bit for bit in (job, name, rule) if bit))
    return {"count": len(rows), "lines": lines}


_STATUS_STORE = {
    "All": "all",
    "Open": "open",
    "Won": "won",
    "Didn't get": "lost",
    "Closed": "closed",
}


def jobs_page_request(status: str, search: str, day: object = None) -> dict:
    """The Jobs list stays on the open month until search or a payment status.

 Paid and "Done, payment not found" list the whole year. A typed
 search does too, so a July invoice is found from the October page.
 """
    label = str(status or "All")
    payment = label if label in (PAID, NOT_FOUND) else ""
    store = "all" if payment else _STATUS_STORE.get(label, "all")
    text = " ".join(str(search or "").split())
    if payment or text:
        return {
            "span": "year",
            "status": store,
            "payment": payment,
            "use_day": False,
            "add_year_invoices": False,
        }
    use_day = day not in (None, "", 0, "0")
    return {
        "span": "day" if use_day else "month",
        "status": store,
        "payment": "",
        "use_day": use_day,
        "add_year_invoices": not use_day,
    }


def _job_row_key(row: dict) -> tuple:
    return (
        str(row.get("year") or ""),
        str(row.get("job_key") or ""),
        str(row.get("work") or ""),
        str(row.get("invoice_name") or ""),
        str(row.get("xlsx") or ""),
    )


def with_year_invoices(month_rows: list[dict], year_rows: list[dict]) -> list[dict]:
    """Month rows, plus invoice-only rows from the other months, by date."""
    seen = {_job_row_key(row) for row in month_rows}
    extra = [
        row for row in year_rows
        if row.get("invoice_only") and _job_row_key(row) not in seen
    ]
    rows = list(month_rows) + extra
    rows.sort(key=lambda row: row.get("last_activity") or datetime.min, reverse=True)
    return rows


def filter_payment(rows: list[dict], payment: str) -> list[dict]:
    """Keep rows whose payment line is Paid or Done, payment not found."""
    want = str(payment or "")
    return [row for row in rows if str(row.get("payment_status") or "") == want]


def job_day_heading(row: dict) -> str:
    """Section title from the row's own date, not the month pager."""
    when = row.get("last_activity")
    if isinstance(when, datetime):
        return f"{when.year:04d}-{when.month:02d}-{when.day:02d}"
    return "Unknown day"


_collect_cache: dict = {}


def _path_stamp(paths) -> tuple:
    bits = []
    for path in paths:
        try:
            stat = Path(path).stat()
            bits.append((str(path), int(stat.st_mtime_ns), int(stat.st_size)))
        except OSError:
            bits.append((str(path), 0, 0))
    return tuple(bits)


def collect(root: Path) -> tuple[list[dict], list[dict]]:
    """Invoice rows and the skip list. Empty when the flag is off."""
    if not enabled():
        return [], []
    base = Path(root)
    if not base.is_dir():
        return [], []
    try:
        key = str(base.resolve())
    except OSError:
        key = str(base)
    import saved_estimates as _saved

    hit = _collect_cache.get(key) if _saved._jobs_depth else None
    if hit is not None:
        watched, stamp, records, skipped_rows = hit
        if _path_stamp(watched) == stamp:
            return [dict(row) for row in records], [dict(row) for row in skipped_rows]
    watched: list = []
    records, skipped_rows = _scan(base, watched)
    years: set[int] = set()
    for rec in records:
        years.update(_book_years(str(rec.get("year") or ""), _as_day(rec.get("invoice_date"))))
    apply_payments(records, _load_splits(base, years))
    if records:
        import contract_leftover

        holds = contract_leftover.load(records, root=base)
        for rec in records:
            if rec.get("payment_status") == NOT_FOUND and holds.for_job(rec).blocks_not_found:
                rec["payment_status"] = ""
    if _saved._jobs_depth:
        _collect_cache[key] = (list(watched), _path_stamp(watched), records, skipped_rows)
    return [dict(row) for row in records], [dict(row) for row in skipped_rows]


def apply_payments(records: list[dict], splits: list | None) -> list[dict]:
    """Mark each record Paid, not found, or amount not read. Does not write.

 One income credit is used once. Up to three credits can sum to one
 invoice. A single credit that equals the total wins over a split.
 The closer invoice date wins a tie. Nothing here opens a file.
 """
    payments = payment_rows(splits or [])
    combos: list[tuple] = []
    for job_i, rec in enumerate(records):
        total = money(rec.get("total"))
        day = _as_day(rec.get("invoice_date"))
        if rec.get("amount_not_read") or total is None or total <= 0:
            rec["payment_status"] = AMOUNT_NOT_READ
            rec["total"] = None
            continue
        rec["payment_status"] = NOT_FOUND
        if day is None or not finance_visible(day.isoformat()):
            continue
        names = _match_names(rec)
        key = " ".join(str(rec.get("job_key") or "").split())
        fits: list[dict] = []
        for pay in payments:
            pay_day = _as_day(pay["date"])
            if pay_day is None or not finance_visible(pay_day.isoformat()):
                continue
            delta = (pay_day - day).days
            if delta < -PAYMENT_DAYS_BEFORE or delta > PAYMENT_DAYS_AFTER:
                continue
            if not _names_in_text(pay["text"], key, names):
                continue
            fits.append(pay)
        width = min(MAX_PAYMENTS, len(fits))
        for size in range(1, width + 1):
            for group in combinations(fits, size):
                got = None
                for pay in group:
                    part = money(pay["amount"])
                    got = part if got is None else got + part
                if money(got) != total:
                    continue
                distance = 0
                indexes: list[int] = []
                for pay in group:
                    pay_day = _as_day(pay["date"])
                    distance += abs((pay_day - day).days) if pay_day else 0
                    indexes.append(int(pay["index"]))
                combos.append((size, distance, job_i, tuple(indexes)))
    used_jobs: set[int] = set()
    used_pays: set[int] = set()
    for _size, _distance, job_i, indexes in sorted(combos):
        if job_i in used_jobs or any(pay_i in used_pays for pay_i in indexes):
            continue
        used_jobs.add(job_i)
        used_pays.update(indexes)
        records[job_i]["payment_status"] = PAID
    return records


def payment_rows(splits: list) -> list[dict]:
    """Income credits from book splits. Amounts are positive dollars received."""
    found: list[dict] = []
    for index, row in enumerate(splits or []):
        if not isinstance(row, dict):
            continue
        if str(row.get("account_type") or "").strip().upper() != "INCOME":
            continue
        if not finance_visible(row.get("date")):
            continue
        amount = money(row.get("amount"))
        if amount is None or amount >= 0:
            continue
        text = " ".join(
            str(row.get(key) or "")
            for key in ("description", "memo")
        )
        found.append({
            "index": index,
            "amount": -amount,
            "date": str(row.get("date") or "")[:10],
            "text": text,
        })
    return found


def _scan(root: Path, watched: list | None = None) -> tuple[list[dict], list[dict]]:
    from job_books import SPECIAL_KEYS, _NOT_INNER

    import contract_leftover
    import invoice_book

    try:
        desk_rows = [
            row
            for row in (invoice_book.read_book(root=root).get("rows") or [])
            if isinstance(row, dict)
        ]
    except Exception:
        desk_rows = []
    found: list[dict] = []
    skipped: list[dict] = []
    if watched is not None:
        watched.append(root)
        watched.append(root / "_SYSTEM" / "invoice-book.json")
    try:
        years = sorted(root.iterdir(), key=lambda item: item.name)
    except OSError:
        return found, skipped
    for year_dir in years:
        jobs_dir = year_dir / "jobs"
        if not year_dir.is_dir() or not jobs_dir.is_dir():
            continue
        if watched is not None:
            watched.append(year_dir)
            watched.append(jobs_dir)
        try:
            houses = sorted(jobs_dir.iterdir(), key=lambda item: item.name.casefold())
        except OSError:
            continue
        for house in houses:
            if not house.is_dir() or house.name.startswith(".") or house.name in SPECIAL_KEYS:
                continue
            if _archive_name(house.name):
                skipped.append(_skip_row(house.name, SKIP_ARCHIVE, house.name))
                continue
            works = [house]
            try:
                children = sorted(house.iterdir(), key=lambda item: item.name.casefold())
            except OSError:
                children = []
            for child in children:
                if not child.is_dir() or child.name.startswith("."):
                    continue
                if _archive_name(child.name):
                    skipped.append(_skip_row(child.name, SKIP_ARCHIVE, house.name))
                    continue
                if child.name in _NOT_INNER or child.name in SPECIAL_KEYS:
                    continue
                works.append(child)
            for work in works:
                if watched is not None:
                    watched.append(work)
                    watched.append(work / "invoices")
                files, file_skips = _invoice_files(work)
                if watched is not None:
                    watched.extend(files)
                skipped.extend(file_skips)
                if not files:
                    continue
                groups = _groups([_parsed(path) for path in files])
                rows = []
                job_key, _work_name, _year = _identity(work)
                for group in groups:
                    info = _merge_group(group)
                    if _same_invoice_as_sheet(group, groups):
                        skipped.append(_skip_row(
                            str(info.get("file_name") or "File"),
                            SKIP_SAME,
                            job_key,
                        ))
                        continue
                    if info.get("not_an_invoice"):
                        skipped.append(_skip_row(
                            str(info.get("file_name") or "File"),
                            SKIP_NOT_INVOICE,
                            job_key,
                        ))
                        continue
                    if not finance_visible(info.get("invoice_date")):
                        continue
                    rows.append(_record(work, info))
                rows = _drop_blank_totals(rows, skipped)
                if not rows:
                    continue
                if _has_estimate(work):
                    job_key, work_name, year = _identity(work)
                    probe = {
                        "job_key": job_key,
                        "work": work_name,
                        "year": year,
                        "status": _estimate_board_status(work),
                    }
                    if contract_leftover.load(
                        [probe], root=root, rows=desk_rows
                    ).for_job(probe).leave_estimate:
                        continue
                    chosen = _pick_invoice(rows)
                    _keep_won_or_closed(work, chosen)
                    chosen["replaces_estimate"] = True
                    found.append(chosen)
                    for other in rows:
                        if other is chosen:
                            continue
                        skipped.append(_skip_row(
                            str(other.get("invoice_name") or other.get("job_key") or "Invoice"),
                            SKIP_EXTRA,
                            str(other.get("job_key") or ""),
                        ))
                    continue
                found.extend(rows)
    skipped.sort(key=lambda item: (
        str(item.get("job_key") or "").casefold(),
        str(item.get("name") or "").casefold(),
        str(item.get("rule") or ""),
    ))
    return found, skipped


def _has_estimate(work: Path) -> bool:
    """True when this folder already has an estimate the Jobs list uses,
 or a file named as an estimate.
 """
    estimate_dir = work / "estimates"
    if estimate_dir.is_dir():
        try:
            names = list(estimate_dir.iterdir())
        except OSError:
            names = []
        for path in names:
            if not path.is_file() or _skip_name(path.name):
                continue
            if path.suffix.casefold() == ".xlsx":
                return True
            if path.suffix.casefold() == ".pdf" and _estimate_name(path.name):
                return True
    try:
        direct = list(work.iterdir())
    except OSError:
        return False
    for path in direct:
        if path.is_file() and not _skip_name(path.name) and _estimate_name(path.name):
            if path.suffix.casefold() in {".xlsx", ".pdf"}:
                return True
    return False


def _invoice_files(work: Path) -> tuple[list[Path], list[dict]]:
    job_key, _work_name, _year = _identity(work)
    found: list[Path] = []
    skipped: list[dict] = []
    piles = [work]
    invoices = work / "invoices"
    if invoices.is_dir():
        piles.append(invoices)
    for folder in piles:
        try:
            names = list(folder.iterdir())
        except OSError:
            continue
        for path in names:
            if path.is_dir() and _archive_name(path.name):
                skipped.append(_skip_row(path.name, SKIP_ARCHIVE, job_key))
                continue
            if not path.is_file() or _skip_name(path.name):
                continue
            if path.suffix.casefold() not in {".xlsx", ".pdf"}:
                continue
            rule = _name_rule(path.name)
            if rule:
                skipped.append(_skip_row(path.name, rule, job_key))
                continue
            if _estimate_name(path.name):
                continue
            named_invoice = "invoice" in path.name.casefold()
            in_invoices = folder.name.casefold() == "invoices"
            is_pdf = path.suffix.casefold() == ".pdf"
            if not named_invoice and not in_invoices and not is_pdf:
                continue
            found.append(path)
    return found, skipped


def _parsed(path: Path) -> tuple[Path, dict]:
    try:
        info = _read_invoice(path)
    except Exception:
        info = _empty_read(path)
    return path, info


def _groups(parsed: list[tuple[Path, dict]]) -> list[list[tuple[Path, dict]]]:
    """One group per invoice. A sheet and a PDF pair by base name or by total.

 The PDF text does not have to say invoice. A shared base name is
 one invoice either way.
 """
    used: set[int] = set()
    groups: list[list[tuple[Path, dict]]] = []
    by_stem: dict[str, list[tuple[Path, dict]]] = {}
    for item in parsed:
        by_stem.setdefault(_base_name(item[0]), []).append(item)
    for items in by_stem.values():
        sheets = [item for item in items if item[0].suffix.casefold() == ".xlsx"]
        pdfs = [item for item in items if item[0].suffix.casefold() == ".pdf"]
        while sheets and pdfs:
            groups.append([sheets.pop(0), pdfs.pop(0)])
            used.add(id(groups[-1][0]))
            used.add(id(groups[-1][1]))
    sheets = [
        item for item in parsed
        if id(item) not in used and item[0].suffix.casefold() == ".xlsx"
    ]
    pdfs = [
        item for item in parsed
        if id(item) not in used and item[0].suffix.casefold() == ".pdf"
    ]
    for sheet in sheets:
        sheet_total = money(sheet[1].get("total"))
        if sheet_total is None or sheet_total <= 0:
            continue
        match = None
        for pdf in pdfs:
            if id(pdf) in used:
                continue
            if money(pdf[1].get("total")) == sheet_total:
                match = pdf
                break
        if match is None:
            continue
        groups.append([sheet, match])
        used.add(id(sheet))
        used.add(id(match))
    for item in parsed:
        if id(item) not in used:
            groups.append([item])
    return groups


def _merge_group(group: list[tuple[Path, dict]]) -> dict:
    """Printed date wins. A blank sheet date uses the PDF date."""
    ordered = sorted(group, key=lambda item: (item[0].suffix.casefold() != ".xlsx", item[0].name.casefold()))
    printed = [
        item[1].get("printed_date")
        for item in ordered
        if isinstance(item[1].get("printed_date"), date)
    ]
    if printed:
        day = printed[0]
        when = datetime.combine(day, time(12, 0))
        from_mtime = False
    else:
        when = None
        for _path, info in ordered:
            candidate = info.get("last_activity")
            if isinstance(candidate, datetime):
                when = candidate
                break
        from_mtime = when is not None
    total = _group_total(ordered)
    customer = ""
    address = ""
    job = ""
    for _path, info in ordered:
        if not customer:
            customer = " ".join(str(info.get("customer_name") or "").split())
        if not address:
            address = str(info.get("customer_address") or "").strip()
        if not job:
            job = str(info.get("job") or "").strip()
    path = ordered[0][0]
    mtime = max(int(info.get("mtime") or 0) for _path, info in ordered)
    return {
        "path": path,
        "paths": [item[0] for item in ordered],
        "customer_name": customer,
        "customer_address": address,
        "job": job,
        "total": None if total is None else float(total),
        "invoice_date": when.date().isoformat() if isinstance(when, datetime) else "",
        "last_activity": when,
        "date_from_mtime": from_mtime,
        "mtime": mtime,
        "invoice_name": path.stem,
        "file_name": path.name,
        "amount_not_read": total is None,
        "not_an_invoice": _group_is_not_an_invoice(group),
    }


def _group_total(ordered: list[tuple[Path, dict]]) -> Optional[object]:
    """A printed PDF total wins when the sheet amount is only a column sum."""
    sheets = [item for item in ordered if item[0].suffix.casefold() == ".xlsx"]
    pdfs = [item for item in ordered if item[0].suffix.casefold() == ".pdf"]
    column_only = bool(sheets) and all(bool(item[1].get("column_sum")) for item in sheets)
    if column_only:
        for _path, info in pdfs:
            got = money(info.get("total"))
            if got is not None and got > 0:
                return got
    for _path, info in ordered:
        got = money(info.get("total"))
        if got is not None and got > 0:
            return got
    return None


def _base_name(path: Path) -> str:
    """File stem, ignoring a trailing space before the extension."""
    return path.stem.strip().casefold()


def _name_starts_invoice(name: str) -> bool:
    """True when the file name itself starts with Invoice."""
    return Path(str(name or "")).name.lstrip().casefold().startswith("invoice")


def _stem_key(path: Path) -> str:
    """Name stem with Invoice, spaces, and punctuation set aside."""
    raw = path.stem.replace("_", " ").replace("-", " ")
    words = []
    for word in raw.split():
        token = "".join(ch for ch in word if ch.isalnum() or ch in {"'", "&"})
        if not token or token.casefold() == "invoice":
            continue
        words.append(token.casefold())
    return " ".join(words)


def _same_invoice_as_sheet(
    group: list[tuple[Path, dict]],
    groups: list[list[tuple[Path, dict]]],
) -> bool:
    """Skip a leftover PDF only when the sheet row already has its date.

 A shared base name is merged above, so this does not drop a PDF
 date the sheet is missing.
 """
    sheets_here = [item for item in group if item[0].suffix.casefold() == ".xlsx"]
    pdfs = [item for item in group if item[0].suffix.casefold() == ".pdf"]
    if sheets_here or not pdfs:
        return False
    pdf_path, pdf_info = pdfs[0]
    if pdf_info.get("says_invoice"):
        return False
    pdf_day = pdf_info.get("printed_date")
    if not isinstance(pdf_day, date):
        return False
    pdf_key = _stem_key(pdf_path)
    pdf_total = money(pdf_info.get("total"))
    for other in groups:
        if other is group:
            continue
        if not any(path.suffix.casefold() == ".xlsx" for path, _info in other):
            continue
        merged_day = _as_day(_merge_group(other).get("invoice_date"))
        if merged_day != pdf_day:
            continue
        for path, info in other:
            if path.suffix.casefold() != ".xlsx":
                continue
            sheet_key = _stem_key(path)
            if pdf_key and sheet_key == pdf_key:
                return True
            sheet_total = money(info.get("total"))
            if (
                pdf_total is not None
                and pdf_total > 0
                and sheet_total is not None
                and sheet_total == pdf_total
            ):
                return True
    return False


def _group_is_not_an_invoice(group: list[tuple[Path, dict]]) -> bool:
    """A PDF whose text never says invoice is not a job.

 A file name that starts with Invoice still counts.
 """
    sheets = [item for item in group if item[0].suffix.casefold() == ".xlsx"]
    pdfs = [item for item in group if item[0].suffix.casefold() == ".pdf"]
    if sheets or not pdfs:
        return False
    if any(_name_starts_invoice(item[0].name) for item in pdfs):
        return False
    return not any(bool(item[1].get("says_invoice")) for item in pdfs)


def _drop_blank_totals(rows: list[dict], skipped: list[dict]) -> list[dict]:
    """Amount not read stays only when that file is the folder's only invoice."""
    readable = [row for row in rows if not row.get("amount_not_read")]
    if not readable:
        return rows
    kept: list[dict] = []
    for row in rows:
        if not row.get("amount_not_read"):
            kept.append(row)
            continue
        path = row.get("xlsx")
        name = path.name if isinstance(path, Path) else str(row.get("invoice_name") or "Invoice")
        skipped.append(_skip_row(name, SKIP_NO_TOTAL, str(row.get("job_key") or "")))
    return kept


def _pick_invoice(rows: list[dict]) -> dict:
    """One invoice for a folder that also has an estimate."""
    def _rank(rec: dict) -> tuple:
        day = _as_day(rec.get("invoice_date")) or date.min
        readable = 0 if rec.get("amount_not_read") else 1
        printed = 0 if rec.get("date_from_mtime") else 1
        return (readable, printed, day, str(rec.get("invoice_name") or ""))

    return max(rows, key=_rank)


_INVOICE_PARSE_CACHE: dict[tuple, dict] = {}


def _read_invoice(path: Path) -> dict:
    """Parsed invoice text. Remembered until the file's time or size changes."""
    key = None
    try:
        stat = path.stat()
        key = (str(path.resolve()), int(stat.st_mtime_ns), int(stat.st_size))
    except OSError:
        key = None
    if key is not None:
        cached = _INVOICE_PARSE_CACHE.get(key)
        if cached is not None:
            return dict(cached)
    if path.suffix.casefold() == ".pdf":
        parsed = _read_pdf(path)
    else:
        parsed = _read_xlsx(path)
    if key is not None and isinstance(parsed, dict):
        _INVOICE_PARSE_CACHE[key] = dict(parsed)
    return parsed


def _empty_read(path: Path) -> dict:
    when, from_mtime = _mtime_date(path)
    return {
        "customer_name": "",
        "customer_address": "",
        "job": "",
        "total": None,
        "printed_date": None,
        "invoice_date": when.date().isoformat() if when else "",
        "last_activity": when,
        "date_from_mtime": from_mtime,
        "mtime": _mtime_ns(path),
        "says_invoice": False,
    }


def _read_xlsx(path: Path) -> dict:
    from openpyxl import load_workbook

    import saved_estimates

    parsed = saved_estimates.parse_estimate_xlsx(path)
    day = None
    labeled = None
    total = None
    from_column = False
    wb = load_workbook(path, data_only=True)
    try:
        for name in wb.sheetnames:
            low = name.casefold()
            if low == "close" or "takeoff" in low or "shop" in low:
                continue
            ws = wb[name]
            if day is None:
                day = _xlsx_date(ws)
            if labeled is None:
                labeled = _labeled_total(ws)
            if day is not None and labeled is not None:
                break
        from_column = labeled is None
        total = labeled if labeled is not None else _sheet_line_sum(wb)
    finally:
        wb.close()
    got = money(total)
    if got is not None and got <= 0:
        got = None
    when, from_mtime = _activity(day, path)
    return {
        "customer_name": str(parsed.get("customer_name") or "").strip(),
        "customer_address": str(parsed.get("customer_address") or "").strip(),
        "job": str(parsed.get("job") or "").strip(),
        "total": None if got is None else float(got),
        "column_sum": bool(from_column and got is not None),
        "printed_date": day,
        "invoice_date": when.date().isoformat() if when else "",
        "last_activity": when,
        "date_from_mtime": from_mtime,
        "mtime": _mtime_ns(path),
        "says_invoice": True,
    }


def _read_pdf(path: Path) -> dict:
    text = _pdf_text(path)
    day = _date_in_text(text)
    total = _total_in_text(text)
    got = money(total) if total is not None else None
    if got is not None and got <= 0:
        got = None
    when, from_mtime = _activity(day, path)
    return {
        "customer_name": _customer_in_text(text),
        "customer_address": "",
        "job": "",
        "total": None if got is None else float(got),
        "printed_date": day,
        "invoice_date": when.date().isoformat() if when else "",
        "last_activity": when,
        "date_from_mtime": from_mtime,
        "mtime": _mtime_ns(path),
        "says_invoice": _INVOICE_WORD.search(text or "") is not None,
    }


def _record(work: Path, info: dict) -> dict:
    job_key, work_name, year = _identity(work)
    path = info.get("path")
    if not isinstance(path, Path):
        path = work
    customer = _accept_person_name(info.get("customer_name"))
    if not customer:
        customer = _name_from_filename(info, job_key)
    if not customer:
        customer = _customer_from_book(job_key)
    if not customer:
        customer = _folder_last_name(job_key)
    names = _name_list(customer, job_key)
    last_name = names[0] if names else _folder_last_name(job_key)
    amount_not_read = bool(info.get("amount_not_read")) or money(info.get("total")) is None
    when = info.get("last_activity")
    if not isinstance(when, datetime):
        when = datetime.now().replace(microsecond=0)
    total = info.get("total")
    snap = {
        "status": "closed",
        "stage": "closed",
        "customer_name": customer,
        "customer_address": str(info.get("customer_address") or ""),
        "job": str(info.get("job") or ""),
        "job_key": job_key,
        "work": work_name,
        "year": year,
        "last_name": last_name,
        "selected_total": total,
    }
    return {
        "xlsx": path,
        "snapshot": snap,
        "job_key": job_key,
        "work": work_name,
        "year": year,
        "last_name": last_name,
        "customer_name": customer,
        "customer_address": str(info.get("customer_address") or ""),
        "job": str(info.get("job") or ""),
        "items": [],
        "total": None if amount_not_read else total,
        "status": "closed",
        "has_invoice": True,
        "invoices": list(info.get("paths") or [path]),
        "last_activity": when,
        "created_at": when,
        "follow_up_on": None,
        "lead_source": None,
        "lost_reason": None,
        "accepted_on": None,
        "accepted_how": None,
        "accepted_by": None,
        "stage": "closed",
        "stage_changed_on": None,
        "start_on": None,
        "est_days": 0,
        "crew": "",
        "customer_phone": "",
        "note": "",
        "review_asked_on": None,
        "followup_sent_3_on": None,
        "followup_sent_7_on": None,
        "lead_stub": False,
        "job_number": None,
        "quote_number": None,
        "invoice_number": None,
        "parsed": True,
        "visible": False,
        "recent": False,
        "label": customer or str(info.get("invoice_name") or job_key),
        "invoice_only": True,
        "invoice_name": str(info.get("invoice_name") or path.stem),
        "replaces_estimate": False,
        "amount_not_read": amount_not_read,
        "payment_status": AMOUNT_NOT_READ if amount_not_read else NOT_FOUND,
        "date_from_mtime": bool(info.get("date_from_mtime")),
        "invoice_date": str(info.get("invoice_date") or "")[:10],
    }


def _identity(work: Path) -> tuple[str, str, str]:
    parent = work.parent
    if parent.name == "jobs":
        return work.name, "", parent.parent.name
    if parent.parent.name == "jobs":
        return parent.name, work.name, parent.parent.parent.name
    return work.name, "", ""


def _activity(day: Optional[date], path: Path) -> tuple[Optional[datetime], bool]:
    if day is not None:
        return datetime.combine(day, time(12, 0)), False
    when, used = _mtime_date(path)
    return when, used


def _mtime_date(path: Path) -> tuple[Optional[datetime], bool]:
    try:
        when = datetime.fromtimestamp(path.stat().st_mtime).replace(microsecond=0)
    except OSError:
        return None, False
    return when, True


def _mtime_ns(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


def _xlsx_date(ws) -> Optional[date]:
    found: list[tuple[int, int, int, date]] = []
    last_row = min(int(ws.max_row or 1), 20)
    last_col = min(int(ws.max_column or 1), 8)
    for row in range(1, last_row + 1):
        for col in range(1, last_col + 1):
            value = ws.cell(row, col).value
            day = _value_date(value)
            if day is None:
                continue
            # The sheet stamps the invoice date in column E, under the title.
            rank = 0 if col == 5 and 4 <= row <= 8 else 1
            found.append((rank, row, col, day))
    if not found:
        return None
    found.sort()
    return found[0][3]


def _value_date(value: object) -> Optional[date]:
    if isinstance(value, datetime):
        return _real_day(value.date())
    if isinstance(value, date):
        return _real_day(value)
    if isinstance(value, str):
        return _date_in_text(value.strip())
    return None


def _date_in_text(text: str) -> Optional[date]:
    raw = " ".join(str(text or "").split())
    if not raw:
        return None
    iso = _ISO_DATE.search(raw)
    if iso:
        return _real_day(_make_day(int(iso.group(1)), int(iso.group(2)), int(iso.group(3))))
    mdy = _MDY_DATE.search(raw)
    if mdy:
        return _real_day(_make_day(int(mdy.group(3)), int(mdy.group(1)), int(mdy.group(2))))
    named = _MONTH_DATE.search(raw)
    if named:
        month = _MONTHS.get(named.group(1).casefold().rstrip("."))
        if month:
            return _real_day(_make_day(int(named.group(3)), month, int(named.group(2))))
    return None


def _make_day(year: int, month: int, day: int) -> Optional[date]:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _real_day(day: Optional[date]) -> Optional[date]:
    if day is None or day.year < 1990 or day.year > 2100:
        return None
    return day


def _labeled_total(ws) -> Optional[object]:
    """First positive grand total. A blank or $N Total cell is not a total.

 The label may sit on the same row to the left of the number, in
 the cell directly under the number, or one column left on the row
 under the number. A number under the label counts only when it
 equals the numbers above it in that column.
 """
    rank = {
        "grand total": 0,
        "amount due": 1,
        "balance due": 2,
        "invoice total": 3,
        "total": 4,
        "estimate total": 5,
    }
    grid = [
        list(row)
        for row in ws.iter_rows(max_row=ws.max_row or 1, max_col=min(ws.max_column or 1, 8))
    ]
    found: list[tuple[int, int, object]] = []
    for row_i, cells in enumerate(grid):
        for index, cell in enumerate(cells):
            label = _plain_label(cell.value)
            if not label or "subtotal" in label or label not in rank:
                continue
            value = None
            for nxt in cells[index + 1:]:
                if nxt.value in ("", None):
                    continue
                value = nxt.value
                break
            got = money(value) if value is not None else None
            if got is not None and got > 0:
                found.append((rank[label], row_i, got))
            if row_i == 0:
                continue
            above = grid[row_i - 1]
            if index < len(above) and _repeats_column(grid, row_i - 1, index):
                found.append((rank[label], row_i - 1, money(above[index].value)))
            right = index + 1
            if right < len(above) and _repeats_column(grid, row_i - 1, right):
                found.append((rank[label], row_i - 1, money(above[right].value)))
    if not found:
        return None
    found.sort(key=lambda item: (item[0], item[1]))
    return found[0][2]


def _repeats_column(grid: list, row_i: int, col: int) -> bool:
    """True when this cell equals the positive numbers above it in the column."""
    if row_i < 0 or col >= len(grid[row_i]):
        return False
    got = money(grid[row_i][col].value)
    if got is None or got <= 0:
        return False
    from decimal import Decimal

    above = Decimal("0.00")
    count = 0
    for earlier in grid[:row_i]:
        if col >= len(earlier):
            continue
        val = money(earlier[col].value)
        if val is None or val <= 0:
            continue
        above += val
        count += 1
    return count > 0 and above == got


_COLUMN_RANK = {"line total": 0, "amount": 1, "total": 2}
_GLUE_WORDS = re.compile(r"(invoice|estimate|inv)", re.I)
_FOOTER_LABELS = frozenset({
    "subtotal",
    "total",
    "grand total",
    "amount due",
    "invoice total",
    "estimate total",
    "labor total",
    "tax",
    "balance",
    "balance due",
    "deposit",
    "amount paid",
    "paid",
})
_FILE_NOISE = frozenset({
    "invoice", "inv", "estimate", "final",
}) | _TAG_SKIP
_NAME_SUFFIXES = frozenset({
    "md", "pc", "jr", "sr", "ii", "iii", "iv", "phd", "esq", "inc", "llc",
})
_STREET_WORDS = frozenset({
    "st", "street", "ave", "avenue", "rd", "road", "dr", "drive",
    "ln", "lane", "ct", "court", "blvd", "boulevard", "way",
    "pike", "pkwy", "parkway", "apt", "unit", "po", "box",
})


def _plain_label(value: object) -> str:
    return str(value or "").strip().rstrip(":").casefold()


def _sheet_line_sum(wb) -> Optional[object]:
    """Sum the Total column when the sheet has no labelled grand total.

 The header is the top Total, Amount, or Line Total column. Numbers
 under it are added through the used rows. Blank rows stay in the
 scan. A Subtotal or Total footer stops the scan and is left out.
 A blank amount cell uses quantity times unit price when those
 cached cells are on the header row.
 """
    from decimal import Decimal

    total = Decimal("0.00")
    found = False
    for name in wb.sheetnames:
        low = name.casefold()
        if low == "close" or "takeoff" in low or "shop" in low:
            continue
        ws = wb[name]
        rows = list(ws.iter_rows(
            max_row=ws.max_row or 1,
            max_col=ws.max_column or 1,
        ))
        columns = _line_columns(rows)
        if columns is None:
            continue
        row_i, amount_index, qty_index, rate_index = columns
        amounts = []
        for row in rows[row_i + 1:]:
            cells = list(row)
            if _footer_row(cells):
                break
            amount = _column_amount(cells, amount_index, qty_index, rate_index)
            if amount is None:
                continue
            amounts.append(amount)
        sheet_total = _collapse_column(amounts)
        if sheet_total is None:
            continue
        total += sheet_total
        found = True
    if not found:
        return None
    return total


def _collapse_column(amounts: list) -> Optional[object]:
    """Drop a trailing total that repeats the sum of the numbers above it."""
    if not amounts:
        return None
    from decimal import Decimal

    if len(amounts) >= 2:
        above = Decimal("0.00")
        for item in amounts[:-1]:
            above += item
        if above == amounts[-1]:
            return amounts[-1]
    total = Decimal("0.00")
    for item in amounts:
        total += item
    return total


def _line_columns(rows: list) -> Optional[tuple[int, int, Optional[int], Optional[int]]]:
    """Header row, amount column, quantity column, rate column."""
    best: Optional[tuple[int, int, int]] = None
    for row_i, row in enumerate(rows):
        for index, cell in enumerate(row):
            label = _plain_label(cell.value)
            if label not in _COLUMN_RANK:
                continue
            cand = (row_i, _COLUMN_RANK[label], index)
            if best is None or cand < best:
                best = cand
    if best is None:
        return None
    row_i, _rank, amount_index = best
    qty_index = None
    rate_index = None
    for index, cell in enumerate(rows[row_i]):
        label = _plain_label(cell.value)
        if label in {"quantity", "qty"}:
            qty_index = index
        elif label in {"unit price", "rate", "price"}:
            rate_index = index
    return row_i, amount_index, qty_index, rate_index


def _footer_row(cells: list) -> bool:
    for cell in cells:
        if _plain_label(cell.value) in _FOOTER_LABELS:
            return True
    return False


def _column_amount(
    cells: list,
    amount_index: int,
    qty_index: Optional[int],
    rate_index: Optional[int],
) -> Optional[object]:
    """Number in the Total column, or quantity times rate when it is blank."""
    raw = cells[amount_index].value if len(cells) > amount_index else None
    if raw not in ("", None):
        got = money(raw)
        if got is not None and got > 0:
            return got
        return None
    if qty_index is None or rate_index is None:
        return None
    qty = money(cells[qty_index].value) if len(cells) > qty_index else None
    rate = money(cells[rate_index].value) if len(cells) > rate_index else None
    if qty is None or rate is None or qty <= 0 or rate <= 0:
        return None
    got = money(qty * rate)
    if got is None or got <= 0:
        return None
    return got


def _total_in_text(text: str) -> Optional[str]:
    """Largest non-zero Total or Amount due. A close page $N does not count."""
    kept: list[str] = []
    for page in str(text or "").split("\f"):
        for line in page.splitlines():
            if re.match(r"^\s*(close(?:out)?|close out)\b", line, re.I):
                break
            kept.append(line)
    lines = [line.strip() for line in kept]
    amounts: list[str] = []
    for index, line in enumerate(lines):
        low = line.casefold()
        if "subtotal" in low:
            continue
        if not re.search(r"\b(grand total|amount due|invoice total|estimate total|total)\b", low):
            continue
        found = _amounts_for_total(lines, index)
        for pair in found:
            amount = _join_amount(pair)
            got = money(amount)
            if got is not None and got > 0:
                amounts.append(amount)
    if not amounts:
        return None
    return max(amounts, key=lambda amount: money(amount) or 0)


def _amounts_for_total(lines: list[str], index: int) -> list[tuple[str, str]]:
    """Amount on a bare Total line, the next filled line, or two filled lines above.

 Blank lines are skipped, so a gap from pdftotext -layout still counts.
 Other labels still use the same line and the raw line after it.
 """
    found: list[tuple[str, str]] = list(_AMOUNT.findall(lines[index]))
    if _plain_label(lines[index]) != "total":
        if index + 1 < len(lines):
            found.extend(_AMOUNT.findall(lines[index + 1]))
        return found
    for spot in _filled_lines(lines, index, step=-1, limit=2):
        found.extend(_AMOUNT.findall(lines[spot]))
    for spot in _filled_lines(lines, index, step=1, limit=1):
        found.extend(_AMOUNT.findall(lines[spot]))
    return found


def _filled_lines(lines: list[str], index: int, *, step: int, limit: int) -> list[int]:
    """Non-empty lines walking up or down from index. Blanks do not count."""
    found: list[int] = []
    spot = index + step
    while 0 <= spot < len(lines) and len(found) < limit:
        if lines[spot].strip():
            found.append(spot)
        spot += step
    return found


def _join_amount(pair: tuple[str, str]) -> str:
    return f"{pair[0].replace(',', '')}.{pair[1]}"


def _customer_in_text(text: str) -> str:
    """Bill To, Customer, Name, or Client. A sentence or a number is not a name."""
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    for index, line in enumerate(lines):
        match = _NAME_LABEL.match(line)
        if not match:
            continue
        rest = " ".join(match.group(2).split())
        if rest:
            accepted = _accept_person_name(rest)
            if accepted:
                return accepted
            continue
        if index + 1 < len(lines):
            accepted = _accept_person_name(lines[index + 1])
            if accepted:
                return accepted
    return ""


def _accept_person_name(value: object) -> str:
    """A labelled name. A period, more than five words, or a digit rejects it."""
    text = " ".join(str(value or "").split())
    if not text or text.endswith(".") or len(text.split()) > 5:
        return ""
    if any(ch.isdigit() for ch in text):
        return ""
    return text


def _customers_path() -> Optional[Path]:
    """The customer list the app already reads. Never written here.

 Same file as customer_store. TRT_CUSTOMERS is the older name, used
 only when TRT_CUSTOMERS_PATH is unset and the store is still on the
 tree default.
 """
    import customer_store

    legacy = os.environ.get("TRT_CUSTOMERS", "").strip()
    shop = os.environ.get("TRT_CUSTOMERS_PATH", "").strip()
    if legacy and not shop and Path(customer_store.CUSTOMERS_PATH) == customer_store.DEFAULT_CUSTOMERS_PATH:
        return Path(legacy)
    return customer_store.customers_path()


def _name_from_filename(info: dict, job_key: str) -> str:
    """A short name in the file name that matches the folder or the book."""
    paths = info.get("paths")
    if not isinstance(paths, list) or not paths:
        path = info.get("path")
        paths = [path] if isinstance(path, Path) else []
    lasts = {
        str(row.get("last") or "").casefold()
        for row in _load_customer_rows()
        if row.get("last")
    }
    folder = _name_token(_folder_last_name(job_key))
    for path in paths:
        if not isinstance(path, Path):
            continue
        name = _filename_words(path.stem, folder, lasts)
        if name:
            return name
    return ""


def _filename_words(stem: str, folder_token: str, lasts: set[str]) -> str:
    """Words up to the last name. At most four words before it stay."""
    words = _filename_pieces(stem)
    if not words:
        return ""
    index = _token_index(words, folder_token)
    if index is None:
        index = _book_name_index(words, lasts)
    if index is None:
        return ""
    start = max(0, index - 4)
    return " ".join(words[start:index + 1])


def _filename_pieces(stem: str) -> list[str]:
    words: list[str] = []
    for token in re.split(r"[\s\-]+", _normalize_stem(stem)):
        for piece in _split_glued(token):
            word = piece.strip(".,;:()[]{}")
            if not word:
                continue
            low = word.casefold()
            if low in _FILE_NOISE or low in _MONTHS:
                continue
            if re.fullmatch(r"v[1-9]", low):
                continue
            if any(ch.isdigit() for ch in word):
                continue
            words.append(word)
    return words


def _normalize_stem(stem: str) -> str:
    """Letters, spaces, hyphens, apostrophes, and & stay. Other marks become spaces."""
    kept: list[str] = []
    for ch in str(stem or ""):
        if ch.isalpha() or ch in " -'&":
            kept.append(ch)
        else:
            kept.append(" ")
    return "".join(kept)


def _split_glued(token: str) -> list[str]:
    """Split invoicechange into invoice and change."""
    return [part for part in _GLUE_WORDS.split(token) if part]


def _token_index(words: list[str], token: str) -> Optional[int]:
    if not token or len(token) < 3:
        return None
    for index, word in enumerate(words):
        if _name_token(word) == token:
            return index
    return None


def _book_name_index(words: list[str], lasts: set[str]) -> Optional[int]:
    for index, word in enumerate(words):
        token = _name_token(word)
        if token and token in lasts:
            return index
    return None


def _name_token(value: object) -> str:
    return re.sub(r"[^A-Za-z'-]+", "", str(value or "")).casefold()


def _customer_from_book(job_key: str) -> str:
    """One customers.json name for this folder. The file is not written."""
    token = _name_token(_folder_last_name(job_key))
    if len(token) < 3 or token in _TAG_SKIP:
        return ""
    rows = _load_customer_rows()
    exact = [row for row in rows if _name_token(row.get("last") or "") == token]
    if len(exact) == 1:
        return str(exact[0]["name"])
    if len(exact) > 1:
        return _pick_by_address(exact, job_key)
    hits = [row for row in rows if _name_has_word(str(row.get("name") or ""), token)]
    if len(hits) == 1:
        return str(hits[0]["name"])
    return ""


def _load_customer_rows() -> list[dict]:
    path = _customers_path()
    if path is None or not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError):
        return []
    if isinstance(raw, dict):
        raw = raw.get("customers") or []
    if not isinstance(raw, list):
        return []
    rows: list[dict] = []
    for row in raw:
        if not isinstance(row, dict):
            continue
        name = " ".join(str(row.get("name") or "").split())
        if not name:
            continue
        rows.append({
            "name": name,
            "address": " ".join(str(row.get("address") or "").split()),
            "last": _stored_last_name(name),
        })
    return rows


def _stored_last_name(name: str) -> str:
    text = re.sub(r"\([^)]*\)", " ", str(name or ""))
    words = re.findall(r"[A-Za-z][A-Za-z'-]*", text)
    while words and words[-1].casefold() in _NAME_SUFFIXES:
        words.pop()
    if not words:
        return ""
    last = words[-1]
    if len(last) < 3 or last.casefold() in _TAG_SKIP:
        return ""
    return last


def _name_has_word(name: str, token: str) -> bool:
    if not name or not token:
        return False
    pattern = rf"(?<![A-Za-z]){re.escape(token)}(?![A-Za-z])"
    return re.search(pattern, name, re.IGNORECASE) is not None


def _pick_by_address(rows: list[dict], job_key: str) -> str:
    """The customer whose street or house number is in the folder name."""
    folder = _place_tokens(job_key)
    hits: list[str] = []
    for row in rows:
        if _place_tokens(str(row.get("address") or "")) & folder:
            hits.append(str(row["name"]))
    if len(hits) == 1:
        return hits[0]
    return ""


def _place_tokens(text: str) -> set[str]:
    street = str(text or "").split(",", 1)[0]
    found: set[str] = set()
    for part in re.split(r"[^A-Za-z0-9]+", street):
        if not part:
            continue
        low = part.casefold()
        if not part.isdigit() and low in _STREET_WORDS:
            continue
        if len(part) == 1 and not part.isdigit():
            continue
        found.add(low)
    return found


def _pdf_text(path: Path) -> str:
    tool = _pdftotext(path)
    if tool.strip():
        return tool
    plated = _pdfium_text(path)
    if plated.strip():
        return plated
    try:
        raw = path.read_bytes()
    except OSError:
        return ""
    return "\n".join(_pdf_literals(raw))


def _pdftotext(path: Path) -> str:
    exe = shutil.which("pdftotext")
    if not exe:
        return ""
    try:
        out = subprocess.run(
            [exe, "-layout", str(path), "-"],
            check=True,
            timeout=30,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
        return ""
    return out.stdout.decode("utf-8", errors="replace")


def _pdfium_text(path: Path) -> str:
    try:
        import pypdfium2 as pdfium
    except Exception:
        return ""
    try:
        doc = pdfium.PdfDocument(str(path))
    except Exception:
        return ""
    parts: list[str] = []
    try:
        count = min(len(doc), 15)
        for index in range(count):
            page = doc[index]
            try:
                textpage = page.get_textpage()
                parts.append(textpage.get_text_bounded() or "")
            except Exception:
                continue
            finally:
                page.close()
    finally:
        doc.close()
    return "\f".join(parts)


def _pdf_literals(data: bytes) -> list[str]:
    chunks = [data]
    for blob in _flate_streams(data):
        chunks.append(blob)
    found: list[str] = []
    for blob in chunks:
        found.extend(_literal_strings(blob))
    return found


def _flate_streams(data: bytes) -> list[bytes]:
    found: list[bytes] = []
    for match in re.finditer(rb"stream\r?\n", data):
        start = match.end()
        end = data.find(b"endstream", start)
        if end < 0:
            continue
        window = data[max(0, match.start() - 300):match.start()]
        if b"FlateDecode" not in window:
            continue
        raw = data[start:end].rstrip(b"\r\n")
        for args in ((), (-15,)):
            try:
                found.append(zlib.decompress(raw, *args))
                break
            except Exception:
                continue
    return found


def _literal_strings(data: bytes) -> list[str]:
    found: list[str] = []
    index = 0
    size = len(data)
    while index < size:
        if data[index:index + 1] != b"(":
            index += 1
            continue
        index += 1
        chars = bytearray()
        while index < size:
            byte = data[index]
            index += 1
            if byte == 0x5C:  # backslash
                if index >= size:
                    break
                nxt = data[index]
                index += 1
                mapping = {ord("("): b"(", ord(")"): b")", ord("\\"): b"\\", ord("n"): b"\n", ord("r"): b"\r", ord("t"): b"\t"}
                chars.extend(mapping.get(nxt, bytes((nxt,))))
                continue
            if byte == 0x29:  # )
                break
            chars.append(byte)
        text = chars.decode("latin-1", errors="replace").strip()
        if text and _printable(text):
            found.append(text)
    return found


def _printable(text: str) -> bool:
    if not text:
        return False
    ok = sum(1 for ch in text if ch.isprintable() or ch in "\n\t")
    return ok >= max(1, int(len(text) * 0.8))


def _book_years(year_folder: str, day: Optional[date]) -> set[int]:
    years: set[int] = set()
    if str(year_folder).isdigit():
        years.add(int(year_folder))
    if day is not None:
        years.add(day.year)
        if (date(day.year, 12, 31) - day).days <= PAYMENT_DAYS_AFTER:
            years.add(day.year + 1)
    start = finance_year()
    return {year for year in years if year >= start}


def _load_splits(root: Path, years: set[int]) -> list[dict]:
    if not years:
        return []
    import schedule_c

    found: list[dict] = []
    for year in sorted(years):
        try:
            splits, _note = schedule_c._book_splits(root, int(year))
        except Exception:
            continue
        if splits:
            found.extend(splits)
    return found


def _match_names(rec: dict) -> list[str]:
    return _name_list(
        str(rec.get("customer_name") or ""),
        str(rec.get("job_key") or ""),
        str(rec.get("last_name") or ""),
    )


def _name_list(customer: str, job_key: str, extra: str = "") -> list[str]:
    from job_books import last_name_from_customer

    names: list[str] = []
    seen: set[str] = set()

    def add(value: str) -> None:
        text = " ".join(str(value or "").split())
        if len(text) < 3 or text.casefold() in _TAG_SKIP:
            return
        if text.casefold() in seen:
            return
        seen.add(text.casefold())
        names.append(text)

    add(last_name_from_customer(customer))
    add(extra)
    head, sep, _rest = " ".join(str(job_key or "").split()).partition("_")
    if sep:
        add(head)
    return names


def _names_in_text(text: str, job_key: str, names: list[str]) -> bool:
    if job_key and _has_tag(text, job_key):
        return True
    return any(_bare_name(text, name) for name in names)


def _has_tag(text: str, tag: str) -> bool:
    """Whole job key. An underscore stays inside the key."""
    if not text or not tag:
        return False
    pattern = rf"(?<![A-Za-z0-9_]){re.escape(tag)}(?![A-Za-z0-9_])"
    return re.search(pattern, text, re.IGNORECASE) is not None


def _bare_name(text: str, name: str) -> bool:
    """Last name as its own word. Sample_100-Example-St is not the bare name Sample."""
    if not text or not name:
        return False
    pattern = rf"(?<![A-Za-z0-9]){re.escape(name)}(?![A-Za-z0-9_])"
    return re.search(pattern, text, re.IGNORECASE) is not None


def _as_day(value: object) -> Optional[date]:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()[:10]
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _estimate_board_status(work: Path) -> str:
    import saved_estimates

    statuses: list[str] = []
    folders = []
    estimate_dir = work / "estimates"
    if estimate_dir.is_dir():
        folders.append(estimate_dir)
    try:
        direct = [path for path in work.iterdir() if path.is_file()]
    except OSError:
        direct = []
    paths = []
    for folder in folders:
        try:
            paths.extend(path for path in folder.iterdir() if path.is_file())
        except OSError:
            continue
    paths.extend(direct)
    for path in paths:
        if path.suffix.casefold() != ".xlsx" or _skip_name(path.name):
            continue
        in_estimates = path.parent.name.casefold() == "estimates"
        if not in_estimates and not _estimate_name(path.name):
            continue
        try:
            row = saved_estimates.record_from_xlsx(path)
        except Exception:
            continue
        statuses.append(saved_estimates.normalize_status(row.get("status")))
    if "won" in statuses:
        return "won"
    if "lost" in statuses:
        return "lost"
    if "closed" in statuses:
        return "closed"
    if "open" in statuses:
        return "open"
    return "closed"


def _keep_won_or_closed(work: Path, rec: dict) -> None:
    status = _estimate_board_status(work)
    if status not in {"won", "lost", "closed"}:
        status = "closed"
    rec["status"] = status
    rec["stage"] = status
    snap = rec.get("snapshot")
    if isinstance(snap, dict):
        snap["status"] = status
        snap["stage"] = status


def _folder_last_name(job_key: str) -> str:
    text = " ".join(str(job_key or "").split())
    head, sep, _rest = text.partition("_")
    return head if sep else text


def _skip_row(name: str, rule: str, job_key: str) -> dict:
    return {
        "name": " ".join(str(name or "").split()) or "File",
        "rule": rule,
        "job_key": str(job_key or ""),
    }


def _archive_name(name: str) -> bool:
    return name.casefold() in _ARCHIVE_DIRS


def _name_rule(name: str) -> str:
    low = name.casefold()
    if "sketch" in low:
        return SKIP_SKETCH
    if "draft" in low:
        return SKIP_DRAFT
    if "backup" in low:
        return SKIP_BACKUP
    if _BAK_TOKEN.search(name):
        return SKIP_BAK
    if _PRE_TOKEN.search(name):
        return SKIP_PRE
    if _COPY_TOKEN.search(name):
        return SKIP_COPY
    if _OLD_TOKEN.search(name):
        return SKIP_OLD
    return ""


def _skip_name(name: str) -> bool:
    return name.startswith("._") or name.startswith("~$") or name.startswith(".~")


def _estimate_name(name: str) -> bool:
    low = name.casefold()
    return "estimate" in low and "invoice" not in low
