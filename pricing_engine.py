"""Shared labor-estimate engine for Streamlit, CLI, and API.

Labor from the rate cards, or a lump sum when the scope says
Day=N or “approx N day job” ($N/day including overhead).
Recommended = average of company card and Philadelphia market.
"""

from __future__ import annotations

import json
import logging
import os
import functools
import re
import statistics
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from io import BytesIO
from pathlib import Path
from threading import Lock
from typing import Callable, Optional

import requests

import qwen_ensure
from pricing_copy import FILE_LABEL, PAINT_IN_LINES, formula_instruction, index_instruction
from job_counts import (
    CAN_LIGHT,
    _DRYWALL_SHEET_SF,
    _DRYWALL_SHEETS,
    _SHEET_WORDS,
    _slab_doors,
    count_can_lights,
    count_doors,
    count_qualified_noun,
    doors_for_install_or_paint,
    install_door_count,
    install_list_names_doors,
    installing_prehung_doors,
    GFCI_WORD,
    PLAIN_OUTLET_WORD,
    normalize_elec_text,
    stated_drywall_sf,
    stated_elec_counts,
    stated_patch_sf,
    stated_sink_faucet_count,
    strip_incidental_device_text as _strip_incidental_device_text,
    strip_size_pairs,
    wall_lf_for_job,
)
import paint_materials as _paint_mat
from room_size import parse_room_ft as shared_parse_room_ft
import estimate_terms as _estimate_terms
from shop_profiles import (
    materials_footer as shop_materials_footer,
    materials_included as shop_materials_included,
    shop_card_path,
    shop_profile_id,
    shop_profile_label,
)
import scope_flags as _scope

try:
    from openpyxl import Workbook
    from openpyxl.drawing.image import Image as XLImage
    from openpyxl.styles import Alignment, Border, Font, Side
except ImportError:  # pragma: no cover
    Workbook = None  # type: ignore
    XLImage = None  # type: ignore

BASE_DIR = Path(__file__).resolve().parent
RATE_CARD_PATH = BASE_DIR / "sample_rate_card.json"
PHILLY_MARKET_CARD_PATH = BASE_DIR / "sample_market_card.json"
# CLI/API only. Desk Create estimate writes job books, not a sibling estimates/.
OUT_DIR = Path.home() / "Documents" / "TEST" / "estimator-api-out"
DAY_RATE_FALLBACK = 200
DAY_RATE_LOADED = 200  # retired 2026-09-29 — Day= lump and punch day no longer price
DOOR_PAINT_TRIM_CREDIT = 300  # install doors = prehung; not door slabs
WINDOW_PAINT_TRIM_CREDIT = 225  # only if scope says install windows
PAINT_HALF_DAY = 100  # mixed-job / small paint add-on floor — not a punch visit
PUNCH_DAY_NOTE = "Punch-only work is not priced from the card; walkthrough required."
DUMP_FEE_PER_LOAD = 150  # drop-off at the dump 
DEMO_FIRST_LOAD = 250  # demolition labor + dump, first load
DEMO_EXTRA_LOAD = 150  # each dump load after the first
NUMBER_WORDS = {
    "a": 1,
    "an": 1,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
    "twenty": 20,
    "dozen": 12,
    "half dozen": 6,
    "half a dozen": 6,
}
NUMBER_TOKEN = (
    r"(?:a|an|one|two|three|four|five|six|seven|eight|nine|ten|"
    r"eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|"
    r"eighteen|nineteen|twenty|half\s+an?\s+dozen|half[\s-]dozen|dozen|\d+)"
)


def parse_number_token(raw: str) -> Optional[int]:
    """Digits or number words one–twenty (and a/an)."""
    t = (raw or "").strip().lower()
    if t.isdigit():
        return int(t)
    return NUMBER_WORDS.get(t)
ENGINE_MADE_NAMES = frozenset({
    "cabinet painting — interiors (25% of base cabinet paint)",
    "cabinet painting minimum (adjustment)",
    "demolition labor",
    "haul to dump",
    "paint & supplies",
    "paint trim",
    "paint doors",
    "paint windows",
    "prep — spot spackle",
    "prep - spot spackle",
    "patch drywall small hole",
    "floors — lvp",
    "floors - lvp",
    "kitchen cabinet hang and set — extra boxes over 18 (labor)",
    "pent roof, 24 in projection (labor + materials)",
    "pent roof — masonry / brick ledger and reglet flashing",
    "pent roof — lift / two-story access",
    "relocate downspout",
    "pent roof — extra projection over 24 in",
})

_SESSION = requests.Session()
_LOG = logging.getLogger("pricing_engine")

ProgressFn = Callable[[int, int], None]

def _lab_qwen_trace_on() -> bool:
    """Lab-only Qwen live stream + raw/filter traces. Never on trial/live."""
    return (os.environ.get("ESTIMATOR_LAB") or "").strip().lower() in ("1", "true", "yes", "on")


def _qwen_jobs_dir() -> Path:
    d = BASE_DIR / "jobs"
    d.mkdir(parents=True, exist_ok=True)
    return d


_QWEN_LIVE_LOCK = Lock()
_QWEN_TRACE_CTX = {"slice": "unknown", "pass": ""}


def lab_qwen_begin_estimate() -> None:
    """Clear live stream log at the start of a lab estimate."""
    if not _lab_qwen_trace_on():
        return
    path = _qwen_jobs_dir() / "qwen_live.log"
    try:
        path.write_text(
            f"=== lab Qwen stream {datetime.now().isoformat(timespec='seconds')} ===\n",
            encoding="utf-8",
        )
    except OSError:
        pass


def lab_qwen_set_slice(slice_name: str, pass_label: str = "") -> None:
    if not _lab_qwen_trace_on():
        return
    _QWEN_TRACE_CTX["slice"] = slice_name or "unknown"
    _QWEN_TRACE_CTX["pass"] = pass_label or ""
    with _QWEN_LIVE_LOCK:
        try:
            with (_qwen_jobs_dir() / "qwen_live.log").open("a", encoding="utf-8") as f:
                tag = f"{pass_label + ' · ' if pass_label else ''}{slice_name}"
                f.write(f"\n----- slice {tag} -----\n")
                f.flush()
        except OSError:
            pass


def _lab_stream_append(text: str) -> None:
    if not text or not _lab_qwen_trace_on():
        return
    with _QWEN_LIVE_LOCK:
        try:
            with (_qwen_jobs_dir() / "qwen_live.log").open("a", encoding="utf-8") as f:
                f.write(text)
                f.flush()
        except OSError:
            pass


def lab_qwen_trace_filter(slice_name: str, raw_items: Optional[list], kept_items: Optional[list]) -> None:
    """Record raw→kept after slice allow/deny filter (lab only)."""
    if not _lab_qwen_trace_on():
        return
    raw_desc = [str((r or {}).get("description") or "") for r in (raw_items or [])]
    kept_desc = [str((r or {}).get("description") or "") for r in (kept_items or [])]
    kept_l = {d.lower() for d in kept_desc}
    dropped = [d for d in raw_desc if d.lower() not in kept_l]
    rec = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "slice": slice_name,
        "pass": _QWEN_TRACE_CTX.get("pass") or "",
        "raw_n": len(raw_desc),
        "kept_n": len(kept_desc),
        "dropped_n": len(dropped),
        "raw": raw_desc,
        "kept": kept_desc,
        "dropped": dropped,
    }
    try:
        path = _qwen_jobs_dir() / "qwen_slice_trace.jsonl"
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        summary = (
            f"\n[filter] {slice_name}: raw {rec['raw_n']} → kept {rec['kept_n']} "
            f"(dropped {rec['dropped_n']})"
        )
        if dropped:
            summary += "\n  dropped: " + " | ".join(dropped[:12])
        _lab_stream_append(summary + "\n")
    except OSError:
        pass


def lab_engine_inject_audit(job: str, qwen_items: Optional[list], packaged: Optional[list]) -> None:
    """Lab: lines Python kept/added that Qwen never emitted (post apply_package_rules)."""
    if not _lab_qwen_trace_on():
        return
    def _descs(rows: Optional[list]) -> list[str]:
        return [str((r or {}).get("description") or "").strip() for r in (rows or []) if str((r or {}).get("description") or "").strip()]

    raw = _descs(qwen_items)
    kept = _descs(packaged)
    raw_l = {d.lower() for d in raw}
    injected = [d for d in kept if d.lower() not in raw_l]
    rec = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "kind": "engine_inject",
        "rules_version": getattr(_scope, "RULES_VERSION", ""),
        "job_head": (job or "")[:180],
        "qwen_n": len(raw),
        "packaged_n": len(kept),
        "injected_n": len(injected),
        "qwen": raw,
        "packaged": kept,
        "injected": injected,
    }
    try:
        path = _qwen_jobs_dir() / "qwen_inject_audit.jsonl"
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        summary = (
            f"\n[inject] engine added/kept {rec['injected_n']} lines Qwen never emitted "
            f"(qwen {rec['qwen_n']} → packaged {rec['packaged_n']})"
        )
        if injected:
            summary += "\n  injected: " + " | ".join(injected[:12])
        _lab_stream_append(summary + "\n")
    except OSError:
        pass
        pass




@dataclass
class AverageResult:
    items: Optional[list] = None
    avg: Optional[int] = None
    min_total: Optional[int] = None
    max_total: Optional[int] = None
    ok: int = 0
    last_error: Optional[str] = None
    last_raw: Optional[str] = None


@dataclass
class DualEstimate:
    formula: AverageResult
    index: AverageResult
    blended: Optional[int]
    rate_card: dict
    day_rate: int


def load_rate_card(required: bool = True, profile: Optional[str] = None) -> Optional[dict]:
    """Active shop profile (default General). Philly is load_philly_market_card."""
    path = shop_card_path(profile)
    if not path.exists():
        if required:
            raise FileNotFoundError(f"Rate card not found: {path}")
        return None
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def load_philly_market_card(required: bool = False) -> Optional[dict]:
    if not PHILLY_MARKET_CARD_PATH.exists():
        if required:
            raise FileNotFoundError(f"Philly market card not found: {PHILLY_MARKET_CARD_PATH}")
        return None
    with open(PHILLY_MARKET_CARD_PATH, "r", encoding="utf-8") as handle:
        return json.load(handle)


# job_for_model text → the job as typed (2026-11-12). The LVP cut reader reads exclusions and limits
# from the typed text, the same text Shop reads, so the board and Shop agree; job_for_model's
# rewrites ("We are no bedroom, no floor", synthetic "No bedroom." lines) never cut by themselves.
_RAW_FOR_PREPARED: "dict[str, str]" = {}


def _remember_raw(prepared: str, source: str) -> None:
    cur = _CURRENT_TYPED_JOB.get() if "_CURRENT_TYPED_JOB" in globals() else None
    raw = cur if cur is not None else _RAW_FOR_PREPARED.get(source, source)
    if prepared and prepared != raw:
        if len(_RAW_FOR_PREPARED) > 2048:
            _RAW_FOR_PREPARED.clear()
        _RAW_FOR_PREPARED[prepared] = raw


import contextvars as _contextvars

# Set while Shop (takeoff) reads the job: Shop always has the job as typed, so the registry is not
# consulted — a typed job can read exactly like another job's rewrite ("…No bedroom furniture.\nNo
# bedroom." is the rewrite of "…No bedroom furniture.") and must not be mapped to it (2026-11-12).
_TEXT_IS_TYPED = _contextvars.ContextVar("lvp_text_is_typed", default=False)


# The job being priced on the board (set by labor_slices.run_sliced / combine_runs). Inside it,
# every job_for_model rewrite maps to this typed job, so a job whose text reads like another job's
# rewrite is never mapped to that other job (2026-11-12).
_CURRENT_TYPED_JOB = _contextvars.ContextVar("lvp_current_typed_job", default=None)


class typed_job_scope:
    """with typed_job_scope(job): … — the board prices this typed job."""

    def __init__(self, job: str):
        self.job = job or ""
        self.token = None

    def __enter__(self):
        if _CURRENT_TYPED_JOB.get() is None:
            self.token = _CURRENT_TYPED_JOB.set(self.job)
        return self

    def __exit__(self, *exc):
        if self.token is not None:
            _CURRENT_TYPED_JOB.reset(self.token)
        return False


def typed_job(fn):
    """Run fn inside typed_job_scope(<its job argument>) (API / CLI / rule-engine entry points)."""
    import functools
    import inspect

    sig = inspect.signature(fn)

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        bound = sig.bind_partial(*args, **kwargs).arguments
        with typed_job_scope(bound.get("job") or ""):
            return fn(*args, **kwargs)

    return wrapper


def raw_job_text(text: str) -> str:
    """The job as typed for a job_for_model text (itself when unknown, or when the caller reads the
 typed job)."""
    if _TEXT_IS_TYPED.get():
        return text or ""
    cur = _CURRENT_TYPED_JOB.get()
    if cur is not None and (text or "") == cur:
        return cur
    return _RAW_FOR_PREPARED.get(text or "", text or "")


def lvp_room_area_typed(job: str, purpose: str = "install") -> Optional[tuple]:
    """lvp_room_area for the job as typed (Shop)."""
    token = _TEXT_IS_TYPED.set(True)
    try:
        return lvp_room_area(job, purpose)
    finally:
        _TEXT_IS_TYPED.reset(token)


# "The bedroom needs LVP pulled up / torn out / taken up" asks for the same work as "… needs LVP
# removed" (review 2026-11-12). "needs LVP since the carpet was pulled up" is not this.
_NEED_PULLED = re.compile(
    r"(?i)\b(needs?\s+(?:the\s+)?(?:old\s+|existing\s+)?(?:lvp|lvt))"
    # "… pulled up and replaced /, then replaced / and put back" is held for the reuse ruling (2026-11-12).
    r"(?![^.;\n]*(?:\band\b|&|\bthen\b|[.;])\s*(?:then\s+)?(?:replaced|reinstalled|re-?laid|put\s+(?:it\s+|them\s+)?back)\b)"
    # "taken up / out / to the curb" is removal; "taken care of" is not.
    r"\s+(?:pulled(?:\s+(?:up|out))?|torn(?:\s+(?:up|out))?|ripped(?:\s+(?:up|out))?|"
    r"taken\s+(?:up|out|away|off|to\s+the\s+(?:curb|dump|trash|landfill))|"
    # "hauled away / off / out" is removal, as "taken away" is (review 2026-11-13).
    r"hauled\s+(?:away|off|out|to\s+the\s+(?:curb|dump|trash|landfill)))\b")


# "… and / & / then / and then /, then / with new carpet / LVP" after an LVP removal word (review 2026-11-13).
_LVP_THEN_JOIN = r"(?:\s*,?\s*\band\s+then\s+|\s*,?\s*\bthen\s+|\s+and\s+|\s*&\s*|\s+with\s+)"
# "… and / & / then replaced, reinstalled, re-laid, put back": held for the reuse ruling.
_LVP_HELD_REPLACED = re.compile(
    r"(?i)(?:\band\b|&|\bthen\b)\s*(?:then\s+)?(?:replaced|reinstalled|re-?laid|put\s+(?:it\s+|them\s+)?back)\b")


def lvp_need_new_lvp(sent: str, join: bool = True) -> bool:
    """A need sentence that also asks for new LVP in its room (review 2026-11-13): "… removed and / & /
 then / with new LVP / LVT / flooring", or "… new floor(s)" with nothing after it. "new floor tile",
 "new floor is carpet" and a bathroom's "new floors" are not new LVP (the bath floor rule)."""
    lead = _LVP_THEN_JOIN if join else r"\b"
    if re.search(rf"(?i){lead}(?:a\s+)?new\s+(?:lvp|lvt|flooring)\b", sent or ""):
        return True
    m = re.search(rf"(?i){lead}(?:a\s+)?new\s+floors?(?:\s+(?:installed|laid|put\s+(?:down|in)))?(?=\s*(?:[.;,!?\n]|$))", sent or "")
    if not m:
        return False
    subject = re.split(r"(?i)\bneeds?\b", (sent or "")[:m.start()])[0]
    return not re.search(r"(?i)\bbath(?:room)?s?\b|\bpowder\s+room\b", subject)


def lvp_pulled_as_removed(text: str) -> str:
    return _NEED_PULLED.sub(r"\1 removed", text or "")


# An LVP condition note and the words that may follow it before an it-ask ("The bedroom has (some /
# the / worn / damaged / original) old LVP.", "There is old LVP in the bedroom.", "… old NuCore.").
_NOTE_QUAL = r"(?:(?:some|the|old|older|new|existing|worn(?:\s+out)?|damaged|original)\s+)*"
_NOTE_LVP = (r"(?:(?:waterproof\s+|rigid[\s-]core\s+)?(?:lvp|lvt)|luxury\s+vinyl|(?:waterproof\s+|new\s+)?vinyl\s+planks?|"
             r"nu[\s-]?core(?:\s+lvp)?)")
_LVP_NOTE_LEAD = (rf"(?i)((?:\b(?:has|have|had)\s+{_NOTE_QUAL}{_NOTE_LVP}|\bthere\s+(?:is|are)\s+{_NOTE_QUAL}{_NOTE_LVP}|"
                  rf"\bthere['’]s\s+{_NOTE_QUAL}{_NOTE_LVP})\b"
                  r"[^.;\n]*[.;]\s*(?:please\s+|just\s+)?)")


_DEMO_TEAR = re.compile(
    r"(?i)^\s*(?:please\s+|just\s+)?(?:(?:tear|rip|pull|take)\s+(?:it|them)\s+(?:all\s+)?(?:out|up)|(?P<rm>remove)\s+(?:it|them)(?:\s+all)?)"
    r"(?P<q>\s+only|\s*,\s*nothing\s+else|\s*,?\s*and\s+nothing\s+else)?\s*[.!]?\s*$")
_DEMO_ONLY = re.compile(r"(?i)^\s*demo(?:lition)?\s+only\s*[.!]?\s*$")
_NOTE_SUBJ_ROOM = (r"(?:(?:master|main|small(?:er)?|other|guest|back|front|kids?|spare|upstairs|downstairs|whole|entire|first|second|third|fourth|1st|2nd|3rd|4th|primary|large(?:r)?|big(?:ger)?|little|tiny|babys|rear|north|south|east|west|boys|girls|middle|extra|left|right|corner|end|upper|lower)(?:bedroom|bathroom|kitchen|hall|hallway|closet|office|den)s?|(?:(?:living|dining|family|laundry|master|primary|guest|great|bonus|utility|mud|sun|powder|play|rec|game|media)\s+)?"
                   r"(?:kitchen|bed\s*room|bath(?:room)?|hall(?:way)?|closet|den|office|pantry|basement|foyer|entry|nook|"
                   r"laundry|room|study|loft|mudroom|sunroom)s?)")
# "Demo only" anywhere in its sentence (review 2026-11-13): "Demo only for now.", "Demo only, no
# install.", "Demo only in the bedroom.", "Removal only.", "Just demo." The words that may trail it go
# with it. "Just demolition." is the job reader's own rewrite of "Just get rid of it." and is not this.
_DEMO_ONLY_PHRASE = re.compile(
    r"(?i)(?:(?:\bjust\s+)?\b(?:demo(?:lition)?|removal|tear[\s-]?out)\s+only\b|\bjust\s+(?:the\s+)?demo(?=\s*(?:[.!,;:]|$)))"
    # Trailing words, any order: "for now", "please", ", nothing else", ", no (new) install / LVP /
    # flooring (yet)", "in the <room>" (review 2026-11-13).
    r"(?:(?:\s*[,;:–—-]\s*(?:and\s+)?|\s+)(?:for\s+now|right\s+now|this\s+time|at\s+this\s+time|for\s+the\s+time\s+being|"
    r"please|(?:and\s+)?nothing\s+else|"
    r"(?:no|without)\s+(?:new\s+)?(?:install(?:ation)?|lvp|lvt|flooring|floors?|floor)(?:\s+(?:yet|for\s+now|right\s+now))?\b|"
    rf"(?:in|for)\s+(?:the\s+)?(?P<r>{_NOTE_SUBJ_ROOM})\b))*")


def _demo_canon(room: str) -> str:
    """A room word as the demo-only reader compares it: "Family Room" → "family room", "bath" →
 "bathroom", "hallway" → "hall", "laundry" → "laundry room", plurals singular."""
    r = re.sub(r"\s+", " ", (room or "").lower()).strip()
    r = re.sub(r"^the\s+", "", r).replace("bed room", "bedroom")
    if r.endswith("s") and not r.endswith("ss"):
        r = r[:-1]
    r = re.sub(r"\bbath$", "bathroom", r)
    r = re.sub(r"\bhallway$", "hall", r)
    if r == "laundry":
        r = "laundry room"
    return r


def _demo_room_hit(name: str, demo: set, sized: list) -> bool:
    """A sized room is a demo-only room: same name, or the note names it more fully than its size
 did ("The master bathroom has old LVP." with "Master bathroom 8' x 10'." read as "bathroom")."""
    n = _demo_canon(name)
    if n in demo:
        return True
    names = {_demo_canon(x) for x in sized}
    if sum(1 for x in sized if _demo_canon(x) == n) > 1:
        return False  # two sized rooms share this name ("master bedroom" and "bedroom"): only an exact note
    return any(d.endswith(" " + n) and d not in names for d in demo)


def _demo_note_rooms(sentence: str) -> set:
    """Every subject room of an LVP condition note ("The bedroom and kitchen have old LVP." → both)."""
    s = sentence.strip()
    m_all = re.match(rf"(?i)(both\s+rooms|all\s+(?:the\s+|of\s+the\s+)?rooms|every\s+room)\s+(?:both\s+)?(?:has|have|had)\s+{_NOTE_QUAL}{_NOTE_LVP}\b", s)
    if m_all:
        # "Both rooms have old LVP." = the first two sized rooms ("The kitchen and bedroom have …");
        # "All rooms / Every room" = every sized room (review 2026-11-13).
        return {"*2"} if m_all.group(1).lower().startswith("both") else {"*"}
    m = re.match(rf"(?i)(?:both\s+)?(?:the\s+)?(?P<rooms>{_NOTE_SUBJ_ROOM}(?:\s*(?:,|and|&)\s*(?:the\s+)?{_NOTE_SUBJ_ROOM})+)"
                 rf"\s+(?:both\s+)?(?:has|have|had)\s+{_NOTE_QUAL}{_NOTE_LVP}\b", s)
    if m:
        return {_demo_canon(x) for x in re.split(r"(?i)\s*(?:,|\band\b|&)\s*", m.group("rooms")) if x.strip()}
    one = _demo_note_room(s)
    return {one} if one else set()


def _demo_note_room(sentence: str) -> Optional[str]:
    """The subject room of an LVP condition note ("The bedroom (next to the kitchen) has old LVP" →
 bedroom; "There's old LVP in the bedroom" → bedroom; "Old LVP in the bedroom." → bedroom; "The
 bedroom floor is old LVP." → bedroom), else None. The room keeps its spaces ("family room")."""
    s = sentence.strip()
    m = re.match(rf"(?i)(?:the\s+)?(?P<room>{_NOTE_SUBJ_ROOM})\b[^.;!?]*?\b(?:has|have|had)\s+{_NOTE_QUAL}{_NOTE_LVP}\b", s)
    if not m:
        m = re.match(rf"(?i)there(?:\s+is|\s+are|['’]s)\s+{_NOTE_QUAL}{_NOTE_LVP}\b[^.;!?]*?\bin\s+(?:the\s+)?(?P<room>{_NOTE_SUBJ_ROOM})\b", s)
    if not m:
        m = re.fullmatch(rf"(?i)(?:the\s+)?(?P<room>{_NOTE_SUBJ_ROOM})(?:\s+(?:floors?|flooring))?\s+(?:is|are)\s+(?:all\s+)?"
                         rf"{_NOTE_QUAL}{_NOTE_LVP}(?:\s+(?:flooring|floors?|planks?))?\s*[.!]?", s)
    if not m:
        m = re.fullmatch(rf"(?i)(?:there\s+is\s+|there['’]s\s+)?(?:some\s+|the\s+)?(?:old|older|existing|worn(?:\s+out)?|damaged|original)\s+"
                         rf"{_NOTE_QUAL}{_NOTE_LVP}(?:\s+(?:flooring|floors?|planks?))?\s+in\s+(?:the\s+)?(?P<room>{_NOTE_SUBJ_ROOM})\s*[.!]?", s)
    return _demo_canon(m.group("room")) if m else None


_DEMO_INSTALL = re.compile(
    r"(?i)^(?P<head>\s*(?:please\s+|then\s+|also\s+)*(?:install|lay|put\s+down)\s+(?:new\s+)?"
    r"(?:lvp|lvt|luxury\s+vinyl(?:\s+plank)?|vinyl\s+planks?)(?:\s+(?:flooring|floors?))?)"
    r"(?:\s+in\s+(?P<list>[a-z ,&]+?))?\s*[.!]?\s*$")


def _demo_only_rest(sentence: str, room: Optional[str]) -> Optional[str]:
    """None when the sentence says no "demo only" / "removal only" / "just demo" (or names a room
 with no noted room, `room` None); else what is left of it once those words go ("" = nothing left)."""
    m = _DEMO_ONLY_PHRASE.search(sentence or "")
    if not m:
        return None
    if m.group("r") and room is None:
        return None
    rest = (sentence[:m.start()] + " " + sentence[m.end():]).strip()
    if re.fullmatch(r"(?i)[\s.,;:!–—-]*(?:(?:and|please|just|then)[\s.,;:!]*)*", rest):
        return ""
    rest = re.sub(r"^[\s,;:–—-]+(?:and\s+)?", "", rest)
    return rest[:1].upper() + rest[1:] + ("" if rest.rstrip()[-1:] in ".!?" else ".") + " "


def _demo_only_scan(text: str):
    """(parts, {index: replacement}, demo-only rooms) for lvp_demo_only_rewrite / lvp_demo_only_rooms.

 A demo-only ask after an LVP condition note: the note, then "Tear / Rip / Pull / Take it out / up"
 ("… only", ", nothing else", "and nothing else") or "Remove it." (only with demo-only words), then
 the demo-only words; or the note followed straight by the demo-only words. Every accepted wording
 reads the same as "Demo only." (review 2026-11-13)."""
    parts = re.findall(r"[^.!?\n]*[.!?]+\s*|[^.!?\n]+\s*$|\n", text or "")
    sized = [_demo_canon(n) for n, _a in _sized_rooms(text or "")]
    edit: dict = {}
    rooms: set = set()

    def _noted(k):
        if k is None or k in edit:
            return set()
        got = _demo_note_rooms(parts[k])
        if "*2" in got:
            # "Both rooms" names both sized rooms on a two-room job; with three or
            # more it is not guessed — no room's install bills and a HOLD asks which (lvp_both_rooms_held).
            return set(sized) if len(sized) >= 3 else set(sized[:2])
        return set(sized) if "*" in got else got

    def _take(noted, prev, i, nxt, rest):
        rooms.update(noted)
        m_d = _DEMO_ONLY_PHRASE.search(parts[nxt]) if nxt is not None and rest is not None else None
        if m_d and m_d.group("r"):
            # "… Demo only in the kitchen." after a bedroom note: that room is demo only too.
            rooms.add(_demo_canon(m_d.group("r")))
        edit[prev] = " "
        if i is not None:
            edit[i] = " "
        if nxt is not None and rest is not None:
            edit[nxt] = rest or " "

    for i, part in enumerate(parts):
        if i in edit or not part.strip():
            continue
        prev = next((k for k in range(i - 1, -1, -1) if parts[k].strip()), None)
        nxt = next((k for k in range(i + 1, len(parts)) if parts[k].strip()), None)
        m = _DEMO_TEAR.match(part)
        if not m:
            noted = _noted(prev)
            rest = _demo_only_rest(part, "noted") if noted else None
            if rest is not None:
                _take(noted, prev, None, i, rest)
            continue
        if prev is None:
            continue
        noted = _noted(prev)
        rest = _demo_only_rest(parts[nxt], "noted" if noted else None) if nxt is not None else None
        if m.group("rm") and rest is None:
            continue  # "Remove it." alone is the held "remove it" family, not demo only
        if not (m.group("q") or rest is not None):
            continue
        if noted:
            _take(noted, prev, i, nxt, rest)
        elif not m.group("rm") and re.search(r"(?i)\b(?:install|lay|put\s+down)\b[^.!?]*\b(?:lvp|lvt|luxury\s+vinyl|vinyl\s+planks?)\b", parts[prev]) \
                and not re.search(r"(?i)\b(?:remov\w*|tear|rip|demo\w*)\b", parts[prev]):
            edit[i] = " "
            if rest is not None:
                edit[nxt] = rest or " "
    return parts, edit, rooms


_BOTH_ROOMS_WORDS = re.compile(r"(?i)\b(?:both\s+of\s+the\s+(?:two\s+|2\s+)?rooms|both\s+the\s+rooms|both\s+(?:two|2)\s+rooms|the\s+(?:two|2)\s+rooms)\b")


def lvp_both_rooms_words(text: str) -> str:
    """"Both of the rooms", "Both the rooms", "The two rooms" read as "Both rooms" (review 2026-11-13)."""
    return _BOTH_ROOMS_WORDS.sub(lambda m: "Both rooms" if m.group(0)[:1].isupper() else "both rooms", text or "")


def lvp_demo_only_rooms(text: str) -> set:
    """The rooms a demo-only tear-out after an LVP condition note makes demo only (canonical names)."""
    return _demo_only_scan(lvp_both_rooms_words(lvp_room_text(text or "")))[2]


def lvp_demo_only_rewrite(text: str) -> str:
    """Demo-only tear-out ("Tear it out. Demo only (for now /, no install / in the bedroom)." /
 "Demolition only." / "… only." / ", nothing else" / "and nothing else"), review 2026-11-12/13.
 After an LVP condition note it is demo only for that room: the note, the tear-out and the
 demo-only words go; an install that names only that room goes, a list install loses that room,
 and a room-less "Install LVP." names the other sized rooms (or goes when that room is the only
 sized room). Other rooms' installs and other trades stay. Right after a plain LVP install the
 tear-out is dropped (the install stays). Otherwise the wording stays (tile, cabinets, no note).
 A tear-out followed by "; …" or ", then …" is not this."""
    text = _strip_room_qualifiers(lvp_both_rooms_words(text or ""))
    parts, edit, rooms = _demo_only_scan(text)
    if not rooms:
        # A note that names its room only in the joined room text ("Both bedrooms / The master's
        # bedroom / The master has old LVP." beside a sized master bedroom and bedroom): read that text.
        joined = lvp_room_text(text)
        if joined != text:
            p2, e2, r2 = _demo_only_scan(joined)
            if r2:
                text, parts, edit, rooms = joined, p2, e2, r2
    if not edit:
        return _strip_both_rooms(text or "")
    sized = [n for n, _a in _sized_rooms(text or "")]
    others = [n for n in sized if not _demo_room_hit(n, rooms, sized)]
    for k, other in enumerate(parts):
        if k in edit or not rooms:
            continue
        m = _DEMO_INSTALL.match(other)
        if not m:
            continue
        if m.group("list") is None:
            if any(_demo_room_hit(n, rooms, sized) for n in sized):
                if not others:
                    edit[k] = " "
                else:
                    # The other sized rooms, named: bills as "Install LVP in the kitchen." does on every
                    # header (a "No LVP in the bedroom." cut clears Full home on a house-sf job).
                    edit[k] = f"{m.group('head').strip()} in the {' and the '.join(others)}. "
            continue
        items = [x for x in re.split(r"\s*(?:,|&|\band\b)\s*", m.group("list").strip()) if x.strip()]
        items = [re.sub(r"(?i)^(?:the|both)\s+", "", x.strip()) for x in items]
        if not items or not all(re.fullmatch(rf"(?i){_NOTE_SUBJ_ROOM}", x) or x.lower() in sized for x in items):
            continue
        keep = [x for x in items if _demo_canon(x) not in rooms and not _demo_room_hit(x, rooms, sized)]
        if len(keep) == len(items):
            continue
        edit[k] = " " if not keep else f"{m.group('head').strip()} in the {' and the '.join(keep)}. "
    return _strip_both_rooms("".join(edit.get(k, p) for k, p in enumerate(parts)))


def _trade_words_only(text: str) -> str:
    import trade_synonyms as _trade_synonyms
    return _trade_synonyms.canonical_trade_words(text or "")


_ROOM_QUALIFIER = (r"(?:master|main|small(?:er)?|other|guest|back|front|kid['’]?s['’]?|kids['’]?|spare|upstairs|downstairs|whole|entire|"
                   r"first|second|third|fourth|1st|2nd|3rd|4th|primary|large(?:r)?|big(?:ger)?|little|tiny|baby['’]?s|rear|north|south|"
                   r"east|west|boys['’]?|girls['’]?|middle|extra|left|right|corner|end|upper|lower)")
_SIZED_QUALIFIED = re.compile(
    r"\b([a-z]+(?:['’]s)?)\s+([a-z]+(?:\s+(?:room|area|nook))?)\s*(?::|\(|=|\s+is)?\s*\(?\s*\d+(?:\.\d+)?\s*(?:'|’|ft\.?|feet)?\s*[x×]\s*\d", re.I)


@functools.lru_cache(maxsize=1)
def _paren_size_re() -> re.Pattern:
    return re.compile(
        rf"(?i)\b({_ROOM_VOCAB})\s*\(\s*(\d+(?:\.\d+)?)\s*(?:'|’|ft\.?|feet)?\s*(?:[x×]|\s+by\s+)\s*(\d+(?:\.\d+)?)\s*(?:'|’|ft\.?|feet)?\s*\)")


def list_area_is_the_rooms(text: str, start: int, sf: float) -> bool:
    """An area right after the last room of a list ("… the bedroom (200 sf) and hall (50 sf)", "… the bedroom
 and the hall (50 sf)") is that room's own area, not the list's total (9:47 PM, answer 1),
 when an earlier room of the list carries its own area, when the last room has no size of its own, or
 when the area is below a listed room's own size (review 2026-11-15, items 1-2). ``start`` is the
 position of the last room's word."""
    t = text or ""
    # A trailing sentence or total word after the list ("… and the hall. It is 40 sf.", "… and the hall.
    # Total 200 sf.") is always the list's total (Ed 9:47 #1; review of 97298c8, item 1): only an area typed
    # on the room itself can be that room's own.
    after = t[start:]
    num = re.search(r"\d{1,5}(?:\.\d+)?\s*(?:sf|sq|square)", after)
    if num and re.search(r"[.;!?\n:]|\b(?:it|that|which|they|this)\s*(?:is|are|['’]s|measures?|totals?|comes?)\b|\btotal\b",
                         after[:num.start()], re.I):
        return False
    # "… and the hall, 300 sf total." / "- 300 sf total" / "(300 sf total)": a "total" on the area is the list's
    # (review of 31cb601, item 2); "hall (50 sf)" stays the hall's own.
    if num and re.match(r"(?i)\s*(?:total\b|in\s+total\b|combined\b|altogether\b|together\b)", after[num.end():num.end() + 16]):
        return False
    sent_start = max(t.rfind(c, 0, start) for c in ".;!?\n") + 1
    seg = t[sent_start:start]
    if re.search(r"(?i)\(\s*(?:about\s+|approx\.?\s+|~\s*)?\d{2,5}\s*(?:sf|sq|square)|[a-z]\s*[,:-]\s*(?:about\s+|~\s*)?\d{2,5}\s*(?:sf|sq|square)", seg):
        return True
    dims = {}
    for rx in (_NAMED_ROOM_SIZE, _ROOM_SIZE_MORE):
        for m in rx.finditer(t):
            name = re.sub(r"\s+", " ", m.group(1).lower()).split()[-1]
            try:
                dims.setdefault(name, float(m.group(2)) * float(m.group(3)))
            except (TypeError, ValueError):
                continue
    last = re.match(rf"(?i)({_ROOM_VOCAB})", t[start:])
    last_name = re.sub(r"\s+", " ", last.group(1).lower()).split()[-1] if last else ""
    if last_name and last_name not in dims:
        return True
    listed = [re.sub(r"\s+", " ", x.lower()).split()[-1] for x in re.findall(rf"(?i)\b(?:{_ROOM_VOCAB})\b", seg)] + [last_name]
    return any(dims.get(n, 0) > sf + 0.5 for n in listed)


def _restate_room_areas(text: str) -> str:
    """A room's stated area or a size in parentheses read where it is typed would break the sentence it
 sits in ("Skip the bedroom (200 sf).", "No LVP in the bedroom (200 sf).", "The bedroom is 200 sf,
 skip it."): the area words leave the sentence, and the size is restated once at the end ("The
 bedroom is 200 sf."), so the cut reads plainly and the room keeps its stated size (review
 2026-11-14)."""
    t = text or ""
    tail = []
    #"The hall, 244 sf total needs LVP removed and new LVP." — one room as the
    # subject with "N sf total" is that room's area (an ask's "in the bedroom, 244 sf total" is not).
    t = re.sub(rf"(?i)(^|[.;!?\n]\s*)((?:the\s+)?(?:{_ROOM_VOCAB}))\s*,\s*(\d{{2,5}})\s*(?:sf|sq\.?\s*ft\.?|square\s+feet)\s+total\b"
               r"(?=\s+(?:needs?|gets?|has|have|will|should|is)\b)",
               lambda m: f"{m.group(1)}{m.group(2)} ({m.group(3)} sf)", t)
    # R1 sibling (review of 97298c8, item 2): "The hall needs LVP removed and new LVP. It is 244 sf." — one room as
    # the subject and no other room in that sentence; the next sentence's bare area is that room's.
    def _subject_area(m):
        if len(re.findall(rf"(?i)\b(?:{_ROOM_VOCAB})\b", m.group(3))) or not re.search(rf"(?i)\b{_LVP_ANY_WORD}\b", m.group(3)):
            return m.group(0)
        return f"{m.group(1)}{m.group(2)} ({m.group(5)} sf){m.group(3)}{m.group(4)}"
    t = re.sub(rf"(?i)(^|[.;!?\n]\s*)((?:the\s+)?(?:{_ROOM_VOCAB}))(\s+(?:needs?|gets?|has|have|will|should)\b[^.;!?\n]*)([.;!?])"
               r"\s*(?:it|that)(?:['’]s|\s+is|\s+measures)\s+(?:about\s+|approx\.?\s+|~\s*)?(\d{2,5})\s*(?:sf|sq\.?\s*ft\.?|square\s+feet|sqft)"
               r"\s*(?:total\s*)?(?=[.;!?\n]|$)[.;!?]?", _subject_area, t)
    # A header sentence that is only "<room> N sf." ("1200 sf house. Living room 300 sf. Install LVP.") is that room's
    # area, as "The living room is 300 sf." (review of 31cb601, item 4).
    t = re.sub(rf"(?i)(^|[.;!?\n]\s*)((?:the\s+)?(?:{_ROOM_VOCAB}))\s+(\d{{2,5}})\s*(?:sf|sq\.?\s*ft\.?|square\s+feet|sqft)(?=\s*(?:[.;!?\n]|$))",
               lambda m: f"{m.group(1)}{m.group(2)} is {m.group(3)} sf" if not re.search(r"(?i)basement", m.group(2)) else m.group(0), t)
    # "the 200 sf bedroom" is "the bedroom (200 sf)" (review 2026-11-14, seventh pass).
    t = re.sub(rf"(?i)\b(the|a|my|our)\s+(\d{{2,5}})\s*(?:sf|sq\.?\s*ft\.?|square\s+(?:feet|ft\.?)|sqft)\s+"
               rf"((?:[a-z]+['’]?s?\s+)?(?:{_ROOM_VOCAB}))\b",
               lambda m: f"{m.group(1)} {m.group(3)} ({m.group(2)} sf)", t)
    for rx, area in ((_ROOM_AREA, True), (_ROOM_AREA_IT, True), (_paren_size_re(), False)):
        def _out(m, rx=rx, area=area):
            if m.group(1).lower() in ("rooms", "areas") or re.search(
                    r"(?i)\b(?:both|two|three|all|every|each|[2-4])\s+(?:of\s+the\s+)?$", m.string[max(0, m.start() - 14):m.start()]):
                return m.group(0)  # "both rooms, about 300 sf" is the stated total
            if re.search(rf"(?i)\b(?:{_ROOM_VOCAB})['’]?s?\s+$", m.string[max(0, m.start() - 16):m.start()]):
                return m.group(0)  # "the bedroom closet (20 sf)" is one place, read where it is typed
            # After a room list the area is the total for the rooms (4:34 PM, ruling 2:
            # "Install LVP in the bedroom and kitchen. It is 200 sf." is 200 sf in all); only "(N sf)" on
            # the last room stays that room's.
            if (rx is _ROOM_AREA_IT or rx is _ROOM_AREA) and re.search(
                    r"(?i)(?:\band|,|&|/)\s+(?:the\s+)?$", m.string[max(0, m.start() - 12):m.start()]) \
                    and not list_area_is_the_rooms(m.string, m.start(), float(m.group(3) if rx is _ROOM_AREA else m.group(2))):
                return m.group(0)
            if rx is _ROOM_AREA and re.match(r"(?i)\s+(?:is|measures|measuring)\s", m.group("sep")) and re.match(
                    r"\s*(?:[.;!?\n]|$)", m.string[m.end():m.end() + 2]) and not re.search(r"(?i)\b(?:skip|not|no|except)\b",
                                                                                   m.string[max(0, m.start() - 40):m.start()]) \
                    and not re.match(r"(?i)\s*[;,]\s*(?:skip|exclude|leave\s+out|do\s+not\s+do|don['’]t\s+do)\s+it\b",
                                     m.string[m.end():m.end() + 30]):
                return m.group(0)  # "The bedroom is 200 sf." already reads plainly
            room = m.group(1)
            # Keep a qualifier that picks one of two sized rooms ("the big / master's / small bedroom
            # (200 sf)") on the restated size, so the area lands on that room (review 2026-11-14).
            q = re.search(r"(?i)\b(master(?:['’]s|s['’]?)?|primary|main|big(?:ger|gest)?|large(?:r|st)?|guest|"
                          r"small(?:er|est)?|spare|kids?['’]?s?)\s+$", m.string[max(0, m.start() - 24):m.start()])
            name = (q.group(1).lower() + " " if q else "") + room.lower()
            if area:
                n = m.group(3) if rx is _ROOM_AREA else m.group(2)
                tail.append(f"The {name} is {n} sf.")
            else:
                tail.append(f"The {name} is {m.group(2)}' x {m.group(3)}'.")
            return room
        t = rx.sub(_out, t)
    if not tail:
        return t
    # "The bedroom, skip it." → "Skip the bedroom."
    t = re.sub(rf"(?i)\b(?:the\s+)?({_ROOM_VOCAB})\s*[,;]\s*(skip|exclude|leave\s+out|do\s+not\s+do|don['’]t\s+do)\s+it\b",
               lambda m: f"{m.group(2)} the {m.group(1).lower()}", t)
    return t.rstrip() + " " + " ".join(dict.fromkeys(tail))


_BOTH_ROOMS_PHRASE = re.compile(r"(?i)\b(?:both\s+(?:of\s+the\s+)?rooms|the\s+two\s+rooms)\b")
_REMOVE_VERB = r"(?:remove|pull(?:\s+up|\s+out)?|tear\s+(?:out|up)|rip\s+(?:out|up)|take\s+(?:out|up)|demo\w*)"
_INSTALL_VERB = r"(?:install|put\s+(?:in|down)|lay|add)"


def _share_task_place(text: str) -> str:
    """"Remove the LVP in the hall (244 sf) and install new LVP." / "Install LVP in the hall and remove the old
 LVP.": one sentence, a removal and an install, one place — the clause that names no place takes the other's
 (review 2026-11-15, item 11)."""
    def _one(sent: str) -> str:
        m = re.match(rf"(?is)(\s*.*?\b(?:{_REMOVE_VERB}|{_INSTALL_VERB})\b[^.;!?]*?\b{_PLACE_LVP_WORD}\b[^.;!?]*?\s(?:in|from)\s+(?P<place>(?:the\s+)?[^.;!?]+?))"
                     rf"(\s*,?\s+and\s+(?:then\s+)?(?:{_REMOVE_VERB}|{_INSTALL_VERB})\s+(?:the\s+)?(?:new\s+|old\s+|existing\s+)?{_PLACE_LVP_WORD}"
                     r"(?:\s+flooring)?)(\s*[.;!?]?\s*)$", sent)
        if not m:
            return sent
        first, second = m.group(1), m.group(3)
        if not (re.search(rf"(?i)\b{_REMOVE_VERB}\b", first) and re.search(rf"(?i)\b{_INSTALL_VERB}\b", second)
                or re.search(rf"(?i)\b{_INSTALL_VERB}\b", first) and re.search(rf"(?i)\b{_REMOVE_VERB}\b", second)):
            return sent
        place = re.sub(r"\s*\(\s*\d[^)]*\)\s*$", "", m.group("place")).strip()
        if not re.search(rf"(?i)\b(?:{_ROOM_VOCAB}|rooms?)\b", place):
            return sent
        return first + second + " in " + place + m.group(4)
    return "".join(_one(p) for p in re.split(r"(?<=[.;!?\n])", text or ""))


def _split_both_rooms_tasks(text: str) -> str:
    """"Remove the LVP in both rooms and install new LVP in the kitchen." is two tasks, read as the two
 sentences ("Remove the LVP in both rooms. Install new LVP in the kitchen."), so the install names only
 its room (review 2026-11-14, seventh pass)."""
    def _one(sent: str) -> str:
        new_place = r"new\s+(?:lvp|lvt|vinyl(?:\s+plank)?|floor(?:ing)?)\s+(?:in|for|on)\s+the\b"
        if not (_BOTH_ROOMS_PHRASE.search(sent) and re.search(rf"(?i)\b{_REMOVE_VERB}\b", sent)
                and re.search(rf"(?i)\b(?:{_INSTALL_VERB}|{new_place})", sent)):
            return sent
        return re.sub(rf"(?i)\s*,?\s+and\s+(?:then\s+)?(?=(?:{_INSTALL_VERB}|{_REMOVE_VERB})\b|{new_place})",
                      lambda m: ". ", sent, count=1)
    parts = re.split(r"(?<=[.;!?\n])", text or "")
    out = "".join(_one(p) for p in parts)
    return re.sub(r"\. ([a-z])", lambda m: ". " + m.group(1).upper(), out) if out != (text or "") else out


def lvp_room_text(text: str) -> str:
    return _lvp_room_text_cached(text or "")


_BIG_Q = r"(?:big|bigger|biggest|large|larger|largest)"
_SMALL_Q = r"(?:small|smaller|smallest|little)"
_FT = r"\d+(?:\.\d+)?\s*(?:'|’|ft\.?|feet)?"
_BED_SIZE = re.compile(rf"(?i)\bbedroom(?:\s*#?\s*\d)?\s+({_FT})\s*(?:x|×|by)\s*({_FT})")


def _size_named_bedrooms(t: str) -> str:
    """(5:36 PM, answer 3) on headers whose bedrooms carry no names ("bedroom 12' x 14' and bedroom
 10' x 10'", "bedroom 1 … and bedroom 2 …", "Two bedrooms, 12' x 14' and 10' x 10'"), with no master / primary:
 when an ask says big / large / small, the bigger sized bedroom is "large bedroom" and the smaller "small bedroom",
 as on a named header (review of 31cb601, item 5). A tie in size stays as it is."""
    if not re.search(rf"(?i)\b(?:{_BIG_Q}|{_SMALL_Q})\s+bedroom\b(?!\s*\d)", t) or re.search(r"(?i)\b(?:master|primary)\b", t):
        return t
    num = lambda x: float(re.match(r"\d+(?:\.\d+)?", x).group(0))
    two = re.search(rf"(?i)\b(?:two|2)\s+bedrooms\s*[,:]?\s*({_FT})\s*(?:x|×|by)\s*({_FT})\s*(?:,?\s*and|&)\s*({_FT})\s*(?:x|×|by)\s*({_FT})", t)
    if two:
        a1, a2 = num(two.group(1)) * num(two.group(2)), num(two.group(3)) * num(two.group(4))
        if a1 == a2:
            return t
        first, second = ("large", "small") if a1 > a2 else ("small", "large")
        t = (t[:two.start()] + f"{first.capitalize()} bedroom {two.group(1)} x {two.group(2)} and {second} bedroom "
             f"{two.group(3)} x {two.group(4)}" + t[two.end():])
    else:
        every = list(_BED_SIZE.finditer(t))
        beds = [m for m in every if not re.search(rf"(?i)\b(?:{_ROOM_QUALIFIER})\s*$", t[max(0, m.start() - 20):m.start()])]
        if len(beds) != 2 or len(every) != 2:
            return t  # a named sized bedroom beside them: the named-header rule reads it
        areas = [num(m.group(1)) * num(m.group(2)) for m in beds]
        if areas[0] == areas[1]:
            return t
        big = 0 if areas[0] > areas[1] else 1
        for i in sorted((0, 1), key=lambda k: -beds[k].start()):
            m = beds[i]
            q = "large" if i == big else "small"
            t = t[:m.start()] + f"{q} bedroom {m.group(1)} x {m.group(2)}" + t[m.end():]
    t = re.sub(rf"(?i)\b{_BIG_Q}\s+bedroom\b(?!\s*\d)", "large bedroom", t)
    t = re.sub(rf"(?i)\b{_SMALL_Q}\s+bedroom\b(?!\s*\d)", "small bedroom", t)
    return t


@functools.lru_cache(maxsize=8192)
def _lvp_room_text_cached(text: str) -> str:
    """The typed job with its room names made unambiguous for the LVP readers (B):
 (1) two sized rooms that share a base word ("master bedroom 12' x 14' and bedroom 10' x 10'") get
 the qualified one joined into one name ("masterbedroom"), so the longest sized name always wins and
 "the bedroom" is the plain one; (2) any other qualifier before a sized room ("main / small / other /
 whole / kid's / 2nd bedroom", "the bedroom area / side") is that room, unless the qualified name is
 itself sized. Labels are put back with lvp_room_label."""
    t = re.sub(r"(?i)\bbed\s+room(s?)\b", r"bedroom\1", text or "")
    t = _size_named_bedrooms(t)
    # Numbered sized rooms ("bedroom 1 12' x 14' and bedroom 2 10' x 10'") are their own names (review
    # 2026-11-14, eighth pass): "bedroom 2" / "bedroom #2" is "bedroomtwo".
    rest_no_hdr = re.sub(r"(?i)\b(?:bedroom|bathroom|bath|room)\s*#?\s*\d\s+\d+(?:\.\d+)?\s*(?:'|’|ft|feet)?\s*(?:x|×|by)\s*\d+(?:\.\d+)?\s*(?:'|’|ft|feet)?", " ", t)
    if re.search(r"(?i)\b(?:bed\s*rooms?|bath(?:room)?s?|rooms?)\s*#?\s*\d\s+\d+(?:\.\d+)?\s*(?:'|’|ft|feet)?\s*(?:x|×|by)\b", t) and not re.search(
            r"(?i)\b(?:bedroom|bathroom|bath)s?\b(?!\s*(?:#\s*|no\.\s*|number\s+)?[1-6]\b)", rest_no_hdr):
        # not when the ask also says "the (north / 2nd / primary) bedroom" without a number: that reads as before
        words = {"1": "one", "2": "two", "3": "three", "4": "four", "5": "five", "6": "six"}
        t = re.sub(r"(?i)\b(bedroom|bathroom|bath|room)\s*(?:#\s*|no\.\s*|number\s+)?([1-6])\b(?!\s*(?:'|’|ft|feet|x|×|by|sf|sq)\b)(?!\.\d)",
                   lambda m: m.group(1).lower() + words[m.group(2)], t)
    # "…, which is 200 sf of drywall." is another trade's area: its own sentence, so the LVP room list
    # keeps every room (review 2026-11-14, eighth pass).
    t = re.sub(r"(?i)\s*,?\s+(?:which|that)\s+(?:is|has)\s+(?=(?:about\s+)?\d[\d,]*\s*(?:sf|sq\.?\s*ft|square\s+feet)\s+of\s+"
               r"(?!(?:new\s+|the\s+)?(?:lvp|lvt|luxury|vinyl|floor|flooring|planks?|space)\b))", ". There is ", t)
    t = _share_task_place(_split_both_rooms_tasks(_restate_room_areas(t)))
    # "the kitchen and both other rooms / the other two rooms" names the other sized rooms (review
    # 2026-11-14, seventh pass).
    names = list(dict.fromkeys(n for n, _a in _sized_rooms(t)))

    def _others(m):
        sent = m.string[max(m.string.rfind(".", 0, m.start()), 0):m.start()]
        named = [n for n in names if re.search(rf"(?i)\b{re.escape(n)}s?\b", sent)]
        rest = [n for n in names if n not in named]
        if not named or len(rest) != 2:
            return m.group(0)
        return f"{m.group(1)} the {rest[0]} and the {rest[1]}"
    t = re.sub(r"(?i)(\s+(?:and|&|plus)\s+)(?:both\s+(?:of\s+the\s+)?other\s+rooms|the\s+(?:other\s+two|two\s+other)\s+rooms)\b", _others, t)
    # "Install LVP but skip the bedroom." is "Install LVP. Skip the bedroom." (review 2026-11-14).
    t = re.sub(r"(?i)\s*,?\s+but\s+(skip|exclude|leave\s+out|don['’]t\s+do|do\s+not\s+do)\b",
               lambda m: ". " + m.group(1)[0].upper() + m.group(1)[1:], t)
    bases: dict = {}
    for m in _SIZED_QUALIFIED.finditer(t):
        q, base = m.group(1).lower(), m.group(2).lower()
        # "master's / masters / masters' bedroom 12' x 14'" is the master bedroom.
        q = re.sub(r"(?:['’]s|s['’]?|['’])$", "", q) if re.fullmatch(_ROOM_QUALIFIER, re.sub(r"(?:['’]s|s['’]?|['’])$", "", q), re.I) else q
        bases.setdefault(base, []).append(q)
    for n, _a in _sized_rooms(t):
        bases.setdefault(n, [])
    count = {n: sum(1 for x, _a in _sized_rooms(t) if x == n) for n in bases}
    short = {"bedroom": "bed", "bathroom": "bath"}
    for base, quals in bases.items():
        if count.get(base, 0) < 2:
            continue
        aliases = []
        for q in dict.fromkeys(quals):
            if q in _NOT_ROOM_NAME or not re.fullmatch(_ROOM_QUALIFIER, q, re.I):
                continue
            alias = re.sub(r"[^a-z0-9]", "", q) + base.replace(" ", "")
            aliases.append(alias)
            qe = re.escape(q) + r"(?:['’]s|s['’]?|['’])?"
            # "the master / master's / masters / masters' bedroom", "the master bed (room)", bare
            # "the master / the masters", "in master" (review 2026-11-14).
            t = re.sub(rf"(?i)\b{qe}\s+{re.escape(base)}s?\b", alias, t)
            if base in short:
                t = re.sub(rf"(?i)\b{qe}\s+{short[base]}(?:\s+room)?\b", alias, t)
            # "the master suite" is the master bedroom (as on 334e214).
            t = re.sub(rf"(?i)\b(the|my|our|their|in|to|for)\s+{qe}\s+suite\b", lambda m, a=alias: f"{m.group(1)} {a}", t)
            # never before another room ("the primary kitchen" is the kitchen; review of 97298c8, item 3)
            t = re.sub(rf"(?i)\b(the|my|our|their|in|to|for)\s+{qe}(?![a-z])(?!\s*(?:{re.escape(base)}|{short.get(base, base)}|rooms?\b|suite|closet|bath))"
                       rf"(?!\s+(?:{_ROOM_VOCAB})\b)",
                       lambda m, a=alias: f"{m.group(1)} {a}", t)
            if q == "master" and base == "bedroom":
                #on any header with a sized master, "the large / big / primary bedroom"
                # is the master (also beside a guest bedroom; no longer a HOLD).
                t = re.sub(r"(?i)\b(?:primary|large(?:r|st)?|big(?:ger|gest)?)(?:['’]s)?\s+bed\s*room\b", alias, t)
                # (8:07 AM): "the primary / main / large / big" alone is the master too.
                # Only the bare word ("the primary.", "the big one") or "<qualifier> bedroom" is the master: a
                # qualifier on another noun ("the big kitchen / window / hall", "the main floor / level") never
                # is (review 2026-11-14, seventh pass).
                big = r"(?:primary|main|large(?:r|st)?|big(?:ger|gest)?)"
                small = r"(?:small(?:er|est)?|little|other)"
                # "the primary / master suite", "the primary BR / bdrm" are the master (Ed 8:07).
                t = re.sub(rf"(?i)\b(the|my|our|in|to|for)\s+(?:{big}|master)\s+(?:suite|br|bdrm|bedrm|bed\s+rm)\b",
                           lambda m, a=alias: f"{m.group(1)} {a}", t)
                t = re.sub(rf"(?i)\bthe\s+{big}\s+of\s+the\s+(?:two\s+|2\s+)?bedrooms\b", f"the {alias}", t)
                t = re.sub(rf"(?i)\bthe\s+{small}\s+of\s+the\s+(?:two\s+|2\s+)?bedrooms\b", f"the {base}", t)
                # "the bedroom, the big one" is the master; "the bedroom, not the big one" is the plain bedroom.
                t = re.sub(rf"(?i)\bthe\s+{re.escape(base)}\s*,\s*the\s+{big}\s+one\b", f"the {alias}", t)
                t = re.sub(rf"(?i)\b(next\s+to|beside|across\s+(?:the\s+hall\s+)?from|near|by|off(?:\s+of)?)\s+the\s+(?:master|primary|{alias})(?:['’]s)?(?:\s+bed(?:room)?)?\b",
                           lambda m: f"{m.group(1)} it", t)
                t = re.sub(rf"(?i)\b(the|my|our)\s+{big}(?:\s+one)?(?=\s*(?:[.,;:!?)\n]|$)|\s+(?:and|or|has|have|gets|get|needs|need|is|too|also|only|as\s+well)\b)",
                           lambda m, a=alias: f"{m.group(1)} {a}", t)
        if not aliases:
            continue
        if base == "bedroom" and "masterbedroom" not in aliases:
            # (9:47 PM, answers 4-5): with no sized master, "the master (bedroom)" is the
            # sized primary bedroom; with a guest + bedroom header it is not guessed (which-bedroom HOLD).
            master = (r"(?i)\b(?:the\s+|my\s+|our\s+)?master(?:['’]s|s['’]?)?(?:\s+(?:bed\s*rooms?|bed|suite|br|bdrm))?\b"
                      r"(?!\s*(?:bath|closet))")  # "master suite / bedrooms" too (review 2026-11-15, item 13)
            if "primarybedroom" in aliases:
                t = re.sub(master, "the primarybedroom", t)
            elif count[base] > len(aliases):
                t = re.sub(master, "the which" + base, t)
                # primary = master (Ed 8:07): with no sized master or primary, "the primary bedroom / suite" is the
                # same unknown bedroom (review of 97298c8, item 3).
                t = re.sub(r"(?i)\b(?:the\s+|my\s+|our\s+)?primary(?:['’]s)?\s+(?:bed\s*rooms?|bed|suite|br|bdrm)\b", "the which" + base, t)
        if base == "bedroom" and aliases and not any(a in ("masterbedroom", "primarybedroom") for a in aliases):
            # (5:36 PM, answer 3): with no sized master / primary, "the large / big / larger bedroom" is
            # the bigger sized bedroom (guest 12' x 14' + bedroom 10' x 10': the guest). With a master, R2 stands.
            sz = {n: a for n, a in _sized_rooms(t) if a and (n in aliases or n == base)}
            top = max(sz.values()) if sz else 0
            big = [n for n, a in sz.items() if a == top]
            if len(sz) >= 2 and len(big) == 1:
                t = re.sub(r"(?i)\b(?:the\s+)?(?:large(?:r|st)?|big(?:ger|gest)?)(?:['’]s)?\s+bed\s*room\b(?!\s*\d)", f"the {big[0]}", t)
        plain = count[base] > len(aliases)
        every = aliases + ([base] if plain else [])
        listed = " and the ".join(every)
        # "both / all / the bedrooms" = every sized bedroom (review 2026-11-13).
        t = re.sub(rf"(?i)\b(?:both|all|either|any|each|every)\s+(?:of\s+)?(?:the\s+)?(?:two\s+|2\s+)?{re.escape(base)}s?\b"
                   rf"|\bthe\s+(?:two\s+|2\s+)?{re.escape(base)}s\b",
                   f"the {listed}", t)
        if not plain:
            # "the master / primary suite (BR)" with two named bedrooms and no master is the same unknown
            # bedroom as "the master bedroom" (review of 97298c8, item 3: MS).
            if "masterbedroom" not in aliases and "primarybedroom" not in aliases:
                t = re.sub(r"(?i)\b(?:the\s+|my\s+|our\s+)?(?:master|primary)(?:['’]s)?\s+(?:suite|br|bdrm)\b", f"the which{base.replace(' ', '')}", t)
                t = re.sub(r"(?i)\b(?:the|my|our)\s+(?:master|primary)(?:['’]s)?(?=\s*(?:[.,;:!?)\n]|$|\s+(?:and|or|has|have|had|gets?|needs?|is|too|only|also)\b))",
                           f"the which{base.replace(' ', '')}", t)
            # (9:34 PM, B): both sized bedrooms carry names ("main / small", "master /
            # guest") and the scope says just "the bedroom": a HOLD asking which (lvp_ambiguous_room).
            # A qualifier left on it ("the big / large / other bedroom") is the same unknown bedroom.
            t = re.sub(rf"(?i)(?<![a-z])(?:the\s+)?(?:(?:big|bigger|biggest|large|larger|largest|primary|main|master(?:['’]s|s)?|small(?:er|est)?|little|"
                       rf"guest|kids?['’]?s?|other|spare|front|back|"
                       rf"upstairs|downstairs|second|2nd|third|3rd)\s+)?{re.escape(base)}\b(?!\s*\d)", f"the which{base.replace(' ', '')}", t)
    # (9:47 PM, answer 3): with one sized bedroom and no sized master / primary, "the master
    # (suite / bedroom)" is that bedroom (review 2026-11-15, item 13).
    one = [n for n, _a in _sized_rooms(t)]
    if one.count("bedroom") == 1 and not any(n.endswith("bedroom") and n != "bedroom" for n in one):
        # only "master / primary" alone or before a bedroom word: never "the primary kitchen" (rerun 2026-11-15)
        t = re.sub(r"(?i)\b(the|my|our|in|to|for)\s+(?:master|primary)(?:['’]s|s['’]?)?(?:\s+(?:suite|br|bdrm|bed\s*rooms?|bed)\b"
                   r"|(?=\s*(?:[.,;:!?)\n]|$|\s+(?:and|or|has|have|had|gets?|needs?|is|too|only|also)\b)))",
                   lambda m: f"{m.group(1)} bedroom", t)
    # "Install LVP, but not / except the master bedroom." with that bedroom unknown: the cut reads as its own
    # sentence, as "Install LVP. Not in the master bedroom." does (review of 97298c8, item 4).
    t = re.sub(r"(?i)\s*,?\s+(?:but\s+not|not|except(?:\s+for)?|excluding)\s+(?:in\s+)?(the\s+which\w+)\b", r". Not \1", t)
    # "everywhere / throughout / in every room but the master bedroom" (review of 31cb601, item 6)
    t = re.sub(r"(?i)\b(everywhere|anywhere|throughout|all\s+(?:the\s+)?rooms|every\s+room)\s*,?\s+but\s+(?:in\s+)?(the\s+which\w+)\b",
               r"\1. Not \2", t)
    return _strip_room_qualifiers(t)


def _strip_room_qualifiers(text: str) -> str:
    """A qualifier before a sized room is that room ("the main / small / kid's / 2nd bedroom", "the
 bedroom area / side"), unless the qualified name is itself sized ("master bedroom 12' x 14'")."""
    t = text or ""
    names = {n for n, _a in _sized_rooms(t)}
    sized_q = {f"{m.group(1).lower()} {m.group(2).lower()}" for m in _SIZED_QUALIFIED.finditer(t)}
    # (9:34 PM, A) and 2026-11-14 (8:07 AM): with a sized master bedroom and a sized
    # plain bedroom, "main / large(r) / primary / big(ger) bedroom" is the master.
    plain_bedrooms = sum(1 for n, _a in _sized_rooms(t) if n == "bedroom")
    if "masterbedroom" in names and "bedroom" in names:
        t = re.sub(r"(?i)\b(?:main|large(?:r)?|primary|big(?:ger|gest)?|largest)(?:['’]s)?\s+bedroom\b", "masterbedroom", t)
    elif "primarybedroom" in names and "bedroom" in names:
        # A sized primary + bedroom header: the big / large bedroom is the primary (Ed 8:07 + 9:47 answer 4).
        t = re.sub(r"(?i)\b(?:main|large(?:r)?|big(?:ger|gest)?|largest)(?:['’]s)?\s+bedroom\b", "primarybedroom", t)
    elif "master bedroom" in sized_q and plain_bedrooms >= 2:
        t = re.sub(r"(?i)\b(?:main|large(?:r)?|primary|big(?:ger|gest)?|largest)(?:['’]s)?\s+bedroom\b", "master bedroom", t)
    stop = {"and", "or", "nor", "&", "of", "in", "on", "to", "the", "a", "an", "with", "for", "from", "into", "at", "by", "lvp",
            "lvt", "new", "no", "not", "but", "also", "then", "both", "all", "each", "every", "this", "that", "plus", "vinyl",
            "plank", "planks", "flooring", "floors"}
    room_words = re.compile(r"(?i)^(?:kitchens?|bed\s*rooms?|bedrooms?|baths?|bathrooms?|halls?|hallways?|closets?|dens?|offices?|"
                            r"pantry|pantries|foyers?|entry|entryway|basements?|laundry|nooks?|lofts?|studys?|studies|rooms?|"
                            r"sunrooms?|mudrooms?|garage|attic|porch|stairs?|landing)$")
    for n in sorted(names, key=len, reverse=True):
        def _any_qual(m, n=n):
            words = m.group(2).split()
            phrase = re.sub(r"\s+", " ", m.group(2).strip().lower())
            if any(w.lower().strip("'’") in stop or room_words.match(w) or w.lower() in names
                   or re.fullmatch(r"(?i)\d+(?:\.\d+)?|sf|sq|ft|feet|square|sqft", w.strip("'’")) for w in words) \
                    or f"{phrase} {n}" in names or f"{phrase} {n}" in sized_q:
                return m.group(0)
            return "the " if m.group(1).lower() != "the" else "the "
        # Ed B: any words between "the / my / our …" and a sized room are that room ("the son's /
        # nursery / 2nd floor bedroom", "my bedroom") — review 2026-11-13.
        t = re.sub(rf"(?i)\b(the|my|our|his|her|their|your)\s+((?:[a-z0-9]+(?:-[a-z0-9]+)*(?:['’]s|['’])?\s+){{1,3}})(?={re.escape(n)}s?\b)",
                   _any_qual, t)
        # "Jake's bedroom" (a possessive with no "the") and "the bedroom upstairs / on the left" are that
        # room too (review 2026-11-14).
        def _poss(m, n=n):
            q = re.sub(r"['’]s?$", "", m.group(1).lower())
            if f"{q} {n}" in names or f"{q} {n}" in sized_q or f"{m.group(1).lower()} {n}" in sized_q or q in stop:
                return m.group(0)
            return "the "
        t = re.sub(rf"(?i)(?<!\bthe\s)(?<!\bmy\s)(?<!\bour\s)\b([a-z]+['’]s|[a-z]+s['’])\s+(?={re.escape(n)}s?\b)", _poss, t)
        t = re.sub(rf"(?i)\b({re.escape(n)}s?)\s+(?:up-?stairs|down-?stairs|on\s+the\s+(?:left|right|second\s+floor|2nd\s+floor|first\s+floor|"
                   r"main\s+floor|third\s+floor|3rd\s+floor)|(?:in|at)\s+the\s+(?:back|front|rear|basement|top\s+of\s+the\s+stairs)|at\s+the\s+end\s+of\s+the\s+hall)\b", r"\1", t)
        # "bedroom #2 / no. 2 / 2" and "the bedroom (upstairs)" are that room too (review 2026-11-14, seventh pass).
        if not any(re.fullmatch(rf"{re.escape(n)}\s*(?:#|no\.?\s*)?\d", x) for x in names | sized_q):
            t = re.sub(rf"(?i)\b({re.escape(n)})\s*(?:#\s*|no\.\s*|number\s+)\d+\b(?!\s*(?:'|’|ft|feet|x|×|sf|by))", r"\1", t)
        t = re.sub(rf"(?i)\b({re.escape(n)}s?)\s*\(\s*(?:up-?stairs|down-?stairs|front|back|rear|left|right|guest|kids?['’]?s?|"
                   r"(?:1st|2nd|3rd|first|second|third|main)\s+(?:floor|level))\s*\)", r"\1", t)
        # "my / our / your / his / her / their bedroom" is "the bedroom".
        t = re.sub(rf"(?i)\b(?:my|our|his|her|their|your)\s+(?={re.escape(n)}s?\b)", "the ", t)

        def _keep(m, n=n):
            q = re.sub(r"\s+", " ", m.group(0).strip().lower())
            return m.group(0) if (f"{q} {n}" in names or f"{q} {n}" in sized_q) else ""
        t = re.sub(rf"(?i)\b(?:{_ROOM_QUALIFIER})\s+(?={re.escape(n)}s?\b)", _keep, t)
        t = re.sub(rf"(?i)\b({re.escape(n)})\s+(?:area|side|space)\b(?!\s+\d)", r"\1", t)
    return t


_JOINED_ROOM = re.compile(
    r"\b(master|main|small(?:er)?|other|guest|back|front|kids?|spare|upstairs|downstairs|whole|entire|first|second|third|fourth|"
    r"1st|2nd|3rd|4th|primary|large(?:r)?|big(?:ger)?|little|tiny|babys|rear|north|south|east|west|boys|girls|middle|extra|left|right|"
    r"corner|end|upper|lower)(bedroom|bathroom|kitchen|hall|hallway|closet|office|den|livingroom|diningroom|familyroom)\b", re.I)


def lvp_ambiguous_room(job: str) -> dict:
    """{"ask": bool, "cut": bool, "base": str} when the job's LVP text names a plain room that two
 qualified sized rooms share ("the bedroom" beside a sized main and small bedroom), B:
 "ask" when an install names only it, "cut" when a cut / note names it."""
    t = lvp_room_text(raw_job_text(job or ""))
    m = re.search(r"(?i)\bthe\s+which(bedroom|bathroom|kitchen|hall|closet|office|den)\b", t)
    if not m:
        return {}
    base = m.group(1).lower()
    out = {"ask": False, "cut": False, "base": base, "removal_held": False}
    removals = [x for x in re.split(r"[.;\n!?]+", t)
                if re.search(r"(?i)\b(?:remov\w*|tear\s+out|rip\s+out|pull\s+up|demo\w*)\b", x) and re.search(r"(?i)\b(?:lvp|lvt)\b", x)]
    if removals and all(f"which{base}" in x.lower() for x in removals):
        out["removal_held"] = True  # "Remove the LVP in the bedroom." with two named bedrooms: no removal line
    sized = _sized_rooms(t)
    which_only, other_asks, noted = False, False, False
    sents = re.split(r"[.;\n!?]+", t)
    for i, sent in enumerate(sents):
        install = re.search(r"(?i)\b(?:install|lay|put\s+down|put|add|new|remov\w*|tear|rip|pull|lvp|lvt)\b", sent) and re.search(
            r"(?i)\b(?:lvp|lvt|luxury\s+vinyl|vinyl\s+plank)\b|\bit\b", sent)
        if f"which{base}" not in sent.lower():
            if install and not re.search(r"(?i)\b(?:no|not|skip|except|without)\b|\bhas\s|\bhave\s", sent):
                if any(_room_ask_re(n).search(sent) for n, _a in sized) and re.search(r"(?i)\b(?:in|for|on|to|throughout)\b", sent):
                    other_asks = True
                elif noted and not re.search(r"(?i)\b(?:in|for|on|to|throughout)\s+the\b", sent):
                    which_only = True  # "The <which> has old LVP. Tear it out. Install new LVP.": the noted room only
                else:
                    other_asks = True
            continue
        if re.search(r"(?i)\b(?:no|not|skip|except|without|don['’]?t|do\s+not)\b", sent):
            out["cut"] = True
            out["cut_sentence"] = True
        elif re.search(r"(?i)\bhas\s|\bhave\s", sent):
            out["cut"] = True
            noted = True
        elif install:
            others = re.sub(rf"(?i)\bthe\s+which{base}\b", " ", sent)
            if not any(_room_ask_re(n).search(others) for n, _a in sized):
                which_only = True
            else:
                other_asks = True
    # Ed B: held only when every install ask names just the unknown room; asks naming sized rooms still bill
    # beside the HOLD ("Install LVP in the master bedroom. Install LVP in the kitchen.", review 2026-11-15).
    out["ask"] = which_only and not other_asks
    return out


def lvp_room_label(label: str) -> str:
    """A joined room name back as typed ("masterbedroom" → "master bedroom", "Masterbedroom: 168 sf."
 → "Master bedroom: 168 sf.")."""
    return _JOINED_ROOM.sub(lambda m: f"{m.group(1)} {m.group(2)}", label or "") if label else label


def lvp_room_labels_back(rows: Optional[list], keys=("description", "notes", "room")) -> Optional[list]:
    """lvp_room_label on every row's text fields (board and Shop)."""
    if not rows:
        return rows
    out = []
    for r in rows:
        if isinstance(r, dict) and any(isinstance(r.get(k), str) and _JOINED_ROOM.search(r.get(k)) for k in keys):
            r = dict(r)
            for k in keys:
                if isinstance(r.get(k), str):
                    r[k] = lvp_room_label(r[k])
        out.append(r)
    return out


def lvp_reader_text(text: str) -> str:
    return _lvp_reader_text_cached(text or "")


@functools.lru_cache(maxsize=8192)
def _lvp_reader_text_cached(text: str) -> str:
    """The typed job as the LVP room reader reads it: trade synonyms, "needs LVP pulled up" =
 removed, and a qualified LVP word read as LVP ("NuCore LVP", "waterproof LVP" → LVP)."""
    import trade_synonyms as _trade_synonyms
    t = lvp_pulled_as_removed(_trade_synonyms.canonical_trade_words(lvp_demo_only_rewrite(lvp_room_text(text or ""))))
    return re.sub(r"(?i)\b(?:nu[\s-]?core|waterproof|rigid[\s-]core)\s+(lvp|lvt)\b", r"\1", t)


def job_for_model(job: str) -> str:
    text = re.sub(r"\s*\*\*\s*$", "", (job or "").strip())
    # prepare_job rewrites "gut" to "demolition". Keep the gut so the flat still applies.
    gut = bool(re.search(
        r"\bgut(?:ting|ted)?\b|\brip everything\b|to the studs|down to (?:the )?studs|strip to studs",
        text,
        re.I,
    ))
    text = lvp_demo_only_rewrite(text)
    # "Tear it out only, then …" / "Tear it out only and install carpet" (held, item-12 family) read like
    # "Tear it out …"; the job reader would read "demolition only" / "No demo." (review 2026-11-12).
    text = re.sub(r"(?i)\b((?:tear|rip|pull|take)\s+(?:it|them)\s+(?:all\s+)?(?:out|up))(?:\s+only\b|\s*,\s*nothing\s+else\b)", r"\1", text)
    # "The bedroom has old LVP. Get rid of it." is the same work as "… Tear it out." — only right after
    # a condition note; "Install LVP in the kitchen. Get rid of it." is not (review 2026-11-12).
    text = lvp_pulled_as_removed(text)
    text = re.sub(_LVP_NOTE_LEAD + r"get\s+rid\s+of\s+(it|them)\b", r"\1tear \2 out", text)
    try:
        import job_reader as _jr
        prepared = _jr.prepare_job(text)
    except Exception:
        prepared = text
    if gut and not re.search(r"\bgut\b|to the studs", prepared or "", re.I):
        prepared = (prepared or "").rstrip() + "\nGut to studs."
    if prepared != (job or ""):
        # job_for_model is idempotent, so a text it changes is a typed job, never another job's
        # rewrite: drop any stale mapping before recording this job's rewrite (2026-11-12).
        _RAW_FOR_PREPARED.pop(job or "", None)
    _remember_raw(prepared, job or "")
    return prepared


def job_day_count(job: str) -> Optional[float]:
    """Day=4 / 'approx 4 day job' / '4.5 days' — not '3 coats', '2x4', or '2 days supervision'."""
    text = (job or "").lower()
    match = re.search(r"\bday\s*=\s*(\d+(?:\.\d+)?)\b", text)
    if not match:
        match = re.search(
            r"(?:approx(?:imately)?\.?\s+)?(\d+(?:\.\d+)?)\s*-?\s*days?\s+job\b",
            text,
        )
    if not match:
        match = re.search(
            r"(?:approx(?:imately)?\.?\s+)(\d+(?:\.\d+)?)\s*-?\s*days?\b",
            text,
        )
    if not match:
        # bare "N days" only when clearly a whole-job duration, not supervision/PM
        match = re.search(r"\b(\d+(?:\.\d+)?)\s*-?\s*days?\b", text)
        if match:
            span = match.span()
            window = text[span[0]: min(len(text), span[1] + 28)]
            if re.search(
                r"days?\s+(?:of\s+)?(?:supervision|superintendent|\bpm\b|project\s+manager)",
                window,
            ):
                return None
            # bare "N days" without approx/job/Day= is too loose when other trades are scoped
            if re.search(
                r"\blvp\b|\bfloor|rewire|re-?pipe|furnace|demo|siding|paint|cleanout|"
                r"supervision|dust barrier|contingenc",
                text,
            ):
                return None
    if not match:
        return None
    days = float(match.group(1))
    if days <= 0 or days > 30:
        return None
    return days


def day_lump_items(job: str) -> Optional[list]:
    """Retired 2026-09-29: the $N day-rate lump is gone. Named tasks price the job."""
    del job
    return None


def day_rate(rc: dict) -> int:
    return int((rc.get("pricing_rules") or {}).get("target_net_profit_per_day", DAY_RATE_FALLBACK))


def _item_midpoint(item: dict) -> Optional[float]:
    low = item.get("price_low", item.get("price"))
    high = item.get("price_high")
    try:
        if low is not None and high is not None:
            return round((float(low) + float(high)) / 2, 2)
        if low is not None:
            return float(low)
    except (TypeError, ValueError):
        return None
    return None


def _fmt_price(item: dict) -> str:
    name = str(item.get("item", "") or "")
    unit = str(item.get("unit") or "")
    unit_bit = f" / {unit}" if unit else ""
    mid = _item_midpoint(item)
    low = item.get("price_low", item.get("price"))
    high = item.get("price_high")
    try:
        if mid is not None and low is not None and high is not None:
            return "- %s: use ~$%.0f%s (range $%.0f–$%.0f)" % (
                name, float(mid), unit_bit, float(low), float(high)
            )
        if mid is not None:
            return "- %s: use ~$%.0f%s" % (name, float(mid), unit_bit)
    except (TypeError, ValueError):
        pass
    return "- %s" % name


_RATE_KEYWORDS = {
    "plumbing": ["toilet", "vanity", "faucet", "sink", "plumbing", "copper", "pipe", "caulk", "tub", "shower", "drain"],
    "punch_list": ["grab bar", "grab bars", "shower door", "shower enclosure", "towel bar", "towel bars", "medicine cabinet", "light bar", "vanity light", "downspout", "gun safe", "trash", "trash removal", "haul trash", "remove old", "hinge", "punch", "tighten"],
    "doors_trim_baseboard": ["door", "trim", "baseboard", "casing", "cove", "pocket door", "knob", "window"],
    "painting_finishing": ["paint", "stain", "polyurethane", "poly", "fence", "shutter", "primer"],
    "drywall_ceilings": ["drywall", "sheetrock", "spackle", "ceiling", "green board", "tile ceiling"],
    "shelving_cabinets": ["shelf", "shelving", "cabinet", "butcher", "kitchen", "countertop"],
    "electrical": ["electrical", "outlet", "switch", "fan", "light", "exhaust", "mirror", "rec", "receptacle", "can", "recessed"],
    "water_damage_mitigation": ["water damage", "extraction", "dehumidifier", "air mover", "mitigation", "flood", "carpet water"],
    "larger_packages": ["basement", "renovation", "remodel", "package", "whole house", "exterior trim package"],
    "decks_exteriors": ["deck", "railing", "rail", "pvc", "composite", "stair", "pressure treated", "2x6", "lin ft"],
    "flooring": ["floor", "flooring", "lvp", "lvt", "hardwood", "tile", "vinyl", "carpet", "laminate", "tread", "epoxy", "subfloor", "sub flooring", "sub-floor"],
    "framing": [
        "frame", "framing", "stud", "blocking", "solid blocking", "wood blocking", "partition", "insulation", "joist", "sill", "gasket",
        "sister", "lvl", "beam", "handrail", "newel", "blown", "spray foam", "air seal", "weatherize",
    ],
    "Flooring": ["floor", "flooring", "epoxy", "concrete", "subfloor", "sub flooring", "sub-floor"],
    "basement_finish": ["basement", "cellar"],
    "heating": ["boiler", "chimney", "combustion", "hot-water heat", "hydronic"],
    "hvac": [
        "hvac", "furnace", "heat pump", "mini-split", "minisplit", "duct", "ductwork",
        "condenser", "central ac", "air conditioning", "thermostat", "register",
    ],
    "demo": [
        "demo", "demolition", "gut demo", "selective demo", "tear out", "tear-out",
        "remove flooring", "plaster", "lath", "kitchen gut", "bath gut",
    ],
    "exterior": [
        "siding", "gutter", "downspout", "fascia", "soffit", "stucco",
        "foundation waterproof", "dampproof", "housewrap",
    ],
    "soft_costs": [
        "contingency", "supervision", "superintendent", "project manager", "pm day",
        "dust barrier", "zipwall", "temp protection", "porta", "portable toilet", "temp facilities",
    ],
    "masonry": ["masonry", "repoint", "brick", "pier", "step"],
    "roofing": ["roof", "tear-off", "silver", "aluminum coat"],
    "cleanout": ["cleanout", "dumpster", "hoarder", "content manipulation"],
    "full_home_systems": [
        "rewire", "panel", "200a", "roof", "tear-off", "re-pipe", "repipe",
        "stack", "boiler", "chimney", "dumpster", "cleanout", "peco", "pgw",
        "systems", "systems only", "rough mep", "full home",
        "furnace", "heat pump", "hvac",
    ],
}


_JOB_PACKAGE_ITEMS = frozenset({
    "exterior white trim package (house + garage)",
    "porch + shutters + door + stairs (1 coat)",
    "exterior trim + gate + shelving package",
})


def _is_job_package_name(name: str, notes: str = "") -> bool:
    """Mega job packages stay on the card. Generic invent must not select them."""
    low = str(name or "").strip().lower()
    if low in _JOB_PACKAGE_ITEMS:
        return True
    return str(notes or "").strip().lower().startswith("job package")


def _job_names_this_package(job: str, name: str) -> bool:
    """True when the job names that package. A generic trim, porch, or shelf ask does not."""
    job_l = " ".join(str(job or "").lower().split())
    name_l = str(name or "").strip().lower()
    if not job_l or not name_l:
        return False
    if name_l in job_l:
        return True
    if name_l == "exterior white trim package (house + garage)":
        if "white trim package" in job_l:
            return True
        return "house + garage" in job_l or "house and garage" in job_l
    if name_l == "porch + shutters + door + stairs (1 coat)":
        return "shutter" in job_l and "stair" in job_l and "porch" in job_l
    if name_l == "exterior trim + gate + shelving package":
        return "gate" in job_l and "shelv" in job_l
    return False


def _skip_unnamed_job_package(job: str, item: dict) -> bool:
    name = str(item.get("item") or "")
    notes = str(item.get("notes") or "")
    if not _is_job_package_name(name, notes):
        return False
    return not _job_names_this_package(job, name)


def _job_relevance_score(job: str, category: str, item: dict) -> int:
    if not job:
        return 0
    item_name = str(item.get("item", "") or "")
    notes = str(item.get("notes", "") or "")
    # Bath-fan rows share the electrical keyword bucket ("fan", "can", "rec").
    # Keep them out of unrelated prompts so the 42-line window still fits framing.
    if item_name.lower() in {_BATH_NEW_ITEM.lower(), _BATH_REPLACE_ITEM.lower()}:
        if not _text_has_bath_fan(job):
            return 0
    if item_name in ROUGH_IN_FIXTURE_ITEMS and not re.search(r"\brough", job or "", re.I):
        return 0
    if item_name.lower() in {SERVICE_CALL_FIRST_ITEM.lower(), SERVICE_CALL_AFTER_ITEM.lower()}:
        if not job_names_service_call(job):
            return 0
    if item_name.lower() == _BATH_GRILLE_ITEM.lower():
        if not (_text_has_bath_fan(job) or _bath_fan_grille_only(job)):
            return 0
    # Same for the ceiling light fixture row: only when the job names light fixtures.
    if item_name.lower() == "install ceiling light fixture (labor)":
        if not re.search(r"\blight\s+fixtures?\b", job or "", re.I):
            return 0
    if item_name.lower() == "install door knob/lever on existing door (labor)":
        if not re.search(r"\bknobs?\b|\blevers?\b|\blocksets?\b", job or "", re.I):
            return 0
    if _is_job_package_name(item_name, notes) and not _job_names_this_package(job, item_name):
        return 0
    # lines (Ed put them on General + KBB): only when the job names them,
    # so the 42-line window still fits Frame basement wall.
    _n = item_name.lower()
    if _n.startswith(("3-way switch", "3-way dimmer")):
        if not re.search(r"\b(?:3|three)\s*-?\s*way\b", job or "", re.I):
            return 0
    if "20a breaker" in _n:
        if not re.search(r"\b20\s*-?\s*(?:a|amps?)\b", job or "", re.I):
            return 0
    if _n.startswith("furring strips"):
        if not re.search(r"\bfurr", job or "", re.I):
            return 0
    # Permit line (Ed put it on General too): only when the job names a permit.
    if _n.startswith("permit service"):
        if not re.search(r"\bpermit", job or "", re.I):
            return 0
    text = ("%s %s %s" % (category, item_name, notes)).lower()
    job_l = str(job).lower()
    score = 0
    for token in item_name.lower().replace("(", " ").replace(")", " ").split():
        if len(token) >= 4 and token in job_l:
            score += 5
    for kw in _RATE_KEYWORDS.get(category, []):
        if kw in job_l:
            score += 3
            if kw in text:
                score += 2
    for anchor in ("toilet", "vanity", "faucet", "door", "paint", "shelf", "drywall", "deck", "rail", "floor", "window", "kitchen", "basement"):
        if anchor in job_l and anchor in text:
            score += 4
    return score


def build_rate_summary(rc: dict, job: str = "", max_items: int = 42, heading: str | None = None) -> str:
    """Closest card rows for the prompt. 42 keeps Frame basement wall after Tile walls + surround-install joined Flooring."""
    categories = rc.get("categories", {})
    label = str(rc.get("profile_label") or "General")
    mat = " MATERIALS INCLUDED." if shop_materials_included(rc) else ""
    header = [
        heading
        or f"LABOR RATE CARD ({label}, Philadelphia).{mat} Day-rate target ~${day_rate(rc)} net.",
        "Use the CLOSEST matching line. Prefer the midpoint price.",
        "Stay inside the printed range unless the job is clearly harder or easier.",
        "Standalone installs use install lines — NOT full packages — unless customer asked for a package.",
        "Rows:",
    ]
    scored = []
    for cat, items in categories.items():
        for item in items:
            scored.append((_job_relevance_score(job, cat, item), cat, item))
    scored.sort(key=lambda x: (-x[0], x[1], x[2].get("item", "")))
    lines: list[str] = []
    seen: set[str] = set()
    must_include = (
        "toilet set",
        "install toilet",
        "install single vanity",
        "install double-sink",
        "install sink faucet",
        "replace sink faucet",
        "install tub/shower faucet",
        "replace tub/shower faucet",
    )
    for _, _cat, item in scored:
        if _kbb_only_skip(item, rc):
            continue
        if _skip_unnamed_job_package(job, item):
            continue
        name_l = item.get("item", "").lower()
        if name_l == "faucet" or any(marker in name_l for marker in must_include):
            line = _fmt_price(item)
            if line not in seen:
                lines.append(line)
                seen.add(line)
    names_covers = bool(cover_asks(job))
    from job_counts import lvp_named_for_removal as _lvp_removal_named
    names_lvp_removal = _lvp_removal_named(job or "")
    for score, _cat, item in scored:
        if _kbb_only_skip(item, rc):
            continue
        if _skip_unnamed_job_package(job, item):
            continue
        # Cover plate lines only when the job names covers / plates (2026-11-11): they would
        # otherwise crowd framing lines out of the 42-row prompt.
        if not names_covers and str(item.get("item") or "") in (COVER_STANDARD_ITEM, COVER_ATYPICAL_ITEM):
            continue
        # Same for the LVP removal line: only when the job names LVP removal (2026-11-11).
        if str(item.get("item") or "") == LVP_REMOVAL_ITEM and not names_lvp_removal:
            continue
        # Ed's coating lines (Dec 1 2026) are added by code (_painted_floor_surface_holds), and only for a job that names a
        # deck, patio or garage: they never crowd other rows out of the prompt.
        if str(item.get("item") or "") in _paint_mat.COATING_LINES and not re.search(r"(?i)\b(?:decks?|patios?|garages?)\b", job or ""):
            continue
        line = _fmt_price(item)
        if line in seen:
            continue
        if job and score == 0 and len(lines) >= 18:
            continue
        item_name = str(item.get("item") or "").lower()
        if job and not _paint_is_standalone(job) and re.search(
            r"paint bathroom|paint room|10['’]?\s*x\s*12|10x12|bathroom refresh",
            item_name,
        ):
            continue
        lines.append(line)
        seen.add(line)
        if len(lines) >= max_items:
            break
    return "\n".join(header + lines)


def _openai_chat(
    base_url: str,
    model_name: str,
    messages: list,
    api_key: str = "ods",
    temperature: float = 0.05,
    seed: int | None = None,
) -> str:
    url = base_url.rstrip("/") + "/chat/completions"
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"}
    payload = {
        "model": model_name,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": 4096,
    }
    if seed is not None:
        payload["seed"] = int(seed)
    # Lab: stream tokens into jobs/qwen_live.log so digs can tail mid-run.
    if _lab_qwen_trace_on():
        payload["stream"] = True
        resp = _SESSION.post(
            url, headers=headers, json=payload, timeout=180, stream=True
        )
        if resp.status_code != 200:
            # fall back to non-stream so a stream-incapable proxy still works
            body = resp.text[:400]
            resp.close()
            payload.pop("stream", None)
            resp2 = _SESSION.post(url, headers=headers, json=payload, timeout=180)
            if resp2.status_code != 200:
                raise RuntimeError(f"API error {resp2.status_code} at {url}: {resp2.text[:400]}")
            text = resp2.json()["choices"][0]["message"]["content"].strip()
            _lab_stream_append(text + "\n")
            return text
        parts: list[str] = []
        try:
            for raw_line in resp.iter_lines(decode_unicode=True):
                if not raw_line:
                    continue
                line = raw_line.strip() if isinstance(raw_line, str) else raw_line.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    chunk = json.loads(data)
                except json.JSONDecodeError:
                    continue
                delta = (
                    ((chunk.get("choices") or [{}])[0].get("delta") or {}).get("content")
                    or ((chunk.get("choices") or [{}])[0].get("message") or {}).get("content")
                    or ""
                )
                if delta:
                    parts.append(delta)
                    _lab_stream_append(delta)
        finally:
            resp.close()
        _lab_stream_append("\n")
        return "".join(parts).strip()

    resp = _SESSION.post(url, headers=headers, json=payload, timeout=180)
    if resp.status_code != 200:
        raise RuntimeError(f"API error {resp.status_code} at {url}: {resp.text[:400]}")
    return resp.json()["choices"][0]["message"]["content"].strip()


def call_model(
    system: str,
    user: str,
    model_name: str,
    temperature: float = 0.05,
    *,
    seed: int | None = None,
) -> str:
    """Estimator default temperature 0.05, no seed. Books may pass temperature=0.0, seed=42."""
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
    if model_name.startswith("grok"):
        api_key = os.environ.get("XAI_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("XAI_API_KEY is not set.")
        return _openai_chat(
            "https://api.x.ai/v1",
            model_name,
            messages,
            api_key=api_key,
            temperature=temperature,
            seed=seed,
        )

    errors = []
    for base in (
        os.environ.get("ODS_LLM_URL", "http://127.0.0.1:11434/v1"),
        "http://127.0.0.1:4000/v1",
    ):
        try:
            #wake local Qwen first (no-op unless on-demand is on and:11434 is not answering).
            #stamp last-used before, during (every KEEPALIVE_SECONDS) and after the call.
            return qwen_ensure.call_with_ensure(
                base, _openai_chat, base, model_name, messages, temperature=temperature, seed=seed
            )
        except Exception as exc:
            errors.append(f"{base}: {exc}")

    try:
        import ollama

        options = {"temperature": temperature, "top_p": 0.75, "repeat_penalty": 1.15}
        if seed is not None:
            options["seed"] = int(seed)
        resp = ollama.chat(
            model=model_name,
            messages=messages,
            options=options,
        )
        return resp["message"]["content"].strip()
    except Exception as exc:
        errors.append(f"ollama: {exc}")

    raise RuntimeError("Could not reach a local LLM.\n" + "\n".join(errors))


def _strip_think_blocks(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<thinking>.*?</thinking>", "", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<reasoning>.*?</reasoning>", "", text, flags=re.DOTALL | re.IGNORECASE)
    return text.strip()


def _extract_json_array(text: str) -> Optional[str]:
    start = text.find("[")
    if start < 0:
        return None
    depth = 0
    in_str = False
    esc = False
    for i, ch in enumerate(text[start:], start):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    snippet = text[start:]
    last = snippet.rfind("}")
    if last > 0:
        return snippet[: last + 1].rstrip().rstrip(",") + "]"
    return None


def _save_last_raw(raw: str) -> None:
    try:
        jobs = _qwen_jobs_dir()
        text = raw or ""
        # Always keep a short pointer file for bad-JSON digs.
        (jobs / "last_model_raw.txt").write_text(text[:8000], encoding="utf-8")
        if _lab_qwen_trace_on():
            # Full pre-strip raw (includes <think> if the model emitted it).
            (jobs / "last_model_raw_full.txt").write_text(text, encoding="utf-8")
            slice_name = re.sub(r"[^a-z0-9._-]+", "_", (_QWEN_TRACE_CTX.get("slice") or "unknown").lower())
            pass_label = re.sub(r"[^a-z0-9._-]+", "_", (_QWEN_TRACE_CTX.get("pass") or "").lower())
            stamp = datetime.now().strftime("%H%M%S")
            name = f"last_model_raw_{pass_label + '_' if pass_label else ''}{slice_name}_{stamp}.txt"
            (jobs / name).write_text(text, encoding="utf-8")
    except OSError:
        pass


def clean_and_parse(raw: Optional[str]):
    if not raw:
        return None
    text = _strip_think_blocks(raw.strip())
    if "```" in text:
        for part in text.split("```"):
            part = part.replace("json", "", 1).strip()
            if "[" in part:
                text = part
                break
    text = re.sub(r"//[^\n]*", "", text)
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
    text = re.sub(r'"total"\s*:\s*\([^)]+\)', '"total": 0', text)
    text = re.sub(r'"total"\s*:\s*[^=,\n}\]]+=.+?(?=,|\n|})', '"total": 0', text)
    text = re.sub(r"\$(\d)", r"\1", text)
    text = re.sub(r",\s*([}\]])", r"\1", text)
    extracted = _extract_json_array(text)
    if extracted:
        text = extracted
    try:
        data = json.loads(text.strip())
    except json.JSONDecodeError:
        return None
    if not isinstance(data, list):
        return None
    cleaned = []
    for item in data:
        if not isinstance(item, dict):
            continue
        desc = str(item.get("description", "")).strip()
        if not desc:
            continue
        desc_l = desc.lower()
        if any(bad in desc_l for bad in (
            "expense", "profit", "overhead", "day rate", "net profit",
            "subtotal", "grand total", "tax", "discount", "misc",
            "total labor", "labor estimate",
        )):
            continue
        if re.match(r"^totals?\b", desc_l):
            continue
        try:
            total = float(item.get("total", 0) or 0)
            unit_price = float(item.get("unit_price", 0) or 0)
        except (TypeError, ValueError):
            continue
        if not (0 < total <= 30000):
            continue
        cleaned.append({
            "description": desc,
            "quantity": item.get("quantity"),
            "unit": item.get("unit") or "",
            "unit_price": round(unit_price, 2),
            "total": round(total, 2),
            "notes": str(item.get("notes", "") or ""),
        })
    return cleaned or None


# (3:29 PM ET): "Full home bills the $N per lf countertop line too." The Full home card keeps
# its own countertop row (marked kbb_only); on Full home that one row is used at the Full home card's own price.
_FULL_HOME_KBB_ROWS = frozenset({"install countertop (labor)"})


def _kbb_only_skip(item: dict, rc: Optional[dict]) -> bool:
    """A KBB-only card row is skipped off the KBB card, except the rows Ed opened on Full home."""
    if not item.get("kbb_only"):
        return False
    profile = str((rc or {}).get("profile") or "")
    if profile == "kitchen_bath_basement":
        return False
    if profile == "full_home" and str(item.get("item") or "").strip().lower() in _FULL_HOME_KBB_ROWS:
        return False
    return True


def _card_find(rc: Optional[dict], *needles: str) -> Optional[dict]:
    if not rc:
        return None
    needles_l = [n.lower() for n in needles]
    wants_removal = any("remov" in n for n in needles_l)
    for items in (rc.get("categories") or {}).values():
        for item in items:
            name = str(item.get("item") or "").lower()
            # The LVP removal line never answers an install lookup ("lvp"; ). Other
            # existing "Remove …" lines keep their old lookup behavior.
            if name == "remove lvp / lvt flooring (labor)" and not wants_removal:
                continue
            if all(n in name for n in needles_l):
                looking_for_package = any("package" in n or "32x35" in n or "living area" in n for n in needles_l)
                if not looking_for_package and any(s in name for s in ("package", "32x35", "living area")):
                    continue
                if _kbb_only_skip(item, rc):
                    continue
                return item
    return None


def _card_find_exact(rc: Optional[dict], item_name: str) -> Optional[dict]:
    """Card row whose item equals item_name. Bare sink/faucet needles collide."""
    if not rc:
        return None
    want = str(item_name or "").strip().lower()
    if not want:
        return None
    for items in (rc.get("categories") or {}).values():
        for item in items:
            if str(item.get("item") or "").strip().lower() == want:
                return item
    return None


def _mid_price(item: dict) -> float:
    return round((float(item["price_low"]) + float(item["price_high"])) / 2, 2)


def _test_paths_word(text: str) -> bool:
    """TEST as a whole first word (test_paths.is_test_word, )."""
    from test_paths import is_test_word

    return is_test_word(text)


def _hold_rows(reason: str, notes: str = "") -> list[dict]:
    return [{
        "description": f"HOLD — {reason}",
        "quantity": 1,
        "unit": "ls",
        "unit_price": 0.0,
        "total": 0.0,
        "notes": notes,
    }]


def _is_hold_items(items: Optional[list]) -> bool:
    return any(str((row or {}).get("description") or "").startswith("HOLD —") for row in (items or []))


def _is_hold_only_board(items: Optional[list]) -> bool:
    """True when every row is a HOLD (wrong profile / missing size alone)."""
    rows = list(items or [])
    return bool(rows) and all(
        str((row or {}).get("description") or "").startswith("HOLD —") for row in rows
    )


def _is_water_job(job: str) -> bool:
    text = (job or "").lower()
    return bool(re.search(
        r"water damage|flood(?:ed|ing)?|extract(?:ion)?|air movers?|dehumid|"
        r"mitigation|dry[\s-]?out|content manip|carpet (?:water|extract)|"
        r"emergency service",
        text,
    ))


#regular service call. $N firm first hour, $N firm each hour after.
# Ed's later target is $N first hour / $N each hour after: not coded, change the card lines
# when he sets it. Emergency is separate and never these lines (card "Emergency service call";
# Ed's emergency rates: daytime $N to show up then $N/hr, off-hours $N then $N/hr).
# The first hour is also the minimum: itemized labor under it bills the service call instead of
# the small lines. Shop materials are not touched here.
SERVICE_CALL_FIRST_ITEM = "Service call — first hour (labor)"
SERVICE_CALL_AFTER_ITEM = "Service call — each hour after (labor)"
_SERVICE_CALL_RE = re.compile(r"\bservice[\s-]+(?:call|visit|trip)s?\b", re.I)
_SERVICE_CALL_EMERGENCY_RE = re.compile(
    r"\bemergenc(?:y|ies)\b|\burgent\b|\bafter[\s-]?hours?\b|\boff[\s-]?hours?\b|"
    r"\b(?:middle\s+of\s+the\s+)?night\b|\bburst\b|\bflood(?:ed|ing)?\b",
    re.I,
)
_SERVICE_HOUR_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "an": 1, "a": 1,
}
_SERVICE_HOURS_RE = re.compile(
    r"\b(\d+(?:\.\d+)?|one|two|three|four|five|six|seven|eight|nine|ten|an|a)\s*[-\s]?\s*"
    r"(?:hours?|hrs?)\b",
    re.I,
)


def service_call_is_emergency(job: str) -> bool:
    """Emergency / after-hours / water-damage wording. Those use the emergency line."""
    return bool(_SERVICE_CALL_EMERGENCY_RE.search(job or "")) or _is_water_job(job)


def job_names_service_call(job: str) -> bool:
    """A regular (not emergency) service call is named in the scope."""
    return bool(_SERVICE_CALL_RE.search(job or "")) and not service_call_is_emergency(job)


_SERVICE_HOURS_NONLABOR_AFTER = re.compile(
    r"^\s*(?:(?:advance|prior)\s+)?(?:notice|warning|heads[\s-]?up)\b|"
    r"^\s*(?:fire[\s-]*(?:rat(?:ed|ing)|wall|separation|barrier|door)|"
    r"dry(?:ing)?(?:\s+time)?|cur(?:e|ing)(?:\s+time)?|set(?:\s+time)?|"
    r"timer|delay|window|turnaround|lead\s+time|warranty|battery|backup|response|"
    r"prior|before|after|a\s+day|per\s+day|in\s+advance|ahead|"
    r"to\s+(?:dry|cure|set|sit|cool|harden))\b",
    re.I,
)
_SERVICE_HOURS_NONLABOR_BEFORE = re.compile(
    r"(?:\b(?:give|provide|require[sd]?|need[sd]?|at\s+least|minimum(?:\s+of)?)\s+"
    r"(?:(?:the|a)\s+)?(?:(?:tenant|owner|homeowner|resident|customer|client|landlord|management|hoa|building)\s+)?|"
    r"\b(?:within|every|wait(?:ing)?(?:\s+at\s+least)?|"
    r"let\s+(?:it\s+)?(?:dry|cure|set|sit)(?:\s+for)?|"
    r"dry(?:ing)?\s+for|cur(?:e|ing)\s+for|rated(?:\s+for)?)\s+)$",
    re.I,
)


def service_call_hours(job: str) -> Optional[float]:
    """Hours the scope names (e.g. "3 hours", "two hrs"). None when no time is named."""
    text = job or ""
    for match in _SERVICE_HOURS_RE.finditer(text):
        before = text[: match.start()]
        after = text[match.end() :]
        if _SERVICE_HOURS_NONLABOR_AFTER.search(after) or _SERVICE_HOURS_NONLABOR_BEFORE.search(before):
            continue
        word = match.group(1).lower()
        try:
            hours = float(word)
        except ValueError:
            hours = float(_SERVICE_HOUR_WORDS.get(word, 0))
        if hours > 0:
            return hours
    return None


def _is_service_call_row(row: dict) -> bool:
    desc = str((row or {}).get("description") or "").strip().lower()
    return desc in {SERVICE_CALL_FIRST_ITEM.lower(), SERVICE_CALL_AFTER_ITEM.lower()}


def service_call_rows(job: str, rc: Optional[dict]) -> list[dict]:
    """First hour, plus each hour after only when the scope names the time. without the card line."""
    first = _card_find_exact(rc, SERVICE_CALL_FIRST_ITEM)
    if not first or not _card_has_real_band(first):
        return []
    rows = [_line(first, 1)]
    hours = service_call_hours(job)
    if hours and hours > 1:
        after = _card_find_exact(rc, SERVICE_CALL_AFTER_ITEM)
        if after and _card_has_real_band(after):
            rows.append(_line(after, round(hours - 1, 2)))
    return rows


def shop_materials_subtotal(job: str) -> float:
    """Shop "Materials (priced)" for this scope, the same takeoff the desk shows (pre-tax).: the $N minimum tests the whole board, materials included. The labor board alone
 does not carry the Shop pack, so read it here. 0.0 when the takeoff cannot run.
 """
    try:
        import takeoff_engine as _te

        got = _te.run_takeoff(job or "")
        return round(float((got or {}).get("materials_subtotal") or 0), 2)
    except Exception:
        return 0.0


def apply_service_call_minimum(
    job: str,
    items: Optional[list],
    rc: Optional[dict],
    *,
    materials_total: Optional[float] = None,
) -> list:
    """Regular service call lines.

 - HOLD boards and emergency / water wording are left alone.
 - A named service call bills the service call lines. Other itemized labor under the first
 hour is covered by it (not billed on top). With $N or more of other itemized labor the
 job stays itemized and no service call line is added (the visit is covered).
 - Unnamed: the whole board (itemized labor plus the Shop materials, pre-tax) over $N and
 under the first hour bills the service call instead; Shop stays as it is.: "add a
 plug" ($N labor + $N Shop) is over $N and stays itemized.
 ``materials_total`` is the Shop subtotal when the caller already has it; otherwise the
 takeoff is read here (only for a board that could lift).
 - $N / nothing to bill stays empty (the calm note). A card without the line changes nothing.
 """
    rows = list(items or [])
    if _is_hold_items(rows) or service_call_is_emergency(job):
        return rows
    # cover lines ride on top. A cover-only job is the service call plus the covers;
    # inside a bigger scope the covers add no service call (the rest of the board decides).
    covers = [row for row in rows if _is_cover_row(row)]
    if covers:
        rest = [row for row in rows if not _is_cover_row(row)]
        if not any(float((row or {}).get("total") or 0) > 0 for row in rest) and not _is_hold_items(rest):
            return service_call_rows(job, rc) + [row for row in rest if not _is_service_call_row(row)] + covers
        return apply_service_call_minimum(job, rest, rc, materials_total=materials_total) + covers
    first = _card_find_exact(rc, SERVICE_CALL_FIRST_ITEM)
    if not first or not _card_has_real_band(first):
        return rows
    minimum = _mid_price(first)
    other = [row for row in rows if not _is_service_call_row(row)]
    other_total = round(sum(float((row or {}).get("total") or 0) for row in other), 2)
    if job_names_service_call(job):
        call = service_call_rows(job, rc)
        # $N+ of other itemized labor already covers the visit.
        return call if other_total < minimum else other
    # (8:38 PM ET): baseboard / casing paint as the only work bills the service call in place of its
    # per-lf labor when that labor is under the first hour. Paint & supplies stays its own row.
    trim_labor = [r for r in other if float((r or {}).get("total") or 0) > 0
                  and not re.match(r"paint\s*(?:&|and)?\s*supplies", _desc_l(r))]
    # The text paints only the pieces: "Paint walls, ceiling, and 80 lf of trim" is not a lone trim job.
    # (2:16 PM ET): a lone door-frame or window paint job under $N of labor is the service call too.
    _trim_paint_rows = {"paint base / casing (labor)", "paint door casing / jamb (labor)", "paint window sash / trim (labor)"}
    if trim_labor and all(_desc_l(r) in _trim_paint_rows for r in trim_labor) and round(
            sum(float(r.get("total") or 0) for r in trim_labor), 2) < minimum and _paint_mat.paints_only_pieces(job or ""):
        call = service_call_rows(job, rc)
        if call:
            return call + [r for r in other if r not in trim_labor]
    # (11:47 AM ET): "Approved: supply lines $N each; a lone supply-line job folds into the $N service
    # call." 1-2 lines at one fixture with no other work is the service call (2 sink lines are $N of labor, not under it).
    import approved_lines as _al_supply

    lone = [r for r in other if float((r or {}).get("total") or 0) > 0]
    if lone and all(_desc_l(r) == _al_supply.SUPPLY_LINE.lower() for r in lone) and _al_supply.supply_lines_at_one_fixture(
            raw_job_text(job or "")):
        call = service_call_rows(job, rc)
        if call:
            return call + [r for r in other if r not in lone]
    if 0 < other_total < minimum:
        # Ed ("service call plus material"): a lone electrical job compares LABOR only;
        # its Shop (e.g. the $N breaker allowance) bills on top. Scoped to lines so 
        # ("add a plug": labor + Shop over $N stays itemized) and other small jobs do not move.
        if _all_ed17_electrical_rows(other):
            return service_call_rows(job, rc)
        # (10:58 PM ET): cabinet hardware has its own $N hardware-only minimum, not the service call.
        if other and all(_is_cabinet_line_row(r) for r in other if float((r or {}).get("total") or 0) > 0):
            return rows
        # (5:39 PM ET): a lone mirror or threshold is the service call, whatever Shop lists beside it.
        import approved_lines as _al

        priced = [r for r in other if float((r or {}).get("total") or 0) > 0]
        # Ed 6:49 PM ET: a lone "Remove the toilet" too.
        if priced and all(_desc_l(r) in {_al.MIRROR.lower(), _al.THRESHOLD.lower(), "bath demo — toilet (labor)"} for r in priced):
            return service_call_rows(job, rc) + [r for r in other if r not in priced]
        shop = shop_materials_subtotal(job) if materials_total is None else float(materials_total or 0)
        if round(other_total + shop, 2) < minimum:
            return service_call_rows(job, rc)
    return rows


ED17_SERVICE_LABOR_ONLY_PREFIXES = (
    "new 20a breaker + circuit",
    "replace 20a breaker only",
    "3-way switch",
    "3-way dimmer",
)


def _all_ed17_electrical_rows(rows: list) -> bool:
    """True when every non-service row is an electrical labor line (Ed )."""
    descs = [str((r or {}).get("description") or "").strip().lower() for r in rows]
    return bool(descs) and all(d.startswith(ED17_SERVICE_LABOR_ONLY_PREFIXES) for d in descs)


def _is_paint_work_job(job: str) -> bool:
    """Any paint / prime / spackle / drywall-finish work — locations do not matter."""
    return bool(re.search(
        r"\bpaint|\bprime\b|\bspackle|\bskim|\bpatch(?:es|ing)?\b|\bcaulk",
        job or "",
        re.I,
    ))


def _is_paint_spackle_job(job: str) -> bool:
    """Paint/spackle work that is not another trade's primary package."""
    if not _is_paint_work_job(job):
        return False
    if _is_water_job(job) or _is_area_reno(job) or _is_kitchen_menu_job(job):
        return False
    if _is_exterior_primary(job):
        return False
    return True


def _job_asks_lvp(job: str) -> bool:
    """True only for a real LVP/flooring ask — not 'no LVP' bans or 'main floor'."""
    return _scope.parse_scope_flags(job or "").wants_lvp


def _is_exterior_primary(job: str) -> bool:
    text = (job or "").lower()
    if not re.search(r"\b(deck|fence|porch)\b", text):
        return False
    if re.search(r"\b(interior|ceilings?|walls?\s+\d+\s+coats?)\b", text):
        return False
    return True


# Between the verb and the trade word: only quantity / unit / modifier tokens (blocker 1, 2026-11-11):
# numbers, sf / lf / ft / in, "of", a / an, R-values, 2x4s, GFCI / LED / new / IC-rated. Any other
# word ("a coat of paint over the insulation", "new trim around the LVP", "a fresh coat near the
# outlets") breaks the ask. The fill never crosses a clause.
_TRADE_TOKEN = (
    r"(?:\d+(?:[.,]\d+)?|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
    r"a|an|the|of|out|new|more|additional|extra|dedicated|duplex|gfcis?|gfis?|led|slim|usb|"
    r"tamper[-\s]?resistant|tr|waterproof|weather[-\s]?proof|ic[-\s]?rated|canless|"
    r"\d+\s*-?\s*(?:amps?|a)\b|\d+(?:\.\d+)?\s*-?\s*(?:inch(?:es)?|in\.?|\")|"
    r"fiberglass|mineral\s+wool|rock\s*wool|spray[-\s]?foam|foam|kraft|faced|unfaced|"
    r"mdf|primed|pine|poplar|oak|"
    r"r[-\s]?\d{1,2}|\d*x\d+s?|sf|sq\.?\s*ft\.?|square\s+f(?:ee|oo)t|"
    r"lf|l\.f\.|lin(?:ear)?\.?\s*(?:ft|feet|foot)|ft\.?|feet|foot)"
)
_TRADE_FILL = rf"(?:\s+{_TRADE_TOKEN}\b\.?){{0,6}}\s+"
_NOT_COVERS = r"(?!\s+(?:(?:outlets?|recept[ia]cles?)\s+)?(?:covers?|plates?|cover\s+plates?))"
# "Frame" as the verb: it starts a clause (or follows "and" / "then" / a size mark). "Paint the
# frame and the walls" and "the mirror frame" are a frame being painted.
_FRAME_VERB = (
    r"(?:^|(?<=[.;:,\n'\"])\s*|\b(?:and|then|also|to|please|will|we'll|we\s+will|need\s+to|needs\s+to)\s+)frame"
)
_NON_PAINT_TRADE_ASK = re.compile(
    rf"{_FRAME_VERB}{_TRADE_FILL}(?:the\s+)?(?:walls?|partitions?|closets?|soffits?)\b|"
    rf"\b(?:install|new|build|add)(?:\s+{_TRADE_TOKEN}\b\.?)*\s+(?:wall\s+)?framing\b|"
    r"\bfur\b|\bfurr(?:ing|ed)?\s+(?:out\s+)?(?:the\s+)?(?:\w+\s+)?(?:walls?|ceilings?|rafters?|joists?)\b|"
    rf"\binsulate\b|\b(?:install|add|new|blow(?:\s+in)?|put\s+in){_TRADE_FILL}(?:insulation|batts?)\b|"
    rf"\b(?:install|lay|new|put\s+(?:in|down)){_TRADE_FILL}(?:lvp|lvt|laminate)\b|"
    # LVP removal is trade work on Full home, same as an install.
    r"\b(?:remov(?:e|ing)|tear(?:ing)?\s+(?:out|up)|demo(?:lish|lition)?(?:\s+of)?|rip(?:ping)?\s+(?:out|up)|"
    r"pull(?:ing)?\s+(?:out|up))"
    rf"(?:\s+(?:{_TRADE_TOKEN}|old|existing)\b\.?)*\s+(?:lvp|lvt|laminate)\b|"
    rf"\b\d+(?:\s+{_TRADE_TOKEN})*\s+(?:outlets?|recept[ia]cles?|gfcis?|gfis?|recessed\s+(?:lights?|cans?))\b{_NOT_COVERS}|"
    rf"\b(?:install|add|new|run|put\s+in){_TRADE_FILL}"
    rf"(?:outlets?|recept[ia]cles?|gfcis?|gfis?|recessed\s+(?:lights?|cans?)|(?:wafer|can|pot)\s+lights?)\b{_NOT_COVERS}|"
    r"\b(?:run|add|install|new|pull)\b[^.;\n]{0,24}\b(?:circuits?|breaker\s+lines?)\b|"
    # A baseboard install with a stated length is carpentry; unsized "install baseboards" still holds.
    rf"\binstall(?:\s+{_TRADE_TOKEN}\b\.?)*?\s+\d+(?:\.\d+)?\s*(?:lf|l\.f\.|lin(?:ear)?\.?\s*(?:ft|feet)|ft|feet)\b\.?"
    rf"(?:\s+{_TRADE_TOKEN}\b\.?)*\s+(?:base\s*boards?|baseboards?)\b|"
    r"\binstall\s+(?:new\s+)?baseboards?\s+\d+(?:\.\d+)?\s*(?:lf|lin(?:ear)?\.?\s*(?:ft|feet)|ft|feet)\b",
    re.I | re.M,
)


def _names_non_paint_trade_work(job: str) -> bool:
    """Framing, furring, insulation, flooring, or new electric asked in the job: not paint-only.

 Ed's 76 lf basement (2026-11-11): "Frame walls … Install LVP … Paint walls" on the Full home
 card came back $N behind the paint-only HOLD because the text never says "finish".
 A bath job keeps the Full home HOLD (test_vanity_sink_destack: a bath is not a full-home job).
 Installing baseboard is not enough on its own ("Install baseboards and paint walls" holds).
 """
    if re.search(r"\bbath(?:room)?s?\b|\bshower\b|\btub\b|\btoilets?\b|\bvanit(?:y|ies)\b", job or "", re.I):
        return False
    return bool(_NON_PAINT_TRADE_ASK.search(_full_home_gate_text(job)))


_GATE_NUMBER_WORDS = {
    "one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7",
    "eight": "8", "nine": "9", "ten": "10", "eleven": "11", "twelve": "12",
}


def _full_home_gate_text(job: str) -> str:
    """One code-only text for the Full home paint-only gate (pricing and the sheet note).

 The pricing gate reads job_for_model text and the note reads the typed text; both go through
 this so they agree (2026-11-11). Trade synonyms, cover plates stripped ("Replace 6 GFCI outlet
 covers"), number words as digits ("Add three outlets"), "baseboard, 48 lf" as "baseboard 48 lf".
 No Qwen call.
 """
    import trade_synonyms as _trade_synonyms

    text = _trade_synonyms.canonical_trade_words(job or "")
    text = strip_outlet_cover_text(text)
    # Devices named only where paint / patch work happens are not trade work ("Paint the walls and
    # the 2 outlets"; 2026-11-11).
    text = _strip_incidental_device_text(text)
    text = re.sub(
        r"\b(" + "|".join(_GATE_NUMBER_WORDS) + r")\b",
        lambda m: _GATE_NUMBER_WORDS[m.group(1).lower()],
        text,
        flags=re.I,
    )
    return re.sub(r"\b(baseboards?)\s*,\s*(?=\d)", r"\1 ", text, flags=re.I)


def _full_home_paint_only_candidate(job: str) -> bool:
    """Paint / spackle words with no systems word: the Full home paint-only HOLD, before trade work."""
    if _whole_house_paint_only(job):
        return False  # Full home has always priced a whole-house paint job (golden $N)
    return _is_paint_spackle_job(job) and not re.search(
        r"rewire|roof|boiler|re-?pipe|systems?|rough\s*mep|mep\s+only|dumpster|cleanout", job or "", re.I
    )


_FULL_HOME_TILE_WORK = re.compile(
    r"\b(?:tile|tiles|tiling|tiled)\b[^.;\n]{0,40}?\b(?:backsplash|floors?|walls?|shower|surround)\b|"
    r"\b(?:backsplash|floor|wall|shower|surround)\s+tiles?\b|\bbacksplash\b",
    re.I,
)


def _profile_scope_hold(job: str, rc: Optional[dict]) -> Optional[list]:
    """No profile HOLD is left. Full home is merged into General, so nothing "belongs on"
 another card: the Full home HOLDs ("Interior paint-only belongs on General", 's "Basement / multi-trade work
 belongs on General", "Water extraction / dry-out belongs on General") are gone, and every job prices on General.
 Kept as a function because the pricing steps still ask it."""
    del job, rc
    return None


FULL_HOME_GENERAL_HOLD_NOTE = (
    "Basement / multi-trade work belongs on General (Full home is full scope on 2 or more "
    "floors, including the basement)."
)

# Non-paint trades named as work (Ed, ). Patch / spackle words stay paint work.
_NON_PAINT_TRADE_RES = (
    ("framing", r"\bfram(?:e|es|ed|ing)\b"),
    ("sheetrock", r"\b(?:hang|install|new)\s+(?:\w+\s+){0,2}(?:sheet\s?rock|drywall)\b|"
                  r"\bsheet\s?rock\s+(?:the\s+)?(?:walls?|ceilings?)\b|\bhang\s+and\s+tape\b"),
    ("insulation", r"\binsulat(?:e|ion|ing)\b"),
    ("flooring", r"\b(?:lvp|lvt|laminate|hardwood|carpet)\b|\b(?:install|new)\s+(?:\w+\s+)?floor(?:ing|s)?\b|\bfloor\s+tile\b"),
    ("tile", r"\btile\b"),
    ("electric", r"\b(?:outlets?|receptacles?|circuits?|breakers?|recessed|wiring|20[\s-]?amp|switch(?:es)?)\b(?!\s*(?:plates?|covers?))"),
    ("plumbing", r"\b(?:plumbing|toilet|vanity|shower|tub|sink|faucet)\b"),
    ("carpentry", r"\binstall\s+(?:the\s+)?(?:new\s+)?(?:baseboards?|trim|doors?|casing)\b|\bcabinets?\b"),
)
_OTHER_FLOOR_RE = (
    r"\b(?:first|1st|second|2nd|third|3rd|main|ground|upper)\s+(?:floor|level|story)\b|"
    r"\bupstairs\b|\b(?:two|2|three|3)\s+(?:floors|stories|levels)\b"
)


def _non_paint_trades(job: str) -> set[str]:
    text = _scope.strip_negated_finish_phrases(job or "")
    return {name for name, rx in _NON_PAINT_TRADE_RES if re.search(rx, text, re.I)}


def _is_full_scope_multi_floor_with_basement(job: str, trades: Optional[set] = None) -> bool:
    """Ed: full scope (2+ non-paint trades) on the basement plus another floor."""
    text = job or ""
    trades = _non_paint_trades(text) if trades is None else trades
    return (
        len(trades) >= 2
        and bool(re.search(r"\bbasement\b", text, re.I))
        and bool(re.search(_OTHER_FLOOR_RE, text, re.I))
    )


def _missing_template_hold(job: str, rc: Optional[dict]) -> Optional[list]:
    """Basement/kitchen template needed a line this card does not have."""
    if not rc:
        return None
    missing: list[str] = []
    label = str(rc.get("profile_label") or "this shop card")
    if _is_area_reno(job):
        if not (
            _card_find(rc, "frame basement wall") or _card_find(rc, "frame interior partition")
        ):
            missing.append("Frame basement wall")
        if not (
            _card_find(rc, "1/2 inch sheetrock")
            or _card_find(rc, "hang and finish drywall")
            or _card_find(rc, "hang 1/2")
        ):
            missing.append("Sheetrock")
        if re.search(r"\bpaint|\bprime", (job or "").lower()) and not _card_find(rc, "paint interior walls"):
            missing.append("Paint interior walls")
        if re.search(r"\blvp\b|luxury vinyl", (job or "").lower()) and not _card_find(rc, "lvp"):
            missing.append("LVP")
    if _is_kitchen_menu_job(job) and "basement" not in (job or "").lower():
        if not (
            _card_find(rc, "kitchen cabinet hang and set")
            or _card_find(rc, "hang wall cabinet")
        ):
            missing.append("Kitchen cabinet hang and set")
    if missing:
        return _hold_rows(
            "rate card missing: " + ", ".join(missing),
            f"{label} does not have those lines. Switch shop profile or add the line. "
            "Do not price from memory.",
        )
    return None


def _is_paint_punch_job(job: str) -> bool:
    """Peeling tape / spot spackle / sand-and-spot — not a full room or basement."""
    if job_day_count(job):
        return False
    if _is_area_reno(job):
        return False
    text = job or ""
    if re.search(
        r"whole(?:[ -])?house|entire house|full house|whole(?:[ -])?home|"
        r"full-?room|entire room|whole room",
        text,
        re.I,
    ):
        return False
    parsed = _parse_room_ft(text)
    if parsed and min(parsed) >= 8:
        return False
    if _is_kitchen_menu_job(text) and "basement" not in text.lower():
        return False
    return bool(re.search(
        r"peeling(?:\s+spackle)?\s+tape|peeling\s+tape|"
        r"re-?tape|"
        r"spot\s+spackle|"
        r"minor\s+spots|"
        r"skim\s+spots|patch(?:es|ing)?(?:\s+and\s+skim)?\s+spots|"
        r"tape\s+and\s+spackle|spackle\s+tape|"
        r"tape\s+repair|"
        r"sand\s+and\s+spot|"
        r"\d+\s*(?:lf|lin\.?\s*ft).{0,32}(?:tape|spackle|peel)",
        text,
        re.I,
    ))


def _should_apply_paint_punch(job: str, rc: Optional[dict]) -> bool:
    """Paint/Spackle profile, or General when the job is punch-only."""
    if not _is_paint_punch_job(job):
        return False
    pid = str((rc or {}).get("profile") or "general")
    return pid == "general"


_PUNCH_OTHER_TRADE = re.compile(
    r"\b(?:toilets?|vanit(?:y|ies)|faucets?|sinks?|tubs?|showers?|water\s+heaters?|disposals?|plumbing|"
    r"lvp|lvt|luxury\s+vinyl|floor(?:ing)?\s+tile|backsplash|carpet|hardwood|subfloor|"
    r"baseboards?|3-1/4|3-14|casings?|crown\s+molding|prehung|pre-hung|doors?|windows?|"
    r"cabinets?|countertops?|islands?|"
    r"outlets?|receptacles?|recs?|gfci|gfi|switches?|dimmers?|breakers?|circuits?|panels?|"
    r"ceiling\s+fans?|bath(?:room)?\s+fans?|exhaust\s+fans?|light\s+fixtures?|recessed|wafers?|cans?|"
    r"decks?|roofs?|siding|gutters?|framing|insulation|batts?|demo(?:lition)?|cleanout|dumpster)\b",
    re.I,
)


def _paint_punch_is_standalone(job: str) -> bool:
    """True when a paint-punch job has no other non-paint trades on the board."""
    return not _PUNCH_OTHER_TRADE.search(job or "")


def _punch_has_tape_and_paint(job: str) -> bool:
    """Punch that names tape/spackle repair plus spot or touch-up paint."""
    if not _is_paint_punch_job(job):
        return False
    text = job or ""
    if re.search(r"\b(?:no|without)\s+(?:the\s+)?paint\b|paint\s+later", text, re.I):
        return False
    tape = bool(re.search(r"tape|spackle", text, re.I))
    paint = bool(
        re.search(
            r"spot\s+paint|touch-?up(?:\s+paint)?|touch\s+paint|"
            r"sand\s+and\s+spot\s+paint|\bpaint\b",
            text,
            re.I,
        )
    )
    return tape and paint


def _punch_tape_section_count(job: str) -> int:
    """Named holes or tape sections. One named 3 lf section is qty 1."""
    text = job or ""
    if re.search(r"~\s*\d+\s*(?:ft|feet|foot|lf)\b", text, re.I):
        return 1
    holes = _job_count(text, r"(\d+)\s+(?:small\s+)?(?:drywall\s+)?holes?")
    if holes:
        return holes
    sections = _job_count(text, r"(\d+)\s+(?:tape\s+)?sections?")
    if sections:
        return sections
    if re.search(r"tape|spackle", text, re.I):
        return 1
    return 0


def _paint_punch_items(job: str, rc: Optional[dict] = None) -> Optional[list]:
    """Punch + tape/spackle + spot/touch paint: touch-up + paint-job hole per section.

 Never stacks with the patch-only visit first-hole / extra-hole lines.
 Punch with no paint and no patch stays empty (sheet note only).
 """
    if not _should_apply_paint_punch(job, rc):
        return None
    if not _punch_has_tape_and_paint(job):
        return None
    out = [_paint_touch_line(rc)]
    n = _punch_tape_section_count(job)
    hole = _card_find(rc, "patch drywall small hole") if rc else None
    if hole and n >= 1:
        row = _line(hole, n)
        out.append(row)
    return out


def _should_paint_industry_takeoff(job: str, rc: Optional[dict]) -> bool:
    if not rc or _is_paint_punch_job(job) or _is_paint_touch_job(job):
        return False
    pid = str(rc.get("profile") or "")
    if _is_water_job(job) or _is_area_reno(job) or _is_kitchen_menu_job(job):
        return False
    if pid in {"kitchen_bath_basement", "full_home"}:
        return False
    # Philly market compare: same takeoff so trim is not qty 1 lf.
    if str(rc.get("kind") or "") == "philadelphia_market" and _is_paint_work_job(job):
        return True
    return False


def _paint_industry_takeoff(job: str, rc: Optional[dict]) -> Optional[list]:
    """PDCA-style walls $/sf + ceiling $/sf + trim lf + doors each + prep + materials."""
    if not _should_paint_industry_takeoff(job, rc):
        return None
    measured = _paint_mat.measure_paint_job(job)
    if measured is None:
        return None
    job_l = (job or "").lower()
    exclude = measured.exclude_note
    labor_note = "Labor. Paint $ is a separate materials line (kit + gallons)."
    if exclude:
        labor_note = f"{exclude} {labor_note}"
    out: list[dict] = []
    walls_item = _card_find(rc, "paint interior walls")
    ceil_item = _card_find(rc, "paint ceiling") or walls_item
    if walls_item and measured.wall_sf:
        wfactor = _paint_mat.coat_factor(measured.wall_coats)
        note = (
            f"Walls {measured.wall_coats} coat(s), peri × height (8 ft default, 12 ft stairs). "
            f"No opening deducts. {labor_note}"
        )
        row = _line(walls_item, measured.wall_sf, extra_notes=note)
        if wfactor != 1.0:
            row["unit_price"] = round(float(row["unit_price"]) * wfactor, 2)
            row["total"] = round(float(row["quantity"]) * float(row["unit_price"]), 2)
            row["notes"] = (row.get("notes") or "") + " 1 coat same color = half the 2-coat card."
        out.append(row)
    if ceil_item and measured.ceil_sf and _paint_mat.wants_ceiling_paint(job):
        cfactor = _paint_mat.coat_factor(measured.ceil_coats)
        note = f"Ceilings {measured.ceil_coats} coat(s), floor sf. {labor_note}"
        row = _line(ceil_item, measured.ceil_sf, extra_notes=note)
        if cfactor != 1.0:
            row["unit_price"] = round(float(row["unit_price"]) * cfactor, 2)
            row["total"] = round(float(row["quantity"]) * float(row["unit_price"]), 2)
            row["notes"] = (row.get("notes") or "") + " 1 coat same color = half the 2-coat card."
        out.append(row)
    trim_item = _card_find(rc, "paint base") or _card_find(rc, "paint base / casing")
    trim_wanted = bool(re.search(r"\btrim\b|\bbase(?:board)?\b|\bcasing\b|\bdoors?\b", job_l))
    if trim_item and trim_wanted and measured.trim_lf >= 8:
        note = (
            f"Base {measured.base_lf:.0f} lf (room peri + hall/stair) + casing "
            f"{measured.casing_lf:.0f} lf ({measured.doors} doors × 34 + {measured.windows} windows × 21). "
            f"{measured.trim_coats} coat(s). {labor_note}"
        )
        out.append(_line(trim_item, measured.trim_lf, description="Paint trim", extra_notes=note))
    door_item = _card_find(rc, "paint interior door slab") or _card_find(rc, "paint interior door")
    if door_item and measured.doors:
        mid = _mid_price(door_item)
        factor = 0.5 if measured.door_sides == 1 else 1.0
        side_txt = "one side (both-sides rate / 2)" if factor == 0.5 else "both sides"
        qty = float(measured.doors)
        unit_price = round(mid * factor, 2)
        out.append({
            "description": "Paint doors",
            "quantity": qty,
            "unit": "each",
            "unit_price": unit_price,
            "total": round(qty * unit_price, 2),
            "notes": f"{int(qty)} doors, {side_txt}. {measured.trim_coats} coat(s). {labor_note}",
        })
    elif measured.doors_unspecified and out:
        out[-1]["notes"] = (
            (out[-1].get("notes") or "")
            + " Doors mentioned, no N — write e.g. 4 doors one side."
        ).strip()
    win_item = _card_find(rc, "paint window sash") or _card_find(rc, "paint window")
    if win_item and measured.windows:
        out.append(_line(win_item, float(measured.windows), description="Paint windows"))
    if re.search(r"spackle|spot repair|minor spots|patch", job_l):
        patch = _card_find(rc, "patch drywall") or _card_find(rc, "caulk and fill")
        if patch:
            qty = 1.0 if "each" in str(patch.get("unit") or "").lower() else max(8.0, measured.peri_lf * 0.1)
            out.append(_line(
                patch,
                qty,
                description="Prep — spot spackle",
                extra_notes="Minor spots / prep. Not a punch-day lump (room size is known).",
            ))
    if measured.total_gal or measured.materials_usd:
        pay = measured.materials_usd
        out.append({
            "description": "Paint & supplies",
            "quantity": 1,
            "unit": "ls",
            "unit_price": pay,
            "total": pay,
            "notes": _paint_mat.materials_line_note(measured),
        })
    if not out:
        return None
    return out


def _paint_is_standalone(job: str) -> bool:
    """True when paint is the job, not a line stacked on toilet / LVP / base / rock."""
    text = (job or "").lower()
    if not re.search(r"\bpaint|\bprime\b", text):
        return False
    leftover = re.sub(
        r"\bpaint(?:ing)?\b|\bprime\b|\bcoats?\b|\bfinish\b|\bbathrooms?\b|\bbaths?\b|"
        r"\brooms?\b|\bwalls?\b|\bceilings?\b|\binterior\b|\b2\b",
        " ",
        text,
    )
    return not re.search(
        r"toilet|vanity|faucet|lvp|luxury vinyl|baseboard|3-1/4|3-14|prehung|"
        r"\bdoors?\b|sheetrock|drywall|\bfram(?:e|ing)\b|epoxy|receptacle|\brecs?\b|"
        r"\bcans?\b|switch|\binstall",
        leftover,
    )


def _parse_room_ft(job: str) -> Optional[tuple[float, float]]:
    """Room width x length in feet. 34’ x 16’ and 34' x 16' are feet. 135\" x 126\" is inches."""
    return shared_parse_room_ft(job, min_ft=4.0)


# (Q8, locked): whole-house paint with no room sizes. Walls = living x 2.5,
# ceilings = living x 1.0. Shares the drywall multiplier so walls + ceilings = 3.5 (+ height).
LIVING_SF_CEILING_PAINT_FACTOR = 1.0


def _living_sf_paint_areas(job: str) -> tuple[Optional[float], Optional[float]]:
    """(wall sf, ceiling sf) from living sf for a whole-house paint ask with no room sizes."""
    # A kitchen or bath remodel paints that room, not the whole house.
    if _is_kitchen_menu_job(job) or re.search(r"\bbath(?:room)?\s+(?:remodel|reno|renovation|gut)\b", job or "", re.I):
        return None, None
    if not _job_asks_paint_walls_or_ceiling(job):
        return None, None
    living = _parse_living_sf(job)
    if not living:
        return None, None
    total = _living_sf_drywall_multiplier(job)  # 3.5 at 8 ft, same helper as rock
    ceil_f = LIVING_SF_CEILING_PAINT_FACTOR
    return round(float(living) * (total - ceil_f), 1), round(float(living) * ceil_f, 1)


def _room_paint_areas(job: str) -> tuple[Optional[float], Optional[float]]:
    """Wall sf, ceiling sf. W×L at 8 ft (12 ft stairs), or explicit sf. No opening deducts.

 No room size and no stated paint sf on a whole-house paint ask: living x 2.5 walls,
 living x 1.0 ceilings ( Q8, ).
 """
    wall_sf, ceiling_sf = _paint_mat.wall_and_ceiling_sf(job)
    if wall_sf <= 0 and ceiling_sf <= 0:
        return _living_sf_paint_areas(job)
    if ceiling_sf > 0 and _paint_mat.paints_only_the_ceiling(raw_job_text(job or "")):
        wall_sf = 0.0  # "Paint the ceiling." bills no walls
    if _paint_mat.paints_named_pieces_only(raw_job_text(job or "")):
        return 0.0, 0.0  # "Paint the trim in a 12x12 bedroom." paints no wall and no ceiling
    return wall_sf, ceiling_sf


def _scoped_paint_areas(job: str) -> tuple[Optional[float], Optional[float]]:
    """Wall and ceiling sf after the ceiling-paint rule.

 A drop ceiling uses the stated wall area and no ceiling paint.
 Listed walls, trim, or doors without a named ceiling also skip the ceiling.
 """
    wall_sf, ceiling_sf = _room_paint_areas(job)
    if _paint_mat.job_has_drop_ceiling(job):
        stated = _paint_mat.drop_ceiling_wall_sf(job)
        if stated:
            wall_sf = stated
        ceiling_sf = None
    elif not _paint_mat.wants_ceiling_paint(job):
        ceiling_sf = None
    return wall_sf, ceiling_sf


def _room_paint_sf(job: str) -> Optional[float]:
    wall_sf, ceiling_sf = _room_paint_areas(job)
    if wall_sf is None or ceiling_sf is None:
        return None
    return round(wall_sf + ceiling_sf, 1)


def _paint_surface_pay(
    rc: Optional[dict],
    wall_sf: float,
    ceiling_sf: float,
    *,
    wall_factor: float = 1.0,
    ceil_factor: float = 1.0,
) -> tuple[float, str]:
    """Walls at the walls line, ceiling at the ceiling line when the card has one."""
    walls = _card_find(rc, "paint interior walls")
    ceiling = _card_find(rc, "paint ceiling")
    pay = 0.0
    if walls and wall_sf:
        pay += wall_sf * _mid_price(walls) * wall_factor
    ceil_item = ceiling or walls
    if ceil_item and ceiling_sf:
        pay += ceiling_sf * _mid_price(ceil_item) * ceil_factor
    note = "Walls at wall $/sf, ceiling at ceiling $/sf. Not the room package. No opening deducts."
    if wall_factor < 1 or ceil_factor < 1:
        note += " 1 coat same color = half the 2-coat card."
    return round(pay, 2), note


def _is_paint_package_row(row: dict) -> bool:
    desc = str((row or {}).get("description") or "").lower()
    if not desc:
        return False
    if re.search(r"10['’]?\s*x\s*12|10x12|paint bathroom|paint room|bathroom refresh", desc):
        return True
    unit = str((row or {}).get("unit") or "").lower()
    return "paint" in desc and unit in {"package"}


def _is_paint_work_row(row: dict) -> bool:
    """True when the line is paint/prime work — not 'doors with moldings and paint'."""
    desc = str((row or {}).get("description") or "").lower()
    if not desc:
        return False
    if re.search(r"paint\s*&\s*supplies|paint\s+materials", desc):
        return False
    if _is_paint_package_row(row):
        return True
    if not re.search(r"\b(paint|prime|caulk and paint|touch-?up)\b", desc):
        return False
    if re.search(
        r"\b(doors?|prehung|pre-hung|pre hung|trim|casing|moldings?|baseboard|window)\b",
        desc,
    ) and not re.search(
        r"\b(prime|paint (?:interior )?(?:walls?|ceiling)|caulk and paint|touch-?up|jambs?)\b",
        desc,
    ):
        return False
    return True


def _is_surface_paint_row(row: dict) -> bool:
    """Walls, ceiling, or the retired blended 'Paint' lump — not trim/doors/supplies."""
    desc = str((row or {}).get("description") or "").lower().strip()
    if not desc:
        return False
    if desc == "paint":
        return True
    if re.search(r"paint\s*&\s*supplies|paint\s+materials", desc):
        return False
    if re.search(r"\b(doors?|trim|casing|baseboard|window sash|jamb)\b", desc) and not re.search(
        r"paint interior walls|paint ceiling", desc
    ):
        return False
    return bool(
        re.search(
            r"^paint$|paint walls|paint ceilings?|paint interior walls|paint ceiling 2 coats",
            desc,
        )
    )


def _has_explicit_paint_measure(job: str) -> bool:
    """True only for paint-sized W×L or 'N sf walls' — not 30x80 doors or 12x12 cutouts."""
    wall_sf, ceil_sf = _paint_mat.parse_explicit_paint_sf(job)
    if wall_sf > 0 or ceil_sf > 0:
        return True
    text = job or ""
    if re.search(
        r"(?:paint|prime).{0,48}(\d+(?:\.\d+)?)\s*[x×]\s*(\d+(?:\.\d+)?)",
        text,
        re.I,
    ) and not re.search(
        r"(?:paint|prime).{0,48}\d+(?:\.\d+)?\s*[x×]\s*\d+(?:\.\d+)?.{0,24}"
        r"(?:cutout|patch|prehung|colonist|door)",
        text,
        re.I,
    ):
        return True
    rects = _paint_mat.parse_paint_room_rects(job)
    return any(bool(kind) for _w, _l, kind in rects)


def _is_paint_touch_job(job: str) -> bool:
    """Patch/jamb/touch paint — not $N punch-day and not whole-house $/sf."""
    if _is_paint_punch_job(job):
        return False
    text = job or ""
    if not re.search(r"\bpaint|\bprime\b|\btouch-?up\b", text, re.I):
        return False
    if re.search(
        r"whole(?:[ -])?house|entire house|full house|whole(?:[ -])?home|"
        r"full-?room|entire room|whole room|full(?:-|\s)?re-?paint",
        text,
        re.I,
    ) and not re.search(
        r"(?:not|no)\s+(?:a\s+)?full(?:-|\s)?(?:room|house|re-?paint)",
        text,
        re.I,
    ):
        return False
    if _has_explicit_paint_measure(job):
        return False
    if (
        _paint_is_standalone(job)
        and re.search(r"\b(?:\d+\s+)?coats?\b|\bwalls?\b|\bceilings?\b", text, re.I)
        and not re.search(r"touch|spot paint|patch zones?", text, re.I)
    ):
        return False
    return bool(
        re.search(
            r"touch(?:-|\s)?up|paint touch|touch paint|spot paint|"
            r"patch zones?|jambs? touch|after (?:the )?paint|paint after|"
            r"not full-?room|not (?:a )?full (?:room|house|re-?paint)",
            text,
            re.I,
        )
    )


def _paint_touch_line(rc: Optional[dict]) -> dict:
    """Card line Paint touch-up (labor) $N flat. Fallback if the card row is missing."""
    card = _card_find(rc, "paint touch-up") if rc else None
    if card:
        return _line(card, 1)
    return {
        "description": "Paint touch-up (labor)",
        "quantity": 1,
        "unit": "each",
        "unit_price": float(PAINT_HALF_DAY),
        "total": float(PAINT_HALF_DAY),
        "notes": "Touch / patch / jambs — not whole-house walls $/sf. Card midpoint.",
    }


def _paint_touch_items(job: str, rc: Optional[dict] = None) -> Optional[list]:
    if not _is_paint_touch_job(job):
        return None
    return [_paint_touch_line(rc)]


def _apply_paint_rule(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """Paint is walls + ceiling $/sf. Half-day is a floor only when size is unknown/tiny."""
    punch = _paint_punch_items(job, rc)
    if punch:
        kept = [
            row for row in (items or [])
            if not _is_paint_work_row(row) and not _is_small_patch_line(row)
        ]
        return kept + list(punch)
    if _is_paint_punch_job(job) or _should_apply_paint_punch(job, rc):
        return [row for row in (items or []) if not _is_paint_work_row(row)]
    if not rc:
        return items
    if _is_paint_touch_job(job):
        non_paint = [row for row in (items or []) if not _is_paint_work_row(row)]
        return non_paint + [_paint_touch_line(rc)]
    if not items:
        return items
    job_l = (job or "").lower()
    if not _job_says_paint(job):
        # Drop invented Paint rows when Ed never asked for paint.
        return [row for row in items if not _is_paint_work_row(row)]
    if re.search(r"paint package", job_l):
        return items
    if not _card_find(rc, "paint interior walls"):
        return items
    kept = [row for row in items if not _is_paint_package_row(row)]
    paint_rows = [row for row in kept if _is_paint_work_row(row)]
    non_paint = [row for row in kept if not _is_paint_work_row(row)]
    wall_sf, ceiling_sf = _scoped_paint_areas(job)
    wall_coats = _paint_mat.coat_count(job, "walls", 2)
    ceil_coats = _paint_mat.coat_count(job, "ceilings", 2)
    wall_factor = _paint_mat.coat_factor(wall_coats)
    ceil_factor = _paint_mat.coat_factor(ceil_coats)
    pay, note = _paint_surface_pay(
        rc,
        wall_sf or 0.0,
        ceiling_sf or 0.0,
        wall_factor=wall_factor,
        ceil_factor=ceil_factor,
    )
    paint_sf = _room_paint_sf(job)
    mixed = not _paint_is_standalone(job)
    if (wall_sf or ceiling_sf) and pay:
        painted: list[dict] = []
        walls_card = _card_find(rc, "paint interior walls")
        ceil_card = _card_find(rc, "paint ceiling")
        if walls_card and wall_sf:
            wrow = _line(walls_card, wall_sf)
            if wall_factor != 1.0:
                wrow["unit_price"] = round(float(wrow["unit_price"]) * wall_factor, 2)
                wrow["total"] = round(float(wrow["quantity"]) * float(wrow["unit_price"]), 2)
            painted.append(wrow)
        if ceil_card and ceiling_sf:
            crow = _line(ceil_card, ceiling_sf)
            if ceil_factor != 1.0:
                crow["unit_price"] = round(float(crow["unit_price"]) * ceil_factor, 2)
                crow["total"] = round(float(crow["quantity"]) * float(crow["unit_price"]), 2)
            painted.append(crow)
        if not painted:
            qty = paint_sf or (float(wall_sf or 0) + float(ceiling_sf or 0)) or 1.0
            if walls_card:
                painted = [_line(walls_card, qty, extra_notes=note)]
            else:
                painted = [_lump("Paint interior walls 2 finish coats (labor)", float(pay), note, quantity=qty, unit="sqft")]
        if mixed or paint_rows:
            return non_paint + painted
        return kept + painted
    # No room size for walls/ceiling — do not invent qty 1 / half-day.
    # Sheet note via extra_sheet_notes (pent needs-length pattern). Trim lf,
    # doors, and paint materials for measurable work still price in _paint_extras.
    return non_paint


# A dwelling's own sf ("1200 sf house / home / ranch / colonial / condo …"): never an LVP floor by itself (Ed
# 2026-11-15, 5:36 PM, answer 2). A basement is not the house and stays as it was (review of 31cb601, item 4).
_DWELLING_SF = re.compile(
    r"(?i)(\d{1,3}(?:,\d{3})+|\d{3,5})\s*(?:sf|sq\.?\s*ft\.?|sqft|square\s+f(?:oo|ee)t)\s+(?:living\s+)?"
    r"(?:house|home|ranch(?:er)?|rancher|colonial|cape(?:\s+cod)?|condo(?:minium)?|apartment|apt|town\s*house|town\s*home|"
    r"twin|row\s*(?:home|house)|split(?:[\s-]+level)?|bi-?level|tri-?level|duplex|single[\s-]family|bungalow|cottage|"
    r"living\s+space|living\s+area|living(?!\s+room\b))\b")


def _dwelling_sf(text: str) -> Optional[float]:
    m = _DWELLING_SF.search(text or "")
    if m:
        return float(m.group(1).replace(",", ""))
    if re.search(r"(?i)\bbasement\b", text or ""):
        return None
    m = re.search(r"(?i)\b(?:my|our|the|this)\s+(?:house|home|ranch|condo|apartment|townhouse)\s+is\s+(?:about\s+)?(\d{1,3}(?:,\d{3})+|\d{3,5})\s*(?:sf|sq|square)", text or "")
    return float(m.group(1).replace(",", "")) if m else None


def _house_rooms_all_cut(job: str) -> bool:
    """A house / living sf, and every sized room is cut ("1200 sf house. Install LVP. No LVP in the bedroom (200 sf)."): what is left is the bare house sf, so Ed's answer 2 holds it (which rooms), never the cut room's sf."""
    raw = raw_job_text(job or "")
    if not (_dwelling_sf(raw) or (_parse_living_sf(raw) and re.search(r"(?i)\b(?:living|house|home)\b", raw))):
        return False
    text = lvp_reader_text(raw)
    names = {n for n, _a in _sized_rooms(text)}
    if not names:
        return False
    from job_counts import lvp_scope_cuts as _cuts
    excluded, limit, _sent = _cuts(text)
    return bool(excluded) and names <= set(excluded) and not limit


def _lvp_house_throughout_sf(job: str) -> Optional[float]:
    """(8:36 PM): "Install LVP throughout the 1200 sf house." / "1200 sf house. Install LVP throughout."
 bill the full house sf (Shop agrees). Only with throughout / whole / entire wording, no sized room, and no stated
 LVP sf; the bare house-sf forms hold (which rooms)."""
    raw = raw_job_text(job or "")
    sf = _dwelling_sf(raw) or (_parse_living_sf(raw) if re.search(r"(?i)\b(?:living|house|home)\b", raw) else None)
    if not sf:
        return None
    # The LVP clause itself says the whole house: "throughout" alone, "throughout / in the whole / entire house", or
    # "on both / all floors / every floor" (never "throughout the first floor", never "remove carpet throughout and
    # install LVP").
    house = r"(?:house|home|place|ranch|colonial|cape|condo|apartment|townhouse|twin|unit|property)"
    whole = re.compile(rf"(?i)\b(?:throughout(?:\s+the\s+(?:whole\s+|entire\s+)?{house})?(?=\s*(?:[.,;!?\n]|$))|throughout\s+the\s+(?:whole\s+|entire\s+)?(?:\d[\d,]*\s*(?:sf|sq\.?\s*ft\.?|square\s+f(?:oo|ee)t)\s+)?{house}\b"
                       rf"|(?:the\s+)?(?:whole|entire)\s+(?:\d[\d,]*\s*(?:sf|sq\.?\s*ft\.?)\s+)?{house}\b"
                       # (4:36 AM): "both floors / all floors / every floor" is throughout (the stated
                       # house / living sf; a basement counts as a floor). Never "throughout the first floor".
                       rf"|(?:both(?:\s+the)?|all(?:\s+(?:of\s+)?the)?)\s+floors\b|\bevery\s+floor\b)")
    clauses = [c for x in re.split(r"[.;!?\n]+", raw) for c in re.split(r"(?i)\s*,?\s+(?:and|then)\s+", x)]
    if not any(re.search(rf"(?i)\b{_LVP_ANY_WORD}\b", c) and whole.search(c) for c in clauses):
        return None
    if _sized_rooms(lvp_reader_text(raw)):
        return None
    return float(sf)


def _size_is_opening_only(text: str) -> bool:
    """Every size in the job is a door / window opening ("Stucco infill 10x8 exterior door."): a wall opening is
 never a floor area for LVP (review of 97298c8, item 9). The stucco reader still uses it."""
    sizes = list(re.finditer(r"(?i)\b\d+(?:\.\d+)?\s*(?:'|’|ft\.?|feet)?\s*(?:[x×]|by)\s*\d+(?:\.\d+)?\s*(?:'|’|ft\.?|feet)?", text or ""))
    # The door / window noun before the size too ("Patio door 6x8.", "Garage door 16x7."; review of 31cb601, item 7).
    return bool(sizes) and all(
        re.match(r"(?i)\s*(?:[a-z-]+\s+){0,2}?(?:doors?|windows?|openings?|doorways?)\b", (text or "")[m.end():m.end() + 40])
        or re.search(r"(?i)\b(?:doors?|windows?|openings?|doorways?)\s*(?:is\s+|are\s+|:\s*|,\s*)?(?:about\s+)?$", (text or "")[max(0, m.start() - 30):m.start()])
        for m in sizes)


def _lvp_floor_area(job: str) -> Optional[float]:
    """The LVP floor from a room size or a large stated area. A dwelling's own sf ("1200 sf ranch / condo") is never
 the LVP floor alone (answer 2; review of 31cb601, item 4) unless the LVP clause says
 throughout / the whole house (Ed 8:36 PM). Other trades still read the area through _large_area_sf."""
    room = _room_floor_sf(job)
    if room:
        return room
    thru = _lvp_house_throughout_sf(job)
    if thru:
        return thru  # "1,200 sq ft house. Install LVP throughout." is 1,200 (never the "200" of "1,200")
    area = _large_area_sf((job or "").lower())
    dwell = _dwelling_sf(raw_job_text(job or ""))
    if area and dwell and abs(float(area) - dwell) < 0.5 and not _lvp_house_throughout_sf(job):
        return None
    return area


def _large_area_sf(text: str) -> Optional[float]:
    if _size_is_opening_only(text):
        return None
    parsed = _parse_room_ft(text or "")
    if parsed:
        width, length = parsed
        if width >= 8 and length >= 8:
            return round(width * length, 2)
    sf = re.search(
        r"(\d{3,5})\s*(?:sf|sq\.?\s*ft|square\s+feet|square\s+foot)\b",
        (text or "").lower(),
    )
    if sf:
        return float(sf.group(1))
    return None


def _room_floor_sf(job: str) -> Optional[float]:
    """Floor sf from room L×W (paint-style min 4). Not living sf. Not large-area gate."""
    parsed = _parse_room_ft(job or "")
    if not parsed:
        return None
    width, length = parsed
    if width < 4 or length < 4:
        return None
    # Named room / bath / kitchen / remodel — avoid random dim noise. A sized hall or closet bills like any other
    # room (5:36 PM, answer 1: "Hall 5' x 10'." is 50 sf on both cards and Shop).
    if not re.search(
        r"\b(?:bath(?:room)?|kitchen|bedroom|room|remodel|rehab|gut|hall(?:way)?s?|closets?)\b",
        job or "",
        re.I,
    ):
        return None
    return round(float(width) * float(length), 2)


def _job_scopes_living_floor(job: str) -> bool:
    """Living / whole-house floor qty stays on the living-sf path."""
    if not _parse_living_sf(job):
        return False
    return bool(
        re.search(
            r"\bliving\b|whole[-\s]?house|entire\s+house|all\s+floors",
            job or "",
            re.I,
        )
    )


_FULL_HOME_CLEANOUT_DEFAULTS = {
    "light": {"dumpsters": 1, "overage": False},
    "medium": {"dumpsters": 2, "overage": False},
    "heavy": {"dumpsters": 3, "overage": True},
    "hoarder": {"dumpsters": 4, "overage": True},
}
_FORBIDDEN_WITH_CLEANOUT = re.compile(
    r"\bhaul trash\b|\bhaul to dump\b|\btrash removal\b|"
    r"\bremove old\b|kitchen dump",
    re.I,
)
_SIZED_CLEANOUT_ROW = re.compile(
    r"\b(?:light|medium|heavy|hoarder)\s+cleanout\b|\bextreme cleanout\b",
    re.I,
)
_HEAVY_JUNK_CUES = re.compile(
    r"lot'?s? of junk|full of junk|whole[-\s]house packed|"
    r"(?:house|rooms?)\s+packed|packed\s+(?:house|rooms?|full)|\bpacked\b|"
    r"clear stuff out",
    re.I,
)


def _cleanout_tier_from_text(text: str) -> Optional[str]:
    """Explicit size word only. Strongest wins: hoarder → heavy → medium → light."""
    blob = text or ""
    if re.search(r"\bhoarder\b|\bextreme cleanout\b", blob, re.I):
        return "hoarder"
    if re.search(r"\bheavy cleanout\b", blob, re.I):
        return "heavy"
    if re.search(r"\bmedium cleanout\b", blob, re.I):
        return "medium"
    if re.search(r"\blight cleanout\b", blob, re.I):
        return "light"
    return None


def _job_refuses_cleanout(job: str) -> bool:
    """Demo-only / already-separate / no-cleanout must not pull sized cleanout packages."""
    return bool(re.search(
        r"\bno\s+cleanout\b|\bwithout\s+cleanout\b|\bexclude\s+cleanout\b|\bskip\s+cleanout\b|"
        r"\bdemo\s+only\b|cleanout\s+already|already\s+separate|"
        r"cleanout\s+(?:not\s+needed|separate)|not\s+(?:a\s+)?cleanout",
        job or "",
        re.I,
    ))



_ONE_BATH_GUT = re.compile(
    r"\bgut(?:ted|ting)?(?:\s+out)?(?:\s+(?:rehab|remodel|renovation|reno|job|to\s+(?:the\s+)?studs))?"
    r"(?:\s+(?:of|in|for|on))?\s+"
    r"(?:(?:the|our|this|a|that|one|1)\s+)?(?:(?:entire|whole|old|existing|small)\s+)?"
    r"(?:\d+(?:\.\d+)?\s*(?:'|’|ft|feet)?\s*[x×]\s*\d+(?:\.\d+)?\s*(?:'|’|ft|feet)?\s+)?"
    r"(?:(?:hall|master|guest|half|full|main|upstairs|downstairs|kids'?|primary|second)\s+)?bath(?:room)?\b"
    r"(?!\s*(?:,|and\b|then\b|&|plus\b)\s*(?:(?:the|our|this|a)\s+)?(?:\w+\s+)?"
    r"(?:kitchen|basement|bedrooms?|bath(?:room)?s?|laundry|garage|attic|hall(?:way)?|house|floor|rooms?))|"
    r"\b(?:(?:hall|master|guest|half|main|primary)\s+)?bath(?:room)?\s+gut\b",
    re.I,
)


def _single_bathroom_gut_only(job: str) -> bool:
    """The typed job guts one bathroom and nothing else (no kitchen, basement, house, floor or second room)."""
    typed = raw_job_text(job or "")
    if _two_bathrooms_gutted(typed):
        return False
    guts = re.findall(r"(?i)\bgut(?:s|ted|ting)?\b", typed)
    if not guts or len(_ONE_BATH_GUT.findall(typed)) != len(guts):
        return False
    if re.search(r"(?i)\b(?:whole|entire|full)\s+(?:house|home|floor)\b|\bbathrooms\b|\bboth\s+bath|\b(?:2|two|3|three)\s+bath", typed):
        return False
    return not _kitchen_gut_typed(typed) and not _names_house_cleanout(typed)


def _names_house_cleanout(text: str) -> bool:
    """A cleanout or a junk / trash haul is named (the same cues the cleanout tier reads)."""
    blob = text or ""
    if _job_refuses_cleanout(blob):
        return False
    return bool(_cleanout_tier_from_text(blob) or _HEAVY_JUNK_CUES.search(blob) or re.search(
        r"(?i)\bclean[\s-]?outs?\b|\bjunk\b|\bhaul\w*\s+(?:away\s+|off\s+|out\s+)?(?:all\s+)?(?:the\s+)?(?:trash|junk|debris)\b", blob))


# (9:59 PM ET): "a single kitchen gut drops the whole-house cleanout, dumpsters and overage."
_ONE_KITCHEN_GUT = re.compile(
    r"\bgut(?:ted|ting)?(?:\s+out)?(?:\s+(?:rehab|remodel|renovation|reno|job|to\s+(?:the\s+)?studs))?"
    r"(?:\s+(?:of|in|for|on))?\s+(?:and\s+(?:remodel|redo|rebuild|renovate)\s+)?"
    r"(?:(?:the|our|this|a|that|one|1)\s+)?"
    r"(?:\d+(?:\.\d+)?\s*(?:'|’|ft|feet)?\s*[x×]\s*\d+(?:\.\d+)?\s*(?:'|’|ft|feet)?\s+)?"
    r"(?:(?:entire|whole|old|existing|current|original|small|galley|main)\s+){0,2}kitchen\b"
    r"(?!\s*(?:,|and\b|then\b|&|plus\b)\s*(?:(?:the|our|this|a)\s+)?(?:\w+\s+)?"
    r"(?:basement|bedrooms?|bath(?:room)?s?|laundry|garage|attic|hall(?:way)?|house|floor|rooms?))|"
    r"\bkitchen\s+gut\b",
    re.I,
)


def _single_kitchen_gut_only(job: str) -> bool:
    """The typed job guts the kitchen and no other room (no bathroom, basement, house, floor or list of rooms)."""
    typed = raw_job_text(job or "")
    guts = re.findall(r"(?i)\bgut(?:s|ted|ting)?\b", typed)
    if not guts or len(_ONE_KITCHEN_GUT.findall(typed)) != len(guts):
        return False
    if _names_house_cleanout(typed):
        return False        # ET review of 070ecdb (A): "Gut the kitchen. Full cleanout of the house." keeps it
    return not re.search(r"(?i)\b(?:whole|entire|full)\s+(?:house|home|floor)\b", typed)


def _full_home_cleanout_tier(job: str, items: Optional[list]) -> Optional[str]:
    """Prefer job size words over LLM item labels. Junk cues → heavy, not hoarder."""
    if _job_refuses_cleanout(job or ""):
        return None
    named = _cleanout_tier_from_text(job or "")
    if named:
        return named
    blob = " ".join(str((r or {}).get("description") or "") for r in (items or []))
    named = _cleanout_tier_from_text(blob)
    if named:
        return named
    # Full gut → Heavy cleanout + dumpsters unless job names another tier or refuses
    if _job_asks_gut(job or ""):
        # (7:24 PM ET): a single bathroom gut is room-scale: its Bath demo — gut to studs line
        # (one pickup haul included), never the whole-house heavy cleanout, 3 dumpsters and overage.
        if _single_bathroom_gut_only(job or "") or _single_kitchen_gut_only(job or ""):
            return None
        return "heavy"
    text = job or ""
    if _HEAVY_JUNK_CUES.search(text):
        if re.search(r"clear stuff out", text, re.I) and not re.search(
            r"dumpster", text, re.I
        ):
            return None
        return "heavy"
    return None


def _sized_cleanout_card(rc: Optional[dict], tier: str) -> Optional[dict]:
    """Exact Light/Medium/Heavy/Hoarder package row — never the overage allowance."""
    if not rc or tier not in _FULL_HOME_CLEANOUT_DEFAULTS:
        return None
    for rows in (rc.get("categories") or {}).values():
        for row in rows:
            name = str(row.get("item") or "").lower()
            unit = str(row.get("unit") or "").lower()
            if unit != "package" or "overage" in name:
                continue
            if tier == "hoarder" and ("hoarder" in name or "extreme cleanout" in name):
                return row
            if f"{tier} cleanout" in name:
                return row
    return _card_find(rc, f"{tier} cleanout")


def _dumpster_card(rc: Optional[dict]) -> Optional[dict]:
    return _card_find(rc, "dumpster 20")


def _overage_card(rc: Optional[dict]) -> Optional[dict]:
    for rows in ((rc or {}).get("categories") or {}).values():
        for row in rows:
            name = str(row.get("item") or "").lower()
            unit = str(row.get("unit") or "").lower()
            if "overage" in name or "hard junk" in name:
                if unit == "allowance" or "dumpster" in name:
                    return row
    return _card_find(rc, "hard junk")


def _job_refuses_dumpster(job: str) -> bool:
    return bool(re.search(
        r"no dumpster|without dumpster|customer hauls|owner hauls|we haul",
        job or "",
        re.I,
    ))


def _apply_full_home_cleanout_rules(job: str, items: list, rc: Optional[dict]) -> list:
    """Sized cleanout forbids $N haul/trash; default dumpsters by size.

 A known tier always replaces LLM wording with the exact card package.
 """
    if _job_refuses_cleanout(job or ""):
        # Drop invented cleanout/dumpster/demo-dump packages when job said demo-only / already separate
        return [
            r for r in (items or [])
            if not re.search(
                r"cleanout|dumpster|hard junk|content manipulation|"
                r"^demolition labor$|^haul to dump$|haul trash|trash removal",
                str((r or {}).get("description") or ""),
                re.I,
            )
        ]
    tier = _full_home_cleanout_tier(job, items)
    if not tier:
        return items
    out = [
        r for r in items
        if not _FORBIDDEN_WITH_CLEANOUT.search(str((r or {}).get("description") or ""))
    ]
    if not re.search(r"extra hours|t\s*&\s*m|additional hours|beyond the package", job or "", re.I):
        out = [
            r for r in out
            if "content manipulation" not in str((r or {}).get("description") or "").lower()
        ]

    def _desc(row: dict) -> str:
        return str((row or {}).get("description") or "")

    out = [r for r in out if not _SIZED_CLEANOUT_ROW.search(_desc(r))]
    pack = _sized_cleanout_card(rc, tier)
    if pack:
        out.insert(0, _line(pack, 1))
    else:
        out.insert(0, {
            "description": f"HOLD — missing {tier} cleanout on this card",
            "quantity": 1,
            "unit": "ls",
            "unit_price": 0.0,
            "total": 0.0,
            "notes": f"Need exact {tier} cleanout package on the rate card.",
        })

    dump_re = re.compile(r"dumpster\s*20|dumpster\s*20–30|20–30\s*yd", re.I)
    ov_re = re.compile(r"overage|hard junk", re.I)
    out = [
        r for r in out
        if not dump_re.search(_desc(r)) and not (ov_re.search(_desc(r)) and "cleanout" in _desc(r).lower())
    ]
    defaults = _FULL_HOME_CLEANOUT_DEFAULTS[tier]
    if not _job_refuses_dumpster(job):
        dump = _dumpster_card(rc)
        if dump:
            qty = defaults["dumpsters"]
            n = re.search(r"(\d+)\s*dumpsters?", job or "", re.I)
            if n:
                qty = int(n.group(1))
            out.append(_line(dump, qty, extra_notes=f"Usual {tier} cleanout default."))
        if defaults["overage"] and not re.search(r"no overage", job or "", re.I):
            ov = _overage_card(rc)
            if ov:
                out.append(_line(ov, 1, extra_notes=f"Usual {tier} cleanout overage."))
    return out


_SF_COMMA_NUM = r"(?<![\d,])((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)"


def _is_living_sf_match(text: str, match: re.Match) -> bool:
    """True when an sf match names house / dwelling living area rather than a trade's own sf."""
    after = text[match.end(): match.end() + 32]
    if re.match(
        r"\s*(?:of\s+)?(?:living(?!\s+room\b)|liv\.?|house|home|twin|ranch(?:er)?|colonial|"
        r"condo(?:minium)?|apartment|apt|town\s*(?:house|home)|duplex|bungalow|cottage|"
        r"total\s+living|footprint)\b",
        after,
        re.I,
    ):
        return True
    before = text[max(0, match.start() - 24): match.start()]
    if re.search(r"\b(?:living(?!\s+room\b)|opa)\b[^.;\n]{0,20}$", before, re.I):
        return True
    return False


def _parse_living_sf(job: str) -> Optional[float]:
    """OPA / stated living area. Never amps, volts, or model sizes."""
    try:
        import job_reader as _jr
        read = _jr.lookup_job(job)
        if read and read.living_sf:
            return float(read.living_sf)
    except Exception:
        pass
    text = job or ""
    amp_volt = re.compile(r"(?:-amp|\bamp|\bv(?:olt)?s?\b)", re.I)
    patterns = (
        r"(?<![\d,])(\d{1,3}(?:,\d{3})+|\d{3,5})\s*(?:sf|sq\.?\s*ft)\s*(?:living(?!\s+room\b)|liv\.?\b|house|home|twin)",
        r"living(?!\s+room\b)(?:\s+area|\s+sf)?[^\d]{0,24}(?<![\d,])(\d{1,3}(?:,\d{3})+|\d{3,5})\s*(?:sf|sq)",
        r"\bopa\b[^\d]{0,24}(?<![\d,])(\d{1,3}(?:,\d{3})+|\d{3,5})\s*(?:sf|sq)",
        r"(?<![\d,])(\d{1,3}(?:,\d{3})+|\d{3,5})\s*living(?!\s+room\b)(?:\s+area|\s+sf)?",
        r"(?<![\d,])(\d{1,3}(?:,\d{3})+|\d{3,5})\s*(?:sf|sq\.?\s*ft)\b",
        r"\b(\d{3,5})\s*living_sf\b",
    )
    generic = patterns[4]
    for pat in patterns:
        for match in re.finditer(pat, text, re.I):
            after = text[match.end(): match.end() + 12]
            if amp_volt.search(after) or amp_volt.search(match.group(0)):
                continue
            # P7/P8 /: a bare "N sf of (new drywall) walls / ceilings / trim / patches / tile"
            # or a patch / skim-coat area ("Patch... 200 sf", "Skim coat 200 sf") or "300 sf living room"
            # is not living area.
            if pat == generic and (
                re.match(
                    r"\s*(?:of\s+)?(?:\w+\s+){0,3}?(?:walls?|ceilings?|trim|patch(?:es)?|skim(?:[\s-]?coat)?|drywall|sheetrock|tiles?|living\s+room)\b",
                    text[match.end(): match.end() + 40], re.I,
                )
                or re.search(
                    r"\b(?:re-?)?(?:patch(?:es|ed|ing)?|skim(?:[\s-]?coat(?:s|ed|ing)?)?)\b[^.;\n]{0,40}$",
                    text[max(0, match.start() - 40): match.start()], re.I,
                )
            ):
                continue
            n = float(match.group(1).replace(",", ""))
            if 200 <= n <= 20000:
                return n
    return None


def _parse_stories(job: str) -> Optional[float]:
    """Stories from the job. Clamp 1–4. None if not stated."""
    text = job or ""
    m = re.search(r"(\d+)\s*-?\s*stor(?:y|ies|ey)\b", text, re.I)
    if m:
        n = float(m.group(1))
        if 1 <= n <= 4:
            return n
    if re.search(r"\branch\b", text, re.I):
        return 1.0
    m = re.search(
        r"\b(single|one|two|three|four)[-\s]?stor(?:y|ies|ey)\b",
        text,
        re.I,
    )
    if m:
        return {
            "single": 1.0,
            "one": 1.0,
            "two": 2.0,
            "three": 3.0,
            "four": 4.0,
        }.get(m.group(1).lower())
    return None


_ROOF_SF_DWELLING = re.compile(
    r"\b(?:house|home|living\s+area|liv\.?\s+area|twin|row(?:[\s-]?house|[\s-]?home)?|"
    r"ranch|duplex|property|building|bldg|stor(?:y|ies|ey))\b",
    re.I,
)


def _parse_roof_sf(job: str) -> Optional[float]:
    """Explicit roof / footprint sf. Beats living÷stories when present."""
    text = job or ""
    patterns = (
        (r"roof[^\d.;!?\n]{0,20}(\d{1,3}(?:,\d{3})+|\d{3,5})\s*(?:sf|sq\.?\s*ft\.?|sq\.?)", True),
        (r"(\d{1,3}(?:,\d{3})+|\d{3,5})\s*(?:sf|sq\.?\s*ft\.?|sq\.?)([^.;!?\n]{0,20})roof", False),
        (r"footprint[^\d.;!?\n]{0,20}(\d{1,3}(?:,\d{3})+|\d{3,5})", False),
    )
    for pat, check_after in patterns:
        for m in re.finditer(pat, text, re.I):
            if check_after:
                after_seg = re.match(r"[^.,;!?\n]{0,24}", text[m.end():]).group(0)
                if _ROOF_SF_DWELLING.search(after_seg):
                    continue
            if m.lastindex and m.lastindex >= 2 and _ROOF_SF_DWELLING.search(m.group(2)):
                continue
            n = float(m.group(1).replace(",", ""))
            if 200 <= n <= 8000:
                return n
    return None


def _roof_qty(job: str, living: float) -> float:
    """Roof ≈ one floor: explicit roof/footprint sf, else living÷stories if 2+."""
    explicit = _parse_roof_sf(job)
    if explicit:
        return explicit
    stories = _parse_stories(job)
    if stories is not None and stories >= 2:
        return max(200.0, float(round(float(living) / stories)))
    return float(living)


def _job_includes_basement_systems(job: str) -> bool:
    """Unfinished basement usually not in OPA living; True when job includes it."""
    text = job or ""
    if re.search(
        r"no basement|skip basement|basement later|above-grade only|not the basement",
        text,
        re.I,
    ):
        return False
    return bool(re.search(
        r"wire(?:d)? basement|basement (?:rewire|wired|electric|re-?pipe|plumbing)|"
        r"includ(?:e|es|ed|ing)(?: the)? basement|"
        r"rewire.{0,40}basement|basement.{0,40}rewire|"
        r"re-?pipe.{0,40}basement|basement.{0,40}re-?pipe|"
        r"full house.{0,24}basement|"
        r"basement too|\band basement\b|basement (?:is )?included|"
        r"\+\s*basement|with basement|plus basement",
        text,
        re.I,
    ))


def _job_includes_basement_plumbing(job: str) -> bool:
    """Re-pipe only bumps when basement plumbing is in scope, not electric-only."""
    if not _job_includes_basement_systems(job):
        return False
    text = job or ""
    return bool(re.search(
        r"basement (?:re-?pipe|plumbing)|plumbing.{0,24}basement|"
        r"re-?pipe.{0,40}basement|basement.{0,40}re-?pipe|"
        r"re-?pipe.{0,40}includ(?:e|es|ed|ing).{0,20}basement",
        text,
        re.I,
    ))


def _parse_basement_sf(job: str) -> Optional[float]:
    text = job or ""
    patterns = (
        r"basement[^\d.\n]{0,24}(\d{1,3}(?:,\d{3})+|\d{3,4})\s*(?:sf|sq)",
        r"(\d{1,3}(?:,\d{3})+|\d{3,4})\s*(?:sf|sq)[^\n.]{0,20}basement",
    )
    for pat in patterns:
        m = re.search(pat, text, re.I)
        if not m:
            continue
        n = float(m.group(1).replace(",", ""))
        if 200 <= n <= 4000:
            return n
    return None


def _basement_is_finished(job: str) -> bool:
    """Finished / future-living basement is a full floor. Unfinished default is 0.5."""
    text = job or ""
    if re.search(
        r"unfinished|open joists|rough basement|storage basement",
        text,
        re.I,
    ):
        return False
    return bool(re.search(
        r"finished basement|finish(?:ing)? the basement|future living|"
        r"livable basement|basement.{0,24}(?:finished|livable|future living)",
        text,
        re.I,
    ))


def _basement_floor_factor(job: str) -> float:
    return 1.0 if _basement_is_finished(job) else 0.5


def _one_floor_sf(job: str, living: float) -> float:
    """One-floor footprint: living ÷ stories when 2+, else living (same idea as roof)."""
    stories = _parse_stories(job)
    if stories is not None and stories >= 2:
        return max(200.0, float(round(float(living) / stories)))
    return float(living)


def _round_living_sf(n: float) -> float:
    return float(int(float(n) + 0.5))


def _systems_qty(job: str, living: float, kind: Optional[str]) -> float:
    """Rewire/re-pipe: unfinished basement = 0.5 floor; finished = full floor."""
    include = (
        _job_includes_basement_plumbing(job)
        if kind == "repipe"
        else _job_includes_basement_systems(job)
    )
    if not include:
        return float(living)
    factor = _basement_floor_factor(job)
    bsf = _parse_basement_sf(job)
    extra = (bsf * factor) if bsf else (_one_floor_sf(job, living) * factor)
    return _round_living_sf(float(living) + extra)


def _qty_for_living_sf_kind(job: str, living: float, kind: Optional[str]) -> float:
    if kind in {"roof", "roof_coat"}:
        return _roof_qty(job, living)
    if kind in {"rewire", "repipe"}:
        return _systems_qty(job, living, kind)
    return float(living)


def _systems_include_note(job: str, living: float, qty: float, kind: str) -> str:
    if abs(qty - living) < 0.5:
        return ""
    label = "Rewire" if kind == "rewire" else "Re-pipe"
    factor = _basement_floor_factor(job)
    grade = "finished full floor" if factor >= 1.0 else "unfinished 0.5 floor"
    bsf = _parse_basement_sf(job)
    if bsf:
        return (
            f"{label} includes basement ({grade}; {bsf:g} sf × {factor:g} → qty {qty:g}). "
            "Roof stays footprint."
        )
    return (
        f"{label} includes basement ({grade} → qty {qty:g}). Roof stays footprint."
    )


_DESC_UNFINISHED_BASEMENT = (
    " — incl. unfinished basement (qty is blended allowance, not OPA living sf)"
)
_DESC_FINISHED_BASEMENT = (
    " — incl. finished basement (qty is blended allowance, not OPA living sf)"
)
_DESC_ROOF_FOOTPRINT = " — roof footprint (not full living sf)"


def _tag_living_sf_description(
    desc: str, job: str, living: float, qty: float, kind: Optional[str]
) -> str:
    """Customer-visible qty explanation (notes do not print on Estimate/Invoice)."""
    base = str(desc or "").rstrip()
    if abs(float(qty) - float(living)) < 0.5:
        return base
    low = base.lower()
    if kind in {"rewire", "repipe"}:
        if "blended allowance" in low or "unfinished basement" in low or "finished basement" in low:
            return base
        tag = _DESC_FINISHED_BASEMENT if _basement_is_finished(job) else _DESC_UNFINISHED_BASEMENT
        return base + tag
    if kind in {"roof", "roof_coat"}:
        if "roof footprint" in low or "not full living" in low:
            return base
        return base + _DESC_ROOF_FOOTPRINT
    return base


def _roof_footprint_note(job: str, living: float, qty: float) -> str:
    if abs(qty - living) < 0.5:
        return ""
    if _parse_roof_sf(job):
        return f"Roof {qty:g} sf from job (not full living {living:g})."
    stories = _parse_stories(job)
    if stories and stories >= 2:
        return (
            f"Roof footprint ≈ living_sf ÷ {int(stories)} stories "
            f"({qty:g}, not full living {living:g})."
        )
    return f"Roof footprint {qty:g} sf (not full living {living:g})."


def _is_living_sf_line(desc: str, unit: str = "") -> bool:
    if str(unit or "").lower() == "living_sf":
        return True
    d = (desc or "").lower().replace("–", "-")
    return bool(re.search(
        r"whole[-\s]?house\s+rewire|\brewire\b|"
        r"silver\s+roof|silver\s+coat|aluminum\s+coat|roof\s+coat|silver\s+the\s+roof|"
        r"roof\s+tear-?off|tear-?off\s+.*\broof\b|"
        r"major\s+supply\s+rework|re-?pipe\s+house",
        d,
    ))


def _living_sf_kind(desc: str) -> Optional[str]:
    d = (desc or "").lower().replace("–", "-")
    if re.search(r"rewire|whole[-\s]?house\s+electric", d):
        return "rewire"
    if re.search(
        r"silver\s+roof|silver\s+(?:\/\s*)?aluminum|aluminum\s+coat|silver\s+coat|"
        r"roof\s+coat|silver\s+the\s+roof|coat the roof",
        d,
    ):
        return "roof_coat"
    if re.search(r"roof\s+tear-?off|tear-?off\s+.*\broof\b|new\s+roof", d):
        return "roof"
    if re.search(r"re-?pipe|major\s+supply\s+rework", d):
        return "repipe"
    return None


_LIVING_SF_SPECS = (
    (
        "rewire",
        r"rewire|whole[-\s]?house electric",
        r"no rewire|without rewire",
        ("whole-house rewire",),
    ),
    (
        "roof",
        r"roof\s+tear-?off|tear-?off.{0,24}roof|"
        r"(?:new|replace)\s+"
        r"(?:(?:the|a|an|old|existing|full|entire|whole|main|house|home|flat|low[-\s]?slope|pitched|sloped|steep|"
        r"shingled?|asphalt|architectural|3[-\s]?tab|rubber|epdm|tpo|torch[-\s]?down|modified(?:\s+bitumen)?|"
        r"rolled|metal|standing[-\s]?seam|slate|tin|tar|gravel)\s+){0,4}"
        r"roof(?![\s-]*(?:lines?|edges?|vents?|caps?|jacks?|drains?|flashing|boots?|hatch(?:es)?|leaks?|coat(?:ing)?)\b)",
        r"no (?:new )?(?:(?:flat|shingled?|asphalt|rubber|metal|pitched)\s+)?roof|"
        r"without (?:a )?(?:new )?(?:(?:flat|shingled?|asphalt|rubber|metal|pitched)\s+)?roof|"
        r"silver coat|aluminum coat|silver the roof|coat the roof|roof coat",
        ("roof tear-off",),
    ),
    (
        "roof_coat",
        r"silver\s+roof|silver coat|aluminum coat|silver the roof|coat the roof|roof coat|"
        r"silver\s*/\s*aluminum",
        r"no (?:silver|aluminum) coat|without (?:silver|aluminum) coat|no silver roof",
        ("roof silver", "aluminum coat"),
    ),
    (
        "repipe",
        r"re-?pipe|major supply rework|\bpex\b",
        r"no re-?pipe|without re-?pipe|\bno pex\b|\bwithout pex\b",
        ("major supply rework",),
    ),
)


_REPIPE_WORD = re.compile(
    r"\bre-?\s?pip\w*|\bpex(?:-?[ab])?\b|\bmajor\s+supply\s+rework\b", re.I
)
_REPIPE_CLAUSE_SPLIT = re.compile(
    r",|\bbut\b|\band\b(?=\s+(?:don['’]?t|do\s+not|dont|no\b|not\b|never\b|keep\w*|leav\w+|skip\w*|"
    r"exclud\w*|re-?\s?pip\w*|install\w*|replac\w*|new\b|run\w*|add\w*|remov\w*|demo\w*|paint\w*|rewir\w*|wir\w*))",
    re.I,
)
_REPIPE_DISQUALIFY = re.compile(
    r"\b(?:no|without|skip\w*|exclud(?:e|ed|ing)?|omit(?:ted|ting)?)\s+"
    r"(?:(?:the|a|an|any|new|old|existing|full|whole[\s-]?house|full[\s-]?house|house|home|supply|water\s+supply|water\s+heater|pex|copper)\s+)*"
    r"(?:re-?\s?pip\w*|pex(?:-?[ab])?|major\s+supply\s+rework)\b|"
    r"\b(?:do\s+not|don['’]?t|dont|not|never)\s+"
    r"(?:(?:do|doing|need|want|include|including|touch|touching|perform|install\w*|replac\w*|run(?:ning)?)\s+)?"
    r"(?:(?:the|a|an|any|new|full|whole[\s-]?house|house|home|supply|water\s+heater)\s+)*"
    r"(?:re-?\s?pip\w*|pex(?:-?[ab])?|major\s+supply\s+rework)\b|"
    r"\b(?:keep\w*|leav\w+|retain\w*|existing|old|current|original|previous|prior|recent|older)\s+"
    r"(?:(?:the|a|an|our|this|that|full|whole[\s-]?house|full[\s-]?house|house|home|supply|water\s+supply|pex|copper|water\s+heater)\s+)*"
    r"(?:re-?\s?pip\w*|pex(?:-?[ab])?|major\s+supply\s+rework)\b|"
    r"\b(?:re-?\s?pip\w*|pex(?:-?[ab])?|major\s+supply\s+rework)\b[^.;!\n]{0,36}"
    r"\b(?:stays?|staying|remains?|remaining|was\s+done|were\s+done|is\s+done|already\s+done|already\s+completed|"
    r"done\s+(?:last|in|by|already|previously|years?|months?)|completed|finished|"
    r"by\s+others|by\s+(?:the\s+)?(?:owner|plumber|customer|seller|previous)|in\s+place|"
    r"already\s+(?:in|there|installed|updated|replaced|new)|"
    r"excluded|not\s+included|not\s+needed|not\s+in\s+scope|out\s+of\s+scope|later|deferred)\b|"
    r"\b(?:already|previously|recently|just)\s+"
    r"(?:re-?\s?piped|(?:got|had|did|done|finished|completed)\s+(?:a\s+|the\s+|an\s+)?(?:(?:full|whole[\s-]?house|new|pex|copper|supply)\s+)*re-?\s?pip\w*|installed\s+pex)\b|"
    r"\b(?:had|has|have|got|did|finished|completed|saw|noticed)\s+"
    r"(?:a\s+|the\s+|an\s+|our\s+)?(?:(?:full|whole[\s-]?house|new|recent|pex|copper|supply|water\s+heater)\s+)*(?:re-?\s?pip\w*|pex(?:-?[ab])?)\b|"
    r"\b(?:last\s+time|last\s+(?:year|month|week)|back\s+in\s+\d{4})\b|"
    r"\bnot\s+in\s+scope\s*:?[^\n]{0,80}\b(?:re-?\s?pip\w*|pex(?:-?[ab])?)\b|"
    r"\b(?:ask(?:ing)?\s+about|what\s+about|how\s+much\s+(?:for|to|is)|price\s+(?:for|to|of)|"
    r"cost\s+(?:for|to|of)|quote\s+for|wondering\s+about|thinking\s+about|maybe|consider(?:ing)?|optional(?:ly)?|"
    r"if\s+(?:we|they|you)\s+(?:do\s+(?:a\s+)?)?re-?\s?pip\w*)\b",
    re.I,
)
_REPIPE_VERB_ASK = re.compile(
    r"\bre-?\s?pip(?:e|ing)\s+(?:(?:the|a|an|all|this|that|our|entire|whole|full|new|existing|old|up\s+to)\s+)*"
    r"(?:it|house|home|building|unit|property|twin|row\s*home|water\s*heater|heater|wh|boiler|"
    r"bath(?:room)?s?|kitchen|basement|laundry|suppl(?:y|ies)(?:\s+lines?)?|water\s+(?:supply|lines?)|"
    r"hot|cold|plumbing|lines?|pipes?|copper|galvanized|in\s+pex|with\s+(?:pex|copper|\d+|new|a\s+new)|"
    r"\d+(?:\.\d+)?\s*-?\s*(?:lf|lin(?:ear)?\.?\s*(?:ft|feet|foot)|ft|feet|foot|'))\b|"
    r"\bre-?\s?pip(?:e|ing)\s*\+\s*(?:basement|house|home|supply|pex)\b",
    re.I,
)
_REPIPE_NOUN_ASK = re.compile(
    r"\b(?:install\w*|replac\w*|need(?:s|ed|ing)?|want(?:s|ed|ing)?|do(?:ing)?|perform\w*|add(?:s|ed|ing)?|"
    r"includ(?:e|es|ing)|run(?:ning)?|new|full(?:[\s-]house)?|whole[\s-]?(?:house|home)|complete|total|short)\s+"
    r"(?:(?:a|an|the|full|whole[\s-]?house|full[\s-]?house|house|home|supply|water\s+supply|water\s+heater|pex|copper|new)\s+)*"
    r"re-?\s?pip(?:e|ing)\b|"
    r"(?<!\bthe\s)(?<!\ba\s)(?<!\ban\s)\b(?:pex|copper|supply|water\s+supply|basement|water\s+heater)\s+re-?\s?pip(?:e|ing)\b|"
    r"\b\d+(?:\.\d+)?\s*-?\s*(?:lf|lin(?:ear)?\.?\s*(?:ft|feet|foot)|ft|feet|foot|'|sf|sq\.?\s*ft)\s+"
    r"(?:of\s+)?(?:(?:new|full|pex|copper|supply|water\s+heater)\s+)*re-?\s?pip(?:e|ing)\b|"
    r"\bre-?\s?pip(?:e|ing)\b[^.;!?\n]{0,20}\b\d+(?:\.\d+)?\s*-?\s*(?:lf|lin(?:ear)?\.?\s*(?:ft|feet|foot)|ft|feet|foot|')\b",
    re.I,
)
_REPIPE_PEX_ASK = re.compile(
    r"\b(?:run(?:ning)?|install\w*|replac\w*|re-?\s?pip\w*|convert\w*|upgrad\w*|switch\w*|chang\w*|pull(?:ing)?|"
    r"add(?:s|ed|ing)?|need(?:s|ed|ing)?|new|full(?:[\s-]house)?|whole[\s-]?(?:house|home))\s+"
    r"(?:(?:to|all|the|a|an|supply|water|lines?|plumbing|house|home|with|in)\s+){0,3}pex(?:-?[ab])?\b",
    re.I,
)
_REPIPE_SYSTEMS_LIST_CTX = re.compile(
    r"\b(?:whole[\s-]?house\s+rewire|rewire|roof\s+tear[\s-]?off|200\s*-?\s*a(?:mp)?|panel\s+upgrade|"
    r"service\s+upgrade|heavy\s+cleanout|systems?\s+only|rough\s+mep)\b",
    re.I,
)


def job_asks_for_repipe(job: str) -> bool:
    """Single shared check ( step 2): does this job ask for a re-pipe (whole-house or water-heater)
 or a PEX supply run?

 Requires an ask (re-pipe as a verb on a target, an ask verb / scope qualifier before the noun,
 a stated length/count, major supply rework, an active PEX ask, or a bare item inside an active
 systems scope list). Returns False for bare noun mentions, negations, kept/existing/already-done
 mentions, by-others mentions, and questions ("the re-pipe was done last year", "no re-pipe",
 "existing re-pipe", "re-pipe by others", "ask about re-pipe?").
 """
    raw = job or ""
    if not raw.strip() or not _REPIPE_WORD.search(raw):
        return False
    text = _scope.strip_negated_finish_phrases(raw)
    if not _REPIPE_WORD.search(text):
        return False
    for sent in re.split(r"(?<=[.!?])\s+|\n+|;+", text):
        s = sent.strip()
        if not s or not _REPIPE_WORD.search(s):
            continue
        if s.endswith("?"):
            continue
        has_systems_ctx = bool(_REPIPE_SYSTEMS_LIST_CTX.search(s))
        for clause in _REPIPE_CLAUSE_SPLIT.split(s):
            c = clause.strip()
            if not c or not _REPIPE_WORD.search(c):
                continue
            if _REPIPE_DISQUALIFY.search(c):
                continue
            if (
                _REPIPE_VERB_ASK.search(c)
                or _REPIPE_NOUN_ASK.search(c)
                or _REPIPE_PEX_ASK.search(c)
                or re.search(r"\bmajor\s+supply\s+rework\b", c, re.I)
            ):
                return True
            if has_systems_ctx and re.fullmatch(r"[-+•*\s]*re-?\s?pipe[.\s!]*", c, re.I):
                return True
    return False


def _job_wants_living_sf(job: str, kind: str) -> bool:
    text = _scope.strip_negated_finish_phrases(job or "")
    # (11:38 AM ET): a short re-pipe at the water heater is its own $N line (a HOLD over 5 lf), never
    # the whole-house re-pipe by living sf.
    if kind == "repipe":
        typed = _CURRENT_TYPED_JOB.get() or raw_job_text(job or "")
        if water_heater_plumbing_ask(_CURRENT_TYPED_JOB.get() or job or "") in {"short", "over"}:
            return False
        # step 2 + single shared check (repipe_named_positively delegates to job_asks_for_repipe)
        return job_asks_for_repipe(job or "") and repipe_named_positively(typed)
    if kind == "rewire":
        rewire_text = _scope.strip_excluded_item_clauses(
            text, r"\bre-?wir(?:e|ed|ing)\b|\bwhole[-\s]?house\s+electric(?:al)?\b"
        )
        return bool(re.search(r"rewire|whole[-\s]?house electric", rewire_text, re.I))
    for name, want, refuse, _needles in _LIVING_SF_SPECS:
        if name != kind:
            continue
        if re.search(refuse, text, re.I):
            return False
        return bool(re.search(want, text, re.I))
    return False


def _strip_room_size_hold(items: list, job: str) -> list:
    """Room-size HOLD must not sit beside Heavy + dumpsters / living_sf lines."""
    if not _is_package_allowance_job(job, items) and not _full_home_cleanout_tier(job, items):
        if not any(
            _is_living_sf_line(str((r or {}).get("description") or ""), str((r or {}).get("unit") or ""))
            for r in items
        ):
            return items
    return [
        r for r in items
        if not re.match(
            r"HOLD\s*[—-]\s*need room size",
            str((r or {}).get("description") or ""),
            re.I,
        )
    ]


def _roof_tearoff_style(text: str) -> Optional[str]:
    """'shingles' or 'flat' when the text names a roof style. None if unspecified."""
    t = text or ""
    if re.search(r"\bshingles?\b|asphalt\s+shingles?|architectural\s+shingles?", t, re.I):
        return "shingles"
    if re.search(
        r"\bflat\b|low[-\s]?slope|row[-\s]?house|row\s+home|philly\s+row|\brow\b",
        t,
        re.I,
    ):
        return "flat"
    return None


def _card_find_roof_tearoff(
    rc: Optional[dict], job: str = "", row_desc: str = ""
) -> Optional[dict]:
    """Pick flat vs shingles. A named row wins. Unspecified or row-home → flat.

 Shop and Philly cards both have flat and shingles. A miss still falls
 back to any tear-off line.
 """
    style = _roof_tearoff_style(row_desc) or _roof_tearoff_style(job) or "flat"
    if style == "shingles":
        card = _card_find(rc, "roof tear-off", "shingle")
    else:
        card = _card_find(rc, "roof tear-off", "flat")
    if card:
        return card
    return _card_find(rc, "roof tear-off")


def _apply_living_sf_qty(job: str, items: list, rc: Optional[dict]) -> list:
    """Qty = stated living sf on rewire / roof / re-pipe lines."""
    living = _parse_living_sf(job)
    if not living:
        out: list = []
        need_hold = any(
            _job_wants_living_sf(job, kind) for kind, _w, _r, _n in _LIVING_SF_SPECS
        )
        for row in items:
            desc = str((row or {}).get("description") or "")
            unit = str((row or {}).get("unit") or "")
            if not _is_living_sf_line(desc, unit):
                out.append(row)
                continue
            try:
                qty_now = float(row.get("quantity") or 0)
            except (TypeError, ValueError):
                qty_now = 0.0
            if qty_now <= 1:
                need_hold = True
                continue
            out.append(row)
        if need_hold:
            out.append({
                "description": "HOLD — need living sf (e.g. 1242)",
                "quantity": 1,
                "unit": "ls",
                "unit_price": 0.0,
                "total": 0.0,
                "notes": "OPA / stated living area for rewire, roof, re-pipe. Not a single-room LxW.",
            })
        return out
    out: list = []
    seen_living_kinds: set[str] = set()
    for row in items:
        desc = str((row or {}).get("description") or "")
        unit = str((row or {}).get("unit") or "")
        if not _is_living_sf_line(desc, unit):
            out.append(row)
            continue
        kind = _living_sf_kind(desc)
        # Model sometimes emits the same trade twice (e.g. two re-pipe lines).
        # Keep the first; package rules already price from the card.
        if kind and kind in seen_living_kinds:
            continue
        if kind:
            seen_living_kinds.add(kind)
        card = None
        low = desc.lower()
        if "rewire" in low:
            card = _card_find(rc, "whole-house rewire")
        elif kind == "roof_coat":
            card = _card_find(rc, "roof silver")
        elif "roof tear" in low:
            card = _card_find_roof_tearoff(rc, job, desc)
        elif "re-pipe" in low or "supply rework" in low:
            card = _card_find(rc, "major supply rework")
        qty = _qty_for_living_sf_kind(job, living, kind)
        if kind in {"roof", "roof_coat"}:
            note = _roof_footprint_note(job, living, qty)
        elif kind in {"rewire", "repipe"}:
            note = _systems_include_note(job, living, qty, kind)
        else:
            note = ""
        desc = _tag_living_sf_description(desc or (card or {}).get("item") or "", job, living, qty, kind)
        if card:
            line = _line(card, qty, description=desc, extra_notes=note)
            out.append(line)
        else:
            line = dict(row)
            line["description"] = desc
            line["quantity"] = qty
            line["unit"] = "living_sf"
            if note:
                line["notes"] = (str(line.get("notes") or "") + " " + note).strip()
            try:
                line["total"] = round(float(line.get("unit_price") or 0) * qty, 2)
            except (TypeError, ValueError):
                pass
            out.append(line)
    if _job_wants_living_sf(job, "roof_coat"):
        out = [
            r for r in out
            if _living_sf_kind(str((r or {}).get("description") or "")) != "roof"
        ]
    present = {
        _living_sf_kind(str((r or {}).get("description") or ""))
        for r in out
    }
    wanted = [kind for kind, _w, _r, _n in _LIVING_SF_SPECS if _job_wants_living_sf(job, kind)]
    if _job_wants_living_sf(job, "roof_coat"):
        wanted = [k for k in wanted if k != "roof"]
    for kind in wanted:
        if kind in present:
            continue
        if kind == "roof":
            card = _card_find_roof_tearoff(rc, job)
        else:
            needles = next(n for k, _w, _r, n in _LIVING_SF_SPECS if k == kind)
            card = _card_find(rc, *needles)
        if card:
            qty = _qty_for_living_sf_kind(job, living, kind)
            if kind in {"roof", "roof_coat"}:
                note = _roof_footprint_note(job, living, qty)
            elif kind in {"rewire", "repipe"}:
                note = _systems_include_note(job, living, qty, kind)
            else:
                note = ""
            desc = _tag_living_sf_description(str(card.get("item") or ""), job, living, qty, kind)
            out.append(_line(card, qty, description=desc, extra_notes=note))
    return out


def _is_package_allowance_job(job: str, items: Optional[list] = None) -> bool:
    """Package/allowance scope (systems / full-home packages / sized cleanout) — never needs LxW."""
    if _full_home_cleanout_tier(job, items):
        return True
    if job_asks_for_repipe(job or ""):
        return True
    if re.search(
        r"systems?(?:\s*/\s*mep|\s+only|\s*/\s*rough)?|rough\s*mep|mep\s+only|"
        r"whole-house rewire|roof tear|gas boiler|"
        r"full.?home|heavy cleanout|light cleanout|medium cleanout|\bhoarder\b",
        job or "",
        re.I,
    ):
        return True
    for row in items or []:
        unit = str((row or {}).get("unit") or "").lower()
        if unit in {"package", "allowance", "living_sf"}:
            return True
    return False


def _is_full_home_systems_only(job: str) -> bool:
    """Systems / rough MEP only: rewire/roof/heat/cleanout without framing, rock, or paint.

 Shape words (systems / rough MEP / MEP only) count. Negated finish words
 ("no drywall", "not a gut") do NOT disqualify. Bare Phase numbers are ignored.
 """
    return _scope.parse_scope_flags(job or "").systems_only


_WHOLE_HOUSE_WORDS_RE = re.compile(
    r"\bwhole(?:[ -])?house\b|\bentire house\b|\bfull house\b|\bwhole(?:[ -])?home\b", re.I
)


def _whole_house_paint_only(job: str) -> bool:
    """A whole-house job that is only paint ("Whole house repaint 1400 sf"). Renovation words keep the template."""
    import trade_synonyms as _trade_synonyms

    text = _trade_synonyms.canonical_trade_words(job or "").lower()
    if not _WHOLE_HOUSE_WORDS_RE.search(text):
        return False
    if re.search(r"renovat|remodel|rehab|\bgut\b|\bfinish(?:ed|ing)?\s+(?:the\s+)?basement", text):
        return False
    return bool(_paint_mat.is_paint_only_job(text))


def _is_area_reno(job: str) -> bool:
    """Finished basement or renovation of a large area. Not a lone 'epoxy floor' / kitchen punch.

 Systems / rough MEP-only jobs are never area renos, even if they say full home / not a gut.
 Gutter sentences are not area words ('gutters' is not 'gut'; 'second floor' / 'whole house' there is the eave).
 """
    text = _strip_gutter_sentences(job or "").lower()
    if _is_full_home_systems_only(job):
        return False
    # (7:48 PM ET), a Full home rule kept on the one card: on a systems job whose rewire / re-pipe
    # includes the basement, "finished basement / future living basement" is the basement's state (it sets the
    # basement floor factor), not a basement to build. Framing, sheetrock or "finish the basement" keep the template.
    if _job_includes_basement_systems(job) and not re.search(
            r"\bfram\w*|\bsheet\s?rock|\bdrywall|\bbuild\w*|\bfinish(?:ing)?\s+(?:the\s+|a\s+)?basement\b|\bbasement\s+finish", text):
        return False
    if re.search(
        r"\b(finish|finished|finishing)\b.{0,40}\bbasement\b|"
        r"\bbasement\b.{0,40}\b(finish|finished|living area)\b|"
        r"finished basement|finish basement",
        text,
    ):
        return True
    if re.search(r"\b(epoxy|lvp|lvt|hardwood|tile)\s+floor\b", text) and not re.search(
        r"renovat|remodel|rehab|gut|whole floor|entire floor|full floor", text
    ):
        return False
    if re.search(r"\b(whole|entire|full|complete)\s+floor\b", text):
        return True
    if re.search(r"\b(first|1st|second|2nd|third|3rd|main|ground)\s+floor\b", text) and re.search(
        r"renovat|remodel|rehab|gut|finish", text
    ):
        return True
    if re.search(r"\bfloor\s+(renovat|remodel|rehab)", text):
        return True
    # "Whole-house rewire" / "whole-house repipe" uses "whole-house" to qualify a system trade,
    # not to ask for the framing/sheetrock/insulation renovation template.
    whole_house_text = re.sub(
        r"\b(?:whole(?:[ -])?house|entire\s+house|full\s+house|whole(?:[ -])?home)\s+"
        r"(?:rewir\w*|re-?pip\w*|electric(?:al)?|plumbing)\b",
        " ",
        text,
    )
    if re.search(r"\bwhole(?:[ -])?house\b|\bentire house\b|\bfull house\b|\bwhole(?:[ -])?home\b", whole_house_text):
        # a full-house repaint is paint. It does not get the framing / sheetrock / insulation template.
        return not _whole_house_paint_only(text)
    if re.search(r"renovat|remodel|rehab", text):
        if _cabinets_only_kitchen_remodel(text):
            return False
        area = _large_area_sf(text)
        if area is not None and area >= 400:
            return True
    return False


# (10:49 PM ET): "Kitchen remodel with hang and set plus one more job (new floor, moving the sink
# plumbing, or countertop and backsplash) = $N plus that job's line, the old Full home way. NOT General's
# whole-house template." So only the template's own work (framing, sheetrock, insulation) or another room keeps it.
_AREA_TRADE_WORDS = re.compile(
    r"(?i)\bfram\w*|(?<!to )(?<!to the )\bstuds?\b|\bsheet\s?rock\w*|\bdrywall\w*|\binsulat\w*|\bbatts?\b|"
    # (6:02 AM ET): "'Gut the kitchen' with hang and set prices like 'Demo the old kitchen' ($N plus
    # the demo line)... Don't send it to the whole-house template." So a gut is not a template word; a gut of the
    # house or a floor, or of another room (the room words here), still is.
    r"\bbasement\b|\bbath(?:room)?s?\b|\bbedrooms?\b|\bpartitions?\b|\bsoffits?\b|"
    r"\b(?:whole|entire|full)\s+(?:house|home|floor)\b|\bgut\w*\s+(?:(?:the|this|our)\s+)?(?:house|home|(?:\w+\s+)?floor)\b")


def _cabinets_only_kitchen_remodel(job: str) -> bool:
    """(7:48 PM ET): "Kitchen remodel. Hang and set 12 cabinets. Living area 1400 sf." is a
 cabinets-only job: the $N hang and set. The house's living area is not a room to frame, rock and insulate.
 Any other trade word (framing, sheetrock, paint, floor, a second room) keeps the area template."""
    text = job or ""
    # ET review of ca457b4: the same scope typed differently is the same job. The kitchen is remodeled ("kitchen
    # remodel", "remodel / renovate / rehab the kitchen"), the cabinets are installed ("hang and set", "install 12 new
    # cabinets", "new kitchen cabinets"), and the sf is the house's ("living area 1400 sf", "1400 sf living", "1400 sf").
    if not re.search(r"(?i)\bkitchen\s+(?:remodel\w*|renovation|rehab)\b|"
                     r"\b(?:remodel\w*|renovat\w*|rehab\w*)\s+(?:(?:the|our|my|this|a)\s+)?kitchen\b", text):
        return False
    if not job_asks_for_cabinets(text):
        return False
    return not _AREA_TRADE_WORDS.search(text)


def _reno_floor_sf(job: str) -> Optional[float]:
    if not _is_area_reno(job):
        return None
    return _large_area_sf((job or "").lower())


def _demo_excluded(job: str) -> bool:
    """Shared demo-exclusion check (reuses job_reader._NO_DEMO_PAT)."""
    try:
        import job_reader as _jr
        return bool(re.search(_jr._NO_DEMO_PAT, job or "", re.I))
    except Exception:
        return bool(
            re.search(
                r"\b(?:no|without|skip(?:ping)?|exclud(?:e|ing))\s+(?:the\s+|any\s+)?(?:demo(?:lition)?|tear[\s-]?out)\b|"
                r"\b(?:don['’]?t|dont|do\s+not|not)\s+(?:do(?:ing)?|include|want|need)\s+(?:the\s+|any\s+)?(?:demo(?:lition)?|tear[\s-]?out)\b|"
                r"\bdemo(?:lition)?\s+(?:none|excluded|by\s+others?)\b|\bnothing to demo\b|"
                r"\bnothing torn out\b|\baren'?t tearing|\bnothing to rip(?:\s+out)?\b|\bclean[\s-]?outs?\s+only\b",
                job or "",
                re.I,
            )
        )


def _stripped_dump_demo_text(job: str) -> str:
    text = (job or "").lower()
    text = re.sub(
        r"\b(?:don['’]?t|dont|do\s+not|not)\s+(?:do(?:ing)?|include|want|need)\s+(?:the\s+|any\s+)?(?:dump|dumpster|demo(?:lition)?|tear[\s-]?out)\b",
        " ",
        text,
    )
    return re.sub(
        r"\b(?:no|without|skip(?:ping)?|exclud(?:e|ing))\s+(?:the\s+|any\s+)?(?:dump|dumpster|demo(?:lition)?|tear[\s-]?out)\b",
        " ",
        text,
    )


def _mentions_dump(job: str) -> bool:
    text = _stripped_dump_demo_text(job)
    # Named appliance haul is Haul away old appliance, not Haul to dump (conflict 44).
    _appl = (
        r"oven|appliance|fridge|refrigerator|washer|dryer|range|cooktop|"
        r"dishwasher|microwave"
    )
    text = re.sub(
        r"(?:get rid of|take away|haul(?:ing)?\s+away|haul(?:ing)?\s+out).{0,40}"
        rf"(?:old\s+)?(?:{_appl})",
        " ",
        text,
        flags=re.I,
    )
    text = re.sub(
        rf"(?:old\s+)?(?:{_appl})\s*(?:\([^)]*haul[^)]*\)|(?:hauled|haul)\s+away)",
        " ",
        text,
        flags=re.I,
    )
    if re.search(
        rf"haul away (?:the )?(?:old )?(?:{_appl})|get rid of (?:the )?old",
        job or "",
        re.I,
    ) and not re.search(r"haul to (?:the )?dump|dump loads?|dumps?\b|dumpster", job or "", re.I):
        return False
    return bool(re.search(
        r"haul(?:ing)?\s+to\s+(?:the\s+)?dump|"
        # Past tense "hauled away" counts (loads of junk hauled away → Haul to dump).
        r"haul(?:ed|ing)?\s+away|"
        r"take\s+to\s+(?:the\s+)?dump|"
        r"dump\s+runs?|"
        r"dump\s+trips?|"
        r"dump\s+loads?|"
        r"dump\s+fee|"
        r"\bdumpster\b|"
        r"\bdumps?\b|"
        r"loads?\s+(?:of\s+)?(?:(?:\w+\s+){0,2})?(?:trash|junk|debris)|"
        r"(?:trash|junk|debris).{0,24}dump|"
        r"(?:trash|junk|debris).{0,24}haul(?:ed|ing)?\s+away|"
        r"trips?\s+(?:to\s+(?:the\s+)?)?dump",
        text,
    ))


def _mentions_remove_class(job: str) -> bool:
    """Remove/rip/tear-out of named items. Alone is not demo; with dump it is."""
    if re.search(
        r"\bno\s+(?:demo(?:lition)?|remove|tear[\s-]?out|rip(?:\s+out)?)\b|"
        r"\bnothing to (?:demo|remove|rip|tear)\b|"
        r"\bclean[\s-]?outs?\s+only\b",
        job or "",
        re.I,
    ):
        return False
    return bool(
        re.search(
            r"\b(?:remove|removing|removed)\b|"
            r"\btear[\s-]?outs?\b|"
            r"\brip(?:ping)?\s+(?:\w+\s+){0,3}out\b|"
            r"\bstrip(?:ping)?\s+(?:out\b|(?:(?:the|a|an)\s+)?(?:room|kitchen|bath|basement))|"
            r"\bcomes?\s+out\b",
            job or "",
            re.I,
        )
    )


def _mentions_demo(job: str) -> bool:
    if _demo_excluded(job):
        return False
    # Remove/rip/tear-out + dump/load named → Demolition labor (dump incl), not haul.
    if _mentions_remove_class(job) and _mentions_dump(job):
        return True
    try:
        import job_reader as _jr
        return _jr._job_has_demo_verb(job or "")
    except Exception:
        text = _stripped_dump_demo_text(job)
        return bool(
            re.search(
                r"\bdemo(?:lition)?\b|\btear[\s-]?out\b|\bgutting\b|\bgut\b|"
                r"\brip(?:ping)?\s+(?:\w+\s+){0,3}out\b|"
                r"\bstrip(?:ping)?\s+(?:(?:the|a|an)\s+)?(?:room|kitchen|bath|basement)|"
                r"\bknock(?:ing)?\s+out\b|"
                r"\bto\s+(?:the\s+)?studs\b",
                text,
            )
        )


def _mentions_dump_haul(job: str) -> bool:
    """True if dump and/or demo labor should be billed. Dump and demo are separate lines."""
    return _mentions_dump(job) or _mentions_demo(job)


def dump_load_count(job: str) -> Optional[int]:
    """Load count for dump and/or demo. Default 1. Vague couple/few/some → None."""
    if not _mentions_dump_haul(job):
        return None
    try:
        import job_reader as _jr
        if _jr.count_is_vague(job or "", r"loads?|runs?|trips?|dump(?:ster)?s?"):
            return None
        n = _jr.parse_stated_count(
            job or "", r"(?:truck\s+)?(?:dump(?:ster)?\s+)?(?:loads?|runs?|trips?)"
        )
        if n:
            return max(1, min(int(n), 8))
    except Exception:
        pass
    text = (job or "").lower()
    explicit = re.search(
        rf"({NUMBER_TOKEN})\s*(?:truck\s+)?(?:dump(?:ster)?s?(?:\s+(?:loads?|runs?|trips?))?|loads?|runs?|trips?)\b",
        text,
    ) or re.search(
        rf"(?:dump(?:ster)?s?(?:\s+(?:loads?|runs?|trips?))?|loads?|runs?|trips?)\s*[:=]?\s*({NUMBER_TOKEN})\b",
        text,
    ) or re.search(
        rf"(?:loads?|runs?|trips?).{{0,40}}\b({NUMBER_TOKEN})\s+total\b|"
        rf"\b({NUMBER_TOKEN})\s+total\b.{{0,40}}(?:loads?|runs?|trips?|dump)",
        text,
    )
    if explicit:
        raw = next((g for g in explicit.groups() if g), None)
        n = parse_number_token(raw) if raw else None
        if n:
            return max(1, min(n, 8))
    return 1


def _mentions_small_haul(job: str) -> bool:
    """Trash-removal package. Loads of trash/junk/debris to the dump are Haul to dump."""
    if _mentions_dump(job) or _mentions_demo(job):
        return False
    text = (job or "").lower()
    if re.search(
        r"loads?\s+(?:of\s+)?(?:trash|junk|debris).{0,24}\bdump\b|"
        r"(?:trash|junk|debris).{0,24}to\s+(?:the\s+)?dump|"
        r"to\s+(?:the\s+)?dump|"
        r"dump\s+(?:loads?|runs?|trips?)",
        text,
        re.I,
    ):
        return False
    # Bare "trash pile" / "trash" without a removal ask is not Trash removal.
    return bool(re.search(r"trash removal|remove old|haul trash", text))


_RETIRED_QUOTE_DESC = re.compile(
    r"\bremove old\b|\btrash removal\b|\bhaul trash\b|\bhaul to dump\b|"
    r"\bdemolition labor\b|\bkitchen dump\b|"
    r"hollow-core door slab \+ paint|"
    r"pre-hung interior door \(install|"
    r"install \+ moldings \+ paint|"
    r"clam-shell baseboard|"
    r"3\.25 inch baseboard \(install|"
    r"2\.25 inch casing \(install|"
    r"bathroom plumbing labor package|"
    r"bathroom refresh labor|"
    r"\binstall toilet\b|"
    r"install prehung interior door \+ casing \+ knob|"
    r"prehung interior door \+ casing \+ knob|"
    r"interior selective demo|kitchen gut demo|bath gut demo|"
    r"plaster / lath remove",
    re.I,
)


def _is_gut_job(job: str) -> bool:
    return bool(re.search(
        # (7:21 PM ET): "Demo the kitchen to studs" (no "the") is a gut too.
        r"\bgut(?:ting|ted)?\b|\bto (?:the )?studs\b|strip to studs",
        job or "",
        re.I,
    ))


def _box_coming(job: str) -> bool:
    """A dumpster box, not a cabinet box."""
    text = job or ""
    if re.search(
        r"\bno\s+dumpster\b|\bwithout\s+(?:a\s+)?dumpster\b|\bcustomer hauls\b",
        text,
        re.I,
    ):
        return False
    return bool(re.search(
        r"\bdumpsters?\b|\broll-?off\b|\bbox\s+(?:is\s+)?coming\b|"
        r"\b(?:a|the)\s+box\s+(?:is\s+)?coming\b",
        text,
        re.I,
    ))


#"Tub stays" names a tub that is kept. It is never tub demo, as cabinets that stay are not.
_TUB = r"(?:(?:the|our|existing|old|current|cast[\s-]?iron|fiberglass|acrylic|steel|bath)\s+)*(?:bath)?tubs?(?:\s*(?:/|and|&)\s*showers?)?"
_TUB_KEPT = re.compile(
    rf"\b{_TUB}\s+(?:(?:is|are|will|to|shall|must|can)\s+)*(?:stay(?:s|ing)?|remain(?:s|ing)?|kept|be\s+kept|be\s+left)\b(?:\s+in\s+place)?|"
    rf"\b(?:keep(?:ing)?|leav(?:e|ing)|sav(?:e|ing)|reus(?:e|ing))\s+{_TUB}\b(?!\s+(?:surround|walls?|tiles?|doors?|faucets?|valves?))(?:\s+in\s+place)?|"
    rf"\b(?:do\s+not|don['’]?t|not)\s+(?:remov\w*|demo\w*|touch\w*|tear\w*\s+out|rip\w*\s+out)\s+{_TUB}\b|"
    rf"\b{_TUB}\s+(?:is|are)\s+(?:not|the\s+only\s+(?:item|thing)\s+not)\s+(?:being\s+)?(?:remov\w*|demo\w*|touch\w*|coming\s+out|going)\b|"
    r"\bno\s+(?:bath)?tub\s+(?:lines?|work|demo\w*|removal)\b",
    re.I,
)
_TUB_REMOVED = re.compile(
    rf"\b(?:remov\w*|demo\w*|tear\w*(?:\s+out)?|rip\w*(?:\s+out)?|pull\w*(?:\s+out)?|take\s+out|haul\w*|replac\w*|swap\w*)\s+(?:out\s+)?"
    rf"{_TUB}\b(?!\s+(?:surround|walls?|tiles?|doors?|faucets?|valves?|spouts?|drains?))",
    re.I,
)


def _without_kept_tub(job: str) -> str:
    """The job with a kept tub taken out. A tub that some other words remove keeps its demo (two bathrooms)."""
    text = job or ""
    typed = raw_job_text(text) or ""
    if not (_TUB_KEPT.search(text) or _TUB_KEPT.search(typed)):
        return text
    out = _TUB_KEPT.sub(" ", text)
    if _TUB_REMOVED.search(out) or _TUB_REMOVED.search(_TUB_KEPT.sub(" ", typed)):
        return out
    return re.sub(rf"(?i)\b(?:(?:cast[\s-]?iron|fiberglass|acrylic)\s+)?(?:bath)?tubs?\b", " ", out)


def _wants_flat_demo(job: str) -> bool:
    if _demo_excluded(job):
        return False
    job = _without_kept_tub(job)
    if _asks_wet_bed(job):
        return True
    # (9:59 PM ET): "Remove the kitchen cabinets" (the verb on the cabinets, not put back) is cabinet
    # demo. "Remove the LVP. The kitchen cabinets are staying." is not.
    if removes_cabinets_for_good(job):
        return True
    # ruling 4: "remove / demo / tear out the island" bills the $N kitchen demo line.
    if _removes_island(job):
        return True
    if _is_gut_job(job) or _mentions_demo(job):
        return True
    return bool(re.search(
        r"\b(?:remove|tear(?:ing)?(?:\s+out)?|rip(?:ping)?(?:\s+out)?|demo)\b.{0,60}"
        r"\b(?:toilet|commode|vanity|tub|shower|cabinet|tile|floor)\b|"
        r"\b(?:toilet|vanity|tub|shower|cabinet|tile)\b.{0,40}\b(?:remove|out|demo)\b",
        job or "",
        re.I,
    ))


def _tile_sf(job: str) -> Optional[float]:
    text = job or ""
    for match in re.finditer(rf"{_SF_COMMA_NUM}\s*(?:sq\.?\s*ft|sqft|sf)\b", text, re.I):
        if _is_living_sf_match(text, match):
            continue
        try:
            val = float(match.group(1).replace(",", ""))
        except (TypeError, ValueError):
            continue
        if val > 0:
            return val
    return None


def _per_box_only(job: str) -> bool:
    """Counted cabinet boxes without a hang-and-set ask stay per box."""
    text = job or ""
    per = re.search(r"\bper[- ]box\b", text, re.I)
    package = _hang_and_set_phrase_asked(text)
    return bool(per) and not bool(package)


def _is_flat_demo_row(row: dict) -> bool:
    desc = str((row or {}).get("description") or "").lower()
    return (
        desc.startswith("bath demo")
        or desc.startswith("kitchen demo")
        or desc.startswith("tile removal")
        or desc.startswith("wet bed")
        or "mud bed removal" in desc
    )


def _asks_cast_iron_tub(job: str) -> bool:
    """Cast-iron tub coming out. A cast-iron hub note with no tub or removal is not this."""
    text = job or ""
    if re.search(
        r"cast[\s-]?iron.{0,40}\btub\b|\btub\b.{0,40}cast[\s-]?iron",
        text,
        re.I,
    ):
        return True
    return bool(re.search(
        r"(?:remove|demo|tear|rip).{0,40}cast[\s-]?iron|"
        r"cast[\s-]?iron.{0,40}(?:\btub\b|remove|demo)",
        text,
        re.I,
    ))


def _asks_wet_bed(job: str) -> bool:
    """Job text only. Card notes that mention a mud bed do not count."""
    return bool(re.search(
        r"wet[\s-]?bed|wetbed|mud[\s-]?bed|remove\s+wet\s+bed",
        job or "",
        re.I,
    ))


def _is_dumpster_row(row: dict) -> bool:
    return str((row or {}).get("description") or "").lower().startswith("dumpster")


def _is_haul_and_dump_row(row: dict) -> bool:
    return str((row or {}).get("description") or "").strip().lower().startswith("haul and dump")


def _pickup_load_count(job: str) -> Optional[int]:
    """Stated pickup-truck loads. Vague couple/few/some stays None. A dumpster is not a load."""
    text = job or ""
    try:
        import job_reader as _jr
        if _jr.count_is_vague(text, r"loads?|runs?|trips?"):
            return None
    except Exception:
        pass
    scrub = re.sub(r"\b\d+\s*dumpsters?\b|\bdumpsters?\b", " ", text, flags=re.I)
    patterns = (
        rf"({NUMBER_TOKEN})\s*x\s*(?:truck\s+)?loads?\b",
        rf"\bx\s*({NUMBER_TOKEN})\s*(?:truck\s+)?loads?\b",
        rf"\bqty\s*({NUMBER_TOKEN})\s*(?:truck\s+)?loads?\b",
        rf"({NUMBER_TOKEN})\s*(?:truck\s+)?(?:dump\s+)?loads?\b",
        rf"\bloads?\s*[:=]?\s*({NUMBER_TOKEN})\b",
    )
    for pattern in patterns:
        match = re.search(pattern, scrub, re.I)
        if not match:
            continue
        n = parse_number_token(match.group(1))
        if n:
            return max(1, min(int(n), 8))
    return None


# (C0384, 2026-11-29): "Concrete removal dump fee" names a dump trip with no load count. That is one allowance.
# Only an explicit fee: "Haul to dump. No demo." still adds no haul (test_haul_merge), and removal jobs whose own
# line carries the haul (LVP tear-out) keep the demo veto.
_NAMED_DUMP_TRIP = re.compile(r"\bdump\s+(?:fees?|charges?)\b", re.I)


def _is_pickup_haul_job(job: str) -> bool:
    """Haul, trash, or dump loads. No gut, no dumpster. The line is one allowance.: removal words plus a dump word veto the haul here (_mentions_demo). A scope that names a dump fee
 ("Concrete removal dump fee") still bills the one allowance: nothing else on that board carries the dump. A demo
 flat that is really built still keeps the haul off (dump_fee_items checks the built rows, _drop_never_stack too).
 """
    named_fee = bool(_NAMED_DUMP_TRIP.search(job or ""))
    if _box_coming(job) or _is_gut_job(job) or (_mentions_demo(job) and not named_fee):
        return False
    if _pickup_load_count(job) is None:
        try:
            import job_reader as _jr
            if _jr.count_is_vague(job or "", r"loads?|runs?|trips?"):
                return False  # "couple loads to the dump" stays a question, not a line
        except Exception:
            pass
        return named_fee
    return bool(re.search(
        r"\bhaul|\bto\s+(?:the\s+)?dump\b|\bdump\b|\btrash\b|\bjunk\b|\bdebris\b",
        job or "",
        re.I,
    ))


def _removes_sink_or_counter_only(job: str) -> bool:
    """Sink and/or counter come out. Cabinets, a gut, or a new top do not use this flat."""
    text = re.sub(r"cabinet[\s-]?mount(?:ed)?", " ", job or "", flags=re.I)
    if re.search(r"\bcabinets?\b", text, re.I) and re.search(
        r"\b(?:remove|tear|rip|demo|gut|demolition)\b",
        text,
        re.I,
    ):
        return False
    if _is_gut_job(text) and re.search(r"\bkitchen\b", text, re.I):
        return False
    if re.search(
        r"\b(?:remove|rip|tear)\b.{0,40}\breplace\b.{0,50}\b(?:sinks?|counters?(?:\s*-?\s*tops?)?|countertops?)\b"
        r"|\breplace\b.{0,30}\b(?:the\s+)?(?:old\s+)?(?:sinks?|counters?(?:\s*-?\s*tops?)?|countertops?)\b"
        r"|\bnew\s+(?:sink|countertop|counter|granite|quartz|laminate)\b",
        text,
        re.I,
    ):
        return False
    sink = re.search(
        r"\b(?:remove|removing|removed|tear(?:ing)?(?:\s+out)?|rip(?:ping)?(?:\s+out)?)\b.{0,70}\bsinks?\b",
        text,
        re.I,
    )
    counter = re.search(
        r"\b(?:remove|removing|removed|tear(?:ing)?(?:\s+out)?|rip(?:ping)?(?:\s+out)?)\b.{0,80}\bcounter(?:\s*-?\s*tops?|tops?)?\b",
        text,
        re.I,
    )
    return bool(sink or counter)


def _is_door_labor_row(row: dict) -> bool:
    desc = str((row or {}).get("description") or "").lower()
    return "pre-hung interior door install" in desc or "hang interior door slab" in desc


def _append_card(rc: Optional[dict], rows: list, *needles: str, qty: float = 1) -> None:
    if not rc or qty <= 0:
        return
    item = _card_find(rc, *needles)
    if item:
        rows.append(_line(item, qty))


# (7:21 PM ET): "Demo the kitchen to studs" / "Strip the kitchen down to the studs" is a kitchen gut.
_KITCHEN_TO_STUDS = re.compile(
    r"\b(?:demo\w*|strip\w*|tear\w*|rip\w*|take|taking)\s+(?:out\s+|down\s+)?(?:(?:the|our|this|a|that)\s+)?"
    r"(?:(?:entire|whole|old|existing|current|original|small|galley)\s+){0,2}kitchen\b[^.;\n]{0,24}?\bto\s+(?:the\s+)?studs\b",
    re.I,
)


def _kitchen_gut_typed(text: str) -> bool:
    return bool(_KITCHEN_GUT_TYPED.search(text or "") or _KITCHEN_TO_STUDS.search(text or ""))


_GUT_OTHER_ROOM = re.compile(
    r"\bgut(?:ted|ting)?\s+(?:out\s+)?(?:the\s+|our\s+|this\s+|a\s+|that\s+)?(?:(?:hall|master|guest|half|full|main|upstairs|"
    r"downstairs|kids'?|primary|second)\s+)?(?:bath(?:room)?s?|basement|bedrooms?|laundry(?:\s+room)?|garage|attic|den|office|"
    r"closets?|powder\s+room|living\s+room|dining\s+room|family\s+room|hall(?:way)?)\b",
    re.I,
)


def _gut_aimed_at_other_room_only(job: str) -> bool:
    """The typed job guts another room (bathroom, basement,...) and never guts the kitchen itself."""
    typed = raw_job_text(job or "")
    for text in (typed, job or ""):
        if _kitchen_gut_typed(text) or re.search(r"(?i)\bkitchen\s+(?:gut|demo\w*|remodel\w*|reno\w*)\b", text):
            return False
    return bool(_GUT_OTHER_ROOM.search(typed))


def _flat_demo_lines(job: str, rc: Optional[dict]) -> list:
    """Room flats. Each includes one pickup haul. Never a load line and never a dumpster."""
    if not rc or not _wants_flat_demo(job):
        return []
    text = _without_kept_tub(job or "")  #: a tub that stays is not demo
    tub_kept = text != (job or "")
    text = re.sub(r"cabinet[\s-]?mount(?:ed)?", " ", text, flags=re.I)
    text = re.sub(r"no other kitchen work", " ", text, flags=re.I)
    text = re.sub(r"\bmedicine\s+cabinets?\b", " ", text, flags=re.I)
    # job_reader pins "Install kitchen sink." on a vanity sink. That is not a kitchen gut.
    text = re.sub(r"\bkitchen\s+sinks?\b", " sink ", text, flags=re.I)
    text = re.sub(r"\bkitchen\s+faucets?\b", " faucet ", text, flags=re.I)
    rows: list[dict] = []
    gut = _is_gut_job(text)
    # (9:59 PM ET): cabinets that come off and go back are not demoed (no demo word named): no cabinet
    # demo line; the reinstall HOLD asks for the box counts.
    kept_cabinets = bool(not gut and reinstalls_existing_cabinets(job) and not re.search(
        r"(?i)\bdemo\w*|\btear\w*\s+out|\brip\w*\s+out|\bhaul", raw_job_text(job or "")))
    if kept_cabinets and not re.search(r"(?i)\b(?:toilet|commode|vanity|tub|shower|tile|floor|counter\w*|sink)\b", text):
        return []
    bath = bool(re.search(r"\bbath(?:room)?s?\b|\btoilet\b|\bvanity\b|\btub\b|\bshower\b", text, re.I))
    kitchen = bool(re.search(r"\bkitchen\b|\bcabinets?\b", text, re.I)) or _removes_island(text)
    if kept_cabinets:
        # ET review of 070ecdb (C): "Remove the cabinets, replace the floor, and reinstall the cabinets." — the cabinets
        # go back, so they are no kitchen demo; other removal in the list is judged without them.
        text = re.sub(r"(?i)\b(?:kitchen\s+)?(?:cabinets?|cabinetry)\b", " ", text)
        kitchen = bool(re.search(r"\bkitchen\b", text, re.I))
    if gut and kitchen and _gut_aimed_at_other_room_only(job):
        # (6:22 PM ET): "Gut the bathroom next to the kitchen", "Gut the basement. Tile kitchen backsplash"
        # gut another room; only a gut aimed at the kitchen itself takes the kitchen gut demo.
        kitchen = False
    if gut and kitchen and bath:
        _append_card(rc, rows, "kitchen demo", "gut to studs")
        _append_card(rc, rows, "bath demo", "gut to studs")
    elif gut and kitchen:
        _append_card(rc, rows, "kitchen demo", "gut to studs")
    elif gut and bath:
        _append_card(rc, rows, "bath demo", "gut to studs")
    elif not gut:
        bath_piece = False
        if re.search(r"\btoilet\b|\bcommode\b", text, re.I):
            _append_card(rc, rows, "bath demo", "toilet")
            bath_piece = True
        if re.search(r"\bvanity\b", text, re.I):
            _append_card(rc, rows, "bath demo", "vanity")
            bath_piece = True
        if re.search(r"cast[\s-]?iron", text, re.I):
            _append_card(rc, rows, "bath demo", "cast iron")
            bath_piece = True
        elif re.search(r"\btub\b|\bshower\b|fiberglass", text, re.I):
            _append_card(rc, rows, "bath demo", "fiberglass")
            bath_piece = True
        # With the tub kept and no piece named, only demo of the bathroom itself is the gut ("Tub stays. Demo the
        # bathroom floor tile." is not).
        if bath and not bath_piece and re.search(r"\b(?:demo|demolition|tear|rip|gut)\b", text, re.I) and (
            not tub_kept or re.search(
                r"(?i)\b(?:demo\w*|gut|tear\s+out|rip\s+out)\s+(?:(?:of|the|our|entire|whole|full|hall|master|primary|guest)\s+)*"
                r"bath(?:room)?s?\b(?!\s+(?:floor\w*|tiles?|walls?|ceiling|fixtures?|lights?|fan|door|trim))", text)
        ):
            _append_card(rc, rows, "bath demo", "gut to studs")
        # An LVP / carpet / floor tear-out in another room is no kitchen demo: when every demo clause is a
        # flooring-only tear-out that names no kitchen / cabinets, the sized kitchen gets no flat (review
        # 2026-11-14, eighth pass: "T. Tear out the LVP in the bedroom." is $N [R100]).
        demo_clauses = [c for c in re.split(r"[.;\n!?]+|\band\b", text) if re.search(r"\b(?:demo|tear|rip|remove|gut|demolition)\b", c, re.I)
                        and not re.fullmatch(r"(?i)\s*demolition\s+with\s+\d+\s+dump\s+loads?\s*", c)]  # the board's own haul note
        bare_demo = (r"(?i)\s*(?:(?:demo\w*|tear|rip|remove|pull|take|get|rid|of|it|them|out|up|the|old|existing|all|everything|"
                     r"please|now|too|also|as|well|first|then|just|go|ahead|and|can|you|we|need|needs|to|will|should)\s*)+")
        after_lvp_note = bool(re.search(r"(?i)\b(?:has|have|had)\s+(?:old\s+|existing\s+)?(?:lvp|lvt|luxury\s+vinyl|vinyl\s+planks?)\b", text))
        note_subj = re.search(r"(?i)(?:^|[.;!?\n])\s*(?:the\s+)?([a-z][a-z ,&]*?)\s+(?:has|have|had)\s+(?:old\s+|existing\s+)?"
                              r"(?:lvp|lvt|luxury\s+vinyl|vinyl\s+planks?|carpet|floor\s+tile|tile|hardwood|laminate|flooring)\b", text)
        other_room = (r"\b(?:bed\s*rooms?|bedrooms?|baths?|bathrooms?|halls?|hallways?|closets?|dens?|offices?|living\s+room|dining\s+room|family\s+room|great\s+room|laundry|foyer|basement|sunroom|nook|"
                      r"master(?:['’]s|s)?|primary|guest)\b")  # "the master" is a bedroom (answer 3)
        note_elsewhere = bool(note_subj) and not re.search(r"(?i)\bkitchen\b", note_subj.group(1)) and bool(re.search(other_room, note_subj.group(1), re.I))
        floor_only = bool(demo_clauses) and all(
            ((re.search(r"\b(?:lvp|lvt|luxury\s+vinyl|vinyl\s+planks?|carpet|floor(?:ing|s)?|tiles?|hardwood|laminate)\b", c, re.I) and re.search(other_room, c, re.I))
             # a bath piece ("Remove the old shower tile.", "Tear out the tub.") is the bath demo's, not the kitchen's
             # (review of 97298c8, item 7)
             or re.search(r"\b(?:shower|tub|toilet|commode|vanity|surround|bath(?:room)?s?)\b", c, re.I)
             or (note_elsewhere and (re.search(r"\b(?:it|them)\b", c, re.I) or re.fullmatch(bare_demo, c)
                                     or re.search(r"\b(?:lvp|lvt)\b", c, re.I))))
            and not re.search(r"\bkitchen\b|\bcabinets?\b|\bcounter|\bsinks?\b|\bislands?\b", c, re.I) for c in demo_clauses) \
            and not any(re.search(r"\b(?:demo|tear|rip|remove|gut|demolition)\b", sent, re.I) and re.search(r"\bkitchen\b|\bcabinets?\b|\bcounter|\bislands?\b", sent, re.I)
                        for sent in re.split(r"[.;\n!?]+", text))  # "Remove the vanity and the kitchen cabinets." keeps it
        if kitchen and not floor_only and re.search(r"\b(?:demo|tear|rip|remove|gut|demolition)\b", text, re.I):
            counters = bool(re.search(r"\bcounter", text, re.I))
            floor = bool(re.search(r"\bfloor", text, re.I)) and not re.search(
                r"\bno floor\b|\bminus flooring\b|\bwithout floor",
                text,
                re.I,
            )
            if counters and floor:
                _append_card(rc, rows, "kitchen demo", "counters")
            else:
                _append_card(rc, rows, "kitchen demo", "cabinets only")
        # Tile removal only when one clause removes tile ("Remove the tile floor"). Removing LVP and
        # installing new tile ("Remove the LVP and install 50 sf of floor tile") removes no tile (2026-11-11).
        from job_counts import and_clauses as _and_clauses

        clauses = _and_clauses(text)
        tile_rem_clauses = [
            clause for clause in clauses
            if re.search(r"\btiles?\b", clause, re.I) and re.search(r"\b(?:remove|tear|rip|demo)\b", clause, re.I)
        ]
        if tile_rem_clauses:
            tile_ctx = " ; ".join(tile_rem_clauses)
            tile_all_ctx = " ; ".join(c for c in clauses if re.search(r"\btiles?\b|\bsplash\b", c, re.I))
            sf = _tile_sf(tile_ctx) or _tile_sf(tile_all_ctx) or _tile_sf(text)
            if sf:
                rem_wall = bool(re.search(r"\bwalls?\b|\bsplash\b", tile_ctx, re.I))
                rem_floor = bool(re.search(r"\bfloors?\b", tile_ctx, re.I))
                if not rem_wall and not rem_floor:
                    rem_wall = bool(re.search(r"\bwalls?\b|\bsplash\b", tile_all_ctx, re.I))
                    rem_floor = bool(re.search(r"\bfloors?\b", tile_all_ctx, re.I))
                if rem_wall:
                    _append_card(rc, rows, "tile removal", "wall", qty=sf)
                if rem_floor:
                    _append_card(rc, rows, "tile removal", "floor", qty=sf)

    # Gut used to return before the piece lines. Cast iron and a wet bed stack on top.
    if _asks_cast_iron_tub(text) and not any(
        "cast iron" in str(row.get("description") or "").lower() for row in rows
    ):
        _append_card(rc, rows, "bath demo", "cast iron")
    if _asks_wet_bed(text) and not any(
        "wet bed" in str(row.get("description") or "").lower()
        or "mud bed" in str(row.get("description") or "").lower()
        for row in rows
    ):
        _append_card(rc, rows, "wet bed")
    return rows


def _dumpster_line(job: str, rc: Optional[dict]) -> Optional[dict]:
    if not rc or not _box_coming(job):
        return None
    item = _card_find(rc, "dumpster 20")
    if not item:
        return None
    match = re.search(r"(\d+)\s+dumpsters?\b", job or "", re.I)
    qty = float(match.group(1)) if match else 1.0
    return _line(item, qty)


def _strip_retired_quote_rows(job: str, items: Optional[list]) -> list:
    """A quote never keeps a retired haul, trash, demo-load, package, or install-plus-paint line."""
    gut = _is_gut_job(job) or any(
        "gut to studs" in str((row or {}).get("description") or "").lower()
        for row in (items or [])
    )
    out: list[dict] = []
    for row in items or []:
        desc = str((row or {}).get("description") or "")
        if desc.strip().lower() in _JOB_PACKAGE_ITEMS and not _job_names_this_package(job, desc):
            continue
        if _RETIRED_QUOTE_DESC.search(desc):
            continue
        if gut and re.search(r"remove flooring", desc, re.I):
            continue
        out.append(row)
    if any(_is_door_labor_row(row) for row in out):
        out = [
            row for row in out
            if not re.search(r"\bknob\b", str(row.get("description") or ""), re.I)
        ]
    dumped = False
    seen_flat: set[str] = set()
    kept: list[dict] = []
    for row in out:
        if _is_dumpster_row(row):
            if dumped:
                continue
            dumped = True
        if _is_flat_demo_row(row):
            key = str(row.get("description") or "").lower()
            if key in seen_flat:
                continue
            seen_flat.add(key)
        kept.append(row)
    kitchen_demo = [
        str(row.get("description") or "").lower()
        for row in kept
        if str(row.get("description") or "").lower().startswith("kitchen demo")
    ]
    if any("sink and countertop" in name for name in kitchen_demo) and any(
        "sink and countertop" not in name for name in kitchen_demo
    ):
        kept = [
            row for row in kept
            if "sink and countertop" not in str(row.get("description") or "").lower()
        ]
    if any(_is_flat_demo_row(row) or _is_dumpster_row(row) for row in kept):
        kept = [row for row in kept if not _is_haul_and_dump_row(row)]
    else:
        saw_haul = False
        haul_once: list[dict] = []
        for row in kept:
            if _is_haul_and_dump_row(row):
                if saw_haul:
                    continue
                saw_haul = True
                row = dict(row)
                row["quantity"] = 1
                try:
                    row["total"] = round(float(row.get("unit_price") or 0), 2)
                except (TypeError, ValueError):
                    row["total"] = 0.0
            haul_once.append(row)
        kept = haul_once
    out = kept
    if _per_box_only(job):
        out = [row for row in out if not _is_hang_and_set_row(row)]
    elif job_asks_for_cabinets(job) and _hang_and_set_phrase_asked(job):
        out = [row for row in out if not _is_per_box_cabinet_row(row)]
    for row in out:
        if _is_door_labor_row(row):
            row["notes"] = "Knob included."
    return out


def _per_box_rows(job: str, rc: Optional[dict]) -> list:
    if not rc or not _per_box_only(job):
        return []
    specs = (
        (r"(\d+)\s+(?:wall|upper)\s+cabinets?", "hang wall cabinet"),
        (r"(\d+)\s+(?:base|lower)\s+cabinets?", "set base cabinet"),
        (r"(\d+)\s+(?:tall|pantry)\s+cabinets?", "set tall"),
    )
    rows: list[dict] = []
    for pattern, needle in specs:
        match = re.search(pattern, job or "", re.I)
        if match:
            _append_card(rc, rows, needle, qty=float(match.group(1)))
    return rows


# (2026-11-10): exterior / entry / front door install. The card line is
# "Replace / install entry door (exterior prehung, labor)" (door unit by owner). "Install an
# exterior door" had no deterministic line (NOQUOTE on lab), and "Replace the front entry door
# with a new prehung unit" read "prehung" as the interior door ($N + Colonist 30x80 in Shop).
EXTERIOR_DOOR_CARD = "Replace / install entry door (exterior prehung, labor)"
_EXTERIOR_DOOR_MAT = r"(?:steel|fiberglass|wood(?:en)?|metal|insulated|composite)"
_EXTERIOR_DOOR_RE = re.compile(
    rf"\b(?:(?:{_EXTERIOR_DOOR_MAT}|pre[-\s]?hung)\s+)*"
    rf"(?:exterior|entry|front)\s+(?:entry\s+)?(?:(?:{_EXTERIOR_DOOR_MAT}|pre[-\s]?hung)\s+)*doors?\b",
    re.I,
)
_EXTERIOR_DOOR_INSTALL_VERB = re.compile(
    r"\b(?:install(?:ing|ed)?|replac(?:e|ed|ing|ement)|new|hang(?:ing)?|set|swap|put\s+in|pre[-\s]?hung)\b", re.I
)
_EXTERIOR_DOOR_REFUSED = re.compile(
    r"\b(?:no|without|not|skip)\s+(?:the\s+)?(?:new\s+)?(?:exterior|entry|front)\s+(?:entry\s+)?doors?\b", re.I
)
_EXTERIOR_DOOR_COUNT = re.compile(
    rf"\b(\d+|one|two|three|four)\s+(?:(?:new|{_EXTERIOR_DOOR_MAT}|pre[-\s]?hung)\s+)*"
    rf"(?:exterior|entry|front)\s+(?:entry\s+)?(?:(?:{_EXTERIOR_DOOR_MAT}|pre[-\s]?hung)\s+)*doors?\b",
    re.I,
)
_SMALL_WORD_COUNTS = {"one": 1, "two": 2, "three": 3, "four": 4}


def exterior_door_install_count(job: str) -> int:
    """: exterior / entry / front doors to install or replace. 0 when not asked.

 Needs an install / replace / new / prehung word in the same sentence, so "paint the front
 door" or "stain the entry door" is not an install. A storm door is its own card line.
 """
    text = strip_size_pairs(job or "")
    if _EXTERIOR_DOOR_REFUSED.search(text):
        return 0
    total = 0
    for sentence in re.split(r"(?<=[.;!?\n])\s*", text):
        if not _EXTERIOR_DOOR_RE.search(sentence) or not _EXTERIOR_DOOR_INSTALL_VERB.search(sentence):
            continue
        m = _EXTERIOR_DOOR_COUNT.search(sentence)
        if m:
            word = m.group(1).lower()
            total += int(word) if word.isdigit() else _SMALL_WORD_COUNTS.get(word, 1)
        else:
            total += 1
    return min(total, 6)


def strip_exterior_door_words(job: str) -> str:
    """The job with the exterior / entry / front door phrases (and "prehung unit") taken out.

 Interior-door reads run on this, so the exterior door is not also an interior prehung.
 """
    joiner = r"(?:\s*(?:,\s*)?(?:and|&|plus)\b|\s*,)?"
    text = re.sub(r"(?:\b(?:an?|the)\s+)?" + _EXTERIOR_DOOR_COUNT.pattern + joiner, " ", job or "", flags=re.I)
    text = re.sub(r"(?:\b(?:an?|the)\s+)?" + _EXTERIOR_DOOR_RE.pattern + joiner, " ", text, flags=re.I)
    return re.sub(r"\b(?:a\s+)?(?:new\s+)?pre[-\s]?hung\s+(?:units?|ones?)\b", " ", text, flags=re.I)


def _interior_door_text(job: str) -> Optional[str]:
    """Text for the interior-door reads. None when the only door asked is the exterior one."""
    text = job or ""
    if not exterior_door_install_count(text):
        return text
    rest = strip_exterior_door_words(text)
    return rest if re.search(r"\bdoors?\b", rest, re.I) else None


def _ensure_exterior_door_line(job: str, out: list, rc: Optional[dict]) -> list:
    """: exterior door install → the card's entry-door line, or a HOLD when the card has none."""
    n = exterior_door_install_count(job)
    if not n:
        return out
    if any(re.search(r"entry door|exterior prehung", str(r.get("description") or ""), re.I) for r in out):
        return out
    card = _card_find_exact(rc, EXTERIOR_DOOR_CARD)
    if card:
        out.append(_line(card, float(n)))
    else:
        out.append(_hold_missing_card_line(EXTERIOR_DOOR_CARD))
    return out


def _ensure_locked_trade_lines(job: str, items: Optional[list], rc: Optional[dict]) -> list:
    """Door labor is the flat install line. Knob is included, so no knob line."""
    out = list(items or [])
    #the exterior door is its own line; interior reads skip its words.
    out = _ensure_exterior_door_line(job or "", out, rc)
    text = _interior_door_text(job or "")
    if text is None:
        text = ""
    names = " ".join(str(row.get("description") or "").lower() for row in out)
    if re.search(
        r"\bpre-?\s*hung\b|"
        # Door hardware is not a door (knob line): "install 8 door knobs / levers".
        r"\binstall(?:ing)?\s+(?:\d+\s+)?(?:an?\s+)?(?:interior\s+)?doors?\b(?!\s+casing)(?!\s+slabs?)(?!\s+(?:knobs?|levers?|locksets?|handles?|hardware|hinges?|stops?|bumpers?))",
        text,
        re.I,
    ) or (install_door_count(text) > 0 and installing_prehung_doors(text)) or _job_asks_new_or_prehung_doors(text):
        if "pre-hung interior door install" not in names and "hang interior door slab" not in names:
            item = _card_find(rc, "pre-hung interior door install")
            if item:
                # 30x80 is a size, not a count; "one" counts (job_counts).
                out.append(_line(item, float(install_door_count(text) or 1)))
    elif re.search(
        r"\b(?:hang|install)(?:ing)?\s+(?:(?:an?|the|new|interior|solid[\s-]?core|hollow[\s-]?core|wood|primed|masonite|"
        r"\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s+)*door\s+slabs?\b|"
        r"\bslab\s+hang\b|\bhang\s+(?:a\s+|the\s+)?slab\b",
        strip_size_pairs(text),
        re.I,
    ):
        if "hang interior door slab" not in names:
            item = _card_find(rc, "hang interior door slab")
            if item:
                slab_text = strip_size_pairs(text)
                match = re.search(
                    r"\b(\d+)\s+(?:(?:new|interior|solid[\s-]?core|hollow[\s-]?core|wood|primed|masonite)\s+)*"
                    r"(?:door\s+)?slabs?\b",
                    slab_text,
                    re.I,
                )
                out.append(_line(item, float(match.group(1)) if match else 1.0))
    if _per_box_only(job):
        have = " ".join(str(row.get("description") or "").lower() for row in out)
        for row in _per_box_rows(job, rc):
            name = str(row.get("description") or "").lower()
            if name not in have:
                out.append(row)
                have = f"{have} {name}"
    return _strip_retired_quote_rows(job, out)


def dump_fee_items(job: str, rc: Optional[dict] = None) -> Optional[list]:
    """Flat demo, one pickup haul, or a dumpster. Never a retired load line.

 Haul and dump is one $N allowance. A second load is not added.
 A kitchen or bath flat includes the pickup, so it does not also bill haul.
 A dumpster replaces the haul line. A basement gut stays empty here.
 """
    rows = list(_flat_demo_lines(job, rc))
    names = " ".join(str(row.get("description") or "").lower() for row in rows)
    if "kitchen demo" not in names and _removes_sink_or_counter_only(job):
        _append_card(rc, rows, "kitchen demo", "sink and counter")
    box = _dumpster_line(job, rc)
    if box:
        rows.append(box)
    elif not any(_is_flat_demo_row(row) for row in rows) and _is_pickup_haul_job(job):
        _append_card(rc, rows, "haul and dump", qty=1)
        if rows and _is_haul_and_dump_row(rows[-1]) and re.search(r"\bconcrete\b", job or "", re.I):
            #bagged concrete carried through the house is $N not the $N card line.
            # Desk-only note; the card is unchanged.
            rows[-1]["internal_notes"] = "Concrete carried through house: Ed rate $600."
    return rows or None


def _fold_haul_trash(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """Retired haul and trash lines stay off the quote."""
    del rc
    if items is None:
        return items
    return _strip_retired_quote_rows(job, items)


def _small_haul_items(job: str, rc: Optional[dict]) -> Optional[list]:
    """Trash removal, remove-old, and haul trash are retired."""
    del job, rc
    return None


def _is_demo_labor_row(row: dict) -> bool:
    return str((row or {}).get("description") or "").strip().lower() == "demolition labor"


def _is_haul_to_dump_row(row: dict) -> bool:
    return str((row or {}).get("description") or "").strip().lower() == "haul to dump"


def _is_kitchen_dump_row(row: dict) -> bool:
    return "kitchen dump" in str((row or {}).get("description") or "").lower()


def _drop_dump_stack_when_demo(items: Optional[list]) -> Optional[list]:
    """Demo includes dump. Drop Haul to dump and Kitchen dump / haul-off when demo is on the board."""
    if not items:
        return items
    if not any(_is_demo_labor_row(r) for r in items):
        return items
    return [r for r in items if not _is_haul_to_dump_row(r) and not _is_kitchen_dump_row(r)]


def _attach_dump_fee(job: str, items: Optional[list], rc: Optional[dict] = None) -> Optional[list]:
    base = _strip_retired_quote_rows(job, list(items or []))
    fresh = dump_fee_items(job, rc) or []
    if fresh:
        base = [
            row for row in base
            if not _is_flat_demo_row(row) and not _is_haul_and_dump_row(row)
        ]
        if any(_is_dumpster_row(row) for row in fresh):
            base = [row for row in base if not _is_dumpster_row(row)]
        elif any(_is_dumpster_row(row) for row in base):
            fresh = [
                row for row in fresh
                if not _is_dumpster_row(row) and not _is_haul_and_dump_row(row)
            ]
        have = " ".join(str(row.get("description") or "").lower() for row in base)
        for row in fresh:
            name = str(row.get("description") or "").lower()
            if name and name not in have:
                base.append(row)
                have = f"{have} {name}"
    return _ensure_locked_trade_lines(job, base, rc)


def _line(item: dict, quantity: float, description: str | None = None, extra_notes: str = "") -> dict:
    qty = round(float(quantity), 2)
    unit_price = _mid_price(item)
    desc = description or item["item"]
    # Customer-facing notes ONLY from rule-table customer_note. Never print internal card notes.
    try:
        import rule_table as _rt
        note = _rt.customer_note_for(desc) or _rt.customer_note_for(str(item.get("item") or ""))
    except Exception:
        note = ""
    # extra_notes stays internal — do not append to customer notes.
    del extra_notes
    return {
        "description": desc,
        "quantity": qty,
        "unit": item.get("unit") or "",
        "unit_price": unit_price,
        "total": round(qty * unit_price, 2),
        "notes": note,
    }


def _apply_customer_notes_only(items: Optional[list]) -> list:
    """Force every board row notes field to rule-table customer_note (blank if none)."""
    try:
        import rule_table as _rt
    except Exception:
        return list(items or [])
    out: list = []
    for r in items or []:
        row = dict(r)
        desc = str(row.get("description") or "")
        note = _rt.customer_note_for(desc)
        # Ed /: a per-room flooring line keeps its room in front of the rule-table note.
        room = str(row.get("room") or "").strip()
        if room:
            note = (f"{room[:1].upper()}{room[1:]}: {float(row.get('quantity') or 0):g} sf. " + str(note or "")).strip()
        row["notes"] = note
        out.append(row)
    return out


def _paint_supplies_row(job: str, items: Optional[list], rc: Optional[dict] = None) -> Optional[dict]:
    """Paint & supplies from sku_book math on every shop when paint labor is present."""
    del rc
    wall_sf = 0.0
    ceil_sf = 0.0
    trim_lf = 0.0
    door_faces = 0.0
    prime_sf = 0.0
    for r in items or []:
        desc = str(r.get("description") or "").lower()
        qty = float(r.get("quantity") or 0)
        if "paint interior walls" in desc:
            wall_sf += qty
        elif "paint ceiling" in desc:
            ceil_sf += qty
        elif desc.startswith("prime new drywall"):
            prime_sf += qty
        elif "paint base" in desc or "paint trim" in desc:
            trim_lf += qty
        elif "paint door casing" in desc:
            trim_lf += qty * 34  # gallons only: about 34 lf of casing per door opening (the Paint card's figure)
        elif "paint window sash" in desc:
            trim_lf += qty * 21  # gallons only: about 21 lf per window
        elif "paint interior door" in desc or "paint louver door" in desc:
            door_faces += qty
    # Also honor stated trim lf / door counts from the job when board lines are missing.
    if trim_lf <= 0:
        m = re.search(
            r"(\d+(?:\.\d+)?)\s*(?:lf|lin(?:ear)?\.?\s*(?:ft|feet)|l\.?\s*f\.?)\.?\s*(?:of\s+)?trim\b",
            job or "",
            re.I,
        )
        if m:
            trim_lf = float(m.group(1))
    if door_faces <= 0:
        doors, sides = _paint_mat.parse_paint_doors(job or "")
        import rule_engine as _re_doors

        # ET review of 10e86bc: "Paint the door frames on 4 doors." paints no door: the doors only say where the frames are.
        if doors and re.search(r"\bdoors?\b|\blouvr?e", job or "", re.I) and not _re_doors.doors_only_locate_trim(job or ""):
            door_faces = doors * sides
    if wall_sf <= 0 and ceil_sf <= 0 and trim_lf <= 0 and door_faces <= 0 and prime_sf <= 0:
        return None
    import math
    wall_gal = math.ceil(wall_sf / _paint_mat.WALL_CEIL_SF_PER_GAL) if wall_sf else 0
    ceil_gal = math.ceil(ceil_sf / _paint_mat.WALL_CEIL_SF_PER_GAL) if ceil_sf else 0
    trim_gal = math.ceil(trim_lf / _paint_mat.TRIM_LF_PER_GAL) if trim_lf else 0
    door_gal = float(door_faces) * _paint_mat.DOOR_GAL_PER_SIDE
    # Bill the same whole gloss gallons the shop list buys.
    gloss_gal = _paint_mat.enamel_gallons(int(trim_gal), door_gal)
    # "Yes I want primer counted." PVA gallons for the new drywall being primed: the Prime new drywall rows
    # on the board, or the painted walls and ceiling when the text primes new rock (the Paint card's rule).
    pva_area = max(prime_sf, _paint_mat.new_drywall_sf(job or "", wall_sf, ceil_sf))
    pva_gal = _paint_mat.primer_gallons(pva_area)
    try:
        pay = _paint_mat.materials_cost(
            wall_gal=wall_gal,
            ceil_gal=ceil_gal,
            trim_and_door_gal=gloss_gal,
            pva_gal=pva_gal,
            # Ed's $N small kit: trim is the only paint in the text too ("Paint walls, ceiling and 80 lf of trim" with
            # unsized walls keeps the $N kit).
            kit=(_paint_mat.kit_usd(wall_gal=wall_gal, ceil_gal=ceil_gal, trim_gal=trim_gal, door_gal=door_gal, pva_gal=pva_gal)
                 if _paint_mat.paints_only_pieces(raw_job_text(job or "")) else _paint_mat.KIT_USD),
        )
    except Exception:
        return None
    if pay <= 0:
        return None
    try:
        import rule_table as _rt
        note = _rt.customer_note_for("Paint & supplies (materials)")
    except Exception:
        note = "Paint, primer, and supplies for this job."
    return {
        "description": "Paint & supplies (materials)",
        "quantity": 1,
        "unit": "each",
        "unit_price": pay,
        "total": pay,
        "notes": note,
    }


def _job_count(job: str, pattern: str, default: int = 0) -> int:
    """Count from a regex. `\\d+` also matches number words one–twenty."""
    expanded = pattern.replace(r"\d+", NUMBER_TOKEN)
    match = re.search(expanded, (job or "").lower())
    if not match:
        return default
    for group in match.groups():
        if group:
            n = parse_number_token(group)
            if n:
                return n
    return default


def _soffit_extras(floor_sf: float) -> tuple[int, int]:
    """Extra studs (8–14) and extra rock sheets (2–3) by basement size. Scraps, not a major cost."""
    if floor_sf < 500:
        return 8, 2
    if floor_sf > 1000:
        return 14, 3
    studs = int(round(8 + (floor_sf - 500) / 500 * 6))
    sheets = 3 if floor_sf >= 700 else 2
    return studs, sheets


def _lump(description: str, total: float, notes: str = "", quantity: float = 1, unit: str = "ls") -> dict:
    qty = round(float(quantity), 2)
    pay = round(float(total), 2)
    unit_price = round(pay / qty, 2) if qty else 0.0
    # Customer-facing notes ONLY from rule-table customer_note. Never print pricing math.
    try:
        import rule_table as _rt

        note = _rt.customer_note_for(description)
    except Exception:
        note = ""
    del notes
    return {
        "description": description,
        "quantity": qty,
        "unit": unit,
        "unit_price": unit_price,
        "total": pay,
        "notes": note,
    }


def _is_kitchen_punch(job: str) -> bool:
    text = (job or "").lower()
    if not re.search(r"\bkitchen\b|\bcabinets?\b|\bbase\b", text):
        return False
    return bool(re.search(r"\brehang\b", text)) and not re.search(
        r"typical kitchen|full kitchen|kitchen remodel|kitchen renovation|demo kitchen",
        text,
    )


def _is_kitchen_menu_job(job: str) -> bool:
    return _scope.parse_scope_flags(job or "").wants_kitchen_menu


def _kitchen_box_counts(job: str) -> dict:
    text = (job or "").lower()

    def grab(*pats: str) -> int:
        for pat in pats:
            expanded = pat.replace(r"\d+", NUMBER_TOKEN)
            match = re.search(expanded, text)
            if not match:
                continue
            n = parse_number_token(match.group(1))
            if n:
                return n
        return 0

    wall = grab(
        r"hang\s+(\d+)\s+wall(?:s)?(?:\s+cabinets?|\s+boxes)?",
        r"(\d+)\s+wall(?:s)?\s+(?:cabinets?|boxes)",
        r"(\d+)\s+uppers?",
    )
    if not wall and not re.search(r"\bbase\b", text):
        wall = grab(
            r"rehang\s+(\d+|two|three|four|five|six)",
        )
    base = grab(
        r"set\s+(\d+)\s+base",
        r"rehang\s+(\d+|two|three|four|five|six)\s+base",
        r"(\d+)\s+base(?:s)?(?:\s+cabinets?)?",
        r"(\d+)\s+lowers?",
    )
    tall = grab(
        r"(\d+)\s+pantry",
        r"set\s+(\d+)\s+(?:tall|pantry|oven)",
        r"(\d+)\s+(?:tall|oven)\s+cabinet",
        r"(\d+)\s+pantry",
    )
    return {"wall": wall, "base": base, "tall": tall}


def _outlets_use_gfci(job: str) -> bool:
    """True when this is a kitchen-outlet job or a GFCI-only ask.

 Used to decide the kitchen "convert up to 2 outlets to GFCI" split when no
 GFCI is named. A bare non-kitchen outlet, plug, or receptacle count stays
 on Add new receptacle. Kitchen means a kitchen job, or kitchen in the same
 clause as the outlets. "1 kitchen faucet" elsewhere does not make it a
 kitchen-outlet job. Named GFCIs with no plain outlets also return
 True so a GFCI-only job stays on the GFCI line.
 """
    text = job or ""
    counts = stated_elec_counts(text)
    # Named GFCI/GFI with no separate plain-outlet count stays on the GFCI line.
    if re.search(rf"\b{GFCI_WORD}\b", normalize_elec_text(text)) and not counts.outlets:
        return True
    if not re.search(r"\bkitchen\b", text, re.I):
        return False
    if _is_kitchen_menu_job(text):
        return True
    try:
        import job_reader as _jr
        clauses = _jr._split_clauses(text)
    except Exception:
        clauses = re.split(r"[.!;]", text)
    outlet_pat = r"\boutlets?\b|\bplugs?\b|\breceptacles?\b"
    return any(
        re.search(outlet_pat, c or "", re.I) and re.search(r"\bkitchen\b", c or "", re.I)
        for c in clauses
    )


_APPLIANCE_PLUG_ASK = re.compile(
    r"(?:\d+|\b(?:new|add(?:ed)?|replace[sd]?|move[sd]?|relocate[sd]?|install(?:ed)?|put\s+in))"
    r"\s+(?:(?:a|an|the|another|one|more|extra|new|additional|dedicated|\d+|two|three|four|five|six)\s+)*$",
    re.I,
)


def strip_appliance_plug_text(text: str) -> str:
    """Blank appliance-connection wording so it is not read as an outlet.

 "plugs in", "plugged in", "plug it in", "plug-in", "unplug", and "appliance plug(s)"
 are how an appliance connects. They only become an outlet ask when the plug
 itself is new, added, replaced, moved, or counted ("2 new appliance plugs").
 Labor (_job_asks_ours_outlet) and Shop (takeoff parse_scope) share this.
 """
    out = str(text or "")
    out = re.sub(r"\bunplug\w*", " ", out, flags=re.I)
    out = re.sub(r"\bplug(?:s|ged)?\s+(?:it|them)\s+in\b", " ", out, flags=re.I)
    out = re.sub(r"\bplug(?:s|ged|ging)?(?:[\s-]+in(?:to)?\b|-?ins?\b)", " ", out, flags=re.I)

    def _appliance(m: re.Match) -> str:
        return m.group(0) if _APPLIANCE_PLUG_ASK.search(out[: m.start()]) else " "

    out = re.sub(r"\bappliance\s+plugs?\b", _appliance, out, flags=re.I)
    return out


_COVER_SIZE = r"(?:single|double|triple|quad|2[-\s]?gang|3[-\s]?gang|4[-\s]?gang|one[-\s]gang|oversized|jumbo|blank)"
_COVER_PHRASE_RE = re.compile(
    rf"\b(?:(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|a|an|the)\s+)?"
    rf"(?:(?:new|old|existing|white|decora(?:tor)?|duplex|atypical|odd|custom|{_COVER_SIZE})\s+)*"
    rf"(?:(?:{GFCI_WORD})\s+)?"
    rf"(?:(?:(?:rocker|toggle|light|decora(?:tor)?)\s+)?(?:{PLAIN_OUTLET_WORD}|switch(?:es)?|toggle|rocker|decora(?:tor)?)\s+)?"
    rf"(?<!\S)(?:cover\s+plates?|covers?|face\s*plates?|wall\s*plates?|plates?)\b",
    re.I,
)
_COVER_DEVICE_RE = re.compile(
    rf"\b(?:{PLAIN_OUTLET_WORD}|{GFCI_WORD}|switch(?:es)?|toggle|rocker|decora(?:tor)?)\s", re.I
)


COVER_STANDARD_ITEM = "Replace cover plate — standard (labor)"
COVER_ATYPICAL_ITEM = "Replace cover plate — double / atypical (labor)"
_COVER_WORD_NUMS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "a": 1, "an": 1, "the": 1,
}


def cover_asks(job: str) -> list[dict]:
    """Outlet / GFCI / switch covers and plates named in the job.

 Each: qty (None for a plural with no count), atypical (double / triple / multi-gang /
 oversized / atypical), device ("gfci", "switch", or "outlet"). "Install 6 GFCI outlets and
 covers" names no cover phrase: the covers are inside the device install.
 """
    out: list[dict] = []
    for m in _COVER_PHRASE_RE.finditer(job or ""):
        phrase = m.group(0)
        if not _COVER_DEVICE_RE.search(phrase):
            continue
        plural = bool(re.search(r"(?:covers|plates)\s*$", phrase, re.I))
        lead = re.match(r"\s*(\d+|[a-z]+)\b", phrase, re.I)
        qty = None
        if lead:
            word = lead.group(1).lower()
            qty = int(word) if word.isdigit() else _COVER_WORD_NUMS.get(word)
            # "the" / "a" / "an" are one only before a singular cover: "Replace the GFCI cover" is
            # 1, "Replace the outlet covers" has no count (2026-11-11).
            if word in ("the", "a", "an") and plural:
                qty = None
        if qty is None and not plural:
            qty = 1  # a singular cover with no count is one cover
        tail = (job or "")[m.end(): m.end() + 24]
        atypical = bool(re.search(_COVER_SIZE, phrase, re.I) or re.search(r"\batypical\b", phrase + " " + tail, re.I))
        device = ("gfci" if re.search(rf"\b{GFCI_WORD}\b", phrase, re.I)
                  else "decora" if re.search(r"\b(?:decora(?:tor)?|rocker)\b", phrase, re.I)
                  else "switch" if re.search(r"\b(?:switch(?:es)?|toggle|rocker)\b", phrase, re.I) else "outlet")
        out.append({"qty": qty, "atypical": atypical, "device": device})
    return out


def _is_cover_row(row: dict) -> bool:
    return str((row or {}).get("description") or "") in (COVER_STANDARD_ITEM, COVER_ATYPICAL_ITEM)


def _ensure_cover_lines(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """$N standard / $N double-or-atypical cover lines from the card.

 A plural cover with no count is a HOLD asking for the count. A card without the line is a
 HOLD, never an invented rate.
 """
    asks = cover_asks(job)
    if not asks or not rc:
        return items
    out = [
        r for r in list(items or [])
        if not _is_cover_row(r) and not str((r or {}).get("description") or "").startswith(
            ("HOLD — how many cover plates", "HOLD — cover plates named")
        )
    ]
    std = sum(a["qty"] for a in asks if a["qty"] and not a["atypical"])
    aty = sum(a["qty"] for a in asks if a["qty"] and a["atypical"])
    for name, qty in ((COVER_STANDARD_ITEM, std), (COVER_ATYPICAL_ITEM, aty)):
        if not qty:
            continue
        card = _card_find_exact(rc, name)
        if card and _card_has_real_band(card):
            out.append(_line(card, float(qty)))
        else:
            out.extend(_hold_rows("cover plates named; no cover line on this card", notes=f"{qty} covers. Ed sets the rate."))
    if any(a["qty"] is None for a in asks):
        out.extend(_hold_rows("how many cover plates? (no count stated)",
                              notes="Covers named with no count. Give the count; no count is assumed."))
    return out


LVP_REMOVAL_ITEM = "Remove LVP / LVT flooring (labor)"
LVP_REMOVAL_HOLD = "how many sf of LVP to remove? (no area stated)"


def _ensure_lvp_removal_line(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """Named LVP removal bills the $N/sf removal line.

 When LVP is named in a removal clause, with or without a new install; "Replace 300 sf of
 existing LVP with new LVP" names no removal verb and is the install only. Qty: stated removal
 sf, else the sized room(s) the removal names, else a HOLD asking for sf (no silent $N; the
 HOLD board takes no service call).
 """
    from job_counts import lvp_named_for_removal, stated_lvp_removal_sf

    # a named removal plus a new install bills both ("Remove 144 sf of old LVP and
    # install 300 sf of new LVP"). "Replace 300 sf of existing LVP with new LVP" names no removal
    # verb, so it stays the install only.
    if not rc or not lvp_named_for_removal(job or ""):
        return items
    out = [
        r for r in list(items or [])
        if str((r or {}).get("description") or "") != LVP_REMOVAL_ITEM
        and str((r or {}).get("description") or "") != f"HOLD — {LVP_REMOVAL_HOLD}"
    ]
    sf = stated_lvp_removal_sf(raw_job_text(job or "")) or stated_lvp_removal_sf(job or "")  # the typed job, as the install side
    if not sf:
        multi = lvp_room_area(job or "", "removal")
        sf = float(multi[0]) if multi else _room_floor_sf(job or "")
    card = _card_find_exact(rc, LVP_REMOVAL_ITEM)
    if sf and card and _card_has_real_band(card):
        out.append(_line(card, float(sf)))
    elif sf:
        out.extend(_hold_rows("LVP removal named; no removal line on this card", notes=f"{sf:g} sf. Ed sets the rate."))
    else:
        out.extend(_hold_rows(LVP_REMOVAL_HOLD, notes="LVP removal named with no area or room size. Give the sf."))
    return out


def strip_outlet_cover_text(text: str) -> str:
    """Blank outlet / receptacle / GFCI cover and plate wording (2026-11-11).

 "Remove and replace outlet covers" and "Install 6 outlet covers" are cover plates, not
 receptacles. A real outlet ask in the same job still reads.
 """
    # The whole phrase goes, count and GFCI word included: "Replace 6 GFCI outlet covers" is six
    # cover plates, not six GFCIs. "Install 6 GFCI outlets and covers" keeps its 6 GFCI.
    # switch plates follow the same rule ("Replace 6 switch plates" = no switch).
    return re.sub(
        _COVER_PHRASE_RE,
        lambda m: m.group(0) if not _COVER_DEVICE_RE.search(m.group(0)) else " cover plates ",
        str(text or ""),
    )


def _job_asks_ours_outlet(job: str) -> bool:
    """An outlet line only when the text asks to add/replace/move it AND it's ours."""
    text = normalize_elec_text(job or "")
    # "plug-in only" / "plug in range" / "appliance plugs in" is appliance connection, not an outlet ask.
    text = strip_appliance_plug_text(text)
    text = strip_outlet_cover_text(text)
    text = _strip_incidental_device_text(text)
    outlet_pat = rf"\b(?:{PLAIN_OUTLET_WORD}|{GFCI_WORD})\b"
    if not re.search(outlet_pat, text, re.I):
        return False
    try:
        import job_reader as _jr
        clauses = _jr._split_clauses(text)
    except Exception:
        clauses = re.split(r"[.!]", text)
    work = False
    for clause in clauses:
        clause = normalize_elec_text(clause or "")
        clause = strip_appliance_plug_text(clause)
        clause = strip_outlet_cover_text(clause)
        clause = _strip_incidental_device_text(clause)
        if not re.search(outlet_pat, clause, re.I):
            continue
        if re.search(
            r"\bis fine\b|\bare fine\b|working fine|by owner|covers by owner|not ours|"
            r"electricians?'?s?\s+(?:job|scope)|by others|someone else|"
            rf"get reused|reused|existing\s+(?:{PLAIN_OUTLET_WORD}|{GFCI_WORD})|"
            r"already\s+there|already\s+has|already\s+installed",
            clause,
            re.I,
        ):
            # keeps a kept or excluded GFCI at $N.: replacing that
            # existing GFCI or plain outlet is still our work, so do not skip the clause.
            if not (_existing_gfci_is_ours_work(clause) or _existing_plain_outlet_is_ours_work(clause)):
                continue
        if re.search(
            r"\b(?:add|replace|move|install|new|relocated?|put\s+in)\b|"
            rf"\d+\s+(?:{PLAIN_OUTLET_WORD}|{GFCI_WORD})",
            clause,
            re.I,
        ):
            work = True
        elif re.search(rf"\b{GFCI_WORD}\b", clause, re.I):
            # a named GFCI with no count and no add/replace verb is still an ask.
            work = True
    return work


# an existing, kept, or excluded GFCI is not ours. It never bills or shops a GFCI.
_GFCI_NOT_OURS_RE = re.compile(
    rf"\b(?:\d+\s+)?(?:existing|current|old)\s+{GFCI_WORD}\b(?:\s+(?:stays?|remains?|is\s+(?:fine|staying)|are\s+(?:fine|staying)))?|"
    rf"\b{GFCI_WORD}\s+(?:is|are)\s+(?:existing|already\s+(?:there|installed|in)|fine|staying|by\s+others|excluded|not\s+(?:ours|needed|included))\b|"
    rf"\b{GFCI_WORD}\s+(?:stays?|remains?)\b|"
    rf"\b(?:no|without|excluding|exclude|skip)\s+(?:new\s+|the\s+)?{GFCI_WORD}\b|"
    rf"\b(?:don'?t|do\s+not|doesn'?t)\s+need\s+(?:a\s+|any\s+|the\s+)?{GFCI_WORD}\b|"
    rf"\b{GFCI_WORD}\s+(?:not\s+(?:needed|included|ours)|excluded|by\s+others)\b",
    re.I,
)


# "replace / swap / change out / new in place of the existing GFCI" is still our work.
#a replace bills 1 GFCI at the new-device price.
_GFCI_WORK_BEFORE_RE = re.compile(
    r"\b(?:replace|replacing|swap|swapping|change|changing|upgrade|move|moving|relocate|fix|repair)\b[^.;,\n]{0,15}$|"
    r"\b(?:new\s+)?in\s+place\s+of\b[^.;,\n]{0,20}$",
    re.I,
)


def _existing_gfci_is_ours_work(text: str) -> bool:
    """True when the text asks to replace, swap, or change out an existing GFCI."""
    return replaced_existing_gfci_count(text) > 0


def _existing_plain_outlet_is_ours_work(text: str) -> bool:
    """True when the text asks to replace, swap, or change out existing plain outlet(s)."""
    clean = normalize_elec_text(text or "")
    if re.search(
        r"\bis fine\b|\bare fine\b|working fine|by owner|covers by owner|not ours|"
        r"electricians?'?s?\s+(?:job|scope)|by others|someone else|get reused|reused",
        clean,
        re.I,
    ):
        return False
    for m in re.finditer(
        rf"\b(?:(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\s+)?"
        rf"(?:existing|current|old)\s+{PLAIN_OUTLET_WORD}\b",
        clean,
        re.I,
    ):
        if _GFCI_WORK_BEFORE_RE.search(clean[max(0, m.start() - 30):m.start()]):
            return True
    return False


def replaced_existing_gfci_count(job: str) -> int:
    """How many existing GFCIs the job asks us to replace, swap, or change out.

 those GFCIs bill labor at the new-device price,
 but Shop only adds the device and wire nuts (no new box, 12-2, staples, or bags).
 A count is used as written ("replace 2 existing GFCIs" is 2). No number is 1.
 A kept or excluded existing GFCI is not counted.
 """
    text = normalize_elec_text(job or "")
    total = 0
    for m in re.finditer(rf"\b(?:(\d+)\s+)?(?:existing|current|old)\s+{GFCI_WORD}\b", text, re.I):
        if not _GFCI_WORK_BEFORE_RE.search(text[max(0, m.start() - 30):m.start()]):
            continue
        total += int(m.group(1)) if m.group(1) else 1
    return total


def _declined_gfci_spans(text: str) -> list:
    return [
        m.span() for m in _GFCI_NOT_OURS_RE.finditer(text)
        if not _GFCI_WORK_BEFORE_RE.search(text[max(0, m.start() - 30):m.start()])
    ]


def gfci_declined(job: str) -> bool:
    """True when the text says a GFCI is existing, kept, or excluded."""
    return bool(_declined_gfci_spans(normalize_elec_text(job or "")))


def strip_declined_gfci(job: str) -> str:
    """The job text with existing / kept / excluded GFCI phrases removed."""
    text = normalize_elec_text(job or "")
    for start, end in reversed(_declined_gfci_spans(text)):
        text = text[:start] + " " + text[end:]
    return text


def ours_elec_counts(job: str):
    """Stated electrical counts, plus a default of 1 when the job asks with no number.

 /: "existing GFCI", "GFCI stays", "no GFCI" are removed first, so they
 never bill or shop a GFCI.: "replace / swap / change out the existing GFCI"
 is not removed and bills as a new GFCI device.
 "6 outlet covers" is six cover plates, not six receptacles (2026-11-11).
 """
    job = strip_declined_gfci(job)
    counts = stated_elec_counts(strip_outlet_cover_text(job))
    text = normalize_elec_text(job or "")
    asked = _job_asks_ours_outlet(job)
    if counts.gfci == 0 and asked and re.search(rf"\b{GFCI_WORD}\b", text):
        counts = counts.with_defaults(gfci=1)
    elif counts.outlets == 0 and counts.gfci == 0 and asked:
        counts = counts.with_defaults(outlets=1)
    return counts


def elec_labor_qtys(job: str) -> tuple[int, int, int, int]:
    """Receptacle, GFCI, switch, and recessed labor quantities. Labor and Shop agree.

 kitchens usually only need one or two GFCIs at most. Plain kitchen
 outlets bill as regular receptacles. A named GFCI count is billed as GFCI in
 addition (6 outlets + 2 GFCIs = 6 receptacles + 2 GFCI), unless the text says
 the GFCIs are a subset (including / of which). If no GFCI is named but kitchen
 outlets are, convert up to 2 of those outlets to GFCI (1 if only 1 outlet).
 """
    counts = ours_elec_counts(job)
    # kitchens usually only need one or two GFCIs at most. Plain
    # kitchen outlets bill as regular receptacles. A named GFCI count is
    # billed as GFCI in addition, unless the text says the GFCIs are a subset.
    # If no GFCI is named but kitchen outlets are, convert up to 2 of those
    # outlets to GFCI (1 if only 1 outlet).
    if counts.gfci:
        gfci = counts.gfci
        if counts.gfci_is_additional:
            rec = counts.outlets
        else:
            rec = max(0, counts.outlets - counts.gfci)
    elif counts.outlets and _outlets_use_gfci(job) and not gfci_declined(job):
        gfci = min(2, counts.outlets)
        rec = counts.outlets - gfci
    else:
        rec, gfci = counts.outlets, counts.gfci
    return rec, gfci, counts.switches, counts.recessed


def single_pole_switch_qty(job: str, rc: Optional[dict], switches: int) -> int:
    """Switches left on Add new switch once 3-way switches move to the 3-way line ( / ).

 Only on a card with the 3-way switch line. "2 switches (3-way)" (trade_synonyms) is two
 3-way switches; "2 single-pole and 1 3-way pair" keeps 2 single-pole.
 """
    if not switches or not _card_find(rc, "3-way switch (labor)"):
        return int(switches or 0)
    from job_counts import stated_three_way
    return max(0, int(switches) - int(stated_three_way(job).switches_as_switches))


_WALL_OVEN_ITEM = (
    r"wall[-\s]?ovens?|in[-\s]?cabinet\s+(?:wall\s+)?ovens?|"
    r"built[-\s]?in\s+ovens?|"
    r"(?:cabinet|wall|cab)[-\s]?mount(?:ed)?\s+ovens?"
)


def _job_asks_wall_oven(job: str) -> bool:
    """Install|replace|new|R&R for a wall/built-in oven. Remove-only is not an install.

 Like-for-like set-in-cabinet wording also counts (card): slides/goes/sets into
 the existing cabinet — without inventing an install from remove-only.
 """
    text = job or ""
    if re.search(
        r"\b(?:no|without)\s+(?:the\s+)?(?:wall[-\s]?oven|built[-\s]?in\s+oven)\b",
        text,
        re.I,
    ):
        return False
    if _job_asks_named_install(text, _WALL_OVEN_ITEM):
        return True
    if not re.search(_WALL_OVEN_ITEM, text, re.I):
        return False
    # Positive set-in-cabinet cue (e.g. "wall oven slides into the cabinet thats there",
    # "wall oven goes in the existing cab").
    cab = r"cab(?:inet)?"
    return bool(
        re.search(
            rf"slides?\s+into|"
            rf"sets?\s+(?:back\s+)?(?:in(?:to)?\s+)(?:the\s+)?(?:existing\s+)?{cab}|"
            rf"goes?\s+(?:back\s+)?(?:in(?:to)?\s+)(?:the\s+)?(?:existing\s+)?{cab}|"
            rf"in\s+(?:the\s+)?existing\s+{cab}|"
            rf"{cab}\s+that'?s?\s+there|{cab}\s+that\s+is\s+there|"
            rf"into\s+(?:the\s+)?(?:existing\s+)?{cab}",
            text,
            re.I,
        )
    )


def _job_asks_cooktop_or_range(job: str) -> bool:
    """Cooktop or freestanding range/stove install — not wall oven, not range hood, not remove-only."""
    text = job or ""
    # Over-the-range / OTR microwave names a microwave mount, not a range hookup.
    cleaned = re.sub(
        r"\bover[\s-]?the[\s-]?range\b|\botr\b",
        " ",
        text,
        flags=re.I,
    )
    cleaned = re.sub(
        r"range\s+hoods?|(?:microwave[\s-]?)?hoods?|"
        rf"{_WALL_OVEN_ITEM}",
        " ",
        cleaned,
        flags=re.I,
    )
    if re.search(
        r"\b(?:no|without)\s+(?:the\s+)?(?:range|stove|cook[\s-]?tops?|range[\s-]?tops?)\b",
        cleaned,
        re.I,
    ):
        return False
    return _job_asks_named_install(
        cleaned,
        r"cook[\s-]?tops?|range[\s-]?tops?|freestanding\s+ranges?|\branges?\b|\bstoves?\b",
    )


def _job_asks_freestanding_range(job: str) -> bool:
    """Install freestanding range/stove (not cooktop-only, not range hood, not OTR)."""
    text = job or ""
    cleaned = re.sub(r"\bover[\s-]?the[\s-]?range\b|\botr\b", " ", text, flags=re.I)
    cleaned = re.sub(r"range\s+hoods?", " ", cleaned, flags=re.I)
    cleaned = re.sub(rf"{_WALL_OVEN_ITEM}", " ", cleaned, flags=re.I)
    if re.search(
        r"\b(?:no|without)\s+(?:the\s+)?(?:freestanding\s+)?(?:range|stove)\b",
        cleaned,
        re.I,
    ):
        return False
    return _job_asks_named_install(
        cleaned,
        r"freestanding\s+ranges?|(?:gas|electric)\s+ranges?|\branges?\b|\bstoves?\b",
    )


def _range_size_inches(job: str) -> Optional[int]:
    """Width in inches for a freestanding range when stated (30\", 36 in, …)."""
    text = job or ""
    cleaned = re.sub(r"\bover[\s-]?the[\s-]?range\b|\botr\b", " ", text, flags=re.I)
    cleaned = re.sub(r"range\s+hoods?", " ", cleaned, flags=re.I)
    m = re.search(
        r"\b(\d{2})\s*(?:[\"”]|in(?:ch(?:es)?)?)?\s*"
        r"(?:gas|electric|freestanding)?\s*(?:freestanding\s+)?"
        r"(?:gas|electric)?\s*(?:ranges?|stoves?)\b",
        cleaned,
        re.I,
    )
    if m:
        n = int(m.group(1))
        if 20 <= n <= 48:
            return n
    m = re.search(
        r"(?:freestanding|gas|electric)\s+(?:gas|electric)?\s*"
        r"(?:range|stove)\s*(?:is\s+|at\s+|of\s+)?"
        r"(\d{2})\s*(?:[\"”]|in(?:ch(?:es)?)?)?",
        cleaned,
        re.I,
    )
    if m:
        n = int(m.group(1))
        if 20 <= n <= 48:
            return n
    return None


def _range_fuel(job: str) -> str:
    text = job or ""
    if re.search(r"\bgas\b", text, re.I):
        return "gas"
    if re.search(r"\belectric\b", text, re.I):
        return "electric"
    # Test & Docs (2026-11-19): a 240V / stated-amps circuit with the range means an electric range.
    try:
        import job_counts as _jc

        if _jc.range_circuit_says_electric(text):
            return "electric"
    except Exception:  # pragma: no cover
        pass
    return "gas"


def _range_hookup_customer_description(job: str) -> Optional[str]:
    """Customer board wording for freestanding range install.

 Never 'Replace gas cook top'. Size when stated: Hook up new 30\" gas range.
 """
    if not _job_asks_freestanding_range(job):
        return None
    fuel = _range_fuel(job)
    size = _range_size_inches(job)
    if size:
        return f'Hook up new {size}" {fuel} range'
    return f"Hook up new {fuel} range"


def _is_wall_oven_row(row: dict) -> bool:
    desc = str((row or {}).get("description") or "").lower()
    return bool(re.search(r"wall oven|in-cabinet wall oven|cabinet[-\s]?mount(?:ed)?\s+oven", desc, re.I))


def _is_range_cooktop_hookup_row(row: dict) -> bool:
    desc = str((row or {}).get("description") or "").lower()
    if _is_wall_oven_row(row):
        return False
    return bool(
        re.search(
            r"range\s*/\s*cooktop hookup|cooktop hookup|"
            r"hook up new\s+(?:\d{2}\"\s+)?(?:gas|electric)\s+range|"
            r"hook up (?:gas|electric)\s+cooktop",
            desc,
            re.I,
        )
    )


def _apply_appliance_hookups(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """Wall oven / cooktop-range install lines only when that item type is installed.

 Remove-only wall oven or cooktop never invents an install. Freestanding range
 install → Range / cooktop hookup only (no wall-oven install, no separate cooktop install).
 """
    if not rc:
        return items
    out = list(items or [])
    asks_oven = _job_asks_wall_oven(job)
    asks_cook = _job_asks_cooktop_or_range(job)
    out = [r for r in out if not _is_extra_cooktop_install_row(r)]
    if not asks_oven:
        out = [r for r in out if not _is_wall_oven_row(r)]
    if not asks_cook:
        out = [r for r in out if not _is_range_cooktop_hookup_row(r)]
    if asks_oven and not asks_cook:
        out = [r for r in out if not _is_range_cooktop_hookup_row(r)]
    if asks_oven and not any(_is_wall_oven_row(r) for r in out):
        card = _card_find(rc, "in-cabinet wall oven") or _card_find(rc, "wall oven installation")
        if card:
            out.append(_line(card, 1))
    if asks_cook and not any(_is_range_cooktop_hookup_row(r) for r in out):
        card = _card_find(rc, "range / cooktop hookup")
        if card:
            label = _range_hookup_customer_description(job)
            out.append(_line(card, 1, description=label) if label else _line(card, 1))
    # Rename existing hookup row when freestanding range install is named.
    range_label = _range_hookup_customer_description(job)
    if range_label:
        renamed = []
        for r in out:
            if _is_range_cooktop_hookup_row(r):
                row = dict(r)
                row["description"] = range_label
                renamed.append(row)
            else:
                renamed.append(r)
        out = renamed
    seen_cook = False
    seen_oven = False
    deduped = []
    for r in out:
        if _is_range_cooktop_hookup_row(r):
            if seen_cook:
                continue
            seen_cook = True
        if _is_wall_oven_row(r):
            if seen_oven:
                continue
            seen_oven = True
        deduped.append(r)
    return deduped


def _job_says_no_faucet(job: str) -> bool:
    return bool(re.search(r"\b(?:no|without|skip)\s+(?:the\s+)?faucets?\b", job or "", re.I))


def _job_says_no_new_circuit(job: str) -> bool:
    """Circuit exists / not asked. Never add 240V or home-run from these words."""
    return bool(
        re.search(
            r"\bno new circuits?\b|"
            r"\b(?:dont|don't|do not)\s+need\s+a?\s*new\s+circuits?\b|"
            r"circuit is already there|"
            r"circuit already there|"
            r"existing circuit is fine|"
            r"circuit is fine|"
            r"off the existing switch",
            job or "",
            re.I,
        )
    )


def _job_says_replace_faucet(job: str) -> bool:
    """Replace/swap an existing faucet. Wins over new sink/vanity/counter on the same job.

 Same clause only — `new faucet. Swap the range hood` is not a faucet swap.
 """
    text = re.sub(
        r"\b(?:replace|swap|remove and replace)\b[^.!?\n]{0,40}(?:range\s+)?hoods?",
        " ",
        job or "",
        flags=re.I,
    )
    return bool(
        re.search(
            r"\b(?:replace|swap|remove and replace)\b[^.!?\n]{0,48}\bfaucets?|"
            r"\bfaucets?[^.!?\n]{0,32}\b(?:replace|swap)",
            text,
            re.I,
        )
    )


def _faucet_job_without_sink_phrases(job: str) -> str:
    """Strip kitchen/lav/vanity/sink faucet phrases so bath/shower/tub faucet can be seen."""
    text = job or ""
    text = re.sub(r"kitchen\s+faucets?", " ", text, flags=re.I)
    text = re.sub(r"lav(?:atory)?\s+faucets?", " ", text, flags=re.I)
    text = re.sub(r"(?:bathroom|bath)\s+sink\s+faucets?", " ", text, flags=re.I)
    text = re.sub(r"sink\s+faucets?", " ", text, flags=re.I)
    text = re.sub(r"vanity.{0,16}faucets?", " ", text, flags=re.I)
    return text


def _job_asks_tub_shower_faucet(job: str) -> bool:
    """Bath/shower/tub + a named faucet (install/replace). Valve-only is not this line."""
    if _job_says_no_faucet(job):
        return False
    import approved_lines as _al

    job = _al.faucet_text(job)  # "master bath faucet" is a bathroom's sink faucet; "caulk the tub" is not a faucet
    text = _faucet_job_without_sink_phrases(job)
    if not re.search(r"\bfaucets?\b", text, re.I):
        return False
    if re.search(r"\b(?:no|without|skip)\s+(?:the\s+)?(?:tub|shower|bath)\s+faucet", text, re.I):
        return False
    # (3:31 PM ET): "bathroom faucet" is the lav / vanity faucet, not the tub / shower faucet. Tub,
    # shower, tub/shower and a plain "bath faucet" (the tub) stay here.
    return bool(
        re.search(
            r"(?:\bbath\b(?!room)|bathtub|shower|\btub).{0,48}\bfaucets?\b|"
            r"\bfaucets?\b.{0,48}(?:\bbath\b(?!room)|bathtub|shower|\btub\b)|"
            r"tub/shower\s+faucet|"
            r"\bbath\s+faucets?\b|"
            r"\bshower\s+faucets?\b|"
            r"\btub\s+faucets?\b",
            text,
            re.I,
        )
    )


def _job_asks_sink_faucet(job: str) -> bool:
    """Kitchen, lav, vanity, or sink + faucet. Not bath/shower/tub faucet."""
    if _job_says_no_faucet(job):
        return False
    import approved_lines as _al

    text = _al.faucet_text(job)
    if _job_asks_tub_shower_faucet(job):
        if re.search(
            r"kitchen\s+faucets?|lav(?:atory)?\s+faucets?|"
            r"(?:bathroom|bath)\s+sink\s+faucets?|sink\s+faucets?|"
            r"\bbathroom\s+faucets?|"                     # Ed 3:31 PM: beside a shower faucet, still the lav faucet
            r"vanity.{0,16}faucets?",
            text,
            re.I,
        ):
            return True
        # Counted sink faucets beside a tub/shower faucet (stated_sink_faucet_count skips tub/shower).
        return bool(stated_sink_faucet_count(text))
    if re.search(
        r"kitchen\s+faucets?|lav(?:atory)?\s+faucets?|"
        r"(?:bathroom|bath)\s+sink\s+faucets?|sink\s+faucets?|"
        r"vanity.{0,16}faucets?",
        text,
        re.I,
    ):
        return True
    if re.search(r"\b(?:kitchen|lav(?:atory)?|vanity|sinks?)\b", text, re.I) and re.search(
        r"\bfaucets?\b", text, re.I
    ):
        return True
    # (3:31 PM ET): "Replace bathroom faucet" is the lav / vanity (sink) faucet line.
    if re.search(r"\bbathroom\b.{0,24}\bfaucets?\b|\bfaucets?\b.{0,24}\bbathroom\b", text, re.I):
        return True
    # A bare counted ask ("Install 3 faucets") is sink faucets ( Q9a). Tub/shower handled above.
    if stated_sink_faucet_count(text):
        return True
    return False


def _job_asks_named_kitchen_faucet(job: str) -> bool:
    """Sink faucet in a kitchen job. Tub/shower faucets are not this line."""
    return _job_asks_sink_faucet(job)


def _tub_shower_uses_install(job: str) -> bool:
    """Open valve: bath gut, open walls, or new rough-in. Else replace in a finished wall."""
    return bool(
        re.search(
            r"bath(?:room)?\s+gut|gut\s+(?:the\s+)?bath(?:room)?|"
            r"open\s+walls|walls\s+open|"
            r"new\s+rough[\s-]?in|rough[\s-]?in",
            job or "",
            re.I,
        )
    )


def _sink_faucet_uses_install(job: str) -> bool:
    """New sink/vanity/counter, gut/rough-in, or an install verb on the faucet.

 Replace/swap on the faucet wins. A list such as
 "install 3 doors, 1 vanity faucet" is an install, not a swap.
 """
    if _job_says_replace_faucet(job):
        return False
    if re.search(
        r"new\s+(?:sink|vanity|counter)|"
        r"install(?:ing)?\s+(?:a\s+|the\s+)?(?:kitchen\s+|bathroom\s+|bath\s+)?(?:sink|vanity|counter)|"
        r"undermount\s+sink|drop[\s-]?in\s+sink|"
        r"counter[\s-]?tops?.{0,40}sink|sink.{0,40}counter|"
        # Ed 9:06 PM ET Nov 23: "Install a new faucet on the existing countertop." stays the install line ($N).
        r"faucets?\s+(?:on|in|at|into|onto)\s+(?:the\s+|our\s+)?(?:existing\s+|current\s+)?(?:counter[\s-]?tops?|counters?)\b|"
        r"open\s+walls|walls\s+open|new\s+rough[\s-]?in|rough[\s-]?in|"
        r"bath(?:room)?\s+gut|gut\s+(?:the\s+)?bath(?:room)?",
        job or "",
        re.I,
    ):
        return True
    if not _job_asks_sink_faucet(job):
        return False
    faucet_pat = (
        r"kitchen\s+faucets?|lav(?:atory)?\s+faucets?|"
        r"(?:bathroom|bath)\s+sink\s+faucets?|sink\s+faucets?|vanity.{0,16}faucets?|"
        r"\bbathroom\s+faucets?"                         # Ed 3:31 PM: the lav faucet, install or replace by its verb
    )
    try:
        import job_reader as _jr

        clauses = _jr._split_clauses(job or "")
    except Exception:
        clauses = [job or ""]
    for clause in clauses:
        if not re.search(faucet_pat, clause or "", re.I):
            continue
        if re.search(r"\b(?:install(?:ing)?|put\s+in|new)\b", clause or "", re.I):
            return True
    return False


_VANITY_SINK_PHRASE = (
    r"\b(?:bath(?:room)?|vanity)\s+sinks?\b|"
    r"\bsink\s+vanit(?:y|ies)\b|"
    r"\bvanit(?:y|ies)\s+sinks?\b|"
    r"\bsinks?\b.{0,16}\bvanit(?:y|ies)\b"
)
_EXPLICIT_KITCHEN_SINK = (
    r"\bkitchen\s+sinks?\b|(?:under[\s-]?mount|drop[\s-]?in)\s+sinks?\b"
)


def _job_without_vanity_accessories(job: str) -> str:
    """Vanity faucet, light, mirror, or top is not a vanity cabinet."""
    text = re.sub(
        r"\bvanit(?:y|ies)\s+(?:faucets?|lights?|light\s+bars?|mirrors?|tops?)\b",
        " ",
        job or "",
        flags=re.I,
    )
    import approved_lines as _al

    text = _al.without_run_words(text)  # "3 vanity plumbing runs" is not 3 vanities
    return re.sub(r"(?:sink|vanity|lav(?:atory)?)\s+faucets?", " ", text, flags=re.I)


def _job_text_is_vanity_or_bath_sink(job: str) -> bool:
    """Vanity install or a vanity/bath sink phrase. Not 'sink' merely near 'bathroom'."""
    text = _job_without_vanity_accessories(job)
    if re.search(_VANITY_SINK_PHRASE, text, re.I):
        return True
    return _job_asks_named_install(text, r"\bvanit(?:y|ies)\b")


def _job_asks_named_kitchen_sink(job: str) -> bool:
    """Install kitchen sink only on install|replace|new|R&R for that sink. Remove-only is demo.

 A vanity (or 'sink vanity') wins even when a canonical 'Install kitchen sink.'
 pin is also in the text. That pin must not stack bare Sink on the vanity.
 A real kitchen / undermount / drop-in sink with no vanity still returns True.
 """
    text = re.sub(r"sink\s+faucets?", " ", job or "", flags=re.I)
    if re.search(r"\b(?:no|without|skip)\s+(?:the\s+)?(?:kitchen\s+)?sinks?\b", text, re.I):
        return False
    if _job_text_is_vanity_or_bath_sink(text):
        # Drop only the canonical pin. A typed kitchen / undermount sink stays.
        stripped = re.sub(r"\binstall kitchen sink\.", " ", text, flags=re.I)
        if not re.search(_EXPLICIT_KITCHEN_SINK, stripped, re.I):
            return False
    elif re.search(
        r"\b(?:bath(?:room)?|vanity)\s+sinks?\b|"
        r"\bsinks?\b.{0,24}\b(?:bath(?:room)?|vanity)\b",
        text,
        re.I,
    ) and not re.search(_EXPLICIT_KITCHEN_SINK, text, re.I):
        return False
    return _job_asks_named_install(
        text,
        r"(?:kitchen\s+)?sinks?|(?:under[\s-]?mount|drop[\s-]?in)\s+sinks?",
    )


def _job_asks_range_hood(job: str) -> bool:
    text = job or ""
    if re.search(
        r"\b(?:no|without|skip)\s+(?:the\s+)?(?:range\s+)?hoods?\b|"
        r"(?:range\s+)?hoods?\s+(?:is\s+|are\s+)?(?:excluded|n/?a|not applicable)\b",
        text,
        re.I,
    ):
        return False
    try:
        import job_reader as _jr

        return _jr._clause_asks_install(text, r"(?:range\s+)?hoods?|microwave[\s-]?hood")
    except Exception:
        return bool(
            re.search(
                r"(?:install|replace|swap|new|remove and replace).{0,32}(?:range\s+)?hoods?\b|"
                r"(?:range\s+)?hoods?\b.{0,32}(?:install|replace|swap)",
                text,
                re.I,
            )
        )


def _job_asks_backsplash_tile(job: str) -> bool:
    text = job or ""
    if re.search(
        r"\b(?:no|without|skip)\s+(?:the\s+)?(?:backsplash|backslash|splash)\b|"
        r"(?:backsplash|backslash|splash)\s+(?:is\s+|are\s+)?(?:excluded|n/?a|not applicable)\b",
        text,
        re.I,
    ):
        return False
    if re.search(
        r"\b(?:GC|general\s+contractor)\s+handles?.{0,40}(?:backsplash|backslash|splash)\b",
        text,
        re.I,
    ):
        return False
    return bool(
        re.search(
            r"backsplash|backslash|"
            r"replace.{0,40}(?:with\s+)?tiles?|"
            r"tile(?:d|s)?\s+(?:the\s+)?(?:backsplash|backslash|splash)",
            text,
            re.I,
        )
        and re.search(r"backsplash|backslash|splash", text, re.I)
        and re.search(
            r"(?:install|replace|new|tile|put\s+(?:in|up)|hang)",
            text,
            re.I,
        )
    )


_STONE_MAT = r"(?:quartz|granite|solid[\s-]?surface|laminate|stone)"
_TOP_WORD = r"(?:counter[\s-]?tops?|counters?|tops?)"
_INCH_PAIR = (
    r'(?:\d+(?:\.\d+)?\s*(?:["”]|in(?:ch(?:es)?)?)?\s*[x×]\s*'
    r'\d+(?:\.\d+)?\s*(?:["”]|in(?:ch(?:es)?)?)?(?!\s*(?:ft|feet|foot)))'
)


def _strip_counter_tearout(text: str) -> str:
    """Drop remove/tear-out counter phrases so leftover new/install still counts."""
    text = text or ""
    # "old laminate counter … comes out" / rip out / tear-out / remove
    text = re.sub(
        rf"(?:old\s+|existing\s+)?"
        rf"(?:{_INCH_PAIR}\s+)?"
        rf"(?:{_STONE_MAT}\s+)?{_TOP_WORD}"
        rf"[^.]{{0,40}}(?:comes?\s+out|goes?\s+out|torn\s+out)",
        " ",
        text,
        flags=re.I,
    )
    return re.sub(
        rf"(?:tear[\s-]?out|remove(?!\s+and\s+replace)|rip(?:ping)?(?:\s+out)?)\s+"
        rf"(?:old\s+|existing\s+)?"
        rf"(?:{_INCH_PAIR}\s+)?"
        rf"(?:{_STONE_MAT}\s+)?{_TOP_WORD}",
        " ",
        text,
        flags=re.I,
    )


def _job_asks_stone_counter_install(job: str) -> bool:
    """New/install stone or laminate top/counter. Tear-out/remove-only is not an install."""
    text = _strip_counter_tearout(mask_island_countertop(job or ""))
    if re.search(r"\b(?:no|without|skip)\s+counters?\b", text, re.I):
        return False
    # Drop cook/stove "top" so Replace cook top is not a counter install.
    text = re.sub(r"\b(?:cook\s*tops?|stove\s*tops?|range\s*tops?)\b", " ", text, flags=re.I)
    # Same clause must ask install|replace|new|R&R for the counter — never from remove alone.
    # counter/countertop, stone+top, new stone sized as a run, or stone "goes back" with size.
    return _job_asks_named_install(
        text,
        rf"counter[\s-]?tops?|counters?\b|"
        rf"(?:{_STONE_MAT})\s+tops?\b|{_STONE_MAT}\s+counter|"
        rf"(?:{_STONE_MAT})\b(?=[^.]{{0,48}}(?:long|deep|\blf\b|lin|goes\s+back|comes\s+back|{_INCH_PAIR}))",
    )


_COUNTER_ASK = re.compile(
    r"\b(?:install\w*|replac\w*|new|put\s+in|set)\s+(?:(?:the|a|an|new|all|kitchen|quartz|granite|laminate|stone|"
    r"solid[\s-]?surface|butcher[\s-]?block)\s+)*counter(?:[\s-]?tops?|s)?\b|"
    r"\bcounter(?:[\s-]?tops?|s)?\s+(?:install|replacement|replaced|swap)\b", re.I)


# ET review of e5daa53 (4): "Remove the countertop and install a new one." asks for a new countertop.
_COUNTER_NEW_ONE = re.compile(
    r"\b(?:remov\w*|tear\w*\s+out|rip\w*\s+out|take\s+out|pull\w*\s+out|demo\w*)\s+(?:(?:the|old|existing|kitchen)\s+)*"
    r"counter(?:[\s-]?tops?|s)?\b(?:[^.;!?\n]{0,40}?|[^.;!?\n]{0,40}[.;!?]\s+[^.;!?\n]{0,20}?)"
    r"\b(?:install\w*|put\s+in|set|add)\s+(?:a\s+)?new\s+(?:one|ones|1)\b", re.I)


def countertop_lf_missing(job: str) -> bool:
    """(11:11 AM ET): a countertop install or replace ask with no counter length (a HOLD, no line)."""
    # Ed 8:32 PM ET Nov 23: "a cooktop in the existing countertop" asks for no countertop.
    #island-attached countertop lengths bill as island base lf, not kitchen countertop.
    typed = mask_existing_place(mask_island_countertop(raw_job_text(job or "")))
    job = mask_existing_place(mask_island_countertop(job or ""))
    asked = (_job_asks_stone_counter_install(job) or bool(_COUNTER_ASK.search(_strip_counter_tearout(typed)))
             or bool(_COUNTER_NEW_ONE.search(typed)))
    return asked and not (_countertop_install_lf(job) or _countertop_install_lf(typed))


def _drop_countertop_without_lf(job: str, items: Optional[list]) -> Optional[list]:
    """No counter length: no "Install countertop (labor)" row at a made-up quantity (Ed 11:11 AM)."""
    if not countertop_lf_missing(job):
        return items
    return [r for r in (items or []) if not _desc_l(r).startswith("install countertop")]


def _job_asks_ceiling_fan(job: str) -> bool:
    return bool(re.search(r"ceiling\s+fan", job or "", re.I))


def _job_asks_named_kitchen_work(job: str) -> bool:
    """Any named kitchen card task from job words. Not fitted to one golden's phrasing."""
    return bool(
        _job_asks_named_kitchen_sink(job)
        or _job_asks_stone_counter_install(job)
        or _job_asks_range_hood(job)
        or _job_asks_wall_oven(job)
        or _job_asks_cooktop_or_range(job)
        or _job_asks_backsplash_tile(job)
        or _job_asks_fixture(job, "disposal")
        or (
            _job_asks_named_kitchen_faucet(job)
            and re.search(r"\bkitchen\b", job or "", re.I)
        )
    )


_COAT_LIST = re.compile(r"\b(?:\d|one|two|three)\s*(?:finish\s+)?coats?\b", re.I)
_COAT_LIST_OTHER_WORK = re.compile(r"\b(?:install\w*|replac\w*|hang\w*|remov\w*|demo\w*|new)\b", re.I)


def coat_list_names(job: str, word: str) -> bool:
    """Card merge: a painter's coat list names what is painted with no paint verb of its own:
 "Paint the living room 17x23. Ceilings 1 coat, walls 2 coats, trim and 4 doors one side, 1 coat." The Paint card read
 that list; General dropped the trim and the doors. True when the job says paint and a sentence with a coat count
 names `word` and no other work."""
    text = re.sub(r"\b(lf|ft|in|sq|sf|no|approx)\.", r"\1", job or "", flags=re.I)
    if not re.search(r"\bpaint", text, re.I):
        return False
    for sentence in re.split(r"[.;\n]+", text):
        if _COAT_LIST.search(sentence) and re.search(word, sentence, re.I) and not _COAT_LIST_OTHER_WORK.search(sentence) \
                and not re.search(r"\b(?:no|not|without|skip|except|excluding)\b", sentence, re.I):
            return True
    return False


def _job_asks_trim_paint(job: str) -> bool:
    text = _scope.strip_negated_finish_phrases(job_for_model(job or ""))
    # "80 Lf. of trim": a unit abbreviation's period is not a sentence end ( P7).
    text = re.sub(r"\b(lf|ft|in|sq|sf|no|approx)\.", r"\1", text, flags=re.I)
    if re.search(
        r"\b(?:no|without|skip)\s+(?:the\s+)?trim\b|"
        r"(?:dont|don't|do not)\s+touch(?:\s+the)?\s+trim",
        text,
        re.I,
    ):
        return False
    if coat_list_names(job or "", r"\btrim\b|\bbase\s*/\s*casing\b|\bcasing\b"):
        return True
    return bool(
        re.search(
            # Same sentence, up to 80 chars ( P7: "paint 400 sf of new drywall walls, 2 coats, and 120 lf of trim").
            r"\bpaint(?:ing)?\b[^.]{0,80}\btrim\b|\btrim\b[^.]{0,80}\bpaint(?:ing)?\b|"
            r"\bpaint(?:ing)?\b.{0,48}\bbase\s*/\s*casing\b|"
            r"\bbase\s*/\s*casing\b.{0,48}\bpaint(?:ing)?\b|"
            r"\bpaint(?:ing)?\b.{0,48}\bcasing\b|\bcasing\b.{0,48}\bpaint(?:ing)?\b",
            text,
            re.I,
        )
    )


def _job_asks_paint_walls_or_ceiling(job: str) -> bool:
    """True when the job names paint for walls and/or ceiling (not trim-only / touch-up)."""
    if not _job_says_paint(job):
        return False
    if _is_paint_touch_job(job) or _is_paint_punch_job(job):
        return False
    text = job_for_model(job or "")
    return bool(
        re.search(
            r"\bpaint(?:ing)?\b[^.]{0,100}\b(?:walls?|ceilings?)\b|"
            r"\b(?:walls?|ceilings?)\b[^.]{0,100}\bpaint(?:ing)?\b|"
            r"\bpaint\s*[-–:]\s*(?:walls?|ceilings?)|"
            r"\bwalls?\s*(?:&|and|,)\s*ceilings?\b.{0,40}\bpaint|"
            r"\bwalls?\s*(?:&|and|,)\s*ceilings?\s+get\s+paint",
            text,
            re.I,
        )
    )


def _card_has_paint_trim_line(rc: Optional[dict]) -> bool:
    if not rc:
        return False
    return bool(
        _card_find(rc, "paint base / casing")
        or _card_find(rc, "paint trim")
        or _card_find(rc, "paint window sash")
    )


def _board_has_trim_paint_line(items: Optional[list]) -> bool:
    return any(
        re.search(
            r"paint base\s*/\s*casing|\bpaint trim\b|paint window sash",
            str((row or {}).get("description") or ""),
            re.I,
        )
        for row in (items or [])
    )


def trim_paint_sheet_note(
    job: str, rc: Optional[dict] = None, items: Optional[list] = None
) -> Optional[str]:
    """Job named trim paint and this card has no trim-paint line — Ed prices it.

 Never emit NO RATE when Paint base/casing (or paint trim) is already on the board
 or on the rate card. Bare 'trim' with no paint word is a sheet note, not a invent.
 """
    text = _scope.strip_negated_finish_phrases(job_for_model(job or ""))
    if re.search(
        r"\b(?:no|without|skip)\s+(?:the\s+)?trim\b|"
        r"(?:dont|don't|do not)\s+touch(?:\s+the)?\s+trim",
        text,
        re.I,
    ):
        return None
    if _job_asks_trim_paint(job):
        if _board_has_trim_paint_line(items) or _card_has_paint_trim_line(rc):
            return None
        return "Trim paint — NO RATE"
    if re.search(r"\btrim\b", text, re.I) and not re.search(
        r"\bbaseboards?\b|3-1/4|3-14|3\.25|door\s+casing|\bcasing\b|prehung|"
        r"cabinet\s+trim|trim[\s-]?out",
        text,
        re.I,
    ):
        return "Trim needs a type to price (baseboard, casing, or paint)"
    return None


ACCESS_HOLE_NOTE = "Access-hole patching not included."


def _is_demo_only_job(job: str) -> bool:
    return _scope.parse_scope_flags(job or "").demo_only


def _demo_only_board(job: str, items: Optional[list]) -> list:
    """Demo only / demolition only → Demolition labor line, drop every other Qwen row."""
    demo = [r for r in (items or []) if _is_demo_labor_row(r)]
    if demo:
        return demo[:1]
    seeded = dump_fee_items(job) or []
    return [r for r in seeded if _is_demo_labor_row(r)]


def _job_mentions_access_hole(job: str) -> bool:
    text = job or ""
    if re.search(r"access[-\s]?holes?", text, re.I):
        return True
    return bool(
        re.search(r"walls?\s+stay", text, re.I)
        and re.search(r"patch(?:ing)? by others", text, re.I)
    )


def _access_hole_count(job: str) -> Optional[int]:
    """Stated count only. 'access-hole patching by others' has no count."""
    m = re.search(
        r"\b(\d+)\s+(?:access[-\s]?holes?|small\s+holes?)",
        strip_size_pairs(job or ""),
        re.I,
    )
    if not m:
        return None
    n = int(m.group(1))
    if 1 <= n <= 40:
        return n
    return None


def _is_patch_small_hole_row(row: dict) -> bool:
    return "patch drywall small hole" in str((row or {}).get("description") or "").lower()


def access_hole_sheet_note(job: str) -> Optional[str]:
    if not _job_mentions_access_hole(job):
        return None
    if _access_hole_count(job):
        return None
    try:
        import approved_lines as _al
        if _al.hole_patch_asked(job):
            return None
    except ImportError:  # pragma: no cover
        pass
    return ACCESS_HOLE_NOTE


def _apply_access_hole_patch(
    job: str, items: Optional[list], rc: Optional[dict]
) -> Optional[list]:
    """Price Patch drywall small hole only when a count is stated; else sheet note."""
    if _is_paint_punch_job(job):
        return items
    if not _job_mentions_access_hole(job):
        return items
    out = [r for r in (items or []) if not _is_patch_small_hole_row(r)]
    n = _access_hole_count(job)
    if n and rc:
        # counted holes are the Small drywall patch rows ($N-$N first, $N-$N more). The $N-$N
        # row is only for uncounted spot patches inside a paint touch-up, and for a card without the Small rows.
        first = _card_find(rc, "small drywall patch", "first hole")
        more = _card_find(rc, "small drywall patch", "additional hole")
        card = _card_find(rc, "patch drywall small hole")
        if first and not any(_is_small_patch_line(r) for r in out):
            out.append(_line(first, 1))
            if more and n > 1:
                out.append(_line(more, n - 1))
        elif not first and card:
            out.append(_line(card, n))
    return out


def _is_bathroom_reno_package_row(row: dict) -> bool:
    return "small-to-medium bathroom renovation" in str(
        (row or {}).get("description") or ""
    ).lower()


def _is_systems_only_dropped_row(row: dict) -> bool:
    """Paint / rock / finish / kitchen / bath rows on systems-only or walls-stay jobs."""
    if _is_patch_small_hole_row(row):
        return False
    if _is_paint_work_row(row):
        return True
    if _is_bathroom_reno_package_row(row):
        return True
    desc = str((row or {}).get("description") or "")
    return bool(
        re.search(
            r"\bfram(?:e|ing)\b|\bsheetrock\b|\bdrywall\b|"
            r"\binsulat(?:e|ion)\b|"
            r"finish(?:ing)?\s+(?:electric|electrical|plumb)|"
            r"\bdevices?\b|\bswitches?\b|\boutlets?\b|"
            r"\bfaucet\b|\btoilet\b|\bvanit|"
            r"\bcabinet|\btile\b|\blvp\b|"
            r"\bkitchen\b|"
            r"haul\s+trash|haul\s+to\s+dump|trash\s+removal|remove\s+old|"
            r"kitchen\s+dump",
            desc,
            re.I,
        )
    )


def _inch_pair(text: str) -> Optional[tuple[float, float]]:
    m = re.search(
        r'(\d+(?:\.\d+)?)\s*(?:["”]|in(?:ch(?:es)?)?)?\s*(?:[x×]|by)\s*'
        r'(\d+(?:\.\d+)?)\s*(?:["”]|in(?:ch(?:es)?)?)?(?!\s*(?:ft|feet|foot))',
        text or "",
        re.I,
    )
    if not m:
        return None
    return float(m.group(1)), float(m.group(2))


def _countertop_run_lf(a: float, b: float) -> float:
    """Width inches → lin ft. Longer side is the run (96\" x 25\" → 8 lf)."""
    inches = max(a, b)
    return round(inches / 12.0, 2)


def _size_near_item(
    text: str, item_pat: str, max_gap: int = 48, *, closest_room: bool = False
) -> Optional[tuple[float, float]]:
    """WxH belonging to the item, typed before OR after the item word.

 A room size (ft / foot marks / nearer room word) is never a countertop size.
 """
    best = None
    best_dist = 10**9
    room_pat = (
        r"kitchen|bedroom|bath(?:room)?|hallway|hall|room|dining|living|"
        r"stairwell|stairway|stairs?"
    )
    for im in re.finditer(item_pat, text or "", re.I):
        center = (im.start() + im.end()) // 2
        for sm in re.finditer(
            r"(\d+(?:\.\d+)?)\s*(?:['’′]|ft|feet|foot|in(?:ch(?:es)?)?|[\"”])?\s*"
            r"(?:long\s+)?(?:[x×]|by)\s*"
            r"(\d+(?:\.\d+)?)\s*(?:['’′]|ft|feet|foot|in(?:ch(?:es)?)?|[\"”])?"
            r"(?:\s*deep)?",
            text or "",
            re.I,
        ):
            span = sm.group(0)
            if re.search(r"['’′]|\b(?:ft|feet|foot)\b", span, re.I):
                continue
            win_start = max(0, sm.start() - 48)
            window = (text or "")[win_start: sm.end() + 48]
            if closest_room:
                sm_lo, sm_hi = sm.start() - win_start, sm.end() - win_start
                room_matches = list(re.finditer(room_pat, window, re.I))
                if room_matches:
                    item_matches = list(re.finditer(item_pat, window, re.I))
                    def _win_dist(m):
                        if m.start() <= sm_hi and m.end() >= sm_lo:
                            return 0
                        return min(abs(m.start() - sm_hi), abs(m.end() - sm_lo))
                    best_room = min(_win_dist(m) for m in room_matches)
                    if not item_matches or best_room < min(_win_dist(m) for m in item_matches):
                        continue
            elif re.search(room_pat, window, re.I):
                item_here = re.search(item_pat, window, re.I)
                room_here = re.search(room_pat, window, re.I)
                if room_here and (
                    item_here is None
                    or abs(room_here.start() - 48) < abs(item_here.start() - 48)
                ):
                    continue
            dist = min(abs(sm.start() - im.end()), abs(im.start() - sm.end()), abs(sm.start() - center))
            lo, hi = min(sm.end(), im.end()), max(sm.start(), im.start())
            gap = (text or "")[lo:hi]
            if len(gap) > max_gap:
                continue
            if dist < best_dist:
                best_dist = dist
                best = (float(sm.group(1)), float(sm.group(2)))
        for sm in re.finditer(
            r'(\d+(?:\.\d+)?)\s*(?:["”]|in(?:ch(?:es)?)?)?\s*long\b'
            r'.{0,48}?(\d+(?:\.\d+)?)\s*(?:["”]|in(?:ch(?:es)?)?)?\s*deep',
            text or "",
            re.I | re.S,
        ):
            dist = min(abs(sm.start() - im.end()), abs(im.start() - sm.end()), abs(sm.start() - center))
            if dist < best_dist and dist <= max_gap:
                best_dist = dist
                best = (float(sm.group(1)), float(sm.group(2)))
    return best


def _countertop_install_lf(job: str) -> float:
    """Stone/laminate top run in lf from width inches (96\" → 8 lf, 111\" → 9.25 lf)."""
    # ET review of 776aa37: "Remove the countertop and install a new one, 10 lf." -- the length after "a new one"
    # (a comma or the next sentence) is the counter length.
    src = mask_island_countertop(raw_job_text(job or ""))
    new_one = _COUNTER_NEW_ONE.search(src)
    if new_one:
        after = re.match(
            r"[^\d.;!?\n]{0,12}(?:[.;!?]\s+(?:(?:it'?s|about|approx\w*|roughly)\s+)*)?(\d+(?:\.\d+)?)\s*"
            r"(?:lf|lin(?:ear)?\.?\s*(?:ft|feet|foot))\b(?!\s+of\s+(?!counter)\w)",
            src[new_one.end():], re.I)
        if after:
            return float(after.group(1))
    text = _strip_counter_tearout(mask_island_countertop(job or ""))
    # Backsplash WxH must not become the countertop run.
    text = re.sub(
        r"\b(?:backsplash|backslash)\b[^\n.;]{0,80}",
        " ",
        text,
        flags=re.I,
    )
    text = re.sub(
        r"[^\n.;]{0,40}\b(?:backsplash|backslash)\b",
        " ",
        text,
        flags=re.I,
    )
    # Prefer an explicit "N long" near the top before any WxH guess.
    from room_size import parse_ft_in_measure

    for m in re.finditer(
        r"(?:counter(?:[\s-]?tops?)?|(?:quartz|granite|solid[\s-]?surface|laminate)\s+tops?|"
        r"quartz|granite)\b[^\n]{0,40}?"
        r"((?:\d+(?:\.\d+)?\s*['’′]\s*\d+(?:\.\d+)?\s*[\"”″]?|"
        r"\d+(?:\.\d+)?\s*(?:['’′]|[\"”″]|in(?:ch(?:es)?)?|ft|feet|foot))"
        r"\s*long)\b",
        text,
        re.I,
    ):
        feet = parse_ft_in_measure(m.group(1))
        if feet and 2.0 <= feet <= 40.0:
            return round(feet, 2)
    for m in re.finditer(
        r"((?:\d+(?:\.\d+)?\s*['’′]\s*\d+(?:\.\d+)?\s*[\"”″]?|"
        r"\d+(?:\.\d+)?\s*(?:['’′]|[\"”″]|in(?:ch(?:es)?)?|ft|feet|foot))"
        r"\s*long)\b[^\n]{0,40}?"
        r"(?:counter(?:[\s-]?tops?)?|(?:quartz|granite|solid[\s-]?surface|laminate)\s+tops?|"
        r"quartz|granite)",
        text,
        re.I,
    ):
        feet = parse_ft_in_measure(m.group(1))
        if feet and 2.0 <= feet <= 40.0:
            return round(feet, 2)
    # Explicit linear-foot countertop run beats any nearby WxH guess.
    _counter_lf_qual = (
        r"(?:(?:new|quartz|granite|marble|laminate|butcher[\s-]?block|solid[\s-]?surface|"
        r"stone|formica|corian|kitchen|bath(?:room)?|vanity)\s+){0,3}"
    )
    lf = re.search(
        rf"(\d+(?:\.\d+)?)\s*(?:lf|lin(?:ear)?\.?\s*(?:ft|feet|foot))\b\s*(?:of\s+)?{_counter_lf_qual}"
        r"(?:counter(?:[\s-]?tops?|s)?|(?:quartz|granite|laminate|butcher[\s-]?block|solid[\s-]?surface)\s+tops?)\b",
        text,
        re.I,
    )
    if lf:
        return float(lf.group(1))
    #length typed after the word ("new countertop 10 LF", "counters 12 linear feet").
    lf = re.search(
        # Ed 11:11 AM: "Replace the countertops, 12 lf." states the length too (a comma before it).
        r"\bcounter(?:[\s-]?tops?|s)?\b[^\d\n.;]{0,12}(\d+(?:\.\d+)?)\s*"
        r"(?:lf|lin(?:ear)?\.?\s*(?:ft|feet|foot))\b",
        text,
        re.I,
    )
    if lf:
        return float(lf.group(1))
    # ET review of e5daa53 (2): "Replace the counter tops. 12 linear feet." -- a bare length sentence right after the
    # countertop ask is the counter length.
    lf = re.search(
        r"\bcounter(?:[\s-]?tops?|s)?\b[^.;!?\n]{0,60}[.;!?]\s+(?:(?:it'?s|they'?re|that'?s|about|approx\w*|roughly|"
        r"total(?:ing)?|run\s+(?:is|of))\s+)*(\d+(?:\.\d+)?)\s*(?:lf|lin(?:ear)?\.?\s*(?:ft|feet|foot))\b"
        r"(?:\s+(?:total|of\s+counter\w*))?\s*(?:[.;!?]|$)",
        text,
        re.I,
    )
    if lf:
        return float(lf.group(1))
    pair = _size_near_item(text, r"counter(?:[\s-]?tops?)?|\btops?\b", closest_room=True)
    if pair:
        return _countertop_run_lf(*pair)
    pair = _size_near_item(text, r"quartz|granite|solid[\s-]?surface|laminate", closest_room=True)
    if pair:
        return _countertop_run_lf(*pair)
    stone = re.search(
        rf'((?:{_INCH_PAIR})[^\n]{{0,40}})'
        rf'{_STONE_MAT}\s+{_TOP_WORD}',
        text,
        re.I,
    )
    if stone:
        pair = _inch_pair(stone.group(1))
        if pair:
            return _countertop_run_lf(*pair)
    after = re.search(
        rf'{_STONE_MAT}\s+{_TOP_WORD}[^\n]{{0,40}}({_INCH_PAIR})',
        text,
        re.I,
    )
    if after:
        pair = _inch_pair(after.group(1))
        if pair:
            return _countertop_run_lf(*pair)
    inst = re.search(
        r'(?:new|install(?:ing)?|replace)\s+'
        r'(\d+(?:\.\d+)?)\s*["”]?\s*[x×]\s*(\d+(?:\.\d+)?)\s*["”]?'
        r'[^\n]{0,40}(?:counter|top)',
        text,
        re.I,
    )
    if inst:
        return _countertop_run_lf(float(inst.group(1)), float(inst.group(2)))
    wide = re.search(
        rf'(\d+(?:\.\d+)?)\s*(?:in(?:ch(?:es)?)?|["”])\s+{_STONE_MAT}\s+{_TOP_WORD}',
        text,
        re.I,
    )
    if wide:
        return round(float(wide.group(1)) / 12.0, 2)
    # ET review of e5daa53 (3): a W x L in feet at the top ("countertop, 3 x 8 ft"): the long side is the lf.
    ft = re.search(
        r"\bcounter(?:[\s-]?tops?|s)?\b[^.;!?\n\d]{0,24}(\d+(?:\.\d+)?)\s*(?:['’′]|ft|feet|foot)?\s*[x×]\s*"
        r"(\d+(?:\.\d+)?)\s*(?:['’′]|ft\b|feet\b|foot\b)",
        text,
        re.I,
    )
    if ft:
        long_side = max(float(ft.group(1)), float(ft.group(2)))
        if 2.0 <= long_side <= 40.0:
            return round(long_side, 2)
    return 0.0


def _backsplash_mixed_ft_in_sf(text: str) -> float:
    """24\" × 11'3\" (or reverse) near backsplash → sf: (inches/12) × feet.

 Inch×inch sizes stay on the plain pair path (÷144). This covers one side in
 inches and the other in feet-inches.
 """
    from room_size import parse_ft_in_measure

    best = 0.0
    best_dist = 10**9
    for im in re.finditer(r"backsplash|backslash", text or "", re.I):
        center = (im.start() + im.end()) // 2
        window_lo = max(0, im.start() - 64)
        window = (text or "")[window_lo : im.end() + 64]
        # 24" × 11'3" or 24" x 11'
        for sm in re.finditer(
            r'(\d+(?:\.\d+)?)\s*["”″]\s*[x×]\s*'
            r"((?:\d+(?:\.\d+)?\s*['’′]\s*\d+(?:\.\d+)?\s*[\"”″]?|"
            r"\d+(?:\.\d+)?\s*['’′]|"
            r"\d+(?:\.\d+)?\s*(?:ft|feet|foot)))",
            window,
            re.I,
        ):
            inches = float(sm.group(1))
            feet = parse_ft_in_measure(sm.group(2))
            if not feet or feet <= 0:
                continue
            abs_start = window_lo + sm.start()
            dist = abs(abs_start - center)
            if dist < best_dist:
                best_dist = dist
                best = round((inches / 12.0) * feet, 2)
        # 11'3" × 24"
        for sm in re.finditer(
            r"((?:\d+(?:\.\d+)?\s*['’′]\s*\d+(?:\.\d+)?\s*[\"”″]?|"
            r"\d+(?:\.\d+)?\s*['’′]|"
            r"\d+(?:\.\d+)?\s*(?:ft|feet|foot)))\s*[x×]\s*"
            r'(\d+(?:\.\d+)?)\s*["”″]',
            window,
            re.I,
        ):
            feet = parse_ft_in_measure(sm.group(1))
            inches = float(sm.group(2))
            if not feet or feet <= 0:
                continue
            abs_start = window_lo + sm.start()
            dist = abs(abs_start - center)
            if dist < best_dist:
                best_dist = dist
                best = round((inches / 12.0) * feet, 2)
    return best


def _backsplash_tile_sf(job: str) -> float:
    """Backsplash L×H → sf. Inches×inches ÷144 (111×24 → 18.5); or 24\"×11'3\" → 22.5."""
    text = job or ""
    mixed = _backsplash_mixed_ft_in_sf(text)
    if mixed > 0:
        return mixed
    # (8:48 PM ET): a stated backsplash sf is the quantity, ahead of a size read near the word ("Kitchen
    # 12x12. Tile backsplash 30 sf." billed qty 1: the kitchen's 12x12 read as 12 in x 12 in).
    stated = _backsplash_stated_sf(text)
    if stated:
        return stated
    pair = _size_near_item(text, r"backsplash|backslash")
    if pair:
        return round(pair[0] * pair[1] / 144.0, 2)
    return 0.0


_BACKSPLASH_WORD = r"(?:backsplash|backslash)"
_BACKSPLASH_SF_UNIT = r"(?:sf|sq\.?\s*ft\.?|sqft|square\s+f(?:ee|oo)t)\b"
# The sf belongs to something else when one of these follows it ("backsplash and 40 sf of floor tile").
# Same line only: a line the reader appends after the job ("\nPaint walls and ceiling, 2 coats." for "Paint kitchen
# cabinets and tile backsplash 30 sf") is not what the sf belongs to (6:21 PM ET).
_BACKSPLASH_SF_NOT = r"(?![ \t]+(?:of[ \t]+)?(?:floor|flooring|lvp|lvt|drywall|sheetrock|paint|walls?\b|ceilings?|living|counter))"
_BACKSPLASH_SF_AFTER = re.compile(
    # "backsplash in the kitchen, 30 sf": the same clause, never across "and", a sentence break or another number.
    rf"{_BACKSPLASH_WORD}(?:(?!\band\b)[^\d.;\n]){{0,48}}?(\d+(?:\.\d+)?)\s*{_BACKSPLASH_SF_UNIT}{_BACKSPLASH_SF_NOT}",
    re.I,
)
_BACKSPLASH_SF_BEFORE = re.compile(
    # "30 sf tile backsplash" / "30 sf of subway tile backsplash" / "30 sq ft kitchen backsplash".
    rf"(\d+(?:\.\d+)?)\s*{_BACKSPLASH_SF_UNIT}\s+(?:of\s+)?(?:(?!and\b)[a-z-]+\s+){{0,3}}?{_BACKSPLASH_WORD}",
    re.I,
)


def _backsplash_stated_sf(text: str) -> float:
    """Stated backsplash sf, after or before the word (2026-11-18).

 "Install tile backsplash in the kitchen, 30 sf, grout and caulk." priced $N: the old reader allowed 16
 characters between "backsplash" and the number (" in the kitchen, " is 17) and never read an sf written first.
 """
    for pat in (_BACKSPLASH_SF_AFTER, _BACKSPLASH_SF_BEFORE):
        m = pat.search(text or "")
        if m:
            return float(m.group(1))
    return 0.0


def _desc_l(row: dict) -> str:
    return str((row or {}).get("description") or "").lower()


def _is_kitchen_remove_old_row(row: dict) -> bool:
    """Counter/sink/backsplash tear-out only. Remove-and-replace installs stay."""
    d = _desc_l(row)
    if re.search(r"remove\s+and\s+replace", d):
        return False
    if re.search(r"\binstall\b|\breplace with\b", d):
        return False
    return bool(
        re.search(
            r"remove.{0,48}(?:counter|sink|backsplash|backslash)|"
            r"tear[\s-]?out.{0,48}(?:counter|sink|backsplash|backslash)",
            d,
            re.I,
        )
    )


def _is_extra_cooktop_install_row(row: dict) -> bool:
    """Cooktop / range-top install is Range / cooktop hookup only — drop extra install rows."""
    if _is_range_cooktop_hookup_row(row) or _is_wall_oven_row(row):
        return False
    d = _desc_l(row)
    return bool(
        re.search(
            r"install(?:ing)?\s+(?:a\s+|gas\s+|electric\s+)?(?:cook[\s-]?top|range[\s-]?top)|"
            r"(?:cook[\s-]?top|range[\s-]?top)\s+install",
            d,
            re.I,
        )
    )


def _is_generic_old_faucet_row(row: dict) -> bool:
    d = _desc_l(row).strip()
    return bool(re.search(r"^install faucet(?: \(labor\))?$", d, re.I))


def _is_sink_faucet_row(row: dict, want: Optional[str] = None) -> bool:
    d = _desc_l(row)
    if _is_tub_shower_faucet_row(row) or _is_tub_shower_rough_in_row(row):
        return False
    if "tub/shower" in d:
        return False
    hit = bool(
        re.search(
            r"sink\s+faucet|kitchen\s+faucet|lav(?:atory)?\s+faucet|"
            r"^install faucet(?: \(labor\))?$|"
            r"^faucet(?: \(labor\))?$|"
            r"kitchen faucet install",
            d,
            re.I,
        )
    )
    if not hit:
        return False
    if want == "install":
        return "replace" not in d
    if want == "replace":
        return "replace" in d or "swap" in d
    return True


def _is_tub_shower_faucet_row(row: dict, want: Optional[str] = None) -> bool:
    d = _desc_l(row)
    if "kitchen" in d or re.search(r"\blav(?:atory)?\b", d) or "sink faucet" in d:
        return False
    if "rough-in" in d or "rough in" in d:
        return False
    if want == "install":
        return bool(re.search(r"install tub/shower faucet", d, re.I))
    if want == "replace":
        return bool(re.search(r"replace tub/shower faucet", d, re.I))
    return bool(
        re.search(
            r"tub/shower faucet|tub / shower faucet|"
            r"(?:bath|shower|tub)\s+faucet|"
            r"shower\s+valve",
            d,
            re.I,
        )
    )


# per-fixture rough-in lines (labor only, walls open). See labor_slices.rough_in_fixture_guard.
ROUGH_TOILET_ITEM = "Toilet supply and drain rough-in (labor)"
ROUGH_VANITY_ITEM = "Vanity supply and drain rough-in (labor)"
ROUGH_SHOWER_DRAIN_ITEM = "Shower drain rough-in (labor)"
ROUGH_BATH_FAN_ITEM = "Bath fan rough wiring (labor)"
ROUGH_IN_FIXTURE_ITEMS = (ROUGH_TOILET_ITEM, ROUGH_VANITY_ITEM, ROUGH_SHOWER_DRAIN_ITEM, ROUGH_BATH_FAN_ITEM)
TUB_SHOWER_VALVE_ROUGH_ITEM = "Tub/shower valve rough-in (labor)"
NC_WAFER_ITEM = "Install recessed wafer / puck light new construction (labor)"
NC_RECEPTACLE_ITEM = "Add new receptacle (labor)"
NC_SWITCH_ITEM = "Add new switch (labor)"


# A fixture rough-in: "rough-in" / "rough wiring" / "rough plumbing" plus either a supply-and-drain
# or rough-in-trade phrase, or a named rough-in fixture or device ("a basement bath rough-in with
# toilet, vanity, shower,..."). No set / trim / install words anywhere in the job (/69, Ed
# 2026-11-10 rough-in rates). labor_slices.rough_in_fixture_guard bills it; the bath-fan plan and
# Shop treat a bath fan on it as rough wiring only (no new vented fan, ).
ROUGH_IN_WORD_RE = re.compile(r"\brough[\s-]?in\b|\brough\s+(?:wiring|plumbing|electric(?:al)?)\b", re.I)
ROUGH_IN_RUNS_RE = re.compile(
    r"\bsupply\s+and\s+drain|\bdrain\s+and\s+supply|"
    r"\brough[\s-]?in\s+(?:the\s+)?(?:plumbing|electric(?:al)?|wiring)|"
    r"\brough\s+(?:wiring|plumbing|electric(?:al)?)",
    re.I,
)
ROUGH_IN_FINISH_RE = re.compile(
    r"\btrim(?:s)?\b|\btrim[\s-]?out\b|\bfinish(?:ing)?\b|\bset\b|\bhang\b|\binstall(?:ing)?\b|"
    r"\bput\s+in\b|\bmount\b|\breplace\b|\bswap\b|\bclose[\s-]?in\b|\bopen[\s-]?and[\s-]?close\b",
    re.I,
)
# Fixture / device nouns that make a bare "rough-in" a fixture rough-in. A tub / shower valve is
# its own card line (TD valve rough-in), not a fixture, so "rough in the tub valve" stays as it was.
_ROUGH_IN_FIXTURE_NOUN_RE = re.compile(
    r"\btoilets?\b|\bvanit(?:y|ies)\b|\bsinks?\b|\bshowers?\b|\b(?:bath)?tubs?\b|"
    r"\b(?:recessed|pot|can|wafer)\s+lights?\b|\brecessed\s+cans?\b|"
    r"\b(?:bath(?:room)?|exhaust|vent)\s+fans?\b|\boutlets?\b|\breceptacles?\b|\bplugs?\b|\bswitch(?:es)?\b",
    re.I,
)
_ROUGH_IN_VALVE_PHRASE_RE = re.compile(
    r"\b(?:bath)?(?:tub|shower)(?:\s*(?:/|-|\band\b|&)?\s*(?:bath)?(?:tub|shower))?\s+(?:mixing\s+)?valves?\b", re.I
)


def is_fixture_rough_in(job: str) -> bool:
    """Rough-in of named fixtures, with no set / trim / install words in the same job."""
    text = job or ""
    if not ROUGH_IN_WORD_RE.search(text) or ROUGH_IN_FINISH_RE.search(text):
        return False
    if ROUGH_IN_RUNS_RE.search(text):
        return True
    # "a basement bath rough-in with toilet, vanity, shower, 3 recessed lights, bath fan,..."
    # ( / ): the rough-in word plus named fixtures, no supply-and-drain phrase.
    if _exhaust_fan_circuit_only(text):
        return False
    return bool(_ROUGH_IN_FIXTURE_NOUN_RE.search(_ROUGH_IN_VALVE_PHRASE_RE.sub(" ", text)))


def _is_rough_in_fixture_row(row: dict) -> bool:
    return _desc_l(row).strip() in {name.lower() for name in ROUGH_IN_FIXTURE_ITEMS}


def _is_tub_shower_rough_in_row(row: dict) -> bool:
    return "tub/shower valve rough-in" in _desc_l(row)


def _is_bath_faucet_only_row(row: dict) -> bool:
    """Tub/shower row — never a sink-faucet pin target."""
    return _is_tub_shower_faucet_row(row)


def _named_task_covers(row: dict, kind: str) -> bool:
    d = _desc_l(row)
    # A demo flat is not an install of the sink or the counter.
    if _is_flat_demo_row(row):
        return False
    # A living-sf finish package names toilets and faucets; it is not that each-line.
    if _is_finish_plumbing_commodity_row(row) or _is_finish_electric_commodity_row(row):
        return False
    if kind == "countertop":
        return bool(re.search(r"counter[\s-]?tops?", d)) and not _is_kitchen_remove_old_row(row)
    if kind == "sink":
        if "bath" in d or "vanity" in d:
            return False
        return bool(re.search(r"kitchen\s+sink|undermount\s+sink|drop[\s-]?in\s+sink|\bsink\b", d)) and not _is_kitchen_remove_old_row(row)
    if kind == "kitchen_faucet":
        return _is_sink_faucet_row(row)
    if kind == "disposal":
        return "disposal" in d
    if kind == "wall_oven":
        return _is_wall_oven_row(row)
    if kind == "cooktop":
        return _is_range_cooktop_hookup_row(row)
    if kind == "hood":
        return bool(re.search(r"range\s+hood|\bhood\b", d))
    if kind == "backsplash":
        return bool(re.search(r"backsplash|backslash", d)) and not _is_kitchen_remove_old_row(row)
    if kind == "ceiling_fan":
        return "ceiling fan" in d
    if kind == "gfci":
        return bool(re.search(r"\bgfci\b", d))
    if kind == "receptacle":
        return bool(re.search(r"\breceptacle\b|\badd new outlet\b", d)) and "gfci" not in d
    if kind == "switch":
        return bool(re.search(r"\bswitch\b", d)) and "gfci" not in d and "3-way" not in d
    if kind == "demo":
        return _is_demo_labor_row(row)
    if kind == "dishwasher":
        return "dishwasher" in d
    if kind == "toilet":
        return "toilet" in d
    if kind == "vanity" and re.search(r"rough-in|plumbing run|light bar", d):
        return False  # a vanity's rough-in, plumbing run or light is not the vanity install row
    if kind == "vanity":
        return "vanity" in d
    if kind == "microwave":
        return "microwave" in d
    if kind == "water_heater":
        # Ed Nov 27: the heater's short re-pipe line and the heater plumbing HOLDs are not the heater row
        return "water heater" in d and "short re-pipe" not in d and not d.startswith("hold")
    if kind == "floor_tile":
        return bool(re.search(r"floor tile|ceramic / porcelain floor", d))
    if kind == "baseboard":
        return _is_baseboard_board_row(row)
    return False


_NAMED_KITCHEN_KINDS = (
    "countertop",
    "sink",
    "kitchen_faucet",
    "disposal",
    "wall_oven",
    "cooktop",
    "hood",
    "backsplash",
)


def _named_kinds_on_row(row: dict) -> list[str]:
    return [k for k in _NAMED_KITCHEN_KINDS if _named_task_covers(row, k)]


def _pin_row_to_card(row: dict, card: dict, qty: Optional[float] = None) -> dict:
    r = dict(row)
    try:
        use_qty = float(qty) if qty is not None else float(r.get("quantity") or 1) or 1.0
    except (TypeError, ValueError):
        use_qty = 1.0
    r["description"] = str(card.get("item") or r.get("description"))
    r["quantity"] = round(use_qty, 2)
    r["unit_price"] = _mid_price(card)
    r["total"] = round(use_qty * float(r["unit_price"]), 2)
    if card.get("unit"):
        r["unit"] = card.get("unit")
    return r


def _ensure_paint_if_named(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    if not rc or not (_job_says_paint(job) or _is_paint_touch_job(job)):
        return items
    if _is_paint_punch_job(job) or _should_apply_paint_punch(job, rc):
        return items
    out = list(items or [])
    if any(_is_paint_work_row(r) for r in out):
        return out
    seed = out + [{
        "description": "_paint_seed",
        "quantity": 1,
        "unit": "ls",
        "unit_price": 1,
        "total": 1,
        "notes": "",
    }]
    painted = _apply_paint_rule(job, seed, rc)
    return [r for r in (painted or []) if str(r.get("description") or "") != "_paint_seed"]


def _named_install_qty(text: str, noun: str) -> float:
    from takeoff_engine import _fixture_count

    return float(_fixture_count(text or "", noun) or 1)


_SET_VERB = re.compile(r"\bset(?:ting)?\b", re.I)


def _job_asks_counted_fixture(job: str, item_pat: str, *, toilet: bool = False) -> bool:
    """Install, replace, new, or set, with the fixture before or after the verb."""
    if _job_asks_named_install(job, item_pat, skip_kept=True):
        return True
    import job_reader as _jr

    for clause in _jr._split_clauses(job or ""):
        # (10:36 PM): "...circuits: one for the microwave" is wiring, not a microwave to mount.
        clause = _jr.mask_appliance_circuits(clause)
        if not re.search(item_pat, clause, re.I):
            continue
        if _jr._EXCLUDE_CUE.search(clause):
            continue
        if re.search(r"\b(?:no|without|skip|exclud(?:e|ing))\b", clause, re.I):
            continue
        if _jr.item_only_negated(clause, item_pat) or _jr.item_only_kept(clause, item_pat):
            continue
        if _jr._clause_is_remove_only_for_item(clause, item_pat):
            continue
        from takeoff_engine import _fixture_count

        noun = item_pat
        if toilet:
            from takeoff_engine import _TOILET_NOUN
            noun = _TOILET_NOUN
        counted = bool(_fixture_count(clause, noun))
        if not _SET_VERB.search(clause) and not counted:
            continue
        if toilet and not counted:
            from takeoff_engine import _TOILET_SET_RE
            if not _TOILET_SET_RE.search(clause):
                continue
        return True
    return False


# (10:12 AM ET): two fixed Ed-set lines. On site $N when any other labor line is on the
# estimate; standalone $N when the reset is the only labor.
TOILET_RESET_ON_SITE_ITEM = "Toilet remove and reset (labor) — on site"
TOILET_RESET_STANDALONE_ITEM = "Toilet remove and reset (labor) — standalone"
_TOILET_RESET_ITEMS = (TOILET_RESET_ON_SITE_ITEM.lower(), TOILET_RESET_STANDALONE_ITEM.lower())


def _is_toilet_reset_row(row: dict) -> bool:
    return _desc_l(row) in _TOILET_RESET_ITEMS


def _is_other_labor_row(row: dict) -> bool:
    """A priced labor line other than the toilet reset. HOLDs, notes, $N rows and (material) lines are not labor."""
    d = _desc_l(row)
    if not d or d.startswith("hold") or str((row or {}).get("unit") or "").lower() == "note":
        return False
    #"(materials)" lines (Paint & supplies) and the Shop roll-up are not labor either.
    if _is_toilet_reset_row(row) or "(material" in d or d.startswith("fasteners & consumables"):
        return False
    if _is_toilet_flange_row(row):          # Ed 3:20 PM: the flange add-on rides on the reset; it is not "other labor"
        return False
    try:
        return float((row or {}).get("total") or 0) > 0
    except (TypeError, ValueError):
        return False


def pick_toilet_reset_line(items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """ (Ed 10:12 AM): each reset row is the on-site line when another labor line is on the board, else the
 standalone line. Same quantity. Run on the finished board; a board with no reset row comes back as it was."""
    rows = list(items or [])
    if not rc or not any(_is_toilet_reset_row(r) for r in rows):
        return items
    want = TOILET_RESET_ON_SITE_ITEM if any(_is_other_labor_row(r) for r in rows) else TOILET_RESET_STANDALONE_ITEM
    card = _card_find_exact(rc, want)
    if not card:
        return items
    return [_pin_row_to_card(r, card) if _is_toilet_reset_row(r) and _desc_l(r) != want.lower() else r for r in rows]


TOILET_FLANGE_ITEMS = {
    "repair": "Toilet flange repair (labor) — add-on",
    "replace": "Toilet flange replacement (labor) — add-on",
}


def _is_toilet_flange_row(row: dict) -> bool:
    return _desc_l(row) in {v.lower() for v in TOILET_FLANGE_ITEMS.values()}


def _apply_toilet_flange_line(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """(3:20 PM ET, card ): "reset toilet flange", "repair flange", "flange repair" and "broken
 flange" add "Toilet flange repair (labor) — add-on" $N; "replace flange" and "new flange" add "Toilet flange
 replacement (labor) — add-on" $N one per toilet, on top of the toilet reset or Toilet set line (the reset reader
 adds the standalone reset when neither is named). Never both on one toilet. Only a card with the lines."""
    if _is_hold_only_board(items):
        return items
    from takeoff_engine import toilet_flange_work

    kind, count = toilet_flange_work(raw_job_text(job))
    if not kind:
        return items
    card = _card_find_exact(rc, TOILET_FLANGE_ITEMS[kind])
    if not card:
        return items
    out = [r for r in (items or []) if not _is_toilet_flange_row(r)]
    out.append(_line(card, float(count)))
    return out


def _is_toilet_set_row(row: dict) -> bool:
    d = _desc_l(row)
    return bool(re.search(r"\btoilet set\b|\binstall toilet\b", d)) and "rough" not in d and "package" not in d


def _is_toilet_demo_row(row: dict) -> bool:
    d = _desc_l(row)
    return d.startswith("bath demo") and "toilet" in d and "gut" not in d
_TOILET_PULLED = re.compile(
    r"\b(?:pull\w*|remov\w*|lift\w*|take|taking|took)\s+(?:out\s+|up\s+)?(?:the\s+|a\s+|an\s+|both\s+|our\s+|"
    r"(\d+|one|two|three|four|five|six)\s+)?(?:(?:old|existing|same)\s+)?(?:toilets?|commodes?)\b(?!\s+(?:flange|seat|paper|"
    r"supply|supplies|tank\s+parts))", re.I)
_TOILET_WORD_N = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}


def _toilets_pulled(text: str) -> int:
    """Toilets named with a removal verb ("Pull the toilet", "Remove 2 toilets"); "both" is 2."""
    n = 0
    for m in _TOILET_PULLED.finditer(text or ""):
        word = (m.group(1) or "").lower()
        n += int(word) if word.isdigit() else _TOILET_WORD_N.get(word, 2 if " both " in f" {m.group(0).lower()} " else 1)
    return n




def _apply_toilet_reset_line(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """ (10:01 / 10:04 AM ET): "remove and reset toilet", "reset existing toilet" and "pull and
 reset toilet" are a Toilet remove and reset (labor) line at the reset count: on site $N or standalone $N (Ed
 10:12 AM; pick_toilet_reset_line chooses on the finished board). Those toilets never also bill Bath demo — toilet
 or Toilet set. A new toilet named elsewhere in the job keeps Toilet set at its own count. Only a card with the lines
 (full home); other cards are unchanged."""
    card = _card_find_exact(rc, TOILET_RESET_ON_SITE_ITEM)
    if not _card_find_exact(rc, TOILET_RESET_STANDALONE_ITEM):
        card = None
    if not card or _is_hold_only_board(items):
        return items
    from takeoff_engine import _toilet_new_set_count, _toilet_reset_count, mask_toilet_reset

    # The job as typed: the offline read appends "Install toilet." to a reset, which is not a new toilet.
    typed = raw_job_text(job)
    reset_n = _toilet_reset_count(typed)
    if not reset_n:
        return items
    from takeoff_engine import mask_toilet_flange

    rest = mask_toilet_flange(mask_toilet_reset(typed))     # ET review of 291348e: a "toilet flange" is no toilet
    other_set = (
        float(_toilet_new_set_count(typed) or 1)
        if _job_asks_counted_fixture(rest, r"\btoilets?\b", toilet=True) else 0.0
    )
    other_demo = bool(re.search(r"\btoilets?\b|\bcommodes?\b", rest, re.I)) and _wants_flat_demo(rest)
    # (9:34 PM ET): "Pull the toilet. Reset the toilet." pulls the toilet that is reset: no $N toilet
    # demo beside the reset. A new toilet, or more toilets pulled than reset, keeps the demo.
    if other_demo and not other_set and _toilets_pulled(rest) <= reset_n:
        other_demo = False
    out: list = []
    set_kept = False
    for row in items or []:
        if _is_toilet_reset_row(row):
            continue
        if _is_toilet_set_row(row):
            if other_set and not set_kept:
                set_card = _card_find(rc, "toilet set") or _card_find(rc, "install toilet")
                out.append(_pin_row_to_card(row, set_card, other_set) if set_card else row)
                set_kept = True
            continue
        if _is_toilet_demo_row(row) and not other_demo:
            continue
        out.append(row)
    out.append(_line(card, float(reset_n)))
    # (2:11 PM ET): a vanity replaced beside any reset wording takes the vanity demo, as "Remove and reset
    # toilet" already did (that wording reads as a demo job). A gut demo already covers it.
    if (_job_asks_counted_fixture(_job_without_vanity_accessories(rest), r"\bvanit(?:y|ies)\b")
            and not any(_desc_l(r).startswith("bath demo") and ("vanity" in _desc_l(r) or "gut" in _desc_l(r))
                        for r in out)):
        vanity_demo = _card_find(rc, "bath demo", "vanity")
        if vanity_demo:
            out.append(_line(vanity_demo, 1.0))
    return out


_CABINET_REMOVE = re.compile(
    r"\b(?:remov\w*|tear\w*\s+out|rip\w*\s+out|pull\w*\s+out|take\s+out|taking\s+out)\s+"
    r"(?:(?:the|our|all|existing|old|kitchen|upper|lower|base|wall)\s+)*(?:cabinets?|cabinetry)\b"
    # "Remove the old cabinet hardware" / "the cabinet doors" takes off a part, not the cabinets.
    r"(?!\s+(?:hardware|pulls?|knobs?|handles?|hinges?|doors?|drawers?)\b)",
    re.I,
)
# ET review of 070ecdb (B): the verb and its object stay together. "Reset the toilet and paint the kitchen cabinets"
# resets the toilet; "Remove the vanity doors and reinstall them" has no cabinets. "them" counts only when cabinets are
# the object of an earlier remove verb in the same sentence.
_CAB_OBJ = r"(?:(?:the|our|all|existing|old|same|original|kitchen|upper|lower|base|wall)\s+)*(?:cabinets?|cabinetry)\b"
# ET review of e32f6c8: a pronoun reaches back over at most ONE sentence break, and never over another noun ("Replace the
# counters. Install new ones." -- the new ones are the counters).
_CAB_OTHER_NOUN = (
    r"\b(?:counter\w*|countertops?|tops?|doors?|drawers?|vanit(?:y|ies)|lvp|vinyl|floor\w*|sinks?|faucets?|tile\w*|"
    r"backsplash\w*|appliances?|fridge|refrigerator|stove|range|dishwasher|toilets?|tubs?|shower\w*|windows?|lights?|"
    r"fixtures?|trim|baseboards?|hardware|pulls?|knobs?|shelves|shelf|island)\b"
)
_CAB_NEAR_CH = rf"(?:(?!{_CAB_OTHER_NOUN})[^.;!?\n])"
# ET review of 79653a3: a sentence that only talks about the same cabinets ("Store them in the garage.", "Put them in
# the dumpster.", "Haul them away.") names no other noun and does not end the chain.
_CAB_SAME_WORDS = (
    r"\b(?:them|it|those|haul\w*|stor\w*|throw\w*|toss\w*|dispos\w*|dump\w*|garage|basement|truck|curb|trash|"
    r"driveway|shed|for\s+now)\b"
)
_CAB_SAME_SENT = rf"(?={_CAB_NEAR_CH}*{_CAB_SAME_WORDS}){_CAB_NEAR_CH}{{0,80}}[.;!?]\s+"
# ET review of 776aa37: for the reinstall HOLD only, a sentence in between may name other work or another noun
# ("Install new flooring.", "Replace the sink."); the "them" sentence itself still names none.
_CAB_ANY_SENT = r"[^.;!?\n]{0,120}[.;!?]\s+"
_CAB_NEAR = (
    rf"(?:{_CAB_NEAR_CH}{{0,60}}?|{_CAB_NEAR_CH}{{0,60}}[.;!?]\s+(?:{_CAB_SAME_SENT}){{0,3}}{_CAB_NEAR_CH}{{0,30}}?)"
)
# The reinstall HOLD ($N the safe answer) also reaches over sentences about other work that name no cabinet-type
# noun ("Remove the cabinets. Paint the walls. Reinstall them."): the bill is never demo-only when they go back.
_CAB_NEAR_BACK = (
    rf"(?:{_CAB_NEAR_CH}{{0,60}}?|{_CAB_NEAR_CH}{{0,60}}[.;!?]\s+(?:{_CAB_ANY_SENT}){{0,3}}{_CAB_NEAR_CH}{{0,30}}?)"
)
# Bare "put them / it" is a reinstall only with back (or up / back up); "put them in the dumpster" is haul-off.
_CAB_PUT_BACK = r"\bput(?:ting)?\s+(?:them|it)\s+(?:back(?:\s+up)?|up)\b"
_CABINET_REINSTALL = re.compile(
    rf"\b(?:re-?install\w*|re-?hang\w*|re-?set\w*|put(?:ting)?\s+back)\s+{_CAB_OBJ}|"
    rf"\bput(?:ting)?\s+{_CAB_OBJ}\s+back\b|"
    rf"\b(?:remov\w*|pull\w*|take\s+(?:down|out|off))\s+(?:and|&|then)\s+(?:re-?install\w*|re-?hang\w*|re-?set\w*)\s+{_CAB_OBJ}|"
    # ET follow-up "Remove the cabinets. Reinstall them." -- the next sentence counts.
    # The same sentence, or the next one (over same-cabinets sentences). The longer reach over other work is
    # _reinstall_far (ET review of 49d6f9a).
    rf"\b(?:remov\w*|pull\w*|take\s+(?:down|out|off))\s+{_CAB_OBJ}{_CAB_NEAR}"
    rf"(?:\b(?:re-?install\w*|re-?hang\w*|re-?set\w*)\s+(?:them|it)\b|{_CAB_PUT_BACK})",
    re.I,
)


_REINSTALL_REMOVE = re.compile(
    r"\b(?:remov\w*|pull\w*|take\s+(?:down|out|off))\s+(?:(?:the|our|all|existing|old|same|original|kitchen|upper|lower|"
    r"base|wall|bathroom|bath)\s+)*(cabinets|cabinetry|cabinet|vanities|vanity)\b", re.I)
_REINSTALL_BACK = re.compile(
    r"\b(?:re-?install\w*|re-?hang\w*|re-?set\w*)\s+(them|it)\b|\bput(?:ting)?\s+(them|it)\s+(?:back(?:\s+up)?|up)\b", re.I)
_OTHER_REMOVAL = re.compile(
    r"\b(?:remov\w*|pull\w*|take\s+(?:out|off|down)|taking\s+out|disconnect\w*|replac\w*|demo\w*|tear\w*\s+out|"
    r"rip\w*\s+out)\s+(?:(?:the|a|an|old|existing|kitchen|bathroom|bath|all|our|new)\s+)*([a-z][\w-]*)", re.I)


def _reinstall_far(text: str) -> str:
    """ET review of 776aa37 / 49d6f9a, reinstall HOLD only: "reinstall them" / "put it back" reaches back up to three
 sentences to a cabinet removal over sentences about other work, when (a) the pronoun agrees in number with the
 cabinet noun ("it" -> the cabinet / the vanity, "them" -> the cabinets) and (b) no sentence in between removes,
 pulls, takes out, disconnects or replaces another item of that number (the pronoun is that item's)."""
    sentences = [t.strip() for t in re.split(r"[.;!?\n]+", text or "") if t.strip()]
    for i, first in enumerate(sentences):
        rem = _REINSTALL_REMOVE.search(first)
        if not rem:
            continue
        plural = rem.group(1).lower() in ("cabinets", "cabinetry", "vanities")
        for j in range(i + 2, min(len(sentences), i + 5)):
            back = _REINSTALL_BACK.search(sentences[j])
            if not back or re.search(_CAB_OTHER_NOUN, sentences[j], re.I):
                continue
            them = (back.group(1) or back.group(2) or "").lower() == "them"
            if them != plural:
                continue
            blocked = False
            for between in sentences[i + 1:j]:
                for m in _OTHER_REMOVAL.finditer(between):
                    noun = m.group(1).lower()
                    if re.fullmatch(r"cabinets?|cabinetry", noun):
                        continue
                    if noun.endswith("s") == them:
                        blocked = True
            if not blocked:
                return rem.group(1).lower()                 # the noun that goes back (vanity vs cabinets)
    return ""


_VANITY_REINSTALL = re.compile(
    r"\b(?:remov\w*|pull\w*|take\s+(?:out|off))\s+(?:(?:the|old|existing|bathroom|bath)\s+)*vanit(?:y|ies)\b"
    r"(?:[^.;!?\n]{0,60}?|[^.;!?\n]{0,60}[.;!?]\s+[^.;!?\n]{0,30}?)"
    r"(?:\b(?:re-?install\w*|re-?set\w*)\s+(?:it|them)\b|\bput(?:ting)?\s+(?:it|them)\s+back\b)", re.I)


def reinstall_target(job: str) -> str:
    """: what goes back, for the reinstall HOLD's words: "vanity" or "cabinets"."""
    typed = raw_job_text(job or "")
    if _CABINET_REINSTALL.search(typed) or _CABINET_REINSTALL.search(job or ""):
        return "cabinets"
    far = _reinstall_far(typed)
    if far.startswith("vanit") or (not far and _VANITY_REINSTALL.search(typed)):
        return "vanity"
    return "cabinets"


def reinstalls_existing_cabinets(job: str) -> bool:
    """The existing cabinets come off and go back ("Remove and reinstall existing cabinets")."""
    typed = raw_job_text(job or "")
    return bool(_CABINET_REINSTALL.search(typed) or _CABINET_REINSTALL.search(job or "") or _reinstall_far(typed))


def reinstalls_existing_vanity(job: str) -> bool:
    """: the existing vanity comes off and goes back (a vanity reinstall HOLD, named for the vanity)."""
    typed = raw_job_text(job or "")
    if re.search(r"(?i)\b(?:remov\w*|pull\w*|take\s+(?:out|off|down)|tear\w*\s+out|demo\w*)\s+"
                 r"(?:(?:the|our|all|old|existing|kitchen|upper|lower|base|wall)\s+)*(?:cabinets?|cabinetry)\b", typed):
        # A job that also removes cabinets keeps its 5a7532a lines ("Remove the cabinets. Remove the vanity. Put it
        # back." = the two demos, $N): no vanity reinstall HOLD there.
        return False
    return reinstall_target(job) == "vanity" and (bool(_reinstall_far(typed)) or bool(_VANITY_REINSTALL.search(typed)))


def removes_cabinets_for_good(job: str) -> bool:
    """Cabinets are removed and not put back: the cabinet demo line."""
    text = raw_job_text(job or "")
    return bool(_CABINET_REMOVE.search(text)) and not reinstalls_existing_cabinets(job)


def _ensure_named_kitchen_tasks(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """After combine_runs: named kitchen tasks stay as card lines at midpoint.

 Built from job-word triggers and qty rules (any wording). All shop
 profiles. Full home still skips counters. Cooktop hookup only when a
 cooktop/range/stove is named — not a range hood.
 """
    if not rc or _is_hold_items(items):
        return items
    pid = str(rc.get("profile") or "general")
    out = list(items or [])

    # (9:59 PM ET): "Remove the kitchen cabinets. Install new cabinets." takes the cabinet demo line.
    # ruling 4: "Remove / demo / tear out the island." takes the $N kitchen demo line.
    if (_mentions_demo(job) or removes_cabinets_for_good(job) or _removes_island(job)) and not any(_is_demo_labor_row(r) for r in out):
        demo = dump_fee_items(job, rc)
        if demo:
            seen = {_desc_l(r) for r in out}
            out.extend(r for r in demo if _desc_l(r) not in seen)
    elif _mentions_dump(job) and not _mentions_demo(job) and not any(_is_haul_to_dump_row(r) for r in out):
        haul = dump_fee_items(job, rc)
        if haul:
            out.extend(haul)
    elif _mentions_small_haul(job) and not any(
        re.search(r"trash removal|haul trash|remove old", str(r.get("description") or ""), re.I)
        for r in out
    ):
        small = _small_haul_items(job, rc)
        if small:
            out.extend(small)
    out = _drop_dump_stack_when_demo(out)

    if any(_is_demo_labor_row(r) for r in out):
        out = [r for r in out if not _is_kitchen_remove_old_row(r)]

    out = [r for r in out if not _is_extra_cooktop_install_row(r)]

    # Qwen combo "Remove and replace X and Y" — drop and re-add card lines.
    out = [r for r in out if len(_named_kinds_on_row(r)) <= 1]

    tasks: list[tuple[str, bool, Optional[dict], float]] = []

    # (3:29 PM ET): Full home bills the per-lf countertop line too, at its own card rate.
    if _job_asks_stone_counter_install(job) or _COUNTER_NEW_ONE.search(raw_job_text(job or "")):
        # (11:11 AM ET): "no counter length means a countertop HOLD, not the $N line." The line goes on
        # only at the stated counter lf; with none, labor_slices adds the countertop HOLD.
        qty = _countertop_install_lf(job)
        if qty:
            tasks.append(("countertop", True, _card_find(rc, "install countertop"), qty))
    if _job_asks_named_kitchen_sink(job):
        tasks.append(("sink", True, _card_find_exact(rc, "Sink"), 1.0))
    # Sink and tub/shower faucets land in _ensure_named_faucet_lines (card names, not Qwen wording).
    if _job_asks_fixture(job, "disposal"):
        tasks.append(("disposal", True, _card_find(rc, "install garbage disposal"), 1.0))
    if _job_asks_wall_oven(job):
        card = _card_find(rc, "in-cabinet wall oven") or _card_find(rc, "wall oven installation")
        tasks.append(("wall_oven", True, card, 1.0))
    if _job_asks_cooktop_or_range(job):
        tasks.append(("cooktop", True, _card_find(rc, "range / cooktop hookup"), 1.0))
    if _job_asks_range_hood(job):
        tasks.append(("hood", True, _card_find(rc, "install range hood"), 1.0))
    if _job_asks_backsplash_tile(job):
        qty = _backsplash_tile_sf(job)
        if qty > 0:
            tasks.append(("backsplash", True, _card_find(rc, "backsplash tile"), qty))
    if _job_asks_ceiling_fan(job):
        tasks.append(("ceiling_fan", True, _card_find(rc, "replace ceiling fan") or _card_find(rc, "install ceiling fan"), 1.0))
    job_l_named = (job or "").lower()
    rec_n, gfci_n, switch_n, _recessed_n = elec_labor_qtys(job)
    switch_n = single_pole_switch_qty(job, rc, switch_n)
    if not _job_wants_living_sf(job, "rewire"):
        if rec_n:
            tasks.append((
                "receptacle",
                True,
                _card_find(rc, "add new receptacle"),
                float(rec_n),
            ))
        if gfci_n:
            tasks.append(("gfci", True, _card_find(rc, "gfci"), float(gfci_n)))
        if switch_n:
            tasks.append(("switch", True, _card_find(rc, "add new switch"), float(switch_n)))
    if _job_asks_counted_fixture(job, r"\bdishwashers?\b"):
        tasks.append((
            "dishwasher",
            True,
            _card_find(rc, "install dishwasher"),
            _named_install_qty(job, r"dishwashers?\b"),
        ))
    from takeoff_engine import mask_toilet_flange as _mask_flange

    if _job_asks_counted_fixture(_mask_flange(job), r"\btoilets?\b", toilet=True):
        from takeoff_engine import _toilet_set_count
        tasks.append((
            "toilet",
            True,
            _card_find(rc, "toilet set") or _card_find(rc, "install toilet"),
            float(_toilet_set_count(job) or 1),
        ))
    vanity_job = _job_without_vanity_accessories(job)
    if _job_asks_counted_fixture(vanity_job, r"\bvanit(?:y|ies)\b"):
        double = bool(re.search(r"\bdouble(?:[\s-]?sink)?\s+vanit", job or "", re.I))
        needle = "install double-sink vanity" if double else "install single vanity"
        tasks.append((
            "vanity",
            True,
            _card_find(rc, needle),
            _named_install_qty(vanity_job, r"vanit(?:y|ies)\b"),
        ))
    if _job_asks_counted_fixture(job, r"\bmicrowaves?\b"):
        tasks.append((
            "microwave",
            True,
            _card_find(rc, "mount microwave"),
            _named_install_qty(job, r"microwaves?\b"),
        ))
    if _job_asks_counted_fixture(job, r"\bwater\s*heaters?\b"):
        tasks.append((
            "water_heater",
            True,
            _card_find(rc, "40-50 gallon water heater"),
            _named_install_qty(job, r"water\s*heaters?\b"),
        ))
    if _job_asks_named_install(job, r"floor\s+tile|ceramic\s+floor|porcelain\s+floor"):
        # A stated floor-tile sf wins over the room ("Install 50 sf of floor tile"; 2026-11-11). One answer with Shop.
        qty = floor_tile_sf(job) or 0.0
        if qty:
            card = _card_find(rc, "ceramic / porcelain floor tile") or _card_find(
                rc, "floor tile"
            )
            tasks.append(("floor_tile", True, card, qty))
    if pid != "full_home" and _job_asks_baseboard(job):
        qty, _est = _baseboard_qty(job)
        if qty:
            tasks.append(("baseboard", True, _baseboard_card(rc, job), qty))
    if _is_kitchen_punch(job):
        counts = _kitchen_box_counts(job)
        if counts["wall"] and not any(_is_per_box_cabinet_row(r) for r in out):
            card = _card_find(rc, "hang wall cabinet")
            if card:
                out.append(_line(card, counts["wall"]))
        if counts["base"] and not any("set base" in str(r.get("description") or "").lower() for r in out):
            card = _card_find(rc, "set base cabinet")
            if card:
                out.append(_line(card, counts["base"]))
        if counts["tall"] and not any("tall" in str(r.get("description") or "").lower() or "pantry" in str(r.get("description") or "").lower() for r in out):
            card = _card_find(rc, "set tall") or _card_find(rc, "pantry")
            if card:
                out.append(_line(card, counts["tall"]))

    for kind, _want, card, qty in tasks:
        if not card:
            continue
        hits = [i for i, r in enumerate(out) if _named_task_covers(r, kind)]
        if hits:
            i = hits[0]
            use_qty = None
            if kind in {"countertop", "backsplash", "floor_tile", "baseboard", "dishwasher", "toilet", "vanity", "microwave", "water_heater"} and qty and qty > 1.0:
                use_qty = qty
            # Outlet / GFCI / switch counts are summed from the job; pin the stated qty
            # even when an earlier pass only kept the first number.
            if kind in {"receptacle", "gfci", "switch"} and qty:
                use_qty = qty
            out[i] = _pin_row_to_card(out[i], card, use_qty)
            if kind == "kitchen_faucet" and _is_bath_faucet_only_row(out[i]):
                out[i] = _line(card, 1)
            continue
        out.append(_line(card, qty))

    # Extra cooktop install rows still must not stack with hookup.
    out = [r for r in out if not _is_extra_cooktop_install_row(r)]
    if _job_asks_cooktop_or_range(job):
        cooks = [r for r in out if _is_range_cooktop_hookup_row(r)]
        if len(cooks) > 1:
            kept = False
            deduped = []
            for r in out:
                if _is_range_cooktop_hookup_row(r):
                    if kept:
                        continue
                    kept = True
                deduped.append(r)
            out = deduped

    out = _ensure_named_faucet_lines(job, out, rc)
    out = _apply_appliance_hookups(job, out, rc)
    out = _drop_dump_stack_when_demo(out)
    out = _ensure_paint_if_named(job, out, rc)
    return out


def _ensure_named_faucet_lines(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """Four card lines: install/replace sink faucet, install/replace tub/shower faucet."""
    if not rc or _is_hold_items(items):
        return items
    pid = str(rc.get("profile") or "general")
    out = list(items or [])
    finish_plumb = any(_is_finish_plumbing_commodity_row(r) for r in out)
    wants_ts = _job_asks_tub_shower_faucet(job)
    wants_sink = _job_asks_sink_faucet(job) and not finish_plumb
    ts_install = bool(wants_ts and _tub_shower_uses_install(job))
    ts_replace = bool(wants_ts and not ts_install)
    sink_install = bool(wants_sink and _sink_faucet_uses_install(job))
    sink_replace = bool(wants_sink and not sink_install)

    sink_notes = str((_card_find_exact(rc, "Sink") or {}).get("notes") or "").lower()
    sink_includes_faucet = bool(
        re.search(r"faucet included|includes (?:the\s+)?faucet|fold faucet", sink_notes)
    )
    if sink_includes_faucet and any(_named_task_covers(r, "sink") for r in out):
        sink_install = False
        sink_replace = False

    out = [r for r in out if not _is_generic_old_faucet_row(r)]

    if not sink_install:
        out = [r for r in out if not _is_sink_faucet_row(r, "install")]
    if not sink_replace:
        out = [r for r in out if not _is_sink_faucet_row(r, "replace")]
    if not wants_sink:
        out = [r for r in out if not _is_sink_faucet_row(r)]
    if not ts_install:
        out = [r for r in out if not _is_tub_shower_faucet_row(r, "install")]
    if not ts_replace:
        out = [r for r in out if not _is_tub_shower_faucet_row(r, "replace")]
        if not ts_install:
            out = [r for r in out if not _is_tub_shower_rough_in_row(r)]
    if ts_install:
        out = [r for r in out if not _is_tub_shower_faucet_row(r, "replace")]
    if ts_replace:
        out = [r for r in out if not _is_tub_shower_faucet_row(r, "install")]
        out = [r for r in out if not _is_tub_shower_rough_in_row(r)]
    if sink_install:
        out = [r for r in out if not _is_sink_faucet_row(r, "replace")]
    if sink_replace:
        out = [r for r in out if not _is_sink_faucet_row(r, "install")]

    def _pin_or_add(present, needles: tuple[str, ...] = (), *, exact: str | None = None, qty: float = 1.0) -> None:
        nonlocal out
        card = _card_find_exact(rc, exact) if exact else _card_find(rc, *needles)
        if not card:
            return
        hits = [i for i, r in enumerate(out) if present(r)]
        if hits:
            out[hits[0]] = _pin_row_to_card(out[hits[0]], card, qty)
            return
        out.append(_line(card, qty))

    # One per faucet named (rule table). "2 vanity faucets and 1 kitchen faucet" → 3.
    sink_qty = float(stated_sink_faucet_count(job) or 1)
    if sink_install:
        _pin_or_add(_is_sink_faucet_row, exact="Install sink faucet (labor)", qty=sink_qty)
    if sink_replace:
        _pin_or_add(_is_sink_faucet_row, ("replace sink faucet",), qty=sink_qty)
    if ts_install:
        _pin_or_add(
            lambda r: _is_tub_shower_faucet_row(r, "install")
            or (_is_tub_shower_faucet_row(r) and not _is_tub_shower_faucet_row(r, "replace")),
            ("install tub/shower faucet",),
        )
        _pin_or_add(_is_tub_shower_rough_in_row, ("tub/shower valve rough-in",))
    if ts_replace:
        _pin_or_add(
            lambda r: _is_tub_shower_faucet_row(r, "replace")
            or (_is_tub_shower_faucet_row(r) and not _is_tub_shower_faucet_row(r, "install")),
            ("replace tub/shower faucet",),
        )
    return out


def _kitchen_counter_lf(job: str) -> float:
    text = (job or "").lower()
    match = re.search(r"(\d+(?:\.\d+)?)\s*(?:lf|lin\.?\s*ft)\s*(?:of\s+)?counter", text)
    if match:
        return float(match.group(1))
    match = re.search(r"counter[^\d]{0,12}(\d+(?:\.\d+)?)\s*(?:lf|lin)", text)
    if match:
        return float(match.group(1))
    parsed = _parse_room_ft(job or "")
    if parsed:
        return max(parsed)
    return 12.0


def _apply_kitchen_menu(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """Typical kitchen labor menu. Package vs per-box. Never stack those two."""
    if not rc:
        return items
    if not items:
        items = []
    job_l = (job or "").lower()
    punch = _is_kitchen_punch(job_l)
    counts = _kitchen_box_counts(job_l)
    has_counts = any(counts.values())
    out: list[dict] = []

    def add_find(*needles: str, qty: float = 1, desc: str | None = None) -> bool:
        item = _card_find(rc, *needles)
        if not item or qty <= 0:
            return False
        out.append(_line(item, qty, description=desc))
        return True

    def add_exact(item_name: str, qty: float = 1) -> bool:
        item = _card_find_exact(rc, item_name)
        if not item or qty <= 0:
            return False
        out.append(_line(item, qty))
        return True

    if punch:
        if counts["base"] and not counts["wall"]:
            add_find("set base cabinet", qty=counts["base"])
        else:
            add_find("hang wall cabinet", qty=counts["wall"] or 2)
        return out or items

    if has_counts:
        add_find("hang wall cabinet", qty=counts["wall"])
        add_find("set base cabinet", qty=counts["base"])
        add_find("set tall", qty=counts["tall"])
    else:
        add_find("kitchen cabinet hang and set")

    counter_lf = _kitchen_counter_lf(job_l)
    add_find("install countertop", qty=counter_lf)
    add_exact("Sink")
    if _job_says_replace_faucet(job):
        add_find("replace sink faucet")
    else:
        add_exact("Install sink faucet (labor)")
    if not re.search(r"no disposal|without disposal", job_l):
        add_find("install garbage disposal")
    if not re.search(r"no dishwasher|without dishwasher|none in photos", job_l):
        add_find("install dishwasher")

    splash = re.search(r"backsplash[^\d]{0,16}(\d+(?:\.\d+)?)\s*(?:sf|sq)", job_l)
    splash_sf = float(splash.group(1)) if splash else round(1.5 * counter_lf, 1)
    if not re.search(r"no splash|no backsplash|without splash", job_l):
        if re.search(r"backsplash|splash", job_l) or not punch:
            add_find("backsplash tile", qty=splash_sf)

    if re.search(r"\bpaint", job_l) or not punch:
        wall_sf, ceiling_sf = _room_paint_areas(job or "")
        if wall_sf is None:
            wall_sf, ceiling_sf = _room_paint_areas("10x12 kitchen")
        pay, note = _paint_surface_pay(rc, wall_sf or 0.0, ceiling_sf or 0.0)
        if pay and pay < PAINT_HALF_DAY:
            pay = float(PAINT_HALF_DAY)
            note = (note + " Half-day minimum.").strip()
        if pay:
            paint_sf = round((wall_sf or 0.0) + (ceiling_sf or 0.0), 1) or 1
            note = (note + f" {paint_sf:g} sf from the kitchen size.").strip()
            out.append(_lump("Paint", pay, note, quantity=paint_sf, unit="sqft"))

    if re.search(r"baseboard|3-1/4|3-14|3\.25", job_l):
        peri = 0.0
        parsed = _parse_room_ft(job or "")
        if parsed:
            w, length = parsed
            peri = 2 * (w + length)
        base_lf = peri or counter_lf
        add_find("install baseboard", qty=base_lf)
        doors = doors_for_install_or_paint(job_l)
        windows = _job_count(job_l, r"(\d+)\s*(?:small\s+)?windows")
        casing_lf = doors * 34 + windows * 21
        if casing_lf:
            add_find("install casing", qty=casing_lf)

    if _job_asks_wall_oven(job):
        add_find("in-cabinet wall oven")
    if _job_asks_cooktop_or_range(job):
        add_find("range / cooktop hookup")
    if re.search(r"microwave|micro cabinet|over-range", job_l):
        add_find("mount microwave")
    if re.search(r"\bhood\b|\bvent\b|microwave-hood", job_l):
        add_find("install range hood")

    outlets = _job_count(job_l, r"(\d+)\s+outlets?")
    if re.search(r"couple outlets", job_l):
        outlets = 2
    if outlets == 0 and re.search(r"outlet", job_l):
        outlets = 2
    if outlets == 0 and not punch:
        outlets = 2
    add_find("gfci", qty=outlets)

    if _job_asks_lvp(job):
        if True:
            area = _large_area_sf(job_l) or 120.0
            add_find("lvp", qty=area, desc="Floors — LVP")

    # drop stacked paint packages / punch trash / living area if LLM leftovers were passed in
    names = " | ".join(r["description"].lower() for r in out)
    if any(r["description"] == "Paint" for r in out):
        out = [r for r in out if not re.search(r"10['’]?\s*x\s*12|paint kitchen|paint bathroom|paint room", r["description"], re.I)]
    if any("kitchen dump" in r["description"].lower() for r in out):
        out = [r for r in out if "trash removal" not in r["description"].lower() and r.get("description") != "Haul to dump"]

    for row in out:
        try:
            row["total"] = round(float(row["total"]), 2)
            row["unit_price"] = round(float(row["unit_price"]), 2)
        except (TypeError, ValueError, KeyError):
            pass
    return out or items




def _job_asks_gut(job: str) -> bool:
    """Whole-house gut / full gut — not kitchen/bath gut packages, not 'not a gut'."""
    return _scope.parse_scope_flags(job or "").wants_gut


def _job_asks_finish_on_gut(job: str) -> bool:
    """Finish/trim-out stays opt-in on gut jobs — paint, flooring, devices, fixtures."""
    return _scope.parse_scope_flags(job or "").wants_finish_on_gut


def _is_finish_only_row(row: dict) -> bool:
    """Finish/trim rows that gut should not invent — keep close-in (insul/hang/doors)."""
    desc = str((row or {}).get("description") or "").lower()
    if not desc:
        return False
    # Fake category lumps Qwen invents under systems label
    if re.search(
        r"systems?/\s*rough\s*mep\s*\(\s*(?:paint|cabinets?|tile|flooring|finish)\s*\)",
        desc,
        re.I,
    ):
        return True
    if re.search(
        r"insulat|sheetrock|drywall|hang|tape|mud|close[\s-]?in|"
        r"door|casing|jamb|prehung|framing|sister|lvl|stair",
        desc,
        re.I,
    ):
        return False
    return bool(
        re.search(
            r"paint interior|prime and paint|\bpaint\b|\bprimer\b|"
            r"finish(?:ing)?\s+(?:electric|electrical|plumb)|"
            r"devices?,\s*covers|\bfaucets?,\s*stops|"
            r"\blvp\b|\blaminate\b|\bhardwood\b|\bcarpet\b|luxury vinyl|"
            r"\bcabinet|\btile\b|"
            r"finish(?:ing)?\s+trim|trim[\s-]?out",
            desc,
            re.I,
        )
    )


def _strip_invented_finish_on_gut(job: str, items: Optional[list]) -> Optional[list]:
    """Gut = systems + full close-in + demo/dump; strip invented finish unless scoped."""
    if not items or not _job_asks_gut(job) or _job_asks_finish_on_gut(job):
        return items
    out = []
    for r in items:
        desc = str((r or {}).get("description") or "").lower()
        # Close-in lump that sneaks paint into the same line
        if re.search(r"full\s+close[\s-]?in", desc) and re.search(r"\bpaint\b", desc):
            continue
        if _is_finish_only_row(r):
            continue
        out.append(r)
    return out


def _job_asks_finish_mep_trim(job: str) -> bool:
    """True only when the job asks for finish electric/plumbing trim — not bare finish/trim-out + flooring."""
    return _scope.parse_scope_flags(job or "").wants_finish_mep_trim


def _is_finish_mep_trim_row(row: dict) -> bool:
    desc = str((row or {}).get("description") or "").lower()
    return bool(
        re.search(
            r"finish(?:ing)?\s+(?:electric|electrical|plumb).{0,48}trim|"
            r"finish(?:ing)?\s+plumb.{0,48}(?:faucet|stop|toilet|trim)|"
            r"devices?,\s*covers|"
            r"faucets?,\s*stops",
            desc,
            re.I,
        )
    )


def _strip_invented_finish_mep_trim(job: str, items: Optional[list]) -> Optional[list]:
    if not items or _job_asks_finish_mep_trim(job):
        return items
    return [r for r in items if not _is_finish_mep_trim_row(r)]


def _is_rewire_commodity_row(row: dict) -> bool:
    desc = str((row or {}).get("description") or "")
    return bool(re.search(r"whole-house rewire|rewire\s*\(.*commodity", desc, re.I))


def _is_finish_electric_commodity_row(row: dict) -> bool:
    desc = str((row or {}).get("description") or "")
    return bool(
        re.search(
            r"finish(?:ing)?\s+(?:electric|electrical)|"
            r"devices?,\s*covers.{0,40}(?:basic lights|light fixtures)|"
            r"finish electric trim-out",
            desc,
            re.I,
        )
    )


def _is_finish_electric_each_row(row: dict) -> bool:
    """Per-device / new-construction electric — not panel, not rewire, not trim-out package."""
    if _is_rewire_commodity_row(row) or _is_finish_electric_commodity_row(row):
        return False
    desc = str((row or {}).get("description") or "")
    if re.search(r"panel|200\s*a|permit|rewire|service / panel", desc, re.I):
        return False
    return bool(
        re.search(
            r"add new (?:receptacle|outlet)|new-construction electrical|"
            r"\bgfci\b|recessed wafer|puck light|slim led|"
            r"add (?:a )?switch|new switch",
            desc,
            re.I,
        )
    )


def _collapse_finish_electric_family(job: str, items: Optional[list]) -> Optional[list]:
    """Do not stack rewire commodity with finish-electric package or per-device lines.

 Commodity trim-out (living_sf) covers devices — drop each-lines when the package is present.
 Rewire living_sf already includes rough devices unless the job asks finish MEP trim.
 """
    if not items:
        return items
    has_rewire = any(_is_rewire_commodity_row(r) for r in items)
    has_comm = any(_is_finish_electric_commodity_row(r) for r in items)
    asks_trim = _job_asks_finish_mep_trim(job)
    out = []
    for row in items:
        if has_rewire and not asks_trim:
            if _is_finish_electric_commodity_row(row) or _is_finish_electric_each_row(row):
                continue
        if has_comm and _is_finish_electric_each_row(row):
            continue
        out.append(row)
    return out


def _is_add_receptacle_row(row: dict) -> bool:
    desc = str((row or {}).get("description") or "")
    return bool(re.match(r"\s*add new (?:receptacle|outlet)", desc, re.I))


def _drop_receptacles_beside_finish_electric(items: Optional[list]) -> Optional[list]:
    """the Finish electric package covers the devices, so a board that bills it
 never also bills "Add new receptacle" rows (any card). Other rows are left alone."""
    if not items or not any(_is_finish_electric_commodity_row(r) for r in items):
        return items
    return [r for r in items if not _is_add_receptacle_row(r)]


def _is_finish_plumbing_commodity_row(row: dict) -> bool:
    desc = str((row or {}).get("description") or "")
    return bool(
        re.search(
            r"finish(?:ing)?\s+plumb|finish plumbing trim-out",
            desc,
            re.I,
        )
    )


def _is_kitchen_faucet_each_row(row: dict) -> bool:
    """Sink faucet each-line (old kitchen/lav names included). Not tub/shower."""
    if _is_tub_shower_faucet_row(row) or _is_tub_shower_rough_in_row(row):
        return False
    return _is_sink_faucet_row(row)


def _desc_is_kitchen_or_sell_sink(text: str) -> bool:
    """Sell line Sink, or an old kitchen-sink quote name. Not a vanity or demo."""
    d = str(text or "").strip()
    if re.fullmatch(r"sink(?: \(labor\))?", d, re.I):
        return True
    return bool(re.search(r"kitchen\s+sink", d, re.I))


def _drop_sell_sink_beside_vanity(job: str, items: Optional[list]) -> Optional[list]:
    """Vanity install does not also sell bare Sink. Faucet lines stay."""
    if not items:
        return items
    text = job or ""
    asks_vanity = _job_text_is_vanity_or_bath_sink(text)
    has_vanity_row = any(
        re.search(
            r"install (?:single |double[\s-]sink )?vanity",
            str((row or {}).get("description") or ""),
            re.I,
        )
        for row in items
    )
    if not asks_vanity and not has_vanity_row:
        return items
    return [
        row for row in items
        if not _desc_is_kitchen_or_sell_sink(str((row or {}).get("description") or ""))
    ]


def _sink_card_includes_faucet(rc: Optional[dict]) -> bool:
    card = _card_find_exact(rc, "Sink") if rc else None
    notes = str((card or {}).get("notes") or "").lower()
    return bool(re.search(r"faucet included|includes (?:the\s+)?faucet|fold faucet", notes))


def _drop_kitchen_faucet_beside_sink(items: Optional[list], rc: Optional[dict] = None) -> Optional[list]:
    """Drop the faucet line only when the sink card notes say the faucet is included."""
    if not items:
        return items
    if not any(_desc_is_kitchen_or_sell_sink(str((r or {}).get("description") or "")) for r in items):
        return items
    if not _sink_card_includes_faucet(rc):
        return items
    return [r for r in items if not _is_kitchen_faucet_each_row(r)]


def _collapse_finish_plumbing_family(items: Optional[list]) -> Optional[list]:
    """Whole-house finish plumbing covers faucets — drop a separate kitchen faucet line."""
    if not items:
        return items
    if not any(_is_finish_plumbing_commodity_row(r) for r in items):
        return items
    return [r for r in items if not _is_kitchen_faucet_each_row(r)]


def _repair_utf8_mojibake(text: str) -> str:
    """UTF-8 punctuation stored as Latin-1 (an em dash arrives as â€”)."""
    try:
        return text.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return text


def _norm_card_name(text: str) -> str:
    s = _repair_utf8_mojibake(str(text or "")).lower()
    s = re.sub(r"^(?:install|set)\s+", "", s)
    s = re.sub(r"\s*\(labor\)\s*$", "", s)
    s = s.replace("—", "-").replace("–", "-").replace("−", "-")
    return re.sub(r"\s+", " ", s).strip()


def _card_item_for_row(rc: Optional[dict], row: dict) -> Optional[dict]:
    if not rc:
        return None
    desc = _norm_card_name((row or {}).get("description"))
    if not desc or desc.startswith("hold"):
        return None
    exact = []
    for items in (rc.get("categories") or {}).values():
        for item in items:
            if _kbb_only_skip(item, rc):
                continue
            name = _norm_card_name(item.get("item"))
            if name and desc == name:
                exact.append(item)
    if exact:
        return exact[0]
    return None


def _line_extends_card_item(rc: Optional[dict], row: dict) -> bool:
    """Engine notes appended after a real card name. Not a Qwen invention."""
    if not rc:
        return False
    desc = _norm_card_name((row or {}).get("description"))
    if not desc:
        return False
    for items in (rc.get("categories") or {}).values():
        for item in items:
            if _kbb_only_skip(item, rc):
                continue
            name = _norm_card_name(item.get("item"))
            if name and (desc == name or desc.startswith(name + " ") or desc.startswith(name + " —")):
                return True
    return False


def _alias_card_for_row(rc: Optional[dict], row: dict) -> Optional[dict]:
    """Old or shortened names still pin to the current card line."""
    if not rc:
        return None
    if _is_finish_electric_commodity_row(row):
        return (
            _card_find(rc, "finish electric", "light fixtures")
            or _card_find(rc, "finish electric")
        )
    if _is_finish_plumbing_commodity_row(row):
        return (
            _card_find(rc, "finish plumbing", "valve kits")
            or _card_find(rc, "finish plumbing")
        )
    # Customer board wording for freestanding range.
    if _is_range_cooktop_hookup_row(row):
        return _card_find(rc, "range / cooktop hookup")
    desc = str((row or {}).get("description") or "").strip().lower()
    if re.search(r"paint bathroom\b", desc) and "refresh" not in desc:
        room = _card_find_exact(rc, "Paint room — 2 finish coats")
        if room:
            return room
    if "green board" in desc and ("5x7" in desc or "5×7" in desc):
        return _card_find(rc, "wet-area", "green board") or _card_find(rc, "green board")
    if "roof tear-off" in desc and "row house" in desc:
        return _card_find_roof_tearoff(rc, "", str((row or {}).get("description") or ""))
    if desc in {
        "faucet",
        "install faucet (labor)",
        "install kitchen faucet (labor)",
        "kitchen faucet install (labor)",
    }:
        return (
            _card_find_exact(rc, "Install sink faucet (labor)")
            or _card_find_exact(rc, "Faucet")
        )
    if "kitchen cabinet hang and set" in desc:
        if "galley" in desc or re.search(r"small\s*/\s*galley|(?:—|-)\s*small\b", desc):
            tier = "small"
        elif "island" in desc or re.search(r"large\s*/\s*island|(?:—|-)\s*large\b", desc):
            tier = "large"
        elif "medium" not in desc and "small" not in desc and "large" not in desc:
            tier = "medium"
        else:
            tier = ""
        # Premium hang (crown baked in) only when the card still has that line.
        # General does not; Philly does. Do not invent premium on a standard hang.
        if tier and ("premium" in desc or "crown" in desc):
            premium = _card_premium_hang(rc, tier)
            if premium:
                return premium
        if tier:
            return _card_hang_and_set(rc, tier)
    if "cabinet crown and light rail" in desc:
        if "galley" in desc or re.search(r"small\s*/\s*galley|(?:—|-)\s*small\b", desc):
            return _card_cabinet_crown(rc, "small")
        if "island" in desc or re.search(r"large\s*/\s*island|(?:—|-)\s*large\b", desc):
            return _card_cabinet_crown(rc, "large")
        if "medium" not in desc and "small" not in desc and "large" not in desc:
            return _card_cabinet_crown(rc, "medium")
    return None


_SOFT_COST_PIN_RE = re.compile(
    r"contingenc|site supervision|superintendent|dust barrier|zipwall|"
    r"temporary protection|portable toilet|temp facilities|\bporta\b",
    re.I,
)


def _pin_leave_priced(row: dict) -> bool:
    """Percent and soft-cost rows keep the engine amount.

 Pinning them as qty × card midpoint turns a 10% contingency of $N
 into 10 × $N = $N. Cards that lack the line used to drop it.
 """
    if str((row or {}).get("unit") or "").strip().lower() == "percent":
        return True
    return bool(_SOFT_COST_PIN_RE.search(str((row or {}).get("description") or "")))


def _pin_keep_unmatched(row: dict) -> bool:
    """Engine-made takeoff / named-task rows that are not this shop's card names."""
    desc = str((row or {}).get("description") or "").strip().lower()
    notes = str((row or {}).get("notes") or "").lower()
    if desc in ENGINE_MADE_NAMES or "extra boxes over 18" in desc:
        return True
    if desc.startswith("paint & supplies") or "paint & supplies" in desc:
        return True
    if desc in {"paint trim", "paint doors", "paint windows"}:
        return True
    if desc.startswith("prep") and "spackle" in desc:
        return True
    if "patch drywall small hole" in desc:
        return True
    if "duplex" in desc or re.search(r"\breceptacle", desc):
        return True
    if "windows × 21 lf" in notes or "windows x 21 lf" in notes or "21 lf casing" in notes:
        return True
    return False


def _pin_formula_card_prices(items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """Same card line → same midpoint unit price and card name. Nudge is the only scale."""
    if not items or not rc:
        return items
    out = []
    for row in items:
        r = dict(row)
        desc = str(r.get("description") or "")
        desc_l = desc.strip().lower()
        notes = str(r.get("notes") or "").lower()
        if desc.startswith("HOLD") or str(r.get("unit") or "").lower() == "note":
            out.append(r)
            continue
        if desc_l in ENGINE_MADE_NAMES or "extra boxes over 18" in desc_l:
            out.append(r)
            continue
        if _is_door_casing_row(r) or _is_window_casing_row(r):
            out.append(r)
            continue
        try:
            if float(r.get("total") or 0) == 0 and float(r.get("unit_price") or 0) == 0:
                out.append(r)
                continue
        except (TypeError, ValueError):
            pass
        if _pin_leave_priced(r):
            out.append(r)
            continue
        card = _card_item_for_row(rc, r) or _alias_card_for_row(rc, r)
        if not card and "lvp" in desc_l:
            card = _card_find(rc, "lvp")
        if not card:
            if _line_extends_card_item(rc, r) or _pin_keep_unmatched(r):
                out.append(r)
                continue
            # Non-card leftovers (Qwen seed lines, door-knob duplicates) still
            # drop. Percent and soft-cost rows never reach here: _pin_leave_priced
            # keeps them, including a contingency the general card does not list.
            continue
        # Keep freestanding-range customer wording (Hook up new N" gas range).
        keep_desc = bool(
            re.search(
                r"hook up new\s+(?:\d{2}\"\s+)?(?:gas|electric)\s+range|"
                r"hook up (?:gas|electric)\s+cooktop",
                desc,
                re.I,
            )
        )
        if not keep_desc:
            r["description"] = str(card.get("item") or r.get("description"))
        mid = _mid_price(card)
        try:
            qty = float(r.get("quantity") or 1) or 1.0
        except (TypeError, ValueError):
            qty = 1.0
        try:
            current = float(r.get("unit_price") or 0)
        except (TypeError, ValueError):
            current = 0.0
        # Takeoff / two-line paint already halved 1-coat rows. Do not restore 2-coat mid.
        already_half = (
            ("1 coat" in notes and "half" in notes)
            or (mid and abs(current - mid * 0.5) <= 0.02 and abs(current - mid) > 0.02)
        )
        if already_half:
            r["unit_price"] = current
            r["total"] = round(qty * current, 2)
        else:
            r["unit_price"] = mid
            r["total"] = round(qty * mid, 2)
        if card.get("unit"):
            r["unit"] = card.get("unit")
        out.append(r)
    return out


def _parse_shower_wall_tile_sf(job: str) -> Optional[float]:
    """Stated shower-wall / surround tile sf. Not bath floor L×W and not living sf."""
    j = job or ""
    patterns = (
        r"shower\s+wall\s+tiles?[^\d]{0,28}~?\s*(\d{2,4})\s*(?:sf|sq)",
        r"~?\s*(\d{2,4})\s*(?:sf|sq\.?\s*ft)\s+(?:of\s+)?shower\s+wall\s+tiles?",
        # "Tile the tub surround, 70 sf" too (smoke 2026-11-17): tub or shower, either order with a slash.
        r"(?:shower|tub)(?:\s*/\s*(?:tub|shower))?\s+surround(?:\s+tile)?[^\d]{0,28}~?\s*(\d{2,4})\s*(?:sf|sq)",
        r"~?\s*(\d{2,4})\s*(?:sf|sq\.?\s*ft)\s+(?:of\s+)?(?:shower|tub)\s+surround(?:\s+tile)?",
    )
    for pat in patterns:
        m = re.search(pat, j, re.I)
        if not m:
            continue
        v = float(m.group(1))
        if 10 <= v <= 800:
            return v
    return None


def _job_asks_tile_walls(job: str) -> bool:
    """General wall tile, including a shower area. Not floor tile. Not bath-only."""
    text = job or ""
    if re.search(
        r"\b(?:no|without|not|skip)\s+(?:the\s+)?(?:"
        r"wall\s+tiles?|tile\s+walls?|shower\s+wall\s+tiles?"
        r")\b",
        text,
        re.I,
    ):
        return False
    if re.search(r"shower\s+wall\s+tiles?|\bwall\s+tiles?\b|\btile\s+walls?\b", text, re.I):
        return True
    return bool(
        re.search(r"\btile\s+\d{2,4}\s*(?:sf|sq\.?\s*ft)\s+(?:of\s+)?walls?\b", text, re.I)
    )


_TILE_FLOOR_AND_WALLS = re.compile(
    r"\b(?:tiles?|tiled|tiling)\b[^.;\n]{0,40}?\bfloors?\s*(?:and|&|\+)\s*(?:the\s+)?walls?\b|"
    r"\b(?:tiles?|tiled|tiling)\b[^.;\n]{0,40}?\bwalls?\s*(?:and|&|\+)\s*(?:the\s+)?floors?\b",
    re.I,
)


def job_asks_wall_tile_any(job: str) -> bool:
    """: wall tile, including "tile a bathroom floor and walls" (labor HOLD + Shop HOLD)."""
    if _job_asks_tile_walls(job):
        return True
    text = job or ""
    if re.search(r"\b(?:no|without|not|skip)\s+(?:the\s+)?(?:wall\s+tiles?|tile\s+walls?)\b", text, re.I):
        return False
    return bool(_TILE_FLOOR_AND_WALLS.search(text))


def _job_asks_floor_tile(job: str) -> bool:
    """Floor tile, including 'tile the kitchen floor'. A banned floor tile does not count."""
    text = job or ""
    if re.search(
        r"\b(?:no|without|not|skip)\s+(?:the\s+)?(?:floor\s+tiles?|tile\s+floors?)\b",
        text,
        re.I,
    ):
        return False
    if re.search(r"floor\s+tiles?|ceramic\s+floor|porcelain\s+floor", text, re.I) or _FLOOR_SWAP_TO_TILE.search(text):
        return True
    # ET review of 0522560: the job prepared for the reader can split "Tile the shower walls and new bathroom floor"
    # into two sentences; the words as typed (what Shop reads) still tile the floor, so labor reads them too.
    typed = raw_job_text(text)
    return _tile_reaches_floor(text) or (typed != text and _tile_reaches_floor(typed) and not re.search(
        r"\b(?:no|without|not|skip)\s+(?:the\s+)?(?:floor\s+tiles?|tile\s+floors?)\b", typed, re.I))


# (3:31 PM ET): "Tile the kitchen backsplash and bathroom floor" / "Tile the shower walls and bathroom
# floor" are floor tile too: the floor is another object of the same "tile" (up to six words between). ET review of
# 0522560: another verb, a negation, "but" or a place word between them ("... and paint the floor", "but leave the
# floor alone", "down to the floor", "install LVP on the floor", "near the floor") means the floor is not tiled.
_TILE_TO_FLOOR = re.compile(r"\b(?:tiles?|tiled|tiling)\s+((?:[\w'-]+\s+){0,7}?)floors?\b", re.I)
_FLOOR_GAP_BLOCK = re.compile(
    r"\b(?:paint\w*|refinish\w*|clean\w*|vacuum\w*|mop\w*|replac\w*|install\w*|sand\w*|leav\w*|left|keep\w*|kept|"
    r"lay\w*|put\w*|pull\w*|remov\w*|demo\w*|redo\w*|patch\w*|level\w*|seal\w*|stain\w*|polish\w*|"
    r"but|not|no|don'?t|never|stays?|except|"
    # "tile on / onto the floor" is the floor itself ("Install 12x24 tile on the floor"), so on / onto do not stop it.
    r"down|near|next|by|around|along|above|below|beside|to|up|until|against|lvp|lvt|carpet\w*|hardwood|laminate)\b",
    re.I,
)


def _tile_reaches_floor(text: str) -> bool:
    for match in _TILE_TO_FLOOR.finditer(text or ""):
        gap = match.group(1) or ""
        if len(gap.split()) > 7 or _FLOOR_GAP_BLOCK.search(gap):
            continue
        return True
    return False


# "Remove the carpet in the bedroom and install tile." — the new tile replaces a floor (review of 97298c8, item 7).
_FLOOR_SWAP_TO_TILE = re.compile(
    r"\b(?:remov(?:e|ing)|tear(?:ing)?\s+out|pull(?:ing)?\s+up|rip(?:ping)?\s+out|take\s+up)\s+(?:the\s+)?(?:old\s+|existing\s+)?"
    r"(?:carpet(?:ing)?|lvp|lvt|laminate|hardwood|vinyl|linoleum|flooring|floors?)\b(?!\s+(?:backsplash|counter\w*|walls?))"
    r"[^.;!?\n]{0,60}?(?:\band\b|\bthen\b|,|[.;])\s*(?:then\s+)?(?:install|lay|put\s+(?:down|in))\s+(?:new\s+)?(?:ceramic\s+|porcelain\s+)?tiles?\b"
    r"(?!\s+(?:walls?|backsplash|shower|surround|tub|ceiling))"
    # "… and install tile in the shower / on the walls" is no floor (review of 31cb601, item 8)
    r"(?!\s+(?:in|on|for|around|along)\s+(?:the\s+|a\s+)?(?:[a-z]+\s+)?(?:showers?|walls?|tub|backsplash|splash|surround|ceiling|stairs?|fireplace)\b)", re.I)


def _floor_tile_room_sf(job: str) -> Optional[float]:
    """The floor tile's area from a room size: the sized room the tile sentence names ("Install floor tile in the
 bedroom", "Remove the carpet in the bedroom and install tile"), else the job's room size as before. Never
 another room's size when the tile sentence names a sized room (review of 97298c8, item 7)."""
    text = job or ""
    try:
        rooms = [(n, a) for n, a in _sized_rooms(text) if a]
    except Exception:  # pragma: no cover
        rooms = []
    if len(rooms) >= 2:
        spans = [m.group(0) for m in _FLOOR_SWAP_TO_TILE.finditer(text)] + re.split(r"[.;!?\n]+", text)
        for sent in spans:
            if not re.search(r"(?i)\btil(?:e|es|ed|ing)\b", sent) or re.search(r"\d+\s*(?:'|’|ft)", sent):
                continue
            named = [(n, a) for n, a in rooms if re.search(rf"(?i)\b{re.escape(n)}\b", sent)]
            if len(named) == 1:
                return float(named[0][1])
    # (Ed GO 12:17 PM ET): "12x5 + 6x3 alcove" is 60 + 18 = 78 sf (room_size.parse_room_area_sf).
    from room_size import parse_room_area_sf

    return parse_room_area_sf(text, min_ft=4.0)


def _floor_tile_named_rooms_sf(job: str) -> Optional[float]:
    """(2:11 PM ET): the sized rooms a tile clause names. "Tile floor bedroom 12x12 and bath 5x8" tiles
 both rooms (144 + 40 = 184); "Bedroom 12x12 and bathroom 5x8, tile the bathroom floor" tiles the bathroom (40).
 None unless the job has two or more sized rooms and a tile clause names at least one."""
    text = job or ""
    try:
        rooms = [(n, a) for n, a in _sized_rooms(text) if a]
    except Exception:  # pragma: no cover
        return None
    if len(rooms) < 2:
        return None
    # ET review of d563e1c: only floor-tile wording ties a room to the floor. A room named for backsplash, wall,
    # shower, surround, tub or niche tile is never floor-tile sf. A clause splits on "and" / "&" / "plus"; a part with
    # no tile kind of its own ("... and bath 5x8") goes with the nearest part that has one (the one before it first).
    floor_tied: list[str] = []
    for clause in re.split(r"[.;!?\n,]+", text):
        if not re.search(r"(?i)\btil(?:e|es|ed|ing)\b|\b(?:ceramic|porcelain)\s+floor", clause):
            continue
        parts = [p for p in re.split(r"(?i)\s+(?:and|&|plus)\s+", clause) if p.strip()]
        kinds = []
        for part in parts:
            if _FLOOR_TILE_WORDS.search(part):
                kinds.append("floor")
            elif _OTHER_TILE_WORDS.search(part):
                kinds.append("other")
            elif re.search(r"(?i)\bfloors?\b", part):         # "... walls and the kitchen floor"
                kinds.append("floor")
            else:
                kinds.append("")
        for i, part in enumerate(parts):
            kind = kinds[i]
            if not kind:
                before = [k for k in kinds[:i] if k]
                after = [k for k in kinds[i + 1:] if k]
                kind = before[-1] if before else (after[0] if after else "")
            if kind != "floor":
                continue
            for name, _area in rooms:
                if name not in floor_tied and re.search(rf"(?i)\b{re.escape(name)}\b", part):
                    floor_tied.append(name)
    if not floor_tied:
        return None
    return round(float(sum(a for n, a in rooms if n in floor_tied)), 1)


_FLOOR_TILE_WORDS = re.compile(
    r"(?i)\bfloor\s+til(?:e|es|ing)\b|\btil(?:e|es|ed|ing)\b[^,;.]{0,30}?\bfloors?\b|"
    r"\b(?:ceramic|porcelain)\s+(?:tile\s+)?floors?\b"
)
_OTHER_TILE_WORDS = re.compile(r"(?i)\b(?:backsplash|walls?|shower|surround|tub|niche)\b")


def floor_tile_sf(job: str) -> Optional[float]:
    """The floor-tile sf, one answer for the labor line and Shop (2:11 PM ET: labor and Shop agree on
 multi-room tile prompts). Stated sf, else the rooms the tile clause names, else the bath / wet-area size, else the
 room size (never a tile's own size, tile_size_names_the_bath)."""
    stated = _stated_floor_tile_sf(job)
    if stated:
        return stated
    rooms = _floor_tile_named_rooms_sf(job)
    if rooms:
        return rooms
    wet = _parse_bath_or_wet_sf(job, include_wall_tile=False)
    #the bath's own size plus its joined alcove / "+" pieces ("bathroom floor 12x5 plus 6x3 alcove" is 78).
    base = _parse_room_ft(job)
    if base and not tile_size_names_the_bath(job):
        from room_size import parse_room_area_sf

        plain = round(float(base[0]) * float(base[1]), 1)
        joined = parse_room_area_sf(job or "", min_ft=4.0)
        if joined and joined > plain and (not wet or abs(float(wet) - plain) < 0.05):
            return joined
    if wet:
        return wet
    if tile_size_names_the_bath(job):
        return None
    return _floor_tile_room_sf(job)


_FLOOR_SF_GAP_BLOCK = re.compile(
    r"\b(?:and|or|plus|shower|walls?|surround|tub|backsplash|lvp|lvt|carpet|hardwood|paint\w*|drywall)\b",
    re.I,
)
_FLOOR_SF_AFTER_BLOCK = re.compile(
    r"^\s*(?:\.?\s*ft\.?)?\s*(?:of\s+)?(?:\w+\s+){0,2}?(?:shower|walls?|surround|tub|backsplash|lvp|lvt|carpet|hardwood|paint\w*|drywall)\b",
    re.I,
)


def _stated_floor_tile_sf(job: str) -> Optional[float]:
    """Square feet named with the floor. Shower-wall and surround sf do not count."""
    j = job or ""
    num = r"(?<![\d,])(\d{1,3}(?:,\d{3})+|\d{2,4})"
    patterns = (
        # "Install 50 sf of floor tile": the number before the words (2026-11-11).
        (rf"{num}\s*(?:sf|sq\.?\s*ft|square\s+feet)(?:\s+living)?\s+(?:of\s+)?(?:new\s+)?"
         r"(?:ceramic\s+|porcelain\s+)?floor\s+tiles?", False),
        # (Ed GO 12:17 PM ET): "78 sf of porcelain floor" is the tile's stated sf, with or without "tile".
        (rf"{num}\s*(?:sf|sq\.?\s*ft|square\s+feet)\s+(?:of\s+)?(?:new\s+)?(?:ceramic|porcelain)\s+"
         r"(?:tile\s+)?floor(?:s|ing)?\b", False),
        (rf"floor\s+tiles?([^\d.;!?\n]{{0,28}})~?\s*{num}\s*(?:sf|sq)", True),
        (rf"(?:ceramic|porcelain)\s+floors?([^\d.;!?\n]{{0,28}})~?\s*{num}\s*(?:sf|sq)", True),
        (rf"(?:kitchen|bath(?:room)?)\s+floors?(?:ing)?([^\d.;!?\n]{{0,28}})~?\s*{num}\s*(?:sf|sq)", True),
        (rf"~?\s*{num}\s*(?:sf|sq\.?\s*ft)\s+(?:of\s+)?(?:floor\s+tiles?|(?:kitchen|bath(?:room)?)\s+floors?)", False),
    )
    for pat, has_gap in patterns:
        for match in re.finditer(pat, j, re.I):
            if has_gap:
                if _FLOOR_SF_GAP_BLOCK.search(match.group(1)):
                    continue
                if _FLOOR_SF_AFTER_BLOCK.match(j[match.end(): match.end() + 40]):
                    continue
                value = float(match.group(2).replace(",", ""))
            else:
                value = float(match.group(1).replace(",", ""))
            if 10 <= value <= 5000:
                return value
    return None


def _parse_tile_walls_sf(job: str) -> Optional[float]:
    """Stated wall-tile sf. Shower wall tiles count. Floor tile sf does not."""
    j = job or ""
    patterns = (
        r"shower\s+wall\s+tiles?[^\d]{0,28}~?\s*(\d{2,4})\s*(?:sf|sq)",
        r"~?\s*(\d{2,4})\s*(?:sf|sq\.?\s*ft)\s+(?:of\s+)?shower\s+wall\s+tiles?",
        r"\bwall\s+tiles?[^\d]{0,28}~?\s*(\d{2,4})\s*(?:sf|sq)",
        r"~?\s*(\d{2,4})\s*(?:sf|sq\.?\s*ft)\s+(?:of\s+)?wall\s+tiles?",
        r"\btile\s+(\d{2,4})\s*(?:sf|sq\.?\s*ft)\s+(?:of\s+)?walls?\b",
    )
    for pat in patterns:
        m = re.search(pat, j, re.I)
        if not m:
            continue
        v = float(m.group(1))
        if 10 <= v <= 800:
            return v
    return None


# After the tub noun, these are a valve, a faucet, or a surround — not setting a tub.
_TUB_NOUN = r"(?:bathtubs?|tubs?)"
_NOT_A_TUB_SET = r"(?!\s*/|\s+(?:valve|faucet|shower|surround)\b)"
_TILE_WORD = r"(?:tiles?|tiled|tiling)"
_SURROUND_OR_SHOWER_WALLS = r"(?:surrounds?|(?:shower|tub)\s+walls?)"
_GLUE_UP_SURROUND = "Install glue-up shower/tub surround kit (labor)"
_TUB_SET_ONLY = "Install tub — set only (labor)"
_TUB_AND_SURROUND_KIT = "Install tub and surround kit (labor)"


# A new sentence, or a later task, is a different ask. Word distance is not.
_TILE_CLAUSE_BREAK = re.compile(
    r"[.!;?]+|\b(?:and\s+later|and\s+then|then)\b",
    re.I,
)
_NEXT_ASK_VERB = re.compile(
    r"\b(?:install(?:ing)?|hang(?:ing)?|glue(?:\s*up)?|set(?:ting)?|"
    r"replac(?:e|ing)|remove|pull|haul)\b",
    re.I,
)
_OTHER_TILE_SURFACE = re.compile(
    r"\b(?:floors?|backsplashes?|counters?|countertops?)\b",
    re.I,
)


def _clause_list(text: str) -> list[str]:
    parts = [part.strip(" ,") for part in _TILE_CLAUSE_BREAK.split(text or "")]
    return [part for part in parts if part]


def _target_after(clause: str, end: int) -> str:
    rest = clause[end:]
    verb = _NEXT_ASK_VERB.search(rest)
    return rest[:verb.start()] if verb else rest


def _target_before(clause: str, start: int) -> str:
    prior = clause[:start]
    verb = None
    for match in _NEXT_ASK_VERB.finditer(prior):
        verb = match
    return prior[verb.end():] if verb else prior


def _span_aims_at_surround(span: str, *, tile_follows: bool) -> bool:
    """True when this span's tile is the surround or the shower/tub walls."""
    text = (span or "").strip()
    if not text:
        return False
    surround = re.search(rf"\b{_SURROUND_OR_SHOWER_WALLS}\b", text, re.I)
    other = _OTHER_TILE_SURFACE.search(text)
    if tile_follows:
        if other and (not surround or other.start() < surround.start()):
            return False
        if surround and (not other or surround.start() < other.start()):
            return True
        if re.search(r"\bwith\s*$", text, re.I) and surround:
            return True
        return bool(re.search(
            rf"(?:{_SURROUND_OR_SHOWER_WALLS})\s*$",
            text,
            re.I,
        ))
    if not surround:
        return False
    if other and other.start() < surround.start():
        return False
    return True


def _clause_is_tile_surround(clause: str) -> bool:
    for match in re.finditer(rf"\b{_TILE_WORD}\b", clause or "", re.I):
        if _span_aims_at_surround(_target_after(clause, match.end()), tile_follows=False):
            return True
        if _span_aims_at_surround(_target_before(clause, match.start()), tile_follows=True):
            return True
    return False


def _clause_is_surround_tile_ask(clause: str) -> bool:
    """Tile on this surround. Shower-wall tile stays on the Tile walls line."""
    if not _clause_is_tile_surround(clause):
        return False
    return not re.search(
        r"shower\s+wall\s+tiles?|\bwall\s+tiles?\b|\btile\s+walls?\b",
        clause or "",
        re.I,
    )


def _clause_has_glue_up_words(clause: str) -> bool:
    """This clause asks for a glue-up or prefab surround. A tiled surround does not."""
    text = clause or ""
    if _clause_is_tile_surround(text):
        return False
    if re.search(
        r"\b(?:no|without|not|skip)\s+(?:the\s+)?"
        r"(?:acrylic|fiberglass|prefab|surround\s+kit|glue[-\s]?up)\b",
        text,
        re.I,
    ):
        return False
    if re.search(r"\bglue[-\s]?up\b", text, re.I) and re.search(
        r"\b(?:kit|surround|shower)\b", text, re.I
    ):
        return True
    if re.search(r"\b(?:prefab|acrylic|fiberglass|fibreglass)\b", text, re.I) and re.search(
        r"\bsurround\b", text, re.I
    ):
        return True
    if re.search(r"\bsurround\s+kit\b", text, re.I):
        return True
    if re.search(rf"\b(?:{_TUB_NOUN}|shower)\s+surround\b", text, re.I):
        return True
    return bool(re.search(
        r"install\s+(?:a\s+|the\s+)?(?:tub\s*/\s*)?shower\s+surround\b",
        text,
        re.I,
    ))


# A named bath or floor, so the same room twice is one surround.
_PLACE_RE = re.compile(
    r"\b(upstairs|downstairs|basement|hall|master|guest|primary|main|powder)"
    r"(?:\s+bath(?:room)?s?)?\b"
    r"|\bbath(?:room)?s?\b",
    re.I,
)


def _place_keys(text: str) -> list[str]:
    """Rooms named in this clause. 'hall bath' and 'hall bathroom' are one place."""
    keys: list[str] = []
    for match in _PLACE_RE.finditer(text or ""):
        place = (match.group(1) or "").lower()
        if place and re.search(r"bath", match.group(0), re.I):
            key = f"{place} bath"
        elif place:
            key = place
        else:
            key = "bath"
        if key not in keys:
            keys.append(key)
    return keys


def _job_names_tub_being_installed(job: str) -> bool:
    """Installing or setting a tub. A valve, faucet, or 'tub surround' does not count."""
    text = job or ""
    if re.search(
        rf"\b(?:install(?:ing)?|set(?:ting)?|hang(?:ing)?)\b"
        rf"(?:\s+[\w-]+){{0,4}}\s+{_TUB_NOUN}\b{_NOT_A_TUB_SET}",
        text,
        re.I,
    ):
        return True
    if re.search(rf"\bnew\s+{_TUB_NOUN}\b{_NOT_A_TUB_SET}", text, re.I):
        return True
    if re.search(
        rf"\breplace(?:\s+the|\s+a)?\s+{_TUB_NOUN}\b{_NOT_A_TUB_SET}",
        text,
        re.I,
    ):
        return True
    # "set a new one" / "set a fresh one" after the tub was already named.
    # prepare_job rewrites the number word "one" to "1" before this runs.
    if not re.search(
        r"\b(?:set(?:ting)?|install(?:ing)?)\b(?:\s+[\w-]+){0,4}\s+"
        r"(?:a\s+|the\s+)?(?:new|fresh|replacement)\s+(?:one|1)\b(?!-)",
        text,
        re.I,
    ):
        return False
    stripped = re.sub(
        rf"\b{_TUB_NOUN}\s*/|\b{_TUB_NOUN}\s+(?:valve|faucet|shower|surround)\b",
        " ",
        text,
        flags=re.I,
    )
    return bool(re.search(rf"\b{_TUB_NOUN}\b{_NOT_A_TUB_SET}", stripped, re.I))


_TUB_AND_SURROUND = (
    rf"\b{_TUB_NOUN}\s*(?:&|and|with|\+|plus)\s+"
    r"(?:a\s+|the\s+|an\s+)?(?:new\s+)?(?:glue[-\s]?up\s+)?"
    r"(?:shower\s+)?surround(?:\s+kit)?\b"
)


_SURROUND_WORK = re.compile(
    r"\b(?:install(?:ing)?|hang(?:ing)?|glue(?:\s*up)?|set(?:ting)?|replac(?:e|ing))\b",
    re.I,
)


def _clause_is_set_only_phrase(text: str) -> bool:
    """'tub set only' / 'tub only' names a set even when the verb follows the noun."""
    if re.search(
        rf"\b{_TUB_NOUN}\s*[—–\-]\s*set\s+only\b|\btub\s+set\s+only\b|"
        rf"\b{_TUB_NOUN}\s+only\b|\bonly\s+the\s+{_TUB_NOUN}\b",
        text or "",
        re.I,
    ):
        return True
    return bool(
        re.search(r"\bset\s+only\b", text or "", re.I)
        and re.search(rf"\b{_TUB_NOUN}\b", text or "", re.I)
    )


def _clause_surround_flags(clause: str) -> dict:
    """Tub, glue-up, and tile flags for one clause."""
    text = clause or ""
    tile = _clause_is_tile_surround(text)
    direct = bool(re.search(_TUB_AND_SURROUND, text, re.I)) and not tile
    glue = _clause_has_glue_up_words(text)
    surround_word = bool(re.search(r"\bsurrounds?\b", text, re.I)) and not tile
    return {
        "tub": _job_names_tub_being_installed(text) or direct or _clause_is_set_only_phrase(text),
        "mate": direct or glue or surround_word,
        "glue": glue,
        "tile": tile,
        "work": bool(_SURROUND_WORK.search(text)) or _clause_is_set_only_phrase(text),
        "places": set(_place_keys(text)),
    }


def _places_compatible(left: set, right: set) -> bool:
    """An unnamed clause can join a named room. Two different rooms cannot."""
    if not left or not right:
        return True
    return bool(left & right)


def _surround_asks(job: str) -> list[dict]:
    """One ask per surround.

 prepare_job turns 'and install' into two clauses. Those stay one ask
 when the rooms do not disagree. A finished tub-and-surround ask does
 not absorb the next clause.
 """
    asks: list[dict] = []
    for clause in _clause_list(job or ""):
        flags = _clause_surround_flags(clause)
        merged = False
        if asks:
            prev = asks[-1]
            prev_open = bool(prev["tub"]) ^ bool(prev["mate"])
            this_completes = (
                prev["tub"] and not prev["mate"] and flags["mate"]
            ) or (
                prev["mate"] and not prev["tub"] and flags["tub"] and not flags["tile"]
            )
            if (
                prev_open
                and this_completes
                and _places_compatible(prev["places"], flags["places"])
            ):
                prev["tub"] = prev["tub"] or flags["tub"]
                prev["mate"] = prev["mate"] or flags["mate"]
                prev["glue"] = prev["glue"] or flags["glue"]
                prev["tile"] = prev["tile"] or flags["tile"]
                prev["work"] = prev["work"] or flags["work"]
                prev["places"] |= flags["places"]
                merged = True
        if not merged:
            asks.append(flags)
    return asks


def _ask_is_kit(ask: dict) -> bool:
    return bool(ask["tub"] and ask["mate"])


def _ask_is_glue(ask: dict) -> bool:
    return bool(ask["glue"] and not _ask_is_kit(ask))


def _ask_is_set_only(ask: dict) -> bool:
    """A tub set that is not the tub inside a kit ask."""
    return bool(ask["tub"] and not _ask_is_kit(ask))


def _tub_and_surround_kit_count(job: str) -> int:
    """One kit per alcove. The same room named twice is one kit."""
    return _tally_surround_asks(_surround_asks(job), _ask_is_kit)[0]


def _glue_up_surround_count(job: str) -> int:
    """One glue-up per surround. A kit in that same room is not also glue-up.

 A note with no install verb does not add a second surround.
 """
    asks = _surround_asks(job)
    kit_places: set[str] = set()
    for ask in asks:
        if _ask_is_kit(ask):
            kit_places |= ask["places"]
    glues = [ask for ask in asks if _ask_is_glue(ask)]
    has_work = any(ask["work"] for ask in glues) or any(_ask_is_kit(ask) for ask in asks)
    seen: set[str] = set()
    roomless = 0
    for ask in glues:
        places = set(ask["places"]) - kit_places
        if ask["places"] and not places:
            continue
        if not ask["work"] and has_work:
            continue
        if not ask["places"]:
            roomless += 1
            continue
        seen.update(places)
    return roomless + len(seen)


def _tally_surround_asks(asks: list[dict], pred) -> tuple[int, set[str], int]:
    seen: set[str] = set()
    roomless = 0
    for ask in asks:
        if not pred(ask):
            continue
        if not ask["places"]:
            roomless += 1
            continue
        seen.update(ask["places"])
    return roomless + len(seen), seen, roomless


def _set_only_count(job: str) -> int:
    """One set per tub. The same room twice is one. A kit in that room is not also a set.

 A glue-up or a kit in a different room does not cancel this count.
 """
    asks = _surround_asks(job)
    kit_places: set[str] = set()
    for ask in asks:
        if _ask_is_kit(ask):
            kit_places |= ask["places"]
    seen: set[str] = set()
    roomless = 0
    for ask in asks:
        if not _ask_is_set_only(ask):
            continue
        places = set(ask["places"]) - kit_places
        if ask["places"] and not places:
            continue
        if not ask["places"]:
            roomless += 1
            continue
        seen.update(places)
    count = roomless + len(seen)
    if count:
        return count
    if (
        _clause_is_set_only_phrase(job)
        and not _tub_and_surround_kit_count(job)
        and not _glue_up_surround_count(job)
    ):
        return 1
    return 0


def _job_asks_glue_up_surround(job: str) -> bool:
    """A glue-up surround that is not the tub-and-surround kit for that same ask."""
    return _glue_up_surround_count(job) > 0


def _is_surround_tile_row(row: dict) -> bool:
    desc = str((row or {}).get("description") or "")
    return bool(re.search(r"surround\s+tile|shower\s*/\s*tub surround tile", desc, re.I))


def tile_size_names_the_bath(job: str) -> bool:
    """"Bathroom 12x24 tile floor": the only size by the bath is the tile's, so no other room's size is the
 tile floor (9:47 PM, answer 7)."""
    #any size with no foot marks next to tile is the tile's size.
    # Also with words between in the same sentence ("Bathroom with / has / gets new 12x24 tile floor"), never
    # past a size of the bath's own (review of 97298c8, item 6).
    for m in re.finditer(r"(?i)\bbath(?:room)?\b([^.;!?\n]{0,40}?)(?<![\d.])\d+(?:\.\d+)?\s*(?:[\"”″]|in\.?)?\s*[x×]\s*\d+(?:\.\d+)?(?!\d|\.\d)"
                         r"\s*(?:[\"”″]|in\.?)?\s*(?:[a-z]+\s+)?(?:tiles?|subway|mosaic)\b", job or ""):
        if re.search(r"\d", m.group(1)) or re.search(r"(?i)\b(?:wall|shower|backsplash|surround)\b", m.group(1)):
            continue
        if re.match(r"(?i)\s*(?:walls?|backsplash|surround|shower)\b", (job or "")[m.end():m.end() + 14]):
            continue  # wall / backsplash tile is not the floor's
        if re.search(r"(?i)\bbath(?:room)?\s*:?\s*\d+(?:\.\d+)?\s*(?:'|’|ft\.?|feet)\s*[x×]", job or ""):
            continue  # the bath has its own foot-marked size
        return True
    return False


def _parse_bath_or_wet_sf(job: str, *, include_wall_tile: bool = True) -> Optional[float]:
    """Bath / kitchen / wet-area floor sf from job text — never OPA living.

 Shower-wall / surround stated sf is included when include_wall_tile=True so
 "shower wall tiles 90 sf" parses. Floor-tile callers pass include_wall_tile=False
 so wall/surround areas never carry over onto an unmeasured floor.
 """
    j = job or ""
    patterns: list[tuple[str, bool]] = [
        (r"bath(?:room)?\s+floor(?:ing)?([^\d.;!?\n]{0,28})~?\s*(\d{2,4})\s*(?:sf|sq)", True),
        (r"(?:ceramic|porcelain|tile)\s+bath(?:room)?\s+floor([^\d.;!?\n]{0,28})~?\s*(\d{2,4})\s*(?:sf|sq)", True),
        (r"~?\s*(\d{2,4})\s*(?:sf|sq\.?\s*ft)\s+(?:bath(?:room)?\s+floor|bath(?:room)?)", False),
        (r"wet[-\s]?area([^\d.;!?\n]{0,28})~?\s*(\d{2,4})\s*(?:sf|sq)", True),
    ]
    if include_wall_tile:
        patterns.append((r"shower(?:\s*/\s*tub)?\s+surround[^\d]{0,28}~?\s*(\d{2,4})\s*(?:sf|sq)", False))
    patterns.append((r"kitchen\s+floor([^\d.;!?\n]{0,28})~?\s*(\d{2,4})\s*(?:sf|sq)", True))
    if include_wall_tile:
        patterns.extend([
            (r"shower\s+wall\s+tiles?[^\d]{0,28}~?\s*(\d{2,4})\s*(?:sf|sq)", False),
            (r"~?\s*(\d{2,4})\s*(?:sf|sq\.?\s*ft)\s+(?:of\s+)?shower\s+wall\s+tiles?", False),
        ])
    patterns.append((r"bath(?:room)?([^\d.;!?\n]{0,24})~?\s*(\d{2,4})\s*(?:sf|sq)", True))
    for pat, has_gap in patterns:
        for m in re.finditer(pat, j, re.I):
            if has_gap and not include_wall_tile:
                if _FLOOR_SF_GAP_BLOCK.search(m.group(1)):
                    continue
                if _FLOOR_SF_AFTER_BLOCK.match(j[m.end(): m.end() + 40]):
                    continue
            v = float(m.group(2 if has_gap else 1))
            if 10 <= v <= 800:
                return v
    m = re.search(
        r"(\d+(?:\.\d+)?)\s*[x×]\s*(\d+(?:\.\d+)?)\s*(?:ft\s+)?bath",
        j,
        re.I,
    )
    if m:
        return round(float(m.group(1)) * float(m.group(2)), 1)
    m = re.search(
        r"bath(?:room)?[^\d]{0,16}(\d+(?:\.\d+)?)\s*[x×]\s*(\d+(?:\.\d+)?)(?!\d|\.\d)(?!\s*(?:[a-z]+\s+)?(?:tiles?|subway|mosaic|pavers?)\b)",
        j,
        re.I,
    )  # "Bathroom 12x24 tile floor" is the tile's size (9:47 PM, answer 7)
    if m:
        w, length = float(m.group(1)), float(m.group(2))
        if w < 40 and length < 40:
            return round(w * length, 1)
    return None


def _is_wet_or_bath_floor_row(desc: str) -> bool:
    d = (desc or "").lower()
    if "backsplash" in d:
        return False
    if re.search(r"shower|tub surround|wet-?area|waterproofing membrane", d):
        return True
    return bool(re.search(r"ceramic|porcelain|floor tile", d))


def _is_prep_floor_row(desc: str) -> bool:
    return bool(
        re.search(r"prep\s*/?\s*level|level\s+floor|floor\s+prep|underlayment", desc or "", re.I)
    )


def _job_prep_is_tile_or_bath_only(job: str) -> bool:
    j = (job or "").lower()
    if re.search(r"prep\s+(?:the\s+)?(?:living|whole\s+house)|under\s+lvp|under\s+lvt|prep\s+under\s+lvp", j):
        return False
    if re.search(r"prep\s+under\s+tile|under\s+tile|prep(?:/level)?\s+(?:for\s+)?(?:bath|tile)", j):
        return True
    if re.search(r"bath", j) and re.search(r"prep", j) and re.search(r"tile", j):
        if not re.search(r"prep\s+(?:the\s+)?(?:living|whole)", j):
            return True
    return False


def _hold_need_area_sf(kind: str) -> dict:
    return {
        "description": f"HOLD — need {kind} sf",
        "quantity": 1,
        "unit": "ls",
        "unit_price": 0.0,
        "total": 0.0,
        "notes": (
            "Bath/kitchen/wet flooring uses room sf, not living sf. "
            "Example: bath floor ~40 sf or 5x8 bath."
        ),
    }


def _qty_approx_living(qty: float, living: Optional[float], unit: str) -> bool:
    if not living:
        return False
    u = (unit or "").lower().replace(".", "").replace(" ", "")
    if u not in {"", "sf", "sqft", "sqfeet", "livingsf"}:
        # allow blank / sf-ish only
        if u and "sf" not in u and "living" not in u:
            return False
    return abs(float(qty) - float(living)) < 1.5


def _normalize_flooring_qtys(job: str, items: Optional[list]) -> Optional[list]:
    """Living sf is not a universal floor qty; bath/wet/prep follow industry area rules."""
    if not items:
        return items
    living = _parse_living_sf(job)
    bath_sf = _parse_bath_or_wet_sf(job)
    prep_tile_only = _job_prep_is_tile_or_bath_only(job)
    out: list = []
    for row in items:
        r = dict(row)
        desc = str(r.get("description") or "")
        if re.search(r"^\s*HOLD\b", desc, re.I):
            out.append(r)
            continue
        try:
            qty = float(r.get("quantity") or 0)
        except (TypeError, ValueError):
            qty = 0.0
        unit = str(r.get("unit") or "")
        approx_liv = _qty_approx_living(qty, living, unit)

        if _is_wet_or_bath_floor_row(desc) and approx_liv:
            if bath_sf:
                r["quantity"] = bath_sf
                if "living" in unit.lower():
                    r["unit"] = "sq ft"
                try:
                    price = float(r.get("unit_price") or 0)
                    r["total"] = round(float(bath_sf) * price, 2)
                except (TypeError, ValueError):
                    pass
                tag = "Qty = bath/wet sf (not living)."
                note = str(r.get("notes") or "")
                r["notes"] = (note + " " + tag).strip() if tag not in note else note
                out.append(r)
            else:
                kind = "wet-area" if re.search(r"shower|membrane|surround", desc, re.I) else "bath floor"
                out.append(_hold_need_area_sf(kind))
            continue

        if _is_prep_floor_row(desc) and approx_liv and prep_tile_only:
            if bath_sf:
                r["quantity"] = bath_sf
                if "living" in unit.lower():
                    r["unit"] = "sq ft"
                try:
                    price = float(r.get("unit_price") or 0)
                    r["total"] = round(float(bath_sf) * price, 2)
                except (TypeError, ValueError):
                    pass
                tag = "Prep qty = tile/bath sf (not living)."
                note = str(r.get("notes") or "")
                r["notes"] = (note + " " + tag).strip() if tag not in note else note
                out.append(r)
            else:
                out.append(_hold_need_area_sf("prep / bath floor"))
            continue

        out.append(r)
    return out


def _job_asks_bath_or_wet_floor(job: str) -> bool:
    return _scope.parse_scope_flags(job or "").wants_bath_or_wet_floor


def _ensure_missing_bath_floor_hold(job: str, items: Optional[list]) -> Optional[list]:
    """If job asks bath/wet floor but size missing, keep a HOLD even when Qwen omitted the tile line."""
    if not items or not _job_asks_bath_or_wet_floor(job):
        return items
    if _parse_bath_or_wet_sf(job):
        return items
    descs = [str((r or {}).get("description") or "") for r in items]
    if any(re.search(r"HOLD\s*[—-]\s*need\s+(?:bath|wet|prep)", d, re.I) for d in descs):
        return items
    if any(_is_wet_or_bath_floor_row(d) for d in descs):
        return items
    return list(items) + [_hold_need_area_sf("bath floor")]


def _dedupe_prep_floor_rows(items: Optional[list]) -> Optional[list]:
    """Collapse identical prep/level rows Qwen sometimes doubles after qty fix."""
    if not items:
        return items
    out: list = []
    seen_prep = False
    for row in items:
        desc = str((row or {}).get("description") or "")
        if _is_prep_floor_row(desc):
            if seen_prep:
                continue
            seen_prep = True
        out.append(row)
    return out



def _parse_contingency_pct(job: str) -> Optional[float]:
    """Return contingency percent when job opts in (e.g. 10% contingency). Default 8 if bare ask."""
    j = job or ""
    if re.search(
        r"\bno\s+contingenc|\bwithout\s+contingenc|\bexclude\s+contingenc|"
        r"\b0\s*%\s*contingenc|contingenc\w*\s+not\b",
        j,
        re.I,
    ):
        return None
    m = re.search(r"(\d{1,2}(?:\.\d+)?)\s*%\s*contingenc", j, re.I)
    if not m:
        m = re.search(r"contingenc\w*[^\d]{0,12}(\d{1,2}(?:\.\d+)?)\s*%", j, re.I)
    if m:
        pct = float(m.group(1))
        if 1 <= pct <= 25:
            return pct
    # bare opt-in verbs only — not the word sitting inside a refuse phrase
    if re.search(r"\b(?:add|include|with|plus)\s+contingenc|\bcontingenc\w*\s+(?:please|allowance)\b", j, re.I):
        return 8.0
    return None


_CLOCK_PM_RE = re.compile(
    r"\b\d{1,2}(?::\d{2})?\s*(?:a\.?m\.?|p\.?m\.?)\b|"
    r"\b(?:a\.?m\.?)\s*(?:/|or|-|to)\s*(?:p\.?m\.?)\b|"
    r"\bin\s+the\s+(?:a\.?m\.?|p\.?m\.?)\b|"
    r"\b(?:a\.?m\.?|p\.?m\.?)\s+(?:hours?|shift|arrival|delivery|access|slot|window|only)\b",
    re.I,
)


def _parse_supervision_days(job: str) -> Optional[float]:
    j = _CLOCK_PM_RE.sub(" ", job or "")
    if not re.search(r"supervision|superintendent|\bpm\b|project manager", j, re.I):
        return None
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:days?|day)\s*(?:of\s+)?(?:supervision|superintendent|pm\b)", j, re.I)
    if not m:
        m = re.search(r"(?:supervision|superintendent|pm)\s*[^\d]{0,12}(\d+(?:\.\d+)?)\s*days?", j, re.I)
    if m:
        return max(0.5, float(m.group(1)))
    return 1.0


def _labor_subtotal(items: list) -> float:
    total = 0.0
    for row in items or []:
        desc = str((row or {}).get("description") or "")
        if re.search(r"^\s*HOLD\b|contingenc", desc, re.I):
            continue
        try:
            total += float((row or {}).get("total") or 0)
        except (TypeError, ValueError):
            pass
    return total


def _strip_model_soft_cost_rows(items: Optional[list]) -> Optional[list]:
    """Engine owns soft-cost math — drop Qwen contingency/supervision/temp rows."""
    if not items:
        return items
    out = []
    for row in items:
        desc = str((row or {}).get("description") or "").lower()
        if re.search(
            r"contingenc|site supervision|\bpm\b|dust barrier|zipwall|"
            r"temporary protection|portable toilet|temp facilities|porta",
            desc,
            re.I,
        ):
            continue
        out.append(row)
    return out


def _ensure_scoped_living_flooring(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """If job scopes LVP/laminate/hardwood/carpet living and the line is missing, add from card."""
    if not rc:
        return items
    out = list(items or [])
    living = _parse_living_sf(job)
    if not living:
        return out
    j = (job or "").lower()
    descs = " ".join(str((r or {}).get("description") or "").lower() for r in out)
    specs = (
        (r"\blvp\b|\blvt\b|luxury vinyl", ("lvp", "lvt"), "Install LVP / LVT flooring (labor)"),
        (
            r"\blaminate\b(?!\s+(?:counter(?:top)?s?|tops?|cabinets?|vanit(?:y|ies)|shelv\w*))",
            ("laminate",),
            "Install laminate flooring (labor)",
        ),
        (r"\bhardwood\b", ("hardwood",), "Install hardwood flooring (labor)"),
        (r"\bcarpet\b", ("install carpet", "carpet"), "Install carpet (labor)"),
    )
    from job_counts import and_clauses as _and_clauses
    clauses = _and_clauses(job or "")
    _rem_verb = re.compile(
        r"\b(?:remove|removing|removed|rip(?:ping|ped)?|tear(?:ing)?|tore|pull(?:ing|ed)?|demo(?:lish\w*)?|strip(?:ping|ped)?|haul(?:ing|ed)?)\b",
        re.I,
    )
    _inst_verb = re.compile(
        r"\b(?:install\w*|replace\w*|lay(?:ing)?|laid|new|put(?:ting)?\s+(?:in|down)|add(?:ing)?|refinish\w*)\b",
        re.I,
    )
    for pat, needles, fallback_name in specs:
        # LVP: respect bans / "no LVP" — do not match the word inside Not-in-scope.
        if re.search(
            r"\b(?:no|without|skip)\s+(?:the\s+)?(?:floors?|flooring|lvp|laminate|hardwood|carpet)\b",
            j,
        ):
            continue
        if "lvp" in needles or "lvt" in needles:
            # (5:36 PM, answer 2): the house sf is never the LVP floor ("1200 sf house. Install LVP."
            # holds and asks which rooms). The row stays only for a stated LVP sf or sized rooms, and
            # _apply_stated_lvp_sf sets its sf from them. Laminate / hardwood / carpet stay as they were.
            if not _job_asks_lvp(job):
                continue
            from job_counts import stated_lvp_sf as _st_lvp
            if not (_st_lvp(raw_job_text(job or "")) or _st_lvp(job or "") or _sized_rooms(lvp_reader_text(raw_job_text(job or "")))
                    or _lvp_house_throughout_sf(job)):
                continue
        else:
            # Require a flooring clause that is not a laminate countertop and not removal-only
            # ("Remove old carpet", "replace old carpet with new LVP").
            matched_clause = False
            for clause in clauses:
                if not re.search(pat, clause, re.I):
                    continue
                if "laminate" in needles and re.search(r"\bcounter(?:top)?s?\b", clause, re.I) and not re.search(r"\bfloor(?:s|ing)?\b", clause, re.I):
                    continue
                if _rem_verb.search(clause) and not _inst_verb.search(clause):
                    continue
                if re.search(r"\b(?:old|existing)\s+(?:carpet|laminate|hardwood)\b", clause, re.I) and re.search(
                    r"\bwith\s+(?:new\s+)?(?:lvp|lvt|vinyl|tile|hardwood|laminate|carpet)\b", clause, re.I
                ):
                    continue
                matched_clause = True
                break
            if not matched_clause:
                continue
        if any(n in descs for n in needles) or fallback_name.lower()[:20] in descs:
            continue
        if not re.search(r"living|whole\s+house|entire\s+house|all\s+floors", j):
            if not ("carpet" in needles and re.search(r"~?\s*\d{2,4}\s*sf", j)):
                continue
        card = None
        for n in needles:
            cand = _card_find(rc, n)
            if cand and "extraction" not in str(cand.get("item") or "").lower():
                card = cand
                break
        if not card:
            continue
        try:
            unit = (float(card.get("price_low")) + float(card.get("price_high"))) / 2.0
        except (TypeError, ValueError):
            unit = 3.5
        qty = float(living)
        if "lvp" in needles and _lvp_house_throughout_sf(job):
            qty = float(_lvp_house_throughout_sf(job))  # "1,200 sq ft house": 1,200, the dwelling sf (Ed 8:36 PM)
        m = re.search(r"(?:bedroom|room)[^\d]{0,20}~?\s*(\d{2,4})\s*(?:sf|sq)", j)
        if m and "carpet" in needles:
            qty = float(m.group(1))
        out.append({
            "description": str(card.get("item") or fallback_name),
            "quantity": qty,
            "unit": str(card.get("unit") or "sq ft"),
            "unit_price": round(unit, 2),
            "total": round(qty * unit, 2),
            "notes": "Scoped floor product from job (engine ensure).",
        })
        descs += " " + needles[0]
    return out


def _apply_soft_cost_opt_ins(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """Add soft_costs only when the job asks — never invent on every estimate."""
    if not rc:
        return items
    out = _strip_model_soft_cost_rows(items)
    out = [r for r in (out or []) if not _is_summary_row(r)]
    out = _ensure_scoped_living_flooring(job, out, rc)
    if not out:
        out = []
    descs = " ".join(str((r or {}).get("description") or "").lower() for r in out)
    j = (job or "").lower()

    pct = _parse_contingency_pct(job)
    if pct is not None and "contingenc" not in descs:
        card = _card_find(rc, "contingency")
        sub = _labor_subtotal(out)
        if sub > 0:
            amount = round(sub * (pct / 100.0), 2)
            mid = None
            if card:
                try:
                    mid = (float(card.get("price_low")) + float(card.get("price_high"))) / 2.0
                except (TypeError, ValueError):
                    mid = None
            note = f"Opt-in {pct:g}% of labor subtotal ${sub:,.0f}."
            if mid is not None:
                note += f" Card guide ~{mid:g}%."
            out.append({
                "description": str((card or {}).get("item") or "Job contingency allowance"),
                "quantity": pct,
                "unit": "percent",
                "unit_price": round(sub / 100.0, 4),
                "total": amount,
                "notes": note,
            })

    days = _parse_supervision_days(job)
    if days is not None and "supervision" not in descs and "superintendent" not in descs:
        card = _card_find(rc, "supervision") or _card_find(rc, "site supervision")
        if card:
            try:
                unit = (float(card.get("price_low")) + float(card.get("price_high"))) / 2.0
            except (TypeError, ValueError):
                unit = 450.0
            out.append({
                "description": str(card.get("item") or "Site supervision / PM (labor)"),
                "quantity": days,
                "unit": "day",
                "unit_price": round(unit, 2),
                "total": round(days * unit, 2),
                "notes": "Opt-in supervision days from job.",
            })

    if re.search(r"dust barrier|zipwall|temp(?:orary)? protection|floor protection|containment", j):
        if not re.search(r"dust barrier|zipwall|temp(?:orary)? protection|containment", descs):
            card = _card_find(rc, "dust barrier") or _card_find(rc, "temporary protection")
            if card:
                try:
                    unit = (float(card.get("price_low")) + float(card.get("price_high"))) / 2.0
                except (TypeError, ValueError):
                    unit = 425.0
                out.append({
                    "description": str(card.get("item") or "Temporary protection / dust barrier (labor)"),
                    "quantity": 1,
                    "unit": "package",
                    "unit_price": round(unit, 2),
                    "total": round(unit, 2),
                    "notes": "Opt-in temp protection from job.",
                })

    if re.search(r"porta(?:ble)?\s*(?:john|toilet)|temp(?:orary)? facilities", j):
        if not re.search(r"porta|temp(?:orary)? facilities", descs):
            card = _card_find(rc, "portable toilet") or _card_find(rc, "temp facilities")
            weeks = 1.0
            m = re.search(r"(\d+)\s*weeks?", j)
            if m:
                weeks = float(m.group(1))
            if card:
                try:
                    unit = (float(card.get("price_low")) + float(card.get("price_high"))) / 2.0
                except (TypeError, ValueError):
                    unit = 225.0
                out.append({
                    "description": str(card.get("item") or "Portable toilet / temp facilities"),
                    "quantity": weeks,
                    "unit": "week",
                    "unit_price": round(unit, 2),
                    "total": round(weeks * unit, 2),
                    "notes": "Opt-in temp facilities from job.",
                })

    return out



def _job_asks_kitchen_cabinets(job: str) -> bool:
    """True only when cabinets/hang-and-set/remodel are positively asked.

 Ban lists like "No framing, drywall, paint, tile, or cabinets" must NOT ask.
 """
    return _scope.parse_scope_flags(job or "").wants_kitchen


def _parse_kitchen_sf(job: str) -> Optional[float]:
    """Kitchen floor sf from L×W or stated kitchen sf — never living/OPA."""
    j = job or ""
    m = re.search(
        r"kitchen[^\d]{0,24}(\d+(?:\.\d+)?)\s*[x×]\s*(\d+(?:\.\d+)?)",
        j,
        re.I,
    )
    if m:
        return round(float(m.group(1)) * float(m.group(2)), 1)
    m = re.search(
        r"(\d+(?:\.\d+)?)\s*[x×]\s*(\d+(?:\.\d+)?)\s*(?:ft\s+)?kitchen",
        j,
        re.I,
    )
    if m:
        return round(float(m.group(1)) * float(m.group(2)), 1)
    m = re.search(
        r"kitchen[^\d]{0,28}~?\s*(\d{2,4})\s*(?:sf|sq\.?\s*ft)",
        j,
        re.I,
    )
    if m:
        v = float(m.group(1))
        if 40 <= v <= 600:
            return v
    return None


def _is_kitchen_labor_row(row: dict) -> bool:
    desc = str((row or {}).get("description") or "").lower()
    if not desc:
        return False
    # Exterior fascia/soffit is not kitchen
    if re.search(r"fascia|exterior", desc):
        return False
    return bool(
        re.search(
            r"cabinet|countertop|backsplash|kitchen\s+sink|dishwasher|garbage\s+disposal|"
            r"range\s*/\s*cooktop|wall oven|in-cabinet wall oven|range\s+hood|kitchen\s+dump|kitchen\s+gfci|"
            r"mount\s+microwave|kitchen\s+faucet|"
            r"frame\s+and\s+finish\s+soffit|"
            r"kitchen\s+gut\s+demo",
            desc,
            re.I,
        )
    )


def _is_weak_kitchen_qty_row(row: dict) -> bool:
    """each/lf/sqft kitchen lines at qty≈1 with no real measure — invent."""
    if not _is_kitchen_labor_row(row):
        return False
    unit = str((row or {}).get("unit") or "").lower()
    desc = str((row or {}).get("description") or "").lower()
    if "package" in unit or "allowance" in unit:
        return False
    if "kitchen cabinet hang and set" in desc and "package" in unit:
        return False
    try:
        qty = float((row or {}).get("quantity") or 0)
    except (TypeError, ValueError):
        qty = 0.0
    if unit in {"each", "ea"} and qty <= 1.5 and re.search(
        r"hang wall cabinet|set base cabinet|set tall|cabinet \(labor\)",
        desc,
        re.I,
    ):
        return True
    if ("lin" in unit or unit in {"lf", "linft"}) and "living" not in unit:
        if qty <= 1.5 and re.search(r"countertop|soffit", desc):
            return True
    if "sq" in unit or unit in {"sf", "sqft", "sq ft"}:
        if qty <= 1.5 and re.search(r"partition|backsplash|frame interior", desc):
            return True
    # partition often unit sqft
    if re.search(r"frame interior partition", desc) and qty <= 1.5:
        return True
    if re.search(r"frame and finish soffit", desc) and qty <= 1.5:
        return True
    return False


def _job_asks_whole_finish_electric(job: str) -> bool:
    return _scope.asks_whole_finish_electric(job or "")


def _job_asks_whole_finish_plumbing(job: str) -> bool:
    return _scope.asks_whole_finish_plumbing(job or "")


def _job_asks_cabinet_crown(job: str) -> bool:
    return _scope.asks_cabinet_crown(job or "")


def job_keeps_one_pass_family(job: str, fam: str) -> bool:
    """A line from only one Formula pass stays only when a deterministic rule requires it."""
    if fam == "finish_electric":
        return _job_asks_whole_finish_electric(job)
    if fam == "finish_plumbing":
        return _job_asks_whole_finish_plumbing(job)
    if fam == "hang_and_set":
        return job_asks_for_cabinets(job)
    if fam == "cabinet_crown":
        return _job_asks_cabinet_crown(job) and job_asks_for_cabinets(job)
    if fam == "kitchen_sink":
        return _job_asks_kitchen_sink(job)
    if fam == "kitchen_faucet" or fam == "sink_faucet_install":
        return _job_asks_sink_faucet(job) and _sink_faucet_uses_install(job)
    if fam == "sink_faucet_replace":
        return _job_asks_sink_faucet(job) and not _sink_faucet_uses_install(job)
    if fam == "lav_faucet":
        return _job_asks_sink_faucet(job)
    if fam == "tub_shower_faucet_install":
        return _job_asks_tub_shower_faucet(job) and _tub_shower_uses_install(job)
    if fam == "tub_shower_faucet_replace":
        return _job_asks_tub_shower_faucet(job) and not _tub_shower_uses_install(job)
    if fam == "disposal":
        return _job_asks_fixture(job, "disposal")
    if fam == "wall_oven":
        return _job_asks_wall_oven(job)
    if fam == "cooktop_hookup":
        return _job_asks_cooktop_or_range(job)
    if fam == "range_hood":
        return _job_asks_range_hood(job)
    if fam == "backsplash":
        return _job_asks_backsplash_tile(job)
    if fam == "countertop":
        return _job_asks_stone_counter_install(job)
    if fam == "ceiling_fan":
        return _job_asks_ceiling_fan(job)
    if fam in {
        "drywall_patch_first",
        "drywall_patch_extra",
        "demo",
        "paint_walls",
        "paint_ceiling",
        "paint_touch",
        "paint",
    }:
        return True
    if fam == "repipe":
        return job_asks_for_repipe(job)
    # Systems scopes: keep a one-pass hit when the job text names that scope.
    if fam in {
        "panel_200a",
        "water_heater",
        "silver_roof",
        "boiler",
        "boiler_vent",
        "rewire",
        "cleanout",
        "dumpster",
        "permits",
        "trash_removal",
    }:
        try:
            from labor_slices import expected_scopes

            return fam in expected_scopes(job or "")
        except Exception:
            return False
    return False


def _kitchen_total_boxes(job: str) -> int:
    """A stated total ('14 boxes'), not a wall/base/tall split."""
    text = (job or "").lower()
    match = re.search(rf"\b({NUMBER_TOKEN})\s+(?:cabinet\s+)?boxes\b", text)
    if match:
        n = parse_number_token(match.group(1))
        if n:
            return int(n)
    match = re.search(rf"\b({NUMBER_TOKEN})\s+cabinets?\b", text)
    if match:
        n = parse_number_token(match.group(1))
        if n:
            return int(n)
    return 0


def _size_from_box_count(n: int) -> str:
    if n <= 10:
        return "small"
    if n <= 17:
        return "medium"
    return "large"


def _tier_token(needle: str) -> str:
    """small / medium / large. Legacy galley, island, and typical still map."""
    n = (needle or "").strip().lower()
    if n in {"small", "small / galley"} or "galley" in n:
        return "small"
    if n in {"large", "large / island"} or "island" in n:
        return "large"
    return "medium"


def _name_is_tier(name: str, tier: str) -> bool:
    """New em-dash tier first. Galley / island only as a legacy fallback."""
    if tier == "small":
        if re.search(r"(?:—|-)\s*small\b", name):
            return True
        return "galley" in name
    if tier == "large":
        if re.search(r"(?:—|-)\s*large\b", name):
            return True
        return "island" in name
    if re.search(r"(?:—|-)\s*medium\b", name):
        return True
    return not re.search(r"small|galley|large|island|medium", name)


def _kitchen_package_tier_needle(job: str) -> str:
    """Hang-and-set size: cabinet lf, else size words, else living sf. Never kitchen-sf 110/180."""
    import rule_engine as _re

    needle, _source, _boxes = _re._hang_tier(job)
    return needle


def _card_hang_and_set(rc: Optional[dict], needle: str, premium: bool = False) -> Optional[dict]:
    """One standard hang-and-set package. Premium lines are not this picker."""
    del premium
    if not rc:
        return None
    for items in (rc.get("categories") or {}).values():
        for item in items:
            name = str(item.get("item") or "").lower()
            if "kitchen cabinet hang and set" not in name or "premium" in name or "crown" in name:
                continue
            if _name_is_tier(name, _tier_token(needle)):
                return item
    return None


def _card_premium_hang(rc: Optional[dict], needle: str) -> Optional[dict]:
    """Philly premium hang, crown included. General has no such line."""
    if not rc:
        return None
    for items in (rc.get("categories") or {}).values():
        for item in items:
            name = str(item.get("item") or "").lower()
            if "kitchen cabinet hang and set" not in name:
                continue
            if "premium" not in name and "crown" not in name:
                continue
            if _name_is_tier(name, _tier_token(needle)):
                return item
    return None


def _card_cabinet_crown(rc: Optional[dict], needle: str) -> Optional[dict]:
    if not rc:
        return None
    for items in (rc.get("categories") or {}).values():
        for item in items:
            name = str(item.get("item") or "").lower()
            if "cabinet crown and light rail" not in name:
                continue
            if _name_is_tier(name, _tier_token(needle)):
                return item
    return None


def _kitchen_tier(job: str) -> str:
    """Box count, then size words or L×W, then living sf."""
    total = _kitchen_total_boxes(job or "")
    if not total:
        counts = _kitchen_box_counts(job or "")
        if any(counts.values()):
            total = int(counts["wall"] + counts["base"] + counts["tall"])
    if total:
        return _size_from_box_count(total)
    return _kitchen_package_tier_needle(job)


def _is_kitchen_included_trim_row(row: dict) -> bool:
    """Scribe, toe kick, and end cap are inside hang-and-set. Loose crown lines are not the card line."""
    desc = str((row or {}).get("description") or "")
    if re.search(r"cabinet crown and light rail", desc, re.I):
        return False
    if re.search(r"finish(?:ing)?\s+plumb|kitchen\s+sink|kitchen\s+faucet", desc, re.I):
        return False
    return bool(re.search(
        r"\bscribes?\b|\btoe\s*kicks?\b|\bkick\s*plates?\b|\bend\s*caps?\b|"
        r"\bcrown(?:\s+molding)?\b|\blight\s*rail\b",
        desc,
        re.I,
    ))


def _is_per_box_cabinet_row(row: dict) -> bool:
    return bool(re.search(
        r"hang wall cabinet|set base cabinet|set tall / pantry|set tall cabinet",
        str((row or {}).get("description") or ""),
        re.I,
    ))


def _is_hang_and_set_row(row: dict) -> bool:
    return "kitchen cabinet hang and set" in str((row or {}).get("description") or "").lower()



def _lab_kitchen_mid_normalize(items):
    """LAB: kitchen lines are normal mid-price rows — drop allowance / range flags."""
    if not items:
        return items
    out = []
    for row in items:
        r = dict(row)
        desc = str(r.get("description") or "").lower()
        is_kit = bool(
            __import__("re").search(
                r"kitchen\s+cabinet|hang\s+and\s+set|install\s+countertop|kitchen\s+allowance",
                desc,
            )
        ) or ("kitchen_allowance" in row)
        if is_kit:
            try:
                lo = float(row.get("price_low") or 0) or None
                hi = float(row.get("price_high") or 0) or None
            except (TypeError, ValueError):
                lo = hi = None
            if lo and hi:
                mid = round((lo + hi) / 2.0, 2)
                qty = float(r.get("quantity") or 1) or 1.0
                r["unit_price"] = mid
                r["total"] = round(mid * qty, 2)
            r.pop("kitchen_allowance", None)
            r.pop("price_low", None)
            r.pop("price_high", None)
        out.append(r)
    return out


def _baseboard_explicit_lf(job: str) -> Optional[float]:
    """Lf tied to baseboard. Frame/wall lf and door-casing lf are not baseboard footage."""
    from job_counts import stated_baseboard_lf

    return stated_baseboard_lf(job)


def _baseboard_named_rooms(job: str) -> list[str]:
    found: list[str] = []
    for match in re.finditer(
        r"\b(dining room|living room|powder room|kitchen|bedroom|bathroom|hallway|hall|"
        r"family room|office|den|laundry|foyer|mudroom|bath)\b",
        job or "",
        re.I,
    ):
        name = match.group(1).lower()
        if name == "bath":
            name = "bathroom"
        if name == "hall":
            name = "hallway"
        if name not in found:
            found.append(name)
    return found


def _baseboard_is_whole_house(job: str) -> bool:
    if re.search(r"\bthroughout\b|\bwhole\s+house\b", job or "", re.I):
        return True
    return not _baseboard_named_rooms(job)


def _baseboard_card(rc: Optional[dict], job: str) -> Optional[dict]:
    text = job or ""
    if re.search(r"vinyl\s+cove|\bcove\s+base\b", text, re.I):
        return _card_find(rc, "vinyl cove")
    return _card_find(rc, "install baseboard")


def _is_baseboard_board_row(row: dict) -> bool:
    desc = str((row or {}).get("description") or "")
    return bool(re.search(
        r"baseboard|3\.25\s*inch\s*base|3-1/4\s*base|clam-?\s*shell|vinyl cove",
        desc,
        re.I,
    ))


def _is_paint_base_casing_row(row: dict) -> bool:
    return bool(re.search(
        r"paint base\s*/\s*casing|\bpaint base\b",
        str((row or {}).get("description") or ""),
        re.I,
    ))


def baseboard_sheet_note(job: str) -> Optional[str]:
    """Named rooms with no footage: a sheet note, not a board line."""
    if not _job_asks_baseboard(job):
        return None
    if _baseboard_explicit_lf(job) is not None or _parse_room_ft(job):
        return None
    if _baseboard_is_whole_house(job):
        return None
    rooms = _baseboard_named_rooms(job)
    if not rooms:
        return None
    if len(rooms) == 1:
        listed = rooms[0]
    elif len(rooms) == 2:
        listed = f"{rooms[0]} and {rooms[1]}"
    else:
        listed = ", ".join(rooms[:-1]) + ", and " + rooms[-1]
    return f"Baseboard footage for {listed} needed to price"


def _baseboard_qty(job: str) -> tuple[Optional[float], bool]:
    """(lf, estimated from living sf). None when the sheet note applies or footage is unknown."""
    stated = _baseboard_explicit_lf(job)
    if stated is not None:
        return stated, False
    # Explicit whole-house baseboard ("throughout" / "whole house" / "entire house") uses living sf
    # even when a single room's LxW is also mentioned in the scope.
    if re.search(r"\bthroughout\b|\bwhole\s+house\b|\bentire\s+house\b", job or "", re.I):
        living = _parse_living_sf(job)
        if living:
            return float(round(living * 0.32)), True
    room = _parse_room_ft(job)
    if room:
        peri = 2 * (float(room[0]) + float(room[1]))
        # room perimeter, less 3 lf only for doors the job names.
        doors = count_doors(job) or 0
        return max(0.0, peri - 3 * doors), False
    if not _baseboard_is_whole_house(job):
        return None, False
    living = _parse_living_sf(job)
    if not living:
        return None, False
    return float(round(living * 0.32)), True


def _apply_baseboard_line(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """One baseboard line from the job text. Not Qwen's footage."""
    if items is None or not rc or str(rc.get("profile") or "") != "full_home":
        return items
    if not _job_asks_baseboard(job):
        return items
    card = _baseboard_card(rc, job)
    qty, estimated = _baseboard_qty(job)
    install_paint = "install + paint" in str((card or {}).get("item") or "").lower()
    out = []
    for row in items:
        if _is_baseboard_board_row(row):
            continue
        if install_paint and _is_paint_base_casing_row(row):
            continue
        out.append(row)
    if baseboard_sheet_note(job) or qty is None or not card or qty <= 0:
        return out
    row = _line(card, qty)
    if estimated:
        row["description"] = (
            f"{row['description']} — footage estimated from living area, confirmed at walkthrough"
        )
    out.append(row)
    return out


def _job_asks_door_casing(job: str) -> bool:
    return bool(re.search(r"\bdoor\s+casing\b", job or "", re.I))


def _job_asks_new_or_prehung_doors(job: str) -> bool:
    """New, replacement, prehung, or install doors. Casing, slabs, or a bare count do not count."""
    text = _interior_door_text(job or "")
    if text is None:  #: the only door asked is the exterior / entry door
        return False
    if re.search(r"\bdoor\s+slabs?\b|\bslab\s+doors?\b", text, re.I) and not re.search(
        r"\bpre[-\s]?hung\b|\binstall(?:ing)?\s+(?:\d+\s+)?interior\s+doors?\b",
        text,
        re.I,
    ):
        return False
    if re.search(r"\bpre[-\s]?hung\b", text, re.I):
        return True
    if re.search(
        r"\b(?:new|replace(?:ment)?|install(?:ing)?)\s+(?:\d+\s+)?(?:interior\s+)?doors?\b"
        r"(?!\s+casing)(?!\s+slabs?)(?!\s+(?:knobs?|levers?|locksets?|handles?|hardware|hinges?|stops?|bumpers?))",
        text,
        re.I,
    ):
        return True
    # "Install trim and doors": the install verb carries over the list (job_counts).
    return install_list_names_doors(text)


def _is_prehung_door_row(row: dict) -> bool:
    """Interior prehung row. The exterior entry-door line is not one."""
    desc = str((row or {}).get("description") or "")
    if re.search(r"entry door|exterior prehung", desc, re.I):
        return False
    return bool(re.search(r"pre[-\s]?hung", desc, re.I))


def _is_slab_door_row(row: dict) -> bool:
    desc = str((row or {}).get("description") or "")
    return bool(re.search(
        r"door\s+slabs?|hang\s+(?:interior\s+)?door\s+slab|slab\s+doors?",
        desc,
        re.I,
    ))


def _is_loose_door_hardware_row(row: dict) -> bool:
    """Knob or door hardware as its own line. The prehung line already includes the knob."""
    if _is_prehung_door_row(row):
        return False
    desc = str((row or {}).get("description") or "")
    return bool(re.search(
        r"\bdoor\s+knob\b|\bknob\s+set\b|\bdoor\s+hardware\b|"
        r"\bpassage\s+(?:knob|set|hardware)\b",
        desc,
        re.I,
    ))


def _new_door_count(job: str) -> Optional[int]:
    match = re.search(r"\b(\d+)\s+doors?\b", job or "", re.I)
    if not match:
        return None
    count = int(match.group(1))
    return count if count > 0 else None


def _guard_door_unit_lines(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """Prehung and slab lines only when the job asks. No second casing or knob charge."""
    if not items:
        return items
    ask_pre = _job_asks_new_or_prehung_doors(job)
    ask_slab = _slab_doors(job)
    out = []
    for row in items:
        if _is_prehung_door_row(row) and not ask_pre:
            continue
        if _is_slab_door_row(row) and not ask_slab:
            continue
        out.append(row)
    if not ask_pre or not any(_is_prehung_door_row(r) for r in out):
        return out
    count = _new_door_count(_interior_door_text(job) or "")
    card = None
    if rc:
        card = _card_find(rc, "pre-hung interior door install") or _card_find(
            rc, "install prehung interior door"
        )
    priced = []
    wrote_prehung = False
    for row in out:
        if _is_loose_door_hardware_row(row) or _is_door_casing_row(row):
            continue
        if _is_prehung_door_row(row):
            if wrote_prehung:
                continue
            wrote_prehung = True
            if count and card:
                priced.append(_line(card, count))
                continue
        priced.append(row)
    return priced


def _casing_explicit_lf(job: str) -> Optional[float]:
    """Lf tied to door casing. A bare lf next to baseboard is not casing footage.

 Paint trim still uses this tighter read. A size such as 2-1/4 between the
 footage and the words is `_door_casing_stated_lf`, for the casing line only.
 """
    text = job or ""
    # The footage and "door casing" stay in one sentence: "baseboard 450 lf. Door casing
    # on 8 doors" is baseboard footage.
    patterns = (
        r"door\s+casing[^\d.;]{0,32}(\d+(?:\.\d+)?)\s*(?:lf|lin(?:ear)?\.?\s*(?:ft|feet))\b",
        r"(\d+(?:\.\d+)?)\s*(?:lf|lin(?:ear)?\.?\s*(?:ft|feet))\b[^\d.;]{0,32}door\s+casing",
    )
    for pat in patterns:
        match = re.search(pat, text, re.I)
        if match:
            return float(match.group(1))
    return None


def _door_casing_stated_lf(job: str) -> Optional[float]:
    """Door-casing footage, including a size such as 2-1/4 in the same sentence.

 Window trim is not door casing. Baseboard footage is not door casing.
 """
    stated = _casing_explicit_lf(job)
    if stated is not None:
        return stated
    text = job or ""
    lf = r"(?:lf|lin(?:ear)?\.?\s*(?:ft|feet))"
    patterns = (
        rf"(\d+(?:\.\d+)?)\s*{lf}\b[^.]{{0,48}}?\bdoor\s+casing\b",
        rf"\bdoor\s+casing\b[^.]{{0,48}}?(\d+(?:\.\d+)?)\s*{lf}\b",
    )
    for pat in patterns:
        match = re.search(pat, text, re.I)
        if match:
            return float(match.group(1))
    return None


def _window_trim_explicit_lf(job: str) -> Optional[float]:
    """Stated window-trim or window-casing footage.

 Accepts lf and bare ft/feet ("Window trim is 14 ft"). Wall height, soffit
 length, and baseboard footage do not count. A window count is not footage.
 """
    text = job or ""
    unit = r"(?:lf|lin(?:ear)?\.?\s*(?:ft|feet)|ft|feet)"
    patterns = (
        rf"\b(?:window\s+trim|window\s+casing)\b[^.]{{0,48}}?(\d+(?:\.\d+)?)\s*{unit}\b",
        rf"(\d+(?:\.\d+)?)\s*{unit}\b[^.]{{0,48}}?\b(?:window\s+trim|window\s+casing)\b",
    )
    for pat in patterns:
        match = re.search(pat, text, re.I)
        if match:
            return float(match.group(1))
    return None


def _casing_door_count(job: str) -> Optional[int]:
    text = job or ""
    cleaned = strip_size_pairs(text)
    match = re.search(r"door\s+casing\s+on\s+(\d+)\s+doors?\b", cleaned, re.I)
    if match:
        return int(match.group(1))
    if not _job_asks_door_casing(text):
        return None
    if installing_prehung_doors(text):
        return None
    match = re.search(r"\b(\d+)\s+doors?\b", cleaned, re.I)
    if match:
        return int(match.group(1))
    return None


def casing_sheet_note(job: str) -> Optional[str]:
    """Door casing with no count and no lf: a sheet note, not a board line."""
    if not _job_asks_door_casing(job):
        return None
    stated = _door_casing_stated_lf(job)
    if installing_prehung_doors(job) and stated is None:
        return None
    if stated is not None or _casing_door_count(job):
        living = _parse_living_sf(job)
        if stated is not None and living and abs(stated - living) < 0.01:
            return "Door casing needs a door count to price"
        return None
    return "Door casing needs a door count to price"


REWIRE_LIVING_SF_NOTE = "HOLD — Need living sf for the whole-house rewire (e.g. 1242)."
_LIVING_SF_HOLD_RE = re.compile(r"^HOLD\s*[—-]\s*need living sf", re.I)


def rewire_needs_living_sf(job: str, items: Optional[list] = None) -> bool:
    """Ed: a whole-house rewire with no living sf asks for it on the desk.

 The engine's "HOLD — need living sf" row is cleared when it is the only line (hold-only
 boards clear to ); this note carries it, the way the wrong-profile HOLD carries its note.
 False when the board still shows that HOLD row (mixed board)."""
    import trade_synonyms as _trade_synonyms

    text = _trade_synonyms.canonical_trade_words(job_for_model(job or ""))
    if not _job_wants_living_sf(text, "rewire") or _parse_living_sf(text):
        return False
    return not any(_LIVING_SF_HOLD_RE.match(str((r or {}).get("description") or "")) for r in (items or []))


def unpriced_board_message(job: str, rc: Optional[dict] = None) -> Optional[str]:
    """On-screen line when the board is empty but the sheet still has a note."""
    if rewire_needs_living_sf(job):
        return REWIRE_LIVING_SF_NOTE + " Add it, then Build again."
    parts = []
    base = baseboard_sheet_note(job)
    if base:
        match = re.match(r"Baseboard footage for (.+) needed to price", base)
        parts.append(
            f"Baseboard footage needed for {match.group(1)}." if match else base
        )
    casing = casing_sheet_note(job)
    if casing:
        parts.append(casing if str(casing).endswith(".") else str(casing) + ".")
    trim = trim_paint_sheet_note(job, rc, items=None)
    if trim:
        parts.append(trim if str(trim).endswith(".") else str(trim) + ".")
    if not parts:
        return None
    return "Nothing priced yet. " + " ".join(parts)


def create_estimate_block_reason(
    items: Optional[list],
    built_job: str,
    scope_now: str,
) -> Optional[str]:
    """Create estimate stays off for an empty board or a board from different scope."""
    rows = [
        row for row in (items or [])
        if str((row or {}).get("description") or "").strip()
    ]
    if not rows:
        if rewire_needs_living_sf(built_job or scope_now):
            return REWIRE_LIVING_SF_NOTE + " Add it, Build again, then Create estimate."
        return "Nothing is priced on this board. Create estimate stays off until there is a line."
    if _is_hold_only_board(rows):
        # a board of $N HOLD rows has nothing priced either.
        return "Only HOLD lines on this board, nothing priced. Answer the HOLD, Build again, then Create estimate."
    built = " ".join(str(built_job or "").split())
    current = " ".join(str(scope_now or "").split())
    if built != current:
        return "The scope box changed after this board was built. Build estimate again, then Create estimate."
    return None


def _casing_qty(job: str) -> Optional[float]:
    """Casing lf: stated length, else 34 lf/door + 21 lf/window. Never living sf."""
    import rule_table as _rt

    living = _parse_living_sf(job)
    stated = _door_casing_stated_lf(job)
    if stated is not None and not (living and abs(stated - living) < 0.01):
        return stated
    if installing_prehung_doors(job) or _job_asks_new_or_prehung_doors(job):
        return None
    doors = _casing_door_count(job) or 0
    windows = _job_count((job or "").lower(), r"(\d+)\s*(?:small\s+)?windows") or 0
    if not doors and not windows:
        return None
    qty = float(doors * _rt.CASING_LF_PER_DOOR + windows * _rt.CASING_LF_PER_WINDOW)
    if living and abs(qty - living) < 0.01:
        return None
    return qty


def _is_window_casing_row(row: dict) -> bool:
    """Basement/window trim uses the 2.25 casing card with a 21 lf/window extra note.

 Do not match the standing card note that says window casing prints on this line.
 """
    desc = str((row or {}).get("description") or "")
    notes = str((row or {}).get("notes") or "")
    if re.search(r"window\s+casing", desc, re.I):
        return True
    return bool(re.search(r"windows?\s*[×x]\s*21\s*lf", notes, re.I))


def _is_door_casing_row(row: dict) -> bool:
    desc = str((row or {}).get("description") or "")
    if re.search(r"prehung|window\s+casing", desc, re.I):
        return False
    if _is_window_casing_row(row):
        return False
    if re.search(r"install casing", desc, re.I) and "paint" not in desc.lower():
        return True
    return bool(re.search(r"door\s+casing|2\.25\s*inch\s*(?:door\s+)?casing", desc, re.I))


def _apply_door_casing_line(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """One casing line from a stated lf or a door count. Throughout is not footage.

 Window trim or casing named with a footage prints Install casing at that lf,
 including when prehung doors already carry their own casing. A window count
 without footage does not become this line.
 """
    if items is None or not rc:
        return items
    window_lf = _window_trim_explicit_lf(job)
    asks = _job_asks_door_casing(job)
    if not asks and window_lf is None:
        return [r for r in items if not _is_door_casing_row(r)]
    card = _card_find(rc, "install casing")
    if window_lf is not None:
        import rule_table as _rt

        living = _parse_living_sf(job)
        door_lf = _door_casing_stated_lf(job)
        if door_lf is not None and not (living and abs(door_lf - living) < 0.01):
            door_qty = float(door_lf)
        elif (
            asks
            and not installing_prehung_doors(job)
            and not _job_asks_new_or_prehung_doors(job)
            and not any(_is_prehung_door_row(r) for r in items)
        ):
            doors = _casing_door_count(job) or 0
            cand = float(doors * _rt.CASING_LF_PER_DOOR) if doors else 0.0
            door_qty = 0.0 if (living and abs(cand - living) < 0.01) else cand
        else:
            door_qty = 0.0
        qty = float(window_lf) + door_qty
    else:
        qty = _casing_qty(job)
        # P5: never bill door-count casing for doors a prehung line already covers.
        if qty and _door_casing_stated_lf(job) is None and any(_is_prehung_door_row(r) for r in items):
            qty = None
    out = [r for r in items if not _is_door_casing_row(r)]
    if window_lf is not None:
        # The basement template's windows × 21 lf guess loses to the stated footage.
        out = [r for r in out if not _is_window_casing_row(r)]
    if qty is None or not card or qty <= 0:
        return out
    row = _line(card, qty)
    mid = _mid_price(card)
    row["unit_price"] = mid
    row["total"] = round(qty * mid, 2)
    row["description"] = str(card.get("item") or row["description"])
    out.append(row)
    return out


EXCLUSION_COUNTERTOPS = "Countertops not included in this estimate."
EXCLUSION_CABINET_BOXES = "Cabinet boxes not included."


def _is_countertop_price_row(row: dict) -> bool:
    desc = str((row or {}).get("description") or "")
    return bool(
        re.search(
            r"install countertop|countertop \(labor\)|countertop install allowance|"
            r"HOLD — need counter",
            desc,
            re.I,
        )
    )


def _spreadsheet_exclusions(
    job: str, items: Optional[list] = None, rc: Optional[dict] = None
) -> list[str]:
    """Kitchen exclusions — never $N line items. No KBB wording.

 (7:48 PM ET): the Full home notes stay on the one card, fired by the job wording.
 Ed 10:49 PM ET: "Print the... notes on every priced hang and set." ET review of dc8d56e: a billed countertop line
 dropped both; "Cabinet boxes not included." prints on every priced hang and set. Beside a billed countertop the
 countertop note stays off (the counter is in the estimate; whether it should still print is Ed's question).
 """
    del rc
    # On the one card the notes go with the cabinets being hung: a wall-oven swap or a backsplash job hangs no
    # cabinets and prints neither (Full home printed them for any kitchen line).
    if not any(_is_hang_and_set_row(r) for r in (items or [])):
        return []
    if any(_is_countertop_price_row(r) for r in (items or [])):
        return [EXCLUSION_CABINET_BOXES]
    return [EXCLUSION_COUNTERTOPS, EXCLUSION_CABINET_BOXES]


def _hold_sheet_notes(job: str, rc: Optional[dict] = None) -> list[str]:
    """HOLD is an on-screen message + sheet note, never a $N board row."""
    out: list[str] = []
    def _hold_msg(row: dict) -> str:
        desc = str((row or {}).get("description") or "").strip()
        extra = str((row or {}).get("notes") or "").strip()
        if extra and extra not in desc:
            return f"{desc}. {extra}"
        return desc

    scoped = _profile_scope_hold(job, rc)
    if scoped:
        for row in scoped:
            desc = str((row or {}).get("description") or "").strip()
            if desc.startswith("HOLD"):
                msg = _hold_msg(row)
                if msg not in out:
                    out.append(msg)
    missing = _missing_template_hold(job, rc) if rc else None
    if missing:
        for row in missing:
            desc = str((row or {}).get("description") or "").strip()
            if desc.startswith("HOLD"):
                msg = _hold_msg(row)
                if msg not in out:
                    out.append(msg)
    pid = str((rc or {}).get("profile") or "general")
    kind = str((rc or {}).get("kind") or "")
    package_job = pid == "full_home" or _is_package_allowance_job(job, None)
    if pid != "full_home" and not package_job and not _reno_floor_sf(job) and _is_area_reno(job):
        msg = "HOLD — need room size (e.g. 34x16 feet)"
        if msg not in out:
            out.append(msg)
    if _paint_mat.job_has_drop_ceiling(job) and not _paint_mat.drop_ceiling_room(job):
        msg = "HOLD — Drop ceiling needs room size."
        if msg not in out:
            out.append(msg)
    msg = surround_tile_sf_hold_note(job, rc)
    if msg and msg not in out:
        out.append(msg)
    # (P4): a caulk-only trim ask with no lf (or no caulk line on the card) asks, even on a cleared board.
    for row in _caulk_only_trim_lines(job, [], rc) or []:
        desc = str(row.get("description") or "")
        if desc.startswith("HOLD"):
            note = f"{desc}. {row.get('notes')}".strip(". ") if row.get("notes") else desc
            if note not in out:
                out.append(note)
    return out


SURROUND_SF_HOLD_NOTE = (
    "HOLD — need surround sf. Tiled shower / tub surround named with no wall-tile sf. "
    "Add the surround sf (for example 60 sf of surround tile), then Build."
)


def surround_tile_sf_hold_note(job: str, rc: Optional[dict] = None) -> Optional[str]:
    """A tiled surround with no stated sf: the HOLD is a sheet note, so a cleared HOLD-only board still asks.

 Smoke 2026-11-17: "Tile shower surround 5x8" put "HOLD — need surround sf" on the board, then the HOLD-only
 board cleared to and nothing asked for the sf. A bath floor size (5x8) is not the surround area.
 """
    clauses = [c for c in _clause_list(job or "") if _clause_is_surround_tile_ask(c)]
    if not clauses or any(_parse_shower_wall_tile_sf(c) for c in clauses):
        return None
    # the 60 sf alcove estimate prices it; the note is only for a card with no surround-tile line.
    if rc is None or _card_find_exact(rc, _SURROUND_TILE):
        return None
    return SURROUND_SF_HOLD_NOTE


def _batt_insulation_sf(job: str) -> Optional[float]:
    """Stated batt / insulation sf only — never house living sf or another trade's sf."""
    text = job or ""
    try:
        from job_counts import stated_insulation_sf as _stated_insul
        wall = _stated_insul(text)
        if wall and wall > 0:
            return float(wall)
    except Exception:
        pass
    for part in re.split(r"[.;!?\n]+", text):
        if not re.search(r"\binsulat(?:e|ion|ing)\b|\bbatts?\b", part, re.I):
            continue
        if re.search(r"\b(?:no|not|without)\s+(?:\w+\s+)?(?:batts?|insulation)|insulation\s+(?:later|by\s+others?|stains?)", part, re.I):
            continue
        # Prefer an sf that appears after the insulation/batt ask ("1500 sf house, install batts in 200 sf"),
        # or any non-living sf inside an insulation-only clause.
        insul_m = re.search(r"\binsulat(?:e|ion|ing)\b|\bbatts?\b", part, re.I)
        tail = part[insul_m.end():] if insul_m else part
        for segment in (tail, part):
            for m in re.finditer(rf"{_SF_COMMA_NUM}\s*(?:sf|sq\.?\s*ft\.?|sqft|square\s+f(?:ee|oo)t)\b", segment, re.I):
                if _is_living_sf_match(segment, m):
                    continue
                if segment is part and re.match(
                    r"\s*(?:of\s+)?(?:\w+\s+){0,2}?(?:walls?|ceilings?|floor(?:s|ing)?|tiles?|lvp|lvt|roof|deck|patio|carpet|hardwood|laminate|drywall|sheetrock|patch|skim)\b",
                    segment[m.end(): m.end() + 36],
                    re.I,
                ):
                    continue
                val = float(m.group(1).replace(",", ""))
                if val > 0:
                    return val
    return None


def insulation_sheet_note(job: str) -> Optional[str]:
    """Named batt/insulation with no stated sf → sheet note, never living-sf invent."""
    text = job or ""
    if not re.search(r"\binsulat(?:e|ion|ing)\b|\bbatts?\b", text, re.I):
        return None
    if re.search(r"\b(?:no|without)\s+(?:insulation|batts?)\b|insulation\s+later", text, re.I):
        return None
    if _batt_insulation_sf(text):
        return None
    # A HOLD, not a bare note: named insulation never looks priced (misses #1 / #2).
    return "HOLD — how many sf of batt insulation? (no area stated)"


def estimate_sheet_notes(
    job: str, items: Optional[list] = None, rc: Optional[dict] = None
) -> list[str]:
    """Exclusions + sheet notes the customer sheet prints. Golden runner uses this."""
    import trade_synonyms as _trade_synonyms

    job = _trade_synonyms.canonical_trade_words(job or "")
    notes = list(_spreadsheet_exclusions(job, items, rc))
    for note in (
        baseboard_sheet_note(job),
        casing_sheet_note(job),
        trim_paint_sheet_note(job, rc, items=items),
        access_hole_sheet_note(job),
        insulation_sheet_note(job),
    ):
        if note:
            notes.append(note)
    for note in _hold_sheet_notes(job, rc):
        if note and note not in notes:
            notes.append(note)
    if rewire_needs_living_sf(job, items):
        notes.append(REWIRE_LIVING_SF_NOTE)
    try:
        import rule_engine as _re

        for note in _re.extra_sheet_notes(job, items, rc):
            if note and note not in notes:
                notes.append(note)
    except Exception:
        pass
    return notes
# Ed 8:32 PM ET Nov 23 (via ET): "in existing cabinet" / "in the existing countertop" is where the work goes, not cabinet
# or countertop work ("Mount a new wall oven in existing cabinet", "a cooktop in the existing countertop").
EXISTING_PLACE = re.compile(
    r"\b(?:in|into|on|onto|under|over|above|below|beneath|inside|to|from|between)\s+(?:the\s+|an?\s+|our\s+|my\s+|their\s+)?"
    r"(?:existing|current|same)\s+(?:kitchen\s+|base\s+|upper\s+|lower\s+|wall\s+|granite\s+|quartz\s+|laminate\s+)?"
    r"(?:cabinets?|cabinetry|countertops?|counter[\s-]?tops?|counters?|tops?)\b",
    re.I,
)


def mask_existing_place(text: str) -> str:
    return EXISTING_PLACE.sub(" ", text or "")




# ET review of 5eba04a (live port, Nov 23): "Paint the island, 6 doors and 4 drawers" paints the island's cabinets.
# The island named as the painted thing is cabinet painting (the cabinet painting lines; the HOLD on live), never new boxes. Not an island
# wall, light or countertop.
_ISLAND_PAINT = (
    r"\b(?:paint\w*|re-?paint\w*|refinish\w*|stain\w*|re-?stain\w*|reface\w*|refacing|resurfac\w*|spray\w*)\s+"
    r"(?:(?:and|&|then)\s+(?:glaz\w+|strip\w*|grain[\s-]?fill\w*|prime\w*|seal\w*)\s+)?"
    r"(?:(?:the|our|kitchen|center|centre|existing|old)\s+)*island\b"
    r"(?!\s+(?:walls?|ceilings?|lights?|lighting|pendants?|counter\w*|tops?|area|end\s+wall)\b)"
)

_KITCHEN_CABINETS_NAMED = re.compile(
    # RULE CHANGE (11:56 PM ET): "Both should only get the hang and set when it's part of the scope."
    # Cabinets have to be named (new cabinets, a cabinet install, boxes, uppers / lowers). A kitchen gut, a
    # studs demo, a remodel or a "new kitchen" alone is demo / cleanout only: no package. Bare "hang and set"
    # and bare "island" do not match here; job_asks_for_cabinets is the single check.
    r"\bcabinets?\b|\bcabinetry\b|\bboxes\b|\bbx\b|\buppers?\b|\blowers?\b",
    re.I,
)
#"hang and set" aimed at non-cabinet material (drywall, sheetrock, sheets, board, doors, windows, etc.)
# is never a cabinet ask.
_HANG_AND_SET_NON_CABINET = re.compile(
    r"\bhang(?:ing)?[\s-]+(?:and|&|\+|n)[\s-]+set(?:ting)?\s+"
    r"(?:(?:the|a|an|all|some|new|\d+(?:\.\d+)?)\s+)*"
    r"(?:(?:sheets?|boards?|panels?|pieces?)\s+(?:of\s+)?)?"
    r"(?:drywall|sheet\s*rock|rock|wallboard|green\s*board|cement\s*board|backer\s*board|durock|hardie\w*|board|"
    r"sheets?|interior\s+doors?|exterior\s+doors?|prehung\s+doors?|doors?|windows?|trim|baseboards?|casing|tile|lvp|lvt|flooring)\b",
    re.I,
)
# step 2: require a real hang-and-set ask (verb + object, infinitive "to hang and set", or scoped kitchen/cabinet
# header/verb before "hang and set"); never bare/past/by-others/question mentions ("last time we did a hang and set",
# "hang and set was done by others", "price for hang and set?").
_HANG_AND_SET_PHRASE = re.compile(
    r"\bhang(?:ing)?[\s-]+(?:and|&|\+|n)[\s-]+set(?:ting)?\b", re.I
)
_HANG_AND_SET_DISQUALIFY = re.compile(
    r"\b(?:no|without|skip\w*|exclud(?:e|ed|ing)?|omit(?:ted|ting)?|existing|old|current|previous|prior|recent|"
    r"keep\w*|leav\w+|retain\w*)\s+(?:(?:the|a|an|any|new|old|existing|kitchen|cabinet)\s+)*"
    r"hang(?:ing)?[\s-]+(?:and|&|\+|n)[\s-]+set(?:ting)?\b|"
    r"\b(?:do\s+not|don['’]?t|dont|not|never)\s+"
    r"(?:(?:do|doing|need|want|include|including|touch|touching|perform)\s+)?"
    r"(?:(?:the|a|an|any|new|kitchen|cabinet)\s+)*hang(?:ing)?[\s-]+(?:and|&|\+|n)[\s-]+set(?:ting)?\b|"
    r"\b(?:last\s+time|previously|earlier|already|used\s+to|back\s+in\s+\d{4}|last\s+(?:year|month|week))\b|"
    r"\b(?:did|had|got|finished|completed|saw|noticed)\s+(?:a\s+|the\s+|an\s+|our\s+)?"
    r"(?:(?:kitchen|cabinet|new|full)\s+)*hang(?:ing)?[\s-]+(?:and|&|\+|n)[\s-]+set(?:ting)?\b|"
    r"\bhang(?:ing)?[\s-]+(?:and|&|\+|n)[\s-]+set(?:ting)?\b[^.;!\n]{0,36}"
    r"\b(?:was\s+done|were\s+done|is\s+done|already\s+done|done\s+(?:by|last|in|already|previously|years?|months?)|"
    r"completed|finished|by\s+others|by\s+(?:the\s+)?(?:owner|customer|seller|cabinet\s+company|previous)|"
    r"stays?|staying|remains?|in\s+place|excluded|not\s+included|not\s+needed|not\s+in\s+scope|out\s+of\s+scope|later)\b|"
    r"\b(?:ask(?:ing)?\s+about|what\s+about|how\s+much\s+(?:for|to|is)|price\s+(?:for|to|of)|"
    r"cost\s+(?:for|to|of)|quote\s+for|wondering\s+about|thinking\s+about|maybe|consider(?:ing)?|optional(?:ly)?|"
    r"if\s+(?:we|they|you)\s+(?:do\s+(?:a\s+)?)?hang(?:ing)?[\s-]+(?:and|&|\+|n)[\s-]+set(?:ting)?)\b",
    re.I,
)
_HANG_AND_SET_ASK = re.compile(
    r"\bhang(?:ing)?[\s-]+(?:and|&|\+|n)[\s-]+set(?:ting)?\s+"
    r"(?:(?:the|a|an|all|some|new|our|owner[\s-]?supplied|full|small|medium|large|galley|kitchen|"
    r"wall|base|tall|upper|lower|\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
    r"thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|twenty[\s-]?\w+|thirty|"
    r"half\s+a\s+dozen|a\s+dozen|dozen)\s+)*"
    r"(?:cabinets?|cabinetry|boxes|bx|uppers?|lowers?|kitchen|island|them|['’]?em)\b|"
    r"\bto\s+hang[\s-]+(?:and|&|\+|n)[\s-]+set\b|"
    r"\b(?:kitchen(?:\s+cabinets?)?|cabinets?|cabinetry|new|full|complete|small|medium|large|galley|"
    r"need(?:s|ed|ing)?(?:\s+a|\s+the)?|want(?:s|ed|ing)?(?:\s+a|\s+the)?|do(?:ing)?(?:\s+a|\s+the)?|"
    r"install\w*(?:\s+a|\s+the)?|includ(?:e|es|ing)(?:\s+a|\s+the)?|add(?:s|ed|ing)?(?:\s+a|\s+the)?|"
    r"with(?:\s+a|\s+the)?)\s+(?:(?:kitchen|cabinet|new|full|small|medium|large|galley)\s+)*"
    r"hang(?:ing)?[\s-]+(?:and|&|\+|n)[\s-]+set(?:ting)?\b",
    re.I,
)


def _hang_and_set_phrase_asked(text: str) -> bool:
    """True only when 'hang and set' is positively asked (verb + cabinet/kitchen object, 'to hang and set',
 or scoped 'kitchen hang and set' / 'need a hang and set'), not a bare/past/by-others/question mention
 or non-cabinet drywall/door hang-and-set."""
    cleaned = _HANG_AND_SET_NON_CABINET.sub(" ", text or "")
    if not _HANG_AND_SET_PHRASE.search(cleaned):
        return False
    for sent in re.split(r"(?<=[.!?])\s+|\n+|;+", cleaned):
        s = sent.strip()
        if not s or not _HANG_AND_SET_PHRASE.search(s):
            continue
        if s.endswith("?"):
            continue
        for clause in re.split(r",|\bbut\b", s, flags=re.I):
            c = clause.strip()
            if not c or not _HANG_AND_SET_PHRASE.search(c):
                continue
            if _HANG_AND_SET_DISQUALIFY.search(c):
                continue
            if _HANG_AND_SET_ASK.search(c):
                return True
    return False
# ET reviews of 0522560 / 499a477: the kitchen itself is gutted ("Gut the kitchen", "Gut kitchen and...", "Gut and
# remodel the kitchen"), read in the words as typed. Never "Gut the bathroom next to the kitchen".
# ET review of 6e5b898: (F) one or two plain describers may sit before "kitchen" ("Gut the entire kitchen", "the old
# galley kitchen"); (E) the kitchen may be one of a list of gutted rooms joined by "and", commas or "then" ("Gut the
# bathroom and kitchen", "Gut the bath, kitchen and hall", "Gut the basement and the kitchen"). A kitchen after a
# place word ("next to / off / by the kitchen") is not in the list.
_GUT_ART = r"(?:(?:the|our|this|a|that)\s+)?"
_GUT_DESC = r"(?:(?:entire|whole|old|existing|current|original|small|galley|main|little|tiny|outdated|dated)\s+){0,2}"
_GUT_ROOM = (
    r"(?:(?:hall|master|guest|half|full|main|upstairs|downstairs|kids'?|primary|second)\s+)?"
    r"(?:bath(?:room)?s?|basement|bedrooms?|laundry(?:\s+room)?|garage|attic|den|office|closets?|powder\s+room|"
    r"living\s+room|dining\s+room|family\s+room|hall(?:way)?)"
)
_GUT_SEP = r"\s*(?:,\s*(?:and\s+|then\s+)?|\s+and\s+(?:then\s+)?|\s+then\s+|\s*&\s*)"
_KITCHEN_GUT_TYPED = re.compile(
    r"\bgut(?:ted|ting)?\s+(?:out\s+)?(?:and\s+(?:remodel|redo|rebuild|renovate)\s+)?"
    rf"(?:{_GUT_ART}{_GUT_DESC}{_GUT_ROOM}{_GUT_SEP})*{_GUT_ART}{_GUT_DESC}kitchen\b"
    r"(?!\s+(?:floors?|ceilings?|walls?|sink|counter\w*|backsplash|island)\b)",
    re.I,
)


def _job_asks_for_cabinets(job: str, *, include_island: bool = True) -> bool:
    """Shared cabinet-ask check backing job_asks_for_cabinets and _island_pieces."""
    raw = job or ""
    if not raw.strip():
        return False
    if _is_kitchen_punch(raw):
        return False
    if cabinet_paint_is_the_only_cabinet_work(raw):
        return False

    text = _scope.strip_negated_finish_phrases(raw)
    text = re.sub(r"\bmedicine\s+cabinets?\b", " ", text, flags=re.I)
    text = re.sub(r"cabinet[\s-]?mount(?:ed)?\s+ovens?", " ", text, flags=re.I)
    text = re.sub(r"in-cabinet\s+(?:wall\s+)?ovens?", " ", text, flags=re.I)
    text = _CABINET_REINSTALL.sub(" ", text)
    text = _mask_cabinet_finish_work(text)
    text = _HANG_AND_SET_NON_CABINET.sub(" ", text)

    if include_island and _island_asks_install(text):
        # (7:02 AM ET): a stated island / island-countertop length with NO
        # cabinet install / hang-and-set ask is island-only, NOT a cabinet ask (no $N package).
        # A no-length island install ask stays a cabinet ask here (the 12:35 AM ET $N-per-island set row is
        # applied in _kitchen_island_base / hang_and_set_rows, not by this check).
        if not _island_only_lengths(text):
            return True
    if re.search(
        r"\b(?:no|without|skip|exclud(?:e|ing))\s+(?:(?:the|a|an|any|new|old|existing|kitchen)\s+)*"
        r"(?:cabinets?(?!\s+(?:hardware|pulls?|knobs?|handles?|hinges?|doors?|drawers?|fronts?|faces?|crown|trim|light(?:ing|s)?|paint\w*)\b)|"
        r"boxes|hang[\s-]?and[\s-]?set)\b|"
        r"\b(?:do\s+not|don['’]?t|dont|not)\s+(?:(?:do|doing|touch|touching|replace|replacing|install|installing|hang|hanging|set|setting|add|adding|put(?:ting)?\s+in)\s+)"
        r"(?:(?:the|a|an|any|new|old|existing|kitchen)\s+)*"
        r"(?:cabinets?(?!\s+(?:hardware|pulls?|knobs?|handles?|hinges?|doors?|drawers?|fronts?|faces?|crown|trim|light(?:ing|s)?|paint\w*)\b)|"
        r"boxes|hang[\s-]?and[\s-]?set)\b|"
        r"\bno\s+cabinet\s+work\b|"
        r"\bcabinets?\s+(?:later|excluded|out\s+of\s+scope)\b|"
        r"\bnot\s+in\s+scope:[^\n]{0,80}\bcabinets?\b",
        raw,
        re.I,
    ) and not re.search(
        r"\bhang(?:ing)?[\s-]+(?:and|&|\+|n)[\s-]+set\b.{0,40}\d+\s+(?:kitchen\s+)?(?:cabinet|box|bx|upper|lower)|"
        r"\b\d+\s+(?:cabinet\s+)?boxes\b",
        text,
        re.I,
    ):
        return False

    if cabinet_install_by_pronoun(raw):
        return True
    # step 2: require a real hang-and-set ask (not drywall/doors, not bare/past/by-others/question).
    if _hang_and_set_phrase_asked(text):
        return True

    if not re.search(r"\b(?:cabinets?|cabinetry|boxes|bx|uppers?|lowers?)\b", text, re.I):
        return False

    if re.search(
        r"\bhang(?:ing)?\s+(?:(?:the|new|our|all|\w+)\s+){0,3}(?:kitchen\s+)?(?:cabinets?|cabinetry|boxes|bx|uppers?|lowers?)\b|"
        r"\b(?:install\w*|replac\w*|set(?:ting)?|put(?:ting)?\s+in|add(?:ing)?)\s+"
        r"(?:(?:the|new|our|all|some|old|existing|\d+|twelve|ten|fourteen|sixteen|eighteen|twenty)\s+)*"
        r"(?:kitchen\s+|wall\s+|base\s+|tall\s+|upper\s+|lower\s+)?(?:cabinets?|cabinetry|boxes|bx|uppers?|lowers?)\b"
        r"(?!\s+(?:hardware|pulls?|knobs?|handles?|hinges?|doors?|drawers?|fronts?|faces?)\b)|"
        r"\bnew\s+(?:kitchen\s+|wall\s+|base\s+|tall\s+|upper\s+|lower\s+)?(?:cabinets?|cabinetry)\b"
        r"(?!\s+(?:hardware|pulls?|knobs?|handles?|hinges?|doors?|drawers?|fronts?|faces?)\b)|"
        r"\bcabinet\s+install(?:ation)?\b|"
        r"\b\d+\s+(?:cabinet\s+)?(?:boxes|bx)\b|"
        r"\buppers?\b|\blowers?\b",
        text,
        re.I,
    ):
        return True
    if _kitchen_total_boxes(text):
        return True
    counts = _kitchen_box_counts(text)
    return bool(any(counts.values()))


def job_asks_for_cabinets(job: str) -> bool:
    """Single shared check ( step 1, fixes + ): does this job ask for new kitchen
 cabinets / a cabinet install / hang-and-set of cabinets (or an installed kitchen island)?

 Preserves every existing ruling:
 - new cabinets or a cabinet install named is the scope; a kitchen
 gut / remodel / "new kitchen" alone does not carry the $N package.
 - "The kitchen just got new cabinets" / kept / existing-place cabinets are not the scope.
 - Cabinet doors / drawer fronts / shelves / small parts / hardware / painting alone are not boxes.
 - Reinstalling existing cabinets or demo-only cabinets is not the new-cabinet package.
 - "No cabinets / skip the cabinets / no cabinet work" is not the scope.
 -: "hang and set" counts only with cabinet/box/upper/lower objects (never drywall/doors/etc.).
 - / (R2; ): a bare singular or plural island mention
 (or "stays", "has no island", "remove/keep/demo the island(s)", "Kitchen with two islands."
 alone), or a stated island / island-countertop length with NO cabinet install / hang-and-set ask (island-only at $N/lf, $N minimum each) is not a cabinet ask; an install verb
 with a no-length island, or a cabinet ask joined/beside the island(s), counts.
 """
    return _job_asks_for_cabinets(job, include_island=True)


def _job_names_kitchen_cabinets(job: str) -> bool:
    """Thin caller to job_asks_for_cabinets (kept for existing callers and tests)."""
    return job_asks_for_cabinets(job)


# (6:21 PM ET): "paint cabinets and cabinet hardware don't add hang-and-set; only new cabinets, gut or
# remodel do." Painted / refinished / stained / refaced cabinets and cabinet hardware (pulls, knobs, handles, hinges)
# are not cabinets named.
_CABINET_FINISH_WORK = re.compile(
    EXISTING_PLACE.pattern + r"|"
    # ET (Ed 8:32 PM ET Nov 23): "Add 12 knobs to the cabinets" / "12 knobs on the kitchen cabinets" puts hardware on the
    # cabinets that are there; the cabinets are not new.
    r"\b(?:knobs?|pulls?|handles?|hinges?|hardware|bumpers?|shel(?:f|ves)|locks?|latch(?:es)?|catch(?:es)?|slides?)\s+"
    r"(?:on|onto|to|for|in|inside)\s+(?:(?:the|our|all|existing|old|"
    r"kitchen|bathroom|bath|upper|lower|base|wall|\d+)\s+)*(?:cabinets?|cabinetry|cabinet\s+(?:doors?|drawers?))\b|"
    + _ISLAND_PAINT + r"(?:\s+(?:cabinets?|cabinetry|base|boxes))?\b|"
    r"\b(?:paint\w*|re-?paint\w*|refinish\w*|stain\w*|re-?stain\w*|reface\w*|refacing|resurfac\w*|spray\w*|prime\w*|"
    r"clean\w*|touch[\s-]?up)\s+(?:(?:and|&|then)\s+(?:glaz\w+|strip\w*|grain[\s-]?fill\w*|prime\w*|seal\w*)\s+)?"
    r"(?:the\s+|our\s+|all\s+(?:the\s+)?|existing\s+|old\s+|\d+\s+|"
    r"(?:oak|maple|cherry|wood|laminate|thermofoil|stained|painted|dark|white)\s+)*"
    r"(?:kitchen\s+|bathroom\s+|bath\s+|island\s+|upper\s+|lower\s+|base\s+|wall\s+)*"
    r"(?:cabinets?|cabinetry|cabinet\s+(?:doors?|boxes|fronts?|faces?)|vanit(?:y|ies)(?:\s+(?:cabinets?|cabinetry))?)\b|"
    r"\b(?:kitchen\s+)?cabinets?\s+(?:hardware|pulls?|knobs?|handles?|hinges?)\b|"
    r"\b(?:cabinets?|cabinetry)\s+(?:painting|refinishing|staining|refacing)\b|"
    # (8:48 PM ET): demo only is the demo line, and reinstalling the existing cabinets is not new
    # cabinets: neither adds the hang-and-set package.
    r"\b(?:demo\w*|gut(?:ted|ting)?(?:\s+out)?|remov\w*|tear\w*(?:\s+out)?|rip\w*(?:\s+out)?|pull\w*(?:\s+out)?|take\s+out|re-?install\w*|"
    r"re-?hang\w*|re-?set\w*|put\s+back)(?:\s+(?:and|&|then)\s+(?:re-?install\w*|re-?hang\w*|re-?set\w*|put\s+back))?"
    r"\s+(?:(?:the|our|all|existing|old|same|original|kitchen|bathroom|bath|upper|lower|base|wall)\s+)*"
    r"(?:cabinets?|cabinetry)\b",
    re.I,
)


# (10:32 PM ET): "Paint cabinets and cabinet hardware add a HOLD line, no invented price."
_CABINET_PAINT_NAMED = re.compile(
    _ISLAND_PAINT + r"|"
    r"\b(?:paint\w*|re-?paint\w*|refinish\w*|stain\w*|re-?stain\w*|reface\w*|refacing|resurfac\w*|spray\w*)\s+"
    # "Paint and glaze 22 cabinet doors" / "Paint 20 thermofoil cabinet doors" (extras-addendum.md wordings).
    r"(?:(?:and|&|then)\s+(?:glaz\w+|strip\w*|grain[\s-]?fill\w*|prime\w*|seal\w*)\s+)?"
    r"(?:the\s+|our\s+|all\s+(?:the\s+)?|existing\s+|old\s+|\d+\s+|"
    r"(?:oak|maple|cherry|wood|laminate|thermofoil|stained|painted|dark|white)\s+)*"
    r"(?:kitchen\s+|bathroom\s+|bath\s+|island\s+|upper\s+|lower\s+|base\s+|wall\s+)*"
    r"(?:cabinets?|cabinetry|cabinet\s+(?:doors?|boxes|fronts?|faces?)|drawer\s+(?:fronts?|faces?)|"
    # (11:01 PM ET): vanities and small bath cabinet jobs are cabinet painting too (same minimums).
    r"vanit(?:y|ies)(?:\s+(?:cabinets?|doors?|drawers?(?:\s+fronts?)?))?)\b|"
    r"\b(?:cabinets?|cabinetry)\s+(?:painting|refinishing|staining|refacing)\b|"
    # ET review of 070ecdb (D): "Paint the kitchen 12x12 and the cabinets".
    r"\b(?:paint\w*|re-?paint\w*|refinish\w*|stain\w*)\b[^.;!?\n]{0,50}?\b(?:and|&|plus)\s+(?:the\s+|all\s+(?:the\s+)?)?"
    r"(?:kitchen\s+|bathroom\s+|bath\s+)?(?:cabinets?|cabinetry|vanit(?:y|ies))\b",
    re.I,
)
_CABINET_HARDWARE_NAMED = re.compile(r"\b(?:kitchen\s+)?cabinets?\s+(?:hardware|pulls?|knobs?|handles?|hinges?)\b", re.I)


def cabinet_paint_named(job: str) -> bool:
    return bool(_CABINET_PAINT_NAMED.search(raw_job_text(job or "")) or _CABINET_PAINT_NAMED.search(job or ""))


def cabinet_hardware_named(job: str) -> bool:
    for text in (raw_job_text(job or ""), job or ""):
        if _CABINET_HARDWARE_NAMED.search(text) or re.search(r"(?i)\b(?:cabinet|drawer)\s+pulls?\b|\bpulls\b", text):
            return True
        if re.search(r"(?i)\b(?:knobs?|handles?|hinges?)\b", text):
            import job_counts as _jc

            if _jc.cabinet_knob_job(text):
                return True
    return False


# (10:58 PM ET): "Chiefs numbers are good." the owner's assistant's cabinet system (prep included): spray door
# $N / drawer front $N / spray kitchen minimum $N; brush-and-roll door $N / drawer front $N / brush minimum
# $N; hardware $N reuse holes / $N new holes / $N fill old holes, $N hardware-only minimum. Brush-and-roll
# unless the job says spray. Counts come from the job; a missing count, or anything the system does not price, is a
# HOLD (labor_slices), never an invented price.
CABINET_PAINT_ITEMS = {
    ("brush", "door"): "Cabinet painting — brush and roll, per door, both sides (labor)",
    ("brush", "drawer"): "Cabinet painting — brush and roll, per drawer front (labor)",
    ("spray", "door"): "Cabinet painting — spray, per door, both sides (labor)",
    ("spray", "drawer"): "Cabinet painting — spray, per drawer front (labor)",
    # Chief's pricing-system.md §2 / §4 (the source of truth, ): a finished exposed end or side panel
    # bills at the door rate; a tall pantry / utility door 60 in. or taller is 1.5 door units.
    ("brush", "end"): "Cabinet painting — brush and roll, per exposed end / side panel (labor)",
    ("spray", "end"): "Cabinet painting — spray, per exposed end / side panel (labor)",
    ("brush", "pantry"): "Cabinet painting — brush and roll, per tall pantry door 60 in. or taller (labor)",
    ("spray", "pantry"): "Cabinet painting — spray, per tall pantry door 60 in. or taller (labor)",
}
CABINET_PANTRY_UNITS = 1.5
CABINET_PAINT_MIN_TOTAL = {"brush": 500.0, "spray": 1000.0}
CABINET_HARDWARE_ITEMS = {
    "reuse": "Cabinet hardware install — existing holes (labor)",
    "new": "Cabinet hardware install — new holes (labor)",
    "fill": "Cabinet hardware install — fill old holes (labor)",
}
CABINET_HARDWARE_MIN_TOTAL = 60.0
CABINET_HARDWARE_HOLES_NOTE = "Existing holes assumed (hole situation not stated)."
CABINET_HARDWARE_PAINT_FILL_NOTE = "Old holes are filled in the cabinet paint prep (in the paint price); new layout drilled."
_CAB_N = r"(\d+)"
_CAB_DOORS = re.compile(
    rf"\b{_CAB_N}\s+(?:(?:kitchen|cabinet|vanity|bathroom|bath|upper|lower|base|wall|standard|island|glass(?:[\s-]frame)?|"
    rf"oak|maple|cherry|wood|laminate|thermofoil|stained|painted|dark|white)\s+)*"
    # (ET review of fac9370): "2 bathroom doors" are room doors (the interior-door paint count reads them),
    # never cabinet doors too; "2 bathroom vanity doors" stays cabinet doors.
    rf"(?<!\bbathroom\s)(?<!\bbath\s)doors?\b(?!\s*knobs?)|"
    # A door-sized applied or appliance panel that gets painted is 1 door (pricing-system.md §2).
    rf"\b{_CAB_N}\s+(?:(?:painted|door[\s-]sized)\s+)*(?:appliance|applied|fridge|refrigerator|dishwasher)\s+panels?\b", re.I)
_CAB_PANTRY = re.compile(
    rf"\b{_CAB_N}\s+(?:tall\s+)?(?:pantry|utility)(?:\s+cabinet)?\s+doors?\b|\b{_CAB_N}\s+tall\s+(?:cabinet\s+)?doors?\b", re.I)
_CAB_PANTRY_NAMED = re.compile(r"\b(?:tall\s+)?(?:pantry|utility)(?:\s+cabinet)?\s+doors?\b|\btall\s+(?:cabinet\s+)?doors?\b", re.I)
_CAB_END_WORD = r"(?:exposed\s+sides?|end\s+panels?|side\s+panels?|ends?)"
_CAB_ENDS = re.compile(
    rf"\b{_CAB_N}\s+(?:(?:finished|exposed|decorative|cabinet|island|side[\s-]sized|applied)\s+)*{_CAB_END_WORD}\b", re.I)
_CAB_ENDS_NAMED = re.compile(r"\bexposed\s+(?:ends?|sides?)\b|\bfinished\s+ends?\b|\b(?:end|side)\s+panels?\b", re.I)
_CAB_DRAWERS = re.compile(
    rf"\b{_CAB_N}\s+(?:(?:kitchen|cabinet|vanity|bathroom|bath|oak|maple|cherry|wood|laminate|thermofoil|stained|painted|dark|white)\s+)*"
    rf"drawer(?:\s+(?:fronts?|faces?)|s)?\b", re.I)
_CAB_PIECES = re.compile(
    rf"\b{_CAB_N}\s+(?:(?:new|cabinet|kitchen|drawer|door)\s+)*(?:pulls?|knobs?|handles?|hinges?|pieces?(?:\s+of\s+hardware)?)\b", re.I)
# (11:01 PM ET): priced add-ons, only when the job says them. Interiors = 25% of the base paint total
# (before the minimum bump); dark-to-light or a third coat = $N per billed piece, $N minimum; two-tone / island
# accent = $N.
CABINET_INTERIORS_ITEM = "Cabinet painting — interiors (25% of base cabinet paint)"
CABINET_INTERIORS_RATE = 0.25
CABINET_MINIMUM_ITEM = "Cabinet painting minimum (adjustment)"
CABINET_THIRD_COAT_ITEM = "Cabinet painting — dark-to-light / third coat, per piece (labor)"
CABINET_THIRD_COAT_MIN_TOTAL = 100.0
CABINET_TWO_TONE_ITEM = "Cabinet painting — two-tone / island accent (labor)"
_CAB_INTERIORS = re.compile(
    # "interior doors" / "interior walls" / "inside the house" are not the cabinet interiors.
    r"\binteriors\b|\binterior\b(?!\s+(?:doors?|walls?|paint\w*|trim|ceilings?|rooms?|latex))|"
    r"\binsides?\b(?!\s+(?:the\s+)?(?:house|home|garage|rooms?))", re.I)
_CAB_THIRD_COAT = re.compile(r"\bdark[\s-]+to[\s-]+light\b|\b(?:third|3rd)\s+coat\b|\b(?:3|three)\s+coats\b", re.I)
_CAB_OWN_WORD = re.compile(r"\b(?:cabinets?|cabinetry|vanit(?:y|ies)|cupboards?|drawers?)\b", re.I)


def _cabinet_asks_third_coat(text: str) -> bool:
    """Third-coat / dark-to-light surcharge only when a cabinet clause asks for it, never drywall mud or wall paint."""
    from scope_flags import MUD_COATS

    cleaned = MUD_COATS.sub(" ", text or "")
    for sentence in re.split(r"[.;\n!?]", cleaned):
        if not _CAB_THIRD_COAT.search(sentence):
            continue
        if _CAB_NOT_CABINET.search(sentence) and not _CAB_OWN_WORD.search(sentence):
            continue
        for clause in re.split(r",|\band\b|&", sentence):
            if _CAB_THIRD_COAT.search(clause) and not _CAB_NOT_CABINET.search(clause):
                return True
    return False
_CAB_TWO_TONE = re.compile(
    r"\b(?:two|2)[\s-]?tone(?:\s+(?:the\s+)?island)?\b|\bisland\s+accent\b|\baccent\s+(?:colou?r\s+)?island\b|"
    # ET review of c69259b (2): "Paint the island a different color."
    r"\b(?:island|uppers?|lowers?)\b[^.;\n]{0,30}\b(?:different|another|accent|contrast\w*|second)\s+colou?r\b|"
    r"\b(?:different|another|accent|contrast\w*|second)\s+colou?r\b[^.;\n]{0,24}\b(?:island|uppers?|lowers?)\b", re.I)
# (11:09 PM ET): "Chief's extras numbers are good." Chief's extras-addendum.md is the source of truth.
# HARD SCOPE RULE: every extra fires only inside a cabinet-paint prompt, and only from a clause that is about the
# cabinets ("Strip wallpaper in the bedroom", "Glaze the windows", "Replace door trim", "Repair drywall" never add a
# cabinet line). A missing count or length is a HOLD, never a guess.
CABINET_BOOTH_ITEMS = {
    "piece": "Cabinet painting — off-site booth spray, per door, drawer front or end (labor)",
    "pantry": "Cabinet painting — off-site booth spray, per tall pantry door 60 in. or taller (labor)",
}
CABINET_PAINT_MIN_TOTAL["booth"] = 1000.0
CABINET_EXTRA_ITEMS = {
    "repair_door": "Cabinet heavy repair — door (labor)",
    "repair_drawer": "Cabinet heavy repair — drawer (labor)",
    "repair_box": "Cabinet heavy repair — structural or water-damaged box / frame (labor)",
    "grain_door": "Cabinet painting — oak / open-grain fill, per door or end (labor)",
    "grain_drawer": "Cabinet painting — oak / open-grain fill, per drawer front (labor)",
    "strip_door": "Cabinet painting — strip failed finish, per door or end (labor)",
    "strip_drawer": "Cabinet painting — strip failed finish, per drawer front (labor)",
    "laminate": "Cabinet painting — laminate / thermofoil extra prep, per piece (labor)",
    "trim": "Cabinet painting — crown, light rail and separate trim (labor)",
    "glaze": "Cabinet painting — glaze, per piece (labor)",
    "box": "Cabinet painting — interiors, per standard box (labor)",
    "box_big": "Cabinet painting — interiors, per corner / lazy-Sample / sink / extra-wide box (labor)",
}
CABINET_TRIM_MIN_TOTAL = 50.0
CABINET_EXTRA_HOLDS = {
    "repair": "cabinet heavy repairs: how many doors, drawers and boxes / frames? (no count stated)",
    "strip": "cabinet painting — strip failed finish: how many doors / ends and drawer fronts? (no count stated)",
    "trim": "cabinet painting — crown / light rail / trim: how many linear feet? (no length stated)",
}
_CAB_BOOTH = re.compile(r"\boff[\s-]?site\b|\bbooth\b|\bshop[\s-]+(?:spray\w*|cure\w*|finish\w*)\b|\bspray\w*\b[^.;\n]{0,40}?\b(?:in|at)\s+(?:the|a|our)\s+shop\b", re.I)
_CAB_SEG = re.compile(r"[.;\n!?,]|\s+(?:with|plus|also)\s+")
_CAB_PAINT_VERB = re.compile(r"\b(?:paint\w*|re-?paint\w*|refinish\w*|stain\w*|spray\w*)\b", re.I)
_CAB_EXTRA_KEYS = (
    ("repair", re.compile(r"\b(?:heavy|major|extensive|structural)\s+(?:\w+\s+)?repairs?\b|\brepair\w*\b|\bcracked\b|\bwarped\b|\bbroken\b|"
                          r"\bwater[\s-]?damaged?\b|\bstructural(?:ly)?\b", re.I)),
    ("grain", re.compile(r"\bgrain[\s-]?fill\w*\b|\bfill\w*\s+(?:the\s+)?(?:oak\s+|open\s+)?grain\b", re.I)),
    ("strip", re.compile(r"\bstrip(?:s|ped|ping)?\b|\bpeeling\b|\bfailed\s+finish\b|\bheat[\s-]?lifted\b|\bdelaminat\w+\b", re.I)),
    ("laminate", re.compile(r"\blaminate\b|\bthermofoil\b", re.I)),
    ("trim", re.compile(r"\bcrown(?:\s+mou?lding)?\b|\blight\s+rails?\b|\bcabinet\s+trim\b|\bseparate\s+trim\b|\bvalances?\b|"
                        r"\btoe\s*kicks?\b", re.I)),
    ("glaze", re.compile(r"\bglaz(?:e|es|ed|ing)\b", re.I)),
    ("interiors", _CAB_INTERIORS),
)
# A clause about something that is not the cabinets never carries a cabinet extra.
_CAB_NOT_CABINET = re.compile(
    r"\bwallpaper\b|\bwindows?\b|\bdrywall\b|\bsheetrock\b|\bplaster\b|\bdoor\s+(?:trim|casings?)\b|\bbaseboards?\b|"
    r"\bfloor\w*\b|\bdeck\w*\b|\btubs?\b|\bshowers?\b|\btile\w*\b|\bceilings?\b|\bwalls\b|\bwall\b(?!\s+cabinets?)|"
    r"\b(?:living|dining|family|bed)\s*rooms?\b|\bhall(?:way)?s?\b|\broof\w*\b|\bsiding\b|\bfurniture\b|\bstairs?\b|"
    r"\btoilets?\b|\bflanges?\b|\bpipes?\b|\bfence\w*\b|\bcounter\w*\b|\bbacksplash\w*\b|"
    r"\b(?:interior|entry|exterior|closet|bedroom|bathroom|passage|front|back|garage|storm|screen|patio|sliding|pocket|"
    r"pre-?hung)\s+doors?\b|\b(?:led|light|power|weather)[\s-]*strip\w*\b|\bstrip\s+lights?\b|\boutlets?\b|\bswitch\w*\b|"
    # Door hardware is never a cabinet extra ("Install 8 interior passage knobs").
    r"\b(?:passage|privacy|keyed|dummy)\b|\blevers?\b|\bdeadbolts?\b|\blocksets?\b|\bdoor\s*knobs?\b", re.I)
# Crown or trim that is installed or replaced is carpentry, not the painted cabinet-trim line.
_CAB_TRIM_INSTALL = re.compile(r"\b(?:install\w*|replac\w*|hang\w*|remov\w*)\b", re.I)
_CAB_PEELING = re.compile(r"\bpeeling\b|\bheat[\s-]?lifted\b|\bdelaminat\w+\b|\blifting\b", re.I)
_CAB_ALL = re.compile(r"\b(?:all|every|each|whole|entire|everything)\b|\b(?:cabinets|cabinetry)\b", re.I)
_CAB_REPAIR_PART = re.compile(
    r"\b(\d+|an?|one)\s+(?:[a-z][\w-]*\s+){0,3}?"
    r"(doors?|drawers?(?:\s+fronts?)?|box(?:es)?|(?:face\s+)?frames?|cabinets?(?!\s+(?:doors?|drawers?))|carcass(?:es)?|"
    r"sink\s+bases?)\b", re.I)
_CAB_REPAIR_SINGLE = re.compile(
    r"\b(door|drawer(?:\s+front)?|box|(?:face\s+)?frame|cabinet|carcass|sink\s+base)\b(?!\s*s\b)(?!\s+(?:doors|drawers))", re.I)
_CAB_LF = re.compile(r"\b(\d+(?:\.\d+)?)\s*(?:lf\b|lin(?:ear|eal)?\.?\s*(?:ft|feet|foot)\b|ft\b|feet\b|foot\b|')", re.I)
_CAB_BOX_BIG = re.compile(
    r"\b(\d+)\s+(?:corner|lazy[\s-]?Sample|sink|extra[\s-]?wide)s?(?:\s+base)?(?:\s+(?:box(?:es)?|cabinets?|cabs?|bases?))?\b", re.I)
_CAB_BOX = re.compile(
    r"\b(\d+)\s+(?:(?:standard|regular|glass[\s-]?(?:door|front)|open|upper|wall|base)\s+)*(?:box(?:es)?|cabinets?|cabs?)\b", re.I)


_CAB_PANTRY_INCLUDED = re.compile(
    r"\b(?:includ\w+|of\s+(?:them|those|which)|\(|counting)\s*(?:the\s+)?(\d+)\s+(?:(?:are|is)\s+)?(?:tall\s+)?(?:pantry|utility|tall)\b|"
    r"\b(\d+)\s+of\s+(?:them|those|which)\s+(?:are\s+)?(?:tall\s+)?(?:pantry|utility|tall)\b", re.I)


def _cab_units_in(text: str) -> dict:
    cleaned = strip_size_pairs(text)
    out = {"door": _cab_sum(_CAB_DOORS, cleaned), "pantry": _cab_sum(_CAB_PANTRY, cleaned),
           "drawer": _cab_sum(_CAB_DRAWERS, cleaned), "end": _cab_sum(_CAB_ENDS, cleaned)}
    # "20 cabinet doors including 2 tall pantry doors": the pantry doors are inside the 20.
    inside = _cab_sum(_CAB_PANTRY_INCLUDED, cleaned)
    if inside and inside <= out["door"]:
        out["door"] -= inside
        out["pantry"] = max(out["pantry"], inside)
    return out


def _cabinet_read(job: str) -> Optional[dict]:
    """The cabinet-paint job as typed: {"units": painted counts, "extras": {key: [clause text,...]}}. None when
 cabinet painting is not named. A clause that carries an extra ("strip 3 doors", "2 doors need heavy repair") keeps
 its own counts out of the painted counts, unless that would leave nothing painted (then the counts are shared:
 "Paint and glaze 22 doors")."""
    if not cabinet_paint_named(job):
        return None
    text = raw_job_text(job or "")
    extras: dict = {}
    spans = []
    clauses = []
    at = 0
    for piece in _CAB_SEG.split(text) + [None]:
        if piece is None:
            break
        start = text.find(piece, at) if piece else at
        at = start + len(piece)
        if not piece.strip() or _CAB_NOT_CABINET.search(piece):
            continue
        for key, pat in _CAB_EXTRA_KEYS:
            m = pat.search(piece)
            if not m or (key == "trim" and _CAB_TRIM_INSTALL.search(piece)):
                continue
            # "Paint 22 doors and strip 3 doors": the extra's own words start at its keyword. "2 doors need heavy
            # repair": no paint verb before it, so the whole clause is the extra's.
            # ET review of c69259b..a00de46 (1): "Paint 20 lf of cabinet crown" is all the crown's (its length sits
            # before the keyword); the clause splits only when painted pieces are counted before the keyword.
            head = piece[:m.start()]
            own = piece[m.start():] if (_CAB_PAINT_VERB.search(head) and sum(_cab_units_in(head).values())) else piece
            extras.setdefault(key, []).append(own)
            clauses.append((start + (len(piece) - len(own)), start + len(piece)))
            if key != "laminate":           # the material describes every painted piece: it never owns a count
                spans.append((start + (len(piece) - len(own)), start + len(piece)))
    masked = text
    for a, b in spans:
        masked = masked[:a] + " " * (b - a) + masked[b:]
    full, units = _cab_units_in(text), _cab_units_in(masked)
    shared = not sum(units.values()) and bool(sum(full.values()))
    blank = text
    for a, b in clauses:
        blank = blank[:a] + " " * (b - a) + blank[b:]
    return {"units": full if shared else units, "extras": extras, "shared": shared, "masked": blank}


def without_cabinet_paint_counts(job: str) -> str:
    """The job with a cabinet-paint job's counted pieces ("22 cabinet doors", "8 drawer fronts") blanked."""
    if not cabinet_paint_named(job):
        return job
    out = job or ""
    for pat in (_CAB_DOORS, _CAB_PANTRY, _CAB_DRAWERS, _CAB_ENDS):
        out = pat.sub(" ", out)
    return out


def without_cabinet_paint_scope(job: str) -> str:
    """ the typed job with its cabinet painting taken out (the painting words, the counted
 pieces and the extras clauses). Shop reads this, so cabinet paint lines or their HOLD never pull in the wall-paint
 material pack or cabinet-install parts; the rest of the job keeps its own Shop. Materials for cabinet painting are
 inside the unit prices (pricing-system.md §4)."""
    read = _cabinet_read(job)
    if read is None:
        return job
    # "Paint 22 cabinet doors": the part word goes with the painting ("doors" left alone would read as door paint).
    out = re.sub("(?:" + _CABINET_FINISH_WORK.pattern + r")(?:\s+(?:doors?|drawer\s+fronts?|drawers?|fronts?|faces?)\b)?",
                 " ", read["masked"], flags=re.I)
    out = _mask_cabinet_finish_work(out)
    for pat in (_CAB_DOORS, _CAB_PANTRY, _CAB_DRAWERS, _CAB_ENDS, _CAB_TWO_TONE, _CAB_THIRD_COAT, _CAB_BOOTH):
        out = pat.sub(" ", out)
    out = _without_cabinet_hardware(job, out)
    # ET review of c69259b..a00de46 (a): a sentence left with only a paint verb and filler ("Paint ", "Paint the.")
    # was cabinet painting: it shops nothing.
    return "".join(
        " " * len(seg) if not re.sub(_CAB_SHOP_FILLER, " ", seg).strip(" .,;:!?\n\t-") else seg
        for seg in re.split(r"(?<=[.;\n!?])", out))


_CAB_SHOP_FILLER = re.compile(
    r"(?i)\b(?:paint\w*|re-?paint\w*|refinish\w*|stain\w*|spray\w*|prime\w*|the|a|an|and|&|of|with|too|also|all|"
    r"both|plus|them|it|those|these|please|then|lf|ft|feet|foot|linear|cabinets?|cabinetry|kitchen|island|uppers?|"
    r"lowers?|interiors?|insides?|crown|molding|moulding|light|rail|trim|inside|of|different|another|colou?r|in|on)\b")
_CAB_HARDWARE_SHOP = re.compile(
    r"(?i)\b(?:replac\w*|install\w*|new|put\s+on|add\w*|swap\w*|change\w*)?\s*(?:\d+\s+)?(?:new\s+)?(?:cabinet\s+)?"
    r"(?:knobs?|pulls?|handles?|hinges?|hardware)(?:\s+and\s+(?:\d+\s+)?(?:knobs?|pulls?|handles?|hinges?))?\b")


def _without_cabinet_hardware(job: str, text: str) -> str:
    """ET review (b): cabinet knobs / pulls / hinges billed as cabinet hardware are customer-supplied (no SKU): the
 Shop never reads them as door knobs."""
    if cabinet_hardware_count(job) is None and not cabinet_hardware_in_paint_price(job):
        return text
    # A door-knob sentence ("Install 8 interior passage knobs") keeps its knobs.
    return "".join(seg if _DOOR_KNOB_WORDS.search(seg) else _CAB_HARDWARE_SHOP.sub(" ", seg)
                   for seg in re.split(r"(?<=[.;\n!?])", text))


_DOOR_KNOB_WORDS = re.compile(
    r"(?i)\b(?:interior|passage|privacy|entry|exterior|front|back|closet|bedroom|bathroom|hall|keyed|dummy|lever|"
    r"deadbolt|lockset|door\s+knobs?|doorknobs?)\b")


_VANITY_NEW = re.compile(
    r"\b(?:install\w*|replac\w*|new|swap\w*|set|supply|remov\w*|demo\w*)\s+(?:(?:the|a|an|one|\d+|new|old|existing|bathroom|bath|single|double|"
    r"\d+[\s-]*(?:in|inch|\")\.?)\s+)*vanit(?:y|ies)\b(?!\s+(?:doors?|drawers?|hardware|pulls?|knobs?))", re.I)


def cabinet_paint_is_the_only_cabinet_work(job: str) -> bool:
    """A cabinet-paint job whose only cabinet words are the painting, its counted pieces and its extras ("interiors
 of 3 boxes", "paint and glaze 22 cabinet doors", "island accent"): never the hang-and-set package."""
    read = _cabinet_read(job)
    if read is None:
        return False
    typed = raw_job_text(job or "")
    left = _mask_cabinet_finish_work(read["masked"])
    for pat in (_CAB_DOORS, _CAB_PANTRY, _CAB_DRAWERS, _CAB_ENDS, _CAB_TWO_TONE):
        left = pat.sub(" ", left)
    # An island / uppers / lowers named in a clause with no install work is where the paint goes, not new boxes.
    left = "".join(
        seg if re.search(r"(?i)\b(?:install\w*|new|build\w*|add\w*|hang\w*|set|replac\w*)\b", seg)
        else re.sub(r"(?i)\b(?:uppers?|lowers?|island)\b", " ", seg)
        for seg in re.split(r"(?<=[.;\n!?])", left))
    return not (_KITCHEN_CABINETS_NAMED.search(left) or _island_asks_install(left) or cabinet_install_by_pronoun(typed))


def cabinet_extras(job: str) -> tuple[list, list]:
    """([(item key, quantity)], [hold key]) for the addendum's extras named in a cabinet-paint job."""
    read = _cabinet_read(job)
    if read is None:
        return [], []
    units, extras, shared = read["units"], read["extras"], read["shared"]
    priced: list = []
    holds: list = []

    def own_units(key: str) -> Optional[dict]:
        if shared:
            return None
        got = _cab_units_in(" . ".join(extras[key]))
        return got if sum(got.values()) else None

    def door_drawer(u: dict) -> tuple[float, float]:
        return (float(u["door"] + u["end"]) + CABINET_PANTRY_UNITS * u["pantry"], float(u["drawer"]))

    if "repair" in extras:
        n = {"door": 0, "drawer": 0, "box": 0}
        blob = " . ".join(extras["repair"])
        for m in _CAB_REPAIR_PART.finditer(blob):
            qty = int(m.group(1)) if m.group(1).isdigit() else 1
            word = m.group(2).lower()
            n["door" if word.startswith("door") else "drawer" if word.startswith("drawer") else "box"] += qty
        if not sum(n.values()):
            # ET review (2): "Water damaged sink base." names one part with no number: 1 of it. A plural part with
            # no count ("Heavy repairs on doors") stays the count HOLD.
            single = _CAB_REPAIR_SINGLE.search(blob)
            if single:
                word = single.group(1).lower()
                n["door" if word.startswith("door") else "drawer" if word.startswith("drawer") else "box"] = 1
        if sum(n.values()):
            priced += [(f"repair_{k}", float(v)) for k, v in n.items() if v]
        elif re.search(r"(?i)\b(?:heavy|major|extensive|structural)\s+(?:\w+\s+)?repairs?\b|"
                       r"\b(?:doors?|drawers?|box(?:es)?|frames?|cabinets?|sink\s+bases?)\b", blob):
            holds.append("repair")              # "cracked" / "broken" with no cabinet part named is not this line
    peeling = any(_CAB_PEELING.search(t) for t in extras.get("strip", []) + extras.get("laminate", []))
    if "strip" in extras:
        u = own_units("strip")
        if u is None and any(_CAB_ALL.search(t) for t in extras["strip"]) and sum(units.values()):
            u = units
        if u is not None:
            d, w = door_drawer(u)
            priced += [(k, q) for k, q in (("strip_door", d), ("strip_drawer", w)) if q]
        elif not (any(_CAB_ALL.search(t) for t in extras["strip"]) and not sum(units.values())):
            holds.append("strip")               # "strip all" with no painted count: the paint-count HOLD asks for it
    if "grain" in extras:
        d, w = door_drawer(own_units("grain") or units)
        priced += [(k, q) for k, q in (("grain_door", d), ("grain_drawer", w)) if q]
    if "laminate" in extras and not peeling:
        # Peeling or heat-lifted film is never this line: it is stripped (the strip rate) or replaced.
        n = cabinet_billed_pieces(units)
        if n:
            priced.append(("laminate", n))
    if "glaze" in extras:
        n = cabinet_billed_pieces(own_units("glaze") or units)
        if n:
            priced.append(("glaze", n))
    if "trim" in extras:
        lf = sum(float(m.group(1)) for t in extras["trim"] for m in _CAB_LF.finditer(t))
        if lf:
            priced.append(("trim", lf))
        else:
            holds.append("trim")
    if "interiors" in extras:
        blob = " . ".join(extras["interiors"])
        big = _cab_sum(_CAB_BOX_BIG, blob)
        std = _cab_sum(_CAB_BOX, _CAB_BOX_BIG.sub(" ", blob))
        priced += [(k, float(q)) for k, q in (("box", std), ("box_big", big)) if q]
    return priced, holds


def cabinet_extra_holds(job: str) -> list[str]:
    return [CABINET_EXTRA_HOLDS[k] for k in cabinet_extras(job)[1]]


def _cab_sum(pat: "re.Pattern", text: str) -> int:
    return sum(int(next(g for g in m.groups() if g)) for m in pat.finditer(text))


def cabinet_paint_units(job: str) -> Optional[dict]:
    """Stated cabinet-painting counts by unit: door, pantry (tall pantry / utility doors), drawer, end. None when
 cabinet painting is not named."""
    read = _cabinet_read(job)
    return None if read is None else read["units"]


def cabinet_paint_counts(job: str) -> Optional[tuple[int, int]]:
    """(doors, drawer fronts) stated for cabinet painting; None when cabinet painting is not named."""
    units = cabinet_paint_units(job)
    return None if units is None else (units["door"], units["drawer"])


def cabinet_billed_pieces(units: Optional[dict]) -> float:
    """Billed pieces for the per-piece add-ons: doors, drawer fronts and ends at 1, a tall pantry door at 1.5."""
    u = units or {}
    return float(u.get("door", 0) + u.get("drawer", 0) + u.get("end", 0)) + CABINET_PANTRY_UNITS * u.get("pantry", 0)


def cabinet_paint_unit_holds(job: str) -> list[str]:
    """Count units named with no count: "exposed ends" / "tall pantry doors"."""
    units = cabinet_paint_units(job)
    if units is None:
        return []
    text = raw_job_text(job or "")
    out = []
    if not units["end"] and _CAB_ENDS_NAMED.search(text):
        out.append("end")
    if not units["pantry"] and _CAB_PANTRY_NAMED.search(text):
        out.append("pantry")
    return out


# pricing-system.md §1 / §7: the same hardware going back in the same holes is in the paint price.
_CAB_HW_WORD = r"(?:cabinet\s+)?(?:hardware|pulls?|knobs?|handles?|hinges?)"
_CAB_SAME_HARDWARE = re.compile(
    rf"\b(?:re-?install\w*|put(?:ting)?\s+back|re-?us\w*|re-?attach\w*|remov\w*\s+and\s+re-?install\w*)\s+"
    rf"(?:the\s+|all\s+(?:the\s+)?|\d+\s+)*(?:(?:same|existing|old|original)\s+)*{_CAB_HW_WORD}\b|"
    rf"\b(?:same|existing|old|original)\s+{_CAB_HW_WORD}\b[^.;\n]{{0,30}}\b(?:back|re-?install\w*|re-?us\w*|stays?)\b", re.I)


_CAB_HARDWARE_REMOVED = re.compile(
    rf"\b(?:remov\w*|tak\w+\s+off|pull\w*\s+off)\s+(?:(?:and|&|then)\s+(?:re-?install\w*|replac\w*|re-?us\w*)\s+)?"
    rf"(?:(?:the|all|old|existing|same|original|\d+)\s+)*{_CAB_HW_WORD}\b", re.I)


def cabinet_hardware_in_paint_price(job: str) -> bool:
    text = raw_job_text(job or "")
    return bool(cabinet_paint_named(job) and _CAB_SAME_HARDWARE.search(text)
                and not re.search(rf"(?i)\bnew\s+(?:holes?|layout|{_CAB_HW_WORD})\b|\bdrill\w*\b", text))


def cabinet_hardware_count(job: str) -> Optional[int]:
    """Cabinet hardware pieces stated; None when cabinet hardware is not named (or it is the same hardware going back
 in the same holes on a cabinet-paint job: that is in the paint price)."""
    if not cabinet_hardware_named(job) or cabinet_hardware_in_paint_price(job):
        return None
    return sum(int(m.group(1)) for m in _CAB_PIECES.finditer(raw_job_text(job or "")))


def cabinet_hardware_holes(job: str) -> tuple[str, bool]:
    """("fill" | "new" | "reuse", stated)."""
    text = raw_job_text(job or "")
    if re.search(r"(?i)\bfill(?:s|ed|ing)?\b[^.;\n]{0,24}\bholes?\b|\bholes?\s+(?:are\s+|get\s+)?filled\b|\bpatch\w*\s+(?:the\s+)?(?:old\s+)?holes?\b", text):
        return "fill", True
    if re.search(r"(?i)\bnew\s+holes?\b|\bdrill\w*\b", text):
        return "new", True
    stated = bool(re.search(r"(?i)\b(?:re-?us\w*|same|existing)\b[^.;\n]{0,16}\bholes?\b", text))
    return "reuse", stated


_CAB_NOT_SPRAY = re.compile(
    r"\bfoam\w*\b|\binsulat\w*\b|\bjoists?\b|\battic\b|\bcrawl\s*space\b|\btextur\w*\b|\bpopcorn\b|\bknock[\s-]?down\b|"
    r"\bceilings?\b|\bwalls\b|\bwall\b(?!\s+cabinets?)|\bdeck\w*\b|\bfence\w*\b|\bsiding\b|\bexterior\b|\bstucco\b|"
    r"\bpests?\b|\bbugs?\b|\bweeds?\b|\bfaucets?\b|\bsinks?\b|\bhose\b|\bmold\b|\bprimer\s+on\b", re.I)


def cabinet_paint_finish(job: str) -> str:
    """"booth" (off-site / shop-booth spray: its own tier, never stacked on the on-site spray rate) or "spray" only
 when the job says so; brush-and-roll otherwise."""
    text = raw_job_text(job or "")
    if _CAB_BOOTH.search(text):
        return "booth"
    # ET review of c69259b (6): "Spray foam the rim joist. Paint 12 cabinet doors" is brush. Spray counts only in a
    # sentence that is not about something else.
    for sentence in re.split(r"[.;\n!?]", text):
        if re.search(r"(?i)\bspray(?:s|ed|ing)?\b(?!\s*-?\s*(?:foam|insulat\w*|textur\w*))", sentence) and not _CAB_NOT_SPRAY.search(sentence):
            return "spray"
    return "brush"


def _is_cabinet_line_row(row: dict) -> bool:
    return _desc_l(row) in ({v.lower() for v in CABINET_PAINT_ITEMS.values()}
                            | {v.lower() for v in CABINET_HARDWARE_ITEMS.values()}
                            | {v.lower() for v in CABINET_BOOTH_ITEMS.values()}
                            | {v.lower() for v in CABINET_EXTRA_ITEMS.values()}
                            | {CABINET_INTERIORS_ITEM.lower(), CABINET_THIRD_COAT_ITEM.lower(), CABINET_MINIMUM_ITEM.lower(),
                               CABINET_TWO_TONE_ITEM.lower()})


def apply_cabinet_lines(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """Cabinet painting (per door / per drawer front, brush-and-roll or spray, with its minimum) and cabinet hardware
 (per piece by hole situation; hardware-only estimate at least $N) at the stated counts. Never the hang-and-set
 package or a door-knob line for them."""
    units = cabinet_paint_units(job)
    paint = None if units is None else (units["door"] + units["pantry"], units["drawer"] + units["end"])
    pieces = cabinet_hardware_count(job)
    if paint is None and pieces is None:
        return items
    out = [r for r in (items or []) if not _is_cabinet_line_row(r)]
    if not _job_names_kitchen_cabinets(job) or cabinet_paint_is_the_only_cabinet_work(job):
        out = [r for r in out if not _is_hang_and_set_row(r) and "extra boxes over 18" not in _desc_l(r)
               and "cabinet crown and light rail" not in _desc_l(r)]
    if (_CAB_HARDWARE_REMOVED.search(raw_job_text(job or "")) and not removes_cabinets_for_good(job)
            and not _is_gut_job(job)):
        # "Remove and reinstall the hardware" / "Remove the old pulls" takes hardware off, not cabinets: no cabinet demo.
        out = [r for r in out if "demo — cabinets only" not in _desc_l(r)]
    if pieces is not None:
        out = [r for r in out if "door knob/lever" not in _desc_l(r)]
    if units is not None and not _VANITY_NEW.search(raw_job_text(job or "")):
        # "Paint 4 vanity doors" paints a vanity; it does not install 4 vanities.
        out = [r for r in out if not re.match(r"install (?:single|double) vanity", _desc_l(r))]
    # (ET review of fac9370): every room word the door-paint count reads (rule_engine._paint_door_counts)
    # keeps its doors ("Paint 2 basement doors" beside cabinet painting).
    if paint and paint[0] and not re.search(
            r"(?i)\b(?:interior|bedroom|bathroom|bath|closet|entry|exterior|prehung|pre-hung|passage|hall|hallway|linen|laundry|basement)\s+doors?\b", raw_job_text(job or "")):
        # The counted doors are cabinet / vanity doors: never the interior-door paint line, and no paint-supplies
        # line with no wall or ceiling paint beside it.
        out = [r for r in out if not _desc_l(r).startswith("paint interior door")]
        if not any(re.search(r"paint interior walls|paint ceiling|paint trim", _desc_l(r)) for r in out):
            out = [r for r in out if not _desc_l(r).startswith("paint & supplies")]
    if units is not None:
        finish = cabinet_paint_finish(job)
        rows = []
        if finish == "booth":
            # extras-addendum.md §5: one per-piece rate for doors, drawer fronts and ends; pantry doors at 1.5.
            for kind, n in (("piece", units["door"] + units["drawer"] + units["end"]), ("pantry", units["pantry"])):
                card = _card_find_exact(rc, CABINET_BOOTH_ITEMS[kind])
                if card and n:
                    rows.append(_line(card, float(n)))
        else:
            for kind in ("door", "pantry", "drawer", "end"):
                n = units[kind]
                card = _card_find_exact(rc, CABINET_PAINT_ITEMS[(finish, kind)])
                if card and n:
                    rows.append(_line(card, float(n)))
        minimum = CABINET_PAINT_MIN_TOTAL[finish]
        subtotal = round(sum(float(r["total"]) for r in rows), 2)
        if rows and subtotal < minimum:
            # ET review of c69259b (a): the minimum is its own line, so each paint line still reads qty x rate.
            label = {"spray": "Spray", "booth": "Off-site booth spray"}.get(finish, "Brush-and-roll")
            lift = round(minimum - subtotal, 2)
            rows.append({"description": CABINET_MINIMUM_ITEM, "quantity": 1.0, "unit": "each", "unit_price": lift,
                         "total": lift, "min_total_applied": minimum,
                         "notes": f"{label} cabinet painting minimum ${minimum:,.0f}: the pieces total ${subtotal:,.2f}."})
        text = raw_job_text(job or "")
        extra_rows = []
        for key, qty in cabinet_extras(job)[0]:
            card = _card_find_exact(rc, CABINET_EXTRA_ITEMS[key])
            if not card:
                continue
            extra = _line(card, qty)
            if key == "trim" and float(extra["total"]) < CABINET_TRIM_MIN_TOTAL:
                extra["total"] = CABINET_TRIM_MIN_TOTAL
                extra["min_total_applied"] = CABINET_TRIM_MIN_TOTAL
                extra["notes"] = "Cabinet trim minimum $150."
            extra_rows.append(extra)
        per_box = any(_desc_l(r).startswith("cabinet painting — interiors, per") for r in extra_rows)
        # All the interiors are 25% of the base paint total; only a few boxes are the per-box lines. Never both.
        if rows and "interiors" in (_cabinet_read(job) or {}).get("extras", {}) and not per_box:
            amount = round(subtotal * CABINET_INTERIORS_RATE, 2)        # of the base total, before the minimum bump
            rows.append({"description": CABINET_INTERIORS_ITEM, "quantity": 1.0, "unit": "each",
                         "unit_price": amount, "total": amount,
                         "notes": f"25% of the base cabinet paint total (${subtotal:,.2f})."})
        if rows and _cabinet_asks_third_coat(text):
            card = _card_find_exact(rc, CABINET_THIRD_COAT_ITEM)
            if card:
                extra = _line(card, cabinet_billed_pieces(units))
                if float(extra["total"]) < CABINET_THIRD_COAT_MIN_TOTAL:
                    extra["total"] = CABINET_THIRD_COAT_MIN_TOTAL
                    extra["min_total_applied"] = CABINET_THIRD_COAT_MIN_TOTAL
                    extra["notes"] = "Dark-to-light / third coat minimum $350."
                rows.append(extra)
        if rows and _CAB_TWO_TONE.search(text):
            card = _card_find_exact(rc, CABINET_TWO_TONE_ITEM)
            if card:
                rows.append(_line(card, 1.0))
        rows.extend(extra_rows)
        out.extend(rows)
    if pieces:
        kind, stated = cabinet_hardware_holes(job)
        # pricing-system.md §7: on a cabinet-paint job the old holes are filled in the paint prep (in the paint
        # price), so a new layout is the $N new-holes rate; $N is fill and touch-up with no painting.
        filled_in_paint = kind == "fill" and paint is not None
        card = _card_find_exact(rc, CABINET_HARDWARE_ITEMS["new" if filled_in_paint else kind])
        if card:
            row = _line(card, float(pieces))
            if filled_in_paint:
                row["notes"] = CABINET_HARDWARE_PAINT_FILL_NOTE
            elif not stated:
                row["notes"] = CABINET_HARDWARE_HOLES_NOTE
            others = [r for r in out if _is_other_labor_row(r)]
            # The $N minimum is the stand-alone hardware trip: never on a cabinet-paint job.
            if not others and paint is None and float(row["total"]) < CABINET_HARDWARE_MIN_TOTAL:
                row["total"] = CABINET_HARDWARE_MIN_TOTAL
                row["min_total_applied"] = CABINET_HARDWARE_MIN_TOTAL
                row["notes"] = (str(row.get("notes") or "") + " Hardware-only minimum $175.").strip()
            out.append(row)
    return out


# ET review of 037e4b0 (1): "Remove the cabinets and install new ones" / "... put in new ones" / "... replace them"
# names a cabinet install (Ed 11:56 PM): the package goes on.
_CABINET_INSTALL_PRONOUN = re.compile(
    # ET follow-up: "Remove the cabinets. Install new ones." -- the next sentence counts.
    # ET review of e32f6c8: only after cabinets are removed or replaced ("Keep the cabinets. Install new ones." and
    # "Paint the cabinets. Install new ones in the bath." add nothing), over at most one sentence break, and never
    # over another noun.
    rf"\b(?:remov\w*|demo\w*|tear\w*\s+out|rip\w*\s+out|take\s+out|pull\w*\s+out|replac\w*)\s+{_CAB_OBJ}{_CAB_NEAR}"
    r"\b(?:install\w*|put(?:ting)?\s+in|hang\w*|set|add\w*|get|order\w*)\s+(?:(?:the|some|all|brand)\s+)*new\s+ones\b|"
    rf"\b(?:remov\w*|demo\w*|tear\w*\s+out|rip\w*\s+out|take\s+out|pull\w*\s+out)\s+{_CAB_OBJ}{_CAB_NEAR}"
    r"\breplac\w*\s+(?:them|those|it)\b|"
    r"\breplac\w*\s+(?:them|those)\s+with\s+new\s+ones\b", re.I)
# ET review of 037e4b0 (2): replacing cabinet doors / drawer fronts is not a cabinet install.
CABINET_PART_WORK = re.compile(
    r"\b(?:\d+\s+|the\s+|all\s+(?:the\s+)?|some\s+)*(?:new\s+)?(?:kitchen\s+|vanity\s+)?cabinet\s+"
    r"(?:doors?|drawer\s+(?:fronts?|faces?|boxes|slides?)|drawers?|fronts?|faces?|shel(?:f|ves)|hinges?|"
    # ET review of 61262e6 (3): locks, latches, catches, slides and bumpers are parts too, never cabinets named.
    r"locks?|latch(?:es)?|catch(?:es)?|slides?|bumpers?)\b", re.I)
_CABINET_DOOR_PART = r"cabinet\s+(?:doors?|drawer\s+fronts?|drawer\s+faces?|fronts?|faces?)\b(?!\s+bumpers?\b)"
_CABINET_PART_REPLACE = re.compile(
    # ET review of 61262e6 (1): "Hang / Set 16 cabinet doors" is the doors HOLD too.
    r"\b(?:replac\w*|new|install\w*|swap\w*|order\w*|hang\w*|set|mount\w*|put\s+on)\s+(?:(?:the|all|some|our|old|\d+)\s+)*"
    r"(?:new\s+)?(?:kitchen\s+|vanity\s+)?" + _CABINET_DOOR_PART + r"|"
    # ET review of 61262e6 (2): doors named after other work in the list ("Install 20 cabinet pulls and 16 cabinet doors").
    r"\b(?:replac\w*|install\w*|swap\w*|order\w*|hang\w*|set|mount\w*|put\s+on)\b[^.;\n]{0,60}?(?:\band|,|&|\bplus)\s+"
    r"(?:(?:the|all|some|our|old|\d+)\s+)*(?:new\s+)?(?:kitchen\s+|vanity\s+)?" + _CABINET_DOOR_PART, re.I)


def cabinet_install_by_pronoun(job: str) -> bool:
    return bool(_CABINET_INSTALL_PRONOUN.search(raw_job_text(job or "")) or _CABINET_INSTALL_PRONOUN.search(job or ""))


# Ed 9:06 PM ET Nov 23: "Install 6 cabinet shelves" is a shelves HOLD (how many, what size), never the package or a
# blank board.
_CABINET_SHELF_WORK = re.compile(
    r"\b(?:install\w*|replac\w*|new|add\w*|put\s+in|swap\w*|order\w*)\s+(?:(?:the|all|some|our|old|a|an|\d+)\s+)*"
    r"(?:new\s+)?(?:kitchen\s+|vanity\s+|pantry\s+|upper\s+|lower\s+|base\s+|wall\s+)?cabinet\s+shel(?:f|ves)\b|"
    # "Add 6 shelves to the cabinets" (ET review of 61262e6)
    r"\b(?:install\w*|replac\w*|add\w*|put\s+in|new)\b[^.;\n]{0,30}?\bshel(?:f|ves)\s+(?:on|onto|to|for|in|inside)\s+"
    r"(?:(?:the|our|all|existing|old|kitchen|bathroom|bath|upper|lower|base|wall|pantry)\s+)*(?:cabinets?|cabinetry)\b|"
    # a list item after an install: "Install 12 cabinets and 6 cabinet shelves"
    r"\b(?:install\w*|replac\w*|add\w*|put\s+in)\b[^.;\n]{0,60}?(?:\band|,|&|\bplus)\s+(?:\d+\s+)?(?:new\s+)?cabinet\s+shel(?:f|ves)\b",
    re.I)


def cabinet_shelf_work(job: str) -> bool:
    """New / replacement cabinet shelves named."""
    return bool(_CABINET_SHELF_WORK.search(raw_job_text(job or "")) or _CABINET_SHELF_WORK.search(job or ""))


# ET review of 61262e6 (small): cabinet locks, latches / catches, drawer slides and bumpers have no card line. Each named
# part is its own $N HOLD until Ed sets a price.
_CABINET_SMALL_PARTS = (
    ("locks", r"locks?"),
    ("latches / catches", r"latch(?:es)?|catch(?:es)?"),
    ("drawer slides", r"(?:drawer\s+)?slides?"),
    ("bumpers", r"(?:door\s+|drawer\s+)?bumpers?"),
)


def cabinet_small_parts(job: str) -> list:
    """The cabinet small parts named ("Install 4 cabinet locks", "10 cabinet drawer slides"), in the order above."""
    text = raw_job_text(job or "") + "\n" + (job or "")
    out = []
    for label, pat in _CABINET_SMALL_PARTS:
        if re.search(r"(?i)\bcabinets?\s+(?:" + pat + r")\b|\b(?:" + pat + r")\s+(?:on|onto|to|for|in|inside)\s+"
                     r"(?:(?:the|our|all|existing|old|kitchen|bathroom|bath|upper|lower|base|wall)\s+)*cabinet", text):
            out.append(label)
    return out


def cabinet_part_replacement(job: str) -> bool:
    """New / replacement cabinet doors or drawer fronts named (not painting them)."""
    if cabinet_paint_named(job):
        return False
    return bool(_CABINET_PART_REPLACE.search(raw_job_text(job or "")) or _CABINET_PART_REPLACE.search(job or ""))


# ET review of 070ecdb (D): cabinets that are only painted beside other paint, or that stay, are not cabinets named.
_CABINETS_ALREADY_IN = (
    r"\b(?:just\s+|recently\s+|already\s+|last\s+year\s+)*(?:got|gotten|has|have|had|received|put\s+in|installed)\s+"
    r"(?:all\s+|some\s+)?(?:brand[\s-]+)?new\s+(?:kitchen\s+)?(?:cabinets?|cabinetry)\b|"
    r"\b(?:the\s+)?(?:kitchen\s+)?(?:cabinets?|cabinetry)\s+(?:are|is|were|was)\s+(?:already\s+|just\s+)?"
    r"(?:new|installed|in|done)\b")
_CABINET_KEPT = re.compile(
    # (11:56 PM ET): cabinets already in ("The kitchen just got new cabinets.") are not the scope.
    rf"{_CABINETS_ALREADY_IN}|"
    r"\b(?:kitchen\s+|existing\s+)*(?:cabinets?|cabinetry)\s+(?:are\s+|is\s+|will\s+(?:be\s+)?|to\s+)?(?:stay\w*|remain\w*|kept|left)\b|"
    r"\b(?:keep\w*|leav\w*|sav\w*|protect\w*|work\w*\s+around)\s+(?:the\s+|all\s+(?:the\s+)?|existing\s+)*(?:kitchen\s+)?"
    r"(?:cabinets?|cabinetry)\b",
    re.I,
)


def _mask_cabinet_finish_work(text: str) -> str:
    out = _CABINET_FINISH_WORK.sub(" ", text or "")
    out = CABINET_PART_WORK.sub(" ", out)
    out = _CABINET_KEPT.sub(" ", out)
    # "Paint the kitchen 12x12 and the cabinets": the cabinets are painted, not hung.
    return re.sub(
        r"(?i)(\b(?:paint\w*|re-?paint\w*|refinish\w*|stain\w*)\b[^.;!?\n]{0,50}?)\b(?:and|&|plus)\s+(?:the\s+|all\s+(?:the\s+)?)?"
        r"(?:kitchen\s+|bathroom\s+|bath\s+)?(?:cabinets?|cabinetry)\b", r"\1 ", out)


def _apply_full_home_kitchen_guards(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """Full home only: package-first kitchen; strip invent; no qty-1 each/lf without size."""
    if not rc or str(rc.get("profile") or "") != "full_home":
        return items
    items = list(items or [])
    # (7:21 PM ET): "Demo the kitchen to studs" is a kitchen gut: the gut demo plus the package.
    # Ed 8:48 PM: "Gut the kitchen." alone keeps the package too, same as "Kitchen gut" (gut / remodel keeps it).
    if not _job_asks_kitchen_cabinets(job) and not _kitchen_gut_typed(raw_job_text(job or "")):
        # Keep kitchen gut demo only if explicitly scoped
        keep_demo = bool(re.search(r"kitchen\s+gut|gut\s+(?:the\s+)?kitchen", job or "", re.I))
        out = []
        for r in items:
            if _is_kitchen_labor_row(r):
                desc = str(r.get("description") or "").lower()
                if keep_demo and "kitchen gut demo" in desc:
                    out.append(r)
                elif desc.startswith("install countertop") and _countertop_install_lf(job) > 0:
                    out.append(r)                     #: the per-lf countertop line bills on Full home
                continue
            # also drop weak partition/soffit invents on non-kitchen jobs
            if _is_weak_kitchen_qty_row(r):
                continue
            if re.search(r"frame interior partition|frame and finish soffit", str(r.get("description") or ""), re.I):
                try:
                    if float(r.get("quantity") or 0) <= 1.5:
                        continue
                except (TypeError, ValueError):
                    continue
            out.append(r)
        return out

    # Kitchen scoped — drop weak qty-1 invents and trim that belongs inside the package
    out = [r for r in items if not _is_weak_kitchen_qty_row(r)]
    out = [r for r in out if not _is_kitchen_included_trim_row(r)]
    needle = _kitchen_tier(job)

    def _one_package(which: str) -> None:
        nonlocal out
        out = [r for r in out if not _is_per_box_cabinet_row(r)]
        out = [r for r in out if not _is_hang_and_set_row(r)]
        out = [r for r in out if "premium" not in str(r.get("description") or "").lower()]
        card = _card_hang_and_set(rc, which, premium=False)
        if not card:
            return
        row = _line(card, 1)
        row.pop("kitchen_allowance", None)
        row.pop("price_low", None)
        row.pop("price_high", None)
        out.append(row)

    # Hang-and-set / cabinet install always gets exactly one package. Box count picks the tier.
    # (3:31 PM ET): only when cabinets are actually named (or the kitchen is remodeled / gutted). A
    # backsplash, faucet or other kitchen task alone never adds the $N package.
    if not _job_names_kitchen_cabinets(job):
        return [r for r in out if not _is_hang_and_set_row(r) and not _is_per_box_cabinet_row(r)]
    _one_package(needle)
    out = [r for r in out if not re.search(r"cabinet crown and light rail", str(r.get("description") or ""), re.I)]
    if _job_asks_cabinet_crown(job):
        crown = _card_cabinet_crown(rc, needle)
        if crown:
            row = _line(crown, 1)
            out.append(row)

    #a countertop line at a stated counter lf stays on Full home (Ed 3:29 PM ET); other countertop price rows
    # (an allowance, a made-up qty) still go.
    out = [r for r in out if not _is_countertop_price_row(r)
           or (_desc_l(r).startswith("install countertop") and _countertop_install_lf(job) > 0)]
    out = [r for r in out if str((r or {}).get("unit") or "").lower() != "note"]
    out = [
        r for r in out
        if str((r or {}).get("description") or "").strip()
        not in (
            "Countertops quoted separately (KBB).",
            "Cabinet boxes by owner or priced separately.",
            EXCLUSION_COUNTERTOPS,
            EXCLUSION_CABINET_BOXES,
        )
    ]
    cleaned = []
    for r in out:
        rr = dict(r)
        if _is_hang_and_set_row(rr):
            rr.pop("kitchen_allowance", None)
            rr.pop("price_low", None)
            rr.pop("price_high", None)
        cleaned.append(rr)
    return cleaned



def _apply_flooring_industry_guards(job: str, items: Optional[list]) -> Optional[list]:
    items = _strip_invented_finish_mep_trim(job, items)
    items = _strip_invented_finish_on_gut(job, items)
    items = _strip_unasked_fixture_trim_invent(job, items)
    items = _normalize_flooring_qtys(job, items)
    items = _ensure_missing_bath_floor_hold(job, items)
    items = _dedupe_prep_floor_rows(items)
    return items


def _is_drywall_spot_patch_row(row: dict) -> bool:
    desc = str((row or {}).get("description") or "").lower()
    if not desc:
        return False
    if re.search(r"paint touch|touch-?up|jambs?", desc):
        return False
    if _is_patch_small_hole_row(row):
        return False
    if "small drywall patch" in desc and (
        "first hole" in desc or "additional hole" in desc
    ):
        return False
    return bool(
        re.search(
            r"nail pops?|cutouts?|"
            r"\d+\s*(?:drywall\s+)?patch(?:es|ing)?\s+spots?|"
            r"patch(?:es|ing)?\s+\d+|"
            r"patch(?:es|ing)?\s+(?:spots?|drywall)|"
            r"drywall patch|spot patch|"
            r"tape\s*/?\s*mud\s*/?\s*sand|"
            r"tape/?mud/?sand",
            desc,
            re.I,
        )
    )


def _cap_spot_patch_day_qty(items: Optional[list]) -> Optional[list]:
    """Holes inside a paint job use Patch drywall small hole. The $N punch day is retired."""
    if not items:
        return items
    hole = None
    try:
        paint_rc = load_rate_card(required=False, profile="paint_spackle")
        hole = _card_find(paint_rc, "patch drywall small hole") if paint_rc else None
    except Exception:
        hole = None
    out = []
    for row in items:
        r = dict(row)
        if _is_drywall_spot_patch_row(r):
            try:
                qty = max(1, int(round(float(r.get("quantity") or 1))))
                price = float(r.get("unit_price") or 0)
            except (TypeError, ValueError):
                qty, price = 1, 0.0
            if hole and (price >= 500 or qty >= 1):
                out.append(_line(hole, qty))
                continue
            if price >= 500:
                continue
        out.append(r)
    return out



def _job_mentions(job: str, want: str, refuse: str = "") -> bool:
    text = job or ""
    if refuse and re.search(refuse, text, re.I):
        return False
    return bool(re.search(want, text, re.I))


def _items_have(items: list, present: str) -> bool:
    blob = " \n ".join(str((r or {}).get("description") or "") for r in (items or []))
    return bool(re.search(present, blob, re.I))


# Ed / (2026-11-15): "permit not included" / "excluded" / "by owner, customer or others"
# drops the $N permit service line (all shops) and its customer-pays-fees note (Ed ).
PERMIT_NOT_INCLUDED_RE = (
    r"\b(?:permits?|inspections?)\b[^.\n]{0,80}\b(?:not\s+included|excluded|"
    r"by\s+(?:the\s+)?(?:owner|customer|homeowner|others))\b"
)


# When job names these, keep a separate card line (never fold into rewire/boiler).
_MENTIONED_EACH_PINS = (
    (
        "panel_200a",
        r"\b200\s*-?\s*a(?:mps?)?\b|\b200a\b|\bpanel\s*upgrade\b|\b200-amp\b",
        r"\b(?:no|without)\s+(?:200\s*-?\s*a(?:mps?)?|200a|panel\s*upgrade)\b",
        r"200\s*-?\s*a(?:mps?)?|200a|panel\s*upgrade|service\s*/\s*panel|service (?:upgrade|entrance)",
        ("service / panel upgrade", "200a"),
        1.0,
        "each",
    ),
    (
        "boiler_vent",
        r"\b(?:boiler\s+)?vent\b|\bchimney\b|\bflue\b|\bliner\b|combustion[-\s]?air",
        r"\b(?:no|without)\s+(?:vent|chimney|liner|flue)\b",
        r"chimney|\bvent\b|\bflue\b|\bliner\b|combustion",
        ("chimney / vent", "boiler"),
        1.0,
        "each",
    ),
    (
        "water_heater",
        r"\bwater\s*heater\b|\bwh\b",
        r"\b(?:no|without)\s+(?:water\s*heater|wh)\b",
        r"water\s*heater|\bwh\b",
        ("40-50 gallon water heater",),
        1.0,
        "each",
    ),
    (
        "permits",
        r"\bpermits?\b",
        r"\b(?:no|without)\s+permits?\b|permits?\s+later|customer\s+(?:pulls?|handles?)\s+permits?|"
        + PERMIT_NOT_INCLUDED_RE,
        r"\bpermit",
        ("permit service", "permit"),
        1.0,
        "package",
    ),
    (
        "batt_insulation",
        r"\binsulat(?:e|ion|ing)\b|\bbatts?\b",
        r"\b(?:no|without)\s+(?:insulation|batts?)\b|insulation\s+later",
        r"\binsulat|\bbatt\b",
        ("install batt insulation",),
        0.0,  # qty filled in _pin_mentioned_each_lines
        "sqft",
    ),
    (
        "prehung_doors",
        r"\bdoors?\s*/\s*trim\b|\bdoors?\s+as\s+needed\b|"
        r"\binterior\s+pre[-\s]?hung\b|\bpre[-\s]?hung\s+interior\b|"
        r"\binstall(?:ing)?\s+(?:\d+\s+)?interior\s+doors?\b|"
        r"\bdoors?\s*(?:and|&)\s*trim\b|\bnew\s+interior\s+doors?\b",
        r"\b(?:no|without)\s+(?:doors?|prehung|pre-hung)\b|doors?\s+later|"
        r"\bslab\s+only\b|\bhang\s+(?:door\s+)?slab\b",
        r"pre-hung interior door install|prehung interior door \+ casing|install prehung interior door|pre-hung interior door \+ casing",
        ("pre-hung interior door install",),
        0.0,  # qty filled in _pin_mentioned_each_lines
        "each",
    ),
    (
        "replacement_windows",
        r"\breplace(?:ment)?\s+windows?\b|\bnew\s+windows?\b|\binstall(?:ing)?\s+(?:replacement\s+)?windows?\b",
        r"\b(?:no|without)\s+(?:replacement\s+)?windows?\b|windows?\s+later",
        r"replacement\s+windows?|install(?:ing)?\s+(?:replacement\s+)?windows?|window — medium|window — small|window — large|bay / bow|picture",
        ("install replacement window — medium", "replacement window — medium"),
        0.0,
        "each",
    ),
    (
        "entry_door",
        r"\breplace(?:ment)?\s+entry\s+doors?\b|\bentry\s+doors?\b|\bfront\s+doors?\b|"
        r"\bexterior\s+(?:prehung\s+|pre-hung\s+)?doors?\b|"
        r"\breplace(?:ment)?\s+(?:the\s+)?(?:front|exterior)\s+doors?\b",
        r"\b(?:no|without)\s+(?:entry|front|exterior)\s+doors?\b",
        r"entry\s+door|front\s+door|exterior\s+(?:prehung\s+|pre-hung\s+)?door|Replace / install entry door",
        ("entry door",),
        1.0,
        "each",
    ),
    (
        "storm_door",
        r"\bstorm\s+doors?\b",
        r"\b(?:no|without)\s+storm\s+doors?\b",
        r"storm\s+door",
        ("storm door",),
        1.0,
        "each",
    ),
    (
        "fascia_soffit",
        r"\bfascia\b|\bsoffit\b",
        r"\b(?:no|without)\s+(?:fascia|soffit)\b|fascia\s+later|soffit\s+later",
        r"fascia|soffit",
        ("replace fascia / soffit", "fascia"),
        0.0,  # qty from _pin_qty_for → eave lf
        "lin ft",
    ),

)


def _parse_bedroom_count(job: str) -> Optional[int]:
    """Stated bedroom count (e.g. 3 bed / 3 bedrooms)."""
    m = re.search(r"(\d+)\s*-?\s*bed(?:room)?s?\b", job or "", re.I)
    if not m:
        return None
    n = int(m.group(1))
    return n if 1 <= n <= 12 else None


def _parse_full_bath_count(job: str) -> Optional[int]:
    """Full-bath count. Prefers 'N full bath'; else 'N bath/bathroom' when not half-bath."""
    text = job or ""
    m = re.search(r"(\d+)\s*full\s*bath(?:room)?s?\b", text, re.I)
    if m:
        n = int(m.group(1))
        return n if 1 <= n <= 8 else None
    if re.search(r"\bhalf\s*-?\s*bath|\bpowder\s*room\b", text, re.I) and not re.search(
        r"(\d+)\s*bath(?:room)?s?\b", text, re.I
    ):
        return None
    m = re.search(r"(\d+)\s*bath(?:room)?s?\b", text, re.I)
    if not m:
        return None
    n = int(m.group(1))
    return n if 1 <= n <= 8 else None


def _has_living_kitchen_dining_basement_zone(job: str) -> bool:
    """Common-area + basement treated as one 3-door zone when doors are as-needed."""
    text = job or ""
    if _parse_living_sf(text):
        return True
    return bool(
        re.search(
            r"\bkitchen\b|\bdining\b|\bliving\b|\bbasement\b|\bopen\s+plan\b",
            text,
            re.I,
        )
    )


def _default_interior_door_count(job: str) -> int:
    """When no door count: 2/bed + 2/full bath + 3 for living/kitchen/dining/basement combined."""
    beds = _parse_bedroom_count(job) or 0
    baths = _parse_full_bath_count(job) or 0
    common = 3 if _has_living_kitchen_dining_basement_zone(job) else 0
    total = 2 * beds + 2 * baths + common
    return total if total > 0 else 1


def _pin_qty_for(sid: str, job: str, default_qty: float) -> Optional[float]:
    """Dynamic qty for pins that are not always 1 each."""
    if sid == "batt_insulation":
        return _batt_insulation_sf(job or "")
    if sid == "replacement_windows":
        n = _job_count(job, r"(\d+)\s+(?:replacement\s+)?windows?")
        if not n:
            n = _job_count(job, r"(?:replacement\s+)?windows?\s*[x×]\s*(\d+)")
        if n:
            return float(n)
        beds = _parse_bedroom_count(job)
        return float((beds * 2) if beds else 6)

    if sid == "prehung_doors":
        n = doors_for_install_or_paint(job)
        if n:
            return float(n)
        return 1.0
    if sid == "fascia_soffit":
        living = _parse_living_sf(job)
        if not living:
            return None
        lf, _note = _eave_lf_proxy(job, float(living))
        return float(lf)
    return float(default_qty)



def _job_asks_baseboard(job: str) -> bool:
    """Whole-house baseboard only when named — bare 'doors / trim' is door casing, not base.

 (9:27 PM, P4): "Caulk the baseboard, 60 lf" is caulking, not a baseboard install.
 """
    if _is_caulk_only_job(job):
        return False
    return _scope.parse_scope_flags(job or "").wants_baseboard


def _is_caulk_only_job(job: str) -> bool:
    try:
        from takeoff_engine import is_caulk_only_job
    except Exception:  # pragma: no cover
        return False
    return is_caulk_only_job(job or "")


CAULK_TRIM_ITEM = "Caulk and fill trim (labor)"
CAULK_TRIM_LF_HOLD = "how many lf of trim to caulk? (no length stated)"
CAULK_TRIM_PRICE_HOLD = "caulk price needed (no caulk trim line on this card)"
CAULK_TUB_PRICE_HOLD = "caulk tub / shower price needed (no line on this card)"


def _is_caulk_own_hold(row) -> bool:
    desc = str((row or {}).get("description") or "")
    return desc in {f"HOLD — {x}" for x in (CAULK_TRIM_LF_HOLD, CAULK_TRIM_PRICE_HOLD, CAULK_TUB_PRICE_HOLD)}
_CAULK_TRIM_ASK = re.compile(r"\b(?:baseboards?|base|trim|casings?|moldings?|mouldings?|windows?|doors?|crown)\b", re.I)


def _caulk_only_trim_lines(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """(P4): a caulk-only baseboard / trim ask bills caulking only.

 The card's own "Caulk and fill trim (labor)" line at the stated trim lf (the same lf Shop's painter's caulk uses).
 No lf stated: a $N HOLD asking for it. A card without that line: a $N HOLD asking for the caulk price; no rate is
 invented. Any install line for the trim it named comes off (an install was never asked).
 """
    if not _is_caulk_only_job(job) or not _CAULK_TRIM_ASK.search(job or ""):
        return items
    out = [r for r in (items or []) if not re.search(
        r"install baseboard|install casing|door casing|trim install|install trim|prehung|pre-hung",
        str((r or {}).get("description") or ""), re.I)]
    if any(str((r or {}).get("description") or "").startswith(CAULK_TRIM_ITEM) for r in out):
        return out
    card = _card_find_exact(rc, CAULK_TRIM_ITEM) if rc else None
    if not card:
        return out + _hold_rows(CAULK_TRIM_PRICE_HOLD,
                                notes="Ed to price the caulking. Shop still lists the caulk.")
    try:
        import shop_materials as _sm
        import takeoff_engine as _te

        lf = _sm.caulk_trim_lf(_te.parse_scope(job or ""))
    except Exception:
        lf = None
    if not lf:
        return out + _hold_rows(CAULK_TRIM_LF_HOLD,
                                notes="Add the lf (for example 60 lf of baseboard), then Build.")
    return out + [_line(card, round(float(lf), 1))]


#"Install 24 lf of 5-1/4 in trim with caulk" / "Install trim, 24 lf, with caulk".
_TRIM_NAMED = r"(?:trim|base(?:board)?s?|casings?|mou?ldings?)"
_TRIM_WITH_CAULK = re.compile(
    rf"(?i)\binstall\w*\b[^.;\n]*?(?:(?<![\d./-])(\d+(?:\.\d+)?)\s*(?:lf|lin(?:ear)?\.?\s*(?:ft|feet|foot))\b[^.;\n]{{0,40}}?\b{_TRIM_NAMED}\b|"
    rf"\b{_TRIM_NAMED}\b[^.;\n]{{0,20}}?(?<![\d./-])(\d+(?:\.\d+)?)\s*(?:lf|lin(?:ear)?\.?\s*(?:ft|feet|foot))\b)"
    r"[^.;\n]{0,20}?(?:\bwith|\band|&|\+|,)\s+(?:the\s+|painter'?s?\s+)?caulk\w*")


def _trim_install_caulk_lines(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """: a trim install "with caulk" bills the card's Caulk and fill trim line at that lf too. A card without the
 line is the same $N caulk price HOLD a caulk-only job gets; no rate is invented."""
    typed = raw_job_text(job or "")
    if _is_caulk_only_job(job) or re.search(r"(?i)\b(?:no|without)\s+caulk", typed):
        return items
    lf = sum(float(m.group(1) or m.group(2)) for m in _TRIM_WITH_CAULK.finditer(typed))
    out = list(items or [])
    if not lf or any(str((r or {}).get("description") or "").startswith(CAULK_TRIM_ITEM) or _is_caulk_own_hold(r) for r in out):
        return items
    card = _card_find_exact(rc, CAULK_TRIM_ITEM) if rc else None
    if not card:
        return out + _hold_rows(CAULK_TRIM_PRICE_HOLD, notes="Ed to price the caulking. Shop still lists the caulk.")
    return out + [_line(card, round(lf, 1))]


CAULK_TUB_SHOWER_ITEM = "Caulk tub/shower"
_TUB_SHOWER_ASK = re.compile(r"\b(?:bath)?tubs?\b|\bshowers?\b|\bbath(?:room)?s?\b|\bpowder\s+rooms?\b", re.I)


def _recaulk_only_tub_shower_lines(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """a recaulk-only scope that names a tub, shower or bathroom ("recaulk the tub", "recaulk both
 bathrooms") bills the card's own "Caulk tub/shower" line. It was a $N board with no labor line.

 Quantity: shop_materials.caulk_tub_shower_qty (one per bathroom, the GE tube count; one switch there). Only on a
 caulk-only scope, so a bathroom job that already includes caulking is never billed twice, and "Caulk the
 baseboard" (no tub / shower / bath word) stays on the trim-caulk path. No line on the card: a $N HOLD.
 """
    if not _is_caulk_only_job(job) or not _TUB_SHOWER_ASK.search(job or ""):
        return items
    out = list(items or [])
    if any(CAULK_TUB_SHOWER_ITEM.lower() in str((r or {}).get("description") or "").lower() for r in out):
        return out
    card = _card_find_exact(rc, CAULK_TUB_SHOWER_ITEM) if rc else None
    if not card:
        return out + _hold_rows(CAULK_TUB_PRICE_HOLD,
                                notes="Ed to price the recaulk. Shop still lists the silicone.")
    import shop_materials as _sm

    return out + [_line(card, float(_sm.caulk_tub_shower_qty(job or "")))]


_UNCARDED_INSTALLS = (
    # (label, item pattern, card needle). The card has no install line for these; never invent a price.
    ("dryer", r"\bdryers?\b", "install dryer"),
    ("washer", r"\b(?:washers?|washing\s+machines?)\b", "install washer"),
)
_NOT_THE_APPLIANCE = re.compile(
    r"\bdryers?\s+(?:vents?|ducts?|hoses?|box(?:es)?|outlets?|plugs?|receptacles?|cords?)\b|\bhair\s+dryers?\b|"
    r"\b(?:pressure|power|dish)[\s-]?washers?\b|"
    r"\b(?:washers?|washing\s+machines?)\s+(?:box(?:es)?|hoses?|valves?|outlets?|drains?|pans?|lines?|hook[\s-]?ups?)\b",
    re.I,
)


_REINSTALL = re.compile(r"(?i)\b(?:(?:remov\w*|pull\w*|disconnect\w*|mov\w*)\s+(?:and|&)\s+)?re-?\s?install(?:ing|ed)?\b")


def uncarded_install_holds(job: str, items: Optional[list], rc: Optional[dict]) -> list:
    """"Install a new dryer" / "Install a new washer" were a $N board with no line. The card has no
 dryer or washer install line, so the board shows a $N HOLD ("Install dryer: Ed to price"); no price is made up.

 Only an install / replace ask for the appliance itself. A circuit for it alone is wiring (10:36 PM: job_reader.mask_appliance_circuits, inside _job_asks_named_install); install + circuit keeps both.
 """
    text = _NOT_THE_APPLIANCE.sub(" ", job or "")
    #"Reinstall washer and dryer" (also "Remove and reinstall", "re-install") asks for the same unpriced work.
    text = re.sub(r"(?i)\b(?:do\s+not|don['’]?t|not|no)\s+re-?\s?install[^.;\n]*", " ", text)
    import approved_lines as _al

    reinstall = bool(_REINSTALL.search(text))
    asks = _REINSTALL.sub("install", text)
    blob = " ".join(str((r or {}).get("description") or "") for r in (items or [])).lower()
    holds: list = []
    for label, pat, needle in _UNCARDED_INSTALLS:
        if rc and _card_find(rc, needle):
            continue
        # ( prices): the pair's reinstall line is on the board.
        if "washer / dryer reinstall" in blob:
            continue
        if "washer or dryer reinstall" in blob and label in _al.single_machines(raw_job_text(job or "")):
            continue
        if f"install {label}" in blob or not _job_asks_named_install(asks, pat):
            continue
        verb = "Install"
        if reinstall and not _job_asks_named_install(_REINSTALL.sub(" ", text), pat):
            verb = "Reinstall"
        try:
            n = int(_named_install_qty(text, pat.replace(r"\b", "") + r"\b") or 1)
        except Exception:
            n = 1
        holds += _hold_rows(f"{verb} {label}{f' x {n}' if n > 1 else ''}: Ed to price (no card line)",
                            notes=f"No {label} install line on the rate card. Ed to price it.")
    return holds


def _job_asks_fixture(job: str, word: str) -> bool:
    """True when the job names this fixture to install."""
    return _scope.parse_scope_flags(job or "").asks_fixture(word)


def _job_asks_named_install(job: str, item_pat: str, *, skip_kept: bool = False) -> bool:
    """Install/replace/mount ask for a named table line. Exclusions in the same clause skip it."""
    try:
        import job_reader as _jr
        return _jr._clause_asks_install(job or "", item_pat, skip_kept=skip_kept)
    except Exception:
        # Fallback only — wall/cabinet mount = kind (oven/microwave), not verb.
        text = re.sub(
            r"\b(?:wall|cabinet|cab)[-\s]?mount(?:ed)?\b",
            " ",
            job or "",
            flags=re.I,
        )
        text = re.sub(
            r"\b(?:flush|surface|ceiling|floor|panel|rack)[-\s]?mount(?:ed)?\b",
            " ",
            text,
            flags=re.I,
        )
        work = (
            r"\b(?:install(?:ing)?|replace|swap|mount(?:ing)?|put\s+in|"
            r"hang(?:ing)?|new|remove and replace)\b"
        )
        return bool(
            re.search(item_pat, job or "", re.I) and re.search(work, text, re.I)
        )


def _job_asks_kitchen_sink(job: str) -> bool:
    """Named kitchen sink (kitchen sink, undermount/drop-in, or kitchen + sink)."""
    return _job_asks_named_kitchen_sink(job)


def _ensure_general_panel_beside_rewire(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """General: a named 200A panel / service upgrade with a rewire line prices the panel card.

 Same regexes as the Full home pin. A panel named without a rewire keeps the HOLD note.
 """
    if not items or not rc:
        return items
    pin = next(p for p in _MENTIONED_EACH_PINS if p[0] == "panel_200a")
    _sid, want, refuse, present, needles, qty, _unit = pin
    if not _job_mentions(job, want, refuse) or _items_have(items, present):
        return items
    if not any(_is_rewire_commodity_row(r) for r in items):
        return items
    card = _card_find(rc, *needles)
    if not card:
        return items
    return list(items) + [_line(card, qty)]


def _apply_whole_house_finish(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """Finish electric and finish plumbing are on or off from the job text, on every pass.

 The rule table lists both lines for General and Full home.
 """
    if items is None or not rc or str(rc.get("profile") or "general") not in {"full_home", "general"}:
        return items
    # An empty board still gets the package when the job asks for it.
    living = _parse_living_sf(job)
    ask_e = _job_asks_whole_finish_electric(job)
    ask_p = _job_asks_whole_finish_plumbing(job)
    out = []
    for row in items:
        if _is_finish_electric_commodity_row(row) and not ask_e:
            continue
        if _is_finish_plumbing_commodity_row(row) and not ask_p:
            continue
        r = dict(row)
        if living and (
            (ask_e and _is_finish_electric_commodity_row(r))
            or (ask_p and _is_finish_plumbing_commodity_row(r))
        ):
            r["quantity"] = float(living)
            r["unit"] = "living_sf"
        out.append(r)

    def _add(ask: bool, present, needles: tuple[str, ...]) -> None:
        nonlocal out
        if not ask or not living:
            return
        if any(present(r) for r in out):
            return
        card = _card_find(rc, *needles)
        if card:
            out.append(_line(card, float(living)))

    _add(ask_e, _is_finish_electric_commodity_row, ("finish electric", "light fixtures"))
    _add(ask_p, _is_finish_plumbing_commodity_row, ("finish plumbing", "valve kits"))
    return out


def _scrub_banned_board_words(items: Optional[list]) -> Optional[list]:
    """Never print trim-out or premium on a board line."""
    if not items:
        return items
    out = []
    for row in items:
        desc = str((row or {}).get("description") or "")
        if re.search(r"trim-out|\bpremium\b", desc, re.I):
            continue
        r = dict(row)
        notes = str(r.get("notes") or "")
        if notes:
            r["notes"] = re.sub(r"trim-out|\bpremium\b", "finish", notes, flags=re.I)
        out.append(r)
    return out


def _ensure_named_kitchen_sink(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """A named kitchen sink stays on the board even if a dual run dropped it."""
    if not items or not rc or str(rc.get("profile") or "") != "full_home":
        return items
    if not _job_asks_kitchen_sink(job):
        return items
    if any(_desc_is_kitchen_or_sell_sink(str((r or {}).get("description") or "")) for r in items):
        return items
    card = _card_find_exact(rc, "Sink")
    if not card:
        return items
    return list(items) + [_line(card, 1)]


def _is_finish_mep_package_row(desc: str) -> bool:
    d = (desc or "").lower()
    return bool(
        re.search(
            r"finish(?:ing)?\s+(?:electric|electrical|plumb).{0,60}trim|"
            r"devices?,\s*covers|faucets?,\s*stops|trim\s+kits",
            d,
            re.I,
        )
    )


def _strip_unasked_fixture_trim_invent(job: str, items: Optional[list]) -> Optional[list]:
    """Drop fixture/baseboard/slab inventives when the job did not name them.

 'doors / trim as needed' means prehung + casing + knob — not hang-slab, not whole-house baseboard.
 Finish plumbing/electric living_sf packages stay; standalone toilet/faucet/vanity do not unless named.
 """
    if not items:
        return items
    ask_toilet = _job_asks_fixture(job, "toilet")
    ask_faucet = _job_asks_fixture(job, "faucet")
    ask_vanity = _job_asks_fixture(job, "vanity")
    ask_disposal = _job_asks_fixture(job, "disposal")
    ask_dishwasher = _job_asks_fixture(job, "dishwasher")
    ask_base = _job_asks_baseboard(job)
    ask_prehung = _job_mentions(
        job,
        r"\bpre[-\s]?hung\b|\bdoors?\s*/\s*trim\b|\bdoors?\s+as\s+needed\b|"
        r"\binstall(?:ing)?\s+(?:\d+\s+)?(?:interior\s+)?doors?\b|"
        r"\bdoors?\s*(?:and|&)\s*trim\b|\bnew\s+doors?\b",
        r"\b(?:no|without)\s+(?:doors?|prehung|pre-hung)\b|doors?\s+later|"
        r"\bslab\s+only\b|\bhang\s+(?:door\s+)?slab\b",
    )
    out = []
    for row in items:
        r = dict(row)
        desc = str(r.get("description") or "")
        d = desc.lower()
        if _is_finish_mep_package_row(desc):
            out.append(r)
            continue
        if not ask_toilet and re.search(r"\binstall(?:ing)?\s+toilet\b|\btoilet\s*\(labor\)", d):
            continue
        if not ask_faucet and re.search(r"\binstall(?:ing)?\s+faucet\b|\bfaucet\s*\(labor\)", d):
            continue
        if not ask_vanity and re.search(r"\bvanit", d):
            continue
        if not ask_disposal and re.search(r"\bdisposal\b", d):
            continue
        if not ask_dishwasher and re.search(r"\bdishwasher\b", d):
            continue
        if not ask_base and re.search(r"baseboard|3\.25\s*inch\s*base|3-1/4\s*base", d):
            continue
        if ask_prehung:
            if re.search(r"hang\s+(?:interior\s+)?door\s+slab|hang\s+door\s+slab", d):
                continue
            if (
                re.search(r"door\s+casing|2\.25\s*inch\s+door\s+casing", d)
                and not re.search(r"prehung|pre-hung|pre hung", d)
                and not _is_window_casing_row(r)
            ):
                continue
        out.append(r)
    return out



def _pin_mentioned_each_lines(job: str, items: list, rc: Optional[dict]) -> list:
    """Add separate card lines when the job names them and Qwen omitted them."""
    if not rc:
        return items
    out = list(items or [])
    for _sid, want, refuse, present, needles, qty, unit in _MENTIONED_EACH_PINS:
        if _sid == "water_heater":
            import job_reader as _jr
            _wh_pat = r"\bwater\s*heaters?\b|\bhwh\b|\bhot\s+water\s+tanks?\b|\bwh\b"
            if not _job_mentions(job, want, refuse):
                continue
            if _jr.item_only_negated(job, _wh_pat) or _jr.item_only_kept(job, _wh_pat):
                continue
        elif not _job_mentions(job, want, refuse):
            continue
        if _items_have(out, present):
            if _sid == "prehung_doors":
                use_qty = _pin_qty_for(_sid, job, qty)
                card = _card_find(rc, *needles)
                if use_qty and use_qty > 0:
                    for rr in out:
                        if re.search(present, str(rr.get("description") or ""), re.I):
                            try:
                                old_q = float(rr.get("quantity") or 0)
                            except (TypeError, ValueError):
                                old_q = 0.0
                            if abs(old_q - use_qty) > 0.05:
                                mid = _mid_price(card) if card else float(rr.get("unit_price") or 0)
                                rr["quantity"] = use_qty
                                if mid:
                                    rr["unit_price"] = mid
                                    rr["total"] = round(use_qty * mid, 2)
                                note = str(rr.get("notes") or "")
                                tag = (
                                    "Qty normalized to door formula "
                                    "(stated count, else 2/bed + 2/full bath + 3 common)."
                                )
                                if tag not in note:
                                    rr["notes"] = (note + " " + tag).strip()
            continue
        # Vent pin only when boiler (or explicit chimney/vent work) is in scope —
        # avoid bare "vent" on unrelated jobs. WH/panel already gated by want regex.
        if _sid == "boiler_vent" and not re.search(
            r"\bboiler\b|\bchimney\b|\bflue\b|\bliner\b|combustion",
            job or "",
            re.I,
        ):
            continue
        card = _card_find(rc, *needles)
        if not card:
            continue
        use_qty = _pin_qty_for(_sid, job, qty)
        if use_qty is None or use_qty <= 0:
            continue
        note = "Pinned — job named this; keep as its own line (not folded into another trade)."
        if _sid == "prehung_doors":
            note += (
                " Labor prehung + casing + knob (Colonist/size is shop SKU). "
                "Same qty for install doors/trim and paint doors: stated count, else 2/bed + 2/full bath + 3 living/kitchen/dining/basement."
            )
        if _sid == "replacement_windows" and not _job_count(job, r"(\d+)\s+(?:replacement\s+)?windows?"):
            note += " Assumed window count — job said replace windows with no number; confirm."
        out.append(_line(card, use_qty, extra_notes=note))
    return out


# Walls + ceilings surface per living sf at 8 ft. No waste inside: it is the billed surface.
# "lock 3.5 for both": the quote hang line AND the Shop sheet takeoff use this.
LIVING_SF_DRYWALL_FACTOR = 3.5


def _living_sf_drywall_multiplier(job: str) -> float:
    """Industry phone-quote multiplier: ~3.5 at 8 ft, +0.3 per extra foot of height.

 Shared by the quote hang line and takeoff_engine's Shop sheet count (one helper, no drift).
 """
    height = float(_paint_mat.parse_ceiling_height_ft(job, stair=False))
    return round(LIVING_SF_DRYWALL_FACTOR + 0.3 * max(0.0, height - 8.0), 2)


def _living_sf_is_the_basement(job: str) -> bool:
    """The job's living sf is the basement itself: a basement is named, nothing marks it as
 extra to the home ("+ basement", "with basement", "and basement", "includes the basement"),
 and no other story, floor, level, or house is named.

 Standard practice (ANSI Z765-2021, adopted by Fannie Mae for appraisals from 2022-04-01):
 finished living area is above grade; basements are reported separately. So a house's
 living sf excludes the basement and the add-on stays; a basement-only job's sf is the basement.
 """
    text = job or ""
    if not re.search(r"\bbasements?\b", text, re.I):
        return False
    if _job_includes_basement_systems(text):
        return False  # basement named as extra to the living area
    if _parse_stories(text):
        return False
    return not re.search(
        r"\b(?:first|second|third|main|upper|ground)\s+(?:floor|level)s?\b|\bupstairs\b|"
        r"\b(?:whole|entire|full)[-\s]+(?:house|home)\b|\b(?:row\s*home|rowhome|twin|single[-\s]family|house)\b|"
        r"\b\d+\s+(?:floors|levels|stories)\b",
        text,
        re.I,
    )


def _sheetrock_basement_extra_floor_sf(job: str, living: float) -> tuple[float, str]:
    """Extra floor sf for hang rock when basement is in scope (+ basement, etc.).

 Same footprint idea as systems: unfinished = 0.5 floor, finished = 1.0.
 Explicit basement sf wins when stated.
 """
    if not _job_includes_basement_systems(job) and not re.search(
        r"hang.{0,40}basement|basement.{0,40}(?:hang|sheetrock|drywall|close-?in)|"
        r"finish(?:ed|ing)?.{0,20}basement.{0,20}(?:rock|drywall|sheetrock)",
        job or "",
        re.I,
    ):
        return 0.0, ""
    if _living_sf_is_the_basement(job):
        # P2: the stated living sf already is the basement. Do not add its floor again.
        return 0.0, ""
    factor = _basement_floor_factor(job)
    bsf = _parse_basement_sf(job)
    floor = float(bsf) if bsf else _one_floor_sf(job, living)
    extra = float(floor) * factor
    kind = "finished" if factor >= 0.99 else "unfinished (0.5 floor)"
    return extra, f" + basement {extra:g} sf floor ({kind})"


def _sheetrock_surface_sf(job: str) -> tuple[Optional[float], str]:
    """Hang/finish drywall surface (walls + ceilings).

 A drop ceiling is the tile grid. Rock, spackle, and prime stay on the walls.
 Whole-house close-in/gut with living sf → living × ~3.5 (height-adjusted).
 + basement (or systems basement language) adds basement floor × same mult
 (unfinished 0.5 floor, finished full — same as rewire/re-pipe).
 Otherwise room W×L → paint peri×height + ceiling. Not floor sf alone.
 A stated hang area ("1/2 inch drywall 70 sf") wins over every formula (misses #6).
 """
    stated = stated_drywall_sf(job)
    if stated:
        return round(float(stated), 1), f"Stated drywall area {stated:g} sf."
    if _paint_mat.job_has_drop_ceiling(job):
        wall = _paint_mat.drop_ceiling_wall_sf(job)
        if wall and wall > 0:
            return round(float(wall), 1), (
                f"Drop ceiling: sheetrock, spackle, and prime are the walls only "
                f"({wall:g} sf). The ceiling is the tile grid, not rock."
            )
    living = _parse_living_sf(job)
    whole_house = bool(
        re.search(
            r"full\s+close[\s-]?in|full\s+gut|\bgut\b|"
            r"whole[-\s]?house\s+(?:hang|sheetrock|drywall|close)|"
            r"hang\s+sheetrock.*whole|whole.*hang\s+rock",
            job or "",
            re.I,
        )
    )
    if living and whole_house:
        mult = _living_sf_drywall_multiplier(job)
        base = float(living) * mult
        b_extra, b_note = _sheetrock_basement_extra_floor_sf(job, float(living))
        total = round(base + b_extra * mult, 1)
        height = _paint_mat.parse_ceiling_height_ft(job, stair=False)
        if b_note:
            note = (
                f"Industry shortcut: living {living:g} sf × {mult}"
                f"{b_note} × {mult} "
                f"(~{height:g} ft ceilings, walls + ceilings). Not floor sf alone."
            )
        else:
            note = (
                f"Industry shortcut: living {living:g} sf × {mult} "
                f"(~{height:g} ft ceilings, walls + ceilings). Not floor sf alone."
            )
        return total, note

    # Drywall hang keeps every sized room: Ed's locked paint-area rule is for paint only (rule 7).
    wall_sf, ceil_sf = _paint_mat.wall_and_ceiling_sf(job, paint_ask=False)
    rooms = _paint_mat.parse_rooms_ft(job)
    moisture_sf = _moisture_wall_sf(job)
    # When a non-close-in scope only states moisture-resistant drywall sf ("80 sf moisture-resistant
    # drywall in bathroom"), parse_rooms_ft synthesizes a sqrt(sf) x sqrt(sf) square from that sf.
    # Do not turn that moisture sf into an extra standard sheetrock line (keep full close-in splits).
    moisture_only_room = bool(
        moisture_sf
        and not whole_house
        and len(rooms) == 1
        and abs(rooms[0][0] - rooms[0][1]) < 0.01
        and abs(float(ceil_sf) - float(moisture_sf)) < 0.5
    )
    if rooms and not moisture_only_room and (wall_sf > 0 or ceil_sf > 0):
        # Hang surface is walls + ceiling. PVA-gated new_drywall_sf is 0
        # when the job never says prime, which blocked room-size hang invent.
        total = float(wall_sf) + float(ceil_sf)
        note = (
            f"Paint-style drywall sf: walls {wall_sf:g} (peri × height) + "
            f"ceilings {ceil_sf:g}. No opening deducts."
        )
        return round(total, 1), note
    if living:
        # A moisture-only drywall ask ("Hang 200 sf of mold-resistant drywall" or "Install 400 sf LVP and
        # 80 sf moisture-resistant drywall") has no house living-area cue; never multiply that sf by 3.5.
        if moisture_sf and not re.search(
            r"\b(?:living|house|home|apt|apartment|condo|unit|whole|entire|dwelling|floor\s*plan)\b",
            job or "",
            re.I,
        ):
            return None, ""
        mult = _living_sf_drywall_multiplier(job)
        base = float(living) * mult
        b_extra, b_note = _sheetrock_basement_extra_floor_sf(job, float(living))
        total = round(base + b_extra * mult, 1)
        height = _paint_mat.parse_ceiling_height_ft(job, stair=False)
        if b_note:
            note = (
                f"Industry shortcut: living {living:g} sf × {mult}"
                f"{b_note} × {mult} "
                f"(~{height:g} ft ceilings, walls + ceilings). Not floor sf alone."
            )
        else:
            note = (
                f"Industry shortcut: living {living:g} sf × {mult} "
                f"(~{height:g} ft ceilings, walls + ceilings). Not floor sf alone."
            )
        return total, note
    return None, ""

def _is_hang_sheetrock_row(row: dict) -> bool:
    """Whole-room / whole-house hang+finish rock — not spot patch, demo, or prime-only."""
    if _is_drywall_spot_patch_row(row):
        return False
    desc = str((row or {}).get("description") or "").lower()
    if re.search(r"\bremove\b|\bdemo\b|\bdemolish", desc):
        return False
    if re.search(r"prime new drywall|pva prime", desc) and not re.search(
        r"hang|sheetrock|tape|mud|finish rock", desc
    ):
        return False
    return bool(
        re.search(
            r"hang\s+sheetrock|hang\s+(?:and\s+)?finish\s+drywall|"
            r"1/?2\s*inch\s+sheetrock|sheetrock\s*\+|drywall\s*\+|"
            r"tape\s*/\s*finish\s+rock|finish\s+rock|"
            r"whole[-\s]?house\s+(?:sheetrock|drywall|hang)|"
            r"hang\s+rock|close[\s-]?in.*(?:sheetrock|drywall|rock)",
            desc,
        )
    )


def _job_wants_hang_sheetrock(job: str) -> bool:
    """Whole-house hang/finish rock only when positively asked — not ban-list / not-a-gut."""
    return _scope.parse_scope_flags(job or "").wants_rock


_MOISTURE_ROCK_ITEM = "Moisture-resistant sheetrock + 3 coats spackle + sand + PVA prime"
_MOISTURE_ROCK_WORD = re.compile(
    r"moisture[\s-]*resistant|mold[\s-]*resistant|moisture\s*/\s*mold|"
    r"\bmold\s+tough\b|"
    r"\bmr\b(?:[\s/-]+(?:board|rock|sheetrock|drywall))|"
    r"(?:board|rock|sheetrock|drywall)[\s/-]+\bmr\b",
    re.I,
)
_GREEN_BOARD_WORD = re.compile(r"\bgreen\s*board\b", re.I)
_ROCK_SF_WORD = re.compile(
    r"(\d+(?:\.\d+)?)\s*(?:sf|sq\.?\s*ft|square\s+feet)\b",
    re.I,
)


def _clause_asks_moisture_wall(clause: str) -> bool:
    """Moisture, mold, MR, or Mold Tough rock, or green board on a wet wall.

 Green board on a ceiling stays the wet-area ceiling package.
 """
    text = clause or ""
    if _MOISTURE_ROCK_WORD.search(text):
        return True
    if not _GREEN_BOARD_WORD.search(text):
        return False
    if re.search(r"\bceilings?\b", text, re.I):
        return False
    return bool(re.search(r"\bwalls?\b|\b(?:bath|basement)\b", text, re.I))


_NON_ROCK_TRADE_SF = re.compile(
    r"\b(?:lvp|vinyl|floor(?:ing|s)?|tile(?:s|d|ing)?|carpet|hardwood|laminate|epoxy|"
    r"paint(?:ing)?|insul(?:ation|ate)|batt(?:s)?|cement\s*board|backer|hardie|"
    r"sub[\s-]?floor(?:ing)?|living|house|home|deck|patio|roof(?:ing)?|siding|"
    r"backsplash|counter(?:top)?s?)\b",
    re.I,
)


def _sf_belongs_to_moisture(clause: str, start: int, end: int) -> bool:
    """True when this sf sits with the moisture words, not with ordinary rock or another trade."""
    # Reject sf immediately naming another trade ("400 sf LVP", "400 sf of floor tile", "LVP 400 sf").
    tail = clause[end : min(len(clause), end + 28)]
    if re.match(rf"\s*(?:of\s+)?(?:new\s+)?(?:{_NON_ROCK_TRADE_SF.pattern})", tail, re.I):
        return False
    head = clause[max(0, start - 24) : start]
    if re.search(rf"(?:{_NON_ROCK_TRADE_SF.pattern})\s*(?:of\s+)?$", head, re.I):
        return False

    window_lo = max(0, start - 80)
    window_hi = min(len(clause), end + 80)
    window = clause[window_lo:window_hi]
    if not _clause_asks_moisture_wall(window):
        return False
    moisture_at = None
    for matcher in (_MOISTURE_ROCK_WORD, _GREEN_BOARD_WORD):
        for hit in matcher.finditer(window):
            if moisture_at is None or abs((start - window_lo) - hit.start()) < abs((start - window_lo) - moisture_at):
                moisture_at = hit.start()
    if moisture_at is None:
        return False
    number_at = start - window_lo
    # If a non-drywall trade sits between this sf and the moisture drywall words, it belongs to that trade.
    lo_b, hi_b = (min(end - window_lo, moisture_at), max(start - window_lo, moisture_at))
    between = window[lo_b:hi_b]
    if _NON_ROCK_TRADE_SF.search(between):
        return False
    ordinary = re.search(
        r"\b(?:1\s*/\s*2|1/2|standard|regular)\b[^.]{0,24}\b(?:sheetrock|drywall|rock)\b|"
        r"\b(?:sheetrock|drywall|rock)\b[^.]{0,16}\b(?:1\s*/\s*2|1/2|standard|regular)\b",
        window,
        re.I,
    )
    if not ordinary:
        return True
    return abs(number_at - moisture_at) <= abs(number_at - ordinary.start())


def _moisture_wall_sf(job: str) -> Optional[float]:
    """Square feet the text puts on moisture-resistant or wet-wall rock.

 None when the job never names that rock, or names it with no square feet or sheet count.
 """
    total = 0.0
    found = False
    for clause in re.split(r"[\n.]+", job or ""):
        if not _clause_asks_moisture_wall(clause):
            continue
        clause_found = False
        for match in _ROCK_SF_WORD.finditer(clause):
            if not _sf_belongs_to_moisture(clause, match.start(), match.end()):
                continue
            total += float(match.group(1))
            found = True
            clause_found = True
        if not clause_found:
            for pat in _DRYWALL_SHEETS:
                for match in pat.finditer(clause):
                    if not _sf_belongs_to_moisture(clause, match.start(), match.end()):
                        continue
                    raw_n = match.group(1).replace(",", "").lower()
                    sheets = float(_SHEET_WORDS[raw_n]) if raw_n in _SHEET_WORDS else float(raw_n)
                    if sheets > 0:
                        total += sheets * _DRYWALL_SHEET_SF
                        found = True
                        clause_found = True
                if clause_found:
                    break
    if not found:
        return None
    return round(total, 1)


def _split_moisture_rock(
    job: str,
    items: list,
    rc: Optional[dict],
    target: Optional[float],
    how: str,
    moisture_sf: float,
) -> list:
    """Stated wet-wall sf on the moisture line. Remaining hang sf stays standard."""
    if not rc:
        return items
    saw_hang = any(_is_hang_sheetrock_row(row) for row in (items or []))
    if not saw_hang and not _job_wants_hang_sheetrock(job) and not moisture_sf:
        return items
    moist = _card_find_exact(rc, _MOISTURE_ROCK_ITEM) or _card_find(
        rc, "moisture-resistant sheetrock"
    )
    if not moist:
        return items
    standard_sf = 0.0
    if target and target > 0:
        standard_sf = round(max(0.0, float(target) - float(moisture_sf)), 1)
    standard = (
        _card_find(rc, "1/2 inch sheetrock")
        or _card_find(rc, "hang and finish drywall")
    )
    out = [row for row in (items or []) if not _is_hang_sheetrock_row(row)]
    if standard_sf > 0 and standard:
        out.append(
            _line(
                standard,
                standard_sf,
                extra_notes=(how or "Hang sf") + " Standard rock outside the stated moisture sf.",
            )
        )
    out.append(
        _line(
            moist,
            moisture_sf,
            extra_notes="Stated moisture-resistant, mold-resistant, MR, Mold Tough, or wet-wall green board sf.",
        )
    )
    return out


def _apply_sheetrock_qty(job: str, items: list, rc: Optional[dict]) -> list:
    """Set hang/finish sheetrock qty from paint room math or living × ~3.5."""
    import approved_lines as _al

    if _al.drywall_hung(raw_job_text(job or "")):
        # (5:38 PM ET): a patch area never sizes drywall the job hangs.
        job = _paint_mat._without_patch_sf(job or "")
    moisture_sf = _moisture_wall_sf(job)
    if not items and not _job_wants_hang_sheetrock(job) and not moisture_sf:
        return items
    target, how = _sheetrock_surface_sf(job)
    if moisture_sf:
        return _split_moisture_rock(job, items, rc, target, how, moisture_sf)
    # A stated patch area is the quantity, not living x 3.5 ( answers, misses #6/#7).
    patch_sf = stated_patch_sf(job)
    if patch_sf and not stated_drywall_sf(job):
        target, how = patch_sf, f"Stated patch area {patch_sf:g} sf."
    if not target or target <= 0:
        return items

    out: list = []
    saw_hang = False
    for row in items or []:
        if not _is_hang_sheetrock_row(row):
            out.append(row)
            continue
        saw_hang = True
        line = dict(row)
        card = (
            _card_find(rc, "1/2 inch sheetrock")
            or _card_find(rc, "hang and finish drywall")
            if rc
            else None
        )
        if card:
            line = _line(
                card,
                target,
                description=str(line.get("description") or card.get("item") or "Hang sheetrock"),
                extra_notes=how,
            )
        else:
            try:
                unit_price = float(line.get("unit_price") or 0)
            except (TypeError, ValueError):
                unit_price = 0.0
            line["quantity"] = target
            line["unit"] = "sqft"
            if unit_price:
                from decimal import Decimal

                from money import money

                got = money(Decimal(str(unit_price)) * Decimal(str(target)))
                line["total"] = float(got) if got is not None else 0.0
            note = str(line.get("notes") or "").strip()
            line["notes"] = f"{note} {how}".strip() if note else how
        if row.get("internal_notes") and not line.get("internal_notes"):
            line["internal_notes"] = row["internal_notes"]  # desk-only note stays on the row
        out.append(line)

    if not saw_hang and _job_wants_hang_sheetrock(job) and rc:
        card = (
            _card_find(rc, "1/2 inch sheetrock")
            or _card_find(rc, "hang and finish drywall")
        )
        if card:
            out.append(
                _line(
                    card,
                    target,
                    description=str(card.get("item") or "Hang sheetrock / tape / finish rock"),
                    extra_notes=how + " Engine qty — job asked close-in/hang.",
                )
            )
    return out



def _perimeter_lf_proxy(job: str, living: float) -> float:
    """Rough eave/gutter perimeter from one-floor footprint (square proxy)."""
    floor = _one_floor_sf(job, living)
    # 4 × √floor — phone-quote stand-in until elevation lf is stated
    import math
    peri = 4.0 * math.sqrt(max(floor, 100.0))
    return float(max(40.0, round(peri)))


def _siding_wall_sf(job: str, living: float) -> tuple[float, str]:
    """Industry siding sf: elevation lf × story height × stories − openings + waste.

 Footprint = living ÷ stories (or living if 1-story).
 Perimeter proxy = 4 × √footprint (square stand-in) until measured eave lf exists.
 Row / townhouse / twin: count front+back only (½ perimeter).
 Openings: ~15 sf/window + ~20 sf/exterior door when counts are known.
 Waste: +10%. Explicit "siding NNN sf" in the job wins.
 """
    named = _envelope_named_sf(job, "siding")
    if named:
        return float(named), f"Siding {named:g} sf from job (explicit)."

    import math
    stories = float(_parse_stories(job) or 1.0)
    floor = _one_floor_sf(job, float(living))
    peri = _perimeter_lf_proxy(job, float(living))
    height = float(_paint_mat.parse_ceiling_height_ft(job, stair=False))
    # Exterior band often a bit taller than clear ceiling; keep card height unless stated.
    row = bool(re.search(r"\brow\b|town\s*-?hous|townhome|\btwin\b|party\s+wall", job or "", re.I))
    elev_lf = peri * 0.5 if row else peri
    gross = elev_lf * height * stories

    wins = _job_count(job, r"(\d+)\s+(?:replacement\s+)?windows?")
    if not wins:
        wins = _job_count(job, r"(?:replacement\s+)?windows?\s*[x×]\s*(\d+)")
    # entry + storm when named
    doors = 0
    if re.search(r"\bentry\s+doors?\b|\bfront\s+doors?\b|\bexterior\s+(?:prehung\s+)?doors?\b", job or "", re.I):
        doors += 1
    if re.search(r"\bstorm\s+doors?\b", job or "", re.I):
        doors += 1
    openings = float(wins) * 15.0 + float(doors) * 20.0
    net = max(gross - openings, gross * 0.85)
    waste = 1.10
    qty = float(round(net * waste))
    kind = "row front+back (½ peri)" if row else "full peri"
    note = (
        f"Siding industry: {kind} {elev_lf:g} lf × {height:g} ft × {stories:g} stories "
        f"= {gross:g} gross − openings {openings:g} + 10% waste → {qty:g} sf."
    )
    return qty, note



def _envelope_named_sf(job: str, *labels: str) -> Optional[float]:
    """Optional explicit sf near a label (e.g. 'stucco 120 sf')."""
    text = job or ""
    for lab in labels:
        m = re.search(
            rf"{lab}[^\d]{{0,24}}(\d{{2,4}})\s*(?:sf|sq)",
            text,
            re.I,
        )
        if m:
            return float(m.group(1))
        m = re.search(
            rf"(\d{{2,4}})\s*(?:sf|sq)[^\n]{{0,24}}{lab}",
            text,
            re.I,
        )
        if m:
            return float(m.group(1))
    return None


def _is_envelope_package_qty(row: dict) -> bool:
    """Qty broken: package/1 with a per-sf or per-lf card rate left as the total."""
    try:
        qty = float((row or {}).get("quantity") or 0)
        total = float((row or {}).get("total") or 0)
        unit_price = float((row or {}).get("unit_price") or 0)
    except (TypeError, ValueError):
        return True
    unit = str((row or {}).get("unit") or "").lower()
    if unit in {"package", "ls", "allowance", "job"}:
        return True
    if qty <= 1.5 and unit_price > 0 and total > 0 and abs(total - unit_price) < 0.51:
        # mid rate used as total with qty 1
        return True
    if qty <= 1.5 and unit in {"sq ft", "sqft", "sf", "lin ft", "lf"}:
        return True
    return False


def _rewrite_envelope_row(row: dict, card: dict, qty: float, note: str) -> dict:
    r = dict(row)
    mid = _mid_price(card)
    unit = str(card.get("unit") or r.get("unit") or "sq ft")
    r["description"] = str(card.get("item") or r.get("description"))
    r["quantity"] = float(qty)
    r["unit"] = unit
    r["unit_price"] = round(mid, 2)
    r["total"] = round(float(qty) * mid, 2)
    prev = str(r.get("notes") or "")
    tag = note.strip()
    if tag and tag not in prev:
        r["notes"] = (prev + " " + tag).strip()
    return r


def _eave_lf_proxy(job: str, living: float) -> tuple[float, str]:
    """Gutter / fascia / soffit lin ft from roof eaves.

 Same footprint peri as siding (4 × √one-floor). Row / townhouse / twin:
 front + back eaves only (½ peri). Detached: full peri. Explicit
 "gutters NNN lf/lin" or "fascia NNN lf" in the job wins when present.
 """
    text = job or ""
    for lab in ("gutter", "downspout", "fascia", "soffit", "eave"):
        m = re.search(
            rf"{lab}[^\d]{{0,24}}(\d{{2,4}})\s*(?:lf|lin(?:eal)?\s*ft|linear)",
            text,
            re.I,
        )
        if m:
            n = float(m.group(1))
            return n, f"Eave lf {n:g} from job ({lab})."
        m = re.search(
            rf"(\d{{2,4}})\s*(?:lf|lin(?:eal)?\s*ft|linear)[^\n]{{0,24}}{lab}",
            text,
            re.I,
        )
        if m:
            n = float(m.group(1))
            return n, f"Eave lf {n:g} from job ({lab})."

    peri = _perimeter_lf_proxy(job, float(living))
    row = bool(re.search(r"\brow\b|town\s*-?hous|townhome|\btwin\b|party\s+wall", text, re.I))
    lf = float(round(peri * 0.5)) if row else float(peri)
    kind = "row front+back eaves (½ peri)" if row else "full peri eaves"
    return lf, f"Eave lf ≈ {kind} {lf:g} (peri proxy {peri:g})."


def _apply_envelope_qty(job: str, items: list, rc: Optional[dict]) -> list:
    """Engine-owned qtys for exterior/masonry envelope lines (takeoff-friendly).

 Qwen often emits qty=1 / package with the mid rate as the total. Rewrite to
 card unit + proxy qty from living sf / stories / perimeter.
 """
    if not rc or not items:
        return items
    living = _parse_living_sf(job)
    if not living:
        return items
    peri = _perimeter_lf_proxy(job, float(living))
    stories = _parse_stories(job) or 1.0
    siding_sf, siding_note = _siding_wall_sf(job, float(living))
    eave_lf, eave_note = _eave_lf_proxy(job, float(living))
    stucco_sf = _envelope_named_sf(job, "stucco") or 80.0
    foundation_sf = _envelope_named_sf(job, "waterproof", "dampproof", "foundation") or round(peri * 3.0)
    brick_sf = _envelope_named_sf(job, "repoint", "brick", "masonry") or 50.0

    specs = (
        (
            r"siding",
            ("install vinyl or fiber-cement siding", "siding"),
            siding_sf,
            siding_note,
        ),
        (
            r"fascia|soffit",
            ("replace fascia / soffit", "fascia"),
            eave_lf,
            f"Fascia/soffit: {eave_note}",
        ),
        (
            r"stucco",
            ("exterior stucco repair", "stucco"),
            stucco_sf,
            f"Envelope qty: stucco {stucco_sf:g} sf (named sf or default bump-out).",
        ),
        (
            r"waterproof|dampproof",
            ("foundation waterproofing", "dampproof"),
            foundation_sf,
            f"Envelope qty: foundation waterproof ≈ {foundation_sf:g} sf (named or peri×3 ft band).",
        ),
        (
            r"repoint|masonry repair",
            ("repoint brick", "masonry repair"),
            brick_sf,
            f"Envelope qty: repoint {brick_sf:g} sf (named or default pier).",
        ),
    )

    out: list = []
    for row in items:
        desc = str((row or {}).get("description") or "")
        dlow = desc.lower()
        matched = False
        for pat, needles, qty, note in specs:
            if not re.search(pat, dlow, re.I):
                continue
            # skip rebuild pier / cut opening — different unit (each)
            if re.search(r"rebuild masonry|cut\s*/\s*patch masonry|pier\b", dlow, re.I):
                break
            # Engine owns envelope qty whenever the line is present (Qwen lf/sf often wrong).
            # Explicit named sf/lf in the job already folded into qty via _envelope_named_sf /
            # perimeter proxy; do not keep Qwen's living-sf-as-gutter-lf mistakes.
            card = _card_find(rc, *needles)
            if not card:
                break
            out.append(_rewrite_envelope_row(row, card, float(qty), note))
            matched = True
            break
        if not matched:
            out.append(row)
    return out


def _job_says_paint(job: str) -> bool:
    """True only when the job names paint — finish/trim-out is not a paint ask.

 A 'No A, B, C, or paint work' list does not count as a paint ask.
 """
    return _scope.parse_scope_flags(job or "").wants_paint


def _strip_unasked_paint(job: str, items: Optional[list]) -> Optional[list]:
    if not items or _job_says_paint(job):
        return items
    return [r for r in items if not _is_paint_work_row(r)]


def _ensure_drop_ceiling_line(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """Map drop, suspended, acoustic, and ceiling tiles to the existing card line.

 Quantity is the room floor. No room size leaves the line off. The sheet note holds it.
 """
    if not rc or not _paint_mat.job_has_drop_ceiling(job):
        return items
    out = [
        row for row in (items or [])
        if "suspended 2x4 ceiling" not in str((row or {}).get("description") or "").lower()
    ]
    room = _paint_mat.drop_ceiling_room(job)
    if not room:
        return out
    card = _card_find_exact(rc, "Suspended 2x4 ceiling tiles + light lens") or _card_find(
        rc, "suspended 2x4 ceiling"
    )
    if not card:
        return out
    area = round(float(room[0]) * float(room[1]), 2)
    out.append(_line(card, area))
    return out


def _ensure_paint_ceiling(job: str, items: list, rc: Optional[dict]) -> list:
    """When the job says paint, keep a paint-ceiling card line. Trim-out alone does not."""
    if not rc:
        return items
    if not _paint_mat.wants_ceiling_paint(job):
        return [
            row for row in (items or [])
            if "paint ceiling" not in str((row or {}).get("description") or "").lower()
        ]
    if not _job_says_paint(job):
        return items
    if _items_have(items, r"paint ceiling"):
        # normalize qty to living sf if broken
        living = _parse_living_sf(job)
        if not living:
            return items
        out = []
        for row in items:
            d = str((row or {}).get("description") or "").lower()
            if "paint ceiling" in d and _is_envelope_package_qty(row):
                card = _card_find(rc, "paint ceiling")
                if card:
                    out.append(
                        _rewrite_envelope_row(
                            row,
                            card,
                            float(living),
                            f"Paint ceiling qty = living {living:g} sf.",
                        )
                    )
                    continue
            out.append(row)
        return out
    living = _parse_living_sf(job)
    if not living:
        return items
    card = _card_find(rc, "paint ceiling")
    if not card:
        return items
    row = _line(
        card,
        float(living),
        extra_notes=f"Pinned — finish paint scoped; ceiling qty = living {living:g} sf.",
    )
    return list(items) + [row]



# golden miss (TEST Ed Basement Drop Ceiling, +$N): Qwen sometimes reads small drywall
# patch lines on a job that already hangs and finishes the walls. The hang covers the patching.
_JOB_ASKS_PATCH = re.compile(r"\bpatch(?:es|ed|ing)?\b|\bholes?\b", re.I)


def _is_small_patch_line(row: dict) -> bool:
    desc = str((row or {}).get("description") or "").lower()
    return _is_patch_small_hole_row(row) or (
        "small drywall patch" in desc and ("first hole" in desc or "additional hole" in desc)
    )


def _drop_patch_lines_under_full_hang(job: str, items: Optional[list]) -> Optional[list]:
    """A full sheetrock hang/finish line covers small patches on the same job.

 Drops the small-patch lines (first hole, each additional hole, Patch drywall small hole)
 only when a priced full hang/finish row is on the board and the job text never asks for
 a patch or holes. Patch-only visits, access holes, and a stated patch area keep their lines.
 """
    if not items or _JOB_ASKS_PATCH.search(job or ""):
        return items
    def _priced_qty(row: dict) -> float:
        try:
            return float((row or {}).get("quantity") or 0)
        except (TypeError, ValueError):
            return 0.0

    has_hang = any(
        _is_hang_sheetrock_row(r) and _priced_qty(r) > 0
        and str((r or {}).get("status") or "").upper() != "HOLD"
        for r in items
    )
    if not has_hang:
        return items
    kept = [r for r in items if not _is_small_patch_line(r)]
    if len(kept) != len(items):
        _LOG.info("dropped %d small patch line(s) under a full sheetrock hang", len(items) - len(kept))
    return kept

def apply_package_rules(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """Basement / whole-floor template: six buckets. Soffit folds into framing + sheetrock."""
    if not rc:
        return items
    scoped = _profile_scope_hold(job, rc)
    if scoped:
        return scoped
    pid = str(rc.get("profile") or "general")
    kind = str(rc.get("kind") or "")
    package_job = pid == "full_home" or _is_package_allowance_job(job, items)
    if pid != "full_home" and not package_job:
        missing = _missing_template_hold(job, rc)
        if missing:
            return missing
    if _should_apply_paint_punch(job, rc) and _paint_punch_is_standalone(job):
        priced = _paint_punch_items(job, rc)
        return priced or []
    takeoff = _paint_industry_takeoff(job, rc)
    if takeoff:
        return takeoff
    # Kitchen menu invent is retired. Named tasks only.
    if pid == "full_home" or (kind == "philadelphia_market" and package_job):
        extra = list(items or [])
        if pid == "full_home" and _is_full_home_systems_only(job):
            extra = [r for r in extra if not _is_systems_only_dropped_row(r)]
        extra = _apply_full_home_cleanout_rules(job, extra, rc)
        extra = _apply_living_sf_qty(job, extra, rc)
        extra = _apply_sheetrock_qty(job, extra, rc)
        extra = _apply_envelope_qty(job, extra, rc)
        extra = _ensure_paint_ceiling(job, extra, rc)
        extra = _strip_room_size_hold(extra, job)
        extra = _cap_spot_patch_day_qty(extra)
        extra = _apply_flooring_industry_guards(job, extra)
        extra = _lab_kitchen_mid_normalize(_apply_full_home_kitchen_guards(job, extra, rc))
        extra = [r for r in (extra or []) if not _is_kitchen_included_trim_row(r)]
        extra = _apply_soft_cost_opt_ins(job, extra, rc)
        if not _full_home_cleanout_tier(job, extra) and not _job_refuses_cleanout(job or ""):
            extra = _attach_dump_fee(job, extra, rc)
        extra = _strip_unasked_fixture_trim_invent(job, extra)
        extra = _pin_mentioned_each_lines(job, extra, rc)
        extra = _strip_unasked_fixture_trim_invent(job, extra)
        extra = _ensure_named_kitchen_sink(job, extra, rc)
        extra = _apply_whole_house_finish(job, extra, rc)
        extra = _collapse_finish_electric_family(job, extra)
        extra = _collapse_finish_plumbing_family(extra)
        extra = _strip_unasked_paint(job, extra)
        extra = _apply_appliance_hookups(job, extra, rc)
        extra = _pin_formula_card_prices(extra, rc)
        extra = _drop_kitchen_faucet_beside_sink(extra, rc)
        extra = _guard_door_unit_lines(job, extra, rc)
        extra = _scrub_banned_board_words(extra)
        extra = _apply_baseboard_line(job, extra, rc)
        extra = _apply_door_casing_line(job, extra, rc)
        return extra
    if not items:
        pinned = _apply_appliance_hookups(job, [], rc)
        pinned = _pin_formula_card_prices(pinned, rc)
        # Empty seed is the normal path. Keep going for basement/area templates.
        if pinned and not _is_area_reno(job) and not _reno_floor_sf(job):
            items = pinned
        elif pinned:
            items = pinned
        else:
            items = []
        if any(
            _job_wants_living_sf(job, kind)
            for kind in ("roof", "roof_coat", "repipe", "rewire")
        ):
            items = _apply_living_sf_qty(job, list(items or []), rc)
        if items and not _is_area_reno(job) and not _reno_floor_sf(job):
            return items
    floor_sf = _reno_floor_sf(job)
    if not floor_sf:
        if _is_area_reno(job) and not package_job:
            return [
                {
                    "description": "HOLD — need room size (e.g. 34x16 feet)",
                    "quantity": 1,
                    "unit": "ls",
                    "unit_price": 0.0,
                    "total": 0.0,
                    "notes": "Finished basement/reno: write 20x35 or 34x16 in feet. Could not parse size.",
                }
            ]
        extra = list(items)
        job_l = (job or "").lower()
        if _job_asks_lvp(job):
            already = any("lvp" in str((row or {}).get("description") or "").lower() for row in extra)
            lvp = _card_find(rc, "lvp")
            area = _lvp_floor_area(job)
            if lvp and area and not already:
                extra.append(_line(lvp, area, description="Floors — LVP"))
        if _job_wants_hang_sheetrock(job):
            extra = _apply_sheetrock_qty(job, extra, rc)
        extra = _apply_paint_rule(job, extra, rc)
        extra = _cap_spot_patch_day_qty(extra)
        extra = _apply_flooring_industry_guards(job, extra)
        extra = _apply_full_home_kitchen_guards(job, extra, rc)
        extra = _apply_soft_cost_opt_ins(job, extra, rc)
        extra = _attach_dump_fee(job, extra, rc)
        extra = _apply_appliance_hookups(job, extra, rc)
        if any(
            _job_wants_living_sf(job, kind)
            for kind in ("roof", "roof_coat", "repipe", "rewire")
        ):
            extra = _apply_living_sf_qty(job, extra, rc)
        return extra
    job_l = job.lower()
    parsed = _parse_room_ft(job)
    width, length = parsed if parsed else (0.0, 0.0)
    height = 8.0
    peri = 2 * (width + length) if width and length else 0.0
    wall_lf, wall_note = wall_lf_for_job(peri, job)
    wall_sf = wall_lf * height
    extra_studs, extra_sheets = _soffit_extras(floor_sf)
    has_soffit = "soffit" in job_l
    soffit_sf = (extra_studs * (16.0 / 12.0) * height) * 0.35 if has_soffit else 0.0
    frame_sf = wall_sf + soffit_sf
    rock_sf = wall_sf + floor_sf + (extra_sheets * 32.0 if has_soffit else 0.0)
    if _paint_mat.job_has_drop_ceiling(job):
        wall_only = _paint_mat.drop_ceiling_wall_sf(job)
        if wall_only:
            wall_sf = wall_only
            rock_sf = wall_only

    doors = doors_for_install_or_paint(job_l)
    windows = _job_count(job_l, r"(\d+)\s*(?:small\s+)?windows")
    recs, gfci_n, switches, cans = elec_labor_qtys(job)
    if not recs and not gfci_n:
        recs = _job_count(job_l, r"(\d+)\s*(?:recs|receptacles|outlets)")
    if not cans:
        cans = count_can_lights(job_l)
    if not switches:
        switches = _job_count(job_l, r"(\d+)\s*switches")
    switches = single_pole_switch_qty(job, rc, switches)

    out: list[dict] = []

    if "basement" in job_l:
        frame_item = _card_find(rc, "frame basement wall") or _card_find(rc, "frame interior partition")
    else:
        frame_item = _card_find(rc, "frame interior partition") or _card_find(rc, "frame basement wall")
    batt = _card_find(rc, "batt insulation")
    if frame_item:
        note = wall_note
        if has_soffit:
            note += f" Soffit in scraps: +{extra_studs} studs, not a separate soffit line."
        out.append(_line(frame_item, round(frame_sf, 1), extra_notes=note))
    if batt:
        out.append(_line(batt, round(wall_sf, 1), extra_notes="Batts on their own line. Insulation by owner."))

    rec_item = _card_find(rc, "add new receptacle") or _card_find(rc, "add new outlet")
    gfci_item = _card_find(rc, "gfci")
    can_item = (
        _card_find(rc, "recessed wafer")
        or _card_find(rc, "wafer")
        or _card_find(rc, "puck light")
        or _card_find(rc, "recessed can")
    )
    sw_item = _card_find(rc, "add new switch")
    if recs and rec_item:
        out.append(_line(rec_item, recs))
    if gfci_n and gfci_item:
        out.append(_line(gfci_item, gfci_n))
    if cans and can_item:
        out.append(_line(can_item, cans))
    if switches and sw_item:
        out.append(_line(sw_item, switches))

    rock_item = (
        _card_find(rc, "1/2 inch sheetrock")
        or _card_find(rc, "hang and finish drywall")
        or _card_find(rc, "hang 1/2")
    )
    if rock_item:
        note = "Walls + ceiling. Drywall sf, not floor sf."
        if has_soffit:
            note += f" Soffit: +{extra_sheets} sheets folded in, no separate soffit line."
        out.append(_line(rock_item, round(rock_sf, 1), extra_notes=note))

    if "epoxy" in job_l:
        epoxy = _card_find(rc, "epoxy")
        if epoxy:
            out.append(_line(epoxy, floor_sf))
    elif _job_asks_lvp(job):
        lvp = _card_find(rc, "lvp")
        if lvp:
            # "1,200 sq ft house … whole house": the dwelling sf, never the "200" the area reader takes (Ed 8:36 PM)
            out.append(_line(lvp, _lvp_house_throughout_sf(job) or floor_sf))

    has_base = bool(re.search(r"baseboard|3-1/4|3-14|3\.25", job_l))
    door_item = (
        _card_find(rc, "pre-hung interior door install")
        or _card_find(rc, "pre-hung interior")
        or _card_find(rc, "prehung interior")
        or _card_find(rc, "install prehung interior door")
    )
    if doors and _slab_doors(job_l):
        slab = _card_find(rc, "hang interior door slab")
        if slab:
            out.append(_line(slab, doors))
    elif doors and door_item and (installing_prehung_doors(job) or _job_asks_new_or_prehung_doors(job)):
        # P5: a prehung only when the job says new / replace / prehung / install doors.
        # "Door casing on 4 doors" is casing, not 4 prehungs.
        out.append(
            _line(
                door_item,
                doors,
                extra_notes=f"{doors} prehung doors (set and case). Casing and knob included.",
            )
        )

    base_item = _card_find(rc, "install baseboard")
    if base_item and has_base:
        out.append(_line(base_item, wall_lf, extra_notes=f"{wall_lf:.0f} lf 3-1/4 base"))

    casing_item = _card_find(rc, "install casing")
    # Unsized "install N windows": exact labor line, else the first sized replacement (small).
    win_item = (
        _card_find(rc, "pre-hung windows")
        or _card_find_exact(rc, "Install pre-hung window (labor)")
        or _card_find_exact(rc, "Install replacement window (labor)")
        or _card_find(rc, "replacement window —")
        or _card_find(rc, "pre-hung window —")
    )
    installing_windows = bool(re.search(r"\binstall(?:ing)?\s+(?:\d+\s+)?windows?\b", job_l))
    if windows and installing_windows and win_item:
        out.append(_line(win_item, windows))
    elif windows and casing_item and _window_trim_explicit_lf(job) is None:
        win_lf = windows * 21
        out.append(_line(casing_item, win_lf, extra_notes=f"{windows} windows × 21 lf casing."))

    if _job_says_paint(job) or re.search(r"\bpaint\b", job_l):
        walls_card = _card_find(rc, "paint interior walls")
        ceil_card = _card_find(rc, "paint ceiling")
        if walls_card and wall_sf:
            out.append(_line(walls_card, wall_sf, extra_notes="Do not use the 10x12 room package."))
        if ceil_card and floor_sf and _paint_mat.wants_ceiling_paint(job):
            out.append(_line(ceil_card, floor_sf, extra_notes="Do not use the 10x12 room package."))
    # P1: one prime line. The rock card ("+ PVA prime") already primes the rock it hangs;
    # a separate prime line only when no rock line is on the board.
    if re.search(r"\bprime\b", job_l) and not any(_is_hang_sheetrock_row(r) for r in out):
        prime = _card_find(rc, "prime new drywall")
        if prime:
            out.append(_line(prime, round(rock_sf, 1)))

    keep_extra = re.compile(
        r"\bbathrooms?\b|\bbath\b|\bkitchen\b|\btoilet\b|\bvanity\b|\bfaucet\b|\btub\b|\bshower\b",
        re.I,
    )
    skip = re.compile(
        r"living area|32x35|frame|framing|sheetrock|drywall|soffit|epoxy|lvp|"
        r"paint|prime|caulk|baseboard|casing|trim|prehung|pre-hung|door|"
        r"recessed can|recessed wafer|wafer|puck light|receptacle|outlet|switch|electrical|insulation|batt|"
        r"dump|haul",
        re.I,
    )
    for row in items:
        desc = str(row.get("description") or "")
        if re.search(r"living area|32x35", desc, re.I):
            continue
        if keep_extra.search(desc) and not skip.search(desc):
            out.append(row)
        elif keep_extra.search(desc) and re.search(r"toilet|vanity|faucet|\btub\b|kitchen|\bbath\b", desc, re.I):
            if not re.search(r"frame|sheetrock|paint|electrical|trim", desc, re.I):
                out.append(row)

    out = _cap_spot_patch_day_qty(out)
    out = _apply_flooring_industry_guards(job, out)
    out = _apply_soft_cost_opt_ins(job, out, rc)
    out = _attach_dump_fee(job, out, rc)

    for row in out:
        try:
            row["total"] = round(float(row["total"]), 2)
            row["unit_price"] = round(float(row["unit_price"]), 2)
        except (TypeError, ValueError, KeyError):
            pass
    return out or items


_apply_package_rules_impl = apply_package_rules


def _run_pricing_step(out: Optional[list], label: str, fn) -> list:
    """Run one post-rule step. A failure keeps the board and adds a HOLD.

 Each step is caught on its own so one error does not skip the rest,
 and the miss is logged instead of a silent pass.
 """
    try:
        return list(fn(out) or [])
    except Exception as exc:
        _LOG.exception("pricing step failed: %s", label)
        held = list(out or [])
        # Description survives _apply_customer_notes_only, which blanks notes.
        detail = f"{type(exc).__name__}: {exc}"
        held.extend(_hold_rows(f"{label} failed ({detail})", notes=detail))
        return held


def _job_asks_wet_board(job: str) -> bool:
    """Hardie / cement board, after a plain no/without/skip on that ask."""
    text = job or ""
    ask = r"hardie\s*backer|hardiebacker|\bhardie\b|cement\s*board|cementboard"
    if not re.search(ask, text, re.I):
        return False
    cleaned = re.sub(
        r"\b(?:no|not|without|skip)\s+(?:the\s+)?(?:" + ask + r")\b",
        " ",
        text,
        flags=re.I,
    )
    return bool(re.search(ask, cleaned, re.I))


_WET_BOARD_OTHER_TRADE = re.compile(
    r"\b(?:paint\w*|lvp|lvt|carpet|hardwood|laminate|roof|living|house|home|floor\s+tile)\b",
    re.I,
)


def _wet_board_sf(job: str) -> Optional[float]:
    """Square feet stated next to a Hardie / cement-board ask. None if the job never says a size."""
    text = job or ""
    patterns = (
        (r"(\d+(?:\.\d+)?)\s*(?:sq\.?\s*ft|sqft|sf)\s+of\s+(?:hardie|cement\s*board|cementboard)", None),
        (r"(?:hardie\s*backer|hardiebacker|\bhardie\b|cement\s*board|cementboard)([^.;!?\n]{0,40}?)(\d+(?:\.\d+)?)\s*(?:sq\.?\s*ft|sqft|sf)", 1),
        (r"(\d+(?:\.\d+)?)\s*(?:sq\.?\s*ft|sqft|sf)([^.;!?\n]{0,24}?)(?:hardie|cement\s*board|cementboard)", 2),
    )
    for sent in _SENTENCE_SPLIT_RE.split(text):
        for pat, gap_grp in patterns:
            for match in re.finditer(pat, sent, re.I):
                if gap_grp is not None and _WET_BOARD_OTHER_TRADE.search(match.group(gap_grp)):
                    continue
                num_grp = 2 if gap_grp == 1 else 1
                return float(match.group(num_grp))
    return None


def _job_asks_shower_pan(job: str) -> bool:
    """Shower pan / receptor / shower base. A tub-faucet swap alone is not a pan."""
    text = job or ""
    ask = r"shower\s+pan|\breceptor\b|shower\s+base"
    if not re.search(ask, text, re.I):
        return False
    cleaned = re.sub(
        r"\b(?:no|not|without|skip)\s+(?:the\s+)?(?:" + ask + r")\b",
        " ",
        text,
        flags=re.I,
    )
    return bool(re.search(ask, cleaned, re.I))


def _ensure_wet_close_in_lines(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """Cement board (Hardie) and shower pan on General and Full home. No invented square feet."""
    if not rc or _is_hold_items(items) and _is_hold_only_board(items):
        return items
    out = list(items or [])
    if _job_asks_wet_board(job):
        card = _card_find(rc, "cement board")
        qty = _wet_board_sf(job)
        if card and qty:
            hits = [
                i for i, row in enumerate(out)
                if re.search(r"cement board|hardie", str(row.get("description") or ""), re.I)
            ]
            if hits:
                out[hits[0]] = _pin_row_to_card(out[hits[0]], card, qty)
            else:
                out.append(_line(card, qty))
        elif card and not any(
            str(row.get("description") or "").startswith("HOLD —")
            and re.search(r"hardie|cement", str(row.get("description") or ""), re.I)
            for row in out
        ):
            out.extend(_hold_rows(
                "need Hardie/cement sf",
                "Need Hardie or cement board square feet to price.",
            ))
    if _job_asks_shower_pan(job):
        card = _card_find(rc, "shower pan") or _card_find(rc, "receptor")
        if card:
            hits = [
                i for i, row in enumerate(out)
                if re.search(r"shower\s+pan|\breceptor\b", str(row.get("description") or ""), re.I)
                and not _is_tub_shower_faucet_row(row)
            ]
            if hits:
                out[hits[0]] = _pin_row_to_card(out[hits[0]], card, 1.0)
            else:
                out.append(_line(card, 1))
    return out


def _ensure_room_size_flooring(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """LVP from room L×W, Tile walls from stated wall sf, tub and surround each.

 Living / whole-house LVP stays on `_ensure_scoped_living_flooring`.
 Wall-tile asks use Tile walls, not Shower / tub surround tile.
 A glue-up surround is one each per surround, not $/sf tile. The same
 room named twice is one surround. A new tub plus that surround is the
 tub-and-surround kit, and the glue-up line is not stacked on that ask.
 A set-only tub in another room still prices, one each per tub.
 A card with no kit row does not fall back to the glue-up price.
 """
    if not rc or _is_hold_only_board(items):
        return items
    out = list(items or [])
    if _job_asks_lvp(job) and not _job_scopes_living_floor(job):
        area = _lvp_floor_area(job)
        if not area and not _size_is_opening_only(raw_job_text(job or "")):
            # One sized room the floor reader does not take ("Closet 3' x 4'.", "Pantry 4' x 5'.", "Mudroom 4' x 5'."):
            # that room, as Shop reads it (5:36 PM, answer 1; review of 31cb601, item 3).
            one = [a for _n, a in _sized_rooms(lvp_reader_text(raw_job_text(job or ""))) if a]
            if len(one) == 1:
                area = float(one[0])
        lvp = _card_find(rc, "lvp")
        already = any(
            re.search(r"\blvp\b|luxury vinyl", str(row.get("description") or ""), re.I)
            for row in out
        )
        if lvp and area and not already:
            out.append(_line(lvp, area, description=str(lvp.get("item") or "Floors — LVP")))
    out = _append_floor_tile_ask(job, out, rc)
    out = _append_surround_tile_ask(job, out, rc)
    wall_ask = _job_asks_tile_walls(job)
    if wall_ask and _job_asks_floor_tile(job) and not _parse_tile_walls_sf(job):
        wall_ask = False
    if wall_ask:
        stated = _parse_tile_walls_sf(job)
        old_qty = None
        for row in out:
            if not _is_surround_tile_row(row):
                continue
            try:
                old_qty = float(row.get("quantity") or 0) or None
            except (TypeError, ValueError):
                old_qty = None
            break
        qty = stated or old_qty
        card = _card_find(rc, "tile walls")
        if card and qty:
            out = [row for row in out if not _is_surround_tile_row(row)]
            hits = [
                i for i, row in enumerate(out)
                if re.search(r"\btile walls\b", str(row.get("description") or ""), re.I)
            ]
            if hits:
                out[hits[0]] = _line(card, qty)
            else:
                out.append(_line(card, qty))
    kit_n = _tub_and_surround_kit_count(job)
    glue_n = _glue_up_surround_count(job)
    if glue_n == 0:
        out = [
            row for row in out
            if not re.search(
                r"install glue-up shower/tub surround kit|install tub/shower surround",
                str(row.get("description") or ""),
                re.I,
            )
        ]
    out = _append_each_or_hold(out, rc, _TUB_AND_SURROUND_KIT, kit_n)
    set_n = _set_only_count(job)
    out = _append_each_or_hold(out, rc, _TUB_SET_ONLY, set_n)
    if glue_n:
        card = _card_find_exact(rc, _GLUE_UP_SURROUND)
        if card:
            out = _set_each_line(out, card, glue_n)
    return out


def _hold_missing_card_line(name: str) -> dict:
    """The ask is real and this card has no row for it. Do not drop it."""
    return {
        "description": f"HOLD — missing {name} on this card",
        "quantity": 1,
        "unit": "ls",
        "unit_price": 0.0,
        "total": 0.0,
        "notes": f"Need {name} on this rate card.",
    }


def _append_each_or_hold(out: list, rc: dict, name: str, qty: float) -> list:
    """Price the card row, or hold when this card does not have it."""
    if not qty:
        return out
    card = _card_find_exact(rc, name)
    if card:
        return _set_each_line(out, card, qty)
    hold = f"HOLD — missing {name} on this card"
    if any(str(row.get("description") or "") == hold for row in out):
        return out
    out.append(_hold_missing_card_line(name))
    return out


def _set_each_line(out: list, card: dict, qty: float) -> list:
    """One card row for this each-item. Quantity is the number of asks."""
    name = str(card.get("item") or "").strip().lower()
    hits = [
        i for i, row in enumerate(out)
        if str(row.get("description") or "").strip().lower() == name
    ]
    line = _line(card, qty)
    if hits:
        out[hits[0]] = line
        return out
    out.append(line)
    return out


_PLAIN_TILE_SF = re.compile(
    r"(\d[\d,]*(?:\.\d+)?)\s*(?:sf|sq\.?\s*ft|square\s+feet)(?:\s+living)?\s+(?:of\s+)?(?:new\s+)?"
    r"(?:ceramic\s+|porcelain\s+)?tiles?\b",
    re.I,
)
_NOT_FLOOR_TILE = re.compile(r"\b(?:walls?|backsplash|surround|shower|tub|ceiling|removal|remove|tear)\b", re.I)


def _stated_plain_tile_sf(job: str) -> Optional[float]:
    """"400 sf of LVP and 50 sf of tile" → 50 sf of floor tile.

 A plain "N sf of tile" whose clause names no wall, backsplash, shower, surround, ceiling, or
 removal is floor tile. Separate stated areas add.
 """
    total = 0.0
    for m in _PLAIN_TILE_SF.finditer(job or ""):
        clause_start = max((job or "").rfind(sep, 0, m.start()) for sep in (".", ";", "\n", " and "))
        clause_end_candidates = [i for i in ((job or "").find(sep, m.end()) for sep in (".", ";", "\n", " and ")) if i >= 0]
        clause = (job or "")[clause_start + 1: min(clause_end_candidates) if clause_end_candidates else None]
        if _NOT_FLOOR_TILE.search(clause):
            continue
        total += float(m.group(1).replace(",", ""))
    return total or None


def _append_floor_tile_ask(job: str, out: list, rc: dict) -> list:
    """Floor tile is its own ask. No square feet → HOLD, never a made-up area.

 A glue-up surround on the same job does not stand in for the floor. A plain stated
 "N sf of tile" is floor tile at that area; with no floor-tile line on the card
 it is a HOLD, never an invented rate.
 """
    if not _job_asks_floor_tile(job):
        plain = _stated_plain_tile_sf(job)
        if not plain or any(re.search(r"\btile\b", str(row.get("description") or ""), re.I) for row in out):
            return out
        card = _card_find(rc, "ceramic / porcelain floor tile") or _card_find(rc, "floor tile")
        if card:
            out.append(_line(card, plain))
        else:
            out.extend(_hold_rows("floor tile named; no floor-tile line on this card",
                                  notes=f"{plain:g} sf of tile stated. Ed sets the rate."))
        return out
    if any(re.search(r"floor tile", str(row.get("description") or ""), re.I) for row in out):
        return out
    qty = floor_tile_sf(job)                    # Ed 2:11 PM: the same sf Shop buys for
    if qty:
        card = _card_find(rc, "ceramic / porcelain floor tile") or _card_find(rc, "floor tile")
        if card:
            out.append(_line(card, qty))
        return out
    if any(
        str(row.get("description") or "").startswith("HOLD —")
        and re.search(r"floor", str(row.get("description") or ""), re.I)
        for row in out
    ):
        return out
    out.append(_hold_need_area_sf("bath floor"))
    return out


_SURROUND_TILE = "Shower / tub surround tile (labor)"
SURROUND_ESTIMATE_SF = 60.0
SURROUND_ESTIMATE_SUFFIX = " — 60 sf estimated (standard 5 ft alcove), confirmed at walkthrough"


def _append_surround_tile_ask(job: str, out: list, rc: dict) -> list:
    """One tiled surround. A glue-up surround in another clause stays on the glue-up line.

 No surround square feet → the 60 sf alcove estimate, marked for the walkthrough.
 """
    clauses = [clause for clause in _clause_list(job or "") if _clause_is_surround_tile_ask(clause)]
    if not clauses:
        return out
    if any(_is_surround_tile_row(row) for row in out):
        return out
    qty = None
    for clause in clauses:
        qty = _parse_shower_wall_tile_sf(clause)
        if qty:
            break
    if qty:
        card = _card_find_exact(rc, _SURROUND_TILE)
        if card:
            out.append(_line(card, qty))
        return out
    # (the surround shortcut): no stated sf prices a standard 5 ft alcove surround, about 60 sf,
    # marked for the walkthrough. A stated sf still wins. This replaced the "need surround sf" HOLD.
    card = _card_find_exact(rc, _SURROUND_TILE)
    if card:
        row = _line(card, SURROUND_ESTIMATE_SF)
        row["description"] = f"{row['description']}{SURROUND_ESTIMATE_SUFFIX}"
        out.append(row)
        return out
    out.append(_hold_need_area_sf("surround"))  # a card with no surround-tile line still asks
    return out


def _stated_frame_lf_any(text: str) -> Optional[float]:
    """The shared stated frame length (job_counts.stated_frame_lf), on any job."""
    try:
        from job_counts import stated_frame_lf
    except Exception:
        return None
    return stated_frame_lf(text or "")


def _typed_new_wall_lf(text: str) -> Optional[float]:
    """ (ET round on 91e1781): the job reader writes "Frame and hang drywall on a new 12 ft wall." as "Frame. hang
 drywall on a new 12 ft wall.", which names no new wall. The typed job's measured new-wall asks still state the length
 (the same text the length HOLD and the Shop read)."""
    cur = _CURRENT_TYPED_JOB.get()
    if not cur or cur == text:
        return None
    try:
        from job_counts import stated_new_wall_lf
    except Exception:
        return None
    return stated_new_wall_lf(cur)


def _stated_partition_frame_sf(job: str) -> Optional[float]:
    """Stated frame/reframe lf of wall × height. Default height is 8 ft.

 Room size (5x8) is not a wall height. Frame lf must not become baseboard lf.
 """
    text = job or ""
    if not re.search(r"\b(?:re)?fram(?:e|ing|ed)\b", text, re.I):
        # Ed card (Nov 29 2026): a named new wall by its stated length ("build a new 10 lf wall", "put up a
        # new 12 ft wall") frames like "frame walls": stated lf x 8 ft on the partition line.
        lf = _stated_frame_lf_any(text) or _typed_new_wall_lf(text)
        return round(lf * 8.0, 2) if lf else None
    unit = r"(?:lf|lin(?:ear)?\.?\s*(?:ft|feet))"
    frame = r"(?:re)?fram(?:e|ing|ed)"
    wall = r"(?:walls?|partitions?|studs?)"
    match = re.search(
        rf"\b{frame}\b[^.]{{0,60}}?(\d+(?:\.\d+)?)\s*{unit}\b[^.]{{0,40}}?\b{wall}\b|"
        rf"\b{wall}\b[^.]{{0,40}}?(\d+(?:\.\d+)?)\s*{unit}\b[^.]{{0,40}}?\b{frame}\b|"
        rf"(\d+(?:\.\d+)?)\s*{unit}\b[^.]{{0,40}}?\b{frame}\b[^.]{{0,30}}?\b{wall}\b",
        text,
        re.I,
    )
    if not match:
        # any job that states a frame length ("Frame walls around 120LF") gets
        # the partition framing labor at stated lf x 8 ft (was framing-only jobs, ).
        lf = _stated_frame_lf_any(text) or _typed_new_wall_lf(text)
        if not lf:
            return None
        return round(lf * 8.0, 2)
    lf = float(next(group for group in match.groups() if group))
    try:
        from job_counts import with_other_new_walls

        lf = with_other_new_walls(text, lf, match.start()) or lf      #: "Reframe 8 lf of... and the 10 lf kitchen wall." is 18
    except Exception:
        pass
    window = text[max(0, match.start() - 48): match.end() + 48]
    height_match = re.search(
        r"(\d+(?:\.\d+)?)\s*(?:ft|feet|')\s*(?:high|tall)\b|"
        r"\b(?:height|ceiling)\s*(?:of\s+|is\s+)?(\d+(?:\.\d+)?)\s*(?:ft|feet|')",
        window,
        re.I,
    )
    height = 8.0
    if height_match:
        raw = next(group for group in height_match.groups() if group)
        height = float(raw) or 8.0
    if height <= 0:
        height = 8.0
    return round(lf * height, 2)


def _stated_recessed_count(job: str) -> int:
    """N recessed / recess / can / wafer / puck / pot lights. Bare singular install is 1."""
    text = job or ""
    already = count_can_lights(text)
    if already:
        return int(already)
    if re.search(
        rf"\b(?:install(?:ing)?|add(?:ing)?|new|put\s+in)\b.{{0,40}}\b(?:a\s+|an\s+|one\s+|the\s+)?(?:new\s+)?{CAN_LIGHT}",
        text,
        re.I,
    ):
        return 1
    return 0


def _stated_switch_count(job: str) -> int:
    """N switches with install/add/new/change/replace/swap. Singular verb is 1.

 Switch plates are covers, not switches ("Replace 6 switch plates"; ).
 """
    text = strip_outlet_cover_text(job or "")
    verb = r"(?:install(?:ing)?|add(?:ing)?|new|change|replace|swap(?:ping)?)"
    word = r"(?:(?:rocker|decora(?:tor)?|toggle)\s+)?switch(?:es)?"
    numbered = re.search(
        rf"(?:{verb})\s+(?:out\s+)?(?:the\s+)?(\d+)\s+(?:new\s+)?{word}\b|"
        rf"(\d+)\s+(?:new\s+)?{word}\b.{{0,24}}(?:{verb})|"
        rf"(?:{verb}).{{0,40}}(\d+)\s+(?:new\s+)?{word}\b",
        text,
        re.I,
    )
    if numbered:
        raw = next(group for group in numbered.groups() if group)
        return int(raw)
    if re.search(
        rf"\b(?:{verb})\s+(?:a\s+|the\s+|one\s+)?(?:new\s+)?{word}\b",
        text,
        re.I,
    ):
        return 1
    return 0


def _ensure_named_bath_punch_lines(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """Frame lf, recessed lights, and switches when the job names them.

 Towel bars, medicine-cabinet install, vanity light bars, and subfloor
 are separate ensures on the package-rules wrapper.
 """
    if not rc or _is_hold_items(items):
        return items
    out = list(items or [])

    def _has(pattern: str) -> bool:
        return any(
            re.search(pattern, str((row or {}).get("description") or ""), re.I)
            for row in out
        )

    frame_sf = _stated_partition_frame_sf(job)
    if frame_sf and _has(r"frame interior partition|frame basement wall"):
        # a framing line from another source takes the stated length; no second line.
        for row in out:
            if re.search(r"frame interior partition|frame basement wall", str((row or {}).get("description") or ""), re.I):
                row["quantity"] = frame_sf
                try:
                    row["total"] = round(float(row.get("unit_price") or 0) * float(frame_sf), 2)
                except (TypeError, ValueError):
                    pass
                break
    elif frame_sf:
        if re.search(r"\bbasement\b", job or "", re.I):
            card = _card_find(rc, "frame basement wall") or _card_find(rc, "frame interior partition")
        else:
            card = _card_find(rc, "frame interior partition")
        if card:
            out.append(_line(card, frame_sf))

    lights = _stated_recessed_count(job)
    if lights and not _has(r"recessed wafer|puck light|recessed can"):
        card = (
            _card_find(rc, "recessed wafer")
            or _card_find(rc, "puck light")
            or _card_find(rc, "recessed can")
        )
        if card:
            out.append(_line(card, float(lights)))

    switches = single_pole_switch_qty(job, rc, _stated_switch_count(job))
    if switches and not _has(r"add new switch"):
        card = _card_find(rc, "add new switch")
        if card:
            out.append(_line(card, float(switches)))

    #named batts with a stated wall area ("Insulate walls 120' x 8' R-13") price the
    # card's batt line at that sf, the same area the Shop rolls use. No stated area: no line
    # (the sheet note asks for the quantity).
    if not _has(r"\binsulat|\bbatt\b") and _job_mentions(
        job, r"\binsulat(?:e|ion|ing)\b|\bbatts?\b",
        r"\b(?:no|without)\s+(?:insulation|batts?)\b|insulation\s+later",
    ):
        from job_counts import stated_insulation_sf as _stated_insul
        insul_sf = _stated_insul(job)
        card = _card_find(rc, "install batt insulation") if insul_sf else None
        if card:
            out.append(_line(card, float(insul_sf), extra_notes="Stated wall area (length x height). Batt by owner."))
    return out


def _job_asks_towel_bar(job: str) -> bool:
    """Towel bar or towel rack. Grab bars and a bare bar do not count."""
    text = job or ""
    if re.search(r"\bgrab[\s-]?bars?\b", text, re.I) and not re.search(r"\btowel\b", text, re.I):
        return False
    return bool(
        re.search(r"\btowel\s+(?:bars?|racks?)\b", text, re.I)
        or re.search(r"\b(?:install(?:ing)?|hang(?:ing)?|set)\w*\b[^.]{0,32}\btowels?\b", text, re.I)
    )


def _towel_bar_qty(job: str) -> float:
    match = re.search(r"(\d+)\s+(?:new\s+)?towel\s+(?:bars?|racks?)\b", job or "", re.I)
    if match:
        return float(match.group(1))
    return 1.0


def _job_asks_medicine_cabinet_install(job: str) -> bool:
    """Surface medicine-cabinet install. A hinge-only ask is not this line."""
    text = job or ""
    if not re.search(r"\b(?:medicine|med)\s+cabinets?\b", text, re.I):
        return False
    stripped = re.sub(
        r"\b(?:medicine|med)\s+cabinet\s+hinge\b|\bhinge\s+repair\b",
        " ",
        text,
        flags=re.I,
    )
    return bool(re.search(r"\b(?:medicine|med)\s+cabinets?\b", stripped, re.I))


def _medicine_cabinet_qty(job: str) -> float:
    counted = count_qualified_noun(job or "", r"(?:medicine|med)\s+cabinets?\b", max_words=4)
    if counted:
        return float(counted)
    return 1.0


_BAR_LIGHT = re.compile(
    r"(?<!\bwet\s)(?<!\bmini\s)(?<!\bmini-)(?<!\bbreakfast\s)(?<!\bcoffee\s)(?<!\bsnack\s)(?<!\bkitchen\s)(?<!\bhome\s)"
    r"(?<!\bbasement\s)(?<!\bisland\s)(?<!\bgrab\s)(?<!\btowel\s)\bbar\s+lights?\b(?!\s+(?:switch|pendants?))", re.I)


def _job_asks_vanity_light_bar(job: str) -> bool:
    """Vanity light bar. Not a mirror combo, bathroom light, or recessed can."""
    text = job or ""
    #"bar light" is the light bar; a wet bar's / breakfast bar's lights are not.
    return bool(re.search(r"\blight\s+bars?\b|\bvanity\s+lights?\b", text, re.I) or _BAR_LIGHT.search(text))


def _vanity_light_bar_qty(job: str) -> float:
    match = re.search(
        r"(\d+)\s+(?:new\s+)?(?:vanity\s+)?(?:light\s+bars?|bar\s+lights?)\b",
        job or "",
        re.I,
    )
    if match:
        return float(match.group(1))
    return 1.0


def _job_asks_subfloor(job: str) -> bool:
    """Subfloor words only. Finish flooring and prep/level do not count."""
    return bool(
        re.search(
            r"\bsub[\s-]?floors?\b|\bsub[\s-]?flooring\b|\bsubflooring\b",
            job or "",
            re.I,
        )
    )


def _subfloor_sf(job: str) -> Optional[float]:
    """Stated subfloor sf, else the sized-room floor (5×8 bath → 40)."""
    text = job or ""
    unit = r"(?:sf|sq\.?\s*ft|square\s+feet)"
    match = re.search(
        rf"(?<![\d./¾])(\d+(?:\.\d+)?)\s*{unit}\b[^.]{{0,40}}?\bsub[\s-]?floor(?:ing)?\b|"
        rf"\bsub[\s-]?floor(?:ing)?\b[^.]{{0,40}}?(?<![\d./¾])(\d+(?:\.\d+)?)\s*{unit}\b",
        text,
        re.I,
    )
    if match:
        return float(next(group for group in match.groups() if group))
    room = _room_floor_sf(text)
    if room:
        return float(room)
    return None


def _card_has_real_band(card: Optional[dict]) -> bool:
    if not card:
        return False
    try:
        low = float(card.get("price_low"))
        high = float(card.get("price_high"))
    except (TypeError, ValueError):
        return False
    return low > 0 and high > 0


def _ensure_towel_bar_line(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    if not rc or _is_hold_items(items) or not _job_asks_towel_bar(job):
        return items
    card = _card_find_exact(rc, "Install towel bar (labor)") or _card_find(rc, "install towel bar")
    if not _card_has_real_band(card):
        return items
    out = list(items or [])
    if any(re.search(r"install towel bar", str(row.get("description") or ""), re.I) for row in out):
        return out
    out.append(_line(card, _towel_bar_qty(job)))
    return out


def _ensure_medicine_cabinet_line(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    if not rc or _is_hold_items(items) or not _job_asks_medicine_cabinet_install(job):
        return items
    card = _card_find_exact(rc, "Install medicine cabinet (labor)") or _card_find(rc, "install medicine cabinet")
    if not _card_has_real_band(card):
        return items
    out = list(items or [])
    if any(re.search(r"install medicine cabinet", str(row.get("description") or ""), re.I) for row in out):
        return out
    out.append(_line(card, _medicine_cabinet_qty(job)))
    return out


def _ensure_vanity_light_bar_line(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    if not rc or _is_hold_items(items) or not _job_asks_vanity_light_bar(job):
        return items
    card = _card_find_exact(rc, "Install vanity light bar (labor)") or _card_find(rc, "vanity light bar")
    if not card or not _card_has_real_band(card):
        return items
    if re.search(r"mirror|replace bathroom light", str(card.get("item") or ""), re.I):
        return items
    out = list(items or [])
    if any(re.search(r"install vanity light bar", str(row.get("description") or ""), re.I) for row in out):
        return out
    out.append(_line(card, _vanity_light_bar_qty(job)))
    return out


def _ensure_subfloor_line(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """Subfloor only from the Install subfloor card. Never Prep / level."""
    if not rc or _is_hold_items(items) or not _job_asks_subfloor(job):
        return items
    card = _card_find_exact(rc, "Install subfloor (labor)") or _card_find(rc, "install subfloor")
    if not _card_has_real_band(card):
        return items
    if re.search(r"prep|level", str(card.get("item") or ""), re.I):
        return items
    qty = _subfloor_sf(job)
    if not qty:
        return items
    out = list(items or [])
    if any(re.search(r"install subfloor", str(row.get("description") or ""), re.I) for row in out):
        return out
    out.append(_line(card, qty))
    return out


def _job_asks_shower_door(job: str) -> bool:
    """Glass shower door or enclosure hang. Not a prehung door, tile, or faucet."""
    text = job or ""
    if re.search(r"\b(?:glass\s+)?shower\s+doors?\b", text, re.I):
        return True
    if re.search(r"\bshower\s+enclosures?\b", text, re.I) and re.search(
        r"\b(?:install(?:ing)?|hang(?:ing)?|set|new)\b",
        text,
        re.I,
    ):
        return True
    return bool(
        re.search(
            r"\b(?:install(?:ing)?|hang(?:ing)?|set)\w*\b[^.]{0,48}\bshower\b[^.]{0,24}\b(?:doors?|enclosures?)\b",
            text,
            re.I,
        )
    )


def _job_asks_solid_blocking(job: str) -> bool:
    """Called-out blocking or add-studs. Gut-to-studs and bare framing do not count."""
    text = job or ""
    return bool(
        re.search(
            r"\bsolid\s+blocking\b|\bwood\s+blocking\b|"
            r"\bgrab[\s-]?bar\s+blocking\b|\bblocking\s+for\s+grab\b|"
            r"\bshower[\s-]?door\s+blocking\b|\bblocking\s+for\s+shower\b|"
            r"\b(?:add|install)\s+studs?\b",
            text,
            re.I,
        )
    )


def _ensure_shower_door_line(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """Install shower door when the job names a shower door or enclosure: the stated count, else one.

 A size HOLD elsewhere on the board ("need surround sf") does not drop the door; only a wrong-profile HOLD does
 (smoke 2026-11-17: "Tile shower surround 5x8, install glass shower door" priced $N with no HOLD).
 """
    if not rc or not _job_asks_shower_door(job) or _profile_scope_hold(job, rc):
        return items
    card = _card_find_exact(rc, "Install shower door (labor)") or _card_find(rc, "install shower door")
    if not card:
        return items
    from job_counts import stated_shower_door_count

    qty = stated_shower_door_count(job) or 1  # "Install 2 shower doors" bills 2
    out = list(items or [])
    for index, row in enumerate(out):
        desc = str((row or {}).get("description") or "")
        if re.search(r"\bblocking\b", desc, re.I):
            continue
        if re.search(r"install shower door", desc, re.I):
            out[index] = _line(card, qty)
            return out
    out.append(_line(card, qty))
    return out


_BATH_NEW_ITEM = "Install new bathroom exhaust fan, vented to exterior (new location)"
_BATH_REPLACE_ITEM = "Replace bathroom exhaust fan (existing location, reuse duct & wiring)"
_BATH_COMBO_ITEM = "Exhaust fan + light combo (replace + relocate)"

# Ceiling / hood / attic / dryer / boiler / roof-vent phrases are not a bath fan.
_NOT_BATH_FAN_RE = re.compile(
    r"\bceil(?:ing|ng)\s+fans?(?:\s*(?:/|w/|with|w)\s*lights?)?"
    r"|\brange\s+hood(?:\s+exhaust)?(?:\s+fans?)?"
    r"|\bhood\s+fans?"
    r"|\bkitchen\s+exhaust(?:\s+fans?)?"
    r"|\battic\s+fans?"
    r"|\bwhole[\s-]?house\s+fans?"
    r"|\bdryer\s+vents?"
    r"|\bboiler\s+vents?"
    r"|\bvent\s+stacks?"
    r"|\broof\s+vents?"
    r"|\bchimneys?"
    r"|\bcombustion[-\s]?air\b",
    re.I,
)
_BATH_FAN_WORD_RE = re.compile(
    r"\b(?:"
    r"vented\s+bath\s+fans?"
    r"|bath(?:room)?\s+exhaust(?:\s+fans?)?"
    r"|bath(?:room)?\s+fans?"
    r"|fart\s+fans?"
    r"|exhaust\s+fans?"
    r"|vented\s+fans?"
    r"|vent\s+fans?"
    r")\b",
    re.I,
)
_BATH_COMBO_RE = re.compile(
    r"\bcombo\b|fan\s+and\s+light|fan\s*/\s*light|fan\s+with\s+light|"
    r"light\s+combo|\brelocate\b|\bmove\b|different\s+spot",
    re.I,
)
_BATH_REPLACE_RE = re.compile(
    r"\bremove\s+and\s+replace\b|\br\s*&\s*r\b|\breplac(?:e|ing|ed)\b|"
    r"\bswap(?:ping|ped|s)?\b|change\s*-?\s*outs?|"
    r"existing\s+(?:spot|fan|location)|"
    r"existing\s+bath(?:room)?(?:\s+exhaust)?\s+fans?|"
    r"same\s+(?:spot|location)|"
    r"new\s+fan\s+in\s+the\s+existing",
    re.I,
)
_BATH_COUNT_PAT = (
    r"vented\s+bath\s+fans?|bath(?:room)?\s+exhaust(?:\s+fans?)?|"
    r"bath(?:room)?\s+fans?|fart\s+fans?|exhaust\s+fans?|vented\s+fans?|vent\s+fans?"
)


def _mask_non_bath_fans(text: str) -> str:
    return _NOT_BATH_FAN_RE.sub(" ", text or "")


def _text_has_bath_fan(text: str) -> bool:
    return bool(_BATH_FAN_WORD_RE.search(_mask_non_bath_fans(text)))


def _bath_fan_count_is_vague(text: str) -> bool:
    try:
        import job_reader as _jr
    except Exception:
        return False
    return _jr.count_is_vague(text or "", _BATH_COUNT_PAT)


def _bath_fan_stated_qty(text: str) -> Optional[float]:
    """Stated bath-fan count, or 1 when one fan is named. None when the count is vague."""
    if _bath_fan_count_is_vague(text):
        return None
    try:
        import job_reader as _jr
        n = _jr.parse_stated_count(text or "", _BATH_COUNT_PAT)
    except Exception:
        n = None
    if n:
        return float(n)
    return 1.0


def _bath_piece_is_fan(piece: str, sentence: str) -> bool:
    if _BATH_FAN_WORD_RE.search(piece or ""):
        return True
    if not _BATH_FAN_WORD_RE.search(sentence or ""):
        return False
    # "add a new one in the basement bath" after a bath-fan clause.
    # normalize_job turns the pronoun one into 1 ("add a new one" → "add a new 1").
    if re.search(r"\b(?:one|another)\b", piece or "", re.I) and re.search(
        r"\b(?:add|install|put\s+in|new|replace|swap)\b", piece or "", re.I
    ):
        return True
    if re.search(r"\bnew\s+1\b", piece or "", re.I):
        return True
    if re.search(r"\b(?:add|install|put\s+in)\s+(?:a\s+)?1\b", piece or "", re.I):
        if not re.search(
            r"\b(?:lights?|recessed|outlets?|gfci|gfi|switches?|toilets?|"
            r"vanit(?:y|ies)|sinks?|doors?|windows?|cabinets?)\b",
            piece or "",
            re.I,
        ):
            return True
    return False


def _bath_piece_mode(piece: str) -> str:
    """Replace wins over new inside one piece (existing spot / swap / R&R)."""
    if _BATH_REPLACE_RE.search(piece or ""):
        return "replace"
    return "new"


def _exhaust_fan_circuit_only(job: str) -> bool:
    """Rough-in of an exhaust-fan circuit is not a fan install.

 There is no circuit-only sell line. The scope stays missing until Ed prices it.
 A job that also asks to install or replace the fan unit is not circuit-only.
 """
    text = job or ""
    if not re.search(r"\bfan\s+circuits?\b", text, re.I):
        return False
    stripped = re.sub(
        r"\b(?:rough[\s-]?in\s+)?(?:a\s+|an\s+|the\s+|new\s+)*(?:exhaust\s+)?fan\s+circuits?\b",
        " ",
        text,
        flags=re.I,
    )
    return not _text_has_bath_fan(stripped)


# "the bath fan grille" on a trim-out is the cover only. It is not
# a new vented fan. $N firm labor per grille plus the grille in Shop
# (takeoff_engine, Broan-NuTone FG701). A card without the line falls back to the $N HOLD
# (labor_slices._named_scope_holds). A job that also names the fan itself keeps its fan line.
_BATH_GRILLE_ITEM = "Replace bath fan grille (labor)"
_BATH_FAN_GRILLE_RE = re.compile(
    r"\b(?:(?:bath(?:room)?|exhaust|vent(?:ed)?)\s+)?(?:exhaust\s+)?fans?\s+"
    r"(?:grilles?|grills?|covers?|trims?|face\s*plates?|louvers?)\b",
    re.I,
)
# "Bathroom: replace the grille" with no fan word. Only in a bathroom sentence with no HVAC
# register / return / duct words (those grilles are HVAC, not the bath fan).
_BARE_GRILLE_RE = re.compile(r"\bgrilles?\b|\bgrills?\b", re.I)
_BARE_GRILLE_HVAC_RE = re.compile(
    r"\bregisters?\b|\breturns?\b|\bsupply\b|\bhvac\b|\bducts?\b|\bfurnace\b|\bair\b|\brange\s+hood\b|\bbbq\b",
    re.I,
)
_GRILLE_NUM_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "a": 1, "an": 1, "the": 1}
_BATH_GRILLE_COUNT_RE = re.compile(
    r"\b(\d+|one|two|three|four|five|six)\s+(?:new\s+|replacement\s+)?"
    r"(?:(?:bath(?:room)?|exhaust|vent(?:ed)?)\s+)?(?:exhaust\s+)?(?:fans?\s+)?"
    r"(?:grilles?|grills?|covers?|trims?|face\s*plates?|louvers?)\b",
    re.I,
)


def _bare_bath_grille(text: str) -> bool:
    for sentence in re.split(r"[.!?;\n]+", text or ""):
        if not _BARE_GRILLE_RE.search(sentence):
            continue
        if _BARE_GRILLE_HVAC_RE.search(sentence):
            continue
        if re.search(r"\bbath(?:room)?s?\b|\bpowder\s+room\b", text or "", re.I):
            return True
    return False


def _bath_fan_grille_only(job: str) -> bool:
    """The only bath-fan words in the job are a grille / cover / trim."""
    text = job or ""
    if _BATH_FAN_GRILLE_RE.search(text):
        return not _text_has_bath_fan(_BATH_FAN_GRILLE_RE.sub(" ", text))
    if _text_has_bath_fan(text):
        return False
    return _bare_bath_grille(text)


def _bath_fan_grille_qty(job: str) -> float:
    """Named grille count, else 1. A count is never larger than what the text says."""
    total = 0
    for match in _BATH_GRILLE_COUNT_RE.finditer(job or ""):
        word = match.group(1).lower()
        total += int(word) if word.isdigit() else _GRILLE_NUM_WORDS.get(word, 1)
    return float(total) if total > 0 else 1.0


_BATH_FAN_ASK_VERB = re.compile(
    r"\b(?:install\w*|add(?:ing)?|put(?:ting)?\s+in|replac\w*|swap\w*|change\s*-?\s*out|mount\w*|new|another|r\s*&\s*r)\b",
    re.I,
)


def _bath_fan_plan(job: str) -> list[tuple[str, Optional[float]]]:
    """(mode, qty) pairs. Combo wins the whole job. Qty None means vague — no line."""
    typed = raw_job_text(job or "")
    if _exhaust_fan_circuit_only(typed) or _bath_fan_grille_only(typed):
        return []
    #a bath fan on a fixture rough-in is rough wiring only (Bath fan rough wiring line).
    # No new or replacement vented fan sell line, and no fan kit in Shop.
    if is_fixture_rough_in(typed):
        return []
    masked = _mask_non_bath_fans(typed)
    if not _text_has_bath_fan(typed):
        return []
    if _bath_fan_count_is_vague(masked):
        return [("new", None)]
    sentences = re.split(r"[.!?;\n]+", masked)
    saw_combo = False
    mode_order: list[str] = []
    mode_qty: dict[str, Optional[float]] = {}

    def _record(mode: str, qty: Optional[float], text_src: str) -> None:
        if mode not in mode_qty:
            mode_order.append(mode)
            mode_qty[mode] = qty
            return
        if not _BATH_FAN_ASK_VERB.search(text_src or ""):
            return
        prev = mode_qty[mode]
        if prev is None or qty is None:
            mode_qty[mode] = None
        else:
            mode_qty[mode] = prev + qty

    for sentence in sentences:
        if not _BATH_FAN_WORD_RE.search(sentence):
            continue
        if _BATH_COMBO_RE.search(sentence):
            saw_combo = True
            continue
        pieces = re.split(r"\band\b", sentence)
        hit = False
        for piece in pieces:
            if not _bath_piece_is_fan(piece, sentence):
                continue
            mode = _bath_piece_mode(piece)
            _record(mode, _bath_fan_stated_qty(piece), piece)
            hit = True
        if not hit:
            mode = _bath_piece_mode(sentence)
            _record(mode, _bath_fan_stated_qty(sentence), sentence)
    modes = [(m, mode_qty[m]) for m in mode_order]
    if saw_combo:
        qty = _bath_fan_stated_qty(masked)
        return [("combo", qty)]
    if not modes and _text_has_bath_fan(typed):
        return [("new", _bath_fan_stated_qty(masked))]
    return modes


def _job_asks_bath_fan(job: str) -> Optional[str]:
    """new, replace, combo, or None.

 A bare bath-fan synonym with no verb is new. Two explicit fans (one replace
 and one new, no combo) still return new here; `_bath_fan_plan` carries both
 and `_ensure_bath_exhaust_fan_line` prints one of each.
 """
    modes: list[str] = []
    for mode, _qty in _bath_fan_plan(job):
        if mode not in modes:
            modes.append(mode)
    if not modes:
        return None
    if "combo" in modes:
        return "combo"
    if modes == ["replace"]:
        return "replace"
    return "new"


def _bath_fan_qty(job: str) -> Optional[float]:
    plan = _bath_fan_plan(job)
    if not plan:
        return None
    if any(qty is None for _mode, qty in plan):
        return None
    if len(plan) == 1:
        return plan[0][1]
    return plan[0][1]


def _row_desc(row: dict) -> str:
    return str((row or {}).get("description") or "")


def _is_stray_bath_fan_row(row: dict) -> bool:
    """A Qwen bath-fan wording that is not one of the three card names."""
    desc = _row_desc(row)
    low = desc.lower()
    for name in (_BATH_NEW_ITEM, _BATH_REPLACE_ITEM, _BATH_COMBO_ITEM, _BATH_GRILLE_ITEM, ROUGH_BATH_FAN_ITEM):
        if name.lower() in low:
            return False
    if "range hood" in low or "ceiling fan" in low:
        return False
    return bool(_BATH_FAN_WORD_RE.search(_mask_non_bath_fans(desc)))


def _drop_bath_fan_conflicts(rows: list, keep: set[str], keep_ceiling: bool) -> list:
    kept_names = {name.lower() for name in keep}
    out = []
    for row in rows:
        low = _row_desc(row).lower()
        drop = False
        for name in (_BATH_NEW_ITEM, _BATH_REPLACE_ITEM, _BATH_COMBO_ITEM):
            if name.lower() in low and name.lower() not in kept_names:
                drop = True
        if not keep_ceiling and "ceiling fan" in low:
            drop = True
        if _is_stray_bath_fan_row(row):
            drop = True
        if not drop:
            out.append(row)
    return out


def _upsert_card_line(rows: list, card: dict, qty: float) -> list:
    name = str(card.get("item") or "")
    fresh = _line(card, qty)
    out = []
    placed = False
    for row in rows:
        if name.lower() in _row_desc(row).lower():
            if not placed:
                out.append(fresh)
                placed = True
            continue
        out.append(row)
    if not placed:
        out.append(fresh)
    return out


def _ensure_bath_exhaust_fan_line(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """One bath-fan sell line from the card. Combo/relocate never adds the new lines.

 Prices come from the card via `_line`. HOLD boards are left alone.
 """
    if not rc or _is_hold_items(items):
        return items
    cur = _CURRENT_TYPED_JOB.get()
    typed = cur if cur is not None else raw_job_text(job or "")
    plan = _bath_fan_plan(typed)
    if not plan:
        if _bath_fan_grille_only(job):
            out = _drop_bath_fan_conflicts(list(items or []), set(), _job_asks_ceiling_fan(job))
            card = _card_find_exact(rc, _BATH_GRILLE_ITEM)
            if not card or not _card_has_real_band(card):
                return out
            return _upsert_card_line(out, card, _bath_fan_grille_qty(job))
        return items
    keep_ceiling = _job_asks_ceiling_fan(job)
    actionable = [(mode, qty) for mode, qty in plan if qty is not None and qty > 0]
    if not actionable:
        return _drop_bath_fan_conflicts(list(items or []), set(), keep_ceiling)
    if any(mode == "combo" for mode, _qty in actionable):
        qty = next(qty for mode, qty in actionable if mode == "combo")
        card = _card_find_exact(rc, _BATH_COMBO_ITEM)
        out = _drop_bath_fan_conflicts(list(items or []), {_BATH_COMBO_ITEM}, keep_ceiling)
        if not card or not _card_has_real_band(card):
            return out
        return _upsert_card_line(out, card, qty)
    keep: set[str] = set()
    for mode, _qty in actionable:
        if mode == "new":
            keep.add(_BATH_NEW_ITEM)
        elif mode == "replace":
            keep.add(_BATH_REPLACE_ITEM)
    out = _drop_bath_fan_conflicts(list(items or []), keep, keep_ceiling)
    for mode, qty in actionable:
        name = _BATH_NEW_ITEM if mode == "new" else _BATH_REPLACE_ITEM if mode == "replace" else ""
        if not name:
            continue
        card = _card_find_exact(rc, name)
        if not card or not _card_has_real_band(card):
            continue
        out = _upsert_card_line(out, card, qty)
    return out


def _job_asks_grab_bars(job: str) -> bool:
    """Grab bar hang. Towel bars, a curtain rod, and blocking alone do not count."""
    return bool(re.search(r"\bgrab[\s-]?bars?\b", job or "", re.I))


def _grab_bars_qty(job: str) -> float:
    match = re.search(r"(\d+)\s+(?:new\s+)?grab[\s-]?bars?\b", job or "", re.I)
    if match:
        return float(match.group(1))
    return 1.0


def _ensure_grab_bars_line(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """Plural punch Install grab bars. Not the Philly singular plumbing each."""
    if not rc or _is_hold_items(items) or not _job_asks_grab_bars(job):
        return items
    card = _card_find_exact(rc, "Install grab bars (labor)") or _card_find(rc, "install grab bars")
    if not card or not _card_has_real_band(card):
        return items
    if str(card.get("item") or "").strip().lower() == "install grab bar (labor)":
        return items
    out = list(items or [])
    for index, row in enumerate(out):
        desc = str((row or {}).get("description") or "")
        if re.search(r"install grab bars", desc, re.I):
            out[index] = _line(card, _grab_bars_qty(job))
            return out
    out.append(_line(card, _grab_bars_qty(job)))
    return out


def _ensure_solid_blocking_line(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """One Solid blocking package. Grab-bar hang stays its own line."""
    if not rc or _is_hold_items(items) or not _job_asks_solid_blocking(job):
        return items
    card = _card_find_exact(rc, "Solid blocking (labor)") or _card_find(rc, "solid blocking")
    if not card:
        return items
    out = list(items or [])
    for index, row in enumerate(out):
        desc = str((row or {}).get("description") or "")
        if re.search(r"solid blocking", desc, re.I):
            out[index] = _line(card, 1)
            return out
    out.append(_line(card, 1))
    return out


_OPS_STAGE_RANK = {"rough": 0, "close_in": 1, "finish": 2, "multi": 3}
_FH_CARD_FOR_OPS: Optional[dict] = None
_FH_CARD_FOR_OPS_LOADED = False


def _full_home_card_for_ops() -> Optional[dict]:
    """Load the full-home card once so a missing stage can still tie-break."""
    global _FH_CARD_FOR_OPS, _FH_CARD_FOR_OPS_LOADED
    if _FH_CARD_FOR_OPS_LOADED:
        return _FH_CARD_FOR_OPS
    _FH_CARD_FOR_OPS_LOADED = True
    try:
        _FH_CARD_FOR_OPS = load_rate_card(required=False, profile="full_home")
    except Exception:
        _FH_CARD_FOR_OPS = None
    return _FH_CARD_FOR_OPS


def _ops_seq_for_description(description: str) -> int:
    """Coarse job order. First matching bucket wins. Dollars are not involved."""
    text = str(description or "").lower()
    installish = bool(re.match(r"\s*(install|hang)\b", text))
    demo_hit = re.search(
        r"\bdemo\b|tile removal|remove sheetrock|haul and dump|haul away|"
        r"\bcleanout\b|\bdumpster\b|\bdebris\b|\bremove\b",
        text,
    )
    if demo_hit:
        mention_only = installish and not re.search(
            r"\bdemo\b|tile removal|remove sheetrock|haul and dump|haul away|"
            r"\bcleanout\b|\bdumpster\b|\bdebris\b",
            text,
        )
        if not mention_only:
            return 10
    if re.search(
        r"rough[-\s]?in|valve rough|shower pan|solid blocking|\brewir|\bre-?pipe\b|"
        r"panel upgrade|main drain|ductwork rough|rough mep|service / panel|"
        r"(?:electrical|plumbing|mep)\s+rough|rough\s+(?:electric|plumbing|mep)",
        text,
    ) and not (re.search(r"\bfinish\b", text) and not re.search(r"rough", text)):
        return 20
    if re.search(r"frame interior|frame basement", text) or (
        re.search(r"\bfram(?:e|ing)\b.{0,40}\b(?:partition|basement wall)\b", text)
        and not re.search(r"frame and finish soffit|finish soffit", text)
    ):
        return 20
    if re.search(r"sheetrock|cement board|green board|hardie", text) or (
        re.search(r"drywall", text) and not re.search(r"\bpaint\b|\bpatch\b", text)
    ):
        if not re.search(r"remove sheetrock", text):
            return 30
    if re.search(r"\btile\b|wet membrane|backsplash", text):
        return 40
    if re.search(r"\blvp\b|\blvt\b|subfloor|epoxy floor|\bflooring\b", text):
        return 50
    if re.search(r"grab bar|towel bar|medicine cabinet|shower door|\bcurtain\b", text):
        return 90
    if re.search(r"light rail|\bcrown\b", text):
        return 60
    if re.search(r"vanity light|light bar", text):
        return 70
    if re.search(r"\bcabinet\b|\bvanity\b", text):
        return 60
    if re.search(
        r"toilet|faucet|\bgfci\b|\bsink\b|exhaust fan|ceiling fan|recessed|"
        r"\bwafer\b|\bpuck\b|finish plumbing|finish electric|\blights?\b|\bswitch\b",
        text,
    ):
        return 70
    if re.search(r"\bpaint\b|\bprime\b|\bprimer\b", text) and not re.search(
        r"\binstall baseboard\b|\binstall casing\b|"
        r"\d+(?:\.\d+)?\s*inch\s+(?:baseboard|casing)\b",
        text,
    ):
        return 80
    if re.search(
        r"\binstall baseboard\b|\binstall casing\b|"
        r"\bbaseboard\b|"
        r"(?<!paint )(?<!paint door )\bcasing\b|"
        r"\bclam-?\s*shell\b.*\bbase|"
        r"\d+(?:\.\d+)?\s*inch\s+(?:baseboard|casing)\b|"
        r"\binstall door\b.{0,30}\bcasing\b",
        text,
    ) and not re.search(
        r"trim-out|crown and trim|exterior (?:white )?trim|"
        r"finish plumbing trim|finish electric trim|"
        r"^(?:paint|prime)\b|\bpaint base\b|\bpaint door casing\b|\bpaint casing\b",
        text,
    ):
        return 85
    if re.search(
        r"contingency|supervision|\bpm\b|dust barrier|porta-john|porta john|\ballowance\b",
        text,
    ):
        return 95
    return 99


def _ops_stage_rank(description: str, rc: Optional[dict], fh: Optional[dict]) -> int:
    """Full-home stage is a tie-break inside one ops bucket. It does not change the bucket."""
    stage = ""
    card = _card_find_exact(rc, description) if rc else None
    if card:
        stage = str(card.get("stage") or "").strip().lower()
    if not stage and fh is not None and fh is not rc:
        other = _card_find_exact(fh, description)
        if other:
            stage = str(other.get("stage") or "").strip().lower()
    return _OPS_STAGE_RANK.get(stage, 4)


def sort_board_items(items: Optional[list], rc: Optional[dict] = None) -> Optional[list]:
    """Stable sort: demo → rough E/P → rock → rest. Display only; dollars unchanged."""
    if items is None:
        return None
    rows = list(items)
    if len(rows) < 2:
        return rows
    holds: list[tuple[int, dict]] = []
    trades: list[tuple[int, dict]] = []
    for index, row in enumerate(rows):
        desc = str((row or {}).get("description") or "")
        if desc.startswith("HOLD —"):
            holds.append((index, row))
        else:
            trades.append((index, row))
    fh = _full_home_card_for_ops()
    trades.sort(
        key=lambda pair: (
            _ops_seq_for_description(str((pair[1] or {}).get("description") or "")),
            _ops_stage_rank(str((pair[1] or {}).get("description") or ""), rc, fh),
            pair[0],
        )
    )
    holds.sort(key=lambda pair: pair[0])
    return [row for _, row in holds] + [row for _, row in trades]


# --- Gutters (5:39 / 5:41 PM ET) -------------------------------------
# All gutter scope prices the 'gutter supplied' lines (5-inch seamless aluminum, installed).
# 2nd story, 6-inch, tear-off and downspouts only when named. Prices come from the card.
_GUTTER_1ST_ITEM = "Install seamless gutters, 1st story (gutter supplied)"
_GUTTER_2ND_ITEM = "Install seamless gutters, 2nd story (gutter supplied)"
_GUTTER_6IN_ITEM = "6-inch gutter upcharge"
_GUTTER_TEAROFF_ITEM = "Remove and haul away old gutters"
_DOWNSPOUT_ITEM = "Install downspout"
_GUTTER_ITEMS = (
    _GUTTER_1ST_ITEM, _GUTTER_2ND_ITEM, _GUTTER_6IN_ITEM, _GUTTER_TEAROFF_ITEM, _DOWNSPOUT_ITEM,
)
GUTTER_NEEDS_LENGTH_NOTE = "HOLD — gutter length needed (lin ft) to price gutters"
DOWNSPOUT_NEEDS_COUNT_NOTE = "Downspout count needed to price downspouts"

# Trade names + slang: rain gutter, eaves trough / eavestrough, spouting (PA) = gutters;
# leaders / downpipes = downspouts.
_GUTTER_WORD_RE = re.compile(
    r"\b(?:rain\s+)?gutters?\b|\beaves?\s*-?\s*troughs?\b|\beavestroughs?\b|\bspouting\b", re.I
)
_DOWNSPOUT_WORD_RE = re.compile(r"\bdown\s*-?\s*spouts?\b|\bleaders?\b|\bdown\s*-?\s*pipes?\b", re.I)
_GUTTER_NEG_RE = re.compile(
    r"\bno\s+(?:new\s+)?(?:rain\s+)?gutters?\b|\bwithout\s+(?:new\s+)?(?:rain\s+)?gutters?\b|"
    r"\bgutters?\s+(?:(?:is|are)\s+)?not\s+included\b|\bgutters?\s+(?:by|from)\s+others\b|"
    r"\b(?:not|n't)\s+(?:\w+\s+){0,3}(?:rain\s+)?gutters?\b",
    re.I,
)
_GUTTER_SERVICE_RE = re.compile(
    r"\b(?:clean(?:ing|ed)?|clear(?:ing)?|unclog(?:ging)?|flush(?:ing)?|repair(?:ing)?|re-?seal(?:ing)?|"
    r"re-?pitch(?:ing)?|patch(?:ing)?|fix(?:ing)?|guards?)\b",
    re.I,
)
_GUTTER_INSTALL_RE = re.compile(
    r"\b(?:install(?:ing|ed)?|new|replace(?:d|ment)?|replacing|seamless|put\s+up|hang(?:ing)?|run)\b", re.I
)
_GUTTER_TEAROFF_RE = re.compile(
    r"\b(?:replace(?:d|ment)?|replacing|remov(?:e|al|ing)|tear\s*-?\s*(?:off|out|down)|"
    r"take\s+(?:down|off)|haul\s+(?:away|off))\b",
    re.I,
)
_GUTTER_2ND_RE = re.compile(
    r"\b(?:2nd|second)[\s-]*(?:stor(?:y|ey|ies)|floor|level)\b|\b(?:two|2)[\s-]*stor(?:y|ey|ies)\b|"
    r"\bupper\s+(?:stor(?:y|ey)|floor|level|gutters?|eaves?)\b|\bupstairs\b",
    re.I,
)
_GUTTER_6IN_RE = re.compile(
    r"(?<![\d.])6\s*(?:\"|”|''|-?\s*in(?:ch(?:es)?)?\b\.?)|\bsix[\s-]*inch\b", re.I
)
_GUTTER_LF_RE = re.compile(
    r"(?<![\d.])(\d{1,4}(?:\.\d+)?)\s*(?:lin(?:eal|ear)?\.?\s*(?:ft|feet|foot)\b\.?|linear\s+(?:ft|feet|foot)\b|"
    r"l\.\s?f\.|lf\b|ft\b\.?|feet\b|foot\b|'|’)",
    re.I,
)
_DOWNSPOUT_SKIP_RE = re.compile(
    r"\b(?:relocat\w*|move[sd]?|moving|offset\w*|clean\w*|clear\w*|unclog\w*|flush\w*|extend\w*|"
    r"reattach\w*|re-?attach\w*)\b|\bno\s+(?:new\s+)?(?:down\s*-?\s*spouts?|leaders?)\b",
    re.I,
)
_SENTENCE_SPLIT_RE = re.compile(r"[\n;!?]+|(?<!\bft)(?<!\blf)(?<!\bin)(?<!\bl\.f)\.(?=\s|$)", re.I)
_CLAUSE_SPLIT_RE = re.compile(r",|\band\b|\bthen\b|\bplus\b|&", re.I)


def _gutter_sentences(job: str) -> list[str]:
    """Sentences that ask for gutter work we install (not clean / repair / 'no gutter')."""
    out = []
    for sent in _SENTENCE_SPLIT_RE.split(job or ""):
        if not sent or not _GUTTER_WORD_RE.search(sent):
            continue
        for clause in _CLAUSE_SPLIT_RE.split(sent):
            if not clause or not _GUTTER_WORD_RE.search(clause):
                continue
            if _GUTTER_NEG_RE.search(clause):
                continue
            if _GUTTER_SERVICE_RE.search(clause) and not _GUTTER_INSTALL_RE.search(clause):
                continue
            out.append(sent)
            break
    return out


def _strip_gutter_sentences(job: str) -> str:
    """Job text minus the gutter-install sentences (area / gut words there are not reno words)."""
    text = job or ""
    for sent in _gutter_sentences(text):
        text = text.replace(sent, " ")
    return text


def _gutter_stated_lf(sentences: list[str]) -> Optional[float]:
    total = 0.0
    for sent in sentences:
        for m in _GUTTER_LF_RE.finditer(sent):
            total += float(m.group(1))
    return total or None


_DOWNSPOUT_REMOVE_ONLY_RE = re.compile(
    r"\b(?:remov(?:e|ed|ing|al)|tear\s*-?\s*(?:off|out|down)|take\s+(?:down|off)|demo(?:lish|lition)?)\b",
    re.I,
)


def _downspout_plan(job: str) -> tuple[Optional[int], bool]:
    """(count, named). Install downspouts only when named; relocate / clean / remove-only stays out."""
    count = 0
    named = False
    vague = False
    for sent in _SENTENCE_SPLIT_RE.split(job or ""):
        for clause in _CLAUSE_SPLIT_RE.split(sent or ""):
            if not clause or not _DOWNSPOUT_WORD_RE.search(clause):
                continue
            if _DOWNSPOUT_SKIP_RE.search(clause):
                continue
            if _DOWNSPOUT_REMOVE_ONLY_RE.search(clause) and not _GUTTER_INSTALL_RE.search(clause):
                continue
            named = True
            # Isolate the downspout subclause after "with" and strip gutter LF/size tokens so gutter
            # footage ("100 ft gutter with downspout") is never misread as downspout count.
            subclauses = [sc for sc in re.split(r"\bwith\b", clause, flags=re.I) if _DOWNSPOUT_WORD_RE.search(sc)]
            count_clause = " ".join(subclauses) if subclauses else clause
            count_clause = _GUTTER_LF_RE.sub(" ", count_clause)
            count_clause = _GUTTER_6IN_RE.sub(" ", count_clause)
            count_clause = re.sub(r"\b\d+\s*[x×]\s*\d+\b", " ", count_clause, flags=re.I)
            n = None
            try:
                import job_reader as _jr

                n = _jr.parse_stated_count(count_clause, r"(?:down\s*-?\s*spouts?|leaders?|down\s*-?\s*pipes?)")
            except Exception:
                n = None
            if not n:
                m = re.search(
                    r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten|a|an)\s+"
                    r"(?:\w+\s+){0,3}?(?:down\s*-?\s*spouts?|leaders?|down\s*-?\s*pipes?)\b",
                    count_clause,
                    re.I,
                )
                if m:
                    tok = m.group(1).lower()
                    words = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
                             "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
                    n = words.get(tok) or (int(tok) if tok.isdigit() else None)
            if n:
                count += int(n)
            elif re.search(r"\b(?:down\s*-?\s*spouts|leaders|down\s*-?\s*pipes)\b", count_clause, re.I):
                vague = True
            else:
                count += 1
    if not named:
        return None, False
    if vague and not count:
        return None, True
    return count, True


def _gutter_plan(job: str) -> dict:
    """What the gutter scope asks for. Empty dict = no gutter / downspout install scope."""
    text = job or ""
    sents = _gutter_sentences(text)
    ds_count, ds_named = _downspout_plan(text)
    if not sents and not ds_named:
        return {}
    plan: dict = {"gutter": bool(sents), "lf": None, "lf_source": "", "story2": False,
                  "six_inch": False, "tearoff": False, "downspouts": ds_count, "downspouts_named": ds_named}
    if sents:
        lf = _gutter_stated_lf(sents)
        if lf:
            plan["lf"], plan["lf_source"] = lf, "stated"
        else:
            living = _parse_living_sf(text)
            if living:
                lf_proxy, _note = _eave_lf_proxy(text, float(living))
                plan["lf"], plan["lf_source"] = (lf_proxy or None), "eave proxy"
        plan["story2"] = bool(_GUTTER_2ND_RE.search(text))
        plan["six_inch"] = any(_GUTTER_6IN_RE.search(s) for s in sents)
        plan["tearoff"] = any(_GUTTER_TEAROFF_RE.search(s) for s in sents)
    return plan


def _ensure_gutter_lines(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """Gutter scope → the card's 'gutter supplied' lines; downspouts only when named."""
    if not rc or _is_hold_items(items):
        return items
    plan = _gutter_plan(job)
    if not plan:
        return items
    out = [r for r in (items or []) if _row_desc(r) not in _GUTTER_ITEMS]
    lf = plan.get("lf")
    if plan.get("gutter") and lf:
        name = _GUTTER_2ND_ITEM if plan.get("story2") else _GUTTER_1ST_ITEM
        card = _card_find_exact(rc, name)
        if card:
            out.append(_line(card, float(lf)))
        if plan.get("six_inch"):
            card = _card_find_exact(rc, _GUTTER_6IN_ITEM)
            if card:
                out.append(_line(card, float(lf)))
    if plan.get("gutter") and plan.get("tearoff"):
        card = _card_find_exact(rc, _GUTTER_TEAROFF_ITEM)
        if card:
            out.append(_line(card, 1.0))
    n_ds = plan.get("downspouts")
    if n_ds:
        card = _card_find_exact(rc, _DOWNSPOUT_ITEM)
        if card:
            out.append(_line(card, float(n_ds)))
    return out


def gutter_sheet_notes(job: str) -> list[str]:
    plan = _gutter_plan(job)
    notes = []
    if plan.get("gutter") and not plan.get("lf"):
        notes.append(GUTTER_NEEDS_LENGTH_NOTE)
    if plan.get("downspouts_named") and not plan.get("downspouts"):
        notes.append(DOWNSPOUT_NEEDS_COUNT_NOTE)
    return notes


_PRIME_ASK = re.compile(r"\bprim(?:e|er|ing)\b|\bkilz\b", re.I)
_PRIME_REFUSED = re.compile(r"\b(?:no|without|skip)\s+(?:the\s+)?(?:prim(?:e|er|ing)|kilz)\b", re.I)
_PRIME_COVERED = re.compile(r"\bprim(?:e|er|ing)\b|\bkilz\b|sheetrock|drywall|paint interior walls", re.I)


def prime_walls_asked(job: str) -> bool:
    """: prime / primer / KILZ named for walls or ceilings ("Prime walls", "KILZ the walls")."""
    text = job or ""
    return bool(_PRIME_ASK.search(text)) and not _PRIME_REFUSED.search(text)


def _ensure_named_prime_line(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """: a prime-only ask prices the card's "Prime new drywall (labor)" at the room wall sf.

 Skipped when a rock line (it carries the PVA prime), a paint line, or a prime line is
 already on the board. No room size: no line (combine_runs shows a $N HOLD).
 """
    if not rc or items is None or _is_hold_items(items) or not prime_walls_asked(job):
        return items
    if any(_PRIME_COVERED.search(str((r or {}).get("description") or "")) for r in items):
        return items
    card = _card_find(rc, "prime new drywall")
    wall_sf = _room_paint_areas(job)[0] if card else None
    if not card or not wall_sf:
        return items
    out = list(items)
    out.append(_line(card, float(wall_sf), extra_notes="Prime-only ask: room walls at 8 ft. Primer on the Shop (KILZ)."))
    return out


_LVP_ROW_RE = re.compile(r"\blvp\b|\blvt\b|luxury\s+vinyl", re.I)


# A sized room: a room-like name, then feet on the first number ("Kitchen 12' x 12'", "bedroom
# 10 ft x 10 ft"). Lumber sizes ("with 2x4's", "2x3s") are never rooms.
_NAMED_ROOM_SIZE = re.compile(
    r"\b([a-z]+(?:\s+(?:room|area|nook))?)\s+(\d+(?:\.\d+)?)\s*(?:'|’|ft\.?|feet)\s*[x×]\s*(\d+(?:\.\d+)?)\s*(?:'|’|ft\.?|feet)?",
    re.I,
)
_NOT_ROOM_NAME = frozenset({
    "with", "of", "and", "the", "a", "an", "is", "are", "by", "at", "about", "around", "approx",
    "measures", "measuring", "measured", "approximately", "roughly", "sized", "was", "be",
    "frame", "framing", "build", "building", "install", "installing", "replace", "replacing",
    "remove", "removing", "demo", "add", "adding", "hang", "hanging", "mount", "mounting",
    "patch", "patching", "cut", "cutting", "pour", "pouring", "new", "old", "existing",
    "wall", "walls", "partition", "door", "doors", "window", "windows", "opening", "openings",
    "mirror", "vanity", "shower", "tub", "countertop", "backsplash", "slab", "panel", "sheet",
    "beam", "joist", "stud", "header",
})


_LVP_CONTINUOUS = re.compile(
    r"\b(?:continuous(?:ly)?|(?:one|1|a\s+single|single)\s+(?:continuous\s+)?floor\b(?!\s+(?:of|in))|open\s+to|run(?:s|ning)?\s+(?:together|through)|"
    r"same\s+floor\s+throughout|seamless(?:ly)?|no\s+transitions?)\b",
    re.I,
)


def lvp_floors_continuous(job: str) -> bool:
    """Ed /: the scope says the floors run together (continuous / one floor / open to).

 Read only where it is about the floor (2026-11-11): the LVP clause(s), and clauses with no
 work verb and no trade noun ("; continuous", "Both are on one floor", "open to each other").
 "Install continuous gutters", "Paint the hall, which is open to the kitchen", and "Install a
 single floor outlet" are other trades and never combine the LVP lines.
 """
    from job_counts import _LEADING_VERB, _TRADE_NOUN, _VERB_WORDS

    any_verb = re.compile(rf"\b(?:{_VERB_WORDS})\b", re.I)
    lvp_word = re.compile(r"\blvp\b|\blvt\b|luxury\s+vinyl", re.I)
    for clause in re.split(r"[.;\n]+", job or ""):
        if not _LVP_CONTINUOUS.search(clause):
            continue
        if lvp_word.search(clause):
            return True
        if re.search(r"\bthe\s+floors?\b", clause, re.I) and not _TRADE_NOUN.search(clause):
            return True  # "the floors run together" ("run" is also a wiring verb)
        if not _LEADING_VERB.match(clause) and not any_verb.search(clause) and not _TRADE_NOUN.search(clause):
            return True
    return False


_CLOSET_OWNER_WORDS = (
    r"bed\s*rooms?|bedrooms?|master|primary|guest|kids?|hall(?:way)?s?|entry|foyer|front|linen|coat|"
    r"office|den|basement|laundry|nursery|study"
)


# A real ask to take the floor out and put it back ("Remove and replace the LVP", "remove and
# reinstall"); not "without replacing it", "do not replace", "replace with tile", "was replaced".
_REMOVE_AND_REPLACE = re.compile(
    r"\b(?:remove|tear\s+out|demo(?:lition|lish)?|rip\s+out|pull\s+up|take\s+up)\s+(?:and|&)\s+(?:replace|re-?install|re-?lay)\b",
    re.I)  # job_for_model writes "Tear out / Rip out" as "demolition" (2026-11-12)


def _and_then_hall_keep(cut: str, text: str) -> bool:
    """Report-only, as on 256332f: "No LVP in the bedroom. (And) then the hall." keeps the cut sentence
 in the asks (bills all three rooms). Only these two named forms, each ending in a period
 (review 2026-11-12: "Then the hall!" / "?" do not)."""
    if not re.fullmatch(r"\s*no\s+lvp\s+in\s+the\s+bedroom\s*", cut or "", re.I):
        return False
    return bool(re.search(
        r"\bno\s+lvp\s+in\s+the\s+bedroom\s*\.\s*(?:(?:and\s+)?then\s+the\s+hall|and\s*\.\s*the\s+hall)\s*\.", text or "", re.I))


_ASK_WORD = re.compile(
    r"\b(?:wants?|wanted|needs?|needed|should|has\s+to|have\s+to|got\s+to|gets?|getting|replac\w*|install\w*|"
    r"remov\w*|reinstall\w*|lay|put)\b", re.I)
# An "it" ask: the next sentence asks for the floor work on it. "Keep it", "leave it", "Do not remove
# it", "Customer / We will remove it", "needs it gone" are not.
_IT_SUBJ = r"(?:(?:the\s+)?(?:customer|owner|homeowner|client)|we|they)?\s*"
_IT_ASK = re.compile(
    rf"^\s*(?:please\s+|then\s+|and\s+|also\s+)?{_IT_SUBJ}(?:"
    r"(?:remove|replace|install|reinstall|re-?lay|lay|tear\s+out|rip\s+out|pull\s+up|take\s+up)\s+(?:it|them)\b"
    r"|(?:remove|replace)\s+and\s+(?:replace|reinstall)\s+(?:it|them)\b"
    r"|(?:remove|replace|lay|install|reinstall)\b\s*$"
    r"|(?:tear|rip|pull|take)\s+(?:it|them)\s+(?:out|up)\b"
    r"|demo\w*\s+(?:it|them)\b|demo\w*\s+and\s+(?:replace|reinstall)\s+(?:it|them)\b"
    r"|install\s+(?:(?:new|the)\s+)?(?:(?:lvp|lvt|flooring)\s+)?over\s+(?:it|them)\b"
    r"|put\s+(?:it|them)\s+(?:there|in|down)\b"
    r"|(?:wants?|needs?)\s+(?:it|them)\b(?!\s+(?:gone|left|to\s+stay|that\s+way|alone|kept|untouched))"
    r"|wants?\s+(?:it|them)\s+(?:replaced|removed|done|installed)\b"
    r"|wants?\s+to\s+(?:remove|replace)\s+(?:it|them)\b"
    r"|(?:lay|put|install)\s+(?:the\s+)?(?:new\s+)?(?:lvp|lvt|flooring)\s+(?:there|in\s+there|in\s+it)\b"
    r"|do\s+(?:it|them)\s+(?:too|as\s+well)\b"
    r"|do\s+(?:the\s+)?(?P<do_room>[a-z]+(?:\s+(?:room|area|nook))?)\s+(?:too|as\s+well)(?:\s*,?\s*please)?\s*[.!?]*\s*$"
    r"|(?:we['’]?d|we\s+would|i['’]?d|i\s+would|(?:the\s+)?(?:customer|homeowner|owner|client)\s+would|they\s+would|she\s+would|he\s+would)\s+like\s+"
    r"(?:(?:it|them)(?:\s+(?:there|in\s+there|installed|replaced|removed|done(?!\s+later)))?|(?:new\s+)?lvp(?:\s+(?:there|in\s+there|installed))?)"
    r"(?:\s+with\s+(?:new\s+)?(?:lvp|lvt))?"
    r"(?:\s*,?\s*(?:too|please|as\s+well|also))*\s*[.!?]*\s*$"
    r"|it\s+needs\s+(?:new\s+)?(?:lvp|lvt|flooring)\b"
    r"|(?:include|add)\s+(?:it|them)(?:\s*,?\s*(?:too|please|as\s+well|also))*\s*[.!?]*\s*$"
    r"|just\s+get\s+rid\s+of\s+(?:it|them)\b"
    r"|(?:just\s+)?(?:tear|rip|pull|take)\s+(?:it|them)\s+all\s+(?:out|up)\b"
    r"|just\s+(?:tear|rip|pull|take)\s+(?:it|them)\s+(?:out|up)\b"
    r"|get\s+rid\s+of\s+(?:it|them)\b"
    r")", re.I)
_IT_INSTALL = re.compile(r"\b(?:replac\w*|install\w*|reinstall\w*|re-?lay|lay|put|over|want|wants|need|needs|done|like|include|add|do)\b", re.I)
_OLD_LVP_ASK = re.compile(
    r"^\s*(?:please\s+|then\s+)?(?:remove|tear\s+out|rip\s+out|pull\s+up|take\s+up)\s+the\s+(?:old|existing)\s+(?:lvp|lvt|flooring|floors?)"
    r"(?:\s+and\s+(?:install|lay|put\s+down)\s+(?:the\s+)?new(?:\s+(?:lvp|lvt|flooring|floors?))?)?\s*$"
    r"|^\s*(?:please\s+|then\s+)?(?:tear|rip|pull|take)\s+(?:it|them)\s+(?:out|up)\s+and\s+(?:replace|reinstall)\s+(?:it|them)\s*$", re.I)
_NOTE_LEAD = re.compile(r"^\s*(?:right\s+now|currently|at\s+the\s+moment|today|now|for\s+now|fyi|note|also|as\s+of\s+now)\s*[:,]?\s*", re.I)
_NOTE_ROOM = (r"(?:(?:master|main|small(?:er)?|other|guest|back|front|kids?|spare|upstairs|downstairs|whole|entire|first|second|third|"
              r"fourth|1st|2nd|3rd|4th|primary|large(?:r)?|big(?:ger)?|little|tiny|babys|rear|north|south|east|west|boys|girls|"
              r"middle|extra|left|right|corner|end|upper|lower)(?:bedroom|bathroom|kitchen|hall|hallway|closet|office|den)s?"  # joined names (lvp_room_text)
              r"|(?:(?:living|dining|family|laundry|master|primary|guest|great|bonus|utility)\s+)?"
              r"(?:rooms?|kitchens?|bed\s*rooms?|bedrooms?|halls?|hallways?|baths?|bathrooms?|closets?|basements?|dens?|offices?|"
              r"foyers?|entry|entryway|attic|garage|porch|landing|nook|pantry|study|laundry|dining|sunroom|loft))")
_NOTE_SUBJECT = (rf"(?:both\s+|all\s+|the\s+)?(?:the\s+)?{_NOTE_ROOM}(?:\s*(?:,\s*and|,|and|&)\s*(?:the\s+)?{_NOTE_ROOM})*"
                 r"(?:\s+(?:floors?|flooring))?(?:\s+(?:already|currently|still|now|also))?")


def _lvp_condition_note(clause: str) -> bool:
    """A pure current-condition note, not an LVP ask (2026-11-12): the sentence (after a lead-in such
 as "Right now", "Currently,", "Note:") starts "<the room(s)> has / have …" or "There is / are
 …", has no ask word (want, need, should, have to, get, replace, install, remove), and is not
 "has (extra / leftover) LVP for the hall". The subject is a room: "Customer / Owner / We have
 the LVP" is owner-supplied material (an ask), and "<room> will have / to have LVP" is an ask."""
    c = _NOTE_LEAD.sub("", (clause or "").strip())
    if re.fullmatch(rf"no\s+(?:old|existing|original)\s+(?:lvp|lvt)\s+in\s+(?:the\s+)?{_NOTE_ROOM}(?:\s+{_NOTE_ROOM})?(?:\s+(?:now|yet))?", c, re.I):
        return True  # "No old LVP in the bedroom." says what is there now; it is not a cut (2026-11-12)
    if _ASK_WORD.search(c) or re.search(
            r"\b(?:has|have|had)\s+(?:the\s+|some\s+|new\s+|extra\s+|leftover\s+|spare\s+|enough\s+)*(?:lvp|lvt)\s+for\b", c, re.I):
        return False
    return bool(re.match(rf"(?:there\s+(?:is|are|was|were)|there['’]s|{_NOTE_SUBJECT}\s+(?:has|have|had))\b", c, re.I))


def _other_lvp_clauses(text: str, skip: list) -> list:
    from job_counts import and_clauses as _and_clauses
    t = text or ""
    for x in skip:
        t = t.replace(x, " ")
    return [c for c in _and_clauses(t) if re.search(r"\blvp\b|\blvt\b|luxury\s+vinyl", c, re.I)]


def _plain_install_ask(text: str, skip: str) -> bool:
    """The job has a plain LVP install clause besides `skip` (not a removal / remove-and-replace)."""
    from job_counts import _LVP_REMOVAL as _jc_removal, and_clauses as _and_clauses, place_text as _place_text
    rooms = _sized_rooms(text)
    for c in _and_clauses((text or "").replace(skip, " ")):
        if re.search(r"\blvp\b|\blvt\b|luxury\s+vinyl", c, re.I) and re.search(r"\b(?:install|lay|put\s+down|add)\b", c, re.I) \
                and not _jc_removal.search(c) and not _REMOVE_AND_REPLACE.search(c):
            # Only a room-less install ("Install LVP.") takes the noted room; "Install LVP in the
            # kitchen. The bedroom has old LVP; remove it." stays the kitchen.
            return not any(_room_ask_re(n).search(_place_text(c)) for n, _a in rooms)
    return False


_OR_NOTE = re.compile(
    r"\s*(?:there\s+(?:is|are|was|were)|there['’]s)\s+no\s+(?:(?:nu[\s-]?core|waterproof|rigid[\s-]core)\s+)?(?:lvp|lvt|flooring)\s+in\s+(?:the\s+)?(?P<a>[a-z]+(?:\s+(?:room|area|nook))?)"
    r"\s*(?:,\s*)?(?:or|nor|/)\s+(?:the\s+)?(?P<b>[a-z]+(?:\s+(?:room|area|nook))?)\b", re.I)


def _or_note_asks(text: str) -> list:
    """(note, replacement) for a kept "There is no LVP in the A or B" note: the room the it-ask names
 ("Install it in the hall", "Customer wants it in the hall"), else the first room ("; replace it")."""
    parts = [p for p in re.split(r"(?<=[.;\n!?])", text or "")]
    out = []
    for i, part in enumerate(parts):
        core = part.strip().rstrip(".;!?").strip()
        m = _OR_NOTE.match(core)
        if not m:
            continue
        nxt = next((p for p in parts[i + 1:] if p.strip().strip(".;!?").strip()), "")
        # Only a real LVP it-ask ("Install it in the kitchen", "Customer wants it in the hall", "; replace
        # it"); "Keep it in the hall" / "We'll talk about it in the morning" leave the note a note.
        if not _IT_ASK.search(nxt.strip()):
            continue
        # The room the it-ask names, when it is a sized room; else the first room of the note
        # ("Put it in the schedule" names no room, like "Replace it").
        sized = {r for r, _a in _sized_rooms(text)}
        named = next((g for g in re.findall(r"\b(?:in|for)\s+(?:the\s+)?([a-z]+(?:\s+(?:room|area|nook))?)\b", nxt, re.I)
                      if g.lower() in sized), None)
        room = named or m.group("a")
        out.append((part, f" Install LVP in the {room}. "))
    return out


def _lvp_note_count(text: str) -> int:
    return sum(1 for p in re.split(r"(?<=[.;\n!?])", text or "")
               if re.search(r"\blvp\b|\blvt\b|luxury\s+vinyl", p, re.I) and _lvp_condition_note(p.strip().rstrip(".;!?").strip()))


def _lvp_condition_sentences(text: str) -> list:
    """Condition sentences to keep out of the asks. A pure note always; a note followed by an "it"
 ask ("The bedroom has old LVP; remove it.") stays an install ask only when the job has a plain
 install of its own — a removal-only or remove-and-replace job never gains an install from it."""
    parts = [p for p in re.split(r"(?<=[.;\n!?])", text or "")]
    out = []
    for i, part in enumerate(parts):
        core = part.strip().rstrip(".;!?").strip()
        if not core or not re.search(r"\blvp\b|\blvt\b|luxury\s+vinyl", core, re.I) or not _lvp_condition_note(core):
            continue
        nxt = next((p for p in parts[i + 1:] if p.strip().strip(".;!?").strip()), "")
        m_it = _IT_ASK.search(nxt.strip())
        # "Do the hall too" asks for the noted room only; "Do the trim / bedroom too" is not an ask
        # about the noted room (whether the other room is added is a separate ruling).
        if m_it and m_it.groupdict().get("do_room") and not re.search(rf"\b{re.escape(m_it.group('do_room'))}s?\b", core, re.I):
            m_it = None
        # "There is no LVP in the hall or bedroom now. Install it." — "it" is not one room: a pure note
        # (as on f6277d5, pending a ruling).
        if m_it and _OR_NOTE.match(core) and re.match(r"\s*(?:please\s+)?install\s+(?:it|them)\s*[.!?]*\s*$", nxt, re.I):
            m_it = None
        # "Replace it / install it / lay it / want it there" asks for the floor in that room; "remove
        # it" alone does after a room-less install ("Install LVP. The bedroom has old LVP; remove it.")
        # or when the note is the only LVP in the job ("The bedroom has old LVP. Remove it.").
        if m_it and (
                _IT_INSTALL.search(nxt) or _plain_install_ask(text, part) or not _other_lvp_clauses(text, [part, nxt])):
            continue
        out.append(part)
    return out


def _old_lvp_referral(text: str) -> Optional[list]:
    """ "The bedroom has old LVP. Remove the old LVP (and install new LVP)." → the bedroom, both sides
 (2026-11-12): the note names the room, the next sentence asks for the floor work on it."""
    parts = [p for p in re.split(r"(?<=[.;\n!?])", text or "")]
    rooms = _sized_rooms(text)
    for i, part in enumerate(parts):
        core = part.strip().rstrip(".;!?").strip()
        if not core or not re.search(r"\blvp\b|\blvt\b", core, re.I) or not _lvp_condition_note(core):
            continue
        nxt = next((p for p in parts[i + 1:] if p.strip().strip(".;!?").strip()), "")
        if not _OLD_LVP_ASK.search(nxt.strip().rstrip(".;!?")):
            continue
        named = [(n, a) for n, a in rooms if _room_ask_re(n).search(core)]
        # Only when every other LVP ask is a room-less plain install ("Install LVP. The bedroom has old
        # LVP. Remove the old LVP."). "Install LVP in the kitchen / in both rooms / throughout", a
        # "Remove the LVP" or a "Remove and replace the LVP" keeps its own scope.
        from job_counts import _LVP_REMOVAL as _jc_removal, place_text as _place_text
        others = _other_lvp_clauses(text, [part, nxt])
        blocked = any(
            _room_ask_re(n).search(_place_text(c)) for c in others for n, _a in rooms
        ) or any(
            re.search(r"\b(?:both|all|each|every)\s+(?:the\s+)?rooms?\b|\bthroughout\b|\beverywhere\b", c, re.I)
            or _jc_removal.search(c) or _REMOVE_AND_REPLACE.search(c) for c in others)
        if named and not blocked:
            return named
    return None


# A known room name before a size the plain reader misses (review 2026-11-13): unmarked feet
# ("Bedroom 10x10", "12 x 12"), "Kitchen: 12' x 12'", "Kitchen (12' x 12')", "Kitchen is 12' x 12'",
# and a stated area ("the bedroom (200 sf)", "bedroom: 200 sf", "bedroom, about 200 sf", "The bedroom is
# 200 sf"). Only after a room word, so "2x4" framing and "House is 1200 sf" never read as rooms.
_ROOM_VOCAB = (r"(?:(?:master|guest|primary|living|dining|family|laundry|great|bonus|utility|mud|sun|main|small|spare|second)\s+)?"
               r"(?:kitchen|bedroom|bathroom|bath|hall|hallway|closet|den|office|pantry|foyer|entry|nook|laundry|study|loft|basement|"
               r"room|sunroom|mudroom|"
               r"(?:master|main|small(?:er)?|other|guest|back|front|kids?|spare|upstairs|downstairs|whole|entire|first|second|third|"
               r"fourth|1st|2nd|3rd|4th|primary|large(?:r)?|big(?:ger)?|little|tiny|babys|rear|north|south|east|west|boys|girls|middle|"
               r"extra|left|right|corner|end|upper|lower)(?:bedroom|bathroom|kitchen|hall|hallway|closet|office|den))")
_ROOM_SIZE_MORE = re.compile(
    rf"(?i)\b({_ROOM_VOCAB})\s*(?::|\(|=|,|\s+is|\s*,?\s+(?:which|that)\s+(?:is|measures)|\s+measures|\s+measuring)?\s*\(?\s*(?:approximately\s+|approx\.?\s+|about\s+|around\s+|roughly\s+)?"
    r"(\d+(?:\.\d+)?)\s*(?:'|’|ft\.?|feet)?\s*(?:[x×]|\s+by\s+)\s*(\d+(?:\.\d+)?)(?!\d|\.\d)(?:\s*(?:'|’|ft\.?|feet))?(?:\s*[x×]\s*\d+(?:\.\d+)?(?!\d|\.\d))?")
# A size the plain reader misses is a room's size only when it is not a product's size (review
# 2026-11-14: "closet 30x80 door", "Bathroom 12x24 tile", "Kitchen 3x6 subway backsplash", "2x4 ceiling
# tiles", "Hall: 3x5 rug").
_SIZE_IS_PRODUCT = re.compile(
    r"(?i)^\s*(?:['’\"]|in\.?|inch(?:es)?|-)?\s*(?:[a-z]+\s+){0,2}?(?:doors?|tiles?|backsplash|subway|ceiling|windows?|rugs?|planks?|"
    r"shelf|shelves|shelving|tubs?|vanity|vanities|cabinets?|panels?|sheets?|boards?|mirrors?|fans?|lights?|pavers?|mosaic|"
    r"slab|counter(?:top)?s?|island|sink|shower|beams?|joists?|studs?|lumber|trim|baseboards?|frames?|openings?|vents?|registers?|partitions?)\b")
# A stated room area; never a total ("244 sf total") or another trade's area ("200 sf of drywall",
# "20 sf of it is the closet"); "of LVP / flooring" is still the floor (review 2026-11-14).
_AREA_UNIT = (r"(\d{2,5})\s*(?:sf|sq\.?\s*(?:ft|feet)\.?|square\s+(?:feet|ft\.?)|sqft|ft2|ft²)(?![a-z0-9])(?!\s*total)"
              r"(?!\s+of\s+(?!(?:new\s+|the\s+)?(?:lvp|lvt|luxury|vinyl|floor|flooring|planks?|space)\b))(?:\s*\))?")
_AREA_ABOUT = r"(?:about\s+|approx\.?\s+|approximately\s+|around\s+|roughly\s+|~\s*|\+/-\s*|±\s*|est\.?\s+|estimated\s+)?"
_ROOM_AREA = re.compile(
    rf"(?i)\b({_ROOM_VOCAB})(?P<sep>\s*\(\s*{_AREA_ABOUT}|\s*:\s*|"
    rf"\s*[,;]\s*{_AREA_ABOUT}|\s*[-–—~]\s*|"
    rf"\s*,?\s+(?:which\s+|that\s+)?(?:is|measures|measuring)\s+{_AREA_ABOUT}|\s*,?\s+that['’]s\s+{_AREA_ABOUT})"
    + _AREA_UNIT)
# "the bedroom. It is 200 sf." / "That's 200 sf."
# A bare "200 sf." sentence after the room is the same (the job reader turns "kitchen; 200 sf." into two
# sentences; review 2026-11-14).
_ROOM_AREA_IT = re.compile(rf"(?i)\b({_ROOM_VOCAB})\s*\.\s+(?:(?:it|that)(?:['’]s|\s+is|\s+measures)\s+)?{_AREA_ABOUT}" + _AREA_UNIT
                           + r"(?=\s*(?:[.;!?\n]|$))")


def _sized_rooms(text: str) -> list:
    """[(name, sf)] for the sized rooms, in the order typed. A leading "and" / "the" / "a" is never part
 of a two-word name ("and nook 6' x 8'" is the nook, 2026-11-12). Also the room-word forms of
 _ROOM_SIZE_MORE / _ROOM_AREA, named the same way ("master bedroom 12x14" is "bedroom"); a size or
 area typed for a room that is already sized replaces its size (the last room of that name), never
 adds a room (review 2026-11-14)."""
    return list(_sized_rooms_cached(text or ""))


@functools.lru_cache(maxsize=8192)
def _sized_rooms_cached(text: str) -> tuple:
    found = []
    spans = []
    for m in _NAMED_ROOM_SIZE.finditer(text):
        words = m.group(1).lower().split()
        if len(words) == 2 and words[0] in _NOT_ROOM_NAME:
            words = words[1:]
        if words[0] in _NOT_ROOM_NAME:
            continue
        if _SIZE_IS_PRODUCT.match(text[m.end():m.end() + 40]):
            continue
        found.append((m.start(), (" ".join(words), float(m.group(2)) * float(m.group(3)))))
        spans.append(m.span())
    for rx, area in ((_ROOM_SIZE_MORE, False), (_ROOM_AREA, True), (_ROOM_AREA_IT, True)):
        num = 3 if rx is _ROOM_AREA else 2
        for m in rx.finditer(text):
            if any(a <= m.start(num) < b or a <= m.start() < b for a, b in spans):
                continue
            words = re.sub(r"\s+", " ", m.group(1).lower()).split()
            if (len(words) == 1 and words[-1] in ("rooms", "areas")) or re.search(r"(?i)\b(?:both|two|three|all|every|each|[2-4])\s+(?:of\s+the\s+)?$", text[max(0, m.start() - 14):m.start()]):
                continue  # "both rooms, about 300 sf" is the stated total, never a room's area
            name = " ".join(words) if len(words) == 2 and words[1] in ("room", "area", "nook") else words[-1]
            if area:
                sf = float(m.group(num))
                if (rx is _ROOM_AREA_IT or rx is _ROOM_AREA) and re.search(
                        r"(?i)(?:\band|,|&|/)\s+(?:the\s+)?$", text[max(0, m.start() - 12):m.start()]) \
                        and not list_area_is_the_rooms(text, m.start(), sf):
                    continue  # "… kitchen and bedroom, 244 sf." / ". It is 200 sf." is the stated total (Ed ruling 2)
            else:
                d1, d2 = float(m.group(2)), float(m.group(3))
                if _SIZE_IS_PRODUCT.match(text[m.end():m.end() + 40]) or not (3 <= d1 <= 80 and 3 <= d2 <= 80):
                    continue
                sf = d1 * d2
            if sf <= 0:
                continue
            same = [i for i, (_p, (n, _a)) in enumerate(found) if n == name]
            # A stated area, a size in parentheses, or "the bedroom is 12' x 14'" restates a named room's
            # size; a second plain header size ("master bedroom 12x14 and bedroom 10x10") is another room.
            restates = area or re.search(r"(?i)\(|=|,|\bis\b|\bmeasur", text[m.end(1):m.start(num)])
            if same and restates:
                i = same[-1]
                found[i] = (found[i][0], (name, sf))
                spans.append(m.span())
                continue
            found.append((m.start(), (name, sf)))
            spans.append(m.span())
    return tuple(r for _p, r in sorted(found, key=lambda x: x[0]))


def _room_ask_re(name: str) -> re.Pattern:
    """The room as an ask may name it: the sized name, or the last word of a sized "breakfast nook" /
 "dining area" / "living area" ("the nook", "the area") when no other word leads it."""
    words = name.split()
    pat = rf"\b{re.escape(name)}s?\b"
    if len(words) == 2 and words[1] in ("nook", "area"):
        pat += rf"|(?:^|\b(?:the|and|a|an|in|of|this|that)\s+|[,&]\s*){words[1]}s?\b"
    return re.compile(pat, re.I)


def _closet_owner_re(rooms: list) -> re.Pattern:
    """ "<room> closet": a room word or a sized room name (not "closet" itself) before closet."""
    names = [re.escape(n) for n, _a in rooms if n not in ("closet", "closets")]
    owners = "|".join([_CLOSET_OWNER_WORDS] + names)
    return re.compile(rf"\b((?:{owners}))s?\s+closets?\b", re.I)


def lvp_room_breakdown(job: str, purpose: str = "install") -> Optional[list]:
    """[(label, sf or None)] for LVP with no stated sf over two or more named areas.
 Fewer than two areas → None."""
    use = _lvp_named_areas(job, purpose)
    return use if use and len(use) >= 2 else None


def lvp_single_closet(job: str, purpose: str = "install") -> Optional[tuple]:
    """("<room> closet", sf) when the LVP ask names only a "<room> closet" and the job sizes a closet
 (2026-11-12): it bills as "in the closet" does, never the room's sf. Unsized → None."""
    use = _lvp_named_areas(job, purpose)
    if use and len(use) == 1 and use[0][0].endswith(" closet") and use[0][1]:
        return use[0]
    return None


def _lvp_named_areas(job: str, purpose: str = "install") -> Optional[list]:
    from job_counts import range_sized_scope as _sized_scope
    with _sized_scope(n for n, _a in _sized_rooms(lvp_reader_text(raw_job_text(job or "")))):
        return _lvp_named_areas_impl(job, purpose)


_LAST_LVP_CUT: dict = {}
# The rooms the reader itself cut on the last read (demo only, "… then new carpet", "taken away").
_LAST_LVP_GONE: dict = {}


def lvp_house_sized_rooms_sf(job: str) -> Optional[tuple]:
    """(sf, basis) when a house / living-sf job sizes rooms and its LVP install ask names no room
 ("1200 sf house. Kitchen 12' x 12'. Install LVP."): the sized rooms, never the house sf (9:47 PM, answer 6). None otherwise."""
    raw = raw_job_text(job or "")
    if not (_parse_living_sf(raw) or _job_scopes_living_floor(raw)):
        return None
    from job_counts import stated_lvp_sf as _stated
    if _stated(raw):
        return None
    rooms = _sized_rooms(lvp_reader_text(raw))
    got = _house_rooms(job)
    if not rooms or not got:
        return None
    unsized, sized, roomless = got
    if sized and not roomless:
        # The asks name sized rooms (and maybe unsized ones, held): those rooms, never the house sf.
        use = [(n, a) for n, a in rooms if n in sized and a]
        total = round(sum(a for _n, a in use), 1)
        if total > 0:
            return total, (f"sum of {len(use)} stated rooms" if len(use) > 1 else f"the {lvp_room_label(use[0][0])} ({total:g} sf)")
        return None
    if not roomless or unsized or sized or lvp_reader_cut_rooms(job or ""):
        return None
    total = round(sum(a for _n, a in rooms if a), 1)
    if total <= 0:
        return None
    return total, (f"the {lvp_room_label(rooms[0][0])} ({total:g} sf)" if len(rooms) == 1 else f"sum of {len(rooms)} stated rooms")


def _lvp_named_sized_room(job: str) -> Optional[tuple]:
    """(name, sf) when the LVP install asks name exactly one sized room ("Install LVP in the bedroom."),
 else None (house header)."""
    text = lvp_reader_text(raw_job_text(job or ""))
    rooms = _sized_rooms(text)
    if not rooms:
        return None
    hit = []
    for clause in re.split(r"[.;\n!?]+", text):
        if not re.search(r"(?i)\b(?:install|lay|put\s+down|new)\b[^.;]*\b(?:lvp|lvt|luxury\s+vinyl)\b", clause) and not re.match(
                r"(?i)\s*(?:new\s+)?(?:lvp|lvt|luxury\s+vinyl)(?:\s+(?:flooring|floors?|planks?))?\s+(?:in|for|on)\b", clause):
            continue  # an install ask, or a bare "LVP in the bedroom." (review 2026-11-13)
        # "The bedroom needs (LVP removed and) new LVP." / "The bedroom gets new LVP.": the subject room is
        # the install room (review 2026-11-14, seventh pass).
        subj = re.match(r"(?i)\s*(?:the\s+)?(.+?)\s+(?:needs?|gets?|will\s+get|should\s+get|is\s+getting)\b", clause)
        replaced = re.search(r"(?i)\band\s+(?:a\s+)?new\s+(?:lvp|lvt|luxury\s+vinyl)\b", clause)
        if re.search(r"(?i)\b(?:remov\w*|tear|rip|demo\w*|pull(?:ed)?\s+up)\b", clause) and not (subj and replaced):
            continue
        tail = re.search(r"(?i)\b(?:in|for|on)\s+(?:the\s+)?(.*)$", clause)
        if not tail and subj and any(_room_ask_re(n).search(subj.group(1)) for n, _a in rooms):
            tail = subj
        if not tail:
            return None  # a room-less ask covers the job
        for n, a in rooms:
            if _room_ask_re(n).search(tail.group(1)) and (n, a) not in hit:
                hit.append((n, a))
    return hit[0] if len(hit) == 1 else None


_PLACE_TAIL = r"(?:area|floor|floors|side|space|nook|end|part|portion)"


def _note_place_rooms(place: str, sized: list) -> set:
    """The sized rooms a "No old LVP in the <place>." note names. Each listed place is
 read on its own: a sized place of that name, or ending in a sized place's name, is that place
 ("closet", "bedroom closet" with a sized closet, "kitchen nook" with a sized nook, "master
 bedroom"); otherwise any qualifier before a room and "area / floor / side / nook" after it are that
 room ("main / small / other / whole / front / kid's bedroom", "bedroom area", "kitchen nook" with no
 sized nook); a room word followed by another room word is that other place ("hall bath",
 "bedroom closet" or "kitchen pantry" with no sized closet / pantry)."""
    alias = {"hallway": "hall", "bath": "bathroom"}
    out: set = set()
    names = sorted(sized, key=len, reverse=True)

    def _ends(core):
        words = core.split()
        if words and words[-1].rstrip("s") in alias and alias[words[-1].rstrip("s")] in names:
            return alias[words[-1].rstrip("s")]
        return next((n for n in names if re.search(rf"(?:^|\s){re.escape(n)}s?$", core)), None)

    for item in re.split(r"(?i)\s*(?:,|\band\b|\bor\b|\bnor\b|&|/)\s*", place or ""):
        x = re.sub(r"(?i)^(?:the|either|both|that|this)\s+", "", re.sub(r"\s+", " ", item.strip().lower()))
        if not x:
            continue
        hit = _ends(x)
        core = x
        while not hit:
            m_t = re.fullmatch(rf"(.+?)\s+{_PLACE_TAIL}", core)
            if not m_t:
                break
            core = m_t.group(1)
            hit = _ends(core)
        if hit:
            out.add(hit)
    return out


# "Both rooms need / will have / get … LVP …" (work asked of both rooms).
_BOTH_ROOMS_LVP = re.compile(
    r"(?i)(?:^|(?<=[.;!?\n]))\s*both\s+rooms\s+(?:need|needs|will\s+have|will\s+get|to\s+have|to\s+get|should\s+have|get|are\s+getting)\b"
    r"[^.;!?\n]*\b(?:lvp|lvt|luxury\s+vinyl|vinyl\s+planks?|nu[\s-]?core)\b[^.;!?\n]*[.;!?]?")
# "Install LVP in both rooms." — not "… in both rooms up to the closet door" (the door names the room
# left out, so the two rooms are known; a682141-era keep).
_LVP_ANY_WORD = r"(?:lvp|lvt|luxury\s+vinyl(?:\s+planks?)?|vinyl\s+planks?(?:\s+flooring)?|nu[\s-]?core)"
# "Install / New / Lay LVP (vinyl plank, luxury vinyl) in both rooms.", "LVP in / for both rooms.", "LVP goes
# in both rooms.", "Both rooms LVP." (review 2026-11-14: every LVP word, with or without a verb).
_BOTH_ROOMS_ASK = re.compile(
    r"(?i)(?:^|(?<=[.;!?\n]))"
    rf"(?:[^.;!?\n]*\b{_LVP_ANY_WORD}\b[^.;!?\n]*\b(?:in|for|on|throughout|into)\s+both\s+rooms\b"
    rf"|\s*both\s+rooms\s*(?::|,|-)?\s*(?:new\s+)?{_LVP_ANY_WORD}\b)[^.;!?\n]*[.;!?]?")
_BOTH_ROOMS_NOTE = re.compile(r"(?i)(?:^|(?<=[.;!?\n]))\s*both\s+rooms\s+(?:both\s+)?(?:has|have|had)\b")


def _both_rooms_asks(text: str) -> list:
    """"Install LVP in both rooms …" matches, except "… up to the <sized room> door", which names the room
 left out (9:34 PM, C: an unsized closet / doorway / front door does not)."""
    names = [n for n, _a in _sized_rooms(lvp_room_text(text or ""))]
    out = []
    for m in _BOTH_ROOMS_ASK.finditer(text or ""):
        door = re.search(r"(?i)\bup\s+to\s+(?:the\s+)?([a-z]+(?:\s+[a-z]+)?)\s+(?:doors?|doorways?|thresholds?)\b", m.group(0))
        # The door's own room is the last room word before "door": "hall door" is the hall's, "hall
        # closet door" a closet's (review 2026-11-14).
        if door and any(re.search(rf"(?i)(?:^|\s){re.escape(n)}s?$", door.group(1).strip()) for n in names):
            continue
        out.append(m)
    return out


def lvp_both_rooms_held(job: str) -> bool:
    """"Both rooms …" about LVP on a job with three or more sized rooms is not guessed:
 that piece is a HOLD that asks which rooms; the rest of the job bills."""
    text = lvp_both_rooms_words(raw_job_text(job or ""))
    if len({n for n, _a in _sized_rooms(lvp_room_text(text))}) < 3:
        return False
    if _BOTH_ROOMS_LVP.search(text) or _both_rooms_asks(text):
        return True
    # "Both rooms have old LVP. Tear it out. Demo only.": which two rooms are demo only is not known.
    return bool(_BOTH_ROOMS_NOTE.search(text)) and bool(lvp_demo_only_rooms(text))


def _strip_both_rooms(text: str) -> str:
    """The job without its held "Both rooms …" LVP sentences (three or more sized rooms)."""
    if len({n for n, _a in _sized_rooms(lvp_room_text(text or ""))}) < 3:
        return text or ""
    # "Install LVP in both rooms …" stays in the text (other trades read it, e.g. an entry door); its
    # LVP lines are held through lvp_all_rooms_cut.
    return _BOTH_ROOMS_LVP.sub(" ", lvp_both_rooms_words(text or ""))


def lvp_reader_cut_rooms(job: str) -> set:
    """The sized rooms the LVP room reader settles by itself: a demo-only note's room, a room that gets
 new carpet / tile / hardwood, a room whose LVP is taken / hauled away, and a room that "needs LVP
 pulled up and new LVP / flooring" (review 2026-11-13)."""
    _LAST_LVP_GONE.pop("install", None)
    _lvp_named_areas(job, "install")
    return set(_LAST_LVP_GONE.get("install", set()))


def _lvp_named_areas_impl(job: str, purpose: str = "install") -> Optional[list]:
    """The areas behind lvp_room_breakdown, with no two-area minimum.

 The rooms the LVP ask names (or every sized room for "Install LVP" / "both rooms"). A closet
 named as "<room> closet" is its own area: its sf only when the job sizes a closet, else None
 (never the room's size). Fewer than two areas → None. purpose="install" reads the install
 clauses; "removal" reads the removal ones.

 The areas are read from the job as typed (raw_job_text), the text Shop reads, so the board
 and Shop name the same rooms; job_for_model's rewrites ("We are no LVP, no in, no bedroom")
 never decide a room (2026-11-12).
 """
    # The same deterministic synonyms the board's rewrite applies ("vinyl plank" = LVP), on the
    # typed text, so the room reader and Shop read LVP the same way (2026-11-12).
    text = lvp_reader_text(raw_job_text(job or ""))
    rooms = _sized_rooms(text)
    closet_owner = _closet_owner_re(rooms)
    if len(rooms) < 2 and not (rooms and closet_owner.search(text)):
        return None
    # LVP clauses, split on "and" too ("Remove the LVP in the kitchen and install LVP in the
    # bedroom"). purpose="install" reads the install clauses; "removal" reads the removal ones.
    from job_counts import (_LVP_REMOVAL as _jc_removal, _sized_room_names as _jc_sized, and_clauses as _and_clauses,
                            inline_not_rooms as _inline_not, lvp_scope_cuts as _cuts)

    #true room exclusions / limits. Their sentences are not LVP asks ("No
    # LVP in the hall" never names the hall as the place).
    raw = text  # already the typed job (with trade synonyms)
    excluded, limit, raw_cut_sentences = _cuts(raw)
    include = set(getattr(_cuts, "include", set()) or set())
    cut_sentences = list(raw_cut_sentences)
    if raw != text:
        # the rewrite's own wording of an LVP cut ("no LVP in the hall, no bedroom"), for the asks only
        cut_sentences += _cuts(text, drop_synthetic=True)[2]
    ask_text = text
    if lvp_both_rooms_held(job):
        # Ed A / C: a held "Install LVP in both rooms …" names no room for the reader.
        for m_b in reversed(_both_rooms_asks(ask_text)):
            ask_text = ask_text[:m_b.start()] + " " + ask_text[m_b.end():]
    # "The bedroom has old LVP. Remove the old LVP (and install new LVP)." — the work is the bedroom.
    referred = _old_lvp_referral(raw)
    if referred is not None:
        return referred
    and_then_keep = any(_and_then_hall_keep(c, raw) for c in cut_sentences)
    # Condition notes are read from the typed job too: the rewrite can drop the "it" of an it-ask
    # ("…; tear it out." → "demolition.").
    for note, repl in _or_note_asks(raw):
        ask_text = ask_text.replace(note, repl)
    raw_notes = [n for n in _lvp_condition_sentences(raw) if not _OR_NOTE.match(n.strip())] + \
        [n for n in _lvp_condition_sentences(raw) if _OR_NOTE.match(n.strip()) and n in ask_text]
    for note in raw_notes:
        core = note.strip()
        if core and core in ask_text:
            ask_text = ask_text.replace(core, " ")
        elif core and core.rstrip(".;!?").strip() in ask_text:
            ask_text = ask_text.replace(core.rstrip(".;!?").strip(), " ")
    if raw != text and len(raw_notes) == _lvp_note_count(raw):
        # Every typed note is a pure note: drop the rewrite's copies too ("There is no LVP in the hall
        # or bedroom now." is rewritten "… in the hall, no bedroom now.").
        for note in _lvp_condition_sentences(text):
            core = note.strip()
            if core and core in ask_text:
                ask_text = ask_text.replace(core, " ")
    for cut in cut_sentences:
        # Only a cut that mentions LVP itself could be read as an ask; the other cut sentences stay
        # in place so the sentences around them join as before. A cut that a room list continues
        # ("No LVP in the bedroom. Then the hall.") also stays (report-only, as on 256332f).
        if re.search(r"\blvp\b|\blvt\b|luxury\s+vinyl", cut, re.I) and not _and_then_hall_keep(cut, raw):
            # "No LVP in the bedroom! Then the hall.": the "!" goes with the cut, so the next sentence
            # still reads as the rest of the list (as ". Then the hall." does).
            ask_text = re.sub(re.escape(cut) + r"\s*[!?]", ". ", ask_text).replace(cut, " ")
    sized_names = _jc_sized(text)

    # A remove-and-replace / replace clause is on both sides: its install side reads the same joined
    # clause as the removal side ("Remove and replace the LVP in the kitchen. Then the bedroom.",
    # 2026-11-12).
    lvp_clauses = [
        c for c in _and_clauses(ask_text)
        if re.search(r"\blvp\b|\blvt\b|luxury\s+vinyl", c, re.I)
        and (bool(_jc_removal.search(c)) == (purpose == "removal")
             or (purpose == "install" and _REMOVE_AND_REPLACE.search(c)))
    ]
    # "Customer has LVP. Install in the kitchen.": with owner-supplied LVP, an install clause that names
    # no other trade is the LVP ask (2026-11-12).
    if purpose == "install" and re.search(
            r"\b(?:customer|owner|homeowner|client|we|they)\s+(?:already\s+)?(?:has|have|bought|purchased|got)\s+(?:the\s+)?(?:new\s+)?(?:lvp|lvt)\b",
            ask_text, re.I):
        from job_counts import _TRADE_NOUN as _jc_trade
        for c in _and_clauses(ask_text):
            # An LVP install: no object, or it / LVP / flooring; not "Install the dishwasher in the
            # kitchen", and not "… in the hall too" (an addition, the job stays as asked).
            prev = ask_text[:max(ask_text.find(c), 0)]
            prev_sent = re.split(r"[.;\n]+", prev.rstrip(" .;\n"))[-1] if prev.strip() else ""
            if re.match(r"\s*(?:and\s+|then\s+|please\s+)?(?:we\s+)?(?:install|lay|put)(?:\s+(?:it|them|(?:the\s+)?(?:new\s+)?(?:lvp|flooring|floors?|planks?)))?"
                        r"(?:\s+down)?\s+(?:in|on|throughout)\b", c, re.I) \
                    and not re.search(r"\b(?:too|also|as\s+well)\b", c, re.I) \
                    and not (re.search(r"\b(?:it|them)\b", c, re.I) and re.search(
                        r"\b(?:install|replace|hang|mount|put)\s+(?:the\s+|a\s+|an\s+|new\s+)*(?!lvp\b|flooring\b|floors?\b|planks?\b)[a-z]+", prev_sent, re.I)) \
                    and not _jc_trade.search(c) and c not in lvp_clauses:
                lvp_clauses.append(c)
    if not lvp_clauses:
        lvp_clauses = [c for c in re.split(r"[.;\n]+", ask_text)
                       if re.search(r"\blvp\b|\blvt\b|luxury\s+vinyl", c, re.I)]
    sized_closet = next((a for n, a in rooms if n in ("closet", "closets")), None)
    named: list = []
    every = False
    # "The kitchen and bedroom will have LVP." / "Both rooms to have LVP.": the and-split leaves only
    # the last room on the LVP clause, so the subject list is read whole (2026-11-12).
    from job_counts import _room_list_re as _jc_rl
    gone_cut: set = set()
    need_named: set = set()
    if purpose == "install":
        # A demo-only tear-out after an LVP condition note: that room gets no install (review 2026-11-13).
        _demo = lvp_demo_only_rooms(raw_job_text(job or ""))
        gone_cut |= {n for n, _a in rooms if _demo_room_hit(n, _demo, [x for x, _y in rooms])}
    def _both(sent: str) -> str:
        # "Both rooms / All (the) rooms need …" names the sized rooms (the first two for "both"),
        # as "The kitchen and bedroom need …" does (review 2026-11-13).
        m_b = re.match(r"(?i)(\s*)(both\s+rooms|all\s+(?:the\s+|of\s+the\s+)?rooms|every\s+room)\b", sent)
        if not m_b or len(sized_names) < 2:
            return sent
        if m_b.group(2).lower().startswith("both") and len(sized_names) >= 3:
            return ""  # not guessed; held (lvp_both_rooms_held)
        pick = sized_names if m_b.group(2).lower().startswith("both") else sized_names
        return m_b.group(1) + " and ".join(pick) + sent[m_b.end():]

    for sent in map(_both, re.split(r"[.;\n!?]+", _trade_words_only(lvp_room_text(raw_job_text(job or ""))))):
        # "… needs LVP taken away / off": removal, and no install in that room (review 2026-11-12).
        m_gone = re.fullmatch(rf"\s*(?:both\s+|all\s+)?(?P<r>{_jc_rl(sized_names)})\s+needs?\s+(?:the\s+)?(?:old\s+|existing\s+)?"
                              r"(?:lvp|lvt)\s+(?:taken|hauled)\s+(?:away|off|out|to\s+the\s+(?:curb|dump|trash|landfill))\b.*", sent, re.I)
        if m_gone and re.fullmatch(r"(?is).*\btaken\s+out\b.*", sent) and not re.search(r"\bhauled\b", sent, re.I):
            m_gone = None  # "taken out" keeps its own rule below
        # "… taken away and replaced" is held with "pulled up and replaced" (review 2026-11-13).
        if m_gone and _LVP_HELD_REPLACED.search(sent):
            m_gone = None
        if m_gone and purpose == "install" and not lvp_need_new_lvp(sent, join=False):
            gone_cut |= {n for n, _a in rooms if _room_ask_re(n).search(m_gone.group("r"))}
    for sent in re.split(r"[.;\n!?]+", text):
        # "Remove the LVP. No existing / old LVP in the bedroom.": that room has none to remove (2026-11-12).
        m_none = re.fullmatch(r"\s*no\s+(?:old|existing|original)\s+(?:lvp|lvt)\s+in\s+(?:the\s+)?(?P<r>[a-z'’ ,&/-]+?)\s*", sent, re.I)
        if m_none and purpose == "removal":
            gone_cut |= _note_place_rooms(m_none.group("r"), [n for n, _a in rooms])
    for sent in map(_both, re.split(r"[.;\n!?]+", ask_text)):
        m_wh = re.fullmatch(rf"\s*(?:both\s+|all\s+)?(?P<r>{_jc_rl(sized_names)})\s+(?:will\s+have|to\s+have|should\s+have|will\s+get|to\s+get|gets?|are\s+getting|is\s+getting|needs?|need\s+new)\s+"
                            r"(?:new\s+|the\s+)?(?:old\s+|existing\s+)?(?:lvp|lvt|luxury\s+vinyl)\b.*", sent, re.I)
        replaced = _LVP_HELD_REPLACED.search(sent)
        if m_wh and replaced and re.search(r"\b(?:pulled|torn|taken|ripped|hauled)\b", sent, re.I):
            continue  # held for the reuse ruling: read by the and-split only, as on bd05e4e (2026-11-12)
        if m_wh and re.search(r"\b(?:removed|(?:taken|hauled)\s+(?:up|out|away|off)|pulled(?:\s+(?:up|out))?|gone|ripped(?:\s+(?:up|out))?|torn(?:\s+(?:up|out))?|out)\b", sent, re.I):
            subject = [(n, a) for n, a in rooms if _room_ask_re(n).search(m_wh.group("r"))]
            if purpose == "install":
                # "… needs LVP pulled up and new LVP (laid)" also installs in the subject rooms.
                # "then / and then / with new LVP" read as "and new LVP"; "new flooring" is new LVP here
                # (review 2026-11-13).
                if lvp_need_new_lvp(sent):
                    named.extend(x for x in subject if x not in named)
                    need_named |= {n for n, _a in subject}
                # "… and new carpet / tile" or "taken away / off": that room gets no LVP install, also
                # after a room-less "Install LVP." (review 2026-11-12).
                if re.search(rf"{_LVP_THEN_JOIN}(?:a\s+)?new\s+(?:carpet|tile|hardwood|laminate|wood)\b|\btaken\s+(?:away|off)\b", sent, re.I):
                    gone_cut |= {n for n, _a in subject}
            # "The bedroom needs LVP removed." is a removal (2026-11-12); "The kitchen and bedroom need
            # LVP removed." removes from every room of the subject ("… removed and replaced" is held).
            if purpose == "removal" and not replaced:
                named.extend(x for x in subject if x not in named)
            m_wh = None
        if m_wh and purpose == "install":
            for name, area in rooms:
                if _room_ask_re(name).search(m_wh.group("r")) and (name, area) not in named:
                    named.append((name, area))
    amb_cut = lvp_ambiguous_room(job)
    if amb_cut.get("cut_sentence") and any(n == amb_cut["base"].replace(" ", "") for n, _a in rooms):
        # only beside a plain sized bedroom (Ed 9:47 answer 5); "MS. Install LVP. No LVP in the bedroom." stays
        # $N with the HOLD (9:34 PM, B)
        # "Install LVP. Not in / Skip the master bedroom." on a guest + bedroom header: the cut room is not known,
        # so no sized bedroom is guessed (its HOLD asks which); the rest bills (review 2026-11-15, item 6).
        excluded = set(excluded or ()) | {n for n, _a in rooms if n.endswith(amb_cut["base"].replace(" ", ""))}
    excluded = set(excluded or ()) | gone_cut
    _LAST_LVP_CUT[purpose] = set(excluded)
    _LAST_LVP_GONE[purpose] = set(gone_cut) | need_named
    # A note kept as an ask ("The bedroom and hall have old LVP. Tear it out.") names every room of its
    # subject; the and-split would leave only the last one.
    for sent in re.split(r"[.;\n!?]+", ask_text):
        m_note = re.fullmatch(rf"\s*(?:both\s+|all\s+)?(?P<r>{_jc_rl(sized_names)})(?:\s+(?:floors?|flooring))?(?:\s+(?:both|all))?\s+(?:has|have|had)\s+(?:old\s+|existing\s+)?"
                              r"(?:lvp|lvt|luxury\s+vinyl)\b.*", sent, re.I)
        if m_note and re.search(r"\b(?:remov\w*|pulled|torn|(?:taken|hauled)\s+(?:up|out|away|off)|ripped|gone|out)\b", sent, re.I):
            m_note = None  # "The bedroom had LVP removed last year." adds no install (2026-11-12)
        if m_note and purpose == "install":
            for name, area in rooms:
                if _room_ask_re(name).search(m_note.group("r")) and (name, area) not in named:
                    named.append((name, area))
    inline_cut: set = set()
    for clause in lvp_clauses:
        # "…from the kitchen to the bedroom, not the hall": the hall is cut, not asked.
        clause, cut_here = _inline_not(clause, sized_names)
        inline_cut |= set(cut_here)
        from job_counts import door_boundary_rooms as _door_rooms
        # "in both rooms up to the bedroom door" with two sized rooms names both; "all / each / every
        # room(s) up to the closet door" (or "both rooms" with more rooms) still stops at the door.
        if not (re.search(r"\bboth\s+(?:the\s+)?rooms\b", clause, re.I) and len(rooms) == 2):
            inline_cut |= set(_door_rooms(clause))
        if re.search(r"\b(?:both|all|each|every)\s+(?:the\s+)?rooms?\b", clause, re.I):
            every = True
            break
        # "<room> closet" is its own area (sized only when the job sizes a closet); the phrase is
        # taken out before the bare room names are matched, so neither the room nor a sized
        # "closet" counts it again (2026-11-11).
        from job_counts import _DOOR_BOUNDARY as _jc_door
        for m in closet_owner.finditer(_jc_door.sub(" ", clause)):  # "up to the hall closet door" names no closet
            entry = (f"{m.group(1).lower()} closet", sized_closet)
            if entry not in named:
                named.append(entry)
        from job_counts import place_text as _place_text, _SIZE_PHRASE as _jc_size, _VERB_WORDS as _jc_verbs
        lead = re.search(rf"\b(?:{_jc_verbs})\b", clause, re.I)
        if lead and lead.start() > 0:
            # "Kitchen 12' x 12' Bedroom 10' x 10' Install LVP …" (own-line sizes the rewrite joined):
            # sizes before the verb are not the place.
            clause = _jc_size.sub(" ", clause[:lead.start()]) + clause[lead.start():]
        rest = _place_text(closet_owner.sub(" ", clause))
        for name, area in rooms:
            if _room_ask_re(name).search(rest) and (name, area) not in named:
                named.append((name, area))
    if not every and not named and purpose == "install" and ((_house_rooms(job) or ([],))[0] or re.search(r"(?i)\bwhich[a-z]+\b", ask_text)):
        # "Install LVP in the master bath and the bedroom.": the and-split leaves the LVP word on the
        # unsized room only; the whole sentence's place list names the sized one (review 2026-11-14,
        # eighth pass: ruling 1 never depends on word order).
        from job_counts import place_text as _place_text2
        for c in lvp_clauses:
            sent = next((x for x in re.split(r"[.;\n!?]+", ask_text) if c.strip() and c.strip() in x), "")
            if not sent or _jc_removal.search(sent) or re.search(r"(?i)\b(?:not|no|except|but|skip|without|leave|exclud\w*)\b", sent):
                continue  # a cut sentence never names the place ("Install LVP but not in the bedroom.")
            rest = _place_text2(closet_owner.sub(" ", sent))
            for name, area in rooms:
                if _room_ask_re(name).search(rest) and (name, area) not in named:
                    named.append((name, area))
    if every or not named:
        # Job-wide scope: every sized room, plus an unsized "<room> closet" a room list after a
        # room-less ask names ("Install LVP. Including the bedroom closet." → closet HOLD).
        from job_counts import room_less_continuations as _cont
        use = list(rooms)
        #an excluded room never gets the LVP work, also when the ask names
        # no room ("Install LVP. The bedroom is staying."); "Kitchen only." limits the job.
        excluded = excluded | inline_cut
        if limit:
            use = [(n, a) for n, a in use if n in limit]
            for item in sorted(limit):
                if item.endswith(" closet") and sized_closet is None and (item, None) not in use:
                    use.append((item, None))
        use = [(n, a) for n, a in use if n not in excluded]
        if not use and excluded:
            # Every sized room is cut and the ask names an unsized room ("Install LVP in the hall. Not
            # the kitchen or bedroom."): that room, unsized (a HOLD), never a cut room (review 2026-11-12).
            for clause in lvp_clauses:
                m_un = re.search(r"\bin\s+(?:the\s+)?(kitchen|bedroom|hall(?:way)?|closet|den|office|bath(?:room)?|living\s+room|dining\s+room|"
                                 r"family\s+room|laundry(?:\s+room)?|pantry|foyer|entry(?:way)?|basement|mud\s*room|nook)\b", clause, re.I)
                if m_un and m_un.group(1).lower() not in {n for n, _a in rooms}:
                    return [(m_un.group(1).lower(), None)]
        if sized_closet is None:
            for prev, more in _cont(text):
                if re.search(r"\blvp\b|\blvt\b|luxury\s+vinyl", prev, re.I) and \
                        bool(_jc_removal.search(prev)) == (purpose == "removal"):
                    for m in closet_owner.finditer(more):
                        entry = (f"{m.group(1).lower()} closet", None)
                        if entry not in use and entry[0] not in excluded:
                            use.append(entry)
        return use
    named = [x for x in named if x[0] not in inline_cut]
    if include and named:
        for n, a in rooms:
            if n in include and (n, a) not in named:
                named.append((n, a))
    if not and_then_keep:
        # Ed: an excluded room never gets the work, also when the ask's own text names it
        # (own-line jobs the rewrite joined: "… Bedroom 10' x 10' Install LVP No bedroom").
        named = [x for x in named if x[0] not in excluded]
    return named


def lvp_room_area(job: str, purpose: str = "install") -> Optional[tuple]:
    from job_counts import range_sized_scope as _sized_scope
    with _sized_scope(n for n, _a in _sized_rooms(lvp_reader_text(raw_job_text(job or "")))):
        return _lvp_room_area_impl(job, purpose)


def _lvp_room_area_impl(job: str, purpose: str = "install") -> Optional[tuple]:
    """(sf, basis) for LVP with no stated sf when two or more areas are named.

 The LVP ask names one sized room ("Install LVP in the kitchen") → that room. Otherwise the sum
 of the sized areas; an unsized closet adds nothing and is noted. Shop buys this one quantity;
 the board bills one line per area unless the floors run together (lvp_room_breakdown).
 """
    text = job or ""
    rooms = _sized_rooms(text)
    if len(rooms) < 2 and len(_sized_rooms(lvp_reader_text(raw_job_text(text)))) < 2:
        bd = lvp_room_breakdown(text, purpose)
        if not bd:
            # One sized room whose size the job restates ("Bedroom 10' x 10'. Install LVP in the
            # bedroom (about 200 sf).") is the restated size (a stated area wins), as
            # Shop reads it (review 2026-11-14).
            # Board and Shop read the one room from the same reader text, so an unmarked header
            # ("Bedroom 10x10.") and an ask-side size or area ("(12 by 14)", "- 200 sf") agree.
            cut = re.search(r"(?i)\b(?:skip|except|exclud\w*|not\s+(?:in\s+)?the|no\s+(?:old\s+|new\s+)?(?:lvp|lvt|vinyl)|stays?\s+put|leave)\b", text)
            read = _sized_rooms(lvp_reader_text(raw_job_text(text)))
            if len(rooms) <= 1 and len(read) == 1 and read[0][1] and not cut:
                plain = [float(m.group(2)) * float(m.group(3)) for rx in (_NAMED_ROOM_SIZE, _ROOM_SIZE_MORE)
                         for m in rx.finditer(text)][:1]
                if not plain or abs(plain[0] - read[0][1]) > 0.5:
                    return read[0][1], f"for the {lvp_room_label(read[0][0])}"
            return None
    bd = lvp_room_breakdown(text, purpose)
    if bd is None:
        closet = lvp_single_closet(text, purpose)
        if closet:
            return closet[1], f"the {closet[0]} ({closet[1]:g} sf)"
        # One area left: the one the ask names, or the one an exclusion leaves (2026-11-12).
        one = _lvp_named_areas(text, purpose)
        # Held for Ed: an in-sentence "… the LVP including the bedroom" on a remove-and-replace
        # keeps the earlier install room (do not settle it here).
        held = purpose == "install" and re.search(
            r"\b(?:remove|demo\w*|tear\s+out|rip\s+out|pull\s+up|take\s+up)\s+(?:and|&)\s+\w+[^.;\n]*\bincluding\b", text, re.I)
        if one and len(one) == 1 and one[0][1] and not held:
            return one[0][1], f"the {one[0][0]} ({one[0][1]:g} sf)"
        # one named room among several sized ones; a room named only in a non-place phrase ("to
        # match the kitchen", "transition at the kitchen") is not the place.
        from job_counts import _LVP_REMOVAL as _jc_removal, and_clauses as _and_clauses, place_text as _place_text
        clauses = [_place_text(c) for c in _and_clauses(text) if re.search(r"\blvp\b|\blvt\b|luxury\s+vinyl", c, re.I)
                   and bool(_jc_removal.search(c)) == (purpose == "removal")]
        for name, area in rooms:
            if any(_room_ask_re(name).search(c) for c in clauses):
                return area, f"the {name} ({area:g} sf)"
        return None
    sized = [(n, a) for n, a in bd if a]
    unsized = [n for n, a in bd if not a]
    if len(sized) == 1 and not unsized:
        return sized[0][1], f"the {sized[0][0]} ({sized[0][1]:g} sf)"
    total = sum(a for _n, a in sized)
    basis = f"sum of {len(sized)} stated rooms" if len(sized) > 1 else f"the {sized[0][0]} ({sized[0][1]:g} sf)"
    if unsized:
        basis += "; " + ", ".join(unsized) + " sf not stated — measure on site"
    return (total, basis) if total else None


def lvp_all_rooms_cut(job: str) -> bool:
    """Every sized room is cut and nothing limits the job ("T. Install LVP. We are not doing LVP in the
 kitchen or bedroom."): no LVP line on the board and no Shop LVP row (review 2026-11-12)."""
    from job_counts import lvp_scope_cuts as _cuts
    text = lvp_reader_text(raw_job_text(job or ""))
    names = {n for n, _a in _sized_rooms(text)}
    _demo = lvp_demo_only_rooms(raw_job_text(job or ""))
    demo = {n for n in names if _demo_room_hit(n, _demo, list(names))}
    raw_typed = raw_job_text(job or "")
    if lvp_both_rooms_held(job) and any(re.search(r"(?i)\bnew\s+(?:carpet|tile|hardwood|laminate|wood)\b", m.group(0))
                                         for m in _BOTH_ROOMS_LVP.finditer(raw_typed)) \
            and re.search(r"(?i)\b(?:install|lay|put\s+down)\s+(?:new\s+)?(?:lvp|lvt)(?:\s+(?:flooring|floors?))?\s*(?:[.;!?\n]|$)", raw_typed):
        # "Both rooms need … then new carpet" on three or more sized rooms: which rooms
        # get carpet is not known, so a room-less "Install LVP." is held with it (no install lines).
        return True
    if lvp_both_rooms_held(job):
        asks = [x for x in re.split(r"[.;\n!?]+", lvp_both_rooms_words(raw_typed))
                if re.search(rf"(?i)\b{_LVP_ANY_WORD}\b", x) and not re.search(r"(?i)\b(?:remov\w*|tear|rip|pull(?:ed)?\s+up|demo\w*)\b", x)]
        if asks and all(_both_rooms_asks(x + ".") for x in asks):
            return True  # Ed A / C: every LVP install ask is a held "… in both rooms …": no install line
    if _house_unsized_ask(job) and (names or _parse_living_sf(raw_typed)):
        # house header, the ask names only an unsized room: its sf HOLD. With nothing sized at all
        # ("Install LVP in the bedroom.") Shop keeps its "sf not stated" row (review of 97298c8, item 8).
        return True
    if room_larger_than_house(job):
        return True  # (9:47 PM, answer 8): a stated room larger than the house is held
    if lvp_ambiguous_room(job).get("ask"):
        return True  # Ed B: "Install LVP in the bedroom." with two named sized bedrooms: a HOLD
    got = _lvp_place_asks(job)
    if got and not got[0][1] and not got[0][2] and re.search(r"(?i)\bthewhich|\bthe\s+which\w+", lvp_reader_text(raw_job_text(job or ""))) \
            and any(re.search(rf"(?i)\bwhich\w+\b[^.;!?\n]*\b{_PLACE_LVP_WORD}\b|\b{_PLACE_LVP_WORD}\b[^.;!?\n]*\bwhich\w+", x)
                    for x in re.split(r"[.;!?\n]+", lvp_reader_text(raw_job_text(job or "")))):
        return True  # the only LVP place is the which-bedroom HOLD (9:47 PM, answer 5)
    if demo and _demo_unsized_ask(job):
        # A demo-only room, and the LVP asks name only unsized rooms ("T. The bedroom has old LVP.
        # Tear it out. Demo only. Install LVP in the hall."): that room's sf HOLD, no sized room's
        # install, no Shop LVP row (review 2026-11-13).
        return True
    if _house_rooms_all_cut(job):
        return True  # a house sf and every sized room cut: Ed's "which rooms" HOLD, no Shop row (review of 31cb601)
    if len(names) < 2 and not (names and names <= demo):
        return False  # one sized room: "B12. Install LVP. Skip the bedroom." keeps its line, as before
    excluded, limit, _sent = _cuts(text)
    # With the reader's own cuts too ("… need LVP pulled up and new carpet", "… taken away").
    _LAST_LVP_CUT.pop("install", None)
    _lvp_named_areas(job, "install")
    return not limit and names <= (set(excluded or ()) | _LAST_LVP_CUT.get("install", set()) | demo)


def _demo_unsized_ask(job: str) -> list:
    """[(room, None)] when a demo-only note makes a sized room demo only and every LVP install ask names
 only unsized rooms ("Bathroom 8' x 5'. The bathroom has old LVP. Tear it out. Demo only. Install
 LVP in the kitchen."; "T. The bedroom has old LVP. Tear it out. Demo only. Install LVP in the
 hall."): the first such room's sf HOLD, never a sized room's sf (review 2026-11-13)."""
    raw = raw_job_text(job or "")
    if not lvp_demo_only_rooms(raw):
        return []
    text = lvp_reader_text(raw)
    names = [n for n, _a in _sized_rooms(text)]
    place = (r"(kitchen|bed\s*room|hall(?:way)?|closet|den|office|bath(?:room)?|living\s+room|dining\s+room|"
             r"family\s+room|laundry(?:\s+room)?|pantry|foyer|entry(?:way)?|basement|mud\s*room|nook)")
    found: list = []
    for sent in re.split(r"[.;\n!?]+", text):
        if not re.search(r"\b(?:install|lay|put\s+down)\b[^.;]*\b(?:lvp|lvt)\b", sent, re.I):
            continue
        if re.search(r"\b(?:remov\w*|tear|rip|pull(?:ed)?\s+up|demo\w*)\b", sent, re.I):
            continue
        tail = re.search(r"\bin\s+(?:the\s+)?(.*)$", sent, re.I)
        if not tail:
            return []  # a room-less install bills the other sized rooms
        if any(_room_ask_re(n).search(tail.group(1)) for n in names):
            return []  # the ask names a sized room
        m = re.match(rf"(?i){place}\b", tail.group(1).strip())
        if not m:
            return []
        found.append((re.sub(r"\s+", " ", m.group(1).lower()), None))
    return found[:1]


_ROOM_PHRASE_WORD = re.compile(
    r"(?i)\b(?:kitchens?|bed\s*rooms?|bedrooms?|baths?|bathrooms?|halls?|hallways?|closets?|dens?|offices?|pantry|pantries|"
    r"foyers?|entry|entryway|basements?|laundry|nooks?|lofts?|study|studies|rooms?|sunrooms?|mudrooms?|"
    r"[a-z]+(?:bedroom|bathroom|kitchen|hall|hallway|closet|office|den))\b")


def room_larger_than_house(job: str) -> Optional[tuple]:
    """(room label, room sf, house sf) when a stated / sized room is larger than the stated house or
 living sf ("1200 sf house. The bedroom (2000 sf) needs LVP removed and new LVP."): held, never billed (9:47 PM, answer 8)."""
    raw = raw_job_text(job or "")
    house = _parse_living_sf(raw)
    if not house:
        return None
    for n, a in _sized_rooms(lvp_reader_text(raw)):
        if a and float(a) > float(house):
            return lvp_room_label(n), float(a), float(house)
    try:
        from job_counts import _list_total
        tot = _list_total(raw, removal=False) or _list_total(raw, removal=True)
    except ImportError:  # pragma: no cover
        tot = None
    if tot and float(tot) > float(house):
        return "rooms", float(tot), float(house)  # a room-list total larger than the house (answer 8)
    return None


def _generic_place(x: str) -> bool:
    """"both / all / every / the (two / other) rooms / bedrooms", "the whole house", the which-bedroom HOLD:
 never one unsized room (review 2026-11-14)."""
    x = (x or "").strip()
    return bool(re.fullmatch(r"(?i)(?:(?:other|two|2|three|3|both|all|the|every|each|any|of)\s+)*(?:other\s+)?(?:rooms?|areas?)(?:\s+.*)?"
                             r"|(?:(?:the\s+)?(?:other|two|2|three|3|both|all|every|each|any)\s+(?:of\s+the\s+)?)+(?:bed\s*rooms|bedrooms|baths|bathrooms|halls)(?:\s+.*)?"
                             r"|(?:whole|entire)\b.*|house|home", x)
                or re.search(r"(?i)\bwhich|the\s+which", x) or re.match(r"(?i)which", x)
                # "in a 10x12 room" carries its own size: never an unsized room (review of 97298c8)
                or re.search(r"(?i)\d+(?:\.\d+)?\s*(?:'|’|ft\.?|feet)?\s*(?:[x×]|by)\s*\d", x))


_PLACE_LVP_WORD = r"(?:lvp|lvt|luxury\s+vinyl(?:\s+planks?)?|vinyl\s+planks?)"
_PLACE_INSTALL = re.compile(r"(?i)\b(?:install\w*|lay|laid|put(?:\s+down)?|add|want|wants|would\s+like|need|needs|get|gets|getting|"
                            r"new|replace[ds]?|r\s*&\s*r)\b")
_PLACE_REMOVE = re.compile(r"(?i)\b(?:remov\w*|tear\s+(?:out|up)|torn\s+(?:out|up)|rip\s+(?:out|up)|ripped\s+(?:out|up)|pull(?:ed)?\s+(?:up|out)|"
                           r"take\s+(?:up|out)|taken\s+(?:up|out|away)|haul(?:ed)?\s+away|demo\w*|r\s*&\s*r)\b")


def _place_items(place: str, names: list, unsized: list, sized: list) -> None:
    try:
        from job_counts import place_text as _place_text
        place = _place_text(place)  # "up to the closet door / doorway" is not a place
    except ImportError:  # pragma: no cover
        pass
    for item in re.split(r"(?i)\s*(?:,|\band\b|&|\bor\b|/|\bwith\b)\s*", place or ""):
        x = re.sub(r"(?i)^(?:(?:in|for|on|throughout|to|into|of)\s+)?(?:the|all\s+the|all|both|my|our|each)\s+", "", item.strip()).strip()
        x = re.sub(r"(?i)^(?:in|for|on|throughout|to|into|of)\s+", "", x).strip()
        x = re.sub(r"(?i)\bbed\s+room", "bedroom", re.sub(r"\s+", " ", x))
        if not x or not _ROOM_PHRASE_WORD.search(x) or _generic_place(x) or re.search(r"(?i)\d\s*(?:sf|sq\.?\s*ft|square\s+feet)\b(?!\s*total)", x):
            continue
        hit = [n for n in names if _room_ask_re(n).search(x)]
        if hit:
            sized.extend(h for h in hit if h not in sized)
        elif lvp_room_label(x.lower()) not in unsized:
            unsized.append(lvp_room_label(x.lower()))


@functools.lru_cache(maxsize=4096)
def _lvp_place_asks_cached(text: str, names: tuple) -> tuple:
    """((unsized, sized, room-less) for the LVP installs, the same for the LVP removals) of a typed job.
 Every ask form names its place: "in / for / on / to / throughout the X", a subject ("The X needs / gets
 (LVP removed and) new LVP", "X: install LVP"), "it" after a condition note ("The X has old LVP. …
 replaced / Tear it out."), and a clause with no place of its own takes its sentence's place ("Remove the
 LVP in the X and install new LVP.", "R&R the LVP in the X.") — review 2026-11-14, eighth pass."""
    sides = {"install": ([], [], [False]), "removal": ([], [], [False])}
    note_subject = None
    note_absent_lvp = False
    for sent in re.split(r"[.;\n!?]+", text):
        if not re.search(rf"(?i)\b{_PLACE_LVP_WORD}\b|\b(?:it|them)\b", sent):
            note_absent_lvp = False
            continue
        #a negated condition note ("There is no LVP in the hall or bedroom now." /
        # "The hall has no LVP now.", with or without a prefix such as "TEST " or "Right now, ")
        # carries its material and rooms to an immediately following pronoun install ("Install it/them.").
        m_absent = re.search(
            rf"(?i)\b(?:there\s+(?:is|are|was|were)|there['’]s)\s+no\s+(?:(?:old|existing|current|any|nu[\s-]?core|waterproof|rigid[\s-]core)\s+)?{_PLACE_LVP_WORD}\s+in\s+(.+)$",
            sent,
        )
        if m_absent:
            place_tail = re.sub(r"(?i)\s+\b(?:now|yet|currently|today|there|right\s+now)\b\s*$", "", m_absent.group(1)).strip()
            if place_tail:
                note_subject = place_tail
                note_absent_lvp = True
            continue
        m_has_no = re.search(
            rf"(?i)(?:^|\b(?:test|note|currently|right\s+now)\s*[:,]?\s*)(?:the\s+)?(.+?)\s+(?:has|have|had)\s+no\s+(?:(?:old|existing|current|any|nu[\s-]?core|waterproof|rigid[\s-]core)\s+)?{_PLACE_LVP_WORD}\b",
            sent,
        )
        if m_has_no and not re.search(r"(?i)\b(?:install\w*|remov\w*|tear|rip|pull|replace\w*)\b", sent):
            note_subject = m_has_no.group(1).strip()
            note_absent_lvp = True
            continue
        if re.search(r"(?i)\b(?:no|not|skip|except|without|don['’]t|leave)\b", sent):
            note_absent_lvp = False
            continue
        prev_absent_lvp = note_absent_lvp
        note_absent_lvp = False
        m_note = re.match(rf"(?i)\s*(?:the\s+)?(.+?)\s+(?:has|have|had)\s+(?:old\s+|existing\s+)?{_PLACE_LVP_WORD}\b", sent)
        if m_note:
            note_subject = m_note.group(1)
            if not (_PLACE_REMOVE.search(sent[m_note.end():]) or _PLACE_INSTALL.search(sent[m_note.end():])):
                continue
        if re.match(rf"(?i)\s*(?:new\s+)?{_PLACE_LVP_WORD}(?:\s+(?:flooring|floors?))?\s+(?:in|for|on|throughout)\b", sent):
            sent = "install " + sent.strip()  # "LVP in the bedroom." is an install ask 
        colon = re.match(r"(?i)\s*([a-z][a-z '’]*?)\s*:\s*(.*)$", sent)
        subj = re.match(rf"(?i)\s*(?:the\s+)?(.+?)\s+(?:needs?|gets?|will\s+get|should\s+get|is\s+getting|are\s+getting|to\s+get)\b", sent)
        body = colon.group(2) if colon else sent
        clauses = [body] if re.search(r"(?i)\bremove\s+(?:and|&)\s+replace\b", body) else re.split(
            r"(?i)\s*,?\s+and\s+(?:then\s+)?(?=(?:install|put|lay|add|remove|tear|rip|pull|take|replace|r\s*&\s*r)\b)", body)
        tails = [re.search(r"(?i)\b((?:in|for|on|throughout|to|into|of)\s+.*)$", c) for c in clauses]
        own = [t.group(1) for t in tails if t]
        for c, t in zip(clauses, tails):
            if not re.search(rf"(?i)\b{_PLACE_LVP_WORD}\b|\b(?:it|them)\b", sent):
                continue
            lvp_in_c = re.search(rf"(?i)\b{_PLACE_LVP_WORD}\b|\b(?:it|them)\b", c)
            rem = bool(_PLACE_REMOVE.search(c)) and bool(lvp_in_c or re.search(rf"(?i)\b{_PLACE_LVP_WORD}\s+(?:removed|torn|pulled|ripped|taken|hauled)", sent))
            pronoun_install = prev_absent_lvp and bool(re.search(
                r"(?i)\b(?:install\w*|lay|put(?:\s+down)?|add)\s+(?:it|them)\b|\b(?:it|them)\s+(?:installed|laid|put\s+down|replaced)\b|\breplace\s+(?:it|them)\b",
                c,
            ))
            inst = bool(_PLACE_INSTALL.search(c)) and (
                bool(re.search(rf"(?i)\b{_PLACE_LVP_WORD}\b|\b(?:it|them)\s+replaced\b|\breplace\s+(?:it|them)\b", c + " " + sent))
                or pronoun_install
            ) and not (rem and not re.search(r"(?i)\b(?:replace\w*|new|install|r\s*&\s*r|remove\s+(?:and|&)\s+replace)\b", c))
            if re.search(r"(?i)\b(?:r\s*&\s*r|remove\s+(?:and|&)\s+replace|removed\s+and\s+replaced)\b", c):
                inst = rem = True
            if not (inst or rem):
                continue
            if colon:
                place = colon.group(1)
            elif re.search(r"(?i)\b(?:it|them)\b", c) and note_subject and not (t and _ROOM_PHRASE_WORD.search(t.group(1))):
                place = note_subject
            elif subj and _ROOM_PHRASE_WORD.search(subj.group(1)) and c is clauses[0]:
                place = subj.group(1)
            elif t:
                place = t.group(1)
            elif own:
                place = own[0]
            else:
                place = None
            for side, on in (("install", inst), ("removal", rem)):
                if not on:
                    continue
                unsized, sized, rl = sides[side]
                if place is None or _generic_place(re.sub(r"(?i)^(?:the|my|our)\s+", "", place.strip())):
                    rl[0] = True
                elif re.search(r"(?i)\d\s*(?:sf|sq\.?\s*ft|square\s+feet)\b(?!\s*total)", place) and not re.search(r"(?i)\band\b", place):
                    continue  # "The bedroom (200 sf) needs …": the place carries its own area ("244 sf total" does not)
                else:
                    _place_items(place, list(names), unsized, sized)
    return tuple((tuple(u), tuple(sz), rl[0]) for u, sz, rl in (sides["install"], sides["removal"]))


def _lvp_place_asks(job: str):
    raw = raw_job_text(job or "")
    text = lvp_reader_text(raw)
    names = tuple(n for n, _a in _sized_rooms(text))
    # Any job: a named room with no size is its sf HOLD also when nothing is sized ("Install LVP in the kitchen.",
    # review 2026-11-15, item 16); a room-less "Install LVP." stays as it was.
    return _lvp_place_asks_cached(text, names)


def _house_rooms(job: str):
    """(unsized room labels, sized names, room-less) for the LVP install asks on a house / living-sf
 job, or any job with a sized room (ruling 1); None when a stated LVP sf bills as
 stated. Any room phrase counts ("the master bedroom", "the great room", "throughout the bedroom")."""
    raw = raw_job_text(job or "")
    from job_counts import stated_lvp_sf as _stated
    if _stated(raw):
        return None
    got = _lvp_place_asks(job)
    if not got:
        return None
    u, sz, rl = got[0]
    if not u and not sz and not rl and any(
            re.search(rf"(?i)\b{_PLACE_LVP_WORD}\b", x) and _PLACE_INSTALL.search(x)
            and re.search(r"(?i)\b(?:throughout|across|in|on)\s+(?:the\s+)?(?:whole\s+|entire\s+)?(?:house|home)\b|\b(?:whole|entire)\s+(?:house|home)\b", x)
            for x in re.split(r"[.;!?\n]+", lvp_reader_text(raw))):
        # "Install LVP throughout the house." names the house, no room: room-less, so the sized rooms bill on both
        # cards and Shop, never the house sf (9:47 #6; 2026-11-15 5:36 PM, answer 2).
        rl = True
    return list(u), list(sz), rl


def _unsized_removal(job: str) -> list:
    """The unsized rooms an LVP removal names when it names no sized room and no room-less removal
 ("Kitchen 12' x 12'. Remove the LVP in the bedroom."): held, never another room's removal (Ed B, ruling 1)."""
    raw = raw_job_text(job or "")
    from job_counts import stated_lvp_removal_sf as _stated_rm
    if _stated_rm(raw):
        return []
    got = _lvp_place_asks(job)
    if not got:
        return []
    u, sz, rl = got[1]
    return list(u) if (u and not sz and not rl) else []


def _house_unsized_ask(job: str) -> list:
    """[(room, None)] on a house / living-sf job whose LVP install asks name only rooms with no size
 ("1200 sf house. Kitchen 12' x 12'. Install LVP in the bedroom / master bedroom / great room."):
 that room's sf HOLD on both cards, never another room or the house sf, and no Shop LVP row (1:05 PM)."""
    got = _house_rooms(job)
    if not got:
        return []
    unsized, sized, roomless = got
    if unsized and not sized and not roomless:
        return [(unsized[0], None)] + [(u, None) for u in unsized[1:]]
    return []


def _house_unsized_extra(job: str) -> list:
    """The unsized rooms of a house-header ask that also names a sized room ("… Install LVP in the
 bedroom and kitchen.": the kitchen bills, the bedroom is a HOLD)."""
    got = _house_rooms(job)
    if not got:
        return []
    unsized, sized, roomless = got
    return unsized if (unsized and (sized or roomless)) else []


def _split_lvp_rows(job: str, items: list, row_pattern: str, purpose: str, rc: Optional[dict]) -> list:
    """Ed /: one board line per named area unless the floors run together.

 Same card row and unit price per area, labeled with the room; an unsized area (a closet the job
 does not size) is a HOLD asking for its sf. The dollar total equals the combined line.
 """
    from decimal import Decimal
    from money import money

    if purpose == "install" and lvp_all_rooms_cut(job):
        # Install lines only; removal lines stay, and an unsized room the ask names is a HOLD
        # (review 2026-11-12).
        out = [r for r in items if not re.search(row_pattern, str((r or {}).get("description") or ""), re.I)]
        for label, sf in (_demo_unsized_ask(job) or _house_unsized_ask(job) or _lvp_named_areas(job, "install") or []):
            if not sf:
                out.extend(_hold_rows(f"how many sf of LVP in the {label}? (not sized)",
                                      notes=f"{label.capitalize()} named with no size. Give the sf; the room's size is not used."))
        return out
    bd = lvp_room_breakdown(job, purpose)
    if not bd:
        closet = lvp_single_closet(job, purpose)
        if closet:
            # Only a sized "<room> closet" is asked: the line is the closet's sf, never the room's.
            for r in items:
                d = str((r or {}).get("description") or "")
                if re.search(row_pattern, d, re.I) and not d.startswith("HOLD"):
                    r["quantity"] = float(closet[1])
                    got = money(Decimal(str(r.get("unit_price") or 0)) * Decimal(str(closet[1])))
                    r["total"] = float(got) if got is not None else 0.0
                    break
        return items
    hold_prefix = "HOLD — how many sf of LVP in the "
    if lvp_floors_continuous(job):
        # One combined line; an unsized closet still gets its sf HOLD (never a silent drop).
        out = [r for r in items if not str((r or {}).get("description") or "").startswith(hold_prefix)]
        for label, sf in bd:
            if not sf:
                out.extend(_hold_rows(f"how many sf of LVP in the {label}? (not sized)",
                                      notes=f"{label.capitalize()} named with no size. Give the sf; the room's size is not used."))
        return out
    rows = [r for r in items if re.search(row_pattern, str((r or {}).get("description") or ""), re.I)
            and not str((r or {}).get("description") or "").startswith("HOLD")]
    if not rows:
        return items
    template = dict(rows[0])
    # The card description stays exact on every area's line (price pinning and families key on it);
    # the area goes in the line's notes.
    base_notes = re.sub(r"^[a-z ]+: [\d.]+ sf\.\s*", "", str(template.get("notes") or ""), flags=re.I)
    out = [r for r in items if r not in rows and not str((r or {}).get("description") or "").startswith(hold_prefix)]
    for label, sf in bd:
        if sf:
            row = dict(template)
            row["quantity"] = float(sf)
            got = money(Decimal(str(row.get("unit_price") or 0)) * Decimal(str(sf)))
            row["total"] = float(got) if got is not None else 0.0
            row["notes"] = (f"{label.capitalize()}: {sf:g} sf. " + base_notes).strip()
            row["room"] = label
            out.append(row)
        else:
            out.extend(_hold_rows(f"how many sf of LVP in the {label}? (not sized)",
                                  notes=f"{label.capitalize()} named with no size. Give the sf; the room's size is not used."))
    return out

def _apply_stated_lvp_sf(job: str, items: Optional[list]) -> Optional[list]:
    """A stated LVP sf, else the sum of 2+ sized rooms, is the LVP line's quantity.

 "Bedroom 12' x 12'. Install 400 sf of LVP." bills 400 sf, not the 144 sf room. With no
 stated LVP sf the room / living sf stays as it was. The card unit price does not change.
 """
    if not items:
        return items
    from decimal import Decimal

    from job_counts import stated_lvp_sf
    from money import money

    # The typed job, as Shop reads it, so a room-list total agrees on the board and Shop (review 2026-11-14).
    stated = stated_lvp_sf(raw_job_text(job or "")) or stated_lvp_sf(job or "")
    if room_larger_than_house(job or ""):
        stated = None
    if not stated:
        # two or more sized rooms and no stated LVP sf → the sum of the rooms (the
        # first room is never the whole floor). Shop reads the same sum. Living sf stays as is.
        named_one = _lvp_named_sized_room(job or "")
        house_rooms = lvp_house_sized_rooms_sf(job or "")
        if house_rooms:
            # (9:47 PM, answer 6): a house header with sized rooms and a room-less "Install
            # LVP." bills the sized rooms on General and Full home, never the house sf.
            named_one = named_one or ("rooms", house_rooms[0])
        if _job_scopes_living_floor(job or "") and not lvp_reader_cut_rooms(job or "") and not named_one:
            # (5:36 PM, answer 2): the house / living sf is never the LVP floor. The sized rooms
            # bill ("1200 sf house. Kitchen 12' x 12'. Install LVP throughout the house." = the kitchen on both
            # cards); with no sized room the LVP lines go and apply_package_rules holds (which rooms).
            sized = [a for _n, a in _sized_rooms(lvp_reader_text(raw_job_text(job or ""))) if a]
            if not sized and _lvp_house_throughout_sf(job):
                return items  # (8:36 PM): "throughout the 1200 sf house" bills the house sf
            if not sized:
                return [r for r in items if not (_LVP_ROW_RE.search(str((r or {}).get("description") or ""))
                                                 and not str((r or {}).get("description") or "").upper().startswith("HOLD")
                                                 and not str((r or {}).get("description") or "").startswith("Remove"))]
            named_one = ("rooms", round(sum(sized), 1))
        area = lvp_room_area(job or "") or house_rooms
        if not area and named_one and _job_scopes_living_floor(job or ""):
            area = (named_one[1], f"the {named_one[0]} ({named_one[1]:g} sf)")
        if not area:
            return items
        stated = round(float(area[0]), 1)

    out = []
    for row in items:
        desc = str((row or {}).get("description") or "")
        if _LVP_ROW_RE.search(desc) and not desc.upper().startswith("HOLD") and row.get("unit_price") is not None:
            row = dict(row)
            row["quantity"] = float(stated)
            got = money(Decimal(str(row.get("unit_price") or 0)) * Decimal(str(stated)))
            row["total"] = float(got) if got is not None else 0.0
        out.append(row)
    return out


_NEED_JOIN_FLOOR = re.compile(
    r"(?i)\bneeds?\s+(?:the\s+)?(?:old\s+|existing\s+)?(?:lvp|lvt)\s+(?:removed|pulled(?:\s+(?:up|out))?|torn(?:\s+(?:up|out))?|"
    r"ripped(?:\s+(?:up|out))?|taken\s+(?:up|out|away|off)|hauled\s+(?:away|off|out))"
    r"(?:\s*,?\s*(?:and\s+then|then|and|&|with)\s+)(?:a\s+)?new\s+(carpet|tile|hardwood|laminate|wood)\b")


def _drop_need_join_floor_lines(job: str, items: Optional[list]) -> Optional[list]:
    """"… needs LVP pulled up then / and / with new carpet." names that room's new floor; it is not a
 carpet (tile, hardwood) job. On a house / living sf job the reader would bill it house-wide
 ("Carpet water extraction" / "Install carpet" at 1,200 sf); without the house sf it bills no such
 line. When every mention of that floor is in such a sentence, its lines go (review 2026-11-13)."""
    if not items:
        return items
    typed = raw_job_text(job or "")
    for floor in {m.group(1).lower() for m in _NEED_JOIN_FLOOR.finditer(typed)}:
        word = r"\bcarpet" if floor == "carpet" else rf"\b{floor}"
        if len(re.findall(rf"(?i){word}", typed)) != len([m for m in _NEED_JOIN_FLOOR.finditer(typed) if m.group(1).lower() == floor]):
            continue
        items = [r for r in items if not re.search(rf"(?i){word}", str((r or {}).get("description") or ""))]
    return items


def _lvp_house_sf_hold(job: str, out: Optional[list]) -> bool:
    """A house / living sf and an LVP install ask, no stated LVP sf, no sized room, and no LVP line or LVP HOLD on
 the board (5:36 PM, answer 2)."""
    if any(_LVP_ROW_RE.search(str((r or {}).get("description") or "")) and not str((r or {}).get("description") or "").startswith("Remove")
           for r in (out or [])):
        return False
    raw = raw_job_text(job or "")
    if not (_dwelling_sf(raw) or (_parse_living_sf(raw) and re.search(r"(?i)\b(?:living|house|home)\b", raw))):
        return False
    if _lvp_house_throughout_sf(job):
        return False  # (8:36 PM): throughout / whole / entire bills the house sf
    if _house_rooms_all_cut(job):
        return True  # every sized room cut: the bare house sf holds (which rooms)
    try:
        import scope_flags as _sf
        if not _sf.parse_scope_flags(raw).wants_lvp:
            return False
    except Exception:  # pragma: no cover
        return False
    from job_counts import stated_lvp_sf as _st
    if _house_rooms_all_cut(job):
        return True
    return not (_st(raw) or _st(job or "") or _sized_rooms(lvp_reader_text(raw)))


def _lvp_needs_size_hold(job: str, out: Optional[list]) -> bool:
    """Shop's LVP signal (scope_flags.wants_lvp) with no stated LVP sf, no room size, no house / living sf, and no
 LVP line or LVP HOLD on the board."""
    if any(_LVP_ROW_RE.search(str((r or {}).get("description") or "")) for r in (out or [])):
        return False
    raw = raw_job_text(job or "")
    try:
        import scope_flags as _sf
        if not _sf.parse_scope_flags(raw).wants_lvp:
            return False
    except Exception:  # pragma: no cover
        return False
    from job_counts import stated_lvp_sf as _st
    if _st(raw) or _st(job or "") or _parse_living_sf(raw) or (_parse_room_ft(raw) and not _size_is_opening_only(raw)) or _sized_rooms(raw):
        return False
    return True


_TILE_RM_VERB = r"(?:remov(?:e|ing)|tear(?:ing)?\s+out|rip(?:ping)?\s+out|pull(?:ing)?\s+up|demo(?:lish)?)"
_TILE_NOT_FLOOR = re.compile(r"(?i)\b(?:backsplash|backslash|splash|walls?|shower|tub|surround|ceiling)\b")


def _floor_tile_tear_out(text: str) -> bool:
    """A floor tile tear-out: the removal verb takes the tile ("tear out the old tile", "the tile is torn out",
 "The bedroom has old tile. Tear it out."), never new tile after a removal ("remove the laminate and replace
 with tile") and never wall / shower / backsplash tile (review 2026-11-15, item 15)."""
    t = text or ""
    for c in re.split(r"[.;\n!?]+|\s+-\s+", t):
        m = re.search(rf"(?i)\b{_TILE_RM_VERB}\s+(?:all\s+(?:of\s+)?)?(?:the\s+)?(?:(?:old|existing|damaged|cracked|broken|"
                      r"ceramic|porcelain|floor|stone)\s+)*tiles?\b(?!\s+(?:backsplash|walls?|shower|surround))", c) \
            or re.search(r"(?i)\b(?:(?:old|existing|floor)\s+)?tiles?\s+(?:floor\s+)?(?:is|are|needs?\s+to\s+be|to\s+be|gets?)?\s*"
                         r"(?:removed|torn\s+out|ripped\s+out|pulled\s+up|demo(?:ed|'d|lished))\b", c)
        if m and not _TILE_NOT_FLOOR.search(c[max(0, m.start() - 30):m.end()]):
            return True
    sents = re.split(r"[.;\n!?]+", t)
    for a, b in zip(sents, sents[1:]):
        if re.search(r"(?i)\bhas\s+(?:old|existing|damaged|cracked)\s+(?:floor\s+)?tiles?\b", a) and not _TILE_NOT_FLOOR.search(a) \
                and re.search(rf"(?i)\b(?:{_TILE_RM_VERB}|tear|rip|pull)\s+(?:it|them)(?:\s+all)?(?:\s+(?:out|up))?\b|\bget\s+rid\s+of\s+(?:it|them)\b", b):
            return True
    return False


FLOOR_KIND_HOLD = "HOLD — new floor: what kind of floor, which rooms and how many sf?"
PLUMBING_WORK_HOLD = "HOLD — plumbing: what plumbing work? (no fixture or line named)"
_BARE_FLOOR = re.compile(
    r"(?i)\b(?:replac\w*|redo\w*|install\w*|new|put(?:ting)?\s+(?:in|down))\s+(?:(?:the|a|an|all|new|old|whole|entire|kitchen|bath(?:room)?|"
    r"bedroom|basement|hall(?:way)?|living\s+room|dining\s+room)\s+){0,4}floors?\b(?!\s+(?:tiles?|joists?|drains?|registers?|vents?|plans?))")
# "flooring" is not in _BARE_FLOOR: "Install new flooring." is already read as LVP and asks "how many sf of LVP?".
_FLOOR_KIND = re.compile(r"(?i)\blvp\b|\blvt\b|vinyl|\btiles?\b|hardwood|\bwood\b|carpet|laminate|epoxy|sub-?floor|plywood|linoleum|concrete|"
                         r"\d\s*(?:sf|sq)\b|\d\s*(?:x|by)\s*\d")
# (Nov 28 2026): a destination names the plumbing only when it is a fixture ("to the sink", "for the toilet").
# A room or a place ("to the kitchen", "to the laundry") or "to code" names no fixture, so the ask stays vague.
_PLUMBING_DEST_FIXTURE = (
    r"(?:to|for|at)\s+(?:(?:the|a|an|new|each|both|existing)\s+)*(?:\w+\s+)?"
    r"(?:vanit(?:y|ies)|tubs?|bathtubs?|toilets?|sinks?|showers?|faucets?|dishwashers?|washers?|washing\s+machines?|"
    r"disposals?|hose\s+bibb?s?|ice\s*makers?|fridges?|refrigerators?|(?:water\s+)?heaters?)\b")
_BARE_PLUMBING = re.compile(
    r"(?i)\b(?:install\w*|new|replac\w*|redo\w*|run(?:ning)?|updat\w*|bring(?:ing|s)?)\s+"
    r"(?:(?:the|all|new|old|kitchen|bath(?:room)?)\s+){0,3}plumbing\b"
    rf"(?!\s+(?:fixtures?|rough|permits?|{_PLUMBING_DEST_FIXTURE}|(?:lines?|runs?)\s+{_PLUMBING_DEST_FIXTURE}))")
#"Install new water lines." is the same vague ask as "Install new plumbing lines." (supply lines have their own
# HOLD, and a water line to a fixture names it).
_BARE_WATER_LINES = re.compile(
    r"(?i)\b(?:install\w*|new|replac\w*|redo\w*|run(?:ning)?)\s+(?:(?:the|all|new|old)\s+){0,3}water\s+lines?\b"
    rf"(?!\s+{_PLUMBING_DEST_FIXTURE})")
# (9:24 PM ET): vague "install new plumbing" still HOLDs even when the job already bills other plumbing.
# Vague means the clause names no fixture: "Install new plumbing.", "…and install new plumbing", "Install new plumbing
# lines.", "New plumbing to code". Plumbing that is said with its fixture ("Install a new bathtub with new plumbing")
# is that fixture's own, and is not a vague ask (the a046a39 fault must not come back in reverse).
# ET review of 76e9106: "plumbing run / lines" is not a way out on its own ("Install new plumbing lines." went to an
# empty $N board). It is answered only when a plumbing-run row is billed on the board ("Vanity plumbing run (labor)"
# from "Replace the vanity. New plumbing run.").
_PLUMBING_RUN_ASK = re.compile(r"(?i)\bplumbing\s+(?:runs?|lines?)\b")
_PLUMBING_RUN_ROW = re.compile(r"(?i)\bplumbing\s+run\b")
_PLUMBING_FIXTURE_WORD = re.compile(
    r"(?i)\bvanit|\btubs?\b|bathtub|\btoilets?\b|\bsinks?\b|\bshowers?\b|faucet|dishwasher|\bwasher|washing\s+machine|"
    r"disposal|hose\s+bibb?|ice\s*maker|\bfridge|refrigerator|\blaundry")


def vague_plumbing_asked(typed: str, descs=()) -> bool:
    """A bare "install new plumbing" / "new plumbing (lines)" that names no fixture, in a clause of its own. A
 sentence that says no ("No new plumbing.") is not an ask. ``descs``: the board's row names; a "plumbing run /
 lines" ask is answered when a plumbing-run row is billed there."""
    run_billed = any(_PLUMBING_RUN_ROW.search(str(d)) and not str(d).startswith("HOLD") for d in descs or ())
    for piece in re.split(r"[.;!?\n]+", typed or ""):
        if re.search(r"(?i)\b(?:no|not|without|don['’]?t|leave)\b", piece):
            continue
        for clause in re.split(r"(?i),|\band\b|\bbut\b|\bthen\b", piece):
            lines = bool(_BARE_WATER_LINES.search(clause)) or (
                bool(_BARE_PLUMBING.search(clause)) and bool(_PLUMBING_RUN_ASK.search(clause)))
            if lines:
                # + (R1): "plumbing lines" / "water lines" is answered when a
                # plumbing-run row is billed on the board (e.g. Vanity plumbing run from vanity + "new plumbing lines");
                # without a billed run row (e.g. standalone or beside a toilet) the ask stays vague and HOLDs.
                if run_billed:
                    continue
                return True
            if not _BARE_PLUMBING.search(clause) or _PLUMBING_FIXTURE_WORD.search(clause):
                continue
            return True
    return False


# Plumbing rows only: "Paint & supplies (materials)" is paint and a demo row is demo (ET review of d2c31a8: the word
# "supplies" hid the plumbing HOLD on every board with paint).
_NOT_PLUMBING_ROW = re.compile(r"(?i)\bpaint\b|\bdemo\b|\bdemolition\b")
_PLUMBING_ROW = re.compile(
    r"(?i)plumb|\bdrains?\b|\bsupply\b|\bvanit|\bsinks?\b|\btoilets?\b|\btubs?\b|bathtub|\bshowers?\b|faucet|water\s+heater|"
    r"\bwasher|washing\s+machine|re-?pipe|shut-?offs?|p-?trap|\bvalves?\b|dishwasher|disposal|hose\s+bibb?|\bpex\b")


def _kitchen_gut_beside_hang_and_set(job: str, out: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """(7:00 AM ET, card ): "'Gut the kitchen' with hang and set uses the $N demo line, so
 it's $N the same as 'Demo the old kitchen'. Not the $N gut line ($N)." Only the one kitchen gutted
 beside a priced hang and set; a kitchen gut with no new cabinets keeps the gut line (Ed Nov 22, $N), and a
 gut of more rooms is not this."""
    if not out or not rc:
        return out
    gut = next((r for r in out if _desc_l(r).startswith("kitchen demo — gut to studs")), None)
    if gut is None or not any(_is_hang_and_set_row(r) and float((r or {}).get("total") or 0) > 0 for r in out):
        return out
    cur = _CURRENT_TYPED_JOB.get()
    typed = cur if cur is not None else raw_job_text(job or "")
    if not (_single_kitchen_gut_only(typed) or _one_room_tear_out(typed)):
        return out
    card = _card_find(rc, "kitchen demo", "cabinets only")
    if not card:
        return out
    kept = [r for r in out if r is not gut and not _desc_l(r).startswith("kitchen demo — cabinets only")]
    return kept + [_line(card, 1.0)]


_UNSIZED_NEW_LVP_HOLD = re.compile(r"^HOLD — how many sf of LVP(?:\? \(no floor size stated\)| in the .+\? \(not sized\))$")


def is_unsized_new_lvp_hold_row(row: Optional[dict]) -> bool:
    """The HOLD for a new LVP floor with no size ("how many sf of LVP? (no floor size stated)", "how many sf of LVP in
 the bathroom? (not sized)"). Not the LVP removal HOLDs."""
    return bool(_UNSIZED_NEW_LVP_HOLD.match(str((row or {}).get("description") or "")))


def is_named_job_hold_row(row: Optional[dict]) -> bool:
    """One of the HOLD rows apply_package_rules adds for a named job with no line (floor, plumbing, sink move; and
 Ed's Nov 27 island lf and water heater plumbing HOLDs)."""
    return str((row or {}).get("description") or "") in {
        FLOOR_KIND_HOLD, PLUMBING_WORK_HOLD, SINK_MOVE_HOLD, ISLAND_LF_HOLD, WH_REPIPE_OVER_HOLD, WH_PLUMBING_HOLD,
        NEW_WALL_LF_HOLD} or str((row or {}).get("description") or "").startswith(PAINTED_FLOOR_HOLD_PREFIX)


# Ed's locked paint-area rule (ET brief paint-area-sized-spaces-FINAL; Ed cards.. ): a painted,
# stained, sealed or coated deck / patio, or a named garage floor, is its own surface, floor only (L x W).
# Ed's coating rates (ET chat, Dec 1 2026: "go coating rates"; rates and wording map Ed 11:19 / 11:20 AM ET) price
# that surface on its own card line, summed per line, with the line's minimum (rule table min_total) applied once per
# line, like the drywall patch $N. A wording the map does not settle, or a card without the line, keeps the HOLD row
# and prices nothing (paint_materials.coating_line). Epoxy finish concrete stays the basement epoxy line.
PAINTED_FLOOR_HOLD_PREFIX = "HOLD — painted floor: "
_EPOXY_CONCRETE = "Epoxy finish concrete"


def _painted_floor_surface_holds(job: str, out: Optional[list], rc: Optional[dict]) -> Optional[list]:
    if not rc:
        return out
    import rule_table as rt

    cur = _CURRENT_TYPED_JOB.get()
    typed = cur if cur is not None else raw_job_text(job or "")
    surfaces = _paint_mat.coating_surfaces(typed)
    if not surfaces:
        return out
    rows = list(out or [])
    added = False
    priced: dict = {}
    garage_epoxy_clauses: list = []
    for surf in surfaces:
        line, why = _paint_mat.coating_line(surf["noun"], surf["words"])
        card = _card_find_exact(rc, line) if line else None
        if card:
            entry = priced.setdefault(line, [card, 0.0])
            entry[1] += float(surf["sf"])
            if line == _paint_mat.GARAGE_EPOXY_LINE:
                garage_epoxy_clauses.append(_paint_mat._clause_bounds(typed, surf["span"][0]))
            continue
        noun = surf["noun"]
        place = f"{noun} floor" if noun.startswith("garage") else noun
        desc = f"{PAINTED_FLOOR_HOLD_PREFIX}{surf['word']} the {surf['size']} {place}, {surf['sf']:g} sf ({why or _paint_mat.NO_CARD_LINE})"
        if any(str((r or {}).get("description") or "") == desc for r in rows):
            continue
        rows.append({"description": desc, "quantity": 1.0, "unit": "ls", "unit_price": 0.0, "total": 0.0,
                     "notes": "Floor only (L x W), never walls or ceiling. Ed to price this surface."})
        added = True
    if garage_epoxy_clauses:
        # The garage floor epoxy line is the job's epoxy when every epoxy word is a garage floor's: no basement epoxy row.
        spots = [m.start() for m in re.finditer(r"(?i)\bepoxy", typed)]
        if spots and all(any(a <= x < b for a, b in garage_epoxy_clauses) for x in spots):
            kept = [r for r in rows if _desc_l(r) != _EPOXY_CONCRETE.lower()]
            if len(kept) != len(rows):
                rows, added = kept, True
    for line, (card, sf) in priced.items():
        # Rebuilt on every pass (like the drywall patch line): the run average recomputes qty x rate and drops the minimum.
        rows = [r for r in rows if _desc_l(r) != line.lower()]
        row = _line(card, sf)
        floor = rt.min_total_for(line)
        if floor and row["total"] < floor:
            row["total"] = float(floor)
            row["min_total_applied"] = float(floor)
        rows.append(row)
        added = True
    return rows if added else out


# Ed card (Nov 29 2026, 7:02 AM ET): a named new wall prices like "frame walls" by its stated length
# (Frame interior partition, stated lf x 8 ft). A named new wall or a reframe with no length is a HOLD; nothing is
# guessed. Wall fixtures (wall tile, outlets, cabinets, an oven) are not a wall to build.
NEW_WALL_LF_HOLD = "HOLD — framing: how many lf of new wall? (no length stated)"
_FRAMING_ROW = re.compile(r"(?i)frame interior partition|frame basement wall|frame and finish soffit|knee\s+wall|pony\s+wall")


def _new_wall_with_no_length(job: str, out: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """Ed card: "Gut the bathroom and build a new wall." / "Demo and reframe the bathroom wall." name a new
 wall with no length: the framing HOLD asks for the lf. Not when a framing line is already billed or a length is
 stated (that bills Frame interior partition), and not in a sentence that says no."""
    if not rc:
        return out
    cur = _CURRENT_TYPED_JOB.get()
    typed = cur if cur is not None else raw_job_text(job or "")
    rows = list(out or [])
    if any(str((r or {}).get("description") or "") == NEW_WALL_LF_HOLD for r in rows):
        return out
    from job_counts import names_new_wall, new_wall_ask_lfs

    if not names_new_wall(typed):
        return out
    lfs = new_wall_ask_lfs(typed)
    if lfs and all(lfs):
        return out
    #a measured wall bills and an unmeasured one in the same job still asks ("Wall off the furnace room and
    # build a 10 ft wall in the den.": 10 lf + this HOLD). With no measured ask, a length from another reader or a
    # framing line already billed answers it (as before).
    if not any(lfs) and (_stated_frame_lf_any(typed)
                         or any(_FRAMING_ROW.search(str((r or {}).get("description") or "")) for r in rows)):
        return out
    return rows + [{"description": NEW_WALL_LF_HOLD, "quantity": 1.0, "unit": "ls", "unit_price": 0.0, "total": 0.0,
                    "notes": "Write the wall length (for example build a new 10 lf wall), then Build."}]


def _named_job_with_no_line_holds(job: str, out: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """ET review of dc8d56e, on Ed's 10:49 PM ruling 1 ("$N plus that job"): a named job that is not priced leaves
 a HOLD row on the board and never vanishes. "Replace the floor." / "New floor." (no kind, no size) asks what floor,
 which rooms and how many sf; "Install new plumbing." asks what plumbing work. No dollar amount is made up. A board
 that already bills or asks about a floor is left alone."""
    if not rc:
        return out
    cur = _CURRENT_TYPED_JOB.get()
    typed = cur if cur is not None else raw_job_text(job or "")
    parts = [p for p in re.split(r"[.;!?\n]+", typed) if not re.search(r"(?i)\b(?:no|not|without|don['’]?t|leave)\b", p)]
    rows = list(out or [])
    descs = [str((r or {}).get("description") or "") for r in rows]
    add = []
    if (any(_BARE_FLOOR.search(p) and not _FLOOR_KIND.search(p) for p in parts)
            and not any(re.search(r"(?i)floor|\blvp\b|\btile\b|carpet|hardwood", d) for d in descs)):
        add.append(FLOOR_KIND_HOLD)
    # ET review of a046a39: plumbing said with its fixture is not a vague ask ("Replace the vanity. New plumbing run."
    # bills the vanity and its run; "Install a new bathtub with new plumbing." bills the tub set).
    # (9:24 PM ET): a vague "Install new plumbing." still HOLDs when the board already bills other
    # plumbing (a toilet, a faucet). The billed lines stay; the vague ask is never dropped silently. With a water
    # heater on the board the heater's own plumbing HOLD asks instead (_water_heater_plumbing), never both.
    if (vague_plumbing_asked(typed, descs) and PLUMBING_WORK_HOLD not in descs
            and not any("water heater" in d.lower() and not d.startswith("HOLD") for d in descs)
            and not any(d.startswith("HOLD") and re.search(r"(?i)plumb", d) for d in descs)):
        add.append(PLUMBING_WORK_HOLD)
    if not add:
        return out
    return rows + [{"description": d, "quantity": 1.0, "unit": "ls", "unit_price": 0.0, "total": 0.0, "notes": ""} for d in add]


SINK_MOVE_HOLD = "HOLD — moving the sink plumbing has no price on the card: what is the price for the move?"
_SINK_MOVE = re.compile(
    r"(?i)\b(?:mov(?:e|es|ed|ing)|relocat\w*|shift\w*)\b[^.;!?\n]{0,40}?\bsinks?\b|"
    r"\bsinks?\b[^.;!?\n]{0,30}?\b(?:(?:gets?|is|to\s+be|being|will\s+be)\s+)?(?:moved|relocated|shifted|moving\b|relocating)")


def _sink_move_hold(job: str, out: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """(11:34 PM ET): "Move the sink plumbing" (next to a kitchen hang and set, or anywhere with no
 sink-move price) is a HOLD that asks for the move price. Never $N silent, never an invented price. No card has a
 sink-relocation line."""
    if not rc:
        return out
    cur = _CURRENT_TYPED_JOB.get()
    typed = cur if cur is not None else raw_job_text(job or "")
    asked = any(_SINK_MOVE.search(p) and not re.search(r"(?i)\b(?:no|not|don['’]?t|do\s+not|without|never)\b[^.;!?\n]{0,20}\b(?:mov|relocat|shift)|\bstays?\b", p)
                for p in re.split(r"[.;!?\n]+", typed))
    if not asked or any(str((r or {}).get("description") or "") == SINK_MOVE_HOLD for r in out or []):
        return out
    return list(out or []) + [{"description": SINK_MOVE_HOLD, "quantity": 1.0, "unit": "ls", "unit_price": 0.0, "total": 0.0, "notes": ""}]


# ---, 11:38 AM ET (card ): the kitchen island and the water heater short re-pipe -------------
ISLAND_BASE_ITEM = "Kitchen island base (labor)"
ISLAND_SET_ITEM = "Kitchen island set — per island, no length given (labor)"
ISLAND_LF_HOLD = "HOLD — how many lf of island base?"
_ISLAND_LF_UNIT = r"(?:lf|lin(?:ear)?\.?\s*(?:ft|feet|foot)|ft|feet|foot|')"
_ISLAND_LF = re.compile(
    rf"(?i)(\d+(?:\.\d+)?)\s*-?\s*{_ISLAND_LF_UNIT}\.?\s+(?:of\s+)?(?:(?:new|kitchen|center|centre)\s+)*islands?\b|"
    # ET review of ffbfac5 (FIX 2): a length that belongs to another trade is not the island's ("Install an island, 30
    # ft of baseboard" billed 30 lf of island).
    rf"\bislands?\b(?:\s+bases?)?[^.;!?\n\d]{{0,24}}?(\d+(?:\.\d+)?)\s*-?\s*{_ISLAND_LF_UNIT}(?![a-z])"
    r"(?!\s*(?:of\s+(?!(?:the\s+)?(?:islands?|bases?)\b)\w+|(?:new\s+)?(?:baseboards?|trim|crown|counter\w*|backsplash|tiles?|lvp|"
    r"floor\w*|walls?|shel\w+)\b))|"
    # (9:24 PM ET) +: the island countertop's length is the island base lf.
    # "island, 8 ft of countertop" and "island with 8 ft of countertop" are 8 lf of island ("Island countertop 8 ft"
    # already reads through the form above). Only right after the island via a comma or "with": "an island and 12 lf
    # of countertop" is still the kitchen's countertop, and another trade's length ("island, 30 ft of baseboard") is
    # still not the island's.
    rf"\bislands?\b(?:\s+bases?)?(?:\s*,\s*|\s+with\s+)(\d+(?:\.\d+)?)\s*-?\s*{_ISLAND_LF_UNIT}\.?\s+(?:of\s+)?counter(?:[\s-]?tops?|s)?\b")


#island-attached countertop length(s) right after "island(s)" via comma or "with"
# (never "and", which separates a kitchen countertop like "Install an island and 12 lf of countertop").
_ISLAND_CT_TAIL = (
    rf"(?P<sep>\s*,\s*|\s+with\s+)"
    rf"(?P<lens>(?:(?:one|1)\s+(?:with\s+)?)?\d+(?:\.\d+)?\s*-?\s*{_ISLAND_LF_UNIT}\.?"
    rf"(?:\s+(?:of\s+)?counter(?:[\s-]?tops?|s)?\b)?"
    rf"(?:(?:\s*,\s*(?:and\s+)?|\s+and\s+)(?:(?:one|1)\s+(?:with\s+)?)?\d+(?:\.\d+)?\s*-?\s*{_ISLAND_LF_UNIT}\.?"
    rf"(?:\s+(?:of\s+)?counter(?:[\s-]?tops?|s)?\b)?)*)"
    rf"\s*(?:of\s+)?(?:(?:new|kitchen|island|quartz|granite|laminate|stone|solid[\s-]?surface|butcher[\s-]?block)\s+)*"
    rf"counter(?:[\s-]?tops?|s)?\b(?:\s+each\b)?"
)
_ISLAND_COUNTERTOP_ATTACHED = re.compile(rf"(?i)(?P<head>\bislands?(?:\s+bases?)?){_ISLAND_CT_TAIL}")
_ISLAND_COUNTERTOP_LEN_TOKEN = re.compile(rf"(?i)(?<![\d.])(\d+(?:\.\d+)?)\s*-?\s*{_ISLAND_LF_UNIT}(?![a-z])")


def mask_island_countertop(text: str) -> str:
    """: strip island-attached countertop length phrases
 ('islands with 8 ft of countertop each', 'island with 8 ft of countertop', 'island, 8 ft of countertop') before
 general countertop detection so they bill as island base lf only, with no general countertop HOLD or separate
 Install countertop line."""
    return _ISLAND_COUNTERTOP_ATTACHED.sub(lambda m: m.group("head") + " ", text or "")


def _single_island_lengths(text: str) -> list[float]:
    """Per-match island base lengths from singular island-lf patterns."""
    return [float(next(g for g in m.groups() if g)) for m in _ISLAND_LF.finditer(text or "")]


def island_lf(text: str) -> float:
    """The island base lf stated in the text (0 when none)."""
    return sum(_single_island_lengths(text))
_ISLAND_PAINTED = re.compile(r"(?i)\bpaint\w*|\bstain\w*|\brefinish\w*|\btwo[\s-]?tone|\baccent\b|\bcolou?r\b|\bglaz\w+")
# "The sink is being moved to the island": the island is where, not a new island to set.
_ISLAND_AS_A_PLACE = re.compile(
    r"(?i)\b(?:to|on|at|in|into|onto|from|over|above|behind|near|by)\s+(?:(?:one|1|each|either|both|any)\s+of\s+)?(?:the\s+)?"
    r"(?:(?:two|three|four|both|\d+)\s+)?(?:kitchen\s+)?islands?\b")


def without_island(text: str) -> str:
    """The job with the island (and its lf) taken out, for sizing the hang and set. Ed: "island" alone no longer picks
 the large / $N package; the tier comes from the rest of the job. The island is its own per-lf line."""
    out = _ISLAND_COUNTERTOP_ATTACHED.sub(" ", text or "")
    out = _ISLAND_LF.sub(" ", out)
    out = _MULTI_ISLAND_LEN.sub(" ", out) if _MULTI_ISLANDS.search(out) else out    # two islands
    return re.sub(
        r"(?i)\b(?:with\s+)?(?:(?:an?|the|new|kitchen|center|centre|two|three|four|both|\d+)\s+)*islands?(?:\s+bases?)?\b",
        " ",
        out,
    )


# --- ( / ): two islands (or any number) --------------------------------------------------
# "Install two islands." with no lengths HOLDs until each island's lf is given. With the lengths, the island base is
# the stated lf of every island at $N / lf on top of the one hang and set (the card's package is "one package only";
# it has no second package for a second island). Only when each island has its length: "6 lf each", "two 6 lf
# islands", "6 lf and 8 lf" for two islands; anything less is the island lf HOLD.
_MULTI_ISLANDS = re.compile(
    rf"(?i)\b(?:(?P<n>two|three|four|five|six|both|\d+|(?:a\s+)?pair\s+of)\s+)?(?:(?:new|kitchen|center|centre|"
    rf"\d+(?:\.\d+)?\s*-?\s*{_ISLAND_LF_UNIT}\.?)\s+)*islands\b")
_MULTI_ISLAND_LEN = re.compile(
    rf"(?i)(?<![\d.])(\d+(?:\.\d+)?)\s*-?\s*{_ISLAND_LF_UNIT}(?![a-z])"
    r"(?!\s*(?:of\s+(?!(?:the\s+)?(?:islands?|base)\b)\w+|(?:new\s+)?(?:baseboards?|trim|crown|counter\w*|backsplash|"
    r"tiles?|lvp|floor\w*|walls?|shel\w+)\b))")
_MULTI_COUNT = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "both": 2, "pair of": 2, "a pair of": 2}


def multi_island_lengths(piece: str) -> Optional[list[float]]:
    """Per-island base lengths for a sentence that names more than one island, or None when not every island's
 length is given (the island lf HOLD asks). Not for a single island (island_lf)."""
    m = _MULTI_ISLANDS.search(piece or "")
    if not m:
        return None
    raw = " ".join((m.group("n") or "").lower().split())
    count = _MULTI_COUNT.get(raw) or (int(raw) if raw.isdigit() else None)
    ct_m = _ISLAND_COUNTERTOP_ATTACHED.match(piece[m.end() - len("islands"):])
    if ct_m:
        lens = [float(x.group(1)) for x in _ISLAND_COUNTERTOP_LEN_TOKEN.finditer(ct_m.group("lens"))]
    else:
        lens = [float(x.group(1)) for x in _MULTI_ISLAND_LEN.finditer(piece)]
    if not count or count < 2 or not lens:
        return None
    each = re.search(r"(?i)\beach\b", piece) or _MULTI_ISLAND_LEN.search(m.group(0))
    if len(lens) == 1 and each:
        return [lens[0]] * count
    if len(lens) == count:
        return lens
    return None


def multi_island_lf(piece: str) -> Optional[float]:
    """Total island base lf for a sentence that names more than one island, or None when not every island's length
 is given (the island lf HOLD asks). Not for a single island (island_lf)."""
    lens = multi_island_lengths(piece)
    return sum(lens) if lens else None


# ET review of ffbfac5 (FIX 1) + Ed Nov 28 rulings: a negation or keep/leave cancels the island only when it is
# about the island itself (including measured, modified, or plural islands). "existing" or "old" beside another
# noun, "leave the old sink", "with no seating" and "not the pantry" do not.
_ISLAND_MOD_OR_LEN = (
    r"(?:(?:\d+(?:\.\d+)?\s*-?\s*(?:lf|lin(?:ear)?\.?\s*(?:ft|feet|foot)|ft|feet|foot|')\.?\s*(?:of\s+)?)|"
    r"(?:an?|the|our|this|that|any|all|both|two|three|four|\d+|new|existing|old|current|kitchen|center|centre)\s+)"
)
# Work on islands that are already there (ET review of ac61d9a): never new islands.
_ISLAND_WORKED_ON = re.compile(
    r"(?i)\b(?:remov\w*|demo\w*|tear\w*|rip\w*|reface\w*|refinish\w*|resurfac\w*|redo\w*|repair\w*|fix\w*)\b")
_ISLAND_NOT_ASKED = re.compile(
    rf"(?i)\b(?:no|without|skip|exclud(?:e|ing))\s+{_ISLAND_MOD_OR_LEN}*islands?(?:\s+bases?)?\b|"
    r"\b(?:not|don['’]?t|dont|do\s+not|never)\b[^.;,!?\n]{0,30}\bislands?(?:\s+bases?)?\b|"
    rf"\b(?:keep\w*|leav\w+|retain\w*)\s+{_ISLAND_MOD_OR_LEN}*islands?(?:\s+bases?)?\b|"
    rf"\b(?:existing|old|current|previous|prior|recent)\s+{_ISLAND_MOD_OR_LEN}*islands?(?:\s+bases?)?\b|"
    r"\bislands?(?:\s+bases?)?\b[^.;,!?\n]{0,30}\b(?:stays?|stay|staying|remains?|remain|is\s+staying|are\s+staying|"
    r"was\s+done|were\s+done|is\s+done|already\s+done|done\s+(?:by|last|in|already|previously|years?|months?)|"
    r"completed|finished|by\s+others|by\s+(?:the\s+)?(?:owner|customer|seller|cabinet\s+company|previous)|"
    r"already\s+(?:in|there|installed|built)|excluded|not\s+included|not\s+in\s+scope|out\s+of\s+scope)\b|"
    r"\b(?:ask(?:ing)?\s+about|what\s+about|how\s+much\s+(?:for|to|is)|price\s+(?:for|to|of)|"
    r"cost\s+(?:for|to|of)|quote\s+for|wondering\s+about|thinking\s+about|maybe|consider(?:ing)?|optional(?:ly)?)\b"
    r"[^.;!\n]{0,30}\bislands?\b")
# + Ed Nov 28 ruling 4: removing or demoing an island is demo ($N kitchen demo), not an island install ask.
_ISLAND_REMOVED = re.compile(
    r"(?i)\b(?:remov\w*|demo(?:lish\w*|lition)?|tear(?:ing)?\s+out|rip(?:ping)?\s+out|pull(?:ing)?\s+out|take\s+out)\s+"
    r"(?:(?:\d+(?:\.\d+)?\s*-?\s*(?:lf|lin(?:ear)?\.?\s*(?:ft|feet|foot)|ft|feet|foot|')\.?\s+(?:of\s+)?)|"
    r"(?:the|an?|our|this|that|both|two|three|four|\d+|old|existing|current|kitchen|center|centre)\s+)*islands?(?:\s+bases?)?\b")
_ISLAND_NEG_REMOVE = re.compile(
    r"(?i)\b(?:no|without|skip|exclud(?:e|ing)|not|don['’]?t|dont|do\s+not|never|keep\w*|leav\w+)\b[^.;,!?\n]{0,30}\bislands?(?:\s+bases?)?\b"
)


def _removes_island(job: str) -> bool:
    """Ed Nov 28 ruling 4: 'remove / demo / tear out the island' bills the $N kitchen demo line."""
    if _demo_excluded(job):
        return False
    for p in re.split(r"[.;!?\n]+", job or ""):
        if _ISLAND_NEG_REMOVE.search(p):
            continue
        if _ISLAND_REMOVED.search(p):
            return True
    return False


# A new island that is installed, built, added, hung or set (it may be painted in the same sentence).
# Never "island countertop / light / wall / sink / etc.".
_ISLAND_NOT_PART = r"(?!\s+(?:counter(?:top)?s?|tops?|walls?|ceilings?|lights?|lighting|pendants?|sinks?|faucets?|outlets?|receptacles?|area|end\s+wall)\b)"
_ISLAND_INSTALLED = re.compile(
    r"(?i)\b(?:install\w*|build\w*|add(?:s|ed|ing)?|hang(?:ing)?(?:\s+(?:and|&|\+)\s+set(?:ting)?)?|set(?:s|ting)?|"
    r"put(?:ting)?\s+in|construct\w*|fram\w+)\s+"
    r"(?:(?:an?|one|the|new|kitchen|center|centre|two|three|four|five|six|both|multiple|(?:a\s+)?pair\s+of|\d+(?:\.\d+)?(?:\s*-?\s*(?:lf|lin(?:ear)?\.?\s*(?:ft|feet|foot)|ft|feet|foot|'))?)\s+)*"
    rf"islands?\b{_ISLAND_NOT_PART}|"
    rf"\bnew\s+(?:(?:kitchen|center|centre|two|three|four|five|six|\d+(?:\.\d+)?(?:\s*-?\s*(?:lf|ft|feet|foot|'))?)\s+)*islands?\b{_ISLAND_NOT_PART}")
# "island base N lf" / "N lf of island base" wording (names the island base cabinetry with a length).
_ISLAND_BASE_LF_ASK = re.compile(
    rf"(?i)(?:\b\d+(?:\.\d+)?\s*-?\s*{_ISLAND_LF_UNIT}\.?\s+(?:of\s+)?(?:(?:new|kitchen|center|centre)\s+)*islands?\s+bases?\b|"
    rf"\bislands?\s+bases?\b[^.;!?\n\d]{{0,24}}?\d+(?:\.\d+)?\s*-?\s*{_ISLAND_LF_UNIT}(?![a-z]))")


# Island joined to a cabinet install / hang-and-set verb in the same sentence ("Hang and set 12 cabinet boxes with
# an island", "12 boxes to hang and set plus an island", "set 12 bx w/ island", "Install new kitchen cabinets and an island").
_ISLAND_JOINED_TO_CABINET_ASK = re.compile(
    r"(?i)\b(?:hang(?:ing)?(?:\s+(?:and|&|\+|n)\s+set(?:ting)?)?|set(?:ting)?|install\w*|build\w*|add(?:ing)?|"
    r"put(?:ting)?\s+in|new)\b[^.;!?\n]{0,50}\b(?:cabinets?|cabinetry|boxes|bx|uppers?|lowers?)\b"
    r"[^.;!?\n]{0,35}(?:\b(?:with|plus|and)\b|w/|\+|&)[^.;!?\n]{0,25}\bislands?\b|"
    r"\b(?:cabinets?|cabinetry|boxes|bx|uppers?|lowers?)\b[^.;!?\n]{0,25}\bto\s+hang[\s-]+(?:and|&|\+|n)[\s-]+set\b"
    r"[^.;!?\n]{0,25}(?:\b(?:with|plus|and)\b|w/|\+|&)[^.;!?\n]{0,25}\bislands?\b")
_ISLAND_KITCHEN_WITH = re.compile(
    r"(?i)\bkitchen\s+with\s+(?:(?:an?|the|new|center|centre|two|three|four|both|\d+|(?:a\s+)?pair\s+of)\s+)*islands?\b")


def _island_pieces(typed: str) -> list:
    """The typed sentences that positively ask for an island (singular or plural) to be built or set.
 step 2 + (R2): singular and plural islands follow the same rules — requires an
 install/build/add/hang/set verb on the island(s), a same-sentence join to a cabinet install ('Hang and set 12
 boxes with an island', 'Install new cabinets and two islands'), 'kitchen with an island / two islands' beside a
 real cabinet ask in the same job, or an / multi-island stated length ('Island countertop 8 ft', 'island
 base 8 lf', 'two islands, 6 lf and 8 lf'). Never a bare mention ('Island.', 'An island.', 'Two islands.',
 'Kitchen with two islands.', 'Two islands, no new cabinets.', 'There is an island.', 'The kitchen has an island.',
 'Island by others', 'The island was done last year', 'Ask about an island?'), painted-only, place-only, removed,
 worked-on, or kept/negated."""
    out = []
    has_cab_ask: Optional[bool] = None
    for p in re.split(r"(?<=[.!?])\s+|\n+|;+", typed or ""):
        s = p.strip()
        if not s or not re.search(r"(?i)\bislands?\b", s) or s.endswith("?") or _ISLAND_NOT_ASKED.search(s):
            continue
        if _ISLAND_INSTALLED.search(s) or _ISLAND_JOINED_TO_CABINET_ASK.search(s):
            out.append(s)
            continue
        if _ISLAND_KITCHEN_WITH.search(s):
            if has_cab_ask is None:
                has_cab_ask = _job_asks_for_cabinets(typed, include_island=False)
            if has_cab_ask:
                out.append(s)
                continue
        if _ISLAND_PAINTED.search(s) or _ISLAND_AS_A_PLACE.search(s) or _ISLAND_REMOVED.search(s) or _ISLAND_WORKED_ON.search(s):
            continue
        if _ISLAND_BASE_LF_ASK.search(s) or island_lf(s) > 0 or (multi_island_lf(s) or 0) > 0:
            out.append(s)
    return out


def _island_asks_install(text: str) -> bool:
    """ + + Ed Nov 28 ruling 5 + step 2: single shared check delegating to _island_pieces."""
    return bool(_island_pieces(text))


def _island_piece_count(piece: str) -> Optional[int]:
    """Count of islands asked in one positive _island_pieces sentence, or None for an uncounted plural ('Install islands.')."""
    matches = list(_MULTI_ISLANDS.finditer(piece or ""))
    if matches:
        for m in matches:
            raw = " ".join((m.group("n") or "").lower().split())
            count = _MULTI_COUNT.get(raw) or (int(raw) if raw.isdigit() else None)
            if count and count >= 1:
                return count
        return None
    return 1


def _island_count(pieces: list) -> Optional[int]:
    """Total island count across positive _island_pieces sentences, or None if any plural piece has no count."""
    if not pieces:
        return None
    total = 0
    for p in pieces:
        c = _island_piece_count(p)
        if c is None:
            return None
        total += c
    return total if total > 0 else None


def _island_sized_and_unsized(pieces: list) -> Optional[tuple[list[float], int]]:
    """Split positive _island_pieces sentences into (sized_lengths, unsized_count).
 Returns None when pieces is empty or any plural piece has no count ('Install islands.')."""
    if not pieces:
        return None
    sized: list[float] = []
    unsized = 0
    for p in pieces:
        if _MULTI_ISLANDS.search(p):
            lens = multi_island_lengths(p)
            if lens:
                sized.extend(lens)
            else:
                c = _island_piece_count(p)
                if c is None:
                    return None
                unsized += c
        else:
            lens = [x for x in _single_island_lengths(p) if x > 0]
            if lens:
                if not (_ISLAND_INSTALLED.search(p) or _ISLAND_JOINED_TO_CABINET_ASK.search(p)) and unsized > 0:
                    unsized -= min(unsized, len(lens))
                sized.extend(lens)
            else:
                unsized += 1
    return sized, unsized


def _island_all_lengths(pieces: list) -> Optional[list[float]]:
    """Per-island lengths across positive _island_pieces sentences when every island has a stated
 positive length; else None (any unsized island -> HOLD)."""
    split = _island_sized_and_unsized(pieces)
    if split is None:
        return None
    sized, unsized = split
    if unsized > 0 or not sized:
        return None
    return sized


def _island_only_lengths(typed: str) -> Optional[list[float]]:
    """ (7:02 AM ET): return per-island lengths when the job is an island-only ask
 (NO cabinet install / hang-and-set ask in the job) and every island has a stated length.
 Returns None when cabinets are also asked, or when any island is missing its length."""
    pieces = _island_pieces(typed)
    if not pieces or _job_asks_for_cabinets(typed, include_island=False):
        return None
    return _island_all_lengths(pieces)


def _island_only_set_count(typed: str) -> Optional[int]:
    """(12:35 AM ET): return island count when the job is an island-only install/build ask
 (NO cabinet install ask in the job), NOT every island length is stated, and the island count is known.
 Returns None for cabinets + islands, island-only with every length stated, or uncounted plural ('Install islands.')."""
    pieces = _island_pieces(typed)
    if not pieces or _job_asks_for_cabinets(typed, include_island=False):
        return None
    if _island_all_lengths(pieces):
        return None
    return _island_count(pieces)


def _kitchen_island_base(job: str, out: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """(11:38 AM ET, card ): a kitchen island bills $N per lf of island base, added on to the
 kitchen hang and set (not the $N large package). No lf stated is a HOLD asking for the lf; the hang and set
 stays priced. Only beside a priced hang and set (when cabinets are asked); an island that is only painted,
 stays, or removed is never billed.

 (12:35 AM ET): an island-only ask (no cabinet install ask in the job) with no stated length and a
 known island count bills ISLAND_SET_ITEM ($N per island) plus ISLAND_LF_HOLD, NOT the $N hang-and-set
 package. (7:02 AM ET, overriding $N lock): an island-only ask with stated length(s)
 (no cabinet install / hang-and-set ask) bills per island max(lf * $N $N) using the existing rate-card
 rows (ISLAND_BASE_ITEM at lf for each island where lf * base_rate >= min_each; ISLAND_SET_ITEM x1 for each
 island below that minimum), with NO $N hang-and-set package and NO HOLD.
 Cabinets + islands keep $N + $N/lf with NO minimum; uncounted plural ('Install islands.') stays $N + HOLD."""
    if not rc:
        return out
    cur = _CURRENT_TYPED_JOB.get()
    typed = cur if cur is not None else raw_job_text(job or "")
    pieces = _island_pieces(typed)
    if not pieces:
        return out
    hold_row = {"description": ISLAND_LF_HOLD, "quantity": 1.0, "unit": "ls", "unit_price": 0.0, "total": 0.0, "notes": ""}
    base_card = _card_find_exact(rc, ISLAND_BASE_ITEM)
    set_card = _card_find_exact(rc, ISLAND_SET_ITEM)
    only_lens = _island_only_lengths(typed)
    if only_lens and base_card and set_card:
        from money import money
        base_rate = money(_mid_price(base_card))
        min_each = money(_mid_price(set_card))
        base_lf = 0.0
        min_count = 0
        for lf in only_lens:
            if money(lf) * base_rate >= min_each:
                base_lf += lf
            else:
                min_count += 1
        rows = [
            r for r in (out or [])
            if not _is_hang_and_set_row(r)
            and str((r or {}).get("description") or "") not in {ISLAND_BASE_ITEM, ISLAND_SET_ITEM, ISLAND_LF_HOLD}
        ]
        added = []
        if base_lf > 0:
            added.append(_line(base_card, base_lf))
        if min_count > 0:
            added.append(_line(set_card, float(min_count)))
        return rows + added
    set_count = _island_only_set_count(typed)
    if set_count and set_card:
        rows = [
            r for r in (out or [])
            if not _is_hang_and_set_row(r)
            and str((r or {}).get("description") or "") not in {ISLAND_BASE_ITEM, ISLAND_SET_ITEM, ISLAND_LF_HOLD}
        ]
        split = _island_sized_and_unsized(pieces)
        if split and split[0] and split[1] > 0 and base_card:
            from money import money
            sized_lens, unsized_n = split
            base_rate = money(_mid_price(base_card))
            min_each = money(_mid_price(set_card))
            base_lf = 0.0
            min_count = unsized_n
            for lf in sized_lens:
                if money(lf) * base_rate >= min_each:
                    base_lf += lf
                else:
                    min_count += 1
            added = []
            if base_lf > 0:
                added.append(_line(base_card, base_lf))
            if min_count > 0:
                added.append(_line(set_card, float(min_count)))
            added.append(hold_row)
            return rows + added
        return rows + [_line(set_card, float(set_count)), hold_row]
    if not job_asks_for_cabinets(job):
        return out
    if not out or not any(_is_hang_and_set_row(r) and float((r or {}).get("total") or 0) > 0 for r in out):
        return out
    rows = [r for r in out if str((r or {}).get("description") or "") not in {ISLAND_BASE_ITEM, ISLAND_SET_ITEM, ISLAND_LF_HOLD}]
    all_lens = _island_all_lengths(pieces)
    if base_card and all_lens:
        return rows + [_line(base_card, sum(all_lens))]
    return rows + [hold_row]


WH_SHORT_REPIPE_ITEM = "Water heater short re-pipe — up to 5 lf + 1-2 shutoffs (labor)"
WH_REPIPE_OVER_HOLD = ("HOLD — water heater re-pipe: over 5 lf or more than 2 shutoffs is not the $500 short re-pipe; "
                       "what is the price?")
WH_PLUMBING_HOLD = ("HOLD — water heater: what plumbing work? (a short re-pipe at the heater, up to 5 lf + 1-2 shutoffs, "
                    "is $500; or more?)")
_WH_WORD = re.compile(r"(?i)\bwater\s*heaters?\b|\bhot\s+water\s+(?:heaters?|tanks?)\b")
_WH_NEAR = re.compile(r"(?i)\bheaters?\b|\bhot\s+water\s+tanks?\b|\bwh\b")
_WH_PIPE_WORK = re.compile(r"(?i)\bshut-?\s?offs?\b|\bsupply\s+lines?\b|\bwater\s+lines?\b")
_WH_WHOLE_HOUSE = re.compile(r"(?i)\b(?:whole|entire|full|complete)\b|\bhouse\b|\bhome\b|\d\s*(?:sf|sq)\b|\bliving\b")
_WH_LF = re.compile(r"(?i)(\d+(?:\.\d+)?)\s*-?\s*(?:lf|lin(?:ear)?\.?\s*(?:ft|feet|foot)|ft|feet|foot)\b")
_WH_SHUTOFFS = re.compile(r"(?i)\b(\d+|three|four|five|six)\s+(?:(?:new|more)\s+)?shut-?\s?offs?\b")


_WH_CLAUSE_NO = re.compile(
    r"(?i)\b(?:no|not|without|don['’]?t|do\s+not|never|keep\w*|leav\w+|skip\w*|"
    r"by\s+(?:others?|owner|homeowner|tenant|gc|customer|plumber|electrician)|"
    r"someone\s+else|exclud\w*)\b"
)
# ( / ): "no re-pipe" / "no expansion tank" are exclusions of what they name. A "no / without
# don't / keep / leave / skip / exclude" or "by others" cancels a clause's pipe work only when the pipe work is what
# it names ("don't re-pipe it", "no new shutoffs", "keep the existing supply lines", "shutoffs by others");
# "without an expansion tank" cancels the tank, not the re-pipe beside it.
_WH_NEG_PIPE = re.compile(
    r"(?i)\b(?:no|not|without|don['’]?t|do\s+not|never|keep\w*|leav\w+|skip\w*|exclud\w*)\b(?:\s+[\w'’-]+){0,3}?\s+"
    r"(?:re-?\s?pip\w*|shut-?\s?offs?|supply\s+lines?|water\s+lines?|plumbing|whole[\s-]+house|(?:the\s+)?pipes?)\b|"
    r"\b(?:no|not|without|don['’]?t|do\s+not|never|skip\w*|exclud\w*)\s+re-?\s?pip\w*|"
    r"\b(?:re-?\s?pip\w*|shut-?\s?offs?|supply\s+lines?|water\s+lines?|plumbing|whole[\s-]+house|pipes?)\b"
    r"[^.;,!?\n]{0,25}\b(?:by\s+(?:others?|owner|homeowner|tenant|gc|customer|plumber|electrician)|someone\s+else|exclud\w*)\b")


def repipe_named_positively(typed: str) -> bool:
    """thin caller delegating to job_asks_for_repipe (single shared check)."""
    return job_asks_for_repipe(typed)


_WH_PIPE_LF_CTX = re.compile(
    r"(?i)\b(?:re-?\s?pip\w*|pipes?|piping|plumbing|copper|pex|cpvc|galvanized|shut-?\s?offs?|"
    r"supply\s+lines?|water\s+lines?|lines?|water\s*heaters?|heaters?)\b"
)
_WH_OTHER_TRADE_LF = re.compile(
    r"(?i)\b(?:baseboards?|casings?|trim|crown|molding|chair\s+rail|countertops?|islands?|cabinets?|"
    r"gutters?|downspouts?|fences?|decks?|framing|walls?|ceilings?|floors?|lvp|tile|carpet|"
    r"drywall|sheetrock|insulation|siding|roof|paint\w*)\b"
)


def water_heater_plumbing_ask(typed: str) -> str:
    """What plumbing a water heater job names beside the heater: "short" (a re-pipe / new shutoffs / new supply lines at
 the heater, up to 5 lf and 1-2 shutoffs: Ed's $N line), "over" (more than 5 lf or more than 2 shutoffs stated:
 a HOLD, never $N), "vague" ("install new plumbing" with nothing named: a HOLD), or "" (none, or no water
 heater). A whole-house re-pipe ("the house", living sf) is not this."""
    text = typed or ""
    if not _WH_WORD.search(text):
        return ""
    # ET review of ffbfac5 (FIX 3): "existing" and "old" are never a "no" here, and a "no / not / keep / leave" cancels
    # only its own clause, and only when that clause names the pipe work ("don't re-pipe it", "no new shutoffs").
    # step 2: any re-pipe trigger routes through job_asks_for_repipe so bare/past/existing/by-others/question
    # mentions never bill the $N short re-pipe.
    found, prev_heater = "", False
    for piece in re.split(r"(?<=[.!?])\s+|\n+|;+", text):
        clauses = [c for c in re.split(r"(?i),|\band\b|\bbut\b", piece) if c.strip()]
        live_clauses = [c for c in clauses if not _WH_NEG_PIPE.search(c)]     # exclusions
        live = " , ".join(live_clauses)
        near = bool(_WH_NEAR.search(piece)) or (prev_heater and bool(re.search(r"(?i)\bit\b", piece)))
        prev_heater = bool(_WH_NEAR.search(piece))
        # a "no whole-house re-pipe" clause is excluded above, so it no longer makes the short re-pipe whole-house
        has_pipe = bool(_WH_PIPE_WORK.search(live)) or job_asks_for_repipe(live)
        if has_pipe and near and not _WH_WHOLE_HOUSE.search(live):
            count = _WH_SHUTOFFS.search(live)
            n = {"three": 3, "four": 4, "five": 5, "six": 6}.get(count.group(1).lower()) if count else 0
            if count and n is None:
                n = int(count.group(1))
            pipe_lf_clauses = [
                c for c in live_clauses
                if _WH_PIPE_LF_CTX.search(c) or not _WH_OTHER_TRADE_LF.search(c)
            ]
            if any(float(m.group(1)) > 5 for c in pipe_lf_clauses for m in _WH_LF.finditer(c)) or (n or 0) > 2:
                return "over"
            found = "short"
    if not found and vague_plumbing_asked(text):
        found = "vague"
    return found


def _water_heater_plumbing(job: str, out: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """(11:38 AM ET, card ): "a water heater short re-pipe (up to 5 lf plus 1-2 shutoffs) is a
 $N line. Vague 'install new plumbing' with a water heater HOLDs." One $N line beside the heater line, never the
 whole-house re-pipe HOLD; a stated run over 5 lf is a HOLD. A plain water heater replace is unchanged."""
    if not out or not rc:
        return out
    cur = _CURRENT_TYPED_JOB.get()
    typed = cur if cur is not None else raw_job_text(job or "")
    kind = water_heater_plumbing_ask(typed)
    ours = {WH_SHORT_REPIPE_ITEM, WH_REPIPE_OVER_HOLD, WH_PLUMBING_HOLD}
    heater = any("water heater" in _desc_l(r) and float((r or {}).get("total") or 0) > 0
                 and str((r or {}).get("description") or "") not in ours for r in out)
    if not kind or not heater:
        return out
    rows = [r for r in out if str((r or {}).get("description") or "") not in ours]
    hold = lambda d: {"description": d, "quantity": 1.0, "unit": "ls", "unit_price": 0.0, "total": 0.0, "notes": ""}  # noqa: E731
    board_names = [str((r or {}).get("description") or "") for r in rows]
    if kind == "vague" and not vague_plumbing_asked(typed, board_names):
        return out                           # "New plumbing run." beside a billed vanity run: answered on the board
    if kind == "vague":
        # (9:24 PM ET): the vague ask still HOLDs when other plumbing (a toilet) is billed beside the
        # heater. The generic plumbing HOLD is not asked twice.
        return [r for r in rows if str((r or {}).get("description") or "") != PLUMBING_WORK_HOLD] + [hold(WH_PLUMBING_HOLD)]
    # (9:24 PM ET): a vague "install new plumbing" beside the heater's own short re-pipe is still asked.
    also_vague = ([hold(PLUMBING_WORK_HOLD)] if vague_plumbing_asked(typed, board_names)
                  and not any(str((r or {}).get("description") or "") == PLUMBING_WORK_HOLD for r in rows) else [])
    if kind == "over":
        return rows + [hold(WH_REPIPE_OVER_HOLD)] + also_vague
    card = _card_find_exact(rc, WH_SHORT_REPIPE_ITEM)
    return rows + [_line(card, 1.0) if card else hold(WH_PLUMBING_HOLD)] + also_vague


def _no_cabinet_rows_without_cabinets(job: str, out: Optional[list]) -> Optional[list]:
    """A hang-and-set package or a crown line handed in on a job that does not ask for cabinets is not billed
 (the Full home kitchen guard,; step 1 shared check). The rules never
 make these rows for such a job; this guards a row seeded from outside."""
    if not out:
        return out
    asks_cab = job_asks_for_cabinets(job)
    cur = _CURRENT_TYPED_JOB.get()
    typed = cur if cur is not None else raw_job_text(job or "")
    has_crown_ctx = asks_cab or bool(re.search(r"(?i)\bcabinet|\bkitchen|\bcrown", typed) or re.search(r"(?i)\bcabinet|\bkitchen|\bcrown", job or ""))
    if asks_cab and has_crown_ctx:
        return out
    kept = []
    for r in out:
        if not asks_cab and _is_hang_and_set_row(r):
            continue
        if not has_crown_ctx and re.search(r"(?i)\bcrown\b", str((r or {}).get("description") or "")):
            continue
        kept.append(r)
    return kept


def _cabinet_crown_beside_hang_and_set(job: str, out: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """"one package, crown is its own line". A cabinet hang-and-set job that asks for crown bills
 Cabinet crown and light rail at the package's own tier, once. It was a Full home rule; General dropped the crown
 with no line. Kept on the one card (7:48 PM ET)."""
    if not out or not rc:
        return out
    hang = next((r for r in out if _is_hang_and_set_row(r) and float((r or {}).get("total") or 0) > 0), None)
    if hang is None or any("cabinet crown and light rail" in _desc_l(r) for r in out):
        return out
    cur = _CURRENT_TYPED_JOB.get()
    typed = cur if cur is not None else raw_job_text(job or "")
    if not _job_asks_cabinet_crown(typed):
        return out
    name = _desc_l(hang)
    tier = "small" if "small" in name else "large" if "large" in name else "medium"
    crown = _card_cabinet_crown(rc, tier)
    return out + [_line(crown, 1)] if crown else out


_CHIMNEY_VENT_ASKED = re.compile(
    r"(?i)\bchimney\s*/\s*vent\b|\bboiler\b[^.;!?\n]{0,40}\bvent\b|\bvent\b[^.;!?\n]{0,40}\bboiler\b|"
    r"\bcombustion[-\s]?air\b|\b(?:chimney|flue)\s+liner\b|\b(?:line|reline)\s+the\s+(?:chimney|flue)\b")


def _named_chimney_vent(job: str, out: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """(7:48 PM ET): the Full home named-work lines stay on the one card. A systems job that names the
 boiler's vent ("WH + boiler + vent", "chimney/vent", a flue liner, combustion air) bills the Chimney / vent line
 once. General dropped it. "No vent" refuses it; a bath-fan or dryer vent, or a chimney named for other work, is
 not it."""
    if not out or not rc or not any(float((r or {}).get("total") or 0) > 0 for r in out):
        return out
    cur = _CURRENT_TYPED_JOB.get()
    typed = cur if cur is not None else raw_job_text(job or "")
    if not _CHIMNEY_VENT_ASKED.search(typed) or re.search(r"(?i)\b(?:no|without)\s+(?:vent|chimney|liner|flue)\b", typed):
        return out
    if any(re.search(r"(?i)chimney|\bflue\b|\bliner\b|combustion", str((r or {}).get("description") or "")) for r in out):
        return out
    card = _card_find(rc, "chimney / vent", "boiler")
    return out + [_line(card, 1.0)] if card else out


NOT_DRYWALL_HOLES = "HOLD — holes to patch are not in drywall (roof, floor, masonry): what is the repair?"


def _holes_not_in_drywall(job: str, out: Optional[list]) -> Optional[list]:
    """(6:49 PM ET) kept "Patch 2 holes in the roof." off the drywall hole lines on Full home. General
 billed $N of drywall patch for it. On the one card it is a HOLD: no price is made up for a roof repair."""
    if not out or not any(_is_small_patch_line(r) for r in out):
        return out
    import approved_lines as al

    cur = _CURRENT_TYPED_JOB.get()
    typed = cur if cur is not None else raw_job_text(job or "")
    parts = [p for p in re.split(r"[.;!?\n]+", typed) if re.search(r"(?i)\bholes?\b", p)]
    if not parts or al.drywall_holes_asked(typed) or al.hole_patch_asked(typed):
        return out
    if not all(al._NOT_DRYWALL.search(p) and not re.search(r"(?i)\bdrywall|sheet\s?rock|\bwalls?\b|\bceilings?\b", p) for p in parts):
        return out
    kept = [r for r in out if not _is_small_patch_line(r)]
    if not any(str((r or {}).get("description") or "") == NOT_DRYWALL_HOLES for r in kept):
        kept.append({"description": NOT_DRYWALL_HOLES, "quantity": 1.0, "unit": "ls", "unit_price": 0.0, "total": 0.0, "notes": ""})
    return kept


_BATTS_ASKED = re.compile(r"(?i)\b(?:install\w*|add\w*|put(?:ting)?\s+in|hang\w*|replac\w*)\b[^.;!?\n]*?\b(?:batts?|insulation)\b")
_BATTS_SF = re.compile(r"(?i)(\d{1,5}(?:\.\d+)?)\s*(?:sf|sq\.?\s*ft\.?|sqft|square\s+f(?:ee|oo)t)\b")


def _named_batts_with_a_size(job: str, out: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """(7:48 PM ET): the Full home named-work lines stay on the one card. "Install fiberglass batts in
 200 sf of wall." bills Install batt insulation at the stated sf. General dropped it with no line and no HOLD
 (alone it priced $N; beside paint the paint billed alone). The sf must sit in the sentence that installs the
 insulation; a board that already has an insulation line is left alone."""
    if out is None or not rc or any(re.search(r"(?i)\binsulat|\bbatt", str((r or {}).get("description") or "")) for r in out):
        return out
    cur = _CURRENT_TYPED_JOB.get()
    typed = cur if cur is not None else raw_job_text(job or "")
    for part in re.split(r"[.;!?\n]+", typed):
        if not _BATTS_ASKED.search(part) or re.search(r"(?i)\b(?:no|not|without)\s+(?:\w+\s+)?(?:batts?|insulation)|insulation\s+(?:later|by\s+others?|stains?)", part):
            continue
        sf = _batt_insulation_sf(part)
        card = _card_find(rc, "install batt insulation")
        if sf and card and sf > 0:
            kept = [r for r in out if not str((r or {}).get("description") or "").startswith("HOLD — how many sf of batt")]
            return kept + [_line(card, sf)]
    return out


_BASEBOARD_ESTIMATED = " — footage estimated from living area, confirmed at walkthrough"


def _baseboard_estimate_wording(job: str, out: Optional[list]) -> Optional[list]:
    """docs/ESTIMATOR-TAKEOFF-CURRENT.md: whole-house baseboard with no lf is living sf x 0.32 "and the description
 adds 'footage estimated from living area, confirmed at walkthrough'". Full home said so; General billed the same
 footage without the words."""
    if not out or not any(_is_baseboard_board_row(r) for r in out):
        return out
    cur = _CURRENT_TYPED_JOB.get()
    qty, estimated = _baseboard_qty(cur if cur is not None else raw_job_text(job or ""))
    if not estimated or not qty:
        return out
    done = []
    for r in out:
        desc = str((r or {}).get("description") or "")
        if _is_baseboard_board_row(r) and "footage estimated" not in desc and abs(float(r.get("quantity") or 0) - qty) < 0.5:
            r = dict(r, description=desc + _BASEBOARD_ESTIMATED)
        done.append(r)
    return done


_PREP_HOLES = re.compile(r"(?i)\b(?:nail|screw|pin|anchor|picture)\s+holes?\b")


def _nail_holes_are_paint_prep(job: str, out: Optional[list]) -> Optional[list]:
    """(6:49 PM ET): "nail holes are paint prep". On a job that paints, nail holes bill no drywall
 hole line (Full home never billed it; General added a $N first hole to "Patch nail holes and paint the walls
 300 sf."). Counted drywall holes, an access hole and touch-up holes keep their lines; "Patch the nail holes."
 with no paint keeps its patch visit."""
    if not out or not any(_is_small_patch_line(r) for r in out):
        return out
    import approved_lines as al

    cur = _CURRENT_TYPED_JOB.get()
    typed = cur if cur is not None else raw_job_text(job or "")
    if not _PREP_HOLES.search(typed) or not _job_says_paint(typed):
        return out
    if al.drywall_holes_asked(typed) or al.hole_patch_asked(typed) or al.patch_area_sf(typed) is not None:
        return out
    if re.search(r"(?i)\bholes?\b|\bdamag\w*|\bcracks?\b|\bdings?\b|\bdents?\b|\bgouges?\b|\bspots?\b", _PREP_HOLES.sub(" ", typed)):
        return out                                  # another hole or other wall damage is named beside the nail holes
    return [r for r in out if not _is_small_patch_line(r)]


def _whole_house_cleanout(job: str, out: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """"Keep my Full home rules on General with General's rates." The Full home cleanout rule
 fires from the job's wording on the one card: a bigger gut (more than one room, the whole house), a named
 cleanout ("Heavy cleanout", "full cleanout of the house") or heavy-junk words bill the sized cleanout, its
 dumpsters and the overage allowance. A single bathroom or kitchen gut does not. General billed
 none of it and dropped a named cleanout with no word."""
    if not rc or out is None or _is_hold_items(out) and not any(float((r or {}).get("total") or 0) > 0 for r in out):
        return out
    # The single-gut test ("Gut the kitchen." is room-scale, Ed Nov 22) reads the job as typed: one pass of the
    # rules hands this step a re-worded job it cannot map back.
    cur = _CURRENT_TYPED_JOB.get()
    typed = cur if cur is not None else raw_job_text(job or "")
    if _two_bathrooms_gutted(typed) and not _job_refuses_cleanout(typed) and not _full_home_cleanout_tier(job, out):
        # (10:49 PM ET): "Gut the hall bath and the master bath" counts as two baths and gets the
        # cleanout (not $N). A bath-only gut is not a "gut" to the scope reader, so the tier is named here.
        job = (job or "") + "\nHeavy cleanout."
    elif _single_bathroom_gut_only(typed) or _single_kitchen_gut_only(typed) or _one_room_tear_out(typed):
        return out
    if not _full_home_cleanout_tier(job, out):
        return out
    # A sized cleanout is a package: a seeded "need room size" HOLD does not sit beside it (the Full home rule).
    return _strip_room_size_hold(_apply_full_home_cleanout_rules(job, list(out), rc), job)


_TWO_BATHS = re.compile(
    r"(?i)\bbathrooms\b|\bbaths\b|\bboth\s+bath|\b(?:2|two|3|three|4|four)\s+(?:\w+\s+)?bath|"
    r"\bbath(?:room)?\b\s*(?:,|and|&|plus|then)\s*(?:(?:the|a|our)\s+)?(?:\w+\s+)?bath(?:room)?\b")


_SINGLE_GUT_BATH = re.compile(
    r"(?i)\b(?:(?P<pre>master|hall(?:way)?|guest|half|main|primary|basement|upstairs|downstairs|"
    r"first[\s-]+floor|second[\s-]+floor|1st[\s-]+floor|2nd[\s-]+floor|front|back|rear|full|"
    r"kids?['’]?s?|en[\s-]?suite|other|second|another)\s+)?bath(?:room)?\b"
    r"(?:\s*(?P<num>#?\d+))?(?!\s+(?:floor|tile|wall|ceiling|vanity|fan|door|sink|tub))"
    r"(?:\s+(?:on|in)\s+(?:the\s+)?(?P<loc>1st\s+floor|2nd\s+floor|first\s+floor|second\s+floor|basement|upstairs|downstairs))?"
)


def _two_bathrooms_gutted(typed: str) -> bool:
    """The gut sentences name two bathrooms or more ("the hall bath and the master bath", "both bathrooms",
 or separate sentences like "Gut the master bath. Gut the hall bath.")."""
    return _gutted_bath_count(typed) >= 2


_BATH_COUNT_WORDS = {"2": 2, "two": 2, "both": 2, "3": 3, "three": 3, "4": 4, "four": 4, "5": 5, "five": 5}


def _gutted_bath_count(typed: str) -> int:
    """How many bathrooms the gut sentences name: a stated number ("two bathrooms", "both baths"), else each bath named
 in a list ("the hall bath, the master bath and the guest bath" is 3) or across separate gut sentences ("Gut the
 master bath. Gut the hall bath." is 2), else 2 for a bare plural. 0 or 1 otherwise."""
    total = 0
    seen_single: set[str] = set()
    for p in re.split(r"[.;!?\n]+", typed or ""):
        if not re.search(r"(?i)\bgut(?:s|ted|ting)?\b", p):
            continue
        m = re.search(r"(?i)\b(2|two|both|3|three|4|four|5|five)\s+(?:(?:of\s+)?the\s+)?(?:\w+\s+)?bath", p)
        if m:
            total += _BATH_COUNT_WORDS[m.group(1).lower()]
            continue
        if _TWO_BATHS.search(p):
            total += max(2, len(re.findall(r"(?i)\bbath(?:room)?\b(?!\s+(?:floor|tile|wall|ceiling|vanity|fan|door|sink|tub))", p)))
            continue
        sm = _SINGLE_GUT_BATH.search(p)
        if sm:
            pre = " ".join((sm.group("pre") or "").lower().split())
            num = (sm.group("num") or "").lower()
            loc = " ".join((sm.group("loc") or "").lower().split())
            key = pre or num or loc or "_bare"
            if pre in {"another", "other", "second"} or key not in seen_single:
                seen_single.add(key)
                total += 1
    return total


def _bath_demo_per_gutted_bath(job: str, out: Optional[list]) -> Optional[list]:
    """(11:35 PM ET): "two gutted baths bill the $N Bath demo line per bath... Same for any count of
 named gutted baths." The line billed once however many baths were gutted."""
    if not out:
        return out
    cur = _CURRENT_TYPED_JOB.get()
    n = _gutted_bath_count(cur if cur is not None else raw_job_text(job or ""))
    if n < 2:
        return out
    done = []
    for r in out:
        if _desc_l(r).startswith("bath demo — gut to studs") and float(r.get("quantity") or 0) != n:
            each = float(r.get("unit_price") or 0)
            r = dict(r, quantity=float(n), total=round(n * each, 2))
        done.append(r)
    return done


_GUT_WORDS = re.compile(r"(?i)\bgut\w*|\brip\w*\s+(?:\w+\s+){0,2}out\b|\bto\s+(?:the\s+)?studs\b|\bdemo\w*")
_GUT_ROOMS = (("kitchen", r"\bkitchens?\b"), ("bath", r"\bbath(?:room)?s?\b"), ("basement", r"\bbasements?\b(?!\s+(?:bath|powder))"),
              ("bedroom", r"\bbedrooms?\b"), ("hall", r"\bhall(?:way)?s?\b(?!\s+bath)"), ("laundry", r"\blaundry\b"),
              ("garage", r"\bgarages?\b"), ("attic", r"\battics?\b"), ("living", r"\b(?:living|dining|family)\s+rooms?\b"))


def _one_room_tear_out(typed: str) -> bool:
    """(6:02 AM ET): "'Gut the basement bathroom.' is ONE bath: $N bath demo, no basement cleanout."
 The basement there is where the bathroom is, not a second room.
 (7:24 PM, 9:59 PM ET): one kitchen or one bathroom torn out is room-scale: no whole-house
 cleanout, dumpsters or overage. This reads the wordings the two single-gut tests do not ("full gut of kitchen,
 2x dump loads", "10x12 kitchen, gut it", "rip everything out of the kitchen, 3 loads"). A named cleanout, a
 second room, two bathrooms, or the house / a floor keeps the cleanout."""
    text = typed or ""
    if _names_house_cleanout(text) or _two_bathrooms_gutted(text):
        return False
    if re.search(r"(?i)\b(?:whole|entire|full)\s+(?:house|home|floor)\b|\b(?:house|home|twin|row\s?home|unit|apartment)\b|"
                 r"\bbathrooms\b|\bkitchens\b|\bboth\b|\b(?:2|two|3|three|4|four)\s+(?:bath|kitchen)", text):
        return False
    parts = [p for p in re.split(r"[.;!?\n]+", text) if _GUT_WORDS.search(p)]
    if not parts:
        return False
    rooms = {name for name, pat in _GUT_ROOMS for p in parts if re.search("(?i)" + pat, p)}
    if not rooms:                                    # "…kitchen. Gut it." names its room in the sentence before
        rooms = {name for name, pat in _GUT_ROOMS if re.search("(?i)" + pat, text)}
    return rooms in ({"kitchen"}, {"bath"})


@typed_job
def apply_package_rules(job: str, items: Optional[list], rc: Optional[dict] = None) -> Optional[list]:
    """Post-process Qwen lines (see _apply_package_rules_board). Last step: a held "Both rooms …" piece
 adds its HOLD row, on any board, hold-only or not."""
    # The LVP / tile HOLD rows this wrapper adds come back at the end. On a second pass they would read as a
    # held board and skip the named-task lines ("Install LVP in the bedroom. Kitchen gets 3x6 subway tile
    # backsplash." lost its backsplash, review 2026-11-15): the board pass does not see them.
    own = re.compile(r"^HOLD — (?:how many sf of LVP in the .+\? \(not sized\)$|how many sf of tile to remove\?|"
                     r"which \w+ does \"the |how many sf of LVP\? \(no floor size stated\)|which rooms get LVP\?|"
                     # ET review of d2c31a8: the floor / plumbing / sink-move HOLDs this wrapper adds are its own too. Left on
                     # the board for the next pass they read as a held board and the priced drywall patch beside them was
                     # dropped ("Install new plumbing. Patch the wall, 4x4." went from $N to $N).
                     r"new floor: what kind of floor|plumbing: what plumbing work\?|moving the sink plumbing has no price|"
                     r"how many lf of island base\?|water heater re-pipe: over 5 lf|water heater: what plumbing work\?|"
                     r"framing: how many lf of new wall\?|painted floor: )")
    if items and any(own.match(str((r or {}).get("description") or "")) for r in items):
        rest = [r for r in items if not own.match(str((r or {}).get("description") or ""))]
        if rest and not _is_hold_items(rest):
            items = rest
    out = lvp_room_labels_back(_apply_package_rules_board(job, items, rc))
    out = _baseboard_estimate_wording(job, _nail_holes_are_paint_prep(job, _whole_house_cleanout(job, out, rc)))
    out = _named_chimney_vent(job, _holes_not_in_drywall(job, _named_batts_with_a_size(job, out, rc)), rc)
    out = _cabinet_crown_beside_hang_and_set(job, _no_cabinet_rows_without_cabinets(job, out), rc)
    out = _bath_demo_per_gutted_bath(job, _named_job_with_no_line_holds(job, _sink_move_hold(job, out, rc), rc))
    out = _kitchen_gut_beside_hang_and_set(job, out, rc)
    out = _water_heater_plumbing(job, _kitchen_island_base(job, out, rc), rc)   # Ed Nov 27, 11:38 AM ET
    out = _new_wall_with_no_length(job, out, rc)                                 # Ed card (Nov 29)
    out = _painted_floor_surface_holds(job, out, rc)                             # Ed's locked paint-area rule
    if lvp_both_rooms_held(job):
        typed = lvp_both_rooms_words(raw_job_text(job or ""))
        rem = [x for x in re.split(r"[.;\n!?]+", typed)
               if re.search(r"(?i)\b(?:remov\w*|tear\s+out|rip\s+out|pull\s+up|demo\w*)\b", x) and re.search(rf"(?i)\b{_LVP_ANY_WORD}\b", x)]
        if rem and all(re.search(r"(?i)\bboth\s+rooms\b", x) for x in rem):
            # "Remove the LVP in both rooms." on three or more sized rooms: held with its HOLD (Ed A).
            out = [r for r in (out or []) if not str((r or {}).get("description") or "").startswith("Remove LVP")]
    amb = lvp_ambiguous_room(job)
    if amb and amb.get("removal_held"):
        out = [r for r in (out or []) if not str((r or {}).get("description") or "").startswith("Remove LVP")]
    if amb and not any("which " + amb["base"] in str((r or {}).get("description") or "") for r in (out or [])):
        out = list(out or []) + _hold_rows(f'which {amb["base"]} does "the {amb["base"]}" mean for the LVP? (two sized {amb["base"]}s)',
                                            notes=f'Both sized {amb["base"]}s have names; "the {amb["base"]}" is not guessed (Ed 2026-11-13).')
    # Every unsized room an LVP ask names (Ed ruling 2 on a house header, ruling 1 2026-11-14 beside a sized
    # room) is one HOLD row that names them all, also when no install row is left (review 2026-11-14,
    # eighth pass: an asked install never drops silently).
    raw_t = raw_job_text(job or "")
    if _floor_tile_tear_out(raw_t) \
            and not any(re.search(r"(?i)tile removal|kitchen demo|bath demo|floor tile|how many sf of tile", str((r or {}).get("description") or ""))
                        for r in (out or [])):
        # A tile tear-out with no sf and no demo flat standing in (review 2026-11-15, item 15): a visible HOLD.
        out = list(out or []) + _hold_rows("how many sf of tile to remove? (no tile sf stated)",
                                           notes="Tile tear-out named with no sf. Give the tile sf, then Build.")
    big = room_larger_than_house(job)
    if big:
        out = [r for r in (out or []) if not re.match(r"(?i)remove lvp", str((r or {}).get("description") or ""))
               and not _LVP_ROW_RE.search(str((r or {}).get("description") or ""))]
        out = out + _hold_rows(f"the {big[0]} is stated as {big[1]:g} sf but the house is {big[2]:g} sf: how many sf of LVP?",
                               notes="A room larger than the house is not billed (Ed 2026-11-14). Check the room's sf.")
    rm_held = _unsized_removal(job)
    if rm_held:
        # The removal names only unsized rooms: no other room's removal is billed (Ed B, ruling 1).
        out = [r for r in (out or []) if not str((r or {}).get("description") or "").startswith("Remove LVP")]
    labels = list(dict.fromkeys([u for u, _sf in (_house_unsized_ask(job) or [])] + list(_house_unsized_extra(job)) + rm_held))
    held_rx = re.compile(r"^HOLD — how many sf of LVP in the (.+?)\? \(not sized\)$")
    have = [r for r in (out or []) if held_rx.match(str((r or {}).get("description") or ""))]
    for r in have:
        for lab in re.split(r"\s*,\s*|\s+and\s+the\s+", held_rx.match(str(r.get("description"))).group(1)):
            if lab not in labels:
                labels.append(lab)
    labels = [l for l in labels if not re.search(r"(?i)\bwhich", l)]
    which_row = next((r for r in (out or []) if 'which ' in str((r or {}).get("description") or "") and "does \"the " in str((r or {}).get("description") or "")), None)
    if labels and which_row is not None and amb:
        # One HOLD row per ask (review 2026-11-15, item 16): the which-room question and the unsized rooms
        # together ("MS. Install LVP in the bedroom and the hall.").
        out = [r for r in (out or []) if r is not which_row and not held_rx.match(str((r or {}).get("description") or ""))]
        labels = [l for l in labels if not re.search(rf"(?i)\b{re.escape(amb['base'])}\b", l)]
    if labels:
        out = [r for r in (out or []) if not held_rx.match(str((r or {}).get("description") or ""))]
        name = labels[0] if len(labels) == 1 else ", the ".join(labels[:-1]) + " and the " + labels[-1]
        if which_row is not None and amb and which_row not in out:
            b0 = amb["base"]
            out = out + _hold_rows(f'which {b0} does "the {b0}" mean for the LVP? (two sized {b0}s), and how many sf of LVP in the {name}? (not sized)',
                                   notes=f'Both sized {b0}s have names; "the {b0}" is not guessed (Ed 2026-11-13). Named with no size: the {name}.')
        else:
            out = out + _hold_rows(f"how many sf of LVP in the {name}? (not sized)",
                                   notes=f"Named with no size: the {name}. Give the sf; no other room's or the house sf is used "
                                         "(Ed 2026-11-13, 2026-11-14).")
    elif which_row is not None and amb and which_row not in (out or []):
        out = list(out or []) + [which_row]
    if _lvp_house_sf_hold(job, out):
        out = list(out or []) + _hold_rows("which rooms get LVP? (only the house sf is given)",
                                           notes="The house sf is not an LVP floor (Ed 2026-11-15). Name the rooms or give the LVP sf.")
    if _lvp_needs_size_hold(job, out):
        # An LVP install with no sf and no room size anywhere ("Replace the 24x36 bathroom mirror. Install LVP.",
        # "Install LVP."): the board holds as Shop does ("sf not stated"), never a silent $N (review of 97298c8, item 8).
        out = list(out or []) + _hold_rows("how many sf of LVP? (no floor size stated)",
                                           notes="LVP named with no sf and no room size. Give the sf, then Build.")
    if lvp_both_rooms_held(job) and not any("which rooms does" in str((r or {}).get("description") or "") for r in (out or [])):
        out = list(out or []) + _hold_rows('which rooms does "both rooms" mean for the LVP? (three or more rooms are sized)',
                                            notes='"Both rooms" with three or more sized rooms is not guessed (Ed 2026-11-13). '
                                                  'Name the rooms; this piece bills after that.')
    return out


def _apply_package_rules_board(job: str, items: Optional[list], rc: Optional[dict] = None) -> Optional[list]:
    """Post-process Qwen lines; lab logs engine inject vs model."""
    #..47: the Qwen read can keep the trade words as typed ("two, 3-way switches",
    # "sheet rock"); the same canonical words as the offline read. Idempotent.
    import trade_synonyms as _trade_synonyms
    _prepared = job_for_model(job or "")
    job = _trade_synonyms.canonical_trade_words(_prepared)
    _remember_raw(job, _prepared)
    # ET review of 0ba87bf: the caulk HOLDs below are this pass's own rows. The board is built in two passes, and a
    # HOLD carried in from the first pass was added again beside a priced line ("Recaulk the tub and the baseboard"
    # showed it twice) or made the board hold-only and cleared it ("Caulk the baseboard" was a blank board). They
    # come off the incoming board here; _caulk_only_trim_lines / _recaulk_only_tub_shower_lines add them once.
    if items:
        items = [r for r in items if not _is_caulk_own_hold(r)]
    out = _apply_package_rules_impl(job, items, rc)
    out = _drop_need_join_floor_lines(job, out)
    # Hold-only boards (wrong profile / bare missing-size) clear to; notes carry
    # the HOLD. Mixed boards keep priced lines + size HOLDs (e.g. need living sf).
    if _is_hold_only_board(out) and lvp_all_rooms_cut(job) and any(
            str((r or {}).get("description") or "").startswith("HOLD — how many sf of LVP in the ") for r in (out or [])):
        # Every sized room is cut and the ask names an unsized room: its sf HOLD stays on the board
        # (review 2026-11-12), with any removal lines; never a cut room's install.
        return [r for r in out if str((r or {}).get("description") or "").startswith(("HOLD — how many sf of LVP in the ", "Remove LVP"))]
    if _is_hold_only_board(out):
        # A cover-only job keeps its cover lines / "how many cover plates?" HOLD on the board
        # (2026-11-11). A profile HOLD (wrong shop profile) still clears the board.
        if rc and not _profile_scope_hold(job, rc):
            extra = _ensure_lvp_removal_line(job, _ensure_cover_lines(job, [], rc), rc)
            if extra:
                return extra
        return []
    out = _ensure_named_kitchen_tasks(job, out, rc)
    out = _drop_sell_sink_beside_vanity(job, out)
    out = _ensure_named_bath_punch_lines(job, out, rc)
    if out is not None and (
        _job_wants_hang_sheetrock(job) or _moisture_wall_sf(job)
    ):
        out = _apply_sheetrock_qty(job, list(out), rc)
    #room-size flooring (floor tile from 5x8) before the cement-board sf HOLD, so a
    # backer with no sf does not turn the board hold-only and skip a sized floor-tile line.
    out = _ensure_room_size_flooring(job, out, rc)
    out = _ensure_wet_close_in_lines(job, out, rc)
    out = _ensure_shower_door_line(job, out, rc)
    out = _caulk_only_trim_lines(job, out, rc)  # P4
    out = _trim_install_caulk_lines(job, out, rc)  
    out = _recaulk_only_tub_shower_lines(job, out, rc)  
    out = _ensure_solid_blocking_line(job, out, rc)
    out = _ensure_grab_bars_line(job, out, rc)
    out = _ensure_towel_bar_line(job, out, rc)
    out = _ensure_medicine_cabinet_line(job, out, rc)
    out = _ensure_vanity_light_bar_line(job, out, rc)
    out = _ensure_bath_exhaust_fan_line(job, out, rc)
    out = _ensure_gutter_lines(job, out, rc)
    out = _ensure_subfloor_line(job, out, rc)
    out = _apply_door_casing_line(job, out, rc)
    out = _apply_access_hole_patch(job, out, rc)
    out = [r for r in (out or []) if not _is_bathroom_reno_package_row(r)]
    if _is_demo_only_job(job):
        out = _demo_only_board(job, out)
    try:
        import rule_engine as _re
    except Exception as exc:
        _LOG.exception("pricing step failed: %s", "rule engine")
        out = list(out or [])
        detail = f"{type(exc).__name__}: {exc}"
        out.extend(_hold_rows(f"rule engine failed ({detail})", notes=detail))
    else:
        def _hang(board):
            hang_rows, _hang_notes = _re.hang_and_set_rows(job, rc)
            if hang_rows:
                board = [
                    r for r in (board or [])
                    if not _is_hang_and_set_row(r) and not _is_per_box_cabinet_row(r)
                ]
                board.extend(hang_rows)
            return board

        def _paint_lines(board):
            if _should_apply_paint_punch(job, rc):
                priced = _paint_punch_items(job, rc)
                kept = [
                    r for r in (board or [])
                    if not _is_paint_work_row(r) and not _is_small_patch_line(r)
                ]
                return kept + list(priced or [])
            if (
                _job_says_paint(job)
                and not _is_paint_touch_job(job)
                and not _is_paint_punch_job(job)
                and not _should_apply_paint_punch(job, rc)
            ):
                # Do not strip a full paint-shop takeoff (trim / doors / supplies).
                has_takeoff = any(
                    re.search(
                        r"paint\s*&\s*supplies|paint trim|paint doors|paint base",
                        str((r or {}).get("description") or ""),
                        re.I,
                    )
                    for r in (board or [])
                )
                painted = _re._paint_two_lines(job, rc)
                if painted and not has_takeoff:
                    board = [r for r in (board or []) if not _is_surface_paint_row(r)]
                    board.extend(painted)
            return board

        out = _run_pricing_step(out, "hang and set", _hang)
        out = _run_pricing_step(
            out,
            "named lines",
            lambda board: _re._apply_new_named_lines(job, board or [], rc),
        )
        out = _run_pricing_step(
            out,
            "never-stack",
            lambda board: _re._drop_never_stack(board or []),
        )
        out = _run_pricing_step(out, "paint lines", _paint_lines)
        out = _run_pricing_step(
            out,
            "paint extras",
            lambda board: _re._paint_extras(job, board or [], rc),
        )
    out = _drop_sell_sink_beside_vanity(job, out)
    if rc and str(rc.get("profile") or "general") == "general":
        # Named 200A panel beside a rewire is its own line (Q5).
        out = _ensure_general_panel_beside_rewire(job, out, rc)
        # Same finish steps the full-home path runs.
        out = _apply_whole_house_finish(job, out, rc)
        out = _collapse_finish_electric_family(job, out)
        out = _collapse_finish_plumbing_family(out)
    # (ET card answer): "When Finish electric bills, don't also bill new receptacles" (every card).
    out = _drop_receptacles_beside_finish_electric(out)
    out = _ensure_drop_ceiling_line(job, out, rc)
    out = _ensure_named_prime_line(job, out, rc)
    out = _apply_toilet_reset_line(job, out, rc)  
    out = _apply_toilet_flange_line(job, out, rc)  # flange add-on
    out = _pin_formula_card_prices(out, rc)
    # A stated LVP sf is the LVP quantity, after every room / living-sf writer.
    out = _apply_stated_lvp_sf(job, out)
    # Ed /: separate rooms are separate LVP lines unless the floors run together.
    from job_counts import stated_lvp_sf as _stated_lvp

    if not (_stated_lvp(raw_job_text(job or "")) or _stated_lvp(job or "")):  # the typed job, as Shop reads it
        out = _split_lvp_rows(job, out, r"^(?!Remove\b).*(?:\blvp\b|\blvt\b|luxury\s+vinyl)", "install", rc)
    # Cover plates: $N standard / $N double or atypical card lines.
    out = _ensure_cover_lines(job, out, rc)
    # Removal-only LVP: $N/sf removal line, else a HOLD for sf.
    out = _ensure_lvp_removal_line(job, out, rc)
    from job_counts import stated_lvp_removal_sf as _stated_removal

    if not (_stated_removal(raw_job_text(job or "")) or _stated_removal(job or "")):
        out = _split_lvp_rows(job, out, r"^Remove LVP / LVT flooring \(labor\)", "removal", rc)
    out = _fold_haul_trash(job, out, rc)
    out = _apply_customer_notes_only(out)
    out = _drop_patch_lines_under_full_hang(job, out)
    out = _strip_retired_quote_rows(job, out)
    out = pick_toilet_reset_line(out, rc)  # (Ed 10:12 AM): on site or standalone, on the finished board
    out = apply_cabinet_lines(job, out, rc)  # cabinet painting / hardware at stated counts
    out = _drop_countertop_without_lf(job, out)  # no counter lf is the countertop HOLD
    out = apply_approved_lines(job, out, rc)  # ( prices)
    out = sort_board_items(out, rc)
    lab_engine_inject_audit(job, items, out)
    return out


def _approved_patch_line(typed: str, out: list, rc: Optional[dict]) -> list:
    """A measured patch area is the $N/sf line ($N minimum, no cap), never the sheetrock card or the per-hole lines."""
    import approved_lines as al
    import rule_table as rt

    sf = al.patch_area_sf(typed)
    card = _card_find_exact(rc, al.DRYWALL_PATCH)
    if al.patch_not_hang(typed):
        # Ed 6:49 PM ET: patching alone is never whole-house sheetrock.
        out = [r for r in out if not _is_hang_sheetrock_row(r)]
    stated = sf if sf is not None else stated_patch_sf(typed)
    if stated is None:
        return out
    # Sheetrock the job hangs or closes in keeps its line and its own area. A sheetrock row only the patch made goes.
    hang = al.drywall_hung(typed)
    kept = []
    for row in out:
        if _desc_l(row) == al.DRYWALL_PATCH.lower() or _is_small_patch_line(row):
            continue
        if _is_hang_sheetrock_row(row) and not hang and abs(float(row.get("quantity") or 0) - stated) < 0.01:
            continue
        kept.append(row)
    if sf is None:  # another material's area beside a patch word: no sheetrock for it, and the hole lines stay
        return [r for r in out if not (_is_hang_sheetrock_row(r) and r not in kept)]
    if not card:  # never the sheetrock card; labor_slices._named_scope_holds adds the HOLD
        return kept
    row = _line(card, sf)
    floor = rt.min_total_for(al.DRYWALL_PATCH)
    if floor and row["total"] < floor:
        row["total"] = float(floor)
        row["min_total_applied"] = float(floor)
    return kept + [row]


def _approved_base_525(typed: str, out: list, rc: Optional[dict]) -> list:
    """5-1/4 in base is $N/lf. Plain baseboard beside it stays $N/lf at its own lf."""
    import approved_lines as al
    from job_counts import stated_baseboard_lf

    card = _card_find_exact(rc, al.BASE_525)
    if not card or not al.base_525_asked(typed):
        return out
    rest = al.without_525(typed)
    plain = bool(re.search(r"(?i)\bbase\s?boards?\b", rest)) and bool(re.search(r"(?i)\b(?:install\w*|new|replac\w*)\b[^.;\n]*\bbase\s?boards?\b", rest))
    rows = [r for r in out if _desc_l(r).startswith("install baseboard")]
    lf = al.base_525_lf(typed)
    mine = [r for r in out if _desc_l(r) == al.BASE_525.lower()]  # the board rules can run twice
    if lf is None and mine:
        return out
    out = [r for r in out if r not in mine]
    if lf is None and rows and not plain:
        lf = float(rows[0].get("quantity") or 0)  # the length the job already reads (the room)
    if not lf:
        return out
    kept: list = []
    for row in out:
        if row in rows:
            plain_lf = stated_baseboard_lf(rest) if plain else None
            if plain and plain_lf:
                kept.append(_pin_row_to_card(row, _card_find_exact(rc, "Install baseboard (labor)"), plain_lf))
            continue
        kept.append(row)
    return kept + [_line(card, lf)]


def _approved_baseboard_paint(typed: str, out: list, rc: Optional[dict]) -> list:
    """(6:49 PM ET): installed baseboard is painted only when the text says paint, at the installed lf."""
    import approved_lines as al

    if al.baseboard_paint_without_lf(typed):
        # "Paint the baseboard in a 12x12 bedroom.": the room's baseboard is painted, not installed (Ed 8:38 PM ET).
        sized = [r for r in out if _desc_l(r).startswith("install baseboard")]
        card = _card_find(rc, "paint base / casing") or _card_find(rc, "paint base")
        if sized and card:
            lf = sum(float(r.get("quantity") or 0) for r in sized)
            out = [r for r in out if r not in sized]
            if lf and not any(re.match(r"paint base|paint trim", _desc_l(r)) for r in out):
                out = out + [_line(card, lf)]
                out = [r for r in out if not re.match(r"paint\s*(?:&|and)?\s*supplies", _desc_l(r))]
                supplies = _paint_supplies_row(typed, out, rc)
                out = out + ([supplies] if supplies else [])
            return out
    base_only, casing_only = al.trim_paint_only_lf(typed)
    only = round(base_only + casing_only, 2)
    if only:
        # Ed 8:38 PM ET: "Paint 40 lf of baseboard" bills paint, not an install. Painted-only casing the same.
        if base_only:
            out = [r for r in out if not _desc_l(r).startswith("install baseboard")]
        if casing_only and not al.casing_installed(typed):
            out = [r for r in out if not _desc_l(r).startswith("install casing")]
        if al.casing_painted(typed):  # casing the text also installs and paints is painted at its own lf on top
            only = round(only + (al.casing_install_lf(typed) or 0), 2)
        card = _card_find(rc, "paint base / casing") or _card_find(rc, "paint base")
        painted = [r for r in out if re.match(r"paint base|paint trim", _desc_l(r))]
        if card and not painted:
            out = out + [_line(card, only)]
        elif card and len(painted) == 1 and float(painted[0].get("quantity") or 0) != only:
            out = [(_line(card, only) if r is painted[0] else r) for r in out]
            out = [r for r in out if not re.match(r"paint\s*(?:&|and)?\s*supplies", _desc_l(r))]
        if card and not any(re.match(r"paint\s*(?:&|and)?\s*supplies", _desc_l(r)) for r in out):
            supplies = _paint_supplies_row(typed, out, rc)
            out = out + ([supplies] if supplies else [])
        return out
    base_painted, casing_painted = al.baseboard_painted(typed), al.casing_painted(typed)
    if not base_painted and not casing_painted:
        return out
    card = _card_find(rc, "paint base / casing") or _card_find(rc, "paint base")
    lf = sum(float(r.get("quantity") or 0) for r in out if _desc_l(r).startswith(("install baseboard", "install 5-1/4 in baseboard"))) if base_painted else 0.0
    if casing_painted:  # installed casing the text paints (its lf from the text: the casing row is added after this step)
        lf += al.casing_install_lf(typed) or sum(float(r.get("quantity") or 0) for r in out if _desc_l(r).startswith("install casing"))
    if not card or not lf:
        return out
    if _paint_mat.paints_only_pieces(typed):  # no wall or ceiling is painted: the reader's own room paint comes off
        out = [r for r in out if not re.match(r"paint (?:interior walls|ceiling)|paint & supplies", _desc_l(r))]
    if not any(re.match(r"paint base|paint trim", _desc_l(r)) for r in out):
        out = out + [_line(card, lf)]
    if not any(re.match(r"paint\s*(?:&|and)?\s*supplies", _desc_l(r)) for r in out):
        supplies = _paint_supplies_row(typed, out, rc)
        out = out + ([supplies] if supplies else [])
    return out


def _approved_product_lf(item: str):
    """Clamshell / shoe / vinyl cove at its stated lf. A plain baseboard row at that same lf was this product."""
    def step(typed: str, out: list, rc: Optional[dict]) -> list:
        import approved_lines as al

        lf = al.product_lf(typed, item)
        card = _card_find_exact(rc, item)
        if not lf or not card or any(_desc_l(r) == item.lower() for r in out):
            return out
        if item != al.SHOE:
            out = [r for r in out if not (_desc_l(r).startswith("install baseboard") and abs(float(r.get("quantity") or 0) - lf) < 0.01)]
        return out + [_line(card, lf)]
    return step


def _approved_gap_rows(typed: str, out: list, rc: Optional[dict]) -> list:
    """Gaps found while testing (2026-11-24): each fixture's own verb decides its row. No price is made up; work with no card
 line is a HOLD (`labor_slices._named_scope_holds`)."""
    import approved_lines as al

    # A double and a single installed, or a double that is only removed.
    mix = al.vanity_install_mix(typed)
    if mix and not al.walls_open(typed):
        for name, n in (("Install double-sink vanity (labor)", mix[0]), ("Install single vanity (labor)", mix[1])):
            card = _card_find_exact(rc, name)
            rows = [r for r in out if _desc_l(r) == name.lower()]
            if not card:
                continue
            if not n:
                out = [r for r in out if r not in rows]
            elif not rows:
                out = out + [_line(card, float(n))]
            elif float(rows[0].get("quantity") or 0) != n:
                out = [(_line(card, float(n)) if r is rows[0] else r) for r in out if r is rows[0] or r not in rows]
    # ET review of bd58541: the rough-in row's own name is not a vanity to install.
    if al.roughin_is_the_only_vanity_word(typed):
        out = [r for r in out if _desc_l(r) not in {"install single vanity (labor)", "install double-sink vanity (labor)"}]
    # Removed baseboard is not an install.
    if al.baseboard_removed_only(typed):
        out = [r for r in out if not _desc_l(r).startswith("install baseboard")]
    # baseboard removal $N / lf (was a $N HOLD). No lf stays a HOLD (labor_slices).
    removed = al.baseboard_removed_lf(typed)
    card = _card_find_exact(rc, al.BASE_REMOVAL)
    if removed and card and not any(_desc_l(r) == al.BASE_REMOVAL.lower() for r in out):
        out = out + [_line(card, removed)]
    # vanity drains and supply lines, 1 per vanity (was a $N HOLD).
    parts = al.vanity_parts_count(typed)
    card = _card_find_exact(rc, al.VANITY_PARTS)
    if parts and card and not any(_desc_l(r) == al.VANITY_PARTS.lower() for r in out):
        out = out + [_line(card, parts)]
    # "Approved: pedestal sink install $N wall-hung $N blocking retrofit $N extra line;
    # hookups included, nothing added on top." A bathroom sink with no vanity: its own line (the Sink line is the kitchen
    # sink's). No type named bills like a pedestal (Ed: "I want to bill it like a pedestal").
    pedestals, wall_hung = al.bath_sink_install_kinds(typed)
    ped_card, wall_card = _card_find_exact(rc, al.PEDESTAL_SINK), _card_find_exact(rc, al.WALL_HUNG_SINK)
    if (pedestals or wall_hung) and ped_card and wall_card:
        kitchen = bool(_job_asks_named_kitchen_sink(al._SINK_SUPPLY.sub(" ", typed)) and re.search(
            r"(?i)\b(?:kitchen|under[\s-]?mount|drop[\s-]?in)\s+sinks?\b", typed))
        if not kitchen:
            # Hookups are included: the Sink line, the faucet, the supply lines and the drain line are not billed on top.
            out = [r for r in out if not re.match(
                r"(?:sink\b|replace sink faucet|install sink faucet|faucet\b|replace supply line|sink drain and p-trap)", _desc_l(r))]
        else:
            out = [r for r in out if not re.match(r"(?:replace supply line|sink drain and p-trap)", _desc_l(r))]
            sink_card = _card_find_exact(rc, "Sink")
            if sink_card and not any(_desc_l(r) == "sink" for r in out):
                out = out + [_line(sink_card, 1)]  # the kitchen sink named beside it keeps its own line
        for card, n, name in ((ped_card, pedestals, al.PEDESTAL_SINK), (wall_card, wall_hung, al.WALL_HUNG_SINK)):
            if n and not any(_desc_l(r) == name.lower() for r in out):
                out = out + [_line(card, n)]
        blocking = al.sink_blocking_count(typed)
        block_card = _card_find_exact(rc, al.SINK_BLOCKING)
        if blocking and block_card and not any(_desc_l(r) == al.SINK_BLOCKING.lower() for r in out):
            out = out + [_line(block_card, blocking)]
    # 5:11 / 5:25 PM ET: "A faucet installed with a new sink, kitchen or bath, is included in the sink price;
    # only a faucet swap on an existing sink bills $N." One faucet is covered by each new sink on the board (a kitchen
    # Sink line, a pedestal or wall-hung sink, a vanity; a double vanity covers two). A faucet replaced beyond that is a
    # swap on a sink that stays: $N on both cards.
    # Ed 5:49 PM ET: "Fix the faucet counter now." Faucets are counted by room from the text, so a kitchen sink covers a
    # kitchen faucet and a vanity or bathroom sink covers a bath faucet; a faucet in another room is a swap.
    out = faucets_with_new_sinks(out, _card_find_exact(rc, al.FAUCET_ON_EXISTING_SINK), al.sink_faucet_rooms(typed),
                                 _card_find_exact(rc, "Replace sink faucet (labor)"),
                                 # The kitchen's Sink line can be added after this step: the text says it is coming.
                                 # A pedestal / wall-hung sink beside a kitchen faucet is not a kitchen sink (ET review
                                 # of fabf99a): with a bathroom sink install the kitchen sink has to be named itself.
                                 kitchen_sinks=1 if _job_asks_named_kitchen_sink(al._SINK_SUPPLY.sub(" ", typed)) and (
                                     not (pedestals or wall_hung) or re.search(
                                         r"(?i)\b(?:kitchen|under[\s-]?mount|drop[\s-]?in)\s+sinks?\b", typed)) else 0)
    # (4:34 PM ET): a sink drain with no room named is a HOLD (labor_slices): never the Sink line for it.
    if al.sink_drain_without_a_room(typed):
        out = [r for r in out if _desc_l(r) != "sink"]
    # (2:02 PM ET): "Approved: sink drain and P-trap replacement $N labor plus parts, no service call on
    # top." A bathroom lav's drain assembly and P-trap on an existing sink, 1 per sink. Supply lines stay their own line.
    drains = al.bath_sink_drain_changes(typed)
    card = _card_find_exact(rc, al.SINK_DRAIN)
    if drains and card and not any(_desc_l(r) == al.SINK_DRAIN.lower() for r in out):
        out = out + [_line(card, drains)]
    if drains and card and al.sink_named_only_for_its_drain(typed):
        out = [r for r in out if _desc_l(r) != "sink"]  # the sink only says whose drain it is
    # a supply line replaced on its own, toilet or sink. A toilet's supply line is not a new toilet.
    toilet_lines, sink_lines = al.supply_line_counts(typed)
    if al.bath_sink_installs(typed):
        sink_lines = 0  # Ed 2:35 PM ET: a sink install includes its 2 supply lines; nothing is added on top
    card = _card_find_exact(rc, al.SUPPLY_LINE)
    if card and (toilet_lines or sink_lines):
        import takeoff_engine as _take

        _no_lines = al.without_toilet_supply_lines(typed)  # "supply lines on 2 toilets" names lines, not 2 toilets
        if toilet_lines and not _take._toilet_set_count(_no_lines) and not _take._toilet_reset_count(_no_lines):
            out = [r for r in out if not _desc_l(r).startswith(("toilet set", "install toilet"))]
        elif toilet_lines:
            toilet_lines = 0  # a new or reset toilet's supply line is part of that line
        faucet_row = r"(?:replace sink faucet|faucet\b|sink\b(?! drain)|install .*(?:faucet|sink))"
        if sink_lines and al.sink_named_only_for_its_supply_lines(typed):
            out = [r for r in out if not re.match(faucet_row, _desc_l(r))]  # the sink only names its lines
        elif sink_lines and any(re.match(faucet_row, _desc_l(r)) for r in out):
            sink_lines = 0  # a faucet or sink replacement includes its supply lines
        n = toilet_lines + sink_lines
        if n and not any(_desc_l(r) == al.SUPPLY_LINE.lower() for r in out):
            out = out + [_line(card, n)]
    # ET review of 10e86bc: "Paint the door casing on 2 doors." billed Install casing 68 lf. Painted-only casing is never
    # an install (Ed 8:38 PM ET, Nov 24).
    # The casing is the paint verb's own object ("Paint the door casing on 2 doors."). A list item after other paint
    # ("paint walls and trim, door casing on 4 doors", P5) is still a casing ask.
    if not al.casing_installed(typed) and re.search(
            r"(?i)\bpaint(?:ing)?\s+(?:(?:the|all|new|existing|old)\s+)*(?:(?:door|window)\s+)?(?:casings?|(?:door|window)\s+(?:trim|frames?|jambs?))\b", typed):
        out = [r for r in out if not _desc_l(r).startswith("install casing")]
    # "Install 20 lf of casing." bills the casing row at its lf.
    lf = al.casing_install_lf(typed)
    card = _card_find(rc, "install casing")
    rows = [r for r in out if _desc_l(r).startswith("install casing")]
    if lf and card and not re.search(r"(?i)\bpre-?hung\b", typed):
        if not rows:
            out = out + [_line(card, lf)]
        elif len(rows) == 1 and float(rows[0].get("quantity") or 0) != lf:
            # The row took the first casing lf in the text (the painted 20, not the installed 40).
            out = [(_line(card, lf) if r is rows[0] else r) for r in out]
    return out


# "A faucet with a new vanity is included in the vanity price." A double vanity covers two.
_NEW_SINK_ROWS = {"sink": 1, "pedestal sink install (labor)": 1, "wall-hung sink install (labor)": 1,
                  "install single vanity (labor)": 1, "install double-sink vanity (labor)": 2}
_FAUCET_INSTALL_ROWS = {"install sink faucet (labor)", "faucet"}
_FAUCET_REPLACE_ROW = "replace sink faucet (labor)"


_KITCHEN_SINK_ROWS = {"sink": 1}
_BATH_SINK_ROWS = {"pedestal sink install (labor)": 1, "wall-hung sink install (labor)": 1,
                   "install single vanity (labor)": 1, "install double-sink vanity (labor)": 2}
_FAUCET_IN_A_PACKAGE = ("bathroom plumbing labor package", "finish plumbing")


def faucets_with_new_sinks(rows: list, swap_card: Optional[dict], named: Optional[dict] = None,
                           replace_card: Optional[dict] = None, kitchen_sinks: int = 0) -> list:
    """5:25 / 5:49 PM ET: a faucet that goes in with a new sink or a new vanity is in that line's price (no
 faucet line); a faucet replaced on a sink that stays is the $N swap line; a new faucet with no new sink keeps
 Install sink faucet. ``named`` is the text's sink faucets by room (approved_lines.sink_faucet_rooms): a kitchen Sink
 line covers a kitchen faucet, a vanity or bathroom sink covers a bath faucet, and a faucet with no room goes with
 whichever new sink is left. Rows that are not sink faucets are untouched. Idempotent."""
    if not swap_card or any(_desc_l(r).startswith(_FAUCET_IN_A_PACKAGE) for r in rows):
        return rows
    swap_name = str(swap_card.get("item") or "").lower()
    faucet = lambda r: _desc_l(r) in _FAUCET_INSTALL_ROWS or _desc_l(r) in {_FAUCET_REPLACE_ROW, swap_name}
    qty = lambda r: int(float(r.get("quantity") or 0))
    kitchen = max(int(kitchen_sinks or 0), sum(qty(r) * _KITCHEN_SINK_ROWS[_desc_l(r)] for r in rows if _desc_l(r) in _KITCHEN_SINK_ROWS))
    bath = sum(qty(r) * _BATH_SINK_ROWS[_desc_l(r)] for r in rows if _desc_l(r) in _BATH_SINK_ROWS)
    installs = sum(qty(r) for r in rows if _desc_l(r) in _FAUCET_INSTALL_ROWS)
    replaced = sum(qty(r) for r in rows if _desc_l(r) in {_FAUCET_REPLACE_ROW, swap_name})
    counted = dict(named or {})
    total = sum(counted.values())
    if total < installs + replaced:              # the board knows of more than the text reader: trust the board
        counted = {"kitchen": 0, "bath": 0, "any": installs + replaced}
        total = installs + replaced
    if not total:
        return rows
    if not kitchen and not bath:
        # No new sink: a replaced faucet is the swap line (the ones the board missed too); a new faucet stays as it is.
        swaps = max(replaced, total - installs)
        if not swaps:
            return rows
        out = [r for r in rows if _desc_l(r) not in {_FAUCET_REPLACE_ROW, swap_name}]
        return out + [_line(swap_card, float(swaps))]
    spare = max(0, kitchen - counted.get("kitchen", 0)) + max(0, bath - counted.get("bath", 0))
    uncovered = (max(0, counted.get("kitchen", 0) - kitchen) + max(0, counted.get("bath", 0) - bath)
                 + max(0, counted.get("any", 0) - spare))
    out = [r for r in rows if not faucet(r)]
    if uncovered:
        only_new = bool(installs) and not replaced and total == installs
        keep = next((r for r in rows if _desc_l(r) in _FAUCET_INSTALL_ROWS), None) if only_new else None
        if keep is not None:
            out.append(dict(keep, quantity=float(uncovered), total=round(uncovered * float(keep.get("unit_price") or 0), 2)))
        else:
            out.append(_line(swap_card, float(uncovered)))
    return out


def _approved_hole_rows(typed: str, out: list, rc: Optional[dict]) -> list:
    """ET review of 2331f72: an access hole, or holes with touch-up spots, bill the hole rows on any card that has them
 (Full home billed nothing). A board that already has a hole row is left alone."""
    import approved_lines as al

    n = al.hole_patch_count(typed)
    if not n or any(_is_small_patch_line(r) for r in out) or al.patch_area_sf(typed) is not None:
        return out
    first = _card_find(rc, "small drywall patch", "first hole")
    more = _card_find(rc, "small drywall patch", "additional hole")
    if not first:
        return out
    out = out + [_line(first, 1)]
    if more and n > 1:
        out = out + [_line(more, n - 1)]
    return out


def _approved_double_vanity_installs(typed: str, out: list, rc: Optional[dict]) -> list:
    """Ed 8:38 PM ET: two double vanities in two rooms are two installs; a single made a double is a double install."""
    import approved_lines as al

    n = al.double_vanity_installs(typed)
    card = _card_find_exact(rc, "Install double-sink vanity (labor)")
    if not n or not card:
        return out
    rows = [r for r in out if _desc_l(r) == "install double-sink vanity (labor)"]
    if not rows:
        if re.search(r"(?i)\bby\s+(?:others?|owner)\b", typed):
            return out
        return [r for r in out if not _desc_l(r).startswith("install single vanity")] + [_line(card, float(n))]
    if float(rows[0].get("quantity") or 0) < n:
        return [(_line(card, float(n)) if r is rows[0] else r) for r in out]
    return out


def _approved_counted(item: str, count, *, beside: str = ""):
    """A fixed line at the count ``count(typed)`` reads; not beside a row ``beside`` names."""
    def step(typed: str, out: list, rc: Optional[dict]) -> list:
        n = count(typed)
        card = _card_find_exact(rc, item)
        if not n or not card or any(_desc_l(r) == item.lower() or (beside and re.search(beside, _desc_l(r))) for r in out):
            return out
        return out + [_line(card, float(n))]
    return step


def apply_approved_lines(job: str, items: Optional[list], rc: Optional[dict]) -> Optional[list]:
    """( prices): the approved lines the typed job asks for, on any card that has them."""
    if not rc or any("wrong shop profile" in _desc_l(r) for r in (items or [])):
        return items
    typed = raw_job_text(job or "")
    out = list(items or [])
    import approved_lines as al

    for step in (
        _approved_patch_line,
        _approved_counted(al.VANITY_RUN, al.vanity_run_count, beside=r"vanity supply and drain rough-in"),
        _approved_counted(al.MIRROR, al.mirror_count),
        _approved_counted(al.LIGHT_BAR, al.combo_count),
        _approved_counted(al.ROUGH_VANITY, al.vanity_roughin_count),
        _approved_counted(al.TRANSITION, al.transition_count),
        _approved_counted(al.APPLIANCE_HAUL, al.appliance_haul_count),
        _approved_counted(al.SKIM, al.skim_sf),
        _approved_product_lf(al.CLAMSHELL), _approved_product_lf(al.SHOE), _approved_product_lf(al.COVE),
        _approved_counted(al.WASHER_DRYER, al.washer_dryer_pairs),
        _approved_counted(al.WASHER_OR_DRYER, al.single_machine_count),
        _approved_base_525,
        _approved_counted(al.THRESHOLD, al.threshold_count),
        _approved_baseboard_paint,
        _approved_double_vanity_installs,
        _approved_hole_rows,
        _approved_gap_rows,
        _approved_high_ceiling_paint,
    ):
        out = step(typed, out, rc)
    return out


def _approved_high_ceiling_paint(typed: str, out: list, rc: Optional[dict]) -> list:
    """a stated ceiling height above 8 ft multiplies wall and ceiling paint labor
 (paint_height); staging is one $N / day line a job at 12 ft+, vaulted / cathedral, two-story or a stairwell paint
 job. The ceiling factor only touches a ceiling line that is on the board. Runs last; safe to run again."""
    import paint_height

    out = paint_height.scale_rows(typed, out)
    days = paint_height.staging_days(typed)
    card = _card_find_exact(rc, paint_height.STAGING)
    painted = any(paint_height._kind(r.get("description")) for r in out if isinstance(r, dict))
    have = [r for r in out if _desc_l(r) == paint_height.STAGING.lower()]
    if not (days and card and painted):
        return [r for r in out if r not in have] if have and not (days and painted) else out
    if have and float(have[0].get("quantity") or 0) == float(days):
        return out
    return [r for r in out if r not in have] + [_line(card, float(days))]


RATE_USAGE_RULES = """
RATE CARD USAGE RULES:
- Closest card row. Card midpoint. Nudge ±2% stacks each click on Formula markup.
- Never stack a package with its parts. Never use a package for one simple install.
- No finish-basement, living-area, or 32x35 package. Finished basement / large reno: Framing, Electrical, Sheetrock, Floors, Trim/doors/windows (only what is on the job), Caulk and paint.
- Soffit folds into Framing (scraps) and Sheetrock (+2–3 sheets). Do not add a soffit line.
- Drywall qty = walls + ceiling (+ soffit sheets), never floor sf. Baseboard qty = wall lf, not per door. 3-14 / 3-1/4 / 3.25 = 3.25 inch base. Prehung includes casing.
- Paint/Spackle quotes ALL interior paint/spackle/drywall-finish jobs (rooms, halls, stair walls). Do not HOLD for basement/kitchen/hall/stair words. HOLD only water extraction, basement finish packages, kitchen hang/set, or deck/fence primary.
- Industry takeoff: walls $/sf (peri × height) + ceiling $/sf (L×W) + trim lf + doors each + prep. Coat counts from the job go in notes. Never stack a room paint package with walls+ceiling on the same area. Never price trim as 1 lf when rooms are known.
- Paint on mixed jobs (other trades) = walls $/sf + ceiling $/sf as two card lines. Half-day ($325) is a floor for mixed jobs / a small paint add-on — not a dedicated punch visit. Punch-only jobs are not priced. Paint/Spackle labor $/sf is labor only; paint $ is the Paint & supplies materials line from sku_book. Do not bury gallons in labor.
- Electrical is one new-construction line (recs, wafer/puck lights, switches). Recessed lights / wafers / pucks / slim LEDs / pot lights / cans = the recessed wafer/puck line. Never replace, never invent $/can.
- Epoxy: shop Flooring "Epoxy finish concrete" includes material. That is the Floors line.
- Demo flat includes one pickup haul. Haul and dump is one $400 allowance only with no kitchen or bath demo flat and no dumpster. Sink/counter removal without cabinets is Kitchen demo — sink and countertop ($300), never stacked with another kitchen demo flat. Do not emit Haul trash, Haul to dump, Trash removal, Remove old, Kitchen dump, or Demolition labor loads. Dumpster only when a box is coming, and then no Haul and dump. A gut does not also bill flooring removal.
- Kitchen hang-and-set is one package: small/medium/large by box count, else cabinet lf, else living sf. Any island is large. Extra boxes over 18 add $350 each. Scribe, toe kicks, and end caps are not lines. Crown or light rail adds Cabinet crown and light rail only, with that package. Floor only if they said floor. Rehang two cabinets: per-box only.
- Install doors = prehung (also pre-hung / pre hung). Door slabs = hang-slab, no $300 credit. $225/window only if they said install windows.
- Flooring: living/whole-house product qty may use living sf; a named room (bedroom ~120 sf) uses that room. Bath/kitchen tile and wet areas never inherit living sf — need room sf or HOLD.
""".strip()

RATE_USAGE_RULES_FULL_HOME = """
RATE CARD USAGE RULES (FULL HOME / RENOVATIONS):
- Job shapes (use these words; ignore Phase 1/2/3 numbers): systems/rough MEP · open-and-close · full close-in · finish.
- Gut / full gut / strip to studs is NOT a fifth shape: map to Heavy cleanout+dumpsters + systems/rough MEP + full close-in. Do not invent whole-house paint, devices, plumbing trim, cabinets, or living flooring unless the job asks finish.
- Closest card row. Card midpoint. Nudge ±2% stacks each click on Formula markup.
- full living for rewire/re-pipe; roof = living÷stories (or explicit roof sf). Unfinished basement include → add 0.5 × one floor (or 0.5 × stated basement sf). Finished / future-living basement → add 1.0 × one floor (or full stated basement sf). Electric-only basement does not bump re-pipe; roof unchanged. Never use full living sf as roof qty on a multi-story. Never HOLD for a single-room LxW on those lines.
- Sized cleanout: pick ONE of Light / Medium / Heavy / Hoarder. Usual dumpsters: Light 1, Medium 2, Heavy 3, Hoarder 4, plus overage on Heavy/Hoarder unless the job says no dumpster / customer hauls.
- Do not emit Haul trash, Haul to dump, Trash removal, Remove old, Kitchen dump, or Demolition labor load lines. Haul and dump is one $400 allowance for one pickup-truck load, only on haul, trash, or dump loads with no kitchen or bath demo flat and no dumpster. A second load is a change. A dumpster line only when a box is coming, and then no Haul and dump line. Never map a cleanout to a retired haul line. A basement gut stays unpriced.
- Systems / rough MEP only (rewire, roof, re-pipe, boiler, panel, dumpster, cleanout — or the job says systems/MEP only / not a gut): stay in cleanout/electrical/roofing/plumbing/heating/permits. Do not invent framing, sheetrock, insulation hang, paint, tile, or cabinets. Bare "rough" or "full home" without those finish asks is still systems-only when the listed trades are MEP.
- Do not stack Whole-house rewire with per-device / finish-electric lines. Do not stack re-pipe with faucet/toilet/fixture installs. Do not stack Content manipulation full hours with a sized cleanout (hours = T&M extra only).
- Package/allowance/living_sf lines do not need room LxW. Never HOLD for room size on those jobs.
- Flooring qty: living sf only for the product that covers living/whole house. Bath/kitchen tile, wet membrane, and shower surround use that room/wet sf — never copy living. Missing room sf → HOLD need bath floor sf (do not invent a default). Prep/level qty matches the floor being prepped (under LVP living → living; under bath tile only → bath sf).
- Finish shape alone does not add Finish plumbing or Finish electric living_sf packages. Those fire only when the job says finish electric or finish plumbing (or fixtures throughout). Flooring-only finish jobs stay on Flooring (+ shoe/transition if asked).
- Soft costs (contingency, supervision/PM, dust barrier, porta-john): only when the job asks. Never invent soft costs on a normal systems or finish job.
- HVAC (furnace, AC, heat pump, duct, mini-split), selective demo, exterior (siding/gutters/fascia/stucco/foundation waterproof), structure (sister joist, LVL, stair rebuild), and insulation variety (blown, spray foam, air seal) are on the card — use only when the job scopes them.
- Never stack a package with its parts.
- Kitchen hang-and-set is one labor package. Tier: box count, else cabinet lf, else small/medium/large (galley is small, island is large), else living sf under 1200 small, 1200–2500 medium, over 2500 large. Any island is large. Extra boxes over 18 add $350 each. Scribe, toe kicks, and end caps stay inside the package. Cabinet crown and light rail is a separate line only when the job names crown, light rail, or cabinet trim, and only with that package. Finish electric and finish plumbing living-sf lines only when the job says finish electric or finish plumbing (or fixtures throughout). A kitchen sink line does not include the faucet — keep Install sink faucet or Replace sink faucet. Do not price counters. Do not invent paint unless the job says paint. The shape name is finish. Do not print premium. Card midpoint, rounded to the cent, is the unit price.
""".strip()


def _system_prompt(
    pricing_instruction: str,
    rate_text: str,
    rate_card: Optional[dict] = None,
    rules_profile: Optional[str] = None,
) -> str:
    pid = merged_profile(rules_profile or str((rate_card or {}).get("profile") or ""))
    rules = RATE_USAGE_RULES_FULL_HOME if pid == "full_home" else RATE_USAGE_RULES
    rate_section = ""
    if rate_text.strip():
        rate_section = (
            "PRICING REFERENCE — RATE CARD (prices only; do not invent extra work):\n"
            f"{rate_text}\n\n"
            f"{rules}\n"
        )
    if shop_materials_included(rate_card):
        policy = (
            "MATERIALS INCLUDED on this shop card. Do not add a material allowance. "
            "Do not add Overhead, Profit, Expense, or Day-rate lines."
        )
    elif str((rate_card or {}).get("profile") or "") == "paint_spackle":
        policy = (
            "LABOR ONLY for painting/spackle. Paint & supplies is a separate materials line "
            "from sku_book. Do not add paint-can cost into $/sf or $/door. Finish fixtures by owner. "
            "Do not add Overhead, Profit, Expense, or Day-rate lines."
        )
    elif str((rate_card or {}).get("profile") or "") == "full_home":
        policy = (
            "FULL HOME / RENOVATIONS. Use exact card item names. "
            "Follow RATE CARD USAGE RULES (FULL HOME) below once: four shapes only "
            "(systems/rough MEP · open-and-close · full close-in · finish); "
            "systems-only allowlist = cleanout/electrical/roofing/plumbing/heating/permits — "
            "do not invent framing, sheetrock, paint, tile, or cabinets from a ban list. "
            "Qty math is in those rules (living/roof/basement). "
            "Finish fixtures by owner unless a line includes them. "
            "Do not add Overhead, Profit, Expense, or Day-rate lines."
        )
    else:
        policy = (
            "LABOR ONLY for installation work. Finish fixtures by owner — do not invent a "
            "second paint allowance. "
            f"{PAINT_IN_LINES} "
            "Do not add Overhead, Profit, Expense, or Day-rate lines."
        )
    return f"""You are a LABOR estimator for The Remediation Tech (Philadelphia).

{policy}

TASK: labor lines for only the work they asked for.

{rate_section}{pricing_instruction}

OUTPUT: a JSON array only (no markdown). Each object: description, quantity, unit, unit_price, total, notes. Prices are plain numbers.
Standalone toilet is the Toilet set line, not a bath plumbing package. Package prices only if they asked for a package or remodel.
"""


def merged_profile(profile: object) -> str:
    """A shop profile id as the one card that prices it. Full home is merged into General,
 like Water, Paint and KBB before it, so "full_home" (and every alias) is "general". "" stays ""."""
    text = str(profile or "").strip()
    if not text:
        return ""
    try:
        import shop_profiles as _sp

        return _sp.normalize_profile(text)
    except Exception:
        return text.lower()


def _estimate_total_cap(
    rate_card: Optional[dict] = None,
    rules_profile: Optional[str] = None,
) -> float:
    """Sanity ceiling by shop profile; Full home supports major whole-house work."""
    del rate_card, rules_profile
    # One card now, so one ceiling: the Full home one, which whole-house work needs.
    return 150000.0


def _line_sum_cents(items: list) -> float:
    """Sum line totals, then half-up to cents once (money.money). Screen Total = line sum."""
    from money import sum_line_totals

    return sum_line_totals(items)


@typed_job
def run_averaged(
    pricing_instruction: str,
    job: str,
    model_name: str,
    n: int,
    rate_text: str = "",
    on_progress: Optional[ProgressFn] = None,
    rate_card: Optional[dict] = None,
    rules_profile: Optional[str] = None,
) -> AverageResult:
    rules_profile = merged_profile(rules_profile) or None   # Full home is General 
    lump = day_lump_items(job)
    if lump:
        if on_progress:
            on_progress(n, n)
        total = _line_sum_cents(lump)
        return AverageResult(items=lump, avg=total, min_total=total, max_total=total, ok=n)

    clean_job = job_for_model(job)
    punch = _paint_punch_items(clean_job, rate_card) if _paint_punch_is_standalone(clean_job) else None
    if punch:
        if on_progress:
            on_progress(n, n)
        total = _line_sum_cents(punch)
        return AverageResult(items=punch, avg=total, min_total=total, max_total=total, ok=n)
    takeoff = _paint_industry_takeoff(clean_job, rate_card)
    if takeoff:
        if on_progress:
            on_progress(n, n)
        total = _line_sum_cents(takeoff)
        return AverageResult(items=takeoff, avg=total, min_total=total, max_total=total, ok=n)
    if rate_card:
        scoped = _profile_scope_hold(clean_job, rate_card)
        pid = str(rate_card.get("profile") or "") or (rules_profile or "")
        if scoped:
            if on_progress:
                on_progress(n, n)
            return AverageResult(items=scoped, avg=0, min_total=0, max_total=0, ok=n)
        if pid != "full_home" and not _is_package_allowance_job(clean_job):
            missing = _missing_template_hold(clean_job, rate_card)
            if missing:
                if on_progress:
                    on_progress(n, n)
                return AverageResult(items=missing, avg=0, min_total=0, max_total=0, ok=n)
    if (
        rate_card
        and str(rate_card.get("profile") or "") != "full_home"
        and (rules_profile or "") != "full_home"
        and not _full_home_cleanout_tier(clean_job, None)
        and not _is_full_home_systems_only(clean_job) and not _is_package_allowance_job(clean_job)
        and _is_kitchen_menu_job(clean_job)
        and "basement" not in clean_job.lower()
    ):
        kitchen = apply_package_rules(clean_job, [], rate_card) or []
        if kitchen:
            if on_progress:
                on_progress(n, n)
            total = _line_sum_cents(kitchen)
            return AverageResult(items=kitchen, avg=total, min_total=total, max_total=total, ok=n)

    system = _system_prompt(pricing_instruction, rate_text, rate_card, rules_profile=rules_profile)
    user = f"Job description:\n{clean_job}\n\nReturn only the JSON array."
    results = []
    last_error = None
    last_raw = None
    for i in range(n):
        try:
            raw = call_model(system, user, model_name)
            last_raw = raw
            items = apply_package_rules(clean_job, clean_and_parse(raw), rate_card)
            items = _drop_summary_rows(items)
            if items:
                total = sum(x["total"] for x in items)
                hold = _is_hold_items(items)
                # no silent $N floor. Under the first service-call hour bills the
                # service call (apply_service_call_minimum); $N stays the calm note.
                if not hold:
                    items = apply_service_call_minimum(clean_job, items, rate_card)
                    total = sum(x["total"] for x in items)
                if 0 < total < _estimate_total_cap(rate_card, rules_profile):
                    results.append({"items": items, "total": total})
                elif hold:
                    results.append({"items": items, "total": 0})
                else:
                    last_error = f"Parsed OK but total ${total} outside allowed range"
            else:
                stripped = (raw or "").strip()
                if stripped in ("[]", ""):
                    last_error = "Model returned no labor lines for that job"
                else:
                    last_error = "Model replied but JSON line-items could not be parsed"
                if raw:
                    _save_last_raw(raw)
        except Exception as exc:
            last_error = str(exc)
        if on_progress:
            on_progress(i + 1, n)
    if not results:
        return AverageResult(last_error=last_error, last_raw=last_raw)
    totals = [row["total"] for row in results]
    if len(totals) >= 6:
        med = statistics.median(totals)
        sorted_t = sorted(totals)
        q1 = sorted_t[len(sorted_t) // 4]
        q3 = sorted_t[(3 * len(sorted_t)) // 4]
        iqr = max(q3 - q1, 50)
        filtered = [total for total in totals if abs(total - med) <= 1.35 * iqr]
        if len(filtered) >= 4:
            totals = filtered
    avg = statistics.mean(totals)
    best = min(results, key=lambda row: abs(row["total"] - avg))
    return AverageResult(
        items=best["items"],
        avg=round(avg),
        min_total=round(min(totals)),
        max_total=round(max(totals)),
        ok=len(results),
        last_error=last_error,
        last_raw=last_raw,
    )


@typed_job
def run_dual_estimate(
    job: str,
    model_name: str,
    n: int,
    rate_card: Optional[dict] = None,
    on_progress: Optional[ProgressFn] = None,
) -> DualEstimate:
    """Run company rate card and Philadelphia market in parallel, then blend."""
    rc = rate_card or load_rate_card()
    day = day_rate(rc)
    rate_text = build_rate_summary(rc, job=job)
    philly = load_philly_market_card(required=False)
    index_text = (
        build_rate_summary(
            philly,
            job=job,
            heading=(
                "PHILADELPHIA MARKET LABOR (current contractor prices). "
                "Not the shop rate card. Not 2021 +33%. Not company +15%."
            ),
        )
        if philly
        else ""
    )
    total_ticks = max(n, 1) * 2
    done = 0
    lock = Lock()

    def tick(_i: int, _t: int) -> None:
        nonlocal done
        if not on_progress:
            return
        with lock:
            done += 1
            on_progress(done, total_ticks)

    with ThreadPoolExecutor(max_workers=2) as pool:
        shop_pid = str((rc or {}).get("profile") or "")
        # Worker threads do not inherit the typed-job scope; each runs in a copy of this context.
        future_formula = pool.submit(
            _contextvars.copy_context().run,
            run_averaged,
            formula_instruction(
                day,
                paint_labor_only=shop_pid == "paint_spackle",
                full_home=shop_pid == "full_home",
            ),
            job,
            model_name,
            n,
            rate_text,
            tick,
            rc,
            shop_pid or None,
        )
        future_index = pool.submit(
            _contextvars.copy_context().run,
            run_averaged,
            index_instruction(full_home=shop_pid == "full_home"),
            job,
            model_name,
            n,
            index_text,
            tick,
            philly,
            shop_pid or None,
        )
        formula = future_formula.result()
        index = future_index.result()

    blended = None
    if formula.avg is not None and index.avg is not None:
        if _is_paint_punch_job(job):
            blended = formula.avg
        else:
            blended = round((formula.avg + index.avg) / 2)
    return DualEstimate(
        formula=formula,
        index=index,
        blended=blended,
        rate_card=rc,
        day_rate=day,
    )


def _is_summary_row(row: dict) -> bool:
    desc = str((row or {}).get("description") or "").strip().lower()
    if not desc:
        return True
    if re.match(r"^totals?\b", desc):
        return True
    # Shape / lump placeholders — not billable lines
    if re.match(
        r"^(full\s+close-?in|open-?and-?close|systems?(?:\s*/\s*|\s+)rough\s*mep|"
        r"finish(?:\s*/\s*|\s+)trim-?out|lump\s*sum|labor\s+only)"
        r"(?:\s*\(.*\))?$",
        desc,
    ):
        return True
    return any(s in desc for s in (
        "expense", "profit", "overhead", "day rate", "net profit",
        "subtotal", "grand total", "tax", "discount",
        "total labor", "labor estimate",
    ))


def _drop_summary_rows(items: Optional[list]) -> Optional[list]:
    if not items:
        return items
    kept = [row for row in items if not _is_summary_row(row)]
    return kept or None


def align_line_items(items: Optional[list], total) -> Optional[list]:
    """Drop summary rows. Do not rescale unit prices onto a rounded sheet total.

 Card midpoint stays. Only Nudge (±2%) moves a priced line. ``total`` is unused.
 """
    del total
    kept = _drop_summary_rows(items)
    if not kept:
        return kept
    return [dict(row) for row in kept]


def pick_mode(dual: DualEstimate, mode: str) -> tuple[list, int, str]:
    mode = (mode or "blended").lower()
    if mode == "formula":
        if not dual.formula.items or dual.formula.avg is None:
            raise RuntimeError(dual.formula.last_error or "Company rate card method failed")
        return align_line_items(dual.formula.items, dual.formula.avg), dual.formula.avg, FILE_LABEL["formula"]
    if mode == "index":
        if not dual.index.items or dual.index.avg is None:
            raise RuntimeError(dual.index.last_error or "Philadelphia market method failed")
        return align_line_items(dual.index.items, dual.index.avg), dual.index.avg, FILE_LABEL["index"]
    if not dual.formula.items or dual.formula.avg is None:
        raise RuntimeError(dual.formula.last_error or "Company rate card method failed")
    # Sheet uses shop prices. Philly / Recommended stay a check on screen.
    return list(dual.formula.items), dual.formula.avg, FILE_LABEL["formula"]


def _wrapped_row_height(text: str, chars_per_line: int = 46, line_pt: float = 14.0) -> float:
    """Tall enough for wrapped description text in column A."""
    if not text:
        return 15.0
    lines = 0
    for paragraph in str(text).splitlines() or [""]:
        chunk = paragraph if paragraph else " "
        lines += max(1, (len(chunk) + chars_per_line - 1) // chars_per_line)
    return max(15.0, lines * line_pt)


def _customer_description(text: str) -> str:
    """Description cell on Estimate/Invoice: no +15% / markup wording."""
    s = str(text or "").strip()
    s = re.sub(
        r"\s*\([^)]*(?:\+15\s*%|markup|×\s*1\.15|x\s*1\.15)[^)]*\)",
        "",
        s,
        flags=re.I,
    )
    s = re.sub(r"\s*(?:\+|×|x)\s*15\s*%", "", s, flags=re.I)
    s = re.sub(r"\s*×\s*1\.15", "", s, flags=re.I)
    s = re.sub(r"\bmarkup\b", "", s, flags=re.I)
    return re.sub(r"\s{2,}", " ", s).strip(" -")


def document_kind(doc_type: str) -> str:
    text = (doc_type or "estimate").strip()
    if text.lower().startswith("inv"):
        return "Invoice"
    return "Estimate"


_ADDR_STATE_CODES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "DC", "FL", "GA",
    "HI", "ID", "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD", "MA",
    "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY",
    "NC", "ND", "OH", "OK", "OR", "PA", "PR", "RI", "SC", "SD", "TN",
    "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY",
}

_ADDR_SUFFIX_MAP = {
    "st": "St", "ave": "Ave", "rd": "Rd", "dr": "Dr", "ln": "Ln",
    "blvd": "Blvd", "ct": "Ct", "way": "Way", "pkwy": "Pkwy",
    "hwy": "Hwy", "cir": "Cir", "pl": "Pl", "ter": "Ter",
}

_ADDR_SUFFIX_RE = re.compile(
    r"\b(" + "|".join(sorted(_ADDR_SUFFIX_MAP, key=len, reverse=True)) + r")\b",
    re.IGNORECASE,
)
_ADDR_DIRECTIONAL_DOT_RE = re.compile(r"\b([NSEWnsew])\.(?=\S)")
_ADDR_DIRECTIONAL_LONE_RE = re.compile(r"(?<![A-Za-z])([nsewNSEW])(?![A-Za-z])")
_ADDR_PHILA_RE = re.compile(r"\bphila\b\.?", re.IGNORECASE)
_ADDR_ZIP_RE = re.compile(r"^\d{5}(-\d{4})?$")


def _display_address_fix_tokens(text: str) -> str:
    text = _ADDR_DIRECTIONAL_DOT_RE.sub(lambda m: f"{m.group(1).upper()}. ", text)
    text = _ADDR_DIRECTIONAL_LONE_RE.sub(lambda m: m.group(1).upper(), text)
    text = _ADDR_SUFFIX_RE.sub(lambda m: _ADDR_SUFFIX_MAP[m.group(1).lower()], text)
    text = _ADDR_PHILA_RE.sub("Philadelphia", text)
    return text


def _display_address_line(line: str) -> str:
    original = line
    try:
        stripped = line.strip()
        if not stripped:
            return line
        fixed = _display_address_fix_tokens(stripped)
        if "," in fixed:
            parts = [p.strip() for p in fixed.split(",")]
            return ", ".join(parts)
        tokens = fixed.split()
        if not tokens:
            return fixed
        zip_code = ""
        if len(tokens) >= 1 and _ADDR_ZIP_RE.match(tokens[-1]):
            zip_code = tokens.pop()
        if not tokens:
            return (zip_code or fixed)
        if tokens[-1].upper() in _ADDR_STATE_CODES:
            state = tokens.pop().upper()
            if tokens:
                city = tokens.pop()
                street = " ".join(tokens)
                rebuilt = f"{street}, {city}, {state}" if street else f"{city}, {state}"
                if zip_code:
                    rebuilt = f"{rebuilt} {zip_code}"
                return rebuilt
            tokens = [state]
        if zip_code:
            tokens.append(zip_code)
        return " ".join(tokens) if tokens else fixed
    except Exception:
        return original


def display_address(text: str) -> str:
    """Light customer-doc formatting: directional spacing/case, suffix
 title-case, Phila → Philadelphia, comma before city/state. Never
 invents a zip. Multi-line safe; unparseable lines pass through as-is.
 """
    if not text:
        return text or ""
    lines = text.split("\n")
    return "\n".join(_display_address_line(line) for line in lines)


def customer_label(customer_name: str = "", customer_address: str = "") -> str:
    name = " ".join((customer_name or "").split()) or "Customer"
    first_line = ""
    if customer_address:
        first_line = " ".join((customer_address.strip().splitlines() or [""])[0].split())
        first_line = display_address(first_line)
    if first_line and first_line.lower() not in name.lower():
        return f"{name} - {first_line}"
    return name


def spreadsheet_filename(doc_type: str, customer_name: str = "", customer_address: str = "") -> str:
    """Estimate - Jane Doe.xlsx / Invoice - Jane Doe - 123 Main St.xlsx"""
    raw = f"{document_kind(doc_type)} - {customer_label(customer_name, customer_address)}"
    cleaned = re.sub(r'[<>:"/\\|?*]+', " ", raw)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")[:120]
    return f"{cleaned}.xlsx"


def unique_sheet_path(folder: Path, filename: str) -> Path:
    path = folder / filename
    if not path.exists():
        return path
    stem = Path(filename).stem
    n = 2
    while True:
        candidate = folder / f"{stem} ({n}).xlsx"
        if not candidate.exists():
            return candidate
        n += 1


def save_spreadsheet(
    data: bytes,
    doc_type: str,
    customer_name: str = "",
    customer_address: str = "",
    folder: Path | None = None,
) -> Path:
    """Write CLI/API sheets under TEST/estimator-api-out. TEST* names → TEST/estimator."""
    dest = folder or OUT_DIR
    if folder is None and _test_paths_word(customer_name):
        from test_paths import sandbox as test_sandbox

        dest = test_sandbox("estimator")
    dest.mkdir(parents=True, exist_ok=True)
    path = unique_sheet_path(dest, spreadsheet_filename(doc_type, customer_name, customer_address))
    path.write_bytes(data)
    return path


def _lab_mode() -> bool:
    """True when ESTIMATOR_LAB is set. Not trial."""
    return os.environ.get("ESTIMATOR_LAB", "").strip().lower() in {"1", "true", "yes"}


def _trial_mode() -> bool:
    """True when ESTIMATOR_TRIAL (or the deprecated ESTIMATOR_STAGING) is set."""
    for name in ("ESTIMATOR_TRIAL", "ESTIMATOR_STAGING"):
        if os.environ.get(name, "").strip().lower() in {"1", "true", "yes"}:
            return True
    return False


def _trial_letterhead_path() -> Path:
    """Trial cwd static only — never required outside trial."""
    static = BASE_DIR / "static"
    for name in (
        "2026-09-20_letterhead-trial-print.png",
        "2026-09-20_letterhead-staging.png",
    ):
        path = static / name
        if path.is_file():
            return path
    return static / "2026-09-20_letterhead-trial-print.png"


# Callers may still pass a line. Blank means estimate_terms fills them:
# valid until is the quote date plus QUOTE_VALID_DAYS, and a new estimate
# prints the one-third deposit sentence. A saved line wins over both.
QUOTE_VALID_UNTIL = ""
QUOTE_PAYMENT_TERMS = ""


def _title_who(customer_name: str = "", customer_address: str = "") -> str:
    """Same dash as the Estimate title. Filenames keep customer_label hyphens."""
    return customer_label(customer_name, customer_address).replace(" - ", " — ")


def _quote_meta_line(label: str, value: str) -> str:
    shown = " ".join(str(value or "").split()) or "(not set)"
    return f"{label}: {shown}"


def create_spreadsheet(
    customer_name,
    customer_address,
    job_description,
    line_items,
    total,
    doc_type: str = "ESTIMATE",
    customer_phone: str = "",
    customer_email: str = "",
    rate_card: Optional[dict] = None,
    document_title: str = "",
    customer_notes: str = "",
    *,
    include_job_on_sheet: bool = False,
    quote_number: str = "",
    valid_until: str = "",
    payment_terms: str = "",
    change_order_original: Optional[float] = None,
    change_order_new: Optional[float] = None,
    materials_note: Optional[str] = None,
) -> bytes:
    """Build Estimate/Invoice workbook.

 ``job_description`` stays for exclusions / model helpers. Customer PDF/xlsx
 omits the Job paragraph unless ``include_job_on_sheet``.
 ``customer_notes`` prints in the Notes block under the labor total.
 """
    if Workbook is None:
        raise RuntimeError("pip install openpyxl")
    kind = document_kind(doc_type)
    # Customer sheet shows the words Ed typed. job_for_model rewrites that
    # text for the engine (gut, reader prep) and must not replace the scope.
    scope_for_sheet = str(job_description or "").strip()
    job_description = job_for_model(job_description or "")
    customer_notes = str(customer_notes or "").strip()
    raw_items = list(line_items or [])
    kept = _drop_summary_rows(raw_items) or []
    import rule_table as _rt

    kept = _rt.apply_min_qty(kept, str((rate_card or {}).get("profile") or "general"))
    work = round(sum(float(r.get("total") or 0) for r in kept), 2)
    line_items = align_line_items(kept, work) or kept
    line_items = sort_board_items(line_items, rate_card)
    total = work
    sheet_on = datetime.now()
    sheet_total = round(
        sum(float((it or {}).get("total") or 0) for it in (line_items or [])),
        2,
    )
    is_invoice = str(doc_type or "").strip().upper().startswith("INV")
    if not is_invoice:
        filled = _estimate_terms.resolve_printed_terms(
            sheet_total,
            line_items,
            valid_until=valid_until,
            payment_terms=payment_terms,
            quote_on=sheet_on.date(),
        )
        valid_until = filled["valid_until"]
        payment_terms = filled["payment_terms"]
    wb = Workbook()
    ws = wb.active
    ws.title = kind[:31]
    ws.page_setup.paperSize = ws.PAPERSIZE_LETTER
    ws.page_setup.orientation = "portrait"
    ws.page_setup.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.print_options.horizontalCentered = True
    ws.page_margins.left = 0.5
    ws.page_margins.right = 0.5
    ws.page_margins.top = 0.5
    ws.page_margins.bottom = 0.5
    ws.column_dimensions["A"].width = 48
    ws.column_dimensions["B"].width = 12
    ws.column_dimensions["C"].width = 14
    ws.column_dimensions["D"].width = 11
    ws.column_dimensions["E"].width = 13
    thin = Border(bottom=Side(style="thin", color="AAAAAA"))
    header_font = Font(name="Calibri", size=16, bold=True, color="006699")
    sub_font = Font(name="Calibri", size=9, color="555555")
    bold = Font(name="Calibri", size=11, bold=True)
    normal = Font(name="Calibri", size=10)
    total_font = Font(name="Calibri", size=12, bold=True)

    lab = _lab_mode()
    trial = _trial_mode()
    if lab:
        ws.merge_cells("A1:E1")
        ws["A1"] = "ESTIMATOR TAKEOFF (LAB)"
        ws["A1"].font = Font(name="Calibri", size=16, bold=True, color="2A2A2A")
        ws["A1"].alignment = Alignment(horizontal="center")
        ws.merge_cells("A2:E2")
        ws["A2"] = "Lab playground — not a customer quote"
        ws["A2"].font = sub_font
        ws["A2"].alignment = Alignment(horizontal="center")
        ws.merge_cells("A3:E3")
        ws["A3"] = ""
        who = _title_who(customer_name, customer_address)
        title = str(document_title or "").strip()
        if not title:
            title = f"{kind} — {who}" if who else kind
        ws["A6"] = title
        ws["A6"].font = Font(name="Calibri", size=13, bold=True, color="2A2A2A")
        ws["E6"] = sheet_on.strftime("%m/%d/%Y")
        ws["E6"].font = normal
        ws["E6"].alignment = Alignment(horizontal="right")
        ws["A8"] = "Customer:"
        ws["A8"].font = bold
        ws["A9"] = customer_name or ""
        ws["A9"].font = normal
        row = 10
    elif trial:
        letterhead = _trial_letterhead_path()
        if letterhead.is_file() and XLImage is not None:
            ws.merge_cells("A1:E4")
            img = XLImage(str(letterhead))
            img.width = 640
            img.height = 128
            ws.add_image(img, "A1")
            ws.row_dimensions[1].height = 20
            ws.row_dimensions[2].height = 20
            ws.row_dimensions[3].height = 20
            ws.row_dimensions[4].height = 36
        else:
            ws.merge_cells("A1:E1")
            ws["A1"] = "ESTIMATOR TAKEOFF"
            ws["A1"].font = Font(name="Calibri", size=16, bold=True, color="C4A35A")
            ws["A1"].alignment = Alignment(horizontal="center")
            ws.merge_cells("A2:E2")
            ws["A2"] = "Trial version"
            ws["A2"].font = sub_font
            ws["A2"].alignment = Alignment(horizontal="center")
            ws.merge_cells("A3:E3")
            ws["A3"] = ""
        who = _title_who(customer_name, customer_address)
        ws["A6"] = f"{kind} — {who}" if who else kind
        ws["A6"].font = Font(name="Calibri", size=13, bold=True, color="C4A35A")
        ws["E6"] = sheet_on.strftime("%m/%d/%Y")
        ws["E6"].font = normal
        ws["E6"].alignment = Alignment(horizontal="right")
        ws["A8"] = "Customer:"
        ws["A8"].font = bold
        ws["A9"] = customer_name or ""
        ws["A9"].font = normal
        row = 10
    else:
        ws.merge_cells("A1:E1")
        ws["A1"] = "THE REMEDIATION TECH"
        ws["A1"].font = header_font
        ws["A1"].alignment = Alignment(horizontal="center")
        ws.merge_cells("A2:E2")
        ws["A2"] = "Licensed & Insured  |  License # SAMPLE-000000  |  (555) 010-0100"
        ws["A2"].font = sub_font
        ws["A2"].alignment = Alignment(horizontal="center")
        ws.merge_cells("A3:E3")
        ws["A3"] = "123 Example St, Sampleville, PA 19000"
        ws["A3"].font = sub_font
        ws["A3"].alignment = Alignment(horizontal="center")
        who = _title_who(customer_name, customer_address)
        title = str(document_title or "").strip()
        if not title:
            title = f"{kind} — {who}" if who else kind
        ws["A5"] = title
        ws["A5"].font = Font(name="Calibri", size=13, bold=True, color="006699")
        ws["E5"] = sheet_on.strftime("%m/%d/%Y")
        ws["E5"].font = normal
        ws["E5"].alignment = Alignment(horizontal="right")
        ws["A7"] = "Customer:"
        ws["A7"].font = bold
        ws["A8"] = customer_name or ""
        ws["A8"].font = normal
        row = 9
    if customer_phone:
        ws[f"A{row}"] = str(customer_phone).strip()
        ws[f"A{row}"].font = normal
        row += 1
    if customer_email:
        ws[f"A{row}"] = str(customer_email).strip()
        ws[f"A{row}"].font = normal
        row += 1
    if customer_address:
        for line in display_address(customer_address.strip()).split("\n"):
            ws[f"A{row}"] = line.strip()
            ws[f"A{row}"].font = normal
            row += 1
    row += 1
    if not is_invoice:
        for meta in (
            _quote_meta_line("Quote number", quote_number),
            _quote_meta_line("Valid until", valid_until or QUOTE_VALID_UNTIL),
            _quote_meta_line("Deposit / payment terms", payment_terms or QUOTE_PAYMENT_TERMS),
        ):
            ws[f"A{row}"] = meta
            ws[f"A{row}"].font = normal
            row += 1
        if scope_for_sheet:
            ws[f"A{row}"] = "Scope:"
            ws[f"A{row}"].font = bold
            row += 1
            scope_text = scope_for_sheet
            ws.merge_cells(f"A{row}:E{row}")
            ws[f"A{row}"] = scope_text
            ws[f"A{row}"].font = normal
            ws[f"A{row}"].alignment = Alignment(wrap_text=True, vertical="top")
            ws.row_dimensions[row].height = _wrapped_row_height(scope_text, chars_per_line=80)
            row += 1
        row += 1
    # The old "Job:" label stays opt-in. Scope above is the customer-facing text.
    if include_job_on_sheet and job_description:
        ws[f"A{row}"] = "Job:"
        ws[f"A{row}"].font = bold
        row += 1
        ws.merge_cells(f"A{row}:E{row}")
        ws[f"A{row}"] = job_description.strip()
        ws[f"A{row}"].font = normal
        ws[f"A{row}"].alignment = Alignment(wrap_text=True, vertical="top")
        ws.row_dimensions[row].height = _wrapped_row_height(job_description.strip(), chars_per_line=80)
        row += 1
    row += 1
    main_items = list(line_items or [])
    main_total = round(sum(float((it or {}).get("total") or 0) for it in main_items), 2)

    if change_order_original is not None or change_order_new is not None:
        ws.cell(row=row, column=1, value="Added lines").font = bold
        row += 1
    for col, heading in enumerate(["Description", "Quantity", "Unit Price", "Total"], 1):
        cell = ws.cell(row=row, column=col, value=heading)
        cell.font = bold
        cell.border = thin
    for item in main_items:
        row += 2
        desc = _customer_description(item.get("description", "") or "")
        min_flag = item.get("min_qty_applied") or item.get("min_qty")
        qty = item.get("quantity")
        if min_flag:
            try:
                billed = float(min_flag)
                measured = float(qty or 0)
                unit = str(item.get("unit") or "sq ft").strip() or "sq ft"
                unit_key = unit.lower().replace(".", "")
                unit_label = (
                    "sf"
                    if unit_key in {"sq ft", "sqft", "sf", "square feet", "square foot"}
                    else unit
                )

                def _qty_label(number: float) -> str:
                    return str(int(number)) if abs(number - round(number)) < 0.001 else f"{number:g}"

                desc = (
                    f"{desc} ({_qty_label(measured)} {unit_label} measured, "
                    f"{_qty_label(billed)} {unit_label} min)"
                )
                qty = int(billed) if abs(billed - round(billed)) < 0.001 else billed
            except (TypeError, ValueError):
                pass
        desc_cell = ws.cell(row=row, column=1, value=desc)
        desc_cell.font = normal
        desc_cell.alignment = Alignment(wrap_text=True, vertical="top")
        ws.row_dimensions[row].height = _wrapped_row_height(desc)
        if qty not in (None, ""):
            cell = ws.cell(row=row, column=2, value=qty)
            cell.font = normal
            cell.alignment = Alignment(horizontal="center", vertical="top")
        up = item.get("unit_price")
        if up:
            cell = ws.cell(row=row, column=3, value=up)
            cell.number_format = '"$"#,##0.00'
            cell.font = normal
            cell.alignment = Alignment(vertical="top")
        ext = item.get("total", 0)
        cell = ws.cell(row=row, column=4, value=ext)
        cell.number_format = '"$"#,##0.00'
        cell.font = normal
        cell.alignment = Alignment(horizontal="right", vertical="top")
    row += 2
    ws.cell(row=row, column=3, value="Total").font = total_font
    ws.cell(row=row, column=3).alignment = Alignment(horizontal="right")
    cell = ws.cell(row=row, column=4, value=main_total)
    cell.font = total_font
    cell.number_format = '"$"#,##0.00'
    cell.alignment = Alignment(horizontal="right")
    if change_order_original is not None or change_order_new is not None:
        row += 2
        if not main_items:
            ws.cell(row=row, column=1, value="No new lines on this change order.").font = normal
            row += 1
        ws.cell(row=row, column=3, value="Original total").font = total_font
        if change_order_original is not None:
            orig_cell = ws.cell(row=row, column=4, value=round(float(change_order_original), 2))
            orig_cell.font = total_font
            orig_cell.number_format = '"$"#,##0.00'
        row += 1
        ws.cell(row=row, column=3, value="New total").font = total_font
        new_value = change_order_new if change_order_new is not None else main_total
        new_cell = ws.cell(row=row, column=4, value=round(float(new_value or 0), 2))
        new_cell.font = total_font
        new_cell.number_format = '"$"#,##0.00'

    if materials_note is None:
        materials_policy = shop_materials_footer(
            rate_card if rate_card is not None else load_rate_card(required=False)
        )
    else:
        materials_policy = str(materials_note).strip()
    row += 3
    ws[f"A{row}"] = "Materials"
    ws[f"A{row}"].font = bold
    row += 1
    ws.merge_cells(f"A{row}:E{row+2}")
    ws[f"A{row}"] = materials_policy
    ws[f"A{row}"].font = normal
    ws[f"A{row}"].alignment = Alignment(wrap_text=True, vertical="top")
    ws.row_dimensions[row].height = 48
    row += 4
    exclusions = _spreadsheet_exclusions(job_description, kept, rate_card)
    if exclusions:
        ws[f"A{row}"] = "Exclusions"
        ws[f"A{row}"].font = bold
        row += 1
        for line in exclusions:
            ws.merge_cells(f"A{row}:E{row}")
            ws[f"A{row}"] = line
            ws[f"A{row}"].font = normal
            row += 1
        row += 1
    sheet_notes = []
    if customer_notes:
        sheet_notes.append(customer_notes)
    sheet_notes.extend(
        note
        for note in (
            baseboard_sheet_note(job_description),
            casing_sheet_note(job_description),
            trim_paint_sheet_note(job_description, rate_card, items=kept),
            access_hole_sheet_note(job_description),
        )
        if note
    )
    if sheet_notes:
        ws[f"A{row}"] = "Notes"
        ws[f"A{row}"].font = bold
        row += 1
        for note in sheet_notes:
            ws.merge_cells(f"A{row}:E{row}")
            ws[f"A{row}"] = note
            ws[f"A{row}"].font = normal
            ws[f"A{row}"].alignment = Alignment(wrap_text=True, vertical="top")
            ws.row_dimensions[row].height = _wrapped_row_height(str(note), chars_per_line=80)
            row += 1
        row += 1
    # Line-item notes omitted on customer Estimate/Invoice 
    _fee = INVOICE_CARD_FEE_FOOTER if str(doc_type or "").strip().upper() == "INVOICE" else CARD_FEE_FOOTER
    ws.merge_cells(f"A{row}:E{row}")
    ws[f"A{row}"] = _fee
    ws[f"A{row}"].font = normal
    ws[f"A{row}"].alignment = Alignment(wrap_text=True, vertical="top")
    ws.row_dimensions[row].height = _wrapped_row_height(_fee, chars_per_line=80)
    row += 2
    ws[f"A{row}"] = "Thank you,"
    ws[f"A{row}"].font = normal
    row += 1
    if lab:
        ws[f"A{row}"] = "Estimator Takeoff (LAB)"
    elif trial:
        ws[f"A{row}"] = "Estimator Takeoff"
    else:
        ws[f"A{row}"] = "Edward McCluskey"
    ws[f"A{row}"].font = bold
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


# card-fee footer on every new customer ESTIMATE (not invoices).
CARD_FEE_FOOTER = (
    "Prices shown are for check or bank transfer. Credit card payments include a "
    "processing fee of up to 3%. No fee on debit cards."
)
# invoices get their own wording (never both).
INVOICE_CARD_FEE_FOOTER = (
    "Amount due is for check or bank transfer. Credit card payments include a "
    "processing fee of up to 3%. No fee on debit cards."
)


def apply_document_title(xlsx_bytes: bytes, title: str) -> bytes:
    """Set the customer-facing title cell (A5 live / A6 lab) without other edits."""
    text = str(title or "").strip()
    if not text or not xlsx_bytes:
        return xlsx_bytes
    from io import BytesIO as _BytesIO

    from openpyxl import load_workbook as _load_wb

    wb = _load_wb(_BytesIO(xlsx_bytes))
    ws = None
    for name in wb.sheetnames:
        low = name.casefold()
        if low == "close" or "takeoff" in low or "shop" in low:
            continue
        ws = wb[name]
        break
    if ws is None:
        return xlsx_bytes
    # Prefer existing title row if marked Estimate/Invoice; else A5 (live) / A6 (lab).
    cell = ws["A5"]
    a5 = str(ws["A5"].value or "")
    a6 = str(ws["A6"].value or "")
    if a6.casefold().startswith("estimate") or a6.casefold().startswith("invoice"):
        cell = ws["A6"]
    elif a5.casefold().startswith("estimate") or a5.casefold().startswith("invoice"):
        cell = ws["A5"]
    elif _lab_mode():
        cell = ws["A6"]
    cell.value = text
    quote_match = re.search(r"\bQ-\d{2}-\d+(?:-R\d+)?\b", text)
    if quote_match:
        quote_line = f"Quote number: {quote_match.group(0)}"
        for meta_row in ws.iter_rows(max_row=min(ws.max_row or 1, 40), max_col=2):
            for meta_cell in meta_row:
                if str(meta_cell.value or "").startswith("Quote number:"):
                    meta_cell.value = quote_line
    buf = _BytesIO()
    wb.save(buf)
    return buf.getvalue()
