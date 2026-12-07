""" session 4: edit a campaign in the app, preview it exactly as it goes out, and send a test to Ed.

The campaign folder (``TRT_CAMPAIGN_DIR``: subject.txt, the html / txt pair, one picture) is never written. Saving
writes a new numbered version folder under the books ``_SYSTEM/email-campaign-versions/<campaign>/`` (v0001,
v0002,...) and records which one is current in ``current.json`` there. With no saved version the folder itself is
used, exactly as before.

Every version keeps the campaign's "family" name, so a person queued for any version is never queued again for an
edited one. Emails already in the outbox hold their own copy of the subject and body, so an edit never changes
them; only new queues use the new version.

"Send a test to me" puts one test email in the outbox and sends it by id through the normal sender: the send
switches, business hours, caps, open Checks and the unsubscribe recheck all apply. A test email goes only to
``TRT_EMAIL_TEST_TO`` and always carries [TEST], in every mode.
"""

from __future__ import annotations

import base64
import html as html_lib
import json
import re
import shutil
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

import email_campaign as campaign
import email_outbox as outbox
import followup_store

VERSIONS_DIR = "email-campaign-versions"
CURRENT_FILE = "current.json"
HTML_NAME = "email.html"
TEXT_NAME = "email.txt"
SAMPLE_NAME = "Pat Sample"
SAMPLE_EMAIL = "pat.sample@example.com"
TEST_SEND_NAME = "Test send"

_BUTTON = re.compile(r"<a\b[^>]*\bdata-trt-button\b[^>]*>.*?</a>", re.IGNORECASE | re.DOTALL)
_HREF_IN = re.compile(r"""\bhref\s*=\s*(["'])(.*?)\1""", re.IGNORECASE | re.DOTALL)
_TEXT_BUTTON = re.compile(r"^\[button\] .*$", re.MULTILINE)
_SPAM_WORDS = re.compile(r"\b(?:free|act now|guarantee[d]?|winner|cash bonus|risk[- ]free|100% free|click here|"
                         r"limited time|urgent)\b", re.IGNORECASE)


class EditorError(Exception):
    """The campaign could not be saved or tested. Nothing was saved, queued or sent."""


# --- where versions live ---------------------------------------------------------------------------------------------

def _family_dir(family: str, root: Optional[Path]) -> Path:
    base = outbox.system_path(VERSIONS_DIR, root)
    if base is None:
        raise EditorError("Books folder is not set, so campaign versions are off.")
    return base / campaign.family_slug(family)


def current_version(family: str, *, root: Optional[Path] = None) -> dict:
    """{"version": "v0002", "folder": path, "saved_at":..., "versions": [...]} or {} when none is saved."""
    try:
        path = _family_dir(family, root) / CURRENT_FILE
    except EditorError:
        return {}
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or not str(data.get("folder") or "").strip() or not data.get("version"):
        return {}                                      # back on the campaign folder (use_version(family, ""))
    return data if Path(str(data["folder"])).is_dir() else {}


