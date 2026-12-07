"""Due follow-up drafts. Read and local notes only. Nothing here sends mail or a text.

The page, the jobs list, and the daily file stay off until TRT_FOLLOWUP_DRAFTS=1.
Approve marks a draft ready for Ed to copy or open in email. It does not send.

Rules (Ed approves each note, never automatic):
- stage sent, no accepted_on, still unanswered: default 3 days then 7 days, then stop
- won, declined, or a newer contact: no unanswered-quote nudge
- invoice open with a balance: default 14 days and 30 days (configurable)
- job marked closed, or a customer marked Complete: thank-you and a review ask
- won, no review_asked_on: review ask (default 7 days)
- customer next_follow_up (customers.json) today or earlier
- work from 2026 on. Older jobs are not backfilled. A month (2016-05) or a
 year (2016) counts as that year. A date that cannot be read does not fall
 back to a later row date.
- People on your do-not-follow list are skipped. That list can
 be edited. No name, email, phone, or job folder is blocked in code.

One customer row is one person. Two people at the same address stay two drafts.
"""

from __future__ import annotations

import json
import os
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import quote

import directions_link
import followup_store
import invoice_book
import saved_estimates
from finance_start import finance_year
from job_books import JobBooksError, books_root

SENT_DAYS = (3, 7)
INVOICE_DAYS = (14, 30)
REVIEW_DAYS = 7
SNOOZE_DAYS = 7
_MAX_DAY = 365
FIRST_WORK_YEAR = finance_year()
DEFAULT_EXCLUDE = ("Sample Person", "Example")
_HONORIFICS = {
    "mr",
    "mister",
    "mrs",
    "miss",
    "ms",
    "mx",
    "dr",
    "doctor",
    "prof",
    "professor",
}
_SUFFIXES = {"jr", "junior", "sr", "senior", "ii", "iii", "iv", "v"}
_PARENS = re.compile(r"\(([^)]*)\)")

_FEE_OK_PHRASES = (
    "no fee on debit",
    "no fee on a debit",
    "no processing fee on debit",
    "no fee on bank",
    "no fee on ach",
    "no processing fee on this bank",
    "no fee on check",
    "not for debit",
    "not a debit",
    "no fee on debit cards, bank transfer (ach), or check",
)


class FollowupDraftError(Exception):
    """A draft or a day setting could not be saved. Nothing was sent."""


def drafts_enabled() -> bool:
    """Follow-up drafts stay off until the shop turns them on.

 Set TRT_FOLLOWUP_DRAFTS to yes, true, on, or 1 and restart. Anything else,
 including a blank value, leaves the page, the jobs list, and the daily file off.
 Nothing is emailed either way.
 """
    import env_switch

    return env_switch.on("TRT_FOLLOWUP_DRAFTS")


def default_settings() -> dict:
    """Day counts and the do-not-follow list used when Ed has not saved his own."""
    return {
        "sent_days": list(SENT_DAYS),
        "invoice_days": list(INVOICE_DAYS),
        "complete_days": REVIEW_DAYS,
        "review_days": REVIEW_DAYS,
        "snooze_days": SNOOZE_DAYS,
        "exclude": list(DEFAULT_EXCLUDE),
        "stage_limits": default_stage_limits(),
    }


def default_stage_limits() -> dict:
    """Days in the current stage before a card is listed. Blank means off.

 Sent starts at 7, the same day the follow-up draft already uses.
 Lead, walkthrough, and quoted stay off until Ed types a number.
 Won, lost, and closed are not limits.
 """
    return {"lead": "", "walkthrough": "", "quoted": "", "sent": 7}


def parse_stage_limit(value: object) -> int | str:
    """A day count from 1 to 365, or blank for off."""
    if isinstance(value, bool) or value is None:
        return ""
    text = str(value).strip()
    if text == "" or text.casefold() == "off":
        return ""
    try:
        n = int(text)
    except (TypeError, ValueError) as exc:
        raise FollowupDraftError("Enter a day count, or leave it blank.") from exc
    if n == 0:
        return ""
    if n < 1 or n > _MAX_DAY:
        raise FollowupDraftError("Enter a day count from 1 to 365, or leave it blank.")
    return n


def normalize_stage_limits(raw: object) -> dict:
    base = default_stage_limits()
    incoming = raw if isinstance(raw, dict) else {}
    out: dict = {}
    for stage in ("lead", "walkthrough", "quoted", "sent"):
        if stage in incoming:
            out[stage] = parse_stage_limit(incoming.get(stage))
        else:
            out[stage] = base[stage]
    return out


def _today(today: Optional[date]) -> date:
    if isinstance(today, datetime):
        return today.date()
    if isinstance(today, date):
        return today
    return date.today()


def _as_date(value: object) -> Optional[date]:
    """Full day, YYYY-MM, or a year. Anything else is not a date."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    if not text:
        return None
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return None
    if re.fullmatch(r"\d{4}-\d{2}", text):
        try:
            return date.fromisoformat(text + "-01")
        except ValueError:
            return None
    if re.fullmatch(r"\d{4}", text):
        year = int(text)
        if 1900 <= year <= 2100:
            return date(year, 1, 1)
        return None
    return saved_estimates.parse_follow_up_on(text)


def _first_token(name: str) -> str:
    parts = str(name or "").split()
    return parts[0] if parts else ""


def _greeting_name(name: str) -> str:
    """One person's first name. A couple stored as two rows is not joined here."""
    first = _first_token(name)
    if not first or first.casefold() == "and":
        return "there"
    return first


COUPLE_ROW_FLAG = "Couple on one row - split in CRM."
_NOT_A_PERSON = {"sons", "son", "daughters", "co", "co.", "company", "associates", "partners", "brothers", "llc", "inc"}
_COUPLE_RE = re.compile(r"^\s*([A-Za-z][A-Za-z'.-]*)\s+(?:and|&|\+)\s+([A-Za-z][A-Za-z'.-]*)\b", re.IGNORECASE)


def couple_first_names(name: str) -> list[str]:
    """Both first names when one row holds a couple ("Avery and Jordan Smith").

 Empty for one person, or for a business name like "Smith & Sons".
 Reads the name only. Never edits the customer list.
 """
    match = _COUPLE_RE.match(str(name or ""))
    if not match:
        return []
    first, second = match.group(1), match.group(2)
    if first.casefold() == "and" or second.casefold() in _NOT_A_PERSON:
        return []
    return [first, second]


def couple_row_flag(name: str) -> str:
    """Card flag for a couple stored on one customer row. Empty otherwise."""
    return COUPLE_ROW_FLAG if couple_first_names(name) else ""


def _salutation(name: str) -> str:
    """Name after "Hi". A couple on one row gets both first names."""
    pair = couple_first_names(name)
    if pair:
        return f"{pair[0]} and {pair[1]}"
    return _greeting_name(name)


def _money(value: object) -> str:
    try:
        return f"${float(value):,.2f}"
    except (TypeError, ValueError):
        return ""


def _looks_like_code(value: object) -> bool:
    """Folder names and job codes, not words for a customer."""
    text = " ".join(str(value or "").split())
    if not text:
        return False
    if "_" in text:
        return True
    if " " not in text and text.count("-") >= 2:
        return True
    if re.search(r"\d", text) and "-" in text:
        return True
    return False


def _is_person_name(value: object) -> bool:
    text = " ".join(str(value or "").split())
    if not text or _looks_like_code(text):
        return False
    if text.casefold() in {"customer", "there", "job"}:
        return False
    return True


_ROOM_WORDS = (
    ("bathroom", "bathroom"),
    ("basement", "basement"),
    ("kitchen", "kitchen"),
    ("bath", "bathroom"),
    ("roof", "roof"),
    ("exterior", "exterior"),
    ("demo", "demo"),
)


def _room_word(value: object) -> str:
    text = " ".join(str(value or "").split()).casefold()
    if not text or _looks_like_code(text):
        return ""
    for needle, label in _ROOM_WORDS:
        if re.search(rf"\b{re.escape(needle)}\b", text):
            return label
    return ""


def _is_short_plain(value: object) -> bool:
    text = " ".join(str(value or "").split())
    if not text or _looks_like_code(text):
        return False
    if "." in text or len(text) > 32 or len(text.split()) > 3:
        return False
    if text.casefold() in {"other", "multiple", "the work"}:
        return False
    return True


def _work_phrase(job: str) -> str:
    """Short job name. A scope dump or a folder code becomes \"the work\"."""
    text = " ".join(str(job or "").split())
    if _is_short_plain(text) and text not in {"Other", "Multiple"}:
        return text
    room = _room_word(text)
    if room:
        return room[:1].upper() + room[1:]
    return "the work"


def _spoken_work(job: str) -> str:
    """Job name inside a sentence. \"Kitchen\" is \"the kitchen\"."""
    text = _work_phrase(job)
    if text == "the work":
        return text
    return f"the {text.lower()}"


