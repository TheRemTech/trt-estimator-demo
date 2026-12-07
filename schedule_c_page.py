"""Schedule C page. Reads the books folder and the mileage log. Writes neither."""

from __future__ import annotations

from datetime import date

import mileage_log as ml
from decimal import Decimal, InvalidOperation
import schedule_c
from finance_start import finance_year


def dollars(value: object) -> str:
    """: an amount string from the summary ("149837.71") shown as "$N". Display only: the summary,
 the math and the books are not changed. Anything that is not a number is shown as it is."""
    text = str(value if value is not None else "").strip()
    if not text:
        return ""
    try:
        amount = Decimal(text.replace("$", "").replace(",", ""))
    except InvalidOperation:
        return text
    sign = "-" if amount < 0 else ""
    return f"{sign}${abs(amount):,.2f}"


def miles(value: object) -> str:
    """: miles in the vehicle table as "1,497.5" (mileage_log.format_miles, tenths, with a thousands comma).
 Display only. Blank stays blank."""
    text = ml.format_miles(value)
    return f"{Decimal(text):,.1f}" if text else ""


def render() -> None:  # pragma: no cover - Streamlit UI
    import streamlit as st

    import ui_style

    ui_style.page_header("Schedule C")
    st.caption("Year-end totals for TurboTax.")
    if "sched_c_year" not in st.session_state:
        st.session_state["sched_c_year"] = max(date.today().year, finance_year())
    year = int(st.number_input(
        "Year",
        min_value=1990,
        max_value=2100,
        step=1,
        key="sched_c_year",
    ))
    if not schedule_c.year_is_shown(year):
        st.warning(schedule_c.year_page_note(year))
        return
    import training_privacy

    hidden = training_privacy.books_hidden_note()
    if hidden:
        # QS-81: the training board shows training data only; Schedule C reads the company books.
        st.info(hidden)
        return
    root = ml.existing_books_root()
    if root is None:
        st.caption("No books folder is set. Mileage still comes from the log on this computer.")
    for text in ml.irs_rate_warnings(year):
        st.warning(text)
    flash = st.session_state.pop("_sched_c_flash", "")
    if flash == "saved":
        st.success("Rate saved in the mileage log.")
    elif flash == "deleted":
        st.success("Span deleted.")
    stored = ml.irs_rate(year)
    rate = st.text_input(
        "IRS standard mileage rate, dollars per mile",
        value=stored,
        key="sched_c_rate",
        placeholder="IRS rate",
    )
    start = st.text_input(
        "Rate starts",
        value="",
        key="sched_c_rate_start",
        placeholder="YYYY-MM-DD. Leave blank with the end date for the whole year.",
    )
    end = st.text_input(
        "Rate ends",
        value="",
        key="sched_c_rate_end",
        placeholder="YYYY-MM-DD. Leave blank with the start date for the whole year.",
    )
    replace_message = ml.span_replace_message(year)
    replace_spans = False
    if replace_message:
        replace_spans = st.checkbox(replace_message, key="sched_c_rate_replace")
    if st.button("Save rate", key="sched_c_rate_save"):
        try:
            ml.set_irs_rate(year, rate, start, end, replace_spans=replace_spans)
        except ml.MileageLogError as exc:
            st.error(str(exc))
        else:
            st.session_state["_sched_c_flash"] = "saved"
            st.rerun()
    spans = ml.irs_rates_for_year(year)
    if spans:
        st.dataframe(
            [
                {"Starts": row["start"], "Ends": row["end"], "Dollars per mile": row["rate"]}
                for row in spans
            ],
            hide_index=True,
            width="stretch",
        )
        labels = [f"{row['start']} – {row['end']} at {row['rate']}" for row in spans]
        if st.session_state.get("sched_c_rate_span") not in labels:
            st.session_state.pop("sched_c_rate_span", None)
        choice = st.selectbox("Saved span", labels, key="sched_c_rate_span")
        if st.button("Delete this span", key="sched_c_rate_delete"):
            row = next(
                (item for item in spans if f"{item['start']} – {item['end']} at {item['rate']}" == choice),
                None,
            )
            if row is None:
                st.error("That span is not saved.")
            else:
                try:
                    ml.delete_irs_rate_span(year, row["start"], row["end"])
                except ml.MileageLogError as exc:
                    st.error(str(exc))
                else:
                    st.session_state["_sched_c_flash"] = "deleted"
                    st.rerun()
    try:
        summary = schedule_c.summarize(year, root=root)
    except schedule_c.ScheduleCError as exc:
        st.error(str(exc))
        return
    if summary.get("book_note"):
        st.warning(summary["book_note"])
    st.dataframe(
        [
            {
                "Line": row["line"],
                "Name": row["name"],
                "Amount": (
                    ""
                    if summary.get("book_note") and row["amount"] == "0.00"
                    else dollars(row["amount"])
                ) or "—",
                "Detail": row["detail"],
            }
            for row in summary["lines"]
        ],
        hide_index=True,
        width="stretch",
    )
    if summary.get("book_copy"):
        st.caption("Missing lines were read from a copy of the book. Nothing was written to the book.")
    st.caption(summary["form_1099_nec_note"])
    if summary.get("form_1099_nec"):
        st.dataframe(
            [
                {
                    "Name": row["name"],
                    "Amount": dollars(row["amount"]),
                    "Needs a 1099": "Yes" if row.get("needs_1099") == "yes" else "No",
                    "Tax id missing": "Yes" if row.get("missing_tin") == "yes" else "No",
                }
                for row in summary["form_1099_nec"]
            ],
            hide_index=True,
            width="stretch",
        )
    if summary["vehicles"]:
        seen_blank_odo: set[str] = set()
        for row in summary["vehicles"]:
            note = str(row.get("miles_note") or "")
            status = str(row.get("miles_status") or "")
            if not note or status == "exact":
                continue
            if note.startswith("No odometer readings"):
                if note in seen_blank_odo:
                    continue
                seen_blank_odo.add(note)
                st.warning(note)
                continue
            st.warning(f"{row['name']}: {note}")
        st.dataframe(
            [
                {
                    "Vehicle": row["name"],
                    "Business miles this year": miles(row["business_miles"]) or "—",
                    "Miles between readings": miles(row.get("span_business_miles")) or "—",
                    "Odometer miles": miles(row["odometer_miles"]) or "—",
                    "Business percent": schedule_c.vehicle_percent_label(row["business_percent"]),
                    "Counted": {
                        "exact": "Exact",
                        "estimated": "Estimated",
                        "missing": "Missing",
                        "check": "Check readings",
                    }.get(row.get("miles_status") or "", "—"),
                    "Standard deduction": dollars(row["deduction"]) or "—",          #: display only
                }
                for row in summary["vehicles"]
            ],
            hide_index=True,
            width="stretch",
        )
        interest_note = str(summary.get("interest_note") or "")
        if "interest share stays blank" in interest_note and (
            "Estimated." in interest_note or "need a check" in interest_note
        ):
            st.warning(interest_note)
    elif summary["mileage_note"]:
        st.caption(summary["mileage_note"])
    st.download_button(
        "Download Schedule C CSV",
        data=schedule_c.summary_csv_bytes(summary),
        file_name=f"schedule-c-{year}.csv",
        mime="text/csv",
        key="sched_c_dl",
        width="stretch",
    )
