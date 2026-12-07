"""A human mark that a done job is settled. Off until TRT_SETTLED_MARK is on.

Ed presses the button. A suggestions file can pre-fill the form. Nothing
here runs from a scan, a timer, or a bot, and nothing writes the GnuCash book.
"""

from __future__ import annotations

import gzip
import hashlib
import re
import sqlite3
import tempfile
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Iterator
from urllib.parse import quote

import env_switch
import job_books
from money import money

REASON_BOOK = "Paid, posted in the book differently"
REASON_WAITING = "Paid but not in the book yet"
REASON_WRITTEN_OFF = "Written off"
REASONS = (
    ("book", REASON_BOOK),
    ("waiting", REASON_WAITING),
    ("written_off", REASON_WRITTEN_OFF),
)
TAGS = {
    "book": "Settled · posted differently",
    "waiting": "Settled · not in the book yet",
    "written_off": "Settled · written off",
}
REASON_FIELD = "settled_reason"
TX_FIELD = "settled_tx"
NOTE_FIELD = "settled_note"
SUGGEST_NAME = "settled-suggest.txt"
_CODES = {code for code, _label in REASONS}
_LABEL_TO_CODE = {label.casefold(): code for code, label in REASONS}
_LABEL_TO_CODE.update({code: code for code in _CODES})
_TX_RE = re.compile(r"[A-Za-z0-9]{4,40}")
_TX_BLOCK = re.compile(r"<gnc:transaction\b[^>]*>(.*?)</gnc:transaction>", re.S)
_ACCOUNT_BLOCK = re.compile(r"<gnc:account\b[^>]*>(.*?)</gnc:account>", re.S)
_SPLIT_BLOCK = re.compile(r"<trn:split\b[^>]*>(.*?)</trn:split>", re.S)
_TX_ID = re.compile(r'<trn:id type="guid">([^<]+)</trn:id>')
_ACT_ID = re.compile(r'<act:id type="guid">([^<]+)</act:id>')
_ACT_TYPE = re.compile(r"<act:type>([^<]*)</act:type>")
_POSTED = re.compile(r"<trn:date-posted>.*?<ts:date>([^<]+)</ts:date>", re.S)
_TX_DESC = re.compile(r"<trn:description>([^<]*)</trn:description>")
_SPLIT_VALUE = re.compile(r"<split:value>([^<]+)</split:value>")
_SPLIT_ACCT = re.compile(r'<split:account type="guid">([^<]+)</split:account>')
_SPLIT_MEMO = re.compile(r"<split:memo>([^<]*)</split:memo>")


class SettledMarkError(Exception):
    """The mark was not saved. Nothing was written to the GnuCash book."""


def enabled() -> bool:
    """Off until TRT_SETTLED_MARK is yes, true, on, or 1. Restart after a change."""
    return env_switch.on("TRT_SETTLED_MARK")


def tag_text(reason: str) -> str:
    return TAGS.get(str(reason or ""), "")


def tag_for_job_file(xlsx: Path) -> str:
    """Short tag for the job list. Blank when the flag is off or the job is not settled."""
    if not enabled():
        return ""
    try:
        import job_ops

        work = job_ops.work_folder_from_xlsx(Path(xlsx))
    except Exception:
        return ""
    return tag_text(read_mark(work / "close.txt")["reason"])


def read_mark(path: Path) -> dict:
    """Reason, book transaction ids, and the note. Blank when the file has none.

 A book reason with no transaction id does not count. That keeps a half
 written line from hiding money that is still missing from the book.
 """
    blank = {"reason": "", "tx_ids": [], "note": "", "job_key": ""}
    path = Path(path)
    if path.name != "close.txt" or not path.is_file() or job_books.is_gnucash_path(path):
        return dict(blank)
    try:
        data = _parse_lines(path.read_text(encoding="utf-8"))
    except OSError:
        return dict(blank)
    return _mark_from_lines(data)


def form_defaults(close_path: Path) -> dict:
    """Values a suggestions file may pre-fill. This does not write anything."""
    blank = {"reason": "", "label": "", "tx_ids": [], "tx": "", "note": ""}
    suggest = Path(close_path).parent / SUGGEST_NAME
    if not suggest.is_file() or job_books.is_gnucash_path(suggest):
        return dict(blank)
    try:
        data = _parse_lines(suggest.read_text(encoding="utf-8"))
    except OSError:
        return dict(blank)
    code = _code(data.get(REASON_FIELD) or data.get("reason") or "")
    ids = parse_tx_ids(data.get(TX_FIELD) or data.get("tx") or "", strict=False)
    note = _clean_note(data.get(NOTE_FIELD) or data.get("note") or "")
    label = dict(REASONS).get(code, "")
    return {
        "reason": code,
        "label": label,
        "tx_ids": ids,
        "tx": ", ".join(ids),
        "note": note,
    }


