""" session 6: the merge fields. One fixed, documented set; nothing else is filled in.

The catalog below is the whole list. Each token has a source (where its value is read from, read only), a fallback
(what happens when the value is missing), and whether it is required (a missing required value blocks queueing).

 Token Source When it is missing
 {{first_name}} the customer's name (first name; a couple gets both) "there" ("Hi there,")
 {{last_name_or_company}} a Commercial / Property Manager row: the full name; the line it is on is left out
 otherwise the last name
 {{job_street_or_city}} the job (or customer) address: the street line, else the line it is on is left out
 the town (never the full address)
 {{estimate_number}} the estimate record's quote number required: blocks the queue
 {{estimate_total}} the estimate record's total ("$N") required: blocks the queue
 {{invoice_number}} the invoice record's number required: blocks the queue
 {{open_balance}} invoice_book.remaining_balance of that record required: blocks the queue
 {{due_date}} pay_rules.invoice_due_day of that record (Mon Nov 23) required: blocks the queue
 {{referral_link}} the referral terms page always set
 {{review_link}} followups._google_review_url (TRT_GOOGLE_REVIEW_URL) always set
 {{ed_name}} shop_profiles.signer_name always set ("Ed")
 {{ed_phone}} TRT_SHOP_PHONE, else the phone on the approved files always set
 {{unsubscribe_link}} the signed web link, else mailto:... ?subject=STOP always set

Amounts, numbers and dates are only ever read from an existing estimate or invoice record. Nothing is made up, and
no record or customer file is written. A value that is missing and required is a problem; a token that is not in
this list is a problem; a filled-in line that reads wrong ("Hi,", "$ open", "") is a problem. Problems block
queueing (email_campaign.approve / queue_one and email_outbox.queue). A test send to the test inbox may still show
a draft with problems.
"""

from __future__ import annotations

import html as html_lib
import os
import re
from datetime import date
from typing import Optional

TOKEN_RE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_ ]*?)\s*\}\}")

GREETING = "greeting"        # missing -> a stand-in word that still reads ("there")
DROP_LINE = "drop line"      # missing -> the line (or HTML paragraph) it sits on is left out
REQUIRED = "required"        # missing -> a problem; the email cannot be queued
ALWAYS = "always set"        # has a value on every install

REFERRAL_TERMS_URL = "https://www.theremediationtech.com/referral-terms"
APPROVED_PHONE = "(555) 010-0100"           # the phone on the approved referral files

CATALOG = {
    "first_name": {"label": "First name", "source": "customer name", "missing": GREETING, "fallback": "there"},
    "last_name_or_company": {"label": "Last name or company", "source": "customer name / type", "missing": DROP_LINE},
    "job_street_or_city": {"label": "Job street or city", "source": "job or customer address", "missing": DROP_LINE},
    "estimate_number": {"label": "Estimate number", "source": "estimate record quote_number", "missing": REQUIRED},
    "estimate_total": {"label": "Estimate total", "source": "estimate record total", "missing": REQUIRED},
    "invoice_number": {"label": "Invoice number", "source": "invoice record number", "missing": REQUIRED},
    "open_balance": {"label": "Open balance", "source": "invoice_book.remaining_balance", "missing": REQUIRED},
    "due_date": {"label": "Due date", "source": "pay_rules.invoice_due_day", "missing": REQUIRED},
    "referral_link": {"label": "Referral link", "source": "referral terms page", "missing": ALWAYS},
    "review_link": {"label": "Review link", "source": "TRT_GOOGLE_REVIEW_URL", "missing": ALWAYS},
    "ed_name": {"label": "Ed's name", "source": "shop profile signer", "missing": ALWAYS},
    "ed_phone": {"label": "Ed's phone", "source": "TRT_SHOP_PHONE / approved files", "missing": ALWAYS},
    "unsubscribe_link": {"label": "Unsubscribe link", "source": "signed web link or mailto STOP", "missing": ALWAYS},
}
# Older spellings the campaign files already use. They mean the same token.
ALIASES = {"first name": "first_name", "firstname": "first_name", "unsubscribe": "unsubscribe_link",
           "unsubscribe_url": "unsubscribe_link"}


def token(name: str) -> str:
    return "{{" + name + "}}"


def picker_choices() -> list:
    """(label, token) for every documented field, in catalog order. The editor offers only these."""
    return [(spec["label"], token(name)) for name, spec in CATALOG.items()]


