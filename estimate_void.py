""": void a saved estimate safely without reissuing quote numbers or touching books.

Rules:
- Void, never hard delete: move the estimate xlsx,.emc.json sidecar, PDF, and any companion files for
 that estimate stem into a timestamped ``void/`` folder beside the estimate.
- Keep the Q number used and mark it Void in ``job-quote-book.json`` while leaving ``next_quote`` unchanged.
- Block when accepted, invoiced, has payments or a change order, or is referenced in ``invoice-book.json``
 or GnuCash. Every books/invoice check here is strictly read-only.
- Never write ``invoice-book.json``, GnuCash, or ``customers.json``.
"""

from __future__ import annotations

import json
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Optional

import estimate_rewrite
import job_books
import job_quote_book
import saved_estimates
from job_books import JobBooksError


def _resolve_root(path: Path, root: Optional[Path]) -> Optional[Path]:
    if root is not None:
        return Path(root)
    inferred = job_books._books_root_from_path(path)
    if inferred is not None:
        return inferred
    try:
        return job_books.books_root(require=False)
    except JobBooksError:
        return None


def _positive_money(value: object) -> bool:
    text = str(value or "").strip().replace("$", "").replace(",", "")
    if not text:
        return False
    try:
        return float(text) > 0.0
    except ValueError:
        return False


def _row_has_payment(row: dict) -> bool:
    if _positive_money(row.get("amount_paid")):
        return True
    if str(row.get("status") or "").strip().casefold() == "paid":
        return True
    if str(row.get("paid_date") or "").strip():
        return True
    payments = row.get("payments")
    if isinstance(payments, list) and any(isinstance(p, dict) and _positive_money(p.get("amount")) for p in payments):
        return True
    return False


def _snapshot_has_payment(snap: dict) -> bool:
    if str(snap.get("last_paid_at") or "").strip() or str(snap.get("paid_date") or "").strip():
        return True
    if _positive_money(snap.get("amount_paid")):
        return True
    payments = snap.get("payments")
    if isinstance(payments, list) and len(payments) > 0:
        return True
    return False


def _quote_for_estimate(path: Path, snap: dict, *, base: Optional[Path], is_test: bool) -> str:
    q = str(snap.get("quote_number") or "").strip()
    if q or is_test or base is None:
        return q
    job_key = str(snap.get("job_key") or "").strip()
    work = str(snap.get("work") or "").strip()
    year = str(snap.get("year") or "").strip()
    if not job_key:
        return ""
    book_file = base / "_SYSTEM" / "job-quote-book.json"
    if not book_file.is_file():
        return ""
    try:
        book = job_quote_book._load_unlocked(book_file)
    except JobBooksError:
        return ""
    qk = job_quote_book.quote_key(job_key, work)
    years = book.get("years") or {}
    blocks = [years.get(year)] if year and year in years else list(years.values())
    rev = job_quote_book.revision_from_filename(path.name)
    for block in blocks:
        if not isinstance(block, dict):
            continue
        found = str((block.get("quotes") or {}).get(qk) or "").strip()
        if found:
            return job_quote_book.format_quote(found, rev)
    return ""


def _invoice_book_block(path: Path, snap: dict, *, base: Optional[Path], is_test: bool, quote_number: str) -> str:
    """Read-only check of invoice-book.json (and invoice-book-test.json for TEST). Never creates folders."""
    candidates: list[Path] = []
    if base is not None:
        p = base / "_SYSTEM" / "invoice-book.json"
        if p.is_file():
            candidates.append(p)
        if is_test:
            pt = base / "_SYSTEM" / "invoice-book-test.json"
            if pt.is_file():
                candidates.append(pt)
    if is_test:
        try:
            from test_paths import test_root

            tr_book = test_root() / "_SYSTEM" / "invoice-book-test.json"
            if tr_book.is_file() and tr_book not in candidates:
                candidates.append(tr_book)
        except Exception:
            pass
    if not candidates:
        return ""

    job_key = str(snap.get("job_key") or "").strip()
    work = str(snap.get("work") or "").strip().casefold()
    base_q = job_quote_book._base_quote(quote_number) if quote_number else ""

    for book_file in candidates:
        try:
            raw = json.loads(book_file.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError, json.JSONDecodeError):
            return f"Could not read {book_file.name}; void refused."
        rows = raw.get("rows") if isinstance(raw, dict) else None
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            row_q = str(row.get("estimate_quote") or "").strip()
            row_key = str(row.get("job_key") or "").strip()
            row_work = str(row.get("work") or "").strip().casefold()
            row_est = str(row.get("estimate_xlsx") or "").strip()
            matched = False
            if quote_number and row_q:
                if row_q == quote_number or (base_q and row_q == base_q):
                    matched = True
            if not matched and row_est:
                if Path(row_est).name == path.name and (not job_key or row_key == job_key):
                    matched = True
            if not matched and not is_test and job_key and row_key == job_key and row_work == work:
                matched = True
            if matched:
                num = str(row.get("number") or "").strip()
                ref = f"invoice #{num}" if num else "an invoice"
                if _row_has_payment(row):
                    return (
                        f"This estimate has payments on {ref} in {book_file.name} and cannot be voided."
                    )
                return f"This estimate is referenced by {ref} in {book_file.name} and cannot be voided."
    return ""


