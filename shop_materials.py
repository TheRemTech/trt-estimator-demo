"""Ed's confirmed job-pack policy. Pure: never reads or writes saved estimates."""
from __future__ import annotations

import json
import math
import re
from decimal import Decimal
from pathlib import Path

from money import money
from paint_materials import (
    ceiling_is_named,
    drop_ceiling_room,
    is_paint_only_job,
    job_has_drop_ceiling,
)

CONFIG = Path(__file__).with_name('materials_usage.json')
FINISH = 'profit-25-16ga-20deg-eg-collated-finish-0641154'
FRAMING = 'paslode-3-120-30deg-paper-657836'
# Paslode 3 in. x.120 full round head 30-degree paper tape framing nails.
# Each family is one product in two box sizes. Interior is brite smooth shank.
# Exterior / PT is galvanized ring shank.

# OWNER-APPROVED ASSUMPTIONS (Ed, 2026-11-07). These are shop decisions, not
# manufacturer facts anyone here has checked:
# - 3 in. x.120 is an acceptable alternate for the 16d framing nail.
# - Both Paslode galvanized boxes (657385 and 650385) are hot-dip galvanized.
# Whether those boxes are rated for ACQ pressure-treated lumber is still not
# verified. The galvanized line keeps saying so.
BRITE_FAMILY = 'paslode-3x120-fullround-30deg-paper-brite-smooth'
GALV_FAMILY = 'paslode-3x120-fullround-30deg-paper-galv-ring'
FRAMING_NAIL_FAMILIES = (BRITE_FAMILY, GALV_FAMILY)
FRAMING_NAIL_IDS = (
    FRAMING,
    'paslode-3-120-30deg-paper-650836',
    'paslode-3-120-30deg-paper-galv-657385',
    'paslode-nail',  # legacy id, folded into model 650385 (galv 2000)
)
_FRAMING_NAILS = '__framing_nails__'
GALV_NOTE = (' Galvanized ring shank. Hot-dip is an owner-approved assumption (Ed 2026-11-07),'
             ' not a verified spec. ACQ pressure-treated suitability UNCONFIRMED; check the box label.')
WALL_PAINT = 'paint-sw-superpaint-satin-deepbase-1gal'
TRIM_PAINT = 'paint-sw-superpaint-semigloss-extrawhite-1gal'
PRIMER = 'paint-kilz-pva-primer-1gal'
ROLLUP = 'Fasteners & consumables'


def positive(raw):
    if isinstance(raw, bool):
        return None
    try:
        got = Decimal(str(raw))
        return got if got.is_finite() and got > 0 else None
    except Exception:
        return None


def nonnegative(raw):
    if raw == 0 and not isinstance(raw, bool):
        return Decimal(0)
    return positive(raw)


def load_config():
    return json.loads(CONFIG.read_text(encoding='utf-8'))


def shape(scope):
    if scope.systems:
        return 'systems/rough MEP'
    if scope.open_close:
        return 'open-and-close'
    if scope.close_in:
        return 'full close-in'
    # A measured small framing/trim job is the finish shape, not a fifth shape.
    return 'finish/trim-out'


def pack_choice(usage, small, bulk=None):
    """Minimum price covering usage. Bulk is forbidden while one small pack fits."""
    used = positive(usage)
    capacity = positive(small.get('pack_count'))
    price = positive(small.get('last_price'))
    if used is None or capacity is None or price is None:
        raise ValueError('usage, pack count and SKU price must be known')
    count = math.ceil(used / capacity)
    best = [(small, count)]
    best_cost = money(price * count)
    # Do not compare unlike products (length, gauge, collation are in pack_family).
    # Checked before the one-box return so a wrong bulk pairing never passes quietly.
    if bulk and (not small.get('pack_family') or small.get('pack_family') != bulk.get('pack_family')):
        raise ValueError('bulk specification does not match the job pack')
    if count == 1 or not bulk:
        return best
    bulk_count = positive(bulk.get('pack_count'))
    bulk_price = positive(bulk.get('last_price'))
    if bulk_count is None or bulk_price is None:
        raise ValueError('bulk count or price is unconfirmed')
    for n in range(1, math.ceil(used / bulk_count) + 1):
        remainder = max(Decimal(0), used - bulk_count * n)
        singles = math.ceil(remainder / capacity)
        cost = money(bulk_price * n + price * singles)
        if cost < best_cost:
            best_cost = cost
            best = [(bulk, n)] + ([(small, singles)] if singles else [])
    return best


def item_row(item, qty, *, group='consumables', note=''):
    price = positive(item.get('last_price'))
    if price is None:
        return hold(item['name'], 'SKU price missing', sku=item['id'], group=group)
    return {'qty': qty, 'name': item['name'], 'internet #': str(item.get('internet') or '(name only)'),
            'last known HD price': f'${money(price):.2f}',
            'extended': f'${money(price * Decimal(str(qty))):.2f}', 'notes': note,
            'sku_id': item['id'], 'billing_group': group, 'status': 'ready', 'policy_version': 1}


# Painter's caulk (anything that gets painted: trim, baseboard, casing, doors) is the DAP Alex Plus single
# tube, never the 12-pack ( #14). Silicone is for tile and wet surfaces: Ed 2026-11-17 8:43 AM ET,
# "Shop GE Advanced Silicone 2 Caulk 10.1 oz Kitchen and Bath Sealant Clear", single tubes.
CAULK = 'caulk-dap-alex-plus-10oz'
SILICONE = 'caulk-ge-akb-clear-10oz'
# the DAP Alex Painter's contractor 12-pack only on a really big caulk job ("major caulk", "recaulk all
# trim", "lots of caulk" or similar). A typical paint job is about a tube or less per average-sized room (single tubes).
PAINT_CAULK_CASE = 'caulk-dap-alex-painters-12pk'
_HEAVY_CAULK = re.compile(
    r"\b(?:major|heavy|extensive|lots?\s+of|a\s+lot\s+of|tons?\s+of)\s+(?:re-?)?caulk|"
    r"\bre-?caulk(?:ing)?\s+(?:all|every|everything|the\s+whole|the\s+entire|entire|whole)\b|"
    r"\bcaulk(?:ing)?\s+(?:all|every)\s+(?:of\s+)?(?:the\s+)?(?:trim|baseboards?|windows?|doors?|casings?|seams?|joints?)|"
    r"\b(?:full|complete|total)\s+re-?caulk",
    re.I,
)
_ROOM_WORDS = re.compile(
    r"\b(?:bed\s*rooms?|living\s+rooms?|family\s+rooms?|dining\s+rooms?|kitchens?|bath\s*rooms?|baths|"
    r"hall(?:way)?s?|dens?|offices?|closets?|foyers?|entr(?:y|ies)|laundry|mud\s*rooms?|stair(?:way|well)?s?|basements?)\b",
    re.I,
)
_NUMBER_WORDS = {'one': 1, 'two': 2, 'three': 3, 'four': 4, 'five': 5, 'six': 6, 'seven': 7, 'eight': 8,
                 'nine': 9, 'ten': 10, 'eleven': 11, 'twelve': 12}


