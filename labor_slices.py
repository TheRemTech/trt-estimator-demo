"""Labor Qwen slices. Sequential, same GGUF. Not takeoff."""

from __future__ import annotations

import re
from typing import Callable, Optional

import job_counts as _jc
import pricing_engine as pe
import rule_table as rt
import trade_synonyms as _trade_synonyms

ProgressFn = Callable[[int, int], None]


def _cents_total(items: list) -> float:
    """Sum line totals, then half-up to cents once."""
    from money import sum_line_totals

    return sum_line_totals(items)

SLICE_ELECTRIC = "labor.electric"
SLICE_PLUMBING = "labor.plumbing"
SLICE_HVAC = "labor.hvac"
SLICE_FINISH = "labor.finish"
SLICE_HAUL = "labor.haul"
SLICE_FULL = "labor.full"
SLICE_REMAINDER = "labor.remainder"

_SLICE_RULES = {
    SLICE_ELECTRIC: (
        "THIS CALL = labor.electric ONLY. Rough electric / rewire / panel / NM / boxes / "
        "electric permits. Do NOT include devices, switches, outlets, covers, wafers, "
        "ceiling fans, toilets, faucets, dumpsters, haul, HVAC, plumbing, paint, doors, "
        "windows, or framing. Do not stack rewire with per-device finish lines."
    ),
    SLICE_PLUMBING: (
        "THIS CALL = labor.plumbing ONLY. Rough plumbing / re-pipe / PEX / rough-in. "
        "Do NOT include toilets, faucets, fixtures, trim-out, electric, HVAC, dumpsters, haul, "
        "paint, or framing. Do not stack re-pipe with fixture installs."
    ),
    SLICE_HVAC: (
        "THIS CALL = labor.hvac ONLY. Boiler / furnace / water heater / HVAC equipment labor. "
        "ONE water-heater or boiler line if that is the job. Do NOT include ceiling fans, "
        "registers, thermostats, windows, doors, trash, toilets, paint, rewire, or re-pipe."
    ),
    SLICE_FINISH: (
        "THIS CALL = labor.finish ONLY. Toilets, faucets, devices, covers, trim-out, doors, "
        "windows, ceiling fans, dishwasher, disposal, hardware, finish paint if asked. "
        "Do NOT include water heater, boiler, whole-house rewire, NM coils, re-pipe, PEX, "
        "panel, dumpsters, trash removal, or haul."
    ),
    SLICE_HAUL: (
        "THIS CALL = labor.haul ONLY. Do not emit Trash removal, Haul trash, Haul to dump, "
        "Remove old, Kitchen dump, or Demolition labor. "
        "Haul and dump is one $400 allowance for one pickup-truck load, only when the job "
        "is haul, trash, or dump loads with no kitchen or bath demo flat and no dumpster. "
        "A second load is a change, not another line. "
        "If a dumpster box is coming, return one Dumpster line and no Haul and dump line. "
        "Sink and/or counter removal without cabinets is Kitchen demo — sink and countertop "
        "($300), which includes the pickup haul. Do not stack it with another kitchen demo flat. "
        "A basement gut stays unpriced. "
        "If the job names a sized cleanout, pick ONE Light/Medium/Heavy/Hoarder and dumpsters "
        "as the card says. Do NOT include rewire, re-pipe, devices, toilets, or paint."
    ),
    SLICE_FULL: (
        "THIS CALL = labor.full (fallback — whole job). Still: do not stack rewire with devices, "
        "do not stack re-pipe with toilets/faucets, do not stack sized cleanout with haul-trash lines."
    ),
    SLICE_REMAINDER: (
        "THIS CALL = labor.remainder ONLY. Exterior envelope / masonry / roof silver-coat / "
        "decks / close-in rock+batts / soft-cost lines that are NOT electric, plumbing, HVAC "
        "equipment, finish trim-out (doors/windows/devices/paint), or haul/cleanout. "
        "Use EXACT Full home card item names. Labor only; unit by owner when the card says so. "
        "Do NOT invent interior prehung doors, LVP, cabinets, toilets, faucets, rewire, or re-pipe. "
        "Prefer envelope lines finish cannot keep (siding, gutters, fascia/soffit, stucco, "
        "foundation waterproof, repoint brick, silver roof). "
        "CRITICAL: Replace fascia / soffit is its OWN card line whenever the job names fascia "
        "or soffit — never fold fascia/soffit into gutters/downspouts. Emit both lines."
    ),
}

# Drop a row from a slice if its description matches another trade.
_SLICE_ALLOW = {
    SLICE_ELECTRIC: re.compile(
        r"rewire|re-?wire|panel|200\s*a|nm-?b|romex|service (?:upgrade|entrance)|"
        r"rough electric|meter|peco|permit",
        re.I,
    ),
    SLICE_PLUMBING: re.compile(
        r"re-?pipe|repipe|pex|rough plumb|copper|stack|main (?:line|water)|shut-?off",
        re.I,
    ),
    SLICE_HVAC: re.compile(
        r"water\s*heater|\bwh\b|boiler|furnace|hvac|heat\s*pump|air\s*handler|humidifier",
        re.I,
    ),
    SLICE_FINISH: re.compile(
        r"toilet|faucet|vanity|disposal|dishwasher|door|window|fan|outlet|switch|"
        r"device|cover|trim|paint|prime|hardware|fixture|register|thermostat|"
        r"light(?! water)|can light|recess",
        re.I,
    ),
    SLICE_HAUL: re.compile(
        r"trash|haul|dumpster|cleanout|dump\b|debris",
        re.I,
    ),
    SLICE_REMAINDER: re.compile(
        r"siding|gutter|downspout|fascia|soffit|stucco|waterproof|dampproof|"
        r"repoint|masonry|\bbrick\b|foundation|"
        r"\bdeck\b|railing|\bfence\b|"
        r"silver|aluminum coat|roof coat|"
        r"sheetrock|drywall|spackle|batt|insulat|"
        r"dust barrier|porta-?john|porta john|soft cost",
        re.I,
    ),
}
_SLICE_DENY = {
    SLICE_HVAC: re.compile(
        r"ceiling fan|window|door|trash|toilet|paint|dishwasher|disposal",
        re.I,
    ),
    SLICE_FINISH: re.compile(
        r"water\s*heater|boiler|furnace|rewire|re-?pipe|pex coil|panel upgrade|"
        r"dumpster|trash removal|haul trash|haul to dump|cleanout|"
        r"siding|gutter|fascia|soffit|stucco|waterproof|dampproof|repoint|masonry",
        re.I,
    ),
    SLICE_HAUL: re.compile(
        r"rewire|toilet|paint|water heater|door|window|fan",
        re.I,
    ),
    SLICE_REMAINDER: re.compile(
        r"rewire|re-?wire|re-?pipe|repipe|panel upgrade|200\s*a|"
        r"water\s*heater|boiler|furnace|"
        r"toilet|faucet|vanity|finish electric|finish plumbing|"
        r"prehung interior|interior door|paint interior|paint ceiling|"
        r"dumpster|cleanout|trash removal|haul trash|"
        r"\blvp\b|luxury vinyl|cabinet|"
        r"entry door|storm door|replacement window",
        re.I,
    ),
}


# Job × card keyword checklist — drives remainder (no priced Qwen itemize pass).
_SCOPE_CHECKS: list[tuple[str, re.Pattern[str]]] = [
    ("envelope_siding", re.compile(r"\bsiding\b", re.I)),
    ("envelope_gutters", re.compile(r"\bgutters?\b|\bdownspouts?\b", re.I)),
    ("envelope_fascia", re.compile(r"\bfascia\b|\bsoffit\b", re.I)),
    ("envelope_stucco", re.compile(r"\bstucco\b", re.I)),
    ("envelope_foundation", re.compile(r"waterproof|dampproof", re.I)),
    ("envelope_masonry", re.compile(r"\brepoint\b|\bmasonry\b|\bbrick\b", re.I)),
    ("envelope_deck", re.compile(r"\bdeck\b|\bfence\b", re.I)),
    ("roof_silver", re.compile(r"\bsilver\b|aluminum\s+coat|roof\s+coat", re.I)),
    ("closein_rock", re.compile(r"sheetrock|drywall|spackle|full\s+close-?in", re.I)),
    ("closein_batt", re.compile(r"\bbatts?\b|\binsulat", re.I)),
    ("soft_dust", re.compile(r"dust\s+barrier|containment", re.I)),
    ("soft_porta", re.compile(r"porta-?john|porta\s+john", re.I)),
]

_REMAINDER_SCOPE_IDS = {
    "envelope_siding",
    "envelope_gutters",
    "envelope_fascia",
    "envelope_stucco",
    "envelope_foundation",
    "envelope_masonry",
    "envelope_deck",
    "roof_silver",
    "closein_rock",
    "closein_batt",
    "soft_dust",
    "soft_porta",
}


def itemize_scopes(job: str) -> list[str]:
    """Python checklist of scopes named in the job (not a priced estimate)."""
    import scope_flags as _sf

    text = job or ""
    # Only the positive ask — ignore clause-scoped "Not in scope" / "do not invent" bans.
    text_pos = _sf.strip_not_in_scope_clauses(text)
    hit: list[str] = []
    for sid, pat in _SCOPE_CHECKS:
        if not pat.search(text_pos):
            continue
        token = sid.split("_", 1)[-1]
        if re.search(rf"\b(?:no|without|not)\s+{re.escape(token)}\b", text_pos, re.I):
            continue
        hit.append(sid)
    return hit


def needs_remainder_slice(job: str) -> bool:
    return any(s in _REMAINDER_SCOPE_IDS for s in itemize_scopes(job))


def _denied(text: str, term: str) -> bool:
    return bool(re.search(rf"\b(?:no|without|not)\s+{term}\b", text, re.I))


def choose_slices(job: str) -> list[str]:
    """Which labor slices to run. systems-only → electric+plumbing, never finish."""
    text = job or ""
    systems = pe._is_full_home_systems_only(text)
    names: list[str] = []

    electric = systems or bool(
        re.search(
            r"\brewire\b|\bre-?wire\b|\bpanel\s*upgrade\b|\b200\s*a\b|\b200a\b|"
            r"\brough\s+electric|\bservice\s*(?:upgrade|entrance)|\bnm-?b\b|\bromex\b",
            text,
            re.I,
        )
    )
    plumbing = systems or pe.job_asks_for_repipe(text) or bool(
        re.search(r"\brough\s+plumb", text, re.I)
    )
    hvac = bool(
        re.search(
            r"\bhvac\b|\bboiler\b|\bfurnace\b|\bwater\s*heater\b|\bheat\s*pump\b|"
            r"\bair\s*handler\b",
            text,
            re.I,
        )
    )
    finish = (not systems) and bool(
        re.search(
            r"\btrim[\s-]?out\b|\bfinish(?:ing)?\s+(?:electric|electrical|plumb|paint|trim)\b|"
            r"\bdevices?\b|\boutlets?\b|\bswitches?\b|\btoilets?\b|\bfaucets?\b|"
            r"\bfixtures?\b|\bregisters?\b|\bthermostat\b|\bhardware\b|\bpunch\s*list\b|"
            r"\bpaint\b|\bdoors?\b|\bwindows?\b|\bceiling fans?\b|\bdishwasher\b|"
            r"\b(garbage\s+)?disposal\b",
            text,
            re.I,
        )
    )
    haul = False
    for hit_re, deny_re in (
        (r"\bdumpster\b", r"\b(?:no|without|not)\s+dumpster\b"),
        (r"\bcleanout\b", r"\b(?:no|without|not)\s+cleanout\b"),
        (r"\bhaul\b", r"\b(?:no|without|not)\s+haul\b"),
        (r"\btrash\s+removal\b", r"\b(?:no|without|not)\s+trash\b"),
        (r"\btrash\b", r"\b(?:no|without|not)\s+trash\b"),
    ):
        if re.search(hit_re, text, re.I) and not re.search(deny_re, text, re.I):
            haul = True
            break

    if electric:
        names.append(SLICE_ELECTRIC)
    if plumbing:
        names.append(SLICE_PLUMBING)
    if hvac:
        names.append(SLICE_HVAC)
    if finish:
        names.append(SLICE_FINISH)
    if haul:
        names.append(SLICE_HAUL)
    if needs_remainder_slice(text):
        names.append(SLICE_REMAINDER)
    if not names:
        names.append(SLICE_FULL)
    # At most 2 slices; systems-only → single full slice 
    if systems:
        return [SLICE_FULL]
    if len(names) > 2:
        if SLICE_REMAINDER in names:
            others = [n for n in names if n != SLICE_REMAINDER]
            names = (others[:1] or [SLICE_FULL]) + [SLICE_REMAINDER]
        else:
            names = names[:2]
    return names


