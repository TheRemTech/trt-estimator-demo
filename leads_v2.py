"""Website leads, second cut. Off unless TRT_LEADS_V2 is on.

The inbox folder still works. This module adds the Cloudflare pull, the
phone or email match, the lead screen, the morning count, and the ad
spend export. It does not email anyone and it does not write the
GnuCash book.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from datetime import date, datetime
from zoneinfo import ZoneInfo
from decimal import Decimal
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import quote

import customer_store
import env_switch
import lead_intake
import saved_estimates
from json_file import replace_json
from money import money

FLAG = "TRT_LEADS_V2"
FIRST_YEAR = 2026
_RETURNING = "returning customer"
_ATTR = ("gclid", "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content")
_RUNTIME_KEYS = (
    "TRT_LEADS_V2",
    "TRT_BOOKS_ROOT",
    "TRT_BOOKS_CONFIG",
    "TRT_LEADS_GO_LIVE",
    "TRT_LEADS_APP_URL",
    "TRT_AD_ACCOUNT_MAP",
    "TRT_METABASE_DB",
)
_AD_PARENT = "overhead:advertising"
DEFAULT_AD_ACCOUNTS = {
    "overhead:advertising:google ads": "Google Ads",
    "overhead:advertising:local services": "Local Services",
    "overhead:advertising:local service ads": "Local Services",
    "overhead:advertising:lsa": "Local Services",
}
_TOPIC_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_LSA_RE = re.compile(r"\blsa\b", re.IGNORECASE)


class LeadV2Error(Exception):
    """A safe message. It does not include a token, a topic, or a customer."""


def enabled() -> bool:
    """True only when TRT_LEADS_V2 is yes, true, on, or 1."""
    return env_switch.on(FLAG)


def load_env_file(path: Path) -> dict[str, str]:
    """KEY=VALUE lines. Blank lines and # comments are skipped. Nothing is logged."""
    target = Path(path)
    try:
        text = target.read_text(encoding="utf-8")
    except OSError:
        return {}
    out: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        out[key] = value
    return out


def _file_path(env: dict, name: str, default: Path) -> Optional[Path]:
    """An explicit empty value skips the file. A missing key uses the default."""
    if name in env:
        raw = str(env.get(name) or "").strip()
        if not raw:
            return None
        return Path(raw).expanduser()
    return default


def config_from_env(env: Optional[dict] = None) -> dict[str, str]:
    """Merge the leads file, the D1 file, then the process env. Process wins.

 The token stays in this dict. Callers copy only the runtime keys into
 the process env.
 """
    values = os.environ if env is None else env
    merged: dict[str, str] = {}
    leads = _file_path(values, "TRT_LEADS_ENV", Path.home() / ".config" / "trt" / "leads.env")
    d1 = _file_path(values, "TRT_LEADS_D1_ENV", Path.home() / ".config" / "trt" / "d1.env")
    for path in (leads, d1):
        if path is not None:
            merged.update(load_env_file(path))
    for key, value in values.items():
        if str(value or "").strip() and (key.startswith("TRT_") or key in {"NTFY_TOPIC", "NTFY_SERVER"}):
            merged[key] = str(value).strip()
    return merged


def apply_runtime_env(cfg: dict) -> dict[str, Optional[str]]:
    """Put the non-secret runtime keys where the rest of the app reads them."""
    saved: dict[str, Optional[str]] = {}
    for key in _RUNTIME_KEYS:
        if key not in cfg or not str(cfg.get(key) or "").strip():
            continue
        if str(os.environ.get(key) or "").strip():
            continue
        saved[key] = os.environ.get(key)
        os.environ[key] = str(cfg[key])
    return saved


def restore_runtime_env(saved: dict[str, Optional[str]]) -> None:
    for key, previous in saved.items():
        if previous is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = previous


class _Flag:
    """Put the flag in the process env for one script run, then put the old value back."""

    def __init__(self, flag: str) -> None:
        self.flag = flag
        self.previous: Optional[str] = None

    def __enter__(self) -> str:
        self.previous = os.environ.get(FLAG)
        os.environ[FLAG] = self.flag
        return self.flag

    def __exit__(self, exc_type, exc, tb) -> None:
        if self.previous is None:
            os.environ.pop(FLAG, None)
        else:
            os.environ[FLAG] = self.previous


def d1_settings(cfg: dict) -> tuple[str, str]:
    """Base URL and token. The token name defaults to TRT_LEADS_D1_TOKEN."""
    url = str(cfg.get("TRT_LEADS_D1_URL") or "").strip()
    token_name = str(cfg.get("TRT_LEADS_D1_TOKEN_NAME") or "TRT_LEADS_D1_TOKEN").strip()
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", token_name):
        token_name = "TRT_LEADS_D1_TOKEN"
    token = str(cfg.get(token_name) or "").strip()
    return url, token


def map_lead_source(lead: dict) -> str:
    """UTM, gclid, and the form source, onto the existing lead-source list.

 An explicit source of Google LSA stays Google LSA. Otherwise Local
 Services wins when those words are present, including the phrase
 Google Ads Local Services. A gclid with no Local Services words is
 Google Ads.
 """
    source = " ".join(str(lead.get("source") or "").split())
    if saved_estimates.normalize_lead_source(source) == "Google LSA":
        return "Google LSA"
    utm_source = " ".join(str(lead.get("utm_source") or "").split())
    utm_medium = " ".join(str(lead.get("utm_medium") or "").split())
    utm_campaign = " ".join(str(lead.get("utm_campaign") or "").split())
    gclid = " ".join(str(lead.get("gclid") or "").split())
    blob = " ".join([source, utm_source, utm_medium, utm_campaign]).casefold()
    if "local service" in blob or _LSA_RE.search(blob):
        return "Local Services"
    if gclid or "google ads" in blob or (
        utm_source.casefold() == "google" and utm_medium.casefold() in {"cpc", "ppc", "paid"}
    ):
        return "Google Ads"
    return saved_estimates.normalize_lead_source(source or utm_source)


def ad_source_from_text(text: str) -> str:
    """Description keywords. Google Ads Local Services is Local Services."""
    low = " ".join(str(text or "").split()).casefold()
    if "google ads local services" in low or "local service" in low or _LSA_RE.search(low):
        return "Local Services"
    if "google ads" in low:
        return "Google Ads"
    return ""


def _blank(row: dict, key: str) -> bool:
    value = row.get(key)
    if isinstance(value, list):
        return len(value) == 0
    return not str(value or "").strip()


def _new_customer_id(used: set[str]) -> str:
    while True:
        cid = "c_" + uuid.uuid4().hex[:12]
        if cid not in used:
            return cid


