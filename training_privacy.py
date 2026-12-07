"""Training-board privacy (QS-80, T&D pass 3 on lab v65 73e27c6, Nov 23, 2026).

With the training board on (lab_training.training_board_on), every street address a screen shows is fake or masked:
desk Mileage (recent trips, route lines, review rows, Home and Stops), the phone Jobs list and the phone Mileage form,
whose From field is never prefilled with the saved Home street. Nothing on disk changes; with the board off every
function returns its input unchanged. lab_training.py is not edited (it stays pinned).

An address the training cast typed on purpose (it starts with TEST, or says Training) stays as it is. Every other
street, including lab-seed streets, is masked.
"""
from __future__ import annotations

import re
from typing import Iterable

MASK = "Address hidden (training board)"
HOME_MASK = "Home (address hidden on the training board)"

# House number + one to four words + a street type, with an optional unit, city, state and ZIP after it.
_STREET_TYPES = (
    r"st|street|ave|avenue|rd|road|ln|lane|dr|drive|cir|circle|blvd|boulevard|ct|court|way|pl|place|pike|hwy|highway|"
    r"ter|terrace|pkwy|parkway|trl|trail|row|sq|square|aly|alley|plz|plaza|walk|run|xing|crossing|loop"
)
_STREET = re.compile(
    rf"\b\d{{1,6}}[A-Za-z]?\s+(?:[NSEW]\.?\s+)?(?:[A-Za-z0-9.'-]+\s+){{0,4}}(?:{_STREET_TYPES})\b\.?"
    r"(?:\s*(?:#|apt\.?|unit|ste\.?|suite)\s*[\w-]+)?"
    r"(?:,\s*[A-Za-z .'-]{2,40})?(?:,\s*[A-Z]{2})?(?:\s+\d{5}(?:-\d{4})?)?",
    re.I,
)


def on() -> bool:
    import lab_training

    return lab_training.training_board_on()


def is_fake(value: object) -> bool:
    """A training address typed on purpose: it starts with TEST or names the training board."""
    text = " ".join(str(value or "").split())
    if not text:
        return True
    from test_paths import is_test_label

    return bool(is_test_label(text) or re.search(r"(?i)\btraining\b", text))


def address(value: object, *, home: bool = False) -> str:
    """One address field for the screen."""
    if not on():
        return str(value or "")
    text_v = " ".join(str(value or "").split())
    if not text_v or is_fake(text_v):
        return text_v
    return HOME_MASK if home else MASK


def text(value: object, known: Iterable[object] = ()) -> str:
    """Free text (a route line, a caption): each known address, then any street-looking run, is masked."""
    raw = str(value or "")
    if not on() or not raw:
        return raw
    out = raw
    for item in sorted({" ".join(str(k or "").split()) for k in known}, key=len, reverse=True):
        if len(item) >= 4 and not is_fake(item):
            out = re.sub(re.escape(item), MASK, out, flags=re.I)

    def _one(m: re.Match) -> str:
        return m.group(0) if is_fake(m.group(0)) else MASK

    return _STREET.sub(_one, out)


def home_street(value: object) -> str:
    """The saved Home street: masked on the training board."""
    return address(value, home=True)


def prefill(value: object) -> str:
    """A form field the phone fills in for you (Mileage From): blank on the training board unless it is fake."""
    text_v = " ".join(str(value or "").split())
    if not on():
        return str(value or "")
    return text_v if (text_v and is_fake(text_v)) else ""


# QS-81 (T&D pass 3, Nov 23, 2026): Today → More, Schedule C and Year-end showed full-books totals and bank / payment-app
# names with the training board on. The training board shows training data only: no company book is read for these
# screens, no account names, and invoices and miles come only from rows the training board already keeps.
BOOKS_HIDDEN_NOTE = (
    "Training board: the company books are hidden here (totals, bank and payment-app accounts). "
    "Turn the training board off and restart to see them."
)


def books_hidden_note() -> str:
    """The note to show instead of company-book figures. Blank when the training board is off."""
    return BOOKS_HIDDEN_NOTE if on() else ""
