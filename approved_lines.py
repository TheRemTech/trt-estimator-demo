"""Ed's approved labor lines of 2026-11-24 (5:09 PM ET, cards /; ). What the typed job asks for.

Prices are on the cards (low = high). Nothing here holds a price.
"""

from __future__ import annotations

import re
from typing import Optional

THRESHOLD = "Install threshold (labor)"
# Rows that were already on the cards and did not fire on plain wording (consolidate, clean up the mapping).
TRANSITION = "Install transition / reducer (labor)"
CLAMSHELL = "Clamshell trim installed (labor)"
SHOE = "Install quarter-round / shoe (labor)"
COVE = "4.5 inch vinyl cove baseboard"
SKIM = "Skim coat wall / ceiling (labor)"
APPLIANCE_HAUL = "Haul away old appliance (labor)"
LIGHT_BAR = "Install vanity light bar (labor)"
ROUGH_VANITY = "Vanity supply and drain rough-in (labor)"
THRESHOLD_SKU = "tile-threshold-msi-thd2wh4x36db"
BASE_525 = "Install 5-1/4 in baseboard (labor)"
WASHER_OR_DRYER = "Washer or dryer reinstall on existing hookups (labor)"
WASHER_DRYER = "Washer / dryer reinstall on existing hookups (labor)"
MIRROR = "Hang standalone mirror (labor)"
VANITY_RUN = "Vanity plumbing run (labor)"
DRYWALL_PATCH = "Drywall patch paint-ready (labor)"
BASE_REMOVAL = "Baseboard removal (labor)"
VANITY_PARTS = "Vanity drains and supply lines (labor)"
SUPPLY_LINE = "Replace supply line (labor)"
SINK_DRAIN = "Sink drain and P-trap replacement (labor)"
PEDESTAL_SINK = "Pedestal sink install (labor)"
WALL_HUNG_SINK = "Wall-hung sink install (labor)"
SINK_BLOCKING = "Sink blocking retrofit (labor)"
SINK_INSTALL_SUPPLY_SKU = "plumbing-plumbshop-braided-ss-supply-30-314316815"
# the rest of the sink install parts (the owner's assistant's 2:35 PM list).
SINK_SILICONE_SKU = "sealant-ge-silicone2-white-10oz-100070329"
SINK_PUTTY_SKU = "plumbing-oatey-putty-14oz-31166-202312407"
WALL_HUNG_LAG_SKU = "fastener-hillman-lag-5-16x3-5pk-204794777"
FAUCET_ON_EXISTING_SINK = "Replace sink faucet on existing sink (labor)"
TOILET_SUPPLY_SKU = "plumbing-brasscraft-toilet-supply-20-100455708"
FAUCET_SUPPLY_SKU = "plumbing-brasscraft-faucet-supply-20-100459572"
LAV_TRAP_SKU = "plumbing-everbilt-ptrap-125-333526935"
# "Use the chrome pop-up drain 306659936." (was the polished brass 306659940)
POPUP_OVERFLOW_SKU = "plumbing-pfwaterworks-popup-overflow-chrome-306659936"
POPUP_NO_OVERFLOW_SKU = "plumbing-pfwaterworks-popup-no-overflow-306659981"

_N_WORD = {"a": 1, "an": 1, "one": 1, "two": 2, "both": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
           "eight": 8, "nine": 9, "ten": 10}
_COUNT = r"(?:\d+|a|an|one|two|both|three|four|five|six|seven|eight|nine|ten)"


def _n(word: object) -> int:
    text = str(word or "").strip().lower()
    return int(text) if text.isdigit() else _N_WORD.get(text, 1)


def _sentences(text: str) -> list[str]:
    # "5-1/4 in. baseboard", "40 lf. of": a unit's period does not end the sentence. A capital letter after it does
    # ("Living area 1400 sf. Patch the wall, 4x4." read the house's 1,400 sf as the patch: $N).
    text = re.sub(r"(?i)(\d\s*-?\s*(?:in|inch|ft|lf|sf|sq))\.(?=\s*(?:(?-i:[a-z,(])|\d+\s*(?:lf|ft)\b))", r"\1", text or "")
    # An inch size stays with the word it sizes even when a phone capitalizes that word ("5-1/4 in. Baseboard, 40 lf."
    # must keep its baseboard tier; ET review of 3894016).
    text = re.sub(r"(?i)(\d\s*-?\s*(?:in|inch))\.(?=\s*(?:baseboards?|base\b|casing|crown|trim|moulding|molding|drywall|sheet\s?rock|"
                  r"plywood|sub-?floor|tiles?|boards?)\b)", r"\1", text)
    return [p for p in re.split(r"[;\n!?]+|\.(?!\d)", text) if p.strip()]


# --- 1) a measured drywall patch area ---------------------------------------------------------------------------------
_NOT_DRYWALL = re.compile(
    r"(?i)\b(?:roof\w*|shingles?|asphalt|concrete|cement|stucco|brick\w*|siding|deck\w*|driveway|sidewalk|masonry|"
    r"(?:sub-?)?floor\w*|tiles?|carpet|hardwood|lvp|membrane|vinyl|fence|gutters?|foundation)\b")
# Another job's area: "Patch as needed, install 400 sf of LVP"; "patch walls after 900 sf of demo".
_OTHER_WORK = re.compile(
    r"(?i)\b(?:install\w*|hang\w*|lay\w*|til(?:e|ing)|remov\w*|demo\w*|tear\w*|rip\w*|replac\w*|refinish\w*|sand\w*|skim\w*|"
    r"clean\w*|insulat\w*|fram\w*|build\w*|paint\w*|prim\w*|frame\w*|gut\w*|haul\w*|finish\w*|texture\w*|wallpaper\w*|rewire\w*)\b")
_OTHER_AREA = re.compile(
    r"(?i)^\s*(?:of\s+)?(?:(?:new|old|existing)\s+)?(?:living|house|home|bath\w*|bed\w*|kitchen|basement|room|apartment|condo|lvp|lvt|"
    r"laminate|carpet|hardwood|insulation|trim|flooring|floors?|tile|backer|sub-?floor|backsplash|wallpaper|texture)\b")
_HOLE_COUNT = re.compile(r"(?i)\b(?:\d+|two|three|four|five|six)\s+(?:small\s+|little\s+|tiny\s+)*(?:drywall\s+)?holes?\b")


_DRYWALL_WORD = r"(?:drywall|sheet\s?rock|green\s?board|wall\s?board|gypsum)"
_HUNG = re.compile(
    rf"(?i)\b(?:hang\w*|install\w*|replac\w*|put\s+up|re-?rock\w*|close[\s-]?in|new)\b[^.;,\n]*?\b{_DRYWALL_WORD}\b|"
    rf"\b(?:{_DRYWALL_WORD}|rock)(?:ing)?\s+(?:the|all|both|new|walls?|ceilings?|basement|garage)\b|\bclose[\s-]?in\b|\bre-?rock\w*\b")


def drywall_hung(job: str) -> bool:
    """Drywall itself is hung, replaced or closed in. A toilet, LVP or faucet installed beside a patch is not that."""
    for sentence in _sentences(job):
        for clause in re.split(r",|\band\b|&|\bthen\b", sentence):
            if not re.search(r"(?i)\bpatch", clause) and _HUNG.search(clause):
                return True
    return False


def patch_area_sf(job: str) -> Optional[float]:
    """Stated drywall patch sf ("patch 9 sf", "patch walls 9 sf", "120 sf of drywall patches"). None when the job counts
 holes (the Small drywall patch lines), gives no sf, or patches something that is not drywall."""
    import paint_materials as pm

    text = re.sub(r"(?i)Patch-only visit\.\s*\d+\s+small drywall holes?\.", " ", job or "")  # the reader's own note
    if _HOLE_COUNT.search(text):
        return None
    total = 0.0
    for sentence in _sentences(re.sub(r"(?i)\bsq\.\s*(?=f(?:t|eet)\b)", "sq ", text)):
        # "on the second floor" is a place, and "drywall" names the patch whatever else the sentence does.
        place = re.sub(r"(?i)\b(?:first|second|third|1st|2nd|3rd|main|ground|upper|lower|top)\s+floors?\b", " ", sentence)
        if re.search(r"(?i)\b(?:drywall|sheet\s?rock)\b", sentence) or not _NOT_DRYWALL.search(place):
            total += sum(
                sf for sf, gap, after in pm.patch_sf_values(sentence)
                if len(gap) <= 60 and not _OTHER_WORK.search(gap) and not _OTHER_AREA.match(after)
            )
    if total <= 0:
        total = _patch_dims_sf(text)
    return round(total, 2) if total > 0 else None


_PATCH_DIMS = re.compile(
    r"(?i)(\d+(?:\.\d+)?)\s*(ft\.?|feet|foot|'|in\.?|inch(?:es)?|\")?\s*(?:x|by)\s*(\d+(?:\.\d+)?)\s*(ft\.?|feet|foot|'|in\.?|inch(?:es)?|\")?(?![\w.])")
_ROOM_WORD = re.compile(r"(?i)\b(?:bed|bath|living|dining|family|laundry|powder)\s?rooms?\b|\b(?:room|kitchen|basement|garage|hall(?:way)?|closet|foyer|den|office|attic)s?\b")


def _patch_dims_sf(text: str) -> float:
    """ET review of ca457b4: a patch sized as dimensions is a size ("Patch the wall, 4x4." is 16 sf; "Patch the ceiling
 where the fan was, 12x12 inches." is 1 sf; "Patch a 2 ft by 2 ft section of wall."). Only in the sentence that
 patches, only on a wall, ceiling or drywall, never beside a room word (a room's own size), and never over 64 sf
 (a larger opening is a hang, not a patch): those stay a HOLD."""
    total = 0.0
    for x in _sentences(text or ""):
        if not re.search(r"(?i)\bpatch", x) or not re.search(rf"(?i)\bwalls?\b|\bceilings?\b|\b{_DRYWALL_WORD}\b", x):
            continue
        if _ROOM_WORD.search(x) or (_NOT_DRYWALL.search(x) and not re.search(r"(?i)\bdrywall|sheet\s?rock", x)):
            continue
        for m in _PATCH_DIMS.finditer(x):
            inch = lambda u: bool(u) and u.lower().startswith(("in", '"'))
            unit_a, unit_b = m.group(2), m.group(4)
            # "2x4 stud bay" is lumber, not a size (ET review of dc8d56e).
            if not unit_a and not unit_b and m.group(1) in {"1", "2", "4"} and re.match(
                    r"(?i)\s*(?:studs?|lumber|fram\w*|block\w*|bays?|joists?|plates?|posts?|wall\b)", x[m.end():]):
                continue
            inches = inch(unit_a) or inch(unit_b)
            sf = float(m.group(1)) * float(m.group(3)) / (144.0 if inches else 1.0)
            if 0 < sf <= 64:
                total += max(sf, 1.0)
    return total


