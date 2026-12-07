"""Hide shop-note fragments on the rate card screen.

The card file keeps the full note. The editor shows the part Ed reads,
and a save puts the hidden fragments back so they are not lost.
"""

from __future__ import annotations

import re


# Fragments Ed asked to keep off the screen. The card files are not edited here.
_HIDDEN = (
    re.compile(r"Ed lock\s+\d{4}-\d{2}-\d{2}[^.\n]*\.?", re.IGNORECASE),
    re.compile(r"\[FH stage:[^\]]*\]", re.IGNORECASE),
    re.compile(r"Golden jobs that must still pass:[^.\n]*", re.IGNORECASE),
    re.compile(
        r"JOB PACKAGE\s*[—\-–]\s*do not invent[^.\n]*",
        re.IGNORECASE,
    ),
)


def hidden_fragments(text: str) -> list[str]:
    raw = str(text or "")
    found: list[str] = []
    for pattern in _HIDDEN:
        for match in pattern.finditer(raw):
            frag = " ".join(match.group(0).split())
            if frag and frag not in found:
                found.append(frag)
    return found


def visible_note(text: str) -> str:
    """Note text with the internal fragments taken out."""
    raw = str(text or "")
    cleaned = raw
    for pattern in _HIDDEN:
        cleaned = pattern.sub(" ", cleaned)
    return " ".join(cleaned.split())


def merge_note(original: str, edited_visible: str) -> str:
    """Edited words, plus any hidden fragments the card already had.

 If the visible words did not change, the original note is kept as-is.
 """
    original = str(original or "")
    visible = visible_note(edited_visible)
    if visible == visible_note(original):
        return original
    parts = [visible] if visible else []
    for frag in hidden_fragments(original):
        if frag not in parts:
            parts.append(frag)
    return " ".join(parts).strip()
