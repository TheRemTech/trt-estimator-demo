""": the email outbox, the sent log, and the sender. Scratch / lab only until Ed's separate GO.

Two email types share one outbox and one sent log, both in the books ``_SYSTEM`` folder (outside git):

- ``followup``: one approved follow-up note to one person (Ed presses "Approve and queue").
- ``campaign``: one personalized copy of an approved campaign (``email_campaign``).

Rules (Ed, Nov 18 and Nov 19, 2026):

- Nothing sends unless its switch is on: ``TRT_FOLLOWUP_SEND`` / ``TRT_CAMPAIGN_SEND``. Both default off.
- ``TRT_EMAIL_TEST_ONLY`` (always on in the lab) rewrites EVERY recipient to the addresses in
 ``TRT_EMAIL_TEST_TO`` (a comma-separated list) and tags the subject ``[TEST]``. No other recipient is ever
 used. With no test address set, nothing sends. Plan limits count each test recipient, so a list cannot push
 a send past the mail plan's hourly cap; leftover emails stay waiting.
- An id is sent at most once. A line is written to the sent log BEFORE the network call; an id with any line in
 the log is never sent again, whatever happened next.
- An uncertain result (timeout, unclear answer, failed log write) is ``Check``: no retry, and the sender stops for
 Ed until he clears it on the page.
- The do-not-follow list and the unsubscribe list are read again right before each send.
- Daily caps per type, a business-hours window, and the mail plan's own limits. All configurable.
- The transport key comes from the environment only. It is never written to a file or a log line.

This module does not decide who gets a note. ``followups`` and ``email_campaign`` do.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable, Optional

import env_switch
import followup_store
import followups
from job_books import JobBooksError, books_root

OUTBOX_FILE = "followup-outbox.jsonl"
SENT_FILE = "followup-sent.jsonl"
UNSUB_FILE = "email-unsubscribes.jsonl"
LOCK_FILE = "email-sender.lock"
SCHEDULE_FILE = "email-schedule.jsonl"     # session 7: reschedules (append-only; the latest line per id wins)

TYPE_FOLLOWUP = "followup"
TYPE_CAMPAIGN = "campaign"
TYPES = (TYPE_FOLLOWUP, TYPE_CAMPAIGN)

# Sent-log statuses. "Sending" is the line written before the network call.
SENDING = "Sending"
SENT = "Sent"
FAILED = "Failed"
CHECK = "Check"
SKIPPED = "Skipped"
CLEARED = "Cleared"          # Ed looked at a Check and cleared it
CANCELLED = "Cancelled"      # taken out of the queue without being sent (never sent later either)
FINAL = (SENT, FAILED, CHECK, SKIPPED, CANCELLED)

DEFAULT_FROM = os.environ.get("TRT_MAIL_FROM", "owner@example.com")
DEFAULT_FROM_NAME = "The Remediation Tech"
DEFAULT_FOLLOWUP_CAP = 10
DEFAULT_CAMPAIGN_CAP = 50
# SMTP2GO free-plan limits, verified Nov 19, 2026: 1,000 a month (over it the service REJECTS, no overage),
# 200 a day, 25 an hour until the sender domain is verified (SMTP2GO's own free-plan docs). One shared count for
# follow-ups and campaigns. The app's own daily caps (DEFAULT_CAMPAIGN_CAP, DEFAULT_FOLLOWUP_CAP) sit under these.
DEFAULT_PLAN_DAILY = 200
DEFAULT_PLAN_MONTHLY = 1000
DEFAULT_PLAN_HOURLY = 25
# Part of the month kept for follow-ups, so a campaign cannot use the whole plan.
DEFAULT_FOLLOWUP_RESERVE = 50
DEFAULT_HOURS = "9-17"           # local time, start hour inclusive, end hour exclusive
# (card ): Saturday emails, 9 to 5. Sunday stays closed.
DEFAULT_DAYS = "0-5"             # Monday=0... Saturday=5
TEST_TAG = "[TEST]"

_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")


class EmailOutboxError(Exception):
    """The outbox or the sent log could not be used. Nothing was sent."""


# --- switches and settings -------------------------------------------------------------------------------------------

def followup_send_on() -> bool:
    return env_switch.on("TRT_FOLLOWUP_SEND")


def campaign_send_on() -> bool:
    return env_switch.on("TRT_CAMPAIGN_SEND")


def type_send_on(kind: str) -> bool:
    return followup_send_on() if kind == TYPE_FOLLOWUP else campaign_send_on() if kind == TYPE_CAMPAIGN else False


def in_lab() -> bool:
    return env_switch.on("ESTIMATOR_LAB")


def test_only() -> bool:
    """Every recipient is rewritten to Ed's test address. Always true in the lab."""
    return in_lab() or env_switch.on("TRT_EMAIL_TEST_ONLY")


def test_addresses() -> list[str]:
    """Clean, unique addresses from ``TRT_EMAIL_TEST_TO``, a comma-separated list. Order is kept."""
    out: list[str] = []
    seen: set[str] = set()
    for part in str(os.environ.get("TRT_EMAIL_TEST_TO", "") or "").split(","):
        addr = clean_email(part)
        if addr and addr not in seen:
            seen.add(addr)
            out.append(addr)
    return out


def test_address() -> str:
    """The first test address, or blank if none are set. Prefer ``test_addresses`` for the full list."""
    addrs = test_addresses()
    return addrs[0] if addrs else ""


def from_address() -> str:
    return clean_email(os.environ.get("TRT_EMAIL_FROM", "")) or DEFAULT_FROM


def from_name() -> str:
    return " ".join(os.environ.get("TRT_EMAIL_FROM_NAME", "").split()) or DEFAULT_FROM_NAME


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        value = int(raw)
    except ValueError:
        return int(default)
    return value if value >= 0 else int(default)


def daily_cap(kind: str) -> int:
    if kind == TYPE_FOLLOWUP:
        return _env_int("TRT_FOLLOWUP_DAILY_CAP", DEFAULT_FOLLOWUP_CAP)
    return _env_int("TRT_CAMPAIGN_DAILY_CAP", DEFAULT_CAMPAIGN_CAP)