# --- 2) vanity plumbing run -------------------------------------------------------------------------------------------
# (7:11 PM ET): "should only bill the runs when mentioned, replacing a double vanity won't need plumbing runs, just
# drains, and supply lines." Shutoffs, a drain or a P-trap alone is not a run.
# (ruling 7) + (R1): vanity + "run new water lines" / "new plumbing
# lines" (with or without "run") bills the existing $N vanity plumbing run line.
_VANITY_RUN = re.compile(
    r"(?i)\bvanit(?:y|ies)\s+plumbing\s+(?:re-?)?runs?\b|"
    r"\b(?:plumbing|supply\s+and\s+drain)\s+runs?\b|"
    r"\b(?:run|running)\s+(?:new\s+|the\s+|all\s+)*(?:plumbing(?:\s+lines?)?|water\s+lines?)\b|"
    r"\b(?:install\w*|replac\w*|redo\w*)\s+(?:the\s+|all\s+|new\s+)*(?:plumbing|water)\s+lines?\b|"
    r"\bnew\s+(?:the\s+|all\s+)?(?:plumbing|water)\s+lines?\b")
_VANITY_N = re.compile(rf"(?i)\b({_COUNT})\s+(?:new\s+|single\s+)*(?:\d+[\s-]*(?:in(?:ch)?|\")?\s+)?vanit(?:y|ies)\b")
# (Ed card, Nov 29 2026): "No new shutoffs." beside a named run of new plumbing / water lines does not
# cancel the run ("Replace the vanity and run new plumbing lines. No new shutoffs." bills the same $N Vanity plumbing
# run). Only that "no / without / not (new) shutoffs" phrase is set aside; "no plumbing", "no new water lines",
# "existing shutoffs", "shutoffs by others" still mean no run.
_NO_NEW_SHUTOFFS = re.compile(r"(?i)\b(?:no|without|not)\s+(?:any\s+)?(?:new\s+)?shut[\s-]?offs?(?:\s+valves?)?\b")
_NO_RUN = re.compile(r"(?i)\b(?:no|without|not|existing|by\s+others?)\b[^.;,\n]{0,20}\b(?:plumbing|water\s+lines?|shut[\s-]?offs?|drain)\b|"
                     r"\b(?:plumbing|water\s+lines?|shut[\s-]?offs?|drain)\b[^.;,\n]{0,30}\b(?:by\s+(?:others?|owner|customer)|by\s+(?:the\s+)?plumber|stays?|remains?|existing)\b")


_DOUBLE = re.compile(rf"(?i)\b(?:(?P<n>{_COUNT})\s+(?:new\s+|\d+[\s-]*(?:in(?:ch)?|\")?\s+)*)?double[\s-]?(?:sink\s+|bowl\s+)?vanit(?:y|ies)\b")


# (7:12 PM ET): "sometimes it will just be adding a run when converting from single to double." One added run.
_V = r"(?:[\s-]?(?:sink|bowl))?(?:[\s-]+vanit(?:y|ies))?"
_CONVERT = re.compile(
    rf"(?i)\b(?:from\s+)?(?:(?:the|a|an|our|existing|old|current|{_COUNT})\s+)*single{_V}(?:\s+in\s+(?:the\s+)?(?:\w+\s+){{0,2}}?bath(?:room)?)?"
    rf"[\s-]*(?:(?:conversion|converted|changed|upgraded|over|out)\s+)?(?:to|into|with|for|->|→)[\s-]*(?:be\s+)?(?:(?:the|new)\s+)*(?P<n>{_COUNT}\s+)?(?:new\s+|\d+[\s-]*(?:in(?:ch)?|\")\s+)*double(?:s|{_V})\b")


_WALLS_OPEN = re.compile(
    r"(?i)\brough[\s-]?ins?\b|\brough\s+(?:plumbing|mep)\b|\b(?:walls?|studs?)\s+(?:are\s+|is\s+)?(?:open|exposed)\b|\bopen\s+(?:walls?|studs?)\b|"
    r"\b(?:to|down\s+to)\s+(?:the\s+)?studs\b|\bgut(?:ted|ting|s)?\b|\bnew\s+construction\b|\bsystems\s+only\b")


def walls_open(job: str) -> bool:
    """Rough-in work: the walls are open, or the job says rough-in."""
    return bool(_WALLS_OPEN.search(job or ""))


def vanity_roughin_count(job: str) -> int:
    """A vanity plumbing run asked with the walls open: the rough-in row, one per vanity (a double is two)."""
    text = job or ""
    if not walls_open(text):
        return 0
    return vanity_run_count(_WALLS_OPEN.sub(" ", text)) or _roughin_named(text)


_ROUGHIN_NAME = r"suppl(?:y|ies)\s+(?:and|&|/)\s+drains?\s+rough[\s-]?ins?"


def _roughin_named(job: str) -> int:
    """The row's own words (ET review of 2331f72): "Vanity supply and drain rough-in", or "supply and drain rough-in" beside a
 vanity. Not "Install a vanity with supply and drain rough-in": an install never adds a run (Ed 7:11 PM ET)."""
    total = 0
    for x in _sentences(job):
        if re.search(r"(?i)\b(?:no|not|without)\b[^.;,\n]{0,20}rough|\bby\s+(?:others?|owner|plumber)\b", x):
            continue
        m = re.search(rf"(?i)\b(?:({_COUNT})\s+)?vanit(?:y|ies)\s+(?:{_ROUGHIN_NAME}|(?:plumbing\s+)?rough[\s-]?ins?\b)", x)
        if m:
            total += _n(m.group(1)) if m.group(1) and m.group(1).lower() not in {"a", "an"} else 1
        elif re.search(rf"(?i)\b{_ROUGHIN_NAME}", x) and re.search(r"(?i)\bvanit(?:y|ies)\b", x) and not re.search(
                r"(?i)\b(?:install\w*|replac\w*|set|swap\w*|new)\b", x):
            total += 1
    return total


_STATED_RUNS = re.compile(r"(?i)\b(\d+|one|two|three|four|five|six)\s+(?:new\s+)?(?:vanit(?:y|ies)\s+)?plumbing\s+runs?\b")
_RUN_WORDS = re.compile(rf"(?i)\b(?:{_COUNT}\s+)?(?:new\s+)?vanit(?:y|ies)\s+(?:plumbing(?:\s+(?:re-?)?runs?)?\b|"
                        r"(?:suppl(?:y|ies)\s+(?:and|&|/)\s+drains?\s+|plumbing\s+)?rough[\s-]?ins?\b(?:\s+plumbing\b)?)")


def without_run_words(job: str) -> str:
    """The job without "3 vanity plumbing runs", so the 3 is never read as 3 vanities."""
    return _RUN_WORDS.sub(" ", job or "")


def double_vanity_installs(job: str) -> int:
    """Double vanities installed: each one named (two rooms are two), and each single made a double (Ed 8:38 PM ET)."""
    text = without_run_words(job)
    changed = 0
    for m in _CONVERT.finditer(text):
        target = (m.group("n") or "").strip().lower()
        source = re.search(r"(?i)\b(\d+|two|both|three|four)\s+(?:existing\s+|old\s+)?single", m.group(0))
        changed += _n(target) if target else (_n(source.group(1)) if source and re.search(r"(?i)vanities\s*$|doubles\s*$", m.group(0)) else 1)
    plain = _CONVERT.sub(" vanity ", text)
    if not re.search(r"(?i)\b(?:install\w*|replac\w*|new|convert\w*|chang\w*|swap\w*|upgrad\w*|set)\b", text) or re.search(
            r"(?i)\b(?:remov\w*|demo\w*)\s+(?:the\s+|old\s+)*double", text) and not re.search(r"(?i)\b(?:install|replac|new)", text):
        return 0
    return changed + _double_vanities(plain, changed)


_VANITY_PARTS = re.compile(
    r"(?i)\b(?:drains?(?:\s+lines?)?|p[\s-]?traps?|supply\s+lines?|suppl(?:y|ies)|shut[\s-]?offs?(?:\s+valves?)?|angle\s+stops?|stop\s+valves?)\b")


def vanity_parts_named(job: str) -> bool:
    """Drains / supply lines on a vanity replacement, with no plumbing run (the run covers them). Ed 8:38 PM ET: its own line,
 no price yet."""
    text = re.sub(r"(?i)\bvanity\s+(?:faucets?|lights?|mirrors?|tops?)\b", " ", job or "")  # a faucet swap is not the vanity
    if not re.search(r"(?i)\bvanit(?:y|ies)\b", text) or walls_open(text) or vanity_run_count(text):
        return False
    for x in _sentences(text):
        if re.search(r"(?i)\b(?:kitchen|laundry|washer|dishwasher|tub|shower|toilet|water\s+heater)\b", x) and not re.search(r"(?i)vanit", x):
            continue
        if _VANITY_PARTS.search(x) and re.search(r"(?i)\b(?:replac\w*|new|install\w*|add\w*|swap\w*|chang\w*)\b", x) and not re.search(
                r"(?i)\b(?:no|not|without|existing|reuse|by\s+(?:others?|owner|plumber))\b[^.;,\n]{0,30}(?:drain|supply|shut|stop|trap)|"
                r"(?:drain|supply|shut|stop|trap)\w*\b[^.;,\n]{0,30}\b(?:by\s+(?:others?|owner|plumber)|stays?|remains?|existing|reused?)\b", x):
            return True
    return False


_CASING = r"(?:(?:door|window)\s+)?casings?"
_CASING_INSTALL = re.compile(rf"(?i)\b(?:install\w*|replac\w*|new|put\s+(?:in|up|on)|add\w*)\b[^.;\n]*?\b{_CASING}\b")


def casing_installed(job: str) -> bool:
    """Casing is installed, not only painted."""
    return any(_CASING_INSTALL.search(x) and not re.search(rf"(?i)\b(?:no|without|not)\s+(?:new\s+)?{_CASING}", x) for x in _sentences(job))


def trim_paint_only_lf(job: str) -> tuple:
    """(baseboard lf, casing lf) that the text paints and does not install (Ed 8:38 PM ET: paint-only text bills paint only)."""
    base = casing = 0.0
    for x in _sentences(job):
        if not re.search(r"(?i)\bpaint(?:ing|ed)?\b", x) or re.search(r"(?i)\b(?:no|not|without|don['’]?t)\s+paint", x):
            continue
        for word, kind in ((rf"(?:{_BASEBOARD}|base\s+trim)", "base"), (_CASING, "casing")):
            got = 0.0
            for m in re.finditer(rf"(?i){_LF_NUM}\s*(?:of\s+)?(?:(?:the|existing)\s+)*{word}\b|\b{word}[\s,:–—-]*(?:about\s+)?{_LF_NUM}", x):
                got += float((m.group(1) or m.group(2)).replace(",", ""))
            if kind == "base":
                base += got
            elif not _CASING_INSTALL.search(x):  # a sentence that installs casing paints the casing it installs
                casing += got
    # Casing is read sentence by sentence: "Paint 20 lf of door casing. Install 40 lf of door casing." paints 20 and installs 40.
    return (0.0 if baseboard_installed(job) else round(base, 2), round(casing, 2))


def baseboard_paint_only_lf(job: str) -> Optional[float]:
    """"Paint 40 lf of baseboard": the base is painted, not installed. The stated lf, paint-only casing lf with it."""
    base, casing = trim_paint_only_lf(job)
    return round(base + casing, 2) if base > 0 else None


