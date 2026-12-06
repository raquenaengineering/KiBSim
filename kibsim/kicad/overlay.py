"""Front silkscreen and solder-mask openings from the KiCad IPC API, for display only.

The result views draw them over the simulated maps to locate the results on the board: the
silkscreen (component outlines, references, board text) on every view, and the front solder
mask as a translucent layer with its openings (exposed pads, hand-drawn openings) left clear.

All geometry is in mm (KiCad coordinates, y down) as NumPy polylines, so it pickles cheaply
from the simulation process to the UI. Never raises: anything unavailable is left out and
logged.
"""
from dataclasses import dataclass, field
from typing import Callable, List, Optional

import numpy as np

from kibsim.kicad.outline import shape_to_polylines

try:
    from kipy.proto.board.board_types_pb2 import BoardLayer
    F_SILKS, F_MASK, F_CU = BoardLayer.BL_F_SilkS, BoardLayer.BL_F_Mask, BoardLayer.BL_F_Cu
except Exception:  # kipy unavailable (tests): values of the KiCad 9/10 protobuf API
    F_SILKS, F_MASK, F_CU = 40, 42, 3


@dataclass
class BoardOverlay:
    silk: List[np.ndarray] = field(default_factory=list)            # front silkscreen polylines
    mask_openings: List[np.ndarray] = field(default_factory=list)   # closed rings: front mask openings

    def __bool__(self):
        return bool(self.silk or self.mask_openings)

    def mask_region(self, outline_polylines):
        """Shapely geometry of the front solder mask: the board minus the openings, or None."""
        from shapely.geometry import Polygon
        from shapely.ops import unary_union

        from kibsim.thermal.board import outline_polygon
        board = outline_polygon(outline_polylines or [])
        if board is None or board.is_empty:
            return None
        holes = []
        for ring in self.mask_openings:
            if len(ring) >= 4:
                p = Polygon(ring).buffer(0)
                if not p.is_empty:
                    holes.append(p)
        region = board.difference(unary_union(holes)) if holes else board
        return None if region.is_empty else region


def _text_protos(item):
    """(kind, proto) of a board text / text box / footprint field for GetTextAsShapes, or None."""
    proto = getattr(item, "proto", None)
    if proto is None:
        return None
    for name, kind in (("text", "text"), ("textbox", "textbox")):
        try:
            if proto.HasField(name):
                return kind, getattr(proto, name)
        except (ValueError, AttributeError):
            continue
    return None


def text_strokes(board, texts, log=None) -> List[np.ndarray]:
    """KiCad's own rendering of the texts (stroke font or outline font) as polylines, in one request."""
    if not texts:
        return []
    try:
        from kipy.proto.common.commands import base_commands_pb2
        from kipy.common_types import CompoundShape
        cmd = base_commands_pb2.GetTextAsShapes()
        for kind, proto in texts:
            inner = base_commands_pb2.TextOrTextBox()
            getattr(inner, kind).CopyFrom(proto)
            cmd.text.append(inner)
        reply = board.client.send(cmd, base_commands_pb2.GetTextAsShapesResponse)
    except Exception as e:
        if log:
            log(f"  Silkscreen text unavailable: {e}")
        return []
    out = []
    for entry in reply.text_with_shapes:
        for shape in CompoundShape(entry.shapes).shapes:
            try:
                out.extend(shape_to_polylines(shape))
            except Exception:
                continue
    return out


def _visible(text_item):
    """Footprint fields can be hidden (Datasheet, generator fields...): only visible ones are drawn.
    KiCad 10 keeps a field's visibility on the field itself (its text's own flag stays True)."""
    try:
        proto = text_item.proto
        if "visible" in [f.name for f in proto.DESCRIPTOR.fields]:
            return bool(proto.visible)
    except Exception:
        pass
    try:
        t = text_item.text if hasattr(text_item, "text") and hasattr(text_item.text, "proto") else text_item
        return bool(t.proto.text.attributes.visible)
    except Exception:
        return True


def extract_front_overlay(board, log: Optional[Callable[[str], None]] = None) -> BoardOverlay:
    """Front silkscreen and front solder-mask openings of the open board. Never raises."""
    ov = BoardOverlay()
    if board is None or not hasattr(board, "get_shapes"):
        return ov
    texts = []
    try:                                                  # board graphics and text
        for sh in board.get_shapes():
            if getattr(sh, "layer", None) == F_SILKS:
                ov.silk.extend(shape_to_polylines(sh))
        for t in board.get_text():
            if getattr(t, "layer", None) == F_SILKS:
                tp = _text_protos(t)
                if tp:
                    texts.append(tp)
    except Exception as e:
        if log:
            log(f"  Board graphics for the silkscreen unavailable: {e}")
    footprints = []
    try:                                                  # footprints: graphics, fields
        footprints = list(board.get_footprints())
        for fp in footprints:
            d = fp.definition
            for sh in getattr(d, "shapes", []):
                if getattr(sh, "layer", None) == F_SILKS:
                    ov.silk.extend(shape_to_polylines(sh))
            seen = set()
            for item in [fp.reference_field, fp.value_field] + list(getattr(d, "texts", [])):
                layer = getattr(item, "layer", None)
                if layer != F_SILKS or not _visible(item):
                    continue
                src = item.text if hasattr(item, "text") and hasattr(item.text, "proto") else item
                key = id(src.proto)
                if key in seen:
                    continue
                seen.add(key)
                tp = _text_protos(src)
                if tp:
                    texts.append(tp)
    except Exception as e:
        if log:
            log(f"  Footprint graphics for the silkscreen unavailable: {e}")
    ov.silk.extend(text_strokes(board, texts, log))
    # front mask openings: the same rule as the thermal model (kicad.mask)
    from kibsim.kicad.mask import board_mask_settings, mask_openings
    polys, _exposed = mask_openings(board, "top", board_mask_settings(board), footprints=footprints, log=log)
    for p in polys:
        for g in getattr(p, "geoms", [p]):
            if hasattr(g, "exterior"):
                ov.mask_openings.append(np.asarray(g.exterior.coords, float))
    ov.silk = [np.asarray(p, dtype=np.float32) for p in ov.silk if len(p) > 1]
    ov.mask_openings = [np.asarray(p, dtype=np.float64) for p in ov.mask_openings]
    if log:
        log(f"Front silkscreen: {len(ov.silk)} polyline(s); front mask: {len(ov.mask_openings)} opening(s)")
    return ov


def _closed(p):
    return len(p) >= 4 and np.allclose(p[0], p[-1])
