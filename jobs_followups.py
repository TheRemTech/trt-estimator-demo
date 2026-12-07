"""One-person follow-up notes on the desk Jobs page ( monthly card, step 10; Ed's GO Nov 20, 2026, 11:04 PM).

The follow-up notes moved here from the Follow-ups page (followups_page.render_drafts, drawn on the Jobs page). Each
card is one person: the note's subject and text can be edited, and "Send to <name>" (send_one) sends that one note
to that one person and nobody else. It goes through the normal
outbox as a follow-up: approved by the press, its own daily limit (TRT_FOLLOWUP_DAILY_CAP, 10 a day), the send
window, unsubscribe and do-not-follow checks, test-only mode, the damaged-log pause. A follow-up is never part of the
monthly campaign and is never counted in it. Desk only: the phone layout keeps its short list with no email.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

import email_outbox as outbox
import followups


def entry_id(item: dict) -> str:
    return f"{outbox.TYPE_FOLLOWUP}:{str(item.get('id') or '').strip()}"


def address(item: dict) -> str:
    return outbox.clean_email(followups.one_person_email(str(item.get("customer_email") or ""),
                                                         str(item.get("customer_name") or "")))


def first_name(item: dict) -> str:
    who = " ".join(str(item.get("customer_name") or "").split())
    return who or "this customer"


QUOTE_UNSUBSCRIBED = "this person unsubscribed, and a quote follow-up never goes to someone who unsubscribed"
QUOTE_DO_NOT_FOLLOW = "this person is on the do-not-follow list, so no quote follow-up goes to them"
PAID_UNSUBSCRIBED = "this person unsubscribed, so the thank-you email is not sent to them"
PAID_DO_NOT_FOLLOW = "this person is on the do-not-follow list, so the thank-you email is not sent to them"


def held_reason(item: dict, *, root=None) -> str:
    """Why this card's note may not go to this person, or ''. Smoke item 5 (Ed's ruling, 2026-11-21): a quote
 follow-up is never sent to someone who unsubscribed or is on the do-not-follow list; the card says so instead
 of offering Send. Other kinds are left to the outbox's own checks at queue and send."""
    kind = str(item.get("kind") or "")
    paid = followups.is_paid_thanks(item)
    if (kind not in outbox.QUOTE_KINDS and not paid) or not address(item):
        return ""
    why = outbox.blocked_reason({"to": address(item), "customer_name": str(item.get("customer_name") or ""),
                                 "followup_kind": kind}, root=root)
    if paid:
        # paid thank-you (Nov 21): held for unsubscribed and do-not-follow contacts like a quote nudge. That
        # default is Ed's call to confirm.
        return {outbox.REASON_UNSUBSCRIBED: PAID_UNSUBSCRIBED, outbox.REASON_DO_NOT_FOLLOW: PAID_DO_NOT_FOLLOW}.get(why, why)
    return {outbox.REASON_UNSUBSCRIBED: QUOTE_UNSUBSCRIBED, outbox.REASON_DO_NOT_FOLLOW: QUOTE_DO_NOT_FOLLOW}.get(why, why)


def send_one(item: dict, subject: str, message: str, *, now: Optional[datetime] = None, root=None,
             transport=None) -> dict:
    """ "Send to <name>": approve this note and send it to this one person now. Returns {"sent", "queued",
 "message"}. Nothing else in the queue is sent: only this note's id."""
    problems = followups.draft_problems(str(subject or ""), str(message or ""))
    if problems:
        return {"sent": False, "queued": False, "message": problems[0]}
    if not address(item):
        return {"sent": False, "queued": False, "message": "No single valid email on file. Copy the note instead."}
    held = held_reason(item, root=root)
    if held:
        return {"sent": False, "queued": False, "message": f"Not sent: {held}."}
    when = now or datetime.now()
    try:
        result = outbox.approve_and_send_followup({**item, "subject": subject, "message": message},
                                                  today=when.date(), now=when, root=root)
    except (followups.FollowupDraftError, outbox.EmailOutboxError) as exc:
        return {"sent": False, "queued": False, "message": str(exc)}
    if not result.get("queued"):
        return {"sent": False, "queued": False, "message": f"Not sent: {result.get('reason') or 'refused'}."}
    summary = outbox.send_one(entry_id(item), now=when, root=root, transport=transport)
    who = first_name(item)
    if summary.get("sent"):
        return {"sent": True, "queued": True, "message": f"Sent to {who}."}
    why = outbox.mask_addresses(summary.get("stopped") or "it did not go out yet")
    return {"sent": False, "queued": True,
            "message": f"Not sent yet ({why}). It waits in the queue and goes on the next send run."}


