"""Website leads dropped in the books folder. Nothing is fetched and nothing is sent.

n8n on the shop computer writes one JSON file per lead into the inbox.
This module reads those files. It does not connect to Cloudflare, it does
not open a public page, and it does not email anyone.
"""

from __future__ import annotations

import json
import os
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

import customer_store
import job_books
import saved_estimates
from json_file import replace_json

INBOX_NAME = "lead-inbox"
LEDGER_NAME = "website-leads.json"
WINDOW = timedelta(hours=24)
_LEAD_KEYS = (
    "lead_id",
    "name",
    "phone",
    "email",
    "address",
    "message",
    "source",
    "page",
    "gclid",
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "submitted_at",
)
_LIMITS = {
    "lead_id": 120,
    "name": 120,
    "phone": 80,
    "email": 120,
    "address": 200,
    "message": 4000,
    "source": 80,
    "page": 300,
    "gclid": 300,
    "utm_source": 200,
    "utm_medium": 200,
    "utm_campaign": 200,
    "utm_term": 200,
    "utm_content": 200,
    "submitted_at": 40,
}


class LeadIntakeError(ValueError):
    """A lead file or the books folder could not be used. Nothing was sent."""


def inbox_dir(root: Path) -> Path:
    return Path(root) / "_SYSTEM" / INBOX_NAME


def ledger_path(root: Path) -> Path:
    return Path(root) / "_SYSTEM" / LEDGER_NAME


def _root(root: Optional[Path]) -> Path:
    if root is None:
        base = job_books.books_root(require=False)
    else:
        base = Path(root)
    if base is None or not Path(base).is_dir():
        raise LeadIntakeError("Books folder is not set, so website leads were not imported.")
    return Path(base)


