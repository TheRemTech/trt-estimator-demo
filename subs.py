"""Local sub list. W-9, COI expiry, and a paid total Ed types.

The paid total is not read from the company book. The $N flag is
year_end_tax.nec_summary. No tax id is stored. Nothing is emailed.
"""

from __future__ import annotations

import json
import uuid

from json_file import replace_json
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

import job_books
import year_end_tax
from finance_start import finance_year
from money import money

SUBS_FILENAME = "subs.json"
COI_SOON_DAYS = 30
_FORBIDDEN = ("tin", "ssn", "ein", "tax_id")


class SubsError(ValueError):
    """A name, date, or dollar amount on the sub list could not be saved."""


def subs_path(root: Path) -> Path:
    return Path(root) / "_SYSTEM" / SUBS_FILENAME


def _root(root: Optional[Path]) -> Path:
    if root is None:
        base = job_books.books_root(require=False)
    else:
        base = Path(root)
    if base is None or not Path(base).is_dir():
        raise job_books.JobBooksError(
            "Books folder is not set, so the sub list was not saved."
        )
    return Path(base)


def _date_text(value: object, label: str) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    if text == "":
        return ""
    try:
        return date.fromisoformat(text[:10]).isoformat()
    except ValueError as exc:
        raise SubsError(f"Enter {label} as YYYY-MM-DD, or leave it blank.") from exc


def parse_w9(value: object) -> str:
    """yes, no, or blank. A blank answer is not a no."""
    if isinstance(value, bool):
        return "yes" if value else ""
    if value is None:
        return ""
    text = str(value).strip().casefold()
    if text in {"", "blank", "off"}:
        return ""
    if text in {"y", "yes", "true"}:
        return "yes"
    if text in {"n", "no", "false"}:
        return "no"
    raise SubsError("W-9 is yes, no, or blank.")


def parse_paid(value: object) -> str:
    """Dollars Ed typed. Blank stays blank. This does not read a book."""
    if value is None:
        return ""
    if isinstance(value, str) and not str(value).strip():
        return ""
    got = money(value)
    if got is None or got < 0:
        raise SubsError("Enter a dollar amount, or leave it blank.")
    return f"{got:.2f}"


def _reject_tax_id(raw: dict) -> None:
    for key in _FORBIDDEN:
        if str(raw.get(key) or "").strip():
            raise SubsError("A tax id is not stored on this list.")


def _clean_row(raw: object, *, previous: Optional[dict] = None) -> Optional[dict]:
    if not isinstance(raw, dict):
        return None
    _reject_tax_id(raw)
    name = " ".join(str(raw.get("name") or "").split())
    if not name:
        return None
    prior = previous or {}
    paid_in = raw.get("paid") if isinstance(raw.get("paid"), dict) else {}
    paid: dict[str, str] = {}
    prior_paid = prior.get("paid") if isinstance(prior.get("paid"), dict) else {}
    years = set(prior_paid) | set(paid_in)
    for year_key in years:
        text = str(year_key).strip()
        if not text.isdigit():
            continue
        if year_key in paid_in or str(year_key) in paid_in:
            amount = parse_paid(paid_in.get(year_key, paid_in.get(str(year_key))))
        else:
            amount = parse_paid(prior_paid.get(year_key, prior_paid.get(str(year_key))))
        if amount != "" and amount != "0.00":
            paid[text] = amount
    return {
        "id": str(raw.get("id") or prior.get("id") or "").strip() or uuid.uuid4().hex[:12],
        "name": name,
        "w9": parse_w9(raw.get("w9")),
        "w9_on": _date_text(raw.get("w9_on"), "the W-9 date"),
        "coi_expires": _date_text(raw.get("coi_expires"), "the COI date"),
        "paid": paid,
    }


def load_subs(root: Optional[Path] = None) -> list[dict]:
    """Subs on this computer. A missing file is an empty list."""
    try:
        path = subs_path(_root(root))
    except job_books.JobBooksError:
        return []
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return []
    items = raw.get("subs") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        return []
    out: list[dict] = []
    for item in items:
        if isinstance(item, dict):
            for key in _FORBIDDEN:
                item.pop(key, None)
        try:
            cleaned = _clean_row(item)
        except SubsError:
            continue
        if cleaned:
            out.append(cleaned)
    out.sort(key=lambda row: row["name"].casefold())
    return out


def _write(root: Path, rows: list[dict]) -> None:
    replace_json(subs_path(root), {"subs": rows})