def mark(path: Path, *, reason: str, tx_ids=None, note: str = "") -> None:
    """Save the reason Ed picked. Refuses when the flag is off.

 Reason "book" needs one or more GnuCash transaction ids. The other two
 reasons do not store ids. The optional note is written on its own line.
 """
    if not enabled():
        raise SettledMarkError("Settled mark is off.")
    code = _code(reason)
    if not code:
        raise SettledMarkError("Pick a reason.")
    ids = parse_tx_ids(tx_ids, strict=True)
    if code == "book" and not ids:
        raise SettledMarkError("Add a book transaction.")
    if code != "book":
        ids = []
    job_books.patch_close_fields(
        Path(path),
        {
            REASON_FIELD: code,
            TX_FIELD: ",".join(ids),
            NOTE_FIELD: _clean_note(note),
        },
    )


def link_tx(path: Path, tx_ids, note: str | None = None) -> None:
    """Turn a waiting job into the book reason once Ed links a transaction id."""
    if not enabled():
        raise SettledMarkError("Settled mark is off.")
    current = read_mark(path)
    if current["reason"] != "waiting":
        raise SettledMarkError("Link a job that is waiting to post.")
    ids = parse_tx_ids(tx_ids, strict=True)
    if not ids:
        raise SettledMarkError("Add a book transaction.")
    updates = {REASON_FIELD: "book", TX_FIELD: ",".join(ids)}
    if note is not None:
        updates[NOTE_FIELD] = _clean_note(note)
    job_books.patch_close_fields(Path(path), updates)


def undo(path: Path) -> None:
    """Clear the reason and the transaction ids. The note stays."""
    if not enabled():
        raise SettledMarkError("Settled mark is off.")
    job_books.patch_close_fields(Path(path), {REASON_FIELD: "", TX_FIELD: ""})


def parse_tx_ids(value, *, strict: bool = False) -> list[str]:
    """One or more GnuCash transaction ids. Commas and spaces both split them."""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        parts = [str(item) for item in value]
    else:
        parts = re.split(r"[\s,]+", str(value).strip())
    found: list[str] = []
    seen: set[str] = set()
    for part in parts:
        token = part.strip()
        if not token:
            continue
        if _TX_RE.fullmatch(token) is None:
            if strict:
                raise SettledMarkError("Book transaction id is not valid.")
            continue
        key = token.casefold()
        if key in seen:
            continue
        seen.add(key)
        found.append(token)
    return found


def settled_reason(record: dict | None) -> str:
    """Active reason. A book reason with no transaction id is not active."""
    if not isinstance(record, dict):
        return ""
    raw = record.get("reason")
    if raw in (None, ""):
        raw = record.get(REASON_FIELD)
    code = _code(raw)
    if "tx_ids" in record and record.get("tx_ids") is not None:
        ids = parse_tx_ids(record.get("tx_ids"), strict=False)
    else:
        ids = parse_tx_ids(record.get(TX_FIELD) or "", strict=False)
    if code == "book" and not ids:
        return ""
    if code not in _CODES:
        return ""
    return code


def same_job(left: dict, right: dict) -> bool:
    """Same house key. A work folder limits the match to that folder."""
    lkey = str((left or {}).get("job_key") or "").strip()
    rkey = str((right or {}).get("job_key") or "").strip()
    if not lkey or not rkey or lkey != rkey:
        return False
    lwork = str((left or {}).get("work") or "").strip()
    rwork = str((right or {}).get("work") or "").strip()
    if lwork and rwork and lwork != rwork:
        return False
    return True


