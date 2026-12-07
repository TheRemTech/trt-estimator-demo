"""Read-only job cost roll-up.

Reads receipt JSON and a temp copy of the system book. Does not write
GnuCash. Does not create files. Does not open RECEIPTS_SUMMARY_NAME.

Job costs are expense splits whose memo or account names this job's
house key. A line that names only the last name is not that key. When
that last name fits more than one house, the line is left off both and
the card says no costs are logged yet. The book is the same current-year
file Schedule C reads. A posted receipt counts as already in the book
only when the amount matches and the date is within 3 days. Otherwise
that receipt stays in the total and is listed for review. Purchase
orders stay on known cost. When nothing is logged, profit is not the
contract. Typed day-rate materials and close.txt are not part of the
total. Labor is not included.
"""

from __future__ import annotations

import copy
import re
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Optional

from finance_start import finance_visible

import change_order_book
import invoice_book
import job_ops
import purchase_order
from pricing_engine import DAY_RATE_FALLBACK, day_rate

# Future hook. Books may write this file in the job folder. Do not create it.
RECEIPTS_SUMMARY_NAME = "receipts-summary.json"
RECEIPTS_LINE = "receipts not linked"
NO_WORK_DAYS = "no work days"
NO_COSTS_LINE = "Profit: no costs logged yet"
COST_FLAG = (
    "A book line names the last name only. "
    "It was left off this job so two houses cannot share it."
)
_MATCH_DAYS = 3
SPENT_RULE_BOOK = (
    "Profit is the contract minus job costs in the system book. "
    "A receipt already in the book is not added again. "
    "Purchase orders stay on Known cost. "
    "Typed materials and labor are not in this total."
)
SPENT_RULE_RECEIPTS = (
    "Profit is the contract minus receipt lines for this job. "
    "Purchase orders stay on Known cost and are not added again. "
    "Typed materials and labor are not in this total."
)
SPENT_RULE_PO = (
    "Profit is the contract minus known cost until a receipt is tagged to this job. "
    "Typed materials and labor are not in this total."
)
_SKIP_TYPES = frozenset({
    "INCOME",
    "ASSET",
    "BANK",
    "CASH",
    "CHECKING",
    "LIABILITY",
    "EQUITY",
    "CREDIT",
    "STOCK",
    "MUTUAL",
    "RECEIVABLE",
    "PAYABLE",
    "ROOT",
})
_TAG_SKIP = frozenset({
    "basement",
    "kitchen",
    "bathroom",
    "paint",
    "estimate",
    "test",
    "job",
})
_CO_IN_CONTRACT = frozenset({"approved", "invoiced"})


def receipts_summary_path(work_dir: Path) -> Path:
    """Path Books may fill in later. Not created and not read."""
    return Path(work_dir) / RECEIPTS_SUMMARY_NAME


def target_day_rate(rate_card: dict | None = None) -> tuple[float, str]:
    """Card target when the key is set, otherwise the engine fallback."""
    rules = {}
    if isinstance(rate_card, dict) and isinstance(rate_card.get("pricing_rules"), dict):
        rules = rate_card["pricing_rules"]
    raw = rules.get("target_net_profit_per_day") if rules else None
    if raw not in (None, ""):
        return float(day_rate(rate_card or {})), "rate card pricing_rules.target_net_profit_per_day"
    return float(DAY_RATE_FALLBACK), "pricing_engine.DAY_RATE_FALLBACK"


def _books_root(root: Optional[Path]) -> Optional[Path]:
    """Passed folder, otherwise the same books setting as the rest of the app.

 ``TRT_BOOKS_ROOT`` wins. ``books_config.json`` is next. A missing folder
 stays missing.
 """
    if root is not None:
        return Path(root)
    import job_books

    path, _source = job_books.resolved_books_root()
    if path is not None and path.is_dir():
        return path
    return None


def _job_year(work_dir: Optional[Path]) -> int:
    if work_dir is not None:
        for parent in (Path(work_dir), *Path(work_dir).parents):
            if re.fullmatch(r"20\d{2}", parent.name):
                return int(parent.name)
    return date.today().year


def _last_name(job_key: str) -> str:
    """The word before the underscore. Too short or too generic to be a house."""
    key = " ".join(str(job_key or "").split())
    head, sep, _rest = key.partition("_")
    if not sep or len(head) < 3 or head.casefold() in _TAG_SKIP:
        return ""
    return head