def _norm_desc(text: str) -> str:
    t = (text or "").lower()
    t = t.replace("gallon", "gal")
    t = re.sub(r"\b(replace|change|install|new|labor)\b", " ", t)
    t = re.sub(r"[^a-z0-9]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def filter_slice_rows(slice_name: str, rows: list) -> list:
    """Keep only lines that belong to this slice. HVAC cannot keep fans/windows/trash."""
    if slice_name == SLICE_FULL or not rows:
        return list(rows or [])
    allow = _SLICE_ALLOW.get(slice_name)
    deny = _SLICE_DENY.get(slice_name)
    kept = []
    for row in rows:
        desc = str((row or {}).get("description") or "")
        if deny and deny.search(desc):
            continue
        if allow and not allow.search(desc):
            continue
        kept.append(row)
    return kept


def merge_first_wins(ordered: list[tuple[str, list]]) -> list:
    """Earlier slice keeps the line. Finish cannot duplicate HVAC's water heater."""
    seen: set[str] = set()
    out: list = []
    for _name, rows in ordered:
        for row in rows or []:
            key = _norm_desc(str((row or {}).get("description") or ""))
            if not key:
                continue
            if key in seen:
                continue
            seen.add(key)
            out.append(row)
    return out


def _pin_trash_removal(job: str, items: list, rate_card: Optional[dict]) -> list:
    """Retired haul and trash lines are dropped. Nothing is pinned back on."""
    del job, rate_card
    return [
        row
        for row in (items or [])
        if not re.search(
            r"\btrash removal\b|\bhaul trash\b|\bhaul to dump\b|\bremove old\b|"
            r"\bdemolition labor\b|\bkitchen dump\b",
            str((row or {}).get("description") or "").lower(),
        )
    ]


def _python_short_circuit(
    job: str,
    n: int,
    rate_card: Optional[dict],
    rules_profile: Optional[str],
    on_progress: Optional[ProgressFn],
) -> Optional[pe.AverageResult]:
    rules_profile = pe.merged_profile(rules_profile) or None   # Full home is General 
    lump = pe.day_lump_items(job)
    if lump:
        if on_progress:
            on_progress(n, n)
        total = _cents_total(lump)
        return pe.AverageResult(items=lump, avg=total, min_total=total, max_total=total, ok=n)
    punch = pe._paint_punch_items(job, rate_card) if pe._paint_punch_is_standalone(job) else None
    if punch:
        if on_progress:
            on_progress(n, n)
        total = _cents_total(punch)
        return pe.AverageResult(items=punch, avg=total, min_total=total, max_total=total, ok=n)
    if pe._is_demo_only_job(job):
        demo = pe.apply_package_rules(job, [], rate_card) or pe.dump_fee_items(job) or []
        if on_progress:
            on_progress(n, n)
        total = _cents_total(demo)
        return pe.AverageResult(items=demo, avg=total, min_total=total, max_total=total, ok=n)
    if pe._is_paint_touch_job(job) and pe._paint_is_standalone(job):
        touch = pe._paint_touch_items(job, rate_card) or []
        if on_progress:
            on_progress(n, n)
        total = _cents_total(touch)
        return pe.AverageResult(items=touch, avg=total, min_total=total, max_total=total, ok=n)
    takeoff = pe._paint_industry_takeoff(job, rate_card)
    if takeoff:
        if on_progress:
            on_progress(n, n)
        total = _cents_total(takeoff)
        return pe.AverageResult(items=takeoff, avg=total, min_total=total, max_total=total, ok=n)
    if rate_card:
        scoped = pe._profile_scope_hold(job, rate_card)
        pid = str(rate_card.get("profile") or "") or (rules_profile or "")
        if scoped:
            if on_progress:
                on_progress(n, n)
            return pe.AverageResult(items=[], avg=0, min_total=0, max_total=0, ok=n)
        if pid != "full_home" and not pe._is_package_allowance_job(job):
            missing = pe._missing_template_hold(job, rate_card)
            if missing:
                if on_progress:
                    on_progress(n, n)
                return pe.AverageResult(items=[], avg=0, min_total=0, max_total=0, ok=n)
    if (
        rate_card
        and str(rate_card.get("profile") or "") != "full_home"
        and (rules_profile or "") != "full_home"
        and not pe._full_home_cleanout_tier(job, None)
        and not pe._is_full_home_systems_only(job)
        and not pe._is_package_allowance_job(job)
        and pe._is_kitchen_menu_job(job)
        and "basement" not in job.lower()
    ):
        # Kitchen menu invent is retired. Named tasks only.
        kitchen = pe.apply_package_rules(job, [], rate_card) or []
        if kitchen:
            if on_progress:
                on_progress(n, n)
            total = _cents_total(kitchen)
            return pe.AverageResult(items=kitchen, avg=total, min_total=total, max_total=total, ok=n)
    pid = str((rate_card or {}).get("profile") or "") or (rules_profile or "")
    if rate_card and pe._is_full_home_systems_only(job) and pid == "full_home":
        owned = pe.apply_package_rules(job, [], rate_card) or []
        if owned:
            if on_progress:
                on_progress(n, n)
            total = _cents_total(owned)
            return pe.AverageResult(items=owned, avg=total, min_total=total, max_total=total, ok=n)
    if (
        rate_card
        and pid != "full_home"
        and not pe._is_kitchen_menu_job(job)
        and pe._job_asks_named_kitchen_work(job)
    ):
        owned = pe.apply_package_rules(job, [], rate_card) or []
        if owned:
            if on_progress:
                on_progress(n, n)
            total = _cents_total(owned)
            return pe.AverageResult(items=owned, avg=total, min_total=total, max_total=total, ok=n)
    if (
        rate_card
        and pid == "full_home"
        and pe._job_asks_kitchen_cabinets(job)
        and not pe._is_full_home_systems_only(job)
        and not pe._scope.parse_scope_flags(job).wants_gut
        and not re.search(r"rewire|re-?pipe|panel\s+upgrade|close[\s-]?in", job or "", re.I)
    ):
        owned = pe.apply_package_rules(job, [], rate_card) or []
        if owned:
            if on_progress:
                on_progress(n, n)
            total = _cents_total(owned)
            return pe.AverageResult(items=owned, avg=total, min_total=total, max_total=total, ok=n)
    return None


def _call_slice(
    *,
    slice_name: str,
    system: str,
    job: str,
    model_name: str,
    pass_label: str = "",
) -> tuple[Optional[list], Optional[str], Optional[str], bool]:
    """One Qwen call, retry once on bad JSON. Returns items, raw, error, retried."""
    user = (
        f"Job description:\n{job}\n\n"
        f"{_SLICE_RULES[slice_name]}\n\n"
        "Return only the JSON array. Each object: description, quantity, unit, "
        "unit_price, total, notes."
    )
    retried = False
    last_raw = None
    last_err = None
    pe.lab_qwen_set_slice(slice_name, pass_label=pass_label)
    for attempt in (1, 2):
        try:
            raw = pe.call_model(system, user, model_name)
            last_raw = raw
            if raw and pe._lab_qwen_trace_on():
                pe._save_last_raw(raw)
            items = pe.clean_and_parse(raw)
            if items is not None:
                return items, raw, None, retried
            last_err = "bad JSON"
            if raw:
                pe._save_last_raw(raw)
        except Exception as exc:
            last_err = str(exc)
        if attempt == 1:
            retried = True
    return None, last_raw, last_err, retried


def _typed_job(fn):
    """Price inside pe.typed_job_scope(job) (2026-11-12): LVP cuts read the job as typed."""
    import functools
    import inspect

    sig = inspect.signature(fn)

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        job = sig.bind_partial(*args, **kwargs).arguments.get("job") or ""
        with pe.typed_job_scope(job):
            return fn(*args, **kwargs)

    return wrapper


@_typed_job
def run_sliced(
    pricing_instruction: str,
    job: str,
    model_name: str,
    n: int = 1,
    rate_text: str = "",
    on_progress: Optional[ProgressFn] = None,
    rate_card: Optional[dict] = None,
    rules_profile: Optional[str] = None,
    pass_label: str = "",
) -> pe.AverageResult:
    """Formula path: rule table picks every line. Qwen never prices."""
    del n, pricing_instruction, model_name, rate_text, pass_label
    rules_profile = pe.merged_profile(rules_profile) or None   # Full home is General 
    clean_job = pe.job_for_model(job)
    import rule_engine as _re

    if on_progress:
        on_progress(1, 1)
    items = _re.build_board(clean_job, rate_card) or []
    items = pe._drop_summary_rows(items) or []
    result = pe.AverageResult()
    result.slices = []  # type: ignore[attr-defined]
    result.slice_items = {}  # type: ignore[attr-defined]
    hold = pe._is_hold_items(items)
    if hold:
        result.items = items
        result.avg = 0
        result.min_total = 0
        result.max_total = 0
        result.ok = 1
        return result
    total = _cents_total(items)
    result.items = items
    result.avg = total if items else 0
    result.min_total = result.avg
    result.max_total = result.avg
    result.ok = 1
    return result


# --- Dual full vs slice: scope coverage ---

# (id, job_pattern, item_pattern) — only score scopes the job asks for.
_SCOPE_SPECS: list[tuple[str, re.Pattern[str], re.Pattern[str]]] = [
    ("cleanout", re.compile(r"\bcleanout\b|\bhoarder\b", re.I), re.compile(r"cleanout", re.I)),
    ("dumpster", re.compile(r"\bdumpster\b|\bcleanout\b", re.I), re.compile(r"dumpster", re.I)),
    ("rewire", re.compile(r"\brewire\b|\bre-?wire\b|\brough\s+electric\b", re.I), re.compile(r"rewire|re-?wire|rough electric", re.I)),
    ("panel_200a", re.compile(r"\b200\s*a\b|\b200a\b|\bpanel\s*upgrade\b", re.I), re.compile(r"200\s*a|200a|panel\s*upgrade|service (?:upgrade|entrance)", re.I)),
    ("repipe", re.compile(r"\bre-?pipe\b|\brepipe\b|\bpex\b", re.I), re.compile(r"re-?pipe|repipe|pex", re.I)),
    ("water_heater", re.compile(r"\bwater\s*heater\b|\bwh\b", re.I), re.compile(r"water\s*heater|\bwh\b", re.I)),
    ("boiler", re.compile(r"\bboiler\b", re.I), re.compile(r"boiler", re.I)),
    ("boiler_vent", re.compile(r"\bvent\b|\bliner\b|\bchimney\b", re.I), re.compile(r"vent|liner|chimney|flue", re.I)),
    ("silver_roof", re.compile(r"silver\s*roof|roof\s*coat|elastomeric", re.I), re.compile(r"silver|roof\s*coat|elastomeric|alumin", re.I)),
    ("permits", re.compile(r"\bpermit", re.I), re.compile(r"permit", re.I)),
    ("trash_removal", re.compile(r"trash\s*removal|\bhaul\b", re.I), re.compile(r"trash\s*removal|haul\s+trash|haul\s+to\s+dump", re.I)),
    (
        "interior_doors",
        re.compile(
            r"\b(?:install(?:ing)?|hang(?:ing)?|replace(?:ment)?|new|pre[-\s]?hung)\s+"
            r"(?:\d+\s+)?(?:interior\s+)?doors?\b(?!\s+casing)(?!\s+slabs?)(?!\s+(?:knobs?|levers?|locksets?|handles?|hardware|hinges?|stops?|bumpers?))",
            re.I,
        ),
        re.compile(r"pre-hung interior door|prehung interior door|hang interior door slab", re.I),
    ),
    (
        "baseboard",
        re.compile(r"\bbaseboards?\b|3\.25\s*inch\s*base|3-1/4", re.I),
        re.compile(r"baseboard|3\.25\s*inch\s*base|vinyl cove", re.I),
    ),
    (
        "switches",
        re.compile(
            r"\d+\s+(?:new\s+)?switches?\b|\b(?:add|install|replace|new)\s+(?:\d+\s+)?switches?\b",
            re.I,
        ),
        # Finish electric (living sf) covers the devices.
        re.compile(r"\bswitch\b|finish electric", re.I),
    ),
    (
        "outlets",
        re.compile(
            # "outlet covers" / "outlet plates" are cover plates, not outlets (2026-11-11).
            r"\d+\s+(?:new\s+)?(?:outlets?|plugs?|recept[ia]cles?|gfci|gfis?)\b(?!\s+(?:covers?|plates?|cover\s+plates?))|"
            r"\b(?:add|install|replace|put\s+in)\b.{0,32}(?:outlets?|plugs?|recept[ia]cles?|gfci|gfis?)\b"
            r"(?!\s+(?:covers?|plates?|cover\s+plates?))",
            re.I,
        ),
        re.compile(r"receptacle|\boutlets?\b|\bgfci\b|\bplugs?\b|finish electric", re.I),
    ),
    (
        "toilet",
        re.compile(r"\btoilets?\b", re.I),
        re.compile(r"\btoilet\b", re.I),
    ),
    (
        "sink_faucet",
        re.compile(
            r"kitchen\s+faucets?|lav(?:atory)?\s+faucets?|"
            r"(?:bathroom|bath)\s+sink\s+faucets?|sink\s+faucets?|vanity.{0,16}faucets?",
            re.I,
        ),
        # Finish plumbing (living sf) drops the faucet each-lines.
        re.compile(r"sink faucet|finish plumbing", re.I),
    ),
    (
        "fan_circuit",
        re.compile(r"\bfan\s+circuits?\b", re.I),
        re.compile(r"fan\s+circuit|home-run circuit", re.I),
    ),
    # Ed's 76 lf basement (2026-11-11): a named new circuit or furring never vanishes quietly.
    # No card line is invented; with no circuit / furring line on the board this reads missing.
    (
        "circuit",
        re.compile(
            r"\b\d+\s*-?\s*amps?\b.{0,24}\b(?:breaker\s+)?(?:lines?|circuits?)\b|"
            r"\brun\s+(?:\d+|one|two|three|a)\s+(?:new\s+)?(?:\d+\s*-?\s*amps?\s+)?(?:breaker\s+lines?|circuits?)\b|"
            r"\b(?:new|dedicated)\s+(?:\d+\s*-?\s*amps?\s+)?circuits?\b",
            re.I,
        ),
        re.compile(r"circuit|home-run|\brewire\b", re.I),
    ),
    (
        "furring",
        re.compile(r"\bfur\b|\bfurr(?:ing|ed)?\b|\bstrapping\b", re.I),
        re.compile(r"furr|strapping", re.I),
    ),
]


def expected_scopes(job: str) -> list[str]:
    """Scope ids the job text asks for."""
    text = _trade_synonyms.canonical_trade_words(job or "")
    # "Replace 6 GFCI outlet covers" is cover plates, not a missing outlet (2026-11-11).
    text = pe.strip_outlet_cover_text(text)
    # A device named only where other work happens ("Paint around the 2 outlets") is not asked.
    text = pe._strip_incidental_device_text(text)
    out: list[str] = []
    for sid, job_pat, _ in _SCOPE_SPECS:
        if job_pat.search(text):
            if sid == "repipe" and not pe.job_asks_for_repipe(text):
                continue
            if sid == "rewire" and not pe._job_wants_living_sf(text, "rewire"):
                continue
            if sid == "toilet":
                import job_reader as _jr

                if _jr.item_only_negated(text, job_pat.pattern):
                    #"No toilet." is not a missing toilet.
                    continue
                # (Ed GO, Nov 22, 12:28 / 1:08 PM ET): a reset needs no toilet. When every toilet named is a
                # remove-and-reset, it is never "Still missing: toilet", on any card (Paint / Spackle and Water have
                # no reset line).
                import takeoff_engine as _te

                if _te._toilet_reset_count(text) and not job_pat.search(_te.mask_toilet_reset(text)):
                    continue
                # (2:11 PM ET): a toilet part ("Reset toilet flange", "toilet seat") is not a toilet.
                if not re.search(rf"\b{_te._TOILET_NOUN}|\bcommodes?\b", text, re.I):
                    continue
            out.append(sid)
    # Test & Docs (2026-11-19): "Caulk 40 lf of baseboard" caulks the baseboard; none is installed, so it is
    # never "Still missing: baseboard" (caulking only).
    if pe._is_caulk_only_job(job or ""):
        out = [sid for sid in out if sid not in ("baseboard", "interior_doors")]
    # dumpster implied by sized cleanout even if word dumpster missing
    if "cleanout" in out and "dumpster" not in out:
        out.append("dumpster")
    return out


def scope_coverage(job: str, items: list | None) -> dict:
    """How many asked scopes appear in line descriptions."""
    needed = expected_scopes(job)
    blob = " \n ".join(str((it or {}).get("description") or "") for it in (items or []))
    # A service call covers the small named work it replaced: no "Still missing".
    if any(pe._is_service_call_row(it) for it in (items or [])) and not any(
        pe._is_service_call_row(it) is False and float((it or {}).get("total") or 0) > 0 for it in (items or [])
    ):
        return {"needed": needed, "hit": list(needed), "missing": [], "score": len(needed), "max": len(needed)}
    hit: list[str] = []
    missing: list[str] = []
    for sid in needed:
        item_pat = next(p for i, _, p in _SCOPE_SPECS if i == sid)
        if item_pat.search(blob):
            hit.append(sid)
        else:
            missing.append(sid)
    return {
        "needed": needed,
        "hit": hit,
        "missing": missing,
        "score": len(hit),
        "max": len(needed),
    }


def pick_by_coverage(
    job: str,
    sliced: pe.AverageResult,
    full: pe.AverageResult,
) -> tuple[pe.AverageResult, dict]:
    """Higher scope coverage wins. Tie → prefer sliced. Empty/fail loses."""
    s_ok = bool(sliced and sliced.items and sliced.avg is not None)
    f_ok = bool(full and full.items and full.avg is not None)
    s_cov = scope_coverage(job, sliced.items if s_ok else None)
    f_cov = scope_coverage(job, full.items if f_ok else None)

    if s_ok and not f_ok:
        winner, label, win_c, other_c = sliced, "slice", s_cov, f_cov
    elif f_ok and not s_ok:
        winner, label, win_c, other_c = full, "full", f_cov, s_cov
    elif not s_ok and not f_ok:
        # prefer sliced shell for error display
        return sliced or full, {
            "winner": "none",
            "reason": "both failed",
            "slice": s_cov,
            "full": f_cov,
        }
    elif s_cov["score"] > f_cov["score"]:
        winner, label, win_c, other_c = sliced, "slice", s_cov, f_cov
    elif f_cov["score"] > s_cov["score"]:
        winner, label, win_c, other_c = full, "full", f_cov, s_cov
    else:
        # tie → slices
        winner, label, win_c, other_c = sliced, "slice", s_cov, f_cov

    meta = {
        "winner": label,
        "reason": "coverage" if s_ok and f_ok else "other failed",
        "win_score": win_c["score"],
        "win_max": win_c["max"],
        "win_missing": win_c["missing"],
        "other_score": other_c["score"],
        "other_max": other_c["max"],
        "other_missing": other_c["missing"],
        "slice_total": getattr(sliced, "avg", None) if s_ok else None,
        "full_total": getattr(full, "avg", None) if f_ok else None,
    }
    return winner, meta



def _line_family(desc: str) -> str:
    """Map a labor line to a scope family (specific patterns first)."""
    text = desc or ""
    # Ed Nov 27 (11:38 AM ET): the heater's $N short re-pipe line and the two heater plumbing HOLDs name the water
    # heater but are not the heater row. In its family they were averaged into it ($N on a HOLD row).
    if text in {pe.WH_SHORT_REPIPE_ITEM, pe.WH_REPIPE_OVER_HOLD, pe.WH_PLUMBING_HOLD}:
        return "wh_plumbing:" + text
    # Order matters: vent before boiler, panel before rewire, WH before boiler, overage→dumpster
    order = (
        "boiler_vent",
        "water_heater",
        "panel_200a",
        "silver_roof",
        "permits",
        "cleanout",
        "dumpster",
        "rewire",
        "repipe",
        "boiler",
        "trash_removal",
    )
    by_id = {sid: item_pat for sid, _, item_pat in _SCOPE_SPECS}
    for sid in order:
        pat = by_id.get(sid)
        if pat and pat.search(text):
            return sid
    # Close-in / finish families — keep dual wording variants from consensus-dropping
    extra = (
        ("finish_electric", re.compile(r"finish(?:ing)?\s+(?:electric|electrical)|finish electric trim-out|devices?,\s*covers.{0,40}(?:basic lights|light fixtures)", re.I)),
        #receptacles and recessed lights are separate lines. One shared family averaged
        # 6 outlets with 4 recessed into one "5 recessed" row.
        ("finish_electric_each", re.compile(r"add new (?:receptacle|outlet)|new-construction electrical|\bgfci\b", re.I)),
        ("recessed_light_each", re.compile(r"recessed wafer|puck light", re.I)),
        ("switch_each", re.compile(r"add new switch", re.I)),
        ("finish_plumbing", re.compile(r"finish(?:ing)?\s+plumb|finish plumbing trim-out", re.I)),
        ("extra_boxes", re.compile(r"extra boxes over 18", re.I)),
        ("hang_and_set", re.compile(r"kitchen cabinet hang and set|hang and set cabinet", re.I)),
        ("cabinet_crown", re.compile(r"cabinet crown and light rail|\bcrown(?:\s+molding)?\b|\blight\s+rail\b", re.I)),
        ("kitchen_sink", re.compile(r"kitchen\s+sink", re.I)),
        ("wall_oven", re.compile(r"wall oven|in-cabinet wall oven|cabinet[-\s]?mount(?:ed)?\s+oven", re.I)),
        ("cooktop_hookup", re.compile(r"range\s*/\s*cooktop hookup|cooktop hookup", re.I)),
        ("sink_faucet_install", re.compile(r"install sink faucet|install kitchen faucet|install lav faucet", re.I)),
        ("sink_faucet_replace", re.compile(r"replace sink faucet|replace kitchen faucet", re.I)),
        ("kitchen_faucet", re.compile(r"kitchen\s+faucet", re.I)),
        ("tub_shower_faucet_install", re.compile(r"install tub/shower faucet", re.I)),
        ("tub_shower_faucet_replace", re.compile(r"replace tub/shower faucet", re.I)),
        ("disposal", re.compile(r"garbage\s+disposal|\bdisposal\b", re.I)),
        ("range_hood", re.compile(r"range\s+hood", re.I)),
        ("backsplash", re.compile(r"backsplash|backslash", re.I)),
        ("countertop", re.compile(r"install countertop|countertop \(labor\)|counter[\s-]?tops?", re.I)),
        ("ceiling_fan", re.compile(r"ceiling fan", re.I)),
        ("demo", re.compile(r"demolition labor", re.I)),
        ("paint_walls", re.compile(r"paint interior walls|paint walls", re.I)),
        ("paint_ceiling", re.compile(r"paint ceiling", re.I)),
        ("paint_touch", re.compile(r"paint touch-up", re.I)),
        ("paint", re.compile(r"paint interior|prime and paint|\bpaint\b.*walls|^paint$", re.I)),
        # Patch first vs extra must not share a family — combine was averaging 1+3 → qty 2.
        ("drywall_patch_first", re.compile(r"small drywall patch.{0,40}first hole", re.I)),
        ("drywall_patch_extra", re.compile(r"small drywall patch.{0,40}additional hole", re.I)),
        ("sheetrock", re.compile(r"sheetrock|drywall|hang(?:ing)?\s+(?:and\s+)?(?:finish\s+)?rock", re.I)),
        ("insulation", re.compile(r"\binsulat|\bbatt\b", re.I)),
        ("prehung_doors", re.compile(r"prehung interior door|pre-hung interior door|install prehung", re.I)),
    )
    for sid, pat in extra:
        if pat.search(text):
            return sid
    key = _norm_desc(text)
    return f"other:{key}" if key else "other:"


def _avg_family_rows(rows: list) -> dict:
    """One line from several same-family hits — average qty / unit_price / total."""
    rows = [dict(r) for r in rows if r]
    if not rows:
        return {}
    if len(rows) == 1:
        return rows[0]
    out = dict(rows[0])
    # Prefer the longest description (usually more card detail)
    out["description"] = max(
        (str(r.get("description") or "") for r in rows),
        key=len,
    )
    for key in ("quantity", "unit_price", "total"):
        vals: list[float] = []
        for r in rows:
            try:
                vals.append(float(r.get(key) or 0))
            except (TypeError, ValueError):
                continue
        if vals:
            avg = sum(vals) / len(vals)
            if key == "total":
                out[key] = round(avg, 2)
            elif key == "quantity":
                # keep 1 decimal for sf blends
                out[key] = round(avg, 1) if abs(avg - round(avg)) > 0.05 else int(round(avg))
            else:
                out[key] = round(avg, 2)
    # Recompute total from qty × unit when both present and sensible
    try:
        q = float(out.get("quantity") or 0)
        up = float(out.get("unit_price") or 0)
        if q > 0 and up > 0:
            out["total"] = round(q * up, 2)
    except (TypeError, ValueError):
        pass
    # Re-apply table min_qty so qty×price never undoes a tile floor.
    # Keep real sf in quantity; total may be min_qty × rate.
    try:
        import rule_table as _rt

        out = _rt.apply_min_qty([out])[0]
    except Exception:
        pass
    note = str(out.get("notes") or "").strip()
    tag = f"Averaged from {len(rows)} dual runs."
    # Keep the average-trace off customer-facing notes.
    out["notes"] = note
    # Keep a row's own internal note (e.g. the provisional patch card) beside the trace.
    prior = str(out.get("internal_notes") or "").strip()
    out["internal_notes"] = f"{prior} {tag}".strip() if prior and tag not in prior else (prior or tag)
    return out


#the desk row for a bare open-and-close. $N; asks for the openings / patch sf.
OPEN_CLOSE_SCOPE_HOLD_REASON = "open-and-close scope needed (openings or patch sf to close after systems)"
OPEN_CLOSE_SCOPE_HOLD_NOTES = "No default package and no whole-house hang. Add the openings or patch sf, then Build."

# a fixture rough-in (supply/drain or rough wiring for named
# fixtures) is systems / rough MEP. Set and trim lines (toilet set, vanity install, faucet,
# vented fan, finish-stage devices) are not billed on it. set per-fixture rough-in
# rates (card): toilet $N vanity / sink $N shower or tub drain $N (adds to the card's
# Tub/shower valve rough-in), bath fan rough wiring $N. Recessed lights, outlets, and switches
# use the card's new-construction lines at the named counts (Ed ). A named fixture with
# no card line, or a device with no count, stays a visible $N HOLD. Never a made-up rate.
ROUGH_IN_HOLD_REASON = "rough-in needs a card line or count (Ed to set): {what}"
ROUGH_IN_HOLD_NOTES = (
    "No card line or no count for this rough-in item. Set and trim lines (toilet set, vanity, faucet, "
    "vented fan) are finish stage and are not billed on a rough-in. Add the count, or price it by hand."
)
_ROUGH_IN_WORD = pe.ROUGH_IN_WORD_RE
_ROUGH_IN_RUNS = pe.ROUGH_IN_RUNS_RE
_ROUGH_IN_FINISH = pe.ROUGH_IN_FINISH_RE
_FINISH_STAGE_ROW = re.compile(
    r"\btoilet\s+set\b|\binstall\s+toilet\b|\b(?:single|double)\s+vanity\b|\bvanity\b.*\(labor\)|"
    r"\bfaucet\b|\breceptacle\b|\bgfci\b|\bswitch\b|\brecessed\b|\bwafer\b|"
    r"\bexhaust\s+fan\b|\bceiling\s+light\s+fixture\b|bathroom\s+plumbing\s+labor\s+package|"
    r"^\s*sinks?\s*$|\bcaulk\s+tub|\bshower\s+pan\b|\bshower\s+door\b|\binstall\s+tub\b|\bsurround\b|"
    r"\bfinish\s+plumbing\b",
    re.I,
)
_NUM_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
              "seven": 7, "eight": 8, "nine": 9, "ten": 10}