def _change_order_block(path: Path, snap: dict, *, base: Optional[Path], is_test: bool, quote_number: str) -> str:
    """Read-only check for linked co-N folders or change-order-book.json rows."""
    job_key = str(snap.get("job_key") or "").strip()
    work = str(snap.get("work") or "").strip()
    work_cf = work.casefold()

    if not is_test:
        try:
            import change_order_links

            if change_order_links.linked_change_orders(path):
                return "This estimate has a change order and cannot be voided."
        except Exception:
            pass
        try:
            import job_ops

            house = job_ops.house_folder_from_work(job_ops.work_folder_from_xlsx(path))
            if house.is_dir():
                for child in house.iterdir():
                    if not child.is_dir() or not job_books.is_change_order_work(child.name):
                        continue
                    est_dir = child / "estimates"
                    if not est_dir.is_dir():
                        continue
                    for co_xlsx in est_dir.glob("*.xlsx"):
                        if not co_xlsx.is_file() or co_xlsx.name.startswith("~$"):
                            continue
                        co_snap = saved_estimates.read_snapshot(co_xlsx)
                        if saved_estimates.normalize_status(co_snap.get("status")) == "void":
                            continue
                        of = co_snap.get("change_order_of") if isinstance(co_snap.get("change_order_of"), dict) else {}
                        orig_work = str(of.get("original_work") or "").strip().casefold()
                        orig_q = str(of.get("original_quote") or "").strip()
                        orig_xlsx = str(of.get("original_xlsx") or "").strip()
                        if (
                            (orig_xlsx and Path(orig_xlsx).name == path.name)
                            or (quote_number and orig_q and orig_q == quote_number)
                            or (work_cf and orig_work and orig_work == work_cf)
                        ):
                            return "This estimate has a change order and cannot be voided."
        except Exception:
            pass

    if base is not None:
        co_book = base / "_SYSTEM" / "change-order-book.json"
        if co_book.is_file():
            try:
                raw = json.loads(co_book.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, ValueError, json.JSONDecodeError):
                return "Could not read change-order-book.json; void refused."
            rows = raw.get("rows") if isinstance(raw, dict) else None
            if isinstance(rows, list):
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    if str(row.get("status") or "").strip().casefold() == "void":
                        continue
                    row_key = str(row.get("job_key") or "").strip()
                    row_work = str(row.get("work") or "").strip().casefold()
                    row_orig_q = str(row.get("original_quote") or "").strip()
                    row_q = str(row.get("quote_number") or "").strip()
                    if (
                        (quote_number and (row_orig_q == quote_number or row_q == quote_number))
                        or (not is_test and job_key and row_key == job_key and row_work == work_cf)
                    ):
                        return "This estimate has a change order in change-order-book.json and cannot be voided."
    return ""


def _close_txt_block(path: Path, *, is_test: bool) -> str:
    """Read-only check of the work folder's close.txt for billed or paid amounts."""
    if is_test or path.parent.name != "estimates":
        return ""
    close_path = path.parent.parent / "close.txt"
    if not close_path.is_file():
        return ""
    close = job_books.read_close_txt(close_path)
    if _positive_money(close.get("paid")):
        return "This job has recorded payments in close.txt and cannot be voided."
    if _positive_money(close.get("billed")):
        return "This job has billed amounts in close.txt and cannot be voided."
    return ""


