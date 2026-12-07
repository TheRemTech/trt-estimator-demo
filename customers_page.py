"""Customers page (Ed's previous / actual customers). Internal only.

customers.json is written ONLY through customer_store. Nothing here emails,
texts, or prints these fields on a customer-facing board or PDF. Follow-ups
are drafted on the Follow-ups page (one queue, one person per row), not here.
"""

from __future__ import annotations

from datetime import date
from typing import MutableMapping, Optional

import customer_store as cs
import directions_link

BLANK = "(blank)"
# Table trimmed 2026-10-10 (Ed): Status, Repeat, Priority, Next follow-up and
# Flags are no longer table columns. The data stays in customers.json (no schema
# or data change); the fields are edited under "More" in the edit form, the
# filters above the table still work on them, and the Jobs follow-ups panel and
# the Won / Complete prompts still read status / next_follow_up.
# Phone/Email split into tappable link columns 2026-10-16 (Ed). Display only: the
# stored phone/email strings are unchanged. Max seen in live data: 3 phones, 2 emails.
PHONE_COLS = ("Phone 1", "Phone 2", "Phone 3")
EMAIL_COLS = ("Email 1", "Email 2")
DIRECTIONS_COL = "Directions"
COLUMNS = [
    "Name", *PHONE_COLS, DIRECTIONS_COL, *EMAIL_COLS, "Type", "Job type", "Last contact", "Address", "Email verified",
]
# Streamlit dataframe cells do not wrap; give Email a fixed wide column (px) so a
# full address is readable without dragging the column edge. The other columns
# keep Streamlit's auto width (a wide Address pushed "Email verified" off screen).
COLUMN_WIDTHS = {
    "Phone 1": 130, "Phone 2": 130, "Phone 3": 130, "Directions": 120,
    "Email 1": 260, "Email 2": 260,
}
# href tel:+1-XXX-XXX-XXXX (RFC 3966 visual separators; dialers ignore the dashes) so the
# cell can show the readable number via display_text; mailto: shows the address.
PHONE_DISPLAY_RE = r"^tel:\+1-(.+)$"
EMAIL_DISPLAY_RE = r"^mailto:(.+)$"
MORE_LABEL = "More"
MORE_FIELDS = ("status", "repeat", "priority", "next_follow_up")   # edit-form fields under "More"
import re as _re
CONTACT_LIST_LABEL = "Tap to call / email"
PEOPLE_SEARCH_LABEL = "Find a person"
CONTACT_LIST_EXPAND_MAX = 40
_PHONE_RE = _re.compile(r"(?:\+?1[\s.\-]*)?\(?(\d{3})\)?[\s.\-]*(\d{3})[\s.\-]*(\d{4})(?!\d)")
_EMAIL_RE = _re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_MD_SPECIAL = _re.compile(r"([\\`*_\[\]()#$~<>|])")


def _md(text: str) -> str:
    return _MD_SPECIAL.sub(r"\\\1", text or "")


def _label(rest: str) -> str:
    return " ".join(_re.sub(r"[()\[\]:,;/\-–]+", " ", rest or "").split())


def phone_links(text: str) -> list[dict]:
    """'Avery (555) 010-0141; Jordan (555) 010-0142' -> [{label, display, href}], plain segments -> href ''."""
    out = []
    for seg in _re.split(r"[;,]|\s/\s", text or ""):
        seg = seg.strip()
        if not seg:
            continue
        found = list(_PHONE_RE.finditer(seg))
        if not found:
            out.append({"label": "", "display": seg, "href": ""})
            continue
        for m in found:
            a, b, c = m.groups()
            rest = (seg[:m.start()] + " " + seg[m.end():]) if len(found) == 1 else ""
            out.append({"label": _label(rest), "display": f"{a}-{b}-{c}", "href": f"tel:+1{a}{b}{c}"})
    return out


def email_links(text: str) -> list[dict]:
    out = []
    for seg in _re.split(r"[;,]", text or ""):
        seg = seg.strip()
        if not seg:
            continue
        m = _EMAIL_RE.search(seg)
        if not m:
            out.append({"label": "", "display": seg, "href": ""})
            continue
        rest = seg[:m.start()] + " " + seg[m.end():]
        out.append({"label": _label(rest), "display": m.group(0), "href": "mailto:" + m.group(0).lower()})
    return out


def _link_md(item: dict, icon: str) -> str:
    lab = f"{_md(item['label'])} " if item["label"] else ""
    if not item["href"]:
        return lab + _md(item["display"])
    return f"{icon} {lab}[{_md(item['display'])}]({item['href']})"


# Phone, email, and Directions only. The rest of the page stays as it is.
TAP_LINK_CSS = (
    'a[href^="tel:"], a[href^="mailto:"], a[href^="https://maps.apple.com/?daddr="] {'
    " color: #1a5fb4 !important; text-decoration: underline !important;"
    " text-underline-offset: 2px; white-space: nowrap; }"
)


