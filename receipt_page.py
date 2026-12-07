"""Receipt photo page. Phone-first. Drafts only.

The photo and the JSON are written by receipt_capture. Nothing here writes
a file, emails anyone, or opens GnuCash.
"""

from __future__ import annotations

import hashlib

import receipt_capture as rc
from money import money

NONE = "(none)"
_WHERES = ("Job materials", "Business expense", "Personal")
_TAGS = ("Job", "Overhead", "Personal")
_USE_LABELS = ("Main truck", "Ram dump truck", "Equipment")

_CSS = """
<style>
[class*="st-key-rcpt_"] input {
  min-height: 44px;
}
[class*="st-key-rcpt_save_btn"] button,
[class*="st-key-rcpt_anyway_btn"] button,
[class*="st-key-rcpt_add_line"] button,
[class*="st-key-rcpt_csv_btn"] button {
  min-height: 3.25rem;
}
@media (max-width: 480px) {
  [class*="st-key-rcpt_savebar"] {
    position: fixed;
    left: 0;
    right: 0;
    bottom: 0;
    z-index: 1000;
    background: #F7F5F2;
    padding: 0.45rem 0.75rem 0.7rem;
    box-shadow: 0 -1px 0 #E3DCD0;
  }
  [data-testid="stMain"] {
    padding-bottom: 14rem;
  }
}
</style>
"""

_KEYPAD = """
<script>
const markReceiptMoney = () => {
  const doc = window.parent.document || document;
  const roots = doc.querySelectorAll(
    '[class*="st-key-rcpt_total"], [class*="st-key-rcpt_tax"], [class*="st-key-rcpt_amt_"]'
  );
  roots.forEach((root) => {
    root.querySelectorAll("input").forEach((el) => {
      el.setAttribute("inputmode", "decimal");
    });
  });
};
markReceiptMoney();
setTimeout(markReceiptMoney, 400);
</script>
"""


def _picked(label: str, choices: list[dict]) -> dict | None:
    if not label or label == NONE:
        return None
    for row in choices:
        if row["label"] == label:
            return row
    return None


def render(*, desk: bool = False) -> None:  # pragma: no cover - Streamlit UI
    import streamlit as st

    import ui_style

    ui_style.page_header("Receipts")
    st.html(_CSS)
    st.html(_KEYPAD, unsafe_allow_javascript=True)
    st.caption("Cash and non-Home Depot buys.")
    try:
        root = rc.open_books_root()
    except rc.ReceiptError as exc:
        st.error(str(exc))
        return
    _capture_card(st, root)
    with ui_style.desk_card(desk, "receipts_drafts"):
        _list_card(st, root)


