"""Year-end Schedule C totals for TurboTax Self-Employed.

Reads the books folder and the mileage log. Writes nothing. Does not open
the live company book. A SQLite or XML book is copied first, and missing
lines are filled from that copy. The current-year book under _SYSTEM/gnucash
wins. The same name in the books folder is used only when that file is not
there. A backup is used only when neither file is there. A file with no
transactions is not used.
"""

from __future__ import annotations

import csv
import json
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path

import auto_sort
import irs_mileage_rates
import mileage_log as ml
import practice_book
from finance_start import finance_scope_note, finance_visible, finance_year


def year_is_shown(year: object) -> bool:
    """True when this page may build and download that year."""
    try:
        return int(year) >= finance_year()
    except (TypeError, ValueError):
        return False


def year_page_note(year: object) -> str:
    """The year note. A year before the finance start names that year."""
    if year_is_shown(year):
        return finance_scope_note()
    try:
        asked = int(year)
    except (TypeError, ValueError):
        asked = year
    return (
        f"{finance_scope_note()} "
        f"{asked} stays in the old books, so there is no file to download for {asked}."
    )

HOME_OFFICE_NOTE = "Simplified home office. Utilities stay personal."
NEC_NOTE = "No 1099-NEC list this year."
STARLINK_NOTE = "Internet service at 95%."
MUSIC_NOTE = ""
INTEREST_NOTE = "Business share of the ExampleCU truck-loan interest."
TOOL_CAP = Decimal("2500.00")
_LINE_ORDER = (
    "1", "4", "8", "9", "10", "11", "15", "16b", "18", "20a", "22", "23", "24b", "25", "27a", "30", "38",
)
_TOOL_WORD = re.compile(r"\b(tool|tools|reusable)\b", re.IGNORECASE)
_SOFTWARE_WORD = re.compile(r"\b(software|icloud|adobe|capcut|microsoft|quickbooks|app)\b", re.IGNORECASE)
_CARD_WORD = re.compile(r"\b(card|visa|mastercard|amex|stripe|paypal)\b", re.IGNORECASE)
_TRUCK_WORD = re.compile(r"\btruck\b", re.IGNORECASE)


def _shop_note(key: str, default: str) -> str:
    """Note from the shop profile. The default is this install's line."""
    try:
        from shop_profiles import schedule_note
    except Exception:
        return default
    return schedule_note(key, default)


class ScheduleCError(Exception):
    """The books folder could not be read. Nothing was written."""


def _q(amount: Decimal) -> str:
    return f"{amount.quantize(Decimal('0.01')):.2f}"


def _dec(value: object) -> Decimal:
    from money import money

    got = money(value)
    if got is None:
        return Decimal("0.00")
    return got


def _year_text(year: int) -> str:
    try:
        year_n = int(year)
    except (TypeError, ValueError) as exc:
        raise ScheduleCError("Enter a 4-digit year.") from exc
    if year_n < 1990 or year_n > 2100:
        raise ScheduleCError("Enter a 4-digit year.")
    return f"{year_n:04d}"


def _read_json(path: Path) -> dict:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ScheduleCError(f"{path.name} could not be read. Nothing was written. ({exc})") from exc
    if not isinstance(raw, dict):
        raise ScheduleCError(f"{path.name} could not be read. Nothing was written.")
    return raw


def invoice_rows(root: Path) -> list[dict] | None:
    """Invoice-book rows for one books folder. None when that file is not there."""
    return _invoice_rows(root)


def _invoice_rows(root: Path) -> list[dict] | None:
    path = root / "_SYSTEM" / "invoice-book.json"
    if not path.is_file():
        return None
    raw = _read_json(path)
    rows = raw.get("rows") or []
    if not isinstance(rows, list):
        raise ScheduleCError("invoice-book.json could not be read. Nothing was written.")
    return [row for row in rows if isinstance(row, dict)]


