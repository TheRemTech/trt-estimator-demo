"""Local business mileage log for Schedule C.

The only writer of mileage.json (lock +.bak), same pattern as customers.json.
Trips stay on this computer. Nothing here emails, tracks the truck, or
invents a mileage rate. A year holds one rate, or several rates that each
cover their own dates. Miles are typed. A one-time lookup runs only when
TRT_MILEAGE_LOOKUP is on. That switch is off unless it is set, and turning
it on sends the address to OpenStreetMap. There is no GPS and no paid
mileage service.

A phone leg is one From and one To. The miles are typed on the phone.
That save does not read a GPS position and does not ask a map for a distance.
Phone Suggest reuses miles only when a prior trip or a remembered route
used the same From and To. A trip that only ended at To does not count.
When none match, it asks Nominatim and OSRM for one-way miles. That
lookup is not the TRT_MILEAGE_LOOKUP switch, and it does not write the log.

Trip CSV columns (export and import):

 date, start_time, end_time, start_location, end_location, stops, purpose, miles,
 one_way_miles, odometer_start, odometer_end, round_trip, job, customer,
 source, notes, id, status, archived, vehicle

``start`` and ``end`` on a rebuilt sheet are the times. Places are ``from``
and ``to`` (or start_location and end_location). ``source`` and ``notes``
are kept. A column that is missing on an update leaves the old value.

``miles`` is the business miles that count. ``one_way_miles`` is what was
typed before a round-trip double. Odometer start and end already include
the whole drive, so a round trip does not double them.

A dated odometer reading is one truck, one date, and the miles on the
odometer. A note and a photo are optional. Removing a reading archives the
row in mileage.json. Put that row back to undo the remove. mileage.json.bak
is only the previous save of the whole file.

Total miles for a tax year are the later reading minus the earlier one.
January 1 and December 31 are exact. A reading up to 31 days outside the
year can stand in, and that year is marked estimated. Farther readings are
not used. The business percent uses the trips logged on or between the two
reading dates, divided by the odometer miles between them. One reading, or
none, leaves the business percent blank.
"""

from __future__ import annotations

import csv
import io
import json
import os
import shutil
import threading
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from zoneinfo import ZoneInfo

from finance_start import finance_visible, finance_year

MILEAGE_PATH = Path(
    os.environ.get("TRT_MILEAGE_PATH", "").strip()
    or (Path(__file__).resolve().parent / "mileage.json")
)
_LOCK_TIMEOUT_SEC = 15.0
_TENTH = Decimal("0.1")
_EASTERN = ZoneInfo("America/New_York")
MILES_CONFIRM = Decimal("300")
# A second tap of the same Save, not a drive logged earlier today.
DOUBLE_TAP_SECONDS = 3
DOUBLE_TAP_MESSAGE = "That drive was just saved."
_MAX_IMPORT_BYTES = 2_000_000
_MAX_IMPORT_ROWS = 5000

CSV_COLUMNS = (
    "date",
    "start_time",
    "end_time",
    "start_location",
    "end_location",
    "stops",
    "purpose",
    "miles",
    "one_way_miles",
    "odometer_start",
    "odometer_end",
    "round_trip",
    "job",
    "customer",
    "source",
    "notes",
    "id",
    "status",
    "archived",
    "vehicle",
)

_HEADER_ALIASES = {
    "from": "start_location",
    "origin": "start_location",
    "to": "end_location",
    "destination": "end_location",
    "stop": "stops",
    "extra_stops": "stops",
    "waypoints": "stops",
    "start": "start_time",
    "end": "end_time",
    "time_start": "start_time",
    "time_end": "end_time",
    "business_purpose": "purpose",
    "why": "purpose",
    "miles_driven": "miles",
    "business_miles": "miles",
    "total_miles": "miles",
    "odo_start": "odometer_start",
    "odometer_begin": "odometer_start",
    "beginning_odometer": "odometer_start",
    "odo_end": "odometer_end",
    "ending_odometer": "odometer_end",
    "roundtrip": "round_trip",
    "is_round_trip": "round_trip",
    "customer_name": "customer",
    "job_name": "job",
    "trip_id": "id",
    "is_archived": "archived",
    "note": "notes",
    "trip_notes": "notes",
    "vehicle_id": "vehicle",
    "vehicle_name": "vehicle",
}

MAIN_TRUCK_ID = "main-truck"
# Saved place that stays pinned to home_base. The street comes from the file.
HOME_PLACE_ID = "home"
HOME_PLACE_NAME = "Home"
RAM_DUMP_ID = "ram-dump"
TRIP_PURPOSES = (
    "Estimate trip",
    "Sales & meetings",
    "Job-site day",
    "Supply run",
    "Dump run",
    "Other",
)
_MAX_STOPS = 12

_MONTHS = (
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
)


class MileageLogError(Exception):
    """mileage.json could not be read, or a trip was refused. Nothing new was written for that action."""


def _seed_vehicles() -> list[dict]:
    return [
        {
            "id": MAIN_TRUCK_ID,
            "name": "Main truck",
            "method": "standard",
            "main": True,
            "retired": False,
        },
        {
            "id": RAM_DUMP_ID,
            "name": "Second truck",
            "method": "actual",
            "main": False,
            "retired": False,
        },
    ]


def _seed_places() -> list[dict]:
    """Common stops. Miles stay blank until Ed types them the first time.

 Home Depot #4103 is the local store already named in the price book.
 Sherwin-Williams is Unit 600 on that road. The dump is on Milnor St.
 Bank, post office, and permit office stay blank until he types a street.
 They are not suggested from the schedule.
 """
    return [
        {
            "id": "hd-4103",
            "name": "Home Depot (sample store)",
            "address": "1 Example Way, Sampleville",
            "vehicle": MAIN_TRUCK_ID,
            "purpose": "Supply run",
            "miles": "",
        },
        {
            "id": "sw-near-hd-4103",
            "name": "Sherwin-Williams",
            "address": "1 Example Way Unit 600, Sampleville PA 19000",
            "vehicle": MAIN_TRUCK_ID,
            "purpose": "Supply run",
            "miles": "",
        },
        {
            "id": "dump",
            "name": "Dump",
            "address": "300 Example Rd, Sampleville PA 19000",
            "vehicle": RAM_DUMP_ID,
            "purpose": "Dump run",
            "miles": "",
        },
        {
            "id": "bank",
            "name": "Bank",
            "address": "",
            "vehicle": MAIN_TRUCK_ID,
            "purpose": "Other",
            "miles": "",
        },
        {
            "id": "post-office",
            "name": "Post office",
            "address": "",
            "vehicle": MAIN_TRUCK_ID,
            "purpose": "Other",
            "miles": "",
        },
        {
            "id": "permit-office",
            "name": "Permit office",
            "address": "",
            "vehicle": MAIN_TRUCK_ID,
            "purpose": "Other",
            "miles": "",
        },
    ]


def _empty_state() -> dict:
    return {
        "trips": [],
        "year_odometers": {},
        "vehicle_years": {},
        "vehicles": _seed_vehicles(),
        "home_base": "",
        "irs_rates": {},
        "odometer_readings": [],
        "saved_places": _seed_places(),
        "skipped_suggestions": [],
        "place_miles": {},
    }


def normalize_stops(value: object) -> list[str]:
    """Place names for one drive. A blank entry is dropped. The miles stay one total."""
    if value is None:
        return []
    if isinstance(value, str):
        chunks = value.split("|")
    elif isinstance(value, (list, tuple)):
        chunks = []
        for item in value:
            if isinstance(item, dict):
                chunks.append(str(item.get("name") or item.get("address") or ""))
            else:
                chunks.append(str(item or ""))
    else:
        return []
    out: list[str] = []
    for chunk in chunks:
        text = " ".join(str(chunk).replace("|", "/").split())
        if not text:
            continue
        if len(text) > 160:
            raise MileageLogError("That stop is too long (limit 160 characters).")
        if out and out[-1].casefold() == text.casefold():
            continue
        out.append(text)
        if len(out) > _MAX_STOPS:
            raise MileageLogError(f"A trip can list up to {_MAX_STOPS} stops.")
    return out


def stops_text(stops: object) -> str:
    """One CSV cell. Import splits this back into the stops list."""
    return " | ".join(normalize_stops(stops))


_FORMULA_STARTS = ("=", "+", "-", "@")
_CSV_TEXT_COLUMNS = (
    "date",
    "start_time",
    "end_time",
    "start_location",
    "end_location",
    "stops",
    "purpose",
    "round_trip",
    "job",
    "customer",
    "source",
    "notes",
    "id",
    "status",
    "archived",
    "vehicle",
)


def csv_text(value: object) -> str:
    """Keep a spreadsheet from treating a text cell as a formula."""
    text = "" if value is None else str(value)
    if text.startswith(_FORMULA_STARTS):
        return "'" + text
    return text


def csv_untext(value: object) -> str:
    """Undo:func:`csv_text` on import. A normal cell is unchanged."""
    text = "" if value is None else str(value)
    if len(text) >= 2 and text[0] == "'" and text[1] in _FORMULA_STARTS:
        return text[1:]
    return text


def display_route(trip: dict) -> str:
    """Same route as the log, with the word Home shown as the saved address.

 Older trips stored the word Home. Newer trips store the street.
 The log file is not changed.
 """
    shown = dict(trip or {})
    home = " ".join(str(home_base() or "").split())
    if home:
        for key in ("start_location", "end_location"):
            text = " ".join(str(shown.get(key) or "").split())
            if text.casefold() == "home":
                shown[key] = home
    return route_text(shown)


def route_text(trip: dict) -> str:
    """From, the extra stops, then the last stop."""
    start = str(trip.get("start_location") or "").strip() or "—"
    end = str(trip.get("end_location") or "").strip() or "—"
    parts = [start]
    for stop in normalize_stops(trip.get("stops")):
        if stop.casefold() in {start.casefold(), end.casefold()}:
            continue
        if parts[-1].casefold() == stop.casefold():
            continue
        parts.append(stop)
    if parts[-1].casefold() != end.casefold():
        parts.append(end)
    return " → ".join(parts)


def _clean_text(value: object, limit: int) -> str:
    text = " ".join(str(value or "").split())
    if len(text) > limit:
        raise MileageLogError(f"That is too long (limit {limit} characters).")
    return text


def _dec(value: object) -> Decimal | None:
    """Tenths of a mile. Blank is None. Negative is refused."""
    if value is None:
        return None
    if isinstance(value, Decimal):
        text = format(value, "f")
    else:
        text = str(value).strip().replace(",", "").replace("$", "")
    if text == "" or text.lower() in {"none", "null", "nan"}:
        return None
    try:
        number = Decimal(text)
    except InvalidOperation as exc:
        raise MileageLogError("Use a number for miles and odometer readings.") from exc
    if number < 0:
        raise MileageLogError("Miles and odometer readings cannot be negative.")
    return number.quantize(_TENTH, rounding=ROUND_HALF_UP)


def _rate_text(value: object) -> str:
    """Dollars per mile, as entered. Blank is empty. A whole number of dollars is refused."""
    if value is None:
        return ""
    text = str(value).strip().replace(",", "").replace("$", "")
    if text == "" or text.lower() in {"none", "null", "nan"}:
        return ""
    try:
        number = Decimal(text)
    except InvalidOperation as exc:
        raise MileageLogError("Enter the IRS rate in dollars per mile.") from exc
    if number <= 0 or number >= 5:
        raise MileageLogError("Enter the IRS rate in dollars per mile.")
    return f"{number.quantize(Decimal('0.001')):.3f}"


def _kept_rate(value: object) -> str:
    try:
        return _rate_text(value)
    except MileageLogError:
        return ""


def _year_bounds(year_n: int) -> tuple[str, str]:
    return f"{year_n:04d}-01-01", f"{year_n:04d}-12-31"


def _span_date(value: object, year_n: int) -> str:
    """A stored start or end. Blank when it is not a date in that year."""
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        parsed = date.fromisoformat(text[:10])
    except ValueError:
        return ""
    if parsed.year != year_n:
        return ""
    return parsed.isoformat()


def _span_problem_text(year_n: int, item: object) -> str:
    if isinstance(item, dict):
        start = str(item.get("start") or "").strip()
        end = str(item.get("end") or "").strip()
        rate = str(item.get("rate") or "").strip()
        bits = "–".join(part for part in (start, end) if part)
        if rate:
            bits = f"{bits}, rate {rate}" if bits else f"rate {rate}"
        if bits:
            return (
                f"A saved span for {year_n} ({bits}) was left in the file and is not used. "
                "Check the date and the rate."
            )
    return (
        f"A saved span for {year_n} was left in the file and is not used. "
        "Check the date and the rate."
    )


def _classify_rate_value(year_n: int, value: object) -> tuple[list[dict[str, str]], list, list[dict]]:
    """Usable spans, unread entries kept as stored, and warnings. Nothing is dropped."""
    start, end = _year_bounds(year_n)
    year_s = str(year_n)
    if not isinstance(value, list):
        rate = _kept_rate(value)
        if rate:
            return [{"start": start, "end": end, "rate": rate}], [], []
        if value in (None, "", {}, []):
            return [], [], []
        if not str(value).strip():
            return [], [], []
        return [], [value], [{
            "year": year_s,
            "text": (
                f"The IRS rate saved for {year_n} was left in the file and is not used. "
                "Check the rate."
            ),
        }]
    usable: list[dict[str, str]] = []
    problems: list = []
    warnings: list[dict] = []
    for item in value:
        if not isinstance(item, dict):
            problems.append(item)
            warnings.append({"year": year_s, "text": _span_problem_text(year_n, item)})
            continue
        span_start = _span_date(item.get("start"), year_n)
        span_end = _span_date(item.get("end"), year_n)
        rate = _kept_rate(item.get("rate"))
        if not span_start or not span_end or not rate or span_start > span_end:
            problems.append(item)
            warnings.append({"year": year_s, "text": _span_problem_text(year_n, item)})
            continue
        usable.append({"start": span_start, "end": span_end, "rate": rate})
    usable.sort(key=lambda row: (row["start"], row["end"], row["rate"]))
    announced: set[tuple[str, str, str, str]] = set()
    for index, row in enumerate(usable):
        for other in usable[:index]:
            same = row["start"] == other["start"] and row["end"] == other["end"]
            if not same and not _ranges_overlap(row, other):
                continue
            mark = (other["start"], other["end"], row["start"], row["end"])
            if mark in announced:
                continue
            announced.add(mark)
            if same:
                text = (
                    f"The span {row['start']}–{row['end']} is saved more than once for {year_n}. "
                    "The first rate is used."
                )
            else:
                text = (
                    f"Saved spans for {year_n} overlap: "
                    f"{other['start']}–{other['end']} and {row['start']}–{row['end']}. "
                    "The earlier start is used."
                )
            warnings.append({"year": year_s, "text": text})
    return usable, problems, warnings


def _ranges_from_value(year_n: int, value: object) -> list[dict[str, str]]:
    """Ranges saved for one year. A plain rate covers January 1 through December 31."""
    ranges, _problems, _warnings = _classify_rate_value(year_n, value)
    return ranges


def _stored_rates(year_n: int, ranges: list[dict[str, str]]) -> str | list:
    """One whole-year rate stays a string. Several spans stay a list."""
    start, end = _year_bounds(year_n)
    ordered = sorted(ranges, key=lambda row: (row["start"], row["end"]))
    if len(ordered) == 1 and ordered[0]["start"] == start and ordered[0]["end"] == end:
        return ordered[0]["rate"]
    return [
        {"start": row["start"], "end": row["end"], "rate": row["rate"]}
        for row in ordered
    ]


def _ranges_overlap(left: dict[str, str], right: dict[str, str]) -> bool:
    return left["start"] <= right["end"] and right["start"] <= left["end"]


def _is_full_year_only(year_n: int, ranges: list[dict[str, str]]) -> bool:
    start, end = _year_bounds(year_n)
    return len(ranges) == 1 and ranges[0]["start"] == start and ranges[0]["end"] == end


def _span_names(ranges: list[dict[str, str]]) -> str:
    parts = [f"{row['start']}–{row['end']} at {row['rate']}" for row in ranges]
    if len(parts) == 1:
        return parts[0]
    if len(parts) == 2:
        return f"{parts[0]} and {parts[1]}"
    return ", ".join(parts[:-1]) + f", and {parts[-1]}"


def _replace_message(ranges: list[dict[str, str]]) -> str:
    return f"That would replace {_span_names(ranges)}. Confirm to replace them."


def _day_before(iso: str) -> str:
    return (date.fromisoformat(iso) - timedelta(days=1)).isoformat()


def _day_after(iso: str) -> str:
    return (date.fromisoformat(iso) + timedelta(days=1)).isoformat()


def _split_whole_year(year_n: int, old_rate: str, new: dict[str, str]) -> list[dict[str, str]]:
    """Keep the old whole-year rate on every date the new span does not cover."""
    full_start, full_end = _year_bounds(year_n)
    rows: list[dict[str, str]] = []
    if new["start"] > full_start:
        rows.append({"start": full_start, "end": _day_before(new["start"]), "rate": old_rate})
    rows.append({"start": new["start"], "end": new["end"], "rate": new["rate"]})
    if new["end"] < full_end:
        rows.append({"start": _day_after(new["end"]), "end": full_end, "rate": old_rate})
    return rows


def _irs_rates_for_disk(state: dict) -> dict:
    """Write usable rates and leave unread entries in the file."""
    out: dict = {}
    problems = state.get("irs_rate_problems") or {}
    rates = state.get("irs_rates") or {}
    for key in set(rates) | set(problems):
        value = rates.get(key)
        probs = list(problems.get(key) or [])
        if not probs:
            if value not in (None, "", [], {}):
                out[key] = value
            continue
        if isinstance(value, list):
            rows = list(value)
        elif isinstance(value, str) and value and str(key).isdigit():
            start, end = _year_bounds(int(key))
            rows = [{"start": start, "end": end, "rate": value}]
        else:
            rows = []
        out[key] = rows + probs
    for key, value in (state.get("irs_rate_extra_keys") or {}).items():
        out[key] = value
    return out


def format_miles(value: object) -> str:
    number = _dec(value)
    if number is None:
        return ""
    return f"{number:.1f}"


def _num_out(value: object) -> str:
    return format_miles(value)


def _parse_bool(value: object) -> bool:
    text = str(value or "").strip().casefold()
    return text in {"1", "y", "yes", "true", "t", "round", "x"}


def _parse_date(value: object) -> str:
    text = str(value or "").strip()
    if not text:
        raise MileageLogError("Enter the date.")
    if "T" in text:
        text = text.split("T", 1)[0].strip()
    if " " in text:
        text = text.split(" ", 1)[0].strip()
    parsed: date | None = None
    if text.isdigit() and len(text) == 5:
        # Excel 1900-system serial (day 0 = 1899-12-30).
        serial = int(text)
        if 30000 <= serial <= 80000:
            parsed = date(1899, 12, 30) + timedelta(days=serial)
    if parsed is None:
        for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m-%d-%Y"):
            try:
                parsed = datetime.strptime(text, fmt).date()
                break
            except ValueError:
                continue
    if parsed is None:
        raise MileageLogError("Date must be YYYY-MM-DD (or M/D/YYYY).")
    if parsed.year < 1990 or parsed.year > 2100:
        raise MileageLogError("Use a 4-digit year between 1990 and 2100.")
    return parsed.isoformat()


def friendly_date(iso: str) -> str:
    try:
        parsed = date.fromisoformat(str(iso)[:10])
    except ValueError:
        return str(iso or "")
    return f"{_MONTHS[parsed.month - 1]} {parsed.day}, {parsed.year}"


