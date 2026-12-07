"""Year-end tax page. Reads a copy of the book. Writes nothing to the book."""

from __future__ import annotations

from datetime import date

import year_end_tax as tax


def _dollars(value: object) -> str:
    """ / session 7 (b): an amount as dollars ("$N"), the same display as Schedule C. Display only:
 the summary, the math and the books are not changed."""
    import schedule_c_page

    return schedule_c_page.dollars(value)


def _md(text: str) -> str:
    """: a line with amounts, safe for Streamlit markdown. Two "$" in one line are read as math (the amounts
 lost their "$" and a code-like highlight ran across the text), so each "$" is escaped. Display only."""
    return str(text).replace("$", "\\$")


def _miles(value: object) -> str:
    """Miles as "1,497.5", the same display as Schedule C. Display only."""
    import schedule_c_page

    return schedule_c_page.miles(value)


def render(*, desk: bool = False) -> None:  # pragma: no cover - Streamlit UI
    import streamlit as st

    import mileage_log as ml
    import ui_style

    if not tax.year_end_enabled():
        st.info("The year-end summary is turned off on this computer.")
        return
    ui_style.page_header("Year-end")
    st.caption(tax.PAGE_CAPTION)
    import training_privacy

    hidden = training_privacy.books_hidden_note()
    if hidden:
        # QS-81: the training board shows training data only; Year-end reads the company books and its saved answers.
        st.info(hidden)
        return
    year = int(st.number_input("Year", min_value=tax.FIRST_YEAR, max_value=2100, value=_default_year(), step=1))
    with ui_style.desk_card(desk, "year_end_answers"):
        _answers_form(year)
    link_left, link_right = st.columns(2)
    with link_left:
        if st.button("Open Schedule C", key="year_end_open_schedule_c", width="stretch"):
            st.session_state["sidebar_page"] = "Schedule C"
            st.rerun()
    with link_right:
        if st.button("Open Mileage", key="year_end_open_mileage", width="stretch"):
            st.session_state["sidebar_page"] = "Mileage"
            st.rerun()
    root = ml.existing_books_root()
    if root is None:
        st.warning("No books folder is set, so the book was not read.")
        return
    found, book_note = tax.choose_book(root, year)
    if found is None:
        st.warning(book_note or f"No {year} books yet.")
        return
    try:
        subs = _load_subs()
        summary = tax.summarize(
            year,
            found,
            settings=tax.load_settings(),
            subs=subs,
            books_root=root,
        )
    except tax.YearEndTaxError as exc:
        st.error(str(exc))
        return
    if summary.get("ready"):
        st.success(_md(f"Net to review: {_dollars(summary.get('net')) or ''}"))
    else:
        st.warning(f"Net to review: not ready yet. {tax.NOT_READY_LINE}")      #: the same title
    for flag in summary.get("flags") or []:
        st.error(flag)
    with st.expander("More", expanded=False):
        st.caption("The same lines stay here for this download. Read them on Schedule C.")
        tie = summary.get("tie_out") or {}
        st.caption(_md(
            f"Book income {_dollars(tie.get('book_income')) or ''}. "
            f"Book expenses {_dollars(tie.get('book_expense')) or ''}. "
            f"Tie-out difference {_dollars(tie.get('difference')) or ''}."
        ))
        st.dataframe(
            [
                {
                    "Line": row["line"],
                    "Name": row["name"],
                    "Amount": _dollars(row["amount"]),
                    "Detail": row["detail"],
                }
                for row in summary["lines"]
            ],
            hide_index=True,
            width="stretch",
        )
        if summary.get("vehicles"):
            st.subheader("Vehicle")
            st.dataframe(
                [
                    {
                        "Vehicle": row["name"],
                        "Business miles": _miles(row["business_miles"]),
                        "Odometer miles": _miles(row["odometer_miles"]),
                        "Business percent": tax_percent(row),
                        "Counted": _state_label(row.get("miles_status") or ""),
                        "Standard deduction": _dollars(row["deduction"]),          #: display only
                    }
                    for row in summary["vehicles"]
                ],
                hide_index=True,
                width="stretch",
            )
        elif summary.get("mileage_note"):
            st.caption(summary["mileage_note"])
    with ui_style.desk_card(desk, "year_end_open"):
        st.subheader(tax.OPEN_LINES_TITLE)
        st.dataframe(
            [
                {
                    "Item": row["label"],
                    "State": _state_label(row["state"]),
                    "Amount": _dollars(row["amount"]),
                    "Detail": row["detail"],
                }
                for row in summary["needs_ed"]
            ],
            hide_index=True,
            width="stretch",
        )
    with ui_style.desk_card(desk, "year_end_tax"):
        st.subheader("Estimated tax")
        st.caption("These are not expenses.")
        if summary.get("estimated_tax"):
            st.dataframe(
                [{"Agency": row["agency"], "Amount": _dollars(row["amount"]), "Note": row["note"]} for row in summary["estimated_tax"]],
                hide_index=True,
                width="stretch",
            )
        else:
            st.caption("No estimated tax payments were found in owner draws.")
        if summary.get("other_draws"):
            st.caption(_md(f"Other owner draws {_dollars(summary['other_draws'])}. Not a deduction."))
    with ui_style.desk_card(desk, "year_end_1099"):
        st.subheader("1099-NEC")
        nec = summary.get("form_1099_nec") or {}
        if nec.get("none"):
            st.caption(nec.get("note") or "None.")
        else:
            st.dataframe(
                [
                    {
                        "Name": row["recipient_name"],
                        "Box 1": _dollars(row["box1_amount"]),
                        "At or over $600": row["needs_1099"],
                        "TIN missing": row["missing_tin"],
                        "TIN last 4": row["tin_last4"],
                    }
                    for row in nec.get("rows") or []
                ],
                hide_index=True,
                width="stretch",
            )
    st.download_button(
        "Download CSV",
        data=tax.summary_csv_bytes(summary),
        file_name=download_name(year, "csv"),
        mime="text/csv",
        key="year_end_csv",
        width="stretch",
    )
    st.download_button(
        "Download PDF",
        data=tax.summary_pdf(summary),
        file_name=download_name(year, "pdf"),
        mime="application/pdf",
        key="year_end_pdf",
        width="stretch",
    )


