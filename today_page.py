"""Today page. One glance. Nothing is emailed and nothing is written.

Imported website leads are read-only cards on this page. The phone job
list is not changed here. `/?lead=` stays off unless TRT_LEADS_V2 is on.
"""

from __future__ import annotations

from datetime import date

import today_board
import ui_style
from finance_start import finance_year


def desk_today_caption() -> str:
    """What the desk Today list is."""
    return "Leads, money owed, follow-ups, and this week's schedule."


def render(*, phone: bool | None = None, board: dict | None = None) -> None:  # pragma: no cover - Streamlit UI
    import streamlit as st

    ui_style.page_header("Today")
    st.caption(desk_today_caption())
    _dropped_card_links()
    if phone is None:
        phone = _phone()
    year = int(st.number_input(
        "Year",
        min_value=finance_year(),
        max_value=2100,
        value=max(date.today().year, finance_year()),
        step=1,
    ))
    if board is None or int(board.get("year") or year) != year:
        board = today_board.load_board(year, date.today())
    note = " ".join(str(board.get("sample_note") or "").split())
    if note:
        st.caption(note)
    everyday = (
        ("Follow-ups due", _followups),
        ("This week", _week),
        ("Owed to TRT", _owed),
    )
    _imported_website_leads()
    _draw_tiles(everyday, board, phone)
    _draw_settled(board)
    with st.expander("More", expanded=False):
        _draw_tiles(
            (
                ("Open jobs by stage", _stages),
                ("Money in and out", _money),
                ("Open bids", _sent_won),
                ("Miles this year", _miles),
                ("Leads by source", _leads),
            ),
            board,
            phone,
        )
        coming = visible_coming(board)
        if coming:
            st.markdown("**Coming**")
            st.caption("These stay blank until the other work lands. No counts.")
            if phone:
                for item in coming:
                    _coming(item)
            else:
                cols = st.columns(2)
                for index, item in enumerate(coming):
                    with cols[index % 2]:
                        _coming(item)


def _dropped_card_links() -> None:
    import streamlit as st

    import phone_job_view

    lines = phone_job_view.dropped_card_link_lines()
    lines += phone_job_view.refused_tap_lines()
    if not lines:
        return
    st.markdown("**Card links not made**")
    for line in lines:
        st.caption(line)


def _draw_tiles(tiles, board: dict, phone: bool) -> None:
    import streamlit as st

    if phone:
        for title, draw in tiles:
            _card(title, draw, board)
        return
    left, right = st.columns(2)
    for index, (title, draw) in enumerate(tiles):
        with left if index % 2 == 0 else right:
            _card(title, draw, board)


def _card(title: str, draw, board: dict) -> None:
    import streamlit as st

    with st.container(border=True):
        st.markdown(f"**{title}**")
        draw(board)


def visible_coming(board: dict) -> list:
    """Hide the miles card. Mileage Review already has those suggestions.

 The board still carries the title for the export. This page does not draw it.
 """
    hidden = {"Miles to log"}
    found = []
    for item in board.get("coming") or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("title") or "") in hidden:
            continue
        found.append(item)
    return found


def _coming(item: dict) -> None:
    import streamlit as st

    with st.container(border=True):
        st.markdown(f"**{item.get('title') or ''}**")
        st.caption("Coming")
        st.caption(str(item.get("note") or ""))


def _imported_website_leads() -> None:
    """Imported website leads. Read only. No claim and no new intake.

 The phone job list is a different screen and is not changed here.
 A call link is not added. Today did not have one.
 """
    import streamlit as st

    import job_books
    import lead_intake
    import ui_style

    try:
        root = job_books.books_root(require=False)
    except job_books.JobBooksError:
        root = None
    try:
        rows = lead_intake.desk_imported_leads(root)
    except lead_intake.LeadIntakeError:
        return
    import lab_training

    rows = lab_training.visible_people(rows)
    if not rows:
        return
    ui_style.section_label("New website leads")
    shown = rows[:20]
    for index, row in enumerate(shown):
        name = str(row.get("name") or "Lead")
        #the same masking as Follow-ups: the phone's last 4 only; the email is not on this card.
        import pii_mask

        phone = pii_mask.mask_phone(row.get("phone")) or "no phone"
        with st.container(border=True, key=f"desk_imported_lead_{index}"):
            st.markdown(f"**{name}**")
            st.markdown(phone)
            st.caption(str(row.get("kind") or lead_intake.DESK_IMPORTED_KIND))
            bits = []
            source = str(row.get("source") or "").strip()
            when = str(row.get("submitted_at") or "").strip().replace("T", " ")
            if source:
                bits.append(source)
            if when:
                bits.append(when)
            if bits:
                st.caption(" · ".join(bits))
    extra = len(rows) - len(shown)
    if extra:
        st.caption(f"And {extra} more.")