def heavy_caulk_named(raw):
    """"major caulk", "recaulk all trim", "lots of caulk" and the like. Only then the 12-pack."""
    return bool(_HEAVY_CAULK.search(raw or ''))


def paint_room_count(raw):
    """Rooms on a paint job: a stated "N rooms" / "N bedrooms" count, else the room words named, at least 1."""
    text = raw or ''
    counted = 0
    pat = re.compile(r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\s+"
                     r"(?:\w+\s+)?(rooms?|bed\s*rooms?|bath\s*rooms?|baths|offices?|closets?)\b", re.I)
    for m in pat.finditer(text):
        raw_n = m.group(1).lower()
        counted += int(raw_n) if raw_n.isdigit() else _NUMBER_WORDS.get(raw_n, 0)
    named = len(_ROOM_WORDS.findall(pat.sub(' ', text)))  # rooms named outside the counted phrases
    return max(1, counted + named)
# total the baseboard, door casing and window trim lf and divide by 50-60 lf per tube (55 used,
# DAP's printed figure). Bathrooms and kitchens need 1-2 tubes of silicone.
CAULK_LF_PER_TUBE = 55
CASING_LF_PER_DOOR = 34  # the takeoff's existing door-casing allowance (34 lf per door)
_WINDOW_TRIM_LF = re.compile(
    r'(\d+(?:\.\d+)?)\s*(?:lf|lin(?:ear)?\.?\s*(?:ft|feet)|ft|feet)\s+(?:of\s+)?window\s+(?:trim|casing)\b|'
    r'\bwindow\s+(?:trim|casing)\b[^.;\d]{0,16}?(\d+(?:\.\d+)?)\s*(?:lf|lin(?:ear)?\.?\s*(?:ft|feet))\b', re.I)


def caulk_trim_lf(scope):
    """Baseboard + door casing + window trim lf for caulk. None when no trim lf is known.

 Baseboard and window trim count only when stated. Door casing is the stated casing lf, else 34 lf per
 counted door. No lf is assumed from the house size.
 """
    raw = scope.raw or ''
    total, known = 0.0, False
    try:
        from pricing_engine import _baseboard_explicit_lf, _door_casing_stated_lf
    except ImportError:  # pragma: no cover
        _baseboard_explicit_lf = _door_casing_stated_lf = lambda _t: None
    base = _baseboard_explicit_lf(raw)
    if base:
        total, known = total + float(base), True
    casing = _door_casing_stated_lf(raw)
    if casing:
        total, known = total + float(casing), True
    elif scope.doors:
        total, known = total + float(scope.doors) * CASING_LF_PER_DOOR, True
    for m in _WINDOW_TRIM_LF.finditer(raw):
        total, known = total + float(m.group(1) or m.group(2)), True
    return total if known and total > 0 else None


# ET review 2026-11-18: "recaulk" / "re-caulk" are caulk too.
_CAULK_WORD = re.compile(r'\b(?:re-?\s?)?caulk|\bsilicone', re.I)
_WET_SURFACE = re.compile(
    # ET review 2026-11-18: "tubs" too ("Recaulk both tubs").
    r'\bsilicone\b|\btubs?\b|\bbathtubs?|\bshowers?|\btil(?:e|ed|ing)\b|\bbacksplash|\bsinks?|\bvanit|\btoilets?|\bcountertops?', re.I)


def _wet_work_read(text):
    """ / (7:24 PM ET): the silicone tube follows the work, not the wording. Toilet work
 the engine reads with no "toilet" word ("Broken flange", "swap the flange", "Replace wax ring and flange") and floor
 tile read with no "tile" word ("78 sf of porcelain floor") are the same wet work as "Reset toilet" / "floor tile"."""
    try:
        import pricing_engine as _pe
        import takeoff_engine as _te

        if _te._toilet_reset_count(text) or _te.toilet_flange_work(text)[0]:
            return True
        return bool(_pe._job_asks_floor_tile(text) or _pe._stated_floor_tile_sf(text))
    except Exception:  # pragma: no cover
        return False


def silicone_bills(text):
    """ (10:32 PM ET): the silicone tube bills (Fasteners & consumables) only on toilet, flange
 and floor-tile work: a toilet reset or set, a flange add-on, or floor tile."""
    try:
        import pricing_engine as _pe
        import takeoff_engine as _te

        if _te._toilet_reset_count(text) or _te.toilet_flange_work(text)[0]:
            return True
        if _te._toilet_set_count(_te.mask_toilet_flange(text)):
            return True
        return bool(_pe._job_asks_floor_tile(text) or _pe._stated_floor_tile_sf(text))
    except Exception:  # pragma: no cover
        return True


def _wet_sealing(raw):
    """Silicone work: tile or a wet surface is named (tub, shower, tile, backsplash, sink, vanity, toilet, top),
 or a kitchen / bath is named with a remodel or with caulk ("bathrooms and kitchens need 1-2 tubes")."""
    text = raw or ''
    if _WET_SURFACE.search(text) or _wet_work_read(text):
        return True
    if not silicone_tubes(text):
        return False
    if re.search(r'\bremodel|\brenovat|\bgut\b', text, re.I):
        return True
    # Caulk on painted trim is painter's caulk; caulk in a kitchen / bath with no painted trim named is silicone.
    return bool(_CAULK_WORD.search(text)) and not _painted_trim_named(text)


def _painted_trim_named(raw):
    """Material that gets painted and caulked: trim, baseboard, casing, crown, doors, skirts."""
    return bool(re.search(r'\btrim\b|\bbaseboards?\b|\bbase\s+trim|\bcasing\b|\bcrown\b|\bdoors?\b|\bskirt', raw or '', re.I))


def shower_door_count(raw):
    """Shower / tub doors named: a stated count ("2 shower doors"), else 1 per mention. Each adds a silicone tube."""
    text = raw or ''
    pat = r"(?:shower|tub|bath(?:tub)?|glass)\s+(?:enclosure\s+)?doors?\b|\bshower\s+enclosures?\b"
    total = 0
    for m in re.finditer(r"\b(?:(\d+|one|two|three|four)\s+(?:new\s+)?)?(?:" + pat + ")", text, re.I):
        n = m.group(1)
        total += (int(n) if n.isdigit() else _NUMBER_WORDS.get(n.lower(), 1)) if n else 1
    return total


_BATH_COUNT = re.compile(r'\b(both|two|2|three|3|four|4)\s+(?:of\s+the\s+)?(?:[a-z]+\s+)?'
                         r'(?:bath(?:room)?s|powder\s+rooms|tubs|bathtubs|showers)\b', re.I)
_COUNT_WORD_N = {'both': 2, 'two': 2, '2': 2, 'three': 3, '3': 3, 'four': 4, '4': 4}


