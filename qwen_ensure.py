""": Qwen on demand. One place that starts and stops the local Qwen container.

Every Qwen call path goes through ``call_with_ensure(url, fn,...)``: ensure(url), then the call inside
``keep_alive(url)``, which stamps last-used before the call, every KEEPALIVE_SECONDS while it is in flight, and after
it (also on error), so a long run never looks idle. Before: every Qwen call path called ``ensure(url)`` first. If:11434 answers /health it only touches the last-used stamp.
If it does not, and on-demand is switched on, it runs ``docker start ods-llama-server`` and waits for /health.

``python3 qwen_ensure.py --ensure`` is what the books icon runs first: start + wait as ensure does,
exit 3 with one line when Qwen cannot start, exit 0 and nothing else when on-demand is off.

``python3 qwen_ensure.py --idle-stop`` is what the user systemd timer runs every 5 minutes: it stops the
container when the stamp is older than 30 minutes and llama-server reports no request in flight.

On-demand is OFF until ``<state dir>/on-demand`` exists (or TRT_QWEN_ON_DEMAND=1). Off means this module
does nothing: no docker call, no stamp, no wait. Delete the file and it is off again, no restart needed.
Pricing never depends on this module: it only makes sure the server is up before the same call is made.

Standard library only, so the timer can run it with the system python3.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlparse

DEFAULT_PORT = 11434
DEFAULT_CONTAINER = "ods-llama-server"
START_WAIT_SECONDS = 90.0
IDLE_SECONDS = 30 * 60
KEEPALIVE_SECONDS = 120.0          #: stamp at least this often while a call is in flight (books/qwen_model.py too)
POLL_SECONDS = 1.0
HEALTH_TIMEOUT = 1.5
FAIL_COOLDOWN_SECONDS = 30.0
WARMING_NOTE = "Warming up Qwen… the first estimate after a quiet spell takes about 10 to 30 seconds."

_failed_at: Optional[float] = None
_failed_msg = ""


class QwenStartError(OSError):
    """Qwen is not answering and could not be started. The text is safe to show."""


def state_dir() -> Path:
    raw = os.environ.get("TRT_QWEN_STATE_DIR", "").strip()
    return Path(raw) if raw else Path(os.path.expanduser("~")) / ".local" / "state" / "trt-qwen"


def stamp_path() -> Path:
    return state_dir() / "last-used"


def marker_path() -> Path:
    return state_dir() / "on-demand"


def container_name() -> str:
    return os.environ.get("TRT_QWEN_CONTAINER", "").strip() or DEFAULT_CONTAINER


def enabled() -> bool:
    """True when on-demand is switched on. The env var wins; otherwise the marker file decides."""
    env = os.environ.get("TRT_QWEN_ON_DEMAND", "").strip().lower()
    if env in ("1", "yes", "true", "on"):
        return True
    if env in ("0", "no", "false", "off"):
        return False
    return marker_path().exists()


def is_local_qwen_url(url: str) -> bool:
    """True for the local llama-server (127.0.0.1 / localhost, port 11434). Anything else is not ours to start."""
    try:
        parsed = urlparse(str(url or ""))
        host = (parsed.hostname or "").lower()
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        return False
    return host in ("127.0.0.1", "localhost", "::1") and port == DEFAULT_PORT


def health_url(url: str = "") -> str:
    parsed = urlparse(str(url or "")) if url else None
    if parsed and parsed.hostname and parsed.port:
        return f"{parsed.scheme or 'http'}://{parsed.hostname}:{parsed.port}/health"
    return f"http://127.0.0.1:{DEFAULT_PORT}/health"


def healthy(url: str = "", *, opener: Optional[Callable] = None) -> bool:
    fetch = opener or urllib.request.urlopen
    try:
        with fetch(health_url(url), timeout=HEALTH_TIMEOUT) as resp:
            return int(getattr(resp, "status", 200) or 200) == 200
    except (OSError, urllib.error.URLError, TimeoutError, ValueError):
        return False


def touch(now: Optional[float] = None) -> None:
    """Record that Qwen was just used. Never raises: a stamp that can't be written must not stop an estimate."""
    try:
        path = stamp_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(exist_ok=True)
        stamp = time.time() if now is None else now
        os.utime(path, (stamp, stamp))
    except OSError:
        pass


