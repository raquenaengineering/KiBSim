"""Cross-section of a trace built from the board stackup.

`stack` is the physical stackup from top to bottom (GeometryExtractor.get_board_stackup()
["stack"]): entries {"type": "mask"|"copper"|"dielectric", "thickness_mm", "epsilon_r",
"layer" (copper)}. A trace's surroundings are described by a TraceGeometry: its layer and
width, the copper layers used as references above and below (None: none on that side),
coplanar ground on the same layer and the partner of a differential pair.

Modelling choices:
* the trace is a rectangle of the copper layer's thickness (no etch trapezoid);
* reference planes and coplanar ground extend over the whole cross-section;
* copper layers that are not used as reference (no plane there) are filled with the
  dielectric around them, as is the copper layer of the trace beside it (inner layers:
  the mean of the dielectrics above and below);
* solder mask is conformal: a layer of its thickness on the board surface and around
  the trace(s);
* without a reference on a side the field extends through the whole board and into air.
"""
from dataclasses import dataclass
from typing import List, Optional

from kibsim.impedance.fieldsolver import CrossSection, LineResult, Rect, solve


@dataclass(frozen=True)
class TraceGeometry:
    layer: int
    width: float                          # mm
    ref_above: Optional[int] = None       # copper layer id of the reference plane above
    ref_below: Optional[int] = None
    cpw_left: Optional[float] = None      # gap (mm) to coplanar ground left / right of the trace(s)
    cpw_right: Optional[float] = None
    pair_gap: Optional[float] = None      # edge-to-edge gap to the pair partner (same width)

    @property
    def has_reference(self):
        return self.ref_above is not None or self.ref_below is not None


def _positions(stack):
    """[(entry, y_top, y_bottom)] with y = 0 at the top surface, decreasing downwards."""
    out, y = [], 0.0
    for e in stack:
        t = max(float(e.get("thickness_mm", 0.0)), 0.0)
        out.append((e, y, y - t))
        y -= t
    return out


def _copper_index(pos, layer):
    for i, (e, _t, _b) in enumerate(pos):
        if e["type"] == "copper" and e.get("layer") == layer:
            return i
    raise KeyError(f"copper layer {layer} is not in the stackup")


def _is_outer(pos, i):
    """A copper entry with no dielectric between it and the top or bottom of the board."""
    above = any(e["type"] == "dielectric" for e, _t, _b in pos[:i])
    below = any(e["type"] == "dielectric" for e, _t, _b in pos[i + 1:])
    return not (above and below)


def _neighbour_eps(pos, i):
    """Mean eps_r of the nearest dielectric above and below entry i (masks count at the surface)."""
    found = []
    for rng in (range(i - 1, -1, -1), range(i + 1, len(pos))):
        for j in rng:
            if pos[j][0]["type"] in ("dielectric", "mask"):
                found.append(float(pos[j][0].get("epsilon_r", 4.4)))
                break
    if not found:
        return 4.4
    return sum(found) / len(found)


def structure_name(stack, g: TraceGeometry) -> str:
    if not g.has_reference:
        return "no reference"
    pos = _positions(stack)
    s = _copper_index(pos, g.layer)
    outer = _is_outer(pos, s)
    if g.ref_above is not None and g.ref_below is not None:
        d_up = pos[_copper_index(pos, g.ref_above)][2] - pos[s][1]
        d_dn = pos[s][2] - pos[_copper_index(pos, g.ref_below)][1]
        name = "stripline" if abs(abs(d_up) - abs(d_dn)) <= 0.05 * max(abs(d_up), abs(d_dn)) else "asymmetric stripline"
    else:
        name = "microstrip" if outer else "embedded microstrip"
    if g.cpw_left is not None or g.cpw_right is not None:
        name = "coplanar " + name
    if g.pair_gap is not None:
        name = "differential " + name
    return name


def reference_distance(stack, g: TraceGeometry) -> Optional[float]:
    """Distance (mm) from the trace to its nearest reference plane, None without one."""
    pos = _positions(stack)
    s = _copper_index(pos, g.layer)
    d = []
    if g.ref_above is not None:
        d.append(pos[_copper_index(pos, g.ref_above)][2] - pos[s][1])
    if g.ref_below is not None:
        d.append(pos[s][2] - pos[_copper_index(pos, g.ref_below)][1])
    return min(abs(v) for v in d) if d else None