def _has_tel(phones: list[dict]) -> bool:
    return any(str(item.get("href") or "").startswith("tel:") for item in phones)


def contact_markdown(row: dict) -> str:
    """One markdown line of tap links for a customer ('' when no phone/email).

 Directions sits on the same line as each phone. No address means no Directions link.
 """
    phones = phone_links(_val(row, "phone"))
    directions = ""
    if _has_tel(phones):
        directions = directions_link.directions_markdown(
            directions_link.directions_for(customer_address=_val(row, "address"))
        )
    parts = []
    for phone in phones:
        line = _link_md(phone, "📞")
        if directions and str(phone.get("href") or "").startswith("tel:"):
            line = f"{line} {directions}"
        parts.append(line)
    parts += [_link_md(email, "✉️") for email in email_links(_val(row, "email"))]
    return "  \n".join(parts)   # one link per line (markdown hard break)


def column_config(st_module) -> dict:
    """column_config for the customers table (st.dataframe)."""
    cc = st_module.column_config
    cfg = {c: cc.LinkColumn(c, width=COLUMN_WIDTHS[c], display_text=PHONE_DISPLAY_RE) for c in PHONE_COLS}
    cfg[DIRECTIONS_COL] = cc.LinkColumn(
        DIRECTIONS_COL, width=COLUMN_WIDTHS[DIRECTIONS_COL], display_text="Directions",
    )
    cfg.update({c: cc.LinkColumn(c, width=COLUMN_WIDTHS[c], display_text=EMAIL_DISPLAY_RE) for c in EMAIL_COLS})
    return cfg


def _cell_hrefs(items: list[dict], n: int, kind: str) -> list:
    """Up to n link hrefs for table cells ("" = empty cell, so the grid shows nothing, not "None").
 Anything past n stays visible in the tap list below the table."""
    out = []
    for it in items:
        if not it["href"]:
            continue
        out.append("tel:+1-" + it["display"] if kind == "tel" else it["href"])
    return (out + [""] * n)[:n]


def _val(row: dict, key: str) -> str:
    return str((row or {}).get(key) or "").strip()


def table_rows(rows: list[dict], *, today: Optional[date] = None) -> list[dict]:
    out = []
    for r in rows:
        phones = phone_links(_val(r, "phone"))
        directions = ""
        if _has_tel(phones):
            directions = directions_link.directions_for(customer_address=_val(r, "address"))
        out.append({
            "Name": r["name"],
            "Type": _val(r, "customer_type"),
            "Job type": _val(r, "job_type"),
            "Last contact": _val(r, "last_contact"),
            **dict(zip(PHONE_COLS, _cell_hrefs(phones, len(PHONE_COLS), "tel"))),
            DIRECTIONS_COL: directions,
            **dict(zip(EMAIL_COLS, _cell_hrefs(email_links(_val(r, "email")), len(EMAIL_COLS), "mailto"))),
            "Address": _val(r, "address"),   # internal, read-only display
            "Email verified": _val(r, "email_verified"),
        })
        out[-1] = {c: out[-1][c] for c in COLUMNS}   # key order == COLUMNS (contact cols after Name)
    return out


def filter_rows(
    rows: list[dict],
    *,
    types: tuple = (),
    statuses: tuple = (),
    repeats: tuple = (),
    priorities: tuple = (),
    needs_follow_up: bool = False,
    today: Optional[date] = None,
    address_text: str = "",
) -> list[dict]:
    """Empty selection = no filter. BLANK matches rows with no value.
 address_text: case-insensitive "contains" match on the stored address."""
    def ok(row: dict, key: str, picks: tuple) -> bool:
        if not picks:
            return True
        v = _val(row, key)
        return (v or BLANK) in picks

    want_addr = " ".join(str(address_text or "").split()).casefold()
    out = []
    for r in rows:
        if not ok(r, "customer_type", types) or not ok(r, "status", statuses):
            continue
        if not ok(r, "repeat", repeats) or not ok(r, "priority", priorities):
            continue
        if needs_follow_up and not cs.follow_up_due(r, today=today):
            continue
        if want_addr and want_addr not in " ".join(_val(r, "address").split()).casefold():
            continue
        out.append(r)
    return out


def search_rows(rows: list[dict], text: str) -> list[dict]:
    """Name, phone, or email contains the search. A blank search keeps every row."""
    needle = " ".join(str(text or "").casefold().split())
    if not needle:
        return list(rows)
    out = []
    for row in rows:
        hay = " ".join(
            [_val(row, "name"), _val(row, "phone"), _val(row, "email")]
        ).casefold()
        if needle in hay:
            out.append(row)
    return out


