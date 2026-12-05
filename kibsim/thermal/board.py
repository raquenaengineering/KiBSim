"""Read what the thermal model needs from the KiCad board (IPC API, kipy objects).

* all copper of every net per layer (tracks, arcs, vias, pads, zone fills): heat spreads
  through planes and pours that carry no current in the DC model;
* the board outline (Edge.Cuts) as a polygon;
* plated barrels: vias and through-hole pads (drill, layers);
* solder-mask openings per side: pads with copper on that outer layer, and shapes drawn
  on F.Mask / B.Mask;
* pads and approximate body area of every footprint, and its Thermal_* fields;
* the copper finish (Board Setup), for the emissivity of exposed copper.
"""
import math
import re
from typing import Dict, Optional

import numpy as np
from shapely.geometry import LineString, MultiPolygon, Point, Polygon, box
from shapely.ops import polygonize, unary_union

from kibsim.kicad.extractor import GeometryExtractor, _kicad_polygon_to_shapely, to_mm
from kibsim.kicad.outline import arc_points, extract_board_outline, shape_to_polylines
from kibsim.kicad.padstack import copper_diameter_mm, drill_diameter_mm
from kibsim.thermal.model import ComponentThermal, ThermalBoard

try:
    from kipy.proto.board.board_types_pb2 import BoardLayer
    F_MASK, B_MASK = BoardLayer.BL_F_Mask, BoardLayer.BL_B_Mask
except Exception:     # kipy unavailable (tests): KiCad 10 protobuf values
    F_MASK, B_MASK = 42, 41

# Footprint fields read as thermal data (case-insensitive names); values may carry units
FIELD_MAP = {
    "thermal_p": "power_w",
    "thermal_rthjb": "theta_jb",
    "thermal_rthjc": "theta_jc",
    "thermal_rthcs": "theta_cs",
    "thermal_rthsa": "theta_sa",
    "thermal_t": "fixed_c",
    "thermal_tjmax": "tj_max",
}
ROLE_FIELD = "thermal_role"
_NUMBER = re.compile(r"[-+]?\d+(?:[.,]\d+)?(?:[eE][-+]?\d+)?")


def parse_number(text) -> Optional[float]:
    m = _NUMBER.search(str(text or ""))
    return float(m.group(0).replace(",", ".")) if m else None


def component_from_fields(ref, fields: Dict[str, str]) -> Optional[ComponentThermal]:
    """ComponentThermal from a footprint's Thermal_* fields, None if it has none."""
    values, role = {}, None
    for name, text in fields.items():
        key = name.strip().lower()
        if key in FIELD_MAP:
            v = parse_number(text)
            if v is not None:
                values[FIELD_MAP[key]] = v
        elif key == ROLE_FIELD and str(text).strip():
            role = str(text).strip().lower()
    if not values and role is None:
        return None
    comp = ComponentThermal(ref, **values)
    if role in ("heatsink", "fixed", "component"):
        comp.role = role
    return comp


def outline_polygon(polylines):
    """The board formed by the Edge.Cuts polylines, or None: every separate outline (a panel of
    boards side by side gives a MultiPolygon), with closed outlines inside an outline as cut-outs
    and outlines inside a cut-out as boards again (even-odd nesting)."""
    lines = [LineString(p) for p in polylines if len(p) >= 2]
    if not lines:
        return None
    faces = list(polygonize(unary_union(lines)))
    if not faces:
        return None
    shells = [Polygon(f.exterior) for f in faces]
    boards = []
    for i, f in enumerate(faces):
        pt = f.representative_point()
        depth = sum(1 for j, s in enumerate(shells) if j != i and s.contains(pt))
        if depth % 2 == 0:
            boards.append(f)
    if not boards:
        return max(faces, key=lambda p: p.area)
    return boards[0] if len(boards) == 1 else unary_union(boards)


def _ref_of(gv, fp):
    ref = gv(fp, 'reference', '') or ''
    if not ref:
        text = gv(gv(fp, 'reference_field'), 'text')
        ref = gv(text, 'value', '') or ''
    return ref


