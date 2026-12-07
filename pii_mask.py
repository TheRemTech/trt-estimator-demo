"""Mask contact details shown on a screen list (T&D / ). Reads text; never writes anything."""

from __future__ import annotations

import re

ADDRESS_MASK = "[address]"
_ANY_ADDRESS = re.compile(r"[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")


def mask_addresses(text: object) -> str:
    """Any email address in a line of text becomes [address] (the Email history rule)."""
    return _ANY_ADDRESS.sub(ADDRESS_MASK, str(text or ""))


def mask_email(value: object) -> str:
    """One address shown as its first letter and its domain: "p•••@example.com". Not an address: ''."""
    text = str(value or "").strip()
    match = re.fullmatch(r"([^@\s])[^@\s]*@([^@\s]+)", text)
    return f"{match.group(1)}•••@{match.group(2)}" if match else ""


def mask_phone(value: object) -> str:
    """A phone number shows only its last 4 digits: "•••-•••-0101". Fewer than 4 digits shows nothing usable."""
    digits = re.sub(r"\D", "", str(value or ""))
    if not digits:
        return ""
    if len(digits) < 4:
        return "•••"
    return f"•••-•••-{digits[-4:]}"