def _parse_time(value: object) -> Optional[datetime]:
    text = str(value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is not None:
        moment = moment.astimezone().replace(tzinfo=None)
    return moment.replace(microsecond=0)


def _within(left: datetime, right: datetime) -> bool:
    return abs(left - right) <= WINDOW


def _clean_lead(raw: object, *, now: datetime) -> dict:
    if not isinstance(raw, dict):
        raise LeadIntakeError("Each file must be one JSON object.")
    lead_id = " ".join(str(raw.get("lead_id") or "").split())
    name = " ".join(str(raw.get("name") or "").split())
    if not lead_id:
        raise LeadIntakeError("lead_id is required.")
    if "/" in lead_id or "\\" in lead_id or lead_id in {".", ".."}:
        raise LeadIntakeError("lead_id cannot be a path.")
    if not name:
        raise LeadIntakeError("name is required.")
    out = {"lead_id": lead_id, "name": name}
    for key in _LEAD_KEYS:
        if key in {"lead_id", "name"}:
            continue
        text = " ".join(str(raw.get(key) or "").split())
        if key == "message":
            text = str(raw.get(key) or "").strip()
        limit = _LIMITS[key]
        if len(text) > limit:
            raise LeadIntakeError(f"{key} is too long.")
        out[key] = text
    if len(lead_id) > _LIMITS["lead_id"] or len(name) > _LIMITS["name"]:
        raise LeadIntakeError("lead_id or name is too long.")
    submitted = _parse_time(out["submitted_at"])
    if out["submitted_at"] and submitted is None:
        raise LeadIntakeError("submitted_at must be an ISO time, or blank.")
    if submitted is None:
        submitted = now.replace(microsecond=0)
        out["submitted_at"] = submitted.isoformat(timespec="seconds")
    else:
        out["submitted_at"] = submitted.isoformat(timespec="seconds")
    return out


def _v2_on() -> bool:
    """TRT_LEADS_V2. Off leaves this module on the inbox rules above."""
    import env_switch

    return env_switch.on("TRT_LEADS_V2")


def _load(root: Path) -> dict:
    path = ledger_path(root)
    if not path.is_file():
        return {"ids": {}, "leads": []}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise LeadIntakeError("The website lead list could not be read. Nothing was written.") from exc
    if not isinstance(raw, dict):
        raise LeadIntakeError("The website lead list could not be read. Nothing was written.")
    ids = raw.get("ids") if isinstance(raw.get("ids"), dict) else {}
    leads = raw.get("leads") if isinstance(raw.get("leads"), list) else []
    payload = {"ids": ids, "leads": [row for row in leads if isinstance(row, dict)]}
    cursor = raw.get("cursor")
    if isinstance(cursor, str) and cursor.strip():
        payload["cursor"] = cursor.strip()
    return payload


def _save(root: Path, payload: dict) -> None:
    replace_json(ledger_path(root), payload)


_LEDGER_LOCK_TIMEOUT_SEC = 15.0


@contextmanager
def _ledger_lock(root: Path):
    """One writer at a time on website-leads.json and the inbox.

 The app and the inbox watcher can import at the same moment. Without
 this, one save could drop the other's ids. Do not nest it.
 """
    import fcntl

    path = ledger_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(path.name + ".lock")
    deadline = time.monotonic() + _LEDGER_LOCK_TIMEOUT_SEC
    with open(lock_path, "a+", encoding="utf-8") as lock_f:
        while True:
            try:
                fcntl.flock(lock_f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise LeadIntakeError("The website lead list is busy. Try again in a moment.")
                time.sleep(0.05)
        try:
            yield
        finally:
            fcntl.flock(lock_f.fileno(), fcntl.LOCK_UN)


def _blank(row: dict, key: str) -> bool:
    return not str(row.get(key) or "").strip()


def _fill_lead(kept: dict, incoming: dict) -> None:
    for key in _LEAD_KEYS:
        if key == "lead_id":
            continue
        if _blank(kept, key) and not _blank(incoming, key):
            kept[key] = incoming[key]


def _fill_customer(name: str, incoming: dict) -> str:
    """Fill empty contact fields. A value already stored stays. Returns the saved name."""
    existing = customer_store.lookup(name)
    phone = incoming.get("phone") or ""
    email = incoming.get("email") or ""
    address = incoming.get("address") or ""
    source = saved_estimates.normalize_lead_source(incoming.get("source") or "")
    message = str(incoming.get("message") or "").strip()
    if existing is None:
        saved = customer_store.upsert_customer(name=name, phone=phone, email=email, address=address)
        if not saved:
            return ""
        fields = {"status": "Lead"}
        if source:
            fields["lead_source"] = source
        if message:
            fields["notes"] = message
        customer_store.update_fields(saved["name"], **fields)
        return saved["name"]
    customer_store.upsert_customer(
        name=existing["name"],
        phone=existing.get("phone") or phone,
        email=existing.get("email") or email,
        address=existing.get("address") or address,
    )
    fields = {}
    if _blank(existing, "lead_source") and source:
        fields["lead_source"] = source
    if _blank(existing, "status"):
        fields["status"] = "Lead"
    if _blank(existing, "notes") and message:
        fields["notes"] = message
    if fields:
        customer_store.update_fields(existing["name"], **fields)
    return existing["name"]


def _phone_hit(row: dict, phone_keys: set[str]) -> bool:
    if not phone_keys:
        return False
    return bool(phone_keys & customer_store._phone_keys(row.get("phone")))


def _email_hit(row: dict, email_keys: set[str]) -> bool:
    if not email_keys:
        return False
    return bool(email_keys & customer_store._email_keys(row.get("email")))


def _recent_lead(leads: list[dict], incoming: dict, submitted: datetime) -> Optional[dict]:
    phone_keys = customer_store._phone_keys(incoming.get("phone"))
    email_keys = customer_store._email_keys(incoming.get("email"))
    if not phone_keys and not email_keys:
        return None
    for row in leads:
        other = _parse_time(row.get("submitted_at"))
        if other is None or not _within(submitted, other):
            continue
        if _phone_hit(row, phone_keys) or _email_hit(row, email_keys):
            return row
    return None


def _recent_customer(incoming: dict, submitted: datetime) -> Optional[dict]:
    phone_keys = customer_store._phone_keys(incoming.get("phone"))
    email_keys = customer_store._email_keys(incoming.get("email"))
    if not phone_keys and not email_keys:
        return None
    for row in customer_store.load_customers():
        created = _parse_time(row.get("created_at"))
        if created is None or not _within(submitted, created):
            continue
        if _phone_hit(row, phone_keys) or _email_hit(row, email_keys):
            return row
    return None


def _remember(payload: dict, lead_id: str, kept_id: str, now: datetime) -> None:
    payload["ids"][lead_id] = {
        "imported_at": now.isoformat(timespec="seconds"),
        "kept_id": kept_id,
    }


def _move(path: Path, root: Path, lead_id: str) -> None:
    folder = inbox_dir(root) / "imported"
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / f"{lead_id}.json"
    if dest.exists():
        dest = folder / f"{lead_id}-{path.stem}.json"
    os.replace(path, dest)


def import_inbox(root: Optional[Path] = None, *, now: Optional[datetime] = None) -> dict:
    """Read new inbox files into the lead list and the customer list.

 The same lead id is skipped. The same phone or email inside 24 hours
 fills blanks on the row already there. Everyone else gets their own row.
 A customer name that is already saved, and is not that 24-hour match,
 is left unchanged.
 """
    folder = _root(root)
    clock = now or datetime.now()
    if isinstance(clock, datetime) and clock.tzinfo is not None:
        clock = clock.astimezone().replace(tzinfo=None)
    inbox = inbox_dir(folder)
    report = {"imported": 0, "skipped": 0, "duplicates": 0, "errors": []}
    if not inbox.is_dir():
        return report
    with _ledger_lock(folder):
        return _import_locked(folder, inbox, report, clock)


def _import_locked(folder: Path, inbox: Path, report: dict, clock: datetime) -> dict:
    payload = _load(folder)
    v2 = _v2_on()
    if v2:
        customer_store.arm_import_backup()
    changed = False
    try:
        changed = _import_files(folder, payload, inbox, report, clock, v2)
    finally:
        if v2:
            customer_store.disarm_import_backup()
    if changed:
        _save(folder, payload)
    return report


def _import_files(folder: Path, payload: dict, inbox: Path, report: dict, clock: datetime, v2: bool) -> bool:
    changed = False
    for path in sorted(inbox.iterdir()):
        if not path.is_file() or path.suffix.casefold() != ".json" or path.name.startswith("."):
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            incoming = _clean_lead(raw, now=clock)
        except (OSError, UnicodeError, json.JSONDecodeError, LeadIntakeError) as exc:
            report["errors"].append({"file": path.name, "error": str(exc)})
            continue
        lead_id = incoming["lead_id"]
        if lead_id in payload["ids"]:
            report["skipped"] += 1
            _move(path, folder, lead_id)
            continue
        if v2:
            from leads_v2 import accept_lead

            accept_lead(payload, incoming, clock, report)
            changed = True
            _save(folder, payload)
            _move(path, folder, lead_id)
            continue
        submitted = _parse_time(incoming["submitted_at"]) or clock
        kept = _recent_lead(payload["leads"], incoming, submitted)
        if kept is not None:
            _fill_lead(kept, incoming)
            if kept.get("customer_name"):
                _fill_customer(str(kept["customer_name"]), kept)
            _remember(payload, lead_id, str(kept.get("lead_id") or lead_id), clock)
            report["duplicates"] += 1
            changed = True
            _save(folder, payload)
            _move(path, folder, lead_id)
            continue
        recent = _recent_customer(incoming, submitted)
        row = dict(incoming)
        row["seen"] = False
        row["imported_at"] = clock.isoformat(timespec="seconds")
        if recent is not None:
            row["customer_name"] = _fill_customer(recent["name"], incoming)
            row["name_taken"] = False
        elif customer_store.lookup(incoming["name"]):
            row["customer_name"] = ""
            row["name_taken"] = True
        else:
            row["customer_name"] = _fill_customer(incoming["name"], incoming)
            row["name_taken"] = False
        payload["leads"].append(row)
        _remember(payload, lead_id, lead_id, clock)
        report["imported"] += 1
        changed = True
        _save(folder, payload)
        _move(path, folder, lead_id)
    return changed


def new_leads(root: Optional[Path] = None) -> list[dict]:
    """Leads not marked seen. Newest submitted time first."""
    try:
        folder = _root(root)
    except LeadIntakeError:
        return []
    rows = [row for row in _load(folder)["leads"] if not row.get("seen")]
    rows.sort(key=lambda row: str(row.get("submitted_at") or ""), reverse=True)
    return rows


DESK_IMPORTED_KIND = "Imported website lead"
_DESK_FILE_LIMIT = 100_000


def _desk_clip(value: object, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def _desk_card(raw: object) -> Optional[dict]:
    """One read-only card. A bad row is skipped. Nothing is written."""
    if not isinstance(raw, dict):
        return None
    lead_id = _desk_clip(raw.get("lead_id"), _LIMITS["lead_id"])
    name = _desk_clip(raw.get("name"), _LIMITS["name"])
    if not lead_id or not name:
        return None
    if "/" in lead_id or "\\" in lead_id or lead_id in {".", ".."}:
        return None
    submitted = _desk_clip(raw.get("submitted_at") or raw.get("imported_at"), _LIMITS["submitted_at"])
    return {
        "lead_id": lead_id,
        "name": name,
        "phone": _desk_clip(raw.get("phone"), _LIMITS["phone"]),
        "source": _desk_clip(raw.get("source"), _LIMITS["source"]),
        "submitted_at": submitted,
        "kind": DESK_IMPORTED_KIND,
    }


def _imported_file_cards(folder: Path, recorded: set[str]) -> list[dict]:
    """JSON already moved into lead-inbox/imported. The inbox itself is left alone."""
    directory = inbox_dir(folder) / "imported"
    if not directory.is_dir():
        return []
    found: list[dict] = []
    for path in sorted(directory.iterdir()):
        if not path.is_file() or path.suffix.casefold() != ".json" or path.name.startswith("."):
            continue
        try:
            if path.stat().st_size > _DESK_FILE_LIMIT:
                continue
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            continue
        card = _desk_card(raw)
        if card is None or card["lead_id"] in recorded:
            continue
        recorded.add(card["lead_id"])
        found.append(card)
    return found


def desk_imported_leads(root: Optional[Path] = None) -> list[dict]:
    """Imported website leads for desk Today. Read only.

 Unseen rows in website-leads.json, plus a file that sits in
 lead-inbox/imported and was never recorded. A seen lead stays off
 the list. This does not import, mark seen, or open a lead.
 """
    try:
        folder = _root(root)
    except LeadIntakeError:
        return []
    try:
        payload = _load(folder)
    except LeadIntakeError:
        payload = {"ids": {}, "leads": []}
    recorded = {str(key) for key in (payload.get("ids") or {})}
    rows: list[dict] = []
    shown: set[str] = set()
    for raw in payload.get("leads") or []:
        if not isinstance(raw, dict):
            continue
        if raw.get("seen"):
            lead_id = _desk_clip(raw.get("lead_id"), _LIMITS["lead_id"])
            if lead_id:
                recorded.add(lead_id)
            continue
        card = _desk_card(raw)
        if card is None or card["lead_id"] in shown:
            continue
        shown.add(card["lead_id"])
        rows.append(card)
    for card in _imported_file_cards(folder, recorded):
        if card["lead_id"] in shown:
            continue
        shown.add(card["lead_id"])
        rows.append(card)
    rows.sort(
        key=lambda row: (str(row.get("submitted_at") or ""), str(row.get("lead_id") or "")),
        reverse=True,
    )
    return rows


def mark_seen(root: Optional[Path], lead_id: str) -> None:
    folder = _root(root)
    with _ledger_lock(folder):
        _mark_seen_locked(folder, lead_id)


def _mark_seen_locked(folder: Path, lead_id: str) -> None:
    payload = _load(folder)
    wanted = str(lead_id or "").strip()
    found = False
    for row in payload["leads"]:
        if str(row.get("lead_id") or "") == wanted:
            row["seen"] = True
            found = True
    if not found:
        raise LeadIntakeError("That lead is not on the list.")
    _save(folder, payload)


def render_new_leads() -> None:
    """The Follow-ups list. Marking seen does not send anything."""
    import streamlit as st

    import ui_style

    ui_style.section_label("New website leads")
    try:
        root = job_books.books_root(require=False)
    except job_books.JobBooksError:
        root = None
    if root is None:
        st.caption("Books folder is not set, so website leads were not imported.")
        return
    try:
        report = import_inbox(root)
        rows = new_leads(root)
    except (LeadIntakeError, customer_store.CustomerStoreError, job_books.JobBooksError) as exc:
        st.caption(str(exc))
        return
    import lab_training

    training = lab_training.training_board_on()
    rows = lab_training.visible_people(rows)
    if training:
        if report.get("errors"):
            st.caption("Some website lead files could not be read.")
    else:
        for item in report["errors"][:5]:
            st.caption(f"{item['file']}: {item['error']}")
    if not rows:
        st.caption("No new website leads.")
        return
    for row in rows[:20]:
        who = row.get("name") or "Lead"
        #no contact detail in clear on this list. The email shows as [address], the phone as its last
        # four digits; the full details are on the customer record.
        import pii_mask

        phone = pii_mask.mask_phone(row.get("phone")) or "no phone"
        email = pii_mask.mask_addresses(row.get("email")) if row.get("email") else "no email"
        st.markdown(f"**{who}** · {phone} · {email}")
        source = row.get("source") or "blank"
        page = row.get("page") or "blank"
        gclid = row.get("gclid") or "blank"
        st.caption(f"{source} · {page} · gclid {gclid}")
        utm = " · ".join(
            f"{key} {row.get(key)}"
            for key in ("utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content")
            if row.get(key)
        )
        if utm:
            st.caption(utm)
        if row.get("name_taken"):
            st.caption("That name is already on the customer list, so this lead was not written over it.")
        if row.get("ambiguous_match"):
            st.caption("That phone and email match two customers, so no row was changed.")
        lead_id = str(row.get("lead_id") or "")
        if st.button("Mark seen", key=f"web_lead_seen_{lead_id}"):
            try:
                mark_seen(root, lead_id)
            except LeadIntakeError as exc:
                st.caption(str(exc))
            else:
                st.rerun()
    if len(rows) > 20:
        st.caption(f"Showing 20 of {len(rows)}.")
