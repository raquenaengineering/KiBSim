"""Shared code of the example generators (test_mosfet, test_heatsink): copy one KiCad circuit
(schematic + board) several times into one project, each copy on its own board outline with its
own nets and references, and apply a layout variant per copy.

A generator describes its project with a `VariantProject` (base files, copies, layout, net names,
the per-copy board changes) and calls `generate()`. The UUIDs are derived from the base and the
project's namespace, so the same input always gives the same files.

Copy k: references get k as hundreds digit (J1 -> J{k}01), nets the suffix _k (`net_map`), the
board is shifted by its place in the grid. `apply_variant(tile)` edits a copy in base coordinates
(tracks, vias, zones, footprint graphics, removing items) before it is placed.
"""
import argparse
import copy
import json
import re
import shutil
import subprocess
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Optional, Tuple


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


def shift(node, dx, dy, heads=("at", "start", "end", "xy", "center", "mid")):
    for n in walk(node):
        if head(n) in heads and len(n) >= 3:
            n[1] = num(float(n[1]) + dx)
            n[2] = num(float(n[2]) + dy)


def new_ref(ref, k):
    m = re.match(r"(#?[A-Za-z_]+)(\d+)$", ref)
    return f"{m.group(1)}{k}{int(m.group(2)):02d}" if m else f"{ref}_{k}"


def reference_of(item):
    """The Reference of a footprint / schematic symbol item, or ''."""
    for n in walk(item):
        if head(n) == "property" and uq(n[1]) == "Reference":
            return uq(n[2])
    return ""


# ---------------------------------------------------------------- one copy of the board

class Tile:
    """The base board's items for one copy, edited in base coordinates."""

    def __init__(self, project, k, items):
        self.project = project
        self.k = k
        self.items = items
        self.n_new = 0

    def _id(self):
        self.n_new += 1
        return q(self.project.new_id(f"{self.k}:new:{self.n_new}"))

    def segments(self, net=None, layer=None):
        return [i for i in self.items if head(i) == "segment"
                and (net is None or uq(child(i, "net")[1]) == net)
                and (layer is None or uq(child(i, "layer")[1]) == layer)]

    def vias(self, net=None):
        return [i for i in self.items if head(i) == "via" and (net is None or uq(child(i, "net")[1]) == net)]

    def footprint(self, ref):
        return next((i for i in self.items if head(i) == "footprint" and reference_of(i) == ref), None)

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

    def footprint_poly(self, ref, layer, pts_board, width=0.05):
        """Add a closed outline to footprint `ref`, given in board coordinates (converted to the
        footprint's own: KiCad stores graphics relative to its position and rotation, already
        mirrored for a footprint on the back)."""
        import math
        fp = self.footprint(ref)
        at = child(fp, "at")
        x0, y0 = float(at[1]), float(at[2])
        a = math.radians(float(at[3])) if len(at) > 3 else 0.0
        c, s = math.cos(a), math.sin(a)
        local = []
        for x, y in pts_board:            # board = pos + R(-a) local (KiCad: y down) -> local = R(a) (board - pos)
            dx, dy = x - x0, y - y0
            local.append((c * dx - s * dy, s * dx + c * dy))
        fp.append(["fp_poly", ["pts"] + [["xy", num(px), num(py)] for px, py in local],
                   ["stroke", ["width", num(width)], ["type", "solid"]], ["fill", "no"], ["layer", q(layer)],
                   ["uuid", self._id()]])


# ---------------------------------------------------------------- the project

SCH_HEADER = {"version", "generator", "generator_version", "uuid", "paper", "title_block", "lib_symbols"}
SCH_FOOTER = {"sheet_instances", "symbol_instances", "embedded_fonts"}
PCB_HEADER = {"version", "generator", "generator_version", "general", "paper", "title_block", "layers",
              "setup", "property", "net"}
PCB_DROP = {"dimension"}


def default_net_map(k):
    return {"+24V": f"+24V_{k}", "GND": f"GND_{k}", "LOAD_N": f"LOAD_N_{k}", "TRIG": f"TRIG_{k}",
            "Net-(Q1-G)": f"Net-(Q{k}01-G)"}