def _kept_and_cost(item: dict) -> tuple[Decimal, Decimal, bool]:
    """Fee the customer paid, Stripe's cost, and whether this entry recorded a fee."""
    has_fee = any(key in item and item.get(key) not in (None, "") for key in ("processing_fee", "fee", "stripe_fee"))
    if "processing_fee" in item and item.get("processing_fee") not in (None, ""):
        kept = _dec(item.get("processing_fee"))
    elif "fee" in item and item.get("fee") not in (None, ""):
        kept = _dec(item.get("fee"))
    else:
        kept = Decimal("0.00")
    if "stripe_fee" in item and item.get("stripe_fee") not in (None, ""):
        cost = _dec(item.get("stripe_fee"))
    else:
        cost = kept
    return kept, cost, has_fee


def _paid_in_year(rows: list[dict], year: str) -> tuple[Decimal, Decimal]:
    """Gross is what the customer paid, including the card fee that was kept.

 Commissions are Stripe's cost on each payment. A later payment must not
 wipe an earlier fee. When the entries have no fee, the row fee counts once.
 """
    gross = Decimal("0.00")
    fees = Decimal("0.00")
    for row in rows:
        if str(row.get("status") or "").strip().casefold() == "void":
            continue
        payments = row.get("payments") or []
        if isinstance(payments, list) and payments:
            kept_sum = Decimal("0.00")
            cost_sum = Decimal("0.00")
            in_year = False
            saw_fee = False
            for item in payments:
                if not isinstance(item, dict):
                    continue
                day = str(item.get("paid_date") or item.get("date") or "")
                if not day.startswith(year) or not finance_visible(day):
                    continue
                in_year = True
                gross += _dec(item.get("amount"))
                kept, cost, has_fee = _kept_and_cost(item)
                if has_fee:
                    saw_fee = True
                    kept_sum += kept
                    cost_sum += cost
            if in_year and not saw_fee:
                row_fee = _dec(row.get("processing_fee"))
                kept_sum += row_fee
                cost_sum += row_fee
            gross += kept_sum
            fees += cost_sum
            continue
        day = str(row.get("paid_date") or "")
        if not day.startswith(year) or not finance_visible(day):
            continue
        row_fee = _dec(row.get("processing_fee"))
        gross += _dec(row.get("amount_paid")) + row_fee
        fees += row_fee
    return gross, fees


def _close_paid(root: Path, year: str) -> Decimal:
    jobs = root / year / "jobs"
    if not finance_visible(f"{year}-01-01") or not jobs.is_dir():
        return Decimal("0.00")
    total = Decimal("0.00")
    for path in sorted(jobs.rglob("close.txt")):
        if not path.is_file() or path.suffix.casefold() == ".gnucash":
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise ScheduleCError(f"{path.name} could not be read. Nothing was written. ({exc})") from exc
        for line in text.splitlines():
            if line.startswith("paid="):
                total += _dec(line.split("=", 1)[1].strip())
                break
    return total


def _rules(root: Path) -> list:
    local = root / "auto-sort-rules.csv"
    path = local if local.is_file() else practice_book.FIXTURE_DIR / "auto-sort-rules.csv"
    if not path.is_file():
        raise ScheduleCError("The sort rules are missing. Nothing was written.")
    return auto_sort.load_rules(path)


def _finance_dirs(root: Path, year: str) -> list[Path]:
    found = []
    for name in ("Finances", "finances"):
        path = root / year / name
        if path.is_dir():
            found.append(path)
    return found


def _is_bank_fee(account: str) -> bool:
    text = account.casefold()
    return "bank / venmo fees" in text or text.endswith("bank fees")


