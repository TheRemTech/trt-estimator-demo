"""Clock in and clock out on one job. Hours only.

A marked work day stays a date. This file does not store a wage, and it
does not write the mileage log or the company book. Nothing is emailed.
"""

from __future__ import annotations

import json
import uuid

from json_file import replace_json
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from finance_start import finance_visible

FILENAME = "crew_hours.json"
_HOUR = Decimal("0.01")


class CrewHoursError(ValueError):
    """A name or a time on the clock could not be saved."""


def hours_path(work_dir: Path) -> Path:
    return Path(work_dir) / FILENAME


def _parse_when(value: object) -> datetime:
    if isinstance(value, datetime):
        return value.replace(second=0, microsecond=0)
    if isinstance(value, date):
        raise CrewHoursError("Enter a time, not just a date.")
    text = " ".join(str(value or "").replace("T", " ").split())
    if text == "":
        raise CrewHoursError("Enter the time as YYYY-MM-DD HH:MM.")
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).replace(second=0, microsecond=0)
        except ValueError:
            continue
    raise CrewHoursError("Enter the time as YYYY-MM-DD HH:MM.")


def _hours_between(start: datetime, stop: datetime) -> str:
    if stop <= start:
        raise CrewHoursError("Clock out must be after clock in.")
    seconds = Decimal(str(int((stop - start).total_seconds())))
    got = (seconds / Decimal("3600")).quantize(_HOUR, rounding=ROUND_HALF_UP)
    return f"{got:.2f}"


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%d %H:%M")


def _load(work_dir: Path) -> list[dict]:
    path = hours_path(work_dir)
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return []
    items = raw.get("shifts") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        return []
    out: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        person = " ".join(str(item.get("person") or "").split())
        started = str(item.get("started_at") or "").strip()
        if not person or not started:
            continue
        out.append({
            "id": str(item.get("id") or "").strip() or uuid.uuid4().hex[:12],
            "person": person,
            "started_at": started,
            "stopped_at": str(item.get("stopped_at") or "").strip(),
            "hours": str(item.get("hours") or "").strip(),
        })
    return out


def _save(work_dir: Path, rows: list[dict]) -> None:
    replace_json(hours_path(work_dir), {"shifts": rows})


def _reject_pay(extra: dict) -> None:
    for key in ("wage", "rate", "pay", "hourly"):
        if str(extra.get(key) or "").strip():
            raise CrewHoursError("Hours are stored with no wage.")


def list_shifts(work_dir: Path) -> list[dict]:
    rows = [row for row in _load(work_dir) if finance_visible(row.get("started_at"))]
    rows.sort(key=lambda row: (row["started_at"], row["person"].casefold()))
    return rows


def total_hours(work_dir: Path) -> str:
    """Closed shifts on or after the finance start. An open clock-in is not an hour count."""
    total = Decimal("0.00")
    for row in _load(work_dir):
        if not finance_visible(row.get("started_at")):
            continue
        text = str(row.get("hours") or "").strip()
        if not text or not row.get("stopped_at"):
            continue
        try:
            total += Decimal(text)
        except Exception:
            continue
    return f"{total.quantize(_HOUR, rounding=ROUND_HALF_UP):.2f}"


def clock_in(work_dir: Path, person: str, when: object, **extra: object) -> dict:
    _reject_pay(extra)
    name = " ".join(str(person or "").split())
    if not name:
        raise CrewHoursError("Enter a name.")
    moment = _parse_when(when)
    rows = _load(work_dir)
    for row in rows:
        if row["person"].casefold() == name.casefold() and not row["stopped_at"]:
            raise CrewHoursError(f"{name} is already clocked in.")
    saved = {
        "id": uuid.uuid4().hex[:12],
        "person": name,
        "started_at": _stamp(moment),
        "stopped_at": "",
        "hours": "",
    }
    rows.append(saved)
    _save(work_dir, rows)
    return saved


def clock_out(work_dir: Path, person: str, when: object, **extra: object) -> dict:
    _reject_pay(extra)
    name = " ".join(str(person or "").split())
    if not name:
        raise CrewHoursError("Enter a name.")
    moment = _parse_when(when)
    rows = _load(work_dir)
    open_row = None
    for row in rows:
        if row["person"].casefold() == name.casefold() and not row["stopped_at"]:
            open_row = row
            break
    if open_row is None:
        raise CrewHoursError("Nobody by that name is clocked in.")
    start = _parse_when(open_row["started_at"])
    open_row["stopped_at"] = _stamp(moment)
    open_row["hours"] = _hours_between(start, moment)
    _save(work_dir, rows)
    return open_row


def render_panel(work_dir: Path, *, key_prefix: str) -> None:
    """Hours on the job. Marked work days are a different list."""
    import streamlit as st

    st.markdown("**Crew hours**")
    st.caption("Hours only. No wage is stored, and marked work days stay as they are.")
    rows = list_shifts(work_dir)
    if not rows:
        st.caption("No hours yet.")
    else:
        for row in rows:
            if row["stopped_at"]:
                st.write(
                    f"{row['person']} · {row['hours']} h · {row['started_at']} to {row['stopped_at']}"
                )
            else:
                st.write(f"{row['person']} · clocked in · {row['started_at']}")
        st.caption(f"Hours on this job: {total_hours(work_dir)}")
    person_key = f"{key_prefix}_person"
    in_key = f"{key_prefix}_in"
    out_key = f"{key_prefix}_out"
    if person_key not in st.session_state:
        st.session_state[person_key] = ""
    if in_key not in st.session_state:
        st.session_state[in_key] = ""
    if out_key not in st.session_state:
        st.session_state[out_key] = ""
    st.text_input("Name", key=person_key, placeholder="Ed, or a name")
    now_in, now_out = st.columns(2)
    if now_in.button("Clock in now", key=f"{key_prefix}_in_now", width="stretch"):
        try:
            clock_in(work_dir, st.session_state.get(person_key) or "", datetime.now())
        except CrewHoursError as exc:
            st.error(str(exc))
        else:
            st.rerun()
    if now_out.button("Clock out now", key=f"{key_prefix}_out_now", width="stretch"):
        try:
            clock_out(work_dir, st.session_state.get(person_key) or "", datetime.now())
        except CrewHoursError as exc:
            st.error(str(exc))
        else:
            st.rerun()
    with st.expander("A different time", expanded=False):
        st.caption("Leave these blank to use the time on this phone when you tap Clock in or Clock out.")
        st.text_input("Clock in at", key=in_key, placeholder="YYYY-MM-DD HH:MM")
        st.text_input("Clock out at", key=out_key, placeholder="YYYY-MM-DD HH:MM")
        if st.button("Clock in", key=f"{key_prefix}_in_btn"):
            try:
                when = st.session_state.get(in_key) or datetime.now()
                clock_in(work_dir, st.session_state.get(person_key) or "", when)
            except CrewHoursError as exc:
                st.error(str(exc))
            else:
                st.rerun()
        if st.button("Clock out", key=f"{key_prefix}_out_btn"):
            try:
                when = st.session_state.get(out_key) or datetime.now()
                clock_out(work_dir, st.session_state.get(person_key) or "", when)
            except CrewHoursError as exc:
                st.error(str(exc))
            else:
                st.rerun()