def _match_rows(rows: list[dict], incoming: dict) -> tuple[Optional[dict], bool]:
    """One customer by phone or email. Two different people is ambiguous."""
    phone_keys = customer_store._phone_keys(incoming.get("phone"))
    email_keys = customer_store._email_keys(incoming.get("email"))
    if not phone_keys and not email_keys:
        return None, False
    phone_hits: list[dict] = []
    email_hits: list[dict] = []
    for row in rows:
        if phone_keys and phone_keys & customer_store._phone_keys(row.get("phone")):
            phone_hits.append(row)
        if email_keys and email_keys & customer_store._email_keys(row.get("email")):
            email_hits.append(row)

    def uniq(found: list[dict]) -> list[dict]:
        out: list[dict] = []
        seen: set[str] = set()
        for row in found:
            key = row["name"].casefold()
            if key in seen:
                continue
            seen.add(key)
            out.append(row)
        return out

    phone_hits = uniq(phone_hits)
    email_hits = uniq(email_hits)
    if len(phone_hits) > 1 or len(email_hits) > 1:
        return None, True
    if phone_hits and email_hits and phone_hits[0]["name"].casefold() != email_hits[0]["name"].casefold():
        return None, True
    if phone_hits:
        return phone_hits[0], False
    if email_hits:
        return email_hits[0], False
    return None, False


def _day_text(moment: datetime) -> str:
    if isinstance(moment, datetime):
        return moment.date().isoformat()
    return date.today().isoformat()


def _fill_contact(rec: dict, incoming: dict, source: str) -> None:
    if _blank(rec, "phone") and str(incoming.get("phone") or "").strip():
        rec["phone"] = str(incoming.get("phone") or "").strip()
    if _blank(rec, "email") and str(incoming.get("email") or "").strip():
        rec["email"] = str(incoming.get("email") or "").strip()
    if _blank(rec, "address") and str(incoming.get("address") or "").strip():
        rec["address"] = customer_store._clean_address(str(incoming.get("address") or ""))
    if _blank(rec, "lead_source") and source:
        rec["lead_source"] = source
    message = str(incoming.get("message") or "").strip()
    if _blank(rec, "notes") and message:
        rec["notes"] = message
        rec["note_log"] = [{"date": _day_text(datetime.now()), "text": message}]
    for key in _ATTR:
        if _blank(rec, key) and str(incoming.get(key) or "").strip():
            rec[key] = str(incoming.get(key) or "").strip()


def _remember_lead(rec: dict, incoming: dict, source: str, moment: datetime, *, returning: bool) -> None:
    lead_id = str(incoming.get("lead_id") or "").strip()
    ids = [str(item) for item in (rec.get("lead_ids") or []) if str(item).strip()]
    if lead_id and lead_id in ids:
        return
    _fill_contact(rec, incoming, source)
    if lead_id:
        ids.append(lead_id)
        rec["lead_ids"] = ids
        rec["lead_id"] = lead_id
    rec["status"] = "Lead"
    if returning:
        day = _day_text(moment)
        old = str(rec.get("notes") or "").strip()
        log = list(rec.get("note_log") or [])
        if not log and old:
            log = [{"date": customer_store._note_day(rec.get("updated_at")), "text": old}]
        log.append({"date": day, "text": _RETURNING})
        rec["note_log"] = log
        rec["notes"] = (old + "\n" + _RETURNING).strip() if old else _RETURNING
    rec["updated_at"] = datetime.now().isoformat(timespec="seconds")


def _new_row(incoming: dict, source: str, moment: datetime) -> dict:
    now = moment.replace(microsecond=0).isoformat(timespec="seconds") if isinstance(moment, datetime) else datetime.now().isoformat(timespec="seconds")
    rec = {
        "name": " ".join(str(incoming.get("name") or "").split()),
        "phone": str(incoming.get("phone") or "").strip(),
        "email": str(incoming.get("email") or "").strip(),
        "address": customer_store._clean_address(str(incoming.get("address") or "")),
        "created_at": now,
        "updated_at": now,
        "status": "Lead",
        "customer_id": _new_customer_id(set()),
        "lead_id": str(incoming.get("lead_id") or "").strip(),
        "lead_ids": [str(incoming.get("lead_id") or "").strip()] if str(incoming.get("lead_id") or "").strip() else [],
    }
    if source:
        rec["lead_source"] = source
    message = str(incoming.get("message") or "").strip()
    if message:
        rec["notes"] = message
        rec["note_log"] = [{"date": _day_text(moment), "text": message}]
    for key in _ATTR:
        text = str(incoming.get(key) or "").strip()
        if text:
            rec[key] = text
    return rec


def _apply_customer(incoming: dict, moment: datetime) -> dict:
    """One locked write. Match phone or email. Otherwise a new row, or a name flag."""
    source = map_lead_source(incoming)
    lead_id = str(incoming.get("lead_id") or "").strip()

    def mutate(rows):
        match, ambiguous = _match_rows(rows, incoming)
        if ambiguous:
            return rows, {"action": "ambiguous", "customer_name": "", "customer_id": ""}, False
        if match is not None:
            index = customer_store._find(rows, match["name"])
            rec = dict(rows[index])
            ids = [str(item) for item in (rec.get("lead_ids") or []) if str(item).strip()]
            if lead_id and lead_id in ids:
                return rows, {
                    "action": "matched",
                    "customer_name": rec["name"],
                    "customer_id": str(rec.get("customer_id") or ""),
                }, False
            used = {str(row.get("customer_id") or "") for row in rows if str(row.get("customer_id") or "").strip()}
            _remember_lead(rec, incoming, source, moment, returning=True)
            if not str(rec.get("customer_id") or "").strip() or str(rec.get("customer_id") or "") in used and str(rows[index].get("customer_id") or "") != str(rec.get("customer_id") or ""):
                rec["customer_id"] = _new_customer_id(used)
            rows[index] = rec
            return rows, {
                "action": "matched",
                "customer_name": rec["name"],
                "customer_id": str(rec.get("customer_id") or ""),
            }, True
        name = " ".join(str(incoming.get("name") or "").split())
        if customer_store._find(rows, name) >= 0:
            return rows, {"action": "name_taken", "customer_name": "", "customer_id": ""}, False
        rec = _new_row(incoming, source, moment)
        used = {str(row.get("customer_id") or "") for row in rows}
        if rec["customer_id"] in used:
            rec["customer_id"] = _new_customer_id(used)
        rows.append(rec)
        return rows, {
            "action": "created",
            "customer_name": rec["name"],
            "customer_id": rec["customer_id"],
        }, True

    return customer_store._with_customer_lock(mutate)