def _expense_splits(root: Path, year: str) -> tuple[Decimal, Decimal, Decimal, Decimal, Decimal]:
    """Advertising, Internet service, phone, full truck-loan charges, and bank fees.

 A finance charge that lands in two feeds (same date, amount, and memo)
 counts once, at the full charge, not the 90% sort split.
 """
    advertising = Decimal("0.00")
    starlink = Decimal("0.00")
    phone = Decimal("0.00")
    interest = Decimal("0.00")
    bank = Decimal("0.00")
    seen_interest: set[tuple[str, str, str]] = set()
    folders = _finance_dirs(root, year)
    if not folders:
        return advertising, starlink, phone, interest, bank
    rules = _rules(root)
    known = practice_book.known_accounts()
    for folder in folders:
        try:
            charges = auto_sort.load_charges(folder)
        except auto_sort.AutoSortError as exc:
            raise ScheduleCError(str(exc)) from exc
        for charge in charges:
            if not str(charge.date).startswith(year) or not finance_visible(charge.date):
                continue
            try:
                decision = auto_sort.sort_charge(charge, rules, known)
            except auto_sort.AutoSortError as exc:
                raise ScheduleCError(str(exc)) from exc
            if decision.disposition != "book":
                continue
            memo = decision.memo.casefold()
            loan = False
            for split in decision.splits:
                if split.side != "debit" or split.kind != "expense":
                    continue
                amount = _dec(split.amount)
                account = split.account
                if "GEAR-ads" in account or "Advertising" in account:
                    advertising += amount
                if "Phone / software" in account:
                    phone += amount
                    if "starlink" in memo:
                        starlink += amount
                if _is_bank_fee(account):
                    bank += amount
                if "Truck loan interest" in account:
                    loan = True
            if loan:
                full = abs(_dec(charge.amount))
                key = (str(charge.date), f"{full:.2f}", memo)
                if key not in seen_interest:
                    seen_interest.add(key)
                    interest += full
    return advertising, starlink, phone, interest, bank


def _main_truck_use(year: int) -> tuple[str, str, str, str]:
    """Main truck name, business percent, and whether that percent is exact."""
    summary = ml.year_summary(year)
    for truck in summary.get("vehicles") or []:
        if truck.get("main"):
            return (
                str(truck.get("name") or "Main truck"),
                str(truck.get("business_use_pct") or ""),
                str(truck.get("miles_status") or ""),
                str(truck.get("miles_note") or ""),
            )
    return "", "", "", ""


def _over_percent_warning(pct: object) -> str:
    """The mileage-log warning when business miles exceed the odometer change."""
    text = str(pct or "").strip()
    if not text:
        return ""
    try:
        number = Decimal(text)
    except InvalidOperation:
        return ""
    if number > 100:
        return "Check the odometer readings"
    return ""


def vehicle_percent_label(pct: object) -> str:
    """The vehicle-table cell. Over 100% is a readings warning, not a tax percent."""
    text = str(pct or "").strip()
    if not text:
        return "—"
    warning = _over_percent_warning(text)
    if warning:
        return warning
    return f"{text}%"


def csv_business_percent(pct: object) -> str:
    """CSV percent column. Over 100% uses the same warning as the mileage CSV."""
    text = str(pct or "").strip()
    return _over_percent_warning(text) or text


def interest_share(charges: Decimal, year: int) -> tuple[str, str]:
    """Business share of truck-loan interest. Same result as the Schedule C line."""
    return _interest_share(charges, year)


def _interest_share(charges: Decimal, year: int) -> tuple[str, str]:
    """Business share uses the main truck percent only when the readings are exact.

 January 1 and December 31 make an exact percent, and that percent is applied.
 An estimated percent, or a percent that needs a readings check, is named in
 the note and is not applied. A missing percent stays blank.
 """
    interest = _shop_note("interest", INTEREST_NOTE)
    if charges <= 0:
        return _q(Decimal("0.00")), interest
    name, percent, status, note = _main_truck_use(year)
    if status != "exact" or not percent:
        if status == "estimated" and percent:
            return "", (
                f"{interest} {name} is {percent}% business between the readings. "
                "That percent is estimated, so the interest share stays blank. "
                f"{note}"
            ).strip()
        if status == "check":
            return "", (
                f"{interest} The readings need a check, so the interest share stays blank. "
                f"{note}"
            ).strip()
        extra = f" {note}" if note else ""
        return "", f"{interest} The business percent is not in the mileage log.{extra}"
    pct_n = _dec(percent)
    if pct_n > 100:
        return "", f"{interest} Check the odometer readings."
    share = (charges * pct_n / Decimal(100)).quantize(Decimal("0.01"))
    detail = f"{interest} {name} is {percent}% business this year."
    return _q(share), detail


def _trip_miles(value: object) -> Decimal:
    text = str(value or "").strip()
    if not text:
        return Decimal("0")
    try:
        number = Decimal(text)
    except InvalidOperation:
        return Decimal("0")
    if number <= 0:
        return Decimal("0")
    return number