def is_test_followup(item: dict) -> bool:
    """: True when this follow-up belongs to a TEST contact or TEST job (name or job_key starts with TEST)."""
    from test_paths import is_test_label

    return is_test_label((item or {}).get("customer_name"), (item or {}).get("job_key"))


def schedule_test_one(item: dict, subject: str, message: str, picked: datetime, *,
                      now: Optional[datetime] = None, root=None) -> dict:
    """ (lab only): put one TEST follow-up on the schedule for a future in-window time. Sends nothing.

 Strictly gated to lab (ESTIMATOR_LAB=1), TEST contacts/jobs (name or job_key starting with the word TEST),
 and a configured test inbox (TRT_EMAIL_TEST_TO). Reuses email_outbox.schedule_time / queue so the send window
 (default Mon-Sat 9 AM-5 PM ET; TRT_EMAIL_HOURS / TRT_EMAIL_DAYS override) and Cancel this one work identically.
 """
    if not outbox.in_lab():
        return {"scheduled": False, "queued": False, "id": "", "schedule": None,
                "message": "Not scheduled: scheduling a TEST note is available on the lab only."}
    if not is_test_followup(item):
        return {"scheduled": False, "queued": False, "id": "", "schedule": None,
                "message": "Not scheduled: only TEST contacts and TEST jobs can be scheduled here."}
    if not outbox.test_addresses():
        return {"scheduled": False, "queued": False, "id": "", "schedule": None,
                "message": "Not scheduled: no test address is set (TRT_EMAIL_TEST_TO), so nothing can leave."}
    if not outbox.followup_send_on():
        return {"scheduled": False, "queued": False, "id": "", "schedule": None,
                "message": "Not scheduled: sending is switched off."}
    problems = followups.draft_problems(str(subject or ""), str(message or ""))
    if problems:
        return {"scheduled": False, "queued": False, "id": "", "schedule": None, "message": problems[0]}
    held = held_reason(item, root=root)
    if held:
        return {"scheduled": False, "queued": False, "id": "", "schedule": None, "message": f"Not scheduled: {held}."}
    when = now or datetime.now()
    try:
        plan = outbox.schedule_time(picked, when)
    except outbox.EmailOutboxError as exc:
        return {"scheduled": False, "queued": False, "id": "", "schedule": None, "message": str(exc)}
    draft = {**item, "subject": subject, "message": message}
    try:
        prepared = followups.approve_followup(draft, today=when.date(), root=root)
        if not str(item.get("id") or "").strip():
            raise outbox.EmailOutboxError("This draft has no id.")
        entry = {
            **outbox.followup_entry(draft, prepared),
            "approved": True,
            "send_at": plan["send_at"].isoformat(timespec="minutes"),
            "send_at_picked": plan["picked"].isoformat(timespec="minutes"),
            "schedule_note": plan["note"],
        }
        result = outbox.queue(entry, now=when, root=root)
    except (followups.FollowupDraftError, outbox.EmailOutboxError) as exc:
        return {"scheduled": False, "queued": False, "id": "", "schedule": None, "message": str(exc)}
    if not result.get("queued"):
        return {"scheduled": False, "queued": False, "id": str(result.get("id") or ""), "schedule": None,
                "message": f"Not scheduled: {result.get('reason') or 'refused'}."}
    return {"scheduled": True, "queued": True, "id": str(result.get("id") or ""), "schedule": plan,
            "message": f"{plan['note']} Goes only to the test inbox with [TEST]."}