def _capture_card(st, root) -> None:
    import ui_style

    if st.session_state.pop("rcpt_clear", False):
        kept_flash = st.session_state.get("rcpt_flash", "")
        for key in list(st.session_state.keys()):
            if key == "rcpt_clear":
                continue
            if key.startswith("rcpt_"):
                st.session_state.pop(key, None)
        if kept_flash:
            st.session_state["rcpt_flash"] = kept_flash

    job_key, _work = _job_filter(st)
    if job_key and "rcpt_job" not in st.session_state:
        st.session_state["rcpt_job"] = job_key
        st.session_state["rcpt_tag"] = "Job"

    ui_style.section_label("Snap or upload")
    reader_ok = rc.reader_available()
    with st.container(border=True):
        if not reader_ok:
            st.warning(rc.READER_MISSING)
        #the browser asks for the camera the first time.
        st.caption("Your browser will ask to use the camera. Choose Allow to snap the receipt; "
                   "you can also upload a photo instead.")
        camera = st.camera_input("Snap the receipt", key="rcpt_camera")
        upload = st.file_uploader(
            "Or upload a photo",
            type=["jpg", "jpeg", "png", "webp"],
            key="rcpt_upload",
        )
        photo = camera or upload
        if photo is None:
            if reader_ok:
                flash = st.session_state.pop("rcpt_flash", "")
                if flash:
                    st.success(flash)
                return
            st.caption("Type the store, date, total, and tax below. A photo is optional.")
            _start_blank(st)
            _fields(st, root, None)
            return
        data = photo.getvalue()
        digest = hashlib.sha256(data).hexdigest()
        if st.session_state.get("rcpt_digest") != digest:
            try:
                read = rc.read_receipt_image(data)
            except rc.ReceiptError as exc:
                st.error(str(exc))
                return
            st.session_state["rcpt_digest"] = digest
            st.session_state["rcpt_note"] = read["note"]
            st.session_state["rcpt_text"] = read["text"]
            if read["store"] or read["total"]:
                st.session_state["rcpt_store"] = read["store"]
                st.session_state["rcpt_total"] = read["total"]
                st.session_state["rcpt_tax"] = read["tax"]
                st.session_state["rcpt_lines"] = [
                    {
                        "description": read["store"] or "Receipt",
                        "amount": read["total"],
                        "where": "Job materials",
                    }
                ]
                st.session_state["rcpt_checked"] = False
                st.session_state["rcpt_force"] = False
                for key in list(st.session_state.keys()):
                    if key.startswith(("rcpt_desc_", "rcpt_amt_", "rcpt_where_", "rcpt_line_")):
                        st.session_state.pop(key, None)
                from datetime import date as _date

                st.session_state["rcpt_date"] = (
                    _as_date(read["date"]) if read["date"] else _date.today()
                )
            else:
                _start_blank(st)
        note = st.session_state.get("rcpt_note") or ""
        if note and note != rc.READER_MISSING:
            st.info(note)
        st.image(data, caption="Check this against the paper receipt.", width="stretch")
        seen = st.session_state.get("rcpt_text") or ""
        if seen:
            with st.expander("What the reader saw"):
                st.text(seen[:4000])
        _fields(st, root, data)


def _fields(st, root, data: bytes | None) -> None:
    from datetime import date

    store = st.text_input("Store", key="rcpt_store")
    if "rcpt_date" not in st.session_state:
        st.session_state["rcpt_date"] = date.today()
    when = st.date_input("Date", key="rcpt_date")
    total = st.text_input("Total", key="rcpt_total", placeholder="0.00")
    if "rcpt_tax" not in st.session_state:
        st.session_state["rcpt_tax"] = ""
    if "rcpt_invoice" not in st.session_state:
        st.session_state["rcpt_invoice"] = ""
    if "rcpt_tag" not in st.session_state:
        st.session_state["rcpt_tag"] = "Job"
    tax = st.text_input("Tax", key="rcpt_tax", placeholder="0.00")
    invoice = st.text_input(
        "Receipt number",
        key="rcpt_invoice",
        placeholder="Optional",
    )
    tag = st.radio("This receipt is for", list(_TAGS), key="rcpt_tag", horizontal=True)
    if tag == "Job":
        _suggest_job(st, root)
    job_key, work, bucket = _target(st, root, tag)
    with st.expander("Split this receipt", expanded=False):
        _lines(st, root, tag, job_key, work, store)
        st.caption(
            "Split a receipt when one stop covers two things. "
            "Each line can go to a different job. "
            "Fuel, repairs, insurance, and upkeep for the main truck are not deductible. "
            "The main truck uses the IRS standard mileage rate. "
            "Equipment fuel can stay on the job. The Ram dump truck is actual cost. "
            "Groceries are personal and go to owner draw, not an expense. "
            "Tax stays inside the total and is split across the lines."
        )
        tax_note = _tax_caption(st)
        if tax_note:
            st.caption(tax_note)
    _save_bar(st, root, data, store, when, total, tax, invoice, tag, job_key, work, bucket)


def _suggest_job(st, root) -> None:
    """Offer one job. The button only fills the picker. It does not save."""
    if st.session_state.get("rcpt_pick") not in (None, "", NONE):
        return
    choices = _suggest_choices(root)
    if not choices:
        return
    text = " ".join(
        str(part or "")
        for part in (
            st.session_state.get("rcpt_text"),
            st.session_state.get("rcpt_store"),
            st.session_state.get("rcpt_note"),
        )
    )
    hint = rc.suggest_job_match(text, choices)
    job = hint.get("job") if isinstance(hint, dict) else None
    if not isinstance(job, dict):
        return
    label = str(job.get("label") or "").strip()
    if not label:
        return
    why = str(hint.get("why") or "A job you could use.")
    st.info(why + " Tap Use this job if it is the right one. Nothing is saved yet.")
    if st.button("Use this job", key="rcpt_use_suggest", width="stretch"):
        st.session_state["rcpt_pick"] = label
        if job.get("job_key"):
            st.session_state["rcpt_job"] = str(job.get("job_key") or "")