def _cents(amount: Decimal) -> Decimal:
    """Round once to cents, half to even.

 A single rate for the year matches the old total: add the miles, multiply
 once, then round. Several rates add each miles-times-rate first, then
 round that truck once the same way.
 """
    return amount.quantize(Decimal("0.01"))


def _short_date(iso: str) -> str:
    label = ml.friendly_date(iso)
    if "," in label:
        return label.split(",", 1)[0]
    return label


def _uncovered_note(trips: list[tuple[str, Decimal]]) -> str:
    totals: dict[str, Decimal] = {}
    for iso, miles in trips:
        totals[iso] = totals.get(iso, Decimal("0")) + miles
    bits = [
        f"{totals[iso].quantize(Decimal('0.1')):.1f} mi on {_short_date(iso)}"
        for iso in sorted(totals)
    ]
    if not bits:
        return "Some business miles have no IRS rate for that date."
    if len(bits) == 1:
        listed = bits[0]
    else:
        listed = ", ".join(bits[:-1]) + " and " + bits[-1]
    return f"{listed} have no IRS rate."


def vehicles(year: int) -> tuple[list[dict], str, str]:
    """Vehicle rows, the standard-mileage deduction, and the mileage note."""
    return _vehicles(year)


def _vehicles(year: int) -> tuple[list[dict], str, str]:
    """Line 9 is each standard-method trip's miles times the rate on its date."""
    summary = ml.year_summary(year)
    ranges = ml.irs_rates_for_year(year)
    trucks = {row["id"]: row for row in summary.get("vehicles") or []}
    raw: dict[str, Decimal] = {}
    uncovered_trips: list[tuple[str, Decimal]] = []
    for trip in ml.trips_in_year(year):
        if trip.get("status") != "complete":
            continue
        truck = trucks.get(str(trip.get("vehicle") or "").strip())
        if truck is None or truck.get("method") != "standard":
            continue
        miles = _trip_miles(trip.get("miles"))
        if miles <= 0:
            continue
        rate_text = ml.rate_on(trip.get("date"))
        if not rate_text:
            rate_text = irs_mileage_rates.business_rate_on(trip.get("date"))
        if not rate_text:
            uncovered_trips.append((str(trip.get("date") or "")[:10], miles))
            continue
        vid = str(truck["id"])
        raw[vid] = raw.get(vid, Decimal("0")) + (miles * Decimal(rate_text))
    amounts = {vid: _cents(got) for vid, got in raw.items()}
    rows = []
    deduction = Decimal("0.00")
    for truck in summary.get("vehicles") or []:
        miles = _dec(truck.get("miles"))
        odo = str(truck.get("vehicle_miles") or "")
        percent = str(truck.get("business_use_pct") or "")
        method = str(truck.get("method") or "")
        row_deduction = ""
        if truck["id"] in amounts:
            got = amounts[truck["id"]]
            deduction += got
            row_deduction = _q(got)
        if miles <= 0 and not odo:
            continue
        rows.append({
            "name": truck.get("name") or "",
            "method": method,
            "business_miles": f"{miles:.1f}",
            "span_business_miles": str(truck.get("span_business_miles") or ""),
            "odometer_miles": odo,
            "business_percent": percent,
            "deduction": row_deduction,
            "miles_status": str(truck.get("miles_status") or ""),
            "miles_note": str(truck.get("miles_note") or ""),
        })
    note = ""
    uncovered = sum((miles for _iso, miles in uncovered_trips), Decimal("0"))
    gap = _uncovered_note(uncovered_trips) if uncovered_trips else ""
    if not ranges:
        covered = bool(
            irs_mileage_rates.business_rate_on(f"{int(year):04d}-01-01")
            or irs_mileage_rates.business_rate_on(f"{int(year):04d}-07-01")
        )
        if deduction > 0:
            note = gap if uncovered > 0 else ""
            deduction_text = _q(deduction)
        elif not covered:
            note = "No IRS standard mileage rate is on file for this year."
            deduction_text = ""
        else:
            note = gap
            deduction_text = ""
    elif uncovered > 0 and deduction == 0:
        note = gap
        deduction_text = ""
    else:
        if uncovered > 0:
            note = gap
        deduction_text = _q(deduction)
    return rows, deduction_text, note


