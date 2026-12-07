"""Trade synonyms (..47): one place that rewrites other names for a trade to the word the
engine already prices, so the quote (job_reader.normalize_job) and the Shop (takeoff_engine
parse_scope / run_takeoff) read the same words.

Only clear synonyms live here. A word that could mean two trades (bare "molding": crown, base, or
casing) is left alone. Every rewrite is idempotent: the output never matches its own pattern again.
"""
from __future__ import annotations

import re

_I = re.I

# (pattern, replacement). Order matters: vinyl plank before NuCore, ceiling grid before tiles.
_RULES: list[tuple[re.Pattern[str], str]] = [
    # Rock ( / ). "sheet rock", "sheet-rock" -> sheetrock; "dry wall" -> drywall.
    (re.compile(r"\bsheet[\s-]+rock(s?)\b", _I), r"sheetrock\1"),
    (re.compile(r"\bdry[\s-]+wall(s?)\b", _I), r"drywall"),
    # Gypsum board / gypsum wallboard / bare gypsum = drywall. Gypsum plaster or cement is not.
    (re.compile(r"\bgypsum(?:\s+wall)?(?:\s*boards?)?\b(?!\s*(?:plaster|cement|compound|veneer))", _I), "drywall"),
    # "hang rock" / "hanging rock" -> hang drywall (rock alone stays: rock wool, rock salt).
    (re.compile(r"\b(hang(?:ing)?)\s+rock\b", _I), r"\1 drywall"),
    # "rock the walls" / "rock walls and ceiling" (rock used as the verb) -> sheetrock the walls.
    (re.compile(r"\brock\s+(the\s+)?(walls?|ceilings?|basement|room|bedroom|garage)\b", _I), r"sheetrock \1\2"),
    # Flooring. Vinyl plank = LVP; NuCore is Ed's LVP product.
    (re.compile(r"(?<!luxury\s)\bvinyl\s+planks?\b", _I), "LVP"),
    (re.compile(r"\bnu[\s-]?core\b(?!\s+(?:lvp|luxury|rigid))", _I), "NuCore LVP"),
    # Base trim. Bare "molding" stays: it can be crown or casing.
    (re.compile(r"\bbase[\s-]+boards?\b", _I), "baseboard"),
    (re.compile(r"\bbase\s+(?:trim|mou?ldings?)\b", _I), "baseboard"),
    # Toilet.
    (re.compile(r"\bcommodes?\b", _I), "toilet"),
    #"Run PEX to bathroom" is a PEX supply re-pipe of that room, not a toilet set.
    (
        re.compile(
            r"\brun(?:ning)?\s+(?:new\s+)?pex(?:-b)?\s+(?:supply\s+)?(?:lines?\s+)?(?:to|in|for)\s+(?:the\s+)?"
            r"(bathroom|bath|kitchen|laundry)\b",
            _I,
        ),
        r"re-pipe the \1 (PEX)",
    ),
    # Drop ceiling. "ceiling grid and tiles" is a suspended ceiling.
    (
        re.compile(
            r"(?<!drop\s)(?<!suspended\s)\bceiling\s+grid(?:\s+and\s+(?:ceiling\s+)?tiles?)?\b",
            _I,
        ),
        "drop ceiling",
    ),
]


# Paint. "repaint" / "repainting" is paint: the engine's paint words all start at a word boundary.
_RULES.append((re.compile(r"\brepaint(s|ed|ing)?\b", _I), r"re-paint\1"))

_NUM = r"(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)"
_LF = r"\d+(?:\.\d+)?\s*(?:lf|lin(?:ear)?\.?\s*(?:ft|feet)|ft|feet|')(?![a-z])"

