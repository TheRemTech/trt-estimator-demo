"""Follow-ups page. Drafts only, plus the website lead list.

New website leads are read from the books inbox on this computer.
Draft cards stay off until TRT_FOLLOWUP_DRAFTS=1.
Approve marks one note ready. Then Ed can copy it, or open email when that
customer has one address. Ed sends it himself.
Skip and snooze only change the list on this computer.
Nothing here texts. With the switches off (the default), nothing here emails either.
With TRT_FOLLOWUP_SEND / TRT_CAMPAIGN_SEND on, "Approve and queue" and "Queue campaign" put emails in the
outbox (email_send_page); the sender sends them later. "Send this one now" in Email history sends one.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
from datetime import date
from pathlib import Path

import directions_link
import email_send_page
import followups
import lead_intake
import pii_mask

_CSS = """
<style>
[class*="st-key-fu_"] button,
[class*="st-key-fu_"] a {
  min-height: 3rem;
  width: 100%;
}
[class*="st-key-fu_card_"] {
  margin-bottom: 0.75rem;
  max-width: 100%;
}
@media (max-width: 420px) {
  [class*="st-key-fu_card_"],
  [class*="st-key-fu_"] {
    max-width: 100%;
  }
  textarea, input {
    max-width: 100%;
  }
}
</style>
"""

_FILTERS = (
    ("All", ""),
    ("Quotes", "sent"),
    ("Thank-you", "complete"),
    ("Invoices", "invoice"),
    ("Reviews", "review"),
    ("Check-ins", "customer"),
)


def _copy_button(text: str, key: str) -> None:
    """Copy onto the clipboard. Does not send the text anywhere."""
    import streamlit as st

    payload = html.escape(json.dumps(text or ""), quote=True)
    safe_id = html.escape(key, quote=True)
    st.iframe(
        (
            "<button type=\"button\" "
            f"id=\"{safe_id}\" "
            "style=\"min-height:3rem;width:100%;font-size:1rem;cursor:pointer\" "
            f"onclick=\"navigator.clipboard.writeText({payload})\">Copy</button>"
        ),
        height=64,
    )


def _matches(item: dict, kind: str) -> bool:
    if not kind:
        return True
    # the paid thank-you card (reason "paid", Ed Nov 21) is a thank-you and review note, so it is
    # under Thank-you with the job-complete one, not under Reviews; the Thank-you chip had shown "Nothing in this list".
    thanks = ("complete", followups.PAID_REASON)
    if kind == "complete":
        return str(item.get("reason") or "") in thanks or str(item.get("kind") or "") == "complete"
    if kind == "review":
        return str(item.get("kind") or "") == "review" and str(item.get("reason") or "") not in thanks
    if kind == "customer":
        return str(item.get("kind") or "") == "customer"
    return str(item.get("kind") or "") == kind


def _settings_card(st, cfg: dict) -> None:
    import lab_training

    training = lab_training.training_board_on()
    with st.expander("When to draft", expanded=False, key="fu_when_to_draft_open", on_change="rerun"):
        sent = st.text_input(
            "Quote with no reply (days)",
            value=", ".join(str(n) for n in cfg["sent_days"]),
            key="fu_set_sent",
            help="Example: 3, 7",
        )
        invoices = st.text_input(
            "Unpaid invoice (days)",
            value=", ".join(str(n) for n in cfg["invoice_days"]),
            key="fu_set_inv",
            help="Example: 14, 30",
        )
        complete_days = st.number_input(
            "Thank-you after the job is complete (days)",
            min_value=1,
            max_value=365,
            value=int(cfg["complete_days"]),
            step=1,
            key="fu_set_complete",
        )
        review_days = st.number_input(
            "Review ask after a won job (days)",
            min_value=1,
            max_value=365,
            value=int(cfg["review_days"]),
            step=1,
            key="fu_set_review",
        )
        snooze_days = st.number_input(
            "Snooze length (days)",
            min_value=1,
            max_value=365,
            value=int(cfg["snooze_days"]),
            step=1,
            key="fu_set_snooze",
        )
        saved_exclude = "\n".join(str(name) for name in cfg.get("exclude") or [])
        if training:
            st.caption("The do-not-follow list stays hidden on the training board.")
            excluded = saved_exclude
        else:
            excluded = st.text_area(
                "Do not follow up",
                value=saved_exclude,
                key="fu_set_exclude",
                height=110,
                help="One name per line. These people never get a draft.",
            )
            st.caption("People on your do-not-follow list are skipped.")
        if st.button("Save day counts", key="fu_save_days", width="stretch"):
            try:
                followups.save_settings(
                    {
                        "sent_days": sent,
                        "invoice_days": invoices,
                        "complete_days": int(complete_days),
                        "review_days": int(review_days),
                        "snooze_days": int(snooze_days),
                        "exclude": excluded,
                    }
                )
            except followups.FollowupDraftError as exc:
                st.error(str(exc))
            except Exception as exc:
                st.error(str(exc))
            else:
                for key in (
                    "fu_set_sent",
                    "fu_set_inv",
                    "fu_set_complete",
                    "fu_set_review",
                    "fu_set_snooze",
                    "fu_set_exclude",
                ):
                    st.session_state.pop(key, None)
                st.session_state["fu_flash"] = "Day counts saved."
                st.rerun()


def _call_row(st, k: object, item: dict) -> None:
    """Call, and Directions when this row has an address. Nothing is sent."""
    href = str(item.get("customer_phone_href") or "")
    phone = str(item.get("customer_phone") or "").strip()
    shown = pii_mask.mask_phone(phone) or phone          #: the label shows the last 4; the link still dials
    maps = directions_link.safe_directions_url(item.get("directions_href"))
    if href.startswith("tel:") and phone:
        if maps:
            call_col, dir_col = st.columns(2)
            with call_col:
                st.link_button(f"Call {shown}", href, key=f"fu_call_{k}", width="stretch")
            with dir_col:
                st.link_button("Directions", maps, key=f"fu_dir_{k}", width="stretch")
        else:
            st.link_button(f"Call {shown}", href, key=f"fu_call_{k}", width="stretch")
    elif phone:
        st.caption(shown)


def dedupe_review_cards(items: list) -> list:
    """One "Ask for a review" card per person per job, newest kept (followups.one_review_ask_per_job). The data
 layer already does this; the page applies it again to whatever list it is about to draw."""
    return followups.one_review_ask_per_job(list(items or []))


def card_key(item: dict, occurrence: int = 0) -> str:
    """: a widget-key suffix that belongs to this draft, not to its place in the list. The draft id (cleaned)
 plus a short hash of it; ``occurrence`` tells apart two cards that carry the same id."""
    raw = str((item or {}).get("id") or "")
    slug = re.sub(r"[^a-z0-9]+", "-", raw.casefold()).strip("-")[:32] or "draft"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
    return f"{slug}-{digest}" + (f"-{occurrence}" if occurrence else "")


def _draft_card(st, index: int, item: dict, snooze_days: int, key: str = "", done_index: object = None) -> None:
    title = followups.draft_title(item)
    who = item.get("customer_name") or "Customer"
    k = key or card_key(item)
    with st.container(border=True, key=f"fu_card_{k}"):
        st.markdown(f"**{who}**")
        if title:
            st.caption(str(title))
        if item.get("also_jobs"):
            jobs = int(item["also_jobs"]) + 1
            st.caption(f"Covers {jobs} jobs for this person on the same day. One review ask goes out.")
        couple = str(item.get("couple_flag") or followups.couple_row_flag(str(who)))
        if couple:
            st.warning(couple)
        bits = [followups.card_job_text(item.get("job"), item.get("work")), str(item.get("due_on") or "")]
        if item.get("balance") not in (None, ""):
            try:
                bits.append(f"open ${float(item['balance']):,.2f}")
            except (TypeError, ValueError):
                bits.append(f"open {item.get('balance')}")
        st.caption(" · ".join(b for b in bits if b))
        _call_row(st, k, item)

        sub_key = f"fu_sub_{k}"
        msg_key = f"fu_msg_{k}"
        if sub_key not in st.session_state:
            st.session_state[sub_key] = str(item.get("subject") or "")
        if msg_key not in st.session_state:
            st.session_state[msg_key] = str(item.get("message") or "")
        # session 3 ( / ): the preview is the main view; editing sits under it.
        # monthly card, step 10: with sending on and one valid email, the card sends this one note to this
        # one person ("Send to <name>"); otherwise it is copied.
        mode = email_send_page.followup_approve_mode(item)
        view = email_send_page.draft_preview(st, k, item, str(st.session_state.get(sub_key) or ""),
                                             str(st.session_state.get(msg_key) or ""), mode)
        queued = bool(view.get("state"))
        with st.expander("Edit the note", expanded=False, key=f"fu_edit_{k}", on_change="rerun"):
            if queued:
                st.caption("It is already queued, so an edit here does not change the queued email.")
            subject = st.text_input("Subject", key=sub_key)
            message = st.text_area("Message", key=msg_key, height=180)
            if st.button("Save edit", key=f"fu_save_{k}", width="stretch"):
                try:
                    followups.save_draft_text(
                        str(item.get("id") or ""),
                        subject=str(subject or ""),
                        message=str(message or ""),
                    )
                except followups.FollowupDraftError as exc:
                    st.error(str(exc))
                except Exception as exc:
                    st.error(str(exc))
                else:
                    st.session_state["fu_flash"] = "Draft saved."
                    st.rerun()

        if item.get("card_link_needs_action") and item.get("invoice_number"):
            st.caption("The card link is missing or expired. A new one is made only when you ask.")
            if st.button("New card link", key=f"fu_newlink_{k}", width="stretch"):
                try:
                    followups.refresh_reminder_card_link(int(item["invoice_number"]))
                except Exception as exc:
                    st.error(str(exc))
                else:
                    st.session_state["fu_flash"] = "New card link saved."
                    st.rerun()

        problems = followups.draft_problems(str(subject or ""), str(message or ""))
        if problems:
            st.error(problems[0])
        # with TRT_FOLLOWUP_SEND on, the one approve button queues ("Approve and queue"). A card
        # with no single valid email only has "Approve to copy": no queue, send or Email control.
        if mode == "queue":
            _send_button(st, k, item, str(subject or ""), str(message or ""), problems, view)
            _test_schedule_block(st, k, item, str(subject or ""), str(message or ""), problems, view)
        else:
            st.caption("Marks this ready to copy. Nothing is queued or sent." if mode == "copy"
                       else "Marks this ready for you to send yourself.")
        if mode != "queue" and st.button("Approve to copy" if mode == "copy" else "Approve",
                                         key=f"fu_approve_{k}", width="stretch"):
            try:
                followups.approve_followup(
                    {
                        **item,
                        "subject": subject,
                        "message": message,
                    },
                    today=date.today(),
                )
            except followups.FollowupDraftError as exc:
                st.error(str(exc))
            except Exception as exc:
                st.error(str(exc))
            else:
                st.session_state["fu_flash"] = "Marked ready."
                st.rerun()
        if item.get("ready") and not problems:
            try:
                approved = followups.prepare_approve(
                    {
                        **item,
                        "subject": subject,
                        "message": message,
                    }
                )
            except followups.FollowupDraftError as exc:
                st.error(str(exc))
            else:
                _copy_button(approved["copy"], key=f"fu_copy_{k}")
                if mode == "plain":
                    st.caption("Ready. Copy the note, or open email and send it yourself.")
                    if approved["mailto"]:
                        st.link_button("Email", approved["mailto"], key=f"fu_email_{k}", width="stretch")
                    else:
                        st.button("Email", key=f"fu_email_off_{k}", disabled=True, width="stretch")
                        st.caption("No single email on this customer. Copy still works.")
                else:
                    # with sending on, no mail-app link next to the queue, so nothing here
                    # sends twice or looks like it sends. Copy only.
                    st.caption("Ready to copy.")

        if done_index is not None and st.button("Mark done", key=f"fu_done_{done_index}", width="stretch"):
            # The Jobs list's Mark done, kept on each note there: it stamps the follow-up as done.
            try:
                if str(item.get("kind") or "") == "customer":
                    import customer_store

                    customer_store.mark_follow_up_done(str(item.get("customer_name") or ""))
                else:
                    import saved_estimates

                    saved_estimates.mark_followup_done(item)
            except Exception as exc:
                st.error(str(exc))
            else:
                st.rerun()
        if st.button("Skip", key=f"fu_skip_{k}", width="stretch"):
            try:
                followups.skip_followup(item)
            except Exception as exc:
                st.error(str(exc))
            else:
                st.session_state["fu_flash"] = "Skipped."
                st.rerun()

        snooze_key = f"fu_snooze_n_{k}"
        days = st.number_input(
            "Snooze days",
            min_value=1,
            max_value=365,
            value=int(snooze_days),
            step=1,
            key=snooze_key,
        )
        if st.button("Snooze", key=f"fu_snooze_{k}", width="stretch"):
            try:
                until = followups.snooze_followup(
                    str(item.get("id") or ""),
                    days=int(days),
                    today=date.today(),
                )
            except followups.FollowupDraftError as exc:
                st.error(str(exc))
            except Exception as exc:
                st.error(str(exc))
            else:
                st.session_state["fu_flash"] = f"Snoozed until {until}."
                st.rerun()


def _send_button(st, k: str, item: dict, subject: str, message: str, problems: list, view: dict) -> None:
    """ "Send to <name>": this one note to this one person, now (jobs_followups.send_one). Gone once it is
 queued or sent; the card then shows its state."""
    import jobs_followups

    if view.get("state"):
        _cancel_waiting(st, k, jobs_followups.entry_id(item))
        return
    held = jobs_followups.held_reason(item)
    if held:
        st.warning(f"Not sent: {held}.")          # smoke item 5: said on the card, and no Send button
        return
    who = jobs_followups.first_name(item)
    # one click never sends. "Send to <name>" only asks; the note goes out on "Yes, send to <name>
    # now". "Not now" opens exactly where "Send to <name>" was (same place, same size), so a second click on the same
    # spot cancels. The ask is for this note as it reads now: an edit to the subject or text takes it back.
    token = send_confirm_token(item, subject, message)
    if st.session_state.get(SEND_CONFIRM) == token and not problems:
        if st.button("Not now", key=f"fu_send_no_{k}", width="stretch"):
            st.session_state.pop(SEND_CONFIRM, None)
            st.rerun()
        st.warning(f"Send this note to {who} now? It goes out once, to this one person.")
        if st.button(f"Yes, send to {who} now", key=f"fu_send_yes_{k}", type="primary", width="stretch"):
            st.session_state.pop(SEND_CONFIRM, None)
            result = jobs_followups.send_one(item, subject, message, now=email_send_page._now())
            st.session_state["fu_flash"] = ("success" if result["sent"] else "warning", result["message"])
            st.rerun()
        return
    if st.button(f"Send to {who}", key=f"fu_send_go_{k}", type="primary", width="stretch",
                 disabled=bool(problems)):
        st.session_state[SEND_CONFIRM] = token
        st.rerun()


def _cancel_waiting(st, k: str, item_id: str) -> None:
    """ (Nov 28 2026): every waiting row has a working Cancel. "Send to <name>" outside the send window queues
 the note and it waits; the card said "Queued" with no way to take it back (the per-row Cancel is in Email history,
 which no page draws since the monthly card). Cancel marks it Cancelled; it is never sent. A sent row has none."""
    if item_id not in {str(r.get("id") or "") for r in email_send_page.outbox.pending()}:
        return
    if st.button("Cancel this one", key=f"fu_cancel_{k}", width="stretch"):
        try:
            email_send_page.outbox.cancel(item_id, "cancelled from the follow-up card", now=email_send_page._now())
        except email_send_page.outbox.EmailOutboxError as exc:
            st.session_state["fu_flash"] = ("warning", str(exc))
        else:
            st.session_state["fu_flash"] = "Cancelled. It stays in the history and is never sent."
        st.rerun()


SEND_CONFIRM = "_fu_send_confirm"


def send_confirm_token(item: dict, subject: str, message: str) -> str:
    """Which note the "Send to <name>" ask is for: this follow-up, with this subject and text."""
    raw = "\x1f".join((str((item or {}).get("id") or ""), str(subject or ""), str(message or "")))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _test_schedule_block(st, k: str, item: dict, subject: str, message: str, problems: list, view: dict) -> None:
    """ (lab only): schedule one TEST follow-up for a future in-window time. Hidden on live and for real contacts.
 Reuses email_outbox.schedule_time / queue and works with the card's existing Cancel this one control."""
    import jobs_followups

    if not email_send_page.outbox.in_lab() or not jobs_followups.is_test_followup(item):
        return
    if view.get("state") or jobs_followups.held_reason(item):
        return
    addrs = email_send_page.outbox.test_addresses()
    with st.expander("Schedule this TEST note (lab)", expanded=False, key=f"fu_test_sched_open_{k}"):
        picked, why = email_send_page.future_time_picker(st, f"fu_test_sched_{k}")
        if addrs:
            masked = ", ".join(pii_mask.mask_email(a) or a for a in addrs)
            st.caption(f"Test only: goes to {masked} with [TEST] in the subject. Nothing leaves now.")
        else:
            st.warning("No test address is set on this computer (TRT_EMAIL_TEST_TO), so nothing can be scheduled.")
        if st.button("Schedule TEST note", key=f"fu_test_sched_go_{k}", width="stretch",
                     disabled=bool(problems) or bool(why) or not addrs):
            st.session_state.pop(SEND_CONFIRM, None)
            result = jobs_followups.schedule_test_one(
                item, subject, message, picked, now=email_send_page._now())
            st.session_state["fu_flash"] = ("success" if result["scheduled"] else "warning", result["message"])
            st.rerun()