def accept_lead(payload: dict, incoming: dict, now: datetime, report: dict) -> None:
    """Store one cleaned lead. The same lead id is not stored twice."""
    lead_id = str(incoming.get("lead_id") or "")
    if lead_id in payload.get("ids", {}):
        report["skipped"] = int(report.get("skipped") or 0) + 1
        return
    moment = lead_intake._parse_time(incoming.get("submitted_at")) or now
    outcome = _apply_customer(incoming, moment)
    row = dict(incoming)
    row["seen"] = False
    row["imported_at"] = now.replace(microsecond=0).isoformat(timespec="seconds")
    row["lead_source"] = map_lead_source(incoming)
    row["customer_name"] = outcome.get("customer_name") or ""
    row["name_taken"] = outcome.get("action") == "name_taken"
    if outcome.get("action") == "ambiguous":
        row["ambiguous_match"] = True
    if outcome.get("customer_id"):
        row["customer_id"] = outcome["customer_id"]
    payload["leads"].append(row)
    payload["ids"][lead_id] = {
        "imported_at": row["imported_at"],
        "kept_id": lead_id,
    }
    report["imported"] = int(report.get("imported") or 0) + 1


def prepare_remote_row(raw: dict) -> dict:
    """D1 may call the id `id` and the time `created_at`. The inbox keys win."""
    row = dict(raw or {})
    if not str(row.get("lead_id") or "").strip() and str(row.get("id") or "").strip():
        row["lead_id"] = row.get("id")
    if not str(row.get("submitted_at") or "").strip() and str(row.get("created_at") or "").strip():
        row["submitted_at"] = row.get("created_at")
    return row


def parse_remote_body(body: str) -> list[dict]:
    """A list, `{leads: [...]}`, or a Cloudflare D1 query result."""
    try:
        raw = json.loads(body or "")
    except json.JSONDecodeError as exc:
        raise LeadV2Error("Website leads could not be read.") from exc
    if isinstance(raw, list):
        return [row for row in raw if isinstance(row, dict)]
    if not isinstance(raw, dict):
        raise LeadV2Error("Website leads could not be read.")
    if isinstance(raw.get("leads"), list):
        return [row for row in raw["leads"] if isinstance(row, dict)]
    result = raw.get("result")
    if isinstance(result, list):
        rows: list[dict] = []
        for item in result:
            if isinstance(item, dict) and isinstance(item.get("results"), list):
                rows.extend(row for row in item["results"] if isinstance(row, dict))
            elif isinstance(item, dict):
                rows.append(item)
        return rows
    if raw.get("success") is False:
        raise LeadV2Error("Website leads could not be read.")
    return []


def _with_after(url: str, after: str) -> str:
    if not after:
        return url
    join = "&" if "?" in url else "?"
    return url + join + "after=" + quote(after, safe="")


def _write_inbox_file(root: Path, incoming: dict) -> bool:
    folder = lead_intake.inbox_dir(root)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{incoming['lead_id']}.json"
    if path.exists():
        return False
    replace_json(path, incoming)
    return True


def advance_cursor(payload: dict, batch: list[dict]) -> None:
    """Move the high-water mark through imported ids. Stop before a hole.

 A lead that did not import is requested again. A later lead that did
 import is skipped by its id, so it is not stored twice.
 """
    ids = payload.get("ids") or {}
    ordered = sorted(
        batch,
        key=lambda row: (str(row.get("submitted_at") or ""), str(row.get("lead_id") or "")),
    )
    cursor = str(payload.get("cursor") or "")
    hole = None
    for row in ordered:
        lead_id = str(row.get("lead_id") or "").strip()
        if lead_id and lead_id in ids:
            continue
        hole = row
        break
    if hole is not None:
        pending = str(hole.get("submitted_at") or "")
        if not pending:
            return
        candidate = cursor if cursor < pending else ""
        for row in ordered:
            submitted = str(row.get("submitted_at") or "")
            lead_id = str(row.get("lead_id") or "").strip()
            if (
                lead_id in ids
                and submitted
                and submitted < pending
                and submitted > candidate
            ):
                candidate = submitted
        if candidate and candidate < pending:
            payload["cursor"] = candidate
        return
    for row in ordered:
        submitted = str(row.get("submitted_at") or "")
        lead_id = str(row.get("lead_id") or "").strip()
        if lead_id in ids and submitted > cursor:
            cursor = submitted
    if cursor:
        payload["cursor"] = cursor


def pull_remote(
    root: Path,
    *,
    fetch: Callable[[str, dict], tuple[int, str]],
    url: str,
    token: str,
    now: Optional[datetime] = None,
) -> dict:
    """Fetch D1, drop new rows in the inbox, then run the inbox import.

 `fetch(url, headers)` returns `(status, body)`. The token is a header,
 not part of the URL. A down computer leaves the rows in D1: the cursor
 does not jump past a lead that was not stored.
 """
    if not str(url or "").strip():
        raise LeadV2Error("The D1 URL is not set. Nothing was pulled.")
    if not str(url).lower().startswith("https://"):
        raise LeadV2Error("Website leads could not be read.")
    if not str(token or "").strip():
        raise LeadV2Error("The D1 token is not set. Nothing was pulled.")
    clock = now or datetime.now()
    payload = lead_intake._load(root)
    after = str(payload.get("cursor") or "")
    target = _with_after(url.strip(), after)
    try:
        status, body = fetch(
            target,
            {"Authorization": "Bearer " + token.strip(), "Accept": "application/json"},
        )
    except LeadV2Error:
        raise
    except Exception as exc:
        raise LeadV2Error("Website leads could not be read.") from exc
    if int(status) != 200:
        raise LeadV2Error("Website leads could not be read.")
    remote_rows = parse_remote_body(body)
    batch: list[dict] = []
    errors: list[dict] = []
    for raw in remote_rows:
        prepared = prepare_remote_row(raw)
        try:
            incoming = lead_intake._clean_lead(prepared, now=clock)
        except lead_intake.LeadIntakeError as exc:
            lead_id = " ".join(str(prepared.get("lead_id") or "").split())[:120]
            errors.append({"lead_id": lead_id or "blank", "error": str(exc)})
            batch.append({
                "lead_id": lead_id,
                "submitted_at": str(prepared.get("submitted_at") or ""),
            })
            continue
        batch.append(incoming)
        if incoming["lead_id"] not in payload.get("ids", {}):
            _write_inbox_file(root, incoming)
    report = lead_intake.import_inbox(root, now=clock)
    with lead_intake._ledger_lock(root):
        fresh = lead_intake._load(root)
        advance_cursor(fresh, batch)
        lead_intake._save(root, fresh)
    report["errors"] = list(report.get("errors") or []) + errors
    return report


