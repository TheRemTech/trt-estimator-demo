"""Draw PDF pages as PNG bytes. No browser PDF viewer, no system packages."""

from __future__ import annotations

import io

MAX_PAGES = 8
_SCALE = 2.0


def pdf_to_pngs(pdf_bytes: bytes, *, scale: float = _SCALE, max_pages: int = MAX_PAGES) -> list[bytes]:
    """One PNG per page, in order. Empty input returns no pages."""
    raw = bytes(pdf_bytes or b"")
    if not raw.startswith(b"%PDF"):
        return []
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(raw)
    pages: list[bytes] = []
    try:
        count = min(len(doc), max(0, int(max_pages)))
        for index in range(count):
            page = doc[index]
            bitmap = page.render(scale=scale)
            try:
                image = bitmap.to_pil()
                buf = io.BytesIO()
                image.save(buf, format="PNG")
                pages.append(buf.getvalue())
            finally:
                bitmap.close()
                page.close()
    finally:
        doc.close()
    return pages
