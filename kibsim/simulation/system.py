"""Power-tree (multi-rail) DC simulation, independent of any GUI toolkit.

Solves every rail in dependency order (leaves first) so that the current drawn
by downstream regulators is known before the rail feeding them is solved.
Previously this lived in the wx main dialog's ``on_run`` handler.
"""
import math
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

import numpy as np
import shapely

from kibsim.core.models import PowerRail, SeriesElement, VoltageRegulator
from kibsim.kicad.extractor import GeometryExtractor
from kibsim.kicad.outline import extract_board_outline
from kibsim.kicad.overlay import extract_front_overlay
from kibsim.simulation.grid_check import gap_warning, narrow_gaps
from kibsim.simulation.mesh import Mesher, Mesh
from kibsim.simulation.solver import Solver


class PowerTreeCycleError(ValueError):
    """Raised when regulators form a loop between rails."""


@dataclass
class RailResult:
    net_name: str
    mesh: Mesh
    results: Dict[int, float]  # node_id -> voltage
    v_min: float
    v_max: float
    # Seconds per phase: geometry, mesh, setup (source/load mapping), solve
    timings: Dict[str, float] = field(default_factory=dict)
    role: str = "supply"      # "supply", or "return": a return net (e.g. GND) carrying the rails' return currents

    @property
    def drop(self) -> float:
        return self.v_max - self.v_min

    @property
    def elapsed_s(self) -> float:
        return sum(self.timings.values())


@dataclass
class LoadReport:
    """Voltage a load actually sees: V(supply pads) - V(return pads)."""
    rail: str
    ref_des: str
    nominal_v: float
    current: float
    v_supply: Optional[float]           # mean voltage at the load's supply pads
    v_return: Optional[float] = None    # mean voltage at its return pads; None: no return path simulated
    return_net: str = ""

    @property
    def v_load(self) -> Optional[float]:
        if self.v_supply is None:
            return None
        return self.v_supply - (self.v_return or 0.0)


@dataclass
class SeriesReport:
    """Current, resistance, drop and loss of one series element (low-side switch, shunt...)."""
    rail: str
    name: str
    ref_des: str
    current: float                    # A
    resistance_ohm: float             # at the temperature used
    temperature_c: Optional[float] = None   # None: R at its 25 °C value
    v_from: Optional[float] = None    # mean voltage at its from pads (e.g. drain)
    v_to: Optional[float] = None      # mean voltage at its to pads (e.g. source, on GND)

    @property
    def drop(self) -> float:
        return self.current * self.resistance_ohm

    @property
    def power_w(self) -> float:
        return self.current ** 2 * self.resistance_ohm


def element_currents(rail: PowerRail):
    """({id(element): current}, [problems]): each load returning on another net than the rail's
    return net sends its current through the chain of series elements from that net to the
    return net."""
    currents = {id(e): 0.0 for e in rail.series_elements}
    problems = []
    by_from = {}
    for e in rail.series_elements:
        by_from.setdefault(e.from_net, []).append(e)
    for load in rail.loads:
        net = load.return_net
        if not net or net == rail.return_net_name or not load.total_current:
            continue
        seen = set()
        while net != rail.return_net_name:
            options = by_from.get(net, [])
            if len(options) != 1 or net in seen:
                problems.append(
                    f"{load.component_ref.ref_des}: its return on {load.return_net} does not lead to "
                    f"{rail.return_net_name or 'a return net'} through the series elements of {rail.net_name}"
                    + (f" ({len(options)} elements start at {net})" if len(options) > 1 else ""))
                break
            seen.add(net)
            currents[id(options[0])] += load.total_current
            net = options[0].to_net
    return currents, problems


def format_series_report(rep: "SeriesReport") -> str:
    t = f" at {rep.temperature_c:.0f} °C" if rep.temperature_c is not None else ""
    return (f"{rep.current:g} A, R {rep.resistance_ohm * 1e3:.3f} mΩ{t}, drop {rep.drop * 1e3:.2f} mV, "
            f"loss {rep.power_w:.3f} W")


