"""Structured job-scope flags. Ask-helpers read these instead of raw prose regex.

Ban lists like "No framing, drywall, paint, tile, or cabinets" must not count as asks.
Keep public pricing_engine._job_asks_* names as thin wrappers.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

FINISH_WORD = (
    r"fram(?:e|ing)|sheet\s*rock|drywall|paint(?:ing)?(?!\w)|prime(?!\w)|insulation|cabinets?|tile|"
    r"rock|close[\s-]?in|kitchen|"
    r"bath(?:room)?s?|"
    r"toilets?|faucets?|vanit(?:y|ies)|(?:garbage\s+)?disposals?|dishwashers?|"
    r"devices?|covers?|"
    r"baseboards?|shoe(?:\s*mould?ing)?|casing|"
    r"lvp|lvt|luxury\s+vinyl(?:\s+planks?)?|vinyl\s+planks?|flooring|floors?"
)
_FINISH_QUAL = (
    r"(?:the|a|an|any|new|old|existing|interior|exterior|garbage|kitchen|bath(?:room)?|"
    r"wall|walls|ceiling|ceilings|trim|door|doors|window|windows|floor|floors|"
    r"full|whole[\s-]?house|more|additional|extra|fresh)"
)
_NO_NOT_COND = (
    r"(?<!\bhas\s)(?<!\bhave\s)(?<!\bhad\s)(?<!\bis\s)(?<!\bare\s)(?<!\bwas\s)(?<!\bwere\s)"
    r"(?<!there's\s)(?<!there’s\s)\bno\b"
)
_FINISH_ITEM = rf"(?:{_FINISH_QUAL}\s+){{0,3}}(?:{FINISH_WORD})(?:\s+work)?"
_NEG_SCOPE_TAIL = (
    r"(?:\s+(?:(?:on|in|for|at|to)\s+)?(?:the\s+)?"
    r"(?:(?:wet|master|main|guest|living|dining|front|back|hall|kitchen|bath(?:room)?)\s+)?"
    r"(?:walls?|ceilings?|trim|doors?|windows?|baseboards?|casing|floors?|kitchens?|bath(?:room)?s?|bedrooms?|"
    r"living\s+rooms?|hall(?:way)?s?|basements?|bars?|closets?|laundry|garages?|porch(?:es)?|"
    r"entry(?:way)?s?|foyers?|offices?|dens?|rooms?))?"
)

_NOT_IN_SCOPE_HEADER = re.compile(
    r"\b(?:no(?:t)?\s+in\s+scope|out\s+of\s+scope)\s*[:—–-]|\bdo\s+not\s+invent\b",
    re.I,
)
_NOT_IN_SCOPE_CLAUSE = re.compile(
    r"\b(?:no(?:t)?\s+in\s+scope|out\s+of\s+scope)\b",
    re.I,
)
_ITEM_NEG_BEFORE = (
    rf"(?:{_NO_NOT_COND}|"
    r"\b(?:not(?!\s+(?:just|only)\b)|without|skip(?:ping)?|exclud(?:e|ed|ing)?|omit(?:ted|ting)?|"
    r"minus|never|do\s+not|don['’]?t|dont|won['’]?t|will\s+not|not\s+doing|not\s+touching|"
    r"keep(?:ing)?|leav(?:e|ing)|retain(?:ing)?)\b)"
)
_ITEM_DONE_AFTER = (
    r"\b(?:(?:is|was|were|are|has\s+been|have\s+been)\s+)?"
    r"(?:already\s+(?:done|completed|finished|patched|rewired|re-?piped|in(?:\s+place)?|installed|updated|replaced|new)|"
    r"done\s+(?:already|last\s+\w+|previously|in\s+\d{4}|by\s+\w+|\d+\s+(?:years?|months?)\s+ago)|"
    r"completed|finished|by\s+others|by\s+(?:the\s+)?(?:owner|homeowner|customer|client|electrician|plumber|seller|previous)|"
    r"stays?|staying|remains?|remaining|excluded|not\s+included|not\s+needed|"
    r"not\s+in\s+scope|out\s+of\s+scope|later|deferred)\b"
)
_ITEM_DONE_BEFORE = (
    r"\b(?:already|previously|recently|just)\s+"
    r"(?:(?:did|done|finished|completed|had|got)\s+)?"
)
_CLAUSE_TIME_PAST = re.compile(
    r"\b(?:last\s+(?:year|month|week)|back\s+in\s+\d{4}|\d+\s+(?:years?|months?)\s+ago)\b",
    re.I,
)

RULES_VERSION = "2026-09-29-rule-table"


def strip_not_in_scope_clauses(text: str) -> str:
    """Drop only the clause/sentence marked 'not in scope' / 'out of scope' / 'do not invent'.

 Never discards positive sentences that follow an earlier unrelated 'X is not in scope.'
 """
    parts = re.split(r"([.;!\n]+)", text or "")
    out: list[str] = []
    for part in parts:
        if not part or re.fullmatch(r"[.;!\n]+", part):
            out.append(part)
            continue
        m_hdr = _NOT_IN_SCOPE_HEADER.search(part)
        if m_hdr:
            part = part[: m_hdr.start()]
        if _NOT_IN_SCOPE_CLAUSE.search(part):
            clauses = re.split(r"(,)", part)
            kept_clauses: list[str] = []
            for cl in clauses:
                if cl == ",":
                    kept_clauses.append(cl)
                elif _NOT_IN_SCOPE_CLAUSE.search(cl):
                    kept_clauses.append(" ")
                else:
                    kept_clauses.append(cl)
            part = "".join(kept_clauses)
        out.append(part)
    return "".join(out)


def strip_excluded_item_clauses(text: str, item_pattern: str) -> str:
    """Remove only clauses where `item_pattern` is negated, already done, kept, or by others.

 Other clauses and unrelated items (e.g. 'Demo already done' beside 'Patch 4 drywall holes')
 remain untouched.
 """
    item_re = re.compile(item_pattern, re.I)
    neg_before_re = re.compile(
        rf"{_ITEM_NEG_BEFORE}(?:\s+(?!and\b|or\b|but\b)[\w'’/-]+){{0,5}}\s+(?:{item_pattern})",
        re.I,
    )
    done_before_re = re.compile(
        rf"{_ITEM_DONE_BEFORE}(?:(?:the|a|an|full|whole[\s-]?house|new)\s+){{0,3}}(?:{item_pattern})",
        re.I,
    )
    done_after_re = re.compile(
        rf"(?:{item_pattern})(?:(?:\s+(?!and\b|but\b)[\w'’/-]+){{0,6}})\s+{_ITEM_DONE_AFTER}",
        re.I,
    )
    owner_re = re.compile(
        rf"\b(?:home)?owner\s+(?:will|is)\s+(?:be\s+)?(?:\w+\s+){{0,2}}(?:{item_pattern})",
        re.I,
    )
    parts = re.split(r"([.;!\n]+)", text or "")
    out: list[str] = []
    for part in parts:
        if not part or re.fullmatch(r"[.;!\n]+", part) or not item_re.search(part):
            out.append(part)
            continue
        clauses = re.split(r"(,|\bbut\b)", part, flags=re.I)
        kept: list[str] = []
        for cl in clauses:
            if not cl or cl == "," or re.fullmatch(r"but", cl, re.I) or not item_re.search(cl):
                kept.append(cl)
                continue
            if (
                neg_before_re.search(cl)
                or done_before_re.search(cl)
                or done_after_re.search(cl)
                or owner_re.search(cl)
                or _CLAUSE_TIME_PAST.search(cl)
            ):
                kept.append(" ")
            else:
                kept.append(cl)
        out.append("".join(kept))
    return "".join(out)


def strip_negated_finish_phrases(text: str) -> str:
    """Remove clause-scoped 'no/not/without X, Y, or Z' finish lists and 'not in scope' clauses.

 In a 'No A, B, C, or D work' list the no applies to every item, including
 qualified nouns ('no new drywall', 'no interior paint', 'no garbage disposal',
 'no luxury vinyl') and partial-surface exclusions ('no drywall on ceiling').
 """
    cleaned = strip_not_in_scope_clauses(text or "")
    cleaned = re.sub(
        rf"(?:{_NO_NOT_COND}|"
        rf"\b(?:not(?!\s+(?:just|only)\b)|without|skip(?:ping)?|not\s+doing|exclud(?:e|ed|ing))\b)\s+"
        rf"{_FINISH_ITEM}{_NEG_SCOPE_TAIL}"
        rf"(?:\s*,\s*{_FINISH_ITEM}{_NEG_SCOPE_TAIL})*"
        rf"(?:\s*,?\s*(?:or|and)\s+{_FINISH_ITEM}{_NEG_SCOPE_TAIL})*",
        " ",
        cleaned,
        flags=re.I,
    )
    cleaned = re.sub(
        r"\b(?:not doing|dont do|don't do|we(?:'re| are) not touching|not touching)\s+"
        r"(?:the\s+)?"
        r"(?:kitchen|bath(?:room)?s?|floors?|flooring|paint)"
        r"(?:(?:\s*,\s*|\s+or\s+|\s+and\s+|\s+)(?:kitchen|bath(?:room)?s?|floors?|flooring|paint))*",
        " ",
        cleaned,
        flags=re.I,
    )
    cleaned = re.sub(
        rf"\b(?:{_FINISH_ITEM})\s+(?:later|excluded|out\s+of\s+scope|not\s+included|by\s+others)\b|"
        r"\b(?:home)?owner\s+(?:will|is)\s+(?:be\s+)?(?:the\s+)?(?:paint(?:ing)?|floors?|flooring)\b|"
        r"\bis\s+painting\s+after\b|"
        r"\bminus\s+(?:the\s+)?(?:paint(?:ing)?|floors?|flooring|kitchen|bath(?:room)?s?)\b",
        " ",
        cleaned,
        flags=re.I,
    )
    cleaned = re.sub(r"\bnot\s+a\s+gut\b", " ", cleaned, flags=re.I)
    return cleaned


_SINGLE_ROOM_GUT = re.compile(
    r"\b(?:(?:full\s+)?gut(?:ted|ting)?(?:\s+out)?(?:\s+(?:rehab|remodel|renovation|reno|job|to\s+(?:the\s+)?studs))?"
    r"(?:\s+(?:of|in|for|on))?\s+"
    r"(?:(?:the|a|an|this|our|that|one|1)\s+)?"
    r"(?:(?:entire|whole|old|existing|current|original|small|galley|main|hall|master|guest|half|full|powder|"
    r"upstairs|downstairs|front|rear|back|primary|second|2nd|first|1st|kids'?)\s+){0,2}"
    r"(?:\d+(?:\.\d+)?\s*(?:'|’|ft|feet)?\s*[x×]\s*\d+(?:\.\d+)?\s*(?:'|’|ft|feet)?\s+)?"
    r"(?:(?:hall|master|guest|half|full|main|powder|primary|small|galley)\s+)?"
    r"(?:kitchen|bath(?:room)?)\b(?:\s+(?:rehab|remodel|renovation|reno|job|to\s+(?:the\s+)?studs))?"
    r"|(?:(?:hall|master|guest|half|full|main|powder|primary|small|galley)\s+)?"
    r"(?:kitchen|bath(?:room)?)\s+(?:full\s+)?gut\b(?:\s+(?:rehab|remodel|renovation|reno|job|to\s+(?:the\s+)?studs))?)"
    r"(?!\s*(?:,|and\b|then\b|&|plus\b)\s*(?:(?:the|our|this|a|an)\s+)?(?:\w+\s+){0,2}"
    r"(?:kitchen|basement|bedrooms?|bath(?:room)?s?|laundry|garage|attic|hall(?:way)?|house|home|floor|rooms?))",
    re.I,
)


def _asks_gut(text: str) -> bool:
    """Whole-house gut only when gut names house/home/interior/to studs."""
    cleaned = re.sub(r"\bnot\s+a\s+gut\b", " ", text or "", flags=re.I)
    if len(_SINGLE_ROOM_GUT.findall(cleaned)) == 1:
        cleaned = _SINGLE_ROOM_GUT.sub(" ", cleaned)
    else:
        cleaned = re.sub(r"\b(?:kitchen|bath(?:room)?)\s+gut\b", " ", cleaned, flags=re.I)
    return bool(
        re.search(
            r"\bfull\s+gut\b|"
            r"\bgut\s+(?:rehab|remodel|renovation|reno|job|to\s+studs)\b|"
            r"\bstrip(?:ped)?\s+to\s+(?:the\s+)?studs\b|"
            r"\bgut\s+the\s+(?:whole\s+)?(?:house|home|interior)\b|"
            r"\b(?:whole|entire)\s+(?:house|home)\s+gut\b|"
            r"\bgut\s+(?:the\s+)?(?:house|home|interior)\b|"
            r"\bgut\s+to\s+studs\b",
            cleaned,
            re.I,
        )
    )


def _demo_only(text: str) -> bool:
    return bool(re.search(r"\bdemo(?:lition)?\s+only\b", text or "", re.I))


def _walls_stay(text: str) -> bool:
    return bool(re.search(r"\bwalls?\s+stay\b", text or "", re.I))


# "tape and mud 3 coats", "3 coats of drywall mud", "2 coats of primer": non-paint finish coats, not paint coats.
MUD_COATS = re.compile(
    r"\b(?:mud(?:ding)?|spackle[ds]?|spackling|compound|skim(?:\s+coat)?|plaster(?:ing)?|"
    r"tape\s+(?:and|&)\s+mud|prim(?:e|ed|ing|er)|waterproof(?:ing)?|redgard)\s+"
    r"(?:\w+\s+){0,2}?(?:\d+|one|two|three|four)?\s*coats?\b"
    r"|\b(?:\d+|one|two|three|four)\s+coats?\s+(?:of\s+)?"
    r"(?:(?:drywall|sheetrock|joint|skim|pva|kilz|stain[\s-]?blocking|shellac|oil|latex|acrylic)\s+){0,2}"
    r"(?:mud|spackle|compound|skim(?:\s+coat)?|plaster|primer|waterproofing|redgard|hydro\s*ban|kerdi)\b",
    re.I,
)


def _asks_paint(text: str) -> bool:
    cleaned = strip_negated_finish_phrases(text or "")
    cleaned = strip_excluded_item_clauses(cleaned, r"\bpaint(?:ing|ed)?\b|\bprime\s+and\s+paint\b")
    if re.search(
        r"\bpaint(?:ing|ed)?\b|\bprime\s+and\s+paint\b|\btouch-?up\b",
        cleaned,
        re.I,
    ):
        return True
    return bool(
        re.search(r"\bcoats?\b", MUD_COATS.sub(" ", cleaned), re.I)
        and re.search(r"\b(?:walls?|ceilings?)\b", cleaned, re.I)
    )


def _systems_only(text: str) -> bool:
    if _asks_gut(text):
        return False
    cleaned_sys = strip_excluded_item_clauses(
        strip_not_in_scope_clauses(text or ""),
        r"\bre-?wir(?:e|ed|ing)\b|\bwhole[-\s]?house\s+electric(?:al)?\b",
    )
    if not re.search(
        r"rewire|roof|boiler|re-?pipe|dumpster|cleanout|"
        r"panel\s+upgrade|200\s*a|permit\s+coordination|"
        r"systems?(?:\s*/\s*mep|\s+only|\s*/\s*rough)?|"
        r"rough\s*mep|mep\s+only|rough[\s-]?in\s+only",
        cleaned_sys,
        re.I,
    ):
        return False
    # "Systems only" / "walls stay" → no paint/rock/finish, even if a ban list leftover.
    if re.search(r"\bsystems?\s+only\b", text or "", re.I) or _walls_stay(text):
        return True
    cleaned = strip_negated_finish_phrases(text or "")
    if re.search(
        r"\bfram(?:e|ing)\b|\bsheet\s*rock\b|\bdrywall\b|\bpaint\b|\bprime\b|"
        r"basement finish|finished basement|\blvp\b|"
        r"full\s+close[\s-]?in|hang(?:ing)?\s+(?:and\s+)?(?:tape|mud)",
        cleaned,
        re.I,
    ):
        return False
    return True


def _asks_kitchen(text: str) -> bool:
    if _systems_only(text):
        return False
    cleaned = strip_negated_finish_phrases(text or "")
    cleaned = re.sub(r"\bmedicine\s+cabinets?\b", " ", cleaned, flags=re.I)
    if re.search(
        r"\b(?:no|without|skip)\s+(?:the\s+)?cabinets?\b|"
        r"\bcabinets?\s+(?:later|excluded|out of scope)\b|"
        r"\bnot\s+in\s+scope:[^\n]{0,80}cabinets?",
        text or "",
        re.I,
    ):
        return False
    return bool(
        re.search(
            r"kitchen\s+(?:remodel|renovation|reno|gut|cabinets?|hang|set|package)|"
            r"(?:remodel|renovation|reno)\s+(?:the\s+)?kitchen|"
            r"hang\s+(?:and\s+)?set(?:\s+cabinets?)?|"
            r"cabinet\s+(?:hang|install)|"
            r"new\s+kitchen|"
            r"\bcabinets?\b|"
            r"counter(?:top)?s?\b|"
            r"backsplash|"
            r"typical\s+kitchen|"
            r"full\s+kitchen|"
            r"galley\s+kitchen|"
            r"kitchen\s+island",
            cleaned,
            re.I,
        )
    )


# P7: "paint 400 sf of new drywall walls" names the surface to paint, not a hang.
PAINTED_DRYWALL_SURFACE = re.compile(
    r"\b(?:(?:new|bare|existing|primed)\s+)?(?:drywall|sheet\s*rock|wallboard)\s+(?:walls?|ceilings?|surfaces?)\b",
    re.I,
)
_HANG_WORDS = re.compile(
    r"\bhang|\binstall\w*\s+(?:(?!and\b|paint\w*\b|prime\w*\b)[\w/.-]+\s+){0,6}?(?:drywall|sheet\s*rock|rock)|"
    r"\b(?:replac\w*|repair\w*|redo(?:ing)?|re-?do(?:ing)?|skim(?:\s+coat\w*)?|demo\w*|remov\w*|tear(?:ing)?\s+out|rip(?:ping)?\s+out)"
    r"(?:\s+(?!and\b|paint\w*\b|prime\w*\b)[\w/.-]+){0,6}\s+(?:drywall|sheet\s*rock|wallboard)\b|"
    r"\btape\b|\bmud\b|\bspackle\b|"
    r"\bpatch|\bclose[\s-]?in\b|\bfinish\s+rock|\bcoats?\s+of\s+(?:mud|spackle|compound)",
    re.I,
)


_SURFACE_ADJ = re.compile(r"^(?:new|bare|existing|primed)\b", re.I)
_CLAUSE_BREAK = re.compile(r"[,.;:\n]")


def _names_painted_surface(text: str, match: re.Match) -> bool:
    """: "paint... new drywall walls" is a painted surface; ", sheetrock walls and ceilings," is a hang ask.

 A drywall/sheetrock + walls/ceilings phrase is the surface being painted only when it carries a
 surface adjective (new / bare / existing / primed) or paint/prime comes earlier in the same clause.
 """
    if _SURFACE_ADJ.match(match.group(0)):
        return True
    before = text[: match.start()]
    clause = _CLAUSE_BREAK.split(before)[-1] if before else ""
    return bool(re.search(r"\bpaint|\bprime", clause, re.I))


def drywall_is_only_paint_surface(text: str) -> bool:
    """Every drywall word names a surface being painted/primed, and nothing hangs or finishes rock."""
    t = text or ""
    if not re.search(r"\bpaint|\bprime", t, re.I) or _HANG_WORDS.search(t):
        return False
    matches = list(PAINTED_DRYWALL_SURFACE.finditer(t))
    if not matches or not all(_names_painted_surface(t, m) for m in matches):
        return False
    stripped = PAINTED_DRYWALL_SURFACE.sub(" ", t)
    return not re.search(r"\b(?:drywall|sheet\s*rock|wallboard)\b", stripped, re.I)


def _asks_rock(text: str) -> bool:
    if _systems_only(text):
        return False
    cleaned = strip_negated_finish_phrases(text or "")
    cleaned = strip_excluded_item_clauses(
        cleaned,
        r"\b(?:sheet\s*rock|drywall|wallboard|hang\s+rock|close[\s-]?in)\b",
    )
    if drywall_is_only_paint_surface(cleaned):
        return False
    return bool(
        re.search(
            r"full\s+close[\s-]?in|close[\s-]?in|"
            r"hang\s+sheet\s*rock|hang\s+rock|sheet\s*rock|drywall|"
            r"tape\s*(?:and|/)?\s*mud|finish\s+rock",
            cleaned,
            re.I,
        )
    )


def _strip_condition_notes(j: str) -> tuple:
    """(text with pure condition-note pieces blanked, whether a note was kept as an ask)."""
    pieces = re.split(r"[.;\n]+", j)
    kept_any = False
    room = (r"(?:(?:master|main|small(?:er)?|other|guest|back|front|kids?|spare|upstairs|downstairs|whole|entire|first|second|third|fourth|1st|2nd|3rd|4th|primary|large(?:r)?|big(?:ger)?|little|tiny|babys|rear|north|south|east|west|boys|girls|middle|extra|left|right|corner|end|upper|lower)(?:bedroom|bathroom|kitchen|hall|hallway|closet|office|den)s?|"  # joined names (pricing_engine.lvp_room_text)
            r"(?:(?:living|dining|family|laundry|master|primary|guest|great|bonus|utility)\s+)?"
            r"(?:rooms?|kitchens?|bed\s*rooms?|bedrooms?|halls?|hallways?|baths?|bathrooms?|closets?|basements?|dens?|offices?|"
            r"foyers?|entry|entryway|attic|garage|porch|landing|nook|pantry|study|laundry|dining|sunroom|loft))")
    # The subject is a room: "Customer / Owner / We have the LVP" is owner-supplied material, and
    # "<room> will have / to have LVP" is an ask (2026-11-12).
    note = re.compile(
        r"^\s*(?:(?:right\s+now|currently|at\s+the\s+moment|today|now|for\s+now|fyi|note|also|as\s+of\s+now)\s*[:,]?\s*)?"
        rf"(?:no\s+(?:old|existing|original)\s+(?:lvp|lvt)\s+in|there\s+(?:is|are|was|were)|there's|(?:both\s+|all\s+)?(?:the\s+)?{room}"
        rf"(?:\s*(?:,\s*and|,|and|&)\s*(?:the\s+)?{room})*(?:\s+(?:floors?|flooring))?(?:\s+(?:already|currently|still|now|also))?\s+(?:has|have|had))\b")
    ask = re.compile(r"\b(?:wants?|needs?|should|has\s+to|have\s+to|got\s+to|gets?|replac\w*|install\w*|reinstall\w*|lay|put)\b")
    it_install = re.compile(
        r"^\s*(?:please\s+|then\s+|and\s+)?(?:(?:the\s+)?(?:customer|owner|homeowner|client)\s+|we\s+|they\s+)?(?:"
        r"(?:replace|install|reinstall|re-?lay|lay)\s+(?:it|them)\b|(?:remove|replace|demo\w*|tear\s+out|rip\s+out)\s+and\s+(?:replace|reinstall)\b"
        r"|install\s+(?:(?:new|the)\s+)?(?:(?:lvp|lvt|flooring)\s+)?over\s+(?:it|them)\b|put\s+(?:it|them)\s+(?:there|in|down)\b"
        r"|(?:wants?|needs?)\s+(?:it|them)\b(?!\s+(?:gone|left|to\s+stay|that\s+way|alone|kept|untouched))"
        r"|wants?\s+(?:it|them)\s+(?:replaced|removed|done|installed)\b|wants?\s+to\s+(?:remove|replace)\s+(?:it|them)\b"
        r"|(?:remove|tear\s+out|rip\s+out|pull\s+up|take\s+up|demolition)\s+(?:it|them|the\s+(?:old|existing)\s+(?:lvp|lvt))\b"
        r"|(?:tear|rip|pull|take)\s+(?:it|them)\s+(?:out|up)\b|demo\w*\s+(?:it|them)\b"
        r"|(?:lay|put|install)\s+(?:the\s+)?(?:new\s+)?(?:lvp|lvt|flooring)\s+(?:there|in\s+there|in\s+it)\b"
        r"|do\s+(?:it|them)\s+(?:too|as\s+well)\b"
        r"|do\s+(?:the\s+)?(?P<do_room>[a-z]+(?:\s+(?:room|area|nook))?)\s+(?:too|as\s+well)(?:\s*,?\s*please)?\s*$"
        r"|(?:we['’]?d|we\s+would|i['’]?d|i\s+would|(?:the\s+)?(?:customer|homeowner|owner|client)\s+would|they\s+would|she\s+would|he\s+would)\s+like\s+"
        r"(?:(?:it|them)(?:\s+(?:there|in\s+there|installed|replaced|removed|done(?!\s+later)))?|(?:new\s+)?lvp(?:\s+(?:there|in\s+there|installed))?)"
        r"(?:\s+with\s+(?:new\s+)?(?:lvp|lvt))?"
        r"(?:\s*,?\s*(?:too|please|as\s+well|also))*\s*$"
        r"|it\s+needs\s+(?:new\s+)?(?:lvp|lvt|flooring)\b|(?:include|add)\s+(?:it|them)(?:\s*,?\s*(?:too|please|as\s+well|also))*\s*$"
        r"|just\s+get\s+rid\s+of\s+(?:it|them)\b"
        r"|(?:just\s+)?(?:tear|rip|pull|take)\s+(?:it|them)\s+all\s+(?:out|up)\b|just\s+(?:tear|rip|pull|take)\s+(?:it|them)\s+(?:out|up)\b"
        r"|get\s+rid\s+of\s+(?:it|them)\b)")
    removal_clause = re.compile(
        r"\b(?:remov(?:e|ed|ing|al)|tear(?:ing)?\s+(?:out|up)|demo(?:lish|lition)?|rip(?:ping)?\s+(?:out|up)|"
        r"pull(?:ing)?\s+(?:out|up)|take\s+(?:out|up))\b")
    other_removal = sum(1 for x in pieces if re.search(r"\blvp\b|\blvt\b|luxury vinyl", x) and removal_clause.search(x)
                        and not note.search(x))
    for i, piece in enumerate(pieces):
        if re.search(r"\blvp\b|\blvt\b|luxury vinyl", piece) and note.search(piece) and not ask.search(piece) \
                and not re.search(r"\b(?:has|have|had)\s+(?:\w+\s+)?(?:lvp|lvt)\s+for\b", piece):
            nxt = next((x for x in pieces[i + 1:] if x.strip()), "")
            # A removal "it" ask ("Remove it", "Remove the old LVP") keeps the note as the LVP ask only
            # when the job has no other LVP removal ("Remove the LVP. The bedroom has old LVP; remove
            # it." stays removal only).
            removal_it = bool(re.match(r"^\s*(?:please\s+|then\s+)?(?:remove|tear\s+out|rip\s+out|pull\s+up|take\s+up|demolition)\b(?!\s+and\s+(?:replace|reinstall))", nxt)) \
                and not re.search(r"\b(?:install|replace|reinstall|new)\b", nxt)
            own_removal = 1 if (re.search(r"\blvp\b|\blvt\b", nxt) and removal_clause.search(nxt)) else 0
            m_it = it_install.search(nxt)
            if m_it and m_it.groupdict().get("do_room") and not re.search(rf"\b{re.escape(m_it.group('do_room'))}s?\b", piece):
                m_it = None
            if m_it and re.search(r"(?:^|\b)(?:there\s+(?:is|are|was|were)|there['’]s)\s+no\s+(?:lvp|lvt|flooring)\s+in\s+\S+.*(?:\b(?:or|nor)\b|,\s*no\s+)", piece) \
                    and re.match(r"\s*(?:please\s+)?install\s+(?:it|them)\s*$", nxt) \
                    and re.search(r"\d\s*(?:'|’|ft|feet)?\s*(?:x|×|by)\s*\d|\d\s*(?:sf|sq\.?\s*ft)", j):
                # "There is no LVP in the hall or bedroom now. Install it." with sized rooms (as on f6277d5);
                # g05 follow-up (2026-12-05): the reader's rewrite ("in the hall, no bedroom now") is the
                # same or-note. (2026-12-05): re.search removes prefix sensitivity ("TEST "), and when
                # no floor/room size is given the pronoun install stays an LVP ask (board holds naming rooms).
                m_it = None
            if not m_it or (removal_it and other_removal - own_removal > 0):
                pieces[i] = " "
            else:
                kept_any = True
    return ".".join(pieces), kept_any

def _note_kept_as_ask(j: str) -> bool:
    return _strip_condition_notes(j)[1]


def _asks_lvp(text: str) -> bool:
    given = text or ""
    try:
        from pricing_engine import lvp_demo_only_rewrite as _demo_only
        text = _demo_only(text or "")  # a demo-only tear-out after an LVP note is no LVP ask (2026-11-12)
    except ImportError:
        pass
    cleaned = strip_negated_finish_phrases(text or "")
    cleaned = strip_excluded_item_clauses(
        cleaned,
        r"\b(?:lvp|lvt|luxury\s+vinyl(?:\s+planks?)?|vinyl\s+planks?|flooring|floors?)\b",
    )
    j = cleaned.lower()
    # removal-only LVP ("Remove the old LVP", "Tear out the LVP and install
    # carpet") is not an LVP install. A clause that removes LVP and installs nothing is dropped.
    # 2026-11-12: a current-condition note ("The bedroom has old LVP.", "Right now the hall has no
    # LVP.") is not an install ask unless the next piece installs / replaces it.
    # The rewrite can drop the "it" of an it-ask ("The bedroom has old LVP. Tear it out." →
    # "… demolition."): a note the typed job keeps as an ask keeps the LVP ask (2026-11-12).
    try:
        from pricing_engine import raw_job_text as _raw_job_text, lvp_pulled_as_removed as _pulled, lvp_reader_text as _reader
        typed = _reader(_raw_job_text(given))
        j = _pulled(j)
    except Exception:
        typed = text or ""
    try:
        from pricing_engine import lvp_all_rooms_cut as _all_cut
        if _all_cut(given):
            return False  # every sized room is cut: no LVP row (2026-11-12)
    except ImportError:
        pass
    # An LVP mention that is only a cut sentence ("No old LVP flooring in the bedroom.", "Don't install
    # old LVP in the bedroom.") is no LVP ask (2026-11-12).
    try:
        from job_counts import lvp_scope_cuts as _scope_cuts
        bare = typed
        cuts_rooms, _cuts_only, cuts_clauses = _scope_cuts(typed)
        old_cuts = [c for c in cuts_clauses if re.search(r"\b(?:old|existing|original)\b", c, re.I)]
        for cut in old_cuts:
            bare = bare.replace(cut.strip(), " ")
        # Only the "old / existing" cuts: "Please do not install LVP in the bedroom." alone still asks
        # for the other rooms (a682141 keep).
        if old_cuts and not re.search(r"\blvp\b|\blvt\b|luxury vinyl|\bflooring\b", bare, re.I):
            return False
        if cuts_rooms and any(
            c not in old_cuts
            and re.search(r"\b(?:do\s+not|don['’]?t|dont)\s+install\b", c, re.I)
            and re.search(r"\blvp\b|\blvt\b|luxury\s+vinyl", c, re.I)
            for c in cuts_clauses
        ):
            return True
        # The cut is no ask beside other LVP words either: "Remove the LVP. No old LVP flooring in the
        # bedroom." is removal only (review 2026-11-13).
        for cut in old_cuts:
            j = j.replace(cut.strip().lower(), " ")
        if old_cuts:
            # The board text may word the cut its own way ("… in the bedroom closet, no kitchen pantry.").
            j = re.sub(r"(?:^|(?<=[.;\n]))\s*no\s+(?:old|existing|original)\s+(?:lvp|lvt|luxury\s+vinyl|vinyl\s+planks?)\b[^.;\n]*",
                       " ", j)
    except ImportError:
        pass
    # Read before the negated-phrase strip blanks "no LVP" out of a note ("There is no LVP in the
    # hall or bedroom now. Install it in the hall.") — the board bills the hall (2026-11-12).
    if _note_kept_as_ask(typed.lower()):
        return True
    j, _kept = _strip_condition_notes(j)
    kept = [
        # "Remove & replace the LVP" is held (as on 3545432): "&" splits only where "and" would have
        # split before the ask's "&" form was read (review 2026-11-13).
        clause for clause in re.split(r"[.;\n]+|\band\b|(?<!\bremove\s)(?<!\bremove)&|\bthen\b", j)
        if not (
            re.search(r"\blvp\b|\blvt\b|luxury vinyl", clause)
            and re.search(
                r"\b(?:remov(?:e|ed|ing|al)|tear(?:ing)?\s+(?:out|up)|demo(?:lish|lition)?|rip(?:ping)?\s+(?:out|up)|"
                r"pull(?:ing)?\s+(?:out|up)|take\s+(?:out|up))\b",
                clause,
            )
            # "new floor tile", "new floor is carpet" name another floor, not new LVP.
            and not re.search(r"\b(?:install|lay|new(?!\s+(?:carpet|tile|hardwood|laminate|wood|"
                              r"floors?\s*[-–—:(,]*\s*(?:tiles?|is|are|will|of|in\s+tile|carpet|hardwood|laminate|wood|coverings?))\b)|put\s+(?:in|down))\b", clause)
        )
    ]
    j = " . ".join(kept)
    if re.search(r"\blvp\b|\blvt\b|luxury vinyl", j):
        return True
    # "… removed and new floors / flooring" asks for new LVP as "with new floors" does (review 2026-11-13).
    if re.search(r"\b(?:install|new|replace)\s+flooring\b", j):
        return True
    # "… needs LVP removed and / & / then / with new floor(s)." asks for new LVP there (the same
    # reading as the room reader, pricing_engine.lvp_need_new_lvp); "new floor tile", "New floor is
    # carpet.", a separate "New floors." sentence and a bathroom's new floors do not (review 2026-11-13).
    try:
        from pricing_engine import lvp_need_new_lvp as _need_new
    except ImportError:
        return False
    return any(re.search(r"(?i)\bneeds?\s+(?:the\s+)?(?:old\s+|existing\s+)?(?:lvp|lvt)\s+removed\b", sent) and _need_new(sent)
               and re.search(r"(?i)\bnew\s+floors?\b", sent)
               for sent in re.split(r"[.;!?\n]+\s*", typed or ""))


_BASEBOARD_HEATER_RE = re.compile(
    r"\b(?:(?:electric|hydronic|hot[\s-]+water|steam)\s+)?baseboards?\s+"
    r"(?:heaters?|heat(?:ing)?|radiators?|units?|thermostats?|covers?|elements?|fins?|zones?)\b|"
    r"\b(?:electric|hydronic|hot[\s-]+water)\s+baseboards?\b",
    re.I,
)


_BASEBOARD_CONDITION_RE = re.compile(
    r"\b(?:has|have|had|is|are|was|were|there['’]s|there\s+(?:is|are|was|were))\s+no\s+(?:(?:old|existing|current|any)\s+)?"
    r"baseboards?\b(?:\s+(?:now|yet|currently|today|there|in\s+(?:the\s+)?\w+))*",
    re.I,
)


def _asks_baseboard(text: str) -> bool:
    cleaned = strip_negated_finish_phrases(text or "")
    cleaned = _BASEBOARD_HEATER_RE.sub(" ", cleaned)
    # g05 follow-up (2026-12-05): "the bedroom has no baseboards" is a site condition, not a baseboard ask
    # (g05 keeps "has no X" text so "the hall has no LVP now" is not an exclusion; it must not add base either).
    cleaned = _BASEBOARD_CONDITION_RE.sub(" ", cleaned)
    return bool(
        re.search(
            r"\bbaseboards?\b|"
            r"(?:3-1/4|3-14|3\.25)(?:\s*(?:\"|”|-?\s*in\.?|-?\s*inch(?:es)?))?\s+(?:base(?:board)?|trim|mould?ing)\b|"
            r"shoe\s*mould?ing",
            cleaned,
            re.I,
        )
    )


_CIRCUIT_APPLIANCES = (
    r"(?:garbage\s+)?disposals?|dishwashers?|\bDW\b|microwaves?|\bOTR\b|fridges?|refrigerators?|freezers?|"
    r"(?:(?:gas|electric)\s+)?(?:ranges?|stoves?)|(?:wall\s+)?ovens?|cook\s*tops?|dryers?|washers?|washing\s+machines?"
)
_APPLIANCE_CIRCUIT_MENTION = re.compile(
    rf"\b(?:circuits?|breakers?|home[\s-]?runs?)\s+(?:for|to|on)\s+(?:(?:the|a|an|new|its|their)\s+)*"
    rf"(?:{_CIRCUIT_APPLIANCES})(?:\s*(?:,|&|\band\b|\bor\b)\s*(?:(?:the|a|an|new)\s+)*(?:{_CIRCUIT_APPLIANCES}))*\b"
    rf"|\b(?:{_CIRCUIT_APPLIANCES})(?:\s*(?:,|&|\band\b|\bor\b)\s*(?:{_CIRCUIT_APPLIANCES}))*"
    rf"\s+(?:circuits?|breakers?|home[\s-]?runs?)\b",
    re.I,
)


# "2 new circuits: one for the microwave and one for the bedroom" — the "one for X" names that circuit's appliance.
_ONE_FOR_APPLIANCE = re.compile(
    rf"\b(?:one|two|\d+|another|the\s+other)\s+(?:for|to|on)\s+(?:(?:the|a|an|new|its|their)\s+)*(?:{_CIRCUIT_APPLIANCES})\b",
    re.I,
)
_CIRCUIT_WORD = re.compile(r"\b(?:circuits?|breakers?|home[\s-]?runs?)\b", re.I)


def _mask_one_for(sentence: str) -> str:
    return _ONE_FOR_APPLIANCE.sub(" one circuit ", sentence) if _CIRCUIT_WORD.search(sentence) else sentence


def mask_appliance_circuits(text: str) -> str:
    """(10:36 PM): a circuit for an appliance never adds that appliance's install labor by itself.
 "circuit for the dishwasher" / "dishwasher circuit" is wiring; only an install / replace / mount ask for the
 appliance itself is the install. The appliance names in those circuit phrases are hidden from the install
 checks (job_reader._clause_asks_install, the disposal ask, scope_flags._asks_fixture, the Shop disposal)."""
    out = _APPLIANCE_CIRCUIT_MENTION.sub(" circuit ", text or "")
    return "".join(_mask_one_for(part) for part in re.split(r"([.;\n]+)", out))


def _asks_fixture(text: str, word: str) -> bool:
    w = (word or "").strip().lower()
    if not w:
        return False
    stems = {
        "vanity": r"vanit(?:y|ies)",
        "toilet": r"toilets?",
        "faucet": r"faucets?",
        "disposal": r"disposals?",
        "dishwasher": r"dishwashers?",
    }
    pat = stems.get(w, rf"{re.escape(w)}s?")
    cleaned = mask_appliance_circuits(strip_negated_finish_phrases(text or ""))
    cleaned = strip_excluded_item_clauses(cleaned, rf"\b{pat}\b")
    return bool(re.search(rf"\b{pat}\b", cleaned, re.I))


_NON_MEP_THROUGHOUT = re.compile(
    r"\b(?:paint\w*|primer?|walls?|ceilings?|trim|baseboards?|casing|lvp|lvt|"
    r"flooring|floors?|carpet|hardwood|laminate|tile\w*|drywall|sheetrock|"
    r"doors?|windows?|cabinets?|roof\w*|insulat\w*|fram\w*)\b",
    re.I,
)
_THROUGHOUT_NEW_CLAUSE = re.compile(
    r"\b(?:and|but|then|plus|also)\s+(?:paint\w*|install\w*|replace\w*|add\w*|"
    r"swap\w*|change\w*|set|mount\w*|hang\w*|put|lay\w*|update\w*|upgrade\w*|"
    r"tile\w*|frame\w*|demo\w*|remove\w*|refinish\w*|sand\w*)\b",
    re.I,
)


_FULL_SCOPE_RENO = re.compile(
    r"\bfull\s+scope\b|\b(?:fram\w*.*(?:sheetrock|drywall)|(?:sheetrock|drywall).*fram\w*)\b",
    re.I | re.S,
)


def _items_throughout(
    cleaned: str,
    items_pat: str,
    *,
    max_gap: int = 48,
    allow_after: bool = True,
    allow_reno_comma_list: bool = False,
) -> bool:
    """True when `throughout` actually qualifies `items_pat` within the same sentence/clause."""
    is_full_reno = bool(allow_reno_comma_list and _FULL_SCOPE_RENO.search(cleaned or ""))
    src = re.sub(r"\.\s+(?=[a-z])", ", ", cleaned or "") if is_full_reno else (cleaned or "")
    for sent in re.split(r"[.;!?\n]+", src):
        if not sent or "throughout" not in sent.lower():
            continue
        for m in re.finditer(
            rf"\b(?:{items_pat})\b([^.;!?\n]{{0,{max_gap}}})\bthroughout\b",
            sent,
            re.I,
        ):
            gap = m.group(1)
            if _THROUGHOUT_NEW_CLAUSE.search(gap):
                continue
            if _NON_MEP_THROUGHOUT.search(gap):
                if not (is_full_reno and gap.lstrip().startswith(",")):
                    continue
            return True
        if allow_after:
            for m in re.finditer(
                rf"\bthroughout\b([^.;!?\n]{{0,{max_gap}}})\b(?:{items_pat})\b",
                sent,
                re.I,
            ):
                gap = m.group(1)
                if _NON_MEP_THROUGHOUT.search(gap) or _THROUGHOUT_NEW_CLAUSE.search(gap):
                    continue
                if _NON_MEP_THROUGHOUT.search(sent[:m.start()]):
                    continue
                return True
    return False


def asks_whole_finish_electric(text: str) -> bool:
    """Whole-house finish electric. A single named device is not enough."""
    cleaned = strip_negated_finish_phrases(text or "")
    if re.search(r"finish(?:ing)?\s+electric|electrical\s+fixtures", cleaned, re.I):
        return True
    return _items_throughout(
        cleaned,
        r"devices|outlets|switches|lights",
        max_gap=48,
        allow_after=True,
        allow_reno_comma_list=True,
    )


def asks_whole_finish_plumbing(text: str) -> bool:
    """Whole-house finish plumbing. One kitchen sink or faucet is not enough."""
    cleaned = strip_negated_finish_phrases(text or "")
    if re.search(r"finish(?:ing)?\s+plumb|plumbing\s+fixtures|fixtures?\s+throughout", cleaned, re.I):
        return True
    return _items_throughout(cleaned, r"toilets|faucets", max_gap=40, allow_after=False)


def asks_cabinet_crown(text: str) -> bool:
    """Crown, light rail, or cabinet trim. Baseboard, casing, door trim, and window trim do not count."""
    cleaned = strip_negated_finish_phrases(text or "")
    return bool(re.search(
        r"\bcrown(?:\s+molding)?\b|\blight\s+rail\b|\bcabinet\s+trim\b",
        cleaned,
        re.I,
    ))


def _asks_finish_mep_trim(text: str) -> bool:
    """Whole-house finish MEP. Bare faucet is a fixture line, not this package."""
    cleaned = strip_negated_finish_phrases(text or "")
    if re.search(
        r"finish(?:ing)?\s+(?:mep|electric|electrical|plumb)|"
        r"finish(?:ing)?\s+(?:electric|electrical|plumb)\w*\s+trim|"
        r"\bregisters?\b.*\b(finish|trim)\b|"
        r"\b(finish|trim)\b.*\bregisters?\b",
        cleaned,
        re.I,
    ):
        return True
    return _items_throughout(
        cleaned,
        r"devices|covers|faucets|fixtures|toilets",
        max_gap=40,
        allow_after=True,
        allow_reno_comma_list=True,
    )


def _asks_bath_or_wet_floor(text: str) -> bool:
    cleaned = strip_negated_finish_phrases(text or "")
    return bool(
        re.search(
            r"bath(?:room)?\s+floor|ceramic\s+(?:tile\s+)?bath|porcelain\s+(?:tile\s+)?bath|"
            r"tile\s+bath(?:room)?\s+floor|bath(?:room)?.{0,24}(?:ceramic|porcelain|floor\s+tile)|"
            r"wet[-\s]?area|shower(?:\s*/\s*tub)?\s+surround|waterproofing\s+membrane",
            cleaned,
            re.I,
        )
    )


def _is_kitchen_menu(text: str) -> bool:
    if _systems_only(text):
        return False
    cleaned = strip_negated_finish_phrases(text or "").lower()
    if re.search(r"finished basement|finish basement", cleaned):
        return False
    if (
        re.search(r"\brehang\b", cleaned)
        and re.search(r"\bkitchen\b|\bcabinets?\b|\bbase\b", cleaned)
        and not re.search(
            r"typical kitchen|full kitchen|kitchen remodel|kitchen renovation|demo kitchen",
            cleaned,
        )
    ):
        return True
    if re.search(r"typical kitchen|full kitchen|kitchen remodel|kitchen renovation", cleaned):
        return True
    if re.search(r"hang\s+\d+\s+wall|set\s+\d+\s+base|\d+\s+pantry", cleaned):
        return True
    return bool(re.search(r"\bkitchen\b", cleaned) and re.search(r"remodel|cabinets|hang and set", cleaned))


def _asks_finish_on_gut(text: str) -> bool:
    cleaned = strip_negated_finish_phrases(text or "")
    cleaned = re.sub(
        r"\b(?:no|not|without|skip)\s+(?:the\s+)?(?:paint|primer|flooring|cabinets?|tile|"
        r"devices?|faucets?|toilets?|covers?|stops?)\b",
        " ",
        cleaned,
        flags=re.I,
    )
    if _asks_finish_mep_trim(cleaned):
        return True
    return bool(
        re.search(
            r"\bpaint\b|\bprimer\b|\bprime\s+and\s+paint\b|"
            r"\blvp\b|\blaminate\b|\bhardwood\b|\bcarpet\b|\bflooring\b|"
            r"finish\s*/\s*trim|trim[\s-]?out|finish(?:ing)?\s+trim|"
            r"\bcabinets?\b|\btile\b|"
            r"\bdevices?\b|\bfaucets?\b|\btoilets?\b",
            cleaned,
            re.I,
        )
    )


@dataclass(frozen=True)
class ScopeFlags:
    raw: str
    cleaned: str
    systems_only: bool
    demo_only: bool
    walls_stay: bool
    wants_kitchen: bool
    wants_rock: bool
    wants_paint: bool
    wants_lvp: bool
    wants_gut: bool
    wants_finish_on_gut: bool
    wants_finish_mep_trim: bool
    wants_bath_or_wet_floor: bool
    wants_baseboard: bool
    wants_kitchen_menu: bool
    rules_version: str = RULES_VERSION

    def asks_fixture(self, word: str) -> bool:
        return _asks_fixture(self.raw, word)


def parse_scope_flags(job: str) -> ScopeFlags:
    """Scope flags for a job text. The LVP ask reads the job as typed too (raw_job_text), and two typed
 jobs can share one board text ("The kitchen / bathroom has old LVP. Tear it out. Demo only. Install
 LVP in the closet." both read "… Install LVP in the closet."), so the cache key is the board text
 and the typed job together (review 2026-11-13: run-order leak)."""
    text = job or ""
    try:
        from pricing_engine import raw_job_text as _raw_job_text
        typed = _raw_job_text(text)
    except Exception:
        typed = text
    return _parse_scope_flags_cached(text, typed)


parse_scope_flags.cache_clear = lambda: _parse_scope_flags_cached.cache_clear()  # type: ignore[attr-defined]


@lru_cache(maxsize=256)
def _parse_scope_flags_cached(job: str, typed: str) -> ScopeFlags:
    text = job or ""
    return ScopeFlags(
        raw=text,
        cleaned=strip_negated_finish_phrases(text),
        systems_only=_systems_only(text),
        demo_only=_demo_only(text),
        walls_stay=_walls_stay(text),
        wants_kitchen=_asks_kitchen(text),
        wants_rock=_asks_rock(text),
        wants_paint=_asks_paint(text),
        wants_lvp=_asks_lvp(text),
        wants_gut=_asks_gut(text),
        wants_finish_on_gut=_asks_finish_on_gut(text),
        wants_finish_mep_trim=_asks_finish_mep_trim(text),
        wants_bath_or_wet_floor=_asks_bath_or_wet_floor(text),
        wants_baseboard=_asks_baseboard(text),
        wants_kitchen_menu=_is_kitchen_menu(text),
    )


# a bare open-and-close (shape + sf, no scope) holds for scope. Never a default package.
# "Open the wall and close it back up" is the same shape.
OPEN_THEN_CLOSE = (
    r"\bopen(?:\s+up)?\s+(?:the\s+|a\s+|this\s+|that\s+|those\s+|these\s+)?(?:\w+\s+)?(?:walls?|ceilings?)"
    r"(?:\s+up)?\s+and\s+close\s+(?:it|them|(?:the\s+)?(?:walls?|ceilings?))?(?:\s+back)?(?:\s+up)?"
)
_OC_WORDS = re.compile(r"open[\s-]?and[\s-]?close|open[\s/]+patch[\s/]+close|" + OPEN_THEN_CLOSE, re.I)
# The wall or ceiling being opened is not a scope by itself: no openings, no patch sf.
_OC_TARGET = re.compile(r"\b(?:the|a|this|that|those|these|it|them|back|up)\b|\bwalls?\b|\bceilings?\b", re.I)
_OC_WORK = re.compile(
    r"\bpatch|\bholes?\b|\bsheet\s*rock|\bdrywall|\brock\b|\binsulat|\bpaint|\bprim(?:e|er|ing)\b|\bfram(?:e|ing)\b|"
    r"\blvp\b|\blvt\b|\bfloor|\bbaseboard|\btrim\b|\bdoors?\b|\boutlets?\b|\breceptacles?\b|\bswitch|"
    r"\blights?\b|\bplumb|\belectric|\bwir(?:e|ing)\b|\bpipe|\btile|\bcabinet|\btape\b|\bmud\b|\bspackle|"
    r"\bcover|\bconceal|\bopenings?\b|\bsystems?\b|\bmep\b|\brough\b",
    re.I,
)


def bare_open_and_close(text: str) -> bool:
    """Open-and-close named with nothing but the size: no patch, opening, rock, or other scope."""
    t = text or ""
    if not _OC_WORDS.search(t):
        return False
    rest = _OC_WORDS.sub(" ", t)
    return not _OC_WORK.search(rest)

