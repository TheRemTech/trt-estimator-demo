"""Named app logins ( / ). Off unless TRT_APP_USERS_FILE is set.

With TRT_APP_USERS_FILE unset, app_login keeps today's one shared password and nothing here is used.

Files, all outside git (a path inside this folder is refused, as app_login does for the password file):

- TRT_APP_USERS_FILE: one line per user, ``username:hash``, the hash in app_login's PBKDF2 format. Blank lines and
 lines that start with # are skipped. A bad line rejects the whole file. One file per app: the lab file has no
 line for a live-only user and the live file none for a lab-only user. Make or change a line with
 ``python app_users.py set-password <user>``.
- TRT_APP_SESSION_STATE_FILE (default beside the session key file): each user's sign-out mark, so Sign out ends
 that user's sessions only. Mode 0600.
- TRT_APP_SIGNIN_LOG: one line per sign-in try (time, user name as typed, result, app). Never a password or a
 hash. Mode 0600, appended, rotated by size. Unset: no log.

Who may use which app, and what each role may not do, is data in app_roles.json (TRT_APP_ROLES_FILE overrides
the path). A user with no entry there, or a bad roles file, signs in nowhere (fail closed).

The app kind is TRT_APP_KIND (lab or live). When it is unset, the app's own lab switch decides (ESTIMATOR_LAB on:
lab, else live). Any other value refuses every named user.
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
import re
import secrets
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

USERS_ENV = "TRT_APP_USERS_FILE"
ROLES_ENV = "TRT_APP_ROLES_FILE"
STATE_ENV = "TRT_APP_SESSION_STATE_FILE"
LOG_ENV = "TRT_APP_SIGNIN_LOG"
KIND_ENV = "TRT_APP_KIND"
KINDS = ("lab", "live")

USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")    # no dot: the cookie is dot-separated
LOG_NAME_CAP = 64
LOG_MAX_BYTES = 256 * 1024
LOG_BACKUPS = 3
FLOOR_FACTOR = 3                      # the shared floor: this many times TRT_APP_MAX_TRIES failures...
FLOOR_WINDOW_SECONDS = 15 * 60        #... from one address within this window locks that address
_MAX_TRACKED = 2000                   # per-name and per-address counters kept (oldest dropped)

_USERS_INSIDE = (
    "Sign-in is on, but the users file is inside the app folder. "
    "Move it outside this folder and restart the app."
)
_USERS_NOT_FOUND = (
    "Sign-in is on, but the users file was not found. "
    "Check TRT_APP_USERS_FILE and restart the app."
)
_USERS_BAD = (
    "Sign-in is on, but the users file has a bad line. "
    "Set the password again with python app_users.py set-password and restart the app."
)
_USERS_EMPTY = "Sign-in is on, but the users file has no users. Add one with python app_users.py set-password."
_ROLES_BAD = "Sign-in is on, but the roles file is missing or not valid. Check app_roles.json."

_now_fn = time.time


def _now() -> float:
    return float(_now_fn())


def named_mode() -> bool:
    """True when TRT_APP_USERS_FILE is set (named logins). Unset keeps the one shared password."""
    return bool(os.environ.get(USERS_ENV, "").strip())


def _login():
    import app_login

    return app_login


# ---------------------------------------------------------------------------------------------- users file


def _outside_repo_path(raw: str) -> tuple[Path | None, str]:
    app_login = _login()
    path = Path(app_login._strip_quotes(raw)).expanduser()
    try:
        resolved = path.resolve()
    except OSError:
        return None, _USERS_NOT_FOUND
    if app_login._inside_repo(resolved):
        return None, _USERS_INSIDE
    return resolved, ""


def parse_users(text: str) -> tuple[dict[str, str], str]:
    """{username: hash} and a problem. A bad or repeated line rejects the whole file."""
    app_login = _login()
    users: dict[str, str] = {}
    for raw in text.splitlines():
        item = raw.strip()
        if not item or item.startswith("#"):
            continue
        name, sep, stored = item.partition(":")
        name = name.strip()
        stored = app_login._strip_quotes(stored.strip())
        if not sep or not USERNAME_RE.match(name) or name in users or app_login._parse_hash(stored) is None:
            return {}, _USERS_BAD
        users[name] = stored
    if not users:
        return {}, _USERS_EMPTY
    return users, ""


def load_users() -> tuple[dict[str, str], str]:
    raw = os.environ.get(USERS_ENV, "").strip()
    if not raw:
        return {}, _USERS_NOT_FOUND
    path, problem = _outside_repo_path(raw)
    if path is None:
        return {}, problem
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return {}, _USERS_NOT_FOUND
    return parse_users(text)


# ---------------------------------------------------------------------------------------------- roles


def roles_path() -> Path:
    named = os.environ.get(ROLES_ENV, "").strip()
    if named:
        return Path(named).expanduser()
    return Path(__file__).resolve().parent / "app_roles.json"


def load_roles() -> tuple[dict, str]:
    """The roles file, checked. Anything wrong: ({}, problem), and every named user is refused."""
    try:
        data = json.loads(roles_path().read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return {}, _ROLES_BAD
    users = data.get("users") if isinstance(data, dict) else None
    roles = data.get("roles") if isinstance(data, dict) else None
    if not isinstance(users, dict) or not isinstance(roles, dict):
        return {}, _ROLES_BAD
    for role in roles.values():
        if not isinstance(role, dict) or not isinstance(role.get("deny", []), list):
            return {}, _ROLES_BAD
    for entry in users.values():
        if not isinstance(entry, dict) or entry.get("role") not in roles or not isinstance(entry.get("apps"), list):
            return {}, _ROLES_BAD
    return data, ""


def app_kind() -> str:
    """'lab', 'live', or '' (unknown: every named user is refused)."""
    raw = os.environ.get(KIND_ENV, "").strip().lower()
    if raw:
        return raw if raw in KINDS else ""
    import env_switch

    return "lab" if env_switch.on("ESTIMATOR_LAB") else "live"


def user_entry(user: str) -> dict:
    data, problem = load_roles()
    if problem:
        return {}
    entry = data["users"].get(user)
    return entry if isinstance(entry, dict) else {}


def allowed_here(user: str) -> bool:
    """True when this user's roles entry lists this app kind (lab / live)."""
    kind = app_kind()
    return bool(kind) and kind in (user_entry(user).get("apps") or [])