def _line_row(lines: list[dict], number: str) -> dict | None:
    for row in lines:
        if row["line"] == number:
            return row
    return None


def _ensure_line(lines: list[dict], number: str, name: str) -> dict:
    row = _line_row(lines, number)
    if row is None:
        row = {"line": number, "name": name, "amount": "", "detail": ""}
        lines.append(row)
        lines.sort(key=lambda item: _LINE_ORDER.index(item["line"]) if item["line"] in _LINE_ORDER else 99)
    return row


def _add_detail(row: dict, text: str) -> None:
    text = " ".join(str(text or "").split())
    if text and text not in (row.get("detail") or ""):
        row["detail"] = f"{row.get('detail') or ''} {text}".strip()


def _live_book(root: Path, year: int) -> Path | None:
    """The current-year book. _SYSTEM/gnucash wins over the books folder."""
    import year_end_tax as tax

    return tax.live_book_path(root, year)


def _backup_books(root: Path, year: int) -> list[Path]:
    """Other GnuCash files. Not used when the current-year book is present."""
    import year_end_tax as tax

    return tax.backup_book_paths(root, year)


_BOOK_PARSE_CACHE: dict = {}


def _read_one_book(path: Path) -> tuple[list[dict] | None, str]:
    """Splits from a temp copy, or a note when this file cannot be used."""
    key = None
    try:
        stat = path.stat()
        key = (str(path.resolve()), int(stat.st_mtime_ns), int(stat.st_size))
    except OSError:
        key = None
    if key is not None and key in _BOOK_PARSE_CACHE:
        splits, note = _BOOK_PARSE_CACHE[key]
        return (None if splits is None else list(splits), note)
    result = _read_one_book_fresh(path)
    if key is not None:
        _BOOK_PARSE_CACHE[key] = result
    return result


def _read_one_book_fresh(path: Path) -> tuple[list[dict] | None, str]:
    import year_end_tax as tax

    try:
        size = path.stat().st_size
    except OSError:
        return None, "The book could not be read. These lines were not filled from it."
    if size == 0:
        return None, "The book file is empty. These lines were not filled from it."
    before = path.read_bytes()
    try:
        splits = tax.read_gnucash_xml_copy(path)
    except Exception:
        splits = None
    if path.read_bytes() != before:
        raise ScheduleCError("The book changed while it was copied. Nothing was written to it.")
    if not splits:
        if splits is None:
            return None, "The book could not be read. These lines were not filled from it."
        return None, "The book has no transactions. These lines were not filled from it."
    return splits, ""


def _book_splits(root: Path | None, year: int) -> tuple[list[dict] | None, str]:
    """Splits from a temp copy of the current-year book, plus a note.

 The note is set when a book was there but could not be used. A backup
 is not a substitute for a current-year book that is already in place.
 An empty file and a book with no transactions are not used.
 """
    if root is None or not root.is_dir():
        return None, ""
    live = _live_book(root, year)
    if live is not None:
        return _read_one_book(live)
    note = ""
    for path in _backup_books(root, year):
        splits, one_note = _read_one_book(path)
        if splits is not None:
            return splits, ""
        note = note or one_note
    return None, note


def _main_uses_standard(year: int) -> bool:
    try:
        summary = ml.year_summary(year)
    except Exception:
        return True
    for truck in summary.get("vehicles") or []:
        if truck.get("main"):
            return str(truck.get("method") or "") == "standard"
    return True


def _shown_expense(row: dict) -> Decimal:
    from money import money

    if str(row.get("account_type") or "") != "EXPENSE":
        return Decimal("0.00")
    got = money(row.get("amount"))
    if got is None:
        return Decimal("0.00")
    return got


def _is_tool(account: str, memo: str, description: str) -> bool:
    if account.casefold().endswith(":tools") or account.casefold() == "tools":
        return True
    text = f"{memo} {description}"
    return bool(_TOOL_WORD.search(text))


