"""Local customer contact memory. No jobs, no secrets, no cloud.

The ONLY writer of customers.json (lock +.bak). Ed-owned list of previous /
actual customers. Optional CRM fields (2026-10-10) are internal only: never
print them on a customer-facing board or PDF.
"""

from __future__ import annotations

import csv
import json
import os
import re
import time
from datetime import datetime
from io import StringIO
from pathlib import Path

DEFAULT_CUSTOMERS_PATH = Path(__file__).resolve().parent / "customers.json"
# Tests point this at a temp file. The shop file is customers_path.
CUSTOMERS_PATH = DEFAULT_CUSTOMERS_PATH
_LOCK_TIMEOUT_SEC = 15.0


def customers_path() -> Path:
    """The customers file this process reads and writes.

 TRT_CUSTOMERS_PATH is the shop file. While CUSTOMERS_PATH is still the
 tree default (estimator/customers.json), that variable is the file.
 Unset, the tree file stays the file. That is the live-safe default.

 A test may assign CUSTOMERS_PATH to a temp file. That assignment is
 kept so a lab shell that already set TRT_CUSTOMERS_PATH does not
 receive test rows. The desk does not reassign this path.
 """
    current = Path(CUSTOMERS_PATH)
    if current != DEFAULT_CUSTOMERS_PATH:
        return current
    override = os.environ.get("TRT_CUSTOMERS_PATH", "").strip()
    if override:
        return Path(override)
    return DEFAULT_CUSTOMERS_PATH


# --- Optional CRM fields (additive; old rows without them stay valid) ---
CUSTOMER_TYPES = ("Homeowner", "Condo Owner", "Property Manager", "Commercial", "Other")
BUILDING_TYPES = ("Property Manager", "Commercial")   # building_portfolio shown for these
UNIT_PROMPT_TYPES = ("Condo Owner", "Property Manager")  # Won → offer to log related units
STATUSES = ("Lead", "Called", "Packet dropped", "Estimate Sent", "Won", "Lost", "Complete")
YES_NO = ("Yes", "No")
PRIORITIES = ("High", "Normal", "Low")
JOB_TYPES = ("Kitchen", "Bath", "Basement", "Exterior", "Demo", "Multiple", "Other")
EXTRA_FIELDS = (
    "customer_type",
    "building_portfolio",
    "repeat",
    "lead_source",
    "job_type",
    "priority",
    "status",
    "last_contact",
    "called_at",
    "next_follow_up",
    "notes",
    "note_log",
    "tasks",
    "stage_history",
    "estimate_link",
    "email_verified",
    "customer_id",
    "lead_id",
    "lead_ids",
    "gclid",
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "stripe_customer_id",
    "stripe_customer_id_live",
    # session 2: internal tags for picking email recipients. Never on a customer-facing board or PDF.
    "tags",
)
_LIST_FIELDS = ("note_log", "tasks", "stage_history", "lead_ids", "tags")
_IMPORT_BACKUP = False
_BACKUP_SEQ = 0
_CHOICES = {
    "customer_type": CUSTOMER_TYPES,
    "status": STATUSES,
    "repeat": YES_NO,
    "priority": PRIORITIES,
    "email_verified": YES_NO,
}


class CustomerStoreError(Exception):
    """customers.json could not be read. Nothing was written."""


def _clean_address(address: str) -> str:
    """Store display_address form. Never invents a zip. Fail soft → raw."""
    text = (address or "").strip()
    if not text:
        return ""
    try:
        from pricing_engine import display_address

        return display_address(text) or text
    except Exception:
        return text


def load_customers() -> list[dict]:
    path = customers_path()
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise CustomerStoreError(
            f"{path.name} is corrupt and was not changed. "
            f"Restore it before saving a customer. ({exc})"
        ) from exc
    if isinstance(raw, dict):
        raw = raw.get("customers") or []
    if not isinstance(raw, list):
        return []
    out = []
    for row in raw:
        if not isinstance(row, dict):
            continue
        name = " ".join(str(row.get("name") or "").split())
        if not name:
            continue
        rec = {
            "name": name,
            "phone": str(row.get("phone") or "").strip(),
            "email": str(row.get("email") or "").strip(),
            "address": str(row.get("address") or "").strip(),
            "created_at": row.get("created_at") or "",
            "updated_at": row.get("updated_at") or "",
        }
        for key in EXTRA_FIELDS:
            if key not in row or row.get(key) is None:
                continue
            if key in _LIST_FIELDS and isinstance(row.get(key), list):
                rec[key] = row[key]
            elif key in _LIST_FIELDS:
                continue
            else:
                rec[key] = str(row.get(key)).strip()
        out.append(rec)
    out.sort(key=lambda c: c["name"].casefold())
    return out


def names() -> list[str]:
    return [c["name"] for c in load_customers()]


def stripe_customer_field(*, live: bool) -> str:
    return "stripe_customer_id_live" if live else "stripe_customer_id"


def stripe_customer_id(name: str, *, live: bool) -> str:
    row = lookup(name)
    if not row:
        return ""
    return str(row.get(stripe_customer_field(live=live)) or "").strip()


def remember_stripe_customer(name: str, stripe_id: str, *, live: bool) -> str:
    ident = str(stripe_id or "").strip()
    if not ident.startswith("cus_"):
        return ""
    field = stripe_customer_field(live=live)

    def mutate(rows):
        index = _find(rows, name)
        if index < 0:
            return rows, "", False
        rec = dict(rows[index])
        current = str(rec.get(field) or "").strip()
        if current:
            return rows, current, False
        rec[field] = ident
        rec["updated_at"] = datetime.now().isoformat(timespec="seconds")
        rows[index] = rec
        return rows, ident, True

    return _with_customer_lock(mutate)


