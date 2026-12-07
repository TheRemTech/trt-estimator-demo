"""TRT Estimator API. Bind host is 127.0.0.1, default port 8080.

Do not listen on any other host.
"""

from __future__ import annotations

import os
from datetime import date, datetime
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from pydantic import BaseModel, Field

import job_costing
import job_ops
import phone_job
import saved_estimates
from api.auth import require_app_session, require_token
from pricing_engine import (
    create_spreadsheet,
    load_rate_card,
    pick_mode,
    run_dual_estimate,
    save_spreadsheet,
)
from shop_profiles import shop_card_path, shop_profile_id

import glitchtip_report

glitchtip_report.init_if_configured()

BIND_HOST = "127.0.0.1"
BIND_PORT = 8080

def _docs_off() -> dict:
    """Round 18: FastAPI serves /docs, /redoc and /openapi.json outside the app's dependencies, so they were
 open while every route needed the token and the sign-in. With named logins on they are not served. Off, the app is
 built exactly as before."""
    import app_users

    return {"docs_url": None, "redoc_url": None, "openapi_url": None} if app_users.named_mode() else {}


app = FastAPI(
    title="TRT Estimator API",
    version="0.1.0",
    dependencies=[Depends(require_token), Depends(require_app_session)],
    **_docs_off(),
)


def _default_model() -> str:
    return os.environ.get("ESTIMATOR_MODEL", "Qwen3.5-9B-Q4_K_M.gguf")


def _default_runs() -> int:
    return int(os.environ.get("ESTIMATOR_RUNS", "3"))


class EstimateBody(BaseModel):
    job: str
    customer_name: str = ""
    customer_address: str = ""
    mode: str = "blended"
    model: str | None = None
    runs: int | None = Field(default=None, ge=1, le=30)


def _jsonable(value):
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _rows_for(job_key: str) -> list[dict]:
    key = str(job_key or "").strip()
    return [
        row
        for row in saved_estimates.list_jobs()
        if str(row.get("job_key") or "").strip() == key
    ]


def _work_dir(rows: list[dict], work: str) -> Path | None:
    picked = rows
    wanted = str(work or "").strip()
    if wanted:
        narrowed = [row for row in rows if str(row.get("work") or "").strip() == wanted]
        if narrowed:
            picked = narrowed
    if len(picked) != 1:
        return None
    xlsx = picked[0].get("xlsx")
    if not xlsx:
        return None
    return job_ops.work_folder_from_xlsx(Path(xlsx))


def _who(request: Request) -> str | None:
    """: the signed-in user of this request (None when named logins are off)."""
    import app_users

    return app_users.request_user(request) if app_users.named_mode() else None


def _job_allowed(who: str | None, *parts: object) -> None:
    """A TEST-only user (testdocs) may open TEST jobs only. 403 otherwise, with no detail."""
    import app_users

    if who is not None and not app_users.may_touch_job(*parts, user=who):
        raise HTTPException(status_code=403, detail=app_users.DENIED)


def _job_parts(rows: list[dict]) -> list:
    parts: list = []
    for row in rows:
        parts.extend([row.get("job_key"), row.get("customer_name") or row.get("name"), row.get("work")])
    return parts


@app.get("/health")
def health() -> dict:
    return {
        "ok": True,
        "shop_profile": shop_profile_id(),
        "rate_card_exists": shop_card_path().exists(),
    }


@app.get("/jobs")
def jobs(
    year: str | None = None,
    status: str = "all",
    search: str = "",
    due: bool = False,
    who: str | None = Depends(_who),
) -> list:
    rows = saved_estimates.list_jobs(
        year=year,
        status=status,
        search=search,
        due=due,
    )
    if who is not None:
        import app_users

        rows = [r for r in rows if app_users.may_touch_job(*_job_parts([r]), user=who)]
    return _jsonable(rows)


@app.get("/jobs/{job_key}")
def job(job_key: str, who: str | None = Depends(_who)) -> dict:
    rows = _rows_for(job_key)
    if not rows:
        raise HTTPException(status_code=404, detail="job not found")
    _job_allowed(who, job_key, *_job_parts(rows))
    if len(rows) == 1:
        return _jsonable(rows[0])
    return {"job_key": job_key, "matches": _jsonable(rows)}


@app.post("/estimate")
def estimate(body: EstimateBody, who: str | None = Depends(_who)) -> dict:
    _job_allowed(who, body.customer_name)
    job_text = (body.job or "").strip()
    if len(job_text) < 5:
        raise HTTPException(status_code=400, detail="job text is required")
    model = body.model or _default_model()
    runs = _default_runs() if body.runs is None else body.runs
    try:
        rc = load_rate_card()
        dual = run_dual_estimate(job_text, model, runs, rate_card=rc)
        items, total, label = pick_mode(dual, body.mode)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Estimate failed: {exc}") from exc
    xlsx_bytes = create_spreadsheet(
        body.customer_name,
        body.customer_address,
        job_text,
        items,
        total,
        "ESTIMATE",
        rate_card=rc,
    )
    path = save_spreadsheet(
        xlsx_bytes, "ESTIMATE", body.customer_name, body.customer_address
    )
    return {
        "ok": True,
        "file_path": str(path),
        "file_name": path.name,
        "mode": label,
        "total": total,
        "avg_formula": dual.formula.avg,
        "avg_index": dual.index.avg,
        "avg_blended": dual.blended,
        "runs_ok_formula": dual.formula.ok,
        "runs_ok_index": dual.index.ok,
        "line_items": items,
    }


@app.get("/jobs/{job_key}/cost")
def job_cost(
    job_key: str,
    work: str = "",
    estimate_total: float | None = Query(default=None),
    who: str | None = Depends(_who),
) -> dict:
    rows = _rows_for(job_key)
    if not rows:
        raise HTTPException(status_code=404, detail="job not found")
    _job_allowed(who, job_key, *_job_parts(rows))
    return job_costing.roll_up(
        job_key=job_key,
        work=work,
        estimate_total=estimate_total,
        work_dir=_work_dir(rows, work),
    )


class PhoneSyncBody(BaseModel):
    year: int = Field(ge=2000, le=2100)
    work: str = Field(min_length=1, max_length=80)
    items: list[dict[str, Any]] = Field(default_factory=list, max_length=30)


@app.get("/jobs/{job_key}/phone")
def phone_summary(job_key: str, year: int = Query(ge=2000, le=2100), work: str = Query(min_length=1, max_length=80),
                  who: str | None = Depends(_who)) -> dict:
    _job_allowed(who, job_key)                         # by its key only: fail closed
    try:
        return phone_job.summary(job_key, year=year, work=work)
    except phone_job.PhoneJobError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/jobs/{job_key}/phone")
def phone_sync(job_key: str, body: PhoneSyncBody, who: str | None = Depends(_who)) -> dict:
    _job_allowed(who, job_key)
    try:
        return phone_job.sync_items(
            job_key,
            year=body.year,
            work=body.work,
            items=body.items,
        )
    except phone_job.PhoneJobError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