def _estimate_phrase(rec: dict) -> str:
    """Short label for a quote nudge, such as \"your bathroom estimate\"."""
    for key in ("job", "job_type", "work"):
        room = _room_word((rec or {}).get(key))
        if room:
            return f"your {room} estimate"
    return "your estimate"


def _room_noun(rec: dict) -> str:
    for key in ("job", "job_type", "work"):
        room = _room_word((rec or {}).get(key))
        if room:
            return room
    return ""


def _cap_first(text: str) -> str:
    text = " ".join(str(text or "").split())
    if not text:
        return text
    return text[0].upper() + text[1:]


def _tidy_text(text: str) -> str:
    """One period where a pasted scope left two. Leaves web addresses alone."""
    parts = re.split(r"(https?://\S+)", text)
    cleaned = []
    for index, part in enumerate(parts):
        if index % 2 == 1:
            cleaned.append(part)
        else:
            cleaned.append(re.sub(r"\.{2,}", ".", part))
    return "".join(cleaned)


def card_job_text(*sources: object) -> str:
    """Job line on a card. Folder codes and long scopes stay off it."""
    for source in sources:
        text = " ".join(str(source or "").split())
        if _is_short_plain(text):
            return text
    for source in sources:
        room = _room_word(source)
        if room:
            return room[:1].upper() + room[1:]
    return ""


def _safe_url(value: object) -> str:
    text = str(value or "").strip()
    if not text.startswith(("https://", "http://")):
        return ""
    if any(ch in text for ch in (" ", "\n", "\r", "\t")):
        return ""
    return text


GOOGLE_REVIEW_URL = "https://example.com/review"


def _google_review_url() -> str:
    """Review link. A bad TRT_GOOGLE_REVIEW_URL is ignored.

 The override has to pass _safe_url and start with https://. Anything else
 uses GOOGLE_REVIEW_URL.
 """
    override = _safe_url(os.environ.get("TRT_GOOGLE_REVIEW_URL"))
    if override.startswith("https://"):
        return override
    return GOOGLE_REVIEW_URL


def _card_expiry(row: dict) -> int:
    import stripe_pay

    raw = stripe_pay.mode_value(row, "pay_link_card_expires")
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 0


def _pay_links_for_reminder(row: dict) -> tuple[str, str, bool]:
    """Card link only while the saved Checkout page is still open.

 Listing a reminder never creates a Stripe page. A missing or past card
 link is left out, and the draft asks Ed to make a new one. Live mode
 reads the live link, not the test-mode link.
 """
    import stripe_pay

    ach = _safe_url(stripe_pay.mode_value(row, "pay_link_ach"))
    saved = _safe_url(stripe_pay.mode_value(row, "pay_link_card"))
    now = int(datetime.now(timezone.utc).timestamp())
    if saved and _card_expiry(row) > now:
        return saved, ach, False
    return "", ach, True


def refresh_reminder_card_link(number: int, *, root: Optional[Path] = None, stripe_client=None) -> dict:
    """Make a new card page because Ed clicked New card link.

 This is the only follow-up path that talks to Stripe.
 """
    import stripe_pay

    return stripe_pay.create_pay_links(int(number), root=root, client=stripe_client)


def parse_day_list(value: object) -> tuple[int, ...]:
    """Days from 1 to 365. Duplicates drop. Order is smallest first."""
    if isinstance(value, bool) or value is None:
        raise FollowupDraftError("Enter at least one day, from 1 to 365.")
    if isinstance(value, (list, tuple)):
        parts = list(value)
    elif isinstance(value, int):
        parts = [value]
    else:
        parts = [p for p in re.split(r"[^0-9]+", str(value)) if p]
    days: list[int] = []
    if not parts:
        raise FollowupDraftError("Enter at least one day, from 1 to 365.")
    for part in parts:
        if isinstance(part, bool):
            raise FollowupDraftError("Enter at least one day, from 1 to 365.")
        try:
            n = int(part)
        except (TypeError, ValueError) as exc:
            raise FollowupDraftError("Enter at least one day, from 1 to 365.") from exc
        if n < 1 or n > _MAX_DAY:
            raise FollowupDraftError("Enter at least one day, from 1 to 365.")
        if n not in days:
            days.append(n)
    return tuple(sorted(days))


def parse_one_day(value: object) -> int:
    if isinstance(value, bool):
        raise FollowupDraftError("Enter a day from 1 to 365.")
    days = parse_day_list([value] if isinstance(value, int) else value)
    if len(days) != 1:
        raise FollowupDraftError("Enter one day, from 1 to 365.")
    return days[0]


def _coerce_day_list(value: object, fallback: tuple[int, ...]) -> list[int]:
    try:
        return list(parse_day_list(value))
    except FollowupDraftError:
        return list(fallback)


def _coerce_one_day(value: object, fallback: int) -> int:
    try:
        if isinstance(value, list):
            if len(value) != 1:
                return fallback
            return parse_one_day(value[0])
        return parse_one_day(value)
    except FollowupDraftError:
        return fallback


def _mentions_fee(low: str) -> bool:
    return "3%" in low or "3 %" in low or "processing fee" in low or "card fee" in low


def _fee_wording_ok(low: str) -> bool:
    """A fee line has to name credit card. 3% is not for debit, bank, or check."""
    if "credit card" not in low:
        return False
    stripped = low
    # Longest phrase first so "no fee on debit cards, bank transfer..." is
    # removed whole, instead of leaving "ach" and "check" behind.
    for phrase in sorted(_FEE_OK_PHRASES, key=len, reverse=True):
        stripped = stripped.replace(phrase, "")
    if re.search(r"(3%|3 %|processing fee|card fee).{0,60}(debit|ach|\bcheck\b)", stripped):
        return False
    if re.search(r"\b(debit|ach|check)\b.{0,40}(3%|3 %|processing fee)", stripped):
        return False
    return True


def draft_problems(subject: str, message: str) -> list[str]:
    """Plain reasons a draft is not ready to approve. Empty means it is ready."""
    text = f"{subject}\n{message}"
    low = text.casefold()
    out: list[str] = []
    if "handyman" in low:
        out.append("Don't use the word handyman.")
    if "\u2014" in text:
        out.append("Don't use an em dash. Use a period or a comma.")
    if "sole proprietor" in low:
        out.append("Don't say sole proprietor.")
    if (
        "credential" in low
        or "licensed and insured" in low
        or "fully licensed" in low
        or "i am licensed" in low
    ):
        out.append("Don't list credentials.")
    if _mentions_fee(low) and not _fee_wording_ok(low):
        out.append(
            "A card fee has to say credit card, and the 3% is for credit cards only."
        )
    return out


def _checked(subject: str, body: str) -> tuple[str, str]:
    subject = _tidy_text(subject)
    body = _tidy_text(body)
    problems = draft_problems(subject, body)
    if problems:
        raise FollowupDraftError(problems[0])
    return subject, body


def mailto_for(*, to: str, subject: str, message: str) -> str:
    """Ed-clicked mailto URL for one address. Empty when the address is not one person.

 Does not send.
 """
    addr = " ".join(str(to or "").split())
    if not addr or addr.count("@") != 1:
        return ""
    if any(ch in addr for ch in (",", ";", " ")):
        return ""
    return f"mailto:{addr}?subject={quote(subject)}&body={quote(message or '')}"


def _bare_single_email(value: str) -> str:
    text = " ".join(str(value or "").split())
    if not text or text.count("@") != 1:
        return ""
    if any(ch in text for ch in (",", ";", " ")):
        return ""
    return text


def one_person_email(value: str, person: str) -> str:
    """One address for this row. A second address on the same row is not added."""
    try:
        from customers_page import email_links
    except Exception:
        return _bare_single_email(value)
    usable = []
    for item in email_links(value or ""):
        if str(item.get("href") or "").startswith("mailto:"):
            usable.append(item)
    if not usable:
        return _bare_single_email(value)
    first = _greeting_name(person).casefold()
    if first and first != "there":
        for item in usable:
            if str(item.get("label") or "").casefold() == first:
                return str(item.get("display") or "")
    return str(usable[0].get("display") or "")


def one_person_phone(value: str, person: str) -> dict:
    """One phone for this row. ``href`` is a tel link. Empty when there is none."""
    try:
        from customers_page import phone_links
    except Exception:
        return {"display": "", "href": ""}
    usable = [item for item in phone_links(value or "") if str(item.get("href") or "").startswith("tel:")]
    if not usable:
        return {"display": "", "href": ""}
    first = _greeting_name(person).casefold()
    chosen = usable[0]
    if first and first != "there":
        for item in usable:
            if str(item.get("label") or "").casefold() == first:
                chosen = item
                break
    return {
        "display": str(chosen.get("display") or ""),
        "href": str(chosen.get("href") or ""),
    }


def _credit_card_fee_line() -> str:
    from stripe_pay import CREDIT_CARD_FEE_DISCLAIMER

    return CREDIT_CARD_FEE_DISCLAIMER


