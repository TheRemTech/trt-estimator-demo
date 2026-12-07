"""Job numbers (26-001) and quote numbers (Q-26-014 / Q-26-014-R2).

Path: <books_root>/_SYSTEM/job-quote-book.json
Never assign for TEST* — callers check is_test_label first.
Folder names stay LastName_Street; numbers go in.emc.json, NOTES.txt, app title only.
Customer PDFs must not show job numbers (quote on estimate PDF is OK).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Optional

from job_books import JobBooksError, books_root
from json_file import replace_json, with_file_lock

LOCK_TIMEOUT_SEC = 15.0
_V_RE = re.compile(r"_v(\d+)$", re.IGNORECASE)


def _system_dir(*, root: Optional[Path] = None) -> Path:
    base = root if root is not None else books_root(require=True)
    assert base is not None
    path = Path(base) / "_SYSTEM"
    path.mkdir(parents=True, exist_ok=True)
    return path


def book_path(*, root: Optional[Path] = None) -> Path:
    return _system_dir(root=root) / "job-quote-book.json"


def lock_path(*, root: Optional[Path] = None) -> Path:
    return _system_dir(root=root) / "job-quote-book.lock"


def _yy(year: object) -> str:
    try:
        y = int(year)
    except (TypeError, ValueError):
        from datetime import date

        y = date.today().year
    return f"{y % 100:02d}"


def _year_key(year: object) -> str:
    try:
        return str(int(year))
    except (TypeError, ValueError):
        from datetime import date

        return str(date.today().year)


def _empty_year() -> dict:
    return {"next_job": 1, "next_quote": 1, "jobs": {}, "quotes": {}}


def _empty_book() -> dict:
    return {"years": {}}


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
    years = raw.get("years") if isinstance(raw.get("years"), dict) else {}
    return {"years": dict(years)}


def _atomic_write(path: Path, payload: dict) -> None:
    replace_json(path, payload, backup=True)


def _with_lock(root: Optional[Path], fn):
    return with_file_lock(
        lock_path(root=root),
        fn,
        timeout=LOCK_TIMEOUT_SEC,
        busy="Job/quote book is locked by another save — try again in a moment.",
    )


def read_book(*, root: Optional[Path] = None) -> dict:
    return _load_unlocked(book_path(root=root))


def quote_key(job_key: str, work: str = "") -> str:
    """Stable estimate identity for one quote series (revisions share this)."""
    key = str(job_key or "").strip()
    work_s = str(work or "").strip()
    return f"{key}/{work_s}" if work_s else key


def revision_from_filename(name: str) -> int:
    """`Estimate_…_v2.xlsx` → 2; no suffix → 0 (base quote, no -R)."""
    stem = Path(name).stem
    m = _V_RE.search(stem)
    if not m:
        return 0
    try:
        return int(m.group(1))
    except ValueError:
        return 0


def format_quote(base: str, revision: int = 0) -> str:
    base = str(base or "").strip()
    if not base:
        return ""
    if revision and revision >= 2:
        return f"{base}-R{revision}"
    return base


def estimate_title(quote_label: str) -> str:
    """Customer-facing estimate title. No job number / folder key."""
    q = str(quote_label or "").strip()
    if not q:
        return "Estimate"
    return f"Estimate {q}"


def change_order_title(quote_label: str) -> str:
    """Customer-facing change-order title. Blank quote → CHANGE ORDER."""
    q = str(quote_label or "").strip()
    if not q:
        return "CHANGE ORDER"
    return f"CHANGE ORDER {q}"


def change_to_line(customer: str, address: str, original_q: str = "") -> str:
    """One line under the title. No folder key and no job number."""
    name = " ".join(str(customer or "").split())
    addr = ", ".join(
        " ".join(part.split())
        for part in str(address or "").replace("\r", "\n").split("\n")
        if " ".join(part.split())
    )
    line = f"Change to: {name}, {addr}"
    q = str(original_q or "").strip()
    if q:
        line = f"{line} (original estimate {q})"
    return line


def ensure_job_number(
    job_key: str,
    *,
    year: object = None,
    root: Optional[Path] = None,
) -> str:
    """Assign or return `YY-NNN` for this folder key. Empty job_key → ''."""
    key = str(job_key or "").strip()
    if not key:
        return ""
    yk = _year_key(year)
    yy = _yy(year)

    def _do() -> str:
        path = book_path(root=root)
        book = _load_unlocked(path)
        year_block = dict(book["years"].get(yk) or _empty_year())
        jobs = dict(year_block.get("jobs") or {})
        if key in jobs and str(jobs[key]).strip():
            return str(jobs[key]).strip()
        n = int(year_block.get("next_job") or 1)
        if n < 1:
            n = 1
        label = f"{yy}-{n:03d}"
        jobs[key] = label
        year_block["jobs"] = jobs
        year_block["next_job"] = n + 1
        year_block.setdefault("next_quote", int(year_block.get("next_quote") or 1))
        year_block.setdefault("quotes", dict(year_block.get("quotes") or {}))
        book["years"][yk] = year_block
        _atomic_write(path, book)
        return label

    return _with_lock(root, _do)


def _base_quote(quote_label: str) -> str:
    """Strip any -R# revision suffix from a quote label."""
    q = str(quote_label or "").strip()
    return re.sub(r"-R\d+$", "", q, flags=re.IGNORECASE)


