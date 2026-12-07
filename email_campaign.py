""": batch / campaign email (first use: the TRT referral email). Scratch / lab only until Ed's separate GO.

A campaign is one HTML file, one plain-text file and one picture in a folder. This module:

- loads that folder (``load_content``), puts the picture inline (``cid:``), and fills in the first name;
- picks the recipients (``pick_recipients``): past customers only, and says why each other row is left out;
- shows Ed the count, a sample and the schedule (``preview``), and queues nothing until he approves
 (``approve``). Approval is recorded in ``_SYSTEM/email-campaigns.json``;
- queues one email per recipient through ``email_outbox`` with an unsubscribe line and a List-Unsubscribe header.

Recipient rule (Ed, Nov 19, 2026): a CRM customer with a completed or paid job. Never a property manager, never
someone on the do-not-follow list or the unsubscribe list, never a blank or invalid email, one email per address.
``email_outbox`` reads the do-not-follow and unsubscribe lists again right before each send.

It sends nothing itself, and it never edits the customer list.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html as html_lib
import json
import mimetypes
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Optional

import email_outbox as outbox
import followup_store
import followups

STATE_FILE = "email-campaigns.json"
DEFAULT_DIR_ENV = "TRT_CAMPAIGN_DIR"
PM_TYPES = ("property manager",)
PAST_STATUSES = ("complete",)
# First-name placeholders the content may use. All are filled the same way.
_NAME_TOKENS = re.compile(
    r"\{\{\s*first[_ ]?name\s*\}\}|\{first[_ ]?name\}|\[first[_ ]?name\]|\*\|FNAME\|\*|%FIRSTNAME%", re.IGNORECASE)
_UNSUB_TOKENS = re.compile(r"\{\{\s*unsubscribe(?:_url|_link)?\s*\}\}|\{unsubscribe(?:_url|_link)?\}", re.IGNORECASE)
_IMAGE_EXT = (".png", ".jpg", ".jpeg", ".gif")
MAX_IMAGE_BYTES = 2_000_000
# Optional one-line subject file in the campaign folder. It wins over a "Subject:" line and the HTML <title>.
SUBJECT_FILE = "subject.txt"
# Links in a campaign must be ours. A link shortener blocks the campaign; any other outside domain is a note.
OUR_DOMAIN = "theremediationtech.com"
_SHORTENERS = ("bit.ly", "tinyurl.com", "t.co", "goo.gl", "ow.ly", "is.gd", "buff.ly", "rebrand.ly", "cutt.ly",
               "shorturl.at", "tiny.cc", "rb.gy", "lnkd.in", "s.id", "t.ly")
_HREF = re.compile(r"""\bhref\s*=\s*(["'])(.*?)\1""", re.IGNORECASE | re.DOTALL)


class CampaignError(Exception):
    """The campaign could not be loaded or approved. Nothing was queued."""


# --- content ---------------------------------------------------------------------------------------------------------

def content_dir() -> Optional[Path]:
    raw = os.environ.get(DEFAULT_DIR_ENV, "").strip()
    return Path(raw).expanduser() if raw else None


def _pick(folder: Path, patterns: tuple, what: str) -> Path:
    for pattern in patterns:
        hits = sorted(p for p in folder.glob(pattern) if p.is_file())
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            raise CampaignError(f"More than one {what} in {folder.name}. Keep one.")
    raise CampaignError(f"No {what} in {folder.name}.")


def load_content(folder: Path, *, subject: str = "", family: str = "", require_image: bool = True) -> dict:
    """Read one campaign folder: an.html file, a.txt file and one picture.

 The subject is the ``subject`` argument, else the first line of ``subject.txt`` in the folder, else a first
 line ``Subject:...`` in the text file, else the HTML <title>. The picture is sent inline; every ``src`` that
 names its file is pointed at ``cid:<file name>``. A ``[TEST]`` tag in the files is dropped: only the sender adds
 it, and only in test-only mode.

 ``family`` ( session 4) names the campaign the folder belongs to; an edited version folder keeps its
 campaign's family, so the campaign id reads ``<family>-<content hash>``. Blank means the folder's own name.

 ``require_image=False`` ( session 5) lets a template with no picture load (follow-up, review ask, past-due).
 """
    folder = Path(folder)
    if not folder.is_dir():
        raise CampaignError("The campaign folder is not on this computer.")
    html_path = _pick(folder, ("*.html", "*.htm"), "HTML file")
    text_path = _pick_text(folder)
    try:
        image_path: Optional[Path] = _pick(folder, tuple(f"*{ext}" for ext in _IMAGE_EXT), "picture")
    except CampaignError:
        if require_image:
            raise
        image_path = None
    notes = []
    # Working notes never go to a customer: HTML comments come out, and so does a "DRAFT / do not send" line.
    html = _COMMENT.sub("", html_path.read_text(encoding="utf-8"))
    text = text_path.read_text(encoding="utf-8").replace("\r\n", "\n")
    for line in _DRAFT_LINE.findall(text):
        notes.append(f"Left out of the email (a working note): {line.strip()}")
    text = _DRAFT_LINE.sub("", text)
    if re.search(r"\bDRAFT\b|do not send", re.sub(r"<[^>]+>", " ", html), re.IGNORECASE):
        raise CampaignError("The HTML still says DRAFT or 'do not send' where a customer would read it. Fix the file.")
    image = image_path.read_bytes() if image_path is not None else b""
    if len(image) > MAX_IMAGE_BYTES:
        raise CampaignError("The picture is over 2 MB. Use a smaller one.")
    from_file = False
    subject_path = folder / SUBJECT_FILE
    if not subject and subject_path.is_file():
        lines = [ln for ln in subject_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        subject = lines[0] if lines else ""
        from_file = bool(subject.strip())
        if from_file:
            notes.append(f"Subject from {SUBJECT_FILE}.")
    first, _, rest = text.partition("\n")
    if from_file and first.casefold().startswith("subject:"):
        text = rest.lstrip("\n")                     # the subject file wins; the line still never shows
    elif not subject and first.casefold().startswith("subject:"):
        subject = first.split(":", 1)[1]
        text = rest.lstrip("\n")
    match = re.search(r"<title[^>]*>(.*?)</title>", html, re.IGNORECASE | re.DOTALL)
    title = " ".join(html_lib.unescape(match.group(1)).split()) if match else ""
    if not subject:
        subject = title
    subject = strip_test_tag(" ".join(str(subject or "").split()))
    body_head = " ".join(text.lstrip("\n").partition("\n")[0].split())
    named = {strip_test_tag(title).casefold(), body_head.casefold()} - {""}
    if from_file and named and subject.casefold() not in named and strip_test_tag(title):
        # T&D: a subject.txt from another email ("A quick thank-you..." on the referral offer).
        notes.append(f"The subject in {SUBJECT_FILE} (\"{subject}\") does not match this email's own title "
                     f"(\"{strip_test_tag(title)}\"). Check that this subject goes with this email.")
    if not subject:
        raise CampaignError("The campaign has no subject. Put 'Subject: ...' on the first line of the text file.")
    head, _, tail = text.lstrip("\n").partition("\n")
    if " ".join(head.split()).casefold() in {subject.casefold(), strip_test_tag(title).casefold()} - {""}:
        text = tail                                   # the title line repeats the subject (or the page title)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    # No first-name placeholder in the files: a "Hi <first name>," line goes on top of both bodies.
    if not _NAME_TOKENS.search(text):
        text = f"{GREETING}\n\n{text}"
        notes.append('Added the greeting "Hi <first name>," to the plain-text copy (the file has no name placeholder).')
    if not _NAME_TOKENS.search(html):
        first_p = re.search(r"<p\b[^>]*>", html, re.IGNORECASE)
        if first_p:
            html = html[:first_p.start()] + first_p.group(0) + GREETING + "</p>" + html[first_p.start():]
            notes.append('Added the greeting "Hi <first name>," above the first paragraph of the HTML.')
        else:
            notes.append("The HTML has no paragraph to put a greeting above; it will not use the name.")
    if image_path is None:
        digest = hashlib.sha256(html.encode("utf-8") + b"\0" + text.encode("utf-8") + b"\0"
                                + b"\0subject:" + subject.encode("utf-8")).hexdigest()
        return {
            "folder": str(folder), "subject": subject, "html": html, "text": text, "inline": [], "digest": digest,
            "campaign_id": f"{family_slug(family or folder.name)}-{digest[:8]}",
            "family": family_slug(family or folder.name),
            "notes": notes + _link_notes(html + "\n" + text),
        }
    name = image_path.name
    pattern = re.compile(r"""(src\s*=\s*)(["'])(?:[^"']*/)?""" + re.escape(name) + r"""(?:\?[^"']*)?\2""", re.IGNORECASE)
    html_cid, swapped = pattern.subn(lambda m: f"{m.group(1)}{m.group(2)}cid:{name}{m.group(2)}", html)
    mimetype = mimetypes.guess_type(name)[0] or "image/png"
    if not swapped:
        notes.append(f"The HTML does not show {name}; the picture will not appear.")
    notes.extend(_image_tag_notes(html_cid, name))
    notes.extend(_link_notes(html_cid + "\n" + text))
    # A subject from subject.txt is part of what Ed approves. Folders without one keep their old campaign id.
    tail_bytes = (b"\0subject:" + subject.encode("utf-8")) if from_file else b""
    digest = hashlib.sha256(html.encode("utf-8") + b"\0" + text.encode("utf-8") + b"\0" + image
                            + tail_bytes).hexdigest()
    return {
        "folder": str(folder),
        "subject": subject,
        "html": html_cid,
        "text": text,
        "inline": [{"filename": name, "mimetype": mimetype, "data_b64": base64.b64encode(image).decode("ascii")}],
        "digest": digest,
        "campaign_id": f"{family_slug(family or folder.name)}-{digest[:8]}",
        "family": family_slug(family or folder.name),
        "notes": notes,
    }


def family_slug(name: object) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(name or "").casefold()).strip("-") or "campaign"


def campaign_family(campaign_id: object) -> str:
    """"referral-email-d377a4d1" -> "referral-email": every version of one campaign shares it."""
    text = str(campaign_id or "")
    match = re.fullmatch(r"(.+)-[0-9a-f]{8}", text)
    return match.group(1) if match else text


def _pick_text(folder: Path) -> Path:
    """The one plain-text body. ``subject.txt`` is the subject, not a body."""
    hits = sorted(p for p in folder.glob("*.txt") if p.is_file() and p.name.casefold() != SUBJECT_FILE)
    if len(hits) == 1:
        return hits[0]
    if len(hits) > 1:
        raise CampaignError(f"More than one plain-text file in {folder.name}. Keep one.")
    raise CampaignError(f"No plain-text file in {folder.name}.")


def strip_test_tag(subject: str) -> str:
    """Drop a leading [TEST] tag (any case, repeated). The sender adds it back only in test-only mode."""
    out = " ".join(str(subject or "").split())
    while out.casefold().startswith(outbox.TEST_TAG.casefold()):
        out = out[len(outbox.TEST_TAG):].strip()
    return out


def _image_tag_notes(html: str, name: str) -> list[str]:
    """Notes when the picture's <img> lacks a width, a height or alt text (images-off readers see the alt)."""
    notes = []
    for tag in re.findall(r"<img\b[^>]*>", html, re.IGNORECASE):
        if f"cid:{name}".casefold() not in tag.casefold():
            continue
        for attr in ("width", "height", "alt"):
            if not re.search(rf"\b{attr}\s*=\s*([\"'])\s*[^\"'\s]", tag, re.IGNORECASE):
                notes.append(f"The picture has no {attr}. Add {attr}=\"...\" to its <img> tag.")
    return notes


def _link_host(url: str) -> str:
    match = re.match(r"\s*https?://([^/?#:\s]+)", url, re.IGNORECASE)
    return match.group(1).casefold().rstrip(".") if match else ""


def _link_notes(body: str) -> list[str]:
    """A link shortener blocks the campaign. A link to any domain other than ours is a note for Ed."""
    urls = [m.group(2) for m in _HREF.finditer(body)] + re.findall(r"https?://[^\s<>\"')]+", body)
    notes: list[str] = []
    for url in urls:
        host = _link_host(html_lib.unescape(url))
        if not host:
            continue
        if host in _SHORTENERS or any(host.endswith("." + s) for s in _SHORTENERS):
            raise CampaignError(f"A link uses a link shortener ({host}). Use the full {OUR_DOMAIN} link.")
        if host != OUR_DOMAIN and not host.endswith("." + OUR_DOMAIN):
            note = f"A link goes outside {OUR_DOMAIN}: {host}."
            if note not in notes:
                notes.append(note)
    return notes


def first_name(name: str) -> str:
    """First name for the greeting; a couple on one row gets both. "there" when the row has no usable name."""
    return followups._salutation(str(name or "")) or "there"


def unsubscribe_mailto() -> str:
    return f"mailto:{outbox.from_address()}?subject=STOP"


UNSUB_URL_ENVS = ("TRT_EMAIL_UNSUB_URL", "TRT_UNSUBSCRIBE_URL")       # first one set wins
UNSUB_SECRET_ENV = "TRT_EMAIL_UNSUB_SECRET"


def unsubscribe_base_url() -> str:
    """The https one-click unsubscribe address, or '' when none is set (then only the mailto header is used).

 No web endpoint is built in this app: the app stays on the local network. The address must be a page Ed has
 approved (see docs/EMAIL-SEND.md). Anything that is not https is ignored.
 """
    for name in UNSUB_URL_ENVS:
        base = os.environ.get(name, "").strip()
        if base:
            return base if base.startswith("https://") and _link_host(base) else ""
    return ""


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def unsubscribe_signature(email: str) -> str:
    """A short HMAC of the address with ``TRT_EMAIL_UNSUB_SECRET``, so the endpoint can refuse made-up links.

 '' when no secret is set. The secret is environment-only and is never written to a file or a log.
 """
    secret = os.environ.get(UNSUB_SECRET_ENV, "").strip()
    address = outbox.clean_email(email)
    if not secret or not address:
        return ""
    return _b64(hmac.new(secret.encode("utf-8"), address.encode("utf-8"), hashlib.sha256).digest()[:16])


def unsubscribe_url(email: str) -> str:
    """This person's one-click unsubscribe link, only when an https unsubscribe address is set."""
    base = unsubscribe_base_url()
    address = outbox.clean_email(email)
    if not base or not address:
        return ""
    joiner = "&" if "?" in base else "?"
    url = f"{base}{joiner}e={_b64(address.encode('utf-8'))}"
    sig = unsubscribe_signature(address)
    return f"{url}&s={sig}" if sig else url


def read_unsubscribe_link(e: str, s: str = "") -> str:
    """The address an unsubscribe link (its ``e`` and ``s`` values) stands for, or '' if it does not check out.

 With a secret set, the signature must match. Used when importing what the web endpoint recorded.
 """
    try:
        address = outbox.clean_email(base64.urlsafe_b64decode(str(e or "") + "=" * (-len(str(e or "")) % 4))
                                     .decode("utf-8"))
    except (ValueError, UnicodeError):
        return ""
    if not address:
        return ""
    want = unsubscribe_signature(address)
    if want and not hmac.compare_digest(want, str(s or "")):
        return ""
    return address


def unsubscribe_lines(lines: list) -> list[str]:
    """Addresses from import lines: a plain address (or a CSV row holding one), or an unsubscribe link / query
 with ``e=`` (and ``s=`` when signed). A link that does not check out is left out."""
    from urllib.parse import parse_qs, urlsplit

    out: list[str] = []
    for line in lines or []:
        line = str(line or "").strip()
        if not line:
            continue
        if "e=" in line and "@" not in line:
            query = urlsplit(line).query if "?" in line else line
            values = parse_qs(query)
            address = read_unsubscribe_link((values.get("e") or [""])[0], (values.get("s") or [""])[0])
        else:
            address = next((a for a in (outbox.clean_email(c) for c in re.split(r"[\s,;]+", line)) if a), "")
        if address and address not in out:
            out.append(address)
    return out


def record_unsubscribes(emails: list, customers: list, *, source: str, root: Optional[Path] = None) -> list[dict]:
    """Put each address on the unsubscribe list and its people on do-not-follow (the same path as a STOP reply).

 For one-click web unsubscribes and SMTP2GO suppressions brought in by hand. Already-listed addresses are
 skipped, so running it twice changes nothing.
 """
    done: list[dict] = []
    have = outbox.unsubscribed_emails(root=root)
    for raw in emails or []:
        address = outbox.clean_email(raw)
        if not address or address in have:
            continue
        done.append(outbox.unsubscribe(address, names=names_for_email(address, customers), source=source, root=root))
        have.add(address)
    return done


STOP_LINE = outbox.STOP_LINE          #: the one shared STOP wording
# TRT_UNSUBSCRIBE_MODE: "stop" (default) is our STOP line and a mailto List-Unsubscribe header. "smtp2go" adds
# SMTP2GO's own unsubscribe link (%%UNSUBSCRIBE%%, filled in by SMTP2GO) next to our STOP line.
UNSUB_MODES = ("stop", "smtp2go")
SMTP2GO_UNSUB_TOKEN = "%%UNSUBSCRIBE%%"
GREETING = "Hi {{first_name}},"
_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_DRAFT_LINE = re.compile(r"^[ \t]*\(?[^\n]*\b(?:DRAFT|do not send)\b[^\n]*\)?[ \t]*$", re.IGNORECASE | re.MULTILINE)


def unsubscribe_mode() -> str:
    raw = os.environ.get("TRT_UNSUBSCRIBE_MODE", "").strip().casefold()
    return raw if raw in UNSUB_MODES else "stop"


def _legacy_tokens(text: str) -> str:
    """The older name / unsubscribe spellings in campaign files become their documented merge fields."""
    return _UNSUB_TOKENS.sub("{{unsubscribe_link}}", _NAME_TOKENS.sub("{{first_name}}", str(text or "")))


def merge_context(name: str, email: str, context: Optional[dict] = None) -> dict:
    """The context email_merge fills from: the recipient, plus any records the caller passes (customer row,
 estimate, invoice). The unsubscribe link is always this recipient's own."""
    ctx = dict(context or {})
    ctx.setdefault("name", name)
    ctx.setdefault("email", email)
    ctx["unsubscribe"] = unsubscribe_url(email) or unsubscribe_mailto()
    return ctx


def merge_problems(content: dict, name: str, email: str, context: Optional[dict] = None) -> list:
    """ session 6: what would read wrong (or stay unfilled) in this person's copy. Empty = it reads right."""
    import email_merge

    legacy = {k: _legacy_tokens(content.get(k)) for k in ("subject", "text", "html")}
    return email_merge.check(legacy, merge_context(name, email, context))


def unsubscribe_text(email: str) -> str:
    """The plain-text STOP line and this person's unsubscribe link, as every campaign copy ends (Item 9). Also the
 footer of a quote follow-up (Ed's ruling, 2026-11-21)."""
    unsub = SMTP2GO_UNSUB_TOKEN if unsubscribe_mode() == "smtp2go" else (unsubscribe_url(email) or unsubscribe_mailto())
    return f"{STOP_LINE}\n{outbox.UNSUBSCRIBE_WORDS}: {unsub}"


def unsubscribe_headers(email: str) -> dict:
    """List-Unsubscribe (the mailto, plus the signed web link first when one is set) and the One-Click header."""
    headers = {"List-Unsubscribe": f"<{unsubscribe_mailto()}>"}
    web = unsubscribe_url(email)
    if web:
        headers["List-Unsubscribe"] = f"<{web}>, <{unsubscribe_mailto()}>"
        headers["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    return headers


def personalize(content: dict, name: str, email: str, context: Optional[dict] = None) -> dict:
    """One recipient's copy: every documented merge field filled in (email_merge), and a working way to stop the
 emails in both bodies. ``context`` adds the records the fields read from (customer, estimate, invoice). A
 field that cannot be filled stays as it is, so email_outbox.queue refuses the copy."""
    import email_merge

    ctx = merge_context(name, email, context)
    link = ctx["unsubscribe"]
    vals = email_merge.values(ctx)
    subject, _ = email_merge.fill(_legacy_tokens(content["subject"]), vals)
    text, _ = email_merge.fill(_legacy_tokens(content["text"]), vals)
    html, _ = email_merge.fill(_legacy_tokens(content["html"]), vals, html=True)
    service = unsubscribe_mode() == "smtp2go"
    # Item 9: the STOP reply and a separate unsubscribe link sit side by side. "reply STOP" is always the mailto;
    # "unsubscribe here" is the signed web link when one is set, else the same mailto (SMTP2GO's link in that mode).
    unsub = SMTP2GO_UNSUB_TOKEN if service else link
    if "stop" not in text.casefold():
        text = f"{text}\n\n{unsubscribe_text(email)}"
    if not re.search(r"\bSTOP\b|unsubscribe", re.sub(r"<[^>]+>", " ", html), re.IGNORECASE):
        before, after = STOP_LINE.split("reply STOP", 1)
        footer = (f'<p style="font-family:Arial, Helvetica, sans-serif;font-size:12px;color:#666666;margin:16px 32px;">'
                  f'{html_lib.escape(before)}<a href="{html_lib.escape(unsubscribe_mailto(), quote=True)}">reply STOP</a>'
                  f'{html_lib.escape(after)} Or <a href="{html_lib.escape(unsub, quote=True)}">unsubscribe here</a>.'
                  '</p>')
        html = re.sub(r"</body\s*>", footer + "</body>", html, count=1, flags=re.IGNORECASE) \
            if re.search(r"</body\s*>", html, re.IGNORECASE) else html + footer
    headers = unsubscribe_headers(email)
    return {"subject": subject, "text": text, "html": html, "headers": headers,
            "inline": content["inline"]}


# --- recipients ------------------------------------------------------------------------------------------------------

def _last_token(value: object) -> str:
    words = re.findall(r"[A-Za-z][A-Za-z'-]*", str(value or ""))
    return words[-1].casefold() if words else ""


def _counted_invoice(inv: dict) -> bool:
    """A paid, real invoice. A test invoice (T-...) or a void / refunded one does not count."""
    return (str(inv.get("status") or "").casefold() == "paid"
            and not str(inv.get("number") or "").upper().startswith("T-"))


def _invoice_customer(inv: dict, customers: list, by_last: dict) -> Optional[dict]:
    """The customer an invoice belongs to: the job folder linked on the customer, else the only last-name match."""
    key = str(inv.get("job_key") or "")
    hit = followups._linked_customer(key, customers)
    if hit is None:
        same = by_last.get(_last_token(key.split("_", 1)[0].replace("-", " ")), [])
        hit = same[0] if len(same) == 1 else None
    return hit


def _by_last(customers: list) -> dict:
    out: dict = {}
    for row in customers:
        out.setdefault(_last_token(row.get("name")), []).append(row)
    return out


def paid_job_customers(customers: list, invoice_rows: list) -> set[str]:
    """Names of customers with a paid invoice. A test invoice (T-...) or a void / refunded one does not count."""
    out: set[str] = set()
    by_last = _by_last(customers)
    for inv in invoice_rows or []:
        if not _counted_invoice(inv):
            continue
        hit = _invoice_customer(inv, customers, by_last)
        if hit is not None:
            out.add(str(hit.get("name") or ""))
    return out


# --- recipient filters ( session 2) -----------------------------------------------------------------------------

_STATE_ZIP = re.compile(r"^(?:[A-Za-z]{2}\.?)?\s*(?:\d{5}(?:-\d{4})?)?$")
_TRAILING_STATE_ZIP = re.compile(r"\s+[A-Za-z]{2}\.?\s*(?:\d{5}(?:-\d{4})?)?$|\s+\d{5}(?:-\d{4})?$")


def town_from_address(address: object) -> str:
    """The town in a stored address, or '' when there is none to read.

 Rule: split the address on commas. Drop trailing parts that are only a state abbreviation and / or a ZIP
 ("PA", "19103", "PA 19103"), and a state + ZIP stuck on the end of the last part ("Sampleville PA 19000"). What is
 left must be at least two parts (a street, then the town); the town is the last one, and it must have a letter
 and no digits. "100 Example St Ave, Philadelphia, PA 19103" and "100 Example St Ave, Philadelphia" are Philadelphia;
 "100 Example St Sampleville PA 19000" (no comma) and "Philadelphia" alone have no town.
 """
    parts = [" ".join(p.split()) for p in str(address or "").split(",")]
    parts = [p for p in parts if p]
    while len(parts) > 2 and _STATE_ZIP.match(parts[-1]):
        parts.pop()
    if len(parts) < 2:
        return ""
    town = parts[-1]
    if _STATE_ZIP.match(town):
        return ""
    town = _TRAILING_STATE_ZIP.sub("", town).strip()
    if not town or re.search(r"\d", town) or not re.search(r"[A-Za-z]", town):
        return ""
    return town


def last_job_dates(customers: list, invoice_rows: list) -> dict:
    """{customer name: "YYYY-MM-DD"} of each customer's newest job.

 Rule: the newest ``date`` on that customer's paid invoices (the same invoices ``paid_job_customers`` counts: no
 T-... test invoice, no void or refunded one). A customer with no paid invoice date uses the newest
 ``stage_history`` line that moved a job to Complete, when there is one. ``last_contact`` is not a job date.
 """
    out: dict = {}
    by_last = _by_last(customers)
    for inv in invoice_rows or []:
        if not _counted_invoice(inv):
            continue
        day = str(inv.get("date") or "")[:10]
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
            continue
        hit = _invoice_customer(inv, customers, by_last)
        if hit is not None:
            name = str(hit.get("name") or "")
            out[name] = max(out.get(name, ""), day)
    for row in customers or []:
        name = " ".join(str(row.get("name") or "").split())
        if not name or name in out:
            continue
        done = [str(line.get("date") or "")[:10] for line in (row.get("stage_history") or [])
                if isinstance(line, dict) and str(line.get("new_stage") or "").strip().casefold() == "complete"]
        done = [d for d in done if re.fullmatch(r"\d{4}-\d{2}-\d{2}", d)]
        if done:
            out[name] = max(done)
    return out


def _tags(row: dict) -> list:
    raw = row.get("tags")
    if isinstance(raw, list):
        return [" ".join(str(t).split()) for t in raw if str(t).strip()]
    return [t.strip() for t in str(raw or "").split(",") if t.strip()]


def all_tags(customers: list) -> list:
    """Every tag on these customers, once each, sorted (case does not count)."""
    seen: dict = {}
    for row in customers or []:
        for tag in _tags(row):
            seen.setdefault(tag.casefold(), tag)
    return sorted(seen.values(), key=str.casefold)


def apply_recipient_filters(recipients: dict, customers: list, invoice_rows: list, filters: Optional[dict] = None,
                            picked: Optional[list] = None) -> dict:
    """Narrow an eligible list (``pick_recipients``) by job type, town, last job date and tag, then a hand-pick.

 ``filters``: {"job_types": [..], "town": str, "since": "YYYY-MM-DD", "until": "YYYY-MM-DD", "tags": [..]};
 anything blank does not filter. A blank job type matches no job-type filter; a town is matched without case,
 as a whole name or part of one; a tag filter keeps people with any of the tags. ``picked`` is the hand-picked
 names (None keeps everyone left). Only people already in ``send`` can stay; everyone dropped here gets one
 reason in ``left_out``. Each kept person also carries job_type, town, last_job and tags for the screen.
 """
    filters = filters or {}
    by_name = {" ".join(str(r.get("name") or "").split()): r for r in customers or [] if isinstance(r, dict)}
    last = last_job_dates(customers, invoice_rows)
    kinds = {str(k).casefold() for k in filters.get("job_types") or [] if str(k).strip()}
    town = " ".join(str(filters.get("town") or "").split()).casefold()
    since = str(filters.get("since") or "")[:10]
    until = str(filters.get("until") or "")[:10]
    tags = {str(t).strip().casefold() for t in filters.get("tags") or [] if str(t).strip()}
    chosen = None if picked is None else {" ".join(str(n).split()) for n in picked}
    send: list = []
    left = list(recipients.get("left_out") or [])
    for person in recipients.get("send") or []:
        row = by_name.get(person["name"], {})
        info = {
            "job_type": str(row.get("job_type") or "").strip(),
            "town": town_from_address(row.get("address")),
            "last_job": last.get(person["name"], ""),
            "tags": _tags(row),
        }
        if kinds and info["job_type"].casefold() not in kinds:
            reason = "job type not picked"
        elif town and not info["town"]:
            reason = "no town in the address"
        elif town and town not in info["town"].casefold():
            reason = "town not picked"
        elif (since or until) and not info["last_job"]:
            reason = "no last job date"
        elif (since and info["last_job"] < since) or (until and info["last_job"] > until):
            reason = "last job date outside the range"
        elif tags and not tags & {t.casefold() for t in info["tags"]}:
            reason = "tag not picked"
        elif chosen is not None and person["name"] not in chosen:
            reason = "not picked"
        else:
            send.append({**person, **info})
            continue
        left.append({"name": person["name"], "reason": reason})
    counts: dict = {}
    for row in left:
        counts[row["reason"]] = counts.get(row["reason"], 0) + 1
    return {"send": send, "left_out": left, "counts": counts}


def lab_allow_list() -> set:
    """Test addresses that may bring one real customer into the lab picker. Never shown on screen."""
    return set(outbox.test_addresses())


def screen_customers(customers: list) -> list:
    """The customers the campaign picker may use on this screen.

 With the training board off (live), every customer. With it on (the lab), only training-board people (TEST and
 the example cast) plus a real customer whose email is on ``TRT_EMAIL_TEST_TO``: the rest of the real book is
 never listed or queued from the lab picker. ``lab_training`` is only read here; it is not changed, and the
 Customers page and Follow-ups drafts keep hiding real customers as before.
 """
    import lab_training

    if not lab_training.training_board_on():
        return list(customers or [])
    allow = lab_allow_list()
    out = []
    for row in customers or []:
        if not isinstance(row, dict):
            continue
        name = str(row.get("name") or "")
        emails = {outbox.clean_email(part) for part in re.split(r"[\s,;]+", str(row.get("email") or ""))} - {""}
        if lab_training.person_on_training_board(name) or (allow and emails & allow):
            out.append(row)
    return out


def pick_recipients(customers: list, invoice_rows: list, *, root: Optional[Path] = None,
                    filters: Optional[dict] = None, picked: Optional[list] = None, past_only: bool = True) -> dict:
    """Who gets the campaign, and why everyone else does not.

 Returns {"send": [{"name", "email"}], "left_out": [{"name", "reason"}], "counts": {reason: n}}. One reason per
 row, checked in this order: not a past customer, property manager, do-not-follow, unsubscribed, blank or
 invalid email, same email as an earlier row. TEST rows only go out in test-only mode. With ``filters`` or
 ``picked``, the eligible list is then narrowed by ``apply_recipient_filters``.
 """
    exclude = followups.load_settings(root=root).get("exclude")
    stopped = outbox.unsubscribed_emails(root=root)
    paid = paid_job_customers(customers, invoice_rows)
    send: list[dict] = []
    left: list[dict] = []
    seen: set[str] = set()

    def _is_test(name: str) -> bool:
        try:
            from test_paths import is_test_word
        except Exception:
            return False
        return bool(is_test_word(name))

    for row in sorted((r for r in customers or [] if isinstance(r, dict)),
                      key=lambda r: str(r.get("name") or "").casefold()):
        name = " ".join(str(row.get("name") or "").split())
        if not name:
            continue
        email = outbox.clean_email(followups.one_person_email(str(row.get("email") or ""), name))
        status = str(row.get("status") or "").strip().casefold()
        kind = str(row.get("customer_type") or "").strip().casefold()
        if past_only and status not in PAST_STATUSES and name not in paid:
            reason = "no completed or paid job"
        elif kind in PM_TYPES:
            reason = "property manager"
        elif followups.excluded_person(name, exclude):
            reason = "on the do-not-follow list"
        elif email and email in stopped:
            reason = "unsubscribed"
        elif not email:
            reason = "blank or invalid email"
        elif _is_test(name) and not outbox.test_only():
            reason = "test customer"
        elif email in seen:
            reason = "same email as another customer"
        else:
            seen.add(email)
            send.append({"name": name, "email": email})
            continue
        left.append({"name": name, "reason": reason})
    counts: dict = {}
    for row in left:
        counts[row["reason"]] = counts.get(row["reason"], 0) + 1
    out = {"send": send, "left_out": left, "counts": counts}
    if filters or picked is not None:
        out = apply_recipient_filters(out, customers, invoice_rows, filters, picked)
    return out


def _is_test_name(name: object) -> bool:
    try:
        from test_paths import is_test_word
    except Exception:
        return False
    return bool(is_test_word(name))


LAB_TEST_ONLY_REASON = "not a TEST customer (lab)"
NOT_INVOICE_OWNER_REASON = "not the invoice's customer"


def template_recipients(customers: list, invoice_rows: list, *, root: Optional[Path] = None,
                        content: Optional[dict] = None) -> dict:
    """ session 8: who a template campaign (a saved editor version, or a past-due) may go to.

 A template is not a past-customer campaign, so a paid or completed job is not required (a past-due goes to
 someone whose invoice is still open). Every other rule of pick_recipients stays: property manager,
 do-not-follow, unsubscribed, blank or invalid email, TEST only in test-only mode, one email per address. On the
 lab (training board on) only TEST customers are listed. An email with invoice fields lists only the invoice's
 own customer (it can never go to a list)."""
    import lab_training

    out = pick_recipients(customers, invoice_rows, root=root, past_only=False)
    keep, left = [], list(out["left_out"])
    lab = lab_training.training_board_on()
    owner = ""
    invoice_only = bool(content) and uses_invoice_tokens(content)
    if invoice_only:
        owner = invoice_owner((content.get("merge_context") or {}).get("invoice"), customers)
    #a picked estimate narrows the list to its own customer, whatever the text uses.
    estimate_used = bool(content) and bool((content.get("merge_context") or {}).get("estimate"))
    estimate_for = estimate_owner((content or {}).get("merge_context", {}).get("estimate")) if estimate_used else ""
    for person in out["send"]:
        if lab and not _is_test_name(person["name"]):
            left.append({"name": person["name"], "reason": LAB_TEST_ONLY_REASON})
        elif invoice_only and not _same_name(owner, person["name"]):
            left.append({"name": person["name"], "reason": NOT_INVOICE_OWNER_REASON})
        elif estimate_used and not _same_name(estimate_for, person["name"]):
            left.append({"name": person["name"], "reason": NOT_ESTIMATE_OWNER_REASON})
        else:
            keep.append(person)
    counts: dict = {}
    for row in left:
        counts[row["reason"]] = counts.get(row["reason"], 0) + 1
    return {"send": keep, "left_out": left, "counts": counts}


SCRATCH_ONLY_AS_TEST = "This is a test email, not a campaign. It can only be sent as a test."


def _template_refusal(content: dict, people: list) -> None:
    """ session 8: a campaign built from a template keeps the template's own queue rules. Its queue errors
 (placeholder text, a missing invoice amount, an unfilled field, "only as a test") refuse it before anything is
 recorded. The Test email may go only in test-only mode and only to TEST customers. On the lab, a template goes
 only to TEST customers. Raises CampaignError; returns None when it may go."""
    import lab_training

    key = str(content.get("source_key") or "")
    if not key:
        return
    if lab_training.training_board_on() and not all(_is_test_name(p["name"]) for p in people):
        raise CampaignError("On the lab a template goes only to TEST customers.")
    errors = [str(e) for e in content.get("queue_errors") or []]
    if key == "scratch_test":
        if not (outbox.test_only() and all(_is_test_name(p["name"]) for p in people)):
            raise CampaignError(SCRATCH_ONLY_AS_TEST + " Outside test-only mode, or to anyone but a TEST customer, "
                                "use Send a test to me.")
        errors = [e for e in errors if e != SCRATCH_ONLY_AS_TEST]
    if errors:
        raise CampaignError("Not queued: " + errors[0])


def recipient_id(campaign_id: str, email: str) -> str:
    return outbox.entry_id(outbox.TYPE_CAMPAIGN, campaign_id, email)


ALREADY_QUEUED = "already queued for this campaign"
ALREADY_SENT = "already sent this campaign"
#these rows never went and never will, so they do not block queueing the person again.
_FREE_STATES = ("Cancelled", "Skipped")


def _family_rows(campaign_id: str, root: Optional[Path]) -> list:
    """(address, state) for every non-test row of this campaign (any version): "waiting", or its sent-log status."""
    family = campaign_family(campaign_id)
    latest = outbox.status_by_id(root=root)
    out = []
    for row in outbox.load_outbox(root=root):
        if str(row.get("type") or "") != outbox.TYPE_CAMPAIGN or row.get("test_send") \
                or campaign_family(row.get("campaign_id")) != family:
            continue
        done = latest.get(str(row.get("id") or ""))
        out.append((outbox.clean_email(row.get("to")), "waiting" if done is None else str(done.get("status") or "")))
    return out


def drop_already_queued(recipients: dict, campaign_id: str, *, root: Optional[Path] = None) -> dict:
    """People this campaign already has a live email for come off ``send``, with one reason each.: a waiting email (queued or scheduled) blocks "already queued for this campaign"; one that went out or
 may have (Sent, Check, Failed) blocks "already sent this campaign", so nobody gets the same campaign twice. A
 Cancelled or Skipped email never went, so it does not block: that person can be queued again. Every version of
 a campaign counts as the same campaign ( session 4). A partial queue never locks the rest.
 """
    blocking: dict = {}
    for address, state in _family_rows(campaign_id, root):
        if not address or state in _FREE_STATES:
            continue
        reason = ALREADY_QUEUED if state == "waiting" else ALREADY_SENT
        if blocking.get(address) != ALREADY_QUEUED:
            blocking[address] = reason
    send: list = []
    left = list(recipients.get("left_out") or [])
    for person in recipients.get("send") or []:
        why = blocking.get(person["email"])
        if why:
            left.append({"name": person["name"], "reason": why})
        else:
            send.append(person)
    counts: dict = {}
    for row in left:
        counts[row["reason"]] = counts.get(row["reason"], 0) + 1
    return {"send": send, "left_out": left, "counts": counts}


def fresh_recipient_id(campaign_id: str, email: str, *, root: Optional[Path] = None) -> str:
    """recipient_id, or with "-2", "-3"... when that id was already used (a cancelled or skipped email that is
 being queued again). An id is never reused."""
    base = recipient_id(campaign_id, email)
    used = {str(r.get("id") or "") for r in outbox.load_outbox(root=root)} | set(outbox.status_by_id(root=root))
    key, n = base, 2
    while key in used:
        key, n = f"{base}-{n}", n + 1
    return key


# --- approve and queue -----------------------------------------------------------------------------------------------

def _state_path(root: Optional[Path]) -> Path:
    path = outbox.system_path(STATE_FILE, root)
    if path is None:
        raise CampaignError("Books folder is not set, so campaigns are off.")
    return path


def load_state(*, root: Optional[Path] = None) -> dict:
    path = outbox.system_path(STATE_FILE, root)
    if path is None or not path.is_file():
        return {"campaigns": {}}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"campaigns": {}}
    if not isinstance(raw, dict) or not isinstance(raw.get("campaigns"), dict):
        return {"campaigns": {}}
    return raw


_TOKEN_LEFT = re.compile(r"\{\{[^}]*\}\}")
SAMPLE_PERSON = {"name": "Pat Sample", "email": "customer@example.com"}


def preview(content: dict, recipients: dict, customers: Optional[list] = None,
            sample_person: Optional[dict] = None) -> dict:
    """What Ed sees before he approves: the count, one sample, the cap and how many business days it takes.

 The sample is built with queue_context, the same records approve / queue_one use, so it is the copy that would
 be queued for that person: ``sample_person`` when given (anyone on the list, queued or not: a preview is read
 only), else the first person on the list.: a sample never shows a raw {{field}}. With nobody to show,
 or a person whose copy would leave a field unfilled (so it cannot be queued for them), the sample is the
 made-up sample person with sample values ([sample invoice number], [sample amount]), and ``sample_values`` / ``sample_problems``
 say so."""
    people = recipients["send"]
    sample_to = sample_person or (people[0] if people else None)
    if sample_to is not None and _same_name(sample_to.get("name"), SAMPLE_PERSON["name"]) \
            and sample_to.get("email") == SAMPLE_PERSON["email"]:
        sample_to = None                      #: the made-up sample person gets sample values, no warning
    problems: list = []
    sample = None
    if sample_to:
        ctx = queue_context(content, sample_to, customers)
        copy = personalize(content, sample_to["name"], sample_to["email"], ctx)
        if _TOKEN_LEFT.search(f"{copy['subject']}\n{copy['text']}\n{copy['html']}"):
            problems = merge_problems(content, sample_to["name"], sample_to["email"], ctx)
            # a real person's copy is never shown with made-up values (no Q-0000 or $N for
            # them) and never with a raw {{field}}: a field it lacks reads "[no estimate number]" and the warning
            # says it cannot be queued.
            sample = {**copy, **{k: show_missing(copy[k]) for k in ("subject", "text", "html")}}
        else:
            sample = copy
    sample_values = sample is None
    if sample is None:
        shown = sample_to or SAMPLE_PERSON
        fake = sample_context(content.get("merge_context"))
        fake.setdefault("invoice", dict(SAMPLE_INVOICE))           # every record field shows a sample value
        fake.setdefault("estimate", dict(SAMPLE_ESTIMATE))
        sample = personalize(content, shown["name"], shown["email"], fake)
        sample_to = shown
    cap = outbox.daily_cap(outbox.TYPE_CAMPAIGN)
    limits = outbox.plan_limits()
    window = outbox.send_window()
    return {
        "campaign_id": content["campaign_id"],
        "subject": content["subject"],
        "count": len(people),
        "left_out": dict(recipients["counts"]),
        "sample_name": sample_to["name"],
        "sample_subject": show_missing(sample["subject"]),
        "sample_values": sample_values,
        "sample_problems": problems,
        "sample_text": sample["text"],
        "sample_html": sample["html"],
        "sample_html_screen": _screen_html(sample),
        "sample_images": preview_images(sample),
        "unsubscribe_mode": unsubscribe_mode(),
        "daily_cap": cap,
        "plan_limits": limits,
        "window": window,
        "business_days": outbox.days_to_send(len(people)),
        "over_month_limit": bool(limits["monthly"]) and len(people) > limits["monthly"],
        "test_only": outbox.test_only(),
        "test_to": ", ".join(outbox.test_addresses()) if outbox.test_only() else "",
        "notes": list(content.get("notes") or []),
        "invoice_block": INVOICE_ONE_PERSON if uses_invoice_tokens(content) and len(people) > 1 else "",
    }


def _screen_html(copy: dict) -> str:
    """The sample for the approval screen: the same HTML with the inline picture shown from its own bytes."""
    out = str(copy.get("html") or "")
    for item in copy.get("inline") or []:
        out = out.replace(f"cid:{item['filename']}", f"data:{item['mimetype']};base64,{item['data_b64']}")
    body = re.search(r"<body[^>]*>(.*)</body>", out, re.IGNORECASE | re.DOTALL)
    return body.group(1) if body else out


def preview_images(copy: dict) -> list[dict]:
    """Decoded inline images for on-screen preview (st.image).

 Streamlit's st.html runs DOMPurify, which strips data: URIs from <img> tags. Returning raw bytes lets the page
 show inline photos with st.image without loosening HTML sanitization, while outbound sends keep cid: + inline.
 """
    out: list[dict] = []
    for item in copy.get("inline") or []:
        if not isinstance(item, dict):
            continue
        raw_b64 = str(item.get("data_b64") or "").strip()
        if not raw_b64:
            continue
        try:
            blob = base64.b64decode(raw_b64)
        except Exception:
            continue
        if not blob:
            continue
        out.append({
            "filename": str(item.get("filename") or ""),
            "mimetype": str(item.get("mimetype") or ""),
            "bytes": blob,
        })
    return out


def _record_batch(content: dict, when: datetime, people: list, queued: int, *, root: Optional[Path],
                  plan: Optional[dict] = None) -> None:
    """Keep a line per queue press. The campaign stays open: later presses can queue the people left."""
    state = load_state(root=root)
    saved = state["campaigns"].setdefault(content["campaign_id"], {
        "subject": content["subject"],
        "folder": content["folder"],
        "digest": content["digest"],
        "approved_at": when.isoformat(timespec="seconds"),
        "recipients": 0,
        "queued": 0,
        "daily_cap": outbox.daily_cap(outbox.TYPE_CAMPAIGN),
        "test_only": outbox.test_only(),
    })
    saved["recipients"] = int(saved.get("recipients") or 0) + len(people)
    saved["queued"] = int(saved.get("queued") or 0) + int(queued)
    saved.setdefault("batches", []).append({
        "at": when.isoformat(timespec="seconds"),
        "people": len(people),
        "queued": int(queued),
        "names": [p["name"] for p in people][:500],
        "test_only": outbox.test_only(),
        "send_at": plan["send_at"].isoformat(timespec="minutes") if plan else "",
    })
    followup_store.put_json(_state_path(root), state)


def person_context(person: dict, customers: Optional[list] = None) -> dict:
    """The records one person's merge fields read from: their customer row (by name), read only."""
    name = " ".join(str(person.get("name") or "").split())
    row = next((r for r in customers or [] if " ".join(str(r.get("name") or "").split()) == name), {})
    return {"customer": row} if row else {}


# Per-person keys merge_context sets itself; a template's records never stand in for them.
_PERSON_KEYS = ("name", "email", "unsubscribe")

# Add-on (d), session 7: an invoice belongs to one customer. Its number, open balance and due date fill in only
# for that customer, and an email that uses them can never go to a list.
INVOICE_TOKENS = ("invoice_number", "open_balance", "due_date")
INVOICE_ONE_PERSON = ("Invoice fields ({{invoice_number}}, {{open_balance}}, {{due_date}}) fill in only for the one "
                      "customer the invoice belongs to. Queue it for that customer with Queue this one; it cannot go "
                      "to a list.")


def _same_name(a: object, b: object) -> bool:
    left = " ".join(str(a or "").split()).casefold()
    return bool(left) and left == " ".join(str(b or "").split()).casefold()


def invoice_owner(row: Optional[dict], customers: Optional[list] = None) -> str:
    """The customer an invoice belongs to, found the way the app already finds it (read only), or ''.

 Real invoice-book rows carry job_key / job_number / work, not a name. So: the customer whose estimate link
 points at the invoice's job folder, else the only customer whose last name matches the job_key
 (_invoice_customer, the same lookup paid_job_customers uses). No match, or more than one, is ''. A
 customer_name / customer / name on the row is used only when that lookup finds no one."""
    rec = dict(row or {})
    if customers:
        hit = _invoice_customer(rec, list(customers), _by_last(list(customers)))
        if hit is not None:
            return " ".join(str(hit.get("name") or "").split())
    return " ".join(str(rec.get("customer_name") or rec.get("customer") or rec.get("name") or "").split())


# (session 8): the made-up "Sample person" never sees a real invoice or estimate. Their preview and the "Send
# a test to me" copy use these clearly fake records; the real ones fill in only for the customer they belong to.
SAMPLE_INVOICE = {"number": "0000", "date": "2026-01-01", "status": "open", "amount": 0.0, "amount_paid": 0.0,
                  "sample": True}
SAMPLE_ESTIMATE = {"quote_number": "", "total": None, "sample": True}     # shown as "[sample estimate number]"
SAMPLE_VALUES_NOTE = ("Sample person: invoice and estimate fields show what goes there ([sample invoice number], "
                      "[sample amount], [sample estimate number]), not a real record. Real numbers fill in only for "
                      "the customer they belong to (Preview for).")


def sample_context(context: Optional[dict]) -> dict:
    """``context`` for the made-up sample person: any real invoice or estimate is swapped for the sample record."""
    ctx = dict(context or {})
    if ctx.get("invoice"):
        ctx["invoice"] = dict(SAMPLE_INVOICE)
        ctx.pop("invoice_rows", None)
    if ctx.get("estimate"):
        ctx["estimate"] = dict(SAMPLE_ESTIMATE)
    return ctx


def has_sample_records(context: Optional[dict]) -> bool:
    ctx = dict(context or {})
    return bool(ctx.get("invoice") or ctx.get("estimate"))


ESTIMATE_TOKENS = ("estimate_number", "estimate_total")
NOT_ESTIMATE_OWNER_REASON = "not the estimate's customer"


def estimate_owner(row: Optional[dict]) -> str:
    """The customer a saved estimate record names (read only), or ''."""
    return " ".join(str((row or {}).get("customer_name") or "").split())


def uses_estimate_tokens(content: dict) -> bool:
    import email_merge

    used = email_merge.tokens_in(*(_legacy_tokens(content.get(k)) for k in ("subject", "text", "html")))
    return any(name in used for name in ESTIMATE_TOKENS)


def show_missing(text: object) -> str:
    """Every raw {{field}} left in a copy, as "[no estimate number]" (display only; nothing is sent this way)."""
    import email_merge

    def _label(m: re.Match) -> str:
        name = email_merge.canonical(m.group(1))
        spec = email_merge.CATALOG.get(name)
        return f"[no {spec['label'].casefold()}]" if spec else "[unknown field]"

    return email_merge.TOKEN_RE.sub(_label, str(text or ""))


def display_subject(content: dict, recipients: Optional[dict] = None, customers: Optional[list] = None) -> str:
    """The subject for the card's heading and button labels ( / ). For an invoice or estimate email with
 its own customer on the list: that customer's subject, e.g. "Your estimate Q-26-901" (a missing field reads
 "[no estimate number]", never a made-up value). Otherwise the sample person's subject (sample values)."""
    ctx = dict(content.get("merge_context") or {})
    people = list((recipients or {}).get("send") or [])
    if (ctx.get("invoice") or ctx.get("estimate")) and people:
        person = people[0]
        try:
            copy = personalize(content, person["name"], person["email"], queue_context(content, person, customers))
        except Exception:
            return sample_subject(content)
        return show_missing(copy["subject"])
    return sample_subject(content)


def sample_subject(content: dict) -> str:
    """: the subject as the made-up sample person gets it: every record field shows a sample value
 ([sample invoice number], [sample amount]; ), never a raw {{field}}."""
    fake = sample_context(content.get("merge_context"))
    fake.setdefault("invoice", dict(SAMPLE_INVOICE))
    fake.setdefault("estimate", dict(SAMPLE_ESTIMATE))
    try:
        return personalize(content, SAMPLE_PERSON["name"], SAMPLE_PERSON["email"], fake)["subject"]
    except Exception:
        return str(content.get("subject") or "")


def uses_invoice_tokens(content: dict) -> bool:
    import email_merge

    used = email_merge.tokens_in(*(_legacy_tokens(content.get(k)) for k in ("subject", "text", "html")))
    return any(name in used for name in INVOICE_TOKENS)


def queue_context(content: dict, person: dict, customers: Optional[list] = None) -> dict:
    """The one merge context for a person's queued copy, the approval sample and the editor preview: the records the
 template carries (content["merge_context"]: an invoice, an estimate) under the person's own customer row. The
 person's row wins on "customer" (a template carries "customer": {})."""
    ctx = {k: v for k, v in dict(content.get("merge_context") or {}).items() if k not in _PERSON_KEYS}
    if ctx.get("invoice") and not _same_name(invoice_owner(ctx["invoice"], customers), person.get("name")):
        ctx.pop("invoice")                    # (d) someone else's invoice never fills in here
        ctx.pop("invoice_rows", None)
    if ctx.get("estimate") and not ctx["estimate"].get("sample") \
            and not _same_name(estimate_owner(ctx["estimate"]), person.get("name")):
        # session 8 nit: a saved estimate fills in only for the customer it names; one with no customer
        # name fills in for no one (never for the whole list).
        ctx.pop("estimate")
    ctx.update(person_context(person, customers))
    return ctx


def merge_blockers(content: dict, people: list, customers: Optional[list] = None) -> list:
    """ session 6: [{"name", "problems"}] for everyone whose copy would read wrong or keep an unfilled field."""
    out = []
    for person in people:
        problems = merge_problems(content, person["name"], person["email"], queue_context(content, person, customers))
        if problems:
            out.append({"name": person["name"], "problems": problems})
    return out


def _merge_refusal(blocked: list) -> CampaignError:
    import email_merge

    first = blocked[0]
    more = f" {len(blocked) - 1} more people have the same kind of problem." if len(blocked) > 1 else ""
    return CampaignError("Not queued: " + email_merge.describe(first["problems"], first["name"]) + "." + more
                         + " Fix it in the editor and look at the preview again.")


def _queue_people(content: dict, people: list, when: datetime, *, root: Optional[Path],
                  customers: Optional[list] = None, plan: Optional[dict] = None) -> tuple[int, list, list]:
    queued, ids, not_queued = 0, [], []
    timing = {} if not plan else {"send_at": plan["send_at"].isoformat(timespec="minutes"),
                                  "send_at_picked": plan["picked"].isoformat(timespec="minutes"),
                                  "schedule_note": plan["note"]}
    for person in people:
        ctx = queue_context(content, person, customers)
        copy = personalize(content, person["name"], person["email"], ctx)
        key = fresh_recipient_id(content["campaign_id"], person["email"], root=root)
        invoice = {}
        if ctx.get("invoice") and uses_invoice_tokens(content):
            import invoice_book

            # Session 8: the invoice this copy was filled from, checked again by the sender at send time.
            left = invoice_book.remaining_balance(ctx["invoice"])
            invoice = {"invoice_number": str(ctx["invoice"].get("number") or ""),
                       "open_balance": f"{float(left):.2f}" if left is not None else ""}
        result = outbox.queue({
            "id": key,
            "type": outbox.TYPE_CAMPAIGN,
            "to": person["email"],
            "customer_name": person["name"],
            "campaign_id": content["campaign_id"],
            "approved_on": when.date().isoformat(),
            **copy,
            **timing,
            **invoice,
            "approved": True,                  #: only approve / queue_one, after the tick, set it
        }, now=when, root=root)
        if result["queued"]:
            queued += 1
            ids.append(key)
        else:
            not_queued.append({"name": person["name"], "reason": result["reason"]})
    return queued, ids, not_queued


def _plan(send_at: Optional[datetime], now: Optional[datetime]) -> Optional[dict]:
    """ session 7: Ed's picked time as outbox.schedule_time uses it (snapped into the window, with a note), or
 None to send as soon as the window and the cap allow."""
    if send_at is None:
        return None
    try:
        return outbox.schedule_time(send_at, now)
    except outbox.EmailOutboxError as exc:
        raise CampaignError(str(exc)) from exc


# (session 8 retest): the approval is enforced here, on every campaign choice (the saved campaign, a
# past-due, any template) and for queue and schedule alike, not only by a disabled button.
APPROVAL_NEEDED = "Tick “I have read the sample” first. Nothing was queued or scheduled."
STALE_APPROVAL = ("The email or the list of people changed since “I have read the sample” was ticked (another "
                  "campaign, version, record or list). Read the sample, check who is on the list and tick it again. "
                  "Nothing was queued or scheduled.")


def approval_token(content: dict, people: Optional[list] = None) -> str:
    """: what a tick of "I have read the sample" approves: this campaign id, this exact subject, text and HTML,
 and the records it fills from (invoice, estimate). approve / queue_one take it as ``confirmed`` and refuse a
 tick given for anything else.

 Pre-live smoke finding 2 (Nov 20, 2026): a whole-campaign tick is also for the exact list of people it was
 given for. With ``people`` (the list on screen, [{"name", "email"}]) the token covers who they are, so one
 person added, removed or filtered is a different token. approve needs this one."""
    ctx = dict(content.get("merge_context") or {})
    records = {k: ctx.get(k) for k in ("invoice", "estimate") if ctx.get(k)}
    parts = [str(content.get("campaign_id") or ""), str(content.get("subject") or ""),
             str(content.get("text") or ""), str(content.get("html") or ""), records]
    if people is not None:
        parts.append(sorted((outbox.clean_email(p.get("email")), " ".join(str(p.get("name") or "").split()))
                            for p in people))
    raw = json.dumps(parts, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _check_approval(content: dict, confirmed: object, people: Optional[list] = None) -> None:
    """``people`` given (approve): the tick must be for this copy and exactly these people."""
    if not confirmed:
        raise CampaignError(APPROVAL_NEEDED)
    if confirmed != approval_token(content, people):
        raise CampaignError(STALE_APPROVAL)


def approve(content: dict, recipients: dict, *, approved_count: int, now: Optional[datetime] = None,
            root: Optional[Path] = None, customers: Optional[list] = None,
            send_at: Optional[datetime] = None, confirmed: object = "") -> dict:
    """Ed's "Queue campaign". Queues one email per recipient. Nothing is queued before this, and nothing is sent here.

 ``recipients`` is the (filtered, hand-picked) list Ed saw. People this campaign already queued are left out
 (never queued twice). ``approved_count`` is the count Ed saw for the rest; if it changed, nothing is queued and
 he looks again. Queueing part of a list never locks the campaign: the others can be queued later.
 """
    # the tick, for this exact copy, and (smoke finding 2) for exactly this list of people.
    _check_approval(content, confirmed, list(recipients.get("send") or []))
    if not outbox.campaign_send_on():
        raise CampaignError("Campaign sending is switched off on this computer.")
    if outbox.has_placeholder(content.get("subject"), content.get("text"), content.get("html")):
        raise CampaignError("This email still has placeholder text that is not approved. It cannot be queued; a "
                            "test send to the test inbox is allowed.")
    if not list(recipients["send"]):
        raise CampaignError("No one is on the list for this campaign.")
    campaign_id = content["campaign_id"]
    people = list(drop_already_queued(recipients, campaign_id, root=root)["send"])
    if not people:
        raise CampaignError("Everyone on this list is already queued for this campaign. No one is queued twice.")
    if int(approved_count) != len(people):
        raise CampaignError("The recipient list changed since you looked. Check the count and queue again.")
    if uses_invoice_tokens(content) and len(people) > 1:
        raise CampaignError(INVOICE_ONE_PERSON)
    _template_refusal(content, people)
    blocked = merge_blockers(content, people, customers)
    if blocked:
        raise _merge_refusal(blocked)          # before anything is recorded or queued
    plan = _plan(send_at, now)
    when = now or datetime.now()
    # The press is on the record first, so a crash part way never leaves a queue nobody approved.
    _record_batch(content, when, people, 0, root=root, plan=plan)
    queued, ids, not_queued = _queue_people(content, people, when, root=root, customers=customers, plan=plan)
    state = load_state(root=root)
    saved = state["campaigns"][campaign_id]
    saved["queued"] = int(saved.get("queued") or 0) + queued
    saved["batches"][-1]["queued"] = queued
    followup_store.put_json(_state_path(root), state)
    return {"campaign_id": campaign_id, "queued": queued, "ids": ids, "not_queued": not_queued, "schedule": plan}


def queue_one(content: dict, recipients: dict, name: str, *, now: Optional[datetime] = None,
              root: Optional[Path] = None, customers: Optional[list] = None,
              send_at: Optional[datetime] = None, confirmed: object = "") -> dict:
    """Queue this campaign for one person on the list Ed sees. Sends nothing.

 The email then goes out like any other queued email: "Send this one now" in Email history (``outbox.send_one``,
 ``email_outbox.py --once --id``) or the next send run. The rest of the campaign stays queueable.
 Returns {"id", "queued", "reason"}.
 """
    _check_approval(content, confirmed)        # /: the tick, for this exact copy
    if not outbox.campaign_send_on():
        raise CampaignError("Campaign sending is switched off on this computer.")
    if outbox.has_placeholder(content.get("subject"), content.get("text"), content.get("html")):
        raise CampaignError("This email still has placeholder text that is not approved. It cannot be queued.")
    who = " ".join(str(name or "").split())
    person = next((p for p in recipients.get("send") or [] if p["name"] == who), None)
    if person is None:
        raise CampaignError("That person is not on the list for this campaign.")
    key = fresh_recipient_id(content["campaign_id"], person["email"], root=root)
    check = drop_already_queued({"send": [person]}, content["campaign_id"], root=root)
    if not check["send"]:
        return {"id": key, "queued": False, "reason": check["left_out"][-1]["reason"]}
    _template_refusal(content, [person])
    blocked = merge_blockers(content, [person], customers)
    if blocked:
        raise _merge_refusal(blocked)          # before anything is recorded or queued
    plan = _plan(send_at, now)
    when = now or datetime.now()
    _record_batch(content, when, [person], 0, root=root, plan=plan)
    queued, ids, not_queued = _queue_people(content, [person], when, root=root, customers=customers, plan=plan)
    state = load_state(root=root)
    saved = state["campaigns"][content["campaign_id"]]
    saved["queued"] = int(saved.get("queued") or 0) + queued
    saved["batches"][-1]["queued"] = queued
    followup_store.put_json(_state_path(root), state)
    return {"id": key, "queued": bool(queued), "reason": not_queued[0]["reason"] if not_queued else "",
            "schedule": plan if queued else None}


def progress(campaign_id: str, *, root: Optional[Path] = None) -> dict:
    """Counts for one campaign (every version of it) from the outbox and the sent log. Test sends do not count."""
    out = {"queued": 0, outbox.SENT: 0, outbox.FAILED: 0, outbox.CHECK: 0, outbox.SKIPPED: 0, "waiting": 0}
    latest = outbox.status_by_id(root=root)
    family = campaign_family(campaign_id)
    for row in outbox.load_outbox(root=root):
        if row.get("test_send") or campaign_family(row.get("campaign_id")) != family:
            continue
        out["queued"] += 1
        done = latest.get(str(row.get("id") or ""))
        if done is None:
            out["waiting"] += 1
        else:
            status = outbox.CHECK if done.get("status") == outbox.SENDING else str(done.get("status") or "")
            if status in out:
                out[status] += 1
    return out


def names_for_email(email: str, customers: list) -> list[str]:
    """Customer names that use this address (for an unsubscribe)."""
    address = outbox.clean_email(email)
    if not address:
        return []
    return [str(r.get("name") or "") for r in customers or []
            if address in {outbox.clean_email(part) for part in re.split(r"[\s,;]+", str(r.get("email") or ""))}]
