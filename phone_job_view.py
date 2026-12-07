"""Phone job view, slice 1. Off until TRT_PHONE_JOB_VIEW=1.

Ed's on-site screen: today's jobs, the job, the punch list, and a signed
change order. Files stay in that job's work folder. The punch list is
punch_list.json. A signed change order is the same letter PDF and JSON the
desk writes under change-orders/. A real job also gets one draft row in the
change-order book. A TEST job does not. Nothing here writes customers.json
or mileage.json. A card pay link writes a deposit invoice when pay links
are on. A card link pays the picked open invoice. The amount cannot
be more than that invoice, and the extra does not spill. The 3% fee is
added on top, and the invoice is credited the applied amount only.
Service and extra work start their own invoice even when a contract is
open. They are refused if the request names a contract invoice. A
deposit goes on that contract's deposit invoice. With nothing open, the
card link starts a deposit. Deposit is the default. The payment screen
shows Contract, Paid to date, and Leftover. Leftover is max(0, contract
- cleared paid). Open contract invoices are that one list, and the
pay-link chrome sits on the open rows. Paid contract invoices fold
under Paid, newest first, and stay display only. There is not a second
Open invoices list. Service and extra invoices stay on Other work.
One open contract invoice is selected. Tap another open contract row
to select it. Logging cash, check, or a wallet pays that invoice. Spill stays
inside the picked contract: a draw stays on progress, final, and change,
a deposit stays on deposit invoices, and service or extra work stays on
its own invoices. Money past that lane is refused, and nothing is
logged. That leftover is not a credit. Log starts a deposit, a service
invoice, or an extra-work invoice when that is what the payment says.
A change order can take a payment inside its contract. Naming an
invoice when nothing is open is refused.
After Log, the result has one applied-to line for each invoice the
payment hit. A payment that covers an invoice updates close.txt paid
the same way the desk does. Nothing here posts GnuCash or marks the
job Done.

The same client id filed twice is one save, in field-sync.json. That is the
same record the desk uses. The phone can queue a punch check, a change
order, a deposit, or a logged payment with no signal and send it again later.

Deposit, not ready is the card section when pay links are off. It does not
take a card payment. Call and directions
hide for a customer on the do-not-follow list. That is the same list Follow-ups
uses. People on your do-not-follow list can be added or removed there.
A phone number, an email, and a job folder do not hide those links. This
screen does not email or text. Work before 2026 is not listed. A sync for a
missing job folder is refused and does not create one. A signed change
order PDF is US Letter.

The Jobs list and Today show the newest activity first. A card with no
last activity stays at the bottom. The same time keeps job key, then work.

TRT_PHONE_BOARD_V2 stays off until the shop turns it on. Off, the list is
one card per work folder, and a job with no saved name shows the folder key.
On, one job folder for a year is one card. Other work folders for that job
are named on the card. A work folder that is a pasted formula line is not
its own card and is not the title. A folder key such as Last_street fills
the name and phone from the customer list when one customer has that last
name, or when the house number picks one of them. Address fills only when
the house number or street agrees; a house-number clash leaves address
blank so a home listing does not replace the job site. A one-letter
last-name difference fills only when the house number and the street both
match. Folders whose whole key is noise (Customers-info) stay off the
board. The sample list with Pat Lee shows only when the address has
?demo=1.

The screen Ed opens is the Streamlit page on this computer, at
/app/static/phone-view/. The job list and the punch save are on that same
server. They are not the lab API, and they do not use its token.

The bottom tabs are Jobs, On site, Payment, Change, and Mileage. On site
is the punch list. Payment is a card pay link for the picked type and Log cash, check,
or wallet. Log pays open invoices unless Deposit is picked, and the phone
shows each applied-to line. Change is the signed change order. A card is_test is true when
the job key, last name, customer name, or work folder starts with TEST.
The TEST badge and the payment block read that field. A TEST job does not
take a payment. A smoke job that does not start with TEST still shows
Log cash, check, or wallet, and the card link when pay links are on.

When the lab training board is on, the phone list and the desk Today,
Jobs, and Customers lists hide real customers. ESTIMATOR_LAB turns that
on. TRT_LAB_TRAINING=0 turns it off so the full realcopy board shows.
Nothing is deleted.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import urlencode

import directions_link
import followups
import job_ops
import lab_training
import payment_help
import phone_job
import receipt_capture
import saved_estimates
from job_books import job_lock
from test_paths import job_is_test

PHONE_TODAY_CAPTION = (
    "Jobs scheduled or on site today. "
    "Desk Today is leads, money owed, and follow-ups."
)

FIRST_YEAR = followups.FIRST_WORK_YEAR
CHANGE_DIR = "change-orders"
MAX_BATCH = 30
BOARD_PATH = "/phone-view/board"
SYNC_PATH = "/phone-view/sync"
PAGE_DIR = "/app/static/phone-view"
PAGE_PATH = PAGE_DIR + "/index.html"


class PhoneViewError(Exception):
    """The phone screen could not do that. The message is safe to show."""


def board_v2_enabled() -> bool:
    """Phone board match and collapse. Off until TRT_PHONE_BOARD_V2 is on.

 yes, true, on, or 1 turn it on. Unset leaves one card per work folder
 and does not look up a folder key in the customer list.
 """
    import env_switch

    return env_switch.on("TRT_PHONE_BOARD_V2")


def view_enabled() -> bool:
    """Phone job view stays off until the shop turns it on.

 Set TRT_PHONE_JOB_VIEW to yes, true, on, or 1 and restart. Anything else,
 including a blank value, leaves the page, the routes, and the desktop list off.
 """
    import env_switch

    return env_switch.on("TRT_PHONE_JOB_VIEW")


def call_blocked(name: object = None, *, root: str = "", exclude: object = None) -> bool:
    """True when this customer is on the do-not-follow list.

 The list is the one Follow-ups saves. People on your do-not-follow list
 are skipped. Ed can change it. A phone number, an email, and a job folder
 are not checked.
 """
    if exclude is None:
        exclude = followups.load_settings(root=_books_root(root)).get("exclude")
    return followups.excluded_person(name, exclude)


def _clip(value: object, limit: int) -> str:
    return phone_job._clip(value, limit)


def _year_ok(year: object) -> bool:
    text = str(year or "").strip()
    return text.isdigit() and int(text) >= FIRST_YEAR


def _status_line(rec: dict) -> str:
    if rec.get("invoice_only") and rec.get("payment_status"):
        return str(rec.get("payment_status"))
    # QS-79 (T&D pass 3, Nov 23, 2026): the phone Jobs word is the desk Status select's word, from the saved status
    # (saved_estimates.job_status_word). Not the pipeline stage, and not the books (money has its own lines).
    return saved_estimates.job_status_word(rec.get("status"))


def _scope(rec: dict) -> str:
    job = _clip(rec.get("job"), 400)
    if job:
        return job
    bits: list[str] = []
    for item in rec.get("items") or []:
        if not isinstance(item, dict):
            continue
        text = _clip(item.get("description") or item.get("name"), 160)
        if text:
            bits.append(text)
        if len(bits) == 3:
            break
    return "; ".join(bits)[:400]


def _digits(phone: str) -> str:
    keep = []
    for index, ch in enumerate(phone):
        if ch.isdigit() or (ch == "+" and index == 0):
            keep.append(ch)
    return "".join(keep)


def _tel(phone: str) -> str:
    digits = _digits(phone)
    count = digits[1:] if digits.startswith("+") else digits
    if len(count) < 7:
        return ""
    return f"tel:{digits}"


def _home_addresses() -> dict[str, str]:
    """Customer Address field by name. Read only. A missing file is no addresses."""
    try:
        import customer_store

        rows = customer_store.load_customers()
    except Exception:
        return {}
    found: dict[str, str] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = " ".join(str(row.get("name") or "").split()).casefold()
        if not name or name in found:
            continue
        found[name] = str(row.get("address") or "")
    return found


def _row_id(rec: dict) -> tuple[str, str, str]:
    return (
        str(rec.get("job_key") or "").strip(),
        str(rec.get("year") or "").strip(),
        str(rec.get("work") or "").strip(),
    )


def _in_scope(rec: dict) -> bool:
    key, year, _work = _row_id(rec)
    if not key or not _year_ok(year):
        return False
    return True


def _punch(job_key: str, year: str, work: str, *, root: str = "") -> list[dict]:
    if not work:
        return []
    try:
        _base, folder = phone_job.locate_work_dir(job_key, year=year, work=work, root=root)
    except phone_job.PhoneJobError:
        return []
    if not folder.is_dir():
        return []
    return job_ops.load_punch_list(folder)


def _photo_href(job_key: str, year: str, work: str) -> str:
    """The desk has no On site page. Job photos stay in the job folder."""
    del job_key, year, work
    return ""


def _receipt_href(job_key: str, year: str, work: str) -> str:
    if not receipt_capture.receipts_enabled() or not work:
        return ""
    return "/?" + urlencode(
        {
            "page": "Receipts",
            "job_key": job_key,
            "year": str(year),
            "work": work,
        }
    )


_STREET_WORDS = {
    "st",
    "street",
    "ave",
    "avenue",
    "rd",
    "road",
    "dr",
    "drive",
    "ln",
    "lane",
    "blvd",
    "boulevard",
    "ct",
    "court",
    "way",
    "pkwy",
    "parkway",
    "hwy",
    "highway",
    "pa",
    "nj",
    "philadelphia",
}
_NAME_SUFFIXES = {"sr", "jr", "ii", "iii", "iv", "esq"}
_KEY_NOISE = {
    "customer",
    "customers",
    "info",
    "job",
    "jobs",
    "test",
    "overhead",
    "formula",
    "systems",
    "estimate",
    "invoice",
}
_DATE_STAMP = re.compile(r"20\d{6}")


def _garbage_work(name: object) -> bool:
    """True when a work folder name is a pasted formula line.

 kitchen and job2-kitchen stay. A folder is garbage when the name says
 formula and also has a dollar amount or an 8-digit date stamp
 (20260920), or when it has both the stamp and a dollar amount.
 """
    text = " ".join(str(name or "").split())
    if not text:
        return False
    low = text.casefold()
    stamp = _DATE_STAMP.search(low) is not None
    money = "$" in text
    if "formula" in low and (money or stamp):
        return True
    return bool(stamp and money)


def _name_words(value: object) -> list[str]:
    return re.findall(r"[A-Za-z][A-Za-z'-]*", str(value or ""))


def _last_token(value: object) -> str:
    """Last name word. A suffix such as Sr drops. Short and noise words do not count."""
    words = _name_words(re.sub(r"\([^)]*\)", " ", str(value or "")))
    while words and words[-1].casefold() in _NAME_SUFFIXES:
        words.pop()
    if not words:
        return ""
    last = words[-1].casefold()
    if len(last) < 3 or last in _KEY_NOISE:
        return ""
    return last


def _key_last(job_key: object) -> str:
    """Last name from a Last_street folder. Customers-info and other noise keys are blank."""
    text = " ".join(str(job_key or "").split())
    head, sep, _rest = text.partition("_")
    source = head if sep else text
    bits = _name_words(source)
    if not bits or any(bit.casefold() in _KEY_NOISE for bit in bits):
        return ""
    last = bits[-1].casefold()
    if len(last) < 3 or last in _KEY_NOISE:
        return ""
    return last


def _noise_job_key(job_key: object) -> bool:
    """True for non-job folders such as Customers-info.

 Hyphenated keys split into name words. When every word is in _KEY_NOISE,
 the folder is not a customer job and stays off the phone board.
 """
    raw = " ".join(str(job_key or "").split())
    if not raw:
        return True
    bits = _name_words(raw.replace("-", " ").replace("_", " "))
    if not bits:
        return True
    return all(bit.casefold() in _KEY_NOISE for bit in bits)


def _place_tokens(text: object) -> set[str]:
    found: set[str] = set()
    for part in re.split(r"[^A-Za-z0-9]+", str(text or "")):
        if not part:
            continue
        low = part.casefold()
        if not part.isdigit() and low in _STREET_WORDS:
            continue
        if len(part) == 1 and not part.isdigit():
            continue
        found.add(low)
    return found


def _key_places(job_key: object) -> set[str]:
    text = str(job_key or "")
    if "_" not in text:
        return set()
    return _place_tokens(text.split("_", 1)[1])


def _edit_distance(left: str, right: str, limit: int = 1) -> int:
    """Edits between two last names. Stops once the gap is past the limit."""
    if left == right:
        return 0
    if abs(len(left) - len(right)) > limit:
        return limit + 1
    prev = list(range(len(right) + 1))
    for i, ca in enumerate(left, 1):
        cur = [i]
        row_min = cur[0]
        for j, cb in enumerate(right, 1):
            cost = 0 if ca == cb else 1
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost))
            if cur[-1] < row_min:
                row_min = cur[-1]
        if row_min > limit:
            return limit + 1
        prev = cur
    return prev[-1]


def _agree_place(row: dict, places: set[str]) -> dict | None:
    """One last-name hit. A different house number is not that person."""
    if not places:
        return row
    addr = _place_tokens(row.get("address") or "")
    if not addr:
        return row
    folder_nums = {token for token in places if token.isdigit()}
    addr_nums = {token for token in addr if token.isdigit()}
    if folder_nums and addr_nums and not (folder_nums & addr_nums):
        return None
    if addr & places:
        return row
    return None


def _best_place(rows: list[dict], places: set[str]) -> dict | None:
    """The customer whose address shares the most folder tokens. A tie matches nobody."""
    if not places:
        return None
    scored: list[tuple[int, dict]] = []
    for row in rows:
        overlap = _place_tokens(row.get("address") or "") & places
        if overlap:
            scored.append((len(overlap), row))
    if not scored:
        return None
    scored.sort(key=lambda item: item[0], reverse=True)
    if len(scored) == 1 or scored[0][0] > scored[1][0]:
        return scored[0][1]
    return None


def _needs_customer_name(name: str, job_key: str) -> bool:
    """True when the card would show a folder key or only the folder last name."""
    raw = " ".join(str(name or "").split())
    key = " ".join(str(job_key or "").split())
    if not raw or raw.casefold() == key.casefold() or "_" in raw:
        return True
    key_last = _key_last(key)
    return bool(key_last and " " not in raw and raw.casefold() == key_last)


def _match_customer(job_key: str, shown: str, customers: list[dict]) -> dict | None:
    """One customer for this folder key. Blank when the list does not pick one person.

 One exact last-name hit is that person for name and phone, even when the
 house number on the folder disagrees with the customer address (a second
 property). Address fill is gated separately. Several people with that
 last name need the house number or the street from the folder key. A
 one-letter difference (Sample and Sample) counts only when the house
 number and a street word both sit on that customer's address, and only
 when nobody has the exact spelling.
 """
    last = _key_last(job_key) if _needs_customer_name(shown, job_key) else _last_token(shown)
    if not last:
        last = _key_last(job_key)
    if not last:
        return None
    places = _key_places(job_key)
    exact: list[dict] = []
    near: list[dict] = []
    for row in customers:
        if not isinstance(row, dict):
            continue
        row_last = _last_token(row.get("name") or "")
        if not row_last:
            continue
        if row_last == last:
            exact.append(row)
        elif (
            len(last) >= 5
            and len(row_last) >= 5
            and _edit_distance(last, row_last) == 1
        ):
            near.append(row)
    if len(exact) == 1:
        # Unique last name: identity for name/phone even when house numbers clash.
        return exact[0]
    if len(exact) > 1:
        return _best_place(exact, places)
    digits = {token for token in places if token.isdigit()}
    words = {token for token in places if not token.isdigit() and len(token) >= 3}
    if not digits or not words:
        return None
    hits: list[dict] = []
    for row in near:
        addr = _place_tokens(row.get("address") or "")
        addr_words = {token for token in addr if not token.isdigit()}
        if digits & addr and words & addr_words:
            hits.append(row)
    if len(hits) == 1:
        return hits[0]
    return _best_place(hits, places) if len(hits) > 1 else None


def _load_customer_rows() -> list[dict]:
    """Customer list for a phone card. Read only. A missing file is nobody."""
    try:
        import customer_store

        rows = customer_store.load_customers()
    except Exception:
        return []
    return [row for row in rows if isinstance(row, dict)]


def _reach_with_customer(rec: dict, reach: dict, customers: list[dict]) -> dict:
    """Fill a blank name, phone, or address from one customer. Does not write the list.

 Address fills only when the folder place agrees with the customer row.
 A house-number clash leaves address blank so a home listing does not
 replace the job site.
 """
    name = " ".join(str(reach.get("name") or "").split())
    phone = " ".join(str(reach.get("phone") or "").split())
    address = str(reach.get("address") or "").strip()
    key = str(rec.get("job_key") or "").strip()
    if not _needs_customer_name(name, key):
        return {"name": name, "phone": phone, "address": address}
    match = _match_customer(key, name, customers)
    if not match:
        return {"name": name, "phone": phone, "address": address}
    matched = " ".join(str(match.get("name") or "").split())
    if matched:
        name = matched
    if not phone:
        phone = " ".join(str(match.get("phone") or "").split())
    if not address:
        places = _key_places(key)
        if _agree_place(match, places) is not None:
            address = str(match.get("address") or "").strip()
    return {"name": name, "phone": phone, "address": address}


def _collapse_job_works(rows: list[dict], today_ids: set[tuple[str, str, str]]) -> list[dict]:
    """One card per job folder and year.

 Sibling work folders fold onto the primary work. The primary is a work
 on today's list when any sibling is, otherwise the latest activity.
 A garbage work name is never the primary when another work exists, and
 it is left off the card title. Punch items still file in the primary folder.
 """
    groups: dict[tuple[str, str], list[dict]] = {}
    order: list[tuple[str, str]] = []
    for rec in rows:
        ident = (str(rec.get("job_key") or "").strip(), str(rec.get("year") or "").strip())
        if ident not in groups:
            groups[ident] = []
            order.append(ident)
        groups[ident].append(rec)
    folded: list[dict] = []
    for ident in order:
        folded.append(_primary_work(groups[ident], today_ids))
    return folded


def _primary_work(group: list[dict], today_ids: set[tuple[str, str, str]]) -> dict:
    def rank(rec: dict) -> tuple:
        work = str(rec.get("work") or "")
        when = rec.get("last_activity")
        stamp = when.timestamp() if isinstance(when, datetime) else 0
        return (
            not _garbage_work(work),
            _row_id(rec) in today_ids,
            stamp,
        )

    primary = max(group, key=rank)
    merged = dict(primary)
    merged["_member_ids"] = [_row_id(rec) for rec in group]
    for rec in group:
        if _garbage_work(rec.get("work")):
            continue
        for field in ("customer_name", "customer_phone", "customer_address", "last_name"):
            if not str(merged.get(field) or "").strip() and str(rec.get(field) or "").strip():
                merged[field] = rec.get(field)
    clean: list[str] = []
    for rec in group:
        work = str(rec.get("work") or "").strip()
        if work and not _garbage_work(work) and work not in clean:
            clean.append(work)
    primary_work = str(primary.get("work") or "").strip()
    ordered: list[str] = []
    if primary_work and primary_work in clean:
        ordered.append(primary_work)
    for work in clean:
        if work not in ordered:
            ordered.append(work)
    if len(ordered) > 1:
        merged["_work_label"] = ", ".join(ordered)
    elif not ordered:
        merged["_work_label"] = "Job"
    return merged


def _invoice_rows(root: str) -> list:
    """Invoice rows already on disk. A missing book is an empty list.

 Opening the phone list does not create the invoice book.
 """
    base = _data_root(root)
    if base is None:
        return []
    path = Path(base) / "_SYSTEM" / "invoice-book.json"
    if not path.is_file():
        return []
    import invoice_book

    try:
        book = invoice_book.read_book(root=Path(base))
    except Exception:
        return []
    rows = book.get("rows") if isinstance(book, dict) else None
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]



def _test_books_on() -> bool:
    """ (Ed, Nov 21, 10:58 PM ET): the phone reads the TEST books only on the lab training board. Off on live."""
    try:
        return bool(lab_training.training_board_on())
    except Exception:
        return False


def _test_books_root_for(job_key: object) -> Optional[Path]:
    """The TEST books root for a TEST job on the training board; None otherwise (every real job, and live)."""
    if not _test_books_on() or not job_is_test(str(job_key or "")):
        return None
    try:
        import invoice_book

        return invoice_book.test_books_root(create=False)
    except Exception:
        return None


def _test_book_jobs(listed: list[dict], root: str) -> list[dict]:
    """P4 test setup (Ed, Nov 22, 7:51 AM ET, ): on the lab switch, a TEST job that has T- invoices in the TEST
 books but no estimate gets an invoice-only phone card, one per job and work folder. Read only, from the TEST
 invoice books. A job already listed (it has an estimate) keeps its own card. Void-only jobs and non-TEST keys
 are left out. Off the switch: nothing (live never lists them). The desk Jobs list (saved_estimates.list_jobs) is
 not changed."""
    if not _test_books_on():
        return []
    have = {_row_id(rec) for rec in listed}
    have_keys = {(str(rec.get("job_key") or "").strip(), str(rec.get("work") or "").strip()) for rec in listed}
    groups: dict[tuple[str, str, str], list[dict]] = {}
    for row in _test_book_rows(root):
        key = str(row.get("job_key") or "").strip()
        work = str(row.get("work") or "").strip()
        year = str(row.get("date") or "")[:4]
        if not key or not work or not job_is_test(key) or str(row.get("status") or "").casefold() == "void":
            continue
        groups.setdefault((key, year, work), []).append(row)
    test_root = _test_books_root_for_key_any()
    out: list[dict] = []
    for (key, year, work), rows in sorted(groups.items()):
        if (key, year, work) in have or (key, work) in have_keys or not _year_ok(year):
            continue
        status = "won"
        if test_root is not None:
            try:
                import job_books

                folder = _find_folder(key, year, work, root=str(test_root))
                fields = job_books.read_close_txt(folder / "close.txt") if folder is not None else {}
                if str(fields.get("status") or "").casefold() == "closed":
                    status = "closed"
            except Exception:
                pass
        days = sorted(str(r.get("paid_date") or r.get("date") or "")[:10] for r in rows)
        try:
            when = datetime.fromisoformat(days[-1]) if days and days[-1] else datetime.now().replace(microsecond=0)
        except ValueError:
            when = datetime.now().replace(microsecond=0)
        name = " ".join(key.replace("-", " ").replace("_", " ").split())    # e.g. "TEST Close Rule"; no contact data
        latest = max(rows, key=lambda r: str(r.get("date") or ""))
        out.append({
            "xlsx": str(latest.get("xlsx_path") or ""), "snapshot": {"status": status, "stage": status,
                                                                     "customer_name": name, "job_key": key,
                                                                     "work": work, "year": year},
            "job_key": key, "work": work, "year": year, "last_name": "", "customer_name": name,
            "customer_address": "", "job": "", "items": [], "total": None, "status": status, "stage": status,
            "has_invoice": True, "invoices": [str(r.get("xlsx_path") or "") for r in rows if r.get("xlsx_path")],
            "last_activity": when, "created_at": when, "follow_up_on": None, "start_on": None, "est_days": 0,
            "crew": "", "customer_phone": "", "note": "", "lead_stub": False, "invoice_only": True,
            "payment_status": "", "test_books_job": True,
        })
    return out


def _test_books_root_for_key_any() -> Optional[Path]:
    try:
        import invoice_book

        return invoice_book.test_books_root(create=False)
    except Exception:
        return None


NOTHING_OWED_REFUSAL = "Nothing owed on this job. Nothing was logged."


def _nothing_owed_job(job_key: str, year: str, work: str, root: str) -> bool:
    """: on the lab switch, a job that is closed (close.txt) with no invoice still open owes nothing, so a phone
 payment on it is refused. ``root`` is the books root its close.txt and invoices live in (the TEST books root for
 a TEST job). Always False off the switch."""
    if not _test_books_on():
        return False
    rows = _invoice_rows(root) + _test_book_rows(root)
    try:
        return _paid_closed(job_key, year, work, root, rows)
    except Exception:
        return False


def _test_book_paths(root: str) -> list[Path]:
    """The TEST invoice books: the books root's and the TEST root's. Empty off the training board."""
    if not _test_books_on():
        return []
    paths: list[Path] = []
    base = _data_root(root)
    if base is not None:
        paths.append(Path(base) / "_SYSTEM" / "invoice-book-test.json")
    try:
        import invoice_book

        paths.append(invoice_book.test_books_root(create=False) / "_SYSTEM" / "invoice-book-test.json")
    except Exception:
        pass
    return paths


def _test_book_rows(root: str) -> list:
    """ step 1: the T- rows of the TEST invoice books, read only, each number once."""
    rows: list = []
    seen: set[str] = set()
    for path in _test_book_paths(root):
        if not path.is_file():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for row in (raw.get("rows") if isinstance(raw, dict) else None) or []:
            number = str((row or {}).get("number") or "").strip()
            if isinstance(row, dict) and number.upper().startswith("T-") and number not in seen:
                seen.add(number)
                rows.append(row)
    return rows

def _paid_caption(rows: list, job_key: str, work: str, year: str) -> str:
    """Paid to date for this job. Blank when the job has no invoice."""
    if not rows:
        return ""
    import pay_rules

    figures = pay_rules.contract_money(rows, job_key=job_key, work=work, year=year)
    if figures.status == "none":
        return ""
    return f"${figures.paid:.2f}"


def _open_invoice_pool(rows: list, *, job_key: str, work: str, year: object) -> list[dict]:
    """Open invoices for this job that still have a balance, oldest non-deposit first.

 A $N balance is not open, so New invoice can start another one.
 Service, final, progress, change, and any other non-deposit type come
 first. An open deposit stays on the list after those.
 """
    import pay_rules

    return pay_rules.open_pool(rows, job_key=job_key, work=work, year=year)


def _open_invoice(rows: list, *, job_key: str, work: str, year: object) -> Optional[dict]:
    """Oldest open non-deposit, or the oldest deposit when that is all."""
    pool = _open_invoice_pool(rows, job_key=job_key, work=work, year=year)
    return pool[0] if pool else None


def _open_invoice_summary(rows: list, *, job_key: str, work: str, year: object) -> dict:
    """Open invoices in payment order, plus the total still owed on them."""
    import pay_rules

    state = pay_rules.picker_state(rows, anchors=[(job_key, work, year)])
    by_number = {str(row.get("number")): row for row in rows if isinstance(row, dict)}
    items = []
    for item in state["invoices"]:
        source = by_number.get(str(item["number"])) or {}
        items.append(
            {
                "number": item["number"],
                "type": item["type"],
                "balance": item["balance"],
                "due_label": item.get("due_label") or "",
                "link_paid": pay_rules.link_payment_recorded(source),
                "bank_status": str(source.get("bank_status") or ""),
                "card_url": str(source.get("pay_link_card") or ""),
                "ach_url": str(source.get("pay_link_ach") or ""),
                "link_expires": str(source.get("pay_link_card_expires") or ""),
            }
        )
    return {
        "open_invoices": items,
        "open_total": state["open_total"],
        "prepick": state["prepick"],
    }


def _deposit_gate() -> dict:
    """Whether Create pay link can run. The key itself is never returned."""
    import stripe_pay

    status = stripe_pay.pay_links_status()
    ready = bool(status.get("enabled"))
    reason = "" if ready else str(status.get("reason") or "Pay links are off.")
    return {"deposit_ready": ready, "deposit_reason": reason}


def _has_estimate_workbook(job_key: str, year: str, work: str, *, root: str = "") -> bool:
    """True when this work folder has a saved estimate spreadsheet.

 A lead stub and a service-call folder with only an invoice are not
 estimates. A closed estimate job stays Paid. A closed job with no
 estimate shows Done.
 """
    folder = _find_folder(job_key, year, work, root=root)
    if folder is None:
        return False
    estimates = folder / "estimates"
    if not estimates.is_dir():
        return False
    try:
        names = list(estimates.glob("*.xlsx"))
    except OSError:
        return False
    for path in names:
        if not path.is_file() or path.is_symlink() or path.name.startswith("."):
            continue
        if path.name.casefold().endswith(".emc.xlsx"):
            continue
        return True
    return False


def books_closed(key: str, year: str, work: str, *, root: str = "", invoice_rows=None) -> bool:
    """QS-79: the books closed this job (close.txt status=closed, nothing open). Read only. A TEST job reads its
 TEST books when the training board keeps them, the same root the phone card uses."""
    try:
        test_root = _test_books_root_for(key)
        return _paid_closed(key, year, work, str(test_root) if test_root else root, invoice_rows)
    except Exception:
        return False


def _paid_closed(key: str, year: str, work: str, root: str, invoice_rows) -> bool:
    """True when close.txt is closed and no invoice on this job is still open."""
    folder = _find_folder(key, year, work, root=root)
    if folder is None:
        return False
    import job_books
    import pay_rules

    fields = job_books.read_close_txt(folder / "close.txt")
    if str(fields.get("status") or "").casefold() != "closed":
        return False
    anchor = pay_rules.screen_key(key, work, year)
    for row in invoice_rows or []:
        if isinstance(row, dict) and pay_rules._same_contract(row, anchor) and pay_rules._open_balance(row):
            return False
    return True


def _card(
    rec: dict,
    *,
    today: bool,
    root: str = "",
    exclude: object = None,
    homes: dict | None = None,
    customers: list | None = None,
    invoice_rows: list | None = None,
) -> dict:
    key, year, work = _row_id(rec)
    reach = saved_estimates.job_reach(rec)
    if customers is not None:
        reach = _reach_with_customer(rec, reach, customers)
    name = _clip(reach.get("name") or rec.get("customer_name") or rec.get("last_name") or key, 120)
    phone_raw = reach.get("phone") or rec.get("customer_phone")
    blocked = call_blocked(name, root=root, exclude=exclude)
    saved_name = _clip(rec.get("customer_name") or rec.get("last_name") or "", 120)
    if (
        customers is not None
        and saved_name
        and saved_name.casefold() != name.casefold()
    ):
        blocked = blocked or call_blocked(saved_name, root=root, exclude=exclude)
    phone = "" if blocked else _clip(phone_raw, 40)
    site = reach.get("address") or rec.get("customer_address")
    home = "" if blocked else (homes or {}).get(name.casefold(), "")
    # Customer list home is not the job site when the folder house number clashes.
    if (
        home
        and customers is not None
        and not str(site or "").strip()
        and _agree_place({"address": home}, _key_places(key)) is None
    ):
        home = ""
    address = directions_link.chosen_address(
        site_address=site,
        customer_address=home,
    )
    import training_privacy as _tp

    masked = _tp.address(address)
    if masked != address:
        # QS-80: the training board shows no real street, and no Maps link that carries one.
        address, blocked_maps = masked, True
    else:
        blocked_maps = False
    card = {
        "job_key": key,
        "year": year,
        "work": work,
        "customer_name": name,
        "status": _status_line(rec),
        "address": address,
        "phone": phone,
        "tel": "" if blocked else _tel(phone),
        "maps": "" if (blocked or blocked_maps) else directions_link.directions_url(address),
        "scope": _scope(rec),
        "call_blocked": blocked,
        "today": bool(today),
        "punch": _punch(key, year, work, root=root),
        "photo_href": _photo_href(key, year, work),
        "receipt_href": _receipt_href(key, year, work),
        "change_orders": _signed_rows(_find_folder(key, year, work, root=root)),
        "paid_to_date": _paid_caption(invoice_rows or [], key, work, year),
        "contract_total": "",
        "leftover": "",
        "last_purpose": "",
        "credit_owed": "0.00",
        "credit_owed_label": "",
        "customer_credit": "0.00",
        "customer_credit_label": "",
        "cleared_paid": "0.00",
        "open_invoices": [],
        "open_total": "0.00",
        "prepick": "",
        "job_number": str(rec.get("job_number") or "").strip(),
        "not_billed": "",
        "other_jobs": [],
        "other_work": [],
        "contract_invoices": [],
        "is_test": job_is_test(
            key,
            rec.get("last_name"),
            rec.get("customer_name"),
            name,
            work,
            rec.get("_work_label"),
        ),
    }
    when = rec.get("last_activity")
    if isinstance(when, datetime):
        card["last_activity"] = when.isoformat(timespec="seconds")
    elif isinstance(when, date):
        card["last_activity"] = when.isoformat()
    label = str(rec.get("_work_label") or "").strip()
    if label:
        card["work_label"] = label
    test_root = _test_books_root_for(key)      #: a TEST job's money is in the TEST books (training board)
    try:
        summary = phone_job.schedule_summary(key, year=year, work=work, root=str(test_root) if test_root else root)
    except Exception:
        summary = {}
    if isinstance(summary, dict):
        card["contract_total"] = str(summary.get("contract_total") or "")
        #"service" when the contract figure is the service-invoice stand-in, so the phone says Billed.
        card["contract_source"] = str(summary.get("contract_source") or "")
        card["leftover"] = str(summary.get("leftover") or "")
        card["last_purpose"] = str(summary.get("last_purpose") or "")
        card["credit_owed"] = str(summary.get("credit_owed") or "0.00")
        card["credit_owed_label"] = str(summary.get("credit_owed_label") or "")
        card["customer_credit"] = str(summary.get("customer_credit") or "0.00")
        card["customer_credit_label"] = str(summary.get("customer_credit_label") or "")
        card["not_billed"] = str(summary.get("not_billed") or "")
        cleared = str(summary.get("paid_to_date") or "").strip()
        if cleared:
            card["cleared_paid"] = cleared
    try:
        import pay_rules

        face = pay_rules.board_face(
            invoice_rows or [],
            job_key=key,
            work=work,
            year=year,
            root=root,
        )
    except Exception:
        face = {}
    flag = str(face.get("credit_flag") or "").strip()
    if flag:
        card["credit_flag_label"] = flag
    try:
        opened = _open_invoice_summary(
            invoice_rows or [], job_key=key, work=work, year=year
        )
    except Exception:
        opened = {"open_invoices": [], "open_total": "0.00"}
    card["open_invoices"] = list(opened.get("open_invoices") or [])
    card["open_total"] = str(opened.get("open_total") or "0.00")
    card["prepick"] = str(opened.get("prepick") or "")
    try:
        import pay_rules

        card["other_work"] = pay_rules.other_work(
            invoice_rows or [],
            job_key=key,
            work=work,
            year=year,
        )
        card["contract_invoices"] = pay_rules.contract_invoices(
            invoice_rows or [],
            job_key=key,
            work=work,
            year=year,
        )
    except Exception:
        card["other_work"] = []
        card["contract_invoices"] = []
    closed_paid = _paid_closed(key, year, work, str(test_root) if test_root else root, invoice_rows)
    if closed_paid:
        # QS-79: closed and paid in the books is a money fact ("Nothing owed", Paid to date); the status word is the
        # effective status, Closed (ET review of 6686c12), the same word the desk card and Status select read.
        card["status"] = saved_estimates.job_status_word(rec.get("status"), books_closed=True)
        card["paid_in_books"] = True
        if _has_estimate_workbook(key, year, work, root=root):
            card["books_word"] = "Paid"
        else:
            card["books_word"] = "Done"
        if _test_books_on():
            # (Ed, Nov 22, 6:03 AM ET): closed and owing $N, so the phone shows "Nothing owed" instead of
            # the card link and the Log form. Lab switch only, so live never sets the field; company and TEST
            # cards alike.
            card["nothing_owed"] = True
    return card


def _card_today(rec: dict, today_ids: set[tuple[str, str, str]]) -> bool:
    members = rec.get("_member_ids")
    if not members:
        return _row_id(rec) in today_ids
    return any(tuple(item) in today_ids for item in members)


def _find_folder(job_key: str, year: str, work: str, *, root: str = "") -> Optional[Path]:
    if not job_key or not work:
        return None
    try:
        _base, folder = phone_job.locate_work_dir(job_key, year=year, work=work, root=root)
    except phone_job.PhoneJobError:
        return None
    if folder.is_dir():
        return folder
    return None


def _one_per_work(rows: list[dict]) -> list[dict]:
    chosen: dict[tuple[str, str, str], dict] = {}
    for rec in rows:
        if not _in_scope(rec):
            continue
        ident = _row_id(rec)
        prior = chosen.get(ident)
        if prior is None:
            chosen[ident] = rec
            continue
        prior_when = prior.get("last_activity")
        this_when = rec.get("last_activity")
        if isinstance(this_when, datetime) and (
            not isinstance(prior_when, datetime) or this_when >= prior_when
        ):
            chosen[ident] = rec
    return list(chosen.values())


def _worked_days(rec: dict) -> list[date]:
    """Crew days already marked on this job. Missing files yield nothing."""
    raw = rec.get("xlsx")
    if not raw:
        return []
    try:
        folder = job_ops.work_folder_from_xlsx(Path(raw))
    except (OSError, ValueError):
        return []
    found: list[date] = []
    for value in job_ops.load_work_dates(folder):
        parsed = saved_estimates.parse_follow_up_on(value)
        if parsed is not None:
            found.append(parsed)
    return found


def _activity_on(rec: dict, day: date) -> bool:
    activity = rec.get("last_activity")
    if isinstance(activity, datetime) and activity.date() == day:
        return True
    if isinstance(activity, date) and not isinstance(activity, datetime) and activity == day:
        return True
    return False


def _scheduled_today(rec: dict, day: date) -> bool:
    """On site today: a planned day, a start date, a crew day, or a lead saved today.

 A priced job that was only saved today stays off this list. The Jobs
 calendar already shows that save. A lead has no plan, so the save date
 is the day Ed wrote it down.
 """
    if saved_estimates.normalize_status(rec.get("status")) != "lost":
        for planned in saved_estimates.planned_dates(rec.get("start_on"), rec.get("est_days")):
            if planned == day:
                return True
        start = saved_estimates.parse_follow_up_on(rec.get("start_on"))
        if start == day:
            return True
        if rec.get("lead_stub") and _activity_on(rec, day):
            return True
    return any(worked == day for worked in _worked_days(rec))


def _books_root(root: str):
    text = str(root or "").strip()
    return Path(text) if text else None


def _data_root(root: str) -> Optional[Path]:
    """The books folder files are read from. A blank root is the default books.

 _books_root keeps None for a blank root so callees pick their own default.
 Anything that opens or stats a books file itself uses this instead.
 """
    base = _books_root(root)
    if base is not None:
        return base
    try:
        from job_books import books_root

        found = books_root(require=False)
    except Exception:
        return None
    return Path(found) if found else None


def _newest_first(cards: list[dict]) -> list[dict]:
    """Newest last_activity first. No last activity stays at the bottom.

 ISO times sort as text, newest first. A blank time sorts last.
 The same time keeps job_key, then work.
 """
    ordered = list(cards)
    ordered.sort(
        key=lambda row: (
            str(row.get("job_key") or "").strip(),
            str(row.get("work") or "").strip(),
        )
    )
    ordered.sort(
        key=lambda row: str(row.get("last_activity") or "").strip(),
        reverse=True,
    )
    return ordered


def phone_today_caption() -> str:
    """What the phone Today list is. Desk Today is a different page."""
    return PHONE_TODAY_CAPTION


def _listed_pairs(*, today: date, root: str = "") -> list[tuple[dict, dict]]:
    """Estimate row and phone card, newest activity first.

 This is the phone Jobs list before the training filter. Customer rows
 are not added.
 """
    books = _books_root(root)
    rows = _one_per_work(saved_estimates.list_jobs(root=books))
    rows = rows + _test_book_jobs(rows, root)       # P4 setup: TEST-books jobs with no estimate (lab switch only)
    today_ids = {_row_id(rec) for rec in rows if _scheduled_today(rec, today)}
    customers = None
    if board_v2_enabled():
        rows = [rec for rec in rows if not _noise_job_key(rec.get("job_key"))]
        today_ids = {
            ident for ident in today_ids if not _noise_job_key(ident[0])
        }
        rows = _collapse_job_works(rows, today_ids)
        customers = _load_customer_rows()
    exclude = followups.load_settings(root=books).get("exclude")
    homes = _home_addresses()
    invoice_rows = _invoice_rows(root) + _test_book_rows(root)       #: T- rows on the training board
    cards = [
        _card(
            rec,
            today=_card_today(rec, today_ids),
            root=root,
            exclude=exclude,
            homes=homes,
            customers=customers,
            invoice_rows=invoice_rows,
        )
        for rec in rows
    ]
    by_card = {id(card): rec for rec, card in zip(rows, cards)}
    ordered = _newest_first(cards)
    return [(by_card[id(card)], card) for card in ordered]


def screen_key(rec: dict) -> tuple:
    """One job file, or the folder when the row has no spreadsheet."""
    raw = str((rec or {}).get("xlsx") or "").strip()
    if raw:
        return ("file", raw)
    return (
        "job",
        str((rec or {}).get("job_key") or "").strip(),
        str((rec or {}).get("year") or "").strip(),
        str((rec or {}).get("work") or "").strip(),
    )


_train_depth = 0
_train_memo: dict = {}


class training_records_once:
    def __enter__(self):
        global _train_depth
        _train_depth += 1
        return self

    def __exit__(self, *args):
        global _train_depth
        _train_depth -= 1
        if _train_depth <= 0:
            _train_depth = 0
            _train_memo.clear()
        return False


def training_job_records(*, today: Optional[date] = None, root: str = "") -> Optional[list]:
    """Job rows the phone Jobs list keeps while the training board is on.

 None when the training board is off, so the desk month list stays.
 The same cards the phone keeps. A customer with no job is not added.
 """
    day = today or date.today()
    if isinstance(day, datetime):
        day = day.date()
    key = (str(root or ""), day.isoformat(), bool(lab_training.training_board_on()))
    if _train_depth and key in _train_memo:
        cached = _train_memo[key]
        return None if cached is None else [dict(item) for item in cached]
    if not key[2]:
        rows = None
    else:
        pairs = _listed_pairs(today=day, root=root)
        rows = [rec for rec, card in pairs if lab_training.card_on_training_board(card)]
    if _train_depth:
        _train_memo[key] = None if rows is None else [dict(item) for item in rows]
    return None if rows is None else [dict(item) for item in rows]


def _search_hay(rec: dict) -> str:
    return " ".join(
        str(rec.get(key) or "")
        for key in (
            "customer_name",
            "last_name",
            "job_key",
            "job",
            "work",
            "lead_source",
            "lost_reason",
            "accepted_by",
            "accepted_how",
        )
    ).casefold()


def _touches_day(rec: dict, target: date) -> bool:
    """Activity, a planned day, or a crew day on this date."""
    activity = rec.get("last_activity")
    if isinstance(activity, datetime) and activity.date() == target:
        return True
    if isinstance(activity, date) and not isinstance(activity, datetime) and activity == target:
        return True
    for planned in saved_estimates.planned_dates(rec.get("start_on"), rec.get("est_days")):
        if planned == target:
            return True
    raw = rec.get("xlsx")
    if not raw:
        return False
    try:
        folder = job_ops.work_folder_from_xlsx(Path(raw))
    except (OSError, ValueError):
        return False
    for value in job_ops.load_work_dates(folder):
        if saved_estimates.parse_follow_up_on(value) == target:
            return True
    return False


def training_desk_rows(
    *,
    status: str = "all",
    due: bool = False,
    search: str = "",
    lead_source: str = "",
    on_day: Optional[date] = None,
    payment: str = "",
    root: str = "",
    today: Optional[date] = None,
) -> Optional[list]:
    """Desk Jobs list while the training board is on.

 The phone training rows, then the desk status, search, and day filters.
 The calendar month does not drop a practice job the phone still shows.
 None when the training board is off. Customer rows are not added.
 """
    rows = training_job_records(today=today, root=root)
    if rows is None:
        return None
    day = today or date.today()
    if isinstance(day, datetime):
        day = day.date()
    filt = str(status or "all").strip().casefold()
    if filt in {"didn't get", "didnt get", "didnt_get", "didn’t get"}:
        filt = "lost"
    if filt and filt != "all":
        want = saved_estimates.normalize_status(filt)
        rows = [rec for rec in rows if saved_estimates.normalize_status(rec.get("status")) == want]
    if due:
        rows = [
            rec
            for rec in rows
            if saved_estimates.is_follow_up_due(rec.get("follow_up_on"), today=day)
        ]
    lead_want = saved_estimates.normalize_lead_source(lead_source)
    if lead_want:
        rows = [
            rec
            for rec in rows
            if saved_estimates.normalize_lead_source(rec.get("lead_source")).casefold()
            == lead_want.casefold()
        ]
    query = " ".join(str(search or "").split()).casefold()
    if query:
        rows = [rec for rec in rows if query in _search_hay(rec)]
    if isinstance(on_day, datetime):
        on_day = on_day.date()
    if isinstance(on_day, date):
        rows = [rec for rec in rows if _touches_day(rec, on_day)]
    if str(payment or "").strip():
        import invoice_only_jobs

        rows = invoice_only_jobs.filter_payment(rows, payment)
    return rows


def _customer_names_for_root(root: Path) -> dict:
    """Customer names on the phone board. A board miss leaves job-key grouping."""
    try:
        cards = board(root=str(root)).get("jobs") or []
    except Exception:
        return {}
    if not isinstance(cards, list):
        return {}
    return _customer_names([card for card in cards if isinstance(card, dict)])


def _customer_names(cards: list[dict]) -> dict:
    """Map each job folder to the customer name on its card."""
    import pay_rules

    names: dict = {}
    for card in cards:
        name = str(card.get("customer_name") or "").strip()
        if not name:
            continue
        names[pay_rules.screen_key(card.get("job_key"), card.get("work"), card.get("year"))] = name
    return names


def _same_customer_card(left: dict, right: dict, names: dict) -> bool:
    """Same job folder. A shared customer name is a different job."""
    import pay_rules

    _ = names
    a = pay_rules.screen_key(left.get("job_key"), left.get("work"), left.get("year"))
    b = pay_rules.screen_key(right.get("job_key"), right.get("work"), right.get("year"))
    return bool(a[0]) and a[0] == b[0]


def _attach_other_jobs(cards: list[dict], rows: list, names: dict) -> None:
    """Open invoices on this customer's other jobs. Never the pre-pick."""
    import pay_rules

    for card in cards:
        own = pay_rules.screen_key(card.get("job_key"), card.get("work"), card.get("year"))
        own_name = str(names.get(own) or card.get("customer_name") or "").strip().casefold()
        sections = []
        seen = set()
        if not own_name:
            card["other_jobs"] = sections
            continue
        for other in cards:
            other_key = pay_rules.screen_key(other.get("job_key"), other.get("work"), other.get("year"))
            if other_key[0] and other_key[0] == own[0]:
                continue
            other_name = str(names.get(other_key) or other.get("customer_name") or "").strip().casefold()
            if other_name != own_name:
                continue
            mark = (other_key[0], other_key[1], other_key[2])
            if mark in seen:
                continue
            seen.add(mark)
            full = pay_rules.contract_invoices(
                rows,
                job_key=str(other.get("job_key") or ""),
                work=str(other.get("work") or ""),
                year=other.get("year") or "",
            )
            invoices = []
            for item in full:
                if not item.get("open"):
                    continue
                invoices.append(
                    {
                        "number": item["number"],
                        "type": item["type"],
                        "label": item.get("label") or "",
                        "total": item.get("total") or "",
                        "paid": item.get("paid") or "",
                        "balance": item.get("balance") or "",
                        "open": True,
                        "due_label": item.get("due_label") or "",
                        "payments": list(item.get("payments") or []),
                        "job_key": str(other.get("job_key") or ""),
                        "work": str(other.get("work") or ""),
                        "year": str(other.get("year") or ""),
                    }
                )
            if not invoices:
                continue
            sections.append(
                {
                    "job_number": str(other.get("job_number") or ""),
                    "name": str(other.get("customer_name") or ""),
                    "job_key": other.get("job_key") or "",
                    "work": other.get("work") or "",
                    "year": str(other.get("year") or ""),
                    "invoices": invoices,
                }
            )
        card["other_jobs"] = sections


