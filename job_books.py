"""Save estimates/invoices into RemediationTech job folders.

The shop-computer master lives in the configured books folder. An optional external drive is the clone (backup).
Saves succeed if the backup drive is unplugged; the clone is skipped with a warning.
Tests may set TRT_BOOKS_ROOT (and TRT_BOOKS_CLONE / TRT_BOOKS_LOCAL).

books_config.json (books_root) or TRT_BOOKS_ROOT picks the folder. A blank
setting does not guess a default books path. The lab tree uses
lab-trial/books-sandbox when nothing is set.

Only the configured shop books folder is copied to the backup drive. A caller that passes
a temp directory or a sandbox keeps the file there. The lab sandbox is
not the the shop computer master, so it is not auto-cloned.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import pwd
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from datetime import date
from io import BytesIO
from pathlib import Path
from typing import Optional

def _shared_books_dir() -> Path:
    """``books/`` next to the app. Lab is two levels down; live is one."""
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidate = parent / "books" / "atomic_io.py"
        if candidate.is_file():
            return candidate.parent
    vendored = here.parent / "vendor" / "atomic_io.py"  # clean repo copy
    if vendored.is_file():
        return vendored.parent
    raise ImportError(f"books/atomic_io.py not found above {here}")


_BOOKS_DIR = _shared_books_dir()
if str(_BOOKS_DIR) not in sys.path:
    sys.path.append(str(_BOOKS_DIR))
import atomic_io

atomic_write_text = atomic_io.atomic_write_text
atomic_write_bytes = atomic_io.atomic_write_bytes
job_lock = atomic_io.job_lock

log = logging.getLogger("job_books")
# Filled by the close-tab sync/backfill. Each item is {path, reason}.
LAST_CLOSE_TAB_SKIPS: list[dict[str, str]] = []
_JOB_KEY_RE = re.compile(r"^[A-Za-z0-9-]+(_[A-Za-z0-9-]+)?$")

from test_paths import is_test_label, sandbox as test_sandbox

try:
    from openpyxl import load_workbook
    from openpyxl.styles import Alignment, Font
except ImportError:  # pragma: no cover
    load_workbook = None  # type: ignore
    Alignment = Font = None  # type: ignore

BACKUP_DRIVE_LABEL = "ExternalBackup"
BOOKS_DIRNAME = "RemediationTech"
CLONE_SKIP_MSG = "Backup drive clone skipped (unplugged)"
_clone_last_message = ""
CLOSE_FIELDS = (
    "job_key",
    "last_name",
    "status",
    "billed",
    "paid",
    "balance",
    "materials",
    "other",
    "remainder",
    "confirmed_id",
    "job_type",
    "applied_entry_ids",
)
SPECIAL_KEYS = (
    "OVERHEAD-truck",
    "OVERHEAD-insurance",
    "OVERHEAD-internet",
    "OVERHEAD-tax",
    "OVERHEAD-phone",
    "OVERHEAD-license",
    "OVERHEAD-bank",
    "OVERHEAD-software",
    "ADVERTISING",
    "GEAR-ads",
    "TOOLS",
    "EBAY",
)
# HD / Qwen key → year/overhead/<bucket>. Not a customer job.
OVERHEAD_BUCKETS = {
    "OVERHEAD-truck": "truck",
    "OVERHEAD-insurance": "insurance",
    "OVERHEAD-internet": "internet",
    "OVERHEAD-tax": "tax",
    "OVERHEAD-phone": "phone",
    "OVERHEAD-license": "license",
    "OVERHEAD-bank": "bank",
    "OVERHEAD-software": "software",
    "ADVERTISING": "advertising",
    "GEAR-ads": "gear-ads",
    "TOOLS": "tools",
    "EBAY": "ebay",
}
JOB_SUBFOLDERS = ("estimates", "invoices")
# Leftover names only — never mkdir these inside a job (Ed/the owner's assistant lock 2026-09-10).
JOB_FORBIDDEN_DRAWERS = (
    "photos",
    "videos",
    "pictures",
    "images",
    "docs",
    "overhead",
    "receipts",
)
YEAR_TOP_FOLDERS = ("jobs", "overhead", "_imports")
IMPORT_SUBFOLDERS = (
    "HD-Pro",
    "Card",
    "Sams",
    "Amazon",
    "ExampleCU",
    "VENMO",
    "other",
    "qwen-answers",
    "confirmed",
)
OVERHEAD_BASICS = (
    "truck",
    "insurance",
    "tools",
    "advertising",
    "gear-ads",
    "phone",
    "internet",
    "license",
    "bank",
    "software",
)
# Old drop names → _imports subfolder (one-cycle migration).
_IMPORT_MIGRATE = {
    "HD-Pro": "HD-Pro",
    "Amazon": "Amazon",
    "qwen-answers": "qwen-answers",
    "Card": "Card",
    "Card": "Card",
    "ExampleCU": "ExampleCU",
    "Sams card": "Sams",
    "Sams": "Sams",
    "old booking": "other",
    "Bank": "other",
    "Other-vendors": "other",
    "other": "other",
    "confirmed": "confirmed",
}
_NOT_INNER = {
    "estimates",
    "invoices",
    "overhead",
    "photos",
    "videos",
    "pictures",
    "images",
    "docs",
    "receipts",
    "card",
    "hd-pro",
    "other",
    "_mac-numbers",
}
# Core customer work-type words. "bath" is a spoken alias for "bathroom".
_WORK_TYPE_WORDS = (
    "kitchen",
    "basement",
    "bathroom",
    "renovation",
    "punch",
    "lvp",
    "stucco",
    "electrical",
)
# Spoken aliases → canonical work-folder slug (shower → bathroom).
_WORK_TYPE_ALIASES = {"bath": "bathroom", "shower": "bathroom"}
JOB_TYPES = _WORK_TYPE_WORDS + SPECIAL_KEYS
NEIGHBORHOODS = (
    "North-Sample",
    "East-Example",
    "West-Demoville",
    "South-Example",
    "Sample-Hills",
    "Example-Park",
    "Sample-Ridge",
    "Example-Meadows",
    "Sample-Woods",
    "Example-Crossing",
    "Sample-Point",
    "Example-Heights",
    "Sample-Center",
    "Exampleton",
)
MONTHS = tuple(f"{n:02d}" for n in range(1, 13))
MONTH_LABELS = (
    "01 · Jan",
    "02 · Feb",
    "03 · Mar",
    "04 · Apr",
    "05 · May",
    "06 · Jun",
    "07 · Jul",
    "08 · Aug",
    "09 · Sep",
    "10 · Oct",
    "11 · Nov",
    "12 · Dec",
)


# The app reloads this module on every Streamlit rerun. Defining the class
# again would be a new type, and the Invoices handlers would miss it.
if not isinstance(globals().get("JobBooksError"), type):
    class JobBooksError(RuntimeError):
        """backup drive missing or a books save failed. Show this to Ed. Do not pretend success."""


if not isinstance(globals().get("LiveBooksWrite"), type):
    class LiveBooksWrite(Exception):
        """A test tried to write under the real jobs root, or to copy onto it.

 Nothing was written. Not a JobBooksError. Screens catch that for
 ordinary save problems. This one must stay visible in the suite.
 """


def _lsblk_mounts() -> list[tuple[str, str]]:
    try:
        raw = subprocess.check_output(
            ["lsblk", "-J", "-o", "LABEL,MOUNTPOINT"],
            text=True,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.CalledProcessError):
        return []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return []
    found: list[tuple[str, str]] = []

    def walk(nodes: list) -> None:
        for node in nodes:
            label = str(node.get("label") or node.get("LABEL") or "").strip()
            mount = str(node.get("mountpoint") or node.get("MOUNTPOINT") or "").strip()
            if label and mount:
                found.append((label, mount))
            kids = node.get("children") or []
            if kids:
                walk(kids)

    walk(data.get("blockdevices") or [])
    return found


def detect_backup_drive_mount() -> Optional[Path]:
    """Return the external backup drive mount point, or None if unplugged."""
    for label, mount in _lsblk_mounts():
        if label == BACKUP_DRIVE_LABEL and mount:
            return Path(mount)
    user = os.environ.get("USER") or "user"
    for cand in (
        Path(f"/media/{user}/{BACKUP_DRIVE_LABEL}"),
        Path(f"/media/user/{BACKUP_DRIVE_LABEL}"),
    ):
        if cand.is_dir():
            return cand
    return None


def _is_lab_tree() -> bool:
    """True on the lab app. A lab tree must not default to the live books."""
    flag = os.environ.get("ESTIMATOR_LAB", "").strip().lower()
    if flag in {"1", "true", "yes", "on"}:
        return True
    return "lab-trial" in {part.casefold() for part in Path(__file__).resolve().parent.parts}


def books_config_path() -> Path:
    override = os.environ.get("TRT_BOOKS_CONFIG", "").strip()
    if override:
        return Path(override)
    return Path(__file__).resolve().parent / "books_config.json"


def load_books_config() -> dict:
    path = books_config_path()
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {}
    return raw if isinstance(raw, dict) else {}


def default_books_root() -> Optional[Path]:
    """Lab sandbox when this tree is the lab. Otherwise nothing is guessed."""
    if not _is_lab_tree():
        return None
    here = Path(__file__).resolve().parent
    if here.name == "estimator" and here.parent.name.casefold() == "lab-trial":
        return here.parent / "books-sandbox"
    return here / "books-sandbox"


def _resolved_dir(path: Path) -> Path:
    try:
        return Path(path).expanduser().resolve()
    except OSError:
        return Path(os.path.abspath(os.path.expanduser(str(path))))


def _is_under(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True


def _home_dirs() -> list[Path]:
    """Real home plus HOME. Tests sometimes point HOME at a temp dir."""
    found: list[Path] = []
    try:
        found.append(Path(pwd.getpwuid(os.getuid()).pw_dir))
    except (KeyError, OSError, AttributeError):
        pass
    env_home = os.environ.get("HOME", "").strip()
    if env_home:
        found.append(Path(env_home))
    try:
        found.append(Path.home())
    except RuntimeError:
        pass
    unique: list[Path] = []
    seen: set[str] = set()
    for home in found:
        key = str(_resolved_dir(home))
        if key in seen:
            continue
        seen.add(key)
        unique.append(home)
    return unique


def live_books_path(path: Path) -> bool:
    """True for the the shop computer jobs folder or a mounted backup drive books tree.

 A temp directory is never live, even when a test names it ``external backup drive``.
 ``~/Documents/TEST`` is the throwaway topic folder, not the the shop computer master.
 """
    resolved = _resolved_dir(path)
    temp = _resolved_dir(Path(tempfile.gettempdir()))
    if resolved == temp or _is_under(resolved, temp):
        return False
    for home in _home_dirs():
        books = _resolved_dir(home / "Documents" / "RemediationTech")
        if resolved == books or _is_under(resolved, books):
            return True
        test_docs = _resolved_dir(home / "Documents" / "TEST")
        if resolved == test_docs or _is_under(resolved, test_docs):
            return False
    parts = resolved.parts
    if len(parts) >= 4 and parts[1] == "media" and "external backup drive" in parts:
        return True
    if len(parts) >= 3 and parts[1] == "srv" and parts[2] == "backup drive":
        return True
    return False


def _throwaway_root(path: Path) -> bool:
    """Temp dirs, ~/Documents/TEST, and the lab books-sandbox are not the shop computer."""
    resolved = _resolved_dir(path)
    temp = _resolved_dir(Path(tempfile.gettempdir()))
    if resolved == temp or _is_under(resolved, temp):
        return True
    for home in _home_dirs():
        test_docs = _resolved_dir(home / "Documents" / "TEST")
        if resolved == test_docs or _is_under(resolved, test_docs):
            return True
    return "books-sandbox" in resolved.parts


def _same_folder(left: Path, right: Path) -> bool:
    return _resolved_dir(left) == _resolved_dir(right)


def _flag_on(name: str) -> bool:
    import env_switch

    return env_switch.on(name)


def _in_test_mode() -> bool:
    """True when this call is on the stack of a unit test.

 The live app does not import unittest, so a normal save stops there
 and does not walk the stack.
 """
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return True
    if "unittest" not in sys.modules:
        return False
    case = sys.modules["unittest"].TestCase
    frame = sys._getframe()
    while frame is not None:
        self_obj = frame.f_locals.get("self")
        if isinstance(self_obj, case):
            return True
        frame = frame.f_back
    return False


def under_real_jobs_root(path: Path) -> bool:
    """True for the the shop computer jobs tree or a job folder on a real backup drive."""
    resolved = _resolved_dir(path)
    for home in _home_dirs():
        books = _resolved_dir(home / "Documents" / "RemediationTech")
        try:
            rel = resolved.relative_to(books)
        except ValueError:
            continue
        if "jobs" in rel.parts:
            return True
    if not live_books_path(resolved):
        return False
    return "jobs" in resolved.parts


def guard_real_jobs_write(path: Path) -> None:
    """Refuse to create or change a file under the real jobs root during tests."""
    target = Path(path)
    if not under_real_jobs_root(target):
        return
    if not _in_test_mode():
        return
    raise LiveBooksWrite(
        "Refusing to write under the real jobs root during tests: " + str(target)
    )


def _ignored_live_setting(path: Path) -> bool:
    """Tests set TRT_BOOKS_IGNORE_LIVE so a sim config cannot select the the shop computer folder."""
    return _flag_on("TRT_BOOKS_IGNORE_LIVE") and live_books_path(path)


def _blocks_live_clone(base: Path, dest: Path) -> bool:
    """Block a temp, test, or sandbox tree from landing on the shop computer or the real backup drive.

 The configured the shop computer folder still clones to the backup drive. A custom books folder
 that is not a temp dir still clones, same as a normal live save.
 """
    if not live_books_path(dest):
        return False
    if _throwaway_root(base):
        return True
    configured, _source = resolved_books_root()
    if configured is None or not _same_folder(base, configured):
        return True
    return False


def _refuse_live_clone(base: Path, dest: Path) -> bool:
    """True when the copy must not run. Tests can demand a loud failure."""
    if not _blocks_live_clone(base, dest):
        return False
    _note_clone("backup drive clone skipped (save is not the shop books folder)")
    if _flag_on("TRT_BOOKS_FORBID_LIVE"):
        raise LiveBooksWrite(
            f"Refusing to copy a test save onto the live books drive: {dest}"
        )
    return True


def resolved_books_root() -> tuple[Optional[Path], str]:
    """(path, source). source is env, config, default, or unset. Does not create the folder.

 A set config or env path is kept even when the folder is missing, so the
 app cannot fall through to the shop books folder.
 """
    override = os.environ.get("TRT_BOOKS_ROOT")
    if override and not _ignored_live_setting(Path(override)):
        return Path(override), "env"
    configured = str(load_books_config().get("books_root") or "").strip()
    if configured:
        path = Path(configured).expanduser()
        if not _ignored_live_setting(path):
            return path, "config"
    lab = default_books_root()
    if lab is not None:
        return lab, "default"
    return None, "unset"


def books_root(*, require: bool = True) -> Optional[Path]:
    """Job-folder root. TRT_BOOKS_ROOT wins, then books_config.json, then the lab sandbox.

 Nothing here guesses the shop books folder. A config or env path that
 is missing is not created. The lab sandbox is created when this tree is the lab.
 """
    path, source = resolved_books_root()
    if path is None:
        if require:
            raise JobBooksError(
                "Books folder is not set. Set TRT_BOOKS_ROOT or books_config.json books_root."
            )
        return None
    if path.is_dir():
        return path
    if source == "env":
        if require:
            raise JobBooksError(
                f"TRT_BOOKS_ROOT is set but is not a folder: {os.environ.get('TRT_BOOKS_ROOT')}"
            )
        return None
    if source == "config":
        if require:
            raise JobBooksError(f"books_config.json books_root is set but is not a folder: {path}")
        return None
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        if require:
            raise JobBooksError(f"Cannot write {path}: {exc}") from exc
        return None
    return path


def resolve_books_root(explicit: str = "") -> Path:
    """Books folder for the Invoices page, the mileage log, and the paid tools.

 Order: an explicit path (``--root``), then ``TRT_BOOKS_ROOT``, then
 ``books_root`` in ``books_config.json``, then the lab sandbox when this
 tree is the lab. Never reads ``config.json``. Never guesses
 ``the shop books folder``. Does not create a folder.
 """
    text = str(explicit or "").strip()
    if text:
        path = Path(text).expanduser()
        if not path.is_dir():
            raise JobBooksError(f"Books root is not a folder: {path}")
        return path
    path, source = resolved_books_root()
    if path is None:
        raise JobBooksError(
            "No books root. Pass --root or set TRT_BOOKS_ROOT "
            "or books_root in books_config.json. "
            "This does not use the shop books folder."
        )
    if path.is_dir():
        return path
    if source == "env":
        raise JobBooksError(
            f"TRT_BOOKS_ROOT is set but is not a folder: {os.environ.get('TRT_BOOKS_ROOT')}"
        )
    if source == "config":
        raise JobBooksError(f"books_config.json books_root is set but is not a folder: {path}")
    raise JobBooksError(f"Books root is not a folder: {path}")


def configured_books_root(*, config_path: Optional[Path] = None) -> Optional[Path]:
    """Existing books folder from the same rules as the Invoices page.

 ``TRT_BOOKS_ROOT``, then ``books_root`` in ``books_config.json``, then the
 lab sandbox. Does not read ``config.json``. Does not create a folder and
 does not guess ``the shop books folder``. Returns None when nothing
 is set. ``config_path`` is unused; the file is always ``books_config.json``.
 """
    del config_path
    path, source = resolved_books_root()
    if path is None:
        return None
    if path.is_dir():
        return path
    if source == "env":
        raise JobBooksError(
            f"TRT_BOOKS_ROOT is set but is not a folder: {os.environ.get('TRT_BOOKS_ROOT')}"
        )
    if source == "config":
        raise JobBooksError(f"books_config.json books_root is set but is not a folder: {path}")
    return None


def documents_books_root() -> Optional[Path]:
    """Same as books_root (the shop computer master). TRT_BOOKS_LOCAL is clone override for tests."""
    return books_root(require=False)


def clone_root() -> Optional[Path]:
    """backup drive clone target. None if unplugged. TRT_BOOKS_CLONE or TRT_BOOKS_LOCAL for tests.

 Auto-detect runs only for the folder named in books_config.json. The lab
 sandbox is not the the shop computer master. TRT_BOOKS_ROOT still turns auto-detect off
 unless a clone override is set.
 """
    override = os.environ.get("TRT_BOOKS_CLONE") or os.environ.get("TRT_BOOKS_LOCAL")
    if override:
        path = Path(override)
        return path if path.is_dir() else None
    env_root = os.environ.get("TRT_BOOKS_ROOT")
    if env_root and not _ignored_live_setting(Path(env_root)):
        return None
    _path, source = resolved_books_root()
    if source != "config":
        return None
    mount = detect_backup_drive_mount()
    if not mount:
        return None
    return mount / BOOKS_DIRNAME


def last_clone_message() -> str:
    return _clone_last_message


def _note_clone(msg: str) -> None:
    global _clone_last_message
    _clone_last_message = msg
    if "skipped" in msg.casefold():
        print(msg, file=sys.stderr)


def mirror_to_clone(path: Path, *, root: Optional[Path] = None) -> Optional[Path]:
    """Copy one the shop computer books file to the backup drive clone. Never fail the primary save.

 An explicit ``root`` that is not the configured books folder is a temp
 directory or a sandbox. That file stays where the caller wrote it.
 """
    if not path.is_file():
        return None
    configured, _source = resolved_books_root()
    if root is not None and (configured is None or not _same_folder(Path(root), configured)):
        return None
    dest_root = clone_root()
    if dest_root is None:
        env_root = os.environ.get("TRT_BOOKS_ROOT")
        clone_override = os.environ.get("TRT_BOOKS_CLONE") or os.environ.get("TRT_BOOKS_LOCAL")
        if env_root and not clone_override and not _ignored_live_setting(Path(env_root)):
            return None
        _note_clone(CLONE_SKIP_MSG)
        return None
    base = root if root is not None else books_root(require=False)
    if base is None:
        return None
    try:
        rel = path.resolve().relative_to(_resolved_dir(base))
    except ValueError:
        return None
    dest = dest_root / rel
    if _refuse_live_clone(base, dest):
        return None
    try:
        guard_real_jobs_write(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dest)
    except OSError as exc:
        _note_clone(f"backup drive clone skipped ({exc})")
        return None
    _note_clone(f"backup drive clone updated {dest}")
    return dest


def mirror_to_documents(path: Path, *, root: Optional[Path] = None) -> Optional[Path]:
    """Old name. Now clones the shop computer → backup drive (see mirror_to_clone)."""
    return mirror_to_clone(path, root=root)


def backup_drive_status() -> tuple[bool, str]:
    """(ok, message) for the estimator banner. ok if the shop computer master is writable."""
    env_root = os.environ.get("TRT_BOOKS_ROOT")
    if env_root and not _ignored_live_setting(Path(env_root)):
        root = Path(env_root)
        if root.is_dir():
            return True, f"Books test root {root}"
        return False, "TRT_BOOKS_ROOT is set but missing."
    root = books_root(require=False)
    if root is None:
        return False, "Books folder is not set. Set TRT_BOOKS_ROOT or books_config.json books_root."
    mount = detect_backup_drive_mount()
    if not mount:
        return True, f"Books on the shop computer ({root}). {CLONE_SKIP_MSG}."
    return True, f"Books on the shop computer ({root}). backup drive clone at {mount / BOOKS_DIRNAME}"


_TRAILING_STREET = {
    "ave",
    "avenue",
    "st",
    "street",
    "rd",
    "road",
    "dr",
    "drive",
    "ln",
    "lane",
    "blvd",
    "boulevard",
    "ct",
    "court",
    "way",
    "pkwy",
    "parkway",
    "hwy",
    "highway",
    "pa",
    "nj",
    "philadelphia",
}


def slug_part(text: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "-", (text or "").strip())
    return cleaned.strip("-") or "job"


def street_slug(address: str) -> str:
    """First line of the site address → 100 Example St, 4-Pine-Hill."""
    line = ""
    for raw in (address or "").replace("\r", "\n").split("\n"):
        piece = raw.split(",")[0].strip()
        if piece:
            line = piece
            break
    if not line:
        return ""
    tokens = re.findall(r"[A-Za-z0-9]+", line)
    while len(tokens) > 1 and tokens[-1].lower() in _TRAILING_STREET:
        tokens.pop()
    return slug_part("-".join(tokens[:4]))


def _yyyy(value: object) -> str:
    text = str(value or "").strip()
    if re.match(r"^\d{4}$", text):
        return text
    try:
        year = int(float(text))
    except (TypeError, ValueError):
        raise JobBooksError("Year must be YYYY.")
    if year < 2000 or year > 2100:
        raise JobBooksError("Year must be YYYY.")
    return f"{year:04d}"


def _mm(value: object) -> str:
    text = str(value or "").strip()
    if re.match(r"^\d{4}-\d{2}$", text):
        text = text[5:7]
    try:
        month = int(text.split("·")[0].strip())
    except (TypeError, ValueError):
        raise JobBooksError("Month must be 1–12.")
    if month < 1 or month > 12:
        raise JobBooksError("Month must be 1–12.")
    return f"{month:02d}"


def build_job_key(hd_name: str, address: str = "") -> str:
    """LastName_StreetNo-Street. Specials stay OVERHEAD-truck, TOOLS, etc."""
    kind = (hd_name or "").strip()
    if kind in SPECIAL_KEYS:
        return kind
    name = slug_part(kind) if kind else ""
    if name.casefold() in RESERVED_LAST_NAMES:
        name = ""
    street = street_slug(address)
    if name and street:
        return f"{name}_{street}"
    if street:
        return street
    return name or "job"


RESERVED_LAST_NAMES = frozenset(
    {"basement", "kitchen", "bathroom", "paint", "estimate", "test"}
)


def default_work_slug(job_text: str, today: object = None, job_name: str = "") -> str:
    """First work-type word in job_text (kitchen, basement,... bath→bathroom).

 No type found → the Job name's slug when one is set (Ed Nov 30 2026: a Bilco door job is
 bilco-door-install, not service-call-1130); otherwise service-call-MMDD from today (a date or datetime).
 Case-insensitive, earliest match in the text wins.
 """
    text = job_text or ""
    best_pos: Optional[int] = None
    best_word: Optional[str] = None
    for word in _WORK_TYPE_WORDS:
        match = re.search(rf"\b{re.escape(word)}\b", text, re.IGNORECASE)
        if match and (best_pos is None or match.start() < best_pos):
            best_pos = match.start()
            best_word = word
    for alias, canon in _WORK_TYPE_ALIASES.items():
        match = re.search(rf"\b{re.escape(alias)}\b", text, re.IGNORECASE)
        if match and (best_pos is None or match.start() < best_pos):
            best_pos = match.start()
            best_word = canon
    if best_word:
        return best_word
    named = _normalize_work_slug(" ".join(str(job_name or "").split()))
    if named:
        return named
    day = today if today is not None else date.today()
    return f"service-call-{day.month:02d}{day.day:02d}"


def _normalize_work_slug(work: str) -> str:
    """Lowercased work slug, or "" if blank / "job" / a non-inner reserved name."""
    text = (work or "").strip()
    if not text:
        return ""
    slug = slug_part(text).lower()
    if slug == "job" or slug in _NOT_INNER:
        return ""
    return slug


_CO_DIR_RE = re.compile(r"^co-(\d+)$", re.IGNORECASE)


def is_change_order_work(slug: str) -> bool:
    """True when the cleaned work slug starts with co- (co-1, co-valve, …)."""
    return _normalize_work_slug(slug).startswith("co-")


def next_change_order_slug(house_dir) -> str:
    """Next co-N under a job folder. Empty dirs still count. co-<word> does not."""
    house = Path(house_dir)
    best = 0
    if house.is_dir():
        for child in house.iterdir():
            if not child.is_dir():
                continue
            match = _CO_DIR_RE.match(child.name)
            if match:
                best = max(best, int(match.group(1)))
    return f"co-{best + 1}"


def next_test_change_order_slug(job_key: str) -> str:
    """Next co-N from ChangeOrder_<job_key>_co-N files in the TEST estimates sandbox."""
    key = (job_key or "").strip()
    dest = test_sandbox("estimator") / "estimates"
    best = 0
    if key and dest.is_dir():
        pat = re.compile(
            rf"^ChangeOrder_{re.escape(key)}_co-(\d+)(?:_v\d+)?\.xlsx$",
            re.IGNORECASE,
        )
        for path in dest.iterdir():
            if path.is_file():
                match = pat.match(path.name)
                if match:
                    best = max(best, int(match.group(1)))
    return f"co-{best + 1}"


def last_name_from_customer(name: str) -> str:
    parts = [p for p in re.split(r"\s+", (name or "").strip()) if p]
    if not parts:
        return ""
    last = re.sub(r"[^A-Za-z0-9'-]+", "", parts[-1])
    if last.casefold() not in RESERVED_LAST_NAMES:
        return last
    if len(parts) >= 2:
        first = re.sub(r"[^A-Za-z0-9'-]+", "", parts[0])
        if (
            first
            and first.casefold() not in RESERVED_LAST_NAMES
            and not _is_test_word(first)
        ):
            return first
    return ""


def year_from_job_key(job_key: str, *, year: object = None) -> str:
    """Year folder: legacy YYYY-MM_ keys parse the prefix. New keys use builder year.

 Never uses a hardcoded 2026 and never falls back to 'today' alone.
 """
    match = re.match(r"^(\d{4})-\d{2}_", job_key or "")
    if match:
        return match.group(1)
    if year is None or str(year).strip() == "":
        raise JobBooksError(
            "Job folder needs a year on the builder "
            "(default current year, editable)."
        )
    return _yyyy(year)


def _move_into(src: Path, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    if src.is_file():
        target = dest / src.name
        if not target.exists():
            src.rename(target)
        return
    if not src.is_dir():
        return
    for item in list(src.iterdir()):
        if item.name.startswith("._"):
            continue
        target = dest / item.name
        if item.is_dir():
            _move_into(item, target)
        elif not target.exists():
            item.rename(target)


def migrate_imports_dir(year_dir: Path) -> Path:
    """_exports/ → _imports/. Keep a real _exports folder (no symlink). Merge old drop names."""
    imports = year_dir / "_imports"
    legacy = year_dir / "_exports"
    if legacy.is_dir() and not legacy.is_symlink() and not imports.exists():
        legacy.rename(imports)
    imports.mkdir(parents=True, exist_ok=True)
    if legacy.is_dir() and not legacy.is_symlink():
        for child in list(legacy.iterdir()):
            if child.name.startswith("._"):
                continue
            dest_name = _IMPORT_MIGRATE.get(child.name, "other")
            _move_into(child, imports / dest_name)
        leftovers = [p for p in legacy.iterdir() if not p.name.startswith("._")]
        if not leftovers:
            try:
                legacy.rmdir()
            except OSError:
                pass
    if not legacy.exists():
        # This demo copy uses a real folder, not a symlink, so the tree ships without links.
        try:
            legacy.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    for name in IMPORT_SUBFOLDERS:
        (imports / name).mkdir(parents=True, exist_ok=True)
    return imports


def ensure_year(year: object, root: Optional[Path] = None) -> Path:
    """Create that year's cabinet: jobs, overhead (flat basics), _imports.

 First estimate of a year does this. Does not invent empty customer jobs.
 """
    base = root if root is not None else books_root(require=True)
    assert base is not None
    yyyy = _yyyy(year)
    year_dir = base / yyyy
    guard_real_jobs_write(year_dir / "jobs")
    (year_dir / "jobs").mkdir(parents=True, exist_ok=True)
    oh = year_dir / "overhead"
    oh.mkdir(parents=True, exist_ok=True)
    for bucket in OVERHEAD_BASICS:
        (oh / bucket).mkdir(parents=True, exist_ok=True)
    migrate_imports_dir(year_dir)
    return year_dir


def overhead_bucket(job_key: str) -> Optional[str]:
    key = (job_key or "").strip()
    if key in OVERHEAD_BUCKETS:
        return OVERHEAD_BUCKETS[key]
    low = key.casefold()
    for special, bucket in OVERHEAD_BUCKETS.items():
        if bucket.casefold() == low or special.casefold() == low:
            return bucket
    return None


def job_key_from_folder(folder: Path) -> str:
    """Canonical HD/Qwen key for a folder (truck → OVERHEAD-truck)."""
    name = folder.name
    if folder.parent.name.casefold() == "overhead":
        for special, bucket in OVERHEAD_BUCKETS.items():
            if bucket.casefold() == name.casefold():
                return special
    return name


def ensure_job_drawers(folder: Path, *, special: bool = False) -> Path:
    """Only estimates/ and invoices/. Never photos/videos/docs/overhead inside a job."""
    guard_real_jobs_write(folder)
    folder.mkdir(parents=True, exist_ok=True)
    for sub in JOB_SUBFOLDERS:
        (folder / sub).mkdir(parents=True, exist_ok=True)
    return folder


def job_folder(
    job_key: str,
    root: Optional[Path] = None,
    *,
    year: object = None,
    work: str = "",
) -> Path:
    base = root if root is not None else books_root(require=True)
    assert base is not None
    key = _require_job_key(job_key)
    yyyy = year_from_job_key(key, year=year)
    ensure_year(yyyy, root=base)
    bucket = overhead_bucket(key)
    if bucket:
        folder = base / yyyy / "overhead" / bucket
        folder.mkdir(parents=True, exist_ok=True)
        return folder
    folder = base / yyyy / "jobs" / key
    _warn_notes_customer(folder, key)
    work_slug = _normalize_work_slug(work)
    if not work_slug:
        # Customer jobs never get estimates/invoices drawers at the house root —
        # pick a work folder (kitchen, basement,...) before saving.
        return folder
    folder = folder / work_slug
    _warn_notes_customer(folder, key)
    ensure_job_drawers(folder)
    return folder


def imports_folder(year: object, root: Optional[Path] = None) -> Path:
    """<backup drive>/RemediationTech/<YYYY>/_imports/ — drop HD Pro / Cap One / Sam’s here."""
    year_dir = ensure_year(year, root=root)
    return year_dir / "_imports"


def exports_folder(year: object, root: Optional[Path] = None) -> Path:
    """Legacy name. A real _exports folder in this demo copy (not a symlink)."""
    return imports_folder(year, root=root)


def parse_close_txt(text: str) -> dict[str, str]:
    data = {key: "" for key in CLOSE_FIELDS}
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key in data:
            data[key] = value.strip()
    return data


def read_close_txt(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {key: "" for key in CLOSE_FIELDS}
    try:
        return parse_close_txt(path.read_text(encoding="utf-8"))
    except OSError:
        return {key: "" for key in CLOSE_FIELDS}


def format_close_txt(fields: dict[str, str]) -> str:
    lines = []
    for key in CLOSE_FIELDS:
        lines.append(f"{key}={fields.get(key, '')}")
    return "\n".join(lines) + "\n"


# A rewrite must not wipe accounting fields the Close tab does not carry.
_NEVER_BLANK = ("paid", "confirmed_id", "job_type")


def _require_job_key(job_key: str) -> str:
    """Reject empty keys, slashes, ``.`` / ``..``, and anything off the job-key pattern."""
    key = (job_key or "").strip()
    if not key:
        raise JobBooksError("Job key is empty. Build a job key before saving.")
    if "/" in key or "\\" in key:
        raise JobBooksError("Job key cannot contain slashes.")
    if key in {".", ".."} or _JOB_KEY_RE.fullmatch(key) is None:
        raise JobBooksError(
            "Job key must match LastName_Street "
            "(letters, digits, hyphens, and one optional underscore)."
        )
    return key


def _is_test_word(text: str) -> bool:
    from test_paths import is_test_word

    return is_test_word(text)


def _job_key_ok(job_key: str) -> bool:
    try:
        _require_job_key(job_key)
    except JobBooksError:
        return False
    return True


def _warn_notes_customer(folder: Path, job_key: str) -> None:
    """Warn when NOTES names a different customer. Does not block the save."""
    if overhead_bucket(job_key):
        return
    notes = folder / "NOTES.txt"
    if not notes.is_file():
        return
    implied = job_key.split("_", 1)[0]
    implied_cf = implied.casefold()
    try:
        text = notes.read_text(encoding="utf-8")
    except OSError:
        return
    for raw in text.splitlines():
        line = raw.strip()
        low = line.casefold()
        name = ""
        if low.startswith("last_name="):
            name = line.split("=", 1)[1].strip()
        elif "customer:" in low:
            name = line.split(":", 1)[1].strip().rstrip(".")
        elif low.startswith("customer="):
            name = line.split("=", 1)[1].strip().rstrip(".")
        if not name:
            continue
        tokens = [part.strip(".,").casefold() for part in name.replace("_", " ").split() if part.strip(".,")]
        whole = name.strip().rstrip(".").casefold()
        if implied_cf == whole or implied_cf in tokens:
            continue
        log.warning(
            "NOTES.txt in %s names %r but folder %s implies %s",
            folder,
            name,
            job_key,
            implied,
        )


def is_gnucash_path(path: Path) -> bool:
    """True when a path part is a GnuCash file or a gnucash folder."""
    for part in Path(path).parts:
        low = part.casefold()
        if low == "gnucash" or low.endswith(".gnucash"):
            return True
    return False


def _emit_text(path: Path, text: str) -> None:
    """Caller holds the job lock. Temp file, fsync, then os.replace."""
    _fsync_replace_text(path, text)


def _close_text_with_paid(path: Path, paid: str) -> str:
    """Return close.txt text with only the paid field changed."""
    if not path.is_file():
        fields = {key: "" for key in CLOSE_FIELDS}
        fields["paid"] = paid
        return format_close_txt(fields)
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        fields = {key: "" for key in CLOSE_FIELDS}
        fields["paid"] = paid
        return format_close_txt(fields)
    seen: set[str] = set()
    out: list[str] = []
    for line in raw.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in line:
            key = line.split("=", 1)[0].strip()
            if key == "paid":
                out.append(f"paid={paid}")
                seen.add("paid")
                continue
        out.append(line)
    if "paid" not in seen:
        out.append(f"paid={paid}")
    return "\n".join(out) + "\n"


def set_close_paid(path: Path, paid: str) -> None:
    """Set close.txt ``paid``. Backup ``.bak`` first, then temp + fsync + os.replace.

 Other lines stay. Does not read or write a GnuCash file.
 """
    path = Path(path)
    guard_real_jobs_write(path)
    if path.name != "close.txt":
        raise JobBooksError("Paid sync only writes close.txt.")
    if is_gnucash_path(path):
        raise JobBooksError("Refusing to read or write a GnuCash file.")
    paid_s = "" if paid is None else str(paid).strip()
    if any(ch in paid_s for ch in "\n\r"):
        raise JobBooksError("paid cannot contain a new line.")
    with job_lock(path):
        if path.is_file():
            bak = path.with_name(path.name + ".bak")
            if is_gnucash_path(bak):
                raise JobBooksError("Refusing to read or write a GnuCash file.")
            bak.write_bytes(path.read_bytes())
        text = _close_text_with_paid(path, paid_s)
        _fsync_replace_text(path, text)
        mirror_to_documents(path)


def patch_close_fields(path: Path, updates: dict[str, str]) -> None:
    """Replace named lines in close.txt. Every other line stays.

 Backup ``.bak`` first, then temp + fsync + os.replace, under the job lock.
 Does not read or write a GnuCash file. Blank paid, confirmed_id, and
 job_type never erase a value already on disk.
 """
    path = Path(path)
    if path.name != "close.txt":
        raise JobBooksError("Close patch only writes close.txt.")
    if is_gnucash_path(path):
        raise JobBooksError("Refusing to read or write a GnuCash file.")
    clean: dict[str, str] = {}
    for key, value in updates.items():
        name = str(key or "").strip()
        if not name or any(ch in name for ch in "\n\r= "):
            raise JobBooksError("Close field name is not valid.")
        text = "" if value is None else str(value).strip()
        if any(ch in text for ch in "\n\r"):
            raise JobBooksError(f"{name} cannot contain a new line.")
        clean[name] = text
    with job_lock(path):
        if path.is_file():
            bak = path.with_name(path.name + ".bak")
            if is_gnucash_path(bak):
                raise JobBooksError("Refusing to read or write a GnuCash file.")
            bak.write_bytes(path.read_bytes())
            try:
                raw = path.read_text(encoding="utf-8")
            except OSError:
                raw = format_close_txt({key: "" for key in CLOSE_FIELDS})
        else:
            raw = format_close_txt({key: "" for key in CLOSE_FIELDS})
        text = _close_text_with_updates(raw, clean)
        _fsync_replace_text(path, text)
        mirror_to_documents(path)


def _close_text_with_updates(raw: str, updates: dict[str, str]) -> str:
    """Replace keys in ``updates``. Keep comments and every other line."""
    seen: set[str] = set()
    out: list[str] = []
    for line in (raw or "").splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in line:
            key = line.split("=", 1)[0].strip()
            if key in updates:
                if key in seen:
                    continue
                new = updates[key]
                if key in _NEVER_BLANK and not str(new).strip():
                    old = line.split("=", 1)[1].strip()
                    if old:
                        out.append(line)
                        seen.add(key)
                        continue
                out.append(f"{key}={new}")
                seen.add(key)
                continue
        out.append(line)
    for key, value in updates.items():
        if key not in seen:
            out.append(f"{key}={value}")
    return "\n".join(out) + "\n"


def _fsync_replace_text(path: Path, text: str) -> None:
    """Temp file in the same directory, fsync, then os.replace.

 Caller holds the job lock. Also fsyncs the directory after the replace.
 """
    guard_real_jobs_write(path)
    if is_gnucash_path(path):
        raise JobBooksError("Refusing to read or write a GnuCash file.")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    data = text.encode("utf-8")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    try:
        view = memoryview(data)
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
    dir_fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def write_close_txt(path: Path, fields: dict[str, str]) -> None:
    """Update CLOSE_FIELDS. Keep extra comment lines already in the file.

 Blank paid / confirmed_id / job_type never erase a value already on disk.
 The read, merge, and replace share one job lock.
 """
    guard_real_jobs_write(path)
    with job_lock(path):
        _write_close_txt_locked(path, fields)


def update_close_txt(path: Path, merge) -> None:
    """Read close.txt, merge, and replace it under one lock.

 ``merge`` receives the fields currently on disk and returns the fields
 to write. A second save cannot land between the read and the replace.
 """
    path = Path(path)
    guard_real_jobs_write(path)
    with job_lock(path):
        existing = read_close_txt(path) if path.is_file() else {}
        fields = merge(dict(existing))
        _write_close_txt_locked(path, fields)


def _write_close_txt_locked(path: Path, fields: dict[str, str]) -> None:
    wanted = {key: "" if fields.get(key) is None else str(fields.get(key, "")) for key in CLOSE_FIELDS}
    if path.is_file():
        prior = read_close_txt(path)
        for key in _NEVER_BLANK:
            if not wanted[key].strip() and str(prior.get(key) or "").strip():
                wanted[key] = prior[key]
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.is_file():
        _emit_text(path, format_close_txt(wanted))
        mirror_to_documents(path)
        return
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        _emit_text(path, format_close_txt(wanted))
        mirror_to_documents(path)
        return
    seen: set[str] = set()
    out: list[str] = []
    for line in raw.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in line:
            key = line.split("=", 1)[0].strip()
            if key in CLOSE_FIELDS:
                out.append(f"{key}={wanted[key]}")
                seen.add(key)
                continue
        out.append(line)
    for key in CLOSE_FIELDS:
        if key not in seen:
            out.append(f"{key}={wanted[key]}")
    _emit_text(path, "\n".join(out) + "\n")
    mirror_to_documents(path)


def write_notes_txt(path: Path, last_name: str, job_key: str, inner: str = "") -> None:
    """HD Pro register name lives here. Do not invent materials.

 job_key is always the house key (never Folder/slug). inner, when given, is
 the work-folder slug for this save and gets its own `inner: <slug>` line.
 """
    guard_real_jobs_write(path)
    with job_lock(path):
        existing = ""
        if path.is_file():
            try:
                existing = path.read_text(encoding="utf-8")
            except OSError:
                existing = ""
        lines = existing.splitlines()
        kept = [
            ln
            for ln in lines
            if not ln.startswith("last_name=")
            and not ln.startswith("job_key=")
            and not ln.startswith("inner:")
        ]
        header = [f"last_name={last_name or ''}", f"job_key={job_key or ''}"]
        if inner:
            header.append(f"inner: {inner}")
        body = [ln for ln in kept if ln.strip()]
        atomic_write_text(path, "\n".join(header + body) + "\n", locked=True)


def nonvoid_invoice_billed(
    job_key: str,
    work: str,
    root: Optional[Path] = None,
) -> Optional[float]:
    """Sum of non-void invoice-ledger amounts for this job and work.

 None when the ledger has no matching rows (a hand-entered billed stays put).
 Void rows are not included. A corrupt ledger raises — it is not treated as zero.
 """
    import invoice_book
    import pay_rules

    rows = invoice_book.read_book(root=root).get("rows") or []
    key = (job_key or "").strip()
    work_s = _normalize_work_slug(work)
    figures = pay_rules.contract_money(rows, job_key=key, work=work_s, year="")
    if not figures.has_amount:
        return None
    return float(figures.billed)


def _close_year(close_path: Path) -> str:
    """The year folder a close.txt sits in (<root>/<year>/jobs/<key>/<work>/close.txt), or ""."""
    parts = Path(close_path).parts
    for i in range(len(parts) - 1, 0, -1):
        if parts[i] in ("jobs", "overhead") and len(parts[i - 1]) == 4 and parts[i - 1].isdigit():
            return parts[i - 1]
    return ""


def service_invoice_billed(
    job_key: str,
    work: str,
    close_path: Path,
    root: Optional[Path] = None,
) -> Optional[float]:
    """Sum of the non-void service invoices of a job that bills on them.

 A job with no contract invoice and no estimate bills on its service invoices, so
 billed is their sum and not the first one. It is the figure a void writes
 (invoice_book._billed_and_paid_left), for this close.txt's year. None when the job
 bills another way (an estimate, a contract invoice) or has no service invoice left.
 """
    import invoice_book

    rows = invoice_book.read_book(root=root).get("rows") or []
    state, billed, _paid = invoice_book._billed_and_paid_left(
        rows,
        key=(job_key or "").strip(),
        work=_normalize_work_slug(work),
        year=_close_year(close_path),
        close_path=Path(close_path),
        root=root,
    )
    return float(billed) if state == "ledger" else None


def mixed_invoice_billed(job_key: str, work: str, close_path: Path, root: Optional[Path] = None) -> Optional[float]:
    """Billed for a job with no contract total that has both contract-type and service/extra invoices: every
 non-void invoice, open or paid (Ed, Nov 21, 9:07 PM ET; invoice_book.mixed_no_contract_totals). None otherwise,
 so a job with an estimate, or with one kind of invoice, is billed as before. Reads the ledger only."""
    import invoice_book

    rows = invoice_book.read_book(root=root).get("rows") or []
    got = invoice_book.mixed_no_contract_totals(
        rows, key=(job_key or "").strip(), work=_normalize_work_slug(work), year=_close_year(close_path),
        close_path=Path(close_path), root=root,
    )
    return None if got is None else float(got[0])


def require_save_work(job_key: str, work: str) -> str:
    """Raise before a ledger allocation if this save has nowhere to land."""
    if overhead_bucket(job_key):
        return _normalize_work_slug(work)
    slug = _normalize_work_slug(work)
    if not slug:
        raise JobBooksError(
            "Pick a work folder (e.g. kitchen) — saves never go to the job root."
        )
    return slug


def merge_close_for_invoice(
    existing: dict[str, str],
    *,
    job_key: str,
    last_name: str,
    billed: Optional[float],
) -> dict[str, str]:
    """Estimator predicts billed if blank. Existing close.txt / HD values win."""
    out = {key: existing.get(key, "") for key in CLOSE_FIELDS}
    out["job_key"] = job_key or out.get("job_key") or ""
    if last_name and not out.get("last_name"):
        out["last_name"] = last_name
    if not (out.get("status") or "").strip():
        out["status"] = "open"
    if billed is not None and not str(out.get("billed") or "").strip():
        out["billed"] = f"{round(float(billed), 2):.2f}"
    for blank in ("materials", "other", "remainder"):
        if out.get(blank) is None:
            out[blank] = ""
    return out


def note_invoice_on_close(
    close_path: Path,
    *,
    job_key: str,
    work: str,
    last_name: str,
    billed: Optional[float],
    root: Optional[Path] = None,
) -> None:
    """close.txt after an invoice save. Status open when blank, billed from the ledger.

 ``root`` is the books root whose invoice book is the ledger: the company root for a
 real job, the TEST-only books root for a TEST invoice.
 """
    work_slug = _normalize_work_slug(work)
    inner_job_key = f"{job_key}/{work_slug}" if work_slug else job_key

    def merge_invoice(fresh: dict) -> dict:
        fields = merge_close_for_invoice(
            fresh, job_key=inner_job_key, last_name=last_name, billed=billed
        )
        # Ledger is the billed number: sum of non-void invoices, not the first one.
        cum = mixed_invoice_billed(job_key, work_slug, Path(close_path), root)
        if cum is None:
            cum = nonvoid_invoice_billed(job_key, work_slug, root)
        if cum is None:
            # No contract invoice: a job that bills on its service invoices bills their sum.
            cum = service_invoice_billed(job_key, work_slug, Path(close_path), root)
        if cum is not None:
            fields["billed"] = f"{cum:.2f}"
        net = close_net(fields)
        if net is not None:
            fields["remainder"] = f"{net:.2f}"
        return fields

    update_close_txt(Path(close_path), merge_invoice)


def stub_close_for_estimate(
    existing: dict[str, str],
    *,
    job_key: str,
    last_name: str,
) -> dict[str, str]:
    """Create a stub if missing. Do not fill billed on estimates."""
    if any(str(existing.get(k) or "").strip() for k in CLOSE_FIELDS):
        if job_key and not existing.get("job_key"):
            existing["job_key"] = job_key
        if last_name and not existing.get("last_name"):
            existing["last_name"] = last_name
        return existing
    return {
        "job_key": job_key or "",
        "last_name": last_name or "",
        "status": "open",
        "billed": "",
        "materials": "",
        "other": "",
        "remainder": "",
    }


_RECEIPT_RE = re.compile(
    r"^(?P<source>.+?)\s+(?P<date>\d{4}-\d{2}-\d{2})"
    r"(?:\s+inv\s+(?P<invoice>\S+))?"
    r"\s+\$(?P<amount>-?[\d,]+\.\d{2})"
    r"(?:\s+store\s+(?P<store>\S+))?\s*$"
)
_CLOSE_TABLE_HEADERS = ("Date", "Source", "Invoice", "Amount")
_CLOSE_EXTRA_ROWS = 5
_CLOSE_LABEL_TO_FIELD = {
    "job_key": "job_key",
    "last_name": "last_name",
    "status": "status",
    "billed": "billed",
    "gross": "billed",
    "remainder": "remainder",
    "net": "remainder",
}


def parse_receipt_blob(text: str) -> list[dict[str, str]]:
    """Split close.txt materials/other (` | `) into table rows. Never invent amounts."""
    rows: list[dict[str, str]] = []
    for chunk in (text or "").split("|"):
        piece = chunk.strip()
        if not piece:
            continue
        match = _RECEIPT_RE.match(piece)
        if match:
            rows.append(
                {
                    "date": match.group("date") or "",
                    "source": match.group("source") or "",
                    "invoice": match.group("invoice") or "",
                    "amount": (match.group("amount") or "").replace(",", ""),
                    "store": match.group("store") or "",
                }
            )
        else:
            rows.append(
                {
                    "date": "",
                    "source": piece,
                    "invoice": "",
                    "amount": "",
                    "store": "",
                }
            )
    return rows


def _receipt_rows_to_blob(rows: list[dict[str, str]]) -> str:
    parts: list[str] = []
    for row in rows:
        src = (row.get("source") or "").strip()
        day = (row.get("date") or "").strip()
        inv = (row.get("invoice") or "").strip()
        amt = (row.get("amount") or "").strip()
        store = (row.get("store") or "").strip()
        if not src and not day and not inv and not amt:
            continue
        if day and amt:
            try:
                parts.append(receipt_line(src or "HD Pro", day, inv, amt, store))
                continue
            except JobBooksError:
                pass
        parts.append(" ".join(p for p in (src, day, inv, amt, store) if p))
    return " | ".join(parts)


def merge_receipt_blobs(*blobs: str) -> str:
    """Join materials/other blobs. Same invoice once. Never invent amounts."""
    seen: set[str] = set()
    rows: list[dict[str, str]] = []
    for blob in blobs:
        for row in parse_receipt_blob(blob or ""):
            inv = (row.get("invoice") or "").strip()
            key = inv if inv else f"{row.get('date')}|{row.get('amount')}|{row.get('source')}"
            if key in seen:
                continue
            seen.add(key)
            rows.append(row)
    return _receipt_rows_to_blob(rows)


def _job_house_folder(folder: Path) -> Path:
    here = folder
    while here.parent != here:
        if here.parent.name == "jobs":
            return here
        here = here.parent
    return folder


_SHEET_TOTAL_LABELS = {"total", "grand total", "amount due", "invoice total", "estimate total"}


def _sheet_cell_ref(sheet_name: str, coord: str) -> str:
    if re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", sheet_name or ""):
        return f"{sheet_name}!{coord}"
    safe = (sheet_name or "").replace("'", "''")
    return f"'{safe}'!{coord}"


def _labor_total_anchor(wb) -> Optional[tuple[str, Optional[float]]]:
    """Last labor-sheet Total cell: ('Invoice!E22', 18800.0). Skip Close/takeoff."""
    last: Optional[tuple[str, Optional[float]]] = None
    for name in wb.sheetnames:
        low = name.casefold()
        if low == "close" or "takeoff" in low or "shop" in low:
            continue
        ws = wb[name]
        for row in ws.iter_rows(
            max_row=ws.max_row or 1,
            max_col=min(ws.max_column or 1, 12),
        ):
            for i, cell in enumerate(row):
                lab = str(cell.value or "").strip().rstrip(":").casefold()
                if lab not in _SHEET_TOTAL_LABELS:
                    continue
                for nxt in row[i + 1 :]:
                    if nxt.value in ("", None):
                        continue
                    last = (_sheet_cell_ref(name, nxt.coordinate), _as_money(nxt.value))
                    break
    return last


def _formula_to_money(wb, value: object) -> Optional[float]:
    if not isinstance(value, str) or not value.startswith("="):
        return _as_money(value)
    text = value[1:].strip()
    match = re.match(r"(?:'([^']+)'|([A-Za-z0-9_]+))!([A-Z]+\d+)$", text)
    if not match:
        return None
    name = match.group(1) or match.group(2)
    coord = match.group(3)
    if name not in wb.sheetnames:
        return None
    return _as_money(wb[name][coord].value)


def sheet_labor_total(xlsx_path: Path) -> Optional[float]:
    """Labor total from Estimate/Invoice sheet. Not shop takeoff. None if unlabeled."""
    if load_workbook is None:
        return None
    try:
        wb = load_workbook(xlsx_path, data_only=True)
    except Exception:
        return None
    try:
        anchor = _labor_total_anchor(wb)
        if anchor is None:
            return None
        return anchor[1]
    finally:
        wb.close()


def close_fields_for_xlsx(xlsx_path: Path) -> dict[str, str]:
    """close.txt next to the sheet, plus house close.txt if this is an inner job."""
    local = xlsx_path.parent.parent
    empty = {key: "" for key in CLOSE_FIELDS}
    local_f = read_close_txt(local / "close.txt") if (local / "close.txt").is_file() else dict(empty)
    house = _job_house_folder(local)
    if house == local or not (house / "close.txt").is_file():
        if not local_f.get("job_key"):
            local_f["job_key"] = local.name
        total = sheet_labor_total(xlsx_path)
        if total is not None:
            local_f["billed"] = f"{total:.2f}"
        return local_f
    house_f = read_close_txt(house / "close.txt")
    merged = dict(house_f)
    for key in ("job_key", "last_name", "status", "billed", "remainder"):
        if (local_f.get(key) or "").strip():
            merged[key] = local_f[key]
    if not merged.get("job_key"):
        merged["job_key"] = house.name
    merged["materials"] = merge_receipt_blobs(
        house_f.get("materials") or "", local_f.get("materials") or ""
    )
    merged["other"] = merge_receipt_blobs(
        house_f.get("other") or "", local_f.get("other") or ""
    )
    total = sheet_labor_total(xlsx_path)
    if total is not None:
        merged["billed"] = f"{total:.2f}"
    return merged


def _as_money(value: object) -> Optional[float]:
    from money import money

    got = money(value)
    return None if got is None else float(got)


def _blob_total(text: str) -> float:
    total = 0.0
    for row in parse_receipt_blob(text or ""):
        num = _as_money(row.get("amount"))
        if num is not None:
            total += num
    return round(total, 2)


def close_net(fields: dict[str, str]) -> Optional[float]:
    """Gross (billed) minus materials minus other. None if not billed yet."""
    gross = _as_money(fields.get("billed"))
    if gross is None:
        return None
    return round(
        gross
        - _blob_total(fields.get("materials") or "")
        - _blob_total(fields.get("other") or ""),
        2,
    )


def _close_header_font():
    return Font(name="Calibri", size=11, bold=True)


def _close_note_font():
    return Font(name="Calibri", size=8, italic=True, color="666666")


def _write_close_table(ws, start: int, title: str, blob: str) -> int:
    bold = _close_header_font()
    store_col = 6
    ws.cell(row=start, column=1, value=title).font = bold
    header_row = start + 1
    for col, name in enumerate(_CLOSE_TABLE_HEADERS, start=1):
        cell = ws.cell(row=header_row, column=col, value=name)
        cell.font = bold
    ws.cell(row=header_row, column=store_col, value="Store").font = bold
    row_i = header_row + 1
    data_start = row_i
    parsed = parse_receipt_blob(blob)
    for item in parsed:
        ws.cell(row=row_i, column=1, value=item["date"])
        ws.cell(row=row_i, column=2, value=item["source"])
        ws.cell(row=row_i, column=3, value=item["invoice"])
        amt_cell = ws.cell(row=row_i, column=4)
        amt_cell.alignment = Alignment(horizontal="right")
        raw_amt = item["amount"]
        if raw_amt:
            try:
                num = round(float(raw_amt), 2)
                amt_cell.value = num
                amt_cell.number_format = '"$"#,##0.00'
            except (TypeError, ValueError):
                amt_cell.value = raw_amt
        store = (item.get("store") or "").strip()
        if store:
            st = ws.cell(row=row_i, column=store_col, value=store)
            st.number_format = "@"
        row_i += 1
    for _ in range(_CLOSE_EXTRA_ROWS):
        amt_cell = ws.cell(row=row_i, column=4)
        amt_cell.number_format = '"$"#,##0.00'
        amt_cell.alignment = Alignment(horizontal="right")
        row_i += 1
    sum_end = row_i - 1
    ws.cell(row=row_i, column=3, value="Total").font = bold
    tot = ws.cell(row=row_i, column=4, value=f"=SUM(D{data_start}:D{sum_end})")
    tot.font = bold
    tot.number_format = '"$"#,##0.00'
    tot.alignment = Alignment(horizontal="right")
    tot_row = row_i
    row_i += 1
    return row_i + 1, f"D{tot_row}"


def _read_close_table(ws, title: str) -> str:
    title_cf = title.casefold()
    start = None
    for row in ws.iter_rows(min_row=1, max_col=1, max_row=ws.max_row or 1):
        if str(row[0].value or "").strip().casefold() == title_cf:
            start = row[0].row
            break
    if start is None:
        return ""
    header = start + 1
    rows: list[dict[str, str]] = []
    for r in range(header + 1, (ws.max_row or header) + 1):
        vals = [ws.cell(row=r, column=c).value for c in range(1, 7)]
        a = str(vals[0] or "").strip().casefold()
        c = str(vals[2] or "").strip().casefold()
        if c == "total" or a in {"other (card)", "totals", "gross", "costs", "net"}:
            break
        if a == "date" and str(vals[1] or "").strip().casefold() == "source":
            continue
        if all(v in ("", None) for v in vals):
            continue
        if a == "(none)":
            continue
        amt = vals[3]
        amt_s = ""
        if amt not in ("", None):
            try:
                amt_s = f"{round(float(amt), 2):.2f}"
            except (TypeError, ValueError):
                amt_s = str(amt).strip().lstrip("$")
        store = vals[5] if vals[5] not in ("", None) else vals[4]
        rows.append(
            {
                "date": "" if vals[0] is None else str(vals[0]).strip(),
                "source": "" if vals[1] is None else str(vals[1]).strip(),
                "invoice": "" if vals[2] is None else str(vals[2]).strip(),
                "amount": amt_s,
                "store": "" if store is None else str(store).strip(),
            }
        )
    return _receipt_rows_to_blob(rows)


def add_close_sheet(xlsx_bytes: bytes, fields: dict[str, str]) -> bytes:
    """Close tab: short job summary + materials/other as tables. Matches close.txt."""
    if load_workbook is None:
        raise JobBooksError("openpyxl is required for the Close tab")
    wb = load_workbook(BytesIO(xlsx_bytes))
    for name in list(wb.sheetnames):
        if name.casefold() == "close":
            del wb[name]
    ws = wb.create_sheet("Close")
    bold = _close_header_font()
    ws["A1"] = "Field"
    ws["B1"] = "Value"
    ws["A1"].font = bold
    ws["B1"].font = bold
    ws.column_dimensions["A"].width = 14
    ws.column_dimensions["B"].width = 16
    ws.column_dimensions["C"].width = 22
    ws.column_dimensions["D"].width = 14
    ws.column_dimensions["E"].width = 4
    ws.column_dimensions["F"].width = 12
    anchor = _labor_total_anchor(wb)
    billed = _as_money(fields.get("billed"))
    if anchor:
        gross_value: object = f"={anchor[0]}"
        has_gross = True
    elif billed is not None:
        gross_value = billed
        has_gross = True
    else:
        gross_value = "not billed"
        has_gross = False
    for i, (label, value, money) in enumerate(
        (
            ("job_key", fields.get("job_key") or "", False),
            ("last_name", fields.get("last_name") or "", False),
            ("status", fields.get("status") or "", False),
            ("Gross", gross_value, has_gross),
            ("Net", "not billed", False),
        ),
        start=2,
    ):
        ws.cell(row=i, column=1, value=label).font = bold
        cell = ws.cell(row=i, column=2, value=value)
        cell.alignment = Alignment(vertical="top", wrap_text=True)
        if money and value not in ("", None, "not billed"):
            cell.number_format = '"$"#,##0.00'
            cell.font = bold
    ws["A8"] = "Gross = Invoice/Estimate Total. Costs = materials + card. Net = Gross − Costs."
    ws["A8"].font = _close_note_font()
    row = 10
    row, mat_ref = _write_close_table(ws, row, "Materials", fields.get("materials") or "")
    row, oth_ref = _write_close_table(ws, row, "Other (card)", fields.get("other") or "")
    big = Font(name="Calibri", size=14, bold=True)
    ws.cell(row=row, column=1, value="Totals").font = bold
    gross_row = row + 1
    costs_row = row + 2
    net_row = row + 3
    costs_formula = f"={mat_ref}+{oth_ref}"
    bottom = [
        ("Gross", "=B5" if has_gross else "not billed"),
        ("Costs", costs_formula),
        ("Net", f"=B5-D{costs_row}" if has_gross else "not billed"),
    ]
    for offset, (lab, val) in enumerate(bottom, start=1):
        r = row + offset
        ws.cell(row=r, column=1, value=lab).font = big
        cell = ws.cell(row=r, column=4, value=val)
        cell.font = big
        cell.number_format = '"$"#,##0.00'
        cell.alignment = Alignment(horizontal="right")
    if has_gross:
        ws["B6"] = f"=D{net_row}"
        ws["B6"].number_format = '"$"#,##0.00'
        ws["B6"].font = bold
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def close_fields_from_sheet(xlsx_bytes: bytes) -> dict[str, str]:
    if load_workbook is None:
        return {key: "" for key in CLOSE_FIELDS}
    wb = load_workbook(BytesIO(xlsx_bytes), data_only=False)
    if "Close" not in wb.sheetnames:
        return {key: "" for key in CLOSE_FIELDS}
    ws = wb["Close"]
    data = {key: "" for key in CLOSE_FIELDS}
    for row in ws.iter_rows(min_row=2, max_col=2, max_row=8):
        label = str(row[0].value or "").strip()
        key = _CLOSE_LABEL_TO_FIELD.get(label.casefold())
        if not key:
            continue
        val = row[1].value
        data[key] = "" if val is None else str(val).strip()
        if isinstance(val, str) and val.strip().casefold() in {
            "not billed",
            "not billed yet",
            "—",
            "-",
        }:
            data[key] = ""
            continue
        if key in {"billed", "remainder"}:
            money = _formula_to_money(wb, val) if isinstance(val, str) else _as_money(val)
            if money is not None:
                data[key] = f"{money:.2f}"
            elif isinstance(val, str) and val.startswith("="):
                data[key] = ""
            else:
                data[key] = "" if val in ("", None) else str(val).strip()
    # Old Close tab jammed materials/other into B6/B7.
    if str(ws["A6"].value or "").strip() == "materials":
        data["materials"] = "" if ws["B6"].value is None else str(ws["B6"].value).strip()
    else:
        data["materials"] = _read_close_table(ws, "Materials")
    if str(ws["A7"].value or "").strip() == "other":
        data["other"] = "" if ws["B7"].value is None else str(ws["B7"].value).strip()
    else:
        data["other"] = _read_close_table(ws, "Other (card)")
    if not data.get("billed"):
        money = _formula_to_money(wb, ws["B5"].value)
        if money is not None:
            data["billed"] = f"{money:.2f}"
        else:
            anchor = _labor_total_anchor(wb)
            if anchor and anchor[1] is not None:
                data["billed"] = f"{anchor[1]:.2f}"
    net = close_net(data)
    if net is not None:
        data["remainder"] = f"{net:.2f}"
    return data


def doc_kind(doc_type: str) -> str:
    """Normalize ESTIMATE / INVOICE / CHANGE_ORDER → Estimate / Invoice / ChangeOrder."""
    dt = str(doc_type or "").strip().casefold()
    if dt.startswith("inv"):
        return "Invoice"
    if dt.startswith("change"):
        return "ChangeOrder"
    return "Estimate"


def books_filename(
    doc_type: str,
    job_key: str,
    work_slug: str,
    customer_name: str = "",
) -> str:
    """Estimate_<Folder>_<work-slug>.xlsx (also Invoice_ / ChangeOrder_).

 Normal customer saves pass the work slug (kitchen, basement,...). Overhead
 and TEST call sites keep passing last_name here — same `{kind}_{key}_{last}`
 pattern, just lowercased now. Change orders live under estimates/ (no new drawer).

 When the folder name starts with a number or a one-letter token (TEST
 Walkthrough 3 → 3_123-Test), the customer name is added so two people at
 the same address do not share a file name.
 """
    kind = doc_kind(doc_type)
    slug = slug_part(work_slug or "Customer").lower()
    key = (job_key or "job").strip()
    token = key.split("_", 1)[0]
    who = slug_part(customer_name or "")
    if who and (token.isdigit() or len(token) < 2) and not key.casefold().startswith(who.casefold() + "_"):
        key = f"{who}_{key}"
    return f"{kind}_{key}_{slug}.xlsx"


# openpyxl stamps these on every save. They are not job content.
_XLSX_CLOCK_RE = re.compile(
    rb"(<(?:[\w.-]+:)?(?:created|modified|lastPrinted)\b[^>]*>)"
    rb"[^<]*"
    rb"(</(?:[\w.-]+:)?(?:created|modified|lastPrinted)>)"
)


def _blank_xlsx_clocks(xml: bytes) -> bytes:
    """Drop docProps clock text so a re-save in the next second stays the same."""
    return _XLSX_CLOCK_RE.sub(rb"\1\2", xml)


def _export_digest(data: bytes) -> str:
    """SHA-256 used to decide whether a re-export is a new version.

 Sheet bytes count. An xlsx also carries openpyxl's created/modified clocks
 and Zip entry times, and those move every second on an unchanged job.
 Unzipped parts are hashed with those clocks blanked. Anything that is not
 an xlsx is hashed as raw bytes.
 """
    if len(data) < 4 or not data.startswith(b"PK"):
        return hashlib.sha256(data).hexdigest()
    try:
        digest = hashlib.sha256()
        with zipfile.ZipFile(BytesIO(data)) as archive:
            for info in sorted(archive.infolist(), key=lambda item: item.filename):
                payload = archive.read(info)
                if info.filename.replace("\\", "/").casefold() == "docprops/core.xml":
                    payload = _blank_xlsx_clocks(payload)
                digest.update(info.filename.encode("utf-8"))
                digest.update(b"\0")
                digest.update(payload)
                digest.update(b"\0")
        return digest.hexdigest()
    except (zipfile.BadZipFile, OSError, RuntimeError):
        return hashlib.sha256(data).hexdigest()


def versioned_xlsx_path(
    folder: Path,
    filename: str,
    data: bytes,
    *,
    force_new: bool = False,
    reuse_ok=None,
) -> Path:
    """Same job content → keep the file. Different content → _v2, _v3.

 reuse_ok (round 19, ): when given, a file with the same content is kept only if reuse_ok(path) says it is
 this job's file; otherwise the next _vN. Left out, as on every real job folder, nothing changes.

 Never silent overwrite. The comparison ignores the workbook clock (see
 ``_export_digest``), so a re-export of the same sheets stays on the same
 file when the save crosses a second. force_new=True always picks a new
 _vN even if the content matches (Make another).
 """
    guard_real_jobs_write(folder)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / filename
    digest = _export_digest(data)
    if not path.exists():
        return path
    if not force_new:
        try:
            if _export_digest(path.read_bytes()) == digest and (reuse_ok is None or reuse_ok(path)):
                return path
        except OSError:
            pass
    stem = Path(filename).stem
    n = 2
    while True:
        candidate = folder / f"{stem}_v{n}.xlsx"
        if not candidate.exists():
            return candidate
        if not force_new:
            try:
                if _export_digest(candidate.read_bytes()) == digest and (reuse_ok is None or reuse_ok(candidate)):
                    return candidate
            except OSError:
                pass
        n += 1


TEST_QUOTE_NUMBER_LINE = "Quote number: TEST"


def test_quote_number_line(data: bytes) -> bytes:
    """: a TEST estimate never takes a company quote number, so its sheet and PDF said "Quote number: (not set)".
 The line reads "Quote number: TEST". A sheet that already has a number, or no such line, comes back unchanged."""
    from io import BytesIO

    from openpyxl import load_workbook

    try:
        wb = load_workbook(BytesIO(data))
    except Exception:
        return data
    changed = False
    for ws in wb.worksheets:
        for row in ws.iter_rows(max_row=min(ws.max_row or 1, 40), max_col=2):
            for cell in row:
                if str(cell.value or "").strip() == "Quote number: (not set)":
                    cell.value = TEST_QUOTE_NUMBER_LINE
                    changed = True
    if not changed:
        return data
    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def _same_test_job(path: Path, *, job_key: str, work: str, job_name: str = "") -> bool:
    """: is this saved TEST estimate the same job's (its sidecar's job key, work and, when given, Job name)?
 No readable sidecar: it cannot be told, so it is not reused."""
    try:
        snap = json.loads(path.with_suffix(".emc.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(snap, dict) or str(snap.get("job_key") or "") != str(job_key or ""):
        return False
    if _normalize_work_slug(str(snap.get("work") or "")) != _normalize_work_slug(str(work or "")):
        return False
    if job_name and " ".join(str(snap.get("job_name") or "").split()) != " ".join(str(job_name).split()):
        return False
    return True


def save_books_xlsx(
    data: bytes,
    doc_type: str,
    *,
    job_key: str,
    last_name: str,
    billed: Optional[float] = None,
    root: Optional[Path] = None,
    year: object = None,
    work: str = "",
    force_new: bool = False,
    customer_name: str = "",
    job_name: str = "",
) -> Path:
    """Write to the shop computer job folder (backup drive clone after). Estimates stub close.txt + Close tab. Invoices get Close tab + billed."""
    if overhead_bucket(job_key):
        kind = doc_kind(doc_type)
        folder = job_folder(job_key, root=root, year=year, work=work)
        path = versioned_xlsx_path(
            folder, books_filename(kind, job_key, last_name, customer_name), data, force_new=force_new
        )
        path.write_bytes(data)
        return path
    if is_test_label(job_key, last_name, customer_name):
        kind = doc_kind(doc_type)
        dest = test_sandbox("estimator") / ("invoices" if kind == "Invoice" else "estimates")
        dest.mkdir(parents=True, exist_ok=True)
        if kind != "Invoice":
            data = test_quote_number_line(data)  #: never "Quote number: (not set)" on a saved TEST estimate
        payload = add_close_sheet(
            data,
            {
                "job_key": job_key,
                "last_name": last_name,
                "status": "open",
                "billed": f"{round(float(billed), 2):.2f}" if billed is not None else "",
                "materials": "",
                "other": "",
                "remainder": "",
            },
        )
        name_slug = last_name
        if kind == "ChangeOrder" and is_change_order_work(work):
            name_slug = _normalize_work_slug(work)
        # Round 19: every TEST estimate shares this folder and its file name carries no job, so a New estimate
        # for job B with the same content landed on job A's file (and its sidecar). A matching file is kept only when
        # its sidecar says it is this job's.
        path = versioned_xlsx_path(
            dest, books_filename(kind, job_key, name_slug, customer_name), payload, force_new=force_new,
            reuse_ok=lambda p: _same_test_job(p, job_key=job_key, work=work, job_name=job_name),
        )
        path.write_bytes(payload)
        return path
    work_slug = _normalize_work_slug(work)
    if not work_slug:
        raise JobBooksError(
            "Pick a work folder (e.g. kitchen) — saves never go to the job root."
        )
    folder = job_folder(job_key, root=root, year=year, work=work)
    kind = doc_kind(doc_type)
    close_path = folder / "close.txt"
    notes_path = folder / "NOTES.txt"
    existing = read_close_txt(close_path)
    inner_job_key = f"{job_key}/{work_slug}"
    write_notes_txt(notes_path, last_name, job_key, inner=work_slug)
    payload = data
    if kind == "Invoice":
        note_invoice_on_close(
            close_path, job_key=job_key, work=work_slug, last_name=last_name, billed=billed, root=root
        )
        payload = add_close_sheet(data, read_close_txt(close_path))
    else:
        # Estimate and ChangeOrder: stub close only; never bill from a CO save.
        if not close_path.exists() or not any(str(existing.get(k) or "").strip() for k in CLOSE_FIELDS):
            write_close_txt(
                close_path,
                stub_close_for_estimate(existing, job_key=inner_job_key, last_name=last_name),
            )
        elif not existing.get("job_key") or not existing.get("last_name"):
            write_close_txt(
                close_path,
                stub_close_for_estimate(existing, job_key=inner_job_key, last_name=last_name),
            )
        payload = add_close_sheet(data, read_close_txt(close_path))
    dest = folder / ("invoices" if kind == "Invoice" else "estimates")
    path = versioned_xlsx_path(
        dest, books_filename(kind, job_key, work_slug), payload, force_new=force_new
    )
    path.write_bytes(payload)
    mirror_to_documents(path, root=root)
    return path


def autowrite_enabled(year: object, root: Optional[Path] = None) -> bool:
    """Default off. Ed flips via TRT_CLOSE_AUTOWRITE=1 or <YYYY>/_exports/AUTOWRITE.on."""
    flag = (os.environ.get("TRT_CLOSE_AUTOWRITE") or "").strip().lower()
    if flag in {"1", "true", "on", "yes"}:
        return True
    base = root if root is not None else books_root(require=False)
    if base is None:
        return False
    try:
        yyyy = _yyyy(year)
    except JobBooksError:
        return False
    return (base / yyyy / "_imports" / "AUTOWRITE.on").is_file() or (
        base / yyyy / "_exports" / "AUTOWRITE.on"
    ).is_file()


def find_job_folder(
    job_key: str,
    *,
    year: object,
    work: str = "",
    root: Optional[Path] = None,
) -> Optional[Path]:
    """Existing job folder only. Does not create folders."""
    base = root if root is not None else books_root(require=True)
    assert base is not None
    key = (job_key or "").strip()
    if not _job_key_ok(key):
        return None
    try:
        yyyy = year_from_job_key(key, year=year)
    except JobBooksError:
        return None
    bucket = overhead_bucket(key)
    if bucket:
        folder = base / yyyy / "overhead" / bucket
        if folder.is_dir():
            return folder
        old = base / yyyy / "jobs" / key
        return old if old.is_dir() else None
    folder = base / yyyy / "jobs" / key
    work_slug = _normalize_work_slug(work)
    if work_slug:
        folder = folder / work_slug
    if folder.is_dir():
        return folder
    # leftover special still sitting under jobs/ from the old layout
    old = base / yyyy / "jobs" / key
    return old if old.is_dir() else None


def list_inner_folders(house_dir: Path) -> list[str]:
    """Work-folder names already sitting under a house job (minus drawers etc)."""
    if not house_dir.is_dir():
        return []
    names: list[str] = []
    for child in sorted(house_dir.iterdir()):
        if not child.is_dir():
            continue
        if child.name.casefold() in _NOT_INNER:
            continue
        names.append(child.name)
    return names


def prefer_existing_inner(
    inners: list[str],
    default_slug: str,
    house_dir: Optional[Path] = None,
) -> dict:
    """Prefer an existing inner folder over minting a fresh one.

 Match: an inner's slug equals default_slug, or contains it (default kitchen
 matches job2-kitchen). Several matches → selected=None, Ed must pick. One
 match → select it even if its close.txt says status=closed (closed_warning).
 """
    default_cf = (default_slug or "").strip().casefold()
    matches: list[str] = []
    for name in inners or []:
        name_cf = (name or "").strip().casefold()
        if not name_cf:
            continue
        if name_cf == default_cf or (default_cf and default_cf in name_cf):
            matches.append(name)
    result: dict[str, object] = {"selected": None, "matches": matches, "closed_warning": False}
    if len(matches) == 1:
        selected = matches[0]
        result["selected"] = selected
        if house_dir is not None:
            close = read_close_txt(house_dir / selected / "close.txt")
            if (close.get("status") or "").strip().casefold() == "closed":
                result["closed_warning"] = True
    return result


def fresh_work_slug(default_slug: str, inners: list[str], job_name: str = "") -> str:
    """The folder name "New work folder" saves into: never one of the inners already there.

 default_slug when it is free (the old behavior); when that folder is already there (a second job at the house
 whose scope names the same room, Nov 30 2026: "Bilco basement door" -> basement), the job name's slug, then
 default_slug-2, -3,... Case-insensitive.
 """
    taken = {(name or "").strip().casefold() for name in inners or []}
    base = _normalize_work_slug(default_slug) or (default_slug or "").strip()
    if base and base.casefold() not in taken:
        return base
    named = _normalize_work_slug(job_name or "")
    if named and named.casefold() not in taken:
        return named
    stem = base or named or "work"
    n = 2
    while f"{stem}-{n}".casefold() in taken:
        n += 1
    return f"{stem}-{n}"


def _split_job_key(key: str) -> tuple[str, str]:
    if "_" in key:
        last, street = key.split("_", 1)
        return last, street
    return "", key


def _street_tokens_prefix_match(a: str, b: str) -> bool:
    """True if one street-token sequence is a case-insensitive prefix of the other.

 So Sample_100-Example-St matches an existing Sample_100-Example folder either way.
 """
    a_tokens = [t.casefold() for t in a.split("-") if t]
    b_tokens = [t.casefold() for t in b.split("-") if t]
    shorter, longer = (a_tokens, b_tokens) if len(a_tokens) <= len(b_tokens) else (b_tokens, a_tokens)
    if not shorter:
        return False
    return longer[: len(shorter)] == shorter


def resolve_job_folder(
    root: Optional[Path],
    year: object,
    last: str,
    address: str,
    loaded_key: Optional[str] = None,
) -> dict:
    """Pick the job-key folder a save should land in.

 A loaded key always wins. Otherwise builds the key from last/address and
 checks disk: exact match wins, a single near-match (same last name, street
 tokens prefix-match either way — "-st" vs no suffix) is reused with a
 message, several near-matches come back as choices for Ed to pick, and no
 match at all means a new folder (is_new=True).
 """
    loaded = (loaded_key or "").strip()
    if loaded:
        return {
            "key": loaded,
            "choices": [],
            "message": f"Using loaded job {loaded}.",
            "is_new": False,
        }
    computed = build_job_key(last, address)
    base = root if root is not None else books_root(require=False)
    try:
        yyyy = _yyyy(year) if base is not None else None
    except JobBooksError:
        yyyy = None
    if base is None or yyyy is None:
        return {"key": computed, "choices": [], "message": "", "is_new": True}
    jobs_dir = base / yyyy / "jobs"
    if (jobs_dir / computed).is_dir():
        return {"key": computed, "choices": [], "message": "", "is_new": False}
    if not jobs_dir.is_dir():
        return {"key": computed, "choices": [], "message": "", "is_new": True}
    comp_last, comp_street = _split_job_key(computed)
    candidates: list[str] = []
    for child in sorted(jobs_dir.iterdir()):
        if not child.is_dir():
            continue
        name = child.name
        if "_" not in name:
            continue
        c_last, c_street = _split_job_key(name)
        if comp_last and c_last.casefold() != comp_last.casefold():
            continue
        if _street_tokens_prefix_match(comp_street, c_street):
            candidates.append(name)
    if len(candidates) == 1:
        return {
            "key": candidates[0],
            "choices": [],
            "message": f"Using existing folder {candidates[0]}",
            "is_new": False,
        }
    if len(candidates) > 1:
        return {
            "key": computed if computed in candidates else "",
            "choices": candidates,
            "message": "",
            "is_new": False,
        }
    return {"key": computed, "choices": [], "message": "", "is_new": True}


def receipt_line(
    source: str,
    date: str,
    invoice: str,
    amount: object,
    store: str = "",
) -> str:
    """One HD Pro / card line. Amount from the export, never invented."""
    try:
        amt = f"{round(float(amount), 2):.2f}"
    except (TypeError, ValueError) as exc:
        raise JobBooksError("Receipt amount must be a number from HD Pro or the card.") from exc
    parts = [(source or "HD Pro").strip(), (date or "").strip()]
    inv = (invoice or "").strip()
    if inv:
        parts.append(f"inv {inv}")
    parts.append(f"${amt}")
    st = (store or "").strip()
    if st:
        parts.append(f"store {st}")
    return " ".join(p for p in parts if p)


def _materials_zone(source: str) -> str:
    src = (source or "").strip().casefold()
    if src.startswith("card"):
        return "other"
    return "materials"


def apply_receipt_match(
    *,
    job_key: str,
    year: object,
    confidence: str,
    source: str,
    date: str,
    invoice: str,
    amount: object,
    store: str = "",
    work: str = "",
    last_name: str = "",
    root: Optional[Path] = None,
    force: bool = False,
) -> dict[str, object]:
    """High-confidence HD/card match → close.txt materials/other when the gate is on.

 Default is propose-only. Never creates a job folder. Never writes medium/low.
 force=True is for tests (and Ed-confirmed one-offs), not the monthly default.
 """
    conf = (confidence or "").strip().casefold()
    line = receipt_line(source, date, invoice, amount, store)
    inv = (invoice or "").strip()
    result: dict[str, object] = {
        "action": "proposed",
        "reason": "",
        "line": line,
        "path": None,
        "job_key": (job_key or "").strip(),
    }
    if conf != "high":
        result["reason"] = "medium/low — propose only, do not write close.txt"
        return result
    folder = find_job_folder(job_key, year=year, work=work, root=root)
    if folder is None:
        result["action"] = "held"
        result["reason"] = "job folder does not exist — will not create from a match"
        return result
    if overhead_bucket(job_key):
        result["action"] = "proposed"
        result["reason"] = "overhead is a flat bucket — no close.txt (GnuCash memo only)"
        result["path"] = str(folder)
        return result
    if not force and not autowrite_enabled(year, root=root):
        result["reason"] = "autowrite off — propose only until Ed turns it on"
        return result
    close_path = folder / "close.txt"
    fields = read_close_txt(close_path)
    if not fields.get("job_key"):
        fields["job_key"] = (job_key or "").strip()
    if last_name and not fields.get("last_name"):
        fields["last_name"] = last_name
    if not (fields.get("status") or "").strip():
        fields["status"] = "open"
    zone = _materials_zone(source)
    existing = fields.get(zone) or ""
    day = (date or "").strip()
    # Exact (date, invoice). "inv 123" must not match "inv 1234".
    # A line with no invoice number is its own receipt — same day and amount
    # is not enough to drop it.
    if inv:
        already = any(
            (row.get("date") or "").strip() == day and (row.get("invoice") or "").strip() == inv
            for row in parse_receipt_blob(existing)
        )
        if already:
            result["action"] = "skipped"
            result["reason"] = f"{day} inv {inv} already on close.txt {zone}"
            result["path"] = str(close_path)
            return result
    if existing.strip():
        fields[zone] = existing.rstrip() + " | " + line
    else:
        fields[zone] = line
    write_close_txt(close_path, fields)
    written = read_close_txt(close_path)
    _sync_invoice_close_tabs(folder, written)
    result["action"] = "wrote"
    result["reason"] = f"high-confidence → {zone}"
    result["path"] = str(close_path)
    return result


def _books_root_from_path(path: Path) -> Optional[Path]:
    for parent in [path, *path.parents]:
        if parent.name in {"jobs", "overhead"}:
            return parent.parent.parent
    override = os.environ.get("TRT_BOOKS_ROOT")
    return Path(override) if override else None


def _ledger_rows(root: Optional[Path]) -> list:
    """Ledger rows, or ```` when the book is missing or unreadable."""
    if root is None:
        return []
    try:
        import invoice_book

        rows = invoice_book.read_book(root=root).get("rows") or []
    except Exception:
        return []
    return [row for row in rows if isinstance(row, dict)]


def _row_matches_xlsx(row: dict, path: Path) -> bool:
    raw = str(row.get("xlsx_path") or "").strip()
    if not raw:
        return False
    linked = Path(raw)
    if raw == str(path):
        return True
    try:
        if linked.resolve() == path.resolve():
            return True
    except OSError:
        pass
    house = _job_house_folder(path.parent)
    return bool(linked.name == path.name and house.name and house.name in raw)


def _xlsx_ledger_block(path: Path, root: Optional[Path]) -> str:
    """``paid`` or ``sent`` when a ledger row for this sheet says so. Else ``''``."""
    for row in _ledger_rows(root):
        if not _row_matches_xlsx(row, path):
            continue
        status = str(row.get("status") or "").strip().casefold()
        if status in {"paid", "sent"}:
            return status
    return ""


def _close_paid_block(path: Path) -> str:
    """Skip when this folder or its house ``close.txt`` has ``paid=`` above 0."""
    folder = path.parent.parent
    house = _job_house_folder(folder)
    seen: set[Path] = set()
    for close_dir in (folder, house):
        close = close_dir / "close.txt"
        if close in seen or not close.is_file():
            continue
        seen.add(close)
        paid = _as_money(read_close_txt(close).get("paid"))
        if paid is not None and paid > 0:
            return f"close.txt paid={paid:.2f}"
    return ""


def _preledger_invoice_block(path: Path, root: Optional[Path]) -> str:
    """An invoice with no ledger row is pre-ledger and is never rewritten."""
    if "invoices" not in path.parts:
        return ""
    for row in _ledger_rows(root):
        if _row_matches_xlsx(row, path):
            return ""
    return "no invoice-book row (pre-ledger invoice)"


def _record_close_tab_skip(path: Path, reason: str) -> None:
    LAST_CLOSE_TAB_SKIPS.append({"path": str(path), "reason": reason})
    log.warning("skip close-tab rewrite %s: %s", path, reason)


def _rewrite_close_tab(path: Path, root: Optional[Path], updated: list[Path]) -> None:
    """Temp file + os.replace. Skip paid/sent, close.txt paid>0, and pre-ledger invoices."""
    paid_block = _close_paid_block(path)
    if paid_block:
        _record_close_tab_skip(path, paid_block)
        return
    block = _xlsx_ledger_block(path, root)
    if block:
        _record_close_tab_skip(path, f"ledger status {block}")
        return
    pre = _preledger_invoice_block(path, root)
    if pre:
        _record_close_tab_skip(path, pre)
        return
    try:
        raw = path.read_bytes()
        if load_workbook is not None:
            load_workbook(BytesIO(raw))
    except Exception as exc:
        _record_close_tab_skip(path, f"unreadable ({exc})")
        return
    guard_real_jobs_write(path)
    atomic_write_bytes(path, add_close_sheet(raw, close_fields_for_xlsx(path)))
    mirror_to_documents(path)
    updated.append(path)


def _sync_invoice_close_tabs(folder: Path, fields: dict[str, str]) -> list[Path]:
    """Keep invoice and estimate Close tabs in sync. Inner sheets get house + inner tickets."""
    global LAST_CLOSE_TAB_SKIPS
    LAST_CLOSE_TAB_SKIPS = []
    updated: list[Path] = []
    if load_workbook is None:
        return updated
    root = _books_root_from_path(folder)
    for path in sorted(folder.rglob("*.xlsx")):
        if path.name.startswith("._"):
            continue
        if "_mac-numbers" in path.parts:
            continue
        if path.parent.name not in {"estimates", "invoices"}:
            continue
        _rewrite_close_tab(path, root, updated)
    return updated


def backfill_invoice_close_tabs(
    year: object,
    root: Optional[Path] = None,
    *,
    only: Optional[set[str]] = None,
) -> list[Path]:
    """Add Close tab to existing invoice and estimate xlsx under that year, from close.txt.

 ``only`` limits the run to those house-folder names (Sample, Fakeman,...).
 A sheet is skipped when its ledger row is sent or paid, when close.txt
 paid= is greater than 0, or when an invoice has no invoice-book row.
 """
    global LAST_CLOSE_TAB_SKIPS
    LAST_CLOSE_TAB_SKIPS = []
    base = root if root is not None else books_root(require=True)
    assert base is not None
    yyyy = _yyyy(year)
    jobs = base / yyyy / "jobs"
    updated: list[Path] = []
    if not jobs.is_dir() or load_workbook is None:
        return updated
    wanted = set(only) if only else None
    for path in sorted(jobs.rglob("*.xlsx")):
        if path.name.startswith("._"):
            continue
        if "_mac-numbers" in path.parts:
            continue
        if "invoices" not in path.parts and "estimates" not in path.parts:
            continue
        local = path.parent.parent
        house = _job_house_folder(local)
        if wanted is not None and house.name not in wanted:
            continue
        if not (local / "close.txt").is_file() and not (house / "close.txt").is_file():
            continue
        _rewrite_close_tab(path, base, updated)
    return updated


def _skip_sync_name(name: str) -> bool:
    return (
        name.startswith("._")
        or name.startswith(".Trash")
        or name in {"config.intake.json", ".DS_Store"}
    )


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def copy_newer_file(src: Path, dest: Path) -> str:
    """Copy src→dest only if dest is missing or older. Never overwrite a newer dest."""
    guard_real_jobs_write(dest)
    if _skip_sync_name(src.name):
        return "skipped-name"
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        return "copied"
    src_m = src.stat().st_mtime
    dest_m = dest.stat().st_mtime
    if dest_m > src_m:
        return "kept-newer-dest"
    if dest_m == src_m:
        if src.stat().st_size == dest.stat().st_size and _file_sha256(src) == _file_sha256(
            dest
        ):
            return "same"
        return "kept-dest-same-mtime"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dest)
    return "copied"


def import_newer_from_t7(
    *,
    rels: tuple[str, ...] = ("2026", "_SYSTEM"),
) -> dict[str, object]:
    """One-time: copy backup drive files that are newer than the shop computer. Does not overwrite newer the shop computer files."""
    mount = detect_backup_drive_mount()
    if not mount:
        return {"ok": False, "reason": CLONE_SKIP_MSG}
    src_root = mount / BOOKS_DIRNAME
    dest_root = books_root(require=True)
    assert dest_root is not None
    counts: dict[str, int] = {}
    for rel in rels:
        src = src_root / rel
        if not src.exists():
            continue
        files = [src] if src.is_file() else [p for p in src.rglob("*") if p.is_file()]
        for sp in files:
            if any(_skip_sync_name(part) for part in sp.parts):
                continue
            dest = dest_root / sp.relative_to(src_root)
            key = copy_newer_file(sp, dest)
            counts[key] = counts.get(key, 0) + 1
    return {"ok": True, "src": str(src_root), "dest": str(dest_root), "counts": counts}


def sync_to_clone(
    *,
    rels: tuple[str, ...] = ("2026", "_SYSTEM"),
) -> dict[str, object]:
    """Copy the shop computer master year + _SYSTEM onto backup drive clone. Master wins. Skip if unplugged."""
    dest_root = clone_root()
    if dest_root is None:
        _note_clone(CLONE_SKIP_MSG)
        return {"ok": False, "reason": CLONE_SKIP_MSG}
    src_root = books_root(require=True)
    assert src_root is not None
    if _refuse_live_clone(src_root, dest_root):
        return {"ok": False, "reason": last_clone_message()}
    copied = 0
    for rel in rels:
        src = src_root / rel
        if not src.exists():
            continue
        files = [src] if src.is_file() else [p for p in src.rglob("*") if p.is_file()]
        for sp in files:
            if any(_skip_sync_name(part) for part in sp.parts):
                continue
            dest = dest_root / sp.relative_to(src_root)
            try:
                guard_real_jobs_write(dest)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(sp, dest)
                copied += 1
            except OSError:
                continue
    _note_clone(f"backup drive clone synced {copied} files → {dest_root}")
    return {"ok": True, "copied": copied, "dest": str(dest_root)}


if __name__ == "__main__":
    cmd = (sys.argv[1] if len(sys.argv) > 1 else "help").strip()
    if cmd == "import-from-t7":
        print(import_newer_from_t7())
    elif cmd == "sync-clone":
        print(sync_to_clone())
    else:
        print("job_books.py import-from-t7 | sync-clone")
        raise SystemExit(2)
