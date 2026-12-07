"""Lock the desk Build form while a page run is in progress (2026-11-19).

After New estimate the previous run's form stays on screen, faded, until the new run replaces it. Text typed into
that old scope box was thrown away when the fresh box arrived, and an early Build click ran on the half-loaded
page (a false "Nothing to bill", once a line from a half-typed scope). Streamlit already marks this state: the app
root carries ``data-test-script-state`` ("running" while a run is in progress) and each element left over from the
last run carries ``data-stale="true"``.

While either is true for the form, the scope box and its Build button take no clicks, and a short line says so.
 (Nov 20, 2026): keys and pastes are not dropped; they are kept in order and go into the scope box (the fresh
one, if the page replaced it) as soon as the page is ready. Build cannot run until the page is ready. No server state,
no prices, no saved files. The phone screen (static/phone-view) is not touched.

 (Dec 1, 2026): the lock held the page too hard. (a) A Build press (a click, a click over the locked button, or
Ctrl+Enter) that comes while the page is not ready is no longer thrown away: it is queued and sent once, by itself,
when the page is ready, after the kept keys are in the box and committed. (c) A click is never cancelled on
its way down, so the cursor always leaves the field Ed was in (a swallowed click in the Build form left it in Job
name, and the scope was typed there). (d) Keys go to the scope box only when no field was clicked: after a click into
Customer, Job name or another text field, keys that fall off it (the page redrew it) go back to that field, and the
cursor is not pulled into the scope box.

 Text typed in Customer or Job name while a page run is going is kept. If
the run leaves that field empty (its redraw), the typed text is put back once the page is ready and committed with
an Enter, as Ed would. Only text typed during a run is put back; his own clearing, typing on a ready page, New
estimate and a page change are left alone. Nothing is cancelled and the page is not run again for it.
"""

from __future__ import annotations

import json

import streamlit as st

# Script states in which the page is not ready for input.
BUSY_STATES = ("running", "rerunRequested", "stopRequested")
WAIT_TEXT = "Loading… what you type is kept and goes in when the page is ready."
# (a): shown in place of WAIT_TEXT while a Build press waits for the page.
QUEUED_TEXT = "Loading… Build runs by itself, once, when the page is ready."
QUEUED_ATTR = "data-trt-build-queued"
# hide stale estimate content below Saved estimates while an Open run lands.
OPENING_ATTR = "data-trt-opening-estimate"
OPENING_TEXT = "Opening estimate…"
# Only the desk Build form: the form that holds the scope box. Other forms on the desk are left as they are.
SCOPE_LABEL = "Scope of work"
_FORM = f'[data-testid="stForm"]:has(textarea[aria-label="{SCOPE_LABEL}"])'


def lock_css() -> str:
    busy = ", ".join(
        f'[data-testid="stApp"][data-test-script-state="{state}"] {_FORM}' for state in BUSY_STATES
    )
    busy_fields = ", ".join(
        f'[data-testid="stApp"][data-test-script-state="{state}"] {_FORM} {field}'
        for state in BUSY_STATES for field in ("input", "button")
    )
    busy_box = ", ".join(
        f'[data-testid="stApp"][data-test-script-state="{state}"] {_FORM} textarea' for state in BUSY_STATES
    )
    # The scope box itself can still be clicked into while the page loads (pre-live smoke, Nov 20, 2026): the cursor
    # goes there, and what is typed is held by the script and put in when the page is ready. Before, the click did
    # nothing, the cursor stayed on the button just pressed, and typing was lost there.
    return f"""
{busy_fields},
{_FORM} [data-stale="true"] input,
{_FORM} [data-stale="true"] button {{
  pointer-events: none !important;
  cursor: progress !important;
}}
{busy_box},
{_FORM} [data-stale="true"] textarea {{
  cursor: progress !important;
}}
{busy} {{
  position: relative;
}}
{_FORM}::before {{
  content: "\\00a0"; /* the Loading line's space is kept when no run is going, so a run moves nothing (Dec 1) */
  display: block;
  margin: 0 0 0.5rem 0;
  color: #5E574C;
  font-family: system-ui, "Segoe UI", sans-serif;
  font-size: 0.9rem;
  line-height: 1.4;
}}
{", ".join(b + "::before" for b in busy.split(", "))} {{
  content: {json.dumps(WAIT_TEXT, ensure_ascii=False)}; /* : keep the ellipsis as a character; CSS has no JSON-style escapes */
}}
{", ".join(f"html[{QUEUED_ATTR}] " + b + "::before" for b in busy.split(", "))} {{
  content: {json.dumps(QUEUED_TEXT, ensure_ascii=False)};
}}
/* narrow the Add a custom line dialog overlay away from the expanded desk sidebar and
   the Saved estimates picker in stMain so both remain uncovered and usable while dismissible=False
   stays on for outside clicks. */
[data-testid="stDialog"]:has([class*="st-key-cl_done"]),
[data-testid="stDialog"][data-trt-cl-dialog="1"] {{
  left: var(--trt-sidebar-inset, 0px) !important;
  top: var(--trt-saved-inset, 0px) !important;
}}
/* hide the previous estimate below Saved estimates from the Open click until the
   new estimate's run finishes, without blanking fields or covering Saved estimates . */
html[{OPENING_ATTR}="1"] [data-testid="stMain"] [data-testid="stVerticalBlock"] > :has([data-testid="stExpander"] [class*="st-key-open_saved_estimate"]) ~ * {{
  display: none !important;
}}
html[{OPENING_ATTR}="1"] [data-testid="stMain"] [data-testid="stVerticalBlock"] > :has([data-testid="stExpander"] [class*="st-key-open_saved_estimate"])::after {{
  content: {json.dumps(OPENING_TEXT, ensure_ascii=False)};
  display: block;
  margin-top: 0.75rem;
  padding: 0.75rem 1rem;
  border-radius: 0.5rem;
  background: rgba(94, 87, 76, 0.08);
  color: #5E574C;
  font-family: system-ui, "Segoe UI", sans-serif;
  font-size: 0.95rem;
}}
"""


