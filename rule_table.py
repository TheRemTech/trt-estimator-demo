"""One rule table. Engine reads this file for prices, shops, never-stack, and qty."""

from __future__ import annotations

import csv
import re
from functools import lru_cache
from pathlib import Path
from typing import Optional

BASE_DIR = Path(__file__).resolve().parent
TABLE_CANDIDATES = (
    BASE_DIR / "rule-table" / "rule-table-lines.csv",
)

SHOP_ALIASES = {
    "general": "general",
    "kbb": "general",
    "kitchen_bath_basement": "general",
    "full home": "full_home",
    "full_home": "full_home",
    "paint": "paint_spackle",
    "paint_spackle": "paint_spackle",
    "water": "water",
}

PRICE_COLS = {
    "general": "price_General",
    "kitchen_bath_basement": "price_KBB",
    "full_home": "price_FullHome",
    "paint_spackle": "price_Paint",
    "water": "price_Water",
}

HANG_AND_SET_NOTE = (
    "Cabinet installation includes fillers, panels, scribing, protection, and building logistics."
)
HANG_TIER_ASSUMED_NOTE = (
    "Cabinet hang-and-set size assumed from home size; confirmed at walkthrough."
)
PUNCH_ONLY_NOTE = "Punch-only work is not priced from the card; walkthrough required."
GAS_PERMIT_NOTE = "Gas permit not included"
EXTRA_BOX_RATE = 100.0
DUMP_PER_LOAD = 100.0
DEMO_FIRST_LOAD = 250.0
DEMO_EXTRA_LOAD = 150.0
HAUL_TRASH_PER_LOAD = 100.0  # (overrides CSV $N flat, conflict 41)
CASING_LF_PER_DOOR = 34.0
CASING_LF_PER_WINDOW = 21.0


def table_path() -> Path:
    for path in TABLE_CANDIDATES:
        if path.is_file():
            return path
    raise FileNotFoundError("rule-table-lines.csv not found in lab or TEST")


def _parse_money(text: str) -> Optional[tuple[float, float, float]]:
    raw = (text or "").replace(",", "").strip()
    if not raw or raw == "?":
        return None
    dash = re.search(
        r"\$([0-9]+(?:\.[0-9]+)?)\s*[–\-]\s*\$([0-9]+(?:\.[0-9]+)?)",
        raw,
    )
    if dash:
        lo, hi = float(dash.group(1)), float(dash.group(2))
        mid_m = re.search(r"mid\s*\$([0-9]+(?:\.[0-9]+)?)", raw, re.I)
        mid = float(mid_m.group(1)) if mid_m else round((lo + hi) / 2.0, 2)
        return lo, hi, mid
    flat = re.search(r"\$([0-9]+(?:\.[0-9]+)?)\s*(?:flat|per load)\b", raw, re.I)
    if flat:
        v = float(flat.group(1))
        return v, v, v
    only = re.search(r"^\$([0-9]+(?:\.[0-9]+)?)$", raw)
    if only:
        v = float(only.group(1))
        return v, v, v
    return None


def _shops_from_cell(cell: str) -> set[str]:
    text = (cell or "").lower()
    out: set[str] = set()
    if "all shops" in text:
        return set(PRICE_COLS)
    if "general" in text:
        out.add("general")
    if "kbb" in text:
        out.add("general")
    if "full home" in text or "full_home" in text:
        out.add("full_home")
    if "paint" in text:
        out.add("paint_spackle")
    if "water" in text:
        out.add("water")
    return out


def _norm_name(name: str) -> str:
    s = (name or "").lower().replace("—", "-").replace("–", "-")
    return re.sub(r"\s+", " ", s).strip()


