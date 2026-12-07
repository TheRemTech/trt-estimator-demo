"""Hide the previous desk page while the next sidebar page renders.

Streamlit leaves the last run on screen and fades it (opacity 0.33, after a
short delay) until the new run replaces those widgets. A sidebar switch
therefore paints the new title while the old page body is still fading
underneath. Expander labels sit outside the stale widget boxes, so hiding
only the stale widgets still leaves those labels up. This module covers the
whole main column for the length of the switch. A short "Loading…" line
shows during the wait.

Same-page actions stay as they are. Suggest miles, Log this job trip, and
the other buttons on a page do not arm the mask.

The desk does not use ``st.navigation``. One script draws every sidebar page,
so a fragment or a session clear does not remove the previous body. The mask
is CSS plus a few lines of script that already sit on the page when the
click happens.
"""

from __future__ import annotations

import html
import json

import streamlit as st

# Every desk sidebar destination. Everyday list, Money, and Office.
DESK_PAGES = (
    "Today",
    "Estimator",
    "Jobs",
    "Customers",
    "Mileage",
    "Invoices",
    "Receipts",
    "Schedule C",
    "Year-end",
    "Follow-ups",
    "Subs",
    "Books",
    "Rate card",
)

# Sidebar buttons that stay on the current page.
_NOT_PAGES = (
    "New estimate",
    "Reload page",
    "Sign out",
)


def should_mask(showing: str, selected: str) -> bool:
    """True when the sidebar picked a different desk page than the one on screen."""
    current = " ".join(str(showing or "").split())
    picked = " ".join(str(selected or "").split())
    if not current or not picked:
        return False
    if picked not in DESK_PAGES:
        return False
    return picked != current


def settle_css() -> str:
    """Hide a stale main-column body only while a sidebar switch is in progress."""
    hidden = """
[data-testid="stElementContainer"]:has(#trt-desk-settle),
[data-testid="stElementContainer"]:has(#trt-desk-want),
[data-testid="stElementContainer"]:has(#trt-desk-page) {
  display: none !important;
  height: 0 !important;
  min-height: 0 !important;
  margin: 0 !important;
  padding: 0 !important;
}
"""
    mask = """
html.trt-page-settling [data-testid="stMainBlockContainer"] > * {
  display: none !important;
}
html.trt-page-settling [data-testid="stMain"] [data-stale="true"] {
  display: none !important;
  visibility: hidden !important;
  opacity: 0 !important;
  animation: none !important;
  transition: none !important;
}
html.trt-page-settling [data-testid="stMainBlockContainer"]::before {
  content: "Loading…";
  display: block !important;
  margin: 0 0 0.75rem 0;
  color: #5E574C;
  font-family: system-ui, "Segoe UI", sans-serif;
  font-size: 1rem;
}
"""
    return hidden + mask


_SCRIPT = r"""
(function () {
  var docs = [document];
  try {
    if (window.parent && window.parent.document && window.parent.document !== document) {
      docs.push(window.parent.document);
    }
  } catch (err) {}
  var doc = document;
  for (var i = 0; i < docs.length; i++) {
    if (docs[i].querySelector && docs[i].querySelector('[data-testid="stApp"]')) {
      doc = docs[i];
      break;
    }
  }
  var win = doc.defaultView || window;
  if (win.__trtDeskSettle) return;
  win.__trtDeskSettle = true;

  var PAGES = __PAGES__;
  var settling = false;
  var sawBusy = false;
  var want = "";
  var timer = 0;

  if (!doc.getElementById("trt-desk-settle-style")) {
    var style = doc.createElement("style");
    style.id = "trt-desk-settle-style";
    style.textContent = __CSS__;
    (doc.head || doc.documentElement).appendChild(style);
  }

  function pageOf(id) {
    var el = doc.getElementById(id);
    return el ? (el.getAttribute("data-page") || "") : "";
  }

  function scriptState() {
    var app = doc.querySelector('[data-testid="stApp"]');
    return app ? (app.getAttribute("data-test-script-state") || "") : "";
  }

  function arm(next) {
    next = (next || "").replace(/\s+/g, " ").trim();
    if (!next || PAGES.indexOf(next) === -1) return;
    if (settling && want === next) return;
    var showing = pageOf("trt-desk-page");
    if (!showing || showing === next) return;
    want = next;
    settling = true;
    sawBusy = false;
    doc.documentElement.classList.add("trt-page-settling");
    if (!timer) timer = win.setInterval(sync, 150);
  }

  function clearMask() {
    settling = false;
    sawBusy = false;
    want = "";
    doc.documentElement.classList.remove("trt-page-settling");
    if (timer) {
      win.clearInterval(timer);
      timer = 0;
    }
  }

  function finishIfReady() {
    if (!settling) return;
    var state = scriptState();
    var busy = state === "running" || state === "rerunRequested" || state === "stopRequested";
    if (busy) {
      sawBusy = true;
      return;
    }
    if (state !== "notRunning" && state !== "compilationError" && state !== "") return;
    var main = doc.querySelector('[data-testid="stMain"]');
    if (main && main.querySelector('[data-stale="true"]')) return;
    var showing = pageOf("trt-desk-page");
    var arrived = !!(want && showing && showing === want);
    if (!sawBusy && !arrived) return;
    clearMask();
  }

  function sync() {
    var next = pageOf("trt-desk-want");
    if (next) arm(next);
    finishIfReady();
  }

  function labelOf(el) {
    if (!el || !el.querySelector) return "";
    var p = el.querySelector("p");
    return ((p ? p.textContent : "") || "").replace(/\s+/g, " ").trim();
  }

  doc.addEventListener("click", function (ev) {
    var target = ev.target;
    if (target && !target.closest) target = target.parentElement;
    if (!target || !target.closest) return;
    if (!target.closest('section[data-testid="stSidebar"]')) return;
    var opt = target.closest('[data-testid="stRadioOption"]');
    var btn = target.closest("button");
    arm(labelOf(opt || btn));
  }, true);

  if (doc.body) {
    var obs = new win.MutationObserver(function () { sync(); });
    obs.observe(doc.body, {
      subtree: true,
      childList: true,
      attributes: true,
      attributeFilter: ["data-page", "data-test-script-state", "data-stale", "data-selected"]
    });
  }
  sync();
})();
"""


def client_script() -> str:
    """Browser script. Arms only for a real desk-page change."""
    return (
        _SCRIPT.replace("__PAGES__", json.dumps(list(DESK_PAGES)))
        .replace("__CSS__", json.dumps(settle_css()))
    )


def install() -> None:
    """Put the mask CSS and the click watcher on the page. Call once per run."""
    st.html(
        '<div id="trt-desk-settle" hidden></div><style>'
        + settle_css()
        + "</style><script>"
        + client_script()
        + "</script>",
        unsafe_allow_javascript=True,
    )


def _marker(element_id: str, page: str) -> None:
    label = html.escape(str(page or ""), quote=True)
    st.html(f'<div id="{element_id}" data-page="{label}" hidden></div>')


def mark_target(page: str) -> None:
    """Page the sidebar is heading to. Drawn with the sidebar, before the slow body."""
    _marker("trt-desk-want", page)


def mark_shown(page: str) -> None:
    """Page about to be drawn in the main column."""
    _marker("trt-desk-page", page)
