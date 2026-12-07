"""Year-end paper trail for TurboTax Self-Employed.

Reads a copy of the GnuCash book and the mileage log. Writes nothing to the
book. Ed types the numbers into TurboTax himself. Nothing is filed or sent.

The page stays off until TRT_YEAR_END_TAX is turned on. Nothing is filed
or sent.
"""

from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import tempfile
from decimal import Decimal
from html import unescape
from pathlib import Path
from urllib.parse import quote

import schedule_c
from finance_start import finance_year
from money import money

FIRST_YEAR = finance_year()
NEC_THRESHOLD = Decimal("600.00")
HOME_OFFICE_RATE = Decimal("5")
HOME_OFFICE_CAP = Decimal("300")
FILING_LINE = "Not for filing. Nothing is filed or sent."
PAGE_CAPTION = "Year-end numbers for TurboTax. Nothing is filed or sent."
NOT_READY_LINE = "Answer the open lines and clear the flags before you type these numbers in."
OPEN_LINES_TITLE = "Open lines"
MAPPING_PATH = Path(__file__).resolve().with_name("year_end_mapping.csv")

_LIVE_NAME = re.compile(r"TRT-\d{4}\.gnucash\Z", re.IGNORECASE)
_SETTING_KEYS = (
    "materials",
    "home_office_sqft",
    "phone_amount",
    "software_amount",
    "software_line",
    "insurance",
    "personal_purchases",
    "received_1099",
    "statement_interest",
)
_CARD_METHODS = frozenset({"card", "credit", "credit card", "credit-card", "debit", "debit card"})
_CLEAR_METHODS = frozenset({
    "cash",
    "check",
    "ach",
    "venmo",
    "zelle",
    "cash_app",
    "apple_cash",
    "wallet",
})
_FEE_METHODS = frozenset({"check", "cash", "ach", "other"})
_IRIS_COLUMNS = (
    "recipient_name",
    "tin_type",
    "tin_last4",
    "address",
    "box1_amount",
    "needs_1099",
    "missing_tin",
)
_LINE_NAMES = {
    "1": "Gross receipts",
    "4": "Cost of goods sold",
    "8": "Advertising",
    "9": "Car and truck expenses",
    "10": "Commissions and fees",
    "11": "Contract labor",
    "15": "Insurance",
    "16b": "Interest",
    "18": "Office expense",
    "20a": "Rent or lease of equipment",
    "22": "Supplies",
    "23": "Taxes and licenses",
    "24b": "Deductible meals",
    "25": "Utilities",
    "27a": "Other expenses",
    "30": "Business use of home",
    "38": "Part III purchases",
}
_LINE_ORDER = (
    "1", "4", "8", "9", "10", "11", "15", "16b", "18", "20a", "22", "23", "24b", "25", "27a", "30", "38",
)
_ACCOUNT_BLOCK = re.compile(r"<gnc:account\b[^>]*>(.*?)</gnc:account>", re.S)
_TX_BLOCK = re.compile(r"<gnc:transaction\b[^>]*>(.*?)</gnc:transaction>", re.S)
_SPLIT_BLOCK = re.compile(r"<trn:split\b[^>]*>(.*?)</trn:split>", re.S)
_ACT_NAME = re.compile(r"<act:name>([^<]*)</act:name>")
_ACT_ID = re.compile(r'<act:id type="guid">([^<]+)</act:id>')
_ACT_TYPE = re.compile(r"<act:type>([^<]*)</act:type>")
_ACT_CODE = re.compile(r"<act:code>([^<]*)</act:code>")
_ACT_PARENT = re.compile(r'<act:parent type="guid">([^<]+)</act:parent>')
_POSTED = re.compile(r"<trn:date-posted>.*?<ts:date>([^<]+)</ts:date>", re.S)
_TX_DESC = re.compile(r"<trn:description>([^<]*)</trn:description>")
_SPLIT_VALUE = re.compile(r"<split:value>([^<]+)</split:value>")
_SPLIT_ACCT = re.compile(r'<split:account type="guid">([^<]+)</split:account>')
_SPLIT_MEMO = re.compile(r"<split:memo>([^<]*)</split:memo>")
_AGENCY = (
    ("IRS", ("irs", "internal revenue")),
    ("Philadelphia", ("philadelphia", "phila")),
    ("Pennsylvania", ("pennsylvania",)),
)
_PA_WORD = re.compile(r"\bpa\b", re.IGNORECASE)


class YearEndTaxError(Exception):
    """The summary could not be built. Nothing was written to the book."""


def year_end_enabled() -> bool:
    """The year-end page stays off until the shop turns it on.

 Set TRT_YEAR_END_TAX to yes, true, on, or 1 and restart. Anything else,
 including a blank value, leaves the page off.
 """
    import env_switch

    return env_switch.on("TRT_YEAR_END_TAX")


def is_live_gnucash_path(path: Path) -> bool:
    """True for the company book name, TRT-YYYY.gnucash.

 A practice file and the scratch copy do not use that name. The summary
 never opens a live path. It copies the file, then opens the copy.
 """
    return bool(_LIVE_NAME.fullmatch(Path(path).name))


def read_gnucash_xml_copy(source: Path) -> list[dict]:
    """Copy a GnuCash file, then read the copy. XML and SQLite both work.

 The source is not written and is not opened with sqlite3. The copy uses
 a scratch name, so the live TRT-YYYY.gnucash name is never the file
 that gets opened. A SQLite copy is opened read-only.
 """
    source = Path(source)
    if not source.is_file():
        raise YearEndTaxError("The GnuCash book was not found. Nothing was written.")
    before = _fingerprint(source)
    with tempfile.TemporaryDirectory(prefix="sched-c-book-") as folder:
        dest = Path(folder) / "book-copy.gnucash"
        if is_live_gnucash_path(dest):
            raise YearEndTaxError("Refusing to write the live GnuCash book.")
        _copy_book(source, dest)
        if _fingerprint(source) != before:
            raise YearEndTaxError("The book changed while it was copied. Nothing was written to it.")
        return _read_copy(dest)


def clean_settings(raw: dict | None) -> dict:
    """Blank means Ed has not answered. Unknown values stay blank too."""
    incoming = raw if isinstance(raw, dict) else {}
    out = {key: "" for key in _SETTING_KEYS}
    materials = str(incoming.get("materials") or "").strip().casefold()
    if materials in {"cogs", "part iii", "part 3"}:
        out["materials"] = "cogs"
    elif materials in {"supplies", "line 22", "22"}:
        out["materials"] = "supplies"
    sqft = _positive(incoming.get("home_office_sqft"))
    if sqft is not None:
        out["home_office_sqft"] = f"{sqft:.2f}"
    for key in ("phone_amount", "software_amount", "statement_interest"):
        got = _setting_money(incoming.get(key))
        if got is not None:
            out[key] = f"{got:.2f}"
    software_line = str(incoming.get("software_line") or "").strip().casefold()
    if software_line in {"27a", "18"}:
        out["software_line"] = software_line
    insurance = str(incoming.get("insurance") or "").strip().casefold()
    if insurance in {"liability", "truck"}:
        out["insurance"] = insurance
    for key in ("personal_purchases", "received_1099"):
        value = str(incoming.get(key) or "").strip().casefold()
        if value in {"yes", "no"}:
            out[key] = value
    return out


def settings_path() -> Path:
    raw = os.environ.get("TRT_YEAR_END_SETTINGS", "").strip()
    if raw:
        return Path(raw)
    import mileage_log as ml

    return ml.MILEAGE_PATH.parent / "year-end-settings.json"


