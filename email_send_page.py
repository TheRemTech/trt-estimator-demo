""" screens: "Approve and queue" on a follow-up draft, "Queue campaign", the send history, and the sent-log
read-back.

Everything here is off unless its switch is on (TRT_FOLLOWUP_SEND / TRT_CAMPAIGN_SEND). "Approve and queue" and
"Queue campaign" only put emails in the outbox. The sender (email_outbox.run_once, on a timer) sends them inside the
caps. The one button that sends is "Send this one now" on a Queued row of the history: it runs the sender for that
one id, with every send rule (switches, test-only rewrite, business hours, caps, open Checks, do-not-follow).
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from datetime import date, datetime, time, timedelta
from typing import Optional

import email_campaign as campaign
import email_editor
import email_outbox as outbox
import followups
import pii_mask

def _wkey(value: object) -> str:
    """A widget-key suffix from an item id, not a list place."""
    raw = str(value or "")
    return re.sub(r"[^a-z0-9]+", "-", raw.casefold()).strip("-")[:32] + "-" + hashlib.sha256(raw.encode()).hexdigest()[:8]


def people(n: int) -> str:
    """: "1 person", "2 people"."""
    return f"{n} person" if n == 1 else f"{n} people"


def on_screen(name: str, email: str) -> bool:
    """: may this person show on this screen? With the training board off, everyone. With it on, training-board
 people (TEST and the example cast) and anyone whose email is on TRT_EMAIL_TEST_TO, the picker's own rule."""
    import lab_training

    if not lab_training.training_board_on():
        return True
    return lab_training.person_on_training_board(name) or (bool(email) and email in set(outbox.test_addresses()))


_STATE_WORDS = {
    "Queued": "Queued. It goes out on the next send run in business hours.",
    outbox.SCHEDULED: "Scheduled. It goes out at its time on the next send run in business hours.",
    outbox.SENT: "Sent",
    outbox.FAILED: "Failed. It did not go out and it will not be retried.",
    outbox.CHECK: "Check. It may or may not have gone out. It will not be retried.",
    outbox.SKIPPED: "Not sent",
    outbox.CANCELLED: "Cancelled. It will not be sent.",
}


def test_banner(st) -> None:
    if outbox.test_only():
        addrs = outbox.test_addresses()
        if addrs:
            import pii_mask

            #the test inbox is shown masked ("e•••@example.com"), never in full.
            st.warning("Test only: every email goes to " + ", ".join(pii_mask.mask_email(a) or a for a in addrs)
                       + " with [TEST] in the subject. No customer gets one.")
        else:
            st.warning("Test only is on and no test address is set, so nothing will send.")


def damaged_banner(st) -> bool:
    """Pre-live smoke finding 6: a record the sender must read in full (the sent log, the unsubscribe list) has a
 line it cannot read. Sending is paused, and the page says so in red until the file is put right."""
    problem = outbox.records_problem()
    if problem:
        st.error(problem[0].upper() + problem[1:] + ". Do not delete the line: it may be the record of an email "
                 "that already went. See docs/EMAIL-SEND.md, \"A damaged record\".")
    return bool(problem)


def checks_card(st) -> None:
    """Emails waiting on Ed's check. While one is open the sender sends nothing."""
    try:
        waiting = outbox.open_checks()
    except outbox.EmailOutboxError as exc:
        st.error(str(exc))
        return
    if not waiting:
        return
    st.error(f"{len(waiting)} email{'s' if len(waiting) != 1 else ''} need your check. Sending is stopped until "
             "you clear them. Look in the mail account's sent list, then clear each one. They are never resent.")
    # b3a2bee review: on the training board a hidden customer's Check is counted, not listed.
    listed = [row for row in waiting if on_screen(str(row.get("customer_name") or ""), outbox.clean_email(row.get("to")))]
    hidden = len(waiting) - len(listed)
    if hidden:
        st.caption(f"{hidden} of them {'is' if hidden == 1 else 'are'} for customers hidden by the training board "
                   "and not listed here. Clear those with the training board off.")
    for row in listed:
        index = _wkey(row.get("id"))
        who = str(row.get("customer_name") or "")
        with st.container(border=True, key=f"em_check_{index}"):
            st.markdown(f"**{who or row.get('id')}**")
            st.caption(f"{row.get('type')} · {str(row.get('at') or '')[:16]} · {row.get('detail') or 'no result recorded'}")
            note = st.text_input("What you found (optional)", key=f"em_check_note_{index}")
            if st.button("I checked this one", key=f"em_check_clear_{index}", width="stretch"):
                try:
                    outbox.clear_check(str(row.get("id") or ""), note)
                except outbox.EmailOutboxError as exc:
                    st.error(str(exc))
                else:
                    st.session_state["fu_flash"] = "Cleared. Sending can run again."
                    st.rerun()


def followup_approve_mode(item: dict) -> str:
    """Which approve button a draft card shows. "plain": the old Approve (sending is switched off).
 "queue": "Approve and queue", which puts the note in the outbox. "copy": "Approve to copy", because there is no
 single valid email to queue to."""
    if not outbox.followup_send_on():
        return "plain"
    to = outbox.clean_email(followups.one_person_email(
        str(item.get("customer_email") or ""), str(item.get("customer_name") or "")))
    return "queue" if to else "copy"


def followup_entry_id(item: dict) -> str:
    return f"{outbox.TYPE_FOLLOWUP}:{str(item.get('id') or '').strip()}"


def draft_preview(st, index: object, item: dict, subject: str, message: str, mode: str) -> dict:
    """The main view of a draft card ( / ): who it goes to (masked), the subject and body as they will
 go out, a [TEST] marker in test-only mode, and the status and short item id once it is queued.

 Returns the outbox status view ({"state":...}; empty state when it is not queued).
 """
    to = outbox.clean_email(followups.one_person_email(
        str(item.get("customer_email") or ""), str(item.get("customer_name") or "")))
    tagged = mode == "queue" and outbox.test_only()
    if mode == "plain":
        body = str(message or "").strip()            # sending is off: this is the note Ed copies
    else:
        body = outbox.followup_entry({**item}, {"subject": subject, "copy": message})["text"]
    view = {"state": "", "on": "", "detail": "", "cleared": False}
    if mode == "queue":
        try:
            view = outbox.status_view(followup_entry_id(item))
        except outbox.EmailOutboxError as exc:
            st.error(str(exc))
    with st.container(border=True, key=f"fu_prev_{index}"):
        if to:
            st.markdown(f"**To:** {pii_mask.mask_email(to)}")
        else:
            st.markdown("**To:** no single valid email on file. This note can be copied; it cannot be queued or sent.")
        st.markdown(f"**Subject:** {outbox.subject_as_sent(subject, tagged)}")
        if tagged:
            st.caption("[TEST] Test only: this goes to the test inbox with [TEST] in the subject, not to the "
                       "customer.")
        st.text(body)
        if view["state"]:
            words = _STATE_WORDS.get(view["state"], view["state"])
            when = f" {view['on']}" if view["on"] and view["state"] == outbox.SENT else ""
            detail = f" ({view['detail']})" if view["detail"] and view["state"] != outbox.SENT else ""
            (st.success if view["state"] == outbox.SENT
             else st.info if view["state"] in ("Queued", outbox.SCHEDULED) else st.warning)(
                f"{words}{when}{detail}")
            st.caption("Item id (for --id):")
            st.code(followup_entry_id(item), language=None)
    return view


def followup_send_block(st, index: object, item: dict, subject: str, message: str, problems: list,
                        view: Optional[dict] = None) -> None:
    """Under the preview: the "Approve and queue" button, only while the note is not queued yet. Sends nothing."""
    if not outbox.followup_send_on():
        return
    if view is None:
        try:
            view = outbox.status_view(followup_entry_id(item))
        except outbox.EmailOutboxError as exc:
            st.error(str(exc))
            return
    if view.get("state"):
        return
    to = outbox.clean_email(followups.one_person_email(
        str(item.get("customer_email") or ""), str(item.get("customer_name") or "")))
    if not to:
        return
    #a deliberate step before anything is queued. The tick is keyed to this note's subject and text, so an
    # edit is a new, unticked box.
    sure = st.checkbox("I have read this note. Queue it.", key=f"fu_send_sure_{index}_{_short_key(subject, message)}")
    if st.button("Approve and queue", key=f"fu_send_go_{index}", type="primary", width="stretch",
                 disabled=bool(problems) or not sure):
        try:
            result = outbox.approve_and_send_followup(
                {**item, "subject": subject, "message": message}, today=date.today())
        except (followups.FollowupDraftError, outbox.EmailOutboxError) as exc:
            st.error(str(exc))
        except Exception as exc:
            st.error(str(exc))
        else:
            st.session_state["fu_flash"] = (
                "Approved and queued. It goes out on the next send run in business hours, or use Send this one "
                "now in Email history." if result["queued"] else f"Approved, not queued: {result['reason']}.")
            st.rerun()


def _customers() -> list:
    import customer_store

    return customer_store.load_customers()


def unsubscribe_card(st) -> None:
    with st.expander("Someone replied STOP", expanded=False):
        email = st.text_input("Their email address", key="em_unsub_email")
        if st.button("Stop emails to this address", key="em_unsub_go", width="stretch"):
            try:
                names = campaign.names_for_email(email, _customers())
                done = outbox.unsubscribe(email, names=names)
            except (outbox.EmailOutboxError, followups.FollowupDraftError) as exc:
                st.error(str(exc))
            except Exception as exc:
                st.error(str(exc))
            else:
                added = ", ".join(done["added_to_do_not_follow"]) or "no new names"
                st.session_state["fu_flash"] = (f"{pii_mask.mask_email(done['email'])} will not get another email. "
                                                f"Do-not-follow: {added}.")
                st.rerun()