def followup_empty_caption() -> str:
    return "Empty. No follow-ups due."


def followup_action_caption() -> str:
    return "Action. These follow-ups are due."


def schedule_empty_caption() -> str:
    return "Empty. Nothing on the schedule."


def ar_reference_caption() -> str:
    """One reference line. The tile is not the books and not an action."""
    return (
        "For reference. What customers still owe TRT, from 2026 on. "
        "Same dollars as Open Invoices. Separate from the books."
    )


def ar_empty_caption() -> str:
    return "Empty. Nothing owed right now."


def ar_overdue_caption(overdue: int) -> str:
    """Past-due line. Zero overdue stays quiet. A count is the action.

 Reference wording stays on ar_reference_caption so it appears once.
 """
    count = int(overdue or 0)
    if count == 1:
        return "Action. 1 invoice past due."
    if count > 1:
        return f"Action. {count} invoices past due."
    return "Nothing past due."


def followups_block(board: dict, *, today: date | None = None, fallback: dict | None = None,
                    phone: bool = False) -> dict:
    """: Today's "Follow-ups due" uses the Follow-ups page's own list when drafts are on: the same
 followups.due_followups, the same training-board filter (lab_training.visible_screen_rows) and the same
 one-review-ask-per-job rule, so the two pages agree. With drafts off, the board's job-date list as before
 (``fallback``, else the board's own block)."""
    import followups

    if fallback is None:
        fallback = board.get("followups") or {}
    if not followups.drafts_enabled():
        return fallback
    import lab_training

    try:
        # Hand-made TEST drafts are on Today only on lab; never on live's Today page.
        items = lab_training.visible_screen_rows(followups.due_followups(
            today=today or date.today(), test_drafts=followups.lab_shows_test_drafts()))
    except Exception:
        return fallback
    items = followups.one_review_ask_per_job(items)
    if phone:
        items = followups.desk_only(items)      # (Nov 21): nothing about email on the phone
    limit = today_board._FOLLOW_LIMIT
    rows = [{"name": " ".join(str(i.get("customer_name") or "Customer").split()) or "Customer",
             "when": followups.draft_title(i) + (f" · {i.get('due_on')}" if i.get("due_on") else "")}
            for i in items[:limit]]
    return {"rows": rows, "count": len(items), "more": max(0, len(items) - limit)}


def _followups(board: dict) -> None:
    import streamlit as st

    block = followups_block(board, fallback=board.get("followups") or {}, phone=_phone())
    rows = [row for row in (block.get("rows") or []) if isinstance(row, dict)]
    count = int(block.get("count") or 0)
    if count <= 0:
        st.caption(followup_empty_caption())
    else:
        st.caption(followup_action_caption())
        for row in rows:
            name = " ".join(str(row.get("name") or "Customer").split()) or "Customer"
            when = " ".join(str(row.get("when") or "").split())
            st.write(" · ".join(part for part in (name, when) if part))
        more = int(block.get("more") or 0)
        if more:
            st.caption(f"And {more} more.")
    _go("Open Follow-ups", "Follow-ups", "today_open_followups")


def _stages(board: dict) -> None:
    import streamlit as st

    counts = board.get("stages") or {}
    for key, label in today_board.STAGE_LABELS.items():
        st.write(f"{label}: {int(counts.get(key) or 0)}")
    _go("Open Jobs", "Jobs", "today_open_jobs_stages")


def _open_make_invoice(job: dict) -> None:
    import estimator_app

    estimator_app.make_invoice_for_job(job)


def _week(board: dict) -> None:
    import streamlit as st

    block = board.get("week") or {}
    rows = list(block.get("rows") or [])
    if not rows:
        st.caption(schedule_empty_caption())
    for row in rows:
        street = str(row.get("street") or "")
        label = today_board.week_line(row)
        if street:
            st.write(f"{label}")
            st.caption(street)
        else:
            st.write(label)
        caption = " ".join(str(row.get("caption") or "").split())
        if caption:
            st.caption(caption)
        if row.get("make_invoice"):
            st.button(
                "Make invoice",
                key=(
                    "today_make_invoice_"
                    f"{row.get('on_date')}_{row.get('name')}_{row.get('job')}"
                ),
                on_click=_open_make_invoice,
                args=(row,),
            )
    more = int(block.get("more") or 0)
    if more:
        st.caption(f"And {more} more.")


def _ar_money(value: object) -> str:
    """Same cents display as the Invoices total."""
    from money import money as to_money

    got = to_money(value)
    if got is None:
        return "$0.00"
    return f"${got:,.2f}"