def _has_tag(text: str, tag: str) -> bool:
    """Whole house key. An underscore stays inside the key, so Doe does not match Sample_100-Example-St."""
    if not text or not tag:
        return False
    pattern = rf"(?<![A-Za-z0-9_]){re.escape(tag)}(?![A-Za-z0-9_])"
    return re.search(pattern, text, re.IGNORECASE) is not None


def _split_is_cost(row: dict) -> bool:
    kind = str(row.get("account_type") or "").strip().upper()
    if kind in _SKIP_TYPES:
        return False
    account = str(row.get("account") or "")
    if kind == "EXPENSE":
        return True
    return "job materials" in account.casefold()


def _split_match(row: dict, job_key: str) -> str:
    """``match`` only for this house key. ``bare`` when the line names the last name alone."""
    if not _split_is_cost(row):
        return ""
    account = str(row.get("account") or "")
    memo = str(row.get("memo") or "")
    key = " ".join(str(job_key or "").split())
    if key and (_has_tag(account, key) or _has_tag(memo, key)):
        return "match"
    last = _last_name(key)
    if last and _bare_name(f"{account} {memo}", last):
        return "bare"
    return ""


def _bare_name(text: str, name: str) -> bool:
    """Last name as its own word. ``Sample_100-Example-St`` is a house slug, not a bare name."""
    if not text or not name:
        return False
    pattern = rf"(?<![A-Za-z0-9]){re.escape(name)}(?![A-Za-z0-9_])"
    return re.search(pattern, text, re.IGNORECASE) is not None


def _ledger_rows(root: Optional[Path], filename: str, loader) -> list[dict]:
    """Call an existing ledger loader only when its file is already there.

 The loaders' path helpers create ``_SYSTEM`` on a miss. Skipping a missing
 file keeps this roll-up from writing a directory.
 """
    base = _books_root(root)
    if base is None:
        return []
    path = base / "_SYSTEM" / filename
    if not path.is_file():
        return []
    try:
        rows = loader(root=base)
    except Exception:
        return []
    return list(rows or [])


def _same_job(row: dict, job_key: str, work: str) -> bool:
    if str(row.get("job_key") or "").strip() != job_key:
        return False
    row_work = str(row.get("work") or "").strip()
    if work and row_work and row_work != work:
        return False
    return True


def _money(value: object) -> Optional[float]:
    from money import money

    got = money(value)
    if got is None:
        return None
    return float(got)


def _minus(left: object, right: object) -> Optional[float]:
    from money import money

    got = money(left)
    sub = money(right)
    if got is None or sub is None:
        return None
    out = money(got - sub)
    if out is None:
        return None
    return float(out)


def _job_receipt_lines(root: Optional[Path], job_key: str, work: str) -> list[dict]:
    """Materials lines for this job. Missing books stay an empty list."""
    base = _books_root(root)
    if base is None:
        return []
    try:
        import receipt_capture
    except ImportError:
        return []
    try:
        return receipt_capture.job_material_lines(base, job_key, work)
    except OSError:
        return []


def _shared_last_name(root: Optional[Path], job_key: str) -> bool:
    """True when two job folders start with this last name. Read only."""
    last = _last_name(job_key)
    base = _books_root(root)
    if not last or base is None or not base.is_dir():
        return False
    prefix = last.casefold() + "_"
    found: set[str] = set()
    try:
        years = list(base.iterdir())
    except OSError:
        return False
    for year in years:
        jobs = year / "jobs"
        if not jobs.is_dir():
            continue
        try:
            houses = list(jobs.iterdir())
        except OSError:
            continue
        for house in houses:
            if house.is_dir() and house.name.casefold().startswith(prefix):
                found.add(house.name.casefold())
                if len(found) >= 2:
                    return True
    return False


def _job_book_lines(root: Optional[Path], job_key: str, year: int) -> tuple[list[dict], bool]:
    """Expense splits for this job from a temp copy of the system book.

 Uses the Schedule C picker. The live file is not opened under its own
 name. A backup is not a stand-in for a current-year book that is already
 there. Nothing is written.
 """
    base = _books_root(root)
    if base is None or not str(job_key or "").strip():
        return [], False
    try:
        import schedule_c
    except ImportError:
        return [], False
    try:
        splits, _note = schedule_c._book_splits(base, year)
    except Exception:
        return [], False
    if not splits:
        return [], False
    found: list[dict] = []
    saw_bare = False
    for row in splits:
        if not isinstance(row, dict):
            continue
        kind = _split_match(row, job_key)
        if kind == "bare":
            saw_bare = True
            continue
        if kind != "match":
            continue
        from money import money

        amount = money(row.get("amount"))
        if amount is None or amount == 0:
            continue
        if not finance_visible(row.get("date")):
            continue
        found.append({
            "amount": amount,
            "date": str(row.get("date") or "")[:10],
        })
    return found, saw_bare and _shared_last_name(root, job_key)


