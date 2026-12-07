"""One last quote on this computer. A new estimate replaces it. Never emailed."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path

LAST_PATH = Path(__file__).resolve().parent / "last_estimate.json"

_SHEET_KEYS = (
    "customer_name",
    "customer_address",
    "customer_phone",
    "job",
    "job_name",
    "blank_started",
    "build_mode",
    "items_formula",
    "items_index",
    "avg_formula",
    "avg_index",
    "avg_blended",
    "customer_notes",
    "materials_rows",
    "materials_markup",
    "payment_schedule",
    "first_payment_percent",
    "payment_terms",
    "valid_until",
    "materials_footer",
)

# Engine / rule sources that invalidate an open board when newer than the board.
_STALE_ENGINE_GLOBS = (
    "pricing_engine.py",
    "rule_engine.py",
    "rule_table.py",
    "job_reader.py",
    "labor_slices.py",
    "scope_flags.py",
    "rule-table/rule-table-lines.csv",
)

STALE_BOARD_MESSAGE = "Board may be stale — regenerate."


def engine_source_paths(root: Path | None = None) -> list[Path]:
    base = root or Path(__file__).resolve().parent
    out: list[Path] = []
    for rel in _STALE_ENGINE_GLOBS:
        p = base / rel
        if p.is_file():
            out.append(p)
    return out


def board_mtime(last_path: Path | None = None, sheet_saved_at: str | None = None) -> float | None:
    """Newest timestamp we treat as 'when this board was built'."""
    path = last_path or LAST_PATH
    times: list[float] = []
    if path.is_file():
        times.append(path.stat().st_mtime)
    if sheet_saved_at:
        try:
            times.append(datetime.fromisoformat(sheet_saved_at).timestamp())
        except ValueError:
            pass
    return max(times) if times else None


def _norm_input(value: object) -> str:
    return " ".join(str(value or "").split()).casefold()


def inputs_differ(saved: dict | None, current: dict | None) -> bool:
    """True when the quote the board was built from is not what is on the form."""
    saved = saved or {}
    current = current or {}
    for key in ("job", "customer_name", "customer_address"):
        if _norm_input(current.get(key)) != _norm_input(saved.get(key)):
            return True
    return False


def engine_fingerprint(root: Path | None = None) -> str:
    """Content of the engine and rule files. A touch that does not change bytes does not."""
    digest = hashlib.sha256()
    for path in engine_source_paths(root):
        digest.update(path.name.encode("utf-8"))
        digest.update(b"\0")
        try:
            digest.update(path.read_bytes())
        except OSError:
            digest.update(b"-")
    return digest.hexdigest()


def board_may_be_stale(
    *,
    last_path: Path | None = None,
    sheet_saved_at: str | None = None,
    engine_paths: list[Path] | None = None,
    root: Path | None = None,
    stored_fingerprint: str | None = None,
    current_fingerprint: str | None = None,
) -> bool:
    """True when the engine or rule table content is newer than this board.

 A saved fingerprint wins over file dates, so a file that was only
 touched (same bytes) does not mark the board stale.
 """
    if stored_fingerprint and current_fingerprint:
        return stored_fingerprint != current_fingerprint
    board = board_mtime(last_path=last_path, sheet_saved_at=sheet_saved_at)
    if board is None:
        return False
    paths = engine_paths if engine_paths is not None else engine_source_paths(root)
    for p in paths:
        try:
            if p.is_file() and p.stat().st_mtime > board + 0.5:
                return True
        except OSError:
            continue
    return False


def load() -> dict | None:
    if not LAST_PATH.exists():
        return None
    try:
        raw = json.loads(LAST_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict):
        return None
    sheet = raw.get("sheet_data")
    if not isinstance(sheet, dict):
        return None
    # Formula-only quotes store items_index as null. Need Formula lines to restore.
    if not sheet.get("items_formula"):
        return None
    for key in _SHEET_KEYS:
        sheet.setdefault(key, "" if key in ("customer_name", "customer_address", "job") else None)
    adjusted = raw.get("adjusted")
    if not isinstance(adjusted, dict) or not adjusted.get("items"):
        adjusted = None
    return {
        "sheet_data": sheet,
        "adjusted": adjusted,
        "saved_at": raw.get("saved_at") or "",
        "engine_fingerprint": str(raw.get("engine_fingerprint") or ""),
    }


def save(sheet_data: dict, adjusted: dict | None = None) -> None:
    try:
        from scope_flags import RULES_VERSION
    except Exception:
        RULES_VERSION = ""
    payload = {
        "sheet_data": {
            key: sheet_data.get(key)
            for key in _SHEET_KEYS
        },
        "adjusted": adjusted if isinstance(adjusted, dict) and adjusted.get("items") else None,
        "saved_at": datetime.now().isoformat(timespec="seconds"),
        "rules_version": RULES_VERSION,
        "engine_fingerprint": engine_fingerprint(),
    }
    LAST_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def clear() -> None:
    try:
        LAST_PATH.unlink(missing_ok=True)
    except OSError:
        pass