def prompts_for(before: dict, after: dict) -> list[str]:
    """Which follow-on questions to ask after a save.

 - "units": status moved to Won for a Condo Owner / Property Manager
 - "repeat": status moved to Complete and Repeat is not Yes yet
 """
    out = []
    old_s, new_s = _val(before, "status"), _val(after, "status")
    if new_s == "Won" and old_s != "Won" and _val(after, "customer_type") in cs.UNIT_PROMPT_TYPES:
        out.append("units")
    if new_s == "Complete" and old_s != "Complete" and _val(after, "repeat") != "Yes":
        out.append("repeat")
    return out


# Widget state (rev 3). Two Streamlit behaviours made the edit form go stale
# until a full reload:
# * a button that calls st.rerun above the edit form (Add unit, Repeat = Yes)
# ends the run before the picker and form widgets render, so Streamlit drops
# their state; the next run fell back to the first customer while the
# browser still showed the old name (the Notes box seen was that customer's);
# * a keyed widget ignores value=/index= once its key exists, and deleting the
# key does not repaint the browser; only assigning st.session_state[key]
# before the widget renders does.
# So: remember the picked name outside widget state, seed every edit key by
# assignment from customers.json (again whenever the stored row changes), and
# reset the add form by assigning its defaults.
EDIT_NAME_KEY = "cust_edit_name"
EDIT_FIELDS = (  # (key suffix, customers.json field, choices or None for free text)
    ("type", "customer_type", "CUSTOMER_TYPES"), ("bldg", "building_portfolio", None),
    ("status", "status", "STATUSES"), ("repeat", "repeat", "YES_NO"), ("prio", "priority", "PRIORITIES"),
    ("job", "job_type", "JOB_TYPES"), ("lead", "lead_source", None), ("ev", "email_verified", "YES_NO"),
    ("last", "last_contact", None), ("nfu", "next_follow_up", None), ("link", "estimate_link", None),
    ("notes", "notes", None), ("addr", "address", None),   # address: set / change / clear (2026-10-10)
    ("phone", "phone", None), ("email", "email", None),   # contact: set / change / clear (2026-11-24)
)
ADD_DEFAULTS = {"cust_new_name": "", "cust_new_type": "Homeowner", "cust_new_bldg": "", "cust_new_phone": "",
                "cust_new_email": "", "cust_new_addr": "", "cust_new_status": ""}
UNIT_KEY = "cust_unit_text"
ADD_RESET_FLAG = "cust_new_reset"
UNIT_RESET_FLAG = "cust_unit_reset"


def edit_key(name: str) -> str:
    return f"cust_e_{str(name).casefold()}"


def _edit_value(row: dict, field: str, choices: Optional[str]) -> str:
    v = _val(row, field)
    if choices is not None and v not in getattr(cs, choices):
        return ""
    return v


def seed_edit_state(state: MutableMapping, name: str, row: dict) -> bool:
    """Before the edit widgets render: (re)load their keys from the stored row
 when the row changed since last seeded, or a key is missing. True = reseeded."""
    k = edit_key(name)
    sig_key = f"{k}__sig"
    sig = tuple(_val(row, f) for _s, f, _c in EDIT_FIELDS)
    force = state.get(sig_key) != sig
    for suffix, field, choices in EDIT_FIELDS:
        key = f"{k}_{suffix}"
        if force or key not in state:
            state[key] = _edit_value(row, field, choices)
    state[sig_key] = sig
    return force


def reset_edit_state(state: MutableMapping, name: str) -> None:
    """After a button wrote this customer: reseed the form on the next run."""
    state.pop(f"{edit_key(name)}__sig", None)
    state[EDIT_NAME_KEY] = name
    # The note box is a widget. Clear it on the next run, before it is drawn.
    state["cust_clear_note"] = name


def sync_estimator_contact(state: MutableMapping, name: str, *, phone: str, email: str) -> None:
    """The Estimator form (and its kept copy) holds this customer's phone and email and saves them with the next
 estimate. Put the edited ones there too, so that save does not bring the old ones back."""
    key = " ".join(str(name or "").split()).casefold()
    for form in (state, state.get("_kept_estimator_form")):
        if not isinstance(form, MutableMapping) and form is not state:
            continue
        if " ".join(str(form.get("customer_name") or "").split()).casefold() == key:
            form["customer_phone"], form["customer_email"] = phone, email


def keep_pick(state: MutableMapping, names: list[str]) -> None:
    """Restore the picked customer if Streamlit dropped the picker's state."""
    if state.get("cust_edit_pick") in names:
        return
    want = state.get(EDIT_NAME_KEY)
    state["cust_edit_pick"] = want if want in names else names[0]


def reset_add_state(state: MutableMapping) -> None:
    """Add form back to defaults (blank name and contacts, type Homeowner)."""
    for key, default in ADD_DEFAULTS.items():
        state[key] = default


def _opts(choices: tuple) -> list[str]:
    return [""] + list(choices)


def crm_preview_rows(people: list[dict]) -> list[dict]:
    """CRM dry-run table. Same tappable phone and email columns as the customers table."""
    return table_rows(people)


