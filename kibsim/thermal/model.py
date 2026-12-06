"""Steady-state thermal model of the board (2.5D finite volumes), no KiCad or Qt dependency.

The board is a stack of copper layers. Each layer is a regular grid of nodes (pitch
`grid_mm`, node (i, j) at x0 + i h, y0 + j h) inside the board outline; a node stands for
its h x h cell of that copper layer plus half of the dielectric on each side of it.

Conduction
* in-plane: copper k_cu t_cu x (copper fraction of the face between two cells, as in the
  DC mesh: tracks count with their real width) + dielectric k_xy x its thickness share;
* between neighbouring copper layers: the dielectric k_z A / d, plus every plated barrel
  (vias, through-hole pads) crossing it: k_cu pi ((r + t_plating)^2 - r^2) / L.
Cooling (outer layers to ambient), per unit area
* convection h_conv (top and bottom separately) + radiation eps sigma (T^2+Ta^2)(T+Ta),
  non-linear, so the solve is repeated until it settles;
* eps of the solder mask where the board is covered, of the copper finish where the mask
  is open (pads, openings), of the laminate where bare; the mask's own conduction
  resistance t/k is in series (tiny, but kept).
Components (JEDEC two-resistor model)
* power P into a junction node, joined to the board under its pads by theta_JB (shared
  over the pad nodes) and to the air by theta_JC + case-to-air (a heatsink's theta_CS +
  theta_SA, or convection and radiation from the body); without theta_JB the power goes
  straight into the pads (board temperature right, no junction temperature);
* a heatsink footprint: no power, its pads joined to a sink node, theta_SA to the air;
* fixed temperature: the pads are held at a given temperature (cold plate, chassis).
Copper losses (I²R) come from the DC solution: each mesh connection's g dV² is shared
between its two nodes and added to the thermal node under them.
"""
import math
from dataclasses import asdict, dataclass, field, fields
from typing import Dict, List, Optional, Tuple

import numpy as np
import scipy.sparse
import scipy.sparse.linalg
import shapely

try:
    import pypardiso          # multi-threaded direct solver (as the DC solver), if installed
except Exception:
    pypardiso = None

SIGMA = 5.670374419e-8      # W/m²K⁴
K_COPPER = 385.0             # W/mK
ALPHA_COPPER = 0.00393       # 1/K, resistivity temperature coefficient (at 20 °C)
T_REF_RESISTIVITY = 20.0     # °C at which the DC copper resistivity is given
EPS_LAMINATE = 0.9
KELVIN = 273.15

# Emissivity of exposed copper by KiCad's copper finish (Board Setup > Physical Stackup)
FINISH_EMISSIVITY = {
    "enig": 0.05, "enepig": 0.05, "hard gold": 0.05, "immersion gold": 0.05,
    "immersion silver": 0.05, "immersion tin": 0.12, "hal snpb": 0.12, "hal lead-free": 0.12,
    "hasl": 0.12, "osp": 0.1, "none": 0.1, "": 0.1,
}


def finish_emissivity(finish: str) -> float:
    return FINISH_EMISSIVITY.get((finish or "").strip().lower(), 0.1)


@dataclass
class ThermalSettings:
    ambient_c: float = 25.0
    h_conv_top: float = 8.0          # W/m²K: natural convection, horizontal board, upper face
    h_conv_bottom: float = 4.0       # lower face of a horizontal board: about half
    eps_mask: float = 0.9
    eps_copper: Optional[float] = None      # None: from the copper finish
    k_dielectric_xy: float = 0.8     # W/mK, FR4 in-plane
    k_dielectric_z: float = 0.3      # W/mK, FR4 through the thickness
    k_mask: float = 0.25
    grid_mm: float = 0.5
    plating_mm: float = 0.025
    coupling: bool = True            # copper resistance follows the temperature (iterate with DC)
    max_coupling_iterations: int = 8
    tolerance_c: float = 0.1
    # Loads of the power tree say where current goes, not what heats: by default they do NOT
    # turn their V x I into heat (a connector passing power on must stay cool). Enable it per
    # load (ComponentThermal.load_power) or for all loads here. (Configs saved before this
    # default existed used "loads_dissipate", on: that key is deliberately not read.)
    loads_dissipate_default: bool = False
    heatsink_contact_k_w: float = 0.1   # pads -> heatsink footprint (solder)
    # A heatsink pressed on the board (footprint without pads, or beyond its pads): the layer
    # between them when its theta_CS is not given - thermal paste / adhesive
    paste_thickness_mm: float = 0.05
    k_paste: float = 1.0                # W/mK

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, d):
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in (d or {}).items() if k in names})


