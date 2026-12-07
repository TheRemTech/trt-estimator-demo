"""Separate-work payment rules for the desk and the phone.

One open invoice is selected. With two or more open contracts, the
selected invoice is the oldest contract's next invoice in the phone
payment order. Ed can choose another. Spill stays on that contract.

Service and extra work start their own invoice. They are not applied to
a contract invoice, they do not spill into one, and they are not part of
the contract summary. A deposit lands on its own contract's deposit
invoice. A change order can take a payment and spill inside its contract.

The same functions serve desk Log, desk Card, and the phone. A request
that breaks a rule is refused before any payment is written.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

import invoice_book
import payment_detail
from money import money

CONTRACT_TYPES = frozenset({"deposit", "progress", "final", "change"})
DRAW_TYPES = frozenset({"progress", "final", "change"})
SEPARATE_TYPES = frozenset({"service", "extra"})
LOG_KINDS = frozenset({"invoice", "deposit", "service", "extra", "change"})
_EASTERN = ZoneInfo("America/New_York")


class PayRulesError(Exception):
    """The payment breaks these rules. The message is safe to show."""


def work_slug(work: object) -> str:
    return invoice_book._work_slug(str(work or ""))


def contract_key(row: dict) -> tuple[str, str, str]:
    """One contract is one job folder: job, work, and year."""
    return (
        str(row.get("job_key") or "").strip(),
        work_slug(row.get("work")),
        invoice_book._row_year(row),
    )


def screen_key(job_key: object, work: object, year: object) -> tuple[str, str, str]:
    return (str(job_key or "").strip(), work_slug(work), str(year or "").strip())


def invoice_oldest(row: dict) -> tuple:
    """Invoice date, then number. The oldest row sorts first."""
    day = str(row.get("date") or "").strip()[:10]
    try:
        number = invoice_book.parse_invoice_number(row.get("number")).n
    except invoice_book.JobBooksError:
        number = 0
    return (day, number)


def invoice_type(row: dict) -> str:
    return str(row.get("type") or "").strip().casefold()


def is_contract(row: dict) -> bool:
    return invoice_type(row) in CONTRACT_TYPES


def is_separate(row: dict) -> bool:
    return invoice_type(row) in SEPARATE_TYPES


_DUE_MONTHS = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)


@dataclass(frozen=True)
class ContractMoney:
    billed: Decimal
    paid: Decimal
    balance: Decimal
    status: str
    invoice_numbers: tuple
    has_amount: bool
    contract: Decimal | None = None
    extra_paid: Decimal = Decimal("0.00")
    other_paid: Decimal = Decimal("0.00")
    paid_all: Decimal = Decimal("0.00")


def _on_job(row: dict, key: str, slug: str, year_s: str) -> bool:
    if str(row.get("job_key") or "").strip() != key:
        return False
    if work_slug(row.get("work")) != slug:
        return False
    if year_s and invoice_book._row_year(row) != year_s:
        return False
    return True


_contract_depth = 0
_contract_memo: dict = {}


class contract_total_once:
    def __enter__(self):
        global _contract_depth
        _contract_depth += 1
        return self

    def __exit__(self, *args):
        global _contract_depth
        _contract_depth -= 1
        if _contract_depth <= 0:
            _contract_depth = 0
            _contract_memo.clear()
        return False


def _estimate_contract(root, job_key: str, work: str, year: str):
    """Signed estimate plus approved change orders. None when no estimate is saved."""
    key = (
        str(root or ""),
        str(job_key or "").strip(),
        str(work or "").strip(),
        str(year or "").strip(),
    )
    if _contract_depth and key in _contract_memo:
        return _contract_memo[key]
    value = _estimate_contract_fresh(root, job_key, work, year)
    if _contract_depth:
        _contract_memo[key] = value
    return value


def _estimate_contract_fresh(root, job_key: str, work: str, year: str):
    try:
        import phone_job

        base, work_dir = phone_job.locate_work_dir(
            job_key, year=year, work=work, root=str(root)
        )
    except Exception:
        return None
    if not work_dir.is_dir():
        return None
    try:
        return phone_job._estimate_contract_total(
            work_dir, root=base, job_key=job_key, work=work
        )
    except Exception:
        return None


def contract_money(
    rows,
    *,
    job_key: str,
    work: str = "",
    year: str = "",
    root=None,
) -> ContractMoney:
    """Contract is the estimate plus approved change orders.

 ``billed`` is the sum of contract invoice amounts and is not that total.
 ``paid`` is payments on contract invoices, capped at each invoice, then
 minus stored extra credit. ``billed`` is those invoice amounts minus
 the same extra. ``balance`` is the open contract invoices.
 """
    key = str(job_key or "").strip()
    slug = work_slug(work)
    year_s = str(year or "").strip()
    matched: list[dict] = []
    other_paid = Decimal("0.00")
    paid_all = Decimal("0.00")
    extra = Decimal("0.00")
    extra_paid_mark = Decimal("0.00")
    for row in rows or []:
        if not isinstance(row, dict) or not _on_job(row, key, slug, year_s):
            continue
        if is_contract(row):
            matched.append(row)
        if str(row.get("status") or "").casefold() == "void":
            continue
        got = money(invoice_book.amount_paid(row)) or Decimal("0.00")
        paid_all += got
        stored = money(row.get("extra_credit"))
        if stored is not None and stored > 0:
            extra += stored
            if str(row.get("extra_credit_kind") or "") == "paid" and is_contract(row):
                extra_paid_mark += stored
        if not is_contract(row):
            other_paid += got
    nonvoid = [row for row in matched if str(row.get("status") or "").casefold() != "void"]
    if not matched:
        status = "none"
    elif not nonvoid:
        status = "void"
    else:
        states = {str(row.get("status") or "").casefold() or "open" for row in nonvoid}
        if states == {"paid"}:
            status = "paid"
        elif states == {"open"}:
            status = "open"
        else:
            status = "mixed"
    billed = Decimal("0.00")
    paid = Decimal("0.00")
    balance = Decimal("0.00")
    has_amount = False
    numbers: list[str] = []
    for row in nonvoid:
        amt = money(invoice_book.invoice_amount(row))
        if amt is not None:
            billed += amt
            has_amount = True
        got = money(invoice_book.amount_paid(row)) or Decimal("0.00")
        mark = Decimal("0.00")
        if str(row.get("extra_credit_kind") or "") == "paid":
            mark = money(row.get("extra_credit")) or Decimal("0.00")
        net = got - mark
        if net < 0:
            net = Decimal("0.00")
        if amt is not None and net > amt:
            net = amt
        paid += net
        if _open_balance(row):
            left = money(invoice_book.remaining_balance(row))
            if left is not None and left > 0:
                balance += left
        if invoice_book.is_saved_number(row.get("number")):
            numbers.append(invoice_book.parse_invoice_number(row.get("number")).display)
    contract = _estimate_contract(root, key, work, year_s) if root is not None else None
    extra = money(extra) or Decimal("0.00")
    extra_paid_mark = money(extra_paid_mark) or Decimal("0.00")
    billed = (money(billed) or Decimal("0.00")) - extra_paid_mark
    if billed < 0:
        billed = Decimal("0.00")
    paid = money(paid) or Decimal("0.00")
    balance = money(balance) or Decimal("0.00")
    other_paid = money(other_paid) or Decimal("0.00")
    paid_all = money(paid_all) or Decimal("0.00")
    return ContractMoney(
        billed=billed,
        paid=paid,
        balance=balance,
        status=status,
        invoice_numbers=tuple(numbers),
        has_amount=has_amount,
        contract=contract,
        extra_paid=extra,
        other_paid=other_paid,
        paid_all=paid_all,
    )


def has_open_invoice(rows, *, job_key: str, work: str, year: str) -> bool:
    key = screen_key(job_key, work, year)
    for row in rows or []:
        if isinstance(row, dict) and _same_contract(row, key) and _open_balance(row):
            return True
    return False


def link_payment_recorded(row: dict) -> bool:
    if not isinstance(row, dict):
        return False
    for entry in invoice_book.payments_for_display(row):
        detail = entry.get("detail")
        if isinstance(detail, dict) and str(detail.get("kind") or "") in {"card", "ach"}:
            return True
        if str(entry.get("method") or "").strip().casefold() in {"card", "ach"}:
            return True
    return False


def _shown_number(row: dict):
    raw = row.get("number") if isinstance(row, dict) else row
    try:
        parsed = invoice_book.parse_invoice_number(raw)
    except invoice_book.JobBooksError:
        return raw
    if parsed.series == "test":
        return parsed.display
    return parsed.n


def _number_value(row: dict):
    raw = row.get("number") if isinstance(row, dict) else row
    try:
        parsed = invoice_book.parse_invoice_number(raw)
    except invoice_book.JobBooksError:
        return None
    if parsed.series == "test":
        return parsed.display
    return parsed.n


def _year_matches(row_year: str, want: str) -> bool:
    if not want or not row_year:
        return True
    return row_year == want


def _open_balance(row: dict) -> bool:
    """Open, and still collectible. A blank amount stays open. Zero does not."""
    if str(row.get("status") or "").casefold() != "open":
        return False
    bal = money(invoice_book.remaining_balance(row))
    if bal is None:
        return True
    return bal > 0


def _same_contract(row: dict, key: tuple[str, str, str]) -> bool:
    got = contract_key(row)
    if got[0] != key[0] or got[1] != key[1]:
        return False
    return _year_matches(got[2], key[2])


def _name_for(key: tuple[str, str, str], names: dict) -> str:
    raw = names.get(key) or names.get((key[0], key[1], "")) or ""
    return str(raw or "").strip()


def matches_customer(row: dict, anchors: list[tuple[str, str, str]], names: dict) -> bool:
    """True when this invoice belongs to one of these jobs or that customer."""
    got = contract_key(row)
    row_name = _name_for(got, names).casefold()
    for anchor in anchors:
        if _same_contract(row, anchor):
            return True
        if got[0] and got[0] == anchor[0] and _year_matches(got[2], anchor[2]):
            return True
        anchor_name = _name_for(anchor, names).casefold()
        if row_name and anchor_name and row_name == anchor_name and _year_matches(got[2], anchor[2]):
            return True
    return False


def pool_220(rows: list[dict]) -> list[dict]:
    """Open invoices in phone payment order.

 Service, final, progress, change, and any other non-deposit come first.
 An open deposit stays after those, including while a service invoice is
 open. The first row is still the invoice a payment applies to.
 """
    found = [row for row in rows if isinstance(row, dict) and _open_balance(row)]
    preferred = [row for row in found if invoice_type(row) != "deposit"]
    deposits = [row for row in found if invoice_type(row) == "deposit"]
    return sorted(preferred, key=invoice_oldest) + sorted(deposits, key=invoice_oldest)


def open_pool(rows: list, *, job_key: str, work: str, year: object) -> list[dict]:
    """One job's open invoices, in phone payment order."""
    key = screen_key(job_key, work, year)
    matched = [row for row in rows if isinstance(row, dict) and _same_contract(row, key)]
    return pool_220(matched)