def max_per_run(explicit: int | None = None) -> int | None:
    """How many emails one pass may send. ``--max N`` wins; else ``TRT_EMAIL_MAX_PER_RUN``.

 None means no extra cap (the daily, hourly and plan limits still apply). 0 or a blank
 env value is also no extra cap, so default behavior stays unchanged.
 """
    if explicit is not None:
        return explicit if explicit > 0 else None
    raw = os.environ.get("TRT_EMAIL_MAX_PER_RUN", "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if value > 0 else None


def plan_limits() -> dict:
    """The mail plan's own limits (all types together). 0 means no limit of that kind."""
    return {
        "daily": _env_int("TRT_SMTP2GO_DAILY_LIMIT", DEFAULT_PLAN_DAILY),
        "monthly": _env_int("TRT_SMTP2GO_MONTHLY_LIMIT", DEFAULT_PLAN_MONTHLY),
        "hourly": _env_int("TRT_SMTP2GO_HOURLY_LIMIT", DEFAULT_PLAN_HOURLY),
    }


def followup_reserve() -> int:
    return _env_int("TRT_FOLLOWUP_MONTHLY_RESERVE", DEFAULT_FOLLOWUP_RESERVE)


def _span(raw: str, fallback: str, top: int) -> tuple[int, int]:
    match = re.fullmatch(r"\s*(\d{1,2})\s*-\s*(\d{1,2})\s*", raw or "")
    if not match:
        match = re.fullmatch(r"\s*(\d{1,2})\s*-\s*(\d{1,2})\s*", fallback)
    low, high = int(match.group(1)), int(match.group(2))
    if low > high or high > top:
        match = re.fullmatch(r"(\d{1,2})-(\d{1,2})", fallback)
        low, high = int(match.group(1)), int(match.group(2))
    return low, high


def send_window() -> dict:
    """Business hours. ``TRT_EMAIL_HOURS`` like ``9-17`` (local), ``TRT_EMAIL_DAYS`` like ``0-5`` (Mon-Sat, the default)."""
    start, end = _span(os.environ.get("TRT_EMAIL_HOURS", ""), DEFAULT_HOURS, 24)
    first, last = _span(os.environ.get("TRT_EMAIL_DAYS", ""), DEFAULT_DAYS, 6)
    return {"start_hour": start, "end_hour": end, "first_day": first, "last_day": last}


SEND_TZ = "America/New_York"
_DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def _eastern(now: datetime) -> datetime:
    """``now`` as Eastern wall time. A naive time is already the shop's local (Eastern) time, as the sender uses."""
    if now.tzinfo is None:
        return now
    from zoneinfo import ZoneInfo

    return now.astimezone(ZoneInfo(SEND_TZ)).replace(tzinfo=None)


def in_send_window(now: datetime) -> bool:
    now = _eastern(now)
    win = send_window()
    return win["first_day"] <= now.weekday() <= win["last_day"] and win["start_hour"] <= now.hour < win["end_hour"]


def _hour_words(hour: int) -> str:
    if hour in (0, 24):
        return "12 AM"
    if hour == 12:
        return "12 PM"
    return f"{hour % 12} {'AM' if hour < 12 else 'PM'}"


def window_words() -> str:
    """The send window in words, from the same settings the guard uses: "Mon-Sat 9 AM-5 PM ET"."""
    win = send_window()
    days = _DAY_NAMES[win["first_day"]] if win["first_day"] == win["last_day"] else \
        f"{_DAY_NAMES[win['first_day']]}-{_DAY_NAMES[win['last_day']]}"
    return f"{days} {_hour_words(win['start_hour'])}-{_hour_words(win['end_hour'])} ET"


def next_window_open(now: datetime) -> datetime:
    """When the send window next opens, as Eastern wall time (America/New_York). ``now`` itself when it is open."""
    now = _eastern(now)
    if in_send_window(now):
        return now
    win = send_window()
    for ahead in range(0, 8):
        day = (now + timedelta(days=ahead)).replace(hour=win["start_hour"], minute=0, second=0, microsecond=0)
        if win["first_day"] <= day.weekday() <= win["last_day"] and day > now:
            return day
    return now          # no day is allowed at all; the guard never opens


def next_window_words(now: datetime) -> str:
    """ "Fri Nov 20, 9:00 AM ET" for the next opening."""
    when = next_window_open(now)
    hour = when.hour % 12 or 12
    return f"{_DAY_NAMES[when.weekday()]} {when.strftime('%b')} {when.day}, {hour}:{when.minute:02d} " \
           f"{'AM' if when.hour < 12 else 'PM'} ET"


def et_words(when: datetime) -> str:
    """ "Mon Nov 23, 9:00 AM ET" for an Eastern wall time."""
    when = _eastern(when)
    hour = when.hour % 12 or 12
    return f"{_DAY_NAMES[when.weekday()]} {when.strftime('%b')} {when.day}, {hour}:{when.minute:02d} " \
           f"{'AM' if when.hour < 12 else 'PM'} ET"


# --- scheduling ( session 7) ------------------------------------------------------------------------------------

# A scheduled email is an ordinary queued outbox row with a ``send_at`` (Eastern wall time, always inside the send
# window). It is queued only through the same approval path as any other email, so every queue guard has already
# run. The existing sender (run_once, run by hand or by the repo-copy timer, which is not installed) skips it until
# ``send_at``; every send-time guard still runs then. There is no other scheduler and nothing runs in the background.

SCHEDULED = "Scheduled"


def schedule_time(picked: datetime, now: Optional[datetime] = None) -> dict:
    """Ed's picked date and time, as it will be used: {"send_at", "picked", "snapped", "note"}.

 Times are America/New_York wall time (a naive time is already Eastern). A pick inside the send window is kept as
 picked. A pick outside it (before the opening hour, at or after the closing hour, on a weekend) moves to the
 next opening, and ``note`` says both times. A time that is not in the future is refused.
 """
    if not isinstance(picked, datetime):
        raise EmailOutboxError("Pick a date and a time.")
    pick = _eastern(picked).replace(second=0, microsecond=0)
    current = _eastern(now or datetime.now())
    if pick <= current:
        raise EmailOutboxError(f"Pick a time after now ({et_words(current)}).")
    if in_send_window(pick):
        return {"send_at": pick, "picked": pick, "snapped": False,
                "note": f"Scheduled for {et_words(pick)}."}
    when = next_window_open(pick)
    if not in_send_window(when):
        raise EmailOutboxError("The send window has no open day, so nothing can be scheduled.")
    return {"send_at": when, "picked": pick, "snapped": True,
            "note": f"You picked {et_words(pick)}. Emails only go out {window_words()}, so it is scheduled for "
                    f"{et_words(when)}."}


def _schedule_log(root: Optional[Path]) -> dict:
    """The latest reschedule line per id."""
    out: dict = {}
    for row in _read_jsonl(system_path(SCHEDULE_FILE, root)):
        key = str(row.get("id") or "")
        if key:
            out[key] = row
    return out


def _parse_time(value: object) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(value or "")) if value else None
    except ValueError:
        return None


def send_at(row: dict, *, root: Optional[Path] = None, log: Optional[dict] = None) -> Optional[datetime]:
    """When a waiting row may go out: its latest reschedule, else its own ``send_at``; None = as soon as allowed."""
    key = str(row.get("id") or "")
    moved = (log if log is not None else _schedule_log(root)).get(key)
    return _parse_time((moved or {}).get("send_at") or row.get("send_at"))


def is_due(row: dict, now: datetime, *, root: Optional[Path] = None, log: Optional[dict] = None) -> bool:
    when = send_at(row, root=root, log=log)
    return when is None or _eastern(now) >= when


def scheduled(*, now: Optional[datetime] = None, root: Optional[Path] = None) -> list[dict]:
    """Waiting rows that have a send time, soonest first: {"id", "type", "customer_name", "subject", "send_at",
 "words", "note", "rescheduled", "due"}. No addresses."""
    log = _schedule_log(root)
    current = _eastern(now or datetime.now())
    out = []
    for row in pending(root=root):
        when = send_at(row, log=log)
        if when is None:
            continue
        moved = log.get(str(row.get("id") or ""))
        out.append({"id": str(row.get("id") or ""), "type": str(row.get("type") or ""),
                    "customer_name": str(row.get("customer_name") or ""), "subject": str(row.get("subject") or ""),
                    "send_at": when, "words": et_words(when),
                    "note": str((moved or row).get("schedule_note") or ""), "rescheduled": bool(moved),
                    "due": current >= when})
    out.sort(key=lambda r: r["send_at"])
    return out


def reschedule(item_id: str, picked: datetime, *, now: Optional[datetime] = None,
               root: Optional[Path] = None) -> dict:
    """Move one waiting email to a new time (the same window rule as scheduling). The outbox row is not edited: a
 line goes in the schedule log, and the history says it was rescheduled. Returns schedule_time's dict."""
    key = str(item_id or "").strip()
    row = next((r for r in pending(root=root) if str(r.get("id") or "") == key), None)
    if row is None:
        raise EmailOutboxError("That email is not waiting in the queue.")
    plan = schedule_time(picked, now)
    if str(row.get("type") or "") == TYPE_CAMPAIGN and not row.get("test_send"):
        day = plan["send_at"].date()
        if same_day_duplicate(clean_email(row.get("to")), str(row.get("campaign_id") or ""), day, root=root,
                              skip_id=key) is not None:
            raise EmailOutboxError("This person already has this campaign that day. Pick another day.")
    before = send_at(row, root=root)
    followup_store.append_jsonl(_need_path(SCHEDULE_FILE, root), {
        "id": key, "send_at": plan["send_at"].isoformat(timespec="minutes"),
        "picked": plan["picked"].isoformat(timespec="minutes"), "at": _stamp(now),
        "from": before.isoformat(timespec="minutes") if before else "",
        "schedule_note": plan["note"]})
    return plan


# --- session 8: guards on scheduled rows -----------------------------------------------------------------------------

def _family(campaign_id: object) -> str:
    """The campaign family (email_campaign.campaign_family): every version of one campaign shares it."""
    text = str(campaign_id or "")
    match = re.fullmatch(r"(.+)-[0-9a-f]{8}", text)
    return match.group(1) if match else text


def _send_day(row: dict, *, log: Optional[dict] = None) -> Optional[date]:
    when = send_at(row, log=log) if log is not None else _parse_time(row.get("send_at"))
    if when is not None:
        return when.date()
    queued = _parse_time(row.get("queued_at"))
    return queued.date() if queued else None


def same_day_duplicate(to: str, campaign_id: str, day: Optional[date], *, root: Optional[Path] = None,
                       skip_id: str = "") -> Optional[dict]:
    """A waiting or sent campaign row for the same person and campaign (any version) on the same day, or None.
 Cancelled and skipped rows do not count: they never went."""
    if not to or not campaign_id or day is None:
        return None
    done = status_by_id(root=root)
    log = _schedule_log(root)
    family = _family(campaign_id)
    for row in load_outbox(root=root):
        key = str(row.get("id") or "")
        if key == skip_id or row.get("test_send") or str(row.get("type") or "") != TYPE_CAMPAIGN:
            continue
        if str((done.get(key) or {}).get("status") or "") in (CANCELLED, SKIPPED):
            continue
        if clean_email(row.get("to")) == to and _family(row.get("campaign_id")) == family \
                and _send_day(row, log=log) == day:
            return row
    return None


def send_time_problem(entry: dict, *, root: Optional[Path] = None, invoices: Optional[list] = None) -> str:
    """Why a waiting row (scheduled or not) is no longer right to send, read fresh at send time, or "".

 A merge field still in the copy, and for a row that carries an invoice (invoice_number): the invoice gone from
 the invoice book, paid or at $N open, or a different open balance than the one in the copy. The invoice book
 is only read. The person's unsubscribe and do-not-follow are blocked_reason's."""
    if not entry.get("test_send") and re.search(r"\{\{[^}]*\}\}", f"{entry.get('subject') or ''}\n{entry.get('text') or ''}\n{entry.get('html') or ''}"):
        return "a merge field is not filled in"
    number = str(entry.get("invoice_number") or "").strip()
    if not number:
        return ""
    import invoice_book

    rows = invoices if invoices is not None else followups._invoice_rows(root)
    row = next((r for r in rows or [] if str(r.get("number") or "").strip() == number), None)
    if row is None:
        return f"invoice {number} is no longer in the invoice book, so its fields cannot be filled"
    status = str(row.get("status") or "").strip().casefold()
    left = invoice_book.remaining_balance(row)
    if status in ("paid", "void", "refunded") or (left is not None and float(left) <= 0):
        return f"invoice {number} is paid (open balance $0.00)"
    queued = str(entry.get("open_balance") or "").strip()
    if left is not None and queued and f"{float(left):.2f}" != queued:
        return f"invoice {number}'s open balance changed since it was queued (now ${float(left):,.2f})"
    return ""


