""" session 5: saved email templates the campaign editor can load, check, version, preview and test-send.

Templates (key: what it is):

- ``referral``: Ed's approved referral copy v8, word for word (REFERRAL_V8). The reward amounts and the naming rule
 are never rewritten.
- ``followup``: the estimate follow-up note the app already writes (followups._sent_message), with the first name
 as {{first_name}}. Follow-ups still go one person at a time.
- ``review``: the "Ask for a review" note the app already writes (followups._review_message). One review ask per
 person per job still applies (followups.one_review_ask_per_job).
- ``holiday``: a slot only. Brand is drafting the copy and Ed has not approved it, so the text is marked
 PLACEHOLDER. It can be saved and test-sent; the outbox refuses to queue it to anyone.
- ``past_due``: the polite invoice reminder the app already writes (followups._invoice_message), filled from one
 invoice record: its number, its open balance (invoice_book.remaining_balance) and the date on the record. The
 invoice book is only read. A missing amount is said, never made up, and blocks a queue.

Every template is rendered by the same personalize step as a campaign, so it carries the STOP line, the
unsubscribe link and the List-Unsubscribe header; the editor's validation checks them. A saved edit becomes a
version under ``_SYSTEM/email-campaign-versions/template-<key>/`` (the editor's own versioning).
"""

from __future__ import annotations

import base64
import html as html_lib
from pathlib import Path
from typing import Optional

import email_campaign as campaign
import email_editor
import followups

NAME_TOKEN = "{{first_name}}"
SAMPLE_NAME = "Pat Sample"            # stands in for the person while the stock wording is built

# Ed's approved referral copy v8, past-customer paragraph. Verbatim: do not edit.
REFERRAL_V8 = (
    "If you know someone planning a kitchen, bathroom, basement or home renovation, we'd be glad to help them. "
    "When they hire us and their job is paid, you can choose $100 cash or a $150 credit toward your next home "
    "improvement project with us. When their final total is $5,000 or more, it's $200 cash or a $300 credit. "
    "They'll get $50 off their first job. Just tell us who you're referring, or have them mention your name, "
    "before we send their estimate. Thank you for thinking of us."
)
# The rest of the referral email, from the approved referral files (subject, terms line, signature block).
REFERRAL_SUBJECT = "The Remediation Tech referral offer"
REFERRAL_TERMS_URL = "https://www.theremediationtech.com/referral-terms"
# session 6: the phone is the {{ed_phone}} merge field (it fills in as the approved files' phone).
SIGNATURE_LINES = ("The Remediation Tech", "{{ed_phone}}", "theremediationtech.com", "PA License #SAMPLE")
LINK_TOKENS = ("{{referral_link}}", "{{review_link}}", "{{unsubscribe_link}}")

HOLIDAY_PLACEHOLDER = "PLACEHOLDER: holiday wording from Brand, not approved by Ed yet."
HOLIDAY_SUBJECT = "PLACEHOLDER: holiday subject, not approved"

TEMPLATES = {
    "scratch_test": "Test email (not a campaign)",
    "referral": "Referral",
    "followup": "Estimate follow-up",
    "review": "Ask for a review",
    "holiday": "Holiday (placeholder)",
    "past_due": "Past-due invoice",
}


class TemplateError(Exception):
    """A template could not be built. Nothing was saved, queued or sent."""


def family(key: str) -> str:
    return campaign.family_slug(f"template-{key}")


def _first_name_token(body: str) -> str:
    first = followups._greeting_name(SAMPLE_NAME)
    return body.replace(f"Hi {first},", f"Hi {NAME_TOKEN},", 1)