def person_for_job(job_key: str) -> dict | None:
    head = str(job_key or "").split("_", 1)[0]
    token = _last_name_token(head)
    if not token:
        return None
    hits = []
    for row in load_customers():
        if _last_name_token(row.get("name") or "") == token:
            hits.append(row)
    if len(hits) == 1:
        return hits[0]
    return None


def _last_name_token(value: object) -> str:
    words = re.findall(r"[A-Za-z][A-Za-z'-]*", str(value or ""))
    while words and words[-1].casefold() in {"jr", "sr", "ii", "iii", "iv"}:
        words.pop()
    if not words:
        return ""
    last = words[-1].casefold()
    if len(last) < 3:
        return ""
    return last


def lookup(name: str) -> dict | None:
    key = " ".join((name or "").split()).casefold()
    if not key:
        return None
    for row in load_customers():
        if row["name"].casefold() == key:
            return row
    return None


def search(query: str, limit: int = 12) -> list[dict]:
    q = " ".join((query or "").split()).casefold()
    rows = load_customers()
    if not q:
        return rows[:limit]
    scored = []
    for row in rows:
        name = row["name"].casefold()
        if q not in name:
            continue
        scored.append((0 if name.startswith(q) else 1, name, row))
    scored.sort(key=lambda item: (item[0], item[1]))
    return [row for _, _, row in scored[:limit]]


def upsert_customer(
    *,
    name: str,
    phone: str = "",
    email: str = "",
    address: str = "",
) -> dict | None:
    """Insert or replace contact fields for this name. Never stores job text.

 Blank phone/email on update preserve existing values (address-only saves
 must not wipe email used by Jobs mailto).
 """
    clean_name = " ".join((name or "").split())
    if not clean_name:
        return None

    def mutate(rows):
        key = clean_name.casefold()
        existing = None
        existing_i = -1
        for i, row in enumerate(rows):
            if row["name"].casefold() == key:
                existing = row
                existing_i = i
                break
        phone_s = (phone or "").strip()
        email_s = (email or "").strip()
        if existing:
            if not phone_s:
                phone_s = existing.get("phone") or ""
            if not email_s:
                email_s = existing.get("email") or ""
            addr_in = (address or "").strip()
            address_s = _clean_address(addr_in) if addr_in else (existing.get("address") or "")
        else:
            address_s = _clean_address(address)
        rec = {
            "name": clean_name if not existing else existing["name"],
            "phone": phone_s,
            "email": email_s,
            "address": address_s,
            "updated_at": datetime.now().isoformat(timespec="seconds"),
        }
        if existing is not None:
            rec["created_at"] = existing.get("created_at") or rec["updated_at"]
            for extra in EXTRA_FIELDS:   # contact saves never drop the CRM fields
                if extra in existing:
                    rec[extra] = existing[extra]
            _adopt_history(rec, existing)
            rows[existing_i] = rec
        else:
            rec["created_at"] = rec["updated_at"]
            rows.append(rec)
        return rows, rec, True

    return _with_customer_lock(mutate)


def arm_import_backup() -> None:
    """The next locked customer write copies a rotating backup first.

 One import run arms this once. A save that is not part of that run
 does not. The flag clears on the first write, or when the run ends.
 """
    global _IMPORT_BACKUP
    _IMPORT_BACKUP = True


def disarm_import_backup() -> None:
    """Drop a backup arm when the import run wrote nothing."""
    global _IMPORT_BACKUP
    _IMPORT_BACKUP = False


def _rotate_customer_backup(path: Path) -> None:
    """Keep a small set of copies beside customers.json. The newest 8 stay.

 The name includes a counter. Two writes in the same second stay two files.
 """
    global _BACKUP_SEQ
    if not path.is_file():
        return
    folder = path.parent / "customer-backups"
    folder.mkdir(parents=True, exist_ok=True)
    _BACKUP_SEQ += 1
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    dest = folder / f"customers-{stamp}-{os.getpid()}-{_BACKUP_SEQ:04d}.json"
    dest.write_bytes(path.read_bytes())
    keep = sorted(path for path in folder.glob("customers-*.json") if path.is_file())
    for old in keep[:-8]:
        old.unlink(missing_ok=True)


def _gate_customer_write(new_rows: list) -> None:
    """: the one place every customers.json write passes. A signed-in user whose role denies deleting
 customers cannot drop a record; a TEST-only user (testdocs) cannot add or change a record that is not TEST.
 Command-line tools and background jobs are not web sign-ins and are not gated (app_users.acting_user)."""
    import app_users

    if app_users.acting_user() is None:
        return
    try:
        old_rows = load_customers()
    except Exception:
        old_rows = []

    def _key(row) -> str:
        return str((row or {}).get("name") or "").casefold() if isinstance(row, dict) else ""

    before = {_key(r): r for r in old_rows}
    after = {_key(r): r for r in new_rows if isinstance(r, dict)}
    removed = [k for k in before if k not in after]
    touched = removed + [k for k in after if before.get(k) != after[k]]
    try:
        if removed:
            app_users.gate("customer_delete")
        if touched:
            app_users.gate_touch(*[(before.get(k) or after.get(k) or {}).get("name") for k in touched])
    except app_users.NotAllowed as exc:
        raise CustomerStoreError(str(exc)) from None