def hold_reasons(kind: str = "", *, root: Optional[Path] = None) -> list[str]:
    """What would keep waiting emails from going at their time, besides the hour and the cap: a switch off, an open
 Check (the sender pauses), test-only with no test address. Empty when nothing holds them. Reads only."""
    out = []
    kinds = [kind] if kind else list(TYPES)
    off = [k for k in kinds if not type_send_on(k)]
    if off:
        out.append("sending is switched off" if len(off) == len(kinds) else
                   f"sending is switched off for {' and '.join(off)} emails")
    try:
        if open_checks(root=root):
            out.append("the sender is paused: an email is waiting on Ed's check")
    except EmailOutboxError:
        pass
    if test_only() and not test_addresses():
        out.append("test-only is on and no test address is set")
    damaged = records_problem(root=root)
    if damaged:
        out.append(damaged)
    return out


def daily_plan(*, now: Optional[datetime] = None, root: Optional[Path] = None) -> list[dict]:
    """Scheduled emails per send day against the daily cap: [{"day", "words", "count", "cap", "waits"}] per day and
 kind, soonest first. ``waits`` is how many of that day's emails go on a later business day because of the cap
 (a rough count: it does not add emails already sent that day). Reads only."""
    per: dict = {}
    for row in scheduled(now=now, root=root):
        key = (row["send_at"].date(), row["type"] or TYPE_CAMPAIGN)
        per[key] = per.get(key, 0) + 1
    out = []
    for (day, kind), count in sorted(per.items()):
        cap = daily_cap(kind)
        when = datetime.combine(day, datetime.min.time())
        out.append({"day": day, "kind": kind, "words": f"{_DAY_NAMES[when.weekday()]} {when.strftime('%b')} {day.day}",
                    "count": count, "cap": cap, "waits": max(0, count - cap)})
    return out


def outside_hours_message(now: datetime) -> str:
    """: what Ed reads when a send is refused for the hour."""
    return (f"Not sent: emails go out {window_words()}. Next send window opens {next_window_words(now)}. "
            "It's still queued.")


def clean_email(value: object) -> str:
    """One plain address, lowercased. Anything else is ''."""
    text = str(value or "").strip()
    if not text or any(ch in text for ch in " ,;<>\r\n\t"):
        return ""
    return text.casefold() if _EMAIL_RE.match(text) else ""


# --- files -----------------------------------------------------------------------------------------------------------

def system_path(name: str, root: Optional[Path] = None) -> Optional[Path]:
    try:
        base = root if root is not None else books_root(require=False)
    except JobBooksError:
        base = None
    if base is None:
        return None
    return Path(base) / "_SYSTEM" / name


def _need_path(name: str, root: Optional[Path]) -> Path:
    path = system_path(name, root)
    if path is None:
        raise EmailOutboxError("Books folder is not set, so the email outbox is off.")
    return path


def _read_jsonl(path: Optional[Path]) -> list[dict]:
    if path is None or not path.is_file():
        return []
    rows: list[dict] = []
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise EmailOutboxError(f"Could not read {path.name}.") from exc
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _bad_lines(path: Optional[Path]) -> list[int]:
    """Line numbers (from 1) of lines in a.jsonl file that are not one JSON object. A missing file has none."""
    if path is None or not path.is_file():
        return []
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return [0]                                    # the whole file cannot be read
    bad: list[int] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            bad.append(number)
            continue
        if not isinstance(row, dict):
            bad.append(number)
    return bad


# Pre-live smoke finding 6 (Nov 20, 2026): the records the sender must be able to read in full before it sends.
# A line it cannot read in the sent log could be the "Sent" line of a waiting email (it would go out twice); one in
# the unsubscribe list could be someone who said STOP.
_MUST_READ = ((SENT_FILE, "sent log"), (UNSUB_FILE, "unsubscribe list"))


def records_problem(*, root: Optional[Path] = None) -> str:
    """Why nothing may be sent or queued right now because a record cannot be read in full, or "". Fail safe: with
 one unreadable line the sender sends nothing, queue takes nothing, and the page says sending is paused. The
 file is never rewritten here: someone looks at the line, and nothing is guessed."""
    for name, words in _MUST_READ:
        path = system_path(name, root)
        bad = _bad_lines(path)
        if not bad:
            continue
        if bad == [0]:
            where = "it cannot be opened"
        else:
            more = f" and {len(bad) - 1} more" if len(bad) > 1 else ""
            where = f"line {bad[0]}{more} cannot be read"
        return (f"sending is paused: the {words} ({name}) is damaged ({where}). Nothing is sent or queued until it is "
                "fixed, so no email can go out twice")
    return ""


def load_outbox(*, root: Optional[Path] = None) -> list[dict]:
    return _read_jsonl(system_path(OUTBOX_FILE, root))


def load_sent_log(*, root: Optional[Path] = None) -> list[dict]:
    return _read_jsonl(system_path(SENT_FILE, root))


def _log(record: dict, *, root: Optional[Path]) -> None:
    followup_store.append_jsonl(_need_path(SENT_FILE, root), record)


def status_by_id(*, root: Optional[Path] = None, log: Optional[list] = None) -> dict:
    """Latest sent-log line per id. An id that is here was attempted and is never sent again."""
    out: dict = {}
    for row in (log if log is not None else load_sent_log(root=root)):
        key = str(row.get("id") or "")
        if not key:
            continue
        if row.get("status") == CLEARED and key in out:
            out[key] = {**out[key], "cleared": True, "cleared_note": str(row.get("note") or "")}
        else:
            out[key] = dict(row)
    return out


def open_checks(*, root: Optional[Path] = None, log: Optional[list] = None) -> list[dict]:
    """Check lines Ed has not cleared. While any is open the sender sends nothing.

 A ``Sending`` line with no result after it (the run died mid-send) is a Check too.
 """
    latest = status_by_id(root=root, log=log)
    return [row for row in latest.values()
            if row.get("status") in (CHECK, SENDING) and not row.get("cleared")]


def clear_check(item_id: str, note: str = "", *, now: Optional[datetime] = None, root: Optional[Path] = None) -> None:
    """Ed looked at a Check. The id stays attempted (never resent); the sender may run again."""
    import app_users

    app_users.gate_as("send_settings", EmailOutboxError)          #: turns sending back on for a held row
    key = str(item_id or "").strip()
    if not key or key not in {str(r.get("id")) for r in open_checks(root=root)}:
        raise EmailOutboxError("That email is not waiting on a check.")
    _log({"id": key, "status": CLEARED, "at": _stamp(now), "note": " ".join(str(note or "").split())[:200]}, root=root)


def _stamp(now: Optional[datetime]) -> str:
    return (now or datetime.now()).isoformat(timespec="seconds")


# --- unsubscribes ----------------------------------------------------------------------------------------------------

def unsubscribed_emails(*, root: Optional[Path] = None) -> set[str]:
    return {clean_email(row.get("email")) for row in _read_jsonl(system_path(UNSUB_FILE, root))} - {""}


def unsubscribe(email: str, *, names: Optional[list] = None, source: str = "STOP reply",
                now: Optional[datetime] = None, root: Optional[Path] = None) -> dict:
    """Record a STOP. The address never gets another email, and its people go on the do-not-follow list.

 ``names`` are the customer names on that address (the caller looks them up). The do-not-follow list is the one
 the Follow-ups page saves, so drafts stop too.
 """
    address = clean_email(email)
    if not address:
        raise EmailOutboxError("That is not one email address.")
    followup_store.append_jsonl(_need_path(UNSUB_FILE, root), {
        "email": address, "at": _stamp(now), "source": " ".join(str(source or "").split())[:80],
        "names": [str(n) for n in (names or []) if str(n).strip()],
    })
    added: list[str] = []
    settings = followups.load_settings(root=root)
    exclude = list(settings.get("exclude") or [])
    for name in names or []:
        name = " ".join(str(name or "").split())
        if name and not followups.excluded_person(name, exclude):
            exclude.append(name)
            added.append(name)
    if added:
        followups.save_settings({**settings, "exclude": "\n".join(exclude)}, root=root)
    return {"email": address, "added_to_do_not_follow": added}


NOT_APPROVED = "it was not approved"
TEST_ONLY_ROW = "it was queued in test-only mode; a test-only email is never sent to a customer"


def test_only_row_blocked(entry: dict) -> bool:
    """Pre-live smoke finding 3 (Nov 20, 2026): a row queued while test-only was on was approved as a test (it was
 going to the test inbox with [TEST]). Once test-only is off it must never go to the customer's own address: the
 sender skips it. Queue it again, in the mode it is meant for, to send it for real."""
    return bool(entry.get("queued_test_only")) and not entry.get("test_send") and not test_only()