def _html(paragraphs: list) -> str:
    """Plain, readable HTML for a text-only note: one paragraph per block, links kept clickable."""
    out = []
    for block in paragraphs:
        lines = [html_lib.escape(line) for line in str(block).split("\n")]
        lines = [f'<a href="{line}">{line}</a>' if line.startswith("https://") or line in LINK_TOKENS else line
                 for line in lines]
        out.append('<p style="margin:0 0 16px 0;font-family:Arial, Helvetica, sans-serif;font-size:16px;'
                   'line-height:1.5;color:#1D1D1D;">' + "<br>".join(lines) + "</p>")
    return "<html><body>" + "".join(out) + "</body></html>"


def _fields(subject: str, text: str, html: str, *, image: Optional[tuple] = None, **extra) -> dict:
    name, blob = image if image else ("", b"")
    return {"subject": subject, "text": text, "html": html, "button_text": "", "button_link": "",
            "image_name": name, "image_b64": base64.b64encode(blob).decode("ascii") if blob else "",
            "image_required": bool(blob), **extra}


def _referral_picture() -> Optional[tuple]:
    """The picture from the campaign folder, when there is one (the referral hero). The folder is only read."""
    folder = campaign.content_dir()
    if folder is None or not folder.is_dir():
        return None
    for ext in campaign._IMAGE_EXT:
        hits = sorted(folder.glob(f"*{ext}"))
        if len(hits) == 1 and hits[0].stat().st_size <= campaign.MAX_IMAGE_BYTES:
            return hits[0].name, hits[0].read_bytes()
    return None


def referral_fields(picture: Optional[tuple] = None) -> dict:
    picture = picture if picture is not None else _referral_picture()
    terms = "Full terms at {{referral_link}}"
    sign = "\n".join(SIGNATURE_LINES)
    text = f"Hi {NAME_TOKEN},\n\n{REFERRAL_V8}\n\n{terms}\n\n{sign}"
    parts = []
    if picture:
        parts.append(f'<p style="margin:0;"><img src="{picture[0]}" width="600" alt="{REFERRAL_SUBJECT}" '
                     'style="display:block;width:100%;max-width:600px;height:auto;border:0;"></p>')
    body = _html([f"Hi {NAME_TOKEN},", REFERRAL_V8, "Full terms at\n{{referral_link}}", sign])
    html = body.replace("<body>", "<body>" + "".join(parts), 1)
    return _fields(REFERRAL_SUBJECT, text, html, image=picture)


def _signer_token(body: str) -> str:
    """ session 6: the signer's name in the stock wording becomes {{ed_name}} (it fills in the same)."""
    signer, _shop = followups._sign_off()
    return body.replace(f"this is {signer} ", "this is {{ed_name}} ", 1).replace(f"Thanks, {signer}", "Thanks, {{ed_name}}", 1)


ESTIMATE_SENTENCE = "Checking in on your estimate."
ESTIMATE_SENTENCE_FIELDS = "Checking in on your estimate {{estimate_number}} ({{estimate_total}})."
ESTIMATE_PICK_FIRST = "Pick the estimate first. Its number and total come from the estimate record; nothing is made up."
ESTIMATE_NO_NUMBER = ("This estimate has no number yet (an estimate gets its number when it is invoiced), so this "
                      "follow-up cannot be queued. Nothing is made up.")


def followup_fields() -> dict:
    """: the estimate follow-up carries the estimate's number (subject and text) and total (text). They fill in
 from the picked estimate record for its own customer; with no estimate, or one with no number, it cannot be
 queued (never Q-0000 or $N for a real person)."""
    subject, body = followups._sent_message({"customer_name": SAMPLE_NAME}, 3)
    body = _signer_token(_first_name_token(body))
    if ESTIMATE_SENTENCE in body:
        body = body.replace(ESTIMATE_SENTENCE, ESTIMATE_SENTENCE_FIELDS, 1)
    if subject.strip() == "Your estimate":
        subject = "Your estimate {{estimate_number}}"
    return _fields(subject, body, _html(body.split("\n\n")))


def review_fields() -> dict:
    subject, body = followups._review_message({"customer_name": SAMPLE_NAME})
    body = _signer_token(_first_name_token(body)).replace(followups._google_review_url(), "{{review_link}}", 1)
    return _fields(subject, body, _html(body.split("\n\n")))