def _widen_open_invoices(cards: list[dict], rows: list) -> None:
    """Show every open invoice for this customer, and pre-pick across contracts."""
    import pay_rules

    names = _customer_names(cards)
    used: set[int] = set()
    groups: list[list[dict]] = []
    for index, card in enumerate(cards):
        if index in used:
            continue
        group = [card]
        used.add(index)
        for other_index, other in enumerate(cards):
            if other_index in used:
                continue
            if _same_customer_card(card, other, names):
                group.append(other)
                used.add(other_index)
        groups.append(group)
    for group in groups:
        anchors = [(card.get("job_key"), card.get("work"), card.get("year")) for card in group]
        state = pay_rules.picker_state(rows, anchors=anchors)
        invoices = []
        for item in state["invoices"]:
            invoices.append(
                {
                    "number": item["number"],
                    "type": item["type"],
                    "balance": item["balance"],
                    "due_label": item.get("due_label") or "",
                    "job_key": item.get("job_key") or "",
                    "work": item.get("work") or "",
                    "year": item.get("year") or "",
                }
            )
        for card in group:
            card["open_invoices"] = invoices
            card["open_total"] = state["open_total"]
            card["prepick"] = state["prepick"]
    _attach_other_jobs(cards, rows, names)


_BOARD_GEN = 0
_BOARD_CACHE: dict = {"gen": None, "stamp": None, "key": None, "payload": None}


