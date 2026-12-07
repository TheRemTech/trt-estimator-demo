""": write a saved estimate's files again in place. Same file names, same quote number, same job.

Regenerate rebuilds the workbook and PDF from what the estimate already holds. Update does the same with new lines. No
new revision and no new job. The three files (xlsx,.emc.json, pdf) change together: any failure puts all three back.
"""

from __future__ import annotations

import re
from io import BytesIO
from pathlib import Path

import estimate_terms
import saved_estimates
from job_books import JobBooksError

_DATE = re.compile(r"\d{2}/\d{2}/\d{4}")


def _customer_sheet(wb):
    for ws in wb.worksheets:
        low = ws.title.casefold()
        if low != "close" and "takeoff" not in low and "shop" not in low:
            return ws
    raise JobBooksError("No customer sheet in that workbook.")


def _is_test(snap: dict) -> bool:
    from test_paths import is_test_label

    return is_test_label(snap.get("job_key"), snap.get("last_name"), snap.get("customer_name"))


def blocked_reason(xlsx) -> str:
    """Why these files must not be written over. Blank when they may be."""
    path = Path(str(xlsx or ""))
    if not path.is_file():
        return "That estimate file is gone."
    if not saved_estimates.snapshot_path(path).is_file():
        return "That estimate has no saved lines. Save it as a new estimate."
    snap = saved_estimates.read_snapshot(path)
    if str(snap.get("doc_kind") or "") == "change_order":
        return "A change order is not rewritten here. Save a new change order."
    if any(str(snap.get(key) or "").strip() for key in ("accepted_on", "accepted_how", "accepted_by")):
        return "The customer accepted this version. Save a new revision."
    invoiced = bool(str(snap.get("invoice_number") or "").strip() or snap.get("status") == "invoiced")
    if not _is_test(snap):  # every TEST save shares one folder, so a TEST invoice there may be another job's
        invoiced = invoiced or bool(saved_estimates.record_from_xlsx(path).get("has_invoice"))
    if invoiced:
        number = str(snap.get("invoice_number") or "").strip()  #: say which invoice
        return (f"This estimate has an invoice ({number}). Save a new revision." if number
                else "This estimate has an invoice. Save a new revision.")
    return ""


def next_revision(xlsx) -> int:
    """The number the next new file beside this one gets (``_v2`` is R2)."""
    import job_quote_book

    path = Path(xlsx)
    stem = re.sub(r"_v\d+$", "", path.stem)
    used = {
        job_quote_book.revision_from_filename(p.name) for p in path.parent.iterdir()
        if p.suffix == ".xlsx" and re.fullmatch(re.escape(stem) + r"(?:_v\d+)?", p.stem)
    }
    n = 2
    while n in used:
        n += 1
    return n


def saved_lines(snap: dict) -> tuple[list, object]:
    sheet = snap.get("sheet_data") if isinstance(snap.get("sheet_data"), dict) else {}
    items = list(snap.get("selected_items") or sheet.get("items_formula") or [])
    total = snap.get("selected_total")
    if total in (None, ""):
        total = sheet.get("avg_formula")
    return items, total


def printed_total(data: bytes) -> float | None:
    """The total the workbook prints (the sum of its customer lines)."""
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "check.xlsx"
        path.write_bytes(data)
        got = saved_estimates.parse_estimate_xlsx(path)
    if got.get("total") not in (None, ""):
        return round(float(got["total"]), 2)
    rows = got.get("items") or []
    return round(sum(float(r.get("total") or 0) for r in rows), 2) if rows else None


