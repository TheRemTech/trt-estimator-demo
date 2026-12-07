"""One password for the estimator app. Off unless TRT_APP_LOGIN is on.

The password never lives in this folder. The app reads one hash from
TRT_APP_PASSWORD_HASH, or every hash in a file outside this folder named
by TRT_APP_PASSWORD_HASH_FILE. The file is one hash per line. Blank lines
and lines that start with # are skipped. A bad line rejects the whole
file. Live keeps a one-line file. Make a hash with:

 python app_login.py

The desk, the phone screen, and the small API use this
sign-in when it is on. The card return pages (/paid, /cancelled) stay
open. They show a short thank-you or a short cancelled line, with no
invoice, no amount, and no link into the app. The card webhook
(/stripe/webhook) stays open. The payment provider is checked by its
signature. A separate takeoff process is not gated here.

Keep me signed in on the sign-in page makes that one cookie last 14
days. The usual length still comes from TRT_APP_SESSION_HOURS. The
password is not saved on the device. Sign-out still ends every cookie.

A restart keeps people signed in. The session secret is one random
value in a file outside git: TRT_APP_SESSION_KEY_FILE, or
~/.config/trt/app-session-<id>.key. It is made once with 0600 and is never
logged or printed. Sign-out writes a new one. Deleting the file signs
everyone out.

Named logins ( / ): when TRT_APP_USERS_FILE is set, the form asks
for a user name and a password, the cookie carries the signed user name, and
Sign out ends that user's sessions only (the shared key above is not
rotated). See app_users.py. Unset, everything here is as before.
"""

from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import hmac
import os
import secrets
import sys
import threading
import time
from pathlib import Path

COOKIE = "trt_app_session"
PBKDF2_ROUNDS = 210_000
MIN_ROUNDS = 100_000
MAX_ROUNDS = 2_000_000
_SESSION_PREFIX = "v1"
_MISSING = (
    "Sign-in is on, but no password is set. "
    "Add TRT_APP_PASSWORD_HASH and restart the app."
)
_INSIDE = (
    "Sign-in is on, but the password file is inside the app folder. "
    "Move it outside this folder and restart the app."
)
_NOT_FOUND = (
    "Sign-in is on, but the password file was not found. "
    "Check TRT_APP_PASSWORD_HASH_FILE and restart the app."
)
_BAD = (
    "Sign-in is on, but the password hash is not valid. "
    "Run python app_login.py again and restart the app."
)
_WRONG = "Wrong password."
_WRONG_NAMED = "Wrong user name or password."
_SESSION_PREFIX_NAMED = "v2"
_LOCKED = "Too many tries. Wait and try again."
_NEED = "Sign in required."

_attempts = threading.Lock()
_fails = 0
_locked_until = 0.0
_now_fn = time.time
#the session secret lives in a file, so a restart or a put does not sign everyone out. _epoch is only
# the fallback for a process that cannot read or write that file (it then behaves as before: new at each start).
_epoch = secrets.token_hex(8)
SESSION_KEY_ENV = "TRT_APP_SESSION_KEY_FILE"
_KEY_BYTES = 32
_key_lock = threading.Lock()
_key_cache: tuple[str, tuple[int, int], str] | None = None  # (path, (mtime_ns, size), secret)


def login_enabled() -> bool:
    """True only when TRT_APP_LOGIN is explicitly on. Blank stays off."""
    import env_switch

    return env_switch.on("TRT_APP_LOGIN")


def _now() -> float:
    return float(_now_fn())