def _replace_customers_file(payload: dict) -> None:
    """Temp file, fsync, then replace. Caller holds the customer lock."""
    global _IMPORT_BACKUP
    _gate_customer_write(list((payload or {}).get("customers") or []))
    path = customers_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if _IMPORT_BACKUP:
        _rotate_customer_backup(path)
        _IMPORT_BACKUP = False
    if path.is_file():
        path.with_name(path.name + ".bak").write_bytes(path.read_bytes())
    raw = (json.dumps(payload, indent=2) + "\n").encode("utf-8")
    tmp = path.with_name(path.name + f".tmp.{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    try:
        view = memoryview(raw)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError(f"Could not write {tmp}")
            view = view[written:]
        os.fsync(fd)
    except Exception:
        os.close(fd)
        tmp.unlink(missing_ok=True)
        raise
    os.close(fd)
    try:
        os.replace(tmp, path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def _with_customer_lock(mutator):
    """Re-read customers.json under the lock, then replace it in one write.

 mutator(rows) returns (rows, result, changed). changed False leaves the file.
 Two saves cannot each write a snapshot that dropped the other's row.
 """
    import fcntl

    path = customers_path()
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
                    raise CustomerStoreError(
                        "customers.json is locked by another save — try again in a moment."
                    )
                time.sleep(0.05)
        try:
            rows = load_customers()
            new_rows, result, changed = mutator(rows)
            if changed:
                new_rows.sort(key=lambda c: c["name"].casefold())
                _replace_customers_file({"customers": new_rows})
            return result
        finally:
            fcntl.flock(lock_f.fileno(), fcntl.LOCK_UN)


def _write_customers(payload: dict, *, locked: bool = False) -> None:
    """Replace customers.json. Caller holds the lock when ``locked`` is set."""
    rows = payload.get("customers") if isinstance(payload, dict) else None
    snapshot = list(rows) if isinstance(rows, list) else []
    if locked:
        snapshot.sort(key=lambda c: str(c.get("name") or "").casefold())
        _replace_customers_file({"customers": snapshot})
        return

    def replace(_rows):
        return snapshot, None, True

    _with_customer_lock(replace)


def remember_name(name: str, address: str = "") -> dict | None:
    """Auto-save a typed name. Empty address does not wipe a stored address."""
    clean_name = " ".join((name or "").split())
    if not clean_name:
        return None
    existing = lookup(clean_name)
    addr = (address or "").strip()
    if existing:
        if addr and addr != (existing.get("address") or ""):
            # Phone and email stay blank so upsert keeps the values it reads
            # under the lock. The ones from lookup can already be old.
            return upsert_customer(
                name=existing["name"],
                address=addr,
            )
        return existing
    return upsert_customer(name=clean_name, address=addr)


def remember_email(name: str, email: str = "") -> dict | None:
    """Save customer email without wiping address/phone. Blank email leaves existing."""
    clean_name = " ".join((name or "").split())
    if not clean_name:
        return None
    email_s = (email or "").strip()
    if not email_s:
        return lookup(clean_name)

    def mutate(rows):
        now = datetime.now().isoformat(timespec="seconds")
        i = _find(rows, clean_name)
        if i < 0:
            rec = {
                "name": clean_name,
                "phone": "",
                "email": email_s,
                "address": "",
                "created_at": now,
                "updated_at": now,
            }
            rows.append(rec)
            return rows, rec, True
        rec = dict(rows[i])
        if email_s == (rec.get("email") or ""):
            return rows, rec, False
        rec["email"] = email_s
        rec["updated_at"] = now
        rows[i] = rec
        return rows, rec, True

    return _with_customer_lock(mutate)


# --- CRM fields (Customers page). Still one file, one writer. ---

def _norm_choice(field: str, value: object) -> str:
    text = " ".join(str(value or "").split())
    if not text:
        return ""
    for opt in _CHOICES[field]:
        if opt.casefold() == text.casefold():
            return opt
    raise CustomerStoreError(f"{field} must be one of: {', '.join(_CHOICES[field])}.")


def _norm_iso_day(field: str, value: object) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        return datetime.strptime(text[:10], "%Y-%m-%d").date().isoformat()
    except ValueError as exc:
        raise CustomerStoreError(f"{field} must be a date (YYYY-MM-DD).") from exc


def _note_day(value: object) -> str:
    """A note with no date uses the row's updated day. A bad day uses today."""
    text = str(value or "")[:10]
    try:
        return datetime.strptime(text, "%Y-%m-%d").date().isoformat()
    except ValueError:
        from datetime import date as _d

        return _d.today().isoformat()


def _clean_note_log(value: object) -> list:
    if value in ("", None):
        return []
    if not isinstance(value, list):
        raise CustomerStoreError("Notes must be a list.")
    out = []
    for item in value:
        if not isinstance(item, dict):
            raise CustomerStoreError("Each note needs a date and text.")
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        out.append({"date": _note_day(item.get("date")), "text": text})
    return out


def _clean_lead_ids(value: object) -> list:
    """Lead ids already stored. Blank stays an empty list. Order stays."""
    if value in ("", None):
        return []
    if isinstance(value, str):
        parts = value.split(",")
    elif isinstance(value, list):
        parts = value
    else:
        raise CustomerStoreError("Lead ids must be a list.")
    out = []
    for part in parts:
        text = " ".join(str(part or "").split())
        if text and text not in out and "/" not in text and "\\" not in text:
            out.append(text[:120])
    return out


def _clean_stage_history(value: object) -> list:
    """Stage lines already written. A blank list stays blank. Old rows are not filled in."""
    if value in ("", None):
        return []
    if not isinstance(value, list):
        raise CustomerStoreError("Stage history must be a list.")
    out = []
    for item in value:
        if not isinstance(item, dict):
            raise CustomerStoreError("Each stage line needs a date, a job, and the two stages.")
        job = " ".join(str(item.get("job") or "").split())[:80]
        old = " ".join(str(item.get("old_stage") or "").split())[:40]
        new = " ".join(str(item.get("new_stage") or "").split())[:40]
        if not job or not old or not new:
            continue
        out.append({
            "date": _norm_iso_day("stage history", item.get("date")),
            "job": job,
            "old_stage": old,
            "new_stage": new,
        })
    return out


def clean_tags(value: object) -> list:
    """Internal tags: a list, or one line split on commas. Trimmed, one space inside, at most 40 characters
 each, duplicates dropped (case does not count). Blank is no tags."""
    if value in ("", None):
        return []
    parts = value if isinstance(value, list) else str(value).split(",")
    out: list = []
    seen: set = set()
    for part in parts:
        tag = " ".join(str(part or "").split())[:40]
        if tag and tag.casefold() not in seen:
            seen.add(tag.casefold())
            out.append(tag)
    return out


def stage_history_view(row: dict) -> list[dict]:
    """Lines already stored. A row with no list stays empty."""
    saved = (row or {}).get("stage_history")
    if isinstance(saved, list):
        return _clean_stage_history(saved)
    return []


def _clean_tasks(value: object) -> list:
    if value in ("", None):
        return []
    if not isinstance(value, list):
        raise CustomerStoreError("Tasks must be a list.")
    out = []
    for item in value:
        if not isinstance(item, dict):
            raise CustomerStoreError("Each task needs a date and text.")
        text = " ".join(str(item.get("text") or "").split()) or "Follow up"
        when = str(item.get("date") or "").strip()
        if not when:
            raise CustomerStoreError("Each task needs a date (YYYY-MM-DD).")
        out.append({
            "date": _norm_iso_day("task", when),
            "text": text,
            "done": bool(item.get("done")),
        })
    return out


def clean_fields(fields: dict) -> dict:
    """Validate CRM fields. Unknown keys refuse. Blank is allowed (= clear)."""
    out: dict = {}
    for key, value in (fields or {}).items():
        if key not in EXTRA_FIELDS:
            raise CustomerStoreError(f"Unknown customer field: {key}")
        if key in _CHOICES:
            out[key] = _norm_choice(key, value)
        elif key == "next_follow_up":
            out[key] = _norm_iso_day(key, value)
        elif key == "notes":
            out[key] = str(value or "").strip()
        elif key == "note_log":
            out[key] = _clean_note_log(value)
        elif key == "tasks":
            out[key] = _clean_tasks(value)
        elif key == "stage_history":
            out[key] = _clean_stage_history(value)
        elif key == "lead_ids":
            out[key] = _clean_lead_ids(value)
        elif key == "tags":
            out[key] = clean_tags(value)
        else:
            out[key] = " ".join(str(value or "").split())
    return out


def note_log_view(row: dict) -> list[dict]:
    """Dated notes. A row that has not been saved yet still shows the old note."""
    saved = (row or {}).get("note_log")
    if isinstance(saved, list):
        return _clean_note_log(saved)
    text = str((row or {}).get("notes") or "").strip()
    if not text:
        return []
    return [{"date": _note_day((row or {}).get("updated_at")), "text": text}]


def tasks_view(row: dict) -> list[dict]:
    """Tasks. A row that has not been saved yet still shows the old follow-up date."""
    saved = (row or {}).get("tasks")
    if isinstance(saved, list):
        return _clean_tasks(saved)
    due = str((row or {}).get("next_follow_up") or "").strip()[:10]
    if not due:
        return []
    try:
        datetime.strptime(due, "%Y-%m-%d")
    except ValueError:
        return []
    return [{"date": due, "text": "Follow up", "done": False}]


def _adopt_history(rec: dict, previous: dict) -> None:
    """First locked save copies the old note and follow-up date. Those keys stay."""
    if not isinstance(rec.get("note_log"), list):
        text = str(rec.get("notes") if "notes" in rec else previous.get("notes") or "").strip()
        if "notes" in previous or "notes" in rec:
            rec["notes"] = str(rec.get("notes") if "notes" in rec else previous.get("notes") or "")
        if text:
            rec["note_log"] = [{"date": _note_day(previous.get("updated_at")), "text": text}]
    if not isinstance(rec.get("tasks"), list):
        due = str(rec.get("next_follow_up") if "next_follow_up" in rec else previous.get("next_follow_up") or "").strip()[:10]
        if "next_follow_up" in previous or "next_follow_up" in rec:
            rec["next_follow_up"] = str(rec.get("next_follow_up") if "next_follow_up" in rec else previous.get("next_follow_up") or "")
        try:
            datetime.strptime(due, "%Y-%m-%d")
        except ValueError:
            due = ""
        if due:
            rec["tasks"] = [{"date": due, "text": "Follow up", "done": False}]


def _next_open_task(tasks: list) -> str:
    days = sorted(
        str(task.get("date") or "")
        for task in tasks or []
        if isinstance(task, dict) and not task.get("done") and str(task.get("date") or "")
    )
    return days[0] if days else ""


def needs_type(row: dict) -> bool:
    """Legacy rows can lack customer_type; the page flags them."""
    return not str((row or {}).get("customer_type") or "").strip()


def follow_up_due(row: dict, *, today=None) -> bool:
    """A follow-up date or an open task is today or earlier. Lost never comes due."""
    if str((row or {}).get("status") or "") == "Lost":
        return False
    from datetime import date as _d

    day = today or _d.today()
    dates = []
    legacy = str((row or {}).get("next_follow_up") or "").strip()[:10]
    if legacy:
        dates.append(legacy)
    for task in tasks_view(row):
        if not task.get("done"):
            dates.append(task.get("date") or "")
    for text in dates:
        try:
            due = datetime.strptime(str(text)[:10], "%Y-%m-%d").date()
        except ValueError:
            continue
        if due <= day:
            return True
    return False


def _find(rows: list[dict], name: str) -> int:
    key = " ".join((name or "").split()).casefold()
    for i, row in enumerate(rows):
        if row["name"].casefold() == key:
            return i
    return -1


def update_contact_by_id(customer_id: str, *, name: str | None = None, address: str | None = None) -> dict:
    """: fix the saved name and/or address of the ONE customer row that carries this ``customer_id``.

 Matches by id only, never by name. Returns {"result", "fields"}; result is one of updated, unchanged, no_id,
 no_match, ambiguous (more than one row has the id) or name_taken (another row already has that name). Nothing is
 written unless the result is updated. Only the fields passed (not None) are considered, and only those that differ
 are changed. Phone, email, the id itself and every CRM field stay as they are. Never creates a row.
 """
    cid = " ".join(str(customer_id or "").split())
    if not cid:
        return {"result": "no_id", "fields": []}

    def mutate(rows):
        hits = [i for i, row in enumerate(rows) if str(row.get("customer_id") or "").strip() == cid]
        if not hits:
            return rows, {"result": "no_match", "fields": []}, False
        if len(hits) > 1:
            return rows, {"result": "ambiguous", "fields": []}, False
        i = hits[0]
        previous = dict(rows[i])
        rec = dict(previous)
        changed = []
        if name is not None:
            new_name = " ".join(str(name).split())
            if new_name and new_name != previous.get("name"):
                if any(j != i and row["name"].casefold() == new_name.casefold() for j, row in enumerate(rows)):
                    return rows, {"result": "name_taken", "fields": []}, False
                rec["name"] = new_name
                changed.append("name")
        if address is not None:
            new_addr = _clean_address(str(address))
            if new_addr and new_addr != (previous.get("address") or ""):
                rec["address"] = new_addr
                changed.append("address")
        if not changed:
            return rows, {"result": "unchanged", "fields": []}, False
        _adopt_history(rec, previous)
        rec["updated_at"] = datetime.now().isoformat(timespec="seconds")
        rows[i] = rec
        return rows, {"result": "updated", "fields": changed}, True

    return _with_customer_lock(mutate)


def update_fields(name: str, **fields) -> dict:
    """Set CRM fields on an existing customer. Contact fields untouched."""
    clean = clean_fields(fields)

    def mutate(rows):
        i = _find(rows, name)
        if i < 0:
            raise CustomerStoreError(f"No saved customer named {name!r}.")
        rec = dict(rows[i])
        previous = dict(rec)
        if "customer_type" in clean and not clean["customer_type"] and not needs_type(rec):
            raise CustomerStoreError("Customer type cannot be cleared once set.")
        for key, value in clean.items():
            #a blank that clears nothing is not written. A field the row never had (or holds null) stays as
            # it was, so a Save does not turn 11 empty fields into "" / in the file.
            if value in ("", [], None) and previous.get(key) in (None, "", []):
                continue
            rec[key] = value
        _adopt_history(rec, previous)
        if "tasks" in clean:
            rec["next_follow_up"] = _next_open_task(rec.get("tasks") or [])
        rec["updated_at"] = datetime.now().isoformat(timespec="seconds")
        rows[i] = rec
        return rows, rec, True

    return _with_customer_lock(mutate)


def add_customer(
    *,
    name: str,
    customer_type: str,
    phone: str = "",
    email: str = "",
    address: str = "",
    **fields,
) -> dict:
    """New previous/actual customer from the Customers page. Type is required."""
    clean_name = " ".join((name or "").split())
    if not clean_name:
        raise CustomerStoreError("Name is required.")
    ctype = _norm_choice("customer_type", customer_type)
    if not ctype:
        raise CustomerStoreError("Customer type is required for a new customer.")
    clean = clean_fields(fields)

    def mutate(rows):
        if _find(rows, clean_name) >= 0:
            raise CustomerStoreError(f"{clean_name} is already saved. Edit that row instead.")
        now = datetime.now().isoformat(timespec="seconds")
        rec = {
            "name": clean_name,
            "phone": (phone or "").strip(),
            "email": (email or "").strip(),
            "address": _clean_address(address),
            "created_at": now,
            "updated_at": now,
            "customer_type": ctype,
        }
        rec.update({k: v for k, v in clean.items() if v})
        _adopt_history(rec, rec)
        rows.append(rec)
        return rows, rec, True

    return _with_customer_lock(mutate)


def mark_follow_up_done(name: str, *, when=None) -> dict:
    """Follow-up panel 'Mark done': last_contact = today, due tasks closed.

 The old follow-up date is cleared. A later open task stays, and that date
 is copied back onto next_follow_up. The old note is not dropped.
 """
    from datetime import date as _d

    day = (when or _d.today()).isoformat()

    def mutate(rows):
        i = _find(rows, name)
        if i < 0:
            raise CustomerStoreError(f"No saved customer named {name!r}.")
        previous = dict(rows[i])
        rec = dict(previous)
        _adopt_history(rec, previous)
        old_due = str(previous.get("next_follow_up") or "").strip()[:10]
        tasks = []
        for task in rec.get("tasks") or []:
            item = dict(task)
            task_day = str(item.get("date") or "")[:10]
            if not item.get("done") and task_day and (task_day == old_due or task_day <= day):
                item["done"] = True
            tasks.append(item)
        rec["tasks"] = tasks
        rec["next_follow_up"] = _next_open_task(tasks)
        rec["last_contact"] = day
        rec["notes"] = str(rec.get("notes") if rec.get("notes") is not None else previous.get("notes") or "")
        rec["updated_at"] = datetime.now().isoformat(timespec="seconds")
        rows[i] = rec
        return rows, rec, True

    return _with_customer_lock(mutate)


def complete_task(name: str, *, when: str, text: str = "") -> dict:
    """Mark one open task done. Other tasks stay. The old note stays."""
    wanted_day = _norm_iso_day("task", when)
    wanted_text = " ".join(str(text or "").split())

    def mutate(rows):
        i = _find(rows, name)
        if i < 0:
            raise CustomerStoreError(f"No saved customer named {name!r}.")
        previous = dict(rows[i])
        rec = dict(previous)
        _adopt_history(rec, previous)
        found = False
        tasks = []
        for task in rec.get("tasks") or []:
            item = dict(task)
            same = str(item.get("date") or "") == wanted_day and (
                not wanted_text or str(item.get("text") or "") == wanted_text
            )
            if same and not item.get("done") and not found:
                item["done"] = True
                found = True
            tasks.append(item)
        if not found:
            raise CustomerStoreError("That task is not open.")
        rec["tasks"] = tasks
        rec["next_follow_up"] = _next_open_task(tasks)
        rec["notes"] = str(previous.get("notes") or "")
        rec["updated_at"] = datetime.now().isoformat(timespec="seconds")
        rows[i] = rec
        return rows, rec, True

    return _with_customer_lock(mutate)


def append_note(name: str, line: str, *, when=None) -> dict:
    text = " ".join(str(line or "").split())
    if not text:
        rows = load_customers()
        i = _find(rows, name)
        if i < 0:
            raise CustomerStoreError(f"No saved customer named {name!r}.")
        return rows[i]
    if when is None:
        from datetime import date as _d

        day = _d.today().isoformat()
    else:
        day = _note_day(when)

    def mutate(rows):
        i = _find(rows, name)
        if i < 0:
            raise CustomerStoreError(f"No saved customer named {name!r}.")
        previous = dict(rows[i])
        rec = dict(previous)
        old = str(rec.get("notes") or "").strip()
        if not isinstance(rec.get("note_log"), list):
            rec["note_log"] = [{"date": _note_day(previous.get("updated_at")), "text": old}] if old else []
        if not isinstance(rec.get("tasks"), list):
            _adopt_history(rec, previous)
            rec["notes"] = old
        rec["note_log"] = list(rec.get("note_log") or []) + [{"date": day, "text": text}]
        rec["notes"] = (old + "\n" + text).strip()
        if "next_follow_up" not in rec:
            rec["next_follow_up"] = str(previous.get("next_follow_up") or "")
        rec["updated_at"] = datetime.now().isoformat(timespec="seconds")
        rows[i] = rec
        return rows, rec, True

    return _with_customer_lock(mutate)


_CONTACT_FIELDS = ("phone", "email", "address")
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_IMPORT_HEADERS = {
    "name": "name",
    "customer": "name",
    "customer name": "name",
    "phone": "phone",
    "email": "email",
    "address": "address",
    "customer type": "customer_type",
    "type": "customer_type",
    "status": "status",
    "notes": "notes",
    "job type": "job_type",
    "lead source": "lead_source",
    "priority": "priority",
    "repeat": "repeat",
    "next follow-up": "next_follow_up",
    "next follow up": "next_follow_up",
    "last contact": "last_contact",
    "building": "building_portfolio",
    "building / portfolio": "building_portfolio",
    "email verified": "email_verified",
    "estimate link": "estimate_link",
}


def _person_excluded(name: str) -> bool:
    """A held name, same spelling rules as the follow-up list."""
    import followups

    return followups.excluded_person(name, followups.DEFAULT_EXCLUDE)


def _phone_keys(value: object) -> set[str]:
    """Last 10 digits of each number in the field. Short fragments do not match."""
    found: set[str] = set()
    for chunk in re.split(r"[;,/|]", str(value or "")):
        digits = re.sub(r"\D", "", chunk)
        if len(digits) == 11 and digits.startswith("1"):
            digits = digits[1:]
        if len(digits) >= 10:
            found.add(digits[-10:])
    return found


def _email_keys(value: object) -> set[str]:
    return {match.group(0).casefold() for match in _EMAIL_RE.finditer(str(value or ""))}


def _index_add(index: dict, keys: set[str], name: str) -> None:
    for key in keys:
        names = index.setdefault(key, [])
        if name not in names:
            names.append(name)


def _index_hits(index: dict, keys: set[str], anchor: str) -> list[str]:
    found: list[str] = []
    for key in keys:
        for person in index.get(key, []):
            if anchor and person.casefold() == anchor.casefold():
                continue
            if person not in found:
                found.append(person)
    return found


def _import_record(item: dict) -> dict:
    out: dict = {}
    for key, value in (item or {}).items():
        canon = _IMPORT_HEADERS.get(" ".join(str(key or "").split()).casefold())
        if canon:
            out[canon] = value
    return out


def parse_import_text(text: str, filename: str = "") -> list[dict]:
    """CSV or JSON customer rows. Does not read or write customers.json."""
    raw = text or ""
    if not raw.strip():
        raise CustomerStoreError("The import file is empty.")
    name = (filename or "").casefold()
    stripped = raw.lstrip()
    parsed = None
    if name.endswith(".json") or stripped[:1] in "[{":
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            if name.endswith(".json"):
                raise CustomerStoreError("That file is not a customer list.") from exc
            parsed = None
    if parsed is not None:
        if isinstance(parsed, dict):
            parsed = parsed.get("customers") or parsed.get("records") or []
        if not isinstance(parsed, list):
            raise CustomerStoreError("That file is not a customer list.")
        return [_import_record(item) for item in parsed if isinstance(item, dict) and _import_record(item).get("name")]
    reader = csv.DictReader(StringIO(raw))
    if not reader.fieldnames or not any(_IMPORT_HEADERS.get(" ".join(str(col or "").split()).casefold()) for col in reader.fieldnames):
        raise CustomerStoreError("The import file needs a header row with a name column.")
    rows = []
    for item in reader:
        rec = _import_record(item)
        if rec.get("name") and str(rec.get("name")).strip():
            rows.append(rec)
    if not rows:
        raise CustomerStoreError("The import file has no customer names.")
    return rows


def _fill_against(saved: dict, incoming: dict) -> tuple[dict, dict]:
    fields, fill = {}, {}
    for key, value in incoming.items():
        have = str(saved.get(key) or "").strip()
        if not value:
            fields[key] = "-"
        elif have:
            fields[key] = "keep" if have.casefold() != str(value).casefold() else "same"
        else:
            fields[key] = "fill"
            fill[key] = value
    if fields.get("email") not in ("fill",) and fields.get("email_verified") == "fill":
        fields["email_verified"] = "-"
        fill.pop("email_verified", None)
    return fields, fill


def import_caption(plan: list[dict]) -> str:
    """One dry-run line. Names appear only for the excluded rows."""
    counts: dict[str, int] = {}
    for item in plan or []:
        action = str(item.get("action") or "")
        counts[action] = counts.get(action, 0) + 1
    words = (
        ("new", "new"),
        ("fill", "to fill"),
        ("duplicate", "duplicates"),
        ("excluded", "excluded"),
        ("skip", "unchanged"),
    )
    parts = [f"{counts[key]} {label}" for key, label in words if counts.get(key)]
    text = ", ".join(parts) or "Nothing to import"
    excluded = [str(item.get("source_name") or "") for item in plan or [] if item.get("action") == "excluded"]
    if excluded:
        text += ". Excluded: " + ", ".join(name for name in excluded if name)
    return text


def _excluded_plan(name: str) -> dict:
    return {
        "source_name": name,
        "target": name,
        "action": "excluded",
        "fields": {},
        "values": {},
        "reason": "excluded",
    }


def plan_import(
    records: list[dict],
    *,
    aliases: dict | None = None,
    never_merge: list | None = None,
    existing: list[dict] | None = None,
) -> list[dict]:
    """Dry run. One plan row per record: new, fill, skip, duplicate, or excluded.

 Match = casefold name (after aliases). A phone or email that belongs to a
 different saved person is a duplicate and is not a write. Fill blanks only:
 a non-blank existing value is never overwritten (contact or CRM field).
 Dana and Sample Test are excluded.
 """
    rows = existing if existing is not None else load_customers()
    alias = {" ".join(k.split()).casefold(): " ".join(v.split()).casefold() for k, v in (aliases or {}).items()}
    blocked = {" ".join(n.split()).casefold() for pair in (never_merge or []) for n in pair}
    phones: dict[str, list[str]] = {}
    emails: dict[str, list[str]] = {}
    for row in rows:
        if _person_excluded(row.get("name") or ""):
            continue
        _index_add(phones, _phone_keys(row.get("phone")), row["name"])
        _index_add(emails, _email_keys(row.get("email")), row["name"])
    claimed_phones: dict[str, list[str]] = {}
    claimed_emails: dict[str, list[str]] = {}
    claimed_rows: dict[str, dict] = {}
    plan = []
    for raw in records:
        name = " ".join(str(raw.get("name") or "").split())
        if not name:
            raise CustomerStoreError("Import row without a name.")
        incoming = {k: str(raw.get(k) or "").strip() for k in _CONTACT_FIELDS}
        incoming.update(clean_fields({k: raw.get(k) for k in EXTRA_FIELDS if k in raw}))
        key = alias.get(name.casefold(), name.casefold())
        i = -1
        for j, row in enumerate(rows):
            if row["name"].casefold() == key:
                i = j
                break
        if _person_excluded(name) or (i >= 0 and _person_excluded(rows[i]["name"])):
            plan.append(_excluded_plan(name))
            continue
        anchor = rows[i]["name"] if i >= 0 else ""
        if not anchor:
            for existing_name in claimed_rows:
                if existing_name.casefold() == key:
                    anchor = existing_name
                    break
        phone_hits = _index_hits(phones, _phone_keys(incoming.get("phone")), anchor)
        phone_hits += [person for person in _index_hits(claimed_phones, _phone_keys(incoming.get("phone")), anchor) if person not in phone_hits]
        email_hits = _index_hits(emails, _email_keys(incoming.get("email")), anchor)
        email_hits += [person for person in _index_hits(claimed_emails, _email_keys(incoming.get("email")), anchor) if person not in email_hits]
        others = []
        for person in phone_hits + email_hits:
            if person not in others:
                others.append(person)
        if others:
            matches = []
            if anchor:
                matches.append(anchor)
            for person in others:
                if person not in matches:
                    matches.append(person)
            if phone_hits and email_hits:
                match_on = "phone and email"
            elif phone_hits:
                match_on = "phone"
            else:
                match_on = "email"
            plan.append({
                "source_name": name,
                "target": anchor or name,
                "action": "duplicate",
                "fields": {},
                "values": {},
                "incoming": incoming,
                "matches": matches,
                "match_on": match_on,
                "match_rows": {person: claimed_rows[person] for person in matches if person in claimed_rows},
            })
            continue
        if i < 0 and anchor and anchor in claimed_rows:
            fields, fill = _fill_against(claimed_rows[anchor], incoming)
            plan.append({
                "source_name": name,
                "target": anchor,
                "action": "fill" if fill else "skip",
                "fields": fields,
                "values": fill,
            })
            merged = dict(claimed_rows[anchor])
            merged.update(fill)
            claimed_rows[anchor] = merged
            _index_add(claimed_phones, _phone_keys(merged.get("phone")), anchor)
            _index_add(claimed_emails, _email_keys(merged.get("email")), anchor)
            continue
        if i < 0:
            fields = {k: ("new" if v else "-") for k, v in incoming.items()}
            plan.append({"source_name": name, "target": name, "action": "new", "fields": fields, "values": incoming})
            _index_add(claimed_phones, _phone_keys(incoming.get("phone")), name)
            _index_add(claimed_emails, _email_keys(incoming.get("email")), name)
            claimed_rows[name] = incoming
            continue
        target = rows[i]
        if name.casefold() in blocked and target["name"].casefold() != name.casefold():
            raise CustomerStoreError(f"never-merge name {name!r} matched {target['name']!r}")
        fields, fill = _fill_against(target, incoming)
        plan.append({
            "source_name": name,
            "target": target["name"],
            "action": "fill" if fill else "skip",
            "fields": fields,
            "values": fill,
        })
    return plan


def choose_import_target(item: dict, target: str, *, existing: list[dict] | None = None) -> dict:
    """Turn one duplicate row into a fill against the person he picked. Blanks only."""
    if item.get("action") != "duplicate":
        raise CustomerStoreError("Pick a person only for a duplicate row.")
    wanted = " ".join(str(target or "").split())
    allowed = [" ".join(str(name).split()) for name in (item.get("matches") or [])]
    match = next((name for name in allowed if name.casefold() == wanted.casefold()), "")
    if not match:
        raise CustomerStoreError(f"{wanted or 'That name'} is not one of the matches.")
    if _person_excluded(match):
        raise CustomerStoreError(f"{match} is excluded.")
    rows = existing if existing is not None else load_customers()
    i = _find(rows, match)
    if i >= 0:
        saved = rows[i]
    else:
        saved = dict((item.get("match_rows") or {}).get(match) or {})
        saved["name"] = match
    incoming = dict(item.get("incoming") or {})
    fields, fill = _fill_against(saved, incoming)
    return {
        "source_name": item.get("source_name") or match,
        "target": saved["name"],
        "action": "fill" if fill else "skip",
        "fields": fields,
        "values": fill,
    }


def apply_import(plan: list[dict]) -> int:
    """Write a plan_import result in ONE locked write (one.bak). Returns rows touched."""
    now = datetime.now().isoformat(timespec="seconds")

    def mutate(rows):
        touched = 0
        for item in plan:
            if item.get("action") not in ("new", "fill"):
                continue
            vals = dict(item["values"])
            if "address" in vals and vals["address"]:
                vals["address"] = _clean_address(vals["address"])
            i = _find(rows, item["target"])
            if item["action"] == "new":
                if i >= 0:
                    raise CustomerStoreError(f"{item['target']} appeared since the dry run. Re-run the dry run.")
                rec = {"name": item["target"], "phone": vals.get("phone", ""), "email": vals.get("email", ""),
                       "address": vals.get("address", ""), "created_at": now, "updated_at": now}
                rec.update({k: v for k, v in vals.items() if k in EXTRA_FIELDS and v})
                rows.append(rec)
            else:
                if i < 0:
                    raise CustomerStoreError(f"{item['target']} is gone since the dry run. Re-run the dry run.")
                previous = dict(rows[i])
                rec = dict(previous)
                for k, v in vals.items():
                    if str(rec.get(k) or "").strip():
                        raise CustomerStoreError(f"{rec['name']}.{k} is no longer blank. Re-run the dry run.")
                    rec[k] = v
                _adopt_history(rec, previous)
                rec["updated_at"] = now
                rows[i] = rec
            touched += 1
        return rows, touched, bool(touched)

    return _with_customer_lock(mutate)


def clean_contact(phone: object = None, email: object = None) -> dict:
    """Phone / email as stored. None is left out (untouched). Blank clears. An email with no address in it refuses."""
    out: dict = {}
    if phone is not None:
        out["phone"] = " ".join(str(phone).split())
    if email is not None:
        text = " ".join(str(email).split())
        if text and not _EMAIL_RE.search(text):
            raise CustomerStoreError(f"{text} is not an email address.")
        out["email"] = text
    return out


def set_contact(name: str, *, phone: object = None, email: object = None) -> dict:
    """Customers page: set, change or clear one saved customer's phone and email.

 Same record the Estimator form saves to. Never adds a row: an unknown name refuses. Blank CLEARS (unlike
 upsert_customer). Address and every CRM field are untouched. No write when nothing changes.
 """
    clean = clean_contact(phone, email)

    def mutate(rows):
        i = _find(rows, name)
        if i < 0:
            raise CustomerStoreError(f"No saved customer named {name!r}.")
        rec = dict(rows[i])
        if all((rec.get(key) or "") == value for key, value in clean.items()):
            return rows, rec, False
        previous = dict(rec)
        rec.update(clean)
        _adopt_history(rec, previous)
        rec["updated_at"] = datetime.now().isoformat(timespec="seconds")
        rows[i] = rec
        return rows, rec, True

    return _with_customer_lock(mutate)


def set_address(name: str, address: str) -> dict:
    """Customers page: set, change or clear one customer's stored address.

 Unlike upsert_customer (where a blank address means keep), blank here CLEARS
 it. The value is stored in the same display_address form as quote-time
 saves. Phone, email and every CRM field are untouched. No-op (no write) when
 the cleaned value equals what is stored. Internal only: never printed beyond
 the existing customer header.
 """
    def mutate(rows):
        i = _find(rows, name)
        if i < 0:
            raise CustomerStoreError(f"No saved customer named {name!r}.")
        previous = dict(rows[i])
        rec = dict(previous)
        new = _clean_address(address)
        if new == (rec.get("address") or ""):
            return rows, rec, False
        rec["address"] = new
        _adopt_history(rec, previous)
        rec["updated_at"] = datetime.now().isoformat(timespec="seconds")
        rows[i] = rec
        _write_customers({"customers": rows}, locked=True)
        return rows, rec, False

    return _with_customer_lock(mutate)