def _gnucash_files_under(base: Path, year: str = "") -> list[Path]:
    dirs = [base / "_SYSTEM" / "gnucash", base / "_SYSTEM", base / "gnucash", base]
    if year:
        dirs.append(base / year / "gnucash")
    found: list[Path] = []
    seen: set[Path] = set()
    for folder in dirs:
        if not folder.is_dir() or folder.is_symlink():
            continue
        try:
            entries = sorted(folder.iterdir(), key=lambda p: p.name.casefold())
        except OSError:
            continue
        for entry in entries:
            if entry.is_symlink() or not entry.is_file():
                continue
            if not entry.name.casefold().endswith(".gnucash"):
                continue
            resolved = entry.resolve()
            if resolved not in seen:
                seen.add(resolved)
                found.append(entry)
    return found


def _gnucash_block(snap: dict, *, base: Optional[Path], is_test: bool, quote_number: str) -> str:
    """Read-only check for quote_number or job_key references in GnuCash books under base."""
    if base is None or not base.is_dir():
        return ""
    tokens: list[str] = []
    if quote_number and len(quote_number) >= 4:
        tokens.append(quote_number)
    job_key = str(snap.get("job_key") or "").strip()
    if not is_test and job_key and len(job_key) >= 4 and job_key not in tokens:
        tokens.append(job_key)
    if not tokens:
        return ""
    gc_files = _gnucash_files_under(base, str(snap.get("year") or "").strip())
    if not gc_files:
        return ""
    import invoice_book

    for gc_path in gc_files:
        try:
            # Verify readable before scanning so an unreadable book fails closed.
            with gc_path.open("rb") as fh:
                fh.read(1)
        except OSError:
            return f"Could not read GnuCash book ({gc_path.name}); void refused."
        hits = invoice_book._gnucash_file_hits(gc_path, tokens)
        if hits:
            return f"This estimate is referenced in GnuCash ({gc_path.name}) and cannot be voided."
    return ""


def void_blocked_reason(xlsx, *, root: Optional[Path] = None) -> str:
    """Why this saved estimate must not be voided. Blank when safe to void. Strictly read-only."""
    path = Path(str(xlsx or ""))
    base_reason = estimate_rewrite.blocked_reason(path)
    if base_reason:
        return base_reason

    snap = saved_estimates.read_snapshot(path)
    status_cf = str(snap.get("status") or "").strip().casefold()
    if status_cf == "void" or str(snap.get("voided_at") or "").strip():
        return "This estimate is already void."
    if status_cf == "invoiced":
        return "This estimate is invoiced and cannot be voided."
    if job_books.is_change_order_work(str(snap.get("work") or "")):
        return "A change order cannot be voided here."
    if _snapshot_has_payment(snap):
        return "This estimate has recorded payments and cannot be voided."

    is_test = estimate_rewrite._is_test(snap)
    base = _resolve_root(path, root)
    quote_number = _quote_for_estimate(path, snap, base=base, is_test=is_test)
    year = str(snap.get("year") or "").strip()

    if base is not None and quote_number and job_quote_book.is_quote_void(quote_number, year=year or None, root=base):
        return f"Quote {quote_number} is already marked void."

    for check in (
        lambda: _change_order_block(path, snap, base=base, is_test=is_test, quote_number=quote_number),
        lambda: _close_txt_block(path, is_test=is_test),
        lambda: _invoice_book_block(path, snap, base=base, is_test=is_test, quote_number=quote_number),
        lambda: _gnucash_block(snap, base=base, is_test=is_test, quote_number=quote_number),
    ):
        reason = check()
        if reason:
            return reason
    return ""


def companion_files(xlsx) -> list[Path]:
    """The estimate xlsx,.emc.json snapshot, PDF, and any sibling companion files for this exact stem."""
    path = Path(xlsx)
    stem_prefix = path.stem + "."
    found: list[Path] = []
    if path.parent.is_dir():
        for entry in sorted(path.parent.iterdir(), key=lambda p: p.name.casefold()):
            if not entry.is_file() or entry.name.startswith((".", "~$")):
                continue
            if entry.name.startswith(stem_prefix):
                found.append(entry)
    for req in (path, saved_estimates.snapshot_path(path)):
        if req.is_file() and req not in found:
            found.append(req)
    return found