def canonical(raw: str) -> str:
    key = " ".join(str(raw or "").split()).casefold()
    key = ALIASES.get(key, key)
    return key.replace(" ", "_")


def tokens_in(*texts: object) -> list:
    """The tokens used, in order, once each (canonical names; unknown ones as written)."""
    seen: list = []
    for text in texts:
        for m in TOKEN_RE.finditer(str(text or "")):
            name = canonical(m.group(1))
            if name not in seen:
                seen.append(name)
    return seen


def unknown_tokens(*texts: object) -> list:
    return [name for name in tokens_in(*texts) if name not in CATALOG]


# --- values ----------------------------------------------------------------------------------------------------------

def _money(value: object) -> str:
    try:
        return f"${float(value):,.2f}"
    except (TypeError, ValueError):
        return ""


def _street_or_city(address: object) -> str:
    import email_campaign

    text = " ".join(str(address or "").split())
    if not text:
        return ""
    street = text.split(",")[0].strip()
    if "," in text and re.match(r"\d", street):
        return street
    return email_campaign.town_from_address(text) or ""


def _last_or_company(row: dict, name: str) -> str:
    kind = str((row or {}).get("customer_type") or "").strip().casefold()
    full = " ".join(str(name or "").split())
    if kind in ("commercial", "property manager"):
        return full
    words = re.findall(r"[A-Za-z][A-Za-z'-]*", full)
    if len(words) < 2:
        return ""
    return words[-1]


def _due(invoice: dict, rows: Optional[list]) -> str:
    import pay_rules

    try:
        day = pay_rules.invoice_due_day(list(rows or [invoice]), invoice)
    except Exception:
        day = None
    if not isinstance(day, date):
        return ""
    return f"{day.strftime('%a %b')} {day.day}"


SAMPLE_ESTIMATE_NUMBER = "[sample estimate number]"
SAMPLE_ESTIMATE_TOTAL = "[sample estimate total]"
SAMPLE_INVOICE_NUMBER = "[sample invoice number]"       #: the invoice fields the same way
SAMPLE_AMOUNT = "[sample amount]"
SAMPLE_DUE_DATE = "[sample due date]"


def values(context: Optional[dict] = None) -> dict:
    """Every token's value for one recipient, "" when missing. Reads the records in ``context``; writes nothing.

 ``context``: {"name", "email", "customer": row, "estimate": record, "invoice": record, "invoice_rows": [...],
 "unsubscribe": link}. Missing pieces just leave their tokens empty.
 """
    import email_campaign
    import followups
    import invoice_book
    import shop_profiles

    ctx = dict(context or {})
    name = " ".join(str(ctx.get("name") or "").split())
    row = dict(ctx.get("customer") or {})
    est = dict(ctx.get("estimate") or {})
    inv = dict(ctx.get("invoice") or {})
    first = email_campaign.first_name(name) if name else ""
    balance = invoice_book.remaining_balance(inv) if inv else None
    return {
        "first_name": "" if first == "there" else first,
        "last_name_or_company": _last_or_company(row, name),
        "job_street_or_city": _street_or_city(est.get("customer_address") or inv.get("site_address")
                                              or row.get("address")),
        #the made-up sample person never sees an estimate number or total that looks real (no Q-0000 or
        # $N); the sample shows what goes there.
        "estimate_number": SAMPLE_ESTIMATE_NUMBER if est.get("sample") else " ".join(str(est.get("quote_number") or "").split()),
        "estimate_total": SAMPLE_ESTIMATE_TOTAL if est.get("sample") else (
            _money(est.get("total")) if est.get("total") not in (None, "") else ""),
        #the same for an invoice (no invoice 0000 or $N for the sample person).
        "invoice_number": SAMPLE_INVOICE_NUMBER if inv.get("sample") else " ".join(
            str(inv.get("number") if inv.get("number") is not None else "").split()),
        "open_balance": SAMPLE_AMOUNT if inv.get("sample") else (_money(balance) if balance is not None else ""),
        "due_date": SAMPLE_DUE_DATE if inv.get("sample") else (_due(inv, ctx.get("invoice_rows")) if inv else ""),
        "referral_link": REFERRAL_TERMS_URL,
        "review_link": followups._google_review_url(),
        "ed_name": shop_profiles.signer_name(),
        "ed_phone": " ".join(os.environ.get("TRT_SHOP_PHONE", "").split()) or APPROVED_PHONE,
        "unsubscribe_link": str(ctx.get("unsubscribe") or ""),
    }


# --- filling in ------------------------------------------------------------------------------------------------------

