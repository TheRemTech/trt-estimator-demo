""" "Board may be stale" for an edit to the desk scope box.

The desk scope box sits in a Streamlit form ("job_form"), so typing in it and clicking off sends nothing to the
server: no page run, and the server's stale check (``last_estimate.inputs_differ``) never sees the edit until
Build. After a priced Build, a real word change ("... and closet", "one" -> "two") left the old board up with no
warning.

This puts the same check in the browser. The page carries the scope the board on screen was built from; a small
script compares the scope box with it, the way ``inputs_differ`` does (spaces and case ignored), on every keystroke
and when the box loses the cursor. When they differ, "Board may be stale — regenerate." shows in a slot right under
the Build button, where the board is. It goes when the text matches again, or on the next Build. With no board on
screen there is nothing to compare, and nothing shows. Desk only; no server state, no prices, no saved files.
"""

from __future__ import annotations

import json

import streamlit as st

import last_estimate

SLOT_KEY = "trt_stale_hint_slot"
HINT_ID = "trt-stale-hint"
SCOPE_LABEL = "Scope of work"

_SCRIPT = r"""
(function () {
  const BUILT = __BUILT__;                 // the scope the board on screen was built from, or null
  const MESSAGE = __MESSAGE__;
  const SLOT = __SLOT__;
  const HINT = __HINT__;
  const BOX = 'textarea[aria-label="' + __LABEL__ + '"]';
  const doc = window.parent && window.parent.document ? window.parent.document : document;
  const norm = (v) => String(v || "").split(/\s+/).filter(Boolean).join(" ").toLowerCase();
  const state = doc.__trtStale || (doc.__trtStale = {});
  state.built = BUILT;
  function clear() {
    const old = doc.getElementById(HINT);
    if (old) old.remove();
  }
  function check() {
    const box = doc.querySelector(BOX);
    if (!box || state.built === null || state.built === undefined) { clear(); return; }
    if (norm(box.value) === norm(state.built)) { clear(); return; }
    if (doc.getElementById(HINT)) return;
    const slot = doc.querySelector(".st-key-" + SLOT);
    if (!slot) return;
    const note = doc.createElement("div");
    note.id = HINT;
    note.setAttribute("role", "alert");
    note.setAttribute("data-testid", "stAlertContainer");
    note.textContent = MESSAGE;
    note.style.cssText = "background:rgba(255,193,7,0.16);color:rgb(146,108,5);border-radius:0.5rem;" +
      "padding:1rem;margin:0.25rem 0;font-size:1rem;line-height:1.6;";
    slot.appendChild(note);
  }
  state.check = check;
  if (!state.listening) {
    state.listening = true;
    const run = (event) => {
      const t = event.target;
      if (t && t.matches && t.matches(BOX)) state.check();
    };
    doc.addEventListener("input", run, true);
    doc.addEventListener("focusout", run, true);
  }
  // This run's board: check now, and once more after the page has drawn the slot.
  check();
  setTimeout(check, 300);
  setTimeout(check, 1500);
})();
"""


def js_value(value: object) -> str:
    """``value`` as a JavaScript literal that is safe inside an inline <script> ( escape fix, ET review).

 json.dumps leaves "<", ">" and "&" as they are, so a scope holding "</script>" would end the tag and the rest
 would run as page HTML. The scope is not only typed by Ed: a job's note (lead text) can fill it. These characters,
 and the U+2028 / U+2029 line separators, are written as \\u escapes; the browser reads back the same text."""
    return (json.dumps(value).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
            .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))


def client_script(built_job: str | None) -> str:
    built = " ".join(str(built_job or "").split()) if built_job is not None else None
    return (_SCRIPT.replace("__BUILT__", js_value(built)).replace("__MESSAGE__", js_value(last_estimate.STALE_BOARD_MESSAGE))
            .replace("__SLOT__", js_value(SLOT_KEY)).replace("__HINT__", js_value(HINT_ID))
            .replace("__LABEL__", js_value(SCOPE_LABEL)))


def slot() -> None:
    """The empty place under the Build button where the browser puts the note. Draw it right after the form."""
    with st.container(key=SLOT_KEY):
        st.html('<div class="trt-stale-anchor"></div>')        # an empty container is not drawn; this keeps it


def install(built_job: str | None) -> None:
    """Give the browser this run's board scope (None: no board on screen). Call after Build has run."""
    st.html('<div id="trt-stale-hint-data" hidden></div><script>' + client_script(built_job) + "</script>",
            unsafe_allow_javascript=True)