FIRST_JOB_DAY = date(2015, 1, 1)


def _filter_controls(st, customers: list) -> dict:
    """Job type, town, last job date and tag ( session 2). Blank controls do not filter."""
    import customer_store

    with st.expander("Who gets it: filters", expanded=False):
        kinds = st.multiselect("Job type", list(customer_store.JOB_TYPES), key="em_f_kinds")
        town = st.text_input("Town", key="em_f_town", help="Read from the address: the town after the street.")
        #bounded dates (2015 to today), empty to start, so junk years cannot be typed or picked.
        low, high = FIRST_JOB_DAY, date.today()
        left, right = st.columns(2)
        with left:
            since = st.date_input("Last job on or after", value=None, min_value=low, max_value=high, key="em_f_since")
        with right:
            until = st.date_input("Last job on or before", value=None, min_value=low, max_value=high,
                                  key="em_f_until")
        options = campaign.all_tags(customers)
        tags = st.multiselect("Tag", options, key="em_f_tags", disabled=not options)
        if not options:
            
            st.caption("Tag is off: no customer here has a tag yet. Tags are set on the customer record.")
    return {"job_types": kinds, "town": town, "since": since.isoformat() if since else "",
            "until": until.isoformat() if until else "", "tags": tags}


# --- scheduling ( session 7) ------------------------------------------------------------------------------------

WHEN_NOW = "As soon as the send window allows"
WHEN_LATER = "At a date and time (ET)"


def _now() -> datetime:
    """The page's clock (the sender's own module clock, so a test can hold it still)."""
    return outbox.datetime.now()


def future_time_picker(st, prefix: str) -> tuple[datetime, str]:
    """Pick a future Eastern date and time: (picked time, a reason it cannot be used or "").

 The note under the picker says exactly when it will go: a pick outside the send window shows the picked time and
 the time it moves to. Times are Eastern (America/New_York)."""
    now = outbox._eastern(_now())
    left, right = st.columns(2)
    with left:
        day = st.date_input("Date (ET)", value=(now + timedelta(days=1)).date(), key=f"{prefix}_date")
    with right:
        hour = st.time_input("Time (ET)", value=time(9, 0), step=900, key=f"{prefix}_time")
    picked = datetime.combine(day, hour)
    try:
        plan = outbox.schedule_time(picked, now)
    except outbox.EmailOutboxError as exc:
        st.warning(str(exc))
        return picked, str(exc)
    if plan["snapped"]:
        st.info(plan["note"])
    else:
        st.caption(plan["note"])
    return picked, ""


def schedule_picker(st, prefix: str) -> tuple[Optional[datetime], str]:
    """When to send: (picked time or None for as soon as allowed, a reason it cannot be used or "").

 The note under the picker says exactly when it will go: a pick outside the send window shows the picked time and
 the time it moves to. Times are Eastern (America/New_York)."""
    mode = st.radio("When", [WHEN_NOW, WHEN_LATER], key=f"{prefix}_when", horizontal=True)
    if mode != WHEN_LATER:
        return None, ""
    return future_time_picker(st, prefix)


def scheduled_card(st) -> None:
    """Scheduled emails, soonest first: who, the subject and when, with Cancel and Reschedule. Names only."""
    try:
        rows = outbox.scheduled(now=_now())
    except outbox.EmailOutboxError as exc:
        st.error(str(exc))
        return
    waiting = {str(r.get("id") or ""): r for r in outbox.pending()}
    rows = [r for r in rows if on_screen(r["customer_name"], outbox.clean_email(waiting.get(r["id"], {}).get("to")))]
    if rows:
        held_banner(st, rows)
    #the section is always there (it was only drawn when something was scheduled), with the mail plan line.
    with st.expander(f"Scheduled emails ({len(rows)})", expanded=False, key="em_sched_open", on_change="rerun"):
        st.caption(plan_line(_now()))
        if not rows:
            st.caption("Nothing is scheduled.")
            return
        st.caption("Each goes out at its time on the next send run, inside the send window and the daily cap, "
                   "with every send rule. Cancelled and rescheduled emails stay in Email history.")
        for line in daily_cap_lines(_now()):
            st.caption(line)
        for row in rows:
            index = _wkey(row["id"])
            with st.container(border=True, key=f"em_sched_{index}"):
                st.markdown(f"**{row['customer_name'] or 'No name'}** · {row['words']}"
                            + (" · rescheduled" if row["rescheduled"] else ""))
                if row["subject"]:
                    st.caption(f"Subject: {row['subject']}")
                if row["note"]:
                    st.caption(row["note"])
                picked, why = schedule_picker(st, f"em_sched_{index}")
                left, right = st.columns(2)
                with left:
                    if st.button("Reschedule", key=f"em_sched_move_{index}", width="stretch",
                                 disabled=picked is None or bool(why)):
                        try:
                            plan = outbox.reschedule(row["id"], picked, now=_now())
                        except outbox.EmailOutboxError as exc:
                            st.error(str(exc))
                        else:
                            st.session_state["fu_flash"] = f"{row['customer_name'] or 'That email'}: {plan['note']}"
                            st.rerun()
                with right:
                    if st.button("Cancel this one", key=f"em_sched_cancel_{index}", width="stretch"):
                        try:
                            outbox.cancel(row["id"], "cancelled before its scheduled time", now=_now())
                        except outbox.EmailOutboxError as exc:
                            st.error(str(exc))
                        else:
                            st.session_state["fu_flash"] = (f"{row['customer_name'] or 'That email'}: cancelled. "
                                                            "It stays in Email history.")
                            st.rerun()


_KIND_PLURAL = {outbox.TYPE_CAMPAIGN: "campaign emails", outbox.TYPE_FOLLOWUP: "follow-ups"}


def plan_line(now: datetime) -> str:
    """The mail plan for this month, on the campaign card and the Scheduled list: sent so far, still scheduled this
 month, and the plan's limits (SMTP2GO's free plan: 1,000 a month, 200 a day, 25 an hour until the sender domain
 is verified)."""
    limits = outbox.plan_limits()
    current = outbox._eastern(now)
    used = outbox.used_counts(current)["month_all"]
    later = sum(1 for r in outbox.scheduled(now=current)
                if (r["send_at"].year, r["send_at"].month) == (current.year, current.month))
    month = f"{limits['monthly']:,}" if limits["monthly"] else "no limit"
    day = f"{limits['daily']:,} a day" if limits["daily"] else "no daily limit"
    hour = (f"up to {limits['hourly']} an hour ({max(0, limits['hourly'] - outbox.hourly_headroom())} for campaigns)"
            if limits["hourly"] else "no hourly limit")
    return (f"Mail plan this month: {used:,} sent, {later:,} more scheduled; limit {month} a month, {day}, {hour}.")


def daily_cap_lines(now: datetime) -> list:
    """Session 8: the daily send cap against what is scheduled each day."""
    lines = []
    for day in outbox.daily_plan(now=now):
        kind = _KIND_PLURAL.get(day["kind"], f"{day['kind']} emails")
        line = f"{day['words']}: {day['count']} {kind} scheduled; daily cap {day['cap']}."
        if day["waits"]:
            line += (f" {day['waits']} go on the next business day"
                     f"{'s' if day['waits'] > day['cap'] else ''} because of the cap.")
        lines.append(line)
    return lines


def held_banner(st, rows: Optional[list] = None) -> bool:
    """Session 8: while sending is switched off or paused, the scheduled emails that will not go, by name and time.
 Returns True when it showed."""
    try:
        rows = rows if rows is not None else outbox.scheduled(now=_now())
    except outbox.EmailOutboxError:
        return False
    waiting = {str(r.get("id") or ""): r for r in outbox.pending()}
    rows = [r for r in rows if on_screen(r["customer_name"], outbox.clean_email(waiting.get(r["id"], {}).get("to")))]
    held = []
    reasons: list = []
    for row in rows:
        why = outbox.hold_reasons(row["type"])
        if why:
            held.append(row)
            reasons.extend(r for r in why if r not in reasons)
    if not held:
        return False
    names = "; ".join(f"{r['customer_name'] or 'No name'} ({r['words']})" for r in held[:20])
    more = f"; and {len(held) - 20} more" if len(held) > 20 else ""
    st.warning(f"Scheduled but not going while {' and '.join(reasons)}: {names}{more}. They stay scheduled and go at "
               "their time once this clears; nothing is sent while it lasts.")
    return True


_NOT_QUEUEABLE = "Not queueable: "
_TOKEN_FOR = re.compile(r"\{\{\s*\w+\s*\}\} for ([^:]+): ")


def _strip_prefix(problem: object) -> str:
    text = str(problem or "")
    return text[len(_NOT_QUEUEABLE):] if text.startswith(_NOT_QUEUEABLE) else text


def _plain_problem(problem: object) -> str:
    """: a queue error for the card, in words: no doubled "Not queueable:" and no raw {{field}}
 ("{{estimate_number}} for Pat Sample: no estimate number on the record" -> "Pat Sample: no estimate number on
 the record")."""
    return _TOKEN_FOR.sub(r"\1: ", _strip_prefix(problem))


def _short_key(*parts: object) -> str:
    """A short, stable widget-key suffix for what a tick approves."""
    return hashlib.sha256(json.dumps([str(p) for p in parts]).encode("utf-8")).hexdigest()[:12]