def _render_crm_sync(st) -> None:
    """Dry-run CRM diff. Off unless TRT_CRM_SYNC is on. Confirm is a separate click."""
    import lab_training

    if lab_training.training_board_on():
        st.caption(lab_training.TRAINING_NOTE)
        return
    import crm_sync

    if not crm_sync.enabled():
        return
    import pandas as pd

    flash = str(st.session_state.pop("crm_flash", "") or "")
    if flash:
        st.success(flash)
    st.markdown("**CRM sheet**")
    st.caption(
        "Dry-run first. Blank phone, email, and address are filled in either direction. "
        "When both sides already have a value, both stay. Confirm backs up customers.json "
        "before it changes. A sheet backup tab is written only when Confirm fills a blank "
        "on the sheet. Contact dates on this page stay."
    )
    st.text_input("Sheets token", type="password", key="crm_token")
    if st.button("Dry-run CRM diff", key="crm_dry_run"):
        token = st.session_state.get("crm_token") or ""
        try:
            rows = crm_sync.fetch_values(token, sheet_id=crm_sync.SHEET_ID, http=crm_sync.api_http)
            plan = crm_sync.diff(rows, cs.load_customers())
        except crm_sync.CrmSyncError as exc:
            st.error(str(exc))
        else:
            st.session_state["crm_plan"] = plan
            st.session_state["crm_sheet_rows"] = rows
    plan = st.session_state.get("crm_plan")
    if not plan:
        return
    st.caption("Dry-run. Nothing has been written.")
    people = crm_sync.people_for_preview(plan, cs.load_customers())
    if people:
        st.dataframe(
            pd.DataFrame(crm_preview_rows(people), columns=COLUMNS),
            hide_index=True,
            width="stretch",
            column_config=column_config(st),
        )
    sheet_people = crm_sync.sheet_fills_for_preview(plan)
    if sheet_people:
        st.caption("Sheet blanks that Confirm will fill.")
        st.dataframe(
            pd.DataFrame(crm_preview_rows(sheet_people), columns=COLUMNS),
            hide_index=True,
            width="stretch",
            column_config=column_config(st),
        )
    if plan.get("conflicts"):
        st.warning(
            "Some fields differ. Both values were kept. The sheet was left unchanged for those fields."
        )
    if plan.get("skipped"):
        st.caption(crm_sync.skipped_caption(plan["skipped"]))
    if plan.get("dates_kept"):
        st.caption("Contact dates on this app were not replaced with CRM dates.")
    writable = bool(
        plan.get("adds")
        or plan.get("customer_fills")
        or plan.get("sheet_fills")
    )
    if not writable:
        st.caption("Nothing to write.")
        return
    if st.button("Confirm CRM write", key="crm_confirm"):
        token = st.session_state.get("crm_token") or ""
        try:
            if plan.get("sheet_fills"):
                fresh = crm_sync.fetch_values(token, sheet_id=crm_sync.SHEET_ID, http=crm_sync.api_http)
                sheet = crm_sync.GoogleSheet(token, sheet_id=crm_sync.SHEET_ID, http=crm_sync.api_http)
            else:
                fresh = st.session_state.get("crm_sheet_rows")
                if not isinstance(fresh, list):
                    raise crm_sync.CrmSyncError("Dry-run first. Nothing was written.")
                sheet = None
            crm_sync.apply(
                fresh,
                cs.load_customers(),
                confirm=True,
                plan_hash=str(plan.get("plan_hash") or ""),
                sheet_hash=str(plan.get("sheet_hash") or ""),
                customers_hash=str(plan.get("customers_hash") or ""),
                sheet=sheet,
            )
        except crm_sync.CrmSyncError as exc:
            st.error(str(exc))
            return
        st.session_state.pop("crm_plan", None)
        st.session_state.pop("crm_sheet_rows", None)
        if plan.get("sheet_fills"):
            finished = "CRM write finished. customers.json and the sheet were backed up first."
        else:
            finished = "CRM write finished. customers.json was backed up first."
        st.session_state["crm_flash"] = finished
        st.rerun()