def load_settings(path: Path | None = None) -> dict:
    target = Path(path) if path is not None else settings_path()
    if not target.is_file():
        return clean_settings({})
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise YearEndTaxError("The year-end answers could not be read. Nothing was written.") from exc
    if not isinstance(raw, dict):
        raise YearEndTaxError("The year-end answers could not be read. Nothing was written.")
    return clean_settings(raw)


def settings_file_allowed(path: Path) -> bool:
    """True only for year-end-settings.json, or a name ending in.year-end-settings.json."""
    name = Path(path).name.casefold()
    return name == "year-end-settings.json" or name.endswith(".year-end-settings.json")


def save_settings(settings: dict, path: Path | None = None) -> None:
    """Save Ed's answers. Only the year-end answers file may be written."""
    target = Path(path) if path is not None else settings_path()
    if not settings_file_allowed(target):
        raise YearEndTaxError("Year-end answers can only be saved in year-end-settings.json.")
    cleaned = clean_settings(settings)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(cleaned, indent=2) + "\n", encoding="utf-8")


_EMPTY_BOOK = "The book file is empty. These lines were not filled from it."
_UNREADABLE_BOOK = "The book could not be read. These lines were not filled from it."
_NO_TRANSACTIONS = "The book has no transactions. These lines were not filled from it."


def live_book_path(root: Path, year: int) -> Path | None:
    """The current-year book. _SYSTEM/gnucash wins over the books folder."""
    year_n = int(year)
    name = f"TRT-{year_n}.gnucash"
    folder = Path(root)
    system = folder / "_SYSTEM" / "gnucash" / name
    if system.is_file():
        return system
    top = folder / name
    if top.is_file():
        return top
    return None


def backup_book_paths(root: Path, year: int) -> list[Path]:
    """Other GnuCash files. Not used when the current-year book is present."""
    folder = Path(root)
    live = live_book_path(folder, year)
    found: list[Path] = []
    for base in (folder, folder / "_SYSTEM" / "gnucash"):
        if not base.is_dir():
            continue
        for path in sorted(base.iterdir()):
            if not path.is_file() or path == live:
                continue
            low = path.name.casefold()
            if low.endswith(".gnucash") or low.endswith(".gnucash.xml"):
                found.append(path)
    return found


def _usable_book(path: Path) -> tuple[Path | None, str]:
    """The path when a temp copy has transactions. A note when it does not."""
    try:
        size = path.stat().st_size
    except OSError:
        return None, _UNREADABLE_BOOK
    if size == 0:
        return None, _EMPTY_BOOK
    try:
        splits = read_gnucash_xml_copy(path)
    except YearEndTaxError as exc:
        text = str(exc)
        if "changed while it was copied" in text:
            return None, text
        return None, _UNREADABLE_BOOK
    except Exception:
        return None, _UNREADABLE_BOOK
    if not splits:
        return None, _NO_TRANSACTIONS
    return path, ""


def choose_book(root: Path, year: int) -> tuple[Path | None, str]:
    """One book to read, plus a note when a file was there but cannot be used.

 The current-year file under _SYSTEM/gnucash wins. The same name in the
 books folder is used only when that file is absent. A backup is used
 only when neither file is there. An empty file and a book with no
 transactions are not used, and a backup is not a substitute for them.
 """
    folder = Path(root)
    if not folder.is_dir():
        return None, ""
    try:
        year_n = int(year)
    except (TypeError, ValueError):
        return None, ""
    live = live_book_path(folder, year_n)
    if live is not None:
        return _usable_book(live)
    note = ""
    for path in backup_book_paths(folder, year_n):
        chosen, one = _usable_book(path)
        if chosen is not None:
            return chosen, ""
        note = note or one
    return None, note


def find_books(root: Path, year: int) -> list[Path]:
    """The one company book to read for that year. Empty when none is usable."""
    _year(year)
    path, _note = choose_book(root, year)
    return [path] if path is not None else []


def nec_summary(payments: list[dict] | None, year: int) -> dict:
    """1099-NEC payees. Card payments are left out. $N and up is flagged.

 A missing TIN is flagged. The full TIN is not returned.
 """
    year_n = _year(year)
    grouped: dict[str, dict] = {}
    for item in payments or []:
        if not isinstance(item, dict):
            continue
        name = " ".join(str(item.get("legal_name") or item.get("payee") or "").split())
        if not name:
            continue
        key = name.casefold()
        slot = grouped.setdefault(key, {
            "recipient_name": name,
            "tin_type": " ".join(str(item.get("tin_type") or "").split()),
            "tin_last4": "",
            "address": " ".join(str(item.get("address") or "").split()),
            "included": Decimal("0.00"),
            "excluded_card": Decimal("0.00"),
            "unclassified": Decimal("0.00"),
            "missing_tin": False,
            "saw": False,
        })
        last4 = _tin_last4(item.get("tin"))
        if last4:
            slot["tin_last4"] = last4
        else:
            slot["missing_tin"] = True
        if str(item.get("w9") or "").strip().casefold() in {"n", "no", "false"} and not last4:
            slot["missing_tin"] = True
        day = str(item.get("date") or "")[:10]
        if day and not day.startswith(f"{year_n:04d}-"):
            continue
        if not day:
            slot["unclassified"] += _pay_amount(item)
            slot["saw"] = True
            continue
        method = str(item.get("method") or "").strip().casefold()
        amount = _pay_amount(item)
        slot["saw"] = True
        if method in _CARD_METHODS or "paypal" in method:
            slot["excluded_card"] += amount
        elif method in _CLEAR_METHODS:
            slot["included"] += amount
        else:
            slot["unclassified"] += amount
    rows = []
    flags = []
    for slot in sorted(grouped.values(), key=lambda row: row["recipient_name"].casefold()):
        if not slot["saw"]:
            continue
        included = money(slot["included"]) or Decimal("0.00")
        needs = included >= NEC_THRESHOLD
        missing = bool(slot["missing_tin"])
        row = {
            "recipient_name": slot["recipient_name"],
            "tin_type": slot["tin_type"],
            "tin_last4": slot["tin_last4"],
            "address": slot["address"],
            "box1_amount": f"{included:.2f}",
            "needs_1099": "yes" if needs else "no",
            "missing_tin": "yes" if missing else "no",
            "excluded_card": f"{(money(slot['excluded_card']) or Decimal('0.00')):.2f}",
            "unclassified": f"{(money(slot['unclassified']) or Decimal('0.00')):.2f}",
        }
        rows.append(row)
        if needs and missing:
            flags.append(f"{slot['recipient_name']} is at or over $600 and the TIN is missing.")
        elif missing and included > 0:
            flags.append(f"{slot['recipient_name']} is missing a TIN.")
        if slot["unclassified"] > 0:
            flags.append(
                f"{slot['recipient_name']} has a payment with no method or no date. It is not in box 1."
            )
    return {
        "columns": list(_IRIS_COLUMNS),
        "rows": rows,
        "flags": flags,
        "none": not rows,
        "note": "None. No subcontractor payments this year." if not rows else "",
    }


