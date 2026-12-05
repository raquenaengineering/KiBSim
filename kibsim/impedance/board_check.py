"""Impedance check of the routed board.

The tracks of the selected nets are walked in short pieces (`step_mm`). At each piece the
surroundings that set its impedance are looked up on the board:
* the reference plane above and below: the nearest copper layer on which the zone fills
  of other nets cover the trace, with a margin of half the trace width plus the distance
  to that layer (a plane narrower than that, or a split under the trace, does not count);
* coplanar ground: zone fills of other nets on the trace's own layer, closer than
  `coupling_factor` (3) x the distance h to the reference plane (further away they change
  Z0 by less than 1 %);
* for a differential pair (nets named ...P/...N or ...+/...- as in KiCad, or ...H/...L as
  for CAN), the partner's track beside it within `pair_factor` (10) x h (pairs couple
  further: at 3.5 h Zdiff is still 4 % below 2 x Z0, at 10 h less than 1 %).
Consecutive pieces with the same surroundings form a section; each distinct cross-section
is solved once by the field solver (kibsim.impedance.fieldsolver).

Only zone fills count as planes and coplanar ground: tracks and pads of other nets are
other signals, not references.
"""
import math
import os
from concurrent.futures import ThreadPoolExecutor
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np
import shapely
from shapely.geometry import LineString
from shapely.ops import unary_union

from kibsim.impedance.crosssection import (
    TraceGeometry, reference_distance, solve_trace, structure_name, _copper_index, _positions,
)

DIFF_SUFFIXES = (("+", "-"), ("P", "N"), ("H", "L"))   # KiCad's pair naming, plus H/L (CANH/CANL)
DEFAULT_STEP_MM = 0.1
COUPLING_FACTOR = 3.0         # coplanar ground further than 3 h changes Z0 by < 1 %
PAIR_FACTOR = 10.0            # a pair partner further than 10 h changes Zdiff by < 1 % (3.5 h: 4 %)
GAP_QUANTUM_MM = 0.005
WIDTH_QUANTUM_MM = 0.001


# -- nets -------------------------------------------------------------------

def pair_partner(name, names):
    """The other net of a differential pair (...P/...N, ...+/...-, ...H/...L), or None.
    Only when both nets exist on the board, so a lone ...H or ...L net is not a pair."""
    for p, n in DIFF_SUFFIXES:
        if name.endswith(p):
            other = name[:-len(p)] + n
        elif name.endswith(n):
            other = name[:-len(n)] + p
        else:
            continue
        if other != name and other in names:
            return other
    return None


# -- layout -----------------------------------------------------------------

@dataclass
class TrackSeg:
    net: str
    layer: int
    width: float          # mm
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def length(self):
        return math.hypot(self.x1 - self.x0, self.y1 - self.y0)


@dataclass
class Layout:
    segments: List[TrackSeg]
    zones: Dict[int, List[Tuple[str, object]]]     # layer -> [(net name, shapely polygon)]
    outline: list = field(default_factory=list)     # board outline polylines (mm), for the map
    overlay: object = None                          # front silkscreen (kicad.overlay.BoardOverlay), for the map

    def nets_with_tracks(self):
        return sorted({s.net for s in self.segments if s.net})