def _suggest_choices(root) -> list[dict]:
    """Job folders, newest year first, with a customer name when the estimate has one."""
    choices = list(rc.list_job_choices(root))
    by_key: dict[str, dict] = {}
    try:
        import saved_estimates

        for rec in saved_estimates.list_jobs(root=root):
            if not isinstance(rec, dict):
                continue
            key = str(rec.get("job_key") or "").strip()
            if key and key not in by_key:
                by_key[key] = rec
    except Exception:
        by_key = {}
    enriched = []
    for row in choices:
        rec = by_key.get(str(row.get("job_key") or "")) or {}
        enriched.append(
            {
                **row,
                "customer_name": rec.get("customer_name") or "",
                "address": rec.get("customer_address") or "",
            }
        )
    enriched.sort(key=lambda row: str(row.get("year") or ""), reverse=True)
    return enriched


def _target(st, root, tag: str) -> tuple[str, str, str]:
    job_key = ""
    work = ""
    bucket = ""
    if tag == "Job":
        choices = rc.list_job_choices(root)
        labels = [NONE] + [row["label"] for row in choices]
        if st.session_state.get("rcpt_pick") not in labels:
            st.session_state["rcpt_pick"] = NONE
        pick = st.selectbox("Job folder", labels, key="rcpt_pick", filter_mode=None)
        typed = st.text_input(
            "Job key",
            key="rcpt_job",
            placeholder="Optional. A typed folder name is used.",
        )
        chosen = _picked(pick, choices)
        if typed.strip():
            job_key = typed.strip()
            work = chosen["work"] if chosen and chosen["job_key"] == job_key else ""
        elif chosen:
            job_key = chosen["job_key"]
            work = chosen["work"]
    elif tag == "Overhead":
        buckets = ["cash"] + sorted(name for name in rc._OVERHEAD_BUCKETS if name != "cash")
        if st.session_state.get("rcpt_bucket") not in buckets:
            st.session_state["rcpt_bucket"] = "cash"
        bucket = st.selectbox("Overhead folder", buckets, key="rcpt_bucket", filter_mode=None)
    else:
        st.caption("Personal receipts are owner draw. They are not an expense.")
    return job_key, work, bucket


def _lines(st, root, tag: str, job_key: str, work: str, store: str = "") -> None:
    rows = list(st.session_state.get("rcpt_lines") or [])
    if not rows:
        rows = [{"description": "", "amount": "", "where": "Job materials"}]
    st.session_state["rcpt_lines"] = rows
    locked = tag == "Personal"
    choices = rc.list_job_choices(root)
    labels = [NONE] + [row["label"] for row in choices]
    for index, row in enumerate(rows):
        where_key = f"rcpt_where_{index}"
        desc_key = f"rcpt_desc_{index}"
        amt_key = f"rcpt_amt_{index}"
        if desc_key not in st.session_state:
            st.session_state[desc_key] = row.get("description") or ""
        if amt_key not in st.session_state:
            st.session_state[amt_key] = row.get("amount") or ""
        if where_key not in st.session_state:
            st.session_state[where_key] = row.get("where") or "Job materials"
        st.text_input(f"Line {index + 1}", key=desc_key, placeholder="Lumber, groceries")
        st.text_input("Amount", key=amt_key, placeholder="0.00")
        desc_now = st.session_state.get(desc_key) or ""
        use_now = _vehicle_input(st, index, desc_now, locked, store)
        if locked:
            st.caption("Owner draw")
        elif use_now == "main":
            st.caption(
                "The main truck uses the IRS standard mileage rate. This line is not deductible."
            )
            st.session_state[where_key] = "Personal"
        else:
            choices_where = rc.line_where_choices(desc_now, use_now, store=store)
            if st.session_state.get(where_key) not in choices_where:
                st.session_state[where_key] = choices_where[0]
            st.selectbox("Where this line goes", list(choices_where), key=where_key, filter_mode=None)
            if st.session_state.get(where_key) == "Job materials":
                _line_job_inputs(st, index, row, choices, labels, job_key, work)
    if st.button("Add a line", key="rcpt_add_line", width="stretch"):
        _remember_lines(st)
        st.session_state["rcpt_lines"].append(
            {"description": "", "amount": "", "where": "Personal" if locked else "Job materials"}
        )
        st.rerun()