def summarize(
    year: int,
    book: Path,
    *,
    settings: dict | None = None,
    subs: list[dict] | None = None,
    books_root: Path | None = None,
    mapping: Path | None = None,
) -> dict:
    """Build the year-end summary. Copies the book, then reads only the copy."""
    year_n = _year(year)
    source = Path(book)
    if not source.is_file():
        raise YearEndTaxError("The GnuCash book was not found. Nothing was written.")
    before = _fingerprint(source)
    answers = clean_settings(settings)
    rules = _load_mapping(Path(mapping) if mapping else MAPPING_PATH)
    with tempfile.TemporaryDirectory(prefix="year-end-") as folder:
        dest = Path(folder) / "book-copy.gnucash"
        _copy_book(source, dest)
        copied = hashlib.sha256(dest.read_bytes()).hexdigest()
        if copied != before[0]:
            raise YearEndTaxError("The book changed while it was copied. Nothing was written to it.")
        after = _fingerprint(source)
        if after != before:
            raise YearEndTaxError("The book changed while it was copied. Nothing was written to it.")
        splits = _read_copy(dest)
    if not splits:
        raise YearEndTaxError(_NO_TRANSACTIONS)
    year_splits = [row for row in splits if str(row["date"]).startswith(f"{year_n:04d}-")]
    summary = _assemble(year_n, year_splits, answers, rules, subs or [], books_root)
    summary["book_sha256"] = before[0]
    summary["book_mtime_ns"] = before[1]
    summary["sample"] = True
    summary["read_only"] = True
    summary["watermark"] = FILING_LINE
    return summary


def summary_csv(summary: dict) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    span = summary.get("date_span") or "no posted activity"
    writer.writerow((
        f"# {FILING_LINE} sha256 {summary.get('book_sha256', '')} {summary.get('year')} {span}",
    ))
    writer.writerow(("section", "name", "line", "amount", "status", "note"))
    for row in summary.get("accounts") or []:
        writer.writerow(("account", row["account"], row["line"], row["amount"], row["status"], row["note"]))
    for row in summary.get("lines") or []:
        writer.writerow(("schedule_c", row["name"], row["line"], row["amount"], row["status"], row["detail"]))
    for row in summary.get("needs_ed") or []:
        writer.writerow(("needs_ed", row["label"], row["key"], row["amount"], row["state"], row["detail"]))
    for row in summary.get("vehicles") or []:
        writer.writerow((
            "vehicle",
            row["name"],
            "9",
            row.get("deduction") or "",
            row.get("miles_status") or "",
            _vehicle_note(row),
        ))
    for row in summary.get("estimated_tax") or []:
        writer.writerow(("estimated_tax", row["agency"], "", row["amount"], "separate", row["note"]))
    if summary.get("other_draws"):
        writer.writerow((
            "estimated_tax",
            "Other owner draws",
            "",
            summary["other_draws"],
            "separate",
            "Not a deduction.",
        ))
    nec = summary.get("form_1099_nec") or {}
    writer.writerow(("1099_columns",) + _IRIS_COLUMNS)
    if nec.get("none"):
        writer.writerow(("1099nec", "None", "", "", "", "", nec.get("note") or ""))
    for row in nec.get("rows") or []:
        writer.writerow(("1099nec",) + tuple(row.get(column, "") for column in _IRIS_COLUMNS))
    tie = summary.get("tie_out") or {}
    writer.writerow(("tie_out", "book_income", "1", tie.get("book_income", ""), "", ""))
    writer.writerow(("tie_out", "book_expense", "", tie.get("book_expense", ""), "", ""))
    writer.writerow(("tie_out", "listed_income", "1", tie.get("listed_income", ""), "", ""))
    writer.writerow(("tie_out", "listed_expense", "", tie.get("listed_expense", ""), "", ""))
    writer.writerow(("tie_out", "difference", "", tie.get("difference", ""), tie.get("status", ""), ""))
    for flag in summary.get("flags") or []:
        writer.writerow(("flag", flag, "UNMAPPED" if "not mapped" in flag else "", "", "FLAG", flag))
    return buf.getvalue()


def summary_csv_bytes(summary: dict) -> bytes:
    return ("\ufeff" + summary_csv(summary)).encode("utf-8")


