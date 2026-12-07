"""The monthly campaign (Ed's GO Nov 20, 2026, 11:04 PM): one email a calendar month to the whole contact list.

The desk Follow-ups page shows one card (email_send_page.monthly_card). This module is everything behind it:

- Recipients: every contact in the customer list with one valid email (customers, leads, property managers),
 minus the unsubscribe list, the do-not-follow list, no or invalid email, and a second contact on the same address.
 On the lab (training board) only training people, as everywhere else on the lab.
- The draft: subject, body and one optional photo, kept in ``_SYSTEM/email-monthly-draft.json`` so a reload keeps it.
- The test gate: "Send this month" opens only after "Send a test to me" went out for exactly this subject, body and
 photo. Any change after the test locks it again.
- One send a calendar month, with no override: the month's record in ``_SYSTEM/email-monthly.json`` is written when
 the send starts, and a second send that month is refused here, whatever the page shows.
- Sending is the existing outbox: one approved row per person, every cap, the send window, unsubscribe and
 do-not-follow checks at send time, test-only mode, the damaged-log pause and the live-sender guards all apply
 unchanged (email_outbox / email_campaign). Each month's emails are their own campaign family
 (``monthly-2026-11``), so the people who got last month's email are not "already queued".
- STOP takes every email of the month that has not gone out yet out of the queue; they are never sent.

Nothing here sends a follow-up, and a follow-up never counts as the monthly campaign.
"""

from __future__ import annotations

import base64
import hashlib
import html as html_lib
import re
from datetime import date, datetime
from pathlib import Path
from typing import Optional

import email_campaign as campaign
import email_outbox as outbox
import followup_store
import followups

STATE_FILE = "email-monthly.json"
DRAFT_FILE = "email-monthly-draft.json"
FAMILY_PREFIX = "monthly"
MAX_PHOTO_BYTES = 2 * 1024 * 1024
PHOTO_EXT = (".png", ".jpg", ".jpeg", ".gif")

SENDING, SENT, STOPPED = "sending", "sent", "stopped"

# Skip reasons, in the order they are checked. Names only on screen; no address is ever shown.
NO_EMAIL = "no valid email"
UNSUBSCRIBED = "unsubscribed"
DO_NOT_FOLLOW = "on the do-not-follow list"
SAME_EMAIL = "same email as another contact"
LAB_ONLY = "not a training contact (lab)"
TEST_CONTACT = "test contact (real sending)"


class MonthlyError(Exception):
    """The monthly send cannot go ahead; nothing was queued or changed."""


# --- months ----------------------------------------------------------------------------------------------------------

def month_key(when: date | datetime) -> str:
    return f"{when.year:04d}-{when.month:02d}"


def next_month_opens(when: date | datetime) -> date:
    return date(when.year + (when.month == 12), 1 if when.month == 12 else when.month + 1, 1)


def day_words(when: date | datetime) -> str:
    """ "Nov 20, 2026"."""
    return f"{when.strftime('%b')} {when.day}, {when.year}"


def month_words(key: str) -> str:
    year, month = (int(x) for x in key.split("-"))
    return date(year, month, 1).strftime("%B %Y")


def family_for(key: str) -> str:
    return f"{FAMILY_PREFIX}-{key}"


# --- files -----------------------------------------------------------------------------------------------------------

def _path(name: str, root: Optional[Path]) -> Path:
    path = outbox.system_path(name, root)
    if path is None:
        raise MonthlyError("Books folder is not set, so the monthly email is off.")
    return path


def _read(name: str, root: Optional[Path]) -> dict:
    import json

    path = outbox.system_path(name, root)
    if path is None or not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise MonthlyError(f"{name} cannot be read, so nothing is sent until it is looked at.") from exc
    return raw if isinstance(raw, dict) else {}


def load_state(*, root: Optional[Path] = None) -> dict:
    state = _read(STATE_FILE, root)
    months = state.get("months") if isinstance(state.get("months"), dict) else {}
    test = state.get("test") if isinstance(state.get("test"), dict) else {}
    return {"months": months, "test": test}


def _save_state(state: dict, root: Optional[Path]) -> None:
    followup_store.put_json(_path(STATE_FILE, root), state)


