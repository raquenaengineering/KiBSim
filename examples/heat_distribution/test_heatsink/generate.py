#!/usr/bin/env python3
"""Generate the `test_heatsink` comparison project from `base/test_heatsink_base`.

The base (`base/test_heatsink_base.*`, its own project in its own folder; the circuit of test_mosfet: J1 in, Q1 low-side switch,
J2 out, 20 A; GND track 5 mm) has HS1, a 100 x 100 mm aluminium block on the bottom, held
with thermal paste, and 16 vias in Q1's drain pad. This script copies it 4 times into one
project, `test_heatsink.kicad_pro`, each copy on its own board outline and with its own nets
(`+24V_2`, `GND_2`, `LOAD_N_2`...):

    01  no heatsink (reference): no planes, no vias
    02  heatsink only: no planes, no vias
    03  heatsink + GND planes on all four layers
    04  as 03 + the vias under Q1's drain pad, onto LOAD_N copper on B.Cu under Q1

The boards are 110 mm apart (centre to centre), so each 100 mm heatsink touches only its own board
and the blocks do not overlap. Each heatsink
gets a courtyard (B.CrtYd) as its real contact face: the 100 x 100 mm block with holes at J1's
and J2's through-hole pads (their leads stick out and they carry three different nets), 1 mm
clear of the pads; KiBSim leaves those holes out of the contact. In the copies without vias the
base's vias under Q1 are removed. All zones connect to pads solidly. R2's GND pad (the gate
pull-down) is joined to Q1's source pin 3 by a 0.3 mm track, as in test_mosfet.

The KiBSim config `test_heatsink.kibsim.json`: per copy +24V_n from J{n}01, 20 A load J{n}02
returning on LOAD_N_n through the series element Q{n}01 (1.2 mOhm, +0.5 %/K) to GND_n; thermal
table Q{n}01 (theta_JB 2.2, Tj max 150, power computed), J{n}01 / J{n}02 0.1 W, HS{n}01 heatsink
(theta_SA 1.5 K/W, theta_CS empty: the default paste, 50 um at 1 W/mK).

Usage:
    python generate.py              # write the project, fill the zones, run DRC
    python generate.py --no-fill    # write only (fill the zones in KiCad: press B)
    python generate.py --out DIR    # write somewhere else

Edit the base project (or the variants below) and run the script again: the same input gives
the same files. The copying itself is in ../kicad_variants.py.
"""
import sys
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from kicad_variants import Tile, VariantProject, child, run, uq  # noqa: E402

NAME = "test_heatsink"
UUID_NS = uuid.UUID("8f3b1a52-4c0e-4e7f-9b1d-6a2c5e7d9f14")

VARIANTS = {
    1: "no heatsink (reference) - no planes, no vias",
    2: "heatsink only - no planes, no vias",
    3: "heatsink + 4 GND planes",
    4: "as 03 + vias under Q1 to LOAD_N copper on B.Cu",
}

BOARD = (30.0, 30.0, 90.0, 50.0)               # Edge.Cuts rectangle of the base
HEATSINK = "HS1"
HEATSINK_RECT = (10.0, -10.0, 110.0, 90.0)     # the 100 x 100 mm block, board coordinates (base)
PAD_CLEARANCE = 1.0                            # holes in the contact face: 1 mm around the pads
# Through-hole pads of the XT60 connectors (base coordinates): ("box" half size | "circle" radius)
THT_PADS = [
    ("box", 47.65, 43.6, 2.05), ("circle", 47.65, 36.4, 2.05), ("circle", 44.0, 40.0, 1.32),    # J1
    ("circle", 41.65, 46.75, 1.1), ("circle", 41.65, 33.25, 1.1),
    ("box", 73.35, 36.4, 2.05), ("circle", 73.35, 43.6, 2.05), ("circle", 77.0, 40.0, 1.32),    # J2
    ("circle", 79.35, 33.25, 1.1), ("circle", 79.35, 46.75, 1.1),
]
LOAD_N_BOTTOM = (61.8, 40.9, 67.6, 46.8)       # LOAD_N copper on B.Cu under Q1's drain pad (copy 04)