def extract_layout(board, log=None) -> Layout:
    """Tracks (arcs split into straight pieces) and zone fills of the board, in mm."""
    from kibsim.kicad.extractor import GeometryExtractor, _kicad_polygon_to_shapely, to_mm
    from kibsim.kicad.outline import arc_points, extract_board_outline

    ex = GeometryExtractor(board)
    gv = ex._get_val

    def xy(v):
        return (to_mm(gv(v, 'x', 0)), to_mm(gv(v, 'y', 0)))

    segments = []
    for t in ex._get_board_items('tracks'):
        net = gv(gv(t, 'net'), 'name', "") or ""
        layer = gv(t, 'layer', -1)
        width = to_mm(gv(t, 'width', 0))
        if width <= 0:
            continue
        p0, p1 = xy(gv(t, 'start')), xy(gv(t, 'end'))
        mid = gv(t, 'mid')
        pts = arc_points(p0, xy(mid), p1) if mid is not None else np.array([p0, p1])
        for a, b in zip(pts[:-1], pts[1:]):
            if a[0] != b[0] or a[1] != b[1]:
                segments.append(TrackSeg(net, layer, width, float(a[0]), float(a[1]), float(b[0]), float(b[1])))

    zones = {}
    for z in ex._get_board_items('zones'):
        net = gv(gv(z, 'net'), 'name', "") or ""
        if not net:
            continue      # rule areas and unconnected copper are no reference
        filled = gv(z, 'filled_polygons', {}) or {}
        if not isinstance(filled, dict):
            continue
        for layer, polys in filled.items():
            if not isinstance(polys, (list, tuple)):
                polys = [polys]
            for kp in polys:
                p = _kicad_polygon_to_shapely(kp)
                if p is not None and not p.is_empty:
                    zones.setdefault(layer, []).append((net, p))

    outline = extract_board_outline(board, log)
    if log:
        log(f"Read {len(segments)} track pieces and zone fills on {len(zones)} layers.")
    from kibsim.kicad.overlay import extract_front_overlay
    return Layout(segments, zones, outline, overlay=extract_front_overlay(board, log))


# -- results ----------------------------------------------------------------

@dataclass
class Section:
    net: str
    layer: int
    layer_name: str
    width: float
    geometry: Optional[TraceGeometry]          # None: no reference plane
    length_mm: float = 0.0
    pieces: List[Tuple[float, float, float, float]] = field(default_factory=list)
    structure: str = ""
    z0: Optional[float] = None                 # single-ended (odd-mode for a coupled pair)
    zdiff: Optional[float] = None              # pairs: coupled 2*Z_odd, uncoupled 2*Z0
    eps_eff: Optional[float] = None
    delay_ps_per_mm: Optional[float] = None
    z: Optional[float] = None                  # the value compared with the target
    deviation_pct: Optional[float] = None
    status: str = ""                           # ok / low / high / no reference / no target

    @property
    def coupled(self):
        return self.geometry is not None and self.geometry.pair_gap is not None


@dataclass
class NetCheck:
    net: str
    partner: Optional[str]
    target: Optional[float]
    sections: List[Section] = field(default_factory=list)

    @property
    def is_pair(self):
        return self.partner is not None

    @property
    def length_mm(self):
        return sum(s.length_mm for s in self.sections)

    def length_with(self, status):
        return sum(s.length_mm for s in self.sections if s.status == status)

    @property
    def worst(self) -> Optional[Section]:
        devs = [s for s in self.sections if s.deviation_pct is not None]
        return max(devs, key=lambda s: abs(s.deviation_pct)) if devs else None


@dataclass
class CheckResult:
    nets: List[NetCheck]
    tolerance_pct: float
    solved: int = 0                 # distinct cross-sections solved
    elapsed_s: float = 0.0
    warnings: List[str] = field(default_factory=list)
    outline: list = field(default_factory=list)
    layer_names: Dict[int, str] = field(default_factory=dict)


class Cancelled(Exception):
    pass


# -- analysis ---------------------------------------------------------------

_SOLVE_CACHE: Dict[tuple, object] = {}


def _stack_key(stack):
    return tuple(tuple(sorted((k, v) for k, v in e.items() if k != "name")) for e in stack)


def solve_cached(stack, g: TraceGeometry):
    key = (_stack_key(stack), g)
    if key not in _SOLVE_CACHE:
        _SOLVE_CACHE[key] = solve_trace(stack, g)
    return _SOLVE_CACHE[key]


def _q(v, quantum):
    return round(round(v / quantum) * quantum, 6)


def _qgap(v):
    """A measured gap (mm) rounded for the solver cache, None if there is none: to 5 um,
    and wider gaps (>= 0.25 mm) in 2 % steps, which change Z by far less than 1 %."""
    if not math.isfinite(v):
        return None
    v = max(v, GAP_QUANTUM_MM)
    if v >= 50 * GAP_QUANTUM_MM:
        return round(math.exp(round(math.log(v) / 0.02) * 0.02), 3)
    return _q(v, GAP_QUANTUM_MM)