def month_record(when: date | datetime, *, root: Optional[Path] = None) -> dict:
    return dict(load_state(root=root)["months"].get(month_key(when)) or {})


def history(*, root: Optional[Path] = None) -> list[dict]:
    """Every month that was sent (or started), newest first, with its counts."""
    out = []
    for key, rec in sorted(load_state(root=root)["months"].items(), reverse=True):
        out.append({**rec, "month": key, "month_words": month_words(key), **results(rec, root=root)})
    return out


# --- the draft -------------------------------------------------------------------------------------------------------

def load_draft(*, root: Optional[Path] = None) -> dict:
    raw = _read(DRAFT_FILE, root)
    return {"subject": str(raw.get("subject") or ""), "text": str(raw.get("text") or ""),
            "photo_name": str(raw.get("photo_name") or ""), "photo_b64": str(raw.get("photo_b64") or ""),
            "about": str(raw.get("about") or "")}


def save_draft(draft: dict, *, root: Optional[Path] = None) -> dict:
    import app_users

    app_users.gate_as("templates", MonthlyError)          #: the monthly email template
    clean = {"subject": " ".join(str(draft.get("subject") or "").split()),
             "text": str(draft.get("text") or "").replace("\r\n", "\n").strip(),
             "photo_name": Path(str(draft.get("photo_name") or "")).name,
             "photo_b64": str(draft.get("photo_b64") or ""),
             "about": str(draft.get("about") or "").strip()}
    followup_store.put_json(_path(DRAFT_FILE, root), clean)
    return clean


def update_draft(changes: dict, *, root: Optional[Path] = None) -> dict:
    """Re-read the saved draft and merge only ``changes``, so a stale in-memory copy cannot clobber other fields."""
    import app_users

    app_users.gate_as("templates", MonthlyError)          #: the monthly email template
    saved = load_draft(root=root)
    return save_draft({**saved, **dict(changes or {})}, root=root)


def check_photo(name: str, blob: bytes) -> str:
    """Why this photo cannot be used, or ""."""
    if not blob:
        return ""
    if not str(name or "").casefold().endswith(PHOTO_EXT):
        return "The photo must be a .png, .jpg or .gif."
    if len(blob) > MAX_PHOTO_BYTES:
        return "The photo is over 2 MB. Use a smaller one."
    return ""


def digest(draft: dict) -> str:
    """What a test approves: this exact subject, body and photo."""
    raw = "\x1f".join([" ".join(str(draft.get("subject") or "").split()),
                       str(draft.get("text") or "").replace("\r\n", "\n").strip(),
                       hashlib.sha256(base64.b64decode(str(draft.get("photo_b64") or "") or b"")).hexdigest()])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def draft_problems(draft: dict) -> list[str]:
    out = []
    if not " ".join(str(draft.get("subject") or "").split()):
        out.append("Write a subject.")
    if not str(draft.get("text") or "").strip():
        out.append("Write the email.")
    if outbox.has_placeholder(draft.get("subject"), draft.get("text")):
        out.append("It still has placeholder text that is not approved.")
    bad = check_photo(draft.get("photo_name"), base64.b64decode(str(draft.get("photo_b64") or "") or b""))
    if bad:
        out.append(bad)
    return out


def _paragraph_html(block: str) -> str:
    lines = [html_lib.escape(line) for line in block.split("\n")]
    lines = [f'<a href="{line}">{line}</a>' if line.startswith("https://") else line for line in lines]
    return ('<p style="margin:0 0 16px 0;font-family:Arial, Helvetica, sans-serif;font-size:16px;line-height:1.5;'
            'color:#1D1D1D;">' + "<br>".join(lines) + "</p>")


def fields_for(draft: dict) -> dict:
    """The editor fields (email_editor) this draft makes: the text, plain HTML from it, and the photo under the first
 paragraph. The greeting and the STOP / unsubscribe footer are added on the way out, as for every campaign."""
    text = str(draft.get("text") or "").replace("\r\n", "\n").strip()
    blocks = [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()]
    parts = [_paragraph_html(b) for b in blocks]
    name = Path(str(draft.get("photo_name") or "")).name
    if name and draft.get("photo_b64"):
        img = (f'<p style="margin:0 0 16px 0;"><img src="{html_lib.escape(name, quote=True)}" alt="" width="560" '
               'height="373" style="display:block;width:100%;max-width:560px;height:auto;border:0;"></p>')
        parts.insert(1 if parts else 0, img)
    return {"subject": " ".join(str(draft.get("subject") or "").split()), "text": text,
            "html": "<html><body>" + "".join(parts) + "</body></html>", "button_text": "", "button_link": "",
            "image_name": name if draft.get("photo_b64") else "", "image_b64": str(draft.get("photo_b64") or ""),
            "image_required": bool(draft.get("photo_b64"))}