def _now() -> str:
    """UTC. Local time repeats in the fall-back hour, so the double-tap window uses this."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _new_id(existing: set[str]) -> str:
    for _ in range(6):
        trip_id = uuid.uuid4().hex[:12]
        if trip_id not in existing:
            return trip_id
    raise MileageLogError("Could not assign a trip id. Try the save again.")


def resolve_miles(
    *,
    odometer_start: object = None,
    odometer_end: object = None,
    typed_miles: object = None,
    round_trip: bool = False,
    typed_is_counted: bool = False,
    count_as_day_total: bool = False,
) -> tuple[str, str, str, str, bool]:
    """Return odometer start, odometer end, one-way miles, counted miles, round_trip.

 Counted miles are the business miles. A round trip doubles miles you type.
 It does not double an odometer difference, and it does not double a
 multi-stop day whose miles are already the total for the day.
 """
    start = _dec(odometer_start)
    end = _dec(odometer_end)
    typed = _dec(typed_miles)
    doubles = bool(round_trip) and not count_as_day_total
    if start is not None and end is not None:
        if end <= start:
            raise MileageLogError("Ending odometer has to be higher than the start.")
        delta = (end - start).quantize(_TENTH, rounding=ROUND_HALF_UP)
        if typed is not None:
            doubled = (typed * 2).quantize(_TENTH, rounding=ROUND_HALF_UP)
            if typed_is_counted or count_as_day_total:
                ok = typed == delta
            else:
                ok = typed == delta or (doubles and doubled == delta)
            if not ok:
                raise MileageLogError(
                    f"Miles do not match the odometer ({delta:.1f}). Clear one of them."
                )
        return (_num_out(start), _num_out(end), f"{delta:.1f}", f"{delta:.1f}", bool(round_trip))
    if typed is None or typed <= 0:
        raise MileageLogError("Enter the miles, or both odometer readings.")
    if typed_is_counted:
        counted = typed
        one_way = (typed / 2).quantize(_TENTH, rounding=ROUND_HALF_UP) if doubles else typed
    else:
        one_way = typed
        counted = (typed * 2).quantize(_TENTH, rounding=ROUND_HALF_UP) if doubles else typed
    return (_num_out(start), _num_out(end), f"{one_way:.1f}", f"{counted:.1f}", bool(round_trip))


def _normalize_trip(row: dict) -> dict:
    status = str(row.get("status") or "").strip().casefold()
    if status in {"open", "in progress", "started"}:
        status = "open"
    elif status == "archived":
        status = "archived"
    else:
        status = "complete"
    trip = {
        "id": str(row.get("id") or "").strip(),
        "date": str(row.get("date") or "").strip(),
        "start_time": " ".join(str(row.get("start_time") or "").split()),
        "end_time": " ".join(str(row.get("end_time") or "").split()),
        "start_location": " ".join(str(row.get("start_location") or "").split()),
        "end_location": " ".join(str(row.get("end_location") or "").split()),
        "stops": normalize_stops(row.get("stops")),
        "job": " ".join(str(row.get("job") or "").split()),
        "customer": " ".join(str(row.get("customer") or "").split()),
        "purpose": " ".join(str(row.get("purpose") or "").split()),
        "source": " ".join(str(row.get("source") or "").split()),
        "notes": " ".join(str(row.get("notes") or "").split()),
        "odometer_start": _num_out(row.get("odometer_start")),
        "odometer_end": _num_out(row.get("odometer_end")),
        "one_way_miles": _num_out(row.get("one_way_miles")),
        "miles": _num_out(row.get("miles")),
        "round_trip": bool(row.get("round_trip")) if isinstance(row.get("round_trip"), bool) else _parse_bool(row.get("round_trip")),
        "status": status,
        "started_at": str(row.get("started_at") or ""),
        "ended_at": str(row.get("ended_at") or ""),
        "created_at": str(row.get("created_at") or ""),
        "updated_at": str(row.get("updated_at") or ""),
        "vehicle": " ".join(str(row.get("vehicle") or "").split()),
    }
    return trip


def _load() -> dict:
    path = MILEAGE_PATH
    if not path.exists():
        return _empty_state()
    try:
        raw_text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise MileageLogError(
            f"{path.name} could not be read and was not changed. ({exc})"
        ) from exc
    if not raw_text.strip():
        return _empty_state()
    try:
        raw = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise MileageLogError(
            f"{path.name} is corrupt and was not changed. "
            f"Restore it before saving a trip. ({exc})"
        ) from exc
    if isinstance(raw, list):
        trips_raw, years_raw, home = raw, {}, ""
        vehicles_raw, vehicle_years_raw, rates_raw, readings_raw = [], {}, {}, []
        places_raw = None
        skipped_raw = []
        place_miles_raw = {}
    elif isinstance(raw, dict):
        trips_raw = raw.get("trips") or []
        years_raw = raw.get("year_odometers") or {}
        home = " ".join(str(raw.get("home_base") or "").split())
        vehicles_raw = raw.get("vehicles") or []
        vehicle_years_raw = raw.get("vehicle_years") or {}
        rates_raw = raw.get("irs_rates") or {}
        readings_raw = raw.get("odometer_readings") or []
        places_raw = raw["saved_places"] if "saved_places" in raw else None
        skipped_raw = raw["skipped_suggestions"] if "skipped_suggestions" in raw else []
        place_miles_raw = raw["place_miles"] if "place_miles" in raw else {}
    else:
        raise MileageLogError(f"{path.name} is corrupt and was not changed.")
    if not isinstance(trips_raw, list) or not isinstance(years_raw, dict):
        raise MileageLogError(f"{path.name} is corrupt and was not changed.")
    if not isinstance(vehicles_raw, list) or not isinstance(vehicle_years_raw, dict):
        raise MileageLogError(f"{path.name} is corrupt and was not changed.")
    if not isinstance(readings_raw, list):
        raise MileageLogError(f"{path.name} is corrupt and was not changed.")
    trips = []
    for row in trips_raw:
        if isinstance(row, dict):
            trips.append(_normalize_trip(row))
    years: dict[str, dict[str, str]] = {}
    for key, value in years_raw.items():
        if not isinstance(value, dict):
            continue
        year = str(key).strip()
        if not year.isdigit():
            continue
        years[year] = {
            "start": _num_out(value.get("start")),
            "end": _num_out(value.get("end")),
        }
    vehicles = []
    for row in vehicles_raw:
        if isinstance(row, dict):
            cleaned = _normalize_vehicle(row)
            if cleaned:
                vehicles.append(cleaned)
    if not vehicles:
        vehicles = _seed_vehicles()
    vehicle_years: dict[str, dict] = {}
    known = {row["id"] for row in vehicles}
    for vid, by_year in vehicle_years_raw.items():
        if vid not in known or not isinstance(by_year, dict):
            continue
        kept_years: dict[str, dict[str, str]] = {}
        for year, value in by_year.items():
            if not str(year).isdigit() or not isinstance(value, dict):
                continue
            kept_years[str(year)] = {
                "start": _num_out(value.get("start")),
                "end": _num_out(value.get("end")),
                "method": value.get("method") if value.get("method") in {"standard", "actual"} else "",
            }
        if kept_years:
            vehicle_years[str(vid)] = kept_years
    irs_rates: dict[str, object] = {}
    irs_rate_problems: dict[str, list] = {}
    irs_rate_extra_keys: dict[str, object] = {}
    irs_rate_warnings: list[dict] = []
    if isinstance(rates_raw, dict):
        for key, value in rates_raw.items():
            key_s = str(key).strip()
            if not key_s.isdigit():
                irs_rate_extra_keys[key_s] = value
                irs_rate_warnings.append({
                    "year": "",
                    "text": f"An IRS rate labeled {key_s} was left in the file and is not used.",
                })
                continue
            year_n = int(key_s)
            if year_n < 1990 or year_n > 2100:
                irs_rate_extra_keys[str(year_n)] = value
                irs_rate_warnings.append({
                    "year": "",
                    "text": (
                        f"An IRS rate for {year_n} was left in the file and is not used. "
                        "Years run from 1990 through 2100."
                    ),
                })
                continue
            ranges, problems, warnings = _classify_rate_value(year_n, value)
            if ranges:
                irs_rates[str(year_n)] = _stored_rates(year_n, ranges)
            if problems:
                irs_rate_problems[str(year_n)] = problems
            irs_rate_warnings.extend(warnings)
    readings = _normalize_odometer_readings(readings_raw, known)
    places_warning = ""
    if places_raw is None:
        saved_places = _seed_places()
    elif not isinstance(places_raw, list):
        saved_places = _seed_places()
        places_warning = PLACES_UNREADABLE
    else:
        saved_places = _normalize_places(places_raw)
    state = {
        "trips": trips,
        "year_odometers": years,
        "vehicle_years": vehicle_years,
        "vehicles": vehicles,
        "home_base": home,
        "irs_rates": irs_rates,
        "irs_rate_problems": irs_rate_problems,
        "irs_rate_extra_keys": irs_rate_extra_keys,
        "irs_rate_warnings": irs_rate_warnings,
        "odometer_readings": readings,
        "saved_places": saved_places,
        "saved_places_warning": places_warning,
        "skipped_suggestions": _normalize_skipped(skipped_raw),
        "place_miles": _normalize_place_miles(place_miles_raw),
    }
    _copy_legacy_odometers(state)
    return state


def _fsync_file(path: Path) -> None:
    """Push the temp file to disk before the name swap."""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _kept(value: str | None, existing: dict | None, key: str) -> str:
    """None means the caller did not send this field, so keep what is on file."""
    if value is None:
        return str((existing or {}).get(key) or "")
    return value


_lock_held = threading.local()


def _persist(state: dict) -> None:
    """Replace mileage.json. The caller already holds the file lock."""
    import app_users

    app_users.gate("lab_data")          #: a sign-in whose role denies lab data (testdocs) never writes it
    path = MILEAGE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    places = state.get("saved_places")
    if places is None:
        places = _seed_places()
    payload = {
        "home_base": state.get("home_base") or "",
        "year_odometers": state.get("year_odometers") or {},
        "vehicles": state.get("vehicles") or _seed_vehicles(),
        "vehicle_years": state.get("vehicle_years") or {},
        "irs_rates": _irs_rates_for_disk(state),
        "odometer_readings": state.get("odometer_readings") or [],
        "saved_places": places,
        "skipped_suggestions": list(state.get("skipped_suggestions") or []),
        "place_miles": _normalize_place_miles(state.get("place_miles")),
        "trips": sorted(
            state.get("trips") or [],
            key=lambda row: (str(row.get("date") or ""), str(row.get("id") or "")),
        ),
    }
    text = json.dumps(payload, indent=2) + "\n"
    if path.is_file():
        path.with_name(path.name + ".bak").write_bytes(path.read_bytes())
    tmp = path.with_name(path.name + f".tmp.{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    _fsync_file(tmp)
    os.replace(tmp, path)


def _with_mileage_lock(fn):
    """Hold the mileage lock for one read-modify-write. Same thread may re-enter."""
    import fcntl

    if getattr(_lock_held, "depth", 0):
        return fn()
    path = MILEAGE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(path.name + ".lock")
    deadline = time.monotonic() + _LOCK_TIMEOUT_SEC
    with open(lock_path, "a+", encoding="utf-8") as lock_f:
        while True:
            try:
                fcntl.flock(lock_f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise MileageLogError(
                        "mileage.json is locked by another save — try again in a moment."
                    )
                time.sleep(0.05)
        _lock_held.depth = 1
        try:
            return fn()
        finally:
            _lock_held.depth = 0
            fcntl.flock(lock_f.fileno(), fcntl.LOCK_UN)


_fresh_photos = threading.local()
_retired_photos = threading.local()


def _note_fresh_photo(path: Path) -> None:
    pending = getattr(_fresh_photos, "paths", None)
    if pending is not None:
        pending.append(path)


def _note_retired_photo(name: str) -> None:
    pending = getattr(_retired_photos, "names", None)
    if pending is not None and name:
        pending.append(name)


def _photos_named_on_disk() -> set[str]:
    path = MILEAGE_PATH
    if not path.is_file():
        return set()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return set()
    if not isinstance(raw, dict):
        return set()
    names: set[str] = set()
    for row in raw.get("odometer_readings") or []:
        if isinstance(row, dict):
            clean = _safe_photo_name(row.get("photo"))
            if clean:
                names.add(clean)
    return names


def _drop_unreferenced_photos(paths: list[Path]) -> None:
    """Delete a photo this save just wrote, when the file on disk does not name it."""
    referenced = _photos_named_on_disk()
    for path in paths:
        if path.name in referenced or not path.is_file():
            continue
        try:
            path.unlink()
        except OSError:
            continue


def _archive_retired_photos(state: dict, names: list[str]) -> None:
    """Move a replaced photo aside when no reading, including a removed one, still names it."""
    referenced = {
        str(row.get("photo") or "")
        for row in state.get("odometer_readings") or []
        if row.get("photo")
    }
    folder = odometer_photo_dir()
    aside = folder / "replaced"
    for name in names:
        clean = _safe_photo_name(name)
        if not clean or clean in referenced:
            continue
        path = folder / clean
        if not path.is_file():
            continue
        aside.mkdir(parents=True, exist_ok=True)
        dest = aside / clean
        if dest.exists():
            dest = aside / f"{path.stem}-{uuid.uuid4().hex[:6]}{path.suffix}"
        os.replace(path, dest)


def _commit(change):
    """Lock, re-read, apply ``change(state)``, then write. A raise writes nothing."""

    def _do():
        state = _load()
        own_batch = getattr(_fresh_photos, "paths", None) is None
        if own_batch:
            _fresh_photos.paths = []
            _retired_photos.names = []
        try:
            result = change(state)
            _persist(state)
        except BaseException:
            if own_batch:
                _drop_unreferenced_photos(list(_fresh_photos.paths or []))
            raise
        else:
            if own_batch:
                _archive_retired_photos(state, list(_retired_photos.names or []))
            return result
        finally:
            if own_batch:
                _fresh_photos.paths = None
                _retired_photos.names = None

    return _with_mileage_lock(_do)


def _write(state: dict) -> None:
    """Lock and replace mileage.json with ``state``. Tests inject a full file this way."""

    def _do() -> None:
        _persist(state)

    _with_mileage_lock(_do)


def load_trips() -> list[dict]:
    return list(_load()["trips"])


def home_base() -> str:
    return _load()["home_base"]


def set_home_base(text: str) -> str:
    clean = _clean_text(text, 160)

    def change(state: dict) -> str:
        state["home_base"] = clean
        _ensure_pinned_home(state)
        return clean

    return _commit(change)


def _ensure_pinned_home(state: dict) -> None:
    """Keep saved place id ``home`` on the street already stored in home_base.

 Nothing here invents a street. A blank home_base leaves an existing Home
 row alone. A street updates that row, or adds it when the row is missing.
 Seed stops are not put back.
 """
    base = " ".join(str(state.get("home_base") or "").split())
    if not base:
        return
    places = list(state.get("saved_places") or [])
    for row in places:
        if str(row.get("id") or "").strip() != HOME_PLACE_ID:
            continue
        row["address"] = base
        if not " ".join(str(row.get("name") or "").split()):
            row["name"] = HOME_PLACE_NAME
        state["saved_places"] = places
        return
    if len(places) >= _MAX_PLACES:
        return
    places.insert(
        0,
        {
            "id": HOME_PLACE_ID,
            "name": HOME_PLACE_NAME,
            "address": base,
            "vehicle": MAIN_TRUCK_ID,
            "purpose": "Job-site day",
            "miles": "",
        },
    )
    state["saved_places"] = places


def open_trip() -> dict | None:
    opens = [row for row in load_trips() if row.get("status") == "open"]
    if not opens:
        return None
    opens.sort(key=lambda row: row.get("started_at") or row.get("created_at") or "")
    return opens[-1]


def get_trip(trip_id: str) -> dict | None:
    key = str(trip_id or "").strip()
    if not key:
        return None
    for row in load_trips():
        if row["id"] == key:
            return row
    return None


def _normalize_vehicle(row: dict) -> dict | None:
    vid = " ".join(str(row.get("id") or "").split())
    name = " ".join(str(row.get("name") or "").split())
    if not vid or not name:
        return None
    method = str(row.get("method") or "").strip().casefold()
    if method not in {"standard", "actual"}:
        method = "actual"
    return {
        "id": vid,
        "name": name,
        "method": method,
        "main": bool(row.get("main")),
        "retired": bool(row.get("retired")),
    }


def _copy_legacy_odometers(state: dict) -> None:
    """Old year readings belong to the main truck. This does not write the file."""
    main = ""
    for row in state.get("vehicles") or []:
        if row.get("main") and not row.get("retired"):
            main = row["id"]
            break
    if not main:
        for row in state.get("vehicles") or []:
            if row.get("main"):
                main = row["id"]
                break
    if not main:
        return
    bucket = state.setdefault("vehicle_years", {}).setdefault(main, {})
    for year, row in (state.get("year_odometers") or {}).items():
        if year in bucket:
            continue
        bucket[year] = {
            "start": row.get("start") or "",
            "end": row.get("end") or "",
            "method": "standard",
        }


def _main_id(state: dict) -> str:
    for row in state.get("vehicles") or []:
        if row.get("main") and not row.get("retired"):
            return row["id"]
    return ""


def _find_vehicle(state: dict, text: str) -> dict | None:
    want = " ".join(str(text or "").split())
    if not want:
        return None
    folded = want.casefold()
    aliases = {
        "main truck": MAIN_TRUCK_ID,
        "main": MAIN_TRUCK_ID,
        "2019 ram": MAIN_TRUCK_ID,
        "ram dump truck": RAM_DUMP_ID,
        "ram dump": RAM_DUMP_ID,
        "dump truck": RAM_DUMP_ID,
        "1999 ram": RAM_DUMP_ID,
    }
    alias = aliases.get(folded)
    for row in state.get("vehicles") or []:
        if row["id"] == want or row["name"].casefold() == folded or row["id"] == alias:
            return row
    return None


def _assign_vehicle(state: dict, requested: str, existing: dict | None) -> str:
    """Blank uses the trip's truck, or the main truck. An archived truck keeps old trips only.

 A trip already on an archived truck stays on that truck. Editing it does not
 move the miles onto the main truck.
 """
    if existing and existing.get("vehicle"):
        current = _find_vehicle(state, str(existing.get("vehicle") or ""))
        if current and current.get("retired"):
            return current["id"]
    text = " ".join(str(requested or "").split())
    if not text:
        if existing and existing.get("vehicle"):
            return str(existing["vehicle"])
        text = _main_id(state)
    match = _find_vehicle(state, text)
    if match is None:
        raise MileageLogError("That vehicle is not on the list.")
    if match["retired"] and (not existing or existing.get("vehicle") != match["id"]):
        raise MileageLogError("That vehicle is archived. Its past trips stay on the log.")
    if not text:
        raise MileageLogError("Set a main truck before logging a trip.")
    return match["id"]


def list_vehicles(*, include_retired: bool = True) -> list[dict]:
    rows = []
    for row in _load()["vehicles"]:
        if row.get("retired") and not include_retired:
            continue
        rows.append(dict(row))
    rows.sort(key=lambda row: (not row.get("main"), bool(row.get("retired")), row["name"].casefold()))
    return rows


def main_vehicle_id() -> str:
    return _main_id(_load())


def vehicle_label(row: dict) -> str:
    name = row.get("name") or row.get("id") or "Vehicle"
    if row.get("retired"):
        return f"{name} · archived"
    return name


def _method_name(value: object) -> str:
    text = str(value or "").strip().casefold()
    if text in {"standard", "standard mileage", "mileage"}:
        return "standard"
    if text in {"actual", "actual cost", "actual-cost"}:
        return "actual"
    raise MileageLogError("Pick standard mileage or actual cost.")


def _new_vehicle_id(name: str, existing: set[str]) -> str:
    chars = []
    for ch in name.casefold():
        chars.append(ch if ch.isalnum() else "-")
    base = "".join(chars).strip("-")
    while "--" in base:
        base = base.replace("--", "-")
    if not base:
        base = "vehicle"
    candidate = base
    number = 2
    while candidate in existing:
        candidate = f"{base}-{number}"
        number += 1
    return candidate


def add_vehicle(name: str, method: str = "standard") -> dict:
    clean = _clean_text(name, 80)
    if not clean:
        raise MileageLogError("Enter a name for the vehicle.")
    tax = _method_name(method)

    def change(state: dict) -> dict:
        for row in state["vehicles"]:
            if row["name"].casefold() != clean.casefold():
                continue
            if row.get("retired"):
                row["retired"] = False
                row["method"] = tax
                return dict(row)
            raise MileageLogError("That vehicle is already on the list.")
        rec = {
            "id": _new_vehicle_id(clean, {row["id"] for row in state["vehicles"]}),
            "name": clean,
            "method": tax,
            "main": False,
            "retired": False,
        }
        state["vehicles"].append(rec)
        return dict(rec)

    return _commit(change)


def edit_vehicle(vehicle_id: str, *, name: str | None = None, method: str | None = None) -> dict:
    def change(state: dict) -> dict:
        match = _find_vehicle(state, vehicle_id)
        if match is None:
            raise MileageLogError("That vehicle is not on the list.")
        if name is not None:
            clean = _clean_text(name, 80)
            if not clean:
                raise MileageLogError("Enter a name for the vehicle.")
            for row in state["vehicles"]:
                if row["id"] != match["id"] and row["name"].casefold() == clean.casefold():
                    raise MileageLogError("That vehicle is already on the list.")
            match["name"] = clean
        if method is not None:
            match["method"] = _method_name(method)
        return dict(match)

    return _commit(change)


def set_main_vehicle(vehicle_id: str) -> dict:
    def change(state: dict) -> dict:
        match = _find_vehicle(state, vehicle_id)
        if match is None:
            raise MileageLogError("That vehicle is not on the list.")
        if match["retired"]:
            raise MileageLogError("An archived truck cannot be the main truck.")
        for row in state["vehicles"]:
            row["main"] = row["id"] == match["id"]
        return dict(match)

    return _commit(change)


def retire_vehicle(vehicle_id: str) -> dict:
    """Archive a vehicle. Its trips stay on the log."""
    return remove_vehicle(vehicle_id)


def remove_vehicle(vehicle_id: str) -> dict:
    """Archive a vehicle. Past trips stay. Nothing is deleted.

 The file is re-read under the lock, so a trip saved in another tab
 during the removal is kept.
 """

    def change(state: dict) -> dict:
        match = _find_vehicle(state, vehicle_id)
        if match is None:
            raise MileageLogError("That vehicle is not on the list.")
        if match.get("main"):
            raise MileageLogError("Set another truck as the main truck before removing this one.")
        match["retired"] = True
        match["main"] = False
        return dict(match)

    return _commit(change)


def _apply_save(
    state: dict,
    *,
    trip_id: str,
    date_iso: str,
    start_location: str,
    end_location: str,
    stops: list | None,
    purpose: str,
    job: str,
    customer: str,
    odometer_start: str,
    odometer_end: str,
    one_way: str,
    miles: str,
    round_trip: bool,
    status: str,
    started_at: str,
    ended_at: str,
    start_time: str | None = None,
    end_time: str | None = None,
    source: str | None = None,
    notes: str | None = None,
    vehicle: str = "",
) -> dict:
    ids = {row["id"] for row in state["trips"] if row.get("id")}
    existing = None
    for row in state["trips"]:
        if trip_id and row.get("id") == trip_id:
            existing = row
            break
    if status == "open" and any(
        row.get("status") == "open" and row.get("id") != (existing or {}).get("id")
        for row in state["trips"]
    ):
        raise MileageLogError("A trip is already open. End it before starting another.")
    stamp = _now()
    if existing:
        rec_id = existing["id"]
    elif trip_id:
        rec_id = trip_id
    else:
        rec_id = _new_id(ids)
    rec = {
        "id": rec_id,
        "date": date_iso,
        "start_time": _kept(start_time, existing, "start_time"),
        "end_time": _kept(end_time, existing, "end_time"),
        "start_location": start_location,
        "end_location": end_location,
        "stops": normalize_stops(stops) if stops is not None else normalize_stops((existing or {}).get("stops")),
        "job": job,
        "customer": customer,
        "purpose": purpose,
        "source": _kept(source, existing, "source"),
        "notes": _kept(notes, existing, "notes"),
        "odometer_start": odometer_start,
        "odometer_end": odometer_end,
        "one_way_miles": one_way,
        "miles": miles,
        "round_trip": bool(round_trip),
        "status": status,
        "started_at": (existing or {}).get("started_at") or started_at or stamp,
        "ended_at": ended_at,
        "created_at": (existing or {}).get("created_at") or stamp,
        "updated_at": stamp,
        "vehicle": _assign_vehicle(state, vehicle, existing),
    }
    if existing:
        for i, row in enumerate(state["trips"]):
            if row.get("id") == existing["id"]:
                state["trips"][i] = rec
                break
    else:
        state["trips"].append(rec)
    return rec


def save_trip(
    *,
    trip_id: str = "",
    date_value: object = "",
    start_location: str = "",
    end_location: str = "",
    stops: list | None = None,
    purpose: str = "",
    job: str = "",
    customer: str = "",
    odometer_start: object = None,
    odometer_end: object = None,
    miles: object = None,
    round_trip: bool = False,
    typed_is_counted: bool = False,
    status: str = "complete",
    vehicle: str = "",
    reject_duplicate: bool = False,
    notes: str | None = None,
) -> dict:
    """Insert or replace one trip. ``miles`` is one-way unless typed_is_counted.

 ``reject_duplicate`` refuses a second insert when any matching finished
 drive was saved within a couple of seconds. An older match is allowed,
 so the phone can ask before writing another row. The check runs after
 the file is re-read and looks at every match, so two devices saving
 another copy cannot both add a row.
 """
    status_s = "open" if str(status or "").strip().casefold() == "open" else "complete"
    date_iso = _parse_date(date_value or date.today().isoformat())
    start = _clean_text(start_location, 160)
    end = _clean_text(end_location, 160)
    stop_list = None if stops is None else normalize_stops(stops)
    why = _clean_text(purpose, 240)
    job_s = _clean_text(job, 120)
    customer_s = _clean_text(customer, 120)
    if not start:
        raise MileageLogError("Where are you leaving from?")
    if status_s == "open":
        odo_start = _num_out(_dec(odometer_start))

        def change_open(state: dict) -> dict:
            return _apply_save(
                state,
                trip_id=str(trip_id or "").strip(),
                date_iso=date_iso,
                start_location=start,
                end_location=end,
                stops=stop_list,
                purpose=why,
                job=job_s,
                customer=customer_s,
                odometer_start=odo_start,
                odometer_end="",
                one_way="",
                miles="",
                round_trip=False,
                status="open",
                started_at=_now(),
                ended_at="",
                vehicle=vehicle,
                notes=notes,
            )

        return _commit(change_open)
    if not end:
        raise MileageLogError("Where did you stop?")
    if not why:
        raise MileageLogError("Add a purpose so the log shows why this drive was for work.")
    day_total = bool(stop_list)
    odo_start, odo_end, one_way, counted, flag = resolve_miles(
        odometer_start=odometer_start,
        odometer_end=odometer_end,
        typed_miles=miles,
        round_trip=round_trip,
        typed_is_counted=typed_is_counted,
        count_as_day_total=day_total,
    )
    want_id = str(trip_id or "").strip()

    def change(state: dict) -> dict:
        existing = None
        if want_id:
            for row in state["trips"]:
                if row.get("id") == want_id:
                    existing = row
                    break
            if existing is None:
                raise MileageLogError("That trip is not in the log.")
        if reject_duplicate and not want_id:
            vehicle_id = _assign_vehicle(state, vehicle, None)
            matches = _matching_completes(
                state,
                date_iso=date_iso,
                start=start,
                end=end,
                stops=stop_list or [],
                purpose=why,
                miles=counted,
                job=job_s,
                customer=customer_s,
                round_trip=flag,
                vehicle_id=vehicle_id,
            )
            if _double_tap_match(matches) is not None:
                raise MileageLogError(DOUBLE_TAP_MESSAGE)
        ended = (existing or {}).get("ended_at") or _now()
        return _apply_save(
            state,
            trip_id=want_id,
            date_iso=date_iso,
            start_location=start,
            end_location=end,
            stops=stop_list,
            purpose=why,
            job=job_s,
            customer=customer_s,
            odometer_start=odo_start,
            odometer_end=odo_end,
            one_way=one_way,
            miles=counted,
            round_trip=flag,
            status="complete",
            started_at=(existing or {}).get("started_at") or "",
            ended_at=ended,
            vehicle=vehicle,
            notes=notes,
        )

    return _commit(change)


def start_trip(
    *,
    date_value: object = "",
    start_location: str = "",
    purpose: str = "",
    job: str = "",
    customer: str = "",
    odometer_start: object = None,
    vehicle: str = "",
) -> dict:
    if open_trip():
        raise MileageLogError("A trip is already open. End it before starting another.")
    return save_trip(
        date_value=date_value or date.today().isoformat(),
        start_location=start_location,
        purpose=purpose,
        job=job,
        customer=customer,
        odometer_start=odometer_start,
        status="open",
        vehicle=vehicle,
    )


def end_trip(
    trip_id: str = "",
    *,
    end_location: str,
    purpose: str = "",
    job: str = "",
    customer: str = "",
    odometer_end: object = None,
    miles: object = None,
    round_trip: bool = False,
    vehicle: str = "",
) -> dict:
    state = _load()
    target = None
    want = str(trip_id or "").strip()
    for row in state["trips"]:
        if want and row.get("id") == want:
            target = row
            break
        if not want and row.get("status") == "open":
            target = row
            break
    if target is None:
        raise MileageLogError("No trip is open.")
    if target.get("status") != "open":
        raise MileageLogError("That trip is already ended.")
    why = _clean_text(purpose, 240) or target.get("purpose") or ""
    job_s = _clean_text(job, 120) or target.get("job") or ""
    customer_s = _clean_text(customer, 120) or target.get("customer") or ""
    return save_trip(
        trip_id=target["id"],
        date_value=target["date"],
        start_location=target["start_location"],
        end_location=end_location,
        purpose=why,
        job=job_s,
        customer=customer_s,
        odometer_start=target.get("odometer_start") or None,
        odometer_end=odometer_end,
        miles=miles,
        round_trip=round_trip,
        status="complete",
        vehicle=vehicle or str(target.get("vehicle") or ""),
    )


def delete_trip(trip_id: str) -> None:
    key = str(trip_id or "").strip()
    if not key:
        raise MileageLogError("Pick a trip to delete.")

    def change(state: dict) -> None:
        kept = [row for row in state["trips"] if row.get("id") != key]
        if len(kept) == len(state["trips"]):
            raise MileageLogError("That trip is not in the log.")
        state["trips"] = kept

    _commit(change)


def archive_trip(trip_id: str) -> dict:
    """Keep the trip on the file and stop counting it.

 Same idea as removing a truck: the row stays. The file is re-read
 under the lock, so a trip saved in another tab is kept.
 """
    key = str(trip_id or "").strip()
    if not key:
        raise MileageLogError("Pick a trip to remove.")

    def change(state: dict) -> dict:
        for row in state["trips"]:
            if row.get("id") != key:
                continue
            if row.get("status") == "open":
                raise MileageLogError("End or cancel the trip in progress before removing it.")
            if row.get("status") != "archived":
                row["status"] = "archived"
                row["updated_at"] = _now()
            return dict(row)
        raise MileageLogError("That trip is not in the log.")

    return _commit(change)


def purpose_text(choice: str, other: str = "") -> str:
    """A phone purpose chip, or the words typed when the chip is Other."""
    picked = " ".join(str(choice or "").split())
    known = {name.casefold(): name for name in TRIP_PURPOSES}
    canonical = known.get(picked.casefold())
    if canonical is None:
        raise MileageLogError("Pick a purpose.")
    if canonical == "Other":
        typed = _clean_text(other, 240)
        if not typed:
            raise MileageLogError("Add a purpose so the log shows why this drive was for work.")
        return typed
    return canonical


def vehicle_for_purpose(purpose: str) -> str:
    """Dump runs use the Second truck when it is still active. Sales and every other purpose use the main truck."""
    text = " ".join(str(purpose or "").split()).casefold()
    state = _load()
    if text == "dump run":
        match = _find_vehicle(state, RAM_DUMP_ID)
        if match and not match.get("retired"):
            return RAM_DUMP_ID
    main = _main_id(state)
    if not main:
        raise MileageLogError("Set a main truck before logging a trip.")
    return main


def vehicle_after_purpose(purpose: str, current_id: str, *, touched: bool) -> str:
    """A truck the user picked stays put. Dump run picks the Second truck only when they have not."""
    current = " ".join(str(current_id or "").split())
    if touched and current:
        return current
    return vehicle_for_purpose(purpose)


def eastern_day(now: datetime | None = None) -> date:
    """Calendar day in America/New_York. A naive datetime is that clock, not UTC."""
    moment = now if now is not None else datetime.now(_EASTERN)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=_EASTERN)
    else:
        moment = moment.astimezone(_EASTERN)
    return moment.date()


def last_to_same_day(day: date, trips: list | None = None) -> str:
    """Where the newest finished leg on this calendar day ended. Blank when none.

 The day is the date stored on the trip. The phone sets that from
 America/New_York. Open and archived trips do not count. A blank stop
 does not become the next From.
 """
    if not isinstance(day, date):
        raise MileageLogError("That date is not a day.")
    want = day.isoformat()
    rows = list(load_trips() if trips is None else trips)
    chosen: list[dict] = []
    for trip in rows:
        if str(trip.get("status") or "") != "complete":
            continue
        if str(trip.get("date") or "")[:10] != want:
            continue
        if not finance_visible(trip.get("date")):
            continue
        end = " ".join(str(trip.get("end_location") or "").split())
        if not end:
            continue
        chosen.append(trip)
    if not chosen:
        return ""
    chosen.sort(
        key=lambda trip: (
            str(trip.get("created_at") or ""),
            str(trip.get("ended_at") or ""),
            str(trip.get("id") or ""),
        )
    )
    return " ".join(str(chosen[-1].get("end_location") or "").split())


def default_leg_vehicle(purpose: str = "") -> str:
    """The truck a business leg starts on.

 The Main truck is the main truck. A dump run uses the Second truck when that
 truck is still active. That is the same rule as vehicle_for_purpose.
 """
    return vehicle_for_purpose(purpose or "Job-site day")


def leg_endpoint(*, place_id: str = "", typed: str = "") -> str:
    """A saved place, or the words that were typed when no saved place is picked.

 A known place uses its street, or its name when the street is still blank.
 An unknown id falls back to the typed words. Typed and saved streets are
 cleaned the same way as Directions (Job site line, no email junk).
 """
    key = " ".join(str(place_id or "").split())
    if key:
        place = get_saved_place(key)
        if place is not None:
            address = site_address_text(place.get("address") or "")
            name = " ".join(str(place.get("name") or "").split())
            text = address or name
            if text:
                return _clean_text(text, 160)
    typed_clean = site_address_text(typed) or " ".join(str(typed or "").split())
    return _clean_text(typed_clean, 160)


def leg_lookup_address(*, place_id: str = "", typed: str = "") -> str:
    """What the map lookup gets for one box: a saved place's street, never its name.

 A saved place with no street gives blank, so its name is never sent to the map.
 An unknown id, or no saved place picked, uses the typed words, as leg_endpoint does.
 """
    key = " ".join(str(place_id or "").split())
    if key:
        place = get_saved_place(key)
        if place is not None:
            return _clean_text(site_address_text(place.get("address") or ""), 160)
    return leg_endpoint(typed=typed)


def last_trip_purpose(trips: list | None = None) -> str:
    """The purpose of the newest finished trip, when it is one of the phone's purposes. Else blank.

 Newest is the latest trip date, then the latest save. A trip saved as Other keeps the words typed,
 which is not a choice on the phone, so it gives blank.
 """
    rows = [trip for trip in (load_trips() if trips is None else trips)
            if str(trip.get("status") or "") == "complete"]
    if not rows:
        return ""
    rows.sort(key=lambda trip: (str(trip.get("date") or "")[:10], str(trip.get("created_at") or ""),
                                str(trip.get("ended_at") or ""), str(trip.get("id") or "")))
    known = {name.casefold(): name for name in TRIP_PURPOSES if name != "Other"}
    return known.get(" ".join(str(rows[-1].get("purpose") or "").split()).casefold(), "")


def save_leg(
    *,
    from_place_id: str = "",
    from_text: str = "",
    to_place_id: str = "",
    to_text: str = "",
    miles: object = None,
    purpose: str = "",
    purpose_other: str = "",
    vehicle: str = "",
    date_value: object = "",
    now: datetime | None = None,
    round_trip: bool = False,
    one_way_miles: str = "",
) -> dict:
    """Save one From to one To. Miles are typed, unless a saved one-way was doubled.

 One save is one leg. Stops are not stored. The phone does not read a
 GPS position and does not ask a map for the miles. Purpose is required.
 The truck is required. The form offers the Main truck first. A blank truck
 is refused here.

 Round trip is only for a suggested one-way figure the phone already
 doubled into ``miles``. ``one_way_miles`` is that stored one-way figure.
 The counted miles stay the doubled field. They are not doubled again.
 """
    try:
        import phone_job_view as _phone_board

        _phone_board.note_board_write()
    except Exception:
        pass
    start = leg_endpoint(place_id=from_place_id, typed=from_text)
    end = leg_endpoint(place_id=to_place_id, typed=to_text)
    why = purpose_text(purpose, purpose_other)
    truck = " ".join(str(vehicle or "").split())
    if not truck:
        raise MileageLogError("Pick a truck.")
    when = str(date_value or "").strip() or eastern_day(now).isoformat()
    flag = bool(round_trip)
    one = " ".join(str(one_way_miles or "").split())
    trip_miles = miles
    counted_already = False
    if flag and one:
        posted = format_miles(miles)
        counted = resolve_miles(typed_miles=one, round_trip=True)[3]
        if posted and posted != counted:
            counted_already = True
        else:
            trip_miles = one
    elif flag:
        counted_already = True
    return save_trip(
        date_value=when,
        start_location=start,
        end_location=end,
        stops=[],
        purpose=why,
        miles=trip_miles,
        round_trip=flag,
        typed_is_counted=counted_already,
        vehicle=truck,
        reject_duplicate=True,
        notes="round trip" if flag else None,
    )


def suggest_saved_miles(*, place_id: str = "", typed: str = "") -> str:
    """One-way miles already saved for this stop, from any origin. No map.

 Phone Suggest does not call this. It uses known_leg_miles so a trip
 that only ended at To is not reused for a different From.
 """
    end = leg_endpoint(place_id=place_id, typed=typed)
    if not end:
        return ""
    return known_one_way(end) or ""


def pinned_home_address() -> str:
    """Street already saved for Home. The place row wins, then home_base.

 Blank when neither is saved. This does not write and does not invent a street.
 """
    place = get_saved_place(HOME_PLACE_ID)
    if place is not None:
        address = " ".join(str(place.get("address") or "").split())
        if address:
            return address
    return " ".join(str(home_base() or "").split())


def default_from_address(*, now: datetime | None = None) -> str:
    """Where a new leg starts. Last To today, else Home, else blank."""
    last = last_to_same_day(eastern_day(now))
    if last:
        return last
    return pinned_home_address()


def _places_for_leg_form() -> list[dict]:
    """Saved places for the phone, with Home first when a street is already saved."""
    rows: list[dict] = []
    home_row: dict | None = None
    for row in list_saved_places():
        item = {
            "id": row["id"],
            "name": row.get("name") or "",
            "address": row.get("address") or "",
        }
        if row["id"] == HOME_PLACE_ID:
            home_row = item
        else:
            rows.append(item)
    street = pinned_home_address()
    if home_row is None and street:
        home_row = {"id": HOME_PLACE_ID, "name": HOME_PLACE_NAME, "address": street}
    elif home_row is not None and not str(home_row.get("address") or "").strip() and street:
        home_row["address"] = street
    if home_row is not None and (home_row.get("address") or home_row.get("name")):
        rows.insert(0, home_row)
    return rows


def leg_form(*, now: datetime | None = None) -> dict:
    """What the phone log shows before a save. Nothing is written.

 From is the last To on this America/New_York day, else the saved Home
 street, else blank. The default truck is the Main truck, except a dump run,
 which uses the Second truck when that truck is still active.
 """
    day = eastern_day(now)
    vehicles = []
    for row in list_vehicles(include_retired=False):
        vehicles.append(
            {
                "id": row["id"],
                "name": row.get("name") or "",
                "label": vehicle_label(row),
            }
        )
    by_purpose = {name: default_leg_vehicle(name) for name in TRIP_PURPOSES}
    import training_privacy as _tp

    places = _places_for_leg_form()
    if _tp.on():
        # QS-80: on the training board From is never prefilled with a real street, and saved stops keep their names
        # with the addresses hidden.
        places = [dict(row, address=_tp.prefill(row.get("address"))) for row in places]
    return {
        "today": day.isoformat(),
        "from_text": _tp.prefill(default_from_address(now=now)),
        "home_base": _tp.prefill(pinned_home_address()),
        "places": places,
        "vehicles": vehicles,
        "purposes": list(TRIP_PURPOSES),
        "last_purpose": last_trip_purpose(),
        "default_vehicle_id": default_leg_vehicle(""),
        "vehicle_for_purpose": by_purpose,
    }


def retired_vehicle(vehicle_id: str) -> dict | None:
    """The truck row when this trip's truck is archived. None when the truck can change."""
    match = _find_vehicle(_load(), str(vehicle_id or ""))
    if match and match.get("retired"):
        return dict(match)
    return None