def _vehicle_input(st, index: int, description: str, locked: bool, store: str = "") -> str:
    """Ask which vehicle when the line is fuel, upkeep, or a repair."""
    use_key = f"rcpt_use_{index}"
    if locked or not rc.needs_vehicle(description, store=store):
        return ""
    labels = rc.vehicle_choices(description, store=store)
    if st.session_state.get(use_key) not in labels:
        st.session_state[use_key] = rc.default_vehicle_label(description, store=store)
    st.selectbox("Vehicle", list(labels), key=use_key, filter_mode=None)
    return rc.normalize_use(st.session_state.get(use_key))


def _line_job_inputs(st, index: int, row: dict, choices: list[dict], labels: list[str], job_key: str, work: str) -> None:
    pick_key = f"rcpt_line_pick_{index}"
    type_key = f"rcpt_line_key_{index}"
    if pick_key not in st.session_state:
        st.session_state[pick_key] = _job_label(
            choices,
            row.get("job_key") or job_key,
            row.get("work") if row.get("job_key") else work,
        )
    if st.session_state.get(pick_key) not in labels:
        st.session_state[pick_key] = NONE
    st.selectbox("Job for this line", labels, key=pick_key, filter_mode=None)
    if type_key not in st.session_state:
        st.session_state[type_key] = ""
    st.text_input(
        "Or type a job key for this line",
        key=type_key,
        placeholder="Leave blank to use the job above",
    )


def _job_label(choices: list[dict], job_key: str, work: str) -> str:
    job_key = job_key or ""
    work = work or ""
    if not job_key:
        return NONE
    for row in choices:
        if row["job_key"] == job_key and (row.get("work") or "") == work:
            return row["label"]
    for row in choices:
        if row["job_key"] == job_key and not row.get("work"):
            return row["label"]
    return NONE


def _resolved_line_job(st, root, index: int, where: str, fallback_key: str, fallback_work: str) -> tuple[str, str]:
    if where != "Job materials":
        return "", ""
    choices = rc.list_job_choices(root)
    typed = (st.session_state.get(f"rcpt_line_key_{index}") or "").strip()
    chosen = _picked(st.session_state.get(f"rcpt_line_pick_{index}") or NONE, choices)
    if typed:
        line_work = chosen["work"] if chosen and chosen["job_key"] == typed else ""
        return typed, line_work
    if chosen:
        return chosen["job_key"], chosen.get("work") or ""
    return fallback_key, fallback_work


def _tax_caption(st) -> str:
    tax = money(st.session_state.get("rcpt_tax") or "0")
    if tax is None or tax == 0:
        return ""
    names = []
    amounts = []
    for index in range(len(st.session_state.get("rcpt_lines") or [])):
        amount = money(st.session_state.get(f"rcpt_amt_{index}"))
        if amount is None:
            return ""
        names.append(st.session_state.get(f"rcpt_desc_{index}") or f"Line {index + 1}")
        amounts.append(amount)
    if not amounts:
        return ""
    try:
        parts = rc.split_tax(amounts, tax)
    except rc.ReceiptError:
        return ""
    bits = [f"{name} ${part}" for name, part in zip(names, parts)]
    return "Tax on each line: " + ", ".join(bits) + "."


def _start_blank(st) -> None:
    from datetime import date as _date

    st.session_state.setdefault("rcpt_store", "")
    st.session_state.setdefault("rcpt_total", "")
    st.session_state.setdefault("rcpt_tax", "")
    st.session_state.setdefault("rcpt_invoice", "")
    st.session_state.setdefault("rcpt_note", "")
    st.session_state.setdefault("rcpt_text", "")
    st.session_state.setdefault("rcpt_checked", False)
    st.session_state.setdefault("rcpt_force", False)
    st.session_state.setdefault("rcpt_date", _date.today())
    st.session_state.setdefault(
        "rcpt_lines",
        [{"description": "", "amount": "", "where": "Job materials"}],
    )