def content_for(draft: dict, when: date | datetime) -> dict:
    """The campaign content for this month (email_campaign shape), built through the normal loader."""
    import email_editor

    problems = draft_problems(draft)
    if problems:
        raise MonthlyError(problems[0])
    fields = fields_for(draft)
    try:
        return email_editor.build_content(fields, email_editor.image_bytes(fields), family=family_for(month_key(when)))
    except (campaign.CampaignError, email_editor.EditorError) as exc:
        raise MonthlyError(str(exc)) from exc


def preview(draft: dict, when: date | datetime) -> dict:
    """The email as a customer gets it (a made-up customer's name), for the page."""
    content = content_for(draft, when)
    copy = campaign.personalize(content, campaign.SAMPLE_PERSON["name"], campaign.SAMPLE_PERSON["email"],
                                campaign.sample_context(content.get("merge_context")))
    return {
        "subject": copy["subject"],
        "text": copy["text"],
        "html_screen": campaign._screen_html(copy),
        "images": campaign.preview_images(copy),
    }


# --- recipients ------------------------------------------------------------------------------------------------------

def recipients(customers: list, *, root: Optional[Path] = None) -> dict:
    """{"send": [{"name", "email"}], "skipped": {reason: n}, "count", "skipped_count"}. Reads only."""
    import lab_training

    lab = lab_training.training_board_on()
    stopped = outbox.unsubscribed_emails(root=root)
    exclude = followups.load_settings(root=root).get("exclude")
    send: list[dict] = []
    skipped: dict = {}
    seen: set[str] = set()

    def skip(reason: str) -> None:
        skipped[reason] = skipped.get(reason, 0) + 1

    for row in sorted((r for r in customers or [] if isinstance(r, dict)),
                      key=lambda r: str(r.get("name") or "").casefold()):
        name = " ".join(str(row.get("name") or "").split())
        if not name:
            continue
        if lab and not lab_training.person_on_training_board(name):
            skip(LAB_ONLY)
            continue
        email = outbox.clean_email(followups.one_person_email(str(row.get("email") or ""), name))
        if not email:
            skip(NO_EMAIL)
        elif email in stopped:
            skip(UNSUBSCRIBED)
        elif followups.excluded_person(name, exclude):
            skip(DO_NOT_FOLLOW)
        elif campaign._is_test_name(name) and not outbox.test_only():
            skip(TEST_CONTACT)
        elif email in seen:
            skip(SAME_EMAIL)
        else:
            seen.add(email)
            send.append({"name": name, "email": email})
    if lab:
        # The lab's own count of hidden real contacts is not shown: only training people are counted.
        skipped.pop(LAB_ONLY, None)
    return {"send": send, "skipped": skipped, "count": len(send), "skipped_count": sum(skipped.values())}


# --- the test gate ---------------------------------------------------------------------------------------------------

def tested(draft: dict, *, root: Optional[Path] = None) -> bool:
    """True when a test of exactly this draft went out (and nothing was changed since)."""
    test = load_state(root=root)["test"]
    return bool(test.get("digest")) and test.get("digest") == digest(draft)