def is_fixture_rough_in(job: str) -> bool:
    """Rough-in of named fixtures, with no set / trim / install words in the same job.

 One test for the board guard, the bath-fan plan, and Shop (pe.is_fixture_rough_in).
 """
    return pe.is_fixture_rough_in(job)


_ROUGH_COUNT = r"(?:(\d+|a|an|one|two|three|four|five|six|seven|eight|nine|ten)\s+)?(?:new\s+)?"
_ROUGH_PLUMB = (
    ("toilet", r"toilets?"),
    ("vanity", r"vanit(?:y|ies)"),
    ("sink", r"(?:bathroom\s+|kitchen\s+|laundry\s+|utility\s+)?sinks?"),
    ("shower", r"(?:stand[\s-]?up\s+|walk[\s-]?in\s+)?showers?"),
    ("tub", r"(?:bath)?tubs?"),
)
_ROUGH_ELEC = (
    ("recessed lights", r"(?:recessed|pot|can|wafer)\s+lights?|recessed\s+cans?"),
    ("bath fan", r"(?:bath(?:room)?|exhaust|vent)\s+fans?"),
    ("outlets", r"outlets?|receptacles?|plugs?"),
    ("switches", r"switch(?:es)?"),
)
# "tub/shower", "tub and shower combo", "shower-tub" is one fixture (one drain, one valve).
_TUB_SHOWER_ONE = re.compile(
    r"\btub\s*[/-]\s*shower\b|\bshower\s*[/-]\s*tub\b|\btub\s+(?:and|&)\s+shower\s+(?:combo|combination|unit)\b|"
    r"\bshower\s+over\s+(?:the\s+)?tub\b",
    re.I,
)
# Two wet fixtures only when the text says so ("separate shower", "walk-in shower and a tub").
_TUB_SHOWER_TWO = re.compile(r"\bseparate\s+(?:shower|tub)\b|\b(?:stand[\s-]?up|walk[\s-]?in)\s+shower\b", re.I)


