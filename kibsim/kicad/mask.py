"""Solder-mask openings per board face, as KiCad makes them.

Shared by the thermal model (emissivity, mask in the heat path to a heatsink) and the result
views (translucent mask overlay), so both always agree. An opening is:

* a pad whose padstack includes that face's mask layer (F.Mask / B.Mask), with its shape on
  the mask layer grown by its solder-mask margin (the pad's own override, else the board's
  pad-to-mask clearance). A copper-only pad is covered (e.g. a drain pad whose opening is a
  separate mask-only pad); a mask-only pad is an opening although it has no copper. A pad
  forced to "masked" stays covered, one forced to "unmasked" is open;
* a graphic on the mask layer, on the board or in a footprint;
* a via that is not tented on that face (the via's own setting, else the board's tenting).

The board-wide values (pad-to-mask clearance, tenting) are read from the saved .kicad_pcb:
the IPC API does not provide them. Never raises: what cannot be read is left out and logged.
"""
import re
from dataclasses import dataclass
from typing import List, Optional, Tuple

import numpy as np

try:
    from kipy.proto.board.board_types_pb2 import BoardLayer
    F_MASK, B_MASK = BoardLayer.BL_F_Mask, BoardLayer.BL_B_Mask
except Exception:  # kipy unavailable (tests): KiCad 10 protobuf values
    F_MASK, B_MASK = 42, 41

MASK_LAYER = {"top": F_MASK, "bottom": B_MASK}
# SolderMaskMode (kiapi.board.types): 0 unknown, 1 masked, 2 unmasked, 3 from design rules
SMM_MASKED, SMM_UNMASKED = 1, 2
NM = 1e6


@dataclass
class MaskSettings:
    """Board-wide solder-mask rules (Board Setup), from the saved board file."""
    pad_to_mask_clearance: float = 0.0      # mm, added around every pad opening
    tented_top: bool = True                 # vias covered by the mask unless set otherwise
    tented_bottom: bool = True

    def tented(self, side):
        return self.tented_top if side == "top" else self.tented_bottom


def parse_mask_settings(text) -> MaskSettings:
    """From the .kicad_pcb text: (pad_to_mask_clearance x) and the via tenting, in the KiCad 9/10
    form (tenting (front yes) (back yes)) or the older one (tenting front back) / (tenting none)."""
    s = MaskSettings()
    m = re.search(r"\(pad_to_mask_clearance\s+(-?[0-9.]+)", text or "")
    if m:
        s.pad_to_mask_clearance = float(m.group(1))
    m = re.search(r"\(tenting\s*((?:\([^()]*\)\s*)*|[^()]*)\)", text or "")
    if m:
        body = m.group(1)
        if "(" in body:
            front = re.search(r"\(front\s+(\w+)\)", body)
            back = re.search(r"\(back\s+(\w+)\)", body)
            s.tented_top = (front.group(1) == "yes") if front else s.tented_top
            s.tented_bottom = (back.group(1) == "yes") if back else s.tented_bottom
        else:
            words = body.split()
            s.tented_top, s.tented_bottom = "front" in words, "back" in words
    return s


def read_mask_settings(path) -> MaskSettings:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return parse_mask_settings(f.read())
    except (OSError, TypeError):
        return MaskSettings()


def board_mask_settings(board) -> MaskSettings:
    """The board's mask rules from its saved file (defaults if the file is unknown)."""
    try:
        from kibsim.kicad.board_identity import board_identity
        path = board_identity(board)
    except Exception:
        path = None
    if path and str(path).lower().endswith(".kicad_pcb"):
        return read_mask_settings(path)
    return MaskSettings()


def _outer(proto_padstack, side):
    try:
        return proto_padstack.front_outer_layers if side == "top" else proto_padstack.back_outer_layers
    except Exception:
        return None


def _mask_mode(outer):
    try:
        return int(outer.solder_mask_mode)
    except Exception:
        return 0


def _margin(outer, default):
    try:
        if outer.HasField("solder_mask_settings") and outer.solder_mask_settings.HasField("solder_mask_margin"):
            return outer.solder_mask_settings.solder_mask_margin.value_nm / NM
    except Exception:
        pass
    return default