def ensure_quote_number(
    job_key: str,
    work: str = "",
    *,
    year: object = None,
    xlsx_name: str = "",
    root: Optional[Path] = None,
) -> str:
    """Assign base Q-YY-NNN once per job/work; append -R2 from `_v2` filename. Never reissues a voided Q."""
    key = str(job_key or "").strip()
    if not key:
        return ""
    qk = quote_key(key, work)
    yk = _year_key(year)
    yy = _yy(year)
    rev = revision_from_filename(xlsx_name)

    def _do() -> str:
        path = book_path(root=root)
        book = _load_unlocked(path)
        year_block = dict(book["years"].get(yk) or _empty_year())
        quotes = dict(year_block.get("quotes") or {})
        voided = dict(year_block.get("voided_quotes") or {})
        used_bases = {
            _base_quote(v) for v in quotes.values() if str(v or "").strip()
        } | {
            _base_quote(k) for k in voided.keys() if str(k or "").strip()
        }
        base = str(quotes.get(qk) or "").strip()
        candidate = format_quote(base, rev) if base else ""
        need_new_base = (not base) or (rev == 0 and (base in voided or candidate in voided))
        if need_new_base:
            n = int(year_block.get("next_quote") or 1)
            if n < 1:
                n = 1
            while f"Q-{yy}-{n:03d}" in used_bases:
                n += 1
            base = f"Q-{yy}-{n:03d}"
            quotes[qk] = base
            year_block["quotes"] = quotes
            year_block["next_quote"] = n + 1
            year_block.setdefault("next_job", int(year_block.get("next_job") or 1))
            year_block.setdefault("jobs", dict(year_block.get("jobs") or {}))
            if voided:
                year_block["voided_quotes"] = voided
            book["years"][yk] = year_block
            _atomic_write(path, book)
        out_rev = rev
        label = format_quote(base, out_rev)
        if out_rev >= 2:
            while label in voided:
                out_rev += 1
                label = format_quote(base, out_rev)
        return label

    return _with_lock(root, _do)