def _rough_count(text: str, pat: str) -> Optional[int]:
    """None when not named; 0 when named with no count; else the count."""
    m = re.search(r"\b" + _ROUGH_COUNT + r"(?:" + pat + r")\b", text)
    if not m:
        return None
    n = m.group(1)
    if not n:
        return 0
    return int(n) if n.isdigit() else _NUM_WORDS.get(n, 0)


def _rough_in_named(job: str) -> tuple[dict, dict]:
    """({plumbing fixture: count or 0}, {device: count or 0}) for the fixtures the job names."""
    text = (job or "").lower()
    plumb = {}
    for word, pat in _ROUGH_PLUMB:
        n = _rough_count(text, pat)
        if n is not None:
            plumb[word] = n
    elec = {}
    for label, pat in _ROUGH_ELEC:
        n = _rough_count(text, pat)
        if n is not None:
            elec[label] = n
    return plumb, elec


def _rough_wet_fixtures(job: str, plumb: dict) -> int:
    """How many shower / tub drains (and valves) the rough-in bills."""
    has_shower = "shower" in plumb
    has_tub = "tub" in plumb
    if not (has_shower or has_tub):
        return 0
    if has_shower and has_tub:
        if _TUB_SHOWER_ONE.search(job or "") or not _TUB_SHOWER_TWO.search(job or ""):
            return 1
        return 2
    return max(plumb.get("shower") or plumb.get("tub") or 1, 1)


def rough_in_fixture_guard(job: str, items: list, rate_card: Optional[dict]) -> tuple[list, list]:
    """(kept rows, HOLD rows). A no-op unless the job is a fixture rough-in.

 Finish-stage rows are dropped. Named fixtures bill the card's rough-in lines.
 Recessed lights, outlets, and switches bill the new-construction lines at the named count.
 A fixture with no card line, or a device with no count, is a $N HOLD.
 """
    if not is_fixture_rough_in(job):
        return list(items or []), []
    kept = [
        r for r in (items or [])
        if not _FINISH_STAGE_ROW.search(str((r or {}).get("description") or ""))
        and not pe._is_rough_in_fixture_row(r)
        and not pe._is_tub_shower_rough_in_row(r)
    ]
    plumb, elec = _rough_in_named(job)
    missing: list[str] = []

    def bill(item_name: str, qty: float, label: str) -> None:
        card = pe._card_find_exact(rate_card, item_name)
        if card and pe._card_has_real_band(card) and qty > 0:
            kept.append(pe._line(card, float(qty)))
        else:
            missing.append(label)

    if "toilet" in plumb:
        bill(pe.ROUGH_TOILET_ITEM, plumb["toilet"] or 1, "toilet supply/drain")
    if "vanity" in plumb or "sink" in plumb:
        # A sink is the vanity line; vanity + sink in one bath is one fixture, billed once.
        bill(pe.ROUGH_VANITY_ITEM, max(plumb.get("vanity") or 0, plumb.get("sink") or 0, 1), "vanity / sink supply/drain")
    wet = _rough_wet_fixtures(job, plumb)
    if wet:
        bill(pe.TUB_SHOWER_VALVE_ROUGH_ITEM, wet, "tub/shower valve")
        bill(pe.ROUGH_SHOWER_DRAIN_ITEM, wet, "shower drain" if "shower" in plumb else "tub drain")
    if "bath fan" in elec:
        bill(pe.ROUGH_BATH_FAN_ITEM, elec["bath fan"] or 1, "bath fan wiring")
    for label, item_name in (
        ("recessed lights", pe.NC_WAFER_ITEM),
        ("outlets", pe.NC_RECEPTACLE_ITEM),
        ("switches", pe.NC_SWITCH_ITEM),
    ):
        if label not in elec:
            continue
        if not elec[label]:
            missing.append(f"how many {label}")
            continue
        bill(item_name, elec[label], f"wiring for {elec[label]} {label}")
    if not missing:
        return kept, []
    return kept, pe._hold_rows(ROUGH_IN_HOLD_REASON.format(what="; ".join(missing)), notes=ROUGH_IN_HOLD_NOTES)


# F7: a bath fan grille / cover on a trim-out. $N; the card has no grille or trim line.
BATH_FAN_GRILLE_HOLD_REASON = "bath fan grille named — no grille / trim card line; Ed to price"
BATH_FAN_GRILLE_HOLD_NOTES = (
    "A grille or cover is not a new vented fan. Add a card line or price it by hand. "
    "If the fan itself is new or replaced, say so and Build again."
)

#ceiling light fixtures named with no count. $N; asks how many. Never a qty of 1.
LIGHT_COUNT_HOLD_REASON = "how many ceiling light fixtures? (no count stated)"
LIGHT_COUNT_HOLD_NOTES = "No fixture count in the scope. Add the count (for example 4 ceiling light fixtures), then Build."
_LIGHT_COVERED = re.compile(r"finish electric|light fixture|light bar|bathroom light", re.I)