def _fill_home_office(lines: list[dict]) -> None:
    """Simplified method when square feet are already saved. Blank stays blank."""
    try:
        import year_end_tax as tax

        settings = tax.load_settings()
    except Exception:
        return
    raw = str(settings.get("home_office_sqft") or "").strip()
    if not raw:
        return
    try:
        sqft = Decimal(raw)
    except InvalidOperation:
        return
    from money import money

    used = sqft if sqft <= tax.HOME_OFFICE_CAP else tax.HOME_OFFICE_CAP
    deduction = money(used * tax.HOME_OFFICE_RATE)
    if deduction is None:
        return
    row = _ensure_line(lines, "30", "Business use of home")
    row["amount"] = _q(deduction)
    detail = (
        f"Simplified method, ${tax.HOME_OFFICE_RATE} a square foot, {used:.0f} square feet. "
        "Utilities stay personal."
    )
    if sqft > tax.HOME_OFFICE_CAP:
        detail += f" You entered {sqft:.0f}. The simplified method stops at {tax.HOME_OFFICE_CAP:.0f}."
    _add_detail(row, detail)


def _income_receipts(splits: list[dict], year: int) -> Decimal | None:
    """Gross receipts from income accounts. None when the book has none.

 GnuCash stores a credit as a negative split. Receipts are that credit
 turned positive. A debit on an income account reduces the total.
 """
    total = Decimal("0.00")
    saw = False
    year_s = f"{int(year):04d}"
    for row in splits:
        if str(row.get("account_type") or "") != "INCOME":
            continue
        if not str(row.get("date") or "").startswith(year_s) or not finance_visible(row.get("date")):
            continue
        saw = True
        total += _dec(row.get("amount"))
    if not saw:
        return None
    return -total


def _fill_missing_lines(
    root: Path | None,
    year: int,
    lines: list[dict],
    *,
    advertising: Decimal,
    starlink: Decimal,
) -> dict | None:
    """Fill lines the finance folder does not already show. No book leaves them alone."""
    splits, note = _book_splits(root, year)
    if splits is None:
        if note:
            return {"ok": False, "book_note": note}
        return None
    import year_end_tax as tax

    rules = tax._load_mapping(tax.MAPPING_PATH)
    year_s = f"{year:04d}"
    materials = Decimal("0.00")
    tools = Decimal("0.00")
    tools_held = Decimal("0.00")
    insurance = Decimal("0.00")
    truck_insurance = Decimal("0.00")
    phone = Decimal("0.00")
    software = Decimal("0.00")
    book_ads = Decimal("0.00")
    book_starlink = Decimal("0.00")
    contract = Decimal("0.00")
    payments: list[dict] = []
    standard = _main_uses_standard(year)
    for row in splits:
        if not str(row.get("date") or "").startswith(year_s) or not finance_visible(row.get("date")):
            continue
        account = str(row.get("account") or "")
        memo = str(row.get("memo") or "")
        description = str(row.get("description") or "")
        shown = _shown_expense(row)
        if shown == 0:
            continue
        rule = tax._lookup(account, rules)
        if rule is None:
            continue
        treatment = rule["treatment"]
        text = f"{memo} {description}"
        tool = _is_tool(account, memo, description)
        if treatment == "materials" and tool:
            treatment = "tools"
        if treatment == "expense" and tool and rule["line"] == "22":
            treatment = "tools"
        if treatment == "tools" or (tool and treatment == "materials"):
            if shown > TOOL_CAP:
                tools_held += shown
            else:
                tools += shown
            continue
        if treatment == "materials":
            materials += shown
            continue
        if treatment == "insurance":
            if standard and _TRUCK_WORD.search(text):
                truck_insurance += shown
            else:
                insurance += shown
            continue
        if treatment == "phone":
            if "starlink" in text.casefold():
                book_starlink += shown
            elif _SOFTWARE_WORD.search(text):
                software += shown
            else:
                phone += shown
            continue
        if treatment == "expense" and rule["line"] == "8":
            book_ads += shown
            continue
        if treatment == "subs":
            contract += shown
            payee = " ".join((description or memo or "Subcontractor").split())
            method = "card" if _CARD_WORD.search(text) else "check"
            payments.append({
                "payee": payee,
                "date": str(row.get("date") or "")[:10],
                "amount": _q(shown),
                "method": method,
            })
    if advertising == 0 and book_ads != 0:
        advertising = book_ads
        row = _ensure_line(lines, "8", "Advertising")
        row["amount"] = _q(advertising)
        _add_detail(row, _shop_note("music", MUSIC_NOTE))
    if starlink == 0 and book_starlink != 0:
        from money import money

        share = money(book_starlink * Decimal("0.95")) or Decimal("0.00")
        starlink = share
        row = _ensure_line(lines, "25", "Utilities")
        current = _dec(row["amount"]) if row["amount"] else Decimal("0.00")
        row["amount"] = _q(current + share)
        _add_detail(row, _shop_note("starlink", STARLINK_NOTE))
    if phone != 0:
        row = _ensure_line(lines, "25", "Utilities")
        current = _dec(row["amount"]) if row["amount"] else Decimal("0.00")
        row["amount"] = _q(current + phone)
        _add_detail(row, "Phone from the book.")
    if software != 0:
        row = _ensure_line(lines, "25", "Utilities")
        _add_detail(row, "Software and apps stayed off this line.")
    if materials != 0:
        row = _ensure_line(lines, "4", "Cost of goods sold")
        row["amount"] = _q(materials)
        _add_detail(row, "Job materials and job costs.")
    if tools != 0 or tools_held != 0:
        row = _ensure_line(lines, "22", "Supplies")
        if tools != 0:
            row["amount"] = _q(tools)
        _add_detail(
            row,
            "Tools at or under $2,500 are expensed. A reusable tool stays here even when it was bought for one job.",
        )
        if tools_held != 0:
            _add_detail(row, f"A tool over $2,500 is not expensed ({_q(tools_held)}).")
    if insurance != 0 or truck_insurance != 0:
        row = _ensure_line(lines, "15", "Insurance")
        if insurance != 0:
            row["amount"] = _q(insurance)
        _add_detail(
            row,
            "Business insurance. Truck insurance is not deducted again when the main truck uses standard mileage.",
        )
    if contract != 0:
        row = _ensure_line(lines, "11", "Contract labor")
        row["amount"] = _q(contract)
        _add_detail(row, "Contract labor. Card payments are not on the 1099-NEC list.")
    nec = tax.nec_summary(payments, year) if payments else None
    nec_rows = []
    if nec is not None:
        for item in nec["rows"]:
            if item.get("box1_amount") in {"", "0.00"}:
                continue
            nec_rows.append({
                "name": item["recipient_name"],
                "amount": item["box1_amount"],
                "needs_1099": item["needs_1099"],
                "missing_tin": item["missing_tin"],
            })
    if nec_rows:
        nec_note = "Subcontractor payments from the book. Card payments are not included."
    else:
        nec_note = _shop_note("nec", NEC_NOTE)
    return {
        "ok": True,
        "book_note": "",
        "income": _income_receipts(splits, year),
        "advertising": advertising,
        "starlink": starlink,
        "form_1099_nec": nec_rows,
        "form_1099_nec_note": nec_note,
    }