@lru_cache(maxsize=1)
def load_rows() -> tuple[dict, ...]:
    path = table_path()
    rows = []
    with path.open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        for raw in reader:
            name = (raw.get("line_name") or "").strip()
            if not name:
                continue
            shops = _shops_from_cell(raw.get("shops") or "")
            prices = {}
            for shop, col in PRICE_COLS.items():
                parsed = _parse_money(raw.get(col) or "")
                if parsed:
                    prices[shop] = {"low": parsed[0], "high": parsed[1], "mid": parsed[2]}
                    shops.add(shop)
            min_qty_raw = (raw.get("min_qty") or "").strip()
            try:
                min_qty = float(min_qty_raw) if min_qty_raw else None
            except (TypeError, ValueError):
                min_qty = None
            min_total_raw = (raw.get("min_total") or "").strip().replace("$", "").replace(",", "")
            try:
                min_total = float(min_total_raw) if min_total_raw else None
            except (TypeError, ValueError):
                min_total = None
            rows.append(
                {
                    "group": (raw.get("group") or "").strip(),
                    "line_name": name,
                    "norm": _norm_name(name),
                    "shops": frozenset(shops),
                    "prices": prices,
                    "unit": (raw.get("unit") or "").strip(),
                    "fires_when": (raw.get("fires_when") or "").strip(),
                    "qty_rule": (raw.get("qty_rule") or "").strip(),
                    "never_stack_with": (raw.get("never_stack_with") or "").strip(),
                    "notes": (raw.get("notes") or "").strip(),
                    "customer_note": (raw.get("customer_note") or "").strip(),
                    "card_category": (raw.get("card_category") or "").strip(),
                    "price_summary": (raw.get("price_summary") or "").strip(),
                    "min_qty": min_qty,
                    "min_total": min_total,
                }
            )
    return tuple(rows)


def lookup(line_name: str, shop: Optional[str] = None) -> Optional[dict]:
    needle = _norm_name(line_name)
    shop_id = SHOP_ALIASES.get((shop or "").lower().replace("_", " "), shop)
    for row in load_rows():
        if row["norm"] != needle:
            continue
        if shop_id and row["prices"] and shop_id not in row["prices"] and shop_id not in row["shops"]:
            continue
        return row
    return None


def price_for(line_name: str, shop: str) -> Optional[dict]:
    row = lookup(line_name, shop)
    if not row:
        return None
    shop_id = SHOP_ALIASES.get((shop or "").lower().replace("_", " "), shop)
    return (row.get("prices") or {}).get(shop_id)


def mid_for(line_name: str, shop: str) -> Optional[float]:
    band = price_for(line_name, shop)
    if not band:
        return None
    return float(band["mid"])


def customer_note_for(line_name: str) -> str:
    """Customer-facing note only. Blank when the table has none — never falls back to internal notes."""
    row = lookup(line_name)
    if not row:
        return ""
    return str(row.get("customer_note") or "").strip()


def min_qty_for(line_name: str, shop: Optional[str] = None) -> Optional[float]:
    """Table min_qty for this line (e.g. 30 sq ft tile minimums). None when not set."""
    row = lookup(line_name, shop)
    if not row:
        return None
    return row.get("min_qty")


def min_total_for(line_name: str, shop: Optional[str] = None) -> Optional[float]:
    """Dollar floor for a line (e.g. pent roof $N). None when not set."""
    row = lookup(line_name, shop)
    if not row:
        return None
    return row.get("min_total")


# Tile min_qty=30 never applies to these — not tile-setting labor.
_MIN_QTY_EXCLUDED = frozenset(
    {
        _norm_name("Suspended 2x4 ceiling tiles + light lens"),
        _norm_name("Wet-area waterproofing membrane (labor)"),
    }
)


def _min_qty_fmt(value: float) -> object:
    return int(value) if abs(value - round(value)) < 0.001 else round(value, 2)


def apply_min_qty(rows: list[dict], shop: Optional[str] = None) -> list[dict]:
    """Floor priced qty at table min_qty; keep real quantity; total = max(sf, min) × rate.

 Idempotent. Board description is never touched here. Customer-sheet wording
 is added later in create_spreadsheet when min_qty_applied is set.
 Suspended ceiling tiles and wet-area membrane are never floored.
 Rows with price_override stay as Ed set them — never
 re-floor a line he overrode directly.
 """
    out: list[dict] = []
    for row in rows or []:
        r = dict(row or {})
        if r.get("price_override"):
            out.append(r)
            continue
        desc = str(r.get("description") or r.get("line_name") or "")
        if _norm_name(desc) in _MIN_QTY_EXCLUDED:
            out.append(r)
            continue
        min_qty = min_qty_for(desc, shop)
        if min_qty:
            try:
                qty = float(r.get("quantity") or 0)
            except (TypeError, ValueError):
                qty = 0.0
            try:
                unit_price = float(r.get("unit_price") or 0)
            except (TypeError, ValueError):
                unit_price = 0.0
            if qty > 0 and unit_price > 0:
                priced = max(qty, float(min_qty))
                r["total"] = round(priced * unit_price, 2)
                # Keep the real sf in quantity; flag only when the floor applied.
                if qty < float(min_qty):
                    r["min_qty"] = float(min_qty)
                    r["min_qty_applied"] = float(min_qty)
                else:
                    r.pop("min_qty_applied", None)
        out.append(r)
    return out