def _raw_current(family: str, root: Optional[Path]) -> dict:
    try:
        path = _family_dir(family, root) / CURRENT_FILE
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (EditorError, OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def use_version(family: str, version: str = "", *, now: Optional[datetime] = None,
                root: Optional[Path] = None) -> dict:
    """Make one saved version current, or with ``version=""`` go back to the campaign folder itself (the version
 before v0001). Nothing is deleted: every version folder and the version list stay. Queued emails are not changed.
 """
    record = _raw_current(family, root)
    home = _family_dir(family, root)
    if version:
        folder = home / version
        if not folder.is_dir():
            raise EditorError(f"There is no saved version {version}.")
        record.update({"version": version, "folder": str(folder)})
    else:
        record.update({"version": "", "folder": ""})
    record["family"] = campaign.family_slug(family)
    record["switched_at"] = (now or datetime.now()).isoformat(timespec="seconds")
    followup_store.put_json(home / CURRENT_FILE, record)
    return record


def active_folder(*, root: Optional[Path] = None) -> tuple[Optional[Path], str]:
    """(the folder to load, the campaign family). The current saved version, else TRT_CAMPAIGN_DIR itself."""
    source = campaign.content_dir()
    if source is None:
        return None, ""
    family = campaign.family_slug(source.name)
    saved = current_version(family, root=root)
    return (Path(saved["folder"]) if saved else source), family


def load_active(*, root: Optional[Path] = None) -> dict:
    folder, family = active_folder(root=root)
    if folder is None:
        raise campaign.CampaignError("No campaign folder is set on this computer (TRT_CAMPAIGN_DIR).")
    saved = current_version(family, root=root)
    content = campaign.load_content(folder, family=family, require_image=bool(saved.get("image_required", True)))
    content["version"] = str(saved.get("version") or "")
    return content


# --- fields <-> content ----------------------------------------------------------------------------------------------

def fields_from_content(content: dict) -> dict:
    """What the editor starts from: what goes out today (working notes already left out, greeting in place)."""
    image = (content.get("inline") or [{}])[0]
    name = str(image.get("filename") or "")
    page = str(content.get("html") or "").replace(f"cid:{name}", name) if name else str(content.get("html") or "")
    button = _BUTTON.search(page)
    text_body = str(content.get("text") or "")
    button_text, button_link = "", ""
    if button:
        href = _HREF_IN.search(button.group(0))
        button_link = html_lib.unescape(href.group(2)) if href else ""
        button_text = html_lib.unescape(re.sub(r"<[^>]+>", "", button.group(0))).strip()
        page = _BUTTON.sub("", page, count=1)
        text_body = _TEXT_BUTTON.sub("", text_body).strip()
    return {
        "subject": str(content.get("subject") or ""),
        "text": text_body,
        "html": page,
        "button_text": button_text,
        "button_link": button_link,
        "image_name": name,
        "image_b64": str(image.get("data_b64") or ""),
        "image_required": bool(name),
    }


def _button_html(text: str, link: str) -> str:
    return (f'<a data-trt-button="1" href="{html_lib.escape(link, quote=True)}" style="display:inline-block;'
            'padding:12px 22px;background-color:#1F3A5F;color:#ffffff;font-family:Arial, Helvetica, sans-serif;'
            f'font-size:16px;font-weight:bold;text-decoration:none;border-radius:4px;">{html_lib.escape(text)}</a>')


def with_button(fields: dict) -> tuple[str, str]:
    """(html, text) with the button. In the HTML it goes after the first paragraph; in the text, as its own line."""
    page, text = str(fields.get("html") or ""), str(fields.get("text") or "").strip()
    label, link = " ".join(str(fields.get("button_text") or "").split()), str(fields.get("button_link") or "").strip()
    if not (label and link):
        return page, text
    block = f'<p style="margin:0 0 24px 0;">{_button_html(label, link)}</p>'
    end = re.search(r"</p\s*>", page, re.IGNORECASE)
    page = page[:end.end()] + block + page[end.end():] if end else page + block
    return page, f"{text}\n\n[button] {label}: {link}"


# --- validation ------------------------------------------------------------------------------------------------------

def _visible(page: str) -> str:
    return " ".join(html_lib.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"<(script|style)\b.*?</\1>", " ", page,
                                                                       flags=re.IGNORECASE | re.DOTALL))).split())


def _bad_link(url: str) -> bool:
    url = html_lib.unescape(url).strip()
    if not url or url.startswith(("cid:", "#")):
        return False
    if url.startswith("mailto:"):
        return not re.fullmatch(r"mailto:[^@\s]+@[^@\s]+\.[^@\s?]+(\?\S*)?", url)
    if re.search(r"\{\{|%%", url):
        return False                                   # a placeholder filled at send time
    return not re.fullmatch(r"https://[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?::\d+)?(?:[/?#][^\s\"'<>]*)?", url)


REFERRAL_V8_WARNING = ("The text in the editor does not have the approved referral copy (v8). Save a new version "
                       "with the approved copy, or put the v8 paragraph back before saving.")


def has_referral_v8(fields: dict) -> bool:
    """A7 (Nov 20, 2026): the editor's own text, checked as it is typed and before save. True for anything that is
 not a referral email, and for a referral whose plain text still has Ed's approved v8 paragraph word for word."""
    import email_templates

    if "referral" not in str(fields.get("family") or ""):
        return True
    return email_templates.referral_has_v8({"text": fields.get("text")})


