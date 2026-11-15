"""Warn when the mesh step is too coarse for the copper.

The mesher joins neighbouring grid cells through the copper on the face between
them. A gap between two pieces of copper of the same net (or between two parts
of one piece, e.g. the legs of a meander or a thermal-relief slot) that is
narrower than the mesh step can therefore be bridged: the simulation then sees
copper where there is none and the result is too optimistic. A gap of at least
one mesh step always contains a whole row of empty faces, so it is never
bridged; the check only looks for narrower ones.

How: the empty space around the copper is "opened" (shrunk and regrown by half
a mesh step). What disappears are the parts of the empty space narrower than
one step, plus small bits in the inside corners of the copper. A disappeared
part is a gap if it touches copper in two separate places (a gap between two
copper areas), or if it is longer than CORNER_EXTENT steps: inside-corner bits
never are (about 0.7 steps across for 90 degree corners, under 2 steps down to
30 degrees), while slots enclosed by one piece of copper (meander legs,
thermal-relief rings) are.
"""
import itertools
from dataclasses import dataclass
from typing import List

import shapely
from shapely.geometry import box


CORNER_EXTENT = 2.0     # steps: thin pieces longer than this are slots, not corner bits
MIN_WIDTH = 0.05        # steps: thinner pieces are slivers from approximating round edges


@dataclass
class NarrowGap:
    x: float          # mm, a point inside the gap
    y: float
    width_mm: float   # estimated gap width


def narrow_gaps(geometry, step_mm: float) -> List[NarrowGap]:
    """Gaps in the copper narrower than step_mm, narrowest first."""
    if not isinstance(geometry, shapely.Geometry) or geometry.is_empty or step_mm <= 0:
        return []
    h = step_mm
    x0, y0, x1, y1 = geometry.bounds
    empty = box(x0 - 2 * h, y0 - 2 * h, x1 + 2 * h, y1 + 2 * h).difference(geometry)
    opened = empty.buffer(-h / 2, quad_segs=4).buffer(h / 2, quad_segs=4)
    thin = empty.difference(opened)
    if thin.is_empty:
        return []
    shapely.prepare(geometry)
    gaps = []
    eps = h * 0.02
    for piece in shapely.get_parts(thin):
        if piece.area < 0.02 * h * h or piece.length <= 0:
            continue
        width = 2.0 * piece.area / piece.length          # of a thin strip: ~ 2 x area / perimeter
        if width < MIN_WIDTH * h:
            continue                                      # sliver along a round edge
        contacts = shapely.get_parts(piece.buffer(eps).intersection(geometry))
        contacts = [c for c in contacts if c.area > eps * eps]
        two_sides = len(contacts) >= 2
        is_slot = 2.0 * shapely.minimum_bounding_radius(piece) > CORNER_EXTENT * h
        if not (two_sides or is_slot):
            continue                                      # inside-corner bit
        if two_sides:
            # Contacts reach into the copper on each side: their distance is the gap itself
            width = min(a.distance(b) for a, b in itertools.combinations(contacts, 2))
        if width >= 0.999 * h:
            continue                                      # a gap of one full step is never bridged
        p = piece.representative_point()
        gaps.append(NarrowGap(p.x, p.y, width))
    gaps.sort(key=lambda g: g.width_mm)
    return gaps


def gap_warning(net: str, layer_name: str, gaps: List[NarrowGap], step_mm: float) -> str:
    """One log line for the gaps found on one layer of one net."""
    g = gaps[0]
    what = "1 gap" if len(gaps) == 1 else f"{len(gaps)} gaps"
    return (f"WARNING: {net} on {layer_name}: {what} in the copper narrower than the mesh step "
            f"({step_mm:g} mm), narrowest ~{g.width_mm:.2f} mm at ({g.x:.2f}, {g.y:.2f}) mm. "
            f"The copper on both sides may be joined in the simulation (drop too low). "
            f"Use a mesh step below {g.width_mm:.2f} mm for an accurate result.")