def _double_vanities(job: str, named: int = 0) -> int:
    """Double vanities named. Two in two places are two; "the double vanity" again, or "a run for a double vanity" after one
 is named, is the same one."""
    total, rooms = 0, set()
    for m in _DOUBLE.finditer(job):
        room = re.match(r"(?i)\s*,?\s*(?:in|at|for)\s+(?:the\s+|our\s+)?((?:\w+\s+){0,2}?(?:bath(?:room)?|suite|room|floor))\b", job[m.end():])
        place = " ".join(room.group(1).lower().split()).replace("bathroom", "bath") if room else ""
        again = re.search(r"(?i)\b(?:the|this|that|both|each|same|existing)\s+(?:\w+\s+)?$|\b(?:runs?|plumbing|shut[\s-]?offs?|drains?|p-?traps?)\s+"
                          r"(?:for|to|at)\s+(?:a\s+)?$", job[:m.start()]) or (
            m.group("n") and m.group("n").lower() in {"a", "both"}
            and re.search(r"(?i)\b(?:runs?|plumbing|shut[\s-]?offs?|drains?|p-?traps?)\s+(?:for|to|at)\s+$", job[:m.start()]))
        if (total or named) and again and (not place or place in rooms):
            continue
        total += _n(m.group("n")) if m.group("n") else 1
        rooms.add(place)
    return total


def vanity_run_count(job: str) -> int:
    """Vanity plumbing runs, only when the text says a plumbing run (Ed 7:11 PM ET): one per vanity, two per new double vanity (6:38
 PM), one added when a single becomes a double (7:12 PM). A vanity installed or replaced never adds one. 0 for rough-in wording."""
    changed = 0
    for m in _CONVERT.finditer(job or ""):
        source = re.search(rf"(?i)\b(\d+|two|both|three|four)\s+(?:existing\s+|old\s+)?single", m.group(0))
        target = (m.group("n") or "").strip().lower()
        changed += _n(target) if target else (_n(source.group(1)) if source and re.search(r"(?i)vanities\s*$|doubles\s*$", m.group(0)) else 1)
    plain = _CONVERT.sub(" vanity ", job or "")
    if changed:
        plain = re.sub(r"(?i)\b(?:the|this|that|old|existing)\s+single\s+vanit(?:y|ies)\b", " vanity ", plain)
    doubles = _double_vanities(plain, changed)
    text = _DOUBLE.sub("vanity", job or "")
    if not re.search(r"(?i)\bvanit(?:y|ies)\b", text) or walls_open(text):
        return 0  # walls open or rough-in wording is the Vanity supply and drain rough-in row (split by walls)
    # A run for another fixture is not the vanity's.
    own = ". ".join(x for x in _sentences(text) if not re.search(
        r"(?i)\b(?:kitchen|laundry|washer|washing|dishwasher|bar\s+sink|utility|tub|shower|water\s+heater)\b", x))
    if not (re.search(
            r"(?i)\bvanit(?:y|ies)\s+plumbing\s+(?:re-?)?runs?\b|\bplumbing(?:\s+runs?)?\s+(?:for|to|at)\s+(?:(?:the|a|an|each|both|new|double|single|\d+|two)\s+)*(?:\w+\s+)?vanit", text)
            and _VANITY_RUN.search(text) or _VANITY_RUN.search(own)) or _NO_RUN.search(_NO_NEW_SHUTOFFS.sub(" ", text)):
        return 0
    stated = _STATED_RUNS.search(text)
    if stated:  # Ed 8:38 PM ET: a stated run count ("2 plumbing runs") wins over the vanity count
        return _n(stated.group(1))
    if not doubles and not changed:
        counts = [_n(m.group(1)) for m in _VANITY_N.finditer(_RUN_WORDS.sub(" ", text))]
        return max(counts) if counts else 1
    # A single counts only when a single vanity is named beside the double; "a vanity plumbing run" names the run.
    rest = re.sub(r"(?i)\bvanit(?:y|ies)\s+(?:plumbing|runs?|shut[\s-]?offs?|drains?|supply|supplies)\b", " ", _DOUBLE.sub(" ", plain))
    singles = [_n(m.group(1)) for m in _VANITY_N.finditer(rest)] or ([1] if re.search(r"(?i)\bsingle[\s-]?(?:sink\s+)?vanity\b", rest) else [0])
    return changed + 2 * doubles + max(singles)


# --- 3) standalone mirror ---------------------------------------------------------------------------------------------
_NOT_MIRROR = re.compile(
    r"(?i)\bmedicine\s+cabinets?(?:\s+(?:with|and|w/)\s+(?:a\s+)?mirrors?)?\b|"
    r"\b(?:lighted|led|back-?lit|illuminated|defogg?(?:ing|er)|heated)\s+(?:\w+\s+)?mirrors?\b|\bmirrored\b|"
    r"\bmirrors?\s+(?:doors?|closet|cabinets?|lights?|panels?|tiles?|frames?|glass|walls?)\b|\bmirrors?\s+(?:with|and|w/)\s+(?:built-?in\s+)?lights?\b|"
    r"\b(?:over|above|behind|around|under|below|beside|near|next\s+to|at|between)\s+(?:the\s+|a\s+|each\s+|both\s+)?(?:\w+\s+)?mirrors?\b")
_MIRROR_ASK = re.compile(
    rf"(?i)\b(?:(?:re-?\s?)?hang|(?:re-?\s?)?hanging|(?:re-?\s?)?install|(?:re-?\s?)?installing|(?:re-?)?mount|(?:re-?)?mounting|put\s+(?:up|back)|replace|replacing|swap|set)\b(?P<list>[^.;\n]*?)"
    rf"\b(?:(?P<n>{_COUNT})\s+)?(?P<adj>(?:(?:new|standalone|stand-alone|wall|bathroom|bath|vanity|frameless|framed|large|big|small|oval|round|"
    rf"plain|the|owner'?s?|customer'?s?|\d+\s*x\s*\d+|\d+(?:\s*in(?:ch)?|\"))\s+)*)mirrors?\b")
_MIRROR_STOP = re.compile(r"(?i)\b(?:remov\w*|paint\w*|caulk\w*|clean\w*|no|without|not|stays?|keep|leave|protect|demo|take|reus\w*)\b")


# "Break apart combos like light and mirror." A mirror / light combo is one mirror and one light bar.
_COMBO = re.compile(
    rf"(?i)(?:\b(?P<n>{_COUNT})\s+)?(?:new\s+)?(?:\bmirrors?\s*(?:/|and|&|\+|-)?\s*lights?\s*(?:bar\s+)?combos?\b|\bmirrors?\s*/\s*lights?\b|"
    r"\blights?\s*(?:/|and|&|\+|-)?\s*mirrors?\s*combos?\b|\blights?\s*/\s*mirrors?\b)")


def combo_count(job: str) -> int:
    """Mirror / light combos installed or replaced."""
    total = 0
    for sentence in _sentences(job):
        for m in _COMBO.finditer(sentence):
            before = sentence[:m.start()]
            if re.search(r"(?i)\b(?:remov\w*|no|without|not|keep|existing|old)\s+(?:the\s+|a\s+)?$", before) or not re.search(
                    r"(?i)\b(?:install\w*|replac\w*|hang\w*|mount\w*|new|add\w*|put\s+(?:up|in))\b", sentence):
                continue
            total += _n(m.group("n")) if m.group("n") else 1
    return total


def mirror_count(job: str) -> int:
    """Standalone mirrors hung or replaced, and the mirror of each mirror / light combo."""
    total = combo_count(job)
    job = _COMBO.sub(" ", job or "")
    for sentence in _sentences(_NOT_MIRROR.sub(" ", job or "")):
        for m in _MIRROR_ASK.finditer(sentence):
            if _MIRROR_STOP.search(m.group("list")) or re.search(r"(?i)\b(?:not|don['’]?t)\s+$", sentence[:m.start()]):
                continue
            n = m.group("n") or next(iter(re.findall(rf"(?i)\b({_COUNT})\s+$", m.group("list"))), "")
            total += _n(n) if n else 1
    return total


# --- 4) washer / dryer reinstall --------------------------------------------------------------------------------------
_WD = r"(?:washers?|washing\s+machines?)\s*(?:and|&|/|\+)\s*(?:the\s+)?dryers?|dryers?\s*(?:and|&|/|\+)\s*(?:the\s+)?(?:washers?|washing\s+machines?)"
_WD_REINSTALL = re.compile(
    rf"(?i)\b(?:re-?\s?install\w*|put\s+back|set\s+back)\b[^.;\n]{{0,40}}?(?:\b(?P<n>{_COUNT})\s+)?(?:(?:the|existing|old|same)\s+)*(?:{_WD})\b|"
    rf"\b(?:{_WD})\b[^.;\n]{{0,40}}?\b(?:re-?\s?install\w*|put\s+back)\b")
_WD_OWN = re.compile(r"(?i)\b(?:re-?\s?install\w*|put\s+back)\s+(?:(?:the|existing|old|same)\s+)*(?:washers?|washing\s+machines?|dryers?)\b")
_WD_NOT = re.compile(
    r"(?i)\bnew\s+(?:hook[\s-]?ups?|circuits?|vents?|box|valves?|location|spot|washer|dryer)\b|\brelocat\w*|"
    r"\b(?:do\s+not|don['’]?t|not|no)\s+re-?\s?install|\bmove\s+(?:the\s+)?(?:washer|dryer|hook[\s-]?ups?)|"
    r"\bre-?\s?install\w*\b[^.;\n]*\bby\s+(?:others?|owner|customer)\b")


def washer_dryer_pairs(job: str) -> int:
    """Washer and dryer pairs put back on existing hookups. One machine alone, or new hookups, is 0 (the HOLD stays)."""
    text = job or ""
    if _WD_NOT.search(text):
        return 0
    m = _WD_REINSTALL.search(text)
    if m:
        return _n(m.group("n")) if m.group("n") else 1
    # "Reinstall the washer. Reinstall the dryer."
    named = " ".join(x.group(0).lower() for x in _WD_OWN.finditer(text))
    return 1 if "dryer" in named and "wash" in named else 0


# --- 5) 5-1/4 in baseboard --------------------------------------------------------------------------------------------
_525 = r"5\s*(?:-\s*|\s)?1/4\s*(?:-?\s*in(?:ch(?:es)?)?\b\.?|\"|”)?|5\.25\s*(?:-?\s*in(?:ch(?:es)?)?\b\.?|\"|”)?|5\s*¼\s*(?:-?\s*in(?:ch(?:es)?)?\b\.?|\"|”)?"
_BASE_WORD = r"(?:base\s?boards?|base\s+(?:trim|mou?lding)|base|trim)"
_LF = r"(?:lf|lin(?:ear)?\.?\s*(?:ft|feet|foot)|linear\s+feet)\b\.?"
_525_NAMED = re.compile(
    rf"(?i)(?<![\d/.])(?:{_525})\s*(?:(?:tall|high|primed|mdf|pine|wood|colonial|speed|poplar|new|finger-?joint)\s+)*{_BASE_WORD}\b"
    r"(?!\s+(?:shoe|cap|cabinet))")
