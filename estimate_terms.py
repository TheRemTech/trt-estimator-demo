"""Printed estimate terms. Does not change payment math, invoices, or the books.

Valid until is the estimate date plus 30 days. A new estimate's payment line
is a one-third deposit due the day the job starts. Payment picks still split
a total Ed already priced when he chooses one. Rounding sits on the last
payment. A job over $N warns when the first payment is more than one
third. The save still goes through. A saved custom sentence wins over the
default. A sentence the payment pick wrote (the 1/3 deposit, payment in full,
N payments) carries dollar figures from a total, so it is recomputed from the
current total every time.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from money import money

QUOTE_VALID_DAYS = 30
VALID_DAYS = QUOTE_VALID_DAYS
DEPOSIT_CAP = Decimal("1000.00")
WARNING = "First payment is more than 1/3 of the total."
DEPOSIT_TERMS = "1/3 deposit due the day the job starts."
DEFAULT_SCHEDULE = "deposit"

# id, label on the estimate screen
SCHEDULES = (
    ("deposit", "1/3 deposit the day the job starts"),
    ("3", "3 payments"),
    ("4", "4 payments"),
    ("5", "5 payments"),
    ("2", "2 payments, 30% then 70%"),
    ("full", "Payment in full on completion"),
)

_SCHEDULE_IDS = {row[0] for row in SCHEDULES}
_NUMBER = re.compile(r"(\d+(?:\.\d+)?)")


def valid_until_text(on: date | None = None) -> str:
    """Estimate date plus QUOTE_VALID_DAYS, printed MM/DD/YYYY. No per-estimate edit."""
    day = _as_date(on) if on is not None else date.today()
    return (day + timedelta(days=QUOTE_VALID_DAYS)).strftime("%m/%d/%Y")


def _as_date(value: object) -> date:
    """Calendar day for a quote. Unknown text falls back to today."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    for fmt in ("%m/%d/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return date.today()


def normalize_schedule(raw: object) -> str:
    text = " ".join(str(raw or "").split()).casefold()
    if text in _SCHEDULE_IDS:
        return text
    for sid, label in SCHEDULES:
        if text == label.casefold():
            return sid
    if "full" in text:
        return "full"
    return DEFAULT_SCHEDULE


def _cents(value: object) -> Decimal:
    got = money(value)
    return got if got is not None else Decimal("0.00")


def _edited_fraction(first_percent: object) -> Decimal | None:
    """Blank uses the schedule. ``40`` and ``1/3`` are explicit first shares."""
    if first_percent is None or isinstance(first_percent, bool):
        return None
    text = str(first_percent).strip().replace(" ", "")
    if not text:
        return None
    if text in {"1/3", "⅓"}:
        return Decimal(1) / Decimal(3)
    bare = text.replace("%", "")
    match = _NUMBER.match(bare)
    if match is None:
        return None
    got = money(match.group(1))
    if got is None:
        return None
    if got < 0:
        got = Decimal("0.00")
    if got > Decimal("100"):
        got = Decimal("100.00")
    return got / Decimal("100")


def _share(total: Decimal, count: int) -> list[Decimal]:
    """``count`` amounts that add up to ``total``. The last one carries rounding."""
    total = _cents(total)
    if count <= 1:
        return [total]
    each = money(total / Decimal(count)) or Decimal("0.00")
    amounts = [each] * (count - 1)
    amounts.append(_cents(total - sum(amounts, Decimal("0.00"))))
    return amounts


def blocks_deposit(total: object, line_items: object = None) -> bool:
    """HOLD or a zero total. A made-up third of that would be a bogus deposit."""
    text = str(total or "").strip().upper()
    if text.startswith("HOLD"):
        return True
    priced = money(total)
    if priced is None or priced <= 0:
        return True
    for row in line_items or []:
        if not isinstance(row, dict):
            continue
        desc = str(row.get("description") or "").strip().upper()
        if desc.startswith("HOLD"):
            return True
    return False


def default_payment_terms(total: object, line_items: object = None) -> str:
    """One-third deposit sentence. No dollar figure on HOLD or a $N total.

 X is ``money(total / 3)`` from the quote's final total. A third that
 rounds to $N is left off too. There is no balance-due sentence.
 """
    if blocks_deposit(total, line_items):
        return DEPOSIT_TERMS
    priced = money(total)
    third = money(priced / Decimal(3)) if priced is not None else None
    if third is None or third <= 0:
        return DEPOSIT_TERMS
    return f"1/3 deposit ({_usd(third)}) due the day the job starts."


