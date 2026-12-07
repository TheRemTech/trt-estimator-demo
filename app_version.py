"""One version line for the desk and the phone. No git, no secrets.

This public demo copy never shows a lab/trial caption or a version footer
(no "Lab" under page titles, no "vN · unknown" line), in any mode.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

_APP = Path(__file__).resolve().parent
_HEX = re.compile(r"^[0-9a-fA-F]{7,64}$")
_CACHE = re.compile(r"trt-phone-static-v(\d+)")
_MARKERS = (".version-sha",)
_ON = {"1", "true", "yes", "on"}


def _flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in _ON


def env_name() -> str:
    """Always blank in this demo copy. Lab/Trial flags do not label the UI."""
    return ""


def phone_cache_version(root: Path | None = None) -> str:
    """The number in ``trt-phone-static-vN``. Blank when the worker cannot be read."""
    path = (root or _APP) / "static" / "phone-view" / "sw.js"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    match = _CACHE.search(text)
    return match.group(1) if match else ""


def short_sha(root: Path | None = None) -> str:
    """Seven characters from the newest deploy marker. Blank when none is usable."""
    folder = root or _APP
    markers: list[Path] = []
    try:
        for pattern in _MARKERS:
            markers.extend(folder.glob(pattern))
    except OSError:
        return ""
    if not markers:
        return ""
    try:
        newest = max(markers, key=lambda path: (path.stat().st_mtime, path.name))
        text = newest.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    token = text.split()[0] if text.split() else ""
    if not _HEX.match(token):
        return ""
    return token[:7].lower()


def version_line(root: Path | None = None) -> str:
    """The footer line. Always blank in this demo copy, in any mode."""
    return ""


def version_payload(root: Path | None = None) -> dict:
    """Public fields only. No paths, no cookies, no environment values."""
    return {
        "line": version_line(root),
        "env": env_name(),
        "cache": phone_cache_version(root),
        "sha": short_sha(root),
    }