def role_of(user: str) -> str:
    return str(user_entry(user).get("role") or "")


def _role(user: str) -> dict | None:
    data, problem = load_roles()
    if problem:
        return None
    entry = data["users"].get(user)
    if not isinstance(entry, dict):
        return None
    role = data["roles"].get(entry.get("role"))
    return role if isinstance(role, dict) else None


def can(user: str, action: str) -> bool:
    """May this user do this action here? Named logins off: yes, as today. Otherwise fail closed: no user, an
 unknown user or role, a bad roles file, or a user not allowed on this app all answer no."""
    if not named_mode():
        return True
    role = _role(user) if user else None
    if role is None or not allowed_here(user):
        return False
    return action not in (role.get("deny") or [])


def test_only(user: str) -> bool:
    """True when this user may open and change TEST customers and TEST jobs only. Unknown: True (fail closed)."""
    if not named_mode():
        return False
    role = _role(user) if user else None
    return True if role is None else bool(role.get("test_only"))


def streamlit_user() -> str:
    """The user signed in on this Streamlit run: its cookie, checked again on the server at each call. '' when
 named logins are off or there is no valid cookie (every gate then fails closed)."""
    if not named_mode():
        return ""
    try:
        import streamlit as st

        token = str(st.context.cookies.get(_login().COOKIE) or "")
    except Exception:
        return ""
    return _login().session_user(token)


def request_user(request) -> str:
    """The same for a Starlette / FastAPI request (phone screen, lab API)."""
    if not named_mode():
        return ""
    try:
        token = str(request.cookies.get(_login().COOKIE, "") or "")
    except Exception:
        return ""
    return _login().session_user(token)


def is_test_name(text: object) -> bool:
    """A TEST customer or contact name: test_paths' one rule (TEST as a whole first word, any case; "Testa Rossi" is
 real), on the whole name. Blank is not TEST.

 Round 19: a name with "/" or "\\" used to be judged by its last part, as if it were a path, so "Real\\TEST" and
 "Estimate - Real\\TEST.xlsx" passed as TEST for a TEST-only role. Names are not paths (paths go through
 may_touch_job / job_is_test): the whole name is judged, so both separators are treated alike and a real name with
 a TEST part after it is refused, on the desk and in estimate_api."""
    import test_paths

    return test_paths.is_test_word(str(text or "").strip())


DENIED = "Not allowed for this sign-in."

import contextvars

_request_user: contextvars.ContextVar[str | None] = contextvars.ContextVar("trt_request_user", default=None)


class NotAllowed(PermissionError):
    """A gated action refused for the signed-in user. The message is DENIED (no detail about why)."""


def set_request_user(user: str):
    """Called by the sign-in middleware and the lab API for each request: the user of that request."""
    return _request_user.set(user)


