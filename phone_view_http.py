"""Phone job routes for the Home Screen field app.

That screen is /app/static/phone-view/ on the Streamlit app.
The address to save is /app/static/phone-view/index.html.
/static/phone-view/ (no /app) redirects to that screen.
A bare /static/ path otherwise opens the desk shell.
The desk does not link to it. Open it from the phone home screen.
The job list and the punch save are on that same origin. They stay 404
until TRT_PHONE_JOB_VIEW=1. With the switch on, the screen opens.
There is no PIN on this screen. TRT_APP_LOGIN, when on, asks for the
app password before this screen opens.

Mileage on that screen is one From and one To. GET /phone-view/mileage
loads the form. GET with suggest=1 resolves From and To first, then
returns saved one-way miles when a prior trip or a remembered route
used that same From and To. A trip that only ended at To does not
count. When nothing matches, that same GET asks the map
(suggest_one_way_miles) with enabled=True, which is not the
TRT_MILEAGE_LOOKUP switch. A map failure returns that error text.
POST /phone-view/mileage saves one leg through mileage_log. Miles are
typed, or a one-way figure doubled when Round trip is on. This route
does not read a GPS position.
The save does not ask a map. The same switch gates it. The desk Today's
trips list is not this route.

Each phone save attempt appends one line to phone-mileage-saves.log in
the same folder as the mileage store. The line is the time, ok/400/401,
a short reason, and from/to/miles. It does not store a session token or
change mileage.json.
"""

from __future__ import annotations

import asyncio
import threading
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route

import app_login
import app_users
import directions_link
import mileage_log as ml
import phone_job_view

_FILES = {
    "index.html": "text/html",
    "app.js": "text/javascript",
    "queue.js": "text/javascript",
    "styles.css": "text/css",
    "sw.js": "text/javascript",
    "manifest.webmanifest": "application/manifest+json",
}
_DIR = Path(__file__).resolve().parent / "static" / "phone-view"
PHONE_MILEAGE_ATTEMPT_LOG = "phone-mileage-saves.log"
_ATTEMPT_LOG_MAX_BYTES = 64 * 1024
_ATTEMPT_LOG_BACKUPS = 3
_ATTEMPT_LOCK = threading.Lock()
_EASTERN = ZoneInfo("America/New_York")


def _off() -> JSONResponse:
    return JSONResponse({"detail": "Phone job view is off."}, status_code=404)


def _no_store(response: Response) -> Response:
    """Job list and punch saves are not stored by the browser or the phone."""
    response.headers["Cache-Control"] = "no-store"
    return response


def _closed() -> Response | None:
    """404 when the switch is off."""
    if not phone_job_view.view_enabled():
        return _off()
    return None


def _denied(request: Request, *, api: bool) -> Response | None:
    denied = app_login.deny_request(
        request.url.path,
        request.cookies.get(app_login.COOKIE, ""),
        api=api,
        query=request.url.query,
    )
    if denied is None:
        return None
    return denied


def _index_html() -> Response:
    raw = (_DIR / "index.html").read_text(encoding="utf-8")
    if app_login.login_enabled():
        raw = raw.replace(
            '<p class="badge" id="badge">Online</p>',
            '<p class="badge" id="badge">Online</p>\n'
            '      <p class="muted"><a href="/app-logout">Sign out</a></p>',
            1,
        )
        return Response(
            raw,
            media_type="text/html",
            headers={"Cache-Control": "no-store"},
        )
    return _file_response("index.html")


async def version(request: Request) -> Response:
    """The footer line. Same sign-in as the job list. No secrets."""
    closed = _closed()
    if closed is not None:
        return _no_store(closed)
    denied = _denied(request, api=True)
    if denied is not None:
        return _no_store(denied)
    import app_version

    return _no_store(JSONResponse(app_version.version_payload()))


async def board(request: Request) -> Response:
    closed = _closed()
    if closed is not None:
        return _no_store(closed)
    denied = _denied(request, api=True)
    if denied is not None:
        return _no_store(denied)
    payload = await asyncio.to_thread(phone_job_view.board)
    who = app_users.request_user(request) if app_users.named_mode() else None
    if who is not None and app_users.test_only(who) and isinstance(payload, dict):
        #a TEST-only sign-in (testdocs) sees TEST jobs only. A copy: the board cache is shared.
        payload = dict(payload)
        payload["jobs"] = [job for job in payload.get("jobs") or [] if isinstance(job, dict) and job.get("is_test")]
    return _no_store(JSONResponse(payload))