def _system_path(name: str, root: Optional[Path]) -> Optional[Path]:
    try:
        base = root if root is not None else books_root(require=False)
    except JobBooksError:
        base = None
    if base is None:
        return None
    return Path(base) / "_SYSTEM" / name


def _read_json(path: Optional[Path]) -> dict:
    if path is None or not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _write_json(path: Path, payload: dict) -> None:
    followup_store.put_json(path, payload)


def parse_exclude_list(value: object) -> list[str]:
    """Names that never get a draft. Blank lines drop. Order is kept.

 None means the built-in list. A blank string is an empty list, which is
 what the settings box saves when every name is removed.
 """
    if value is None:
        return list(DEFAULT_EXCLUDE)
    if isinstance(value, str):
        parts = re.split(r"[\n,;]+", value)
    elif isinstance(value, (list, tuple)):
        parts = []
        for item in value:
            parts.extend(re.split(r"[\n,;]+", str(item)))
    else:
        raise FollowupDraftError("Enter one name per line.")
    out: list[str] = []
    seen: set[str] = set()
    for part in parts:
        name = " ".join(str(part).split())
        if not name:
            continue
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(name)
    return out


def _outer_and_nicks(value: object) -> tuple[str, list[str]]:
    text = " ".join(str(value or "").split())
    nicks = [" ".join(piece.split()) for piece in _PARENS.findall(text)]
    outer = " ".join(_PARENS.sub(" ", text).split())
    return outer, [nick for nick in nicks if nick]


def _name_tokens(value: object) -> list[str]:
    """Words used to match a person. A hyphen splits. Honorifics drop."""
    text = " ".join(str(value or "").split())
    if "," in text:
        last, first = text.split(",", 1)
        text = " ".join(f"{first} {last}".split())
    cleaned: list[str] = []
    for ch in text:
        if ch.isalnum() or ch.isspace() or ch == "&":
            cleaned.append(ch)
        else:
            cleaned.append(" ")
    return [
        token
        for token in "".join(cleaned).casefold().split()
        if token not in _HONORIFICS and token not in _SUFFIXES
    ]


def _name_keys(value: object) -> set[str]:
    """Spellings that count as this name.

 A middle initial drops, so Sample A. Test is Sample Test.
 Two words also match reversed. Sample Test-Smith stays three words.
 """
    tokens = _name_tokens(value)
    found: list[str] = []

    def add(text: str) -> None:
        if text and text not in found:
            found.append(text)

    add(" ".join(tokens))
    if len(tokens) >= 3:
        trimmed = [tokens[0]] + [token for token in tokens[1:-1] if len(token) != 1] + [tokens[-1]]
        add(" ".join(trimmed))
        if len(trimmed) == 2:
            add(f"{trimmed[1]} {trimmed[0]}")
    if len(tokens) == 2:
        add(f"{tokens[1]} {tokens[0]}")
    return set(found)


def excluded_person(name: object, exclude: object) -> bool:
    """True when this customer is on the do-not-follow list.

 A one-word entry matches that exact outer name (Dana, Dana (Dee)).
 It does not match Dana Smith, and it does not match Avery (Dana).
 A longer entry matches the person, a dropped middle initial, or a
 parenthetical nickname (Avery (Sample Test)).
 """
    raw_name = " ".join(str(name or "").split())
    if not raw_name:
        return False
    if exclude is None:
        entries = list(DEFAULT_EXCLUDE)
    elif isinstance(exclude, str):
        entries = parse_exclude_list(exclude)
    elif isinstance(exclude, (list, tuple)):
        entries = parse_exclude_list(list(exclude))
    else:
        entries = list(DEFAULT_EXCLUDE)
    person_keys = _name_keys(raw_name)
    outer, nicks = _outer_and_nicks(raw_name)
    for entry in entries:
        entry_tokens = _name_tokens(entry)
        if len(entry_tokens) <= 1:
            word = entry_tokens[0] if entry_tokens else ""
            if word and outer.casefold() == word:
                return True
            continue
        entry_keys = _name_keys(entry)
        if person_keys & entry_keys:
            return True
        for nick in nicks:
            if _name_keys(nick) & entry_keys:
                return True
    return False


def _year_in_scope(value: object) -> bool:
    """True when a date or a year number is 2026 or later."""
    day = _as_date(value)
    if day is not None:
        return day.year >= FIRST_WORK_YEAR
    text = str(value or "").strip()
    if len(text) >= 4 and text[:4].isdigit():
        return int(text[:4]) >= FIRST_WORK_YEAR
    return False


def _record_in_scope(rec: dict) -> bool:
    """Estimates and jobs before 2026 are not backfilled."""
    year = str((rec or {}).get("year") or "").strip()
    if year.isdigit():
        return int(year) >= FIRST_WORK_YEAR
    return _year_in_scope((rec or {}).get("stage_changed_on")) or _year_in_scope((rec or {}).get("created_at"))


def _has_newer_contact(rec: dict, rows: list, by_name: dict) -> bool:
    """True when an unanswered quote already has a later touch.

 last_contact after the quote was sent, or a newer estimate for the same
 person, means this quote is not still sitting there with no answer.
 """
    anchor = _anchor(rec, "stage_changed_on", "created_at")
    if anchor is None:
        return False
    name = " ".join(str(rec.get("customer_name") or "").split()).casefold()
    row = by_name.get(name) if name else None
    if isinstance(row, dict):
        touched = _as_date(row.get("last_contact"))
        if touched is not None and touched > anchor:
            return True
    xlsx = str(rec.get("xlsx") or "")
    for other in rows or []:
        if not isinstance(other, dict) or _is_change_order_row(other):
            continue
        if xlsx and str(other.get("xlsx") or "") == xlsx:
            continue
        other_name = " ".join(str(other.get("customer_name") or "").split()).casefold()
        if not name or other_name != name:
            continue
        other_day = _anchor(other, "created_at", "stage_changed_on")
        if other_day is not None and other_day > anchor:
            return True
    return False


def load_settings(*, root: Optional[Path] = None) -> dict:
    """Saved day counts, or the defaults when the file is missing or unreadable."""
    base = default_settings()
    raw = _read_json(_system_path("followup-settings.json", root))
    if not raw:
        return base
    if "exclude" not in raw:
        exclude = list(base["exclude"])
    else:
        try:
            exclude = parse_exclude_list(raw.get("exclude"))
        except FollowupDraftError:
            exclude = list(base["exclude"])
    return {
        "sent_days": _coerce_day_list(raw.get("sent_days"), tuple(base["sent_days"])),
        "invoice_days": _coerce_day_list(raw.get("invoice_days"), tuple(base["invoice_days"])),
        "complete_days": _coerce_one_day(raw.get("complete_days"), int(base["complete_days"])),
        "review_days": _coerce_one_day(raw.get("review_days"), int(base["review_days"])),
        "snooze_days": _coerce_one_day(raw.get("snooze_days"), int(base["snooze_days"])),
        "exclude": exclude,
        "stage_limits": normalize_stage_limits(raw.get("stage_limits")),
    }


def save_settings(settings: dict, *, root: Optional[Path] = None) -> dict:
    """Save day counts and the do-not-follow list. Raises when a number is not a day."""
    import app_users

    app_users.gate_as("send_settings", FollowupDraftError)          #: follow-up day counts and stage limits
    incoming = settings or {}
    if "exclude" in incoming:
        exclude = parse_exclude_list(incoming.get("exclude"))
    else:
        exclude = list(load_settings(root=root).get("exclude") or DEFAULT_EXCLUDE)
    clean = {
        "sent_days": list(parse_day_list(incoming.get("sent_days"))),
        "invoice_days": list(parse_day_list(incoming.get("invoice_days"))),
        "complete_days": parse_one_day(incoming.get("complete_days")),
        "review_days": parse_one_day(incoming.get("review_days")),
        "snooze_days": parse_one_day(incoming.get("snooze_days")),
        "exclude": exclude,
        "stage_limits": normalize_stage_limits(
            incoming.get("stage_limits")
            if "stage_limits" in incoming
            else load_settings(root=root).get("stage_limits")
        ),
    }
    path = _system_path("followup-settings.json", root)
    if path is None:
        raise JobBooksError("Books folder is not set, so the day counts were not saved.")
    _write_json(path, clean)
    return clean


def load_drafts(*, root: Optional[Path] = None) -> dict:
    raw = _read_json(_system_path("followup-drafts.json", root))
    edits = raw.get("edits") if isinstance(raw.get("edits"), dict) else {}
    snooze = raw.get("snooze") if isinstance(raw.get("snooze"), dict) else {}
    ready = raw.get("ready") if isinstance(raw.get("ready"), dict) else {}
    return {"edits": edits, "snooze": snooze, "ready": ready}