_SCRIPT = r"""
(function () {
  var doc = document;
  try {
    if (window.parent && window.parent.document && window.parent.document.querySelector('[data-testid="stApp"]')) {
      doc = window.parent.document;
    }
  } catch (err) {}
  var win = doc.defaultView || window;
  if (win.__trtFormLock) return;
  win.__trtFormLock = true;
  var BUSY = __BUSY__;
  var LABEL = __LABEL__;
  var BOX = 'textarea[aria-label=' + JSON.stringify(LABEL) + ']';

  if (!doc.getElementById("trt-form-lock-style")) {
    var style = doc.createElement("style");
    style.id = "trt-form-lock-style";
    style.textContent = __CSS__;
    (doc.head || doc.documentElement).appendChild(style);
  }

  var SETTLE_MS = 500; /* a page change runs the page two or three times, with short gaps between */
  var RESET_NO_RUN_MS = 3000; /* New estimate was pressed and no run started at all */
  var GUARD_MS = 20000; /* how long the box is watched for a late redraw wiping what is in it */
  var CARRY_KEY = __CARRY_KEY__; /* sessionStorage: keys typed in this page after a reload was started */
  var HINT_ID = __HINT_ID__; /* the start page's Loading line (early_keys) */
  var CARRY_MS = 15000;
  var lastBusy = Date.now(); /* the script arrives with a page that is still loading */
  function busy() {
    var app = doc.querySelector('[data-testid="stApp"]');
    var state = app ? app.getAttribute("data-test-script-state") : "";
    var yes = BUSY.indexOf(state) !== -1;
    if (yes) lastBusy = Date.now();
    return yes;
  }
  /* "ready" is not the instant the page says it stopped running. Between the runs of one page change it
     says so for a few milliseconds, and a key typed then went into a box the next run replaced (the lost first
     letter). The page is settled once it has been quiet for SETTLE_MS. */
  function settled() {
    return !busy() && Date.now() - lastBusy >= SETTLE_MS;
  }
  function locked(target) {
    if (!target || !target.closest) return false;
    var form = target.closest('[data-testid="stForm"]');
    if (!form || !form.querySelector(BOX)) return false;
    if (target.closest('[data-stale="true"]')) return true;
    return busy();
  }
  function isBox(target) {
    return !!(target && target.matches && target.matches(BOX));
  }
  /* A field Ed types text into. A sidebar radio, a tick box or a button is not one: after a page change the cursor
     is still on the sidebar item that was pressed, and keys typed there are meant for the scope box . */
  var NOT_TEXT = /^(radio|checkbox|button|submit|reset|range|color|file|image)$/i;
  function isField(target) {
    if (!target || !target.matches || isBox(target)) return false;
    if (target.matches("textarea, select, [contenteditable]")) return true;
    return target.matches("input") && !NOT_TEXT.test(String(target.type || "text"));
  }
  function toEstimator(target) { /* the sidebar's Estimator item */
    var label = target && target.closest ? target.closest('[data-testid="stSidebar"] label') : null;
    return !!label && String(label.textContent || "").replace(/\s+/g, " ").trim() === "Estimator";
  }
  /* (Ed, card t1606s8321): "Start the cursor in Customer after New estimate". From the press until Ed clicks
     anywhere, the cursor's home is Customer, never the scope box. */
  var newFocus = false;
  var CUSTOMER = 'input[aria-label="Customer"]';
  function customerBox() {
    var all = doc.querySelectorAll(CUSTOMER);
    var any = null;
    for (var i = 0; i < all.length; i++) {
      if (!(all[i].closest && all[i].closest('[data-stale="true"]'))) return all[i];
      any = any || all[i];
    }
    return any;
  }
  function emptyCustomer() {
    /* New estimate empties Customer on the server; doing it here at the press means keys typed before that
       run lands start from an empty box instead of being glued onto the old name. */
    var cust = customerBox();
    if (!cust || !String(cust.value || "")) return;
    try {
      var setter = Object.getOwnPropertyDescriptor(win.HTMLInputElement.prototype, "value").set;
      setter.call(cust, "");
      ours = true;
      try { cust.dispatchEvent(new win.Event("input", { bubbles: true })); } finally { ours = false; }
    } catch (err) {}
  }
  function focusCustomer() {
    var cust = customerBox();
    if (!cust) return false;
    try { cust.focus({ preventScroll: true }); } catch (err) { try { cust.focus(); } catch (err2) {} }
    return true;
  }
  var DIALOG = '[role="dialog"], [data-testid="stDialog"]';
  var CL_OPEN_SEL = '[class*="st-key-cl_open"]';
  var CL_CANCEL_SEL = '[class*="st-key-cl_cancel"]';
  var CL_DONE_SEL = '[class*="st-key-cl_done"]';
  var clOpeningAt = 0;
  function dialogOpen() {
    return !!doc.querySelector(DIALOG);
  }
  function inDialog(target) {
    return !!(target && target.closest && target.closest(DIALOG));
  }
  /* locate the open Add a custom line dialog and its Cancel button. */
  function customLineDialog() {
    var dlg = doc.querySelector('[data-testid="stDialog"]') || doc.querySelector('[role="dialog"]');
    if (!dlg) return null;
    if (doc.querySelector(CL_CANCEL_SEL) || doc.querySelector(CL_DONE_SEL)) return dlg;
    if (dlg.querySelector && (dlg.querySelector(CL_CANCEL_SEL) || dlg.querySelector(CL_DONE_SEL))) return dlg;
    return null;
  }
  function customLineCancelButton() {
    var dlg = customLineDialog();
    if (!dlg) return null;
    var wrap = doc.querySelector(CL_CANCEL_SEL) || (dlg.querySelector && dlg.querySelector(CL_CANCEL_SEL));
    var btn = wrap && wrap.querySelector ? wrap.querySelector("button") : null;
    if (btn && !(btn.closest && btn.closest('[data-stale="true"]'))) return btn;
    if (dlg.querySelectorAll) {
      var btns = dlg.querySelectorAll("button");
      for (var i = 0; i < btns.length; i++) {
        if (String(btns[i].textContent || "").trim() === "Cancel"
            && !(btns[i].closest && btns[i].closest('[data-stale="true"]'))) {
          return btns[i];
        }
      }
    }
    return null;
  }
  function sidebarInsetPx() {
    try {
      var sb = doc.querySelector('section[data-testid="stSidebar"]');
      if (!sb) return 0;
      if (sb.getAttribute && sb.getAttribute("aria-expanded") === "false") return 0;
      if (!sb.getBoundingClientRect) return 0;
      var r = sb.getBoundingClientRect();
      if (!r || !(r.width > 0) || !(r.right > 0)) return 0;
      var vw = Number(win.innerWidth || 0);
      if (vw > 0 && r.right >= vw - 200) return 0;
      return Math.round(r.right);
    } catch (err) {
      return 0;
    }
  }
  function savedPickerWrap() {
    try {
      var all = doc.querySelectorAll('input[aria-label="Saved estimates"]');
      var box = null;
      for (var i = 0; i < all.length; i++) {
        if (!(all[i].closest && all[i].closest('[data-stale="true"]'))) { box = all[i]; break; }
      }
      if (!box || !box.closest) return null;
      if (box.closest('[data-testid="stSidebar"]')) return null;
      return box.closest('[data-testid="stExpander"]') || box.closest('[data-testid="stSelectbox"]');
    } catch (err) {
      return null;
    }
  }
  function savedInsetPx(wrap) {
    try {
      if (!wrap || !wrap.getBoundingClientRect) return 0;
      var r = wrap.getBoundingClientRect();
      if (!r || !(r.width > 0) || !(r.height > 0) || !(r.bottom > 0)) return 0;
      var vh = Number(win.innerHeight || 0);
      if (vh > 0 && r.top >= vh) return 0;
      var px = Math.ceil(r.bottom);
      if (vh > 240 && px > vh - 120) return Math.max(0, vh - 120);
      return px;
    } catch (err) {
      return 0;
    }
  }
  function markTopLayer(el, keepNodes) {
    if (!el || !el.setAttribute) return;
    if (!(el.hasAttribute && el.hasAttribute("data-react-aria-top-layer"))) {
      el.setAttribute("data-react-aria-top-layer", "true");
      el.setAttribute("data-trt-top-layer", "1");
    }
    var cur = el;
    while (cur && cur !== doc.body && cur !== doc.documentElement) {
      var wasInert = Boolean(cur.inert);
      if (wasInert) cur.inert = false;
      if (cur.getAttribute && cur.getAttribute("aria-hidden") === "true" && cur.removeAttribute) {
        cur.removeAttribute("aria-hidden");
      }
      if (wasInert && cur.children) {
        for (var i = 0; i < cur.children.length; i++) {
          var ch = cur.children[i];
          var keep = false;
          for (var j = 0; j < keepNodes.length; j++) {
            var kn = keepNodes[j];
            if (kn && (ch === kn || (ch.contains && ch.contains(kn)))) { keep = true; break; }
          }
          if (!keep && !ch.inert) {
            ch.inert = true;
            if (ch.setAttribute) ch.setAttribute("data-trt-inert", "1");
          }
        }
      }
      cur = cur.parentElement;
    }
  }
  /* while the Add a custom line dialog is open (or just opening via cl_open), mark the desk sidebar and
     the Saved estimates picker in stMain as react-aria top-layer so ariaHideOutside keeps them non-inert and
     clickable (while the rest of stMain stays inert behind the backdrop), and inset the modal overlay past the
     expanded sidebar's right edge and the visible Saved estimates container's bottom edge. */
  function syncCustomLineOverlay() {
    try {
      var dlg = customLineDialog();
      var opening = clOpeningAt && (Date.now() - clOpeningAt < 4000);
      var sb = doc.querySelector('section[data-testid="stSidebar"]');
      var saved = savedPickerWrap();
      var root = doc.documentElement;
      if (dlg || opening) {
        var px = sidebarInsetPx();
        var topPx = savedInsetPx(saved);
        if (root && root.style && root.style.setProperty) {
          root.style.setProperty("--trt-sidebar-inset", px + "px");
          root.style.setProperty("--trt-saved-inset", topPx + "px");
        }
        if (dlg) {
          clOpeningAt = 0;
          if (dlg.setAttribute) dlg.setAttribute("data-trt-cl-dialog", "1");
          if (dlg.style) {
            dlg.style.left = px + "px";
            dlg.style.top = topPx + "px";
          }
        }
        var keepNodes = [sb, saved, dlg];
        markTopLayer(sb, keepNodes);
        markTopLayer(saved, keepNodes);
      } else {
        clOpeningAt = 0;
        if (root && root.style && root.style.removeProperty) {
          root.style.removeProperty("--trt-sidebar-inset");
          root.style.removeProperty("--trt-saved-inset");
        }
        var marked = doc.querySelectorAll ? doc.querySelectorAll('[data-trt-top-layer="1"]') : [];
        for (var i = 0; i < marked.length; i++) {
          if (marked[i].removeAttribute) {
            marked[i].removeAttribute("data-react-aria-top-layer");
            marked[i].removeAttribute("data-trt-top-layer");
          }
        }
        if (sb && sb.getAttribute && sb.getAttribute("data-trt-top-layer") === "1" && sb.removeAttribute) {
          sb.removeAttribute("data-react-aria-top-layer");
          sb.removeAttribute("data-trt-top-layer");
        }
        var inerted = doc.querySelectorAll ? doc.querySelectorAll('[data-trt-inert="1"]') : [];
        for (var j = 0; j < inerted.length; j++) {
          inerted[j].inert = false;
          if (inerted[j].removeAttribute) inerted[j].removeAttribute("data-trt-inert");
        }
      }
    } catch (err) {}
  }
  function focusBox(box) {
    /* (d): never while Ed's last click was into another text field (the page knocked the cursor off it).
       : nor after New estimate (the cursor starts in Customer).
        (r8): nor while a modal dialog (e.g. Add a custom line) is open. */
    if (lastField || newFocus) return;
    if (dialogOpen()) return;
    try { box.focus({ preventScroll: true }); } catch (err) { try { box.focus(); } catch (err2) {} }
  }
  /* The page this run is drawing: the sidebar's marker (drawn before the slow body), else the address. */
  function wantPage() {
    var mark = doc.getElementById("trt-desk-want");
    var named = mark && mark.getAttribute ? String(mark.getAttribute("data-page") || "").trim() : "";
    if (named) return named;
    try { return String(new win.URLSearchParams(win.location.search).get("page") || "").trim(); } catch (err) {}
    return "";
  }
  /* keys typed while the page loads are for the scope box when the page being drawn is the
     Estimator, even before its scope box exists. On the lab the sidebar takes a second or two after F5, and keys
     typed in that gap (after this script arrived, before the box was drawn) were not kept at all. */
  function forEstimator() {
    if (doc.querySelector(BOX)) return true;
    /* Ed just headed for the Estimator (its sidebar item, New estimate, or keys typed before this script came):
       the sidebar marker still names the page being left until the new run redraws it. */
    if (headed && Date.now() - navAt < NAV_WAIT_MS) return true;
    return wantPage() === "Estimator";
  }

  /* typing while the page loads is kept, not dropped. Keys and pastes meant for the scope box wait here, in
     order, and go into the scope box (the fresh one, if the page replaced it) once the page has settled. Clicks,
     Build and submit stay blocked. */
  var held = [];
  var heldFrom = null;
  var heldSel = null; /* : selection range when the first held key landed on the box */
  var aim = false; /* the scope box is where the next keys are meant to go (it was clicked, or New estimate) */
  var reset = null; /* New estimate was pressed and the page has not finished resetting */
  var guard = null; /* what was last put in, watched for a short while */
  var ours = false; /* the input event being sent is this script's own */
  /* (a): a Build press that came while the page was not ready. It is sent once, by this script, when the page
     is ready, the kept keys are in, and the box has had COMMIT_MS to commit : never the pre-flush scope). */
  var QUEUED_ATTR = __QUEUED_ATTR__;
  var OPENING_ATTR = __OPENING_ATTR__;
  var OPENING_CAP_MS = 15000;
  var QUEUE_MS = 120000;
  var COMMIT_MS = 300;
  var queued = null;
  var buildEditPending = false; /* : Build mousedown ended an active header-fragment edit */
  var openingEst = null; /* : Open this estimate pressed; hide stale estimate until run lands */
  var replaying = false; /* the click being sent is the queued Build */
  var lastWrite = 0; /* the last change to the scope box (this script's or Ed's) */
  /* (d): the text field Ed last clicked or moved into (Customer, Job name, ...). While it is set, keys never
     go to the scope box: keys that fall off it (the page redrew it) go back to it, and the cursor stays out of the
     box. A click or the cursor going anywhere else clears it. */
  var lastField = null;
  function labelOf(el) {
    try { return String((el.getAttribute && el.getAttribute("aria-label")) || ""); } catch (err) { return ""; }
  }
  function noteField(target) {
    lastField = isField(target) ? { el: target, label: labelOf(target) } : null;
  }
  function fieldNow() {
    if (!lastField) return null;
    var label = lastField.label;
    if (label) {
      var sel = "input[aria-label=" + JSON.stringify(label) + "], textarea[aria-label=" + JSON.stringify(label) + "]";
      var all = doc.querySelectorAll(sel);
      var any = null;
      for (var i = 0; i < all.length; i++) {
        if (!(all[i].closest && all[i].closest('[data-stale="true"]'))) return all[i];
        any = any || all[i];
      }
      if (any) return any;
    }
    var el = lastField.el;
    return (el && el.isConnected !== false) ? el : null;
  }
  /* text Ed typed in Customer or Job name while a page run was going ({label: {text, at}}). Once the page is
     ready, a field the run left empty gets that text back, committed with an Enter (Streamlit's "done" key). */
  /* (16f): every header box, not only Customer and Job name (Phone and Email were lost 3/3 on the lab). */
  var KEEP_LABELS = ["Customer", "Site address", "Phone (optional)", "Email", "Job name"];
  var typed = {};
  /* after New estimate, header text typed is kept until the page is settled and RESET_NO_RUN_MS has
     passed since the later of the press and the last header keystroke. While it is kept, a box that a page RUN
     empties (the New estimate run's own output, arriving late on a lagging page) gets the text back; a box emptied
     any other way (Ed, or the page while quiet) is left alone. Before, the page looked settled 0.5 s after the click
     and the typing was forgotten, so the late run erased it. A run seen on the page cannot be told apart from an
     earlier one still on its way, so the end is the quiet time, not "a run was seen". */
  var newTyped = null;
  /* 16f : on a slow page (T&D: stale frames 10-20 s) the New estimate run can land long after the
     16e guard ended, and nothing put the text back. The server now counts New estimate presses on form_lock's marker
     (data-new-estimate); the guard holds until the page shows the run of this press (the count went up) and has
     settled. If no marker is on the page (an old page), the 16e quiet time is used. If the run never comes, the guard
     still ends KEEP_CAP_MS after the last header keystroke. */
  var KEEP_CAP_MS = 20000;
  function resetMark() {
    var marks = doc.querySelectorAll("#trt-form-lock");
    var best = null;
    for (var i = 0; i < marks.length; i++) {
      var raw = marks[i].getAttribute ? marks[i].getAttribute("data-new-estimate") : null;
      if (raw === null || raw === "") continue;
      var n = Number(raw);
      if (!isNaN(n) && (best === null || n > best)) best = n;
    }
    return best;
  }
  /* 16f : the old estimate's text in a header box the person enters before the New estimate run has landed.
     Streamlit never overwrites a box being edited, so the run's empty value was dropped and the new text was glued
     onto the old ("TEST old jobTEST kitchen job"). The box is emptied first, as does for Customer. */
  /* the old value is forgotten once it was used (at the press or the first entry), but the late New estimate
     run can draw the box again still holding it (Streamlit's own widget state, no input event). Entering the box then
     kept the old text and the first key went on its end ("44 Open St1 TEST St"). So a box showing the old estimate's
     text (newTyped.was, kept for the whole guard) is emptied on entry too, unless the person has typed into it since
     the press: that one is put back by restoreBeforeKey / putTypedBack. */
  function clearOldText(el) {
    var label = keepLabel(el);
    if (!label || !newTyped || newTyped.landed || !newTyped.old) return;
    var value = String(el.value || "");
    var old = newTyped.old[label];
    var redrawn = !(old && value === old) && showsOld(label, value) && !(typed[label] && typed[label].guard);
    if (!(old && value === old) && !redrawn) return;
    delete newTyped.old[label];
    var proto = el.matches("textarea") ? win.HTMLTextAreaElement : win.HTMLInputElement;
    try {
      Object.getOwnPropertyDescriptor(proto.prototype, "value").set.call(el, "");
      ours = true;
      try { el.dispatchEvent(new win.Event("input", { bubbles: true })); } finally { ours = false; }
    } catch (err) {}
  }
  /* 16f : as does for Customer, the other header boxes are emptied at the press, so keys typed before
     the New estimate run lands start from an empty box, and the run's empty value has nothing left to wipe. */
  function emptyHeaderBoxes() {
    if (!newTyped || !newTyped.old) return;
    for (var label in newTyped.old) {
      if (label === "Customer") continue; /* emptyCustomer() */
      var el = fieldByLabel(label);
      if (el) clearOldText(el);
    }
  }
  /* 16g : a header box drawn again by the late New estimate run can come back holding the OLD estimate's text
     (the browser still had that value for the box), not empty. Keys then went in front of it ("100 Example St" became
     "Example St"). While the guard holds, a box showing the old estimate's text counts as wiped, like an
     empty one: what was typed there goes back first. */
  function showsOld(label, value) {
    return !!(newTyped && newTyped.was && newTyped.was[label] && value === newTyped.was[label]);
  }
  function keepLabel(el) {
    if (!el || !el.matches || !el.matches("input, textarea")) return "";
    var label = labelOf(el);
    return KEEP_LABELS.indexOf(label) !== -1 ? label : "";
  }
  function noteTyped(target) {
    var label = keepLabel(target);
    if (!label) return;
    var text = String(target.value || "");
    if (!text || (settled() && !newTyped)) { delete typed[label]; return; } /* cleared, or typed on a ready page */
    typed[label] = { text: text, at: Date.now(), guard: !!newTyped, wiped: false, last: text };
    if (newTyped) newTyped.until = Math.max(newTyped.until, Date.now() + (newTyped.mark === null ? RESET_NO_RUN_MS
                                                                                                 : KEEP_CAP_MS));
  }
  /* 16f , shape B): the New estimate run can draw a header box again as a new, empty element while the
     person is typing in it ("TES" in the old one). The cursor comes back to the new box and the next key landed in
     the empty box, so "TES" was lost ("T kitchen job"). Before a key lands in a guarded header box that the page
     emptied, the text typed there is put back first, so the key goes on the end of it. */
  function restoreBeforeKey(target, event) {
    if (!newTyped || ours || event.ctrlKey || event.metaKey || event.altKey) return;
    var k = event.key;
    if (!k || (k.length !== 1 && k !== "Backspace" && k !== "Delete")) return;
    var label = keepLabel(target);
    var kept = label ? typed[label] : null;
    var shown = String(target.value || "");
    if (!kept || !kept.guard || !kept.text || (shown !== "" && !showsOld(label, shown))) return; /* Ed's delete drops it */
    var proto = target.matches("textarea") ? win.HTMLTextAreaElement : win.HTMLInputElement;
    try {
      Object.getOwnPropertyDescriptor(proto.prototype, "value").set.call(target, kept.text);
      ours = true;
      try { target.dispatchEvent(new win.Event("input", { bubbles: true })); } finally { ours = false; }
      kept.last = kept.text;
      kept.wiped = false;
    } catch (err) {}
  }
  /* 16f , shape B): between the old header box going and its new one being drawn there is no box at all, and
     a key typed then was dropped as a stray key ("TET kitchen job"). For a guarded header box the key is added to
     the text kept for it, which goes back in when the box is there again (restoreBeforeKey / putTypedBack). */
  function keepGoneKey(event) {
    if (!newTyped || !lastField || event.ctrlKey || event.metaKey || event.altKey) return false;
    var label = lastField.label;
    if (KEEP_LABELS.indexOf(label) === -1 || fieldByLabel(label)) return false;
    var k = event.key;
    if (!k || (k.length !== 1 && k !== "Backspace")) return false;
    var kept = typed[label];
    if (kept && !kept.guard) return false;
    if (!kept) kept = typed[label] = { text: "", at: Date.now(), guard: true, wiped: true, last: "" };
    kept.text = k === "Backspace" ? kept.text.slice(0, -1) : kept.text + k;
    kept.at = Date.now();
    kept.wiped = true;
    newTyped.until = Math.max(newTyped.until, Date.now() + (newTyped.mark === null ? RESET_NO_RUN_MS : KEEP_CAP_MS));
    return true;
  }
  function fieldByLabel(label) {
    var q = JSON.stringify(label);
    var all = doc.querySelectorAll("input[aria-label=" + q + "], textarea[aria-label=" + q + "]");
    for (var i = 0; i < all.length; i++) {
      if (!(all[i].closest && all[i].closest('[data-stale="true"]'))) return all[i];
    }
    return null;
  }
  function keepTyped() {
    if (newTyped) { /* */
      var runNow = busy() || Date.now() - lastBusy < SETTLE_MS + 300;
      for (var name in typed) { /* a box that went empty during a run is marked to be put back */
        var kept = typed[name];
        var box = kept.guard ? fieldByLabel(name) : null;
        if (!box) continue;
        var now = String(box.value || "");
        if ((now === "" || showsOld(name, now)) && kept.last !== now && kept.last !== "" && runNow) kept.wiped = true;
        kept.last = now;
      }
      if (!settled()) return;
      putTypedBack(false);
      if (newTyped.mark !== null && !newTyped.landed) { /* 16f: has this press's run reached the page? */
        var mark = resetMark();
        if (mark !== null && mark > newTyped.mark) newTyped.landed = Date.now();
      }
      var landedAndQuiet = newTyped.landed && Date.now() - newTyped.landed >= SETTLE_MS + 300;
      if (!landedAndQuiet && Date.now() < newTyped.until) return;
      endKeptHeader();
    }
    if (reset || !settled()) return;
    putTypedBack(true);
  }
  function endKeptHeader { /* : the guard is over (quiet time, or Ed clicked a button / the page) */
    newTyped = null;
    for (var done in typed) { if (typed[done].guard) delete typed[done]; }
    showMoved();
  }
  /* 16g : T&D had an estimate open. Its section (about 318 px: Loaded estimate, Status, Create
     invoice, Open Jobs) sits above the header boxes and goes away when the New estimate run lands, so every header box
     jumped up. On the slow lab page that is seconds after the press, while the person is clicking boxes: a click aimed
     at a box landed on whatever slid under the pointer (a neighbour box, a label, a gap). The section is hidden at the
     press instead, so the page moves while the hand is on New estimate and the late run has nothing left to move. It
     is shown again when the guard ends (by then that run has ended and removed it, so normally nothing is left). */
  var MOVES_AT_PRESS = ".st-key-trt_loaded_estimate, .st-key-trt_last_quote";
  var HID_ATTR = "data-trt-hidden-at-press";
  function hideMoved() {
    try {
      var all = doc.querySelectorAll(MOVES_AT_PRESS);
      for (var i = 0; i < all.length; i++) {
        /* the outermost wrapper that holds only this section: hiding the inner block alone left its slot in the
           column, and the column's gap with it (the boxes still moved 15 px) */
        var el = all[i];
        while (el.parentElement && el.parentElement.children.length === 1
               && !el.parentElement.matches('[data-testid="stVerticalBlock"], [data-testid="stMain"], body')) {
          el = el.parentElement;
        }
        el.setAttribute(HID_ATTR, "1");
        el.style.display = "none";
      }
    } catch (err) {}
  }
  function showMoved() {
    try {
      var all = doc.querySelectorAll("[" + HID_ATTR + "]");
      for (var i = 0; i < all.length; i++) {
        all[i].removeAttribute(HID_ATTR);
        all[i].style.display = "";
      }
    } catch (err) {}
  }
  /* 16g : only a click on something that acts (a button, a link, a choice, the sidebar) ends the header guard.
     A click that lands on no box (a label, a gap, the page: where a box was a moment ago) used to end it, and the late
     New estimate run then emptied what had been typed. */
  function acts(target) {
    if (!target || !target.closest) return false;
    return !!target.closest('button, a[href], select, summary, [role="button"], [role="option"], [role="tab"], ' +
                            '[role="radio"], [role="checkbox"], [role="menuitem"], input[type="checkbox"], ' +
                            'input[type="radio"], [data-testid="stSidebar"]');
  }
  function putTypedBack(consume) { /* consume: , each entry looked at once; else only wiped ones */
    for (var label in typed) {
      var entry = typed[label];
      if (!consume && !entry.wiped) continue;
      if (consume) delete typed[label]; /* looked at once, after the run */
      entry.wiped = false;
      var el = fieldByLabel(label);
      var has = el ? String(el.value || "") : "";
      if (!el || (has !== "" && !showsOld(label, has))) continue; /* the run left it alone, or Ed has typed since */
      var area = !!(el.matches && el.matches("textarea")); /* 16f: Site address is a textarea */
      var Kind = area ? win.HTMLTextAreaElement : win.HTMLInputElement;
      var desc = Kind && Kind.prototype ? Object.getOwnPropertyDescriptor(Kind.prototype, "value") : null;
      if (desc && desc.set) desc.set.call(el, entry.text);
      else el.value = entry.text; /* no native setter (a test page) */
      ours = true;
      try {
        el.dispatchEvent(new win.Event("input", { bubbles: true }));
        if (area) {
          var Focus = win.FocusEvent || win.Event; /* a text area is committed by leaving it */
          el.dispatchEvent(new Focus("focusout", { bubbles: true }));
        } else {
          var Key = win.KeyboardEvent || win.Event;
          var enter = new Key("keydown", { key: "Enter", code: "Enter", keyCode: 13, bubbles: true, cancelable: true });
          if (enter.key !== "Enter") { try { enter.key = "Enter"; } catch (err) {} }
          el.dispatchEvent(enter);
        }
      } finally {
        ours = false;
      }
    }
  }
  function offField(target) { /* the cursor is on no element at all (the page took it away) */
    if (!target || target === doc || target === doc.body || target === doc.documentElement) return true;
    if (target.matches && target.matches(DIALOG)) return true;
    if (inDialog(target) && !acts(target) && !isField(target)) return true;
    return !!(target.matches && target.matches('html, body, main, section, [data-testid="stMain"], [data-testid="stApp"]'));
  }
  function openMark() {
    var marks = doc.querySelectorAll("#trt-form-lock");
    var best = null;
    for (var i = 0; i < marks.length; i++) {
      var raw = marks[i].getAttribute ? marks[i].getAttribute("data-open-estimate") : null;
      if (raw === null || raw === "") continue;
      var n = Number(raw);
      if (!isNaN(n) && (best === null || n > best)) best = n;
    }
    return best;
  }
  function showOpening(on) {
    var root = doc.documentElement;
    try {
      if (on && root && root.setAttribute) root.setAttribute(OPENING_ATTR, "1");
      else if (!on && root && root.removeAttribute) root.removeAttribute(OPENING_ATTR);
    } catch (err) {}
  }
  function startOpening() {
    openingEst = { mark: openMark(), at: Date.now(), sawBusy: busy() };
    showOpening(true);
  }
  function stopOpening() {
    openingEst = null;
    showOpening(false);
  }
  function syncOpening() {
    if (!openingEst) return;
    if (Date.now() - openingEst.at > OPENING_CAP_MS) { stopOpening(); return; }
    if (openQueued) return;
    if (busy()) { openingEst.sawBusy = true; return; }
    if (doc.querySelector && doc.querySelector('[data-testid="stMain"] [data-stale="true"]')) return;
    var mark = openMark();
    if (openingEst.mark !== null && mark !== null) {
      if (mark > openingEst.mark) { stopOpening(); return; }
      return;
    }
    if (openingEst.sawBusy) stopOpening();
  }
  function showQueued(on) {
    var root = doc.documentElement;
    try {
      if (on && root && root.setAttribute) root.setAttribute(QUEUED_ATTR, "1");
      else if (!on && root && root.removeAttribute) root.removeAttribute(QUEUED_ATTR);
    } catch (err) {}
  }
  function queueBuild(fromEdit) {
    if (!queued) queued = { at: Date.now(), afterEdit: !!fromEdit, clicked: fromEdit ? Date.now() : 0 };
    else if (fromEdit) { queued.afterEdit = true; queued.clicked = Date.now(); }
    showQueued(true);
  }
  function dropQueue() {
    if (queued) showQueued(false);
    queued = null;
    buildEditPending = false;
  }
  function stop(event) {
    event.preventDefault();
    event.stopPropagation();
    if (event.stopImmediatePropagation) event.stopImmediatePropagation();
  }
  function keep(op, target) {
    dropQueue; /* (a): Ed is still writing the scope after Build: he presses it again when done */
    if (!held.length) {
      heldFrom = isBox(target) ? target : null;
      heldSel = (heldFrom && typeof heldFrom.selectionStart === "number")
        ? { start: heldFrom.selectionStart, end: heldFrom.selectionEnd, len: (heldFrom.value || "").length }
        : null;
    }
    held.push(op);
  }
  function freshBox() {
    var boxes = doc.querySelectorAll(BOX);
    for (var i = 0; i < boxes.length; i++) {
      if (!boxes[i].closest('[data-stale="true"]')) return boxes[i];
    }
    return null;
  }
  function setValue(box, text, caret, moveCursor) {
    var setter = Object.getOwnPropertyDescriptor(win.HTMLTextAreaElement.prototype, "value").set;
    setter.call(box, text);
    lastWrite = Date.now();
    ours = true;
    try {
      box.dispatchEvent(new win.Event("input", { bubbles: true }));
    } finally {
      ours = false;
    }
    /* The cursor goes into the box only when the keys meant for it are being put in. Putting back text a page run
       wiped never moves it: Ed may be typing in another field . (Ed GO, Nov 22, 12:28 PM ET): nor
       does putting in kept keys while Ed is in another text field (Customer, Site address, ...): his typing there
       stays there. */
    if (moveCursor && !isField(doc.activeElement)) focusBox(box);
    if (moveCursor || doc.activeElement === box) {
      try { box.setSelectionRange(caret, caret); } catch (err) {}
    }
  }
  function write(box, before, after, moveCursor) {
    var selAll = false;
    var edited = false;
    held.forEach(function (op) {
      if (op === "\x01") { selAll = true; return; }
      edited = true;
      if (selAll) {
        before = "";
        after = "";
        selAll = false;
        if (op === "\b" || op === "\x7f") return;
      }
      if (op === "\b") before = before.slice(0, -1);
      else if (op === "\x7f") after = after.slice(1);
      else before += op;
    });
    held = [];
    heldFrom = null;
    heldSel = null;
    var wantCursor = moveCursor !== false;
    if (selAll && !edited) {
      if (wantCursor && !isField(doc.activeElement)) focusBox(box);
      try { box.setSelectionRange(0, (before + after).length); } catch (err) {}
      return;
    }
    setValue(box, before + after, before.length, wantCursor);
    if (wantCursor) remember(box);
  }
  var wasUnsettled = false;
  var headed = false; /* Ed headed for the Estimator himself (see forEstimator) */
  var loaded = false; /* : this page has settled once since the script came (F5 / first load) */
  /* b only an arrival at the Estimator points stray keys and the cursor at the
     scope box: the first load, New estimate, the sidebar's Estimator item, or keys carried over a reload. An
     ordinary page run on the Estimator (Add line, a header field, a board change) is not one. Before, every run
     with the scope box on the page armed it, so after Add line the cursor was moved into the scope box when the run
     ended and the next line's typing went there ("Final walkthroughTouch-up trim1.580"), the page jumped up to the
     box, and "Board may be stale" showed. */
  function arriving() {
    return !loaded || !!reset || (headed && Date.now() - navAt < NAV_WAIT_MS);
  }
  var navAt = 0; /* when Ed last headed for the Estimator (its sidebar item, or New estimate) */
  var NAV_WAIT_MS = 30000; /* how long keys wait for the scope box to be drawn after that */
  /* Item 3 Build pressed the moment Loading went away submitted an empty scope, because the kept
     keys go in only after half a second of quiet. Build (or Ctrl+Enter) first puts the kept keys in, at once; in a
     form every change to the box is committed to the page as it happens, so the press then sends them.
     : once a New estimate run has ended, Build also finishes the reset right away instead of swallowing the
     first click while SETTLE_MS ticks down, and never steals focus or re-arms guard. */
  function flushNow(forBuild) {
    if (busy()) return false;
    if (reset) {
      if (!reset.sawBusy) return false;
      var rbox = freshBox();
      if (!rbox) return false;
      reset = null;
      loaded = true; /* */
      headed = false;
      if (held.length || rbox.value) write(rbox, "", "", !forBuild);
      return true;
    }
    if (!held.length) return false;
    var box = freshBox();
    if (!box) return false;
    var value = box.value || "";
    var at = value.length;
    var end = at;
    if (box === heldFrom && typeof box.selectionStart === "number") {
      at = box.selectionStart;
      end = box.selectionEnd;
    } else if (heldSel && heldSel.start === 0 && heldSel.end === heldSel.len && heldSel.len > 0) {
      at = 0;
      end = value.length;
    }
    write(box, value.slice(0, at), value.slice(end), !forBuild);
    return true;
  }
  function isBuild(target) {
    if (!target || !target.closest) return false;
    var form = target.closest('[data-testid="stForm"]');
    return !!(form && form.querySelector(BOX) && target.closest("button"));
  }
  /* the start page's "Loading… what you type is kept" line (early_keys) stays until the scope box is drawn,
     or goes at once when the page being drawn is another one. */
  function dropHint() {
    var hint = doc.getElementById(HINT_ID);
    if (!hint || !hint.remove) return;
    var page = wantPage();
    if (freshBox() || (page && page !== "Estimator")) hint.remove();
  }
  function putBack() {
    dropHint();
    var quiet = settled(); /* also keeps the time of the last run fresh */
    if (reset) return resetTick();
    if (!quiet) {
      wasUnsettled = true;
      /* the Estimator page is loading (its scope box is on the page), so keys typed now are meant for it
         wherever the cursor still is. */
      if (doc.querySelector(BOX) && arriving() && !dialogOpen()) { aim = true; navAt = Date.now(); }
      return;
    }
    if (wasUnsettled) {
      wasUnsettled = false;
      var again = freshBox();
      if (!again) {
        var going = wantPage();
        if (going && going !== "Estimator" && !doc.querySelector(BOX)
            && !(headed && Date.now() - navAt < NAV_WAIT_MS)) {
          aim = false; /* another page: nothing typed is kept for it */
          held = [];
          heldFrom = null;
          heldSel = null;
          return;
        }
        if (doc.querySelector(BOX) || going === "Estimator" || (aim && Date.now() - navAt < NAV_WAIT_MS)) {
          wasUnsettled = true; /* on the way to the Estimator and its box is not drawn yet: keep waiting */
          return;
        }
        /* Not the Estimator page after all: nothing is kept for a box that is not there. */
        aim = false;
        held = [];
        heldFrom = null;
        heldSel = null;
        return;
      }
      /* the page is ready, so the cursor goes into the scope box (unless Ed is in another text field), and
         the first key typed lands without a click. */
      if (aim && !isField(doc.activeElement) && doc.activeElement !== again) focusBox(again);
      loaded = true; /* : arrived; later runs on this page never aim at the box */
      headed = false;
    }
    if (held.length) {
      var box = freshBox();
      if (!box) return;
      var value = box.value || "";
      var at = value.length;
      var end = at;
      if (box === heldFrom && typeof box.selectionStart === "number") {
        at = box.selectionStart;
        end = box.selectionEnd;
      } else if (heldSel && heldSel.start === 0 && heldSel.end === heldSel.len && heldSel.len > 0) {
        at = 0;
        end = value.length;
      }
      write(box, value.slice(0, at), value.slice(end));
      return;
    }
    watch();
    syncShown();
  }
  /* the scope box sits in a Streamlit form, which sends what was typed in it only on Build. When
     Open this estimate (or New estimate) puts other text in the box, the box SHOWS that text but the form kept the
     earlier typed text as what it will send, and the next Build built (and Update saved) that instead. So after
     either press, once its run has been seen and the page is ready, the text the box shows is made the form's value
     too when it differs from what was last typed or put in: what Ed sees is what Build sends. */
  var shown = null; /* the box's text when it last changed by a key, a paste or this script */
  var syncArmed = 0; /* when Open this estimate / New estimate was pressed (0: nothing to do) */
  function syncShown() {
    if (!syncArmed || reset || lastBusy <= syncArmed) return; /* not armed, resetting, or its run not seen yet */
    var box = freshBox();
    if (!box) return;
    syncArmed = 0;
    var now = String(box.value || "");
    if (shown && now === shown.value) return; /* the form already holds what the box shows */
    shown = { value: now, at: Date.now() };
    try {
      var tracker = box._valueTracker; /* React sends no change for a value it set itself */
      if (tracker && tracker.setValue) tracker.setValue(now === "" ? " " : "");
    } catch (err) {}
    ours = true;
    try {
      box.dispatchEvent(new win.Event("input", { bubbles: true }));
      /* Streamlit keeps a changed box "dirty" until it is left, and a dirty box never shows the next text the page
         sends (the next Open would not show). Leaving it (focusout, React's blur) ends that, as a real click off does. */
      var Focus = win.FocusEvent || win.Event;
      box.dispatchEvent(new Focus("focusout", { bubbles: true }));
    } finally {
      ours = false;
    }
  }
  /* a redraw that lands after the text went in must not wipe it. For a few seconds the box is checked
     against what was put in (and what Ed typed on top of it); a different value that Ed did not type is put right. */
  function watch() {
    if (!guard) return;
    if (Date.now() > guard.until) { guard = null; return; }
    if (!settled()) { guard.until = Date.now() + GUARD_MS; return; } /* a run: look again once it is over */
    var box = freshBox();
    if (!box) return;
    /* Only a page run can have wiped it. With no run since the text went in, a different value is Ed's own
       change (one this script did not see), and it is his: it is never typed over (the lost first letter). */
    if (lastBusy <= guard.at) { if (box.value !== guard.text) remember(box); return; }
    guard.at = Date.now();
    /* only restore a late wipe (box emptied by a run); never revert a different non-empty scope. */
    if (box.value === "" && guard.text) setValue(box, guard.text, guard.text.length, false);
    else if (box.value !== guard.text) guard = null;
  }
  function remember(box) { /* what is in the box now is what Ed wants there */
    guard = { text: box.value || "", until: Date.now() + GUARD_MS, at: Date.now() };
  }

  /* Pre-live smoke finding 1: New estimate starts from an empty scope. From the press until the page has
     settled, every key meant for the scope box is held (also in the moment before the page says it is running, and
     also while the cursor is still on the New estimate button, where a space used to press it again), and what was
     held before the press is dropped. Then the box gets exactly those keys: never the old scope with the new text
     on the end, and nothing lost. */
  function startReset(event) {
    var hit = event.target && event.target.closest ? event.target.closest('[class*="_new_estimate"]') : null;
    if (!hit || !hit.querySelector("button")) return;
    held = [];
    heldFrom = null;
    heldSel = null;
    guard = null;
    aim = false; /* : the typing that follows is for Customer, not the scope box */
    newFocus = true;
    headed = true;
    navAt = Date.now();
    lastBusy = Date.now; /* the page is about to run: a name typed now is kept */
    dropQueue; /* (a): a Build pressed for the old estimate never runs */
    stopOpening; /* : New estimate cancels any pending Open curtain */
    typed = {}; /* : a new estimate starts with empty fields */
    newTyped = { until: Date.now + RESET_NO_RUN_MS, mark: resetMark, landed: 0, old: {}, was: {} }; /* / 16f */
    if (newTyped.mark !== null) newTyped.until = Date.now() + KEEP_CAP_MS;
    for (var k = 0; k < KEEP_LABELS.length; k++) { /* 16f: the old estimate's text in each header box */
      var hb = fieldByLabel(KEEP_LABELS[k]);
      if (hb && String(hb.value || "")) newTyped.old[KEEP_LABELS[k]] = newTyped.was[KEEP_LABELS[k]] = String(hb.value || "");
    }
    reset = { sawBusy: busy(), at: Date.now() };
    syncArmed = Date.now; /* : the box's new (empty) text becomes the form's too */
    if (!isField(doc.activeElement)) { emptyCustomer; emptyHeaderBoxes; } /* / 16f: before any key */
    hideMoved; /* 16g : the page moves now, not when the late run lands */
    win.setTimeout(function { /* : the cursor goes to Customer */
      if (!newFocus) return; /* : Ed clicked somewhere since the press: the cursor stays there */
      if (!isField(doc.activeElement)) focusCustomer; /* : not out of a field Ed is typing in */
    }, 0);
  }
  function resetTick() {
    if (busy()) { reset.sawBusy = true; return; }
    var done = reset.sawBusy ? settled() : Date.now() - reset.at >= RESET_NO_RUN_MS;
    if (!done) return;
    var box = freshBox();
    if (!box) return;
    reset = null;
    loaded = true; /* : the arrival is over once the reset has landed */
    headed = false;
    /* A new estimate starts from an empty scope: the box gets the held keys and nothing else (with none held it is
       made empty if the page left text in it). */
    if (held.length || box.value) write(box, "", "", false); /* : the cursor is not moved to the box */
    if (!newFocus) return; /* : Ed clicked somewhere (Scope too) during the reset */
    if (!isField(doc.activeElement)) focusCustomer; /* ; : not out of a field Ed is typing in */
  }
  /* (after F5). Keys typed before this script arrived were kept by the early script on the start page
     (early_keys.py), which also stopped them reaching Streamlit's R-reruns-the-page shortcut and picked up the keys
     the last page saved just before the reload. They are taken here exactly once and that script is switched off. */
  (function takeEarly() {
    var ops = [];
    try {
      var early = win.__trtEarly;
      if (early) {
        early.on = false;
        ops = (early.keys || []).slice();
        early.keys = [];
      } else {
        var raw = win.sessionStorage.getItem(CARRY_KEY); /* no early script on this page: read it here */
        win.sessionStorage.removeItem(CARRY_KEY);
        var kept = raw ? JSON.parse(raw) : null;
        if (kept && kept.ops && Date.now() - kept.at < 30000) ops = kept.ops.slice();
      }
    } catch (err) {}
    if (ops.length) {
      held = ops;
      heldFrom = null;
      heldSel = null;
      aim = true;
      headed = true;
      navAt = Date.now();
    }
  })();

  /* A reload was started (F5, Ctrl+R, or the browser's button): the page keeps taking keys for a moment before
     the browser lets go of it. Those keys are for the page that is coming, so they are saved for it. */
  var reloading = 0;
  var carried = [];
  function carry(op) {
    if (!reloading || Date.now() - reloading > CARRY_MS) { reloading = 0; return; }
    carried.push(op);
    try {
      win.sessionStorage.setItem(CARRY_KEY, JSON.stringify({ at: Date.now(), ops: carried }));
    } catch (err) {}
  }
  function startReload() {
    if (reloading && Date.now() - reloading <= CARRY_MS) return;
    reloading = Date.now();
    carried = [];
    try { win.sessionStorage.removeItem(CARRY_KEY); } catch (err) {}
  }
  win.addEventListener("beforeunload", startReload, true);
  win.addEventListener("pagehide", startReload, true);
  doc.addEventListener("keydown", function (event) {
    var k = event.key;
    if (k === "F5" || ((event.ctrlKey || event.metaKey) && (k === "r" || k === "R"))) { startReload(); return; }
    if (!reloading || event.ctrlKey || event.metaKey || event.altKey || isField(event.target)) return;
    var op = (k && k.length === 1) ? k : (k === "Enter" ? "\n" : (k === "Backspace" ? "\b" : ""));
    if (!op) return;
    carry(op);
    /* It belongs to the next page: it is not typed into this one, and Streamlit's shortcuts never see it. */
    event.preventDefault();
    event.stopImmediatePropagation();
  }, true);

  doc.addEventListener("click", startReset, true);
  /* (d): the cursor moved by itself or by Tab: a text field is remembered, anything else (a button, the scope
     box) clears it. The cursor falling off to the page (a redraw) is not a move: the field stays remembered. */
  doc.addEventListener("focusin", function (event) {
    var t = event.target;
    clearOldText(t); /* 16f: never type onto the old estimate's text */
    noteEditFrom(t); /* : the text the box held when the cursor went in */
    if (isField(t)) noteField(t);
    else if (!offField(t)) lastField = null;
  }, true);
  try {
    var app0 = doc.querySelector('[data-testid="stApp"]');
    if (app0 && win.MutationObserver) {
      /* A short run can start and end between two ticks; this still sees it. */
      new win.MutationObserver(function () {
        if (busy()) { if (reset) reset.sawBusy = true; }
        else lastBusy = Date.now(); /* a run just ended: the quiet time starts now */
        syncOpening();
      }).observe(app0, { attributes: true, attributeFilter: ["data-test-script-state"] });
    }
  } catch (err) {}
  /* (a): the queued Build goes once the page is ready: settled, no New estimate reset pending, the kept keys
     in, COMMIT_MS since the box last changed , and a fresh Build button on the page. */
  function buildButton() {
    var box = freshBox();
    var form = box && box.closest ? box.closest('[data-testid="stForm"]') : null;
    var btn = form && form.querySelector ? form.querySelector("button") : null;
    if (!btn || (btn.closest && btn.closest('[data-stale="true"]'))) return null;
    return btn;
  }
  function fireQueued() {
    if (!queued) return;
    if (Date.now() - queued.at > QUEUE_MS) { dropQueue(); return; }
    if (queued.afterEdit && Date.now() - queued.clicked < OPEN_WAIT_MS) return;
    if (reset || held.length || wasUnsettled || !settled()) return;
    if (Date.now() - lastWrite < COMMIT_MS) return;
    var btn = buildButton();
    if (!btn || !btn.click) return;
    dropQueue();
    guard = null; /* : Build submitted this scope; never revert it */
    replaying = true;
    try { btn.click(); } finally { replaying = false; }
  }
  /* the header boxes are a Streamlit fragment. A press on Open this estimate while one of them is
     being edited ends that edit (the box is left), and Streamlit sent the edit and the Open click as ONE rerun that
     ran only the header fragment: the Open button's callback never ran, and a second click was needed. Such a click
     waits (like a Build press, (a)) and is sent once, by this script, when the header's own run is over, so it
     goes as its own full page run. Only a real edit counts: the box's text differs from what it held when the cursor
     went in (or at its last Enter). New estimate, the sidebar or another Open press drops a waiting click; any other
     press keeps it (the person did click Open). */
  var OPEN_SEL = '[class*="st-key-open_saved_estimate"]';
  var OPEN_WAIT_MS = 400;
  var openQueued = null; /* {at: the press, clicked: when its click came (0: not yet)} */
  var openReplaying = false; /* the click being sent is the waiting Open */
  var editFrom = null; /* {el, value}: the header box the cursor is in, and its text when it went in */
  function noteEditFrom(target) {
    editFrom = keepLabel(target) ? { el: target, value: String(target.value || "") } : null;
  }
  function editing(el) {
    return !!(el && editFrom && editFrom.el === el && keepLabel(el) && String(el.value || "") !== editFrom.value);
  }
  function onOpen(target) {
    return !!(target && target.closest && target.closest(OPEN_SEL));
  }
  function openButton() {
    var all = doc.querySelectorAll(OPEN_SEL + " button");
    for (var i = 0; i < all.length; i++) {
      if (!(all[i].closest && all[i].closest('[data-stale="true"]'))) return all[i];
    }
    return null;
  }
  function fireOpen() {
    if (!openQueued || !openQueued.clicked) return;
    if (Date.now() - openQueued.at > QUEUE_MS) { openQueued = null; return; }
    if (Date.now() - openQueued.clicked < OPEN_WAIT_MS || !settled()) return;
    var btn = openButton();
    if (!btn || !btn.click) return;
    openQueued = null;
    syncArmed = Date.now; /* : the opened scope becomes the form's once this run lands */
    openReplaying = true;
    try { btn.click(); } finally { openReplaying = false; }
  }
  win.setInterval(function () { putBack(); fireQueued(); keepTyped(); fireOpen(); syncOpening(); syncCustomLineOverlay(); }, 100);
  syncCustomLineOverlay();
  if (win.addEventListener) win.addEventListener("resize", syncCustomLineOverlay);
  doc.addEventListener("scroll", syncCustomLineOverlay, true);
  try {
    var NativeMO = win.MutationObserver;
    if (NativeMO && /\[native code\]/.test(Function.prototype.toString.call(NativeMO)) && doc.body) {
      new NativeMO(function () { syncCustomLineOverlay(); }).observe(doc.body, { childList: true, subtree: true });
    }
  } catch (err) {}

  function strayKey(event, target) {
    if (event.ctrlKey || event.metaKey || event.altKey || !event.key || event.key.length !== 1 || event.key === " ") {
      return false;
    }
    if (!doc.querySelector(BOX) || isField(target) || isBox(target)) return false;
    if (!target || !target.matches) return true;
    if (target.closest && target.closest('[data-testid="stDataFrame"], [data-testid="stDataFrameResizable"]')) {
      return false; /* the board's Qty grid takes typed digits on a picked cell */
    }
    if (inDialog(target)) return true; /* (r8): stray letters on a dialog shell/button never fire R or hit Scope */
    return target === doc.body || target.matches('button, main, section, [data-testid="stMain"], [data-testid="stApp"]');
  }
  /* Test aid (prelive harness): a reload runs this script again on a fresh page, where nothing has settled yet. The
     node harness keeps one script instance, so it calls this to stand for that fresh page. */
  win.__trtFormLockFreshPage = function () { loaded = false; };
  /* Test aid pin): the header boxes whose typed text is still kept (read only). */
  win.__trtFormLockKeptHeader = function () { return Object.keys(typed); };
  function holding() {
    return !!reset || held.length > 0 || !settled() || wasUnsettled;
  }
  /* (a): while it is locked the Build button takes no clicks (pointer-events: none), so a press on it lands on
     the form under it. A click inside the Build form over the button's box is a Build press all the same. */
  function overBuild(event, target) {
    if (!target || !target.closest || typeof event.clientX !== "number" || typeof event.clientY !== "number") {
      return false;
    }
    var form = target.closest('[data-testid="stForm"]');
    var btn = form && form.querySelector(BOX) ? form.querySelector("button") : null;
    if (!btn || !btn.getBoundingClientRect) return false;
    var r = btn.getBoundingClientRect();
    return event.clientX >= r.left && event.clientX <= r.right && event.clientY >= r.top && event.clientY <= r.bottom;
  }
  /* a button the person moved to (the Build button, by Tab) takes its own Space / Enter. 's capture only
     sends keys to Customer while the cursor is still on the New estimate button or nowhere. */
  function otherButton(target) {
    if (!target || !target.closest) return false;
    var btn = target.closest('button, [role="button"]');
    return !!btn && !target.closest('[class*="_new_estimate"]');
  }
  function block(event) {
    var target = event.target;
    var type = event.type;
    /* Escape closes the open Add a custom line dialog via its Cancel control without adding a line,
       except when focus is in the sidebar, the Saved estimates picker, or an open dropdown list. */
    if (type === "keydown" && event.key === "Escape" && !event.ctrlKey && !event.metaKey && !event.altKey) {
      var inSidebar = !!(target && target.closest && target.closest('[data-testid="stSidebar"]'));
      var savedWrap = savedPickerWrap();
      var inSavedPicker = !!(savedWrap && target && savedWrap.contains && savedWrap.contains(target));
      var openList = !!(doc.querySelector && doc.querySelector('[role="listbox"] [role="option"]'));
      if (!inSidebar && !inSavedPicker && !openList) {
        var cancelBtn = customLineCancelButton();
        if (cancelBtn && cancelBtn.click) {
          stop(event);
          lastField = null;
          cancelBtn.click();
          syncCustomLineOverlay();
          return;
        }
      }
    }
    /* Tab is the person choosing where the cursor goes, as a mouse press is : newFocus ends). Without
       this a Build button reached by Tab lost its Space to Customer, and a late reset took the cursor back off it. */
    if (type === "keydown" && event.key === "Tab" && newFocus) newFocus = false;
    if (type === "input" && isBox(target)) lastWrite = Date.now; /* (a): the box just changed */
    if (type === "input" && isBox(target)) shown = { value: String(target.value || ""), at: Date.now }; /* */
    if (type === "keydown") restoreBeforeKey(target, event); /* 16f: shape B */
    if (type === "keydown" && event.key === "Enter" && editFrom && editFrom.el === target && target.matches
        && target.matches("input")) {
      editFrom.value = String(target.value || ""); /* : Enter committed a text box */
    }
    if (type === "input" && ours) return;
    if (type === "input") noteTyped(target); /* */
    if (type === "input" && isBox(target)) dropQueue; /* (a): Ed typed in the box after pressing Build */
    var pointing = type === "mousedown" || type === "click";
    var redirected = false; /* a key typed off the box that is meant for it */
    if (pointing) {
      if (target && target.closest && target.closest(CL_OPEN_SEL)) {
        clOpeningAt = Date.now();
        syncCustomLineOverlay();
      }
      if (type === "mousedown") noteField(target); /* (d): which field, if any, Ed clicked into */
      if (type === "mousedown") newFocus = false; /* : Ed chose where to go */
      if (type === "mousedown" && newTyped && acts(target)) endKeptHeader; /* ; 16g: not a click on no box */
      if (type === "mousedown" && !replaying) {
        /* a Build press that ends an edit in a header box waits for the header fragment's own run */
        if (isBuild(target) || overBuild(event, target)) buildEditPending = editing(doc.activeElement);
        else buildEditPending = false;
      }
      if (type === "mousedown" && !openReplaying) {
        /* this press ends an edit in a header box: its click waits for that box's own run */
        if (onOpen(target)) openQueued = editing(doc.activeElement) ? { at: Date.now(), clicked: 0 } : null;
        else if (target && target.closest && (target.closest('[class*="_new_estimate"]')
                                              || target.closest('[data-testid="stSidebar"]'))) openQueued = null;
      }
      if (type === "mousedown" && target && target.closest && target.closest('[class*="st-key-open_saved_estimate"]')) {
        /* Open this estimate: nothing typed before it (held keys, kept header text) is for the opened one */
        held = []; heldFrom = null; heldSel = null; guard = null; typed = {}; endKeptHeader();
        syncArmed = Date.now();
      }
      if (type === "click" && onOpen(target) && openQueued && !openReplaying) {
        if (!openQueued.clicked) openQueued.clicked = Date.now();
        startOpening; /* : hide stale estimate immediately on Open click */
        stop(event); /* : sent by fireOpen once the header run is over */
        return;
      }
      if (type === "click" && onOpen(target) && !openReplaying) {
        startOpening; /* : hide stale estimate immediately on Open click */
      }
      if (isBox(target)) { aim = true; return; } /* the cursor may go into the scope box while the page loads */
      if (isBuild(target) || overBuild(event, target)) {
        if (replaying) return; /* (a): the queued Build, sent by this script */
        if (type === "click" && buildEditPending) {
          buildEditPending = false;
          queueBuild(true); /* : run Build once after header fragment run finishes */
          stop(event);
          return;
        }
        if (!locked(target)) {
          if (type === "click" && !isBuild(target)) {
            /* mousedown hit the wrapper while busy (pointer-events:none on button) and busy ended
               before mouseup; clicking the wrapper does nothing unless replayed onto the button. */
            flushNow(true);
            queueBuild(false);
            stop(event);
            return;
          }
          var buildFlushed = false;
          if (type === "mousedown" || type === "click") buildFlushed = flushNow(true); /* the kept keys first, so Build sends them */
          /* a click that itself just flushed (no mousedown before it) waits for React to commit the text */
          if ((buildFlushed && type === "click") || held.length || reset) { /* still not in (no box yet): this press waits */
            /* (a): ... and is sent by itself once the text is in, instead of needing a second press. A
               mousedown is never cancelled: the cursor leaves the field Ed was in. */
            if (type === "click") { queueBuild(false); stop(event); }
          } else {
            guard = null; /* : Build submitted this scope; never revert it */
            if (type === "click") dropQueue(); /* this press is the Build: the queued one never goes too */
          }
          return;
        }
        /* (a): the page is running or the form is left over from the last run: not sent now (a false
           "Nothing to bill"), but queued and sent once when the page is ready. */
        if (type === "click") { queueBuild(false); stop(event); }
        return;
      }
      if (type === "mousedown" && target && target.closest && target.closest('[data-testid="stSidebar"]')) {
        dropQueue; /* (a): another page, or the Estimator afresh */
        stopOpening; /* : leaving the page clears any Open curtain */
        typed = {}; /* */
      }
      if (toEstimator(target)) {
        aim = true; /* : going to the Estimator; typing is for its scope box */
        headed = true;
        navAt = Date.now();
        lastBusy = Date.now(); /* the page is about to run: not ready from this moment */
        guard = null;
      } else if (type === "mousedown" && !(target && target.closest && target.closest('[class*="_new_estimate"]'))) {
        aim = false; /* Ed went somewhere else: nothing is watched or redirected */
        headed = false;
        guard = null;
      }
      /* (1)/(c): a click is never cancelled on its way down. Cancelling it inside the locked Build form kept
         the cursor in the field Ed had just left (Job name), and the scope was typed there. */
      if (type === "mousedown") return;
      if (!locked(target)) return;
    } else if (isBox(target)) {
      if (type === "input" && !locked(target) && !holding()) {
        /* Ed's own typing: it is watched too, so a page run that lands a moment later cannot wipe it (the run
           R used to cause, or any other). The watch ends when he clicks anywhere else. */
        remember(target);
        return;
      }
      if (type === "keydown" && event.key === "Enter" && (event.ctrlKey || event.metaKey)) { /* Build */
        guard = null;
        if (!locked(target)) {
          /* flushNow dispatches a synthetic input event whose React useEffect commits to widgetMgr
             asynchronously. Letting that same keydown continue submits the pre-flush (empty or half-typed) scope.
             : flushNow(true) also finishes a completed New estimate reset, so the first Build submits. */
          var flushed = flushNow(true);
          if (!flushed && !held.length && !reset) { dropQueue(); return; }
        }
        /* (a): this press is not sent now; it is queued and sent once when the page is ready. */
        queueBuild();
        stop(event);
        return;
      }
      if (!locked(target) && !holding()) return;
    } else if ((type === "keydown" || type === "keypress" || type === "keyup") && isBuild(target)
               && !event.ctrlKey && !event.metaKey && !event.altKey
               && (event.key === " " || event.key === "Enter")) {
      /* Space or Enter on the focused Build button while busy/settling queues Build instead of
         dropping the press or redirecting Space/Enter into the scope box. When ready it passes straight through. */
      if (replaying) return;
      if (!locked(target) && !holding()) {
        guard = null;
        if (type === "keydown") dropQueue();
        return;
      }
      if (type === "keydown") {
        if (!locked(target)) flushNow(true);
        queueBuild(false);
      }
      stop(event);
      return;
    } else if ((type === "keydown" || type === "keypress" || type === "keyup") && newFocus && !isField(target)
               && !otherButton(target)
               && !dialogOpen()
               && event.key && (event.key.length === 1 || event.key === "Backspace") && customerBox()) {
      /* right after New estimate the cursor may still be on the button (or nowhere): the key goes to
         Customer, never to the scope box, and a Space does not press New estimate again. Moving the cursor during
         keydown sends the key to Customer; Streamlit's own keys never see it. */
      var cust = customerBox();
      if (doc.activeElement !== cust && !isField(doc.activeElement)) focusCustomer();
      event.stopPropagation();
      if (event.stopImmediatePropagation) event.stopImmediatePropagation();
      return;
    } else if ((type === "keydown" || type === "keypress" || type === "keyup") && lastField && !isField(target)
               && offField(target)) {
      /* (d): Ed clicked into a field and the page knocked the cursor off it (a redraw). The key goes back to
         that field, never to the scope box ("TEST Pat Sample" in Scope). Moving the cursor during keydown sends the
         key to the field it moved to. */
      var back = fieldNow();
      if (back && doc.activeElement !== back) {
        try { back.focus({ preventScroll: true }); } catch (err) { try { back.focus(); } catch (err2) {} }
      }
      if (back) {
        /* The key still goes on (not cancelled) into the field, but Streamlit's own keys never see it: its target
           is the page, and R there reruns the whole page ("Remove ..."). */
        event.stopPropagation();
        if (event.stopImmediatePropagation) event.stopImmediatePropagation();
        return;
      }
      if (type === "keydown" && keepGoneKey(event)) { stop(event); return; } /* 16f: the box is being drawn again */
      if (type === "keydown" && strayKey(event, target)) stop(event); /* : nowhere, and no R rerun */
      return;
    } else if ((type === "keydown" || type === "keypress" || type === "keyup") && !isField(target) && !lastField
               && !dialogOpen()
               && (holding() ? ((aim || (arriving() && !newTyped)) && forEstimator()) : (aim && !!freshBox()))) {
      /* 16g: after New estimate (newTyped), keys typed with no box go to the scope box only when the person clicked
         it (aim). They used to be held for it because the reset counts as arriving: Site address text that missed its
         box (the page jumped) was written into Scope. */
      /* The cursor is on a button or a sidebar item (or nowhere) but the keys are meant for the scope box: take
         them, so a space does not press the button again. While the page loads they wait; on a ready page they
         go straight in and the cursor moves into the box : the first key is not lost). */
      var plain = !(event.ctrlKey || event.metaKey || event.altKey);
      if (!(plain && event.key && (event.key.length === 1 || event.key === "Enter" || event.key === "Backspace"))) {
        return;
      }
      /* On a ready page only letters and digits are redirected: Space and Enter still press a focused button. */
      if (!holding() && (event.key.length !== 1 || event.key === " ")) return;
      redirected = true;
      if (holding() && type === "keydown") aim = true; /* the cursor goes to the box once it is drawn */
    } else if (type === "keydown" && strayKey(event, target)) {
      /* a letter or digit typed with the cursor on a button (Add line, Remove) or on no field at all goes
         nowhere: not into the scope box, and not to Streamlit's own R (rerun the page) key. */
      event.preventDefault();
      event.stopPropagation();
      if (event.stopImmediatePropagation) event.stopImmediatePropagation();
      return;
    } else if (!locked(target)) {
      return;
    }
    /* Tab still moves on. */
    if (type === "keydown" && event.key === "Tab") return;
    if (type === "keydown") {
      var mod = event.ctrlKey || event.metaKey || event.altKey;
      /* Ctrl/Cmd+V goes on to its paste event, which is kept below. */
      if (mod && (event.key === "v" || event.key === "V")) return;
      if (isBox(target) || redirected) {
        /* keep Ctrl/Cmd+A and Delete in order so replacing an earlier scope never glues onto it. */
        if ((event.ctrlKey || event.metaKey) && !event.altKey && (event.key === "a" || event.key === "A")) keep("\x01", target);
        else if (!mod && event.key && event.key.length === 1) keep(event.key, target);
        else if (!mod && event.key === "Enter") keep("\n", target);
        else if (!mod && event.key === "Backspace") keep("\b", target);
        else if (!mod && event.key === "Delete") keep("\x7f", target);
      }
    } else if (type === "paste" && isBox(target)) {
      var text = event.clipboardData ? event.clipboardData.getData("text") : "";
      if (text) keep(text, target);
    }
    event.preventDefault();
    event.stopPropagation();
    if (event.stopImmediatePropagation) event.stopImmediatePropagation();
    if (type === "keydown" && held.length && !reset && settled()) putBack(); /* a ready page: it goes in now */
  }
  /* Round 18 leftover): opening an estimate moves it to the top of the Saved estimates list. On a slow page
     that reorder landed while the person had the menu open again and was aiming at a row, so the click hit the row
     that had just moved there and a different estimate opened. A click on a row of that menu within PICK_SETTLE_MS of
     the rows changing is not a pick (the menu stays open; the next click picks). A change the person caused by typing
     in the box (filtering the list) does not count. Other menus are left alone. */
  (function guardShiftedPick() {
    var PICK_SETTLE_MS = 700;
    var rowsAt = 0, rows = null, keyAt = 0;
    var shown = "", reopenAt = 0; /* round 20 : the rows last drawn, and when the page reopened them */
    function savedMenuOpen() {
      var box = doc.querySelector('input[aria-label="Saved estimates"]');
      if (!box) return false;
      return box === doc.activeElement || box.getAttribute("aria-expanded") === "true";
    }
    function menuRows() {
      var opts = doc.querySelectorAll('[role="listbox"] [role="option"]');
      var out = [];
      for (var i = 0; i < opts.length; i++) out.push(String(opts[i].textContent || ""));
      return out.join("\n");
    }
    /* A browser's own MutationObserver only: the form_lock test pages stand in with a one-observer fake, and this one
       must not take the place of the script's run-state observer there. A page with no real menus needs no guard. */
    var Native = win.MutationObserver;
    var real = !!Native && /\[native code\]/.test(Function.prototype.toString.call(Native));
    if (!real) return;
    /* Round 20 : only the person's own keys count as typing. The page's own Arrow Down below must not make a
       reorder that lands right after it look like the person filtering the list. */
    doc.addEventListener("keydown", function (event) { if (event.isTrusted) keyAt = Date.now(); }, true);
    try {
      new Native(function () {
        if (!savedMenuOpen()) { rows = null; return; }
        var now = menuRows();
        if (!now) { rows = null; return; }
        if (rows !== null && now !== rows && Date.now() - keyAt > PICK_SETTLE_MS) rowsAt = Date.now();
        /* Rows the page reopened after a redraw shut the list are new under the pointer when they moved meanwhile. */
        else if (rows === null && reopenAt && Date.now() - reopenAt < 2000 && shown && now !== shown) rowsAt = Date.now();
        rows = now;
        shown = now;
      }).observe(doc.body, { childList: true, subtree: true, characterData: true });
    } catch (err) {}
    /* Round 20 , after round 19's try): one click on the Saved estimates picker leaves its list open.
       Two things shut it with no act of the person's: in Streamlit 1.66's react-aria ComboBox a press that also moves
       the focus into the box (focus on the page, e.g. right after a save) does not open it; and the run that Open
       this estimate starts lands after the press and its redraw shuts the list. On a busy machine that run lands
       seconds later, so a single check 350 ms after the press (round 19) came too early.
       So from the person's press on the shut picker the page watches the list: whenever it is shut, the box (or the
       page, after a redraw knocked the focus off the box) has the focus, and the person has done nothing since, it
       is opened the way the box itself opens from the keyboard (Arrow Down). Any press or key of the person's ends
       the watch (Escape, Tab, a pick, a click elsewhere are never undone); with the focus in another field nothing
       is opened (the real focus is read each time, not focus events, which react-aria and the app also send). The
       watch lasts OPEN_WATCH_MS, longer while the page is still running, never past OPEN_WATCH_MAX_MS. */
    var OPEN_CHECK_MS = 350, OPEN_RETRY_MS = 250, OPEN_WATCH_MS = 8000, OPEN_WATCH_MAX_MS = 30000, OPEN_TRIES = 8;
    var wantAt = 0, wantTimer = 0, sentAt = 0, sent = 0;
    function savedBox() {
      var all = doc.querySelectorAll('input[aria-label="Saved estimates"]');
      for (var i = 0; i < all.length; i++) {
        if (!(all[i].closest && all[i].closest('[data-stale="true"]'))) return all[i];
      }
      return all.length ? all[0] : null;
    }
    function listShown(box) { return box.getAttribute("aria-expanded") === "true" && !!menuRows(); }
    function onPicker(target) {
      var box = savedBox();
      if (!box || !target) return false;
      if (target === box) return true;
      var button = target.closest ? target.closest("button") : null;
      if (button && /clear/i.test(String(button.getAttribute("aria-label") || ""))) return false;
      var wrap = box.closest ? box.closest('[data-testid="stSelectbox"]') : null;
      return !!(wrap && wrap.contains && wrap.contains(target) && !(target.closest && target.closest('[role="option"]')));
    }
    function stopWatch() {
      wantAt = 0;
      if (wantTimer) { win.clearTimeout(wantTimer); wantTimer = 0; }
    }
    function watchOpen() {
      wantTimer = 0;
      if (!wantAt) return;
      var age = Date.now() - wantAt;
      if (age > OPEN_WATCH_MAX_MS || (age > OPEN_WATCH_MS && !busy())) { stopWatch(); return; }
      var box = savedBox();
      var act = doc.activeElement;
      var onPage = !act || act === doc.body || act === doc.documentElement;
      var here = typeof doc.hasFocus !== "function" || doc.hasFocus(); /* not while the window is in the back */
      if (box && here && (act === box || onPage) && age >= OPEN_CHECK_MS && !listShown(box) &&
          Date.now() - sentAt >= OPEN_RETRY_MS && sent < OPEN_TRIES) {
        sent += 1;
        sentAt = reopenAt = Date.now();
        try {
          if (act !== box) { try { box.focus({ preventScroll: true }); } catch (err) { box.focus(); } }
          var Key = win.KeyboardEvent || win.Event;
          box.dispatchEvent(new Key("keydown", { key: "ArrowDown", code: "ArrowDown", keyCode: 40, bubbles: true, cancelable: true }));
          box.dispatchEvent(new Key("keyup", { key: "ArrowDown", code: "ArrowDown", keyCode: 40, bubbles: true, cancelable: true }));
        } catch (err) {}
      }
      wantTimer = win.setTimeout(watchOpen, 50);
    }
    doc.addEventListener("pointerdown", function (event) {
      if (!event.isTrusted) return;
      stopWatch();
      var box = savedBox();
      if (!onPicker(event.target) || listShown(box)) return; /* a press on an open list is the person's to make */
      wantAt = Date.now();
      sent = 0;
      wantTimer = win.setTimeout(watchOpen, OPEN_CHECK_MS);
    }, true);
    doc.addEventListener("keydown", function (event) { if (event.isTrusted) stopWatch(); }, true);
    function hold(event) {
      var row = event.target && event.target.closest ? event.target.closest('[role="option"]') : null;
      if (!row || !savedMenuOpen() || Date.now() - rowsAt >= PICK_SETTLE_MS) return;
      event.preventDefault();
      event.stopPropagation();
      if (event.stopImmediatePropagation) event.stopImmediatePropagation();
    }
    ["pointerdown", "mousedown", "pointerup", "mouseup", "click"].forEach(function (name) {
      doc.addEventListener(name, hold, true);
    });
  })();
  ["keydown", "keypress", "keyup", "beforeinput", "input", "paste", "drop", "click", "mousedown", "submit"].forEach(
    function (name) { doc.addEventListener(name, block, true); }
  );
})();
"""