def reset_request_user(token) -> None:
    try:
        _request_user.reset(token)
    except (ValueError, LookupError):
        pass


def _in_streamlit_run() -> bool:
    try:
        from streamlit.runtime.scriptrunner import get_script_run_ctx

        return get_script_run_ctx(suppress_warning=True) is not None
    except Exception:
        return False


def acting_user() -> str | None:
    """Who is doing this, for the gates: a user name, '' (a web request or desk run with no valid sign-in: refused),
 or None (named logins off, or not a web sign-in at all: a command-line tool or a background job, not gated)."""
    if not named_mode():
        return None
    who = _request_user.get()
    if who is not None:
        return who
    if _in_streamlit_run():
        return streamlit_user()
    return None


def gate(action: str) -> None:
    """Raise NotAllowed when the acting user may not do this action (app_roles.json deny list)."""
    who = acting_user()
    if who is not None and not can(who, action):
        raise NotAllowed(DENIED)


def gate_as(action: str, error: type[Exception]) -> None:
    """gate, raising the caller's own error type (so the page shows the words, not a traceback)."""
    try:
        gate(action)
    except NotAllowed:
        raise error(DENIED) from None


def gate_real_as(error: type[Exception]) -> None:
    try:
        gate_real()
    except NotAllowed:
        raise error(DENIED) from None


def gate_touch(*names: object) -> None:
    """Raise NotAllowed when the acting user is TEST-only and any customer or job named is not TEST."""
    who = acting_user()
    if who is not None and not may_touch(*names, user=who):
        raise NotAllowed(DENIED)


def may(action: str, user: str | None = None) -> bool:
    """Gate for an action in app_roles.json. user None: the Streamlit run's user."""
    if not named_mode():
        return True
    return can(streamlit_user() if user is None else user, action)


def may_touch(*names: object, user: str | None = None) -> bool:
    """Gate for opening or changing a customer or job: a test_only user only when every name given is TEST."""
    if not named_mode():
        return True
    who = streamlit_user() if user is None else user
    if not who or not allowed_here(who):
        return False
    if not test_only(who):
        return True
    return bool(names) and all(is_test_name(n) for n in names)


def may_touch_job(*parts: object, user: str | None = None) -> bool:
    """Gate for opening or changing a job: a test_only user only when the job is TEST by test_paths.job_is_test
 (its key, customer name or work folder starts with TEST). Others: yes, when signed in here."""
    if not named_mode():
        return True
    who = streamlit_user() if user is None else user
    if not who or not allowed_here(who):
        return False
    if not test_only(who):
        return True
    import test_paths

    return test_paths.job_is_test(*parts)


def gate_job(*parts: object) -> None:
    who = acting_user()
    if who is not None and not may_touch_job(*parts, user=who):
        raise NotAllowed(DENIED)


def page_allowed(page: str, user: str | None = None) -> bool:
    """Desk page gate: a page in the role's pages_denied list (app_roles.json) is not drawn. Named logins off:
 every page. Unknown user or role: no page (fail closed)."""
    if not named_mode():
        return True
    who = streamlit_user() if user is None else user
    role = _role(who) if who else None
    if role is None or not allowed_here(who):
        return False
    return str(page) not in (role.get("pages_denied") or [])


def may_real(user: str | None = None) -> bool:
    """May this user open or change real (not TEST) customers, jobs or lists? False for a TEST-only role."""
    if not named_mode():
        return True
    who = streamlit_user() if user is None else user
    return bool(who) and allowed_here(who) and not test_only(who)


def gate_real() -> None:
    """Raise NotAllowed when the acting user may not touch real (not TEST) data."""
    who = acting_user()
    if who is not None and not may_real(who):
        raise NotAllowed(DENIED)


def configured() -> bool:
    users, problem = load_users()
    if problem or not users:
        return False
    _data, rproblem = load_roles()
    return not rproblem


def problem_message() -> str:
    users, problem = load_users()
    if problem:
        return problem
    _data, rproblem = load_roles()
    return rproblem or ""


# ---------------------------------------------------------------------------------------------- session state


def state_path() -> Path:
    named = os.environ.get(STATE_ENV, "").strip()
    if named:
        return Path(named).expanduser()
    key = _login().session_key_path()
    return key.with_name(key.stem + ".users.json")


_state_lock = threading.Lock()
_state_cache: tuple[str, tuple[int, int], dict] | None = None
_memory_marks: dict[str, str] = {}      # a sign-out this process could not write to the state file (kept until one is)