def marks_for_jobs(
    jobs: list | None,
    extra: list | None = None,
    *,
    read_files: bool = False,
) -> list[dict]:
    """Settled rows for the board. Does not write close.txt.

 File reads stay off unless the caller asks. The flag off returns nothing,
 so the board stays as it is today.
 """
    if not enabled():
        return []
    found: list[dict] = []
    seen: set[tuple[str, str]] = set()

    def add(row: dict) -> None:
        reason = settled_reason(row)
        if not reason:
            return
        ident = (
            str(row.get("job_key") or "").strip(),
            str(row.get("work") or "").strip(),
        )
        if ident != ("", "") and ident in seen:
            return
        if ident != ("", ""):
            seen.add(ident)
        ids = row.get("tx_ids")
        if ids is None:
            ids = parse_tx_ids(row.get(TX_FIELD) or "", strict=False)
        else:
            ids = parse_tx_ids(ids, strict=False)
        if NOTE_FIELD in row:
            note_text = row.get(NOTE_FIELD)
        elif "reason" in row:
            note_text = row.get("note")
        else:
            note_text = ""
        found.append({
            "reason": reason,
            "tx_ids": ids,
            "note": _clean_note(note_text),
            "job_key": ident[0],
            "work": ident[1],
            "name": " ".join(str(row.get("name") or row.get("customer_name") or "").split()),
            "job": " ".join(str(row.get("job") or "").split()),
            "invoice_numbers": [str(n) for n in (row.get("invoice_numbers") or []) if n not in (None, "")],
        })

    for row in extra or []:
        if isinstance(row, dict):
            add(row)
    for job in jobs or []:
        if not isinstance(job, dict):
            continue
        if settled_reason(job):
            numbers = []
            if job.get("invoice_number") not in (None, ""):
                numbers.append(str(job.get("invoice_number")))
            add({**job, "invoice_numbers": numbers})
            continue
        xlsx = job.get("xlsx")
        if not read_files or not xlsx:
            continue
        try:
            import job_ops

            close = job_ops.work_folder_from_xlsx(Path(xlsx)) / "close.txt"
        except Exception:
            continue
        mark_row = read_mark(close)
        if not mark_row["reason"]:
            continue
        numbers = []
        if job.get("invoice_number") not in (None, ""):
            numbers.append(str(job.get("invoice_number")))
        add({
            **mark_row,
            "job_key": str(job.get("job_key") or mark_row.get("job_key") or "").strip(),
            "work": str(job.get("work") or "").strip(),
            "name": job.get("customer_name") or "",
            "job": job.get("job") or "",
            "invoice_numbers": numbers,
        })
    return found


def drop_settled_invoices(rows: list | None, settled: list | None) -> list:
    """Invoices whose job is settled. Used for the Owed tile when the flag is on."""
    kept = []
    active = [row for row in (settled or []) if settled_reason(row)]
    for row in rows or []:
        if isinstance(row, dict) and _invoice_in_settled(row, active):
            continue
        kept.append(row)
    return kept


def waiting_rows(settled: list | None) -> list[dict]:
    """Jobs marked paid, still waiting for a book transaction."""
    found = []
    for row in settled or []:
        if settled_reason(row) != "waiting":
            continue
        found.append({
            "job_key": str(row.get("job_key") or "").strip(),
            "work": str(row.get("work") or "").strip(),
            "name": " ".join(str(row.get("name") or row.get("customer_name") or "").split()),
            "job": " ".join(str(row.get("job") or "").split()),
        })
    found.sort(key=lambda item: (item["name"].casefold(), item["job"].casefold(), item["job_key"]))
    return found


def invoices_still_owed(rows: list | None, root: Path | None = None) -> list:
    """Drop invoices whose close.txt is settled. No write. Flag off returns the rows."""
    if not enabled():
        return list(rows or [])
    import invoice_book

    kept = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        year = str(row.get("date") or "")[:4]
        path = invoice_book.resolve_close_txt(
            str(row.get("job_key") or ""),
            work=str(row.get("work") or ""),
            year=year,
            root=root,
            create=False,
        )
        if path is not None and read_mark(path)["reason"]:
            continue
        kept.append(row)
    return kept


def tx_ids_in_book(book: Path, tx_ids) -> dict[str, bool]:
    """Whether each transaction id is in the book. Reads a copy. Writes nothing."""
    ids = parse_tx_ids(tx_ids, strict=True)
    try:
        found = {item.casefold() for item in _transaction_ids(Path(book))}
    except SettledMarkError:
        found = set()
    return {tx: tx.casefold() in found for tx in ids}


def income_credits(book: Path) -> list[dict]:
    """Income credits from a copy of the book. Amounts are positive dollars.

 A missing or unreadable book returns no credits. The book file is not written.
 """
    try:
        return _income_rows(Path(book))
    except SettledMarkError:
        return []


