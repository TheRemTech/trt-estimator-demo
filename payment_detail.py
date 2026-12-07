from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Optional, Union
from zoneinfo import ZoneInfo

EASTERN = ZoneInfo("America/New_York")
FIRST_INVOICE = 1001
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_TEST_NUMBER = re.compile(r"^T-(\d+)$", re.IGNORECASE)
_FUNDING = frozenset({"credit", "debit", "prepaid", "unknown"})
_METHOD_LABELS = {
    "check": "Check",
    "cash": "Cash",
    "card": "Card",
    "credit": "Card",
    "debit": "Debit",
    "prepaid": "Prepaid",
    "ach": "ACH",
    "venmo": "Venmo",
    "zelle": "Zelle",
    "cash_app": "Cash App",
    "apple_cash": "Apple Cash",
    "wallet": "Wallet",
    "other": "Other",
}


class NumberError(ValueError):
    pass


@dataclass(frozen=True)
class CardDetail:
    kind: str
    brand: str
    last4: str
    funding: str
    paid_at: datetime


@dataclass(frozen=True)
class AchDetail:
    kind: str
    bank_name: str
    last4: str
    cleared_at: datetime


@dataclass(frozen=True)
class CashDetail:
    kind: str
    logged_at: datetime


@dataclass(frozen=True)
class CheckDetail:
    kind: str
    logged_at: datetime
    check_number: str


@dataclass(frozen=True)
class DatedDetail:
    kind: str
    day: date
    method: str


PaymentDetail = Union[CardDetail, AchDetail, CashDetail, CheckDetail, DatedDetail]


@dataclass(frozen=True)
class InvoiceNumber:
    series: str
    n: int

    @property
    def display(self) -> str:
        if self.series == "test":
            return f"T-{self.n}"
        return str(self.n)


def parse_invoice_number(value: object) -> InvoiceNumber:
    if isinstance(value, bool) or value is None:
        raise NumberError("Invoice number is not a company number or a T- number.")
    if isinstance(value, int):
        if value < FIRST_INVOICE:
            raise NumberError("Company invoice numbers start at 1001.")
        return InvoiceNumber("company", value)
    if isinstance(value, float):
        raise NumberError("Invoice number is not a company number or a T- number.")
    text = str(value).strip()
    match = _TEST_NUMBER.match(text)
    if match:
        number = int(match.group(1))
        if number < FIRST_INVOICE:
            raise NumberError("Test invoice numbers start at T-1001.")
        return InvoiceNumber("test", number)
    if text.isdigit():
        number = int(text)
        if number < FIRST_INVOICE:
            raise NumberError("Company invoice numbers start at 1001.")
        return InvoiceNumber("company", number)
    raise NumberError("Invoice number is not a company number or a T- number.")


def is_saved_number(value: object) -> bool:
    try:
        parse_invoice_number(value)
    except NumberError:
        return False
    return True


def now_eastern() -> datetime:
    return datetime.now(EASTERN).replace(microsecond=0)


def _last4(value: object) -> str:
    digits = "".join(ch for ch in str(value or "") if ch.isdigit())
    if len(digits) < 4:
        return ""
    return digits[-4:]


def _words(value: object) -> str:
    text = " ".join(str(value or "").replace("_", " ").split())
    if any(ch.isdigit() for ch in text):
        return ""
    return text


def _title_word(value: str) -> str:
    parts = []
    for word in value.split():
        if not word:
            continue
        parts.append(word[:1].upper() + word[1:].casefold())
    return " ".join(parts)


def _funding(value: object) -> str:
    text = str(value or "").strip().casefold()
    if text in _FUNDING:
        return text
    return "unknown"


def _aware(value: object) -> Optional[datetime]:
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value or "").strip()
        if not text or len(text) <= 10:
            return None
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(EASTERN).replace(microsecond=0)


def _day(value: object) -> Optional[date]:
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


def clean_check_number(value: object) -> str:
    text = " ".join(str(value or "").split())
    if not text:
        return ""
    if len(text) > 12:
        raise NumberError("Check number is too long.")
    digits = "".join(ch for ch in text if ch.isdigit())
    if len(digits) >= 12:
        raise NumberError("Check number cannot be a card number.")
    return text


def _check_number_soft(value: object) -> str:
    try:
        return clean_check_number(value)
    except NumberError:
        return ""


def parse_detail(raw: object, *, method: str = "", day: object = "", funding: str = "") -> PaymentDetail:
    if isinstance(raw, (CardDetail, AchDetail, CashDetail, CheckDetail, DatedDetail)):
        return raw
    kind = ""
    data: dict = {}
    if isinstance(raw, dict):
        kind = str(raw.get("kind") or "").strip().casefold()
        data = raw
    if kind == "card":
        paid_at = _aware(data.get("paid_at"))
        if paid_at is not None:
            return CardDetail(
                kind="card",
                brand=_words(data.get("brand")),
                last4=_last4(data.get("last4")),
                funding=_funding(data.get("funding") or funding),
                paid_at=paid_at,
            )
    if kind == "ach":
        cleared = _aware(data.get("cleared_at"))
        if cleared is not None:
            return AchDetail(
                kind="ach",
                bank_name=_words(data.get("bank_name")),
                last4=_last4(data.get("last4")),
                cleared_at=cleared,
            )
    if kind == "cash":
        logged = _aware(data.get("logged_at"))
        if logged is not None:
            return CashDetail(kind="cash", logged_at=logged)
    if kind == "check":
        logged = _aware(data.get("logged_at"))
        if logged is not None:
            return CheckDetail(
                kind="check",
                logged_at=logged,
                check_number=_check_number_soft(data.get("check_number")),
            )
    when = _day(day)
    if when is None and isinstance(data, dict):
        when = _day(data.get("day") or data.get("date"))
    if when is None:
        when = datetime.now(EASTERN).date()
    label = str(method or (data.get("method") if isinstance(data, dict) else "") or "").strip().casefold()
    fund = _funding(funding)
    if label in {"card", "credit", ""} and fund == "debit":
        label = "debit"
    elif label in {"card", "credit", ""} and fund == "prepaid":
        label = "prepaid"
    return DatedDetail(kind="dated", day=when, method=label)