def approval_missing(entry: dict) -> bool:
    """Ed's call B (Nov 20, 2026) and: an email goes out only if it carries the approved flag. Only the
 approval paths set it: email_campaign.approve / queue_one after "I have read the sample", and a follow-up's
 "Approve and queue". Checked at queue time and again at send time for every row, whenever it was queued; no
 exception for older rows. A "Send a test to me" email (test inbox only, [TEST]) is its own approval."""
    return not entry.get("test_send") and entry.get("approved") is not True


REASON_UNSUBSCRIBED = "unsubscribed"
REASON_DO_NOT_FOLLOW = "on the do-not-follow list"


def blocked_reason(entry: dict, *, root: Optional[Path] = None) -> str:
    """Why this entry must not go out right now, or ''. Read fresh before every send."""
    address = clean_email(entry.get("to"))
    if not address:
        return "blank or invalid email"
    if address in unsubscribed_emails(root=root):
        return REASON_UNSUBSCRIBED
    name = str(entry.get("customer_name") or "")
    if name and followups.excluded_person(name, followups.load_settings(root=root).get("exclude")):
        return REASON_DO_NOT_FOLLOW
    return ""


# --- queue -----------------------------------------------------------------------------------------------------------

def entry_id(kind: str, *parts: object) -> str:
    raw = "|".join(str(p or "").strip().casefold() for p in parts)
    return f"{kind}:{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:20]}"


# session 5: text marked as an unapproved placeholder (the holiday slot) may go in a test send, never to a
# customer. Any entry that still carries it is refused at the queue.
PLACEHOLDER_MARK = "PLACEHOLDER"


def has_placeholder(*parts: object) -> bool:
    return any(PLACEHOLDER_MARK in str(p or "") for p in parts)


def queue(entry: dict, *, now: Optional[datetime] = None, root: Optional[Path] = None) -> dict:
    """Add one email to the outbox. Returns {"queued": bool, "reason": str, "id": str}.

 An id already in the outbox or the sent log is not queued again. A blocked person never reaches the outbox.
 Queueing sends nothing.
 """
    kind = str(entry.get("type") or "")
    if kind not in TYPES:
        raise EmailOutboxError("Unknown email type.")
    key = str(entry.get("id") or "").strip()
    subject = " ".join(str(entry.get("subject") or "").split())
    text = str(entry.get("text") or "").strip()
    if not key or not subject or not text:
        raise EmailOutboxError("An email needs an id, a subject and a message.")
    if not type_send_on(kind):
        return {"queued": False, "reason": "sending is switched off", "id": key}
    damaged = records_problem(root=root)
    if damaged:
        return {"queued": False, "reason": damaged, "id": key}      # "already sent" cannot be trusted right now
    if not entry.get("test_send") and has_placeholder(subject, text, entry.get("html")):
        return {"queued": False, "reason": "it still has placeholder text that is not approved", "id": key}
    if not entry.get("test_send") and re.search(r"\{\{[^}]*\}\}", f"{subject}\n{text}\n{entry.get('html') or ''}"):
        return {"queued": False, "reason": "it has a merge field that is not filled in", "id": key}
    reason = blocked_reason(entry, root=root)
    if reason:
        return {"queued": False, "reason": reason, "id": key}
    if key in {str(r.get("id")) for r in load_outbox(root=root)} or key in status_by_id(root=root):
        return {"queued": False, "reason": "already queued or sent", "id": key}
    when = _parse_time(entry.get("send_at")) if entry.get("send_at") else None
    if entry.get("send_at") and (when is None or not in_send_window(when)):
        # Only schedule_time's own output is accepted: a time outside the window is never stored.
        raise EmailOutboxError("A scheduled time must be inside the send window. Use schedule_time.")
    if approval_missing(entry):
        # an email reaches the outbox only through an approval (a campaign's "I have read the
        # sample", a follow-up's "Approve and queue"). Anything else is refused here, whatever the screen did.
        return {"queued": False, "reason": NOT_APPROVED, "id": key}
    if kind == TYPE_CAMPAIGN and not entry.get("test_send"):
        day = when.date() if when is not None else _eastern(now or datetime.now()).date()
        twin = same_day_duplicate(clean_email(entry.get("to")), str(entry.get("campaign_id") or ""), day, root=root)
        if twin is not None:
            # Session 8: one person, one campaign, one day.
            return {"queued": False, "id": key,
                    "reason": f"this person already has this campaign on {_DAY_NAMES[day.weekday()]} "
                              f"{day.strftime('%b')} {day.day}"}
    headers_in = {str(k): str(v) for k, v in (entry.get("headers") or {}).items()}
    if entry.get("test_send"):
        #a "Send a test to me" row says [TEST] in the outbox file itself, as the banner
        # promises, and carries no unsubscribe header (a click in the test inbox must never unsubscribe anyone).
        subject = subject_as_sent(subject, True)
        text, entry_html = without_unsubscribe_links(text, entry.get("html"), headers_in)
        headers_in = without_unsubscribe_headers(headers_in)
    else:
        entry_html = str(entry.get("html") or "")
    record = {
        "id": key,
        "type": kind,
        "to": clean_email(entry.get("to")),
        "customer_name": " ".join(str(entry.get("customer_name") or "").split()),
        "subject": subject,
        "text": text,
        "html": entry_html,
        "inline": [dict(i) for i in (entry.get("inline") or []) if isinstance(i, dict)],
        "headers": headers_in,
        "campaign_id": str(entry.get("campaign_id") or ""),
        "test_send": bool(entry.get("test_send")),
        "test_of": str(entry.get("test_of") or ""),
        "approved_on": str(entry.get("approved_on") or (now or datetime.now()).date().isoformat()),
        "approved": entry.get("approved") is True,
        "queued_at": _stamp(now),
    }
    if str(entry.get("followup_kind") or "").strip():
        record["followup_kind"] = str(entry.get("followup_kind")).strip()   # smoke item 5: read again at send
    if test_only() and not entry.get("test_send"):
        # Pre-live smoke finding 3: approved while every email went to the test inbox. It stays a test-only row.
        record["queued_test_only"] = True
    if str(entry.get("invoice_number") or "").strip():
        # Session 8: the invoice this copy was filled from, so the sender can check it again at send time.
        record["invoice_number"] = str(entry.get("invoice_number")).strip()
        record["open_balance"] = str(entry.get("open_balance") or "").strip()
    if when is not None:
        record["send_at"] = when.isoformat(timespec="minutes")
        record["send_at_picked"] = str(entry.get("send_at_picked") or record["send_at"])
        record["schedule_note"] = " ".join(str(entry.get("schedule_note") or "").split())[:300]
    followup_store.append_jsonl(_need_path(OUTBOX_FILE, root), record)
    return {"queued": True, "reason": "", "id": key}


# Follow-up kinds that are a courtesy note, not a bill or a quote: they end with a STOP line.
STOP_KINDS = ("review", "complete", "customer")
# Ed's ruling, 2026-11-21 (send-safety smoke item 5): "Add unsubscribe to quote follow-ups only; invoice reminders
# stay without it." A quote nudge gets the campaign footer: the STOP line, the signed unsubscribe link,
# List-Unsubscribe and the One-Click header (email_campaign.unsubscribe_text / unsubscribe_headers).
QUOTE_KINDS = ("sent",)
# Ed's ruling, 2026-11-21: an invoice reminder is about money owed (transactional), so it carries no STOP line and
# no unsubscribe header.
INVOICE_KINDS = ("invoice",)

#one STOP wording for every email, the same as the campaign and template footer (email_campaign.STOP_LINE).
STOP_LINE = "To stop these emails, reply STOP and you will not get another one."
FOLLOWUP_STOP_LINE = STOP_LINE
# Item 9 (Nov 20, 2026): the separate unsubscribe link next to the STOP line in campaign and template emails.
UNSUBSCRIBE_WORDS = "Or unsubscribe here"


def followup_entry(item: dict, prepared: dict) -> dict:
    """The outbox entry for one approved follow-up draft. One person, one address."""
    name = str(item.get("customer_name") or "")
    address = clean_email(followups.one_person_email(str(item.get("customer_email") or ""), name))
    text = str(prepared.get("copy") or "").strip()
    kind = str(item.get("kind") or "")
    headers: dict = {}
    if kind in QUOTE_KINDS:
        import email_campaign

        if STOP_LINE not in text:                  # "stop by" in the note must not drop the footer
            text = f"{text}\n\n{email_campaign.unsubscribe_text(address)}"
        headers = email_campaign.unsubscribe_headers(address)
    elif kind in STOP_KINDS:
        if "stop" not in text.casefold():
            text = f"{text}\n\n{FOLLOWUP_STOP_LINE}"
        headers["List-Unsubscribe"] = f"<mailto:{from_address()}?subject=STOP>"
    # INVOICE_KINDS: nothing added (Ed's ruling, 2026-11-21: invoice reminders stay without unsubscribe).
    entry = {
        "id": f"{TYPE_FOLLOWUP}:{str(item.get('id') or '').strip()}",
        "type": TYPE_FOLLOWUP,
        "to": address,
        "customer_name": name,
        "subject": prepared.get("subject") or "",
        "text": text,
        "headers": headers,
        "followup_kind": kind,
    }
    if followup_is_test(item):
        #a follow-up for a TEST job is a test send in every mode: the test inbox only, [TEST] subject, no
        # unsubscribe header or link. It can never go to a customer's address.
        entry["test_send"] = True
        entry["to"] = (test_addresses() or [""])[0]
    return entry