def _default_fetch(url: str, headers: dict) -> tuple[int, str]:
    import urllib.error
    import urllib.request

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    opener = urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with opener.open(req, timeout=30) as resp:
            return int(resp.status), resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return int(exc.code), ""
    except Exception as exc:
        raise LeadV2Error("Website leads could not be read.") from exc


def customer_for_lead(lead: dict, customers: list[dict]) -> Optional[dict]:
    """The customer row for one stored lead. Phone and email are not guessed."""
    cid = str(lead.get("customer_id") or "").strip()
    lid = str(lead.get("lead_id") or "").strip()
    name = " ".join(str(lead.get("customer_name") or "").split())
    if cid:
        for row in customers:
            if str(row.get("customer_id") or "") == cid:
                return row
    if lid:
        for row in customers:
            ids = [str(item) for item in (row.get("lead_ids") or [])]
            if str(row.get("lead_id") or "") == lid or lid in ids:
                return row
    if name:
        for row in customers:
            if row["name"] == name:
                return row
        folded = name.casefold()
        hits = [row for row in customers if row["name"].casefold() == folded]
        if len(hits) == 1:
            return hits[0]
    return None


def _lead_id_ok(lead_id: str) -> bool:
    """A D1 id or inbox id. A path is not an id."""
    text = str(lead_id or "").strip()
    if not text or len(text) > 80:
        return False
    return not any(ch in text for ch in "/\\\n\r\t ")


def import_for_open(root: Path, *, fetch: Optional[Callable[[str, dict], tuple[int, str]]] = None) -> dict:
    """Import the inbox, and D1 when a token is set. Nothing is printed.

 Used when someone opens ?lead= before the timer has stored that id.
 The token stays in memory. It is not written to the process env.
 """
    clock = datetime.now()
    cfg = config_from_env()
    url, token = d1_settings(cfg)
    if url and token:
        try:
            return pull_remote(
                root,
                fetch=fetch or _default_fetch,
                url=url,
                token=token,
                now=clock,
            )
        except LeadV2Error:
            pass
    return lead_intake.import_inbox(root, now=clock)


def open_lead(
    root: Path,
    lead_id: str,
    *,
    fetch: Optional[Callable[[str, dict], tuple[int, str]]] = None,
) -> dict:
    """The lead screen for one D1 id. A missing id is imported once, then read again."""
    wanted = str(lead_id or "").strip()
    try:
        view = lead_view(root, wanted)
    except (lead_intake.LeadIntakeError, customer_store.CustomerStoreError):
        return {"found": False, "text": "lead not found"}
    if view.get("found"):
        return view
    if not _lead_id_ok(wanted) or not enabled():
        return {"found": False, "text": "lead not found"}
    try:
        import_for_open(root, fetch=fetch)
        view = lead_view(root, wanted)
    except (LeadV2Error, lead_intake.LeadIntakeError, customer_store.CustomerStoreError):
        return {"found": False, "text": "lead not imported yet", "pending": True}
    if view.get("found"):
        return view
    return {"found": False, "text": "lead not imported yet", "pending": True}


def _lead_row(root: Path, lead_id: str) -> Optional[dict]:
    wanted = str(lead_id or "").strip()
    if not _lead_id_ok(wanted):
        return None
    try:
        payload = lead_intake._load(root)
    except lead_intake.LeadIntakeError:
        return None
    for row in payload.get("leads") or []:
        if str(row.get("lead_id") or "") == wanted:
            return row
    kept = (payload.get("ids") or {}).get(wanted) or {}
    kept_id = str(kept.get("kept_id") or "")
    if kept_id and kept_id != wanted:
        for row in payload.get("leads") or []:
            if str(row.get("lead_id") or "") == kept_id:
                found = dict(row)
                found["lead_id"] = wanted
                return found
    return None


def tel_href(phone: str) -> str:
    digits = re.sub(r"\D", "", str(phone or ""))
    if len(digits) == 10:
        digits = "1" + digits
    if len(digits) < 10:
        return ""
    return "tel:+" + digits


def lead_view(root: Path, lead_id: str, *, customers: Optional[list[dict]] = None) -> dict:
    """Fields for the phone screen. Unknown ids are `found` False."""
    row = _lead_row(root, lead_id)
    people = customers if customers is not None else customer_store.load_customers()
    customer = customer_for_lead(row, people) if row else None
    if customer is None and not row:
        wanted = str(lead_id or "").strip()
        for person in people:
            ids = [str(item) for item in (person.get("lead_ids") or [])]
            if wanted and (str(person.get("lead_id") or "") == wanted or wanted in ids):
                customer = person
                break
    if row is None and customer is None:
        return {"found": False, "text": "lead not found"}
    row = row or {}
    person = customer or {}
    phone = str(person.get("phone") or row.get("phone") or "").strip()
    source = str(person.get("lead_source") or row.get("lead_source") or row.get("source") or "").strip()
    return {
        "found": True,
        "text": "",
        "lead_id": str(lead_id or "").strip(),
        "name": str(person.get("name") or row.get("name") or "").strip(),
        "phone": phone,
        "tel": tel_href(phone),
        "address": str(person.get("address") or row.get("address") or "").strip(),
        "message": str(row.get("message") or person.get("notes") or "").strip(),
        "source": source,
        "received": str(row.get("submitted_at") or person.get("created_at") or "").replace("T", " ")[:19],
        "customer_name": str(person.get("name") or ""),
        "status": str(person.get("status") or ""),
        "called": str(person.get("status") or "") == "Called",
        "called_at": str(person.get("called_at") or "").strip(),
        "called_mark": called_mark_text(person.get("called_at"))
        if str(person.get("status") or "") == "Called"
        else "",
        "can_call": bool(person.get("name")),
    }


def called_mark_text(stamp: object) -> str:
    """'Marked called 9:11 PM' in America/New_York. Blank when there is no time."""
    text = str(stamp or "").strip()
    if not text:
        return ""
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return ""
    zone = ZoneInfo("America/New_York")
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=zone)
    else:
        moment = moment.astimezone(zone)
    clock = moment.strftime("%I:%M %p").lstrip("0")
    return f"Marked called {clock}"