def mark_quote_void(
    quote_number: str,
    *,
    job_key: str = "",
    work: str = "",
    year: object = None,
    xlsx_name: str = "",
    void_folder: str = "",
    voided_at: str = "",
    root: Optional[Path] = None,
) -> dict:
    """: mark a quote Void in job-quote-book.json. Keeps Q used and leaves next_quote unchanged."""
    q = str(quote_number or "").strip()
    if not q:
        return {}
    yk = _year_key(year)
    qk = quote_key(job_key, work) if str(job_key or "").strip() else ""

    def _do() -> dict:
        path = book_path(root=root)
        book = _load_unlocked(path)
        year_block = dict(book["years"].get(yk) or _empty_year())
        voided = dict(year_block.get("voided_quotes") or {})
        entry = {
            "status": "void",
            "quote_number": q,
            "quote_key": qk,
            "job_key": str(job_key or "").strip(),
            "work": str(work or "").strip(),
            "xlsx_name": str(xlsx_name or "").strip(),
            "void_folder": str(void_folder or "").strip(),
            "voided_at": str(voided_at or "").strip(),
        }
        voided[q] = entry
        year_block["voided_quotes"] = voided
        year_block.setdefault("next_job", int(year_block.get("next_job") or 1))
        year_block.setdefault("next_quote", int(year_block.get("next_quote") or 1))
        year_block.setdefault("jobs", dict(year_block.get("jobs") or {}))
        year_block.setdefault("quotes", dict(year_block.get("quotes") or {}))
        book["years"][yk] = year_block
        _atomic_write(path, book)
        return dict(entry)

    return _with_lock(root, _do)


def is_quote_void(
    quote_number: str,
    *,
    year: object = None,
    root: Optional[Path] = None,
) -> bool:
    """Read-only check: True when quote_number is marked Void in job-quote-book.json. Never creates folders."""
    q = str(quote_number or "").strip()
    if not q:
        return False
    base = root if root is not None else books_root(require=False)
    if base is None:
        return False
    path = Path(base) / "_SYSTEM" / "job-quote-book.json"
    if not path.is_file():
        return False
    book = _load_unlocked(path)
    years = book.get("years") or {}
    if year not in (None, ""):
        yk = _year_key(year)
        voided = (years.get(yk) or {}).get("voided_quotes") or {}
        return q in voided
    return any(q in ((block or {}).get("voided_quotes") or {}) for block in years.values())


def lookup_job_number(job_key: str, *, year: object = None, root: Optional[Path] = None) -> str:
    key = str(job_key or "").strip()
    if not key:
        return ""
    yk = _year_key(year)
    book = read_book(root=root)
    year_block = book.get("years", {}).get(yk) or {}
    jobs = year_block.get("jobs") or {}
    return str(jobs.get(key) or "").strip()


def append_notes_job_number(notes_path: Path, job_number: str) -> None:
    """Add `job_number=YY-NNN` to NOTES.txt once. Does not rewrite other lines."""
    num = str(job_number or "").strip()
    if not num:
        return
    path = Path(notes_path)
    from job_books import atomic_write_text, job_lock

    path.parent.mkdir(parents=True, exist_ok=True)
    with job_lock(path):
        existing = ""
        if path.is_file():
            try:
                existing = path.read_text(encoding="utf-8")
            except OSError:
                existing = ""
        lines = existing.splitlines()
        for ln in lines:
            if ln.startswith("job_number="):
                if ln.split("=", 1)[1].strip() == num:
                    return
                # Replace stale
                lines = [x for x in lines if not x.startswith("job_number=")]
                break
        lines.append(f"job_number={num}")
        atomic_write_text(path, "\n".join(lines) + "\n", locked=True)


def append_notes_acceptance(
    notes_path: Path,
    *,
    accepted_on: str = "",
    accepted_how: str = "",
    accepted_by: str = "",
) -> None:
    """Write accepted_on/how/by on NOTES.txt. Keeps every other line."""
    path = Path(notes_path)
    from job_books import atomic_write_text, job_lock

    fields = {
        "accepted_on": " ".join(str(accepted_on or "").split()),
        "accepted_how": " ".join(str(accepted_how or "").split()),
        "accepted_by": " ".join(str(accepted_by or "").split()),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with job_lock(path):
        existing = ""
        if path.is_file():
            try:
                existing = path.read_text(encoding="utf-8")
            except OSError:
                existing = ""
        lines = [
            ln
            for ln in existing.splitlines()
            if not ln.startswith("accepted_on=")
            and not ln.startswith("accepted_how=")
            and not ln.startswith("accepted_by=")
        ]
        for key, value in fields.items():
            if value:
                lines.append(f"{key}={value}")
        atomic_write_text(path, "\n".join(lines).rstrip() + "\n", locked=True)