async def sync(request: Request) -> Response:
    closed = _closed()
    if closed is not None:
        return _no_store(closed)
    denied = _denied(request, api=True)
    if denied is not None:
        return _no_store(denied)
    try:
        payload = await request.json()
    except Exception:
        return _no_store(JSONResponse({"detail": "That sync could not be read."}, status_code=400))
    items = []
    if isinstance(payload, dict) and isinstance(payload.get("items"), list):
        items = payload["items"]
    who = app_users.request_user(request) if app_users.named_mode() else None
    refused: list[dict] = []
    if who is not None and app_users.test_only(who):
        #a TEST-only sign-in files items for TEST jobs only (judged by the job key: fail closed).
        keep = []
        for raw in items:
            key = raw.get("job_key") if isinstance(raw, dict) else ""
            if app_users.may_touch_job(key, user=who):
                keep.append(raw)
            else:
                refused.append({"ok": False, "client_id": str((raw or {}).get("client_id") or "")
                                if isinstance(raw, dict) else "", "kind": str((raw or {}).get("kind") or "")
                                if isinstance(raw, dict) else "", "error": app_users.DENIED, "retry": False})
        items = keep
    result = phone_job_view.apply_batch(items) if items or not refused else {"ok": True, "results": [], "filed": 0}
    if refused:
        result = dict(result)
        result["results"] = list(result.get("results") or []) + refused
    return _no_store(JSONResponse(result))


def _file_response(name: str) -> Response:
    media = _FILES.get(name)
    if media is None or "/" in name or "\\" in name or name.startswith("."):
        return JSONResponse({"detail": "That file is not on the phone screen."}, status_code=404)
    path = _DIR / name
    if not path.is_file():
        return JSONResponse({"detail": "That file is not on the phone screen."}, status_code=404)
    # (round 16c): the phone asks each time (an unchanged file is a short 304). Without this a phone kept the
    # previous app.js from its own cache after a put, because the file's address (app.js?v=N) had not changed.
    return FileResponse(path, media_type=media, headers={"Cache-Control": "no-cache"})


async def page(request: Request) -> Response:
    closed = _closed()
    if closed is not None:
        return closed
    denied = _denied(request, api=False)
    if denied is not None:
        return denied
    name = str(request.path_params.get("name") or "")
    if name == "index.html":
        return _index_html()
    return _file_response(name)


_LEG_FIELDS = (
    "from_place_id",
    "from_text",
    "to_place_id",
    "to_text",
    "miles",
    "purpose",
    "purpose_other",
    "vehicle",
    "date",
)


def _clip_log(value: object, limit: int = 160) -> str:
    """One log field. No line breaks and no field separator."""
    text = " ".join(str(value or "").split())
    text = text.replace("|", "/")
    if len(text) > limit:
        return text[:limit]
    return text


def _attempt_places(body: dict | None) -> tuple[str, str, str]:
    """From, to, and miles for the attempt line. Nothing else from the body."""
    if not isinstance(body, dict):
        return "", "", ""
    origin = _clip_log(body.get("from_text") or body.get("from_place_id") or "")
    dest = _clip_log(body.get("to_text") or body.get("to_place_id") or "")
    miles = _clip_log(body.get("miles") or "", 32)
    return origin, dest, miles


def _attempt_log_path() -> Path:
    return Path(ml.MILEAGE_PATH).parent / PHONE_MILEAGE_ATTEMPT_LOG


def _rotate_attempt_log(path: Path) -> None:
    """Keep a few small backups beside the live attempt log."""
    try:
        size = path.stat().st_size
    except OSError:
        return
    if size < _ATTEMPT_LOG_MAX_BYTES:
        return
    oldest = Path(str(path) + f".{_ATTEMPT_LOG_BACKUPS}")
    if oldest.exists():
        oldest.unlink()
    index = _ATTEMPT_LOG_BACKUPS - 1
    while index >= 1:
        src = Path(str(path) + f".{index}")
        dest = Path(str(path) + f".{index + 1}")
        if src.exists():
            src.replace(dest)
        index -= 1
    path.replace(Path(str(path) + ".1"))


