#!/usr/bin/env python3
"""Generate the `test_mosfet` comparison project from the single circuit in `base/`.

The base project (`base/test_mosfet_base.*`) holds one copy of the circuit: input connector
J1, low-side MOSFET Q1 (with its gate resistors R1, R2) and output connector J2, 20 A from
J1 through the load at J2, back through Q1 to GND. This script copies it 8 times into one
project, `test_mosfet.kicad_pro`, each copy on its own board outline (a panel without tabs,
10 mm apart, so the copies do not heat each other) and with its own nets (`+24V_3`,
`GND_3`, `LOAD_N_3`, ...), and applies one PCB variant per copy. The variants build on each
other:

    01  baseline: no copper planes, GND track 2 mm
    02  GND track 5 mm
    03  + GND plane on F.Cu
    04  + GND plane on B.Cu
    05  + GND planes on In1.Cu and In2.Cu (four GND planes)
    06  + second +24V track on B.Cu
    07  + second LOAD_N track on B.Cu, joined at Q1 by vias in its drain pad; 20 GND vias
          near Q1's source pins and along the GND track to J1
    08  as 07, with the +24V and LOAD_N tracks replaced by filled zones (polygons)

References get the copy number as hundreds digit (copy 3: J301, J302, Q301, R301, R302).
All zones connect to pads solidly (no thermal reliefs: at 20 A the spokes would be the
bottleneck). The KiBSim config `test_mosfet.kibsim.json` is written too: one rail per copy
(+24V_n from J{n}01, 20 A load J{n}02 returning on LOAD_N_n through the series element
Q{n}01 to GND_n) and the thermal table.

Usage:
    python generate.py              # write the project, fill the zones, run DRC
    python generate.py --no-fill    # write only (fill the zones in KiCad: press B)
    python generate.py --out DIR    # write somewhere else

Edit the base project (or the variant table below) and run the script again; the UUIDs are
derived from the base, so regenerating gives the same files for the same input. The copying
itself is in ../kicad_variants.py, shared with the other example generators.
"""
import sys
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from kicad_variants import Tile, VariantProject, child, run  # noqa: E402

NAME = "test_mosfet"
UUID_NS = uuid.UUID("5d0c3f0e-7a51-4b1c-9d7e-2f3c4b5a6e70")

VARIANTS = {
    1: "baseline - no planes, GND track 2 mm",
    2: "GND track 5 mm",
    3: "+ GND plane F.Cu",
    4: "+ GND plane B.Cu",
    5: "+ GND planes In1.Cu, In2.Cu",
    6: "+ second +24V track on B.Cu",
    7: "+ LOAD_N on B.Cu, drain vias, 20 GND vias",
    8: "as 07, +24V and LOAD_N as polygons",
}

# Base board geometry used by the variants (base coordinates, mm)
BOARD = (30.0, 30.0, 90.0, 50.0)          # Edge.Cuts rectangle
J1_GND = (47.65, 43.6)                    # J1 pin 1 (GND)
J1_24V = (47.65, 36.4)                    # J1 pin 2 (+24V)
J2_24V = (73.35, 36.4)                    # J2 pin 1 (+24V)
J2_RET = (73.35, 43.6)                    # J2 pin 2 (LOAD_N)
Q1_DRAIN = (64.85, 43.85)                 # Q1 pad 5 (drain), 4.55 x 4.41 mm
GND_5MM_Y = 42.8                          # 5 mm GND track: kept 0.2 mm off Q1's gate pad
GND_5MM_END = 58.9


def apply_variant(t: Tile):
    k = t.k
    # every copy: connect R2's GND pad (gate pull-down) to Q1's source pin 3 (the base board left
    # it on a via to nowhere: one unconnected item in DRC)
    t.track([(62.525, 47.5), (61.95, 46.925), (61.95, 45.2), (61.2, 44.485)], 0.3, "F.Cu", "GND")
    if k >= 2:  # GND track 5 mm: J1 pin 1 to Q1's source pins (the 2 mm vertical piece on the pins stays)
        t.remove([s for s in t.segments("GND", "F.Cu") if abs(float(child(s, "width")[1]) - 2.0) < 1e-6
                  and abs(float(child(s, "start")[2]) - 43.6) < 1e-6])
        t.track([(J1_GND[0], GND_5MM_Y), (GND_5MM_END, GND_5MM_Y)], 5.0, "F.Cu", "GND")
    planes = []
    if k >= 3:
        planes.append("F.Cu")
    if k >= 4:
        planes.append("B.Cu")
    if k >= 5:
        planes += ["In1.Cu", "In2.Cu"]
    for layer in planes:
        t.zone("GND", layer, BOARD, priority=0)
    if k >= 6:  # second +24V track on B.Cu, same path as on F.Cu
        t.track([J1_24V, J2_24V], 5.0, "B.Cu", "+24V")
    if k >= 7:  # LOAD_N on B.Cu too, joined at Q1's drain pad by 3 x 3 vias
        t.track([(Q1_DRAIN[0], 43.65), (J2_RET[0], 43.65)], 5.0, "B.Cu", "LOAD_N")
        for dx in (-1.2, 0.0, 1.2):
            for dy in (-1.2, 0.0, 1.2):
                t.via(Q1_DRAIN[0] + dx, Q1_DRAIN[1] + dy, "LOAD_N")
        # 20 GND vias: two rows of 9 along the 5 mm GND track, 2 next to Q1's source pins
        for i in range(9):
            for y in (41.2, 44.4):
                t.via(50.5 + i, y, "GND")
        t.via(59.6, 41.95, "GND")
        t.via(59.6, 43.2, "GND")
    if k >= 8:  # tracks -> zones of the same outline (higher priority than the GND planes)
        t.remove(t.segments("+24V"))
        t.remove([s for s in t.segments("LOAD_N")])
        for layer in ("F.Cu", "B.Cu"):
            t.zone("+24V", layer, (J1_24V[0], J1_24V[1] - 2.5, J2_24V[0], J2_24V[1] + 2.5), priority=1)
            t.zone("LOAD_N", layer, (62.6, 41.15, J2_RET[0], 46.15), priority=1)   # from the drain pad's left edge


def kibsim_config():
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
    return {
        "version": "1.0", "rails": rails,
        "dc": {"scale_range_pct": 5.0, "scale_auto": False, "electrothermal": False},
        "thermal": {
            "settings": {"ambient_c": 25.0, "h_conv_top": 8.0, "h_conv_bottom": 4.0, "eps_mask": 0.9,
                         "eps_copper": None, "k_dielectric_xy": 0.8, "k_dielectric_z": 0.3, "k_mask": 0.25,
                         "grid_mm": 0.5, "plating_mm": 0.025, "coupling": True, "max_coupling_iterations": 8,
                         "tolerance_c": 0.1, "loads_dissipate_default": False, "heatsink_contact_k_w": 0.1},
            "cooling_preset": "Still air, board horizontal",
            "components": comps,
        },
    }


def make_project(out_dir):
    return VariantProject(name=NAME, base=HERE / "base" / "test_mosfet_base", out_dir=out_dir, variants=VARIANTS,
                          uuid_ns=UUID_NS, board_rect=BOARD, apply_variant=apply_variant,
                          kibsim_config=kibsim_config, pcb_pitch=(70.0, 30.0), pcb_columns=2,
                          sch_pitch=(63.5, 88.9), sch_columns=4)


if __name__ == "__main__":
    run(make_project, __doc__.split("\n")[0], __file__)