def _fields_of(fp):
    out = {}
    try:
        items = fp.texts_and_fields
    except Exception:
        items = []
    for f in items:
        name = getattr(f, 'name', None)
        text = getattr(getattr(f, 'text', None), 'value', None)
        if name and text is not None:
            out[name] = text
    return out


def _pad_net_list(gv, pads):
    out = []
    for pad in pads:
        num = str(gv(pad, 'number', '') or '')
        net = gv(gv(pad, 'net'), 'name', '') or ''
        if num or net:
            out.append((num, net))
    return out


def read_footprints(board):
    """({ref: [(pad number, net)]}, {ref: ComponentThermal from its Thermal_* fields}) – a quick
    read for the completeness check before a run."""
    ex = GeometryExtractor(board)
    gv = ex._get_val
    pad_nets, fields = {}, {}
    for fp in ex._get_board_items('footprints'):
        ref = _ref_of(gv, fp)
        pads = gv(fp, 'pads')
        if pads is None:
            pads = gv(gv(fp, 'definition'), 'pads', []) or []
        pad_nets[ref] = _pad_net_list(gv, pads)
        comp = component_from_fields(ref, _fields_of(fp))
        if comp is not None:
            fields[ref] = comp
    return pad_nets, fields


def footprint_boxes(tb):
    """{ref: [(layer, x0, y0, x1, y1)]}: bounding box of each footprint's pads per copper layer."""
    out = {}
    for ref, plist in tb.pads.items():
        by_layer = {}
        for lid, poly in plist:
            by_layer.setdefault(lid, []).append(poly.bounds)
        out[ref] = [(lid, min(b[0] for b in bs), min(b[1] for b in bs), max(b[2] for b in bs), max(b[3] for b in bs))
                    for lid, bs in by_layer.items()]
    return out


