"""Saved estimates in the configured shop books folder. An external drive is a clone if plugged in.

Two files stay two files. Estimate xlsx stays in estimates/. Invoice xlsx is new
under invoices/. App lists drop old open/lost rows; files on disk are not deleted.
"""

from __future__ import annotations

import os
import re
import traceback
import zipfile
from datetime import date, datetime, timedelta
from io import BytesIO
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from openpyxl import load_workbook

import export_pdf
from money import money as _cents
from job_books import (
    SPECIAL_KEYS,
    _NOT_INNER,
    JobBooksError,
    books_root,
    last_name_from_customer,
    save_books_xlsx,
    sheet_labor_total,
)

OPEN_VISIBLE = timedelta(days=183)  # ~6 months from last open/save
LOST_VISIBLE = timedelta(days=90)
RECENT = timedelta(days=90)
# Writable estimate statuses. Legacy sidecar value "invoiced" aliases to "won".
STATUSES = ("open", "won", "lost", "closed")
ACCEPTED_HOWS = ("signed PDF", "email", "text", "verbal")
STATUS_LABELS = {
    "open": "Open",
    "won": "Won",
    "lost": "Didn't get",
    "closed": "Closed",
    "void": "Void",
}
# Lead source on estimate sidecar (Jobs filter / Estimator). Free text also OK.
# Google stays so older jobs stay readable. New jobs can pick the split.
LEAD_SOURCES = (
    "referral",
    "repeat",
    "Angi",
    "Nextdoor",
    "HD Pro",
    "Yelp",
    "Google Ads",
    "Local Services",
    "Google LSA",
    "Google Business Profile",
    "Facebook",
    "Instagram",
    "YouTube",
    "Google",
    "other",
)
_LEAD_ALIASES = {
    "hd pro": "HD Pro",
    "home depot pro": "HD Pro",
    "yelp": "Yelp",
    "google ads": "Google Ads",
    "local services": "Local Services",
    "local service ads": "Local Services",
    "lsa": "Local Services",
    "google lsa": "Google LSA",
    "google business profile": "Google Business Profile",
    "google business": "Google Business Profile",
    "gbp": "Google Business Profile",
    "facebook": "Facebook",
    "instagram": "Instagram",
    "youtube": "YouTube",
}
# Pipeline column. Status stays the source of truth for won / lost / closed.
STAGES = ("lead", "walkthrough", "quoted", "sent", "won", "lost", "closed")
PIPELINE_STAGES = ("lead", "walkthrough", "quoted", "sent")
STAGE_LABELS = {
    "lead": "Lead",
    "walkthrough": "Walkthrough",
    "quoted": "Quoted",
    "sent": "Sent",
    "won": "Won",
    "lost": "Didn't get",
    "closed": "Closed",
}


def normalize_status(status: object) -> str:
    """Canonical estimate status. Legacy ``invoiced`` → ``won``."""
    text = str(status or "").strip().casefold()
    if text == "invoiced":
        return "won"
    if text == "void":
        return "void"
    if text in STATUSES:
        return text
    return "open"


def status_label(status: object) -> str:
    return STATUS_LABELS.get(normalize_status(status), "Open")


def board_counts_v2() -> bool:
    """Today and Jobs count switch. Off until TRT_BOARD_COUNTS_V2 is on.

 yes, true, on, or 1 turn it on. Unset leaves the old counts and labels.
 """
    import env_switch

    return env_switch.on("TRT_BOARD_COUNTS_V2")


def display_status_label(status: object) -> str:
    """Card label. Won reads as In progress when the board switch is on.

 The stored status stays won. Menus keep status_label, which still says Won.
 """
    canon = normalize_status(status)
    if board_counts_v2() and canon == "won":
        return "In progress"
    return status_label(canon)


def effective_job_status(status: object, *, books_closed: bool = False) -> str:
    """QS-79 (ET review of 6686c12): the status the one word reads. A job the books closed (close.txt status=closed and
 nothing still open on it, as after a payoff auto-close) reads closed even when the saved status is still won or open.
 Read side only: the saved status is not written."""
    return "closed" if books_closed else normalize_status(status)


def job_status_word(status: object, *, books_closed: bool = False) -> str:
    """QS-79 (T&D pass 3, Nov 23, 2026): the one status word for a job.

 The source of truth is the saved estimate status, which the desk Jobs Status select writes. The desk card's
 status word, the Status select's options and the phone Jobs word all read this, so they never disagree. Won reads
 as In progress when the board switch is on (display_status_label). Money (paid in books, nothing owed) is shown on
 its own lines, never as the status word. books_closed: see effective_job_status.
 """
    return display_status_label(effective_job_status(status, books_closed=books_closed))


def job_status_menu() -> list[tuple[str, str]]:
    """(stored status, word) for the Status select, in menu order."""
    return [(canon, job_status_word(canon)) for canon in STATUSES]


def display_stage_label(stage: object, *, status: object = None) -> str:
    """Stage name on a card or column. A won job reads as In progress when the switch is on."""
    if status is not None and board_counts_v2() and normalize_status(status) == "won":
        return "In progress"
    key = normalize_stage(stage)
    if board_counts_v2() and key == "won":
        return "In progress"
    return stage_label(stage)


def normalize_lead_source(value: object) -> str:
    """Canonical lead_source string. Empty → \"\"."""
    text = " ".join(str(value or "").split())
    if not text:
        return ""
    low = text.casefold()
    aliased = _LEAD_ALIASES.get(low)
    if aliased:
        return aliased
    for known in LEAD_SOURCES:
        if known.casefold() == low:
            return known
    return text


def parse_follow_up_on(value: object) -> Optional[date]:
    """Parse ``YYYY-MM-DD`` follow-up date from sidecar / UI. Empty → None."""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def is_follow_up_due(value: object, *, today: Optional[date] = None) -> bool:
    """True when follow_up_on is today or overdue. No date → not due."""
    due = parse_follow_up_on(value)
    if due is None:
        return False
    return due <= (today or date.today())


def is_follow_up_overdue(value: object, *, today: Optional[date] = None) -> bool:
    due = parse_follow_up_on(value)
    if due is None:
        return False
    return due < (today or date.today())


def normalize_stage(value: object) -> str:
    text = str(value or "").strip().casefold()
    if text in {"didn't get", "didnt get", "didn’t get"}:
        return "lost"
    if text in STAGES:
        return text
    return ""


def stage_label(stage: object) -> str:
    key = normalize_stage(stage)
    return STAGE_LABELS.get(key, "Quoted")


def stage_from_snapshot(snap: dict | None) -> str:
    """Effective stage. Won/lost/closed follow status. No stage + open reads as quoted."""
    snap = snap if isinstance(snap, dict) else {}
    status = normalize_status(snap.get("status"))
    if status in {"won", "lost", "closed"}:
        return status
    raw = normalize_stage(snap.get("stage"))
    if raw in PIPELINE_STAGES:
        return raw
    return "quoted"


def _stamp_stage(snap: dict, stage: str, *, when: Optional[date] = None) -> None:
    stage = normalize_stage(stage)
    if stage not in STAGES:
        return
    prev = str(snap.get("stage") or "")
    snap["stage"] = stage
    if prev != stage or not str(snap.get("stage_changed_on") or "").strip():
        snap["stage_changed_on"] = (when or date.today()).isoformat()


def normalize_est_days(value: object) -> int:
    if value in (None, ""):
        return 0
    try:
        n = int(float(value))
    except (TypeError, ValueError):
        return 0
    if n < 0:
        return 0
    return 366 if n > 366 else n


def planned_dates(start_on: object, est_days: object) -> list[date]:
    """Working days from start_on, count est_days, skip Sundays. No reschedule."""
    start = parse_follow_up_on(start_on)
    count = normalize_est_days(est_days)
    if start is None or count <= 0:
        return []
    out: list[date] = []
    day = start
    guard = 0
    while len(out) < count and guard < 400:
        if day.weekday() != 6:
            out.append(day)
        day += timedelta(days=1)
        guard += 1
    return out


def days_in_stage(rec: dict, *, today: Optional[date] = None) -> int:
    today = today or date.today()
    raw = rec.get("stage_changed_on") or rec.get("created_at")
    if isinstance(raw, datetime):
        day = raw.date()
    else:
        day = parse_follow_up_on(raw)
        if day is None:
            text = str(raw or "")[:10]
            try:
                day = date.fromisoformat(text) if text else None
            except ValueError:
                day = None
    if day is None:
        return 0
    return max(0, (today - day).days)


def _ics_text(value: object) -> str:
    text = " ".join(str(value or "").split())
    return (
        text.replace("\\", "\\\\")
        .replace("\n", " ")
        .replace(",", "\\,")
        .replace(";", "\\;")
    )


def build_ics(events: list[dict]) -> str:
    """One calendar file. No Google API and no sync."""
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//The Remediation Tech//Jobs//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
    ]
    stamp = datetime.now().strftime("%Y%m%dT%H%M%SZ")
    for ev in events:
        day = ev.get("day")
        if not isinstance(day, date):
            day = parse_follow_up_on(day)
        if day is None:
            continue
        end = day + timedelta(days=1)
        uid = str(ev.get("uid") or f"trt-{day.isoformat()}@local")
        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:{_ics_text(uid)}",
                f"DTSTAMP:{stamp}",
                f"DTSTART;VALUE=DATE:{day.strftime('%Y%m%d')}",
                f"DTEND;VALUE=DATE:{end.strftime('%Y%m%d')}",
                f"SUMMARY:{_ics_text(ev.get('summary') or 'Job')}",
                "END:VEVENT",
            ]
        )
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


def _job_event_label(rec: dict) -> str:
    who = str(rec.get("customer_name") or rec.get("last_name") or rec.get("job_key") or "Job").strip()
    work = str(rec.get("work") or rec.get("job") or "").strip()
    return f"{who} — {work}" if work else who


def job_calendar_events(
    rec: dict,
    work_dates: list | None = None,
) -> list[dict]:
    """Planned days and actual work days as separate events."""
    label = _job_event_label(rec)
    key = str(rec.get("job_key") or rec.get("xlsx") or "job")
    events: list[dict] = []
    for day in planned_dates(rec.get("start_on"), rec.get("est_days")):
        crew = str(rec.get("crew") or "").strip()
        summary = f"Planned — {label}"
        if crew:
            summary = f"{summary} ({crew})"
        events.append({"day": day, "summary": summary, "uid": f"planned-{key}-{day.isoformat()}@trt"})
    for raw in work_dates or []:
        day = parse_follow_up_on(raw)
        if day is None:
            continue
        events.append(
            {
                "day": day,
                "summary": f"On site — {label}",
                "uid": f"actual-{key}-{day.isoformat()}@trt",
            }
        )
    return events


def job_ics(rec: dict, work_dates: list | None = None) -> str:
    return build_ics(job_calendar_events(rec, work_dates))


def month_ics(
    records: list[dict],
    year: int,
    month: int,
    actual_by_xlsx: dict | None = None,
) -> str:
    actual_by_xlsx = actual_by_xlsx or {}
    events: list[dict] = []
    for rec in records or []:
        key = str(rec.get("xlsx") or "")
        for ev in job_calendar_events(rec, actual_by_xlsx.get(key) or []):
            day = ev.get("day")
            if isinstance(day, date) and day.year == int(year) and day.month == int(month):
                events.append(ev)
    return build_ics(events)


def planned_overlap_days(
    records: list[dict],
    *,
    year: Optional[int] = None,
    month: Optional[int] = None,
) -> dict[date, list[str]]:
    """Days where two jobs are both planned. Display only — dates are not moved."""
    buckets: dict[date, list[str]] = {}
    for rec in records or []:
        label = _job_event_label(rec)
        for day in planned_dates(rec.get("start_on"), rec.get("est_days")):
            if year is not None and day.year != int(year):
                continue
            if month is not None and day.month != int(month):
                continue
            buckets.setdefault(day, []).append(label)
    return {day: names for day, names in buckets.items() if len(names) >= 2}


def normalize_accepted_how(value: object) -> str:
    text = " ".join(str(value or "").split())
    if not text:
        return ""
    for opt in ACCEPTED_HOWS:
        if text.casefold() == opt.casefold():
            return opt
    raise JobBooksError(
        "Accepted how must be signed PDF, email, text, or verbal."
    )


def build_mailto_url(
    *,
    to: str,
    customer_name: str = "",
    job_key: str = "",
    total: object = None,
    pdf_path: str = "",
    quote_number: str = "",
    invoice_number: object = None,
    job: str = "",
) -> str:
    """Build an Ed-clicked ``mailto:`` URL. Empty if no usable email. No send."""
    addr = " ".join(str(to or "").split())
    if not addr or "@" not in addr:
        return ""
    who = " ".join(str(customer_name or "").split()) or str(job_key or "customer").strip()
    key = str(job_key or "").strip()
    job_bit = " ".join(str(job or "").split()) or key or who
    inv = " ".join(str(invoice_number or "").split())
    quote_n = " ".join(str(quote_number or "").split())
    if inv:
        subject = f"Invoice {inv} — {job_bit}"
        kind = f"Invoice {inv}"
    elif quote_n:
        subject = f"Quote {quote_n} — {job_bit}"
        kind = f"Quote {quote_n}"
    elif key:
        subject = f"Estimate — {key}"
        kind = f"Estimate for {key}"
    else:
        subject = f"Estimate — {who}"
        kind = f"Estimate for {who}"
    amount = _cents(total)
    total_txt = f"${amount:,.2f}" if amount is not None else "—"
    first = who.split()[0] if who else ""
    lines = [
        f"Hi {first},".rstrip(),
        "",
        f"{kind} for {job_bit}.",
        f"Total: {total_txt}",
        "",
    ]
    pdf = str(pdf_path or "").strip()
    if pdf:
        lines.append(f"Attach PDF manually (mailto cannot attach): {pdf}")
        lines.append("")
    lines.append("— The Remediation Tech")
    body = "\n".join(lines)
    return f"mailto:{addr}?subject={quote(subject)}&body={quote(body)}"


def estimate_pdf_hint(xlsx_path: Path, snap: Optional[dict] = None) -> str:
    """Sibling PDF path if present; else invoice PDF from snap; else empty."""
    path = Path(xlsx_path)
    sibling = path.with_suffix(".pdf")
    if sibling.is_file():
        return str(sibling)
    snap = snap if isinstance(snap, dict) else {}
    for key in ("invoice_pdf_path", "pdf_path"):
        cand = str(snap.get(key) or "").strip()
        if cand and Path(cand).is_file():
            return cand
    return str(sibling) if sibling else ""


def estimate_pdf_ready(xlsx_path: Path, snap: Optional[dict] = None) -> str:
    """The estimate's PDF only when the file is really there (sibling PDF, else the invoice PDF in the snapshot);
 else "".: estimate_pdf_hint falls back to the sibling path even when no PDF was made (it is what Open PDF
 folder opens), so "PDF ready" and the email's attach line read from this instead."""
    path = Path(xlsx_path).with_suffix(".pdf")
    if path.is_file():
        return str(path)
    snap = snap if isinstance(snap, dict) else {}
    for key in ("invoice_pdf_path", "pdf_path"):
        cand = str(snap.get(key) or "").strip()
        if cand and Path(cand).is_file():
            return cand
    return ""


def _date_today():
    from datetime import date as _date

    return _date.today()


def invoice_pdf_warning(reason: str) -> str:
    """: say what happened. When LibreOffice made the PDF but the fit check refused it, never claim that
 LibreOffice was unavailable or that the conversion failed."""
    if reason == "fit_check":
        return ("PDF made, but it did not pass the layout check (a line or an amount was not found in it), "
                "so it was not kept. Spreadsheet still saved.")
    return "PDF export skipped (LibreOffice unavailable or conversion failed). Spreadsheet still saved."