def _light_count_hold_needed(job: str, items: Optional[list]) -> bool:
    """Named ceiling light fixtures, no count, and nothing on the board already covers them."""
    import job_counts as _jc
    if not _jc.light_fixtures_need_count(job):
        return False
    if pe._job_asks_whole_finish_electric(job) or pe._job_asks_whole_finish_electric(pe.job_for_model(job)):
        return False
    return not any(_LIGHT_COVERED.search(str((r or {}).get("description") or "")) for r in (items or []))


#baseboard to install with no length the existing rules can derive. $N; asks for the lf.
# A stated lf, a room size, or whole-house + living sf still prices (pe._baseboard_qty).
BASEBOARD_LF_HOLD_REASON = "how many lf of baseboard? (no length stated)"
BASEBOARD_LF_HOLD_NOTES = "No baseboard length in the scope. Add the lf (for example 60 LF baseboard) or the room size, then Build."
_BASEBOARD_INSTALL_SENTENCE = re.compile(
    r"\b(?:install|replace|new|put\s+in|run|add)\b[^.;!?\n]*\bbase\s*boards?\b"
    r"|\bbase\s*boards?\b[^.;!?\n]*\b(?:install(?:ed)?|replaced?)\b",
    re.I,
)


def _baseboard_lf_hold_needed(job: str, items: Optional[list]) -> bool:
    """Baseboard named to install, no derivable length, and no baseboard line on the board."""
    if not pe._job_asks_baseboard(job) or not _BASEBOARD_INSTALL_SENTENCE.search(job or ""):
        return False
    qty, _estimated = pe._baseboard_qty(job)
    if qty:
        return False
    return not any(pe._is_baseboard_board_row(r) for r in (items or []))


# / /: named work the card cannot price from the scope as written.
# Each is a visible $N HOLD that says what is missing, never an invented qty or a silent drop.
_NUM_WORD = r"(?:\d{1,2}|a|an|one|two|three|four|five|six|seven|eight|nine|ten)"
_CIRCUITS_ASKED = re.compile(
    rf"\b(?:run|add|install|new|pull)\b[^.;\n]{{0,24}}?\b({_NUM_WORD})\s+(?:new\s+)?(?:dedicated\s+)?circuits?\b",
    re.I,
)
_DEVICES_ASKED = re.compile(r"\b(\d+)\s+(?:new\s+)?(?:electrical\s+)?devices\b", re.I)
_DOOR_NOUN_ASKED = re.compile(
    r"\b(?:install|hang|replace|put\s+in|new)\b[^.;\n]{0,24}?"
    r"\b(?:prehung\s+doors|door\s+slabs|(?:interior|colonist|slab)\s+doors)\b",
    re.I,
)


# 2026-11-09 labor miss: "Install trim" / "Install trim and doors" / "Install doors and trim"
# with no length. The card has no plain "trim" line (it can be base, casing, or window trim),
# so it is a visible $N HOLD asking for the lf, same family as baseboard. Trim-out
# (the finish shape), paint trim, and door / window trim are not this ask.
TRIM_LF_HOLD_REASON = "how many lf of trim? (no length stated)"
TRIM_LF_HOLD_NOTES = (
    "No trim length in the scope. Add the lf and which trim (for example 60 LF baseboard), then Build. "
    "Prehung doors already include their casing."
)
_TRIM_INSTALL_ASKED = re.compile(
    r"\binstall(?:ing)?\s+"
    r"(?:(?:new\s+)?(?:\d+\s+)?(?:(?:interior\s+|pre[\s-]?hung\s+)?doors?|base\s*boards?|cabinets?)"
    r"(?:\s*,\s*(?:and\s+|&\s*)?|\s+and\s+|\s*&\s*))*"
    r"(?:new\s+)?trim\b(?!\s*-?\s*out\b)",
    re.I,
)
_TRIM_LF_STATED = re.compile(
    r"\btrim\b[^.;\n\d]{0,12}\d+(?:\.\d+)?\s*(?:lf|lin(?:ear)?\.?\s*(?:ft|feet)|['’′])"
    r"|\d+(?:\.\d+)?\s*(?:lf|lin(?:ear)?\.?\s*(?:ft|feet)|['’′])\s+(?:of\s+)?(?:\w+\s+)?trim\b",
    re.I,
)


def _trim_lf_hold_needed(text: str, blob: str) -> bool:
    """Trim named to install, no trim length, and no trim / base / casing line on the board."""
    if not _TRIM_INSTALL_ASKED.search(text or "") or _TRIM_LF_STATED.search(text or ""):
        return False
    return not re.search(r"\btrim\b|baseboard|\bbase\b|\bcasing\b|clamshell", blob, re.I)


# (2026-11-10): "Tile a bathroom floor and walls. Install cement board backer." with no sf.
# The slices hold each missing size, the second package pass clears a hold-only board to,
# and nothing put the asks back: $N labor with no rows. Each tile / backer ask with no sf is now
# a visible $N HOLD on the board (card lines: floor tile, Tile walls, Cement board at wet walls).
TILE_FLOOR_SF_HOLD_REASON = "how many sf of floor tile? (no floor size stated)"
TILE_FLOOR_SF_HOLD_NOTES = "No floor size in the scope. Add the floor sf or the room size (for example 5x8 bath), then Build."
TILE_WALL_SF_HOLD_REASON = "how many sf of wall tile? (no wall-tile sf stated)"
TILE_WALL_SF_HOLD_NOTES = "No wall-tile sf in the scope. Add the wall-tile sf (for example 80 sf of wall tile), then Build."
BACKER_SF_HOLD_REASON = "how many sf of cement board? (no backer sf stated)"
BACKER_SF_HOLD_NOTES = "No cement board / Hardie sf in the scope. Add the backer sf (for example 90 sf of cement board), then Build."
def _floor_tile_sf_known(text: str) -> bool:
    return bool(
        pe.floor_tile_sf(text)
        or (pe._parse_room_ft(text) and not pe.tile_size_names_the_bath(text))
    )


def _tile_and_backer_sf_holds(text: str, blob: str) -> list[dict]:
    """: floor tile, wall tile, and cement board asks with no sf (and no line yet) are HOLDs."""
    holds: list[dict] = []
    if pe._job_asks_floor_tile(text) and not _floor_tile_sf_known(text) and not re.search(
        r"floor tile|bath floor|\bfloor\b.*\bsf\b", blob, re.I
    ):
        holds += pe._hold_rows(TILE_FLOOR_SF_HOLD_REASON, notes=TILE_FLOOR_SF_HOLD_NOTES)
    wall_ask = pe.job_asks_wall_tile_any(text)
    if wall_ask and not pe._parse_tile_walls_sf(text) and not re.search(
        r"tile walls|wall tile|surround tile", blob, re.I
    ):
        holds += pe._hold_rows(TILE_WALL_SF_HOLD_REASON, notes=TILE_WALL_SF_HOLD_NOTES)
    if pe._job_asks_wet_board(text) and not pe._wet_board_sf(text) and not re.search(
        r"cement|hardie", blob, re.I
    ):
        holds += pe._hold_rows(BACKER_SF_HOLD_REASON, notes=BACKER_SF_HOLD_NOTES)
    return holds


BACKSPLASH_SF_HOLD_REASON = "how many sf of backsplash? (no size stated)"
BACKSPLASH_SF_HOLD_NOTES = "No backsplash size in the scope. Add the sf (for example 30 sf) or the length x height, then Build."
_BACKSPLASH_INSTALL_SENTENCE = re.compile(
    r"\b(?:install|replace|new|put\s+(?:in|up)|add|tile|tiled|tiling|set)\b[^.;!?\n]*\bback(?:splash|slash)\b"
    r"|\bback(?:splash|slash)\b[^.;!?\n]*\b(?:install(?:ed)?|replaced?|tiles?|tiled)\b",
    re.I,
)


def _backsplash_sf_hold_needed(text: str, blob: str) -> bool:
    """A backsplash to tile, no stated or measured size, and no backsplash line on the board."""
    if not pe._job_asks_backsplash_tile(text) or not _BACKSPLASH_INSTALL_SENTENCE.search(text or ""):
        return False
    if pe._backsplash_tile_sf(text):
        return False
    return not re.search(r"backsplash|backslash", blob or "", re.I)


_PAINT_CLAUSE = re.compile(
    r"\bpaint\w*\b(?:(?!\b(?:and|then|,)\s*(?:then\s+)?(?:gut|demo|tile|install|replace|remove|reset|tear|rip|frame|hang)\w*\b)"
    r"[^.;\n])*",
    re.I,
)


def _unsized_paint_room_holds(text: str, blob: str) -> list[dict]:
    #"Paint 3 bedroom doors." paints doors; the room word names the doors, not a room to size.
    text = re.sub(r"(?i)\b(?:bedroom|bathroom|bath|hall|hallway|closet|linen|laundry|basement)\s+(doors?)\b", r"\1", text or "")
    if not pe._job_asks_paint_walls_or_ceiling(text):
        return []
    # "Paint the door frame in the bedroom." is one frame; the room says where it is, so no
    # room size is asked for. Running trim (trim, baseboard, crown) still needs its room or its lf.
    if pe._paint_mat.paints_only_pieces(text) and not re.search(r"(?i)\b(?:trim|base\s?boards?|crown|mou?lding|chair\s+rail)\b", text):
        return []
    priced_paint = bool(re.search(r"paint interior walls|paint ceiling", blob, re.I))
    # (6:22 PM ET): "Paint the kitchen. Tile backsplash 30 sf." with no kitchen size priced the
    # backsplash alone and said nothing about the paint. Beside other priced work, the unsized paint is a visible HOLD.
    if not priced_paint and not (blob or "").strip():
        return []
    if not priced_paint:
        # "Paint kitchen cabinets" is cabinet finish work (Ed 6:21 PM), not the kitchen's walls.
        text = pe._mask_cabinet_finish_work(text)
        if not pe._job_asks_paint_walls_or_ceiling(text):
            return []
        # ET review of 6e5b898: only the rooms painted are asked for ("Gut the bathroom and paint the kitchen" is
        # 1 kitchen): the words from each "paint" to the end of its clause, or to the next other work.
        painted = " . ".join(m.group(0) for m in _PAINT_CLAUSE.finditer(text))
        if painted.strip():
            text = painted
    rooms = pe._paint_mat.unsized_paint_rooms(text, beside_priced_paint=priced_paint)
    if rooms and priced_paint:
        # (8:48 PM ET): only rooms the paint clause names are asked for ("Paint the bedroom 12x12. Replace
        # bathroom faucet." never asks for the bathroom's size). With no room in a paint clause, as before.
        painted = " . ".join(m.group(0) for m in _PAINT_CLAUSE.finditer(text))
        in_paint = {label for label, pat, _kind in pe._paint_mat._PAINT_ROOM_TYPES if re.search(rf"(?i)(?:{pat})", painted)}
        if in_paint:
            rooms = [r for r in rooms if r[0] in in_paint]
    if not rooms:
        return []
    named = ", ".join(f"{n} {label}{'s' if n > 1 else ''}" for label, n in rooms)
    return pe._hold_rows(
        f"paint: room size needed for {named} (not priced)",
        notes=("The sized rooms and the hall are priced. Add each room's size (for example 12x12), then Build."
               if priced_paint else "No paint is priced yet. Add each room's size (for example 12x12), then Build."),
    )


def _te_appliance_circuit(text: str) -> bool:
    """An oven / range / dryer circuit is that appliance's hookup path (same words as the Shop)."""
    return bool(_trade_synonyms.CIRCUIT_APPLIANCE.search(text or ""))


def _board_blob(items: Optional[list]) -> str:
    return " \n ".join(str((r or {}).get("description") or "") for r in (items or []))