def followup_is_test(item: dict) -> bool:
    """A hand-made TEST draft, or any follow-up whose customer or job key starts with TEST."""
    from test_paths import is_test_label

    return bool((item or {}).get("test_draft")) or is_test_label(
        (item or {}).get("customer_name"), (item or {}).get("job_key"))


def approve_and_send_followup(item: dict, *, today: Optional[date] = None, now: Optional[datetime] = None,
                              root: Optional[Path] = None) -> dict:
    """Ed's "Approve and queue" on one draft. Approves it as before, then puts it in the outbox. Sends nothing.

 Returns followups.approve_followup's result plus {"queued", "reason", "to"}. With the switch off, or no
 single valid address, or a blocked person, nothing is queued and the reason says why; the draft is still
 marked ready so Ed can copy it. The sender does the sending, later, inside its caps.
 """
    prepared = followups.approve_followup(item, today=today, root=root)
    entry = {**followup_entry(item, prepared), "approved": True}     #: this press is the approval
    if not str(item.get("id") or "").strip():
        raise EmailOutboxError("This draft has no id.")
    result = queue(entry, now=now, root=root)
    return {**prepared, "queued": result["queued"], "reason": result["reason"], "to": entry["to"]}


def pending(*, root: Optional[Path] = None) -> list[dict]:
    """Outbox entries with no line in the sent log yet, oldest first."""
    done = status_by_id(root=root)
    seen: set[str] = set()
    out: list[dict] = []
    for row in load_outbox(root=root):
        key = str(row.get("id") or "")
        if key and key not in done and key not in seen:
            seen.add(key)
            out.append(row)
    return out


# --- counting --------------------------------------------------------------------------------------------------------

def _when(row: dict) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(row.get("at") or ""))
    except ValueError:
        return None


def used_counts(now: datetime, *, root: Optional[Path] = None, log: Optional[list] = None) -> dict:
    """Emails that count against the caps: every attempt that may have left the building (Sent, Check, Sending)."""
    latest = status_by_id(root=root, log=log)
    out = {"day": {TYPE_FOLLOWUP: 0, TYPE_CAMPAIGN: 0}, "month": {TYPE_FOLLOWUP: 0, TYPE_CAMPAIGN: 0},
           "day_all": 0, "month_all": 0, "hour_all": 0}
    for row in latest.values():
        if row.get("status") not in (SENT, CHECK, SENDING):
            continue
        at = _when(row)
        if at is None:
            continue
        slots = _plan_slots(row)
        if (at.year, at.month) == (now.year, now.month):
            out["month_all"] += slots
            if str(row.get("type") or "") in out["month"]:
                out["month"][str(row.get("type"))] += 1
        if at.date() == now.date():
            out["day_all"] += slots
            kind = str(row.get("type") or "")
            if kind in out["day"]:
                out["day"][kind] += 1
        if timedelta(0) <= now - at < timedelta(hours=1):
            out["hour_all"] += slots
    return out


def _plan_slots(row: dict) -> int:
    """How many mail-plan slots a logged send used. In test-only mode, one per test recipient."""
    sent_to = row.get("sent_to")
    if isinstance(sent_to, (list, tuple)):
        n = len([a for a in sent_to if str(a or "").strip()])
        return n if n else 1
    return 1


def _plan_weight() -> int:
    """How many mail-plan slots the next send will use. In test-only mode, one per test address."""
    if test_only():
        return max(1, len(test_addresses()))
    return 1


DEFAULT_HOURLY_HEADROOM = 5


def hourly_headroom() -> int:
    """Plan slots per rolling hour that campaign emails leave free for follow-ups and test sends
 (TRT_EMAIL_HOURLY_HEADROOM, default 5: with the plan's 25 an hour, campaigns stop at 20)."""
    return max(0, _env_int("TRT_EMAIL_HOURLY_HEADROOM", DEFAULT_HOURLY_HEADROOM))


def limit_reason(kind: str, now: datetime, *, root: Optional[Path] = None, headroom: bool = True) -> str:
    """Which limit leaves no room for one more email of this kind, in words, or "" when there is room. Session 8
 nit: a test send held by the plan's hourly total says that, not "for campaign emails"."""
    used = used_counts(now, root=root)
    limits = plan_limits()
    weight = _plan_weight()
    if limits["hourly"] and (limits["hourly"] - used["hour_all"]) // weight <= 0:
        return f"the mail plan's {limits['hourly']} emails an hour are used (all emails together); try again later"
    if limits["monthly"] and (limits["monthly"] - used["month_all"]) // weight <= 0:
        return f"the mail plan's {limits['monthly']:,} emails this month are used"
    if limits["daily"] and (limits["daily"] - used["day_all"]) // weight <= 0:
        return f"the mail plan's {limits['daily']} emails today are used"
    if daily_cap(kind) - used["day"].get(kind, 0) <= 0:
        return f"the daily cap of {daily_cap(kind)} {kind} emails is reached for today"
    if kind == TYPE_CAMPAIGN and headroom and limits["hourly"] and \
            (limits["hourly"] - hourly_headroom() - used["hour_all"]) // weight <= 0:
        return (f"campaign emails have used their {max(0, limits['hourly'] - hourly_headroom())} this hour (the rest "
                "of the hour is kept for follow-ups and test sends)")
    if room_left(kind, now, root=root, headroom=headroom) <= 0:
        return f"the mail plan's monthly room kept for follow-ups is reached for {kind} emails"
    return ""