SCRATCH_TEST_SUBJECT = "Test email from the email tool"
SCRATCH_TEST_LINE = ("This is a test email from The Remediation Tech email tool. It is not a campaign and goes only "
                     "to the test inbox.")


def scratch_test_fields() -> dict:
    """: something the editor can open and test-send without touching a real campaign. Its versions live under
 template-scratch-test; it is never a campaign folder and can only be test-sent."""
    text = f"Hi {NAME_TOKEN},\n\n{SCRATCH_TEST_LINE}\n\n" + "\n".join(SIGNATURE_LINES)
    return _fields(SCRATCH_TEST_SUBJECT, text, _html([f"Hi {NAME_TOKEN},", SCRATCH_TEST_LINE, "\n".join(SIGNATURE_LINES)]),
                   queue_errors=["This is a test email, not a campaign. It can only be sent as a test."])


def holiday_fields() -> dict:
    text = f"Hi {NAME_TOKEN},\n\n{HOLIDAY_PLACEHOLDER}\n\n" + "\n".join(SIGNATURE_LINES)
    return _fields(HOLIDAY_SUBJECT, text, _html([f"Hi {NAME_TOKEN},", HOLIDAY_PLACEHOLDER, "\n".join(SIGNATURE_LINES)]))


def invoice_facts(row: dict) -> dict:
    """What one invoice record says, read only: {"number", "amount", "date", "job", "missing"}.

 ``amount`` is the open balance (invoice_book.remaining_balance); None when the record has no amount. ``missing``
 lists what is not on the record, so the screen can say it. Nothing is written.
 """
    import invoice_book

    rec = dict(row or {})
    amount = invoice_book.remaining_balance(rec)
    missing = []
    if amount is None:
        missing.append("amount")
    if not str(rec.get("number") or "").strip():
        missing.append("invoice number")
    return {"number": rec.get("number"), "amount": amount, "date": str(rec.get("date") or "")[:10],
            "job": str(rec.get("work") or rec.get("job_key") or ""), "missing": missing}


def past_due_fields(row: Optional[dict] = None) -> dict:
    """The stock invoice reminder for one invoice record. With no record, the template says so and cannot queue."""
    if not row:
        text = (f"Hi {NAME_TOKEN},\n\nPick an invoice to fill this reminder in. No amount or date is filled in "
                "until an invoice is picked.")
        return _fields("Invoice reminder", text, _html(text.split("\n\n")),
                       queue_errors=["Pick the invoice first; no amount is made up."], invoice={})
    facts = invoice_facts(row)
    # session 6: the stock wording, with the number and the open balance as merge fields. They are filled
    # from this invoice record when the email is built; a missing value stays unfilled and blocks the queue.
    marker_number, marker_amount = "INVNUMBERMARK", 98765.43
    subject, body = followups._invoice_message(SAMPLE_NAME, marker_number, marker_amount, 30, facts["job"])
    swap = (("INVNUMBERMARK", "{{invoice_number}}"), ("$98,765.43", "{{open_balance}}"))
    for old, new in swap:
        subject, body = subject.replace(old, new), body.replace(old, new)
    body = _first_name_token(body)
    queue_errors = []
    if facts["missing"]:
        queue_errors.append(f"The invoice record has no {' or '.join(facts['missing'])}. Check the invoice; "
                            "nothing is made up.")
    return _fields(subject, body, _html(body.split("\n")), queue_errors=queue_errors, invoice=facts,
                   merge_context={"invoice": dict(row), "customer": {}})


_BUILT_IN = {"scratch_test": scratch_test_fields, "referral": referral_fields, "followup": followup_fields, "review": review_fields,
             "holiday": holiday_fields}


def built_in(key: str, *, invoice: Optional[dict] = None) -> dict:
    if key == "past_due":
        return past_due_fields(invoice)
    if key not in _BUILT_IN:
        raise TemplateError("Unknown template.")
    return _BUILT_IN[key]()