CABINET_PAINT_HOLD_REASON = "how many cabinet doors and drawer fronts to paint? (no count stated)"
CABINET_PAINT_HOLD_NOTES = (
    "Cabinet painting is per door (both sides) and per drawer front: brush-and-roll $115 / $90, spray $170 / $150. "
    "Exposed ends bill as doors; tall pantry doors (60 in. or taller) are 1.5 doors. Add the counts (for example 22 "
    "cabinet doors, 8 drawer fronts and 2 exposed ends), then Build. No quantity is guessed."
)
CABINET_PAINT_UNIT_HOLDS = {
    "end": "how many exposed cabinet ends / side panels to paint? (no count stated)",
    "pantry": "how many tall pantry doors (60 in. or taller) to paint? (no count stated)",
}
CABINET_PAINT_UNIT_HOLD_NOTES = (
    "A finished exposed end or side panel bills at the door rate; a tall pantry / utility door 60 in. or taller is "
    "1.5 door units. Add the count (for example 2 exposed ends), then Build. No quantity is guessed."
)
CABINET_PAINT_ADDON_NOTES = (
    "Cabinet extras are priced by count: heavy repairs $275 per door, $250 per drawer, $400 per box or frame; strip "
    "failed finish $45 per door or end, $25 per drawer front; crown / light rail / trim $8 per linear foot ($150 "
    "minimum). Add the count or length, then Build. No quantity is guessed."
)
CABINET_HARDWARE_HOLD_REASON = "how many cabinet hardware pieces? (no count stated)"
CABINET_HARDWARE_HOLD_NOTES = (
    "Cabinet hardware is per piece: $11 existing holes, $16 new holes, $22 old holes filled (no painting). Add the piece count "
    "(for example 30 cabinet pulls), then Build. No quantity is guessed."
)
COUNTERTOP_LF_HOLD_REASON = "how many linear feet of countertop? (no counter length stated)"
COUNTERTOP_LF_HOLD_NOTES = (
    "Countertop install is priced per linear foot. Add the counter length (for example 14 lf of countertop, or the top "
    "size like 96 x 25 in), then Build. No quantity is guessed (Ed 2026-11-23, 11:11 AM ET)."
)
CABINET_PART_HOLD_REASON = "cabinet doors / drawer fronts to replace: how many, and what style? (no card line)"
CABINET_PART_HOLD_NOTES = (
    "Replacement cabinet doors or drawer fronts are not a cabinet install and have no card line. Add the count and "
    "the door style (Ed sets the price), then Build. No hang-and-set package."
)
CABINET_SHELF_HOLD_REASON = "cabinet shelves to install: how many shelves, and what size? (no card line)"
CABINET_SHELF_HOLD_NOTES = (
    "Cabinet shelves are not a cabinet install and have no card line. Add the shelf count and size (width x depth; Ed "
    "sets the price), then Build. No hang-and-set package (Ed 2026-11-23, 9:06 PM ET)."
)
CABINET_SMALL_PART_HOLD_NOTES = (
    "This cabinet part has no card line. Add the count and the kind, then Build (Ed sets the price). No hang-and-set "
    "package (ET review of 61262e6, Nov 23)."
)


def cabinet_small_part_hold_reason(label: str) -> str:
    return f"cabinet {label} to install: how many, and what kind? (no card line)"


KITCHEN_REMODEL_HOLD_REASON = "kitchen remodel: what is in it? (cabinets, countertops, floor, backsplash, demo)"
KITCHEN_REMODEL_HOLD_NOTES = (
    "A kitchen remodel or new kitchen with no work named prices nothing (Ed 11:56 PM ET: hang-and-set only when the "
    "scope names new cabinets). List the work (for example: gut the kitchen, install 14 new cabinets, 40 sf "
    "backsplash), then Build."
)
VANITY_REINSTALL_HOLD_REASON = "remove and reinstall the vanity: how many vanities, and what size? (no card line)"
VANITY_REINSTALL_HOLD_NOTES = (
    "The existing vanity comes off and goes back . Reinstalling a vanity has no card line: add the count and "
    "size, then Build. Not cabinet counts, and no new-vanity install."
)
CABINET_REINSTALL_HOLD_REASON = "how many cabinets to remove and reinstall? (wall and base counts)"
CABINET_REINSTALL_HOLD_NOTES = (
    "The existing cabinets come off and go back: priced per box (Hang wall cabinet, Set base cabinet). Add the counts "
    "(for example 6 wall cabinets and 5 base cabinets), then Build. No demo line and no new-cabinet package."
)


def _reinstall_asked(job: str) -> bool:
    return pe.reinstalls_existing_cabinets(job) or pe.reinstalls_existing_vanity(job)


def _reinstall_hold_words(job: str) -> tuple[str, str]:
    """: a vanity that goes back gets a vanity reinstall HOLD, not cabinet wall / base counts."""
    if pe.reinstall_target(job) == "vanity":
        return VANITY_REINSTALL_HOLD_REASON, VANITY_REINSTALL_HOLD_NOTES
    return CABINET_REINSTALL_HOLD_REASON, CABINET_REINSTALL_HOLD_NOTES