def _strip_quotes(value: str) -> str:
    text = value.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in {'"', "'"}:
        return text[1:-1].strip()
    return text


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64d(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def _parse_hash(stored: str) -> tuple[int, bytes, bytes] | None:
    parts = _strip_quotes(stored).split("$")
    if len(parts) != 4 or parts[0] != "pbkdf2_sha256":
        return None
    try:
        rounds = int(parts[1])
    except ValueError:
        return None
    if rounds < MIN_ROUNDS or rounds > MAX_ROUNDS:
        return None
    try:
        salt = _b64d(parts[2])
        digest = _b64d(parts[3])
    except (ValueError, TypeError):
        return None
    if not (8 <= len(salt) <= 64 and 16 <= len(digest) <= 64):
        return None
    return rounds, salt, digest


def _repo_root() -> Path:
    return Path(__file__).resolve().parent


def _inside_repo(path: Path) -> bool:
    try:
        path.resolve().relative_to(_repo_root())
    except ValueError:
        return False
    return True


def _hashes_from_file(text: str) -> tuple[tuple[str, ...], str]:
    """Every valid hash line. A bad non-blank line rejects the whole file."""
    found: list[str] = []
    for raw in text.splitlines():
        item = raw.strip()
        if not item or item.startswith("#"):
            continue
        line = _strip_quotes(item)
        if _parse_hash(line) is None:
            return (), _BAD
        found.append(line)
    if not found:
        return (), _MISSING
    return tuple(found), ""


def load_hashes() -> tuple[tuple[str, ...], str]:
    """Return (hashes, problem). problem is empty when the hashes are usable.

 TRT_APP_PASSWORD_HASH is one hash. The file may hold more than one.
 An empty result is a problem only when sign-in is on. Callers that just
 need the sentence use problem_message.
 """
    env = _strip_quotes(os.environ.get("TRT_APP_PASSWORD_HASH", ""))
    if env:
        if _parse_hash(env) is None:
            return (), _BAD
        return (env,), ""
    file_var = os.environ.get("TRT_APP_PASSWORD_HASH_FILE", "").strip()
    if not file_var:
        return (), _MISSING
    path = Path(file_var).expanduser()
    try:
        resolved = path.resolve()
    except OSError:
        return (), _NOT_FOUND
    if _inside_repo(resolved):
        return (), _INSIDE
    try:
        text = resolved.read_text(encoding="utf-8")
    except OSError:
        return (), _NOT_FOUND
    return _hashes_from_file(text)


def load_hash() -> tuple[str, str]:
    """Return (hash, problem). One hash comes back as itself.

 A file with several hashes returns the first. Callers that check the
 password or sign the session use load_hashes.
 """
    hashes, problem = load_hashes()
    if problem or not hashes:
        return "", problem
    return hashes[0], ""


def _named() -> bool:
    import app_users

    return app_users.named_mode()


def password_configured() -> bool:
    if _named():
        import app_users

        return app_users.configured()
    hashes, problem = load_hashes()
    return bool(hashes) and not problem


def problem_message() -> str:
    if _named():
        import app_users

        return app_users.problem_message() or _MISSING
    _hashes, problem = load_hashes()
    return problem or _MISSING


def hash_password(password: str, *, rounds: int = PBKDF2_ROUNDS) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        rounds,
        dklen=32,
    )
    return f"pbkdf2_sha256${rounds}${_b64e(salt)}${_b64e(digest)}"


def verify_password(password: str, stored: str) -> bool:
    """Constant-time check. A bad hash does not match."""
    parsed = _parse_hash(stored)
    if parsed is None or len(password) > 256 or "\x00" in password:
        hashlib.pbkdf2_hmac("sha256", b"trt-app-login", b"trt-app-login-dummy", PBKDF2_ROUNDS, dklen=32)
        return False
    rounds, salt, expected = parsed
    got = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        rounds,
        dklen=len(expected),
    )
    return hmac.compare_digest(got, expected)


_MIN_SESSION_SECONDS = 60
_MAX_SESSION_SECONDS = 30 * 24 * 3600
KEEP_SIGNED_IN_SECONDS = 14 * 24 * 3600


def _cap_session_span(seconds: int) -> int:
    """Keep a sign-in between one minute and 30 days."""
    if seconds < _MIN_SESSION_SECONDS:
        return _MIN_SESSION_SECONDS
    if seconds > _MAX_SESSION_SECONDS:
        return _MAX_SESSION_SECONDS
    return seconds


def session_seconds() -> int:
    raw = os.environ.get("TRT_APP_SESSION_HOURS", "").strip()
    hours = 12.0
    if raw:
        try:
            hours = float(raw)
        except ValueError:
            hours = 12.0
    return _cap_session_span(int(hours * 3600))