def summarize(year: int, *, root: Path | None) -> dict:
    """Schedule C lines for one year. Reads only. Does not open the live company book."""
    year_s = _year_text(year)
    year_n = int(year_s)
    gross = Decimal("0.00")
    fees = Decimal("0.00")
    advertising = Decimal("0.00")
    starlink = Decimal("0.00")
    interest_charges = Decimal("0.00")
    bank_fees = Decimal("0.00")
    if root is not None and root.is_dir():
        rows = _invoice_rows(root)
        if rows is None:
            gross = _close_paid(root, year_s)
        else:
            gross, fees = _paid_in_year(rows, year_s)
        advertising, starlink, _phone, interest_charges, bank_fees = _expense_splits(root, year_s)
    interest_amount, interest_detail = _interest_share(interest_charges, year_n)
    vehicles, mileage_amount, mileage_note = _vehicles(year_n)
    rate_warnings = ml.irs_rate_warnings(year_n)
    if rate_warnings:
        mileage_note = " ".join(part for part in [mileage_note, *rate_warnings] if part)
    rate = ml.irs_rate(year_n)
    spans = ml.irs_rates_for_year(year_n)
    if mileage_note:
        mileage_detail = mileage_note
    elif not spans and mileage_amount:
        mileage_detail = "IRS standard mileage rate for the date of each trip."
    elif len(spans) == 1 and rate:
        mileage_detail = "Standard mileage rate from the mileage log."
    else:
        mileage_detail = "Each trip uses the IRS rate in effect on its date."
    lines = [
        {"line": "1", "name": "Gross receipts", "amount": _q(gross), "detail": ""},
        {
            "line": "8",
            "name": "Advertising",
            "amount": _q(advertising),
            "detail": _shop_note("music", MUSIC_NOTE),
        },
        {
            "line": "9",
            "name": "Car and truck expenses",
            "amount": mileage_amount,
            "detail": mileage_detail,
        },
        {
            "line": "10",
            "name": "Commissions and fees",
            "amount": _q(fees),
            "detail": "Card processing fees.",
        },
        {
            "line": "16b",
            "name": "Interest",
            "amount": interest_amount,
            "detail": interest_detail,
        },
        {
            "line": "25",
            "name": "Utilities",
            "amount": _q(starlink),
            "detail": _shop_note("starlink", STARLINK_NOTE),
        },
        {
            "line": "27a",
            "name": "Other expenses",
            "amount": _q(bank_fees),
            "detail": "Bank and Venmo fees.",
        },
        {"line": "30", "name": "Business use of home", "amount": "", "detail": _shop_note("home_office", HOME_OFFICE_NOTE)},
    ]
    extra = _fill_missing_lines(root, year_n, lines, advertising=advertising, starlink=starlink)
    book_note = ""
    if extra is None or not extra.get("ok"):
        nec_rows: list[dict] = []
        nec_note = _shop_note("nec", NEC_NOTE)
        book_copy = False
        if extra is not None:
            book_note = str(extra.get("book_note") or "")
    else:
        advertising = extra["advertising"]
        starlink = extra["starlink"]
        nec_rows = extra["form_1099_nec"]
        nec_note = extra["form_1099_nec_note"]
        book_copy = True
        income = extra.get("income")
        if income is not None:
            gross = income
            line1 = _line_row(lines, "1")
            if line1 is not None:
                line1["amount"] = _q(gross)
                _add_detail(line1, "Income accounts in the book.")
    _fill_home_office(lines)
    return {
        "year": year_n,
        "lines": lines,
        "gross_receipts": _q(gross),
        "card_fees": _q(fees),
        "other_expenses": _q(bank_fees),
        "advertising": _q(advertising),
        "starlink": _q(starlink),
        "starlink_note": _shop_note("starlink", STARLINK_NOTE),
        "truck_loan_interest": interest_amount,
        "interest_note": interest_detail,
        "music_note": _shop_note("music", MUSIC_NOTE),
        "home_office_note": _shop_note("home_office", HOME_OFFICE_NOTE),
        "form_1099_nec": nec_rows,
        "form_1099_nec_note": nec_note,
        "book_copy": book_copy,
        "book_note": book_note,
        "mileage_rate": rate,
        "mileage_deduction": mileage_amount,
        "mileage_note": mileage_note,
        "vehicles": vehicles,
        "read_only": True,
    }