@dataclass
class ComponentThermal:
    """Thermal data of one footprint (from its Thermal_* fields and/or the window)."""
    ref: str
    power_w: Optional[float] = None    # None: automatic (regulator loss / load V x I)
    theta_jb: Optional[float] = None   # K/W junction -> board
    theta_jc: Optional[float] = None   # K/W junction -> case top
    theta_cs: Optional[float] = None   # K/W case -> heatsink (interface material)
    theta_sa: Optional[float] = None   # K/W heatsink -> air (on the part, or a heatsink footprint)
    role: str = "component"            # component | heatsink | fixed
    fixed_c: Optional[float] = None    # °C for role "fixed"
    tj_max: Optional[float] = None     # °C maximum junction temperature (pass/fail check)
    load_power: Optional[bool] = None  # a power-tree load dissipates V x I: True/False, None = default

    def to_dict(self):
        return {k: v for k, v in asdict(self).items() if v is not None and not (k == "role" and v == "component")}

    @classmethod
    def from_dict(cls, d):
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in names})


@dataclass
class ThermalBoard:
    """What the thermal model needs from the board, in mm (see thermal.board)."""
    stack: List[dict]                                   # physical stackup, top -> bottom
    copper: Dict[int, object]                           # layer -> all copper (every net)
    outline: object                                     # shapely polygon of the board
    holes: List[Tuple[float, float, float, List[int]]] = field(default_factory=list)   # x, y, drill, layers
    mask_open: Dict[str, object] = field(default_factory=dict)   # "top"/"bottom" -> geometry
    pads: Dict[str, List[Tuple[int, object]]] = field(default_factory=dict)            # ref -> [(layer, poly)]
    body_area_mm2: Dict[str, float] = field(default_factory=dict)
    finish: str = ""
    pad_nets: Dict[str, List[Tuple[str, str]]] = field(default_factory=dict)   # ref -> [(pad number, net)]
    footprint_graphics: Dict[str, tuple] = field(default_factory=dict)  # ref -> (side, [(layer, polyline)])
    exposed_pads: Dict[str, list] = field(default_factory=dict)         # side -> [kicad.mask.ExposedPad]


@dataclass
class ComponentResult:
    ref: str
    power_w: float
    origin: str                       # "regulator", "load", "manual", "field", "heatsink", "fixed"
    t_junction: Optional[float] = None
    t_board: Optional[float] = None   # mean temperature of the board under its pads
    heat_to_board_w: Optional[float] = None
    note: str = ""
    tj_max: Optional[float] = None

    @property
    def checked_temperature(self) -> Optional[float]:
        """The temperature compared with tj_max: the junction's, else the board's under the pads."""
        return self.t_junction if self.t_junction is not None else self.t_board

    @property
    def checked_basis(self) -> str:
        return "junction" if self.t_junction is not None else "board"

    @property
    def margin_c(self) -> Optional[float]:
        t = self.checked_temperature
        return None if self.tj_max is None or t is None else self.tj_max - t

    @property
    def status(self) -> str:
        """over / ok / no limit."""
        m = self.margin_c
        if m is None:
            return "no limit"
        return "over" if m < 0 else "ok"


def _copper_layers(stack):
    return [e["layer"] for e in stack if e["type"] == "copper"]


# Courtyard layers (KiCad API ids): a heatsink footprint's courtyard is its contact face
try:
    from kipy.proto.board.board_types_pb2 import BoardLayer as _BL
    COURTYARD = {"top": _BL.BL_F_CrtYd, "bottom": _BL.BL_B_CrtYd}
except Exception:  # kipy unavailable (tests): KiCad 10 protobuf values
    COURTYARD = {"top": 50, "bottom": 49}