def note_board_write() -> None:
    global _BOARD_GEN
    _BOARD_GEN += 1
    _BOARD_CACHE["payload"] = None


def _board_switches() -> tuple:
    gate = _deposit_gate()
    return (
        bool(lab_training.training_board_on()),
        bool(board_v2_enabled()),
        bool(receipt_capture.receipts_enabled()),
        bool(gate.get("deposit_ready")),
        str(gate.get("deposit_reason") or ""),
    )


def _board_stamp(root: str) -> tuple:
    # Other processes (the Stripe webhook, the desk) write these files, so a
    # blank root must still stamp the real books or the cache never clears.
    try:
        base = _data_root(root)
    except Exception:
        base = None
    if not base:
        return ()
    paths = [
        Path(base) / "_SYSTEM" / "invoice-book.json",
        Path(base) / "_SYSTEM" / "change-order-book.json",
        Path(base) / "_SYSTEM" / "followup-settings.json",
        Path(base) / "mileage.json",
        *_test_book_paths(root),                    #: a T- payment clears the phone's board cache
    ]
    try:
        import mileage_log

        paths.append(Path(mileage_log.MILEAGE_PATH))
    except Exception:
        pass
    bits = []
    for path in paths:
        try:
            stat = path.stat()
            bits.append((str(path), int(stat.st_mtime_ns), int(stat.st_size)))
        except OSError:
            bits.append((str(path), 0, 0))
    return tuple(bits)