def _contract_next(rows: list[dict]) -> Optional[dict]:
    """This contract's next invoice. Service and extra work are not it.

 A progress, final, or change invoice comes first, oldest first. The
 deposit is next only when no draw is open.
 """
    draws = [row for row in rows if invoice_type(row) in DRAW_TYPES and _open_balance(row)]
    if draws:
        return sorted(draws, key=invoice_oldest)[0]
    deposits = [row for row in rows if invoice_type(row) == "deposit" and _open_balance(row)]
    if deposits:
        return sorted(deposits, key=invoice_oldest)[0]
    return None


def _dedupe(rows: list[dict]) -> list[dict]:
    seen: set = set()
    out: list[dict] = []
    for row in rows:
        token = _number_value(row)
        if token is None or token in seen:
            continue
        seen.add(token)
        out.append(row)
    return out


def picker_state(
    rows: list,
    *,
    anchors: list[tuple],
    names: Optional[dict] = None,
) -> dict:
    """Open invoices for the picker, the total still owed, and the pre-pick.

 One contract keeps today's payment order, so the first invoice is the
 selection. Two or more open contracts select the oldest contract's
 next invoice. A service invoice is not that selection.
 """
    name_map = names or {}
    keys = [screen_key(*anchor) for anchor in anchors]
    matched = [
        row
        for row in rows
        if isinstance(row, dict) and matches_customer(row, keys, name_map)
    ]
    groups: dict[tuple[str, str, str], list[dict]] = {}
    for row in matched:
        if not _open_balance(row):
            continue
        groups.setdefault(contract_key(row), []).append(row)
    display: list[dict] = []
    for group in groups.values():
        display.extend(pool_220(group))
    display = sorted(_dedupe(display), key=lambda row: (invoice_type(row) == "deposit", invoice_oldest(row)))
    contracts = {
        key: group
        for key, group in groups.items()
        if any(is_contract(row) for row in group)
    }
    chosen: Optional[dict] = None
    if len(contracts) >= 2:
        nexts = [nxt for nxt in (_contract_next(group) for group in contracts.values()) if nxt]
        if nexts:
            chosen = sorted(nexts, key=invoice_oldest)[0]
    if chosen is None and display:
        chosen = display[0]
    items: list[dict] = []
    total = Decimal("0.00")
    for row in display:
        number = _number_value(row)
        if number is None:
            continue
        bal = money(invoice_book.remaining_balance(row))
        if bal is None:
            shown = ""
        else:
            shown = f"{bal:.2f}"
            if bal > 0:
                total += bal
        items.append(
            {
                "number": number,
                "type": invoice_type(row),
                "balance": shown,
                "due_label": due_label(rows, row),
                "job_key": str(row.get("job_key") or "").strip(),
                "work": str(row.get("work") or "").strip(),
                "year": invoice_book._row_year(row),
            }
        )
    summed = money(total)
    prepick = ""
    if chosen is not None:
        token = _number_value(chosen)
        prepick = "" if token is None else str(token)
    return {
        "invoices": items,
        "open_total": f"{summed:.2f}" if summed is not None else "0.00",
        "prepick": prepick,
    }


def picker_option_text(item: dict) -> str:
    """One pay-picker line, including the due words."""
    number = item.get("number")
    kind = str(item.get("type") or "").strip()
    label = f"#{number} {kind}".strip()
    work_name = str(item.get("work") or "").strip()
    if work_name:
        label += f" · {work_name}"
    if item.get("balance"):
        label += f" · ${item['balance']}"
    due = str(item.get("due_label") or "").strip()
    if due:
        label += f" · {due}"
    return label


