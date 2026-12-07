"""Save follow-up day counts, draft edits, snooze dates, and the skip log.

This file writes only under the books folder. It does not email or text.
"""

from __future__ import annotations

import json
from pathlib import Path

from job_books import atomic_write_text


def put_json(path: Path, payload: dict) -> None:
    """Replace one JSON file. The caller picks the path."""
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(payload, indent=2) + "\n")


def _existing_text(path: Path) -> str:
    if not path.is_file():
        return ""
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeError:
        return path.read_bytes().decode("utf-8", errors="replace")
    except OSError:
        return ""


def append_jsonl(path: Path, record: dict) -> None:
    """Add one JSON line and keep every earlier line.

 The whole file is replaced atomically so a crash cannot tear the new line.
 """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
    existing = _existing_text(path)
    if existing and not existing.endswith("\n"):
        existing += "\n"
    atomic_write_text(path, existing + line + "\n")
