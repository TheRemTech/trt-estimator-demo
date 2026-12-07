"""Opt-in desk run log for the Estimator (Dec 1 2026).

A desk shot once showed an old board with a new scope still unsent in the box, as if
neither New estimate nor the first Build had reached the server. Nothing recorded which runs the server saw. With this
switched on, each desk Estimator page run adds a start row when the Build form is drawn and an end row at the very end
of the script (round 10: so a Build or New estimate row shows the board as the run left it):

 at, phase ("start" / "end"), session (a random tag per browser tab), run (count in that tab), build_pressed,
 new_estimate_applied, board_lines, board_scope / box_scope (short hashes, never the text), board_matches_box

A run that stops early (st.rerun / st.stop) has no end row; the next run's start row follows it. That is expected, not
a crash. Reading guide: docs/DESK-RUN-LOG.md.

No customer name, address, phone, email, job name or scope text is written. It never changes the page.

Off by default. On: TRT_DESK_RUN_LOG=1 in the desk app's environment (restart the app to pick it up). The file is
TRT_DESK_RUN_LOG_PATH, else ~/.cache/trt-estimator/desk-run-log-<port>.jsonl (the app's own port, so lab and live on
one computer never share a file). Writing stops once the file is MAX_BYTES (5 MB); move or delete it to start again.
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from datetime import datetime
from pathlib import Path

_ON = {"1", "true", "on", "yes"}
_SESSION = "_desk_run_log_session"
_RUN = "_desk_run_log_run"
_NEW = "_desk_run_log_new_estimate"
_OPEN = "_desk_run_log_open"          # this run wrote its start row and not yet its end row
MAX_BYTES = 5 * 1024 * 1024


def enabled() -> bool:
    return str(os.environ.get("TRT_DESK_RUN_LOG") or "").strip().lower() in _ON


def _port() -> str:
    """The desk app's own port (Streamlit's server.port), or "unknown"."""
    try:
        from streamlit import config

        port = config.get_option("server.port")
        return str(int(port)) if port else "unknown"
    except Exception:
        return "unknown"


def log_path() -> Path:
    named = str(os.environ.get("TRT_DESK_RUN_LOG_PATH") or "").strip()
    if named:
        return Path(named).expanduser()
    return Path.home() / ".cache" / "trt-estimator" / f"desk-run-log-{_port()}.jsonl"


def _tag(text: object) -> str:
    words = " ".join(str(text or "").split())
    return hashlib.sha256(words.encode("utf-8")).hexdigest()[:10] if words else ""


scope_tag = _tag          #: the same scope fingerprint, for the Update guard in estimator_app.py


def mark_new_estimate(state) -> None:
    """Called from the New estimate click (its callback): the next logged run says it was applied."""
    if enabled():
        state[_NEW] = True


def _write(state, phase: str, run: int, build_pressed: bool, new_estimate_applied: bool) -> None:
    sheet = state.get("sheet_data") if isinstance(state.get("sheet_data"), dict) else {}
    board_scope = _tag(sheet.get("job"))
    box_scope = _tag(state.get("job"))
    line = {
        "at": datetime.now().isoformat(timespec="milliseconds"),
        "phase": phase,
        "session": state[_SESSION],
        "run": run,
        "build_pressed": bool(build_pressed),
        "new_estimate_applied": bool(new_estimate_applied),
        "board_lines": len(list(sheet.get("items_formula") or [])),
        "board_scope": board_scope,
        "box_scope": box_scope,
        "board_matches_box": board_scope == box_scope,
    }
    path = log_path()
    if path.exists() and path.stat().st_size >= MAX_BYTES:
        return                              # full: nothing more is written
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as out:
        out.write(json.dumps(line) + "\n")


def note(state, *, build_pressed: bool) -> None:
    """The start row for this desk Estimator page run (the Build form is drawn). Any problem writing it is ignored."""
    if not enabled():
        return
    try:
        if not state.get(_SESSION):
            state[_SESSION] = uuid.uuid4().hex[:8]
        run = int(state.get(_RUN) or 0) + 1
        state[_RUN] = run
        new = bool(state.pop(_NEW, False))
        state[_OPEN] = {"run": run, "build_pressed": bool(build_pressed), "new_estimate_applied": new}
        _write(state, "start", run, bool(build_pressed), new)
    except Exception:
        return


def new_run(state) -> None:
    """Top of every script run: a start row left open by a run that stopped early (st.rerun / st.stop) is dropped, so
 its end row is never written by a later run (on another page)."""
    state.pop(_OPEN, None)


def finish(state) -> None:
    """The end row for this run, at the very end of the script: the board as the run left it. Only after a start row
 in the same run, and once."""
    if not enabled():
        return
    try:
        opened = state.pop(_OPEN, None)
        if not isinstance(opened, dict):
            return
        _write(state, "end", int(opened["run"]), bool(opened["build_pressed"]), bool(opened["new_estimate_applied"]))
    except Exception:
        return