def board(*, today: Optional[date] = None, root: str = "") -> dict:
    """Today's jobs and the 2026-onward list, newest activity first.

 Does not create folders. A card with no last activity stays at the bottom.
 """
    day = today or date.today()
    if isinstance(day, datetime):
        day = day.date()
    cache_key = (str(root or ""), day.isoformat(), _board_switches())
    stamp = _board_stamp(root)
    if (
        _BOARD_CACHE["payload"] is not None
        and _BOARD_CACHE["key"] == cache_key
        and _BOARD_CACHE["stamp"] == stamp
        and _BOARD_CACHE["gen"] == _BOARD_GEN
    ):
        return _BOARD_CACHE["payload"]
    pairs = _listed_pairs(today=day, root=root)
    training = lab_training.training_board_on()
    if training:
        pairs = [
            (rec, card)
            for rec, card in pairs
            if lab_training.card_on_training_board(card)
        ]
    cards = [card for _rec, card in pairs]
    _widen_open_invoices(cards, _invoice_rows(root) + _test_book_rows(root))
    today_cards = [row for row in cards if row.get("today")]
    payload = {
        "saved_at": datetime.now().isoformat(timespec="seconds"),
        "today_on": day.isoformat(),
        "today": today_cards,
        "jobs": cards,
        "training": training,
        "training_note": lab_training.TRAINING_NOTE if training else "",
        "today_caption": phone_today_caption(),
        "payment_help": payment_help.log_payment_help(),
        "home_base": _phone_home_base(),
        **_deposit_gate(),
    }
    _BOARD_CACHE.update(payload=payload, key=cache_key, stamp=stamp, gen=_BOARD_GEN)
    return payload