def keep_requested(value: object) -> bool:
    """True when this sign-in form had Keep me signed in checked."""
    return str(value or "").strip().lower() in {"1", "on", "true", "yes"}


def login_ttl(keep: bool = False) -> int:
    """Seconds for this sign-in only.

 Unchecked uses TRT_APP_SESSION_HOURS. Checked is 14 days. Both stay
 inside the one-minute floor and the 30-day cap.
 """
    if not keep:
        return session_seconds()
    return _cap_session_span(KEEP_SIGNED_IN_SECONDS)


def _max_tries() -> int:
    raw = os.environ.get("TRT_APP_MAX_TRIES", "").strip()
    try:
        value = int(raw) if raw else 5
    except ValueError:
        value = 5
    return min(20, max(1, value))


def _lockout_seconds() -> int:
    raw = os.environ.get("TRT_APP_LOCKOUT_SECONDS", "").strip()
    try:
        value = int(raw) if raw else 60
    except ValueError:
        value = 60
    return min(3600, max(1, value))


def fail_delay() -> float:
    raw = os.environ.get("TRT_APP_FAIL_DELAY", "").strip()
    try:
        value = float(raw) if raw else 0.5
    except ValueError:
        value = 0.5
    if value < 0:
        return 0.0
    return min(5.0, value)


def clear_attempts() -> None:
    global _fails, _locked_until
    with _attempts:
        _fails = 0
        _locked_until = 0.0


def session_key_path() -> Path:
    """Where the session secret is kept. Never inside git.

 TRT_APP_SESSION_KEY_FILE names it. Otherwise it is ~/.config/trt/app-session-<id>.key, where <id> comes
 from this app folder's path, so lab and live on one machine each keep their own and a sign-out on one
 does not sign out the other.
 """
    named = _strip_quotes(os.environ.get(SESSION_KEY_ENV, ""))
    if named:
        return Path(named).expanduser()
    tree = hashlib.sha256(str(_repo_root()).encode("utf-8")).hexdigest()[:12]
    return Path.home() / ".config" / "trt" / f"app-session-{tree}.key"


def _valid_secret(text: str) -> bool:
    text = text.strip()
    if len(text) != _KEY_BYTES * 2:
        return False
    try:
        bytes.fromhex(text)
    except ValueError:
        return False
    return True