def _make_void_dir(parent: Path, *, tag: str, when: datetime) -> Path:
    stamp = when.strftime("%Y%m%d-%H%M%S")
    clean_tag = re.sub(r"[^A-Za-z0-9._-]+", "-", str(tag or "")).strip("-") or "estimate"
    void_root = parent / "void"
    candidate = void_root / f"{stamp}_{clean_tag}"
    suffix = 2
    while candidate.exists():
        candidate = void_root / f"{stamp}_{clean_tag}-{suffix}"
        suffix += 1
    candidate.mkdir(parents=True, exist_ok=False)
    return candidate


def _void_tag(snap: dict, quote_number: str, path: Path) -> str:
    """: the void folder keeps the customer / job name, then the quote (or the file stem)."""
    who = str(snap.get("customer_name") or snap.get("job_key") or "").strip()
    rest = quote_number or path.stem
    return f"{who}_{rest}" if who and who.casefold() not in rest.casefold() else rest


def _drop_file_lock(path: Path) -> None:
    """: remove the per-file lock (``.<name>.lock``) a moved estimate file left behind, only when nobody holds it.

 The job-wide ``.emc-write.lock`` is never touched.
 """
    import fcntl
    import os

    lock = path.parent / f".{path.name}.lock"
    if not lock.is_file():
        return
    try:
        fd = os.open(lock, os.O_RDWR)
    except OSError:
        return
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return  # in use: leave it
        try:
            lock.unlink()
        except OSError:
            pass
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def void_estimate(
    xlsx,
    *,
    root: Optional[Path] = None,
    now: Optional[datetime] = None,
) -> dict:
    """Void a saved estimate: move its files to a timestamped void folder and mark it Void in job-quote-book."""
    path = Path(xlsx)
    reason = void_blocked_reason(path, root=root)
    if reason:
        raise JobBooksError(reason)
    job_books.guard_real_jobs_write(path)

    snap = saved_estimates.read_snapshot(path)
    snap_path = saved_estimates.snapshot_path(path)
    snap_before = snap_path.read_bytes()
    is_test = estimate_rewrite._is_test(snap)
    base = _resolve_root(path, root)
    quote_number = _quote_for_estimate(path, snap, base=base, is_test=is_test)
    when = now or saved_estimates._now()
    when_iso = when.isoformat(timespec="seconds")

    files = companion_files(path)
    void_dir = _make_void_dir(path.parent, tag=_void_tag(snap, quote_number, path), when=when)
    moved: list[tuple[Path, Path]] = []
    try:
        for src in files:
            dst = void_dir / src.name
            shutil.move(str(src), str(dst))
            moved.append((src, dst))

        moved_snap_xlsx = void_dir / path.name
        voided_snap = dict(snap)
        voided_snap["status"] = "void"
        voided_snap["voided_at"] = when_iso
        voided_snap["voided_from"] = str(path)
        saved_estimates.write_snapshot(moved_snap_xlsx, voided_snap)

        if not is_test and quote_number and base is not None:
            job_quote_book.mark_quote_void(
                quote_number,
                job_key=str(snap.get("job_key") or "").strip(),
                work=str(snap.get("work") or "").strip(),
                year=snap.get("year") or None,
                xlsx_name=path.name,
                void_folder=str(void_dir),
                voided_at=when_iso,
                root=base,
            )
    except BaseException:
        for src, dst in reversed(moved):
            if dst.exists() and not src.exists():
                shutil.move(str(dst), str(src))
        if snap_path.parent.is_dir():
            job_books.atomic_write_bytes(snap_path, snap_before)
        try:
            if void_dir.is_dir() and not any(void_dir.iterdir()):
                void_dir.rmdir()
        except OSError:
            pass
        raise

    for src, dst in moved:  #: no stray.lock files left in estimates/ (or in the void folder)
        _drop_file_lock(src)
        _drop_file_lock(dst)
    saved_estimates._estimate_cache.clear()
    saved_estimates._jobs_memo.clear()
    return {
        "voided": True,
        "quote_number": quote_number,
        "void_dir": str(void_dir),
        "moved": [str(dst) for _, dst in moved],
        "xlsx": str(path),
    }