def validate(fields: dict, image: Optional[bytes] = None) -> dict:
    """{"errors": [...], "warnings": [...]}. Any error blocks saving and the test send.

 Errors: an empty subject, plain-text body or HTML body; a broken link (not https, not a real address, a space,
 a link shortener); a button with text but no link (or the other way); no picture or one over 2 MB; working-note
 words a customer would read; and a rendered email without the STOP line, the unsubscribe link or the
 List-Unsubscribe header. Warnings: an all-caps subject, several exclamation marks, and common spam words.
 """
    errors: list[str] = []
    warnings: list[str] = []
    subject = " ".join(str(fields.get("subject") or "").split())
    if not campaign.strip_test_tag(subject):
        errors.append("The subject is empty.")
    if not str(fields.get("text") or "").strip():
        errors.append("The plain-text body is empty.")
    if not _visible(str(fields.get("html") or "")):
        errors.append("The HTML body is empty.")
    label, link = str(fields.get("button_text") or "").strip(), str(fields.get("button_link") or "").strip()
    if bool(label) != bool(link):
        errors.append("The button needs both its text and its link.")
    page, text = with_button(fields)
    links = [m.group(2) for m in _HREF_IN.finditer(page)] + re.findall(r"https?://[^\s<>\"')]+", text)
    for url in links:
        if _bad_link(url):
            errors.append(f"This link is broken or not https: {html_lib.unescape(url).strip()[:80]}")
    try:
        campaign._link_notes(page + "\n" + text)
    except campaign.CampaignError as exc:
        errors.append(str(exc))
    blob = image if image is not None else base64.b64decode(str(fields.get("image_b64") or "") or b"")
    if not blob and fields.get("image_required", True):
        errors.append("There is no picture.")
    elif len(blob) > campaign.MAX_IMAGE_BYTES:
        errors.append("The picture is over 2 MB. Use a smaller one.")
    if re.search(r"\bDRAFT\b|do not send", _visible(page) + " " + text, re.IGNORECASE):
        errors.append("A working note (DRAFT / do not send) is in the email. Take it out.")
    import email_merge

    for name in email_merge.unknown_tokens(subject, text, page):
        # session 6: only the documented merge fields; anything else in {{ }} would go out as typed.
        errors.append(f"{{{{{name}}}}} is not a documented merge field. Use the merge field picker.")
    merge_issues: list = []
    if not errors:
        try:
            content = build_content(fields, blob, family="validate")
        except (campaign.CampaignError, EditorError) as exc:
            errors.append(str(exc))
        else:
            context = dict(fields.get("merge_context") or {})
            copy = campaign.personalize(content, SAMPLE_NAME, SAMPLE_EMAIL, context)
            invoice_only = campaign.uses_invoice_tokens(content)
            customers = list(fields.get("merge_customers") or [])     # the page's customer list, read only
            owner = campaign.invoice_owner(context.get("invoice"), customers)
            if invoice_only:
                # (d) Invoice fields are for the invoice's own customer: one clear line instead of one per person.
                warnings.append(campaign.INVOICE_ONE_PERSON + (f" This invoice is {owner}'s." if owner else
                                " This invoice record does not name its customer, so it fills in for no one."))
            for who, mail, ctx in [(SAMPLE_NAME, SAMPLE_EMAIL, context)] + list(fields.get("merge_people") or []):
                if invoice_only and who != SAMPLE_NAME and not campaign._same_name(owner, who):
                    continue
                # The same context the queue uses (campaign.queue_context): the template's records, then the
                # person's own row.
                ctx = {**campaign.queue_context({"merge_context": context}, {"name": who}, customers), **(ctx or {})}
                problems = campaign.merge_problems(content, who, mail, ctx)
                if problems:
                    merge_issues.append(f"Not queueable: {email_merge.describe(problems, who)}.")
            if "STOP" not in copy["text"] or not re.search(r"\bSTOP\b|unsubscribe", _visible(copy["html"]), re.I):
                errors.append("The email has no STOP / unsubscribe line.")
            if "List-Unsubscribe" not in copy["headers"]:
                errors.append("The email has no List-Unsubscribe header.")
    letters = [c for c in campaign.strip_test_tag(subject) if c.isalpha()]
    if len(letters) >= 8 and sum(c.isupper() for c in letters) / len(letters) > 0.7:
        warnings.append("The subject is mostly capital letters. Spam filters dislike that.")
    marks = (subject + " " + text).count("!")
    if marks >= 3 or "!!" in subject + text:
        warnings.append("Several exclamation marks. Spam filters dislike that.")
    words = sorted({m.group(0).casefold() for m in _SPAM_WORDS.finditer(subject + " " + text)})
    if words:
        warnings.append("Words spam filters watch for: " + ", ".join(words) + ".")
    if not has_referral_v8(fields):
        warnings.append(REFERRAL_V8_WARNING)
    # session 5: unapproved placeholder text (the holiday slot) may be saved and test-sent, never queued.
    queue_errors = []
    if outbox.has_placeholder(subject, fields.get("text"), fields.get("html")):
        queue_errors.append("This email still has placeholder text that is not approved. It can be saved and sent "
                            "as a test to the test inbox; it cannot be queued to customers.")
    queue_errors.extend(fields.get("queue_errors") or [])
    queue_errors.extend(merge_issues)
    return {"errors": errors, "warnings": warnings, "queue_errors": queue_errors}