def _note_campaign_tick(st, key: str, token: str) -> None:
    """The campaign tick was just changed: keep what it approved (the copy and the exact list), or nothing."""
    st.session_state["_em_campaign_approved"] = {"key": key, "token": token} if st.session_state.get(key) else {}


def _ticked_approval(state, key: str) -> str:
    """The approval given when this tick was ticked, or "" (a tick for another list or copy is not this one)."""
    kept = state.get("_em_campaign_approved") or {}
    return str(kept.get("token") or "") if kept.get("key") == key else ""


def _scheduled_words(result: dict) -> str:
    plan = result.get("schedule")
    return f" {plan['note']}" if plan else ""


SAVED_CAMPAIGN = "saved campaign"
_KEPT_PICKS = ("em_src", "em_src_invoice", "em_src_estimate")
SAMPLE_CHOICE = "Sample person"
NOBODY_LEFT = "Nobody is left to queue: everyone on this list is already queued, sent or left out."


def _estimate_choices() -> dict:
    """: saved estimates to pick for an estimate follow-up, {label: record}, read only. On the lab only TEST
 customers' estimates (saved TEST estimates included); live lists every saved estimate with a quote number."""
    import lab_training
    import saved_estimates

    lab = lab_training.training_board_on()
    try:
        rows = saved_estimates.list_estimates(include_test=lab)
    except Exception:
        return {}
    out: dict = {}
    for rec in rows:
        number = str(rec.get("quote_number") or "").strip()
        who = " ".join(str(rec.get("customer_name") or "").split())
        if rec.get("total") in (None, "") or (lab and not campaign._is_test_name(who)):
            continue
        # Session 8: an estimate gets its quote number only when it is invoiced, so most open estimates have none.
        # They are listed too: {{estimate_total}} fills; {{estimate_number}} stays a missing (blocking) field.
        record = {k: rec.get(k) for k in ("quote_number", "total", "customer_name", "customer_address", "job_key")}
        work = str(rec.get("work") or rec.get("label") or "").strip()
        label = f"Estimate {number or '(no number yet)'} · {who or 'no name'}" + (f" · {work}" if work else "")
        out[label] = record
    return out


def _remember_in_address(st, name: str, value: str) -> None:
    """: keep one card pick in the page address so a reload (F5) comes back to it. Only template keys and
 record numbers, never a name or an address."""
    try:
        if value:
            if st.query_params.get(name) != value:
                st.query_params[name] = value
        elif name in st.query_params:
            del st.query_params[name]
    except Exception:
        pass


def _follow_editor(st, card_key: str, editor_key: str, options) -> None:
    """: a record picked in the editor's preview picker ("Estimate for the preview", "Invoice for the
 preview") becomes the card's pick too, so the list, Sample for and the count follow it. Only a new editor pick
 moves the card; the card's own picks still move the editor (as before)."""
    picked = st.session_state.get(editor_key)
    if picked in options and picked != st.session_state.get(f"_seen_{editor_key}"):
        st.session_state[card_key] = picked
    st.session_state[f"_seen_{editor_key}"] = picked


def _card_source(st, saved: dict, invoices: list) -> tuple:
    """ session 8: what the campaign card queues or schedules: the saved campaign (as before), the past-due
 built from a picked invoice record, or any template with a saved editor version. Returns (content, source key;
 "" for the saved campaign), or (None, key) when a past-due has no invoice picked yet."""
    import email_templates

    choices = {f"Saved campaign: {saved['subject']}": ""}
    choices.update({label: key for label, key in email_templates.card_sources()})
    #the Campaign pick (and its invoice or estimate) lasts for the session. Streamlit drops a widget's value
    # while another page is shown, so a plain copy puts it back. A tick is never kept.
    for widget in _KEPT_PICKS:
        if widget not in st.session_state and f"_keep_{widget}" in st.session_state:
            st.session_state[widget] = st.session_state[f"_keep_{widget}"]
    #a reload (F5) is a new session; the pick comes back from the address (?camp=past_due&inv=1003). Ticks
    # are never kept, here or anywhere.
    if "em_src" not in st.session_state:
        wanted = str(st.query_params.get("camp") or "")
        hit = next((label for label, k in choices.items() if (k or "saved") == wanted), None)
        if hit:
            st.session_state["em_src"] = hit
    if st.session_state.get("em_src") not in choices:
        st.session_state["em_src"] = next(iter(choices))
    pick = st.selectbox("Campaign", list(choices), key="em_src", filter_mode=None,
                        help="What Queue campaign, Schedule and Just one person use. A template goes out exactly as "
                             "its saved editor version reads, with every guard.")
    key = choices[pick]
    st.session_state["_keep_em_src"] = pick
    #the address holds this page and this campaign's own picks only (a reload comes back to Follow-ups); an
    # invoice or estimate that belongs to another campaign is dropped.
    _remember_in_address(st, "page", "Follow-ups")
    _remember_in_address(st, "camp", key or "saved")
    if key != "past_due":
        _remember_in_address(st, "inv", "")
    if key != "followup":
        _remember_in_address(st, "est", "")
    # 7b (session 8 retest): the editor follows the card. When the Campaign choice changes, "Edit this campaign"
    # opens on the same thing (its current saved version, else the built-in text), not on whatever it showed before.
    # The first draw leaves the editor on the test email: only a change of Campaign moves it.
    last = st.session_state.get("_em_src_last")
    st.session_state["_em_src_last"] = pick
    if last is not None and last != pick:
        #back on the saved campaign the editor returns to the safe test email.
        st.session_state["em_ed_template"] = email_templates.TEMPLATES[key or "scratch_test"]
    if not key:
        return saved, ""
    invoice = None
    estimate = None
    if key == "followup":
        estimates = _estimate_choices()
        if "em_src_estimate" not in st.session_state and st.query_params.get("est"):
            wanted = f"Estimate {st.query_params.get('est')} ·"
            st.session_state["em_src_estimate"] = next((label for label in estimates if label.startswith(wanted)),
                                                       None)
        _follow_editor(st, "em_src_estimate", "em_ed_estimate", estimates)
        if st.session_state.get("em_src_estimate") not in estimates:
            st.session_state.pop("em_src_estimate", None)
        #its own label, so it is never mistaken for the editor's preview picker.
        chosen = st.selectbox("Estimate to send", list(estimates), key="em_src_estimate", index=None,
                              placeholder="Pick a saved estimate (optional)", filter_mode=None,
                              help="Fills {{estimate_number}} and {{estimate_total}} for that estimate's customer only.")
        st.session_state["_keep_em_src_estimate"] = chosen
        _remember_in_address(st, "est", str((estimates.get(chosen) or {}).get("quote_number") or "") if chosen else "")
        if chosen and st.session_state.get("_em_src_estimate_last") != chosen:
            st.session_state["_em_src_estimate_last"] = chosen
            st.session_state["em_ed_estimate"] = chosen         # the editor uses the same estimate
            st.session_state["_seen_em_ed_estimate"] = chosen
        estimate = estimates.get(chosen) if chosen else None
    if key == "past_due":
        open_rows = [r for r in invoices
                     if str(r.get("status") or "").casefold() == "open" and r.get("number") not in (None, "")]
        names = {f"Invoice {r.get('number')} · {r.get('work') or r.get('job_key') or ''}".strip(" ·"): r
                 for r in open_rows}
        if "em_src_invoice" not in st.session_state and st.query_params.get("inv"):
            wanted = f"Invoice {st.query_params.get('inv')}"
            st.session_state["em_src_invoice"] = next(
                (label for label in names if label == wanted or label.startswith(wanted + " ·")), None)
        _follow_editor(st, "em_src_invoice", "em_ed_invoice", names)
        if st.session_state.get("em_src_invoice") not in names:
            st.session_state.pop("em_src_invoice", None)
        chosen = st.selectbox("Invoice to send", list(names), key="em_src_invoice", index=None,
                              placeholder="Pick an open invoice", filter_mode=None)
        st.session_state["_keep_em_src_invoice"] = chosen
        _remember_in_address(st, "inv", str((names.get(chosen) or {}).get("number") or "") if chosen else "")
        if not chosen:
            st.caption("Pick the invoice. The amount and the date come from the invoice record, read only.")
            return None, key
        if st.session_state.get("_em_src_invoice_last") != chosen:
            st.session_state["_em_src_invoice_last"] = chosen
            st.session_state["em_ed_invoice"] = chosen          # the editor's past-due uses the same invoice
            st.session_state["_seen_em_ed_invoice"] = chosen
        invoice = names[chosen]
    return email_templates.content_for(key, invoice=invoice, estimate=estimate), key


def _person_label(person: dict) -> str:
    bits = [person["name"], person.get("job_type") or "", person.get("town") or "",
            f"last job {person['last_job']}" if person.get("last_job") else ""]
    return " · ".join(b for b in bits if b)