def _named_scope_holds(job: str, items: Optional[list], rate_card: Optional[dict] = None) -> list[dict]:
    """$N HOLD rows for named work with no card line or no derivable qty (/41/42/44)."""
    import job_counts as _jc
    text = _trade_synonyms.canonical_trade_words(job or "")
    blob = _board_blob(items)
    holds: list[dict] = []
    #N new circuits. The card's home-run circuit is a ceiling-fan add-on, never alone.
    circuits = _CIRCUITS_ASKED.search(text)
    if circuits and not re.search(r"\bfans?\b", text, re.I) and not _te_appliance_circuit(text) and not re.search(
        r"circuit|rewire|finish electric", blob, re.I
    ):
        n_circuits = circuits.group(1)
        one = n_circuits.lower() in ("a", "an", "one", "1")
        holds += pe._hold_rows(
            #"run a new circuit" read "a new circuits named".
            ("1 new circuit" if one else f"{n_circuits} new circuits") + " named — no general circuit line on the card; Ed to price",
            notes="Card: the home-run circuit is a ceiling-fan add-on only. Shop takes off the wire and breakers.",
        )
    # F7: a bath fan grille / cover alone is the $N grille line, never the new fan.
    # A card without that line still shows this HOLD.
    if pe._bath_fan_grille_only(job) and not re.search(r"exhaust fan|bath fan|grille", blob, re.I):
        holds += pe._hold_rows(
            BATH_FAN_GRILLE_HOLD_REASON,
            notes=BATH_FAN_GRILLE_HOLD_NOTES,
        )
    #"6 devices" does not say outlets or switches.
    devices = _DEVICES_ASKED.search(text)
    if devices and not re.search(r"receptacle|outlet|switch|finish electric", blob, re.I):
        holds += pe._hold_rows(
            f"how many outlets / switches? ({devices.group(1)} devices named, not split)",
            notes="Write the outlets and switches (for example 4 outlets and 2 switches), then Build.",
        )
    #a room / basement rewire. The rewire card is whole-house by living sf.
    if (
        re.search(r"\bre-?wire\b", text, re.I)
        and not re.search(r"\b(?:whole|entire|full|complete)\b|\bhouse\b|\bhome\b", text, re.I)
        and not re.search(r"rewire|re-wire|finish electric|living sf", blob, re.I)
    ):
        holds += pe._hold_rows(
            "partial rewire — the rewire card is whole-house by living sf; give the living sf or the circuit / device counts",
            notes="No whole-house rewire is assumed for a room or basement.",
        )
    #a re-pipe / PEX run with no living sf. The re-pipe card is per living sf.
    # (11:38 AM ET): a short re-pipe at the water heater is its own $N line (or its own HOLD over 5 lf),
    # never this whole-house HOLD. step 2: route through pe.job_asks_for_repipe.
    if pe.job_asks_for_repipe(text) and not re.search(
        r"re-?pipe|repipe|pex|supply rework", blob, re.I
    ) and pe.water_heater_plumbing_ask(pe.raw_job_text(job or "")) not in {"short", "over"} and (
        pe.repipe_named_positively(pe.raw_job_text(job or ""))):      # "no re-pipe" is an exclusion
        holds += pe._hold_rows(
            "re-pipe is priced per living sf (whole house); give the living sf or the fixture count",
            notes="Card: Major supply rework / re-pipe house is by living sf. No living sf in the scope.",
        )
    #prime / primer / KILZ with no room size to take the wall sf from.
    if pe.prime_walls_asked(text) and not re.search(
        r"\bprim(?:e|er|ing)\b|\bkilz\b|sheetrock|drywall(?! patch paint-ready)|paint interior walls", blob, re.I
    ) and not (re.search(r"paint ceiling", blob, re.I) and pe._paint_mat.paints_only_the_ceiling(pe.raw_job_text(job or ""))) and not (
        "drywall patch paint-ready" in blob.lower() and re.search(r"(?i)\bprim\w+\s+(?:the\s+|all\s+)?patch", job or "")
    ):
        holds += pe._hold_rows(
            "how many sf to prime? (no room size or wall sf stated)",
            notes="Write the room size (for example 30x14) or the wall sf, then Build.",
        )
    # 2026-11-09: "Install trim and doors" / "Install doors and trim" / "Install trim", no length.
    if _trim_lf_hold_needed(text, blob):
        holds += pe._hold_rows(TRIM_LF_HOLD_REASON, notes=TRIM_LF_HOLD_NOTES)
    #tile / backer named with no sf.
    holds += _tile_and_backer_sf_holds(text, blob)
    # unsized rooms beside a priced room or hall. The priced part stays; a $N HOLD asks for the rest.
    holds += _unsized_paint_room_holds(text, blob)
    # (10:32 PM ET): cabinet painting and cabinet hardware have no card line: a HOLD each, no
    # invented price, never the hang-and-set package.
    # (10:50 PM ET): the lines are priced at stated counts; a missing count, or a unit / add-on Ed has
    # not priced, is the HOLD.
    paint_n = pe.cabinet_paint_units(job or "")
    if paint_n is not None and not sum(paint_n.values()) and CABINET_PAINT_HOLD_REASON not in blob:
        holds += pe._hold_rows(CABINET_PAINT_HOLD_REASON, notes=CABINET_PAINT_HOLD_NOTES)
    # pricing-system.md §2: exposed ends bill at the door rate and tall pantry doors at 1.5: named with no count is
    # a HOLD for that count.
    for unit in pe.cabinet_paint_unit_holds(job or ""):
        reason = CABINET_PAINT_UNIT_HOLDS[unit]
        if reason not in blob:
            holds += pe._hold_rows(reason, notes=CABINET_PAINT_UNIT_HOLD_NOTES)
    # (11:09 PM ET): the extras are priced (extras-addendum.md); one with no count or length is a HOLD.
    for reason in pe.cabinet_extra_holds(job or ""):
        if reason not in blob:
            holds += pe._hold_rows(reason, notes=CABINET_PAINT_ADDON_NOTES)
    pieces = pe.cabinet_hardware_count(job or "")
    if pieces is not None and not pieces and CABINET_HARDWARE_HOLD_REASON not in blob:
        holds += pe._hold_rows(CABINET_HARDWARE_HOLD_REASON, notes=CABINET_HARDWARE_HOLD_NOTES)
    # (9:59 PM ET): "Remove and reinstall existing cabinets." is never a silent $N. The card's lines for it
    # are per box (Hang wall cabinet, Set base cabinet); with no box rows on the board it is a HOLD for the counts.
    reason, notes = _reinstall_hold_words(job or "")
    if _reinstall_asked(job or "") and not re.search(
        r"hang wall cabinet|set base cabinet|set tall|hang and set|" + re.escape(reason), blob, re.I
    ):
        holds += pe._hold_rows(reason, notes=notes)
    # (11:11 AM ET): "no counter length means a countertop HOLD, not the $N line."
    if pe.countertop_lf_missing(job or "") and COUNTERTOP_LF_HOLD_REASON not in blob:
        holds += pe._hold_rows(COUNTERTOP_LF_HOLD_REASON, notes=COUNTERTOP_LF_HOLD_NOTES)
    # ET review of 037e4b0 (2): replacement cabinet doors / drawer fronts are a HOLD on both cards, never the package.
    if pe.cabinet_part_replacement(job or "") and CABINET_PART_HOLD_REASON not in blob:
        holds += pe._hold_rows(CABINET_PART_HOLD_REASON, notes=CABINET_PART_HOLD_NOTES)
    if pe.cabinet_shelf_work(job or "") and CABINET_SHELF_HOLD_REASON not in blob:
        holds += pe._hold_rows(CABINET_SHELF_HOLD_REASON, notes=CABINET_SHELF_HOLD_NOTES)
    for label in pe.cabinet_small_parts(job or ""):
        reason = cabinet_small_part_hold_reason(label)
        if reason not in blob:
            holds += pe._hold_rows(reason, notes=CABINET_SMALL_PART_HOLD_NOTES)
    # ET review of 037e4b0 (a): a kitchen remodel / new kitchen with nothing priced is a scope HOLD, not a blank board.
    if (re.search(r"(?i)\bkitchen\s+(?:remodel|reno|renovation|redo|rebuild)\w*|\bnew\s+kitchen\b(?!\s+(?:cabinets?|faucet|sink|counter\w*|floor\w*|light\w*))|"
                  r"\b(?:remodel|renovat|redo|rebuild)\w*\s+(?:the\s+|a\s+|our\s+|this\s+)?kitchen\b", text)
            and not [r for r in (items or []) if not str(r.get("description") or "").startswith("HOLD")]
            and KITCHEN_REMODEL_HOLD_REASON not in blob):
        holds += pe._hold_rows(KITCHEN_REMODEL_HOLD_REASON, notes=KITCHEN_REMODEL_HOLD_NOTES)
    # 2026-11-18: a tile backsplash to install with no size is a visible $N HOLD on the board, never an empty $N.
    if _backsplash_sf_hold_needed(text, blob):
        holds += pe._hold_rows(BACKSPLASH_SF_HOLD_REASON, notes=BACKSPLASH_SF_HOLD_NOTES)
    #Colonist / slab / interior doors with no count. Never a count of 1.
    if _DOOR_NOUN_ASKED.search(text) and not _jc.doors_for_install_or_paint(text.lower()) and not re.search(
        r"door", blob, re.I
    ):
        holds += pe._hold_rows(
            "how many doors? (no count stated)",
            notes="Write the door count (for example 2 interior doors), then Build.",
        )
    holds += _ed17_count_holds(text, blob, rate_card)
    # ( prices). Added here, after the total: a HOLD row inside the board would zero it.
    import approved_lines as _al

    typed_now = pe.raw_job_text(job or "")
    patch_sf_now = _al.patch_area_sf(typed_now)
    if patch_sf_now is not None and rate_card and not pe._card_find_exact(rate_card, _al.DRYWALL_PATCH) and "drywall patch" not in blob.lower():
        holds += pe._hold_rows(
            f"drywall patch {patch_sf_now:g} sf (patch, tape, mud, prime) needs a card line",
            notes="No drywall patch line on this card. Use General or Full home.",
        )
    if _al.vanity_parts_named(typed_now) and "vanity drains and supply lines" not in blob.lower():
        holds += pe._hold_rows(  # priced the line; this is only a card without it
            "vanity drains and supply lines: no line on this card",
            notes="A vanity replacement's drains and supply lines are their own line. Use General or Full home.",
        )
    low = blob.lower()
    # a bathroom sink with no vanity, or its drain and trap changed, has no labor line: a visible HOLD,
    # never a silent $N. (The kitchen Sink line and the vanity lines are not it.)
    # a bathroom sink with no vanity bills Pedestal / Wall-hung sink install. A HOLD only on a
    # card without those lines.
    if _al.bath_sink_installs(typed_now) and rate_card and not pe._card_find_exact(rate_card, _al.PEDESTAL_SINK):
        holds += pe._hold_rows(
            "bathroom sink install: no line on this card",
            notes="A bathroom sink with no vanity bills Pedestal sink install or Wall-hung sink install. Use General or Full home.",
        )
    # (4:34 PM ET): a sink drain and P-trap with no room named is a HOLD until the room is named.
    if _al.sink_drain_without_a_room(typed_now) and "which room" not in low:
        holds += pe._hold_rows(
            "sink drain and P-trap: which room, bathroom or kitchen?",
            notes="A bathroom sink's drain and P-trap is $275. A kitchen sink's stays the $325 Sink line. Write the room, then Build.",
        )
    if _al.bath_sink_drain_changes(typed_now) and "sink drain and p-trap" not in low:
        holds += pe._hold_rows(  # priced the line ($N); this is only a card without it
            "sink drain and P-trap replacement: no line on this card",
            notes="Ed's $275 Sink drain and P-trap replacement line is on General and Full home.",
        )
    if (_al.supply_lines_without_a_fixture(typed_now) and "supply line" not in low
            and pe.water_heater_plumbing_ask(typed_now) not in {"short", "over"}):   # at the heater: Ed's $N line
        holds += pe._hold_rows(  # ET review of 8032674: was a silent $N
            "supply lines: which fixture, and how many?",
            notes="Supply lines are $100 each on a toilet or a sink. Write the fixture (for example Replace the toilet supply line), then Build.",
        )
    removed_lf = _al.baseboard_removed_lf(typed_now)
    if _al.baseboard_removed_only(typed_now) and "baseboard removal" not in low:
        holds += pe._hold_rows(  # $N / lf when the lf is stated
            "baseboard removal: how many lf?" if not removed_lf else f"baseboard removal {removed_lf:g} lf: no line on this card",
            notes="Baseboard removal is priced per lf. Write the lf (for example Remove 40 lf of baseboard), then Build.",
        )
    if _al.baseboard_paint_without_lf(typed_now) and not re.search(r"paint base|paint trim|baseboard paint", low):
        holds += pe._hold_rows(
            "baseboard paint: how many lf?",
            notes="Write the lf (for example paint 40 lf of baseboard), then Build.",
        )
    if (re.search(r"(?i)\bbasement\b", typed_now) and pe._job_asks_paint_walls_or_ceiling(typed_now)
            and not re.search(r"paint interior walls|paint ceiling|paint|hold — .*(?:room|size|sf)", low)
            and not re.search(r"(?i)\bpaint\w*\s+by\s+(?:others?|owner)|\bno\s+paint", typed_now)
            and not any(pe._paint_mat.parse_explicit_paint_sf(typed_now))  # a stated paint sf is not the question
            and not (str((rate_card or {}).get("profile") or "") == "full_home" and not low.strip())):  # paint-only: General
        holds += pe._hold_rows(
            "basement paint: how many sf of wall and ceiling?",
            notes="A basement size is not read as paint area. Write the paint sf (for example paint walls 560 sf), then Build.",
        )
    if _al.patch_without_size(typed_now) and not re.search(r"drywall patch|sheetrock|small drywall", blob, re.I):
        holds += pe._hold_rows(
            "drywall patch: how many sf, or how many holes?",
            notes="Write the patch size (for example patch 9 sf) or the hole count (patch 2 small drywall holes), then Build.",
        )
    holds += pe.uncarded_install_holds(text, items, rate_card)  # dryer / washer install
    return holds


PERMIT_FEES_NOTE = "Customer pays all township permit and inspection fees."


CIRCUIT_ROW = "New 20A breaker + circuit, wire run included (labor)"


def label_circuit_rows(job: str, items: Optional[list]) -> Optional[list]:
    """ET review 2026-11-18: the board says the amps it was asked for. Same card line and price (Ed ).

 The one circuit row is split by amps: "New 20A breaker + circuit..." for 20A, "New 15A breaker + circuit..."
 for 15A, "New breaker + circuit..." for no amps given. Quantity and total split with it; the dollars do not
 change. Runs last, after every card-line check, so the relabel never drops the row.
 """
    rows = list(items or [])
    idx = [i for i, r in enumerate(rows) if str((r or {}).get("description") or "") == CIRCUIT_ROW]
    if len(idx) != 1:
        return items
    counts = _jc.stated_new_circuits(_trade_synonyms.canonical_trade_words(job or ""))
    if not (counts.amp15 or counts.unstated):
        return items
    row = rows[idx[0]]
    try:
        qty = float(row.get("quantity") or 0)
        unit = float(row.get("unit_price") or 0)
    except (TypeError, ValueError):
        return items
    if qty != float(counts.total) or qty <= 0:
        return items
    parts = []
    for n, label in ((counts.amp20, "New 20A breaker"), (counts.amp15, "New 15A breaker"), (counts.unstated, "New breaker")):
        if not n:
            continue
        part = dict(row)
        part["description"] = CIRCUIT_ROW.replace("New 20A breaker", label, 1)
        if part.get("notes"):
            part["notes"] = str(part["notes"]).replace("New 20A breaker", label, 1)
        part["quantity"] = n
        part["total"] = round(n * unit, 2)
        parts.append(part)
    return rows[: idx[0]] + parts + rows[idx[0] + 1:]


def permit_fees_note_rows(items: Optional[list]) -> list[dict]:
    """Ed: a $N note line (not a HOLD, so it never blocks the quote) that rides with the
 $N permit service line on every shop. No permit service line -> no note, so 'permit not
 included' / by owner, customer or others drops both."""
    rows = list(items or [])
    if not any(re.match(r"permit service\b", str((r or {}).get("description") or ""), re.I) for r in rows):
        return []
    if any(str((r or {}).get("description") or "") == PERMIT_FEES_NOTE for r in rows):
        return []
    return [{
        "description": PERMIT_FEES_NOTE,
        "quantity": 0,
        "unit": "note",
        "unit_price": 0.0,
        "total": 0.0,
        "notes": "Information only. Township fees differ by township and are paid by the customer; TRT's work is the permit service line.",
    }]