@dataclass
class SystemResult:
    stackup: dict
    solve_order: List[str] = field(default_factory=list)
    rails: Dict[str, RailResult] = field(default_factory=dict)  # in solve order
    elapsed_s: float = 0.0  # wall time of the whole run, incl. stackup and skipped rails
    board_outline: list = field(default_factory=list)  # Edge.Cuts polylines, (N, 2) arrays in mm
    board_overlay: object = None  # front silkscreen / mask openings (kicad.overlay.BoardOverlay), display only
    warnings: List[str] = field(default_factory=list)  # e.g. mesh step too coarse for the copper
    load_reports: List[LoadReport] = field(default_factory=list)
    series_reports: List[SeriesReport] = field(default_factory=list)


def format_timings(timings: Dict[str, float]) -> str:
    """e.g. 'geometry 0.42 s, mesh 1.30 s, setup 0.05 s, solve 0.88 s'."""
    return ", ".join(f"{phase} {secs:.2f} s" for phase, secs in timings.items())


def build_rail_dependency_graph(rails: List[PowerRail]) -> Dict[str, List[str]]:
    """rail_name -> names of the rails it is fed from (via regulators)."""
    graph = {rail.net_name: [] for rail in rails}
    for rail in rails:
        for reg in rail.child_regulators:
            if reg.output_rail_name in graph:
                graph[reg.output_rail_name].append(rail.net_name)
    return graph


def topological_sort_rails(rails: List[PowerRail]) -> List[PowerRail]:
    """Sort rails leaves first (outputs before the rails feeding them).

    Raises PowerTreeCycleError if the regulators form a cycle.
    """
    graph = build_rail_dependency_graph(rails)
    visited, rec_stack, order = set(), set(), []

    def dfs(name):
        if name in rec_stack:
            raise PowerTreeCycleError(f"Cycle detected in power rail dependencies involving '{name}'")
        if name in visited:
            return
        visited.add(name)
        rec_stack.add(name)
        for dep in graph.get(name, []):
            dfs(dep)
        rec_stack.remove(name)
        order.append(name)

    for rail in rails:
        if rail.net_name not in visited:
            dfs(rail.net_name)

    order.reverse()
    by_name = {r.net_name: r for r in rails}
    return [by_name[n] for n in order]


def regulator_input_current(reg: VoltageRegulator, output_current: float,
                            input_voltage: float, output_voltage: float) -> float:
    """Current a regulator draws from its input rail for a given output current."""
    if reg.reg_type == "SWITCHING":
        # Power conservation: P_in = P_out / efficiency
        p_out = output_current * output_voltage
        p_in = p_out / reg.efficiency if reg.efficiency > 0 else p_out
        return p_in / input_voltage if input_voltage > 0 else 0.0
    # LINEAR (and unknown types): input current equals output current
    return output_current


def nodes_in_polygon(mesh: Mesh, layer, polygon) -> List[int]:
    """Mesh nodes of `layer` whose grid points lie inside `polygon` (mm)."""
    x0, y0 = mesh.grid_origin
    step = mesh.grid_step
    minx, miny, maxx, maxy = polygon.bounds
    i = np.arange(max(0, math.floor((minx - x0) / step)), math.ceil((maxx - x0) / step) + 1)
    j = np.arange(max(0, math.floor((miny - y0) / step)), math.ceil((maxy - y0) / step) + 1)
    if i.size == 0 or j.size == 0:
        return []
    ii, jj = np.meshgrid(i, j)
    region = polygon.buffer(1e-5)  # include points exactly on the edge, as the mesher does
    shapely.prepare(region)
    inside = shapely.contains_xy(region, x0 + ii * step, y0 + jj * step)
    found = []
    for xi, yi in zip(ii[inside].tolist(), jj[inside].tolist()):
        nid = mesh.node_map.get((xi, yi, layer))
        if nid is not None:
            found.append(nid)
    return found


def nearest_node(mesh: Mesh, x_mm, y_mm, layer, radius_mm):
    """Closest mesh node of `layer` to (x, y) within radius_mm, or None."""
    x0, y0 = mesh.grid_origin
    step = mesh.grid_step
    cx, cy = (x_mm - x0) / step, (y_mm - y0) / step
    r = max(1, math.ceil(radius_mm / step))
    best, best_d = None, None
    for xi in range(int(round(cx)) - r, int(round(cx)) + r + 1):
        for yi in range(int(round(cy)) - r, int(round(cy)) + r + 1):
            nid = mesh.node_map.get((xi, yi, layer))
            if nid is not None:
                d = (xi - cx) ** 2 + (yi - cy) ** 2
                if best_d is None or d < best_d:
                    best, best_d = nid, d
    return best if best_d is not None and best_d * step * step <= radius_mm ** 2 else None