def _probe(cx, cy, nx, ny, start, length, geom):
    """Distance from (c + n*start) along n to `geom`, up to `length`; NaN if not reached."""
    out = np.full(cx.shape, np.nan)
    ok = np.isfinite(length) & (length > 0)
    if geom is None or geom.is_empty or not ok.any():
        return out
    sx, sy = cx[ok] + nx[ok] * start[ok], cy[ok] + ny[ok] * start[ok]
    ex, ey = sx + nx[ok] * length[ok], sy + ny[ok] * length[ok]
    lines = shapely.linestrings(np.stack([np.stack([sx, sy], 1), np.stack([ex, ey], 1)], 1))
    hit = shapely.intersection(lines, geom)
    out[ok] = shapely.distance(shapely.points(sx, sy), hit)
    return out


class ImpedanceChecker:
    def __init__(self, layout: Layout, stack, step_mm=DEFAULT_STEP_MM, coupling_factor=COUPLING_FACTOR,
                 pair_factor=PAIR_FACTOR,
                 log: Optional[Callable[[str], None]] = None, should_stop: Optional[Callable[[], bool]] = None):
        self.layout = layout
        self.stack = stack
        self.step = step_mm
        self.factor = coupling_factor
        self.pair_factor = pair_factor
        self.log = log or (lambda _m: None)
        self.should_stop = should_stop or (lambda: False)
        pos = _positions(stack)
        self.copper = [e["layer"] for e, _t, _b in pos if e["type"] == "copper"]   # top -> bottom
        self.layer_names = {e["layer"]: e.get("name") or str(e["layer"]) for e, _t, _b in pos if e["type"] == "copper"}
        self._pos = pos
        self._planes = {}      # (layer, excluded nets) -> union of zone fills of the other nets
        self._eroded = {}      # (layer, excluded, margin) -> prepared eroded plane

    def _check_stop(self):
        if self.should_stop():
            raise Cancelled()

    # -- geometry helpers --

    def _distance(self, sig, other):
        """Vertical gap (mm) between the copper of layer `sig` and of layer `other`."""
        i, j = _copper_index(self._pos, sig), _copper_index(self._pos, other)
        if j < i:
            return self._pos[j][2] - self._pos[i][1]
        return self._pos[i][2] - self._pos[j][1]

    def _plane(self, layer, exclude):
        key = (layer, exclude)
        if key not in self._planes:
            polys = [p for net, p in self.layout.zones.get(layer, []) if net not in exclude]
            geom = unary_union(polys) if polys else None
            if geom is not None:
                shapely.prepare(geom)
            self._planes[key] = geom
        return self._planes[key]

    def _eroded_plane(self, layer, exclude, margin):
        key = (layer, exclude, round(margin, 4))
        if key not in self._eroded:
            plane = self._plane(layer, exclude)
            geom = plane.buffer(-margin) if plane is not None else None
            if geom is not None and not geom.is_empty:
                shapely.prepare(geom)
            else:
                geom = None
            self._eroded[key] = geom
        return self._eroded[key]

    def _references(self, layer, width, cx, cy, exclude):
        """Per piece: (ref above, ref below) copper layer ids, -1 where there is none."""
        idx = self.copper.index(layer)
        refs = []
        for candidates in (self.copper[:idx][::-1], self.copper[idx + 1:]):
            ref = np.full(cx.shape, -1)
            for other in candidates:
                todo = ref < 0
                if not todo.any():
                    break
                geom = self._eroded_plane(other, exclude, width / 2 + self._distance(layer, other))
                if geom is None:
                    continue
                hit = np.zeros(cx.shape, bool)
                hit[todo] = shapely.contains_xy(geom, cx[todo], cy[todo])
                ref[hit] = other
            refs.append(ref)
        return refs

    # -- main --

    def _pieces(self, segs):
        cx, cy, nx, ny, ln, seg_i = [], [], [], [], [], []
        for k, s in enumerate(segs):
            n = max(1, int(math.ceil(s.length / self.step)))
            t = (np.arange(n) + 0.5) / n
            cx.append(s.x0 + (s.x1 - s.x0) * t)
            cy.append(s.y0 + (s.y1 - s.y0) * t)
            dx, dy = (s.x1 - s.x0) / s.length, (s.y1 - s.y0) / s.length
            nx.append(np.full(n, -dy))
            ny.append(np.full(n, dx))
            ln.append(np.full(n, s.length / n))
            seg_i.append(np.full(n, k))
        cat = np.concatenate
        return cat(cx), cat(cy), cat(nx), cat(ny), cat(ln), cat(seg_i)

    def check_net(self, net, all_nets, target=None, tolerance_pct=10.0, evaluate=True) -> NetCheck:
        partner = pair_partner(net, all_nets)
        exclude = frozenset(n for n in (net, partner) if n)
        result = NetCheck(net, partner, target)
        segs_all = [s for s in self.layout.segments if s.net == net and s.length > 0]
        sections: Dict[tuple, Section] = {}
        by_group = {}
        for s in segs_all:
            if s.layer not in self.copper:
                continue
            by_group.setdefault((s.layer, s.width), []).append(s)

        for (layer, width), segs in by_group.items():
            self._check_stop()
            cx, cy, nx, ny, ln, seg_i = self._pieces(segs)
            up, dn = self._references(layer, width, cx, cy, exclude)
            h = np.full(cx.shape, np.nan)
            for ref in (up, dn):
                for r in np.unique(ref[ref >= 0]):
                    d = abs(self._distance(layer, int(r)))
                    h[ref == r] = np.fmin(h[ref == r], d)
            limit = self.factor * h
            half = np.full(cx.shape, width / 2)

            same_layer = self._plane(layer, exclude)
            cpw_l = _probe(cx, cy, nx, ny, half, limit, same_layer)
            cpw_r = _probe(cx, cy, -nx, -ny, half, limit, same_layer)

            gap = np.full(cx.shape, np.nan)
            pw = np.full(cx.shape, np.nan)
            if partner:
                psegs = [p for p in self.layout.segments if p.net == partner and p.layer == layer and p.length > 0]
                if psegs:
                    lines = [LineString([(p.x0, p.y0), (p.x1, p.y1)]) for p in psegs]
                    pcopper = unary_union([l.buffer(p.width / 2) for l, p in zip(lines, psegs)])
                    shapely.prepare(pcopper)
                    g_l = _probe(cx, cy, nx, ny, half, self.pair_factor * h, pcopper)
                    g_r = _probe(cx, cy, -nx, -ny, half, self.pair_factor * h, pcopper)
                    on_left = np.isfinite(g_l) & ~(np.isfinite(g_r) & (g_r < g_l))
                    on_right = np.isfinite(g_r) & ~on_left
                    gap = np.where(on_left, g_l, g_r)
                    tree = shapely.STRtree(lines)
                    near = tree.nearest(shapely.points(cx, cy))
                    pw = np.array([psegs[i].width for i in near])
                    # Coupled: the ground beside the pair is the one on this trace's outer side,
                    # taken as the same beside the partner (the cross-section is symmetric).
                    outer = np.where(on_left, cpw_r, np.where(on_right, cpw_l, np.nan))
                    coupled = on_left | on_right
                    cpw_l = np.where(coupled, outer, cpw_l)
                    cpw_r = np.where(coupled, outer, cpw_r)

            for i in range(cx.size):
                if up[i] < 0 and dn[i] < 0:
                    g = None
                else:
                    paired = math.isfinite(gap[i])
                    w = _q((width + pw[i]) / 2, WIDTH_QUANTUM_MM) if paired else _q(width, WIDTH_QUANTUM_MM)
                    g = TraceGeometry(layer, w,
                                      ref_above=int(up[i]) if up[i] >= 0 else None,
                                      ref_below=int(dn[i]) if dn[i] >= 0 else None,
                                      cpw_left=_qgap(cpw_l[i]), cpw_right=_qgap(cpw_r[i]),
                                      pair_gap=_qgap(gap[i]))
                key = (layer, width, g)
                sec = sections.get(key)
                if sec is None:
                    sec = sections[key] = Section(net, layer, self.layer_names.get(layer, str(layer)), width, g)
                sec.length_mm += ln[i]
                half_l = ln[i] / 2
                sec.pieces.append((cx[i] - ny[i] * half_l, cy[i] + nx[i] * half_l,
                                   cx[i] + ny[i] * half_l, cy[i] - nx[i] * half_l))

        result.sections = sorted(sections.values(), key=lambda s: -s.length_mm)
        if evaluate:
            self._solve_all([s.geometry for s in result.sections])
            for sec in result.sections:
                self._evaluate(sec, result, tolerance_pct)
        return result

    def _solve_all(self, geometries):
        """Solve the cross-sections not cached yet, several at once (the sparse solver
        releases the GIL for much of its work: about 2x faster than one by one)."""
        todo = list(dict.fromkeys(g for g in geometries
                                  if g is not None and (_stack_key(self.stack), g) not in _SOLVE_CACHE))
        if not todo:
            return
        self.log(f"Solving {len(todo)} cross-sections...")
        workers = max(1, min(8, (os.cpu_count() or 2) // 2))
        with ThreadPoolExecutor(workers) as pool:
            futures = [pool.submit(self._solve_one, g) for g in todo]
            for k, f in enumerate(futures):
                f.result()
                if (k + 1) % 25 == 0:
                    self.log(f"  {k + 1}/{len(todo)}")

    def _solve_one(self, g):
        self._check_stop()
        return solve_cached(self.stack, g)

    def _evaluate(self, sec, net_check, tol):
        g = sec.geometry
        if g is None:
            sec.structure = "no reference"
            sec.status = "no reference"
            return
        r = solve_cached(self.stack, g)
        sec.structure = structure_name(self.stack, g)
        sec.eps_eff = float(r.eps_eff)
        sec.delay_ps_per_mm = float(r.delay_ps_per_mm)
        if g.pair_gap is not None:
            sec.z0, sec.zdiff = float(r.z0), float(r.zdiff)
        else:
            sec.z0 = float(r.z0)
            if net_check.is_pair:
                sec.zdiff = 2 * sec.z0
                sec.structure += ", uncoupled"
        sec.z = sec.zdiff if net_check.is_pair else sec.z0
        if not net_check.target:
            sec.status = "no target"
            return
        sec.deviation_pct = (sec.z / net_check.target - 1.0) * 100.0
        if abs(sec.deviation_pct) <= tol:
            sec.status = "ok"
        else:
            sec.status = "low" if sec.deviation_pct < 0 else "high"

    def run(self, nets, targets, tolerance_pct=10.0) -> CheckResult:
        t0 = time.perf_counter()
        n0 = len(_SOLVE_CACHE)
        all_nets = set(self.layout.nets_with_tracks()) | {n for zs in self.layout.zones.values() for n, _p in zs}
        out = CheckResult([], tolerance_pct, outline=self.layout.outline, layer_names=dict(self.layer_names))
        # First the sections of every net (geometry only), then all cross-sections at once
        for k, net in enumerate(nets):
            self._check_stop()
            self.log(f"[{k + 1}/{len(nets)}] {net}")
            out.nets.append(self.check_net(net, all_nets, targets.get(net), tolerance_pct, evaluate=False))
        self._solve_all([s.geometry for nc in out.nets for s in nc.sections])
        for nc in out.nets:
            for sec in nc.sections:
                self._evaluate(sec, nc, tolerance_pct)
            net = nc.net
            if not nc.sections:
                out.warnings.append(f"{net}: no tracks on the copper layers of the stackup.")
            noref = nc.length_with("no reference")
            if noref > 0:
                out.warnings.append(f"{net}: {noref:.1f} mm of track without a reference plane under it.")
        out.solved = len(_SOLVE_CACHE) - n0
        out.elapsed_s = time.perf_counter() - t0
        return out