def summary_pdf(summary: dict) -> bytes:
    """One or two pages. Nothing is filed or sent."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    styles = getSampleStyleSheet()
    body = styles["BodyText"].clone("year_end_body")
    body.fontSize = 8
    body.leading = 10
    small = styles["BodyText"].clone("year_end_small")
    small.fontSize = 7.5
    small.leading = 9
    heading = styles["Heading3"].clone("year_end_heading")
    heading.fontSize = 11
    heading.leading = 13
    heading.textColor = colors.HexColor("#6b1d1d")
    label = styles["Heading4"].clone("year_end_label")
    label.fontSize = 9
    label.leading = 11

    def para(text: str, style=body):
        safe = (
            str(text or "")
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
        )
        return Paragraph(safe, style)

    story = [
        para(FILING_LINE, heading),
        para(
            f"The Remediation Tech, {summary.get('year')} Schedule C summary "
            "for TurboTax Self-Employed.",
            label,
        ),
        para(
            "You type these numbers in yourself. Nothing is filed or sent. "
            f"Book {str(summary.get('book_sha256') or '')[:16]}. "
            f"{summary.get('date_span') or 'No posted activity in this year.'}"
        ),
        Spacer(1, 6),
    ]
    if summary.get("ready"):
        story.append(para(f"Net profit to review: ${summary.get('net') or ''}."))
    else:
        story.append(para(NOT_READY_LINE + " Blank amounts are blank on purpose."))
    tie = summary.get("tie_out") or {}
    story.append(para(
        f"Book income ${tie.get('book_income') or ''}. "
        f"Book expenses ${tie.get('book_expense') or ''}. "
        f"Tie-out difference ${tie.get('difference') or ''}."
    ))
    story.append(Spacer(1, 6))
    header = ["Line", "What to type", "Amount", "Note"]
    data = [header]
    for row in summary.get("lines") or []:
        if not row.get("amount") and not row.get("detail"):
            continue
        data.append([
            row["line"],
            para(row["name"], small),
            row["amount"] or "",
            para(_short(row.get("detail") or ""), small),
        ])
    table = Table(data, colWidths=[36, 130, 58, 292])
    table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, 0), "Times-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 7.5),
        ("BACKGROUND", (0, 0), (-1, 0), colors.Color(0.9, 0.9, 0.9)),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.Color(0.6, 0.6, 0.6)),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ALIGN", (2, 1), (2, -1), "RIGHT"),
        ("LEFTPADDING", (0, 0), (-1, -1), 3),
        ("RIGHTPADDING", (0, 0), (-1, -1), 3),
        ("TOPPADDING", (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
    ]))
    story.append(table)
    story.append(Spacer(1, 8))
    story.append(para(OPEN_LINES_TITLE, label))
    for row in summary.get("needs_ed") or []:
        amount = f" Book amount ${row['amount']}." if row.get("amount") else ""
        story.append(para(f"{row['label']}.{amount} {row['detail']}", small))
    story.append(Spacer(1, 6))
    story.append(para("Vehicle", label))
    if summary.get("vehicles"):
        for row in summary["vehicles"]:
            story.append(para(_vehicle_note(row), small))
    else:
        story.append(para(summary.get("mileage_note") or "No business miles in the log.", small))
    story.append(para(summary.get("mileage_note") or "", small))
    story.append(Spacer(1, 6))
    story.append(para("Estimated tax payments", label))
    story.append(para("These are not expenses. Type them in the estimated-tax section.", small))
    if summary.get("estimated_tax"):
        for row in summary["estimated_tax"]:
            story.append(para(f"{row['agency']}: ${row['amount']}", small))
    else:
        story.append(para("None found in owner draws.", small))
    if summary.get("other_draws"):
        story.append(para(
            f"Other owner draws ${summary['other_draws']}. Not a deduction.",
            small,
        ))
    story.append(Spacer(1, 6))
    story.append(para("1099-NEC subcontractors", label))
    nec = summary.get("form_1099_nec") or {}
    if nec.get("none"):
        story.append(para(nec.get("note") or "None.", small))
    else:
        for row in nec.get("rows") or []:
            tin = "TIN missing" if row["missing_tin"] == "yes" else f"TIN ending {row['tin_last4'] or 'missing'}"
            story.append(para(
                f"{row['recipient_name']}: box 1 ${row['box1_amount']}. "
                f"{'At or over $600. ' if row['needs_1099'] == 'yes' else ''}"
                f"{tin}. Card payments are not in this box.",
                small,
            ))
    for flag in summary.get("flags") or []:
        story.append(para(f"Flag: {flag}", small))
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=letter,
        leftMargin=36,
        rightMargin=36,
        topMargin=36,
        bottomMargin=36,
        title=f"TRT {summary.get('year')} Schedule C",
    )
    doc.build(story, onFirstPage=_stamp, onLaterPages=_stamp)
    return buf.getvalue()


def _stamp(canvas, _doc) -> None:
    canvas.saveState()
    canvas.setFillColorRGB(0.4, 0.1, 0.1)
    canvas.setFont("Times-Roman", 8)
    canvas.drawString(36, 20, FILING_LINE)
    canvas.restoreState()


def _assemble(year: int, splits: list[dict], settings: dict, rules: list[dict], subs: list, books_root) -> dict:
    grouped: dict[tuple[str, str], dict] = {}
    dates: list[str] = []
    draws: list[dict] = []
    month_in = {month: Decimal("0.00") for month in range(1, 13)}
    month_out = {month: Decimal("0.00") for month in range(1, 13)}
    for row in splits:
        kind = row["account_type"]
        if kind not in {"INCOME", "EXPENSE", "EQUITY"}:
            continue
        day = str(row["date"])[:10]
        dates.append(day)
        if kind == "EQUITY":
            if "owner draws" in row["account"].casefold():
                draws.append(row)
            continue
        key = (row["account"], kind)
        slot = grouped.setdefault(key, {
            "account": row["account"],
            "type": kind,
            "splits": [],
            "amount": Decimal("0.00"),
            "account_code": "",
            "months": {},
        })
        shown = _display_amount(kind, row["amount"])
        slot["splits"].append({**row, "shown": shown})
        slot["amount"] += shown
        code = str(row.get("account_code") or "").strip()
        if code and not slot["account_code"]:
            slot["account_code"] = code
        month = _month_number(day)
        if month:
            slot["months"][month] = slot["months"].get(month, Decimal("0.00")) + shown
            if kind == "INCOME":
                month_in[month] += shown
            else:
                month_out[month] += shown
    accounts = []
    by_account_month = []
    lines: dict[str, dict] = {}
    needs: dict[str, dict] = {}
    flags: list[str] = []
    book_income = Decimal("0.00")
    book_expense = Decimal("0.00")
    for key in sorted(grouped, key=lambda item: item[0].casefold()):
        slot = grouped[key]
        if slot["type"] == "INCOME":
            book_income += slot["amount"]
        else:
            book_expense += slot["amount"]
        rule = _lookup(slot["account"], rules)
        pieces, account_line, status, note = _pieces(slot, rule, settings, needs, flags)
        piece_sum = sum((piece["amount"] for piece in pieces), Decimal("0.00"))
        if money(piece_sum) != money(slot["amount"]):
            flags.append(f"{slot['account']} does not add up inside the summary.")
            status = "FLAG"
        for piece in pieces:
            if piece["kind"] == "deductible" and piece["line"]:
                _add_line(lines, piece["line"], piece["amount"], piece["note"])
        accounts.append({
            "account": slot["account"],
            "line": account_line,
            "amount": _q(slot["amount"]),
            "status": status,
            "note": note,
        })
        if int(year) >= 2026:
            for month_n in sorted(slot["months"]):
                month_total = money(slot["months"][month_n])
                if month_total is None or month_total == 0:
                    continue
                by_account_month.append({
                    "account": slot["account"],
                    "account_code": slot["account_code"],
                    "month": f"{int(year):04d}-{month_n:02d}",
                    "total": _q(month_total),
                    "line": account_line,
                })
    _apply_mileage(year, lines, flags)
    _apply_interest(year, settings, lines, needs)
    _apply_home_office(settings, lines, needs)
    _apply_questions(settings, needs)
    fees = _credit_card_fees(books_root, year)
    if fees["amount"]:
        _add_line(lines, "10", Decimal(fees["amount"]), fees["detail"])
    elif fees["detail"]:
        _add_line(lines, "10", None, fees["detail"])
    flags.extend(fees["flags"])
    nec = nec_summary(subs, year)
    subs_total = _subs_book_total(grouped)
    if subs_total > 0 and nec["none"]:
        flags.append("Subcontractor payments are in the book and the 1099 list is empty.")
    flags.extend(nec["flags"])
    line_rows = _line_rows(lines)
    listed_income = sum((_dec(row["amount"]) for row in accounts if _account_type(grouped, row["account"]) == "INCOME"), Decimal("0.00"))
    listed_expense = sum((_dec(row["amount"]) for row in accounts if _account_type(grouped, row["account"]) == "EXPENSE"), Decimal("0.00"))
    difference = money((listed_income + listed_expense) - (book_income + book_expense)) or Decimal("0.00")
    if difference != 0:
        flags.append("Totals do not tie to the book.")
    unmapped = [row["account"] for row in accounts if row["line"] == "UNMAPPED"]
    for name in unmapped:
        flags.append(f"{name} is not mapped. It is not in other expenses.")
    estimated, other_draws = _estimated_tax(draws)
    ready = not flags and not any(row["state"] == "needs_ed" for row in needs.values())
    expense_ready = sum(
        (_dec(row["amount"]) for row in line_rows if row["line"] != "1" and row["line"] != "38" and row["amount"]),
        Decimal("0.00"),
    )
    gross = _line_amount(lines, "1")
    net = ""
    if ready and gross is not None:
        net = _q((gross - expense_ready))
    return {
        "year": year,
        "date_span": _span(dates),
        "accounts": accounts,
        "by_account_month": by_account_month,
        "lines": line_rows,
        "needs_ed": (
            [needs[key] for key in _needs_order() if key in needs]
            + [needs[key] for key in needs if key not in _needs_order()]
        ),
        "flags": flags,
        "vehicles": _vehicle_rows(year),
        "mileage_note": _mileage_note(year),
        "estimated_tax": estimated,
        "other_draws": _q(other_draws) if other_draws else "",
        "form_1099_nec": nec,
        "tie_out": {
            "book_income": _q(book_income),
            "book_expense": _q(book_expense),
            "listed_income": _q(listed_income),
            "listed_expense": _q(listed_expense),
            "difference": _q(difference),
            "status": "ok" if difference == 0 and not unmapped else "FLAG",
        },
        "by_month": [
            {
                "month": f"{int(year):04d}-{month:02d}",
                "in": _q(month_in[month]),
                "out": _q(month_out[month]),
            }
            for month in range(1, 13)
        ],
        "ready": ready,
        "net": net,
        "gross_receipts": _q(gross) if gross is not None else "",
    }


def _pieces(slot: dict, rule: dict | None, settings: dict, needs: dict, flags: list[str]):
    if rule is None:
        return (
            [{"kind": "unmapped", "line": "", "amount": slot["amount"], "note": "Not mapped."}],
            "UNMAPPED",
            "FLAG",
            "Not mapped. This amount is not in other expenses.",
        )
    treatment = rule["treatment"]
    note = rule["note"]
    if treatment == "receipt":
        return ([{"kind": "deductible", "line": "1", "amount": slot["amount"], "note": note}], "1", "ok", note)
    if treatment == "exclude":
        return ([{"kind": "exclude", "line": "", "amount": slot["amount"], "note": note}], "EXCLUDE", "ok", note)
    if treatment == "expense":
        return (
            [{"kind": "deductible", "line": rule["line"], "amount": slot["amount"], "note": note}],
            rule["line"],
            "ok",
            note,
        )
    if treatment == "truck":
        return ([{"kind": "exclude", "line": "", "amount": slot["amount"], "note": note}], "EXCLUDE", "ok", note)
    if treatment == "dump":
        return (
            [{"kind": "deductible", "line": "9", "amount": slot["amount"], "note": note}],
            "9",
            "ok",
            note,
        )
    if treatment == "tolls":
        return (
            [{"kind": "deductible", "line": "9", "amount": slot["amount"], "note": note}],
            "9",
            "ok",
            note,
        )
    if treatment == "subs":
        return (
            [{"kind": "deductible", "line": "11", "amount": slot["amount"], "note": note}],
            "11",
            "ok",
            note,
        )
    if treatment == "interest":
        return (
            [{"kind": "reference", "line": "", "amount": slot["amount"], "note": note}],
            "16b",
            "ok",
            note,
        )
    if treatment == "meals":
        half = money(slot["amount"] / Decimal("2")) or Decimal("0.00")
        rest = money(slot["amount"] - half) or Decimal("0.00")
        return (
            [
                {"kind": "deductible", "line": "24b", "amount": half, "note": note},
                {"kind": "exclude", "line": "", "amount": rest, "note": "The other half of meals is not deducted."},
            ],
            "24b",
            "ok",
            note,
        )
    if treatment == "insurance":
        return _insurance_pieces(slot, settings, needs, note)
    if treatment == "materials":
        return _materials_pieces(slot, settings, needs, note)
    if treatment == "phone":
        return _phone_pieces(slot, settings, needs, note)
    if treatment == "utilities":
        return _utility_pieces(slot, needs, note)
    if treatment == "needs":
        _set_need(needs, _needs_key(slot["account"]), slot["account"], "needs_ed", slot["amount"], note)
        return (
            [{"kind": "needs", "line": "", "amount": slot["amount"], "note": note}],
            "NEEDS ED",
            "NEEDS ED",
            note,
        )
    return (
        [{"kind": "unmapped", "line": "", "amount": slot["amount"], "note": "The mapping for this account is not usable."}],
        "UNMAPPED",
        "FLAG",
        "The mapping for this account is not usable.",
    )


def _insurance_pieces(slot, settings, needs, note):
    choice = settings.get("insurance") or ""
    if choice == "liability":
        _set_need(
            needs, "insurance", "Insurance", "answered", None,
            "You said this is business liability insurance. It is on line 15.",
        )
        return (
            [{"kind": "deductible", "line": "15", "amount": slot["amount"], "note": "Business liability insurance."}],
            "15",
            "ok",
            "Business liability insurance.",
        )
    if choice == "truck":
        _set_need(
            needs, "insurance", "Insurance", "answered", None,
            "You said this is truck insurance. It is not deducted with the standard mileage rate.",
        )
        return (
            [{"kind": "exclude", "line": "", "amount": slot["amount"], "note": "Truck insurance is not deducted again."}],
            "EXCLUDE",
            "ok",
            "Truck insurance is not deducted again.",
        )
    _set_need(needs, "insurance", "Insurance", "needs_ed", slot["amount"], "Choose business liability or truck insurance. " + note)
    return (
        [{"kind": "needs", "line": "", "amount": slot["amount"], "note": note}],
        "NEEDS ED",
        "NEEDS ED",
        "Choose business liability or truck insurance.",
    )


def _materials_pieces(slot, settings, needs, note):
    choice = settings.get("materials") or ""
    if choice == "cogs":
        _set_need(
            needs, "materials", "Materials", "answered", None,
            "You put materials on Part III. Line 4 matches those purchases. No inventory is entered.",
        )
        return (
            [{"kind": "deductible", "line": "38", "amount": slot["amount"], "note": "Part III purchases. No inventory."}],
            "38",
            "ok",
            "Part III. Line 4 is the same purchases because inventory is not entered.",
        )
    if choice == "supplies":
        _set_need(needs, "materials", "Materials", "answered", None, "You put materials on line 22, supplies.")
        return (
            [{"kind": "deductible", "line": "22", "amount": slot["amount"], "note": "Materials on line 22."}],
            "22",
            "ok",
            "Materials on line 22.",
        )
    _set_need(needs, "materials", "Materials", "needs_ed", slot["amount"], "Choose Part III, or line 22 supplies. " + note)
    return (
        [{"kind": "needs", "line": "", "amount": slot["amount"], "note": note}],
        "NEEDS ED",
        "NEEDS ED",
        "Choose Part III, or line 22 supplies.",
    )


def _phone_pieces(slot, settings, needs, note):
    star = Decimal("0.00")
    rest = Decimal("0.00")
    for split in slot["splits"]:
        if _is_starlink(split):
            star += split["shown"]
        else:
            rest += split["shown"]
    pieces = []
    if star:
        pieces.append({
            "kind": "deductible",
            "line": "25",
            "amount": star,
            "note": "Internet service is 95% business. This is the amount already in the book.",
        })
    if rest == 0 and not any(not _is_starlink(split) for split in slot["splits"]):
        _set_need(
            needs, "phone_software", "Phone and software", "clear", None,
            "No phone or software amount besides Internet service.",
        )
        line = "25" if star else "NEEDS ED"
        status = "ok" if star else "ok"
        return pieces, line, status, note
    assigned = _phone_assignment(rest, settings)
    if assigned is None:
        if settings.get("phone_amount") or settings.get("software_amount") or settings.get("software_line"):
            detail = (
                f"Those amounts do not add up to the Phone / software total of {_q(rest)}. "
                "Nothing was assigned."
            )
        else:
            detail = "Enter how much is the phone, and how much is software and apps. " + note
        _set_need(needs, "phone_software", "Phone and software", "needs_ed", rest, detail)
        pieces.append({"kind": "needs", "line": "", "amount": rest, "note": detail})
        return pieces, "NEEDS ED", "NEEDS ED", detail
    phone_amount, software_amount, software_line, detail = assigned
    if phone_amount:
        pieces.append({"kind": "deductible", "line": "25", "amount": phone_amount, "note": "Phone, from the split you entered."})
    if software_amount:
        pieces.append({
            "kind": "deductible",
            "line": software_line,
            "amount": software_amount,
            "note": "Software and apps, from the split you entered.",
        })
    if not phone_amount and not software_amount:
        pieces.append({"kind": "exclude", "line": "", "amount": rest, "note": detail})
    _set_need(needs, "phone_software", "Phone and software", "answered", None, detail)
    return pieces, software_line if software_amount else "25", "ok", detail


def _utility_pieces(slot, needs, note):
    star = Decimal("0.00")
    personal = Decimal("0.00")
    leftover = Decimal("0.00")
    for split in slot["splits"]:
        if _is_starlink(split):
            star += split["shown"]
        elif _personal_utility(split):
            personal += split["shown"]
        else:
            leftover += split["shown"]
    pieces = []
    notes = []
    if star:
        pieces.append({
            "kind": "deductible",
            "line": "25",
            "amount": star,
            "note": "Internet service is 95% business. This is the amount already in the book.",
        })
        notes.append("Internet service uses the book amount.")
    if personal:
        pieces.append({
            "kind": "exclude",
            "line": "",
            "amount": personal,
            "note": "PECO and water are personal. They are not split and not deducted.",
        })
        notes.append("PECO and water are personal.")
    if leftover:
        pieces.append({"kind": "needs", "line": "", "amount": leftover, "note": note})
        _set_need(
            needs, "utilities_left", "Utilities still in the book", "needs_ed", leftover,
            "This utilities amount is not Internet service, PECO, or water.",
        )
        notes.append("Some utilities still need an answer.")
    status = "NEEDS ED" if leftover else "ok"
    line = "NEEDS ED" if leftover and not star else ("25" if star else "EXCLUDE")
    return pieces, line, status, " ".join(notes) or note


def _phone_assignment(pool: Decimal, settings: dict):
    if settings.get("phone_amount") == "" or settings.get("software_amount") == "" or not settings.get("software_line"):
        return None
    phone_amount = _dec(settings["phone_amount"])
    software_amount = _dec(settings["software_amount"])
    if money(phone_amount + software_amount) != money(pool):
        return None
    line = "18" if settings["software_line"] == "18" else "27a"
    detail = "You split the phone and the software. "
    if line == "18":
        detail += "Software is on line 18."
    else:
        detail += "Software is on line 27a."
    return phone_amount, software_amount, line, detail


def _apply_mileage(year: int, lines: dict, flags: list[str]) -> None:
    _rows, deduction, note = schedule_c.vehicles(year)
    standard = _standard_miles(year)
    has_extra = "9" in lines and lines["9"].get("amount")
    if standard > 0 and not deduction:
        flags.append(note or "The IRS standard mileage rate is not in the mileage log, so line 9 stays blank.")
        if has_extra:
            lines["9"]["blank"] = True
            lines["9"]["notes"].insert(0, "Line 9 is not ready until the mileage rate is in the log.")
        return
    if deduction:
        _add_line(lines, "9", Decimal(deduction), note or "Standard mileage from the mileage log.")
    elif not has_extra:
        _add_line(lines, "9", None, note or "No standard-mileage deduction in the log.")


def _apply_interest(year: int, settings: dict, lines: dict, needs: dict) -> None:
    raw = settings.get("statement_interest") or ""
    if not raw or Decimal(raw) == 0:
        if raw:
            _set_need(
                needs, "statement_interest", "Truck loan interest", "answered", None,
                "You entered no interest on the year-end statement, so line 16b stays blank.",
            )
            _add_line(lines, "16b", None, "No interest on the year-end statement.")
            return
        _set_need(
            needs, "statement_interest", "Truck loan interest", "needs_ed", None,
            "Type the interest from the year-end ExampleCU statement. "
            "The business percent is applied only when the odometer readings make an exact year.",
        )
        _add_line(lines, "16b", None, "Year-end statement interest is still blank. The booked amount is not the deduction.")
        return
    amount, detail = schedule_c.interest_share(Decimal(raw), year)
    detail = f"{detail} From the year-end statement.".strip()
    if not amount:
        _set_need(needs, "statement_interest", "Truck loan interest", "needs_ed", None, detail)
        _add_line(lines, "16b", None, detail)
        return
    _set_need(needs, "statement_interest", "Truck loan interest", "answered", None, detail)
    _add_line(lines, "16b", Decimal(amount), detail)


def _apply_home_office(settings: dict, lines: dict, needs: dict) -> None:
    raw = settings.get("home_office_sqft") or ""
    if not raw:
        _set_need(
            needs, "home_office", "Home office square feet", "needs_ed", None,
            "Enter square feet for the simplified method. Utilities stay personal.",
        )
        _add_line(lines, "30", None, "Home office square feet are still blank. Simplified method.")
        return
    sqft = Decimal(raw)
    used = sqft if sqft <= HOME_OFFICE_CAP else HOME_OFFICE_CAP
    deduction = money(used * HOME_OFFICE_RATE) or Decimal("0.00")
    detail = f"Simplified method, ${HOME_OFFICE_RATE} a square foot, {used:.0f} square feet."
    if sqft > HOME_OFFICE_CAP:
        detail += f" You entered {sqft:.0f}. The simplified method stops at {HOME_OFFICE_CAP:.0f}."
    _set_need(needs, "home_office", "Home office square feet", "answered", None, detail)
    _add_line(lines, "30", deduction, detail)


def _apply_questions(settings: dict, needs: dict) -> None:
    personal = settings.get("personal_purchases") or ""
    if personal == "yes":
        _set_need(
            needs, "personal_purchases", "Business purchases paid personally", "answered", None,
            "You said some business purchases were paid personally. List them before you file. This summary does not guess the amount.",
        )
    elif personal == "no":
        _set_need(
            needs, "personal_purchases", "Business purchases paid personally", "answered", None,
            "You said no business purchases were paid personally.",
        )
    else:
        _set_need(
            needs, "personal_purchases", "Business purchases paid personally", "needs_ed", None,
            "Were any business purchases paid personally?",
        )
    received = settings.get("received_1099") or ""
    if received == "yes":
        _set_need(
            needs, "received_1099", "1099-NEC or 1099-K received", "answered", None,
            "You said a 1099-NEC or 1099-K came in. Match it to gross receipts before filing. This summary does not guess the form or the amount.",
        )
    elif received == "no":
        _set_need(
            needs, "received_1099", "1099-NEC or 1099-K received", "answered", None,
            "You said TRT got no 1099-NEC and no 1099-K.",
        )
    else:
        _set_need(
            needs, "received_1099", "1099-NEC or 1099-K received", "needs_ed", None,
            "Did TRT get a 1099-NEC or a 1099-K that has to match gross receipts?",
        )
    if "insurance" not in needs:
        choice = settings.get("insurance") or ""
        if choice == "liability":
            _set_need(
                needs, "insurance", "Insurance", "answered", None,
                "You said insurance is business liability. No insurance activity this year, so no amount is entered.",
            )
        elif choice == "truck":
            _set_need(
                needs, "insurance", "Insurance", "answered", None,
                "You said insurance is truck insurance. No insurance activity this year, so no amount is entered.",
            )
        else:
            _set_need(
                needs, "insurance", "Insurance", "needs_ed", None,
                "Choose business liability or truck insurance.",
            )
    if "materials" not in needs:
        choice = settings.get("materials") or ""
        if choice == "cogs":
            detail = "You chose Part III. No materials activity this year, so no amount is entered."
            state = "answered"
        elif choice == "supplies":
            detail = "You chose line 22. No materials activity this year, so no amount is entered."
            state = "answered"
        else:
            detail = "Choose materials as Part III, or as supplies on line 22."
            state = "needs_ed"
        _set_need(needs, "materials", "Materials", state, None, detail)
    if "phone_software" not in needs:
        _set_need(
            needs, "phone_software", "Phone and software", "clear", None,
            "No phone or software activity in the book this year.",
        )


def _materials_line4(lines: dict) -> None:
    """Copy Part III purchases onto line 4 without adding them twice inside one account."""
    part = lines.get("38")
    if not part or part.get("blank"):
        return
    _add_line(lines, "4", part["amount"], "Part III total. Beginning and ending inventory are not entered.")


def _credit_card_fees(root, year: int) -> dict:
    if root is None or not Path(root).is_dir():
        return {"amount": "", "detail": "The invoice book was not read.", "flags": []}
    rows = schedule_c.invoice_rows(Path(root))
    if rows is None:
        return {"amount": "", "detail": "The invoice book was not read.", "flags": []}
    total = Decimal("0.00")
    saw = False
    flags = []
    prefix = f"{int(year):04d}"
    for row in rows:
        if str(row.get("status") or "").strip().casefold() == "void":
            continue
        payments = row.get("payments") or []
        items = payments if isinstance(payments, list) and payments else [row]
        for item in items:
            if not isinstance(item, dict):
                continue
            day = str(item.get("paid_date") or item.get("date") or "")
            if not day.startswith(prefix):
                continue
            method = str(item.get("method") or item.get("paid_method") or "").strip().casefold()
            present, cost = _fee_cost(item)
            if method == "card":
                if not present:
                    flags.append("A credit-card payment has no fee amount, so it is not on line 10.")
                    continue
                saw = True
                total += cost
            elif method in _FEE_METHODS or method in {"debit", "debit card"}:
                continue
            elif present and cost != 0:
                flags.append("A payment fee has no card or bank method, so it is not on line 10.")
    if not saw:
        return {
            "amount": "",
            "detail": "No credit-card fee in the invoice book. Debit, ACH, and check have no fee.",
            "flags": flags,
        }
    return {
        "amount": _q(total),
        "detail": "Credit-card processing cost. Debit, ACH, and check have no fee.",
        "flags": flags,
    }


def _estimated_tax(draws: list[dict]) -> tuple[list[dict], Decimal]:
    totals = {"IRS": Decimal("0.00"), "Pennsylvania": Decimal("0.00"), "Philadelphia": Decimal("0.00")}
    other = Decimal("0.00")
    for row in draws:
        shown = money(row["amount"]) or Decimal("0.00")
        if shown <= 0:
            continue
        agency = _agency(row.get("description") or "", row.get("memo") or "")
        if agency:
            totals[agency] += shown
        else:
            other += shown
    rows = []
    for agency in ("IRS", "Pennsylvania", "Philadelphia"):
        if totals[agency] > 0:
            rows.append({
                "agency": agency,
                "amount": _q(totals[agency]),
                "note": "Estimated tax payment. Not an expense.",
            })
    return rows, other


def _agency(description: str, memo: str) -> str:
    text = f"{description} {memo}".casefold()
    for name, words in _AGENCY:
        if any(word in text for word in words):
            return name
    if _PA_WORD.search(text):
        return "Pennsylvania"
    return ""


def _vehicle_rows(year: int) -> list[dict]:
    rows, _deduction, _note = schedule_c.vehicles(year)
    return rows


def _mileage_note(year: int) -> str:
    _rows, _deduction, note = schedule_c.vehicles(year)
    return note or "Standard mileage comes from the mileage log. The Main truck uses that rate. The Second truck is actual cost on dump runs."


def _standard_miles(year: int) -> Decimal:
    rows, _deduction, _note = schedule_c.vehicles(year)
    total = Decimal("0")
    for row in rows:
        if row.get("method") == "standard":
            try:
                total += Decimal(str(row.get("business_miles") or "0"))
            except (ArithmeticError, ValueError):
                continue
    return total


def _load_mapping(path: Path) -> list[dict]:
    if not path.is_file():
        raise YearEndTaxError("The Schedule C mapping is missing. Nothing was written.")
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise YearEndTaxError("The Schedule C mapping could not be read. Nothing was written.") from exc
    rows = []
    for raw in csv.DictReader(io.StringIO(text)):
        match = str(raw.get("match") or "").strip()
        if not match:
            continue
        rows.append({
            "match": match,
            "kind": str(raw.get("kind") or "").strip().casefold(),
            "line": str(raw.get("line") or "").strip(),
            "label": str(raw.get("label") or "").strip(),
            "treatment": str(raw.get("treatment") or "").strip().casefold(),
            "note": " ".join(str(raw.get("note") or "").split()),
        })
    if not rows:
        raise YearEndTaxError("The Schedule C mapping is empty. Nothing was written.")
    return rows


def _lookup(account: str, rules: list[dict]) -> dict | None:
    for rule in rules:
        if rule["kind"] == "exact" and account == rule["match"]:
            return rule
    for rule in rules:
        if rule["kind"] == "prefix" and account.startswith(rule["match"]):
            return rule
    return None


def _copy_book(source: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, dest)
    for suffix in ("-wal", "-shm"):
        extra = Path(str(source) + suffix)
        if extra.is_file():
            shutil.copyfile(extra, Path(str(dest) + suffix))


def _read_copy(path: Path) -> list[dict]:
    if is_live_gnucash_path(path):
        raise YearEndTaxError("Refusing to open the live GnuCash book. A copy is required.")
    data = path.read_bytes()
    if data.startswith(b"SQLite format 3"):
        return _read_sqlite(path)
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    if data.startswith(b"<?xml") or b"<gnc-v2" in data[:400] or b"<gnc:book" in data[:800]:
        return _read_xml(data.decode("utf-8"))
    raise YearEndTaxError("This book is not a GnuCash file the summary can read.")


def _connect(path: Path) -> sqlite3.Connection:
    if is_live_gnucash_path(path):
        raise YearEndTaxError("Refusing to open the live GnuCash book. A copy is required.")
    uri = "file:" + quote(path.resolve().as_posix(), safe="/") + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.execute("PRAGMA query_only = ON")
    return conn


def _read_sqlite(path: Path) -> list[dict]:
    conn = _connect(path)
    try:
        columns = {
            str(row[1] or "")
            for row in conn.execute("PRAGMA table_info(accounts)")
        }
        account_sql = "SELECT guid, name, account_type, parent_guid"
        if "code" in columns:
            account_sql += ", code"
        account_sql += " FROM accounts"
        accounts = conn.execute(account_sql).fetchall()
        txs = conn.execute("SELECT guid, post_date, description FROM transactions").fetchall()
        splits = conn.execute(
            "SELECT tx_guid, account_guid, value_num, value_denom, memo FROM splits"
        ).fetchall()
    finally:
        conn.close()
    nodes = {}
    for row in accounts:
        nodes[row[0]] = {
            "name": row[1] or "",
            "type": row[2] or "",
            "parent": row[3] or "",
            "code": str(row[4] or "").strip() if "code" in columns else "",
        }
    full, types = _account_names(nodes)
    posted = {row[0]: (str(row[1] or "")[:10], str(row[2] or "")) for row in txs}
    out = []
    for tx_guid, account_guid, num, den, memo in splits:
        if account_guid not in full:
            raise YearEndTaxError("A split points at an account the book does not list.")
        day, description = posted.get(tx_guid, ("", ""))
        if not day:
            raise YearEndTaxError("A transaction has no post date.")
        out.append({
            "account": full[account_guid],
            "account_type": types[account_guid],
            "account_code": nodes[account_guid].get("code") or "",
            "date": day,
            "description": description,
            "memo": str(memo or ""),
            "amount": _ratio(num, den),
        })
    return out


def _read_xml(text: str) -> list[dict]:
    nodes = {}
    for block in _ACCOUNT_BLOCK.findall(text or ""):
        name = _ACT_NAME.search(block)
        guid = _ACT_ID.search(block)
        if not name or not guid:
            continue
        parent = _ACT_PARENT.search(block)
        kind = _ACT_TYPE.search(block)
        code = _ACT_CODE.search(block)
        nodes[guid.group(1)] = {
            "name": unescape(name.group(1)),
            "type": kind.group(1) if kind else "",
            "parent": parent.group(1) if parent else "",
            "code": unescape(code.group(1)).strip() if code else "",
        }
    full, types = _account_names(nodes)
    out = []
    for block in _TX_BLOCK.findall(text or ""):
        posted = _POSTED.search(block)
        if not posted:
            raise YearEndTaxError("A transaction has no post date.")
        day = posted.group(1).strip()[:10]
        desc = _TX_DESC.search(block)
        description = unescape(desc.group(1)) if desc else ""
        for split in _SPLIT_BLOCK.findall(block):
            account = _SPLIT_ACCT.search(split)
            value = _SPLIT_VALUE.search(split)
            if not account or not value:
                continue
            guid = account.group(1)
            if guid not in full:
                raise YearEndTaxError("A split points at an account the book does not list.")
            memo = _SPLIT_MEMO.search(split)
            left, _, right = value.group(1).partition("/")
            out.append({
                "account": full[guid],
                "account_type": types[guid],
                "account_code": nodes[guid].get("code") or "",
                "date": day,
                "description": description,
                "memo": unescape(memo.group(1)) if memo else "",
                "amount": _ratio(left, right or "1"),
            })
    return out


def _account_names(nodes: dict) -> tuple[dict[str, str], dict[str, str]]:
    full: dict[str, str] = {}
    types: dict[str, str] = {}

    def walk(guid: str, seen: set[str]) -> str:
        if guid in full:
            return full[guid]
        if guid in seen or guid not in nodes:
            return ""
        row = nodes[guid]
        parent = row["parent"]
        if not parent or parent not in nodes:
            name = row["name"]
        else:
            parent_full = walk(parent, seen | {guid})
            if not parent_full or parent_full == "Root Account":
                name = row["name"]
            else:
                name = f"{parent_full}:{row['name']}"
        full[guid] = name
        types[guid] = row["type"]
        return name

    for guid in nodes:
        walk(guid, set())
    return full, types


def _add_line(lines: dict, line: str, amount: Decimal | None, note: str) -> None:
    slot = lines.setdefault(line, {
        "line": line,
        "name": _LINE_NAMES.get(line, line),
        "amount": Decimal("0.00"),
        "blank": True,
        "notes": [],
    })
    if amount is not None:
        slot["amount"] += amount
        slot["blank"] = False
    if note and note not in slot["notes"]:
        slot["notes"].append(note)


def _line_rows(lines: dict) -> list[dict]:
    _materials_line4(lines)
    rows = []
    seen = set()
    for line in list(_LINE_ORDER) + [key for key in lines if key not in _LINE_ORDER]:
        if line in seen or line not in lines:
            continue
        seen.add(line)
        slot = lines[line]
        # Line 38 is Part III detail. Line 4 carries it into the net, once.
        amount = "" if slot["blank"] else _q(slot["amount"])
        if line == "4" and not slot["blank"]:
            amount = _q(slot["amount"])
        rows.append({
            "line": line,
            "name": slot["name"],
            "amount": amount,
            "status": "ok" if amount else "blank",
            "detail": " ".join(slot["notes"]),
        })
    return rows


def _line_amount(lines: dict, line: str) -> Decimal | None:
    slot = lines.get(line)
    if not slot or slot.get("blank"):
        return None
    return slot["amount"]


def _set_need(needs: dict, key: str, label: str, state: str, amount: Decimal | None, detail: str) -> None:
    needs[key] = {
        "key": key,
        "label": label,
        "state": state,
        "amount": _q(amount) if amount not in (None, Decimal("0.00")) else "",
        "detail": " ".join(detail.split()),
    }


def _needs_order() -> tuple[str, ...]:
    return (
        "home_office",
        "phone_software",
        "insurance",
        "materials",
        "personal_purchases",
        "received_1099",
        "statement_interest",
        "utilities_left",
    )


def _needs_key(account: str) -> str:
    text = account.casefold()
    if "misc" in text:
        return "misc"
    if "office" in text or "storage" in text:
        return "office_storage"
    return "review_" + re.sub(r"[^a-z0-9]+", "_", text).strip("_")


def _is_starlink(split: dict) -> bool:
    return "starlink" in f"{split.get('memo') or ''} {split.get('description') or ''}".casefold()


def _personal_utility(split: dict) -> bool:
    text = f"{split.get('memo') or ''} {split.get('description') or ''}".casefold()
    if "starlink" in text:
        return False
    return "peco" in text or "water" in text or "aqua" in text


def _subs_book_total(grouped: dict) -> Decimal:
    total = Decimal("0.00")
    for (account, _kind), slot in grouped.items():
        if account == "COGS:Subcontractors":
            total += slot["amount"]
    return total


def _account_type(grouped: dict, account: str) -> str:
    for (name, kind) in grouped:
        if name == account:
            return kind
    return ""


def _fee_cost(item: dict) -> tuple[bool, Decimal]:
    present = False
    cost = Decimal("0.00")
    if item.get("stripe_fee") not in (None, ""):
        present = True
        cost = _dec(item.get("stripe_fee"))
    elif item.get("processing_fee") not in (None, ""):
        present = True
        cost = _dec(item.get("processing_fee"))
    elif item.get("fee") not in (None, ""):
        present = True
        cost = _dec(item.get("fee"))
    return present, cost


def _pay_amount(item: dict) -> Decimal:
    got = money(item.get("amount"))
    if got is None:
        return Decimal("0.00")
    return got


def _month_number(day: str) -> int:
    """Calendar month from YYYY-MM-DD. 0 when the date is not a month."""
    if len(day) < 7:
        return 0
    try:
        month = int(day[5:7])
    except ValueError:
        return 0
    if 1 <= month <= 12:
        return month
    return 0


def _display_amount(account_type: str, stored: Decimal) -> Decimal:
    if account_type == "INCOME":
        shown = money(-stored)
    else:
        shown = money(stored)
    if shown is None:
        raise YearEndTaxError("A split amount could not be read.")
    return shown


def _ratio(num, den) -> Decimal:
    try:
        got = Decimal(str(num).strip()) / Decimal(str(den).strip() or "1")
    except Exception as exc:
        raise YearEndTaxError("A split amount could not be read.") from exc
    shown = money(got)
    if shown is None:
        raise YearEndTaxError("A split amount could not be read.")
    return shown


def _fingerprint(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return digest, path.stat().st_mtime_ns


def _year(year: int) -> int:
    try:
        year_n = int(year)
    except (TypeError, ValueError) as exc:
        raise YearEndTaxError("Enter a 4-digit year.") from exc
    if year_n < FIRST_YEAR or year_n > 2100:
        raise YearEndTaxError("This summary starts with 2026.")
    return year_n


def _positive(value: object) -> Decimal | None:
    got = money(value)
    if got is None or got <= 0:
        return None
    return got


def _setting_money(value: object) -> Decimal | None:
    if value is None:
        return None
    text = str(value).strip()
    if text == "":
        return None
    got = money(text)
    if got is None or got < 0:
        return None
    if got == 0:
        return Decimal("0.00")
    return got


def _dec(value: object) -> Decimal:
    got = money(value)
    if got is None:
        return Decimal("0.00")
    return got


def _q(value: Decimal | None) -> str:
    if value is None:
        return ""
    got = money(value)
    if got is None:
        return ""
    return f"{got:.2f}"


def _span(dates: list[str]) -> str:
    clean = sorted({day for day in dates if day})
    if not clean:
        return ""
    if clean[0] == clean[-1]:
        return clean[0]
    return f"{clean[0]} to {clean[-1]}"


def _short(text: str, limit: int = 180) -> str:
    words = " ".join(str(text or "").split())
    if len(words) <= limit:
        return words
    return words[: limit - 3] + "..."


def _tin_last4(value: object) -> str:
    digits = re.sub(r"\D", "", str(value or ""))
    if len(digits) < 4:
        return ""
    return digits[-4:]


def _vehicle_note(row: dict) -> str:
    status = str(row.get("miles_status") or "")
    label = {
        "exact": "Exact",
        "estimated": "Estimated",
        "missing": "Missing",
        "check": "Check readings",
    }.get(status, status)
    percent = schedule_c.vehicle_percent_label(row.get("business_percent"))
    bits = [
        str(row.get("name") or "Truck"),
        f"{row.get('business_miles') or ''} business miles",
    ]
    if row.get("odometer_miles"):
        bits.append(f"{row['odometer_miles']} odometer miles")
    if percent and percent != schedule_c.vehicle_percent_label(""):
        bits.append(f"business use {percent}")
    if label:
        bits.append(label)
    if row.get("deduction"):
        bits.append(f"standard deduction ${row['deduction']}")
    note = str(row.get("miles_note") or "")
    if note and status != "exact":
        bits.append(note)
    return ". ".join(bit.strip(".") for bit in bits if bit).strip()