def _write_secret(path: Path, secret: str, *, replace: bool) -> bool:
    """Write the secret with 0600. ``replace`` False creates only (never overwrites another process's file)."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not replace:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, (secret + "\n").encode("ascii"))
        finally:
            os.close(fd)
        os.chmod(path, 0o600)
        return True
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, (secret + "\n").encode("ascii"))
    finally:
        os.close(fd)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return True


def _session_secret() -> str:
    """The persistent session secret, read from its file (made once, 0600). Never logged or printed.

 The file is re-read when it changes, so a sign-out in one process ends the cookies in the others. If the
 file cannot be read or made, this process falls back to its own in-memory secret, as before.
 """
    global _key_cache
    try:
        path = session_key_path()
        with _key_lock:
            for _attempt in range(2):
                try:
                    info = path.stat()
                except FileNotFoundError:
                    try:
                        _write_secret(path, secrets.token_hex(_KEY_BYTES), replace=False)
                    except FileExistsError:
                        pass  # another process made it first; read theirs
                    continue
                stamp = (info.st_mtime_ns, info.st_size)
                if _key_cache and _key_cache[0] == str(path) and _key_cache[1] == stamp:
                    return _key_cache[2]
                if info.st_mode & 0o077:
                    os.chmod(path, 0o600)  # never leave it readable by others
                text = path.read_text(encoding="ascii").strip()
                if not _valid_secret(text):
                    # Empty or damaged: start a new one. Every old cookie stops working, which is the safe side.
                    _write_secret(path, secrets.token_hex(_KEY_BYTES), replace=True)
                    continue
                info = path.stat()
                _key_cache = (str(path), (info.st_mtime_ns, info.st_size), text)
                return text
    except (OSError, UnicodeError, ValueError):
        pass
    return _epoch


def end_session() -> None:
    """Sign-out. Older cookies stop working, including on another phone, and after a restart.

 Shared password only. Named logins never call this: their Sign out is app_users.end_user_sessions(user)."""
    global _epoch, _key_cache
    _epoch = secrets.token_hex(8)
    try:
        path = session_key_path()
        with _key_lock:
            _write_secret(path, secrets.token_hex(_KEY_BYTES), replace=True)
            _key_cache = None
    except OSError:
        pass  # no file to rotate: the in-memory secret above was rotated


def _locked(now: float) -> bool:
    with _attempts:
        return now < _locked_until


def _note_failure(now: float) -> None:
    global _fails, _locked_until
    with _attempts:
        _fails += 1
        if _fails >= _max_tries():
            _locked_until = now + _lockout_seconds()
            _fails = 0


def _note_success() -> None:
    clear_attempts()


def _matches_any(password: str, hashes: tuple[str, ...]) -> bool:
    """True when any hash matches. Every hash is checked, then the results are ORed.

 verify_password uses hmac.compare_digest. The loop does not return early,
 so two hashes take the same time when the first one already matches.
 """
    matched = False
    for stored in hashes:
        matched = matched | verify_password(password, stored)
    return matched


def check_password(password: str) -> str:
    """'ok', 'locked', 'missing', or 'wrong'. Does not sleep."""
    hashes, problem = load_hashes()
    if problem or not hashes:
        return "missing"
    now = _now()
    if _locked(now):
        return "locked"
    if _matches_any(password, hashes):
        _note_success()
        return "ok"
    _note_failure(now)
    if _locked(now):
        return "locked"
    return "wrong"


def _session_key() -> bytes:
    hashes, problem = load_hashes()
    if problem or not hashes:
        return b""
    # One hash joins as itself, so a one-line file signs the same key as today.
    material = "\n".join(sorted(hashes))
    return hmac.new(b"trt-app-session-v1", material.encode("utf-8"), hashlib.sha256).digest()


def _mac(exp: int, nonce: str) -> str:
    key = _session_key()
    if not key:
        return ""
    msg = f"{_SESSION_PREFIX}.{exp}.{nonce}.{_session_secret()}".encode("utf-8")
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def _user_mac(user: str, exp: int, nonce: str) -> str:
    """Named logins: signed with that user's own hash (a new password or a deleted line ends the user's cookies),
 the shared session secret (restarts keep it), and the user's sign-out mark (Sign out ends only that user's)."""
    import app_users

    users, problem = app_users.load_users()
    stored = users.get(user, "") if not problem else ""
    key = hmac.new(b"trt-app-session-v2", (stored or "no-user").encode("utf-8"), hashlib.sha256).digest()
    msg = (f"{_SESSION_PREFIX_NAMED}.{user}.{exp}.{nonce}.{_session_secret()}."
           f"{app_users.user_mark(user)}.{app_users.global_mark()}").encode("utf-8")
    mac = hmac.new(key, msg, hashlib.sha256).hexdigest()
    return mac if stored else ""


def make_session(*, now: float | None = None, ttl: int | None = None, user: str = "") -> str:
    current = _now() if now is None else now
    span = session_seconds() if ttl is None else ttl
    exp = int(current + span)
    nonce = secrets.token_hex(8)
    if _named():
        return f"{_SESSION_PREFIX_NAMED}.{user}.{exp}.{nonce}.{_user_mac(user, exp, nonce)}"
    return f"{_SESSION_PREFIX}.{exp}.{nonce}.{_mac(exp, nonce)}"


def session_user(token: str, *, now: float | None = None) -> str:
    """Named logins: the signed-in user name when the cookie is signed, not expired, the user is still in the users
 file and allowed on this app; else ''. With named logins off there are no names: always ''."""
    if not _named():
        return ""
    import app_users

    current = _now() if now is None else now
    parts = str(token or "").split(".")
    well = len(parts) == 5 and parts[0] == _SESSION_PREFIX_NAMED
    user, exp, nonce, given = (parts[1], 0, parts[3], parts[4]) if well else ("", 0, "", "")
    if well:
        try:
            exp = int(parts[2])
        except ValueError:
            well = False
    well = well and bool(app_users.USERNAME_RE.match(user)) and bool(nonce) and exp > 0
    expected = _user_mac(user, exp, nonce) if well else ""
    if not expected:
        hmac.compare_digest("0" * 64, "1" * 64)          # same work for a bad cookie
        return ""
    if len(given) != len(expected) or not hmac.compare_digest(given, expected):
        return ""
    if current >= float(exp) or not app_users.allowed_here(user):
        return ""
    return user


def session_valid(token: str, *, now: float | None = None) -> bool | str:
    """True when the cookie is signed and not expired. Named logins: the user name, or False."""
    if _named():
        return session_user(token, now=now) or False
    current = _now() if now is None else now
    parts = str(token or "").split(".")
    exp = 0
    nonce = ""
    given = ""
    well = False
    if len(parts) == 4 and parts[0] == _SESSION_PREFIX:
        try:
            exp = int(parts[1])
            nonce = parts[2]
            given = parts[3]
            well = bool(nonce) and exp > 0
        except ValueError:
            well = False
    expected = _mac(exp, nonce) if well else _mac(0, "0")
    if not expected or len(given) != len(expected):
        given = "0" * (len(expected) or 64)
        well = False
        if not expected:
            return False
    match = hmac.compare_digest(given, expected)
    if not well or not match:
        return False
    return current < float(exp)


def safe_next(value: object) -> str:
    """A same-site path, or '/'.

 It has to start with one slash. '//' and a scheme are refused.
 """
    text = str(value or "").strip()
    if not text.startswith("/") or text.startswith("//") or text.startswith("/\\"):
        return "/"
    if any(mark in text for mark in ("\\", "://", "\n", "\r", "\t", " ")):
        return "/"
    path, _, _query = text.partition("?")
    if ":" in path:
        return "/"
    if path.startswith("/app-login") or path.startswith("/app-logout"):
        return "/"
    return text


def next_from_request(path: object, query: object = "") -> str:
    """The path plus its query, when that is still a same-site path."""
    text = str(path or "").strip() or "/"
    if isinstance(query, bytes):
        extra = query.decode("latin-1", "ignore")
    else:
        extra = str(query or "")
    extra = extra.strip()
    if extra.startswith("?"):
        extra = extra[1:]
    if extra:
        text = text + "?" + extra
    return safe_next(text)


def _norm(path: str) -> str:
    if path != "/" and path.endswith("/"):
        return path.rstrip("/")
    return path or "/"


def _exempt(path: str) -> bool:
    """Return pages, the card webhook, and health stay open."""
    return _norm(path) in {
        "/app-login",
        "/app-logout",
        "/paid",
        "/cancelled",
        "/stripe/webhook",
        "/_stcore/health",
    }


def token_from_cookie_header(header: str) -> str:
    """The session value from a Cookie header, or blank."""
    prefix = COOKIE + "="
    for part in str(header or "").split(";"):
        item = part.strip()
        if item.startswith(prefix):
            return item[len(prefix) :]
    return ""


def _phone_path(path: str) -> bool:
    norm = _norm(path)
    return (
        norm == "/phone-view"
        or norm.startswith("/phone-view/")
        or norm == "/app/static/phone-view"
        or norm.startswith("/app/static/phone-view/")
        or norm == "/static/phone-view"
        or norm.startswith("/static/phone-view/")
    )


def _api_path(path: str) -> bool:
    norm = _norm(path)
    if norm == "/phone-view" or norm.startswith("/phone-view/"):
        return True
    if norm.startswith("/_stcore") or norm.startswith("/media") or norm.startswith("/component"):
        return True
    return False


def _phone_view_on() -> bool:
    import phone_job_view

    return phone_job_view.view_enabled()


def _token(scope: dict) -> str:
    raw = ""
    for key, value in scope.get("headers") or []:
        if key == b"cookie":
            raw = value.decode("latin-1")
            break
    return token_from_cookie_header(raw)


def check_login(username: str, password: str, addr: str = "") -> tuple[str, str]:
    """('ok', user) or (result, ''). Named logins only; the shared password uses check_password."""
    import app_users

    return app_users.check_login(username, password, addr)


def _try_login(username: object, password: object, addr: str) -> tuple[str, str]:
    if _named():
        return check_login(str(username or ""), str(password or ""), addr)
    return check_password(str(password or "")), ""


def _wrong_message(result: str) -> str:
    if result == "locked":
        return _LOCKED
    return _WRONG_NAMED if _named() else _WRONG


def answer_login(
    password: str,
    next_path: object,
    *,
    keep: bool = False,
    username: str = "",
    addr: str = "",
) -> tuple[int, str, str | None]:
    """Sync sign-in for the card return server.

 303: the second value is the redirect path and the third is the session token.
 Any other status: the second value is HTML and the third is None.
 keep is this login's Keep me signed in box. It only changes that cookie's life.
 """
    nxt = safe_next(next_path)
    if not login_enabled():
        return 303, "/", None
    result, user = _try_login(username, password, addr)
    if result == "ok":
        return 303, nxt, make_session(ttl=login_ttl(keep), user=user)
    if result == "missing":
        page = login_page_html(message=problem_message(), show_form=False, next_path=nxt)
        return 503, page, None
    delay = fail_delay()
    if delay:
        time.sleep(delay)
    message = _wrong_message(result)
    page = login_page_html(message=message, show_form=True, next_path=nxt, keep=keep)
    status = 429 if result == "locked" else 401
    return status, page, None


def _no_store(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "same-origin"
    return response


def login_page_html(
    *,
    message: str = "",
    show_form: bool = True,
    next_path: str = "/",
    keep: bool = False,
) -> str:
    import html

    note = f"<p class='note'>{html.escape(message)}</p>" if message else ""
    form = ""
    if show_form:
        nxt = html.escape(safe_next(next_path), quote=True)
        mark = " checked" if keep else ""
        who = ""
        if _named():
            who = """
  <label for="username">User name</label>
  <input id="username" name="username" type="text" autocomplete="username" autocapitalize="off" autocorrect="off" spellcheck="false" maxlength="64" required>"""
        form = f"""