def tax_percent(row: dict) -> str:
    import schedule_c

    label = schedule_c.vehicle_percent_label(row.get("business_percent"))
    if not label or label == schedule_c.vehicle_percent_label(""):
        return ""
    return label


def download_name(year: int, kind: str) -> str:
    """CSV and PDF names for this year."""
    ext = "pdf" if str(kind).strip().casefold() == "pdf" else "csv"
    return f"year-end-{int(year)}.{ext}"


def _state_label(state: str) -> str:
    return {
        "needs_ed": "Not answered",
        "answered": "Answered",
        "clear": "Nothing in the book",
        "exact": "Exact",
        "estimated": "Estimated",
        "missing": "Missing",
        "check": "Check readings",
    }.get(state, state or "")


def _default_year() -> int:
    today = date.today().year
    if today < tax.FIRST_YEAR:
        return tax.FIRST_YEAR
    return today


def _answers_form(year: int) -> None:
    import streamlit as st

    current = tax.load_settings()
    st.subheader("Your answers")
    materials = st.selectbox(
        "Materials",
        ["Not chosen yet", "Part III, cost of goods", "Line 22, supplies"],
        index={"cogs": 1, "supplies": 2}.get(current.get("materials") or "", 0),
        key="year_end_materials",
    )
    sqft = st.text_input(
        "Home office square feet",
        value=_show(current.get("home_office_sqft")),
        key="year_end_sqft",
        placeholder="Leave blank until you know.",
    )
    phone = st.text_input(
        "Phone amount",
        value=_show(current.get("phone_amount")),
        key="year_end_phone",
        placeholder="Leave blank to hold the account.",
    )
    software = st.text_input(
        "Software and apps amount",
        value=_show(current.get("software_amount")),
        key="year_end_software",
    )
    software_line = st.selectbox(
        "Software line",
        ["Not chosen yet", "Line 27a, other expenses", "Line 18, office expense"],
        index={"27a": 1, "18": 2}.get(current.get("software_line") or "", 0),
        key="year_end_software_line",
    )
    insurance = st.selectbox(
        "Insurance",
        ["Not chosen yet", "Business liability", "Truck insurance"],
        index={"liability": 1, "truck": 2}.get(current.get("insurance") or "", 0),
        key="year_end_insurance",
    )
    personal = st.selectbox(
        "Business purchases paid personally",
        ["Not answered", "Yes", "No"],
        index={"yes": 1, "no": 2}.get(current.get("personal_purchases") or "", 0),
        key="year_end_personal",
    )
    received = st.selectbox(
        "1099-NEC or 1099-K received by TRT",
        ["Not answered", "Yes", "No"],
        index={"yes": 1, "no": 2}.get(current.get("received_1099") or "", 0),
        key="year_end_received",
    )
    interest = st.text_input(
        f"Truck loan interest ({year} statement)",
        value=_show(current.get("statement_interest")),
        key="year_end_interest",
        placeholder="Leave blank until the statement.",
    )
    if st.button("Save answers", key="year_end_save", width="stretch"):
        try:
            tax.save_settings({
                "materials": {"Part III, cost of goods": "cogs", "Line 22, supplies": "supplies"}.get(materials, ""),
                "home_office_sqft": sqft,
                "phone_amount": phone,
                "software_amount": software,
                "software_line": {"Line 27a, other expenses": "27a", "Line 18, office expense": "18"}.get(software_line, ""),
                "insurance": {"Business liability": "liability", "Truck insurance": "truck"}.get(insurance, ""),
                "personal_purchases": {"Yes": "yes", "No": "no"}.get(personal, ""),
                "received_1099": {"Yes": "yes", "No": "no"}.get(received, ""),
                "statement_interest": interest,
            })
        except tax.YearEndTaxError as exc:
            st.error(str(exc))
        else:
            st.success("Answers saved.")


def _show(value: object) -> str:
    text = str(value or "").strip()
    if text in {"", "0.00"}:
        return ""
    return text


def _load_subs() -> list[dict]:
    import csv
    import os
    from pathlib import Path

    raw = os.environ.get("TRT_YEAR_END_SUBS", "").strip()
    if not raw:
        return []
    path = Path(raw)
    if not path.is_file():
        return []
    with path.open(encoding="utf-8", newline="") as handle:
        return [dict(row) for row in csv.DictReader(handle)]