def _pad_is_open(pad, side):
    """Whether the pad opens the mask on this face (see module doc)."""
    try:
        layers = list(pad.padstack.layers)
    except Exception:
        return False
    outer = _outer(getattr(pad.padstack, "proto", None), side)
    mode = _mask_mode(outer)
    if mode == SMM_MASKED:
        return False
    return mode == SMM_UNMASKED or MASK_LAYER[side] in layers


def _shape_polygons(shape):
    """Area of a graphic on a mask layer: closed outlines filled, lines as their stroke."""
    from shapely.geometry import LineString, Polygon

    from kibsim.kicad.outline import shape_to_polylines
    try:
        w = shape.attributes.stroke.width / NM
    except Exception:
        w = 0.0
    out = []
    for pl in shape_to_polylines(shape):
        if len(pl) >= 4 and np.allclose(pl[0], pl[-1]):
            p = Polygon(pl).buffer(0)
            out.append(p.buffer(w / 2) if w > 0 else p)
        elif len(pl) >= 2 and w > 0:
            out.append(LineString(pl).buffer(w / 2))
    return [p for p in out if not p.is_empty]


@dataclass
class ExposedPad:
    """A pad with a mask opening: copper (or bare laminate) open to whatever touches that face."""
    ref: str
    number: str
    net: str
    polygon: object
    through_hole: bool


def mask_openings(board, side, settings: Optional[MaskSettings] = None, footprints=None,
                  log=None) -> Tuple[List[object], List[ExposedPad]]:
    """(opening polygons, exposed pads) of one face ("top" / "bottom"), shapely, in mm."""
    from shapely.geometry import Point, Polygon

    from kibsim.kicad.outline import polyline_points
    from kibsim.kicad.padstack import copper_diameter_mm, drill_diameter_mm
    settings = settings or MaskSettings()
    layer = MASK_LAYER[side]
    polys, exposed = [], []
    if board is None:
        return polys, exposed
    if footprints is None:
        try:
            footprints = board.get_footprints()
        except Exception as e:
            if log:
                log(f"  Solder-mask openings: footprints unavailable: {e}")
            footprints = []
    open_pads, owners = [], []
    for fp in footprints:
        try:
            d = fp.definition
        except Exception:
            continue
        try:
            ref = fp.reference_field.text.value
        except Exception:
            ref = ""                     # a footprint without a readable reference still opens the mask
        for sh in getattr(d, "shapes", []):
            if getattr(sh, "layer", None) == layer:
                polys.extend(_shape_polygons(sh))
        for pad in getattr(d, "pads", []):
            if _pad_is_open(pad, side):
                open_pads.append(pad)
                owners.append(ref)
    if open_pads:
        try:
            shapes = board.get_pad_shapes_as_polygons(open_pads, layer)
        except Exception as e:
            shapes = [None] * len(open_pads)
            if log:
                log(f"  Solder-mask openings of the pads unavailable: {e}")
        for pad, ref, shp in zip(open_pads, owners, shapes):
            if shp is None:
                continue
            try:
                p = Polygon(polyline_points(shp.outline)).buffer(0)
            except Exception:
                continue
            margin = _margin(_outer(getattr(pad.padstack, "proto", None), side), settings.pad_to_mask_clearance)
            if margin:
                p = p.buffer(margin)
            if p.is_empty:
                continue
            polys.append(p)
            try:
                net = pad.net.name
            except Exception:
                net = ""
            try:
                tht = bool(drill_diameter_mm(pad, default=None))
            except Exception:
                tht = False
            exposed.append(ExposedPad(ref, str(getattr(pad, "number", "")), net or "", p, tht))
    try:
        for sh in board.get_shapes():
            if getattr(sh, "layer", None) == layer:
                polys.extend(_shape_polygons(sh))
    except Exception as e:
        if log:
            log(f"  Mask-layer graphics unavailable: {e}")
    try:
        vias = board.get_vias()
    except Exception:
        vias = []
    for v in vias:
        try:
            outer = _outer(v.proto.pad_stack, side)
            mode = _mask_mode(outer)
            if mode == SMM_MASKED or (mode != SMM_UNMASKED and settings.tented(side)):
                continue
            x, y = v.position.x / NM, v.position.y / NM
            r = copper_diameter_mm(v, default=0.6) / 2 + _margin(outer, settings.pad_to_mask_clearance)
            if r > 0:
                polys.append(Point(x, y).buffer(r))
        except Exception:
            continue
    return polys, exposed
