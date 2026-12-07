"""Mileage page. Phone-friendly trip log for Schedule C.

mileage.json is written only through mileage_log. Nothing here emails
or tracks the truck. The IRS line uses the rate saved for that date, or
the official table when none is saved. Miles are typed, or Suggest miles
fills one-way miles when TRT_MILEAGE_LOOKUP is on (button only). Save
does not call a map. Round-trip stays the typed check.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal

import mileage_log as ml

NONE = "(none)"
_EVERYDAY_STOPS = (
    ("hd-4103", "HD #4103"),
    ("sw-near-hd-4103", "Sherwin-Williams"),
    ("dump", "Dump"),
)

_CSS = """
<style>
[class*="st-key-mile_"] button,
[class*="st-key-mile_"] input,
[class*="st-key-mile_"] textarea,
[class*="st-key-mile_"] [data-baseweb="select"] > div {
  min-height: 44px;
}
[class*="st-key-mile_start_btn"] button,
[class*="st-key-mile_end_btn"] button,
[class*="st-key-mile_save_btn"] button,
[class*="st-key-mile_read_save"] button,
[class*="st-key-mile_job_log"] button,
[class*="st-key-mile_place_log"] button,
[class*="st-key-mile_sug_yes"] button {
  min-height: 3.25rem;
}
[class*="st-key-mile_"] label:has(input[type=checkbox]) {
  min-height: 44px;
  align-items: center;
}
[data-testid="stExpander"] details > summary {
  min-height: 44px;
}
</style>
"""


def eastern_today(now: datetime | None = None) -> date:
    """Calendar day in America/New_York. A naive datetime is that clock, not UTC."""
    return ml.eastern_day(now)


def _vehicle_names(vehicles: list[dict]) -> dict[str, str]:
    names: dict[str, str] = {}
    for row in vehicles:
        label = ml.vehicle_label(row)
        vid = " ".join(str(row.get("id") or "").split())
        name = " ".join(str(row.get("name") or "").split())
        if vid:
            names[vid] = label
        if name:
            names[name] = label
    return names


def _place_or_route(trip: dict, places: list[dict]) -> str:
    """Saved-stop name when the last stop matches one. Otherwise the route."""
    if not ml.normalize_stops(trip.get("stops")):
        end = ml._place_key(trip.get("end_location"))
        if end:
            for place in places:
                if ml._place_key(place.get("address")) != end:
                    continue
                name = " ".join(str(place.get("name") or "").split())
                if name:
                    return name
    return _shown_route(trip)                    # QS-80: masked on the training board


def _today_line(place: str, purpose: str, vehicle: str, miles: str) -> str:
    bits = [place, purpose, vehicle]
    if miles:
        bits.append(f"{miles} mi")
    return " · ".join(bit for bit in bits if bit)


def today_trip_rows(
    trips: list[dict],
    *,
    day: date,
    places: list[dict] | None = None,
    vehicles: list[dict] | None = None,
) -> list[dict]:
    """Complete trips on one calendar day, newest first.

 Open and archived trips stay off this list. Miles are the counted miles
 already stored on the trip. Nothing is written.
 """
    place_rows = list(places or [])
    names = _vehicle_names(list(vehicles or []))
    want = day.isoformat()
    chosen: list[dict] = []
    for trip in trips:
        if str(trip.get("status") or "") != "complete":
            continue
        if str(trip.get("date") or "")[:10] != want:
            continue
        if not ml.finance_visible(trip.get("date")):
            continue
        chosen.append(trip)
    chosen.sort(
        key=lambda trip: (
            str(trip.get("created_at") or ""),
            str(trip.get("ended_at") or ""),
            str(trip.get("id") or ""),
        ),
        reverse=True,
    )
    rows = []
    for trip in chosen:
        vehicle_id = " ".join(str(trip.get("vehicle") or "").split())
        miles = ml.format_miles(trip.get("miles"))
        place = _place_or_route(trip, place_rows)
        purpose = " ".join(str(trip.get("purpose") or "").split())
        vehicle = names.get(vehicle_id, vehicle_id)
        rows.append(
            {
                "place": place,
                "purpose": purpose,
                "vehicle": vehicle,
                "miles": miles,
                "line": _today_line(place, purpose, vehicle, miles),
            }
        )
    return rows


def today_miles_line(rows: list[dict]) -> str:
    """One line for the counted miles on the rows. Blank miles add nothing."""
    total = Decimal("0.0")
    for row in rows:
        miles = str(row.get("miles") or "").strip()
        if not miles:
            continue
        total += Decimal(miles)
    return f"{ml.format_miles(total)} miles today"


def _picked(label: str, choices: list[dict]) -> dict | None:
    if not label or label == NONE:
        return None
    for row in choices:
        if row["label"] == label:
            return row
    return None


def _flash(state, message: str) -> None:
    state["mile_flash"] = message


@contextmanager
def _fold(st, title: str, *, manual: bool):
    """A collapsed section on its own. Inside More options it is a box, so expanders do not nest."""
    if manual:
        st.markdown(f"**{title}**")
        with st.container(border=True):
            yield
    else:
        with st.expander(title, expanded=False):
            yield


def _screen_rows(rows: list) -> list:
    """Rows for this screen. The training board drops real customers."""
    import lab_training

    return lab_training.visible_screen_rows(rows)


def gaps_for_screen() -> list[str]:
    """Jobs that still need an estimate trip.

 Training off uses the mileage log list. Training on builds the labels
 after real customers are dropped. Nothing is written.
 """
    import lab_training

    if not lab_training.training_board_on():
        return ml.jobs_missing_estimate_trip()
    records: list[dict] = []
    root = ml.existing_books_root()
    if root is not None:
        try:
            import saved_estimates

            records = list(saved_estimates.list_estimates(root=root) or [])
        except Exception:
            records = []
    return ml.jobs_missing_estimate_trip(_screen_rows(records))


def _state_for_screen() -> dict | None:
    """A copy of the log with real trips removed. None when training is off.

 The file is not written.
 """
    import lab_training

    if not lab_training.training_board_on():
        return None
    state = dict(ml._load())
    state["trips"] = _screen_rows(list(state.get("trips") or []))
    return state


def month_log_for_screen(year: int, month: int, *, query: str = "") -> dict:
    """One month for the Mileage page. Training on leaves real trips out."""
    state = _state_for_screen()
    if state is None:
        return ml.month_log(year, month, query=query)
    return ml.month_log(year, month, query=query, state=state)


def year_summary_for_screen(year: int) -> dict:
    """Year totals for the Mileage page. Training on leaves real trips out."""
    state = _state_for_screen()
    if state is None:
        return ml.year_summary(year)
    return ml.year_summary(year, state=state)


def recent_trips_for_screen(limit: int = 5) -> list[dict]:
    """Newest finished trips for the Mileage page."""
    import lab_training

    if not lab_training.training_board_on():
        return ml.recent_complete_trips(limit)
    rows = [
        row
        for row in ml.load_trips()
        if row.get("status") == "complete" and ml.finance_visible(row.get("date"))
    ]
    rows.sort(
        key=lambda row: (
            str(row.get("date") or ""),
            str(row.get("created_at") or ""),
            str(row.get("id") or ""),
        ),
        reverse=True,
    )
    return _screen_rows(rows)[: max(0, int(limit))]


def render(*, skip_entry: bool = False, desk: bool = False) -> None:  # pragma: no cover - Streamlit UI
    import streamlit as st

    import ui_style

    if skip_entry:
        ui_style.section_label("Trucks and year")
    else:
        ui_style.page_header("Mileage")
    import lab_training

    if lab_training.training_board_on():
        st.caption(lab_training.TRAINING_NOTE)
    st.html(_CSS)
    flash = st.session_state.pop("mile_flash", "")
    if flash:
        st.success(flash)
    try:
        ml.load_trips()
    except ml.MileageLogError as exc:
        st.error(str(exc))
        return

    choices, note = ml.load_link_choices()
    choices = _screen_rows(choices)
    if note:
        st.caption(note)
    gaps = gaps_for_screen()

    current = ml.open_trip()
    if (
        current
        and lab_training.training_board_on()
        and not lab_training.row_on_training_board(current)
    ):
        st.caption("A trip is still open. Finish it with the training board off.")
        current = None
    if skip_entry:
        if current:
            st.caption("A trip is still open. Finish it here, then use Log a trip for the next one.")
            _end_card(st, current, choices)
        _vehicle_card(st)
        _year_card(st)
        _import_card(st)
        return
    if current:
        st.caption("A trip is still open. Finish it here.")
        _end_card(st, current, choices)
    with ui_style.desk_card(desk, "mileage_today"):
        _today_card(st)
    _easy_card(st, choices)
    _review_card(st)
    with ui_style.desk_card(desk, "mileage_recent"):
        _list_card(st)
    with st.expander("More options", expanded=bool(st.session_state.get("mile_more_open"))):
        st.caption(
            "Home, other stops, and older trips. "
            "Manual entry, trucks, and the year-end odometer."
        )
        tab_home, tab_stops, tab_older, tab_trucks, tab_manual = st.tabs(
            ["Home", "Stops", "Older trips", "Trucks and year", "Manual entry"]
        )
        with tab_home:
            import training_privacy as _tp

            if _tp.on() and ml.home_base():
                st.caption(f"Home: {_tp.home_street(ml.home_base())}. Turn the training board off to edit it.")
            elif ml.home_base():
                _home_field(st)
            else:
                st.warning(
                    "Set home at the top of Log a trip. A trip will not save until home is saved."
                )
            _truck_switch(st)
        with tab_stops:
            import training_privacy as _tp

            if _tp.on():
                # QS-80: saved stops show their names only on the training board; addresses stay hidden.
                for place in ml.list_saved_places():
                    st.caption(f"{place.get('name') or 'Stop'}: {_tp.address(place.get('address')) or 'no address'}")
                st.caption("Turn the training board off to edit stops.")
            else:
                _other_stops(st)
                _edit_places(st)
        with tab_older:
            if gaps:
                shown = "; ".join(gaps[:12])
                extra = len(gaps) - 12
                if extra > 0:
                    shown = f"{shown}; and {extra} more"
                st.caption(f"Still need an estimate trip: {shown}")
            _older_trips(st)
        with tab_trucks:
            _vehicle_card(st, manual=True)
            _year_card(st, manual=True)
            _import_card(st, manual=True)
        with tab_manual:
            if not current:
                _start_card(st, choices, manual=True)
            _quick_card(st, choices, manual=True)


def _vehicle_select(st, key: str, *, current: str = "", include_retired: bool = False) -> str:
    rows = []
    for row in ml.list_vehicles():
        if row.get("retired") and not include_retired and row["id"] != current:
            continue
        rows.append(row)
    if not rows:
        st.caption("Add a truck before logging a trip.")
        return ""
    labels: list[str] = []
    by_label: dict[str, dict] = {}
    for row in rows:
        label = ml.vehicle_label(row)
        if label in by_label:
            label = f"{label} ({row['id']})"
        labels.append(label)
        by_label[label] = row
    preferred = labels[0]
    for label, row in by_label.items():
        if current and row["id"] == current:
            preferred = label
            break
        if not current and row.get("main") and not row.get("retired"):
            preferred = label
            break
    if st.session_state.get(key) not in labels:
        st.session_state[key] = preferred
    choice = st.selectbox("Vehicle", labels, key=key, filter_mode=None)
    return by_label[choice]["id"]


def _method_select(st, key: str) -> str:
    labels = ("Standard mileage", "Actual cost")
    if st.session_state.get(key) not in labels:
        st.session_state[key] = "Standard mileage"
    choice = st.selectbox("Tax method", list(labels), key=key, filter_mode=None)
    return "actual" if choice == "Actual cost" else "standard"


def _job_fields(st, choices: list[dict], pick_key: str, job_key: str) -> tuple[str, str]:
    labels = [NONE] + [row["label"] for row in choices]
    if st.session_state.get(pick_key) not in labels:
        st.session_state[pick_key] = NONE
    pick = st.selectbox("Customer or job", labels, key=pick_key, filter_mode=None)
    typed = st.text_input("Job name", key=job_key, placeholder="Optional. A typed name is kept.")
    return ml.linked_fields(_picked(pick, choices), typed)


def _counted_line(miles: object, round_trip: bool) -> str:
    try:
        _start, _end, one_way, counted, flag = ml.resolve_miles(
            typed_miles=miles, round_trip=round_trip
        )
    except ml.MileageLogError:
        return ""
    if flag:
        return f"Round trip counts {counted} miles ({one_way} each way)."
    return f"Counts {counted} miles."


def _remember_home(text: str) -> str:
    clean = " ".join(str(text or "").split())
    if not clean:
        raise ml.MileageLogError("Set home first. The trip starts there.")
    if clean != ml.home_base():
        ml.set_home_base(clean)
    return clean


def _queue_maps_route(state, origin: object, destination: object) -> None:
    """After a From to To save, open Apple Maps on the next paint. Empty ends skip."""
    import training_privacy as _tp

    if _tp.on():
        return                                   # QS-80: no Maps route (it carries the streets) on the training board
    import directions_link

    url = directions_link.route_url(origin, destination)
    if url:
        state["mile_open_maps_url"] = url


def _js_quote(value: object) -> str:
    """One JavaScript string. Keeps the page from writing mileage.json."""
    text = str(value or "")
    out = ['"']
    for ch in text:
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            continue
        elif ch == "<":
            out.append("\\u003c")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def _flush_maps_route(st) -> None:
    """Open a queued Apple route, or show a short note when the popup is blocked."""
    url = st.session_state.pop("mile_open_maps_url", None)
    if not url:
        return
    import streamlit.components.v1 as components

    payload = _js_quote(url)
    components.html(
        (
            '<div id="trt-maps-toast" style="font:14px system-ui,sans-serif;'
            'color:#b45309;min-height:1.25em;margin:0.25rem 0"></div>'
            "<script>(function(){"
            f"var url={payload};"
            "var w=null;"
            'try{w=window["open"](url,"_blank","noopener,noreferrer");}'
            "catch(e){w=null;}"
            "if(!w){var el=document.getElementById('trt-maps-toast');"
            "if(el){el.textContent='Couldn\u2019t open Maps.';}}"
            "})();</script>"
        ),
        height=32,
    )


def _suggest_miles_button(st, *, origin: object, destination: object, key: str, field_key: str) -> None:
    """Fill one-way miles into field_key when Suggest is tapped. Flag-gated."""
    note_key = field_key + "_suggest_note"
    note = st.session_state.pop(note_key, None)
    if note:
        kind, text = note
        if kind == "ok":
            st.info(text)
        else:
            st.warning(text)
    if not ml.lookup_enabled():
        return
    st.button(
        "Suggest miles",
        key=key,
        width="stretch",
        on_click=_fill_suggested_miles,
        args=(st.session_state, origin, destination, field_key, note_key),
    )


def _fill_suggested_miles(state, origin: object, destination: object, field_key: str, note_key: str) -> None:
    """Suggest button callback. Runs before the Miles box is drawn, so it can fill it."""
    result = ml.suggest_one_way_miles(origin, destination)
    miles = str(result.get("miles") or "")
    error = str(result.get("error") or "")
    state[field_key] = miles
    if miles and not error:
        state[note_key] = (
            "ok",
            f"Suggested {miles} one-way miles. Edit if needed.",
        )
    else:
        state[note_key] = (
            "err",
            error or "Couldn’t suggest miles.",
        )


def _easy_card(st, choices: list[dict]) -> None:
    import ui_style

    _flush_maps_route(st)
    if "mile_easy_home" not in st.session_state:
        st.session_state["mile_easy_home"] = ml.home_base()
    if "mile_easy_date" not in st.session_state:
        st.session_state["mile_easy_date"] = date.today()
    if "mile_easy_truck" not in st.session_state:
        st.session_state["mile_easy_truck"] = ml.main_vehicle_id()
    if "mile_easy_round" not in st.session_state:
        st.session_state["mile_easy_round"] = True

    ui_style.section_label("Log a trip")
    with st.container(border=True):
        when = st.date_input("Date", key="mile_easy_date")
        truck = str(st.session_state.get("mile_easy_truck") or ml.main_vehicle_id())
        st.caption(ml.rate_caption(when.isoformat(), truck))
        st.caption(ml.truck_line(truck))
        round_trip = st.checkbox("Round trip", key="mile_easy_round")
        if round_trip:                                 # QS-82: the help line only when the box is on
            st.caption("Round trip doubles the miles you type. It does not double an odometer reading.")
        home = ml.home_base()
        if not home:
            st.warning(
                "Set home before a trip will save. The trip starts there, and nothing is logged until home is saved."
            )
            _home_field(st)

        places_note = ml.saved_places_warning()
        if places_note:
            st.warning(places_note)
        st.markdown("**Saved stops**")
        by_id = {row["id"]: row for row in ml.list_saved_places()}
        chips = [(sid, label) for sid, label in _EVERYDAY_STOPS if sid in by_id]
        if not chips:
            st.caption("No saved stops yet.")
        else:
            cols = st.columns(len(chips))
            for col, (sid, label) in zip(cols, chips):
                if col.button(label, key=f"mile_place_pick_{sid}", width="stretch"):
                    place = by_id[sid]
                    st.session_state["mile_place_id"] = sid
                    st.session_state["mile_easy_truck"] = place.get("vehicle") or ml.MAIN_TRUCK_ID
                    st.session_state.pop("mile_place_sig", None)
                    st.rerun()
        selected = ml.get_saved_place(str(st.session_state.get("mile_place_id") or ""))
        if selected:
            psig = selected["id"] + "|" + selected.get("address", "")
            if st.session_state.get("mile_place_sig") != psig:
                st.session_state["mile_place_sig"] = psig
                st.session_state["mile_place_miles"] = (
                    ml.known_one_way(selected["address"]) if selected.get("address") else ""
                )
            if selected.get("vehicle") == ml.RAM_DUMP_ID:
                st.caption("Dump runs use the Second truck unless you switch the truck under More options.")
            import training_privacy as _tp

            st.caption(_tp.text(f"From {_tp.home_street(home) or 'home'} to "
                                f"{_tp.address(selected['address']) or 'no address yet'}.", known=[home]))
            if not selected.get("address"):
                typed_address = st.text_input("Address", key="mile_place_address")
                if st.button("Save address", key="mile_place_address_save", width="stretch"):
                    try:
                        ml.update_saved_place(selected["id"], address=typed_address)
                    except ml.MileageLogError as exc:
                        st.error(str(exc))
                    else:
                        st.session_state.pop("mile_place_sig", None)
                        _flash(st.session_state, "Address saved.")
                        st.rerun()
            else:
                place_miles = st.text_input("Miles", key="mile_place_miles")
                _suggest_miles_button(
                    st,
                    origin=home,
                    destination=selected.get("address") or "",
                    key="mile_place_suggest",
                    field_key="mile_place_miles",
                )
                place_miles = str(st.session_state.get("mile_place_miles") or "")
                line = _counted_line(place_miles, round_trip)
                if line:
                    st.info(line)
                if st.button("Log this stop", key="mile_place_log", type="primary", width="stretch"):
                    try:
                        _remember_home(home)
                        ml.log_saved_place(
                            selected["id"],
                            date_value=when.isoformat(),
                            miles=place_miles,
                            round_trip=round_trip,
                            vehicle=str(st.session_state.get("mile_easy_truck") or ""),
                        )
                    except ml.MileageLogError as exc:
                        st.error(str(exc))
                    else:
                        _queue_maps_route(
                            st.session_state,
                            home,
                            selected.get("address") or "",
                        )
                        _flash(st.session_state, "Trip saved.")
                        st.rerun()

        st.markdown("**From a job**")
        job_choices = [row for row in choices if row.get("job")]
        labels = [NONE] + [row["label"] for row in job_choices]
        if st.session_state.get("mile_easy_job") not in labels:
            st.session_state["mile_easy_job"] = NONE
        pick = st.selectbox("Job", labels, key="mile_easy_job", filter_mode=None)
        chosen = _picked(pick, job_choices)
        fill = ml.fill_job_trip(chosen, home=home) if chosen else None
        jsig = (chosen or {}).get("label") or ""
        if st.session_state.get("mile_easy_job_sig") != jsig:
            st.session_state["mile_easy_job_sig"] = jsig
            st.session_state["mile_job_miles"] = (fill or {}).get("one_way_miles") or ""
        if fill:
            import training_privacy as _tp

            st.caption(_tp.text(
                f"From {_tp.home_street(home) or 'home'} to "
                f"{_tp.address(fill['end_location']) or 'no street address on this job'}.", known=[home]
            ))
        job_miles = st.text_input("Miles", key="mile_job_miles", placeholder="Fills in from the last trip there")
        _suggest_miles_button(
            st,
            origin=home,
            destination=(fill or {}).get("end_location") or "",
            key="mile_job_suggest",
            field_key="mile_job_miles",
        )
        job_miles = str(st.session_state.get("mile_job_miles") or "")
        job_line = _counted_line(job_miles, round_trip)
        if job_line:
            st.info(job_line)
        if st.button("Log this job trip", key="mile_job_log", type="primary", width="stretch"):
            try:
                _remember_home(home)
                ml.log_job_trip(
                    chosen,
                    date_value=when.isoformat(),
                    miles=job_miles,
                    round_trip=round_trip,
                    vehicle=ml.MAIN_TRUCK_ID,
                )
            except ml.MileageLogError as exc:
                st.error(str(exc))
            else:
                _queue_maps_route(
                    st.session_state,
                    home,
                    (fill or {}).get("end_location") or "",
                )
                _flash(st.session_state, "Trip saved.")
                st.rerun()

def _review_card(st) -> None:
    """Suggested trips. Collapsed when nothing is waiting. Nothing is logged until OK."""
    try:
        suggestions = ml.load_scheduled_suggestions()
    except ml.MileageLogError as exc:
        suggestions = []
        st.error(str(exc))
    suggestions = _screen_rows(suggestions)
    with st.expander("Review", expanded=bool(suggestions)):
        st.caption(
            "Job days, estimate visits, supply runs, packet drops, and dump runs, "
            "from the last 60 days through today. "
            "Miles come from the saved place. "
            "Nothing is logged until you tap OK."
        )
        if not suggestions:
            st.caption("Nothing waiting.")
            return
        home = ml.home_base()
        import training_privacy as _tp
        if len(suggestions) > 12:
            st.caption(f"Showing 12 of {len(suggestions)}. Oldest first.")
        for sug in suggestions[:12]:
            if sug.get("stops"):
                dest = " to ".join(list(sug.get("stops") or []) + [sug.get("end_location") or "home"])
            else:
                dest = sug.get("end_location") or "no street address"
            if sug.get("miles_are_total"):
                miles_bit = (
                    f"{sug['one_way_miles']} mi for the route"
                    if sug.get("one_way_miles")
                    else "miles blank"
                )
            else:
                miles_bit = (
                    f"{sug['one_way_miles']} mi one way" if sug.get("one_way_miles") else "miles blank"
                )
            truck_name = "Second truck" if sug.get("vehicle") == ml.RAM_DUMP_ID else "Main truck"
            dest = _tp.text(dest, known=[home, sug.get("end_location")])          # QS-80
            st.markdown(
                f"**{ml.friendly_date(sug['date'])}** · {sug['label']} · {dest} · {miles_bit} · {truck_name}"
            )
            safe = "".join(ch if ch.isalnum() else "_" for ch in sug["id"])
            typed = sug.get("one_way_miles") or ""
            sug_round = bool(sug.get("round_trip", True)) and not sug.get("miles_are_total")
            if not typed:
                mile_key = f"mile_sug_miles_{safe}"
                typed = st.text_input("Miles", key=mile_key)
            preview = _counted_line(typed, sug_round)
            if preview:
                st.caption(preview)
            yes, no = st.columns(2)
            if yes.button("OK", key=f"mile_sug_yes_{safe}", type="primary", width="stretch"):
                try:
                    _remember_home(home)
                    root = ml.existing_books_root()
                    records = []
                    if root is not None:
                        import saved_estimates

                        records = saved_estimates.list_estimates(root=root)
                    ml.approve_suggestion(
                        sug["id"],
                        records,
                        miles=typed,
                        round_trip=sug_round,
                        vehicle=str(sug.get("vehicle") or ml.MAIN_TRUCK_ID),
                    )
                except ml.MileageLogError as exc:
                    st.error(str(exc))
                else:
                    _flash(st.session_state, "Trip saved.")
                    st.rerun()
            if no.button("Skip", key=f"mile_sug_skip_{safe}", width="stretch"):
                try:
                    ml.skip_suggestion(sug["id"])
                except ml.MileageLogError as exc:
                    st.error(str(exc))
                else:
                    _flash(st.session_state, "Skipped. Nothing was logged.")
                    st.rerun()


def _home_field(st) -> None:
    if "mile_easy_home" not in st.session_state:
        st.session_state["mile_easy_home"] = ml.home_base()
    home = st.text_input("Home", key="mile_easy_home", placeholder="Where the truck starts")
    if st.button("Save home", key="mile_home_save", width="stretch"):
        try:
            ml.set_home_base(home)
        except ml.MileageLogError as exc:
            st.error(str(exc))
        else:
            st.session_state["mile_more_open"] = True
            _flash(st.session_state, "Home saved.")
            st.rerun()


def _truck_switch(st) -> None:
    st.markdown("**Truck**")
    b1, b2 = st.columns(2)
    if b1.button("Main truck", key="mile_truck_main", width="stretch"):
        st.session_state["mile_easy_truck"] = ml.MAIN_TRUCK_ID
        st.rerun()
    if b2.button("Second truck", key="mile_truck_dump", width="stretch"):
        st.session_state["mile_easy_truck"] = ml.RAM_DUMP_ID
        st.rerun()


def _pick_place(st, place: dict) -> None:
    st.session_state["mile_place_id"] = place["id"]
    st.session_state["mile_easy_truck"] = place.get("vehicle") or ml.MAIN_TRUCK_ID
    st.session_state.pop("mile_place_sig", None)
    st.rerun()


def _other_stops(st) -> None:
    st.markdown("**Other stops**")
    everyday = {sid for sid, _label in _EVERYDAY_STOPS}
    places = [row for row in ml.list_saved_places() if row["id"] not in everyday]
    if not places:
        st.caption("No other stops.")
        return
    for place in places:
        if st.button(place["name"], key=f"mile_place_pick_{place['id']}", width="stretch"):
            _pick_place(st, place)


def _edit_places(st) -> None:
    st.markdown("**Edit saved stops**")
    st.caption(
        "Home Depot, the paint store, the dump, and errands start on the list. "
        "Change them here."
    )
    for place in ml.list_saved_places():
        sig = "|".join((place["id"], place["name"], place.get("address") or ""))
        if st.session_state.get(f"mile_psig_{place['id']}") != sig:
            st.session_state[f"mile_psig_{place['id']}"] = sig
            st.session_state[f"mile_pn_{place['id']}"] = place["name"]
            st.session_state[f"mile_pa_{place['id']}"] = place.get("address") or ""
        st.text_input("Name", key=f"mile_pn_{place['id']}")
        st.text_input("Address", key=f"mile_pa_{place['id']}")
        if st.button("Save place", key=f"mile_psave_{place['id']}", width="stretch"):
            try:
                ml.update_saved_place(
                    place["id"],
                    name=st.session_state.get(f"mile_pn_{place['id']}") or "",
                    address=st.session_state.get(f"mile_pa_{place['id']}") or "",
                )
            except ml.MileageLogError as exc:
                st.error(str(exc))
            else:
                _flash(st.session_state, "Place saved.")
                st.rerun()
        if st.button("Remove", key=f"mile_pdel_{place['id']}"):
            st.session_state["mile_pdel_ask"] = place["id"]
            st.rerun()
        if st.session_state.get("mile_pdel_ask") == place["id"]:
            if st.button("Yes, remove this place", key=f"mile_pdel_yes_{place['id']}"):
                try:
                    ml.remove_saved_place(place["id"])
                except ml.MileageLogError as exc:
                    st.error(str(exc))
                else:
                    if st.session_state.get("mile_place_id") == place["id"]:
                        st.session_state["mile_place_id"] = ""
                    _flash(st.session_state, "Place removed.")
                    st.rerun()
    if st.session_state.pop("mile_new_clear", False):
        st.session_state["mile_new_place_name"] = ""
        st.session_state["mile_new_place_address"] = ""
    new_name = st.text_input("New place", key="mile_new_place_name")
    new_address = st.text_input("New address", key="mile_new_place_address")
    if st.button("Add place", key="mile_place_add", width="stretch"):
        try:
            ml.add_saved_place(new_name, new_address)
        except ml.MileageLogError as exc:
            st.error(str(exc))
        else:
            st.session_state["mile_new_clear"] = True
            _flash(st.session_state, "Place added.")
            st.rerun()



def _start_card(st, choices: list[dict], *, manual: bool = False) -> None:
    import ui_style

    if st.session_state.pop("mile_s_clear", False):
        st.session_state["mile_s_purpose"] = ""
        st.session_state["mile_s_odo"] = ""
        st.session_state["mile_s_job"] = ""
        st.session_state["mile_s_pick"] = NONE
    if "mile_s_from" not in st.session_state:
        import training_privacy as _tp

        # QS-80: on the training board "Leaving from" is never prefilled with the real Home street.
        st.session_state["mile_s_from"] = _tp.prefill(ml.home_base())
    if "mile_s_date" not in st.session_state:
        st.session_state["mile_s_date"] = date.today()

    ui_style.section_label("Start a trip")
    with st.container(border=True):
        st.caption("Tap Start trip when you leave. End it when you park.")
        when = st.date_input("Date", key="mile_s_date")
        start = st.text_input("Leaving from", key="mile_s_from")
        purpose = st.text_input("Purpose", key="mile_s_purpose", placeholder="Why this drive is for work")
        vehicle = _vehicle_select(st, "mile_s_vehicle")
        odo = st.text_input("Odometer now", key="mile_s_odo", placeholder="Optional")
        remember = st.checkbox("Remember this start", key="mile_s_remember")
        with _fold(st, "Job", manual=manual):
            job, customer = _job_fields(st, choices, "mile_s_pick", "mile_s_job")
        if st.button("Start trip", key="mile_start_btn", type="primary", width="stretch"):
            try:
                ml.start_trip(
                    date_value=when.isoformat(),
                    start_location=start,
                    purpose=purpose,
                    job=job,
                    customer=customer,
                    odometer_start=odo,
                    vehicle=vehicle,
                )
                if remember and start.strip():
                    ml.set_home_base(start)
            except ml.MileageLogError as exc:
                st.error(str(exc))
            else:
                st.session_state["mile_s_clear"] = True
                _flash(st.session_state, "Trip started.")
                st.rerun()


def _end_card(st, current: dict, choices: list[dict]) -> None:
    import ui_style

    sig = current["id"]
    if st.session_state.get("mile_end_sig") != sig:
        st.session_state["mile_end_sig"] = sig
        st.session_state["mile_end_where"] = ""
        st.session_state["mile_end_purpose"] = current.get("purpose") or ""
        st.session_state["mile_end_miles"] = ""
        st.session_state["mile_end_odo"] = ""
        st.session_state["mile_end_round"] = False
        st.session_state["mile_end_job"] = current.get("job") or ""
        st.session_state["mile_end_pick"] = NONE
        st.session_state.pop("mile_end_vehicle", None)

    ui_style.section_label("Trip in progress")
    with st.container(border=True):
        odo = current.get("odometer_start") or ""
        odo_bit = f" · odometer {odo}" if odo else ""
        st.markdown(
            f"**{ml.friendly_date(current['date'])}** · left {current['start_location']}{odo_bit}"
        )
        vehicle = _vehicle_select(st, "mile_end_vehicle", current=current.get("vehicle") or "")
        end = st.text_input("Where you stopped", key="mile_end_where")
        purpose = st.text_input("Purpose", key="mile_end_purpose")
        miles = st.text_input("Miles", key="mile_end_miles", placeholder="One way if round trip is on")
        odo_end = st.text_input("Ending odometer", key="mile_end_odo", placeholder="Optional if you entered miles")
        round_trip = st.checkbox("Round trip", key="mile_end_round")
        if round_trip:                                 # QS-82: the help line only when the box is on
            st.caption("Round trip doubles the miles you type. Odometer readings already include the drive back.")
        with st.expander("Job", expanded=False):
            job, customer = _job_fields(st, choices, "mile_end_pick", "mile_end_job")
            if not customer:
                customer = current.get("customer") or ""
            if not job:
                job = current.get("job") or ""
        if st.button("End trip", key="mile_end_btn", type="primary", width="stretch"):
            try:
                ml.end_trip(
                    current["id"],
                    end_location=end,
                    purpose=purpose,
                    job=job,
                    customer=customer,
                    odometer_end=odo_end,
                    miles=miles,
                    round_trip=round_trip,
                    vehicle=vehicle,
                )
            except ml.MileageLogError as exc:
                st.error(str(exc))
            else:
                _flash(st.session_state, "Trip saved.")
                st.rerun()
        if st.button("Cancel this trip", key="mile_cancel"):
            st.session_state["mile_cancel_ask"] = current["id"]
            st.rerun()
        if st.session_state.get("mile_cancel_ask") == current["id"]:
            st.caption("This drops the trip in progress.")
            if st.button("Yes, cancel it", key="mile_cancel_yes"):
                try:
                    ml.delete_trip(current["id"])
                except ml.MileageLogError as exc:
                    st.error(str(exc))
                else:
                    st.session_state.pop("mile_cancel_ask", None)
                    _flash(st.session_state, "Trip canceled.")
                    st.rerun()


def _quick_card(st, choices: list[dict], *, manual: bool = False) -> None:
    import ui_style

    _flush_maps_route(st)
    if st.session_state.pop("mile_q_clear", False):
        for key in (
            "mile_q_start", "mile_q_end", "mile_q_purpose", "mile_q_miles",
            "mile_q_odo_s", "mile_q_odo_e", "mile_q_job",
        ):
            st.session_state[key] = ""
        st.session_state["mile_q_round"] = False
        st.session_state["mile_q_pick"] = NONE
        st.session_state["mile_q_date"] = date.today()
    if "mile_q_date" not in st.session_state:
        st.session_state["mile_q_date"] = date.today()

    ui_style.section_label("Log a finished trip")
    with st.container(border=True):
        st.caption("For a drive you already finished. Miles are one way when round trip is on.")
        when = st.date_input("Date", key="mile_q_date")
        start = st.text_input("Leaving from", key="mile_q_start")
        end = st.text_input("Where you stopped", key="mile_q_end")
        purpose = st.text_input("Purpose", key="mile_q_purpose")
        vehicle = _vehicle_select(st, "mile_q_vehicle")
        miles = st.text_input("Miles", key="mile_q_miles")
        _suggest_miles_button(
            st,
            origin=start,
            destination=end,
            key="mile_q_suggest",
            field_key="mile_q_miles",
        )
        miles = str(st.session_state.get("mile_q_miles") or "")
        odo_s = st.text_input("Odometer start", key="mile_q_odo_s")
        odo_e = st.text_input("Odometer end", key="mile_q_odo_e")
        round_trip = st.checkbox("Round trip", key="mile_q_round")
        with _fold(st, "Job", manual=manual):
            job, customer = _job_fields(st, choices, "mile_q_pick", "mile_q_job")
        if st.button("Save trip", key="mile_save_btn", type="primary", width="stretch"):
            try:
                ml.save_trip(
                    date_value=when.isoformat(),
                    start_location=start,
                    end_location=end,
                    purpose=purpose,
                    job=job,
                    customer=customer,
                    odometer_start=odo_s,
                    odometer_end=odo_e,
                    miles=miles,
                    round_trip=round_trip,
                    vehicle=vehicle,
                )
            except ml.MileageLogError as exc:
                st.error(str(exc))
            else:
                _queue_maps_route(st.session_state, start, end)
                st.session_state["mile_q_clear"] = True
                _flash(st.session_state, "Trip saved.")
                st.rerun()


def _vehicle_card(st, *, manual: bool = False) -> None:
    import ui_style

    ui_style.section_label("Trucks")
    rows = ml.list_vehicles()
    for row in rows:
        bits = [row["name"]]
        bits.append("actual cost" if row["method"] == "actual" else "standard mileage")
        if row.get("main"):
            bits.append("main truck")
        if row.get("retired"):
            bits.append("archived")
        st.caption(" · ".join(bits))
    st.caption("The Main truck is the main truck. The Second truck is for dump runs. Removing a truck archives it. Its trips stay.")
    with _fold(st, "Add or change a truck", manual=manual):
        name = st.text_input("Name", key="mile_veh_name", placeholder="Van")
        method = _method_select(st, "mile_veh_method")
        if st.button("Add vehicle", key="mile_veh_add", width="stretch"):
            try:
                ml.add_vehicle(name, method)
            except ml.MileageLogError as exc:
                st.error(str(exc))
            else:
                st.session_state["mile_veh_name"] = ""
                _flash(st.session_state, "Vehicle added.")
                st.rerun()
        current = _vehicle_select(st, "mile_veh_pick", include_retired=True)
        picked = next((row for row in rows if row["id"] == current), None)
        if picked and st.session_state.get("mile_veh_for") != current:
            st.session_state["mile_veh_for"] = current
            st.session_state["mile_veh_edit_method"] = (
                "Actual cost" if picked["method"] == "actual" else "Standard mileage"
            )
        new_name = st.text_input("New name", key="mile_veh_rename", placeholder="Leave blank to keep the name")
        new_method = _method_select(st, "mile_veh_edit_method")
        if st.button("Save vehicle", key="mile_veh_save", width="stretch"):
            try:
                ml.edit_vehicle(current, name=new_name or None, method=new_method)
            except ml.MileageLogError as exc:
                st.error(str(exc))
            else:
                _flash(st.session_state, "Vehicle saved.")
                st.rerun()
        if st.button("Set as main truck", key="mile_veh_main", width="stretch"):
            try:
                ml.set_main_vehicle(current)
            except ml.MileageLogError as exc:
                st.error(str(exc))
            else:
                _flash(st.session_state, "Main truck updated.")
                st.rerun()
        if st.button("Remove", key="mile_veh_retire", width="stretch"):
            try:
                ml.remove_vehicle(current)
            except ml.MileageLogError as exc:
                st.error(str(exc))
            else:
                _flash(st.session_state, "Vehicle archived. Its trips stay on the log.")
                st.rerun()


def _counted_label(status: object) -> str:
    return {
        "exact": "Exact",
        "estimated": "Estimated",
        "missing": "Missing",
        "check": "Check readings",
    }.get(str(status or ""), "—")


def _reading_keypad(prefix: str) -> str:
    return f"""