def _template_source(st, content: dict) -> tuple[dict, str, str]:
    """ session 5: what the editor starts from. (fields, family to save under, a key for the loaded source)."""
    import email_templates

    #the editor opens on the scratch test email, so trying the editor never changes a real campaign.
    labels = {email_templates.TEMPLATES["scratch_test"]: "scratch_test", "This campaign": ""}
    labels.update({label: key for key, label in email_templates.TEMPLATES.items() if key != "scratch_test"})
    if st.session_state.get("em_ed_template") not in labels:
        st.session_state["em_ed_template"] = email_templates.TEMPLATES["scratch_test"]
    pick = st.selectbox("Start from", list(labels), key="em_ed_template", filter_mode=None)
    key = labels[pick]
    if not key:
        return email_editor.fields_from_content(content), content["family"], content["campaign_id"]
    invoice = None
    if key == "past_due":
        open_rows = [r for r in followups._invoice_rows(None)
                     if str(r.get("status") or "").casefold() == "open" and r.get("number") not in (None, "")]
        names = {f"Invoice {r.get('number')} · {r.get('work') or r.get('job_key') or ''}".strip(" ·"): r
                 for r in open_rows}
        chosen = st.selectbox("Invoice for the preview", list(names), key="em_ed_invoice", index=None,
                              placeholder="Pick an open invoice", filter_mode=None)
        invoice = names.get(chosen) if chosen else None
        st.caption("The amount and the date come from the invoice record, read only. Nothing is made up.")
        if invoice is not None:
            facts = email_templates.invoice_facts(invoice)
            st.caption(f"On the record: invoice {facts['number']}, dated {facts['date'] or 'no date'}, open "
                       + (f"${facts['amount']:,.2f}" if facts["amount"] is not None else "amount not on the record"))
    estimate = None
    if key == "followup":
        estimates = _estimate_choices()
        if st.session_state.get("em_ed_estimate") not in estimates:
            st.session_state.pop("em_ed_estimate", None)
        chosen_est = st.selectbox("Estimate for the preview", list(estimates), key="em_ed_estimate", index=None,
                                  placeholder="Pick a saved estimate (optional)", filter_mode=None)
        estimate = estimates.get(chosen_est) if chosen_est else None
    try:
        fields = email_templates.load_fields(key, invoice=invoice)
        if estimate:
            fields["merge_context"] = {"customer": {}, **dict(fields.get("merge_context") or {}),
                                       "estimate": dict(estimate)}
    except Exception as exc:
        st.error(str(exc))
        fields = email_editor.fields_from_content(content)
        return fields, content["family"], content["campaign_id"]
    source = f"template:{key}:{(invoice or {}).get('number', '')}:{(estimate or {}).get('quote_number', '')}"
    return fields, email_templates.family(key), source


def checked_upload(upload) -> tuple:
    """: the picture Streamlit's uploader handed over, checked on its own bytes. (upload, "") when it can be
 used; (None, message) when it is over 2 MB, so the picture that was there is kept and the page says why."""
    if upload is None:
        return None, ""
    size = len(upload.getvalue())
    if size > campaign.MAX_IMAGE_BYTES:
        return None, (f"Image too big (max 2 MB): {upload.name} is {size / 1_000_000:.1f} MB. "
                      "The current picture is kept.")
    return upload, ""


def _editor_fields(st, content: dict) -> dict:
    """The editor's widgets. They start from the campaign on screen (or a template) and reset when the source
 changes."""
    base, family, source = _template_source(st, content)
    base["family"] = family
    if st.session_state.get("em_ed_for") != source:
        st.session_state["em_ed_for"] = source
        for key in ("subject", "text", "html", "button_text", "button_link"):
            st.session_state[f"em_ed_{key}"] = base[key]
    fields = dict(base)
    fields["subject"] = st.text_input("Subject", key="em_ed_subject")
    fields["text"] = st.text_area("Plain-text body", key="em_ed_text", height=200,
                                  help="{{first_name}} is filled in for each person.")
    fields["html"] = st.text_area("HTML body", key="em_ed_html", height=220)
    left, right = st.columns(2)
    with left:
        fields["button_text"] = st.text_input("Button text (optional)", key="em_ed_button_text")
    with right:
        fields["button_link"] = st.text_input("Button link (https)", key="em_ed_button_link")
    upload = st.file_uploader("New picture (optional; .png, .jpg or .gif, under 2 MB)", type=["png", "jpg", "jpeg", "gif"],
                              key="em_ed_image")
    upload, too_big = checked_upload(upload)
    if too_big:
        st.error(too_big)
    if upload is not None:
        data = upload.getvalue()
        old = fields["image_name"]
        fields["image_name"] = upload.name
        fields["image_b64"] = base64.b64encode(data).decode("ascii")
        fields["image_required"] = True
        if old and old != upload.name:
            fields["html"] = fields["html"].replace(old, upload.name)
    st.caption(f"Picture: {fields['image_name'] or 'none'}")
    return fields


def _insert_token(where: str) -> None:
    import streamlit as st

    import email_merge

    label = st.session_state.get("em_ed_token")
    tok = dict(email_merge.picker_choices()).get(label)
    if not tok:
        return
    if where == "subject":
        st.session_state["em_ed_subject"] = f"{st.session_state.get('em_ed_subject') or ''} {tok}".strip()
        return
    st.session_state["em_ed_text"] = f"{st.session_state.get('em_ed_text') or ''}\n{tok}".strip("\n")
    page = str(st.session_state.get("em_ed_html") or "")
    end = page.rfind("</p>")
    st.session_state["em_ed_html"] = page[:end] + f" {tok}" + page[end:] if end >= 0 else page + f"<p>{tok}</p>"


def merge_field_picker(st) -> None:
    """ session 6: insert one of the documented merge fields (email_merge.CATALOG); nothing else."""
    import email_merge

    labels = [label for label, _tok in email_merge.picker_choices()]
    left, mid, right = st.columns([2, 1, 1])
    with left:
        st.selectbox("Merge field", labels, key="em_ed_token", filter_mode=None,
                     help="Filled in for each person when the email is built. A missing value uses its fallback "
                          "or blocks the queue.")
    with mid:
        st.button("Add to subject", key="em_ed_tok_subject", on_click=_insert_token, args=("subject",),
                  width="stretch")
    with right:
        st.button("Add to body", key="em_ed_tok_body", on_click=_insert_token, args=("body",), width="stretch")


PREVIEW_PEOPLE = 25


def _screen_customer_list() -> list:
    try:
        return campaign.screen_customers(_customers())
    except Exception:
        return []


def _preview_people(content: dict, template: bool = False) -> list:
    """The people the preview can show: the campaign's eligible list on this screen (names only on screen). For a
 template ( session 8) it is the template list: no paid job needed, and on the lab only TEST customers."""
    try:
        customers = campaign.screen_customers(_customers())
        invoices = followups._invoice_rows(None)
        if template:
            eligible = campaign.template_recipients(customers, invoices)["send"]
        else:
            eligible = campaign.pick_recipients(customers, invoices)["send"]
    except Exception:
        return []
    return [{"name": p["name"], "email": p["email"], "context": campaign.person_context(p, customers)}
            for p in eligible[:PREVIEW_PEOPLE]]


def _save_referral_v8(family: str) -> None:
    """A7: save the approved v8 referral copy as a new version of what the editor is on, then start the editor over
 from that version."""
    import streamlit as st

    import email_templates

    try:
        saved = email_editor.save_version(email_templates.referral_fields(), family=family, now=datetime.now())
    except (email_editor.EditorError, campaign.CampaignError) as exc:
        st.session_state["fu_flash"] = f"Not saved: {exc}"
        return
    st.session_state["em_ed_for"] = None                     # the editor reloads from the saved version
    st.session_state["fu_flash"] = f"Saved {saved['version']} with the approved referral copy."


_EMPTY_DATA_IMG_P = re.compile(
    r"""<p\b[^>]*>\s*<img\b[^>]*\bsrc\s*=\s*(?:"data:image/[^"]*"|'data:image/[^']*')[^>]*/?>\s*</p\s*>""",
    re.IGNORECASE,
)
_DATA_URI_IMG = re.compile(
    r"""<img\b[^>]*\bsrc\s*=\s*(?:"data:image/[^"]*"|'data:image/[^']*')[^>]*/?>""",
    re.IGNORECASE,
)


def _render_html_preview(st, html_screen: str, images: Optional[list] = None, *,
                         width: Optional[int] = None, max_width: Optional[int] = None,
                         bordered: bool = True) -> None:
    """Show an email HTML preview so inline photos survive Streamlit's DOMPurify sanitizer in st.html.

 Inline photos render through ``st.image`` from their raw bytes (never via ``data:`` URIs or unsanitized HTML).
 The ``data:image/`` ``<img>`` tags are stripped from the copy handed to ``st.html`` so no broken-image box shows.
 """
    pics = [pic for pic in (images or []) if isinstance(pic, dict) and pic.get("bytes")]
    img_width = width or max_width or 600
    for pic in pics:
        name = str(pic.get("filename") or "").strip()
        st.image(pic["bytes"], caption=name or None, width=img_width)
    body = str(html_screen or "")
    if pics:
        body = _DATA_URI_IMG.sub("", _EMPTY_DATA_IMG_P.sub("", body))
    if bordered:
        style = (f"width:{width}px;max-width:100%;border:1px solid #ddd;" if width
                 else f"max-width:{max_width or 600}px;border:1px solid #ddd;")
        st.html(f'<div style="{style}">{body}</div>')
    else:
        st.html(body)