def _render_customer_import(st) -> None:
    """Pick a file, dry-run, then Confirm. Writes only through customer_store."""
    import lab_training

    if lab_training.training_board_on():
        st.caption(lab_training.TRAINING_NOTE)
        return
    st.markdown("**Import customers**")
    with st.container(border=True):
        st.caption("Preview first. Only blank phone, email and address get filled.")
        upload = st.file_uploader("Customer file (CSV or JSON)", type=["csv", "json"], key="cust_import_file")
        if st.button("Dry-run import", key="cust_import_dry"):
            if upload is None:
                st.error("Pick a file first. Nothing was written.")
            else:
                try:
                    records = cs.parse_import_text(upload.getvalue().decode("utf-8-sig"), upload.name)
                    st.session_state["cust_import_plan"] = cs.plan_import(records)
                except cs.CustomerStoreError as exc:
                    st.error(str(exc))
                except UnicodeError:
                    st.error("That file needs to be text. Nothing was written.")
        plan = st.session_state.get("cust_import_plan") or []
        if not plan:
            return
        st.caption("Dry-run. Nothing has been written.")
        st.caption(cs.import_caption(plan))
        lines = []
        for item in plan:
            action = item.get("action") or ""
            if action == "duplicate":
                lines.append(f"{item.get('source_name')}: duplicate ({item.get('match_on') or 'phone or email'})")
            else:
                lines.append(f"{item.get('source_name')}: {action}")
        st.text("\n".join(lines))
        picks = {}
        for i, item in enumerate(plan):
            if item.get("action") != "duplicate":
                continue
            label = f"{item.get('source_name')} matches by {item.get('match_on') or 'phone or email'}"
            picks[i] = st.selectbox(
                label,
                ["Skip", *(item.get("matches") or [])],
                key=f"cust_import_pick_{i}",
            )
        if st.button("Confirm import", key="cust_import_confirm"):
            ready = [item for item in plan if item.get("action") in ("new", "fill")]
            try:
                for i, item in enumerate(plan):
                    if item.get("action") != "duplicate":
                        continue
                    choice = picks.get(i) or "Skip"
                    if choice == "Skip":
                        continue
                    ready.append(cs.choose_import_target(item, choice))
                n = cs.apply_import(ready)
            except cs.CustomerStoreError as exc:
                st.error(str(exc))
            else:
                st.session_state["cust_import_plan"] = []
                st.success(f"Imported {n}.")
                st.rerun()


def customer_count_caption(shown: int, total: int, *, training: bool, missing: int = 0) -> str:
    """How many rows the list is showing.

 On the training board, total is already the filtered list. The words say so.
 Live leaves those words off.
 """
    line = f"{shown} of {total} customers"
    if training:
        line += " on the training board"
    if missing:
        line += f" · {missing} need a customer type"
    return line


def desk_open_name(state: MutableMapping) -> str:
    """Desktop: the person whose edit form sits under their row ("" = none open).

 Edit, Save, and the after-save prompt buttons all keep EDIT_NAME_KEY on the
 person, so the form stays under that same row. No customer dropdown here.
 """
    if not state.get("cust_show_edit"):
        return ""
    return str(state.get(EDIT_NAME_KEY) or "")


DESK_CLOSE_KEY = "cust_desk_close"


def close_desk_form(state: MutableMapping) -> None:
    """Desktop Close (Ed, Nov 9): hide the form under the row until Edit is
 clicked again. Only the open flag drops; the person stays on EDIT_NAME_KEY."""
    state["cust_show_edit"] = False


def _render_save_prompts(st) -> None:  # pragma: no cover - Streamlit UI
    """Follow-on prompts from the last save (log a unit, mark as repeat). Same
 buttons and keys on desktop and phone; only where they are drawn differs."""
    pending = st.session_state.get("cust_prompts") or []
    who = st.session_state.get("cust_prompt_name") or ""
    if st.session_state.pop(UNIT_RESET_FLAG, False):
        st.session_state[UNIT_KEY] = ""
    if "units" in pending and who:
        with st.container(border=True):
            st.markdown(f"**Won.** Log related units under **{who}**?")
            unit = st.text_input("Unit / address", key="cust_unit_text")
            u1, u2 = st.columns(2)
            if u1.button("Add unit", key="cust_unit_add", disabled=not unit.strip()):
                cs.append_note(who, f"Related unit: {unit.strip()}")
                reset_edit_state(st.session_state, who)  # Notes box shows the new line next run
                st.session_state[UNIT_RESET_FLAG] = True
                st.session_state["cust_prompts"] = [p for p in pending if p != "units"]
                st.rerun()
            if u2.button("No units", key="cust_unit_no"):
                st.session_state["cust_prompts"] = [p for p in pending if p != "units"]
                st.rerun()
    if "repeat" in pending and who:
        with st.container(border=True):
            st.markdown(f"**Complete.** Mark **{who}** as a repeat customer?")
            r1, r2 = st.columns(2)
            if r1.button("Yes, Repeat = Yes", key="cust_rep_yes"):
                cs.update_fields(who, repeat="Yes")
                reset_edit_state(st.session_state, who)  # Repeat box shows Yes next run
                st.session_state["cust_prompts"] = [p for p in pending if p != "repeat"]
                st.rerun()
            if r2.button("Not now", key="cust_rep_no"):
                st.session_state["cust_prompts"] = [p for p in pending if p != "repeat"]
                st.rerun()


SAVED_NAME_KEY = "cust_saved_name"
SAVED_BY_BUTTON = "Saved."


def saved_notice(state, pick: str) -> bool:
    """True once, right after this customer was saved: the edit form shows "Saved." by its Save button."""
    name = state.pop(SAVED_NAME_KEY, None)
    return bool(name) and " ".join(str(name).split()).casefold() == " ".join(str(pick or "").split()).casefold()


