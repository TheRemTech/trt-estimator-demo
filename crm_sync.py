"""CRM sheet sync. Off unless TRT_CRM_SYNC is yes, true, on, or 1.

The sheet wins when a customer field is blank. Filled fields stay as they
are on both sides. Nothing is deleted or merged. A run is a dry-run diff
until confirm=True. Confirm backs up customers.json first. A sheet backup
tab is written only when Confirm fills a blank on the sheet.

Contact dates on the app (last_contact, next_follow_up, created_at,
updated_at) are never replaced with CRM dates.

Tests pass a fixture. This module does not open the master sheet unless a
caller supplies that id and an HTTP client.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

SHEET_ID = os.environ.get("TRT_CRM_SHEET_ID", "").strip()
SCOPE = "https://www.googleapis.com/auth/spreadsheets"
VALUES_URL = "https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}/values/{range_name}"
TOKENINFO_URL = "https://oauth2.googleapis.com/tokeninfo"
_HOLD_WORD = re.compile(r"\bhold\b", re.IGNORECASE)
_MAILING_TAG = re.compile(
    r"\b(?:partner['’]?s?\s+list|mailing[\s-]+list)\b",
    re.IGNORECASE,
)
# A List cell item: Partner, or Partner's. "Partner, newsletter" splits to Partner.
_LIST_PARTNER_ITEM = re.compile(r"^partner(?:['’]s)?$", re.IGNORECASE)
# HOLD ignores name, email, and address. Phone stays in the check.
_HOLD_SKIP_FIELDS = {"name", "email", "address"}
_HOLD_SKIP_LABELS = {
    "name",
    "full name",
    "email",
    "e-mail",
    "e mail",
    "address",
    "street",
}
_LIST_LABELS = {"list", "tags"}
_HEADER_ALIAS = {
    "name": "name",
    "full name": "name",
    "phone": "phone",
    "cell": "phone",
    "email": "email",
    "e-mail": "email",
    "e mail": "email",
    "address": "address",
    "street": "address",
    "last contact": "last_contact",
    "last_contact": "last_contact",
    "list": "list",
    "tags": "list",
    "notes": "notes",
    "status": "status",
    "source": "source",
    "partner mailing list": "partner_mailing_list",
}

FILL_FIELDS = ("phone", "email", "address")
APP_DATE_FIELDS = ("last_contact", "next_follow_up", "created_at", "updated_at")
DEFAULT_TAB = "CRM"
# No last name holds a household. Each person is their own row.
# Bare Sam is the exact-name hold that matches Sammy.
# Alex and Alexander are the same first name. Sam and Sammy are the same
# first name when a last name follows. Jo Sample is his own row.
_HOLD_HOUSEHOLDS: set[str] = set()
_PARTNER_LIST_VALUES = {"yes", "y", "true", "listed (not mail-ready)"}
_CONTACT_FIELDS = {"phone", "email", "address"}
_COUPLE_SPLIT = re.compile(r"\s+(?:and|&)\s+", re.IGNORECASE)
# A name with one of these words is a business, not two people.
_BUSINESS_WORDS = {
    "co",
    "company",
    "corp",
    "corporation",
    "inc",
    "incorporated",
    "limited",
    "llc",
    "ltd",
    "plumbing",
    "rental",
    "rentals",
    "son",
    "sons",
}
_PARENS = re.compile(r"\(([^)]*)\)")

# Leading titles and trailing generational suffixes are not part of the name.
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
    "rev",
    "reverend",
    "sir",
    "madam",
    "dame",
    "hon",
    "honorable",
    "fr",
    "father",
}
_SUFFIXES = {
    "jr",
    "junior",
    "sr",
    "senior",
    "esq",
    "esquire",
    "phd",
    "md",
    "ii",
    "iii",
    "iv",
    "v",
}

# Named people stay out of a new customers.json row.
_SKIP_NAMES = {
    "sample person",
    "example held name",
}
# Other first names for the same held person. The last name stays.
_FIRST_NAME_FORMS = {
    "alex": ("alexander",),
    "alexander": ("alex",),
}


class CrmSyncError(Exception):
    """CRM sync did not write."""


def enabled() -> bool:
    """On when TRT_CRM_SYNC is yes, true, on, or 1."""
    import env_switch

    return env_switch.on("TRT_CRM_SYNC")


def _require_flag() -> None:
    if not enabled():
        raise CrmSyncError("CRM sync is off.")


def _exact_name(value: object) -> str:
    """Stored spelling. Internal spaces collapse so the dry-run name matches the file."""
    return " ".join(str(value or "").split())


def _key(value: object) -> str:
    """Match key. Internal space collapses so the same person is one row, not a fuzzy merge."""
    return _exact_name(value).casefold()


def _skip_tokens(value: object) -> list[str]:
    """Name tokens for exclusion. A hyphen stays a separator, not a dropped letter."""
    text = _exact_name(value)
    if "," in text:
        last, first = text.split(",", 1)
        text = _exact_name(f"{first} {last}")
    cleaned = []
    for ch in text:
        if ch.isalnum() or ch.isspace() or ch == "&":
            cleaned.append(ch)
        else:
            cleaned.append(" ")
    return [
        token
        for token in _exact_name("".join(cleaned)).casefold().split()
        if token not in _HONORIFICS and token not in _SUFFIXES
    ]


def _remember_key(found: list[str], text: str) -> None:
    if text and text not in found:
        found.append(text)


def _skip_candidates(value: object) -> list[str]:
    """Keys that count as this name.

 A middle initial drops, so 'Sample A. Test' is Sample Test.
 Two words also match reversed, so 'Rivera Alex' is Alex Rivera.
 'Sample Test-Smith' stays three words and does not match Sample Test.
 """
    tokens = _skip_tokens(value)
    found: list[str] = []
    _remember_key(found, " ".join(tokens))
    if len(tokens) >= 3:
        trimmed = [tokens[0]] + [token for token in tokens[1:-1] if len(token) != 1] + [tokens[-1]]
        _remember_key(found, " ".join(trimmed))
        if len(trimmed) == 2:
            _remember_key(found, f"{trimmed[1]} {trimmed[0]}")
    if len(tokens) == 2:
        _remember_key(found, f"{tokens[1]} {tokens[0]}")
    _add_first_name_forms(found)
    return found


def _add_first_name_forms(found: list[str]) -> None:
    """Alex and Alexander, and Sam and Sammy, are one first name when a last name follows.

 A one-word Sam stays the bare-Sam hold. Sam Smith and Sam (Dee) do not become Sammy.
 """
    extra: list[str] = []
    for key in found:
        tokens = key.split()
        if len(tokens) < 2:
            continue
        for alt in _FIRST_NAME_FORMS.get(tokens[0], ()):
            extra.append(" ".join([alt, *tokens[1:]]))
    for key in extra:
        _remember_key(found, key)


def _skip_key(value: object) -> str:
    """Primary exclusion key. See _skip_candidates for the other spellings."""
    found = _skip_candidates(value)
    return found[0] if found else ""


def hold_list() -> tuple[str, ...]:
    """Extra hold names from TRT_CRM_HOLD. Commas, semicolons, or new lines."""
    raw = os.environ.get("TRT_CRM_HOLD", "")
    found: list[str] = []
    for piece in re.split(r"[,;\n]", raw):
        name = _exact_name(piece)
        if name and name not in found:
            found.append(name)
    return tuple(found)


def _strip_parens(value: object) -> tuple[str, list[str]]:
    """Drop parenthetical nicknames from the name and return them separately."""
    text = _exact_name(value)
    nicks = [_exact_name(piece) for piece in _PARENS.findall(text)]
    outer = _exact_name(_PARENS.sub(" ", text))
    return outer, [nick for nick in nicks if nick]


def _is_business_name(value: object) -> bool:
    """Smith & Sons, LLC, Inc, Plumbing, and Rentals stay one row."""
    tokens = re.findall(r"[a-z0-9]+", _exact_name(value).casefold())
    return any(token in _BUSINESS_WORDS for token in tokens)


def _is_combined_name(value: object) -> bool:
    """Two first names joined by '&' or 'and'. A shared last name stays one row."""
    text = _exact_name(value)
    if not text or _is_business_name(text):
        return False
    pieces = [piece.strip() for piece in _COUPLE_SPLIT.split(text) if piece.strip()]
    if len(pieces) != 2:
        return False
    return len(pieces[0].split()) == 1 and len(pieces[1].split()) == 1


def _couple_parts(value: object) -> list[str]:
    """'Sam and Jo Sample' is Sam Sample and Jo Sample. One row stays one row."""
    text = _exact_name(value)
    if not text:
        return []
    pieces = [piece.strip() for piece in _COUPLE_SPLIT.split(text) if piece.strip()]
    if len(pieces) != 2:
        return [text]
    left, right = pieces
    left_tokens = left.split()
    right_tokens = right.split()
    if len(left_tokens) == 1 and len(right_tokens) >= 2:
        return [f"{left_tokens[0]} {right_tokens[-1]}", right]
    if len(right_tokens) == 1 and len(left_tokens) >= 2:
        return [left, f"{right_tokens[0]} {left_tokens[-1]}"]
    return [text]


def _name_forms(value: object) -> list[str]:
    """Spellings used for a hold match: outer name, each partner, and nicknames."""
    outer, nicks = _strip_parens(value)
    found: list[str] = []

    def add(text: str) -> None:
        for key in _skip_candidates(text):
            _remember_key(found, key)

    if outer:
        add(outer)
        for part in _couple_parts(outer):
            add(part)
    for nick in nicks:
        add(nick)
    return found


def _hold_households() -> set[str]:
    """No household last names. A TRT_CRM_HOLD entry holds that person only."""
    return set(_HOLD_HOUSEHOLDS)


def _explicit_hold_keys() -> set[str]:
    found: set[str] = set()
    for name in hold_list():
        found.update(_name_forms(name))
    return found


def _matched_skip(value: object) -> str:
    forms = _name_forms(value)
    extra = _explicit_hold_keys()
    for key in forms:
        if key in _SKIP_NAMES or key in extra:
            return key
    households = _hold_households()
    for key in forms:
        tokens = [token for token in key.split() if token not in {"and", "&"}]
        if tokens and tokens[-1] in households:
            return tokens[-1]
    return ""


def _partner_list_value(value: object) -> bool:
    folded = " ".join(str(value or "").casefold().split())
    return folded in _PARTNER_LIST_VALUES


def _partner_mailing_column(row: dict) -> bool:
    """The Partner mailing list column. Yes or Listed (not mail-ready) skips the row."""
    if _partner_list_value((row or {}).get("partner_mailing_list")):
        return True
    columns = row.get("_columns") if isinstance(row, dict) else None
    if isinstance(columns, dict):
        for label, value in columns.items():
            if str(label).casefold() == "partner mailing list" and _partner_list_value(value):
                return True
    return False


def sheet_tab() -> str:
    """Tab to read. The live sheet tab is CRM. TRT_CRM_TAB overrides that default."""
    tab = os.environ.get("TRT_CRM_TAB", "").strip().strip("'")
    if not tab:
        return DEFAULT_TAB
    if "!" in tab or "/" in tab or "\n" in tab:
        raise CrmSyncError("The CRM tab name is not valid.")
    return tab


def sheet_range() -> str:
    """A1 range for the CRM tab. Defaults to CRM!A1:Z."""
    tab = sheet_tab()
    if re.fullmatch(r"[A-Za-z0-9_]+", tab):
        return f"{tab}!A1:Z"
    escaped = tab.replace("'", "''")
    return f"'{escaped}'!A1:Z"


def _row_values(row: dict) -> list[str]:
    parts: list[str] = []
    for key, value in (row or {}).items():
        if str(key).startswith("_"):
            continue
        parts.append(str(value or ""))
    columns = row.get("_columns") if isinstance(row, dict) else None
    if isinstance(columns, dict):
        parts.extend(str(value or "") for value in columns.values())
    if isinstance(row, dict) and row.get("_text"):
        parts.append(str(row.get("_text") or ""))
    return parts


def _hold_values(row: dict) -> list[str]:
    """Every column except name, email, and address. Phone stays in."""
    parts: list[str] = []
    for key, value in (row or {}).items():
        if str(key).startswith("_") or str(key).casefold() in _HOLD_SKIP_FIELDS:
            continue
        parts.append(str(value or ""))
    columns = row.get("_columns") if isinstance(row, dict) else None
    if isinstance(columns, dict):
        for label, value in columns.items():
            if str(label).casefold() in _HOLD_SKIP_LABELS:
                continue
            parts.append(str(value or ""))
    return parts


def _list_items(value: object) -> list[str]:
    return [piece.strip() for piece in re.split(r"[,;]", str(value or "")) if piece.strip()]


def _list_column_is_tag(row: dict) -> bool:
    """List cells such as Partner, Partner's, or Partner, newsletter."""
    values = [str((row or {}).get("list") or "")]
    columns = row.get("_columns") if isinstance(row, dict) else None
    if isinstance(columns, dict):
        for label, value in columns.items():
            if str(label).casefold() in _LIST_LABELS:
                values.append(str(value or ""))
    for value in values:
        for piece in _list_items(value):
            if _LIST_PARTNER_ITEM.fullmatch(piece):
                return True
    return False