def _save_drafts(drafts: dict, *, root: Optional[Path]) -> None:
    path = _system_path("followup-drafts.json", root)
    if path is None:
        raise JobBooksError("Books folder is not set, so the draft was not saved.")
    _write_json(
        path,
        {
            "edits": drafts.get("edits") or {},
            "snooze": drafts.get("snooze") or {},
            "ready": drafts.get("ready") or {},
        },
    )


def save_draft_text(
    item_id: str,
    *,
    subject: str,
    message: str,
    root: Optional[Path] = None,
) -> None:
    """Remember Ed's edited wording. Does not send."""
    key = str(item_id or "").strip()
    if not key:
        raise FollowupDraftError("This draft has no id.")
    sub = " ".join(str(subject or "").split())
    body = str(message or "").strip()
    if not sub or not body:
        raise FollowupDraftError("Subject and message both need words.")
    problems = draft_problems(sub, body)
    if problems:
        raise FollowupDraftError(problems[0])
    drafts = load_drafts(root=root)
    drafts["edits"][key] = {"subject": sub, "message": body}
    _save_drafts(drafts, root=root)


def snooze_followup(
    item_id: str,
    *,
    days: object,
    today: Optional[date] = None,
    root: Optional[Path] = None,
) -> str:
    """Hide this draft until ``days`` from today. Does not send."""
    key = str(item_id or "").strip()
    if not key:
        raise FollowupDraftError("This draft has no id.")
    n = parse_one_day(days)
    when = _today(today) + timedelta(days=n)
    drafts = load_drafts(root=root)
    drafts["snooze"][key] = when.isoformat()
    _save_drafts(drafts, root=root)
    return when.isoformat()


def _forget_draft(item_id: str, *, root: Optional[Path]) -> None:
    key = str(item_id or "").strip()
    if not key:
        return
    drafts = load_drafts(root=root)
    edits = dict(drafts.get("edits") or {})
    snooze = dict(drafts.get("snooze") or {})
    ready = dict(drafts.get("ready") or {})
    if key not in edits and key not in snooze and key not in ready:
        return
    edits.pop(key, None)
    snooze.pop(key, None)
    ready.pop(key, None)
    _save_drafts({"edits": edits, "snooze": snooze, "ready": ready}, root=root)


def skip_log_path(*, root: Optional[Path] = None) -> Optional[Path]:
    """Append-only skip log under the books _SYSTEM folder."""
    return _system_path("followup-skips.jsonl", root)


def load_skip_log(*, root: Optional[Path] = None) -> list[dict]:
    """Skip rows. A missing or unreadable file is an empty log, not an error."""
    path = skip_log_path(root=root)
    if path is None or not path.is_file():
        return []
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return []
    rows: list[dict] = []
    for line in text.splitlines():
        piece = line.strip()
        if not piece:
            continue
        try:
            raw = json.loads(piece)
        except ValueError:
            continue
        if isinstance(raw, dict):
            rows.append(raw)
    return rows


def _skipped_card_ids(*, root: Optional[Path] = None) -> set[str]:
    found: set[str] = set()
    for row in load_skip_log(root=root):
        card = str(row.get("card_id") or "").strip()
        if card:
            found.add(card)
    return found


def _skip_record(item: dict, day: str) -> dict:
    kind = str((item or {}).get("kind") or "").strip()
    return {
        "card_id": str((item or {}).get("id") or "").strip(),
        "customer_id": str((item or {}).get("customer_name") or "").strip(),
        "job_id": str((item or {}).get("job_key") or "").strip(),
        "reminder_type": kind,
        "skipped_on": day,
    }


def skip_followup(item: dict, *, when: Optional[date] = None, root: Optional[Path] = None) -> str:
    """Hide this draft and append one line to the skip log.

 Does not email or text, and does not write customers.json.
 """
    key = str((item or {}).get("id") or "").strip()
    if not key:
        raise FollowupDraftError("This draft has no id.")
    day = (when or date.today()).isoformat()
    path = skip_log_path(root=root)
    if path is None:
        raise JobBooksError("Books folder is not set, so the skip was not saved.")
    followup_store.append_jsonl(path, _skip_record(item, day))
    _forget_draft(key, root=root)
    return day


def prepare_approve(item: dict, *, root: Optional[Path] = None) -> dict:
    """Copy text and a one-person mailto. ``sends`` is always False.

 Does not send. A person on the do-not-follow list cannot be approved.
 """
    subject = " ".join(str((item or {}).get("subject") or "").split())
    message = str((item or {}).get("message") or "").strip()
    problems = draft_problems(subject, message)
    if problems:
        raise FollowupDraftError(problems[0])
    if not subject or not message:
        raise FollowupDraftError("Subject and message both need words.")
    who = str((item or {}).get("customer_name") or "")
    if excluded_person(who, load_settings(root=root).get("exclude")):
        raise FollowupDraftError("This person is on the do-not-follow-up list.")
    email = one_person_email(
        str(item.get("customer_email") or ""),
        str(item.get("customer_name") or ""),
    )
    return {
        "copy": message,
        "subject": subject,
        "mailto": mailto_for(to=email, subject=subject, message=message),
        "sends": False,
        "ready": bool((item or {}).get("ready")),
    }


def approve_followup(
    item: dict,
    *,
    today: Optional[date] = None,
    root: Optional[Path] = None,
) -> dict:
    """Mark one draft ready for Ed to send himself. Does not email or text.

 The mailto link is only built here, after this explicit approve.
 Skip still takes the draft off the list. Approve does not.
 """
    key = str((item or {}).get("id") or "").strip()
    if not key:
        raise FollowupDraftError("This draft has no id.")
    prepared = prepare_approve(item, root=root)
    drafts = load_drafts(root=root)
    drafts["edits"][key] = {"subject": prepared["subject"], "message": prepared["copy"]}
    ready = dict(drafts.get("ready") or {})
    ready[key] = {
        "on": _today(today).isoformat(),
        "subject": prepared["subject"],
        "message": prepared["copy"],
    }
    drafts["ready"] = ready
    _save_drafts(drafts, root=root)
    prepared["ready"] = True
    prepared["sends"] = False
    return prepared


def _invoice_rows(root: Optional[Path]) -> list[dict]:
    """Read the ledger file if it is already there. Does not create it."""
    try:
        base = root if root is not None else books_root(require=False)
    except JobBooksError:
        base = None
    if base is None:
        return []
    path = Path(base) / "_SYSTEM" / "invoice-book.json"
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = raw.get("rows") if isinstance(raw, dict) else None
    return [r for r in rows or [] if isinstance(r, dict)]


def _anchor(rec: dict, *keys: str) -> Optional[date]:
    """First date that is really there.

 A blank field is skipped. A field with text that is not a date stops the
 search, so a 2026 import date cannot stand in for an old last contact.
 """
    for key in keys:
        if key not in (rec or {}):
            continue
        raw = (rec or {}).get(key)
        if raw is None:
            continue
        if isinstance(raw, str) and not raw.strip():
            continue
        return _as_date(raw)
    return None


def sent_stamp_field(days: int) -> str:
    if int(days) == 3:
        return "followup_sent_3_on"
    if int(days) == 7:
        return "followup_sent_7_on"
    return ""


def _greeting_from(rec: dict) -> str:
    who = str((rec or {}).get("customer_name") or (rec or {}).get("name") or "")
    if not _is_person_name(who):
        return "there"
    return _salutation(who)


def _sign_off() -> tuple[str, str]:
    """Follow-up name and shop. This install is Ed at The Remediation Tech."""
    from shop_profiles import business_name, signer_name

    return signer_name(), business_name()


def _sent_message(rec: dict, days: int) -> tuple[str, str]:
    first = _greeting_from(rec)
    label = _estimate_phrase(rec)
    subject = _cap_first(label)
    signer, shop = _sign_off()
    if days <= 3:
        body = (
            f"Hi {first}, this is {signer} with {shop}. "
            f"Checking in on {label}. Happy to walk through it."
        )
    else:
        body = (
            f"Hi {first}, this is {signer}. Still happy to go over {label} "
            "if you have questions."
        )
    return _checked(subject, body)


def _review_request_body(first: str) -> str:
    """Won jobs and closed jobs share this note. The link sits on its own line."""
    url = _google_review_url()
    signer, _shop = _sign_off()
    return (
        f"Hi {first}, thanks again for having me out. "
        f"If you get a minute, a quick review would mean a lot:\n{url}\n\nThanks, {signer}"
    )


def _review_message(rec: dict) -> tuple[str, str]:
    first = _greeting_from(rec)
    subject = "How did everything turn out?"
    return _checked(subject, _review_request_body(first))


def _complete_message(rec: dict) -> tuple[str, str]:
    first = _greeting_from(rec)
    room = _room_noun(rec)
    if room:
        subject = f"Thanks for having us do your {room}"
    else:
        subject = "Thanks for having us"
    return _checked(subject, _review_request_body(first))