def _phone_home_base() -> str:
    """Saved Home street for the phone. Blank when none is stored.

 Reads the mileage log. A bad log leaves the job list up with a blank Home.
 """
    try:
        import mileage_log as ml

        import training_privacy as _tp

        return _tp.prefill(ml.pinned_home_address())             # QS-80: never the real Home on the training board
    except Exception:
        return ""


def job_detail(
    job_key: str,
    *,
    year: object,
    work: str,
    today: Optional[date] = None,
    root: str = "",
) -> dict:
    """One job for the phone. Raises when it is out of scope or missing."""
    found = board(today=today, root=root)
    want = (str(job_key or "").strip(), str(year or "").strip(), str(work or "").strip())
    for row in found["jobs"]:
        if (row["job_key"], row["year"], row["work"]) == want:
            return row
    if not _year_ok(year):
        raise PhoneViewError("This phone view is for 2026 work onward.")
    raise PhoneViewError("That job is not on this phone.")


def _field_prior(work_dir: Path, client_id: str) -> Optional[dict]:
    """One client id already filed by the desk or the phone. Caller holds the lock."""
    return phone_job._stored(phone_job._load_index(work_dir), client_id)


def _field_remember(root: Path, work_dir: Path, client_id: str, result: dict) -> dict:
    """Write field-sync.json. Caller holds the job lock."""
    index = phone_job._load_index(work_dir)
    prior = phone_job._stored(index, client_id)
    if prior is not None:
        return prior
    return phone_job._remember(root, index, work_dir, client_id, result)


