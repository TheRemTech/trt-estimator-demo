"""The desk Build button's label follows the scope box (blank estimate, Ed, Nov 21, 2026, ).

Scope box with text: "Build estimate". Blank (spaces ignored): "Start blank estimate", with the note "add your own lines
and prices." under it. The scope box and the button sit in the Streamlit form "job_form", so typing never reaches the
server before a press; the label is swapped in the browser, on each keystroke, the way stale_hint shows its
note. It is only a hint: the server decides blank vs Build from the submitted scope text (custom_lines.is_blank_scope),
so a missed swap can neither send a blank press to Qwen nor turn a typed scope into a blank start.

form_lock finds the form by its scope box, not by the button's words, so it covers both labels while the page
loads. Values in the script are escaped with stale_hint.js_value. Desk only; no server state, no prices, no files.

 The note came and went as its own block, so the page grew and shrank (about
27-42 px) at the first keystroke and, near the page bottom, the button moved under the pointer. The slot now always
holds an anchor of RESERVED_HEIGHT and the note is drawn over it (position:absolute), so showing or hiding the note never
changes the page height. The label also re-syncs on a slow clock (one per page), so a Scope box the server empties (New
estimate) reads "Start blank estimate" again without a keystroke.
"""
from __future__ import annotations

import streamlit as st

import custom_lines
import stale_hint

NOTE_SLOT_KEY = "trt_blank_note_slot"
NOTE_ID = "trt-blank-note"
SCOPE_LABEL = "Scope of work"
RESERVED_HEIGHT = "1.6rem"          # one line of the note; the anchor always takes this much, note or not

_SCRIPT = r"""
(function () {
  const BUILD = __BUILD__;
  const BLANK = __BLANK__;
  const NOTE = __NOTE__;
  const SLOT = __SLOT__;
  const NOTE_ID = __NOTE_ID__;
  const BOX = 'textarea[aria-label="' + __LABEL__ + '"]';
  const doc = window.parent && window.parent.document ? window.parent.document : document;
  const blank = (v) => String(v || "").trim() === "";
  function button(box) {
    const form = box && box.closest('[data-testid="stForm"]');
    return form ? form.querySelector('[data-testid="stFormSubmitButton"] button, button[kind="primaryFormSubmit"], button') : null;
  }
  function setLabel(btn, text) {
    const holder = btn.querySelector("p") || btn;
    if (holder.textContent !== text) holder.textContent = text;
  }
  function sync() {
    const box = doc.querySelector(BOX);
    if (!box) return;
    const btn = button(box);
    const isBlank = blank(box.value);
    if (btn) setLabel(btn, isBlank ? BLANK : BUILD);
    const slot = doc.querySelector(".st-key-" + SLOT + " .trt-blank-anchor") || doc.querySelector(".st-key-" + SLOT);
    const old = doc.getElementById(NOTE_ID);
    if (!isBlank) { if (old) old.remove(); return; }
    if (old || !slot) return;
    const note = doc.createElement("div");
    note.id = NOTE_ID;
    note.textContent = NOTE;
    // drawn over the anchor's reserved space, never as a new block, so the page height never changes.
    note.style.cssText = "color:rgba(49,51,63,0.7);font-size:0.9rem;margin:0;position:absolute;top:0.1rem;left:0;" +
      "right:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;";
    slot.appendChild(note);
  }
  const state = doc.__trtBlank || (doc.__trtBlank = {});
  state.sync = sync;
  if (!state.listening) {
    state.listening = true;
    doc.addEventListener("input", (event) => {
      const t = event.target;
      if (t && t.matches && t.matches(BOX)) state.sync();
    }, true);
  }
    // the server can empty the box (New estimate) with no input event; one slow clock per page re-syncs it.
  if (!state.clock && typeof window.setInterval === "function") {
    state.clock = window.setInterval(() => state.sync(), 400);
  }
  sync();
  setTimeout(sync, 300);
  setTimeout(sync, 1500);
})();
"""


def client_script() -> str:
    v = stale_hint.js_value
    return (_SCRIPT.replace("__BUILD__", v(custom_lines.BUILD_LABEL)).replace("__BLANK__", v(custom_lines.BLANK_LABEL))
            .replace("__NOTE__", v(custom_lines.BLANK_NOTE)).replace("__SLOT__", v(NOTE_SLOT_KEY))
            .replace("__NOTE_ID__", v(NOTE_ID)).replace("__LABEL__", v(SCOPE_LABEL)))


def anchor_html() -> str:
    """The anchor keeps the note's height on every page run, so the note never moves anything when it shows."""
    return f'<div class="trt-blank-anchor" style="position:relative;height:{RESERVED_HEIGHT};"></div>'


def slot() -> None:
    """Where the note goes, right under the Build button. Draw it right after the form."""
    with st.container(key=NOTE_SLOT_KEY):
        st.html(anchor_html())


def install() -> None:
    st.html('<div id="trt-blank-button-data" hidden></div><script>' + client_script() + "</script>",
            unsafe_allow_javascript=True)