def extract_thermal_board(board, extractor: Optional[GeometryExtractor] = None, log=None):
    """(ThermalBoard, {ref: ComponentThermal from fields}, stack source text)."""
    log = log or (lambda m: None)
    ex = extractor or GeometryExtractor(board)
    gv = ex._get_val
    stackup = ex.get_board_stackup()
    stack = stackup.get("stack") or []
    copper_ids = [e["layer"] for e in stack if e["type"] == "copper"]
    copper_set = set(copper_ids)
    top_cu, bottom_cu = (copper_ids[0], copper_ids[-1]) if copper_ids else (None, None)
    shapes = {lid: [] for lid in copper_ids}

    def xy(v):
        return (to_mm(gv(v, 'x', 0)), to_mm(gv(v, 'y', 0)))

    # tracks and arcs
    for t in ex._get_board_items('tracks'):
        layer = gv(t, 'layer', -1)
        if layer not in copper_set:
            continue
        w = to_mm(gv(t, 'width', 0)) or 0.2
        p0, p1 = xy(gv(t, 'start')), xy(gv(t, 'end'))
        mid = gv(t, 'mid')
        pts = arc_points(p0, xy(mid), p1) if mid is not None else [p0, p1]
        if p0 == p1 and mid is None:
            shapes[layer].append(Point(p0).buffer(w / 2))
        else:
            shapes[layer].append(LineString(pts).buffer(w / 2))

    # vias: copper on their layers, and a plated barrel
    holes = []
    for v in ex._get_board_items('vias'):
        x, y = xy(gv(v, 'position'))
        dia = copper_diameter_mm(v, default=0.6)
        drill = drill_diameter_mm(v, default=0.3)
        layers = gv(v, 'layers')
        if not layers:
            ps = gv(v, 'padstack')
            layers = gv(ps, 'layers') if ps is not None else None
        layers = [l for l in (layers or copper_ids) if l in copper_set] or copper_ids
        for lid in layers:
            shapes[lid].append(Point(x, y).buffer(dia / 2))
        holes.append((x, y, drill, list(layers)))

    # pads: copper, mask openings, through-hole barrels, per-footprint lists
    pads_by_ref, body_area, fields_by_ref, pad_nets = {}, {}, {}, {}
    net_pads, pad_owner = [], []
    for fp in ex._get_board_items('footprints'):
        ref = _ref_of(gv, fp)
        pads = gv(fp, 'pads')
        if pads is None:
            pads = gv(gv(fp, 'definition'), 'pads', []) or []
        pad_nets[ref] = _pad_net_list(gv, pads)
        for pad in pads:
            layers = [l for l in ex._pad_layers(pad) if l in copper_set]
            if not layers:
                continue
            net_pads.append((pad, layers))
            pad_owner.append(ref)
            drill = drill_diameter_mm(pad, default=None)
            if drill and len(layers) > 1:
                x, y = xy(gv(pad, 'position'))
                holes.append((x, y, drill, layers))
        comp = component_from_fields(ref, _fields_of(fp))
        if comp is not None:
            fields_by_ref[ref] = comp
    # _pad_polygons groups by layer; map each polygon back to its footprint by pad identity
    owner_of = {id(p): ref for (p, _l), ref in zip(net_pads, pad_owner)}
    mask_open = {"top": [], "bottom": []}
    for lid, poly, pad in ex._pad_polygons(net_pads, with_pad=True):    # one request per layer
        shapes[lid].append(poly)
        pads_by_ref.setdefault(owner_of.get(id(pad), ""), []).append((lid, poly))
        if lid == top_cu:
            mask_open["top"].append(poly)
        if lid == bottom_cu:
            mask_open["bottom"].append(poly)
    for ref, plist in pads_by_ref.items():
        u = unary_union([p for _l, p in plist])
        minx, miny, maxx, maxy = u.bounds
        body_area[ref] = max((maxx - minx) * (maxy - miny), 1.0)

    # zone fills (every zone with copper, whatever its net)
    for z in ex._get_board_items('zones'):
        filled = gv(z, 'filled_polygons', {}) or {}
        if not isinstance(filled, dict):
            continue
        for lid, polys in filled.items():
            if lid not in copper_set:
                continue
            for kp in (polys if isinstance(polys, (list, tuple)) else [polys]):
                p = _kicad_polygon_to_shapely(kp)
                if p is not None and not p.is_empty:
                    shapes[lid].append(p)

    # graphic shapes on the mask layers (openings drawn by hand)
    try:
        for sh in board.get_shapes():
            side = {F_MASK: "top", B_MASK: "bottom"}.get(getattr(sh, "layer", None))
            if side is None:
                continue
            for pl in shape_to_polylines(sh):
                if len(pl) >= 4 and np.allclose(pl[0], pl[-1]):
                    mask_open[side].append(Polygon(pl).buffer(0))
    except Exception as e:
        log(f"  Mask-layer shapes unavailable: {e}")

    copper = {lid: unary_union(s) for lid, s in shapes.items() if s}
    outline = outline_polygon(extract_board_outline(board, log))
    if outline is None:
        allc = unary_union(list(copper.values())) if copper else None
        if allc is None or allc.is_empty:
            raise ValueError("the board has no outline (Edge.Cuts) and no copper")
        outline = box(*allc.bounds).buffer(1.0, join_style=2)
        log("WARNING: No closed board outline (Edge.Cuts): using the copper's bounding box.")

    from kibsim.kicad.board_identity import board_identity
    from kibsim.kicad.stackup_file import read_copper_finish
    path = board_identity(board)
    finish = read_copper_finish(path) if path and path.lower().endswith(".kicad_pcb") else ""

    tb = ThermalBoard(stack=stack, copper=copper, outline=outline, holes=holes,
                      mask_open={k: unary_union(v) if v else None for k, v in mask_open.items()},
                      pads=pads_by_ref, body_area_mm2=body_area, finish=finish, pad_nets=pad_nets)
    log(f"Thermal board: {len(copper)} copper layers, {len(holes)} plated holes, {len(pads_by_ref)} footprints, "
        f"finish '{finish or 'unknown'}'.")
    return tb, fields_by_ref, stackup.get("stack_source", "")