# the one place the recaulk count lives. True: one per bathroom (the GE tube rule; "both bathrooms"
# = 2). Ed ruled 5:28 AM: one "Caulk tub/shower" line per bathroom, so this stays True (locked by
# test_install_hold_and_recaulk_20261119). False would be one line per job; the Shop tubes stay per bathroom.
CAULK_TUB_SHOWER_PER_BATHROOM = True


# Test & Docs (2026-11-19): a caulk-only board (recaulk, trim caulk) bills its caulk lines only; the tubes,
# bags and towels are bought (Shop lists them) but do not add a "Fasteners & consumables" line. True puts it back.
CAULK_ONLY_BILLS_CONSUMABLES = False


def bathrooms_named(raw):
    """Bathrooms the scope names: each bath / powder-room word, or a count ("both bathrooms", "2 tubs",
 "three showers"). 0 when none is named."""
    text = raw or ''
    baths = len(re.findall(r'\bbath(?:room)?s?\b|\bpowder\s+room\b', text, re.I))
    for m in _BATH_COUNT.finditer(text):
        baths = max(baths, _COUNT_WORD_N[m.group(1).lower()])
    return baths


def caulk_tub_shower_qty(raw):
    """Board quantity of the card's "Caulk tub/shower" line on a recaulk-only scope: one per bathroom named, at
 least 1 (the same count as the GE tubes). One per job when CAULK_TUB_SHOWER_PER_BATHROOM is False."""
    return max(1, bathrooms_named(raw)) if CAULK_TUB_SHOWER_PER_BATHROOM else 1


def silicone_tubes(raw):
    """1 tube per bathroom and 1 for a kitchen (was 2 at most). 0 when neither is named (the caller
 uses 1).

 ET review 2026-11-18: "both bathrooms" / "2 bathrooms" / "both tubs" read as 2 baths (was 1: one bath word).
 (9:27 PM): 1 GE clear tube per bathroom, plus 1 for a kitchen. The caller makes it at least 1.
 """
    rooms = len(re.findall(r'\bkitchens?\b', raw or '', re.I)) and 1
    return rooms + bathrooms_named(raw)


def hold(name, reason, *, sku='', group='consumables'):
    return {'qty': 0, 'name': name, 'internet #': '(name only)',
            'last known HD price': '', 'extended': '', 'notes': 'HOLD — ' + reason,
            'sku_id': sku, 'billing_group': group, 'status': 'HOLD', 'policy_version': 1}


_PAINT_SUPPLY_RE = re.compile(r'drop\s+cloth|painter\S*\s+tape|scotchblue|masking|\bplastic\b|\bpaint\b|primer|kilz', re.I)


def _is_paint_supply(cat, name):
    """Paint, primer, drop cloths and painter's tape (never qty 0 in Shop)."""
    return cat in ('primer', 'wall_paint', 'trim_paint') or bool(_PAINT_SUPPLY_RE.search(name or ''))


def never_billed(name):
    return bool(re.search(r'wood\s+filler|sandpaper|sanding\s+(?:sponges?|supplies)|\brags?\b|\bblades?\b|\bbits?\b|reusable\s+drop\s+cloth|canvas\s+(?:drop\s+)?cloth', name, re.I))


def _category(item, name):
    key = item.get('id', '')
    text = name.lower()
    if key in FRAMING_NAIL_IDS or item.get('pack_family') in FRAMING_NAIL_FAMILIES:
        return 'framing_nails'
    if key == FINISH or key.startswith('paslode-2'):
        return 'finish_nails'
    if key.startswith('dw-screw'):
        return 'drywall_screws'
    if item.get('group') == 'fasteners':
        return 'other_fasteners'
    if key == 'plastic-hdx-9x12-3pk':
        return 'plastic'
    if key == 'tape-scotchblue-2090-6pk':
        return 'painters_tape'
    if key.startswith('caulk-') or 'painters caulk' in text:
        return 'caulk'
    if key in ('easy-sand-5', 'plus3-ready-mix'):
        return 'mud'
    if key in ('fiba-tape', 'dw-tape-paper-250-100321613'):
        return 'tape'
    if key == 'corner-bead-8' or key.startswith('dw-corner-bead'):
        return 'bead'
    if item.get('group') == 'paint' and ('paint' in key or 'pva' in key):
        return 'paint'
    if re.search(r'superpaint|promar|pva|paint kit|paint.*(?:gal|gallon)|primer.*(?:gal|gallon)|touch-up / punch materials', text):
        return 'paint'
    return ''


def parse_inputs(text):
    """Explicit labeled measurements only; no inferred house area or default stairs.

 Example: drywall_sf=64; wall_paint_sf=64; lf=20;
 skirt run: risers=13, rise_in=7.5, run_in=10, tread_count=12, sides=2
 """
    data = {}
    keys = ('drywall_sf','wall_paint_sf','trim_paint_sf','seam_lf','corner_lf','caulk_lf','sheets','lf')
    for key in keys:
        m = re.search(r'\b' + key + r'\s*=\s*(\d+(?:\.\d+)?)\b', text, re.I)
        if m:
            data[key] = float(m.group(1))
    runs = []
    for clause in re.findall(r'\bskirt run\s*:\s*([^;\n]+)', text, re.I):
        run = {}
        for key in ('risers', 'rise_in', 'run_in', 'tread_count', 'sides'):
            m = re.search(r'\b' + key + r'\s*=\s*(\d+(?:\.\d+)?)\b', clause, re.I)
            if m:
                run[key] = float(m.group(1))
        runs.append(run)
    if runs:
        data['stair_runs'] = runs
    # Framed steps, for the framing nail count only: stair run: stringers=3, tread_boards=8, riser_boards=4
    steps = []
    for clause in re.findall(r'\bstair run\s*:\s*([^;\n]+)', text, re.I):
        run = {}
        for key in ('stringers', 'tread_boards', 'riser_boards'):
            m = re.search(r'\b' + key + r'\s*=\s*(\d+(?:\.\d+)?)\b', clause, re.I)
            if m:
                run[key] = float(m.group(1))
        steps.append(run)
    if steps:
        data['step_runs'] = steps
    return data


_EXTERIOR_BUILD_RE = re.compile(
    r'\bdecks?\b|\bsteps?\b|\bporch(?:es)?\b|\bexterior\s+framing\b|\bpt\b|\bpressure[\s-]+treated\b|'
    r'\btreated\s+(?:lumber|wood|framing|sill|plates?|posts?|joists?|stringers?|2x\d+)\b', re.I)
# ET round on 91e1781 (Nov 30 2026): "at the top of the outside steps" says where the work is, not a stair build ("Install
# a Bilco at the top of the outside steps."). Ed: no framing-nail row or HOLD unless framing is named.
_STEPS_AS_PLACE_RE = re.compile(
    r'\b(?:at|near|by|beside|next\s+to|from|above|below|off)\s+(?:the\s+)?'
    r'(?:(?:top|bottom|base|foot|head|side)\s+of\s+(?:the\s+)?)?'
    r'(?:(?:outside|outdoor|exterior|front|back|rear|side|basement|cellar|concrete|stone|brick|existing)\s+)?steps?\b', re.I)