def room_left(kind: str, now: datetime, *, root: Optional[Path] = None, log: Optional[list] = None,
              headroom: bool = True) -> int:
    """How many more of this type may go out right now under its cap and the plan limits.

 The hourly limit is a rolling hour (the last 60 minutes of sends, all types together; SMTP2GO's free plan is
 25). Campaign emails also leave ``hourly_headroom`` of it free for follow-ups and test sends (``headroom`` False
 for a test send)."""
    used = used_counts(now, root=root, log=log)
    limits = plan_limits()
    weight = _plan_weight()
    room = daily_cap(kind) - used["day"].get(kind, 0)
    for limit, taken in ((limits["daily"], used["day_all"]), (limits["monthly"], used["month_all"]),
                         (limits["hourly"], used["hour_all"])):
        if limit:
            room = min(room, (limit - taken) // weight)
    if kind == TYPE_CAMPAIGN and headroom and limits["hourly"]:
        room = min(room, (limits["hourly"] - hourly_headroom() - used["hour_all"]) // weight)
    if kind == TYPE_CAMPAIGN and limits["monthly"]:
        # The part of the reserve follow-ups have not used yet stays theirs.
        held = max(0, followup_reserve() - used["month"][TYPE_FOLLOWUP])
        room = min(room, (limits["monthly"] - used["month_all"] - held * weight) // weight)
    return max(0, room)


# --- transport -------------------------------------------------------------------------------------------------------

class TransportResult:
    """What the mail service said. ``status`` is Sent, Failed (a clear no; nothing went out) or Check (unknown)."""

    def __init__(self, status: str, detail: str = "", message_id: str = "") -> None:
        self.status = status
        self.detail = " ".join(str(detail or "").split())[:200]
        self.message_id = str(message_id or "")[:120]


SMTP2GO_URL = "https://api.smtp2go.com/v3/email/send"


def _scrub(text: object) -> str:
    """Never let a key into a log line."""
    out = str(text or "")
    key = os.environ.get("TRT_SMTP2GO_API_KEY", "").strip()
    if key:
        out = out.replace(key, "[key]")
    return re.sub(r"api-[A-Za-z0-9]{8,}", "[key]", out)


def _recipients(message: dict) -> list[str]:
    """The To list for the mail service. A string or a list; blanks and duplicates dropped."""
    raw = message.get("to")
    values = list(raw) if isinstance(raw, (list, tuple)) else [raw]
    out: list[str] = []
    seen: set[str] = set()
    for item in values:
        addr = clean_email(item)
        if addr and addr not in seen:
            seen.add(addr)
            out.append(addr)
    return out


def smtp2go_send(message: dict, *, timeout: float = 20.0, opener: Optional[Callable] = None) -> TransportResult:
    """Send one email through SMTP2GO's HTTP API. The key comes from ``TRT_SMTP2GO_API_KEY`` only.

 Failed is only a clear no about THIS recipient's address. Anything about the account (sender not verified,
 bad key, plan limit, rate limit) is Check, so the sender stops before the same answer burns the whole queue.
 A timeout, a dropped connection, a 5xx, or an answer that does not say what happened is Check too: the email
 may have gone out, so it is never retried.
 """
    import urllib.error
    import urllib.request

    key = os.environ.get("TRT_SMTP2GO_API_KEY", "").strip()
    if not key:
        return TransportResult(FAILED, "no mail key on this computer")
    recipients = _recipients(message)
    if not recipients:
        return TransportResult(FAILED, "no recipient")
    payload = {
        "sender": message["sender"],
        "to": recipients,
        "subject": message["subject"],
        "text_body": message["text"],
    }
    if message.get("html"):
        payload["html_body"] = message["html"]
    if message.get("headers"):
        payload["custom_headers"] = [{"header": k, "value": v} for k, v in message["headers"].items()]
    if message.get("inline"):
        payload["inlines"] = [{"filename": i["filename"], "fileblob": i["data_b64"], "mimetype": i["mimetype"]}
                              for i in message["inline"]]
    request = urllib.request.Request(
        SMTP2GO_URL, data=json.dumps(payload).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json", "X-Smtp2go-Api-Key": key},
    )
    do_open = opener or urllib.request.urlopen
    try:
        with do_open(request, timeout=timeout) as response:
            code = int(getattr(response, "status", 0) or response.getcode())
            body = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        code = int(exc.code)
        try:
            body = exc.read().decode("utf-8", errors="replace")
        except Exception:
            body = ""
        return _rejected(code, _error_text(body))
    except Exception as exc:          # timeout, reset, DNS: the request may or may not have arrived
        return TransportResult(CHECK, _scrub(f"no clear answer from the mail service ({type(exc).__name__})"))
    try:
        data = (json.loads(body) or {}).get("data") or {}
    except ValueError:
        return TransportResult(CHECK, f"unreadable answer from the mail service ({code})")
    if code == 200 and int(data.get("succeeded") or 0) >= 1 and not int(data.get("failed") or 0):
        return TransportResult(SENT, "", str(data.get("email_id") or ""))
    if code == 200 and int(data.get("failed") or 0) >= 1 and not int(data.get("succeeded") or 0):
        return _rejected(code, _error_text(body))
    return TransportResult(CHECK, f"unclear answer from the mail service ({code})")


_RECIPIENT_NO = re.compile(r"recipient|\bto\b address|invalid e-?mail address|mailbox|undeliverable", re.IGNORECASE)
_ACCOUNT_NO = re.compile(r"sender|verif|domain|from address|api[ _-]?key|auth|limit|quota|rate|plan|suspend|"
                         r"not allowed|permission", re.IGNORECASE)


def _rejected(code: int, why: str) -> TransportResult:
    """The service said no. Only a no about this one recipient is Failed; everything else stops for Ed."""
    why = _scrub(why)
    if 400 <= code < 500 or code == 200:
        if _RECIPIENT_NO.search(why) and not _ACCOUNT_NO.search(why) and code not in (401, 403, 429):
            return TransportResult(FAILED, f"the mail service would not take this address: {why}")
        return TransportResult(CHECK, f"the mail service refused ({code}): {why or 'no reason given'}. "
                                      "Check the sender address, the key and the plan before sending more.")
    return TransportResult(CHECK, f"mail service error {code}")


def _error_text(body: str) -> str:
    try:
        data = (json.loads(body) or {}).get("data") or {}
    except ValueError:
        return ""
    return " ".join(str(data.get("error") or data.get("failures") or "").split())[:120]


# --- sender ----------------------------------------------------------------------------------------------------------

def subject_as_sent(subject: object, tagged: bool) -> str:
    """The subject as it leaves: any leading [TEST] dropped, then [TEST] put back only on a test-only send.
 The outbox keeps the subject without the tag; the tag is added at send time."""
    text = " ".join(str(subject or "").split())
    while text.casefold().startswith(TEST_TAG.casefold()):
        text = text[len(TEST_TAG):].strip()
    return f"{TEST_TAG} {text}" if tagged else text


UNSUBSCRIBE_HEADERS = ("list-unsubscribe", "list-unsubscribe-post")


def without_unsubscribe_headers(headers: dict) -> dict:
    """The headers with List-Unsubscribe and List-Unsubscribe-Post taken out (any letter case)."""
    return {k: v for k, v in dict(headers or {}).items() if str(k).strip().casefold() not in UNSUBSCRIBE_HEADERS}


def _unsubscribe_web_links(headers: dict) -> list:
    """The web addresses a customer's unsubscribe link starts with: the https links in this mail's List-Unsubscribe
 header and the shop's unsubscribe address (email_campaign.unsubscribe_base_url). Never a mailto."""
    import email_campaign

    found = []
    for key, value in dict(headers or {}).items():
        if str(key).strip().casefold() == "list-unsubscribe":
            found += re.findall(r"<\s*(https?://[^>\s]+)\s*>", str(value or ""))
    base = email_campaign.unsubscribe_base_url()
    if base:
        found.append(base)
    return sorted({x for x in found if x}, key=len, reverse=True)


def without_unsubscribe_links(text: object, html: object, headers: Optional[dict] = None) -> tuple[str, str]:
    """: "drop the customer's real unsubscribe link from test-only mail (the quote
 follow-up body too)". Both bodies with the customer's signed web unsubscribe link taken out: the "Or unsubscribe
 here" line of the plain text, the "unsubscribe here" link of the HTML, and the address anywhere else. The reply-STOP
 line stays (a reply from the test inbox is the test inbox's own). Mail with no such link comes back unchanged."""
    import html as html_lib

    text, html = str(text or ""), str(html or "")
    for link in _unsubscribe_web_links(headers or {}):
        for form in {link, html_lib.escape(link, quote=True)}:
            url = re.escape(form) + r"[^\s\"'<>)]*"
            text = re.sub(rf"(?m)^[ \t]*{re.escape(UNSUBSCRIBE_WORDS)}:?[ \t]*{url}[ \t]*\n?", "", text)
            text = re.sub(url, "", text)
            html = re.sub(rf"(?is)\s*(?:\bOr\s+)?<a\b[^>]*href=[\"']{url}[\"'][^>]*>.*?</a>", "", html)
            html = re.sub(url, "", html)
    return text.rstrip() if text.strip() else text, html


def build_message(entry: dict) -> Optional[dict]:
    """The message as it will leave. In test-only mode every recipient is Ed's test address and the subject says so.

 ``[TEST]`` is only ever on a test-only send: a real send drops any leading ``[TEST]`` tag. The From name and
 address are the same for every email. SMTP2GO sets the Date and Message-ID headers itself (see
 docs/EMAIL-SEND.md); they are not overridden here.

 None when test-only is on and no test address is set: nothing may leave.
 """
    to: object = clean_email(entry.get("to"))
    # session 4: a "Send a test to me" entry is a test in every mode: test addresses only, always [TEST].
    tagged = test_only() or bool(entry.get("test_send"))
    subject = subject_as_sent(entry.get("subject"), tagged)
    headers = dict(entry.get("headers") or {})
    text, html = str(entry.get("text") or ""), str(entry.get("html") or "")
    if tagged:
        to = test_addresses()
        if not to:
            return None
        #mail that goes to the test inbox never carries a real unsubscribe header or the customer's real
        # unsubscribe link in its body, in any mode.
        text, html = without_unsubscribe_links(text, html, headers)
        headers = without_unsubscribe_headers(headers)
    return {
        "sender": f"{from_name()} <{from_address()}>",
        "to": to,
        "subject": subject,
        "text": text,
        "html": html,
        "headers": headers,
        "inline": list(entry.get("inline") or []),
    }


def _one_pending(item_id: str, root: Optional[Path]) -> tuple[Optional[dict], str]:
    """The one waiting outbox row with this id, or (None, why it cannot be sent)."""
    key = str(item_id or "").strip()
    if not key:
        return None, "no email id given"
    done = status_by_id(root=root)
    if key in done:
        if str(done[key].get("status") or "") == CANCELLED:
            return None, "that email was cancelled; a cancelled email is never sent"
        return None, "that email was already sent or tried; an email is never sent twice"
    row = next((r for r in pending(root=root) if str(r.get("id") or "") == key), None)
    if row is None:
        return None, "that email is not in the outbox"
    return row, ""


def preflight(kind: str, *, now: Optional[datetime] = None, root: Optional[Path] = None,
              transport_given: bool = False, test_send: bool = False) -> str:
    """Why a send of this kind could not go out right now, or "" when it could. Reads only; changes nothing.

 The same checks run_once makes before it sends: the switches, the books folder, an open Check, business hours,
 the test address in test-only mode, the mail key, and the day's cap and plan limits. A "Send a test to me" runs
 this first so a blocked test is never left in the queue.
 """
    now = now or datetime.now()
    if not type_send_on(kind):
        return "sending is switched off"
    if system_path(SENT_FILE, root) is None:
        return "books folder is not set"
    damaged = records_problem(root=root)
    if damaged:
        return damaged
    if open_checks(root=root):
        return "an email is waiting on Ed's check"
    if not in_send_window(now):
        return "outside business hours"
    if not test_addresses() and (test_only() or kind == TYPE_CAMPAIGN):
        return "test-only is on and no test address is set" if test_only() else "no test address is set"
    if not transport_given and not os.environ.get("TRT_SMTP2GO_API_KEY", "").strip():
        return "no mail key on this computer"
    if room_left(kind, now, root=root, headroom=not test_send) <= 0:
        return limit_reason(kind, now, root=root, headroom=not test_send) or "the mail plan limit is reached"
    return ""


def cancel(item_id: str, note: str = "", *, now: Optional[datetime] = None, root: Optional[Path] = None) -> None:
    """Take one waiting email out of the queue. It is marked Cancelled in the sent log and is never sent; the outbox
 line stays as the record. Only a row that is still waiting can be cancelled."""
    key = str(item_id or "").strip()
    if not key or key not in {str(r.get("id") or "") for r in pending(root=root)}:
        raise EmailOutboxError("That email is not waiting in the queue.")
    row = next(r for r in pending(root=root) if str(r.get("id") or "") == key)
    _log({"id": key, "type": str(row.get("type") or ""), "customer_name": str(row.get("customer_name") or ""),
          "test_send": bool(row.get("test_send")), "status": CANCELLED, "at": _stamp(now),
          #the mode it waited in, so Email history keeps the subject as it was queued ([TEST] included).
          "test_only": test_only() or bool(row.get("test_send")),
          "detail": " ".join(str(note or "").split())[:200] or "cancelled"}, root=root)


def run_once(*, now: Optional[datetime] = None, root: Optional[Path] = None,
             transport: Optional[Callable[[dict], TransportResult]] = None, max_sends: Optional[int] = None,
             item_id: Optional[str] = None) -> dict:
    """One pass of the sender. Sends what is allowed right now, then returns a summary. Never retries.

 Stops at once on the first Check. Sends nothing while a Check is open, outside business hours, with both
 switches off, or in test-only mode with no test address.

 ``item_id`` ( session 1): send only that one waiting outbox row, never the rows queued before it. Every
 rule above still applies, plus that type's switch and cap. A missing id, or one already in the sent log, sends
 nothing and says why in ``stopped``.
 """
    now = now or datetime.now()
    send = transport or smtp2go_send
    max_sends = max_per_run(max_sends)
    summary = {"sent": 0, "failed": 0, "check": 0, "skipped": 0, "stopped": ""}
    if not (followup_send_on() or campaign_send_on()):
        summary["stopped"] = "sending is switched off"
        return summary
    if system_path(SENT_FILE, root) is None:
        summary["stopped"] = "books folder is not set"
        return summary
    damaged = records_problem(root=root)
    if damaged:
        # Finding 6: a line that cannot be read is never skipped over. Nothing is sent this run.
        logging.getLogger("email_outbox").warning(" sender: %s", damaged)
        summary["stopped"] = damaged
        return summary
    only: Optional[dict] = None
    if item_id is not None:
        only, why = _one_pending(item_id, root)
        if only is None:
            summary["stopped"] = why
            return summary
    if open_checks(root=root):
        summary["stopped"] = "an email is waiting on Ed's check"
        return summary
    if not in_send_window(now):
        summary["stopped"] = "outside business hours"
        return summary
    if test_only() and not test_address():
        summary["stopped"] = "test-only is on and no test address is set"
        return summary
    if transport is None and not os.environ.get("TRT_SMTP2GO_API_KEY", "").strip():
        summary["stopped"] = "no mail key on this computer"      # nothing is attempted, nothing is marked
        return summary
    schedule_log = _schedule_log(root)
    if only is not None and not is_due(only, now, log=schedule_log):
        # A schedule is kept: "Send this one now" does not send a scheduled email early. Reschedule it instead.
        summary["stopped"] = (f"it is scheduled for {et_words(send_at(only, log=schedule_log))}; reschedule it to "
                              "send sooner")
        return summary
    if only is not None:
        kind = str(only.get("type") or "")
        if kind not in TYPES or not type_send_on(kind):
            summary["stopped"] = f"sending is switched off for {kind or 'this'} emails"
            return summary
        if room_left(kind, now, root=root, headroom=not only.get("test_send")) <= 0:
            summary["stopped"] = (limit_reason(kind, now, root=root, headroom=not only.get("test_send"))
                                  or "the mail plan limit is reached")
            return summary
    for entry in ([only] if only is not None else pending(root=root)):
        if max_sends is not None and summary["sent"] + summary["check"] + summary["failed"] >= max_sends:
            break
        kind = str(entry.get("type") or "")
        key = str(entry.get("id") or "")
        if kind not in TYPES or not type_send_on(kind):
            continue
        if not is_due(entry, now, log=schedule_log):
            continue                      # scheduled for later; it waits, and is never marked
        if room_left(kind, now, root=root, headroom=not entry.get("test_send")) <= 0:
            continue                      # this type is at its cap; the other type may still have room
        base = {"id": key, "type": kind, "to": clean_email(entry.get("to")),
                "customer_name": str(entry.get("customer_name") or ""),
                "campaign_id": str(entry.get("campaign_id") or ""),
                "test_only": test_only() or bool(entry.get("test_send")), "test_send": bool(entry.get("test_send"))}
        reason = NOT_APPROVED if approval_missing(entry) else ""    # Ed's call B: the approval, at send time
        if not reason and test_only_row_blocked(entry):
            reason = TEST_ONLY_ROW                        # never a customer's address for a row approved as a test
        if not reason:
            reason = blocked_reason(entry, root=root)    # do-not-follow / unsubscribe, read fresh
        if not reason:
            reason = send_time_problem(entry, root=root)  # session 8: an unfilled field, a paid or changed invoice
        if reason:
            _log({**base, "status": SKIPPED, "at": _stamp(now), "detail": reason}, root=root)
            summary["skipped"] += 1
            if only is not None:
                summary["stopped"] = f"not sent: {reason}"
            continue
        if key in status_by_id(root=root):               # someone else logged it since pending was read
            continue
        message = build_message(entry)
        if message is None:
            summary["stopped"] = "test-only is on and no test address is set"
            break
        # The attempt is on the record before the network call. If this write fails, nothing is sent.
        sent_to = message["to"] if base["test_only"] else base["to"]
        _log({**base, "status": SENDING, "at": _stamp(now), "sent_to": sent_to}, root=root)
        try:
            result = send(message)
        except Exception as exc:                          # a transport that raises is an unknown result
            result = TransportResult(CHECK, _scrub(f"send stopped part way ({type(exc).__name__})"))
        if result.status not in (SENT, FAILED, CHECK):
            result = TransportResult(CHECK, "unclear send result")
        line = {**base, "status": result.status, "at": _stamp(now), "detail": _scrub(result.detail),
                "message_id": result.message_id, "sent_to": sent_to}
        try:
            _log(line, root=root)
        except Exception:
            # The Sending line stands; with no result after it the id reads as Check and the sender stops.
            summary["check"] += 1
            summary["stopped"] = "the sent log could not be written; check before sending more"
            break
        if result.status == SENT:
            summary["sent"] += 1
        elif result.status == FAILED:
            summary["failed"] += 1
        else:
            summary["check"] += 1
            summary["stopped"] = "an email needs Ed's check"
            break
    return summary


def run_locked(*, lock_timeout: float = 5.0, **kwargs) -> dict:
    """``run_once`` under a file lock, so two senders never run at the same time.

 If another sender already holds the lock, returns a stopped summary instead of raising.
 """
    from json_file import with_file_lock

    root = kwargs.get("root")
    lock = system_path(LOCK_FILE, root)
    if lock is None:
        return {"sent": 0, "failed": 0, "check": 0, "skipped": 0, "stopped": "books folder is not set"}
    lock.parent.mkdir(parents=True, exist_ok=True)
    try:
        return with_file_lock(
            lock,
            lambda: run_once(**kwargs),
            timeout=lock_timeout,
            busy="Another email sender is already running.",
        )
    except JobBooksError as exc:
        return {"sent": 0, "failed": 0, "check": 0, "skipped": 0, "stopped": str(exc)}


def status_view(item_id: str, *, root: Optional[Path] = None) -> dict:
    """What the page shows for one id: {"state": Queued|Scheduled|Sent|Failed|Check|Skipped|Cancelled|"", "on": date, "detail": str}."""
    key = str(item_id or "")
    row = status_by_id(root=root).get(key)
    if row:
        state = CHECK if row.get("status") == SENDING else str(row.get("status") or "")
        return {"state": state, "on": str(row.get("at") or "")[:10], "detail": str(row.get("detail") or ""),
                "cleared": bool(row.get("cleared"))}
    box = next((r for r in load_outbox(root=root) if str(r.get("id")) == key), None)
    if box is not None:
        if in_lab():
            when = send_at(box, root=root)
            if when is not None:
                return {"state": SCHEDULED, "on": "", "detail": f"for {et_words(when)}", "cleared": False}
        return {"state": "Queued", "on": "", "detail": "", "cleared": False}
    return {"state": "", "on": "", "detail": "", "cleared": False}


# --- history ( session 1, T&D ) ----------------------------------------------------------------------------

QUEUED = "Queued"
UNSUBSCRIBED = "Unsubscribed"
KIND_UNSUBSCRIBE = "unsubscribe"
KIND_TEST = "test"           # a "Send a test to me" email ( session 4)
# Bounced is not a choice: nothing reads bounces from SMTP2GO yet (no webhook or poll is built), so there is no
# data to show. A hard bounce is in the SMTP2GO account; add it here when bounce import exists.
HISTORY_FILTERS = ("All", QUEUED, SCHEDULED, SENT, FAILED, CHECK, SKIPPED, CANCELLED, UNSUBSCRIBED)


def mask_addresses(text: object) -> str:
    """Any email address in a line of text becomes [address] (history rows and on-screen reasons)."""
    import pii_mask

    return pii_mask.mask_addresses(text)


def history(*, root: Optional[Path] = None, status: str = "All",
            visible: Optional[Callable[[str, str], bool]] = None) -> list[dict]:
    """Every email the outbox and the sent log know about, plus each unsubscribe, newest first.

 One row per item: {"id", "kind", "customer_name", "subject", "status", "at", "detail", "cleared"}. ``at`` is
 the time of the latest event for that item (the result, or the queue time while it waits). No row carries an
 email address: names, ids, subjects and statuses only. A ``Sending`` line with no result reads as Check.
 ``status`` is one of HISTORY_FILTERS. ``visible(name, email)``, when given, drops rows the screen may not show
 (the training board, ); the address is only passed to it, never returned.
 """
    latest = status_by_id(root=root)
    moves = _schedule_log(root)
    queued: dict = {}
    for row in load_outbox(root=root):
        key = str(row.get("id") or "")
        if key and key not in queued:
            queued[key] = row
    rows: list[dict] = []
    for key in list(dict.fromkeys(list(queued) + list(latest))):
        box = queued.get(key, {})
        done = latest.get(key)
        when = send_at(box, log=moves) if box else None
        moved = moves.get(key)
        plan = ""
        if when is not None:
            plan = f"for {et_words(when)}"
            if moved and moved.get("from"):
                plan += f" (rescheduled from {et_words(_parse_time(moved['from']))})"
        if done is None:
            state, at, detail, cleared = QUEUED, str(box.get("queued_at") or ""), "", False
            if when is not None:
                state, detail = SCHEDULED, plan
                at = str((moved or {}).get("at") or at)
            tagged = test_only() or bool(box.get("test_send"))   # tagged if it goes out in today's mode
        else:
            state = CHECK if done.get("status") == SENDING else str(done.get("status") or "")
            at, detail, cleared = str(done.get("at") or ""), mask_addresses(_scrub(done.get("detail") or "")), \
                bool(done.get("cleared"))
            if plan and state == CANCELLED:
                detail = f"{detail} · was scheduled {plan}" if detail else f"was scheduled {plan}"
            tagged = bool(done.get("test_only"))       # how it went (or was tried)
        if box.get("invoice_number"):
            # D1 (session 8 retest): the invoice and the open balance this copy was filled with, so a later skip for
            # a changed balance can be checked against it.
            try:
                owed = f"${float(box.get('open_balance')):,.2f} open" if str(box.get("open_balance") or "") else ""
            except ValueError:
                owed = ""
            bit = f"invoice {box['invoice_number']}" + (f", {owed}" if owed else "") + " when queued"
            detail = f"{detail} · {bit}" if detail else bit
        if visible is not None and not visible(str(box.get("customer_name") or (done or {}).get("customer_name") or ""),
                                               clean_email(box.get("to") or (done or {}).get("to"))):
            continue
        rows.append({
            "id": key,
            "kind": KIND_TEST if (box.get("test_send") or (done or {}).get("test_send"))
            else str(box.get("type") or (done or {}).get("type") or ""),
            "customer_name": str(box.get("customer_name") or (done or {}).get("customer_name") or ""),
            #the subject as it was (or will be) sent, [TEST] included on a test-only send.
            "subject": subject_as_sent(box.get("subject"), tagged) if box.get("subject") else "",
            "status": state,
            "at": at,
            "detail": detail,
            "cleared": cleared,
        })
    for n, row in enumerate(_read_jsonl(system_path(UNSUB_FILE, root)), start=1):
        names = [str(x) for x in (row.get("names") or []) if str(x).strip()]
        if visible is not None and not (names and all(visible(n, clean_email(row.get("email"))) for n in names)) \
                and not (not names and visible("", clean_email(row.get("email")))):
            continue
        rows.append({
            "id": f"{KIND_UNSUBSCRIBE}:{n}",
            "kind": KIND_UNSUBSCRIBE,
            "customer_name": ", ".join(names) or "(no customer name on file)",
            "subject": "",
            "status": UNSUBSCRIBED,
            "at": str(row.get("at") or ""),
            "detail": " ".join(str(row.get("source") or "").split())[:80],
            "cleared": False,
        })
    # Newest first; two events in the same second keep the later-written one first.
    order = {id(r): n for n, r in enumerate(rows)}
    rows.sort(key=lambda r: (r["at"], order[id(r)]), reverse=True)
    if status and status != "All":
        rows = [r for r in rows if r["status"] == status]
    return rows


def send_one(item_id: str, **kwargs) -> dict:
    """"Send this one now": one waiting id, under the sender lock, with every send rule."""
    return run_locked(item_id=item_id, **kwargs)


def days_to_send(count: int, kind: str = TYPE_CAMPAIGN) -> int:
    """Business days a batch of this size takes at the current cap and plan limits."""
    per_day = daily_cap(kind)
    limit = plan_limits()["daily"]
    if limit:
        per_day = min(per_day, limit // _plan_weight())
    if per_day <= 0 or count <= 0:
        return 0
    return -(-int(count) // per_day)


LIVE_ONLY_STOP = ("the live sender only sends for real: test-only (or the lab) is on, so it sent nothing. Turn "
                  "test-only off to send to customers, or use Send this one now in the app for a test")


def live_stop() -> str:
    """Why the live sender (``--live``, tools/trt-email-sender-live.service) must not run at all, or "". It never
 runs in the lab or while test-only is on, so the timer cannot fill the test inbox or be mistaken for a real
 send; with both switches off run_once already sends nothing."""
    if in_lab() or test_only():
        return LIVE_ONLY_STOP
    if not (followup_send_on() or campaign_send_on()):
        return "sending is switched off"
    return ""


def check_report(*, now: Optional[datetime] = None, root: Optional[Path] = None) -> dict:
    """``--check``: what the sender would be working with right now. Reads only; sends nothing; no names or
 addresses."""
    now = now or datetime.now()
    out = {
        "lab": in_lab(), "test_only": test_only(), "followup_send": followup_send_on(),
        "campaign_send": campaign_send_on(), "test_addresses_set": len(test_addresses()),
        "mail_key_set": bool(os.environ.get("TRT_SMTP2GO_API_KEY", "").strip()),
        "books_folder_set": system_path(SENT_FILE, root) is not None,
        "in_send_window": in_send_window(now), "send_window": window_words(),
        "plan_limits": plan_limits(), "campaign_per_hour": max(0, plan_limits()["hourly"] - hourly_headroom()),
        "daily_caps": {TYPE_FOLLOWUP: daily_cap(TYPE_FOLLOWUP), TYPE_CAMPAIGN: daily_cap(TYPE_CAMPAIGN)},
        "max_per_run": max_per_run(), "live_sender_would_run": not live_stop(), "live_sender_stop": live_stop(),
    }
    if not out["books_folder_set"]:
        return out
    out["damaged_record"] = records_problem(root=root)
    try:
        waiting = pending(root=root)
        used = used_counts(now, root=root)
        out.update({
            "waiting": len(waiting),
            "waiting_scheduled_for_later": len([r for r in waiting if not is_due(r, now, root=root)]),
            "waiting_queued_in_test_only": len([r for r in waiting if r.get("queued_test_only")]),
            "waiting_not_approved": len([r for r in waiting if approval_missing(r)]),
            "open_checks": len(open_checks(root=root)),
            "sent_this_hour": used["hour_all"], "sent_today": used["day_all"], "sent_this_month": used["month_all"],
        })
    except EmailOutboxError as exc:
        out["error"] = str(exc)
    return out


def main(argv: Optional[list] = None) -> int:      # pragma: no cover - thin CLI for the timer
    import argparse

    parser = argparse.ArgumentParser(description=" email sender. Sends what the outbox allows, once.")
    parser.add_argument("--once", action="store_true",
                        help="run one pass and exit (every run is one pass; kept for the timer's command line)")
    parser.add_argument("--id", dest="item_id", metavar="ITEM_ID", default=None,
                        help="send only this one waiting outbox id (e.g. followup:123), not the rest of the queue")
    parser.add_argument("--max", type=int, metavar="N", default=None,
                        help="send at most N emails this pass (overrides TRT_EMAIL_MAX_PER_RUN)")
    parser.add_argument("--import-unsubscribes", metavar="FILE", default=None,
                        help="add the addresses in FILE (one per line, e.g. an SMTP2GO suppression export or the "
                             "web unsubscribe log) to the unsubscribe and do-not-follow lists, then exit; sends nothing")
    parser.add_argument("--live", action="store_true",
                        help="the live timer's mode: send nothing at all in the lab or while test-only is on")
    parser.add_argument("--check", action="store_true",
                        help="print what the sender would be working with (switches, caps, counts) and exit; "
                             "sends nothing, shows no names or addresses")
    args = parser.parse_args(argv)
    if args.max is not None and args.max < 1:
        parser.error("--max must be at least 1")
    if args.check:
        print(json.dumps(check_report(), indent=2))
        return 0
    if args.live and live_stop():
        print(json.dumps({"sent": 0, "failed": 0, "check": 0, "skipped": 0, "stopped": live_stop()}))
        return 0
    if args.import_unsubscribes:
        import customer_store
        import email_campaign

        raw = Path(args.import_unsubscribes).expanduser().read_text(encoding="utf-8")
        emails = email_campaign.unsubscribe_lines(raw.splitlines())
        done = email_campaign.record_unsubscribes(emails, customer_store.load_customers(),
                                                  source="imported unsubscribe")
        print(json.dumps({"added": len(done)}))       # counts only: no addresses or names on screen
        return 0
    summary = run_locked(max_sends=args.max, item_id=args.item_id)
    print(json.dumps(summary))
    return 0


if __name__ == "__main__":      # pragma: no cover
    raise SystemExit(main())