<form method="post" action="/app-login" autocomplete="on">
  <input type="hidden" name="next" value="{nxt}">{who}
  <label for="password">Password</label>
  <input id="password" name="password" type="password" autocomplete="current-password" autocapitalize="off" autocorrect="off" spellcheck="false" enterkeyhint="go" required>
  <label class="keep" for="keep">
    <input id="keep" name="keep" type="checkbox" value="1"{mark}>
    Keep me signed in
  </label>
  <button type="submit">Sign in</button>
</form>
"""
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light">
<title>Sign in</title>
<style>
  body {{ margin: 0; background: #F7F5F2; color: #1C1B19;
    font-family: "IBM Plex Sans", "Segoe UI", sans-serif; }}
  main {{ max-width: 24rem; margin: 0 auto; padding: 2.5rem 1.25rem 3rem; }}
  h1 {{ font-size: 1.6rem; font-weight: 600; margin: 0 0 0.25rem; }}
  p {{ margin: 0 0 1rem; line-height: 1.4; }}
  .shop {{ color: #6E6A62; }}
  label {{ display: block; font-weight: 600; margin: 0.75rem 0 0.35rem; }}
  input {{ width: 100%; box-sizing: border-box; font-size: 16px; padding: 0.7rem 0.75rem;
    border: 1px solid #E3DCD0; border-radius: 6px; background: #fff; color: #1C1B19; }}
  label.keep {{ display: flex; align-items: center; gap: 0.65rem; font-weight: 600;
    margin: 0.85rem 0 0; min-height: 44px; }}
  label.keep input {{ width: 1.25rem; height: 1.25rem; margin: 0; padding: 0; flex: 0 0 auto;
    accent-color: #2A2A2A; }}
  button {{ width: 100%; margin-top: 1rem; min-height: 48px; font-size: 16px; font-weight: 600;
    border: 0; border-radius: 6px; background: #2A2A2A; color: #fff; }}
  .note {{ background: #fff; border: 1px solid #E3DCD0; border-radius: 6px; padding: 0.75rem; }}
</style>
</head>
<body>
<main>
  <h1>Sign in</h1>
  <p class="shop">The Remediation Tech</p>
  <p>{"Sign in with your user name." if _named() else "One password for this app."}</p>
  {note}
  {form}
</main>
</body>
</html>
"""