def _open_work(job_key: str, year: object, work: str, *, root: str = "") -> tuple[Path, Path]:
    if not _year_ok(year):
        raise PhoneViewError("This phone view is for 2026 work onward.")
    try:
        base, folder = phone_job.locate_work_dir(job_key, year=year, work=work, root=root)
    except phone_job.PhoneJobError as exc:
        raise PhoneViewError(str(exc)) from exc
    test_root = _test_books_root_for(job_key)
    if not folder.is_dir() and test_root is not None:
        # P4 setup: a TEST job with no estimate has its folder only in the TEST tree (lab switch only).
        try:
            base, folder = phone_job.locate_work_dir(job_key, year=year, work=work, root=str(test_root))
        except phone_job.PhoneJobError as exc:
            raise PhoneViewError(str(exc)) from exc
    if not folder.is_dir():
        raise PhoneViewError("That job folder is not on this computer.")
    try:
        year_folder = folder.resolve().relative_to(base.resolve()).parts[0]
    except (ValueError, IndexError) as exc:
        raise PhoneViewError("That job folder is not on this computer.") from exc
    if not _year_ok(year_folder):
        raise PhoneViewError("This phone view is for 2026 work onward.")
    return base, folder


LINK_NOT_MADE = "Link not made, tap again"
APP_UPDATED = "App updated, reload"
PHONE_APP_VERSION = 46
TAP_MAX_AGE = timedelta(minutes=2)
MONEY_LINK_KINDS = frozenset({"deposit"})
REFUSED_TAP_NAME = "refused-money-taps.jsonl"


def _confirm_overpay(value: object) -> bool:
    if value is True or value == 1:
        return True
    return str(value or "").strip().casefold() in {"1", "true", "yes"}


def _fail(client_id: str, kind: str, message: str, *, retry: bool) -> dict:
    return {
        "ok": False,
        "client_id": client_id,
        "kind": kind,
        "error": message,
        "retry": retry,
        "duplicate": False,
    }


def _signed_name(value: object) -> str:
    name = _clip(value, 80)
    if len(name.split()) < 2 or not any(ch.isalpha() for ch in name):
        raise PhoneViewError("Enter a first and last name.")
    return name


def _signed_at(value: object) -> str:
    text = str(value or "").strip()
    if not text:
        return datetime.now().isoformat(timespec="seconds")
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise PhoneViewError("Sign time must be a date and time.") from exc
    return parsed.replace(microsecond=0).isoformat(timespec="seconds")


def _apply_punch(work_dir: Path, item: dict, client_id: str) -> dict:
    text = _clip(item.get("text") or item.get("note"), phone_job.MAX_TEXT)
    if not text:
        raise PhoneViewError("Enter the punch note.")
    due_raw = _clip(item.get("due_on"), 32)
    due = None
    if due_raw:
        due = saved_estimates.parse_follow_up_on(due_raw)
        if due is None:
            raise PhoneViewError("Due date must be YYYY-MM-DD.")
    try:
        saved = job_ops.add_punch_item(work_dir, text, due_on=due)
    except ValueError as exc:
        raise PhoneViewError(str(exc)) from exc
    punch_id = str(saved.get("id") or "")
    done = _as_bool(item.get("done"))
    if done and punch_id:
        marked = job_ops.set_punch_done(work_dir, punch_id, True)
        if marked is not None:
            saved = marked
    return {
        "ok": True,
        "client_id": client_id,
        "kind": "punch",
        "punch_id": punch_id,
        "text": saved.get("text") or text,
        "done": bool(saved.get("done")),
        "duplicate": False,
        "retry": False,
    }


def _as_bool(value: object) -> bool:
    if isinstance(value, str):
        return value.strip().casefold() in {"1", "true", "yes", "on"}
    return bool(value)


def _apply_punch_done(work_dir: Path, item: dict, client_id: str) -> dict:
    punch_id = _clip(item.get("punch_id"), 40)
    if not punch_id:
        raise PhoneViewError("That punch item is missing an id.")
    done = item.get("done")
    want_done = True if done is None else _as_bool(done)
    found = job_ops.set_punch_done(work_dir, punch_id, want_done)
    if found is None:
        raise PhoneViewError("That punch item is not on this job.")
    return {
        "ok": True,
        "client_id": client_id,
        "kind": "punch_done",
        "punch_id": punch_id,
        "done": bool(found.get("done")),
        "duplicate": False,
        "retry": False,
    }


def _apply_punch_edit(work_dir: Path, item: dict, client_id: str) -> dict:
    punch_id = _clip(item.get("punch_id"), 40)
    text = _clip(item.get("text"), phone_job.MAX_TEXT)
    if not punch_id:
        raise PhoneViewError("That punch item is missing an id.")
    if not text:
        raise PhoneViewError("Enter the punch note.")
    try:
        found = job_ops.set_punch_text(work_dir, punch_id, text)
    except ValueError as exc:
        raise PhoneViewError(str(exc)) from exc
    if found is None:
        raise PhoneViewError("That punch item is not on this job.")
    return {
        "ok": True,
        "client_id": client_id,
        "kind": "punch_edit",
        "punch_id": punch_id,
        "text": found.get("text") or text,
        "duplicate": False,
        "retry": False,
    }


def _apply_change_order(
    root: Path,
    work_dir: Path,
    item: dict,
    client_id: str,
    *,
    job_key: str,
    work: str,
) -> dict:
    """Check the phone fields, then use the same save as the desk."""
    if not _clip(item.get("description"), phone_job.MAX_TEXT):
        raise PhoneViewError("Enter what changed.")
    signed_name = _signed_name(item.get("signed_name"))
    signed_at = _signed_at(item.get("signed_at"))
    body = dict(item)
    body["signed_name"] = signed_name
    body["signed_at"] = signed_at
    try:
        return phone_job.save_signed_change_order(
            root,
            work_dir,
            body,
            client_id,
            job_key=job_key,
            work=work,
            source="phone",
        )
    except phone_job.PhoneJobError as exc:
        raise PhoneViewError(str(exc)) from exc


def _phone_pay_method(value: object) -> str:
    method = str(value or "").strip().casefold()
    if method not in {"cash", "check", "wallet"}:
        raise PhoneViewError("Log cash, check, or wallet.")
    return method


def _save_card_link(
    root: Path,
    work_dir: Path,
    *,
    client_id: str,
    job_key: str,
    work: str,
    number: int,
    quote: dict,
    links: dict,
    applied: list[str],
    invoice_type: str = "",
) -> dict:
    """Same deposit-link file the phone already keeps. No GnuCash post."""
    import stripe_pay
    payload = {
        "client_id": client_id,
        "job_key": job_key,
        "work": work,
        "invoice_number": number,
        "amount": links.get("amount") or quote["amount"],
        "fee": links.get("fee") or quote["fee"],
        "card_total": quote["card_total"],
        "disclaimer": stripe_pay.CREDIT_CARD_FEE_DISCLAIMER,
        "fee_applies_to": "credit card",
        "card_url": links.get("card_url") or "",
        "ach_url": links.get("ach_url") or "",
        "invoice_type": str(invoice_type or ""),
        "card_session_id": links.get("card_session_id") or "",
        "applied": applied,
        "saved_at": phone_job._now(),
        "emailed": False,
        "sms": False,
        "paid": False,
        "payment_intent": "",
        "paid_date": "",
        "posted_to_gnucash": False,
    }
    stored = phone_job.save_deposit_file(
        root,
        work_dir,
        payload,
        reused=bool(links.get("reused")),
    )
    return {
        "ok": True,
        "client_id": client_id,
        "kind": "deposit",
        "invoice_number": number,
        "amount": stored.get("amount") or payload["amount"],
        "fee": stored.get("fee") or payload["fee"],
        "card_total": stored.get("card_total") or payload["card_total"],
        "disclaimer": stored.get("disclaimer") or payload["disclaimer"],
        "card_url": stored.get("card_url") or payload["card_url"],
        "ach_url": stored.get("ach_url") or payload["ach_url"],
        "applied": stored.get("applied") or applied,
        "file": stored.get("file") or f"{phone_job.DEPOSIT_DIR}/{client_id}.json",
        "reused_deposit": bool(stored.get("reused_deposit")),
        "invoice_type": str(invoice_type or ""),
        "retry": False,
    }