_FINISH_ONLY_RE = re.compile(r'\bstain|\bseal|\b(?:power|pressure)[\s-]*wash|\bpaint', re.I)
_BUILD_VERB_RE = re.compile(r'\bfram(?:e|ing|ed)\b|\b(?:re)?build\b|\breplace\b|\brepair\b|\binstall\b|\bnew\b', re.I)


def exterior_framing_request(scope):
    """Deck, steps, porch, exterior framing, or PT lumber asks for framing nails on its own.

 scope.framing may be off for these words. Bare 'treated' (mold, water)
 only routes the family. A stain, seal, wash, or paint job with no build
 verb gets no nails.
 """
    raw = getattr(scope, 'raw', '') or ''
    if not getattr(scope, 'exterior_framing', False) or getattr(scope, 'systems', False):
        return False
    if not _EXTERIOR_BUILD_RE.search(_STEPS_AS_PLACE_RE.sub(' ', raw)) or is_paint_only_job(raw):
        return False
    return not (_FINISH_ONLY_RE.search(raw) and not _BUILD_VERB_RE.search(raw))


_INTERIOR_RE = re.compile(
    r'\binterior\b|\binside\b|\bindoors?\b|'
    r'\b(?:bed|bath|living|family|dining|laundry|mud|rec|great|bonus)\s*rooms?\b|'
    r'\bkitchens?\b|\bclosets?\b|\bhall(?:way)?s?\b|\bpartitions?\b|\battic\b|'
    r'\b(?:first|second|third|1st|2nd|3rd|upper|main)\s+floor\b', re.I)


def interior_location(scope):
    """Affirmative interior evidence: interior/inside/indoor, an inside room, or a house floor.

 Absence of exterior words is not interior.
 """
    return bool(_INTERIOR_RE.search(getattr(scope, 'raw', '') or ''))


def _measured_interior(scope, counts):
    """True only for framing the job places inside, with a measured wall lf and stud count."""
    if getattr(scope, 'exterior_framing', False) or not interior_location(scope):
        return False
    counts = counts or {}
    if counts.get('fallback'):
        return False
    wall_lf, studs = positive(counts.get('wall_lf')), positive(counts.get('studs'))
    return wall_lf is not None and studs is not None and studs == int(studs)


def framing_nail_family(scope, counts=None):
    """brite only for explicitly measured interior framing.

 Exterior, deck, steps, porch, PT, mixed interior + exterior, location not
 stated, and the no-lf fallback all take galvanized, the safer default.
 """
    return BRITE_FAMILY if _measured_interior(scope, counts) else GALV_FAMILY


def nail_family_packs(catalog, family):
    """(small, bulk) of one framing nail family. Never mixes families."""
    members = [i for i in catalog.values() if i.get('pack_family') == family]
    if len(members) != 2:
        raise ValueError(f'{family} needs exactly one small and one bulk pack in sku_book')
    sizes = [positive(i.get('pack_count')) for i in members]
    if None in sizes or sizes[0] == sizes[1]:
        raise ValueError(f'{family} pack counts unconfirmed')
    small, bulk = sorted(members, key=lambda i: positive(i.get('pack_count')))
    return small, bulk


def _formula_rate(formula, key):
    rate = nonnegative(formula.get(key))
    if rate is None:
        raise ValueError(f'framing nail rate {key} missing')
    return rate


def _whole(raw, label):
    value = nonnegative(raw)
    if value is None or value != int(value):
        raise ValueError(f'{label} must be a whole count')
    return value


def framing_nail_usage(formula, counts, measured=None, raw=''):
    """Nails from real takeoff counts, with the rates in materials_usage.json.

 nails_per_stud per stud, per_wall_lf_wood (per_wall_lf_slab on slab) per
 wall lf, per_door_header per door, per_top_plate_splice per splice (one
 per top_plate_splice_every_ft beyond the first), and on steps
 per_stair_board_per_stringer per tread or riser board per stringer.
 Then waste, rounded up. Ed approved (2026-11-07 10:53 PM) 8 per stud
 (toenailed) / 1.5 / 0.75 / 8 / 8 / 16 / 2 / 10%. No other allowance.
 Decks and porches hold: joists and decking are not counted here.
 The no-lf fallback (8 studs + 4 plates) holds: there is no wall lf and no
 approved nails-per-plate rate, so no count is made up.
 """
    if not isinstance(formula, dict) or formula.get('formula_enabled') is not True:
        raise ValueError('framing nail usage formula is off (formula_enabled is not true)')
    measured = measured or {}
    counts = counts or {}
    if re.search(r'\bdecks?\b|\bporch(?:es)?\b', raw or '', re.I):
        raise ValueError('deck / porch joist and decking counts are not in the takeoff; count on site')
    if counts.get('fallback'):
        raise ValueError(
            f'fallback framing: {counts.get("studs")} studs + {counts.get("plates")} plates known, '
            'but no wall lf and no approved nails-per-plate rate; count on site')
    total = Decimal(0)
    counted = False
    wall_lf = nonnegative(counts.get('wall_lf'))
    if counts.get('wall_lf') is not None and wall_lf is None:
        raise ValueError('wall lf is not a finite measurement')
    if wall_lf:
        studs = _whole(counts.get('studs'), 'stud count')
        doors = _whole(counts.get('doors', 0), 'door count')
        every = positive(formula.get('top_plate_splice_every_ft'))
        if every is None:
            raise ValueError('framing nail top-plate splice length missing')
        splices = max(0, math.ceil(wall_lf / every) - 1)
        lf_rate = _formula_rate(formula, 'per_wall_lf_slab' if counts.get('on_slab') else 'per_wall_lf_wood')
        total += (_formula_rate(formula, 'nails_per_stud') * studs + lf_rate * wall_lf
                  + _formula_rate(formula, 'per_door_header') * doors
                  + _formula_rate(formula, 'per_top_plate_splice') * splices)
        counted = True
    runs = measured.get('step_runs') or []
    if re.search(r'\bsteps?\b', raw or '', re.I) and not runs:
        raise ValueError('steps need a stair run with stringers, tread_boards and riser_boards')
    for n, run in enumerate(runs, 1):
        stringers = _whole(run.get('stringers'), f'stair run {n} stringers')
        boards = _whole(run.get('tread_boards'), f'stair run {n} tread_boards') + _whole(run.get('riser_boards'), f'stair run {n} riser_boards')
        if not stringers or not boards:
            raise ValueError(f'stair run {n} needs stringers and boards')
        total += _formula_rate(formula, 'per_stair_board_per_stringer') * boards * stringers
        counted = True
    if not counted:
        raise ValueError('measured framing counts missing (wall lf and studs, or stair boards and stringers)')
    waste = _formula_rate(formula, 'waste')
    return math.ceil(total * (1 + waste))