@dataclass
class VariantProject:
    name: str                                   # output project name
    base: Path                                  # base project path without extension
    out_dir: Path
    variants: Dict[int, str]                    # copy number -> title
    uuid_ns: uuid.UUID
    board_rect: Tuple[float, float, float, float]   # the base board's Edge.Cuts rectangle
    apply_variant: Callable                     # (Tile) -> None, in base coordinates
    kibsim_config: Callable[[], dict]
    pcb_pitch: Tuple[float, float] = (70.0, 30.0)
    pcb_columns: int = 2
    pcb_origin: Tuple[float, float] = (0.0, 0.0)  # extra shift of the whole panel
    sch_pitch: Tuple[float, float] = (63.5, 88.9)  # multiples of 1.27 mm
    sch_columns: int = 4
    net_map: Callable[[int], dict] = default_net_map
    drop_symbol: Callable = lambda k, item: False   # (copy, schematic item) -> leave it out
    pcb_paper: Optional[str] = None             # e.g. "A3" (None: as the base)
    label_offset: float = 2.5                   # copy title above the board (Cmts.User)

    def new_id(self, key):
        return str(uuid.uuid5(self.uuid_ns, key))

    def remap_uuids(self, node, k):
        for n in walk(node):
            if head(n) == "uuid":
                n[1] = q(self.new_id(f"{k}:{uq(n[1])}"))

    # -- schematic

    def build_schematic(self):
        root = parse(self.base.with_suffix(".kicad_sch").read_text(encoding="utf-8"))
        root_uuid = uq(child(root, "uuid")[1])
        header = [c for c in root[1:] if head(c) in SCH_HEADER]
        footer = [c for c in root[1:] if head(c) in SCH_FOOTER]
        items = [c for c in root[1:] if head(c) not in SCH_HEADER | SCH_FOOTER]
        out = ["kicad_sch"] + header
        for k in self.variants:
            col, row = (k - 1) % self.sch_columns, (k - 1) // self.sch_columns
            nets = self.net_map(k)
            for item in copy.deepcopy(items):
                if self.drop_symbol(k, item):
                    continue
                shift(item, col * self.sch_pitch[0], row * self.sch_pitch[1])
                self.remap_uuids(item, k)
                h = head(item)
                if h == "text" and uq(item[1]).rstrip(":").lower() == "original":
                    item[1] = q(f"Test {k:02d}: {self.variants[k]}")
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
                            n[1] = q(self.name)
                        elif head(n) == "path" and n is not item:
                            n[1] = q("/" + root_uuid)
                        elif head(n) == "reference":
                            n[1] = q(new_ref(uq(n[1]), k))
                out.append(item)
        out += footer
        return out

    # -- board

    def build_board(self):
        root = parse(self.base.with_suffix(".kicad_pcb").read_text(encoding="utf-8"))
        header = [c for c in root[1:] if head(c) in PCB_HEADER]
        if self.pcb_paper:
            for c in header:
                if head(c) == "paper":
                    c[1] = q(self.pcb_paper)
        footer = [c for c in root[1:] if head(c) == "embedded_fonts"]
        items = [c for c in root[1:] if head(c) not in PCB_HEADER | PCB_DROP | {"embedded_fonts"}]
        out = ["kicad_pcb"] + header
        for k in self.variants:
            col, row = (k - 1) % self.pcb_columns, (k - 1) // self.pcb_columns
            dx = self.pcb_origin[0] + col * self.pcb_pitch[0]
            dy = self.pcb_origin[1] + row * self.pcb_pitch[1]
            t = Tile(self, k, copy.deepcopy(items))
            self.apply_variant(t)
            nets = self.net_map(k)
            for item in t.items:
                if head(item) == "footprint":
                    at = child(item, "at")
                    at[1], at[2] = num(float(at[1]) + dx), num(float(at[2]) + dy)
                    for n in walk(item):
                        if head(n) == "property" and uq(n[1]) == "Reference":
                            n[2] = q(new_ref(uq(n[2]), k))
                        elif head(n) == "path":
                            n[1] = q("/" + self.new_id(f"{k}:{uq(n[1]).strip('/')}"))
                        elif head(n) == "sheetfile":
                            n[1] = q(f"{self.name}.kicad_sch")
                else:
                    shift(item, dx, dy)
                for n in walk(item):
                    if head(n) == "net" and len(n) > 1:
                        n[-1] = q(nets.get(uq(n[-1]), uq(n[-1])))
                self.remap_uuids(item, k)
                out.append(item)
            x0, y0 = self.board_rect[0] + dx, self.board_rect[1] + dy
            out.append(["gr_text", q(f"{k:02d}  {self.variants[k]}"),
                        ["at", num(x0), num(y0 - self.label_offset), "0"],
                        ["layer", '"Cmts.User"'], ["uuid", q(self.new_id(f"{k}:label"))],
                        ["effects", ["font", ["size", "1.5", "1.5"], ["thickness", "0.2"]], ["justify", "left"]]])
        out += footer
        return out

    # -- files

    def write(self):
        self.out_dir.mkdir(parents=True, exist_ok=True)
        (self.out_dir / f"{self.name}.kicad_sch").write_text(dump(self.build_schematic()) + "\n", encoding="utf-8")
        (self.out_dir / f"{self.name}.kicad_pcb").write_text(dump(self.build_board()) + "\n", encoding="utf-8")
        pro = json.loads(self.base.with_suffix(".kicad_pro").read_text(encoding="utf-8"))
        pro["meta"]["filename"] = f"{self.name}.kicad_pro"
        (self.out_dir / f"{self.name}.kicad_pro").write_text(json.dumps(pro, indent=2) + "\n", encoding="utf-8")
        (self.out_dir / f"{self.name}.kibsim.json").write_text(json.dumps(self.kibsim_config(), indent=2) + "\n",
                                                                encoding="utf-8")
        return self.out_dir / f"{self.name}.kicad_pcb"


