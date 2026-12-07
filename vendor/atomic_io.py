"""Shared temp-file replace and a per-job fcntl lock.

Used by the lab estimator and by books/ Qwen write paths. Does not import
estimator or lab code. File contents are unchanged; only the write is atomic.
"""

from __future__ import annotations

import fcntl
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional


def job_dir_for(path: Path) -> Optional[Path]:
    """House folder under jobs/ or the bucket under overhead/, if path is inside one."""
    here = path if path.is_dir() else path.parent
    for parent in [here, *here.parents]:
        if parent.parent.name in {"jobs", "overhead"}:
            return parent
    return None


def lock_path_for(path: Path) -> Path:
    """One lock for the whole job. Other files lock beside themselves."""
    job = job_dir_for(path)
    if job is not None:
        return job / ".emc-write.lock"
    return path.parent / f".{path.name}.lock"


@contextmanager
def job_lock(path: Path) -> Iterator[None]:
    """Exclusive fcntl lock for this job (or this file, when it is not in a job)."""
    lock = lock_path_for(path)
    lock.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _fsync_file(path: Path) -> None:
    """Push the temp file to disk before the name swap."""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _replace(path: Path, write) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        write(tmp)
        _fsync_file(tmp)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def atomic_write_text(path: Path, text: str, *, encoding: str = "utf-8", locked: bool = False) -> None:
    """Write ``text`` to a temp file in the same directory, then os.replace."""
    path = Path(path)

    def _do() -> None:
        _replace(path, lambda tmp: tmp.write_text(text, encoding=encoding))

    if locked:
        _do()
        return
    with job_lock(path):
        _do()


def atomic_write_bytes(path: Path, data: bytes, *, locked: bool = False) -> None:
    """Write ``data`` to a temp file in the same directory, then os.replace."""
    path = Path(path)

    def _do() -> None:
        _replace(path, lambda tmp: tmp.write_bytes(data))

    if locked:
        _do()
        return
    with job_lock(path):
        _do()
