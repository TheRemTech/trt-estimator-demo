"""Facts stay on the hold. The board, the scan, and Today read the behaviors."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pay_rules
import phone_job
import saved_estimates
from job_books import JobBooksError
from money import money


@dataclass(frozen=True)
class DeskHold:
    _leftover: Decimal | None
    _open_invoice: bool
    _won: bool
    _start_on: date | None
    _est_days: int
    _activity_on: date | None

    @property
    def caption(self) -> str:
        if not self._won or self._open_invoice:
            return ""
        if self._leftover is None or self._leftover <= 0:
            return ""
        from today_board import show_money

        return f"{show_money(self._leftover)} left on contract, no invoice yet"

    @property
    def make_invoice(self) -> bool:
        return bool(self.caption)

    @property
    def leave_estimate(self) -> bool:
        if self._open_invoice:
            return True
        return self._won and self._leftover is not None and self._leftover > 0

    @property
    def blocks_not_found(self) -> bool:
        return self._leftover is not None and self._leftover > 0

    def on_day(self, day: date) -> bool:
        # The GO keeps the job from its start date. No start means it stays off.
        if self._won and self._leftover is not None and self._leftover > 0:
            if self._start_on is None:
                return False
            return day >= self._start_on
        if self._activity_on == day:
            return True
        return day in saved_estimates.planned_dates(self._start_on, self._est_days)


@dataclass(frozen=True)
class DeskHolds:
    _by_key: dict
    _by_id: dict

    def for_job(self, job: dict) -> DeskHold:
        found = self._by_id.get(id(job))
        if found is not None:
            return found
        key = _key(job)
        # An empty job key is not a contract. Another row must not reuse it.
        if key[1]:
            found = self._by_key.get(key)
            if found is not None:
                return found
        return _hold(job, leftover=None, open_invoice=False)


def load(jobs: list[dict], *, root: Path | None, rows: list[dict] | None = None) -> DeskHolds:
    book_rows: list[dict] = []
    if root is not None and rows is None:
        import invoice_book

        try:
            loaded = invoice_book.read_book(root=root).get("rows") or []
        except Exception:
            loaded = []
        book_rows = [row for row in loaded if isinstance(row, dict)]
    elif rows is not None:
        book_rows = [row for row in rows if isinstance(row, dict)]
    by_key: dict = {}
    by_id: dict = {}
    for job in jobs or []:
        if not isinstance(job, dict):
            continue
        leftover = None
        open_invoice = False
        if root is not None:
            leftover = _leftover(job, root)
            open_invoice = pay_rules.has_open_invoice(
                book_rows,
                job_key=str(job.get("job_key") or ""),
                work=str(job.get("work") or ""),
                year=str(job.get("year") or ""),
            )
        hold = _hold(job, leftover=leftover, open_invoice=open_invoice)
        by_id[id(job)] = hold
        key = _key(job)
        if key[1]:
            by_key[key] = hold
    return DeskHolds(by_key, by_id)


def _key(job: dict) -> tuple[str, str, str]:
    return (
        str(job.get("year") or "").strip(),
        str(job.get("job_key") or "").strip(),
        pay_rules.work_slug(job.get("work")),
    )


def _hold(job: dict, *, leftover: Decimal | None, open_invoice: bool) -> DeskHold:
    return DeskHold(
        _leftover=leftover,
        _open_invoice=bool(open_invoice),
        _won=saved_estimates.normalize_status(job.get("status")) == "won",
        _start_on=saved_estimates.parse_follow_up_on(job.get("start_on")),
        _est_days=saved_estimates.normalize_est_days(job.get("est_days")),
        _activity_on=_activity_on(job),
    )


def _activity_on(job: dict) -> date | None:
    raw = job.get("last_activity")
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    return saved_estimates.parse_follow_up_on(raw)


def _leftover(job: dict, root: Path) -> Decimal | None:
    try:
        summary = phone_job.schedule_summary(
            str(job.get("job_key") or ""),
            year=str(job.get("year") or ""),
            work=str(job.get("work") or ""),
            root=str(root),
        )
    except (phone_job.PhoneJobError, JobBooksError, OSError, ValueError):
        return None
    if not isinstance(summary, dict):
        return None
    return money(summary.get("unbilled"))