def _ed17_count_holds(text: str, blob: str, rate_card: Optional[dict]) -> list[dict]:
    """: furring with no sf, 3-way with no count or place, 20A plurals with no count.

 Only on a card with those lines (Full home). Never a qty of 1.
 """
    import job_counts as _jc
    holds: list[dict] = []
    if not rate_card:
        return holds
    if pe._card_find(rate_card, "furring strips"):
        areas, need_sf = _jc.stated_furring(text)
        if need_sf and not re.search(r"furring", blob, re.I):
            holds += pe._hold_rows(
                "how many sf of furring? (no sf stated)",
                notes="Write the sf and the surface (walls, brick, or ceiling), for example 'fur out 200 sf of walls'.",
            )
    if pe._card_find(rate_card, "3-way switch (labor)"):
        three = _jc.stated_three_way(text)
        if three.switches_need_count and not re.search(r"3-way|rewire|finish electric", blob, re.I):
            holds += pe._hold_rows(
                "how many 3-way switches? (no count or place stated)",
                notes="Write the count, the pairs, or the place, for example '3 3-way switches', '1 3-way pair', or '3-way switches at the stairs'.",
            )
    if pe._card_find(rate_card, "20a breaker"):
        amps = _jc.stated_20a(text)
        circuits = _jc.stated_new_circuits(text)
        if (amps.circuits_need_count or circuits.need_count) and not re.search(r"20a breaker \+ circuit|rewire", blob, re.I):
            # Ed: 15A and no-amps circuits are the same line, so the count ask covers them too.
            amp = "20A " if amps.circuits_need_count else ""
            holds += pe._hold_rows(
                f"how many new {amp}circuits? (no count stated)",
                notes="Write the count, for example 'add 2 new 20A circuits'.",
            )
        # ET reviews of 5c57dc2 / 7f05ab9: a range / oven / 240V / other-amps circuit is not the $N line and the
        # circuit phrase is not the appliance hookup (Ed 10:36 PM). $N HOLD worded from what the text states; it
        # sits next to a hookup line, and steps aside only for a 240V circuit card line or a rewire.
        if not re.search(r"240v circuit|rewire", blob, re.I):
            for h in _jc.heavy_circuit_asks(text):
                what = f"{h['load']} circuit" if h["load"] else "circuit"
                stated = " ".join(x for x in (f"{h['amps']}A" if h["amps"] else "", f"{h['volts']}V" if h["volts"] else "") if x)
                qty = f" x {h['qty']}" if int(h["qty"]) > 1 else ""
                if stated:
                    holds += pe._hold_rows(
                        f"{what} {stated}{qty}: Ed to price (no card line)",
                        notes="Not the $400 15A / 20A circuit line. No rate on the card for this circuit.",
                    )
                else:
                    holds += pe._hold_rows(
                        f"{what}{qty} (240V appliance): what amps and voltage? (not stated)",
                        notes="Write the amps, for example 'add a new 40A 240V circuit for the range'. Not the $400 circuit line.",
                    )
        # Test & Docs (2026-11-19): "Replace a standard breaker" was "Nothing to bill". The card's swap line is
        # the 20A one; amps not stated asks 15A or 20A, and a 15A swap has no card line. $N HOLDs, no price made up.
        swaps = _jc.other_breaker_swaps(text)
        if not re.search(r"rewire", blob, re.I):
            for key, words in (("unstated", "Replace breaker{n}: 15A or 20A? (amps not stated)"),
                               ("amp15", "Replace 15A breaker{n}: Ed to price (no card line)")):
                n = int(swaps[key])
                if key == "amp15" and pe._card_find(rate_card, "replace 15a breaker"):
                    continue
                if n:
                    holds += pe._hold_rows(
                        words.format(n=f" x {n}" if n > 1 else ""),
                        notes="The card's breaker swap line is for a 20A breaker. Write the amps, for example "
                              "'replace a 20A breaker'." if key == "unstated" else
                              "No 15A breaker swap line on the rate card. Ed to price it.",
                    )
        if amps.breakers_need_count and not re.search(r"replace 20a breaker|rewire", blob, re.I):
            holds += pe._hold_rows(
                "how many 20A breakers to replace? (no count stated)",
                notes="Write the count, for example 'replace 2 20A breakers'.",
            )
    return holds


@_typed_job
def combine_runs(
    job: str,
    runs: list[tuple[str, pe.AverageResult]],
    rate_card: Optional[dict] = None,
) -> tuple[pe.AverageResult, dict]:
    """Union many Formula results by scope family; average prices when a family repeats.

 No duplicate families. Unique scopes from any run are kept once.
 """
    labeled: list[tuple[str, pe.AverageResult]] = []
    for label, res in runs or []:
        if res is not None and res.avg is not None:
            labeled.append((label, res))
    if not labeled:
        empty = (runs[0][1] if runs else pe.AverageResult())
        return empty, {
            "mode": "combine_avg",
            "winner": "none",
            "reason": "all runs failed",
            "run_totals": {},
        }

    # Group rows by family across all runs
    buckets: dict[str, list] = {}
    sources: dict[str, list[str]] = {}
    run_totals = {label: res.avg for label, res in labeled}
    for label, res in labeled:
        for row in res.items or []:
            fam = _line_family(str((row or {}).get("description") or ""))
            if not fam or fam == "other:":
                continue
            buckets.setdefault(fam, []).append(dict(row))
            sources.setdefault(fam, []).append(label)

    n_runs = len(labeled)
    combined_raw = []
    for fam, rows in buckets.items():
        if not rows:
            continue
        # One pass is not enough, unless a deterministic rule requires the line.
        if n_runs >= 2:
            src = sources.get(fam) or []
            if len(set(src)) < 2 and not pe.job_keeps_one_pass_family(job, fam):
                continue
        combined_raw.append(_avg_family_rows(rows))
    # Stable-ish order: cleanout/haul first-ish by walking SCOPE order then others
    order_ids = [
        "cleanout",
        "dumpster",
        "rewire",
        "panel_200a",
        "repipe",
        "water_heater",
        "boiler",
        "boiler_vent",
        "silver_roof",
        "permits",
        "trash_removal",
        "sheetrock",
        "insulation",
        "prehung_doors",
        "finish_electric",
        "finish_plumbing",
        "paint",
    ]
    ordered: list = []
    seen_f: set[str] = set()
    by_fam = {
        _line_family(str(r.get("description") or "")): r for r in combined_raw
    }
    for fid in order_ids:
        if fid in by_fam:
            ordered.append(by_fam[fid])
            seen_f.add(fid)
    for fam, row in by_fam.items():
        if fam not in seen_f:
            ordered.append(row)

    clean_job = pe.job_for_model(job)
    items = pe.apply_package_rules(clean_job, ordered, rate_card)
    # #58: judge "did the job ask for patches?" on the text as written. The Qwen read can
    # turn "3 coats of spackle" into "Patch-only visit. 3 small drywall holes." in clean_job.
    items = pe._drop_patch_lines_under_full_hang(job, items)
    items = pe._drop_summary_rows(items)
    # ET review of 3894016: a HOLD never replaces another HOLD. The floor / plumbing / sink-move HOLD rows are set
    # aside here and put back below. Left on the board they made it look "all HOLD", so it was neither empty nor
    # priced, and the other HOLDs judged on those two cases (a sizeless drywall patch, a light count, a baseboard lf)
    # were never asked.
    named_job_holds = [r for r in (items or []) if pe.is_named_job_hold_row(r)]
    if named_job_holds:
        items = [r for r in items if not pe.is_named_job_hold_row(r)]
    items, rough_holds = rough_in_fixture_guard(job, items, rate_card)
    if not items and rough_holds:
        items = rough_holds
        rough_holds = []
    if not items:
        #a bare open-and-close (shape + sf, no scope) is a visible $N
        # scope HOLD on the desk, not an empty formula. No default package, never a hang.
        import scope_flags as _sf_oc
        if _sf_oc.bare_open_and_close(job):
            items = pe._hold_rows(OPEN_CLOSE_SCOPE_HOLD_REASON, notes=OPEN_CLOSE_SCOPE_HOLD_NOTES)
        else:
            #"Install baseboard" with no length is a visible $N HOLD asking for the lf.
            #the same visible $N HOLD for "Install ceiling light fixtures" (no count).
            # Both are judged on the empty board, so one HOLD never hides the other.
            holds = []
            if _baseboard_lf_hold_needed(job, items):
                holds += pe._hold_rows(BASEBOARD_LF_HOLD_REASON, notes=BASEBOARD_LF_HOLD_NOTES)
            if _light_count_hold_needed(job, items):
                holds += pe._hold_rows(LIGHT_COUNT_HOLD_REASON, notes=LIGHT_COUNT_HOLD_NOTES)
            holds += _named_scope_holds(job, items, rate_card)
            items = holds
    # , mixed scope: the other named work keeps its prices. These HOLDs are added
    # after the totals below, so a $N HOLD never turns a priced board into a hold-only one.
    priced_board = bool(items) and not pe._is_hold_items(items)
    baseboard_hold_after = priced_board and _baseboard_lf_hold_needed(job, items)
    light_hold_after = priced_board and _light_count_hold_needed(job, items)
    named_holds_after = _named_scope_holds(job, items, rate_card) if priced_board else []
    if named_job_holds and not priced_board:
        items = list(items or []) + named_job_holds        # beside the other HOLDs on a board with nothing priced
        named_job_holds = []
    _reason, _notes = _reinstall_hold_words(job or "")
    if items and not priced_board and _reinstall_asked(job or "") and not re.search(
        re.escape(_reason), _board_blob(items)
    ):
        # ET review of 776aa37: a board that is already all HOLDs ("Remove the cabinets. Install new flooring.
        # Reinstall them." = the LVP HOLD) still gets the reinstall HOLD; the cabinets go back.
        items = list(items) + pe._hold_rows(_reason, notes=_notes)
    if items:
        items = _pin_trash_removal(clean_job, items, rate_card)
    shop = str((rate_card or {}).get("profile") or "general")
    items = rt.apply_min_qty(items, shop)
    # regular service call ($N first hour, $N each named hour after). Itemized
    # labor under the first hour bills the service call instead. Replaces the old $N floor.
    # (card ): a lone mirror or threshold beside a floor HOLD folds to the
    # $N service call. The unsized new-LVP HOLD rows made the board read as held, so the service call rule left the
    # $N mirror alone and the app's $N bid minimum then sat on top. They are set aside for this one step and put
    # straight back: every HOLD row stays on the board.
    # A sink-move / plumbing / floor HOLD that was put back above (the LVP HOLD made the board "not priced") steps
    # aside with it, in its place.
    aside = lambda r: pe.is_unsized_new_lvp_hold_row(r) or pe.is_named_job_hold_row(r)  # noqa: E731
    lvp_holds = [r for r in (items or []) if pe.is_unsized_new_lvp_hold_row(r)]
    if lvp_holds and any(float((r or {}).get("total") or 0) > 0 for r in items):
        rest = [r for r in items if not aside(r)]
        items = list(pe.apply_service_call_minimum(job, rest, rate_card)) + [r for r in items if aside(r)]
    else:
        items = pe.apply_service_call_minimum(job, items, rate_card)
    # (10:12 AM): the toilet reset is on site or standalone by the finished board.
    items = pe.pick_toilet_reset_line(items, rate_card)

    cov = scope_coverage(job, items)
    result = pe.AverageResult(
        last_error=next((r.last_error for _, r in labeled if r.last_error), None),
        last_raw=next((r.last_raw for _, r in labeled if r.last_raw), None),
    )
    averaged_families = [f for f, rows in buckets.items() if len(rows) > 1]
    meta = {
        "mode": "combine_avg",
        "winner": "combine",
        "primary": "combine",
        "run_totals": run_totals,
        "families": {f: sources[f] for f in sources},
        "averaged_families": averaged_families,
        "combined_coverage": cov,
        "combined_missing": cov.get("missing") or [],
        "combined_total": None,
        "slice_total": run_totals.get("slice") or run_totals.get("slice1"),
        "slice_totals": [v for k, v in run_totals.items() if k.startswith("slice")],
        "full_totals": [v for k, v in run_totals.items() if k.startswith("full")],
    }
    if not items:
        result.last_error = result.last_error or "Combine produced no lines"
        return result, meta

    total = _cents_total(items)
    hold = pe._is_hold_items(items)
    if hold:
        result.items = items
        result.avg = 0
        result.min_total = 0
        result.max_total = 0
        result.ok = 1
    elif 0 <= total < pe._estimate_total_cap(rate_card):
        rounded = total
        result.items = items
        result.avg = rounded
        result.min_total = rounded
        result.max_total = rounded
        result.ok = 1
    else:
        result.items = items
        result.last_error = f"Combined OK but total ${total} outside allowed range"
    if baseboard_hold_after:
        result.items = list(result.items or []) + pe._hold_rows(BASEBOARD_LF_HOLD_REASON, notes=BASEBOARD_LF_HOLD_NOTES)
    if light_hold_after:
        result.items = list(result.items or []) + pe._hold_rows(LIGHT_COUNT_HOLD_REASON, notes=LIGHT_COUNT_HOLD_NOTES)
    if named_holds_after:
        result.items = list(result.items or []) + named_holds_after
    if named_job_holds:
        result.items = list(result.items or []) + named_job_holds
    if rough_holds:
        result.items = list(result.items or []) + rough_holds
    fees_note = permit_fees_note_rows(result.items)
    if fees_note:
        result.items = list(result.items or []) + fees_note
    result.items = label_circuit_rows(job, result.items)
    meta["combined_total"] = result.avg
    return result, meta


def combine_dual(
    job: str,
    sliced: pe.AverageResult,
    full: pe.AverageResult,
    rate_card: Optional[dict] = None,
) -> tuple[pe.AverageResult, dict]:
    """Back-compat: slice + one full, average overlapping families."""
    return combine_runs(job, [("slice", sliced), ("full", full)], rate_card=rate_card)