def _has_mailing_tag(row: dict) -> bool:
    """A mailing-list phrase, or a List cell that names Partner's list."""
    if _MAILING_TAG.search(" ".join(_row_values(row))):
        return True
    return _list_column_is_tag(row)


def _mailing_note(row: dict) -> str:
    """The sheet note Ed needs when a tagged row is left for him to add."""
    notes = str((row or {}).get("notes") or "").strip()
    if notes:
        return notes
    for field in ("list", "source"):
        text = str((row or {}).get(field) or "").strip()
        if text:
            return text
    return ""


def _hold_anywhere(row: dict) -> bool:
    """HOLD in phone and the other columns. Name, email, and address are ignored."""
    return bool(_HOLD_WORD.search(" ".join(_hold_values(row))))


def _is_candy_contact(value: object) -> bool:
    """Exact name Dana, or Dana plus a nickname that is not another skip person.

 'Dana (Sample Test)' is Test. 'Dana (Dee)' is Dana.
 """
    outer, nicks = _strip_parens(value)
    if outer.casefold() != "dana":
        return False
    return not any(_matched_skip(nick) for nick in nicks)


def skip_reason(row: dict) -> str:
    """Why this sheet row must not be added. Empty when it may sync."""
    key = _matched_skip(row.get("name"))
    if not _skip_key(row.get("name")):
        return "blank name"
    if _is_candy_contact(row.get("name")):
        return "excluded"
    if _exact_name(row.get("name")).casefold() == "sam":
        return "hold"
    if _hold_anywhere(row):
        return "hold"
    if key:
        if key == "Sample demo" or _has_mailing_tag(row):
            return "mailing list"
        if key == "Sample test":
            return "excluded"
        if key in {"partner example", "sample four"}:
            return "not added"
        return "hold"
    if _partner_mailing_column(row) or _has_mailing_tag(row):
        return "mailing list"
    if _is_combined_name(row.get("name")):
        return "combined name, fix in sheet"
    return ""