def _invoice_message(
    name: str,
    number: object,
    balance: object,
    days: int,
    job: str,
    *,
    pay_card: str = "",
    pay_ach: str = "",
) -> tuple[str, str]:
    first = _salutation(name) if _is_person_name(name) else "there"
    bal = _money(balance) or "a balance"
    spoken = _spoken_work(job)
    subject = f"Invoice {number} for {spoken}"
    lines = [
        f"Hi {first}, a gentle reminder that invoice {number} for {spoken} still has {bal} open."
    ]
    card = _safe_url(pay_card)
    ach = _safe_url(pay_ach)
    if card or ach:
        lines.append("Here is the pay link if you want to use it.")
    if card:
        lines.append(f"Credit card: {card}")
        lines.append(_credit_card_fee_line())
    if ach:
        lines.append(f"Bank transfer: {ach}")
    if days > 14:
        lines.append("Let me know if you have questions.")
    return _checked(subject, "\n".join(lines))


def _customer_message(row: dict) -> tuple[str, str]:
    first = _salutation(str(row.get("name") or ""))
    job = str(row.get("job_type") or "").strip()
    if job and job not in ("Other", "Multiple") and _is_short_plain(job):
        work = f"your {job.lower()} project"
    else:
        work = "your project"
    signer, shop = _sign_off()
    subject = f"Checking in from {shop}"
    body = (
        f"Hi {first}, this is {signer}. Checking in on {work}. "
        "Let me know if there is anything I can help with."
    )
    return _checked(subject, body)


def _base_item(**fields) -> dict:
    item = {
        "id": "",
        "kind": "",
        "days": 0,
        "due_on": "",
        "reason": "",
        "customer_name": "",
        "customer_phone": "",
        "customer_phone_href": "",
        "customer_email": "",
        "job": "",
        "job_key": "",
        "work": "",
        "xlsx": "",
        "invoice_number": None,
        "balance": None,
        "pay_link_card": "",
        "pay_link_ach": "",
        "subject": "",
        "message": "",
        "stamp_field": "",
    }
    item.update(fields)
    return item


def _customer_due_items(row: dict, day: date) -> list[tuple[str, str]]:
    """Open follow-up dates that are today or overdue. The old date counts too."""
    import customer_store

    found: list[tuple[str, str]] = []
    seen: set[str] = set()
    for task in customer_store.tasks_view(row):
        if task.get("done"):
            continue
        due_on = str(task.get("date") or "")[:10]
        if not due_on or due_on in seen:
            continue
        try:
            if datetime.strptime(due_on, "%Y-%m-%d").date() > day:
                continue
        except ValueError:
            continue
        seen.add(due_on)
        found.append((due_on, str(task.get("text") or "Follow up")))
    legacy = str((row or {}).get("next_follow_up") or "").strip()[:10]
    if legacy and legacy not in seen:
        try:
            due = datetime.strptime(legacy, "%Y-%m-%d").date()
        except ValueError:
            due = None
        if due is not None and due <= day:
            found.append((legacy, "Follow up"))
    return found


def customer_followups(
    customers: list[dict],
    *,
    today: Optional[date] = None,
    exclude: Optional[list] = None,
    root: Optional[Path] = None,
) -> list[dict]:
    """Due follow-up dates and open tasks. Read only. Lost never comes due.

 One task is one draft. Rows are not merged when they share an address.
 A follow-up dated before 2026 is left alone. Names on the exclusion list
 are left alone. ``exclude`` None uses the built-in list. A skipped card
 stays hidden by the skip log.
 """
    import customer_store

    day = _today(today)
    try:
        stamps = saved_estimates.load_followup_stamps(root=root)
    except JobBooksError:
        stamps = {}
    blocked = list(DEFAULT_EXCLUDE) if exclude is None else list(exclude)
    skipped = _skipped_card_ids(root=root)
    out: list[dict] = []
    seen: set[str] = set()
    for row in customers or []:
        if str((row or {}).get("status") or "") == "Lost":
            continue
        if not customer_store.follow_up_due(row, today=day):
            continue
        name = " ".join(str(row.get("name") or "").split())
        if not name or excluded_person(name, blocked):
            continue
        key = name.casefold()
        for due_on, label in _customer_due_items(row, day):
            if not _year_in_scope(due_on):
                continue
            item_id = f"customer:{key}:{due_on}"
            if item_id in seen or stamps.get(item_id) or item_id in skipped:
                continue
            seen.add(item_id)
            subject, message = _customer_message(row)
            task_line = label if label and label != "Follow up" else ""
            if task_line:
                message = f"{message} Task: {task_line}"
            phone = one_person_phone(str(row.get("phone") or ""), name)
            out.append(
                _base_item(
                    id=item_id,
                    kind="customer",
                    days=0,
                    due_on=due_on,
                    reason="check-in",
                    customer_name=name,
                    customer_phone=phone["display"],
                    customer_phone_href=phone["href"],
                    customer_email=one_person_email(str(row.get("email") or ""), name),
                    job=row.get("job_type") or "",
                    work=task_line,
                    subject=subject,
                    message=message,
                    stamp_field="next_follow_up",
                )
            )
    return out


def complete_customer_followups(
    customers: list[dict],
    *,
    today: Optional[date] = None,
    root: Optional[Path] = None,
    settings: Optional[dict] = None,
    skip_names: Optional[set] = None,
) -> list[dict]:
    """Thank-you and review when the customer row is marked Complete.

 A won or closed job for that same person owns the draft instead, so this
 does not add a second note. Another person at the same address still gets
 their own draft.
 """
    day = _today(today)
    cfg = settings or load_settings(root=root)
    wait = int(cfg.get("complete_days") or REVIEW_DAYS)
    try:
        stamps = saved_estimates.load_followup_stamps(root=root)
    except JobBooksError:
        stamps = {}
    blocked = {str(n or "").casefold() for n in (skip_names or set())}
    exclude = cfg.get("exclude")
    if exclude is None:
        exclude = list(DEFAULT_EXCLUDE)
    out: list[dict] = []
    seen: set[str] = set()
    for row in customers or []:
        if str(row.get("status") or "").strip().casefold() != "complete":
            continue
        name = " ".join(str(row.get("name") or "").split())
        if not name or excluded_person(name, exclude):
            continue
        key = name.casefold()
        if key in seen or key in blocked:
            continue
        seen.add(key)
        stamp_id = f"complete:{key}"
        if stamps.get(stamp_id):
            continue
        anchor = _anchor(row, "last_contact", "updated_at", "created_at")
        if anchor is None or not _year_in_scope(anchor) or day < anchor + timedelta(days=wait):
            continue
        subject, message = _complete_message(row)
        phone = one_person_phone(str(row.get("phone") or ""), name)
        out.append(
            _base_item(
                id=stamp_id,
                kind="complete",
                days=wait,
                due_on=(anchor + timedelta(days=wait)).isoformat(),
                reason="complete",
                customer_name=name,
                customer_phone=phone["display"],
                customer_phone_href=phone["href"],
                customer_email=one_person_email(str(row.get("email") or ""), name),
                job=row.get("job_type") or "",
                subject=subject,
                message=message,
                stamp_field="",
            )
        )
    return out


def _is_change_order_row(rec: dict) -> bool:
    snap = rec.get("snapshot") if isinstance(rec.get("snapshot"), dict) else {}
    return str(snap.get("doc_kind") or "") == "change_order"


def _linked_customer(job_key: object, customers: list) -> Optional[dict]:
    """Customer row whose estimate link points at this job folder."""
    key = str(job_key or "").strip().casefold()
    if not key:
        return None
    pattern = re.compile(rf"(?<![\w]){re.escape(key)}(?![\w])")
    for row in customers or []:
        if not isinstance(row, dict):
            continue
        link = str(row.get("estimate_link") or "").casefold()
        if pattern.search(link):
            return row
    return None


def _person_from_record(rec: dict, customers: list) -> str:
    """Real customer name. A folder code is never a name."""
    snap = rec.get("snapshot") if isinstance(rec.get("snapshot"), dict) else {}
    sheet = snap.get("sheet_data") if isinstance(snap.get("sheet_data"), dict) else {}
    linked = _linked_customer(rec.get("job_key"), customers)
    candidates = [
        rec.get("customer_name"),
        snap.get("customer_name"),
        sheet.get("customer_name"),
        linked.get("name") if isinstance(linked, dict) else "",
    ]
    for cand in candidates:
        if _is_person_name(cand):
            return " ".join(str(cand).split())
    return ""


def _index_customers(customers: list) -> dict[str, dict]:
    """First row for each name. A second row with the same name is not merged in."""
    by: dict[str, dict] = {}
    for row in customers or []:
        if not isinstance(row, dict):
            continue
        name = " ".join(str(row.get("name") or "").split())
        if not name:
            continue
        key = name.casefold()
        if key not in by:
            by[key] = row
    return by


