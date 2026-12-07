"""Draft invoice page. Desktop first, readable at phone width.

Nothing on this page is emailed. No card is charged. GnuCash is not changed.
"""

from __future__ import annotations

import draft_invoice

_CSS = """
<style>
[class*="st-key-di_"] button {
  min-height: 44px;
}
[class*="st-key-di_savebar"] {
  position: sticky;
  bottom: 0;
  z-index: 20;
  background: #fff;
  padding-top: 0.5rem;
}
@media (max-width: 480px) {
  [class*="st-key-di_savebar"] {
    position: fixed;
    left: 0;
    right: 0;
    bottom: 0;
    z-index: 1000;
    background: #fff;
    padding: 0.45rem 0.75rem 0.7rem;
    box-shadow: 0 -1px 0 #E3DCD0;
  }
  [data-testid="stMain"] {
    padding-bottom: 12rem;
  }
  [class*="st-key-di_lines"] [data-testid="stHorizontalBlock"],
  [class*="st-key-di_who"] [data-testid="stHorizontalBlock"],
  [class*="st-key-di_split"] [data-testid="stHorizontalBlock"] {
    flex-wrap: wrap;
  }
  [class*="st-key-di_lines"] [data-testid="column"],
  [class*="st-key-di_who"] [data-testid="column"],
  [class*="st-key-di_split"] [data-testid="column"] {
    width: 100% !important;
    flex: 1 1 100% !important;
  }
  [class*="st-key-di_"] button {
    width: 100%;
  }
}
</style>
"""

_PAY_LABELS = (
    ("check", "Check"),
    ("bank", "Bank transfer"),
    ("card", "Credit card"),
)


def _method_label(method: str) -> str:
    for key, label in _PAY_LABELS:
        if key == method:
            return label
    return "Check"


def _method_key(label: str) -> str:
    for key, text in _PAY_LABELS:
        if text == label:
            return key
    return "check"


def _drop_line(st, index: int) -> None:
    """Take one line off the form and close the gap in the widget keys."""
    count = int(st.session_state.get("di_line_count") or 0)
    kept = []
    for cursor in range(count):
        if cursor == index:
            continue
        kept.append(
            (
                st.session_state.get(f"di_desc_{cursor}", ""),
                st.session_state.get(f"di_qty_{cursor}", "1.00"),
                st.session_state.get(f"di_price_{cursor}", ""),
            )
        )
    for cursor in range(count):
        st.session_state.pop(f"di_desc_{cursor}", None)
        st.session_state.pop(f"di_qty_{cursor}", None)
        st.session_state.pop(f"di_price_{cursor}", None)
    for cursor, (description, quantity, price) in enumerate(kept):
        st.session_state[f"di_desc_{cursor}"] = description
        st.session_state[f"di_qty_{cursor}"] = quantity
        st.session_state[f"di_price_{cursor}"] = price
    st.session_state["di_line_count"] = len(kept)


def _load_form(st, path: str) -> None:
    if st.session_state.get("di_for") == path and "di_customer" in st.session_state:
        return
    existing = draft_invoice.draft_for_estimate(path) if path else None
    if existing:
        pre = existing
    elif path:
        pre = draft_invoice.prefill_from_estimate(path)
    else:
        pre = {}
    st.session_state["di_for"] = path
    st.session_state["di_id"] = str((existing or {}).get("id") or "")
    if existing:
        st.session_state["di_revision"] = draft_invoice._stored_revision(existing)
    else:
        st.session_state["di_revision"] = None
    st.session_state["di_customer"] = str(pre.get("customer_name") or "")
    st.session_state["di_address"] = str(pre.get("customer_address") or "")
    st.session_state["di_phone"] = str(pre.get("customer_phone") or "")
    st.session_state["di_job"] = str(pre.get("job") or "")
    st.session_state["di_deposit"] = str(pre.get("deposit") or "0.00")
    st.session_state["di_progress"] = str(pre.get("progress") or "0.00")
    st.session_state["di_pay"] = _method_label(str(pre.get("pay_method") or "check"))
    lines = list(pre.get("lines") or [])
    st.session_state["di_line_count"] = len(lines)
    for index, line in enumerate(lines):
        st.session_state[f"di_desc_{index}"] = str(line.get("description") or "")
        st.session_state[f"di_qty_{index}"] = str(line.get("quantity") or "1.00")
        st.session_state[f"di_price_{index}"] = str(line.get("unit_price") or "")
    st.session_state["di_error"] = ""
    st.session_state["di_saved"] = ""


