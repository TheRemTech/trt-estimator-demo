"""Counts for the Today page. Reads copies. Writes nothing.

The live book name TRT-YYYY.gnucash is never opened here. Money totals
come from year_end_tax.summarize, which copies the file, reads the copy,
and deletes the copy.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import customer_store
import env_switch
import followups
import invoice_book
import mileage_log
import saved_estimates
import year_end_tax
from finance_start import finance_visible, finance_year
from money import money

PIPELINE = ("lead", "walkthrough", "quoted", "sent")
STAGE_LABELS = {
    "lead": "Lead",
    "walkthrough": "Walkthrough",
    "quoted": "Quoted",
    "sent": "Sent",
}
COMING = (
    ("Miles to log", "Waiting on suggestions from the schedule."),
)
_FOLLOW_LIMIT = 5
_WEEK_LIMIT = 8
WAITING_TO_POST = "Waiting to post"
_CACHE: dict = {}


def today_enabled() -> bool:
    """The Today page stays off until the shop turns it on.

 Set TRT_TODAY to yes, true, on, or 1 and restart. Anything else,
 including a blank value, leaves the page off.
 """
    return env_switch.on("TRT_TODAY")


def show_money(value: object) -> str:
    """A display string. Blank when the value is not a number."""
    got = money(value)
    if got is None:
        return ""
    if got == got.to_integral_value():
        return f"${got:,.0f}"
    return f"${got:,.2f}"


def book_totals(year: int, path: Path) -> dict:
    """Income, expense, and the book difference from a temp copy.

 The path may be the company book. This function does not open that
 name. summarize copies it to book-copy.gnucash, reads the copy, and
 deletes the copy. A failed copy leaves the dollars blank.
 """
    source = Path(path)
    if not source.is_file():
        return _money_blank("The GnuCash book was not found. Nothing was written.")
    try:
        if source.stat().st_size == 0:
            return _money_blank(year_end_tax._EMPTY_BOOK)
    except OSError:
        return _money_blank(year_end_tax._UNREADABLE_BOOK)
    stamp = _stamp(source)
    key = (str(source.resolve()), stamp, int(year))
    cached = _CACHE.get(key)
    if cached is not None:
        return dict(cached)
    try:
        summary = year_end_tax.summarize(int(year), source)
    except year_end_tax.YearEndTaxError as exc:
        return _money_blank(str(exc))
    if _stamp(source) != stamp:
        return _money_blank("The book changed while it was copied. Nothing was written to it.")
    tie = summary.get("tie_out") if isinstance(summary.get("tie_out"), dict) else {}
    if tie.get("status") != "ok":
        result = _money_blank("The book totals need a look before they go on this page.")
        _CACHE[key] = dict(result)
        return result
    incoming = str(tie.get("book_income") or "")
    outgoing = str(tie.get("book_expense") or "")
    result = {
        "state": "ok",
        "in": incoming,
        "out": outgoing,
        "difference": _difference(incoming, outgoing),
        "note": "From a copy of the books. The live file stays closed.",
        "by_month": list(summary.get("by_month") or []),
        "accounts": [
            {
                "account": str(row.get("account") or ""),
                "amount": str(row.get("amount") or ""),
                "line": str(row.get("line") or ""),
            }
            for row in summary.get("accounts") or []
            if isinstance(row, dict)
        ],
        "by_account_month": [
            {
                "account": str(row.get("account") or ""),
                "account_code": str(row.get("account_code") or ""),
                "month": str(row.get("month") or ""),
                "total": str(row.get("total") or ""),
                "line": str(row.get("line") or ""),
            }
            for row in summary.get("by_account_month") or []
            if isinstance(row, dict) and str(row.get("month") or "") >= "2026-01"
        ],
    }
    _CACHE[key] = dict(result)
    return result


def assemble(
    *,
    year: int,
    today: date,
    jobs: list | None = None,
    customers: list | None = None,
    invoices: list | None = None,
    mileage: dict | None = None,
    book: dict | None = None,
    exclude: list | None = None,
    follow_limit: int | None = None,
    week_limit: int | None = None,
    with_jobs: bool = False,
    settled: list | None = None,
    root: Path | None = None,
) -> dict:
    """One plain dict the page can draw.

 follow_limit and week_limit use the page caps when they are left out.
 Pass a negative number for every row. with_jobs adds a job list that
 has no name, address, phone, or email, and an export_jobs list for
 the analytics export. export_jobs adds the customer name, the invoice-only
 flag, and the payment status. It still has no street, phone, or email.
 Close.txt is read only when the settled mark is on, and only to drop
 a settled job.
 """
    year_n = int(year)
    day = today if isinstance(today, date) and not isinstance(today, datetime) else date.today()
    rows = [row for row in (jobs or []) if isinstance(row, dict)]
    people = [row for row in (customers or []) if isinstance(row, dict)]
    bills = [row for row in (invoices or []) if isinstance(row, dict)]
    blocked = list(exclude or [])
    import settled_mark

    settled_on = settled_mark.enabled()
    settled_rows: list = []
    ar_rows = bills
    if settled_on:
        settled_rows = settled_mark.marks_for_jobs(rows, extra=settled, read_files=True)
        ar_rows = settled_mark.drop_settled_invoices(bills, settled_rows)
    board = {
        "year": year_n,
        "sample_note": "",
        "followups": _followups(rows, people, day, blocked, follow_limit),
        "stages": _stages(rows, year_n),
        "week": _week(rows, day, week_limit, root=root),
        "owed": _owed(ar_rows, day),
        "payment_not_found": _payment_not_found(rows),
        "owed_by_customer": open_invoice_rows(ar_rows, rows, day),
        "money": dict(book) if isinstance(book, dict) else _money_blank(
            f"No books for {year_n} yet."
        ),
        "sent_won": _sent_won(rows, year_n),
        "miles": _miles(mileage if isinstance(mileage, dict) else None),
        "leads": _leads(rows, year_n),
        "coming": [{"title": title, "note": note} for title, note in COMING],
    }
    if settled_on:
        board["waiting_to_post"] = settled_mark.waiting_rows(settled_rows)
    if with_jobs:
        board["jobs"] = [safe_job_row(job) for job in rows]
        board["export_jobs"] = [export_job_row(job) for job in rows]
        # In memory only, for the book-by-job table. The key is never written to a file.
        board["export_job_keys"] = [export_job_key_row(job) for job in rows]
    return board


def load_board(
    year: int,
    today: date | None = None,
    *,
    root: Path | None = None,
    customers: list | None = None,
    invoices: list | None = None,
    mileage_state: dict | None = None,
    book_path: Path | None = None,
    follow_limit: int | None = None,
    week_limit: int | None = None,
    with_jobs: bool = False,
) -> dict:
    """Read the shop files for one year. Does not write them."""
    day = today or date.today()
    year_n = int(year)
    if root is None:
        try:
            from job_books import books_root

            root = books_root(require=False)
        except Exception:
            root = None
    jobs: list = []
    if root is not None:
        try:
            jobs = saved_estimates.list_jobs(root=Path(root), now=_noon(day))
        except Exception:
            jobs = []
    people = list(customers) if customers is not None else _customers()
    bills = list(invoices) if invoices is not None else _invoices(root)
    import lab_training

    training = lab_training.training_board_on()
    if training:
        jobs = lab_training.visible_jobs(jobs)
        people = lab_training.visible_people(people)
        # QS-81: invoices (Owed to TRT) and miles come only from rows the training board keeps.
        bills = lab_training.visible_screen_rows(bills)
        if mileage_state is None:
            mileage_state = dict(mileage_log._load())
        mileage_state = dict(mileage_state)
        mileage_state["trips"] = lab_training.visible_screen_rows(list(mileage_state.get("trips") or []))
    if mileage_state is None:
        summary = mileage_log.year_summary(year_n)
    else:
        summary = mileage_log.year_summary(year_n, state=mileage_state)
    if training:
        import training_privacy

        # QS-81: no company book (totals, bank and payment-app accounts) on the training board.
        book = _money_blank(training_privacy.BOOKS_HIDDEN_NOTE)
    elif book_path is not None:
        book = book_totals(year_n, Path(book_path))
    else:
        book = _book_for_root(root, year_n)
    exclude: list = []
    try:
        exclude = list(followups.load_settings(root=root).get("exclude") or [])
    except Exception:
        exclude = []
    board = assemble(
        year=year_n,
        today=day,
        jobs=jobs,
        customers=people,
        invoices=bills,
        mileage=summary,
        book=book,
        exclude=exclude,
        follow_limit=follow_limit,
        week_limit=week_limit,
        with_jobs=with_jobs,
        settled=_settled_for_board(jobs),
        root=root,
    )
    if training:
        board["sample_note"] = lab_training.TRAINING_NOTE
    return board


def _money_blank(note: str) -> dict:
    return {"state": "blank", "in": "", "out": "", "difference": "", "note": note, "by_month": []}


def _difference(incoming: str, outgoing: str) -> str:
    left = money(incoming)
    right = money(outgoing)
    if left is None or right is None:
        return ""
    got = money(left - right)
    if got is None:
        return ""
    return f"{got:.2f}"


def _stamp(path: Path) -> tuple:
    info = path.stat()
    return (info.st_mtime_ns, info.st_size)


def _noon(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 12, 0, 0)


def _stage(job: dict) -> str:
    return saved_estimates.stage_from_snapshot(
        {"status": job.get("status"), "stage": job.get("stage")}
    )


def _in_year(job: dict, year: int) -> bool:
    text = str(job.get("year") or "").strip()
    if text:
        return text == str(year)
    created = job.get("created_at")
    if isinstance(created, datetime):
        return created.year == year
    if isinstance(created, date):
        return created.year == year
    return False


def _person(job: dict) -> str:
    name = " ".join(str(job.get("customer_name") or "").split())
    if name:
        return name
    return " ".join(str(job.get("last_name") or "").split())


def _job_words(job: dict) -> str:
    text = " ".join(str(job.get("job") or "").split())
    if text:
        return text[:48]
    stage = _stage(job)
    return STAGE_LABELS.get(stage, "Job")


def _training_text(value: str, job: dict) -> str:
    """: a job title that carries the street ("100 Example St kitchen") is masked on the training board."""
    import training_privacy

    return training_privacy.text(value, known=[(job or {}).get("customer_address")])


def _street(value: object) -> str:
    text = str(value or "").split("\n", 1)[0].strip()
    if not text:
        return ""
    from pricing_engine import display_address

    line = display_address(text).split("\n", 1)[0].strip()
    # on the training board Today shows no real street (This week, Follow-ups), the same
    # rule as QS-80 (training_privacy). Off the board the street is unchanged.
    import training_privacy

    return training_privacy.address(line)


def _when(day: date, today: date) -> str:
    if day == today:
        return "today"
    if day == today - timedelta(days=1):
        return "yesterday"
    return f"{day.strftime('%b')} {day.day}"


def _blocked(name: str, exclude: list) -> bool:
    if not name:
        return False
    try:
        return bool(followups.excluded_person(name, exclude))
    except Exception:
        return False


def safe_job_row(job: dict) -> dict:
    """Stage and source for one job. No name, address, phone, or email."""
    return {
        "year": str(job.get("year") or ""),
        "stage": _stage(job),
        "status": saved_estimates.normalize_status(job.get("status")),
        "lead_source": saved_estimates.normalize_lead_source(job.get("lead_source")) or "Not set",
        "job": _job_words(job),
    }


def export_job_row(job: dict) -> dict:
    """One analytics job row. Name and payment status. No street, phone, or email.

 The job key stays off this row. A key can carry a street fragment.
 """
    row = safe_job_row(job)
    row["customer_name"] = _person(job)
    row["invoice_only"] = 1 if job.get("invoice_only") else 0
    row["payment_status"] = " ".join(str(job.get("payment_status") or "").split())
    return row


def export_job_key_row(job: dict) -> dict:
    """Job key beside the same name and job words the jobs table shows.

 Used to match book tags to jobs. The key is not written to the snapshot,
 because a key can carry a street fragment.
 """
    return {
        "job_key": str(job.get("job_key") or "").strip(),
        "customer_name": _person(job),
        "job": _job_words(job),
    }


def _slice_rows(found: list, limit: int | None, default: int) -> tuple[list, int]:
    cap = default if limit is None else int(limit)
    if cap < 0:
        return found, 0
    return found[:cap], max(0, len(found) - cap)


def _followups(jobs: list, customers: list, today: date, exclude: list, limit: int | None = None) -> dict:
    found: list[dict] = []
    seen: set[str] = set()
    for job in jobs:
        if saved_estimates.normalize_status(job.get("status")) in {"lost", "closed"}:
            continue
        due = saved_estimates.parse_follow_up_on(job.get("follow_up_on"))
        if due is None or due > today:
            continue
        name = _person(job)
        if _blocked(name, exclude):
            continue
        key = name.casefold() if name else str(job.get("job_key") or id(job))
        if key in seen:
            continue
        seen.add(key)
        found.append({
            "name": name or "Customer",
            "job": _job_words(job),
            "when": _when(due, today),
            "due_on": due.isoformat(),
            "street": _street(job.get("customer_address")),
            "sort": due.isoformat(),
        })
    for row in customers:
        if not customer_store.follow_up_due(row, today=today):
            continue
        name = " ".join(str(row.get("name") or "").split())
        if not name or _blocked(name, exclude):
            continue
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        due = saved_estimates.parse_follow_up_on(row.get("next_follow_up"))
        if due is None:
            continue
        found.append({
            "name": name,
            "job": " ".join(str(row.get("job_type") or "").split()) or "Follow-up",
            "when": _when(due, today),
            "due_on": due.isoformat(),
            "street": _street(row.get("address")),
            "sort": due.isoformat(),
        })
    found.sort(key=lambda item: (item["sort"], item["name"].casefold()))
    for item in found:
        item.pop("sort", None)
    shown, more = _slice_rows(found, limit, _FOLLOW_LIMIT)
    return {
        "count": len(found),
        "rows": shown,
        "more": more,
    }


def _stage_in_count(job: dict, year: int) -> bool:
    """Stage tiles. Off counts every year. On counts the board year from 2026 on.

 The finance tiles hide anything before that start. This uses the same check.
 """
    if not saved_estimates.board_counts_v2():
        return True
    year_n = int(year)
    if year_n < finance_year() or not finance_visible(f"{year_n:04d}-01-01"):
        return False
    return _in_year(job, year_n)


def _stages(jobs: list, year: int | None = None) -> dict:
    counts = {name: 0 for name in PIPELINE}
    year_n = int(year) if year is not None else 0
    for job in jobs:
        if not _stage_in_count(job, year_n):
            continue
        if saved_estimates.normalize_status(job.get("status")) in {"lost", "closed"}:
            continue
        stage = _stage(job)
        if stage in counts:
            counts[stage] += 1
    return counts


def _week_days(today: date) -> list[date]:
    days: list[date] = []
    day = today
    for _ in range(7):
        if day.weekday() == 6:
            break
        days.append(day)
        if day.weekday() == 5:
            break
        day += timedelta(days=1)
    return days


def week_line(row: dict) -> str:
    """One This-week line. The customer name is on it when we have one.

 A blank job title is stored as Job. That word is left off when the
 name is already there, so the line is not Wed · Job.
 """
    day = " ".join(str((row or {}).get("day") or "").split())
    name = " ".join(str((row or {}).get("name") or "").split())
    job = " ".join(str((row or {}).get("job") or "").split())
    shown = " ".join(str((row or {}).get("status_label") or "").split())
    if job.casefold() == "job":
        job = ""
    return " · ".join(part for part in (day, name, job, shown) if part)


def _week(jobs: list, today: date, limit: int | None = None, *, root: Path | None = None) -> dict:
    import contract_leftover

    holds = contract_leftover.load(jobs, root=root)
    rows: list[dict] = []
    seen: set[tuple] = set()
    for day in _week_days(today):
        for job in jobs:
            status = saved_estimates.normalize_status(job.get("status"))
            if status in {"lost", "closed"}:
                continue
            hold = holds.for_job(job)
            if not hold.on_day(day):
                continue
            name = _person(job)
            key = (day.isoformat(), name.casefold(), _job_words(job).casefold())
            if key in seen:
                continue
            seen.add(key)
            row = {
                "day": day.strftime("%a"),
                "on_date": day.isoformat(),
                "job": _training_text(_job_words(job), job),
                "street": _street(job.get("customer_address")),
                "name": name,
            }
            if saved_estimates.board_counts_v2() and status == "won":
                row["status_label"] = saved_estimates.display_status_label(status)
            if hold.make_invoice:
                row["caption"] = hold.caption
                row["make_invoice"] = True
                xlsx = job.get("xlsx")
                row["xlsx"] = "" if xlsx in (None, "") else str(xlsx)
            rows.append(row)
    shown, more = _slice_rows(rows, limit, _WEEK_LIMIT)
    return {"rows": shown, "more": more}


_INVOICE_BUCKETS = {
    "current": "Current, under 30 days",
    "30": "30 days",
    "60": "60 days",
    "90": "90 days and older",
}


def open_invoice_rows(invoices: list | None, jobs: list | None, today: date) -> list[dict]:
    """Open invoices for the export. Name, amount still owed, invoice date, bucket.

 The ledger has no separate due date. The date is the invoice date, which
 is what the aging bucket is counted from. No phone, email, street, or note.
 """
    by_number: dict[str, str] = {}
    by_key: dict[str, str] = {}
    for job in jobs or []:
        if not isinstance(job, dict):
            continue
        name = _person(job)
        if not name:
            continue
        number = job.get("invoice_number")
        if number not in (None, ""):
            by_number[str(number)] = name
        snap = job.get("snapshot") if isinstance(job.get("snapshot"), dict) else {}
        for extra in snap.get("invoice_numbers") or []:
            if extra not in (None, ""):
                by_number[str(extra)] = name
        key = str(job.get("job_key") or "").strip()
        if key:
            by_key.setdefault(key, name)
    found: list[dict] = []
    for row in invoices or []:
        if not isinstance(row, dict) or not finance_visible(row.get("date")):
            continue
        bucket = invoice_book.aging_bucket(row, as_of=today, rows=invoices)
        label = _INVOICE_BUCKETS.get(bucket)
        if not label:
            continue
        remaining = invoice_book.remaining_balance(row)
        amount = money(remaining)
        if amount is None or amount <= 0:
            continue
        name = " ".join(str(row.get("customer_name") or row.get("customer") or "").split())
        if not name:
            name = by_number.get(str(row.get("number") or ""), "")
        if not name:
            name = by_key.get(str(row.get("job_key") or "").strip(), "")
        found.append({
            "customer_name": name,
            "amount": f"{amount:.2f}",
            "invoice_date": str(row.get("date") or "").strip()[:10],
            "bucket": label,
        })
    found.sort(key=lambda item: (item["invoice_date"], item["customer_name"].casefold(), item["amount"]))
    return found


def waiting_line(row: dict) -> str:
    """One Waiting to post line. Name and job."""
    name = " ".join(str((row or {}).get("name") or "").split()) or "Job"
    job = " ".join(str((row or {}).get("job") or "").split())
    return " · ".join(part for part in (name, job) if part)


def _payment_not_found(jobs: list) -> list[dict]:
    """Invoice-only jobs with no matching book payment.

 They are not part of the owed total. The owner checks this list.
 The flag off leaves the list empty. A settled close.txt drops the
 job only when the settled mark is on.
 """
    import invoice_only_jobs

    if not invoice_only_jobs.enabled():
        return []
    found: list[dict] = []
    for job in jobs:
        if not isinstance(job, dict) or not job.get("invoice_only"):
            continue
        if job.get("payment_status") != invoice_only_jobs.NOT_FOUND:
            continue
        if job.get("amount_not_read"):
            continue
        when = job.get("invoice_date") or job.get("last_activity")
        if not finance_visible(when):
            continue
        if _settled_hides_job(job):
            continue
        amount = money(job.get("total"))
        name = " ".join(str(job.get("customer_name") or job.get("job_key") or "").split())
        found.append({
            "customer_name": name,
            "amount": f"{amount:.2f}" if amount is not None else "",
            "invoice_date": str(job.get("invoice_date") or "")[:10],
            "payment_status": invoice_only_jobs.NOT_FOUND,
            "date_from_mtime": bool(job.get("date_from_mtime")),
            "job_key": str(job.get("job_key") or ""),
        })
    found.sort(key=lambda item: (item["invoice_date"], item["customer_name"].casefold()))
    return found


def _settled_hides_job(job: dict) -> bool:
    """True when this job's close.txt is settled. False while that flag is off."""
    import settled_mark

    if not settled_mark.enabled():
        return False
    if settled_mark.settled_reason(job):
        return True
    xlsx = job.get("xlsx")
    if not xlsx:
        return False
    try:
        import job_ops

        close = job_ops.work_folder_from_xlsx(Path(xlsx)) / "close.txt"
    except Exception:
        return False
    return bool(settled_mark.read_mark(close)["reason"])