def framing_nail_rows(scope, catalog, config, counts, measured=None):
    """One row per job: one family, cheapest covering box(es) by pack_choice, else HOLD.

 A bulk + small mix is still one row. sku_id is the family, qty is 1 lot,
 the price is the exact cents sum, and 'boxes' plus the notes carry the
 box breakdown for the buyer.
 """
    family = framing_nail_family(scope, counts)
    galv = GALV_NOTE if family == GALV_FAMILY else ''
    try:
        small, bulk = nail_family_packs(catalog, family)
    except ValueError as exc:
        return [hold('Paslode framing nails (' + family + ')', str(exc) + ('.' + galv if galv else ''), sku=family)]
    config = config or {}
    try:
        # The shape row names the formula block. Any other rate/basis there holds.
        rule = config.get('shapes', {}).get(shape(scope), {}).get('framing_nails') or {}
        if rule.get('rate') != 'framing_nails_formula' or rule.get('basis') != 'framing_counts':
            raise ValueError(f'no framing nail rate for {shape(scope)}')
        usage = framing_nail_usage(config.get('framing_nails_formula'), counts, measured, getattr(scope, 'raw', '') or '')
        choices = pack_choice(usage, small, bulk)
    except ValueError as exc:
        pending = hold(small['name'], str(exc) + ('.' + galv if galv else ''), sku=small['id'])
        pending['internet #'] = str(small.get('internet') or '(name only)')
        return [pending]
    note = f'{usage} framing nails (Ed-approved formula, waste included). Cheapest covering box(es).' + galv
    if len(choices) == 1:
        item, qty = choices[0]
        return [item_row(item, qty, note=note)]
    boxes = []
    for item, qty in choices:
        unit = money(Decimal(str(item['last_price'])))
        boxes.append({'sku_id': item['id'], 'model': str(item.get('model') or ''),
                      'internet #': str(item.get('internet') or ''), 'pack_count': int(item['pack_count']),
                      'qty': qty, 'unit_price': f'${unit:.2f}', 'extended': f'${money(unit * qty):.2f}'})
    total = sum((money(Decimal(b['extended'][1:])) for b in boxes), Decimal(0))
    buy = ' + '.join(f'{b["qty"]} x {b["pack_count"]}/box model {b["model"]} (Internet {b["internet #"]}) {b["extended"]}'
                     for b in boxes)
    finish = 'galvanized ring shank' if family == GALV_FAMILY else 'brite smooth shank'
    return [{'qty': 1, 'name': f'Paslode 3 in. x 0.120 30-Degree Paper Tape Framing Nails, {finish} (mixed boxes)',
             'internet #': '(name only)', 'last known HD price': f'${total:.2f}', 'extended': f'${total:.2f}',
             'notes': note + ' Buy: ' + buy + '.', 'sku_id': family, 'billing_group': 'consumables',
             'status': 'ready', 'policy_version': 1, 'boxes': boxes}]


def framing_counts(scope):
    """Takeoff stud and wall counts for the nail formula. Same numbers as the lumber rows."""
    import takeoff_engine
    return takeoff_engine.framing_nail_counts(scope)


def stair_rows(runs, catalog):
    rows = []
    stock = [i for i in catalog.values() if i.get('stock_family') == 'stair-skirt-1x12-primed-fj'
             and positive(i.get('stock_length_ft'))]
    stock.sort(key=lambda i: Decimal(str(i['stock_length_ft'])))
    if not runs:
        return [hold('Stair skirt boards', 'each run needs sides, risers, measured rise/run and tread count', group='skirt')]
    for n, run in enumerate(runs, 1):
        values = {k: positive(run.get(k)) for k in ('risers', 'rise_in', 'run_in', 'tread_count', 'sides')}
        if any(v is None for v in values.values()) or values['sides'] not in (1, 2) or any(values[k] != int(values[k]) for k in ('risers','tread_count')):
            rows.append(hold(f'Stair skirt run {n}', 'missing/invalid sides, risers, rise/run or tread count', group='skirt'))
            continue
        length = math.hypot(float(values['risers'] * values['rise_in']), float(values['tread_count'] * values['run_in'])) / 12 + 1
        item = next((i for i in stock if float(i['stock_length_ft']) >= length), None)
        if item is None:
            rows.append(hold(f'Stair skirt run {n}', f'{length:.3f} ft required; no fitting sku_book stock length', group='skirt'))
        else:
            rows.append(item_row(item, int(values['sides']), group='skirt', note=f'Run {n}: diagonal + 1 ft = {length:.3f} ft; {item["stock_length_ft"]} ft stock.'))
    return rows


def _rate_usage(rule, inputs):
    rate = nonnegative(rule.get('rate'))
    basis = rule.get('basis')
    if basis not in ('job', 'sheet', 'lf') or rate is None:
        return None
    measure = Decimal(1) if basis == 'job' else nonnegative(inputs.get('sheets' if basis == 'sheet' else 'lf'))
    return rate * measure if measure is not None else None


def _coverage_quantity(sku, inputs, config, *, measurement=None, coats=1, waste=Decimal(0)):
    entry = config.get('coverage', {}).get(sku, {})
    coverage = positive(entry.get('value'))
    measure = nonnegative(inputs.get(measurement or entry.get('basis', '')))
    if entry.get('confirmed') is not True or not entry.get('url') or coverage is None:
        raise ValueError('printed coverage awaits Ed confirmation')
    if measure is None:
        raise ValueError(f'measured {measurement or entry.get("basis")} missing')
    return math.ceil(measure * coats * (1 + waste) / coverage)


def _grid_lines(span, module):
    """Grid lines inside a span. Wall angle is both ends when the span divides evenly.

 A border narrower than half a module is widened by dropping one full bay,
 so the cut tile is at least half a tile.
 """
    span = float(span)
    module = float(module)
    if span <= 0:
        return 0
    full = math.floor((span / module) + 1e-9)
    leftover = span - full * module
    if leftover < 1e-6:
        return max(0, full - 1)
    if leftover / 2.0 < module / 2.0 and full > 0:
        full -= 1
    return full + 1


def drop_ceiling_counts(width, length):
    """Armstrong Prelude 2x4 grid for one room. Pieces, not dollars.

 Mains run the long way, 4 ft on center, in 12 ft lengths.
 4 ft tees close those mains every 4 ft. 2 ft tees split each of those
 bays into a 2x4 opening. Wall angle is the perimeter in 12 ft pieces.
 Tiles follow the floor area. One 2x4 tile is 8 sf. A Radar case is 8
 tiles, 64 sf. The count is the smallest case that covers the floor.
 """
    across, along = sorted((float(width), float(length)))
    main_rows = _grid_lines(across, 4)
    slots = main_rows + 1
    tee_rows = _grid_lines(along, 4)
    return {
        'wall_angle': math.ceil((2 * (across + along)) / 12),
        'mains': main_rows * math.ceil(along / 12),
        'tees_4': tee_rows * slots,
        'tees_2': (tee_rows + 1) * slots,
        'tile_cases': math.ceil((across * along) / 64),
    }


def _review_row(item, qty, reason, note):
    return {
        'qty': int(qty), 'name': item['name'],
        'internet #': str(item.get('internet') or '(name only)'),
        'last known HD price': '', 'extended': '',
        'notes': f'review — {reason}. {note}',
        'sku_id': item['id'], 'billing_group': 'consumables',
        'status': 'review', 'policy_version': 1,
    }