def mark_called(
    root: Path,
    lead_id: str,
    *,
    today: Optional[date] = None,
    now: Optional[datetime] = None,
) -> dict:
    """Set Called, last-contact, and called_at. A second tap the same day does not write."""
    view = lead_view(root, lead_id)
    if not view.get("found") or not view.get("can_call"):
        raise LeadV2Error("lead not found")
    moment = now or datetime.now(ZoneInfo("America/New_York"))
    zone = ZoneInfo("America/New_York")
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=zone)
    else:
        moment = moment.astimezone(zone)
    moment = moment.replace(microsecond=0)
    day = (today or moment.date()).isoformat()
    current = customer_store.lookup(str(view.get("customer_name") or ""))
    if current is None:
        raise LeadV2Error("lead not found")
    stamp = str(current.get("called_at") or "").strip()
    same_day = str(current.get("status") or "") == "Called" and str(current.get("last_contact") or "") == day
    if same_day and stamp:
        return current
    fields = {"status": "Called", "last_contact": day}
    if not stamp:
        fields["called_at"] = moment.isoformat(timespec="seconds")
    return customer_store.update_fields(current["name"], **fields)


def _on_or_after(submitted: object, go_live: Optional[date]) -> bool:
    if go_live is None:
        return True
    text = str(submitted or "")[:10]
    try:
        day = date.fromisoformat(text)
    except ValueError:
        return False
    return day >= go_live


def still_new_leads(
    customers: list[dict],
    leads: list[dict],
    *,
    go_live: Optional[date],
) -> list[dict]:
    """Website leads since go-live whose customer status is still Lead.

 The rows are for the count and the in-app list. The push uses the count
 only.
 """
    found: list[dict] = []
    seen: set[str] = set()
    for lead in leads or []:
        if not isinstance(lead, dict):
            continue
        lead_id = str(lead.get("lead_id") or "").strip()
        if not lead_id or lead_id in seen:
            continue
        if not _on_or_after(lead.get("submitted_at"), go_live):
            continue
        person = customer_for_lead(lead, customers or [])
        if person is None or str(person.get("status") or "") != "Lead":
            continue
        seen.add(lead_id)
        found.append(lead)
    found.sort(key=lambda row: str(row.get("submitted_at") or ""), reverse=True)
    return found


def digest_text(count: int, app_url: str) -> Optional[str]:
    """The push body. None when there is nothing to send. No customer fields."""
    if int(count) <= 0:
        return None
    word = "lead" if int(count) == 1 else "leads"
    text = f"{int(count)} website {word} still new."
    base = str(app_url or "").strip().rstrip("/")
    if base:
        text += "\n" + base + "/?view=new-leads"
    return text


def digest_body(
    customers: list[dict],
    leads: list[dict],
    *,
    go_live: Optional[date],
    app_url: str,
) -> Optional[str]:
    rows = still_new_leads(customers, leads, go_live=go_live)
    return digest_text(len(rows), app_url)


def ntfy_settings(env: Optional[dict] = None) -> dict[str, str]:
    """Topic from TRT_NTFY_ENV. The value is not logged by the callers."""
    values = os.environ if env is None else env
    path = _file_path(values, "TRT_NTFY_ENV", Path.home() / ".config" / "trt" / "ntfy.env")
    file_vals = load_env_file(path) if path is not None else {}
    topic = str(values.get("NTFY_TOPIC") or file_vals.get("NTFY_TOPIC") or "").strip()
    server = str(values.get("NTFY_SERVER") or file_vals.get("NTFY_SERVER") or "https://ntfy.sh").strip()
    return {"topic": topic, "server": server}


def send_digest(
    text: Optional[str],
    *,
    topic: str,
    server: str = "https://ntfy.sh",
    post: Optional[Callable[[str, str], None]] = None,
) -> bool:
    """POST the count. A zero count does not call `post`. The topic is not echoed."""
    if not text:
        return False
    if not _TOPIC_RE.fullmatch(str(topic or "").strip()):
        raise LeadV2Error("The ntfy topic is not set. Nothing was sent.")
    base = str(server or "").strip().rstrip("/")
    if not base.startswith("https://"):
        raise LeadV2Error("The digest was not sent.")
    url = base + "/" + quote(str(topic).strip(), safe="")
    sender = post or _post_ntfy
    try:
        sender(url, text)
    except LeadV2Error:
        raise
    except Exception as exc:
        raise LeadV2Error("The digest was not sent.") from exc
    return True


def _post_ntfy(url: str, text: str) -> None:
    import urllib.request

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    opener = urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(
        url,
        data=text.encode("utf-8"),
        headers={"Content-Type": "text/plain; charset=utf-8"},
        method="POST",
    )
    try:
        with opener.open(req, timeout=30) as resp:
            code = int(resp.status)
    except Exception as exc:
        raise LeadV2Error("The digest was not sent.") from exc
    if code not in (200, 201):
        raise LeadV2Error("The digest was not sent.")


def _parse_go_live(value: object) -> Optional[date]:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def attach_customer_id(payload: dict) -> dict:
    """Copy the customer's stable id onto a job. No customer, no id."""
    if not isinstance(payload, dict) or not enabled():
        return payload
    name = " ".join(str(payload.get("customer_name") or "").split())
    if not name:
        return payload
    existing = " ".join(str(payload.get("customer_id") or "").split())
    row = customer_store.lookup(name)
    if row is None:
        return payload
    if row["name"] != name and row["name"].casefold() == name.casefold():
        # The saved spelling is the customer. The job keeps the name it has.
        pass
    cid = str(row.get("customer_id") or "").strip()
    if not cid:
        cid = ensure_customer_id(row["name"])
    if existing and existing != cid:
        return payload
    if cid:
        payload["customer_id"] = cid
    return payload


def ensure_customer_id(name: str) -> str:
    """Give one customer an id if it does not have one. The same lock as a save."""
    def mutate(rows):
        index = customer_store._find(rows, name)
        if index < 0:
            return rows, "", False
        rec = dict(rows[index])
        cid = str(rec.get("customer_id") or "").strip()
        if cid:
            return rows, cid, False
        used = {str(row.get("customer_id") or "") for row in rows}
        cid = _new_customer_id(used)
        rec["customer_id"] = cid
        rec["updated_at"] = datetime.now().isoformat(timespec="seconds")
        rows[index] = rec
        return rows, cid, True

    return customer_store._with_customer_lock(mutate) or ""