<script>
const markReading = () => {{
  const doc = window.parent.document || document;
  const root = doc.querySelector('[class*="st-key-{prefix}_miles"]');
  if (!root) return;
  root.querySelectorAll("input").forEach((el) => {{
    el.setAttribute("inputmode", "decimal");
  }});
}};
markReading();
setTimeout(markReading, 50);
setTimeout(markReading, 400);
</script>
"""


def _photo_bytes(uploaded) -> tuple[str, bytes] | None:
    if uploaded is None:
        return None
    data = uploaded.getvalue()
    name = str(getattr(uploaded, "name", "") or "odometer.jpg")
    return name, data


def render_odometer_readings(
    st,
    *,
    year: int,
    truck_name: str,
    key_prefix: str,
    show_status: bool = True,
    flash_key: str = "mile_flash",
    manual: bool = False,
) -> None:
    """Dated odometer readings for one truck. The Mileage page and the phone trip log both use this."""
    st.html(_reading_keypad(key_prefix), unsafe_allow_javascript=True)
    if not truck_name:
        st.caption("Add a truck before saving an odometer reading.")
        return

    summary = year_summary_for_screen(int(year))
    match = next((row for row in summary.get("vehicles") or [] if row.get("name") == truck_name), None)
    if show_status and match:
        counted = _counted_label(match.get("miles_status"))
        miles = match.get("vehicle_miles") or "—"
        business = match.get("miles") or "0.0"
        percent = ml.business_percent_label(match.get("business_use_pct"))
        if percent[:1].isdigit():
            percent = f"{percent}%"
        percent = percent or "—"
        note = str(match.get("miles_note") or "")
        status = str(match.get("miles_status") or "")
        between = str(match.get("span_business_miles") or "")
        if status == "exact":
            st.caption(
                f"{truck_name}: {miles} total miles, {business} business miles, {percent} business. Exact."
            )
        elif note:
            st.warning(f"{truck_name}: {note}")
            if match.get("vehicle_miles") and between and between != str(business):
                st.caption(
                    f"{miles} odometer miles between the readings ({counted}). "
                    f"{between} business miles between those dates. {percent} business. "
                    f"{business} business miles for the whole year."
                )
            elif match.get("vehicle_miles"):
                st.caption(
                    f"{miles} total miles ({counted}). {business} business miles. {percent} business."
                )
            else:
                st.caption(f"{business} business miles. The business percent stays blank.")
        else:
            st.caption(f"{truck_name}: {business} business miles. {counted}.")

    prefix = key_prefix
    edit_key = f"{prefix}_edit_id"
    loaded_key = f"{prefix}_loaded"
    date_key = f"{prefix}_date"
    miles_key = f"{prefix}_miles"
    note_key = f"{prefix}_note"
    edit_id = str(st.session_state.get(edit_key) or "")
    token = (edit_id, truck_name)
    if st.session_state.get(loaded_key) != token:
        rec = ml.get_odometer_reading(edit_id) if edit_id else None
        if edit_id and (rec is None or rec.get("archived")):
            edit_id = ""
            st.session_state[edit_key] = ""
            token = ("", truck_name)
            rec = None
        if rec:
            st.session_state[date_key] = date.fromisoformat(str(rec["date"]))
            st.session_state[miles_key] = rec["reading"]
            st.session_state[note_key] = rec["note"]
        else:
            st.session_state[date_key] = date.today()
            st.session_state[miles_key] = ""
            st.session_state[note_key] = ""
        st.session_state[loaded_key] = token
        edit_id = str(st.session_state.get(edit_key) or "")

    st.caption(
        "Date and odometer miles. A photo and a note are optional. "
        "Removing a reading keeps it in the file. It stops counting. Put it back if that was a mistake."
    )
    if edit_id:
        st.caption("Editing this reading. Save, or cancel to leave it as it is.")
    reading_day = st.date_input("Reading date", key=date_key)
    day_reading = st.text_input("Odometer miles", key=miles_key, placeholder="45210")
    day_note = st.text_input("Note", key=note_key, placeholder="Optional. Oil change, inspection, year start.")
    photo_n = int(st.session_state.get(f"{prefix}_photo_n") or 0)
    shot = st.camera_input("Photo of the odometer", key=f"{prefix}_cam_{photo_n}")
    upload = st.file_uploader(
        "Or choose a photo",
        type=["jpg", "jpeg", "png", "webp", "heic", "heif"],
        key=f"{prefix}_file_{photo_n}",
    )
    if edit_id:
        current = ml.get_odometer_reading(edit_id)
        if current and current.get("photo") and shot is None and upload is None:
            st.caption("Leave the photo empty to keep the one already saved.")
    photo = _photo_bytes(shot) or _photo_bytes(upload)
    save_truck = truck_name
    if edit_id:
        editing = ml.get_odometer_reading(edit_id)
        if editing and editing.get("vehicle"):
            save_truck = str(editing["vehicle"])
            if save_truck != truck_name:
                st.caption(
                    f"This reading stays on {save_truck}. "
                    "Saving does not move it to the truck selected above."
                )
    save_label = "Save changes" if edit_id else "Save odometer reading"
    if st.button(save_label, key=f"{prefix}_save", width="stretch"):
        try:
            if edit_id:
                ml.edit_odometer_reading(
                    edit_id,
                    reading_day.isoformat(),
                    day_reading,
                    save_truck,
                    note=day_note,
                    photo=photo,
                )
            else:
                ml.set_odometer_reading(
                    reading_day.isoformat(),
                    day_reading,
                    truck_name,
                    note=day_note,
                    photo=photo,
                )
        except ml.MileageLogError as exc:
            st.error(str(exc))
        else:
            st.session_state[edit_key] = ""
            st.session_state[loaded_key] = None
            st.session_state[f"{prefix}_photo_n"] = photo_n + 1
            st.session_state[flash_key] = "Odometer reading saved."
            st.rerun()
    if edit_id and st.button("Cancel", key=f"{prefix}_cancel", width="stretch"):
        st.session_state[edit_key] = ""
        st.session_state[loaded_key] = None
        st.rerun()

    used = set()
    if match:
        used.add(str(match.get("reading_start_date") or ""))
        used.add(str(match.get("reading_end_date") or ""))
    dated = list(reversed(ml.odometer_readings(truck_name)))
    if dated:
        st.caption("Readings on this truck. The ones used for this year are marked.")
    else:
        st.caption("No odometer readings for this truck yet.")
    for rec in dated:
        mark = " · used for this year" if rec["date"] in used else ""
        with st.container(border=True):
            bits = f"{ml.friendly_date(rec['date'])} · {rec['reading']}{mark}"
            st.caption(bits)
            if rec.get("note"):
                st.caption(str(rec["note"]))
            if rec.get("photo"):
                try:
                    st.image(ml.odometer_photo_bytes(str(rec["photo"])), width="stretch")
                except ml.MileageLogError:
                    st.caption("The photo is named on the reading, but the file is not beside the mileage log.")
                except Exception:
                    st.caption("Photo saved. This screen cannot preview that file.")
            if st.button("Edit", key=f"{prefix}_edit_{rec['id']}", width="stretch"):
                st.session_state[edit_key] = rec["id"]
                st.session_state[loaded_key] = None
                st.rerun()
            if st.button("Remove", key=f"{prefix}_rm_{rec['id']}", width="stretch"):
                st.session_state[f"{prefix}_ask"] = rec["id"]
                st.rerun()
            if st.session_state.get(f"{prefix}_ask") == rec["id"]:
                st.caption("This keeps the reading in the file. It stops counting.")
                if st.button("Yes, remove it", key=f"{prefix}_yes_{rec['id']}", width="stretch"):
                    try:
                        ml.remove_odometer_reading(rec["id"])
                    except ml.MileageLogError as exc:
                        st.error(str(exc))
                    else:
                        if st.session_state.get(edit_key) == rec["id"]:
                            st.session_state[edit_key] = ""
                            st.session_state[loaded_key] = None
                        st.session_state.pop(f"{prefix}_ask", None)
                        st.session_state[flash_key] = "Reading removed. It stays in the file and is not counted."
                        st.rerun()
                if st.button("Keep it", key=f"{prefix}_no_{rec['id']}", width="stretch"):
                    st.session_state.pop(f"{prefix}_ask", None)
                    st.rerun()

    removed = [row for row in ml.odometer_readings(truck_name, include_archived=True) if row.get("archived")]
    if removed:
        with _fold(st, "Removed readings", manual=manual):
            st.caption("These stay on the file. Put one back if the remove was a mistake.")
            for rec in reversed(removed):
                st.caption(f"{ml.friendly_date(rec['date'])} · {rec['reading']}")
                if st.button("Put it back", key=f"{prefix}_back_{rec['id']}", width="stretch"):
                    try:
                        ml.restore_odometer_reading(rec["id"])
                    except ml.MileageLogError as exc:
                        st.error(str(exc))
                    else:
                        st.session_state[flash_key] = "Reading put back."
                        st.rerun()


def _year_card(st, *, manual: bool = False) -> None:
    import ui_style

    ui_style.section_label("Year summary")
    years = ml.years_on_file()
    this_year = date.today().year
    index = years.index(this_year) if this_year in years else 0
    year = st.selectbox("Year", years, index=index, key="mile_year", filter_mode=None)
    summary = year_summary_for_screen(year)

    c1, c2, c3 = st.columns(3)
    c1.metric("Business miles", summary["business_miles"])
    c2.metric("Trips", summary["trip_count"])
    c3.metric("Business use", f"{summary['business_use_pct']}%" if summary["business_use_pct"] else "—")
    for line in ml.summary_lines(summary)[2:]:
        if any(
            phrase in line
            for phrase in ("no vehicle", "stays blank", "Estimated.", "Check the odometer", "higher than the odometer")
        ):
            st.warning(line)
        else:
            st.caption(line)
    blank = ml.blank_vehicle_count()
    if blank:
        word = "trip" if blank == 1 else "trips"
        st.caption(f"Put the {blank} {word} with no truck on the main truck.")
        if st.checkbox("Yes, move them to the main truck", key="mile_backfill_ok"):
            if st.button("Put them on the main truck", key="mile_backfill", width="stretch"):
                try:
                    moved = ml.assign_blank_trips_to_main()
                except ml.MileageLogError as exc:
                    st.error(str(exc))
                else:
                    _flash(st.session_state, f"{moved} trips are on the main truck. Re-tag any Ram runs.")
                    st.rerun()
    if summary.get("vehicles"):
        truck_rows = []
        for row in summary["vehicles"]:
            label = ml.business_percent_label(row["business_use_pct"])
            if label[:1].isdigit():
                label = f"{label}%"
            counted = {
                "exact": "Exact",
                "estimated": "Estimated",
                "missing": "Missing",
                "check": "Check readings",
            }.get(row.get("miles_status") or "", "—")
            truck_rows.append({
                "Vehicle": row["name"] + (" · main" if row["main"] else ""),
                "Method": "Standard mileage" if row["method"] == "standard" else "Actual cost",
                "Business miles this year": row["miles"],
                "Miles between readings": row.get("span_business_miles") or "—",
                "Odometer miles": row["vehicle_miles"] or "—",
                "Business percent": label or "—",
                "Counted": counted,
            })
        st.dataframe(
            truck_rows,
            hide_index=True,
            width="stretch",
        )
        st.caption(
            "Business miles this year is every trip in the year. "
            "Miles between readings is what the business percent uses."
        )

    st.caption(
        "Business-use percent is business miles divided by the odometer miles for that truck and year."
    )
    st.caption(
        "January 1 and December 31 odometer readings turn business miles into the business-use percent. "
        "A reading on another day is used when those two are missing, and that year is marked estimated."
    )
    truck_names = [row["name"] for row in ml.list_vehicles()] or ["Main truck"]
    truck_name = st.selectbox("Truck", truck_names, key="mile_odo_truck", filter_mode=None)
    stored = ml.year_odometer(year, truck_name) or {"start": "", "end": ""}
    if st.session_state.get("mile_odo_for") != (year, truck_name):
        st.session_state["mile_odo_for"] = (year, truck_name)
        st.session_state["mile_odo_start"] = stored["start"]
        st.session_state["mile_odo_end"] = stored["end"]
    odo_start = st.text_input("January 1 odometer", key="mile_odo_start")
    odo_end = st.text_input("December 31 odometer", key="mile_odo_end")
    b1, b2 = st.columns(2)
    if b1.button("Save readings", key="mile_odo_save", width="stretch"):
        try:
            ml.set_year_odometer(year, odo_start, odo_end, vehicle=truck_name)
        except ml.MileageLogError as exc:
            st.error(str(exc))
        else:
            _flash(st.session_state, "Odometer readings saved.")
            st.rerun()
    if b2.button("Clear this pair", key="mile_odo_clear", width="stretch"):
        ml.clear_year_odometer(year, truck_name)
        st.session_state["mile_odo_for"] = None
        _flash(st.session_state, "January 1 and December 31 pair cleared. Dated readings stay.")
        st.rerun()
    st.caption("Clear this pair does not remove a dated reading or its photo.")
    render_odometer_readings(
        st,
        year=int(year),
        truck_name=truck_name,
        key_prefix="mile_read",
        show_status=False,
        manual=manual,
    )

    rows = _screen_rows(list(reversed(ml.trips_in_year(year))))
    d1, d2 = st.columns(2)
    d1.download_button(
        "Download trips CSV",
        data=ml.export_csv_bytes(rows),
        file_name=f"mileage-trips-{year}.csv",
        mime="text/csv",
        key="mile_dl_trips",
        width="stretch",
    )
    d2.download_button(
        "Download year summary",
        data=ml.year_summary_csv_bytes(summary),
        file_name=f"mileage-summary-{year}.csv",
        mime="text/csv",
        key="mile_dl_year",
        width="stretch",
    )
    st.dataframe(
        [{"Month": row["label"], "Trips": row["trips"], "Miles": row["miles"]} for row in summary["by_month"]],
        hide_index=True,
        width="stretch",
    )
    if summary["by_job"]:
        st.dataframe(
            [{"Job": row["job"], "Trips": row["trips"], "Miles": row["miles"]} for row in summary["by_job"]],
            hide_index=True,
            width="stretch",
        )
    else:
        st.caption("No finished trips this year yet.")


def _import_card(st, *, manual: bool = False) -> None:
    import ui_style

    ui_style.section_label("Load past trips")
    with _fold(st, "Import a CSV", manual=manual):
        st.caption(
            "Places are from and to (or start_location and end_location). "
            "start and end are the times, not the places. source and notes are kept. "
            "The miles column is the business miles that count. Loading a file adds or updates trips. "
            "It does not erase trips already in the log."
        )
        st.download_button(
            "Download a blank CSV",
            data=ml.template_csv().encode("utf-8"),
            file_name="mileage-trips-blank.csv",
            mime="text/csv",
            key="mile_dl_blank",
            width="stretch",
        )
        upload_n = int(st.session_state.get("mile_upload_n") or 0)
        uploaded = st.file_uploader("CSV file", type=["csv"], key=f"mile_upload_{upload_n}")
        if st.button("Load trips", key="mile_import_btn", width="stretch", disabled=uploaded is None):
            try:
                result = ml.import_csv(uploaded.getvalue())
            except ml.MileageLogError as exc:
                st.error(str(exc))
            else:
                st.session_state["mile_import_result"] = result
                st.session_state["mile_upload_n"] = upload_n + 1
                _flash(
                    st.session_state,
                    f"Added {result['added']}. Updated {result['updated']}. "
                    f"Skipped {result['skipped']} already in the log.",
                )
                st.rerun()
        result = st.session_state.get("mile_import_result") or {}
        for line in result.get("errors") or []:
            st.error(line)
        missing = int(result.get("missing_purpose") or 0)
        if missing:
            st.caption(f"{missing} trips in the log still need a purpose.")


def _shown_route(trip: dict) -> str:
    """QS-80: the route line, with every real street masked on the training board."""
    import training_privacy as _tp

    return _tp.text(ml.display_route(trip), known=[ml.home_base(), ml.pinned_home_address()])


def _trip_blurb(st, trip: dict, names: dict[str, str]) -> None:
    miles = trip.get("miles") or "no miles"
    if trip.get("status") == "open":
        flag = " · in progress"
    elif trip.get("status") == "archived":
        flag = " · archived"
    else:
        flag = ""
    round_bit = " · round trip" if trip.get("round_trip") and trip.get("status") == "complete" else ""
    who = ml.group_label(trip)
    who_bit = "" if who == "(no job)" else f" · {who}"
    truck = names.get(trip.get("vehicle") or "") or ""
    truck_bit = f" · {truck}" if truck else ""
    st.markdown(
        f"**{ml.friendly_date(trip['date'])}** · {miles} mi{round_bit}{flag}{who_bit}{truck_bit}  \n"
        f"{_shown_route(trip)}  \n"
        f"{trip.get('purpose') or ''}"
    )
    if not trip.get("vehicle"):
        st.warning("This trip has no vehicle.")


def _month_header(block: dict) -> str:
    bits = [f"{block['business_miles']} business miles"]
    if block.get("dollars"):
        bits.append(block["dollars"])
    actual = str(block.get("actual_miles") or "")
    if actual and actual != "0.0":
        bits.append(f"{actual} actual-cost miles")
    return " · ".join(bits)


def _render_month(st, block: dict, names: dict[str, str], *, title: bool = True) -> None:
    if title:
        st.markdown(f"**{block['label']}** · {_month_header(block)}")
    if block.get("rate_gap"):
        st.caption("Some days have no IRS rate saved, so those miles are not in the dollar total.")
    if not block["weeks"]:
        st.caption("No trips this month.")
        return
    for week in block["weeks"]:
        st.caption(f"{week['label']} · {week['miles']} mi")
        for trip in week["trips"]:
            _trip_blurb(st, trip, names)


def _business_use_line(year: int) -> str:
    summary = year_summary_for_screen(year)
    label = ml.business_percent_label(summary.get("business_use_pct"))
    if label and label[:1].isdigit():
        return (
            f"Business use {label}%. "
            "That is business miles divided by total odometer miles."
        )
    if label:
        return label
    return (
        "Business use is business miles divided by total odometer miles. "
        "It shows after the January 1 and December 31 readings are saved."
    )


def _today_card(st=None) -> None:
    """Today's trips on the desk Mileage home. Read-only. America/New_York."""
    import ui_style

    if st is None:
        import streamlit as st

    ui_style.section_label("Today's trips")
    try:
        rows = today_trip_rows(
            _screen_rows(ml.load_trips()),
            day=eastern_today(),
            places=ml.list_saved_places(),
            vehicles=ml.list_vehicles(),
        )
    except ml.MileageLogError as exc:
        st.error(str(exc))
        return
    if not rows:
        st.caption("No trips logged today")
        return
    for row in rows:
        st.markdown(row["line"])
    st.caption(today_miles_line(rows))


