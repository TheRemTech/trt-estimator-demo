"""One website lead on a phone. Shown after the app login when TRT_LEADS_V2 is on.

The address is /?lead=<lead id>. The morning list is /?view=new-leads.
"""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path

import streamlit as st

import customer_store
import job_books
import lead_intake
import leads_v2


def _root() -> Path | None:
    try:
        return job_books.books_root(require=False)
    except job_books.JobBooksError:
        return None


def _go_live() -> date | None:
    text = str(os.environ.get("TRT_LEADS_GO_LIVE") or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def render() -> None:
    root = _root()
    lead_id = str(st.query_params.get("lead") or "").strip()
    if lead_id:
        _render_one(root, lead_id)
        return
    _render_list(root)


def _render_one(root: Path | None, lead_id: str) -> None:
    if root is None:
        st.write("lead not found")
        return
    try:
        view = leads_v2.open_lead(root, lead_id)
    except (lead_intake.LeadIntakeError, customer_store.CustomerStoreError, leads_v2.LeadV2Error):
        st.write("lead not found")
        return
    if not view.get("found"):
        st.write(str(view.get("text") or "lead not found"))
        if view.get("pending") and st.button("Import", key="lead_import", width="stretch"):
            st.rerun()
        return
    st.header(view.get("name") or "Lead")
    phone = str(view.get("phone") or "").strip()
    tel = str(view.get("tel") or "")
    # b3a2bee review: the one-lead page masks the phone too (last 4); the link still dials the full number.
    import pii_mask

    if phone and tel:
        st.link_button(f"Call {pii_mask.mask_phone(phone)}", tel, width="stretch")
    elif phone:
        st.write(pii_mask.mask_phone(phone))
    address = str(view.get("address") or "").strip()
    if address:
        st.write(address)
    message = str(view.get("message") or "").strip()
    if message:
        st.write(message)
    source = str(view.get("source") or "").strip()
    if source:
        st.write(source)
    received = str(view.get("received") or "").strip()
    if received:
        st.write(received)
    if view.get("called"):
        st.button("Called ✓", key="lead_called", disabled=True, width="stretch")
        mark = str(view.get("called_mark") or "").strip()
        if mark:
            st.write(mark)
    elif view.get("can_call") and st.button("Called", key="lead_called", type="primary", width="stretch"):
        try:
            leads_v2.mark_called(root, lead_id)
        except (leads_v2.LeadV2Error, customer_store.CustomerStoreError):
            st.write("Could not save.")
        else:
            st.rerun()


def _render_list(root: Path | None) -> None:
    st.header("New leads")
    if root is None:
        st.write("lead not found")
        return
    try:
        leads = list(lead_intake._load(root).get("leads") or [])
        rows = leads_v2.still_new_leads(
            customer_store.load_customers(),
            leads,
            go_live=_go_live(),
        )
    except (lead_intake.LeadIntakeError, customer_store.CustomerStoreError) as exc:
        st.write(str(exc))
        return
    if not rows:
        st.write("No new website leads.")
        return
    for row in rows[:50]:
        lead_id = str(row.get("lead_id") or "")
        person = leads_v2.customer_for_lead(row, customer_store.load_customers()) or {}
        name = str(person.get("name") or row.get("name") or "Lead")
        phone = str(person.get("phone") or row.get("phone") or "").strip()
        st.subheader(name)
        tel = leads_v2.tel_href(phone)
        if phone and tel:
            #on the list the label shows the last 4 digits; the link still dials. The one-lead page keeps
            # the full number.
            import pii_mask

            st.link_button(f"Call {pii_mask.mask_phone(phone)}", tel, width="stretch")
        if st.button("Open", key=f"lead_open_{lead_id}", width="stretch"):
            st.query_params["lead"] = lead_id
            if "view" in st.query_params:
                del st.query_params["view"]
            st.rerun()