# ---------------------------------------------------------------- KiCad CLI and the command line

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
    """Fill the zones (saving the board) and run DRC with schematic parity; the report text."""
    report = pcb.with_suffix(".drc.rpt")
    subprocess.run([cli, "pcb", "drc", "--refill-zones", "--save-board", "--schematic-parity",
                    "--severity-error", "--output", str(report), str(pcb)], check=True)
    text = report.read_text(encoding="utf-8")
    report.unlink()
    return text


def main(make_project: Callable[[Path], VariantProject], description: str, default_out: Path):
    """Command line shared by the generators: write, then fill the zones and check with kicad-cli."""
    ap = argparse.ArgumentParser(description=description)
    ap.add_argument("--no-fill", action="store_true", help="do not fill the zones / run DRC with kicad-cli")
    ap.add_argument("--kicad-cli", help="path of kicad-cli (default: found on PATH or in the KiCad install)")
    ap.add_argument("--out", type=Path, default=default_out, help="output folder (default: the script's)")
    args = ap.parse_args()

    project = make_project(args.out)
    pcb_path = project.write()
    print(f"Wrote {project.name}.kicad_pro / .kicad_sch / .kicad_pcb / .kibsim.json ({len(project.variants)} copies)")
    if args.no_fill:
        print("Zones not filled: open the board in KiCad and press B (Edit > Fill All Zones).")
        return 0
    cli = find_kicad_cli(args.kicad_cli)
    if not cli:
        print("kicad-cli not found: zones not filled (press B in KiCad), or pass --kicad-cli.")
        return 1
    text = fill_and_check(cli, pcb_path)
    summary = [line for line in text.splitlines() if line.startswith("** Found")]
    print("Zones filled. DRC (errors):", "; ".join(s.strip("* ") for s in summary))
    clean = all(re.search(r"Found 0 ", s) for s in summary)
    if not clean:
        print(text)
    return 0 if clean else 2


def run(make_project, description, script_file):
    sys.exit(main(make_project, description, Path(script_file).resolve().parent))
