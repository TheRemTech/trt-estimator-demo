"""Turn-by-turn links for a phone. Does not write books, customers, or mileage.

A job site address wins. The customer's Address field is the fallback.
A blank or placeholder address is not a link.
"""

from __future__ import annotations

import re

from urllib.parse import quote

MAPS_PREFIX = "https://maps.apple.com/?daddr="
_MAX_LEN = 300
_SKIP = {
    "n/a",
    "na",
    "n.a",
    "n.a.",
    "none",
    "unknown",
    "tbd",
    "tba",
    "no address",
    "-",
    "--",
    "?",
    ".",
}



_JOB_SITE = re.compile(r"(?i)^job\s*site\s*:\s*(.+)$")
_PHONE_ONLY = re.compile(r"^[+()\d.\s-]{7,}$")
_SKIP_LINES = {
    "section",
    "labor",
    "materials",
    "includes",
    "excludes",
    "payments",
    "balance due",
}

def _shown(value: str) -> str:
    try:
        from pricing_engine import display_address

        return display_address(value) or value
    except Exception:
        return value


def normalize_address(value: object) -> str:
    """One line a map can use. Empty when there is nothing to navigate to.

 A Customer block sometimes stacks billing, email, and "Job site: …" in
 one field. Prefer the Job site line. Drop email and phone-only lines.
 Strip long notes after an em dash on an otherwise usable street line.
 """
    raw = str(value or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not raw:
        return ""
    job_site = ""
    parts: list[str] = []
    for line in _shown(raw).split("\n"):
        clean = " ".join(line.split())
        if not clean:
            continue
        low = clean.casefold()
        site = _JOB_SITE.match(clean)
        if site:
            job_site = " ".join(site.group(1).split())
            continue
        if "@" in clean:
            continue
        if _PHONE_ONLY.match(clean):
            continue
        if low.rstrip(":") in _SKIP_LINES:
            continue
        for sep in (" — ", " – "):
            if sep in clean:
                head, tail = clean.split(sep, 1)
                if any(ch.isdigit() for ch in head) and len(tail) > 20:
                    clean = head.strip()
                break
        parts.append(clean)
    text = job_site or " ".join(", ".join(parts).split())
    if len(text) > _MAX_LEN:
        text = text[:_MAX_LEN].rstrip(" ,")
    folded = text.casefold().strip(" .,-")
    if len(text) < 3 or folded in _SKIP:
        return ""
    return text

def chosen_address(*, site_address: object = "", customer_address: object = "") -> str:
    """Job site address when it is usable. Otherwise the customer Address field."""
    site = normalize_address(site_address)
    if site:
        return site
    return normalize_address(customer_address)


def directions_url(address: object) -> str:
    """Universal Maps link. Empty when the address is not usable.

 The Apple Maps daddr URL opens Apple Maps on iPhone.
 The address is percent-encoded. Spaces stay %20, not plus signs.
 """
    text = normalize_address(address)
    if not text:
        return ""
    return MAPS_PREFIX + quote(text, safe="")


def route_url(origin: object, destination: object) -> str:
    """Apple Maps From to To route. Empty when either end is not usable.

 Directions stays daddr-only via directions_url. Save-leg opens this
 full route so the map matches the leg that was just saved.
 """
    start = normalize_address(origin)
    end = normalize_address(destination)
    if not start or not end:
        return ""
    return (
        "https://maps.apple.com/?saddr="
        + quote(start, safe="")
        + "&daddr="
        + quote(end, safe="")
    )


def safe_route_url(value: object) -> str:
    """The stored From to To link, or empty when it is not an Apple route URL."""
    text = str(value or "").strip()
    if not text.startswith("https://maps.apple.com/?"):
        return ""
    if "saddr=" not in text or "daddr=" not in text:
        return ""
    if any(ch.isspace() for ch in text):
        return ""
    return text


def directions_for(*, site_address: object = "", customer_address: object = "") -> str:
    """Maps link for one job or customer. Empty when neither address works."""
    return directions_url(
        chosen_address(site_address=site_address, customer_address=customer_address)
    )


def safe_directions_url(value: object) -> str:
    """The stored link, or empty when it is not a maps destination."""
    text = str(value or "").strip()
    if not text.startswith(MAPS_PREFIX):
        return ""
    dest = text[len(MAPS_PREFIX):]
    if not dest or any(ch.isspace() for ch in dest):
        return ""
    return text


def directions_markdown(url: object) -> str:
    """Markdown link whose text is Directions. Empty when the URL is missing."""
    href = safe_directions_url(url)
    if not href:
        return ""
    return f"[Directions]({href})"