def plan_customer_links(jobs: list[dict], customers: list[dict]) -> list[dict]:
    """Exact name only. More than one match, or none, is listed and not linked.

 `jobs` items need customer_name. job_key is copied through when present.
 snapshot.customer_id, when set, is left alone if it already matches.
 """
    by_exact: dict[str, list[dict]] = {}
    for person in customers or []:
        if not isinstance(person, dict):
            continue
        key = " ".join(str(person.get("name") or "").split())
        if not key:
            continue
        by_exact.setdefault(key, []).append(person)
    plan = []
    for job in jobs or []:
        if not isinstance(job, dict):
            continue
        snap = job.get("snapshot") if isinstance(job.get("snapshot"), dict) else {}
        name = " ".join(str(job.get("customer_name") or snap.get("customer_name") or "").split())
        job_key = str(job.get("job_key") or snap.get("job_key") or "").strip()
        current = str(snap.get("customer_id") or job.get("customer_id") or "").strip()
        item = {
            "job_key": job_key,
            "customer_name": name,
            "customer_id": "",
            "action": "ambiguous",
            "reason": "",
            "xlsx": job.get("xlsx"),
        }
        if not name:
            item["reason"] = "no name"
            plan.append(item)
            continue
        hits = by_exact.get(name) or []
        if len(hits) != 1:
            item["reason"] = "no exact customer" if not hits else "more than one customer"
            plan.append(item)
            continue
        person = hits[0]
        cid = str(person.get("customer_id") or "").strip()
        if current and cid and current != cid:
            item["reason"] = "already linked to a different customer"
            item["customer_id"] = current
            plan.append(item)
            continue
        if current and not cid:
            cid = current
        item["action"] = "link" if not current else "already"
        item["customer_id"] = cid
        item["reason"] = ""
        item["customer_row"] = person["name"]
        plan.append(item)
    return plan


def apply_customer_links(plan: list[dict]) -> dict:
    """Write ids for `link` rows. Dry-run callers skip this. Ambiguous rows stay."""
    names = []
    for item in plan or []:
        if item.get("action") != "link":
            continue
        who = str(item.get("customer_row") or item.get("customer_name") or "")
        if who and who not in names:
            names.append(who)

    def mutate(rows):
        used = {str(row.get("customer_id") or "") for row in rows}
        changed = False
        assigned: dict[str, str] = {}
        for who in names:
            index = customer_store._find(rows, who)
            if index < 0:
                continue
            rec = dict(rows[index])
            cid = str(rec.get("customer_id") or "").strip()
            if not cid:
                cid = _new_customer_id(used)
                used.add(cid)
                rec["customer_id"] = cid
                rec["updated_at"] = datetime.now().isoformat(timespec="seconds")
                rows[index] = rec
                changed = True
            assigned[rec["name"]] = cid
        return rows, assigned, changed

    assigned = customer_store._with_customer_lock(mutate) or {}
    linked = 0
    for item in plan or []:
        if item.get("action") != "link":
            continue
        who = str(item.get("customer_row") or item.get("customer_name") or "")
        cid = assigned.get(who) or str(item.get("customer_id") or "")
        path = item.get("xlsx")
        if not cid or path is None:
            continue
        snap = saved_estimates.read_snapshot(Path(path))
        if str(snap.get("customer_id") or "") == cid:
            item["customer_id"] = cid
            continue
        snap["customer_id"] = cid
        saved_estimates.write_snapshot(Path(path), snap)
        item["customer_id"] = cid
        linked += 1
    return {"linked": linked, "assigned": assigned}


def _month_of(value: object) -> str:
    if isinstance(value, datetime):
        text = value.date().isoformat()
    elif isinstance(value, date):
        text = value.isoformat()
    else:
        text = str(value or "")[:10]
    if len(text) < 7 or text[4] != "-" or not text[:4].isdigit():
        return ""
    if int(text[:4]) < FIRST_YEAR:
        return ""
    return text[:7]


def _is_ad_account(name: str) -> bool:
    low = " ".join(str(name or "").split()).casefold()
    return low == _AD_PARENT or low.startswith(_AD_PARENT + ":")


def _is_ad_subaccount(name: str) -> bool:
    low = " ".join(str(name or "").split()).casefold()
    return low.startswith(_AD_PARENT + ":")


def account_source_map(env: Optional[dict] = None) -> dict[str, str]:
    """Full account name to a lead source. A file overrides one name at a time.

 The default names are placeholders. TRT_AD_ACCOUNT_MAP points at a JSON
 object when the book uses different account names.
 """
    values = os.environ if env is None else env
    out = dict(DEFAULT_AD_ACCOUNTS)
    path = str(values.get("TRT_AD_ACCOUNT_MAP") or "").strip()
    if not path:
        return out
    try:
        raw = json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise LeadV2Error("The ad account map could not be read.") from exc
    if not isinstance(raw, dict):
        raise LeadV2Error("The ad account map could not be read.")
    for key, value in raw.items():
        name = " ".join(str(key or "").split()).casefold()
        source = saved_estimates.normalize_lead_source(value)
        if name:
            out[name] = source
    return out


def map_ad_splits(splits: list[dict], account_map: Optional[dict] = None) -> list[dict]:
    """Advertising splits from 2026 on. Sub-accounts use the map.

 With no sub-accounts, the description and memo pick the source.
 Google Ads Local Services is Local Services. Google Ads stays Google Ads.
 The description is not returned.
 """
    mapping = account_map if account_map is not None else account_source_map({})
    ad_rows = [row for row in splits or [] if isinstance(row, dict) and _is_ad_account(str(row.get("account") or ""))]
    has_subs = any(_is_ad_subaccount(str(row.get("account") or "")) for row in ad_rows)
    out = []
    for row in ad_rows:
        month = _month_of(row.get("date"))
        if not month:
            continue
        account = " ".join(str(row.get("account") or "").split())
        mapped = mapping.get(account.casefold(), "")
        if mapped:
            source = mapped
        elif not has_subs or not _is_ad_subaccount(account):
            source = ad_source_from_text(f"{row.get('description') or ''} {row.get('memo') or ''}")
        else:
            source = ad_source_from_text(f"{row.get('description') or ''} {row.get('memo') or ''}")
        if not source:
            continue
        amount = money(row.get("amount"))
        if amount is None:
            continue
        out.append({
            "month": month,
            "posted_on": str(row.get("date") or "")[:10],
            "account": account,
            "source": source,
            "amount": format(amount, "f"),
        })
    return out


def _job_source(job: dict, by_customer_id: dict[str, dict]) -> str:
    snap = job.get("snapshot") if isinstance(job.get("snapshot"), dict) else {}
    source = saved_estimates.normalize_lead_source(job.get("lead_source") or snap.get("lead_source"))
    if source:
        return source
    cid = str(job.get("customer_id") or snap.get("customer_id") or "").strip()
    person = by_customer_id.get(cid)
    if person:
        return saved_estimates.normalize_lead_source(person.get("lead_source"))
    return ""