def credit_targets(
    rows,
    *,
    job_key: str,
    work: str = "",
    year: object = "",
    customer_job_keys=None,
) -> list[dict]:
    """Open invoices Ed can put a stored credit on, in phone payment order."""
    keys = {str(job_key or "").strip()}
    for extra in customer_job_keys or []:
        text = str(extra or "").strip()
        if text:
            keys.add(text)
    found = [
        row
        for row in rows or []
        if isinstance(row, dict) and str(row.get("job_key") or "").strip() in keys and _open_balance(row)
    ]
    items = []
    for row in pool_220(found):
        number = _number_value(row)
        if number is None:
            continue
        bal = money(invoice_book.remaining_balance(row))
        items.append(
            {
                "number": number,
                "type": invoice_type(row),
                "balance": "" if bal is None else f"{bal:.2f}",
                "due_label": due_label(rows, row),
                "job_key": str(row.get("job_key") or "").strip(),
                "work": str(row.get("work") or "").strip(),
                "year": invoice_book._row_year(row),
            }
        )
    return items


def _credit_flag(extra: Decimal) -> str:
    if extra == extra.to_integral_value():
        shown = f"{extra:,.0f}"
    else:
        shown = f"{extra:,.2f}"
    return f"Credit owed ${shown}"


def board_face(rows, *, job_key: str, work: str = "", year: str = "", root=None) -> dict:
    """Invoice balance and a stored credit for one board card."""
    figures = contract_money(rows, job_key=job_key, work=work, year=year, root=root)
    owed = figures.balance
    extra = figures.extra_paid
    flag = _credit_flag(extra) if extra > 0 and owed <= 0 else ""
    open_job = owed > 0 or extra > 0
    contract = figures.contract
    left = None
    if contract is not None:
        left = contract - figures.paid
        if left < 0:
            left = Decimal("0.00")
        left = money(left) or Decimal("0.00")
    return {
        "owed": f"{owed:.2f}",
        "credit": f"{extra:.2f}",
        "open": open_job,
        "has_invoices": bool(figures.has_amount or extra > 0),
        "credit_flag": flag,
        "quoted": not open_job,
        "contract": "" if contract is None else f"{contract:.2f}",
        "left": "" if left is None else f"{left:.2f}",
    }


def board_stage(stage: str, face: dict) -> str:
    """A quoted card with invoice money or a credit leaves the Quoted column."""
    if face.get("open") and str(stage or "") == "quoted":
        return "won"
    return str(stage or "")


def _board_dollars(amount: Decimal) -> str:
    if amount == amount.to_integral_value():
        return f"${amount:,.0f}"
    return f"${amount:,.2f}"


def board_money_text(face: dict, quote_total) -> str:
    """What's left of the contract, as $X left of $Y.

 X is the contract minus paid on contract invoices. A job with no
 contract still shows the quote. Stage and the credit flag stay put.
 """
    contract = money(face.get("contract")) if isinstance(face, dict) else None
    if contract is not None:
        left = money(face.get("left"))
        if left is None or left < 0:
            left = Decimal("0.00")
        return f"{_board_dollars(left)} left of {_board_dollars(contract)}"
    if face.get("has_invoices"):
        amount = money(face.get("owed"))
    else:
        amount = money(quote_total)
    if amount is None:
        return "—"
    return f"${amount:,.2f}"


