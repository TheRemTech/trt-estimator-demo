"""Helpers that live-tree builds sometimes omit. This demo copy never labels the UI "Lab"."""

from __future__ import annotations

from io import BytesIO

# No parenthetical: ui_style.tree_caption() stays empty, in any mode.
PAGE_TITLE = "Estimator Takeoff"


def is_lab() -> bool:
    """Always false in this demo copy. The Lab caption is never shown."""
    return False


def rewrite_customer_xlsx(data: bytes) -> bytes:
    """Keep the shop list clearly not a customer quote. Do not label it Lab.
    Leave the default signer name alone.
    """
    from openpyxl import load_workbook
    from openpyxl.styles import Alignment, Font

    wb = load_workbook(BytesIO(data))
    header_font = Font(name="Calibri", size=16, bold=True, color="2A2A2A")
    sub_font = Font(name="Calibri", size=9, color="555555")
    for ws in wb.worksheets:
        title = str(ws.title or "")
        a1 = str(ws["A1"].value or "")
        if title.lower().startswith("shop") or a1.lower() == "shop takeoff":
            ws["A2"] = "Estimator Takeoff — shop list (not a customer quote)"
            ws["A2"].font = sub_font
            continue
        if ws._images:
            ws._images.clear()
        if "LAB" in a1 or a1.strip().upper() == "ESTIMATOR TAKEOFF (LAB)":
            ws["A1"] = "ESTIMATOR TAKEOFF"
            ws["A1"].font = header_font
            ws["A1"].alignment = Alignment(horizontal="center")
        a2 = str(ws["A2"].value or "")
        if a2.startswith("PA Licensed") or a2 in {"Trial version", "Lab playground — not a customer quote"} or "lab" in a2.lower():
            ws["A2"] = "Not a customer quote"
            ws["A2"].font = sub_font
            ws["A2"].alignment = Alignment(horizontal="center")
        if "Example St" in str(ws["A3"].value or "") or "PA HIC" in str(ws["A3"].value or ""):
            ws["A3"] = ""
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()