_525_LF = re.compile(
    rf"(?i)(?<![\d./-])(\d[\d,]*(?:\.\d+)?)\s*{_LF}\s*(?:of\s+)?(?:new\s+)?{_525_NAMED.pattern[4:]}|"
    rf"{_525_NAMED.pattern[4:]}[\s,:–—-]*(?:about\s+|approx\.?\s+)?(\d[\d,]*(?:\.\d+)?)\s*{_LF}")
_525_INSTALL = re.compile(r"(?i)\b(?:install\w*|re-?place\w*|new|put\s+(?:in|up|on)|add\w*|run|set)\b")
_525_NOT = re.compile(r"(?i)\b(?:door|window|crown|casing|chair\s+rail|picture\s+rail)\b")


def base_525_asked(job: str) -> bool:
    """5-1/4 in base / trim is installed (not only painted, caulked or removed)."""
    return any(_525_NAMED.search(x) and _525_INSTALL.search(x) and not _525_NOT.search(x) for x in _sentences(job))


def base_525_lf(job: str) -> Optional[float]:
    """Stated lf of 5-1/4 in base. None when none is stated with it."""
    total = 0.0
    for sentence in _sentences(job):
        if _525_INSTALL.search(sentence) and not _525_NOT.search(sentence):
            total += sum(float((m.group(1) or m.group(2)).replace(",", "")) for m in _525_LF.finditer(sentence))
    return round(total, 2) if total > 0 else None


def without_525(job: str) -> str:
    """The job without its 5-1/4 in base and that lf, so plain baseboard is read on its own."""
    return _525_NAMED.sub(" ", _525_LF.sub(" ", job or ""))


# --- 6) threshold -----------------------------------------------------------------------------------------------------
_THRESH_KIND = (r"(?:(?:new|existing|old|current|worn|broken|cracked|loose|damaged|marble|stone|granite|quartz|wood(?:en)?|oak|metal|aluminum|white|"
                 r"bathroom|bath|shower|door|doorway|interior|tile|transition|\d+\s*(?:in(?:ch)?|\"))\s+)*")
_THRESH = r"(?:thresholds?|(?:marble|stone|door)\s+saddles?)(?:\s+strips?)?\b"
_THRESH_DET = r"(?:(?:the|both|all|our)\s+)?"
_THRESH_ASK = re.compile(
    rf"(?i)\b(?:(?:remov\w*|tear\s+out|take\s+out)\s+and\s+)?(?:install|installing|replace|replacing|swap(?:\s+out)?|change\s+out|set|add|put\s+in|"
    rf"supply\s+and\s+install)\s+{_THRESH_DET}(?:(?P<n>{_COUNT})\s+)?(?:of\s+the\s+)?{_THRESH_KIND}{_THRESH}|"
    rf"\b(?:and|with|plus|,|&)\s+(?:(?P<n2>{_COUNT})\s+)?(?:new\s+)?(?:(?:marble|stone|granite)\s+){_THRESH}|"
    rf"(?:\b(?P<n3>{_COUNT})\s+)?\bnew\s+{_THRESH_KIND}{_THRESH}")
_THRESH_LIST = re.compile(
    rf"(?i)\b(?:install|installing|replace|replacing)\b[^.;\n]*?(?:,|\band|&|\bplus)\s+{_THRESH_DET}(?:(?P<n>{_COUNT})\s+)?{_THRESH_KIND}{_THRESH}")
# Exterior thresholds and door sills are other work. Read around each threshold, so a window sill or an exterior door named
# elsewhere in the sentence does not drop it. A basement door is read as interior (ET, 2026-11-24).
_OUT_DOOR = r"(?:exterior|entry|front|back|rear|outside|garage|storm|patio|sliding|bulkhead|bilco|walk-?out)"
_OUT_BEFORE = re.compile(rf"(?i)\b{_OUT_DOOR}\s+(?:entry\s+)?(?:doors?(?:'s)?\s+)?(?:{_THRESH_KIND})$|\bdoors?\s+(?:with|and)\s+(?:a\s+|the\s+|its\s+)?(?:new\s+)?$")
_OUT_AFTER = re.compile(r"(?i)^\s*(?:/|and|&)\s*(?:the\s+)?(?:door\s+)?sills?\b(?!\s+of\s+the\s+window)")
# Where the thresholds go: "at the front entry and the bathroom", "at the bathroom and bedroom doors", "in both baths".
_ROOM = (r"(?:(?:hall|guest|master|main|primary|powder|half|full|upstairs|downstairs|second|first|third|kids?'?|basement|\w+(?:'s))\s+)*"
         r"(?:bath(?:room)?s?|bed\s?rooms?|halls?|hallways?|closets?|laundry(?:\s+room)?|kitchen|basement|powder\s+rooms?|living\s+room|"
         r"dining\s+room|family\s+room|office|den|foyer|mud\s?room|pantry|en-?suite|shower|tub|rooms?|master|doorways?|doors?)")
_PLACE_IN = rf"{_ROOM}(?:\s+(?:doors?|doorways?|entry|entries|entrance))?"
_PLACE_OUT = rf"(?:{_OUT_DOOR}\s+(?:entry\s+)?(?:doors?|doorways?|entrance|entry)|{_OUT_DOOR}(?!\s+(?:apartment|suite|bath\w*|bed\w*|hall|powder|laundry|master|unit))|(?:main\s+)?entry(?:\s+door)?|entrance)"
_PLACE = rf"(?:(?:(?:the|a|an|our|each|every|all|both|new|{_COUNT})\s+)*)(?:{_PLACE_OUT}|{_PLACE_IN})\b"
_PLACES = re.compile(rf"(?i)^\s*,?\s*(?P<prep>at|in|on|for|of|to|under|by|between)\s+(?P<list>{_PLACE}(?:\s*(?:,\s*(?:and\s+)?|and\s+|&\s*)(?:at\s+|in\s+|for\s+)?{_PLACE})*)")


def _places(after: str) -> tuple[int, int] | None:
    """(interior, exterior) places a threshold is put, from the words after it. None when no place is named."""
    m = _PLACES.match(after)
    if not m:
        return None
    inside = outside = 0
    for part in re.split(r"(?i)\s*(?:,|\band\b|&)\s*", m.group("list")):
        if not part.strip():
            continue
        n = re.search(r"(?i)^(?:(?:at|in|for|the|all|our)\s+)*(\d+|two|both|three|four|five|six)\b", part.strip())
        count = _n(n.group(1)) if n else 1
        bare = re.sub(rf"(?i)^(?:(?:at|in|for|the|a|an|our|each|every|all|both|new|{_COUNT})\s+)*", "", part.strip())
        if re.match(rf"(?i){_PLACE_OUT}\b(?!\s+(?:bath|bed|hall|apartment))", bare):
            outside += count
        else:
            inside += count
    if m.group("prep").lower() == "between":
        return 1, 0
    return inside, outside


_THRESH_REFUSED = re.compile(
    rf"(?i)\b(?:no|without|keep(?:ing)?|leav(?:e|ing)|reus(?:e|ing)|sav(?:e|ing)|(?:do\s+not|don['’]?t|not)\s+(?:install|replace|remove|touch|include)\w*)\s+"
    rf"{_THRESH_DET}(?:any\s+|a\s+)?{_THRESH_KIND}$")
_THRESH_REFUSED_AFTER = re.compile(
    r"(?i)^[^.;,\n]{0,24}?\b(?:stays?|remains?|to\s+(?:stay|remain)|(?:is|are)\s+(?:staying|fine|ok(?:ay)?)|by\s+(?:others?|owner|customer)|not\s+included|excluded)\b")


def threshold_count(job: str) -> int:
    """Interior thresholds / saddles installed or replaced."""
    total = 0
    for sentence in _sentences(job):
        hits = list(_THRESH_ASK.finditer(sentence)) or list(_THRESH_LIST.finditer(sentence))
        for m in hits:
            word = list(re.finditer(rf"(?i)(?:{_THRESH})", m.group(0)))[-1]
            before, after = sentence[:m.start() + word.start()], sentence[m.end():]
            if re.search(r"(?i)\b(?:to|at|from|into|near|against|meets?|past)\s+(?:the\s+|a\s+)?$", sentence[:m.start()]):
                continue  # "LVP to the new threshold" is a place
            if (_OUT_BEFORE.search(before) or _OUT_AFTER.match(after) or _THRESH_REFUSED.search(before)
                    or _THRESH_REFUSED_AFTER.match(after)):
                continue
            n = next((m.groupdict()[k] for k in ("n", "n2", "n3") if m.groupdict().get(k)), "")
            if not n and re.match(r"(?i)\S+(?:\s+and\s+\S+)?\s+both\b", m.group(0)):
                n = "both"
            places = _places(after)
            stated = _n(n) if n and n.lower() not in {"a", "an"} else 0
            if places is None:
                total += stated or 1
            elif stated:  # "2 thresholds at the front door and the bathroom": one of them is outside
                total += max(0, stated - places[1]) if places[0] else 0
            else:
                total += places[0]
    return total


def threshold_material_count(job: str) -> int:
    """Marble thresholds Shop lists: one per threshold line, unless the job names another material or the owner's."""
    n = threshold_count(job)
    if not n or re.search(
            r"(?i)\b(?:wood(?:en)?|oak|metal|alumin(?:um|ium)|granite|quartz|vinyl|rubber)\s+(?:\w+\s+)?(?:thresholds?|saddles?)\b|"
            r"\b(?:thresholds?|saddles?)\b[^.;\n]{0,20}\b(?:supplied\s+by|by\s+(?:the\s+)?(?:owner|customer)|owner|customer)\b|"
            r"\b(?:owner|customer)(?:'s|[\s-]supplied)?\s+(?:\w+\s+)?(?:thresholds?|saddles?)\b", job or ""):
        return 0
    return n


_MACHINE = {"washer": r"(?:washers?|washing\s+machines?)", "dryer": r"dryers?"}
_MACHINE_OTHER = r"(?!\s+(?:vents?|ducts?|hoses?|box(?:es)?|outlets?|plugs?|cords?|valves?|drains?|pans?|lines?|hook[\s-]?ups?))"


def single_machines(job: str) -> dict:
    """{"washer": 1} for one machine put back on its existing hookups (Ed 6:49 PM ET: $N). {} for a pair, or when that
 machine gets new hookups or a new place, or is the owner's to do."""
    text = job or ""
    if washer_dryer_pairs(text) or re.search(
            r"(?i)\bnew\s+(?:hook[\s-]?ups?|circuits?|vents?|box|valves?|location|spot)\b|\brelocat\w*|"
            r"\bre-?\s?install\w*\b[^.;\n]*\bby\s+(?:others?|owner|customer)\b", text):
        return {}
    text = re.sub(r"(?i)\b(?:do\s+not|don['’]?t|not|no)\s+re-?\s?install[^.;\n]*|\b(?:hair\s+dryers?|(?:pressure|power|dish)[\s-]?washers?)\b", " ", text)
    out = {}
    for label, pat in _MACHINE.items():
        m = re.search(rf"(?i)\b(?:re-?\s?install\w*|put\s+back)\s+(?:(?:the|existing|old|same)\s+)*(?:(?P<n>{_COUNT})\s+)?"
                      rf"(?:(?:the|existing|old|same)\s+)*{pat}\b{_MACHINE_OTHER}|"
                      rf"\b{pat}\b{_MACHINE_OTHER}[^.;\n]{{0,24}}?\b(?:re-?\s?install\w*|put\s+back)\b", text)
        if m:
            out[label] = _n(m.group("n")) if m.group("n") else 1
    return out


