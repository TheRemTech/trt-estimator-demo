"""Bearer check for every API route. Lab only.

When TRT_APP_LOGIN is on, the same app session is required too.
The bearer token stays required either way. The card webhook is not
this API.
"""

from __future__ import annotations

import hmac
import os

from fastapi import HTTPException, Request


def require_token(request: Request) -> None:
    """503 when TRT_API_TOKEN is unset. 401 when the bearer does not match."""
    expected = os.environ.get("TRT_API_TOKEN")
    if expected is None or not expected.strip():
        raise HTTPException(status_code=503, detail="TRT_API_TOKEN is not set")
    header = request.headers.get("authorization") or ""
    prefix = "Bearer "
    if not header.startswith(prefix):
        raise HTTPException(status_code=401, detail="Unauthorized")
    got = header[len(prefix):]
    if not hmac.compare_digest(got, expected):
        raise HTTPException(status_code=401, detail="Unauthorized")


def require_app_session(request: Request) -> None:
    """No-op when sign-in is off. Otherwise a valid desk session is required.

 A missing password fails closed with 503. A missing session is 401.
 This does not replace the bearer token.
 """
    import app_login

    if not app_login.login_enabled():
        return
    if not app_login.password_configured():
        raise HTTPException(status_code=503, detail=app_login.problem_message())
    token = app_login.token_from_cookie_header(request.headers.get("cookie") or "")
    if not app_login.session_valid(token):
        raise HTTPException(status_code=401, detail="Sign in required.")