def _remember_lines(st) -> None:
    rows = []
    for index in range(len(st.session_state.get("rcpt_lines") or [])):
        rows.append(
            {
                "description": st.session_state.get(f"rcpt_desc_{index}") or "",
                "amount": st.session_state.get(f"rcpt_amt_{index}") or "",
                "where": st.session_state.get(f"rcpt_where_{index}") or "Job materials",
                "use": st.session_state.get(f"rcpt_use_{index}") or "",
            }
        )
    st.session_state["rcpt_lines"] = rows


def _save(st, root, data, store, when, total, tax, invoice, tag, job_key, work, bucket, checked, force) -> None:
    _remember_lines(st)
    place = {"Job": "job", "Overhead": "overhead", "Personal": "personal"}[tag]
    raw_lines = []
    for index, row in enumerate(st.session_state.get("rcpt_lines") or []):
        where = "Personal" if place == "personal" else row.get("where") or "Job materials"
        desc = row.get("description") or ""
        use = row.get("use") or ""
        if place != "personal" and rc.vehicle_choice_blank(desc, use, store=store):
            st.error("Pick a vehicle for this line, or mark it not a vehicle.")
            return
        if not rc.normalize_use(use):
            fallback = rc.default_vehicle_label(desc, store=store)
            if rc.normalize_use(fallback):
                use = fallback
        if rc.vehicle_operating(desc, use, store=store) and rc.normalize_use(use) == "main":
            where = "Personal"
        line_key, line_work = _resolved_line_job(st, root, index, where, job_key, work)
        raw_lines.append(
            {
                "description": desc,
                "amount": row.get("amount") or "",
                "bucket": where,
                "job_key": line_key,
                "work": line_work,
                "use": use,
            }
        )
    if place == "job" and not str(job_key or "").strip():
        st.error("Pick a job before saving. Nothing was saved.")
        return
    try:
        saved = rc.save_receipt(
            image=data,
            store=store,
            date_value=when.isoformat(),
            total=total,
            tax=tax,
            tag=place,
            job_key=job_key,
            work=work,
            overhead_bucket=bucket,
            invoice=invoice,
            lines=raw_lines,
            confirmed=bool(checked),
            force=force,
            allow_without_photo=data is None,
            root=root,
        )
    except rc.ReceiptError as exc:
        message = str(exc)
        if message.startswith("A draft with this store"):
            st.session_state["rcpt_force"] = True
        elif message == rc.DOUBLE_TAP_MESSAGE:
            st.session_state["rcpt_force"] = False
        st.error(message)
        return
    st.session_state["rcpt_force"] = False
    st.session_state["rcpt_flash"] = (
        f"Saved a draft for {saved['store']} ${saved['amount']}. It is in the list below."
    )
    st.session_state["rcpt_saved_row"] = saved
    st.success(st.session_state["rcpt_flash"])


def _save_bar(st, root, data, store, when, total, tax, invoice, tag, job_key, work, bucket) -> None:
    """Confirm and save sit together. On a phone the bar stays on screen."""
    with st.container(key="rcpt_savebar"):
        flash = st.session_state.pop("rcpt_flash", "")
        if flash:
            st.success(flash)
        checked = st.checkbox("I checked the store, date, total, and tax.", key="rcpt_checked")
        if st.button("Save receipt", key="rcpt_save_btn", type="primary", width="stretch"):
            _save(
                st, root, data, store, when, total, tax, invoice, tag, job_key, work, bucket, checked, False
            )
        if st.session_state.get("rcpt_force"):
            st.warning(
                "A draft with this store, date, and total is already saved. "
                "Save anyway only if this is a second receipt."
            )
            if st.button("Save anyway", key="rcpt_anyway_btn", width="stretch"):
                _save(
                    st,
                    root,
                    data,
                    store,
                    when,
                    total,
                    tax,
                    invoice,
                    tag,
                    job_key,
                    work,
                    bucket,
                    checked,
                    True,
                )