def render_job_mark(work_dir: Path, *, key_prefix: str) -> None:
    """Button and small form. Draws nothing when the flag is off."""
    if not enabled():
        return
    import streamlit as st

    from job_books import JobBooksError

    close = Path(work_dir) / "close.txt"
    current = read_mark(close)
    if current["reason"]:
        st.caption(tag_text(current["reason"]))
        if current["reason"] == "book":
            if st.button("Check book", key=f"{key_prefix}_check"):
                st.caption(_check_caption(work_dir, current["tx_ids"]))
        if current["reason"] == "waiting":
            suggest = form_defaults(close)
            prefill = suggest["tx"] or ", ".join(current["tx_ids"])
            with st.form(key=f"{key_prefix}_link"):
                tx = st.text_input("Book transaction", value=prefill)
                if st.form_submit_button("Link transaction"):
                    try:
                        link_tx(close, tx)
                    except (SettledMarkError, JobBooksError) as exc:
                        st.error(str(exc))
                    else:
                        st.rerun()
        if st.button("Undo", key=f"{key_prefix}_undo"):
            try:
                undo(close)
            except (SettledMarkError, JobBooksError) as exc:
                st.error(str(exc))
            else:
                st.rerun()
        return
    open_key = f"{key_prefix}_open"
    if st.button("Settle", key=f"{key_prefix}_open_btn"):
        st.session_state[open_key] = True
    if not st.session_state.get(open_key):
        return
    suggest = form_defaults(close)
    labels = [label for _code, label in REASONS]
    index = labels.index(suggest["label"]) if suggest["label"] in labels else None
    with st.form(key=f"{key_prefix}_form"):
        choice = st.radio("Reason", labels, index=index, horizontal=True)
        tx = st.text_input("Book transaction", value=suggest["tx"])
        note = st.text_input("Note", value=suggest["note"])
        if st.form_submit_button("Save"):
            try:
                mark(close, reason=choice or "", tx_ids=tx, note=note)
            except (SettledMarkError, JobBooksError) as exc:
                st.error(str(exc))
            else:
                st.session_state[open_key] = False
                st.rerun()


def _check_caption(work_dir: Path, tx_ids: list[str]) -> str:
    root = _root_from_work(work_dir)
    book = None
    if root is not None:
        import year_end_tax

        book, _note = year_end_tax.choose_book(root, _year_from_work(work_dir))
    if book is None:
        return "Book not found"
    found = tx_ids_in_book(book, tx_ids)
    if found and all(found.values()):
        return "Found"
    return "Missing"


def _root_from_work(work_dir: Path) -> Path | None:
    for parent in Path(work_dir).parents:
        if re.fullmatch(r"20\d{2}", parent.name):
            return parent.parent
    return None


def _year_from_work(work_dir: Path) -> int:
    for parent in Path(work_dir).parents:
        if re.fullmatch(r"20\d{2}", parent.name):
            return int(parent.name)
    return date.today().year


def _invoice_in_settled(row: dict, settled: list[dict]) -> bool:
    number = str(row.get("number") or "").strip()
    for item in settled:
        if same_job(row, item):
            return True
        if number and number in {str(n) for n in (item.get("invoice_numbers") or [])}:
            return True
    return False


def _code(value: object) -> str:
    text = " ".join(str(value or "").split()).casefold()
    return _LABEL_TO_CODE.get(text, "")


def _clean_note(note: object) -> str:
    text = " ".join(str(note or "").split())
    if len(text) > 240:
        text = text[:240].rstrip()
    return text


def _parse_lines(text: str) -> dict[str, str]:
    data: dict[str, str] = {}
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        data[key.strip()] = value.strip()
    return data


def _mark_from_lines(data: dict[str, str]) -> dict:
    code = _code(data.get(REASON_FIELD, ""))
    ids = parse_tx_ids(data.get(TX_FIELD, ""), strict=False)
    if code == "book" and not ids:
        code = ""
    if code not in _CODES:
        code = ""
    return {
        "reason": code,
        "tx_ids": ids,
        "note": _clean_note(data.get(NOTE_FIELD, "")),
        "job_key": str(data.get("job_key") or "").strip(),
    }


def _transaction_ids(book: Path) -> list[str]:
    ids, _credits = _read_book(book)
    return ids


def _income_rows(book: Path) -> list[dict]:
    _ids, credits = _read_book(book)
    return credits


def _read_book(book: Path) -> tuple[list[str], list[dict]]:
    book = Path(book)
    if not book.is_file():
        raise SettledMarkError("The GnuCash book was not found. Nothing was written.")
    with _book_copy(book) as copy:
        data = copy.read_bytes()
        if data.startswith(b"SQLite format 3"):
            return _read_sqlite(copy)
        if data[:2] == b"\x1f\x8b":
            data = gzip.decompress(data)
        if data.startswith(b"<?xml") or b"<gnc-v2" in data[:400] or b"<gnc:book" in data[:800]:
            return _read_xml(data.decode("utf-8"))
    raise SettledMarkError("This book is not a GnuCash file this check can read.")