def drop_ceiling_material_rows(width, length, catalog, existing=None):
    """Grid and tile from the sku_book. A missing price stays review. No guessed price."""
    counts = drop_ceiling_counts(width, length)
    have = {str(r.get('sku_id') or '') for r in (existing or [])}
    have.update(str(r.get('name') or '') for r in (existing or []))
    specs = (
        ('grid-angle', counts['wall_angle'], '12 ft wall angle. Perimeter divided by 12, round up.'),
        ('grid-main', counts['mains'], '12 ft mains along the long side, 4 ft on center.'),
        ('grid-4', counts['tees_4'], '4 ft tees between the mains, every 4 ft.'),
        ('grid-2', counts['tees_2'], '2 ft tees split each 4 ft bay into a 2x4.'),
        ('radar-tile', counts['tile_cases'], 'Floor area. Case of 8 covers 64 sf. Smallest case that covers.'),
    )
    rows = []
    for sku, qty, note in specs:
        item = catalog.get(sku)
        if not item or qty <= 0 or sku in have or item['name'] in have:
            continue
        if positive(item.get('last_price')) is None:
            reason = 'sku_book price missing'
            rows.append(_review_row(item, qty, reason, note))
        else:
            rows.append(item_row(item, qty, group='consumables', note=note))
    return rows