def _dollars(amounts: list) -> str:
    total = Decimal("0.00")
    for amount in amounts:
        got = money(amount)
        if got is None:
            continue
        total += got
    return format(total, "f")


def build_source_month(
    *,
    leads: list[dict],
    jobs: list[dict],
    invoices: list[dict],
    ad_rows: list[dict],
    customers: Optional[list[dict]] = None,
) -> list[dict]:
    """One row per month and lead source, from 2026 on. Amounts use money.money.

 Leads are website leads. Won is a job whose status is won. Invoiced dollars
 are the stored invoice amount, joined by job_key to that job's lead source.
 A blank source is left out. Two jobs with the same job key and different
 sources leave that invoice out.
 """
    by_id = {}
    for person in customers or []:
        cid = str(person.get("customer_id") or "").strip()
        if cid:
            by_id[cid] = person
    bucket: dict[tuple[str, str], dict] = {}

    def slot(month: str, source: str) -> dict:
        key = (month, source)
        if key not in bucket:
            bucket[key] = {
                "month": month,
                "lead_source": source,
                "leads": 0,
                "won": 0,
                "invoiced_amounts": [],
                "spend_amounts": [],
            }
        return bucket[key]

    for lead in leads or []:
        if not isinstance(lead, dict):
            continue
        month = _month_of(lead.get("submitted_at"))
        if not month:
            continue
        source = saved_estimates.normalize_lead_source(lead.get("lead_source")) or map_lead_source(lead)
        if not source:
            continue
        slot(month, source)["leads"] += 1
    jobs_by_key: dict[str, set[str]] = {}
    for job in jobs or []:
        if not isinstance(job, dict):
            continue
        source = _job_source(job, by_id)
        snap = job.get("snapshot") if isinstance(job.get("snapshot"), dict) else {}
        job_key = str(job.get("job_key") or snap.get("job_key") or "").strip()
        if job_key and source:
            jobs_by_key.setdefault(job_key, set()).add(source)
        if not source:
            continue
        status = saved_estimates.normalize_status(job.get("status") or snap.get("status"))
        if status != "won":
            continue
        month = _month_of(job.get("accepted_on") or snap.get("accepted_on") or job.get("created_at") or snap.get("created_at"))
        if not month:
            continue
        slot(month, source)["won"] += 1
    for invoice in invoices or []:
        if not isinstance(invoice, dict):
            continue
        status = str(invoice.get("status") or "").strip().casefold()
        if status in {"void", "refunded"}:
            continue
        month = _month_of(invoice.get("date"))
        if not month:
            continue
        job_key = str(invoice.get("job_key") or "").strip()
        sources = jobs_by_key.get(job_key) or set()
        if len(sources) != 1:
            continue
        amount = money(invoice.get("amount"))
        if amount is None:
            continue
        slot(month, next(iter(sources)))["invoiced_amounts"].append(amount)
    for row in ad_rows or []:
        if not isinstance(row, dict):
            continue
        month = str(row.get("month") or "")
        source = saved_estimates.normalize_lead_source(row.get("source"))
        if not month or not source or int(month[:4] or 0) < FIRST_YEAR:
            continue
        amount = money(row.get("amount"))
        if amount is None:
            continue
        slot(month, source)["spend_amounts"].append(amount)
    rows = []
    for key in sorted(bucket):
        item = bucket[key]
        if not (item["leads"] or item["won"] or item["invoiced_amounts"] or item["spend_amounts"]):
            continue
        rows.append({
            "month": item["month"],
            "lead_source": item["lead_source"],
            "leads": int(item["leads"]),
            "won": int(item["won"]),
            "invoiced": _dollars(item["invoiced_amounts"]),
            "ad_spend": _dollars(item["spend_amounts"]),
        })
    return rows


def _read_ad_splits(book_path: Path) -> list[dict]:
    import year_end_tax as tax

    return tax.read_gnucash_xml_copy(Path(book_path))


def _read_invoice_rows(root: Path) -> list:
    """Read the invoice ledger if it is already there. Do not create it."""
    path = Path(root) / "_SYSTEM" / "invoice-book.json"
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return []
    rows = raw.get("rows") if isinstance(raw, dict) else []
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]


def _books_root(root: Optional[Path]) -> Optional[Path]:
    if root is not None:
        return Path(root)
    try:
        import job_books

        found = job_books.books_root(require=False)
    except Exception:
        return None
    return Path(found) if found is not None else None