# --- build, save, preview, test --------------------------------------------------------------------------------------

def _write_folder(folder: Path, fields: dict, image: bytes) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    page, text = with_button(fields)
    name = Path(str(fields.get("image_name") or "hero.png")).name
    if image and not name.casefold().endswith(campaign._IMAGE_EXT):
        raise EditorError("The picture must be a .png, .jpg or .gif.")
    (folder / campaign.SUBJECT_FILE).write_text(campaign.strip_test_tag(str(fields.get("subject") or "")) + "\n",
                                                encoding="utf-8")
    (folder / HTML_NAME).write_text(page, encoding="utf-8")
    (folder / TEXT_NAME).write_text(text + "\n", encoding="utf-8")
    if image:
        (folder / name).write_bytes(image)


def build_content(fields: dict, image: bytes, *, family: str) -> dict:
    """The campaign these fields make, loaded through the normal folder loader (from a temporary folder)."""
    with tempfile.TemporaryDirectory(prefix="trt-email-draft-") as tmp:
        _write_folder(Path(tmp) / "draft", fields, image)
        return campaign.load_content(Path(tmp) / "draft", family=family,
                                     require_image=bool(fields.get("image_required", True)))


def image_bytes(fields: dict) -> bytes:
    return base64.b64decode(str(fields.get("image_b64") or "") or b"")


def save_version(fields: dict, *, family: str, now: Optional[datetime] = None, root: Optional[Path] = None) -> dict:
    """Save the fields as the next version and make it current. The campaign folder and older versions are kept.

 Returns {"version", "folder", "campaign_id"}. Raises EditorError with the first problem when validation fails.
 """
    import app_users

    app_users.gate_as("templates", EditorError)          #: email template versions
    blob = image_bytes(fields)
    checked = validate(fields, blob)
    if checked["errors"]:
        raise EditorError(checked["errors"][0])
    home = _family_dir(family, root)
    home.mkdir(parents=True, exist_ok=True)
    taken = [int(p.name[1:]) for p in home.glob("v[0-9][0-9][0-9][0-9]") if p.is_dir()]
    version = f"v{(max(taken) + 1 if taken else 1):04d}"
    staging = home / f".{version}.partial"
    if staging.exists():
        shutil.rmtree(staging)
    _write_folder(staging, fields, blob)
    content = campaign.load_content(staging, family=family,          # it must load before it becomes a version
                                    require_image=bool(fields.get("image_required", True)))
    target = home / version
    staging.rename(target)
    when = (now or datetime.now()).isoformat(timespec="seconds")
    previous = _raw_current(family, root)              # keeps the version list even after a switch back
    record = {
        "family": campaign.family_slug(family),
        "version": version,
        "folder": str(target),
        "saved_at": when,
        "campaign_id": content["campaign_id"],
        "image_required": bool(fields.get("image_required", True)),
        "versions": list(previous.get("versions") or []) + [{"version": version, "saved_at": when,
                                                             "campaign_id": content["campaign_id"]}],
    }
    followup_store.put_json(home / CURRENT_FILE, record)
    return {"version": version, "folder": str(target), "campaign_id": record["campaign_id"]}