def single_machine_count(job: str) -> int:
    return sum(single_machines(job).values())


# --- Ed 6:49 PM ET: baseboard paint, counted holes, a patch with no size -----------------------------------------------
_BASEBOARD = r"base\s?boards?"
_BASE_INSTALL = re.compile(rf"(?i)\b(?:install\w*|replac\w*|new|put\s+(?:in|up|on)|add\w*)\b[^.;\n]*?\b{_BASEBOARD}\b")


def baseboard_installed(job: str) -> bool:
    """Baseboard (plain or 5-1/4 in) is installed, not only painted, caulked or removed."""
    if base_525_asked(job):
        return True
    return any(_BASE_INSTALL.search(x) and not re.search(rf"(?i)\b(?:no|without|not)\s+(?:new\s+)?{_BASEBOARD}", x) for x in _sentences(job))


def baseboard_painted(job: str) -> bool:
    """The text says the installed baseboard is painted. "Install baseboard and paint the walls" does not."""
    if not baseboard_installed(job):
        return False
    for x in _sentences(job):
        if re.search(rf"(?i)\b(?:no|not|without|don['’]?t)\s+paint|\bpaint\w*\s+by\s+(?:others?|owner)|\bpre-?painted\b|\bunpainted\b", x):
            continue
        if re.search(rf"(?i)\bpaint(?:ing)?\s+(?:(?:the|all|new|both)\s+)*(?:\d[\d,.]*\s*{_LF}\s*(?:of\s+)?)?(?:(?:the|new)\s+)*(?:{_525}\s*)?"
                     rf"(?:\w+\s+)?(?:{_BASEBOARD}|base\s+trim|base\s+mou?lding|base|trim)\b", x):
            return True
        if re.search(rf"(?i)\bpaint(?:ing)?\b(?:(?!\b(?:install|new|replac|remov|add|above|around|behind|along|down\s+to|up\s+to|not|no)\w*\b)[^.;\n])*?"
                     rf"(?:,|\band|&)\s*(?:the\s+|all\s+)?(?:{_BASEBOARD}|base\s+trim)\b", x):
            return True
        if re.search(rf"(?i)(?:{_BASEBOARD}|{_525}\s*trim)\b[^.;\n]*?(?:,|\band|&|\bthen|\bto\s+be)\s*(?:caulk\s+and\s+)?paint(?:ed)?(?:\s+(?:it|them|same))?\s*(?:$|,|\band\b|\d+\s+coats?)", x):
            return True
        if re.search(rf"(?i)\binstall\w*\s*(?:,|and|&)\s*(?:caulk\s*(?:,|and|&)\s*)?paint\b[^.;\n]*?\b{_BASEBOARD}\b", x) or re.search(rf"(?i)\bpainted\s+{_BASEBOARD}\b", x):
            return True
    return False


_HOLES = re.compile(
    rf"(?i)\b(?:re-?)?(?:patch\w*|repair\w*|fix\w*)\b[^.;\n]{{0,24}}?\b{_COUNT}\s+(?:(?:small|little|tiny|big|large|drywall|sheetrock|wall|ceiling)\s+)*"
    r"holes?\b|\b\d+\s+(?:small\s+|little\s+)*(?:drywall|sheetrock)\s+holes?\b")


def drywall_holes_asked(job: str) -> bool:
    """Counted drywall holes ("Patch 2 small drywall holes", "Patch a hole in the wall"). Nail holes are paint prep."""
    return any(_HOLES.search(x) and not re.search(r"(?i)\b(?:nail|screw|pin|anchor|picture|bolt|weep)\s+holes?\b", x)
               and not (_NOT_DRYWALL.search(x) and not re.search(r"(?i)\bdrywall|sheet\s?rock", x)) for x in _sentences(job))


def hole_patch_asked(job: str) -> bool:
    """An access hole to patch, or holes patched with touch-up spots (ET review of 2331f72: Full home billed nothing).
 Nail holes alone are paint prep."""
    text = job or ""
    touch_up = bool(re.search(r"(?i)\btouch[\s-]?ups?\b", text))
    for x in _sentences(text):
        if not re.search(r"(?i)\b(?:re-?)?(?:patch\w*|repair\w*|fix\w*|clos\w*)\b", x) or not re.search(r"(?i)\bholes?\b", x):
            continue
        if re.search(r"(?i)\b(?:no|not|without|don['’]?t)\s+patch|\bby\s+others?\b", x):
            continue
        if re.search(r"(?i)\baccess\s+holes?\b", x) or touch_up:
            return True
    return False


def hole_patch_count(job: str) -> int:
    """Holes in `hole_patch_asked` wording: the stated number, else 1."""
    if not hole_patch_asked(job):
        return 0
    from job_counts import strip_size_pairs

    total = 0
    for x in _sentences(strip_size_pairs(job)):
        for m in re.finditer(rf"(?i)\b(?:({_COUNT})\s+)?(?:(?:small|little|tiny|nail|screw|access|drywall|wall|ceiling|plumbing)\s+)*holes?\b", x):
            total += _n(m.group(1)) if m.group(1) and m.group(1).lower() not in {"a", "an"} else 1
    return max(total, 1)


_PATCH_BY_PLACE = re.compile(
    r"(?i)\bpatch(?:es|ing)?\s+(?:up\s+)?(?:around|behind|near|by|beside|above|below|under|over|at)\s+(?:the\s+|a\s+)?\w+"
    # (11:34 PM ET): "Patch the bedroom wall, 12x12." must HOLD: a room word may sit before the wall.
    r"|\bpatch(?:es|ing)?\s+(?:(?:the|all|any|damaged|old|existing|up|bed\s?room|bath\s?room|bath|kitchen|basement|garage|hall(?:way)?|"
    r"closet|foyer|attic|office|den|master|guest|primary|living|dining|family|laundry|powder|room)\s+)*(?:walls?|ceilings?)\b(?!\s+(?:paint|tile))")


def patch_without_size(job: str) -> bool:
    """Drywall to patch with no sf and no hole count ("Patch drywall")."""
    if patch_area_sf(job) is not None or drywall_hung(job) or drywall_holes_asked(job) or _HOLE_COUNT.search(job or ""):
        return False
    return any(
        (re.search(rf"(?i)\bpatch(?:es|ing)?\s+(?:(?:and\s+(?:tape|mud|sand|repair)|the|all|any|damaged|old|existing|up)\s+)*{_DRYWALL_WORD}\b|"
                   rf"\b{_DRYWALL_WORD}\s+patch(?:es|ing)\b", x)
         # "Patch around the breaker panel" (no size) must HOLD for a size, not bill $N
         # silently. A patch named by where it is, or on a wall or ceiling, is a drywall patch with no size.
         or _PATCH_BY_PLACE.search(x))
        and not re.search(r"(?i)\b(?:no|not|without|don['’]?t)\s+patch|\bpatch\w*\b[^.;,\n]{0,30}\bby\s+others?\b", x)
        for x in _sentences(job))


def patch_not_hang(job: str) -> bool:
    """The only drywall asked is patching: every sentence that names drywall patches it, and nothing hangs, closes in, guts,
 frames or finishes."""
    text = job or ""
    if not re.search(r"(?i)\bpatch", text) or drywall_hung(text):
        return False
    if any(re.search(rf"(?i)\b(?:{_DRYWALL_WORD}|rock)\b", x) and not re.search(r"(?i)\bpatch", x) for x in _sentences(text)):
        return False
    return not re.search(
        r"(?i)\b(?:finish(?:ed)?\s+(?:the\s+|a\s+)?basement|basement\s+finish\w*|gut\w*|addition|"
        r"fram(?:e|ing)|studs|hang|coats?\s+(?:of\s+)?spackle|soffit|close[\s-]?in)\b", text)


# --- rows already on the cards -----------------------------------------------------------------------------------------
_TRANS = r"(?:transition(?:\s+(?:strips?|pieces?|mou?ldings?|bars?))?s?|reducers?(?:\s+strips?)?|t[\s-]?mou?ld(?:ing)?s?)"
_TRANS_ASK = re.compile(
    rf"(?i)\b(?:install|installing|replace|replacing|add|set|put\s+in)\s+{_THRESH_DET}(?:(?P<n>{_COUNT})\s+)?"
    rf"(?:(?:new|metal|aluminum|wood|oak|vinyl|lvp|floor|flooring|schluter)\s+)*{_TRANS}\b(?!\s+thresholds?)|"
    rf"\b(?:and|with|plus|,|&)\s+(?:(?P<n2>{_COUNT})\s+)?(?:new\s+)?(?:(?:metal|aluminum|wood|oak|vinyl|floor|flooring)\s+)*"
    rf"(?:transition\s+(?:strips?|pieces?|mou?ldings?|bars?)|reducers?(?:\s+strips?)?|t[\s-]?mou?ld(?:ing)?s?)\b(?!\s+thresholds?)")


def transition_count(job: str) -> int:
    """Transition strips / reducers / T-molds installed. A threshold is its own row."""
    total = 0
    for sentence in _sentences(job):
        for m in _TRANS_ASK.finditer(sentence):
            before, after = sentence[:m.start()], sentence[m.end():]
            if re.search(r"(?i)\b(?:no|without|not|keep|existing)\s+(?:the\s+|a\s+|new\s+)?$", before) or _THRESH_REFUSED_AFTER.match(after):
                continue
            n = m.group("n") or m.group("n2")
            places = _places(after)
            total += _n(n) if n and n.lower() not in {"a", "an"} else (places[0] + places[1] if places else 1) or 1
    return total


_LF_NUM = rf"(?<![\d./-])(\d[\d,]*(?:\.\d+)?)\s*{_LF}"
PRODUCTS = {
    CLAMSHELL: r"clam[\s-]?shell(?:\s+(?:base\s?boards?|base|trim|casings?|mou?ldings?))?",
    SHOE: r"(?:shoe\s+mou?ldings?|quarter[\s-]?rounds?|shoe)",
    COVE: r"(?:vinyl\s+cove(?:\s+base(?:boards?)?)?|cove\s+base(?:boards?)?|rubber\s+base(?:boards?)?)",
}


def product_lf(job: str, item: str) -> Optional[float]:
    """Stated lf of clamshell / shoe / vinyl cove installed. None when none is stated with it."""
    prod, total = PRODUCTS[item], 0.0
    for sentence in _sentences(job):
        if not _525_INSTALL.search(sentence) or re.search(rf"(?i)\b(?:no|without|remov\w*|paint\w*)\s+(?:the\s+|old\s+)?(?:\w+\s+)?{prod}", sentence):
            continue
        for m in re.finditer(rf"(?i){_LF_NUM}\s*(?:of\s+)?(?:[\w./\"-]+\s+){{0,3}}?{prod}\b|\b{prod}\b[^.;\n\d]{{0,24}}{_LF_NUM}", sentence):
            total += float((m.group(1) or m.group(2)).replace(",", ""))
    return round(total, 2) if total > 0 else None