def deny_request(path: str, token: str, *, api: bool, query: object = "") -> object | None:
    """A response when this request must stop, or None when it may continue.

 Phone routes stay 404 while TRT_PHONE_JOB_VIEW is off, same as today.
 """
    if not login_enabled():
        return None
    if _exempt(path):
        return None
    if _phone_path(path) and not _phone_view_on():
        return None
    from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse

    if password_configured() and session_valid(token):
        return None
    if api or _api_path(path):
        if not password_configured():
            body = {"detail": problem_message()}
            status = 503
        else:
            body = {"detail": _NEED}
            status = 401
        return _no_store(JSONResponse(body, status_code=status))
    if not password_configured():
        page = login_page_html(message=problem_message(), show_form=False)
        return _no_store(HTMLResponse(page, status_code=503))
    nxt = next_from_request(path, query)
    from urllib.parse import quote

    target = "/app-login?next=" + quote(nxt, safe="")
    return _no_store(RedirectResponse(target, status_code=303))


def _attach_cookie(response, *, keep: bool = False, user: str = "") -> None:
    # Secure stays off. The shop LAN is plain http, and private network serve
    # talks to this app over http. Safari still keeps the cookie on the
    # https phone address. SameSite=Lax keeps it on this host.
    # Keep me signed in only changes how long this cookie lasts.
    span = login_ttl(keep)
    response.set_cookie(
        COOKIE,
        make_session(ttl=span, user=user),
        max_age=span,
        path="/",
        httponly=True,
        samesite="lax",
    )