def even_odd_area(polylines):
    """The area enclosed by outlines with even-odd nesting: an outline inside another is a hole,
    one inside a hole is area again (board outlines with cut-outs, a heatsink's contact face with
    holes). Several separate outlines give a MultiPolygon. None if no closed area."""
    from shapely.geometry import LineString, Polygon
    from shapely.ops import polygonize, unary_union
    lines = [LineString(p) for p in polylines if len(p) >= 2]
    if not lines:
        return None
    faces = list(polygonize(unary_union(lines)))
    if not faces:
        return None
    shells = [Polygon(f.exterior) for f in faces]
    keep = []
    for i, f in enumerate(faces):
        pt = f.representative_point()
        if sum(1 for j, s in enumerate(shells) if j != i and s.contains(pt)) % 2 == 0:
            keep.append(f)
    if not keep:
        return max(faces, key=lambda p: p.area)
    return keep[0] if len(keep) == 1 else unary_union(keep)


def contact_area(side, graphics, outline):
    """Where a heatsink footprint touches the board: its courtyard on its side if it has one,
    else the closed outlines of its graphics, else their convex hull; clipped to the board.
    In the courtyard (drawn as the contact face), outlines inside it are holes (e.g. clearances
    around through-hole pads), even-odd. The other graphics are merged as they are: nested
    drawings there (a body outline in a fab outline) are not holes."""
    from shapely.geometry import MultiPoint, Polygon
    from shapely.ops import unary_union

    def closed(pl):
        return len(pl) >= 4 and np.allclose(pl[0], pl[-1])
    court = [pl for layer, pl in graphics if layer == COURTYARD.get(side) and closed(pl)]
    if court:
        geom = even_odd_area(court)
    else:
        shapes = [Polygon(pl).buffer(0) for _l, pl in graphics if closed(pl)]
        geom = unary_union(shapes) if shapes else None
    if geom is None:
        pts = [tuple(p) for _l, pl in graphics for p in pl]
        if len(pts) < 3:
            return None
        geom = MultiPoint(pts).convex_hull
    if outline is not None:
        geom = geom.intersection(outline)
    return None if geom.is_empty or geom.area <= 0 else geom


def _mask_thickness(stack, side):
    entries = stack if side == "top" else stack[::-1]
    for e in entries:
        if e["type"] == "mask":
            return e.get("thickness_mm", 0.0)
        if e["type"] == "copper":
            return None
    return None