_SKIM = re.compile(
    rf"(?i)\bskim(?:[\s-]?coat(?:ing|ed)?)?\b[^.;\n\d]{{0,30}}(?<![\d./x×])(\d[\d,]*(?:\.\d+)?)\s*(?:sf|sq\.?\s*f(?:ee|oo)?t|square\s+f(?:ee|oo)t)\b|"
    rf"(?<![\d./x×])(\d[\d,]*(?:\.\d+)?)\s*(?:sf|sq\.?\s*f(?:ee|oo)?t|square\s+f(?:ee|oo)t)\s+(?:of\s+)?skim(?:[\s-]?coat)?\b")


def skim_sf(job: str) -> Optional[float]:
    """Stated sf to skim coat."""
    total = sum(float((m.group(1) or m.group(2)).replace(",", "")) for x in _sentences(job)
                if not re.search(r"(?i)\b(?:no|not|without)\s+skim", x) for m in _SKIM.finditer(x))
    return round(total, 2) if total > 0 else None


_APPLIANCE = r"(?:washers?|washing\s+machines?|dryers?|refrigerators?|fridges?|freezers?|stoves?|ranges?|ovens?|dishwashers?|microwaves?|appliances?)"
_HAUL = re.compile(
    rf"(?i)\b(?:haul(?:ing)?\s+(?:away|off)|dispos\w+\s+of|take\s+away|get\s+rid\s+of|remove\s+and\s+(?:haul|dispose))\s+(?:of\s+)?"
    rf"(?P<list>(?:(?:the|old|existing|broken|{_COUNT})\s+)*{_APPLIANCE}(?:\s*(?:,|and|&)\s*(?:(?:the|old|existing|{_COUNT})\s+)*{_APPLIANCE})*)")


def appliance_haul_count(job: str) -> int:
    """Old appliances hauled away, one per machine named."""
    total = 0
    for m in _HAUL.finditer(job or ""):
        for part in re.split(r"(?i)\s*(?:,|\band\b|&)\s*", m.group("list")):
            n = re.search(rf"(?i)\b({_COUNT})\s+(?:\w+\s+)*{_APPLIANCE}", part)
            total += _n(n.group(1)) if n and n.group(1).lower() not in {"a", "an"} else 1
    return total


def new_line_asked(job: str) -> bool:
    """One of the lines Ed priced on 2026-11-24 is asked."""
    return (patch_area_sf(job) is not None or bool(vanity_run_count(job) or mirror_count(job) or washer_dryer_pairs(job)
            or single_machine_count(job) or threshold_count(job) or transition_count(job)) or base_525_asked(job))


def full_home_bills_paint_beside(job: str, trades) -> bool:
    """Ed 6:49 PM ET: Full home bills paint beside these lines, baseboard and counted holes. Ed 9:40 PM ET: "Price bath and
 basement on Full home": a multi-trade basement that names a new line prices like a bath. stays for a multi-trade job
 (bath or basement) whose only such line is plain baseboard or holes: it belongs on General."""
    many = len(trades or ()) >= 2
    if new_line_asked(job) or hole_patch_asked(job) or (not many and drywall_holes_asked(job)):
        return True
    import paint_materials as _pm

    if not many and _pm.paints_only_pieces(job) and (
            (sum(trim_paint_only_lf(job)) > 0 or baseboard_paint_without_lf(job) or trim_paint_named(job)) and (trades or casing_installed(job))
            or casing_painted(job)):
        return True  # paint-only trim beside one other trade, or installed casing with its own paint, bills like General
    if skim_sf(job) is not None or vanity_roughin_count(job):
        return True  # ET review of 2331f72: card rows on Full home; a lone skim coat billed nothing there
    if trades and not many and patch_without_size(job):
        return True  # Ed 8:38 PM ET: keep the LVP (the other work) and HOLD only the patch
    # Plain $N baseboard is not a new line: with wall paint it keeps Ed's HOLD (kept 2026-11-16). Its own paint bills.
    import paint_materials as pm

    return not many and baseboard_painted(job) and pm.paints_only_pieces(job)


# --- gaps found while testing (late: "let's fix the gaps") -------------------------------------------------
_PUT_IN = r"(?:install\w*|replac\w*|new|set|add\w*|put\s+in|swap\w*|upgrad\w*)"
_TAKE_OUT = r"(?:remov\w*|demo\w*|tear\s+out|rip\s+out|pull\w*|haul\w*|dispos\w*|take\s+out)"
_VANITY_NAMED = re.compile(
    rf"(?i)\b(?:(?P<n>{_COUNT})\s+)?(?:(?:the|new|old|existing)\s+)*(?:\d+[\s-]*(?:in(?:ch)?\b|\")\s+)?(?P<kind>double|single)?(?:[\s-]?sink)?\s*vanit(?:y|ies)\b")


def vanity_install_mix(job: str) -> Optional[tuple]:
    """(double installs, single installs) when the text names a single vanity installed beside a double, or a double
 vanity that is only removed. None otherwise (the usual count stands), and for a single made a double."""
    text = without_run_words(job)
    if _CONVERT.search(text):
        return None
    doubles = singles = 0
    named_single = removed_double = False
    for x in _sentences(text):
        verb = ""
        for clause in re.split(r"(?i),|\band\b|&|\bthen\b", x):
            put, out = re.search(rf"(?i)\b{_PUT_IN}\b", clause), re.search(rf"(?i)\b{_TAKE_OUT}\b", clause)
            if put or out:
                verb = "in" if put and (not out or put.start() > out.start()) else "out"
                if put and out and re.search(r"(?i)\band\s+replac|\b(?:with|for)\b", x):
                    verb = "in"
            clean = re.sub(r"(?i)\bvanit(?:y|ies)\s+(?:faucets?|lights?|light\s+bars?|mirrors?|tops?)\b", " ", clause)
            for m in _VANITY_NAMED.finditer(clean):
                word = (m.group("n") or "").lower()
                n = 1 if word in {"", "a", "an"} else _n(word)
                kind = (m.group("kind") or "").lower()
                if verb == "out":
                    removed_double = removed_double or kind == "double"
                elif verb == "in":
                    if kind == "double":
                        doubles += n
                    else:
                        singles += n
                        named_single = named_single or kind == "single"
    if (named_single and doubles) or (removed_double and (doubles or singles)):
        return doubles, singles
    return None


def roughin_is_the_only_vanity_word(job: str) -> bool:
    """The only "vanity" in the text is the rough-in row's own name ("Install the vanity supply and drain rough-in"): no vanity
 is installed (ET review of bd58541)."""
    return _roughin_named(job) > 0 and not re.search(r"(?i)\bvanit(?:y|ies)\b", without_run_words(job))


def casing_install_lf(job: str) -> Optional[float]:
    """Stated lf of casing the text installs."""
    total = 0.0
    for x in _sentences(job):
        if not _CASING_INSTALL.search(x) or re.search(rf"(?i)\b(?:no|without|not)\s+(?:new\s+)?{_CASING}", x):
            continue
        for m in re.finditer(rf"(?i){_LF_NUM}\s*(?:of\s+)?(?:(?:the|new)\s+)*{_CASING}\b|\b{_CASING}[\s,:–—-]*(?:about\s+)?{_LF_NUM}", x):
            total += float((m.group(1) or m.group(2)).replace(",", ""))
    return round(total, 2) if total > 0 else None


def casing_painted(job: str) -> bool:
    """The text installs casing and says to paint it."""
    if not casing_installed(job):
        return False
    for x in _sentences(job):
        if re.search(r"(?i)\b(?:no|not|without|don['’]?t)\s+paint|\bpaint\w*\s+by\s+(?:others?|owner)|\bpre-?painted\b", x):
            continue
        if not _CASING_INSTALL.search(x) and trim_paint_only_lf(x)[1] > 0:
            continue  # a paint sentence with its own casing lf is counted as paint-only casing, not as the installed casing
        if re.search(rf"(?i)\bpaint(?:ing)?\s+(?:(?:the|all|new)\s+)*{_CASING}\b", x):
            return True
        if re.search(rf"(?i){_CASING}\b[^.;\n]*?(?:,|\band|&|\bthen|\bto\s+be)\s*(?:caulk\s+and\s+)?paint(?:ed)?(?:\s+(?:it|them|same))?\s*(?:$|,|\band\b|\d+\s+coats?)", x):
            return True
    return False


_BASE_OUT = re.compile(rf"(?i)\b{_TAKE_OUT}\b[^.;\n]*?\b{_BASEBOARD}\b")


def baseboard_removed_only(job: str) -> bool:
    """Baseboard is taken out and none goes in ("Remove 40 lf of baseboard")."""
    if baseboard_installed(job) or re.search(r"(?i)\b(?:re-?install|reset|put\s+back|reuse)\w*\b[^.;\n]*base", job or ""):
        return False
    return any(_BASE_OUT.search(x) for x in _sentences(job))


def baseboard_removed_lf(job: str) -> Optional[float]:
    if not baseboard_removed_only(job):
        return None
    total = 0.0
    for x in _sentences(job):
        if _BASE_OUT.search(x):
            for m in re.finditer(rf"(?i){_LF_NUM}\s*(?:of\s+)?(?:(?:the|old|existing)\s+)*{_BASEBOARD}\b|\b{_BASEBOARD}[\s,:–—-]*(?:about\s+)?{_LF_NUM}", x):
                total += float((m.group(1) or m.group(2)).replace(",", ""))
    return round(total, 2) if total > 0 else None


def trim_paint_named(job: str) -> bool:
    """"Paint the trim in a 12x12 bedroom.": trim is painted by name (its lf comes from the room)."""
    return any(re.search(r"(?i)\bpaint(?:ing)?\s+(?:(?:the|all|existing|old)\s+)*trim\b", x)
               and not re.search(r"(?i)\b(?:no|not|without|don['’]?t)\s+paint", x) for x in _sentences(job))


def baseboard_paint_without_lf(job: str) -> bool:
    """"Paint the baseboard." with no lf and no baseboard installed: nothing to size it from."""
    if baseboard_installed(job) or trim_paint_only_lf(job)[0] > 0:
        return False
    return any(re.search(rf"(?i)\bpaint(?:ing)?\s+(?:(?:the|all|existing|old)\s+)*(?:{_BASEBOARD}|base\s+trim)\b", x)
               and not re.search(r"(?i)\b(?:no|not|without|don['’]?t)\s+paint", x) for x in _sentences(job))


def without_refused_paint(job: str) -> str:
    """The job without a whole-sentence refusal ("Painting by others.", "No painting."): a refused trade is not on the job.
 A place-scoped note ("Do not paint the bedroom.", "No paint in the hall.") stays: Ed's tests keep those held."""
    whole = re.compile(r"(?i)^\s*(?:(?:all\s+)?paint(?:ing)?\s+(?:is\s+)?by\s+(?:others?|(?:the\s+)?(?:home)?owner|customer)|"
                       r"no\s+paint(?:ing)?|paint(?:ing)?\s+(?:is\s+)?not\s+included)\s*$")
    return " . ".join(x for x in re.split(r"[.;\n]+", job or "") if x.strip() and not whole.match(x))