def _attach_person(item: dict, by_name: dict[str, dict]) -> dict:
    name = str(item.get("customer_name") or "")
    row = by_name.get(name.casefold())
    if row is None:
        email_src = str(item.get("customer_email") or "")
        phone_src = str(item.get("customer_phone") or "")
    else:
        email_src = str(row.get("email") or "")
        phone_src = str(row.get("phone") or "")
    phone = one_person_phone(phone_src, name)
    item["customer_email"] = one_person_email(email_src, name)
    if phone["display"]:
        item["customer_phone"] = phone["display"]
        item["customer_phone_href"] = phone["href"]
    elif row is not None:
        item["customer_phone"] = ""
        item["customer_phone_href"] = ""
    site = str(item.pop("site_address", "") or "")
    home = str(row.get("address") or "") if isinstance(row, dict) else ""
    item["directions_href"] = directions_link.directions_for(
        site_address=site,
        customer_address=home,
    )
    return item


#a follow-up draft for a TEST job, made by hand, so the follow-up send and
# Mark done can be tried. TEST* jobs only. It is the 3-day quote nudge with the TEST estimate's own words. It can only
# ever go to the test inbox (email_outbox.followup_entry makes it a test send), and it changes no send switch.
TEST_DRAFTS_FILE = "followup-test-drafts.json"
TEST_DRAFT_DAYS = 3
TEST_DRAFT_REASON = "test draft"


def _test_drafts_path() -> Path:
    from test_paths import sandbox

    return sandbox("estimator") / TEST_DRAFTS_FILE


def is_test_record(rec: dict) -> bool:
    """A saved estimate whose job key, last name or customer name starts with TEST (test_paths.is_test_label)."""
    from test_paths import is_test_label

    snap = rec.get("snapshot") if isinstance(rec.get("snapshot"), dict) else {}
    return is_test_label(rec.get("job_key"), rec.get("last_name"), rec.get("customer_name"),
                         snap.get("job_key"), snap.get("last_name"), snap.get("customer_name"))


def test_estimates(*, root: Optional[Path] = None) -> list[dict]:
    """Saved TEST estimates a test follow-up draft can be made for (no change orders)."""
    try:
        rows = saved_estimates.list_estimates(root=root, include_test=True)
    except JobBooksError:
        return []
    return [r for r in rows if is_test_record(r) and not _is_change_order_row(r) and str(r.get("xlsx") or "")]


def load_test_drafts() -> dict:
    raw = _read_json(_test_drafts_path())
    rows = raw.get("drafts") if isinstance(raw.get("drafts"), dict) else {}
    return {str(k): str(v) for k, v in rows.items()}


def make_test_draft(xlsx: object, *, today: Optional[date] = None, root: Optional[Path] = None) -> str:
    """Ask for a follow-up draft on one saved TEST estimate. Returns the draft's id. Refuses a job that is not TEST.
 Sends nothing. A draft that was marked done can be made again: its done stamp is cleared on that TEST file."""
    path = str(xlsx or "").strip()
    rec = next((r for r in test_estimates(root=root) if str(r.get("xlsx")) == path), None)
    if rec is None:
        raise FollowupDraftError("A test follow-up draft is for a saved TEST estimate only.")
    drafts = load_test_drafts()
    drafts[path] = _today(today).isoformat()
    target = _test_drafts_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    _write_json(target, {"drafts": drafts})
    field = sent_stamp_field(TEST_DRAFT_DAYS)
    if field and rec.get(field):
        saved_estimates.mark_status(Path(path), saved_estimates.normalize_status(rec.get("status") or "open"),
                                    **{field: ""})
    return f"sent:{TEST_DRAFT_DAYS}:{path}"


def _test_draft_items(day: date, root: Optional[Path]) -> list[dict]:
    drafts = load_test_drafts()
    if not drafts:
        return []
    try:
        import email_outbox

        inbox = (email_outbox.test_addresses() or [""])[0]
    except Exception:
        inbox = ""
    field = sent_stamp_field(TEST_DRAFT_DAYS)
    items = []
    for rec in test_estimates(root=root):
        path = str(rec.get("xlsx"))
        if path not in drafts or (field and rec.get(field)):
            continue                                   # not asked for, or Mark done already
        who = " ".join(str(rec.get("customer_name") or rec.get("last_name") or "TEST").split())
        subject, message = _sent_message(dict(rec, customer_name=who), TEST_DRAFT_DAYS)
        items.append(_base_item(
            id=f"sent:{TEST_DRAFT_DAYS}:{path}", kind="sent", days=TEST_DRAFT_DAYS, due_on=day.isoformat(),
            reason=TEST_DRAFT_REASON, customer_name=who, customer_phone="", customer_email=inbox,
            job=card_job_text(rec.get("job"), rec.get("work")), job_key=str(rec.get("job_key") or ""),
            work=rec.get("work") or "", xlsx=path, site_address="", subject=subject, message=message,
            stamp_field=field, test_draft=True))
    return items


def _overlay_drafts(due: list[dict], day: date, root: Optional[Path]) -> list[dict]:
    drafts = load_drafts(root=root)
    edits = drafts.get("edits") or {}
    snooze = drafts.get("snooze") or {}
    ready = drafts.get("ready") or {}
    out: list[dict] = []
    for item in due:
        key = str(item.get("id") or "")
        until = _as_date(snooze.get(key))
        if until is not None and day < until:
            continue
        edit = edits.get(key) if isinstance(edits.get(key), dict) else None
        if edit:
            subject = " ".join(str(edit.get("subject") or "").split())
            message = str(edit.get("message") or "").strip()
            if subject:
                item["subject"] = subject
            if message:
                item["message"] = message
        ready_row = ready.get(key) if isinstance(ready.get(key), dict) else None
        item["ready"] = bool(ready_row)
        if ready_row and ready_row.get("on"):
            item["ready_on"] = str(ready_row.get("on"))
        out.append(item)
    return out


def lab_shows_test_drafts() -> bool:
    """Hand-made TEST drafts show on the Today page and the short Jobs list only on lab (the training board). On live
 they stay on the Follow-ups tab, where they are made."""
    return _training_board_on()


