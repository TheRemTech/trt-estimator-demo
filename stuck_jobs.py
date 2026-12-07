"""Cards that have sat in one sales stage longer than Ed's limit.

The clock starts on stage_changed_on. A missing stamp is not an alert.
Won, lost, and closed are not on this list. Nothing is emailed and no
draft is written. A sent card past its limit is the same case as the
follow-up draft that already exists.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Optional

import followups
import saved_estimates


def _today(today: Optional[date]) -> date:
    if isinstance(today, datetime):
        return today.date()
    if isinstance(today, date):
        return today
    return date.today()


def stage_age_days(rec: dict, *, today: Optional[date] = None) -> Optional[int]:
    """Days since the current stage started. None when that date was never saved."""
    raw = (rec or {}).get("stage_changed_on")
    if raw is None or not str(raw).strip():
        return None
    if isinstance(raw, datetime):
        day = raw.date()
    elif isinstance(raw, date):
        day = raw
    else:
        day = saved_estimates.parse_follow_up_on(raw)
        if day is None:
            text = str(raw).strip()[:10]
            try:
                day = date.fromisoformat(text) if text else None
            except ValueError:
                day = None
    if day is None:
        return None
    return max(0, (_today(today) - day).days)


def stuck_cards(
    records: list | None,
    *,
    today: Optional[date] = None,
    limits: dict | None = None,
) -> list[dict]:
    """Open cards at or past their limit. This does not write a file."""
    clock = _today(today)
    caps = followups.normalize_stage_limits(
        limits if limits is not None else followups.default_stage_limits()
    )
    found: list[dict] = []
    for rec in records or []:
        if not isinstance(rec, dict):
            continue
        stage = str(rec.get("stage") or "").strip().casefold()
        if stage not in saved_estimates.PIPELINE_STAGES:
            continue
        limit = caps.get(stage, "")
        if limit == "":
            continue
        age = stage_age_days(rec, today=clock)
        if age is None or age < int(limit):
            continue
        customer = " ".join(str(rec.get("customer_name") or "").split())
        job = " ".join(str(rec.get("work") or rec.get("job") or "").split())
        found.append({
            "customer": customer,
            "job": job,
            "job_key": " ".join(str(rec.get("job_key") or "").split()),
            "stage": stage,
            "days": age,
            "limit": int(limit),
            "sent_draft_exists": stage == "sent",
        })
    found.sort(key=lambda row: (-int(row["days"]), row["customer"].casefold(), row["job"].casefold()))
    return found