# "Supply lines can apply to toilets or sinks, just make sure it's the right sku for the proper line in take off."
_SUPPLY = r"(?:water\s+)?(?:suppl(?:y|ies)\s+(?:lines?|hoses?|tubes?|connectors?)|supplies)"
_SUPPLY_VERB = r"(?:replac\w*|new|install\w*|swap\w*|chang\w*)"
_SUPPLY_NOT = re.compile(r"(?i)\b(?:no|not|without|existing|reuse|keep)\b[^.;,\n]{0,30}suppl|suppl\w*\b[^.;,\n]{0,30}\b(?:by\s+(?:others?|owner|plumber)|stays?|remains?|reused?)\b")
# ET review of 8032674: "the supply lines on 2 toilets" / "the supply line on the toilet" / "toilet supply lines on both
# toilets" are supply lines too. The count of toilets named after the lines wins ("on both toilets" is 2 lines).
_ON_TOILETS = rf"\s+(?:to|for|on|at|behind)\s+(?:the\s+)?(?:(?P<{{k}}>{_COUNT})\s+)?toilets?\b"
_TOILET_SUPPLY = re.compile(rf"(?i)\b(?:(?P<n>{_COUNT})\s+)?(?:(?:the|new|old|leaking)\s+)*toilet\s+{_SUPPLY}(?:{_ON_TOILETS.format(k='t1')})?|"
                            rf"\b(?:(?P<m>{_COUNT})\s+)?(?:(?:the|new|old)\s+)*{_SUPPLY}{_ON_TOILETS.format(k='t2')}")
_SINK = r"(?:(?:kitchen|bath(?:room)?|bar|laundry|utility|lav(?:atory)?)\s+)?(?:sink|faucet|lav(?:atory)?)s?"
_SINK_SUPPLY = re.compile(rf"(?i)\b(?:(?P<n>{_COUNT})\s+)?(?:(?:the|new|old|leaking|both)\s+)*{_SINK}\s+(?P<a>{_SUPPLY})|"
                          rf"\b(?:(?P<m>{_COUNT})\s+)?(?:(?:the|new|old|both)\s+)*(?P<b>{_SUPPLY})\s+(?:to|for|on|at|under)\s+(?:the\s+)?{_SINK}\b")


def supply_line_counts(job: str) -> tuple:
    """(toilet supply lines, sink supply lines) replaced on their own. A toilet is 1 unless counted; sink "lines" is 2 unless
 counted. A vanity's lines are the vanity drains and supply lines line, not these."""
    toilet = sink = 0
    for x in _sentences(job or ""):
        if not re.search(rf"(?i)\b{_SUPPLY_VERB}\b", x) or _SUPPLY_NOT.search(x):
            continue
        for m in _TOILET_SUPPLY.finditer(x):
            word = m.group("t1") or m.group("t2") or m.group("n") or m.group("m")
            toilet += _n(word) if word and word.lower() not in {"a", "an"} else 1
        if re.search(r"(?i)\bvanit", x):
            continue
        found = list(_SINK_SUPPLY.finditer(x))
        if not found and re.search(r"(?i)\b(?:sinks?|faucets?|lav(?:atory)?s?)\b", x) and not _TOILET_SUPPLY.search(x):
            # "Replace the bathroom sink drain and trap and the supply lines.": the sink's lines, named after other work.
            loose = re.search(rf"(?i)\b(?:({_COUNT})\s+)?(?:(?:the|new|old|both)\s+)*{_SUPPLY}", x)
            if loose:
                word = loose.group(1)
                sink += _n(word) if word and word.lower() not in {"a", "an", "both"} else (2 if re.search(r"(?i)lines|hoses|tubes|connectors|supplies|both", loose.group(0)) else 1)
        for m in found:
            word = m.group("n") or m.group("m")
            sink += _n(word) if word and word.lower() not in {"a", "an", "both"} else (2 if re.search(r"(?i)lines|hoses|tubes|connectors|supplies|both", m.group(0)) else 1)
    return toilet, sink


def supply_lines_at_one_fixture(job: str) -> bool:
    """(11:47 AM ET): "a lone supply-line job folds into the $N service call." One fixture's lines: a
 toilet's 1 line, or a sink's 1 or 2. Two toilets, or a toilet and a sink, are two fixtures."""
    toilet, sink = supply_line_counts(job)
    return (toilet == 1 and sink == 0) or (toilet == 0 and 1 <= sink <= 2)


def sink_named_only_for_its_supply_lines(job: str) -> bool:
    """"Replace the kitchen sink supply lines.": the sink / faucet word only names the lines; no sink or faucet is replaced."""
    if not supply_line_counts(job)[1]:
        return False
    return not re.search(r"(?i)\b(?:sinks?|faucets?|lav(?:atory)?s?)\b", _SINK_SUPPLY.sub(" ", job or ""))


def vanity_parts_count(job: str) -> int:
    """Vanities whose drains and supply lines are replaced: the vanities counted in the text, at least 1."""
    if not vanity_parts_named(job):
        return 0
    counted = sum(_n(m.group(1)) for m in _VANITY_N.finditer(job or "") if m.group(1).lower() not in {"a", "an"})
    return max(1, counted)


# "Install Bathroom sinks should buy 1-1/4 traps, or change drain and trap."
_BATH_SINK = r"(?:(?:(?:bath(?:room)?|powder\s+room|half\s+bath|lav(?:atory)?|pedestal|wall[\s-]?(?:hung|mount(?:ed)?))\s+)+sinks?|lav(?:atory|s)?\b)"
_BATH_SINK_INSTALL = re.compile(rf"(?i)\b(?:install\w*|replac\w*|new|swap\w*|set(?:ting)?)\b[^.;\n]*?(?:(?P<n>{_COUNT})\s+)?(?:(?:the|new|old)\s+)*{_BATH_SINK}")
_SINK_DRAIN = re.compile(r"(?i)\b(?:drains?(?:\s+assembl\w+)?|p-?\s?traps?|traps?|tail\s?pieces?|pop-?ups?)\b")
_NOT_DONE = re.compile(r"(?i)\b(?:no|not|without|existing|reuse|keep|by\s+(?:others?|owner|plumber))\b")


def _has_install_verb(x: str) -> bool:
    return bool(re.search(r"(?i)\b(?:install\w*|replac\w*|new|swap\w*|chang\w*)\b", x))


def bath_sink_installs(job: str) -> int:
    """Bathroom sinks installed with no vanity named in the sentence (a vanity install covers its own sink)."""
    total = 0
    for x in _sentences(job or ""):
        if re.search(r"(?i)\bvanit", x) or _NOT_DONE.search(x):
            continue
        rest = _SINK_SUPPLY.sub(" ", x)  # "bathroom sink supply lines" names the lines, not a sink
        if re.search(rf"(?i){_BATH_SINK}\s+(?:pop-?up\s+)?(?:drains?|p-?\s?traps?|traps?|faucets?|pop-?ups?|tail\s?pieces?)\b", rest):
            continue  # the sink only names its drain, trap or faucet
        drain, sink = _SINK_DRAIN.search(rest), re.search(rf"(?i){_BATH_SINK}", rest)
        if drain and sink and drain.start() < sink.start():
            continue  # "the P-trap under the bathroom sink": the trap is the work, the sink says where
        found = list(_BATH_SINK_INSTALL.finditer(rest))
        for m in found:
            word = m.group("n")
            total += _n(word) if word and word.lower() not in {"a", "an"} else 1
        if not found and re.search(r"(?i)\b(?:in|for)\s+the\s+(?:\w+\s+)?(?:bath(?:room)?|powder\s+room|half\s+bath)\b", rest) \
                and not re.search(r"(?i)\bkitchen\b", rest):
            # "Install a sink and faucet in the bathroom.": the room is named after the sink.
            m = re.search(rf"(?i)\b(?:install\w*|replac\w*|new|swap\w*|set(?:ting)?)\b[^.;\n]*?(?:(?P<n>{_COUNT})\s+)?(?:(?:the|new|old)\s+)*sinks?\b(?!\s+(?:pop-?up\s+)?(?:drains?|p-?\s?traps?|traps?|faucets?))", rest)
            if m:
                word = m.group("n")
                total += _n(word) if word and word.lower() not in {"a", "an"} else 1
    return total


def bath_sink_drain_changes(job: str) -> int:
    """A bathroom sink's drain / trap is changed on its own ("Replace the bathroom sink drain and trap."). A vanity's is
 the Vanity drains and supply lines line; a sink installed new brings its own."""
    total = 0
    for x in _sentences(job or ""):
        x = re.sub(r"(?i),?\s*\b(?:no|without|w/o)\s+(?:an?\s+)?overflow\b|\bnon[\s-]?overflow\b", " ", x)  # says which drain, not "do not"
        if re.search(r"(?i)\bvanit|\bkitchen\b|\btub\b|\bshower\b", x) or _NOT_DONE.search(x) or not _has_install_verb(x):
            continue
        # (2:16 PM ET): "$N drain+trap is bathroom only. Kitchen sink drain stays $N." A sink with no room
        # named is not known to be a bathroom's.
        in_bath = re.search(rf"(?i){_BATH_SINK}", x) or re.search(r"(?i)\bbath(?:room)?s?\b|\bpowder\s+room\b|\bhalf\s+bath\b", job or "")
        if _SINK_DRAIN.search(x) and in_bath and re.search(rf"(?i){_BATH_SINK}|\bsinks?\b", x):
            counted = re.search(rf"(?i)\b({_COUNT})\s+(?:(?:bath(?:room)?|lav(?:atory)?|powder\s+room)\s+)?(?:sinks|lavs|lavatories)\b", x)
            total += _n(counted.group(1)) if counted else 1
    return 0 if bath_sink_installs(job) else total


def lav_trap_count(job: str) -> int:
    """1-1/4 in P-traps to buy: one per bathroom sink installed, per bath sink drain / trap changed, and per vanity whose
 drains and supply lines are replaced."""
    return bath_sink_installs(job) + bath_sink_drain_changes(job) + vanity_parts_count(job)


def popup_drain_sku(job: str) -> str:
    """"Overflows." The pop-up drain with overflow unless the text says the sink has none."""
    no_overflow = re.search(r"(?i)\b(?:no|without|w/o)\s+(?:an?\s+)?overflow|\bnon[\s-]?overflow|\bvessel\s+sinks?\b", job or "")
    return POPUP_NO_OVERFLOW_SKU if no_overflow else POPUP_OVERFLOW_SKU


def without_toilet_supply_lines(job: str) -> str:
    """The job with each toilet supply-line phrase blanked, so "the supply lines on 2 toilets" is not read as 2 toilets."""
    return _TOILET_SUPPLY.sub(" ", job or "")


def supply_lines_without_a_fixture(job: str) -> bool:
    """"Replace the supply lines." names no toilet, sink, faucet or vanity: nothing to count them from."""
    if any(supply_line_counts(job)) or vanity_parts_named(job):
        return False
    for x in _sentences(job or ""):
        if re.search(rf"(?i)\b{_SUPPLY_VERB}\b", x) and re.search(r"(?i)\b(?:water\s+)?suppl(?:y|ies)\s+(?:lines?|hoses?)\b", x) \
                and not _SUPPLY_NOT.search(x) and not re.search(
                    r"(?i)\b(?:toilets?|sinks?|faucets?|vanit\w+|lav\w*|washers?|washing|dishwashers?|ice\s?makers?|fridge|refrigerators?|water\s+heaters?|re-?pipe|pex|copper)\b", x):
            return True
    return False