def draft_where(row: dict) -> str:
    """Plain label for a saved draft: Job · Sample_100-Example-St · kitchen."""
    tag = row.get("tag") or ""
    where = {"job": "Job", "overhead": "Overhead", "personal": "Personal"}.get(tag, tag)
    if tag == "personal":
        who = "owner draw"
    else:
        who = str(row.get("job_key") or "")
        work = str(row.get("work") or "")
        if work:
            who = f"{who} · {work}" if who else work
        if not who:
            who = str(row.get("overhead_bucket") or "")
    bits = [part for part in (where, who) if part]
    return " · ".join(bits)


def _job_filter(st) -> tuple[str, str]:
    """Job from the open receipt, or from ?job_key= on the address."""
    key = str(
        st.session_state.get("receipts_for_job") or st.query_params.get("job_key") or ""
    ).strip()
    work = str(
        st.session_state.get("receipts_for_work") or st.query_params.get("work") or ""
    ).strip()
    return key, work


def _matches_job(row: dict, key: str, work: str) -> bool:
    if not key:
        return True
    names = [(str(row.get("job_key") or ""), str(row.get("work") or ""))]
    for line in row.get("lines") or []:
        if isinstance(line, dict):
            names.append((str(line.get("job_key") or ""), str(line.get("work") or "")))
    for job_key, line_work in names:
        if job_key != key:
            continue
        if not work or not line_work or line_work == work:
            return True
    return False


def _list_card(st, root) -> None:
    import ui_style

    ui_style.section_label("Saved drafts")
    key, work = _job_filter(st)
    try:
        drafts = rc.list_receipts(root)
    except rc.ReceiptError as exc:
        st.error(str(exc))
        return
    extra = st.session_state.get("rcpt_saved_row")
    if isinstance(extra, dict) and extra.get("id"):
        if all(str(row.get("id") or "") != str(extra.get("id")) for row in drafts):
            drafts = [extra] + drafts
    rows = [row for row in drafts if _matches_job(row, key, work)]
    _month_file(st, root)
    if key:
        where = f"{key} · {work}" if work else key
        st.caption(f"Receipts for {where}.")
    if not rows:
        st.caption("No receipt drafts yet." if not key else "No receipt drafts for this job yet.")
        return
    for row in rows:
        st.text(
            f"{row.get('store') or 'Receipt'} · ${row.get('amount') or ''} · "
            f"{row.get('date') or ''} · {draft_where(row)}"
        )
        personal = [
            line.get("description") or "line"
            for line in (row.get("lines") or [])
            if isinstance(line, dict) and line.get("zone") == "owner_draw"
        ]
        if personal and row.get("tag") != "personal":
            st.caption("Owner draw (not an expense): " + ", ".join(personal))
        job_names = []
        for line in row.get("lines") or []:
            if not isinstance(line, dict) or line.get("zone") != "materials":
                continue
            label = str(line.get("job_key") or "")
            if line.get("work"):
                label = f"{label} / {line['work']}" if label else str(line["work"])
            if label and label not in job_names:
                job_names.append(label)
        if len(job_names) > 1:
            st.caption("Lines go to " + " and ".join(job_names))
        st.caption("Draft. Not in GnuCash.")


def _month_file(st, root) -> None:
    """Write and download the month file. The page itself does not open a file."""
    from datetime import date

    with st.expander("Month file", expanded=False):
        when = st.session_state.get("rcpt_date") or date.today()
        year = int(getattr(when, "year", date.today().year))
        month = int(getattr(when, "month", date.today().month))
        note = st.session_state.pop("rcpt_csv_note", "")
        if note:
            st.success(note)
        if st.button("Make this month's review file", key="rcpt_csv_btn", width="stretch"):
            try:
                rc.write_monthly_csv(root, year, month)
            except rc.ReceiptError as exc:
                st.error(str(exc))
            else:
                st.session_state["rcpt_csv_note"] = "Month file saved for review. Nothing was posted."
                st.rerun()
        try:
            text = rc.monthly_csv_text(root, year, month)
        except rc.ReceiptError as exc:
            st.error(str(exc))
            return
        st.download_button(
            "Download the month file",
            data=text,
            file_name=f"{year:04d}-{month:02d}-cash-receipts.csv",
            mime="text/csv",
            key="rcpt_csv_dl",
            width="stretch",
        )


def _as_date(value: str):
    from datetime import datetime

    return datetime.strptime(value, "%Y-%m-%d").date()
