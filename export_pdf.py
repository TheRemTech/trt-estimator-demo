"""Customer-facing PDF export — Estimate/Invoice sheet only.

``customer_pdf(xlsx_path)`` copies the saved workbook to a scratch temp dir,
drops every non-customer sheet (Shop takeoff / Close / anything with
"takeoff" or "shop" in its name), fits it one page wide, repeats the
letterhead + column titles on every page, and shells out to a headless
LibreOffice to render a PDF next to the xlsx (same stem, including any
``_vN`` suffix).

Fit rule:
 1. Body text never below ~90% of normal (~9 pt min).
 2. Soft shrink only if it gets the job onto **1 page** within that floor;
 otherwise leave it at **page 2+ at normal size**.
 3. Never strand the total or Notes — keep the total with at least the last
 line item, and keep Notes with the total.
 4. Multi-page PDFs are allowed (no reject-multipage check).
 5. Repeat header / column titles on page 2+.

Soft-fails to ``None`` on any missing tool or conversion problem — this must
never block or fail an xlsx save.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

try:
    from openpyxl import load_workbook
    from openpyxl.styles import Alignment, Font
except ImportError:  # pragma: no cover
    load_workbook = None  # type: ignore
    Alignment = None  # type: ignore
    Font = None  # type: ignore

_DROP_SHEET_NEEDLES = ("close", "takeoff", "shop")
_CONVERT_TIMEOUT = 90
_DEFAULT_SIGNER = "Edward McCluskey"
_TOTAL_LABEL_RE = re.compile(r"^(labor\s+)?total\b", re.I)


def is_customer_hold_row(row: dict) -> bool:
    """ (Ed GO, Nov 22, 2026, 12:17 PM ET): a HOLD row ("HOLD — …", or status HOLD) at $N is a question for the
 desk, not a line for the customer. It stays on the desk board and is left out of the customer xlsx and PDF. A
 HOLD-named row that carries money is kept, so a printed total never loses a priced line."""
    r = row or {}
    desc = str(r.get("description") or "").strip()
    held = desc.upper().startswith("HOLD") or str(r.get("status") or "").strip().upper() == "HOLD"
    if not held:
        return False
    for key in ("total", "unit_price"):
        try:
            if abs(float(r.get(key) or 0)) > 0.004:
                return False
        except (TypeError, ValueError):
            return False
    return True

# Body Calibri is 10 pt in pricing_engine; floor is ~90% → 9 pt.
_BODY_PT = 10.0
_MIN_BODY_PT = 9.0
_SOFT_FONT_SCALE = _MIN_BODY_PT / _BODY_PT  # 0.9
_SOFT_ROW_SCALE = 0.55
_SOFT_BLANK_ROW_HEIGHT = 4.0
_SOFT_MARGINS = (0.35, 0.35, 0.4, 0.4)  # top, bottom, left, right


def _is_customer_sheet(name: str) -> bool:
    low = (name or "").strip().casefold()
    if low in {"estimate", "invoice"}:
        return True
    return not any(needle in low for needle in _DROP_SHEET_NEEDLES)


def _signer_text(ws) -> str:
    """Text on the row right after 'Thank you,' — varies lab/trial/live."""
    max_row = ws.max_row or 1
    for row in range(1, max_row + 1):
        value = str(ws.cell(row, 1).value or "").strip()
        if value.rstrip(",").casefold() == "thank you" and row + 1 <= max_row:
            nxt = str(ws.cell(row + 1, 1).value or "").strip()
            if nxt:
                return nxt
    return _DEFAULT_SIGNER


def _soffice_path() -> Optional[str]:
    return shutil.which("soffice") or shutil.which("libreoffice")


def _keep_customer_sheet_only(wb) -> Optional[str]:
    names = list(wb.sheetnames)
    keep = next((n for n in names if _is_customer_sheet(n)), None)
    if keep is None:
        keep = names[0] if names else None
    for name in names:
        if name != keep:
            del wb[name]
    return keep


def _description_header_row(ws) -> Optional[int]:
    max_row = ws.max_row or 1
    for row in range(1, max_row + 1):
        if str(ws.cell(row, 1).value or "").strip().casefold() == "description":
            return row
    return None


def _set_fit_to_page(ws, *, fit_to_height: int) -> None:
    # ``ws.page_setup.fitToPage`` proxies through ``page_setup._parent``,
    # which openpyxl leaves unset on worksheets loaded from an existing
    # file — set the underlying sheetPr flag directly instead.
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = fit_to_height


def _set_print_titles(ws) -> None:
    """Repeat letterhead through the Description column header on page 2+."""
    desc = _description_header_row(ws)
    if desc is None:
        return
    ws.print_title_rows = f"1:{desc}"


def _sheet_has_notes_block(ws) -> bool:
    max_row = ws.max_row or 1
    for row in range(1, max_row + 1):
        if str(ws.cell(row, 1).value or "").strip().casefold() == "notes":
            return True
    return False


def _labor_total_row(ws) -> Optional[int]:
    """Row of the Labor total / Total footer — not the column-header 'Total'."""
    max_row = ws.max_row or 1
    desc_row = _description_header_row(ws)
    for row in range(1, max_row + 1):
        if desc_row is not None and row <= desc_row:
            continue
        for col in range(1, 6):
            label = str(ws.cell(row, col).value or "").strip()
            if _TOTAL_LABEL_RE.match(label):
                return row
    return None


def _apply_soft_shrink(ws) -> None:
    """Tighten layout within the readable floor (body never below ~9 pt).

 Does **not** use ``fitToHeight=1`` (that can shrink past the floor).
 Soft densify: scale body fonts to the 9 pt floor, collapse blank spacer
 rows between line items, compress line-item row heights, slightly tighter
 margins. Job / Materials / Notes paragraph rows keep their wrap height so
 text is not clipped.
 """
    if Font is None:  # pragma: no cover
        return
    top, bottom, left, right = _SOFT_MARGINS
    ws.page_margins.top = top
    ws.page_margins.bottom = bottom
    ws.page_margins.left = left
    ws.page_margins.right = right
    for row in ws.iter_rows():
        for cell in row:
            font = cell.font
            if not font or not font.size:
                continue
            size = float(font.size)
            if size < _MIN_BODY_PT:
                continue
            new_size = max(_MIN_BODY_PT, round(size * _SOFT_FONT_SCALE, 2))
            if new_size == size:
                continue
            cell.font = Font(
                name=font.name,
                size=new_size,
                bold=font.bold,
                italic=font.italic,
                color=font.color,
                underline=font.underline,
                strike=font.strike,
                vertAlign=font.vertAlign,
            )
    desc_row = _description_header_row(ws)
    total_row = _labor_total_row(ws)
    max_row = ws.max_row or 1
    for r in range(1, max_row + 1):
        dim = ws.row_dimensions[r]
        vals = [ws.cell(r, c).value for c in range(1, 6)]
        blank = all(v is None or str(v).strip() == "" for v in vals)
        in_line_table = (
            desc_row is not None
            and total_row is not None
            and desc_row < r < total_row
        )
        if blank and in_line_table:
            dim.height = _SOFT_BLANK_ROW_HEIGHT
        elif blank:
            dim.height = 6.0
        elif dim.height and in_line_table:
            dim.height = max(12.0, float(dim.height) * _SOFT_ROW_SCALE)


def _line_item_rows(ws) -> list[tuple[str, Optional[float]]]:
    """(description, total) for each priced line under the Description header."""
    rows: list[tuple[str, Optional[float]]] = []
    max_row = ws.max_row or 1
    in_table = False
    for row in range(1, max_row + 1):
        a = str(ws.cell(row, 1).value or "").strip()
        if not in_table:
            if a.casefold() == "description":
                in_table = True
            continue
        if not a:
            continue
        if _TOTAL_LABEL_RE.match(a) or a.casefold().startswith("materials"):
            break
        if a.casefold() in {"thank you", "thank you,", "accepted by", "signature"}:
            break
        total = None
        for col in (5, 4):
            v = ws.cell(row, col).value
            if isinstance(v, (int, float)):
                total = float(v)
                break
        rows.append((a, total))
    return rows


def _labor_total_amount(ws) -> Optional[float]:
    """Grand labor total from the sheet (Labor total / Total row)."""
    max_row = ws.max_row or 1
    for row in range(1, max_row + 1):
        for col in range(1, 6):
            label = str(ws.cell(row, col).value or "").strip()
            if not _TOTAL_LABEL_RE.match(label):
                continue
            for c in range(col + 1, 7):
                v = ws.cell(row, c).value
                if isinstance(v, (int, float)):
                    return float(v)
    items = _line_item_rows(ws)
    if items and items[-1][1] is not None:
        return round(sum(t for _, t in items if t is not None), 2)
    return None


def _line_texts_and_totals(ws) -> tuple[list[str], list[str]]:
    """Every non-blank column-A text, and money strings that must survive."""
    texts: list[str] = []
    totals: list[str] = []
    max_row = ws.max_row or 1
    for row in range(1, max_row + 1):
        a = ws.cell(row, 1).value
        if a is not None and str(a).strip():
            texts.append(str(a).strip())
        for col in (4, 5):
            v = ws.cell(row, col).value
            if isinstance(v, (int, float)):
                totals.append(f"${float(v):,.2f}")
    labor = _labor_total_amount(ws)
    if labor is not None:
        money = f"${labor:,.2f}"
        if money not in totals:
            totals.append(money)
    return texts, totals


def _convert_to_pdf(xlsx_path: Path, out_dir: Path, profile_dir: Path) -> Optional[Path]:
    soffice = _soffice_path()
    if not soffice:
        return None
    profile_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        soffice,
        f"-env:UserInstallation=file://{profile_dir}",
        "--headless",
        "--convert-to",
        "pdf",
        "--outdir",
        str(out_dir),
        str(xlsx_path),
    ]
    try:
        subprocess.run(
            cmd,
            check=True,
            timeout=_CONVERT_TIMEOUT,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
        return None
    pdf_path = out_dir / (xlsx_path.stem + ".pdf")
    return pdf_path if pdf_path.is_file() else None


def _pdf_page_count(pdf_path: Path) -> Optional[int]:
    pdfinfo = shutil.which("pdfinfo")
    if not pdfinfo:
        return None
    try:
        out = subprocess.run(
            [pdfinfo, str(pdf_path)],
            check=True,
            timeout=30,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ).stdout
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
        return None
    for line in out.splitlines():
        if line.lower().startswith("pages:"):
            try:
                return int(line.split(":", 1)[1].strip())
            except ValueError:
                return None
    return None


def _pdf_page_text(pdf_path: Path, page: Optional[int] = None) -> Optional[str]:
    pdftotext = shutil.which("pdftotext")
    if not pdftotext:
        return None
    cmd = [pdftotext, "-layout"]
    if page is not None:
        cmd += ["-f", str(page), "-l", str(page)]
    cmd += [str(pdf_path), "-"]
    try:
        out = subprocess.run(
            cmd,
            check=True,
            timeout=30,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ).stdout
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
        return None
    return out


def _norm(text: str) -> str:
    return " ".join((text or "").split()).casefold()


def _money_forms(value: str) -> list[str]:
    """: the usual ways one dollar amount is printed. A negative amount from the sheet ("$-600.00", as
 _line_texts_and_totals writes it) shows in a PDF as "-$N" (LibreOffice), "($N)" (accounting) or with a
 Unicode minus. A positive amount is only itself, so a dropped sign still fails the check."""
    text = str(value or "").strip()
    for sign in ("$-", "-$", "$\u2212", "\u2212$"):
        if text.startswith(sign):
            digits = text[len(sign):]
            return [f"$-{digits}", f"-${digits}", f"(${digits})", f"\u2212${digits}", f"$\u2212{digits}"]
    return [text]


def _money_in_pdf(value: str, norm: str) -> bool:
    return any(_norm(form) in norm for form in _money_forms(value))


def _text_in_pdf(value: str, norm: str) -> bool:
    """True when the line shows up whole, as its first 40 characters, or word by word.

 A wrapped description is not one contiguous string once another column's
 text lands between the words. That must not fail the fit check.
 """
    n = _norm(value)
    if not n:
        return True
    if n in norm:
        return True
    head = n[:40].strip()
    if len(head) >= 8 and head in norm:
        return True
    words = [w for w in n.split() if len(w) > 2]
    return bool(words) and all(w in norm for w in words)


def _replace_pdf(src: Path, dest: Path) -> None:
    """Publish a rendered PDF. The previous file stays until the new one is complete."""
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.tmp")
    shutil.copyfile(src, tmp)
    os.replace(tmp, dest)


def _page_has(text: Optional[str], needle: str) -> bool:
    if text is None or not needle:
        return False
    return _norm(needle) in _norm(text)


def _total_on_same_page_as_last_line(
    pdf_path: Path,
    last_line_desc: str,
    labor_total: Optional[float],
) -> bool:
    """True when last line description and Labor total share one PDF page."""
    pages = _pdf_page_count(pdf_path)
    if pages is None:
        return True
    if pages <= 1:
        return True
    if not last_line_desc:
        return False
    money = f"${labor_total:,.2f}" if labor_total is not None else ""
    money_plain = f"{labor_total:,.2f}" if labor_total is not None else ""
    for page in range(1, pages + 1):
        page_text = _pdf_page_text(pdf_path, page=page)
        if not _page_has(page_text, last_line_desc):
            continue
        if labor_total is None:
            return _page_has(page_text, "labor total") or _page_has(page_text, "total")
        if _page_has(page_text, money) or _page_has(page_text, money_plain):
            return True
        return False
    return False


def _notes_on_same_page_as_total(
    pdf_path: Path,
    labor_total: Optional[float],
    *,
    has_notes: bool,
) -> bool:
    """True when a Notes block (if any) shares a page with the labor total."""
    if not has_notes:
        return True
    pages = _pdf_page_count(pdf_path)
    if pages is None or pages <= 1:
        return True
    money = f"${labor_total:,.2f}" if labor_total is not None else ""
    money_plain = f"{labor_total:,.2f}" if labor_total is not None else ""
    for page in range(1, pages + 1):
        page_text = _pdf_page_text(pdf_path, page=page)
        if not _page_has(page_text, "Notes"):
            continue
        if labor_total is None:
            return _page_has(page_text, "labor total") or _page_has(page_text, "total")
        if _page_has(page_text, money) or _page_has(page_text, money_plain):
            return True
        return False
    # Notes heading not found in the PDF → treat as clipped.
    return False


def _headers_repeat_on_later_pages(pdf_path: Path) -> bool:
    """When multipage, every page must carry Description + a column title."""
    pages = _pdf_page_count(pdf_path)
    if pages is None or pages <= 1:
        return True
    for page in range(1, pages + 1):
        page_text = _pdf_page_text(pdf_path, page=page)
        if not _page_has(page_text, "Description"):
            return False
        if not (
            _page_has(page_text, "Quantity")
            or _page_has(page_text, "Unit Price")
            or _page_has(page_text, "Total")
        ):
            return False
    return True


def _fit_check_ok(
    pdf_path: Path,
    texts: list[str],
    totals: list[str],
    signer: str,
    *,
    last_line_desc: str = "",
    labor_total: Optional[float] = None,
    has_notes: bool = False,
) -> bool:
    full_text = _pdf_page_text(pdf_path)
    if full_text is None:
        # pdftotext missing — do not block the PDF on a check we cannot run.
        return True
    norm = _norm(full_text)
    for value in texts:
        if not _text_in_pdf(value, norm):
            return False
    for value in totals:
        if not _money_in_pdf(value, norm):          #: "-$N" is "$-600.00"
            return False
    if signer and _norm(signer) not in norm:
        return False
    if not _total_on_same_page_as_last_line(pdf_path, last_line_desc, labor_total):
        return False
    if not _notes_on_same_page_as_total(pdf_path, labor_total, has_notes=has_notes):
        return False
    if not _headers_repeat_on_later_pages(pdf_path):
        return False
    return True


_SIG_LABELS = ("Accepted by", "Date", "Signature")


def _allowances_from_sidecar(xlsx_path: Path) -> list:
    """Allowance marks on the sidecar. Missing file means none."""
    side = Path(xlsx_path).with_suffix(".emc.json")
    if not side.is_file():
        return []
    try:
        import json

        data = json.loads(side.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = data.get("allowances") if isinstance(data, dict) else None
    return [r for r in rows or [] if isinstance(r, dict)]


def _allowance_line(row: dict) -> str:
    cat = str(row.get("category") or "").strip()
    label = cat[:1].upper() + cat[1:] if cat else "Allowance"
    desc = " ".join(str(row.get("description") or "").split())
    try:
        amount = float(row.get("amount"))
        money = f"${amount:,.2f}"
    except (TypeError, ValueError):
        return ""
    if desc:
        return f"{label} — {desc} — {money} allowance"
    return f"{label} — {money} allowance"


def _add_allowances_block(ws, allowances: list, *, page_break_before: bool = False) -> int:
    """Optional Allowances block under the total. 10 pt. Does not edit line prices."""
    if Font is None:  # pragma: no cover
        return 0
    start = (ws.max_row or 1) + 2
    body = Font(name="Calibri", size=_BODY_PT)
    title_font = Font(name="Calibri", size=_BODY_PT, bold=True)
    wrap = Alignment(wrap_text=True, vertical="center") if Alignment is not None else None

    def _put(row: int, text: str, *, bold: bool = False) -> None:
        cell = ws.cell(row, 1, text)
        cell.font = title_font if bold else body
        if wrap is not None:
            cell.alignment = wrap
        lines = max(1, (len(text) + 69) // 70)
        ws.row_dimensions[row].height = float(18 * lines)

    _put(start, "Allowances", bold=True)
    lines = [_allowance_line(r) for r in (allowances or [])]
    lines = [text for text in lines if text]
    if not lines:
        _put(start + 1, "No allowances on this estimate.")
        last = start + 1
    else:
        for offset, text in enumerate(lines, start=1):
            _put(start + offset, text)
        last = start + len(lines)
        _put(
            last + 1,
            "Allowance amounts do not change the line prices or the total above.",
        )
        last += 1
    if page_break_before and start > 1:
        from openpyxl.worksheet.pagebreak import Break

        ws.row_breaks.append(Break(id=start - 1))
    return last


def _add_signature_block(ws, *, page_break_before: bool = False) -> int:
    """Optional acceptance lines. 10 pt (never under the 9 pt floor). One block."""
    if Font is None:  # pragma: no cover
        return 0
    start = (ws.max_row or 1) + 2
    font = Font(name="Calibri", size=_BODY_PT)
    for offset, label in enumerate(_SIG_LABELS):
        row = start + offset
        cell = ws.cell(row, 1, label)
        cell.font = font
        ws.row_dimensions[row].height = 18
    if page_break_before and start > 1:
        from openpyxl.worksheet.pagebreak import Break

        ws.row_breaks.append(Break(id=start - 1))
    return start


def _signature_block_one_page(pdf_path: Path) -> bool:
    """Accepted by, Date, and Signature share a single page."""
    pages = _pdf_page_count(pdf_path)
    if pages is None:
        return True
    for page in range(1, pages + 1):
        text = _pdf_page_text(pdf_path, page=page) or ""
        if all(label in text for label in _SIG_LABELS):
            return True
    return False


def _min_body_font_pt(ws) -> float:
    sizes = []
    for row in ws.iter_rows():
        for cell in row:
            font = cell.font
            if font is not None and font.size:
                sizes.append(float(font.size))
    return min(sizes) if sizes else _BODY_PT


def _apply_shop_letterhead(ws) -> None:
    """Put the shop picture on the PDF copy. The saved spreadsheet is not changed.

 Built-in text leaves the sheet alone, so a default PDF stays the same.
 """
    try:
        from shop_profiles import letterhead_path
    except Exception:
        return
    path = letterhead_path()
    if path is None:
        return
    try:
        from openpyxl.drawing.image import Image as XLImage
    except ImportError:
        return
    for addr in ("A1", "A2", "A3"):
        cell = ws[addr]
        if cell.value:
            cell.value = None
    images = getattr(ws, "_images", None)
    if images is not None:
        images[:] = []
    img = XLImage(str(path))
    img.width = 640
    img.height = 128
    ws.add_image(img, "A1")


def _prepare_and_convert(
    xlsx_path: Path,
    tmp_dir: Path,
    *,
    soft_shrink: bool,
    out_name: str,
    signature_block: bool = False,
    signature_page_break: bool = False,
    allowances_block: bool = False,
    allowances: Optional[list] = None,
    allowances_page_break: bool = False,
) -> tuple[Optional[Path], list[str], list[str], str, str, Optional[float], bool]:
    """Load → customer sheet → titles → optional soft shrink → PDF."""
    empty: tuple[Optional[Path], list[str], list[str], str, str, Optional[float], bool] = (
        None,
        [],
        [],
        "",
        "",
        None,
        False,
    )
    if load_workbook is None:
        return empty
    wb = load_workbook(xlsx_path)
    keep = _keep_customer_sheet_only(wb)
    if keep is None:
        return empty
    ws = wb[keep]
    if allowances_block:
        _add_allowances_block(
            ws,
            allowances or [],
            page_break_before=allowances_page_break,
        )
    if signature_block:
        _add_signature_block(ws, page_break_before=signature_page_break)
    _set_fit_to_page(ws, fit_to_height=0)
    _set_print_titles(ws)
    if soft_shrink:
        _apply_soft_shrink(ws)
    _apply_shop_letterhead(ws)
    texts, totals = _line_texts_and_totals(ws)
    signer = _signer_text(ws)
    items = _line_item_rows(ws)
    last_line_desc = items[-1][0] if items else ""
    labor_total = _labor_total_amount(ws)
    has_notes = _sheet_has_notes_block(ws)
    src_path = tmp_dir / out_name
    wb.save(src_path)
    out_dir = tmp_dir / f"out_{out_name}"
    profile_dir = tmp_dir / f"profile_{out_name}"
    pdf_path = _convert_to_pdf(src_path, out_dir, profile_dir)
    return pdf_path, texts, totals, signer, last_line_desc, labor_total, has_notes


_LAST_SKIP = ""


def last_skip_reason() -> str:
    """: why the last customer_pdf call made no PDF: "no_soffice", "convert_failed", "fit_check" (LibreOffice
 made a PDF but the fit check refused it), "no_file" or "error". Blank when it made one."""
    return _LAST_SKIP


def customer_pdf(
    xlsx_path,
    *,
    signature_block: bool = False,
    allowances_block: bool = False,
    allowances: Optional[list] = None,
) -> Optional[Path]:
    """Render the Estimate/Invoice sheet of ``xlsx_path`` to a sibling PDF.

 Prefer 1 page at normal size; soft-shrink within the 9 pt floor only when
 that yields a single page. Otherwise keep multipage at normal size.
 The Allowances block is off unless this export asks for it. Off leaves
 the sheet as it was. Returns the PDF path, or None on soft failure.
 Never raises.
 """
    global _LAST_SKIP
    _LAST_SKIP = "error"
    final_pdf: Optional[Path] = None
    try:
        xlsx_path = Path(xlsx_path)
        if load_workbook is None or not xlsx_path.is_file():
            _LAST_SKIP = "no_file"
            return None
        if _soffice_path() is None:
            _LAST_SKIP = "no_soffice"
            return None
        _LAST_SKIP = ""
        if allowances_block and allowances is None:
            allowances = _allowances_from_sidecar(xlsx_path)
        final_pdf = xlsx_path.with_suffix(".pdf")
        with tempfile.TemporaryDirectory(prefix="export_pdf_") as tmp:
            tmp_dir = Path(tmp)
            normal = _prepare_and_convert(
                xlsx_path,
                tmp_dir,
                soft_shrink=False,
                out_name="normal.xlsx",
                signature_block=signature_block,
                allowances_block=allowances_block,
                allowances=allowances,
            )
            pdf_normal, texts, totals, signer, last_line, labor, has_notes = normal
            if pdf_normal is None:
                _LAST_SKIP = "convert_failed"
                return None
            allow_break = False
            if allowances_block and not _total_on_same_page_as_last_line(
                pdf_normal, last_line, labor
            ):
                moved_a = _prepare_and_convert(
                    xlsx_path,
                    tmp_dir,
                    soft_shrink=False,
                    out_name="allowbreak.xlsx",
                    signature_block=signature_block,
                    allowances_block=True,
                    allowances=allowances,
                    allowances_page_break=True,
                )
                if moved_a[0] is not None and _total_on_same_page_as_last_line(
                    moved_a[0], moved_a[4], moved_a[5]
                ):
                    pdf_normal, texts, totals, signer, last_line, labor, has_notes = moved_a
                    allow_break = True
            sig_break = False
            if signature_block and not _signature_block_one_page(pdf_normal):
                moved = _prepare_and_convert(
                    xlsx_path,
                    tmp_dir,
                    soft_shrink=False,
                    out_name="sigbreak.xlsx",
                    signature_block=True,
                    signature_page_break=True,
                    allowances_block=allowances_block,
                    allowances=allowances,
                    allowances_page_break=allow_break,
                )
                pdf_moved = moved[0]
                if pdf_moved is not None and _signature_block_one_page(pdf_moved):
                    pdf_normal, texts, totals, signer, last_line, labor, has_notes = moved
                    sig_break = True
            ok_normal = _fit_check_ok(
                pdf_normal,
                texts,
                totals,
                signer,
                last_line_desc=last_line,
                labor_total=labor,
                has_notes=has_notes,
            )
            pages_normal = _pdf_page_count(pdf_normal)

            if ok_normal and pages_normal == 1:
                _replace_pdf(pdf_normal, final_pdf)
                return final_pdf

            # Soft shrink only when normal spilled and shrink can make 1 page
            # without going below the readable floor.
            if ok_normal and pages_normal and pages_normal > 1:
                soft = _prepare_and_convert(
                    xlsx_path,
                    tmp_dir,
                    soft_shrink=True,
                    out_name="soft.xlsx",
                    signature_block=signature_block,
                    signature_page_break=sig_break,
                    allowances_block=allowances_block,
                    allowances=allowances,
                    allowances_page_break=allow_break,
                )
                pdf_soft, s_texts, s_totals, s_signer, s_last, s_labor, s_notes = soft
                if (
                    pdf_soft is not None
                    and signature_block
                    and not _signature_block_one_page(pdf_soft)
                ):
                    pdf_soft = None
                if pdf_soft is not None:
                    pages_soft = _pdf_page_count(pdf_soft)
                    ok_soft = _fit_check_ok(
                        pdf_soft,
                        s_texts,
                        s_totals,
                        s_signer,
                        last_line_desc=s_last,
                        labor_total=s_labor,
                        has_notes=s_notes,
                    )
                    if ok_soft and pages_soft == 1:
                        _replace_pdf(pdf_soft, final_pdf)
                        return final_pdf
                # Soft shrink did not yield a readable 1-page PDF — keep
                # multipage at normal size.
                _replace_pdf(pdf_normal, final_pdf)
                return final_pdf

            if ok_normal:
                _replace_pdf(pdf_normal, final_pdf)
                return final_pdf

            # Normal failed co-location / content — try soft shrink as rescue.
            soft = _prepare_and_convert(
                xlsx_path,
                tmp_dir,
                soft_shrink=True,
                out_name="soft_rescue.xlsx",
                signature_block=signature_block,
                signature_page_break=sig_break,
                allowances_block=allowances_block,
                allowances=allowances,
                allowances_page_break=allow_break,
            )
            pdf_soft, s_texts, s_totals, s_signer, s_last, s_labor, s_notes = soft
            if (
                pdf_soft is not None
                and signature_block
                and not _signature_block_one_page(pdf_soft)
            ):
                pdf_soft = None
            if pdf_soft is not None and _fit_check_ok(
                pdf_soft,
                s_texts,
                s_totals,
                s_signer,
                last_line_desc=s_last,
                labor_total=s_labor,
                has_notes=s_notes,
            ):
                _replace_pdf(pdf_soft, final_pdf)
                return final_pdf

            _LAST_SKIP = "fit_check"              # LibreOffice made the PDF; the fit check refused it
            return None
    except Exception:
        _LAST_SKIP = "error"
        return None