def editor_card(st, content: dict) -> dict:
    """ session 4: edit, preview exactly as it goes out, save a new version, and send a test to Ed.

 Returns {"open", "label", "queueable"}: whether the editor is open, what it is on, and whether that can be a
 campaign.: the campaign card's Queue button uses it."""
    import email_templates

    status = {"open": False, "label": "", "queueable": True}
    box = st.expander("Edit this campaign", expanded=False, key="em_edit_open", on_change="rerun")
    status["open"] = bool(getattr(box, "open", False))
    with box:
        st.caption("Saving makes a new version; the campaign folder and older versions are kept. Emails already "
                   "queued keep the version they were queued with. Only new queues use the saved version.")
        merge_field_picker(st)
        fields = _editor_fields(st, content)
        on_template = str(st.session_state.get("em_ed_template") or "") not in ("", "This campaign")
        people = _preview_people(content, template=on_template)
        fields["merge_people"] = [(p["name"], p["email"], p["context"]) for p in people]
        fields["merge_customers"] = _screen_customer_list()       # (d) the invoice's owner is looked up here
        checked = email_editor.validate(fields)
        label = str(st.session_state.get("em_ed_template") or "")
        status["label"] = label
        status["queueable"] = not (label == email_templates.TEMPLATES["scratch_test"]
                                   or label == email_templates.TEMPLATES["holiday"]
                                   or fields.get("queue_errors")
                                   or outbox.has_placeholder(fields.get("subject"), fields.get("text"),
                                                             fields.get("html")))
        for problem in checked["errors"]:
            st.error(problem)
        for warning in checked["warnings"]:
            st.warning(warning)
        if email_editor.REFERRAL_V8_WARNING in checked["warnings"]:
            st.button("Save a new version with the approved copy", key="em_ed_ref_v8", width="stretch",
                      on_click=_save_referral_v8, args=(fields["family"],))
        for problem in checked["queue_errors"]:
            st.warning(f"Not queueable: {_plain_problem(problem)}")
        draft = None
        if not checked["errors"]:
            try:
                draft = email_editor.build_content(fields, email_editor.image_bytes(fields), family=fields["family"])
            except (campaign.CampaignError, email_editor.EditorError) as exc:
                st.error(str(exc))
        if draft is not None:
            draft["merge_context"] = dict(fields.get("merge_context") or {})
            labels = ["Sample person"] + [p["name"] for p in people]
            pick = st.selectbox("Preview for", labels, key="em_ed_preview_for", filter_mode=None,
                                help="Look at the email as each person will get it, merge fields filled in.")
            chosen = next((p for p in people if p["name"] == pick), None)
            if chosen is None:
                view = email_editor.preview(draft)
            else:
                ctx = {**campaign.queue_context(draft, chosen, fields["merge_customers"]), **chosen["context"]}
                view = email_editor.preview(draft, chosen["name"], chosen["email"], context=ctx)
            if view["problems"]:
                import email_merge

                st.warning("For this person: " + email_merge.describe_plain(view["problems"], pick)
                           + ". It cannot be queued like this.")
            if view.get("sample_values"):
                st.caption(campaign.SAMPLE_VALUES_NOTE.replace("$", "\\$"))     
            st.markdown(f"**Preview · Subject:** {view['subject']}")
            if outbox.test_only():
                st.caption("[TEST] Test only: this would go to the test inbox, not to customers.")
            wide, narrow = st.tabs(["Desktop", "Phone"])
            with wide:
                _render_html_preview(st, view["html_screen"], view.get("images"), max_width=600)
            with narrow:
                _render_html_preview(st, view["html_screen"], view.get("images"), width=360)
            with st.expander("Plain-text copy", expanded=False):
                st.text(view["text"])
        left, right = st.columns(2)
        with left:
            if st.button("Save new version", key="em_ed_save", type="primary", width="stretch",
                         disabled=bool(checked["errors"])):
                try:
                    saved = email_editor.save_version(fields, family=fields["family"], now=datetime.now())
                except (email_editor.EditorError, campaign.CampaignError) as exc:
                    st.error(str(exc))
                else:
                    st.session_state["fu_flash"] = (f"Saved {saved['version']}. New queues use it; emails already "
                                                    f"queued are not changed.")
                    st.rerun()
        with right:
            if st.button("Send a test to me", key="em_ed_test", width="stretch",
                         disabled=draft is None or not outbox.test_addresses()):
                try:
                    result = email_editor.send_test(draft)
                except (email_editor.EditorError, outbox.EmailOutboxError) as exc:
                    st.error(str(exc))
                else:
                    sent, words = _send_one_message(result["summary"])
                    if not result["queued"]:
                        sent, words = False, f"Not sent: {result['summary']['stopped']}."
                    if sent:
                        st.success("Test sent to the test inbox, with [TEST] in the subject. It is in Email history.")
                    else:
                        st.warning(words)
        if not outbox.test_addresses():
            st.caption("No test address is set on this computer (TRT_EMAIL_TEST_TO), so a test cannot be sent.")
    return status