def apply_policy(scope, rows, book, *, config=None, inputs=None):
    """Replace legacy guesses on NEW takeoffs only. HOLD rows cannot carry dollars."""
    config = load_config() if config is None else config
    measured = parse_inputs(scope.raw or '')
    measured.update(inputs or {})
    catalog = {i['id']: i for i in book.get('items', [])}
    by_name = {i['name']: i for i in catalog.values()}
    rules = config.get('shapes', {}).get(shape(scope), {})
    paint_only = is_paint_only_job(scope.raw)
    keep, requests, truck = [], {}, []
    for original in rows:
        row = dict(original)
        item = catalog.get(row.get('sku_id')) or by_name.get(row.get('name'), {})
        name = str(row.get('name') or '')
        if never_billed(name):
            truck.append(name + ' — from inventory; covered by materials markup')
            if 'caulk' in name.lower():
                requests[CAULK] = 'caulk'
            continue
        cat = _category(item, name)
        if str(row.get('sku_id') or '') in FRAMING_NAIL_FAMILIES:
            cat = 'framing_nails'  # family-level HOLD row from framing_nail_rows
        if cat:
            key = item.get('id') or cat
            if cat == 'paint':
                continue
            if cat == 'framing_nails': key = _FRAMING_NAILS
            if cat == 'finish_nails': key = FINISH
            if cat == 'caulk': key = CAULK
            requests[key] = cat
        else:
            keep.append(row)
    # Ed (Nov 29 2026, ): "Drop the nails." scope.framing (the rough-basement default, "gut to studs")
    # asks for framing nails only when the job names framing or the takeoff buys studs or plates.
    import takeoff_engine as _te_frames

    if ((scope.framing and not _te_frames.frames_nothing(scope, [r.get('sku_id') for r in rows]))
            or exterior_framing_request(scope)):
        requests[_FRAMING_NAILS] = 'framing_nails'
    # caulk shops as single tubes whenever caulk or paint is named, on every shape
    # (a close-in that names caulk shops it too).
    # caulk shops whenever caulk or paint is named. Painter's caulk (DAP) for what gets painted;
    # silicone (GE, Ed ) for tile and wet surfaces. A takeoff caulk row (doors, patch) still asks too.
    raw_text = scope.raw or ''
    wet = _wet_sealing(raw_text)
    if heavy_caulk_named(raw_text) and PAINT_CAULK_CASE in catalog:
        # a really big caulk job ("major caulk", "recaulk all trim") shops the Alex Painter's 12-pack.
        requests.pop(CAULK, None)
        requests[PAINT_CAULK_CASE] = 'caulk_case'
    elif scope.paint or (_CAULK_WORD.search(raw_text) and not wet):
        requests.setdefault(CAULK, 'caulk')
    elif wet and CAULK in requests and not _painted_trim_named(raw_text):
        requests.pop(CAULK)  # caulk on a wet-surface-only job is silicone, not painter's caulk
    if wet and SILICONE in catalog:
        requests[SILICONE] = 'silicone'
    caulk_only = False
    try:
        from takeoff_engine import is_caulk_only_job
        caulk_only = is_caulk_only_job(scope.raw or '')
    except ImportError:  # pragma: no cover
        pass
    #a caulk-only scope ("recaulk all trim") nails nothing, so no finish-nail row.
    if not paint_only and not caulk_only and (scope.baseboard or scope.doors or re.search(r'\bskirt|\btrim\b|\bcasing\b', scope.raw, re.I)):
        requests[FINISH] = 'finish_nails'
    positive_scope = re.sub(r'\b(?:no|without)\s+(?:new\s+)?(?:drywall|sheetrock|wallboard|patching)\b', '', scope.raw, flags=re.I)
    # "access-hole patching by others" / "access holes patched by others" is not our drywall.
    positive_scope = re.sub(r'\bpatch(?:es|ed|ing)?\b[^.;\n]{0,30}\bby\s+others\b', '', positive_scope, flags=re.I)
    new_drywall = bool(re.search(r'\b(?:drywall|sheetrock|wallboard)\b|\bpatch(?:es|ing)?\b|\b(?:full\s+)?close[ -]in\b', positive_scope, re.I))
    primer_requested = new_drywall or (scope.paint and bool(re.search(r'\bprime\b|\bprimer\b', positive_scope, re.I)))
    # A legacy inferred drywall flag on a fan/trim job is not new drywall scope.
    supplied_paint = bool(re.search(r'(?:owner|customer)[- ]suppl(?:ies|ied|y).{0,30}\bpaint\b|\bpaint\b.{0,30}(?:owner|customer)[- ]suppl', scope.raw, re.I))
    supplied_primer = bool(re.search(r'(?:owner|customer)[- ]suppl(?:ies|ied|y).{0,40}\bprimer\b|\bprimer\b.{0,30}(?:owner|customer)[- ]suppl', scope.raw, re.I))
    if primer_requested and not supplied_primer:
        requests[PRIMER] = 'primer'
    if scope.paint and not supplied_paint:
        # Area must be explicit. A missing surface measurement gets a HOLD, not a gallon.
        wall_named = bool(re.search(r'\bwall(?:s)?\b', scope.raw, re.I))
        trim_named = bool(re.search(r'\btrim\b|\bdoor(?:s)?\b|\bskirt', scope.raw, re.I))
        if wall_named or not trim_named or 'wall_paint_sf' in measured:
            requests[WALL_PAINT] = 'wall_paint'
        if trim_named or 'trim_paint_sf' in measured:
            requests[TRIM_PAINT] = 'trim_paint'
        if scope.paint and ceiling_is_named(scope.raw or '') and not job_has_drop_ceiling(scope.raw or ''):
            ceiling = hold('Ceiling paint', '1 minimum; no Ed-confirmed ceiling product and coverage', group='paint')
            ceiling['qty'] = 1  # never qty 0
            keep.append(ceiling)
    added = []
    for key, cat in requests.items():
        if key == _FRAMING_NAILS:
            added.extend(framing_nail_rows(scope, catalog, config, framing_counts(scope), measured))
            continue
        item = catalog.get(key)
        if not item:
            added.append(hold(key, 'SKU absent from book'))
            continue
        stock = catalog.get(item.get('truck_stock_id'))
        if stock or item.get('truck_stock'):
            inventory = stock or item
            truck.append(f'{inventory["id"]} — {inventory["name"]} — from inventory; usage subject to HOLD review')
        try:
            if cat in ('primer','wall_paint','trim_paint'):
                field = {'primer':'drywall_sf','wall_paint':'wall_paint_sf','trim_paint':'trim_paint_sf'}[cat]
                qty = _coverage_quantity(key, measured, config, measurement=field, coats=1 if cat == 'primer' else 2, waste=Decimal('.10'))
                if qty:
                    bulk = catalog.get(item.get('bulk_paint_id'))
                    if bulk:
                        # Explicit existing container size, NOT legacy pack_count=1 (one pail).
                        family = 'coating:' + key
                        small_pack = dict(item, pack_family=family, pack_count=item.get('container_gallons',1))
                        bulk_pack = dict(bulk, pack_family=family, pack_count=bulk.get('container_gallons'))
                        choices = pack_choice(qty, small_pack, bulk_pack)
                    else:
                        choices = [(item, qty)]
                    added.extend(item_row(i, n, group='paint', note='Confirmed coverage; '+ ('1 coat' if cat == 'primer' else '2 coats') + ' +10% waste. Cheapest covering priced container(s).') for i,n in choices)
            elif cat == 'caulk':
                # tubes = trim lf / 55 plus 1-2 for a kitchen / bath, all GE single tubes (never a
                # 12-pack, whatever the count). An explicit caulk_lf wins over the trim lf.
                lf = nonnegative(measured.get('caulk_lf'))
                if lf is None:
                    lf = caulk_trim_lf(scope)
                if lf:
                    tubes = max(1, math.ceil(Decimal(str(lf)) / CAULK_LF_PER_TUBE))
                    note = f"Painter's caulk: {float(lf):g} lf trim / {CAULK_LF_PER_TUBE} lf per tube = {tubes} single tube(s)."
                elif scope.paint:
                    # a typical paint job is about a tube or less per average-sized room.
                    tubes = paint_room_count(scope.raw)
                    note = f"Painter's caulk: about 1 tube per average room x {tubes} room(s) = {tubes} single tube(s)."
                else:
                    raise ValueError('no baseboard, casing or window trim lf to caulk (give the lf)')
                added.append(item_row(item, tubes, note=note))
            elif cat == 'caulk_case':
                # Paint job: whole 12-packs for the trim lf (55 lf per tube), at least one case. Never qty 0.
                lf = nonnegative(measured.get('caulk_lf'))
                if lf is None:
                    lf = caulk_trim_lf(scope)
                tubes = math.ceil(Decimal(str(lf)) / CAULK_LF_PER_TUBE) if lf else 0
                per_case = int(item.get('pack_count') or 12)
                cases = max(1, math.ceil(Decimal(tubes) / per_case))
                basis = f'{float(lf):g} lf trim / {CAULK_LF_PER_TUBE} lf per tube = {tubes} tube(s)' if lf else 'no trim lf given'
                added.append(item_row(item, cases, note=f"Big caulk job (Ed): painter's caulk 12-pack. {basis}; {cases} case(s) of {per_case}."))
            elif cat == 'silicone':
                # Tile and wet surfaces: 1-2 GE single tubes for the kitchen / bath; each shower door
                # adds a tube.
                base = max(1, silicone_tubes(scope.raw))
                doors = shower_door_count(scope.raw)
                tubes = base + doors
                note = f'Silicone for tile / wet surfaces: {base} for the kitchen / bath'
                if doors:
                    note += f' + {doors} for the shower door(s)'
                added.append(item_row(item, tubes, note=note + f' = {tubes} single tube(s).'))
            elif cat in ('mud','tape'):
                qty = _coverage_quantity(key, measured, config, measurement='drywall_sf' if cat == 'mud' else None)
                if qty:
                    added.append(item_row(item, qty))
            elif cat == 'bead':
                length = nonnegative(measured.get('corner_lf'))
                # Length is a fact in the named stock SKU, not an allowance by house size.
                stock_length = {'corner-bead-8': 8, 'dw-corner-bead-metal-10ft-202353203': 10}.get(key)
                if length is None or not stock_length:
                    raise ValueError('measured outside-corner lf missing')
                if length: added.append(item_row(item, math.ceil(length / stock_length)))
            else:
                rule = rules.get(cat, {})
                if cat == 'other_fasteners': rule = rule.get(key, {})
                usage = _rate_usage(rule, measured)
                if usage is None:
                    raise ValueError(f'Ed usage rate/basis or measured quantity missing ({shape(scope)})')
                if not usage:
                    continue
                if rule.get('units') == 'pieces':
                    if positive(item.get('pack_count')) is None or Decimal(str(item['pack_count'])) <= 1:
                        raise ValueError('individual-piece pack count unconfirmed (legacy 1 means a retail pack)')
                    stock = catalog.get(item.get('truck_stock_id'))
                    choices = pack_choice(usage, item, stock)
                    added.extend(item_row(i, qty, note=f'{usage} pieces needed; job-size billing. Leftovers to truck.') for i,qty in choices)
                    if stock or item.get('truck_stock'):
                        inventory = stock or item
                        truck.append(f'{inventory["id"]} — {inventory["name"]} — from inventory ({usage} pieces)')
                elif rule.get('units') == 'retail packs':
                    added.append(item_row(item, math.ceil(usage), note='Ed-confirmed retail-pack usage rate.'))
                else:
                    raise ValueError('usage units unconfirmed')
        except ValueError as exc:
            pending = hold(item['name'], str(exc), sku=key, group='paint' if cat in ('primer','wall_paint','trim_paint') else 'consumables')
            pending['internet #'] = str(item.get('internet') or '(name only)')
            if cat == 'caulk':
                # a caulk row never shows qty 0. One single tube is the smallest covering
                # pack; the row stays a $N HOLD until the printed coverage and the caulk lf are confirmed.
                pending['qty'] = 1
                pending['notes'] = 'HOLD — 1 tube minimum; ' + str(exc)
            elif _is_paint_supply(cat, item.get('name') or ''):
                # paint, primer, drop cloth and tape never show qty 0. One is the minimum; the row
                # stays a $N HOLD until the usage rate or printed coverage is confirmed.
                pending['qty'] = 1
                pending['notes'] = 'HOLD — 1 minimum; ' + str(exc)
            added.append(pending)
    if re.search(r'\bskirt', scope.raw, re.I):
        added.extend(stair_rows(measured.get('stair_runs'), catalog))
    if job_has_drop_ceiling(scope.raw or ''):
        room = drop_ceiling_room(scope.raw or '')
        if room:
            added.extend(drop_ceiling_material_rows(room[0], room[1], catalog, keep + added))
    result = keep + added
    holds = [r['notes'] + ' — ' + r['name'] for r in result if r.get('status') == 'HOLD']
    return {'rows': result, 'inventory': list(dict.fromkeys(truck)), 'holds': holds, 'version': 1}