def save_sub(
    root: Optional[Path],
    *,
    name: str,
    w9: object = "",
    w9_on: object = "",
    coi_expires: object = "",
    paid: object = "",
    year: int,
    sub_id: str = "",
    **extra: object,
) -> dict:
    """Add or update one sub. A matching name updates the row already there."""
    folder = _root(root)
    year_n = int(year)
    incoming = {
        "id": sub_id,
        "name": name,
        "w9": w9,
        "w9_on": w9_on,
        "coi_expires": coi_expires,
        "paid": {str(year_n): paid},
    }
    for key in _FORBIDDEN:
        if key in extra:
            incoming[key] = extra[key]
    rows = load_subs(folder)
    match = None
    wanted = " ".join(str(name or "").split()).casefold()
    ident = str(sub_id or "").strip()
    for row in rows:
        if ident and row["id"] == ident:
            match = row
            break
        if not ident and row["name"].casefold() == wanted:
            match = row
            break
    if match is not None and str(paid).strip() == "":
        incoming["paid"] = dict(match.get("paid") or {})
    cleaned = _clean_row(incoming, previous=match)
    if cleaned is None:
        raise SubsError("Enter a name.")
    if match is None:
        rows.append(cleaned)
    else:
        cleaned["id"] = match["id"]
        rows = [cleaned if row["id"] == match["id"] else row for row in rows]
    rows.sort(key=lambda row: row["name"].casefold())
    _write(folder, rows)
    return cleaned


def remove_sub(root: Optional[Path], sub_id: str) -> None:
    folder = _root(root)
    ident = str(sub_id or "").strip()
    rows = [row for row in load_subs(folder) if row["id"] != ident]
    _write(folder, rows)


def coi_flag(expires: object, today: Optional[date] = None) -> str:
    """past, soon, or blank. Blank expiry is not a warning. Soon is 30 days."""
    text = _date_text(expires, "the COI date")
    if not text:
        return ""
    day = date.fromisoformat(text)
    clock = today if isinstance(today, date) and not isinstance(today, datetime) else date.today()
    if isinstance(today, datetime):
        clock = today.date()
    if day < clock:
        return "past"
    if day <= clock + timedelta(days=COI_SOON_DAYS):
        return "soon"
    return ""


def review_subs(
    rows: list[dict] | None,
    *,
    year: int,
    today: Optional[date] = None,
) -> dict:
    """Warnings plus the existing 1099 summary. This does not write a file."""
    clock = today if isinstance(today, date) and not isinstance(today, datetime) else date.today()
    if isinstance(today, datetime):
        clock = today.date()
    year_n = int(year)
    show_paid = year_n >= finance_year()
    payments: list[dict] = []
    for row in rows or []:
        if not isinstance(row, dict) or not show_paid:
            continue
        amount = ""
        paid = row.get("paid") if isinstance(row.get("paid"), dict) else {}
        amount = str(paid.get(str(year_n)) or paid.get(year_n) or "")
        if amount in {"", "0.00"}:
            continue
        payments.append({
            "payee": row.get("name") or "",
            "date": f"{year_n:04d}-12-31",
            "method": "check",
            "amount": amount,
            "w9": row.get("w9") or "",
        })
    if show_paid:
        try:
            summary = year_end_tax.nec_summary(payments, year_n)
        except year_end_tax.YearEndTaxError as exc:
            summary = {"rows": [], "flags": [str(exc)], "none": True}
    else:
        summary = {"rows": [], "flags": [], "none": True}
    by_name = {
        str(item.get("recipient_name") or "").casefold(): item
        for item in summary.get("rows") or []
    }
    listed: list[dict] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        paid = row.get("paid") if isinstance(row.get("paid"), dict) else {}
        amount = str(paid.get(str(year_n)) or "") if show_paid else ""
        nec = by_name.get(str(row.get("name") or "").casefold())
        flag = coi_flag(row.get("coi_expires"), clock)
        warnings: list[str] = []
        if row.get("w9") == "no":
            warnings.append("W-9 is not on file.")
        if flag == "past":
            warnings.append("COI is past due.")
        elif flag == "soon":
            warnings.append(f"COI expires within {COI_SOON_DAYS} days.")
        needs = str((nec or {}).get("needs_1099") or "no")
        if needs == "yes":
            warnings.append("At or over $600 for a 1099-NEC.")
        listed.append({
            "id": row.get("id") or "",
            "name": row.get("name") or "",
            "w9": row.get("w9") or "",
            "w9_on": row.get("w9_on") or "",
            "coi_expires": row.get("coi_expires") or "",
            "year_paid": amount,
            "needs_1099": needs,
            "warnings": warnings,
        })
    return {
        "rows": listed,
        "flags": list(summary.get("flags") or []),
        "soon_days": COI_SOON_DAYS,
        "threshold": f"{year_end_tax.NEC_THRESHOLD:.2f}",
    }