def _clip_caption(bit: str, limit: int = 120) -> str:
    """Keep one Not added reason short. A long sheet note is not copied in full."""
    text = " ".join(str(bit or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def skipped_caption(skipped: list[dict]) -> str:
    """Dry-run line for rows that were not added. Empty when there is nothing to say."""
    excluded: list[str] = []
    splits: list[str] = []
    bits = []
    for item in skipped or []:
        name = str(item.get("name") or "").strip()
        reason = str(item.get("reason") or "")
        if reason == "excluded":
            excluded.append(name)
            continue
        if reason == "combined customer, split in the app":
            splits.append(name)
            continue
        bit = f"{name} ({reason})"
        note = str(item.get("note") or "").strip()
        if note:
            bit += f" — {note}"
        bits.append(_clip_caption(bit))
    parts = []
    if excluded:
        parts.append("Excluded: " + ", ".join(excluded))
    if splits:
        parts.append("Split in the app: " + ", ".join(splits))
    if bits:
        parts.append("Not added: " + ", ".join(bits))
    return ". ".join(parts)


def _append_text(current: str, incoming: str) -> str:
    incoming = str(incoming or "").strip()
    if not incoming:
        return current
    if incoming.casefold() in str(current or "").casefold():
        return current
    return (str(current or "").strip() + " " + incoming).strip()


def _fold_sheet(rows: list[dict]) -> list[dict]:
    """One row per exact name. Later blanks fill from the first row. No fuzzy merge."""
    order: list[str] = []
    folded: dict[str, dict] = {}
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        name = _exact_name(raw.get("name"))
        if not name:
            continue
        key = name.casefold()
        columns = raw.get("_columns") if isinstance(raw.get("_columns"), dict) else {}
        if key not in folded:
            folded[key] = {
                "name": name,
                "phone": str(raw.get("phone") or "").strip(),
                "email": str(raw.get("email") or "").strip(),
                "address": str(raw.get("address") or "").strip(),
                "last_contact": str(raw.get("last_contact") or "").strip(),
                "list": str(raw.get("list") or raw.get("tags") or "").strip(),
                "notes": str(raw.get("notes") or "").strip(),
                "status": str(raw.get("status") or "").strip(),
                "source": str(raw.get("source") or "").strip(),
                "partner_mailing_list": str(raw.get("partner_mailing_list") or "").strip(),
                "_columns": dict(columns),
            }
            order.append(key)
            continue
        current = folded[key]
        for field in ("phone", "email", "address", "last_contact"):
            incoming = str(raw.get(field) or "").strip()
            if not current.get(field) and incoming:
                current[field] = incoming
        for field, incoming in (
            ("list", str(raw.get("list") or raw.get("tags") or "").strip()),
            ("notes", str(raw.get("notes") or "").strip()),
            ("status", str(raw.get("status") or "").strip()),
            ("source", str(raw.get("source") or "").strip()),
        ):
            current[field] = _append_text(str(current.get(field) or ""), incoming)
        incoming_list = str(raw.get("partner_mailing_list") or "").strip()
        if incoming_list and not _partner_list_value(current.get("partner_mailing_list")):
            current["partner_mailing_list"] = incoming_list
        merged = dict(current.get("_columns") or {})
        for col, value in columns.items():
            merged[col] = _append_text(str(merged.get(col) or ""), str(value or ""))
        current["_columns"] = merged
    return [folded[key] for key in order]


def _existing_customer(name: object, have: dict[str, dict]) -> dict | None:
    """The saved row with this full name.

 A bare first name does not match a longer customer, and a longer sheet
 name does not match a customer stored as a first name alone.
 """
    key = _key(name)
    found = have.get(key) if key else None
    if not isinstance(found, dict):
        return None
    sheet_tokens = [token for token in key.split() if token not in {"and", "&"}]
    cust_tokens = [token for token in _key(found.get("name")).split() if token not in {"and", "&"}]
    if len(sheet_tokens) == 1 and len(cust_tokens) > 1:
        return None
    if len(cust_tokens) == 1 and len(sheet_tokens) > 1:
        return None
    return found


def _by_name(customers: list[dict]) -> dict[str, dict]:
    found: dict[str, dict] = {}
    for row in customers:
        if not isinstance(row, dict):
            continue
        key = _key(row.get("name"))
        if key and key not in found:
            found[key] = row
    return found


def diff(sheet_rows: list[dict], customers: list[dict]) -> dict:
    """Dry-run diff. Does not write customers.json or the sheet."""
    _require_flag()
    sheet = _fold_sheet(sheet_rows or [])
    have = _by_name(customers or [])
    adds: list[dict] = []
    customer_fills: list[dict] = []
    sheet_fills: list[dict] = []
    conflicts: list[dict] = []
    skipped: list[dict] = []
    dates_kept: list[dict] = []
    seen_combined: set[str] = set()
    for row in customers or []:
        if not isinstance(row, dict):
            continue
        name = _exact_name(row.get("name"))
        if not name or not _is_combined_name(name):
            continue
        folded = name.casefold()
        if folded in seen_combined:
            continue
        seen_combined.add(folded)
        skipped.append({"name": name, "reason": "combined customer, split in the app"})
    for row in sheet:
        reason = skip_reason(row)
        if reason:
            item = {"name": row["name"], "reason": reason}
            if reason == "mailing list":
                note = _mailing_note(row)
                if note:
                    item["note"] = note
            skipped.append(item)
            continue
        existing = _existing_customer(row["name"], have)
        if existing is None:
            if not any(str(row.get(field) or "").strip() for field in FILL_FIELDS):
                skipped.append({"name": row["name"], "reason": "no contact info"})
                continue
            adds.append(
                {
                    "name": row["name"],
                    "phone": row.get("phone") or "",
                    "email": row.get("email") or "",
                    "address": row.get("address") or "",
                }
            )
            if row.get("last_contact"):
                dates_kept.append(
                    {"name": row["name"], "field": "last_contact", "reason": "app date stays blank"}
                )
            continue
        for field in FILL_FIELDS:
            mine = str(existing.get(field) or "").strip()
            theirs = str(row.get(field) or "").strip()
            if not mine and theirs:
                customer_fills.append(
                    {"name": existing.get("name") or row["name"], "field": field, "value": theirs}
                )
            elif mine and not theirs:
                sheet_fills.append(
                    {"name": row["name"], "field": field, "value": mine}
                )
            elif mine and theirs and mine != theirs:
                conflicts.append(
                    {
                        "name": existing.get("name") or row["name"],
                        "field": field,
                        "customer": mine,
                        "sheet": theirs,
                        "action": "kept both; sheet left unchanged",
                    }
                )
        for field in APP_DATE_FIELDS:
            if str(row.get(field) or "").strip():
                dates_kept.append(
                    {
                        "name": existing.get("name") or row["name"],
                        "field": field,
                        "app": str(existing.get(field) or ""),
                        "sheet": str(row.get(field) or "").strip(),
                    }
                )
    built = {
        "dry_run": True,
        "wrote": False,
        "adds": adds,
        "customer_fills": customer_fills,
        "sheet_fills": sheet_fills,
        "conflicts": conflicts,
        "skipped": skipped,
        "dates_kept": dates_kept,
        "sheet_rows": len(sheet),
        "sheet_hash": _input_hash(sheet_rows),
        "customers_hash": _input_hash(customers),
    }
    built["plan_hash"] = plan_hash(built)
    return built


def _input_hash(rows: object) -> str:
    raw = json.dumps(rows or [], sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def plan_hash(plan: dict) -> str:
    """Hash of the dry-run that Confirm is allowed to apply."""
    payload = {
        "adds": plan.get("adds") or [],
        "customer_fills": plan.get("customer_fills") or [],
        "sheet_fills": plan.get("sheet_fills") or [],
        "conflicts": plan.get("conflicts") or [],
        "skipped": plan.get("skipped") or [],
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _changed(plan: dict) -> bool:
    return bool(
        plan.get("adds")
        or plan.get("customer_fills")
        or plan.get("sheet_fills")
    )


def _backup_customers_file() -> None:
    """Copy customers.json to.bak and a timestamped copy before a confirmed write."""
    import customer_store

    path = customer_store.customers_path()
    if not path.is_file():
        return
    data = path.read_bytes()
    path.with_name(path.name + ".bak").write_bytes(data)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    path.with_name(f"{path.name}.{stamp}.bak").write_bytes(data)


def _backup_customers_locally() -> Optional[Path]:
    """Copy customers.json to estimator/backups/<timestamp>-customers.json.

 This is the backup for a plan that writes customers.json and does not
 fill the sheet. It does not call Sheets.
 """
    import customer_store

    path = customer_store.customers_path()
    if not path.is_file():
        return None
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    folder = path.parent / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / f"{stamp}-customers.json"
    dest.write_bytes(path.read_bytes())
    return dest


def _apply_customers(plan: dict) -> None:
    import customer_store

    now = datetime.now().isoformat(timespec="seconds")

    def mutate(rows):
        by_key = {}
        for index, row in enumerate(rows):
            by_key.setdefault(_key(row.get("name")), index)
        changed = False
        for item in plan.get("adds") or []:
            name = _exact_name(item.get("name"))
            if not name or _key(name) in by_key:
                continue
            rec = {
                "name": name,
                "phone": str(item.get("phone") or "").strip(),
                "email": str(item.get("email") or "").strip(),
                "address": str(item.get("address") or "").strip(),
                "created_at": now,
                "updated_at": now,
            }
            rows.append(rec)
            by_key[_key(name)] = len(rows) - 1
            changed = True
        for item in plan.get("customer_fills") or []:
            index = by_key.get(_key(item.get("name")))
            if index is None:
                continue
            field = str(item.get("field") or "")
            if field not in FILL_FIELDS:
                continue
            if str(rows[index].get(field) or "").strip():
                continue
            rows[index][field] = str(item.get("value") or "").strip()
            rows[index]["updated_at"] = now
            changed = True
        return rows, None, changed

    customer_store._with_customer_lock(mutate)


def _confirm_mismatch(
    plan: dict,
    *,
    plan_hash: str,
    sheet_hash: str,
    customers_hash: str,
) -> None:
    """Name the plan, the sheet, or customers.json. Writes nothing."""
    shown = str(plan_hash or "").strip()
    if not shown:
        raise CrmSyncError("The plan is missing. Confirm was not applied.")
    if shown == plan.get("plan_hash"):
        return
    changed: list[str] = []
    if str(sheet_hash or "").strip() and str(sheet_hash).strip() != str(plan.get("sheet_hash") or ""):
        changed.append("sheet")
    if (
        str(customers_hash or "").strip()
        and str(customers_hash).strip() != str(plan.get("customers_hash") or "")
    ):
        changed.append("customers")
    if changed == ["sheet"]:
        detail = "The sheet changed."
    elif changed == ["customers"]:
        detail = "customers.json changed."
    elif changed == ["sheet", "customers"]:
        detail = "The sheet and customers.json changed."
    else:
        detail = "The sheet or customers.json changed."
    raise CrmSyncError(f"{detail} Confirm was not applied.")


def apply(
    sheet_rows: list[dict],
    customers: list[dict],
    *,
    confirm: bool = False,
    plan_hash: str = "",
    sheet_hash: str = "",
    customers_hash: str = "",
    sheet=None,
) -> dict:
    """Apply the shown plan only when its hash still matches.

 A missing plan, a changed sheet, or a changed customers.json writes nothing.
 A sheet backup tab is created only when the plan fills sheet cells, and
 that backup runs before any customers.json or sheet write. A plan that
 writes only customers.json is copied to estimator/backups first and does
 not need a sheet token.
 """
    import app_users

    app_users.gate_real_as(CrmSyncError)          #: writes real customers and the CRM sheet
    plan = diff(sheet_rows, customers)
    if not confirm:
        return plan
    _confirm_mismatch(
        plan,
        plan_hash=plan_hash,
        sheet_hash=sheet_hash,
        customers_hash=customers_hash,
    )
    if not _changed(plan):
        return plan
    sheet_fills = list(plan.get("sheet_fills") or [])
    if sheet_fills:
        if sheet is None or not hasattr(sheet, "backup"):
            raise CrmSyncError("A sheet backup is required before a CRM write.")
        sheet.backup(list(sheet_rows or []))
        _backup_customers_file()
        _apply_customers(plan)
        sheet.fill(sheet_fills)
    else:
        _backup_customers_locally()
        _backup_customers_file()
        _apply_customers(plan)
    plan["dry_run"] = False
    plan["wrote"] = True
    return plan


def _reject_cookie_token(token: str) -> str:
    secret = str(token or "").strip()
    folded = secret.casefold()
    if (
        not secret
        or any(ch.isspace() for ch in secret)
        or "cookie" in folded
        or ";" in secret
        or "=" in secret
    ):
        raise CrmSyncError("CRM sync needs a scoped token.")
    return secret


def _verify_scope(token: str, http: Callable) -> str:
    """Reject a cookie-style token, then require the spreadsheets scope from tokeninfo."""
    from urllib.parse import quote

    secret = _reject_cookie_token(token)
    response = http(
        {
            "method": "GET",
            "url": TOKENINFO_URL + "?access_token=" + quote(secret, safe=""),
            "headers": {},
        }
    )
    raw = (response or {}).get("scope") if isinstance(response, dict) else ""
    if isinstance(raw, (list, tuple)):
        scopes = [str(item) for item in raw]
    else:
        scopes = str(raw or "").replace(",", " ").split()
    if SCOPE not in scopes:
        raise CrmSyncError("CRM sync needs a scoped token.")
    return secret


def _api_headers(token: str) -> dict:
    return {
        "Authorization": "Bearer " + token,
        "X-Goog-Auth-Scope": SCOPE,
    }


def _values_url(sheet_id: str, range_name: str) -> str:
    from urllib.parse import quote

    return VALUES_URL.format(
        sheet_id=quote(str(sheet_id), safe=""),
        range_name=quote(str(range_name), safe=""),
    )


def fetch_values(
    token: str,
    *,
    sheet_id: str,
    http: Callable,
    range_name: str = "",
) -> list[dict]:
    """Read a sheet with a bearer token. No browser and no cookie header."""
    _require_flag()
    if not str(sheet_id or "").strip():
        raise CrmSyncError("No CRM sheet id is set.")
    if not str(range_name or "").strip():
        range_name = sheet_range()
    secret = _verify_scope(token, http)
    response = http(
        {
            "method": "GET",
            "url": _values_url(sheet_id, range_name),
            "headers": _api_headers(secret),
        }
    )
    return rows_from_values(response)


def people_for_preview(plan: dict, customers: list[dict]) -> list[dict]:
    """People the dry-run table shows, with blank fields filled in memory only."""
    by = {}
    for row in customers or []:
        if not isinstance(row, dict):
            continue
        key = _key(row.get("name"))
        if key and key not in by:
            by[key] = {
                "name": row.get("name") or "",
                "phone": str(row.get("phone") or ""),
                "email": str(row.get("email") or ""),
                "address": str(row.get("address") or ""),
            }
    shown: list[dict] = []
    seen: set[str] = set()
    for item in plan.get("adds") or []:
        shown.append(
            {
                "name": item.get("name") or "",
                "phone": item.get("phone") or "",
                "email": item.get("email") or "",
                "address": item.get("address") or "",
            }
        )
        seen.add(_key(item.get("name")))
    pending: dict[str, dict] = {}
    for item in plan.get("customer_fills") or []:
        key = _key(item.get("name"))
        base = pending.get(key) or by.get(key)
        if base is None:
            continue
        base = dict(base)
        field = str(item.get("field") or "")
        if field in FILL_FIELDS and not str(base.get(field) or "").strip():
            base[field] = str(item.get("value") or "")
        pending[key] = base
    for key, row in pending.items():
        if key not in seen:
            shown.append(row)
    return shown


def sheet_fills_for_preview(plan: dict) -> list[dict]:
    """Sheet blanks Confirm will fill. Phone and email stay tappable in the table."""
    rows: dict[str, dict] = {}
    order: list[str] = []
    for item in (plan or {}).get("sheet_fills") or []:
        key = _key(item.get("name"))
        if not key:
            continue
        if key not in rows:
            rows[key] = {
                "name": _exact_name(item.get("name")),
                "phone": "",
                "email": "",
                "address": "",
            }
            order.append(key)
        field = str(item.get("field") or "")
        if field in FILL_FIELDS:
            rows[key][field] = str(item.get("value") or "")
    return [rows[key] for key in order]


def _col_letter(index: int) -> str:
    n = index + 1
    letters = ""
    while n:
        n, rem = divmod(n - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


class GoogleSheet:
    """Sheets API client. Callers pass a fixture id in tests. No browser."""

    def __init__(self, token: str, *, sheet_id: str, http: Callable, range_name: str = ""):
        if not str(sheet_id or "").strip():
            raise CrmSyncError("No CRM sheet id is set.")
        self.http = http
        self.token = _verify_scope(token, http)
        self.sheet_id = sheet_id
        self.range_name = str(range_name or "").strip() or sheet_range()

    def _request(self, method: str, url: str, body: Optional[dict] = None) -> dict:
        response = self.http(
            {
                "method": method,
                "url": url,
                "headers": _api_headers(self.token),
                "body": body,
            }
        )
        return response if isinstance(response, dict) else {}

    def backup(self, rows: list[dict]) -> str:
        """Duplicate the whole tab before any edit. ``rows`` is the dry-run source."""
        del rows
        title = "crm-backup-" + datetime.now().strftime("%Y%m%d-%H%M%S")
        tab = self.range_name.split("!", 1)[0].strip().strip("'")
        meta = self._request(
            "GET",
            "https://sheets.googleapis.com/v4/spreadsheets/"
            f"{self.sheet_id}?fields=sheets.properties",
        )
        source_id = None
        for sheet in meta.get("sheets") or []:
            props = (sheet or {}).get("properties") or {}
            if str(props.get("title") or "") == tab:
                source_id = props.get("sheetId")
                break
        if source_id is None:
            raise CrmSyncError("Could not find the sheet tab to back up.")
        self._request(
            "POST",
            f"https://sheets.googleapis.com/v4/spreadsheets/{self.sheet_id}:batchUpdate",
            {
                "requests": [
                    {
                        "duplicateSheet": {
                            "sourceSheetId": source_id,
                            "insertSheetIndex": 1,
                            "newSheetName": title,
                        }
                    }
                ]
            },
        )
        return title

    def fill(self, fills: list[dict]) -> None:
        """Write sheet cells that are still blank. A filled cell is left as it is."""
        payload = self._request("GET", _values_url(self.sheet_id, self.range_name))
        values = list(payload.get("values") or [])
        if not values:
            raise CrmSyncError("Sheet has no header, so blanks were not filled.")
        header = [str(cell or "").strip().casefold() for cell in values[0]]
        alias = _HEADER_ALIAS
        columns: dict[str, list[int]] = {}
        for index, label in enumerate(header):
            field = alias.get(label)
            if field:
                columns.setdefault(field, []).append(index)
        if "name" not in columns:
            raise CrmSyncError("Sheet has no name column, so blanks were not filled.")
        tab = self.range_name.split("!", 1)[0].strip().strip("'") or DEFAULT_TAB
        data = []
        for item in fills or []:
            field = str(item.get("field") or "")
            if field not in FILL_FIELDS or field not in columns:
                continue
            target = _key(item.get("name"))
            spots = columns[field]
            name_at = columns["name"][0]
            for row_number, raw in enumerate(values[1:], start=2):
                name = raw[name_at] if name_at < len(raw) else ""
                if _key(name) != target:
                    continue
                filled = ""
                for col in spots:
                    text = raw[col] if col < len(raw) else ""
                    if str(text or "").strip():
                        filled = str(text).strip()
                        break
                if filled:
                    break
                cell = f"'{tab}'!{_col_letter(spots[0])}{row_number}"
                data.append({"range": cell, "values": [[str(item.get("value") or "")]]})
                break
        if not data:
            return
        self._request(
            "POST",
            f"https://sheets.googleapis.com/v4/spreadsheets/{self.sheet_id}/values:batchUpdate",
            {"valueInputOption": "RAW", "data": data},
        )


def api_http(request: dict) -> dict:
    """HTTP for the Sheets API. Tests pass their own callable and never call this."""
    import json
    import urllib.request

    body = request.get("body")
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        request["url"],
        data=data,
        method=request.get("method") or "GET",
    )
    for key, value in (request.get("headers") or {}).items():
        req.add_header(key, value)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=30) as resp:
        parsed = json.loads(resp.read().decode("utf-8") or "{}")
    return parsed if isinstance(parsed, dict) else {}


def rows_from_values(payload: dict) -> list[dict]:
    """First row is the header. Later rows are records. Empty cells stay blank."""
    values = list((payload or {}).get("values") or [])
    if not values:
        return []
    header = [str(cell or "").strip().casefold() for cell in values[0]]
    alias = _HEADER_ALIAS
    out = []
    for raw in values[1:]:
        row = {
            "name": "",
            "phone": "",
            "email": "",
            "address": "",
            "last_contact": "",
            "list": "",
            "notes": "",
            "status": "",
            "source": "",
            "partner_mailing_list": "",
        }
        columns: dict[str, str] = {}
        for index, cell in enumerate(raw):
            if index >= len(header):
                continue
            label = header[index]
            text = str(cell or "").strip()
            if label:
                columns[label] = text
            field = alias.get(label)
            if not field:
                continue
            if field in _CONTACT_FIELDS:
                if text and not str(row.get(field) or "").strip():
                    row[field] = text
            else:
                row[field] = text
        row["_columns"] = columns
        if row["name"]:
            out.append(row)
    return out
