#!/usr/bin/env python3
"""Offline sample estimate: scope text in, priced lines + total out.

Uses the formula path only (no language model). Prices come from the SAMPLE rate card.
Usage:  python demo_estimate.py "Rewire the whole house ..." [--profile full_home] [--json]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

os.environ.setdefault("JOB_READER_NO_QWEN", "1")
sys.path.insert(0, str(Path(__file__).resolve().parent))


def _num(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def estimate(job_text: str, profile: str = "full_home") -> dict:
    from labor_slices import combine_runs, run_sliced
    from pricing_copy import formula_instruction
    from pricing_engine import build_rate_summary, day_rate, estimate_sheet_notes, load_rate_card

    old = os.environ.get("TRT_SHOP_PROFILE")
    os.environ["TRT_SHOP_PROFILE"] = profile
    try:
        rc = load_rate_card(required=True, profile=profile)
        kwargs = dict(
            pricing_instruction=formula_instruction(
                day_rate(rc), paint_labor_only=profile == "paint_spackle", full_home=profile == "full_home"
            ),
            job=job_text,
            model_name="none",
            n=1,
            rate_text=build_rate_summary(rc, job=job_text),
            rate_card=rc,
            rules_profile=profile,
        )
        runs = [run_sliced(**kwargs) for _ in range(2)]
        formula, _meta = combine_runs(job_text, [(f"slice{i}", r) for i, r in enumerate(runs, 1)], rate_card=rc)
        items = list(formula.items or [])
        notes = estimate_sheet_notes(job_text, items, rc)
    finally:
        if old is None:
            os.environ.pop("TRT_SHOP_PROFILE", None)
        else:
            os.environ["TRT_SHOP_PROFILE"] = old
    total = Decimal(str(round(sum(_num(r.get("total")) for r in items), 2))).quantize(Decimal("0.01"), ROUND_HALF_UP)
    return {"profile": profile, "lines": items, "notes": notes, "total": float(total)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("job")
    ap.add_argument("--profile", default="full_home")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    out = estimate(a.job, a.profile)
    if a.json:
        print(json.dumps(out, indent=2, default=str))
    else:
        for r in out["lines"]:
            print(f"{_num(r.get('quantity')):>8g} {str(r.get('unit') or ''):<8} ${_num(r.get('unit_price')):>10,.2f}  ${_num(r.get('total')):>10,.2f}  {r.get('description')}")
        print(f"TOTAL ${out['total']:,.2f}  ({len(out['lines'])} lines)")
    return 0 if out["lines"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
