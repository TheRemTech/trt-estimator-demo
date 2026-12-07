"""The Remediation Tech — estimate API for n8n / email workflow."""

from __future__ import annotations

import os
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from pricing_engine import (
    OUT_DIR,
    create_spreadsheet,
    load_rate_card,
    pick_mode,
    run_dual_estimate,
    save_spreadsheet,
)
from shop_profiles import shop_card_path, shop_profile_id, shop_profile_label

DEFAULT_MODEL = os.environ.get("ESTIMATOR_MODEL", "Qwen3.5-9B-Q4_K_M.gguf")
DEFAULT_RUNS = int(os.environ.get("ESTIMATOR_RUNS", "3"))

def _signed_in(request: Request) -> None:
    """Round 18: with named logins on, every route needs a signed-in user allowed on this app (the desk's
 cookie). This app had no sign-in check at all."""
    import app_users

    if app_users.named_mode() and not app_users.request_user(request):
        raise HTTPException(401, "Sign in required.")


def _named_app() -> dict:
    """Named logins on: every route needs the sign-in, and /docs, /redoc, /openapi.json are not served. Off (live
 today), the app is built exactly as before."""
    import app_users

    if not app_users.named_mode():
        return {}
    return {"dependencies": [Depends(_signed_in)], "docs_url": None, "redoc_url": None, "openapi_url": None}


def _may_touch(request: Request, name: str) -> None:
    """The desk's role limits: a TEST-only role (testdocs) gets TEST customers and files only. Owner and office
 (deskimator: estimates are in its scope) are not limited here. Nothing is checked with named logins off."""
    import app_users

    if app_users.named_mode() and not app_users.may_touch(name, user=app_users.request_user(request)):
        raise HTTPException(403, app_users.DENIED)


app = FastAPI(title="Remediation Tech Estimate API", version="1.1", **_named_app())


class EstimateRequest(BaseModel):
    job: str = Field(..., description="Job description text from the email body")
    customer_name: str = ""
    customer_address: str = ""
    reply_to: str = Field("", description="Your email — for logging only; n8n sends the file")
    model: str = DEFAULT_MODEL
    runs: int = Field(DEFAULT_RUNS, ge=1, le=30)
    mode: str = Field("blended", description="formula | index | blended")


@app.get("/health")
def health():
    return {
        "ok": True,
        "rate_card": shop_card_path().exists(),
        "shop_profile": shop_profile_id(),
        "shop_profile_label": shop_profile_label(),
        "out_dir": str(OUT_DIR),
        "default_model": DEFAULT_MODEL,
    }


@app.post("/estimate")
def estimate(req: EstimateRequest, request: Request):
    _may_touch(request, req.customer_name)
    job = (req.job or "").strip()
    if len(job) < 5:
        raise HTTPException(400, "job text is required")
    try:
        rc = load_rate_card()
        dual = run_dual_estimate(job, req.model, req.runs, rate_card=rc)
        items, total, label = pick_mode(dual, req.mode)
    except Exception as exc:
        raise HTTPException(502, f"Estimate failed: {exc}") from exc

    xlsx_bytes = create_spreadsheet(
        req.customer_name, req.customer_address, job, items, total, "ESTIMATE", rate_card=rc
    )
    path = save_spreadsheet(
        xlsx_bytes, "ESTIMATE", req.customer_name, req.customer_address
    )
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
        "line_items": items,
        "reply_to": req.reply_to,
    }


@app.get("/estimate/file/{file_name}")
def download_estimate(file_name: str, request: Request):
    safe = Path(file_name).name
    _may_touch(request, Path(safe).stem.split(" - ", 1)[-1])     # "Estimate - <customer>": the customer part
    path = OUT_DIR / safe
    if not path.exists():
        raise HTTPException(404, "file not found")
    return FileResponse(
        path,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=safe,
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8080)
