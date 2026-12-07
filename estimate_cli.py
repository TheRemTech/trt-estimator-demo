#!/usr/bin/env python3
"""The Remediation Tech — estimate CLI (n8n / email workflow)."""

from __future__ import annotations

import argparse
import json
import os
import sys

from pricing_engine import (
    create_spreadsheet,
    load_rate_card,
    pick_mode,
    run_dual_estimate,
    save_spreadsheet,
)
from shop_profiles import normalize_profile

DEFAULT_MODEL = os.environ.get("ESTIMATOR_MODEL", "Qwen3.5-9B-Q4_K_M.gguf")


def run_job_estimate(
    job: str,
    customer: str = "",
    address: str = "",
    mode: str = "formula",
    runs: int = 3,
    model: str | None = None,
) -> dict:
    """Build a labor estimate and write the spreadsheet. Does not send email."""
    text = (job or "").strip()
    if len(text) < 5:
        raise ValueError("job text too short")
    rc = load_rate_card()
    dual = run_dual_estimate(text, model or DEFAULT_MODEL, runs, rate_card=rc)
    items, total, label = pick_mode(dual, mode)
    xlsx = create_spreadsheet(customer, address, text, items, total, "ESTIMATE", rate_card=rc)
    path = save_spreadsheet(xlsx, "ESTIMATE", customer, address)
    filename = path.name
    return {
        "ok": True,
        "file_path": str(path),
        "file_name": filename,
        "mode": label,
        "total": total,
        "avg_formula": dual.formula.avg,
        "avg_index": dual.index.avg,
        "avg_blended": dual.blended,
        "runs_ok_formula": dual.formula.ok,
        "runs_ok_index": dual.index.ok,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Remediation Tech labor estimate CLI")
    parser.add_argument("--job", required=True, help="Job description text")
    parser.add_argument("--customer", default="", help="Customer name")
    parser.add_argument("--address", default="", help="Customer address")
    parser.add_argument("--mode", default="formula", choices=["blended", "formula", "index"])
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument(
        "--profile",
        default="",
        help="Shop profile: general | paint_spackle | water | full_home",
    )
    args = parser.parse_args()
    if args.profile:
        os.environ["TRT_SHOP_PROFILE"] = normalize_profile(args.profile)

    job = args.job.strip()
    if len(job) < 5:
        print(json.dumps({"ok": False, "error": "job text too short"}))
        sys.exit(1)

    try:
        print(json.dumps(run_job_estimate(
            job,
            customer=args.customer,
            address=args.address,
            mode=args.mode,
            runs=args.runs,
            model=args.model,
        )))
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        sys.exit(1)


if __name__ == "__main__":
    main()