def _called_from_unittest() -> bool:
    """True inside the fast unittest suite — skip the slow soffice PDF step.

 Mirrors the pattern job_reader.py uses to skip Qwen calls under tests.
 """
    if os.environ.get("SAVED_ESTIMATES_NO_PDF") == "1":
        return True
    for frame in traceback.extract_stack():
        if "unittest" in (frame.filename or "").replace("\\", "/"):
            return True
    return False


def snapshot_path(xlsx_path: Path) -> Path:
    return xlsx_path.with_suffix(".emc.json")


def _now() -> datetime:
    return datetime.now()


def _parse_when(value: object, fallback: datetime) -> datetime:
    text = str(value or "").strip()
    if not text:
        return fallback
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return fallback


def _file_when(path: Path) -> datetime:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime)
    except OSError:
        return _now()


def _skip_xlsx_name(name: str) -> bool:
    return name.startswith("._") or name.startswith("~$") or name.startswith(".~")


def _job_meta_from_xlsx(xlsx_path: Path) -> dict[str, str]:
    est_dir = xlsx_path.parent
    job_dir = est_dir.parent
    if job_dir.parent.name == "jobs":
        return {
            "job_key": job_dir.name,
            "work": "",
            "year": job_dir.parent.parent.name,
        }
    return {
        "job_key": job_dir.parent.name,
        "work": job_dir.name,
        "year": job_dir.parent.parent.parent.name,
    }


def existing_invoices(job_dir: Path) -> list[Path]:
    inv = job_dir / "invoices"
    if not inv.is_dir():
        return []
    return sorted(
        p
        for p in inv.glob("*.xlsx")
        if p.is_file() and not _skip_xlsx_name(p.name)
    )


def read_snapshot(xlsx_path: Path) -> dict:
    path = snapshot_path(xlsx_path)
    if not path.is_file():
        return {}
    try:
        import json

        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def write_snapshot(xlsx_path: Path, payload: dict) -> Path:
    import json

    path = snapshot_path(xlsx_path)
    data = dict(payload)
    data.setdefault("updated_at", _now().isoformat(timespec="seconds"))
    from job_books import atomic_write_text, mirror_to_documents

    atomic_write_text(path, json.dumps(data, indent=2) + "\n")

    mirror_to_documents(path)
    return path


#the sheet prints "Quote number: Q-...", "Valid until:...", "Deposit / payment terms:..." under the customer.
_QUOTE_META_LINE = re.compile(r"(?:quote\s+number|valid\s+until|deposit\s*/\s*payment\s+terms)\s*(?::|$)", re.I)


def parse_estimate_xlsx(xlsx_path: Path) -> dict:
    """Best-effort customer, job, line items, total from our Estimate sheet."""
    out: dict = {
        "customer_name": "",
        "customer_address": "",
        "job": "",
        "items": [],
        "total": None,
    }
    try:
        wb = load_workbook(xlsx_path, data_only=True)
    except Exception:
        return out
    ws = None
    for name in wb.sheetnames:
        low = name.casefold()
        if low == "close" or "takeoff" in low or "shop" in low:
            continue
        ws = wb[name]
        break
    if ws is None:
        return out

    header_row = None
    job_row = None
    customer_row = None
    for r in range(1, (ws.max_row or 1) + 1):
        a = str(ws.cell(r, 1).value or "").strip()
        d = str(ws.cell(r, 4).value or "").strip()
        e = str(ws.cell(r, 5).value or "").strip()
        al = a.casefold().rstrip(":")
        if al == "customer":
            customer_row = r
        elif al in {"job", "scope"}:
            job_row = r
        elif al == "description" and (e.casefold() == "total" or d.casefold() == "total"):
            header_row = r
            break

    if customer_row:
        name = str(ws.cell(customer_row + 1, 1).value or "").strip()
        out["customer_name"] = name
        addr_lines = []
        stop_at = job_row or header_row or (customer_row + 8)
        for r in range(customer_row + 2, stop_at):
            line = str(ws.cell(r, 1).value or "").strip()
            if not line:
                continue
            if line.casefold().rstrip(":") in {"job", "description", "scope"} or _QUOTE_META_LINE.match(line):
                break
            addr_lines.append(line)
        try:
            import directions_link

            cleaned = directions_link.normalize_address("\n".join(addr_lines))
        except Exception:
            cleaned = ""
        #no raw fallback. Phone / email rows alone are not a Site address.
        out["customer_address"] = cleaned
    else:
        a5 = str(ws["A5"].value or "")
        if "—" in a5:
            out["customer_name"] = a5.split("—", 1)[-1].strip()
        elif "-" in a5 and a5.casefold().startswith("estimate"):
            out["customer_name"] = a5.split("-", 1)[-1].strip()

    if job_row:
        out["job"] = str(ws.cell(job_row + 1, 1).value or "").strip()

    items = []
    total = None
    if header_row:
        for r in range(header_row + 1, (ws.max_row or header_row) + 1):
            d = ws.cell(r, 4).value
            e = ws.cell(r, 5).value
            c = ws.cell(r, 3).value
            a = str(ws.cell(r, 1).value or "").strip()
            label_d = str(d or "").strip().casefold()
            label_c = str(c or "").strip().casefold()
            if label_d == "total":
                try:
                    total = round(float(e), 2)
                except (TypeError, ValueError):
                    total = None
                break
            if label_c in {"total", "labor total"} and isinstance(d, (int, float)):
                total = round(float(d), 2)
                break
            if not a or a.casefold() in {"materials", "notes:", "notes", "thank you,"}:
                if a.casefold().startswith("material"):
                    break
                continue
            qty = ws.cell(r, 2).value
            unit_price = ws.cell(r, 3).value
            money_cell = e if e not in (None, "") else d
            try:
                item_total = round(float(money_cell or 0), 2)
            except (TypeError, ValueError):
                item_total = 0.0
            try:
                qty_n = qty if qty not in (None, "") else 1
            except (TypeError, ValueError):
                qty_n = 1
            try:
                up = float(unit_price) if unit_price not in (None, "") else item_total
            except (TypeError, ValueError):
                up = item_total
            items.append(
                {
                    "description": a,
                    "quantity": qty_n,
                    "unit_price": up,
                    "total": item_total,
                }
            )
    out["items"] = items
    if total is None:
        labor = sheet_labor_total(xlsx_path)
        if labor is not None:
            total = labor
        elif items:
            total = round(sum(float(i["total"]) for i in items), 2)
    out["total"] = total
    return out


def workbook_as_invoice(xlsx_bytes: bytes) -> bytes:
    """Copy estimate bytes; customer sheet says Invoice. Shop takeoff unchanged."""
    wb = load_workbook(BytesIO(xlsx_bytes))
    for ws in wb.worksheets:
        low = (ws.title or "").casefold()
        if low == "close" or "takeoff" in low or "shop" in low:
            continue
        if "estimate" in low:
            ws.title = "Invoice"
        # swap the estimate card-fee footer for the invoice wording (exactly one).
        from pricing_engine import CARD_FEE_FOOTER as _CFF, INVOICE_CARD_FEE_FOOTER as _ICFF
        for _row in ws.iter_rows():
            for _cell in _row:
                if isinstance(_cell.value, str) and _cell.value.strip() == _CFF:
                    _cell.value = _ICFF
                elif (
                    isinstance(_cell.value, str)
                    and _cell.value.strip().lower().startswith("valid until:")
                ):
                    _cell.value = None
        for row in ws.iter_rows(min_row=1, max_row=16, max_col=8):
            for cell in row:
                val = cell.value
                if not isinstance(val, str) or "estimat" not in val.lower():
                    continue
                cell.value = (
                    val.replace("ESTIMATE", "INVOICE")
                    .replace("Estimate", "Invoice")
                    .replace("estimate", "invoice")
                )
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


_SHEET_DATE = __import__("re").compile(r"^\s*\d{1,2}/\d{1,2}/\d{4}\s*$")


def final_invoice_date(xlsx_bytes: bytes, day: object) -> bytes:
    """ (Dec 3 2026): a final invoice is a copy of the estimate workbook, so it kept the estimate's printed
 date while its ledger row had the invoice day. Re-stamp the header date cell (E5; E6 on the lab / trial layouts)
 of the invoice sheet with ``day`` (a date or YYYY-MM-DD), written as create_spreadsheet writes it (MM/DD/YYYY).
 Only a cell that already holds a printed date is changed."""
    from datetime import date as _date

    text = str(day or "").strip()[:10]
    try:
        when = day if isinstance(day, _date) else _date.fromisoformat(text)
    except ValueError:
        return xlsx_bytes
    wb = load_workbook(BytesIO(xlsx_bytes))
    changed = False
    for ws in wb.worksheets:
        low = (ws.title or "").casefold()
        if low == "close" or "takeoff" in low or "shop" in low:
            continue
        for ref in ("E5", "E6"):
            value = ws[ref].value
            if isinstance(value, str) and _SHEET_DATE.match(value):
                ws[ref].value = when.strftime("%m/%d/%Y")
                changed = True
    if not changed:
        return xlsx_bytes
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


FINAL_INVOICE_TERMS = "Payment terms: Total due upon completion ({total})."
_DEPOSIT_TERMS_LABEL = "Deposit / payment terms:"


def final_invoice_terms(xlsx_bytes: bytes, total: Optional[float] = None) -> bytes:
    """ (Dec 3 2026): a final invoice made from an estimate does not print the estimate's "Deposit / payment
 terms:..." line. That line becomes "Payment terms: Total due upon completion ($N)." with the total the
 invoice already shows (the value next to its "Total" label), formatted as the sheet formats money. Nothing is
 recomputed and no other cell changes. A sheet with no "Total" value keeps its line as it was.: after a deposit or progress invoice the caller passes the balance due as ``total``."""
    wb = load_workbook(BytesIO(xlsx_bytes))
    changed = False
    for ws in wb.worksheets:
        low = (ws.title or "").casefold()
        if low == "close" or "takeoff" in low or "shop" in low:
            continue
        sheet_total = None
        terms = []
        for row in ws.iter_rows():
            for cell in row:
                val = cell.value
                if not isinstance(val, str):
                    continue
                if val.strip().startswith(_DEPOSIT_TERMS_LABEL):
                    terms.append(cell)
                elif sheet_total is None and val.strip() == "Total":
                    shown = ws.cell(row=cell.row, column=cell.column + 1).value
                    if isinstance(shown, (int, float)) and not isinstance(shown, bool):
                        sheet_total = float(shown)
        shown_total = total if total is not None else sheet_total
        if shown_total is None:
            continue
        for cell in terms:
            cell.value = FINAL_INVOICE_TERMS.format(total=f"${shown_total:,.2f}")
            changed = True
    if not changed:
        return xlsx_bytes
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


# (Dec 3 2026): the final invoice after a deposit or progress invoice bills the balance.
PART_INVOICE_TYPES = ("deposit", "progress")
BALANCE_DUE_LABEL = "Balance due"
LESS_LINE = "Less {kind} #{number} ({amount})"
_MONEY_FORMAT = '"$"#,##0.00'


def _invoice_book_place(xlsx_path: Path, *, root: Optional[Path] = None) -> tuple:
    """(book root, job key, work) where create_invoice_from_estimate files this estimate's invoices: a TEST estimate
 in the TEST-only book under its TEST key, any other in the company book."""
    from test_paths import is_test_label

    import invoice_book as _ib

    rec = hydrate_record(record_from_xlsx(Path(xlsx_path)))
    key = str(rec.get("job_key") or "")
    last = str(rec.get("last_name") or "") or "Customer"
    inner = str(rec.get("work") or "")
    if is_test_label(key, last, str(rec.get("customer_name") or "")):
        return _ib.test_books_root(), _test_invoice_job_key(key, last, str(rec.get("customer_address") or "")), \
            inner or "estimate"
    return root, key, inner


def earlier_part_invoices(xlsx_path: Path, *, root: Optional[Path] = None) -> list[dict]:
    """: this estimate's deposit and progress invoices in the invoice book, oldest first. Void ones are left
 out; open and paid both count. Matched by the job and work folder the invoices were filed under."""
    import invoice_book as _ib

    book_root, key, work = _invoice_book_place(Path(xlsx_path), root=root)
    if not key:
        return []
    rows = []
    for row in list(_ib.read_book(root=book_root).get("rows") or []):
        if str(row.get("type") or "").casefold() not in PART_INVOICE_TYPES:
            continue
        if str(row.get("status") or "").casefold() == "void":
            continue
        if str(row.get("job_key") or "").strip() != key:
            continue
        row_work = str(row.get("work") or "").strip()
        if work and row_work and row_work != work:
            continue
        rows.append(row)
    rows.sort(key=_ib._number_order)
    return rows


def _cents(value: object):
    from decimal import Decimal

    from money import money

    got = money(Decimal(str(value if value not in (None, "") else 0)))
    return got if got is not None else Decimal("0.00")


def final_balance(total: object, parts: list) -> "Decimal":
    """: estimate total less the earlier invoices' amounts, never below $N."""
    from decimal import Decimal

    import invoice_book as _ib

    less = sum((_cents(_ib.invoice_amount(row) or 0) for row in parts), Decimal("0.00"))
    balance = _cents(total) - less
    return balance if balance > 0 else Decimal("0.00")


def saved_deposit_amount(xlsx_path: Path) -> Optional[float]:
    """: the first payment the saved estimate holds (its saved payment sentence, else the one it printed).
 None when it holds none (payment in full, a custom sentence, no sentence)."""
    import estimate_terms

    snap = read_snapshot(Path(xlsx_path))
    terms = str(snap.get("payment_terms") or "").strip()
    if not terms:
        terms = estimate_terms.read_printed_terms(Path(xlsx_path)).get("payment_terms") or ""
    first = estimate_terms.first_payment_amount(terms)
    return None if first is None else float(first)


def invoice_prefill_amount(xlsx_path: Path, inv_type: str, *, root: Optional[Path] = None) -> Optional[float]:
    """: the Amount box's prefill for an invoice of this type made from this estimate.

 final: the estimate total less its non-void deposit and progress invoices (never below $N).
 deposit: the saved first payment; with none, the estimate total (as before).
 progress and any other type: the estimate total (as before). None when the estimate cannot be read."""
    try:
        rec = hydrate_record(record_from_xlsx(Path(xlsx_path)))
    except Exception:
        return None
    total = rec.get("total")
    if total in (None, ""):
        return None
    kind = str(inv_type or "final").strip().casefold()
    if kind == "final":
        return float(final_balance(total, earlier_part_invoices(Path(xlsx_path), root=root)))
    if kind == "deposit":
        saved = saved_deposit_amount(Path(xlsx_path))
        if saved is not None:
            return saved
    return float(_cents(total))


def _insert_rows_after(ws, row: int, count: int) -> None:
    """Room for ``count`` new rows under ``row``: what is below moves down with its merges and row heights."""
    below = [r for r in list(ws.merged_cells.ranges) if r.min_row > row]
    for rng in below:
        ws.unmerge_cells(str(rng))
    heights = {i: ws.row_dimensions[i].height for i in range(row + 1, (ws.max_row or row) + 1)
               if ws.row_dimensions[i].height is not None}
    ws.insert_rows(row + 1, count)
    for i in heights:
        ws.row_dimensions[i].height = None
    for i, h in heights.items():
        ws.row_dimensions[i + count].height = h
    for rng in below:
        ws.merge_cells(start_row=rng.min_row + count, end_row=rng.max_row + count,
                       start_column=rng.min_col, end_column=rng.max_col)