def log_phone_mileage_attempt(
    *,
    outcome: str,
    reason: str,
    origin: str,
    dest: str,
    miles: str,
) -> None:
    """Append one phone mileage save attempt. Failures here do not block the save.

 The line is time, outcome, reason, from, to, miles. Session cookies and
 tokens are not accepted as arguments and are not written.
 """
    stamp = datetime.now(_EASTERN).isoformat(timespec="seconds")
    line = " | ".join(
        (
            stamp,
            _clip_log(outcome, 16),
            _clip_log(reason, 200),
            _clip_log(origin, 160),
            _clip_log(dest, 160),
            _clip_log(miles, 32),
        )
    )
    try:
        path = _attempt_log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with _ATTEMPT_LOCK:
            _rotate_attempt_log(path)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
    except OSError:
        return


async def _json_object(request: Request) -> dict | None:
    try:
        body = await request.json()
    except Exception:
        return None
    if not isinstance(body, dict):
        return None
    return body


def _unreadable_save() -> Response:
    log_phone_mileage_attempt(
        outcome="400",
        reason="That mileage save could not be read.",
        origin="",
        dest="",
        miles="",
    )
    return _no_store(
        JSONResponse({"ok": False, "error": "That mileage save could not be read."}, status_code=400)
    )


async def _save_mileage(request: Request) -> Response:
    """Save one phone leg and append one attempt line. A map position is ignored."""
    denied = _denied(request, api=True)
    body = await _json_object(request)
    origin, dest, miles = _attempt_places(body)
    if denied is not None:
        code = int(getattr(denied, "status_code", 401) or 401)
        if code == 401:
            reason = "Sign in required."
        else:
            reason = "Sign-in is not available."
        log_phone_mileage_attempt(
            outcome=str(code),
            reason=reason,
            origin=origin,
            dest=dest,
            miles=miles,
        )
        return _no_store(denied)
    if body is None:
        return _unreadable_save()
    fields = {key: body.get(key, "") for key in _LEG_FIELDS}
    try:
        saved = ml.save_leg(
            from_place_id=str(fields["from_place_id"] or ""),
            from_text=str(fields["from_text"] or ""),
            to_place_id=str(fields["to_place_id"] or ""),
            to_text=str(fields["to_text"] or ""),
            miles=fields["miles"],
            purpose=str(fields["purpose"] or ""),
            purpose_other=str(fields["purpose_other"] or ""),
            vehicle=str(fields["vehicle"] or ""),
            date_value=str(fields["date"] or ""),
            round_trip=body.get("round_trip") is True,
            one_way_miles=str(body.get("one_way_miles") or ""),
        )
    except ml.MileageLogError as exc:
        log_phone_mileage_attempt(
            outcome="400",
            reason=str(exc),
            origin=origin,
            dest=dest,
            miles=miles,
        )
        return _no_store(JSONResponse({"ok": False, "error": str(exc)}, status_code=400))
    log_phone_mileage_attempt(
        outcome="ok",
        reason="saved",
        origin=str(saved.get("start_location") or origin),
        dest=str(saved.get("end_location") or dest),
        miles=str(saved.get("miles") or miles),
    )
    return _no_store(
        JSONResponse(
            {
                "ok": True,
                "id": saved.get("id") or "",
                "date": saved.get("date") or "",
                "from": saved.get("start_location") or "",
                "to": saved.get("end_location") or "",
                "miles": saved.get("miles") or "",
                "purpose": saved.get("purpose") or "",
                "vehicle": saved.get("vehicle") or "",
                "stops": list(saved.get("stops") or []),
                "round_trip": bool(saved.get("round_trip")),
                "maps_route": directions_link.route_url(
                    saved.get("start_location") or "",
                    saved.get("end_location") or "",
                ),
            }
        )
    )


