"""Match the words that already mean the same thing.

Lead and lead. Estimate Sent and sent. Won and won. Lost and lost.
Complete and closed. Called, Packet dropped, walkthrough, and quoted
stay on their own side.

A stage change writes one line on the customer: date, job, old stage,
new stage. A row with no lines stays empty until the next change.
Nothing here emails anyone or opens a public page.
"""

from __future__ import annotations

from datetime import date

import customer_store
import saved_estimates

STAGE_TO_STATUS = {
    "lead": "Lead",
    "sent": "Estimate Sent",
    "won": "Won",
    "lost": "Lost",
    "closed": "Complete",
}
STATUS_TO_STAGE = {status: stage for stage, status in STAGE_TO_STATUS.items()}
_OPEN = set(saved_estimates.PIPELINE_STAGES)


def _v2() -> bool:
    import env_switch

    return env_switch.on("TRT_LEADS_V2")


def _name_for_job(rec: dict, fallback: str) -> str:
    """With the flag on, a stored customer id wins over the name. Off keeps the name."""
    if not _v2():
        return fallback
    snap = rec.get("snapshot") if isinstance(rec.get("snapshot"), dict) else {}
    cid = " ".join(str(rec.get("customer_id") or snap.get("customer_id") or "").split())
    if not cid:
        return fallback
    for row in customer_store.load_customers():
        if str(row.get("customer_id") or "") == cid:
            return row["name"]
    return fallback


def _open_jobs_for(person: str) -> list[dict]:
    cid = str((customer_store.lookup(person) or {}).get("customer_id") or "")
    found = []
    for row in saved_estimates.list_jobs():
        if row.get("stage") not in _OPEN:
            continue
        snap = row.get("snapshot") if isinstance(row.get("snapshot"), dict) else {}
        same_name = " ".join(str(row.get("customer_name") or "").split()).casefold() == person.casefold()
        same_id = bool(cid) and str(row.get("customer_id") or snap.get("customer_id") or "") == cid
        if same_id or same_name:
            found.append(row)
    return found


def after_stage_move(rec: dict, new_stage: object, *, when: date | None = None) -> dict | None:
    """Move already saved the job. Update the customer when the words match."""
    rec = rec if isinstance(rec, dict) else {}
    name = " ".join(str(rec.get("customer_name") or "").split())
    name = _name_for_job(rec, name)
    if not name or customer_store.lookup(name) is None:
        return None
    old = saved_estimates.normalize_stage(rec.get("stage"))
    new = saved_estimates.normalize_stage(new_stage)
    if not new or old == new:
        return customer_store.lookup(name)
    return _write(
        name,
        str(rec.get("job_key") or ""),
        old or "quoted",
        new,
        when,
        status=STAGE_TO_STATUS.get(new),
    )


def after_status_save(
    name: str,
    old_status: object,
    new_status: object,
    *,
    when: date | None = None,
) -> dict | None:
    """Status is already saved. Move the one open job when the words match."""
    old = " ".join(str(old_status or "").split())
    new = " ".join(str(new_status or "").split())
    if old == new:
        return None
    stage = STATUS_TO_STAGE.get(new)
    person = " ".join(str(name or "").split())
    if not stage or not person or customer_store.lookup(person) is None:
        return None
    if _v2():
        open_jobs = _open_jobs_for(person)
    else:
        open_jobs = [
            row
            for row in saved_estimates.list_jobs()
            if " ".join(str(row.get("customer_name") or "").split()).casefold() == person.casefold()
            and row.get("stage") in _OPEN
        ]
    if len(open_jobs) != 1:
        return None
    job = open_jobs[0]
    current = str(job.get("stage") or "")
    if current == stage:
        return None
    saved_estimates.set_stage(job["xlsx"], stage)
    return _write(person, str(job.get("job_key") or ""), current, stage, when, status=None)


def _write(name: str, job_key: str, old: str, new: str, when: date | None, status: str | None) -> dict:
    row = customer_store.lookup(name) or {}
    history = list(customer_store.stage_history_view(row))
    history.append({
        "date": (when or date.today()).isoformat(),
        "job": job_key,
        "old_stage": old,
        "new_stage": new,
    })
    fields: dict = {"stage_history": history}
    if status:
        fields["status"] = status
    return customer_store.update_fields(name, **fields)