def _settled_for_board(jobs: list) -> list | None:
    """close.txt marks for this board. Nothing is read when the flag is off."""
    import settled_mark

    if not settled_mark.enabled():
        return None
    return settled_mark.marks_for_jobs(jobs, read_files=True)


def _owed(rows: list, today: date) -> dict:
    summary = invoice_book.open_ar_summary(rows, as_of=today)
    overdue = invoice_book.overdue_rows(rows, as_of=today)
    total = summary.get("open_total") or 0
    return {
        "total": f"{money(total) or Decimal('0.00'):.2f}",
        "open_count": int(summary.get("open_count") or 0),
        "overdue": len(overdue),
        "current": _dollars(summary.get("current")),
        "bucket_30": _dollars(summary.get("30")),
        "bucket_60": _dollars(summary.get("60")),
        "bucket_90": _dollars(summary.get("90")),
    }


def _sent_won(jobs: list, year: int) -> dict:
    sent = won = lost = 0
    missing = 0
    total = Decimal("0.00")
    for job in jobs:
        if not _in_year(job, year):
            continue
        status = saved_estimates.normalize_status(job.get("status"))
        won_status = ("won", "closed") if saved_estimates.board_counts_v2() else ("won",)
        if status in won_status:
            won += 1
        elif status == "lost":
            lost += 1
        elif _stage(job) == "sent":
            sent += 1
            got = money(job.get("total"))
            if got is None:
                missing += 1
            else:
                total += got
    shown = money(total)
    return {
        "sent": sent,
        "won": won,
        "lost": lost,
        "open_total": f"{shown:.2f}" if shown is not None else "0.00",
        "open_missing": missing,
    }


