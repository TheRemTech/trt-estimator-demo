"""One-way push of Jobs plan and crew days to the TRT Jobs Google calendar.

Estimator Takeoff stays the source of truth. Google is a mirror. This module
never reads events back and never writes the primary calendar.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

import job_ops
import saved_estimates
from json_file import replace_json

NOT_CONNECTED = "Google Calendar not connected — see ~/.config/trt/"
CALENDAR_NAME = "TRT Jobs"
PLANNED_COLOR = "5"
CREW_COLOR = "9"
_SCOPES_DEFAULT = ["https://www.googleapis.com/auth/calendar"]


class GcalNotConfigured(Exception):
    """Creds or token are missing. Jobs must keep working."""


@dataclass
class SyncResult:
    created: int = 0
    updated: int = 0
    deleted: int = 0
    skipped: int = 0
    error: str = ""

    def add(self, other: "SyncResult") -> None:
        self.created += other.created
        self.updated += other.updated
        self.deleted += other.deleted
        self.skipped += other.skipped
        if other.error and not self.error:
            self.error = other.error

    @property
    def level(self) -> str:
        if self.error and "not connected" in self.error:
            return "caption"
        if self.error:
            return "warning"
        return "success"

    def user_text(self) -> str:
        if self.error and "not connected" in self.error:
            return NOT_CONNECTED
        if self.error:
            return "Google Calendar sync failed."
        return (
            f"Google Calendar: {self.created} new, "
            f"{self.updated} updated, {self.deleted} removed."
        )


def config_path() -> Path:
    raw = os.environ.get("TRT_GCAL_CONFIG", "").strip()
    if raw:
        return Path(raw)
    return Path.home() / ".config" / "trt" / "google-calendar.json"


def default_config() -> dict:
    return {
        "calendar_name": CALENDAR_NAME,
        "calendar_id": "",
        "client_secrets_path": str(Path.home() / ".config" / "trt" / "google-calendar-client.json"),
        "token_path": str(Path.home() / ".config" / "trt" / "google-calendar-token.json"),
        "scopes": list(_SCOPES_DEFAULT),
    }


def load_config() -> dict:
    path = config_path()
    cfg = default_config()
    if not path.is_file():
        return cfg
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return cfg
    if isinstance(raw, dict):
        cfg.update(raw)
    if not cfg.get("calendar_name"):
        cfg["calendar_name"] = CALENDAR_NAME
    scopes = cfg.get("scopes")
    if not isinstance(scopes, list) or not scopes:
        cfg["scopes"] = list(_SCOPES_DEFAULT)
    return cfg


def save_config(config: dict) -> None:
    path = config_path()
    payload = dict(default_config())
    payload.update(config or {})
    replace_json(path, payload)
    os.chmod(path, 0o600)


def credentials_ready() -> bool:
    cfg = load_config()
    secrets = Path(str(cfg.get("client_secrets_path") or ""))
    token = Path(str(cfg.get("token_path") or ""))
    return secrets.is_file() and token.is_file()


def sidecar_path(work_dir: Path) -> Path:
    return Path(work_dir) / "gcal_events.json"


def _valid_key(key: object) -> bool:
    text = str(key or "")
    kind, sep, day = text.partition(":")
    if sep != ":" or kind not in {"planned", "crew"}:
        return False
    try:
        date.fromisoformat(day)
    except ValueError:
        return False
    return True


def load_event_map(work_dir: Path) -> dict:
    path = sidecar_path(work_dir)
    empty = {"version": 1, "calendar_id": "", "events": {}, "updated_at": ""}
    if not path.is_file():
        return empty
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return empty
    if not isinstance(raw, dict):
        return empty
    events = raw.get("events") if isinstance(raw.get("events"), dict) else {}
    kept = {str(k): str(v) for k, v in events.items() if _valid_key(k) and str(v).strip()}
    return {
        "version": 1,
        "calendar_id": str(raw.get("calendar_id") or ""),
        "events": kept,
        "updated_at": str(raw.get("updated_at") or ""),
    }


def save_event_map(work_dir: Path, data: dict) -> None:
    path = sidecar_path(work_dir)
    events = data.get("events") if isinstance(data.get("events"), dict) else {}
    payload = {
        "version": 1,
        "calendar_id": str(data.get("calendar_id") or ""),
        "events": {str(k): str(v) for k, v in events.items() if _valid_key(k) and str(v).strip()},
        "updated_at": datetime.now().isoformat(timespec="seconds"),
    }
    replace_json(path, payload)


def desired_event_keys(rec: dict, work_dates: list | None = None) -> dict[str, dict]:
    """Local key → {day, summary, kind}. Titles come from job_calendar_events."""
    out: dict[str, dict] = {}
    for ev in saved_estimates.job_calendar_events(rec, work_dates):
        day = ev.get("day")
        if not isinstance(day, date):
            day = saved_estimates.parse_follow_up_on(day)
        if day is None:
            continue
        uid = str(ev.get("uid") or "")
        if uid.startswith("planned-"):
            kind = "planned"
        elif uid.startswith("actual-"):
            kind = "crew"
        else:
            continue
        out[f"{kind}:{day.isoformat()}"] = {
            "day": day,
            "summary": str(ev.get("summary") or "Job"),
            "kind": kind,
        }
    return out


def _event_body(spec: dict) -> dict:
    day = spec["day"]
    if not isinstance(day, date):
        day = date.fromisoformat(str(day))
    kind = spec.get("kind")
    body = {
        "summary": str(spec.get("summary") or "Job"),
        "start": {"date": day.isoformat()},
        "end": {"date": (day + timedelta(days=1)).isoformat()},
        "colorId": CREW_COLOR if kind == "crew" else PLANNED_COLOR,
    }
    return body


def _is_404(exc: BaseException) -> bool:
    status = getattr(getattr(exc, "resp", None), "status", None)
    if status is None:
        status = getattr(exc, "status", None)
    try:
        return int(status) == 404
    except (TypeError, ValueError):
        return False


def _refuse_primary(calendar_id: str) -> str:
    cid = str(calendar_id or "").strip()
    if not cid or cid == "primary":
        return "Refusing primary calendar."
    return ""


def apply_event_map(
    desired: dict[str, dict],
    event_map: dict,
    service,
    calendar_id: str,
) -> tuple[dict, SyncResult]:
    """Insert, patch, or delete. Never targets primary. 404 on delete is fine."""
    result = SyncResult()
    refused = _refuse_primary(calendar_id)
    if refused:
        result.error = refused
        return dict(event_map or {}), result
    current = {
        str(k): str(v)
        for k, v in (event_map or {}).items()
        if _valid_key(k) and str(v).strip()
    }
    updated = dict(current)
    for key, spec in desired.items():
        if not _valid_key(key):
            continue
        body = _event_body(spec)
        eid = updated.get(key)
        try:
            if eid:
                service.events().patch(
                    calendarId=calendar_id, eventId=eid, body=body
                ).execute()
                result.updated += 1
            else:
                created = service.events().insert(
                    calendarId=calendar_id, body=body
                ).execute()
                new_id = str((created or {}).get("id") or "").strip()
                if not new_id:
                    result.error = "Google Calendar sync failed."
                    continue
                updated[key] = new_id
                result.created += 1
        except Exception:
            result.error = "Google Calendar sync failed."
    for key in list(updated):
        if key in desired:
            continue
        eid = updated.get(key) or ""
        try:
            service.events().delete(calendarId=calendar_id, eventId=eid).execute()
        except Exception as exc:
            if not _is_404(exc):
                result.error = "Google Calendar sync failed."
                continue
        updated.pop(key, None)
        result.deleted += 1
    return updated, result


def get_calendar_service():
    """OAuth from the token file. Raises GcalNotConfigured when creds are missing."""
    cfg = load_config()
    secrets = Path(str(cfg.get("client_secrets_path") or ""))
    token_path = Path(str(cfg.get("token_path") or ""))
    if not secrets.is_file() or not token_path.is_file():
        raise GcalNotConfigured(NOT_CONNECTED)
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    scopes = list(cfg.get("scopes") or _SCOPES_DEFAULT)
    creds = Credentials.from_authorized_user_file(str(token_path), scopes)
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
        token_path.write_text(creds.to_json(), encoding="utf-8")
        os.chmod(token_path, 0o600)
    if not creds.valid:
        raise GcalNotConfigured(NOT_CONNECTED)
    return build("calendar", "v3", credentials=creds, cache_discovery=False)


def ensure_trt_jobs_calendar(service, config: dict) -> str:
    """Return the TRT Jobs calendar id. Create it if missing. Never use primary."""
    name = str(config.get("calendar_name") or CALENDAR_NAME).strip() or CALENDAR_NAME
    cid = str(config.get("calendar_id") or "").strip()
    if cid and cid != "primary":
        return cid
    listed = service.calendarList().list().execute()
    items = listed.get("items") if isinstance(listed, dict) else []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        item_id = str(item.get("id") or "").strip()
        if item.get("summary") == name and item_id and item_id != "primary":
            config["calendar_id"] = item_id
            config["calendar_name"] = name
            save_config(config)
            return item_id
    created = service.calendars().insert(body={"summary": name}).execute()
    new_id = str((created or {}).get("id") or "").strip()
    if not new_id or new_id == "primary":
        raise GcalNotConfigured("Refusing primary calendar.")
    config["calendar_id"] = new_id
    config["calendar_name"] = name
    save_config(config)
    return new_id


def _sync_desired(
    work_dir: Path,
    desired: dict[str, dict],
    service,
    calendar_id: str,
) -> SyncResult:
    stored = load_event_map(work_dir)
    updated, result = apply_event_map(desired, stored.get("events") or {}, service, calendar_id)
    if result.error == "Refusing primary calendar.":
        return result
    save_event_map(
        work_dir,
        {"version": 1, "calendar_id": calendar_id, "events": updated},
    )
    return result


def sync_job_to_google(xlsx_path, *, service=None) -> SyncResult:
    """Push one job after a successful local write. Never raises into the UI."""
    try:
        path = Path(xlsx_path)
        if not path.is_file():
            return SyncResult(skipped=1, error="")
        snap = saved_estimates.read_snapshot(path)
        work_dir = job_ops.work_folder_from_xlsx(path)
        rec = {
            "customer_name": snap.get("customer_name") or "",
            "last_name": snap.get("last_name") or "",
            "job_key": snap.get("job_key") or "",
            "job": snap.get("job") or "",
            "work": snap.get("work") or "",
            "start_on": snap.get("start_on") or "",
            "est_days": snap.get("est_days") or 0,
            "crew": snap.get("crew") or "",
            "xlsx": str(path),
        }
        dates = job_ops.load_work_dates(work_dir)
        desired = desired_event_keys(rec, dates)
        svc = service
        if svc is None:
            svc = get_calendar_service()
            cfg = load_config()
            calendar_id = ensure_trt_jobs_calendar(svc, cfg)
        else:
            calendar_id = str(load_config().get("calendar_id") or "test-calendar")
            if calendar_id == "primary":
                return SyncResult(error="Refusing primary calendar.")
        return _sync_desired(work_dir, desired, svc, calendar_id)
    except GcalNotConfigured as exc:
        return SyncResult(skipped=1, error=str(exc) or NOT_CONNECTED)
    except Exception:
        return SyncResult(skipped=1, error="Google Calendar sync failed.")


def sync_month_to_google(records, year: int, month: int, actual_by_xlsx, *, service=None) -> SyncResult:
    """Sync each job already on this Month view. One-way. Never raises."""
    del year, month  # population is the Month list; each job syncs its full set
    total = SyncResult()
    try:
        svc = service
        calendar_id = ""
        if svc is None:
            svc = get_calendar_service()
            cfg = load_config()
            calendar_id = ensure_trt_jobs_calendar(svc, cfg)
        else:
            calendar_id = str(load_config().get("calendar_id") or "test-calendar")
        if _refuse_primary(calendar_id):
            return SyncResult(error="Refusing primary calendar.")
    except GcalNotConfigured as exc:
        return SyncResult(skipped=1, error=str(exc) or NOT_CONNECTED)
    except Exception:
        return SyncResult(skipped=1, error="Google Calendar sync failed.")
    for rec in records or []:
        if not isinstance(rec, dict):
            total.skipped += 1
            continue
        raw = rec.get("xlsx")
        if not raw or not Path(str(raw)).is_file():
            total.skipped += 1
            continue
        work_dir = job_ops.work_folder_from_xlsx(Path(str(raw)))
        dates = None
        if isinstance(actual_by_xlsx, dict):
            dates = actual_by_xlsx.get(str(raw))
        if dates is None:
            dates = job_ops.load_work_dates(work_dir)
        try:
            desired = desired_event_keys(rec, dates)
            total.add(_sync_desired(work_dir, desired, svc, calendar_id))
        except Exception:
            total.error = total.error or "Google Calendar sync failed."
    return total


def auth_main() -> int:
    """One-time desktop consent. Writes the token file. Does not print the token."""
    cfg = load_config()
    secrets = Path(str(cfg.get("client_secrets_path") or ""))
    token_path = Path(str(cfg.get("token_path") or ""))
    if not secrets.is_file():
        print(NOT_CONNECTED, file=sys.stderr)
        return 1
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build

    scopes = list(cfg.get("scopes") or _SCOPES_DEFAULT)
    flow = InstalledAppFlow.from_client_secrets_file(str(secrets), scopes)
    creds = flow.run_local_server(port=0, open_browser=True)
    token_path.parent.mkdir(parents=True, exist_ok=True)
    token_path.write_text(creds.to_json(), encoding="utf-8")
    os.chmod(token_path, 0o600)
    service = build("calendar", "v3", credentials=creds, cache_discovery=False)
    calendar_id = ensure_trt_jobs_calendar(service, cfg)
    if calendar_id == "primary":
        print("Refusing primary calendar.", file=sys.stderr)
        return 1
    print("TRT Jobs calendar is ready.")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["auth"]:
        return auth_main()
    print("Usage: python -m gcal_jobs_sync auth", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