def _read_state(path: Path) -> dict:
    global _state_cache
    info = path.stat()
    stamp = (info.st_mtime_ns, info.st_size)
    if _state_cache and _state_cache[0] == str(path) and _state_cache[1] == stamp:
        return _state_cache[2]
    if info.st_mode & 0o077:
        os.chmod(path, 0o600)
    data = json.loads(path.read_text(encoding="utf-8"))
    marks = data.get("marks") if isinstance(data, dict) else None
    if not isinstance(marks, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in marks.items()):
        raise ValueError("bad state")
    _state_cache = (str(path), stamp, marks)
    return marks


def _write_state(path: Path, marks: dict) -> None:
    global _state_cache
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, json.dumps({"marks": marks}, sort_keys=True).encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    _state_cache = None


def user_mark(user: str) -> str:
    """This user's sign-out mark. A cookie is signed with it, so a new mark ends that user's cookies only.

 No file yet: every mark is "" (nothing signed out). A damaged file is replaced by a fresh one with a new
 mark for everyone, which ends every named session: the safe side, as app_login does with a damaged key file.
 """
    if user in _memory_marks:             # this process's sign-out that never reached the file still counts here
        return _memory_marks[user]
    try:
        path = state_path()
        with _state_lock:
            try:
                return _read_state(path).get(user, "")
            except FileNotFoundError:
                return _memory_marks.get(user, "")
            except (ValueError, UnicodeError):
                _write_state(path, {"*": secrets.token_hex(8)})
                return ""
    except OSError:
        return _memory_marks.get(user, "")


def global_mark() -> str:
    """Set when a damaged state file was replaced: part of every user's signature."""
    return user_mark("*")


def end_user_sessions(user: str) -> None:
    """Sign-out for one user: a new mark for that user only. The shared session key is not touched."""
    mark = secrets.token_hex(8)
    try:
        path = state_path()
        with _state_lock:
            try:
                marks = dict(_read_state(path))
            except FileNotFoundError:
                marks = {}
            except (ValueError, UnicodeError):
                marks = {"*": secrets.token_hex(8)}
            marks[user] = mark
            _write_state(path, marks)
        _memory_marks.pop(user, None)     # on disk now: every process (and a restart) sees it
    except OSError:
        _memory_marks[user] = mark        # not written: this process still ends that user's sessions


# ---------------------------------------------------------------------------------------------- lockout


_attempts = threading.Lock()
_by_name: dict[str, list[float]] = {}     # name -> [fails, locked_until]
_by_addr: dict[str, list[float]] = {}     # address -> failure times in the window, then locked_until at [0]


def clear_attempts() -> None:
    with _attempts:
        _by_name.clear()
        _by_addr.clear()


def _trim(table: dict) -> None:
    while len(table) > _MAX_TRACKED:
        table.pop(next(iter(table)))


def _name_key(name: str) -> str:
    return (name or "")[:LOG_NAME_CAP].lower()


def locked(name: str, addr: str, now: float) -> bool:
    with _attempts:
        entry = _by_name.get(_name_key(name))
        if entry and now < entry[1]:
            return True
        floor = _by_addr.get(addr or "-")
        return bool(floor) and now < floor[0]


def note_failure(name: str, addr: str, now: float) -> None:
    app_login = _login()
    tries = app_login._max_tries()
    span = app_login._lockout_seconds()
    with _attempts:
        key = _name_key(name)
        entry = _by_name.setdefault(key, [0.0, 0.0])
        entry[0] += 1
        if entry[0] >= tries:
            entry[1] = now + span
            entry[0] = 0
        _trim(_by_name)
        floor = _by_addr.setdefault(addr or "-", [0.0])
        times = [t for t in floor[1:] if now - t < FLOOR_WINDOW_SECONDS] + [now]
        if len(times) >= tries * FLOOR_FACTOR:
            floor[:] = [now + span]
        else:
            floor[:] = [floor[0]] + times
        _trim(_by_addr)


def note_success(name: str) -> None:
    """A right password clears that name's count. The address floor is not cleared by it."""
    with _attempts:
        _by_name.pop(_name_key(name), None)


# ---------------------------------------------------------------------------------------------- sign-in log


def _log_path() -> Path | None:
    raw = os.environ.get(LOG_ENV, "").strip()
    if not raw:
        return None
    path, _problem = _outside_repo_path(raw)
    return path


def _clean(text: str) -> str:
    out = "".join(ch if ch.isprintable() and ch not in "\t" else "?" for ch in str(text or ""))
    return out[:LOG_NAME_CAP] or "-"