def _clear_cookie(response) -> None:
    response.delete_cookie(COOKIE, path="/", samesite="lax")


async def login_page(request) -> object:
    from starlette.responses import HTMLResponse, RedirectResponse

    if not login_enabled():
        return _no_store(RedirectResponse("/", status_code=303))
    if request.method == "POST":
        form = await request.form()
        nxt = safe_next(form.get("next"))
        keep = keep_requested(form.get("keep"))
        addr = request.client.host if getattr(request, "client", None) else ""
        result, user = _try_login(form.get("username"), form.get("password"), addr)
        if result == "ok":
            response = _no_store(RedirectResponse(nxt, status_code=303))
            _attach_cookie(response, keep=keep, user=user)
            return response
        if result == "missing":
            page = login_page_html(message=problem_message(), show_form=False, next_path=nxt)
            return _no_store(HTMLResponse(page, status_code=503))
        delay = fail_delay()
        if delay:
            import asyncio

            await asyncio.sleep(delay)
        message = _wrong_message(result)
        page = login_page_html(message=message, show_form=True, next_path=nxt, keep=keep)
        status = 429 if result == "locked" else 401
        return _no_store(HTMLResponse(page, status_code=status))
    nxt = safe_next(request.query_params.get("next"))
    if not password_configured():
        page = login_page_html(message=problem_message(), show_form=False, next_path=nxt)
        return _no_store(HTMLResponse(page, status_code=503))
    token = request.cookies.get(COOKIE, "")
    if session_valid(token):
        return _no_store(RedirectResponse(nxt, status_code=303))
    if not _named() and _locked(_now()):
        page = login_page_html(message=_LOCKED, show_form=True, next_path=nxt)
        return _no_store(HTMLResponse(page, status_code=429))
    page = login_page_html(show_form=True, next_path=nxt)
    return _no_store(HTMLResponse(page, status_code=200))