_READS_WRONG = (
    (re.compile(r"\b(?:Hi|Hello|Dear|Hey)\s*[,.!]"), "a greeting with no name"),
    (re.compile(r"\$(?![\d])"), "a dollar sign with no amount"),
    (re.compile(r"[^\S\n][,.;:!?](?!\S)|[^\S\n][,;:](?=\S)"), "a stray comma or period"),
    (re.compile(r"\(\s*\)|\[\s*\]"), "empty brackets"),
    (re.compile(r"#(?![\w])"), "a number sign with nothing after it"),
)


def _reads_wrong(line: str) -> str:
    plain = re.sub(r"<[^>]+>", " ", line)
    for pattern, why in _READS_WRONG:
        if pattern.search(plain):
            return why
    return ""


def fill(text: str, vals: dict, *, html: bool = False) -> tuple[str, list]:
    """Fill the tokens in ``text``. Returns (text, problems); each problem is {"token", "problem"}.

 A line (in HTML: the paragraph) whose drop-line token has no value is left out. A missing required value is a
 problem and its token is left in place, so the email cannot go out. An unknown token is a problem. A filled
 line that reads wrong is a problem.
 """
    problems: list = []
    out_lines: list = []
    blocks = re.split(r"(</p\s*>|<br\s*/?>|\n)", text) if html else text.split("\n")
    step = 2 if html else 1
    pieces = [blocks[i:i + step] for i in range(0, len(blocks), step)]
    for piece in pieces:
        line = piece[0]
        tail = piece[1] if len(piece) > 1 else ""
        names = [canonical(m.group(1)) for m in TOKEN_RE.finditer(line)]
        if not names:
            out_lines.append(line + tail)
            continue
        drop = False
        for name in names:
            spec = CATALOG.get(name)
            if spec is None:
                problems.append({"token": name, "problem": "not a documented merge field"})
            elif not vals.get(name) and spec["missing"] == DROP_LINE:
                drop = True
            elif not vals.get(name) and spec["missing"] == REQUIRED:
                problems.append({"token": name, "problem": f"no {spec['label'].casefold()} on the record"})
        if drop:
            if html and re.search(r"<p\b[^>]*>", line):
                continue                                  # the whole paragraph goes
            if not html:
                continue
        def _sub(m: re.Match) -> str:
            name = canonical(m.group(1))
            spec = CATALOG.get(name)
            value = vals.get(name) or ""
            if spec is None or (not value and spec["missing"] == REQUIRED):
                return m.group(0)
            if not value and spec["missing"] == GREETING:
                value = spec["fallback"]
            return html_lib.escape(value, quote=True) if html else value
        filled = TOKEN_RE.sub(_sub, line)
        why = _reads_wrong(filled) if not TOKEN_RE.search(filled) else ""
        if why:
            problems.append({"token": names[0], "problem": f"the filled-in line reads wrong ({why})"})
        out_lines.append(filled + tail)
    joined = "".join(out_lines) if html else "\n".join(out_lines)
    if not html:
        joined = re.sub(r"\n{3,}", "\n\n", joined)
    return joined, problems


def check(content: dict, context: Optional[dict] = None) -> list:
    """Problems for one recipient: [{"token", "problem", "where"}]. Empty when the email reads right."""
    vals = values(context)
    vals["unsubscribe_link"] = vals["unsubscribe_link"] or "mailto:stop"
    found: list = []
    for where, text, is_html in (("subject", content.get("subject"), False), ("text", content.get("text"), False),
                                 ("html", content.get("html"), True)):
        _out, problems = fill(str(text or ""), vals, html=is_html)
        for p in problems:
            item = {**p, "where": where}
            if not any(f["token"] == item["token"] and f["problem"] == item["problem"] for f in found):
                found.append(item)
    return found


def describe_plain(problems: list, who: str = "") -> str:
    """: the first problem in words for a screen, with no raw {{field}}: "Pat Sample: no invoice number on the
 record (and 1 more)"."""
    if not problems:
        return ""
    first = problems[0]
    more = f" (and {len(problems) - 1} more)" if len(problems) > 1 else ""
    return f"{who + ': ' if who else ''}{first['problem']}{more}"


def describe(problems: list, who: str = "") -> str:
    if not problems:
        return ""
    first = problems[0]
    more = f" (and {len(problems) - 1} more)" if len(problems) > 1 else ""
    whom = f" for {who}" if who else ""
    return f"{{{{{first['token']}}}}}{whom}: {first['problem']}{more}"