def _render_edit_form(st, pick: str, *, today: date, lead_sources) -> None:  # pragma: no cover - Streamlit UI
    """The edit form for one person (no picker). Phone draws it in the bottom
 "Edit customer" box after its dropdown; desktop draws it under that row."""
    row = cs.lookup(pick) or {}
    seed_edit_state(st.session_state, pick, row)  # also catches Jobs → Mark done
    k = edit_key(pick)
    types_opts = _opts(cs.CUSTOMER_TYPES)
    ctype = st.selectbox("Customer type", types_opts, key=f"{k}_type", help="Older rows may be blank; pick one.")
    building = _val(row, "building_portfolio")
    if ctype in cs.BUILDING_TYPES:
        building = st.text_input("Building / portfolio", key=f"{k}_bldg")
    address = st.text_input("Address", key=f"{k}_addr", help="Internal. Clear it and Save to remove the address.")
    p_col, e_col = st.columns(2)
    with p_col:
        phone = st.text_input("Phone", key=f"{k}_phone", help="Clear it and Save to remove the phone.")
    with e_col:
        email = st.text_input("Email", key=f"{k}_email", help="Clear it and Save to remove the email.")
    c1, c2, c3 = st.columns(3)
    st_opts, rp_opts, pr_opts = _opts(cs.STATUSES), _opts(cs.YES_NO), _opts(cs.PRIORITIES)
    jt_opts, ev_opts = _opts(cs.JOB_TYPES), _opts(cs.YES_NO)
    with c1:
        job_type = st.selectbox("Job type", jt_opts, key=f"{k}_job")
    with c2:
        lead = st.text_input("Lead source", key=f"{k}_lead",
                             help="e.g. " + ", ".join(lead_sources))
    with c3:
        email_v = st.selectbox("Email verified", ev_opts, key=f"{k}_ev")
    last_contact = st.text_input("Last contact", key=f"{k}_last")
    # Status / Repeat / Priority / Next follow-up: same keys, same save, just
    # folded away. A collapsed expander still runs its widgets, so the seeded
    # values ride along on every Save.
    with st.expander(MORE_LABEL, expanded=False):
        m1, m2 = st.columns(2)
        with m1:
            status = st.selectbox("Status", st_opts, key=f"{k}_status")
            repeat = st.selectbox("Repeat", rp_opts, key=f"{k}_repeat")
            st.markdown("**Stage changes**")
            history = cs.stage_history_view(row)
            if not history:
                st.caption("No stage changes yet.")
            for line in history:
                st.caption(
                    f"{line['date']}  {line['job']}  {line['old_stage']} to {line['new_stage']}"
                )
        with m2:
            priority = st.selectbox("Priority", pr_opts, key=f"{k}_prio")
    link = st.text_input("Estimate link", key=f"{k}_link")
    st.markdown("**Notes**")
    for note in cs.note_log_view(row):
        st.text(f"{note['date']}  {note['text']}")
    if st.session_state.get("cust_clear_note") == pick:
        st.session_state[f"{k}_add_note"] = ""
        st.session_state.pop("cust_clear_note", None)
    new_note = st.text_input("Add a note", key=f"{k}_add_note")
    st.markdown("**Tasks**")
    task_rows = cs.tasks_view(row)
    for index, task in enumerate(task_rows):
        state = "done" if task.get("done") else "open"
        st.text(f"{task['date']}  {task['text']}  {state}")
        if not task.get("done") and st.button("Mark done", key=f"{k}_task_done_{index}"):
            try:
                cs.complete_task(pick, when=task["date"], text=task["text"])
            except cs.CustomerStoreError as exc:
                st.error(str(exc))
            else:
                reset_edit_state(st.session_state, pick)
                st.rerun()
    task_text = st.text_input("New task", key=f"{k}_task")
    task_date = st.text_input("Task date (YYYY-MM-DD)", key=f"{k}_task_date",
                              help="Shows on the Follow-ups page when that day arrives.")
    #the "Saved." line at the top of the page is out of sight from this form, so the first Save looked like
    # nothing happened. Say it here too, by the button.
    if saved_notice(st.session_state, pick):
        st.success(SAVED_BY_BUTTON)
    if st.button("Save customer", key=f"{k}_save", type="primary"):
        notes_list = list(cs.note_log_view(row))
        if new_note.strip():
            notes_list.append({"date": today.isoformat(), "text": new_note.strip()})
        tasks = [dict(task) for task in task_rows]
        if task_text.strip() or task_date.strip():
            tasks.append({
                "date": task_date.strip(),
                "text": task_text.strip() or "Follow up",
                "done": False,
            })
        fields = dict(status=status, repeat=repeat, priority=priority, job_type=job_type, lead_source=lead,
                      email_verified=email_v, last_contact=last_contact,
                      estimate_link=link, notes="\n".join(item["text"] for item in notes_list),
                      note_log=notes_list, tasks=tasks)
        if ctype or not cs.needs_type(row):
            fields["customer_type"] = ctype
        if ctype in cs.BUILDING_TYPES:
            fields["building_portfolio"] = building
        try:
            # Only what was changed on this form. Checked before anything is written.
            contact = {
                key: value for key, value in (("phone", phone), ("email", email))
                if " ".join(value.split()) != " ".join(_val(row, key).split())
            }
            cs.clean_contact(**contact)
            after = cs.update_fields(pick, **fields)
            if contact:
                after = cs.set_contact(pick, **contact)
                sync_estimator_contact(
                    st.session_state, pick, phone=after.get("phone") or "", email=after.get("email") or ""
                )
            if " ".join(address.split()) != _val(row, "address"):
                after = cs.set_address(pick, address)   # blank = clear; stored in the quote-time form
            import status_link

            try:
                status_link.after_status_save(
                    after["name"], _val(row, "status"), after.get("status")
                )
            except Exception as exc:
                st.caption(str(exc))
        except cs.CustomerStoreError as exc:
            st.error(str(exc))
        else:
            st.session_state["cust_prompts"] = prompts_for(row, after)
            st.session_state["cust_prompt_name"] = after["name"]
            reset_edit_state(st.session_state, pick)  # form reloads the stored (cleaned) values next run
            st.session_state["cust_flash"] = "Saved."
            st.session_state[SAVED_NAME_KEY] = after["name"]
            st.rerun()