FLASH_SLOT_PX = 72


def render(*, desk: bool = False) -> None:  # pragma: no cover - Streamlit UI
    import streamlit as st

    import ui_style

    ui_style.page_header("Follow-ups")
    import lab_training

    if lab_training.training_board_on():
        st.caption(lab_training.TRAINING_NOTE)
    # New website leads stay on this page even when draft follow-ups are off.
    lead_intake.render_new_leads()
    if not followups.drafts_enabled():
        st.info(
            "Follow-up drafts are turned off on this computer. "
            "Turn them on in this computer's settings, then restart."
        )
        return
    st.html(_CSS)
    flash = st.session_state.pop("fu_flash", "")
    # the result of the last action sits in a slot of fixed height that is always there, so it never
    # pushes the page down under the cursor when it appears or goes.
    #every queue, schedule and refusal result lands here (a refusal as a warning), never inside a card.
    kind, text = flash if isinstance(flash, tuple) else ("success", flash)
    with st.container(height=FLASH_SLOT_PX, border=False, key="fu_flash_slot"):
        if text:
            (st.warning if kind == "warning" else st.success)(text)
    if email_send_page.outbox.campaign_send_on():
        st.caption("One email a month goes to everyone on the list from the card below. Nothing is texted.")
    else:
        st.caption("Drafts only. Nothing is emailed or texted.")
    email_send_page.render_top(st)
    try:
        cfg = followups.load_settings()
    except Exception as exc:
        st.error(str(exc))
        return
    _settings_card(st, cfg)
    # monthly card, step 10 (Nov 20, 2026): the one-person notes live on the Jobs page now, under Follow-ups,
    # where each can be edited and sent to that one person (render_drafts). This page keeps the leads, the monthly
    # email and when notes are drafted.
    st.caption("Follow-up notes are on the Jobs page, under Follow-ups: edit one and send it to that person there.")