def campaign_card(st) -> None:
    """The campaign Ed can queue: filters, hand-pick, count, who is left out and why, one sample, the cap and the
 schedule; or one person alone. Names only on screen, never an address."""
    if not outbox.campaign_send_on():
        return
    import lab_training

    with st.container(border=True, key="em_campaign"):
        st.subheader("Email campaign")
        folder = campaign.content_dir()
        if folder is None:
            st.caption("No campaign folder is set on this computer (TRT_CAMPAIGN_DIR).")
            return
        try:
            saved_campaign = email_editor.load_active()   # the current saved version, else the folder itself
            customers = campaign.screen_customers(_customers())
            invoices = followups._invoice_rows(None)
            content, source_key = _card_source(st, saved_campaign, invoices)
            if content is None:
                #keep the editor on screen (and its open state and template) while the invoice is picked.
                editor_card(st, saved_campaign)
                return
            if source_key:
                listed_all = campaign.template_recipients(customers, invoices, content=content)
            else:
                listed_all = campaign.pick_recipients(customers, invoices)
            eligible = campaign.drop_already_queued(listed_all, content["campaign_id"])
            state = campaign.load_state()
        except (campaign.CampaignError, outbox.EmailOutboxError) as exc:
            st.error(str(exc))
            return
        except Exception as exc:
            st.error(str(exc))
            return
        # never a raw {{field}}.: the heading is the subject of the sample shown below (the
        # Sample for person's own invoice or estimate), so it is filled in once that sample is built.
        heading = st.empty()
        st.caption("The subject customers see. Test emails add [TEST] in front; real ones never do. "
                   "Change it, the text, the picture or the button under Edit this campaign.")
        if content.get("version"):
            st.caption(f"Using saved version {content['version']}.")
        import email_templates

        if not source_key and "referral" in str(content.get("family") or "") \
                and not email_templates.referral_has_v8(content):
            # session 5: an older referral wording gets a new version with Ed's approved copy v8.
            st.warning("This referral email does not have the approved referral copy (v8).")
            if st.button("Save a new version with the approved copy", key="em_ref_v8", width="stretch"):
                try:
                    done = email_templates.save_referral_v8()
                except (email_editor.EditorError, campaign.CampaignError) as exc:
                    st.error(str(exc))
                else:
                    st.session_state["fu_flash"] = (f"Saved {done['version']} with the approved referral copy."
                                                    if done else "It already has the approved copy.")
                    st.rerun()
        editor = editor_card(st, saved_campaign)
        #Queue acts on the campaign named on the button. While the editor is open on the test email or a
        # template that cannot be a campaign (Holiday) and the card is on the saved campaign, the Queue buttons are
        # off and say why. With a template picked under Campaign, the button names that template instead.
        editor_blocks = editor["open"] and not editor["queueable"] and not source_key
        for problem in content.get("queue_errors") or []:
            if source_key == "scratch_test" and problem == campaign.SCRATCH_ONLY_AS_TEST:
                st.caption("Test email: it can be queued or scheduled only in test-only mode, to TEST customers "
                           "(the lab). Anywhere else, use Send a test to me.")
                continue
            st.warning(f"Not queueable: {_plain_problem(problem)}")
        if lab_training.training_board_on():
            st.caption("Training board: only training people, and a customer whose email is on this computer's "
                       "test list, can be picked here. The rest of the customer book is not listed.")
        for note in content.get("notes") or []:
            st.warning(note)
        done = campaign.progress(content["campaign_id"])       # every version of this campaign
        #always one line here, so the first queue does not push the card down.
        (st.success if done["queued"] or state["campaigns"].get(content["campaign_id"]) else st.info)(
            f"Queued so far: {done['queued']} · sent {done[outbox.SENT]} · waiting {done['waiting']} · "
            f"failed {done[outbox.FAILED]} · check {done[outbox.CHECK]} · not sent {done[outbox.SKIPPED]}")
        filters = _filter_controls(st, customers)
        narrowed = campaign.apply_recipient_filters(eligible, customers, invoices, filters)
        listed = narrowed["send"]
        labels = {_person_label(p): p["name"] for p in listed}
        #one stable key. When the filtered list changes, the pick resets to everyone on the new list (set
        # before the widget is drawn), instead of a new widget with a new key replacing the old one.
        #the widget's own value is dropped while another page is shown; coming back refills it too.
        if st.session_state.get("em_pick_options") != list(labels) or "em_pick" not in st.session_state:
            st.session_state["em_pick_options"] = list(labels)
            st.session_state["em_pick"] = list(labels)
        chosen = st.multiselect(f"Hand-pick ({len(listed)} on the filtered list)", list(labels), key="em_pick")
        recipients = campaign.apply_recipient_filters(eligible, customers, invoices, filters,
                                                      picked=[labels[c] for c in chosen])
        # 7a (session 8 retest): previewing is read only, so the sample and Just one person list everyone on the
        # campaign list, already queued or not. Only queueing a queued person again is refused (by queue_one).
        everyone = campaign.apply_recipient_filters(listed_all, customers, invoices, filters)["send"]
        waiting_names = {p["name"] for p in listed}
        sample_names = [p["name"] for p in everyone]
        sample_default = listed[0]["name"] if listed else SAMPLE_CHOICE
        if st.session_state.get("em_sample_for") not in [SAMPLE_CHOICE] + sample_names:
            st.session_state["em_sample_for"] = sample_default
        sample_pick = st.selectbox("Sample for", [SAMPLE_CHOICE] + sample_names, key="em_sample_for",
                                   filter_mode=None, help="Whose copy the sample shows. Read only.")
        sample_person = next((p for p in everyone if p["name"] == sample_pick), campaign.SAMPLE_PERSON)
        view = campaign.preview(content, recipients, customers=customers, sample_person=sample_person)
        # The made-up Sample person has sample values ([sample invoice number]), so then the heading stays the record's own
        # customer's subject ( /: no made-up number in the heading of a real record's email).
        shown_subject = (campaign.display_subject(content, listed_all, customers) if view["sample_values"]
                         else view["sample_subject"])
        heading.markdown(f"**{shown_subject}**")
        # a tick approves exactly what is on screen. Each tick's widget key is made from what it
        # approves (the campaign, its version and record, the Sample for and Preview for people, and a round that
        # moves after every successful queue), so a change is a new, unticked box. Nothing ever writes a tick's
        # value, so the box and its button can never be a run apart.
        approval = campaign.approval_token(content)
        tick_round = int(st.session_state.get("_em_tick_round", 0))
        # Pre-live smoke finding 2: the whole-campaign tick is for exactly the people on the list right now. Its key
        # (and the token approve checks) covers who they are, so a person added, removed or filtered out is a new,
        # unticked box. The token is kept at the moment the box is ticked and approve checks it against the list
        # it is asked to queue.
        list_approval = campaign.approval_token(content, recipients["send"])
        campaign_tick = "em_campaign_sure_" + _short_key(
            st.session_state.get("em_src"), list_approval, sample_pick, st.session_state.get("em_ed_preview_for"),
            tick_round)
        #a template that cannot be queued (placeholder, a missing amount, an unfilled field) keeps both
        # buttons off; queue_one / approve refuse it too.
        not_queueable = [e for e in (content.get("queue_errors") or [])
                         if not (source_key == "scratch_test" and e == campaign.SCRATCH_ONLY_AS_TEST)]
        if outbox.has_placeholder(content.get("subject"), content.get("text"), content.get("html")):
            not_queueable.append("placeholder text that is not approved")
        win = view["window"]
        st.markdown(f"**{people(view['count'])}** will get this email.")
        #always one line, so the first "already queued" does not add one.
        st.caption("Left out: " + ("; ".join(f"{n} {reason}" for reason, n in sorted(view["left_out"].items()))
                                   if view["left_out"] else "nobody"))
        #the daily cap and the send window, then the mail plan line (replaces the old "Mail plan limit" line).
        st.caption(f"Up to {view['daily_cap']} campaign emails a day, {outbox.window_words()}: about "
                   f"{view['business_days']} business day{'s' if view['business_days'] != 1 else ''}.")
        st.caption(plan_line(_now()))
        if view["over_month_limit"]:
            st.warning("This list is bigger than the mail plan's monthly limit. It will stop at the limit.")
        if view.get("sample_problems"):
            import email_merge

            st.warning("For this person it cannot be queued: "
                       + email_merge.describe_plain(view["sample_problems"], view["sample_name"]) + ".")
        if view.get("sample_values"):
            st.caption(campaign.SAMPLE_VALUES_NOTE.replace("$", "\\$"))      
        with st.expander(f"Sample, as {view['sample_name']} would get it", expanded=True):
            _render_html_preview(st, view["sample_html_screen"], view.get("sample_images"), bordered=False)
        with st.expander("The plain-text copy of the same email", expanded=False):
            st.text(view["sample_text"])
        #the queue controls are always drawn (off, with the reason on the tick, when nobody is left to
        # queue), so Scheduled emails and Email history never move after a queue, schedule, cancel or refusal.
        with st.container(key="em_campaign_controls"):
            nobody = not view["count"]
            if view.get("invoice_block"):
                st.error(view["invoice_block"])       # (d) never a list
            picked, when_problem = schedule_picker(st, "em_campaign")
            sure = st.checkbox(NOBODY_LEFT if nobody else
                               f"I have read the sample. Queue this email for {people(view['count'])}.",
                               key=campaign_tick, disabled=nobody, on_change=_note_campaign_tick,
                               args=(st, campaign_tick, list_approval))
            if editor_blocks:
                st.caption(f"The editor is open on “{editor['label']}”, which is not a campaign. Queue "
                           f"campaign sends the saved campaign “{campaign.sample_subject(content)}”, not the editor. "
                           "Close the editor, or pick This campaign, to queue it.")
            verb = "Schedule campaign" if picked is not None else "Queue campaign"
            #the label shows the subject with sample values, never a raw {{field}}.
            named = recipients if recipients["send"] else listed_all
            if st.button(f"{verb}: {campaign.display_subject(content, named, customers)}", key="em_campaign_go",
                         type="primary",
                         width="stretch",
                         disabled=nobody or not sure or editor_blocks or bool(when_problem)
                         or bool(view.get("invoice_block")) or bool(not_queueable)):
                try:
                    result = campaign.approve(content, recipients, approved_count=view["count"], now=_now(),
                                             customers=customers, send_at=picked,
                                             confirmed=_ticked_approval(st.session_state, campaign_tick) if sure else "")
                except (campaign.CampaignError, outbox.EmailOutboxError) as exc:
                    st.error(str(exc))
                except Exception as exc:
                    st.error(str(exc))
                else:
                    if result.get("schedule"):
                        st.session_state["fu_flash"] = (f"Campaign scheduled. {result['queued']} emails."
                                                        f"{_scheduled_words(result)} They go out from then inside "
                                                        "the daily cap.")
                    else:
                        st.session_state["fu_flash"] = (f"Campaign queued. {result['queued']} emails queued; the send "
                                                        f"runs send them inside the daily cap.")
                    #the result goes in the fixed slot at the top (followups_page), never into this card,
                    # so nothing under it moves.
                    if not result["queued"]:
                        st.session_state["fu_flash"] = ("warning", st.session_state["fu_flash"])
                    st.session_state["_em_tick_round"] = tick_round + 1    #: a fresh read next time
                    st.rerun()
        if everyone:
            #a waiting email says "already queued", one that went says "already sent"; a cancelled or
            # skipped one says nothing (that person can be queued again).
            why_out = {r["name"]: r["reason"] for r in eligible["left_out"]}
            one_labels = {_person_label(p) + ("" if p["name"] in waiting_names else
                                              " · already sent" if why_out.get(p["name"]) == campaign.ALREADY_SENT
                                              else " · already queued"): p["name"]
                          for p in everyone}
            with st.container(border=True, key="em_one"):
                st.markdown("**Just one person**")
                one = st.selectbox("Person", list(one_labels), key="em_one_pick", index=None,
                                   placeholder="Pick one name")
                one_at, one_problem = schedule_picker(st, "em_one")
                #the same approval as the whole campaign, for one person.
                # a new person, campaign or version is a new, unticked box (see campaign_tick).
                #the Sample for person is part of what this tick approves, so changing it unticks the box.
                one_tick = "em_one_sure_" + _short_key(approval, one, sample_pick,
                                                       st.session_state.get("em_ed_preview_for"), tick_round)
                one_sure = st.checkbox("I have read the sample. Queue this email for this person.", key=one_tick)
                if st.button("Schedule this one" if one_at is not None else "Queue this one", key="em_one_go",
                             width="stretch",
                             disabled=one is None or editor_blocks or bool(one_problem) or not one_sure
                             or bool(not_queueable)):
                    try:
                        result = campaign.queue_one(content, listed_all, one_labels[one], customers=customers,
                                                    now=_now(), send_at=one_at,
                                                    confirmed=approval if one_sure else "")
                    except (campaign.CampaignError, outbox.EmailOutboxError) as exc:
                        st.error(str(exc))
                    except Exception as exc:
                        st.error(str(exc))
                    else:
                        st.session_state["fu_flash"] = (
                            f"Scheduled one email for {one_labels[one]}.{_scheduled_words(result)}"
                            if result["queued"] and result.get("schedule") else
                            f"Queued one email for {one_labels[one]}. It goes out with Send this one now in Email "
                            f"history, or on the next send run." if result["queued"]
                            else f"Not queued: {result['reason']}.")
                        #the result or refusal goes in the fixed slot at the top, not into this box.
                        if not result["queued"]:
                            st.session_state["fu_flash"] = ("warning", st.session_state["fu_flash"])
                        if result["queued"]:
                            st.session_state["_em_tick_round"] = tick_round + 1   #: a fresh read next time
                        st.rerun()


HISTORY_SHOWN = 50
_KIND_WORDS = {outbox.TYPE_FOLLOWUP: "Follow-up", outbox.TYPE_CAMPAIGN: "Campaign", outbox.KIND_UNSUBSCRIBE: "STOP",
               outbox.KIND_TEST: "Test send"}


def _send_one_message(summary: dict, now: Optional[datetime] = None) -> tuple[bool, str]:
    """(sent, what to tell Ed) for one "Send this one now" run. Addresses are never shown."""
    if summary.get("sent"):
        return True, "Sent."
    if summary.get("check"):
        return False, "It may or may not have gone out, so it is marked Check and will not be retried."
    if summary.get("failed"):
        return False, "The mail service would not take it. It is marked Failed and will not be retried."
    if summary.get("stopped") == "outside business hours":
        return False, outbox.outside_hours_message(now or outbox.datetime.now())     # the sender's own clock
    why = outbox.mask_addresses(summary.get("stopped") or "nothing was sent")
    return False, f"Not sent: {why}."