def due_followups(
    *,
    today: Optional[date] = None,
    root: Optional[Path] = None,
    customers: Optional[list] = None,
    test_drafts: bool = False,
) -> list[dict]:
    """Follow-up drafts that are due. Does not email, text, or create a Stripe page.

 test_drafts: also the hand-made TEST drafts. Off unless the caller asks: the Follow-ups tab asks; the
 Today page and the short Jobs list ask only on lab; the daily digest never does.

 customers: rows for next_follow_up and Complete. None → read customers.json,
 but only on the real books root (root is None); a test root never reads the
 real list.
 """
    day = _today(today)
    if customers is None and root is None:
        try:
            import customer_store

            customers = customer_store.load_customers()
        except Exception:
            customers = []
    settings = load_settings(root=root)
    try:
        rows = saved_estimates.list_estimates(root=root)
    except JobBooksError:
        rows = []
    try:
        stamps = saved_estimates.load_followup_stamps(root=root)
    except JobBooksError:
        stamps = {}
    by_key: dict[str, dict] = {}
    for rec in rows:
        if _is_change_order_row(rec):
            continue
        key = str(rec.get("job_key") or "").strip()
        if key and key not in by_key:
            by_key[key] = rec

    people = list(customers or [])
    by_name = _index_customers(people)
    exclude = settings.get("exclude")
    if exclude is None:
        exclude = list(DEFAULT_EXCLUDE)

    due: list[dict] = []
    job_people: set[str] = set()
    asked_names: set[str] = set()
    for rec in rows:
        if _is_change_order_row(rec):
            continue
        stage = saved_estimates.stage_from_snapshot(
            {
                "status": rec.get("status"),
                "stage": rec.get("stage"),
            }
        )
        job_key = str(rec.get("job_key") or "")
        linked = _linked_customer(job_key, people)
        who = _person_from_record(rec, people)
        person = by_name.get(who.casefold()) if who else None
        if person is None and isinstance(linked, dict):
            person = linked
        emails = []
        if isinstance(person, dict):
            emails.append(person.get("email") or "")
        snap = rec.get("snapshot") if isinstance(rec.get("snapshot"), dict) else {}
        emails.append(snap.get("customer_email") or "")
        # Won and declined quotes are not nudged. Reviews for a won or closed
        # job still run below, and only for 2026 work onward.
        if stage == "lost":
            continue
        if not _record_in_scope(rec) or excluded_person(who, exclude):
            continue
        if not who:
            continue
        if stage in {"won", "closed"} and who:
            job_people.add(who.casefold())
        if rec.get("review_asked_on") and who:
            asked_names.add(who.casefold())
        xlsx = str(rec.get("xlsx") or "")
        if stage == "sent" and not rec.get("accepted_on"):
            if _has_newer_contact(rec, rows, by_name):
                continue
            anchor = _anchor(rec, "stage_changed_on", "created_at")
            if anchor is not None:
                for n in settings["sent_days"]:
                    field = sent_stamp_field(int(n))
                    stamp_id = f"sent:{n}:{xlsx}"
                    if field and rec.get(field):
                        continue
                    if not field and stamps.get(stamp_id):
                        continue
                    if day < anchor + timedelta(days=int(n)):
                        continue
                    named = dict(rec)
                    named["customer_name"] = who
                    subject, message = _sent_message(named, int(n))
                    due.append(
                        _base_item(
                            id=stamp_id,
                            kind="sent",
                            days=int(n),
                            due_on=(anchor + timedelta(days=int(n))).isoformat(),
                            reason="no-reply",
                            customer_name=who,
                            customer_phone=rec.get("customer_phone") or "",
                            customer_email=(emails[0] if emails else "") or "",
                            job=card_job_text(rec.get("job"), rec.get("work")),
                            job_key=job_key,
                            work=rec.get("work") or "",
                            xlsx=xlsx,
                            site_address=rec.get("customer_address") or "",
                            subject=subject,
                            message=message,
                            stamp_field=field,
                        )
                    )
        if stage in {"won", "closed"} and not rec.get("review_asked_on"):
            anchor = _anchor(rec, "accepted_on", "stage_changed_on", "created_at")
            wait = int(settings["complete_days"] if stage == "closed" else settings["review_days"])
            if anchor is not None and day >= anchor + timedelta(days=wait):
                named = dict(rec)
                named["customer_name"] = who
                if stage == "closed":
                    subject, message = _complete_message(named)
                    reason = "complete"
                else:
                    subject, message = _review_message(named)
                    reason = "won"
                due.append(
                    _base_item(
                        id=f"review:{wait}:{xlsx}",
                        kind="review",
                        days=wait,
                        due_on=(anchor + timedelta(days=wait)).isoformat(),
                        reason=reason,
                        customer_name=who,
                        customer_phone=rec.get("customer_phone") or "",
                        customer_email=(emails[0] if emails else "") or "",
                        job=card_job_text(rec.get("job"), rec.get("work")),
                        job_key=job_key,
                        work=rec.get("work") or "",
                        xlsx=xlsx,
                        site_address=rec.get("customer_address") or "",
                        subject=subject,
                        message=message,
                        stamp_field="review_asked_on",
                    )
                )

    invoice_rows = _invoice_rows(root)
    paid_cards, _no_email = paid_thanks(invoice_rows, by_key, people, by_name, day, stamps, exclude,
                                             root=root)
    if paid_cards or any(str(k).startswith(PAID_ID_PREFIX) for k in stamps):
        # (Nov 21): one review ask per person per job. The paid card replaces the job's scheduled review
        # ask, now and after it is sent or marked done.
        covered = {str(c.get("job_key") or "").strip().casefold() for c in paid_cards}
        covered |= {str(k)[len(PAID_ID_PREFIX):].strip().casefold() for k in stamps if str(k).startswith(PAID_ID_PREFIX)}
        due = [item for item in due
               if not (str(item.get("kind") or "") == "review"
                       and str(item.get("job_key") or "").strip().casefold() in covered)]
        due.extend(paid_cards)
        for card in paid_cards:
            asked_names.add(str(card.get("customer_name") or "").casefold())
    for row in invoice_rows:
        if str(row.get("status") or "").casefold() != "open":
            continue
        bal = invoice_book.remaining_balance(row)
        if bal is None or bal <= 0:
            continue
        anchor = _as_date(row.get("date"))
        if str(row.get("type") or "").casefold() == "change":
            import pay_rules

            anchor = pay_rules.invoice_due_day(invoice_rows, row)
            if anchor is None:
                continue
        if anchor is None or not _year_in_scope(anchor):
            continue
        number = row.get("number")
        key = str(row.get("job_key") or "").strip()
        rec = by_key.get(key) or {}
        name = _person_from_record(rec, people) if rec else ""
        linked = _linked_customer(key, people)
        if not name and isinstance(linked, dict):
            name = _person_from_record({"job_key": key}, people)
        if excluded_person(name, exclude):
            continue
        if not name:
            continue
        job_year = str(rec.get("year") or "").strip()
        if job_year.isdigit() and int(job_year) < FIRST_WORK_YEAR:
            continue
        job = card_job_text(row.get("work"), rec.get("job"), rec.get("work"))
        xlsx = str(rec.get("xlsx") or "")
        card = None
        ach = None
        for n in settings["invoice_days"]:
            stamp_id = f"invoice:{number}:{n}"
            if stamps.get(stamp_id):
                continue
            if day < anchor + timedelta(days=int(n)):
                continue
            if card is None:
                card, ach, needs_card = _pay_links_for_reminder(row)
            subject, message = _invoice_message(
                name, number, bal, int(n), job, pay_card=card, pay_ach=ach
            )
            due.append(
                _base_item(
                    id=stamp_id,
                    kind="invoice",
                    days=int(n),
                    due_on=(anchor + timedelta(days=int(n))).isoformat(),
                    reason="past-due",
                    customer_name=name,
                    customer_phone=rec.get("customer_phone") or "",
                    job=job,
                    job_key=key,
                    work=str(row.get("work") or ""),
                    xlsx=xlsx,
                    site_address=rec.get("customer_address") or "",
                    invoice_number=number,
                    balance=bal,
                    pay_link_card=_safe_url(card),
                    pay_link_ach=_safe_url(ach),
                    card_link_needs_action=bool(needs_card),
                    subject=subject,
                    message=message,
                    stamp_field="",
                )
            )

    due.extend(customer_followups(people, today=day, exclude=list(exclude), root=root))
    due.extend(
        complete_customer_followups(
            people,
            today=day,
            root=root,
            settings=settings,
            skip_names=job_people | asked_names,
        )
    )
    due = [
        item
        for item in due
        if not excluded_person(item.get("customer_name"), exclude)
    ]
    for item in due:
        _attach_person(item, by_name)
    due = one_review_ask_per_job(due)
    if test_drafts:
        due.extend(_test_draft_items(day, root))   #: hand-made drafts for TEST jobs
    due = _overlay_drafts(due, day, root)
    hidden = _skipped_card_ids(root=root)
    due = [item for item in due if str(item.get("id") or "") not in hidden]
    due.sort(key=lambda item: (str(item.get("due_on") or ""), str(item.get("customer_name") or ""), item.get("days") or 0))
    for item in due:
        flag = couple_row_flag(str(item.get("customer_name") or ""))
        if flag:
            item["couple_flag"] = flag
    return due


#, Ed's words Nov 21, 2026: "when an invoice is marked paid, the thank you email with the review twist should be
# sent out", then "When marked paid, show the thank-you ready to send and I press Send". A paid invoice makes the
# thank-you and review card (kind "review", the Thank you and review wording) due that day, on the desk Jobs
# Follow-ups section. Nothing sends by itself: the card is Edit the note, "Send to <name>", Mark done, Skip, Snooze.
# The card is read from the invoice book, so every way an invoice becomes paid (desk Mark paid, a payment that covers
# the balance, Stripe, the phone) makes the same one card. Only invoices paid from this date: older paid invoices are
# not dug up.
PAID_THANKS_FROM = date(2026, 11, 21)
PAID_REASON = "paid"
PAID_ID_PREFIX = "review:paid:"
NO_EMAIL_FOR_THANKS = "no single valid email on file, so no thank-you email card"


def paid_thanks_id(job_key: object) -> str:
    """One thank-you card per job, however many of its invoices are paid."""
    return PAID_ID_PREFIX + str(job_key or "").strip()


def is_paid_thanks(item: dict) -> bool:
    return str((item or {}).get("reason") or "") == PAID_REASON and str((item or {}).get("id") or "").startswith(
        PAID_ID_PREFIX)


def desk_only(items: list) -> list:
    """The phone's lists (Jobs short list, Today): the paid thank-you card is desk only (item 4)."""
    return [item for item in items or [] if not is_paid_thanks(item)]


def _training_board_on() -> bool:
    """The lab training board (lab_training.training_board_on). Off on live, and off where lab_training is absent."""
    try:
        import lab_training
    except ImportError:
        return False
    try:
        return bool(lab_training.training_board_on())
    except Exception:
        return False


