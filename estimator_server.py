"""Desk app, with the phone job screen on the same origin.

This file starts the app. The pages are still estimator_app.py.
The field screen is the Home Screen app at /app/static/phone-view/.
/static/phone-view/ redirects to /app/static/phone-view/index.html.
The desk does not link to it. The job list and the punch save are
/phone-view/board and /phone-view/sync on this server. A mileage leg
is GET and POST /phone-view/mileage. Suggest is POST /phone-view/mileage/suggest
when TRT_MILEAGE_LOOKUP is on. Miles stay typed on save. They do not use
the API, and they do not ask for a token.

TRT_APP_LOGIN gates this program. /paid and /cancelled stay open and
show only a short message. The card webhook stays open. The API checks the same sign-in in api/auth.py. A separate takeoff
process is not this file.
"""

from __future__ import annotations

import streamlit as st
from starlette.middleware import Middleware

import app_login
import early_keys
import glitchtip_report
import phone_view_http

glitchtip_report.init_if_configured()

ROUTES = phone_view_http.routes() + app_login.routes()
app = st.App(
    "estimator_app.py",
    routes=ROUTES,
    middleware=[
        Middleware(phone_view_http.ShortPhoneUrlMiddleware),
        Middleware(app_login.LoginMiddleware),
        #keys typed in the first instant of a page load are kept for the scope box (GET / only).
        Middleware(early_keys.EarlyKeysMiddleware),
    ],
)