def _card_link_for_phone(
    root: Path,
    work_dir: Path,
    item: dict,
    client_id: str,
    *,
    job_key: str,
    work: str,
    year: object,
    stripe_client=None,
) -> dict:
    """Card link for the picked invoice, or a new deposit/service when none is open.

 An open invoice is never replaced by a new one. The amount cannot be
 more than that invoice, and the extra does not spill. The fee is 3%
 of the applied amount, added on the card total only.
 """
    import stripe_pay

    if phone_job.deposit_blocked(job_key, work, work_dir):
        raise phone_job.PhoneJobError("A TEST job does not get a deposit invoice.")
    if item.get("fee_shown") is not True:
        raise phone_job.PhoneJobError("Show the credit card fee before creating a pay link.")
    quote = phone_job.deposit_quote(item.get("amount"))
    if not quote.get("ok"):
        raise phone_job.PhoneJobError(str(quote.get("error") or "Enter a deposit amount."))
    if not quote.get("enabled"):
        raise phone_job.PhoneJobError(str(quote.get("reason") or "Pay links are off."))
    from money import money as as_money

    paid = as_money(quote["amount"])
    if paid is None or paid <= 0:
        raise PhoneViewError("Enter a deposit amount.")
    import pay_rules

    try:
        row, created = pay_rules.resolve_card_invoice(
            root=root,
            amount=paid,
            job_key=job_key,
            work=work,
            year=year,
            invoice_number=str(item.get("invoice_number") or ""),
            invoice_type_name=str(item.get("invoice_type") or ""),
            customer_names=_customer_names_for_root(root),
            client_id=client_id,
            source="phone",
        )
    except pay_rules.PayRulesError as exc:
        raise PhoneViewError(str(exc)) from exc
    number = int(row.get("number") or 0)
    asked_for_deposit = str(item.get("invoice_type") or "").strip().casefold() == "deposit"
    fresh_deposit = created and str(row.get("type") or "").casefold() == "deposit"
    purpose = "deposit" if fresh_deposit or (asked_for_deposit and not item.get("invoice_number")) else "balance"
    try:
        links = stripe_pay.create_pay_links(
            number,
            root=root,
            client=stripe_client,
            amount=None if created else paid,
            phone_meta={
                "phone_client_id": client_id,
                "job_key": job_key,
                "work": work,
                "year": str(year or ""),
                "purpose": purpose,
            },
        )
    except stripe_pay.PayLinkError as exc:
        try:
            pay_rules.void_failed_card_invoice(number, root=root, created=bool(created))
        except Exception:
            pass
        raise phone_job.PhoneJobError(LINK_NOT_MADE) from exc
    applied = [pay_link_line(number, links.get("amount") or paid)]
    return _save_card_link(
        root,
        work_dir,
        client_id=client_id,
        job_key=job_key,
        work=work,
        number=number,
        quote=quote,
        links=links,
        applied=applied,
        invoice_type=str(row.get("type") or ""),
    )


def _run_deposit(
    root: Path,
    work_dir: Path,
    item: dict,
    client_id: str,
    *,
    job_key: str,
    work: str,
    year: object = "",
    stripe_client=None,
) -> dict:
    """Card pay link. The fee has to be on screen first. A TEST job is refused."""
    try:
        return _card_link_for_phone(
            root,
            work_dir,
            item,
            client_id,
            job_key=job_key,
            work=work,
            year=year,
            stripe_client=stripe_client,
        )
    except phone_job.PhoneJobError as exc:
        message = str(exc)
        retry = message != LINK_NOT_MADE and not phone_job._permanent(message)
        cause: BaseException | None = exc.__cause__
        while cause is not None:
            if type(cause).__name__ == "InvalidRequestError":
                retry = False
                message = LINK_NOT_MADE
                break
            cause = cause.__cause__
        return _fail(
            client_id,
            "deposit",
            message,
            retry=retry,
        )


def _applied_money(amount) -> str:
    """``$N`` or ``$N``. The applied-to line uses this."""
    from money import money as as_money

    got = as_money(amount)
    if got is None:
        return "$0"
    text = f"{got:.2f}"
    if text.endswith(".00"):
        return "$" + text[:-3]
    return "$" + text


def _applied_line(number: int, amount) -> str:
    return f"Applied {_applied_money(amount)} to #{int(number)}"


def pay_link_line(number: int, amount) -> str:
    """Unpaid card link. Money that has arrived still uses the applied line."""
    return f"Pay link for {_applied_money(amount)} on #{int(number)}"


def _run_payment(
    root: Path,
    work_dir: Path,
    item: dict,
    client_id: str,
    *,
    job_key: str,
    work: str,
    year: object,
) -> dict:
    """Log cash, check, or a wallet through the separate-work pay rules.

 The selected invoice is where the payment starts. Spill stays on that
 contract and in that invoice's lane. Service and extra work start
 their own invoice. A deposit stays on its contract's deposit invoice.
 A change order stays inside its contract. Money that does not fit is
 refused, and nothing is logged. The result lists one applied-to line
 per invoice. No card brand.
 """
    method = _phone_pay_method(item.get("method"))
    from money import money as as_money

    # (Ed, Nov 21): on the training board a TEST job's payment goes to the TEST books, never the company book.
    test_root = _test_books_root_for(job_key)
    if _nothing_owed_job(job_key, str(year or ""), work, str(test_root) if test_root is not None else str(root)):
        raise PhoneViewError(NOTHING_OWED_REFUSAL)          # safety net (lab switch only)

    paid = as_money(item.get("amount"))
    if paid is None or paid <= 0:
        raise PhoneViewError("Enter the amount of this payment.")
    target = str(item.get("apply_to") or "").strip().casefold()
    purpose = str(item.get("purpose") or "").strip().casefold()
    if purpose in {"service", "extra"} and (
        target.isdigit() or (test_root is not None and re.fullmatch(r"t-\d+", target))
    ):
        kind = purpose                          #: a tapped Other-work invoice (a T- one on the lab switch)
        invoice_number = target.upper() if not target.isdigit() else target
    elif target in {"deposit", "service", "extra", "change"}:
        kind = target
        invoice_number = ""
    elif target.isdigit() or target == "":
        kind = "invoice"
        invoice_number = target
    elif test_root is not None and re.fullmatch(r"t-\d+", target):
        kind = "invoice"                        #: a T- invoice on a TEST card (training board only)
        invoice_number = target.upper()
    else:
        raise PhoneViewError(
            "Log can start a deposit invoice, or pay the open invoices. Nothing was logged."
        )
    import pay_rules
    from job_books import JobBooksError

    try:
        logged = pay_rules.apply_payment(
            root=test_root if test_root is not None else root,
            amount=paid,
            method=method,
            kind=kind,
            job_key=job_key,
            work=work,
            year=year,
            invoice_number=invoice_number,
            customer_names=_customer_names_for_root(root),
            client_id=client_id,
            source="phone",
            check_number=str(item.get("check_number") or ""),
            confirm_overpay=_confirm_overpay(item.get("confirm_overpay")),
        )
        if logged.get("needs_confirm"):
            return {
                "ok": False,
                "needs_confirm": True,
                "client_id": client_id,
                "kind": "payment",
                "amount_due": logged.get("amount_due") or "",
                "payment": logged.get("payment") or "",
                "overpay": logged.get("overpay") or "",
                "retry": False,
                "duplicate": False,
                "error": "",
            }
    except pay_rules.PayRulesError as exc:
        raise PhoneViewError(str(exc)) from exc
    except JobBooksError as exc:
        message = str(exc)
        return _fail(
            client_id,
            "payment",
            message,
            retry="try again" in message.casefold(),
        )
    result = {
        "ok": True,
        "client_id": client_id,
        "kind": "payment",
        "invoice_number": logged["invoice_number"],
        "applied": list(logged["applied"]),
        "amount": logged["amount"],
        "method": method,
        "duplicate": False,
        "retry": False,
    }
    if logged.get("books_warning"):
        result["books_warning"] = logged["books_warning"]
    return result


def _apply_item(
    root: Path,
    work_dir: Path,
    item: dict,
    *,
    job_key: str,
    work: str,
    year: object = "",
    stripe_client=None,
) -> dict:
    kind = str(item.get("kind") or "").strip().casefold()
    if kind == "note":
        kind = "punch"
    try:
        client_id = phone_job._client_id(item.get("client_id"))
    except phone_job.PhoneJobError as exc:
        return _fail("", kind, str(exc), retry=False)
    try:
        with job_lock(work_dir):
            prior = _field_prior(work_dir, client_id)
            if prior is not None:
                return prior
            if kind in {"change_order", "deposit", "payment"}:
                result = None
            elif kind == "punch":
                result = _apply_punch(work_dir, item, client_id)
            elif kind == "punch_done":
                result = _apply_punch_done(work_dir, item, client_id)
            elif kind == "punch_edit":
                result = _apply_punch_edit(work_dir, item, client_id)
            else:
                return _fail(
                    client_id,
                    kind,
                    "That item is not a punch note, a punch check, a change order, a deposit, or a payment.",
                    retry=False,
                )
            if result is not None:
                return _field_remember(root, work_dir, client_id, result)
        if money_link_kind(kind):
            refusal = refuse_money_tap(
                item,
                job_key=str(job_key or ""),
                client_id=client_id,
                root=root,
            )
            if refusal is not None:
                return refusal
        if kind == "deposit":
            result = _run_deposit(
                root,
                work_dir,
                item,
                client_id,
                job_key=job_key,
                work=work,
                year=year,
                stripe_client=stripe_client,
            )
        elif kind == "payment":
            result = _run_payment(
                root,
                work_dir,
                item,
                client_id,
                job_key=job_key,
                work=work,
                year=year,
            )
        else:
            result = _apply_change_order(
                root, work_dir, item, client_id, job_key=job_key, work=work
            )
        if not result.get("ok"):
            return result
        with job_lock(work_dir):
            return _field_remember(root, work_dir, client_id, result)
    except PhoneViewError as exc:
        return _fail(client_id, kind, str(exc), retry=False)
    except phone_job.PhoneJobError as exc:
        if "field-sync.json" in str(exc):
            raise
        return _fail(client_id, kind, str(exc), retry=False)


def _drop_root(root: str | Path) -> Path:
    if str(root or "").strip():
        return Path(root)
    import job_books

    found = job_books.books_root(require=True)
    if found is None:
        raise PhoneViewError("Books folder is not set.")
    return found


def record_dropped_card_link(item: dict, *, root: str | Path = "") -> dict:
    """Remember a queued card link that will not be replayed. No invoice is made."""
    from zoneinfo import ZoneInfo

    from money import money as as_money

    base = _drop_root(root)
    client_id = str(item.get("client_id") or "").strip()
    job_key = str(item.get("job_key") or "").strip()
    kind = str(item.get("invoice_type") or "deposit").strip().casefold() or "deposit"
    got = as_money(item.get("amount"))
    shown = "" if got is None else f"{got:.2f}"
    when = datetime.now(ZoneInfo("America/New_York")).replace(microsecond=0)
    hour = when.strftime("%I").lstrip("0") or "12"
    stamp = when.strftime(f"%Y-%m-%d {hour}:%M %p ET")
    text = f"{stamp}, {job_key}, {kind}, {shown}"
    path = base / "_SYSTEM" / "dropped-card-links.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    for raw in existing:
        try:
            prior = json.loads(raw)
        except ValueError:
            continue
        if client_id and isinstance(prior, dict) and prior.get("client_id") == client_id:
            return {
                "ok": True,
                "client_id": client_id,
                "kind": "drop_card_link",
                "retry": False,
                "duplicate": True,
            }
    record = {
        "time_et": stamp,
        "job_key": job_key,
        "work": str(item.get("work") or "").strip(),
        "year": str(item.get("year") or "").strip(),
        "invoice_type": kind,
        "amount": shown,
        "client_id": client_id,
        "line": text,
    }
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record) + "\n")
    return {
        "ok": True,
        "client_id": client_id,
        "kind": "drop_card_link",
        "retry": False,
        "duplicate": False,
    }