def _read_rows(root: Path) -> list[dict]:
    book = invoice_book.read_book(root=root)
    rows = book.get("rows") if isinstance(book, dict) else None
    found = [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
    test_path = Path(root) / "_SYSTEM" / "invoice-book-test.json"
    # In the TEST-only books root read_book already returned that TEST book.
    if test_path.is_file() and not invoice_book.is_test_books_root(root):
        test_book = invoice_book._load_unlocked(test_path)
        extra = test_book.get("rows") if isinstance(test_book, dict) else None
        if isinstance(extra, list):
            found.extend(row for row in extra if isinstance(row, dict))
    return found


def _find_number(rows: list[dict], number: object) -> Optional[dict]:
    for row in rows:
        if invoice_book.same_invoice_number(row.get("number"), number):
            return row
    return None


def _tagged(rows: list[dict], token: str, job_key: str) -> Optional[dict]:
    if not token:
        return None
    for row in rows:
        if token not in str(row.get("notes") or ""):
            continue
        if str(row.get("job_key") or "").strip() != job_key:
            continue
        return row
    return None


def invoice_day(year: object) -> str:
    """Invoice date in the job year, so the new invoice stays on that job."""
    today = date.today()
    year_s = str(year or "").strip()
    if len(year_s) == 4 and year_s.isdigit():
        try:
            return today.replace(year=int(year_s)).isoformat()
        except ValueError:
            return date(int(year_s), today.month, 28).isoformat()
    return today.isoformat()


def applied_money(amount) -> str:
    """``$N`` or ``$N``."""
    got = money(amount)
    if got is None:
        return "$0"
    text = f"{got:.2f}"
    if text.endswith(".00"):
        return "$" + text[:-3]
    return "$" + text


def applied_line(number: object, amount) -> str:
    try:
        label = invoice_book.parse_invoice_number(number).display
    except invoice_book.JobBooksError:
        label = str(number)
    return f"Applied {applied_money(amount)} to #{label}"


def customer_credit_label(amount) -> str:
    """``Credit $N`` when the customer is owed money. Blank at zero."""
    got = money(amount)
    if got is None or got <= 0:
        return ""
    return f"Credit ${got:.2f}"


def customer_credit_total(rows, *, job_key: str, work: str = "", year: str = "") -> Decimal:
    """Sum ``customer_credits`` on this job. Ignores ``extra_credit``."""
    key = screen_key(job_key, work, year)
    total = Decimal("0.00")
    for row in rows or []:
        if not isinstance(row, dict) or not _same_contract(row, key):
            continue
        if str(row.get("status") or "").casefold() == "void":
            continue
        for item in row.get("customer_credits") or []:
            if isinstance(item, dict):
                total += money(item.get("amount")) or Decimal("0.00")
    return money(total) or Decimal("0.00")


def _overpay_counts(kind: str, row: dict | None, *, standin: bool) -> bool:
    """True when this payment is part of the contract paid-to-date.

 A service or extra invoice on an estimate job is separate work. It
 does not push the contract past its total. A service-only job counts
 a payment on a service invoice that is already the bill.
 """
    if row is not None:
        if standin:
            return invoice_type(row) == "service"
        return is_contract(row)
    if standin:
        return False
    return kind not in SEPARATE_TYPES


def overpay_preview(
    root: Path,
    job_key: str,
    work: str,
    year: object,
    payment,
    *,
    kind: str = "invoice",
    row: dict | None = None,
) -> Optional[dict]:
    """Needs-confirm when this payment would pass the contract, in cents.

 No contract total means no warning. A payment that does not count
 toward that contract is not a warning. The caller writes nothing
 until confirm. Exact and short payments return None.
 """
    paid = money(payment)
    if paid is None or paid <= 0:
        return None
    try:
        import phone_job

        sched = phone_job.schedule_summary(job_key, year=year, work=work, root=str(root))
    except Exception:
        return None
    contract = money((sched or {}).get("contract_total"))
    if contract is None or contract <= 0:
        return None
    standin = str((sched or {}).get("contract_source") or "") == "service"
    if not _overpay_counts(str(kind or "invoice"), row if isinstance(row, dict) else None, standin=standin):
        return None
    collected = money((sched or {}).get("paid_to_date")) or Decimal("0.00")
    due = money(contract - collected)
    if due is None:
        return None
    if due < 0:
        due = Decimal("0.00")
    if paid <= due:
        return None
    over = money(paid - due)
    if over is None or over <= 0:
        return None
    return {
        "needs_confirm": True,
        "ok": False,
        "wrote": False,
        "amount_due": f"{due:.2f}",
        "payment": f"{paid:.2f}",
        "overpay": f"{over:.2f}",
    }


def payment_slices(rows: list, paid, *, allow_remainder: bool = False) -> list[tuple[int, object]]:
    """Split ``paid`` across these invoices. Refuse when it does not fit.

 Nothing is written here. An invoice with no amount takes the whole
 payment only when nothing ahead of it still has a balance.
 ``allow_remainder`` keeps the extra on the last invoice. A confirmed
 overpay uses that. A normal payment still refuses.
 """
    if not rows:
        raise PayRulesError("This job has no open invoice.")
    left = paid
    slices: list[tuple[int, object]] = []
    for row in rows:
        if left is None or left <= 0:
            break
        room = money(invoice_book.remaining_balance(row))
        token = _number_value(row)
        if token is None:
            continue
        if room is None:
            if slices:
                break
            return [(token, paid)]
        if room <= 0:
            continue
        take = room if room <= left else left
        slices.append((token, take))
        left = money(left - take)
    if left is not None and left > 0:
        if allow_remainder:
            if slices:
                number, take = slices[-1]
                slices[-1] = (number, money(take + left))
                return slices
            for row in rows:
                token = _number_value(row)
                if token is not None:
                    return [(token, paid)]
        open_total = money(paid - left)
        if open_total is None or open_total <= 0:
            raise PayRulesError("Nothing is still open on this job. Nothing was logged.")
        raise PayRulesError(
            f"That payment is ${left:.2f} more than what is still open "
            f"(${open_total:.2f}). Nothing was logged."
        )
    if not slices:
        raise PayRulesError("This job has no open invoice.")
    return slices


def _forward(rows: list[dict], number: object) -> list[dict]:
    ordered = sorted(rows, key=invoice_oldest)
    for index, row in enumerate(ordered):
        if invoice_book.same_invoice_number(row.get("number"), number):
            return ordered[index:]
    raise PayRulesError("That invoice is not open on this job. Nothing was logged.")


def _lane(rows: list[dict], start: dict) -> list[dict]:
    """Invoices this payment may spill across. One contract, one lane.

 A service or extra payment stays on service and extra invoices. A
 deposit stays on deposit invoices. A draw stays on progress, final,
 and change invoices. Nothing here crosses to another job.
 """
    key = contract_key(start)
    same = [row for row in rows if _open_balance(row) and contract_key(row) == key]
    kind = invoice_type(start)
    if kind in SEPARATE_TYPES or kind not in CONTRACT_TYPES:
        lane = [row for row in same if invoice_type(row) not in CONTRACT_TYPES]
    elif kind == "deposit":
        lane = [row for row in same if invoice_type(row) == "deposit"]
    else:
        lane = [row for row in same if invoice_type(row) in DRAW_TYPES]
    return _forward(lane, _number_value(start))


def _require_customer(row: dict, anchors: list[tuple[str, str, str]], names: dict) -> None:
    if not matches_customer(row, anchors, names):
        raise PayRulesError("That invoice is not open on this job. Nothing was logged.")


def _allocate(
    root: Path,
    *,
    job_key: str,
    work: str,
    year: object,
    inv_type: str,
    amount,
    notes: str,
) -> dict:
    return invoice_book.allocate_invoice(
        job_key=job_key,
        work=work,
        inv_type=inv_type,
        amount=f"{amount:.2f}",
        status="open",
        notes=notes,
        inv_date=invoice_day(year),
        root=root,
    )


_OPENED = "card-opened:"
_CARD_REPEAT = timedelta(minutes=3)


def _card_opened(row: dict) -> Optional[datetime]:
    notes = str(row.get("notes") or "")
    mark = notes.find(_OPENED)
    if mark < 0:
        return None
    raw = notes[mark + len(_OPENED):].split()
    if not raw:
        return None
    try:
        opened = datetime.fromisoformat(raw[0])
    except ValueError:
        return None
    if opened.tzinfo is None:
        opened = opened.replace(tzinfo=_EASTERN)
    return opened.astimezone(_EASTERN)


def _stamp_notes(notes: str, *, channel: str = "") -> str:
    text = str(notes or "").strip()
    if str(channel or "").strip().casefold() != "card":
        return text
    opened = datetime.now(_EASTERN).replace(microsecond=0).isoformat()
    mark = f"{_OPENED}{opened}"
    if text:
        return f"{text} {mark}"
    return mark


def _recent_card_invoice(rows: list[dict], *, key: tuple[str, str, str], kind: str, amount) -> Optional[dict]:
    """The open invoice this same tap already made, inside the repeat window."""
    paid = money(amount)
    if paid is None:
        return None
    now = datetime.now(_EASTERN)
    found: list[tuple[datetime, dict]] = []
    for row in rows:
        if not isinstance(row, dict) or not _same_contract(row, key):
            continue
        if invoice_type(row) != kind or str(row.get("status") or "").casefold() == "void":
            continue
        if not _open_balance(row) or money(row.get("amount")) != paid:
            continue
        opened = _card_opened(row)
        if opened is None:
            continue
        if now - opened > _CARD_REPEAT or opened - now > timedelta(minutes=1):
            continue
        found.append((opened, row))
    if not found:
        return None
    found.sort(key=lambda item: item[0])
    return found[0][1]


def void_failed_card_invoice(number: int, *, root: Path, created: bool) -> bool:
    """Void the invoice this card-link request just opened when Stripe made no link."""
    if not created:
        return False
    row = _find_number(_read_rows(root), int(number))
    if row is None or str(row.get("status") or "").casefold() == "void":
        return False
    if str(row.get("pay_link_card") or "").strip() or str(row.get("pay_link_ach") or "").strip():
        return False
    paid = money(invoice_book.amount_paid(row))
    if paid is not None and paid > 0:
        return False
    try:
        invoice_book.mark_void(int(number), root=root)
    except invoice_book.ClosePaidSyncError as exc:
        # The invoice is void in the book. This is cleanup after a failed card link, so a
        # close.txt that could not be rewritten does not replace the card-link message.
        invoice_book.note_close_sync_error("void_failed_card_invoice", exc)
    return True


def _open_deposit(rows: list[dict], key: tuple[str, str, str]) -> Optional[dict]:
    found = [
        row
        for row in rows
        if _same_contract(row, key) and invoice_type(row) == "deposit" and _open_balance(row)
    ]
    if not found:
        return None
    return sorted(found, key=invoice_oldest)[0]


def _refuse_separate_on_contract(kind: str, row: Optional[dict]) -> None:
    if row is None or not is_contract(row):
        return
    if kind == "service":
        raise PayRulesError(
            "A service payment does not go on a contract invoice. Nothing was logged."
        )
    if kind == "extra":
        raise PayRulesError(
            "An extra-work payment does not go on a contract invoice. Nothing was logged."
        )


def _over_cap(paid, room) -> None:
    if room is None or room <= 0:
        raise PayRulesError("That invoice has no balance to collect.")
    if paid > room:
        raise PayRulesError(
            "That is more than this invoice. Make a second link for the next invoice."
        )


def resolve_card_invoice(
    *,
    root: Path,
    amount,
    job_key: str,
    work: str,
    year: object,
    invoice_number: str = "",
    invoice_type_name: str = "",
    customer_names: Optional[dict] = None,
    client_id: str = "",
    source: str = "phone",
) -> tuple[dict, bool]:
    """The invoice a card link pays. May allocate a deposit, service, or extra.

 Returns the row and whether this call allocated it. An amount above
 an existing invoice is refused. The extra does not spill.
 """
    paid = money(amount)
    if paid is None or paid <= 0:
        raise PayRulesError("Enter the amount for this pay link.")
    names = customer_names or {}
    anchor = screen_key(job_key, work, year)
    rows = _read_rows(root)
    kind = str(invoice_type_name or "").strip().casefold()
    target = str(invoice_number or "").strip()
    named = _find_number(rows, int(target)) if target.isdigit() else None
    if target and not target.isdigit():
        raise PayRulesError("Pick an open invoice for this card link.")
    if named is not None:
        _require_customer(named, [anchor], names)
    if kind in SEPARATE_TYPES and named is not None:
        _refuse_separate_on_contract(kind, named)
        if not _open_balance(named):
            raise PayRulesError("That invoice has no balance to collect.")
        _over_cap(paid, money(invoice_book.remaining_balance(named)))
        return named, False
    if kind in SEPARATE_TYPES:
        recent = _recent_card_invoice(rows, key=anchor, kind=kind, amount=paid)
        if recent is not None:
            return recent, False
        return (
            _new_separate(
                root,
                rows,
                kind=kind,
                amount=paid,
                job_key=anchor[0],
                work=work,
                year=year,
                client_id=client_id,
                source=source,
                channel="card",
            ),
            True,
        )
    if kind == "deposit":
        if named is not None and invoice_type(named) != "deposit":
            raise PayRulesError(
                "A deposit goes on this contract's deposit invoice. Nothing was logged."
            )
        if named is not None and invoice_type(named) == "deposit":
            if not _open_balance(named):
                raise PayRulesError("That invoice has no balance to collect.")
            _over_cap(paid, money(invoice_book.remaining_balance(named)))
            return named, False
        existing = _open_deposit(rows, anchor)
        if existing is not None:
            _over_cap(paid, money(invoice_book.remaining_balance(existing)))
            return existing, False
        return (
            _new_deposit(
                root,
                rows,
                amount=paid,
                job_key=anchor[0],
                work=work,
                year=year,
                client_id=client_id,
                source=source,
                channel="card",
            ),
            True,
        )
    if kind and kind not in {"deposit", "service", "extra"}:
        raise PayRulesError("Pick Deposit, Service, or Extra for this card link.")
    if named is not None:
        if not _open_balance(named):
            raise PayRulesError("That invoice has no balance to collect.")
        _over_cap(paid, money(invoice_book.remaining_balance(named)))
        return named, False
    pool = open_pool(rows, job_key=job_key, work=work, year=year)
    if pool:
        raise PayRulesError("Pick an open invoice for this card link.")
    return (
        _new_open_contract(
            root,
            rows,
            amount=paid,
            job_key=anchor[0],
            work=work,
            year=year,
            client_id=client_id,
            source=source,
            channel="card",
        ),
        True,
    )


def _tag(source: str, channel: str, kind: str, client_id: str) -> str:
    token = str(client_id or "").strip()
    if not token or source != "phone":
        return ""
    if channel == "card" and kind in {"deposit", "progress", "final", "change"}:
        return f"phone-{kind}:{token}"
    if channel == "card" and kind == "service":
        return f"phone-card:service:{token}"
    if channel == "card" and kind == "extra":
        return f"phone-card:extra:{token}"
    if channel == "log" and kind == "deposit":
        return f"phone-log:{token}"
    if channel == "log" and kind in SEPARATE_TYPES:
        return f"phone-log:{kind}:{token}"
    return ""


def _new_separate(
    root: Path,
    rows: list[dict],
    *,
    kind: str,
    amount,
    job_key: str,
    work: str,
    year: object,
    client_id: str,
    source: str,
    channel: str,
) -> dict:
    token = _tag(source, channel, kind, client_id)
    existing = _tagged(rows, token, job_key)
    if existing is not None:
        if invoice_type(existing) != kind:
            raise PayRulesError("That saved invoice is not this kind of work.")
        return existing
    return _allocate(
        root,
        job_key=job_key,
        work=work,
        year=year,
        inv_type=kind,
        amount=amount,
        notes=_stamp_notes(token, channel=channel),
    )


def _contract_total(root: Path, job_key: str, work: str, year: object):
    try:
        import phone_job

        sched = phone_job.schedule_summary(job_key, year=year, work=work, root=str(root))
    except Exception:
        return None
    raw = str((sched or {}).get("contract_total") or "").strip()
    if not raw:
        return None
    total = money(raw)
    if total is None or total <= 0:
        return None
    return total


def _type_for_new_contract(rows, *, job_key: str, work: str, year: object, amount, root: Path) -> str:
    """Type for a contract invoice created because nothing is open.

 Final when this payment covers what is left. Deposit when nothing has
 been paid yet. Progress when money is already in and this payment is short.
 """
    paid_now = money(amount) or Decimal("0.00")
    figures = contract_money(
        rows,
        job_key=str(job_key),
        work=str(work or ""),
        year=str(year or ""),
        root=root,
    )
    contract = _contract_total(root, job_key, work, year)
    if contract is not None and figures.paid + paid_now >= contract:
        return "final"
    if figures.paid <= 0:
        return "deposit"
    return "progress"


def _new_open_contract(
    root: Path,
    rows: list[dict],
    *,
    amount,
    job_key: str,
    work: str,
    year: object,
    client_id: str,
    source: str,
    channel: str,
) -> dict:
    kind = _type_for_new_contract(
        rows,
        job_key=job_key,
        work=work,
        year=year,
        amount=amount,
        root=root,
    )
    token = _tag(source, channel, "deposit", client_id)
    existing = _tagged(rows, token, job_key)
    if existing is not None:
        return existing
    return _allocate(
        root,
        job_key=job_key,
        work=work,
        year=year,
        inv_type=kind,
        amount=amount,
        notes=_stamp_notes(token, channel=channel),
    )


def _new_deposit(
    root: Path,
    rows: list[dict],
    *,
    amount,
    job_key: str,
    work: str,
    year: object,
    client_id: str,
    source: str,
    channel: str,
) -> dict:
    kind = _type_for_new_contract(
        rows,
        job_key=job_key,
        work=work,
        year=year,
        amount=amount,
        root=root,
    )
    token = _tag(source, channel, kind, client_id)
    existing = _tagged(rows, token, job_key)
    if existing is not None:
        return existing
    return _allocate(
        root,
        job_key=job_key,
        work=work,
        year=year,
        inv_type=kind,
        amount=amount,
        notes=_stamp_notes(token, channel=channel),
    )


def _books_amounts(slices: list, excess) -> list:
    """What each slice should post. The excess comes off the last slices.

 A normal payment has no excess, so each slice posts its full amount.
 """
    left = money(excess) or Decimal("0.00")
    if left < 0:
        left = Decimal("0.00")
    adjusted: list = []
    for _number, take in reversed(slices):
        take_m = money(take) or Decimal("0.00")
        cut = left if left < take_m else take_m
        adjusted.append(money(take_m - cut) or Decimal("0.00"))
        left = money(left - cut) or Decimal("0.00")
    adjusted.reverse()
    return adjusted


def _books_payment(payment: dict, books_amount) -> dict:
    """The payment the books should see. The stored payment is left whole."""
    full = money(payment.get("amount"))
    portion = money(books_amount)
    if portion is None or full is None or portion == full:
        return payment
    posted = dict(payment)
    posted["amount"] = float(portion)
    return posted


def _record(number: object, take, method: str, paid_date, root: Path, check_number: str = "") -> dict:
    return invoice_book.record_payment(
        number,
        amount=f"{take:.2f}",
        method=method,
        paid_date=paid_date,
        check_number=check_number,
        root=root,
    )


def _finish(
    slices: list,
    *,
    record: bool,
    method: str,
    paid_date,
    root: Path,
    paid,
    check_number: str = "",
    job_key: str = "",
    work: str = "",
    year: object = "",
    overpay: Optional[dict] = None,
    customer: str = "",
) -> dict:
    warnings: list[str] = []
    last_saved = None
    excess = overpay.get("overpay") if overpay else None
    books_takes = _books_amounts(slices, excess)
    if record:
        method_name = str(method or "").strip().casefold()
        for (number, take), books_amt in zip(slices, books_takes):
            saved = _record(number, take, method, paid_date, root, check_number)
            last_saved = saved if isinstance(saved, dict) else last_saved
            if method_name not in {"cash", "check"} or not isinstance(saved, dict):
                continue
            if books_amt is None or books_amt <= 0:
                continue
            payments = saved.get("payments")
            last = payments[-1] if isinstance(payments, list) and payments else None
            if not isinstance(last, dict):
                continue
            if str(last.get("method") or "").strip().casefold() != method_name:
                continue
            line = ""  # GnuCash posting is not included in this demo
            if line:
                warnings.append(line)
    if overpay and isinstance(last_saved, dict):
        payments = last_saved.get("payments") if isinstance(last_saved.get("payments"), list) else []
        last = payments[-1] if payments and isinstance(payments[-1], dict) else {}
        invoice_book.append_customer_credit(
            last_saved.get("number"),
            amount=overpay.get("overpay"),
            customer=customer,
            job_key=str(last_saved.get("job_key") or job_key),
            payment_id=str(last.get("payment_id") or ""),
            root=root,
        )
    if not slices:
        raise PayRulesError("This payment was not applied. Nothing was logged.")
    result = {
        "invoice_number": slices[0][0],
        "applied": [applied_line(number, take) for number, take in slices],
        "amount": f"{paid:.2f}",
    }
    if warnings:
        result["books_warning"] = "\n".join(warnings)
    if overpay:
        result["customer_credit"] = str(overpay.get("overpay") or "")
        result["customer_credit_label"] = customer_credit_label(overpay.get("overpay"))
    key = str(job_key or "").strip()
    slug = str(work or "").strip()
    if key and slug:
        try:
            import job_auto_close

            result["auto_close"] = job_auto_close.sync_paid_close(
                key,
                year=year,
                work=slug,
                root=str(root),
                payment_date=str(paid_date or "")[:10],
            )
        except Exception as exc:  # noqa: BLE001 — the payment is already in the book
            result["auto_close"] = {"ok": False, "closed": False, "reason": str(exc)[:300]}
    return result


def apply_payment(
    *,
    root: Path,
    amount,
    method: str,
    kind: str,
    job_key: str,
    work: str,
    year: object,
    invoice_number: str = "",
    customer_names: Optional[dict] = None,
    client_id: str = "",
    source: str = "phone",
    paid_date=None,
    check_number: str = "",
    confirm_overpay: bool = False,
) -> dict:
    """Log a payment. Desk and phone both call this.

 ``kind`` is invoice, deposit, service, extra, or change. A service or
 extra payment aimed at a contract invoice is refused. Spill never
 leaves the contract the payment started on.
 """
    paid = money(amount)
    if paid is None or paid <= 0:
        raise PayRulesError("Enter the amount of this payment.")
    method_n = str(method or "").strip().casefold()
    if method_n not in invoice_book.PAYMENT_METHODS:
        raise PayRulesError(
            f"Payment method must be one of {', '.join(invoice_book.PAYMENT_METHODS)}."
        )
    want = str(kind or "invoice").strip().casefold() or "invoice"
    if want not in LOG_KINDS:
        raise PayRulesError(
            "Log can start a deposit invoice, or pay the open invoices. Nothing was logged."
        )
    names = customer_names or {}
    anchor = screen_key(job_key, work, year)
    anchors = [anchor]
    overpay = None
    create_amount = paid

    def _guard(kind: str, row: dict | None):
        nonlocal overpay, create_amount
        found = overpay_preview(
            root, anchor[0], work, year, paid, kind=kind, row=row
        )
        if found is None:
            return None
        if not confirm_overpay:
            return found
        overpay = found
        due_amt = money(found.get("amount_due"))
        if due_amt is not None and due_amt > 0:
            create_amount = due_amt
        return None

    def _close_after(slices, **kwargs):
        return _finish(
            slices,
            job_key=anchor[0],
            work=work,
            year=year,
            overpay=overpay,
            customer=_name_for(anchor, names),
            **kwargs,
        )

    rows = _read_rows(root)
    target = str(invoice_number or "").strip()
    if target and not invoice_book.is_saved_number(target):
        raise PayRulesError(
            "Log can start a deposit invoice, or pay the open invoices. Nothing was logged."
        )
    named = _find_number(rows, target) if target else None
    if check_number and method_n != "check":
        raise PayRulesError("A check number is only for a check.")
    if named is not None:
        _require_customer(named, anchors, names)
    if want in SEPARATE_TYPES:
        _refuse_separate_on_contract(want, named if target else None)
        if named is not None and is_separate(named):
            if not _open_balance(named):
                raise PayRulesError("That invoice is not open on this job. Nothing was logged.")
            blocked = _guard(want, named)
            if blocked is not None:
                return blocked
            slices = payment_slices(_lane(rows, named), paid, allow_remainder=overpay is not None)
            return _close_after(slices, record=True, method=method_n, paid_date=paid_date, root=root, paid=paid, check_number=check_number)
        blocked = _guard(want, None)
        if blocked is not None:
            return blocked
        row = _new_separate(
            root,
            rows,
            kind=want,
            amount=create_amount,
            job_key=anchor[0],
            work=work,
            year=year,
            client_id=client_id,
            source=source,
            channel="log",
        )
        number = _number_value(row)
        room = money(invoice_book.remaining_balance(row))
        if room is not None and room <= 0:
            show = money(row.get("amount_paid")) or paid
            return _close_after([(number, show)], record=False, method=method_n, paid_date=paid_date, root=root, paid=paid, check_number=check_number)
        if room is not None and paid > room and overpay is None:
            raise PayRulesError(
                f"That payment is ${paid - room:.2f} more than what is still open "
                f"(${room:.2f}). Nothing was logged."
            )
        take = paid if overpay is not None or room is None or paid <= room else room
        return _close_after([(number, take)], record=True, method=method_n, paid_date=paid_date, root=root, paid=paid, check_number=check_number)
    if want == "deposit":
        if named is not None and invoice_type(named) != "deposit":
            raise PayRulesError(
                "A deposit goes on this contract's deposit invoice. Nothing was logged."
            )
        if named is not None and _open_balance(named):
            existing = named
            file_work = str(named.get("work") or work)
            file_key = str(named.get("job_key") or anchor[0]).strip()
        else:
            existing = _open_deposit(rows, anchor)
            file_work = work
            file_key = anchor[0]
        if existing is not None:
            blocked = _guard(want, existing)
            if blocked is not None:
                return blocked
            slices = payment_slices(_lane(rows, existing), paid, allow_remainder=overpay is not None)
            return _close_after(slices, record=True, method=method_n, paid_date=paid_date, root=root, paid=paid, check_number=check_number)
        blocked = _guard(want, None)
        if blocked is not None:
            return blocked
        row = _new_deposit(
            root,
            rows,
            amount=create_amount,
            job_key=file_key,
            work=file_work,
            year=year,
            client_id=client_id,
            source=source,
            channel="log",
        )
        number = _number_value(row)
        room = money(invoice_book.remaining_balance(row))
        if room is not None and room <= 0:
            show = money(row.get("amount_paid")) or paid
            return _close_after([(number, show)], record=False, method=method_n, paid_date=paid_date, root=root, paid=paid, check_number=check_number)
        if room is not None and paid > room and overpay is None:
            raise PayRulesError(
                f"That payment is ${(paid - room):.2f} more than what is still open "
                f"(${room:.2f}). Nothing was logged."
            )
        return _close_after([(number, paid)], record=True, method=method_n, paid_date=paid_date, root=root, paid=paid, check_number=check_number)
    if want == "change":
        key = contract_key(named) if named is not None and is_contract(named) else anchor
        changes = [
            row
            for row in rows
            if _same_contract(row, key) and invoice_type(row) == "change" and _open_balance(row)
        ]
        if not changes:
            raise PayRulesError("No change order is open on this contract. Nothing was logged.")
        start = sorted(changes, key=invoice_oldest)[0]
        blocked = _guard(want, start)
        if blocked is not None:
            return blocked
        slices = payment_slices(_lane(rows, start), paid, allow_remainder=overpay is not None)
        return _close_after(slices, record=True, method=method_n, paid_date=paid_date, root=root, paid=paid, check_number=check_number)
    if named is None and target:
        state = picker_state(rows, anchors=anchors, names=names)
        if not state["invoices"]:
            raise PayRulesError("Nothing is still open on this job. Nothing was logged.")
        raise PayRulesError("That invoice is not open on this job. Nothing was logged.")
    if named is None:
        state = picker_state(rows, anchors=anchors, names=names)
        if not state["prepick"]:
            blocked = _guard(want, None)
            if blocked is not None:
                return blocked
            row = _new_open_contract(
                root,
                rows,
                amount=create_amount,
                job_key=anchor[0],
                work=work,
                year=year,
                client_id=client_id,
                source=source,
                channel="log",
            )
            number = _number_value(row)
            room = money(invoice_book.remaining_balance(row))
            if room is not None and room <= 0:
                show = money(row.get("amount_paid")) or paid
                return _close_after(
                    [(number, show)],
                    record=False,
                    method=method_n,
                    paid_date=paid_date,
                    root=root,
                    paid=paid,
                    check_number=check_number,
                )
            return _close_after([(number, paid)], record=True, method=method_n, paid_date=paid_date, root=root, paid=paid, check_number=check_number)
        named = _find_number(rows, state["prepick"])
        if named is None or not _open_balance(named):
            raise PayRulesError("Nothing is still open on this job. Nothing was logged.")
    elif not _open_balance(named):
        raise PayRulesError("That invoice is not open on this job. Nothing was logged.")
    blocked = _guard(want, named)
    if blocked is not None:
        return blocked
    slices = payment_slices(_lane(rows, named), paid, allow_remainder=overpay is not None)
    return _close_after(slices, record=True, method=method_n, paid_date=paid_date, root=root, paid=paid, check_number=check_number)


def _money_text(amount) -> str:
    got = money(amount)
    if got is None:
        return "0.00"
    return f"{got:.2f}"


def _paid_moment(row: dict) -> datetime:
    latest = None
    funding = str(row.get("card_funding") or "")
    for entry in invoice_book.payments_for_display(row):
        detail = invoice_book.parse_detail(
            entry.get("detail"),
            method=str(entry.get("method") or ""),
            day=str(entry.get("date") or ""),
            funding=funding,
        )
        moment = payment_detail.paid_moment(detail)
        if latest is None or moment > latest:
            latest = moment
    if latest is not None:
        return latest
    text = str(row.get("date") or "")[:10]
    try:
        day = date.fromisoformat(text)
    except ValueError:
        day = date.min
    return datetime.combine(day, time.min, tzinfo=_EASTERN)


def _payment_lines(invoice: dict) -> list[dict]:
    """Payment received lines, newest first. Balance left walks oldest to newest."""
    entries = invoice_book.payments_for_display(invoice)
    total = money(invoice_book.invoice_amount(invoice))
    running = Decimal("0.00")
    built: list[dict] = []
    # an overpay credit (append_customer_credit, same payment id)
    # was received but not applied to the invoice. Applied is the payment less that credit.
    credit_by_payment: dict[str, Decimal] = {}
    for item in invoice.get("customer_credits") or []:
        if not isinstance(item, dict):
            continue
        pid = str(item.get("payment_id") or "").strip()
        got = money(item.get("amount"))
        if pid and got is not None and got > 0:
            credit_by_payment[pid] = money(credit_by_payment.get(pid, Decimal("0.00")) + got) or got
    for entry in entries:
        received = money(entry.get("amount")) or Decimal("0.00")
        credit = credit_by_payment.pop(str(entry.get("payment_id") or "").strip(), Decimal("0.00"))
        if credit > received:
            credit = received
        applied = money(received - credit) or Decimal("0.00")
        method_name = str(entry.get("method") or "").strip().casefold()
        funding = str(entry.get("card_funding") or invoice.get("card_funding") or "").strip().casefold()
        if method_name in {"ach", "cash", "check", "wallet"} or funding in {"debit", "prepaid"}:
            surcharge = Decimal("0.00")
        else:
            surcharge = money(entry.get("processing_fee")) or Decimal("0.00")
        charged = money(received + surcharge) or received
        running = money(running + applied) or running
        left = ""
        if total is not None:
            remain = money(total - running)
            if remain is not None and remain < 0:
                remain = Decimal("0.00")
            left = _money_text(remain)
        ref = str(entry.get("external_id") or "").strip()
        parsed = invoice_book.parse_detail(
            entry.get("detail"),
            method=str(entry.get("method") or ""),
            day=str(entry.get("date") or ""),
            funding=str(invoice.get("card_funding") or ""),
        )
        line = invoice_book.detail_line(parsed)
        if isinstance(parsed, payment_detail.DatedDetail):
            method_line, _, when = line.partition(", ")
        else:
            method_line = line
            _head, sep, clock = line.partition(", ")
            when = clock if sep else line
        built.append(
            {
                "applied": _money_text(applied),
                "surcharge": _money_text(surcharge),
                "total_charged": _money_text(charged),
                "customer_credit": _money_text(credit) if credit > 0 else "",
                "when": when,
                "method_line": method_line,
                "balance_left": left,
                "stripe_ref": ref,
            }
        )
    built.reverse()
    return built


def _separate_open(row: dict) -> bool:
    """True while this service or extra invoice can still take a pay link."""
    if str(row.get("status") or "").casefold() != "open":
        return False
    bal = money(invoice_book.remaining_balance(row))
    return bal is None or bal > 0


def other_work(
    rows: list,
    *,
    job_key: str,
    work: str,
    year: object,
) -> list[dict]:
    """Service and extra invoices on this job. Empty when there are none.

 Open invoices come first. Paid invoices follow. Nothing here is added
 to the contract total, paid to date, or leftover.
 """
    key = screen_key(job_key, work, year)
    found: list[dict] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if not _same_contract(row, key):
            continue
        if str(row.get("status") or "").casefold() == "void":
            continue
        if not is_separate(row):
            continue
        found.append(row)
    if not found:
        return []
    open_rows = [row for row in found if _separate_open(row)]
    open_rows.sort(key=invoice_oldest, reverse=True)
    paid_rows = [row for row in found if row not in open_rows]
    paid_rows.sort(key=_paid_moment, reverse=True)
    view: list[dict] = []
    for row in open_rows + paid_rows:
        kind = invoice_type(row)
        bal = money(invoice_book.remaining_balance(row))
        view.append(
            {
                "number": _shown_number(row),
                "type": kind,
                "label": "Extra" if kind == "extra" else "Service",
                "total": _money_text(invoice_book.invoice_amount(row)),
                "paid": _money_text(invoice_book.amount_paid(row)),
                "balance": "" if bal is None else _money_text(bal),
                "open": row in open_rows,
                "link_paid": link_payment_recorded(row),
                "payments": _payment_lines(row),
            }
        )
    return view


_CONTRACT_LABELS = {
    "deposit": "Deposit",
    "progress": "Progress",
    "final": "Final",
    "change": "Change",
}


def _day(value) -> date | None:
    text = str(value or "").strip()[:10]
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def invoice_due_day(rows, invoice: dict) -> date | None:
    """When this invoice is due.

 A progress or final invoice is due on the day it was sent. A change
 order rides with the oldest open progress or final. When a final exists
 and nothing is still open to ride with, the change order is due on the
 day it was sent. When no final exists yet, the change order is not due
 on its own date.
 """
    if not isinstance(invoice, dict):
        return None
    own = _day(invoice.get("date"))
    if invoice_type(invoice) != "change":
        return own
    if str(invoice.get("status") or "").casefold() != "open" or not _open_balance(invoice):
        return own
    key = contract_key(invoice)
    rides = [
        row
        for row in rows or []
        if isinstance(row, dict)
        and invoice_type(row) in {"progress", "final"}
        and _same_contract(row, key)
        and _open_balance(row)
    ]
    if rides:
        return _day(sorted(rides, key=invoice_oldest)[0].get("date"))
    finals = [
        row
        for row in rows or []
        if isinstance(row, dict)
        and invoice_type(row) == "final"
        and _same_contract(row, key)
        and str(row.get("status") or "").casefold() != "void"
    ]
    if finals:
        return own
    figures = contract_money(
        rows,
        job_key=str(invoice.get("job_key") or ""),
        work=str(invoice.get("work") or ""),
        year=invoice_book._row_year(invoice),
        root=_due_root(invoice),
    )
    if figures.contract is None or figures.contract > figures.billed:
        return None
    return own


def _due_root(invoice: dict):
    """Books root already selected for this process. None when it is not set."""
    try:
        from job_books import books_root

        return books_root(require=False)
    except Exception:
        return None


def extra_paid_label(amount) -> str:
    """``Extra paid $N credit owed``. Blank when nothing is stored."""
    extra = money(amount) or Decimal("0.00")
    if extra <= 0:
        return ""
    if extra == extra.to_integral_value():
        shown = f"{extra:,.0f}"
    else:
        shown = f"{extra:,.2f}"
    return f"Extra paid ${shown}, credit owed"


def spoken_due(day: date, *, today: date | None = None) -> str:
    """``Due Nov 5`` this year, or ``Due Nov 5, 2025`` in another year."""
    clock = today or date.today()
    month = _DUE_MONTHS[day.month - 1]
    if day.year == clock.year:
        return f"Due {month} {day.day}"
    return f"Due {month} {day.day}, {day.year}"


def due_label(rows, invoice: dict, *, today: date | None = None) -> str:
    """Due line for an open invoice. Blank when the invoice is not open."""
    if not isinstance(invoice, dict) or not _open_balance(invoice):
        return ""
    if invoice_type(invoice) == "change" and invoice_due_day(rows, invoice) is None:
        return "Due with the final"
    day = invoice_due_day(rows, invoice)
    if day is None:
        return ""
    return spoken_due(day, today=today)


def change_due_label(rows, invoice: dict, *, today: date | None = None) -> str:
    """Due line for an open change invoice. Blank for every other invoice."""
    if not isinstance(invoice, dict) or invoice_type(invoice) != "change":
        return ""
    return due_label(rows, invoice, today=today)


def contract_invoices(
    rows: list,
    *,
    job_key: str,
    work: str,
    year: object,
    today: date | None = None,
) -> list[dict]:
    """Deposit, progress, final, and change invoices on this contract.

 Open invoices come first. Paid invoices follow, newest first.
 Nothing here is added to the contract total, paid to date, or leftover.
 Service and extra invoices stay in other_work.
 """
    key = screen_key(job_key, work, year)
    found: list[dict] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if not _same_contract(row, key):
            continue
        if str(row.get("status") or "").casefold() == "void":
            continue
        if not is_contract(row):
            continue
        found.append(row)
    if not found:
        return []
    open_rows = pool_220([row for row in found if _separate_open(row)])
    paid_rows = [row for row in found if row not in open_rows]
    paid_rows.sort(key=_paid_moment, reverse=True)
    view: list[dict] = []
    for row in open_rows + paid_rows:
        kind = invoice_type(row)
        bal = money(invoice_book.remaining_balance(row))
        due = due_label(rows, row, today=today) if row in open_rows else ""
        view.append(
            {
                "number": _shown_number(row),
                "type": kind,
                "label": _CONTRACT_LABELS.get(kind, kind.title() if kind else "Invoice"),
                "total": _money_text(invoice_book.invoice_amount(row)),
                "paid": _money_text(invoice_book.amount_paid(row)),
                "balance": "" if bal is None else _money_text(bal),
                "open": row in open_rows,
                "due_label": due,
                "link_paid": link_payment_recorded(row),
                "payments": _payment_lines(row),
                "bank_status": str(row.get("bank_status") or ""),
                "card_url": str(row.get("pay_link_card") or ""),
                "ach_url": str(row.get("pay_link_ach") or ""),
                "link_expires": str(row.get("pay_link_card_expires") or ""),
            }
        )
    return view


def payment_received_lines(payment: dict, *, stripe: bool) -> list[str]:
    """The locked Payment received lines. The Stripe ref is desk-only."""
    lines = [
        "Payment received",
        f"Applied ${_money_text(payment.get('applied'))}",
        f"Surcharge ${_money_text(payment.get('surcharge'))}",
        f"Total charged ${_money_text(payment.get('total_charged'))}",
    ]
    held = str(payment.get("customer_credit") or "").strip()
    if held:
        lines.append(f"Customer credit ${_money_text(held)}")
    when = str(payment.get("when") or "").strip()
    if when:
        lines.append(when)
    method_line = str(payment.get("method_line") or "").strip()
    if method_line:
        lines.append(method_line)
    left = str(payment.get("balance_left") or "").strip()
    if left:
        lines.append(f"Balance left ${_money_text(left)}")
    if stripe:
        ref = str(payment.get("stripe_ref") or "").strip()
        if ref:
            lines.append(f"Stripe ref {ref}")
    return lines
