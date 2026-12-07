"""Per-job punch list, crew work days, and read-only document index.

Sidecars live in the work folder (parent of estimates/invoices) — same level as
close.txt / NOTES.txt. No new books drawers. Does not move files.
"""

from __future__ import annotations

import json
import uuid

from json_file import replace_json
from datetime import date, datetime
from pathlib import Path
from typing import Optional

from saved_estimates import parse_follow_up_on

PUNCH_FILENAME = "punch_list.json"
CALLBACKS_FILENAME = "callbacks.json"
WORK_DATES_FILENAME = "work_dates.json"
COST_FILENAME = "job_cost.json"
DOC_SUFFIXES = (".pdf", ".xlsx")
PHOTO_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp")


def work_folder_from_xlsx(xlsx_path: Path) -> Path:
    """Work / inner folder that owns estimates/ or invoices/ for this sheet."""
    path = Path(xlsx_path)
    parent = path.parent
    if parent.name in {"estimates", "invoices"}:
        return parent.parent
    return parent


def house_folder_from_work(work_dir: Path) -> Path:
    """House job folder when work_dir is an inner; else work_dir itself."""
    if work_dir.parent.name == "jobs":
        return work_dir
    if work_dir.parent.parent.name == "jobs":
        return work_dir.parent
    return work_dir


def _atomic_write(path: Path, payload: dict) -> None:
    replace_json(path, payload)