def final_invoice_less_lines(xlsx_bytes: bytes, parts: list) -> tuple[bytes, Optional[float]]:
    """: under the final invoice's Total (the estimate's lines and total stay), one "Less deposit #N ($X)" /
 "Less progress #N ($X)" line per earlier invoice, then "Balance due" and the balance. Returns the workbook and
 the balance; with no earlier invoice the workbook comes back unchanged and the balance is None."""
    from copy import copy

    import invoice_book as _ib

    if not parts:
        return xlsx_bytes, None
    wb = load_workbook(BytesIO(xlsx_bytes))
    balance = None
    for ws in wb.worksheets:
        low = (ws.title or "").casefold()
        if low == "close" or "takeoff" in low or "shop" in low:
            continue
        total_cell = None
        for r in ws.iter_rows():
            for cell in r:
                if isinstance(cell.value, str) and cell.value.strip() == "Total":
                    right = ws.cell(row=cell.row, column=cell.column + 1)
                    if isinstance(right.value, (int, float)) and not isinstance(right.value, bool):
                        total_cell = cell
                        break
            if total_cell is not None:
                break
        if total_cell is None:
            continue
        row, col = total_cell.row, total_cell.column
        amount_cell = ws.cell(row=row, column=col + 1)
        balance = final_balance(amount_cell.value, parts)
        _insert_rows_after(ws, row, len(parts) + 1)
        for i, part in enumerate(parts, start=1):
            amount = _cents(_ib.invoice_amount(part) or 0)
            label = ws.cell(row=row + i, column=col,
                            value=LESS_LINE.format(kind=str(part.get("type") or "").casefold(),
                                                   number=part.get("number"), amount=f"${amount:,.2f}"))
            label.alignment = copy(total_cell.alignment)
            value = ws.cell(row=row + i, column=col + 1, value=float(-amount))
            value.number_format = _MONEY_FORMAT
            value.alignment = copy(amount_cell.alignment)
        last = row + len(parts) + 1
        label = ws.cell(row=last, column=col, value=BALANCE_DUE_LABEL)
        label.font = copy(total_cell.font)
        label.alignment = copy(total_cell.alignment)
        value = ws.cell(row=last, column=col + 1, value=float(balance))
        value.font = copy(amount_cell.font)
        value.number_format = _MONEY_FORMAT
        value.alignment = copy(amount_cell.alignment)
    if balance is None:
        return xlsx_bytes, None
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue(), float(balance)


_EMAIL_CELL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_PHONE_CELL = re.compile(r"^\(?\d{3}\)?[-. ]?\d{3}[-. ]\d{4}$")


def final_invoice_contact(xlsx_bytes: bytes, customer_name: str) -> bytes:
    """ (Ed, Dec 2): the final invoice prints the customer's current email and phone from the customers file,
 not the ones saved on the estimate. A customer not found, or with no email or phone there, keeps the printed
 value. Only the customer block's own email and phone cells change (column A, top rows)."""
    import customer_store

    rec = customer_store.lookup(str(customer_name or "")) or {}
    email = " ".join(str(rec.get("email") or "").split())
    phone = " ".join(str(rec.get("phone") or "").split())
    if not email and not phone:
        return xlsx_bytes
    wb = load_workbook(BytesIO(xlsx_bytes))
    changed = False
    for ws in wb.worksheets:
        low = (ws.title or "").casefold()
        if low == "close" or "takeoff" in low or "shop" in low:
            continue
        for r in ws.iter_rows(min_row=1, max_row=20, max_col=1):
            cell = r[0]
            text = " ".join(str(cell.value or "").split()) if isinstance(cell.value, str) else ""
            if not text:
                continue
            if email and _EMAIL_CELL.match(text) and text != email:
                cell.value = email
                changed = True
            elif phone and _PHONE_CELL.match(text) and text != phone:
                cell.value = phone
                changed = True
    if not changed:
        return xlsx_bytes
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _status_from(snap: dict, has_invoice: bool) -> str:
    raw = str(snap.get("status") or "").strip().casefold()
    if not raw:
        # Invoice success now stores won; bare invoice file without sidecar → won.
        return "won" if has_invoice else "open"
    return normalize_status(raw)


_QUOTE_TERM_KEYS = ("valid_until", "payment_terms")


def _term_text(value: object) -> str:
    text = " ".join(str(value or "").split())
    return "" if text == "(not set)" else text


def saved_quote_terms(snap: dict | None, sheet: dict | None = None) -> dict:
    """Terms already stored for this estimate. Blank does not override.

 The sheet copy wins over the top-level sidecar fields. A missing key
 stays blank so the printed default can fill it once.
 """
    data = snap if isinstance(snap, dict) else {}
    nested = data.get("sheet_data") if isinstance(data.get("sheet_data"), dict) else {}
    chosen = sheet if isinstance(sheet, dict) else nested

    def _pick(key: str) -> str:
        if _term_text(chosen.get(key)):
            return _term_text(chosen.get(key))
        if _term_text(data.get(key)):
            return _term_text(data.get(key))
        if chosen is not nested and _term_text(nested.get(key)):
            return _term_text(nested.get(key))
        return ""

    return {key: _pick(key) for key in _QUOTE_TERM_KEYS}


def fill_blank_terms(sheet: dict | None, xlsx_path) -> dict:
    """Use the sentence already printed on the workbook when the sheet has none.

 A line already on the sheet is left alone. Does not write the file.
 """
    out = dict(sheet or {})
    need_until = not _term_text(out.get("valid_until"))
    need_terms = not _term_text(out.get("payment_terms"))
    if not need_until and not need_terms:
        return out
    import estimate_terms

    printed = estimate_terms.read_printed_terms(xlsx_path)
    if need_until and _term_text(printed.get("valid_until")):
        out["valid_until"] = _term_text(printed.get("valid_until"))
    if need_terms and _term_text(printed.get("payment_terms")):
        out["payment_terms"] = _term_text(printed.get("payment_terms"))
    return out


def _copy_saved_terms(sheet: dict, snap: dict | None) -> dict:
    """Put saved terms on the sheet the desk re-renders. Do not replace a line."""
    out = dict(sheet or {})
    saved = saved_quote_terms(snap, out)
    for key in _QUOTE_TERM_KEYS:
        if not _term_text(out.get(key)) and saved.get(key):
            out[key] = saved[key]
    return out


def _keep_saved_quote_terms(payload: dict, existing: dict, sheet_data: dict | None, xlsx_path: Path) -> None:
    """Keep a saved sentence. Fill a blank from the sheet that was just written.

 A line on the sheet being saved wins. A line already in the sidecar wins
 over a blank. The printed workbook fills only what is still blank.
 Valid until is kept as saved. A custom payment sentence is kept. A sentence the
 payment pick wrote (the 1/3 deposit and its dollar figure) is recomputed from this
 save's total: a later save at a new total never keeps the
 first save's third.
 """
    sheet = dict(sheet_data) if isinstance(sheet_data, dict) else {}
    prior = saved_quote_terms(existing)
    incoming = saved_quote_terms({"sheet_data": sheet}, sheet)
    for key in _QUOTE_TERM_KEYS:
        got = incoming.get(key) or prior.get(key)
        if got:
            payload[key] = got
            if not _term_text(sheet.get(key)):
                sheet[key] = got
    if any(not _term_text(payload.get(key)) for key in _QUOTE_TERM_KEYS):
        import estimate_terms

        printed = estimate_terms.read_printed_terms(xlsx_path)
        for key in _QUOTE_TERM_KEYS:
            if not _term_text(payload.get(key)) and _term_text(printed.get(key)):
                payload[key] = _term_text(printed.get(key))
                if not _term_text(sheet.get(key)):
                    sheet[key] = payload[key]
    _refresh_formula_terms(payload, sheet)
    payload["sheet_data"] = sheet


def _snapshot_total(payload: dict, sheet: dict):
    """This save's total: the sold total, else the sum of the saved lines. None when there is neither."""
    total = payload.get("selected_total")
    if total not in (None, ""):
        return total
    rows = payload.get("selected_items") or sheet.get("items_formula") or []
    try:
        return round(sum(float((row or {}).get("total") or 0) for row in rows if isinstance(row, dict)), 2) if rows else None
    except (TypeError, ValueError):
        return None


def _refresh_formula_terms(payload: dict, sheet: dict) -> None:
    """: a payment sentence the payment pick wrote follows this save's total, top level and sheet_data."""
    import estimate_terms

    terms = _term_text(payload.get("payment_terms"))
    if not terms or not estimate_terms.is_formula_terms(terms):
        return
    total = _snapshot_total(payload, sheet)
    if total is None:
        return
    fresh = estimate_terms.refresh_formula_terms(
        terms,
        total,
        payload.get("selected_items") or sheet.get("items_formula") or [],
        schedule=sheet.get("payment_schedule") or None,
        first_percent=sheet.get("first_payment_percent") or None,
    )
    if fresh:
        payload["payment_terms"] = fresh
        sheet["payment_terms"] = fresh


def _own_invoices(xlsx_path: Path, snap: dict, invoices: list[Path]) -> list[Path]:
    """ every TEST save shares one folder (TEST/estimator), so its
 invoices/ holds other TEST jobs' invoices and a brand-new TEST estimate read "Already invoiced". Outside a job
 folder a TEST estimate counts only the invoice made from it (Estimate_X -> Invoice_X). Real job folders unchanged."""
    if not invoices:
        return invoices
    try:
        from test_paths import is_test_label

        is_test = is_test_label(snap.get("job_key"), snap.get("last_name"), snap.get("customer_name"))
    except Exception:
        is_test = False
    if not is_test:
        return invoices
    try:
        import job_books as _jb

        if _jb.atomic_io.job_dir_for(xlsx_path) is not None:
            return invoices
    except Exception:
        return invoices
    stem = re.sub(r"_v\d+$", "", xlsx_path.stem)
    want = re.sub(r"^Estimate", "Invoice", stem)
    return [p for p in invoices if re.sub(r"_v\d+$", "", p.stem) == want or p.stem.startswith(want + " (")]


def record_from_xlsx(xlsx_path: Path, *, now: Optional[datetime] = None) -> dict:
    now = now or _now()
    meta = _job_meta_from_xlsx(xlsx_path)
    snap = read_snapshot(xlsx_path)
    job_dir = xlsx_path.parent.parent
    invoices = _own_invoices(xlsx_path, snap, existing_invoices(job_dir))
    has_invoice = bool(invoices)
    mtime = _file_when(xlsx_path)
    has_times = any(snap.get(k) for k in ("last_opened_at", "updated_at", "created_at")) or bool(opened_at(xlsx_path))
    created = _parse_when(snap.get("created_at"), mtime)
    updated = _parse_when(snap.get("updated_at"), created)
    #the last-opened time now lives in the opened log; an older stamp in the estimate's own file still counts.
    opened = max(_parse_when(snap.get("last_opened_at"), updated), _parse_when(opened_at(xlsx_path) or None, updated))
    paid_mark = snap.get("last_paid_at")
    paid = _parse_when(paid_mark, opened) if paid_mark else opened
    last_activity = max(created, updated, opened, paid) if (has_times or paid_mark) else mtime
    status = _status_from(snap, has_invoice)
    customer = str(snap.get("customer_name") or "").strip()
    address = str(snap.get("customer_address") or "").strip()
    job = str(snap.get("job") or "").strip()
    items = []
    sheet = snap.get("sheet_data") if isinstance(snap.get("sheet_data"), dict) else {}
    selected = snap.get("selected_items")
    if isinstance(selected, list) and selected:
        items = selected
    elif isinstance(sheet, dict) and sheet.get("items_formula"):
        items = list(sheet.get("items_formula") or [])
    total = snap.get("selected_total")
    if total in (None, ""):
        if sheet.get("avg_formula") not in (None, ""):
            total = sheet.get("avg_formula")
    try:
        total_n = None if total in (None, "") else round(float(total), 2)
    except (TypeError, ValueError):
        total_n = None
    last_name = str(snap.get("last_name") or "").strip() or last_name_from_customer(customer)
    follow_raw = str(snap.get("follow_up_on") or "").strip()
    follow_on = parse_follow_up_on(follow_raw)
    lead = normalize_lead_source(snap.get("lead_source"))
    lost_reason = " ".join(str(snap.get("lost_reason") or "").split())
    rec = {
        "xlsx": xlsx_path,
        "snapshot": snap,
        "job_key": str(snap.get("job_key") or meta["job_key"]),
        "work": str(snap.get("work") or meta["work"]),
        "year": str(snap.get("year") or meta["year"]),
        "last_name": last_name,
        "customer_name": customer,
        "customer_address": address,
        "job": job,
        "items": items,
        "total": total_n,
        "status": status,
        "has_invoice": has_invoice,
        "invoices": invoices,
        "last_activity": last_activity,
        "created_at": created,
        "follow_up_on": follow_on.isoformat() if follow_on else (follow_raw or None),
        "lead_source": lead or None,
        "lost_reason": lost_reason or None,
        "accepted_on": (
            parse_follow_up_on(snap.get("accepted_on")).isoformat()
            if parse_follow_up_on(snap.get("accepted_on"))
            else None
        ),
        "accepted_how": " ".join(str(snap.get("accepted_how") or "").split()) or None,
        "accepted_by": " ".join(str(snap.get("accepted_by") or "").split()) or None,
        "stage": stage_from_snapshot(snap),
        "stage_changed_on": (
            parse_follow_up_on(snap.get("stage_changed_on")).isoformat()
            if parse_follow_up_on(snap.get("stage_changed_on"))
            else None
        ),
        "start_on": (
            parse_follow_up_on(snap.get("start_on")).isoformat()
            if parse_follow_up_on(snap.get("start_on"))
            else None
        ),
        "est_days": normalize_est_days(snap.get("est_days")),
        "crew": " ".join(str(snap.get("crew") or "").split()),
        "customer_phone": " ".join(str(snap.get("customer_phone") or sheet.get("customer_phone") or "").split()),
        "note": " ".join(str(snap.get("note") or "").split()),
        "review_asked_on": (
            parse_follow_up_on(snap.get("review_asked_on")).isoformat()
            if parse_follow_up_on(snap.get("review_asked_on"))
            else None
        ),
        "followup_sent_3_on": (
            parse_follow_up_on(snap.get("followup_sent_3_on")).isoformat()
            if parse_follow_up_on(snap.get("followup_sent_3_on"))
            else None
        ),
        "followup_sent_7_on": (
            parse_follow_up_on(snap.get("followup_sent_7_on")).isoformat()
            if parse_follow_up_on(snap.get("followup_sent_7_on"))
            else None
        ),
        "lead_stub": (not xlsx_path.is_file()) and str(snap.get("kind") or "") == "lead",
        "job_number": str(snap.get("job_number") or "").strip() or None,
        "quote_number": str(snap.get("quote_number") or "").strip() or None,
        "valid_until": saved_quote_terms(snap, sheet).get("valid_until") or None,
        "payment_terms": saved_quote_terms(snap, sheet).get("payment_terms") or None,
        "invoice_number": snap.get("invoice_number"),
        "parsed": False,
    }
    rec["visible"] = _visible(rec, now)
    rec["recent"] = _recent(rec, now)
    rec["label"] = _label(rec)
    return rec