def build_cross_section(stack, g: TraceGeometry) -> CrossSection:
    if not g.has_reference:
        raise ValueError("a trace without reference plane has no defined impedance")
    pos = _positions(stack)
    s = _copper_index(pos, g.layer)
    sig_e, sig_top, sig_bot = pos[s]
    a = _copper_index(pos, g.ref_above) if g.ref_above is not None else None
    b = _copper_index(pos, g.ref_below) if g.ref_below is not None else None

    # Vertical extent: from the planes, or through the board into air on a side without one
    i_top = a if a is not None else 0
    i_bot = b if b is not None else len(pos) - 1
    region = pos[i_top:i_bot + 1]
    y_hi, y_lo = region[0][1], region[-1][2]
    h_char = max(sig_bot - (pos[b][1] if b is not None else y_lo),
                 (pos[a][2] if a is not None else y_hi) - sig_top, 1e-3)

    w = g.width
    if g.pair_gap is not None:
        sig_x = [(-g.pair_gap / 2 - w, -g.pair_gap / 2), (g.pair_gap / 2, g.pair_gap / 2 + w)]
    else:
        sig_x = [(-w / 2, w / 2)]
    left, right = sig_x[0][0], sig_x[-1][1]

    both = a is not None and b is not None
    margin = (6 * h_char if both else 15 * h_char) + 3 * w + (g.pair_gap or 0.0)
    air = 0.0 if both else 15 * h_char
    x_range = (left - margin, right + margin)
    y_range = (y_lo - (air if b is None else 0.0), y_hi + (air if a is None else 0.0))

    xs = CrossSection(x_range=x_range, y_range=y_range)
    for i, (e, top, bot) in enumerate(pos):
        if top <= y_range[0] or bot >= y_range[1] or top - bot <= 0:
            continue
        if e["type"] == "copper":
            if i in (a, b):
                xs.grounds.append(Rect(x_range[0], x_range[1], bot, top))
            elif not _is_outer(pos, i):
                # an inner layer: the trace's own beside it, or a layer without plane here,
                # is filled by the prepreg/core around it. Outer layers: air (and mask, below).
                xs.slabs.append((bot, top, _neighbour_eps(pos, i)))
        elif e["type"] == "dielectric":
            xs.slabs.append((bot, top, float(e.get("epsilon_r", 4.4))))
        elif e["type"] == "mask":
            # conformal: on the board surface, and over the copper of an outer layer
            eps_m = float(e.get("epsilon_r", 3.3))
            t_m = top - bot
            nxt = pos[i + 1] if i + 1 < len(pos) else None
            prv = pos[i - 1] if i > 0 else None
            if nxt is not None and nxt[0]["type"] == "copper":      # top mask over F.Cu
                cu_top, cu_bot = nxt[1], nxt[2]
                xs.slabs.append((cu_bot, cu_bot + t_m, eps_m))
                if nxt is pos[s]:
                    for x0, x1 in sig_x:
                        xs.blocks.append((Rect(x0 - t_m, x1 + t_m, cu_bot, cu_top + t_m), eps_m))
            elif prv is not None and prv[0]["type"] == "copper":    # bottom mask under B.Cu
                cu_top, cu_bot = prv[1], prv[2]
                xs.slabs.append((cu_top - t_m, cu_top, eps_m))
                if prv is pos[s]:
                    for x0, x1 in sig_x:
                        xs.blocks.append((Rect(x0 - t_m, x1 + t_m, cu_bot - t_m, cu_top), eps_m))
            else:
                xs.slabs.append((bot, top, eps_m))

    for x0, x1 in sig_x:
        xs.signals.append(Rect(x0, x1, sig_bot, sig_top))
    if g.cpw_left is not None:
        xs.grounds.append(Rect(x_range[0], left - g.cpw_left, sig_bot, sig_top))
    if g.cpw_right is not None:
        xs.grounds.append(Rect(right + g.cpw_right, x_range[1], sig_bot, sig_top))
    return xs


def solve_trace(stack, g: TraceGeometry) -> LineResult:
    return solve(build_cross_section(stack, g))