@contextmanager
def _book_copy(source: Path) -> Iterator[Path]:
    """Copy, then yield the copy. The source is not opened and is not written."""
    import year_end_tax

    source = Path(source)
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    with tempfile.TemporaryDirectory(prefix="settled-book-") as folder:
        dest = Path(folder) / "book-copy.gnucash"
        if year_end_tax.is_live_gnucash_path(dest):
            raise SettledMarkError("Refusing to write the live GnuCash book.")
        year_end_tax._copy_book(source, dest)
        if hashlib.sha256(source.read_bytes()).hexdigest() != before:
            raise SettledMarkError("The book changed while it was copied. Nothing was written to it.")
        yield dest


def _connect_copy(path: Path) -> sqlite3.Connection:
    import year_end_tax

    if year_end_tax.is_live_gnucash_path(path):
        raise SettledMarkError("Refusing to open the live GnuCash book. A copy is required.")
    uri = "file:" + quote(path.resolve().as_posix(), safe="/") + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.execute("PRAGMA query_only = ON")
    return conn


def _read_sqlite(path: Path) -> tuple[list[str], list[dict]]:
    conn = _connect_copy(path)
    try:
        txs = conn.execute("SELECT guid, post_date, description FROM transactions").fetchall()
        accounts = conn.execute("SELECT guid, account_type FROM accounts").fetchall()
        splits = conn.execute(
            "SELECT tx_guid, account_guid, value_num, value_denom, memo FROM splits"
        ).fetchall()
    except sqlite3.Error as exc:
        raise SettledMarkError("The book could not be read. Nothing was written.") from exc
    finally:
        conn.close()
    posted = {row[0]: (str(row[1] or "")[:10], str(row[2] or "")) for row in txs}
    kinds = {row[0]: str(row[1] or "") for row in accounts}
    ids = [str(row[0]) for row in txs if row[0]]
    credits: list[dict] = []
    for tx_guid, account_guid, num, den, memo in splits:
        if str(kinds.get(account_guid) or "").upper() != "INCOME":
            continue
        shown = _income_credit(num, den)
        if shown is None:
            continue
        day, description = posted.get(tx_guid, ("", ""))
        credits.append({
            "tx_id": str(tx_guid or ""),
            "amount": f"{shown:.2f}",
            "date": day,
            "description": description,
            "memo": str(memo or ""),
            "customer": "",
        })
    return ids, credits


def _read_xml(text: str) -> tuple[list[str], list[dict]]:
    kinds: dict[str, str] = {}
    for block in _ACCOUNT_BLOCK.findall(text or ""):
        guid = _ACT_ID.search(block)
        kind = _ACT_TYPE.search(block)
        if guid and kind:
            kinds[guid.group(1)] = kind.group(1)
    ids: list[str] = []
    credits: list[dict] = []
    for block in _TX_BLOCK.findall(text or ""):
        tx = _TX_ID.search(block)
        tx_id = tx.group(1).strip() if tx else ""
        if tx_id:
            ids.append(tx_id)
        posted = _POSTED.search(block)
        day = posted.group(1).strip()[:10] if posted else ""
        desc = _TX_DESC.search(block)
        description = desc.group(1) if desc else ""
        for split in _SPLIT_BLOCK.findall(block):
            account = _SPLIT_ACCT.search(split)
            value = _SPLIT_VALUE.search(split)
            if not account or not value:
                continue
            if str(kinds.get(account.group(1)) or "").upper() != "INCOME":
                continue
            left, _, right = value.group(1).partition("/")
            shown = _income_credit(left, right or "1")
            if shown is None:
                continue
            memo = _SPLIT_MEMO.search(split)
            credits.append({
                "tx_id": tx_id,
                "amount": f"{shown:.2f}",
                "date": day,
                "description": description,
                "memo": memo.group(1) if memo else "",
                "customer": "",
            })
    return ids, credits


def _income_credit(num, den) -> Decimal | None:
    """Positive dollars when the income split is a credit. A debit returns None."""
    try:
        stored = Decimal(str(num).strip()) / Decimal(str(den).strip() or "1")
    except Exception:
        return None
    shown = money(-stored)
    if shown is None or shown <= 0:
        return None
    return shown