def resolve_printed_terms(
    total: object,
    line_items: object = None,
    *,
    valid_until: str = "",
    payment_terms: str = "",
    quote_on: object = None,
) -> dict:
    """Printed Valid until and deposit lines. A non-blank Valid until wins.

 A custom payment sentence wins. A sentence the payment pick wrote is recomputed from ``total``: a
 saved "1/3 deposit ($N)..." never prints beside a later total.
 """
    until = " ".join(str(valid_until or "").split())
    terms = " ".join(str(payment_terms or "").split())
    if until == "(not set)":
        until = ""
    if terms == "(not set)":
        terms = ""
    if not until:
        until = valid_until_text(_as_date(quote_on) if quote_on not in (None, "") else None)
    if not terms:
        terms = default_payment_terms(total, line_items)
    else:
        terms = refresh_formula_terms(terms, total, line_items)
    return {"valid_until": until, "payment_terms": terms}


def read_printed_terms(xlsx_path) -> dict:
    """Valid until and payment terms already printed on a customer sheet.

 Blank when the line is missing or still "(not set)". Invoices that skipped
 the lines stay blank. Does not write the file.
 """
    out = {"valid_until": "", "payment_terms": ""}
    path = Path(xlsx_path)
    if not path.is_file():
        return out
    try:
        from openpyxl import load_workbook

        wb = load_workbook(path, data_only=True)
    except Exception:
        return out
    try:
        ws = None
        for name in wb.sheetnames:
            low = name.casefold()
            if low == "close" or "takeoff" in low or "shop" in low:
                continue
            ws = wb[name]
            break
        if ws is None:
            return out
        for row in ws.iter_rows(max_row=min(ws.max_row or 1, 40), max_col=1):
            text = " ".join(str(row[0].value or "").split())
            if text.startswith("Valid until:"):
                value = text.split(":", 1)[1].strip()
                if value and value != "(not set)":
                    out["valid_until"] = value
            elif text.startswith("Deposit / payment terms:"):
                value = text.split(":", 1)[1].strip()
                if value and value != "(not set)":
                    out["payment_terms"] = value
    finally:
        wb.close()
    return out


def schedule_amounts(schedule: object, total: object, first_percent: object = None) -> list[Decimal]:
    """Dollar amounts for one payment pick. They add up to ``total``."""
    kind = normalize_schedule(schedule)
    whole = _cents(total)
    if kind == "deposit":
        return []
    if kind == "full":
        return [whole]
    count = int(kind)
    fraction = _edited_fraction(first_percent)
    if fraction is None:
        if kind == "2":
            first = money(whole * Decimal("0.30")) or Decimal("0.00")
        else:
            first = money(whole / Decimal(3)) or Decimal("0.00")
    else:
        first = money(whole * fraction) or Decimal("0.00")
    if first > whole:
        first = whole
    if first < 0:
        first = Decimal("0.00")
    # Default 3 payments: 1/3, 1/3, then the balance. An edited first share
    # splits whatever is left, and the last payment still carries the rounding.
    if kind == "3" and fraction is None:
        second = money(whole / Decimal(3)) or Decimal("0.00")
        if first + second > whole:
            second = _cents(whole - first)
        return [first, second, _cents(whole - first - second)]
    return [first, *_share(_cents(whole - first), count - 1)]


def _usd(amount: Decimal) -> str:
    return f"${amount:,.2f}"


def payment_terms_text(
    schedule: object,
    total: object,
    first_percent: object = None,
    line_items: object = None,
) -> str:
    kind = normalize_schedule(schedule)
    if kind == "deposit":
        return default_payment_terms(total, line_items)
    amounts = schedule_amounts(kind, total, first_percent)
    if kind == "full":
        return f"Payment in full ({_usd(amounts[0])}) due on completion"
    if kind == "2":
        return f"2 payments: {_usd(amounts[0])} at signing, {_usd(amounts[1])} on completion"
    if kind == "3":
        return (
            f"3 payments: {_usd(amounts[0])} at signing, "
            f"{_usd(amounts[1])} at midpoint, "
            f"{_usd(amounts[2])} on completion"
        )
    middles = ", ".join(_usd(amount) for amount in amounts[1:-1])
    return (
        f"{kind} payments: {_usd(amounts[0])} at signing, "
        f"{middles}, {_usd(amounts[-1])} on completion"
    )


def deposit_warning(total: object, first_amount: object) -> str:
    """Warn only over $N when the first payment is more than one third.

 A first payment that is the rounded one-third does not warn. $N and under
 are not checked. The warning never blocks the save.
 """
    whole = _cents(total)
    if whole <= DEPOSIT_CAP:
        return ""
    cap = money(whole / Decimal(3)) or Decimal("0.00")
    if _cents(first_amount) > cap:
        return WARNING
    return ""