def client_script() -> str:
    import early_keys

    return (_SCRIPT.replace("__BUSY__", json.dumps(list(BUSY_STATES))).replace("__LABEL__", json.dumps(SCOPE_LABEL))
            .replace("__CARRY_KEY__", json.dumps(early_keys.CARRY_KEY))
            .replace("__HINT_ID__", json.dumps(early_keys.HINT_ID)).replace("__CSS__", json.dumps(lock_css()))
            .replace("__QUEUED_ATTR__", json.dumps(QUEUED_ATTR))
            .replace("__OPENING_ATTR__", json.dumps(OPENING_ATTR)))


NEW_ESTIMATE_COUNT = "_form_lock_new_estimate_count" # 16f: New estimate presses this session (estimator_app)
OPEN_ESTIMATE_COUNT = "_form_lock_open_estimate_count" #: Open this estimate runs this session (estimator_app)


def install() -> None:
    """Put the lock on the page. Call once per run, before the form is drawn. 16f: the marker carries the session's
 New estimate count, so the page can tell when the run of a press has arrived."""
    count = int(st.session_state.get(NEW_ESTIMATE_COUNT) or 0)
    open_count = int(st.session_state.get(OPEN_ESTIMATE_COUNT) or 0)
    st.html(
        f'<div id="trt-form-lock" hidden data-new-estimate="{count}" data-open-estimate="{open_count}"></div><style>'
        + lock_css()
        + "</style><script>"
        + client_script()
        + "</script>",
        unsafe_allow_javascript=True,
    )