def _on_day(value: str) -> Optional[date]:
    text = str(value or "")[:10]
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _within_match_days(left: str, right: str) -> bool:
    first = _on_day(left)
    second = _on_day(right)
    if first is None or second is None:
        return False
    return abs((first - second).days) <= _MATCH_DAYS


def _review_note(amount: Decimal, day: str) -> str:
    shown = f"${amount:,.2f}"
    when = f" on {_on_day(day).isoformat()}" if _on_day(day) else ""
    return (
        f"Review: posted receipt {shown}{when} matches a book amount. "
        "The dates are not within 3 days, so it was kept."
    )


def _already_in_book(book: list[dict], used: set[int], amount: Decimal, day: str, posted: bool) -> bool:
    """True when this receipt is the same book line.

 A draft matches the same amount on the same day. A posted receipt
 matches the same amount within 3 days. Amount alone is not enough.
 """
    for index, row in enumerate(book):
        if index in used or row.get("amount") != amount:
            continue
        book_day = str(row.get("date") or "")
        if posted:
            close = _within_match_days(day, book_day)
        else:
            close = bool(day) and bool(book_day) and day[:10] == book_day[:10]
        if not close:
            continue
        used.add(index)
        return True
    return False


def _same_amount_open(book: list[dict], used: set[int], amount: Decimal) -> bool:
    return any(index not in used and row.get("amount") == amount for index, row in enumerate(book))


def _extra_receipts(lines: list[dict], book: list[dict]) -> tuple[Decimal, int, list[str]]:
    """Receipt lines that are not already on a job split, plus review notes."""
    from money import money

    used: set[int] = set()
    extra = Decimal("0.00")
    count = 0
    review: list[str] = []
    for line in lines:
        amount = line.get("amount")
        if not isinstance(amount, Decimal):
            continue
        day = str(line.get("date") or "")
        posted = bool(line.get("posted"))
        if _already_in_book(book, used, amount, day, posted):
            continue
        if posted and _same_amount_open(book, used, amount):
            review.append(_review_note(amount, day))
        extra += amount
        count += 1
    summed = money(extra)
    if summed is None:
        return Decimal("0.00"), 0, review
    return summed, count, review