def history_card(st) -> None:
    """T&D: what was queued, sent, failed, checked, skipped or unsubscribed. Newest first. No addresses."""
    #a keyed expander keeps its open / closed state across the rerun after a queue or send.
    with st.expander("Email history", expanded=False, key="em_hist_open", on_change="rerun"):
        #a radio with a stable key and a default in session state, so one pick applies the first time.
        if st.session_state.get("em_hist_filter") not in outbox.HISTORY_FILTERS:
            st.session_state["em_hist_filter"] = "All"
        pick = st.radio("Show emails", outbox.HISTORY_FILTERS, key="em_hist_filter", horizontal=True)
        try:
            rows = outbox.history(status=str(pick or "All"), visible=on_screen)
            hidden = len(outbox.history(status=str(pick or "All"))) - len(rows)
        except outbox.EmailOutboxError as exc:
            st.error(str(exc))
            return
        if hidden:
            st.caption(f"{hidden} item{'s' if hidden != 1 else ''} for customers hidden by the training board "
                       "are not listed.")
        if not rows:
            st.caption("Nothing here yet.")
            return
        rows = _steady_rows(st, rows, str(pick or "All"))
        st.caption(f"{len(rows)} item{'s' if len(rows) != 1 else ''}, newest first"
                   + (f"; the newest {HISTORY_SHOWN} are shown." if len(rows) > HISTORY_SHOWN else ".")
                   + " A row you act on stays where it is until you come back to this page.")
        st.caption("Bounces are not read back from the mail service yet; look in the SMTP2GO account for them.")
        acted = st.session_state["_em_hist_snap"]["acted"]
        results = st.session_state.setdefault("_em_hist_results", {})
        for row in rows[:HISTORY_SHOWN]:
            index = _wkey(row["id"])
            with st.container(border=True, key=f"em_hist_{index}"):
                state = row["status"] + (" (checked)" if row["status"] == outbox.CHECK and row["cleared"] else "")
                st.markdown(f"**{row['customer_name'] or 'No name'}** · {state}")
                #the subject on its own line, and the item id that --id / Send this one now uses,
                # short and copyable.
                if row["subject"]:
                    st.markdown(f"Subject: {row['subject']}")
                bits = [_KIND_WORDS.get(row["kind"], row["kind"]), str(row["at"])[:16].replace("T", " "), row["detail"]]
                st.caption(" · ".join(b for b in bits if b))
                if row["kind"] != outbox.KIND_UNSUBSCRIBE:
                    st.caption("Item id (for --id):")
                    st.code(row["id"], language=None)
                waiting = row["status"] in (outbox.QUEUED, outbox.SCHEDULED)
                done_here = row["id"] in acted and not waiting
                if waiting or done_here:
                    #a waiting row (queued now, or scheduled) can be cancelled from here too.: once it
                    # was acted on, its buttons stay where they were (off), so the rows below do not move up.
                    if st.button("Cancel this one", key=f"em_hist_cancel_{index}", width="stretch",
                                 disabled=done_here):
                        try:
                            outbox.cancel(row["id"], "cancelled before it was sent", now=_now())
                        except outbox.EmailOutboxError as exc:
                            results[row["id"]] = ("error", str(exc))
                        else:
                            results[row["id"]] = ("success", "Cancelled. It stays in Email history and is never sent.")
                        acted[row["id"]] = acted.get(row["id"], row["status"] == outbox.QUEUED)
                        st.rerun()
                confirm = st.session_state.get("_em_hist_confirm") == row["id"] and row["status"] == outbox.QUEUED
                if confirm:
                    #Send this one now asks once more, in the row, before anything leaves. Item 4 (027be3c
                    # retest): "Not now" opens exactly where "Send this one now" was (same place, same size), so
                    # nothing above it moves and a second click lands on Not now. The question and "Yes, send it now"
                    # come under it.
                    if st.button("Not now", key=f"em_hist_send_no_{index}", width="stretch"):
                        st.session_state.pop("_em_hist_confirm", None)
                        st.rerun()
                    st.warning(f"Send this email to {row['customer_name'] or 'this person'} now? It goes out once, "
                               "with every send rule.")
                    go = st.button("Yes, send it now", key=f"em_hist_send_yes_{index}", type="primary",
                                   width="stretch")
                elif row["status"] == outbox.QUEUED or (done_here and acted.get(row["id"])):
                    go = False
                    if st.button("Send this one now", key=f"em_hist_send_{index}", width="stretch",
                                 disabled=done_here):
                        st.session_state["_em_hist_confirm"] = row["id"]
                        st.rerun()
                else:
                    go = False
                if go:
                    st.session_state.pop("_em_hist_confirm", None)
                    acted[row["id"]] = True
                    try:
                        summary = outbox.send_one(row["id"])
                    except Exception as exc:
                        results[row["id"]] = ("error", outbox.mask_addresses(exc))
                    else:
                        sent, words = _send_one_message(summary)
                        results[row["id"]] = ("success" if sent else "warning", "Sent." if sent else words)
                    st.rerun()
                shown = results.get(row["id"])
                if shown:
                    {"success": st.success, "warning": st.warning}.get(shown[0], st.error)(shown[1])


def _steady_rows(st, rows: list, pick: str) -> list:
    """: while Ed stays on this page, the history keeps the order it had when he arrived, so a row he sends or
 cancels shows its new status where it was instead of jumping to the top. New rows go on top. A new page visit
 (the sidebar's _nav_visit) or another filter starts over, newest first."""
    visit = st.session_state.get("_nav_visit")
    snap = st.session_state.get("_em_hist_snap")
    if not snap or snap.get("visit") != visit or snap.get("filter") != pick:
        snap = {"visit": visit, "filter": pick, "order": [r["id"] for r in rows], "acted": {}}
        st.session_state["_em_hist_results"] = {}
    else:
        now_rows = {r["id"]: r for r in outbox.history(status="All", visible=on_screen)}
        seen = set(snap["order"])
        fresh = [r for r in rows if r["id"] not in seen]
        rows = fresh + [now_rows[i] for i in snap["order"] if i in now_rows]
        snap["order"] = [r["id"] for r in rows]
    st.session_state["_em_hist_snap"] = snap
    return rows


# --- the monthly campaign card (Ed's GO Nov 20, 2026, 11:04 PM) -------------------------------------------

# One card: who it goes to, the email (subject, body, one photo), the preview, "Send a test to me" (required), and
# "Send this month" once a calendar month. Every cap, the send window, unsubscribe, the damaged-log pause and the
# live-sender guards still apply behind it (monthly_campaign / email_campaign / email_outbox); none of them is a
# control here. Follow-ups are sent from the Jobs page, never from this card.

MC_KEYS = ("mc_subject", "mc_text")
MC_TEMPLATES = ("Last month's email", "Referral offer")
_MC_CSS = (
    "<style>.st-key-mc_stop_box button{background-color:#B42318 !important;border-color:#B42318 !important;"
    "color:#ffffff !important;}.st-key-mc_stop_box button p{color:#ffffff !important;}</style>"
)


def _mc_draft(st) -> dict:
    """The draft on the page: the subject and body boxes, and the photo kept with the saved draft."""
    import monthly_campaign as mc

    saved = mc.load_draft()
    for key, field in (("mc_subject", "subject"), ("mc_text", "text")):
        if key not in st.session_state:
            st.session_state[key] = saved[field]
    return {"subject": str(st.session_state.get("mc_subject") or ""),
            "text": str(st.session_state.get("mc_text") or ""),
            "photo_name": saved["photo_name"], "photo_b64": saved["photo_b64"], "about": saved["about"]}


def _mc_save(st) -> None:
    """Keep the draft as it is typed (a reload keeps it). Any change means a new test is needed."""
    import monthly_campaign as mc

    mc.update_draft({"subject": st.session_state.get("mc_subject"), "text": st.session_state.get("mc_text")})
    st.session_state.pop("mc_confirm", None)


def _mc_apply_template(start: dict, *, root=None) -> dict:
    """Apply a template onto the latest saved draft. Keeps an already-saved photo unless the template brings one."""
    import monthly_campaign as mc

    changes = {"subject": start.get("subject") or "", "text": start.get("text") or ""}
    if start.get("photo_b64"):
        changes["photo_name"] = start.get("photo_name") or ""
        changes["photo_b64"] = start["photo_b64"]
    return mc.update_draft(changes, root=root)


def _mc_save_generated_draft(subject: str, text: str, about: str, *, root=None) -> dict:
    """Save a generated draft onto the latest on-disk draft without clobbering a photo written during the wait."""
    import monthly_campaign as mc

    return mc.update_draft({"subject": subject, "text": text, "about": str(about or "")}, root=root)


def _mc_save_photo(photo_name: str, photo_b64: str, *, root=None) -> dict:
    """Save only the photo fields onto the latest on-disk draft."""
    import monthly_campaign as mc

    return mc.update_draft({"photo_name": photo_name, "photo_b64": photo_b64}, root=root)


def _mc_remove_photo(*, root=None) -> dict:
    """Clear only the photo fields on the latest saved draft, keeping newer subject, text and about."""
    import monthly_campaign as mc

    return mc.update_draft({"photo_name": "", "photo_b64": ""}, root=root)


