"""Shop-facing names and pricing-method instructions.

Business math stays here in one place so Streamlit, CLI, and API do not drift.
"""

LABEL_FORMULA = "Company rate card"
LABEL_INDEX = "Philadelphia market"
LABEL_BLEND = "Recommended"

FILE_LABEL = {
    "formula": "Formula",
    "index": "Index",
    "blended": "Blended",
}

# General mixed jobs: commodity paint may still sit in the labor unit.
PAINT_IN_LINES = (
    # "Paint material should be separate line item."
    "Painting $/sf and $/door are labor only. Paint, primer, and spackle are the Paint & supplies "
    "line the engine adds. Do not add a second paint line. "
    "Touch / spot / patch / punch paint is not full walls $/sf — "
    "need W×L or “N sf walls” for industry takeoff. "
    "Named drywall punch spots (nail pops / cutouts / N patch spots) on a paint job "
    "use the per-hole card line. A patch-only visit uses Small drywall patch."
)

# Paint/Spackle profile: gallons are the materials line.
PAINT_LABOR_ONLY = (
    "Labor $/sf and $/door are labor only. Paint $ is the Paint & supplies "
    "materials line from sku_book. Do not bury gallons in labor."
)


def formula_instruction(
    day_rate: int = 600, *, paint_labor_only: bool = False, full_home: bool = False
) -> str:
    paint_bit = PAINT_LABOR_ONLY if paint_labor_only else PAINT_IN_LINES
    if full_home:
        return (
            "Pricing instruction: LABOR ONLY for installation work. Use the Full home "
            "rate card as written (packages, living_sf, sized cleanout). "
            "Card midpoint. Nudge ±2% is the only markup. "
            f"Target approximately ${int(day_rate)} net labor profit per day. "
            "Do not underprice labor. Finish fixtures by owner unless a line includes them. "
            "full living for rewire/re-pipe; roof = living÷stories (or explicit roof sf). "
            "Unfinished basement include → add 0.5 × one floor (or 0.5 × stated basement sf). "
            "Finished / future-living basement → add 1.0 × one floor (or full stated basement sf). "
            "Electric-only basement does not bump re-pipe; roof unchanged. "
            "Never use full living sf as roof qty on a multi-story. "
            "Do not invent framing/sheetrock/paint on systems-only jobs. "
            "Haul and dump is one $400 allowance for one pickup load, only with no demo flat and no dumpster. "
            "A basement gut stays unpriced. Do not emit Haul trash, Haul to dump, Trash removal, Remove old, Kitchen dump, or Demolition labor. "
            "Flooring: living sf only for living/whole-house floor product; "
            "bath/kitchen tile/membrane/surround need room sf or HOLD; "
            "prep matches prepped area; finish plumbing/electric living_sf finish lines "
            "only when the job asks for that finish work, not from the shape name alone. "
"Gut / full gut / strip to studs: Heavy cleanout+dumpsters + systems + full close-in — "
"not a fifth shape; do not invent paint/devices/living flooring unless finish is scoped."
"Full home kitchen: no cabinets ask → do not invent cabinet lines. Hang-and-set is one package (box count, else size, else living sf). Crown or light rail adds Cabinet crown and light rail with that package. Finish electric and finish plumbing only when the job says so. Do not price counters. The shape name is finish."
        )
    return (
        "Pricing instruction: LABOR ONLY for installation work. Use the rate card "
        "at midpoint. Nudge ±2% is the only markup. "
        f"Target approximately ${int(day_rate)} net labor profit per day. "
        "Do not underprice labor. Finish fixtures by owner — do not invent a "
        "second paint allowance. "
        + paint_bit
    )


def index_instruction(*, full_home: bool = False) -> str:
    if full_home:
        return (
            "Pricing instruction: LABOR ONLY. Use the PHILADELPHIA MARKET card below "
            "(current Philly contractor labor), including Full-home mirrors: "
            "sized cleanout packages, dumpsters, and living_sf (rewire, roof, re-pipe). "
            "Do NOT use the company shop rate card. "
            "Do NOT apply 2021-era inflation or a +33% adder. "
            "Card midpoint only. "
            "full living for rewire/re-pipe; roof = living÷stories (or explicit roof sf). "
            "Unfinished basement include → add 0.5 × one floor (or 0.5 × stated basement sf). "
            "Finished / future-living basement → add 1.0 × one floor (or full stated basement sf). "
            "Electric-only basement does not bump re-pipe; roof unchanged. "
            "Never use full living sf as roof qty on a multi-story. "
            "Never HOLD for a single-room LxW on package / living_sf / sized-cleanout jobs. "
            "Pick ONE sized cleanout. Do not emit Haul trash, Trash removal, "
            "Haul to dump, Remove old, Kitchen dump, or Demolition labor. "
            "Haul and dump is one $400 allowance for one pickup-truck load, only on "
            "haul, trash, or dump loads with no kitchen or bath demo flat and no dumpster. "
            "A second load is a change. "
            "A dumpster line only when a box is coming, and then no Haul and dump line. "
            "A basement gut stays unpriced. "
            "Finish fixtures by owner unless the job asked to price them. "
            "Flooring: living sf only for living/whole-house floor product; "
            "bath/kitchen tile/membrane/surround need room sf or HOLD; "
            "prep matches prepped area; finish plumbing/electric living_sf finish lines "
            "only when the job asks for that finish work, not from the shape name alone. "
"Gut / full gut / strip to studs: Heavy cleanout+dumpsters + systems + full close-in — "
"not a fifth shape; do not invent paint/devices/living flooring unless finish is scoped."
"Full home kitchen: no cabinets ask → do not invent cabinet lines. Hang-and-set is one package (box count, else size, else living sf). Crown or light rail adds Cabinet crown and light rail with that package. Finish electric and finish plumbing only when the job says so. Do not price counters. The shape name is finish."
        )
    return (
        "Pricing instruction: LABOR ONLY. Use the PHILADELPHIA MARKET card below "
        "(current Philly contractor labor). "
        "Do NOT use the company shop rate card. "
        "Do NOT apply 2021-era inflation or a +33% adder. "
        "Do NOT apply the company +15% method. "
        "Finish fixtures by owner unless the job asked to price them. "
        "Market painting units may include commodity paint the same way — "
        "do not add a paint-can line. "
        "Standalone installs stay on install lines, not packages."
    )