def roll_up(
    *,
    job_key: str,
    work: str = "",
    estimate_total: object = None,
    work_dir: Optional[Path] = None,
    root: Optional[Path] = None,
    rate_card: dict | None = None,
    house_dir: Optional[Path] = None,
    co_entries: list | None = None,
) -> dict:
    """Contract, billing, PO cost, and realized day rate. Read-only.

 ``house_dir`` is the parent house. Folder co-N totals come from
 ``co_entries`` (``change_order_links.linked_change_orders``). Open and Won
 count. Lost does not. The old ledger still counts only approved/invoiced.
 """
    _ = house_dir
    key = str(job_key or "").strip()
    work_slug = str(work or "").strip()
    estimate = _money(estimate_total)
    entries = [entry for entry in (co_entries or []) if isinstance(entry, dict)]
    folder_total = 0.0
    co_folders: list[dict] = []
    linked_works: set[str] = set()
    for entry in entries:
        if not entry.get("linked"):
            continue
        co_name = str(entry.get("co") or "").strip()
        if co_name:
            linked_works.add(co_name.casefold())
        co_folders.append(
            {
                "label": entry.get("label") or "",
                "total": entry.get("total"),
                "xlsx": str(entry.get("xlsx") or ""),
                "co": co_name,
                "lost": bool(entry.get("lost")),
                "counted": bool(entry.get("counted")),
            }
        )
        if entry.get("counted"):
            amount = _money(entry.get("total"))
            if amount is not None:
                folder_total += amount
    co_rows = _ledger_rows(
        root,
        "change-order-book.json",
        lambda root: change_order_book.list_rows(root=root, job_key=key),
    )
    co_total = 0.0
    for row in co_rows:
        if not _same_job(row, key, work_slug):
            continue
        status = str(row.get("status") or "").strip().casefold()
        if status not in _CO_IN_CONTRACT:
            continue
        amount = _money(row.get("amount"))
        if amount is not None:
            co_total += amount
    co_total += folder_total
    contract = None if estimate is None else round(estimate + co_total, 2)

    def _on_this_job(row: dict) -> bool:
        if str(row.get("job_key") or "").strip() != key:
            return False
        row_work = str(row.get("work") or "").strip()
        if row_work and row_work.casefold() in linked_works:
            return True
        return _same_job(row, key, work_slug)

    inv_rows = _ledger_rows(
        root,
        "invoice-book.json",
        lambda root: invoice_book.list_rows(root=root),
    )
    billed_contract = 0.0
    billed_other = 0.0
    paid_contract = 0.0
    paid_other = 0.0
    paid_extra = 0.0
    # an overpay the app booked as a customer credit
    # (invoice_book.append_customer_credit) is money owed back, not contract paid.
    customer_credit = 0.0
    for row in inv_rows:
        if not _on_this_job(row):
            continue
        if str(row.get("status") or "").strip().casefold() == "void":
            continue
        amount = invoice_book.invoice_amount(row)
        got = float(invoice_book.amount_paid(row))
        kind = str(row.get("type") or "").strip().casefold()
        stored = _money(row.get("extra_credit")) or 0.0
        paid_mark = stored if str(row.get("extra_credit_kind") or "") == "paid" else 0.0
        if kind not in {"service", "extra"}:
            if amount is not None:
                billed_contract += float(amount)
            owed_back = sum(
                (_money(item.get("amount")) or 0.0)
                for item in (row.get("customer_credits") or [])
                if isinstance(item, dict)
            )
            owed_back = min(owed_back, max(got - paid_mark, 0.0))
            customer_credit += owed_back
            net = got - paid_mark - owed_back
            if net < 0:
                net = 0.0
            paid_contract += net
            if paid_mark > 0:
                paid_extra += paid_mark
        else:
            if amount is not None:
                billed_other += float(amount)
            paid_other += got
    if paid_extra > billed_contract:
        billed_contract = 0.0
    else:
        billed_contract = round(billed_contract - paid_extra, 2)
    paid_contract = round(paid_contract, 2)
    billed_other = round(billed_other, 2)
    paid_other = round(paid_other, 2)
    paid_extra = round(paid_extra, 2)
    customer_credit = round(customer_credit, 2)
    billed = round(billed_contract + billed_other + paid_extra, 2)
    paid = round(paid_contract + paid_other + paid_extra + customer_credit, 2)
    if contract is None:
        left = None
    else:
        left = round(contract - billed_contract, 2)
        if left < 0:
            left = 0.0

    po_rows = _ledger_rows(
        root,
        "po-book.json",
        lambda root: purchase_order.list_recent_pos(root=root, job_key=key, limit=0),
    )
    known = 0.0
    for row in po_rows:
        if not _on_this_job(row):
            continue
        amount = _money(row.get("subtotal"))
        if amount is not None:
            known += amount
    known = round(known, 2)
    receipt_lines = _job_receipt_lines(root, key, work_slug)
    book_lines, name_only = _job_book_lines(root, key, _job_year(work_dir))
    from money import money as _money_dec

    receipt_sum = _money_dec(sum((row["amount"] for row in receipt_lines), Decimal("0.00")))
    receipt_count = len(receipt_lines)
    book_sum = _money_dec(sum((row["amount"] for row in book_lines), Decimal("0.00")))
    extra_sum, extra_count, receipt_review = _extra_receipts(receipt_lines, book_lines)
    if book_lines:
        spent = _money_dec((book_sum or Decimal("0.00")) + extra_sum)
        actual = 0.0 if spent is None else float(f"{spent:.2f}")
        costs_logged = True
        spent_source = "system book"
        spent_rule = SPENT_RULE_BOOK
    elif extra_count and receipt_sum is not None:
        actual = float(f"{extra_sum:.2f}")
        costs_logged = True
        spent_source = "receipts"
        spent_rule = SPENT_RULE_RECEIPTS
    elif known > 0:
        actual = known
        costs_logged = True
        spent_source = "purchase orders"
        spent_rule = SPENT_RULE_PO
    else:
        actual = 0.0
        costs_logged = False
        spent_source = ""
        spent_rule = ""
    if receipt_count and receipt_sum is not None:
        receipt_total = receipt_sum
        receipts_line = f"Receipts ${receipt_sum:,.2f}"
    else:
        receipt_total = None
        receipts_line = RECEIPTS_LINE
    if contract is None or not costs_logged:
        profit = None
    else:
        profit = _minus(contract, actual)

    days: list[str] = []
    if work_dir is not None:
        days = job_ops.load_work_dates(work_dir)
    day_count = len(days)
    realized = None
    realized_label = NO_WORK_DAYS
    if day_count > 0 and contract is not None:
        realized_dec = job_ops.per_day(contract, known, day_count)
        realized = None if realized_dec is None else float(realized_dec)
        realized_label = "" if realized is not None else NO_WORK_DAYS

    target, target_source = target_day_rate(rate_card)
    hook = receipts_summary_path(work_dir) if work_dir is not None else None
    return {
        "job_key": key,
        "work": work_slug,
        "contract": contract,
        "change_orders": round(co_total, 2),
        "co_folders": co_folders,
        "billed": billed,
        "billed_contract": billed_contract,
        "billed_other": billed_other,
        "billed_extra": paid_extra,
        "paid": paid,
        "paid_all": paid,
        "paid_contract": paid_contract,
        "paid_other": paid_other,
        "paid_extra": paid_extra,
        "paid_customer_credit": customer_credit,
        "left_to_bill": left,
        "known_cost": known,
        "receipt_spend": None if receipt_total is None else float(f"{receipt_total:.2f}"),
        "receipt_lines": receipt_count,
        "actual_spent": actual,
        "spent_source": spent_source,
        "costs_logged": costs_logged,
        "cost_flag": COST_FLAG if name_only else "",
        "receipt_review": receipt_review,
        "profit": profit,
        "spent_rule": spent_rule,
        "receipts": receipts_line,
        "receipts_summary_path": None if hook is None else str(hook),
        "work_days": day_count,
        "realized_day_rate": realized,
        "realized_label": realized_label,
        "target": target,
        "target_source": target_source,
    }