def _as_utc(value: datetime) -> datetime:
    """Naive stamps are read as UTC so a fall-back hour cannot look brand new."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _created_age_seconds(row: dict, *, now: datetime | None = None) -> float | None:
    stamp = str(row.get("created_at") or "").strip()
    if not stamp:
        return None
    try:
        then = _as_utc(datetime.fromisoformat(stamp))
    except ValueError:
        return None
    clock = _as_utc(now or datetime.now(timezone.utc))
    return (clock - then).total_seconds()


def _is_double_tap(row: dict, *, now: datetime | None = None) -> bool:
    """True when this row was saved within a couple of seconds.

 A negative age means the clock moved backward. That is not a double tap.
 """
    age = _created_age_seconds(row, now=now)
    if age is None:
        return False
    return 0 <= age <= DOUBLE_TAP_SECONDS


def _double_tap_match(rows: list[dict], *, now: datetime | None = None) -> dict | None:
    """The fresh row, if any match was saved within a couple of seconds."""
    for row in rows:
        if _is_double_tap(row, now=now):
            return row
    return None


def same_drive(
    *,
    date_value: object = "",
    start_location: str = "",
    end_location: str = "",
    stops: list | None = None,
    purpose: str = "",
    job: str = "",
    customer: str = "",
    odometer_start: object = None,
    odometer_end: object = None,
    miles: object = None,
    round_trip: bool = False,
    typed_is_counted: bool = False,
    vehicle: str = "",
) -> str:
    """How this finished drive matches the log.

 ``double_tap`` is the same drive saved within a couple of seconds.
 ``earlier`` is the same drive already on the log, so the phone can ask.
 Blank means it is not already logged.
 """
    date_iso = _parse_date(date_value or date.today().isoformat())
    start = _clean_text(start_location, 160)
    end = _clean_text(end_location, 160)
    stop_list = normalize_stops(stops)
    why = _clean_text(purpose, 240)
    job_s = _clean_text(job, 120)
    customer_s = _clean_text(customer, 120)
    _odo_s, _odo_e, _one, counted, flag = resolve_miles(
        odometer_start=odometer_start,
        odometer_end=odometer_end,
        typed_miles=miles,
        round_trip=round_trip,
        typed_is_counted=typed_is_counted,
        count_as_day_total=bool(stop_list),
    )
    state = _load()
    vehicle_id = _assign_vehicle(state, vehicle, None)
    matches = _matching_completes(
        state,
        date_iso=date_iso,
        start=start,
        end=end,
        stops=stop_list,
        purpose=why,
        miles=counted,
        job=job_s,
        customer=customer_s,
        round_trip=flag,
        vehicle_id=vehicle_id,
    )
    if not matches:
        return ""
    if _double_tap_match(matches) is not None:
        return "double_tap"
    return "earlier"


def miles_need_confirm(counted: object) -> bool:
    """True when the business miles are over 300. 300 on the nose does not ask."""
    number = _dec(counted)
    if number is None:
        return False
    return number > MILES_CONFIRM


def entry_needs_confirm(
    *,
    miles: object = None,
    odometer_start: object = None,
    odometer_end: object = None,
    round_trip: bool = False,
) -> bool:
    _start, _end, _one, counted, _flag = resolve_miles(
        odometer_start=odometer_start,
        odometer_end=odometer_end,
        typed_miles=miles,
        round_trip=round_trip,
    )
    return miles_need_confirm(counted)


def _trip_order(row: dict) -> tuple:
    """Newest trip date wins. Editing an older trip does not make it the last one."""
    return (str(row.get("date") or ""), str(row.get("created_at") or ""), str(row.get("id") or ""))


def last_complete_trip() -> dict | None:
    rows = [row for row in load_trips() if row.get("status") == "complete"]
    if not rows:
        return None
    rows.sort(key=_trip_order)
    return rows[-1]


def recent_complete_trips(limit: int = 8) -> list[dict]:
    rows = [
        row for row in load_trips()
        if row.get("status") == "complete" and finance_visible(row.get("date"))
    ]
    rows.sort(key=_trip_order, reverse=True)
    return rows[: max(0, int(limit))]


def repeat_prefill(*, on_date: object = "") -> dict:
    """Fields for the form. Does not write. The date is today. The user taps Save."""
    last = last_complete_trip()
    if last is None:
        raise MileageLogError("No finished trip to repeat.")
    one_way = _dec(last.get("one_way_miles"))
    counted = _dec(last.get("miles"))
    doubled = bool(last.get("round_trip")) and one_way is not None and counted == (one_way * 2).quantize(_TENTH)
    if doubled:
        miles = str(last.get("one_way_miles") or "")
        round_trip = True
    else:
        miles = str(last.get("miles") or "")
        round_trip = False
    vehicle_id = str(last.get("vehicle") or "")
    match = _find_vehicle(_load(), vehicle_id) if vehicle_id else None
    if match is None or match.get("retired"):
        vehicle_id = vehicle_for_purpose(last.get("purpose") or "")
    when = _parse_date(on_date) if str(on_date or "").strip() else date.today().isoformat()
    return {
        "date": when,
        "start_location": last.get("start_location") or "",
        "end_location": last.get("end_location") or "",
        "stops": list(last.get("stops") or []),
        "purpose": last.get("purpose") or "",
        "job": last.get("job") or "",
        "customer": last.get("customer") or "",
        "miles": miles,
        "round_trip": round_trip,
        "vehicle": vehicle_id,
        "odometer_start": "",
        "odometer_end": "",
    }


def set_irs_rate(
    year: int,
    rate: object,
    start: object = "",
    end: object = "",
    replace_spans: bool = False,
) -> str:
    """Store an IRS standard mileage rate for one year, or for a span of dates.

 Blank start and end store one rate for the whole year. If dated spans
 are already saved, that replace is refused unless ``replace_spans`` is
 set. Both dates add that span, or replace the same span. A dated save
 on a whole-year rate keeps the old rate on the dates outside the new
 span. Overlapping spans are refused. The log does not invent a rate.
 """
    try:
        year_n = int(year)
    except (TypeError, ValueError) as exc:
        raise MileageLogError("Enter a 4-digit year.") from exc
    if year_n < 1990 or year_n > 2100:
        raise MileageLogError("Enter a 4-digit year.")
    kept = _rate_text(rate)
    if not kept:
        raise MileageLogError("Enter the IRS rate in dollars per mile.")
    start_text = str(start or "").strip()
    end_text = str(end or "").strip()
    if bool(start_text) != bool(end_text):
        raise MileageLogError(
            "Enter both the start date and the end date, or leave both blank for the whole year."
        )
    start_iso = ""
    end_iso = ""
    if start_text:
        start_iso = _parse_date(start_text)
        end_iso = _parse_date(end_text)
        if not start_iso.startswith(f"{year_n:04d}-") or not end_iso.startswith(f"{year_n:04d}-"):
            raise MileageLogError(f"Those dates have to fall in {year_n}.")
        if end_iso < start_iso:
            raise MileageLogError("The end date has to be on or after the start date.")

    def change(state: dict) -> str:
        rates = state.setdefault("irs_rates", {})
        key = str(year_n)
        existing = _ranges_from_value(year_n, rates.get(key))
        if not start_iso:
            if existing and not _is_full_year_only(year_n, existing) and not replace_spans:
                raise MileageLogError(_replace_message(existing))
            rates[key] = kept
            return kept
        new = {"start": start_iso, "end": end_iso, "rate": kept}
        full_start, full_end = _year_bounds(year_n)
        splitting = (
            _is_full_year_only(year_n, existing)
            and (start_iso != full_start or end_iso != full_end)
        )
        if splitting:
            rates[key] = _stored_rates(year_n, _split_whole_year(year_n, existing[0]["rate"], new))
            return kept
        kept_rows: list[dict[str, str]] = []
        for row in existing:
            if row["start"] == start_iso and row["end"] == end_iso:
                continue
            if _ranges_overlap(row, new):
                raise MileageLogError("Those dates overlap a rate already saved.")
            kept_rows.append(row)
        kept_rows.append(new)
        rates[key] = _stored_rates(year_n, kept_rows)
        return kept

    return _commit(change)


def _rates_for(year_n: int) -> list[dict[str, str]]:
    value = (_load().get("irs_rates") or {}).get(str(year_n))
    return _ranges_from_value(year_n, value)


def irs_rate(year: int) -> str:
    """The whole-year rate, or blank when none was entered or the year is split."""
    try:
        year_n = int(year)
    except (TypeError, ValueError):
        return ""
    if year_n < 1990 or year_n > 2100:
        return ""
    ranges = _rates_for(year_n)
    full_start, full_end = _year_bounds(year_n)
    if len(ranges) == 1 and ranges[0]["start"] == full_start and ranges[0]["end"] == full_end:
        return ranges[0]["rate"]
    return ""


def irs_rates_for_year(year: int) -> list[dict[str, str]]:
    """Each saved span for that year: start, end, and rate. Empty when none."""
    try:
        year_n = int(year)
    except (TypeError, ValueError):
        return []
    if year_n < 1990 or year_n > 2100:
        return []
    return [dict(row) for row in _rates_for(year_n)]


def rate_on(when: object) -> str:
    """The rate in effect on that date, or blank when that date has none.

 When saved spans overlap, the earlier start is used.
 """
    try:
        iso = _parse_date(when)
    except MileageLogError:
        return ""
    year_n = int(iso[:4])
    for row in _rates_for(year_n):
        if row["start"] <= iso <= row["end"]:
            return row["rate"]
    return ""


def filled_rate(when: object) -> str:
    """Saved rate for that date, or the official IRS table when none is saved.

 A saved span wins. A date in neither place stays blank. This does not
 write a rate and does not change ``rate_on``.
 """
    saved = rate_on(when)
    if saved:
        return saved
    import irs_mileage_rates

    return irs_mileage_rates.business_rate_on(when)


def irs_rate_warnings(year: int | None = None) -> list[str]:
    """Unread or overlapping saved rates. They stay in the file."""
    rows = _load().get("irs_rate_warnings") or []
    if year is None:
        return [str(row.get("text") or "") for row in rows if row.get("text")]
    try:
        year_s = str(int(year))
    except (TypeError, ValueError):
        return []
    return [
        str(row.get("text") or "")
        for row in rows
        if row.get("text") and row.get("year") in {"", year_s}
    ]


def span_replace_message(year: int) -> str:
    """The confirm line for a blank-date save, or blank when none is needed."""
    try:
        year_n = int(year)
    except (TypeError, ValueError):
        return ""
    if year_n < 1990 or year_n > 2100:
        return ""
    ranges = _rates_for(year_n)
    if not ranges or _is_full_year_only(year_n, ranges):
        return ""
    return _replace_message(ranges)


def delete_irs_rate_span(year: int, start: object, end: object) -> None:
    """Remove one saved span. Other spans stay. The log is locked and re-read."""
    try:
        year_n = int(year)
    except (TypeError, ValueError) as exc:
        raise MileageLogError("Enter a 4-digit year.") from exc
    if year_n < 1990 or year_n > 2100:
        raise MileageLogError("Enter a 4-digit year.")
    start_iso = _parse_date(start)
    end_iso = _parse_date(end)
    if not start_iso.startswith(f"{year_n:04d}-") or not end_iso.startswith(f"{year_n:04d}-"):
        raise MileageLogError(f"Those dates have to fall in {year_n}.")
    if end_iso < start_iso:
        raise MileageLogError("The end date has to be on or after the start date.")

    def change(state: dict) -> None:
        rates = state.setdefault("irs_rates", {})
        key = str(year_n)
        existing = _ranges_from_value(year_n, rates.get(key))
        kept_rows = [
            row for row in existing
            if not (row["start"] == start_iso and row["end"] == end_iso)
        ]
        if len(kept_rows) == len(existing):
            raise MileageLogError("That span is not saved.")
        if kept_rows:
            rates[key] = _stored_rates(year_n, kept_rows)
        else:
            rates.pop(key, None)

    _commit(change)


def set_year_odometer(year: int, start: object, end: object, vehicle: str = "") -> dict[str, str]:
    """January 1 and December 31 readings for one vehicle year. Blank vehicle is the main truck."""
    try:
        year_n = int(year)
    except (TypeError, ValueError) as exc:
        raise MileageLogError("Enter a 4-digit year.") from exc
    if year_n < 1990 or year_n > 2100:
        raise MileageLogError("Enter a 4-digit year.")
    start_n = _dec(start)
    end_n = _dec(end)
    if start_n is None or end_n is None:
        raise MileageLogError("Enter both the January 1 and December 31 readings.")
    if end_n <= start_n:
        raise MileageLogError("December 31 reading has to be higher than January 1.")

    def change(state: dict) -> dict[str, str]:
        match = _find_vehicle(state, vehicle) if str(vehicle or "").strip() else None
        if match is None:
            main = _main_id(state)
            match = _find_vehicle(state, main)
        if match is None:
            raise MileageLogError("That vehicle is not on the list.")
        reading = {"start": f"{start_n:.1f}", "end": f"{end_n:.1f}", "method": match["method"]}
        state.setdefault("vehicle_years", {}).setdefault(match["id"], {})[str(year_n)] = reading
        if match["id"] == _main_id(state):
            state["year_odometers"][str(year_n)] = {"start": reading["start"], "end": reading["end"]}
        return {"start": reading["start"], "end": reading["end"]}

    return _commit(change)


def clear_year_odometer(year: int, vehicle: str = "") -> None:
    def change(state: dict) -> None:
        year_key = str(int(year))
        match = _find_vehicle(state, vehicle) if str(vehicle or "").strip() else None
        if match is None:
            match = _find_vehicle(state, _main_id(state))
        if match is not None:
            (state.get("vehicle_years") or {}).get(match["id"], {}).pop(year_key, None)
            if match["id"] == _main_id(state):
                state["year_odometers"].pop(year_key, None)
        else:
            state["year_odometers"].pop(year_key, None)

    _commit(change)


def year_odometer(year: int, vehicle: str = "") -> dict[str, str] | None:
    state = _load()
    match = _find_vehicle(state, vehicle) if str(vehicle or "").strip() else None
    if match is None:
        match = _find_vehicle(state, _main_id(state))
    row = {}
    if match is not None:
        row = ((state.get("vehicle_years") or {}).get(match["id"]) or {}).get(str(int(year))) or {}
    if (not row.get("start") and not row.get("end")) and (match is None or match["id"] == _main_id(state)):
        row = state["year_odometers"].get(str(int(year))) or {}
    if not row or (not row.get("start") and not row.get("end")):
        return None
    return {"start": row.get("start") or "", "end": row.get("end") or ""}


_MAX_PHOTO_BYTES = 8_000_000
_PHOTO_NOTE = 240


def odometer_photo_dir() -> Path:
    """Photos sit beside mileage.json. They are not stored inside the JSON."""
    return MILEAGE_PATH.parent / "mileage-odometer"


def _safe_photo_name(value: object) -> str:
    text = str(value or "").strip()
    if not text or text != Path(text).name or text.startswith(".") or len(text) > 80:
        return ""
    if not all(ch.isalnum() or ch in ".-_" for ch in text):
        return ""
    return text


def _safe_reading_id(value: object) -> str:
    text = " ".join(str(value or "").split())
    if not text or len(text) > 80:
        return ""
    if not all(ch.isalnum() or ch in "-_" for ch in text):
        return ""
    return text


def _archived_flag(value: object) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().casefold() in {"1", "true", "yes", "archived"}


def _stable_reading_id(row: dict, vid: str, when: str, used: set[str], archived: bool) -> str:
    raw = _safe_reading_id(row.get("id"))
    if raw and raw not in used:
        return raw
    base = f"legacy-{vid}-{when}"
    if archived:
        base = f"{base}-archived"
    candidate = base
    number = 2
    while candidate in used:
        candidate = f"{base}-{number}"
        number += 1
    return candidate


def _photo_suffix(name: str, data: bytes) -> str:
    suffix = Path(str(name or "")).suffix.lower()
    if suffix == ".jpeg":
        suffix = ".jpg"
    if suffix not in {".jpg", ".png", ".webp", ".heic", ".heif"}:
        raise MileageLogError("Use a JPEG, PNG, WebP, or HEIC photo.")
    if not data:
        raise MileageLogError("That photo is empty.")
    if len(data) > _MAX_PHOTO_BYTES:
        raise MileageLogError("That photo is larger than 8 MB.")
    if suffix == ".jpg" and not data.startswith(b"\xff\xd8\xff"):
        raise MileageLogError("That photo is not a JPEG.")
    if suffix == ".png" and not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise MileageLogError("That photo is not a PNG.")
    if suffix == ".webp" and not (len(data) >= 12 and data.startswith(b"RIFF") and data[8:12] == b"WEBP"):
        raise MileageLogError("That photo is not a WebP.")
    if suffix in {".heic", ".heif"} and not _is_heif_photo(data):
        raise MileageLogError("That photo is not a HEIC.")
    return suffix


_HEIF_BRANDS = {
    b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"hevm", b"hevs",
    b"mif1", b"msf1", b"MiHE", b"MiHB",
}


def _is_heif_photo(data: bytes) -> bool:
    """True for a HEIC/HEIF still. An MP4 or MOV also starts with ftyp, and is refused."""
    if len(data) < 12 or data[4:8] != b"ftyp":
        return False
    size = int.from_bytes(data[:4], "big")
    if size == 0:
        end = min(len(data), 64)
    elif size < 16:
        return False
    else:
        end = min(size, len(data), 128)
    brands = {data[pos:pos + 4] for pos in range(8, end - 3, 4)}
    return bool(brands & _HEIF_BRANDS)


def _store_photo(reading_id: str, name: str, data: bytes) -> str:
    """Write a new file. An older photo for this reading stays on disk."""
    suffix = _photo_suffix(name, data)
    safe_id = "".join(ch for ch in reading_id if ch.isalnum() or ch in "-_")[:40] or "reading"
    folder = odometer_photo_dir()
    folder.mkdir(parents=True, exist_ok=True)
    stored = f"{safe_id}-{uuid.uuid4().hex[:8]}{suffix}"
    path = folder / stored
    tmp = folder / f".{stored}.{os.getpid()}.tmp"
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()
    _note_fresh_photo(path)
    return stored


def _photo_file(name: str) -> Path:
    clean = _safe_photo_name(name)
    if not clean:
        raise MileageLogError("That photo is not on file.")
    folder = odometer_photo_dir().resolve()
    path = (folder / clean).resolve()
    if path.parent != folder:
        raise MileageLogError("That photo is not on file.")
    return path


def odometer_photo_bytes(name: str) -> bytes:
    path = _photo_file(name)
    if not path.is_file():
        raise MileageLogError("That photo is not on file.")
    return path.read_bytes()


def _promote_backup_root() -> Path:
    return MILEAGE_PATH.parent / "mileage-promote-backups"


def backup_mileage_store(dest: Path | None = None) -> Path:
    """Copy mileage.json and the photo folder. Nothing is deleted.

 Holds the mileage lock so a save cannot change the file mid-copy.
 Run this on the live log before promoting this mileage code. The copy
 includes RESTORE.txt. After a code rollback, follow that file. The old
 code would treat a removed reading as active and drop the note, photo, and id.
 """

    def _do() -> Path:
        return _backup_mileage_store(dest)

    return _with_mileage_lock(_do)


def _backup_mileage_store(dest: Path | None = None) -> Path:
    path = MILEAGE_PATH
    if not path.is_file():
        raise MileageLogError("There is no mileage log to back up.")
    if dest is None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
        dest = _promote_backup_root() / stamp
    else:
        dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=False)
    shutil.copy2(path, dest / "mileage.json")
    photos = odometer_photo_dir()
    if photos.is_dir():
        shutil.copytree(photos, dest / "mileage-odometer", dirs_exist_ok=True)
    photo_dir = dest / "mileage-odometer"
    (dest / "RESTORE.txt").write_text(
        "\n".join([
            "Pre-promote copy of the mileage log.",
            "mileage.json.bak is only the previous save. This folder is a last resort.",
            "",
            "Stop the app before any rollback.",
            "Check that the process has stopped, then restore.",
            "",
            "While this mileage code is still installed, convert the current log.",
            "That keeps every trip. Readings the old code cannot read are set aside.",
            "  ./venv/bin/python -c \"import mileage_log; print(mileage_log.convert_mileage_for_old_code())\"",
            "Then roll the code back and start the app with ./run.sh.",
            "",
            "Do not delete photos.",
            "",
            "Last resort only: copy this folder back over the live log.",
            "That drops every trip and reading saved after the promote.",
            "Those trips must be re-entered by hand.",
            "  aside=$(date +%Y%m%d-%H%M%S)",
            "  mkdir -p \"mileage-promote-backups/before-rollback-$aside\"",
            "  cp -a mileage.json \"mileage-promote-backups/before-rollback-$aside/mileage.json\"",
            f"  cp -a {dest / 'mileage.json'} mileage.json",
            f"  if [ -d {photo_dir} ]; then",
            "    mkdir -p mileage-odometer",
            f"    cp -an {photo_dir}/. mileage-odometer/",
            "  fi",
            "",
        ]),
        encoding="utf-8",
    )
    return dest


def _old_code_readings(raw: dict) -> list[dict]:
    """Active readings in the shape the older mileage code stores.

 Removed readings stay out. Notes, photos, and ids stay out. The old code
 would treat a removed row as active and would drop those fields on the next save.
 """
    known = set()
    for row in raw.get("vehicles") or []:
        if isinstance(row, dict) and row.get("id"):
            known.add(str(row["id"]))
    collapsed: dict[tuple[str, str], dict] = {}
    readings = raw.get("odometer_readings") or []
    if not isinstance(readings, list):
        return []
    for row in readings:
        if not isinstance(row, dict) or _archived_flag(row.get("archived")):
            continue
        vid = str(row.get("vehicle_id") or "").strip()
        if vid not in known:
            continue
        try:
            when = _parse_date(row.get("date"))
            number = _dec(row.get("reading"))
        except MileageLogError:
            continue
        if number is None:
            continue
        collapsed[(vid, when)] = {
            "vehicle_id": vid,
            "date": when,
            "reading": f"{number:.1f}",
        }
    return sorted(collapsed.values(), key=lambda item: (item["date"], item["vehicle_id"]))


def _raw_main_id(raw: dict) -> str:
    for row in raw.get("vehicles") or []:
        if isinstance(row, dict) and row.get("main") and not row.get("retired"):
            return str(row.get("id") or "")
    return ""


def _vehicle_method(raw: dict, vehicle_id: str) -> str:
    for row in raw.get("vehicles") or []:
        if isinstance(row, dict) and str(row.get("id") or "") == vehicle_id:
            method = row.get("method")
            if method in {"standard", "actual"}:
                return method
    return ""


def _copy_year_end_boxes(raw: dict) -> None:
    """Copy dated January 1 and December 31 readings into the year-end boxes.

 The older screen reads those boxes. A later save on the old code keeps
 year_odometers and does not rebuild them from the dated list, so a reading
 that lives only on the dated list would disappear from that screen.
 The main truck also fills year_odometers. Every truck fills vehicle_years,
 which is what the old screen opens for that truck.
 The old save required both January 1 and December 31. A year with only one
 of those dates is not written into a box. That reading stays in the set-aside file.
 """
    readings = raw.get("odometer_readings") or []
    if not isinstance(readings, list):
        return
    known = {
        str(row.get("id"))
        for row in raw.get("vehicles") or []
        if isinstance(row, dict) and row.get("id")
    }
    found: dict[str, dict[str, dict[str, str]]] = {}
    for row in readings:
        if not isinstance(row, dict) or _archived_flag(row.get("archived")):
            continue
        vid = str(row.get("vehicle_id") or "").strip()
        if vid not in known:
            continue
        try:
            when = _parse_date(row.get("date"))
            number = _dec(row.get("reading"))
        except MileageLogError:
            continue
        if number is None or len(when) < 10:
            continue
        if when[5:] not in {"01-01", "12-31"}:
            continue
        year = when[:4]
        side = "start" if when.endswith("-01-01") else "end"
        found.setdefault(vid, {}).setdefault(year, {})[side] = f"{number:.1f}"
    if not found:
        return
    years = raw.get("vehicle_years")
    made_years = not isinstance(years, dict)
    if made_years:
        years = {}
    odometers = raw.get("year_odometers")
    made_odometers = not isinstance(odometers, dict)
    if made_odometers:
        odometers = {}
    main_id = _raw_main_id(raw)
    wrote = False
    for vid, by_year in found.items():
        truck_years = years.get(vid)
        if not isinstance(truck_years, dict):
            truck_years = None
        method = _vehicle_method(raw, vid)
        for year, sides in by_year.items():
            existing = truck_years.get(year) if isinstance(truck_years, dict) and isinstance(truck_years.get(year), dict) else {}
            start = sides.get("start") or str(existing.get("start") or "")
            end = sides.get("end") or str(existing.get("end") or "")
            if not start or not end:
                continue
            if truck_years is None:
                truck_years = {}
                years[vid] = truck_years
            kept_method = existing.get("method") if existing.get("method") in {"standard", "actual"} else method
            box = {"start": start, "end": end}
            if kept_method:
                box["method"] = kept_method
            truck_years[year] = box
            if vid == main_id:
                odometers[year] = {"start": start, "end": end}
            wrote = True
    if wrote and made_years:
        raw["vehicle_years"] = years
    if wrote and made_odometers:
        raw["year_odometers"] = odometers


def convert_mileage_for_old_code() -> Path:
    """Rewrite the current log so the older mileage code can open it.

 Stop the app first. Every trip stays. The full current file, including
 notes, photos, and removed readings, is copied into the backup folder.
 The working file keeps active readings as date and miles only.
 This does not put the pre-promote copy back.
 """

    def _do() -> Path:
        path = MILEAGE_PATH
        if not path.is_file():
            raise MileageLogError("There is no mileage log to convert.")
        raw_text = path.read_text(encoding="utf-8")
        try:
            raw = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise MileageLogError(
                f"{path.name} is corrupt and was not changed. ({exc})"
            ) from exc
        if not isinstance(raw, dict):
            raise MileageLogError(f"{path.name} is corrupt and was not changed.")
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
        dest = _promote_backup_root() / f"rollback-convert-{stamp}"
        dest.mkdir(parents=True, exist_ok=False)
        (dest / "mileage.json").write_text(
            raw_text if raw_text.endswith("\n") else raw_text + "\n",
            encoding="utf-8",
        )
        readings = raw.get("odometer_readings") if isinstance(raw.get("odometer_readings"), list) else []
        (dest / "odometer-readings-set-aside.json").write_text(
            json.dumps(readings, indent=2) + "\n",
            encoding="utf-8",
        )
        _copy_year_end_boxes(raw)
        raw["odometer_readings"] = _old_code_readings(raw)
        text = json.dumps(raw, indent=2) + "\n"
        tmp = path.with_name(path.name + f".convert.{os.getpid()}.tmp")
        tmp.write_text(text, encoding="utf-8")
        _fsync_file(tmp)
        path.with_name(path.name + ".bak").write_bytes(path.read_bytes())
        os.replace(tmp, path)
        (dest / "CONVERT.txt").write_text(
            "\n".join([
                "Current mileage log, converted for the older mileage code.",
                "mileage.json in this folder is the full file from before the convert.",
                "odometer-readings-set-aside.json holds every dated reading, including removed ones.",
                "The working mileage.json still has every trip.",
                "A year-end box is written only when both January 1 and December 31 are known.",
                "A single side stays in odometer-readings-set-aside.json and is not written as a half box.",
                "Its readings are date and miles only. Removed readings are not in it.",
                "Do not delete photos.",
                "",
            ]),
            encoding="utf-8",
        )
        return dest

    return _with_mileage_lock(_do)


def _backup_photo_files(folder: Path) -> list[tuple[Path, Path]]:
    """Files inside the backup photo folder. A path that escapes the folder is refused."""
    root = folder.resolve()
    found: list[tuple[Path, Path]] = []
    for item in folder.rglob("*"):
        if not item.is_file():
            continue
        try:
            resolved = item.resolve()
            rel = resolved.relative_to(root)
        except (OSError, ValueError) as exc:
            raise MileageLogError("That backup photo is not inside the photo folder.") from exc
        if not rel.parts or any(part in {"", ".", ".."} for part in rel.parts):
            raise MileageLogError("That backup photo is not inside the photo folder.")
        found.append((item, rel))
    return found


def restore_mileage_store(src: Path) -> Path:
    """Put a promote backup back. The current log is copied aside first.

 Holds the mileage lock for the copy and the write. Photos already on disk
 stay. Backup photos are copied in only when that name is missing.
 Nothing is deleted. Copying a pre-promote file back drops trips saved after
 that copy. Prefer convert_mileage_for_old_code.
 """

    def _do() -> Path:
        folder = Path(src)
        backed = folder / "mileage.json"
        if not backed.is_file():
            raise MileageLogError("That backup has no mileage.json.")
        photo_src = folder / "mileage-odometer"
        photo_rows = _backup_photo_files(photo_src) if photo_src.is_dir() else []
        aside = backup_mileage_store()
        path = MILEAGE_PATH
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + f".restore.{os.getpid()}.tmp")
        tmp.write_bytes(backed.read_bytes())
        _fsync_file(tmp)
        os.replace(tmp, path)
        dest_photos = odometer_photo_dir()
        for item, rel in photo_rows:
            target = dest_photos / rel
            if target.exists():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)
        return aside

    return _with_mileage_lock(_do)


def _note_text(value: object) -> str:
    return _clean_text(value, _PHOTO_NOTE)


def _photo_payload(photo: object) -> tuple[str, bytes] | None:
    if photo is None:
        return None
    if not isinstance(photo, (tuple, list)) or len(photo) != 2:
        raise MileageLogError("That photo could not be read.")
    raw = photo[1]
    if isinstance(raw, bytes):
        data = raw
    elif isinstance(raw, bytearray):
        data = bytes(raw)
    else:
        raise MileageLogError("That photo could not be read.")
    label = str(photo[0] or "photo.jpg")
    _photo_suffix(label, data)
    return label, data


def _reading_names(state: dict) -> dict[str, str]:
    return {row["id"]: row["name"] for row in state.get("vehicles") or []}


def _reading_out(row: dict, names: dict[str, str]) -> dict[str, str | bool]:
    vid = str(row.get("vehicle_id") or "")
    return {
        "id": str(row.get("id") or ""),
        "vehicle_id": vid,
        "vehicle": names.get(vid, ""),
        "date": str(row.get("date") or ""),
        "reading": str(row.get("reading") or ""),
        "note": str(row.get("note") or ""),
        "photo": str(row.get("photo") or ""),
        "archived": bool(row.get("archived")),
    }


def _sort_readings(rows: list[dict]) -> list[dict]:
    return sorted(rows, key=lambda item: (item.get("date") or "", item.get("vehicle_id") or "", item.get("id") or ""))


def _normalize_odometer_readings(raw: list, known: set[str]) -> list[dict]:
    """Keep a readable row even if its truck was archived. A bad row is dropped.

 ``known`` is the truck list. A reading whose truck is no longer listed
 stays on file so a removed truck does not lose its history.
 """
    del known
    if not isinstance(raw, list):
        return []
    used: set[str] = set()
    active: dict[tuple[str, str], dict] = {}
    archived_rows: list[dict] = []
    for row in raw:
        if not isinstance(row, dict):
            continue
        vid = str(row.get("vehicle_id") or "").strip()
        if not vid:
            continue
        try:
            when = _parse_date(row.get("date"))
            number = _dec(row.get("reading"))
        except MileageLogError:
            continue
        if number is None:
            continue
        archived = _archived_flag(row.get("archived"))
        note = " ".join(str(row.get("note") or "").split())
        if len(note) > _PHOTO_NOTE:
            note = note[:_PHOTO_NOTE].rstrip()
        rec = {
            "id": "",
            "vehicle_id": vid,
            "date": when,
            "reading": f"{number:.1f}",
            "note": note,
            "photo": _safe_photo_name(row.get("photo")),
            "archived": archived,
        }
        rec["id"] = _stable_reading_id(row, vid, when, used, archived)
        used.add(rec["id"])
        if archived:
            archived_rows.append(rec)
        else:
            previous = active.get((vid, when))
            if previous is not None:
                previous["archived"] = True
                archived_rows.append(previous)
            active[(vid, when)] = rec
    return _sort_readings([*active.values(), *archived_rows])


def _vehicle_for_reading(state: dict, vehicle: str) -> dict:
    """Blank is the main truck. A name that is not on the list is refused.

 An archived truck still accepts a reading. Removing a truck keeps its history.
 """
    text = str(vehicle or "").strip()
    if text:
        match = _find_vehicle(state, text)
        if match is None:
            raise MileageLogError("That vehicle is not on the list.")
        return match
    match = _find_vehicle(state, _main_id(state))
    if match is None:
        raise MileageLogError("That vehicle is not on the list.")
    return match


def _active_on_date(rows: list[dict], vehicle_id: str, when: str, skip: dict | None) -> dict | None:
    for row in rows:
        if row is skip or row.get("archived"):
            continue
        if row.get("vehicle_id") == vehicle_id and row.get("date") == when:
            return row
    return None


def set_odometer_reading(
    date_value: object,
    reading: object,
    vehicle: str = "",
    *,
    note: str | None = None,
    photo: object = None,
    reading_id: str = "",
) -> dict:
    """Save one odometer reading for one truck.

 A second active reading on the same truck and date is refused. Edit the
 one already saved. January 1 and December 31 are allowed. A note is
 optional. ``photo`` is ``(filename, bytes)`` or nothing. Passing no photo
 on an edit keeps the photo already saved. An edit stays on its truck.
 """
    when = _parse_date(date_value)
    number = _dec(reading)
    if number is None:
        raise MileageLogError("Enter the odometer reading.")
    note_text = None if note is None else _note_text(note)
    photo_in = _photo_payload(photo)
    wanted = str(reading_id or "").strip()

    def change(state: dict) -> dict:
        rows = list(state.get("odometer_readings") or [])
        existing = None
        if wanted:
            for row in rows:
                if row.get("id") == wanted:
                    existing = row
                    break
            if existing is None:
                raise MileageLogError("That reading is not on file.")
            if existing.get("archived"):
                raise MileageLogError("That reading was removed. Put it back before editing it.")
            match = _find_vehicle(state, str(existing.get("vehicle_id") or ""))
            if match is None:
                raise MileageLogError("That vehicle is not on the list.")
            if str(vehicle or "").strip():
                requested = _vehicle_for_reading(state, vehicle)
                if requested["id"] != match["id"]:
                    raise MileageLogError(
                        f"This reading stays on {match['name']}. "
                        "Remove it and add it on the other truck if it belongs there."
                    )
        else:
            match = _vehicle_for_reading(state, vehicle)
            if _active_on_date(rows, match["id"], when, None) is not None:
                raise MileageLogError(
                    "This truck already has a reading on that date. Edit that one."
                )
            existing = None
        clash = _active_on_date(rows, match["id"], when, existing)
        if clash is not None:
            raise MileageLogError("This truck already has a reading on that date. Edit that one.")
        if existing is None:
            ids = {str(row.get("id") or "") for row in rows}
            existing = {
                "id": _new_id(ids),
                "vehicle_id": match["id"],
                "date": when,
                "reading": f"{number:.1f}",
                "note": note_text or "",
                "photo": "",
                "archived": False,
            }
            rows.append(existing)
        else:
            existing["vehicle_id"] = match["id"]
            existing["date"] = when
            existing["reading"] = f"{number:.1f}"
            existing["archived"] = False
            if note_text is not None:
                existing["note"] = note_text
        if photo_in is not None:
            previous_photo = str(existing.get("photo") or "")
            existing["photo"] = _store_photo(str(existing["id"]), photo_in[0], photo_in[1])
            if previous_photo and previous_photo != existing["photo"]:
                _note_retired_photo(previous_photo)
        state["odometer_readings"] = _sort_readings(rows)
        return _reading_out(existing, _reading_names(state))

    return _commit(change)


def edit_odometer_reading(
    reading_id: str,
    date_value: object,
    reading: object,
    vehicle: str = "",
    *,
    note: str | None = None,
    photo: object = None,
) -> dict:
    """Change one saved reading. Blank vehicle keeps the truck it is already on."""
    if not str(reading_id or "").strip():
        raise MileageLogError("That reading is not on file.")
    return set_odometer_reading(
        date_value,
        reading,
        vehicle,
        note=note,
        photo=photo,
        reading_id=str(reading_id).strip(),
    )


def _archive_reading(row: dict) -> None:
    row["archived"] = True


def clear_odometer_reading(date_value: object, vehicle: str = "") -> None:
    """Archive one dated reading. The row stays in the file. The year-end pair stays."""
    when = _parse_date(date_value)

    def change(state: dict) -> None:
        match = _vehicle_for_reading(state, vehicle)
        found = False
        for row in state.get("odometer_readings") or []:
            if row.get("vehicle_id") == match["id"] and row.get("date") == when and not row.get("archived"):
                _archive_reading(row)
                found = True
        if not found:
            raise MileageLogError("That reading is not saved.")

    _commit(change)


def remove_odometer_reading(reading_id: str) -> dict:
    """Archive one reading by id. mileage.json.bak keeps the file from before this save."""
    key = str(reading_id or "").strip()
    if not key:
        raise MileageLogError("That reading is not on file.")

    def change(state: dict) -> dict:
        found = None
        for row in state.get("odometer_readings") or []:
            if row.get("id") == key:
                found = row
                break
        if found is None:
            raise MileageLogError("That reading is not on file.")
        _archive_reading(found)
        return _reading_out(found, _reading_names(state))

    return _commit(change)


def restore_odometer_reading(reading_id: str) -> dict:
    """Put an archived reading back. Refused when that date already has one."""
    key = str(reading_id or "").strip()
    if not key:
        raise MileageLogError("That reading is not on file.")

    def change(state: dict) -> dict:
        rows = list(state.get("odometer_readings") or [])
        found = None
        for row in rows:
            if row.get("id") == key:
                found = row
                break
        if found is None:
            raise MileageLogError("That reading is not on file.")
        if not found.get("archived"):
            return _reading_out(found, _reading_names(state))
        clash = _active_on_date(rows, str(found.get("vehicle_id") or ""), str(found.get("date") or ""), found)
        if clash is not None:
            raise MileageLogError("This truck already has a reading on that date. Edit that one.")
        found["archived"] = False
        return _reading_out(found, _reading_names(state))

    return _commit(change)


def get_odometer_reading(reading_id: str) -> dict | None:
    key = str(reading_id or "").strip()
    if not key:
        return None
    state = _load()
    names = _reading_names(state)
    for row in state.get("odometer_readings") or []:
        if row.get("id") == key:
            return _reading_out(row, names)
    return None


def odometer_readings(
    vehicle: str = "",
    year: int | None = None,
    *,
    include_archived: bool = False,
) -> list[dict]:
    """Dated readings for one truck, or every truck when the name is blank.

 Archived readings stay out unless ``include_archived`` is set. They are
 still in mileage.json.
 """
    state = _load()
    match = None
    if str(vehicle or "").strip():
        match = _find_vehicle(state, vehicle)
        if match is None:
            return []
    prefix = f"{int(year):04d}-" if year is not None else ""
    names = _reading_names(state)
    found = []
    for row in state.get("odometer_readings") or []:
        if not include_archived and row.get("archived"):
            continue
        if match is not None and row.get("vehicle_id") != match["id"]:
            continue
        when = str(row.get("date") or "")
        if prefix and not when.startswith(prefix):
            continue
        found.append(_reading_out(row, names))
    return found


def _quiet_dec(value: object) -> Decimal | None:
    try:
        return _dec(value)
    except MileageLogError:
        return None


def _day_phrase(days: int) -> str:
    return "1 day" if days == 1 else f"{days} days"


def _points_for_vehicle(state: dict, vehicle_id: str) -> list[dict]:
    """Active readings, plus a year-end pair on a day that has no reading yet."""
    points: list[dict] = []
    have: set[str] = set()
    for row in state.get("odometer_readings") or []:
        if row.get("vehicle_id") != vehicle_id or row.get("archived"):
            continue
        when = str(row.get("date") or "")
        if not when or when in have:
            continue
        points.append({"date": when, "reading": str(row.get("reading") or ""), "id": str(row.get("id") or "")})
        have.add(when)
    bundles = dict((state.get("vehicle_years") or {}).get(vehicle_id) or {})
    if vehicle_id and vehicle_id == _main_id(state):
        for year, pair in (state.get("year_odometers") or {}).items():
            bundles.setdefault(year, pair)
    for year, pair in bundles.items():
        if not str(year).isdigit() or not isinstance(pair, dict):
            continue
        year_n = int(year)
        for day, key in ((f"{year_n:04d}-01-01", "start"), (f"{year_n:04d}-12-31", "end")):
            if day in have:
                continue
            number = str(pair.get(key) or "").strip()
            if not number:
                continue
            points.append({"date": day, "reading": number, "id": ""})
            have.add(day)
    points.sort(key=lambda item: item["date"])
    return points


def _missing_miles_note(year_n: int, parsed: list[tuple[date, dict]]) -> str:
    if not parsed:
        return f"No odometer readings for {year_n}, so the business percent stays blank."
    dates = [item[0] for item in parsed]
    if len(set(dates)) < 2:
        when = friendly_date(dates[0].isoformat())
        return (
            f"Only one odometer reading ({when}). "
            "Two readings are needed, so the business percent stays blank."
        )
    return f"The readings on file do not cover {year_n}, so the business percent stays blank."


def _lower_reading_note(parsed: list[tuple[date, dict]], start: date, end: date) -> str:
    """The first place a later reading is lower than an earlier one, inside the span."""
    window = [(when, row) for when, row in parsed if start <= when <= end]
    previous: tuple[date, Decimal] | None = None
    for when, row in window:
        number = _quiet_dec(row.get("reading"))
        if number is None:
            continue
        if previous is not None and number < previous[1]:
            return (
                f"A reading on {friendly_date(when.isoformat())} ({row.get('reading')}) "
                f"is lower than the {friendly_date(previous[0].isoformat())} reading "
                f"({previous[1]:.1f}). Check the odometer readings."
            )
        previous = (when, number)
    return ""


def _span_sentence(year_n: int, start: date, end: date) -> str:
    jan1 = date(year_n, 1, 1)
    dec31 = date(year_n, 12, 31)
    bits = []
    if start == jan1:
        bits.append(f"Start is the January 1, {year_n} reading.")
    elif start < jan1:
        bits.append(
            f"Start uses the {friendly_date(start.isoformat())} reading, "
            f"{_day_phrase((jan1 - start).days)} before January 1."
        )
    else:
        bits.append(
            f"Start uses the {friendly_date(start.isoformat())} reading, "
            f"{_day_phrase((start - jan1).days)} after January 1."
        )
    if end == dec31:
        bits.append(f"End is the December 31, {year_n} reading.")
    elif end > dec31:
        bits.append(
            f"End uses the {friendly_date(end.isoformat())} reading, "
            f"{_day_phrase((end - dec31).days)} after December 31."
        )
    else:
        bits.append(
            f"End uses the {friendly_date(end.isoformat())} reading, "
            f"{_day_phrase((dec31 - end).days)} before December 31."
        )
    if start > jan1 and end < dec31:
        bits.append("Miles between those readings leave out days at the start and the end of the year.")
    elif start > jan1:
        bits.append("Miles between those readings leave out days at the start of the year.")
    elif end < dec31:
        bits.append("Miles between those readings leave out days at the end of the year.")
    if start < jan1 and end > dec31:
        bits.append("Those miles include days before and after the tax year.")
    elif start < jan1:
        bits.append("Those miles include days before the tax year.")
    elif end > dec31:
        bits.append("Those miles include days after the tax year.")
    return "Estimated. " + " ".join(bits)


_OUTSIDE_DAYS = 31


def _blank_span(note: str) -> dict[str, str]:
    return {
        "odometer_start": "",
        "odometer_end": "",
        "vehicle_miles": "",
        "business_use_pct": "",
        "span_business_miles": "",
        "miles_status": "missing",
        "miles_note": note,
        "reading_start_date": "",
        "reading_end_date": "",
    }


def _window_miles(days: list[tuple[str, Decimal]], start: date, end: date) -> Decimal:
    """Business miles on or between the two reading dates."""
    start_s = start.isoformat()
    end_s = end.isoformat()
    total = Decimal("0.0")
    for when, miles in days:
        if start_s <= str(when) <= end_s:
            total += miles
    return total.quantize(_TENTH, rounding=ROUND_HALF_UP)


def _percent_sentence(window: Decimal, year_miles: Decimal) -> str:
    sentence = (
        f"The percent uses the {window:.1f} business miles logged on or between those dates."
    )
    if year_miles == window:
        return sentence
    outside = (year_miles - window).quantize(_TENTH, rounding=ROUND_HALF_UP)
    return (
        f"{sentence} The other {outside:.1f} business miles this year are outside those dates "
        "and are not in the percent."
    )


def _year_span(
    state: dict,
    vehicle_id: str,
    year: int,
    days: list[tuple[str, Decimal]],
) -> dict[str, str]:
    """Total miles for one truck and tax year, from the readings around that year.

 Exact means a reading on January 1 and a reading on December 31.
 Estimated means the nearest other readings, at most 31 days outside the year.
 The percent is the business miles on or between those two dates, divided by
 the odometer miles between them. Missing means there are not two readings
 that can be subtracted, so the percent stays blank.
 """
    year_n = int(year)
    jan1 = date(year_n, 1, 1)
    dec31 = date(year_n, 12, 31)
    parsed: list[tuple[date, dict]] = []
    for row in _points_for_vehicle(state, vehicle_id):
        try:
            parsed.append((date.fromisoformat(row["date"]), row))
        except ValueError:
            continue
    parsed.sort(key=lambda item: item[0])
    if not vehicle_id:
        return _blank_span(_missing_miles_note(year_n, parsed))

    on_jan = [row for when, row in parsed if when == jan1]
    before = [(when, row) for when, row in parsed if when < jan1]
    inside_start = [(when, row) for when, row in parsed if jan1 < when <= dec31]
    far_start = False
    if on_jan:
        start_row = on_jan[-1]
    elif before and (jan1 - before[-1][0]).days <= _OUTSIDE_DAYS:
        start_row = before[-1][1]
    elif before:
        far_start = True
        start_row = inside_start[0][1] if inside_start else None
    elif inside_start:
        start_row = inside_start[0][1]
    else:
        start_row = None

    on_dec = [row for when, row in parsed if when == dec31]
    after = [(when, row) for when, row in parsed if when > dec31]
    inside_end = [(when, row) for when, row in parsed if jan1 <= when < dec31]
    far_end = False
    if on_dec:
        end_row = on_dec[-1]
    elif after and (after[0][0] - dec31).days <= _OUTSIDE_DAYS:
        end_row = after[0][1]
    elif after:
        far_end = True
        end_row = inside_end[-1][1] if inside_end else None
    elif inside_end:
        end_row = inside_end[-1][1]
    else:
        end_row = None

    if (
        start_row is None
        or end_row is None
        or str(start_row.get("date") or "") >= str(end_row.get("date") or "")
    ):
        note = _missing_miles_note(year_n, parsed)
        if far_start or far_end:
            note = (
                f"Readings more than {_OUTSIDE_DAYS} days outside {year_n} are not used. "
                + note
            )
        return _blank_span(note)

    start_day = date.fromisoformat(str(start_row["date"]))
    end_day = date.fromisoformat(str(end_row["date"]))
    start_n = _quiet_dec(start_row.get("reading"))
    end_n = _quiet_dec(end_row.get("reading"))
    if start_n is None or end_n is None or end_n <= start_n:
        blank = _blank_span(
            f"The {friendly_date(end_day.isoformat())} reading is not higher than the "
            f"{friendly_date(start_day.isoformat())} reading, so the business percent stays blank. "
            "Check the odometer readings."
        )
        blank["miles_status"] = "check"
        blank["reading_start_date"] = start_day.isoformat()
        blank["reading_end_date"] = end_day.isoformat()
        if start_n is not None:
            blank["odometer_start"] = f"{start_n:.1f}"
        if end_n is not None:
            blank["odometer_end"] = f"{end_n:.1f}"
        return blank
    span_n = (end_n - start_n).quantize(_TENTH, rounding=ROUND_HALF_UP)
    year_miles = sum((miles for _when, miles in days), Decimal("0.0")).quantize(
        _TENTH, rounding=ROUND_HALF_UP
    )
    window = _window_miles(days, start_day, end_day)
    pct = f"{(window / span_n * Decimal(100)).quantize(_TENTH, rounding=ROUND_HALF_UP):.1f}"
    status = "exact" if start_day == jan1 and end_day == dec31 else "estimated"
    note = "" if status == "exact" else _span_sentence(year_n, start_day, end_day)
    if status != "exact":
        note = f"{note} {_percent_sentence(window, year_miles)}".strip()
    dipped = _lower_reading_note(parsed, start_day, end_day)
    if dipped:
        status = "check" if status == "exact" else status
        note = f"{note} {dipped}".strip()
    return {
        "odometer_start": f"{start_n:.1f}",
        "odometer_end": f"{end_n:.1f}",
        "vehicle_miles": f"{span_n:.1f}",
        "business_use_pct": pct,
        "span_business_miles": f"{window:.1f}",
        "miles_status": status,
        "miles_note": note,
        "reading_start_date": start_day.isoformat(),
        "reading_end_date": end_day.isoformat(),
    }


def _year_method(state: dict, truck: dict, year: int) -> str:
    reading = ((state.get("vehicle_years") or {}).get(truck["id"]) or {}).get(str(int(year))) or {}
    method = reading.get("method") or truck.get("method") or ""
    return method if method in {"standard", "actual"} else ""


def _vehicle_summaries(state: dict, driven: dict[str, dict], year: int) -> list[dict]:
    rows = []
    for truck in state.get("vehicles") or []:
        slot = driven.get(truck["id"]) or {"miles": Decimal("0.0"), "trips": 0, "days": []}
        miles = slot["miles"].quantize(_TENTH, rounding=ROUND_HALF_UP)
        method = _year_method(state, truck, year)
        span = _year_span(state, truck["id"], year, list(slot.get("days") or []))
        standard_miles = miles if method == "standard" else Decimal("0.0")
        rows.append({
            "id": truck["id"],
            "name": truck["name"],
            "method": method,
            "main": bool(truck.get("main")),
            "retired": bool(truck.get("retired")),
            "miles": f"{miles:.1f}",
            "standard_miles": f"{standard_miles:.1f}",
            "trips": slot["trips"],
            "odometer_start": span["odometer_start"],
            "odometer_end": span["odometer_end"],
            "vehicle_miles": span["vehicle_miles"],
            "business_use_pct": span["business_use_pct"],
            "span_business_miles": span["span_business_miles"],
            "miles_status": span["miles_status"],
            "miles_note": span["miles_note"],
            "reading_start_date": span["reading_start_date"],
            "reading_end_date": span["reading_end_date"],
        })
    rows.sort(key=lambda row: (not row["main"], row["retired"], row["name"].casefold()))
    return rows


def group_label(trip: dict) -> str:
    job = trip.get("job") or ""
    customer = trip.get("customer") or ""
    if job and customer and job.casefold() != customer.casefold():
        return f"{customer} · {job}"
    return job or customer or "(no job)"


def year_summary(year: int, *, state: dict | None = None) -> dict:
    """Business miles, trip count, by month, by job, and business-use percent."""
    year_n = int(year)
    loaded = state if state is not None else _load()
    prefix = f"{year_n:04d}-"
    buckets = {
        month: {"miles": Decimal("0.0"), "trips": 0}
        for month in range(1, 13)
    }
    jobs: dict[str, dict] = {}
    month_vehicle: dict[tuple[int, str], dict] = {}
    job_vehicle: dict[tuple[str, str], dict] = {}
    total = Decimal("0.0")
    driven_all = Decimal("0.0")
    main_total = Decimal("0.0")
    actual_total = Decimal("0.0")
    count = 0
    missing_purpose = 0
    missing_vehicle = 0
    vehicles = {row["id"]: row for row in loaded.get("vehicles") or []}
    driven: dict[str, dict] = {
        vid: {"miles": Decimal("0.0"), "trips": 0, "days": []}
        for vid in vehicles
    }
    main_days: list[tuple[str, Decimal]] = []
    main_id = _main_id(loaded)
    for trip in loaded["trips"]:
        if trip.get("status") != "complete":
            continue
        date_text = str(trip.get("date") or "")
        if not finance_visible(date_text):
            continue
        if len(date_text) < 7 or not date_text.startswith(prefix):
            continue
        miles = _dec(trip.get("miles"))
        if miles is None or miles <= 0:
            continue
        try:
            month = int(date_text[5:7])
        except ValueError:
            continue
        if month < 1 or month > 12:
            continue
        count += 1
        buckets[month]["miles"] += miles
        buckets[month]["trips"] += 1
        if not trip.get("purpose"):
            missing_purpose += 1
        label = group_label(trip)
        key = label.casefold()
        slot = jobs.setdefault(key, {"job": label, "miles": Decimal("0.0"), "trips": 0})
        slot["miles"] += miles
        slot["trips"] += 1
        driven_all += miles
        vid = str(trip.get("vehicle") or "").strip()
        truck = vehicles.get(vid)
        vname = str(truck.get("name") or "") if truck else ""
        month_slot = month_vehicle.setdefault(
            (month, vname),
            {"month": month, "vehicle": vname, "miles": Decimal("0.0"), "trips": 0},
        )
        month_slot["miles"] += miles
        month_slot["trips"] += 1
        job_slot = job_vehicle.setdefault(
            (key, vname),
            {"job": label, "vehicle": vname, "miles": Decimal("0.0"), "trips": 0},
        )
        job_slot["miles"] += miles
        job_slot["trips"] += 1
        if not vid or truck is None:
            missing_vehicle += 1
            continue
        driven.setdefault(vid, {"miles": Decimal("0.0"), "trips": 0, "days": []})
        driven[vid]["miles"] += miles
        driven[vid]["trips"] += 1
        driven[vid]["days"].append((date_text[:10], miles))
        method = _year_method(loaded, truck, year_n)
        if method == "standard":
            total += miles
            if vid == main_id:
                main_total += miles
                main_days.append((date_text[:10], miles))
        elif method == "actual":
            actual_total += miles
        else:
            missing_vehicle += 1
    total = total.quantize(_TENTH, rounding=ROUND_HALF_UP)
    main_total = main_total.quantize(_TENTH, rounding=ROUND_HALF_UP)
    actual_total = actual_total.quantize(_TENTH, rounding=ROUND_HALF_UP)
    main_span = _year_span(loaded, main_id, year_n, main_days)
    odo_start = _quiet_dec(main_span["odometer_start"]) if main_span["odometer_start"] else None
    odo_end = _quiet_dec(main_span["odometer_end"]) if main_span["odometer_end"] else None
    vehicle = main_span["vehicle_miles"]
    pct = "" if missing_vehicle else main_span["business_use_pct"]
    note = ""
    compared = _quiet_dec(main_span.get("span_business_miles"))
    if compared is None:
        compared = main_total
    if vehicle and compared > Decimal(vehicle):
        note = (
            "Business miles are higher than the odometer change. "
            "Check the readings before you file."
        )
    driven_all = driven_all.quantize(_TENTH, rounding=ROUND_HALF_UP)
    by_month_vehicle = []
    for month, vname in sorted(month_vehicle):
        slot = month_vehicle[(month, vname)]
        by_month_vehicle.append({
            "month": f"{year_n:04d}-{month:02d}",
            "label": f"{_MONTHS[month - 1]} {year_n}",
            "miles": f"{slot['miles'].quantize(_TENTH, rounding=ROUND_HALF_UP):.1f}",
            "trips": slot["trips"],
            "vehicle": vname,
        })
    by_job_vehicle = sorted(
        job_vehicle.values(),
        key=lambda row: (-row["miles"], row["job"].casefold(), row["vehicle"].casefold()),
    )
    by_month = []
    for month in range(1, 13):
        slot = buckets[month]
        by_month.append({
            "month": f"{year_n:04d}-{month:02d}",
            "label": f"{_MONTHS[month - 1]} {year_n}",
            "miles": f"{slot['miles'].quantize(_TENTH, rounding=ROUND_HALF_UP):.1f}",
            "trips": slot["trips"],
        })
    by_job = sorted(jobs.values(), key=lambda row: (-row["miles"], row["job"].casefold()))
    return {
        "year": year_n,
        "business_miles": f"{total:.1f}",
        "driven_miles": f"{driven_all:.1f}",
        "trip_count": count,
        "trips_missing_purpose": missing_purpose,
        "by_month": by_month,
        "by_month_vehicle": by_month_vehicle,
        "by_job": [
            {"job": row["job"], "miles": f"{row['miles'].quantize(_TENTH, rounding=ROUND_HALF_UP):.1f}", "trips": row["trips"]}
            for row in by_job
        ],
        "by_job_vehicle": [
            {
                "job": row["job"],
                "miles": f"{row['miles'].quantize(_TENTH, rounding=ROUND_HALF_UP):.1f}",
                "trips": row["trips"],
                "vehicle": row["vehicle"],
            }
            for row in by_job_vehicle
        ],
        "odometer_start": f"{odo_start:.1f}" if odo_start is not None else "",
        "odometer_end": f"{odo_end:.1f}" if odo_end is not None else "",
        "vehicle_miles": vehicle,
        "business_use_pct": pct,
        "span_business_miles": main_span["span_business_miles"],
        "miles_status": main_span["miles_status"],
        "miles_note": main_span["miles_note"],
        "reading_start_date": main_span["reading_start_date"],
        "reading_end_date": main_span["reading_end_date"],
        "note": note,
        "main_miles": f"{main_total:.1f}",
        "actual_cost_miles": f"{actual_total:.1f}",
        "trips_missing_vehicle": missing_vehicle,
        "vehicles": _vehicle_summaries(loaded, driven, year_n),
    }


def business_percent_label(pct: object) -> str:
    """A percent over 100 is a readings problem, not a number for a tax form."""
    text = str(pct or "").strip()
    if not text:
        return ""
    try:
        number = Decimal(text)
    except InvalidOperation:
        return text
    if number > 100:
        return "Check the odometer readings"
    return text


def summary_lines(summary: dict) -> list[str]:
    year = summary["year"]
    lines = [
        f"{year} business miles: {summary['business_miles']}",
        f"Trips: {summary['trip_count']}",
    ]
    if summary.get("business_use_pct"):
        counted = str(summary.get("span_business_miles") or summary["business_miles"])
        if counted != str(summary["business_miles"]):
            lines.append(
                f"Business use: {summary['business_use_pct']}% "
                f"({counted} business miles between the readings, of {summary['vehicle_miles']} odometer miles). "
                f"{summary['business_miles']} business miles for the year."
            )
        else:
            lines.append(
                f"Business use: {summary['business_use_pct']}% "
                f"({summary['business_miles']} of {summary['vehicle_miles']} vehicle miles)"
            )
    elif int(summary.get("trips_missing_vehicle") or 0) and summary.get("odometer_start"):
        lines.append("Business use stays blank until every trip has a truck.")
    else:
        lines.append(
            "Add odometer readings around January 1 and December 31 to get the business-use percent."
        )
    if summary.get("note"):
        lines.append(summary["note"])
    for truck in summary.get("vehicles") or []:
        miles = str(truck.get("miles") or "")
        odo = str(truck.get("vehicle_miles") or "")
        if miles in {"", "0.0"} and not odo:
            continue
        percent = str(truck.get("business_use_pct") or "")
        label = business_percent_label(percent)
        between = str(truck.get("span_business_miles") or "")
        if odo and label and between and between != miles:
            if label == "Check the odometer readings":
                lines.append(
                    f"{truck['name']}: {miles} business miles this year. "
                    f"Between the readings: {between} business miles, {odo} odometer miles. {label}."
                )
            else:
                lines.append(
                    f"{truck['name']}: {miles} business miles this year. "
                    f"Between the readings: {between} business miles, {odo} odometer miles, {label}% business"
                )
        elif odo and label == "Check the odometer readings":
            lines.append(
                f"{truck['name']}: {miles} business miles, {odo} odometer miles. {label}."
            )
        elif odo and label:
            lines.append(
                f"{truck['name']}: {miles} business miles, {odo} odometer miles, {label}% business"
            )
        elif odo:
            lines.append(f"{truck['name']}: {miles} business miles, {odo} odometer miles")
        else:
            lines.append(f"{truck['name']}: {miles} business miles")
        truck_note = str(truck.get("miles_note") or "")
        truck_status = str(truck.get("miles_status") or "")
        if truck_note and (truck_status != "exact" or "Check the odometer" in truck_note):
            lines.append(f"{truck['name']}: {truck_note}")
    missing_vehicle = int(summary.get("trips_missing_vehicle") or 0)
    if missing_vehicle == 1:
        lines.append("1 trip has no vehicle.")
    elif missing_vehicle:
        lines.append(f"{missing_vehicle} trips have no vehicle.")
    missing = int(summary.get("trips_missing_purpose") or 0)
    if missing == 1:
        lines.append("1 trip still needs a purpose.")
    elif missing:
        lines.append(f"{missing} trips still need a purpose.")
    return lines


def trips_in_year(year: int) -> list[dict]:
    prefix = f"{int(year):04d}-"
    rows = [
        row for row in load_trips()
        if finance_visible(row.get("date")) and str(row.get("date") or "").startswith(prefix)
    ]
    rows.sort(key=lambda row: (row.get("date") or "", row.get("id") or ""), reverse=True)
    return rows


def trip_label(trip: dict) -> str:
    miles = trip.get("miles") or ""
    miles_bit = f" · {miles} mi" if miles else ""
    dest = route_text(trip)
    if trip.get("status") == "open":
        flag = " · in progress"
    elif trip.get("status") == "archived":
        flag = " · archived"
    else:
        flag = ""
    return f"{trip.get('date')} · {dest}{miles_bit}{flag}"


def years_on_file(*, today: date | None = None) -> list[int]:
    state = _load()
    start = finance_year()
    found = {max(int((today or date.today()).year), start)}
    for trip in state["trips"]:
        text = str(trip.get("date") or "")
        if len(text) >= 4 and text[:4].isdigit() and int(text[:4]) >= start:
            found.add(int(text[:4]))
    for key in state["year_odometers"]:
        if str(key).isdigit() and int(key) >= start:
            found.add(int(key))
    for by_year in (state.get("vehicle_years") or {}).values():
        for key in by_year:
            if str(key).isdigit() and int(key) >= start:
                found.add(int(key))
    for row in state.get("odometer_readings") or []:
        text = str(row.get("date") or "")
        if len(text) >= 4 and text[:4].isdigit() and int(text[:4]) >= start:
            found.add(int(text[:4]))
    return sorted(found, reverse=True)


def export_csv(trips: list[dict] | None = None) -> str:
    rows = trips if trips is not None else load_trips()
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=CSV_COLUMNS, lineterminator="\n")
    writer.writeheader()
    for trip in rows:
        row = {
            "date": trip.get("date") or "",
            "start_time": trip.get("start_time") or "",
            "end_time": trip.get("end_time") or "",
            "start_location": trip.get("start_location") or "",
            "end_location": trip.get("end_location") or "",
            "stops": stops_text(trip.get("stops")),
            "purpose": trip.get("purpose") or "",
            "miles": trip.get("miles") or "",
            "one_way_miles": trip.get("one_way_miles") or "",
            "odometer_start": trip.get("odometer_start") or "",
            "odometer_end": trip.get("odometer_end") or "",
            "round_trip": "yes" if trip.get("round_trip") else "no",
            "job": trip.get("job") or "",
            "customer": trip.get("customer") or "",
            "source": trip.get("source") or "",
            "notes": trip.get("notes") or "",
            "id": trip.get("id") or "",
            "status": trip.get("status") or "",
            "archived": "yes" if trip.get("status") == "archived" else "no",
            "vehicle": trip.get("vehicle") or "",
        }
        for key in _CSV_TEXT_COLUMNS:
            row[key] = csv_text(row[key])
        writer.writerow(row)
    return buf.getvalue()


def template_csv() -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=CSV_COLUMNS, lineterminator="\n")
    writer.writeheader()
    return buf.getvalue()


def export_csv_bytes(trips: list[dict] | None = None) -> bytes:
    return ("\ufeff" + export_csv(trips)).encode("utf-8")


def _csv_summary_row(cells: tuple) -> tuple:
    return tuple(csv_text(item) for item in cells)


def year_summary_csv(summary: dict) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(_csv_summary_row(("section", "name", "miles", "trips", "extra", "vehicle")))
    writer.writerow(_csv_summary_row(("total", "business_miles", summary["business_miles"], summary["trip_count"], summary["year"], "")))
    writer.writerow(_csv_summary_row((
        "total",
        "driven_miles",
        summary.get("driven_miles") or "",
        summary["trip_count"],
        summary["year"],
        "",
    )))
    writer.writerow(_csv_summary_row(("total", "vehicle_miles", summary.get("vehicle_miles") or "", "", "", "")))
    writer.writerow(_csv_summary_row(("total", "business_use_pct", summary.get("business_use_pct") or "", "", "", "")))
    writer.writerow(_csv_summary_row((
        "total", "odometer_start", summary.get("odometer_start") or "", "",
        summary.get("reading_start_date") or "", "",
    )))
    writer.writerow(_csv_summary_row((
        "total", "odometer_end", summary.get("odometer_end") or "", "",
        summary.get("reading_end_date") or "", "",
    )))
    writer.writerow(_csv_summary_row(("total", "miles_status", summary.get("miles_status") or "", "", "", "")))
    writer.writerow(_csv_summary_row(("total", "miles_note", summary.get("miles_note") or "", "", "", "")))
    for month in summary.get("by_month_vehicle") or summary["by_month"]:
        writer.writerow(_csv_summary_row((
            "month",
            month["month"],
            month["miles"],
            month["trips"],
            month["label"],
            month.get("vehicle") or "",
        )))
    for job in summary.get("by_job_vehicle") or summary["by_job"]:
        writer.writerow(_csv_summary_row(("job", job["job"], job["miles"], job["trips"], "", job.get("vehicle") or "")))
    if summary.get("vehicles"):
        writer.writerow(_csv_summary_row((
            "vehicle",
            "name",
            "miles",
            "trips",
            "method",
            "business_use_pct",
            "vehicle_miles",
            "miles_status",
            "miles_note",
            "reading_start",
            "reading_end",
        )))
    for truck in summary.get("vehicles") or []:
        writer.writerow(_csv_summary_row((
            "vehicle",
            truck["name"],
            truck["miles"],
            truck["trips"],
            truck["method"],
            business_percent_label(truck.get("business_use_pct")),
            truck.get("vehicle_miles") or "",
            truck.get("miles_status") or "",
            truck.get("miles_note") or "",
            truck.get("reading_start_date") or "",
            truck.get("reading_end_date") or "",
        )))
    return buf.getvalue()


def blank_vehicle_count() -> int:
    state = _load()
    return sum(1 for trip in state["trips"] if not str(trip.get("vehicle") or "").strip())


def assign_blank_trips_to_main() -> int:
    """Put every trip that has no truck onto the main truck, in one write."""

    def _do() -> int:
        state = _load()
        main = _main_id(state)
        if not main:
            raise MileageLogError("Set a main truck before moving these trips.")
        count = 0
        for trip in state["trips"]:
            if str(trip.get("vehicle") or "").strip():
                continue
            trip["vehicle"] = main
            count += 1
        if count:
            _persist(state)
        return count

    return _with_mileage_lock(_do)


def year_summary_csv_bytes(summary: dict) -> bytes:
    return ("\ufeff" + year_summary_csv(summary)).encode("utf-8")


def _header_key(name: str) -> str:
    key = " ".join(str(name or "").strip().split()).casefold().replace("-", "_").replace(" ", "_")
    return _HEADER_ALIASES.get(key, key)


def _stops_key(value: object) -> tuple:
    return tuple(item.casefold() for item in normalize_stops(value))


def _dup_key(trip: dict) -> tuple:
    return (
        trip.get("date") or "",
        (trip.get("start_time") or "").casefold(),
        (trip.get("end_time") or "").casefold(),
        (trip.get("start_location") or "").casefold(),
        (trip.get("end_location") or "").casefold(),
        _stops_key(trip.get("stops")),
        (trip.get("purpose") or "").casefold(),
        trip.get("miles") or "",
        (trip.get("job") or "").casefold(),
        (trip.get("customer") or "").casefold(),
        bool(trip.get("round_trip")),
        trip.get("vehicle") or "",
    )


def _matching_completes(
    state: dict,
    *,
    date_iso: str,
    start: str,
    end: str,
    purpose: str,
    miles: str,
    job: str,
    customer: str,
    round_trip: bool,
    vehicle_id: str,
    stops: list | None = None,
) -> list[dict]:
    """Every finished row for this drive. The first one on file may be the old one."""
    preview = {
        "date": date_iso,
        "start_time": "",
        "end_time": "",
        "start_location": start,
        "end_location": end,
        "stops": normalize_stops(stops),
        "purpose": purpose,
        "miles": miles,
        "job": job,
        "customer": customer,
        "round_trip": bool(round_trip),
        "vehicle": vehicle_id,
    }
    key = _dup_key(preview)
    return [
        row
        for row in state["trips"]
        if row.get("status") == "complete" and _dup_key(row) == key
    ]


def import_csv(text: str) -> dict:
    """Add or update trips from a CSV. Does not delete trips that are absent from the file.

 A row with an id replaces that trip. A row with no id that matches an
 existing trip (same date, times, places, purpose, miles, job) is skipped.
 ``start`` and ``end`` are times. Places come from ``from`` / ``to``.
 A missing source, notes, or time column keeps the value already on file.
 ``miles`` is the counted business miles, so loading an export does not
 double a round trip again.
 """
    if isinstance(text, bytes):
        if len(text) > _MAX_IMPORT_BYTES:
            raise MileageLogError("That file is too large.")
        try:
            text = text.decode("utf-8-sig")
        except UnicodeError:
            try:
                text = text.decode("cp1252")
            except UnicodeError as exc:
                raise MileageLogError("Could not read that file as text.") from exc
    else:
        if text.startswith("\ufeff"):
            text = text[1:]
        if len(text.encode("utf-8")) > _MAX_IMPORT_BYTES:
            raise MileageLogError("That file is too large.")
    if not str(text or "").strip():
        raise MileageLogError("That file is empty.")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise MileageLogError("That file has no header row.")
    field_map = {_header_key(name): name for name in reader.fieldnames if name}
    if "date" not in field_map:
        raise MileageLogError("The CSV needs a date column.")

    raw_rows = list(reader)

    def change(state: dict) -> dict:
        by_id = {row["id"]: row for row in state["trips"] if row.get("id")}
        dupes = {_dup_key(row) for row in state["trips"] if row.get("status") == "complete"}
        added = 0
        updated = 0
        skipped = 0
        errors: list[str] = []
        seen_ids: set[str] = set()
        row_n = 1
        for raw in raw_rows:
            row_n += 1
            if row_n > _MAX_IMPORT_ROWS + 1:
                errors.append(f"Stopped after {_MAX_IMPORT_ROWS} rows.")
                break
            if raw is None or not any(str(v or "").strip() for v in raw.values()):
                continue

            def cell(name: str) -> str:
                source = field_map.get(name)
                if not source:
                    return ""
                return csv_untext(str(raw.get(source) or "").strip())

            def optional(name: str, limit: int) -> str | None:
                """None when the column is not in the file. Blank stays blank."""
                source = field_map.get(name)
                if not source:
                    return None
                return _clean_text(csv_untext(raw.get(source)), limit)

            try:
                date_iso = _parse_date(cell("date"))
                start = _clean_text(cell("start_location"), 160)
                end = _clean_text(cell("end_location"), 160)
                start_time = optional("start_time", 40)
                end_time = optional("end_time", 40)
                why = _clean_text(cell("purpose"), 240)
                if "stops" in field_map:
                    stop_list = normalize_stops(cell("stops"))
                else:
                    stop_list = None
                job_s = _clean_text(cell("job"), 120)
                customer_s = _clean_text(cell("customer"), 120)
                source_s = optional("source", 80)
                notes_s = optional("notes", 240)
                status_text = cell("status").casefold()
                if "archived" in field_map:
                    if _parse_bool(cell("archived")) or cell("archived").casefold() == "archived":
                        status = "archived"
                    elif status_text in {"open", "in progress", "started"}:
                        status = "open"
                    else:
                        status = "complete"
                elif status_text in {"open", "in progress", "started"}:
                    status = "open"
                elif status_text == "archived":
                    status = "archived"
                else:
                    status = "complete"
                if not start or (status != "open" and not end):
                    raise MileageLogError("Each finished trip needs a from and a to.")
                round_trip = _parse_bool(cell("round_trip"))
                one_way_cell = cell("one_way_miles")
                miles_cell = cell("miles")
                day_total = bool(stop_list)
                if status == "open":
                    odo_start = _num_out(_dec(cell("odometer_start")))
                    one_way, counted, odo_end, flag = "", "", "", False
                else:
                    if one_way_cell and not miles_cell:
                        odo_start, odo_end, one_way, counted, flag = resolve_miles(
                            odometer_start=cell("odometer_start"),
                            odometer_end=cell("odometer_end"),
                            typed_miles=one_way_cell,
                            round_trip=round_trip,
                            typed_is_counted=False,
                            count_as_day_total=day_total,
                        )
                    else:
                        odo_start, odo_end, one_way, counted, flag = resolve_miles(
                            odometer_start=cell("odometer_start"),
                            odometer_end=cell("odometer_end"),
                            typed_miles=miles_cell or one_way_cell,
                            round_trip=round_trip,
                            typed_is_counted=True,
                            count_as_day_total=day_total,
                        )
                trip_id = cell("id")
                if trip_id and (len(trip_id) > 64 or not trip_id.replace("-", "").isalnum()):
                    raise MileageLogError("Trip id has unexpected characters.")
                if trip_id and trip_id in seen_ids:
                    raise MileageLogError("Duplicate id in this file.")
                if trip_id:
                    seen_ids.add(trip_id)
                vehicle_opt = optional("vehicle", 80)
                if vehicle_opt is None:
                    requested_vehicle = (by_id.get(trip_id) or {}).get("vehicle") or ""
                else:
                    requested_vehicle = vehicle_opt
                resolved_vehicle = _assign_vehicle(state, requested_vehicle, by_id.get(trip_id))
                rec_preview = {
                    "date": date_iso,
                    "start_time": start_time or "",
                    "end_time": end_time or "",
                    "start_location": start,
                    "end_location": end,
                    "stops": stop_list or [],
                    "purpose": why,
                    "miles": counted,
                    "job": job_s,
                    "customer": customer_s,
                    "round_trip": flag,
                    "status": status,
                    "vehicle": resolved_vehicle,
                }
                if not trip_id and status == "complete" and _dup_key(rec_preview) in dupes:
                    skipped += 1
                    continue
                if status == "open" and any(
                    row.get("status") == "open" and row.get("id") != trip_id for row in state["trips"]
                ):
                    raise MileageLogError("A trip is already open. End it before importing another open trip.")
                existed = trip_id in by_id
                saved = _apply_save(
                    state,
                    trip_id=trip_id,
                    date_iso=date_iso,
                    start_location=start,
                    end_location=end,
                    stops=stop_list,
                    purpose=why,
                    job=job_s,
                    customer=customer_s,
                    odometer_start=odo_start,
                    odometer_end=odo_end,
                    one_way=one_way,
                    miles=counted,
                    round_trip=flag,
                    status=status,
                    started_at="",
                    ended_at=_now() if status == "complete" else "",
                    start_time=start_time,
                    end_time=end_time,
                    source=source_s,
                    notes=notes_s,
                    vehicle=resolved_vehicle,
                )
                by_id[saved["id"]] = saved
                if status == "complete":
                    dupes.add(_dup_key(saved))
                if existed:
                    updated += 1
                else:
                    added += 1
            except MileageLogError as exc:
                errors.append(f"Row {row_n}: {exc}")
        if len(errors) > 20:
            extra = len(errors) - 20
            errors = errors[:20] + [f"And {extra} more."]
        missing_purpose = sum(1 for row in state["trips"] if row.get("status") == "complete" and not row.get("purpose"))
        return {
            "added": added,
            "updated": updated,
            "skipped": skipped,
            "errors": errors,
            "missing_purpose": missing_purpose,
        }

    return _commit(change)


def linked_fields(pick: dict | None, typed_job: str) -> tuple[str, str]:
    """Job text wins. Customer comes from the picker when one is selected."""
    picked = pick or {}
    job = " ".join(str(typed_job or "").split()) or str(picked.get("job") or "")
    customer = " ".join(str(picked.get("customer") or "").split())
    return job, customer


def link_choices(customers: list[str], jobs: list[dict] | None = None) -> list[dict]:
    """Picker rows: label, customer, job. Customers are names. Jobs are {customer, job}."""
    out: list[dict] = []
    seen: set[str] = set()

    def add(label: str, customer: str, job: str, address: str = "") -> None:
        clean = " ".join(str(label or "").split())
        if not clean:
            return
        key = clean.casefold()
        if key in seen:
            return
        seen.add(key)
        out.append({
            "label": clean,
            "customer": " ".join(str(customer or "").split()),
            "job": " ".join(str(job or "").split()),
            "address": site_address_text(address),
        })

    for name in customers:
        clean = " ".join(str(name or "").split())
        if clean:
            add(clean, clean, "")
    for job in jobs or []:
        customer = " ".join(str(job.get("customer") or "").split())
        work = " ".join(str(job.get("job") or "").split())
        address = job.get("address") or ""
        if work and customer:
            add(f"{customer} · {work}", customer, work, address)
        elif work:
            add(work, "", work, address)
        elif customer:
            add(customer, customer, "", address)
    out.sort(key=lambda row: row["label"].casefold())
    return out


def _service_call_name(text: str) -> bool:
    """Bare service call, or the dated folder from default_work_slug (service-call-MMDD)."""
    folded = " ".join(str(text or "").split()).casefold()
    if not folded:
        return False
    if folded == "service call":
        return True
    if folded == "service-call" or folded.startswith("service-call-"):
        return True
    # Folder slugs like new-service-call-1008 (2026-10-19 Mileage list cleanup).
    import re

    return re.search(r"(?:^|-)service-call(?:-\d{3,4})?$", folded) is not None


def _service_call(rec: dict) -> bool:
    """A standalone service call does not get an estimate trip."""
    return _service_call_name(rec.get("work") or "") or _service_call_name(rec.get("job") or "")


def _job_names(rec: dict) -> list[str]:
    names: list[str] = []
    seen: set[str] = set()
    for key in ("work", "job", "job_key"):
        text = " ".join(str(rec.get(key) or "").split())
        folded = text.casefold()
        if text and folded not in seen:
            seen.add(folded)
            names.append(text)
    return names


def job_links_from_records(recs: list[dict]) -> list[dict]:
    """Jobs that can take an estimate trip.

 A lost estimate stays on the list. A lead stub and a service call do not.
 """
    out = []
    for rec in recs:
        if rec.get("lead_stub") or _service_call(rec):
            continue
        customer = " ".join(str(rec.get("customer_name") or rec.get("last_name") or "").split())
        names = _job_names(rec)
        work = names[0] if names else ""
        if customer or work:
            out.append({
                "customer": customer,
                "job": work,
                "address": site_address_text(rec.get("customer_address") or rec.get("address") or ""),
            })
    return out


def _gap_place(job_key: str) -> str:
    """Street part of a job folder: Sample_100-Example-St -> 100 Example St. Blank if none."""
    key = " ".join(str(job_key or "").split())
    if "_" not in key:
        return ""
    return " ".join(key.split("_", 1)[1].replace("-", " ").split())


def _gap_area(rec: dict, job_key: str) -> str:
    """Area folder under the job (kitchen, pent-roof). Only short folder-style names."""
    import re

    text = ""
    xlsx = rec.get("xlsx")
    if xlsx:
        try:
            parent = Path(xlsx).parent.parent
            if parent.parent.name != "jobs":
                text = parent.name
        except (TypeError, ValueError):
            text = ""
    else:
        text = " ".join(str(rec.get("work") or "").split())
    if not text or text.casefold() == job_key.casefold():
        return ""
    if len(text) > 40 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._-]*", text):
        return ""
    return text


# 2026-10-19 (Ed): the app is for 2026 work onward. Older job folders stay on
# disk but are left off the "Still need an estimate trip" list.
GAP_LIST_FIRST_YEAR = finance_year()


def _record_year(rec: dict) -> int | None:
    """Folder year of a saved estimate: the ``year`` field, else the year folder
 above ``jobs`` in its path. None when neither is a 4-digit year."""
    raw = str(rec.get("year") or "").strip()
    if len(raw) == 4 and raw.isdigit():
        return int(raw)
    xlsx = rec.get("xlsx")
    if xlsx:
        try:
            parts = Path(xlsx).parts
        except (TypeError, ValueError):
            parts = ()
        for i, part in enumerate(parts[:-1]):
            if part == "jobs" and i > 0:
                prev = parts[i - 1]
                if len(prev) == 4 and prev.isdigit():
                    return int(prev)
    return None


def jobs_missing_estimate_trip(
    records: list[dict] | None = None,
    trips: list[dict] | None = None,
) -> list[str]:
    """Jobs with no Estimate trip yet. Lost estimates are included. Service calls are not.

 A trip covers one customer and one job. This does not write a trip.
 """
    if records is None:
        records = []
        root = existing_books_root()
        if root is not None:
            try:
                import saved_estimates

                records = saved_estimates.list_estimates(root=root)
            except Exception:
                records = []
    if trips is None:
        try:
            trips = load_trips()
        except MileageLogError:
            trips = []
    covered: set[tuple[str, str]] = set()
    for trip in trips or []:
        # "estimate" is the purpose on trips brought in by the 2026 mileage import.
        if " ".join(str(trip.get("purpose") or "").split()).casefold() not in ("estimate trip", "estimate"):
            continue
        if str(trip.get("status") or "complete").casefold() == "void":
            continue
        job = " ".join(str(trip.get("job") or "").split()).casefold()
        who = " ".join(str(trip.get("customer") or "").split()).casefold()
        if job:
            covered.add((who, job))
    # One entry per job folder. The label is the customer plus the folder's
    # street (or area), never the job description, notes, or pricing text.
    groups: dict[tuple[str, str], dict] = {}
    order: list[tuple[str, str]] = []
    for rec in records or []:
        if rec.get("lead_stub") or _service_call(rec):
            continue
        rec_year = _record_year(rec)
        if rec_year is not None and rec_year < GAP_LIST_FIRST_YEAR:
            continue
        names = _job_names(rec)
        customer = " ".join(str(rec.get("customer_name") or rec.get("last_name") or "").split())
        job_key = " ".join(str(rec.get("job_key") or "").split())
        area = _gap_area(rec, job_key)
        if job_key:
            gkey = (str(rec.get("year") or ""), job_key.casefold())
        else:
            if not area:
                continue
            gkey = (customer.casefold(), area.casefold())
        group = groups.get(gkey)
        if group is None:
            group = groups[gkey] = {
                "customer": "", "job_key": job_key, "areas": [], "names": set(),
                "customers": set(), "lost": True,
            }
            order.append(gkey)
        if customer and not group["customer"]:
            group["customer"] = customer
        if customer:
            group["customers"].add(customer.casefold())
        if area and area.casefold() not in {a.casefold() for a in group["areas"]}:
            group["areas"].append(area)
        group["names"].update(name.casefold() for name in names)
        if str(rec.get("status") or "").casefold() != "lost":
            group["lost"] = False
    missing: list[str] = []
    seen: set[str] = set()
    for gkey in order:
        group = groups[gkey]
        job_key = group["job_key"]
        place = _gap_place(job_key)
        shown = place or ", ".join(group["areas"]) or job_key
        if not shown:
            continue
        match = set(group["names"]) | {shown.casefold(), job_key.casefold()}
        match |= {a.casefold() for a in group["areas"]}
        match.discard("")
        whos = group["customers"] or {""}
        if any((who, name) in covered for who in whos for name in match):
            continue
        # A trip saved with no customer still covers its own job folder.
        if job_key and ("", job_key.casefold()) in covered:
            continue
        customer = group["customer"]
        label = f"{customer} · {shown}" if customer else shown
        if group["lost"]:
            label = f"{label} (didn't get)"
        key = label.casefold()
        if key in seen:
            continue
        seen.add(key)
        missing.append(label)
    return missing


def existing_books_root() -> Path | None:
    """Books folder only if it is already there. Never creates it.

 Uses the same setting as the rest of the app (books_config.json, or the
 lab sandbox when this tree is the lab). A missing folder stays missing.
 """
    import job_books

    path, _source = job_books.resolved_books_root()
    if path is not None and path.is_dir():
        return path
    return None


def jobs_from_books(root: Path | None) -> list[dict]:
    if root is None or not root.is_dir():
        return []
    try:
        import saved_estimates
        recs = saved_estimates.list_estimates(root=root)
    except Exception:
        return []
    return job_links_from_records(recs)[:80]


def load_link_choices() -> tuple[list[dict], str]:
    """Customer names, plus saved jobs when the books folder is already there.

 A missing books folder is normal. A corrupt customer file is reported
 and does not block the mileage log.
 """
    names: list[str] = []
    note = ""
    try:
        import customer_store
        names = customer_store.names()
    except Exception as exc:
        if exc.__class__.__name__ == "CustomerStoreError":
            note = str(exc)
        names = []
    jobs: list[dict] = []
    try:
        jobs = jobs_from_books(existing_books_root())
    except Exception:
        jobs = []
    return link_choices(names, jobs), note


PLACES_UNREADABLE = (
    "Saved stops could not be read. The usual stops are shown. "
    "Trips already in the log were not changed."
)


# Saved stops, a job fill-in, and the review inbox. No map, no GPS, no import.
# A suggestion is not a trip. Approve is the only path that writes one.
SUGGESTION_LOOKBACK_DAYS = 60
_MAX_PLACES = 40
_MAX_SKIPPED = 500


def site_address_text(value: object) -> str:
    """One line for a job site. A long address is cut off. This does not look anything up.

 Same cleaning as Directions: prefer a "Job site:" line, drop email and
 phone-only lines, and strip long notes after an em dash.
 """
    try:
        import directions_link

        text = directions_link.normalize_address(value)
    except Exception:
        text = ""
    if not text:
        lines = []
        for line in str(value or "").replace("\r", "\n").split("\n"):
            clean = " ".join(line.split())
            if clean:
                lines.append(clean)
        text = ", ".join(lines)
    if len(text) > 160:
        text = text[:160].rstrip(" ,")
    return text


def _place_key(value: object) -> str:
    return " ".join(str(value or "").split()).casefold()


def _safe_miles(value: object) -> str:
    """One mile figure in tenths. Blank when the value is missing or not a distance."""
    try:
        number = _dec(value)
    except MileageLogError:
        return ""
    if number is None or number <= 0:
        return ""
    return f"{number:.1f}"


def _normalize_place_miles(value: object) -> dict[str, str]:
    """Miles remembered for a place or a whole route. A bad entry is dropped."""
    if not isinstance(value, dict):
        return {}
    out: dict[str, str] = {}
    for key, raw in value.items():
        text = " ".join(str(key or "").split()).casefold()
        if not text or len(text) > 400:
            continue
        miles = _safe_miles(raw)
        if not miles:
            continue
        out[text] = miles
        if len(out) >= 400:
            break
    return out


def _route_memory_key(points: list[str]) -> str:
    parts = [_place_key(point) for point in points]
    parts = [part for part in parts if part]
    return ">".join(parts)[:400]


def _default_place_vehicle(name: str, purpose: str) -> str:
    text = f"{name} {purpose}".casefold()
    if "dump" in text:
        return RAM_DUMP_ID
    return MAIN_TRUCK_ID


def _normalize_places(value: object) -> list[dict]:
    if not isinstance(value, list):
        raise MileageLogError("Saved places are unreadable and were not changed.")
    out: list[dict] = []
    seen: set[str] = set()
    for row in value:
        if not isinstance(row, dict):
            continue
        name = " ".join(str(row.get("name") or "").split())
        if not name:
            continue
        if len(name) > 80:
            name = name[:80].rstrip()
        place_id = " ".join(str(row.get("id") or "").split())
        if not place_id or place_id in seen:
            place_id = uuid.uuid4().hex[:12]
        seen.add(place_id)
        purpose = " ".join(str(row.get("purpose") or "").split()) or "Supply run"
        if len(purpose) > 240:
            purpose = purpose[:240].rstrip()
        vehicle = " ".join(str(row.get("vehicle") or "").split())
        if not vehicle:
            vehicle = _default_place_vehicle(name, purpose)
        out.append({
            "id": place_id,
            "name": name,
            "address": site_address_text(row.get("address") or ""),
            "vehicle": vehicle,
            "purpose": purpose,
            "miles": _safe_miles(row.get("miles")),
        })
        if len(out) > _MAX_PLACES:
            raise MileageLogError(f"A log can keep up to {_MAX_PLACES} saved places.")
    return out


def _normalize_skipped(value: object) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise MileageLogError("Skipped suggestions are unreadable and were not changed.")
    out: list[str] = []
    seen: set[str] = set()
    for item in value:
        text = " ".join(str(item or "").split())
        if not text or text in seen:
            continue
        if len(text) > 160:
            continue
        seen.add(text)
        out.append(text)
        if len(out) > _MAX_SKIPPED:
            break
    return out


def list_saved_places() -> list[dict]:
    return [dict(row) for row in _load().get("saved_places") or []]


def saved_places_warning() -> str:
    """Blank when saved stops loaded. A bad list falls back to the usual stops and does not block trips."""
    return str(_load().get("saved_places_warning") or "")


def get_saved_place(place_id: str) -> dict | None:
    key = str(place_id or "").strip()
    for row in list_saved_places():
        if row["id"] == key:
            return row
    return None


def _store_places(places: list[dict]) -> list[dict]:
    cleaned = _normalize_places(places)

    def change(state: dict) -> list[dict]:
        state["saved_places"] = cleaned
        return [dict(row) for row in cleaned]

    return _commit(change)


def add_saved_place(name: str, address: str = "", *, vehicle: str = "", purpose: str = "") -> dict:
    clean_name = _clean_text(name, 80)
    if not clean_name:
        raise MileageLogError("Name this place.")
    why = _clean_text(purpose, 240) or "Supply run"
    truck = " ".join(str(vehicle or "").split()) or _default_place_vehicle(clean_name, why)
    row = {
        "id": uuid.uuid4().hex[:12],
        "name": clean_name,
        "address": _clean_text(address, 160),
        "vehicle": truck,
        "purpose": why,
        "miles": "",
    }
    places = list_saved_places()
    if len(places) >= _MAX_PLACES:
        raise MileageLogError(f"A log can keep up to {_MAX_PLACES} saved places.")
    places.append(row)
    _store_places(places)
    return row


def update_saved_place(
    place_id: str,
    *,
    name: str | None = None,
    address: str | None = None,
    vehicle: str | None = None,
    purpose: str | None = None,
) -> dict:
    key = str(place_id or "").strip()
    places = list_saved_places()
    found = None
    for row in places:
        if row["id"] == key:
            found = row
            break
    if found is None:
        raise MileageLogError("That place is not saved.")
    if name is not None:
        found["name"] = _clean_text(name, 80)
        if not found["name"]:
            raise MileageLogError("Name this place.")
    if address is not None:
        new_address = _clean_text(address, 160)
        if _place_key(new_address) != _place_key(found.get("address")):
            found["miles"] = ""
        found["address"] = new_address
    if purpose is not None:
        found["purpose"] = _clean_text(purpose, 240) or "Supply run"
    if vehicle is not None:
        found["vehicle"] = " ".join(str(vehicle or "").split()) or _default_place_vehicle(
            found["name"], found["purpose"]
        )
    _store_places(places)
    return dict(found)


def remove_saved_place(place_id: str) -> None:
    key = str(place_id or "").strip()
    places = list_saved_places()
    kept = [row for row in places if row["id"] != key]
    if len(kept) == len(places):
        raise MileageLogError("That place is not saved.")
    _store_places(kept)


def _round_flag(value: object) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().casefold() in {"1", "true", "yes", "y"}


def _stored_one_way(row: dict) -> str:
    """One-way miles on a finished trip. A round trip with no one-way figure is split in half."""
    one = str(row.get("one_way_miles") or "").strip()
    if one:
        return one
    if _round_flag(row.get("round_trip")):
        return _half_miles(row.get("miles"))
    return str(row.get("miles") or "").strip()


def _half_miles(value: object) -> str:
    """Half of a counted round trip, in tenths. Blank when the miles cannot be split."""
    try:
        counted = _dec(value)
    except MileageLogError:
        return ""
    if counted is None or counted <= 0:
        return ""
    half = (counted / 2).quantize(_TENTH, rounding=ROUND_HALF_UP)
    if half <= 0:
        return ""
    return f"{half:.1f}"


def last_one_way_miles(address: object, trips: list | None = None) -> str:
    """One-way miles from the newest finished trip that ended at this address. Blank if none.

 No map. A saved one-way figure is used as-is. An older round trip that only
 stored the counted miles is split in half. If that split cannot be made, the
 miles stay blank instead of copying the counted total.
 """
    cleaned = site_address_text(address) or " ".join(str(address or "").split())
    want = _place_key(cleaned)
    if not want:
        return ""
    rows = list(load_trips() if trips is None else trips)
    rows.sort(key=lambda row: (str(row.get("date") or ""), str(row.get("id") or "")))
    found = ""
    for row in rows:
        if str(row.get("status") or "") != "complete":
            continue
        end = site_address_text(row.get("end_location") or "") or row.get("end_location")
        if _place_key(end) != want:
            continue
        found = _stored_one_way(row)
    return found


def known_one_way(address: object, trips: list | None = None, *, places: list | None = None) -> str:
    """Miles already saved for this place, then the last trip there. Nothing is written."""
    cleaned = site_address_text(address) or " ".join(str(address or "").split())
    want = _place_key(cleaned)
    if not want:
        return ""
    rows = places
    saved = None
    if rows is None:
        state = _load()
        rows = state.get("saved_places") or []
        saved = state.get("place_miles") or {}
    for row in rows or []:
        place_addr = site_address_text(row.get("address") or "") or row.get("address")
        if _place_key(place_addr) == want:
            miles = _safe_miles(row.get("miles"))
            if miles:
                return miles
    if saved is None:
        saved = _load().get("place_miles") or {}
    remembered = _safe_miles((saved or {}).get(want))
    if remembered:
        return remembered
    return last_one_way_miles(address, trips)


def known_route_miles(points: list[str]) -> str:
    """The whole drive, remembered for this order of stops. Nothing is written.

 The key keeps the stop order. The reverse order is a different route.
 """
    key = _route_memory_key(points)
    if not key or ">" not in key:
        return ""
    saved = _load().get("place_miles") or {}
    return _safe_miles(saved.get(key))


def _trip_end_text(value: object) -> str:
    return site_address_text(value or "") or str(value or "")


def _last_matching_leg(start: object, end: object, trips: list | None = None) -> str:
    """One-way miles on the newest finished trip with this From and this To.

 Extra stops make it a different drive. Open and archived trips do not count.
 """
    want_start = _place_key(_trip_end_text(start))
    want_end = _place_key(_trip_end_text(end))
    if not want_start or not want_end or want_start == want_end:
        return ""
    rows = list(load_trips() if trips is None else trips)
    rows.sort(key=lambda row: (str(row.get("date") or ""), str(row.get("id") or "")))
    found = ""
    matched = False
    for row in rows:
        if str(row.get("status") or "") != "complete":
            continue
        if row.get("stops"):
            continue
        if _place_key(_trip_end_text(row.get("start_location"))) != want_start:
            continue
        if _place_key(_trip_end_text(row.get("end_location"))) != want_end:
            continue
        matched = True
        found = _stored_one_way(row)
    return found if matched else ""


def known_leg_miles(start: object, end: object, trips: list | None = None) -> str:
    """One-way miles already saved for this From and this To. Nothing is written.

 A remembered route for this order of stops wins (known_route_miles).
 Otherwise the newest finished trip with the same start and the same end.
 A trip that only ended at To does not count. Saved routes keep their
 direction, so the reverse leg is not a match.
 """
    origin = " ".join(str(start or "").split())
    dest = " ".join(str(end or "").split())
    if not origin or not dest or _place_key(origin) == _place_key(dest):
        return ""
    remembered = known_route_miles([origin, dest])
    if remembered:
        return remembered
    return _last_matching_leg(origin, dest, trips)


def _remember_in_state(
    state: dict,
    address: str,
    miles: object,
    *,
    place_id: str = "",
    route_key: str = "",
) -> None:
    text = _safe_miles(miles)
    if not text:
        return
    book = _normalize_place_miles(state.get("place_miles"))
    if route_key:
        book[route_key[:400]] = text
        state["place_miles"] = book
        return
    key = _place_key(address)
    if not key:
        return
    book[key] = text
    state["place_miles"] = book
    pid = str(place_id or "").strip()
    places = []
    for row in state.get("saved_places") or []:
        copied = dict(row)
        if pid and copied.get("id") == pid:
            copied["miles"] = text
        elif not pid and _place_key(copied.get("address")) == key:
            copied["miles"] = text
        places.append(copied)
    if places:
        state["saved_places"] = places


def _remember_place_miles(
    address: str,
    miles: object,
    *,
    place_id: str = "",
    route_key: str = "",
) -> None:
    """Save miles for a place after a trip is logged. Skip does not call this."""
    if not _safe_miles(miles):
        return

    def change(state: dict) -> None:
        _remember_in_state(
            state, address, miles, place_id=place_id, route_key=route_key
        )

    _commit(change)


def truck_line(vehicle: str = "") -> str:
    """The truck that is actually selected. A blank id uses the main truck."""
    state = _load()
    text = " ".join(str(vehicle or "").split())
    match = _find_vehicle(state, text) if text else _find_vehicle(state, _main_id(state))
    if match is None:
        return "Truck: none selected."
    name = str(match.get("name") or "Truck")
    if match.get("retired"):
        return f"Truck: {name}, archived."
    if match.get("method") == "actual":
        return f"Truck: {name}. Actual cost, not the IRS rate."
    if match.get("main"):
        return f"Truck: {name}."
    return f"Truck: {name}."


def fill_job_trip(choice: dict | None, *, trips: list | None = None, home: str | None = None) -> dict:
    """Home, the job site, and miles from the last trip to that address. Nothing is written."""
    picked = choice or {}
    address = site_address_text(picked.get("address") or "")
    start = home_base() if home is None else site_address_text(home)
    rows = load_trips() if trips is None else trips
    return {
        "start_location": start,
        "end_location": address,
        "one_way_miles": known_one_way(address, rows) if address else "",
        "job": " ".join(str(picked.get("job") or "").split()),
        "customer": " ".join(str(picked.get("customer") or "").split()),
        "purpose": "Job-site day",
        "vehicle": MAIN_TRUCK_ID,
    }


def _require_home(home: str | None = None) -> str:
    start = home_base() if home is None else site_address_text(home)
    if not start:
        raise MileageLogError("Set home first. The trip starts there.")
    return start


def log_saved_place(
    place_id: str,
    *,
    date_value: object = "",
    miles: object = None,
    round_trip: bool = True,
    vehicle: str = "",
    home: str | None = None,
) -> dict:
    """Log a finished trip to a saved place. Miles are one way unless the toggle is off.

 A blank address does not log. Miles come from what you type, or the last trip there.
 """
    place = get_saved_place(place_id)
    if place is None:
        raise MileageLogError("That place is not saved.")
    if not place.get("address"):
        raise MileageLogError("Add the address for this place first.")
    start = _require_home(home)
    typed = miles if str(miles or "").strip() else known_one_way(place["address"])
    if not str(typed or "").strip():
        raise MileageLogError("Enter the miles. No earlier trip to this place.")
    saved = save_trip(
        date_value=date_value or date.today().isoformat(),
        start_location=start,
        end_location=place["address"],
        purpose=place.get("purpose") or "Supply run",
        miles=typed,
        round_trip=bool(round_trip),
        vehicle=vehicle or place.get("vehicle") or "",
    )
    _remember_place_miles(place["address"], saved.get("one_way_miles"), place_id=place["id"])
    return saved


def log_job_trip(
    choice: dict | None,
    *,
    date_value: object = "",
    miles: object = None,
    round_trip: bool = True,
    vehicle: str = "",
    home: str | None = None,
) -> dict:
    """One finished trip from home to the job site. Nothing is looked up on a map."""
    start = _require_home(home)
    fill = fill_job_trip(choice, home=start)
    if not fill["end_location"]:
        raise MileageLogError("This job has no street address.")
    if not fill["job"] and not fill["customer"]:
        raise MileageLogError("Pick a job.")
    typed = miles if str(miles or "").strip() else fill["one_way_miles"]
    if not str(typed or "").strip():
        raise MileageLogError("Enter the miles. No earlier trip to this address.")
    saved = save_trip(
        date_value=date_value or date.today().isoformat(),
        start_location=start,
        end_location=fill["end_location"],
        purpose=fill["purpose"],
        job=fill["job"],
        customer=fill["customer"],
        miles=typed,
        round_trip=bool(round_trip),
        vehicle=vehicle or fill["vehicle"],
    )
    _remember_place_miles(fill["end_location"], saved.get("one_way_miles"))
    return saved


def rate_caption(when: object, vehicle: str = "") -> str:
    """The saved IRS rate for that date. Actual-cost trucks do not use it. No rate is invented."""
    state = _load()
    text = " ".join(str(vehicle or "").split())
    match = _find_vehicle(state, text) if text else _find_vehicle(state, _main_id(state))
    if match and match.get("method") == "actual":
        name = match.get("name") or "This truck"
        return f"{name} uses actual cost. The IRS rate is not applied to this trip."
    rate = filled_rate(when)
    if not rate:
        return "No IRS rate is saved for this date."
    return f"IRS rate for this date: ${rate} per mile."


def _suggestion_id(rec: dict, day_iso: str) -> str:
    job_key = " ".join(str(rec.get("job_key") or "").split())
    if job_key:
        head = job_key
    else:
        customer = " ".join(str(rec.get("customer_name") or rec.get("last_name") or "").split())
        names = _job_names(rec)
        work = names[0] if names else ""
        head = f"{customer}/{work}" if work else customer
    return f"{head}|{day_iso}"


def _job_day_logged(trips: list, *, day: str, job: str, customer: str) -> bool:
    job_key = _place_key(job)
    who = _place_key(customer)
    for row in trips:
        if str(row.get("status") or "") != "complete":
            continue
        if str(row.get("date") or "")[:10] != day:
            continue
        if _place_key(row.get("job")) != job_key:
            continue
        if who and _place_key(row.get("customer")) != who:
            continue
        return True
    return False


def scheduled_trip_suggestions(
    records: list | None = None,
    *,
    today: date | None = None,
    trips: list | None = None,
    skipped: list | None = None,
    home: str | None = None,
    expenses: list | None = None,
) -> list[dict]:
    """Suggested drives through today. This does not write a trip and does not look up miles.

 Won and closed plans are job-site days. Open plans are estimate visits.
 A packet drop day is one route. Supply and dump lines are included only
 when the caller passes them. A dump line uses the dump place and the
 Second truck. Miles come from the saved place. Days more than 60 days ago,
 future days, lost jobs, and service calls are left out. A skipped id
 stays out. A day that already has a finished trip stays out.
 """
    import saved_estimates

    clock = today or date.today()
    if not isinstance(clock, date):
        raise MileageLogError("That suggestion date is not a day.")
    need_state = trips is None or skipped is None or home is None
    state = _load() if need_state else {}
    rows = list(load_trips() if trips is None else trips)
    skipped_ids = set(_normalize_skipped(
        state.get("skipped_suggestions") if skipped is None else skipped
    ))
    start = home_base() if home is None else site_address_text(home)
    window_start = clock - timedelta(days=SUGGESTION_LOOKBACK_DAYS)
    places = list_saved_places()
    found: dict[str, dict] = {}
    order: list[str] = []

    def _add(sid: str, row: dict) -> None:
        if not sid or sid in skipped_ids or sid in found:
            return
        found[sid] = row
        order.append(sid)

    for rec in records or []:
        if not isinstance(rec, dict):
            continue
        if rec.get("lead_stub") or _service_call(rec):
            continue
        status = saved_estimates.normalize_status(rec.get("status"))
        if status == "lost":
            continue
        customer = " ".join(str(rec.get("customer_name") or rec.get("last_name") or "").split())
        names = _job_names(rec)
        work = names[0] if names else ""
        address = site_address_text(rec.get("customer_address") or rec.get("address") or "")
        job_key = " ".join(str(rec.get("job_key") or "").split())
        drop_day = _drop_on(rec)
        drop_iso = drop_day.isoformat() if drop_day else ""
        chosen: dict[date, str] = {}
        for day in saved_estimates.planned_dates(rec.get("start_on"), rec.get("est_days")):
            if day < window_start or day > clock or day in chosen:
                continue
            if status in {"won", "closed"}:
                chosen[day] = "job"
            elif drop_iso and day.isoformat() == drop_iso:
                continue
            else:
                chosen[day] = "estimate"
        for day in _work_dates(rec):
            if day < window_start or day > clock:
                continue
            chosen[day] = "job"
        for day, kind in chosen.items():
            day_iso = day.isoformat()
            sid = _suggestion_id(rec, day_iso)
            if sid in skipped_ids or sid in found:
                continue
            if _job_day_logged(rows, day=day_iso, job=work, customer=customer):
                continue
            label_job = work or job_key
            if customer and label_job:
                label = f"{customer} · {label_job}"
            else:
                label = customer or label_job or sid
            purpose = "Job-site day" if kind == "job" else "Estimate trip"
            _add(sid, {
                "id": sid,
                "date": day_iso,
                "customer": customer,
                "job": work,
                "job_key": job_key,
                "start_location": start,
                "end_location": address,
                "stops": [],
                "one_way_miles": known_one_way(address, rows, places=places) if address else "",
                "purpose": purpose,
                "vehicle": MAIN_TRUCK_ID,
                "round_trip": True,
                "miles_are_total": False,
                "place_id": "",
                "label": label,
            })

    drops: dict[str, list[dict]] = {}
    for rec in records or []:
        if not isinstance(rec, dict):
            continue
        if rec.get("lead_stub") or _service_call(rec):
            continue
        if saved_estimates.normalize_status(rec.get("status")) == "lost":
            continue
        day = _drop_on(rec)
        if day is None or day < window_start or day > clock:
            continue
        address = site_address_text(rec.get("customer_address") or rec.get("address") or "")
        if not address:
            continue
        drops.setdefault(day.isoformat(), []).append(rec)
    for day_iso, group in drops.items():
        sid = f"packet-drops|{day_iso}"
        if sid in skipped_ids or sid in found:
            continue
        stops = []
        seen_stops: set[str] = set()
        names = []
        for rec in group:
            address = site_address_text(rec.get("customer_address") or rec.get("address") or "")
            key = _place_key(address)
            if not key or key in seen_stops or key == _place_key(start):
                continue
            seen_stops.add(key)
            stops.append(address)
            who = " ".join(str(rec.get("customer_name") or rec.get("last_name") or "").split())
            if who and who not in names:
                names.append(who)
        if not stops:
            continue
        if len(stops) == 1:
            end = stops[0]
            middle: list[str] = []
            route_flag = True
            total_flag = False
            points = [start, end]
        else:
            end = start or stops[-1]
            middle = stops
            route_flag = False
            total_flag = True
            points = [start, *middle, end]
        if _route_logged(rows, day=day_iso, end=end, stops=middle, purpose="Estimate trip"):
            continue
        who = ", ".join(names)
        label = f"Packet drop · {who}" if who else "Packet drop"
        remembered = known_route_miles(points) if total_flag else known_one_way(end, rows, places=places)
        _add(sid, {
            "id": sid,
            "date": day_iso,
            "customer": who,
            "job": "",
            "job_key": "",
            "start_location": start,
            "end_location": end,
            "stops": middle,
            "one_way_miles": remembered,
            "purpose": "Estimate trip",
            "vehicle": MAIN_TRUCK_ID,
            "round_trip": route_flag,
            "miles_are_total": total_flag,
            "place_id": "",
            "label": label,
        })

    for row in expenses or []:
        if not isinstance(row, dict):
            continue
        place_id = _supply_place_id(row)
        if not place_id:
            continue
        day = _supply_day(row)
        if day is None or day < window_start or day > clock:
            continue
        day_iso = day.isoformat()
        sid = f"supply-run|{place_id}|{day_iso}"
        if sid in skipped_ids or sid in found:
            continue
        place = next((item for item in places if item.get("id") == place_id), None)
        if place is None:
            continue
        address = site_address_text(place.get("address") or "")
        purpose = str(place.get("purpose") or "Supply run")
        if address and _supply_logged(rows, day=day_iso, address=address, purpose=purpose):
            continue
        name = str(place.get("name") or purpose)
        _add(sid, {
            "id": sid,
            "date": day_iso,
            "customer": "",
            "job": "",
            "job_key": "",
            "start_location": start,
            "end_location": address,
            "stops": [],
            "one_way_miles": known_one_way(address, rows, places=places) if address else "",
            "purpose": purpose,
            "vehicle": place.get("vehicle") or MAIN_TRUCK_ID,
            "round_trip": True,
            "miles_are_total": False,
            "place_id": place_id,
            "label": name,
        })

    order.sort(key=lambda sid: (found[sid]["date"], found[sid]["label"].casefold(), found[sid]["id"]))
    return [found[sid] for sid in order]


def _drop_on(rec: dict):
    import saved_estimates

    raw = rec.get("drop_on")
    snap = rec.get("snapshot")
    if not raw and isinstance(snap, dict):
        raw = snap.get("drop_on")
    return saved_estimates.parse_follow_up_on(raw)


def _work_dates(rec: dict) -> list[date]:
    import saved_estimates

    found: list[date] = []
    seen: set[date] = set()
    raw_lists = [rec.get("work_dates")]
    snap = rec.get("snapshot")
    if isinstance(snap, dict):
        raw_lists.append(snap.get("work_dates"))
    for raw in raw_lists:
        if not isinstance(raw, list):
            continue
        for value in raw:
            parsed = saved_estimates.parse_follow_up_on(value)
            if parsed is not None and parsed not in seen:
                seen.add(parsed)
                found.append(parsed)
    if rec.get("xlsx"):
        try:
            for parsed in saved_estimates._crew_work_dates(rec):
                if parsed not in seen:
                    seen.add(parsed)
                    found.append(parsed)
        except Exception:
            pass
    return found


def _route_logged(trips: list, *, day: str, end: str, stops: list, purpose: str) -> bool:
    want_end = _place_key(end)
    want_stops = tuple(_place_key(stop) for stop in stops)
    why = _place_key(purpose)
    for row in trips:
        if str(row.get("status") or "") != "complete":
            continue
        if str(row.get("date") or "")[:10] != day:
            continue
        if _place_key(row.get("purpose")) != why:
            continue
        if _place_key(row.get("end_location")) != want_end:
            continue
        got = tuple(_place_key(stop) for stop in (row.get("stops") or []))
        if got == want_stops:
            return True
    return False


def _supply_place_id(row: dict) -> str:
    hay = " ".join(
        str(row.get(key) or "") for key in ("description", "memo", "account")
    ).casefold()
    if "home depot" in hay:
        return "hd-4103"
    if "sherwin" in hay:
        return "sw-near-hd-4103"
    if "dump" in hay:
        return "dump"
    return ""


def _supply_day(row: dict):
    import saved_estimates

    return saved_estimates.parse_follow_up_on(row.get("date"))


def _supply_logged(trips: list, *, day: str, address: str, purpose: str = "Supply run") -> bool:
    want = _place_key(address)
    why = _place_key(purpose)
    if not want:
        return False
    for row in trips:
        if str(row.get("status") or "") != "complete":
            continue
        if str(row.get("date") or "")[:10] != day:
            continue
        if why and _place_key(row.get("purpose")) != why:
            continue
        if _place_key(row.get("end_location")) == want:
            return True
    return False


def receipt_supply_lines(root: Path | None = None) -> list[dict]:
    """Home Depot, Sherwin-Williams, and dump receipts. Read only.

 Posted receipts count. The files are not changed. Any other receipt
 is left out. These rows use the same suggestion list as the book lines.
 """
    folder = root if root is not None else existing_books_root()
    if folder is None or not Path(folder).is_dir():
        return []
    try:
        import receipt_capture
    except ImportError:
        return []
    out: list[dict] = []
    for path in receipt_capture._receipt_json_files(Path(folder)):
        rec = receipt_capture._read_record(path, include_posted=True)
        if not isinstance(rec, dict):
            continue
        bits = [str(rec.get("store") or "")]
        for line in rec.get("lines") or []:
            if not isinstance(line, dict):
                continue
            bits.append(str(line.get("description") or ""))
            bits.append(str(line.get("store") or ""))
        desc = " ".join(bit for bit in bits if bit.strip())
        row = {
            "date": str(rec.get("date") or "")[:10],
            "description": desc,
            "memo": "",
            "account": "",
        }
        if not _supply_place_id(row):
            continue
        out.append(row)
    return out


def _inbox_expense_lines(expenses: list | None, root: Path | None = None) -> list[dict]:
    """Book lines plus receipt lines. A caller-supplied list is used as given."""
    if expenses is not None:
        return list(expenses)
    lines: list[dict] = []
    try:
        lines.extend(supply_expenses_from_books(root))
    except Exception:
        pass
    try:
        lines.extend(receipt_supply_lines(root))
    except Exception:
        pass
    return lines


def supply_expenses_from_books(root: Path | None = None) -> list[dict]:
    """Home Depot and Sherwin-Williams lines from a book copy.

 The source file is not written. The current-year book is copied and the
 copy is the file that is read. SQLite and XML both work. A book with no
 transactions is skipped. When the current-year book is there, a backup
 is not used. No readable book returns an empty list.
 """
    folder = root if root is not None else existing_books_root()
    if folder is None or not Path(folder).is_dir():
        return []
    import year_end_tax

    for path in _book_candidates(Path(folder)):
        live = year_end_tax.is_live_gnucash_path(path)
        splits = _read_book_copy(path)
        if splits is None:
            if live:
                return []
            continue
        out = []
        for row in splits:
            if not isinstance(row, dict):
                continue
            if not _supply_place_id(row):
                continue
            out.append({
                "date": str(row.get("date") or "")[:10],
                "description": str(row.get("description") or ""),
                "memo": str(row.get("memo") or ""),
                "account": str(row.get("account") or ""),
            })
        return out
    return []


def _book_year(path: Path) -> int:
    import year_end_tax

    if not year_end_tax.is_live_gnucash_path(path):
        return -1
    try:
        return int(path.stem.split("-", 1)[1])
    except (IndexError, ValueError):
        return -1


def _book_candidates(root: Path) -> list[Path]:
    """GnuCash files under the books folder. Job folders are not walked.

 The newest current-year book under _SYSTEM/gnucash comes first, then the
 same name in the books folder. Other files are backups.
 """
    found: list[Path] = []
    skip = {"jobs", "estimates", "photos", "site", "__pycache__"}
    try:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [
                name for name in dirnames
                if name not in skip and not name.startswith(".")
            ]
            for name in filenames:
                low = name.casefold()
                if low.endswith(".gnucash") or low.endswith(".gnucash.xml"):
                    found.append(Path(dirpath) / name)
                if len(found) >= 24:
                    break
            if len(found) >= 24:
                break
    except OSError:
        return []

    def rank(path: Path) -> tuple:
        parts = [part.casefold() for part in path.parts]
        in_system = "_system" in parts and "gnucash" in parts
        year = _book_year(path)
        if year >= 0 and in_system:
            group = 0
        elif year >= 0:
            group = 1
        else:
            group = 2
        return (group, -year, path.name.casefold())

    found.sort(key=rank)
    return found


def _read_book_copy(path: Path) -> list[dict] | None:
    """Copy one book and parse the copy. None when this file cannot be read.

 The source is not opened under the live TRT-YYYY.gnucash name. SQLite
 is read from the copy, read-only. An empty file and a book with no
 transactions are skipped. Nothing is written back to the source.
 """
    import year_end_tax

    source = Path(path)
    if not source.is_file():
        return None
    try:
        if source.stat().st_size == 0:
            return None
        before = year_end_tax._fingerprint(source)
    except OSError:
        return None
    try:
        splits = year_end_tax.read_gnucash_xml_copy(source)
    except Exception:
        return None
    try:
        if year_end_tax._fingerprint(source) != before:
            return None
    except OSError:
        return None
    if not splits:
        return None
    return splits


def load_scheduled_suggestions(*, today: date | None = None) -> list[dict]:
    """Suggestions from the books folder, when that folder is already there.

 Supply and dump lines come from a copy of a GnuCash file and from
 receipt drafts in that folder. Nothing is written to the book, the
 receipts, or the mileage log.
 """
    records: list = []
    root = existing_books_root()
    if root is not None:
        try:
            import saved_estimates

            records = saved_estimates.list_estimates(root=root)
        except Exception:
            records = []
    try:
        return scheduled_trip_suggestions(
            records, today=today, expenses=_inbox_expense_lines(None, root)
        )
    except MileageLogError:
        return []


def skip_suggestion(suggestion_id: str) -> None:
    """Hide one suggested day. This does not write a trip."""
    text = " ".join(str(suggestion_id or "").split())
    if not text:
        raise MileageLogError("That suggestion is not in the inbox.")
    if len(text) > 160:
        raise MileageLogError("That suggestion is not in the inbox.")

    def change(state: dict) -> None:
        skipped = _normalize_skipped(state.get("skipped_suggestions"))
        if text not in skipped:
            skipped.append(text)
        state["skipped_suggestions"] = skipped

    _commit(change)


def _clear_skipped(state: dict, suggestion_id: str) -> None:
    text = " ".join(str(suggestion_id or "").split())
    state["skipped_suggestions"] = [
        item for item in _normalize_skipped(state.get("skipped_suggestions")) if item != text
    ]


def _record_for_suggestion(records: list, suggestion_id: str) -> tuple[dict, str]:
    import saved_estimates

    text = " ".join(str(suggestion_id or "").split())
    if "|" not in text:
        raise MileageLogError("That suggestion is not in the inbox.")
    day = text.rsplit("|", 1)[1]
    try:
        date.fromisoformat(day)
    except ValueError as exc:
        raise MileageLogError("That suggestion is not in the inbox.") from exc
    matches = [rec for rec in records or [] if isinstance(rec, dict) and _suggestion_id(rec, day) == text]
    if not matches:
        raise MileageLogError("That suggestion is not in the inbox.")
    for rec in matches:
        if rec.get("lead_stub") or _service_call(rec):
            continue
        if saved_estimates.normalize_status(rec.get("status")) == "lost":
            continue
        planned = {item.isoformat() for item in saved_estimates.planned_dates(rec.get("start_on"), rec.get("est_days"))}
        worked = {item.isoformat() for item in _work_dates(rec)}
        if day in planned or day in worked:
            return rec, day
    raise MileageLogError("That day is not on the schedule.")


def _visit_purpose(rec: dict, day: str) -> str:
    import saved_estimates

    if day in {item.isoformat() for item in _work_dates(rec)}:
        return "Job-site day"
    status = saved_estimates.normalize_status(rec.get("status"))
    if status == "open":
        return "Estimate trip"
    return "Job-site day"


def approve_suggestion(
    suggestion_id: str,
    records: list,
    *,
    miles: object = None,
    round_trip: bool = True,
    vehicle: str = "",
    home: str | None = None,
    expenses: list | None = None,
) -> dict:
    """Write one business trip for a suggestion. Skip does not call this."""
    text = " ".join(str(suggestion_id or "").split())
    if text.startswith("supply-run|"):
        return _approve_supply(
            text,
            miles=miles,
            round_trip=round_trip,
            vehicle=vehicle,
            home=home,
            expenses=expenses,
        )
    if text.startswith("packet-drops|"):
        return _approve_drops(
            text,
            records,
            miles=miles,
            round_trip=round_trip,
            vehicle=vehicle,
            home=home,
        )
    rec, day = _record_for_suggestion(records, text)
    start = _require_home(home)
    customer = " ".join(str(rec.get("customer_name") or rec.get("last_name") or "").split())
    names = _job_names(rec)
    work = names[0] if names else ""
    address = site_address_text(rec.get("customer_address") or rec.get("address") or "")
    if not address:
        raise MileageLogError("This job has no street address.")
    if _job_day_logged(load_trips(), day=day, job=work, customer=customer):
        raise MileageLogError("That day is already in the log.")
    purpose = _visit_purpose(rec, day)
    typed = miles if str(miles or "").strip() else known_one_way(address)
    if not str(typed or "").strip():
        raise MileageLogError("Enter the miles. No earlier trip to this address.")
    saved = save_trip(
        date_value=day,
        start_location=start,
        end_location=address,
        purpose=purpose,
        job=work,
        customer=customer,
        miles=typed,
        round_trip=bool(round_trip),
        vehicle=vehicle or MAIN_TRUCK_ID,
    )

    def change(state: dict) -> None:
        _clear_skipped(state, text)
        _remember_in_state(state, address, saved.get("one_way_miles"))

    _commit(change)
    return saved


def _approve_supply(
    suggestion_id: str,
    *,
    miles: object,
    round_trip: bool,
    vehicle: str,
    home: str | None,
    expenses: list | None,
) -> dict:
    parts = suggestion_id.split("|")
    if len(parts) != 3:
        raise MileageLogError("That suggestion is not in the inbox.")
    _prefix, place_id, day = parts
    try:
        date.fromisoformat(day)
    except ValueError as exc:
        raise MileageLogError("That suggestion is not in the inbox.") from exc
    place = get_saved_place(place_id)
    if place is None:
        raise MileageLogError("That suggestion is not in the inbox.")
    address = site_address_text(place.get("address") or "")
    if not address:
        raise MileageLogError("Add the address for this place first.")
    purpose = str(place.get("purpose") or "Supply run")
    lines = _inbox_expense_lines(expenses)
    matched = False
    for row in lines:
        if _supply_place_id(row) != place_id:
            continue
        got = _supply_day(row)
        if got is not None and got.isoformat() == day:
            matched = True
            break
    if not matched:
        raise MileageLogError("That suggestion is not in the inbox.")
    if _supply_logged(load_trips(), day=day, address=address, purpose=purpose):
        raise MileageLogError("That day is already in the log.")
    start = _require_home(home)
    typed = miles if str(miles or "").strip() else known_one_way(address)
    if not str(typed or "").strip():
        raise MileageLogError("Enter the miles. No earlier trip to this place.")
    saved = save_trip(
        date_value=day,
        start_location=start,
        end_location=address,
        purpose=purpose,
        miles=typed,
        round_trip=bool(round_trip),
        vehicle=vehicle or place.get("vehicle") or MAIN_TRUCK_ID,
    )

    def change(state: dict) -> None:
        _clear_skipped(state, suggestion_id)
        _remember_in_state(
            state, address, saved.get("one_way_miles"), place_id=place_id
        )

    _commit(change)
    return saved


def _drops_for_day(records: list, day: str) -> list[dict]:
    import saved_estimates

    group = []
    for rec in records or []:
        if not isinstance(rec, dict):
            continue
        if rec.get("lead_stub") or _service_call(rec):
            continue
        if saved_estimates.normalize_status(rec.get("status")) == "lost":
            continue
        got = _drop_on(rec)
        if got is None or got.isoformat() != day:
            continue
        address = site_address_text(rec.get("customer_address") or rec.get("address") or "")
        if address:
            group.append(rec)
    return group


def _approve_drops(
    suggestion_id: str,
    records: list,
    *,
    miles: object,
    round_trip: bool,
    vehicle: str,
    home: str | None,
) -> dict:
    day = suggestion_id.split("|", 1)[1] if "|" in suggestion_id else ""
    try:
        date.fromisoformat(day)
    except ValueError as exc:
        raise MileageLogError("That suggestion is not in the inbox.") from exc
    group = _drops_for_day(records, day)
    if not group:
        raise MileageLogError("That suggestion is not in the inbox.")
    start = _require_home(home)
    stops = []
    seen: set[str] = set()
    customers = []
    for rec in group:
        address = site_address_text(rec.get("customer_address") or rec.get("address") or "")
        key = _place_key(address)
        if not key or key in seen or key == _place_key(start):
            continue
        seen.add(key)
        stops.append(address)
        who = " ".join(str(rec.get("customer_name") or rec.get("last_name") or "").split())
        if who and who not in customers:
            customers.append(who)
    if not stops:
        raise MileageLogError("This job has no street address.")
    if len(stops) == 1:
        end = stops[0]
        middle: list[str] = []
        flag = bool(round_trip)
        points = [start, end]
        route_key = ""
        remembered = known_one_way(end)
    else:
        end = start
        middle = stops
        flag = False
        points = [start, *middle, end]
        route_key = _route_memory_key(points)
        remembered = known_route_miles(points)
    if _route_logged(load_trips(), day=day, end=end, stops=middle, purpose="Estimate trip"):
        raise MileageLogError("That day is already in the log.")
    typed = miles if str(miles or "").strip() else remembered
    if not str(typed or "").strip():
        raise MileageLogError("Enter the miles. No earlier trip to this address.")
    saved = save_trip(
        date_value=day,
        start_location=start,
        end_location=end,
        stops=middle,
        purpose="Estimate trip",
        customer=", ".join(customers),
        miles=typed,
        round_trip=flag,
        vehicle=vehicle or MAIN_TRUCK_ID,
    )

    def change(state: dict) -> None:
        _clear_skipped(state, suggestion_id)
        if route_key:
            _remember_in_state(state, "", saved.get("miles"), route_key=route_key)
        else:
            _remember_in_state(state, end, saved.get("one_way_miles"))

    _commit(change)
    return saved


def lookup_enabled() -> bool:
    """True only when TRT_MILEAGE_LOOKUP is on. The switch defaults to off."""
    import env_switch

    return env_switch.on("TRT_MILEAGE_LOOKUP")


# round 16 (e): a lookup miss names the box and says what to do.
LOOKUP_MISS_FROM = "Couldn\u2019t find the From address. Add the street, city and ZIP, or type the miles."
LOOKUP_MISS_TO = "Couldn\u2019t find the To address. Add the street, city and ZIP, or type the miles."


def suggest_one_way_miles(
    origin: object,
    destination: object,
    *,
    enabled: bool | None = None,
) -> dict:
    """One-way OSM miles. Nothing is written.

 Returns ``{"miles": "12.3", "error": ""}`` on success, or blank miles
 plus a one-line ``error``. Desk lookup leaves ``enabled`` unset, so the
 TRT_MILEAGE_LOOKUP switch applies. The phone Suggest fallback passes
 ``enabled=True`` after saved miles miss. Never doubles for a round trip.
 """
    if enabled is None:
        enabled = lookup_enabled()
    if not enabled:
        return {"miles": "", "error": "Mileage lookup is off."}
    start = site_address_text(origin)
    end = site_address_text(destination)
    if not start or not end:
        return {"miles": "", "error": "Add From and To addresses."}
    if _place_key(start) == _place_key(end):
        return {"miles": "", "error": "From and To are the same place."}
    try:
        start_point = _lookup_point(start)
        end_point = _lookup_point(end)
        if not start_point:
            return {"miles": "", "error": LOOKUP_MISS_FROM}
        if not end_point:
            return {"miles": "", "error": LOOKUP_MISS_TO}
        meters = _lookup_drive_meters(start_point, end_point)
        if meters is None or meters <= 0:
            return {"miles": "", "error": "Couldn\u2019t get a driving route."}
        miles = (Decimal(str(meters)) / Decimal("1609.344")).quantize(
            _TENTH, rounding=ROUND_HALF_UP
        )
        if miles <= 0:
            return {"miles": "", "error": "Couldn\u2019t get a driving route."}
        return {"miles": f"{miles:.1f}", "error": ""}
    except Exception:
        return {
            "miles": "",
            "error": "Lookup timed out \u2014 try again or type the miles.",
        }


def lookup_one_way_miles(origin: object, destination: object) -> str:
    """One-way driving miles. Off unless TRT_MILEAGE_LOOKUP is on.

 When the switch is on, the two addresses are sent to OpenStreetMap.
 A failure, a blank address, or the switch being off returns a blank
 string so the miles can be typed. Nothing is written.
 """
    if not lookup_enabled():
        return ""
    return str(suggest_one_way_miles(origin, destination, enabled=True).get("miles") or "")


def lookup_route_miles(points: list[str]) -> str:
    """Add each leg. Blank unless the lookup switch is on. Nothing is written."""
    if not lookup_enabled():
        return ""
    clean = [site_address_text(point) for point in points]
    clean = [point for point in clean if point]
    total = Decimal("0")
    legs = 0
    previous = ""
    for point in clean:
        if previous and _place_key(previous) != _place_key(point):
            leg = lookup_one_way_miles(previous, point)
            if not leg:
                return ""
            total += Decimal(leg)
            legs += 1
        previous = point
    if legs == 0:
        return ""
    return f"{total.quantize(_TENTH, rounding=ROUND_HALF_UP):.1f}"


def _lookup_json(url: str) -> object:
    import urllib.request

    req = urllib.request.Request(
        url,
        headers={"User-Agent": "TRT-Estimator-mileage/1 (local shop log)"},
    )
    with urllib.request.urlopen(req, timeout=4) as resp:
        payload = resp.read(200_000)
    return json.loads(payload.decode("utf-8"))


def _lookup_point(address: str) -> tuple[str, str] | None:
    from urllib.parse import quote

    url = (
        "https://nominatim.openstreetmap.org/search?q="
        + quote(address)
        + "&format=json&limit=1"
    )
    data = _lookup_json(url)
    if not isinstance(data, list) or not data:
        return None
    row = data[0] if isinstance(data[0], dict) else {}
    lat = str(row.get("lat") or "").strip()
    lon = str(row.get("lon") or "").strip()
    if not lat or not lon:
        return None
    return lon, lat


def _lookup_drive_meters(start: tuple[str, str], end: tuple[str, str]) -> float | None:
    url = (
        "https://router.project-osrm.org/route/v1/driving/"
        f"{start[0]},{start[1]};{end[0]},{end[1]}?overview=false"
    )
    data = _lookup_json(url)
    if not isinstance(data, dict):
        return None
    routes = data.get("routes")
    if not isinstance(routes, list) or not routes or not isinstance(routes[0], dict):
        return None
    distance = routes[0].get("distance")
    try:
        return float(distance)
    except (TypeError, ValueError):
        return None


def _trip_query_hit(trip: dict, query: str, vehicles: list[dict]) -> bool:
    q = " ".join(str(query or "").split()).casefold()
    if not q:
        return True
    vid = str(trip.get("vehicle") or "")
    truck = next((row for row in vehicles if row.get("id") == vid), None)
    parts = [
        trip.get("job"),
        trip.get("customer"),
        trip.get("end_location"),
        trip.get("start_location"),
        (truck or {}).get("name") or "",
        vid,
    ]
    hay = " ".join(str(part or "") for part in parts).casefold()
    return q in hay


def _dollar_text(amount: Decimal | None) -> str:
    if amount is None:
        return ""
    return f"${amount:.2f}"


def month_log(year: int, month: int, *, query: str = "", state: dict | None = None) -> dict:
    """One month of trips, grouped by week.

 Dollars use the saved IRS rate on standard-mileage trucks. A date with
 no saved rate uses the official table. Actual-cost trucks stay out of
 the dollar total.
 """
    from money import money as dollar_cents

    year_n = int(year)
    month_n = int(month)
    if month_n < 1 or month_n > 12:
        raise MileageLogError("Pick a month.")
    loaded = state if state is not None else _load()
    vehicles = list(loaded.get("vehicles") or [])
    prefix = f"{year_n:04d}-{month_n:02d}"
    business = Decimal("0.0")
    actual = Decimal("0.0")
    dollars = Decimal("0.00")
    rated = False
    rate_gap = False
    weeks: dict[str, dict] = {}
    count = 0
    for trip in loaded.get("trips") or []:
        day_text = str(trip.get("date") or "")
        if not finance_visible(day_text) or not day_text.startswith(prefix):
            continue
        if not _trip_query_hit(trip, query, vehicles):
            continue
        try:
            day = date.fromisoformat(day_text[:10])
        except ValueError:
            continue
        count += 1
        start = day - timedelta(days=day.weekday())
        slot = weeks.get(start.isoformat())
        if slot is None:
            end = start + timedelta(days=6)
            if start.month == end.month:
                label = f"{_MONTHS[start.month - 1]} {start.day} to {end.day}"
            else:
                label = (
                    f"{_MONTHS[start.month - 1]} {start.day} to "
                    f"{_MONTHS[end.month - 1]} {end.day}"
                )
            slot = weeks[start.isoformat()] = {
                "start": start.isoformat(),
                "label": label,
                "miles": Decimal("0.0"),
                "trips": [],
            }
        slot["trips"].append(dict(trip))
        if str(trip.get("status") or "") != "complete":
            continue
        miles = _dec(trip.get("miles"))
        if miles is None or miles <= 0:
            continue
        slot["miles"] += miles
        vid = str(trip.get("vehicle") or "").strip()
        truck = next((row for row in vehicles if row.get("id") == vid), None)
        if truck is None:
            continue
        method = _year_method(loaded, truck, year_n)
        if method == "actual":
            actual += miles
            continue
        if method != "standard":
            continue
        business += miles
        rate = filled_rate(day_text[:10])
        if not rate:
            rate_gap = True
            continue
        amount = dollar_cents(Decimal(miles) * Decimal(rate))
        if amount is None:
            rate_gap = True
            continue
        dollars += amount
        rated = True
    week_rows = []
    for key in sorted(weeks, reverse=True):
        slot = weeks[key]
        slot["trips"].sort(key=lambda row: (str(row.get("date") or ""), str(row.get("id") or "")), reverse=True)
        slot["miles"] = f"{slot['miles'].quantize(_TENTH, rounding=ROUND_HALF_UP):.1f}"
        week_rows.append(slot)
    business = business.quantize(_TENTH, rounding=ROUND_HALF_UP)
    actual = actual.quantize(_TENTH, rounding=ROUND_HALF_UP)
    return {
        "year": year_n,
        "month": month_n,
        "label": f"{_MONTHS[month_n - 1]} {year_n}",
        "business_miles": f"{business:.1f}",
        "actual_miles": f"{actual:.1f}",
        "dollars": _dollar_text(dollars) if rated else "",
        "rate_gap": rate_gap,
        "trip_count": count,
        "weeks": week_rows,
    }
