"""Caption when a TEST* save lands in the TEST sandbox.

Estimates, change orders, and invoices share this text. The folder
button is optional. A failed open does not change the caption.
The save path itself stays where the fence already put the file.
"""

from __future__ import annotations

from pathlib import Path

from test_paths import test_root

SANDBOX_SAVE_LEAD = "Saved to TEST sandbox:"


def _inside_sandbox(path: Path) -> Path | None:
    """Absolute file path when it sits under the TEST sandbox. Otherwise None."""
    try:
        resolved = path.expanduser().resolve()
    except OSError:
        return None
    root = test_root().resolve()
    try:
        resolved.relative_to(root)
    except ValueError:
        return None
    if resolved == root or resolved.is_dir():
        return None
    return resolved


def sandbox_save_notice(xlsx_path: object, pdf_path: object = None) -> dict | None:
    """Caption and folder for a spreadsheet that landed in the TEST sandbox.

 None when the spreadsheet is anywhere else. ``folder`` is the parent
 of the spreadsheet. The caption does not depend on opening that folder.
 A PDF path, when one was made, is the second line.
 """
    text = str(xlsx_path or "").strip()
    if not text:
        return None
    file = _inside_sandbox(Path(text))
    if file is None:
        return None
    lines = [f"{SANDBOX_SAVE_LEAD} {file}"]
    pdf_file = ""
    pdf_text = str(pdf_path or "").strip()
    if pdf_text:
        pdf = Path(pdf_text).expanduser()
        if not pdf.is_absolute():
            try:
                pdf = pdf.resolve()
            except OSError:
                pdf = pdf.absolute()
        pdf_file = str(pdf)
        lines.append(pdf_file)
    return {
        "caption": "\n".join(lines),
        "folder": file.parent,
        "xlsx": file,
        "pdf": pdf_file,
    }


def render_save(
    xlsx_path: object,
    pdf_path: object = None,
    *,
    button_key: str,
    open_folder,
    desk: bool,
) -> bool:
    """Draw the sandbox success line. True when the file is in the sandbox.

 ``desk`` adds Open folder. The success line is drawn first, so it
 stays on screen when opening the folder fails.
 """
    notice = sandbox_save_notice(xlsx_path, pdf_path)
    if notice is None:
        return False
    import streamlit as st

    st.success(notice["caption"])
    if desk and st.button("Open folder", key=button_key):
        try:
            open_folder(str(notice["folder"]))
        except OSError:
            pass
    return True