def _mc_template(name: str) -> dict:
    """The subject, body and photo of a starting point (read only)."""
    import monthly_campaign as mc

    if name == "Last month's email":
        for rec in mc.history():
            if rec.get("text"):
                return {"subject": rec.get("subject") or "", "text": rec.get("text") or "",
                        "photo_name": rec.get("photo_name") or "", "photo_b64": rec.get("photo_b64") or ""}
        return {}
    if name == "Referral offer":
        import email_templates

        fields = email_templates.referral_fields()
        text = str(fields.get("text") or "")
        text = re.sub(r"^Hi \{\{first_name\}\},\s*", "", text)          # the greeting is added on the way out
        return {"subject": fields.get("subject") or "", "text": text.strip(),
                "photo_name": fields.get("image_name") or "", "photo_b64": fields.get("image_b64") or ""}
    return {}


def monthly_card(st) -> None:
    import monthly_campaign as mc

    st.html(_MC_CSS)
    now = _now()
    month = mc.month_key(now)
    with st.container(border=True, key="mc_card"):
        st.subheader(f"This month's email · {mc.month_words(month)}")
        if outbox.in_lab():
            test_banner(st)                                       # lab only: every email goes to the test inbox
        try:
            rec = mc.refresh(now)
        except mc.MonthlyError as exc:
            st.error(str(exc))
            return
        if rec:
            _mc_status(st, rec, now)
        else:
            _mc_compose(st, now)
        _mc_history(st, month)


def _mc_status(st, rec: dict, now: datetime) -> None:
    """After the month's send: the progress (with STOP) or the result, and the disabled button that says when."""
    import monthly_campaign as mc

    total = int(rec.get("count") or 0)
    if rec.get("status") == mc.SENDING:
        st.markdown(f"**Sending: {rec['sent']} of {total} sent**")
        with st.container(key="mc_stop_box"):
            if st.button("STOP", key="mc_stop", width="stretch",
                         help="Stops at once: every email of this month that has not gone out is never sent."):
                try:
                    stopped = mc.stop(_now())
                except mc.MonthlyError as exc:
                    st.error(str(exc))
                else:
                    st.session_state["fu_flash"] = ("warning", f"Stopped. {stopped} emails that had not gone out "
                                                               "will not be sent.")
                    st.rerun()
    else:
        head = "Stopped" if rec.get("status") == mc.STOPPED else "Done"
        st.markdown(f"**{head}: {rec['sent']} sent · {rec['bounced']} bounced · {rec['unsubscribed']} "
                    "unsubscribed**")
    st.button(mc.sent_line(rec, now), key="mc_send", disabled=True, width="stretch")


def _mc_compose(st, now: datetime) -> None:
    import monthly_campaign as mc

    try:
        people = mc.recipients(_customers())
    except Exception as exc:
        st.error(str(exc))
        return
    goes, skipped = mc.people_line(people)                  #: the count never includes the skipped ones
    st.markdown(f"**{goes}**" + (f" {skipped}" if skipped else ""))
    draft = _mc_draft(st)
    with st.expander("Start from a saved email", expanded=False, key="mc_start"):
        pick = st.selectbox("Start from", MC_TEMPLATES, key="mc_template", index=None, placeholder="Pick one")
        if st.button("Use it", key="mc_use", disabled=pick is None, width="stretch"):
            start = _mc_template(str(pick))
            if not start:
                st.warning("Nothing to start from there yet.")
            else:
                st.session_state["mc_subject"] = start["subject"]
                st.session_state["mc_text"] = start["text"]
                _mc_apply_template(start)
                if start.get("photo_b64"):
                    st.session_state.pop("mc_photo", None)
                st.session_state.pop("mc_confirm", None)
                st.rerun()
    # "Draft it for me" (the local Qwen): fills the boxes with a first draft to edit. It never sends; the test is
    # still needed before Send opens.
    if "mc_about" not in st.session_state:
        st.session_state["mc_about"] = draft.get("about") or ""
    about = st.text_input("What's this month about? (optional)", key="mc_about",
                          placeholder="e.g. we have openings for bathroom work this month",
                          help="Prices, discounts, dates or promises go in the draft only if you type them here.")
    if st.button("Draft it for me", key="mc_draft", width="stretch"):
        import monthly_draft

        with st.spinner("Drafting..."):
            got = monthly_draft.draft(str(about or ""),           # what is in the boxes counts as Ed's 
                                      own_text=f"{draft.get('subject') or ''}\n{draft.get('text') or ''}")
        if got["ok"]:
            st.session_state["mc_subject"] = got["subject"]
            st.session_state["mc_text"] = got["text"]
            _mc_save_generated_draft(got["subject"], got["text"], str(about or ""))
            st.session_state.pop("mc_confirm", None)
            st.session_state["fu_flash"] = "A first draft is in the boxes. Read it, change what you want, then send " \
                                           "a test to yourself."
        else:
            st.session_state["fu_flash"] = ("warning", got["message"])
        st.rerun()
    st.text_input("Subject", key="mc_subject", on_change=_mc_save, args=(st,))
    st.text_area("Email", key="mc_text", height=220, on_change=_mc_save, args=(st,),
                 help="The greeting (Hi <first name>,) and the STOP / unsubscribe line are added for each person.")
    upload = st.file_uploader("Photo (optional, one)", type=["png", "jpg", "jpeg", "gif"], key="mc_photo")
    if upload is not None:
        blob = upload.getvalue()
        bad = mc.check_photo(upload.name, blob)
        if bad:
            st.error(bad)
        else:
            encoded = base64.b64encode(blob).decode("ascii")
            if encoded != draft["photo_b64"]:
                saved_photo = _mc_save_photo(upload.name, encoded)
                draft = {**draft, "photo_name": saved_photo["photo_name"], "photo_b64": saved_photo["photo_b64"]}
                st.session_state.pop("mc_confirm", None)
    if draft["photo_b64"]:
        st.caption(f"Photo: {draft['photo_name']}")
        if st.button("Remove the photo", key="mc_photo_remove"):
            _mc_remove_photo()
            st.session_state.pop("mc_photo", None)
            st.session_state.pop("mc_confirm", None)
            st.rerun()
    problems = mc.draft_problems(draft)
    if problems:
        st.caption(problems[0])
    else:
        try:
            view = mc.preview(draft, now)
        except mc.MonthlyError as exc:
            st.error(str(exc))
            view = None
        if view:
            with st.expander("Preview, as a customer sees it", expanded=True, key="mc_preview"):
                st.markdown(f"**Subject:** {view['subject']}")
                _render_html_preview(st, view["html_screen"], view.get("images"), max_width=600)
    is_tested = not problems and mc.tested(draft)
    if st.button("Send a test to me", key="mc_test", disabled=bool(problems), width="stretch"):
        result = mc.send_test(draft, _now())
        st.session_state["fu_flash"] = ("success" if result["sent"] else "warning", result["message"])
        st.rerun()
    if not problems:
        st.caption("Test sent for this email. Send this month is open." if is_tested else
                   "Send a test to me first. Any change after the test needs a new test.")
        if not outbox.in_send_window(now):
            st.caption(mc.hours_hint(now))                     #: when a test can go
    if st.button("Send this month", key="mc_send", type="primary", width="stretch",
                 disabled=not is_tested or not people["count"]):
        st.session_state["mc_confirm"] = people["count"]
        st.rerun()
    if st.session_state.get("mc_confirm") and is_tested:
        count = int(st.session_state["mc_confirm"])
        st.warning(f"Send to {_people(count)}?")
        no, yes = st.columns(2)
        with no:
            if st.button("No", key="mc_no", width="stretch"):
                st.session_state.pop("mc_confirm", None)
                st.rerun()
        with yes:
            if st.button("Yes", key="mc_yes", type="primary", width="stretch"):
                st.session_state.pop("mc_confirm", None)
                try:
                    done = mc.send_month(draft, _customers(), seen_count=count, now=_now(),
                                         run_now=outbox.run_locked)
                except mc.MonthlyError as exc:
                    st.session_state["fu_flash"] = ("warning", str(exc))
                else:
                    st.session_state["fu_flash"] = f"Sending to {_people(done['count'])}."
                st.rerun()


def _people(n: int) -> str:
    return people(n)


def _mc_history(st, month: str) -> None:
    import monthly_campaign as mc

    past = [r for r in mc.history() if r["month"] != month]
    with st.expander(f"Past months ({len(past)})", expanded=False, key="mc_history"):
        if not past:
            st.caption("No month has been sent yet.")
        for rec in past:
            state = " · stopped" if rec.get("status") == mc.STOPPED else ""
            st.markdown(f"**{rec['month_words']}** · {rec.get('subject') or ''}")
            st.caption(f"Sent to {rec['sent']} of {int(rec.get('count') or 0)} · {rec['bounced']} bounced · "
                       f"{rec['unsubscribed']} unsubscribed{state}")


def render_top(st) -> None:
    """Above the drafts: the monthly email card. Nothing when campaign sending is off. An open Check and a damaged
 sent log still show (they stop the sender); someone's STOP reply can still be entered, in its own box."""
    damaged_banner(st)
    if not outbox.campaign_send_on():
        return
    checks_card(st)
    monthly_card(st)
    unsubscribe_card(st)


def render_top_legacy(st) -> None:
    """The page before the monthly card (Nov 20, 2026): the campaign card, schedule, history and the follow-up queue.
 Not drawn anywhere any more; kept, with the code it calls, only until ET passes the monthly card, then removed."""
    if not (outbox.followup_send_on() or outbox.campaign_send_on()):
        damaged_banner(st)
        held_banner(st)          # session 8: scheduled emails waiting while both switches are off
        return
    test_banner(st)
    damaged_banner(st)
    checks_card(st)
    campaign_card(st)
    scheduled_card(st)
    history_card(st)
    unsubscribe_card(st)