_RULES += [
    # Insulation. "Install fiberglass 120' x 8' R-13": fiberglass with an R-value is batt
    # insulation. Fiberglass doors, tubs, tape, or mesh are not.
    (
        re.compile(
            r"\bfiberglass\b(?!\s+(?:insulation|batts?|rolls?|tubs?|showers?|doors?|ladders?|surrounds?|"
            r"panels?|mesh|tape|reinforced|roof\w*|pans?))(?=[^.;\n]{0,40}\br-?\s*\d{1,2}\b)",
            _I,
        ),
        "fiberglass insulation",
    ),
    # Primer. "Primer on walls" / "KILZ the walls" are the prime ask.
    (re.compile(r"\bprimer\s+(?:on|for|to)\s+(the\s+)?(walls?|ceilings?)\b", _I), r"prime \1\2"),
    (re.compile(r"\bkilz\s+(the\s+)?(walls?|ceilings?)\b", _I), r"prime \1\2 with KILZ"),
    # Switches. "two, 3-way switches" is a count of switches.
    (re.compile(rf"\b({_NUM}),?\s+(?:new\s+)?3[\s-]?way\s+switch(?:es)?\b", _I), r"\1 switches (3-way)"),
    # Circuits. "Rewire 2 circuits" is running 2 circuits, not a whole-house rewire.
    (re.compile(rf"\bre-?wire\s+({_NUM})\s+(new\s+)?circuits?\b", _I), r"run \1 \2circuits"),
    # Light fixtures. "Install 4 lights": a count right before "lights" (no recessed / can /
    # wafer / vanity word between) is the ceiling light fixture line.
    # "2 light switches" is 2 switches (Add new switch), not 2 ceiling fixtures.
    (re.compile(rf"\b({_NUM})\s+(new\s+)?light\s+(switch(?:es)?)\b", _I), r"\1 \2\3"),
    (re.compile(rf"\b({_NUM})\s+(new\s+)?lights?\b(?!\s+(?:fixtures?|switch(?:es)?))", _I), r"\1 \2ceiling light fixtures"),
    # Doors. Colonist is the prehung Ed hangs; slab doors are door slabs; "hang 2 doors"
    # is the prehung install (not slabs on existing jambs).
    # Only with a stated count: a bare "Install Colonist doors" stays as written and gets the
    # "how many doors?" HOLD, never a count of 1.
    (
        re.compile(rf"\b({_NUM})\s+(?:new\s+)?colonist\s+(?:interior\s+)?(?:pre[\s-]?hung\s+)?doors?\b", _I),
        r"\1 prehung doors (Colonist)",
    ),
    (re.compile(rf"\b({_NUM})\s+(?:new\s+)?(?:interior\s+)?slab\s+doors?\b", _I), r"\1 door slabs"),
    # "Hang 2 doors on existing jambs" is the slab hang.
    (
        re.compile(rf"\bhang(?:ing)?\s+({_NUM})\s+(?:new\s+)?(?:interior\s+)?doors?(?=[^.;\n]*\bexisting\s+jambs?\b)", _I),
        r"hang \1 door slabs",
    ),
    (
        re.compile(
            rf"\bhang(?:ing)?\s+({_NUM})\s+(?:new\s+)?(?:interior\s+)?doors?\b(?![^.;\n]*\b(?:slabs?|jambs?)\b)",
            _I,
        ),
        r"install \1 interior doors",
    ),
    # Framing. "Build 120 LF of 2x4 walls" / "Install studs 120 LF" are framed walls.
    (
        re.compile(
            rf"\b(?:build|put\s+up|erect|construct|install)\s+((?:{_LF}\s+of\s+)?(?:new\s+)?2\s*x\s*[46]\s+(?:stud\s+)?walls?)\b",
            _I,
        ),
        r"frame \1",
    ),
    (
        re.compile(rf"\b(?:install|build|put\s+up|add)\s+(?:new\s+)?(?:2\s*x\s*[46]\s+)?studs?\b(?=[^.;\n]{{0,30}}?\b{_LF})", _I),
        "frame walls",
    ),
]

# "2x4 walls 120 LF" with no frame word earlier in its clause reads as "frame 120 LF of 2x4 walls"
# (the length first, the way the framing readers expect it).
_BARE_2X4_WALLS_LF = re.compile(
    rf"\b(2\s*x\s*[46]\s+(?:stud\s+)?walls?)\s+(?:of\s+|at\s+|about\s+|around\s+|approx\.?\s+)?({_LF})",
    _I,
)
_FRAME_WORD = re.compile(r"\bfram(?:e|es|ed|ing)\b", _I)


def _frame_bare_2x4_walls(text: str) -> str:
    def rep(m: re.Match) -> str:
        clause_start = max(text.rfind(ch, 0, m.start()) for ch in ".;\n")
        if _FRAME_WORD.search(text[clause_start + 1 : m.start()]):
            return m.group(0)
        return f"frame {m.group(2)} of {m.group(1)}"

    return _BARE_2X4_WALLS_LF.sub(rep, text)


# An appliance circuit (oven, range, dryer,...) is that appliance's hookup path, not general circuits.
CIRCUIT_APPLIANCE = re.compile(
    r"\b(?:ovens?|ranges?|cooktops?|dryers?|washers?|dishwashers?|microwaves?|disposals?|a/?c|condensers?|"
    r"mini[\s-]?splits?|ev|chargers?|hot\s+tubs?|spas?|water\s+heaters?|240|220|volts?)\b",
    re.I,
)


# Faucet. One bare faucet to replace / install is a count of 1, the same path as a
# counted "Install 3 faucets" ( Q9a). Only when the text states no faucet count yet, so the
# read's echoed ask sentence ("Replace faucet.") never makes a second faucet.
_BARE_FAUCET = re.compile(
    r"\b(replace|install|swap)\s+(?:the\s+|a\s+|an\s+|one\s+)?(?:old\s+|new\s+)?faucet\b(?!s)", _I
)
_FAUCET_COUNTED = re.compile(r"\b\d+\s+(?:\w+\s+){0,2}faucets?\b", _I)


def _count_bare_faucet(text: str) -> str:
    if _FAUCET_COUNTED.search(text):
        return text
    return _BARE_FAUCET.sub(r"\1 1 faucet", text, count=1)


def canonical_trade_words(text: str) -> str:
    """Rewrite trade synonyms to the engine's words. Idempotent; empty stays empty."""
    out = text or ""
    if not out:
        return out
    for pat, rep in _RULES:
        out = pat.sub(rep, out)
    return _count_bare_faucet(_frame_bare_2x4_walls(out))
