"""Replace a JSON file, or hold a lock while one save runs.

The invoice book, the change-order book, the job and quote book, the PO
book, punch lists, selections, subs, crew hours, the lead inbox, and the
Google calendar sidecar all wrote JSON the same way: a temp file in the
same folder, then os.replace. The four company books also copy the old
file to name.bak and wait on a lock. This module is that copy. It does
not fsync, and it does not use the lock in books/atomic_io.py.
"""

from __future__ import annotations

import json
import os
from pathlib import Path


def replace_json(path: Path, payload: dict, *, backup: bool = False) -> None:
    """Write indented JSON and a final newline, then rename it into place.

 backup=True copies the current file to name.bak first, when that file
 is already there. The invoice, change-order, job/quote, and PO books
 do that. Punch lists, selections, and the lead inbox do not.
 """
    path.parent.mkdir(parents=True, exist_ok=True)
    if backup and path.is_file():
        path.with_name(path.name + ".bak").write_bytes(path.read_bytes())
    text = json.dumps(payload, indent=2) + "\n"
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def with_file_lock(lock_file: Path, fn, *, timeout: float, busy: str):
    """One writer at a time. The busy string is the error the caller already used."""
    import fcntl
    import time

    lock_file.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    with open(lock_file, "a+", encoding="utf-8") as lock_f:
        while True:
            try:
                fcntl.flock(lock_f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    from job_books import JobBooksError

                    raise JobBooksError(busy)
                time.sleep(0.05)
        try:
            return fn()
        finally:
            fcntl.flock(lock_f.fileno(), fcntl.LOCK_UN)
