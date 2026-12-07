"""Catch keys typed in the first instant of a page load, before the app has drawn anything (Nov 20, 2026).

Why this exists. After F5 the browser shows a new, empty page for a second or two while Streamlit starts. Keys
typed then went nowhere, and worse: Streamlit has a built-in shortcut, the letter R with the cursor outside a text
field reruns the whole page. "Paint one bedroom." has an R in it. Typed before form_lock (which arrives with the
first page run) had taken over, that R reran the page: the page went back to its blank Loading screen and the
scope box, which had just been filled with the kept keys, came back empty.

What it does. EarlyKeysMiddleware adds one small inline script to the app's own start page (GET / only), so it
runs before anything else on the page. From the first instant it takes plain keys typed outside a text field
(letters, digits, punctuation, Space, Enter, Backspace), keeps them in order, and stops them from reaching
Streamlit's shortcuts. It also picks up the keys form_lock saved in the last page just before the reload. When
form_lock arrives it takes the kept keys and switches this script off; from then on form_lock alone decides.
On a page with no scope box the keys are simply dropped. If form_lock never arrives (the phone view), the script
switches itself off after a minute. Opening the Estimator (?page=Estimator), it also shows a short "Loading… what
you type is kept" line over the blank page, which form_lock takes away once the scope box is drawn.

It changes nothing else: no other path (the phone screen, static files, the sign-in page, the API) is touched,
and if the start page is not the plain HTML it expects, it is passed through exactly as it came.
No server state, no prices, no saved files.
"""

from __future__ import annotations

import json

CARRY_KEY = "trt-scope-carry"          # sessionStorage: keys typed in the old page after a reload was started
CARRY_MAX_AGE_MS = 30000
HINT_ID = "trt-early-hint"
HINT_TEXT = "Loading… what you type is kept and goes in when the page is ready."
MAX_KEYS = 4000
MAX_PAGE_BYTES = 2_000_000

# Kept tiny and dependency-free: it runs before the app's own code. form_lock reads window.__trtEarly.
SCRIPT = (
    "<script>(function(){try{"
    "if(window.__trtEarly)return;"
    "var E=window.__trtEarly={keys:[],on:true};"
    "try{var raw=sessionStorage.getItem('" + CARRY_KEY + "');sessionStorage.removeItem('" + CARRY_KEY + "');"
    "if(raw){var c=JSON.parse(raw);"
    "if(c&&c.ops&&c.ops.length&&Date.now()-c.at<" + str(CARRY_MAX_AGE_MS) + ")E.keys=c.ops.slice(0," + str(MAX_KEYS) + ");}"
    "}catch(e){}"
    "function field(t){if(!t||!t.matches)return false;"
    "if(t.matches('textarea, select, [contenteditable]'))return true;"
    "return t.matches('input')&&!/^(radio|checkbox|button|submit|reset|range|color|file|image)$/i.test(t.type||'text');}"
    "function take(e){if(!E.on||e.ctrlKey||e.metaKey||e.altKey||field(e.target))return;"
    "var k=e.key,op=(k&&k.length===1)?k:(k==='Enter'?'\\n':(k==='Backspace'?'\\b':''));"
    "if(!op)return;"
    "if(e.type==='keydown'&&E.keys.length<" + str(MAX_KEYS) + ")E.keys.push(op);"
    "e.preventDefault();e.stopImmediatePropagation();}"
    "['keydown','keypress','keyup'].forEach(function(n){document.addEventListener(n,take,true);});"
    # the page is blank white until the app draws it. On the Estimator a short line says the
    # typing is kept; form_lock takes it away once the scope box is drawn (or after a minute, or on another page).
    "try{if(new URLSearchParams(location.search).get('page')==='Estimator'){"
    "var h=document.createElement('div');h.id='" + HINT_ID + "';h.textContent=" + json.dumps(HINT_TEXT) + ";"
    "h.setAttribute('style','position:fixed;top:12px;left:50%;transform:translateX(-50%);z-index:2147483647;"
    "padding:6px 12px;border-radius:6px;background:#F3EFE6;color:#5E574C;"
    "font:15px system-ui,\\'Segoe UI\\',sans-serif;box-shadow:0 1px 3px rgba(0,0,0,.15);');"
    "document.documentElement.appendChild(h);E.hint=h;}}catch(e){}"
    "setTimeout(function(){E.on=false;var h=document.getElementById('" + HINT_ID + "');if(h)h.remove();},60000);"
    "}catch(e){}})();</script>"
)

_DROP_REQUEST = (b"accept-encoding", b"if-none-match", b"if-modified-since", b"range")
_DROP_RESPONSE = (b"content-length", b"etag", b"last-modified", b"accept-ranges", b"cache-control")


def is_start_page(scope: dict) -> bool:
    """The app's own start page: GET / (any query string). Nothing else."""
    return scope.get("type") == "http" and str(scope.get("method") or "").upper() == "GET" \
        and (scope.get("path") or "/") in ("", "/")


def inject(body: bytes) -> bytes | None:
    """The page with the early script as the first thing in <head>, or None if it is not the page we expect."""
    if not body or len(body) > MAX_PAGE_BYTES or b"__trtEarly" in body:
        return None
    low = body.lower()
    at = low.find(b"<head>")
    if at < 0 or b"</head>" not in low or b"<body" not in low:
        return None
    at += len(b"<head>")
    return body[:at] + SCRIPT.encode("utf-8") + body[at:]


class EarlyKeysMiddleware:
    """ASGI middleware. Only GET / is looked at; every other request goes straight through."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if not is_start_page(scope):
            await self.app(scope, receive, send)
            return
        # Ask for the whole page, uncompressed, so it can be read (it is a few kilobytes).
        asked = dict(scope)
        asked["headers"] = [(k, v) for k, v in (scope.get("headers") or []) if k.lower() not in _DROP_REQUEST]
        start: dict | None = None
        chunks: list[bytes] = []
        straight = False

        async def relay(message) -> None:
            nonlocal start, straight
            if straight:
                await send(message)
                return
            kind = message.get("type")
            if kind == "http.response.start":
                headers = {k.lower(): v for k, v in (message.get("headers") or [])}
                plain_html = int(message.get("status") or 0) == 200 \
                    and headers.get(b"content-type", b"").lower().startswith(b"text/html") \
                    and not headers.get(b"content-encoding")
                if not plain_html:
                    straight = True
                    await send(message)
                    return
                start = message
                return
            if kind == "http.response.body" and start is not None:
                chunks.append(bytes(message.get("body") or b""))
                size = sum(len(c) for c in chunks)
                if message.get("more_body") and size <= MAX_PAGE_BYTES:
                    return
                whole = b"".join(chunks)
                changed = None if message.get("more_body") else inject(whole)
                if changed is None:
                    # Not the page we expect (or too big): send what came, untouched.
                    straight = True
                    await send(start)
                    await send({"type": "http.response.body", "body": whole,
                                "more_body": bool(message.get("more_body"))})
                    return
                headers = [(k, v) for k, v in (start.get("headers") or []) if k.lower() not in _DROP_RESPONSE]
                headers.append((b"content-length", str(len(changed)).encode("ascii")))
                headers.append((b"cache-control", b"no-store"))
                straight = True
                await send({**start, "headers": headers})
                await send({"type": "http.response.body", "body": changed, "more_body": False})
                return
            await send(message)

        await self.app(asked, receive, relay)