def customer_rollup(rows, percent=15):
    """One customer line, no SKU details and no extra supplies percentage.

 A HOLD line carries $N into the sell price. Ready dollars that share that
 line stay off the quote until every consumable on it is ready. A separate
 ready line still prices.
 """
    # Rows covered by a package line (rewire / panel, round 4) never bill on their own.
    consumables = [r for r in rows if r.get('billing_group') == 'consumables' and not r.get('covered_by_package')]
    held = any(r.get('status') == 'HOLD' for r in consumables)
    if held:
        base = Decimal(0)
    else:
        base = sum((Decimal(str(r['extended']).replace('$','').replace(',',''))
                    for r in consumables if r.get('status') == 'ready' and r.get('extended')), Decimal(0))
    markup = nonnegative(percent)
    if markup is None or markup > 25:
        raise ValueError('materials markup must be 0–25%')
    total = money(base * (1 + markup / 100))
    if not base and not held:
        return None
    return {'description': ROLLUP, 'quantity': 1, 'unit': 'job', 'unit_price': float(total),
            'total': float(total), 'material': True, 'material_base': str(base),
            'status': 'HOLD' if held else 'ready', 'notes': 'HOLD — usage/coverage confirmation needed' if held else ''}


def holds_after_paint_allowance(holds, items):
    """: the Shop holds that still block Create estimate.

 keeps the Paint & supplies allowance on the quote while the itemized paint material line is
 HOLD. The allowance is the customer's paint material, so the Shop's paint-supply holds (paint coverage, painter's
 tape, drop cloth, primer) are covered by it and do not block the estimate. Every other hold still does, and with no
 allowance on the board every hold stays.
 """
    holds = [str(h) for h in (holds or [])]
    has_allowance = any(re.search(r'paint\s*&\s*supplies|paint materials', str((r or {}).get('description', '')), re.I)
                        and float((r or {}).get('total') or 0) > 0 for r in (items or []))
    if not has_allowance:
        return holds
    return [h for h in holds if not _PAINT_SUPPLY_RE.search(h)]


PAINT_COVERED_NOTE = 'Covered by the Paint & supplies line.'
_PAINT_ROW_RE = re.compile(r'promar|ceiling\s+paint|paint\s+kit', re.I)


def _has_paint_allowance(items):
    return any(re.search(r'paint\s*&\s*supplies|paint materials', str((r or {}).get('description', '')), re.I)
               and float((r or {}).get('total') or 0) > 0 for r in (items or []))


def rows_after_paint_allowance(rows, items):
    """ the Shop takeoff of a paint job whose quote has the Paint & supplies allowance.

 The Shop tab still showed the paint, tape and drop cloth rows as HOLD though the allowance covers them. Those rows keep their product, SKU and quantity; the HOLD status and note are replaced by
 PAINT_COVERED_NOTE. A row that is not a paint supply, and every row when the allowance is not on the board, is
 returned as it is. Returns (rows, how many were covered). Display only: no price or quantity changes."""
    rows = [dict(r) for r in (rows or []) if isinstance(r, dict)]
    if not _has_paint_allowance(items):
        return rows, 0
    covered = 0
    for row in rows:
        name = str(row.get('name') or '')
        note = str(row.get('notes') or '')
        if note == PAINT_COVERED_NOTE:      # already marked on an earlier draw of the Shop tab
            covered += 1
            continue
        held = str(row.get('status') or '').upper() == 'HOLD' or note.lstrip().upper().startswith('HOLD')
        if held and (row.get('billing_group') == 'paint' or _PAINT_SUPPLY_RE.search(name) or _PAINT_ROW_RE.search(name)):
            row['notes'] = PAINT_COVERED_NOTE
            if str(row.get('status') or '').upper() == 'HOLD':
                row['status'] = 'covered'
            covered += 1
    return rows, covered


CONFIRM_PREFIX = 'Confirm before buying — '


def confirm_before_buying(rows):
    """ (11:17 AM ET, card ): "HOLD rows print on the Shop sheet as 'confirm before
 buying'." Each HOLD row keeps its name, SKU and quantity; its note starts with CONFIRM_PREFIX in place of
 "HOLD — ". Rows covered by the paint allowance (PAINT_COVERED_NOTE) and rows that are not on HOLD are returned as
 they are. Returns (rows, how many are on HOLD). Display and print only: no price, quantity or status changes."""
    rows = [dict(r) for r in (rows or []) if isinstance(r, dict)]
    count = 0
    for row in rows:
        if str(row.get('status') or '').upper() != 'HOLD':
            continue
        count += 1
        note = ' '.join(str(row.get('notes') or '').split())
        if not note.startswith(CONFIRM_PREFIX):
            row['notes'] = CONFIRM_PREFIX + re.sub(r'^HOLD\s*[—-]\s*', '', note)
    return rows, count


def confirm_count_line(count):
    return f'Confirm before buying: {int(count)} row(s) on HOLD need usage/coverage or a measurement.'


def quote_rows(items, policy_rows, percent=15):
    """Called only during an explicit new Build. Saved boards never come here."""
    names = {ROLLUP, 'Paint & primer (materials)', 'Stair skirt boards (materials)'}

    def group_line(group, name):
        members = [dict(r, billing_group='consumables') for r in policy_rows
                   if r.get('billing_group') == group and not r.get('covered_by_package')]
        line = customer_rollup(members, percent)
        if line:
            line['description'] = name
        return line

    def is_allowance(row):
        return bool(re.search(r'paint\s*&\s*supplies|paint materials', str(row.get('description', '')), re.I))

    paint_line = group_line('paint', 'Paint & primer (materials)')
    #the legacy "Paint & supplies" allowance stays on the quote while the
    # itemized paint material line is HOLD. It is replaced (never stacked) only once a priced
    # paint line takes its place.
    paint_priced = bool(paint_line) and paint_line.get('status') == 'ready' and float(paint_line.get('total') or 0) > 0
    has_allowance = any(is_allowance(r) for r in items if r.get('description') not in names)
    clean = [dict(r) for r in items if r.get('description') not in names
             and not (paint_priced and is_allowance(r))]
    rollup = customer_rollup(policy_rows, percent)
    if rollup:
        clean.append(rollup)
    if paint_line and (paint_priced or not has_allowance):
        clean.append(paint_line)
    skirt_line = group_line('skirt', 'Stair skirt boards (materials)')
    if skirt_line:
        clean.append(skirt_line)
    return clean
