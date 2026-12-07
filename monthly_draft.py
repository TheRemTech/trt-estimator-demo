""" "Draft it for me" on the monthly email card (Ed's GO Nov 20, 2026, 11:04 PM).

Asks the local Qwen that already runs on this computer (trt-llama, OpenAI-style API on:11434) for a first draft of
the month's subject and email. No cloud, no per-draft cost. This module never starts, stops or reconfigures Qwen; it
only calls it, and gives up quietly when it is slow or away ("Draft unavailable, write it yourself").

A draft never sends: it only fills the subject and email boxes, which Ed edits, and the card still needs a test to
him before "Send this month" opens. The prompt keeps the draft to The Remediation Tech's own services, with no
prices, discounts, dates or promises unless Ed typed them in the "What's this month about?" box, and the draft is
checked for them afterwards: one that names a price, a percentage, a date or a promise Ed did not type is not used.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from typing import Callable, Optional

import qwen_ensure

UNAVAILABLE = "Draft unavailable, write it yourself."
DEFAULT_URL = "http://127.0.0.1:11434/v1"
DEFAULT_TIMEOUT = 30.0
MAX_ABOUT = 600

SERVICES = ("kitchen and bathroom remodels and refreshes", "basement finishing", "drywall and plaster repair",
            "interior painting", "flooring, including luxury vinyl plank and tile", "trim, doors and carpentry",
            "small repairs and handyman work", "water and mold damage repair")

SYSTEM = (
    "You write the monthly email that The Remediation Tech, a small home repair and remodeling contractor in the "
    "Philadelphia area, sends to its past customers and contacts. Write in plain, friendly, short sentences, as the "
    "owner would. Keep it about the company's own services: " + "; ".join(SERVICES) + ". "
    "Rules you must follow: Do not name any price, dollar amount, percentage, discount, sale, coupon or free offer. "
    "Do not name any date, day, deadline, season cut-off or time limit. Do not promise or guarantee anything (no "
    "timelines, no 'best', no 'lowest'). Only if the owner's note below states a price, a discount, a date or a "
    "promise may you repeat it, word for word. Do not invent facts, reviews, awards or numbers. Do not add a "
    "greeting line or a sign-off: 'Hi <first name>,' and the unsubscribe line are added for each person. End with "
    "one line inviting them to reply to this email. Keep the email under 120 words, in two or three short "
    "paragraphs, and the subject under 60 characters. Answer with JSON only: "
    '{"subject": "...", "body": "..."}'
)

# What a draft may not say unless Ed typed it. Kept narrow, so ordinary words ("feel free to reply", "deal with water
# damage", "you may want to") are not taken for an offer or a date.
_MONEY = re.compile(r"\$\s?\d[\d,]*(?:\.\d+)?|\d+(?:\.\d+)?\s?%|\b\d+\s?(?:dollars|bucks|percent)\b",
                    re.IGNORECASE)                     # the whole amount, so "$N" in Ed's text does not cover "$N"
_OFFER = re.compile(
    r"\b(?:discount(?:s|ed)?|coupons?|promo(?:tion(?:al)?)?(?:\s+code)?|rebates?|clearance|"
    r"on sale|sale (?:price|ends|this)|special (?:offer|deal|price|pricing)|limited[- ]time|"
    r"(?:great|best|special|holiday|exclusive) deals?|deals? (?:on|of the)|"
    r"free\s+(?:estimate|quote|consultation|inspection|visit|assessment|gift|delivery|install|haul|labor)|"
    r"for free|free of charge|at no (?:extra )?(?:cost|charge)|no[- ]cost|"
    r"save (?:up to |\$|\d)|savings of|buy one|bonus|off (?:any|your|all|every) )",
    re.IGNORECASE)
_DATE = re.compile(r"\b(?:january|february|march|Sample|june|july|august|september|october|november|december|"
                   r"(?:jan|feb|mar|apr|jun|jul|aug|sept?|oct|nov|dec)\.?\s+\d{1,2}|"
                   r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|today only|tomorrow|deadline|"
                   r"expires?|ends (?:on|soon)|this week only|\d{1,2}/\d{1,2}(?:/\d{2,4})?)\b", re.IGNORECASE)
_PROMISE = re.compile(r"\b(?:guarantee[ds]?|we promise|promise[ds]? (?:you|to)|warrant(?:y|ies|ied)|lowest|cheapest|"
                      r"best price|within \d+|in \d+ (?:days?|hours?|weeks?)|same[- ]day|next[- ]day)\b",
                      re.IGNORECASE)


def base_url() -> str:
    return (os.environ.get("TRT_DRAFT_LLM_URL") or os.environ.get("ODS_LLM_URL") or DEFAULT_URL).strip().rstrip("/")


def timeout() -> float:
    try:
        return max(1.0, float(os.environ.get("TRT_DRAFT_TIMEOUT", "") or DEFAULT_TIMEOUT))
    except ValueError:
        return DEFAULT_TIMEOUT


def messages(about: str) -> list:
    note = " ".join(str(about or "").split())[:MAX_ABOUT]
    user = ("The owner's note about this month: " + note) if note else \
        "The owner left no note. Write a general check-in about the services above."
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]


def _post(payload: dict, *, wait: float) -> dict:
    request = urllib.request.Request(base_url() + "/chat/completions", data=json.dumps(payload).encode("utf-8"),
                                     headers={"Content-Type": "application/json"}, method="POST")

    def send() -> dict:
        with urllib.request.urlopen(request, timeout=wait) as response:
            return json.loads(response.read().decode("utf-8"))

    #wake local Qwen; QwenStartError is an OSError.: stamp before, during and after the call.
    return qwen_ensure.call_with_ensure(base_url(), send)


def _parse(answer: str) -> Optional[dict]:
    """{"subject", "text"} from the model's answer, or None.: Qwen sometimes puts the paragraph break inside
 the body as a real line break, which strict JSON refuses; that is read too (strict=False), and any
 <think>...</think> block or code fence around the JSON is dropped."""
    text = re.sub(r"<think>.*?</think>", "", str(answer or ""), flags=re.DOTALL | re.IGNORECASE).strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE)
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return None
    try:
        data = json.loads(match.group(0), strict=False)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    subject = " ".join(str(data.get("subject") or "").split())
    body = str(data.get("body") or "").replace("\r\n", "\n").strip()
    if not subject or not body:
        return None
    return {"subject": subject[:120], "text": body}


def unapproved(text: str, about: str) -> list[str]:
    """What the draft says that Ed did not type: a price, an offer, a date or a promise. Empty when it is clean."""
    note = str(about or "").casefold()
    found = []
    for label, pattern in (("a price", _MONEY), ("an offer", _OFFER), ("a date", _DATE), ("a promise", _PROMISE)):
        for match in pattern.finditer(text or ""):
            if match.group(0).casefold().strip() not in note:
                found.append(label)
                break
    return found


UNREADABLE = ("The draft came back in a form the app could not read, so it was not used. Press Draft it for me "
              "again, or write it yourself.")


def refused(kinds: list[str]) -> str:
    """What Ed reads when the check refused a draft, e.g. "an offer or a price"."""
    words = " or ".join(dict.fromkeys(kinds)) or "something"
    return f"The draft mentioned {words} you didn't type, so it wasn't used. Press Draft it for me again, or write it yourself."


def draft(about: str = "", *, own_text: str = "", post: Optional[Callable[..., dict]] = None) -> dict:
    """{"ok": True, "subject", "text"} or {"ok": False, "message"}. Never raises; never sends anything.

 ``own_text`` is what is already in the subject and email boxes (Ed's own, typed, loaded or saved): like the about
 box, a price, offer, date or promise already in it counts as his. The three ways a draft is not used say
 different things: Qwen slow or away ("Draft unavailable, write it yourself."), an answer that cannot be read, and
 a draft the check refused."""
    payload = {"model": os.environ.get("TRT_DRAFT_MODEL", "qwen"), "messages": messages(about),
               "temperature": 0.4, "max_tokens": 600}
    try:
        reply = (post or _post)(payload, wait=timeout())
        answer = reply["choices"][0]["message"]["content"]
    except (OSError, urllib.error.URLError, TimeoutError, ValueError, KeyError, IndexError, TypeError):
        return {"ok": False, "message": UNAVAILABLE}           # slow, away, or not answering as an API
    got = _parse(answer)
    if got is None:
        return {"ok": False, "message": UNREADABLE}
    bad = unapproved(got["subject"] + "\n" + got["text"], f"{about}\n{own_text}")
    if bad:
        return {"ok": False, "message": refused(bad)}
    return {"ok": True, **got}
