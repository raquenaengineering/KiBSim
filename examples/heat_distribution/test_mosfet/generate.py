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

Edit the base project (or the variant table below) and run the script again; the UUIDs are
derived from the base, so regenerating gives the same files for the same input.
"""
import argparse
import copy
import json
import re
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = HERE / "base" / "test_mosfet_base"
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

# Board layout: 2 columns x 4 rows of 60 x 20 mm tiles, 10 mm apart
PCB_PITCH = (70.0, 30.0)
PCB_COLUMNS = 2
# Schematic layout: 4 columns x 2 rows (multiples of the 1.27 mm grid)
SCH_PITCH = (63.5, 88.9)
SCH_COLUMNS = 4

# Base board geometry used by the variants (base coordinates, mm)
BOARD = (30.0, 30.0, 90.0, 50.0)          # Edge.Cuts rectangle
J1_GND = (47.65, 43.6)                    # J1 pin 1 (GND)
J1_24V = (47.65, 36.4)                    # J1 pin 2 (+24V)
J2_24V = (73.35, 36.4)                    # J2 pin 1 (+24V)
J2_RET = (73.35, 43.6)                    # J2 pin 2 (LOAD_N)
Q1_DRAIN = (64.85, 43.85)                 # Q1 pad 5 (drain), 4.55 x 4.41 mm
GND_5MM_Y = 42.8                          # 5 mm GND track: kept 0.2 mm off Q1's gate pad
GND_5MM_END = 58.9


# ---------------------------------------------------------------- s-expressions

def parse(text):
    tokens = re.findall(r'"(?:[^"\\]|\\.)*"|[()]|[^\s()"]+', text)
    stack = [[]]
    for t in tokens:
        if t == "(":
            stack.append([])
        elif t == ")":
            node = stack.pop()
            stack[-1].append(node)
        else:
            stack[-1].append(t)
    return stack[0][0]


def dump(node, depth=0):
    out = "(" + str(node[0])
    seen_list = False
    for c in node[1:]:
        if isinstance(c, list):
            seen_list = True
            out += "\n" + "\t" * (depth + 1) + dump(c, depth + 1)
        elif seen_list:
            out += "\n" + "\t" * (depth + 1) + c
        else:
            out += " " + c
    if seen_list:
        out += "\n" + "\t" * depth
    return out + ")"


def q(s):
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def uq(a):
    return a[1:-1].replace('\\"', '"').replace("\\\\", "\\") if a.startswith('"') else a


def num(v):
    s = f"{v:.4f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def head(node):
    return node[0] if isinstance(node, list) and node else None


def child(node, name):
    return next((c for c in node[1:] if head(c) == name), None)


def walk(node):
    yield node
    for c in node[1:]:
        if isinstance(c, list):
            yield from walk(c)


def new_id(key):
    return str(uuid.uuid5(UUID_NS, key))


def remap_uuids(node, k):
    for n in walk(node):
        if head(n) == "uuid":
            n[1] = q(new_id(f"{k}:{uq(n[1])}"))


def shift(node, dx, dy, heads=("at", "start", "end", "xy", "center", "mid")):
    for n in walk(node):
        if head(n) in heads and len(n) >= 3:
            n[1] = num(float(n[1]) + dx)
            n[2] = num(float(n[2]) + dy)


def new_ref(ref, k):
    m = re.match(r"(#?[A-Za-z_]+)(\d+)$", ref)
    return f"{m.group(1)}{k}{int(m.group(2)):02d}" if m else f"{ref}_{k}"


def net_map(k):
    return {"+24V": f"+24V_{k}", "GND": f"GND_{k}", "LOAD_N": f"LOAD_N_{k}", "TRIG": f"TRIG_{k}",
            "Net-(Q1-G)": f"Net-(Q{k}01-G)"}


# ---------------------------------------------------------------- schematic

SCH_HEADER = {"version", "generator", "generator_version", "uuid", "paper", "title_block", "lib_symbols"}
SCH_FOOTER = {"sheet_instances", "symbol_instances", "embedded_fonts"}


def build_schematic(base):
    root = parse(base.read_text(encoding="utf-8"))
    root_uuid = uq(child(root, "uuid")[1])
    header = [c for c in root[1:] if head(c) in SCH_HEADER]
    footer = [c for c in root[1:] if head(c) in SCH_FOOTER]
    items = [c for c in root[1:] if head(c) not in SCH_HEADER | SCH_FOOTER]
    out = ["kicad_sch"] + header
    for k in VARIANTS:
        col, row = (k - 1) % SCH_COLUMNS, (k - 1) // SCH_COLUMNS
        nets = net_map(k)
        for item in copy.deepcopy(items):
            shift(item, col * SCH_PITCH[0], row * SCH_PITCH[1])
            remap_uuids(item, k)
            h = head(item)
            if h == "text" and uq(item[1]).rstrip(":").lower() == "original":
                item[1] = q(f"Test {k:02d}: {VARIANTS[k]}")
            elif h in ("global_label", "label"):
                item[1] = q(nets.get(uq(item[1]), uq(item[1])))
            elif h == "symbol":
                is_power = uq(child(item, "lib_id")[1]).startswith("power:")
                for n in walk(item):
                    if head(n) == "property" and uq(n[1]) == "Reference":
                        n[2] = q(new_ref(uq(n[2]), k))
                    elif head(n) == "property" and uq(n[1]) == "Value" and is_power:
                        n[2] = q(nets.get(uq(n[2]), uq(n[2])))
                    elif head(n) == "project":
                        n[1] = q(NAME)
                    elif head(n) == "path" and n is not item:
                        n[1] = q("/" + root_uuid)
                    elif head(n) == "reference":
                        n[1] = q(new_ref(uq(n[1]), k))
            out.append(item)
    out += footer
    return out


# ---------------------------------------------------------------- board

PCB_HEADER = {"version", "generator", "generator_version", "general", "paper", "title_block", "layers",
              "setup", "property", "net"}
PCB_DROP = {"dimension"}


class Tile:
    """The base board's items for one copy, edited in base coordinates."""

    def __init__(self, k, items):
        self.k = k
        self.items = items
        self.n_new = 0

    def _id(self):
        self.n_new += 1
        return q(new_id(f"{self.k}:new:{self.n_new}"))

    def segments(self, net=None, layer=None):
        return [i for i in self.items if head(i) == "segment"
                and (net is None or uq(child(i, "net")[1]) == net)
                and (layer is None or uq(child(i, "layer")[1]) == layer)]

    def remove(self, items):
        ids = {id(i) for i in items}
        self.items = [i for i in self.items if id(i) not in ids]

    def track(self, pts, width, layer, net):
        for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
            self.items.append(["segment", ["start", num(x1), num(y1)], ["end", num(x2), num(y2)],
                               ["width", num(width)], ["layer", q(layer)], ["net", q(net)], ["uuid", self._id()]])

    def via(self, x, y, net, size=0.6, drill=0.3):
        self.items.append(["via", ["at", num(x), num(y)], ["size", num(size)], ["drill", num(drill)],
                           ["layers", '"F.Cu"', '"B.Cu"'], ["net", q(net)], ["uuid", self._id()]])

    def zone(self, net, layer, rect, priority=0):
        x0, y0, x1, y1 = rect
        pts = ["pts"] + [["xy", num(x), num(y)] for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
        self.items.append([
            "zone", ["net", q(net)], ["layer", q(layer)], ["uuid", self._id()], ["name", q(f"{net} {layer}")],
            ["hatch", "edge", "0.5"], ["priority", str(priority)],
            ["connect_pads", "yes", ["clearance", "0.3"]],          # solid: no thermal reliefs
            ["min_thickness", "0.25"], ["filled_areas_thickness", "no"],
            ["fill", ["thermal_gap", "0.5"], ["thermal_bridge_width", "0.5"], ["island_removal_mode", "0"]],
            ["polygon", pts]])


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


def build_board(base, symbol_ids):
    root = parse(base.read_text(encoding="utf-8"))
    header = [c for c in root[1:] if head(c) in PCB_HEADER]
    footer = [c for c in root[1:] if head(c) == "embedded_fonts"]
    items = [c for c in root[1:] if head(c) not in PCB_HEADER | PCB_DROP | {"embedded_fonts"}]
    out = ["kicad_pcb"] + header
    for k in VARIANTS:
        col, row = (k - 1) % PCB_COLUMNS, (k - 1) // PCB_COLUMNS
        dx, dy = col * PCB_PITCH[0], row * PCB_PITCH[1]
        t = Tile(k, copy.deepcopy(items))
        apply_variant(t)
        nets = net_map(k)
        for item in t.items:
            h = head(item)
            if h == "footprint":
                at = child(item, "at")
                at[1], at[2] = num(float(at[1]) + dx), num(float(at[2]) + dy)
                for n in walk(item):
                    if head(n) == "property" and uq(n[1]) == "Reference":
                        n[2] = q(new_ref(uq(n[2]), k))
                    elif head(n) == "path":
                        n[1] = q("/" + new_id(f"{k}:{uq(n[1]).strip('/')}"))
                    elif head(n) == "sheetfile":
                        n[1] = q(f"{NAME}.kicad_sch")
            else:
                shift(item, dx, dy)
            for n in walk(item):
                if head(n) == "net" and len(n) > 1:
                    n[-1] = q(nets.get(uq(n[-1]), uq(n[-1])))
            remap_uuids(item, k)
            out.append(item)
        x0, y0 = BOARD[0] + dx, BOARD[1] + dy
        out.append(["gr_text", q(f"{k:02d}  {VARIANTS[k]}"), ["at", num(x0), num(y0 - 2.5), "0"],
                    ["layer", '"Cmts.User"'], ["uuid", q(new_id(f"{k}:label"))],
                    ["effects", ["font", ["size", "1.5", "1.5"], ["thickness", "0.2"]], ["justify", "left"]]])
    out += footer
    return out


# ---------------------------------------------------------------- project, KiBSim config

def write_project(base_pro, path):
    pro = json.loads(base_pro.read_text(encoding="utf-8"))
    pro["meta"]["filename"] = path.name
    path.write_text(json.dumps(pro, indent=2) + "\n", encoding="utf-8")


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


# ---------------------------------------------------------------- KiCad CLI

def find_kicad_cli(given=None):
    if given:
        return given
    found = shutil.which("kicad-cli")
    if found:
        return found
    for root in (Path("C:/Program Files/KiCad"), Path("/Applications/KiCad/KiCad.app/Contents/MacOS")):
        if root.is_dir():
            def version(p):        # newest KiCad first: "10.0" after "9.0"
                return [int(x) for x in re.findall(r"\d+", p.parent.parent.name)] or [0]
            cands = sorted(root.glob("*/bin/kicad-cli.exe"), key=version) or sorted(root.glob("kicad-cli"))
            if cands:
                return str(cands[-1])
    return None


def fill_and_check(cli, pcb):
    report = pcb.with_suffix(".drc.rpt")
    subprocess.run([cli, "pcb", "drc", "--refill-zones", "--save-board", "--schematic-parity",
                    "--severity-error", "--output", str(report), str(pcb)], check=True)
    text = report.read_text(encoding="utf-8")
    report.unlink()
    return text


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--no-fill", action="store_true", help="do not fill the zones / run DRC with kicad-cli")
    ap.add_argument("--kicad-cli", help="path of kicad-cli (default: found on PATH or in the KiCad install)")
    args = ap.parse_args()

    sch = build_schematic(BASE.with_suffix(".kicad_sch"))
    (HERE / f"{NAME}.kicad_sch").write_text(dump(sch) + "\n", encoding="utf-8")
    pcb_path = HERE / f"{NAME}.kicad_pcb"
    pcb_path.write_text(dump(build_board(BASE.with_suffix(".kicad_pcb"), None)) + "\n", encoding="utf-8")
    write_project(BASE.with_suffix(".kicad_pro"), HERE / f"{NAME}.kicad_pro")
    (HERE / f"{NAME}.kibsim.json").write_text(json.dumps(kibsim_config(), indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {NAME}.kicad_pro / .kicad_sch / .kicad_pcb / .kibsim.json ({len(VARIANTS)} copies)")

    if args.no_fill:
        print("Zones not filled: open the board in KiCad and press B (Edit > Fill All Zones).")
        return 0
    cli = find_kicad_cli(args.kicad_cli)
    if not cli:
        print("kicad-cli not found: zones not filled (press B in KiCad), or pass --kicad-cli.")
        return 1
    text = fill_and_check(cli, pcb_path)
    summary = [l for l in text.splitlines() if l.startswith("** Found")]
    print("Zones filled. DRC (errors):", "; ".join(s.strip("* ") for s in summary))
    clean = all(re.search(r"Found 0 ", s) for s in summary)
    if not clean:
        print(text)
    return 0 if clean else 2


if __name__ == "__main__":
    sys.exit(main())