def _get_val(obj, attr_name, default=None):
    """Robustly get attribute value from a kipy object (property or getter)."""
    if obj is None:
        return default
    if hasattr(obj, attr_name):
        val = getattr(obj, attr_name)
        if val is not None:
            return val
    for prefix in ["get_", ""]:
        method_name = prefix + attr_name
        if hasattr(obj, method_name):
            try:
                val = getattr(obj, method_name)()
                if val is not None:
                    return val
            except Exception:
                pass
    return default


class SystemSimulator:
    def __init__(self, board, debug: bool = False, log_callback: Optional[Callable[[str], None]] = None):
        self.board = board
        self.debug = debug
        self.log_callback = log_callback
        # Electro-thermal runs solve the same nets several times: keep their meshes, and let
        # the caller rescale each mesh's conductances (copper resistance at temperature).
        self.cache_meshes = False
        self._mesh_cache = {}
        self.mesh_hook: Optional[Callable[[str, Mesh], None]] = None
        # Temperatures (°C) of series elements by reference, for R(T) (set by electro-thermal runs)
        self.element_temperatures: Dict[str, float] = {}

    def log(self, msg: str):
        if self.log_callback:
            self.log_callback(msg)
        else:
            print(msg)

    # -- board lookups -----------------------------------------------------

    def _get_board_items(self, attr_name):
        if hasattr(self.board, attr_name):
            return getattr(self.board, attr_name)
        method_name = f"get_{attr_name}"
        if hasattr(self.board, method_name):
            try:
                return getattr(self.board, method_name)()
            except Exception:
                pass
        return []

    def get_mesh_nodes(self, mesh: Mesh, ref_des: str, pad_names: List[str]) -> List[int]:
        """Mesh node ids under the given pads of a footprint (all pads if none given)."""
        debug = self.debug
        if debug:
            self.log(f"  [_get_mesh_nodes] Looking up {ref_des} pads={pad_names}")
        nodes = []

        found_fp = None
        for fp in self._get_board_items('footprints'):
            ref = _get_val(fp, 'reference', _get_val(fp, 'ref_des', ''))
            if not ref:
                ref_field = _get_val(fp, 'reference_field')
                if ref_field:
                    text = _get_val(ref_field, 'text')
                    if text:
                        ref = _get_val(text, 'value', '')
            if ref == ref_des:
                found_fp = fp
                break

        if not found_fp:
            if debug:
                self.log(f"  Warning: Footprint {ref_des} not found.")
            return []

        pads = _get_val(found_fp, 'pads')
        if pads is None:
            defn = _get_val(found_fp, 'definition')
            pads = _get_val(defn, 'pads', [])

        if not pad_names:
            target_pads = pads
        else:
            target_pads = [p for p in pads if _get_val(p, 'number', _get_val(p, 'name', '')) in pad_names]

        if not target_pads:
            if debug:
                self.log(f"  No pads found for {ref_des} matching {pad_names}")
            return []

        # Each pad only touches the mesh on its own copper layers, and over its whole
        # copper area (exact outline from KiCad, like the geometry extraction).
        extractor = self._get_extractor()
        copper = set(extractor.get_board_stackup()['copper'])
        net_pads = []
        for p in target_pads:
            layers = [lid for lid in extractor._pad_layers(p) if lid in copper]
            if layers:
                net_pads.append((p, layers))
            elif debug:
                self.log(f"  Pad {ref_des}.{_get_val(p, 'number', '?')} has no copper layer in the stackup.")

        for lid, poly in extractor._pad_polygons(net_pads):
            found = nodes_in_polygon(mesh, lid, poly)
            if not found:
                # Pad smaller than the mesh step: use the nearest node on its layer
                c = poly.centroid
                b = poly.bounds
                radius = max(b[2] - b[0], b[3] - b[1]) / 2 + 1.5 * mesh.grid_step
                nid = nearest_node(mesh, c.x, c.y, lid, radius)
                found = [nid] if nid is not None else []
            if not found and debug:
                self.log(f"  Pad of {ref_des} on layer {lid} at ({poly.centroid.x:.2f},{poly.centroid.y:.2f}) not on mesh.")
            nodes.extend(found)

        return list(dict.fromkeys(nodes))

    def _get_extractor(self):
        """Geometry extractor of the current run (created on demand)."""
        if getattr(self, "_extractor", None) is None:
            self._extractor = GeometryExtractor(self.board, debug=self.debug, log_callback=self.log)
        return self._extractor

    # -- simulation --------------------------------------------------------

    def run(self, rails: List[PowerRail], grid_size_mm: float = 0.1) -> SystemResult:
        """Solve all rails. Raises PowerTreeCycleError or extraction errors.

        1. Currents through the power tree (loads are constant-current, so every
           current is known before anything is solved).
        2. Each return net (e.g. GND) once, with the return currents of all rails
           using it: the return pins of the top-level sources are the 0 V
           reference, loads push their current in at their return pins, each
           regulator's GND pin draws I_out - I_in.
        3. Each supply rail. A source / regulator output sits at its nominal
           voltage plus the return-net potential at its own return / GND pins
           (a regulator regulates relative to its own ground).
        4. The voltage each load sees: V(supply pins) - V(return pins).
        Rails without a return net (or items without return pins) behave as
        before: voltages absolute, no return path.
        """
        t_run = time.perf_counter()
        debug = self.debug
        grid_size_mm = max(grid_size_mm, 0.01)

        extractor = GeometryExtractor(self.board, debug=debug, log_callback=self.log)
        self._extractor = extractor  # also used to map source/load pads onto the mesh
        stackup = extractor.get_board_stackup()

        sorted_rails = topological_sort_rails(rails)
        rail_by_name = {r.net_name: r for r in rails}
        return_nets = sorted({r.return_net_name for r in rails if r.return_net_name})
        for net in return_nets:
            if net in rail_by_name:
                self.log(f"Note: {net} is a return net, so it is simulated with the return currents of the "
                         f"rails using it; its own rail entry (sources/loads) is ignored.")
        supply_rails = [r for r in sorted_rails if r.net_name not in return_nets]

        result = SystemResult(stackup=stackup, solve_order=return_nets + [r.net_name for r in supply_rails])
        self.log(f"Rail solve order: {' -> '.join(result.solve_order)}")

        # Board outline (Edge.Cuts) for display only
        result.board_outline = extract_board_outline(self.board, log=self.log)
        self.log(f"Board outline: {len(result.board_outline)} Edge.Cuts polyline(s)")
        if getattr(self, "_overlay", None) is None:          # once per simulator (coupled runs repeat run())
            self._overlay = extract_front_overlay(self.board, log=self.log)
        result.board_overlay = self._overlay

        fed_by_regulator = {reg.output_rail_name for r in rails for reg in r.child_regulators}

        # 1. Currents, leaves first: rail totals and each regulator's input/output current
        rail_total_current = {}
        reg_currents = {}   # id(reg) -> (I_in, I_out)
        for rail in supply_rails:
            total = sum(load.total_current for load in rail.loads)
            for reg in rail.child_regulators:
                i_out = rail_total_current.get(reg.output_rail_name, 0.0)
                out_rail = rail_by_name.get(reg.output_rail_name)
                output_v = out_rail.nominal_voltage if out_rail else 0.0
                i_in = regulator_input_current(reg, i_out, rail.nominal_voltage, output_v) if i_out else 0.0
                reg_currents[id(reg)] = (i_in, i_out)
                total += i_in
            rail_total_current[rail.net_name] = total

        # 2. Return nets
        solved_return = {}  # net -> RailResult
        for net in return_nets:
            rr = self._solve_return_net(net, supply_rails, rail_by_name, reg_currents, extractor, stackup,
                                        grid_size_mm, result)
            if rr is not None:
                solved_return[net] = rr
                result.rails[net] = rr

        # 2b. Nets behind series elements (e.g. a low-side switch's drain net), from the return
        # net outwards: the element's from pads sit at V(to pads) + I x R(T)
        for rail in supply_rails:
            returns_elsewhere = any(l.return_net and l.return_net != rail.return_net_name for l in rail.loads)
            if rail.series_elements or returns_elsewhere:
                self._solve_series_nets(rail, extractor, stackup, grid_size_mm, result, solved_return)

        def return_potential(rail, ref_des, pad_names, net=None):
            """Mean return-net voltage at the given pads, or None (no return path simulated)."""
            rr = solved_return.get(net or rail.return_net_name)
            if rr is None or not pad_names:
                return None
            return self._mean_voltage(rr, ref_des, pad_names)

        # 3. Supply rails
        load_nodes = {}   # (rail name, load index) -> nodes of its supply pads
        for rail in supply_rails:
            self.log(f"Processing Rail: {rail.net_name} (Sources: {len(rail.sources)}, Loads: {len(rail.loads)})")

            # Without a source (explicit, or a regulator feeding it) the rail cannot be
            # solved: skip it before the expensive geometry extraction and meshing.
            if not rail.sources and rail.net_name not in fed_by_regulator:
                self.log(f"  Skipping {rail.net_name}: no voltage source "
                         f"(add a source, or a regulator whose output feeds this rail).")
                continue

            meshed = self._mesh_net(rail.net_name, extractor, stackup, grid_size_mm, result)
            if meshed is None:
                continue
            mesh, timings = meshed

            t = time.perf_counter()
            solver_sources, solver_loads = [], []

            # B1. Explicit sources, relative to their return pins
            for src in rail.sources:
                ref = src.component_ref.ref_des
                nodes = self.get_mesh_nodes(mesh, ref, src.pad_names)
                if debug:
                    self.log(f"  Source {ref} pads {src.pad_names} -> {len(nodes)} nodes")
                if not nodes:
                    self.log(f"  WARNING: Source {ref} pads {src.pad_names} found NO mesh nodes!")
                offset = return_potential(rail, ref, src.return_pad_names) or 0.0
                for nid in nodes:
                    solver_sources.append({'node_id': nid, 'voltage': rail.nominal_voltage + offset})

            # B2. Regulators whose output feeds this rail act as sources, relative to their GND pins
            for other_rail in rails:
                for reg in other_rail.child_regulators:
                    if reg.output_rail_name != rail.net_name:
                        continue
                    nodes = self.get_mesh_nodes(mesh, reg.output_ref_des, reg.output_pad_names)
                    if debug:
                        self.log(f"  Regulator {reg.name} output {reg.output_ref_des} pads {reg.output_pad_names} -> {len(nodes)} nodes")
                    if not nodes:
                        self.log(f"  WARNING: Regulator {reg.name} output {reg.output_ref_des} pads {reg.output_pad_names} found NO mesh nodes!")
                    offset = return_potential(rail, reg.gnd_ref_des or reg.output_ref_des, reg.gnd_pad_names)
                    if offset:
                        self.log(f"  Regulator {reg.name}: GND pin at {offset * 1e3:+.2f} mV, "
                                 f"output {rail.nominal_voltage + offset:.4f} V")
                    for nid in nodes:
                        solver_sources.append({'node_id': nid, 'voltage': rail.nominal_voltage + (offset or 0.0)})

            # B3. Explicit loads
            for k, load in enumerate(rail.loads):
                nodes = self.get_mesh_nodes(mesh, load.component_ref.ref_des, load.pad_names)
                load_nodes[(rail.net_name, k)] = nodes
                if not nodes:
                    continue
                i_per_node = load.total_current / len(nodes)
                for nid in nodes:
                    solver_loads.append({'node_id': nid, 'current': i_per_node})

            # B4. Downstream regulators draw current from this rail (outputs already known)
            for reg in rail.child_regulators:
                input_current, total_output_current = reg_currents.get(id(reg), (0.0, 0.0))
                if total_output_current == 0:
                    if debug:
                        self.log(f"  Regulator {reg.name} has no load on output rail {reg.output_rail_name}")
                    continue
                if input_current == 0:
                    continue

                nodes = self.get_mesh_nodes(mesh, reg.input_ref_des, reg.input_pad_names)
                if not nodes:
                    self.log(f"  WARNING: Regulator {reg.name} input at {reg.input_ref_des} pads {reg.input_pad_names} found NO mesh nodes!")
                    continue

                i_per_node = input_current / len(nodes)
                for nid in nodes:
                    solver_loads.append({'node_id': nid, 'current': i_per_node})

                if debug:
                    self.log(f"  Regulator {reg.name} draws {input_current:.2f}A from {rail.net_name} ({reg.reg_type})")

            timings["setup"] = time.perf_counter() - t

            rail_result = self._solve(rail.net_name, mesh, solver_sources, solver_loads, timings, "supply")
            if rail_result is not None:
                result.rails[rail.net_name] = rail_result

        # 4. What each load sees
        for rail in supply_rails:
            rr = result.rails.get(rail.net_name)
            for k, load in enumerate(rail.loads):
                nodes = load_nodes.get((rail.net_name, k), [])
                v_sup = _mean([rr.results.get(n) for n in nodes]) if rr is not None else None
                ret_net = load.return_net or rail.return_net_name
                v_ret = return_potential(rail, load.component_ref.ref_des, load.return_pad_names, ret_net)
                rep = LoadReport(rail.net_name, load.component_ref.ref_des, rail.nominal_voltage,
                                 load.total_current, v_sup, v_ret,
                                 ret_net if v_ret is not None else "")
                result.load_reports.append(rep)
                if rep.v_load is not None:
                    self.log(f"  Load {rep.ref_des} on {rail.net_name}: {format_load_report(rep)}")

        result.elapsed_s = time.perf_counter() - t_run
        self.log(f"Simulation finished in {result.elapsed_s:.2f} s")
        return result

    # -- run() helpers ----------------------------------------------------------

    def _mesh_net(self, net, extractor, stackup, grid_size_mm, result):
        """Geometry, coarse-grid check and mesh of one net: (mesh, timings), or None."""
        key = (net, grid_size_mm)
        if self.cache_meshes and key in self._mesh_cache:
            mesh = self._mesh_cache[key]
            if self.mesh_hook is not None:
                self.mesh_hook(net, mesh)
            return mesh, {"mesh (reused)": 0.0}
        meshed = self._build_mesh(net, extractor, stackup, grid_size_mm, result)
        if meshed is not None:
            if self.cache_meshes:
                self._mesh_cache[key] = meshed[0]
            if self.mesh_hook is not None:
                self.mesh_hook(net, meshed[0])
        return meshed

    def _build_mesh(self, net, extractor, stackup, grid_size_mm, result):
        timings = {}
        t = time.perf_counter()
        geo = extractor.get_net_geometry(net)
        timings["geometry"] = time.perf_counter() - t
        if not geo:
            self.log(f"  Skipping {net}: No geometry.")
            return None

        # Mesh step vs. the gaps in the copper (narrower gaps may be bridged)
        t = time.perf_counter()
        for lid, poly in geo.items():
            gaps = narrow_gaps(poly, grid_size_mm)
            if gaps:
                name = stackup.get("copper", {}).get(lid, {}).get("name", str(lid))
                msg = gap_warning(net, name, gaps, grid_size_mm)
                result.warnings.append(msg)
                self.log(f"  {msg}")
        timings["check"] = time.perf_counter() - t

        t = time.perf_counter()
        mesher = Mesher(self.board, debug=self.debug, log_callback=self.log)
        mesh = mesher.generate_mesh(net, geo, stackup, grid_size_mm=grid_size_mm)
        timings["mesh"] = time.perf_counter() - t
        if len(mesh.nodes) == 0:
            self.log(f"  Skipping {net}: Mesh empty.")
            return None
        return mesh, timings

    def _solve(self, net, mesh, sources, loads, timings, role):
        """Solve one mesh; RailResult or None."""
        if not sources:
            self.log(f"  Warning: No sources for {net}. Skipping solve.")
            return None
        t = time.perf_counter()
        solver = Solver(debug=self.debug, log_callback=self.log)
        results = solver.solve(mesh, sources, loads)
        timings["solve"] = time.perf_counter() - t
        if not results:
            self.log(f"  Solved {net}: No result. [{format_timings(timings)}]")
            return None
        v_vals = list(results.values())
        rr = RailResult(net, mesh, results, min(v_vals), max(v_vals), timings, role)
        what = "Rise" if role == "return" else "Drop"
        self.log(f"  Solved {net}: {what} {rr.drop:.4f} V "
                 f"[{len(mesh.nodes):,} nodes, {rr.elapsed_s:.2f} s: {format_timings(timings)}]")
        return rr

    def _solve_series_nets(self, rail, extractor, stackup, grid_size_mm, result, solved):
        """Solve the nets between the rail's loads and its return net, behind series elements.

        Each element's from pads are held at V(to pads, on the already solved net) + I x R(T);
        the loads returning on that net push their current in at their return pads, and
        elements ending on it (a chain) push theirs in at their to pads."""
        currents, problems = element_currents(rail)
        for msg in problems:
            result.warnings.append(f"WARNING: {msg}")
            self.log(f"  WARNING: {msg}")
        pending = [e for e in rail.series_elements if currents.get(id(e))]
        for e in rail.series_elements:
            if not currents.get(id(e)):
                self.log(f"  Note: series element {e.name} carries no current (no load returns through it).")
        progress = True
        while pending and progress:
            progress = False
            for e in list(pending):
                if e.to_net not in solved:
                    continue
                if e.from_net in solved:
                    pending.remove(e)
                    continue
                group = [x for x in pending if x.from_net == e.from_net and x.to_net in solved]
                self._solve_series_net(e.from_net, group, rail, currents, extractor, stackup, grid_size_mm,
                                       result, solved)
                for x in group:
                    pending.remove(x)
                progress = True
        for e in pending:
            msg = (f"series element {e.name}: its to net {e.to_net} is not simulated (needs a source return "
                   f"pin there, or another element leading to {rail.return_net_name})")
            result.warnings.append(f"WARNING: {msg}")
            self.log(f"  WARNING: {msg}")

    def _solve_series_net(self, net, elements, rail, currents, extractor, stackup, grid_size_mm, result, solved):
        self.log(f"Processing net behind series element(s) {', '.join(e.name for e in elements)}: {net}")
        meshed = self._mesh_net(net, extractor, stackup, grid_size_mm, result)
        if meshed is None:
            return
        mesh, timings = meshed
        t = time.perf_counter()
        sources, loads = [], []
        for e in elements:
            i = currents[id(e)]
            temp = self.element_temperatures.get(e.ref_des)
            r = e.resistance_at(temp)
            v_to = self._mean_voltage(solved[e.to_net], e.ref_des, e.to_pads)
            if v_to is None:
                self.log(f"  WARNING: Series element {e.name}: pads {e.to_pads} not found on {e.to_net}.")
                v_to = 0.0
            v_from = v_to + i * r
            nodes = self.get_mesh_nodes(mesh, e.ref_des, e.from_pads)
            if not nodes:
                self.log(f"  WARNING: Series element {e.name} pads {e.from_pads} found NO mesh nodes on {net}!")
            sources.extend({'node_id': n, 'voltage': v_from} for n in nodes)
            rep = SeriesReport(rail.net_name, e.name, e.ref_des, i, r, temp, v_from, v_to)
            result.series_reports.append(rep)
            self.log(f"  Series element {e.name}: {format_series_report(rep)}")
        for load in rail.loads:
            if load.return_net == net and load.return_pad_names and load.total_current:
                nodes = self.get_mesh_nodes(mesh, load.component_ref.ref_des, load.return_pad_names)
                if not nodes:
                    self.log(f"  WARNING: Load {load.component_ref.ref_des} return pads {load.return_pad_names} "
                             f"found NO mesh nodes on {net}!")
                    continue
                loads.extend({'node_id': n, 'current': -load.total_current / len(nodes)} for n in nodes)
        for x in rail.series_elements:          # a chain: elements ending on this net
            if x.to_net == net and currents.get(id(x)):
                nodes = self.get_mesh_nodes(mesh, x.ref_des, x.to_pads)
                loads.extend({'node_id': n, 'current': -currents[id(x)] / len(nodes)} for n in nodes)
        timings["setup"] = time.perf_counter() - t
        rr = self._solve(net, mesh, sources, loads, timings, "return")
        if rr is not None:
            solved[net] = rr
            result.rails[net] = rr

    def _mean_voltage(self, rail_result, ref_des, pad_names):
        nodes = self.get_mesh_nodes(rail_result.mesh, ref_des, pad_names)
        return _mean([rail_result.results.get(n) for n in nodes])

    def _solve_return_net(self, net, supply_rails, rail_by_name, reg_currents, extractor, stackup,
                          grid_size_mm, result):
        """Simulate return net `net` with the return currents of every rail using it."""
        users = [r for r in supply_rails if r.return_net_name == net]
        self.log(f"Processing Return Net: {net} (for {', '.join(r.net_name for r in users) or 'no rail'})")

        # Reference: return pins of the top-level sources (rails with an explicit source)
        refs = [(r, s) for r in users for s in r.sources if s.return_pad_names]
        if not refs:
            msg = (f"WARNING: return net {net}: no source has a return pin on it, so it has no 0 V "
                   f"reference and is not simulated; loads on it are reported without return path.")
            result.warnings.append(msg)
            self.log(f"  {msg}")
            return None

        meshed = self._mesh_net(net, extractor, stackup, grid_size_mm, result)
        if meshed is None:
            return None
        mesh, timings = meshed

        t = time.perf_counter()
        sources, loads = [], []
        for _rail, src in refs:
            nodes = self.get_mesh_nodes(mesh, src.component_ref.ref_des, src.return_pad_names)
            if not nodes:
                self.log(f"  WARNING: Source {src.component_ref.ref_des} return pads {src.return_pad_names} "
                         f"found NO mesh nodes on {net}!")
            sources.extend({'node_id': n, 'voltage': 0.0} for n in nodes)

        # Loads push their current into the return net (a negative draw)
        for rail in users:
            for load in rail.loads:
                if not load.return_pad_names or not load.total_current:
                    continue
                if load.return_net and load.return_net != net:
                    continue          # returns through series elements: injected below at their pins
                nodes = self.get_mesh_nodes(mesh, load.component_ref.ref_des, load.return_pad_names)
                if not nodes:
                    self.log(f"  WARNING: Load {load.component_ref.ref_des} return pads {load.return_pad_names} "
                             f"found NO mesh nodes on {net}!")
                    continue
                loads.extend({'node_id': n, 'current': -load.total_current / len(nodes)} for n in nodes)

        # Series elements ending on this net (e.g. a low-side switch's source pins) push the
        # current of the loads behind them into it
        for rail in users:
            currents, _problems = element_currents(rail)
            for e in rail.series_elements:
                i = currents.get(id(e), 0.0)
                if e.to_net != net or not i:
                    continue
                nodes = self.get_mesh_nodes(mesh, e.ref_des, e.to_pads)
                if not nodes:
                    self.log(f"  WARNING: Series element {e.name} pads {e.to_pads} found NO mesh nodes on {net}!")
                    continue
                loads.extend({'node_id': n, 'current': -i / len(nodes)} for n in nodes)

        # Regulator GND pins: the regulator draws I_out - I_in from the return net
        for rail in supply_rails:
            for reg in rail.child_regulators:
                out_rail = rail_by_name.get(reg.output_rail_name)
                if out_rail is None or out_rail.return_net_name != net:
                    continue
                i_in, i_out = reg_currents.get(id(reg), (0.0, 0.0))
                if not reg.gnd_pad_names:
                    if i_out:
                        self.log(f"  Note: regulator {reg.name} has no GND pin: its ground current "
                                 f"({(i_out - i_in) * 1e3:.0f} mA) is not modelled on {net}.")
                    continue
                draw = i_out - i_in
                if abs(draw) < 1e-12:
                    continue
                nodes = self.get_mesh_nodes(mesh, reg.gnd_ref_des or reg.output_ref_des, reg.gnd_pad_names)
                if not nodes:
                    self.log(f"  WARNING: Regulator {reg.name} GND pads {reg.gnd_pad_names} found NO mesh nodes on {net}!")
                    continue
                loads.extend({'node_id': n, 'current': draw / len(nodes)} for n in nodes)
        timings["setup"] = time.perf_counter() - t

        return self._solve(net, mesh, sources, loads, timings, "return")


def _mean(values):
    vals = [v for v in values if v is not None]
    return float(np.mean(vals)) if vals else None


def format_load_report(rep: LoadReport) -> str:
    """e.g. '3.2410 V (nominal 3.300 V: -59.0 mV; supply -41.0 mV, return +18.0 mV on GND)'."""
    if rep.v_load is None:
        return "no result"
    total = (rep.v_load - rep.nominal_v) * 1e3
    supply = (rep.v_supply - rep.nominal_v) * 1e3
    text = f"{rep.v_load:.4f} V (nominal {rep.nominal_v:.3f} V: {total:+.1f} mV"
    if rep.v_return is not None:
        text += f"; supply {supply:+.1f} mV, return {rep.v_return * 1e3:+.1f} mV on {rep.return_net}"
    return text + ")"