def _owed(board: dict) -> None:
    import streamlit as st

    block = board.get("owed") or {}
    st.caption(ar_reference_caption())
    st.write(_ar_money(block.get("total")))
    open_count = int(block.get("open_count") or 0)
    if open_count:
        for key, label in (
            ("current", "Current"),
            ("bucket_30", "30 days"),
            ("bucket_60", "60 days"),
            ("bucket_90", "90+ days"),
        ):
            st.caption(f"{label}: {_ar_money(block.get(key))}")
    overdue = int(block.get("overdue") or 0)
    if open_count:
        st.caption(ar_overdue_caption(overdue))
    else:
        st.caption(ar_empty_caption())
    pending = [row for row in (board.get("payment_not_found") or []) if isinstance(row, dict)]
    if pending:
        import invoice_only_jobs

        st.caption(invoice_only_jobs.NOT_FOUND)
        for row in pending:
            name = str(row.get("customer_name") or row.get("job_key") or "Job")
            bits = [today_board.show_money(row.get("amount")), str(row.get("invoice_date") or "")]
            if row.get("date_from_mtime"):
                bits.append(invoice_only_jobs.FILE_DATE)
            st.write(" · ".join(bit for bit in [name, *bits] if bit))
    _go("Open Invoices", "Invoices", "today_open_invoices")


def _draw_settled(board: dict) -> None:
    """Jobs waiting on a book transaction. Draws nothing until the settled flag is on."""
    import settled_mark

    if not settled_mark.enabled():
        return
    import streamlit as st

    waiting = [row for row in (board.get("waiting_to_post") or []) if isinstance(row, dict)]
    if waiting:
        st.markdown(f"**{today_board.WAITING_TO_POST}**")
        _short_rows(waiting, today_board.waiting_line)


def _short_rows(rows: list, line) -> None:
    import streamlit as st

    shown = rows[:8]
    for row in shown:
        st.write(line(row))
    more = len(rows) - len(shown)
    if more:
        st.caption(f"And {more} more.")


def _money(board: dict) -> None:
    import streamlit as st

    block = board.get("money") or {}
    if block.get("state") == "ok":
        st.write(f"In: {today_board.show_money(block.get('in'))}")
        st.write(f"Out: {today_board.show_money(block.get('out'))}")
        st.write(f"Book difference: {today_board.show_money(block.get('difference'))}")
    note = str(block.get("note") or "")
    if note:
        st.caption(note)


def _sent_won(board: dict) -> None:
    import streamlit as st

    block = board.get("sent_won") or {}
    sent = int(block.get("sent") or 0)
    st.write(f"Open bids: {sent}")
    missing = int(block.get("open_missing") or 0)
    if sent and missing < sent:
        amount = today_board.show_money(block.get("open_total"))
        if amount:
            st.write(amount)
    if missing == 1:
        st.caption("1 open bid has no dollar total.")
    elif missing:
        st.caption(f"{missing} open bids have no dollar total.")
    st.write(f"Won: {int(block.get('won') or 0)}")
    st.write(f"Didn't get: {int(block.get('lost') or 0)}")


def _miles(board: dict) -> None:
    import streamlit as st

    block = board.get("miles") or {}
    st.markdown(f"### {block.get('miles') or '0.0'}")
    trips = int(block.get("trip_count") or 0)
    st.write("1 trip" if trips == 1 else f"{trips} trips")
    percent = str(block.get("percent") or "")
    if percent:
        st.write(f"{percent}% business use")
    note = str(block.get("note") or "")
    if note:
        st.caption(note)
    _go("Open Mileage", "Mileage", "today_open_mileage")


def _leads(board: dict) -> None:
    import streamlit as st

    rows = list(board.get("leads") or [])
    if not rows:
        st.caption("No leads this year.")
        return
    for row in rows:
        st.write(f"{row.get('label')}: {int(row.get('count') or 0)}")


def _go(label: str, page: str, key: str) -> None:
    import streamlit as st

    #a callback sets the page before the rerun, so one click opens it (was a click, then a second run).
    st.button(label, key=key, width="stretch", on_click=_open_page, args=(page,))


def _open_page(page: str) -> None:
    import streamlit as st

    st.session_state["sidebar_page"] = page


def _phone() -> bool:
    try:
        import streamlit as st

        headers = st.context.headers
        ua = str(headers.get("User-Agent") or headers.get("user-agent") or "")
    except Exception:
        ua = ""
    if "iPad" in ua:
        return False
    if "iPhone" in ua or "iPod" in ua:
        return True
    if "Android" in ua and "Mobile" in ua:
        return True
    if "Mobile Safari" in ua:
        return True
    return False