def screen_state(
    total: object,
    schedule: object = DEFAULT_SCHEDULE,
    first_percent: object = None,
    line_items: object = None,
) -> dict:
    """What the estimate screen shows for this total and payment pick."""
    kind = normalize_schedule(schedule)
    if kind == "deposit":
        return {
            "schedule": kind,
            "amounts": [],
            "terms": default_payment_terms(total, line_items),
            "warning": "",
            "can_save": True,
        }
    amounts = schedule_amounts(kind, total, first_percent)
    first = amounts[0] if amounts else Decimal("0.00")
    return {
        "schedule": kind,
        "amounts": amounts,
        "terms": payment_terms_text(kind, total, first_percent),
        "warning": deposit_warning(total, first),
        "can_save": True,
    }


#the sentences the payment pick writes. Each carries dollar figures from one total.
_USD = r"\$\d{1,3}(?:,\d{3})*\.\d{2}"
_FORMULA_DEPOSIT = re.compile(rf"1/3 deposit(?: \(({_USD})\))? due the day the job starts\.?")
_FORMULA_FULL = re.compile(rf"Payment in full \(({_USD})\) due on completion\.?")
_FORMULA_SPLIT = re.compile(
    rf"(\d+) payments: ({_USD}) at signing((?:, {_USD}(?: at midpoint)?)*), ({_USD}) on completion\.?")


def _dollars(text: str) -> Decimal:
    return _cents(text.replace("$", "").replace(",", ""))


def _formula_kind(text: object) -> tuple[str, list[Decimal]] | None:
    """(schedule id, amounts) for a sentence the payment pick wrote; None for a custom sentence."""
    t = " ".join(str(text or "").split())
    m = _FORMULA_DEPOSIT.fullmatch(t)
    if m:
        return "deposit", ([_dollars(m.group(1))] if m.group(1) else [])
    m = _FORMULA_FULL.fullmatch(t)
    if m:
        return "full", [_dollars(m.group(1))]
    m = _FORMULA_SPLIT.fullmatch(t)
    if m and m.group(1) in _SCHEDULE_IDS:
        middles = [_dollars(x) for x in re.findall(_USD, m.group(3) or "")]
        amounts = [_dollars(m.group(2)), *middles, _dollars(m.group(4))]
        if len(amounts) == int(m.group(1)):
            return m.group(1), amounts
    return None


def first_payment_amount(text: object) -> Decimal | None:
    """: the first payment a saved payment sentence holds ("1/3 deposit ($N)...", "2 payments: $N at
 signing,..."). None for payment in full, a deposit sentence with no dollar figure, or a custom sentence."""
    found = _formula_kind(text)
    if not found:
        return None
    kind, amounts = found
    if kind == "full" or not amounts:
        return None
    return amounts[0]


def is_formula_terms(text: object) -> bool:
    """True when the sentence is one the payment pick writes (its dollar figures come from a total)."""
    return _formula_kind(text) is not None


def _first_percent_from(kind: str, amounts: list[Decimal]) -> str | None:
    """The first share a split sentence was written with. None when it is the schedule's own share."""
    whole = sum(amounts, Decimal("0.00"))
    if whole <= 0 or not amounts:
        return None
    if amounts == schedule_amounts(kind, whole):
        return None
    pct = (amounts[0] / whole * Decimal(100)).quantize(Decimal("0.01"))
    return format(pct.normalize(), "f")


def refresh_formula_terms(
    text: object,
    total: object,
    line_items: object = None,
    *,
    schedule: object = None,
    first_percent: object = None,
) -> str:
    """: the payment sentence for ``total``.

 A custom sentence ("Half due to schedule.") comes back unchanged. A sentence the payment pick wrote is
 written again from ``total``: the 1/3 deposit is ``money(total / 3)``, and a split keeps its schedule and first
 share (``schedule`` / ``first_percent`` when given, else read from the sentence). Blank stays blank.
 """
    t = " ".join(str(text or "").split())
    if not t:
        return ""
    got = _formula_kind(t)
    if got is None:
        return t
    kind, amounts = got
    if schedule not in (None, ""):
        kind = normalize_schedule(schedule)
    elif kind != "deposit" and kind != "full":
        first_percent = _first_percent_from(kind, amounts) if first_percent in (None, "") else first_percent
    if kind == "deposit":
        return default_payment_terms(total, line_items)
    if blocks_deposit(total, line_items):
        return t  # no figure to write from a HOLD or $N total; the screen shows its own HOLD
    return payment_terms_text(kind, total, first_percent, line_items)
