""" Create estimate "did nothing" -- no quote number,
no error, no success line, the button still there, nothing in Jobs.

The server never got the click. The browser's link to the app had gone dead without closing (the shared browser still
held an open connection to its relay; the shop computer had no connection to the app at all), so the click went nowhere. Streamlit
only shows a problem when a connection closes, so a half-open link looks like a working page: the click is sent, no
run starts, and nothing on the page changes. The same board saves normally once the click arrives (AppTest and a real
browser against a local copy).

This script makes that loud. A click on a save button (Create estimate, Save as new revision, Update this estimate,
Save as change order) arms a short watch. On a working link the page starts a run within a moment. If the page is
still idle and has not started a run after WAIT_MS, a red note goes right under the button and stays: the click may not
have reached the app, do not click again, reload, check Jobs, then save. Display only: no server state, no prices, no
saved files, and the click itself is never blocked or repeated.
"""

from __future__ import annotations

import json

import streamlit as st

WAIT_MS = 10000
NOTE_ID = "trt-save-watch-note"
SAVE_LABELS = (
    "Create estimate",
    "Save as new revision",
    "Update this estimate",
    "Save as change order",
)
MESSAGE = (
    "No answer from the Estimator for that click. The connection to the app may be down, so the save may not have "
    "happened. Don't click again. Reload the page (F5), check Jobs for this estimate, and save it again only if it is "
    "not there."
)

_SCRIPT = r"""
(function () {
  var doc = document;
  try {
    if (window.parent && window.parent.document && window.parent.document.querySelector('[data-testid="stApp"]')) {
      doc = window.parent.document;
    }
  } catch (err) {}
  var win = doc.defaultView || window;
  if (win.__trtSaveWatch) return;
  win.__trtSaveWatch = true;
  var LABELS = __LABELS__;
  var MESSAGE = __MESSAGE__;
  var NOTE = __NOTE__;
  var WAIT = __WAIT__;
  var watch = null;
  function state() {
    var app = doc.querySelector('[data-testid="stApp"]');
    return app ? String(app.getAttribute("data-test-script-state") || "") : "";
  }
  function labelOf(btn) {
    return String((btn && btn.textContent) || "").replace(/\s+/g, " ").trim();
  }
  function isSave(btn) {
    var text = labelOf(btn);
    for (var i = 0; i < LABELS.length; i++) {
      if (text.indexOf(LABELS[i]) === 0) return true;
    }
    return false;
  }
  function show(btn) {
    var old = doc.getElementById(NOTE);
    if (old) old.remove();
    var note = doc.createElement("div");
    note.id = NOTE;
    note.setAttribute("role", "alert");
    note.setAttribute("data-testid", "stAlertContainer");
    note.textContent = MESSAGE;
    note.style.cssText = "background:rgba(255,43,43,0.09);color:rgb(125,53,59);border-radius:0.5rem;" +
      "padding:1rem;margin:0.5rem 0;font-size:1rem;line-height:1.6;font-weight:600;";
    var host = btn && btn.closest ? (btn.closest('[data-testid="stElementContainer"]') || btn.parentElement) : null;
    if (host && host.parentElement) host.parentElement.insertBefore(note, host.nextSibling);
    else (doc.querySelector('[data-testid="stMain"]') || doc.body).prepend(note);
  }
  doc.addEventListener("click", function (event) {
    var target = event.target;
    var btn = target && target.closest ? target.closest("button") : null;
    if (!btn || !isSave(btn)) return;
    if (state() !== "notRunning") return;           /* a run already going takes the click in its own time */
    var old = doc.getElementById(NOTE);
    if (old) old.remove();
    if (watch) { win.clearInterval(watch.timer); if (watch.obs) watch.obs.disconnect(); }
    watch = { at: Date.now(), btn: btn, started: false, timer: 0 };
    var w = watch;
    /* A run that starts and ends between two polls is still seen: any change to the run state counts. */
    var app = doc.querySelector('[data-testid="stApp"]');
    if (app && win.MutationObserver) {
      w.obs = new win.MutationObserver(function () {
        if (state() !== "notRunning") w.started = true;
      });
      w.obs.observe(app, { attributes: true, attributeFilter: ["data-test-script-state"] });
    }
    w.timer = win.setInterval(function () {
      var s = state();
      if (s === "running" || s === "rerunRequested" || s === "stopRequested") w.started = true;
      if (w.started) { win.clearInterval(w.timer); if (w.obs) w.obs.disconnect(); return; }
      if (Date.now() - w.at >= WAIT) {
        win.clearInterval(w.timer);
        if (w.obs) w.obs.disconnect();
        show(w.btn);
      }
    }, 250);
  }, true);
})();
"""


def client_script() -> str:
    return (_SCRIPT.replace("__LABELS__", json.dumps(list(SAVE_LABELS)))
            .replace("__MESSAGE__", json.dumps(MESSAGE))
            .replace("__NOTE__", json.dumps(NOTE_ID))
            .replace("__WAIT__", str(int(WAIT_MS))))


def install() -> None:
    """Put the watch on the desk page. Call once per run; the script installs itself once per browser tab."""
    st.html('<div id="trt-save-watch" hidden></div><script>' + client_script() + "</script>",
            unsafe_allow_javascript=True)