_roll_depth = 0
_roll_memo: dict = {}


class roll_up_once:
    def __enter__(self):
        global _roll_depth
        _roll_depth += 1
        return self

    def __exit__(self, *args):
        global _roll_depth
        _roll_depth -= 1
        if _roll_depth <= 0:
            _roll_depth = 0
            _roll_memo.clear()
        return False


def _xlsx_stat_key(path: Path) -> tuple:
    try:
        stat = path.stat()
        return (str(path.resolve()), int(stat.st_mtime_ns), int(stat.st_size))
    except OSError:
        return (str(path), 0, 0)


def roll_up_for_xlsx(
    xlsx_path: Path,
    *,
    root: Optional[Path] = None,
    rate_card: dict | None = None,
) -> dict:
    """Roll up one saved estimate. Reads the sidecar and work-day file only."""
    path = Path(xlsx_path)
    memo_key = (_xlsx_stat_key(path), str(root or ""))
    if _roll_depth and memo_key in _roll_memo:
        return copy.deepcopy(_roll_memo[memo_key])
    card = _roll_up_for_xlsx_fresh(path, root=root, rate_card=rate_card)
    if _roll_depth:
        _roll_memo[memo_key] = copy.deepcopy(card)
    return card


def _roll_up_for_xlsx_fresh(
    path: Path,
    *,
    root: Optional[Path] = None,
    rate_card: dict | None = None,
) -> dict:
    import saved_estimates
    snap = saved_estimates.read_snapshot(path)
    work_dir = job_ops.work_folder_from_xlsx(path)
    total = job_ops.sold_total_from_snapshot(snap)
    from job_books import is_change_order_work

    is_co = str(snap.get("doc_kind") or "") == "change_order" or is_change_order_work(
        str(snap.get("work") or "")
    )
    if is_co:
        co_entries: list = []
    else:
        import change_order_links

        co_entries = change_order_links.linked_change_orders(path)
    return roll_up(
        job_key=str(snap.get("job_key") or ""),
        work=str(snap.get("work") or ""),
        estimate_total=total,
        work_dir=work_dir,
        root=root,
        rate_card=rate_card,
        house_dir=job_ops.house_folder_from_work(work_dir),
        co_entries=co_entries,
    )