def _list_card(st) -> None:
    import ui_style

    ui_style.section_label("Recent trips")
    rows = recent_trips_for_screen(5)
    if not rows:
        st.caption("No trips yet.")
        return
    names = {row["id"]: row["name"] for row in ml.list_vehicles()}
    for trip in rows:
        _trip_blurb(st, trip, names)


def _older_trips(st) -> None:
    import ui_style

    year = int(st.session_state.get("mile_year") or date.today().year)
    all_rows = ml.trips_in_year(year)
    rows = _screen_rows(all_rows)
    ui_style.section_label("Trips")
    st.caption(_business_use_line(year))
    query = st.text_input("Search job or truck", key="mile_find", placeholder="Job name or truck")
    st.caption("This month is open. Older months stay closed. The CSV has every trip.")
    if not rows:
        import lab_training

        if all_rows and lab_training.training_board_on():
            st.caption("No trips on this training board.")
        else:
            st.caption(f"No trips in {year} yet.")
        return
    names = {row["id"]: row["name"] for row in ml.list_vehicles()}
    today = date.today()
    open_month = today.month if year == today.year else 12
    if query.strip():
        shown = False
        for month in range(12, 0, -1):
            block = month_log_for_screen(year, month, query=query)
            if not block["trip_count"]:
                continue
            shown = True
            _render_month(st, block, names)
        if not shown:
            st.caption("Nothing matches that search.")
    else:
        current = month_log_for_screen(year, open_month)
        week_start = (today - timedelta(days=today.weekday())).isoformat()
        if year == today.year and open_month == today.month:
            this_week = [week for week in current["weeks"] if week["start"] == week_start]
            earlier = [week for week in current["weeks"] if week["start"] != week_start]
            if this_week:
                _render_month(st, {**current, "weeks": this_week}, names)
            else:
                st.markdown(f"**{current['label']}** · {_month_header(current)}")
                st.caption("No trips this week.")
            if earlier:
                st.markdown("**Earlier this month**")
                _render_month(st, {**current, "weeks": earlier}, names, title=False)
        else:
            _render_month(st, current, names)
        for month in range(open_month - 1, 0, -1):
            block = month_log_for_screen(year, month)
            if not block["trip_count"]:
                continue
            st.markdown(f"**{block['label']}** · {_month_header(block)}")
            _render_month(st, block, names, title=False)

    import training_privacy as _tp

    known_home = [ml.home_base(), ml.pinned_home_address()]
    labels = []
    by_label: dict[str, dict] = {}
    for trip in rows:
        # QS-80: trip labels carry the route; masked on the training board.
        label = _tp.text(ml.trip_label(trip), known=known_home)
        if label in by_label:
            label = f"{label} ({trip['id']})"
        labels.append(label)
        by_label[label] = trip
    st.markdown("**Change or delete a trip**")
    pick = st.selectbox("Trip", labels, key="mile_edit_pick", filter_mode=None)
    trip = by_label[pick]
    if _tp.on():
        # QS-80: read-only on the training board: masked captions, no street inputs, no Save or Delete.
        st.caption(f"Leaving from: {_tp.text(trip.get('start_location') or '—', known=known_home)}")
        st.caption(f"Where you stopped: {_tp.text(trip.get('end_location') or '—', known=known_home)}")
        st.caption("Turn the training board off to change trips.")
        return
    if trip.get("status") == "open":
        st.caption("This trip is still in progress. End it or cancel it at the top.")
        return
    if trip.get("status") == "archived":
        st.caption("Archived. It stays on the file and is not counted. Saving it counts it again.")
    sig = trip["id"] + "|" + (trip.get("updated_at") or "")
    if st.session_state.get("mile_edit_sig") != sig:
        st.session_state["mile_edit_sig"] = sig
        st.session_state["mile_edit_date"] = date.fromisoformat(trip["date"])
        st.session_state["mile_edit_start"] = trip.get("start_location") or ""
        st.session_state["mile_edit_end"] = trip.get("end_location") or ""
        st.session_state["mile_edit_purpose"] = trip.get("purpose") or ""
        st.session_state["mile_edit_job"] = trip.get("job") or ""
        st.session_state["mile_edit_customer"] = trip.get("customer") or ""
        st.session_state["mile_edit_round"] = bool(trip.get("round_trip"))
        st.session_state["mile_edit_odo_s"] = trip.get("odometer_start") or ""
        st.session_state["mile_edit_odo_e"] = trip.get("odometer_end") or ""
        st.session_state.pop("mile_edit_vehicle", None)
        if trip.get("odometer_start") and trip.get("odometer_end"):
            st.session_state["mile_edit_miles"] = ""
        else:
            st.session_state["mile_edit_miles"] = trip.get("one_way_miles") or ""
    when = st.date_input("Date", key="mile_edit_date")
    start = st.text_input("Leaving from", key="mile_edit_start")
    end = st.text_input("Where you stopped", key="mile_edit_end")
    purpose = st.text_input("Purpose", key="mile_edit_purpose")
    locked = ml.retired_vehicle(trip.get("vehicle") or "")
    if locked:
        st.session_state["mile_edit_locked"] = ml.vehicle_label(locked)
        st.text_input("Vehicle", key="mile_edit_locked", disabled=True)
        st.caption("This truck is archived. The trip stays on it.")
        vehicle = locked["id"]
    else:
        vehicle = _vehicle_select(
            st,
            "mile_edit_vehicle",
            current=trip.get("vehicle") or "",
            include_retired=True,
        )
    job = st.text_input("Job", key="mile_edit_job")
    customer = st.text_input("Customer", key="mile_edit_customer")
    miles = st.text_input("Miles (one way if round trip)", key="mile_edit_miles")
    odo_s = st.text_input("Odometer start", key="mile_edit_odo_s")
    odo_e = st.text_input("Odometer end", key="mile_edit_odo_e")
    round_trip = st.checkbox("Round trip", key="mile_edit_round")
    if st.button("Save changes", key="mile_edit_save", width="stretch"):
        try:
            ml.save_trip(
                trip_id=trip["id"],
                date_value=when.isoformat(),
                start_location=start,
                end_location=end,
                purpose=purpose,
                job=job,
                customer=customer,
                odometer_start=odo_s,
                odometer_end=odo_e,
                miles=miles,
                round_trip=round_trip,
                vehicle=vehicle,
            )
        except ml.MileageLogError as exc:
            st.error(str(exc))
        else:
            st.session_state.pop("mile_edit_sig", None)
            _flash(st.session_state, "Trip updated.")
            st.rerun()
    if st.button("Delete trip", key="mile_edit_del"):
        st.session_state["mile_del_ask"] = trip["id"]
        st.rerun()
    if st.session_state.get("mile_del_ask") == trip["id"]:
        st.caption("This removes the trip from the log.")
        if st.button("Yes, delete it", key="mile_edit_del_yes"):
            try:
                ml.delete_trip(trip["id"])
            except ml.MileageLogError as exc:
                st.error(str(exc))
            else:
                st.session_state.pop("mile_del_ask", None)
                st.session_state.pop("mile_edit_sig", None)
                _flash(st.session_state, "Trip deleted.")
                st.rerun()