def _render_phone_edit_box(st, rows: list[dict], shown: list[dict], *, today: date, lead_sources) -> None:  # pragma: no cover - Streamlit UI
    """Phone: the bottom "Edit customer" box with its customer dropdown, as before."""
    show_edit = bool(st.session_state.get("cust_show_edit"))
    if st.session_state.pop("cust_force_edit", False):
        st.session_state["cust_edit_open"] = True
    with st.expander("Edit customer", expanded=show_edit, key="cust_edit_open"):
        names = [r["name"] for r in shown] or [r["name"] for r in rows]
        if not names:
            st.caption("No customers yet.")
        else:
            keep_pick(st.session_state, names)
            pick = st.selectbox("Customer", names, key="cust_edit_pick")
            _pick_row = next((r for r in rows if r["name"] == pick), None)
            if _pick_row and contact_markdown(_pick_row):
                st.markdown(contact_markdown(_pick_row))
            st.session_state[EDIT_NAME_KEY] = pick
            _render_edit_form(st, pick, today=today, lead_sources=lead_sources)


def _render_desk_slot(st, name: str, prompts_done: bool, *, today: date, lead_sources) -> bool:  # pragma: no cover - Streamlit UI
    """Desktop: under the clicked row, that person's after-save prompts (if they
 are for this person) and then the edit form. Returns whether prompts were drawn."""
    who = str(st.session_state.get("cust_prompt_name") or "")
    if not prompts_done and who.casefold() == name.casefold():
        _render_save_prompts(st)
        prompts_done = True
    with st.container(border=True):
        _render_edit_form(st, name, today=today, lead_sources=lead_sources)
        if st.button("Close", key=DESK_CLOSE_KEY):
            close_desk_form(st.session_state)
            st.rerun()
    return prompts_done