def last_used() -> Optional[float]:
    try:
        return stamp_path().stat().st_mtime
    except OSError:
        return None


@contextmanager
def _lock(wait: float):
    """Cross-process lock shared by start and idle-stop, so a stop never lands between a check and a call."""
    try:
        state_dir().mkdir(parents=True, exist_ok=True)
        handle = open(state_dir() / "lock", "a+")
    except OSError:
        yield False
        return
    deadline = time.monotonic() + max(0.0, wait)
    got = False
    try:
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                got = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.2)
        yield got
    finally:
        if got:
            try:
                fcntl.flock(handle, fcntl.LOCK_UN)
            except OSError:
                pass
        handle.close()


def _docker(*args: str, timeout: float = 60.0, run=subprocess.run):
    return run(["docker", *args], capture_output=True, text=True, timeout=timeout)


def ensure(
    url: str = "",
    *,
    wait: Optional[float] = None,
    probe: Optional[Callable[[], bool]] = None,
    start: Optional[Callable[[], None]] = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> bool:
    """Make sure local Qwen answers. Returns True if it had to be started, False if it was already up
 (or on-demand is off). Raises QwenStartError when it cannot be reached in time."""
    global _failed_at, _failed_msg
    if not enabled():
        return False
    if url and not is_local_qwen_url(url):
        return False
    check = probe or (lambda: healthy(url))
    limit = START_WAIT_SECONDS if wait is None else float(wait)
    if _failed_at is not None and clock() - _failed_at < FAIL_COOLDOWN_SECONDS:
        raise QwenStartError(_failed_msg)
    with _lock(limit) as got:
        touch()                                   # before the check, so an idle-stop can't follow us in
        if check():
            _failed_at = None
            return False
        if not got:
            _failed_at, _failed_msg = clock(), _msg(limit, "another start was still running")
            raise QwenStartError(_failed_msg)
        try:
            (start or _start_container)()
        except (OSError, subprocess.SubprocessError, QwenStartError) as exc:
            _failed_at, _failed_msg = clock(), _msg(limit, str(exc)[:160])
            raise QwenStartError(_failed_msg) from exc
        deadline = clock() + limit
        while clock() < deadline:
            if check():
                touch()
                _failed_at = None
                return True
            sleep(POLL_SECONDS)
        _failed_at, _failed_msg = clock(), _msg(limit, "it did not answer in time")
        raise QwenStartError(_failed_msg)


def _msg(limit: float, why: str) -> str:
    return f"Qwen was asleep and did not wake up within {int(limit)} seconds ({why}). Try Build estimate again in a minute."


def _start_container() -> None:
    res = _docker("start", container_name())
    if res.returncode != 0:
        raise QwenStartError((res.stderr or res.stdout or "docker start failed").strip())


def _beat(done: threading.Event) -> None:
    while not done.wait(KEEPALIVE_SECONDS):
        touch()


@contextmanager
def keep_alive(url: str = ""):
    """: stamp last-used before the block, every KEEPALIVE_SECONDS while it runs (a daemon thread), and after
 it, also when it raises. Never raises from the stamp. On-demand off, or a URL that is not the local Qwen: no
 stamp and no thread; the block runs exactly as before."""
    if not enabled() or (url and not is_local_qwen_url(url)):
        yield
        return
    touch()
    done = threading.Event()
    beat = threading.Thread(target=_beat, args=(done,), name="qwen-keepalive", daemon=True)
    beat.start()
    try:
        yield
    finally:
        done.set()
        beat.join(timeout=1.0)
        touch()


def call_with_ensure(url: str, fn: Callable, *args, **kwargs):
    """: the one wrapper for a local Qwen call. ensure(url) first (QwenStartError propagates as today), then
 fn(*args, **kwargs) inside keep_alive(url). Returns what fn returns; fn's errors propagate unchanged."""
    ensure(url)
    with keep_alive(url):
        return fn(*args, **kwargs)


def is_cold(url: str = "", *, probe: Optional[Callable[[], bool]] = None) -> bool:
    """True when on-demand is on and Qwen is not answering, so the next call will have to wake it."""
    if not enabled():
        return False
    if url and not is_local_qwen_url(url):
        return False
    return not (probe or (lambda: healthy(url)))()


def requests_in_flight(*, opener: Optional[Callable] = None) -> Optional[int]:
    """llama-server /metrics ``requests_processing``. None when it can't be read."""
    fetch = opener or urllib.request.urlopen
    try:
        with fetch(f"http://127.0.0.1:{DEFAULT_PORT}/metrics", timeout=HEALTH_TIMEOUT) as resp:
            body = resp.read().decode("utf-8", "replace")
    except (OSError, urllib.error.URLError, TimeoutError, ValueError):
        return None
    match = re.search(r"^llamacpp:requests_processing\s+([0-9.]+)", body, re.MULTILINE)
    return int(float(match.group(1))) if match else None


def idle_decision(
    *,
    on: bool,
    running: bool,
    stamp: Optional[float],
    now: float,
    in_flight: Optional[int],
    idle: float = IDLE_SECONDS,
) -> str:
    """'stop', or why not: 'off', 'not-running', 'stamp-created', 'recent', 'busy', 'unknown-busy'."""
    if not on:
        return "off"
    if not running:
        return "not-running"
    if stamp is None:
        return "stamp-created"            # first look after install: idle time counts from now, never from never
    if now - stamp < idle:
        return "recent"
    if in_flight is None:
        return "unknown-busy"
    if in_flight > 0:
        return "busy"
    return "stop"


def container_running(*, run=subprocess.run) -> bool:
    try:
        res = _docker("inspect", "-f", "{{.State.Running}}", container_name(), timeout=20.0, run=run)
    except (OSError, subprocess.SubprocessError):
        return False
    return res.returncode == 0 and (res.stdout or "").strip() == "true"


def idle_stop(
    *,
    now: Optional[float] = None,
    running: Optional[Callable[[], bool]] = None,
    in_flight: Optional[Callable[[], Optional[int]]] = None,
    stop: Optional[Callable[[], None]] = None,
) -> str:
    """One timer tick. Returns the decision string; 'stop' means the container was stopped."""
    moment = time.time() if now is None else now
    if not enabled():
        return "off"
    with _lock(0.0) as got:
        if not got:
            return "locked"               # a start or call is in progress right now
        is_running = (running or container_running)()
        decision = idle_decision(
            on=True, running=is_running, stamp=last_used(), now=moment,
            in_flight=(in_flight or requests_in_flight)() if is_running else None,
        )
        if decision == "stamp-created":
            touch(moment)
        elif decision == "stop":
            (stop or _stop_container)()
    return decision


def _stop_container() -> None:
    res = _docker("stop", container_name(), timeout=120.0)
    if res.returncode != 0:
        raise QwenStartError((res.stderr or res.stdout or "docker stop failed").strip())


def main(argv: list[str]) -> int:
    if "--idle-stop" in argv:
        try:
            decision = idle_stop()
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"qwen-idle-stop: error: {str(exc)[:200]}")
            return 1
        print(f"qwen-idle-stop: {decision}")
        return 0
    if "--ensure" in argv:
        #the books icon (qwen-books-month.sh) runs this first. Off: does nothing (no docker, no stamp).
        if not enabled():
            print("qwen: on-demand is off")
            return 0
        try:
            started = ensure()
        except QwenStartError as exc:
            print(f"qwen: down: {str(exc)[:200]}")
            return 3
        print("qwen: started" if started else "qwen: up")
        return 0
    if "--status" in argv:
        stamp = last_used()
        print(json.dumps({
            "on_demand": enabled(),
            "healthy": healthy(),
            "minutes_since_last_use": None if stamp is None else round((time.time() - stamp) / 60, 1),
        }))
        return 0
    print("usage: qwen_ensure.py --idle-stop | --status | --ensure")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