class ThermalModel:
    def __init__(self, board: ThermalBoard, settings: ThermalSettings, log=None):
        self.board = board
        self.s = settings
        self.log = log or (lambda m: None)
        self.layers = _copper_layers(board.stack)
        if not self.layers:
            raise ValueError("the stackup has no copper layers")
        self.layer_index = {lid: k for k, lid in enumerate(self.layers)}
        self._build_grid()
        self._build_conduction()
        self._build_surfaces()
        self.components: List[dict] = []
        self.extra_n = 0

    # -- grid ---------------------------------------------------------------

    def _build_grid(self):
        h = self.s.grid_mm
        outline = self.board.outline
        minx, miny, maxx, maxy = outline.bounds
        self.h = h
        self.x0, self.y0 = minx - h, miny - h
        self.nx = int(math.ceil((maxx - minx) / h)) + 2       # cells between nodes
        self.ny = int(math.ceil((maxy - miny) / h)) + 2
        xs = self.x0 + np.arange(self.nx + 1) * h
        ys = self.y0 + np.arange(self.ny + 1) * h
        X, Y = np.meshgrid(xs, ys)                            # [j, i]
        region = outline.buffer(h * 0.5)                      # nodes whose cell overlaps the board
        shapely.prepare(region)
        inside = shapely.contains_xy(region, X, Y)
        self.inside = inside
        self.n_per_layer = int(inside.sum())
        self.node_id = np.full((len(self.layers), self.ny + 1, self.nx + 1), -1, dtype=np.int64)
        jj, ii = np.nonzero(inside)
        for k in range(len(self.layers)):
            self.node_id[k, jj, ii] = k * self.n_per_layer + np.arange(self.n_per_layer)
        self.n_board = len(self.layers) * self.n_per_layer
        self._jj, self._ii = jj, ii
        # Fraction of each node's cell inside the board: edge cells count with the part
        # that is board (surface cooling, conduction between layers)
        self.board_frac = self._coverage(outline, sub=4)
        self.log(f"Thermal grid: {self.nx + 1} x {self.ny + 1} at {h} mm, {len(self.layers)} copper layers, "
                 f"{self.n_board:,} nodes")

    def _coverage(self, geom, sub=3):
        """Area fraction of each node's cell covered by geom, sampled on sub x sub points."""
        if geom is None or geom.is_empty:
            return np.zeros((self.ny + 1, self.nx + 1))
        shapely.prepare(geom)
        h = self.h
        offs = (np.arange(sub) + 0.5) / sub - 0.5
        cov = np.zeros((self.ny + 1, self.nx + 1))
        xs = self.x0 + np.arange(self.nx + 1) * h
        ys = self.y0 + np.arange(self.ny + 1) * h
        X, Y = np.meshgrid(xs, ys)
        for dx in offs:
            for dy in offs:
                cov += shapely.contains_xy(geom, X + dx * h, Y + dy * h)
        return cov / (sub * sub)

    # -- matrix -------------------------------------------------------------

    def _positions(self):
        out, y = [], 0.0
        for e in self.board.stack:
            t = max(float(e.get("thickness_mm", 0.0)), 0.0)
            out.append((e, y, y + t))
            y += t
        return out

    def _build_conduction(self):
        from kibsim.simulation.mesh import face_fractions
        s, h = self.s, self.h
        pos = self._positions()
        cu_pos = [(i, e) for i, (e, _a, _b) in enumerate(pos) if e["type"] == "copper"]
        rows, cols, vals = [], [], []

        def add(u, v, g):
            u, v = np.asarray(u), np.asarray(v)
            g = np.broadcast_to(np.asarray(g, dtype=float), u.shape).ravel()
            u, v = u.ravel(), v.ravel()
            ok = (u >= 0) & (v >= 0) & (g > 0)
            u, v, g = u[ok], v[ok], g[ok]
            rows.extend([u, v, u, v])
            cols.extend([u, v, v, u])
            vals.extend([g, g, -g, -g])

        # dielectric share of each copper layer (half of the dielectric on each side)
        diel_share = []
        for k, (i, e) in enumerate(cu_pos):
            share = 0.0
            for rng in (range(i - 1, -1, -1), range(i + 1, len(pos))):
                for j in rng:
                    if pos[j][0]["type"] == "copper":
                        break
                    if pos[j][0]["type"] == "dielectric":
                        share += pos[j][0]["thickness_mm"] / 2
            diel_share.append(share)

        self.copper_coverage = {}
        for k, lid in enumerate(self.layers):
            t_cu = cu_pos[k][1].get("thickness_mm", 0.035) * 1e-3
            geom = self.board.copper.get(lid)
            if geom is not None and not geom.is_empty:
                fh, fv = face_fractions(geom, self.x0, self.y0, self.nx, self.ny, h)
            else:
                fh = np.zeros((self.ny + 1, self.nx))
                fv = np.zeros((self.ny, self.nx + 1))
            g_d = s.k_dielectric_xy * diel_share[k] * 1e-3
            ids = self.node_id[k]
            add(ids[:, :-1], ids[:, 1:], K_COPPER * t_cu * fh + g_d)
            add(ids[:-1, :], ids[1:, :], K_COPPER * t_cu * fv + g_d)
            if k in (0, len(self.layers) - 1):
                # copper fraction of the part of each cell that is board
                cov = self._coverage(geom, sub=4)
                with np.errstate(divide="ignore", invalid="ignore"):
                    rel = np.where(self.board_frac > 0, cov / self.board_frac, 0.0)
                self.copper_coverage[lid] = np.clip(rel, 0.0, 1.0)

        # between neighbouring copper layers: dielectric + barrels
        area = (h * 1e-3) ** 2
        self.layer_gap_mm = []
        for k in range(len(self.layers) - 1):
            i_a, e_a = cu_pos[k]
            i_b, e_b = cu_pos[k + 1]
            d = sum(pos[j][0]["thickness_mm"] for j in range(i_a + 1, i_b)) or 1e-3
            self.layer_gap_mm.append(d)
            add(self.node_id[k], self.node_id[k + 1], s.k_dielectric_z * area * self.board_frac / (d * 1e-3))
            length = (d + e_a.get("thickness_mm", 0.035) / 2 + e_b.get("thickness_mm", 0.035) / 2) * 1e-3
            ua, ub, gb = [], [], []
            for x, y, drill, hole_layers in self.board.holes:
                if self.layers[k] not in hole_layers or self.layers[k + 1] not in hole_layers:
                    continue
                i, j = self._index(x, y)
                if i is None:
                    continue
                r = drill / 2 * 1e-3
                tp = s.plating_mm * 1e-3
                ua.append(self.node_id[k, j, i])
                ub.append(self.node_id[k + 1, j, i])
                gb.append(K_COPPER * math.pi * ((r + tp) ** 2 - r ** 2) / length)
            if ua:
                add(np.array(ua), np.array(ub), np.array(gb))

        self._cond = (np.concatenate(rows) if rows else np.empty(0, int),
                      np.concatenate(cols) if cols else np.empty(0, int),
                      np.concatenate(vals) if vals else np.empty(0))

    def _index(self, x, y):
        i = int(round((x - self.x0) / self.h))
        j = int(round((y - self.y0) / self.h))
        if 0 <= i <= self.nx and 0 <= j <= self.ny and self.inside[j, i]:
            return i, j
        return None, None

    def _build_surfaces(self):
        """Per outer node: covered (mask) and open area fractions and the emissivities."""
        s = self.s
        eps_cu = s.eps_copper if s.eps_copper is not None else finish_emissivity(self.board.finish)
        self.eps_copper_used = eps_cu
        self.surfaces = []      # (layer index, node ids, area fraction covered, eps open, t_mask, h_conv)
        self.face = {}          # side -> (layer index, covered fraction grid, t_mask mm): heatsink contact
        # fraction of each outer node's board area pressed against a heatsink (no air cooling there)
        self.contact_frac = {"top": np.zeros_like(self.board_frac), "bottom": np.zeros_like(self.board_frac)}
        sides = [("top", 0, s.h_conv_top), ("bottom", len(self.layers) - 1, s.h_conv_bottom)]
        for side, k, h_conv in sides:
            lid = self.layers[k]
            t_mask = _mask_thickness(self.board.stack, side)
            cov_cu = self.copper_coverage.get(lid, np.zeros_like(self.inside, dtype=float))
            if t_mask:
                opened = self._coverage(self.board.mask_open.get(side), sub=4)
                with np.errstate(divide="ignore", invalid="ignore"):
                    opened = np.clip(np.where(self.board_frac > 0, opened / self.board_frac, 0.0), 0.0, 1.0)
                covered = 1.0 - opened
            else:
                opened, covered, t_mask = np.ones_like(cov_cu), np.zeros_like(cov_cu), 0.0
            eps_open = eps_cu * cov_cu + EPS_LAMINATE * (1 - cov_cu)
            self.face[side] = (k, covered, t_mask)
            sel = self.inside
            self.surfaces.append((k, self.node_id[k][sel], covered[sel], eps_open[sel], t_mask, h_conv,
                                  self.board_frac[sel], side))

    # -- components ---------------------------------------------------------

    def pad_nodes(self, ref):
        """Board node ids under the pads of footprint `ref` (nearest node for tiny pads)."""
        found = []
        for lid, poly in self.board.pads.get(ref, []):
            k = self.layer_index.get(lid)
            if k is None:
                continue
            minx, miny, maxx, maxy = poly.bounds
            i0 = max(0, int(math.floor((minx - self.x0) / self.h)))
            i1 = min(self.nx, int(math.ceil((maxx - self.x0) / self.h)))
            j0 = max(0, int(math.floor((miny - self.y0) / self.h)))
            j1 = min(self.ny, int(math.ceil((maxy - self.y0) / self.h)))
            ii, jj = np.meshgrid(np.arange(i0, i1 + 1), np.arange(j0, j1 + 1))
            hit = shapely.contains_xy(poly, self.x0 + ii * self.h, self.y0 + jj * self.h)
            ids = self.node_id[k, jj[hit], ii[hit]]
            ids = ids[ids >= 0]
            if ids.size == 0:
                c = poly.centroid
                i, j = self._index(c.x, c.y)
                if i is not None:
                    ids = np.array([self.node_id[k, j, i]])
            found.extend(ids.tolist())
        return list(dict.fromkeys(found))

    def add_component(self, comp: ComponentThermal, power_w: float, origin: str):
        """Register one component (call before solve)."""
        nodes = self.pad_nodes(comp.ref)
        entry = {"comp": comp, "power": float(power_w or 0.0), "origin": origin, "nodes": nodes,
                 "junction": None, "note": "", "contact": None}
        if comp.role == "heatsink":
            if not comp.theta_sa:
                entry["note"] = "heatsink without theta_SA: ignored"
            else:
                entry["contact"] = self._heatsink_contact(comp, has_pads=bool(nodes))
                if not nodes and entry["contact"] is None:
                    entry["note"] = "heatsink with no pads and no outline over the board: ignored"
                else:
                    entry["junction"] = self.n_board + self.extra_n
                    self.extra_n += 1
        elif not nodes:
            entry["note"] = "no pads on the board's copper layers"
        elif comp.role == "fixed":
            if comp.fixed_c is None:
                entry["note"] = "fixed temperature not given: ignored"
        elif comp.theta_jb:
            entry["junction"] = self.n_board + self.extra_n
            self.extra_n += 1
        self.components.append(entry)
        return entry

    def _heatsink_contact(self, comp, has_pads):
        """A heatsink pressed on the board over an area: its footprint outline (courtyard, else its
        graphics) on its side, clipped to the board. Used for a footprint without pads, or with pads
        and a courtyard drawn as the contact face. Per contact cell, in series: the solder mask where
        it covers the board (stackup thickness / k_mask), then the interface (theta_CS over the whole
        area, else the default paste layer). The covered face loses its air cooling there."""
        s = self.s
        side, graphics = self.board.footprint_graphics.get(comp.ref, ("top", []))
        if has_pads and not any(layer == COURTYARD.get(side) for layer, _pl in graphics):
            return None
        geom = contact_area(side, graphics, self.board.outline)
        if geom is None:
            return None
        k, covered, t_mask = self.face[side]
        cov = self._coverage(geom, sub=4)                       # area fraction of each cell
        with np.errstate(divide="ignore", invalid="ignore"):
            frac = np.clip(np.where(self.board_frac > 0, cov / self.board_frac, 0.0), 0.0, 1.0)
        sel = (cov > 0) & self.inside
        area = cov[sel] * (self.h * 1e-3) ** 2                  # m² in contact per node
        total = float(area.sum())
        if total <= 0:
            return None
        given = comp.theta_cs is not None and comp.theta_cs > 0
        r_paste = comp.theta_cs * total if given else (s.paste_thickness_mm * 1e-3) / s.k_paste   # K m²/W
        r_mask = (t_mask * 1e-3) / s.k_mask if t_mask else 0.0
        c_mask = covered[sel]
        g = area * (c_mask / (r_mask + r_paste) + (1.0 - c_mask) / r_paste)
        self.contact_frac[side] = np.minimum(1.0, self.contact_frac[side] + frac)
        return {"side": side, "layer": self.layers[k], "ids": self.node_id[k][sel], "g": g, "geom": geom,
                "area_mm2": total * 1e6, "theta_cs": r_paste / total, "theta_cs_given": given,
                "mask_fraction": float((c_mask * area).sum() / total), "t_mask_mm": t_mask or 0.0,
                "theta_contact": 1.0 / float(g.sum())}

    def _body_to_air(self, ref):
        """K/W from a component's case top to the air: convection + radiation (eps 0.9) of its body."""
        area = max(self.board.body_area_mm2.get(ref, 4.0), 1.0) * 1e-6
        ta = self.s.ambient_c + KELVIN
        h = self.s.h_conv_top + 0.9 * SIGMA * 4 * ta ** 3
        return 1.0 / (h * area)

    # -- solve --------------------------------------------------------------

    def node_of_points(self, x, y, layer):
        """Board node id for arrays of points (mm) on copper layers (-1 outside the grid)."""
        x, y, layer = np.asarray(x, float), np.asarray(y, float), np.asarray(layer)
        i = np.rint((x - self.x0) / self.h).astype(np.int64)
        j = np.rint((y - self.y0) / self.h).astype(np.int64)
        k = np.array([self.layer_index.get(int(l), -1) for l in np.unique(layer)])
        kmap = dict(zip(np.unique(layer).tolist(), k.tolist()))
        kk = np.array([kmap[int(l)] for l in layer.tolist()]) if layer.size else np.empty(0, int)
        ok = (kk >= 0) & (i >= 0) & (i <= self.nx) & (j >= 0) & (j <= self.ny)
        out = np.full(x.shape, -1, dtype=np.int64)
        out[ok] = self.node_id[kk[ok], j[ok], i[ok]]
        return out

    def solve(self, joule=None, max_iter=30, tol=0.02, t_start=None):
        """Temperatures (°C). joule: (x, y, layer, P) arrays of copper losses (W).
        t_start: temperatures to start the radiation iteration from (e.g. the previous run).

        Returns a ThermalSolution."""
        s = self.s
        n = self.n_board + self.extra_n
        ta = s.ambient_c
        q = np.zeros(n)
        lost = 0.0
        if joule is not None and len(joule[0]):
            ids = self.node_of_points(*joule[:3])
            p = np.asarray(joule[3], float)
            lost = float(p[ids < 0].sum())
            np.add.at(q, ids[ids >= 0], p[ids >= 0])
        r, c, v = self._cond
        rows, cols, vals = [r], [c], [v]
        amb = np.zeros(n)          # conductance to ambient, constant part
        fixed = {}
        for e in self.components:
            comp, nodes, jn = e["comp"], e["nodes"], e["junction"]
            if comp.role == "heatsink":
                if jn is None:
                    continue
                if nodes:                                       # soldered pads
                    g = 1.0 / (max(s.heatsink_contact_k_w, 1e-6) * len(nodes))
                    self._stamp(rows, cols, vals, np.array(nodes), np.full(len(nodes), jn), g)
                c = e.get("contact")
                if c is not None:                               # pressed on the board over an area
                    self._stamp(rows, cols, vals, c["ids"], np.full(len(c["ids"]), jn), c["g"])
                amb[jn] += 1.0 / comp.theta_sa
                continue
            if not nodes:
                continue
            nodes_a = np.array(nodes)
            if comp.role == "fixed":
                if comp.fixed_c is not None:
                    for nd in nodes:
                        fixed[nd] = comp.fixed_c
                continue
            if jn is None:
                q[nodes_a] += e["power"] / len(nodes)
                continue
            g = 1.0 / (comp.theta_jb * len(nodes))
            self._stamp(rows, cols, vals, nodes_a, np.full(len(nodes), jn), g)
            q[jn] += e["power"]
            if comp.theta_jc:
                top = comp.theta_jc + ((comp.theta_cs or 0.0) + comp.theta_sa if comp.theta_sa
                                       else self._body_to_air(comp.ref))
                amb[jn] += 1.0 / top
        base = scipy.sparse.coo_matrix((np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))),
                                       shape=(n, n)).tocsr()

        T = np.array(t_start, float) if t_start is not None and len(t_start) == n else np.full(n, ta)
        fixed_ids = np.array(list(fixed), dtype=np.int64)
        fixed_t = np.array([fixed[i] for i in fixed_ids]) if fixed else np.empty(0)
        iterations = 0
        for iterations in range(1, max_iter + 1):
            g_surf = np.zeros(n)
            for k, ids, covered, eps_open, t_mask, h_conv, frac, side in self.surfaces:
                frac = frac * (1.0 - self.contact_frac[side][self.inside])     # under a heatsink: no air
                tk = T[ids] + KELVIN
                tak = ta + KELVIN
                hr = SIGMA * (tk ** 2 + tak ** 2) * (tk + tak)
                h_cov = h_conv + s.eps_mask * hr
                h_open = h_conv + eps_open * hr
                r_mask = (t_mask * 1e-3) / s.k_mask if t_mask else 0.0
                with np.errstate(divide="ignore"):               # h = 0 (no air): 1/h = inf -> 0 W/K
                    g_area = covered / (1.0 / h_cov + r_mask) + (1 - covered) * h_open
                np.add.at(g_surf, ids, g_area * frac * (self.h * 1e-3) ** 2)
            g_amb = g_surf + amb
            A = base + scipy.sparse.diags(g_amb)
            rhs = q + g_amb * ta
            if fixed_ids.size:
                A = A.tolil()
                for idx, t in zip(fixed_ids, fixed_t):
                    A.rows[idx] = [int(idx)]
                    A.data[idx] = [1.0]
                rhs[fixed_ids] = fixed_t
                A = A.tocsr()
            T_new = _spsolve(A, rhs)
            change = float(np.max(np.abs(T_new - T)))
            T = T_new
            if change < tol:
                break
        to_air = float(np.sum(g_amb * (T - ta)))
        return ThermalSolution(self, T, q_total=float(q.sum()), lost_w=lost, to_air_w=to_air,
                               iterations=iterations)

    @staticmethod
    def _stamp(rows, cols, vals, u, v, g):
        g = np.broadcast_to(np.asarray(g, float), u.shape)
        rows.extend([u, v, u, v])
        cols.extend([u, v, v, u])
        vals.extend([g, g, -g, -g])