def render(*, desk: bool = False) -> None:  # pragma: no cover - Streamlit UI, covered by the smoke
    import pandas as pd
    import streamlit as st

    import ui_style
    from saved_estimates import LEAD_SOURCES

    ui_style.page_header("Customers")
    st.markdown(f"<style>{TAP_LINK_CSS}</style>", unsafe_allow_html=True)
    st.markdown(
        """
        <style>
        [data-testid="stExpander"] details:not([open]) [data-testid="stExpanderDetails"] {
          display: none !important;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )
    flash = st.session_state.pop("cust_flash", "")
    if flash:
        st.success(str(flash))
    query = st.text_input(
        PEOPLE_SEARCH_LABEL,
        key="cust_search",
        placeholder="Name, phone, or email",
    )
    st.caption("Internal only. Never printed.")
    try:
        rows = cs.load_customers()
    except cs.CustomerStoreError as exc:
        st.error(str(exc))
        return
    import lab_training

    if lab_training.training_board_on():
        st.caption(lab_training.TRAINING_NOTE)
        rows = lab_training.visible_people(rows)
    today = date.today()
    with st.expander("Filter", expanded=False):
        f1, f2, f3, f4, f5 = st.columns([1.3, 1.3, 1, 1, 1])
        with f1:
            types = st.multiselect("Customer type", list(cs.CUSTOMER_TYPES) + [BLANK], key="cust_f_type")
        with f2:
            statuses = st.multiselect("Status", list(cs.STATUSES) + [BLANK], key="cust_f_status")
        with f3:
            repeats = st.multiselect("Repeat", list(cs.YES_NO) + [BLANK], key="cust_f_repeat")
        with f4:
            priorities = st.multiselect("Priority", list(cs.PRIORITIES) + [BLANK], key="cust_f_priority")
        with f5:
            due_only = st.checkbox("Needs follow-up", key="cust_f_due")
        addr_q = st.text_input("Address contains", key="cust_f_addr")
    shown = filter_rows(rows, types=tuple(types), statuses=tuple(statuses), repeats=tuple(repeats),
                        priorities=tuple(priorities), needs_follow_up=due_only, today=today, address_text=addr_q)
    shown = search_rows(shown, query)
    missing = sum(1 for r in rows if cs.needs_type(r))
    st.caption(
        customer_count_caption(
            len(shown),
            len(rows),
            training=lab_training.training_board_on(),
            missing=missing,
        )
    )
    # Desktop (Ed Nov 9): Edit opens the form directly under that row and
    # the bottom Edit customer box is not drawn. Phone (desk=False) is unchanged.
    open_name = desk_open_name(st.session_state) if desk else ""
    prompts_done = False
    with_contact = [r for r in shown if contact_markdown(r)]
    no_contact = [r for r in shown if not contact_markdown(r)]
    if with_contact:
        # A new key when the count changes so a search re-opens a list that
        # started collapsed. Streamlit keeps the first expanded= after that.
        open_list = len(with_contact) <= CONTACT_LIST_EXPAND_MAX
        with st.expander(
            f"{CONTACT_LIST_LABEL} ({len(with_contact)})",
            expanded=open_list,
            key=f"cust_tap_list_{len(with_contact)}",
        ):
            for i, r in enumerate(with_contact):
                st.markdown(f"**{_md(r['name'])}**  \n{contact_markdown(r)}")
                if st.button("Edit", key=f"cust_open_{i}"):
                    st.session_state["cust_edit_pick"] = r["name"]
                    st.session_state[EDIT_NAME_KEY] = r["name"]
                    st.session_state["cust_show_edit"] = True
                    st.session_state["cust_force_edit"] = True
                    st.rerun()
                if desk and r["name"] == open_name:
                    prompts_done = _render_desk_slot(st, r["name"], prompts_done, today=today, lead_sources=LEAD_SOURCES)
    for i, r in enumerate(no_contact):
        st.markdown(f"**{_md(r['name'])}**")
        st.caption("No contact info")
        if st.button("Edit", key=f"cust_open_plain_{i}"):
            st.session_state["cust_edit_pick"] = r["name"]
            st.session_state[EDIT_NAME_KEY] = r["name"]
            st.session_state["cust_show_edit"] = True
            st.session_state["cust_force_edit"] = True
            st.rerun()
        if desk and r["name"] == open_name:
            prompts_done = _render_desk_slot(st, r["name"], prompts_done, today=today, lead_sources=LEAD_SOURCES)

    # --- follow-on prompts from the last save ---
    if not prompts_done:
        _render_save_prompts(st)

    # --- edit ---
    if not desk:
        _render_phone_edit_box(st, rows, shown, today=today, lead_sources=LEAD_SOURCES)

    # --- add a previous customer (type required) ---
    with st.expander("Add a previous customer", expanded=False):
        st.caption("For a past job, or anyone not saved from a quote yet.")
        if st.session_state.pop(ADD_RESET_FLAG, False):
            reset_add_state(st.session_state)  # assigned before the widgets render
        n = st.text_input("Name", key="cust_new_name")
        t_opts = list(cs.CUSTOMER_TYPES)
        if st.session_state.get("cust_new_type") not in t_opts:
            st.session_state["cust_new_type"] = ADD_DEFAULTS["cust_new_type"]
        t = st.selectbox("Customer type (required)", t_opts, key="cust_new_type")
        b = st.text_input("Building / portfolio", key="cust_new_bldg") if t in cs.BUILDING_TYPES else ""
        p = st.text_input("Phone", key="cust_new_phone")
        e = st.text_input("Email", key="cust_new_email")
        a = st.text_input("Address", key="cust_new_addr")
        s_opts = _opts(cs.STATUSES)
        s = st.selectbox("Status", s_opts, key="cust_new_status")
        if st.button("Add customer", key="cust_new_add", disabled=not n.strip()):
            extra = {"status": s}
            if b:
                extra["building_portfolio"] = b
            try:
                cs.add_customer(name=n, customer_type=t, phone=p, email=e, address=a, **extra)
            except cs.CustomerStoreError as exc:
                st.error(str(exc))
            else:
                st.session_state["cust_flash"] = f"Added {n.strip()}."
                st.session_state[ADD_RESET_FLAG] = True
                st.rerun()

    with st.expander("More options", expanded=False):
        st.caption("The wide table and import.")
        st.dataframe(pd.DataFrame(table_rows(shown, today=today), columns=COLUMNS), hide_index=True, width="stretch",
                     column_config=column_config(st))
        _render_customer_import(st)
        _render_crm_sync(st)