def _rotate(path: Path) -> None:
    try:
        size = path.stat().st_size
    except OSError:
        return
    if size < LOG_MAX_BYTES:
        return
    for index in range(LOG_BACKUPS - 1, 0, -1):
        src = Path(f"{path}.{index}")
        if src.exists():
            src.replace(Path(f"{path}.{index + 1}"))
    path.replace(Path(f"{path}.1"))


_log_lock = threading.Lock()


def log_signin(name: str, result: str) -> None:
    """One line per try. Never raises: a log that cannot be written never blocks a sign-in."""
    try:
        path = _log_path()
        if path is None:
            return
        from zoneinfo import ZoneInfo

        stamp = datetime.fromtimestamp(_now(), ZoneInfo("America/New_York")).isoformat(timespec="seconds")
        line = f"{stamp}\tuser={_clean(name)}\tresult={_clean(result)}\tapp={app_kind() or 'unknown'}\n"
        with _log_lock:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            _rotate(path)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                os.write(fd, line.encode("utf-8"))
            finally:
                os.close(fd)
            os.chmod(path, 0o600)
    except Exception:
        pass


# ---------------------------------------------------------------------------------------------- sign-in


def check_login(name: str, password: str, addr: str = "") -> tuple[str, str]:
    """('ok', user) or (result, '') with result 'wrong', 'locked', 'missing' or 'refused'. Does not sleep.

 'refused' is a right password for a user not allowed on this app (lab / live); the page shows the same words
 as a wrong password. Every try is written to the sign-in log.
 """
    app_login = _login()
    typed = str(name or "")
    user = typed.strip().lower()
    users, problem = load_users()
    if problem or not users or not configured():
        log_signin(typed, "missing")
        return "missing", ""
    now = _now()
    if locked(user, addr, now):
        log_signin(typed, "locked")
        return "locked", ""
    stored = users.get(user, "")
    # An unknown name still costs one full hash check, so a name cannot be told from its timing.
    good = app_login.verify_password(str(password or ""), stored or "x")
    if good and allowed_here(user):
        note_success(user)
        log_signin(typed, "ok")
        return "ok", user
    note_failure(user, addr, now)
    result = "refused" if good else "fail"
    log_signin(typed, result)
    if locked(user, addr, now):
        return "locked", ""
    return ("refused" if good else "wrong"), ""


# ---------------------------------------------------------------------------------------------- set-password tool


def _write_users_file(path: Path, users: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    body = "".join(f"{name}:{users[name]}\n" for name in sorted(users))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, body.encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def set_password(path: Path, user: str, password: str) -> None:
    """Write (or replace) one user's line. Other lines are kept as they are. The file ends up 0600."""
    app_login = _login()
    if not USERNAME_RE.match(user):
        raise ValueError("Use a user name of lowercase letters, digits, _ or -.")
    if len(password) < 8:
        raise ValueError("Use at least 8 characters.")
    resolved, problem = _outside_repo_path(str(path))
    if resolved is None:
        raise ValueError(problem)
    users: dict[str, str] = {}
    if resolved.exists():
        users, bad = parse_users(resolved.read_text(encoding="utf-8"))
        if bad and bad != _USERS_EMPTY:
            raise ValueError("The users file has a bad line. Fix it by hand first.")
    users[user] = app_login.hash_password(password)
    _write_users_file(resolved, users)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Set or change one user's password in the users file. The password is never shown or stored."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    cmd = sub.add_parser("set-password", help="Set one user's password.")
    cmd.add_argument("user")
    cmd.add_argument("--file", help="The users file (default: TRT_APP_USERS_FILE).")
    cmd.add_argument("--password-file", help="Read the password from the first line of this file instead of a prompt.")
    args = parser.parse_args(argv)
    target = args.file or os.environ.get(USERS_ENV, "").strip()
    if not target:
        print("Name the users file with --file or TRT_APP_USERS_FILE.", file=sys.stderr)
        return 2
    if args.password_file:
        try:
            password = Path(args.password_file).read_text(encoding="utf-8").splitlines()[0]
        except (OSError, IndexError, UnicodeError):
            print("Could not read a password from that file.", file=sys.stderr)
            return 1
    else:
        password = getpass.getpass("New password: ")
        if password != getpass.getpass("Type it again: "):
            print("Those did not match.", file=sys.stderr)
            return 1
    try:
        set_password(Path(target), args.user.strip().lower(), password)
    except (ValueError, OSError) as err:
        print(str(err), file=sys.stderr)
        return 1
    print(f"Password set for {args.user.strip().lower()}. Restart is not needed.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
