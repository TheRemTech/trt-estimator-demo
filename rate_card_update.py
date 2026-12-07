#!/usr/bin/env python3
"""Propose (do not apply) shop + Philly rate-card bumps every ~2 months.

Never writes the live JSON cards unless Ed has approved and --apply is passed.
Never emails a customer.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

def _shared_books_dir() -> Path:
    """``books/`` next to the app. Lab is two levels down; live is one."""
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidate = parent / "books" / "atomic_io.py"
        if candidate.is_file():
            return candidate.parent
    vendored = here.parent / "vendor" / "atomic_io.py"  # clean repo copy
    if vendored.is_file():
        return vendored.parent
    raise ImportError(f"books/atomic_io.py not found above {here}")


_BOOKS_DIR = _shared_books_dir()
if str(_BOOKS_DIR) not in sys.path:
    sys.path.append(str(_BOOKS_DIR))
import atomic_io

BASE = Path(__file__).resolve().parent
SHOP_PATH = BASE / "sample_rate_card.json"
PHILLY_PATH = BASE / "sample_market_card.json"
STATE_PATH = BASE / "rate_card_update_state.json"
PROPOSAL_PATH = BASE / "docs" / "RATE-CARD-PROPOSAL.md"

CYCLE_DAYS = 60
CAP_PCT = 4.0  # max bump per bucket per cycle

BUCKETS = ("labor_installs", "lumber_framing_decks", "drywall_paint", "flooring")

BUCKET_KEYWORDS = {
    "lumber_framing_decks": (
        "deck", "rail", "framing", "frame", "partition", "2x6", "pressure-treated",
        "joist", "stair", "post", "beam", "lumber",
    ),
    "drywall_paint": (
        "drywall", "sheetrock", "spackle", "skim", "paint", "prime", "tape and finish",
        "hang and finish", "caulk and fill",
    ),
    "flooring": (
        "floor", "lvp", "lvt", "laminate", "hardwood", "tile", "carpet", "vinyl sheet",
        "tread", "transition", "quarter-round", "level floor",
    ),
}


def bucket_for(item_name: str, category: str) -> str:
    text = f"{category} {item_name}".lower()
    for bucket, kws in BUCKET_KEYWORDS.items():
        if any(kw in text for kw in kws):
            return bucket
    return "labor_installs"


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


class RateCardCycleError(RuntimeError):
    """This cycle already has a last_applied marker. Pass --force to apply again."""


def save_json(path: Path, data: dict) -> None:
    atomic_io.atomic_write_text(path, json.dumps(data, indent=2) + "\n")


def _card_bak(path: Path) -> Path:
    return path.with_name(path.stem + ".bak.json")


def _backup_card(path: Path) -> Path:
    bak = _card_bak(path)
    bak.write_bytes(path.read_bytes())
    return bak


def _write_card(path: Path, data: dict) -> None:
    atomic_io.atomic_write_text(path, json.dumps(data, indent=2) + "\n")


def _restore_card(path: Path, bak: Path) -> None:
    atomic_io.atomic_write_bytes(path, bak.read_bytes())


def _applied_this_cycle(state: dict, today: date | None = None) -> bool:
    if not str(state.get("last_applied") or "").strip():
        return False
    today = today or date.today()
    try:
        nxt = date.fromisoformat(str(state.get("next_due") or ""))
    except ValueError:
        return True
    return today < nxt


def default_state() -> dict:
    return {
        "cycle_days": CYCLE_DAYS,
        "cap_pct_per_cycle": CAP_PCT,
        "last_reviewed": date.today().isoformat(),
        "next_due": (date.today() + timedelta(days=CYCLE_DAYS)).isoformat(),
        "shop_multipliers": {b: 0.5 for b in BUCKETS},
        "philly_multipliers": {b: 1.0 for b in BUCKETS},
        "last_indices": {},
        "notes": (
            "Philly tracks market %; shop takes half so it does not race the market. "
            "Grok proposes; Ed applies."
        ),
    }


def load_state() -> dict:
    if not STATE_PATH.exists():
        state = default_state()
        save_json(STATE_PATH, state)
        return state
    data = load_json(STATE_PATH)
    for key, value in default_state().items():
        data.setdefault(key, value)
    return data


def due_on(state: dict | None = None) -> date:
    state = state or load_state()
    try:
        return date.fromisoformat(state["next_due"])
    except (KeyError, ValueError):
        return date.today()


def is_due(today: date | None = None) -> bool:
    today = today or date.today()
    return today >= due_on()


def days_until_due(today: date | None = None) -> int:
    today = today or date.today()
    return (due_on() - today).days


def cap(pct: float) -> float:
    if pct < 0:
        return 0.0
    return round(min(float(pct), CAP_PCT), 2)


def iter_items(card: dict):
    for cat, rows in (card.get("categories") or {}).items():
        if not isinstance(rows, list):
            continue
        for i, row in enumerate(rows):
            if isinstance(row, dict) and row.get("item"):
                yield cat, i, row


def bump_price(value, pct: float):
    if value is None or pct == 0:
        return value
    try:
        n = float(value)
    except (TypeError, ValueError):
        return value
    out = n * (1.0 + pct / 100.0)
    if abs(out - round(out)) < 0.05 and n >= 20:
        return float(round(out))
    return round(out, 2)


def plan_card(card: dict, bucket_pct: dict[str, float], shop_scale: dict[str, float]) -> list[dict]:
    changes = []
    for cat, idx, row in iter_items(card):
        bucket = bucket_for(str(row.get("item") or ""), cat)
        raw = float(bucket_pct.get(bucket, 0) or 0)
        pct = cap(raw * float(shop_scale.get(bucket, 1.0)))
        if pct == 0:
            continue
        low = row.get("price_low", row.get("price"))
        high = row.get("price_high")
        new_low = bump_price(low, pct)
        new_high = bump_price(high, pct)
        changes.append({
            "category": cat,
            "index": idx,
            "item": row.get("item"),
            "unit": row.get("unit") or "",
            "bucket": bucket,
            "pct": pct,
            "old_low": low,
            "old_high": high,
            "new_low": new_low,
            "new_high": new_high,
        })
    return changes


def format_money(value) -> str:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return "—"
    if n >= 20 and abs(n - round(n)) < 0.05:
        return f"${n:.0f}"
    return f"${n:.2f}"


def render_proposal(
    *,
    shop_changes: list[dict],
    philly_changes: list[dict],
    shop_pct: dict[str, float],
    philly_pct: dict[str, float],
    rationale: str,
    indices: dict,
) -> str:
    state = load_state()
    lines = [
        "# Rate card proposal (not applied)",
        "",
        f"Drafted: {datetime.now().isoformat(timespec='minutes')}",
        f"Next due after apply: {CYCLE_DAYS} days from approval.",
        "",
        "Grok proposes. **Ed must say apply** before any live JSON changes.",
        "Customers are never emailed.",
        "",
        "## Indices used",
        "",
    ]
    if indices:
        for k, v in indices.items():
            lines.append(f"- **{k}:** {v}")
    else:
        lines.append("- (none recorded)")
    lines += ["", "## Bucket percents this cycle (capped at 4%)", "", "| Bucket | Philly % | Shop % (half of Philly, capped) |", "|---|---|---|"]
    for b in BUCKETS:
        lines.append(f"| {b} | {philly_pct.get(b, 0):.2f} | {shop_pct.get(b, 0):.2f} |")
    if rationale.strip():
        lines += ["", "## Why", "", rationale.strip(), ""]

    def table(title: str, rows: list[dict]) -> None:
        lines.append(f"## {title}")
        lines.append("")
        if not rows:
            lines.append("No line changes.")
            lines.append("")
            return
        lines.append("| Item | Unit | Bucket | % | Old | New |")
        lines.append("|---|---|---|---|---|---|")
        for row in rows:
            old = f"{format_money(row['old_low'])}–{format_money(row['old_high'])}"
            new = f"{format_money(row['new_low'])}–{format_money(row['new_high'])}"
            lines.append(
                f"| {row['item']} | {row['unit']} | {row['bucket']} | {row['pct']:.2f} | {old} | {new} |"
            )
        lines.append("")

    table("Shop card (`remediation_tech_rate_card_v1.1.json`)", shop_changes)
    table("Philly market card (`philly_market_rate_card.json`)", philly_changes)
    lines += [
        "## How to apply",
        "",
        "Ed: tell Grok **apply the rate card proposal**.",
        "Then Grok runs:",
        "",
        "```",
        "python rate_card_update.py apply",
        "```",
        "",
        f"State file: `{STATE_PATH.name}`. Shop scale: {state.get('shop_multipliers')}.",
        "",
    ]
    return "\n".join(lines)


def write_proposal(philly_pct: dict[str, float], rationale: str = "", indices: dict | None = None) -> Path:
    state = load_state()
    shop_scale = state.get("shop_multipliers") or {b: 0.5 for b in BUCKETS}
    philly_use = {b: cap(float(philly_pct.get(b, 0) or 0)) for b in BUCKETS}
    shop_pct = {b: cap(philly_use[b] * float(shop_scale.get(b, 0.5))) for b in BUCKETS}
    shop = load_json(SHOP_PATH)
    philly = load_json(PHILLY_PATH)
    shop_changes = plan_card(shop, philly_use, shop_scale)
    philly_changes = plan_card(philly, philly_use, {b: 1.0 for b in BUCKETS})
    text = render_proposal(
        shop_changes=shop_changes,
        philly_changes=philly_changes,
        shop_pct=shop_pct,
        philly_pct=philly_use,
        rationale=rationale,
        indices=indices or {},
    )
    PROPOSAL_PATH.parent.mkdir(parents=True, exist_ok=True)
    PROPOSAL_PATH.write_text(text, encoding="utf-8")
    state["last_indices"] = indices or state.get("last_indices") or {}
    state["last_proposal"] = datetime.now().isoformat(timespec="minutes")
    save_json(STATE_PATH, state)
    return PROPOSAL_PATH


def apply_changes(card: dict, changes: list[dict]) -> dict:
    cats = card.get("categories") or {}
    for ch in changes:
        rows = cats.get(ch["category"]) or []
        i = int(ch["index"])
        if 0 <= i < len(rows):
            if ch.get("new_low") is not None:
                rows[i]["price_low"] = ch["new_low"]
                rows[i].pop("price", None)
            if ch.get("new_high") is not None:
                rows[i]["price_high"] = ch["new_high"]
    today = date.today().isoformat()
    card["last_updated"] = today
    return card


def apply_with_pcts(
    philly_pct: dict[str, float],
    indices: dict | None = None,
    *,
    force: bool = False,
) -> None:
    state = load_state()
    if not force and _applied_this_cycle(state):
        raise RateCardCycleError(
            "Rate card already applied this cycle "
            f"(last_applied={state.get('last_applied')}). Pass --force to apply again."
        )
    shop_scale = state.get("shop_multipliers") or {b: 0.5 for b in BUCKETS}
    philly_use = {b: cap(float(philly_pct.get(b, 0) or 0)) for b in BUCKETS}
    shop = load_json(SHOP_PATH)
    philly = load_json(PHILLY_PATH)
    shop_changes = plan_card(shop, philly_use, shop_scale)
    philly_changes = plan_card(philly, philly_use, {b: 1.0 for b in BUCKETS})
    new_shop = apply_changes(shop, shop_changes)
    new_philly = apply_changes(philly, philly_changes)
    shop_bak = _backup_card(SHOP_PATH)
    _backup_card(PHILLY_PATH)
    _write_card(SHOP_PATH, new_shop)
    try:
        _write_card(PHILLY_PATH, new_philly)
    except Exception:
        _restore_card(SHOP_PATH, shop_bak)
        raise
    today = date.today()
    state["last_reviewed"] = today.isoformat()
    state["next_due"] = (today + timedelta(days=int(state.get("cycle_days") or CYCLE_DAYS))).isoformat()
    state["last_applied"] = datetime.now().isoformat(timespec="minutes")
    state["last_indices"] = indices or state.get("last_indices") or {}
    save_json(STATE_PATH, state)


def parse_pcts(args: argparse.Namespace) -> dict[str, float]:
    return {
        "labor_installs": args.philly_labor,
        "lumber_framing_decks": args.philly_lumber,
        "drywall_paint": args.philly_drywall,
        "flooring": args.philly_flooring,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Propose or apply 2-month rate-card bucket updates")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("due", help="Print due status and exit 0 if due, 1 if not")
    p_prop = sub.add_parser("propose", help="Write docs/RATE-CARD-PROPOSAL.md (does not change cards)")
    p_app = sub.add_parser("apply", help="Write live JSON cards — only after Ed approves")
    for p in (p_prop, p_app):
        p.add_argument("--philly-labor", type=float, default=0.0, help="Philly labor/installs %")
        p.add_argument("--philly-lumber", type=float, default=0.0, help="Philly lumber/framing/decks %")
        p.add_argument("--philly-drywall", type=float, default=0.0, help="Philly drywall/paint %")
        p.add_argument("--philly-flooring", type=float, default=0.0, help="Philly flooring labor %")
        p.add_argument("--rationale", default="", help="Short why-text for the proposal")
        p.add_argument("--index", action="append", default=[], help="name=value index note, repeatable")
    p_app.add_argument(
        "--force",
        action="store_true",
        help="Apply again even when last_applied is already set for this cycle",
    )
    args = parser.parse_args()
    if args.cmd == "due":
        state = load_state()
        left = days_until_due()
        print(f"next_due={state.get('next_due')} days_until={left} due={is_due()}")
        raise SystemExit(0 if is_due() else 1)
    indices = {}
    for item in args.index:
        if "=" in item:
            k, v = item.split("=", 1)
            indices[k.strip()] = v.strip()
    pcts = parse_pcts(args)
    if args.cmd == "propose":
        path = write_proposal(pcts, rationale=args.rationale, indices=indices)
        print(f"Wrote {path} (live cards unchanged)")
        return
    if args.cmd == "apply":
        apply_with_pcts(pcts, indices=indices, force=bool(getattr(args, "force", False)))
        print(f"Applied. next_due={load_state().get('next_due')}")
        return


if __name__ == "__main__":
    main()