def _miles(summary: dict | None) -> dict:
    summary = summary or {}
    miles = str(summary.get("business_miles") or "0.0")
    label = mileage_log.business_percent_label(summary.get("business_use_pct"))
    if label == "Check the odometer readings":
        note = "Check the odometer readings."
        percent = ""
    elif label:
        note = "Main truck business use."
        percent = label
    else:
        note = "Add odometer readings around January 1 and December 31 to get the business-use percent."
        percent = ""
    months = []
    for row in summary.get("by_month") or []:
        if not isinstance(row, dict):
            continue
        months.append({
            "month": str(row.get("month") or ""),
            "miles": str(row.get("miles") or "0.0"),
            "trips": int(row.get("trips") or 0),
        })
    return {
        "miles": miles,
        "percent": percent,
        "note": note,
        "trip_count": int(summary.get("trip_count") or 0),
        "main_miles": str(summary.get("main_miles") or ""),
        "actual_cost_miles": str(summary.get("actual_cost_miles") or ""),
        "by_month": months,
    }


def _dollars(value: object) -> str:
    got = money(value)
    if got is None:
        return "0.00"
    return f"{got:.2f}"


def _leads(jobs: list, year: int) -> list[dict]:
    counts: dict[str, int] = {}
    for job in jobs:
        if job.get("invoice_only"):
            continue
        if not _in_year(job, year):
            continue
        label = saved_estimates.normalize_lead_source(job.get("lead_source")) or "Not set"
        counts[label] = counts.get(label, 0) + 1
    ordered: list[dict] = []
    seen: set[str] = set()
    for name in saved_estimates.LEAD_SOURCES:
        if counts.get(name):
            ordered.append({"label": name, "count": counts[name]})
            seen.add(name)
    extras = [label for label in counts if label not in seen and label != "Not set"]
    for label in sorted(extras, key=str.casefold):
        ordered.append({"label": label, "count": counts[label]})
    if counts.get("Not set"):
        ordered.append({"label": "Not set", "count": counts["Not set"]})
    return ordered


def _customers() -> list:
    """The Customers list. One file, the one customer_store reads.

 TRT_TODAY_CUSTOMERS is not a second list. When it names a different
 file, Today still reads customer_store.customers_path. Set that
 variable equal to TRT_CUSTOMERS_PATH, or leave it unset.
 """
    try:
        return customer_store.load_customers()
    except Exception:
        return []


def _invoices(root: Path | None) -> list:
    if root is None:
        return []
    path = Path(root) / "_SYSTEM" / "invoice-book.json"
    if not path.is_file():
        return []
    try:
        return invoice_book.list_rows(root=Path(root))
    except Exception:
        return []


def _book_for_root(root: Path | None, year: int) -> dict:
    if root is None:
        return _money_blank(f"No books for {year} yet.")
    path, note = year_end_tax.choose_book(Path(root), year)
    if path is None:
        return _money_blank(note or f"No books for {year} yet.")
    return book_totals(year, path)