def detail_to_dict(detail: PaymentDetail) -> dict:
    if isinstance(detail, CardDetail):
        return {
            "kind": "card",
            "brand": detail.brand,
            "last4": detail.last4,
            "funding": detail.funding,
            "paid_at": detail.paid_at.isoformat(),
        }
    if isinstance(detail, AchDetail):
        return {
            "kind": "ach",
            "bank_name": detail.bank_name,
            "last4": detail.last4,
            "cleared_at": detail.cleared_at.isoformat(),
        }
    if isinstance(detail, CashDetail):
        return {"kind": "cash", "logged_at": detail.logged_at.isoformat()}
    if isinstance(detail, CheckDetail):
        return {
            "kind": "check",
            "logged_at": detail.logged_at.isoformat(),
            "check_number": detail.check_number,
        }
    return {
        "kind": "dated",
        "day": detail.day.isoformat(),
        "method": detail.method,
    }


def fill_detail(existing: Optional[PaymentDetail], incoming: Optional[PaymentDetail]) -> Optional[PaymentDetail]:
    if incoming is None:
        return existing
    if existing is None or isinstance(existing, DatedDetail):
        if isinstance(incoming, DatedDetail):
            return existing or incoming
        return incoming
    if type(existing) is not type(incoming):
        return existing
    if isinstance(existing, CardDetail) and isinstance(incoming, CardDetail):
        return CardDetail(
            kind="card",
            brand=existing.brand or incoming.brand,
            last4=existing.last4 or incoming.last4,
            funding=existing.funding if existing.funding != "unknown" else incoming.funding,
            paid_at=existing.paid_at or incoming.paid_at,
        )
    if isinstance(existing, AchDetail) and isinstance(incoming, AchDetail):
        return AchDetail(
            kind="ach",
            bank_name=existing.bank_name or incoming.bank_name,
            last4=existing.last4 or incoming.last4,
            cleared_at=existing.cleared_at or incoming.cleared_at,
        )
    if isinstance(existing, CheckDetail) and isinstance(incoming, CheckDetail):
        return CheckDetail(
            kind="check",
            logged_at=existing.logged_at or incoming.logged_at,
            check_number=existing.check_number or incoming.check_number,
        )
    return existing


def paid_moment(detail: PaymentDetail) -> datetime:
    if isinstance(detail, CardDetail):
        return detail.paid_at
    if isinstance(detail, AchDetail):
        return detail.cleared_at
    if isinstance(detail, CashDetail):
        return detail.logged_at
    if isinstance(detail, CheckDetail):
        return detail.logged_at
    return datetime.combine(detail.day, time.min, tzinfo=EASTERN)


def _clock(when: datetime) -> str:
    local = when.astimezone(EASTERN)
    hour = local.hour % 12 or 12
    ampm = "AM" if local.hour < 12 else "PM"
    return f"{_MONTHS[local.month - 1]} {local.day} {hour}:{local.minute:02d} {ampm} ET"


def _day_words(day: date) -> str:
    return f"{_MONTHS[day.month - 1]} {day.day}, {day.year}"


def _method_label(method: str) -> str:
    key = str(method or "").strip().casefold()
    if not key:
        return ""
    return _METHOD_LABELS.get(key, key[:1].upper() + key[1:])


def detail_line(detail: PaymentDetail) -> str:
    if isinstance(detail, CardDetail):
        brand = _title_word(detail.brand)
        if brand and detail.last4:
            head = f"{brand} \u2022\u2022{detail.last4}"
        elif brand:
            head = brand
        elif detail.last4:
            head = f"\u2022\u2022{detail.last4}"
        else:
            head = ""
        clock = _clock(detail.paid_at)
        return f"{head}, {clock}" if head else clock
    if isinstance(detail, AchDetail):
        bank = _title_word(detail.bank_name)
        if bank and detail.last4:
            head = f"{bank} \u2022\u2022{detail.last4}"
        elif bank:
            head = bank
        elif detail.last4:
            head = f"\u2022\u2022{detail.last4}"
        else:
            head = ""
        clock = _clock(detail.cleared_at)
        return f"{head}, {clock}" if head else clock
    if isinstance(detail, CashDetail):
        return f"Cash, {_clock(detail.logged_at)}"
    if isinstance(detail, CheckDetail):
        clock = _clock(detail.logged_at)
        if detail.check_number:
            return f"Check {detail.check_number}, {clock}"
        return f"Check, {clock}"
    label = _method_label(detail.method)
    when = _day_words(detail.day)
    if label and when:
        return f"{label}, {when}"
    return label or when
