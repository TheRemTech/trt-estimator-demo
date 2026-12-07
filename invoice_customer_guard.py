"""New invoice Customer-field guard (lab invoice #1079).

On lab a tester typed the job words into Customer with the Job words expander collapsed. The text did not start
with TEST, so a real-numbered company invoice (#1079) was made for a customer named after the work.
``customer_field_problem`` says why a Customer text looks like job words; desk Money > New invoice blocks the
save while it returns a message. A name is never rewritten here, and no price rule lives here.

The TEST side of that miss is in saved_estimates.create_standalone_invoice: a TEST label in Customer or in Job
words keeps the invoice a TEST invoice. In Job words the label is the whole word TEST in capitals
(``job_words_are_test``), so real work that starts "Test and replace..." or "Tested..." stays a real invoice.
"""
from __future__ import annotations

import re

# Customer text this long is not a name when Job words is empty.
LONG_CHARS = 45
LONG_WORDS = 8
# Customer text this long is not a name at all.
VERY_LONG_CHARS = 70
VERY_LONG_WORDS = 11

# Work words that open a job line ("Replace kitchen faucet"). Words that are also names or common in
# business names (Paint, Clean, Hang, Mount, Patch, Check) are left out on purpose.
_OPENING_VERBS = frozenset({
    "replace", "install", "reinstall", "repair", "remove", "fix", "tighten", "unclog", "troubleshoot",
    "rehang", "reattach", "caulk", "demo",
})
# Past-tense work words. A name does not carry these anywhere.
_DONE_VERBS = frozenset({
    "replaced", "installed", "reinstalled", "repaired", "removed", "fixed", "tightened", "unclogged",
    "patched", "painted", "cleaned", "checked", "hauled", "mounted", "caulked",
})
# A business name may carry a work word ("Fix It Right LLC").
_BUSINESS_ENDINGS = frozenset({"llc", "inc", "corp", "co", "company", "ltd", "llp", "pllc", "pc"})
_MONEY = re.compile(r"\$|\b\d+\.\d{2}\b")
_TEST_WORD = re.compile(r"\s*TEST\b")


def job_words_are_test(job_words: object) -> bool:
    """True when the job words start with the whole word TEST in capitals.

 "TEST service call", "TEST: faucet" and "TEST-faucet" are TEST. "Test and replace GFCI outlets",
 "Tested smoke detectors" and "TESTING the sump pump" are real work and are not.
 """
    return _TEST_WORD.match(str(job_words or "")) is not None


def _clean(text: object) -> str:
    return " ".join(str(text or "").split())


def _words(text: str) -> list[str]:
    return [w for w in re.findall(r"[A-Za-z0-9']+", text.casefold()) if w]


def _why(customer: str, job_words: str) -> str:
    words = _words(customer)
    if not words:
        return ""
    if job_words and customer.casefold() == job_words.casefold():
        return "it is the same text as Job words"
    if _MONEY.search(customer):
        return "it has a dollar amount"
    business = words[-1] in _BUSINESS_ENDINGS
    if not business:
        if words[0] in _OPENING_VERBS:
            return f"it starts with the work word \"{customer.split()[0]}\""
        for word in words:
            if word in _DONE_VERBS:
                return f"it has the work word \"{word}\""
        if re.search(r"\bservice\s+calls?\b", customer.casefold()):
            return "it says \"service call\""
    size = f"{len(words)} words, {len(customer)} characters"
    if len(customer) > VERY_LONG_CHARS or len(words) >= VERY_LONG_WORDS:
        return f"it is too long for a name ({size})"
    if not job_words and (len(customer) > LONG_CHARS or len(words) >= LONG_WORDS):
        return f"it is long ({size}) and Job words is empty"
    return ""


def customer_field_problem(customer: object, job_words: object = "") -> str:
    """Why this Customer text looks like job words. Empty when it reads as a name.

 Job words: the same text as the Job words box, a dollar amount, a work word (not for a business name
 ending LLC, Inc, Co and the like), very long text, or long text while the Job words box is empty.
 """
    name = _clean(customer)
    reason = _why(name, _clean(job_words))
    if not reason:
        return ""
    return (
        f"Customer looks like job words, not a name: {reason}. "
        "Type the customer's name in Customer and the work in Job words, then Save new invoice again. "
        "Nothing was saved."
    )
