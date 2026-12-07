"""Optional crash reports to a self-hosted GlitchTip server.

Off unless TRT_GLITCHTIP is 1 and a DSN is available. The DSN is
GLITCHTIP_DSN. If that variable is not in the environment, it is
read from ~/.config/trt/glitchtip.env when that file exists.
A missing file changes nothing. The DSN is never printed.

GlitchTip speaks the Sentry protocol, so this uses sentry-sdk.
Reports are errors only. A report keeps the exception type, the
file, function, and line of each stack frame, the app commit, and
the page name. It also keeps the event id and the UTC time the
SDK stamped, because sentry-sdk 2.72 will not send a report that
is missing the event id. The exception text is left off. Job
folders, job keys, names, and amounts show up in that text in too
many shapes to scrub safely.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

_DSN_ENV = "GLITCHTIP_DSN"
_FLAG_ENV = "TRT_GLITCHTIP"
_RELEASE_ENV = "TRT_APP_RELEASE"

_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_PHONE = re.compile(r"(?:\+?1[\s.\-]?)?\(?\d{3}\)?[\s.\-]?\d{3}[\s.\-]?\d{4}\b")
_STREET = re.compile(
    r"\b\d{1,6}\s+(?:[A-Za-z0-9.'\-]+\s+){1,6}"
    r"(?:Street|St|Avenue|Ave|Road|Rd|Boulevard|Blvd|Drive|Dr|"
    r"Lane|Ln|Pike|Way|Court|Ct|Place|Pl|Terrace|Ter)\b\.?",
    re.IGNORECASE,
)
_NAME = re.compile(r"\b[A-Z][a-z]{1,20}(?:\s+[A-Z][a-z]{1,20})+\b")
_JOB_KEY = re.compile(
    r"\b[A-Za-z][A-Za-z0-9]*_\d{1,6}-[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*\b"
)
_PATH = re.compile(r"(?:~|/|(?:[A-Za-z]:)?\\)(?:[^\\/\s]+[/\\])+[^\\/\s]*")
_MONEY = re.compile(
    r"\$?\d{1,3}(?:,\d{3})+(?:\.\d{2})?|\$\d+(?:\.\d{2})?|\b\d+\.\d{2}\b"
)
_LOOSE_ADDRESS = re.compile(r"\b\d{2,6}\s+[A-Za-z]{2,}\b", re.IGNORECASE)
_TEXT_PATTERNS = (_EMAIL, _PHONE, _STREET, _NAME, _JOB_KEY, _PATH, _MONEY, _LOOSE_ADDRESS)
_SENSITIVE_KEY = re.compile(
    r"name|customer|phone|email|e-mail|address|street|session|"
    r"body|user|contact|cookie|token|password|secret|query|"
    r"job_key|job|folder|path|invoice|amount|total|billed|paid|"
    r"balance|price|quote|city|zip|postal|note|scope|lead|"
    r"client|homeowner|mobile|cell",
    re.IGNORECASE,
)
_SAFE_RELEASE = re.compile(r"[A-Za-z0-9._+\-]{1,80}\Z")
_GIT_SHA = re.compile(r"[0-9a-f]{7,40}\Z")
_FUNC = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z|<[A-Za-z_][A-Za-z0-9_]*>\Z")
_FILE = re.compile(r"[A-Za-z0-9_.\-]+\Z")
_PAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .'/+\-]{0,39}\Z")
_EXC_TYPE = re.compile(r"[A-Za-z_][A-Za-z0-9_.]*\Z")
# sentry-sdk 2.72 sets event_id to uuid.uuid4.hex before before_send.
_EVENT_ID = re.compile(r"[0-9a-f]{32}\Z")
# sentry_sdk.utils.format_timestamp, the clock string on the event.
_TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z\Z")

_started = False
_resolved_dsn = ""


def _flag_on() -> bool:
    return os.environ.get(_FLAG_ENV, "").strip() == "1"


def _config_path() -> Path:
    return Path.home() / ".config" / "trt" / "glitchtip.env"


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1].strip()
    return value


def _dsn_from_file() -> str:
    """Read GLITCHTIP_DSN from the the shop computer config file. Missing file returns blank."""
    try:
        path = _config_path()
        if not path.is_file():
            return ""
        text = path.read_text(encoding="utf-8")
    except Exception:
        return ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        key, value = line.split("=", 1)
        if key.strip() != _DSN_ENV:
            continue
        found = _unquote(value)
        if found:
            return found
    return ""


def _resolve_dsn() -> str:
    dsn = os.environ.get(_DSN_ENV, "").strip()
    if dsn:
        return dsn
    return _dsn_from_file()


def init_if_configured() -> bool:
    """Start crash reports when the flag is 1 and a DSN is set."""
    global _started, _resolved_dsn
    if not _flag_on():
        return False
    dsn = _resolve_dsn()
    if not dsn:
        return False
    if _started:
        return True
    _resolved_dsn = dsn
    try:
        import sentry_sdk

        release = _release()
        sentry_sdk.init(
            dsn=dsn,
            send_default_pii=False,
            include_local_variables=False,
            include_source_context=False,
            traces_sample_rate=0,
            profiles_sample_rate=0,
            profile_session_sample_rate=0,
            auto_session_tracking=False,
            max_request_body_size="never",
            max_breadcrumbs=0,
            send_client_reports=False,
            server_name="",
            before_send=scrub_event,
            release=release or None,
        )
    except Exception:
        return False
    _started = True
    return True


def scrub_event(event, hint=None):
    """Drop customer and job data. Keep type, file, function, and line.

 Also keep event_id and the SDK clock time. sentry-sdk 2.72 reads
 event_id after this hook when it builds the envelope. Without that
 id, capture_exception returns None and the report is never sent.
 """
    try:
        return _scrub_event(event, hint)
    except Exception:
        out = {
            "level": "error",
            "exception": {
                "values": [
                    {
                        "type": "Exception",
                        "value": "",
                        "stacktrace": {"frames": []},
                    }
                ]
            },
        }
        _copy_send_fields(event, out)
        return out


def _scrub_event(event, hint):
    if not isinstance(event, dict):
        return None
    secrets = _harvest(event, hint)
    values = []
    for item in _exception_values(event):
        if not isinstance(item, dict):
            continue
        exc_type = str(item.get("type") or "Exception")
        if not _EXC_TYPE.fullmatch(exc_type):
            exc_type = "Exception"
        frames = []
        stack = item.get("stacktrace") if isinstance(item.get("stacktrace"), dict) else {}
        for frame in stack.get("frames") or []:
            kept = _keep_frame(frame, secrets)
            if kept:
                frames.append(kept)
        # The words of the error are omitted. They carry job folders,
        # job keys, street text, and amounts that a pattern will miss.
        values.append(
            {
                "type": exc_type,
                "value": "",
                "stacktrace": {"frames": frames},
            }
        )
    if not values:
        return None
    out = {"level": "error", "exception": {"values": values}}
    release = _kept_release(event, secrets)
    if release:
        out["release"] = release
    page = _kept_page(event, secrets)
    if page:
        out["tags"] = {"page": page}
    _copy_send_fields(event, out)
    return out


def _copy_send_fields(event, out) -> None:
    """Copy the fields sentry-sdk 2.72 needs in order to send.

 event_id is required. capture_event indexes it after before_send
 and puts that same id on the envelope. timestamp is the UTC time
 the SDK already wrote on the event. Both have to match a fixed
 shape, so a name, path, or amount cannot ride along. An id that
 sits inside the DSN is left off.
 """
    if not isinstance(event, dict) or not isinstance(out, dict):
        return
    event_id = event.get("event_id")
    if isinstance(event_id, str) and _event_id_ok(event_id):
        out["event_id"] = event_id
    timestamp = event.get("timestamp")
    if isinstance(timestamp, str) and _TIMESTAMP.fullmatch(timestamp):
        out["timestamp"] = timestamp


def _event_id_ok(event_id: str) -> bool:
    if not _EVENT_ID.fullmatch(event_id):
        return False
    for candidate in (os.environ.get(_DSN_ENV, ""), _resolved_dsn):
        if event_id in str(candidate or ""):
            return False
    return True


def _harvest(event, hint) -> list[str]:
    found: list[str] = []
    for candidate in (os.environ.get(_DSN_ENV, ""), _resolved_dsn):
        dsn = str(candidate or "").strip()
        if dsn:
            found.append(dsn)
    for key in ("user", "extra", "request", "breadcrumbs", "contexts", "threads"):
        if key in event:
            _walk(event.get(key), found, force=(key in {"user", "request", "extra"}))
    tags = event.get("tags")
    if isinstance(tags, dict):
        for key, value in tags.items():
            if str(key) in {"page", "sidebar_page"}:
                continue
            _walk(value, found, force=True, key=str(key))
    for frame in _iter_frames(event):
        for field in ("vars", "pre_context", "post_context", "context_line"):
            if field in frame:
                _walk(frame.get(field), found, force=True, key=field)
    _harvest_hint(hint, found)
    return found


def _harvest_hint(hint, found) -> None:
    if not isinstance(hint, dict):
        return
    exc_info = hint.get("exc_info")
    if not exc_info or len(exc_info) < 3:
        return
    tb = exc_info[2]
    seen = 0
    while tb is not None and seen < 50:
        seen += 1
        try:
            locs = getattr(tb, "tb_frame", None)
            locs = getattr(locs, "f_locals", None)
        except Exception:
            locs = None
        if isinstance(locs, dict):
            _walk(locs, found, force=False)
        try:
            tb = tb.tb_next
        except Exception:
            break


def _walk(node, found, force=False, key="") -> None:
    if key == "sidebar_page":
        return
    sensitive = force or bool(_SENSITIVE_KEY.search(key))
    if isinstance(node, dict):
        for child_key, value in node.items():
            child = str(child_key)
            _walk(
                value,
                found,
                force=sensitive or bool(_SENSITIVE_KEY.search(child)),
                key=child,
            )
        return
    if isinstance(node, (list, tuple)):
        for value in node:
            _walk(value, found, force=sensitive, key=key)
        return
    if isinstance(node, str):
        if sensitive:
            _add(found, node)
        for pattern in _TEXT_PATTERNS:
            for match in pattern.findall(node):
                _add(found, match)
        return
    if sensitive and isinstance(node, (int, float)) and not isinstance(node, bool):
        _add(found, str(node))


def _add(found, text) -> None:
    text = str(text or "").strip()
    if 4 <= len(text) <= 300:
        found.append(text)


def _scrub_text(text, secrets) -> str:
    if not text:
        return ""
    cleaned = str(text)
    for secret in sorted(set(secrets), key=len, reverse=True):
        if len(secret) < 4:
            continue
        cleaned = re.sub(re.escape(secret), "[scrubbed]", cleaned, flags=re.IGNORECASE)
    for pattern in _TEXT_PATTERNS:
        cleaned = pattern.sub("[scrubbed]", cleaned)
    cleaned = re.sub(r"(?:\[scrubbed\][\s,;:]*)+", "[scrubbed] ", cleaned)
    return cleaned.strip()


def _exception_values(event) -> list:
    exception = event.get("exception")
    if not isinstance(exception, dict):
        return []
    values = exception.get("values")
    if isinstance(values, list):
        return values
    return []


def _iter_frames(event):
    for item in _exception_values(event):
        if not isinstance(item, dict):
            continue
        stack = item.get("stacktrace")
        if not isinstance(stack, dict):
            continue
        for frame in stack.get("frames") or []:
            if isinstance(frame, dict):
                yield frame


def _keep_frame(frame, secrets) -> dict | None:
    if not isinstance(frame, dict):
        return None
    raw = str(frame.get("filename") or frame.get("abs_path") or "").replace("\\", "/")
    filename = Path(raw).name
    if not _FILE.fullmatch(filename) or _looks_sensitive(filename, secrets):
        filename = ""
    function = str(frame.get("function") or "")
    if not _FUNC.fullmatch(function) or _looks_sensitive(function, secrets):
        function = ""
    if not filename and not function:
        return None
    kept = {}
    if filename:
        kept["filename"] = filename
    if function:
        kept["function"] = function
    lineno = _line_number(frame.get("lineno"))
    if lineno is not None:
        kept["lineno"] = lineno
    return kept


def _line_number(raw) -> int | None:
    if isinstance(raw, bool) or not isinstance(raw, int):
        return None
    if 1 <= raw <= 1_000_000:
        return raw
    return None


def _looks_sensitive(text, secrets) -> bool:
    if any(pattern.search(text) for pattern in _TEXT_PATTERNS):
        return True
    folded = text.casefold()
    for secret in secrets:
        if len(secret) >= 4 and secret.casefold() in folded:
            return True
    return False


def _kept_release(event, secrets) -> str:
    if event.get("release"):
        return _clean_release(event.get("release"), secrets)
    return _clean_release(_release(), secrets)


def _clean_release(raw, secrets) -> str:
    text = _scrub_text(str(raw or ""), secrets).strip()
    if "[scrubbed]" in text:
        return ""
    if _SAFE_RELEASE.fullmatch(text) and _GIT_SHA.fullmatch(text):
        return text
    if _SAFE_RELEASE.fullmatch(text) and not _NAME.search(text):
        return text
    return ""


def _release() -> str:
    raw = os.environ.get(_RELEASE_ENV, "").strip()
    if raw and _SAFE_RELEASE.fullmatch(raw) and not _EMAIL.search(raw) and not _PHONE.search(raw):
        return raw
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--short=12", "HEAD"],
            cwd=str(Path(__file__).resolve().parent),
            stderr=subprocess.DEVNULL,
            timeout=2,
            text=True,
        ).strip()
    except Exception:
        return ""
    if _GIT_SHA.fullmatch(out):
        return out
    return ""


def _kept_page(event, secrets) -> str:
    for candidate in (_sidebar_page(), _tag_page(event)):
        page = str(candidate or "").strip()
        if _page_ok(page, secrets):
            return page
    return ""


def _tag_page(event) -> str:
    tags = event.get("tags")
    if isinstance(tags, dict):
        return str(tags.get("page") or "")
    return ""


def _sidebar_page() -> str:
    try:
        from streamlit.runtime.scriptrunner import get_script_run_ctx

        if get_script_run_ctx(suppress_warning=True) is None:
            return ""
        import streamlit as st

        return str(st.session_state.get("sidebar_page") or "")
    except Exception:
        return ""


def _page_ok(page, secrets) -> bool:
    if not page or not _PAGE.fullmatch(page):
        return False
    if _looks_sensitive(page, secrets):
        return False
    return True