_SINK_DRAIN_PHRASE = re.compile(
    r"(?i)\b(?:(?:bath(?:room)?|lav(?:atory)?|powder\s+room)\s+)?sinks?\s+(?:pop-?up\s+)?(?:drains?(?:\s+assembl\w+)?|p-?\s?traps?|traps?|tail\s?pieces?|pop-?ups?)\b|"
    r"\b(?:drains?|p-?\s?traps?|traps?|tail\s?pieces?|pop-?ups?)\b[^.;\n]*?\b(?:under|on|at|of|for|below|beneath)\s+(?:the\s+|\d+\s+|both\s+)?"
    r"(?:(?:bath(?:room)?|lav(?:atory)?|powder\s+room)\s+)?sinks?\b")


def sink_named_only_for_its_drain(job: str) -> bool:
    """"Bathroom: replace the sink drain.": the sink says whose drain it is; no sink is installed."""
    if not bath_sink_drain_changes(job):
        return False
    return not re.search(r"(?i)\bsinks?\b", _SINK_DRAIN_PHRASE.sub(" ", _SINK_SUPPLY.sub(" ", job or "")))


# "Approved: pedestal sink install $N wall-hung $N blocking retrofit $N extra line;
# hookups included, nothing added on top." A bathroom sink with no vanity and no type named bills like a pedestal.
_WALL_HUNG = r"wall[\s-]?(?:hung|mount(?:ed)?)"


def bath_sink_install_kinds(job: str) -> tuple:
    """(pedestal installs, wall-hung installs) among the bathroom sinks installed with no vanity. A sink with no type
 named counts as a pedestal."""
    pedestal = wall = 0
    for x in _sentences(job or ""):
        n = bath_sink_installs(x)
        if not n:
            continue
        if re.search(rf"(?i)\b{_WALL_HUNG}\b", x):
            wall += n
        else:
            pedestal += n
    return pedestal, wall


def sink_blocking_count(job: str) -> int:
    """Blocking retrofits asked for with a bathroom sink install: 1 per sink that needs it, 1 when no count is given."""
    if not bath_sink_installs(job):
        return 0
    for x in _sentences(job or ""):
        m = re.search(rf"(?i)\b(?:(?P<n>{_COUNT})\s+)?(?:wall\s+)?blocking(?:\s+retrofits?)?\b", x)
        if m and not re.search(r"(?i)\b(?:no|not|without|existing)\b[^.;,\n]{0,24}\bblocking|\bblocking\s+(?:is\s+)?(?:in\s+place|exists?|existing|already)", x):
            word = m.group("n")
            return _n(word) if word and word.lower() not in {"a", "an"} else 1
    return 0


def sink_drain_without_a_room(job: str) -> bool:
    """(4:34 PM ET): "Replace the sink drain and P-trap" with no room named is a HOLD until the room is
 named: not the $N Sink line, not the $N bathroom line, and never both."""
    if bath_sink_drain_changes(job) or bath_sink_installs(job):
        return False
    text = job or ""
    if re.search(r"(?i)\bkitchen\b|\bbath(?:room)?s?\b|\bpowder\s+room\b|\bvanit|\blav(?:atory)?\b|\blaundry\b|\bbar\b|\butility\b", text):
        return False
    for x in _sentences(text):
        x = re.sub(r"(?i),?\s*\b(?:no|without|w/o)\s+(?:an?\s+)?overflow\b", " ", x)
        if _NOT_DONE.search(x) or not _has_install_verb(x) or re.search(r"(?i)\btub\b|\bshower\b|\bfloor\b", x):
            continue
        if _SINK_DRAIN.search(x) and re.search(r"(?i)\bsinks?\b", x) and not re.search(
                r"(?i)\bsinks?\b", _SINK_DRAIN_PHRASE.sub(" ", _SINK_SUPPLY.sub(" ", x))):
            return True
    return False


# "Fix the faucet counter now": each sentence's sink faucets count.
_FAUCET_VERB = re.compile(r"(?i)\b(?:replac\w*|swap\w*|chang\w*|r\s*&\s*r|r/r|install\w*|new|put\s+in)\b")
_SINK_FAUCET = re.compile(rf"(?i)\b(?:(?P<n>{_COUNT})\s+)?(?:(?:the|new|old|leaky|leaking)\s+)*"
                          r"(?:(?:kitchen|bath(?:room)?|vanity|lav(?:atory)?|sink|bar|laundry|utility|powder\s+room)\s+)*faucets?\b")
_NOT_SINK_FAUCET = re.compile(r"(?i)\b(?:tub|shower|tub\s*/\s*shower|bath\s+tub|bathtub|hose|outdoor|exterior)\s+(?:and\s+shower\s+)?faucets?\b|\bbath\s+faucets?\b"
                              # "new shower valve and faucet": the faucet is the shower's (Install tub/shower faucet row)
                              r"|\b(?:tub|shower)\s+(?:valve|trim|mixer|diverter)s?\s*(?:,|and|&|\+|with)\s+(?:(?:a|the|new)\s+)*faucets?\b")


# ET review of 0666917 (addendum): "the master bath faucet" / "the hall bath faucet" name a bathroom, so the faucet is the
# sink's ($N). A plain "bath faucet" stays the tub's. "Caulk the tub" is not a tub faucet.
_NAMED_BATH = re.compile(r"(?i)\b(master|primary|main|hall(?:way)?|guest|half|full|kids'?|jack\s+and\s+jill|upstairs|downstairs|"
                         r"basement|first[\s-]floor|second[\s-]floor|1st[\s-]floor|2nd[\s-]floor|en[\s-]?suite|powder)\s+bath\b(?=\s+(?:sink\s+)?faucets?\b)")
_CAULK_CLAUSE = re.compile(r"(?i)\b(?:re-?)?caulk(?:ing|ed|s)?\b[^.;,\n]*?(?=\s+(?:and|then|plus)\s+(?:replac|install|swap|chang|remov|paint|fix|repair)|[.;,\n]|$)")


_LIST_ROOM = r"(?:kitchen|(?:\w+\s+)?bath(?:room)?|vanity|lav(?:atory)?|bar|laundry(?:\s+room)?|utility(?:\s+room)?|powder\s+room)"
_ROOM_LIST_BEFORE = re.compile(rf"(?i)\b(?:{_LIST_ROOM}\s*(?:,\s*(?:and\s+)?|\s+and\s+|\s*&\s*|\s+plus\s+)(?:the\s+)?)+$")


def faucet_text(job: str) -> str:
    """The job as the faucet readers take it: a named bathroom ("master bath") is spelled "bathroom", and a caulking
 clause ("caulk the tub") is left out, so neither is read as a tub / shower faucet."""
    return _CAULK_CLAUSE.sub(" ", _NAMED_BATH.sub(r"\1 bathroom", job or ""))


# ET review of fabf99a: "Replace the bathroom faucet with a new faucet." counted two faucets.
# ET review of 909b991: the object of "with" stops at "and" / "plus" / "then" / "&" / a comma, and never takes a faucet
# that has its own room word or its own "the" ("... with a Moen and the bathroom faucet." is two faucets).
# ET review of 0666917: "or" is a choice for the one faucet ("with a Moen or Delta faucet"), so it does not stop the skip.
_FAUCET_ROOM_WORD = r"(?:kitchen|bath(?:room)?|vanity|lav(?:atory)?|bar|laundry|utility|powder)"
_WITH_A_FAUCET = re.compile(r"(?i)\bwith\s+(?:(?:a|an|the)\s+)?"
                            rf"(?:(?!(?:and|plus|then|the|{_FAUCET_ROOM_WORD})\b)(?:&|[\w'/-]+)\s+){{0,5}}?faucets?\b")
_FAUCET_ON_HAND = re.compile(r"(?i)\bfaucets?\s+(?:is|are|was|were|will\s+be)\s+(?:[\w-]+\s+){0,3}?(?:supplied|provided|furnished|on\s+site|on\s+hand|here)\b"
                             r"|\bfaucets?\s+(?:supplied|provided|furnished)?\s*by\s+(?:the\s+)?(?:customer|owner|homeowner|client|others)\b")


def sink_faucet_rooms(job: str) -> dict:
    """Sink faucets the text replaces or installs, by room: {"kitchen": n, "bath": n, "any": n}. Counted sentence by
 sentence ("Replace the kitchen sink and faucet. Replace the bathroom faucet." is one of each). A faucet with no room
 word takes its sentence's room. Tub / shower faucets are not sink faucets."""
    out = {"kitchen": 0, "bath": 0, "any": 0}
    for x in _sentences(faucet_text(job)):
        if not _FAUCET_VERB.search(x) or re.search(r"(?i)\b(?:no|not|without|keep|existing|reuse)\b[^.;,\n]{0,24}faucet", x):
            continue
        if re.match(r"(?i)^\s*(?:replace|install)\s+(?:\d+\s+)?(?:new\s+)?(?:sink\s+)?faucets?\s*$", x):
            continue  # the reader's own restated ask ("Replace 1 faucet"), not a second faucet the customer named
        if _FAUCET_ON_HAND.search(x):
            continue  # "New faucet is customer supplied.": says whose faucet it is, not one more faucet
        rest = _NOT_SINK_FAUCET.sub(" ", x)
        first = _SINK_FAUCET.search(rest)
        if first:
            # "Replace the kitchen faucet with a pull-down faucet.": the faucet after "with" is the same faucet.
            tail = _WITH_A_FAUCET.sub(" ", rest[first.end():])
            room = re.search(rf"(?i)\b{_FAUCET_ROOM_WORD}\b", first.group(0))
            if room:  # "Replace the kitchen faucet with a new kitchen faucet.": the same room is the same faucet
                tail = re.sub(rf"(?i)^(\s*)with\s+(?:(?:a|an|the|new)\s+)*{re.escape(room.group(0))}\s+(?:sink\s+)?faucets?\b", r"\1", tail)
            rest = rest[:first.end()] + tail
        for m in _SINK_FAUCET.finditer(rest):
            word = m.group("n")
            n = _n(word) if word and word.lower() not in {"a", "an"} else 1
            own = m.group(0).lower()
            listed = _ROOM_LIST_BEFORE.search(rest[:m.start()] + " ") if not word and own.rstrip().endswith("s") else None
            if listed:
                # "Replace the kitchen, bathroom and powder room faucets.": one faucet in each room of the list.
                for room in re.findall(rf"(?i){_LIST_ROOM}", listed.group(0)):
                    out["kitchen" if re.search(r"(?i)kitchen|bar|laundry|utility", room) else "bath"] += 1
            where = own if re.search(r"kitchen|bar\b|bath|vanity|lav|powder|laundry|utility", own) else rest.lower()
            if re.search(r"\bkitchen\b|\bbar\b|\blaundry\b|\butility\b", where):
                out["kitchen"] += n
            elif re.search(r"\bbath|\bvanit|\blav|\bpowder\s+room|\bpedestal|wall[\s-]?(?:hung|mount)", where):
                out["bath"] += n
            else:
                out["any"] += n
    return out


def sink_faucets_named(job: str) -> int:
    return sum(sink_faucet_rooms(job).values())
