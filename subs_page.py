"""Subs page. A list Ed keeps on this computer.

The paid box is the amount that counts toward the $N line. This page
does not read the company book and does not store a tax id. Nothing is sent.
"""

from __future__ import annotations

from datetime import date

import job_books
import subs
from finance_start import finance_year


def render(*, desk: bool = False) -> None:
    import streamlit as st

    import ui_style

    ui_style.page_header("Subs")
    flash = str(st.session_state.pop("subs_flash", "") or "")
    if flash:
        st.success(flash)
    root = job_books.books_root(require=False)
    if root is None:
        st.caption("Books folder is not set, so the sub list was not saved.")
        return
    start = finance_year()
    if "subs_year" not in st.session_state or int(st.session_state.get("subs_year") or 0) < start:
        st.session_state["subs_year"] = max(date.today().year, start)
    with ui_style.desk_card(desk, "subs_list"):
        year = int(st.number_input("Year", min_value=start, max_value=2100, step=1, key="subs_year"))
        rows = subs.load_subs(root)
        report = subs.review_subs(rows, year=year, today=date.today())
        if not report["rows"]:
            st.caption("No subs yet.")
        for row in report["rows"]:
            w9 = row["w9"] or "blank"
            paid = row["year_paid"] or "blank"
            coi = row["coi_expires"] or "blank"
            st.markdown(f"**{row['name']}**")
            st.caption(f"W-9 {w9} · W-9 date {row['w9_on'] or 'blank'} · COI {coi} · Paid {paid}")
            for warning in row["warnings"]:
                st.caption(warning)
        for flag in report["flags"]:
            st.caption(flag)
    names = ["New"] + [row["name"] for row in rows]
    if "subs_pick" not in st.session_state or st.session_state.get("subs_pick") not in names:
        st.session_state["subs_pick"] = "New"

    def _clear_fields() -> None:
        for key in (
            "subs_name",
            "subs_w9",
            "subs_w9_on",
            "subs_w9_on_date",
            "subs_coi",
            "subs_coi_date",
            "subs_paid",
        ):
            st.session_state.pop(key, None)

    def _as_date(value: object):
        text = str(value or "").strip()
        if not text:
            return None
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return None

    def _iso(value: object) -> str:
        if value is None or value == "":
            return ""
        if hasattr(value, "isoformat"):
            return value.isoformat()[:10]
        return str(value)[:10]

    with ui_style.desk_card(desk, "subs_form"):
        st.selectbox("Sub", names, key="subs_pick", on_change=_clear_fields)
        picked = st.session_state.get("subs_pick") or "New"
        current = next((row for row in rows if row["name"] == picked), None)
        if "subs_name" not in st.session_state:
            st.session_state["subs_name"] = "" if current is None else current["name"]
            stored_w9 = "" if current is None else str(current.get("w9") or "")
            st.session_state["subs_w9"] = stored_w9 if stored_w9 in ("yes", "no") else "no"
            st.session_state["subs_w9_on_date"] = None if current is None else _as_date(current.get("w9_on"))
            st.session_state["subs_coi_date"] = None if current is None else _as_date(current.get("coi_expires"))
            year_paid = ""
            if current is not None:
                year_paid = str((current.get("paid") or {}).get(str(year)) or "")
            st.session_state["subs_paid"] = year_paid
        if st.session_state.get("subs_w9") not in ("yes", "no"):
            st.session_state["subs_w9"] = "no"
        st.text_input("Name", key="subs_name")
        st.selectbox("W-9 on file", ["no", "yes"], key="subs_w9")
        w9_on = st.date_input("W-9 date", key="subs_w9_on_date")
        coi_on = st.date_input("Insurance expires", key="subs_coi_date")
        st.text_input("Paid this year", key="subs_paid")
        if st.button("Save sub", key="subs_save"):
            saved_name = str(st.session_state.get("subs_name") or "").strip()
            try:
                subs.save_sub(
                    root,
                    name=saved_name,
                    w9=st.session_state.get("subs_w9") or "no",
                    w9_on=_iso(w9_on),
                    coi_expires=_iso(coi_on),
                    paid=st.session_state.get("subs_paid") or "",
                    year=year,
                    sub_id="" if current is None else current["id"],
                )
            except (subs.SubsError, job_books.JobBooksError) as exc:
                st.error(str(exc))
            else:
                st.session_state["subs_flash"] = f"Saved {saved_name}."
                _clear_fields()
                st.rerun()
        if current is not None and st.button("Remove sub", key="subs_remove"):
            try:
                subs.remove_sub(root, current["id"])
            except job_books.JobBooksError as exc:
                st.error(str(exc))
            else:
                st.session_state["subs_pick"] = "New"
                _clear_fields()
                st.rerun()