def send_test(draft: dict, when: datetime, *, root: Optional[Path] = None, transport=None) -> dict:
    """ "Send a test to me": the email, [TEST], to the test inbox only, through the normal sender. When it goes out,
 "Send this month" opens for this exact draft. Returns {"sent", "message"}."""
    import email_editor

    content = content_for(draft, when)
    try:
        result = email_editor.send_test(content, now=when, root=root, transport=transport)
    except (email_editor.EditorError, outbox.EmailOutboxError) as exc:
        return {"sent": False, "message": str(exc)}
    summary = result.get("summary") or {}
    if not summary.get("sent") and summary.get("stopped") == "outside business hours":
        #say when it can go. (Whether a test to Ed may go any time is Ed's call; the rule is unchanged.)
        return {"sent": False, "message": f"The test did not go out: {hours_hint(when)} Send this month stays locked."}
    if not summary.get("sent"):
        why = summary.get("stopped") or ("the mail service did not confirm it" if summary.get("check") else
                                         "it did not go out")
        return {"sent": False, "message": f"The test did not go out: {outbox.mask_addresses(why)}. "
                                          "Send this month stays locked."}
    state = load_state(root=root)
    state["test"] = {"digest": digest(draft), "at": when.isoformat(timespec="seconds"), "month": month_key(when)}
    _save_state(state, root)
    return {"sent": True, "message": "Test sent to your inbox. Send this month is open for this email."}


def hours_hint(when: datetime) -> str:
    """ "Tests and sends go out Mon-Sat 9 AM-5 PM ET. Next: Mon Nov 23, 9:00 AM ET." """
    return f"Tests and sends go out {outbox.window_words()}. Next: {outbox.next_window_words(when)}."


def people_line(people: dict) -> tuple[str, str]:
    """: ("Goes to 7 people.", "7 more skipped: no valid email.") The count never includes the skipped ones."""
    count = int(people.get("count") or 0)
    goes = f"Goes to {count} {'person' if count == 1 else 'people'}."
    skipped = int(people.get("skipped_count") or 0)
    if not skipped:
        return goes, ""
    reasons = sorted((people.get("skipped") or {}).items(), key=lambda kv: (-kv[1], kv[0]))
    if len(reasons) == 1:
        why = reasons[0][0]
    else:
        why = ", ".join(f"{n} {reason}" for reason, n in reasons)
    return goes, f"{skipped} more skipped: {why}."


# --- sending ---------------------------------------------------------------------------------------------------------

def blocked(when: date | datetime, *, root: Optional[Path] = None) -> str:
    """Why this month cannot be sent (already sent this month), or ""."""
    rec = month_record(when, root=root)
    if rec:
        return sent_line(rec, when)
    return ""


def sent_line(rec: dict, when: date | datetime) -> str:
    started = datetime.fromisoformat(str(rec.get("started_at")))
    return (f"Sent {day_words(started)} to {int(rec.get('count') or 0)} "
            f"{'person' if int(rec.get('count') or 0) == 1 else 'people'}. "
            f"Next send opens {day_words(next_month_opens(started))}.")


def send_month(draft: dict, customers: list, *, seen_count: int, now: datetime, root: Optional[Path] = None,
               run_now=None) -> dict:
    """ "Send this month", after Yes: queue this month's email for everyone on the list, once.

 Refused (MonthlyError, nothing queued) when this month already went, when no test of exactly this draft went
 out, when the list changed since Ed saw its count, or by any guard of email_campaign.approve. The month's record
 is written before anything is queued, so a second press, a second tab or a crash can never send twice.
 ``run_now`` (the page passes email_outbox.run_locked) starts the first send run at once."""
    import app_users

    app_users.gate_real_as(MonthlyError)          #: sends to every real customer
    if not outbox.campaign_send_on():
        raise MonthlyError("Campaign sending is switched off on this computer.")
    done = blocked(now, root=root)
    if done:
        raise MonthlyError(f"This month's email already went. {done}")
    if not tested(draft, root=root):
        raise MonthlyError("Send a test to me first. Any change after the test needs a new test.")
    damaged = outbox.records_problem(root=root)
    if damaged:
        raise MonthlyError(damaged[0].upper() + damaged[1:] + ".")
    people = recipients(customers, root=root)
    if not people["send"]:
        raise MonthlyError("No one is on the list.")
    if people["count"] != int(seen_count):
        raise MonthlyError(f"The list changed since you looked ({people['count']} people now). Check it and send "
                           "again.")
    content = content_for(draft, now)
    key = month_key(now)
    state = load_state(root=root)
    if key in state["months"]:                                   # read again right before it is written
        raise MonthlyError(f"This month's email already went. {sent_line(state['months'][key], now)}")
    state["months"][key] = {"status": SENDING, "started_at": now.isoformat(timespec="seconds"),
                            "count": people["count"], "skipped": people["skipped_count"],
                            "campaign_id": content["campaign_id"], "subject": content["subject"],
                            # what went, so next month can start from it ("Last month's email")
                            "text": str(draft.get("text") or "").strip(), "photo_name": draft.get("photo_name") or "",
                            "photo_b64": draft.get("photo_b64") or ""}
    _save_state(state, root)
    try:
        result = campaign.approve(content, {"send": people["send"], "counts": {}}, approved_count=people["count"],
                                  now=now, root=root, customers=customers,
                                  confirmed=campaign.approval_token(content, people["send"]))
    except (campaign.CampaignError, outbox.EmailOutboxError) as exc:
        state = load_state(root=root)
        state["months"].pop(key, None)                           # nothing was queued: the month is still open
        _save_state(state, root)
        raise MonthlyError(str(exc)) from exc
    state = load_state(root=root)
    state["months"][key]["queued"] = int(result.get("queued") or 0)
    _save_state(state, root)
    if run_now is not None:
        try:
            run_now()
        except Exception:
            pass                                                  # the timer's next pass sends them
    return {"queued": int(result.get("queued") or 0), "count": people["count"], "month": key}


