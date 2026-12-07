"""Shop rate-card profiles. Philly market is compare-only, not a sell profile.

Default is General (remediation_tech_rate_card_v1.1.json). KBB is merged into
General; old KBB aliases redirect here. Water and Paint/Spackle are merged into General
too, and so is Full home / renovations: one card. Switch with the
estimator Shop profile picker (writes shop_profile.json), or
TRT_SHOP_PROFILE (env wins over the file), or estimate_cli.py --profile.
Do not type Phase 1/2/3.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional

BASE_DIR = Path(__file__).resolve().parent
PROFILE_STATE_PATH = BASE_DIR / "shop_profile.json"

# Ed-locked names. UI later; ids are the switch keys.
PROFILES: dict[str, dict[str, str]] = {
    "general": {
        "id": "general",
        "label": "General",
        "file": "sample_rate_card.json",
    },
}

# KBB ⊂ General — aliases redirect; card file may remain on disk unused.
_ALIASES = {
    "general": "general",
    "default": "general",
    "kitchen_bath_basement": "general",
    "kbb": "general",
    "kitchens": "general",
    "kitchen": "general",
    "kitchens_baths_basements": "general",
    "kitchens___baths___basements": "general",
    # Paint / Spackle ⊂ General ("Okay for the 11 paint lines" at the General price) — aliases redirect.
    "paint_spackle": "general",
    "paint": "general",
    "spackle": "general",
    # Water ⊂ General (one card; General is the price) — aliases redirect; the card file stays on disk unused.
    "water": "general",
    "water_damage": "general",
    # Full home / renovations ⊂ General ("I thought we were merging full home into general and
    # using general as the base prices, then on bigger jobs I nudged it down 2-10 percent depending on how big."). Every
    # Full home alias opens General: General's rows, General's rates, General's rules. The size discount is Ed's own
    # nudge, never an engine rule. The Full home card file stays on disk unused.
    "full_home": "general",
    "full_home_systems": "general",
    "fullhome": "general",
    "phase1": "general",
    "phase_1": "general",
    "renovations": "general",
    "renovation": "general",
    "whole_home": "general",
    "wholehome": "general",
}

DEFAULT_PROFILE = "general"

# Spreadsheet Materials footers.
FOOTER_COMMODITY = (
    "Materials: Commodity / rough building materials are included "
    "(lumber, drywall, trim, fasteners, adhesives, wire, "
    "basic plumbing fittings, and similar). "
    "Paint, primer, and spackle are billed on the Paint & supplies line. "
    "Finish materials by owner: flooring, plumbing fixtures, electrical "
    "fixtures, doors, windows, vanity, tub, shower surround, tile, and similar."
)
FOOTER_PAINT = (
    "Materials: Paint, primer, and spackle are billed on the Paint & supplies "
    "line."
)
FOOTER_WATER = (
    "Materials: Mitigation / demo / dry-out supplies (poly, bags, fasteners, "
    "extraction pads, and similar commodities) are included. "
    "Equipment lines (air movers, dehumidifiers) are equipment / job cost. "
    "This is not a finish-basement commodity list."
)
FOOTER_FULL_HOME = (
    "Materials: Rough commodity allowances sit on estimate lines where noted. "
    "Close-in and Finish fixtures/tile/doors by owner unless a line includes them."
)

_FOOTERS_BY_PROFILE = {
    "general": FOOTER_COMMODITY,
    "full_home": FOOTER_FULL_HOME,
}


class ShopProfileError(ValueError):
    """Unknown profile id or missing card file."""


def normalize_profile(raw: str) -> str:
    key = (raw or DEFAULT_PROFILE).strip().lower().replace("-", "_").replace(" ", "_")
    key = key.replace("/", "_")
    while "__" in key:
        key = key.replace("__", "_")
    if key not in _ALIASES:
        known = ", ".join(PROFILES)
        raise ShopProfileError(f"Unknown shop profile {raw!r}. Use: {known}")
    return _ALIASES[key]


def _read_state() -> dict:
    """shop_profile.json, or an empty dict when the file is missing or broken.

 A broken file is not rewritten here. A later save refuses to replace it.
 """
    if not PROFILE_STATE_PATH.exists():
        return {}
    try:
        data = json.loads(PROFILE_STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_state(data: dict) -> None:
    """Save shop settings. A broken file is copied aside and left in place."""
    path = PROFILE_STATE_PATH
    payload = dict(data)
    if path.exists():
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise ShopProfileError(
                "shop_profile.json could not be read, so it was not changed."
            ) from exc
        try:
            current = json.loads(raw.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError) as exc:
            path.with_name(path.name + ".broken").write_bytes(raw)
            raise ShopProfileError(
                "shop_profile.json could not be read, so it was not changed. "
                "A copy was saved next to it."
            ) from exc
        if not isinstance(current, dict):
            path.with_name(path.name + ".broken").write_bytes(raw)
            raise ShopProfileError(
                "shop_profile.json could not be read, so it was not changed. "
                "A copy was saved next to it."
            )
        payload = dict(current)
        payload.update(data)
    text = json.dumps(payload, indent=2) + "\n"
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def shop_profile_from_file() -> str:
    """active id in shop_profile.json. Unknown id raises. Missing file → general."""
    if not PROFILE_STATE_PATH.exists():
        return DEFAULT_PROFILE
    active = str(_read_state().get("active") or DEFAULT_PROFILE)
    return normalize_profile(active)


def env_shop_profile() -> str | None:
    env = os.environ.get("TRT_SHOP_PROFILE", "").strip()
    if not env:
        return None
    return normalize_profile(env)


def shop_profile_id() -> str:
    env = env_shop_profile()
    if env:
        return env
    return shop_profile_from_file()


def set_shop_profile(raw: str) -> str:
    """Set the active id. Other shop settings in the file stay put."""
    pid = normalize_profile(raw)
    data = _read_state()
    data["active"] = pid
    _write_state(data)
    return pid


def shop_profile_label(profile: str | None = None) -> str:
    pid = normalize_profile(profile or shop_profile_id())
    return PROFILES[pid]["label"]


def shop_card_path(profile: str | None = None) -> Path:
    pid = normalize_profile(profile or shop_profile_id())
    return BASE_DIR / PROFILES[pid]["file"]


def materials_included(rc: Optional[dict]) -> bool:
    """True only if estimate_type is materials_included / all-in.

 Paint/Spackle stays labor_only. Paint $ is the Paint & supplies line.
 """
    if not rc:
        return False
    rules = rc.get("pricing_rules") or {}
    kind = str(rules.get("estimate_type") or "").lower()
    return kind in {"materials_included", "all_in", "all-in"}


def materials_footer(rc: Optional[dict]) -> str:
    rules = (rc or {}).get("pricing_rules") or {}
    custom = str(rules.get("materials_footer") or "").strip()
    if custom:
        return custom
    pid = str(rc.get("profile") or "general") if rc else "general"
    return _FOOTERS_BY_PROFILE.get(pid, FOOTER_COMMODITY)


DEFAULT_SIGNER = "Ed"
DEFAULT_BUSINESS = "The Remediation Tech"
BUILTIN_LETTERHEAD = "Built-in text"


def signer_name() -> str:
    """Name on follow-up drafts. This install signs Ed unless the file says otherwise."""
    name = " ".join(str(_read_state().get("signer_name") or "").split())
    return name or DEFAULT_SIGNER


def business_name() -> str:
    """Shop name on follow-up drafts."""
    name = " ".join(str(_read_state().get("business_name") or "").split())
    return name or DEFAULT_BUSINESS


def schedule_note(key: str, default: str) -> str:
    """One Schedule C note from shop_profile.json. A missing key keeps the default."""
    notes = _read_state().get("schedule_c_notes")
    if not isinstance(notes, dict) or key not in notes:
        return default
    value = notes.get(key)
    return "" if value is None else str(value)


def letterhead_label() -> str:
    raw = str(_read_state().get("letterhead") or "").strip()
    if not raw:
        return BUILTIN_LETTERHEAD
    return Path(raw).name


def letterhead_choices() -> list[str]:
    """Built-in text, plus letterhead pictures that sit in static/."""
    names = [BUILTIN_LETTERHEAD]
    static = BASE_DIR / "static"
    if static.is_dir():
        names.extend(sorted(path.name for path in static.glob("*letterhead*.png")))
    return names


def letterhead_path() -> Optional[Path]:
    """PNG to put on the PDF copy, or None for the built-in text header."""
    raw = str(_read_state().get("letterhead") or "").strip()
    if not raw or raw == BUILTIN_LETTERHEAD:
        return None
    name = Path(raw).name
    if name != raw or Path(name).suffix.casefold() != ".png":
        return None
    static = (BASE_DIR / "static").resolve()
    path = (static / name).resolve()
    if path.parent != static or not path.is_file():
        return None
    return path


def set_letterhead(choice: str) -> str:
    """Remember a letterhead picture. Blank or Built-in text clears it."""
    data = _read_state()
    picked = str(choice or "").strip()
    if not picked or picked == BUILTIN_LETTERHEAD:
        data["letterhead"] = ""
        _write_state(data)
        return ""
    name = Path(picked).name
    if name not in letterhead_choices():
        raise ShopProfileError("Pick a letterhead picture from the list.")
    data["letterhead"] = name
    _write_state(data)
    return name