async def mileage(request: Request) -> Response:
    """One phone leg. Known fields only. A map position in the body is ignored."""
    closed = _closed()
    if closed is not None:
        return _no_store(closed)
    if request.method == "POST":
        return await _save_mileage(request)
    denied = _denied(request, api=True)
    if denied is not None:
        return _no_store(denied)
    if request.method == "GET" and str(request.query_params.get("suggest") or "") == "1":
        start = ml.leg_endpoint(
            place_id=str(request.query_params.get("from_place_id") or ""),
            typed=str(request.query_params.get("from_text") or ""),
        )
        end = ml.leg_endpoint(
            place_id=str(request.query_params.get("to_place_id") or ""),
            typed=str(request.query_params.get("to_text") or ""),
        )
        one = await asyncio.to_thread(ml.known_leg_miles, start, end)
        if one:
            return _no_store(JSONResponse({"ok": True, "one_way": one}))
        # Round 16 (e): the map gets a saved place's street, never its name. A picked place with no street
        # is a From / To miss without a map call.
        start_street = ml.leg_lookup_address(
            place_id=str(request.query_params.get("from_place_id") or ""),
            typed=str(request.query_params.get("from_text") or ""),
        )
        end_street = ml.leg_lookup_address(
            place_id=str(request.query_params.get("to_place_id") or ""),
            typed=str(request.query_params.get("to_text") or ""),
        )
        if start and not start_street:
            result = {"miles": "", "error": ml.LOOKUP_MISS_FROM}
        elif end and not end_street:
            result = {"miles": "", "error": ml.LOOKUP_MISS_TO}
        else:
            result = await asyncio.to_thread(ml.suggest_one_way_miles, start_street, end_street, enabled=True)
        mapped = str(result.get("miles") or "")
        if not mapped:
            return _no_store(
                JSONResponse(
                    {"ok": False, "error": str(result.get("error") or "Add From and To addresses.")},
                    status_code=400,
                )
            )
        return _no_store(JSONResponse({"ok": True, "one_way": mapped}))
    if request.method == "GET":
        try:
            payload = await asyncio.to_thread(ml.leg_form)
        except ml.MileageLogError as exc:
            return _no_store(JSONResponse({"ok": False, "error": str(exc)}, status_code=400))
        return _no_store(JSONResponse(payload))
    return _no_store(JSONResponse({"detail": "That mileage save could not be read."}, status_code=405))


async def bare(request: Request) -> Response:
    """The folder address opens the same screen as index.html."""
    closed = _closed()
    if closed is not None:
        return closed
    denied = _denied(request, api=False)
    if denied is not None:
        return denied
    return RedirectResponse(phone_job_view.PAGE_PATH, status_code=302)


# Streamlit reserves /static/ for its own files. A route there is refused,
# and a miss is the desk shell. The middleware below catches the bookmark.
_SHORT_DIR = "/static/phone-view"
_SHORT_PAGES = frozenset({_SHORT_DIR, _SHORT_DIR + "/index", _SHORT_DIR + "/index.html"})


def short_phone_bookmark(path: str) -> bool:
    """True for the folder, the slash, and index. Not for other /static files."""
    text = str(path or "").split("?", 1)[0]
    if len(text) > 1 and text.endswith("/"):
        text = text.rstrip("/")
    return text in _SHORT_PAGES


class ShortPhoneUrlMiddleware:
    """Open /static/phone-view on the home-screen app.

 Streamlit will not take a route under /static/. Without this, that
 bookmark is the desk shell. The phone switch still has to be on.
 """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") != "http" or not short_phone_bookmark(str(scope.get("path") or "")):
            await self.app(scope, receive, send)
            return
        closed = _closed()
        if closed is not None:
            await closed(scope, receive, send)
            return
        target = phone_job_view.PAGE_PATH
        query = scope.get("query_string") or b""
        if query:
            target = target + "?" + query.decode("latin-1")
        await RedirectResponse(target, status_code=302)(scope, receive, send)


def routes() -> list[Route]:
    return [
        Route(phone_job_view.BOARD_PATH, board, methods=["GET"]),
        Route(phone_job_view.SYNC_PATH, sync, methods=["POST"]),
        Route("/phone-view/mileage", mileage, methods=["GET", "POST"]),
        Route("/phone-view/version", version, methods=["GET"]),
        Route(phone_job_view.PAGE_DIR, bare, methods=["GET"]),
        Route(phone_job_view.PAGE_DIR + "/", bare, methods=["GET"]),
        Route(phone_job_view.PAGE_DIR + "/{name}", page, methods=["GET"]),
    ]