def preview(content: dict, name: str = SAMPLE_NAME, email: str = SAMPLE_EMAIL, *, test_send: bool = False,
            context: Optional[dict] = None) -> dict:
    """The email as the sender would build it for one person: {"message", "subject", "html_screen", "text"}.

 ``message`` is exactly ``outbox.build_message`` of the entry that would be queued (None when test-only is on
 and no test address is set). ``subject`` is the subject as sent ([TEST] in test-only mode or on a test send).
 """
    #with no person's own context this is the made-up sample person, who gets sample records only.
    sample = context is None
    ctx = dict(context) if not sample else campaign.sample_context(content.get("merge_context"))
    copy = campaign.personalize(content, name, email, ctx)
    entry = {"to": email, "subject": copy["subject"], "text": copy["text"], "html": copy["html"],
             "headers": copy["headers"], "inline": copy["inline"], "test_send": test_send}
    message = outbox.build_message(entry)
    tagged = outbox.test_only() or test_send
    #what is shown on screen never has a raw {{field}}; a field this person's records do not fill reads like
    # the card's sample ("[no invoice number]"), and "problems" says it cannot be queued. Display only: ``message`` is
    # left as it is.
    shown = {**copy, **{k: campaign.show_missing(copy[k]) for k in ("subject", "text", "html")}}
    return {
        "message": message,
        "subject": outbox.subject_as_sent(shown["subject"], tagged),
        "text": shown["text"],
        "html_screen": campaign._screen_html(shown),
        "images": campaign.preview_images(copy),
        "headers": copy["headers"],
        "problems": campaign.merge_problems(content, name, email, ctx),     # session 6
        "sample_values": sample and campaign.has_sample_records(content.get("merge_context")),
    }


def send_test(content: dict, *, name: str = "Ed", now: Optional[datetime] = None, root: Optional[Path] = None,
              transport: Optional[Callable] = None) -> dict:
    """"Send a test to me": queue one test email and send it by id through the normal sender.

 It goes only to TRT_EMAIL_TEST_TO, always with [TEST], and is logged in Email history as a test send. Every
 sender guard applies (switches, business hours, caps, open Checks, unsubscribe recheck). Returns
 {"id", "queued", "summary"}. Raises EditorError when there is no test address or sending is off.
 """
    if not outbox.campaign_send_on():
        raise EditorError("Campaign sending is switched off on this computer.")
    addresses = outbox.test_addresses()
    if not addresses:
        raise EditorError("No test address is set on this computer (TRT_EMAIL_TEST_TO), so no test can be sent.")
    when = now or outbox.datetime.now()                 # the sender's own clock
    #a test that cannot go out now is not queued at all. Only real campaign sends wait in the queue.
    blocked = outbox.preflight(outbox.TYPE_CAMPAIGN, now=when, root=root, transport_given=transport is not None,
                               test_send=True)
    if blocked:
        return {"id": "", "queued": False, "summary": {"sent": 0, "failed": 0, "check": 0, "skipped": 0,
                                                        "stopped": blocked}}
    copy = campaign.personalize(content, name, addresses[0], campaign.sample_context(content.get("merge_context")))
    key = f"{outbox.KIND_TEST}:{content['campaign_id']}:{when.strftime('%Y%m%d%H%M%S')}"
    queued = outbox.queue({
        "id": key,
        "type": outbox.TYPE_CAMPAIGN,
        "to": addresses[0],
        "customer_name": TEST_SEND_NAME,
        "campaign_id": "",
        "test_send": True,
        "test_of": content["campaign_id"],
        "approved_on": when.date().isoformat(),
        **copy,
    }, now=when, root=root)
    if not queued["queued"]:
        return {"id": key, "queued": False, "summary": {"sent": 0, "failed": 0, "check": 0, "skipped": 0,
                                                         "stopped": queued["reason"]}}
    summary = outbox.send_one(key, now=when, root=root, transport=transport)
    if not (summary.get("sent") or summary.get("check") or summary.get("failed") or summary.get("skipped")):
        # Blocked after all (another sender held the lock, a Check opened meanwhile): take it back out.
        try:
            outbox.cancel(key, f"test not sent: {summary.get('stopped') or 'blocked'}", now=when, root=root)
        except outbox.EmailOutboxError:
            pass
        return {"id": key, "queued": False, "summary": summary}
    return {"id": key, "queued": True, "summary": summary}