def _test_draft_maker(st) -> None:  # pragma: no cover - Streamlit UI (tested through AppTest)
    """: make a follow-up draft for a saved TEST estimate, so the send and Mark done can be tried. Shown only
 when a TEST estimate exists. The draft can only go to the test inbox."""
    rows = followups.test_estimates()
    if not rows:
        return
    with st.expander("TEST follow-up draft", expanded=False, key="fu_test_draft_open", on_change="rerun"):
        st.caption("Makes a practice follow-up note for a TEST job. It can only go to the test inbox, never to a customer.")
        labels = {str(r.get("xlsx")): str(r.get("label") or Path(str(r.get("xlsx"))).name) for r in rows}
        picked = st.selectbox("TEST estimate", list(labels), format_func=lambda p: labels.get(p, p), key="fu_test_pick")
        if st.button("Make TEST draft", key="fu_test_make"):
            try:
                followups.make_test_draft(picked, today=date.today())
            except Exception as exc:
                st.error(str(exc))
            else:
                st.session_state["fu_flash"] = "TEST draft made. It is in the list below."
                st.rerun()


def render_drafts(st, *, desk: bool = True) -> None:  # pragma: no cover - Streamlit UI (tested through AppTest)
    """The follow-up notes, one card a person, on the desk Jobs page ( monthly card, step 10). Each card can be
 edited, skipped, snoozed, copied or marked done, and "Send to <name>" sends that one note to that one person.
 It is drawn inside the Jobs page's Follow-ups section, so it adds no card of its own ( Jobs layout)."""
    import lab_training

    if not followups.drafts_enabled():
        st.caption("Follow-up drafts are turned off on this computer.")
        return
    st.html(_CSS)
    flash = st.session_state.pop("fu_flash", "")
    kind, text = flash if isinstance(flash, tuple) else ("success", flash)
    # the same fixed slot as the Follow-ups page. Without it, "Sent to …", "Draft saved." or
    # "Skipped." appeared above the notes and pushed every card (and its Send button) down under the cursor.
    with st.container(height=FLASH_SLOT_PX, border=False, key="fu_drafts_flash_slot"):
        if text:
            (st.warning if kind == "warning" else st.success)(text)
    try:
        cfg = followups.load_settings()
        followups.load_skip_log()
        items = lab_training.visible_screen_rows(
            followups.due_followups(today=date.today(), test_drafts=True)   # the Follow-ups tab: where they are made
        )
    except Exception as exc:
        st.caption(f"Follow-ups unavailable: {exc}")
        return
    _test_draft_maker(st)
    try:
        no_card = followups.paid_thanks_skipped(today=date.today())
    except Exception:
        no_card = []
    for row in no_card:
        # (Nov 21): a paid invoice with no valid email makes no thank-you card; the reason is said here.
        st.caption(f"No thank-you email for {row.get('customer_name') or 'this customer'}: {row.get('reason')}.")
    labels = [label for label, _kind in _FILTERS]
    if st.session_state.get("fu_filter") not in labels:
        st.session_state["fu_filter"] = "All"
    #a radio that shows the current choice (the old select box could render blank).
    picked = st.radio("Show drafts", labels, key="fu_filter", horizontal=True)
    kind = dict(_FILTERS).get(picked or "All", "")
    if not items:
        st.caption("No follow-ups due.")
        return
    shown = dedupe_review_cards([item for item in items if _matches(item, kind)])
    if not shown:
        st.caption("Nothing in this list.")
        return
    st.caption(f"{len(shown)} draft{'s' if len(shown) != 1 else ''}")
    seen: dict = {}
    for index, item in enumerate(shown):
        n = seen.get(str(item.get("id") or ""), 0)
        seen[str(item.get("id") or "")] = n + 1
        _draft_card(st, index, item, int(cfg["snooze_days"]), key=card_key(item, n), done_index=index)