def render(*, embedded: bool = False) -> None:  # pragma: no cover
    import streamlit as st

    import ui_style

    if not draft_invoice.draft_invoice_enabled():
        st.info("Draft invoices are turned off on this computer.")
        return

    st.markdown(_CSS, unsafe_allow_html=True)
    if embedded:
        ui_style.section_label("From a saved estimate")
    else:
        ui_style.page_header("Draft invoice")

    raw = str(
        st.session_state.get("draft_estimate_path")
        or st.query_params.get("estimate")
        or ""
    ).strip()
    if not raw:
        st.info("Open a saved estimate, then choose Make draft invoice.")
        return
    if st.session_state.pop("di_reload", None):
        st.session_state.pop("di_for", None)
    try:
        path = str(draft_invoice.estimate_in_books(raw))
        _load_form(st, path)
    except draft_invoice.DraftInvoiceError as exc:
        st.error(str(exc))
        return
    pending = st.session_state.pop("di_remove_at", None)
    if pending is not None:
        _drop_line(st, int(pending))
    if st.session_state.pop("di_stale_notice", None):
        st.session_state["di_error"] = draft_invoice.STALE_MESSAGE
        st.session_state["di_saved"] = ""

    if st.session_state.get("di_id"):
        st.caption("This draft is linked to the estimate.")
    else:
        st.caption("Not saved yet. Saving links this draft to the estimate.")

    estimate_name = ""
    try:
        estimate_name = str(
            draft_invoice.prefill_from_estimate(path).get("customer_name") or ""
        )
    except draft_invoice.DraftInvoiceError:
        estimate_name = ""
    if draft_invoice.customer_list_note(estimate_name):
        st.info(draft_invoice.CUSTOMER_MISSING)

    with st.container(key="di_who"):
        left, right = st.columns(2)
        with left:
            st.text_input("Customer", key="di_customer")
            st.text_input("Phone", key="di_phone")
        with right:
            st.text_input("Job address", key="di_address")
            st.text_input("Job", key="di_job")

    count = int(st.session_state.get("di_line_count") or 0)
    collected: list[dict] = []
    with st.container(key="di_lines"):
        st.markdown("**Lines**")
        for index in range(count):
            desc_col, qty_col, price_col = st.columns([4, 1, 1])
            with desc_col:
                description = st.text_input("Description", key=f"di_desc_{index}")
            with qty_col:
                quantity = st.text_input("Qty", key=f"di_qty_{index}")
            with price_col:
                price = st.text_input("Price", key=f"di_price_{index}")
            collected.append(
                {"description": description, "quantity": quantity, "unit_price": price}
            )
            try:
                line = draft_invoice.normalize_line(collected[-1])
                st.caption(f"Line total ${line['total']}")
            except draft_invoice.DraftInvoiceError:
                st.caption("Enter a quantity and a price.")
            if st.button("Remove", key=f"di_remove_{index}"):
                st.session_state["di_remove_at"] = index
                st.session_state["di_saved"] = ""
                st.session_state["di_error"] = ""
                st.rerun()
        if st.button("Add a line", key="di_add"):
            nxt = count
            st.session_state[f"di_desc_{nxt}"] = ""
            st.session_state[f"di_qty_{nxt}"] = "1.00"
            st.session_state[f"di_price_{nxt}"] = ""
            st.session_state["di_line_count"] = nxt + 1
            st.rerun()

    with st.container(key="di_split"):
        dep_col, prog_col = st.columns(2)
        with dep_col:
            deposit = st.text_input("Deposit", key="di_deposit")
        with prog_col:
            progress = st.text_input("Progress billing", key="di_progress")

    st.radio(
        "How they pay",
        [label for _key, label in _PAY_LABELS],
        key="di_pay",
        horizontal=True,
    )
    method = _method_key(str(st.session_state.get("di_pay") or "Check"))
    preview_error = ""
    try:
        split = draft_invoice.split_amounts(collected, deposit, progress)
        st.caption(f"Balance due ${split['balance']}")
        note = draft_invoice.card_fee_note(split["balance"], method)
        if note:
            st.info(note)
    except draft_invoice.DraftInvoiceError as exc:
        preview_error = str(exc)

    with st.container(key="di_savebar"):
        slot = st.empty()
        if preview_error:
            slot.error(preview_error)
        elif st.session_state.get("di_error"):
            slot.error(st.session_state["di_error"])
        elif st.session_state.get("di_saved"):
            slot.success(st.session_state["di_saved"])
        if st.button("Save draft", type="primary", key="di_save"):
            try:
                fields = dict(
                    lines=collected,
                    deposit=deposit,
                    progress=progress,
                    pay_method=method,
                    customer_name=str(st.session_state.get("di_customer") or ""),
                    customer_address=str(st.session_state.get("di_address") or ""),
                    customer_phone=str(st.session_state.get("di_phone") or ""),
                    job=str(st.session_state.get("di_job") or ""),
                    expected_revision=st.session_state.get("di_revision"),
                )
                if st.session_state.get("di_id"):
                    saved = draft_invoice.update_draft(st.session_state["di_id"], **fields)
                else:
                    saved = draft_invoice.create_draft(path, **fields)
                applied = [draft_invoice.normalize_line(item) for item in saved["lines"]]
                wanted = [draft_invoice.normalize_line(item) for item in collected]
                if applied != wanted:
                    raise draft_invoice.DraftInvoiceError(draft_invoice.STALE_MESSAGE)
                st.session_state["di_id"] = saved["id"]
                st.session_state["di_revision"] = saved["revision"]
                st.session_state["di_saved"] = (
                    "Save draft stored this draft. "
                    "It is not a company invoice, and no job folder was created."
                )
                st.session_state["di_error"] = ""
                st.rerun()
            except draft_invoice.DraftInvoiceError as exc:
                st.session_state["di_error"] = str(exc)
                st.session_state["di_saved"] = ""
                if str(exc) == draft_invoice.STALE_MESSAGE:
                    st.session_state["di_reload"] = True
                    st.session_state["di_stale_notice"] = True
                    st.rerun()
                slot.error(str(exc))
