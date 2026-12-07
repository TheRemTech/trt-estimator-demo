"""Materials → simple Purchase Order (v1 create + save/print only).

No inventory/receive. Saves ``PO_*.xlsx`` under the job ``estimates/`` drawer
(no new folder type). Persists a reference on the estimate ``.emc.json`` sidecar
and a thin company list at ``_SYSTEM/po-book.json`` for recent-PO listing.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from io import BytesIO
from pathlib import Path
from typing import Optional

from finance_start import finance_visible
from json_file import replace_json, with_file_lock
from job_books import (
    JobBooksError,
    LiveBooksWrite,
    books_root,
    job_folder,
    mirror_to_documents,
    versioned_xlsx_path,
)

LOCK_TIMEOUT_SEC = 15.0
FIRST_PO = 1


def _system_dir(*, root: Optional[Path] = None) -> Path:
    base = root if root is not None else books_root(require=True)
    assert base is not None
    path = Path(base) / "_SYSTEM"
    path.mkdir(parents=True, exist_ok=True)
    return path


def book_path(*, root: Optional[Path] = None) -> Path:
    return _system_dir(root=root) / "po-book.json"


def lock_path(*, root: Optional[Path] = None) -> Path:
    return _system_dir(root=root) / "po-book.lock"


def _empty_book() -> dict:
    return {"next_po": FIRST_PO, "rows": []}


def _load_unlocked(path: Path) -> dict:
    if not path.is_file():
        return _empty_book()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as exc:
        raise JobBooksError(
            f"{path.name} is corrupt and was not changed. Restore the file before saving. ({exc})"
        ) from exc
    if not isinstance(raw, dict):
        raise JobBooksError(
            f"{path.name} is corrupt and was not changed. Restore the file before saving."
        )
    next_n = raw.get("next_po", FIRST_PO)
    try:
        next_n = int(next_n)
    except (TypeError, ValueError):
        next_n = FIRST_PO
    if next_n < FIRST_PO:
        next_n = FIRST_PO
    rows = raw.get("rows") if isinstance(raw.get("rows"), list) else []
    return {"next_po": next_n, "rows": list(rows)}


def _atomic_write(path: Path, payload: dict) -> None:
    replace_json(path, payload, backup=True)


def _with_lock(root: Optional[Path], fn):
    return with_file_lock(
        lock_path(root=root),
        fn,
        timeout=LOCK_TIMEOUT_SEC,
        busy="PO book is locked by another save — try again in a moment.",
    )


def _parse_money(value: object) -> Optional[float]:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return round(float(value), 2)
    text = str(value).strip().replace("$", "").replace(",", "")
    if not text:
        return None
    try:
        return round(float(text), 2)
    except ValueError:
        return None


def vendor_for_sku(sku: str, *, catalog: dict | None = None) -> str:
    """Vendor from sku_book when present; otherwise blank (no invented vendor)."""
    code = str(sku or "").strip()
    if not code or code == "(name only)":
        return ""
    items = []
    if isinstance(catalog, dict):
        items = list(catalog.get("items") or [])
    else:
        try:
            from takeoff_engine import load_book

            book = load_book()
            items = list((book or {}).get("items") or [])
        except Exception:
            items = []
    for item in items:
        if not isinstance(item, dict):
            continue
        internet = str(item.get("internet") or item.get("internet #") or "").strip()
        item_id = str(item.get("id") or "").strip()
        if code not in {internet, item_id}:
            continue
        for key in ("vendor", "supplier", "brand"):
            val = str(item.get(key) or "").strip()
            if val:
                return val
        return ""
    return ""


def build_po_lines(selected_rows: list | None, *, default_vendor: str = "") -> list[dict]:
    """Normalize selected materials rows into PO lines (item, SKU, qty, unit, vendor)."""
    try:
        from takeoff_engine import normalize_materials_rows

        normalized = normalize_materials_rows(selected_rows)
    except Exception:
        normalized = list(selected_rows or [])
    out: list[dict] = []
    for raw in normalized:
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("name") or raw.get("item") or raw.get("description") or "").strip()
        if not name:
            continue
        sku = str(raw.get("internet #") or raw.get("sku") or "").strip()
        if sku == "(name only)":
            sku = ""
        try:
            qty = float(raw.get("qty") if raw.get("qty") not in (None, "") else 0)
        except (TypeError, ValueError):
            qty = 0.0
        if qty <= 0:
            continue
        qty_out: int | float = int(qty) if float(qty).is_integer() else round(qty, 2)
        unit = _parse_money(
            raw.get("unit_price")
            if raw.get("unit_price") not in (None, "")
            else raw.get("last known HD price")
        )
        vendor = str(raw.get("vendor") or "").strip()
        if not vendor:
            vendor = vendor_for_sku(sku) or str(default_vendor or "").strip()
        ext = round(float(qty_out) * unit, 2) if unit is not None else None
        out.append(
            {
                "item": name,
                "sku": sku,
                "qty": qty_out,
                "unit_price": unit,
                "extended": ext,
                "vendor": vendor,
                "notes": str(raw.get("notes") or "").strip(),
            }
        )
    return out


def po_totals(lines: list | None) -> dict:
    sub = 0.0
    priced = 0
    unpriced = 0
    for line in lines or []:
        ext = line.get("extended")
        if ext is None:
            unit = line.get("unit_price")
            qty = line.get("qty")
            if unit is not None and isinstance(qty, (int, float)):
                ext = round(float(qty) * float(unit), 2)
        if ext is None:
            unpriced += 1
            continue
        sub += float(ext)
        priced += 1
    return {
        "subtotal": round(sub, 2),
        "line_count": len(list(lines or [])),
        "priced_lines": priced,
        "unpriced_lines": unpriced,
    }


def create_po_xlsx(
    lines: list[dict],
    *,
    job_key: str = "",
    work: str = "",
    po_number: object = None,
    po_date: object = None,
    vendor: str = "",
    notes: str = "",
) -> bytes:
    """Build a simple Purchase Order workbook (openpyxl)."""
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font
    except ImportError as exc:
        raise JobBooksError("pip install openpyxl") from exc

    if not lines:
        raise JobBooksError("Select at least one materials line for the PO.")
    totals = po_totals(lines)
    if isinstance(po_date, datetime):
        day = po_date.date().isoformat()
    elif isinstance(po_date, date):
        day = po_date.isoformat()
    else:
        day = str(po_date or date.today().isoformat()).strip()[:10] or date.today().isoformat()
    title = f"Purchase Order #{po_number}" if po_number not in (None, "") else "Purchase Order"

    wb = Workbook()
    ws = wb.active
    ws.title = "PO"
    ws["A1"] = title
    ws["A1"].font = Font(bold=True, size=14)
    ws["A2"] = "The Remediation Tech"
    ws["A3"] = f"Date: {day}"
    ws["A4"] = f"Job: {job_key or '—'} / {work or '—'}"
    ws["A5"] = f"Vendor: {vendor or '(blank)'}"
    if notes:
        ws["A6"] = f"Notes: {notes}"

    header_row = 8
    headers = ["Item", "SKU", "Qty", "Unit price", "Extended", "Vendor", "Notes"]
    for col, h in enumerate(headers, start=1):
        cell = ws.cell(row=header_row, column=col, value=h)
        cell.font = Font(bold=True)
    row = header_row + 1
    for line in lines:
        ws.cell(row=row, column=1, value=line.get("item") or "")
        ws.cell(row=row, column=2, value=line.get("sku") or "")
        ws.cell(row=row, column=3, value=line.get("qty"))
        unit = line.get("unit_price")
        ws.cell(row=row, column=4, value=float(unit) if unit is not None else None)
        if unit is not None:
            ws.cell(row=row, column=4).number_format = '"$"#,##0.00'
        ext = line.get("extended")
        ws.cell(row=row, column=5, value=float(ext) if ext is not None else None)
        if ext is not None:
            ws.cell(row=row, column=5).number_format = '"$"#,##0.00'
        ws.cell(row=row, column=6, value=line.get("vendor") or "")
        ws.cell(row=row, column=7, value=line.get("notes") or "")
        row += 1
    row += 1
    ws.cell(row=row, column=4, value="Subtotal").font = Font(bold=True)
    total_cell = ws.cell(row=row, column=5, value=totals["subtotal"])
    total_cell.font = Font(bold=True)
    total_cell.number_format = '"$"#,##0.00'
    row += 2
    ws.cell(row=row, column=1, value="v1 create/print only — not a receive system.")
    ws["A1"].alignment = Alignment(wrap_text=False)
    for col, width in enumerate((36, 16, 8, 12, 12, 16, 24), start=1):
        ws.column_dimensions[chr(64 + col)].width = width
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _po_filename(job_key: str, work: str, po_number: int) -> str:
    from job_books import slug_part

    key = (job_key or "job").strip() or "job"
    slug = slug_part(work or "materials").lower()
    return f"PO_{key}_{slug}_{int(po_number)}.xlsx"


def create_purchase_order(
    selected_rows: list | None,
    *,
    job_key: str,
    last_name: str = "",
    year: object = None,
    work: str = "",
    vendor: str = "",
    notes: str = "",
    estimate_xlsx: object = None,
    root: Optional[Path] = None,
    po_date: object = None,
) -> dict:
    """Create PO xlsx under estimates/, ledger row, and.emc reference when possible."""
    key = str(job_key or "").strip()
    if not key:
        raise JobBooksError("Job key is required to save a purchase order.")
    work_slug = str(work or "").strip()
    if not work_slug:
        raise JobBooksError("Work folder is required to save a purchase order.")
    lines = build_po_lines(selected_rows, default_vendor=vendor)
    if not lines:
        raise JobBooksError("Select at least one materials line with qty > 0.")
    totals = po_totals(lines)
    day = (
        po_date.date().isoformat()
        if isinstance(po_date, datetime)
        else po_date.isoformat()
        if isinstance(po_date, date)
        else str(po_date or date.today().isoformat()).strip()[:10]
    )

    def _allocate() -> dict:
        path = book_path(root=root)
        book = _load_unlocked(path)
        number = int(book["next_po"])
        if number < FIRST_PO:
            number = FIRST_PO
        used = {int(r.get("number") or 0) for r in book["rows"]}
        while number in used:
            number += 1
        row = {
            "number": number,
            "date": day,
            "job_key": key,
            "work": work_slug,
            "vendor": str(vendor or "").strip(),
            "subtotal": totals["subtotal"],
            "line_count": totals["line_count"],
            "xlsx_path": "",
            "notes": str(notes or "").strip(),
            "estimate_xlsx": str(estimate_xlsx or "").strip(),
        }
        book["rows"].append(row)
        book["next_po"] = number + 1
        _atomic_write(path, book)
        return dict(row)

    ledger = _with_lock(root, _allocate)
    data = create_po_xlsx(
        lines,
        job_key=key,
        work=work_slug,
        po_number=ledger["number"],
        po_date=day,
        vendor=vendor or next((ln.get("vendor") for ln in lines if ln.get("vendor")), ""),
        notes=notes,
    )
    folder = job_folder(key, root=root, year=year, work=work_slug)
    dest = folder / "estimates"
    dest.mkdir(parents=True, exist_ok=True)
    filename = _po_filename(key, work_slug, int(ledger["number"]))
    out_path = versioned_xlsx_path(dest, filename, data, force_new=True)
    out_path.write_bytes(data)
    try:
        mirror_to_documents(out_path)
    except LiveBooksWrite:
        raise
    except Exception:
        pass

    def _update_path() -> dict:
        path = book_path(root=root)
        book = _load_unlocked(path)
        for row in book["rows"]:
            if int(row.get("number") or 0) == int(ledger["number"]):
                row["xlsx_path"] = str(out_path)
                _atomic_write(path, book)
                return dict(row)
        return dict(ledger)

    ledger = _with_lock(root, _update_path)

    # Persist on estimate.emc.json when we have one
    est = Path(str(estimate_xlsx)) if estimate_xlsx else None
    if est is not None and est.is_file():
        try:
            import saved_estimates as _se

            snap = _se.read_snapshot(est)
            refs = list(snap.get("purchase_orders") or [])
            refs.append(
                {
                    "number": ledger["number"],
                    "date": day,
                    "path": str(out_path),
                    "subtotal": totals["subtotal"],
                    "line_count": totals["line_count"],
                    "vendor": str(vendor or "").strip(),
                }
            )
            snap["purchase_orders"] = refs
            _se.write_snapshot(est, snap)
        except Exception:
            pass

    return {
        "number": ledger["number"],
        "date": day,
        "path": out_path,
        "xlsx_path": str(out_path),
        "lines": lines,
        "subtotal": totals["subtotal"],
        "line_count": totals["line_count"],
        "vendor": str(vendor or "").strip(),
        "job_key": key,
        "work": work_slug,
        "last_name": str(last_name or "").strip(),
    }


def format_subtotal(value: object) -> str:
    """Screen dollars for a purchase order.

 A missing or unreadable total is an em dash. ``float('nan')`` must not
 become ``$nan`` on Jobs or the materials list.
 """
    from money import money as to_money

    try:
        got = to_money(value)
    except Exception:
        return "—"
    if got is None or not got.is_finite():
        return "—"
    return f"${got:,.2f}"


def list_recent_pos(
    *,
    root: Optional[Path] = None,
    job_key: str = "",
    limit: int = 20,
) -> list[dict]:
    """Newest-first PO ledger rows (company book)."""
    rows = list(_load_unlocked(book_path(root=root)).get("rows") or [])
    rows = [r for r in rows if finance_visible(r.get("date"))]
    key = str(job_key or "").strip()
    if key:
        rows = [r for r in rows if str(r.get("job_key") or "").strip() == key]
    rows.sort(key=lambda r: int(r.get("number") or 0), reverse=True)
    if limit and limit > 0:
        rows = rows[: int(limit)]
    return rows


def get_row(number: int, *, root: Optional[Path] = None) -> Optional[dict]:
    n = int(number)
    for row in _load_unlocked(book_path(root=root)).get("rows") or []:
        if int(row.get("number") or 0) == n:
            return dict(row)
    return None