def _spsolve(A, rhs):
    if pypardiso is not None:
        try:
            return pypardiso.spsolve(A.tocsr(), rhs)
        except Exception:
            pass
    return scipy.sparse.linalg.spsolve(A.tocsc(), rhs)


class ThermalSolution:
    def __init__(self, model: ThermalModel, T, q_total, lost_w, to_air_w, iterations):
        self.model = model
        self.T = T
        self.q_total = q_total
        self.lost_w = lost_w            # copper losses outside the board grid (should be ~0)
        self.to_air_w = to_air_w        # heat leaving to the air (= input, at steady state)
        self.iterations = iterations

    def temperature_at(self, x, y, layer):
        ids = self.model.node_of_points(x, y, layer)
        out = np.full(ids.shape, self.model.s.ambient_c)
        out[ids >= 0] = self.T[ids[ids >= 0]]
        return out

    def layer_grids(self):
        """{layer id: (values [xi, yi] float32, NaN outside the board)} for display."""
        m = self.model
        out = {}
        for k, lid in enumerate(m.layers):
            vals = np.full((m.nx + 1, m.ny + 1), np.nan, dtype=np.float32)
            ids = m.node_id[k]
            sel = ids >= 0
            vt = np.full(ids.shape, np.nan)
            vt[sel] = self.T[ids[sel]]
            out[lid] = vt.T.astype(np.float32)
        return out

    def component_results(self) -> List[ComponentResult]:
        res = []
        for e in self.model.components:
            comp = e["comp"]
            nodes = e["nodes"]
            tb = float(np.mean(self.T[nodes])) if nodes else None
            tj = float(self.T[e["junction"]]) if e["junction"] is not None and comp.role == "component" else None
            to_board = None
            if tj is not None and tb is not None and comp.theta_jb:
                to_board = (tj - tb) / comp.theta_jb
            r = ComponentResult(comp.ref, e["power"], e["origin"], tj, tb, to_board, e["note"],
                                tj_max=comp.tj_max if comp.role == "component" else None)
            if comp.role == "heatsink" and e["junction"] is not None:
                ts = float(self.T[e["junction"]])
                r.note = r.note or f"heatsink at {ts:.1f} °C, removes {(ts - self.model.s.ambient_c) / comp.theta_sa:.2f} W"
                c = e.get("contact")
                if c is not None:
                    s = self.model.s
                    how = "given" if c["theta_cs_given"] else (f"paste {s.paste_thickness_mm * 1000:.0f} µm, "
                                                              f"{s.k_paste:g} W/mK")
                    r.note += (f"; contact {c['area_mm2']:.0f} mm² on the {c['side']}, θCS {c['theta_cs']:.3g} K/W "
                               f"({how}), {100 * c['mask_fraction']:.0f} % under solder mask "
                               f"({c['t_mask_mm'] * 1000:.0f} µm), board to heatsink {c['theta_contact']:.3g} K/W")
            res.append(r)
        return res

    def heatsinks(self):
        """[{ref, layer, rings, t, removed_w}] of the heatsinks pressed on the board (display)."""
        out = []
        for e in self.model.components:
            c = e.get("contact")
            if c is None or e["junction"] is None:
                continue
            ts = float(self.T[e["junction"]])
            geoms = getattr(c["geom"], "geoms", [c["geom"]])
            rings = [np.asarray(g.exterior.coords, float) for g in geoms if hasattr(g, "exterior")]
            out.append({"ref": e["comp"].ref, "layer": c["layer"], "rings": rings, "t": ts,
                        "removed_w": (ts - self.model.s.ambient_c) / e["comp"].theta_sa})
        return out

    @property
    def t_max(self):
        return float(np.max(self.T[: self.model.n_board]))