async def logout_page(_request) -> object:
    from starlette.responses import RedirectResponse

    if _named():
        # Named logins: only the user of this cookie is signed out. The shared key is never rotated here, so
        # nobody else is signed out. A cookie that is not valid any more ends nothing.
        user = session_user(_request.cookies.get(COOKIE, "")) if hasattr(_request, "cookies") else ""
        if user:
            import app_users

            app_users.end_user_sessions(user)
    else:
        end_session()
    target = "/app-login" if login_enabled() else "/"
    response = _no_store(RedirectResponse(target, status_code=303))
    _clear_cookie(response)
    return response


PAID_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Payment received</title>
</head>
<body>
<p>Thank you, payment received - The Remediation Tech</p>
</body>
</html>
"""

CANCELLED_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Payment not completed</title>
</head>
<body>
<p>Payment not completed</p>
</body>
</html>
"""


def _customer_page(page: str):
    """A return page. The text is fixed. The request is not copied into it."""
    from starlette.responses import HTMLResponse

    response = HTMLResponse(page, status_code=200)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


async def paid_page(_request) -> object:
    return _customer_page(PAID_PAGE)


async def cancelled_page(_request) -> object:
    return _customer_page(CANCELLED_PAGE)


def routes() -> list:
    from starlette.routing import Route

    return [
        Route("/paid", paid_page, methods=["GET"]),
        Route("/cancelled", cancelled_page, methods=["GET"]),
        Route("/app-login", login_page, methods=["GET", "POST"]),
        Route("/app-logout", logout_page, methods=["GET", "POST"]),
    ]


class LoginMiddleware:
    """Stops desk and phone requests when sign-in is on.

 When the flag is off this calls the rest of the app and changes nothing.
 /paid and /cancelled always show the short public page.
 WebSocket and lifespan traffic pass straight through.
 """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        kind = scope.get("type")
        path = scope.get("path") or "/"
        if kind == "http" and _norm(path) in {"/paid", "/cancelled"}:
            page = PAID_PAGE if _norm(path) == "/paid" else CANCELLED_PAGE
            await _customer_page(page)(scope, receive, send)
            return
        if kind not in {"http", "websocket"} or not login_enabled():
            await self.app(scope, receive, send)
            return
        if _exempt(path):
            await self.app(scope, receive, send)
            return
        if kind == "websocket":
            await self._websocket(scope, receive, send, path)
            return
        denied = deny_request(
            path,
            _token(scope),
            api=_api_path(path),
            query=scope.get("query_string") or b"",
        )
        if denied is not None:
            await denied(scope, receive, send)
            return
        if _named():
            #the role gates (app_users.gate*) read this request's user. Set for this request only.
            import app_users

            mark = app_users.set_request_user(session_user(_token(scope)))
            try:
                await self.app(scope, receive, send)
            finally:
                app_users.reset_request_user(mark)
            return
        await self.app(scope, receive, send)

    async def _websocket(self, scope, receive, send, path: str) -> None:
        if _phone_path(path) and not _phone_view_on():
            await self.app(scope, receive, send)
            return
        if password_configured() and session_valid(_token(scope)):
            await self.app(scope, receive, send)
            return
        body = problem_message() if not password_configured() else _NEED
        payload = body.encode("utf-8")
        await send(
            {
                "type": "websocket.http.response.start",
                "status": 401 if password_configured() else 503,
                "headers": [
                    (b"content-type", b"text/plain; charset=utf-8"),
                    (b"cache-control", b"no-store"),
                ],
            }
        )
        await send({"type": "websocket.http.response.body", "body": payload, "more_body": False})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Print a password hash for the estimator sign-in. The password is not stored."
    )
    parser.add_argument(
        "--password-stdin",
        action="store_true",
        help="Read one password from stdin. The normal way is a prompt.",
    )
    args = parser.parse_args(argv)
    if args.password_stdin:
        password = sys.stdin.readline()
        if password.endswith("\n"):
            password = password[:-1]
    else:
        password = getpass.getpass("Password: ")
        again = getpass.getpass("Type it again: ")
        if password != again:
            print("Those did not match.", file=sys.stderr)
            return 1
    if len(password) < 8:
        print("Use at least 8 characters.", file=sys.stderr)
        return 1
    print(hash_password(password))
    print(
        "Copy that line into TRT_APP_PASSWORD_HASH, or into a file outside this folder. Do not commit it.",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