def _book_rows(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = raw.get("rows") if isinstance(raw, dict) else None
    return [r for r in rows or [] if isinstance(r, dict)]


def lab_test_paid_inputs(root: Optional[Path] = None) -> tuple[list[dict], dict]:
    """ (Ed's GO, Nov 21, 2026): on the lab training board only, the paid thank-you card also reads the T- rows
 of the TEST invoice books (the books root's and the TEST root's) and the saved TEST estimates under the TEST root,
 so it can be tried with TEST data. Read only. Empty when the training board is off, which is always the case on
 live. The TEST-job company-number guard in invoice_book is not touched: TEST invoices still only get T- numbers."""
    if not _training_board_on():
        return [], {}
    rows: list[dict] = []
    seen: set[str] = set()
    paths = []
    try:
        base = root if root is not None else books_root(require=False)
    except JobBooksError:
        base = None
    if base is not None:
        paths.append(Path(base) / "_SYSTEM" / "invoice-book-test.json")
    try:
        paths.append(invoice_book.test_books_root(create=False) / "_SYSTEM" / "invoice-book-test.json")
    except Exception:
        pass
    for path in paths:
        for row in _book_rows(path):
            number = str(row.get("number") or "").strip()
            if not number.upper().startswith("T-") or number in seen:
                continue
            seen.add(number)
            rows.append(row)
    recs: dict = {}
    try:
        listed = saved_estimates.list_estimates(root=root, include_test=True)
    except JobBooksError:
        listed = []
    for rec in listed:
        key = str(rec.get("job_key") or "").strip()
        if rec.get("test_estimate") and key and key not in recs and not _is_change_order_row(rec):
            recs[key] = rec
    return rows, recs


def paid_thanks(invoice_rows: list, by_key: dict, people: list, by_name: dict, day: date, stamps: dict,
                exclude: object, *, root: Optional[Path] = None) -> tuple[list[dict], list[dict]]:
    """(cards, skipped) for invoices paid on or after PAID_THANKS_FROM and by ``day``. ``skipped`` says who got no
 card and why (no single valid email). On the lab training board the TEST books are read too."""
    test_rows, test_recs = lab_test_paid_inputs(root)
    if test_rows or test_recs:
        invoice_rows = list(invoice_rows or []) + test_rows
        by_key = {**test_recs, **(by_key or {})}
    cards: list[dict] = []
    skipped: list[dict] = []
    seen: set[str] = set()
    paid = []
    for row in invoice_rows or []:
        if str(row.get("status") or "").casefold() != "paid":
            continue
        when = _as_date(row.get("paid_date"))
        key = str(row.get("job_key") or "").strip()
        if when is None or not key or when < PAID_THANKS_FROM or when > day:
            continue
        paid.append((when, row))
    paid.sort(key=lambda pair: pair[0])                       # the first paid invoice of a job makes its card
    for when, row in paid:
        key = str(row.get("job_key") or "").strip()
        card_id = paid_thanks_id(key)
        if card_id in seen:
            continue
        seen.add(card_id)
        if stamps.get(card_id):
            continue                                          # Mark done already
        rec = by_key.get(key) or {}
        if rec.get("review_asked_on"):
            continue                                          # this job was already asked for a review
        name = _person_from_record(rec, people) if rec else ""
        if not name:
            name = _person_from_record({"job_key": key}, people)
        if not name or excluded_person(name, exclude):
            continue
        person = by_name.get(name.casefold())
        if person is None:
            linked = _linked_customer(key, people)
            person = linked if isinstance(linked, dict) else None
        snap = rec.get("snapshot") if isinstance(rec.get("snapshot"), dict) else {}
        raw = (person or {}).get("email") or rec.get("customer_email") or snap.get("customer_email") or ""
        email = one_person_email(str(raw or ""), name)
        if not email:
            skipped.append({"customer_name": name, "job_key": key, "invoice_number": row.get("number"),
                            "reason": NO_EMAIL_FOR_THANKS})
            continue
        named = {**rec, "customer_name": name, "work": rec.get("work") or row.get("work") or ""}
        subject, message = _complete_message(named)
        xlsx = str(rec.get("xlsx") or "")
        cards.append(_base_item(
            id=card_id, kind="review", days=0, due_on=when.isoformat(), reason=PAID_REASON,
            customer_name=name, customer_phone=rec.get("customer_phone") or "", customer_email=email,
            job=card_job_text(row.get("work"), rec.get("job"), rec.get("work")), job_key=key,
            work=str(row.get("work") or rec.get("work") or ""), xlsx=xlsx,
            site_address=rec.get("customer_address") or "", invoice_number=row.get("number"),
            subject=subject, message=message, stamp_field="review_asked_on" if xlsx else "",
            desk_only=True,
        ))
    return cards, skipped


def paid_thanks_skipped(*, today: Optional[date] = None, root: Optional[Path] = None,
                        customers: Optional[list] = None) -> list[dict]:
    """Who got no thank-you card for a paid invoice, and why. Shown on the desk Jobs Follow-ups section."""
    day = _today(today)
    if customers is None and root is None:
        try:
            import customer_store

            customers = customer_store.load_customers()
        except Exception:
            customers = []
    try:
        rows = saved_estimates.list_estimates(root=root)
    except JobBooksError:
        rows = []
    try:
        stamps = saved_estimates.load_followup_stamps(root=root)
    except JobBooksError:
        stamps = {}
    by_key: dict = {}
    for rec in rows:
        key = str(rec.get("job_key") or "").strip()
        if key and key not in by_key and not _is_change_order_row(rec):
            by_key[key] = rec
    people = list(customers or [])
    exclude = load_settings(root=root).get("exclude")
    if exclude is None:
        exclude = list(DEFAULT_EXCLUDE)
    return paid_thanks(_invoice_rows(root), by_key, people, _index_customers(people), day, stamps, exclude,
                       root=root)[1]


def one_review_ask_per_job(items: list) -> list:
    """One "Ask for a review" draft per person per job .

 A job folder can hold more than one won estimate (a kitchen and a service call under one job key), and each
 made its own review ask, a day or so apart. The key is the job (person + job key); with no job key it is the
 person and the kind. The newest due date is kept. Other kinds are not touched.
 """
    keep: dict = {}
    for n, item in enumerate(items or []):
        if str(item.get("kind") or "") != "review":
            continue
        who = " ".join(str(item.get("customer_name") or "").split()).casefold()
        key = (who, str(item.get("job_key") or "").strip().casefold() or "review")
        best = keep.get(key)
        if best is None or str(item.get("due_on") or "") >= str(items[best].get("due_on") or ""):
            keep[key] = n
    winners = set(keep.values())
    out = [item for n, item in enumerate(items or [])
           if str(item.get("kind") or "") != "review" or n in winners]
    # (lab retest of 6ba3d41): on the training board one cast name has many test jobs, each with its own won
    # estimate, all due the same day. One person never gets several review asks on one day: same person, kind and
    # due date collapse to one card, which says how many jobs it covers.
    first: dict = {}
    collapsed: list = []
    for item in out:
        if str(item.get("kind") or "") != "review":
            collapsed.append(item)
            continue
        key = (" ".join(str(item.get("customer_name") or "").split()).casefold(), str(item.get("due_on") or ""))
        if key in first:
            first[key]["also_jobs"] = int(first[key].get("also_jobs") or 0) + 1
            continue
        item = dict(item)
        first[key] = item
        collapsed.append(item)
    return collapsed


def invoice_drafts(items: list | None, number: object) -> list[dict]:
    """Reminder drafts already built for one invoice.

 This only filters a list. It does not email, text, or charge a card.
 """
    want = str(number if number is not None else "").strip()
    if not want:
        return []
    found: list[dict] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("kind") or "") != "invoice":
            continue
        if str(item.get("invoice_number") if item.get("invoice_number") is not None else "").strip() != want:
            continue
        found.append(item)
    return found


def draft_title(item: dict) -> str:
    reason = str(item.get("reason") or "")
    if reason == "complete":
        return "Thank you and review"
    if reason == PAID_REASON:
        return "Paid · thank you and review"
    kind = str(item.get("kind") or "")
    return {
        "sent": f"Quote sent, no reply · {item.get('days')} days",
        "invoice": f"Invoice {item.get('invoice_number')} past due · {item.get('days')} days",
        "review": "Ask for a review",
        "customer": "Customer follow-up",
    }.get(kind, "Follow-up")


def render_markdown(items: list[dict], *, today: Optional[date] = None) -> str:
    """Plain list for the daily file. Still nothing is sent."""
    day = _today(today)
    lines = [
        f"# Follow-ups due {day.isoformat()}",
        "",
        "Nothing in this file is emailed or texted. Open Follow-ups and send it yourself.",
        "",
    ]
    if not items:
        lines.append("None due.")
        lines.append("")
        return "\n".join(lines)
    for item in items:
        title = draft_title(item)
        who = item.get("customer_name") or "Customer"
        lines.append(f"## {title}: {who}")
        lines.append("")
        shown_job = card_job_text(item.get("job"), item.get("work"))
        if shown_job:
            lines.append(f"- Job: {shown_job}")
        if item.get("due_on"):
            lines.append(f"- Due: {item.get('due_on')}")
        if item.get("balance") not in (None, ""):
            lines.append(f"- Balance: {_money(item.get('balance'))}")
        phone = str(item.get("customer_phone") or "").strip()
        if phone:
            lines.append(f"- Phone: {phone}")
        email = str(item.get("customer_email") or "").strip()
        if email:
            lines.append(f"- Email: {email}")
        lines.append(f"- Message: {item.get('message') or ''}")
        lines.append("")
    return "\n".join(lines)
