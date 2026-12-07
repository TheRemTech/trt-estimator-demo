"""Callbacks after a job is closed. A blank warranty date is not a window.

Saving a row does not change the quote, the invoice, or Closed.
Nothing is emailed.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import job_books
import job_ops
import saved_estimates


def render_job(work_dir: Path, *, key_prefix: str) -> None:
    import streamlit as st

    st.markdown("**Callbacks**")
    st.caption(
        "A blank warranty date does not check a window. "
        "Saving a callback does not change the quote, the invoice, or Closed."
    )
    today = date.today()
    for item in job_ops.load_callbacks(work_dir):
        if item.get("done"):
            continue
        st.write(f"{item['problem']} · called {item['called_on']}")
        warranty = item.get("warranty_until") or "blank"
        st.caption(f"Warranty {warranty}")
        flag = job_ops.warranty_flag(item, today)
        if flag:
            st.caption(flag)
        if st.button("Mark done", key=f"{key_prefix}_cb_done_{item['id']}"):
            try:
                job_ops.set_callback_done(work_dir, item["id"], True)
            except ValueError as exc:
                st.error(str(exc))
            else:
                st.rerun()
    problem_key = f"{key_prefix}_cb_problem"
    called_key = f"{key_prefix}_cb_called"
    warranty_key = f"{key_prefix}_cb_warranty"
    if st.session_state.pop(f"{key_prefix}_cb_clear", False):
        for key in (problem_key, called_key, warranty_key):
            st.session_state.pop(key, None)
    if problem_key not in st.session_state:
        st.session_state[problem_key] = ""
    if called_key not in st.session_state:
        st.session_state[called_key] = ""
    if warranty_key not in st.session_state:
        st.session_state[warranty_key] = ""
    st.text_input("What went wrong", key=problem_key)
    st.text_input("Customer called", key=called_key, placeholder="YYYY-MM-DD")
    st.text_input("Warranty until", key=warranty_key, placeholder="YYYY-MM-DD, or blank")
    if st.button("Save callback", key=f"{key_prefix}_cb_save"):
        try:
            job_ops.add_callback(
                work_dir,
                st.session_state.get(problem_key) or "",
                st.session_state.get(called_key) or "",
                st.session_state.get(warranty_key) or "",
            )
        except ValueError as exc:
            st.error(str(exc))
        else:
            st.session_state[f"{key_prefix}_cb_clear"] = True
            st.rerun()


def render_open(root: Path | None = None) -> None:
    """Open callbacks across jobs. Closed jobs stay on the list."""
    import streamlit as st

    if root is None:
        root = job_books.books_root(require=False)
    if root is None:
        return
    try:
        records = saved_estimates.list_jobs(status="all", root=root)
        rows = job_ops.open_callbacks(records, today=date.today())
    except (job_books.JobBooksError, OSError) as exc:
        st.caption(f"Callbacks are unavailable: {exc}")
        return
    st.markdown("**Open callbacks**")
    if not rows:
        st.caption("No open callbacks.")
        return
    st.caption("Closed jobs stay on this list.")
    for row in rows[:20]:
        who = row["customer"] or "Job"
        label = f"**{who}**"
        if row["job"]:
            label = f"{label} · {row['job']}"
        if row["status"]:
            label = f"{label} · {row['status']}"
        st.markdown(f"{label} · {row['problem']} · called {row['called_on']}")
        if row["flag"]:
            st.caption(row["flag"])
        if st.button("Mark done", key=f"jobs_cb_done_{row['id']}"):
            try:
                job_ops.set_callback_done(Path(row["work_dir"]), row["id"], True)
            except ValueError as exc:
                st.error(str(exc))
            else:
                st.rerun()
    if len(rows) > 20:
        st.caption(f"Showing 20 of {len(rows)}.")