def job_reach(rec: dict) -> dict:
    """Name, phone, and address for a job card.

 Reads the job record, its sidecar, a sibling lead file in the same
 estimates folder, then the customer list. Does not write anything.
 """
    row = rec or {}
    name = " ".join(str(row.get("customer_name") or row.get("last_name") or "").split())
    phone = " ".join(str(row.get("customer_phone") or "").split())
    address = str(row.get("customer_address") or "").strip()
    snap = row.get("snapshot") if isinstance(row.get("snapshot"), dict) else {}
    if not phone:
        phone = " ".join(str(snap.get("customer_phone") or "").split())
    if not address:
        address = str(snap.get("customer_address") or "").strip()
    raw = row.get("xlsx")
    if raw and (not phone or not address):
        folder = Path(raw).parent
        if folder.is_dir():
            import json

            for sidecar in sorted(folder.glob("*.emc.json")):
                try:
                    loaded = json.loads(sidecar.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if not isinstance(loaded, dict):
                    continue
                if not phone:
                    phone = " ".join(str(loaded.get("customer_phone") or "").split())
                if not address:
                    address = str(loaded.get("customer_address") or "").strip()
                if phone and address:
                    break
    if name and (not phone or not address):
        try:
            import customer_store

            stored = customer_store.lookup(name) or {}
        except Exception:
            stored = {}
        if not phone:
            phone = " ".join(str(stored.get("phone") or "").split())
        if not address:
            address = str(stored.get("address") or "").strip()
    return {"name": name, "phone": phone, "address": address}


def hydrate_record(rec: dict) -> dict:
    """Fill customer/job/lines from the xlsx when the sidecar is thin."""
    if rec.get("parsed"):
        return rec
    parsed = parse_estimate_xlsx(rec["xlsx"])
    rec["parsed"] = True
    if not rec.get("customer_name"):
        rec["customer_name"] = parsed.get("customer_name") or ""
    if not rec.get("customer_address"):
        rec["customer_address"] = parsed.get("customer_address") or ""
    if not rec.get("job"):
        rec["job"] = parsed.get("job") or ""
    if not rec.get("items"):
        rec["items"] = parsed.get("items") or []
    if rec.get("total") is None:
        rec["total"] = parsed.get("total")
    if not rec.get("last_name"):
        rec["last_name"] = last_name_from_customer(rec.get("customer_name") or "")
    rec["label"] = _label(rec)
    return rec


def _formula_only_sheet(sheet: dict) -> dict:
    """Sell is Formula only — strip Philly Index / Recommended chrome."""
    out = dict(sheet or {})
    out["items_index"] = None
    out["avg_index"] = None
    # Keep avg_blended aligned to Formula so old dual-price UI stays dark.
    if out.get("avg_formula") is not None:
        out["avg_blended"] = out.get("avg_formula")
    return out


def sheet_data_from_record(rec: dict) -> tuple[dict, dict | None]:
    rec = hydrate_record(rec)
    snap = rec.get("snapshot") or {}
    sheet = snap.get("sheet_data") if isinstance(snap.get("sheet_data"), dict) else None
    adjusted = snap.get("adjusted") if isinstance(snap.get("adjusted"), dict) else None
    # Formula snapshot (with or without legacy index) → Formula-only sheet.
    if sheet and sheet.get("items_formula"):
        sheet = _formula_only_sheet(sheet)
        if "customer_notes" not in sheet and snap.get("customer_notes") is not None:
            sheet["customer_notes"] = snap.get("customer_notes") or ""
        if "materials_rows" not in sheet and snap.get("materials_rows") is not None:
            sheet["materials_rows"] = list(snap.get("materials_rows") or [])
        if adjusted and adjusted.get("items"):
            sel_total = snap.get("selected_total")
            if sel_total not in (None, ""):
                try:
                    if round(float(adjusted.get("total")), 2) != round(float(sel_total), 2):
                        adjusted = None
                except (TypeError, ValueError):
                    pass
        return (
            _copy_saved_terms(sheet, snap),
            adjusted if adjusted and adjusted.get("items") else None,
        )
    items = rec.get("items") or []
    total = rec.get("total")
    try:
        from money import money as _cents

        if total is not None:
            got = _cents(total)
            avg = float(got) if got is not None else 0.0
        else:
            got = _cents(sum(float(i.get("total") or 0) for i in items))
            avg = float(got) if got is not None else 0.0
    except (TypeError, ValueError):
        avg = 0
    # xlsx-only restore: Formula board only — never invent Index/Recommended.
    return _copy_saved_terms(
        {
            "customer_name": rec.get("customer_name") or "",
            "customer_address": rec.get("customer_address") or "",
            "job": rec.get("job") or "",
            "customer_notes": snap.get("customer_notes") or "",
            "materials_rows": list(snap.get("materials_rows") or []),
            "items_formula": items,
            "items_index": None,
            "avg_formula": avg,
            "avg_index": None,
            "avg_blended": avg,
        },
        snap,
    ), None


def _visible(rec: dict, now: datetime) -> bool:
    status = normalize_status(rec.get("status"))
    age = now - rec["last_activity"]
    if status == "lost":
        return age <= LOST_VISIBLE
    if status in {"open", "won", "closed"}:
        return age <= OPEN_VISIBLE
    return False


def _recent(rec: dict, now: datetime) -> bool:
    if rec["last_activity"] < now - RECENT:
        return False
    status = normalize_status(rec.get("status"))
    if status == "open":
        return True
    if status == "won" and not rec["has_invoice"]:
        return True
    return False


def _label(rec: dict) -> str:
    who = rec.get("customer_name") or rec.get("last_name") or rec.get("job_key") or rec["xlsx"].stem
    bits = [who]
    if rec.get("work"):
        bits.append(rec["work"])
    amount = _cents(rec.get("total"))
    if amount is not None:
        bits.append(f"${amount:,.2f}")
    bits.append(status_label(rec.get("status") or "open"))
    when = rec.get("last_activity")
    if isinstance(when, datetime):
        bits.append(f"{when.strftime('%b')} {when.day}")
    return " · ".join(str(b) for b in bits if b)


def iter_estimate_xlsx(root: Path, watched: list | None = None) -> list[Path]:
    found: list[Path] = []
    if not root.is_dir():
        return found
    if watched is not None:
        watched.append(root)
    for year_dir in sorted(root.iterdir()):
        jobs_dir = year_dir / "jobs"
        if not jobs_dir.is_dir():
            continue
        if watched is not None:
            watched.append(year_dir)
            watched.append(jobs_dir)
        for job in jobs_dir.iterdir():
            if not job.is_dir() or job.name in SPECIAL_KEYS:
                continue
            est_dirs = [job / "estimates"]
            for child in job.iterdir():
                if (
                    child.is_dir()
                    and child.name not in _NOT_INNER
                    and child.name not in SPECIAL_KEYS
                    and child.name != "estimates"
                ):
                    est_dirs.append(child / "estimates")
            for est_dir in est_dirs:
                if not est_dir.is_dir():
                    continue
                if watched is not None:
                    watched.append(job)
                    watched.append(est_dir)
                for path in est_dir.glob("*.xlsx"):
                    if path.is_file() and not _skip_xlsx_name(path.name):
                        found.append(path)
                        if watched is not None:
                            watched.append(path)
                            watched.append(snapshot_path(path))
    return found


def sidecar_xlsx_path(sidecar: Path) -> Path:
    """lead.emc.json → lead.xlsx (the sheet may not exist for a lead stub)."""
    name = sidecar.name
    if name.endswith(".emc.json"):
        return sidecar.with_name(name[: -len(".emc.json")] + ".xlsx")
    return sidecar


def iter_lead_stubs(root: Path, watched: list | None = None) -> list[Path]:
    """Lead sidecars with no sibling xlsx. Priced estimates are not included."""
    found: list[Path] = []
    if not root.is_dir():
        return found
    import json

    for year_dir in sorted(root.iterdir()):
        jobs_dir = year_dir / "jobs"
        if not jobs_dir.is_dir():
            continue
        for job in jobs_dir.iterdir():
            if not job.is_dir() or job.name in SPECIAL_KEYS:
                continue
            est_dirs = [job / "estimates"]
            for child in job.iterdir():
                if (
                    child.is_dir()
                    and child.name not in _NOT_INNER
                    and child.name not in SPECIAL_KEYS
                    and child.name != "estimates"
                ):
                    est_dirs.append(child / "estimates")
            for est_dir in est_dirs:
                if not est_dir.is_dir():
                    continue
                if watched is not None:
                    watched.append(est_dir)
                for path in est_dir.glob("*.emc.json"):
                    if not path.is_file():
                        continue
                    virtual = sidecar_xlsx_path(path)
                    if virtual.is_file():
                        continue
                    try:
                        raw = json.loads(path.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        continue
                    if not isinstance(raw, dict):
                        continue
                    if str(raw.get("kind") or "") == "lead" or str(raw.get("stage") or "") == "lead":
                        found.append(path)
                        if watched is not None:
                            watched.append(path)
    return found


_estimate_cache: dict = {}


def _path_stamp(paths) -> tuple:
    bits = []
    for path in paths:
        try:
            stat = Path(path).stat()
            bits.append((str(path), int(stat.st_mtime_ns), int(stat.st_size)))
        except OSError:
            bits.append((str(path), 0, 0))
    return tuple(bits)


def _estimate_cache_key(root, now, flag: bool) -> tuple:
    when = now or _now()
    if isinstance(when, datetime):
        now_key = when.date().isoformat()
    else:
        now_key = str(when)
    try:
        root_key = str(Path(root).resolve()) if root is not None else ""
    except OSError:
        root_key = str(root or "")
    return (root_key, now_key, bool(flag))


def _jobs_file_stamp(root) -> tuple:
    try:
        root_key = str(Path(root).resolve()) if root is not None else ""
    except OSError:
        root_key = str(root or "")
    for key, hit in _estimate_cache.items():
        if not key or key[0] != root_key:
            continue
        watched, _stored, _rows = hit
        return _path_stamp(watched)
    return ()


def _test_estimate_records(now: datetime, watched: list) -> list[dict]:
    """: saved TEST estimates, read from the TEST root's estimates folder.

 A TEST estimate is saved under <TEST root>/estimator/estimates, not in the books root's jobs tree, so the books
 scan never saw it. Read only: the folder is not created. Only TEST rows (test_paths.is_test_label) with a saved
 snapshot are listed; their invoices route to the TEST book (first half).
 """
    from test_paths import is_test_label, test_root

    try:
        folder = test_root() / "estimator" / "estimates"
    except Exception:
        return []
    #watched before it exists, so the first TEST save changes the stamp and drops a cached empty list.
    watched.append(folder)
    if not folder.is_dir():
        return []
    out: list[dict] = []
    for path in sorted(folder.glob("*.xlsx")):
        if path.name.startswith((".", "~$")) or not Path(str(path)[: -len(".xlsx")] + ".emc.json").is_file():
            continue
        try:
            rec = record_from_xlsx(path, now=now)
        except Exception:
            continue
        if is_test_label(rec.get("job_key"), rec.get("last_name"), rec.get("customer_name")):
            rec["test_estimate"] = True
            out.append(rec)
    return out


def list_estimates(
    *, root: Optional[Path] = None, now: Optional[datetime] = None, include_test: bool = False
) -> list[dict]:
    """Saved estimates under the books root. ``include_test`` adds saved TEST estimates from the TEST root.
 Only the desk's Saved estimates and Money job picker ask for them; the phone screen and every other list do not.
 """
    now = now or _now()
    if root is None:
        try:
            root = books_root(require=False)
        except JobBooksError:
            root = None
    if root is None:
        return []
    import invoice_only_jobs

    flag = invoice_only_jobs.enabled()
    key = _estimate_cache_key(root, now, flag) + (bool(include_test),)  # key[0] stays the root (_jobs_file_stamp)
    hit = _estimate_cache.get(key) if _jobs_depth else None
    if hit is not None:
        watched, stamp, cached = hit
        if _path_stamp(watched) == stamp:
            return [dict(item) for item in cached]
    watched = []
    rows = [record_from_xlsx(path, now=now) for path in iter_estimate_xlsx(root, watched)]
    for sidecar in iter_lead_stubs(root, watched):
        rows.append(record_from_xlsx(sidecar_xlsx_path(sidecar), now=now))
    if flag:
        extra = invoice_only_jobs.list_records(root, now=now)
        hide = {
            (
                str(rec.get("year") or ""),
                str(rec.get("job_key") or ""),
                str(rec.get("work") or ""),
            )
            for rec in extra
            if rec.get("replaces_estimate")
        }
        if hide:
            rows = [
                rec for rec in rows
                if (
                    str(rec.get("year") or ""),
                    str(rec.get("job_key") or ""),
                    str(rec.get("work") or ""),
                ) not in hide
            ]
        rows.extend(extra)
    if include_test:
        rows.extend(_test_estimate_records(now, watched))
    rows = [
        r for r in rows
        if normalize_status(r.get("status")) != "void"
        and not str((r.get("snapshot") or {}).get("voided_at") or "").strip()
    ]
    rows.sort(key=lambda r: r["last_activity"], reverse=True)
    if _jobs_depth:
        _estimate_cache[key] = (list(watched), _path_stamp(watched), rows)
    return [dict(item) for item in rows]


def list_recent_estimates(*, root: Optional[Path] = None, now: Optional[datetime] = None) -> list[dict]:
    return [r for r in list_estimates(root=root, now=now) if r["recent"] and not r.get("lead_stub")]


def list_visible_estimates(
    *, root: Optional[Path] = None, now: Optional[datetime] = None, include_test: bool = False
) -> list[dict]:
    return [
        r for r in list_estimates(root=root, now=now, include_test=include_test)
        if r["visible"] and not r.get("lead_stub")
    ]


def available_job_years(*, root: Optional[Path] = None) -> list[str]:
    """Calendar years that have at least one estimate under books root."""
    if root is None:
        try:
            root = books_root(require=False)
        except JobBooksError:
            root = None
    if root is None or not root.is_dir():
        return []
    years: list[str] = []
    for year_dir in sorted(root.iterdir(), reverse=True):
        if year_dir.is_dir() and year_dir.name.isdigit() and (year_dir / "jobs").is_dir():
            years.append(year_dir.name)
    return years


def _book_change_order_rows(root: Optional[Path]) -> list[dict]:
    """Approved phone change orders. A missing book is an empty list and creates nothing."""
    if root is None:
        try:
            root = books_root(require=False)
        except JobBooksError:
            return []
    if root is None:
        return []
    path = Path(root) / "_SYSTEM" / "change-order-book.json"
    if not path.is_file():
        return []
    import change_order_book

    try:
        book = change_order_book.read_book(root=Path(root))
    except (JobBooksError, OSError, ValueError):
        return []
    loaded = book.get("rows") if isinstance(book, dict) else None
    if not isinstance(loaded, list):
        return []
    return [row for row in loaded if isinstance(row, dict)]


def _book_only_links(rec: dict, book_rows: list[dict]) -> list[dict]:
    """Phone-signed change orders have an invoice and no spreadsheet.

 Spreadsheet co-N folders stay on the xlsx link. Counting these here
 does not add them to the contract roll-up a second time.
 """
    key = str(rec.get("job_key") or "").strip()
    work = str(rec.get("work") or "").strip().casefold()
    found: list[dict] = []
    for row in book_rows:
        if str(row.get("job_key") or "").strip() != key:
            continue
        if str(row.get("work") or "").strip().casefold() != work:
            continue
        if str(row.get("xlsx_path") or "").strip():
            continue
        status = str(row.get("status") or "").strip().casefold()
        if status not in {"approved", "invoiced"}:
            continue
        raw_invoice = row.get("invoice_number")
        try:
            invoice_n = int(raw_invoice) if raw_invoice not in (None, "") else None
        except (TypeError, ValueError):
            invoice_n = None
        if invoice_n:
            label = f"#{invoice_n}"
        else:
            label = f"CO #{int(row.get('number') or 0)}"
        try:
            total = round(float(row.get("amount")), 2)
        except (TypeError, ValueError):
            total = None
        found.append(
            {
                "co": "",
                "label": label,
                "total": total,
                "xlsx": "",
                "quote_number": "",
                "status": status,
                "revision": 0,
                "linked": True,
                "counted": True,
                "lost": False,
                "invoice_number": invoice_n,
            }
        )
    found.sort(key=lambda item: int(item.get("invoice_number") or 0))
    return found


def _group_change_orders(rows: list[dict], *, root: Optional[Path] = None) -> list[dict]:
    """Drop co-N rows and hang their latest totals on the parent estimate.

 Several revisions of one work folder show the change orders once, on the
 highest _vN. ``total`` stays the estimate's own sell number.
 """
    import change_order_links
    import job_quote_book

    parents: list[dict] = []
    for rec in rows:
        snap = rec.get("snapshot") if isinstance(rec.get("snapshot"), dict) else {}
        if str(snap.get("doc_kind") or "") == "change_order":
            continue
        parents.append(rec)

    chosen: dict[tuple[str, str], dict] = {}
    for rec in parents:
        key = (str(rec.get("job_key") or ""), str(rec.get("work") or ""))
        prev = chosen.get(key)
        rev = job_quote_book.revision_from_filename(Path(str(rec.get("xlsx") or "")).name)
        if prev is None:
            chosen[key] = rec
            continue
        prev_rev = job_quote_book.revision_from_filename(Path(str(prev.get("xlsx") or "")).name)
        prev_when = prev.get("last_activity") or datetime.min
        this_when = rec.get("last_activity") or datetime.min
        if rev > prev_rev or (rev == prev_rev and this_when >= prev_when):
            chosen[key] = rec
    chosen_ids = {id(rec) for rec in chosen.values()}
    book_rows = _book_change_order_rows(root)

    for rec in parents:
        if id(rec) in chosen_ids and rec.get("xlsx"):
            entries = list(change_order_links.linked_change_orders(rec["xlsx"]))
            entries.extend(_book_only_links(rec, book_rows))
        else:
            entries = []
        counted = [entry for entry in entries if entry.get("linked") and entry.get("counted")]
        co_total = round(sum(float(entry.get("total") or 0) for entry in counted), 2)
        own = rec.get("total")
        if own is None:
            display = None if not co_total else co_total
        else:
            display = round(float(own) + co_total, 2)
        rec["change_orders"] = entries
        rec["co_total"] = co_total
        rec["display_total"] = display
    return parents


_jobs_depth = 0
_jobs_memo: dict = {}


class remember_job_lists:
    def __enter__(self):
        global _jobs_depth
        _jobs_depth += 1
        return self

    def __exit__(self, *args):
        global _jobs_depth
        _jobs_depth -= 1
        if _jobs_depth <= 0:
            _jobs_depth = 0
            _jobs_memo.clear()
        return False


def list_jobs(
    *,
    year: object = None,
    month: object = None,
    day: object = None,
    status: str = "all",
    due: bool = False,
    search: str = "",
    lead_source: str = "",
    root: Optional[Path] = None,
    now: Optional[datetime] = None,
    include_test: bool = False,
) -> list[dict]:
    """Jobs list — broader than list_visible (includes won / legacy invoiced).

 ``year`` alone filters books year (folder). With ``month``/``day``, filters
 ``last_activity`` calendar month/day instead (UI month pager — no disk MM folders).
 ``due`` keeps rows whose ``follow_up_on`` is today or overdue.
 ``lead_source`` optional exact match (case-insensitive) when non-empty.
 """
    file_stamp = _jobs_file_stamp(root)
    cache_key = (
        str(year),
        str(month),
        str(day),
        str(status),
        bool(due),
        str(search),
        str(lead_source),
        str(root or ""),
        file_stamp,
        bool(include_test),
    )
    if _jobs_depth and cache_key in _jobs_memo:
        return [dict(item) for item in _jobs_memo[cache_key]]
    now = now or _now()
    today = now.date() if isinstance(now, datetime) else date.today()
    rows = _group_change_orders(list_estimates(root=root, now=now, include_test=include_test), root=root)
    month_n: Optional[int] = None
    day_n: Optional[int] = None
    if month not in (None, "", "all"):
        try:
            month_n = int(month)
        except (TypeError, ValueError):
            month_n = None
        if month_n is not None and not (1 <= month_n <= 12):
            month_n = None
    if day not in (None, "", "all"):
        try:
            day_n = int(day)
        except (TypeError, ValueError):
            day_n = None
        if day_n is not None and not (1 <= day_n <= 31):
            day_n = None

    if month_n is not None:
        y_act: Optional[int] = None
        if year not in (None, "", "all"):
            try:
                y_act = int(year)
            except (TypeError, ValueError):
                y_act = None
        filtered = []
        for r in rows:
            la = r.get("last_activity")
            if not isinstance(la, datetime):
                continue
            if la.month != month_n:
                continue
            if y_act is not None and la.year != y_act:
                continue
            if day_n is not None and la.day != day_n:
                continue
            filtered.append(r)
        rows = filtered
    elif year not in (None, "", "all"):
        y = str(year).strip()
        rows = [r for r in rows if str(r.get("year") or "").strip() == y]

    filt = str(status or "all").strip().casefold()
    if filt in {"didn't get", "didnt get", "didnt_get", "didn’t get"}:
        filt = "lost"
    if filt and filt != "all":
        want = normalize_status(filt)
        rows = [r for r in rows if normalize_status(r.get("status")) == want]

    if due:
        rows = [r for r in rows if is_follow_up_due(r.get("follow_up_on"), today=today)]

    lead_want = normalize_lead_source(lead_source)
    if lead_want:
        rows = [
            r
            for r in rows
            if normalize_lead_source(r.get("lead_source")).casefold() == lead_want.casefold()
        ]

    q = " ".join(str(search or "").split()).casefold()
    if q:
        matched = []
        for r in rows:
            hay = " ".join(
                str(r.get(k) or "")
                for k in (
                    "customer_name",
                    "last_name",
                    "job_key",
                    "job",
                    "work",
                    "lead_source",
                    "lost_reason",
                    "accepted_by",
                    "accepted_how",
                )
            ).casefold()
            if q in hay:
                matched.append(r)
        rows = matched
    if _jobs_depth:
        stored = (
            str(year),
            str(month),
            str(day),
            str(status),
            bool(due),
            str(search),
            str(lead_source),
            str(root or ""),
            _jobs_file_stamp(root),
            bool(include_test),
        )
        _jobs_memo[stored] = [dict(item) for item in rows]
    return rows


def set_follow_up_on(xlsx_path: Path, follow_up_on: object) -> dict:
    """Persist ``follow_up_on`` (YYYY-MM-DD or empty) on the estimate sidecar."""
    snap = read_snapshot(xlsx_path)
    raw_status = str(snap.get("status") or "").strip().casefold()
    status = normalize_status(raw_status) if raw_status else (
        "won" if existing_invoices(xlsx_path.parent.parent) else "open"
    )
    parsed = parse_follow_up_on(follow_up_on)
    extra = {"follow_up_on": parsed.isoformat() if parsed else ""}
    return mark_status(xlsx_path, status, **extra)


def set_lead_source(xlsx_path: Path, lead_source: object) -> dict:
    """Persist ``lead_source`` on the estimate ``.emc.json`` sidecar."""
    snap = read_snapshot(xlsx_path)
    raw_status = str(snap.get("status") or "").strip().casefold()
    status = normalize_status(raw_status) if raw_status else (
        "won" if existing_invoices(xlsx_path.parent.parent) else "open"
    )
    return mark_status(xlsx_path, status, lead_source=normalize_lead_source(lead_source))


def set_lost_reason(xlsx_path: Path, lost_reason: object) -> dict:
    """Persist ``lost_reason`` (used when status is lost / Didn't get)."""
    snap = read_snapshot(xlsx_path)
    raw_status = str(snap.get("status") or "").strip().casefold()
    status = normalize_status(raw_status) if raw_status else (
        "won" if existing_invoices(xlsx_path.parent.parent) else "open"
    )
    reason = " ".join(str(lost_reason or "").split())
    return mark_status(xlsx_path, status, lost_reason=reason)


def record_acceptance(
    xlsx_path: Path,
    *,
    accepted_on: object = "",
    accepted_how: object = "",
    accepted_by: object = "",
) -> dict:
    """Mark the quote won and store how it was accepted on.emc.json and NOTES."""
    snap = mark_status(
        xlsx_path,
        "won",
        accepted_on=accepted_on,
        accepted_how=accepted_how,
        accepted_by=accepted_by,
    )
    try:
        import job_quote_book as _jqb

        notes = Path(xlsx_path).parent.parent / "NOTES.txt"
        _jqb.append_notes_acceptance(
            notes,
            accepted_on=str(snap.get("accepted_on") or ""),
            accepted_how=str(snap.get("accepted_how") or ""),
            accepted_by=str(snap.get("accepted_by") or ""),
        )
    except Exception:
        pass
    return snap


def job_has_deposit_invoice(xlsx_path: Path, *, root: Optional[Path] = None) -> bool:
    """True when this job already has a non-void deposit row in the invoice ledger."""
    snap = read_snapshot(xlsx_path)
    key = str(snap.get("job_key") or "").strip()
    work = str(snap.get("work") or "").strip()
    if not key:
        return False
    import invoice_book as _ib

    for row in _ib.list_rows(root=root, inv_type="deposit"):
        if str(row.get("status") or "").casefold() == "void":
            continue
        if str(row.get("job_key") or "").strip() != key:
            continue
        row_work = str(row.get("work") or "").strip()
        if work and row_work and row_work != work:
            continue
        return True
    return False


def mark_status(xlsx_path: Path, status: str, **extra: object) -> dict:
    raw = str(status or "").strip().casefold()
    # Migrate legacy write of invoiced → won (Ed: invoice success is Won).
    status = normalize_status(raw) if raw == "invoiced" else raw
    if status not in STATUSES:
        raise JobBooksError(f"Status must be {', '.join(STATUSES)}.")
    snap = read_snapshot(xlsx_path)
    prev_status = (
        normalize_status(snap.get("status"))
        if str(snap.get("status") or "").strip()
        else ""
    )
    snap["status"] = status
    explicit_stage = None
    for k, v in extra.items():
        if v is None:
            continue
        if k == "follow_up_on":
            parsed = parse_follow_up_on(v)
            snap["follow_up_on"] = parsed.isoformat() if parsed else ""
            continue
        if k == "lead_source":
            snap["lead_source"] = normalize_lead_source(v)
            continue
        if k == "lost_reason":
            snap["lost_reason"] = " ".join(str(v or "").split())
            continue
        if k == "accepted_on":
            parsed = parse_follow_up_on(v)
            snap["accepted_on"] = parsed.isoformat() if parsed else ""
            continue
        if k == "accepted_how":
            snap["accepted_how"] = normalize_accepted_how(v)
            continue
        if k == "accepted_by":
            snap["accepted_by"] = " ".join(str(v or "").split())
            continue
        if k == "stage":
            explicit_stage = v
            continue
        if k in {
            "stage_changed_on",
            "start_on",
            "review_asked_on",
            "followup_sent_3_on",
            "followup_sent_7_on",
        }:
            parsed = parse_follow_up_on(v)
            snap[k] = parsed.isoformat() if parsed else ""
            continue
        if k == "est_days":
            snap["est_days"] = normalize_est_days(v)
            continue
        if k == "crew":
            snap["crew"] = " ".join(str(v or "").split())[:500]
            continue
        snap[k] = v
    # Status owns won / lost / closed. Accept and invoice both come through here
    # or set status won and then stamp the same way.
    if status in {"won", "lost", "closed"}:
        _stamp_stage(snap, status)
    elif explicit_stage is not None:
        stage = normalize_stage(explicit_stage)
        if stage not in STAGES:
            raise JobBooksError(f"Stage must be {', '.join(STAGES)}.")
        if stage in {"won", "lost", "closed"}:
            _stamp_stage(snap, stage)
        else:
            _stamp_stage(snap, stage)
    elif prev_status in {"won", "lost", "closed"} and status == "open":
        _stamp_stage(snap, "quoted")
    if "created_at" not in snap:
        snap["created_at"] = _file_when(xlsx_path).isoformat(timespec="seconds")
    write_snapshot(xlsx_path, snap)
    return snap


def set_stage(xlsx_path: Path, stage: object) -> dict:
    """Move a card. Won/lost/closed go through mark_status. Other stages stay open."""
    stage_name = normalize_stage(stage)
    if stage_name not in STAGES:
        raise JobBooksError(f"Stage must be {', '.join(STAGES)}.")
    if stage_name in {"won", "lost", "closed"}:
        return mark_status(xlsx_path, stage_name)
    return mark_status(xlsx_path, "open", stage=stage_name)


def set_schedule(
    xlsx_path: Path,
    *,
    start_on: object = "",
    est_days: object = 0,
    crew: object = "",
) -> dict:
    """Planned start, day count, and crew. Does not write work_dates.json."""
    snap = read_snapshot(xlsx_path)
    raw_status = str(snap.get("status") or "").strip().casefold()
    status = normalize_status(raw_status) if raw_status else "open"
    return mark_status(
        xlsx_path,
        status,
        start_on=start_on,
        est_days=est_days,
        crew=crew,
    )


def next_working_day(day: object) -> date:
    """The next Mon–Sat after ``day``. Sunday is skipped. No other job moves."""
    if isinstance(day, datetime):
        parsed: Optional[date] = day.date()
    elif isinstance(day, date):
        parsed = day
    else:
        parsed = parse_follow_up_on(day)
    if parsed is None:
        raise JobBooksError("Start on must be YYYY-MM-DD.")
    nxt = parsed + timedelta(days=1)
    while nxt.weekday() == 6:
        nxt += timedelta(days=1)
    return nxt


def push_start_one_working_day(xlsx_path: Path) -> dict:
    """Slip this job's planned start by one working day. Crew work days stay put."""
    snap = read_snapshot(xlsx_path)
    start = parse_follow_up_on(snap.get("start_on"))
    if start is None:
        raise JobBooksError("No start date to push.")
    return set_schedule(
        xlsx_path,
        start_on=next_working_day(start).isoformat(),
        est_days=snap.get("est_days") or 0,
        crew=snap.get("crew") or "",
    )


def _in_calendar_month(day: object, year: int, month: int) -> bool:
    if isinstance(day, datetime):
        day = day.date()
    return isinstance(day, date) and day.year == int(year) and day.month == int(month)


def _xlsx_key(rec: dict) -> str:
    raw = rec.get("xlsx")
    if raw is None:
        return ""
    return str(raw)


def _crew_work_dates(rec: dict) -> list[date]:
    """Field days for this row. Missing files and import trouble yield nothing."""
    raw = rec.get("xlsx")
    if not raw:
        return []
    try:
        import job_ops

        folder = job_ops.work_folder_from_xlsx(Path(raw))
        out: list[date] = []
        for value in job_ops.load_work_dates(folder):
            parsed = parse_follow_up_on(value)
            if parsed is not None:
                out.append(parsed)
        return out
    except Exception:
        return []


def calendar_rows(
    year: int,
    month: int,
    *,
    include_lost: bool = False,
    root: Optional[Path] = None,
    now: Optional[datetime] = None,
) -> list[dict]:
    """Jobs that touch this month by activity, follow-up, plan, or crew day.

 ``list_jobs`` month filter is last activity only. This is the month grid.
 Didn't-get jobs do not hold planned days unless ``include_lost``.
 They can still show activity, follow-up, and crew work days.
 """
    y = int(year)
    m = int(month)
    out: list[dict] = []
    for rec in list_jobs(status="all", root=root, now=now):
        activity = _in_calendar_month(rec.get("last_activity"), y, m)
        follow = _in_calendar_month(parse_follow_up_on(rec.get("follow_up_on")), y, m)
        planned = [
            day
            for day in planned_dates(rec.get("start_on"), rec.get("est_days"))
            if _in_calendar_month(day, y, m)
        ]
        worked = [day for day in _crew_work_dates(rec) if _in_calendar_month(day, y, m)]
        if not (activity or follow or planned or worked):
            continue
        lost = normalize_status(rec.get("status")) == "lost"
        if lost and not include_lost:
            if not (activity or follow or worked):
                continue
            rec = dict(rec)
            rec["start_on"] = None
            rec["est_days"] = 0
            rec["_calendar_skip_planned"] = True
        out.append(rec)
    return out


def month_working_days(year: int, month: int) -> list[date]:
    """Mon–Sat in the month. Sundays are not working days."""
    y = int(year)
    m = int(month)
    if m == 12:
        stop = date(y + 1, 1, 1)
    else:
        stop = date(y, m + 1, 1)
    day = date(y, m, 1)
    out: list[date] = []
    while day < stop:
        if day.weekday() != 6:
            out.append(day)
        day += timedelta(days=1)
    return out


def _known_contract(rec: dict, *, root: Optional[Path] = None):
    """Whole-job contract (estimate + change orders), or None when unknown."""
    raw = rec.get("xlsx")
    if not raw:
        return None
    try:
        import job_costing
        from money import money

        card = job_costing.roll_up_for_xlsx(Path(raw), root=root)
    except Exception:
        return None
    if not isinstance(card, dict):
        return None
    return money(card.get("contract"))


def month_capacity(
    year: int,
    month: int,
    *,
    root: Optional[Path] = None,
    now: Optional[datetime] = None,
) -> dict:
    """Booked Mon–Sat days and the planned day rate. Display only. Nothing is written.

 The rate is the sum of each qualifying won job's whole contract divided by
 the sum of that job's full ``est_days``, not a slice of this month.
 """
    from decimal import Decimal, ROUND_HALF_UP

    y = int(year)
    m = int(month)
    working = month_working_days(y, m)
    booked: set[date] = set()
    for rec in calendar_rows(y, m, include_lost=False, root=root, now=now):
        if normalize_status(rec.get("status")) not in {"won", "open"}:
            continue
        for day in planned_dates(rec.get("start_on"), rec.get("est_days")):
            if _in_calendar_month(day, y, m):
                booked.add(day)

    contract_sum = Decimal("0.00")
    day_sum = 0
    skipped = 0
    for rec in list_jobs(status="won", root=root, now=now):
        planned = [
            day
            for day in planned_dates(rec.get("start_on"), rec.get("est_days"))
            if _in_calendar_month(day, y, m)
        ]
        est = normalize_est_days(rec.get("est_days"))
        start = parse_follow_up_on(rec.get("start_on"))
        zero_in_month = est == 0 and _in_calendar_month(start, y, m)
        if not planned and not zero_in_month:
            continue
        contract = _known_contract(rec, root=root)
        if est <= 0 or contract is None or not planned:
            skipped += 1
            continue
        contract_sum += contract
        day_sum += est
    rate = None
    if day_sum > 0:
        rate = (contract_sum / Decimal(day_sum)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return {
        "working_days": len(working),
        "booked_days": len(booked),
        "rate": rate,
        "skipped": skipped,
    }


def jobs_for_day(
    year: int,
    month: int,
    day: int,
    *,
    status: str = "all",
    due: bool = False,
    search: str = "",
    lead_source: str = "",
    root: Optional[Path] = None,
    now: Optional[datetime] = None,
) -> list[dict]:
    """Activity that day, plus jobs planned or crewed that day. One row per xlsx."""
    target = date(int(year), int(month), int(day))
    activity = list_jobs(
        year=year,
        month=month,
        day=day,
        status=status,
        due=due,
        search=search,
        lead_source=lead_source,
        root=root,
        now=now,
    )
    allowed = {
        _xlsx_key(rec)
        for rec in list_jobs(
            status=status,
            due=due,
            search=search,
            lead_source=lead_source,
            root=root,
            now=now,
        )
    }
    out: list[dict] = []
    seen: set[str] = set()

    def _add(rec: dict) -> None:
        key = _xlsx_key(rec)
        if not key or key in seen or key not in allowed:
            return
        seen.add(key)
        out.append(rec)

    for rec in activity:
        _add(rec)
    for rec in calendar_rows(int(year), int(month), include_lost=False, root=root, now=now):
        planned_hit = any(
            planned == target
            for planned in planned_dates(rec.get("start_on"), rec.get("est_days"))
        )
        worked_hit = any(worked == target for worked in _crew_work_dates(rec))
        if planned_hit or worked_hit:
            _add(rec)
    return out


def month_agenda_lines(
    records: list[dict],
    year: int,
    month: int,
    actual_by_xlsx: dict | None = None,
) -> list[str]:
    """One line per date that has a planned day or a crew work day."""
    actual_by_xlsx = actual_by_xlsx or {}
    y = int(year)
    m = int(month)
    by_day: dict[date, list[str]] = {}
    for rec in records or []:
        label = _job_event_label(rec)
        crew = str(rec.get("crew") or "").strip()
        planned = {
            day
            for day in planned_dates(rec.get("start_on"), rec.get("est_days"))
            if _in_calendar_month(day, y, m)
        }
        worked: set[date] = set()
        for raw in actual_by_xlsx.get(_xlsx_key(rec)) or []:
            parsed = parse_follow_up_on(raw)
            if _in_calendar_month(parsed, y, m):
                worked.add(parsed)
        for day in sorted(planned | worked):
            marks = ""
            if day in planned:
                marks += " ▲"
            if day in worked:
                marks += " ■"
            if day in planned and crew:
                piece = f"{label} ({crew}){marks}"
            else:
                piece = f"{label}{marks}"
            by_day.setdefault(day, []).append(piece)
    lines: list[str] = []
    for day in sorted(by_day):
        head = f"{day.strftime('%a %b')} {day.day}"
        lines.append(f"{head} — " + " · ".join(by_day[day]))
    return lines


def _dated_service_slug(slug: str) -> bool:
    """True for service-call-MMDD only. A -2 suffix is a later folder, not this shape."""
    text = str(slug or "")
    prefix = "service-call-"
    if not text.startswith(prefix):
        return False
    tail = text[len(prefix):]
    return len(tail) == 4 and tail.isdigit()


def _drawer_has_saved_files(folder: Path) -> bool:
    """An estimates or invoices file means this work folder is already a job."""
    for sub in ("estimates", "invoices"):
        drawer = folder / sub
        if not drawer.is_dir():
            continue
        try:
            names = list(drawer.iterdir())
        except OSError:
            continue
        for path in names:
            if path.is_file() and path.name.casefold().endswith((".xlsx", ".json")):
                return True
    return False


def _fresh_dated_slug(job_key: str, year: object, work: str, *, root: Optional[Path]) -> str:
    """Keep a no-work-word lead out of an unrelated service-call folder.

 Checked before job_folder, which creates the drawers. An empty drawer
 is not taken. A kitchen (or any named work type) is left as-is.
 """
    if not _dated_service_slug(work):
        return work
    from job_books import books_root, year_from_job_key

    base = root if root is not None else books_root(require=False)
    if base is None:
        return work
    try:
        yyyy = year_from_job_key(job_key, year=year)
    except JobBooksError:
        return work
    stem = work
    candidate = work
    n = 2
    while n < 40:
        folder = Path(base) / yyyy / "jobs" / job_key / candidate
        if not _drawer_has_saved_files(folder):
            return candidate
        candidate = f"{stem}-{n}"
        n += 1
    return candidate


def save_lead_stub(
    *,
    customer_name: str,
    phone: str = "",
    address: str = "",
    lead_source: str = "",
    note: str = "",
    year: object = None,
    root: Optional[Path] = None,
    today: Optional[date] = None,
) -> Path:
    """Minimal lead sidecar in the normal job folder. No priced lines. No customer file."""
    from job_books import build_job_key, default_work_slug, job_folder

    name = " ".join(str(customer_name or "").split())
    addr = str(address or "").strip()
    if not name:
        raise JobBooksError("Customer name is required.")
    if not addr:
        raise JobBooksError("Address is required.")
    day = today or date.today()
    last = last_name_from_customer(name)
    key = build_job_key(last, addr)
    yyyy = year or day.year
    work = _fresh_dated_slug(key, yyyy, default_work_slug(note or "", day), root=root)
    folder = job_folder(key, root=root, year=yyyy, work=work)
    est = folder / "estimates"
    est.mkdir(parents=True, exist_ok=True)
    virtual = est / "lead.xlsx"
    n = 2
    while snapshot_path(virtual).exists():
        virtual = est / f"lead-{n}.xlsx"
        n += 1
    now = _now().isoformat(timespec="seconds")
    payload = {
        "kind": "lead",
        "stage": "lead",
        "stage_changed_on": day.isoformat(),
        "status": "open",
        "customer_name": name,
        "customer_phone": " ".join(str(phone or "").split()),
        "customer_address": addr,
        "lead_source": normalize_lead_source(lead_source),
        "note": " ".join(str(note or "").split()),
        "job": "",
        "job_key": key,
        "last_name": last,
        "year": str(yyyy),
        "work": work,
        "selected_items": [],
        "selected_total": None,
        "sheet_data": None,
        "created_at": now,
        "updated_at": now,
    }
    write_snapshot(virtual, payload)
    return snapshot_path(virtual)


def followup_stamps_path(*, root: Optional[Path] = None) -> Path:
    base = root if root is not None else books_root(require=True)
    assert base is not None
    return Path(base) / "_SYSTEM" / "followup-stamps.json"


def load_followup_stamps(*, root: Optional[Path] = None) -> dict:
    path = followup_stamps_path(root=root)
    if not path.is_file():
        return {}
    try:
        import json

        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def mark_followup_done(item: dict, *, when: Optional[date] = None, root: Optional[Path] = None) -> str:
    """Stamp the date a follow-up was handled. Does not email or text."""
    import json

    from job_books import atomic_write_text

    day = (when or date.today()).isoformat()
    kind = str((item or {}).get("kind") or "")
    paid_thanks = kind == "review" and str((item or {}).get("id") or "").startswith("review:paid:")
    if paid_thanks and not str(item.get("xlsx") or "").strip():
        kind = "invoice"          # paid thank-you on a job with no estimate: the stamp file, by card id
    elif paid_thanks:
        # The card id is stamped too, so a later scheduled review ask for this job stays off (one ask per job).
        stamps = load_followup_stamps(root=root)
        stamps[str(item.get("id")).strip()] = day
        path = followup_stamps_path(root=root)
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, json.dumps(stamps, indent=2) + "\n")
    if kind == "invoice":
        stamp_id = str(item.get("id") or "").strip()
        if not stamp_id:
            raise JobBooksError("Follow-up id is missing.")
        stamps = load_followup_stamps(root=root)
        stamps[stamp_id] = day
        path = followup_stamps_path(root=root)
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, json.dumps(stamps, indent=2) + "\n")
        return day
    xlsx = Path(str(item.get("xlsx") or ""))
    field = str(item.get("stamp_field") or "").strip()
    if field not in {"review_asked_on", "followup_sent_3_on", "followup_sent_7_on"}:
        raise JobBooksError("That follow-up cannot be marked done.")
    snap = read_snapshot(xlsx)
    raw_status = str(snap.get("status") or "").strip().casefold()
    status = normalize_status(raw_status) if raw_status else "open"
    mark_status(xlsx, status, **{field: day})
    return day


def note_paid(root, *, job_key: str, year: object = "", work: str = "") -> None:
    """Stamp last_paid_at so sort-by-newest follows a payment."""
    key = str(job_key or "").strip()
    if not key:
        return
    try:
        from job_books import job_folder

        folder = job_folder(key, root=root, year=year, work=work)
    except JobBooksError:
        return
    est = Path(folder) / "estimates"
    if not est.is_dir():
        return
    stamp = _now().isoformat(timespec="seconds")
    for xlsx in sorted(est.glob("*.xlsx")):
        if _skip_xlsx_name(xlsx.name) or xlsx.name.casefold().endswith(".emc.xlsx"):
            continue
        try:
            snap = read_snapshot(xlsx)
        except (OSError, ValueError):
            continue
        if not isinstance(snap, dict):
            continue
        snap["last_paid_at"] = stamp
        write_snapshot(xlsx, snap)


#where "last opened" times are kept. An app-state file beside last_estimate.json, never in a job folder: an
# estimates folder holds estimate files only ('s "same files" tests list them), and the file is this install's own.
OPENED_LOG_PATH = Path(__file__).resolve().parent / "estimate-opened.json"


def _opened_log(xlsx_path: Path) -> tuple[Optional[Path], str]:
    """(the opened log, this estimate's key in it). The key is the estimate's full path."""
    path = Path(xlsx_path)
    if not path.name:
        return None, ""
    try:
        key = str(path.resolve())
    except OSError:
        key = str(path)
    return OPENED_LOG_PATH, key


def _read_opened_log(path: Optional[Path]) -> dict:
    if path is None or not path.is_file():
        return {}
    try:
        import json

        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def opened_at(xlsx_path: Path) -> str:
    """When this estimate was last opened, from the opened log ("" when never)."""
    path, key = _opened_log(xlsx_path)
    return str(_read_opened_log(path).get(key) or "") if key else ""


def touch_opened(xlsx_path: Path) -> dict:
    """Note that an estimate was opened.: opening is read-only for the estimate itself. The time goes in the
 opened log (estimate-opened.json, an app-state file beside last_estimate.json); the estimate's own.emc.json is not rewritten, and no status
 or stage is stamped into it on open. Returns the snapshot as read, with the opened time added in memory."""
    snap = read_snapshot(xlsx_path)
    stamp = _now().isoformat(timespec="seconds")
    path, key = _opened_log(xlsx_path)
    if path is not None and key:
        import json

        from job_books import atomic_write_text

        log = _read_opened_log(path)
        log[key] = stamp
        try:
            atomic_write_text(path, json.dumps(log, indent=2, sort_keys=True) + "\n")
        except OSError:
            pass  # a log that cannot be written never blocks opening an estimate
    snap["last_opened_at"] = stamp
    return snap


def _apply_change_order_header(
    xlsx_path: Path,
    *,
    quote_label: str,
    customer: str,
    address: str,
    original_q: str,
) -> dict:
    """Write the CHANGE ORDER title. Skip the Change-to line when that cell is taken."""
    from openpyxl.styles import Font

    import job_quote_book as _jqb
    from job_books import atomic_write_bytes
    from pricing_engine import _lab_mode

    wb = load_workbook(xlsx_path)
    ws = None
    for name in wb.sheetnames:
        low = name.casefold()
        if low == "close" or "takeoff" in low or "shop" in low:
            continue
        ws = wb[name]
        break
    if ws is None:
        raise RuntimeError(f"No customer sheet on {xlsx_path.name}")
    a5 = str(ws["A5"].value or "")
    a6 = str(ws["A6"].value or "")
    if a6.casefold().startswith("change order"):
        cell = ws["A6"]
        row = 6
    elif a5.casefold().startswith("change order"):
        cell = ws["A5"]
        row = 5
    elif _lab_mode():
        cell = ws["A6"]
        row = 6
    else:
        cell = ws["A5"]
        row = 5
    under = ws.cell(row=row + 1, column=1)
    cell.value = _jqb.change_order_title(quote_label)
    skipped = bool(str(under.value or "").strip())
    if not skipped:
        under.value = _jqb.change_to_line(customer, address, original_q)
        under.font = Font(name="Calibri", size=10)
    buf = BytesIO()
    wb.save(buf)
    atomic_write_bytes(xlsx_path, buf.getvalue())
    info = {"change_to_line_skipped": skipped}
    if skipped:
        info["change_to_line_cell"] = under.coordinate
    return info


def save_estimate_snapshot(
    xlsx_path: Path,
    *,
    sheet_data: dict,
    adjusted: dict | None = None,
    selected_items: list | None = None,
    selected_total: object = None,
    job_key: str = "",
    last_name: str = "",
    year: object = None,
    work: str = "",
    status: str = "",
    root: Optional[Path] = None,
    change_order: dict | None = None,
    keep_quote_number: bool = False,
    customer_id: object = None,
) -> Path:
    """Write the sidecar. ``keep_quote_number`` ( update in place) keeps the number this version already has."""
    now = _now().isoformat(timespec="seconds")
    existing = read_snapshot(xlsx_path)
    # Round 19: a sidecar that belongs to another job (its work folder is set and is not this save's) is never
    # merged over: its Job name, work and status would be replaced in silence.
    from job_books import _normalize_work_slug as _work_slug

    _was = _work_slug(str(existing.get("work") or ""))
    if _was and str(work or "").strip() and _was != _work_slug(str(work)):
        raise JobBooksError(f"{xlsx_path.name} belongs to another job ({_was}); not saved over.")
    payload = {
        **existing,
        "customer_name": (sheet_data or {}).get("customer_name") or existing.get("customer_name") or "",
        "customer_address": (sheet_data or {}).get("customer_address") or existing.get("customer_address") or "",
        "customer_phone": " ".join(str(
            (sheet_data or {}).get("customer_phone") or existing.get("customer_phone") or ""
        ).split()),
        "job": (sheet_data or {}).get("job") or existing.get("job") or "",
        "customer_notes": (
            (sheet_data or {}).get("customer_notes")
            if (sheet_data or {}).get("customer_notes") is not None
            else existing.get("customer_notes") or ""
        ),
        "materials_rows": (
            list((sheet_data or {}).get("materials_rows") or [])
            if (sheet_data or {}).get("materials_rows") is not None
            else list(existing.get("materials_rows") or [])
        ),
        "sheet_data": sheet_data,
        "adjusted": adjusted if isinstance(adjusted, dict) and adjusted.get("items") else None,
        "selected_items": list(selected_items or []),
        "selected_total": selected_total,
        "job_key": job_key,
        "last_name": last_name,
        "year": str(year or ""),
        "work": work or "",
        "status": (
            normalize_status(status)
            if str(status or "").strip()
            else normalize_status(existing.get("status") or "open")
        ),
        "xlsx_name": xlsx_path.name,
        "updated_at": now,
        "last_opened_at": now,
        "created_at": existing.get("created_at") or now,
    }
    if isinstance(sheet_data, dict) and "job_name" in sheet_data:
        payload["job_name"] = " ".join(str(sheet_data.get("job_name") or "").split())
    if customer_id is not None:
        cid_clean = " ".join(str(customer_id).split())
        if cid_clean:
            payload["customer_id"] = cid_clean
        else:
            payload.pop("customer_id", None)
    _keep_saved_quote_terms(payload, existing, sheet_data, xlsx_path)
    from job_books import is_change_order_work

    is_co = change_order is not None or is_change_order_work(work)
    if is_co:
        payload["doc_kind"] = "change_order"
        payload["co_folder"] = work or ""
        if isinstance(change_order, dict):
            payload["change_order_of"] = {
                "original_xlsx": str(change_order.get("original_xlsx") or ""),
                "original_work": str(change_order.get("original_work") or ""),
                "original_quote": str(change_order.get("original_quote") or ""),
            }
        elif isinstance(existing.get("change_order_of"), dict):
            prior = existing["change_order_of"]
            payload["change_order_of"] = {
                "original_xlsx": str(prior.get("original_xlsx") or ""),
                "original_work": str(prior.get("original_work") or ""),
                "original_quote": str(prior.get("original_quote") or ""),
            }
        else:
            payload["change_order_of"] = {
                "original_xlsx": "",
                "original_work": "",
                "original_quote": "",
            }
    # Job + quote numbers on first real save (never TEST*).
    try:
        from test_paths import is_test_label

        customer = str(payload.get("customer_name") or "")
        if not is_test_label(job_key, last_name, customer):
            import job_quote_book as _jqb
            from job_books import job_folder

            jn = str(existing.get("job_number") or "").strip()
            if not jn and job_key:
                jn = _jqb.ensure_job_number(job_key, year=year or payload.get("year"), root=root)
            if jn:
                payload["job_number"] = jn
                try:
                    folder = job_folder(job_key, root=root, year=year or payload.get("year"), work=work)
                    _jqb.append_notes_job_number(folder / "NOTES.txt", jn)
                except Exception:
                    pass
            qn = str(existing.get("quote_number") or "").strip() if keep_quote_number else ""
            qn = qn or _jqb.ensure_quote_number(
                job_key,
                work or "",
                year=year or payload.get("year"),
                xlsx_name=xlsx_path.name,
                root=root,
            )
            if qn:
                payload["quote_number"] = qn
                if not is_co:
                    try:
                        from pricing_engine import apply_document_title
                        import job_quote_book as _jqb2

                        titled = apply_document_title(
                            xlsx_path.read_bytes(), _jqb2.estimate_title(qn)
                        )
                        from job_books import atomic_write_bytes

                        atomic_write_bytes(xlsx_path, titled)
                    except Exception:
                        pass
    except Exception:
        pass
    if is_co:
        co_of = payload.get("change_order_of") if isinstance(payload.get("change_order_of"), dict) else {}
        header = _apply_change_order_header(
            xlsx_path,
            quote_label=str(payload.get("quote_number") or ""),
            customer=str(payload.get("customer_name") or ""),
            address=str(payload.get("customer_address") or ""),
            original_q=str(co_of.get("original_quote") or ""),
        )
        payload["change_to_line_skipped"] = bool(header.get("change_to_line_skipped"))
        if header.get("change_to_line_skipped"):
            payload["change_to_line_cell"] = header.get("change_to_line_cell") or ""
        else:
            payload.pop("change_to_line_cell", None)
    import env_switch

    if env_switch.on("TRT_LEADS_V2") and not keep_quote_number and customer_id is None:
        import leads_v2

        leads_v2.attach_customer_id(payload)
    return write_snapshot(xlsx_path, payload)


# Shown when someone tries to invoice a lead stub or any file that is not a workbook.
ESTIMATE_REQUIRED_MESSAGE = (
    "A real estimate is required before an invoice can be made from this job."
)


class EstimateRequired(JobBooksError):
    """Invoice was asked for and there is no real estimate workbook.

 Screens show the message. The lead sidecar is left as it is.
 """


def is_real_estimate_workbook(path: Path) -> bool:
    """True when the path is an.xlsx zip a workbook reader can open."""
    file_path = Path(path)
    if file_path.suffix.casefold() != ".xlsx" or not file_path.is_file():
        return False
    try:
        with file_path.open("rb") as handle:
            return handle.read(4).startswith(b"PK")
    except OSError:
        return False


def require_real_estimate(path: Path) -> None:
    """Stop before a lead stub or other non-workbook is treated as an estimate."""
    if not is_real_estimate_workbook(path):
        raise EstimateRequired(ESTIMATE_REQUIRED_MESSAGE)


def estimate_start_from_path(path: Path) -> dict:
    """Name, address, and job folder from a lead stub. Does not write a file."""
    file_path = Path(path)
    snap: dict = {}
    if file_path.name.endswith(".emc.json") and file_path.is_file():
        try:
            import json

            raw = json.loads(file_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = None
        if isinstance(raw, dict):
            snap = raw
    else:
        snap = read_snapshot(file_path)
    job = " ".join(str(snap.get("job") or "").split())
    note = " ".join(str(snap.get("note") or "").split())
    return {
        "customer_name": " ".join(str(snap.get("customer_name") or "").split()),
        "customer_address": str(snap.get("customer_address") or "").strip(),
        "customer_phone": " ".join(str(snap.get("customer_phone") or sheet.get("customer_phone") or "").split()),
        "job": job or note,
        "note": note,
        "job_key": str(snap.get("job_key") or "").strip(),
        "work": str(snap.get("work") or "").strip(),
        "year": snap.get("year") or "",
        "last_name": str(snap.get("last_name") or "").strip(),
    }


def _estimate_invoice_bytes(path: Path) -> bytes:
    """Workbook bytes for an invoice. Zip errors stay an app message."""
    from openpyxl.utils.exceptions import InvalidFileException

    try:
        return workbook_as_invoice(Path(path).read_bytes())
    except (zipfile.BadZipFile, InvalidFileException, OSError) as exc:
        raise EstimateRequired(ESTIMATE_REQUIRED_MESSAGE) from exc


def invoice_filing_work(*, from_job: bool, job_work: str, typed_work: str) -> str:
    """Work folder a new invoice should use.

 A job or estimate uses that job's folder. A blank folder is returned
 empty so the caller can stop instead of opening a service-call folder.
 A standalone service call may use service-call.
 """
    if from_job:
        work = " ".join(str(job_work or "").split())
        if work:
            return work
        typed = " ".join(str(typed_work or "").split())
        if typed and typed.casefold() != "service-call":
            return typed
        return ""
    typed = " ".join(str(typed_work or "").split())
    return typed or "service-call"


def _void_after_failed_save(number: object, *, root=None) -> None:
    """Void an invoice whose file did not save, so it is not left as open AR.

 close.txt is recomputed through mark_void. A close-file error is logged
 and is not raised: the original save error is the one the desk should see.
 """
    import invoice_book as _ib

    try:
        _ib.mark_void(number, root=root)
    except _ib.ClosePaidSyncError as exc:
        _ib.note_close_sync_error("failed invoice save", exc)
    try:
        _ib.update_row(
            number,
            notes="save failed — invoice voided so it is not open AR",
            root=root,
        )
    except Exception:
        return


def create_invoice_from_estimate(
    xlsx_path: Path,
    *,
    force_new: bool = False,
    billed: Optional[float] = None,
    last_name: str = "",
    year: object = None,
    work: Optional[str] = None,
    job_key: str = "",
    root: Optional[Path] = None,
    inv_type: str = "final",
    notes: str = "",
) -> Path:
    """New Invoice workbook in invoices/. Estimate file is not moved or deleted.

 Allocates a company invoice number (ledger). A TEST* estimate gets a T- number in the TEST-only book and a TEST
 close.txt instead. Deposit/progress/final each get a fresh number. Does not write close.txt paid.

 A lead stub (``lead.emc.json`` only) is refused. No estimate workbook is written.
 """
    from test_paths import is_test_label

    import invoice_book as _ib
    import job_quote_book as _jqb
    from pricing_engine import apply_document_title

    require_real_estimate(xlsx_path)
    rec = hydrate_record(record_from_xlsx(xlsx_path))
    key = job_key or rec["job_key"]
    last = last_name or rec["last_name"] or "Customer"
    yyyy = year or rec["year"]
    inner = rec["work"] if work is None else work
    customer = str(rec.get("customer_name") or "")
    #read before this invoice is filed; a final invoice with no amount given bills the balance.
    final_parts = earlier_part_invoices(xlsx_path, root=root) \
        if str(inv_type or "final").strip().casefold() == "final" else []
    if billed is not None:
        amount = billed
    elif str(inv_type or "final").strip().casefold() == "final" and final_parts:
        amount = float(final_balance(rec.get("total"), final_parts))
    else:
        amount = rec.get("total")
    testish = is_test_label(key, last, customer)
    snap_early = read_snapshot(xlsx_path)
    # Accidental re-click: open existing, do not mint another company number.
    if not force_new:
        prior = str(snap_early.get("invoice_path") or "").strip()
        if prior and Path(prior).is_file():
            return Path(prior)
        prior_list = list(snap_early.get("invoice_paths") or [])
        for p in reversed(prior_list):
            if p and Path(p).is_file():
                return Path(p)

    data = _estimate_invoice_bytes(xlsx_path)

    job_number = ""
    quote_label = str(rec.get("quote_number") or snap_early.get("quote_number") or "")
    ledger_row = None
    test_root = None
    test_key = ""
    if testish:
        # (2026-11-18): a TEST estimate's invoice gets a T- row in the TEST-only book and a close.txt under the
        # TEST root, the same as a TEST service invoice. It never takes a company number, a job number, or
        # a quote number, and it never touches a real job folder.
        test_root = _ib.test_books_root()
        test_key = _test_invoice_job_key(key, last, str(rec.get("customer_address") or ""))
        ledger_row = _ib.allocate_invoice(
            job_key=test_key,
            work=str(inner or "") or "estimate",
            inv_type=inv_type or "final",
            amount=amount,
            status="open",
            notes=notes,
            estimate_quote=quote_label,
            customer=customer,
            root=test_root,
        )
        data = apply_document_title(data, f"Invoice #{ledger_row['number']}")
    if not testish:
        from job_books import require_save_work

        require_save_work(key, str(inner or ""))
        if key:
            job_number = _jqb.ensure_job_number(key, year=yyyy, root=root)
            try:
                from job_books import job_folder

                folder = job_folder(key, root=root, year=yyyy, work=inner or "")
                _jqb.append_notes_job_number(folder / "NOTES.txt", job_number)
            except Exception:
                pass
        if not quote_label and key:
            quote_label = _jqb.ensure_quote_number(
                key, inner or "", year=yyyy, xlsx_name=Path(xlsx_path).name, root=root
            )
        ledger_row = _ib.allocate_invoice(
            job_key=key,
            work=str(inner or ""),
            inv_type=inv_type or "final",
            amount=amount,
            status="open",
            notes=notes,
            estimate_quote=quote_label,
            job_number=job_number,
            root=root,
        )
        data = apply_document_title(data, _ib.invoice_title(ledger_row["number"]))

    kind = str(inv_type or "final").strip().casefold()
    if kind == "final":
        #earlier deposit / progress invoices are subtracted on the sheet, and the terms line shows the balance.
        data, balance = final_invoice_less_lines(data, final_parts)
        data = final_invoice_terms(data, total=balance)   #: the final invoice prints its own payment terms
        data = final_invoice_contact(data, customer)       #: the customer's current email and phone
        #the invoice prints its own day (the ledger row's date), not the estimate's
        data = final_invoice_date(data, (ledger_row or {}).get("date") or _date_today().isoformat())
    if kind in {"deposit", "progress"}:
        full = rec.get("total")
        if full in (None, ""):
            full = amount
        part = amount if amount not in (None, "") else full
        word = "Deposit" if kind == "deposit" else "Progress"
        desc = f"{word} — ${float(part):,.2f} of ${float(full):,.2f}"
        from pricing_engine import create_spreadsheet

        data = create_spreadsheet(
            str(rec.get("customer_name") or last),
            str(rec.get("customer_address") or ""),
            str(rec.get("job") or ""),
            [
                {
                    "description": desc,
                    "quantity": 1,
                    "unit_price": float(part),
                    "total": float(part),
                }
            ],
            float(part),
            "INVOICE",
        )
        if ledger_row is not None:
            title = f"Invoice #{ledger_row['number']}" if testish else _ib.invoice_title(ledger_row["number"])
            data = apply_document_title(data, title)

    try:
        path = save_books_xlsx(
            data,
            "INVOICE",
            job_key=key,
            last_name=last,
            billed=amount,
            year=yyyy,
            work=inner,
            root=root,
            force_new=force_new,
            customer_name=customer,
        )
    except Exception:
        if ledger_row is not None:
            _void_after_failed_save(ledger_row["number"], root=test_root if testish else root)
        raise
    if testish and ledger_row is not None:
        from job_books import job_folder, note_invoice_on_close

        # The TEST close file, billed from the TEST book. Same merge as a real job.
        work_t = str(ledger_row.get("work") or "estimate")
        test_folder = job_folder(test_key, root=test_root, year=yyyy, work=work_t)
        note_invoice_on_close(
            test_folder / "close.txt",
            job_key=test_key,
            work=work_t,
            last_name=last,
            billed=amount,
            root=test_root,
        )
    snap = read_snapshot(xlsx_path)
    # invoice generate success → won (not invoiced).
    snap["status"] = "won"
    _stamp_stage(snap, "won")
    snap["invoice_path"] = str(path)
    invoices = list(snap.get("invoice_paths") or [])
    invoices.append(str(path))
    snap["invoice_paths"] = invoices
    if job_number:
        snap["job_number"] = job_number
    if quote_label:
        snap["quote_number"] = quote_label
    if ledger_row:
        snap["invoice_number"] = ledger_row["number"]
        snap.setdefault("invoice_numbers", [])
        nums = list(snap.get("invoice_numbers") or [])
        nums.append(ledger_row["number"])
        snap["invoice_numbers"] = nums
    if "created_at" not in snap:
        snap["created_at"] = _file_when(xlsx_path).isoformat(timespec="seconds")
    # Best-effort customer PDF — never fails the invoice xlsx save. Skipped
    # entirely under the unittest suite (see _called_from_unittest) so a slow
    # real soffice conversion never changes a saved xlsx's embedded
    # timestamp between two back-to-back test calls.
    pdf_path = None
    if not _called_from_unittest():
        try:
            pdf_path = export_pdf.customer_pdf(path)
        except Exception:
            pdf_path = None
        if pdf_path is not None:
            snap["invoice_pdf_path"] = str(pdf_path)
            snap.pop("invoice_pdf_warning", None)
        else:
            snap["invoice_pdf_warning"] = invoice_pdf_warning(export_pdf.last_skip_reason())
            snap.pop("invoice_pdf_path", None)
    write_snapshot(xlsx_path, snap)
    if ledger_row is not None and testish:
        _ib.set_row_files(
            ledger_row["number"],
            xlsx_path=str(path),
            pdf_path=str(pdf_path) if pdf_path else "",
            root=test_root,
        )
    elif ledger_row is not None:
        _ib.update_row(
            ledger_row["number"],
            xlsx_path=str(path),
            pdf_path=str(pdf_path) if pdf_path else "",
            root=root,
        )
    return path


def _folder_safe_key(text: str) -> str:
    """'TEST Smoke payment check' -> 'TEST-Smoke-payment-check': spaces become hyphens; anything else off the
 job-key pattern (slashes, dots, punctuation) is dropped. Letters, digits, hyphens and one underscore stay."""
    import re

    key = re.sub(r"\s+", "-", str(text or "").strip())
    key = re.sub(r"[^A-Za-z0-9_-]", "", key)
    if key.count("_") > 1:
        head, _, tail = key.partition("_")
        key = head + "_" + tail.replace("_", "-")
    return re.sub(r"-{2,}", "-", key).strip("-_")


def _test_invoice_job_key(job_key: str, last_name: str, customer_address: str) -> str:
    """Folder-safe job key for a TEST invoice. It always starts with TEST.

 (2026-11-18): a typed TEST folder name with spaces ("TEST Smoke payment check") was dropped for the
 generic "TEST-invoice", so unrelated TEST invoices shared one close.txt. It is kept, made folder-safe.
 "TEST-invoice" is the last resort only when nothing usable is left.
 """
    from job_books import _job_key_ok, build_job_key
    from test_paths import is_test_label

    def _tested(raw: str) -> str:
        key = str(raw or "").strip()
        if key and not is_test_label(key):
            key = f"TEST-{key}"
        return key

    typed = str(job_key or "").strip()
    # A slash or ".." is a path, never salvaged. Spaces and punctuation are.
    path_like = "/" in typed or "\\" in typed or ".." in typed
    candidates = (typed,) if path_like else (typed, _folder_safe_key(typed))
    if typed:
        for candidate in candidates:
            key = _tested(candidate)
            if key and _job_key_ok(key):
                return key
        if path_like:
            return "TEST-invoice"
    try:
        raw_built = build_job_key(last_name, customer_address)
    except Exception:
        raw_built = ""
    built = _tested(raw_built) if raw_built and raw_built != "job" else ""
    if built and _job_key_ok(built):
        return built
    return "TEST-invoice"


def create_standalone_invoice(
    *,
    customer_name: str,
    customer_address: str = "",
    job_description: str = "",
    amount: object = None,
    line_items: list | None = None,
    job_key: str = "",
    last_name: str = "",
    year: object = None,
    work: str = "",
    inv_type: str = "service",
    notes: str = "",
    customer_notes: str = "",
    root: Optional[Path] = None,
    assign_job_number: bool = False,
) -> tuple[Path, dict | None]:
    """Service / day-rate invoice. May have no estimate. Company ledger number always (non-TEST).

 Job number only when ``assign_job_number`` and a real ``job_key`` is used.
 ``customer_notes`` prints in the Notes block under the total.

 A TEST invoice never takes a company number or touches a real job folder. It gets a
 T- row in the TEST-only book and a close.txt under the TEST root
 (``invoice_book.test_books_root``, ), so paid-to-close can be tried on it.
 ``root`` is not used for a TEST invoice.
 """
    from test_paths import is_test_label, sandbox as test_sandbox

    import invoice_book as _ib
    import job_quote_book as _jqb
    from pricing_engine import apply_document_title, create_spreadsheet

    last = last_name or last_name_from_customer(customer_name) or "Customer"
    key = str(job_key or "").strip()
    work_s = str(work or "").strip() or "service-call"
    if year in (None, ""):
        from datetime import date as _d

        year = _d.today().year
    # A TEST label keeps this a TEST invoice whichever box it was typed in: the job folder, the customer,
    # or the job words (lab #1079). In the job words it is the whole word TEST in capitals,
    # so "Test and replace GFCI outlets" stays a real invoice.
    from invoice_customer_guard import job_words_are_test

    testish = is_test_label(key, last, customer_name) or job_words_are_test(job_description)
    if not key and not testish:
        from job_books import build_job_key

        key = build_job_key(last, customer_address)
    try:
        total = round(float(amount), 2) if amount not in (None, "") else 0.0
    except (TypeError, ValueError):
        total = 0.0
    items = list(line_items or [])
    if not items and total:
        items = [
            {
                "description": job_description or "Service call",
                "quantity": 1,
                "unit_price": total,
                "total": total,
            }
        ]
    # The job words print on the invoice unless they are already its only
    # line. Line items alone do not say what work was done.
    job_words = str(job_description or "").strip()
    only_line = (
        str((items[0] or {}).get("description") or "").strip() if len(items) == 1 else None
    )
    show_job = bool(job_words) and job_words != only_line
    job_number = ""
    ledger_row = None
    title = "Invoice"
    test_root = None
    test_key = ""
    if testish:
        test_root = _ib.test_books_root()
        test_key = _test_invoice_job_key(key, last, customer_address)
        ledger_row = _ib.allocate_invoice(
            job_key=test_key,
            work=work_s,
            inv_type=inv_type or "service",
            amount=total,
            status="open",
            notes=notes,
            root=test_root,
        )
        title = f"Invoice #{ledger_row['number']}"
    else:
        if assign_job_number and key:
            job_number = _jqb.ensure_job_number(key, year=year, root=root)
        ledger_row = _ib.allocate_invoice(
            job_key=key,
            work=work_s if key else "",
            inv_type=inv_type or "service",
            amount=total,
            status="open",
            notes=notes,
            job_number=job_number,
            root=root,
        )
        title = _ib.invoice_title(ledger_row["number"])
    data = create_spreadsheet(
        customer_name,
        customer_address,
        job_description or "Service call",
        items,
        total,
        "INVOICE",
        document_title=title,
        customer_notes=str(customer_notes or notes or "").strip(),
        include_job_on_sheet=show_job,
    )
    data = apply_document_title(data, title)
    if key and not testish:
        try:
            path = save_books_xlsx(
                data,
                "INVOICE",
                job_key=key,
                last_name=last,
                billed=total,
                year=year,
                work=work_s,
                root=root,
                force_new=True,
                customer_name=customer_name,
            )
        except Exception:
            if ledger_row is not None:
                _void_after_failed_save(ledger_row["number"], root=root)
            raise
        if job_number:
            try:
                from job_books import job_folder

                folder = job_folder(key, root=root, year=year, work=work_s)
                _jqb.append_notes_job_number(folder / "NOTES.txt", job_number)
            except Exception:
                pass
    else:
        from job_books import books_filename, versioned_xlsx_path

        dest = test_sandbox("estimator") / "invoices"
        dest.mkdir(parents=True, exist_ok=True)
        path = versioned_xlsx_path(
            dest, books_filename("Invoice", key or "service", last), data, force_new=True
        )
        path.write_bytes(data)
        if test_root is not None:
            from job_books import job_folder, note_invoice_on_close

            # The TEST close file, billed from the TEST book. Same merge as a real job.
            test_folder = job_folder(test_key, root=test_root, year=year, work=work_s)
            note_invoice_on_close(
                test_folder / "close.txt",
                job_key=test_key,
                work=work_s,
                last_name=last,
                billed=total,
                root=test_root,
            )
    pdf_path = None
    if not _called_from_unittest():
        try:
            pdf_path = export_pdf.customer_pdf(path)
        except Exception:
            pdf_path = None
    if test_root is not None:
        ledger_row = _ib.set_row_files(
            ledger_row["number"],
            xlsx_path=str(path),
            pdf_path=str(pdf_path) if pdf_path else "",
            root=test_root,
        )
    elif ledger_row is not None:
        _ib.update_row(
            ledger_row["number"],
            xlsx_path=str(path),
            pdf_path=str(pdf_path) if pdf_path else "",
            root=root,
        )
        for r in _ib.list_rows(root=root):
            if int(r.get("number") or 0) == int(ledger_row["number"]):
                ledger_row = r
                break
    return path, ledger_row


def create_change_order_from_estimate(
    xlsx_path: Path,
    *,
    amount: object,
    description: str = "",
    notes: str = "",
    last_name: str = "",
    year: object = None,
    work: Optional[str] = None,
    job_key: str = "",
    root: Optional[Path] = None,
    status: str = "draft",
) -> tuple[Path, dict | None]:
    """New ChangeOrder workbook under estimates/. Does not write close.txt billed.

 Allocates a company CO number unless TEST*. Status starts draft (or approved).
 """
    from test_paths import is_test_label

    import change_order_book as _cob
    import job_quote_book as _jqb
    from pricing_engine import apply_document_title, create_spreadsheet

    rec = hydrate_record(record_from_xlsx(xlsx_path))
    key = job_key or rec["job_key"]
    last = last_name or rec["last_name"] or "Customer"
    yyyy = year or rec["year"]
    inner = rec["work"] if work is None else work
    customer = str(rec.get("customer_name") or "")
    address = str(rec.get("customer_address") or "")
    testish = is_test_label(key, last, customer)
    try:
        total = round(float(amount), 2)
    except (TypeError, ValueError) as exc:
        raise JobBooksError("Change-order amount must be a number.") from exc
    desc = " ".join(str(description or "").split()) or "Change order"
    job_txt = str(rec.get("job") or "").strip()
    if job_txt and desc == "Change order":
        job_line = f"Change order — {job_txt}"
    else:
        job_line = desc
    items = [
        {
            "description": desc,
            "quantity": 1,
            "unit_price": total,
            "total": total,
        }
    ]
    snap_early = read_snapshot(xlsx_path)
    quote_label = str(rec.get("quote_number") or snap_early.get("quote_number") or "")
    job_number = str(rec.get("job_number") or snap_early.get("job_number") or "")
    st = str(status or "draft").strip().casefold()
    if st not in _cob.CO_STATUSES:
        st = "draft"
    ledger_row = None
    title = "Change Order"
    if not testish:
        if key and not job_number:
            job_number = _jqb.ensure_job_number(key, year=yyyy, root=root)
        if not quote_label and key:
            quote_label = _jqb.ensure_quote_number(
                key, inner or "", year=yyyy, xlsx_name=Path(xlsx_path).name, root=root
            )
        ledger_row = _cob.allocate_change_order(
            job_key=key,
            work=str(inner or ""),
            amount=total,
            status=st,
            description=desc,
            notes=notes,
            base_estimate=str(xlsx_path),
            estimate_quote=quote_label,
            job_number=job_number,
            root=root,
        )
        title = _cob.change_order_title(ledger_row["number"])
    data = create_spreadsheet(
        customer,
        address,
        job_line,
        items,
        total,
        "ESTIMATE",
        document_title=title,
    )
    data = apply_document_title(data, title)
    path = save_books_xlsx(
        data,
        "CHANGE_ORDER",
        job_key=key,
        last_name=last,
        billed=None,
        year=yyyy,
        work=inner,
        root=root,
        force_new=True,
        customer_name=customer,
    )
    snap = read_snapshot(xlsx_path)
    cos = list(snap.get("change_order_paths") or [])
    cos.append(str(path))
    snap["change_order_paths"] = cos
    if ledger_row:
        nums = list(snap.get("change_order_numbers") or [])
        nums.append(ledger_row["number"])
        snap["change_order_numbers"] = nums
    if job_number:
        snap["job_number"] = job_number
    if quote_label:
        snap["quote_number"] = quote_label
    # Creating a CO implies the job was won.
    if normalize_status(snap.get("status")) == "open":
        snap["status"] = "won"
    write_snapshot(xlsx_path, snap)
    pdf_path = None
    if not _called_from_unittest():
        try:
            pdf_path = export_pdf.customer_pdf(path)
        except Exception:
            pdf_path = None
    if ledger_row is not None:
        try:
            _cob.update_row(
                ledger_row["number"],
                xlsx_path=str(path),
                pdf_path=str(pdf_path) if pdf_path else "",
                root=root,
            )
            refreshed = _cob.get_row(ledger_row["number"], root=root)
            if refreshed:
                ledger_row = refreshed
        except Exception:
            pass
    return path, ledger_row


def create_invoice_from_change_order(
    co_number: int,
    *,
    root: Optional[Path] = None,
    notes: str = "",
) -> tuple[Path, dict | None]:
    """Bill an approved change order as invoice type ``change``. No close.txt paid."""
    from test_paths import is_test_label

    import change_order_book as _cob
    import invoice_book as _ib
    from pricing_engine import apply_document_title

    row = _cob.get_row(co_number, root=root)
    if row is None:
        raise JobBooksError(f"Change order #{int(co_number)} is not in the book.")
    st = str(row.get("status") or "").casefold()
    if st == "void":
        raise JobBooksError(f"Change order #{int(co_number)} is void.")
    if st == "invoiced" and row.get("invoice_path") and Path(str(row["invoice_path"])).is_file():
        return Path(str(row["invoice_path"])), row
    if st not in {"approved", "invoiced"}:
        raise JobBooksError(
            f"Change order #{int(co_number)} must be approved before invoicing."
        )
    xlsx = str(row.get("xlsx_path") or "").strip()
    if not xlsx or not Path(xlsx).is_file():
        raise JobBooksError(f"Change order #{int(co_number)} has no spreadsheet on disk.")
    key = str(row.get("job_key") or "")
    work = str(row.get("work") or "")
    amount = row.get("amount")
    customer = ""
    last = "Customer"
    # Prefer base estimate snapshot for customer name / year.
    base = str(row.get("base_estimate") or "").strip()
    year = None
    if base and Path(base).is_file():
        try:
            est = hydrate_record(record_from_xlsx(Path(base)))
            customer = str(est.get("customer_name") or "")
            last = str(est.get("last_name") or last)
            year = est.get("year")
            if not work:
                work = str(est.get("work") or "")
        except Exception:
            pass
    testish = is_test_label(key, last, customer)
    data = workbook_as_invoice(Path(xlsx).read_bytes())
    ledger_row = None
    if not testish:
        note_bits = [str(notes or "").strip(), f"CO #{int(co_number)}"]
        if row.get("description"):
            note_bits.append(str(row["description"]))
        ledger_row = _ib.allocate_invoice(
            job_key=key,
            work=work,
            inv_type="change",
            amount=amount,
            status="open",
            notes=" · ".join(b for b in note_bits if b),
            estimate_quote=str(row.get("estimate_quote") or ""),
            job_number=str(row.get("job_number") or ""),
            root=root,
        )
        data = apply_document_title(data, _ib.invoice_title(ledger_row["number"]))
    path = save_books_xlsx(
        data,
        "INVOICE",
        job_key=key,
        last_name=last,
        billed=amount if amount not in (None, "") else None,
        year=year,
        work=work,
        root=root,
        force_new=True,
        customer_name=customer,
    )
    pdf_path = None
    if not _called_from_unittest():
        try:
            pdf_path = export_pdf.customer_pdf(path)
        except Exception:
            pdf_path = None
    if ledger_row is not None:
        try:
            _ib.update_row(
                ledger_row["number"],
                xlsx_path=str(path),
                pdf_path=str(pdf_path) if pdf_path else "",
                root=root,
            )
        except Exception:
            pass
        try:
            _cob.mark_invoiced(
                int(co_number),
                invoice_number=ledger_row["number"],
                invoice_path=str(path),
                root=root,
            )
        except Exception:
            pass
        # Link invoice onto base estimate sidecar when present.
        if base and Path(base).is_file():
            try:
                snap = read_snapshot(Path(base))
                snap["status"] = "won"
                snap["invoice_path"] = str(path)
                invoices = list(snap.get("invoice_paths") or [])
                invoices.append(str(path))
                snap["invoice_paths"] = invoices
                nums = list(snap.get("invoice_numbers") or [])
                nums.append(ledger_row["number"])
                snap["invoice_numbers"] = nums
                snap["invoice_number"] = ledger_row["number"]
                write_snapshot(Path(base), snap)
            except Exception:
                pass
        refreshed = _cob.get_row(int(co_number), root=root)
        if refreshed:
            row = refreshed
    return path, ledger_row or row