def contact_holes():
    """Outlines of the holes in the heatsink's contact face: the pads grown by the clearance,
    merged where they overlap."""
    from shapely.geometry import Point, box
    from shapely.ops import unary_union
    shapes = []
    for kind, x, y, r in THT_PADS:
        base = box(x - r, y - r, x + r, y + r) if kind == "box" else Point(x, y).buffer(r)
        shapes.append(base.buffer(PAD_CLEARANCE, quad_segs=8))
    merged = unary_union(shapes)
    return [list(g.exterior.coords) for g in getattr(merged, "geoms", [merged])]


def apply_variant(t: Tile):
    k = t.k
    # every copy: R2's GND pad (gate pull-down) to Q1's source pin 3
    t.track([(62.525, 47.5), (61.95, 46.925), (61.95, 45.2), (61.2, 44.485)], 0.3, "F.Cu", "GND")
    if k != 4:      # the base's vias in Q1's drain pad only in copy 04
        t.remove(t.vias("LOAD_N"))
    if k == 1:      # the reference: no heatsink
        t.remove([t.footprint(HEATSINK)])
    else:           # the heatsink's real contact face: the block with holes at the connectors' pads
        x0, y0, x1, y1 = HEATSINK_RECT
        t.footprint_poly(HEATSINK, "B.CrtYd", [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)])
        for hole in contact_holes():
            t.footprint_poly(HEATSINK, "B.CrtYd", hole)
    if k >= 3:
        for layer in ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu"):
            t.zone("GND", layer, BOARD, priority=0)
    if k == 4:      # the vias land on LOAD_N copper on the bottom, which the heatsink presses on
        t.zone("LOAD_N", "B.Cu", LOAD_N_BOTTOM, priority=1)


def drop_symbol(k, item):
    """The reference copy has no heatsink symbol either (schematic and board stay in step)."""
    if k != 1 or not isinstance(item, list) or item[0] != "symbol":
        return False
    lib = child(item, "lib_id")
    return lib is not None and uq(lib[1]) == "Mechanical:Heatsink"


def kibsim_config():
    from kibsim.thermal.model import ThermalSettings
    rails, comps = [], []
    for k in VARIANTS:
        rails.append({
            "net_name": f"+24V_{k}", "nominal_voltage": 24.0, "return_net_name": f"GND_{k}",
            "sources": [{"ref_des": f"J{k}01", "pad_names": ["2"], "return_pad_names": ["1"]}],
            "loads": [{"ref_des": f"J{k}02", "total_current": 20.0, "pad_names": ["1"],
                       "distribution_mode": "UNIFORM", "return_pad_names": ["2"], "return_net": f"LOAD_N_{k}"}],
            "child_regulators": [],
            "series_elements": [{"name": f"Q{k}01", "ref_des": f"Q{k}01", "from_net": f"LOAD_N_{k}",
                                 "from_pads": ["5"], "to_net": f"GND_{k}", "to_pads": ["1", "2", "3"],
                                 "resistance_ohm": 0.0012, "temp_coeff": 0.005}],
        })
        comps += [{"ref": f"Q{k}01", "theta_jb": 2.2, "tj_max": 150.0},
                  {"ref": f"J{k}01", "power_w": 0.1}, {"ref": f"J{k}02", "power_w": 0.1}]
        if k != 1:
            comps.append({"ref": f"HS{k}01", "theta_sa": 1.5, "role": "heatsink"})
    return {
        "version": "1.0", "rails": rails,
        "dc": {"scale_range_pct": 5.0, "scale_auto": False, "electrothermal": False},
        "thermal": {"settings": ThermalSettings(grid_mm=0.5).to_dict(),
                    "cooling_preset": "Still air, board horizontal", "components": comps},
    }


def make_project(out_dir):
    return VariantProject(name=NAME, base=HERE / "base" / "test_heatsink_base", out_dir=out_dir, variants=VARIANTS,
                          uuid_ns=UUID_NS, board_rect=BOARD, apply_variant=apply_variant,
                          kibsim_config=kibsim_config, pcb_pitch=(110.0, 110.0), pcb_columns=2,
                          pcb_origin=(0.0, 50.0), pcb_paper="A3", sch_pitch=(88.9, 76.2), sch_columns=2,
                          drop_symbol=drop_symbol)


if __name__ == "__main__":
    run(make_project, __doc__.split("\n")[0], __file__)