def write_marketing_tables(
    conn,
    *,
    year: int,
    root: Optional[Path] = None,
    book_path: Optional[Path] = None,
    customers: Optional[list] = None,
    invoices: Optional[list] = None,
) -> None:
    """Ad spend and the monthly source table. Flag on only. The book is a copy."""
    del year
    conn.execute(
        """
        CREATE TABLE ad_spend (
            month TEXT NOT NULL,
            posted_on TEXT NOT NULL,
            account TEXT NOT NULL,
            source TEXT NOT NULL,
            amount TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE source_month (
            month TEXT NOT NULL,
            lead_source TEXT NOT NULL,
            leads INTEGER NOT NULL,
            won INTEGER NOT NULL,
            invoiced TEXT NOT NULL,
            ad_spend TEXT NOT NULL
        )
        """
    )
    books = _books_root(root)
    target = Path(book_path) if book_path else None
    if target is None and books is not None:
        import year_end_tax as tax

        target = tax.live_book_path(books, FIRST_YEAR)
    splits: list[dict] = []
    if target is not None and Path(target).is_file():
        try:
            splits = _read_ad_splits(Path(target))
        except Exception:
            splits = []
    try:
        mapping = account_source_map()
    except LeadV2Error:
        mapping = dict(DEFAULT_AD_ACCOUNTS)
    ad_rows = map_ad_splits(splits, mapping)
    for row in ad_rows:
        conn.execute(
            "INSERT INTO ad_spend (month, posted_on, account, source, amount) VALUES (?, ?, ?, ?, ?)",
            (row["month"], row["posted_on"], row["account"], row["source"], row["amount"]),
        )
    people = list(customers) if customers is not None else customer_store.load_customers()
    leads: list[dict] = []
    jobs: list[dict] = []
    if books is not None:
        try:
            leads = list(lead_intake._load(books).get("leads") or [])
        except lead_intake.LeadIntakeError:
            leads = []
        try:
            jobs = saved_estimates.list_jobs(root=books)
        except Exception:
            jobs = []
    if invoices is None:
        invoice_rows = _read_invoice_rows(books) if books is not None else []
    else:
        invoice_rows = list(invoices)
    for row in build_source_month(
        leads=leads,
        jobs=jobs,
        invoices=invoice_rows,
        ad_rows=ad_rows,
        customers=people,
    ):
        conn.execute(
            """
            INSERT INTO source_month (
                month, lead_source, leads, won, invoiced, ad_spend
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                row["month"],
                row["lead_source"],
                int(row["leads"]),
                int(row["won"]),
                row["invoiced"],
                row["ad_spend"],
            ),
        )


def _go_live_or_die(cfg: dict) -> date:
    day = _parse_go_live(cfg.get("TRT_LEADS_GO_LIVE"))
    if day is None:
        raise LeadV2Error("TRT_LEADS_GO_LIVE is not set. Nothing was sent.")
    return day


def main_import(env: Optional[dict] = None) -> int:
    """Pull D1 when it is configured, then import the inbox. Quiet when the flag is off."""
    values = dict(os.environ if env is None else env)
    cfg = config_from_env(values)
    flag = str(cfg.get(FLAG) or values.get(FLAG) or "")
    if flag.strip().casefold() not in {"1", "true", "yes", "on"}:
        print("TRT_LEADS_V2 is off. Nothing was imported.")
        return 0
    saved = apply_runtime_env(cfg)
    try:
        with _Flag(flag.strip()):
            return _import_with_flag(cfg)
    finally:
        restore_runtime_env(saved)


def _import_with_flag(cfg: dict) -> int:
    import job_books

    try:
        root = job_books.books_root(require=False)
    except job_books.JobBooksError:
        root = None
    if root is None:
        print("Books folder is not set, so website leads were not imported.")
        return 1
    url, token = d1_settings(cfg)
    clock = datetime.now()
    if url:
        try:
            report = pull_remote(Path(root), fetch=_default_fetch, url=url, token=token, now=clock)
        except LeadV2Error as exc:
            print(str(exc))
            try:
                inbox = lead_intake.import_inbox(Path(root), now=clock)
            except lead_intake.LeadIntakeError as inbox_exc:
                print(str(inbox_exc))
                return 1
            print(
                f"Inbox imported {inbox.get('imported', 0)}. "
                f"Skipped {inbox.get('skipped', 0)}."
            )
            return 1
    else:
        report = lead_intake.import_inbox(Path(root), now=clock)
        print("D1 URL is not set. Inbox only.")
    print(
        f"Imported {report.get('imported', 0)}. "
        f"Skipped {report.get('skipped', 0)}. "
        f"Duplicates {report.get('duplicates', 0)}."
    )
    for item in (report.get("errors") or [])[:10]:
        lead_id = item.get("lead_id") or item.get("file") or "lead"
        print(f"{lead_id}: {item.get('error') or 'could not be read'}")
    return 0


def main_digest(env: Optional[dict] = None, *, post: Optional[Callable[[str, str], None]] = None) -> int:
    """7 AM count. Nothing is sent when the count is 0 or the flag is off."""
    values = dict(os.environ if env is None else env)
    cfg = config_from_env(values)
    flag = str(cfg.get(FLAG) or "")
    if flag.strip().casefold() not in {"1", "true", "yes", "on"}:
        print("TRT_LEADS_V2 is off. Nothing was sent.")
        return 0
    saved = apply_runtime_env(cfg)
    try:
        with _Flag(flag.strip()):
            return _digest_with_flag(cfg, values, post)
    finally:
        restore_runtime_env(saved)


def _digest_with_flag(cfg: dict, values: dict, post: Optional[Callable[[str, str], None]]) -> int:
    try:
        go_live = _go_live_or_die(cfg)
    except LeadV2Error as exc:
        print(str(exc))
        return 1
    import job_books

    try:
        root = job_books.books_root(require=False)
    except job_books.JobBooksError:
        root = None
    if root is None:
        print("Books folder is not set. Nothing was sent.")
        return 1
    try:
        leads = list(lead_intake._load(Path(root)).get("leads") or [])
    except lead_intake.LeadIntakeError as exc:
        print(str(exc))
        return 1
    text = digest_body(
        customer_store.load_customers(),
        leads,
        go_live=go_live,
        app_url=str(cfg.get("TRT_LEADS_APP_URL") or ""),
    )
    if not text:
        print("No new website leads. Nothing was sent.")
        return 0
    note = ntfy_settings(values)
    try:
        send_digest(text, topic=note["topic"], server=note["server"], post=post)
    except LeadV2Error as exc:
        print(str(exc))
        return 1
    print("Sent.")
    print(text)
    return 0


def main_backfill(argv: Optional[list[str]] = None, *, env: Optional[dict] = None) -> int:
    """Dry-run unless --apply. Exact names only. Ambiguous names are listed."""
    import argparse

    parser = argparse.ArgumentParser(description="Link jobs to customers by exact name.")
    parser.add_argument("--apply", action="store_true", help="Write the links. The default prints the plan.")
    parser.add_argument("--root", default="", help="Books folder. Default is the shop books root.")
    args = parser.parse_args(argv)
    values = dict(os.environ if env is None else env)
    cfg = config_from_env(values)
    flag = str(cfg.get(FLAG) or values.get(FLAG) or "")
    if flag.strip().casefold() not in {"1", "true", "yes", "on"}:
        print("TRT_LEADS_V2 is off. Nothing was linked.")
        return 0
    saved = apply_runtime_env(cfg)
    try:
        with _Flag(flag.strip()):
            return _backfill_with_flag(args)
    finally:
        restore_runtime_env(saved)


def _backfill_with_flag(args) -> int:
    import job_books

    if args.root:
        root = Path(args.root).expanduser()
    else:
        try:
            root = job_books.books_root(require=False)
        except job_books.JobBooksError:
            root = None
    if root is None:
        print("Books folder is not set. Nothing was linked.")
        return 1
    jobs = saved_estimates.list_jobs(root=Path(root))
    plan = plan_customer_links(jobs, customer_store.load_customers())
    links = [item for item in plan if item["action"] in {"link", "already"}]
    ambiguous = [item for item in plan if item["action"] == "ambiguous"]
    print(f"Would link {len(links)}.")
    print(f"Ambiguous {len(ambiguous)}.")
    for item in ambiguous:
        job_key = item.get("job_key") or "(no job key)"
        print(f"AMBIGUOUS {job_key} | {item.get('customer_name') or '(no name)'} | {item.get('reason')}")
    for item in links:
        job_key = item.get("job_key") or "(no job key)"
        print(f"LINK {job_key} | {item.get('customer_name')} | {item.get('action')}")
    if not args.apply:
        print("Dry run. Nothing was written.")
        return 0
    result = apply_customer_links(plan)
    print(f"Linked {result.get('linked', 0)}.")
    return 0