def _rows(campaign_id: str, root: Optional[Path]) -> list[dict]:
    family = campaign.campaign_family(campaign_id)
    return [r for r in outbox.load_outbox(root=root)
            if not r.get("test_send") and campaign.campaign_family(r.get("campaign_id")) == family]


def results(rec: dict, *, root: Optional[Path] = None) -> dict:
    """{"sent", "bounced", "unsubscribed", "waiting", "stopped", "not_sent"} for one month's send."""
    rows = _rows(str(rec.get("campaign_id") or ""), root)
    latest = outbox.status_by_id(root=root)
    out = {"sent": 0, "bounced": 0, "unsubscribed": 0, "waiting": 0, "cancelled": 0, "not_sent": 0}
    for row in rows:
        status = str((latest.get(str(row.get("id") or "")) or {}).get("status") or "")
        if status == outbox.SENT:
            out["sent"] += 1
        elif status == outbox.FAILED:
            out["bounced"] += 1
        elif status == outbox.CANCELLED:
            out["cancelled"] += 1
        elif status in (outbox.SKIPPED, outbox.CHECK, outbox.SENDING):
            out["not_sent"] += 1
        else:
            out["waiting"] += 1
    started = str(rec.get("started_at") or "")
    to = {outbox.clean_email(r.get("to")) for r in rows}
    import json

    path = outbox.system_path(outbox.UNSUB_FILE, root)
    if path is not None and path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and str(row.get("at") or "") >= started and \
                    outbox.clean_email(row.get("email")) in to:
                out["unsubscribed"] += 1
    return out


def refresh(when: date | datetime, *, root: Optional[Path] = None) -> dict:
    """This month's record, marked sent once nothing is left waiting."""
    state = load_state(root=root)
    key = month_key(when)
    rec = state["months"].get(key)
    if not rec:
        return {}
    counts = results(rec, root=root)
    if rec.get("status") == SENDING and counts["waiting"] == 0:
        rec["status"] = SENT
        rec["finished_at"] = datetime.now().isoformat(timespec="seconds")
        _save_state(state, root)
    return {**rec, **counts}


def stop(when: datetime, *, root: Optional[Path] = None) -> int:
    """STOP: every email of this month that has not gone out is cancelled (never sent). Returns how many."""
    import app_users

    app_users.gate_as("send_settings", MonthlyError)          #: STOP the monthly send
    state = load_state(root=root)
    key = month_key(when)
    rec = state["months"].get(key)
    if not rec:
        raise MonthlyError("Nothing is sending this month.")
    waiting = {str(r.get("id") or "") for r in outbox.pending(root=root)}
    stopped = 0
    for row in _rows(str(rec.get("campaign_id") or ""), root):
        key_id = str(row.get("id") or "")
        if key_id in waiting:
            try:
                outbox.cancel(key_id, "stopped: STOP on the monthly email", now=when, root=root)
                stopped += 1
            except outbox.EmailOutboxError:
                pass
    rec["status"] = STOPPED
    rec["stopped_at"] = when.isoformat(timespec="seconds")
    _save_state(state, root)
    return stopped
