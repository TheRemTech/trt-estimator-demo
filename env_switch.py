"""Owner switches. The same words mean on for every switch.

yes, true, on, and 1 turn a switch on. Blank, 0, no, off, and
anything else leave it off. Restart the app after a change.
"""

from __future__ import annotations

import os

_ON = {"1", "true", "yes", "on"}


def on(name: str) -> bool:
    flag = os.environ.get(name, "").strip().casefold()
    return flag in _ON