def dropped_card_link_lines(*, root: str | Path | None = None) -> list[str]:
    """Desk lines for card links cleared from the phone outbox. Nothing is replayed."""
    import job_books

    if root is None or str(root) == "":
        base = job_books.books_root(require=False)
    else:
        base = Path(root)
    if base is None:
        return []
    path = Path(base) / "_SYSTEM" / "dropped-card-links.jsonl"
    if not path.is_file():
        return []
    lines: list[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        if not raw.strip():
            continue
        try:
            record = json.loads(raw)
        except ValueError:
            continue
        if isinstance(record, dict) and str(record.get("line") or "").strip():
            lines.append(str(record["line"]))
    return lines


def money_link_kind(kind: object) -> bool:
    """A phone tap that makes an invoice or a money link.

 Service, extra, and deposit are invoice types on that tap.
 A change-order pay link and a service-call pay link join this set
 when those taps make an invoice or a link.
 """
    return str(kind or "").strip().casefold() in MONEY_LINK_KINDS


def _version_number(value: object) -> Optional[int]:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value == int(value) else None
    text = str(value).strip()
    found = ""
    current = ""
    for ch in text:
        if ch.isdigit():
            current += ch
            continue
        if current:
            found = current
            current = ""
    if current:
        found = current
    if not found:
        return None
    return int(found)


def _tap_moment(value: object) -> Optional[datetime]:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _money_type_amount(item: dict) -> tuple[str, str]:
    from money import money as as_money

    kind = str(item.get("invoice_type") or "deposit").strip().casefold() or "deposit"
    got = as_money(item.get("amount"))
    shown = "" if got is None else f"{got:.2f}"
    return kind, shown


def _refused_tap_path(root: str | Path | None) -> Optional[Path]:
    import job_books

    if root is None or str(root) == "":
        base = job_books.books_root(require=False)
    else:
        base = Path(root)
    if base is None:
        return None
    return Path(base) / "_SYSTEM" / REFUSED_TAP_NAME


def record_refused_tap(
    item: dict,
    *,
    job_key: str,
    reason: str,
    root: str | Path = "",
) -> None:
    """Desk line for a refused money tap. No card data."""
    from zoneinfo import ZoneInfo

    base = _drop_root(root)
    client_id = str(item.get("client_id") or "").strip()
    invoice_type, shown = _money_type_amount(item)
    when = datetime.now(ZoneInfo("America/New_York")).replace(microsecond=0)
    hour = when.strftime("%I").lstrip("0") or "12"
    stamp = when.strftime(f"%Y-%m-%d {hour}:%M %p ET")
    text = f"{stamp}, {job_key}, {invoice_type}, {shown}, {reason}"
    path = base / "_SYSTEM" / REFUSED_TAP_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    for raw in existing:
        try:
            prior = json.loads(raw)
        except ValueError:
            continue
        if client_id and isinstance(prior, dict) and prior.get("client_id") == client_id:
            return
    record = {
        "time_et": stamp,
        "job_key": job_key,
        "invoice_type": invoice_type,
        "amount": shown,
        "reason": reason,
        "client_id": client_id,
        "line": text,
    }
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record) + "\n")


def refused_tap_lines(*, root: str | Path | None = None) -> list[str]:
    """Desk lines for money taps the server refused. Nothing was made."""
    path = _refused_tap_path(root)
    if path is None or not path.is_file():
        return []
    lines: list[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        if not raw.strip():
            continue
        try:
            record = json.loads(raw)
        except ValueError:
            continue
        if isinstance(record, dict) and str(record.get("line") or "").strip():
            lines.append(str(record["line"]))
    return lines


def refuse_money_tap(
    item: dict,
    *,
    job_key: str,
    client_id: str,
    root: str | Path = "",
) -> Optional[dict]:
    """Refuse a money tap from an old app or a tap older than two minutes.

 Returns None when the tap may make an invoice or a link. A refusal
 makes nothing and is logged for the desk.
 """
    kind = str(item.get("kind") or "").strip().casefold()
    if not money_link_kind(kind):
        return None
    version = _version_number(item.get("app_version"))
    old_app = version is None or version < PHONE_APP_VERSION
    if old_app:
        reason = "old app"
    else:
        tapped = _tap_moment(item.get("tapped_at"))
        age = None if tapped is None else datetime.now(timezone.utc) - tapped
        if tapped is None or age > TAP_MAX_AGE:
            reason = "tap too old"
        else:
            return None
    record_refused_tap(item, job_key=str(job_key or ""), reason=reason, root=root)
    failed = _fail(client_id, kind, LINK_NOT_MADE, retry=False)
    if old_app:
        failed["app_update"] = APP_UPDATED
        failed["reload"] = True
    return failed


def apply_batch(items: list, *, root: str = "", stripe_client=None) -> dict:
    """File queued phone items. One client id is one save, even in a repeat batch."""
    note_board_write()
    batch = list(items or [])
    extra = batch[MAX_BATCH:]
    batch = batch[:MAX_BATCH]
    results: list[dict] = []
    for raw in batch:
        if not isinstance(raw, dict):
            results.append(_fail("", "", "That item was not a record.", retry=False))
            continue
        job_key = str(raw.get("job_key") or "").strip()
        year = raw.get("year")
        work = str(raw.get("work") or "").strip()
        kind = str(raw.get("kind") or "")
        if kind.strip().casefold() == "drop_card_link":
            results.append(record_dropped_card_link(raw, root=root))
            continue
        try:
            base, folder = _open_work(job_key, year, work, root=root)
        except PhoneViewError as exc:
            cid = str(raw.get("client_id") or "")
            results.append(_fail(cid, kind, str(exc), retry=False))
            continue
        body = raw.get("body") if isinstance(raw.get("body"), dict) else None
        item = dict(body or {})
        item.setdefault("client_id", raw.get("client_id"))
        item.setdefault("kind", raw.get("kind"))
        for key in (
            "text",
            "due_on",
            "punch_id",
            "done",
            "description",
            "amount",
            "signed_name",
            "signed_at",
            "signature_png_b64",
            "image_b64",
            "photo_b64",
            "fee_shown",
            "method",
            "check_number",
            "apply_to",
            "purpose",
            "confirm_overpay",
            "invoice_number",
            "invoice_type",
            "app_version",
            "tapped_at",
        ):
            if key in raw and key not in item:
                item[key] = raw.get(key)
        results.append(
            _apply_item(
                base,
                folder,
                item,
                job_key=job_key,
                work=work,
                year=year,
                stripe_client=stripe_client,
            )
        )
    for raw in extra:
        cid = str(raw.get("client_id") or "") if isinstance(raw, dict) else ""
        kind = str(raw.get("kind") or "") if isinstance(raw, dict) else ""
        results.append(_fail(cid, kind, "Send up to 30 items at a time.", retry=True))
    return {
        "ok": True,
        "results": results,
        "filed": sum(1 for row in results if row.get("ok")),
    }


def _signed_rows(work_dir: Optional[Path]) -> list[dict]:
    if work_dir is None:
        return []
    folder = Path(work_dir) / CHANGE_DIR
    if not folder.is_dir():
        return []
    rows: list[dict] = []
    try:
        paths = sorted(folder.glob("*.json"))
    except OSError:
        return []
    for path in paths:
        if not path.is_file() or path.is_symlink():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError, json.JSONDecodeError):
            continue
        if not isinstance(raw, dict):
            continue
        from_phone = bool(raw.get("phone_view"))
        from_desk = str(raw.get("kind") or "").casefold() == "change_order"
        if from_phone:
            if not str(raw.get("signed_name") or "").strip():
                continue
        elif not from_desk or not str(raw.get("description") or "").strip():
            continue
        rows.append(
            {
                "client_id": str(raw.get("client_id") or ""),
                "description": _clip(raw.get("description"), 400),
                "amount": str(raw.get("amount") or ""),
                "signed_name": _clip(raw.get("signed_name") or raw.get("signed_by") or "", 80),
                "signed_at": str(raw.get("signed_at") or ""),
                "pdf": str(raw.get("pdf") or ""),
                "photo": str(raw.get("photo") or ""),
                "applied": bool(raw.get("applied")),
            }
        )
    rows.sort(key=lambda row: row.get("signed_at") or "")
    return rows


def list_signed_change_orders(
    work_dir: Path,
) -> list[dict]:
    """Signed phone change orders in this work folder. Read only."""
    return _signed_rows(Path(work_dir))


def read_signed_pdf(work_dir: Path, client_id: str) -> bytes:
    """PDF bytes for one signed phone change order. Stays inside the job folder."""
    try:
        cid = phone_job._client_id(client_id)
    except phone_job.PhoneJobError as exc:
        raise PhoneViewError(str(exc)) from exc
    folder = Path(work_dir).resolve()
    path = folder / CHANGE_DIR / f"{cid}.pdf"
    if path.is_symlink() or not path.is_file():
        raise PhoneViewError("That signed copy is not in this job.")
    resolved = path.resolve()
    if folder not in resolved.parents:
        raise PhoneViewError("That signed copy is not in this job.")
    return resolved.read_bytes()


_QUEUE_COMPONENTS: dict = {}


def _queue_component():
    if "phone_view_queue" not in _QUEUE_COMPONENTS:
        import streamlit.components.v1 as components

        folder = Path(__file__).resolve().parent / "static" / "phone_view_queue"
        _QUEUE_COMPONENTS["phone_view_queue"] = components.declare_component(
            "phone_view_queue",
            path=str(folder),
        )
    return _QUEUE_COMPONENTS["phone_view_queue"]


def flush_phone_queue() -> None:  # pragma: no cover - Streamlit shell
    """File one item waiting on this phone. The same client id is not saved twice."""
    import streamlit as st

    ack = list(st.session_state.get("phone_view_ack") or [])
    queued = _queue_component()(ack=ack, key="phone_view_queue", default=None)
    if not isinstance(queued, dict) or not queued.get("client_id"):
        return
    cid = str(queued.get("client_id"))
    try:
        attempt = int(queued.get("attempt") or 1)
    except (TypeError, ValueError):
        attempt = 1
    token = f"{cid}:{attempt}"
    if st.session_state.get("phone_view_tried") == token:
        return
    st.session_state["phone_view_tried"] = token
    batch = apply_batch([queued])
    result = (batch.get("results") or [{}])[0]
    if result.get("ok") or not result.get("retry"):
        st.session_state["phone_view_ack"] = [cid]
    if result.get("ok"):
        st.success("Filed an item that was waiting on this phone.")
    elif result.get("error"):
        st.warning(str(result.get("error")))