def load_fields(key: str, *, invoice: Optional[dict] = None, root: Optional[Path] = None) -> dict:
    """The template's editor fields: its current saved version, else the built-in wording.

 The past-due template is always built from the invoice record (its amount must come from the record, not a
 saved copy); its saved version only keeps the wording around it.
 """
    if key == "past_due":
        return past_due_fields(invoice)
    saved = email_editor.current_version(family(key), root=root)
    if not saved:
        return built_in(key)
    content = campaign.load_content(Path(saved["folder"]), family=family(key),
                                    require_image=bool(saved.get("image_required", True)))
    fields = email_editor.fields_from_content(content)
    fields["image_required"] = bool(saved.get("image_required", True))
    return fields


def content_for(key: str, *, invoice: Optional[dict] = None, root: Optional[Path] = None,
                estimate: Optional[dict] = None) -> dict:
    """The template as a campaign (for preview and the test send). ``estimate``: a saved estimate record
 whose quote number and total fill {{estimate_number}} / {{estimate_total}}, read only."""
    fields = load_fields(key, invoice=invoice, root=root)
    if estimate:
        fields["merge_context"] = {"customer": {}, **dict(fields.get("merge_context") or {}),
                                   "estimate": dict(estimate)}
    content = email_editor.build_content(fields, email_editor.image_bytes(fields), family=family(key))
    content["queue_errors"] = list(email_editor.validate(fields)["queue_errors"])
    content["merge_context"] = dict(fields.get("merge_context") or {})
    content["source_key"] = key            # session 8: which template this campaign was built from
    if campaign.uses_estimate_tokens(content):
        #say plainly why an estimate follow-up cannot go yet.
        if not estimate:
            content["queue_errors"].insert(0, ESTIMATE_PICK_FIRST)
        elif not str(estimate.get("quote_number") or "").strip():
            content["queue_errors"].insert(0, ESTIMATE_NO_NUMBER)
    return content


# session 8: the templates the campaign card can queue or schedule, besides the saved campaign. Past-due is
# always built from the picked invoice record; the others need a saved editor version.
CARD_SOURCES = ("past_due", "followup", "review", "scratch_test", "holiday")


def card_sources(*, root: Optional[Path] = None) -> list:
    """[(label, key)] for the campaign card: Past-due (from an invoice record) and every template that has a saved
 editor version. The saved referral campaign is the card's own first choice and is not listed here."""
    out = []
    for key in CARD_SOURCES:
        if key == "past_due":
            out.append((f"{TEMPLATES[key]} (from an invoice record)", key))
            continue
        if key == "followup":
            #always offered, with an estimate to pick (like a past-due's invoice); it uses the saved
            # editor version when there is one, else the built-in note.
            saved = email_editor.current_version(family(key), root=root)
            out.append((f"{TEMPLATES[key]} (from an estimate record"
                        + (f", saved {saved.get('version')}" if saved and saved.get("version") else "") + ")", key))
            continue
        saved = email_editor.current_version(family(key), root=root)
        if saved:
            out.append((f"{TEMPLATES[key]}: saved {saved.get('version') or 'version'}", key))
    return out


def referral_has_v8(content: dict) -> bool:
    """True when the campaign's text carries the approved v8 paragraph word for word."""
    return REFERRAL_V8 in " ".join(str(content.get("text") or "").split())


def save_referral_v8(*, root: Optional[Path] = None) -> Optional[dict]:
    """When the active referral campaign has older wording, save a new version with the v8 paragraph (the folder
 and older versions are kept). None when it already has v8."""
    import app_users

    app_users.gate_as("templates", TemplateError)          #: email template copy
    content = email_editor.load_active(root=root)
    if referral_has_v8(content):
        return None
    fields = referral_fields()
    return email_editor.save_version(fields, family=content["family"], root=root)