def summary_csv(summary: dict) -> str:
    import io

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(("line", "name", "amount", "detail"))
    for row in summary["lines"]:
        writer.writerow((row["line"], row["name"], row["amount"], row["detail"]))
    writer.writerow(("1099-NEC", "", "", summary["form_1099_nec_note"]))
    for payee in summary.get("form_1099_nec") or []:
        if not isinstance(payee, dict):
            continue
        writer.writerow((
            "1099-NEC",
            payee.get("name") or "",
            payee.get("amount") or "",
            (
                f"Needs a 1099: {payee.get('needs_1099') or 'no'}. "
                f"Tax id missing: {payee.get('missing_tin') or 'no'}."
            ),
        ))
    writer.writerow((
        "vehicle",
        "name",
        "business_miles",
        "odometer_miles",
        "business_percent",
        "deduction",
        "readings",
    ))
    for truck in summary["vehicles"]:
        writer.writerow((
            "vehicle",
            truck["name"],
            truck["business_miles"],
            truck["odometer_miles"],
            csv_business_percent(truck["business_percent"]),
            truck["deduction"],
            truck.get("miles_note") or "",
        ))
    return buf.getvalue()


def summary_csv_bytes(summary: dict) -> bytes:
    return ("\ufeff" + summary_csv(summary)).encode("utf-8")
