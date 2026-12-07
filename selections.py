"""Allowance marks on an estimate, and the picks saved in selections.json.

Marking an allowance does not change line prices or the estimate total.
selections.json is the picked item, SKU or link, actual cost, and date.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from json_file import replace_json

CATEGORIES = (
    "tile",
    "vanity",
    "faucet",
    "counters",
    "cabinets",
    "fixtures",
    "other",
)
FILENAME = "selections.json"


def category_label(category: object) -> str:
    text = str(category or "").strip().casefold()
    if not text:
        return ""
    return text[:1].upper() + text[1:]


def normalize_allowance_rows(rows: object) -> list[dict]:
    """Keep category, line, description, and allowance dollars. Drop prices."""
    out: list[dict] = []
    if not isinstance(rows, list):
        return out
    for i, raw in enumerate(rows):
        if not isinstance(raw, dict):
            continue
        cat = str(raw.get("category") or "").strip().casefold()
        if cat not in CATEGORIES:
            continue
        try:
            amount = round(float(raw.get("amount")), 2)
        except (TypeError, ValueError):
            continue
        desc = " ".join(str(raw.get("description") or "").split())
        try:
            line_n = int(raw.get("line")) if raw.get("line") not in (None, "") else i
        except (TypeError, ValueError):
            line_n = i
        out.append(
            {
                "line": line_n,
                "description": desc,
                "category": cat,
                "amount": amount,
            }
        )
    return out


def selections_path(work_dir: Path) -> Path:
    return Path(work_dir) / FILENAME


def load_selections(work_dir: Path) -> list[dict]:
    path = selections_path(work_dir)
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = raw.get("picks") if isinstance(raw, dict) else raw
    if not isinstance(rows, list):
        return []
    return [r for r in rows if isinstance(r, dict)]


def _atomic_write(path: Path, payload: dict) -> None:
    replace_json(path, payload)


def save_picks(work_dir: Path, picks: list[dict]) -> list[dict]:
    cleaned = [p for p in picks if isinstance(p, dict)]
    _atomic_write(selections_path(work_dir), {"picks": cleaned})
    return cleaned


def add_pick(
    work_dir: Path,
    *,
    category: str,
    picked: str,
    sku: str = "",
    actual: object,
    picked_on: object = None,
) -> dict:
    cat = str(category or "").strip().casefold()
    if cat not in CATEGORIES:
        raise ValueError("Pick a category.")
    item = " ".join(str(picked or "").split())
    if not item:
        raise ValueError("Enter the picked item.")
    try:
        cost = round(float(actual), 2)
    except (TypeError, ValueError) as exc:
        raise ValueError("Actual cost must be a number.") from exc
    if isinstance(picked_on, date):
        day = picked_on
    else:
        text = str(picked_on or "").strip()[:10]
        try:
            day = date.fromisoformat(text) if text else date.today()
        except ValueError as exc:
            raise ValueError("Picked on must be YYYY-MM-DD.") from exc
    row = {
        "category": cat,
        "picked": item,
        "sku": " ".join(str(sku or "").split()),
        "actual": cost,
        "picked_on": day.isoformat(),
    }
    picks = load_selections(work_dir)
    picks.append(row)
    save_picks(work_dir, picks)
    return row


def delete_pick(work_dir: Path, index: int) -> None:
    picks = load_selections(work_dir)
    if 0 <= index < len(picks):
        picks.pop(index)
        save_picks(work_dir, picks)


def set_allowances(xlsx_path: Path, rows: object) -> dict:
    """Store allowance marks on the sidecar. Line items and the total stay put."""
    import saved_estimates

    path = Path(xlsx_path)
    snap = saved_estimates.read_snapshot(path)
    items = snap.get("selected_items")
    total = snap.get("selected_total")
    snap["allowances"] = normalize_allowance_rows(rows)
    saved_estimates.write_snapshot(path, snap)
    written = saved_estimates.read_snapshot(path)
    if written.get("selected_items") != items or written.get("selected_total") != total:
        raise RuntimeError("Allowance save changed line prices or the total.")
    return written


def _sum_allowances(rows: object) -> dict[str, float]:
    totals: dict[str, float] = {}
    for row in normalize_allowance_rows(rows):
        cat = row["category"]
        totals[cat] = round(totals.get(cat, 0.0) + float(row["amount"]), 2)
    return totals


def _sum_actuals(picks: object) -> dict[str, float]:
    totals: dict[str, float] = {}
    if not isinstance(picks, list):
        return totals
    for row in picks:
        if not isinstance(row, dict):
            continue
        cat = str(row.get("category") or "").strip().casefold()
        if cat not in CATEGORIES:
            continue
        try:
            cost = round(float(row.get("actual")), 2)
        except (TypeError, ValueError):
            continue
        totals[cat] = round(totals.get(cat, 0.0) + cost, 2)
    return totals


def summarize(allowances: object, picks: object) -> dict:
    """Allowance vs actual by category. Net is actual minus allowance.

 A category with no actual cost is not treated as zero. It stays "not picked"
 and is left out of the net.
 """
    allowed = _sum_allowances(allowances)
    actual = _sum_actuals(picks)
    names = [c for c in CATEGORIES if c in allowed or c in actual]
    rows: list[dict] = []
    net = 0.0
    net_has = False
    for cat in names:
        allowance = allowed.get(cat)
        spent = actual.get(cat)
        delta = None
        kind = "not picked"
        if allowance is not None and spent is not None:
            delta = round(spent - allowance, 2)
            net = round(net + delta, 2)
            net_has = True
            if delta > 0:
                kind = "over"
            elif delta < 0:
                kind = "credit"
            else:
                kind = "even"
        elif spent is not None and allowance is None:
            kind = "no allowance"
        rows.append(
            {
                "category": cat,
                "label": category_label(cat),
                "allowance": allowance,
                "actual": spent,
                "delta": delta,
                "kind": kind,
            }
        )
    return {"rows": rows, "net": net if net_has else None}


def overage_description(summary: dict) -> str:
    parts: list[str] = []
    for row in summary.get("rows") or []:
        delta = row.get("delta")
        if delta is None or float(delta) <= 0:
            continue
        parts.append(f"{row.get('label') or row.get('category')} ${float(delta):,.2f} over")
    if not parts:
        return "Allowance overage"
    return "Allowance overage — " + "; ".join(parts)