def _load_json(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return {}
    return raw if isinstance(raw, dict) else {}


# --- Punch list / warranty -------------------------------------------------


def punch_list_path(work_dir: Path) -> Path:
    return Path(work_dir) / PUNCH_FILENAME


def _normalize_punch_item(raw: object) -> Optional[dict]:
    if not isinstance(raw, dict):
        return None
    text = " ".join(str(raw.get("text") or "").split())
    if not text:
        return None
    item_id = str(raw.get("id") or "").strip() or uuid.uuid4().hex[:12]
    due = parse_follow_up_on(raw.get("due_on") or raw.get("follow_up_on"))
    done = bool(raw.get("done"))
    done_on = parse_follow_up_on(raw.get("done_on"))
    created = str(raw.get("created_at") or "").strip()
    return {
        "id": item_id,
        "text": text,
        "due_on": due.isoformat() if due else "",
        "done": done,
        "done_on": done_on.isoformat() if done_on else "",
        "created_at": created,
    }


def load_punch_list(work_dir: Path) -> list[dict]:
    """Return punch items for a work folder (empty if missing/corrupt)."""
    data = _load_json(punch_list_path(work_dir))
    items = data.get("items") if isinstance(data.get("items"), list) else []
    out: list[dict] = []
    for raw in items:
        item = _normalize_punch_item(raw)
        if item:
            out.append(item)
    return out


def save_punch_list(work_dir: Path, items: list[dict]) -> Path:
    cleaned: list[dict] = []
    for raw in items or []:
        item = _normalize_punch_item(raw)
        if item:
            cleaned.append(item)
    path = punch_list_path(work_dir)
    _atomic_write(path, {"items": cleaned, "updated_at": datetime.now().isoformat(timespec="seconds")})
    return path


def add_punch_item(
    work_dir: Path,
    text: str,
    *,
    due_on: object = None,
) -> dict:
    items = load_punch_list(work_dir)
    due = parse_follow_up_on(due_on)
    item = {
        "id": uuid.uuid4().hex[:12],
        "text": " ".join(str(text or "").split()),
        "due_on": due.isoformat() if due else "",
        "done": False,
        "done_on": "",
        "created_at": datetime.now().isoformat(timespec="seconds"),
    }
    if not item["text"]:
        raise ValueError("Punch item text is empty.")
    items.append(item)
    save_punch_list(work_dir, items)
    return item


def set_punch_done(work_dir: Path, item_id: str, done: bool = True) -> Optional[dict]:
    items = load_punch_list(work_dir)
    want = str(item_id or "").strip()
    found = None
    for item in items:
        if item["id"] == want:
            item["done"] = bool(done)
            item["done_on"] = date.today().isoformat() if done else ""
            found = item
            break
    if found is None:
        return None
    save_punch_list(work_dir, items)
    return found


def set_punch_text(work_dir: Path, item_id: str, text: str) -> Optional[dict]:
    """Replace the wording of one punch item. The id stays. Empty text is refused."""
    items = load_punch_list(work_dir)
    want = str(item_id or "").strip()
    cleaned = " ".join(str(text or "").split())
    if not cleaned:
        raise ValueError("Punch item text is empty.")
    found = None
    for item in items:
        if item["id"] == want:
            item["text"] = cleaned
            found = item
            break
    if found is None:
        return None
    save_punch_list(work_dir, items)
    return found


def set_punch_due(work_dir: Path, item_id: str, due_on: object) -> Optional[dict]:
    items = load_punch_list(work_dir)
    want = str(item_id or "").strip()
    due = parse_follow_up_on(due_on)
    found = None
    for item in items:
        if item["id"] == want:
            item["due_on"] = due.isoformat() if due else ""
            found = item
            break
    if found is None:
        return None
    save_punch_list(work_dir, items)
    return found


def remove_punch_item(work_dir: Path, item_id: str) -> bool:
    items = load_punch_list(work_dir)
    want = str(item_id or "").strip()
    kept = [i for i in items if i["id"] != want]
    if len(kept) == len(items):
        return False
    save_punch_list(work_dir, kept)
    return True


def punch_due_items(
    work_dir: Path, *, today: Optional[date] = None
) -> list[dict]:
    """Open punch items whose due_on is today or overdue (follow_up_on pattern)."""
    from saved_estimates import is_follow_up_due

    today = today or date.today()
    return [
        i
        for i in load_punch_list(work_dir)
        if not i.get("done") and is_follow_up_due(i.get("due_on"), today=today)
    ]


# --- Callbacks after a job is closed ---------------------------------------


def callbacks_path(work_dir: Path) -> Path:
    return Path(work_dir) / CALLBACKS_FILENAME


def _normalize_callback(raw: object) -> Optional[dict]:
    if not isinstance(raw, dict):
        return None
    problem = " ".join(str(raw.get("problem") or "").split())
    called = parse_follow_up_on(raw.get("called_on"))
    if not problem or called is None:
        return None
    warranty_raw = raw.get("warranty_until")
    warranty = ""
    if warranty_raw is not None and str(warranty_raw).strip():
        parsed = parse_follow_up_on(warranty_raw)
        if parsed is None:
            return None
        warranty = parsed.isoformat()
    return {
        "id": str(raw.get("id") or "").strip() or uuid.uuid4().hex[:12],
        "problem": problem,
        "called_on": called.isoformat(),
        "warranty_until": warranty,
        "done": bool(raw.get("done")),
        "done_on": parse_follow_up_on(raw.get("done_on")).isoformat() if parse_follow_up_on(raw.get("done_on")) else "",
    }


def load_callbacks(work_dir: Path) -> list[dict]:
    """Callback rows for one work folder. Empty when the file is missing."""
    data = _load_json(callbacks_path(work_dir))
    items = data.get("items") if isinstance(data.get("items"), list) else []
    out: list[dict] = []
    for raw in items:
        item = _normalize_callback(raw)
        if item:
            out.append(item)
    return out


def save_callbacks(work_dir: Path, items: list[dict]) -> Path:
    cleaned: list[dict] = []
    for raw in items or []:
        item = _normalize_callback(raw)
        if item:
            cleaned.append(item)
    path = callbacks_path(work_dir)
    _atomic_write(path, {"items": cleaned})
    return path


def add_callback(
    work_dir: Path,
    problem: str,
    called_on: object,
    warranty_until: object = "",
) -> dict:
    """Save one callback. Does not change a quote, an invoice, or a status."""
    text = " ".join(str(problem or "").split())
    if not text:
        raise ValueError("Enter what went wrong.")
    called = parse_follow_up_on(called_on)
    if called is None:
        raise ValueError("Enter the date the customer called as YYYY-MM-DD.")
    warranty = ""
    if warranty_until is not None and str(warranty_until).strip():
        parsed = parse_follow_up_on(warranty_until)
        if parsed is None:
            raise ValueError("Enter the warranty date as YYYY-MM-DD, or leave it blank.")
        warranty = parsed.isoformat()
    items = load_callbacks(work_dir)
    item = {
        "id": uuid.uuid4().hex[:12],
        "problem": text,
        "called_on": called.isoformat(),
        "warranty_until": warranty,
        "done": False,
        "done_on": "",
    }
    items.append(item)
    save_callbacks(work_dir, items)
    return item


def set_callback_done(work_dir: Path, item_id: str, done: bool = True) -> Optional[dict]:
    items = load_callbacks(work_dir)
    want = str(item_id or "").strip()
    found = None
    for item in items:
        if item["id"] == want:
            item["done"] = bool(done)
            item["done_on"] = date.today().isoformat() if done else ""
            found = item
            break
    if found is None:
        raise ValueError("That callback is not on this job.")
    save_callbacks(work_dir, items)
    return found


def warranty_flag(item: dict, today: Optional[date] = None) -> str:
    """Blank warranty date means no window. A date in the past is a flag only."""
    text = str((item or {}).get("warranty_until") or "").strip()
    if not text:
        return ""
    day = parse_follow_up_on(text)
    if day is None:
        return ""
    clock = today or date.today()
    if isinstance(clock, datetime):
        clock = clock.date()
    if clock > day:
        return "Past the warranty date."
    return ""


def open_callbacks(records: list | None, *, today: Optional[date] = None) -> list[dict]:
    """Open callbacks on these jobs, including jobs already marked closed."""
    clock = today or date.today()
    if isinstance(clock, datetime):
        clock = clock.date()
    found: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for rec in records or []:
        if not isinstance(rec, dict):
            continue
        xlsx = rec.get("xlsx")
        if not xlsx:
            continue
        work = work_folder_from_xlsx(Path(xlsx))
        for item in load_callbacks(work):
            if item.get("done"):
                continue
            key = (str(work), item["id"])
            if key in seen:
                continue
            seen.add(key)
            found.append({
                "id": item["id"],
                "work_dir": str(work),
                "xlsx": str(xlsx),
                "customer": " ".join(str(rec.get("customer_name") or rec.get("last_name") or "").split()),
                "job": " ".join(str(rec.get("job") or rec.get("work") or "").split()),
                "status": " ".join(str(rec.get("status") or "").split()),
                "problem": item["problem"],
                "called_on": item["called_on"],
                "warranty_until": item["warranty_until"],
                "flag": warranty_flag(item, clock),
            })
    found.sort(key=lambda row: (row["called_on"], row["customer"].casefold(), row["problem"].casefold()))
    return found


# --- Crew work-day marks ---------------------------------------------------


def work_dates_path(work_dir: Path) -> Path:
    return Path(work_dir) / WORK_DATES_FILENAME


def load_work_dates(work_dir: Path) -> list[str]:
    """Sorted unique YYYY-MM-DD field work days for this work folder."""
    data = _load_json(work_dates_path(work_dir))
    raw = data.get("dates") if isinstance(data.get("dates"), list) else []
    dates: set[str] = set()
    for value in raw:
        parsed = parse_follow_up_on(value)
        if parsed:
            dates.add(parsed.isoformat())
    return sorted(dates)


def save_work_dates(work_dir: Path, dates: list[object]) -> Path:
    cleaned: set[str] = set()
    for value in dates or []:
        parsed = parse_follow_up_on(value)
        if parsed:
            cleaned.add(parsed.isoformat())
    path = work_dates_path(work_dir)
    _atomic_write(
        path,
        {
            "dates": sorted(cleaned),
            "updated_at": datetime.now().isoformat(timespec="seconds"),
        },
    )
    return path


def add_work_date(work_dir: Path, day: object) -> list[str]:
    parsed = parse_follow_up_on(day)
    if parsed is None:
        raise ValueError("Work day must be YYYY-MM-DD.")
    dates = set(load_work_dates(work_dir))
    dates.add(parsed.isoformat())
    save_work_dates(work_dir, sorted(dates))
    return sorted(dates)


def remove_work_date(work_dir: Path, day: object) -> list[str]:
    parsed = parse_follow_up_on(day)
    dates = set(load_work_dates(work_dir))
    if parsed:
        dates.discard(parsed.isoformat())
    save_work_dates(work_dir, sorted(dates))
    return sorted(dates)


def work_dates_for_xlsx(xlsx_path: Path) -> list[str]:
    return load_work_dates(work_folder_from_xlsx(xlsx_path))


# --- Job document index (read-only) ----------------------------------------


def _skip_doc_name(name: str) -> bool:
    return (
        name.startswith("._")
        or name.startswith("~$")
        or name.startswith(".~")
        or name.startswith(".")
    )


def list_job_documents(work_dir: Path) -> list[dict]:
    """PDFs/xlsx already in estimates/, invoices/, and work root. Read-only.

 Does not invent folders, does not move files, does not recurse into
 photos/videos/receipts/etc.
 """
    root = Path(work_dir)
    if not root.is_dir():
        return []
    found: list[dict] = []
    zones = [
        ("root", root),
        ("estimates", root / "estimates"),
        ("invoices", root / "invoices"),
    ]
    for zone, folder in zones:
        if not folder.is_dir():
            continue
        try:
            children = list(folder.iterdir())
        except OSError:
            continue
        for path in children:
            if not path.is_file():
                continue
            if _skip_doc_name(path.name):
                continue
            suffix = path.suffix.casefold()
            if suffix not in DOC_SUFFIXES:
                continue
            # Sidecar JSON next to xlsx is not a customer doc
            if suffix == ".xlsx" and path.name.casefold().endswith(".emc.xlsx"):
                continue
            found.append(
                {
                    "path": path,
                    "name": path.name,
                    "zone": zone,
                    "suffix": suffix.lstrip("."),
                    "mtime": path.stat().st_mtime if path.exists() else 0,
                }
            )
    found.sort(key=lambda r: (r["zone"], r["name"].casefold()))
    return found


def list_job_documents_for_xlsx(xlsx_path: Path) -> list[dict]:
    return list_job_documents(work_folder_from_xlsx(xlsx_path))


def job_cost_path(work_dir: Path) -> Path:
    return Path(work_dir) / COST_FILENAME


def _as_days(value: object):
    """Positive day count. Blank or zero means not entered."""
    from money import money

    if value is None or isinstance(value, bool) or value == "":
        return None
    got = money(value)
    if got is None or got <= 0:
        return None
    return got


def _as_materials(value: object):
    """Material dollars. Blank means not entered. Zero is a real figure."""
    from money import money

    if value is None or isinstance(value, bool) or value == "":
        return None
    got = money(value)
    if got is None or got < 0:
        return None
    return got


def sold_total_from_snapshot(snap: dict | None):
    """Read the sold total off an estimate sidecar. Does not open the xlsx."""
    from money import money

    if not isinstance(snap, dict):
        return None
    total = snap.get("selected_total")
    if total in (None, ""):
        sheet = snap.get("sheet_data") if isinstance(snap.get("sheet_data"), dict) else {}
        total = sheet.get("avg_formula")
    return money(total)


def load_job_cost(work_dir: Path) -> dict:
    """Days and material dollars typed for this work folder. Missing file → blanks."""
    data = _load_json(job_cost_path(work_dir))
    return {
        "days": _as_days(data.get("days")),
        "materials": _as_materials(data.get("materials")),
    }


def save_job_cost(work_dir: Path, *, days: object, materials: object) -> Path:
    """Write job_cost.json only. Never touches the estimate xlsx or its total."""
    from money import money

    if materials not in (None, "") and not isinstance(materials, bool):
        parsed = money(materials)
        if parsed is not None and parsed < 0:
            raise ValueError("Materials spent cannot be negative.")
    day_n = _as_days(days)
    mat_n = _as_materials(materials)
    path = job_cost_path(work_dir)
    _atomic_write(
        path,
        {
            "days": None if day_n is None else format(day_n, "f"),
            "materials": None if mat_n is None else format(mat_n, "f"),
            "updated_at": datetime.now().isoformat(timespec="seconds"),
        },
    )
    return path


def per_day(sold: object, materials: object, days: object):
    """(sold − materials) ÷ days. None until sold, materials, and days are all set."""
    from money import money

    sold_n = money(sold)
    mat_n = _as_materials(materials)
    day_n = _as_days(days)
    if sold_n is None or mat_n is None or day_n is None:
        return None
    return money((sold_n - mat_n) / day_n)


def list_job_photos(work_dir: Path) -> list[dict]:
    """Pictures already in the work folder's photos/ directory. Read-only.

 One level only. Does not create the folder, does not move files, and does
 not look in estimates/ or invoices/.
 """
    folder = Path(work_dir) / "photos"
    if not folder.is_dir():
        return []
    found: list[dict] = []
    try:
        children = list(folder.iterdir())
    except OSError:
        return []
    for path in children:
        if not path.is_file() or _skip_doc_name(path.name):
            continue
        suffix = path.suffix.casefold()
        if suffix not in PHOTO_SUFFIXES:
            continue
        found.append(
            {
                "path": path,
                "name": path.name,
                "suffix": suffix.lstrip("."),
                "mtime": path.stat().st_mtime if path.exists() else 0,
            }
        )
    found.sort(key=lambda r: r["name"].casefold())
    return found


def list_job_photos_for_xlsx(xlsx_path: Path) -> list[dict]:
    return list_job_photos(work_folder_from_xlsx(xlsx_path))