def keep_quote_date(new: bytes, old: bytes) -> bytes:
    """Print the first quote date again. Valid until counts from it."""
    from openpyxl import load_workbook

    was = _customer_sheet(load_workbook(BytesIO(old)))
    dates = [str(was[c].value or "").strip() for c in ("E5", "E6")]
    date = next((d for d in dates if _DATE.fullmatch(d)), "")
    if not date:
        return new
    wb = load_workbook(BytesIO(new))
    ws = _customer_sheet(wb)
    for coord in ("E5", "E6"):
        if _DATE.fullmatch(str(ws[coord].value or "").strip()):
            ws[coord] = date
    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def copy_shop_sheets(new: bytes, old: bytes) -> bytes:
    """Carry the old workbook's shop sheets over. Their lines did not change."""
    from copy import copy

    from openpyxl import load_workbook

    src, wb = load_workbook(BytesIO(old)), load_workbook(BytesIO(new))
    for ws in src.worksheets:
        low = ws.title.casefold()
        if not ("takeoff" in low or "shop" in low) or ws.title in wb.sheetnames:
            continue
        dst = wb.create_sheet(ws.title)
        for row in ws.iter_rows():
            for cell in row:
                got = dst.cell(cell.row, cell.column, cell.value)
                if cell.has_style:
                    got.font, got.fill, got.border = copy(cell.font), copy(cell.fill), copy(cell.border)
                    got.alignment, got.number_format = copy(cell.alignment), cell.number_format
        for key, dim in ws.column_dimensions.items():
            dst.column_dimensions[key].width = dim.width
        for merged in ws.merged_cells.ranges:
            dst.merge_cells(str(merged))
    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def replace_files(xlsx, data: bytes, write_snapshot, make_pdf) -> dict:
    """Write ``data`` over ``xlsx``, then the sidecar, then the PDF. Returns the export dict ``make_pdf`` gives.

 ``write_snapshot`` writes the sidecar (and may set the title cell). ``make_pdf`` renders the PDF. An old PDF is
 never left beside a new workbook: when the PDF cannot be made again, all three files go back.
 """
    from job_books import add_close_sheet, atomic_write_bytes, guard_real_jobs_write, mirror_to_documents, read_close_txt

    path = Path(xlsx)
    reason = blocked_reason(path)
    if reason:
        raise JobBooksError(reason)
    guard_real_jobs_write(path)
    snap = saved_estimates.read_snapshot(path)
    files = (path, saved_estimates.snapshot_path(path), path.with_suffix(".pdf"))
    before = {p: (p.read_bytes() if p.is_file() else None) for p in files}
    if _is_test(snap):
        close = {"job_key": str(snap.get("job_key") or ""), "last_name": str(snap.get("last_name") or ""),
                 "status": "open", "billed": "", "materials": "", "other": "", "remainder": ""}
    else:
        close = read_close_txt(path.parent.parent / "close.txt")
    try:
        atomic_write_bytes(path, add_close_sheet(data, close))
        write_snapshot()
        export = make_pdf()
        if before[files[2]] is not None and not export.get("pdf_path"):
            raise JobBooksError("The PDF could not be made again. Nothing was changed.")
        mirror_to_documents(path)
        if files[2].is_file():
            mirror_to_documents(files[2])
        return export
    except BaseException:
        for p, raw in before.items():
            if raw is None:
                p.unlink(missing_ok=True)
            else:
                atomic_write_bytes(p, raw)
                mirror_to_documents(p)
        raise


def refresh_snapshot_terms(xlsx, terms: str, valid_until: str) -> Path:
    """Regenerate: the sidecar says what the files print. Lines, total, status and links stay."""
    path = Path(xlsx)
    snap = saved_estimates.read_snapshot(path)
    sheet = dict(snap.get("sheet_data") or {})
    for holder in (snap, sheet):
        holder["payment_terms"], holder["valid_until"] = terms, valid_until
    snap["sheet_data"] = sheet
    snap["updated_at"] = saved_estimates._now().isoformat(timespec="seconds")
    return saved_estimates.write_snapshot(path, snap)


def terms_for(snap: dict, xlsx, total, items) -> dict:
    """Saved Valid until and the payment sentence for ``total``. A custom sentence stays."""
    saved = saved_estimates.saved_quote_terms(snap)
    saved = saved_estimates.fill_blank_terms(saved, xlsx)
    sheet = snap.get("sheet_data") if isinstance(snap.get("sheet_data"), dict) else {}
    terms = saved.get("payment_terms") or ""
    if terms:
        terms = estimate_terms.refresh_formula_terms(
            terms, total, items,
            schedule=sheet.get("payment_schedule") or None, first_percent=sheet.get("first_payment_percent") or None,
        )
    else:
        terms = estimate_terms.payment_terms_text(
            sheet.get("payment_schedule"), total, sheet.get("first_payment_percent") or None, items)
    return {"payment_terms": terms, "valid_until": saved.get("valid_until") or ""}
