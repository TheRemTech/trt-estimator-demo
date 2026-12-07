"""The Remediation Tech — labor estimator UI."""

import importlib
import importlib.util
import json
import re
import subprocess
import sys
import time
from copy import deepcopy
from datetime import date as _date
from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st

import ui_style
import desk_settle
import desk_run_log
import custom_lines as _custom_lines
import job_minimum as _job_minimum
import form_lock
import app_login
import app_users
import customer_store
import export_pdf as _export_pdf
import job_books as _job_books
import followups as _followups
import phone_job_view as _phone_view
import job_ops as _job_ops
import last_estimate
import pricing_engine as _pricing_engine
import saved_estimates as _saved_estimates
from pricing_copy import LABEL_BLEND, LABEL_FORMULA, LABEL_INDEX, formula_instruction

importlib.reload(_pricing_engine)
importlib.reload(_job_books)
importlib.reload(_saved_estimates)
importlib.reload(_job_ops)
importlib.reload(_followups)
from job_books import (
    JobBooksError,
    books_filename,
    books_root,
    close_fields_for_xlsx,
    default_work_slug,
    ensure_year,
    last_name_from_customer,
    list_inner_folders,
    overhead_bucket,
    prefer_existing_inner,
    resolve_job_folder,
    save_books_xlsx,
    backup_drive_status,
    year_from_job_key,
)
from pricing_engine import (
    _drop_summary_rows,
    _is_hold_items,
    build_rate_summary,
    call_model,
    clean_and_parse,
    create_estimate_block_reason,
    create_spreadsheet,
    day_rate,
    estimate_sheet_notes,
    load_philly_market_card as engine_load_philly_card,
    load_rate_card as engine_load_rate_card,
    spreadsheet_filename,
    unpriced_board_message,
)
def _load_lab_quote_trace():
    """Lab-only Qwen log. Absent on live and trial."""
    path = Path(__file__).resolve().parent / "lab_quote_trace.py"
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("lab_quote_trace", path)
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


import estimate_terms as _estimate_terms
import materials_markup as _materials_markup
import model_registry
import qwen_ensure
import job_reader as _job_reader_mod
import rate_card_notes
from shop_profiles import (
    PROFILES,
    env_shop_profile,
    materials_footer as _shop_materials_footer,
    set_shop_profile,
    shop_card_path,
    shop_profile_from_file,
    shop_profile_id,
    shop_profile_label,
)
import glitchtip_report

glitchtip_report.init_if_configured()

_PROFILE_LABELS = [PROFILES[k]["label"] for k in PROFILES]
_PROFILE_BY_LABEL = {PROFILES[k]["label"]: k for k in PROFILES}
_CATEGORY_LABELS = {
    "full_home_systems": "Full home / Phase 1 systems",
    "painting_finishing": "Painting and finishing",
    "cardfix_locked": "Locked fixes",
    "cleanout": "Cleanout",
    "cleanout_dumpsters": "Cleanout dumpsters",
    "decks_exteriors": "Decks and exteriors",
    "demo": "Demo",
    "doors_trim_baseboard": "Doors, trim, and baseboard",
    "drywall_ceilings": "Drywall and ceilings",
    "electrical": "Electrical",
    "exterior": "Exterior",
    "flooring": "Flooring",
    "Flooring": "Flooring",
    "framing": "Framing",
    "heating": "Heating",
    "hvac": "HVAC",
    "larger_packages": "Larger packages",
    "masonry": "Masonry",
    "permits": "Permits",
    "plumbing": "Plumbing",
    "punch_list": "Punch list",
    "roofing": "Roofing",
    "shelving_cabinets": "Shelving and cabinets",
    "soft_costs": "Soft costs",
    "water_damage_mitigation": "Water damage",
    "windows": "Windows",
}


def _category_label(key: str) -> str:
    text = str(key or "")
    if text in _CATEGORY_LABELS:
        return _CATEGORY_LABELS[text]
    if text.startswith("("):
        return text
    words = text.replace("_", " ").strip()
    if not words:
        return text
    return words[:1].upper() + words[1:]


DEFAULT_MODEL = model_registry.DEFAULT_MODEL
APP_DIR = Path(__file__).resolve().parent
import app_version
def _env_flag_on(*names: str) -> bool:
    import env_switch

    return any(env_switch.on(name) for name in names)


_LAB = _env_flag_on("ESTIMATOR_LAB")
import labor_slices as _labor_slices
import receipt_capture as _receipts
import draft_invoice
import year_end_tax as _year_end

# (Ed GO, Nov 27 2026): one list for New estimate, lab and live. Live had its own shorter copy with no board
# and no loaded estimate on it, so the next Build brought the old job's custom lines (or its whole board) back and
# Update / Save as new revision could still aim at the old file.
_ESTIMATE_RESET_KEYS = (
    "job",
    "customer_name",
    "customer_address",
    "customer_phone",
    "customer_email",
    "customer_applied",
    "books_work",
    "books_work_picker",
    "books_work_new_slug",
    "books_job_key",
    "books_last_name",
    "sheet_data",
    "takeoff_for_job",
    "takeoff_result",
    "takeoff_xlsx_bytes",
    "takeoff_error",
    "takeoff_path",
    "takeoff_xlsx",
    "export",
    "loaded_estimate",
    "co_base",
    "adjusted",
    "lab_last_build",
    "estimate_status",
    "_status_xlsx",
    "_last_estimate_restored",
    "payment_schedule",
    "first_payment_percent",
    "materials_footer",
    "nudge_steps",
    "nudge_percent",
    "nudge_base_items",
    "materials_markup",
    "crm_customer_id",
    "void_confirm_xlsx",
    "void_estimate_error",
    "update_scope_confirm_xlsx",
    "allowance_marks",
    "allowance_marks_set",
    "job_minimum_on",
    "job_minimum_auto_off",
    "cl_dialog",
    "cl_problem",
    "cl_gen",
    "cl_refused",
    "custom_line_open",
    "co_rebuilt_latest",
)


def _fresh_work_picker() -> None:
    """ / round 13 (L1-L3): the browser's Work folder box keeps showing, and sends back, the last pick unless the
 server sets it. Dropping the pick is not enough: the next draw of Where this saves sets the box to what the server
 holds now (books_work: a loaded estimate's own folder, a job's folder, or a fresh page's pick)."""
    st.session_state.pop("books_work_picker", None)
    st.session_state.pop("books_work_new_slug", None)
    st.session_state["_books_work_picker_fresh"] = True


WORK_PICK_HOUSE_KEY = "books_work_for_key"


def _work_pick_is_for(job_key: object) -> None:
    """: the Work folder pick belongs to this house (an opened estimate or a job's own folder)."""
    st.session_state[WORK_PICK_HOUSE_KEY] = str(job_key or "").strip()


def _drop_work_pick_from_another_house(job_key: object, *, loaded: bool) -> bool:
    """ (round 23, Dec 6 2026): a fresh page restored the last board, the box picked its folder (second-job) as a
 revision, and a new house and Job name were typed over it; Create estimate filed the new estimate as.../<new house>/second-job/. A pick (or a fresh page's pick) belongs to the house it was made for. When a whole-page
 run resolves a different house and no saved estimate is open, the box is set fresh for the new house. Returns True
 when it dropped the pick."""
    key = str(job_key or "").strip()
    was = str(st.session_state.get(WORK_PICK_HOUSE_KEY) or "").strip()
    st.session_state[WORK_PICK_HOUSE_KEY] = key
    if loaded or not was or not key or was == key:
        return False
    st.session_state["books_work"] = ""
    _fresh_work_picker()
    return True


def _reset_estimate_state() -> None:
    """New estimate: no board, custom lines, loaded estimate, export, takeoff or books job is left from the last job."""
    state = st.session_state
    for key in _ESTIMATE_RESET_KEYS:
        state.pop(key, None)
    for key in list(state.keys()):                      # Set line price boxes of the old board
        if str(key).startswith(("lp_unit_", "lp_total_", "lp_field_", "set_line_price_open")):
            state.pop(key, None)
    state.pop("_lp_sig", None)
    state["job"] = ""
    state["customer_address"] = ""
    state["customer_phone"] = ""
    state["customer_email"] = ""
    state["customer_name"] = None
    state["job_name"] = ""
    state["_last_estimate_restored"] = True
    #the browser's Work folder box still showed (and sent back) the last pick; the next draw resets it.
    state["_books_work_picker_fresh"] = True


if _LAB:
    import lab_brand as _lab_brand
    _LAB_EPOCH_PATH = Path(__file__).resolve().parent / ".lab_session_epoch"
    _LAB_FORM_KEYS = _ESTIMATE_RESET_KEYS


    def _lab_wipe_form_keys() -> None:
        last_estimate.clear()
        st.session_state.pop(_KEPT_FORM, None)
        _reset_estimate_state()


    def _lab_sync_session_epoch() -> None:
        try:
            epoch = _LAB_EPOCH_PATH.read_text(encoding="utf-8").strip()
        except OSError:
            epoch = ""
        if not epoch:
            return
        if st.session_state.get("lab_epoch") == epoch:
            return
        _lab_wipe_form_keys()
        st.session_state["lab_epoch"] = epoch


def _app_login_cookie() -> str:
    try:
        return str(st.context.cookies.get(app_login.COOKIE) or "")
    except Exception:
        return ""


def _show_version() -> None:
    """Small line at the bottom of the page. No secrets. Omitted when blank."""
    line = app_version.version_line()
    if line:
        st.caption(line)


# 17b: Sign out happens in the tab it is clicked in. st.link_button opens its address in a new tab, so the
# sign-out ran there and the tab it was clicked from stayed on the signed-in page. A click on a Sign out link now loads
# app-logout in this same tab (it then lands on /app-login).
_SIGN_OUT_SAME_TAB = """<script>(function () {
  var w = window; if (w.__trtSignOutSameTab) return; w.__trtSignOutSameTab = true;
  w.document.addEventListener("click", function (e) {
    var a = e.target && e.target.closest ? e.target.closest('a[href$="/app-logout"]') : null;
    if (!a) return;
    e.preventDefault(); e.stopPropagation();
    w.location.assign("/app-logout");
  }, true);
})();</script>"""
# 17b: a run whose sign-in has ended (signed out in another tab, user removed, expired) sends the tab to the
# sign-in page; the tab can no longer act. A reload is sent there by the sign-in middleware already.
_TO_SIGN_IN = """<script>(function () {
  var w = window; var here = w.location.pathname + w.location.search;
  w.location.replace("/app-login?next=" + encodeURIComponent(here));
})();</script>"""


def _app_login_gate() -> None:
    """One password for every page. Off unless TRT_APP_LOGIN is on."""
    if not app_login.login_enabled():
        return
    if not app_login.password_configured():
        st.error(app_login.problem_message())
        _show_version()
        st.stop()
    if app_login.session_valid(_app_login_cookie()):
        return
    st.header("Sign in")
    st.write("This app is locked until you sign in.")
    st.link_button("Sign in", "/app-login", type="primary")
    if _app_login_cookie():                          # 17b: it had a sign-in that has ended: to the sign-in page
        st.html(_TO_SIGN_IN, unsafe_allow_javascript=True)
    _show_version()
    st.stop()


def phone_from_user_agent(ua: str) -> bool:
    """Phone layout. iPad stays on the desktop layout."""
    text = str(ua or "")
    if "iPad" in text:
        return False
    if "iPhone" in text or "iPod" in text:
        return True
    if "Android" in text and "Mobile" in text:
        return True
    if "Mobile Safari" in text:
        return True
    return False


def _on_iphone() -> bool:
    try:
        headers = st.context.headers
        ua = str(headers.get("User-Agent") or headers.get("user-agent") or "")
    except Exception:
        ua = ""
    return phone_from_user_agent(ua)


_PIPELINE_ACTIVE = ("lead", "walkthrough", "quoted", "sent", "won")
_PIPELINE_CLOSED_OUT = ("lost", "closed")


def split_pipeline_stages(stages: tuple | list | None = None) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Active board columns, then Didn't get and Closed."""
    raw = tuple(_saved_estimates.STAGES if stages is None else stages)
    active = tuple(name for name in _PIPELINE_ACTIVE if name in raw)
    closed_out = tuple(name for name in _PIPELINE_CLOSED_OUT if name in raw)
    return active, closed_out


def jobs_list_stage_and_money(rec: dict, invoice_rows, *, root=None) -> tuple[str, str]:
    """Stage and amount on a Jobs List row. Same face the Board card uses."""
    import pay_rules

    face = pay_rules.board_face(
        invoice_rows or [],
        job_key=str(rec.get("job_key") or ""),
        work=str(rec.get("work") or ""),
        year=str(rec.get("year") or ""),
        root=root,
    )
    stage = pay_rules.board_stage(_saved_estimates.stage_from_snapshot(rec), face)
    label = _saved_estimates.display_stage_label(stage)
    amount = pay_rules.board_money_text(face, rec.get("display_total", rec.get("total")))
    return label, amount


def contract_invoice_line(row: dict) -> str:
    """One invoice line. Dollar signs stay text, so Streamlit does not draw math."""
    number = row.get("number")
    text = (
        f"#{number} {row.get('label') or ''} · "
        f"Total ${row.get('total') or '0.00'} · "
        f"Paid ${row.get('paid') or '0.00'} · "
        f"Balance ${row.get('balance') or '0.00'}"
    )
    return text.replace("$", r"\$")


def other_work_line(row: dict) -> str:
    return contract_invoice_line(row)


def signed_change_order_when(value: object) -> str:
    """Eastern clock, like Oct 30, 9:25 AM. A value that does not parse stays as typed."""
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return raw
    if parsed.tzinfo is None:
        from datetime import timezone

        parsed = parsed.replace(tzinfo=timezone.utc)
    try:
        from zoneinfo import ZoneInfo

        local = parsed.astimezone(ZoneInfo("America/New_York"))
    except Exception:
        return raw
    hour = local.strftime("%I").lstrip("0") or "12"
    return f"{local.strftime('%b')} {local.day}, {hour}:{local.strftime('%M %p')}"


def jobs_money_text(total: object) -> str:
    """Job total on the board. Blank stays an em dash. Always two decimals."""
    from money import money as _cents

    amount = _cents(total)
    if amount is None:
        return "—"
    return f"${amount:,.2f}"


def change_order_caption_text(rec: dict) -> str:
    """CO-1 $N · CO-2 $N (lost). Empty when this row has no change orders."""
    import change_order_links

    return change_order_links.format_change_order_caption(rec.get("change_orders") or [])


def calendar_day_label(day: int, marks: list[str], job_count: int) -> str:
    """Month cell text. Day number first; marks or a job count on the next line."""
    if not marks:
        return f"{day}"
    if job_count >= 2:
        count = f"×{job_count}"
        if "!" in marks:
            count += "!"
        return f"{day}\n{count}"
    return f"{day}\n{''.join(marks)}"


def pipeline_calendar_target(rec: dict) -> _date | None:
    """Pipeline card -> Month day. First planned day (not Didn't get), else last activity day."""
    if _saved_estimates.normalize_status(rec.get("status")) != "lost":
        planned = _saved_estimates.planned_dates(rec.get("start_on"), rec.get("est_days"))
        if planned:
            return planned[0]
    activity = rec.get("last_activity")
    if isinstance(activity, datetime):
        return activity.date()
    if isinstance(activity, _date):
        return activity
    return None


def pipeline_jump_state(target: _date, *, phone: bool) -> dict:
    """Session keys that open the Month tab on target.

 Desktop and phone both set jobs_tabs (tabs parity). The phone flag stays
 so older callers still pass it; it no longer changes the keys.
 """
    del phone
    return {
        "jobs_cal_year": target.year,
        "jobs_cal_month": target.month,
        "jobs_day_filter": target.day,
        "jobs_tabs": "Month",
    }


def jobs_filter_sticky_map() -> dict[str, str]:
    """Widget key -> sticky key. Sticky keys survive leaving Jobs; widget keys do not."""
    return {
        "jobs_status_filter": "jobs_filt_status",
        "jobs_due_only": "jobs_filt_due",
        "jobs_lead_filter": "jobs_filt_lead",
        "jobs_search": "jobs_filt_search",
    }


def jobs_filter_defaults() -> dict:
    """Default List filter values (same as today's fresh widgets)."""
    return {
        "jobs_status_filter": "All",
        "jobs_due_only": False,
        "jobs_lead_filter": "All leads",
        "jobs_search": "",
    }


def seed_jobs_filter_state(state: dict) -> dict:
    """Widget-key updates to apply before widgets render. Empty if nothing to restore."""
    seeded: dict = {}
    for widget_key, sticky_key in jobs_filter_sticky_map().items():
        if widget_key not in state and sticky_key in state:
            seeded[widget_key] = state[sticky_key]
    return seeded


def persist_jobs_filter_state(state: dict) -> dict:
    """Sticky-key updates from current widget values. Call after the filter widgets run."""
    sticky: dict = {}
    for widget_key, sticky_key in jobs_filter_sticky_map().items():
        if widget_key in state:
            sticky[sticky_key] = state[widget_key]
    return sticky


def jobs_empty_text(
    *,
    year: int,
    month: int,
    day: int | None = None,
    status: str = "All",
    due_only: bool = False,
    lead: str = "",
    search: str = "",
    year_span: bool = False,
    training: bool = False,
) -> str:
    """One-line empty message for the Jobs page: what is empty, then what to do."""
    import calendar

    if day:
        where = f"on {_date(year, month, day).strftime('%b')} {day}"
    elif training:
        where = "on the training list"
    elif year_span:
        where = f"in {year}"
    else:
        where = f"in {calendar.month_name[month]} {year}"
    filters: list[str] = []
    if status != "All":
        filters.append(status)
    if due_only:
        filters.append("due follow-ups")
    if lead:
        filters.append(lead)
    query = search.strip()
    if query:
        filters.append(f"“{query}”")
    sentence = f"No jobs {where}"
    if filters:
        sentence += " with these filters: " + " · ".join(filters)
    sentence += "."
    if day and filters:
        next_step = "Change the filters, or pick another day."
    elif day:
        next_step = "Pick another day, or clear the day filter."
    elif filters:
        next_step = "Change or clear the filters."
    else:
        next_step = "Save an estimate on Estimator to add one."
    return f"{sentence} {next_step}"


def pipeline_empty_text(label: str) -> str:
    """Empty Pipeline stage. label is the shown stage name, e.g. 'Lead'."""
    return f"No jobs in {label}."


def shift_calendar_month(year: int, month: int, delta: int) -> tuple[int, int]:
    """Move one calendar month. January minus one is December of the year before."""
    year = int(year)
    month = int(month) + int(delta)
    while month < 1:
        month += 12
        year -= 1
    while month > 12:
        month -= 12
        year += 1
    return year, month


def _shift_jobs_month(delta: int) -> None:
    today = _date.today()
    cy = int(st.session_state.get("jobs_cal_year") or today.year)
    cm = int(st.session_state.get("jobs_cal_month") or today.month)
    year, month = shift_calendar_month(cy, cm, int(delta))
    st.session_state["jobs_cal_year"] = year
    st.session_state["jobs_cal_month"] = month
    st.session_state["jobs_year_jump"] = year
    st.session_state.pop("jobs_day_filter", None)


def _apply_jobs_year_jump() -> None:
    raw = st.session_state.get("jobs_year_jump")
    if raw is None:
        return
    st.session_state["jobs_cal_year"] = int(raw)
    st.session_state.pop("jobs_day_filter", None)


def _status_menu_label(stage_or_status: str) -> str:
    """Open / Won / Didn't get / Closed. A pipeline stage that is still open stays Open."""
    name = str(stage_or_status or "")
    if name in {"won", "lost", "closed"}:
        # QS-79 (ET review of 6686c12): the select's own word, so "In progress" with the board switch on.
        return _saved_estimates.job_status_word(name)
    return _saved_estimates.job_status_word("open")


def _assign_job_status_widgets(xlsx_name: str, label: str, *, skip: str = "") -> None:
    name = str(xlsx_name or "")
    if not name:
        return
    for key in list(st.session_state.keys()):
        if not isinstance(key, str) or key == skip:
            continue
        if key.startswith("jobs_status_") and name in key:
            st.session_state[key] = label


def job_contact_markdown(rec: dict) -> str:
    """Tap-to-call and Directions for one job card. Empty when neither is known."""
    import customers_page
    import directions_link

    reach = _saved_estimates.job_reach(rec or {})
    bits: list[str] = []
    for item in customers_page.phone_links(str(reach.get("phone") or "")):
        href = str(item.get("href") or "")
        display = str(item.get("display") or "")
        if href.startswith("tel:") and display:
            #the Jobs list shows the last 4 digits, like Today and Follow-ups; the link dials the full number.
            import pii_mask

            bits.append(f"[{pii_mask.mask_phone(display) or display}]({href})")
    import training_privacy as _tp

    street = str(reach.get("address") or "")
    # QS-80: no Directions link (its URL carries the street) for a masked address on the training board.
    link = "" if (_tp.on() and _tp.address(street) in (_tp.MASK, _tp.HOME_MASK)) else directions_link.directions_markdown(
        directions_link.directions_url(street)
    )
    if link:
        bits.append(link)
    return " · ".join(bits)


def jobs_ui_keys_for_xlsx(state: dict, *, xlsx_name: str) -> list[str]:
    """Jobs Status/Move widget keys that pin a stale value for this estimate file.

 Streamlit keeps these across st.rerun while Jobs stays open. Leaving Jobs
 drops them; clearing them here does the same without navigating away.
 """
    name = str(xlsx_name or "").strip()
    if not name:
        return []
    found: list[str] = []
    for key in state:
        if not isinstance(key, str):
            continue
        if key.startswith("jobs_status_") and name in key:
            found.append(key)
        elif key.startswith("board_move_") and key.endswith(f"_{name}"):
            found.append(key)
    return sorted(found)


def jobs_day_why_marked(
    day: int,
    *,
    activity_days: dict | None = None,
    follow_days: set | None = None,
    work_days: set | None = None,
    planned_days: set | None = None,
    overlap_days: set | None = None,
    day_jobs: dict | None = None,
) -> list[str]:
    """Why a selected calendar day is marked. Uses the month sets already built."""
    activity_days = activity_days or {}
    follow_days = follow_days or set()
    work_days = work_days or set()
    planned_days = planned_days or set()
    overlap_days = overlap_days or set()
    day_jobs = day_jobs or {}
    lines: list[str] = []
    raw_count = activity_days.get(day) or 0
    try:
        count_n = int(raw_count)
    except (TypeError, ValueError):
        count_n = 0
    if count_n:
        lines.append(f"● activity ({count_n})")
    if day in follow_days:
        lines.append("○ follow-up")
    if day in work_days:
        lines.append("■ crew work day")
    if day in planned_days:
        lines.append("▲ planned")
    if day in overlap_days:
        lines.append("! two jobs planned")
    on_site = day_jobs.get(day) or ()
    if len(on_site) >= 2:
        lines.append(f"×{len(on_site)} on site")
    return lines


ON_IPHONE = _on_iphone()

# (Nov 20, 2026): the typed Estimator form survives a trip to another page. Streamlit drops a widget's value
# on a run that does not draw it (Office -> Follow-ups and back cleared Customer and Scope). A plain copy is kept on
# every run and put back only when the widget's key is missing, so nothing is ever added to text already there.
_KEPT_FORM_KEYS = ("customer_name", "customer_address", "customer_phone", "customer_email", "job", "job_name")
_KEPT_FORM = "_kept_estimator_form"


def keep_estimator_form(state) -> None:
    kept = dict(state.get(_KEPT_FORM) or {})
    for key in _KEPT_FORM_KEYS:
        if key in state:
            kept[key] = state[key]
    if state.get("loaded_estimate"):
        if "crm_customer_id" in state:
            kept["crm_customer_id"] = state["crm_customer_id"]
    else:
        kept.pop("crm_customer_id", None)
    state[_KEPT_FORM] = kept


def restore_estimator_form(state) -> None:
    kept = state.get(_KEPT_FORM) or {}
    for key in _KEPT_FORM_KEYS:
        if key not in state and key in kept:
            state[key] = kept[key]
    if state.get("loaded_estimate") and "crm_customer_id" not in state and "crm_customer_id" in kept:
        state["crm_customer_id"] = kept["crm_customer_id"]


st.set_page_config(
    page_title=_lab_brand.PAGE_TITLE if _LAB else "Estimator Takeoff",
    page_icon="static/apple-touch-icon.png",
    layout="wide",
    initial_sidebar_state="collapsed" if ON_IPHONE else "expanded",
)
if _LAB:
    _lab_sync_session_epoch()
desk_run_log.new_run(st.session_state)       # run log: no end row for an earlier run
keep_estimator_form(st.session_state)
ui_style.apply()
if not ON_IPHONE:
    ui_style.apply_desk()  # desk card look; never on the iPhone view
desk_settle.install()
if not ON_IPHONE:
    form_lock.install()  #: no typing or Build on a scope form the page has not finished redrawing
    import save_watch

    save_watch.install()  #: a save click that gets no answer says so (dead link), never silent
_app_login_gate()
_SIGNED_IN_AS = app_users.streamlit_user() if app_login.login_enabled() else ""   


def _open_lead_screen() -> bool:
    """Phone lead screen. Off with the flag, so a ?lead= link changes nothing."""
    import env_switch

    if not env_switch.on("TRT_LEADS_V2"):
        return False
    lead_id = str(st.query_params.get("lead") or "").strip()
    view = str(st.query_params.get("view") or "").strip()
    if not lead_id and view != "new-leads":
        return False
    if not app_users.may_real():                     #: a website lead is a real customer
        st.info(app_users.DENIED)
        return True
    import lead_page

    lead_page.render()
    return True


if _open_lead_screen():
    _show_version()
    st.stop()
_app_title = _lab_brand.PAGE_TITLE if _LAB else "Estimator Takeoff"
st.html(
    f"""
    <div id="trt-boot" hidden></div>
    <script>
    const doc = window.parent.document;
    function meta(name, content) {{
      let el = doc.querySelector('meta[name="' + name + '"]');
      if (!el) {{
        el = document.createElement("meta");
        el.setAttribute("name", name);
        doc.head.appendChild(el);
      }}
      el.setAttribute("content", content);
    }}
    meta("apple-mobile-web-app-capable", "yes");
    meta("mobile-web-app-capable", "yes");
    meta("apple-mobile-web-app-title", {_app_title!r});
    meta("apple-mobile-web-app-status-bar-style", "black-translucent");
    let icon = doc.querySelector('link[rel="apple-touch-icon"]');
    if (!icon) {{
      icon = document.createElement("link");
      icon.rel = "apple-touch-icon";
      doc.head.appendChild(icon);
    }}
    icon.href = "/app/static/apple-touch-icon.png";
    const collapseSidebar = () => {{
      const width = window.innerWidth || (window.parent && window.parent.innerWidth) || 9999;
      if (width > 640) return;
      const sb = doc.querySelector('section[data-testid="stSidebar"]');
      if (!sb || sb.getAttribute("aria-expanded") !== "true") return;
      const wrap = doc.querySelector('[data-testid="stSidebarCollapseButton"]');
      const collapse = (wrap && wrap.querySelector("button")) || wrap;
      if (collapse) collapse.click();
    }};
    collapseSidebar();
    setTimeout(collapseSidebar, 400);
    doc.addEventListener("click", (ev) => {{
      const target = ev.target;
      if (!target || !target.closest) return;
      const sb = doc.querySelector('section[data-testid="stSidebar"]');
      if (!sb || !sb.contains(target)) return;
      if (target.closest('[data-testid="stRadio"]') || target.closest("button")) {{
        setTimeout(collapseSidebar, 60);
      }}
    }}, true);
    if (!doc.getElementById("trt-boot")) {{
      const boot = doc.createElement("div");
      boot.id = "trt-boot";
      boot.hidden = true;
      doc.body.appendChild(boot);
    }}
    /* nav glyph: Money and Office chevrons are svg, not icon names */
    function trtChevronSvg(rootDoc, open) {{
      var svg = rootDoc.createElementNS("http://www.w3.org/2000/svg", "svg");
      svg.setAttribute("class", "trt-chevron");
      svg.setAttribute("viewBox", "0 0 24 24");
      svg.setAttribute("width", "20");
      svg.setAttribute("height", "20");
      svg.setAttribute("aria-hidden", "true");
      svg.setAttribute("focusable", "false");
      var path = rootDoc.createElementNS("http://www.w3.org/2000/svg", "path");
      path.setAttribute("fill", "#1F1A14");
      path.setAttribute("d", open
        ? "M7.4 9.2 12 13.8l4.6-4.6 1.4 1.4L12 16.6 6 10.6z"
        : "M9.2 7.4 13.8 12 9.2 16.6l1.4 1.4L16.6 12 10.6 6z");
      svg.appendChild(path);
      return svg;
    }}
    function trtStripNavGlyphs(rootDoc) {{
      rootDoc = rootDoc || doc;
      var want = {{ Money: true, Office: true }};
      var icons = rootDoc.querySelectorAll('[data-testid="stIconMaterial"]');
      Array.prototype.forEach.call(icons, function (icon) {{
        var name = (icon.textContent || "").replace(/\\s+/g, "");
        if (name !== "keyboard_arrow_right" && name !== "keyboard_arrow_down") {{
          return;
        }}
        var summary = icon.closest ? icon.closest("summary") : null;
        if (!summary) {{
          return;
        }}
        var label = (summary.textContent || "")
          .replace(/keyboard_arrow_right/g, "")
          .replace(/keyboard_arrow_down/g, "")
          .replace(/\\s+/g, " ")
          .trim();
        if (!want[label]) {{
          return;
        }}
        var box = summary.closest ? summary.closest('[data-testid="stExpander"]') : null;
        if (box && box.classList && box.classList.add) {{
          box.classList.add("trt-nav-expander");
        }}
        var open = name === "keyboard_arrow_down";
        icon.textContent = "";
        icon.appendChild(trtChevronSvg(rootDoc, open));
      }});
    }}
    /* end nav glyph */
    /* The runner has its own name. When this script runs in the top window,
       window.parent is window, so assigning window.parent.trtStripNavGlyphs
       would replace the function above with a wrapper that calls itself. */
    const parentWin = window.parent;
    parentWin.trtNavGlyphsRun = function () {{
      trtStripNavGlyphs(doc);
    }};
    if (!doc.getElementById("trt-nav-glyphs")) {{
      const mark = doc.createElement("div");
      mark.id = "trt-nav-glyphs";
      mark.hidden = true;
      doc.body.appendChild(mark);
      const watch = new parentWin.MutationObserver(function () {{
        parentWin.trtNavGlyphsRun();
      }});
      watch.observe(doc.body, {{ childList: true, subtree: true, characterData: true }});
    }}
    parentWin.trtNavGlyphsRun();
    </script>
    """,
    unsafe_allow_javascript=True,
)


@st.cache_data
def load_rate_card(profile_id: str):
    return engine_load_rate_card(required=False, profile=profile_id)


@st.cache_data
def load_philly_card():
    return engine_load_philly_card(required=False)


def save_rate_card(data: dict):
    app_users.gate("rate_card")          #: refused for a role that denies it (deskimator, testdocs)
    path = shop_card_path()
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)
    load_rate_card.clear()


def _clear_saved_quote_terms() -> None:
    """A new board does not inherit the last estimate's printed terms."""
    for key in (
        "saved_payment_terms",
        "saved_valid_until",
        "saved_payment_schedule",
        "saved_first_payment_percent",
    ):
        st.session_state.pop(key, None)


def _new_estimate() -> None:
    desk_run_log.mark_new_estimate(st.session_state)    # aid: off unless TRT_DESK_RUN_LOG=1
    # 16f ( / ): count the press on form_lock's marker, so the page knows when this press's run has landed
    st.session_state[form_lock.NEW_ESTIMATE_COUNT] = int(st.session_state.get(form_lock.NEW_ESTIMATE_COUNT) or 0) + 1
    st.session_state["sidebar_page"] = "Estimator"
    st.session_state.pop("customer_notes_kept", None)   #: a new estimate starts with its own notes
    _clear_saved_quote_terms()
    if _LAB:
        _lab_wipe_form_keys()
    else:
        last_estimate.clear()
        st.session_state.pop(_KEPT_FORM, None)
        _reset_estimate_state()             #: the same full reset as lab
    _page_run_after_new_estimate()          #: last (it ends the callback when it asks for a page run)


def _page_run_after_new_estimate() -> None:
    """ with the cursor still in a header box, the New estimate
 click reached the server together with that box's own change, and only the header fragment ran. The session was
 cleared and the header redrew empty, but the old board and "Board may be stale" stayed on the page (no page run
 until another click). When the click comes in a fragment-only run, st.rerun from this callback makes that run
 a whole-page run. A page run is never asked twice. It ends the callback, so callers call it last."""
    if _fragment_only_run():
        st.rerun()


def _quote_nav_row(key_prefix: str) -> None:
    with st.container(horizontal=True):
        #the click cleared the screen and then asked for a second full redraw. As the button's own callback
        # the clearing happens before the one redraw the click already causes.
        st.button(
            "New estimate",
            type="primary",
            icon=":material/note_add:",
            width="stretch",
            key=f"{key_prefix}_new_estimate",
            on_click=_new_estimate,
        )
        if st.button(
            "Reload page",
            icon=":material/refresh:",
            width="stretch",
            key=f"{key_prefix}_reload",
        ):
            st.html(
                "<script>window.parent.location.reload();</script>",
                unsafe_allow_javascript=True,
            )


def _on_shop_profile_change() -> None:
    label = st.session_state.get("shop_profile_select")
    pid = _PROFILE_BY_LABEL.get(label)
    if not pid:
        return
    if not app_users.may("app_settings"):          #: the shop profile is an app setting
        st.session_state["shop_profile_select"] = shop_profile_label(shop_profile_from_file())
        st.toast(app_users.DENIED)
        return
    set_shop_profile(pid)
    load_rate_card.clear()


st.session_state.setdefault(
    "shop_profile_select",
    shop_profile_label(shop_profile_from_file()),
)
_shop_profile = shop_profile_id()
_app_glitch = ""
try:
    rate_card = load_rate_card(_shop_profile)
except Exception as exc:
    _app_glitch = str(exc)
    rate_card = None
try:
    philly_card = load_philly_card()
except Exception:
    philly_card = None

DAY_RATE = (rate_card or {}).get("pricing_rules", {}).get("target_net_profit_per_day") or 200


def _on_everyday_nav() -> None:
    """An everyday page was picked. That replaces an Office page."""
    choice = st.session_state.get("sidebar_everyday")
    if choice:
        st.session_state["sidebar_page"] = choice


def _pick_office(name: str) -> None:
    st.session_state["sidebar_page"] = name


def _nav_radio(label, options, **kwargs):
    """Sidebar menu. Follow-ups stays in Office for website leads.

 Follow-ups is an Office page. Draft cards wait for TRT_FOLLOWUP_DRAFTS=1.
 Website leads on that page do not. ?page=Follow-ups opens it.
 Old ?page=Draft invoice and ?page=Trip log are sent to Invoices and
 Mileage. The everyday radio uses its own key so an Office page is not
 forced back into that list.
 """
    opts = list(options)
    followups_on = _followups.drafts_enabled()
    door = str(st.query_params.get("page") or "")
    st.session_state["_followup_drafts_on"] = bool(followups_on)
    if door == "Follow-ups" and not st.session_state.get("_door_applied"):
        st.session_state["sidebar_page"] = door
        st.session_state["_door_applied"] = True
    if kwargs.get("key") == "sidebar_everyday":
        current = st.session_state.get("sidebar_page") or (opts[0] if opts else "")
        if current in opts:
            #only write when out of sync; assigning every run sets
            # radio_proto.set_value=True and lets an in-flight rerun snap the browser radio back.
            if st.session_state.get("sidebar_everyday") != current:
                st.session_state["sidebar_everyday"] = current
        elif "sidebar_everyday" not in st.session_state or st.session_state.get("sidebar_everyday") is not None:
            st.session_state["sidebar_everyday"] = None
    return st.radio(label, opts, **kwargs)


def _working_model_names() -> list[str]:
    """Models this computer can run. Probed once per browser session."""
    probed = st.session_state.get("_local_models")
    if not isinstance(probed, list):
        probed = sorted(model_registry.probe_local_models())
        st.session_state["_local_models"] = probed
    return model_registry.available_models(local_names=set(probed))


def _pick_model() -> str:
    names = _working_model_names()
    if not names:
        st.caption("No model is available on this computer right now.")
    # Off is always on the menu (never the default) so a tester can check the
    # card totals with no Qwen, then pick Qwen again, without a restart.
    choices = model_registry.picker_choices(names)
    default = model_registry.picker_default(names)
    if st.session_state.get("engine_model") not in choices:
        st.session_state["engine_model"] = default
    return st.selectbox(
        "Model",
        choices,
        key="engine_model",
        format_func=model_registry.display_name,
        label_visibility="collapsed",
    )


def _books_screen_installed() -> bool:
    """Books is a screen in the folder next to this app. Hide it until that file is here."""
    return (Path(__file__).resolve().parent.parent / "books" / "books_page.py").is_file()


def _render_letterhead_picker() -> None:
    """Pick the PDF picture. The spreadsheet and the prices stay as they are."""
    import shop_profiles

    choices = shop_profiles.letterhead_choices()
    current = shop_profiles.letterhead_label()
    if current not in choices:
        choices = [current, *choices]
    if "pdf_letterhead_pick" not in st.session_state:
        st.session_state["pdf_letterhead_pick"] = current
    st.selectbox("PDF letterhead", choices, key="pdf_letterhead_pick")
    st.caption("Shown on the PDF.")
    if st.button("Use this letterhead", key="pdf_letterhead_save"):
        if not app_users.may("templates"):           #: template setup (allowed for deskimator)
            st.error(app_users.DENIED)
            return
        try:
            shop_profiles.set_letterhead(str(st.session_state.get("pdf_letterhead_pick") or ""))
        except shop_profiles.ShopProfileError as exc:
            st.error(str(exc))
        else:
            st.success("Saved. The next PDF uses it.")


def _pdf_folder_on_this_computer() -> bool:
    """Open PDF folder only on this computer's own screen.

 From a phone or another computer the button would open a folder
 here, not on the screen Ed is looking at.
 """
    if ON_IPHONE:
        return False
    try:
        headers = st.context.headers
        host = str(headers.get("Host") or headers.get("host") or "")
    except Exception:
        return False
    name = host.split(":")[0].strip().lower()
    return name in {"localhost", "127.0.0.1"}


def _plain_pay_reason(reason: str) -> str:
    text = str(reason or "")
    low = text.casefold()
    if not text:
        return ""
    if "return" in low:
        return "Pay links are off until the link people come back to is set on this computer."
    if "not installed" in low or "package" in low:
        return "Pay links are off until card payments are installed on this computer."
    if "live" in low:
        return "Pay links are off until the live card account is connected."
    return "Pay links are off until the card account is connected."


def _books_status_caption() -> tuple[bool, str]:
    ok, msg = backup_drive_status()
    low = str(msg or "").casefold()
    if not ok:
        return False, "The books folder isn't set on this computer."
    if "skipped" in low or "unplugged" in low:
        return True, "Books are on this computer. The backup drive isn't connected."
    if "test root" in low or "sandbox" in low:
        return True, ""
    return True, "Books are on this computer."


with st.sidebar:
    st.markdown("**The Remediation Tech**")
    _door = str(st.query_params.get("page") or "")
    _receipts_on = _receipts.receipts_enabled()
    _doors = ("Books", "Mileage", "Receipts") if _receipts_on else ("Books", "Mileage")
    _books_on = _books_screen_installed()
    #the pages that are always there open from the address too (the others have their own checks below).
    if _door in ("Estimator", "Jobs", "Customers", "Invoices", "Rate card") \
            and not st.session_state.get("_door_applied"):
        st.session_state["sidebar_page"] = _door
        st.session_state["_door_applied"] = True
    if _door in _doors and not st.session_state.get("_door_applied"):
        if _door != "Books" or _books_on:
            st.session_state["sidebar_page"] = _door
            st.session_state["_door_applied"] = True
    if _door == "Schedule C" and not st.session_state.get("_door_applied"):
        st.session_state["sidebar_page"] = "Schedule C"
        st.session_state["_door_applied"] = True
    if _door == "Subs" and not st.session_state.get("_door_applied"):
        st.session_state["sidebar_page"] = "Subs"
        st.session_state["_door_applied"] = True
    if _door == "Trip log" and not st.session_state.get("_door_applied"):
        st.session_state["sidebar_page"] = "Mileage"
        st.session_state["_door_applied"] = True
    if _door == "Draft invoice" and not st.session_state.get("_door_applied"):
        st.session_state["sidebar_page"] = "Invoices"
        st.session_state["show_draft_invoice"] = True
        st.session_state["_door_applied"] = True
    _year_end_on = _year_end.year_end_enabled()
    if _year_end_on and _door == "Year-end" and not st.session_state.get("_door_applied"):
        st.session_state["sidebar_page"] = "Year-end"
        st.session_state["_door_applied"] = True
    if not _year_end_on and st.session_state.get("sidebar_page") == "Year-end":
        st.session_state["sidebar_page"] = "Estimator"
    import today_board as _today_board
    _today_on = _today_board.today_enabled()
    if _today_on and _door == "Today" and not st.session_state.get("_door_applied"):
        st.session_state["sidebar_page"] = "Today"
        st.session_state["_door_applied"] = True
    if not _today_on and st.session_state.get("sidebar_page") == "Today":
        st.session_state["sidebar_page"] = "Estimator"
    if st.session_state.get("sidebar_page") in {"On site", "Phone"}:
        st.session_state["sidebar_page"] = "Estimator"
    if st.session_state.get("sidebar_page") == "Trip log":
        st.session_state["sidebar_page"] = "Mileage"
    if st.session_state.get("sidebar_page") == "Draft invoice":
        st.session_state["sidebar_page"] = "Invoices"
        st.session_state["show_draft_invoice"] = True
    if not _receipts_on and st.session_state.get("sidebar_page") == "Receipts":
        st.session_state["sidebar_page"] = "Estimator"
    if not _books_on and st.session_state.get("sidebar_page") == "Books":
        st.session_state["sidebar_page"] = "Estimator"
    _pages = [
        "Estimator",
        "Jobs",
        "Customers",
        "Mileage",
    ]
    if _today_on:
        _pages.insert(0, "Today")
    # 17b: the sidebar lists only the pages this sign-in may open (app_roles.json pages_denied). The page gate
    # below still refuses the rest on the server.: a page it may not open (an old ?page=Today bookmark, the
    # first page after sign-in) becomes the first page it may open: testdocs lands on Estimator, ed keeps Today.
    _pages = [_p for _p in _pages if app_users.page_allowed(_p)] or ["Estimator"]
    if st.session_state.get("sidebar_page") and not app_users.page_allowed(st.session_state["sidebar_page"]):
        st.session_state["sidebar_page"] = _pages[0]
    page = _nav_radio(
        "Go to",
        _pages,
        label_visibility="collapsed",
        key="sidebar_everyday",
        on_change=_on_everyday_nav,
        index=None,
    )
    held = st.session_state.get("sidebar_page")
    if page and (not held or held in _pages):
        st.session_state["sidebar_page"] = page
    elif held:
        page = held
    else:
        page = page or "Estimator"
    if not app_users.page_allowed(page):   # round 18: a door set in _nav_radio (?page=Follow-ups) too
        page = _pages[0]
        st.session_state["sidebar_page"] = page
    desk_settle.mark_target(page)
    if page != "Jobs":
        st.session_state["_jobs_showing"] = False
    _money = ["Invoices", "Schedule C"]
    if _receipts_on:
        _money.insert(1, "Receipts")
    # (Nov 20, 2026): the Money and Office groups are keyed, so a group Ed opened stays open across page
    # changes instead of collapsing on every run. Going to a page opens its own group; Ed can still close it.
    _nav_moved = st.session_state.get("_nav_last_page") != page
    st.session_state["_nav_last_page"] = page
    #?page= in the address opens a page once, when the browser loads it. From here on the address follows
    # the page on screen, so it must never pull the sidebar back to the page it named earlier.
    st.session_state["_door_applied"] = True
    if _nav_moved:
        #a page visit counter; Follow-ups' Email history keeps its row order for one visit.
        st.session_state["_nav_visit"] = int(st.session_state.get("_nav_visit", 0)) + 1
        try:
            if page != "Follow-ups":
                #the Follow-ups card keeps its picks in the address (?page=Follow-ups&camp=...); another
                # page drops them.
                for _param in ("camp", "inv", "est"):
                    if _param in st.query_params:
                        del st.query_params[_param]
            #the page on screen is in the address (?page=Estimator), so a reload (F5) comes back to it
            # instead of landing on Today. A website-lead link (?lead=) keeps its own address.
            if "lead" not in st.query_params and st.query_params.get("page") != page:
                st.query_params["page"] = page
        except Exception:
            pass
    _money = [_p for _p in _money if app_users.page_allowed(_p)]        # 17b 
    if _nav_moved and page in _money:
        st.session_state["nav_money"] = True
    with (st.expander("Money", key="nav_money", on_change="rerun",
                      **({} if "nav_money" in st.session_state else {"expanded": page in _money}))
          if _money else st.empty()):
        for _name in _money:
            st.button(
                _name,
                key="money_" + _name.replace(" ", "_"),
                on_click=_pick_office,
                args=(_name,),
                type="primary" if page == _name else "secondary",
                width="stretch",
            )
    _office = ["Follow-ups", "Subs", "Rate card"]
    if _books_on:
        _office.append("Books")
    if _year_end_on:
        _office.append("Year-end")
    _office = [_p for _p in _office if app_users.page_allowed(_p)]      # 17b 
    if _nav_moved and page in _office:
        st.session_state["nav_office"] = True
    with (st.expander("Office", key="nav_office", on_change="rerun",
                      **({} if "nav_office" in st.session_state else {"expanded": page in _office}))
          if _office else st.empty()):
        for _name in _office:
            st.button(
                _name,
                key="office_" + _name.replace(" ", "_"),
                on_click=_pick_office,
                args=(_name,),
                type="primary" if page == _name else "secondary",
                width="stretch",
            )
    _env_profile = env_shop_profile()
    if _env_profile:
        st.session_state["shop_profile_select"] = shop_profile_label(_env_profile)
    st.selectbox(
        "Shop profile",
        _PROFILE_LABELS,
        key="shop_profile_select",
        on_change=None if _env_profile else _on_shop_profile_change,
        disabled=bool(_env_profile) or not app_users.may("app_settings"),   # round 18: shown, not changed
    )
    if _env_profile:
        st.caption(f"Locked to {shop_profile_label(_env_profile)} on this computer.")
    _quote_nav_row("sidebar")
    if not ON_IPHONE:
        with st.expander("Model", expanded=False):
            model = _pick_model()
    else:
        _phone_models = _working_model_names()
        model = model_registry.picker_default(_phone_models) if _phone_models else DEFAULT_MODEL
    _job_reader_mod.set_qwen_off(model_registry.is_off(model))
    if _LAB:
        st.session_state["lab_model"] = model
    if app_login.login_enabled():
        if _SIGNED_IN_AS:
            st.caption(f"Signed in as {_SIGNED_IN_AS}")      #: named logins only
        st.link_button("Sign out", "/app-logout", width="stretch", key="sign_out_sidebar")
        st.html(_SIGN_OUT_SAME_TAB, unsafe_allow_javascript=True)        # 17b: in this tab

if app_login.login_enabled() and ON_IPHONE:
    if _SIGNED_IN_AS:
        st.caption(f"Signed in as {_SIGNED_IN_AS}")
    st.link_button("Sign out", "/app-logout", width="stretch", key="sign_out_phone")
    st.html(_SIGN_OUT_SAME_TAB, unsafe_allow_javascript=True)            # 17b: in this tab

if rate_card is None:
    st.error(
        "The rate card didn't load. Refresh the page. "
        "If it stays blank, restart the estimator on this computer."
    )
    _show_version()
    st.stop()

def _apply_saved_customer() -> None:
    """Fill a different saved customer. The form is not written until Save."""
    name = " ".join(str(st.session_state.get("customer_name") or "").split())
    applied = " ".join(str(st.session_state.get("customer_applied") or "").split())
    if name.casefold() == applied.casefold():
        return
    rec = customer_store.lookup(name) if app_users.may_touch(name) else None   #: TEST-only fills TEST only
    if rec:
        st.session_state.customer_name = rec["name"]
        st.session_state.customer_address = rec.get("address") or ""
        st.session_state.customer_email = rec.get("email") or ""
        if rec.get("phone"):
            st.session_state.customer_phone = rec.get("phone") or ""
        st.session_state.customer_applied = rec["name"]
        return
    if applied and customer_store.lookup(applied) and applied.casefold() != name.casefold():
        st.session_state.customer_address = ""
        st.session_state.customer_email = ""
    st.session_state.customer_applied = name


def _autosave_customer_address() -> None:
    """Address stays on the form until Save. Nothing is written here."""
    return


def _autosave_customer_email() -> None:
    """Email stays on the form until Save. Nothing is written here."""
    return


def _is_test_name(name: object) -> bool:
    """TEST as a whole first word or prefix token, any case ("TEST Brown", "test 123"); "Testa Rossi" is real. The one rule is test_paths.is_test_word."""
    from test_paths import is_test_word

    return is_test_word(name)


def _remember_customer(name: str, address: str, email: str = "", phone: str = "") -> None:
    """Save the customer's contact fields on Create estimate / Save as change order.

 (2026-11-18): a TEST customer is never written to customers.json (lab or live). The form keeps the name,
 the same way a TEST save never writes last_estimate.json.
 """
    from test_paths import is_test_label

    if is_test_label(" ".join(str(name or "").split())):
        st.session_state.customer_applied = " ".join(str(name or "").split())
        return
    saved = customer_store.upsert_customer(name=name, address=address, email=email, phone=phone)
    if saved:
        st.session_state.customer_applied = saved["name"]


def _write_last_estimate_on_save(sheet: dict | None, adjusted: dict | None = None) -> None:
    """Create estimate and Save as change order write last_estimate.json.

 A customer name that starts with TEST never writes that file.
 Build, Nudge, and customer fields do not call this.
 """
    if not isinstance(sheet, dict):
        return
    name = str(sheet.get("customer_name") or "")
    if _is_test_name(name):
        return
    last_estimate.save(sheet, adjusted)


def _export_with_pdf(
    path: Path,
    name: str,
    kind: str,
    *,
    signature_block: bool = False,
    allowances_block: bool = False,
    allowances: list | None = None,
) -> dict:
    """Build the export-session dict, attaching a customer PDF when possible.

 PDF generation is best-effort — a soffice/fit-check failure never fails
 the xlsx save, it just adds a soft warning to the export dict instead.
 The signature block is off unless this export asks for it.
 """
    export = {
        "data": path.read_bytes(),
        "name": name,
        "path": str(path),
        "kind": kind,
    }
    try:
        pdf_path = _export_pdf.customer_pdf(
            path,
            signature_block=signature_block,
            allowances_block=allowances_block,
            allowances=allowances,
        )
    except Exception:
        pdf_path = None
    except Exception:
        pdf_path = None
    if pdf_path is not None:
        export["pdf_path"] = str(pdf_path)
    else:
        export["pdf_warning"] = "PDF export skipped (LibreOffice unavailable or conversion failed). Spreadsheet still saved."
    return export


def _rows_with_files(rows: list) -> list:
    """: saved estimates whose workbook is still on disk."""
    return [rec for rec in rows or [] if Path(str(rec.get("xlsx") or "")).is_file()]


SAVED_FILE_GONE = "That estimate file is gone. The list is refreshed."
PICK_AGAIN = "The list changed while you picked. Pick the estimate again."
SAVED_PICK_SHOWN = "_saved_pick_shown"     #: label -> file for every saved-estimates list drawn this session


def _remember_shown_labels(labels: list) -> None:
    """: keep each label the picker drew and its file, so a pick made on a list the page still showed resolves."""
    shown = dict(st.session_state.get(SAVED_PICK_SHOWN) or {})
    for label, path in labels or []:
        shown.pop(label, None)
        shown[label] = str(path)                  # newest last
    while len(shown) > 600:
        shown.pop(next(iter(shown)))
    st.session_state[SAVED_PICK_SHOWN] = shown


def _resolve_saved_pick(picked: object) -> tuple[str, str]:
    """: (file, notice) for the picker's value.

 Streamlit 1.66 sends a selectbox's LABEL to the server, not the option, and a label that is not on the list of
 this run comes back as that text. The saved-estimates label changes when the estimate is opened or updated, so a
 pick made on a page still showing the older list (a slow page) arrived as a label, and the app said the file was
 gone. A label drawn earlier in this session is its file again; a file that is really gone still says so; an
 unknown label asks for a new pick."""
    text = str(picked or "")
    if not text:
        return "", ""
    if Path(text).is_file():
        return text, ""
    path = (st.session_state.get(SAVED_PICK_SHOWN) or {}).get(text)
    if path:
        return (path, "") if Path(path).is_file() else ("", SAVED_FILE_GONE)
    if text.endswith(".xlsx") and ("/" in text or "\\" in text):
        return "", SAVED_FILE_GONE                 # a file path whose file was deleted 
    return "", PICK_AGAIN


def _revision_tag(xlsx: object) -> str:
    """"R2" for Estimate_..._v2.xlsx; "" for a first save."""
    m = re.search(r"_v(\d+)$", Path(str(xlsx or "")).stem)
    return f"R{int(m.group(1))}" if m and int(m.group(1)) > 1 else ""


def _saved_estimate_labels(rows: list) -> list:
    """(label, path) for each saved estimate whose file is on disk, in list order.: a revision says so ("... · R2"), and two files that share a label each show their file name, so no two rows
 look the same.: a label is figured from every saved row, the ones whose file is gone included, so a row whose
 file still exists keeps its label when another row's file is deleted (it used to change and look dropped).
 """
    def base(rec: dict) -> str:
        prefix = "Recent · " if rec.get("recent") else ""
        tag = _revision_tag(rec.get("xlsx"))
        return f"{prefix}{rec['label']}" + (f" · {tag}" if tag else "")

    counts: dict = {}
    for rec in rows or []:
        counts[base(rec)] = counts.get(base(rec), 0) + 1
    out, used = [], set()
    for rec in rows or []:
        label = base(rec)
        if counts[label] > 1:
            label = f"{label} · {Path(str(rec.get('xlsx') or '')).name}"
        if not Path(str(rec.get("xlsx") or "")).is_file():
            continue
        while label in used:                      # never two rows on one label, whatever the names are
            label = f"{label} ·"
        used.add(label)
        out.append((label, str(rec["xlsx"])))
    return out


def _gone_pick_notice(picked: object) -> str:
    """: the picked estimate's file was deleted: say so, do not reset in silence. ``picked`` is the file's path
 (the picker's value), never its label: a label changes when the estimate is opened, updated or its status moves, and
 a row whose file is still on disk is never "gone" (ET review of 84121b3)."""
    return SAVED_FILE_GONE if picked and not Path(str(picked)).is_file() else ""


def _saved_pick_label(label_by_path: dict):
    """format_func for the saved-estimates picker: the options are file paths, the text shown is the row's label."""
    return lambda value: label_by_path.get(str(value), str(value))


def _loaded_rec_from_path(xlsx: str) -> dict | None:
    path = Path(xlsx)
    if not path.is_file():
        return None
    return _saved_estimates.hydrate_record(_saved_estimates.record_from_xlsx(path))


def _refresh_loaded_estimate() -> dict:
    """ /: the loaded estimate's status, label and invoice number, read again from its file.

 The header kept the label from when the estimate was opened, so it said Open while Won was lit, and it never showed
 an invoice number written after the open. Only the display fields are refreshed; the board is not touched."""
    loaded = st.session_state.get("loaded_estimate")
    if not isinstance(loaded, dict) or not loaded.get("xlsx"):
        return loaded or {}
    try:
        rec = _loaded_rec_from_path(str(loaded["xlsx"]))
    except Exception:
        rec = None
    if rec:
        for key in ("status", "has_invoice", "total", "job_number", "quote_number", "invoice_number"):
            loaded[key] = rec.get(key)
        loaded["invoices"] = [str(p) for p in rec.get("invoices") or []]
        loaded["label"] = rec.get("label") or loaded.get("label")
        st.session_state["loaded_estimate"] = loaded
    return loaded


def _loaded_is_stale(loaded: dict) -> bool:
    """The saved file's status, quote number, or invoice number is no longer what the loaded panel holds."""
    try:
        snap = _saved_estimates.read_snapshot(Path(str(loaded.get("xlsx") or "")))
    except Exception:
        return False
    if not isinstance(snap, dict):
        return False
    # ET review of df0e3d4: compare the canonical status. A legacy "invoiced" file is "won" on the panel, and the raw
    # words never matched, so the file was read again on every redraw.
    if str(snap.get("status") or "").strip() and _saved_estimates.normalize_status(snap.get("status")) != \
            _saved_estimates.normalize_status(loaded.get("status")):
        return True
    snap_q = str(snap.get("quote_number") or "").strip()
    if snap_q and snap_q != str(loaded.get("quote_number") or "").strip():
        return True
    return str(snap.get("invoice_number") or "").strip() != str(loaded.get("invoice_number") or "").strip()


def _loaded_quote_number(loaded: dict | None = None) -> str:
    """: the open estimate's Q number, refreshed from its snapshot when missing on the dict."""
    rec = loaded if isinstance(loaded, dict) else st.session_state.get("loaded_estimate")
    if not isinstance(rec, dict) or not rec:
        return ""
    qn = str(rec.get("quote_number") or "").strip()
    if qn:
        return qn
    xlsx = str(rec.get("xlsx") or "").strip()
    if xlsx and Path(xlsx).is_file():
        try:
            snap = _saved_estimates.read_snapshot(Path(xlsx))
        except Exception:
            snap = {}
        qn = str((snap or {}).get("quote_number") or "").strip()
        if qn:
            rec["quote_number"] = qn
            if loaded is None and isinstance(st.session_state.get("loaded_estimate"), dict):
                st.session_state["loaded_estimate"] = rec
    return qn


def _board_header_title(loaded: dict | None = None) -> str:
    """: board subheader title — shows the open estimate's Q number while loaded."""
    qn = _loaded_quote_number(loaded)
    return f"{LABEL_FORMULA} · {qn}" if qn else LABEL_FORMULA


def _loaded_header(loaded: dict) -> str:
    """The loaded-estimate header line: the quote number (when set), saved label, and revision (R2)."""
    label = str(loaded.get("label") or Path(str(loaded.get("xlsx") or "")).name)
    tag = _revision_tag(loaded.get("xlsx"))
    if tag and not re.search(rf"\b{tag}\b", label):
        label = f"{label} · {tag}"
    qn = _loaded_quote_number(loaded)
    if qn and qn not in label:
        return f"**Loaded estimate** · {qn} · {label}"
    return f"**Loaded estimate** · {label}"


ACCEPTED_BY_NEEDED = "Type who accepted in Accepted by. Nothing was saved."
ACCEPT_SAVED = ("Acceptance saved. This version is locked: Update and Regenerate are off. "
                "Save a new revision to change it.")


def _set_loaded_estimate(rec: dict) -> None:
    snap = rec.get("snapshot") if isinstance(rec.get("snapshot"), dict) else None
    if snap is None:
        try:
            snap = _saved_estimates.read_snapshot(Path(rec["xlsx"]))
        except Exception:
            snap = {}
    st.session_state["loaded_estimate"] = {
        "xlsx": str(rec["xlsx"]),
        "job_key": rec["job_key"],
        "work": rec.get("work") or "",
        "year": rec["year"],
        "last_name": rec["last_name"],
        "status": rec["status"],
        "has_invoice": rec["has_invoice"],
        "invoices": [str(p) for p in rec.get("invoices") or []],
        "total": rec.get("total"),
        "label": rec.get("label") or rec["xlsx"].stem,
        "job_number": rec.get("job_number"),
        "quote_number": rec.get("quote_number") or (str(snap.get("quote_number") or "").strip() or None),
        "invoice_number": rec.get("invoice_number"),
        "customer_id": str(snap.get("customer_id") or "").strip() or None,
        # Snapshot of customer/address at load time — lets the job-key logic
        # tell "still this customer" apart from "user edited the form" so a
        # reopened estimate's job_key/folder never silently moves underfoot.
        "loaded_customer_name": " ".join(str(rec.get("customer_name") or "").split()),
        "loaded_customer_address": " ".join(str(rec.get("customer_address") or "").split()),
    }
    customer_name = " ".join(str(rec.get("customer_name") or "").split())
    customer_address = " ".join(str(rec.get("customer_address") or "").split())
    quote_number = str(rec.get("quote_number") or snap.get("quote_number") or "").strip()
    xlsx = str(rec["xlsx"])
    work = str(rec.get("work") or "")
    of = snap.get("change_order_of") if isinstance(snap.get("change_order_of"), dict) else None
    if str(snap.get("doc_kind") or "") == "change_order" and isinstance(of, dict):
        quote_number = str(of.get("original_quote") or "")
        xlsx = str(of.get("original_xlsx") or "")
        work = str(of.get("original_work") or "")
    st.session_state["co_base"] = {
        "xlsx": xlsx,
        "job_key": rec.get("job_key") or "",
        "year": rec.get("year"),
        "last_name": rec.get("last_name") or "",
        "customer_name": customer_name,
        "customer_address": customer_address,
        "work": work,
        "quote_number": quote_number,
    }
    st.session_state.pop("co_rebuilt_latest", None)


def _co_party_matches(party: dict) -> bool:
    """Same collapsed casefold compare as a loaded estimate's customer/address."""
    name = " ".join(str(st.session_state.get("customer_name") or "").split()).casefold()
    addr = " ".join(str(st.session_state.get("customer_address") or "").split()).casefold()
    return (
        name == " ".join(str(party.get("customer_name") or "").split()).casefold()
        and addr == " ".join(str(party.get("customer_address") or "").split()).casefold()
    )


CO_BASE_GONE = ("That estimate file is gone, so a change order cannot be saved against it. "
                "Create estimate saves this board as a new estimate.")


def _co_base_file_gone(base: object) -> bool:
    """: the saved estimate a change order would be measured against has no file on disk any more. A change order
 is the lines that were not on the original; with the original gone every line would count as new."""
    if not isinstance(base, dict) or not base:
        return False
    xlsx = str(base.get("xlsx") or "")
    return bool(xlsx) and not Path(xlsx).is_file()


def _matching_co_base() -> dict | None:
    base = st.session_state.get("co_base")
    if isinstance(base, dict) and base and _co_party_matches(base):
        return base
    return None


def _match_co_scope_rows(
    original_items: list,
    scope_live_rows: list[dict],
) -> tuple[dict[int, dict], set[int], list[int]]:
    """Pair ``scope_live_rows`` against non-minimum rows in ``original_items`` (/355/356/).

 Returns ``(live_match, matched_orig_pos, missing_orig_pos)`` where:
 - ``live_match`` maps index in ``scope_live_rows`` -> matched row in ``original_items``;
 - ``matched_orig_pos`` is the set of indices in ``original_items`` paired to a live row;
 - ``missing_orig_pos`` lists indices in ``original_items`` (in baseline order) that were either
 unmatched with positive total or matched to a live row with a strictly smaller total.
 """
    from decimal import Decimal
    from money import money as _money

    def _key(row: dict) -> str:
        return re.sub(r"\s+", " ", str((row or {}).get("description") or "").strip().lower())

    def _cents(val: object) -> Decimal:
        got = _money(val)
        return got if got is not None else Decimal("0.00")

    orig_custom: list[tuple[int, str, str, Decimal, Decimal, dict]] = []
    orig_custom_idx_by_id: dict[str, int] = {}
    orig_non_custom: list[tuple[int, str, Decimal, dict]] = []
    for orig_pos, row in enumerate(original_items):
        if not isinstance(row, dict) or _job_minimum.is_minimum_row(row):
            continue
        if _custom_lines.is_custom(row):
            cid = str(row.get("id") or "").strip()
            idx = len(orig_custom)
            orig_custom.append((orig_pos, cid, _key(row), _cents(row.get("unit_price")), _cents(row.get("total")), row))
            if cid:
                orig_custom_idx_by_id[cid] = idx
        else:
            orig_non_custom.append((orig_pos, _key(row), _cents(row.get("total")), row))

    used_orig_custom: set[int] = set()
    used_orig: set[int] = set()
    live_match: dict[int, dict] = {}
    matched_orig_to_live: dict[int, dict] = {}

    # Pass 1a: pair custom lines by id first so existing lines keep their exact partner
    # and a newly added custom line with the same description is not swallowed by an id-matched line.
    for live_i, row in enumerate(scope_live_rows):
        if not _custom_lines.is_custom(row):
            continue
        cid = str(row.get("id") or "").strip()
        if cid and cid in orig_custom_idx_by_id:
            oi = orig_custom_idx_by_id[cid]
            if oi not in used_orig_custom:
                used_orig_custom.add(oi)
                orig_pos, _ocid, _ok, _oup, _otot, orow = orig_custom[oi]
                live_match[live_i] = orow
                matched_orig_to_live[orig_pos] = row

    # Pass 1b: pair remaining custom lines (e.g. retyped with new ids after reopening an earlier file)
    # by exact (normalized description, unit_price, total), then (normalized description, total).
    for live_i, row in enumerate(scope_live_rows):
        if live_i in live_match or not _custom_lines.is_custom(row):
            continue
        k = _key(row)
        up = _cents(row.get("unit_price"))
        tot = _cents(row.get("total"))
        found_i = None
        for oi, (_opos, _ocid, ok, oup, otot, _orow) in enumerate(orig_custom):
            if oi not in used_orig_custom and ok == k and oup == up and otot == tot:
                found_i = oi
                break
        if found_i is None:
            for oi, (_opos, _ocid, ok, _oup, otot, _orow) in enumerate(orig_custom):
                if oi not in used_orig_custom and ok == k and otot == tot:
                    found_i = oi
                    break
        if found_i is not None:
            used_orig_custom.add(found_i)
            orig_pos, _ocid, _ok, _oup, _otot, orow = orig_custom[found_i]
            live_match[live_i] = orow
            matched_orig_to_live[orig_pos] = row

    # Pass 1c: pair any still-unmatched custom line against a remaining unconsumed base custom line
    # with the same normalized description so a retyped line with a changed amount or qty emits only the delta.
    for live_i, row in enumerate(scope_live_rows):
        if live_i in live_match or not _custom_lines.is_custom(row):
            continue
        k = _key(row)
        for oi, (orig_pos, _ocid, ok, _oup, _otot, orow) in enumerate(orig_custom):
            if oi not in used_orig_custom and ok == k:
                used_orig_custom.add(oi)
                live_match[live_i] = orow
                matched_orig_to_live[orig_pos] = row
                break

    # Pass 2a: pair unchanged non-custom lines by (normalized description, cents total) so reordered
    # duplicate descriptions do not produce spurious deltas.
    for live_i, row in enumerate(scope_live_rows):
        if _custom_lines.is_custom(row):
            continue
        k = _key(row)
        tot = _cents(row.get("total"))
        for orig_i, (orig_pos, ok, otot, orow) in enumerate(orig_non_custom):
            if orig_i not in used_orig and ok == k and otot == tot:
                used_orig.add(orig_i)
                live_match[live_i] = orow
                matched_orig_to_live[orig_pos] = row
                break

    # Pass 2b: pair remaining non-custom lines by normalized description.
    for live_i, row in enumerate(scope_live_rows):
        if live_i in live_match or _custom_lines.is_custom(row):
            continue
        k = _key(row)
        for orig_i, (orig_pos, ok, _otot, orow) in enumerate(orig_non_custom):
            if orig_i not in used_orig and ok == k:
                used_orig.add(orig_i)
                live_match[live_i] = orow
                matched_orig_to_live[orig_pos] = row
                break

    missing_orig_pos: list[int] = []
    for orig_pos, row in enumerate(original_items):
        if not isinstance(row, dict) or _job_minimum.is_minimum_row(row):
            continue
        orig_tot = _cents(row.get("total"))
        if orig_pos in matched_orig_to_live:
            if _cents(matched_orig_to_live[orig_pos].get("total")) < orig_tot:
                missing_orig_pos.append(orig_pos)
        elif orig_tot > 0:
            missing_orig_pos.append(orig_pos)

    return live_match, set(matched_orig_to_live.keys()), missing_orig_pos


def _change_order_delta_detail(
    base: dict | None,
    items: list,
    new_total: object,
    *,
    prior_items: list | None = None,
    prior_total: object = None,
) -> tuple[float | None, list[dict], bool]:
    """Original (or previous CO) total, signed delta lines, and whether any baseline scope line was removed/reduced."""
    from decimal import Decimal, InvalidOperation
    from money import money as _money

    original_items: list = []
    original_total = None
    if prior_items is not None:
        original_items = [row for row in prior_items if isinstance(row, dict)]
        original_total = prior_total
        if original_total in (None, "") and original_items:
            original_total = _board_total(original_items)
    elif isinstance(base, dict) and base.get("xlsx"):
        rec = _loaded_rec_from_path(str(base.get("xlsx") or ""))
        if rec:
            snap = rec.get("snapshot") if isinstance(rec.get("snapshot"), dict) else {}
            sheet, _adj = _saved_estimates.sheet_data_from_record(rec)
            snap_selected = snap.get("selected_items")
            if isinstance(snap_selected, list) and snap_selected:
                original_items = [row for row in snap_selected if isinstance(row, dict)]
            else:
                original_items = [row for row in ((sheet or {}).get("items_formula") or []) if isinstance(row, dict)]
            #the original is the saved estimate's sold total (selected_total), the figure the
            # invoice and close.txt use. A snapshot's stored board figure can be stale: one job said
            # $N while its saved lines and sold total were $N.
            original_total = snap.get("selected_total")
            if original_total in (None, "") and original_items:
                original_total = _board_total(original_items)
            if original_total in (None, ""):
                original_total = rec.get("total")

    def _cents(val: object) -> Decimal:
        got = _money(val)
        return got if got is not None else Decimal("0.00")

    def _dec(val: object) -> Decimal | None:
        if val in (None, "") or isinstance(val, bool):
            return None
        try:
            got = Decimal(str(val).strip())
            return got if got.is_finite() else None
        except (InvalidOperation, ValueError):
            return None

    def _delta_row(new_row: dict, orig_row: dict) -> dict | None:
        diff_tot = _cents(new_row.get("total")) - _cents(orig_row.get("total"))
        if diff_tot == 0:
            return None
        row = dict(new_row)
        row.pop("min_qty_applied", None)
        row.pop("min_qty", None)
        row["price_override"] = True
        new_qty = _dec(new_row.get("quantity"))
        orig_qty = _dec(orig_row.get("quantity"))
        new_up = _cents(new_row.get("unit_price"))
        qty_diff = (new_qty - orig_qty) if (new_qty is not None and orig_qty is not None) else None
        if diff_tot > 0:
            if qty_diff is not None and qty_diff > 0 and new_up > 0 and _money(qty_diff * new_up) == diff_tot:
                row["quantity"] = int(qty_diff) if qty_diff == int(qty_diff) else float(qty_diff)
                row["unit_price"] = float(new_up)
            else:
                row["quantity"] = 1
                row["unit_price"] = float(diff_tot)
        else:
            # (Ed ruling ): reduced lines emit as negative credits (unit_price and total signed negative).
            orig_up = _cents(orig_row.get("unit_price"))
            abs_qty_diff = (-qty_diff) if (qty_diff is not None and qty_diff < 0) else None
            if abs_qty_diff is not None and new_up > 0 and _money(abs_qty_diff * (-new_up)) == diff_tot:
                row["quantity"] = int(abs_qty_diff) if abs_qty_diff == int(abs_qty_diff) else float(abs_qty_diff)
                row["unit_price"] = float(-new_up)
            elif abs_qty_diff is not None and orig_up > 0 and _money(abs_qty_diff * (-orig_up)) == diff_tot:
                row["quantity"] = int(abs_qty_diff) if abs_qty_diff == int(abs_qty_diff) else float(abs_qty_diff)
                row["unit_price"] = float(-orig_up)
            else:
                row["quantity"] = 1
                row["unit_price"] = float(diff_tot)
        row["total"] = float(diff_tot)
        return row

    def _credit_row(orig_row: dict) -> dict | None:
        """ (Ed ruling ): a removed baseline line appears as a negative credit."""
        orig_tot = _cents(orig_row.get("total"))
        if orig_tot == 0:
            return None
        credit_tot = -orig_tot
        row = dict(orig_row)
        row.pop("min_qty_applied", None)
        row.pop("min_qty", None)
        row["price_override"] = True
        orig_qty = _dec(orig_row.get("quantity"))
        orig_up = _cents(orig_row.get("unit_price"))
        if orig_qty is not None and orig_qty > 0 and orig_up != 0 and _money(orig_qty * (-orig_up)) == credit_tot:
            row["quantity"] = int(orig_qty) if orig_qty == int(orig_qty) else float(orig_qty)
            row["unit_price"] = float(-orig_up)
        else:
            row["quantity"] = 1
            row["unit_price"] = float(credit_tot)
        row["total"] = float(credit_tot)
        return row

    has_parent_items = any(isinstance(row, dict) for row in original_items)
    orig_min_rows = [row for row in original_items if isinstance(row, dict) and _job_minimum.is_minimum_row(row)]
    live_rows = [row for row in (items or []) if isinstance(row, dict)]
    live_min_rows = [row for row in live_rows if _job_minimum.is_minimum_row(row)] if has_parent_items else []
    scope_live_rows = [row for row in live_rows if not (has_parent_items and _job_minimum.is_minimum_row(row))]
    live_match, matched_orig_pos, _missing_orig_pos = _match_co_scope_rows(original_items, scope_live_rows)

    # Emit new lines and signed qty/price deltas in board order, then removed baseline lines as credits.
    added: list[dict] = []
    has_scope_credit = False
    for live_i, row in enumerate(scope_live_rows):
        matched_orig = live_match.get(live_i)
        if matched_orig is None:
            added.append(row)
        else:
            delta = _delta_row(row, matched_orig)
            if delta is not None:
                added.append(delta)
                if _cents(delta.get("total")) < 0:
                    has_scope_credit = True

    for orig_pos, row in enumerate(original_items):
        if not isinstance(row, dict) or _job_minimum.is_minimum_row(row):
            continue
        if orig_pos not in matched_orig_pos:
            credit = _credit_row(row)
            if credit is not None:
                added.append(credit)
                if _cents(credit.get("total")) < 0:
                    has_scope_credit = True

    # Pass 3 ( / ): reconcile the derived Minimum job charge top-up so Original + CO = New.
    if has_parent_items and (orig_min_rows or live_min_rows):
        orig_min_tot = sum((_cents(r.get("total")) for r in orig_min_rows), Decimal("0.00"))
        live_min_tot = sum((_cents(r.get("total")) for r in live_min_rows), Decimal("0.00"))
        min_diff = live_min_tot - orig_min_tot
        emit_min = Decimal("0.00")
        if min_diff < 0:
            emit_min = min_diff
        elif min_diff > 0:
            orig_board_tot = sum((_cents(r.get("total")) for r in original_items if isinstance(r, dict)), Decimal("0.00"))
            live_board_tot = sum((_cents(r.get("total")) for r in live_rows), Decimal("0.00"))
            scope_added_tot = sum((_cents(r.get("total")) for r in added), Decimal("0.00"))
            allowed = (live_board_tot - orig_board_tot) - scope_added_tot
            if allowed > 0:
                emit_min = min(min_diff, allowed)
        if emit_min != 0:
            tmpl = dict(live_min_rows[0] if live_min_rows else orig_min_rows[0])
            tmpl.pop("min_qty_applied", None)
            tmpl.pop("min_qty", None)
            tmpl["price_override"] = True
            tmpl["quantity"] = 1
            tmpl["unit_price"] = float(emit_min)
            tmpl["total"] = float(emit_min)
            added.append(tmpl)

    try:
        original_total = None if original_total in (None, "") else float(original_total)
    except (TypeError, ValueError):
        original_total = None
    del new_total
    return original_total, added, has_scope_credit


def _change_order_delta(
    base: dict | None,
    items: list,
    new_total: object,
    *,
    prior_items: list | None = None,
    prior_total: object = None,
) -> tuple:
    """Original (or previous CO) total plus the signed delta lines over the baseline board."""
    original_total, added, _has_scope_credit = _change_order_delta_detail(
        base,
        items,
        new_total,
        prior_items=prior_items,
        prior_total=prior_total,
    )
    return original_total, added


def _saved_adjusted(adjusted: dict | None, selected_items: list | None, selected_total: object) -> dict | None:
    """Persist ``adjusted`` only when the saved quote actually selected the nudged board."""
    if not isinstance(adjusted, dict) or not adjusted.get("items"):
        return None
    try:
        adj_total = round(float(adjusted.get("total")), 2)
        sel_total = round(float(selected_total), 2)
    except (TypeError, ValueError):
        return None
    if adj_total != sel_total:
        return None
    try:
        adj_rows = [
            (str(r.get("description") or ""), round(float(r.get("total") or 0), 2))
            for r in adjusted.get("items") or [] if isinstance(r, dict)
        ]
        sel_rows = [
            (str(r.get("description") or ""), round(float(r.get("total") or 0), 2))
            for r in selected_items or [] if isinstance(r, dict)
        ]
    except (TypeError, ValueError):
        return None
    return adjusted if adj_rows == sel_rows else None


def _restore_nudge_from_adjusted(adjusted: dict | None) -> None:
    """Restore nudge session keys from a saved ``adjusted`` dict without crashing on odd values."""
    st.session_state.pop("nudge_steps", None)
    st.session_state.pop("nudge_percent", None)
    st.session_state.pop("nudge_base_items", None)
    if isinstance(adjusted, dict) and adjusted.get("items"):
        st.session_state["adjusted"] = adjusted
        if adjusted.get("nudge_steps") not in (None, ""):
            try:
                st.session_state["nudge_steps"] = int(adjusted["nudge_steps"])
            except (TypeError, ValueError):
                pass
        if adjusted.get("nudge_percent") not in (None, ""):
            try:
                pct = float(adjusted["nudge_percent"])
                if pct:
                    st.session_state["nudge_percent"] = pct
            except (TypeError, ValueError):
                pass
    else:
        st.session_state.pop("adjusted", None)


def _save_takeoff_meta(sheet_target: dict, takeoff: dict | None) -> None:
    if not isinstance(takeoff, dict) or takeoff.get("rows") is None:
        return
    sheet_target["materials_rows"] = list(takeoff.get("rows") or [])
    for src_key, dst_key in (
        ("tools", "takeoff_tools"),
        ("assumptions", "takeoff_assumptions"),
        ("formula_rows", "takeoff_formula_rows"),
        ("electric_rows", "takeoff_electric_rows"),
    ):
        if takeoff.get(src_key):
            sheet_target[dst_key] = list(takeoff.get(src_key) or [])


CO_NOTHING_CHANGED = "Nothing changed, so no new change order was saved."


def _parent_work_slug(work: object, xlsx: object) -> str:
    """Normalized non-CO work folder slug from ``work`` or a real job path <YYYY>/jobs/<key>/<work>/estimates/."""
    slug = _job_books._normalize_work_slug(str(work or ""))
    if slug and not _job_books.is_change_order_work(slug):
        return slug
    raw = str(xlsx or "").strip()
    if not raw:
        return ""
    p = Path(raw)
    if len(p.parents) >= 4 and p.parents[0].name == "estimates" and p.parents[3].name == "jobs":
        cand = _job_books._normalize_work_slug(p.parents[1].name)
        if cand and not _job_books.is_change_order_work(cand):
            return cand
    return ""


def _co_matches_parent(co_snap: dict, base: dict | None) -> bool:
    """True when ``co_snap`` belongs to the same job/parent as ``base`` (never depends on which file/revision is open)."""
    if not isinstance(co_snap, dict) or not co_snap:
        return False
    if _saved_estimates.normalize_status(co_snap.get("status") or "open") == "void":
        return False
    if not isinstance(base, dict) or not base:
        return True
    of = co_snap.get("change_order_of") if isinstance(co_snap.get("change_order_of"), dict) else {}
    co_work = _parent_work_slug(of.get("original_work"), of.get("original_xlsx"))
    base_work = _parent_work_slug(base.get("work"), base.get("xlsx"))
    if co_work and base_work:
        return co_work == base_work
    return True


def _co_missing_lines_error(
    latest_slug: str,
    missing_descriptions: list[str] | None = None,
) -> str:
    """ /: refusal sentence naming the latest CO slug and missing later-CO lines."""
    name = str(latest_slug or "").strip() or "the latest change order"
    names = [" ".join(str(d or "").split()) for d in (missing_descriptions or []) if " ".join(str(d or "").split())]
    if names:
        listed = ", ".join(names)
        return (
            f"This board is missing lines from {name} (the latest change order): {listed}. "
            "Open it and add your change there; nothing was saved."
        )
    return (
        f"This board is missing lines from {name} (the latest change order). "
        "Open it and add your change there; nothing was saved."
    )


def _loaded_board_items(loaded: dict | None) -> list[dict] | None:
    """: full board lines stored on the currently opened file (original estimate or earlier CO)."""
    if not isinstance(loaded, dict):
        return None
    loaded_xlsx = str(loaded.get("xlsx") or "").strip()
    if not loaded_xlsx:
        return None
    path = Path(loaded_xlsx)
    if not path.is_file():
        return None
    snap = _saved_estimates.read_snapshot(path)
    if isinstance(snap, dict) and snap:
        if str(snap.get("doc_kind") or "") == "change_order":
            rows, _ = _change_order_board_from_snapshot(snap)
            if rows is not None:
                return rows
        else:
            snap_sel = snap.get("selected_items")
            if isinstance(snap_sel, list) and snap_sel:
                return _customer_print_items([r for r in snap_sel if isinstance(r, dict)])
            rows, _ = _change_order_board_from_snapshot(snap)
            if rows is not None:
                return rows
    rec = _loaded_rec_from_path(loaded_xlsx)
    if rec:
        sheet, _adj = _saved_estimates.sheet_data_from_record(rec)
        if isinstance(sheet, dict) and isinstance(sheet.get("items_formula"), list):
            return _customer_print_items([r for r in sheet["items_formula"] if isinstance(r, dict)])
    return None


def _missing_later_co_lines(
    prior_items: list[dict],
    print_items: list[dict],
    loaded_now: dict | None,
) -> tuple[bool, list[str]]:
    """ /: detect lines added or increased after ``loaded_now`` that are still missing on ``print_items``.

 Returns ``(has_missing_later, descriptions)``. When ``loaded_now`` was rebuilt with every line/amount
 added by later COs and only an original/loaded line was intentionally removed, returns ``(False, )``
 so the save proceeds as a credit instead of a refusal.
 """
    board_scope = [r for r in (print_items or []) if isinstance(r, dict) and not _job_minimum.is_minimum_row(r)]
    _lm, _mpos, missing_on_board = _match_co_scope_rows(prior_items, board_scope)
    if not missing_on_board:
        return False, []
    loaded_items = _loaded_board_items(loaded_now)
    if loaded_items is None:
        missing_indices = missing_on_board
    else:
        loaded_scope = [r for r in loaded_items if isinstance(r, dict) and not _job_minimum.is_minimum_row(r)]
        _lm2, _mpos2, added_since_loaded = _match_co_scope_rows(prior_items, loaded_scope)
        later_set = set(added_since_loaded)
        missing_indices = [idx for idx in missing_on_board if idx in later_set]
    if not missing_indices:
        return False, []
    counts: dict[str, int] = {}
    order: list[str] = []
    for idx in missing_indices:
        desc = " ".join(str((prior_items[idx] or {}).get("description") or "").split())
        if not desc:
            continue
        if desc not in counts:
            counts[desc] = 0
            order.append(desc)
        counts[desc] += 1
    names = [f"{d} (x{counts[d]})" if counts[d] > 1 else d for d in order]
    return True, names


def _open_latest_change_order(xlsx: str) -> None:
    """: Open-it button callback on the refusal; loads the latest CO like Saved estimates."""
    path = str(xlsx or "").strip()
    if not path:
        return
    st.session_state["saved_estimate_pick_next"] = path
    _load_saved_estimate(path)


def _render_export_error(exp: dict) -> None:
    """Render an export error banner and, for /, an Open-it button for the latest CO."""
    st.error(desk_plain_dollars(exp["error"]))
    open_xlsx = str(exp.get("open_co_xlsx") or "").strip()
    if open_xlsx:
        slug = str(exp.get("open_co_slug") or "").strip()
        label = f"Open it ({slug})" if slug else "Open it"
        st.button(
            label,
            icon=":material/folder_open:",
            key="open_latest_co_from_error",
            on_click=_open_latest_change_order,
            args=(open_xlsx,),
        )


def _fmt_signed_money(amount: object) -> str:
    val = float(amount)
    return f"-${abs(val):,.2f}" if val < 0 else f"${val:,.2f}"


def _is_latest_co_loaded(loaded: dict | None, latest_path: Path | None) -> bool:
    """True when the open file (or stay-on-board state after saving) is the latest saved CO file."""
    if not isinstance(loaded, dict) or latest_path is None:
        return False
    loaded_xlsx = str(loaded.get("xlsx") or "").strip()
    if not loaded_xlsx:
        return False
    try:
        return Path(loaded_xlsx).resolve() == latest_path.resolve()
    except OSError:
        return Path(loaded_xlsx) == latest_path


def _norm_path_key(path: object) -> str:
    raw = str(path or "").strip()
    if not raw:
        return ""
    try:
        return str(Path(raw).resolve())
    except OSError:
        return str(Path(raw))


def _path_mtime_ns(path: Path | None) -> int | None:
    if path is None:
        return None
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return None


def _is_rebuilt_to_latest_co(loaded: dict | None, latest_path: Path | None) -> bool:
    """ /: True when the currently loaded earlier file's board was rebuilt to match
 ``latest_path`` (every later-CO line retyped by description and amount) before a removal."""
    mark = st.session_state.get("co_rebuilt_latest")
    if not isinstance(mark, dict) or not isinstance(loaded, dict) or latest_path is None:
        return False
    loaded_key = _norm_path_key(loaded.get("xlsx"))
    latest_key = _norm_path_key(latest_path)
    if not (loaded_key and latest_key):
        return False
    if mark.get("loaded_xlsx") != loaded_key or mark.get("latest_co_xlsx") != latest_key:
        return False
    saved_mtime = mark.get("latest_co_mtime_ns")
    if saved_mtime is not None:
        now_mtime = _path_mtime_ns(latest_path)
        if now_mtime is not None and now_mtime != saved_mtime:
            return False
    return True


def _note_rebuilt_latest_co(items: list | None) -> None:
    """ /: record when a reopened earlier file's board reaches the full latest CO state."""
    loaded_now = st.session_state.get("loaded_estimate")
    if not isinstance(loaded_now, dict) or not str(loaded_now.get("xlsx") or "").strip():
        return
    base = _matching_co_base()
    if not base:
        return
    job_key = str(base.get("job_key") or "").strip()
    if not job_key:
        return
    year = base.get("year")
    last_name = str(base.get("last_name") or "").strip()
    sheet = st.session_state.get("sheet_data") if isinstance(st.session_state.get("sheet_data"), dict) else {}
    live_name = st.session_state.get("customer_name") or sheet.get("customer_name") or ""
    last_co, last_co_path, _last_co_slug = _last_saved_change_order_entry(
        base=base,
        job_key=job_key,
        year=year,
        last_name=last_name,
        live_name=live_name,
    )
    if last_co is None or last_co_path is None or _is_latest_co_loaded(loaded_now, last_co_path):
        return
    prior_items, _prior_total = _change_order_board_from_snapshot(last_co)
    if prior_items is None:
        return
    print_items = _customer_print_items(items or [])
    has_missing_later, _missing_descs = _missing_later_co_lines(prior_items, print_items, loaded_now)
    if not has_missing_later:
        st.session_state["co_rebuilt_latest"] = {
            "loaded_xlsx": _norm_path_key(loaded_now.get("xlsx")),
            "latest_co_xlsx": _norm_path_key(last_co_path),
            "latest_co_mtime_ns": _path_mtime_ns(last_co_path),
        }


def _last_saved_change_order_entry(
    *,
    base: dict | None,
    job_key: str,
    year: object,
    last_name: str,
    live_name: str,
) -> tuple[dict | None, Path | None, str]:
    """ /: (snapshot, xlsx_path, co_slug) of the highest saved co-N for this job/parent."""
    import job_quote_book as _jqb
    from test_paths import is_test_label, sandbox as _test_sandbox

    key = (job_key or "").strip()
    if not key:
        return None, None, ""
    best: tuple[tuple, dict, Path, str] | None = None
    if is_test_label(key, last_name, live_name):
        dest = _test_sandbox("estimator") / "estimates"
        if not dest.is_dir():
            return None, None, ""
        for path in dest.glob("ChangeOrder_*.xlsx"):
            if not path.is_file() or path.name.startswith("~$"):
                continue
            snap = _saved_estimates.read_snapshot(path)
            if not isinstance(snap, dict) or str(snap.get("job_key") or "").strip().casefold() != key.casefold():
                continue
            co_slug = str(snap.get("work") or snap.get("co_folder") or "").strip()
            match = _job_books._CO_DIR_RE.match(co_slug)
            if not match:
                stem_match = re.search(r"_(co-\d+)(?:_v\d+)?$", path.stem, re.IGNORECASE)
                if stem_match:
                    match = _job_books._CO_DIR_RE.match(stem_match.group(1).lower())
            if not match:
                continue
            if not _co_matches_parent(snap, base):
                continue
            try:
                mtime = path.stat().st_mtime
            except OSError:
                mtime = 0.0
            slug = f"co-{int(match.group(1))}"
            rank = (int(match.group(1)), _jqb.revision_from_filename(path.name), mtime)
            if best is None or rank > best[0]:
                best = (rank, snap, path, slug)
        return (None, None, "") if best is None else (best[1], best[2], best[3])

    root = books_root(require=False)
    if root is None:
        return None, None, ""
    yyyy = str(year or _date.today().year)
    house = Path(root) / yyyy / "jobs" / key
    if not house.is_dir():
        return None, None, ""
    for child in house.iterdir():
        if not child.is_dir():
            continue
        match = _job_books._CO_DIR_RE.match(child.name)
        if not match:
            continue
        est = child / "estimates"
        if not est.is_dir():
            continue
        files = [
            item
            for item in est.glob("ChangeOrder_*.xlsx")
            if item.is_file() and not item.name.startswith("~$")
        ]
        if not files:
            continue
        latest = max(
            files,
            key=lambda item: (_jqb.revision_from_filename(item.name), item.stat().st_mtime),
        )
        snap = _saved_estimates.read_snapshot(latest)
        if not _co_matches_parent(snap, base):
            continue
        try:
            mtime = latest.stat().st_mtime
        except OSError:
            mtime = 0.0
        slug = f"co-{int(match.group(1))}"
        rank = (int(match.group(1)), _jqb.revision_from_filename(latest.name), mtime)
        if best is None or rank > best[0]:
            best = (rank, snap, latest, slug)
    return (None, None, "") if best is None else (best[1], best[2], best[3])


def _last_saved_change_order_snapshot(
    *,
    base: dict | None,
    job_key: str,
    year: object,
    last_name: str,
    live_name: str,
) -> dict | None:
    """: snapshot of the highest saved co-N for this job/parent, or None."""
    snap, _path, _slug = _last_saved_change_order_entry(
        base=base,
        job_key=job_key,
        year=year,
        last_name=last_name,
        live_name=live_name,
    )
    return snap


def _change_order_board_from_snapshot(snap: dict | None) -> tuple[list | None, float | None]:
    """: full board lines and total stored on the previous saved CO snapshot, or (None, None)."""
    if not isinstance(snap, dict) or not snap:
        return None, None
    adj = snap.get("adjusted") if isinstance(snap.get("adjusted"), dict) else None
    if adj and isinstance(adj.get("items"), list) and adj.get("items"):
        rows = _customer_print_items([row for row in adj["items"] if isinstance(row, dict)])
        tot = adj.get("total")
        if tot in (None, "") and rows:
            tot = _board_total(rows)
        try:
            return rows, (None if tot in (None, "") else float(tot))
        except (TypeError, ValueError):
            return rows, None
    sd = snap.get("sheet_data") if isinstance(snap.get("sheet_data"), dict) else None
    if sd and isinstance(sd.get("items_formula"), list) and sd.get("items_formula"):
        rows = _customer_print_items([row for row in sd["items_formula"] if isinstance(row, dict)])
        tot = _board_total(rows) if rows else sd.get("avg_formula")
        try:
            return rows, (None if tot in (None, "") else float(tot))
        except (TypeError, ValueError):
            return rows, None
    return None, None


def _change_order_matches_snapshot(snap: dict | None, added_items: list, co_total: object) -> bool:
    """: True when the would-be change order has the same lines and total as ``snap``."""
    if not isinstance(snap, dict) or not snap:
        return False
    saved_items = snap.get("selected_items")
    saved_total = snap.get("selected_total")
    if not isinstance(saved_items, list) or saved_total in (None, ""):
        return False

    def _rows(rows) -> list[tuple[str, float, float, float]]:
        out: list[tuple[str, float, float, float]] = []
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            out.append((
                " ".join(str(row.get("description") or "").split()),
                round(float(row.get("quantity") or 0), 4),
                round(float(row.get("unit_price") or 0), 2),
                round(float(row.get("total") or 0), 2),
            ))
        return out

    try:
        return (
            round(float(saved_total), 2) == round(float(co_total), 2)
            and _rows(saved_items) == _rows(added_items)
        )
    except (TypeError, ValueError):
        return False


def _save_change_order(
    *,
    work_slug: str,
    auto_pick: bool,
    selected_items,
    selected_total,
    sheet: dict,
    job_text: str,
    rate_card,
    takeoff,
    include_signature: bool,
    include_allowances: bool,
) -> None:
    """Save a change order. auto_pick chooses the next co-N; otherwise use work_slug."""
    from test_paths import is_test_label

    raw_job_name = st.session_state["job_name"] if "job_name" in st.session_state else sheet.get("job_name")
    job_name_now = " ".join(str(raw_job_name or "").split())
    _block = _custom_lines.create_block(
        selected_items,
        built_job=sheet.get("job") or "",
        scope_now=job_text or "",
        job_name=job_name_now,
        blank_started=bool(sheet.get("blank_started")),
    )
    if _block:
        st.session_state["export"] = {"error": _block}
        return
    base = _matching_co_base()
    live_name = st.session_state.get("customer_name") or sheet.get("customer_name") or ""
    live_address = st.session_state.get("customer_address") or sheet.get("customer_address") or ""
    live_email = st.session_state.get("customer_email") or ""
    if base:
        job_key = str(base.get("job_key") or "").strip()
        year = base.get("year")
        last_name = str(base.get("last_name") or "").strip()
    else:
        job_key = str(st.session_state.get("books_job_key") or "").strip()
        year = st.session_state.get("books_year")
        last_name = str(
            st.session_state.get("books_last_name") or last_name_from_customer(live_name) or ""
        ).strip()
    try:
        takeoff_now = st.session_state.get("takeoff_result") or takeoff
        print_items = _customer_print_items(selected_items)
        if auto_pick:
            # / /: each new change order (auto_pick=True) holds only
            # the signed difference since the last saved CO for this job (or since the original
            # estimate when it is the first), and its PDF reads previous total + this delta = new total.
            # An earlier file missing lines from the latest CO is refused, never silently credited.
            from money import money as _money

            last_co, last_co_path, last_co_slug = _last_saved_change_order_entry(
                base=base,
                job_key=job_key,
                year=year,
                last_name=last_name,
                live_name=live_name,
            )
            prior_items, prior_total = _change_order_board_from_snapshot(last_co)
            if prior_items is not None:
                original_total, added_items, has_scope_credit = _change_order_delta_detail(
                    base,
                    print_items,
                    selected_total,
                    prior_items=prior_items,
                    prior_total=prior_total,
                )
                co_total = _board_total(added_items) if added_items else 0.0
                loaded_now = st.session_state.get("loaded_estimate") or {}
                if (
                    has_scope_credit
                    and not _is_latest_co_loaded(loaded_now, last_co_path)
                    and not _is_rebuilt_to_latest_co(loaded_now, last_co_path)
                ):
                    has_missing_later, missing_descs = _missing_later_co_lines(
                        prior_items, print_items, loaded_now
                    )
                    if has_missing_later:
                        st.session_state["export"] = {
                            "error": _co_missing_lines_error(last_co_slug, missing_descs),
                            "open_co_xlsx": str(last_co_path) if last_co_path is not None else "",
                            "open_co_slug": str(last_co_slug or "").strip(),
                        }
                        return
                if (
                    not added_items
                    and original_total is not None
                    and _money(selected_total) is not None
                    and _money(selected_total) == _money(original_total)
                ):
                    st.session_state["export"] = {"error": CO_NOTHING_CHANGED}
                    return
            else:
                original_total, added_items = _change_order_delta(base, print_items, selected_total)
                co_total = _board_total(added_items) if added_items else 0.0
                if _change_order_matches_snapshot(last_co, added_items, co_total):
                    st.session_state["export"] = {"error": CO_NOTHING_CHANGED}
                    return
        else:
            original_total, added_items = _change_order_delta(base, print_items, selected_total)
            co_total = _board_total(added_items) if added_items else 0.0
        # invariant guard: previous total + CO total must equal the new board total
        # on the PDF. Never write a CO whose PDF does not add up.
        if added_items and original_total is not None:
            from money import money as _money

            _orig_m = _money(original_total)
            _co_m = _money(co_total)
            _new_m = _money(selected_total)
            if (
                _orig_m is not None
                and _co_m is not None
                and _new_m is not None
                and _orig_m + _co_m != _new_m
            ):
                st.session_state["export"] = {
                    "error": (
                        f"Change order totals do not add up "
                        f"({_fmt_signed_money(_orig_m)} + {_fmt_signed_money(_co_m)} != {_fmt_signed_money(_new_m)}). "
                        "Open the latest change order before saving; nothing was saved."
                    )
                }
                return
        if auto_pick:
            if is_test_label(job_key, last_name, live_name):
                work = _job_books.next_test_change_order_slug(job_key)
            else:
                root = books_root(require=True)
                yyyy = str(year or _date.today().year)
                work = _job_books.next_change_order_slug(Path(root) / yyyy / "jobs" / job_key)
        else:
            work = _job_books._normalize_work_slug(work_slug) or str(work_slug or "").strip()
        loaded = st.session_state.get("loaded_estimate") or {}
        # A new change order gets a fresh 30 days and its own deposit.
        # Re-saving the same change-order folder keeps the terms already on it.
        same_folder = str(loaded.get("work") or "") == str(work or "")
        sheet_scope = sheet.get("job") or job_name_now
        xlsx = create_spreadsheet(
            live_name,
            live_address,
            sheet_scope,
            added_items,
            co_total,
            "ESTIMATE",
            customer_phone=st.session_state.get("customer_phone") or "",
            customer_email=live_email,
            rate_card=rate_card,
            customer_notes=str(sheet.get("customer_notes") or ""),
            valid_until=str(sheet.get("valid_until") or "") if same_folder else "",
            payment_terms=str(sheet.get("payment_terms") or "") if same_folder else "",
            materials_note=sheet.get("materials_footer"),
            document_title="CHANGE ORDER",
            change_order_original=original_total,
            change_order_new=selected_total,
        )
        xlsx = _attach_takeoff_sheet(xlsx, takeoff_now, sheet_scope)
        if _LAB:
            xlsx = _lab_brand.rewrite_customer_xlsx(xlsx)
        path = save_books_xlsx(
            xlsx,
            "CHANGE_ORDER",
            job_key=job_key,
            last_name=last_name,
            year=year,
            work=work,
            customer_name=live_name,
        )
        sheet_for_snap = dict(sheet)
        sheet_for_snap["customer_name"] = live_name
        sheet_for_snap["customer_address"] = live_address
        sheet_for_snap["customer_phone"] = st.session_state.get("customer_phone") or ""
        sheet_for_snap["customer_notes"] = str(sheet.get("customer_notes") or "")
        sheet_for_snap["job_name"] = job_name_now
        if not same_folder:
            for key in ("payment_terms", "valid_until", "payment_schedule", "first_payment_percent"):
                sheet_for_snap.pop(key, None)
        _save_takeoff_meta(sheet_for_snap, takeoff_now)
        adj_for_save = _saved_adjusted(st.session_state.get("adjusted"), selected_items, selected_total)
        change_order = None
        if base:
            change_order = {
                "original_quote": str(base.get("quote_number") or ""),
                "original_xlsx": str(base.get("xlsx") or ""),
                "original_work": str(base.get("work") or ""),
            }
        _saved_estimates.save_estimate_snapshot(
            path,
            sheet_data=sheet_for_snap,
            adjusted=adj_for_save,  # g11a: only a nudge the saved board selected (g10 keeps added items/CO total)
            selected_items=added_items,
            selected_total=co_total,
            job_key=job_key,
            last_name=last_name,
            year=year,
            work=work,
            change_order=change_order,
        )
        # Shown with the save message: the page draws again after a save.
        change_to_skipped = bool(_saved_estimates.read_snapshot(path).get("change_to_line_skipped"))
        if st.session_state.get("allowance_marks_set"):
            import selections as _sel

            _sel.set_allowances(path, st.session_state.get("allowance_marks") or [])
        rec = _loaded_rec_from_path(str(path))
        if rec:
            _set_loaded_estimate(rec)
        _remember_customer(
            live_name,
            live_address,
            live_email,
            st.session_state.get("customer_phone") or "",
        )
        _write_last_estimate_on_save(
            sheet_for_snap,
            adj_for_save,
        )
        allowance_rows = None
        if include_allowances:
            if st.session_state.get("allowance_marks_set"):
                allowance_rows = list(st.session_state.get("allowance_marks") or [])
            else:
                allowance_rows = list(_saved_estimates.read_snapshot(path).get("allowances") or [])
        export = _export_with_pdf(
            path,
            path.name,
            "change order",
            signature_block=bool(include_signature),
            allowances_block=bool(include_allowances),
            allowances=allowance_rows,
        )
        export["change_order_slug"] = work
        if change_to_skipped:
            export["save_warning"] = (
                'Saved, but the "Change to" line was skipped: the row under the title was not empty.'
            )
        st.session_state["export"] = export
    except JobBooksError as exc:
        st.session_state["export"] = {"error": str(exc)}


def _rebuilt_workbook(
    snap: dict,
    sheet: dict,
    items: list,
    total,
    rate_card,
    terms: dict,
    email: str | None = None,
    *,
    prefer_sheet_party: bool = False,
) -> bytes:
    """: the customer workbook for a saved estimate. Refuses a board whose printed total is not ``total``."""
    import estimate_rewrite
    import job_quote_book

    try:
        want = round(float(total), 2)
    except (TypeError, ValueError):
        raise JobBooksError("HOLD — that estimate has no total.") from None
    if prefer_sheet_party:
        name = str(sheet.get("customer_name") or snap.get("customer_name") or "")
        address = str(sheet.get("customer_address") or snap.get("customer_address") or "")
    else:
        name = str(snap.get("customer_name") or sheet.get("customer_name") or "")
        address = str(snap.get("customer_address") or sheet.get("customer_address") or "")
    contact = customer_store.lookup(name) or {}
    quote = str(snap.get("quote_number") or "")
    data = create_spreadsheet(
        name,
        address,
        sheet.get("job") or sheet.get("job_name") or "",
        _customer_print_items(items),
        want,
        "ESTIMATE",
        customer_phone=str(sheet.get("customer_phone") or contact.get("phone") or ""),
        customer_email=str(contact.get("email") or "") if email is None else email,
        rate_card=rate_card,
        customer_notes=str(sheet.get("customer_notes") or ""),
        quote_number=quote,
        valid_until=terms.get("valid_until") or "",
        payment_terms=terms.get("payment_terms") or "",
        materials_note=sheet.get("materials_footer"),
    )
    printed = estimate_rewrite.printed_total(data)
    if printed is None or abs(printed - want) > 0.005:
        raise JobBooksError(f"The rebuilt total (${printed or 0:,.2f}) is not ${want:,.2f}. Nothing was changed.")
    if quote:
        from pricing_engine import apply_document_title

        data = apply_document_title(data, job_quote_book.estimate_title(quote))
    elif _is_test_estimate(snap, name):
        # (ET review of 84121b3): Update and Regenerate rebuild the sheet here, not through save_books_xlsx.
        data = _job_books.test_quote_number_line(data)
    return data


def _is_test_estimate(snap: dict, name: str = "") -> bool:
    from test_paths import is_test_label

    return is_test_label(snap.get("job_key"), snap.get("last_name"), name or snap.get("customer_name"))


def _regenerate_estimate(xlsx: str, rate_card, *, include_signature: bool, include_allowances: bool) -> None:
    """: build the xlsx and PDF again from the saved lines and terms. Same names, quote number and job."""
    import estimate_rewrite

    if not _xlsx_allowed(xlsx):
        st.session_state["export"] = {"error": app_users.DENIED}
        return
    path = Path(xlsx)
    try:
        reason = estimate_rewrite.blocked_reason(path)
        if reason:
            raise JobBooksError(reason)
        snap = _saved_estimates.read_snapshot(path)
        sheet = dict(snap.get("sheet_data") or {})
        items, total = estimate_rewrite.saved_lines(snap)
        block = create_estimate_block_reason(items, sheet.get("job") or "", sheet.get("job") or "")
        if block:       # (Ed Nov 27, 11:17 AM ET): Shop HOLDs warn, they do not refuse
            raise JobBooksError(block)
        terms = estimate_rewrite.terms_for(snap, path, total, items)
        old = path.read_bytes()
        data = _rebuilt_workbook(snap, sheet, items, total, rate_card, terms)
        if _LAB:
            data = _lab_brand.rewrite_customer_xlsx(data)
        data = estimate_rewrite.keep_quote_date(estimate_rewrite.copy_shop_sheets(data, old), old)
        export = estimate_rewrite.replace_files(
            path,
            data,
            lambda: estimate_rewrite.refresh_snapshot_terms(path, terms["payment_terms"], terms["valid_until"]),
            lambda: _export_with_pdf(
                path, path.name, "estimate", signature_block=include_signature, allowances_block=include_allowances,
                allowances=list(snap.get("allowances") or []) if include_allowances else None,
            ),
        )
        quote = str(snap.get("quote_number") or "")
        export["save_message"] = f"Regenerated {path.name}" + (f" ({quote})" if quote else "") + ". No new revision."
        rec = _loaded_rec_from_path(str(path))
        if rec:
            _set_loaded_estimate(rec)
        st.session_state["export"] = export
    except (JobBooksError, OSError) as exc:
        st.session_state["export"] = {"error": str(exc)}


#Create estimate failed partway (not a books rule). Ed sees it; the page never just sits there.
CREATE_FAILED = ("Create estimate did not finish: {error}. Check Jobs for this estimate before trying again; "
                 "if it is not there, nothing was filed.")


def _update_target(live_key: str, live_work: str) -> dict | None:
    """ /: the open saved estimate, while its job and work folder stay pinned.

 co_base is cleared by New estimate, and for a change order it names the original, so neither can be written over.
 Editing customer name, address, job name, or CRM link on the open estimate keeps Update aimed at this same file.
 """
    loaded = st.session_state.get("loaded_estimate") or {}
    base = st.session_state.get("co_base")
    xlsx = str(loaded.get("xlsx") or "")
    if (
        not isinstance(base, dict)
        or not base
        or not xlsx
        or str(base.get("xlsx") or "") != xlsx
        or not Path(xlsx).is_file()
    ):
        return None
    if str(loaded.get("job_key") or "") != live_key:
        return None
    if _job_books._normalize_work_slug(str(loaded.get("work") or "")) != _job_books._normalize_work_slug(live_work):
        return None
    return loaded


def _sync_customer_record(snap: dict, sheet_now: dict, cid: object) -> str:
    """: after an in-place Update, fix the customer row that carries this CRM id with the edited name/address.

 Only the fields edited on this Update (against the saved estimate) are sent, matched by id, never by name. No id
 or no matching row leaves customers.json alone and returns a plain note. A TEST estimate never writes it.
 Returns "" when there was nothing to change.
 """
    from test_paths import is_test_label

    def squash(v: object) -> str:
        return " ".join(str(v or "").split())

    old_name, new_name = squash(snap.get("customer_name")), squash(sheet_now.get("customer_name"))
    old_addr, new_addr = squash(snap.get("customer_address")), squash(sheet_now.get("customer_address"))
    edits = {}
    if new_name and new_name != old_name:
        edits["name"] = new_name
    if new_addr and new_addr != old_addr:
        edits["address"] = new_addr
    if not edits:
        return ""
    if is_test_label(old_name, new_name):
        return "TEST estimate: no customer record was changed."
    cid_s = squash(cid)
    if not cid_s:
        return "No CRM link on this estimate, so the customer record was not changed."
    try:
        out = customer_store.update_contact_by_id(cid_s, **edits)
    except customer_store.CustomerStoreError:
        return "The customer record could not be saved, so it was not changed. The estimate was saved."
    notes = {
        "updated": "Customer record updated.",
        "unchanged": "",
        "no_match": "No customer record has that CRM link, so the customer record was not changed.",
        "ambiguous": "More than one customer record has that CRM link, so the customer record was not changed.",
        "name_taken": "Another customer already has that name, so the customer record was not changed.",
    }
    return notes.get(out.get("result"), "")


def _update_estimate(
    xlsx: str, rate_card, *, sheet: dict, items: list, total, takeoff, include_signature: bool, include_allowances: bool
) -> None:
    """ /: save the screen over the open version. Same quote number, file names, job and status."""
    import estimate_rewrite

    if not app_users.may_real() and (not _xlsx_allowed(xlsx) or not app_users.may_touch(
            sheet.get("customer_name") or st.session_state.get("customer_name"))):
        st.session_state["export"] = {"error": app_users.DENIED}        #: TEST estimates only
        return
    path = Path(xlsx)
    try:
        reason = estimate_rewrite.blocked_reason(path)
        if reason:
            raise JobBooksError(reason)
        snap = _saved_estimates.read_snapshot(path)
        terms = {"payment_terms": str(sheet.get("payment_terms") or ""), "valid_until": str(sheet.get("valid_until") or "")}
        if not terms["valid_until"]:
            terms["valid_until"] = estimate_rewrite.terms_for(snap, path, total, items)["valid_until"]
        sheet_now = dict(sheet)
        sheet_now.update(
            terms,
            customer_name=st.session_state.get("customer_name") or snap.get("customer_name") or "",
            customer_address=st.session_state.get("customer_address") or snap.get("customer_address") or "",
            customer_phone=st.session_state.get("customer_phone") or "",
            customer_notes=str(sheet.get("customer_notes") or ""),
            job_name=" ".join(str(st.session_state.get("job_name") or sheet.get("job_name") or "").split()),
        )
        _save_takeoff_meta(sheet_now, takeoff)
        cid = (
            st.session_state.get("crm_customer_id")
            if "crm_customer_id" in st.session_state
            else snap.get("customer_id")
        )
        old = path.read_bytes()
        data = _rebuilt_workbook(
            snap,
            sheet_now,
            items,
            total,
            rate_card,
            terms,
            email=str(st.session_state.get("customer_email") or ""),
            prefer_sheet_party=True,
        )
        takeoff_has_meta = (
            isinstance(takeoff, dict)
            and any(takeoff.get(k) for k in ("tools", "assumptions", "formula_rows", "electric_rows"))
        )
        keep_old_shop = False
        if isinstance(takeoff, dict) and takeoff.get("rows") and not takeoff_has_meta:
            prior_rows = (snap.get("sheet_data") or {}).get("materials_rows")
            if prior_rows is None:
                prior_rows = snap.get("materials_rows")
            if prior_rows:
                te = _takeoff_engine()
                keep_old_shop = (
                    te.normalize_materials_rows(takeoff.get("rows"))
                    == te.normalize_materials_rows(prior_rows)
                )
        if keep_old_shop:
            from io import BytesIO as _BytesIO
            from openpyxl import load_workbook as _load_wb

            data = estimate_rewrite.copy_shop_sheets(data, old)
            if not any("takeoff" in s.casefold() or "shop" in s.casefold() for s in _load_wb(_BytesIO(data)).sheetnames):
                data = _attach_takeoff_sheet(data, takeoff, sheet_now.get("job") or "")
        else:
            data = _attach_takeoff_sheet(data, takeoff, sheet_now.get("job") or "")
            data = estimate_rewrite.copy_shop_sheets(data, old)
        if _LAB:
            data = _lab_brand.rewrite_customer_xlsx(data)
        data = estimate_rewrite.keep_quote_date(data, old)
        adj_for_save = _saved_adjusted(st.session_state.get("adjusted"), items, total)

        def _sidecar():
            _saved_estimates.save_estimate_snapshot(
                path,
                sheet_data=sheet_now,
                adjusted=adj_for_save,
                selected_items=items,
                selected_total=total,
                job_key=str(snap.get("job_key") or ""),
                last_name=str(snap.get("last_name") or ""),
                year=snap.get("year"),
                work=str(snap.get("work") or ""),
                status=str(snap.get("status") or "open"),
                keep_quote_number=True,
                customer_id=cid,
            )
            if st.session_state.get("allowance_marks_set"):
                import selections as _sel

                _sel.set_allowances(path, st.session_state.get("allowance_marks") or [])

        export = estimate_rewrite.replace_files(
            path,
            data,
            _sidecar,
            lambda: _export_with_pdf(
                path, path.name, "estimate", signature_block=include_signature, allowances_block=include_allowances,
                allowances=list(_saved_estimates.read_snapshot(path).get("allowances") or []) if include_allowances else None,
            ),
        )
        quote = str(_saved_estimates.read_snapshot(path).get("quote_number") or "")
        export["save_message"] = f"Updated {path.name}" + (f" ({quote})" if quote else "") + ". No new revision."
        export["updated_xlsx"] = str(path)          #: the saved line is shown next to the Update button
        _lock_printed_quote_terms(path, sheet_now)
        st.session_state["sheet_data"] = sheet_now
        rec = _loaded_rec_from_path(str(path))
        if rec:
            _set_loaded_estimate(rec)
        #fix the matching customer row too (by CRM id only). No name matching, no new row.
        _note = _sync_customer_record(snap, sheet_now, cid)
        if _note:
            export["save_message"] = f"{export['save_message']} {_note}"
        st.session_state.customer_applied = " ".join(str(sheet_now["customer_name"] or "").split())
        _write_last_estimate_on_save(sheet_now, adj_for_save)
        st.session_state["export"] = export
    except (JobBooksError, OSError) as exc:
        st.session_state["export"] = {"error": str(exc)}


def _board_matches_saved(snap: dict, items: list, total) -> bool:
    """True when the lines and total on the screen are the saved ones."""
    import estimate_rewrite

    def _rows(rows) -> list:
        return [(str(r.get("description") or ""), float(r.get("quantity") or 0), round(float(r.get("total") or 0), 2))
                for r in rows or [] if isinstance(r, dict)]

    saved, saved_total = estimate_rewrite.saved_lines(snap)
    try:
        return _rows(saved) == _rows(items) and round(float(saved_total), 2) == round(float(total), 2)
    except (TypeError, ValueError):
        return False


def _saved_folder_caption(path) -> str:
    """ (b): "<job folder> / <work folder>" for a saved estimate (the estimates folder's parents)."""
    here = Path(path).parent
    if here.name.lower() in {"estimates", "invoices"}:
        here = here.parent
    return f"{here.parent.name} / {here.name}" if here.parent.name else here.name


def _estimate_has_siblings(path) -> bool:
    """: another estimate workbook already sits in this estimate's folder (Create estimate filed a revision
 under the job that was open, not a new job)."""
    try:
        here = Path(path)
        return any(p != here and p.suffix.lower() == ".xlsx" for p in here.parent.iterdir())
    except OSError:
        return False


def _remember_saved_quote_terms(sheet: dict | None) -> None:
    """Remember the terms already on this estimate.

 Valid until stays the saved quote date + 30 days. A custom payment sentence stays. A sentence the payment pick
 wrote (the 1/3 deposit and its dollar figure) is recomputed from the current total on the screen, the save and
 the workbook.
 """
    data = sheet if isinstance(sheet, dict) else {}
    st.session_state["saved_payment_terms"] = str(data.get("payment_terms") or "").strip()
    st.session_state["saved_valid_until"] = str(data.get("valid_until") or "").strip()
    st.session_state["saved_payment_schedule"] = str(data.get("payment_schedule") or "").strip()
    st.session_state["saved_first_payment_percent"] = str(data.get("first_payment_percent") or "").strip()


def _lock_printed_quote_terms(path, sheet: dict) -> None:
    """Copy the printed lines onto the open sheet when the sheet left them blank (a formula sentence is refreshed
 from the total later, )."""
    printed = _estimate_terms.read_printed_terms(path)
    if printed.get("valid_until") and not str(sheet.get("valid_until") or "").strip():
        sheet["valid_until"] = printed["valid_until"]
    if printed.get("payment_terms") and not str(sheet.get("payment_terms") or "").strip():
        sheet["payment_terms"] = printed["payment_terms"]
    _remember_saved_quote_terms(sheet)


def _estimate_term_inputs(total: object, rate_card, sheet: dict, line_items: object = None) -> dict:
    """Payment pick, first-payment warning, and the finish-materials box.

 Valid until is shown and is not an edit box. A warning does not block save.
 A custom sentence already saved on this estimate stays until the payment pick changes. A sentence the payment
 pick wrote is recomputed from ``total``: loading Q-26-009 ($N) and adding typed
 lines ($N) shows "1/3 deposit ($N)...", not the saved $N.
 """
    ids = [row[0] for row in _estimate_terms.SCHEDULES]
    labels = dict(_estimate_terms.SCHEDULES)
    if "payment_schedule" not in st.session_state:
        picked = str((sheet or {}).get("payment_schedule") or _estimate_terms.DEFAULT_SCHEDULE)
        st.session_state["payment_schedule"] = picked if picked in ids else _estimate_terms.DEFAULT_SCHEDULE
    if st.session_state.get("payment_schedule") not in ids:
        st.session_state["payment_schedule"] = _estimate_terms.DEFAULT_SCHEDULE
    if "first_payment_percent" not in st.session_state:
        st.session_state["first_payment_percent"] = str((sheet or {}).get("first_payment_percent") or "")
    if "materials_footer" not in st.session_state:
        saved = str((sheet or {}).get("materials_footer") or "").strip()
        st.session_state["materials_footer"] = saved or _shop_materials_footer(rate_card)
    schedule = st.selectbox(
        "Payment schedule",
        ids,
        format_func=lambda item: labels.get(item, item),
        key="payment_schedule",
    )
    first_pct = st.text_input(
        "First payment %",
        key="first_payment_percent",
        placeholder="Blank uses the schedule",
    )
    footer = st.text_area(
        "Finish materials",
        key="materials_footer",
        height=120,
    )
    state = _estimate_terms.screen_state(total, schedule, first_pct, line_items)
    saved_terms = str(st.session_state.get("saved_payment_terms") or "").strip()
    saved_schedule = str(st.session_state.get("saved_payment_schedule") or "").strip()
    saved_percent = str(st.session_state.get("saved_first_payment_percent") or "").strip()
    current_percent = str(first_pct or "").strip()
    if saved_schedule:
        schedule_ok = schedule == saved_schedule
    else:
        schedule_ok = schedule == _estimate_terms.DEFAULT_SCHEDULE
    if (saved_terms and schedule_ok and current_percent == saved_percent
            and not _estimate_terms.is_formula_terms(saved_terms)):
        terms = saved_terms
    else:
        terms = state["terms"]
    if state["warning"]:
        st.warning(state["warning"])
    st.caption(terms)
    st.caption("Blank percent uses the schedule. The warning still lets you save.")
    st.caption("Finish materials starts from the rate card. An edit prints on this estimate only.")
    shown_until = str(st.session_state.get("saved_valid_until") or "").strip()
    if not shown_until:
        shown_until = str((sheet or {}).get("valid_until") or "").strip()
    if not shown_until:
        shown_until = _estimate_terms.valid_until_text()
    st.caption(
        "Valid until "
        + shown_until
        + " (30 days from the quote date, not edited per estimate)."
    )
    return {
        "schedule": state["schedule"],
        "first_payment_percent": current_percent,
        "payment_terms": terms,
        "valid_until": str(st.session_state.get("saved_valid_until") or (sheet or {}).get("valid_until") or "").strip(),
        "materials_footer": str(footer or ""),
        "warning": state["warning"],
    }


def _work_folder_state(job_key: str, year: object) -> dict:
    """Default slug + existing inner folders for the always-visible Work folder box."""
    job_text = st.session_state.get("job") or (st.session_state.get("sheet_data") or {}).get("job") or ""
    job_name = " ".join(str(st.session_state.get("job_name") or "").split())
    default_slug = default_work_slug(job_text, _date.today(), job_name)
    house_dir = None
    key = (job_key or "").strip()
    if key and not overhead_bucket(key):
        try:
            base = books_root(require=False)
            if base is not None:
                yyyy = year_from_job_key(key, year=year)
                house_dir = base / yyyy / "jobs" / key
        except JobBooksError:
            house_dir = None
    inners = list_inner_folders(house_dir) if house_dir is not None else []
    preferred = prefer_existing_inner(inners, default_slug, house_dir)
    return {
        "default_slug": default_slug,
        "inners": inners,
        "preferred": preferred,
    }


#Update this estimate overwrites the open estimate's file. When the board was built from a scope that
# is not the one saved in that file, the first press asks first (as Void does) and writes nothing.
UPDATE_CONFIRM_KEY = "update_scope_confirm_xlsx"
UPDATE_SCOPE_WARNING = (
    "The scope this board was built from is not the scope saved in this estimate. Update this estimate would "
    "overwrite the saved estimate (same quote number) with this board. Save as new revision keeps both."
)


def _saved_scope(xlsx: str) -> str:
    """The scope saved in an estimate's file (its snapshot), or "" when it cannot be read."""
    snap = _saved_estimates.read_snapshot(Path(xlsx))
    sheet = snap.get("sheet_data") if isinstance(snap.get("sheet_data"), dict) else {}
    return str(sheet.get("job") or snap.get("job") or "")


def _xlsx_allowed(xlsx: object) -> bool:
    """: a TEST-only sign-in (testdocs) opens and changes TEST estimates only. TEST by test_paths.job_is_test on
 the job and work folders, the file name and the saved customer name. Everyone else: yes."""
    if app_users.may_real():
        return True
    path = Path(str(xlsx or ""))
    parts: list = list(path.parts[-3:])
    try:
        snap = _saved_estimates.read_snapshot(path) if path.is_file() else {}
        sheet = snap.get("sheet_data") if isinstance(snap, dict) else {}
        parts += [(snap or {}).get("customer_name"), (sheet or {}).get("customer_name"), (snap or {}).get("job_key")]
    except Exception:
        pass
    return app_users.may_touch_job(*[p for p in parts if p])


_CL_FIELD_KEYS = ("cl_desc", "cl_qty", "cl_unit", "cl_unit_price", "cl_total")


def _clear_custom_line_dialog_state() -> None:
    """: close the custom-line dialog and discard any mid-entry field values."""
    state = st.session_state
    for key in ("cl_dialog", "cl_problem", "cl_gen", "cl_refused", "custom_line_open"):
        state.pop(key, None)
    for key in list(state.keys()):
        if key in _CL_FIELD_KEYS or any(str(key).startswith(f"{f}_r") for f in _CL_FIELD_KEYS):
            state.pop(key, None)


def _on_saved_estimate_pick_change() -> None:
    """: choosing another saved estimate closes an open custom-line dialog and discards typed text."""
    if st.session_state.get("cl_dialog") and str(st.session_state.get("saved_estimate_pick") or "").strip():
        _clear_custom_line_dialog_state()


def _load_saved_estimate(xlsx: str) -> None:
    if not _xlsx_allowed(xlsx):
        st.session_state["export"] = {"error": app_users.DENIED}
        return
    rec = _loaded_rec_from_path(xlsx)
    if rec is None:
        st.session_state["export"] = {"error": "That estimate file is gone."}
        return
    _saved_estimates.touch_opened(rec["xlsx"])
    rec = _loaded_rec_from_path(xlsx) or rec
    sheet, adjusted = _saved_estimates.sheet_data_from_record(rec)
    sheet = _strip_defunct_index_chrome(sheet)
    st.session_state["sheet_data"] = sheet
    _restore_nudge_from_adjusted(adjusted)
    if sheet.get("items_formula") and (st.session_state.get("nudge_steps") or st.session_state.get("nudge_percent")):
        # g11b cl-3: a qty edit after reload re-applies the saved nudge to the loaded board.
        st.session_state["nudge_base_items"] = [dict(x) for x in sheet["items_formula"] if isinstance(x, dict)]
    loaded_items = list(sheet.get("items_formula") or [])
    st.session_state.pop(_JOB_MIN_AUTO_OFF, None)
    if _is_zero_estimate(sheet):
        st.session_state.pop("job_minimum_on", None)
    elif any(_job_minimum.is_minimum_row(r) for r in loaded_items):
        st.session_state["job_minimum_on"] = True
    elif _job_minimum.is_bid_job(loaded_items) and _job_minimum.labor_total(loaded_items) < _job_minimum.DEFAULT_USD:
        st.session_state["job_minimum_on"] = False
    else:
        st.session_state["job_minimum_on"] = True
    st.session_state.job = sheet.get("job") or ""
    st.session_state["job_name"] = str(sheet.get("job_name") or "")
    st.session_state.customer_notes = str(sheet.get("customer_notes") or "")
    st.session_state[NOTES_KEPT] = st.session_state.customer_notes   #: the opened estimate's notes
    saved_schedule = str(sheet.get("payment_schedule") or "").strip()
    if saved_schedule in {row[0] for row in _estimate_terms.SCHEDULES}:
        st.session_state["payment_schedule"] = saved_schedule
    else:
        st.session_state.pop("payment_schedule", None)
    if str(sheet.get("first_payment_percent") or "").strip():
        st.session_state["first_payment_percent"] = str(sheet.get("first_payment_percent") or "")
    else:
        st.session_state.pop("first_payment_percent", None)
    sheet = _saved_estimates.fill_blank_terms(sheet, rec.get("xlsx") or "")
    st.session_state["sheet_data"] = sheet
    _remember_saved_quote_terms(sheet)
    saved_footer = str(sheet.get("materials_footer") or "").strip()
    if saved_footer:
        st.session_state["materials_footer"] = saved_footer
    else:
        st.session_state.pop("materials_footer", None)
    _restore_materials_markup_field(sheet)
    name = " ".join(str(sheet.get("customer_name") or rec.get("customer_name") or "").split())
    addr = sheet.get("customer_address") or rec.get("customer_address") or ""
    if name:
        st.session_state.customer_name = name
        st.session_state.customer_applied = name
        contact = customer_store.lookup(name) or {}
        st.session_state.customer_email = contact.get("email") or ""
        st.session_state.customer_phone = (
            sheet.get("customer_phone")
            or rec.get("customer_phone")
            or contact.get("phone")
            or ""
        )
    elif sheet.get("customer_phone") or rec.get("customer_phone"):
        st.session_state.customer_phone = sheet.get("customer_phone") or rec.get("customer_phone") or ""
    else:
        st.session_state.customer_phone = ""
    st.session_state.customer_address = addr
    st.session_state.books_job_key = rec["job_key"]
    if rec.get("last_name"):
        st.session_state.books_last_name = rec["last_name"]
    try:
        st.session_state.books_year = int(rec["year"])
    except (TypeError, ValueError):
        pass
    st.session_state.books_work = rec.get("work") or ""
    _fresh_work_picker()                # L1 / L3: the box shows this estimate's own folder, never the last pick
    _work_pick_is_for(rec["job_key"])   
    _set_loaded_estimate(rec)
    st.session_state["crm_customer_id"] = str(
        (st.session_state.get("loaded_estimate") or {}).get("customer_id") or ""
    ).strip()
    for key in (
        "takeoff_for_job",
        "takeoff_result",
        "takeoff_xlsx_bytes",
        "export",
        "void_confirm_xlsx",
        "void_estimate_error",
        UPDATE_CONFIRM_KEY,
        "allowance_marks",
        "allowance_marks_set",
        "co_rebuilt_latest",
    ):
        st.session_state.pop(key, None)
    _clear_custom_line_dialog_state()
    st.session_state["_last_estimate_restored"] = True   #: never let last_estimate.json stomp an opened estimate
    keep_estimator_form(st.session_state)


def follow_up_date_text(value: object) -> str:
    """The picker's value as the file stores it: YYYY-MM-DD, or '' when the date was cleared."""
    return value.isoformat() if hasattr(value, "isoformat") else ""


def seed_follow_up_picker(state, key: str, fu) -> None:
    """Put the file's follow-up date (None when blank) in the Jobs-list picker before it draws.

 Streamlit drops a widget's value when the page is left, but the
 ``<key>_file`` marker stayed, so on coming back the picker was not re-seeded and st.date_input fell back to its
 default of today (a blank follow-up showed 2026-11-29, one pick-callback away from being saved). Seed whenever the
 widget value is missing or the file's date moved; navigation never writes anything.
 """
    have = fu.isoformat() if fu else ""
    if key not in state or state.get(f"{key}_file") != have:
        state[key] = fu
        state[f"{key}_file"] = have


def _on_follow_up_date(xlsx: str, key: str) -> None:
    """: the follow-up date changed in the picker. Save it now; no Enter needed."""
    want = follow_up_date_text(st.session_state.get(key))
    try:
        _saved_estimates.set_follow_up_on(Path(xlsx), want)
    except JobBooksError as exc:
        st.session_state[f"{key}_error"] = str(exc)
    else:
        st.session_state[f"{key}_file"] = want


NOTES_KEPT = "customer_notes_kept"


def notes_seed(state, board_notes: object) -> str | None:
    """: what to put in the Notes box before it is drawn, or None to leave the box as it is.

 The box used to be filled again from the board whenever it was empty, so cleared notes came back and the box could
 be rewritten while Ed was in it. It is filled only when the box has no value of its own (first draw, or after
 another page dropped it), from the last text the box held, else from the board."""
    if "customer_notes" in state:
        return None
    kept = state.get(NOTES_KEPT)
    return str(kept if kept is not None else (board_notes or ""))


def _on_notes_change() -> None:
    """The Notes box changed (it was left, or Ctrl+Enter): keep that text once."""
    st.session_state[NOTES_KEPT] = str(st.session_state.get("customer_notes") or "")


def _notes_box(d: dict) -> str:
    seed = notes_seed(st.session_state, d.get("customer_notes"))
    if seed is not None:
        st.session_state["customer_notes"] = seed
    text = st.text_area(
        "Notes (prints on PDF)",
        key="customer_notes",
        height=100,
        placeholder="Notes for the customer. They print on the PDF.",
        on_change=_on_notes_change,
    )
    st.session_state[NOTES_KEPT] = str(text or "")
    return text or ""


PICK_FIRST = "Pick an estimate first."


def _open_picked_estimate() -> None:
    """Open this estimate (button callback): load the picked file, or say why not. One redraw follows."""
    st.session_state[form_lock.OPEN_ESTIMATE_COUNT] = int(st.session_state.get(form_lock.OPEN_ESTIMATE_COUNT) or 0) + 1
    raw = str(st.session_state.get("saved_estimate_pick") or "")
    picked, notice = _resolve_saved_pick(raw)          #: a label from the list the page still showed
    if not raw:
        st.session_state["saved_pick_notice"] = PICK_FIRST
    elif picked:
        if picked != raw:
            st.session_state["saved_estimate_pick"] = picked
        _load_saved_estimate(picked)
    else:  #: deleted after the list was drawn
        st.session_state["saved_estimate_pick"] = None      #: a pop is not sent to the browser (as )
        st.session_state["saved_pick_notice"] = notice or SAVED_FILE_GONE


def _confirm_void_estimate(xlsx: str) -> None:
    """: confirm-void button callback. Runs before widgets so _new_estimate can clear form keys cleanly."""
    import estimate_void

    if not _xlsx_allowed(xlsx):
        st.session_state.pop("void_confirm_xlsx", None)
        st.session_state["void_estimate_error"] = app_users.DENIED
        return
    try:
        res = estimate_void.void_estimate(xlsx)
    except (JobBooksError, OSError) as exc:
        st.session_state.pop("void_confirm_xlsx", None)
        st.session_state["void_estimate_error"] = str(exc)
        return
    q_void = str(res.get("quote_number") or "")
    void_name = Path(xlsx).name
    # /: dropping the pick is not enough; the browser's box kept showing (and sending) the voided
    # estimate's label ("... · Open"). Set it to nothing so this run tells the browser to clear the box.
    st.session_state["saved_estimate_pick"] = None
    st.session_state.pop("saved_estimate_pick_next", None)
    st.session_state["void_estimate_notice"] = (
        f"Voided {void_name}"
        + (f" ({q_void})" if q_void else "")
        + ". Files moved to void folder."
    )
    _new_estimate()                     #: last, since it may end this callback with a page run


def _open_job_on_estimator(xlsx: str) -> None:
    """Load a saved quote and show Estimator. Runs before the page menu is drawn."""
    _load_saved_estimate(xlsx)
    st.session_state["sidebar_page"] = "Estimator"


def _jump_pipeline_to_month(target_iso: str) -> None:
    """Pipeline Calendar button. Runs before the script, so widget keys can be written."""
    target = _date.fromisoformat(target_iso)
    for k, v in pipeline_jump_state(target, phone=ON_IPHONE).items():
        st.session_state[k] = v
    st.session_state["jobs_year_jump"] = target.year
    if not ON_IPHONE:
        st.toast(f"{target.strftime('%b')} {target.day} is selected on the Month tab.")


def _jobs_open_day_in_list() -> None:
    """Phone Month panel. Opens the List tab. Does not change the selected day."""
    st.session_state["jobs_tabs"] = "List"


def _jobs_open_job_in_list() -> None:
    """Stay on Jobs. Opens the List tab. Does not change the selected day."""
    st.session_state["jobs_tabs"] = "List"
    if not ON_IPHONE:
        st.toast("List is filtered to this day.")


def _invoice_choice_label(name: str, work: str, address: str) -> str:
    street = address.split(",")[0].strip()
    return " · ".join(bit for bit in (name or "Job", work, street) if bit)


def _invoice_lines(items: object) -> list[dict]:
    lines: list[dict] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        lines.append(
            {
                "description": str(item.get("description") or item.get("item") or "").strip(),
                "quantity": item.get("quantity") if item.get("quantity") not in (None, "") else item.get("qty") or "",
                "total": item.get("total") if item.get("total") not in (None, "") else item.get("line_total") or "",
            }
        )
    return lines


def _invoice_prefill_from_loaded(loaded: dict) -> dict:
    """Customer, address, lines, amount, and the estimate's job folder."""
    loaded = loaded or {}
    xlsx = str(loaded.get("xlsx") or "")
    rec: dict = {}
    if xlsx and Path(xlsx).is_file():
        try:
            rec = _saved_estimates.hydrate_record(
                _saved_estimates.record_from_xlsx(Path(xlsx))
            )
        except Exception:
            rec = {}
    name = str(
        rec.get("customer_name")
        or loaded.get("customer_name")
        or loaded.get("loaded_customer_name")
        or st.session_state.get("customer_name")
        or ""
    ).strip()
    address = str(
        rec.get("customer_address")
        or loaded.get("address")
        or loaded.get("customer_address")
        or loaded.get("loaded_customer_address")
        or st.session_state.get("customer_address")
        or ""
    ).strip()
    job = str(
        rec.get("job")
        or (st.session_state.get("sheet_data") or {}).get("job")
        or loaded.get("job")
        or ""
    ).strip()
    work = str(rec.get("work") or loaded.get("work") or "").strip()
    job_key = str(rec.get("job_key") or loaded.get("job_key") or "").strip()
    amount = rec.get("total")
    if amount in (None, ""):
        amount = loaded.get("total") or loaded.get("amount") or 0
    year = rec.get("year") or loaded.get("year") or _date.today().year
    last_name = str(rec.get("last_name") or loaded.get("last_name") or "").strip()
    notes = str(
        (st.session_state.get("sheet_data") or {}).get("customer_notes")
        or loaded.get("customer_notes")
        or ""
    )
    lines = _invoice_lines(rec.get("items"))
    return {
        "name": name,
        "address": address,
        "job": job,
        "amount": amount,
        "job_key": job_key,
        "work": work,
        "last_name": last_name,
        "year": year,
        "xlsx": xlsx,
        "lines": lines,
        "customer_notes": notes,
        "label": _invoice_choice_label(name, work, address),
    }


def _seed_invoice_form(prefill: dict) -> None:
    """Fill the new-invoice widgets from a job. Runs before those widgets exist."""
    prefill = prefill or {}
    st.session_state["inv_new_mode"] = "From job / estimate board"
    st.session_state["inv_new_name"] = str(prefill.get("name") or "")
    st.session_state["inv_new_addr"] = str(prefill.get("address") or "")
    st.session_state["inv_new_job"] = str(prefill.get("job") or "")
    st.session_state["inv_new_key"] = str(prefill.get("job_key") or "")
    st.session_state["inv_new_work"] = str(prefill.get("work") or "")
    try:
        st.session_state["inv_new_amt"] = float(prefill.get("amount") or 0)
    except (TypeError, ValueError):
        st.session_state["inv_new_amt"] = 0.0
    try:
        st.session_state["inv_new_year"] = int(prefill.get("year") or _date.today().year)
    except (TypeError, ValueError):
        st.session_state["inv_new_year"] = _date.today().year
    st.session_state["inv_picked_xlsx"] = str(prefill.get("xlsx") or "")
    st.session_state["inv_picked_lines"] = list(prefill.get("lines") or [])
    st.session_state["inv_picked_work"] = str(prefill.get("work") or "")
    st.session_state["inv_picked_key"] = str(prefill.get("job_key") or "")
    st.session_state["inv_picked_last"] = str(prefill.get("last_name") or "")
    st.session_state["inv_picked_notes"] = str(prefill.get("customer_notes") or "")
    st.session_state["inv_new_customer_notes"] = str(prefill.get("customer_notes") or "")
    label = str(prefill.get("label") or "")
    if label:
        st.session_state["inv_job_pick"] = label
    _invoice_type_prefill()


def _invoice_type_prefill() -> None:
    """: the Amount box for the picked estimate and the Type now chosen. final: the balance after its deposit
 and progress invoices (never below $N); deposit: the estimate's saved first payment; other types and an
 estimate with none of that: the estimate total, as before. Ed can still change the Amount."""
    xlsx = str(st.session_state.get("inv_picked_xlsx") or "")
    if not xlsx or not Path(xlsx).is_file():
        return
    kind = str(st.session_state.get("inv_new_type") or "final")
    amount = _saved_estimates.invoice_prefill_amount(Path(xlsx), kind)
    if amount is not None:
        st.session_state["inv_new_amt"] = float(amount)


def _on_invoice_source_change() -> None:
    """New invoice Source was switched.

 A standalone service call defaults to Type "service". The Type box keeps its value
 across reruns, so without this it stayed on the From-job default "final", and a paid
 final invoice with no estimate never closes its job. Back on From job, that service
 default returns to "final". A Type picked after the switch is kept.
 """
    mode = str(st.session_state.get("inv_new_mode") or "")
    if "Standalone" in mode:
        st.session_state["inv_new_type"] = "service"
    elif st.session_state.get("inv_new_type") == "service":
        st.session_state["inv_new_type"] = "final"


def _on_invoice_job_pick() -> None:
    """Job picker. Fills customer, address, lines, and amount. Does not save."""
    label = str(st.session_state.get("inv_job_pick") or "")
    choice = (st.session_state.get("_inv_job_by_label") or {}).get(label) or {}
    st.session_state["inv_new_name"] = str(choice.get("name") or "")
    st.session_state["inv_new_addr"] = str(choice.get("address") or "")
    st.session_state["inv_new_job"] = str(choice.get("job") or "")
    st.session_state["inv_new_key"] = str(choice.get("job_key") or "")
    st.session_state["inv_new_work"] = str(choice.get("work") or "")
    try:
        st.session_state["inv_new_amt"] = float(choice.get("amount") or 0)
    except (TypeError, ValueError):
        st.session_state["inv_new_amt"] = 0.0
    try:
        st.session_state["inv_new_year"] = int(choice.get("year") or _date.today().year)
    except (TypeError, ValueError):
        st.session_state["inv_new_year"] = _date.today().year
    st.session_state["inv_picked_xlsx"] = str(choice.get("xlsx") or "")
    st.session_state["inv_picked_lines"] = list(choice.get("lines") or [])
    st.session_state["inv_picked_work"] = str(choice.get("work") or "")
    st.session_state["inv_picked_key"] = str(choice.get("job_key") or "")
    st.session_state["inv_picked_last"] = str(choice.get("last_name") or "")
    st.session_state["inv_picked_notes"] = str(choice.get("customer_notes") or "")
    st.session_state.pop("inv_need_estimate", None)
    _invoice_type_prefill()                 #: final bills the balance; deposit the saved first payment


def _invoice_need_estimate(
    xlsx: str,
    *,
    name: str,
    address: str,
    job_txt: str,
    filed_key: str,
    filed_work: str,
    year: object,
    last_name: str,
    message: str,
) -> dict:
    """What Build estimate first needs. Reads the stub. Does not write a file."""
    started = _saved_estimates.estimate_start_from_path(Path(xlsx)) if xlsx else {}
    return {
        "message": message,
        "xlsx": xlsx,
        "customer_name": started.get("customer_name") or str(name or "").strip(),
        "customer_address": started.get("customer_address") or str(address or "").strip(),
        "customer_phone": started.get("customer_phone") or "",
        "job": started.get("job") or str(job_txt or "").strip(),
        "note": started.get("note") or "",
        "job_key": started.get("job_key") or filed_key,
        "work": started.get("work") or filed_work,
        "year": started.get("year") or year,
        "last_name": started.get("last_name") or last_name,
    }


def _pending_estimate_job() -> dict:
    """Lead opened from Invoices, while the form still shows that customer."""
    pending = st.session_state.get("build_estimate_for")
    if not isinstance(pending, dict):
        return {}
    if not str(pending.get("job_key") or "").strip():
        return {}
    want_name = " ".join(str(pending.get("customer_name") or "").split()).casefold()
    want_addr = " ".join(str(pending.get("customer_address") or "").split()).casefold()
    have_name = " ".join(str(st.session_state.get("customer_name") or "").split()).casefold()
    have_addr = " ".join(str(st.session_state.get("customer_address") or "").split()).casefold()
    if have_name != want_name or have_addr != want_addr:
        return {}
    return pending


def _begin_estimate_for_job(need: dict) -> None:
    """Open Estimator for this job. Does not write an estimate file."""
    info = dict(need or {})
    path_text = str(info.get("xlsx") or "").strip()
    if path_text:
        filled = _saved_estimates.estimate_start_from_path(Path(path_text))
        for key, value in filled.items():
            if value not in (None, "") and not info.get(key):
                info[key] = value
    name = " ".join(str(info.get("customer_name") or "").split())
    address = str(info.get("customer_address") or "").strip()
    phone = " ".join(str(info.get("customer_phone") or "").split())
    scope = " ".join(str(info.get("job") or info.get("note") or "").split())
    st.session_state["customer_name"] = name
    st.session_state["customer_applied"] = name
    st.session_state["customer_address"] = address
    st.session_state["customer_phone"] = phone
    st.session_state["job"] = scope
    st.session_state["books_job_key"] = str(info.get("job_key") or "").strip()
    st.session_state["books_last_name"] = str(info.get("last_name") or "").strip()
    st.session_state["books_work"] = str(info.get("work") or "").strip()
    _fresh_work_picker()                # L2: the box shows this job's folder, never the last pick
    _work_pick_is_for(st.session_state["books_job_key"])   
    try:
        st.session_state["books_year"] = int(info.get("year") or _date.today().year)
    except (TypeError, ValueError):
        st.session_state["books_year"] = _date.today().year
    st.session_state["build_estimate_for"] = {
        "customer_name": name,
        "customer_address": address,
        "job_key": st.session_state["books_job_key"],
        "work": st.session_state["books_work"],
        "year": st.session_state["books_year"],
        "last_name": st.session_state["books_last_name"],
    }
    for key in (
        "loaded_estimate",
        "co_base",
        "crm_customer_id",
        "estimate_status",
        "_status_xlsx",
        "sheet_data",
        "adjusted",
        "export",
        "nudge_steps",
        "nudge_percent",
        "nudge_base_items",
        "takeoff_for_job",
        "takeoff_result",
        "takeoff_xlsx_bytes",
        "inv_need_estimate",
        "co_rebuilt_latest",
    ):
        st.session_state.pop(key, None)
    _clear_custom_line_dialog_state()
    st.session_state["_last_estimate_restored"] = True   #: never let last_estimate.json stomp a started lead
    keep_estimator_form(st.session_state)
    st.session_state["sidebar_page"] = "Estimator"


def _render_build_estimate_first(*, from_job: bool) -> None:
    """Refuse banner. Build estimate first opens the real estimate for this job."""
    if not from_job:
        st.session_state.pop("inv_need_estimate", None)
        return
    need = st.session_state.get("inv_need_estimate")
    if not isinstance(need, dict) or not str(need.get("message") or "").strip():
        return
    st.error(str(need.get("message") or ""))
    if st.button(
        "Build estimate first",
        type="primary",
        key="inv_build_estimate_first",
        width="stretch",
    ):
        _begin_estimate_for_job(need)
        st.rerun()


def _invoice_job_choices() -> list[dict]:
    """Saved jobs for the invoice picker. Does not create folders."""
    try:
        rows = _saved_estimates.list_jobs(include_test=True)  #: TEST estimates in the Money job picker
    except Exception:
        rows = []
    choices: list[dict] = []
    seen: set[str] = set()
    for rec in rows:
        if not isinstance(rec, dict):
            continue
        name = str(rec.get("customer_name") or "").strip()
        work = str(rec.get("work") or "").strip()
        address = str(rec.get("customer_address") or "").strip()
        label = _invoice_choice_label(name, work, address)
        if not label:
            continue
        base = label
        n = 2
        while label in seen:
            label = f"{base} · {n}"
            n += 1
        seen.add(label)
        xlsx = rec.get("xlsx")
        choices.append(
            {
                "label": label,
                "name": name,
                "address": address,
                "job": str(rec.get("job") or "").strip(),
                "amount": rec.get("total") or 0,
                "job_key": str(rec.get("job_key") or "").strip(),
                "work": work,
                "year": rec.get("year") or _date.today().year,
                "last_name": str(rec.get("last_name") or "").strip(),
                "xlsx": str(xlsx or ""),
                "lines": _invoice_lines(rec.get("items")),
                "customer_notes": "",
            }
        )
    import lab_training

    return lab_training.visible_screen_rows(choices)


def _open_invoices_for_quote(prefill: dict) -> None:
    """Jump to Invoices with this quote filled in. Runs before the page menu is drawn."""
    st.session_state["sidebar_page"] = "Invoices"
    st.session_state["inv_new_prefill"] = prefill


def make_invoice_for_job(job: dict) -> None:
    _open_invoices_for_quote(_invoice_prefill_from_loaded(job or {}))


def _open_path(path: str) -> None:
    file_path = Path(path)
    if file_path.is_file():
        st.session_state["export"] = {
            "data": file_path.read_bytes(),
            "name": file_path.name,
            "path": str(file_path),
            "kind": "invoice" if "invoice" in file_path.name.casefold() else "estimate",
        }
    if ON_IPHONE:
        return
    try:
        subprocess.Popen(["xdg-open", str(file_path)])
    except OSError:
        pass


def _open_folder(path: str) -> None:
    """Open the folder that holds a PDF. Does not send mail."""
    folder = Path(path)
    if folder.is_file():
        folder = folder.parent
    if not folder.is_dir() or ON_IPHONE:
        return
    try:
        subprocess.Popen(["xdg-open", str(folder)])
    except OSError:
        pass


def _sandbox_open_on_desk() -> bool:
    """Open folder on this computer's desk screen. Never on a phone."""
    return (not ON_IPHONE) and _pdf_folder_on_this_computer()


def _show_sandbox_save(xlsx, pdf=None, *, button_key: str) -> bool:
    """TEST sandbox success line. The line stays up if Open folder fails."""
    import sandbox_save_ui

    return sandbox_save_ui.render_save(
        xlsx,
        pdf,
        button_key=button_key,
        open_folder=_open_folder,
        desk=_sandbox_open_on_desk(),
    )


def _render_save_confirmation(exp: dict, d: dict, *, button_key: str) -> bool:
    """: draw the save confirmation line (exact existing wording) next to the save button."""
    if exp.get("save_warning"):
        st.warning(exp["save_warning"])
    sandbox_shown = _show_sandbox_save(
        exp.get("path"),
        exp.get("pdf_path"),
        button_key=button_key,
    )
    if not sandbox_shown:
        inv_n = exp.get("invoice_number")
        co_slug = exp.get("change_order_slug")
        who = st.session_state.get("customer_name") or d.get("customer_name") or ""
        test_save = _is_test_name(str(who))
        if test_save and not co_slug and not inv_n:
            saved_msg = (
                f"Saved {exp['name']} in the TEST folder. "
                "It will not appear on Jobs."
            )
        elif exp.get("existing_job"):
            saved_msg = f"Saved {exp['name']} to the existing job."
        else:
            saved_msg = f"Job created. Saved {exp['name']}."
        if co_slug:
            saved_msg = f"Saved change order {co_slug} — {exp['name']}."
        elif inv_n:
            saved_msg = f"Invoice #{inv_n} — {saved_msg}"
        saved_line = exp.get("save_message") or saved_msg
        _folder_note = ""
        if not test_save and not co_slug and not inv_n and exp.get("saved_folder"):
            # (b): name the quote number and the folder on the green saved line. A Save as new
            # revision line already names its quote ( keeps it word for word): the folder goes
            # under it.
            _q_saved = str(exp.get("saved_quote") or "")
            if exp.get("save_message"):
                _folder_note = f"Folder: {exp['saved_folder']}"
            elif _q_saved:
                saved_line = f"{saved_line} Quote {_q_saved} · Folder: {exp['saved_folder']}."
            else:
                saved_line = f"{saved_line} Folder: {exp['saved_folder']}."
        if not exp.get("updated_xlsx"):          #: an Update's line is by its button
            st.success(saved_line)
        if _folder_note:
            st.caption(_folder_note)
    elif exp.get("save_message") and not exp.get("updated_xlsx"):
        #the revision message was a plain note under the same "Saved to TEST sandbox" line
        # as every other save, so it read as no message. It is the save's own confirmation.
        st.success(exp["save_message"])
    return sandbox_shown


def _remember_sandbox_invoice(path: Path) -> bool:
    """Keep the invoices-page caption when this file is in the TEST sandbox."""
    import sandbox_save_ui

    pdf = Path(path).with_suffix(".pdf")
    notice = sandbox_save_ui.sandbox_save_notice(path, pdf if pdf.is_file() else None)
    if notice is None:
        st.session_state.pop("inv_sandbox_notice", None)
        return False
    st.session_state["inv_sandbox_notice"] = {
        "xlsx": str(notice["xlsx"]),
        "pdf": str(notice["pdf"] or ""),
    }
    return True


def _render_accept_block(xlsx: Path, snap: dict, *, key_prefix: str) -> None:
    """Won-quote acceptance. Writes.emc.json and NOTES only when Ed saves."""
    st.markdown("**Accepted**")
    on = str(snap.get("accepted_on") or "")
    how = str(snap.get("accepted_how") or "")
    who = str(snap.get("accepted_by") or "")
    if on or how or who:
        st.caption(f"{on or '—'} · {how or '—'} · {who or '—'}")
    hows = list(_saved_estimates.ACCEPTED_HOWS)
    on_key = f"{key_prefix}_acc_on"
    how_key = f"{key_prefix}_acc_how"
    by_key = f"{key_prefix}_acc_by"
    if on_key not in st.session_state:
        st.session_state[on_key] = _saved_estimates.parse_follow_up_on(on) or _date.today()
    if how_key not in st.session_state:
        st.session_state[how_key] = how if how in hows else hows[0]
    if by_key not in st.session_state:
        st.session_state[by_key] = who
    with st.form(key=f"{key_prefix}_accept_form", border=False):
        accepted_on = st.date_input("Accepted on", key=on_key)
        accepted_how = st.selectbox("Accepted how", hows, key=how_key)
        accepted_by = st.text_input("Accepted by", key=by_key)
        if st.form_submit_button("Save acceptance"):
            #a save with Accepted by blank wrote the date and the method only, so the record was not whole.
            # All three are written, or nothing is.
            if not " ".join(str(accepted_by or "").split()):
                st.error(ACCEPTED_BY_NEEDED)
            else:
                try:
                    when = accepted_on.isoformat() if hasattr(accepted_on, "isoformat") else str(accepted_on)
                    _saved_estimates.record_acceptance(
                        xlsx,
                        accepted_on=when,
                        accepted_how=accepted_how,
                        accepted_by=accepted_by,
                    )
                except JobBooksError as exc:
                    st.error(str(exc))
                else:
                    for k in jobs_ui_keys_for_xlsx(st.session_state, xlsx_name=xlsx.name):
                        st.session_state.pop(k, None)
                    if str((st.session_state.get("loaded_estimate") or {}).get("xlsx") or "") == str(xlsx):
                        _refresh_loaded_estimate()
                    st.session_state[f"{key_prefix}_saved"] = ACCEPT_SAVED
                    st.rerun()
    _accept_flash = st.session_state.pop(f"{key_prefix}_saved", None)
    if _accept_flash:
        st.success(_accept_flash)
    if not _saved_estimates.job_has_deposit_invoice(xlsx):
        if st.button("Make deposit invoice", key=f"{key_prefix}_deposit"):
            rec = _loaded_rec_from_path(str(xlsx))
            if rec:
                _set_loaded_estimate(rec)
            snap_now = _saved_estimates.read_snapshot(xlsx)
            st.session_state["inv_new_type"] = "deposit"
            st.session_state["sidebar_page"] = "Invoices"
            prefill = _invoice_prefill_from_loaded(
                {
                    "xlsx": str(xlsx),
                    "customer_name": snap_now.get("customer_name") or snap.get("customer_name") or "",
                    "address": snap_now.get("customer_address") or snap.get("customer_address") or "",
                    "job": snap_now.get("job") or snap.get("job") or "",
                    "amount": snap_now.get("selected_total") or snap.get("selected_total") or snap.get("total") or 0,
                    "total": snap_now.get("selected_total") or snap.get("selected_total") or snap.get("total") or 0,
                    "job_key": snap_now.get("job_key") or snap.get("job_key") or "",
                    "work": snap_now.get("work") or snap.get("work") or "",
                    "last_name": snap_now.get("last_name") or snap.get("last_name") or "",
                    "year": snap_now.get("year") or snap.get("year") or _date.today().year,
                }
            )
            prefill["amount"] = snap_now.get("selected_total") or snap.get("selected_total") or snap.get("total") or prefill.get("amount") or 0
            _open_invoices_for_quote(prefill)
            st.rerun()


def _on_estimate_status() -> None:
    loaded = st.session_state.get("loaded_estimate") or {}
    xlsx = loaded.get("xlsx")
    choice = str(st.session_state.get("estimate_status") or "").strip().casefold()
    if choice in {"didn't get", "didnt get", "didn’t get"}:
        choice = "lost"
    if not xlsx or choice not in {"open", "won", "lost", "closed"}:
        return
    try:
        _saved_estimates.mark_status(Path(xlsx), choice)
        loaded["status"] = choice
        st.session_state["loaded_estimate"] = loaded
        _refresh_loaded_estimate()  #: the header says the status that was just saved
    except JobBooksError:
        pass


def job_details_open(state, row_key: str) -> bool:
    return bool((state or {}).get(f"jobs_ops_open_{row_key}"))


def toggle_job_details(state, row_key: str) -> None:
    key = f"jobs_ops_open_{row_key}"
    state[key] = not bool(state.get(key))


def run_job_panel(state, row_key: str, build) -> None:
    if job_details_open(state, row_key):
        build()


def jobs_pos_for_job(xlsx: object, po_rows: object) -> list[dict]:
    """PO ledger rows that belong to this job.

 A PO belongs to a job when its own xlsx or its source estimate sits in the
 job's work folder. The company ledger job_key is not used: older rows can
 carry a folder name (for example "Customers-info") instead of the job key.
 Read-only.
 """
    try:
        work = _job_ops.work_folder_from_xlsx(Path(str(xlsx))).resolve()
    except Exception:
        return []
    if work.name in {"", "jobs", "estimates", "invoices"} or len(work.parts) < 3:
        return []
    out: list[dict] = []
    for row in po_rows or []:
        if not isinstance(row, dict):
            continue
        for field in ("xlsx_path", "estimate_xlsx"):
            raw = str(row.get(field) or "").strip()
            if not raw:
                continue
            try:
                got = Path(raw).resolve()
            except Exception:
                continue
            if got == work or work in got.parents:
                out.append(row)
                break
    return out


def jobs_tab_showing(state, default: str = "List") -> str:
    name = str((state or {}).get("jobs_tabs") or default)
    if name not in {"Pipeline", "List", "Month"}:
        return default
    return name


def desk_plain_dollars(text: object) -> str:
    """Streamlit markdown. A bare dollar sign would draw as math."""
    return str(text or "").replace("$", r"\$")


def _jobs_paid_badge(xlsx: Path, *, rows=None, root=None) -> bool:
    """True when the books posted the payment and nothing is left on the contract."""
    try:
        fields = close_fields_for_xlsx(xlsx)
    except Exception:
        return False
    if not str(fields.get("paid") or "").strip():
        return False
    try:
        snap = _saved_estimates.read_snapshot(xlsx)
    except Exception:
        snap = {}
    if not isinstance(snap, dict):
        snap = {}
    try:
        import pay_rules

        if rows is None:
            import invoice_book as _paid_invoices

            book_root = root if root is not None else books_root(require=False)
            rows = list(_paid_invoices.read_book(root=book_root).get("rows") or [])
            root = book_root
        figures = pay_rules.contract_money(
            rows,
            job_key=str(snap.get("job_key") or fields.get("job_key") or ""),
            work=str(snap.get("work") or ""),
            year=str(snap.get("year") or ""),
            root=root,
        )
    except Exception:
        return False
    if figures.contract is None:
        return False
    left = figures.contract - figures.paid
    return left <= 0


def _render_job_cost_block(work_dir: Path, snap: dict, *, key_prefix: str) -> None:
    """Working days and material dollars on a won job. Does not change the quote."""
    sold = _job_ops.sold_total_from_snapshot(snap)
    cost = _job_ops.load_job_cost(work_dir)
    st.markdown("**Day rate**")
    if sold is None:
        st.write("Sold —")
    else:
        st.write(f"Sold ${sold:,.2f}")
    with st.form(key=f"{key_prefix}_cost_form", border=False):
        days_in = st.number_input(
            "Days on the unit",
            min_value=0.0,
            value=float(cost["days"] or 0),
            step=0.5,
            key=f"{key_prefix}_cost_days",
        )
        mats_in = st.number_input(
            "Materials spent",
            min_value=0.0,
            value=float(cost["materials"] or 0),
            step=25.0,
            format="%.2f",
            key=f"{key_prefix}_cost_materials",
        )
        if st.form_submit_button("Save working numbers", width="stretch"):
            try:
                _job_ops.save_job_cost(work_dir, days=days_in, materials=mats_in)
            except ValueError as exc:
                st.error(str(exc))
            else:
                st.rerun()
    fresh = _job_ops.load_job_cost(work_dir)
    per = _job_ops.per_day(sold, fresh["materials"], fresh["days"])
    from money import money as _money

    target = _money(DAY_RATE)
    if per is None:
        st.caption("Enter days and materials, then save, to see the day rate.")
    else:
        st.write(f"Per day ${per:,.2f}")
        if target is None:
            st.caption("No day-rate target on this rate card.")
        else:
            gap = per - target
            st.caption(f"Target ${target:,.2f} a day")
            if gap >= 0:
                st.caption(f"${gap:,.2f} a day above the target")
            else:
                st.caption(f"${abs(gap):,.2f} a day short of the target")


def _fmt_cost_money(value: object) -> str:
    if value is None:
        return "—"
    try:
        return f"${float(value):,.2f}"
    except (TypeError, ValueError):
        return "—"


def _job_cost_card(xlsx: Path) -> dict | None:
    """Read-only roll-up. A failure shows a blank card and writes nothing."""
    try:
        import job_costing

        return job_costing.roll_up_for_xlsx(xlsx, rate_card=rate_card)
    except Exception:
        return None


def _render_job_cost_card(xlsx: Path, *, won: bool = False) -> None:
    """Contract, billing, receipt spend, and profit. Display only."""
    card = _job_cost_card(xlsx)
    st.markdown("**Job cost**")
    if not card:
        st.caption("Job cost is unavailable.")
        return
    st.write(f"Contract {_fmt_cost_money(card.get('contract'))}")
    st.write("Billed")
    st.caption(f"Contract {_fmt_cost_money(card.get('billed_contract'))}")
    st.caption(f"Other work {_fmt_cost_money(card.get('billed_other'))}")
    st.caption(f"Extra {_fmt_cost_money(card.get('billed_extra'))} credit owed")
    st.write(f"Paid, all work {_fmt_cost_money(card.get('paid_all', card.get('paid')))}")
    # under Paid these are what the money went toward, not the
    # contract amount. "Contract $N" under a $N contract read as the contract.
    st.caption(f"Toward contract {_fmt_cost_money(card.get('paid_contract'))}")
    st.caption(f"Toward other work {_fmt_cost_money(card.get('paid_other'))}")
    st.caption(f"Extra {_fmt_cost_money(card.get('paid_extra'))} credit owed")
    if float(card.get("paid_customer_credit") or 0) > 0:
        st.caption(f"Overpaid {_fmt_cost_money(card.get('paid_customer_credit'))}, customer credit owed back")
    st.write(f"Left to bill {_fmt_cost_money(card.get('left_to_bill'))}")
    st.write(f"Known cost {_fmt_cost_money(card.get('known_cost'))}")
    st.write(card.get("receipts") or "receipts not linked")
    st.write(f"Actual spent {_fmt_cost_money(card.get('actual_spent'))}")
    if card.get("costs_logged") is False:
        st.write("Profit: no costs logged yet")
    else:
        st.write(f"Profit {_fmt_cost_money(card.get('profit'))}")
    flag = str(card.get("cost_flag") or "").strip()
    if flag:
        st.caption(flag)
    for note in card.get("receipt_review") or []:
        text = str(note or "").strip()
        if text:
            st.caption(text)
    rule = str(card.get("spent_rule") or "").strip()
    if rule:
        st.caption(rule)
    realized = card.get("realized_day_rate")
    if realized is not None:
        st.write(f"Realized day rate {_fmt_cost_money(realized)}")
        if not won:
            st.caption(f"Target {_fmt_cost_money(card.get('target'))} a day")
    elif won:
        st.write(
            f"Realized day rate {card.get('realized_label') or 'no work days'}"
        )


def _render_sku_price_tools() -> None:
    """Stale supplier list is read-only. Apply is the only write, and only after a dry run."""
    import sku_price_import as _sku

    st.subheader("Supplier prices")
    st.caption("Prices older than 60 days or missing.")
    try:
        stale = _sku.stale_items(_sku.DEFAULT_BOOK)
    except (OSError, ValueError) as exc:
        st.error(str(exc))
        stale = []
    if not stale:
        st.caption("No stale supplier prices.")
    else:
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "SKU": row["sku"],
                        "Name": row["name"],
                        "Price": row["price"],
                        "As of": row["as_of"],
                        "Why": row["why"],
                    }
                    for row in stale
                ]
            ),
            width="stretch",
            hide_index=True,
        )
        st.caption(f"{len(stale)} items need a current price.")
        _copy_text_button(
            "\n".join(row["sku"] for row in stale if row.get("sku")),
            "stale_sku_copy",
            label="Copy SKU list",
        )
    st.markdown("**Update prices**")
    st.caption("Paste or upload a price file. Preview first.")
    pasted = st.text_area("Price JSON", key="sku_price_paste", height=120)
    upload = st.file_uploader("Or upload JSON", type=["json"], key="sku_price_upload")
    if st.button("Preview price changes", key="sku_price_preview"):
        raw_text = ""
        if upload is not None:
            raw_text = upload.getvalue().decode("utf-8", errors="replace")
        else:
            raw_text = pasted or ""
        empty = _sku.preview_input_message(raw_text)
        if empty:
            st.session_state.pop("sku_import_preview", None)
            st.info(empty)
        else:
            try:
                rows = _sku.parse_price_rows(raw_text)
                diff = _sku.preview(rows, _sku.DEFAULT_BOOK)
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                st.session_state.pop("sku_import_preview", None)
                st.error(_sku.friendly_price_error(exc))
            else:
                st.session_state["sku_import_preview"] = diff
                st.session_state["sku_import_rows"] = rows
    diff = st.session_state.get("sku_import_preview")
    if isinstance(diff, dict):
        st.text(_sku.format_preview(diff))
        updates = diff.get("updates") or []
        if updates and st.button("Apply", type="primary", key="sku_price_apply"):
            try:
                result = _sku.apply_prices(
                    st.session_state.get("sku_import_rows") or [],
                    _sku.DEFAULT_BOOK,
                )
            except (OSError, ValueError) as exc:
                st.error(str(exc))
            else:
                st.session_state["sku_import_preview"] = None
                if result.get("applied"):
                    st.success("Prices updated.")
                    if result.get("backup"):
                        st.caption(f"Backup {result.get('backup')}")
                else:
                    st.info("Nothing to apply.")
                st.rerun()


def _render_allowance_compare(xlsx: Path, work_dir: Path, snap: dict, *, key_prefix: str) -> None:
    """Allowance vs actual. Line prices stay put."""
    import selections as _sel

    allowances = list(snap.get("allowances") or [])
    picks = _sel.load_selections(work_dir)
    summary = _sel.summarize(allowances, picks)
    with st.expander("Allowances and selections", expanded=bool(allowances or picks)):
        st.caption("Line prices stay put.")
        if not summary["rows"]:
            st.caption("No allowances or picks yet.")
        else:
            for row in summary["rows"]:
                allowance = row.get("allowance")
                actual = row.get("actual")
                allow_txt = f"${float(allowance):,.2f}" if allowance is not None else "—"
                actual_txt = f"${float(actual):,.2f}" if actual is not None else "—"
                kind = row.get("kind") or ""
                delta = row.get("delta")
                if kind == "over" and delta is not None:
                    note = f"${float(delta):,.2f} over"
                elif kind == "credit" and delta is not None:
                    note = f"${abs(float(delta)):,.2f} credit"
                elif kind == "even":
                    note = "even"
                elif kind == "not picked":
                    note = "not picked"
                else:
                    note = kind
                st.write(f"**{row['label']}**  allowance {allow_txt} · actual {actual_txt} · {note}")
            net = summary.get("net")
            if net is None:
                st.caption("Net waits until a category has both an allowance and an actual cost.")
            elif net > 0:
                st.write(f"**Net ${net:,.2f} over**")
            elif net < 0:
                st.write(f"**Net ${abs(net):,.2f} credit**")
            else:
                st.write("**Net even**")
        st.markdown("**Picks**")
        for i, pick in enumerate(picks):
            c1, c2 = st.columns([4, 1])
            with c1:
                sku = pick.get("sku") or ""
                st.write(
                    f"{_sel.category_label(pick.get('category'))}: {pick.get('picked') or ''}"
                    + (f" · {sku}" if sku else "")
                )
                actual = pick.get("actual")
                try:
                    actual_txt = f"${float(actual):,.2f}"
                except (TypeError, ValueError):
                    actual_txt = "—"
                st.caption(f"{actual_txt} · {pick.get('picked_on') or ''}")
            with c2:
                if st.button("Del", key=f"{key_prefix}_pick_del_{i}"):
                    _sel.delete_pick(work_dir, i)
                    st.rerun()
        with st.form(f"{key_prefix}_pick_form", border=False):
            cat = st.selectbox("Category", list(_sel.CATEGORIES), format_func=_sel.category_label)
            picked = st.text_input("Picked item", placeholder="Daltile 12x24")
            sku = st.text_input("SKU or link", placeholder="Internet # or a link")
            actual = st.number_input("Actual cost", min_value=0.0, value=0.0, step=5.0)
            picked_on = st.text_input("Picked on", value=_date.today().isoformat())
            if st.form_submit_button("Save pick"):
                try:
                    _sel.add_pick(
                        work_dir,
                        category=cat,
                        picked=picked,
                        sku=sku,
                        actual=actual,
                        picked_on=picked_on,
                    )
                except ValueError as exc:
                    st.error(str(exc))
                else:
                    st.rerun()


def _gcal_ready() -> bool:
    try:
        import gcal_jobs_sync as _gcal

        return bool(_gcal.credentials_ready())
    except Exception:
        return False


def _gcal_show(result) -> None:
    text = ""
    level = "warning"
    try:
        text = result.user_text()
        level = result.level
    except Exception:
        text = "Google Calendar sync failed."
    if not text:
        return
    if level == "warning":
        st.toast("Google Calendar sync failed.")
        st.warning(text)
    elif level == "success":
        st.success(text)
    else:
        st.caption(text)
    st.session_state["jobs_gcal_notice"] = {"level": level, "text": text}


def _gcal_sync_job(xlsx) -> None:
    """Best-effort push after a local save. Never blocks the save."""
    try:
        import gcal_jobs_sync as _gcal

        _gcal_show(_gcal.sync_job_to_google(xlsx))
    except Exception:
        st.toast("Google Calendar sync failed.")
        st.session_state["jobs_gcal_notice"] = {
            "level": "warning",
            "text": "Google Calendar sync failed.",
        }


def _show_gcal_notice() -> None:
    notice = st.session_state.pop("jobs_gcal_notice", None)
    if not isinstance(notice, dict):
        return
    text = str(notice.get("text") or "")
    if not text:
        return
    level = notice.get("level")
    if level == "success":
        st.success(text)
    elif level == "warning":
        st.warning(text)
    else:
        st.caption(text)


def _render_phone_signed_change_orders(work_dir: Path, *, key_prefix: str) -> None:
    """Signed change orders from the phone. The signature is on the contract."""
    if not _phone_view.view_enabled():
        return
    rows = _phone_view.list_signed_change_orders(work_dir)
    st.markdown("**Signed change orders**")
    st.caption("From the phone. The signature is on the contract.")
    if not rows:
        st.caption("None signed on the phone yet.")
        return
    for row in rows:
        who = str(row.get("signed_name") or "")
        when = signed_change_order_when(row.get("signed_at"))
        amount = str(row.get("amount") or "")
        amount_txt = f"${amount}" if amount else "No price"
        st.write(f"{who} · {when} · {amount_txt}")
        if row.get("description"):
            st.caption(str(row["description"]))
        cid = str(row.get("client_id") or "")
        if not cid:
            continue
        try:
            pdf = _phone_view.read_signed_pdf(work_dir, cid)
        except _phone_view.PhoneViewError:
            continue
        st.download_button(
            "Open signed PDF",
            data=pdf,
            file_name=f"change-order-{cid[:12]}.pdf",
            mime="application/pdf",
            key=f"{key_prefix}_phone_co_{cid}",
            width="stretch",
        )


def _render_apply_credit(job_key: str, work: str, year: str, key_prefix: str) -> None:
    """Ed's tap. A stored credit is not applied by signing a change order."""
    import change_order_settle
    import pay_rules

    try:
        import invoice_book as _ib

        book_rows = list(_ib.read_book().get("rows") or [])
    except Exception:
        return
    targets = pay_rules.credit_targets(book_rows, job_key=job_key, work=work, year=year)
    labels = [pay_rules.picker_option_text(item) for item in targets]
    labels.append("New invoice")
    pick_key = f"{key_prefix}_apply_credit"
    if st.session_state.get(pick_key) not in labels:
        st.session_state[pick_key] = labels[0]
    choice = st.selectbox("Apply credit to", labels, key=pick_key)
    if not st.button("Apply credit", key=f"{key_prefix}_apply_credit_go"):
        return
    source = next(
        (
            row
            for row in book_rows
            if str(row.get("job_key") or "").strip() == job_key
            and str(row.get("extra_credit") or "").strip()
        ),
        None,
    )
    if source is None:
        st.error("No credit is stored on this job.")
        return
    try:
        if choice == "New invoice":
            change_order_settle.apply_extra_credit(
                source.get("number"),
                root=books_root(require=True),
                new_invoice={"job_key": job_key, "work": work, "year": year, "type": "change"},
            )
        else:
            item = targets[labels.index(choice)]
            change_order_settle.apply_extra_credit(
                source.get("number"),
                item.get("number"),
                root=books_root(require=True),
            )
    except change_order_settle.ChangeOrderSettleError as exc:
        st.error(str(exc))
    else:
        st.rerun()


def _render_contract_card(snap: dict, *, key_prefix: str) -> None:
    """Contract, paid to date, leftover, then this contract's invoices.

 Open deposit, progress, final, and change invoices are on top.
 Paid ones fold under Paid. Display only. The three totals are not
 changed here. Service and extra stay in Other work.
 """
    import pay_rules
    import phone_job

    job_key = str(snap.get("job_key") or "").strip()
    work = str(snap.get("work") or "").strip()
    year = str(snap.get("year") or "").strip()
    if not job_key or not work:
        return
    try:
        summary = phone_job.schedule_summary(job_key, year=year, work=work)
    except Exception:
        summary = {}
    if not isinstance(summary, dict):
        summary = {}
    st.markdown("**Contract**")
    st.write(f"Contract ${summary.get('contract_total') or '0.00'}")
    st.write(f"Paid to date ${summary.get('paid_to_date') or '0.00'}")
    st.write(f"Leftover ${summary.get('leftover') or '0.00'}")
    held = str(summary.get("customer_credit_label") or "").strip()
    if held:
        st.write(held)
    owed = str(summary.get("credit_owed_label") or "").strip()
    if owed:
        st.markdown(
            f'<p style="color:#9B2C2C;font-weight:650">{owed}</p>',
            unsafe_allow_html=True,
        )
        _render_apply_credit(job_key, work, year, key_prefix)
    try:
        import invoice_book as _ib

        book_rows = list(_ib.read_book().get("rows") or [])
        rows = pay_rules.contract_invoices(
            book_rows, job_key=job_key, work=work, year=year
        )
    except Exception:
        return

    def _draw(row: dict) -> None:
        number = row.get("number")
        st.write(contract_invoice_line(row))
        if row.get("due_label"):
            st.caption(str(row["due_label"]))
        for payment in row.get("payments") or []:
            for line in pay_rules.payment_received_lines(payment, stripe=True):
                st.caption(line)

    for row in rows:
        if row.get("open"):
            _draw(row)
    paid_rows = [row for row in rows if not row.get("open")]
    if paid_rows:
        with st.expander(f"Paid ({len(paid_rows)})", expanded=False):
            for row in paid_rows:
                _draw(row)


def _render_other_work(snap: dict, *, key_prefix: str) -> None:
    """Service and extra invoices under the contract. Display only.

 The rows match the phone Other work card. This desk copy also shows
 the Stripe ref. Contract total, paid to date, and leftover are not
 changed here.
 """
    import pay_rules
    import stripe_pay

    job_key = str(snap.get("job_key") or "").strip()
    work = str(snap.get("work") or "").strip()
    year = str(snap.get("year") or "").strip()
    if not job_key or not work:
        return
    try:
        import invoice_book as _ib

        book_rows = list(_ib.read_book().get("rows") or [])
        rows = pay_rules.other_work(book_rows, job_key=job_key, work=work, year=year)
    except Exception:
        return
    if not rows:
        return
    st.markdown("**Other work**")
    open_rows = [row for row in rows if row.get("open")]
    paid_rows = [row for row in rows if not row.get("open")]
    links_on = bool(stripe_pay.pay_links_status().get("enabled"))

    def _draw(row: dict, *, generate: bool) -> None:
        number = int(row.get("number") or 0)
        st.write(other_work_line(row))
        for payment in row.get("payments") or []:
            for line in pay_rules.payment_received_lines(payment, stripe=True):
                st.caption(line)
        if not generate or not links_on:
            return
        balance = str(row.get("balance") or "").strip()
        if not balance or balance in {"0", "0.00"}:
            return
        if st.button("Generate pay link", key=f"{key_prefix}_other_link_{number}", width="stretch"):
            try:
                made = stripe_pay.create_pay_links(number, root=books_root(require=True))
            except (stripe_pay.PayLinkError, JobBooksError) as exc:
                st.error(str(exc))
            else:
                if made.get("message"):
                    st.warning(str(made["message"]))
                st.success("Pay links saved on this invoice. Copy the one to send.")
                st.rerun()

    for row in open_rows:
        _draw(row, generate=True)
    if paid_rows:
        with st.expander(f"Paid ({len(paid_rows)})", expanded=False):
            for row in paid_rows:
                _draw(row, generate=False)


def _render_job_purchase_orders(xlsx: Path, *, key_prefix: str) -> None:
    """Desk Job details: only this job's POs. Read-only."""
    st.markdown("**Purchase orders for this job**")
    try:
        import purchase_order as _po

        rows = jobs_pos_for_job(xlsx, _po.list_recent_pos(limit=0))
    except Exception:
        rows = []
    if not rows:
        st.caption("No purchase orders for this job.")
        return
    for prow in rows[:12]:
        num = prow.get("number")
        xp = str(prow.get("xlsx_path") or "")
        c1, c2 = st.columns([4, 1])
        with c1:
            st.caption(
                f"PO #{num} · {prow.get('date') or ''} · "
                f"{_po.format_subtotal(prow.get('subtotal'))} · {prow.get('line_count') or 0} lines"
            )
        with c2:
            if xp and Path(xp).is_file() and st.button("Open", key=f"{key_prefix}_po_open_{num}"):
                _open_path(xp)


def _render_job_ops_panel(xlsx: Path, *, key_prefix: str, show_lead: bool = True, show_accept: bool = True) -> None:
    """Punch list, work days, lead/lost, document index for one estimate/job."""
    work_dir = _job_ops.work_folder_from_xlsx(xlsx)
    import settled_mark as _settled_mark

    _settled_mark.render_job_mark(work_dir, key_prefix=f"{key_prefix}_settle")
    snap = _saved_estimates.read_snapshot(xlsx)
    status = _saved_estimates.normalize_status(snap.get("status"))
    if xlsx.is_file():
        _render_job_cost_card(xlsx, won=(status == "won"))
    _render_contract_card(snap if isinstance(snap, dict) else {}, key_prefix=f"{key_prefix}_contract")
    _render_other_work(snap if isinstance(snap, dict) else {}, key_prefix=f"{key_prefix}_other")

    if status == "won" and show_accept:
        _render_accept_block(xlsx, snap, key_prefix=f"{key_prefix}_acc")

    if status == "won":
        _render_job_cost_block(work_dir, snap, key_prefix=key_prefix)

    if show_lead:
        lead_opts = ["(none)"] + list(_saved_estimates.LEAD_SOURCES)
        cur_lead = _saved_estimates.normalize_lead_source(snap.get("lead_source"))
        lead_idx = lead_opts.index(cur_lead) if cur_lead in lead_opts else 0
        new_lead = st.selectbox(
            "Lead source",
            lead_opts,
            index=lead_idx,
            key=f"{key_prefix}_lead",
        )
        want_lead = "" if new_lead == "(none)" else new_lead
        if want_lead != cur_lead:
            try:
                _saved_estimates.set_lead_source(xlsx, want_lead)
                st.rerun()
            except JobBooksError as exc:
                st.error(str(exc))
        if status == "lost":
            lost_key = f"{key_prefix}_lost"
            if lost_key not in st.session_state:
                st.session_state[lost_key] = str(snap.get("lost_reason") or "")
            new_lost = st.text_input(
                "Didn't get — reason",
                key=lost_key,
                placeholder="price / timing / went elsewhere / …",
            )
            have_lost = " ".join(str(snap.get("lost_reason") or "").split())
            want_lost = " ".join(str(new_lost or "").split())
            if want_lost != have_lost:
                try:
                    _saved_estimates.set_lost_reason(xlsx, want_lost)
                    st.rerun()
                except JobBooksError as exc:
                    st.error(str(exc))

    st.markdown("**Crew work days**")
    work_dates = _job_ops.load_work_dates(work_dir)
    if work_dates:
        for wd in work_dates:
            c1, c2 = st.columns([4, 1])
            with c1:
                st.write(wd)
            with c2:
                if st.button("Remove", key=f"{key_prefix}_wd_rm_{wd}"):
                    _job_ops.remove_work_date(work_dir, wd)
                    _gcal_sync_job(xlsx)
                    st.rerun()
    else:
        st.caption("No work days marked.")
    wd_key = f"{key_prefix}_wd_add"
    if wd_key not in st.session_state:
        st.session_state[wd_key] = ""
    new_wd = st.text_input("Add work day", key=wd_key, placeholder="YYYY-MM-DD")
    if st.button("Mark work day", key=f"{key_prefix}_wd_btn"):
        parsed = _saved_estimates.parse_follow_up_on(new_wd)
        if parsed is None:
            st.warning("Use YYYY-MM-DD")
        else:
            _job_ops.add_work_date(work_dir, parsed)
            st.session_state[wd_key] = ""
            _gcal_sync_job(xlsx)
            st.rerun()
    st.caption("Field: crew was on site that day.")
    import crew_hours as _crew_hours

    _crew_hours.render_panel(work_dir, key_prefix=f"{key_prefix}_hrs")

    st.markdown("**Planned days**")
    st.caption("Sundays skipped.")
    plan_start = _saved_estimates.parse_follow_up_on(snap.get("start_on"))
    plan_key = f"{key_prefix}_plan_start"
    if st.session_state.pop(f"{key_prefix}_plan_just_pushed", False):
        st.session_state.pop(plan_key, None)
        st.session_state.pop(f"{key_prefix}_plan_days", None)
        st.session_state.pop(f"{key_prefix}_plan_crew", None)
    if plan_key not in st.session_state:
        st.session_state[plan_key] = plan_start.isoformat() if plan_start else ""
    plan_days_key = f"{key_prefix}_plan_days"
    if plan_days_key not in st.session_state:
        st.session_state[plan_days_key] = int(_saved_estimates.normalize_est_days(snap.get("est_days")))
    plan_crew_key = f"{key_prefix}_plan_crew"
    if plan_crew_key not in st.session_state:
        st.session_state[plan_crew_key] = str(snap.get("crew") or "")
    new_start = st.text_input("Start on", key=plan_key, placeholder="YYYY-MM-DD")
    new_days = st.number_input("Estimated days", min_value=0, max_value=366, step=1, key=plan_days_key)
    new_crew = st.text_input("Crew", key=plan_crew_key, placeholder="Ed, or a name")

    def _save_plan() -> None:
        typed_start = " ".join(str(new_start or "").split())
        parsed_start = _saved_estimates.parse_follow_up_on(typed_start)
        if typed_start and parsed_start is None:
            st.warning("Start on must be YYYY-MM-DD")
            return
        try:
            _saved_estimates.set_schedule(
                xlsx,
                start_on=parsed_start.isoformat() if parsed_start else "",
                est_days=new_days,
                crew=new_crew,
            )
        except JobBooksError as exc:
            st.error(str(exc))
        else:
            _gcal_sync_job(xlsx)
            st.rerun()

    if plan_start:
        save_col, push_col = st.columns(2)
        with save_col:
            if st.button("Save plan", key=f"{key_prefix}_plan_save"):
                _save_plan()
        with push_col:
            if st.button("Push start 1 working day", key=f"{key_prefix}_plan_push"):
                try:
                    _saved_estimates.push_start_one_working_day(xlsx)
                except JobBooksError as exc:
                    st.error(str(exc))
                else:
                    st.session_state[f"{key_prefix}_plan_just_pushed"] = True
                    _gcal_sync_job(xlsx)
                    st.rerun()
    elif st.button("Save plan", key=f"{key_prefix}_plan_save"):
        _save_plan()
    st.caption("Schedule shape: start / days / crew.")
    planned = _saved_estimates.planned_dates(snap.get("start_on"), snap.get("est_days"))
    if planned:
        st.caption("Planned: " + ", ".join(d.isoformat() for d in planned[:12]) + (" …" if len(planned) > 12 else ""))
    else:
        st.caption("No planned days yet.")
    drop_key = f"{key_prefix}_drop_on"
    if drop_key not in st.session_state:
        st.session_state[drop_key] = str(snap.get("drop_on") or "")[:10]
    new_drop = st.text_input("Packet drop on", key=drop_key, placeholder="YYYY-MM-DD")
    if st.button("Save packet drop", key=f"{key_prefix}_drop_save"):
        typed_drop = " ".join(str(new_drop or "").split())
        parsed_drop = _saved_estimates.parse_follow_up_on(typed_drop) if typed_drop else None
        if typed_drop and parsed_drop is None:
            st.warning("Packet drop on must be YYYY-MM-DD")
        else:
            try:
                _saved_estimates.mark_status(
                    xlsx,
                    status,
                    drop_on=parsed_drop.isoformat() if parsed_drop else "",
                )
            except JobBooksError as exc:
                st.error(str(exc))
            else:
                st.rerun()
    saved_drop = str(snap.get("drop_on") or "").strip()[:10]
    if saved_drop:
        st.caption(f"Packet drop on {saved_drop}. Same-day drops share one drive.")
    ics_rec = {
        "customer_name": snap.get("customer_name") or "",
        "job_key": snap.get("job_key") or "",
        "job": snap.get("job") or "",
        "work": snap.get("work") or "",
        "start_on": snap.get("start_on") or "",
        "est_days": snap.get("est_days") or 0,
        "crew": snap.get("crew") or "",
        "xlsx": str(xlsx),
    }
    job_cal = _saved_estimates.job_ics(ics_rec, _job_ops.load_work_dates(work_dir))
    st.download_button(
        "Download this job (.ics)",
        data=job_cal,
        file_name=f"{(snap.get('job_key') or 'job')}.ics",
        mime="text/calendar",
        key=f"{key_prefix}_ics",
    )

    _render_allowance_compare(xlsx, work_dir, snap, key_prefix=key_prefix)

    st.markdown("**Punch list**")
    st.caption("Punch items are filed from the phone.")
    import callbacks as _callbacks

    _callbacks.render_job(work_dir, key_prefix=key_prefix)
    st.caption("A signed change order is filed from the phone.")

    if _phone_view.view_enabled():
        _render_phone_signed_change_orders(work_dir, key_prefix=key_prefix)

    st.markdown("**Job documents**")
    docs = _job_ops.list_job_documents(work_dir)
    if not docs:
        st.caption("No PDFs or xlsx found in this job folder.")
    else:
        for di, doc in enumerate(docs):
            dpath = Path(doc["path"])
            c1, c2 = st.columns([4, 1])
            with c1:
                st.write(f"{doc['zone']} · {doc['name']}")
            with c2:
                if dpath.is_file() and st.button("Open", key=f"{key_prefix}_doc_{di}_{doc['name']}"):
                    _open_path(str(dpath))

    st.markdown("**Photos**")
    photos = _job_ops.list_job_photos(work_dir)
    if not photos:
        st.caption("No photos yet. Save them in the photos folder on this job.")
    else:
        for photo in photos:
            st.image(str(photo["path"]), caption=photo["name"], width="stretch")


def _copy_text_button(text: str, key: str, label: str = "Copy") -> None:
    """Copy onto the clipboard. Does not send the text anywhere."""
    import html as _html
    import json as _json

    import streamlit.components.v1 as components

    payload = _html.escape(_json.dumps(text or ""), quote=True)
    safe_label = _html.escape(label or "Copy")
    components.html(
        (
            "<button type=\"button\" style=\"padding:0.35rem 0.7rem;cursor:pointer\" "
            f"data-copy=\"{_html.escape(key)}\" "
            f"onclick=\"navigator.clipboard.writeText({payload})\">{safe_label}</button>"
        ),
        height=46,
    )


def _render_pipeline_board(rows: list, *, today: _date) -> None:
    """Stage cards. Move a card with the menu. No drag and drop."""
    import html as _html
    import pay_rules

    stages = list(_saved_estimates.STAGES)
    active, closed_out = split_pipeline_stages(stages)

    def _stage_cards(stage: str) -> list:
        found = []
        for rec in rows:
            face = faces.get(id(rec)) or {}
            shown = pay_rules.board_stage(_saved_estimates.stage_from_snapshot(rec), face)
            if shown == stage:
                found.append(rec)
        return found

    def _on_board_move(xlsx_str: str, stage: str, widget_key: str) -> None:
        """Runs before the page draws. Does not write again on the next paint."""
        move = st.session_state.get(widget_key)
        if not move or move == stage:
            return
        xlsx = Path(xlsx_str)
        try:
            before = _saved_estimates.record_from_xlsx(xlsx)
            _saved_estimates.set_stage(xlsx, move)
        except JobBooksError as exc:
            st.session_state["jobs_move_error"] = str(exc)
            st.session_state[widget_key] = stage
            return
        import status_link

        try:
            status_link.after_stage_move(before, move)
        except Exception as exc:
            st.session_state["jobs_move_error"] = str(exc)
        _assign_job_status_widgets(xlsx.name, _status_menu_label(str(move)))
        for k in jobs_ui_keys_for_xlsx(st.session_state, xlsx_name=xlsx.name):
            if k == widget_key or k.startswith("jobs_status_"):
                continue
            st.session_state.pop(k, None)
        if len(_stage_cards(stage)) <= 1:
            st.session_state.pop("jobs_stage_pick", None)
        st.rerun()

    import contract_leftover

    try:
        hold_root = books_root(require=False)
    except Exception:
        hold_root = None
    holds = contract_leftover.load(list(rows), root=hold_root)
    try:
        import invoice_book as _board_invoices

        board_rows = list(_board_invoices.read_book(root=hold_root).get("rows") or [])
    except Exception:
        board_rows = []
    faces = {}
    for rec in rows:
        if not isinstance(rec, dict):
            continue
        faces[id(rec)] = pay_rules.board_face(
            board_rows,
            job_key=str(rec.get("job_key") or ""),
            work=str(rec.get("work") or ""),
            year=str(rec.get("year") or ""),
            root=hold_root,
        )

    def _one_card(stage: str, i: int, rec: dict) -> None:
        if rec.get("invoice_only"):
            _render_invoice_only_job(rec, key=f"board_{stage}_{i}")
            return
        xlsx = Path(rec["xlsx"])
        who = rec.get("customer_name") or rec.get("last_name") or rec.get("job_key") or "Job"
        work = rec.get("work") or rec.get("job") or "—"
        face = faces.get(id(rec)) or {}
        total_txt = desk_plain_dollars(
            pay_rules.board_money_text(face, rec.get("display_total", rec.get("total")))
        )
        co_caption = desk_plain_dollars(change_order_caption_text(rec))
        lead = rec.get("lead_source") or "—"
        days = _saved_estimates.days_in_stage(rec, today=today)
        day_word = "day" if days == 1 else "days"
        contact = job_contact_markdown(rec)
        move_key = f"board_move_{stage}_{i}_{xlsx.name}"
        with st.container(border=True, key=f"jobs_chip_{stage}_{i}_{xlsx.name}"):
            st.markdown(f"**{who}**")
            if contact:
                st.markdown(contact)
            st.caption(str(work))
            st.markdown(
                f"<span class='et-nowrap'>{_html.escape(total_txt)}</span>",
                unsafe_allow_html=True,
            )
            if co_caption:
                st.markdown(
                    f"<span class='et-nowrap'>{_html.escape(co_caption)}</span>",
                    unsafe_allow_html=True,
                )
            flag = str(face.get("credit_flag") or "").strip()
            if flag:
                st.markdown(
                    f'<p style="color:#9B2C2C;font-weight:650">{_html.escape(flag)}</p>',
                    unsafe_allow_html=True,
                )
            st.caption(f"Lead: {lead}")
            st.caption(f"{days} {day_word} in stage")
            hold = holds.for_job(rec)
            if hold.caption:
                st.caption(hold.caption)
            if hold.make_invoice:
                st.button(
                    "Make invoice",
                    key=f"board_make_invoice_{stage}_{i}_{xlsx.name}",
                    width="stretch",
                    on_click=make_invoice_for_job,
                    args=(rec,),
                )
            target = pipeline_calendar_target(rec)
            if target is not None:
                st.button(
                    f"Calendar · {target.strftime('%b')} {target.day}",
                    key=f"board_cal_{stage}_{i}_{xlsx.name}",
                    width="stretch",
                    on_click=_jump_pipeline_to_month,
                    args=(target.isoformat(),),
                )
            st.selectbox(
                "Move",
                stages,
                index=stages.index(stage),
                format_func=_saved_estimates.stage_label,
                key=move_key,
                label_visibility="collapsed",
                on_change=_on_board_move,
                args=(str(xlsx), stage, move_key),
            )

    if ON_IPHONE:
        counts = {stage: _stage_cards(stage) for stage in stages}
        default = next((stage for stage in stages if counts[stage]), stages[0])
        pick = st.segmented_control(
            "Stage",
            stages,
            default=default,
            required=True,
            format_func=lambda stage: (
                f"{_saved_estimates.display_stage_label(stage)} ({len(counts[stage])})"
            ),
            key="jobs_stage_pick",
            width="stretch",
        )
        stage = pick or default
        cards = counts.get(stage) or []
        if not cards:
            st.caption(pipeline_empty_text(_saved_estimates.display_stage_label(stage)))
            return
        for i, rec in enumerate(cards):
            _one_card(stage, i, rec)
        return

    cols = st.columns(len(active))
    for col, stage in zip(cols, active):
        with col:
            cards = _stage_cards(stage)
            ui_style.section_label(_saved_estimates.display_stage_label(stage))
            st.caption(str(len(cards)))
            if not cards:
                with st.container(key=f"pipe_empty_{stage}"):
                    st.markdown("<span hidden></span>", unsafe_allow_html=True)
                continue
            for i, rec in enumerate(cards):
                _one_card(stage, i, rec)
    closed_n = sum(len(_stage_cards(stage)) for stage in closed_out)
    with st.expander(f"Didn't get / Closed ({closed_n})", expanded=False):
        any_closed = False
        for stage in closed_out:
            for i, rec in enumerate(_stage_cards(stage)):
                any_closed = True
                _one_card(stage, i, rec)
        if not any_closed:
            st.caption(pipeline_empty_text("Didn't get or Closed"))


def _render_followups_panel() -> None:
    """Follow-ups due, on Jobs. On the desk each one-person note can be edited and sent to that person only
 ("Send to <name>", jobs_followups; monthly card step 10). The phone keeps this short list, with no email.

 Mark done stamps the date.
 """
    ui_style.section_label("Follow-ups due")
    try:
        items = _followups.due_followups(today=_date.today(), test_drafts=_followups.lab_shows_test_drafts())
    except Exception as exc:
        st.caption(f"Follow-ups unavailable: {exc}")
        return
    import lab_training

    items = lab_training.visible_jobs(items)
    if not items:
        st.caption("No follow-ups due.")
        return
    if not ON_IPHONE:
        # monthly card, step 10: the follow-up notes, editable, each sent to its one person from here.
        import followups_page

        followups_page.render_drafts(st, desk=False)
        return
    items = _followups.desk_only(items)       # (Nov 21): the paid thank-you card is desk only
    if not items:
        st.caption("No follow-ups due.")
        return
    for i, item in enumerate(items):
        kind = str(item.get("kind") or "")
        title = {
            "sent": f"Quote sent {item.get('days')} days",
            "invoice": f"Invoice {item.get('invoice_number')} · {item.get('days')} days",
            "review": "Ask for a review",
            "customer": "Customer follow-up",
        }.get(kind, "Follow-up")
        who = item.get("customer_name") or "Job"
        with st.container(border=True):
            st.markdown(f"**{title}** · {who}")
            bits = [str(item.get("job") or "").strip(), str(item.get("due_on") or "")]
            if item.get("balance") not in (None, ""):
                try:
                    bits.append(f"open ${float(item['balance']):,.2f}")
                except (TypeError, ValueError):
                    bits.append(f"open {item.get('balance')}")
            st.caption(" · ".join(b for b in bits if b))
            st.caption(str(item.get("message") or ""))
            if st.button("Mark done", key=f"fu_done_{i}", width="stretch"):
                try:
                    if kind == "customer":
                        customer_store.mark_follow_up_done(str(item.get("customer_name") or ""))
                    else:
                        _saved_estimates.mark_followup_done(item)
                except (JobBooksError, customer_store.CustomerStoreError) as exc:
                    st.error(str(exc))
                else:
                    st.rerun()


def jobs_followups_title(overdue: int) -> str:
    """Desk Jobs Follow-ups section title. Count only when something is overdue."""
    n = int(overdue or 0)
    return f"Follow-ups ({n} overdue)" if n > 0 else "Follow-ups"


def jobs_stuck_title(count: int) -> str:
    """Desk Jobs Sitting too long section title. Count only when something is past its limit."""
    n = int(count or 0)
    return f"Sitting too long ({n})" if n > 0 else "Sitting too long"


def _render_stuck_panel(*, desk: bool = False) -> None:
    """Jobs that have sat in one stage past Ed's limit. Nothing is sent.

 Phone (desk False): label plus list, as before. Desk ( Jobs, Ed Nov 9):
 the same list in a collapsed section whose title shows the count."""
    import stuck_jobs

    if not desk:
        ui_style.section_label("Sitting too long")
    try:
        root = _job_books.books_root(require=False)
        records = _saved_estimates.list_estimates(root=root) if root is not None else []
        limits = _followups.load_settings(root=root).get("stage_limits")
        rows = stuck_jobs.stuck_cards(records, today=_date.today(), limits=limits)
    except Exception as exc:
        if desk:
            with st.expander(jobs_stuck_title(0), expanded=False):
                st.caption(f"Sitting too long is unavailable: {exc}")
            return
        st.caption(f"Sitting too long is unavailable: {exc}")
        return
    import lab_training

    rows = lab_training.visible_jobs(rows)
    if desk:
        with st.expander(jobs_stuck_title(len(rows)), expanded=False):
            _render_stuck_rows(rows, limits=limits, root=root)
        return
    _render_stuck_rows(rows, limits=limits, root=root)


def _render_stuck_rows(rows: list, *, limits, root) -> None:
    """Body of Sitting too long: the rows and the Stage limits editor (unchanged)."""
    if not rows:
        st.caption("Nothing past its limit.")
    else:
        for row in rows[:20]:
            who = row["customer"] or "Job"
            job = row["job"]
            label = f"**{who}**"
            if job:
                label = f"{label} · {job}"
            st.markdown(f"{label} · {row['stage']} · {row['days']} days")
            if row.get("sent_draft_exists"):
                st.caption("Already on the follow-up list.")
        if len(rows) > 20:
            st.caption(f"Showing 20 of {len(rows)}.")
    with st.expander("Stage limits", expanded=False):
        st.caption("Blank means that stage is off. Sent starts at 7 days.")
        current = limits or _followups.default_stage_limits()
        for stage in _saved_estimates.PIPELINE_STAGES:
            key = f"stuck_lim_{stage}"
            if key not in st.session_state:
                shown = current.get(stage, "")
                st.session_state[key] = "" if shown == "" else str(shown)
            st.text_input(_saved_estimates.stage_label(stage), key=key)
        if st.button("Save stage limits", key="stuck_save_limits"):
            try:
                settings = _followups.load_settings(root=root)
                settings["stage_limits"] = {
                    stage: st.session_state.get(f"stuck_lim_{stage}", "")
                    for stage in _saved_estimates.PIPELINE_STAGES
                }
                _followups.save_settings(settings, root=root)
            except (_followups.FollowupDraftError, JobBooksError) as exc:
                st.error(str(exc))
            else:
                st.rerun()


def _render_invoice_only_job(rec: dict, *, key: str) -> None:
    """Done job from an invoice file. Settle writes close.txt when that flag is on."""
    import html as _html
    import re as _re

    import invoice_only_jobs
    import settled_mark

    who = rec.get("customer_name") or rec.get("last_name") or rec.get("job_key") or "Job"
    invoice_name = str(rec.get("invoice_name") or "").strip()
    total_txt = jobs_money_text(rec.get("display_total", rec.get("total")))
    status = str(rec.get("payment_status") or "")
    when = rec.get("last_activity")
    when_txt = when.strftime("%Y-%m-%d") if isinstance(when, datetime) else ""
    safe = _re.sub(r"[^A-Za-z0-9_]+", "_", key)[:80]
    raw = rec.get("xlsx")
    work = _job_ops.work_folder_from_xlsx(Path(raw)) if raw else None
    settled_reason = ""
    if settled_mark.enabled() and work is not None:
        settled_reason = settled_mark.read_mark(work / "close.txt")["reason"]
    with st.container(border=True, key=f"jobs_invoice_only_{safe}"):
        st.markdown("**" + str(who).replace("$", r"\$") + "**")
        if invoice_name and invoice_name.casefold() != str(who).casefold():
            st.caption(invoice_name.replace("$", r"\$"))
        st.markdown(
            f"<span class='et-nowrap'>{_html.escape(total_txt)}</span>",
            unsafe_allow_html=True,
        )
        if status and not settled_reason:
            st.caption(status)
        if when_txt:
            st.caption(when_txt)
        if rec.get("date_from_mtime"):
            st.caption(invoice_only_jobs.FILE_DATE)
        if work is not None:
            settled_mark.render_job_mark(work, key_prefix=f"invonly_{safe}")


def _render_invoice_skipped() -> None:
    """Drafts, sketches, and archive folders this scan did not list."""
    import invoice_only_jobs

    if not invoice_only_jobs.enabled():
        return
    try:
        root = books_root(require=False)
    except JobBooksError:
        return
    if root is None:
        return
    rows = invoice_only_jobs.skipped(root)
    if not rows:
        return
    view = invoice_only_jobs.skipped_view(rows)
    with st.expander(f"Skipped files ({view['count']})", expanded=False):
        for line in view["lines"]:
            st.write(line)


def _render_jobs_list(
    rows: list,
    *,
    cy: int,
    cm: int,
    today: _date,
    status: str = "All",
    due_only: bool = False,
    lead: str = "",
    search: str = "",
    day: int | None = None,
    year_span: bool = False,
    training: bool = False,
) -> None:
    """The existing day list. Status menu is unchanged."""
    import invoice_only_jobs

    def _on_list_status(xlsx_str: str, widget_key: str) -> None:
        """Status change only. A later paint must not write the old menu value back."""
        new_label = st.session_state.get(widget_key)
        # QS-79: the menu shows job_status_word; the stored value is the canonical status.
        status_store = {word: canon for canon, word in _saved_estimates.job_status_menu()}
        new_store = status_store.get(str(new_label or ""))
        if not new_store:
            return
        xlsx = Path(xlsx_str)
        try:
            snap = _saved_estimates.read_snapshot(xlsx)
            canon = _saved_estimates.normalize_status(snap.get("status"))
            if new_store == canon:
                return
            _saved_estimates.mark_status(xlsx, new_store)
        except JobBooksError as exc:
            st.session_state["jobs_move_error"] = str(exc)
            return
        for k in jobs_ui_keys_for_xlsx(st.session_state, xlsx_name=xlsx.name):
            if k.startswith("jobs_status_") and k != widget_key:
                st.session_state[k] = new_label
            elif k.startswith("board_move_"):
                st.session_state.pop(k, None)

    def _day_key(rec: dict) -> tuple[int, int, int]:
        la = rec.get("last_activity")
        if isinstance(la, datetime):
            return (la.year, la.month, la.day)
        return (0, 0, 0)

    try:
        import invoice_book as _list_invoices

        list_invoice_rows = list(_list_invoices.read_book(root=books_root(require=False)).get("rows") or [])
        list_root = books_root(require=False)
    except Exception:
        list_invoice_rows = []
        list_root = None
    grouped: dict[tuple[int, int, int], list] = {}
    for rec in rows:
        grouped.setdefault(_day_key(rec), []).append(rec)
    if not grouped:
        st.caption(
            jobs_empty_text(
                year=cy,
                month=cm,
                day=day,
                status=status,
                due_only=due_only,
                lead=lead,
                search=search,
                year_span=year_span,
                training=training,
            ).replace("$", r"\$")
        )
        return
    for y, m, d in sorted(grouped.keys(), reverse=True):
        ui_style.section_label(invoice_only_jobs.job_day_heading(
            {"last_activity": datetime(y, m, d) if y else None}
        ))
        # QS-79 (T&D pass 3): one status word. The select's options, the card's word and the phone Jobs word all come
        # from saved_estimates.job_status_word on the saved status the select writes.
        status_ui = [word for _canon, word in _saved_estimates.job_status_menu()]
        for i, rec in enumerate(grouped[(y, m, d)]):
            if rec.get("invoice_only"):
                _render_invoice_only_job(rec, key=f"list_{y}_{m}_{d}_{i}")
                continue
            xlsx = Path(rec["xlsx"])
            who = rec.get("customer_name") or rec.get("last_name") or rec.get("job_key") or xlsx.stem
            job_bit = rec.get("job") or rec.get("work") or rec.get("job_key") or ""
            total = rec.get("total")
            stage_name, total_txt = jobs_list_stage_and_money(
                rec, list_invoice_rows, root=list_root
            )
            total_txt = desk_plain_dollars(total_txt)
            co_caption = desk_plain_dollars(change_order_caption_text(rec))
            when = rec.get("last_activity")
            when_txt = when.strftime("%Y-%m-%d %H:%M") if isinstance(when, datetime) else "—"
            canon = _saved_estimates.normalize_status(rec.get("status"))
            # QS-79 (ET review of 6686c12): a job the books closed (payoff auto-close) reads Closed on the card and in
            # the select, the same as the phone. Read side only.
            import phone_job_view as _pjv

            books_shut = _pjv.books_closed(str(rec.get("job_key") or ""), str(rec.get("year") or ""),
                                           str(rec.get("work") or ""), root=str(list_root or ""),
                                           invoice_rows=list_invoice_rows)
            label = _saved_estimates.job_status_word(canon, books_closed=books_shut)
            paid = _jobs_paid_badge(xlsx, rows=list_invoice_rows, root=list_root) if xlsx.is_file() else False
            fu = _saved_estimates.parse_follow_up_on(rec.get("follow_up_on"))
            contact = customer_store.lookup(who) or {}
            email = str(contact.get("email") or "").strip()
            pdf_hint = ""
            pdf_ready = ""
            if xlsx.is_file():
                pdf_hint = _saved_estimates.estimate_pdf_hint(
                    xlsx, rec.get("snapshot") if isinstance(rec.get("snapshot"), dict) else {}
                )
                #"PDF ready" and the email's attach line only for a PDF that is really there.
                pdf_ready = _saved_estimates.estimate_pdf_ready(
                    xlsx, rec.get("snapshot") if isinstance(rec.get("snapshot"), dict) else {}
                )
            mailto = _saved_estimates.build_mailto_url(
                to=email,
                customer_name=who,
                job_key=str(rec.get("job_key") or ""),
                job=str(rec.get("job") or ""),
                total=total,
                pdf_path=pdf_ready,
                quote_number=str(rec.get("quote_number") or ""),
                invoice_number=rec.get("invoice_number") or "",
            )
            row_key = f"{xlsx.name}_{y}_{m}_{d}_{i}"
            import html as _html

            with st.container(border=True, key=f"jobs_chip_list_{row_key}"):
                if ON_IPHONE:
                    info_l = st.container()
                    info_r = st.container()
                else:
                    info_l, info_r = st.columns([3, 1.2])
                with info_l:
                    st.markdown(f"**{who}**")
                    contact = job_contact_markdown(rec)
                    if contact:
                        st.markdown(contact)
                    if job_bit:
                        st.caption(desk_plain_dollars(job_bit))
                    # QS-79: the status word is the select's word (not the pipeline stage or the books).
                    st.caption(label)
                    if paid:
                        st.caption("Paid in books (money)")
                    if xlsx.is_file():
                        import settled_mark as _settled_mark_row

                        _settled_tag = _settled_mark_row.tag_for_job_file(xlsx)
                        if _settled_tag:
                            st.caption(_settled_tag)
                    st.caption(when_txt)
                    lead = rec.get("lead_source")
                    if lead:
                        st.caption(f"Lead: {lead}")
                    if canon == "lost" and rec.get("lost_reason"):
                        st.caption(f"Didn't get: {rec['lost_reason']}")
                    if canon == "won" and (rec.get("accepted_on") or rec.get("accepted_by")):
                        st.caption(
                            "Accepted "
                            + " · ".join(
                                str(rec.get(k) or "")
                                for k in ("accepted_on", "accepted_how", "accepted_by")
                                if rec.get(k)
                            )
                        )
                    if rec.get("lead_stub"):
                        st.caption("Lead only — no estimate yet")
                    elif pdf_ready:
                        st.caption(f"PDF ready: {Path(pdf_ready).name}")
                    if not rec.get("lead_stub") and not mailto:
                        st.caption("Add email on Estimator")
                with info_r:
                    st.markdown(
                        f"<span class='et-nowrap'>{_html.escape(total_txt)}</span>",
                        unsafe_allow_html=True,
                    )
                    if co_caption:
                        st.markdown(
                            f"<span class='et-nowrap'>{_html.escape(co_caption)}</span>",
                            unsafe_allow_html=True,
                        )
                    cost_card = _job_cost_card(xlsx) if xlsx.is_file() else None
                    realized = None if not cost_card else cost_card.get("realized_day_rate")
                    if realized is not None:
                        rate_txt = f"Day rate {_fmt_cost_money(realized)}"
                    elif canon == "won":
                        rate_txt = "no work days"
                    else:
                        rate_txt = None
                    if rate_txt is not None:
                        st.markdown(
                            f"<span class='et-nowrap'>{_html.escape(rate_txt)}</span>",
                            unsafe_allow_html=True,
                        )
                if ON_IPHONE:
                    status_box, fu_box, open_box, mail_box, pdf_box = (
                        st.container() for _ in range(5)
                    )
                else:
                    status_box, fu_box, open_box, mail_box, pdf_box = st.columns(
                        [1.3, 1.4, 1, 1, 1.3]
                    )
                with status_box:
                    cur_label = label if label in status_ui else status_ui[0]
                    status_key = f"jobs_status_{row_key}"
                    st.selectbox(
                        "Status",
                        status_ui,
                        index=status_ui.index(cur_label),
                        key=status_key,
                        on_change=_on_list_status,
                        args=(str(xlsx), status_key),
                    )
                with fu_box:
                    #this was a typed YYYY-MM-DD box that took the date only on Enter, and on every redraw it
                    # wrote the box's old text back over the file (a date set elsewhere was cleared to ''). It is a
                    # date picker now: the date is saved once, when it is picked or cleared.
                    fu_key = f"jobs_fud_{row_key}"
                    seed_follow_up_picker(st.session_state, fu_key, fu)
                    st.date_input(
                        "Follow-up",
                        key=fu_key,
                        format="YYYY-MM-DD",
                        on_change=_on_follow_up_date,
                        args=(str(xlsx), fu_key),
                    )
                    _fu_error = st.session_state.pop(f"{fu_key}_error", None)
                    if _fu_error:
                        st.error(_fu_error)
                    if fu and _saved_estimates.is_follow_up_due(fu, today=today):
                        tag = "overdue" if _saved_estimates.is_follow_up_overdue(fu, today=today) else "due today"
                        st.caption(tag)
                with open_box:
                    if not rec.get("lead_stub"):
                        if ON_IPHONE:
                            if xlsx.is_file():
                                st.download_button(
                                    "Download",
                                    data=xlsx.read_bytes(),
                                    file_name=xlsx.name,
                                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                    key=f"jobs_open_{row_key}",
                                    width="stretch",
                                )
                                st.caption("Saves the spreadsheet on this phone.")
                            else:
                                st.caption("This file is on the shop computer.")
                        else:
                            st.button(
                                "Open",
                                key=f"jobs_open_{row_key}",
                                type="primary",
                                width="stretch",
                                on_click=_open_job_on_estimator,
                                args=(str(xlsx),),
                            )
                with mail_box:
                    if not rec.get("lead_stub"):
                        if mailto:
                            st.link_button("Email", mailto, width="stretch")
                        else:
                            st.button("Email", key=f"jobs_mail_dis_{row_key}", disabled=True, width="stretch")
                with pdf_box:
                    if pdf_hint and _pdf_folder_on_this_computer():
                        if st.button("Open PDF folder", key=f"jobs_pdfdir_{row_key}", width="stretch"):
                            _open_folder(pdf_hint)
                    elif pdf_hint:
                        st.caption(
                            "Open PDF folder works on the shop computer. On a phone, use Download."
                        )
                if st.button(
                    "Close job details" if job_details_open(st.session_state, row_key) else "Job details",
                    key=f"jobs_ops_toggle_{row_key}",
                ):
                    toggle_job_details(st.session_state, row_key)
                    st.rerun()
                run_job_panel(
                    st.session_state,
                    row_key,
                    lambda row_key=row_key, xlsx=xlsx: (
                        _render_job_ops_panel(xlsx, key_prefix=f"jobs_ops_{row_key}"),
                        None if ON_IPHONE else _render_job_purchase_orders(
                            xlsx, key_prefix=f"jobs_ops_{row_key}"
                        ),
                    ),
                )


def _render_jobs_page() -> None:
    """Month calendar + status tracker. Lab sandbox books only. No auto-email."""
    import pay_rules

    import job_costing as _job_costing
    import receipt_capture as _receipts

    shown_tab = jobs_tab_showing(st.session_state)
    _pay_memo = pay_rules.contract_total_once()
    _list_memo = _saved_estimates.remember_job_lists()
    _roll_memo = _job_costing.roll_up_once()
    _scan_memo = _receipts.remember_receipt_scans()
    _train_memo = _phone_view.training_records_once()
    _pay_memo.__enter__()
    _list_memo.__enter__()
    _roll_memo.__enter__()
    _scan_memo.__enter__()
    _train_memo.__enter__()
    try:
        import calendar as _cal

        ui_style.page_header("Jobs")
        from finance_start import finance_scope_note

        import lab_training

        if lab_training.training_board_on():
            st.caption(lab_training.TRAINING_NOTE)
        st.caption(finance_scope_note())
        import callbacks as _callbacks

        _callbacks.render_open()
        _show_gcal_notice()
        move_err = st.session_state.pop("jobs_move_error", "")
        if move_err:
            st.error(str(move_err))

        today = _date.today()
        if not st.session_state.get("_jobs_showing"):
            st.session_state["jobs_cal_year"] = today.year
            st.session_state["jobs_cal_month"] = today.month
            st.session_state["jobs_year_jump"] = today.year
            st.session_state.pop("jobs_day_filter", None)
            st.session_state["_jobs_showing"] = True
        if "jobs_cal_year" not in st.session_state:
            st.session_state.jobs_cal_year = today.year
        if "jobs_cal_month" not in st.session_state:
            st.session_state.jobs_cal_month = today.month

        for k, v in seed_jobs_filter_state(st.session_state).items():
            st.session_state[k] = v

        cy = int(st.session_state.jobs_cal_year)
        cm = int(st.session_state.jobs_cal_month)

        import invoice_only_jobs as _invoice_jobs

        invoice_on = _invoice_jobs.enabled()
        status_options = ["All", "Open", "Won", "Didn't get", "Closed"]
        if invoice_on:
            status_options.extend([_invoice_jobs.PAID, _invoice_jobs.NOT_FOUND])
        filt_map = {
            "All": "all",
            "Open": "open",
            "Won": "won",
            "Didn't get": "lost",
            "Closed": "closed",
        }
        lead_filter_opts = ["All leads"] + list(_saved_estimates.LEAD_SOURCES)
        if ON_IPHONE:
            status_pick = st.radio(
                "Status",
                status_options,
                horizontal=True,
                key="jobs_status_filter",
            )
            due_only = st.checkbox("Due follow-ups only", key="jobs_due_only")
            lead_pick = st.selectbox(
                "Lead source",
                lead_filter_opts,
                key="jobs_lead_filter",
            )
            search_q = st.text_input(
                "Search",
                placeholder="Customer or job",
                key="jobs_search",
            )
        else:
            with ui_style.desk_card(not ON_IPHONE, "jobs_filters"):
                filt_status, filt_due, filt_lead, filt_search = st.columns([2.8, 1.15, 1.25, 1.45])
                with filt_status:
                    status_pick = st.radio(
                        "Status",
                        status_options,
                        horizontal=True,
                        key="jobs_status_filter",
                    )
                with filt_due:
                    due_only = st.checkbox("Due follow-ups only", key="jobs_due_only")
                with filt_lead:
                    lead_pick = st.selectbox(
                        "Lead source",
                        lead_filter_opts,
                        key="jobs_lead_filter",
                    )
                with filt_search:
                    search_q = st.text_input(
                        "Search",
                        placeholder="Customer or job",
                        key="jobs_search",
                    )
        lead_filter = "" if lead_pick == "All leads" else lead_pick
        for k, v in persist_jobs_filter_state(st.session_state).items():
            st.session_state[k] = v

        # Month marks follow calendar dates, not last-activity month only.
        month_rows = lab_training.visible_jobs(_saved_estimates.calendar_rows(cy, cm))
        practice_jobs = _phone_view.training_job_records(today=today)
        if practice_jobs is not None:
            allowed = {_phone_view.screen_key(row) for row in practice_jobs}
            month_rows = [row for row in month_rows if _phone_view.screen_key(row) in allowed]
        activity_days: dict[int, int] = {}
        follow_days: set[int] = set()
        work_days: set[int] = set()
        day_jobs: dict[int, set[str]] = {}
        seen_work_dirs: set[str] = set()
        for r in month_rows:
            la = r.get("last_activity")
            if isinstance(la, datetime) and la.year == cy and la.month == cm:
                activity_days[la.day] = activity_days.get(la.day, 0) + 1
            fu = _saved_estimates.parse_follow_up_on(r.get("follow_up_on"))
            if fu and fu.year == cy and fu.month == cm:
                follow_days.add(fu.day)
            try:
                wdir = _job_ops.work_folder_from_xlsx(Path(r["xlsx"]))
                wkey = str(wdir)
                if wkey not in seen_work_dirs:
                    seen_work_dirs.add(wkey)
                    for wd in _job_ops.load_work_dates(wdir):
                        parsed_wd = _saved_estimates.parse_follow_up_on(wd)
                        if parsed_wd and parsed_wd.year == cy and parsed_wd.month == cm:
                            work_days.add(parsed_wd.day)
                            day_jobs.setdefault(parsed_wd.day, set()).add(wkey)
            except Exception:
                pass

        planned_days: set[int] = set()
        actual_by_xlsx: dict[str, list] = {}
        for r in month_rows:
            try:
                job_key = str(_job_ops.work_folder_from_xlsx(Path(r["xlsx"])))
            except Exception:
                job_key = str(r["xlsx"])
            for planned in _saved_estimates.planned_dates(r.get("start_on"), r.get("est_days")):
                if planned.year == cy and planned.month == cm:
                    planned_days.add(planned.day)
                    day_jobs.setdefault(planned.day, set()).add(job_key)
            try:
                wdir = _job_ops.work_folder_from_xlsx(Path(r["xlsx"]))
                actual_by_xlsx[str(r["xlsx"])] = _job_ops.load_work_dates(wdir)
            except Exception:
                actual_by_xlsx[str(r["xlsx"])] = []
        overlaps = _saved_estimates.planned_overlap_days(month_rows, year=cy, month=cm)
        overlap_days = {d.day for d in overlaps}

        day_filter = st.session_state.get("jobs_day_filter")
        year_span = False
        page_req = (
            _invoice_jobs.jobs_page_request(status_pick, search_q, day_filter)
            if invoice_on
            else None
        )
        on_day = None
        payment = ""
        if page_req and page_req["span"] == "year":
            year_span = True
            status_code = page_req["status"]
            payment = page_req["payment"]
        elif page_req and page_req["use_day"]:
            status_code = page_req["status"]
            on_day = _date(cy, cm, int(day_filter))
        elif day_filter:
            status_code = filt_map.get(status_pick, "all")
            on_day = _date(cy, cm, int(day_filter))
        else:
            status_code = page_req["status"] if page_req else filt_map.get(status_pick, "all")
        training_rows = _phone_view.training_desk_rows(
            status=status_code,
            due=bool(due_only),
            search=search_q,
            lead_source=lead_filter,
            on_day=on_day,
            payment=payment,
            today=today,
        )

        if training_rows is not None:
            rows = training_rows
            if on_day is not None:
                st.caption(f"{on_day.strftime('%b')} {on_day.day}")
        elif page_req and page_req["use_day"]:
            rows = _saved_estimates.jobs_for_day(
                cy,
                cm,
                int(day_filter),
                status=page_req["status"],
                due=due_only,
                search=search_q,
                lead_source=lead_filter,
            )
            shown = _date(cy, cm, int(day_filter))
            st.caption(f"{shown.strftime('%b')} {shown.day}")
        elif page_req and page_req["span"] == "year":
            year_span = True
            rows = _saved_estimates.list_jobs(
                year=cy,
                status=page_req["status"],
                due=due_only,
                search=search_q,
                lead_source=lead_filter,
            )
            if page_req["payment"]:
                rows = _invoice_jobs.filter_payment(rows, page_req["payment"])
        elif page_req and page_req["add_year_invoices"]:
            rows = _saved_estimates.list_jobs(
                year=cy,
                month=cm,
                status=page_req["status"],
                due=due_only,
                search=search_q,
                lead_source=lead_filter,
            )
            wider = _saved_estimates.list_jobs(
                year=cy,
                status=page_req["status"],
                due=due_only,
                search="",
                lead_source=lead_filter,
            )
            rows = _invoice_jobs.with_year_invoices(rows, wider)
        elif day_filter:
            rows = _saved_estimates.jobs_for_day(
                cy,
                cm,
                int(day_filter),
                status=filt_map.get(status_pick, "all"),
                due=due_only,
                search=search_q,
                lead_source=lead_filter,
            )
            shown = _date(cy, cm, int(day_filter))
            st.caption(f"{shown.strftime('%b')} {shown.day}")
        else:
            rows = _saved_estimates.list_jobs(
                year=cy,
                month=cm,
                status=filt_map.get(status_pick, "all"),
                due=due_only,
                search=search_q,
                lead_source=lead_filter,
            )
        if training_rows is None:
            rows = lab_training.visible_jobs(rows)
        st.button(
            "Open follow-ups",
            key="jobs_open_followups",
            on_click=_pick_office,
            args=("Follow-ups",),
        )
        due_rows = lab_training.visible_jobs(_saved_estimates.list_jobs(
            due=True,
            status=filt_map.get(status_pick, "all"),
            lead_source=lead_filter,
        ))
        overdue_n = sum(
            1
            for r in due_rows
            if _saved_estimates.is_follow_up_overdue(r.get("follow_up_on"), today=today)
        )
        # Phone keeps "More". Desk: collapsed Follow-ups with the overdue count ( Jobs).
        followups_label = "More" if ON_IPHONE else jobs_followups_title(overdue_n)
        #keyed + on_change="rerun" keeps the expander open across reruns, and
        # carrying its open state across label changes keeps it open when the overdue count changes.
        if st.session_state.get("_jobs_followups_open_label") != followups_label:
            st.session_state["_jobs_followups_open_label"] = followups_label
            if "_jobs_followups_open_kept" in st.session_state:
                st.session_state["jobs_followups_open"] = bool(st.session_state["_jobs_followups_open_kept"])
        with st.expander(followups_label, expanded=False, key="jobs_followups_open", on_change="rerun"):
            st.session_state["_jobs_followups_open_kept"] = bool(st.session_state.get("jobs_followups_open"))
            if due_rows:
                today_n = len(due_rows) - overdue_n
                bits = []
                if overdue_n:
                    bits.append(f"{overdue_n} overdue")
                if today_n:
                    bits.append(f"{today_n} due today")
                if bits:
                    st.warning("Follow-up: " + ", ".join(bits) + ".")
            if _followups.drafts_enabled():
                _render_followups_panel()

        if ON_IPHONE:
            _render_stuck_panel()
        else:
            _render_stuck_panel(desk=True)

        def _draw_jobs_month():
            years = _saved_estimates.available_job_years()
            this_year = str(today.year)
            if this_year not in years:
                years = [this_year] + years
            year_opts = sorted({int(y) for y in years if str(y).isdigit()} | {today.year, int(st.session_state.jobs_cal_year)}, reverse=True)
            jump_col, _spacer = st.columns([1, 3])
            with jump_col:
                st.selectbox(
                    "Jump year",
                    options=year_opts,
                    index=year_opts.index(st.session_state.jobs_cal_year)
                    if st.session_state.jobs_cal_year in year_opts
                    else 0,
                    key="jobs_year_jump",
                    on_change=_apply_jobs_year_jump,
                )
            prev_c, title_c, next_c = st.columns([1, 3, 1])
            with prev_c:
                st.button(
                    "←",
                    key="jobs_month_prev",
                    width="stretch",
                    on_click=_shift_jobs_month,
                    args=(-1,),
                )
            with title_c:
                st.markdown(
                    f"<h3 style='text-align:center;margin:0.35rem 0'>{_cal.month_name[cm]} {cy}</h3>",
                    unsafe_allow_html=True,
                )
            with next_c:
                st.button(
                    "→",
                    key="jobs_month_next",
                    width="stretch",
                    on_click=_shift_jobs_month,
                    args=(1,),
                )
            st.caption("● activity · ○ follow-up · ■ crew · ▲ planned · ! overlap · ×2 = two+ on site")
            dow = st.columns(7)
            for i, name in enumerate(["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"]):
                dow[i].markdown(f"<div style='text-align:center;opacity:0.7'>{name}</div>", unsafe_allow_html=True)
            for week in _cal.Calendar(firstweekday=0).monthdayscalendar(cy, cm):
                cols = st.columns(7)
                for i, day in enumerate(week):
                    with cols[i]:
                        if day == 0:
                            st.write("")
                            continue
                        marks = []
                        if day in activity_days:
                            marks.append("●")
                        if day in follow_days:
                            marks.append("○")
                        if day in work_days:
                            marks.append("■")
                        if day in planned_days:
                            marks.append("▲")
                        if day in overlap_days:
                            marks.append("!")
                        label = calendar_day_label(day, marks, len(day_jobs.get(day, ())))
                        is_sel = day_filter == day
                        cal_key = (
                            f"jobs_caltoday_{cy}_{cm}_{day}"
                            if (cy, cm, day) == (today.year, today.month, today.day)
                            else f"jobs_cal_{cy}_{cm}_{day}"
                        )
                        if st.button(
                            label,
                            key=cal_key,
                            type="primary" if is_sel else "secondary",
                            width="stretch",
                        ):
                            if is_sel:
                                st.session_state.pop("jobs_day_filter", None)
                            else:
                                st.session_state.jobs_day_filter = day
                            st.rerun()
            if day_filter:
                shown_day = _date(cy, cm, int(day_filter))
                why_lines = jobs_day_why_marked(
                    int(day_filter),
                    activity_days=activity_days,
                    follow_days=follow_days,
                    work_days=work_days,
                    planned_days=planned_days,
                    overlap_days=overlap_days,
                    day_jobs=day_jobs,
                )

                def _panel_label(rec: dict) -> str:
                    who = (
                        rec.get("customer_name")
                        or rec.get("last_name")
                        or rec.get("job_key")
                        or "Job"
                    )
                    work = rec.get("work") or rec.get("job") or "—"
                    return f"{who} · {work}"

                with st.container(border=True, key="jobs_day_panel"):
                    ui_style.section_label(f"{shown_day.strftime('%b')} {shown_day.day}")
                    if why_lines:
                        st.caption(" · ".join(why_lines).replace("$", r"\$"))
                    if rows:
                        for rec in rows:
                            stage_name = _saved_estimates.display_stage_label(
                                _saved_estimates.stage_from_snapshot(rec),
                                status=rec.get("status"),
                            )
                            st.write(
                                f"{_panel_label(rec)} · {stage_name}".replace("$", r"\$")
                            )
                        if len(rows) == 1:
                            picked = rows[0]
                        else:
                            choice = st.radio(
                                "Job on this day",
                                list(range(len(rows))),
                                format_func=lambda i: _panel_label(rows[i]),
                                key=f"jobs_day_panel_pick_{cy}_{cm}_{int(day_filter)}",
                            )
                            picked = rows[int(choice)]
                        st.button(
                            "Show in List",
                            key="jobs_day_open_job",
                            on_click=_jobs_open_job_in_list,
                        )
                        raw_xlsx = picked.get("xlsx")
                        xlsx_path = Path(raw_xlsx) if raw_xlsx else None
                        if picked.get("invoice_only"):
                            status = str(picked.get("payment_status") or "")
                            if status:
                                st.caption(status)
                            if picked.get("date_from_mtime"):
                                import invoice_only_jobs

                                st.caption(invoice_only_jobs.FILE_DATE)
                            if xlsx_path is not None:
                                import settled_mark as _day_settled

                                _day_settled.render_job_mark(
                                    _job_ops.work_folder_from_xlsx(xlsx_path),
                                    key_prefix="jobs_day_settle",
                                )
                        elif picked.get("lead_stub") or xlsx_path is None or not xlsx_path.is_file():
                            st.caption("Lead only. No estimate file.")
                        else:
                            st.caption("Work days and the plan are on this job in the List.")
                    else:
                        st.caption(
                            jobs_empty_text(
                                year=cy,
                                month=cm,
                                day=int(day_filter),
                                status=status_pick,
                                due_only=due_only,
                                lead=lead_filter,
                                search=search_q,
                            ).replace("$", r"\$")
                        )
                    if ON_IPHONE and day_filter:
                        st.button(
                            "Open in List",
                            key="jobs_day_open_list",
                            on_click=_jobs_open_day_in_list,
                        )
            if day_filter:
                if st.button("Clear day filter", key="jobs_clear_day"):
                    st.session_state.pop("jobs_day_filter", None)
                    st.rerun()
            if overlaps:
                for day in sorted(overlaps):
                    names = " and ".join(overlaps[day])
                    st.warning(f"{_cal.month_name[cm]} {day.day}: {names} are both planned.")
            cap = _saved_estimates.month_capacity(cy, cm)
            from money import money as _money

            if cap.get("rate") is None:
                rate_txt = "Planned day rate —"
            else:
                rate_txt = (
                    f"Planned day rate {_fmt_cost_money(_money(cap['rate']))} vs "
                    f"{_fmt_cost_money(_money(DAY_RATE))} target"
                )
            cap_line = (
                f"Crew ■ {len(work_days)} · Planned ▲ {len(planned_days)} · "
                f"Booked {cap['booked_days']} of {cap['working_days']} working days (Mon–Sat). "
                f"{rate_txt}."
            )
            if cap.get("skipped"):
                cap_line += f" ({cap['skipped']} won jobs skipped: no contract or days)"
            # Streamlit captions are Markdown. A bare $ starts math and hides the sign.
            st.caption(cap_line.replace("$", r"\$"))
            if cap.get("rate") is not None:
                st.caption("Contract ÷ estimated days for won jobs planned this month.")
            month_cal = _saved_estimates.month_ics(month_rows, cy, cm, actual_by_xlsx)
            st.download_button(
                "Download this month (.ics)",
                data=month_cal,
                file_name=f"jobs-{cy}-{cm:02d}.ics",
                mime="text/calendar",
                key=f"jobs_month_ics_{cy}_{cm}",
            )
            if _gcal_ready():
                if st.button("Sync month", key=f"jobs_month_gcal_sync_{cy}_{cm}"):
                    try:
                        import gcal_jobs_sync as _gcal

                        _gcal_show(_gcal.sync_month_to_google(month_rows, cy, cm, actual_by_xlsx))
                    except Exception:
                        st.warning("Google Calendar sync failed.")
                st.caption("Sends this month's planned days and crew days to the Jobs calendar.")
            else:
                st.caption("Google Calendar is not connected. Sync month stays off until it is.")
            agenda = _saved_estimates.month_agenda_lines(month_rows, cy, cm, actual_by_xlsx)
            with st.expander("Agenda", expanded=not ON_IPHONE):
                if agenda:
                    for line in agenda:
                        st.write(line)
                else:
                    st.caption("No planned or crew days this month.")

        tab_pipe, tab_list, tab_month = st.tabs(
            ["Pipeline", "List", "Month"],
            key="jobs_tabs",
            default="List",
            on_change="rerun",
        )
        with tab_pipe:
            if shown_tab == "Pipeline":
                _render_pipeline_board(rows, today=today)
        with tab_list:
            if shown_tab != "List":
                pass
            else:
                with ui_style.desk_card(not ON_IPHONE, "jobs_list"):
                    _render_invoice_skipped()
                    _render_jobs_list(
                        rows,
                        cy=cy,
                        cm=cm,
                        today=today,
                        status=status_pick,
                        due_only=bool(due_only),
                        lead=lead_filter,
                        search=search_q,
                        day=None if year_span else (int(day_filter) if day_filter else None),
                        year_span=year_span,
                        training=training_rows is not None and on_day is None,
                    )
        with tab_month:
            if shown_tab == "Month":
                with ui_style.desk_card(not ON_IPHONE, "jobs_month"):
                    _draw_jobs_month()

        st.divider()
        with ui_style.desk_card(not ON_IPHONE, "jobs_purchase_orders"):
            st.subheader("Recent purchase orders")
            if not ON_IPHONE:
                st.caption("All jobs, newest first. One job's POs are in its Job details.")
            try:
                import purchase_order as _po

                po_rows = _po.list_recent_pos(limit=12)
            except Exception:
                po_rows = []
            if not po_rows:
                st.info("No purchase orders yet.")
            else:
                for prow in po_rows:
                    num = prow.get("number")
                    sub_txt = _po.format_subtotal(prow.get("subtotal"))
                    xp = str(prow.get("xlsx_path") or "")
                    c1, c2, c3 = st.columns([2.2, 2.4, 1.2])
                    with c1:
                        st.markdown(f"**PO #{num}**")
                        st.caption(str(prow.get("date") or ""))
                    with c2:
                        st.write(f"{prow.get('job_key') or '—'} / {prow.get('work') or '—'}")
                        st.caption(f"{sub_txt} · {prow.get('line_count') or 0} lines")
                    with c3:
                        if xp and Path(xp).is_file() and st.button("Open", key=f"jobs_po_open_{num}"):
                            _open_path(xp)
    finally:
        _train_memo.__exit__(None, None, None)
        _scan_memo.__exit__(None, None, None)
        _roll_memo.__exit__(None, None, None)
        _list_memo.__exit__(None, None, None)
        _pay_memo.__exit__(None, None, None)


_PAY_KIND_CHOICES = (
    ("invoice", "Pay this invoice"),
    ("deposit", "Payment"),
    ("service", "Service"),
    ("extra", "Extra work"),
    ("change", "Change order"),
)


def _pay_customer_names() -> dict:
    """Customer names for the invoice picker. A miss still groups one job key."""
    import pay_rules

    names: dict = {}
    try:
        choices = _invoice_job_choices()
    except Exception:
        return names
    for choice in choices:
        if not isinstance(choice, dict):
            continue
        name = str(choice.get("name") or "").strip()
        if not name:
            continue
        names[pay_rules.screen_key(choice.get("job_key"), choice.get("work"), choice.get("year"))] = name
    return names


def _pay_choice(row: dict, book_rows: list, names: dict, *, key_prefix: str) -> tuple[str, str, str, str, str]:
    """Kind, invoice number, and the contract the payment is filed on.

 Pay this invoice uses the picked number. Payment, service, extra, and
 change use the picked contract and do not send that number as the target.
 """
    import pay_rules

    state = pay_rules.picker_state(
        book_rows,
        anchors=[(row.get("job_key"), row.get("work"), str(row.get("date") or "")[:4])],
        names=names,
    )
    by_label: dict[str, dict] = {}
    labels: list[str] = []
    for item in state["invoices"]:
        label = pay_rules.picker_option_text(item)
        if label in by_label:
            label = f"{label} · {item['number']}"
        labels.append(label)
        by_label[label] = item
    if not labels:
        labels = ["(No open invoice)"]
    default = labels[0]
    prepick = str(state.get("prepick") or "")
    for label, item in by_label.items():
        if prepick and str(item.get("number") or "") == prepick:
            default = label
            break
    pick_key = f"{key_prefix}_pick"
    if st.session_state.get(pick_key) not in labels:
        st.session_state[pick_key] = default
    choice = st.selectbox("Invoice", labels, key=pick_key)
    kind_labels = [label for _code, label in _PAY_KIND_CHOICES]
    kind_key = f"{key_prefix}_kind"
    if st.session_state.get(kind_key) not in kind_labels:
        st.session_state[kind_key] = "Pay this invoice"
    kind_label = st.selectbox("Kind", kind_labels, key=kind_key)
    kind = {label: code for code, label in _PAY_KIND_CHOICES}[kind_label]
    item = by_label.get(choice) or {}
    if item:
        job_key = str(item.get("job_key") or row.get("job_key") or "")
        work_name = str(item.get("work") or row.get("work") or "")
        year = str(item.get("year") or str(row.get("date") or "")[:4])
        number = str(item.get("number") or "")
    else:
        job_key = str(row.get("job_key") or "")
        work_name = str(row.get("work") or "")
        year = str(row.get("date") or "")[:4]
        number = ""
    if kind != "invoice":
        number = ""
    return kind, number, job_key, work_name, year


def _render_invoice_pay_link(
    row: dict,
    num: int,
    rid: str,
    real_number: bool,
    book_rows: list | None = None,
    names: dict | None = None,
) -> None:
    """Create pay link, or show the links already saved on this invoice."""
    import stripe_pay

    card_url, ach_url = stripe_pay.pay_urls_for_display(row)
    for _attempt_line in stripe_pay.attempt_log_lines(row):
        st.caption(_attempt_line)
    void = str(row.get("status") or "").casefold() == "void"
    if void and (
        stripe_pay.mode_value(row, "pay_link_card")
        or stripe_pay.mode_value(row, "pay_link_ach")
        or stripe_pay.links_still_on_note(row)
    ):
        st.caption("Pay links stay hidden on a void invoice.")
        if real_number and st.button("Turn pay links off", key=f"inv_links_off_{rid}", width="stretch"):
            try:
                turned = stripe_pay.retry_turn_off_links(num)
            except stripe_pay.PayLinkError as exc:
                st.error(str(exc))
            else:
                if turned.get("message"):
                    st.error(str(turned["message"]))
                st.rerun()
        return
    if card_url or ach_url:
        st.caption(stripe_pay.CREDIT_CARD_FEE_DISCLAIMER)
        if card_url:
            st.caption("Card link — the credit card fee is on that page, before they pay.")
            st.code(card_url, language=None)
        if ach_url:
            st.caption("Bank link — ACH, no fee.")
            st.code(ach_url, language=None)
    status = stripe_pay.pay_links_status()
    open_invoice = str(row.get("status") or "").casefold() == "open"
    if not real_number or not open_invoice or not status["enabled"]:
        return
    import pay_rules

    link_kind, link_number, link_job, link_work, link_year = _pay_choice(
        row,
        list(book_rows or []),
        names or {},
        key_prefix=f"inv_link_{rid}",
    )
    link_amount = None
    if link_kind != "invoice":
        link_amount = st.number_input(
            "Amount",
            min_value=0.0,
            value=0.0,
            step=25.0,
            key=f"inv_link_amt_{rid}",
        )
    if st.button("Create pay link", key=f"inv_paylink_{rid}", width="stretch"):
        created = False
        made_row = None
        try:
            if link_kind == "invoice":
                target_no = int(link_number or num)
                target_row = next(
                    (item for item in (book_rows or []) if int(item.get("number") or 0) == target_no),
                    row if target_no == num else None,
                )
                balance = _ib.remaining_balance(target_row if isinstance(target_row, dict) else row)
                made_row, _created = pay_rules.resolve_card_invoice(
                    root=books_root(require=True),
                    amount=balance,
                    job_key=link_job or str(row.get("job_key") or ""),
                    work=link_work or str(row.get("work") or ""),
                    year=link_year or str(row.get("date") or "")[:4],
                    invoice_number=str(target_no),
                    customer_names=names or {},
                    source="desk",
                )
                made = stripe_pay.create_pay_links(
                    int(made_row["number"]),
                    root=books_root(require=True),
                )
            else:
                if link_amount is None or float(link_amount) <= 0:
                    raise pay_rules.PayRulesError("Enter the amount for this pay link.")
                made_row, created = pay_rules.resolve_card_invoice(
                    root=books_root(require=True),
                    amount=link_amount,
                    job_key=link_job or str(row.get("job_key") or ""),
                    work=link_work or str(row.get("work") or ""),
                    year=link_year or str(row.get("date") or "")[:4],
                    invoice_type_name=link_kind,
                    customer_names=names or {},
                    source="desk",
                )
                made = stripe_pay.create_pay_links(
                    int(made_row["number"]),
                    root=books_root(require=True),
                    amount=None if created else link_amount,
                )
        except pay_rules.PayRulesError as exc:
            st.error(str(exc))
        except stripe_pay.PayLinkError as exc:
            if isinstance(made_row, dict):
                pay_rules.void_failed_card_invoice(
                    int(made_row["number"]),
                    root=books_root(require=True),
                    created=bool(created),
                )
            st.error(str(exc))
            try:
                _fresh_rows = _ib.read_book(root=books_root(require=False)).get("rows") or []
                _fresh_no = int(made_row["number"]) if isinstance(made_row, dict) else int(num)
                _fresh = next(
                    (item for item in _fresh_rows if int(item.get("number") or 0) == _fresh_no),
                    None,
                )
            except Exception:
                _fresh = None
            if isinstance(_fresh, dict):
                for _attempt_line in stripe_pay.attempt_log_lines(_fresh):
                    st.caption(_attempt_line)
        except JobBooksError as exc:
            st.error(str(exc))
        else:
            if made.get("message"):
                st.warning(str(made["message"]))
            st.success("Pay links saved on this invoice. Copy the one to send.")
            st.rerun()


def _open_followups_page() -> None:
    """Leave Invoices for the follow-up drafts. Does not send anything."""
    st.session_state["sidebar_page"] = "Follow-ups"


def _render_overdue_invoices(rows: list) -> None:
    """Open invoices past 30 days, oldest first, with any reminder draft already waiting.

 Nothing here emails, texts, or charges a card.
 """
    import followups as _followups
    import invoice_book as _ib

    overdue = _ib.overdue_rows(rows)
    st.markdown("**Overdue**")
    st.caption(
        "Open invoices 30 days or older, oldest first. "
        "The year and status filters above do not change this list. "
        "You send any reminder yourself."
    )
    if not overdue:
        st.caption("No overdue invoices.")
        return
    drafts: list = []
    drafts_on = _followups.drafts_enabled()
    if not drafts_on:
        st.caption("Follow-up drafts are off.")
    if drafts_on:
        try:
            drafts = _followups.due_followups()
        except Exception:
            st.caption("Reminder drafts could not be loaded.")
            drafts = []
    age_label = {"30": "30", "60": "60", "90": "90+"}
    for row in overdue:
        try:
            parsed_number = _ib.parse_invoice_number(row.get("number"))
        except Exception:
            parsed_number = None
        if parsed_number is None:
            num = 0
            real_number = False
        elif parsed_number.series == "test":
            num = parsed_number.display
            real_number = True
        else:
            num = parsed_number.n
            real_number = True
        label = f"#{num}" if real_number else "Practice"
        bucket = _ib.aging_bucket(row, rows=rows)
        age = age_label.get(bucket, bucket)
        bal = _ib.remaining_balance(row)
        bal_txt = f"${bal:,.2f}" if isinstance(bal, (int, float)) else ""
        st.markdown(f"**{label}**")
        st.caption(f"{row.get('date') or ''} · age {age} · balance {bal_txt}".strip())
        where = " / ".join(
            part
            for part in (
                str(row.get("job_key") or "").strip(),
                str(row.get("work") or "").strip(),
            )
            if part
        )
        if where:
            st.caption(where)
        if not drafts_on:
            continue
        matches = _followups.invoice_drafts(drafts, num)
        if not matches:
            st.caption("No reminder draft is waiting.")
            continue
        for item in matches:
            draft_id = str(item.get("id") or num)
            st.caption(str(item.get("subject") or "Reminder"))
            st.text(str(item.get("message") or ""))
            _copy_text_button(
                str(item.get("message") or ""),
                key=f"overdue_copy_{num}_{draft_id}",
                label="Copy reminder",
            )
            if item.get("card_link_needs_action"):
                st.caption(
                    "The card link is missing or expired. "
                    "Open Follow-ups if you want a new one. Nothing is charged from here."
                )
        st.button(
            "Open Follow-ups",
            key=f"overdue_followups_{num}",
            on_click=_open_followups_page,
            width="stretch",
        )
        st.caption("This is a draft. You send it yourself.")


def _render_check_pickup(row: dict, num: int, rid: str, real_number: bool) -> None:
    """Check-pickup reminder on this invoice card. Not a payment.

 Desk Invoices only. Add and edit while the invoice still has a balance.
 Cancel drops the reminder with no payment. A check payment clears it
 in the invoice book; this screen does not post GnuCash.
 """
    import invoice_book as _ib

    if not real_number:
        return
    pickup = _ib.check_pickup(row)
    bal = _ib.remaining_balance(row)
    owed = bal is not None and bal > 0
    if not owed and not pickup:
        return
    with st.expander("Check pickup", expanded=bool(pickup)):
        if owed:
            st.caption(
                "A reminder to go collect a check. "
                "Planned date is required, like 2026-11-03. Who and where are optional. "
                "Saving this does not record a payment."
            )
            date_key = f"inv_pickup_date_{rid}"
            who_key = f"inv_pickup_who_{rid}"
            where_key = f"inv_pickup_where_{rid}"
            if date_key not in st.session_state:
                st.session_state[date_key] = str((pickup or {}).get("date") or "")
            if who_key not in st.session_state:
                st.session_state[who_key] = str((pickup or {}).get("who") or "")
            if where_key not in st.session_state:
                st.session_state[where_key] = str((pickup or {}).get("where") or "")
            st.text_input("Planned date", key=date_key, placeholder="2026-11-03")
            st.text_input(
                "Who",
                key=who_key,
                placeholder="Optional",
                max_chars=_ib.CHECK_PICKUP_TEXT_MAX,
            )
            st.text_input(
                "Where",
                key=where_key,
                placeholder="Optional",
                max_chars=_ib.CHECK_PICKUP_TEXT_MAX,
            )
            if st.button("Save check pickup", key=f"inv_pickup_save_{rid}"):
                try:
                    _ib.set_check_pickup(
                        num,
                        planned_date=st.session_state.get(date_key) or "",
                        who=st.session_state.get(who_key) or "",
                        where=st.session_state.get(where_key) or "",
                    )
                except JobBooksError as exc:
                    st.error(str(exc))
                else:
                    st.rerun()
        else:
            st.caption(
                "This invoice is paid. Cancel drops the check pickup. "
                "It does not change the payment."
            )
        if pickup and st.button("Cancel check pickup", key=f"inv_pickup_cancel_{rid}"):
            try:
                _ib.cancel_check_pickup(num)
            except JobBooksError as exc:
                st.error(str(exc))
            else:
                for key in (
                    f"inv_pickup_date_{rid}",
                    f"inv_pickup_who_{rid}",
                    f"inv_pickup_where_{rid}",
                ):
                    st.session_state.pop(key, None)
                st.rerun()


def _clear_hidden_invoice_seed() -> None:
    """Drop a job the training board is not allowed to show. Does not write the book."""
    for key in (
        "inv_new_name",
        "inv_new_addr",
        "inv_new_job",
        "inv_new_key",
        "inv_new_work",
        "inv_new_notes",
        "inv_new_customer_notes",
        "inv_picked_key",
        "inv_picked_last",
        "inv_picked_work",
        "inv_picked_xlsx",
        "inv_picked_notes",
    ):
        if key in st.session_state:
            st.session_state[key] = ""
    st.session_state["inv_picked_lines"] = []


def _draft_invoice_on_training_board() -> bool:
    """True when the open draft may be drawn. Training off always draws it."""
    import lab_training

    if not lab_training.training_board_on():
        return True
    raw = str(st.session_state.get("draft_estimate_path") or "").strip()
    if not raw:
        return True
    try:
        import draft_invoice

        pre = draft_invoice.prefill_from_estimate(raw)
    except Exception:
        return False
    return isinstance(pre, dict) and lab_training.row_on_training_board(pre)


def _invoice_payment(invoice: dict, payment_id: str):
    key = str(payment_id or "")
    for entry in invoice.get("payments") or []:
        if isinstance(entry, dict) and str(entry.get("payment_id") or "") == key:
            return entry
    return None


def _post_invoice_payment_change(invoice: dict, *, before, after) -> str:
    """GnuCash posting is not included in this demo. The invoice save stays in place."""
    return ""


def _invoice_line_ids() -> list:
    return list(st.session_state.get("inv_line_ids") or [])


def _add_invoice_line() -> None:
    """Add line button. Each row keeps its own id so Remove takes out that row only."""
    ids = _invoice_line_ids()
    nxt = int(st.session_state.get("inv_line_next") or 0) + 1
    st.session_state["inv_line_next"] = nxt
    st.session_state["inv_line_ids"] = ids + [nxt]


def _remove_invoice_line(row_id: int) -> None:
    st.session_state["inv_line_ids"] = [i for i in _invoice_line_ids() if i != row_id]
    for name in ("desc", "qty", "price"):
        st.session_state.pop(f"inv_line_{name}_{row_id}", None)


def _invoice_typed_rows() -> list[dict]:
    """The line editor rows as typed, in order."""
    return [
        {
            "description": st.session_state.get(f"inv_line_desc_{row_id}"),
            "quantity": st.session_state.get(f"inv_line_qty_{row_id}"),
            "unit_price": st.session_state.get(f"inv_line_price_{row_id}"),
        }
        for row_id in _invoice_line_ids()
    ]


def _render_invoice_line_editor() -> None:
    """Money > New invoice line items: description, qty, unit price, line total.

 Add line adds a row. Remove takes that row out. Blank rows are ignored on save. The job words print as the
 Job: block above these lines (4e2d63ae), and the invoice amount is the sum of the lines.
 """
    import invoice_lines

    st.caption(
        "Optional. Each line prints on the invoice under the job words. "
        "With lines, the invoice amount is the sum of the lines."
    )
    for row_id in _invoice_line_ids():
        if ON_IPHONE:
            st.text_input("Description", key=f"inv_line_desc_{row_id}")
            qc, pc = st.columns(2)
            with qc:
                st.number_input("Qty", min_value=0.0, step=1.0, value=1.0, key=f"inv_line_qty_{row_id}")
            with pc:
                st.number_input("Unit price", step=5.0, value=0.0, key=f"inv_line_price_{row_id}")
            tc, rc = st.columns(2)
        else:
            dc, qc, pc, tc, rc = st.columns([5, 1.3, 1.7, 1.5, 1.2])
            with dc:
                st.text_input("Description", key=f"inv_line_desc_{row_id}")
            with qc:
                st.number_input("Qty", min_value=0.0, step=1.0, value=1.0, key=f"inv_line_qty_{row_id}")
            with pc:
                st.number_input("Unit price", step=5.0, value=0.0, key=f"inv_line_price_{row_id}")
        one, _warn = invoice_lines.clean_invoice_lines(
            [
                {
                    "description": st.session_state.get(f"inv_line_desc_{row_id}") or "line",
                    "quantity": st.session_state.get(f"inv_line_qty_{row_id}"),
                    "unit_price": st.session_state.get(f"inv_line_price_{row_id}"),
                }
            ]
        )
        with tc:
            st.caption("Line total")
            if one:
                st.markdown(f"**${one[0]['total']:,.2f}**")
        with rc:
            st.button(
                "Remove",
                key=f"inv_line_rm_{row_id}",
                on_click=_remove_invoice_line,
                args=(row_id,),
                width="stretch",
            )
    st.button("Add line", key="inv_line_add", on_click=_add_invoice_line)
    lines, warnings = invoice_lines.clean_invoice_lines(_invoice_typed_rows())
    for text in warnings:
        st.warning(text)
    if lines:
        st.caption(f"Lines total: ${invoice_lines.lines_total(lines):,.2f}")


def _invoice_pdf_ready(row: dict, root: Path | None = None) -> str:
    """The invoice's stored PDF, only when that file is really there; else "". A relative stored
 path is resolved against ``root``, the books root the row comes from (the TEST books root for a T- row). Display
 only."""
    raw = str((row or {}).get("pdf_path") or "").strip()
    if not raw:
        return ""
    path = Path(raw)
    if not path.is_absolute() and root is not None:
        path = Path(root) / path
    return str(path) if path.is_file() else ""


NOTHING_OWED = "Nothing owed"


def _void_row(row: dict) -> bool:
    """ (Ed, Nov 22, 10:17 AM ET, display only): a void invoice shows no "PDF ready" badge."""
    import invoice_book as _ib

    return bool(_ib.status_read(row if isinstance(row, dict) else None)["void"])


def _nothing_owed(row: dict) -> bool:
    """ (Ed, Nov 21, 10:58 PM ET, option a, display only): an open invoice with a $N balance has nothing to
 collect. The desk shows "Nothing owed" and hides Paid and Record payment; Void stays. The book row is not
 changed (status stays as invoice_book has it)."""
    import invoice_book as _ib

    if str((row or {}).get("status") or "open").casefold() != "open":
        return False
    due = _ib.remaining_balance(row)
    if due is None:
        return False
    from money import money as _money

    left = _money(due)
    return left is not None and left <= 0


def _render_test_invoice_rows(
    *, status: str = "all", inv_type: str = "all", year: object = None, search: str = ""
) -> None:
    """: the TEST-only book's T- rows on desk Money > Invoices, labelled #T-n.

 Paid and Record payment write that TEST book and its close.txt under the TEST root
 (invoice_book.test_books_root). They never write the company invoice book, a real
 job folder, or GnuCash.
 """
    import invoice_book as _ib

    try:
        rows = _ib.list_test_root_rows(status=status, inv_type=inv_type, year=year, search=search)
    except JobBooksError as exc:
        st.error(str(exc))
        return
    if not rows:
        return
    import pay_rules
    from job_books import read_close_txt

    test_root = _ib.test_books_root()
    st.markdown("**TEST invoices**")
    st.caption(
        f"Practice book under {test_root}. Paid and Record payment here write only that TEST book "
        "and its close.txt. The company invoice book and GnuCash are not touched."
    )
    flash = str(st.session_state.pop("inv_tbook_flash", "") or "")
    if flash:
        st.success(flash)
    for row in rows:
        num = str(row.get("number") or "")
        rid = "tbook_" + num
        key = str(row.get("job_key") or "")
        work = str(row.get("work") or "")
        year_s = str(row.get("date") or "")[:4]
        status_now = str(row.get("status") or "open").casefold()
        amt = row.get("amount")
        try:
            amt_txt = f"${float(amt):,.2f}" if amt not in (None, "") else "no amount"
        except (TypeError, ValueError):
            amt_txt = "no amount"
        close_path = _ib.resolve_close_txt(key, work=work, year=year_s, root=test_root)
        close = read_close_txt(close_path) if close_path is not None else {}
        lines = _ib.status_lines(row, close_paid=str(close.get("paid") or "").strip(), rows=rows)
        with st.container(border=True):
            if ON_IPHONE:
                c1, c2, c3, c4 = [st.container() for _ in range(4)]
            else:
                c1, c2, c3, c4 = st.columns([1.4, 2.6, 1.8, 2.2])
            with c1:
                st.markdown(f"**#{num}**")
                st.caption(str(row.get("date") or ""))
            with c2:
                st.write(f"{key or 'no job'} / {work or 'no work folder'}")
                st.caption(str(row.get("type") or ""))
                if close:
                    st.caption(
                        "close.txt: status "
                        + (str(close.get("status") or "").strip() or "blank")
                        + " · billed "
                        + (str(close.get("billed") or "").strip() or "blank")
                        + " · paid "
                        + (str(close.get("paid") or "").strip() or "blank")
                        # (2026-11-18): remainder is the job net (billed − costs), not money still owed.
                        + " · remainder (billed − costs) "
                        + (str(close.get("remainder") or "").strip() or "blank")
                    )
                else:
                    st.caption("close.txt: none")
            nothing_owed = _nothing_owed(row)
            with c3:
                st.write(amt_txt)
                st.caption(lines["money"])
                if nothing_owed:
                    st.caption(NOTHING_OWED)                       #;: in place of "open"
                else:
                    st.caption(lines["status"])
            with c4:
                if status_now not in {"paid", "void"} and not nothing_owed and st.button(
                    "Paid", key=f"inv_paid_{rid}", width="stretch"
                ):
                    try:
                        _ib.mark_paid(num, root=test_root)
                    except JobBooksError as exc:
                        st.error(str(exc))
                    else:
                        st.session_state["inv_tbook_flash"] = f"TEST invoice #{num} marked paid."
                        st.rerun()
                if status_now != "void" and st.button("Void", key=f"inv_void_{rid}", width="stretch"):
                    # The TEST book row goes void and the TEST close.txt is recomputed from what is left.
                    # An invoice with a payment on it is not voided, the same as a company invoice.
                    paid_stop = _ib.paid_void_refusal(row)
                    if paid_stop:
                        st.error(paid_stop)
                    else:
                        try:
                            _ib.mark_void(num, root=test_root)
                        except JobBooksError as exc:
                            st.error(str(exc))
                        else:
                            st.session_state["inv_tbook_flash"] = f"TEST invoice #{num} voided."
                            st.rerun()
                xp = str(row.get("xlsx_path") or "")
                if xp and Path(xp).is_file() and st.button("Open", key=f"inv_open_{rid}", width="stretch"):
                    _open_path(xp)
                #the same line as the company list.: never on a void row.
                pdf_ready = "" if _void_row(row) else _invoice_pdf_ready(row, test_root)
                if pdf_ready:
                    st.caption(f"PDF ready: {Path(pdf_ready).name}")
            if status_now == "open" and not nothing_owed:
                with st.expander(f"Record payment #{num}", expanded=False):
                    pay_amt = st.number_input(
                        "This payment", min_value=0.0, value=0.0, step=25.0, key=f"inv_pay_amt_{rid}"
                    )
                    pay_day = st.text_input(
                        "Paid date", value=_date.today().isoformat(), key=f"inv_pay_date_{rid}"
                    )
                    pay_methods = list(_ib.PAYMENT_METHODS)
                    pay_method = st.selectbox(
                        "Method",
                        pay_methods,
                        index=pay_methods.index("check"),
                        key=f"inv_pay_method_{rid}",
                        format_func=_ib.payment_method_label,
                    )
                    check_number = ""
                    if pay_method == "check":
                        check_number = st.text_input("Check number", key=f"inv_check_{rid}")
                    if st.button("Save payment", key=f"inv_pay_save_{rid}", width="stretch"):
                        try:
                            logged = pay_rules.apply_payment(
                                root=test_root,
                                amount=pay_amt,
                                method=pay_method,
                                kind="invoice",
                                job_key=key,
                                work=work,
                                year=year_s,
                                invoice_number=num,
                                customer_names={},
                                source="desk",
                                paid_date=pay_day,
                                check_number=check_number,
                            )
                        except (pay_rules.PayRulesError, JobBooksError) as exc:
                            st.error(str(exc))
                        else:
                            if logged.get("needs_confirm"):
                                st.error(
                                    "That payment is more than what is still open on this TEST invoice ($"
                                    + str(logged.get("amount_due") or "")
                                    + "). Nothing was saved."
                                )
                            else:
                                closed = bool((logged.get("auto_close") or {}).get("closed"))
                                st.session_state["inv_tbook_flash"] = (
                                    f"TEST invoice #{num} payment saved."
                                    + (" Its close.txt is now closed." if closed else "")
                                )
                                st.rerun()


def _render_invoices_page() -> None:
    """Company invoice book — list, filters, AR payments, mark paid/void.

 Paid, and Save payment when the invoice is paid in full, write that
 job's close.txt paid field. A warning shows when close.txt and the
 invoice book disagree. If the book saves and close.txt does not, the
 card shows an error that says what to fix.
 Check pickup is a reminder on an invoice that still has a balance.
 Saving or canceling it does not record a payment.
 """
    import stripe as _stripe

    import invoice_book as _ib
    import paid_one_place as _paid_one
    import stripe_pay as _stripe_pay

    ui_style.page_header("Invoices")
    import lab_training

    if lab_training.training_board_on():
        st.caption(lab_training.TRAINING_NOTE)
    _inv_flash = str(st.session_state.pop("inv_page_flash", "") or "")
    if _inv_flash:
        st.success(_inv_flash)
    _sandbox_invoice = st.session_state.get("inv_sandbox_notice")
    if isinstance(_sandbox_invoice, dict) and _sandbox_invoice.get("xlsx"):
        _show_sandbox_save(
            _sandbox_invoice.get("xlsx"),
            _sandbox_invoice.get("pdf") or None,
            button_key="inv_open_test_sandbox",
        )
    if _paid_one.enabled():
        _paid_root = books_root(require=False)
        if _paid_root is not None:
            try:
                _paid_one.ensure_empty_invoice_book(root=_paid_root)
            except JobBooksError as exc:
                st.error(str(exc))
    _pay_status = _stripe_pay.pay_links_status()
    if not _pay_status["enabled"]:
        st.caption(_plain_pay_reason(_pay_status["reason"]))
    _phone_attempts = _stripe_pay.recent_phone_attempt_lines()
    if _phone_attempts:
        st.caption("Phone pay link attempts")
        for _phone_line in _phone_attempts:
            st.caption(_phone_line)

    prefill = st.session_state.pop("inv_new_prefill", None) or {}
    if prefill:
        _seed_invoice_form(prefill)
    with st.expander("New invoice", expanded=bool(prefill) or bool(st.session_state.get("inv_picked_xlsx"))):
        st.markdown("**New invoice**")
        st.caption("Save new invoice files it on the job. Save draft only keeps a draft.")
        if "inv_new_mode" not in st.session_state:
            st.session_state["inv_new_mode"] = "From job / estimate board"
        mode = st.radio(
            "Source",
            ["From job / estimate board", "Standalone service call"],
            horizontal=True,
            key="inv_new_mode",
            on_change=_on_invoice_source_change,
        )
        from_job = "Standalone" not in mode
        choices = _invoice_job_choices()
        by_label = {row["label"]: row for row in choices}
        picked_label = str(st.session_state.get("inv_job_pick") or "")
        if from_job and picked_label and picked_label not in by_label and st.session_state.get("inv_picked_key"):
            extra = {
                "label": picked_label,
                "name": str(st.session_state.get("inv_new_name") or ""),
                "address": str(st.session_state.get("inv_new_addr") or ""),
                "job": str(st.session_state.get("inv_new_job") or ""),
                "amount": st.session_state.get("inv_new_amt") or 0,
                "job_key": str(st.session_state.get("inv_picked_key") or ""),
                "work": str(st.session_state.get("inv_picked_work") or ""),
                "year": st.session_state.get("inv_new_year") or _date.today().year,
                "last_name": str(st.session_state.get("inv_picked_last") or ""),
                "xlsx": str(st.session_state.get("inv_picked_xlsx") or ""),
                "lines": list(st.session_state.get("inv_picked_lines") or []),
                "customer_notes": str(st.session_state.get("inv_picked_notes") or ""),
            }
            by_label[picked_label] = extra
            choices = [extra] + choices
        choices = lab_training.visible_screen_rows(choices)
        by_label = {row["label"]: row for row in choices}
        st.session_state["_inv_job_by_label"] = by_label
        if from_job:
            labels = ["(Pick a job)"] + [row["label"] for row in choices]
            current_pick = st.session_state.get("inv_job_pick")
            if current_pick not in labels:
                if (
                    lab_training.training_board_on()
                    and current_pick
                    and current_pick != "(Pick a job)"
                ):
                    _clear_hidden_invoice_seed()
                st.session_state["inv_job_pick"] = "(Pick a job)"
            st.selectbox(
                "Job",
                labels,
                key="inv_job_pick",
                on_change=_on_invoice_job_pick,
            )
            st.caption("Picking a job fills the customer, address, lines, and amount.")
            for line in list(st.session_state.get("inv_picked_lines") or []):
                desc = str(line.get("description") or "").strip()
                if not desc:
                    continue
                total = line.get("total")
                if total in (None, ""):
                    st.caption(desc)
                else:
                    st.caption(f"{desc} · ${total}")
        if "inv_new_name" not in st.session_state:
            st.session_state["inv_new_name"] = ""
        if "inv_new_amt" not in st.session_state:
            st.session_state["inv_new_amt"] = 0.0
        if "inv_new_addr" not in st.session_state:
            st.session_state["inv_new_addr"] = ""
        if "inv_new_job" not in st.session_state:
            st.session_state["inv_new_job"] = ""
        if "inv_new_key" not in st.session_state:
            st.session_state["inv_new_key"] = ""
        if "inv_new_work" not in st.session_state:
            st.session_state["inv_new_work"] = "" if from_job else "service-call"
        if "inv_new_year" not in st.session_state:
            st.session_state["inv_new_year"] = _date.today().year
        if "inv_new_type" not in st.session_state:
            # The first default. A later Source switch sets it in _on_invoice_source_change.
            st.session_state["inv_new_type"] = "final" if from_job else "service"
        if ON_IPHONE:
            name = st.text_input("Customer", key="inv_new_name")
            inv_type = st.selectbox(
                "Type",
                ["final", "deposit", "progress", "service", "extra", "change"],
                key="inv_new_type",
                on_change=_invoice_type_prefill,   
            )
        else:
            nc, tc = st.columns(2)
            with nc:
                name = st.text_input("Customer", key="inv_new_name")
            with tc:
                inv_type = st.selectbox(
                    "Type",
                    ["final", "deposit", "progress", "service", "extra", "change"],
                    key="inv_new_type",
                    on_change=_invoice_type_prefill,   
                )
        amount = st.number_input("Amount", min_value=0.0, step=25.0, key="inv_new_amt")
        address = st.text_input("Address", key="inv_new_addr")
        with st.expander("Job words", expanded=bool(st.session_state.get("inv_new_job"))):
            st.caption(
                "Job words are what get priced if they are pasted into a scope later. "
                "They are not the address."
            )
            job_txt = st.text_input("Job words", key="inv_new_job")
        if not (from_job and st.session_state.get("inv_picked_xlsx")):
            #typed line items for an invoice with no estimate behind it.
            with st.expander("Line items", expanded=bool(_invoice_line_ids())):
                _render_invoice_line_editor()
        with st.expander("Notes", expanded=bool(prefill.get("customer_notes") or st.session_state.get("inv_picked_notes"))):
            notes = st.text_input("Ledger notes", key="inv_new_notes")
            if "inv_new_customer_notes" not in st.session_state:
                st.session_state["inv_new_customer_notes"] = str(
                    prefill.get("customer_notes") or st.session_state.get("inv_picked_notes") or ""
                )
            customer_notes = st.text_area(
                "Notes (prints on invoice)",
                key="inv_new_customer_notes",
                height=80,
            )
        with st.expander("Folder", expanded=bool(st.session_state.get("inv_new_key"))):
            job_key = st.text_input("Job folder", key="inv_new_key")
            work = st.text_input("Work folder", key="inv_new_work")
            year = st.number_input(
                "Year",
                min_value=2020,
                max_value=2100,
                step=1,
                key="inv_new_year",
            )
            if "inv_new_assign_job" not in st.session_state:
                st.session_state["inv_new_assign_job"] = False
            assign_job = st.checkbox(
                "Assign job number",
                key="inv_new_assign_job",
            )
        if st.button("Save new invoice", type="primary", key="inv_new_save", width="stretch"):
            notes = str(st.session_state.get("inv_new_notes") or "")
            job_txt = str(st.session_state.get("inv_new_job") or "")
            customer_notes = str(st.session_state.get("inv_new_customer_notes") or "")
            assign_job = bool(st.session_state.get("inv_new_assign_job"))
            year = st.session_state.get("inv_new_year") or _date.today().year
            filed_work = _saved_estimates.invoice_filing_work(
                from_job=from_job,
                job_work=str(st.session_state.get("inv_picked_work") or ""),
                typed_work=str(st.session_state.get("inv_new_work") or ""),
            )
            filed_key = str(
                st.session_state.get("inv_picked_key") or st.session_state.get("inv_new_key") or ""
            ).strip()
            xlsx = str(st.session_state.get("inv_picked_xlsx") or "")
            if from_job and str(st.session_state.get("inv_job_pick") or "(Pick a job)") == "(Pick a job)":
                # the picker shows no job, so an earlier pick (its key, folder and estimate,
                # still in session) is not this invoice's. Without this a positive amount was filed under that job.
                filed_key, filed_work, xlsx = "", "", ""
            import invoice_lines as _invoice_lines

            typed_lines, line_warnings = ([], [])
            if not (from_job and xlsx):
                typed_lines, line_warnings = _invoice_lines.clean_invoice_lines(_invoice_typed_rows())
            if typed_lines:
                #the typed lines are the invoice; its amount is their sum.
                amount = _invoice_lines.lines_total(typed_lines)
            customer_problem = ""
            if not (from_job and xlsx):
                # Lab #1079: job words typed into Customer made a real invoice. Stop that save.
                import invoice_customer_guard as _customer_guard

                customer_problem = _customer_guard.customer_field_problem(name, job_txt)
            if from_job and (not filed_key or not filed_work):
                st.error(
                    "Pick a job first. Save new invoice did not create a service-call folder."
                )
            elif customer_problem:
                st.error(customer_problem)
            elif line_warnings:
                st.warning(
                    "Nothing was saved. Fix or remove these lines, then Save new invoice again: "
                    + " ".join(line_warnings)
                )
            elif _invoice_lines.amount_problem(amount):
                st.error(_invoice_lines.amount_problem(amount))      #: no $N invoice
            else:
                stamp = (
                    str(name or "").strip(),
                    f"{float(amount or 0):.2f}",
                    filed_key,
                    filed_work,
                    xlsx,
                    str(inv_type or ""),
                )
                now = time.time()
                last = st.session_state.get("inv_last_save") or {}
                if last.get("stamp") == stamp and now - float(last.get("at") or 0) < 8:
                    st.info("That invoice was just saved. It is in the list below.")
                else:
                    try:
                        if from_job and xlsx:
                            path = _saved_estimates.create_invoice_from_estimate(
                                Path(xlsx),
                                force_new=True,
                                billed=amount,
                                last_name=str(st.session_state.get("inv_picked_last") or ""),
                                year=st.session_state.get("inv_new_year") or year,
                                work=filed_work,
                                job_key=filed_key,
                                inv_type=inv_type,
                                notes=notes,
                            )
                            row = {
                                "number": _saved_estimates.read_snapshot(Path(xlsx)).get("invoice_number")
                            }
                        else:
                            path, row = _saved_estimates.create_standalone_invoice(
                                customer_name=name,
                                customer_address=address,
                                job_description=job_txt,
                                amount=amount,
                                line_items=typed_lines
                                or list(st.session_state.get("inv_picked_lines") or [])
                                or None,
                                job_key=filed_key,
                                last_name=str(st.session_state.get("inv_picked_last") or ""),
                                year=int(st.session_state.get("inv_new_year") or year),
                                work=filed_work or "service-call",
                                inv_type=inv_type,
                                notes=notes,
                                customer_notes=customer_notes,
                                assign_job_number=bool(assign_job and filed_key),
                            )
                        st.session_state.pop("inv_need_estimate", None)
                        st.session_state["inv_last_save"] = {"stamp": stamp, "at": now}
                        st.session_state["inv_filt_status"] = "All"
                        st.session_state["inv_filt_search"] = ""
                        st.session_state["inv_filt_year"] = str(_date.today().year)
                        if _remember_sandbox_invoice(Path(path)):
                            st.session_state.pop("inv_page_flash", None)
                            st.rerun()
                        st.session_state.pop("inv_sandbox_notice", None)
                        number = (row or {}).get("number") or "?"
                        where = f"{filed_key} / {filed_work}" if filed_key else (filed_work or "service call")
                        message = f"Save new invoice created invoice #{number} on {where}."
                        st.session_state["inv_page_flash"] = message
                        st.success(message + " It is in the list below.")
                    except _saved_estimates.EstimateRequired as exc:
                        st.session_state["inv_need_estimate"] = _invoice_need_estimate(
                            xlsx,
                            name=str(name or ""),
                            address=str(address or ""),
                            job_txt=job_txt,
                            filed_key=filed_key,
                            filed_work=filed_work,
                            year=year,
                            last_name=str(st.session_state.get("inv_picked_last") or ""),
                            message=str(exc),
                        )
                    except JobBooksError as exc:
                        st.session_state.pop("inv_need_estimate", None)
                        st.error(str(exc))
        _render_build_estimate_first(from_job=from_job)

    with st.expander("Filter", expanded=False):
        if "inv_filt_year" not in st.session_state:
            st.session_state["inv_filt_year"] = str(_date.today().year)
        if ON_IPHONE:
            status_f = st.selectbox("Status", ["All", "open", "paid", "void"], key="inv_filt_status")
            type_f = st.selectbox(
                "Type", ["All", "final", "deposit", "progress", "service", "extra", "change"], key="inv_filt_type"
            )
            year_f = st.text_input("Year", key="inv_filt_year")
            search_f = st.text_input("Search", key="inv_filt_search")
        else:
            fc1, fc2, fc3, fc4 = st.columns(4)
            with fc1:
                status_f = st.selectbox("Status", ["All", "open", "paid", "void"], key="inv_filt_status")
            with fc2:
                type_f = st.selectbox(
                    "Type", ["All", "final", "deposit", "progress", "service", "extra", "change"], key="inv_filt_type"
                )
            with fc3:
                year_f = st.text_input("Year", key="inv_filt_year")
            with fc4:
                search_f = st.text_input("Search", key="inv_filt_search")

    all_invoice_rows = lab_training.visible_screen_rows(
        list(_ib.read_book().get("rows") or [])
    )
    rows = lab_training.visible_screen_rows(_ib.list_rows(
        status="all" if status_f == "All" else status_f,
        inv_type="all" if type_f == "All" else type_f,
        year=year_f.strip() or None,
        search=search_f,
    ))
    aging = _ib.open_ar_summary(all_invoice_rows)
    import settled_mark as _settled_mark

    if _settled_mark.enabled():
        aging = _ib.open_ar_summary(_settled_mark.invoices_still_owed(all_invoice_rows))
    book_aging = aging
    book_clear = True
    for _aging_key in ("current", "30", "60", "90", "open_total"):
        try:
            if float(book_aging.get(_aging_key) or 0) != 0:
                book_clear = False
        except (TypeError, ValueError):
            book_clear = False
    if not book_clear:
        with st.container(horizontal=True):
            st.metric("AR current", f"${aging.get('current', 0):,.2f}")
            st.metric("AR 30", f"${aging.get('30', 0):,.2f}")
            st.metric("AR 60", f"${aging.get('60', 0):,.2f}")
            st.metric("AR 90+", f"${aging.get('90', 0):,.2f}")
            st.metric("Open AR", f"${aging.get('open_total', 0):,.2f}")
        st.caption("Open AR is every unpaid invoice from 2026 on. The filter above changes the list.")
    if not rows:
        st.info("No invoices yet.")
    else:
        _pay_names = _pay_customer_names()
        for row in rows:
            raw_num = row.get("number")
            try:
                parsed_number = _ib.parse_invoice_number(raw_num)
            except Exception:
                parsed_number = None
            if parsed_number is None:
                num = 0
                real_number = False
            elif parsed_number.series == "test":
                num = parsed_number.display
                real_number = True
            else:
                num = parsed_number.n
                real_number = True
            rid = str(num) if real_number else "test-" + (
                str(row.get("job_key") or "row").strip() or "row"
            )
            amt = row.get("amount")
            try:
                amt_txt = f"${float(amt):,.2f}" if amt not in (None, "") else "—"
            except (TypeError, ValueError):
                amt_txt = "—"
            close_paid, close_billed = _ib.peek_close_paid_and_billed(
                str(row.get("job_key") or ""),
                work=str(row.get("work") or ""),
                year=str(row.get("date") or "")[:4],
            )
            lines = _ib.status_lines(row, close_paid=close_paid, rows=all_invoice_rows)
            paid_warn = _ib.paid_mismatch_message(
                row,
                close_paid,
                close_billed=close_billed,
                book_rows=all_invoice_rows,
            )
            err_key = f"inv_close_sync_err_{num}"
            books_warn_key = f"inv_books_warn_{num}"
            books_warn = str(st.session_state.pop(books_warn_key, "") or "")
            close_err = str(st.session_state.get(err_key) or "")
            if close_err and not paid_warn:
                st.session_state.pop(err_key, None)
                close_err = ""
            with st.container(border=True):
                if not real_number:
                    st.caption(
                        "Practice. This row has no company invoice number. "
                        "Paid and Void do not write the company book."
                    )
                if books_warn:
                    st.warning(books_warn)
                if close_err:
                    st.error(close_err)
                elif paid_warn:
                    st.warning(paid_warn)
                    if _paid_one.enabled() and real_number:
                        st.caption(
                            "Used when close.txt has no paid date. Today's date is not filled in."
                        )
                        st.text_input(
                            "Payment date",
                            key=f"inv_close_date_{rid}",
                        )
                        _close_methods = list(_ib.PAYMENT_METHODS)
                        _close_key = f"inv_close_method_{rid}"
                        if st.session_state.get(_close_key) not in _close_methods:
                            st.session_state[_close_key] = "check"
                        st.selectbox(
                            "Payment method",
                            _close_methods,
                            key=_close_key,
                            format_func=_ib.payment_method_label,
                        )
                        if st.button(
                            "use close.txt amount",
                            key=f"inv_use_close_{rid}",
                        ):
                            try:
                                _paid_one.use_close_txt_amount(
                                    num,
                                    root=books_root(require=True),
                                    paid_date=st.session_state.get(f"inv_close_date_{rid}") or "",
                                    method=st.session_state.get(f"inv_close_method_{rid}") or "",
                                )
                            except JobBooksError as exc:
                                st.error(str(exc))
                            else:
                                st.success(
                                    "Invoice book now uses the close.txt paid amount. close.txt was not changed."
                                )
                                st.rerun()
                held_note = _ib.held_review_note(row)
                if held_note:
                    st.warning(held_note)
                pending_cards = [
                    item
                    for item in (row.get("card_charges_pending") or [])
                    if isinstance(item, dict) and str(item.get("id") or "").strip()
                ]
                if real_number and pending_cards:
                    st.caption(
                        "A card charge is reserved. Clear one reservation at a time, "
                        "and only after Stripe shows that card was not charged. "
                        "If Stripe shows it was charged, use Record this as paid."
                    )
                    for item in pending_cards:
                        pid = str(item.get("id") or "").strip()
                        amount = str(item.get("amount") or "").strip() or "—"
                        started = str(item.get("started") or "").strip()
                        detail = f"${amount} · {pid}"
                        if started:
                            detail = f"{detail} · started {started}"
                        st.write(detail)
                        paid_ask = f"inv_record_paid_ask_{rid}_{pid}"
                        if st.button(
                            "Record this as paid",
                            key=f"inv_record_paid_{rid}_{pid}",
                        ):
                            st.session_state[paid_ask] = True
                        if st.session_state.get(paid_ask):
                            st.caption(
                                f"Stripe shows this card was charged ${amount}. "
                                "Paste the payment id (pi_…), then confirm."
                            )
                            pasted = st.text_input(
                                "Stripe payment id",
                                key=f"inv_record_paid_pi_{rid}_{pid}",
                            )
                            if st.button(
                                "Yes, record it",
                                key=f"inv_record_paid_yes_{rid}_{pid}",
                            ):
                                try:
                                    _stripe_pay.record_reserved_card_charge(
                                        num,
                                        pid,
                                        pasted,
                                        root=books_root(require=True),
                                    )
                                except _ib.ClosePaidSyncError as exc:
                                    st.session_state[err_key] = str(exc)
                                    st.rerun()
                                except (JobBooksError, _stripe_pay.PayLinkError) as exc:
                                    st.error(str(exc))
                                except _stripe.InvalidRequestError:
                                    st.error("Stripe could not find that payment")
                                except _stripe.StripeError:
                                    st.error("Stripe did not answer, try again")
                                else:
                                    st.session_state.pop(paid_ask, None)
                                    st.rerun()
                        ask_key = f"inv_clear_reserve_ask_{rid}_{pid}"
                        if st.button(
                            "Clear this reservation",
                            key=f"inv_clear_reserve_{rid}_{pid}",
                        ):
                            st.session_state[ask_key] = True
                        if st.session_state.get(ask_key):
                            st.caption(
                                "Clear this only after the Stripe dashboard shows the card was not charged. "
                                "If Stripe shows it was charged, use Record this as paid."
                            )
                            if st.button(
                                "Yes, clear",
                                key=f"inv_clear_reserve_yes_{rid}_{pid}",
                            ):
                                try:
                                    _ib.release_pending_charge(num, pid)
                                except JobBooksError as exc:
                                    st.error(str(exc))
                                else:
                                    st.session_state.pop(ask_key, None)
                                    st.rerun()
                link_warn = _stripe_pay.links_still_on_note(row)
                if not link_warn and _stripe_pay.mode_value(row, "pay_link_off_failed"):
                    link_warn = _stripe_pay.LINKS_STILL_ON
                if link_warn:
                    st.error(link_warn)
                if ON_IPHONE:
                    c1, c2, c3, c4, c5 = [st.container() for _ in range(5)]
                else:
                    c1, c2, c3, c4, c5 = st.columns([1.4, 2.2, 1.6, 1.4, 2.2])
                with c1:
                    if real_number:
                        st.markdown(f"**#{num}**")
                    else:
                        st.markdown("**Practice**")
                        st.caption("No company invoice number")
                    st.caption(str(row.get("date") or ""))
                    st.caption(f"Age: {lines['age']}")
                with c2:
                    if real_number:
                        st.write(f"{row.get('job_key') or '—'} / {row.get('work') or '—'}")
                    else:
                        st.write(str(row.get("work") or "—"))
                    st.caption(str(row.get("type") or ""))
                    if (
                        str(row.get("type") or "").casefold() == "change"
                        and str(row.get("status") or "").casefold() == "open"
                    ):
                        import pay_rules as _pay_rules

                        due = _pay_rules.change_due_label(all_invoice_rows, row)
                        if due:
                            st.caption(due)
                    _job_no = _ib.row_job_number(row, all_invoice_rows)
                    if _job_no:
                        st.caption(f"Job {_job_no}")
                    if lines["books"]:
                        st.caption(lines["books"])
                with c3:
                    st.write(amt_txt)
                    st.caption(lines["money"])
                    if not _nothing_owed(row):                     #: a $N row reads "Nothing owed", not "open"
                        st.caption(lines["status"])
                    if row.get("paid_date") or row.get("paid_method"):
                        st.caption(
                            (
                                f"{row.get('paid_date') or ''} "
                                f"{_ib.payment_method_label(row.get('paid_method') or '')}"
                            ).strip()
                        )
                    fee_shown = row.get("processing_fee")
                    try:
                        fee_num = float(fee_shown) if fee_shown not in (None, "") else 0.0
                    except (TypeError, ValueError):
                        fee_num = 0.0
                    if fee_num > 0:
                        st.caption(f"Credit card fee ${fee_num:,.2f}")
                    elif str(row.get("card_funding") or "") in {"debit", "prepaid"}:
                        st.caption("No credit card fee")
                    if real_number:
                        pickup_line = _ib.check_pickup_line(row)
                        if pickup_line:
                            st.caption(pickup_line)
                with c4:
                    sell_key = f"inv_sell_{rid}"
                    if sell_key not in st.session_state:
                        st.session_state[sell_key] = str(row.get("sell") or "")
                    sell = st.text_input("Sell number", key=sell_key)
                    if sell != str(row.get("sell") or ""):
                        if real_number:
                            try:
                                _ib.update_row(num, sell=sell)
                                st.rerun()
                            except JobBooksError as exc:
                                st.error(str(exc))
                        else:
                            st.caption(
                                "Practice. Paid and Void do not write the company book."
                            )
                with c5:
                    if ON_IPHONE:
                        b1, b2, b3 = [st.container() for _ in range(3)]
                    else:
                        b1, b2, b3 = st.columns(3)
                    nothing_owed = _nothing_owed(row)              
                    with b1:
                        if str(row.get("status")) != "paid" and not nothing_owed and st.button(
                            "Paid", key=f"inv_paid_{rid}", width="stretch"
                        ):
                            if real_number:
                                try:
                                    _ib.mark_paid(num)
                                except _ib.ClosePaidSyncError as exc:
                                    st.session_state[err_key] = str(exc)
                                    st.rerun()
                                except JobBooksError as exc:
                                    st.error(str(exc))
                                else:
                                    st.session_state.pop(err_key, None)
                                    st.rerun()
                            else:
                                st.caption(
                                    "Practice. Paid and Void do not write the company book."
                                )
                    with b2:
                        if str(row.get("status")) != "void" and st.button(
                            "Void", key=f"inv_void_{rid}", width="stretch"
                        ):
                            # an invoice with a payment on it is not voided from the desk.
                            _paid_stop = _ib.paid_void_refusal(row) if real_number else ""
                            if _paid_stop:
                                st.error(_paid_stop)
                            elif real_number:
                                try:
                                    if isinstance(num, int):
                                        import change_order_settle

                                        _void_root = books_root(require=True)
                                        linked = change_order_settle.linked_company_number(
                                            _void_root, num
                                        )
                                        if linked is not None:
                                            change_order_settle.settle(
                                                _void_root, change_order_settle.Void(linked)
                                            )
                                        else:
                                            _stripe_pay.void_invoice(num)
                                    else:
                                        _stripe_pay.void_invoice(num)
                                except Exception as exc:
                                    st.error(str(exc))
                                else:
                                    st.rerun()
                            else:
                                st.caption(
                                    "Practice. Paid and Void do not write the company book."
                                )
                    with b3:
                        xp = str(row.get("xlsx_path") or "")
                        if xp and Path(xp).is_file() and st.button(
                            "Open", key=f"inv_open_{rid}", width="stretch"
                        ):
                            _open_path(xp)
                    pdf_ready = "" if _void_row(row) else _invoice_pdf_ready(row)   #;: never on a void row
                    if pdf_ready:
                        st.caption(f"PDF ready: {Path(pdf_ready).name}")
                    if nothing_owed:
                        st.caption(NOTHING_OWED)                       #: no Paid, no Record payment
                    else:
                        pay_label = f"Record payment #{num}" if real_number else "Record payment"
                        with st.expander(pay_label, expanded=False):
                            import payment_help

                            st.caption(payment_help.log_payment_help())
                            if real_number:
                                try:
                                    row = _ib.assign_payment_ids(num)
                                except JobBooksError as exc:
                                    st.error(str(exc))
                            history = _ib.payments_for_display(row)
                            st.caption("Payment history")
                            if not history:
                                st.caption("No payments yet.")
                            action_key = f"inv_pay_action_{rid}"
                            pay_action = str(st.session_state.get(action_key) or "")
                            for item in history:
                                pay_id = str(item.get("payment_id") or "")
                                bits = [str(item.get("date") or "")]
                                raw_how = str(item.get("method") or "")
                                how = (
                                    _ib.payment_method_label(raw_how)
                                    if raw_how
                                    else str(item.get("source") or "")
                                )
                                if how:
                                    bits.append(how)
                                bits.append(f"${float(item.get('amount') or 0):,.2f}")
                                st.caption(" · ".join(bit for bit in bits if bit))
                                if not real_number:
                                    continue
                                stripe_pay = _ib._payment_is_stripe(item)
                                edit_col, remove_col = st.columns(2)
                                with edit_col:
                                    if st.button("Edit", key=f"inv_pay_edit_{rid}_{pay_id}"):
                                        st.session_state[action_key] = f"edit:{pay_id}"
                                        st.rerun()
                                with remove_col:
                                    if st.button("Remove", key=f"inv_pay_remove_{rid}_{pay_id}"):
                                        st.session_state[action_key] = f"remove:{pay_id}"
                                        st.rerun()
                                if pay_action == f"edit:{pay_id}":
                                    methods = [""] + list(_ib.PAYMENT_METHODS)
                                    current_method = str(item.get("method") or "")
                                    edit_amt = st.number_input(
                                        "Correct amount",
                                        min_value=0.0,
                                        value=float(item.get("amount") or 0.0),
                                        step=25.0,
                                        key=f"inv_pay_edit_amt_{rid}_{pay_id}",
                                    )
                                    edit_day = st.text_input(
                                        "Correct date",
                                        value=str(item.get("date") or ""),
                                        key=f"inv_pay_edit_date_{rid}_{pay_id}",
                                    )
                                    edit_method = st.selectbox(
                                        "Correct method",
                                        methods,
                                        index=methods.index(current_method) if current_method in methods else 0,
                                        key=f"inv_pay_edit_method_{rid}_{pay_id}",
                                        format_func=_ib.payment_method_label,
                                    )
                                    stripe_ok = True
                                    if stripe_pay:
                                        stripe_ok = st.checkbox(
                                            "Change this Stripe payment on the invoice",
                                            key=f"inv_pay_edit_stripe_{rid}_{pay_id}",
                                        )
                                    if st.button("Save change", key=f"inv_pay_edit_save_{rid}_{pay_id}"):
                                        try:
                                            saved = _ib.edit_payment(
                                                num,
                                                pay_id,
                                                amount=edit_amt,
                                                paid_date=edit_day,
                                                method=edit_method,
                                                confirm=True,
                                                confirm_stripe=stripe_ok,
                                            )
                                        except _ib.ClosePaidSyncError as exc:
                                            st.session_state[err_key] = str(exc)
                                            st.rerun()
                                        except JobBooksError as exc:
                                            st.error(str(exc))
                                        else:
                                            after_pay = _invoice_payment(saved, pay_id)
                                            warn = ""
                                            if after_pay is not None:
                                                warn = _post_invoice_payment_change(
                                                    saved, before=item, after=after_pay
                                                )
                                            if warn:
                                                st.session_state[books_warn_key] = warn
                                            st.session_state.pop(action_key, None)
                                            st.session_state.pop(err_key, None)
                                            st.rerun()
                                if pay_action == f"remove:{pay_id}":
                                    st.caption("Remove this payment?")
                                    if stripe_pay:
                                        st.caption(
                                            "The card charge is not refunded. Removing it only takes it off the invoice."
                                        )
                                    if st.button("Yes, remove it", key=f"inv_pay_del_yes_{rid}_{pay_id}"):
                                        if stripe_pay:
                                            st.session_state[action_key] = f"remove-stripe:{pay_id}"
                                            st.rerun()
                                        try:
                                            saved = _ib.delete_payment(num, pay_id, confirm=True)
                                        except _ib.ClosePaidSyncError as exc:
                                            st.session_state[err_key] = str(exc)
                                            st.rerun()
                                        except JobBooksError as exc:
                                            st.error(str(exc))
                                        else:
                                            warn = _post_invoice_payment_change(saved, before=item, after=None)
                                            if warn:
                                                st.session_state[books_warn_key] = warn
                                            st.session_state.pop(action_key, None)
                                            st.session_state.pop(err_key, None)
                                            st.rerun()
                                if pay_action == f"remove-stripe:{pay_id}":
                                    st.caption(
                                        "Remove this Stripe payment from the invoice? The card charge is not refunded."
                                    )
                                    if st.button(
                                        "Yes, remove the Stripe payment",
                                        key=f"inv_pay_del_stripe_{rid}_{pay_id}",
                                    ):
                                        try:
                                            saved = _ib.delete_payment(
                                                num,
                                                pay_id,
                                                confirm=True,
                                                confirm_stripe=True,
                                            )
                                        except _ib.ClosePaidSyncError as exc:
                                            st.session_state[err_key] = str(exc)
                                            st.rerun()
                                        except JobBooksError as exc:
                                            st.error(str(exc))
                                        else:
                                            warn = _post_invoice_payment_change(saved, before=item, after=None)
                                            if warn:
                                                st.session_state[books_warn_key] = warn
                                            st.session_state.pop(action_key, None)
                                            st.session_state.pop(err_key, None)
                                            st.rerun()
                            pay_amt = st.number_input(
                                "This payment",
                                min_value=0.0,
                                value=0.0,
                                step=25.0,
                                key=f"inv_pay_amt_{rid}",
                            )
                            pay_day = st.text_input(
                                "Paid date",
                                value=str(row.get("paid_date") or _date.today().isoformat()),
                                key=f"inv_pay_date_{rid}",
                            )
                            _pay_methods = list(_ib.PAYMENT_METHODS)
                            _pay_key = f"inv_pay_method_{rid}"
                            _pay_current = str(row.get("paid_method") or "check")
                            if _pay_current not in _pay_methods:
                                _pay_current = "check"
                            if st.session_state.get(_pay_key) not in _pay_methods:
                                st.session_state[_pay_key] = _pay_current
                            pay_method = st.selectbox(
                                "Method",
                                _pay_methods,
                                key=_pay_key,
                                format_func=_ib.payment_method_label,
                            )
                            check_number = ""
                            if pay_method == "check":
                                check_number = st.text_input(
                                    "Check number",
                                    key=f"inv_check_{rid}",
                                )
                            if real_number:
                                import pay_rules

                                log_kind, log_number, log_job, log_work, log_year = _pay_choice(
                                    row,
                                    all_invoice_rows,
                                    _pay_names,
                                    key_prefix=f"inv_log_{rid}",
                                )
                            over_key = f"inv_overpay_{rid}"
                            pending = st.session_state.get(over_key)
                            if isinstance(pending, dict) and pending.get("needs_confirm"):
                                st.warning(
                                    "Amount due $"
                                    + str(pending.get("amount_due") or "")
                                    + ". Payment entered $"
                                    + str(pending.get("payment") or "")
                                    + ". Overpay $"
                                    + str(pending.get("overpay") or "")
                                    + ". Confirm records the full payment. The extra becomes customer credit. Cancel leaves this invoice unchanged."
                                )
                                if st.button("Confirm", key=f"inv_overpay_yes_{rid}"):
                                    try:
                                        logged = pay_rules.apply_payment(
                                            root=books_root(require=True),
                                            amount=pending.get("payment"),
                                            method=pending.get("method"),
                                            kind=pending.get("kind"),
                                            job_key=pending.get("job_key"),
                                            work=pending.get("work"),
                                            year=pending.get("year"),
                                            invoice_number=pending.get("invoice_number") or "",
                                            customer_names=_pay_names,
                                            source="desk",
                                            paid_date=pending.get("paid_date"),
                                            check_number=pending.get("check_number") or "",
                                            confirm_overpay=True,
                                        )
                                    except pay_rules.PayRulesError as exc:
                                        st.error(str(exc))
                                    except _ib.ClosePaidSyncError as exc:
                                        st.session_state[err_key] = str(exc)
                                        st.rerun()
                                    except JobBooksError as exc:
                                        st.error(str(exc))
                                    else:
                                        if logged.get("needs_confirm"):
                                            st.error("That payment was not recorded.")
                                        else:
                                            st.session_state.pop(over_key, None)
                                            st.session_state.pop(err_key, None)
                                            applied = ", ".join(logged.get("applied") or [])
                                            saved_no = logged.get("invoice_number") or num
                                            credit_line = str(logged.get("customer_credit_label") or "").strip()
                                            st.success(
                                                f"Invoice #{saved_no} payment saved · balance updates above."
                                                + (f" {applied}" if applied else "")
                                                + (f" {credit_line}" if credit_line else "")
                                            )
                                            if logged.get("books_warning"):
                                                st.session_state[books_warn_key] = logged["books_warning"]
                                            st.rerun()
                                if st.button("Cancel", key=f"inv_overpay_no_{rid}"):
                                    st.session_state.pop(over_key, None)
                                    st.rerun()
                            if st.button("Save payment", key=f"inv_pay_save_{rid}", width="stretch"):
                                if not real_number:
                                    st.caption(
                                        "Practice. This payment does not write the company book."
                                    )
                                else:
                                    try:
                                        logged = pay_rules.apply_payment(
                                            root=books_root(require=True),
                                            amount=pay_amt,
                                            method=pay_method,
                                            kind=log_kind,
                                            job_key=log_job,
                                            work=log_work,
                                            year=log_year,
                                            invoice_number=log_number,
                                            customer_names=_pay_names,
                                            source="desk",
                                            paid_date=pay_day,
                                            check_number=check_number,
                                        )
                                    except pay_rules.PayRulesError as exc:
                                        st.error(str(exc))
                                    except _ib.ClosePaidSyncError as exc:
                                        st.session_state[err_key] = str(exc)
                                        st.rerun()
                                    except JobBooksError as exc:
                                        st.error(str(exc))
                                    else:
                                        if logged.get("needs_confirm"):
                                            st.session_state[over_key] = {
                                                "needs_confirm": True,
                                                "amount_due": logged.get("amount_due"),
                                                "payment": logged.get("payment"),
                                                "overpay": logged.get("overpay"),
                                                "method": pay_method,
                                                "kind": log_kind,
                                                "job_key": log_job,
                                                "work": log_work,
                                                "year": log_year,
                                                "invoice_number": log_number,
                                                "paid_date": pay_day,
                                                "check_number": check_number,
                                            }
                                            st.rerun()
                                        st.session_state.pop(over_key, None)
                                        st.session_state.pop(err_key, None)
                                        applied = ", ".join(logged.get("applied") or [])
                                        saved_no = logged.get("invoice_number") or num
                                        st.success(
                                            f"Invoice #{saved_no} payment saved · balance updates above."
                                            + (f" {applied}" if applied else "")
                                        )
                                        if logged.get("books_warning"):
                                            st.session_state[books_warn_key] = logged["books_warning"]
                                        st.rerun()
                    _render_invoice_pay_link(
                        row,
                        num,
                        rid,
                        real_number,
                        book_rows=all_invoice_rows,
                        names=_pay_names,
                    )
                _render_check_pickup(row, num, rid, real_number)
    #T- rows of the TEST-only book, with the same filters as the list above.
    _render_test_invoice_rows(
        status="all" if status_f == "All" else status_f,
        inv_type="all" if type_f == "All" else type_f,
        year=year_f.strip() or None,
        search=search_f,
    )


def _takeoff_engine(*, reload: bool = False):
    import takeoff_engine as te

    if reload:
        te = importlib.reload(te)
    return te


def _rebuild_takeoff_from_rows(saved_rows, prior: dict | None = None):
    te = _takeoff_engine()
    prior = prior or {}
    return te.apply_materials_edits(
        saved_rows,
        tax_rate=float(prior.get("tax_rate") or te.PA_SALES_TAX),
        tools=prior.get("tools") or [],
        assumptions=prior.get("assumptions") or [],
        formula_rows=prior.get("formula_rows") or [],
        electric_rows=prior.get("electric_rows") or [],
        text=prior.get("text") or "",
    )


def _run_shop_takeoff(job: str, customer: str = "", *, force: bool = False) -> dict | None:
    """Shop takeoff for this scope.

 A page load reuses the last result for the same scope. It runs again
 when the scope changes or when Ed asks.
 """
    del customer
    job = (job or "").strip()
    if len(job) < 8:
        return None
    sheet = st.session_state.get("sheet_data") or {}
    saved_rows = sheet.get("materials_rows")
    cached_job = st.session_state.get("takeoff_for_job")
    cached = st.session_state.get("takeoff_result")
    if not force and cached and cached_job == job:
        if saved_rows is not None:
            rebuilt = _rebuild_takeoff_from_rows(saved_rows, cached)
            st.session_state.takeoff_result = rebuilt
            return rebuilt
        return cached
    if not force:
        # Restored board: show the saved material lines. Do not re-run.
        if saved_rows is not None and (str(sheet.get("job") or "").strip() == job or not cached_job):
            prior = cached if isinstance(cached, dict) else {
                "tools": sheet.get("takeoff_tools") or [],
                "assumptions": sheet.get("takeoff_assumptions") or [],
                "formula_rows": sheet.get("takeoff_formula_rows") or [],
                "electric_rows": sheet.get("takeoff_electric_rows") or [],
            }
            rebuilt = _rebuild_takeoff_from_rows(saved_rows, prior)
            st.session_state.takeoff_for_job = job
            st.session_state.takeoff_result = rebuilt
            st.session_state.pop("takeoff_error", None)
            return rebuilt
        return cached if cached_job == job else None
    try:
        te = _takeoff_engine(reload=True)
        result = te.run_takeoff(job)
        rows = result["rows"]
        if saved_rows is not None:
            rebuilt = te.apply_materials_edits(
                saved_rows,
                tax_rate=float(result.get("tax_rate") or te.PA_SALES_TAX),
                tools=result.get("tools") or [],
                assumptions=result.get("assumptions") or [],
                formula_rows=result.get("formula_rows") or [],
                electric_rows=result.get("electric_rows") or [],
                text=result.get("text") or "",
            )
            st.session_state.takeoff_for_job = job
            st.session_state.takeoff_result = rebuilt
            st.session_state.pop("takeoff_error", None)
            return rebuilt
        st.session_state.takeoff_for_job = job
        st.session_state.takeoff_result = {
            "rows": rows,
            "formula_rows": result.get("formula_rows") or [],
            "electric_rows": result.get("electric_rows") or [],
            "tools": result["tools"],
            "assumptions": result["assumptions"],
            "text": result["text"],
            "materials_subtotal": result.get("materials_subtotal"),
            "tax_rate": result.get("tax_rate"),
            "tax": result.get("tax"),
            "materials_total": result.get("materials_total"),
            "priced_lines": result.get("priced_lines"),
            "unpriced_lines": result.get("unpriced_lines"),
            "holds": result.get("holds") or [],
            "policy_version": result.get("policy_version"),
        }
        st.session_state.pop("takeoff_error", None)
        st.session_state.pop("takeoff_xlsx_bytes", None)
        st.session_state.pop("takeoff_path", None)
        st.session_state.pop("takeoff_xlsx", None)
        return st.session_state.takeoff_result
    except Exception as exc:
        st.session_state["takeoff_error"] = str(exc)
        return None


def _attach_takeoff_sheet(xlsx_bytes: bytes, takeoff: dict | None, job: str = "") -> bytes:
    if not takeoff or not takeoff.get("rows"):
        return xlsx_bytes
    from io import BytesIO

    from openpyxl import load_workbook

    te = _takeoff_engine()
    wb = load_workbook(BytesIO(xlsx_bytes))
    te.add_takeoff_sheet(
        wb,
        takeoff.get("rows") or [],
        takeoff.get("tools") or [],
        takeoff.get("assumptions") or [],
        job,
        totals={
            k: takeoff[k]
            for k in (
                "materials_subtotal",
                "tax_rate",
                "tax",
                "materials_total",
                "priced_lines",
                "unpriced_lines",
            )
            if k in takeoff
        }
        or None,
        formula_rows=takeoff.get("formula_rows") or None,
        electric_rows=takeoff.get("electric_rows") or None,
    )
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


_MATERIALS_EDITOR_COLUMNS = ("po", "item", "sku", "qty", "unit_price", "price_flag", "notes")


def _materials_editor_dataframe(editor_rows: list | None, prior_po: list | None = None) -> "pd.DataFrame":
    """The Shop takeoff table. An empty takeoff is an empty table with its typed columns.

 (2026-11-19): "Install a new dryer" (a $N install HOLD, nothing to buy) showed one blank item row, qty 1,
 no name or SKU: the old placeholder row for an empty list. No row is made up; rows can still be added.
 """
    prior_po = list(prior_po or [])
    framed = []
    for i, row in enumerate(editor_rows or []):
        item = dict(row)
        item["po"] = prior_po[i] if i < len(prior_po) else False
        framed.append(item)
    if framed:
        return pd.DataFrame(framed)
    return pd.DataFrame({
        "po": pd.Series(dtype="bool"),
        "item": pd.Series(dtype="object"),
        "sku": pd.Series(dtype="object"),
        "qty": pd.Series(dtype="float64"),
        "unit_price": pd.Series(dtype="float64"),
        "price_flag": pd.Series(dtype="object"),
        "notes": pd.Series(dtype="object"),
    })


def _render_shop_takeoff(result: dict) -> None:
    te = _takeoff_engine()
    if result.get("policy_version"):
        st.caption("Usage table: materials_usage.json. Printed coverage needs Ed’s confirmation. "
                   "Measured inputs: drywall_sf=, wall_paint_sf=, trim_paint_sf=, seam_lf=, corner_lf=, caulk_lf=, sheets=, lf=. "
                   "Stairs: skirt run: risers=, rise_in=, run_in=, tread_count=, sides=; repeat for each run. Blank means HOLD.")
    # the Shop tab showed the raw takeoff holds, so a paint-only job still read 4 HOLDs
    # after Build had cleared them. With the Paint & supplies allowance on the board, paint supplies are covered.
    import shop_materials as _shop_view

    _board_now = list((st.session_state.get("sheet_data") or {}).get("items_formula") or [])
    _shop_rows, _paint_covered = _shop_view.rows_after_paint_allowance(result.get("rows") or [], _board_now)
    # (Ed Nov 27, 11:17 AM ET): HOLD rows read "Confirm before buying", with one count line.
    _shop_rows, _to_confirm = _shop_view.confirm_before_buying(_shop_rows)
    if _to_confirm:
        st.caption(_shop_view.confirm_count_line(_to_confirm))
    for note in _shop_view.holds_after_paint_allowance(result.get("holds") or [], _board_now):
        st.warning(note)
    if _paint_covered:
        st.caption("Paint, primer, tape and drop cloths are covered by the Paint & supplies line on the Labor quote.")
    editor_rows = te.materials_editor_frame(_shop_rows)
    for _row in editor_rows:
        if _row.get("notes") == _shop_view.PAINT_COVERED_NOTE:
            _row["price_flag"] = ""          # covered by the allowance: not a HOLD line (display only)
    # Preserve PO checkbox state across editor rebuilds when row count matches.
    prior = st.session_state.get("materials_editor")
    prior_po: list[bool] = []
    if isinstance(prior, pd.DataFrame) and "po" in prior.columns:
        prior_po = [bool(v) for v in prior["po"].tolist()]
    frame = _materials_editor_dataframe(editor_rows, prior_po)
    if frame.empty:
        st.caption("No materials on the Shop list for this scope. Add a row if something is needed.")
    edited = st.data_editor(
        frame,
        column_config={
            "po": st.column_config.CheckboxColumn("PO", default=False, width="small"),
            "item": st.column_config.TextColumn("Item", width="large"),
            "sku": st.column_config.TextColumn("SKU", width="medium"),
            "qty": st.column_config.NumberColumn("Qty", min_value=0, step=1),
            "unit_price": st.column_config.NumberColumn("Unit price", format="$%.2f", min_value=0.0),
            #unpriced rows read HOLD here (display only, never saved).
            "price_flag": st.column_config.TextColumn("Price", width="small", disabled=True),
            "notes": st.column_config.TextColumn("Notes", width="medium"),
        },
        column_order=["po", "item", "sku", "qty", "unit_price", "price_flag", "notes"],
        num_rows="dynamic",
        hide_index=True,
        width="stretch",
        key="materials_editor",
    )
    records = te.clean_editor_records(edited.to_dict(orient="records") if hasattr(edited, "to_dict") else list(edited or []))
    rebuilt = te.apply_materials_edits(
        records,
        tax_rate=float(result.get("tax_rate") or te.PA_SALES_TAX),
        tools=result.get("tools") or [],
        assumptions=result.get("assumptions") or [],
        formula_rows=result.get("formula_rows") or [],
        electric_rows=result.get("electric_rows") or [],
        text=result.get("text") or "",
    )
    st.session_state.takeoff_result = rebuilt
    sheet = dict(st.session_state.get("sheet_data") or {})
    sheet["materials_rows"] = list(rebuilt.get("rows") or [])
    st.session_state["sheet_data"] = sheet
    if rebuilt.get("materials_total") is not None:
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Materials (priced)", f"${rebuilt['materials_subtotal']:,.2f}")
        rate_pct = round(float(rebuilt.get("tax_rate") or 0.06) * 100)
        c2.metric(f"PA tax {rate_pct}%", f"${rebuilt['tax']:,.2f}")
        c3.metric("Materials + tax", f"${rebuilt['materials_total']:,.2f}")
        c4.metric(
            "Priced lines",
            f"{rebuilt.get('priced_lines', 0)}/{(rebuilt.get('priced_lines') or 0) + (rebuilt.get('unpriced_lines') or 0)}",
        )
        n_unpriced = int(rebuilt.get("unpriced_lines") or 0)
        if n_unpriced > 0:
            st.caption(
                f"{n_unpriced} item{'s' if n_unpriced != 1 else ''} unpriced — blank price, not in the $."
            )
    selected_for_po = [r for r in records if r.get("po") and str(r.get("item") or "").strip()]
    st.markdown("**Purchase order**")
    st.caption(f"{len(selected_for_po)} line(s) checked.")
    po_vendor = st.text_input("PO vendor (optional)", key="po_vendor", placeholder="Optional")
    po_notes = st.text_input("PO notes", key="po_notes")
    if st.button("Create purchase order", type="primary", key="po_create_btn"):
        live_key = (st.session_state.get("books_job_key") or "").strip()
        live_work = (st.session_state.get("books_work") or "").strip()
        live_last = (st.session_state.get("books_last_name") or "").strip()
        loaded = st.session_state.get("loaded_estimate") or {}
        est_xlsx = loaded.get("xlsx") if loaded else None
        if not live_key or not live_work:
            st.error("Pick a job folder and a work folder before creating a purchase order.")
        elif not selected_for_po:
            st.error("Check at least one materials line for the PO.")
        else:
            try:
                import purchase_order as _po

                result_po = _po.create_purchase_order(
                    selected_for_po,
                    job_key=live_key,
                    last_name=live_last,
                    year=st.session_state.get("books_year"),
                    work=live_work,
                    vendor=po_vendor,
                    notes=po_notes,
                    estimate_xlsx=est_xlsx,
                )
                st.session_state["last_po"] = {
                    "number": result_po["number"],
                    "path": str(result_po["path"]),
                    "subtotal": result_po["subtotal"],
                    "name": Path(result_po["path"]).name,
                    "data": Path(result_po["path"]).read_bytes(),
                }
                st.success(
                    f"PO #{result_po['number']} · {_po.format_subtotal(result_po['subtotal'])} · "
                    f"{Path(result_po['path']).name}"
                )
            except JobBooksError as exc:
                st.error(str(exc))
    last_po = st.session_state.get("last_po")
    if last_po and last_po.get("data"):
        st.download_button(
            f"Download PO #{last_po.get('number')}",
            data=last_po["data"],
            file_name=last_po.get("name") or "PO.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            key="po_download_btn",
        )
    try:
        import purchase_order as _po

        recent = _po.list_recent_pos(
            job_key=(st.session_state.get("books_job_key") or "").strip(),
            limit=5,
        )
        if recent:
            st.caption("Recent POs for this job")
            for prow in recent:
                st.write(
                    f"PO #{prow.get('number')} · {prow.get('date') or ''} · "
                    f"{_po.format_subtotal(prow.get('subtotal'))} · "
                    f"{Path(str(prow.get('xlsx_path') or '')).name or '—'}"
                )
    except Exception:
        pass
    if rebuilt.get("formula_rows"):
        st.markdown("**PEX-B and PVC formula**")
        st.dataframe(rebuilt["formula_rows"], hide_index=True, width="stretch")
    if rebuilt.get("electric_rows"):
        st.markdown("**Electrical formula**")
        st.dataframe(rebuilt["electric_rows"], hide_index=True, width="stretch")
    if rebuilt.get("tools"):
        st.markdown("**Pack the truck**")
        job_key = str(abs(hash(st.session_state.get("takeoff_for_job") or "")))[:10]
        for i, tool in enumerate(rebuilt["tools"]):
            st.checkbox(tool, key=f"pack-{job_key}-{i}")
    if rebuilt.get("assumptions"):
        st.markdown("**Assumptions**")
        for note in rebuilt["assumptions"]:
            st.write(f"- {note}")


def _strip_defunct_index_chrome(sheet: dict) -> dict:
    """On reload, sell is Formula only — drop Philly Index / Recommended."""
    out = dict(sheet or {})
    cleaned = _drop_summary_rows(out.get("items_formula"))
    if cleaned:
        out["items_formula"] = cleaned
        out["avg_formula"] = _board_total(cleaned)
    out["items_index"] = None
    out["avg_index"] = None
    if out.get("avg_formula") is not None:
        out["avg_blended"] = out.get("avg_formula")
    return out


def _loud_hold_notes(job: str, items: list | None, profile_id: str | None = None) -> list[str]:
    """Size-missing / HOLD sheet notes that must not look like a complete board."""
    rc = None
    try:
        pid = profile_id or shop_profile_id()
        rc = load_rate_card(pid)
    except Exception:
        rc = None
    notes = estimate_sheet_notes(job or "", items or [], rc)
    loud: list[str] = []
    for note in notes:
        text = str(note or "").strip()
        if not text:
            continue
        low = text.lower()
        if (
            text.upper().startswith("HOLD")
            or "needed to price" in low
            or "needs room size" in low
            or "needs length" in low
            or "needs a quantity" in low
        ):
            if not text.upper().startswith("HOLD"):
                text = f"HOLD — {text}"
            if text not in loud:
                loud.append(text)
    return loud


def _quote_exists(sheet: dict | None) -> bool:
    """True after a quote has lines. A blank estimator is not a stale board."""
    data = sheet or {}
    for row in data.get("items_formula") or []:
        if not isinstance(row, dict):
            continue
        if str(row.get("description") or row.get("name") or "").strip():
            return True
        if row.get("total") not in (None, "", 0, 0.0):
            return True
    return False


def _render_board_banners(slot, sheet: dict | None, *, holds: bool = True) -> None:
    """Draw the stale-board and HOLD banners into ``slot`` (an ``st.empty``), replacing what was there.: the page draws the banners first, then Build runs lower down in the same pass. Without a slot the
 banner compared the new scope on the form to the previous board and stayed up above the fresh board, so
 "Board may be stale — regenerate." showed right after every Build.
 """
    notes = _banner_notes(sheet, holds=holds)
    if not notes:
        slot.empty()            #: nothing to say; the banner drawn earlier in this run is taken down
        return
    with slot.container():
        for kind, text in notes:
            (st.warning if kind == "warning" else st.error)(text)


def _banner_notes(d: dict | None = None, *, holds: bool = True) -> list[tuple[str, str]]:
    """The stale-board warning and the loud missing-size HOLDs, as (kind, text), in the order they are drawn."""
    sheet = d or st.session_state.get("sheet_data") or {}
    current = {
        "job": st.session_state.get("job", sheet.get("job")),
        "customer_name": st.session_state.get("customer_name", sheet.get("customer_name")),
        "customer_address": st.session_state.get("customer_address", sheet.get("customer_address")),
    }
    form_changed = last_estimate.inputs_differ(sheet, current)
    engine_changed = False
    try:
        last = last_estimate.load() or {}
        stored = str(last.get("engine_fingerprint") or "")
        if stored:
            engine_changed = stored != last_estimate.engine_fingerprint()
    except Exception:
        engine_changed = False
    notes: list[tuple[str, str]] = []
    if _quote_exists(sheet) and (form_changed or engine_changed):
        notes.append(("warning", last_estimate.STALE_BOARD_MESSAGE))
    if not holds:
        return notes        #: an empty Build shows its size HOLD by the result instead (one place, not two)
    job = str(sheet.get("job") or st.session_state.get("job") or "")
    items = list(sheet.get("items_formula") or [])
    notes.extend(("error", note) for note in _loud_hold_notes(job, items))
    return notes


def _show_stale_and_hold_banners(d: dict | None = None, *, holds: bool = True) -> None:
    """Stale-board banner + loud missing-size HOLD.

 The banner shows when the form no longer matches the board, or when
 the engine and rule files themselves changed. A file that was only
 touched, with the same bytes, does not count.
 """
    for kind, text in _banner_notes(d, holds=holds):
        (st.warning if kind == "warning" else st.error)(text)


def _restore_last_estimate() -> None:
    if st.session_state.get("_form_reset"):
        st.session_state["_last_estimate_restored"] = True
        return
    if st.session_state.get("_last_estimate_restored"):
        return
    st.session_state["_last_estimate_restored"] = True
    last = last_estimate.load()
    if not last:
        return
    sheet = last.get("sheet_data")
    if not isinstance(sheet, dict):
        return
    sheet = _strip_defunct_index_chrome(sheet)
    st.session_state["sheet_data"] = sheet
    adj = last.get("adjusted")
    _restore_nudge_from_adjusted(adj)
    if sheet.get("job") and "job" not in st.session_state:
        st.session_state.job = sheet["job"]
    if sheet.get("job_name") and "job_name" not in st.session_state:
        st.session_state["job_name"] = str(sheet["job_name"])
    if "materials_markup" not in st.session_state:
        _restore_materials_markup_field(sheet)
    _remember_saved_quote_terms(sheet)
    name = " ".join(str(sheet.get("customer_name") or "").split())
    if _is_test_name(name):
        return
    if name and "customer_name" not in st.session_state:
        st.session_state.customer_name = name
        st.session_state.customer_applied = name
    addr = sheet.get("customer_address") or ""
    if addr and "customer_address" not in st.session_state:
        st.session_state.customer_address = addr
    phone = sheet.get("customer_phone") or ""
    if phone and "customer_phone" not in st.session_state:
        st.session_state.customer_phone = phone


def _quote_is_hold(d: dict | None) -> bool:
    if not d:
        return False
    # (Ed Nov 27, 11:17 AM ET): Shop HOLDs warn, not block. A Shop row to confirm is not a HOLD on the quote.
    items = d.get("items_formula") or []
    avg = d.get("avg_formula")
    if avg is None or _cents(avg) <= 0:
        return True
    return _is_hold_items(items)



def _is_nudgeable_row(row: dict) -> bool:
    """Skip HOLD / zero lines — nudge only priced labor."""
    desc = str((row or {}).get("description") or "")
    if desc.upper().startswith("HOLD"):
        return False
    if _job_minimum.is_minimum_row(row):
        return False  # figured again after the nudge, never scaled
    if (row or {}).get("material") is True or str((row or {}).get("kind") or "") == "material":
        return False
    if _row_is_price_overridden(row):
        return False
    try:
        total = float((row or {}).get("total") or 0)
    except (TypeError, ValueError):
        return False
    return abs(total) > 0.009


def _row_is_price_overridden(row: dict | None) -> bool:
    """Ed set unit price or line total on this row (persisted in.emc.json)."""
    return bool((row or {}).get("price_override"))


def _cents(value: object) -> float:
    from money import money

    got = money(value)
    return float(got) if got is not None else 0.0


def _cents_div(total: object, qty: object) -> float:
    from decimal import Decimal

    from money import money

    try:
        denom = Decimal(str(qty))
    except Exception:
        return _cents(total)
    if denom == 0:
        return _cents(total)
    got = money(Decimal(str(total)) / denom)
    return float(got) if got is not None else 0.0


def _priced_qty_for_override(row: dict) -> float:
    """Qty used when deriving total from unit price (respect min floor label)."""
    floor = (row or {}).get("min_qty_applied")
    if floor not in (None, "", False):
        try:
            return float(floor)
        except (TypeError, ValueError):
            pass
    try:
        return float((row or {}).get("quantity") or 0)
    except (TypeError, ValueError):
        return 0.0


def _apply_line_price_override(
    row: dict,
    *,
    unit_price: object = None,
    total: object = None,
) -> dict:
    """Set unit price and/or line total; mark price_override. No customer label."""
    r = dict(row or {})
    qty = _priced_qty_for_override(r)
    has_up = unit_price not in (None, "")
    has_tot = total not in (None, "")
    if has_up and not has_tot:
        up = _cents(unit_price)
        tot = _line_total_for_qty({"unit_price": up}, qty) if qty else up
        if _custom_lines.is_custom(r) and (up <= 0 or tot <= 0):
            return dict(row or {})
        r["unit_price"] = up
        r["total"] = tot
    elif has_tot and not has_up:
        tot = _cents(total)
        if _custom_lines.is_custom(r) and tot <= 0:
            return dict(row or {})
        r["total"] = tot
        r["unit_price"] = _cents_div(tot, qty) if qty else tot
    elif has_up and has_tot:
        up = _cents(unit_price)
        tot = _cents(total)
        if _custom_lines.is_custom(r) and tot <= 0:
            return dict(row or {})
        r["unit_price"] = up
        r["total"] = tot
    else:
        return r
    r["price_override"] = True
    # Never put "override" into customer-facing description/notes.
    return r


def _merge_line_price_edits(original: list, edited_rows: list) -> list:
    """Apply data_editor unit_price/total changes; mark only changed lines."""
    out: list[dict] = []
    for i, row in enumerate(original or []):
        base = dict(row or {})
        if i >= len(edited_rows or []):
            out.append(base)
            continue
        ed = edited_rows[i] or {}
        try:
            old_up = float(base.get("unit_price") or 0)
        except (TypeError, ValueError):
            old_up = 0.0
        try:
            old_tot = float(base.get("total") or 0)
        except (TypeError, ValueError):
            old_tot = 0.0
        try:
            new_up = float(ed.get("unit_price")) if ed.get("unit_price") not in (None, "") else old_up
        except (TypeError, ValueError):
            new_up = old_up
        try:
            new_tot = float(ed.get("total")) if ed.get("total") not in (None, "") else old_tot
        except (TypeError, ValueError):
            new_tot = old_tot
        up_changed = abs(new_up - old_up) > 0.009
        tot_changed = abs(new_tot - old_tot) > 0.009
        if not up_changed and not tot_changed:
            out.append(base)
            continue
        # Both widgets are always submitted. The field Ed edited wins so a
        # stale partner cannot leave unit × qty unequal to the total.
        field = str(ed.get("edited") or "")
        if up_changed and tot_changed and field == "total":
            out.append(_apply_line_price_override(base, total=new_tot))
        elif up_changed:
            out.append(_apply_line_price_override(base, unit_price=new_up))
        else:
            out.append(_apply_line_price_override(base, total=new_tot))
    return out


def _board_total(items: list) -> float:
    """Sum line totals, then half-up to cents once."""
    from money import sum_line_totals

    return sum_line_totals(items)


def _customer_print_items(items: list) -> list:
    """Copy lines for PDF/xlsx. Keep price_override so min-qty won't re-floor.
 Never add an 'override' label to description/notes.: $N HOLD rows are left out of the customer copy; the desk board keeps them.
 """
    import export_pdf as _export_pdf

    out = []
    for row in items or []:
        if _export_pdf.is_customer_hold_row(row or {}):
            continue
        r = dict(row or {})
        desc = str(r.get("description") or "")
        notes = str(r.get("notes") or "")
        # Safety: strip accidental override wording from customer fields.
        if re.search(r"\boverride\b", desc, re.I):
            r["description"] = re.sub(r"\s*[—\-–]?\s*\(?\boverride\b\)?", "", desc, flags=re.I).strip()
        if re.search(r"\boverride\b", notes, re.I):
            r["notes"] = re.sub(r"\s*[—\-–]?\s*\(?\boverride\b\)?", "", notes, flags=re.I).strip()
        out.append(r)
    return out


def _nudge_scale_items(items: list, factor: float) -> list:
    """Scale nudgeable lines by factor — except a tile min_qty floor never
 goes below min_qty × card rate on a downward nudge (factor<1): that line
 just sits out the nudge. An upward nudge may still raise it, re-pricing
 total as min_qty × the nudged unit_price rather than scaling the old
 (already-floored) total directly.

 price_override lines never nudge. Minimum lines never
 lower on a downward nudge unless Ed overrode that line directly.
 """
    out = []
    for row in items or []:
        r = dict(row)
        if _row_is_price_overridden(r):
            out.append(r)
            continue
        if _is_nudgeable_row(r):
            floor = r.get("min_qty_applied") if r.get("min_qty_applied") not in (None, "", False) else r.get("min_qty")
            floored = floor not in (None, "", False)
            if factor < 1 and r.get("min_total_applied"):
                # A dollar-minimum line (Drywall patch $N) does not go down either.
                out.append(r)
                continue
            if floored and factor < 1:
                # Downward nudge must not lower a minimum line (Ed 11:10 PM).
                out.append(r)
                continue
            for key in ("unit_price", "total", "price_low", "price_high"):
                if r.get(key) is None or r.get(key) == "":
                    continue
                try:
                    r[key] = round(float(r[key]) * factor, 2)
                except (TypeError, ValueError):
                    pass
            if floored:
                try:
                    r["total"] = round(float(floor) * float(r.get("unit_price") or 0), 2)
                except (TypeError, ValueError):
                    pass
        out.append(r)
    return out


def _nudge_stack_steps(current: int, delta_steps: int) -> int:
    """Each click adds another ±1 step (2%). No clamp — stacking."""
    return int(current or 0) + int(delta_steps)


def _nudge_factor_for_steps(steps: int) -> float:
    """Compound factor from Formula base: +2% → 1.02**n, −2% → 0.98**n."""
    n = int(steps or 0)
    if n == 0:
        return 1.0
    return (1.02 ** n) if n > 0 else (0.98 ** abs(n))


NUDGE_PERCENT_MIN, NUDGE_PERCENT_MAX = -50.0, 50.0


def _nudge_percent_label(pct: float) -> str:
    return f"Nudge {'+' if pct > 0 else ''}{pct:g}%"


def _nudge_current() -> tuple:
    """(factor, label, steps, typed percent). A typed percent ("I don't mind clicking the nudge button 5 times
 or just typing a percentage") is exact; the +/-2% buttons compound from the Formula base as before."""
    typed = float(st.session_state.get("nudge_percent") or 0)
    if typed:
        return 1.0 + typed / 100.0, _nudge_percent_label(typed), 0, typed
    steps = int(st.session_state.get("nudge_steps") or 0)
    pct = steps * 2
    return _nudge_factor_for_steps(steps), f"Nudge {'+' if pct > 0 else ''}{pct}%", steps, 0.0


def _job_minimum_on() -> bool:
    """"I'd like it to default for bid jobs." On unless the box on the quote is unticked.

 ET review of f1675c2c: a box only the code unticked for a $N HOLD board (job_minimum_auto_off set) counts as
 on, so the next Build that prices the board puts the minimum on before the box is drawn again; the board and the box
 agree. On the $N board itself the minimum adds nothing (job_minimum.apply skips an unpriced board)."""
    state = st.session_state
    if state.get(_JOB_MIN_AUTO_OFF) is not None:
        return True
    return bool(state.get("job_minimum_on", True))


def _with_job_minimum(items: list) -> list:
    """The board with Ed's $N bid-job minimum line put on, updated or taken off (job_minimum.apply)."""
    return _job_minimum.apply(items, on=_job_minimum_on())


_JOB_MIN_AUTO_OFF = "job_minimum_auto_off"  # the board the box was unticked for because it priced $N 


def _is_zero_estimate(d: dict | None) -> bool:
    """A $N estimate: a HOLD (or an empty board) with nothing priced. A priced board with a HOLD row is not $N."""
    if not d:
        return True
    try:
        return round(float(d.get("avg_formula") or 0), 2) == 0 and _board_total(list(d.get("items_formula") or [])) == 0
    except (TypeError, ValueError):
        return True


def _sync_job_minimum_box(d: dict | None) -> None:
    """ (Ed card ): the Bid job box shows unchecked on a $N HOLD estimate and checked by default for a
 priced bid job. Runs before the box is drawn. Unticked once per $N board, so a tick Ed puts on it stands; when the
 board prices, a box this code unticked goes back on. A box Ed unticked himself on a priced job stays off."""
    state = st.session_state
    state.setdefault("job_minimum_on", True)
    if _is_zero_estimate(d):
        board = last_estimate._norm_input((d or {}).get("job")) or ""
        if state.get(_JOB_MIN_AUTO_OFF) != board and state.get("job_minimum_on"):
            state["job_minimum_on"] = False
            state[_JOB_MIN_AUTO_OFF] = board
        return
    if state.pop(_JOB_MIN_AUTO_OFF, None) is not None:
        state["job_minimum_on"] = True


def _job_minimum_changed() -> None:
    """The box was ticked or unticked: figure the board's minimum line and total again, and the nudge on top of it."""
    d = st.session_state.get("sheet_data")
    if not _is_zero_estimate(d if isinstance(d, dict) else None) or not st.session_state.get("job_minimum_on"):
        # Ed's own untick stands (on a priced job, or on a $N board after he ticked it); a tick on a $N board keeps the
        # auto-off mark, so the next priced Build still counts the box as on.
        st.session_state.pop(_JOB_MIN_AUTO_OFF, None)
    if not isinstance(d, dict) or not d.get("items_formula"):
        return
    rows = _with_job_minimum(list(d.get("items_formula") or []))
    total = _board_total(rows)
    d["items_formula"] = rows
    d["avg_formula"] = total
    if not _quote_is_hold(d):
        d["avg_blended"] = total
    st.session_state["sheet_data"] = d
    st.session_state["nudge_base_items"] = [dict(x) for x in rows]
    st.session_state.pop("export", None)
    _nudge_reapply(rows)


def _nudge_reapply(items: list) -> None:
    """Put the current nudge (buttons or typed percent) back on fresh Formula rows; no nudge clears the adjusted board."""
    factor, label, steps, typed = _nudge_current()
    if (not steps and not typed) or not items:
        st.session_state.pop("adjusted", None)
        return
    nudged = _with_job_minimum(_nudge_scale_items(items, factor))  # a nudge down never takes a bid job under the minimum
    adjusted = {"items": nudged, "total": _board_total(nudged), "label": label, "nudge_steps": steps}
    if typed:
        adjusted["nudge_percent"] = typed
    st.session_state["adjusted"] = adjusted


def _nudge_apply_percent(d: dict, percent: float) -> None:
    """Set the nudge to a typed percent of the Formula lines (0 clears it). Replaces any +/-2% clicks."""
    pct = max(NUDGE_PERCENT_MIN, min(NUDGE_PERCENT_MAX, round(float(percent or 0), 2)))
    base = st.session_state.get("nudge_base_items")
    if not base:
        base = [dict(x) for x in (d.get("items_formula") or [])]
        st.session_state["nudge_base_items"] = base
    st.session_state["nudge_steps"] = 0
    if not pct:
        st.session_state.pop("nudge_percent", None)
        st.session_state.pop("adjusted", None)
        return
    st.session_state["nudge_percent"] = pct
    _nudge_reapply(base)


def _nudge_apply_lab(d: dict, delta_steps: int) -> None:
    """Stack ±2% on Formula lines into session adjusted. delta_steps is +1 or -1 per click."""
    st.session_state.pop("nudge_percent", None)  # a button click goes back to 2% steps
    steps = _nudge_stack_steps(st.session_state.get("nudge_steps") or 0, delta_steps)
    base = st.session_state.get("nudge_base_items")
    if not base:
        base = [dict(x) for x in (d.get("items_formula") or [])]
        st.session_state["nudge_base_items"] = base
    if steps == 0:
        st.session_state["nudge_steps"] = 0
        st.session_state.pop("adjusted", None)
        return
    factor = _nudge_factor_for_steps(steps)
    nudged = _with_job_minimum(_nudge_scale_items(base, factor))
    total = _board_total(nudged)
    pct = steps * 2
    sign = "+" if pct > 0 else ""
    st.session_state["nudge_steps"] = steps
    st.session_state["adjusted"] = {
        "items": nudged,
        "total": total,
        "label": f"Nudge {sign}{pct}%",
        "nudge_steps": steps,
    }


def _blend_label(d: dict) -> str:
    if _quote_is_hold(d) or d.get("avg_blended") is None:
        return f"{LABEL_BLEND}  (n/a — fix HOLD)"
    return f"{LABEL_BLEND}  ({_board_money(d['avg_blended'])})"


def _commit_line_price_overrides(d: dict, edited_rows: list) -> None:
    """Write unit-price / line-total edits into sheet + nudge base; keep overrides on re-nudge."""
    original = list(d.get("items_formula") or [])
    merged = _with_job_minimum(_merge_line_price_edits(original, edited_rows))
    total = _board_total(merged)
    d["items_formula"] = merged
    d["avg_formula"] = total
    if not _quote_is_hold(d):
        d["avg_blended"] = total
    st.session_state["sheet_data"] = d
    # Keep Formula base for further nudge clicks, including override flags/prices.
    st.session_state["nudge_base_items"] = [dict(x) for x in merged]
    _nudge_reapply(merged)
    _note_rebuilt_latest_co(merged)


def _lpk(name: str) -> str:
    """ (Ed GO, Nov 22, 2026, 12:17 PM ET): the Set line price widget key for the board on screen.

 Each Build starts a new key set (name~N). The browser keeps the old panel's open state and typed numbers under the
 old keys, so the panel never comes back open with the previous board's prices on the run after Build (the build
 run draws it in another place on the page). The first board keeps the plain names."""
    gen = int(st.session_state.get("_lp_gen") or 0)
    return name if gen <= 0 else f"{name}~{gen}"


def _new_line_price_board() -> None:
    """: a Build closes Set line price, drops its boxes and moves to a fresh key set."""
    _clear_set_line_price_widgets()
    state = st.session_state
    for key in list(state.keys()):
        if str(key).startswith("set_line_price_open"):
            state.pop(key, None)
    state["_lp_gen"] = int(state.get("_lp_gen") or 0) + 1


def _close_line_price() -> None:
    """Close Set line price without writing the quote."""
    st.session_state[_lpk("set_line_price_open")] = False


def _clear_set_line_price_widgets() -> None:
    """Drop Set line price boxes so the next open reads the current line."""
    state = st.session_state
    state[_lpk("set_line_price_open")] = False
    state.pop("_lp_sig", None)
    for key in list(state.keys()):
        if str(key).startswith(("lp_unit_", "lp_total_", "lp_field_")):
            state.pop(key, None)


def _remember_line_price_field(index: int, field: str, qty: float) -> None:
    st.session_state[_lpk(f"lp_field_{index}")] = field
    if field == "unit":
        unit = st.session_state.get(_lpk(f"lp_unit_{index}"))
        if unit in (None, ""):
            return
        row = {"unit_price": _cents(unit)}
        st.session_state[_lpk(f"lp_total_{index}")] = (
            _line_total_for_qty(row, qty) if qty else row["unit_price"]
        )
        return
    total = st.session_state.get(_lpk(f"lp_total_{index}"))
    if total in (None, ""):
        return
    st.session_state[_lpk(f"lp_unit_{index}")] = (
        _cents_div(total, qty) if qty else _cents(total)
    )


def _apply_line_prices_click(items: list) -> None:
    """Write the typed prices, then close the editor."""
    d = st.session_state.get("sheet_data")
    if not isinstance(d, dict):
        _close_line_price()
        return
    edited_rows = []
    for i, row in enumerate(items):
        if not isinstance(row, dict):
            continue
        #the boxes start at the shown (nudged) price. Only a line Ed typed in is written; an untouched line
        # keeps its Formula price and stays nudgeable.
        touched = bool(st.session_state.get(_lpk(f"lp_field_{i}")))
        edited_rows.append(
            {
                "description": row.get("description") or "",
                "quantity": row.get("quantity"),
                "unit": str(row.get("unit") or ""),
                "unit_price": st.session_state.get(_lpk(f"lp_unit_{i}")) if touched else None,
                "total": st.session_state.get(_lpk(f"lp_total_{i}")) if touched else None,
                "edited": st.session_state.get(_lpk(f"lp_field_{i}")) or "",
            }
        )
    _commit_line_price_overrides(d, edited_rows)
    _close_line_price()


def _line_price_seed_rows(items: list) -> list:
    """ (Ed GO, Nov 22, 2026, 12:17 PM ET): the rows whose prices the grid is showing. With a nudge on, those are
 the nudged lines (same order and descriptions as the Formula board); otherwise the Formula lines."""
    adj = st.session_state.get("adjusted")
    nudged = list((adj or {}).get("items") or []) if isinstance(adj, dict) else []
    if len(nudged) == len(items) and all(
        str((a or {}).get("description") or "") == str((b or {}).get("description") or "")
        for a, b in zip(nudged, items)
    ):
        return [dict(r or {}) for r in nudged]
    return [dict(r or {}) for r in items]


def _render_line_price_editor(d: dict) -> None:
    """Board control: Ed sets unit price or line total on any single line.

 Each line lists the description, then Qty, Unit price, and Total.
 On a phone those three sit on their own rows so the price is not clipped.
 """
    items = list(d.get("items_formula") or [])
    if not items:
        return
    if not st.session_state.get(_lpk("set_line_price_open")):
        _clear_set_line_price_widgets()
    shown = _line_price_seed_rows(items)
    sig = (
        tuple(str(r.get("description") or "") for r in items),
        str(d.get("avg_formula")),
    )
    if st.session_state.get("_lp_sig") != sig:
        for i in range(len(items) + 40):
            st.session_state.pop(_lpk(f"lp_unit_{i}"), None)
            st.session_state.pop(_lpk(f"lp_total_{i}"), None)
            st.session_state.pop(_lpk(f"lp_field_{i}"), None)
        st.session_state["_lp_sig"] = sig
    # The open flag survives a price keystroke. Apply and Cancel close it.
    box = st.expander(
        "Set line price",
        expanded=False,
        key=_lpk("set_line_price_open"),
        on_change="rerun",
    )
    with box:
        st.caption("Nudge skips lines you set.")
        for i, r in enumerate(items):
            _tag = _custom_lines.board_tag(r)
            st.text(str(r.get("description") or "") + (f"  · {_tag}" if _tag else ""))
            qty = r.get("quantity")
            qty_txt = "" if qty in (None, "") else qty
            unit = str(r.get("unit") or "")
            seen = shown[i]                                     #: the price the grid shows, nudge included
            try:
                up0 = float(seen.get("unit_price") or 0)
            except (TypeError, ValueError):
                up0 = 0.0
            try:
                tot0 = float(seen.get("total") or 0)
            except (TypeError, ValueError):
                tot0 = 0.0
            #a line Ed has not typed in shows the grid's price now, written from here so the browser cannot
            # hand back an older number for the same box (a passed-in starting value loses to the browser's copy).
            if not st.session_state.get(_lpk(f"lp_field_{i}")):
                st.session_state[_lpk(f"lp_unit_{i}")] = up0
                st.session_state[_lpk(f"lp_total_{i}")] = tot0
            c_qty, c_up, c_tot = st.columns(3)
            with c_qty:
                st.text(f"Qty {qty_txt} {unit}".strip())
            price_qty = _priced_qty_for_override(r)
            with c_up:
                up_kwargs = {
                    "min_value": 0.0,
                    "format": "%.2f",
                    "step": 1.0,
                    "key": _lpk(f"lp_unit_{i}"),
                    "on_change": _remember_line_price_field,
                    "args": (i, "unit", price_qty),
                }
                st.number_input("Unit price", **up_kwargs)
            with c_tot:
                tot_kwargs = {
                    "min_value": 0.0,
                    "format": "%.2f",
                    "step": 1.0,
                    "key": _lpk(f"lp_total_{i}"),
                    "on_change": _remember_line_price_field,
                    "args": (i, "total", price_qty),
                }
                st.number_input("Total", **tot_kwargs)
        apply_col, cancel_col = st.columns(2)
        with apply_col:
            st.button(
                "Apply line prices",
                key="apply_line_prices",
                on_click=_apply_line_prices_click,
                args=(items,),
                width="stretch",
            )
        with cancel_col:
            st.button(
                "Cancel",
                key="cancel_line_prices",
                on_click=_close_line_price,
                width="stretch",
            )


def _show_estimate_pdf(pdf_bytes: bytes) -> None:
    """Draw each PDF page as a picture. The download button sits above this.

 A data-URI frame shows chrome-error here, and Android Chrome has no
 inline PDF viewer. Pages are rendered on this computer instead.
 """
    import pdf_pages

    try:
        pages = pdf_pages.pdf_to_pngs(pdf_bytes)
    except Exception:
        st.caption("Could not draw the PDF pages. The download is still above.")
        return
    if not pages:
        st.caption("Could not draw the PDF pages. The download is still above.")
        return
    for index, png in enumerate(pages, start=1):
        st.image(png, width="stretch")
        if len(pages) > 1:
            st.caption(f"Page {index} of {len(pages)}")


def _render_allowance_editor(d: dict) -> None:
    """Mark lines as allowances. Does not write unit price, line total, or the quote total."""
    import selections as _sel

    items = list(d.get("items_formula") or [])
    if not items:
        return
    with st.expander("Allowances", expanded=False):
        st.caption("Total does not change.")
        loaded = st.session_state.get("loaded_estimate") or {}
        existing = []
        if st.session_state.get("allowance_marks_set"):
            existing = list(st.session_state.get("allowance_marks") or [])
        elif loaded.get("xlsx"):
            try:
                existing = list(
                    _saved_estimates.read_snapshot(Path(loaded["xlsx"])).get("allowances") or []
                )
            except Exception:
                existing = []
        by_line = {}
        for row in existing:
            if isinstance(row, dict) and row.get("line") is not None:
                by_line[int(row["line"])] = row
        editor_src = []
        cats = ["(not an allowance)"] + list(_sel.CATEGORIES)
        for i, item in enumerate(items):
            prior = by_line.get(i) or {}
            cat = prior.get("category") if prior.get("category") in _sel.CATEGORIES else "(not an allowance)"
            editor_src.append(
                {
                    "description": item.get("description") or "",
                    "line_total": item.get("total"),
                    "category": cat,
                    "allowance": prior.get("amount"),
                }
            )
        edited = st.data_editor(
            pd.DataFrame(editor_src),
            width="stretch",
            hide_index=True,
            key="allowance_editor",
            disabled=["description", "line_total"],
            column_config={
                "description": st.column_config.TextColumn("Line", width="large"),
                "line_total": st.column_config.NumberColumn("Line price", format="$%.2f", disabled=True),
                "category": st.column_config.SelectboxColumn("Allowance category", options=cats, required=True),
                "allowance": st.column_config.NumberColumn("Allowance $", format="$%.2f", min_value=0.0),
            },
        )
        if st.button("Save allowances", key="save_allowances"):
            rows = edited.to_dict(orient="records") if hasattr(edited, "to_dict") else list(edited)
            marks = []
            for i, row in enumerate(rows):
                cat = str(row.get("category") or "")
                if cat not in _sel.CATEGORIES:
                    continue
                amount = row.get("allowance")
                if amount in (None, ""):
                    continue
                marks.append(
                    {
                        "line": i,
                        "description": items[i].get("description") if i < len(items) else "",
                        "category": cat,
                        "amount": amount,
                    }
                )
            marks = _sel.normalize_allowance_rows(marks)
            st.session_state["allowance_marks"] = marks
            st.session_state["allowance_marks_set"] = True
            xlsx = loaded.get("xlsx")
            if xlsx and Path(xlsx).is_file():
                try:
                    _sel.set_allowances(Path(xlsx), marks)
                except Exception as exc:
                    st.error(str(exc))
                    return
                st.success("Allowances saved. Line prices were not changed.")
            else:
                st.success("Allowances noted. They save with the estimate. Line prices were not changed.")


def _file_estimate_status(xlsx: object, fallback: object = "") -> str:
    """Open / Won / Lost from the saved file, so a Won job does not stay Open here."""
    status = str(fallback or "open").strip().casefold()
    stage = ""
    if xlsx:
        try:
            snap = _saved_estimates.read_snapshot(Path(str(xlsx)))
        except Exception:
            snap = {}
        if isinstance(snap, dict):
            if snap.get("status"):
                status = str(snap.get("status") or "").strip().casefold()
            stage = str(snap.get("stage") or "").strip().casefold()
    if status in {"won", "closed"} or stage == "won":
        return "Won"
    if status == "lost" or stage == "lost":
        return "Lost"
    return "Open"



def materials_hold_error(holds) -> str:
    """ / (2): the Create estimate gate, naming the rows on HOLD. The gate itself is unchanged."""
    rows = []
    for note in holds or []:
        text = re.sub(r"^HOLD\s*[—-]\s*", "", " ".join(str(note or "").split()))
        why, _sep, name = text.rpartition(" — ")
        row = f"{name} ({why})" if why else name
        if row and row not in rows:
            rows.append(row)
    if not rows:
        return "HOLD — confirm material usage/coverage and Build again before creating an estimate."
    return "HOLD — these Shop rows need Ed's answer before an estimate: " + "; ".join(rows) + "."


def materials_confirm_warning(holds) -> str:
    """ (11:17 AM ET, card ): "Shop HOLDs warn, not block." The estimate saves at the
 shown price; this one warning names the Shop rows to confirm before buying (the row naming of
 materials_hold_error)."""
    named = materials_hold_error(holds)
    lead = "HOLD — these Shop rows need Ed's answer before an estimate: "
    rows = named[len(lead):].rstrip(".") if named.startswith(lead) else "see the Shop takeoff"
    return f"Shop rows to confirm before buying (price not affected): {rows}."


MATERIALS_HOLD_MESSAGE = "HOLD — materials need Ed’s usage/coverage confirmation. See Shop takeoff."
ZERO_QUOTE_MESSAGE = (
    "Nothing to bill for this scope: no new work found. "
    "Add more detail if something's missing."
)
# The note is the blue info box. The desk theme's blueColor is slate, so a plain st.info reads light grey; this
# note alone gets Streamlit's standard blue info colors (Nov 20, 2026 retest). Display only.
ZERO_NOTE_KEY = "zero_quote_note"
ZERO_NOTE_CSS = (
    "<style>"
    f".st-key-{ZERO_NOTE_KEY} [data-testid=\"stAlertContainer\"]"
    "{background-color:rgba(28,131,225,0.1);color:rgb(0,66,128);}"
    f".st-key-{ZERO_NOTE_KEY} [data-testid=\"stAlertContainer\"] *{{color:rgb(0,66,128);}}"
    "</style>"
)
# (a): "Type a Job name first" is hidden by the browser once Job name has text (its Enter reruns only the header).
#fixed height (px) of the slot under Void this estimate for its confirm block (warning + Confirm void / Cancel).
VOID_SLOT_HEIGHT = 150
JOB_NAME_NOTE_KEY = "job_name_first_note"
JOB_NAME_NOTE_CSS = (
    "<style>"
    "[data-testid=\"stApp\"]:has(input[aria-label=\"Job name\"]:not(:placeholder-shown)) "
    f".st-key-{JOB_NAME_NOTE_KEY}{{display:none !important;}}"
    "</style>"
)
RETRY_QUOTE_MESSAGE = "That scope didn't come back as a quote. Try Build estimate again."
#Build estimate on a blank scope used to do nothing at all.
_UNREACHABLE_BITS = ("could not reach", "connection", "api error", "timed out", "xai_api")
# labor_slices.combine_runs sets this when every run finished but none had a line.
_NO_LINES_ERROR = "Combine produced no lines"


def _job_read_error() -> str:
    """Error from the last job read (Qwen), or ''."""
    try:
        import job_reader as _jr
    except Exception:
        return ""
    return str((getattr(_jr, "LAST_READ", None) or {}).get("error") or "")


def _empty_board_notice(formula, read_error: str = "") -> tuple[str, str]:
    """Pick the note for a Build that came back with no board lines.

 ("zero", ZERO_QUOTE_MESSAGE) when the engine ran clean and found no billable
 work; ("unreachable", "") when the model could not be reached; otherwise
 ("retry", RETRY_QUOTE_MESSAGE). Never changes a price.
 """
    err = str(getattr(formula, "last_error", None) or "")
    low = (err + " " + str(read_error or "")).casefold()
    if any(bit in low for bit in _UNREACHABLE_BITS):
        return "unreachable", ""
    if err == _NO_LINES_ERROR and not read_error and not list(getattr(formula, "items", None) or []):
        return "zero", ZERO_QUOTE_MESSAGE
    return "retry", RETRY_QUOTE_MESSAGE


def _guard_empty_build_notice(
    kind: str,
    note: str,
    *,
    submitted_job: str | None,
    built_job: str | None,
) -> tuple[str, str]:
    """: never show "Nothing to bill" for a result that did not come from a build of THIS submitted scope.

 When the submitted scope differs from the scope the empty result was built from (or no build completed
 for it), show the existing stale-board hint instead. Real zero-work scopes, unreachable errors, and
 retry notices are unchanged.
 """
    if kind != "zero":
        return kind, note
    sub = last_estimate._norm_input(submitted_job)
    built = last_estimate._norm_input(built_job)
    if not sub or not built or sub != built:
        return "stale", last_estimate.STALE_BOARD_MESSAGE
    return kind, note


def _scope_gap_text(job: str, items: list | None) -> str:
    """Asked scope with no matching line. Stays up after Nudge."""
    cov = _labor_slices.scope_coverage(job or "", items or [])
    labels = {
        "cleanout": "cleanout",
        "dumpster": "dumpster",
        "rewire": "rewire",
        "panel_200a": "panel",
        "repipe": "repipe",
        "water_heater": "water heater",
        "boiler": "boiler",
        "boiler_vent": "vent",
        "silver_roof": "silver roof",
        "permits": "permits",
        "trash_removal": "trash",
        "interior_doors": "interior doors",
        "baseboard": "baseboard",
        "switches": "switches",
        "outlets": "outlets",
        "toilet": "toilet",
        "sink_faucet": "sink faucet",
        "fan_circuit": "exhaust fan circuit",
    }
    missing = [labels.get(sid, str(sid).replace("_", " ")) for sid in (cov.get("missing") or [])]
    if "rewire" in missing and _pricing_engine.rewire_needs_living_sf(job or "", items):
        # Ed: the living-sf HOLD asks for the size; not "Still missing: rewire".
        missing.remove("rewire")
    if not missing:
        return ""
    text = "Still missing: " + ", ".join(missing) + "."
    try:
        note = _pricing_engine.baseboard_sheet_note(job or "")
    except Exception:
        note = ""
    if note and "baseboard" in text.casefold():
        text = f"{text} {note}"
    return text


def _show_scope_gaps(job: str, items: list | None) -> None:
    text = _scope_gap_text(job, items)
    if text:
        st.warning(text)


def _line_price_key(desc: object) -> str:
    """Exact description after whitespace normalize only. Case and punctuation count."""
    return re.sub(r"\s+", " ", str(desc or "")).strip()


def _snapshot_price_overrides(items: list | None) -> dict:
    out = {}
    for row in items or []:
        if not isinstance(row, dict) or not _row_is_price_overridden(row):
            continue
        out[_line_price_key(row.get("description"))] = {
            "unit_price": row.get("unit_price"),
            "total": row.get("total"),
            "quantity": row.get("quantity"),
        }
    return out


def _snapshot_qty_overrides(items: list | None) -> dict:
    """Typed quantities, keyed like a hand-set price. Description is the identity."""
    out = {}
    for row in items or []:
        if not isinstance(row, dict) or not row.get("qty_override"):
            continue
        out[_line_price_key(row.get("description"))] = {
            "quantity": row.get("quantity"),
            "scope_qty": row.get("qty_scope"),
        }
    return out


def _scope_count_changed(scope_qty: object, fresh_qty: object) -> bool:
    if scope_qty in (None, ""):
        return False
    try:
        return abs(float(scope_qty) - float(fresh_qty or 0)) >= 0.001
    except (TypeError, ValueError):
        return False


def _reapply_qty_overrides(items: list | None, snap: dict | None) -> list:
    """A typed quantity stays when this Build's scope count is the one it replaced.

 A different scope count drops the typed quantity and uses the new card qty.
 A hand-set price is left for the price pass. This pass does not clear it.
 """
    if not snap:
        return list(items or [])
    out = []
    for row in items or []:
        key = _line_price_key((row or {}).get("description"))
        prev = snap.get(key)
        if not prev:
            out.append(row)
            continue
        if isinstance(prev, dict):
            typed = prev.get("quantity")
            scope_qty = prev.get("scope_qty")
        else:
            typed = prev
            scope_qty = None
        if _scope_count_changed(scope_qty, (row or {}).get("quantity")):
            out.append(row)
            continue
        fresh = dict(row or {})
        fresh["quantity"] = typed
        fresh["qty_override"] = True
        if scope_qty not in (None, ""):
            fresh["qty_scope"] = scope_qty
        fresh["total"] = _line_total_for_qty(fresh, typed)
        out.append(fresh)
    return out


def _reapply_line_overrides(items: list | None, prior: list | None) -> list:
    """Build: typed qty first, then the hand-set price if the line is still here."""
    rows = _reapply_qty_overrides(items, _snapshot_qty_overrides(prior))
    return _reapply_price_overrides(rows, _snapshot_price_overrides(prior))


def _reapply_price_overrides(items: list | None, snap: dict | None) -> list:
    """A hand-set price stays while the line is still in the scope.

 A quantity change does not put the card price back. The hand unit price
 stays, and the line total follows the new quantity.
 """
    if not snap:
        return list(items or [])
    out = []
    for row in items or []:
        prev = snap.get(_line_price_key((row or {}).get("description")))
        if not prev:
            out.append(row)
            continue
        fresh = dict(row)
        try:
            old_qty = float(prev.get("quantity") or 0)
            new_qty = float(fresh.get("quantity") or 0)
            unit = float(prev.get("unit_price") or 0)
        except (TypeError, ValueError):
            out.append(row)
            continue
        fresh["unit_price"] = _cents(unit)
        if abs(old_qty - new_qty) < 0.001:
            try:
                fresh["total"] = _cents(prev.get("total"))
            except (TypeError, ValueError):
                fresh["total"] = _line_total_for_qty(fresh, new_qty)
        else:
            fresh["total"] = _line_total_for_qty(fresh, new_qty)
        fresh["price_override"] = True
        out.append(fresh)
    return out


def _board_money(value: object) -> str:
    """Display only. Does not change the number the quote stores."""
    from money import money as _cents

    if value in (None, ""):
        return ""
    amount = _cents(value)
    if amount is None:
        return str(value)
    return f"${amount:,.2f}"


QTY_HAND_PRICE_NOTE = (
    "Hand price dropped. Next Build keeps this quantity at the card price."
)


def _qty_hand_price_note(before: list, after: list) -> str:
    for old, new in zip(before or [], after or []):
        if (old or {}).get("price_override") and not (new or {}).get("price_override"):
            return QTY_HAND_PRICE_NOTE
    return ""


def _line_total_for_qty(row: dict, qty: object) -> float:
    from decimal import Decimal

    from money import money

    try:
        unit = Decimal(str((row or {}).get("unit_price") or 0))
        count = Decimal(str(qty or 0))
    except Exception:
        return 0.0
    got = money(unit * count)
    return float(got) if got is not None else 0.0


def _apply_quote_qty_edits(rows: list, quantities: list) -> list:
    """Remember the scope count this typed quantity replaced.

 A hand-set price stays. The line total is the hand unit price times the
 new quantity. A line with no hand price uses its card unit price.
 """
    source = list(rows or [])
    if len(source) != len(list(quantities or [])):
        return source
    out = []
    for row, new_qty in zip(source, quantities):
        base = dict(row or {})
        try:
            new = float(new_qty)
        except (TypeError, ValueError):
            out.append(base)
            continue
        if new < 0:
            new = 0.0
        try:
            old = float(base.get("quantity") or 0)
        except (TypeError, ValueError):
            old = None
        if old is not None and abs(old - new) < 0.001:
            out.append(base)
            continue
        stored = int(new) if new == int(new) else new
        new_total = _line_total_for_qty(base, stored)
        if _custom_lines.is_custom(base) and (new <= 0 or new_total <= 0):
            out.append(base)
            continue
        if base.get("qty_override") and base.get("qty_scope") not in (None, ""):
            scope_qty = base.get("qty_scope")
        else:
            scope_qty = old
        base["quantity"] = stored
        base["qty_override"] = True
        base["qty_scope"] = scope_qty
        base["total"] = new_total
        out.append(base)
    return out


def _quote_qty_changed(rows: list, updated: list) -> bool:
    if len(rows or []) != len(updated or []):
        return True
    for old, new in zip(rows or [], updated or []):
        if (old or {}).get("quantity") != (new or {}).get("quantity"):
            return True
        if bool((old or {}).get("price_override")) != bool((new or {}).get("price_override")):
            return True
    return False


def _store_quote_qty(rows: list) -> None:
    d = st.session_state.get("sheet_data")
    if not isinstance(d, dict):
        return
    d["items_formula"] = list(rows)
    total = _board_total(rows)
    d["avg_formula"] = total
    if not _quote_is_hold(d):
        d["avg_blended"] = total
    st.session_state["sheet_data"] = d
    base = st.session_state.get("nudge_base_items")
    qtys = [row.get("quantity") for row in rows]
    if isinstance(base, list) and len(base) == len(rows):
        st.session_state["nudge_base_items"] = _apply_quote_qty_edits(base, qtys)
    elif st.session_state.get("nudge_steps") or st.session_state.get("nudge_percent"):
        st.session_state["nudge_base_items"] = [dict(x) for x in rows]
    fresh = st.session_state.get("nudge_base_items")
    if fresh and (st.session_state.get("nudge_steps") or st.session_state.get("nudge_percent")):
        _nudge_reapply(fresh)
    _note_rebuilt_latest_co(rows)


def _render_quote_qty_editor(rows: list, *, key: str) -> None:
    import hashlib

    items = [row for row in (rows or []) if isinstance(row, dict)]
    if not items:
        return
    frame = pd.DataFrame(
        [
            {
                "description": row.get("description") or "",
                "quantity": 0 if row.get("quantity") in (None, "") else row.get("quantity"),
                "unit": row.get("unit") or "",
                "unit_price": row.get("unit_price") or 0,
                "total": row.get("total") or 0,
            }
            for row in items
        ]
    )
    note = st.session_state.pop("qty_hand_price_note", "")
    if note:
        st.caption(note)
    raw = "|".join(f"{row.get('description')}\t{row.get('quantity')}" for row in items)
    editor_key = key + "_" + hashlib.sha256(raw.encode()).hexdigest()[:12]
    edited = st.data_editor(
        frame,
        hide_index=True,
        width="stretch",
        num_rows="fixed",
        key=editor_key,
        disabled=["description", "unit", "unit_price", "total"],
        column_config={
            "description": st.column_config.TextColumn("Description", disabled=True),
            "quantity": st.column_config.NumberColumn("Qty", min_value=0),   #: no step=1 (it cut 1.5 to 1)
            "unit": st.column_config.TextColumn("Unit", disabled=True),
            "unit_price": st.column_config.NumberColumn("Unit price", format="$%,.2f", disabled=True),
            "total": st.column_config.NumberColumn("Total", format="$%,.2f", disabled=True),
        },
    )
    records = edited.to_dict(orient="records") if hasattr(edited, "to_dict") else list(edited)
    updated = _apply_quote_qty_edits(items, [rec.get("quantity") for rec in records])
    if _quote_qty_changed(items, updated):
        note = _qty_hand_price_note(items, updated)
        if note:
            st.session_state["qty_hand_price_note"] = note
        _store_quote_qty(updated)
        st.rerun()


def _board_display_rows(rows: list) -> "pd.DataFrame":
    out = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        qty = row.get("quantity")
        out.append(
            {
                "Description": row.get("description") or "",
                "Qty": "" if qty in (None, "") else qty,
                "Unit": row.get("unit") or "",
                "Unit price": _board_money(row.get("unit_price")),
                "Total": _board_money(row.get("total")),
            }
        )
    return pd.DataFrame(out)


def _render_phone_result(sheet: dict) -> None:
    qn = _loaded_quote_number()
    if qn:
        st.caption(f"Estimate {qn}")
    items = list(sheet.get("items_formula") or [])
    total = sheet.get("avg_blended")
    if _quote_is_hold(sheet) or total is None:
        st.metric("Total", "n/a")
    else:
        st.metric("Total", _board_money(total))
    _show_scope_gaps(str(sheet.get("job") or ""), items)
    st.caption(f"{len(items)} priced lines")
    _render_quote_qty_editor(items, key="phone_quote_qty")
    st.info("Finish on the computer. Open Estimator there to change lines and save the file.")


def _render_phone_photos() -> None:
    """Snap or pick a job photo. Saves into the job folder. Nothing is emailed."""
    import job_books
    import phone_job

    name = " ".join(str(st.session_state.get("customer_name") or "").split())
    address = " ".join(str(st.session_state.get("customer_address") or "").split())
    key = (st.session_state.get("books_job_key") or "").strip()
    year = st.session_state.get("books_year")
    if not name or not address or not key:
        st.caption("Add the customer and the address. The photo waits until this job has a folder.")
        return
    if not phone_job.job_photos_enabled():
        st.caption("Photos are off on this computer.")
        return
    found = None
    try:
        root, _source = job_books.resolved_books_root()
        if root is not None:
            found = job_books.find_job_folder(key, year=year, work="", root=root)
    except Exception:
        found = None
    if found is None or not found.is_dir():
        st.caption("The photo waits until this job has a folder.")
        return
    shot = st.camera_input("Snap a photo", key="est_phone_snap")
    upload = st.file_uploader(
        "Or pick a photo",
        type=["jpg", "jpeg", "png", "webp"],
        key="est_phone_upload",
    )
    blob = shot or upload
    if st.button("Save photo", key="est_phone_save_photo", width="stretch"):
        if blob is None:
            st.warning("Snap or pick a photo first.")
            return
        try:
            result = phone_job.save_job_photos(
                key,
                year=year,
                work="",
                files=[(getattr(blob, "name", None) or "photo.jpg", blob.getvalue())],
            )
        except phone_job.PhoneJobError as exc:
            st.error(str(exc))
            return
        saved = len(result.get("saved") or [])
        if saved:
            st.success("Saved the photo in this job.")
        for err in result.get("errors") or []:
            st.warning(str(err))


def _on_phone_shop_change() -> None:
    label = st.session_state.get("phone_shop_pick")
    pid = _PROFILE_BY_LABEL.get(label)
    if not pid:
        return
    if not app_users.may("app_settings"):          #: the shop profile is an app setting
        st.session_state["phone_shop_pick"] = shop_profile_label(shop_profile_from_file())
        st.toast(app_users.DENIED)
        return
    set_shop_profile(pid)
    load_rate_card.clear()
    st.session_state["shop_profile_select"] = label


def _render_phone_shop() -> None:
    """Shop profile on the phone estimate, before Build estimate."""
    if _env_profile:
        st.caption(f"Shop: {shop_profile_label(_env_profile)}")
        return
    current = st.session_state.get("shop_profile_select")
    if current in _PROFILE_LABELS:
        st.session_state.setdefault("phone_shop_pick", current)
    st.selectbox(
        "Shop profile",
        _PROFILE_LABELS,
        key="phone_shop_pick",
        on_change=_on_phone_shop_change,
        disabled=not app_users.may("app_settings"),                         # round 18 
    )


def _render_quote_lines(rows: list, *, edit_qty: bool = True) -> None:
    import html

    frame = _board_display_rows(rows)
    if frame.empty:
        return
    tags = [_custom_lines.board_tag(row) for row in rows or [] if isinstance(row, dict)]
    cards = []
    for n, record in enumerate(frame.to_dict(orient="records")):
        tag = tags[n] if n < len(tags) and len(tags) == len(frame) else ""
        cards.append(
            "<article class='trt-line-card'>"
            f"<p><strong>{html.escape(str(record['Description']))}</strong></p>"
            + (f"<p class='trt-hand-tag'><em>{html.escape(tag)}</em></p>" if tag else "") +
            f"<p>{html.escape(str(record['Qty']))} {html.escape(str(record['Unit']))}</p>"
            f"<p>Unit price {html.escape(str(record['Unit price']))}</p>"
            f"<p>Total {html.escape(str(record['Total']))}</p>"
            "</article>"
        )
    st.html("<div class='trt-line-cards'>" + "".join(cards) + "</div>")
    if edit_qty:
        _render_quote_qty_editor(rows, key="quote_qty")
        return
    st.dataframe(frame, width="stretch", hide_index=True)


def _customer_lines_for_build(formula_items, policy_rows, holds) -> list:
    """Customer lines for a rebuild .

 While any policy item is HOLD, keep the lines the labor engine already
 priced. quote_rows would drop a priced consumables line and write a $N
 HOLD line, including on an estimate that never had one. HOLD reasons stay
 on the takeoff for review. They do not change the customer lines.
 """
    items = [dict(row) for row in (formula_items or []) if isinstance(row, dict)]
    if holds or not items:
        # Test & Docs (2026-11-19): no labor line and no HOLD on the board means nothing was priced. A lone
        # "Fasteners & consumables" line hid the "Nothing to bill" note ("Remodel the bathroom").
        return items
    import shop_materials as _shop_materials

    return _shop_materials.quote_rows(items, list(policy_rows or []))


def _markup_for_build(prior_sheet: dict | None) -> int | str:
    """A new board starts at 15%. A rebuild keeps the percent already on that estimate."""
    sheet = prior_sheet or {}
    if not (sheet.get("items_formula") or []):
        return _materials_markup.DEFAULT
    stored = _materials_markup.stored_percent(sheet)
    if stored is None:
        return _materials_markup.DEFAULT
    return _materials_markup.store_percent(stored)


def _markup_to_store(kept) -> int | str:
    """Percent written on a rebuilt sheet. 0% stays 0. Blank or junk is 15%."""
    parsed, message = _materials_markup.parse_percent(kept)
    if message or parsed is None:
        return _materials_markup.store_percent(_materials_markup.NATIVE)
    return _materials_markup.store_percent(parsed)


def _restore_materials_markup_field(sheet: dict) -> None:
    """Show the saved percent. Opening an estimate does not reprice it."""
    stored = _materials_markup.stored_percent(sheet)
    if stored is None:
        st.session_state.pop("materials_markup", None)
        return
    st.session_state["materials_markup"] = _materials_markup.format_percent(stored)


def _apply_materials_markup_field(sheet: dict, raw: object) -> None:
    percent, message = _materials_markup.parse_percent(raw)
    if message or percent is None:
        return
    current = _materials_markup.stored_percent(sheet)
    baseline = current if current is not None else _materials_markup.NATIVE
    if percent == baseline:
        return
    updated, adjusted, _message = _materials_markup.commit_percent(
        sheet,
        percent,
        st.session_state.get("adjusted"),
    )
    st.session_state["sheet_data"] = updated
    if adjusted:
        st.session_state["adjusted"] = adjusted
    else:
        st.session_state.pop("adjusted", None)
    rows = list(updated.get("items_formula") or [])
    if rows:
        st.session_state["nudge_base_items"] = [dict(row) for row in rows]
    st.rerun()


def _render_results_header(sheet: dict) -> None:
    """Total and the one materials markup field. The percent is not printed."""
    total_col, markup_col = st.columns(2)
    with total_col:
        st.metric("Total", _board_money((sheet or {}).get("avg_formula")))
    with markup_col:
        if "materials_markup" not in st.session_state:
            stored = _materials_markup.stored_percent(sheet)
            show = stored if stored is not None else _materials_markup.DEFAULT
            st.session_state["materials_markup"] = _materials_markup.format_percent(show)
        raw = st.text_input("Materials markup %", key="materials_markup")
        _percent, message = _materials_markup.parse_percent(raw)
        if message:
            st.error("Markup must be 0% to 25%.")
        else:
            _apply_materials_markup_field(sheet, raw)


def _start_blank_estimate() -> None:
    """A desk blank press with no board: an empty estimate (Ed, Nov 21). The customer stays; nothing is priced and no
 engine runs (no Qwen, job reader, labor slices or takeoff). The Shop editor starts empty.: when a saved estimate is open, keep loaded_estimate (and its status keys / quote terms) and job_name so
 blank-start stays an edit of that same Q until New estimate is clicked.
 """
    state = st.session_state
    prior = state.get("sheet_data") if isinstance(state.get("sheet_data"), dict) else {}
    state["sheet_data"] = _custom_lines.empty_sheet(
        customer_name=str(state.get("customer_name") or ""),
        customer_address=str(state.get("customer_address") or ""),
        customer_phone=str(state.get("customer_phone") or ""),
        customer_notes=str(state.get("customer_notes") or ""),
        job_name=" ".join(str(state.get("job_name") or prior.get("job_name") or "").split()),
    )
    for key in ("adjusted", "export", "nudge_steps", "nudge_percent", "nudge_base_items", "takeoff_for_job", "takeoff_result",
                "takeoff_error", "takeoff_force",
                "payment_schedule", "first_payment_percent", "materials_footer", "materials_editor", "co_rebuilt_latest"):
        state.pop(key, None)
    _clear_set_line_price_widgets()
    if not state.get("loaded_estimate"):
        _clear_saved_quote_terms()


def _set_board_rows(rows: list) -> None:
    """Put these lines on the board and figure its total again. The nudge base follows; a nudge in use is applied
 again (it skips hand-priced lines)."""
    d = st.session_state.get("sheet_data")
    if not isinstance(d, dict):
        return
    d = _custom_lines.with_lines(d, _with_job_minimum(rows))
    st.session_state["sheet_data"] = d
    st.session_state["nudge_base_items"] = [dict(x) for x in d["items_formula"]]
    _nudge_reapply(d["items_formula"])
    _clear_set_line_price_widgets()
    _note_rebuilt_latest_co(d["items_formula"])


_CL_FIELDS = ("cl_desc", "cl_qty", "cl_unit", "cl_unit_price", "cl_total")


def _cl_key(name: str) -> str:
    """: the custom-line field key. It changes only when a line is refused: the form clears itself in the
 browser on the press (so the next line can be typed at once, even by a bot that never waits), and a browser does
 not take a value written back into a field its form just cleared, so a refused line comes back on fresh keys that
 start out holding exactly what was typed, each text in its own field. A line that goes in keeps the keys."""
    gen = int(st.session_state.get("cl_gen") or 0)
    return name if gen <= 0 else f"{name}_r{gen}"


def _add_custom_line_click() -> None:
    """: the form clears itself in the browser the moment Add line is pressed (clear_on_submit), so this
 never writes the fields back on success. A write here reached the browser only when the (slow) page run ended and
 landed on top of the next line already being typed.: Quantity, Unit price and Line total are plain text boxes read here (no number box formatting, no -/+
 steppers in the Tab order, no 1.5 -> 1.51 -> 1.515 redraws while typing). Blank quantity = 1, blank unit = each.: a refused line writes no field either and the fields keep their keys for good ( moved
 the box to fresh keys, which redrew every field under typing already going into the next one).

 no browser script touches the fields any more (the key guard
 replayed held keys over edits). A line that goes in writes no field (the form cleared itself on the press). A
 refused line moves the box to fresh keys holding the texts just read (see _cl_key); this callback is the only
 place a field is ever written, and only for a refusal."""
    state = st.session_state
    texts = {k: "" if state.get(_cl_key(k)) is None else str(state.get(_cl_key(k))) for k in _CL_FIELDS}
    problem = _custom_lines.unreadable_number(
        {"Quantity": texts["cl_qty"], "Unit price": texts["cl_unit_price"], "Line total": texts["cl_total"]})
    row = None
    if not problem:
        total = texts["cl_total"].strip()
        total_value = _custom_lines._decimal(total)
        row, problem = _custom_lines.make_line(
            texts["cl_desc"], texts["cl_qty"].strip() or 1,             #: blank qty = 1
            unit_price=texts["cl_unit_price"].strip() or None,
            total=total if total_value not in (None, 0) else None,
            unit=texts["cl_unit"].strip() or _custom_lines.DEFAULT_UNIT,
        )
    state["custom_line_open"] = True
    if problem:
        state["cl_problem"] = problem
        state["cl_refused"] = int(state.get("cl_refused") or 0) + 1
        old = {k: _cl_key(k) for k in _CL_FIELDS}
        state["cl_gen"] = int(state.get("cl_gen") or 0) + 1
        for k in _CL_FIELDS:
            state.pop(old[k], None)
            state[_cl_key(k)] = texts[k]
        return
    state.pop("cl_problem", None)
    d = state.get("sheet_data") or {}
    _set_board_rows(list(d.get("items_formula") or []) + [row])


def _remove_custom_line_click(line_id: str) -> None:
    d = st.session_state.get("sheet_data") or {}
    _set_board_rows(_custom_lines.remove(list(d.get("items_formula") or []), line_id))


CL_QTY_HINT = "blank = 1"
CL_UNIT_HINT = f"blank = {_custom_lines.DEFAULT_UNIT}"
CL_TOTAL_HINT = "blank = quantity x unit price"


def _custom_line_fields() -> None:
    """The custom-line form (its own form, nothing redraws until Add line;: clear_on_submit, no field
 is ever written on a page run;: plain text boxes, read on Add line, the problem shown under the button).: one fixed key per field (never moved), autocomplete off (a browser's list of earlier entries drops over
 the field below, where the next click lands), and hints that cannot pass for typed values (a "1" in
 Quantity looked typed)."""
    with st.form("custom_line_form", border=False, enter_to_submit=False, clear_on_submit=True):
        st.text_input("Description", key=_cl_key("cl_desc"), placeholder="e.g. Haul away the old shed", autocomplete="off")
        q_col, u_col = st.columns(2)
        with q_col:
            st.text_input("Quantity", key=_cl_key("cl_qty"), placeholder=CL_QTY_HINT, autocomplete="off")
        with u_col:
            st.text_input("Unit", key=_cl_key("cl_unit"), placeholder=CL_UNIT_HINT, autocomplete="off")
        p_col, t_col = st.columns(2)
        with p_col:
            st.text_input("Unit price", key=_cl_key("cl_unit_price"), placeholder="e.g. 19.99", autocomplete="off")
        with t_col:
            st.text_input("Line total (optional)", key=_cl_key("cl_total"), placeholder=CL_TOTAL_HINT, autocomplete="off")
        st.form_submit_button("Add line", key="cl_add", on_click=_add_custom_line_click, width="stretch")


_cl_dialog_drawn = [False]      # (b): this page run already drew the custom-line dialog (the module runs again)


def _close_custom_line_box() -> None:
    st.session_state.pop("cl_dialog", None)
    st.session_state.pop("cl_problem", None)


def _cancel_custom_line_box() -> None:
    """: close the custom-line dialog without adding a line and discard any mid-entry typing."""
    _clear_custom_line_dialog_state()


def _open_custom_line_box() -> None:
    st.session_state["cl_dialog"] = True
    st.session_state["custom_line_open"] = True


@st.dialog("Add a custom line", width="large", dismissible=False)
def _custom_line_dialog() -> None:
    """ the box is a dialog. Add line
 runs only this dialog (fast), never the whole page, so nothing above it can move, close, or redraw the fields while
 the next line is typed (a slow page run used to remount the form mid-typing: the cursor fell out, the page scrolled
 and the next click landed on another field or the board). The board picks up the lines when the dialog closes."""
    d = st.session_state.get("sheet_data") or {}
    custom = [row for row in (d.get("items_formula") or []) if _custom_lines.is_custom(row)]
    st.caption("Your own line and price, above $0. The card, the nudge and the materials markup leave it as typed. "
               "A typed line total stays exact; leave it blank to use quantity times unit price.")
    _custom_line_fields()
    # One status line of the same height whatever it says (a list or an error that grew the dialog re-centred it and
    # moved every field under the pointer). The dialog closes only with Done (a stray click outside never closes it).
    problem = st.session_state.get("cl_problem")
    if problem:
        st.markdown(f":red[**Not added.** {problem}]")
    elif custom:
        last = custom[-1]
        st.markdown(f"Added {len(custom)}: last {last.get('description')} · {_board_money(last.get('total'))}. "
                    "Press Done to see them on the board.")
    else:
        st.markdown("Press Done to see your lines on the board.")
    c_cancel, c_done = st.columns(2)
    with c_cancel:
        if st.button("Cancel", key="cl_cancel", width="stretch"):
            _cancel_custom_line_box()
            st.rerun()
    with c_done:
        if st.button("Done", key="cl_done", type="primary", width="stretch"):
            _close_custom_line_box()
            st.rerun()


@st.fragment
def _custom_line_opener() -> None:
    """: the button that opens the dialog runs only this piece, never the whole (slow) page. Opening it used
 to run the page; on the lab the dialog showed while that run went on, and lines typed in it then were merged.
 (b): the dialog is drawn by its host at the top of the page (_custom_line_dialog_host); it is drawn here
 only if the host did not draw it in this run."""
    st.button("Add a custom line", key="cl_open", on_click=_open_custom_line_box, icon=":material/add:")
    if st.session_state.get("cl_dialog") and not _cl_dialog_drawn[0]:
        _custom_line_dialog()
    _cl_dialog_drawn[0] = False     # (r8): clear per-run flag so a later fragment-only run can still open it


def _custom_line_dialog_host() -> None:
    """ the Add a custom line dialog closed on a page run. A page run hides an open
 dialog until the run draws it again, and it was drawn deep in the board, so on the lab it was gone for most of a
 25-35 s run. A page run now draws it here, at the top of the desk Estimator page, so it is back at once. Opening
 it (the opener's own fragment run) and Add line (the dialog's own run) are unchanged. Desk only, and only with a
 board on the screen."""
    if st.session_state.get("cl_dialog") and isinstance(st.session_state.get("sheet_data"), dict):
        _cl_dialog_drawn[0] = True
        _custom_line_dialog()



def _estimator_header_fields() -> None:
    """The Estimator's header: Past customers, Customer, Site address, Phone, Email, Job name (and the CRM link on a
 loaded estimate). (b): the desk runs it as a fragment (_estimator_header_fragment)."""
    saved_names = customer_store.names()
    if not app_users.may_real():                     #: a TEST-only sign-in picks TEST customers only
        saved_names = [n for n in saved_names if app_users.may_touch(n)]
    with st.container(border=True):
        past_pick = st.selectbox(
            "Past customers",
            options=saved_names,
            index=None,
            placeholder="Pick a past customer to fill the name",
            key="customer_past_pick",
        )
        if past_pick and past_pick != st.session_state.get("_customer_pick_applied"):
            st.session_state.customer_name = past_pick
            st.session_state._customer_pick_applied = past_pick
            picked = customer_store.lookup(past_pick) or {}
            st.session_state.customer_address = picked.get("address") or ""
            st.session_state.customer_email = picked.get("email") or ""
            st.session_state.customer_phone = picked.get("phone") or ""
            st.session_state.customer_applied = picked.get("name") or past_pick
            st.rerun()
        customer_name = st.text_input(
            "Customer",
            placeholder="Type the customer name",
            key="customer_name",
            autocomplete="off",         # round 11: no browser autofill list gluing old names onto the box
            on_change=_apply_saved_customer,
        )
        customer_address = st.text_area(
            "Site address",
            height=70,
            placeholder="123 Main St, Philadelphia, PA",
            key="customer_address",
            on_change=_autosave_customer_address,
        )
        st.text_input(
            "Phone (optional)",
            placeholder="(555) 010-0100",
            key="customer_phone",
        )
        st.text_input(
            "Email",
            placeholder="customer@example.com",
            key="customer_email",
            on_change=_autosave_customer_email,
        )
        # Blank estimate (Ed, Nov 21) /: the estimate's own name (desk and phone), required only on a blank
        # estimate. Not the scope box: the scope box is for Builds only, and Job name is never sent to Qwen as scope.
        st.text_input("Job name", placeholder="Shed haul-away", key="job_name", autocomplete="off")
        _loaded_for_crm = st.session_state.get("loaded_estimate")
        if _loaded_for_crm:
            if "crm_customer_id" not in st.session_state:
                st.session_state["crm_customer_id"] = str(_loaded_for_crm.get("customer_id") or "").strip()
            st.text_input("CRM customer link", placeholder="C-0001", key="crm_customer_id")


# (b): a change in the header reruns only the header. Picking a past customer still reruns the whole page
# (st.rerun is app-wide), as before.
_estimator_header_fragment = st.fragment(_estimator_header_fields)


def _where_this_saves_picked() -> None:
    """: a Work folder pick (or a typed name) asks for one whole-page redraw after this block's own run."""
    st.session_state["_where_this_saves_pick_rerun"] = True


def _revision_hint(job_key: str, year: object, work: str) -> str:
    """ (a): the plain note shown before a save when the chosen work folder already has an estimate, so Create
 estimate files the next revision (R2, R3,...) of that quote. Display only: it reads the folder, never writes."""
    key = (job_key or "").strip()
    slug = _job_books._normalize_work_slug(work or "")
    if not key or not slug or overhead_bucket(key) or _job_books.is_change_order_work(slug):
        return ""
    try:
        base = books_root(require=False)
        if base is None:
            return ""
        folder = base / year_from_job_key(key, year=year) / "jobs" / key / slug / "estimates"
        found = sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() == ".xlsx")
    except (JobBooksError, OSError):
        return ""
    if not found:
        return ""
    import job_quote_book

    revs = [max(job_quote_book.revision_from_filename(p.name), 1) for p in found]
    quote = ""
    for p in found:
        quote = str(_saved_estimates.read_snapshot(p).get("quote_number") or "").strip()
        if quote:
            break
    quote = re.sub(r"-R\d+$", "", quote, flags=re.IGNORECASE)
    of = f" of {quote}" if quote else ""
    return f"Saves as revision R{max(revs) + 1}{of}: the {slug} folder already has an estimate."


def _matching_folders_note(matches: list) -> str:
    """Round 10 (review L4): plain words for the two-or-more matching folders note. Same place, same rule."""
    names = ", ".join(str(m) for m in matches)
    return (f"This job already has folders for this work: {names}. Pick one under Work folder above to save this "
            "estimate there as a revision, or leave New work folder to keep it separate.")


def _fragment_only_run() -> bool:
    """This script run is a fragment run (a fragment's own widget), not a whole-page run."""
    from streamlit.runtime.scriptrunner import get_script_run_ctx

    ctx = get_script_run_ctx()
    return bool(ctx is not None and getattr(ctx, "fragment_ids_this_run", None))


def _house_from_header_boxes() -> str:
    """ / (round 24): the header boxes are their own fragment ( b), so typing a customer and address
 reruns only them and the house (books_job_key) was worked out only on a whole-page run: before Build, Where this
 saves listed the folders of the house the page had before (a blank customer's). When this box runs on its own (it
 is opened or closed), the house is worked out from the boxes now, the same way a whole-page run does it. A loaded
 estimate's house and a pending job's house stay pinned. A pick made for another house is dropped (round 23
 ). Returns the folder note resolve_job_folder gives, or ""."""
    loaded = st.session_state.get("loaded_estimate") or {}
    if str(loaded.get("job_key") or "").strip() or _pending_estimate_job().get("job_key"):
        return ""
    auto_last = last_name_from_customer(st.session_state.get("customer_name") or "")
    st.session_state.books_last_name = auto_last
    _resolved = resolve_job_folder(
        None,
        st.session_state.get("books_year") or _date.today().year,
        auto_last,
        st.session_state.get("customer_address") or "",
    )
    st.session_state.books_job_key = _resolved["key"]
    _drop_work_pick_from_another_house(st.session_state.get("books_job_key"), loaded=False)
    return _resolved.get("message") or ""


def _where_this_saves(resolve_message: str = "") -> None:
    """The desk's Where this saves box: the Work folder pick and the save captions.: the box keeps its open / closed state in session state ("books_where_open"), so a rerun no longer closes
 it. It runs as a fragment (_where_this_saves_fragment): opening or closing it reruns only this block, never the
 whole page. A Work folder pick still redraws the whole page once, so the save button below matches the folder.
 (a): under the box, a plain note when the chosen folder already has an estimate (the save is a revision).
 The phone view never draws it."""
    if _fragment_only_run():
        resolve_message = _house_from_header_boxes() or resolve_message
    with st.expander("Where this saves", expanded=False, key="books_where_open", on_change="rerun"):
        if resolve_message:
            st.caption(resolve_message)
        _wf = _work_folder_state(st.session_state.books_job_key, st.session_state.books_year)
        _default_slug = _wf["default_slug"]
        _inners = _wf["inners"]
        _preferred = _wf["preferred"]
        _new_label = "New work folder"
        _options = list(_inners)
        if _new_label not in _options:
            _options.append(_new_label)
        _current = (st.session_state.get("books_work") or "").strip()
        # (Nov 30 2026): the name New work folder computed last run is not a folder on disk; listing it
        # made a phantom "basement-2". A typed name or a loaded estimate's folder is still listed.
        _new_slug_shown = st.session_state.get("books_work_picker") in (None, _new_label) and (
            _current == str(st.session_state.get("books_work_new_slug") or "")
        )
        if _current and _current not in _inners and _current != _new_label and not _new_slug_shown:
            _options = [_current] + _options
        if _current and _current in _options:
            _preselect = _current
        elif _preferred.get("selected"):
            _preselect = str(_preferred["selected"])
        else:
            _preselect = _new_label
        _fresh_pick = bool(st.session_state.pop("_books_work_picker_fresh", False))
        if _fresh_pick:
            # after New estimate the box still showed the last estimate's
            # folder (bilco-door-install-2) and sent it back, so the next estimate saved as a revision there. The
            # first draw after New estimate sets the box to what a fresh page picks, so the browser shows it too.
            st.session_state["books_work_picker"] = _preselect if _preselect in _options else _new_label
        _picked = st.selectbox(
            "Work folder",
            options=_options,
            index=0 if _fresh_pick else (_options.index(_preselect) if _preselect in _options else len(_options) - 1),
            accept_new_options=True,
            key="books_work_picker",
            on_change=_where_this_saves_picked,
        )
        if _picked == _new_label:
            # Nov 30 2026: New work folder never files into a folder that is already there (it was the scope's
            # first work word, so a Bilco "basement door" became revision R2 of the basement estimate).
            _chosen_slug = _job_books.fresh_work_slug(
                _default_slug, _inners, str(st.session_state.get("job_name") or "")
            )
            #a TEST estimate saves flat into the TEST sandbox, never into a work folder.
            if _is_test_name(st.session_state.get("customer_name")):
                st.caption("TEST estimate: saved to the TEST folder")
            else:
                st.caption(f"Saves in a new folder: {_chosen_slug}")
            st.session_state["books_work_new_slug"] = _chosen_slug
        else:
            _chosen_slug = _job_books._normalize_work_slug(_picked or "") or _default_slug
            st.session_state.pop("books_work_new_slug", None)
        st.session_state["books_work"] = _chosen_slug
        if _preferred.get("matches") and len(_preferred["matches"]) > 1:
            st.caption(_matching_folders_note(_preferred["matches"]))
        if _preferred.get("closed_warning"):
            st.caption("This job is marked closed. Saving will open it again.")
        st.caption("Saves with this job, as a spreadsheet and a PDF.")
        _books_ok, _books_line = _books_status_caption()
        if not _books_ok:
            st.error(_books_line)
        elif _books_line:
            st.caption(_books_line)
    _hint_work = str(st.session_state.get("books_work") or "")
    _hint_key = str(st.session_state.get("books_job_key") or "")
    if (
        not _is_test_name(st.session_state.get("customer_name"))
        and _update_target(_hint_key, _hint_work) is None      # the button already reads "Save as new revision (Rn)"
    ):
        _hint = _revision_hint(_hint_key, st.session_state.get("books_year"), _hint_work)
        if _hint:
            st.caption(_hint)
    if st.session_state.pop("_where_this_saves_pick_rerun", False) and _fragment_only_run():
        # A pick made in this box (its own fragment run) redraws the page once, so the save button below follows the
        # folder. On a page run the page is being drawn anyway: no second run (round 9: after New estimate the picker
        # reset fired this, and the extra page run ate the first Build press).
        st.rerun(scope="app")


#opening or closing the Where this saves box reruns only this block (desk only).
_where_this_saves_fragment = st.fragment(_where_this_saves)


def _render_custom_line_editor(d: dict) -> None:
    """Desk: add your own line and price, or remove one (by its id, as invoice rows are).: "Add a custom line" opens a dialog (see _custom_line_dialog); the old in-page expander's every redraw
 could remount the fields under the cursor. The hand lines and their Remove buttons stay on the page.: the opener is a fragment (opening the dialog runs only that piece).: no browser script on the
 dialog's fields."""
    items = list(d.get("items_formula") or [])
    _custom_line_opener()
    custom = [row for row in items if _custom_lines.is_custom(row)]
    for row in custom:
        line_col, remove_col = st.columns([4, 1])
        with line_col:
            st.caption(f"{_custom_lines.HAND_TAG} · {row.get('description')} · {_board_money(row.get('total'))}")
        with remove_col:
            st.button("Remove", key=f"cl_remove_{row.get('id')}", on_click=_remove_custom_line_click,
                      args=(str(row.get("id") or ""),), width="stretch")


def _custom_shop_editor(d: dict) -> dict:
    """The Shop editor on a blank-started board with no scope: Ed's own material rows only (PA 6% as today). The
 takeoff engine is never run for it."""
    prior = st.session_state.get("takeoff_result")
    result = _rebuild_takeoff_from_rows(list(d.get("materials_rows") or []), prior if isinstance(prior, dict) else {})
    st.session_state["takeoff_result"] = result
    return result


def _render_saved_quote(d: dict) -> None:
    # Formula-only (+ nudge). Index disabled across lab / trial / live.
    # Always strip Index/Recommended chrome so a legacy snapshot cannot revive it.
    d = _strip_defunct_index_chrome(d)
    with st.container(border=True):
        st.subheader(_board_header_title())
        _render_results_header(d)
        _render_quote_lines(list(d.get("items_formula") or []))
    _render_line_price_editor(d)


def _render_books_page() -> None:
    """Bank side, same window as the estimate. Sandbox post only."""
    import sys

    books_dir = Path(__file__).resolve().parent.parent / "books"
    if str(books_dir) not in sys.path:
        sys.path.insert(0, str(books_dir))
    import books_page

    ui_style.page_header("Books")
    with ui_style.desk_card(not ON_IPHONE, "books_main"):
        books_page.render()


desk_settle.mark_shown(page)

if not app_users.page_allowed(page):                  #: a page this role does not get is not drawn
    st.info(app_users.DENIED)
    _show_version()
    desk_run_log.finish(st.session_state)
    st.stop()

if page == "Estimator":
    st.session_state.setdefault("customer_applied", "")
    restore_estimator_form(st.session_state)
    _restore_last_estimate()
    if not ON_IPHONE:
        _custom_line_dialog_host()                      # (b): first, so a page run draws an open dialog at once

    ui_style.page_header("Estimator")
    if _LAB:
        st.caption("Philly prices are compare only.")
    #the banners sit in a slot so Build can redraw them for the board it just made.
    _board_banner_slot = st.empty()
    _render_board_banners(_board_banner_slot, st.session_state.get("sheet_data"))

    #TEST estimates in Saved estimates.: never a row whose file is gone.
    _all_saved = _saved_estimates.list_visible_estimates(include_test=True)
    if not app_users.may_real():          # round 19 (/343): a TEST-only sign-in lists only what it may open
        _all_saved = [rec for rec in _all_saved if _xlsx_allowed(rec.get("xlsx"))]
    saved_rows = _rows_with_files(_all_saved)
    _saved_labels = _saved_estimate_labels(_all_saved)
    #a picked row whose file was deleted used to drop out of the picker with no word.
    # The pick is the file's path, so a label that changed (opened today, new total, new status) keeps its row.
    _saved_paths = [path for _, path in _saved_labels]
    _pick_next = st.session_state.pop("saved_estimate_pick_next", None)
    if _pick_next and str(_pick_next) in _saved_paths:
        st.session_state["saved_estimate_pick"] = str(_pick_next)
    _picked_path = st.session_state.get("saved_estimate_pick")
    if _picked_path and str(_picked_path) not in _saved_paths:
        _resolved, _why = _resolve_saved_pick(_picked_path)          #: a label from an older list
        if _resolved and _resolved in _saved_paths:
            st.session_state["saved_estimate_pick"] = _resolved
        else:
            st.session_state["saved_estimate_pick"] = None   # off the list: reset (None reaches the browser)
            if _why == SAVED_FILE_GONE or (not _why and _gone_pick_notice(_picked_path)):
                st.session_state["saved_pick_notice"] = SAVED_FILE_GONE
            elif _why:
                st.session_state["saved_pick_notice"] = _why
    _remember_shown_labels(_saved_labels)
    _pick_notice = st.session_state.pop("saved_pick_notice", None)
    if _pick_notice:
        st.warning(_pick_notice)
    _void_notice = st.session_state.pop("void_estimate_notice", None)
    if _void_notice:
        st.success(_void_notice)
    st.caption("Open quotes stay 183 days; Didn't get stays 90.")
    if saved_rows:
        saved_box = st.expander(
            "Saved estimates",
            expanded=not ON_IPHONE,
        )
        with saved_box:
            picked = st.selectbox(
                "Saved estimates",
                options=_saved_paths,
                format_func=_saved_pick_label({path: label for label, path in _saved_labels}),
                index=None,
                placeholder="Type a name or pick a recent estimate",
                key="saved_estimate_pick",
                on_change=_on_saved_estimate_pick_change,
            )
            del picked
            #opening ran as part of one redraw and then asked for a second. As the button's callback the
            # estimate is loaded before the single redraw the click causes.
            st.button("Open this estimate", icon=":material/folder_open:", key="open_saved_estimate",
                      on_click=_open_picked_estimate)

    loaded = st.session_state.get("loaded_estimate")
    if loaded:
        if _loaded_is_stale(loaded):
            loaded = _refresh_loaded_estimate()  # /: the header follows the saved file
        # 16g: keyed, so form_lock can hide this section at the New estimate press (it sits above the header
        # boxes; when the late run removed it every box jumped up under the person's click).
        with st.container(border=True, key="trt_loaded_estimate"):
            st.markdown(_loaded_header(loaded))
            _bits = []
            if loaded.get("job_number"):
                _bits.append(f"Job {loaded['job_number']}")
            if loaded.get("quote_number"):
                _bits.append(str(loaded["quote_number"]))
            if loaded.get("invoice_number"):
                _bits.append(f"Invoice {loaded['invoice_number']}")   #: the number was never shown
            if _bits:
                st.caption(" · ".join(_bits))
            if loaded.get("has_invoice") or str(loaded.get("status") or "").casefold() == "invoiced":
                st.caption("Already invoiced. Another invoice starts on the Invoices page.")
                if st.button(
                    "Open invoices",
                    type="primary",
                    icon=":material/request_quote:",
                    key="invoice_from_est_dup",
                ):
                    st.session_state["sidebar_page"] = "Invoices"
                    st.rerun()
            else:
                file_label = _file_estimate_status(loaded.get("xlsx"), loaded.get("status"))
                if (
                    st.session_state.get("_status_xlsx") != loaded.get("xlsx")
                    or st.session_state.get("estimate_status") != file_label
                ):
                    st.session_state.estimate_status = file_label
                    st.session_state._status_xlsx = loaded.get("xlsx")
                st.segmented_control(
                    "Status",
                    options=["Open", "Won", "Lost"],
                    key="estimate_status",
                    on_change=_on_estimate_status,
                )
                lost = str(st.session_state.get("estimate_status") or "").casefold() == "lost"
                wonish = str(st.session_state.get("estimate_status") or "").casefold() == "won"
                if st.button(
                    "Create invoice",
                    type="primary",
                    icon=":material/request_quote:",
                    disabled=lost,
                    key="invoice_from_est",
                ):
                    choice = str(st.session_state.get("estimate_status") or "open").casefold()
                    if choice == "open":
                        try:
                            _saved_estimates.mark_status(Path(loaded["xlsx"]), "won")
                            loaded["status"] = "won"
                            st.session_state["loaded_estimate"] = loaded
                        except JobBooksError:
                            pass
                    _open_invoices_for_quote(_invoice_prefill_from_loaded(loaded))
                    st.rerun()
                if wonish:
                    try:
                        _render_accept_block(
                            Path(loaded["xlsx"]),
                            _saved_estimates.read_snapshot(Path(loaded["xlsx"])),
                            key_prefix=f"est_acc_{Path(loaded['xlsx']).name}",
                        )
                    except Exception as exc:
                        st.caption(f"Acceptance unavailable: {exc}")
            if draft_invoice.draft_invoice_enabled():
                if st.button(
                    "Make draft invoice",
                    icon=":material/receipt_long:",
                    key="make_draft_invoice",
                ):
                    st.session_state["draft_estimate_path"] = str(loaded.get("xlsx") or "")
                    st.session_state["show_draft_invoice"] = True
                    st.session_state["draft_invoice_open"] = True
                    _open_invoices_for_quote(_invoice_prefill_from_loaded(loaded))
                    st.rerun()
            st.caption("Work days are on Jobs. Punch items and signed change orders are filed from the phone.")
            if st.button("Open Jobs", key="est_open_jobs"):
                st.session_state["sidebar_page"] = "Jobs"
                st.rerun()
    if ON_IPHONE and "sheet_data" in st.session_state:
        last = st.session_state["sheet_data"]
        who = last.get("customer_name") or "Last quote"
        qn = _loaded_quote_number()
        with st.container(border=True, key="trt_last_quote"):          # 16g: hidden at the New estimate press
            if _quote_is_hold(last) or last.get("avg_blended") is None:
                st.metric(who, "n/a — fix HOLD")
            else:
                st.metric(who, _board_money(last["avg_blended"]))
            job_bit = str(last.get("job") or "").strip()
            if job_bit:
                st.caption(job_bit)
            st.caption(f"Last quote · {qn}" if qn else "Last quote")
    try:
        import rate_card_update

        if rate_card_update.is_due() and app_users.page_allowed("Rate card"):   # round 18 
            st.info(
                "Rate cards are due for the 2-month update. "
                "The next click is Rate card. This note does not change any prices."
            )
    except Exception:
        pass

    pending_name = st.session_state.get("customer_name")
    applied = st.session_state.get("customer_applied") or ""
    if pending_name and str(pending_name).strip():
        pending = " ".join(str(pending_name).split())
        if pending.casefold() != applied.casefold():
            rec = customer_store.lookup(pending)
            if rec:
                st.session_state.customer_address = rec.get("address") or ""
                st.session_state.customer_email = rec.get("email") or ""
                st.session_state.customer_phone = rec.get("phone") or st.session_state.get("customer_phone") or ""
                st.session_state.customer_applied = rec["name"]

    # (b): on the desk the header fields are one fragment, so a Customer / Site address / Job name change reruns
    # only them, never the whole 25-35 s page (that run locked the Build form and typing went to the wrong field). The
    # rest of the page reads them from session state on its next full run (Build, Create estimate,...), so the folder
    # and the save are always worked out from what is in the fields at that moment. The phone view draws them as before.
    if ON_IPHONE:
        _estimator_header_fields()
    else:
        _estimator_header_fragment()
    customer_name = st.session_state.get("customer_name") or ""
    customer_address = st.session_state.get("customer_address") or ""
    today = _date.today()
    loaded = st.session_state.get("loaded_estimate") or {}
    _pending_job = _pending_estimate_job()
    if loaded.get("year"):
        try:
            st.session_state.books_year = int(loaded["year"])
        except (TypeError, ValueError):
            st.session_state.books_year = today.year
    elif _pending_job.get("year"):
        try:
            st.session_state.books_year = int(_pending_job["year"])
        except (TypeError, ValueError):
            st.session_state.books_year = today.year
    else:
        st.session_state.books_year = today.year
    auto_last = last_name_from_customer(st.session_state.get("customer_name") or "")
    st.session_state.books_last_name = auto_last or str(_pending_job.get("last_name") or "")

    #while a saved estimate is loaded, keep its job_key/folder pinned even if
    # the form's customer name or address is edited. New estimate clears loaded_estimate
    # so the next Create resolves its own folder and cannot overwrite the previous file.
    _loaded_job_key = (loaded.get("job_key") or "").strip()
    _resolve_message = ""
    if _loaded_job_key:
        st.session_state.books_job_key = _loaded_job_key
    elif _pending_job.get("job_key"):
        st.session_state.books_job_key = str(_pending_job["job_key"])
        if _pending_job.get("work") and not (st.session_state.get("books_work") or "").strip():
            st.session_state["books_work"] = str(_pending_job["work"])
    else:
        _resolved = resolve_job_folder(
            None,
            st.session_state.books_year,
            auto_last,
            st.session_state.get("customer_address") or "",
        )
        st.session_state.books_job_key = _resolved["key"]
        _resolve_message = _resolved.get("message") or ""
    if not ON_IPHONE:
        _drop_work_pick_from_another_house(st.session_state.get("books_job_key"), loaded=bool(_loaded_job_key))

    if ON_IPHONE:
        st.text_area(
            "Scope of work",
            height=280,
            placeholder="Install toilet, customer supplies toilet.",
            key="job",
        )
    if ON_IPHONE:
        _render_phone_photos()
        _render_phone_shop()
        job = str(st.session_state.get("job") or "")
        with st.form("phone_estimate_form"):
            submitted = st.form_submit_button("Build estimate", type="primary", width="stretch")
    else:
        with st.form("job_form"):
            job = st.text_area(
                "Scope of work",
                height=120,
                placeholder="Install toilet, customer supplies toilet.",
                key="job",
            )
            submitted = st.form_submit_button("Build estimate", type="primary", width="stretch")
        # aid: one line per desk Estimator page run, off unless TRT_DESK_RUN_LOG=1 (no customer text).
        desk_run_log.note(st.session_state, build_pressed=bool(submitted))
        # Blank estimate (Ed, Nov 21): the note under Build for a blank scope, and the label hint (browser only; the
        # server decides from the submitted text).
        import blank_button

        blank_button.slot()
        blank_button.install()
        #the place under Build where the browser says "Board may be stale" for an edit to the scope box.
        import stale_hint

        stale_hint.slot()

    if not ON_IPHONE:
        _where_this_saves_fragment(_resolve_message)
    try:
        ensure_year(st.session_state.get("books_year") or today.year)
    except JobBooksError:
        pass

    _zero_quote = False
    _stale_empty_build = False
    # Blank estimate (Ed, Nov 21): the submitted scope text decides, spaces ignored, never the button's label (the
    # label is only a hint drawn by blank_button). A blank press never reaches Qwen, the job reader, the labor slices
    # or the takeoff engine.
    _blank_scope = bool(submitted and _custom_lines.is_blank_scope(job))
    if _blank_scope:
        _blank_action = _custom_lines.blank_press(
            on_phone=ON_IPHONE, board_items=(st.session_state.get("sheet_data") or {}).get("items_formula"),
            shop_rows=(st.session_state.get("sheet_data") or {}).get("materials_rows"),
        )
        if _blank_action == "phone":
            st.info(_custom_lines.PHONE_BLANK)          # no blank board on the phone; a board on screen stays
        elif _blank_action == "keep":
            st.info(_custom_lines.BOARD_KEPT)           # never wipe a priced board
        else:
            _start_blank_estimate()
            st.success(_custom_lines.STARTED)
    _model_ok = model_registry.is_off(model) or model in _working_model_names()
    if submitted and job.strip() and not _model_ok:
        st.error(model_registry.unreachable_message(model))
    if submitted and job.strip() and _model_ok and not model_registry.is_off(model) and qwen_ensure.is_cold():
        with st.spinner(qwen_ensure.WARMING_NOTE):      #: Qwen was asleep; wake it before the build starts
            try:
                qwen_ensure.ensure()
            except qwen_ensure.QwenStartError as _wake_exc:
                st.error(str(_wake_exc))
    if submitted and job.strip() and _model_ok:
        _prior_sheet = st.session_state.get("sheet_data") or {}
        _prior_items = list(_prior_sheet.get("items_formula") or [])
        # Blank estimate (ET review of a79d7fc): a Build that prices nothing leaves a board with custom lines as it
        # was, nudge included.
        _prior_nudge = {k: st.session_state.get(k) for k in ("adjusted", "nudge_steps", "nudge_percent", "nudge_base_items")}
        _kept_markup = _markup_for_build(_prior_sheet)
        st.session_state.pop("sheet_data", None)
        _clear_set_line_price_widgets()
        st.session_state.pop("adjusted", None)
        st.session_state.pop("export", None)
        st.session_state.pop("nudge_steps", None)
        st.session_state.pop("nudge_percent", None)
        st.session_state.pop("nudge_base_items", None)
        rate_text = build_rate_summary(rate_card, job=job)
        # Formula-only UI (Index disabled — use Nudge ±2%)
        col1 = st.container()
        col2 = None

        with col1:
            with st.container(border=True):
                st.subheader(_board_header_title())
                bar1 = st.progress(0, text="Building…")
                _lab_trace = _load_lab_quote_trace()
                if _lab_trace is not None:
                    _lab_trace.begin()

                _formula_kwargs = dict(
                    pricing_instruction=formula_instruction(
                        day_rate(rate_card),
                        paint_labor_only=str((rate_card or {}).get("profile") or "") == "paint_spackle",
                        full_home=str((rate_card or {}).get("profile") or "") == "full_home",
                    ),
                    job=job,
                    model_name=model,
                    n=1,
                    rate_text=rate_text,
                    rate_card=rate_card,
                    rules_profile=str((rate_card or {}).get("profile") or "") or None,
                )
                # Dual: 2× labor-slice Formula; combine no-dupe, average prices.
                n_slice = 2
                slice_runs = []
                _built_job: str | None = None
                _build_spinner = st.spinner("Building the estimate…")
                _build_spinner.__enter__()
                try:
                    for si in range(1, n_slice + 1):
                        def _tick(done: int, total: int, _si=si) -> None:
                            bar1.progress(
                                (_si - 1 + max(done, 1) / max(total, 1)) / n_slice,
                                text="Building…",
                            )

                        _slice_kwargs = {**_formula_kwargs, "on_progress": _tick}
                        if _lab_trace is not None:
                            _slice_kwargs["pass_label"] = _lab_trace.pass_label(si)
                        slice_runs.append(
                            _labor_slices.run_sliced(**_slice_kwargs)
                        )
                    dual_runs = [
                        (f"slice{i}", sr) for i, sr in enumerate(slice_runs, start=1)
                    ]
                    formula, _pick = _labor_slices.combine_runs(
                        job, dual_runs, rate_card=rate_card
                    )
                    _built_job = job
                    st.session_state["_lab_dual_pick"] = _pick
                finally:
                    bar1.empty()
                    _build_spinner.__exit__(None, None, None)
                # Explicit Build only: never reprice a restored/saved estimate.
                _new_materials = _takeoff_engine(reload=True).run_takeoff(job)
                _material_quote = _customer_lines_for_build(
                    list(formula.items or []),
                    _new_materials["rows"],
                    _new_materials.get("holds") or [],
                )
                #a paint job's Shop holds on paint supplies are covered by its Paint & supplies allowance
                #; they no longer hold Create estimate. Any other Shop hold still does.
                import shop_materials as _shop_holds

                _new_materials["holds"] = _shop_holds.holds_after_paint_allowance(
                    _new_materials.get("holds") or [], list(formula.items or []))
                _materials_hold = bool(_new_materials.get("holds"))
                _rows = _materials_markup.price_items(_material_quote, _kept_markup)
                # Hand-set prices win after the markup, so a typed line is not rescaled.
                _rows = _reapply_line_overrides(_rows, _custom_lines.for_reapply(_prior_items))
                # Blank estimate (Ed, Nov 21): custom lines are not scope. They are kept by id next to the new formula
                # lines, never matched by description, and Ed is told to check for doubles.
                _formula_rows = list(_rows)
                # ET review of a79d7fc (must fix): when the Build brings back no formula lines, the notices below
                # (size HOLD, gaps, Nothing to bill, model unreachable) work on the empty result as they always did,
                # and a board with custom lines is kept as it was afterwards (its own scope, lines and total).
                _keep_prior_board = _custom_lines.should_keep_prior_board(_formula_rows, _prior_items)
                if _formula_rows and not _keep_prior_board:
                    _rows, _kept_custom = _custom_lines.keep(_rows, _prior_items)
                    if _kept_custom:
                        st.warning(_custom_lines.kept_message(_kept_custom))
                if _rows:
                    _rows = _with_job_minimum(_rows)  # the $N bid-job minimum, its own line
                    formula.avg = _board_total(_rows)
                    formula.min_total = formula.avg
                    formula.max_total = formula.avg
                _empty_msg = unpriced_board_message(job) if not _rows else None
                _gap = _scope_gap_text(job, _rows) if not _rows else ""
                if _formula_rows and formula.avg is not None and _materials_hold:
                    st.warning(MATERIALS_HOLD_MESSAGE)
                if not _formula_rows:
                    # on an empty board the size HOLD is the answer, so it sits by the result,
                    # where the eye is after Build, first, ahead of the materials HOLD and "Nothing to bill". The top
                    # banner, about a screen above the Build button, was out of sight.
                    for _note in _loud_hold_notes(job, []):
                        st.error(_note)
                    if _materials_hold:
                        st.warning(MATERIALS_HOLD_MESSAGE)
                if _rows and formula.avg is not None:
                    if ON_IPHONE:
                        st.metric("Total", _board_money(formula.avg))
                    else:
                        st.session_state["materials_markup"] = _materials_markup.format_percent(
                            _kept_markup
                        )
                        _render_results_header(
                            {
                                "materials_markup": _markup_to_store(_kept_markup),
                                "items_formula": list(_rows),
                                "avg_formula": formula.avg,
                            }
                        )
                    _show_scope_gaps(job, _rows)
                    _render_quote_lines(_rows)
                elif _gap:
                    st.warning(_gap)
                elif _empty_msg:
                    st.write(_empty_msg)
                else:
                    _kind, _note = _empty_board_notice(formula, _job_read_error())
                    _result_job = getattr(formula, "built_job", None)
                    _kind, _note = _guard_empty_build_notice(
                        _kind,
                        _note,
                        submitted_job=str(st.session_state.get("job") if "job" in st.session_state else job),
                        built_job=_result_job if _result_job is not None else _built_job,
                    )
                    if _kind == "unreachable":
                        st.error(model_registry.unreachable_message(model))
                    elif _kind == "stale":
                        _stale_empty_build = True
                        st.warning(_note)
                    elif _kind == "zero":
                        _zero_quote = True
                        with st.container(key=ZERO_NOTE_KEY):
                            st.html(ZERO_NOTE_CSS)
                            st.info(_note)
                    else:
                        st.error(_note)

        class _SkipIndex:
            items = None
            avg = None
            last_error = None
            last_raw = None
        index = _SkipIndex()

        # a clean "Nothing to bill" Build kept no board, so
        # the Labor tab, "Add a custom line", the Bid job box and Create estimate never drew and a hand-priced job could
        # not be entered (Ed, Nov 29: hand lines can be added after Build). That empty board is now kept like an
        # unpriced one, for this scope, with nothing on it; the note above and the engine result are unchanged.
        _keep_sheet = bool(_rows and formula.avg is not None) or bool(_empty_msg) or bool(_gap) or _zero_quote
        if _keep_prior_board:
            # Nothing priced: the custom-line board stays as it was, not stored under the scope just tried, so the
            # browser still says "Board may be stale" for that scope.
            st.session_state["sheet_data"] = _prior_sheet
            for _key, _value in _prior_nudge.items():
                if _value is not None:
                    st.session_state[_key] = _value
            st.caption("No new lines came back for that scope, so your board is kept as it was.")
            _keep_sheet = False
        elif _stale_empty_build and _quote_exists(_prior_sheet):
            #a stale/mismatched empty result never wipes a displayed priced board.
            st.session_state["sheet_data"] = _prior_sheet
            for _key, _value in _prior_nudge.items():
                if _value is not None:
                    st.session_state[_key] = _value
            _keep_sheet = False
        if _keep_sheet:
            #a Shop HOLD no longer makes the quote a HOLD (Blended and the phone Total show the money)
            hold = _is_hold_items(_rows) or _cents(formula.avg) <= 0 or not _rows
            blended = None if hold else formula.avg
            st.session_state.pop("adjusted", None)
            st.session_state.pop("nudge_steps", None)
            st.session_state.pop("nudge_percent", None)
            st.session_state.pop("nudge_base_items", None)
            st.session_state.pop("export", None)
            st.session_state.pop("co_rebuilt_latest", None)
            st.session_state["sheet_data"] = {
                "customer_name": customer_name or "",
                "customer_address": customer_address or "",
                "customer_phone": st.session_state.get("customer_phone") or "",
                "job": job,
                # ET review of a79d7fc: the Job name stays with the board (the snapshot and Load read it from here).
                "job_name": " ".join(str(st.session_state.get("job_name") or _prior_sheet.get("job_name") or "").split()),
                "items_formula": list(_rows),
                "items_index": None,
                "avg_formula": formula.avg if _rows else 0,
                "avg_index": None,
                "avg_blended": blended,
                "customer_notes": st.session_state.get("customer_notes") or "",
                "materials_rows": None,
                "materials_holds": list(_new_materials.get("holds") or []),
                "materials_markup": _markup_to_store(_kept_markup),
            }
            #the banner at the top of the page was drawn before this Build, against the previous
            # board. Redraw it for the board just stored, so a fresh board never says "may be stale".
            _render_board_banners(_board_banner_slot, st.session_state["sheet_data"], holds=bool(_formula_rows))
            st.session_state.pop("payment_schedule", None)
            st.session_state.pop("first_payment_percent", None)
            st.session_state.pop("materials_footer", None)
            if not st.session_state.get("loaded_estimate"):
                _clear_saved_quote_terms()
            # last_estimate.json is written on Create estimate, not here.
            # (Ed GO 12:17 PM ET): a new board starts with Set line price closed, its boxes cleared and a fresh
            # key set, so the expander never comes back open after Build with the old board's numbers.
            _new_line_price_board()
            st.session_state["_just_built"] = True
            st.session_state.pop("takeoff_for_job", None)
            st.session_state.pop("takeoff_result", None)
        else:
            #a Build that keeps no board left the banner drawn before it, from the board open then (a
            # sized "12x12 bedroom" estimate hid "needs room size"). Redraw it for the scope just built, so its size
            # HOLD sits at the top, ahead of "Nothing to bill". Display only; the engine result is unchanged.
            _render_board_banners(_board_banner_slot, {"job": job, "items_formula": []}, holds=False)

    if not ON_IPHONE:
        #the scope box is in a form, so an edit never reaches the server before Build. The browser compares
        # it with the scope of the board on screen (after this run's Build, if any) and shows the stale note itself.
        import stale_hint

        _sheet_now = st.session_state.get("sheet_data")
        stale_hint.install(str(_sheet_now.get("job") or "") if _quote_exists(_sheet_now) else None)

    just_built = bool(st.session_state.pop("_just_built", False))
    if "sheet_data" not in st.session_state:
        if not (_zero_quote or _blank_scope):
            st.caption("Nothing quoted yet. Build estimate to price this scope.")
    elif ON_IPHONE:
        _render_phone_result(st.session_state["sheet_data"])
    if "sheet_data" in st.session_state and not ON_IPHONE:
        d = st.session_state["sheet_data"]
        _takeoff_job = (d.get("job") or "").strip()
        _prior_takeoff = st.session_state.get("takeoff_for_job")
        _force_takeoff = bool(just_built or st.session_state.pop("takeoff_force", False))
        if _prior_takeoff and _prior_takeoff != _takeoff_job:
            _force_takeoff = True
        takeoff = _run_shop_takeoff(
            _takeoff_job,
            st.session_state.get("customer_name") or d.get("customer_name") or "",
            force=_force_takeoff,
        )
        if takeoff is None and not _takeoff_job and d.get("build_mode") == _custom_lines.BUILD_MODE:
            takeoff = _custom_shop_editor(d)      # blank estimate: Ed's own Shop rows; no takeoff run
        #the tab bar had no identity of its own, so a redraw that moved it (a save message, a new warning above
        # it) made a new tab bar and the picked tab snapped away. A key keeps the picked tab across redraws.
        labor_tab, shop_tab = st.tabs(["Labor quote", "Shop takeoff"], key="quote_tabs")
        with labor_tab:
            _board_items = list(d.get("items_formula") or [])
            _show_scope_gaps(str(d.get("job") or ""), _board_items)
            if not _board_items:
                if not just_built:
                    _sheet_job = last_estimate._norm_input(d.get("job"))
                    _live_job = last_estimate._norm_input(st.session_state.get("job"))
                    if _sheet_job and _live_job and _sheet_job != _live_job:
                        st.warning(last_estimate.STALE_BOARD_MESSAGE)
                    else:
                        st.write(unpriced_board_message(d.get("job") or "") or "Nothing priced yet.")
            elif not just_built:
                _render_saved_quote(d)
            else:
                _render_line_price_editor(d)
            if _board_items:
                _render_allowance_editor(d)
            _render_custom_line_editor(d)            # blank estimate / custom one-off lines (Ed, Nov 21)
            d = st.session_state.get("sheet_data") or d

            _sync_job_minimum_box(d)  #: unchecked on a $N HOLD; checked by default on a priced bid job
            st.checkbox(
                f"Bid job: ${_job_minimum.DEFAULT_USD:,.0f} job minimum",
                key="job_minimum_on",
                on_change=_job_minimum_changed,
            )
            with st.expander(
                "Nudge markup (±2%)",
                expanded=False,
                key="nudge_markup_open",
                on_change="rerun",
            ):
                steps = int(st.session_state.get("nudge_steps") or 0)
                typed_pct = float(st.session_state.get("nudge_percent") or 0)
                pct = typed_pct if typed_pct else steps * 2
                sign = "+" if pct > 0 else ""
                n1, n2, n3, n4 = st.columns(4)
                with n1:
                    if st.button("−2%", key="nudge_minus"):
                        _nudge_apply_lab(d, -1)
                        st.rerun()
                with n2:
                    if st.button("+2%", key="nudge_plus"):
                        _nudge_apply_lab(d, +1)
                        st.rerun()
                with n3:
                    if st.button("Reset", key="nudge_reset", disabled=(steps == 0 and not typed_pct)):
                        st.session_state["nudge_steps"] = 0
                        st.session_state.pop("nudge_percent", None)
                        st.session_state.pop("nudge_base_items", None)
                        st.session_state.pop("adjusted", None)
                        st.rerun()
                with n4:
                    st.metric("Nudge", f"{sign}{pct:g}%" if (steps or typed_pct) else "0%")
                # type any percent in place of clicking; some jobs take less than 10%.
                t1, t2 = st.columns([2, 1])
                with t1:
                    typed_in = st.number_input(
                        "Or type a percent", min_value=NUDGE_PERCENT_MIN, max_value=NUDGE_PERCENT_MAX,
                        value=float(typed_pct), step=1.0, format="%g", key="nudge_percent_input",
                    )
                with t2:
                    if st.button("Apply percent", key="nudge_percent_apply"):
                        _nudge_apply_percent(d, typed_in)
                        st.rerun()

            if "adjusted" in st.session_state:
                adj = st.session_state["adjusted"]
                metric_label = adj.get("label") or "Nudge"
                st.success(f"{metric_label} is now {_board_money(adj.get('total'))}.")
                _render_quote_lines(list(adj.get("items") or []), edit_qty=False)
                st.metric(metric_label, _board_money(adj.get("total")))

            st.subheader("Export")
            if d.get("avg_index") is None:
                options = [
                    f"{LABEL_FORMULA}  ({_board_money(d['avg_formula'])})",
                ]
            else:
                options = [
                    f"{LABEL_FORMULA}  ({_board_money(d['avg_formula'])})",
                    f"{LABEL_INDEX}  ({_board_money(d['avg_index'])})",
                    _blend_label(d),
                ]
            adj_option = None
            if "adjusted" in st.session_state:
                adj = st.session_state["adjusted"]
                adj_name = adj.get("label") or "Nudge"
                adj_option = f"{adj_name}  ({_board_money(adj.get('total'))})"
                options.append(adj_option)
            if len(options) == 1:
                choice = options[0]
            else:
                choice = st.radio(
                    "Include in spreadsheet",
                    options,
                    index=len(options) - 1 if adj_option else 0,
                )
            if adj_option and choice == adj_option:
                selected_items = st.session_state["adjusted"]["items"]
                selected_total = st.session_state["adjusted"]["total"]
                label = st.session_state["adjusted"].get("label") or "Nudge"
            elif LABEL_FORMULA in choice:
                selected_items = d["items_formula"]
                selected_total = d["avg_formula"]
                label = "Formula"
            elif LABEL_INDEX in choice:
                selected_items = d["items_index"]
                selected_total = d["avg_index"]
                label = "Index"
            else:
                selected_items = d["items_formula"]
                selected_total = d["avg_formula"] if _quote_is_hold(d) else d.get("avg_blended") or d["avg_formula"]
                label = "Formula" if _quote_is_hold(d) else "Blended"

            cust_notes = _notes_box(d)
            d["customer_notes"] = cust_notes or ""
            _terms_in = _estimate_term_inputs(selected_total, rate_card, d, selected_items)
            d["payment_schedule"] = _terms_in["schedule"]
            d["first_payment_percent"] = _terms_in["first_payment_percent"]
            d["payment_terms"] = _terms_in["payment_terms"]
            if _terms_in.get("valid_until"):
                d["valid_until"] = _terms_in["valid_until"]
            d["materials_footer"] = _terms_in["materials_footer"]
            st.session_state["sheet_data"] = d
            include_signature = st.checkbox(
                "Accepted by / Date / Signature on the PDF",
                value=False,
                key="export_signature_block",
            )
            include_allowances = st.checkbox(
                "Allowances on the PDF",
                value=False,
                key="export_allowances_block",
            )
            _save_confirm_drawn = False
            _sandbox_shown_near = False
            with st.container(horizontal=True):
                live_name = st.session_state.get("customer_name") or d.get("customer_name") or ""
                live_address = st.session_state.get("customer_address") or d.get("customer_address") or ""
                live_email = st.session_state.get("customer_email") or ""
                live_key = (st.session_state.get("books_job_key") or "").strip()
                live_last = (st.session_state.get("books_last_name") or last_name_from_customer(live_name) or "").strip()
                live_work = (st.session_state.get("books_work") or "").strip()
                if d.get("materials_holds"):
                    st.warning(materials_confirm_warning(d["materials_holds"]))   #: warn once, never refuse
                # say up front that an empty or HOLD-only board will not
                # save. The button stays clickable and refuses with the same reason.
                _job_name_now = " ".join(str(st.session_state.get("job_name") or d.get("job_name") or "").split())
                _board_block = _custom_lines.create_block(
                    selected_items, built_job=d.get("job") or "", scope_now=d.get("job") or "",
                    job_name=_job_name_now, blank_started=bool(d.get("blank_started")),
                )
                if _board_block == _custom_lines.JOB_NAME_MISSING and not ON_IPHONE:
                    # (a): Job name is in the header fragment, so its Enter does not draw this note
                    # again. The browser hides it as soon as Job name has text; Create estimate still checks it.
                    with st.container(key=JOB_NAME_NOTE_KEY):
                        st.html(JOB_NAME_NOTE_CSS)
                        st.warning(_board_block)
                elif _board_block:
                    st.warning(_board_block)
                _export_before = st.session_state.get("export")
                #re-saving an open saved estimate is a choice, never a guess.
                _update_to = None if _job_books.is_change_order_work(live_work) else _update_target(live_key, live_work)
                if _update_to:
                    import estimate_rewrite

                    _rev_n = estimate_rewrite.next_revision(_update_to["xlsx"])
                    _save_label = f"Save as new revision (R{_rev_n})"
                    _update_block = estimate_rewrite.blocked_reason(_update_to["xlsx"])
                    #the board's scope against the scope saved in the file Update would overwrite
                    # (the run log's own scope fingerprint: words, spacing ignored).
                    _saved_tag = desk_run_log.scope_tag(_saved_scope(_update_to["xlsx"]))
                    _scope_moved = bool(_saved_tag) and _saved_tag != desk_run_log.scope_tag(d.get("job"))

                    def _update_now() -> None:
                        _block = _board_block
                        _block = _block or _custom_lines.create_block(
                            selected_items, built_job=d.get("job") or "", scope_now=job or "",
                            job_name=_job_name_now, blank_started=bool(d.get("blank_started")),
                        )
                        if _block:
                            st.session_state["export"] = {"error": _block}
                        else:
                            _update_estimate(
                                _update_to["xlsx"], rate_card, sheet=d, items=selected_items, total=selected_total,
                                takeoff=st.session_state.get("takeoff_result") or takeoff,
                                include_signature=bool(include_signature), include_allowances=bool(include_allowances),
                            )

                    _asking = st.session_state.get(UPDATE_CONFIRM_KEY) == _update_to["xlsx"] and _scope_moved
                    if _asking and st.session_state.get("update_estimate_confirm"):   # "Update anyway" was pressed
                        st.session_state.pop(UPDATE_CONFIRM_KEY, None)
                        _asking = False
                        _update_now()
                    if st.button(
                        "Update this estimate (same quote number)", key="update_estimate", disabled=bool(_update_block)
                    ):
                        if _scope_moved:
                            st.session_state[UPDATE_CONFIRM_KEY] = _update_to["xlsx"]   # ask first; nothing written
                            _asking = True
                        else:
                            st.session_state.pop(UPDATE_CONFIRM_KEY, None)
                            _update_now()
                    # Update's own saved line, next to the button (it was only at the bottom of the
                    # save area, out of view, so the save looked like it did nothing).
                    _exp_now = st.session_state.get("export")
                    if (isinstance(_exp_now, dict) and not _exp_now.get("error")
                            and _exp_now.get("updated_xlsx") == str(_update_to["xlsx"]) and _exp_now.get("save_message")):
                        st.success(_exp_now["save_message"])
                    if _asking:
                        st.warning(UPDATE_SCOPE_WARNING)
                        st.button("Update anyway", key="update_estimate_confirm", type="primary")
                        st.button("Cancel", key="update_estimate_cancel",
                                  on_click=lambda: st.session_state.pop(UPDATE_CONFIRM_KEY, None))
                _create_disabled = (
                    not ON_IPHONE
                    and not _job_books.is_change_order_work(live_work)
                    and not _custom_lines.has_priced_lines(selected_items)
                )
                if (
                    st.button(_save_label, type="primary", key="save_new_revision") if _update_to
                    else st.button("Create estimate", type="primary", disabled=_create_disabled)
                ):
                    if not app_users.may_real() and not app_users.may_touch(live_name):
                        st.session_state["export"] = {"error": app_users.DENIED}   #: TEST customers only
                    elif _job_books.is_change_order_work(live_work):
                        _save_change_order(
                            work_slug=live_work,
                            auto_pick=False,
                            selected_items=selected_items,
                            selected_total=selected_total,
                            sheet=d,
                            job_text=job or "",
                            rate_card=rate_card,
                            takeoff=takeoff,
                        include_signature=True,
                        include_allowances=bool(include_allowances),
                    )
                    else:
                        _block = _custom_lines.create_block(
                            selected_items, built_job=d.get("job") or "", scope_now=job or "",
                            job_name=_job_name_now, blank_started=bool(d.get("blank_started")),
                        )
                        if _block:
                            st.session_state["export"] = {"error": _block}
                        else:
                            try:
                                takeoff = st.session_state.get("takeoff_result") or takeoff
                                print_items = _customer_print_items(selected_items)
                                xlsx = create_spreadsheet(
                                    live_name, live_address, d.get("job") or _job_name_now,
                                    print_items, selected_total, "ESTIMATE",
                                    customer_phone=st.session_state.get("customer_phone") or "",
                                    customer_email=live_email,
                                    rate_card=rate_card,
                                    customer_notes=str(d.get("customer_notes") or ""),
                                    valid_until=str(d.get("valid_until") or ""),
                                    payment_terms=str(d.get("payment_terms") or ""),
                                    materials_note=d.get("materials_footer"),
                                )
                                xlsx = _attach_takeoff_sheet(xlsx, takeoff, d.get("job") or "")
                                if _LAB:
                                    xlsx = _lab_brand.rewrite_customer_xlsx(xlsx)
                                path = save_books_xlsx(
                                    xlsx,
                                    "ESTIMATE",
                                    job_key=live_key,
                                    last_name=live_last,
                                    year=st.session_state.get("books_year"),
                                    work=live_work,
                                    customer_name=live_name,
                                    force_new=bool(_update_to),
                                    job_name=_job_name_now,       # round 19: a TEST file is reused only for its job
                                )
                                sheet_for_snap = dict(d)
                                sheet_for_snap["customer_name"] = live_name
                                sheet_for_snap["customer_address"] = live_address
                                sheet_for_snap["customer_phone"] = st.session_state.get("customer_phone") or ""
                                sheet_for_snap["customer_notes"] = str(d.get("customer_notes") or "")
                                sheet_for_snap["job_name"] = _job_name_now
                                _save_takeoff_meta(sheet_for_snap, takeoff)
                                adj_for_save = _saved_adjusted(
                                    st.session_state.get("adjusted"), selected_items, selected_total
                                )
                                _saved_estimates.save_estimate_snapshot(
                                    path,
                                    sheet_data=sheet_for_snap,
                                    adjusted=adj_for_save,
                                    selected_items=selected_items,
                                    selected_total=selected_total,
                                    job_key=live_key,
                                    last_name=live_last,
                                    year=st.session_state.get("books_year"),
                                    work=live_work,
                                )
                                _lock_printed_quote_terms(path, d)
                                if st.session_state.get("allowance_marks_set"):
                                    import selections as _sel

                                    _sel.set_allowances(
                                        path, st.session_state.get("allowance_marks") or []
                                    )
                                rec = _loaded_rec_from_path(str(path))
                                if rec:
                                    _set_loaded_estimate(rec)
                                    # The picker follows the file that is now loaded (a new revision is a new row).
                                    st.session_state["saved_estimate_pick_next"] = str(path)
                                _remember_customer(
            live_name,
            live_address,
            live_email,
            st.session_state.get("customer_phone") or "",
        )
                                _write_last_estimate_on_save(
                                    sheet_for_snap,
                                    adj_for_save,
                                )
                                allowance_rows = None
                                if include_allowances:
                                    if st.session_state.get("allowance_marks_set"):
                                        allowance_rows = list(st.session_state.get("allowance_marks") or [])
                                    else:
                                        allowance_rows = list(
                                            _saved_estimates.read_snapshot(path).get("allowances") or []
                                        )
                                st.session_state["export"] = _export_with_pdf(
                                    path,
                                    path.name,
                                    "estimate",
                                    signature_block=bool(include_signature),
                                    allowances_block=bool(include_allowances),
                                    allowances=allowance_rows,
                                )
                                #a revision filed beside an earlier estimate went to the job that was open.
                                st.session_state["export"]["existing_job"] = _estimate_has_siblings(path)
                                # (b): the saved line names the quote number and the folder (never on a TEST save).
                                if not _is_test_name(live_name):
                                    st.session_state["export"]["saved_quote"] = str(
                                        _saved_estimates.read_snapshot(path).get("quote_number") or ""
                                    )
                                    st.session_state["export"]["saved_folder"] = _saved_folder_caption(path)
                                if _update_to:
                                    _q_now = str(_saved_estimates.read_snapshot(path).get("quote_number") or "")
                                    st.session_state["export"]["save_message"] = (
                                        f"Saved {path.name} as a new revision" + (f" ({_q_now})" if _q_now else "")
                                        + ". The earlier version is unchanged."
                                    )
                            except JobBooksError as exc:
                                st.session_state["export"] = {"error": str(exc)}
                            except Exception as exc:  #: a failed save is always said, never silent
                                st.session_state["export"] = {"error": CREATE_FAILED.format(error=exc)}
                # leftover: draw Create estimate / Save as new revision confirmation next to the save button.
                _exp_after_save = st.session_state.get("export")
                if (
                    not ON_IPHONE
                    and isinstance(_exp_after_save, dict)
                    and not _exp_after_save.get("error")
                    and not _exp_after_save.get("updated_xlsx")
                    and not _exp_after_save.get("invoice_number")
                    and (not _exp_after_save.get("change_order_slug") or not _matching_co_base())
                ):
                    _sandbox_shown_near = _render_save_confirmation(
                        _exp_after_save, d, button_key="export_open_test_sandbox"
                    )
                    _save_confirm_drawn = True
            _loaded_xlsx = str((st.session_state.get("loaded_estimate") or {}).get("xlsx") or "")
            if _loaded_xlsx:
                import estimate_rewrite

                _regen_block = estimate_rewrite.blocked_reason(_loaded_xlsx)
                if st.button("Regenerate PDF/xlsx", key="regenerate_estimate", disabled=bool(_regen_block)):
                    _regenerate_estimate(
                        _loaded_xlsx, rate_card,
                        include_signature=bool(include_signature), include_allowances=bool(include_allowances),
                    )
                if _regen_block:
                    st.caption(_regen_block)
                elif not _board_matches_saved(
                    _saved_estimates.read_snapshot(Path(_loaded_xlsx)), selected_items, selected_total
                ):
                    st.caption("Regenerate uses the saved lines. The lines on the screen are not saved yet.")
                #void a saved estimate with a confirm step (desktop/shared logic; never hard-deletes).
                import estimate_void

                if st.button("Void this estimate", key="void_estimate"):
                    _void_block = estimate_void.void_blocked_reason(_loaded_xlsx)
                    if _void_block:
                        st.session_state.pop("void_confirm_xlsx", None)
                        st.session_state["void_estimate_error"] = _void_block
                    else:
                        st.session_state.pop("void_estimate_error", None)
                        st.session_state["void_confirm_xlsx"] = _loaded_xlsx
                #the confirm block sits in a slot of fixed height that is always there under Void this
                # estimate, so showing it (or its refusal) moves nothing on the page between one click and the next.
                with st.container(height=VOID_SLOT_HEIGHT, border=False, key="void_confirm_slot"):
                    _void_err = st.session_state.get("void_estimate_error")
                    if _void_err:
                        st.error(_void_err)
                    if st.session_state.get("void_confirm_xlsx") == _loaded_xlsx:
                        st.warning(
                            "Void this estimate? Its quote number stays used (never reissued) "
                            "and its files move to a timestamped void folder."
                        )
                        _vc1, _vc2 = st.columns(2)
                        with _vc1:
                            st.button(
                                "Confirm void",
                                key="confirm_void_estimate",
                                type="primary",
                                on_click=_confirm_void_estimate,
                                args=(_loaded_xlsx,),
                            )
                        with _vc2:
                            st.button(
                                "Cancel",
                                key="cancel_void_estimate",
                                on_click=lambda: st.session_state.pop("void_confirm_xlsx", None),
                            )
            st.divider()
            if _co_base_file_gone(_matching_co_base()):
                st.caption(CO_BASE_GONE)  #: no change order against an original that is gone
            elif _matching_co_base():
                st.caption("Change orders save separately from Create estimate.")
                if st.button("Save as change order", key="save_as_change_order"):
                    _save_change_order(
                        work_slug="",
                        auto_pick=True,
                        selected_items=selected_items,
                        selected_total=selected_total,
                        sheet=d,
                        job_text=job or "",
                        rate_card=rate_card,
                        takeoff=takeoff,
                        include_signature=True,
                        include_allowances=bool(include_allowances),
                    )
                # leftover: draw Save as change order confirmation right next to the button.
                _exp_after_co = st.session_state.get("export")
                if (
                    not ON_IPHONE
                    and not _save_confirm_drawn
                    and isinstance(_exp_after_co, dict)
                    and not _exp_after_co.get("error")
                    and _exp_after_co.get("change_order_slug")
                ):
                    _sandbox_shown_near = _render_save_confirmation(
                        _exp_after_co, d, button_key="export_open_test_sandbox"
                    )
                    _save_confirm_drawn = True
            #the Saved estimates list is drawn above this save. Draw the page again now so the new file is in it;
            # the save message and downloads are in st.session_state["export"].
            _export_now = st.session_state.get("export")
            if _export_now is not _export_before and isinstance(_export_now, dict) and not _export_now.get("error"):
                st.rerun()
            _co_base = st.session_state.get("co_base")
            if isinstance(_co_base, dict) and _co_base:
                if _matching_co_base():
                    st.caption("This saves as a change order on the open job.")
                else:
                    st.caption(
                        "Customer or address changed — open the saved estimate again to make a change order."
                    )
            if st.session_state.get("export"):
                exp = st.session_state["export"]
                if exp.get("error"):
                    _same_board_block = (
                        not ON_IPHONE
                        and bool(_board_block)
                        and _board_block != _custom_lines.JOB_NAME_MISSING
                        and str(exp.get("error") or "") == str(_board_block)
                        and not str(exp.get("open_co_xlsx") or "").strip()
                    )
                    if not _same_board_block:
                        _render_export_error(exp)
                else:
                    if _save_confirm_drawn:
                        sandbox_shown = _sandbox_shown_near
                    else:
                        sandbox_shown = _render_save_confirmation(
                            exp, d, button_key="export_open_test_sandbox"
                        )
                    st.download_button(
                        f"Download {exp['kind']}",
                        data=exp["data"],
                        file_name=exp["name"] or spreadsheet_filename(exp["kind"], d["customer_name"], d["customer_address"]),
                        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        width="stretch",
                    )
                    if exp.get("pdf_path"):
                        pdf_file = Path(exp["pdf_path"])
                        if pdf_file.is_file():
                            pdf_bytes = pdf_file.read_bytes()
                            st.download_button(
                                f"Download {exp['kind']} PDF",
                                data=pdf_bytes,
                                file_name=pdf_file.name,
                                mime="application/pdf",
                                width="stretch",
                            )
                            _show_estimate_pdf(pdf_bytes)
                            if not sandbox_shown and _pdf_folder_on_this_computer() and st.button(
                                "Open PDF folder", key="export_open_pdf_folder"
                            ):
                                _open_folder(str(pdf_file))
                            elif not _pdf_folder_on_this_computer():
                                st.caption(
                                    "Open PDF folder works on the shop computer. "
                                    "On a phone, use Download."
                                )
                    elif exp.get("pdf_warning"):
                        st.caption(exp["pdf_warning"])

        with shop_tab:
            if takeoff:
                _render_shop_takeoff(takeoff)
            elif st.session_state.get("takeoff_error"):
                st.warning("Shop takeoff didn't finish. Try it again.")
            else:
                st.caption("Shop takeoff runs when you build an estimate, or when you ask.")
                if (_takeoff_job or "").strip() and st.button("Run shop takeoff", key="run_shop_takeoff"):
                    st.session_state["takeoff_force"] = True
                    st.rerun()

elif page == "Today":
    if not _today_on:
        st.info("Today is turned off on this computer.")
    else:
        import today_page

        today_page.render(phone=ON_IPHONE)

elif page == "Jobs":
    _render_jobs_page()

elif page == "Follow-ups":
    import followups_page

    followups_page.render(desk=not ON_IPHONE)

elif page == "Customers":
    import customers_page

    customers_page.render(desk=not ON_IPHONE)

elif page == "Mileage":
    import mileage_page

    mileage_page.render(desk=not ON_IPHONE)

elif page == "Receipts":
    if not _receipts_on:
        st.info("Receipts are turned off on this computer.")
    else:
        import receipt_page

        receipt_page.render(desk=not ON_IPHONE)

elif page == "Invoices":
    _render_invoices_page()
    if draft_invoice.draft_invoice_enabled():
        import draft_invoice_page

        if st.session_state.pop("show_draft_invoice", False):
            st.session_state["draft_invoice_open"] = True
        _show_draft = bool(
            st.session_state.get("draft_invoice_open")
            or st.session_state.get("draft_estimate_path")
        )
        with st.expander("Draft invoice", expanded=_show_draft):
            if _draft_invoice_on_training_board():
                draft_invoice_page.render(embedded=True)
            else:
                import lab_training

                st.caption(lab_training.TRAINING_NOTE)

elif page == "Draft invoice":
    st.session_state["show_draft_invoice"] = True
    st.session_state["sidebar_page"] = "Invoices"
    st.rerun()

elif page == "Books":
    _render_books_page()

elif page == "Schedule C":
    import schedule_c_page

    schedule_c_page.render()

elif page == "Subs":
    import subs_page

    subs_page.render(desk=not ON_IPHONE)

elif page == "Year-end":
    if not _year_end.year_end_enabled():
        st.info("The year-end summary is turned off on this computer.")
    else:
        import year_end_tax_page

        year_end_tax_page.render(desk=not ON_IPHONE)

else:
    ui_style.page_header("Rate card")
    with ui_style.desk_card(not ON_IPHONE, "ratecard_letterhead"):
        _render_letterhead_picker()
    with ui_style.desk_card(not ON_IPHONE, "ratecard_supplier"):
        _render_sku_price_tools()

    with ui_style.desk_card(not ON_IPHONE, "ratecard_day"):
        new_day = st.number_input(
            "Target net profit per day ($)",
            min_value=100, max_value=2000,
            value=int(DAY_RATE), step=25,
        )
    with st.expander("Add new item", expanded=False):
        st.caption("Starts empty. Nothing is added until you ask.")
        existing_cats = list(rate_card.get("categories", {}).keys())
        cat_options = existing_cats + ["(new category)"]
        ac1, ac2 = st.columns(2)
        with ac1:
            add_cat = st.selectbox(
                "Category",
                cat_options,
                format_func=_category_label,
                key="add_cat",
            )
            if add_cat == "(new category)":
                add_cat = st.text_input("New category name", key="add_cat_custom").strip().replace(" ", "_")
        with ac2:
            if "add_unit" not in st.session_state:
                st.session_state["add_unit"] = ""
            add_unit = st.text_input("Unit", key="add_unit", placeholder="each")
        add_item = st.text_input("Description", placeholder="e.g. Install towel bar", key="add_item")
        ap1, ap2 = st.columns(2)
        with ap1:
            if "add_low" not in st.session_state:
                st.session_state["add_low"] = 0.0
            add_low = st.number_input("Low price ($)", min_value=0.0, step=25.0, key="add_low")
        with ap2:
            if "add_high" not in st.session_state:
                st.session_state["add_high"] = 0.0
            add_high = st.number_input("High price ($)", min_value=0.0, step=25.0, key="add_high")
        add_notes = st.text_input("Notes (optional)", key="add_notes")

        if st.button("Add item to rate card"):
            if not app_users.may("rate_card"):              
                st.error(app_users.DENIED)
            elif not add_cat:
                st.warning("Enter a category.")
            elif not add_item.strip():
                st.warning("Enter a description.")
            elif add_low <= 0:
                st.warning("Low price must be greater than 0.")
            else:
                high = add_high if add_high > 0 else round(add_low * 1.25, 2)
                updated = deepcopy(rate_card)
                updated.setdefault("categories", {}).setdefault(add_cat, []).append({
                    "item": add_item.strip(),
                    "price_low": float(add_low),
                    "price_high": float(high),
                    "unit": add_unit.strip() or "each",
                    "notes": add_notes.strip(),
                })
                updated["pricing_rules"]["target_net_profit_per_day"] = int(new_day)
                save_rate_card(updated)
                st.success(f"Added: {add_item.strip()}")
                st.rerun()

    with ui_style.desk_card(not ON_IPHONE, "ratecard_items"):
        st.subheader("Existing items")
        rows = []
        for cat, items in rate_card.get("categories", {}).items():
            for idx, item in enumerate(items):
                price = item.get("price") or item.get("price_low") or 0
                high = item.get("price_high")
                rows.append({
                    "delete": False,
                    "category": _category_label(cat),
                    "cat_key": cat,
                    "index": idx,
                    "item": item.get("item", ""),
                    "price": float(price) if price is not None else 0.0,
                    "price_high": float(high) if high not in (None, "") else None,
                    "unit": item.get("unit", ""),
                    "notes": rate_card_notes.visible_note(item.get("notes", "") or ""),
                })
        edited = st.data_editor(
            pd.DataFrame(rows),
            column_config={
                "delete": st.column_config.CheckboxColumn("Delete", default=False),
                "category": st.column_config.TextColumn("Category", disabled=True),
                "cat_key": None,
                "index": None,
                "item": st.column_config.TextColumn("Description", width="large"),
                "price": st.column_config.NumberColumn("Low", format="$%.2f"),
                "price_high": st.column_config.NumberColumn("High", format="$%.2f"),
                "unit": st.column_config.TextColumn("Unit", width="small"),
                "notes": st.column_config.TextColumn("Notes"),
            },
            width="stretch",
            hide_index=True,
            key="rate_editor",
        )
        _save_rates = st.button("Save rate card", type="primary")
        if _save_rates and not app_users.may("rate_card"):          
            st.error(app_users.DENIED)
        elif _save_rates:
            updated = deepcopy(rate_card)
            updated["pricing_rules"]["target_net_profit_per_day"] = int(new_day)
            deletes = []
            for _, row in edited.iterrows():
                cat = str(row["cat_key"] if "cat_key" in row and pd.notna(row["cat_key"]) else row["category"])
                idx = int(row["index"])
                if bool(row.get("delete", False)):
                    deletes.append((cat, idx))
                    continue
                item = updated["categories"][cat][idx]
                item["item"] = str(row["item"])
                item["unit"] = str(row["unit"]) if pd.notna(row["unit"]) else ""
                edited_notes = str(row["notes"]) if pd.notna(row["notes"]) else ""
                item["notes"] = rate_card_notes.merge_note(str(item.get("notes") or ""), edited_notes)
                low = float(row["price"]) if pd.notna(row["price"]) else 0.0
                high = float(row["price_high"]) if pd.notna(row["price_high"]) else round(low * 1.25, 2)
                if high <= 0:
                    high = round(low * 1.25, 2)
                item["price_low"] = low
                item["price_high"] = high
                item.pop("price", None)
            deletes.sort(key=lambda x: (x[0], -x[1]))
            for cat, idx in deletes:
                if cat in updated["categories"] and 0 <= idx < len(updated["categories"][cat]):
                    updated["categories"][cat].pop(idx)
                if cat in updated["categories"] and not updated["categories"][cat]:
                    del updated["categories"][cat]
            save_rate_card(updated)
            st.success("Saved.")
            st.rerun()

_show_version()
desk_run_log.finish(st.session_state)
