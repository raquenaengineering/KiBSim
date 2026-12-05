"""Electro-thermal run: DC power tree + board temperature, optionally coupled.

1. The DC power tree is solved as in DC Drop (copper resistivity at 20 °C).
2. Heat sources: the I²R loss of every DC mesh connection, the regulators' losses
   (linear (Vin - Vout) I, switching Pout (1/eta - 1)), the loads' V x I (if enabled) and
   any power given per component (Thermal_P field or the window).
3. The board temperature (thermal.model).
4. Coupling: every DC mesh connection's conductance is divided by 1 + alpha (T - 20 °C) at
   its temperature, the DC tree is solved again (meshes reused), and so on until the
   temperatures change by less than the tolerance.

run_thermal is the child-process entry point (like simulation.process.run_simulation).
"""
import time
import traceback
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import numpy as np

from kibsim.simulation.system import (
    PowerTreeCycleError, SystemResult, SystemSimulator, regulator_input_current, topological_sort_rails,
)
from kibsim.thermal.model import (
    ALPHA_COPPER, T_REF_RESISTIVITY, ComponentResult, ComponentThermal, ThermalModel, ThermalSettings,
)


@dataclass
class ThermalSystemResult:
    dc: SystemResult                          # the (temperature-corrected) DC result, slimmed
    temperature: Dict[int, np.ndarray]        # layer -> [xi, yi] °C, NaN outside the board
    grid: tuple                               # (x0, y0, step) of the temperature grids
    ambient_c: float
    components: List[ComponentResult] = field(default_factory=list)
    history: List[float] = field(default_factory=list)      # T max after each iteration
    joule_w: Dict[str, float] = field(default_factory=dict) # copper loss per net
    component_w: float = 0.0
    to_air_w: float = 0.0
    t_max: float = 0.0
    t_max_at: tuple = ()                      # (layer, x, y)
    converged: bool = True
    eps_copper: float = 0.0
    finish: str = ""
    stack_source: str = ""
    warnings: List[str] = field(default_factory=list)
    elapsed_s: float = 0.0

    # The DC window's helpers (calibration, rail tabs) look at these
    @property
    def rails(self):
        return self.dc.rails

    @property
    def stackup(self):
        return self.dc.stackup

    @property
    def board_outline(self):
        return self.dc.board_outline


def component_powers(rails, loads_dissipate=True):
    """{ref: [(watts, origin, text)]} from the power tree: regulator losses and load V x I."""
    out: Dict[str, list] = {}
    if not rails:
        return out
    by_name = {r.net_name: r for r in rails}
    total = {}
    for rail in topological_sort_rails(rails):            # leaves first
        t = sum(l.total_current for l in rail.loads)
        for reg in rail.child_regulators:
            i_out = total.get(reg.output_rail_name, 0.0)
            out_rail = by_name.get(reg.output_rail_name)
            v_out = out_rail.nominal_voltage if out_rail else 0.0
            v_in = rail.nominal_voltage
            i_in = regulator_input_current(reg, i_out, v_in, v_out) if i_out else 0.0
            t += i_in
            if i_out:
                if reg.reg_type == "SWITCHING":
                    p = v_out * i_out * (1.0 / reg.efficiency - 1.0) if reg.efficiency > 0 else 0.0
                    text = f"{reg.name}: {v_out:g} V x {i_out:g} A x (1/{reg.efficiency:g} - 1)"
                else:
                    p = max(v_in - v_out, 0.0) * i_out
                    text = f"{reg.name}: ({v_in:g} - {v_out:g}) V x {i_out:g} A"
                # the loss is in the regulator itself: its input pins' footprint (the output pins
                # are often given on a capacitor)
                out.setdefault(reg.input_ref_des or reg.output_ref_des, []).append((p, "regulator", text))
        total[rail.net_name] = t
        if loads_dissipate:
            for load in rail.loads:
                if load.total_current:
                    p = rail.nominal_voltage * load.total_current
                    out.setdefault(load.component_ref.ref_des, []).append(
                        (p, "load", f"{rail.net_name}: {rail.nominal_voltage:g} V x {load.total_current:g} A"))
    return out


def merge_components(from_fields: Dict[str, ComponentThermal], from_window: List[ComponentThermal]):
    """Per component: the window's values where given, the footprint fields for the rest."""
    merged = {ref: ComponentThermal(**vars(c)) for ref, c in from_fields.items()}
    for c in from_window or []:
        base = merged.get(c.ref, ComponentThermal(c.ref))
        for k, v in vars(c).items():
            if k == "ref":
                continue
            if k == "role":
                if v and v != "component":
                    base.role = v
                continue
            if v is not None:
                setattr(base, k, v)
        merged[c.ref] = base
    return merged


def _node_xyl(mesh):
    """Arrays (x, y, layer) per DC mesh node id (cached on the mesh)."""
    cached = getattr(mesh, "_thermal_xyl", None)
    if cached is not None:
        return cached
    n = len(mesh.node_map)
    keys = np.fromiter((c for k in mesh.node_map for c in k), dtype=np.int64, count=3 * n).reshape(n, 3)
    ids = np.fromiter(mesh.node_map.values(), dtype=np.int64, count=n)
    size = int(ids.max()) + 1 if n else 0
    x, y, l = np.zeros(size), np.zeros(size), np.zeros(size, dtype=np.int64)
    x0, y0 = mesh.grid_origin
    x[ids] = x0 + keys[:, 0] * mesh.grid_step
    y[ids] = y0 + keys[:, 1] * mesh.grid_step
    l[ids] = keys[:, 2]
    mesh._thermal_xyl = (x, y, l)
    return mesh._thermal_xyl


def joule_losses(dc: SystemResult):
    """(x, y, layer, P) of every DC mesh connection's loss, half at each end; and W per net."""
    xs, ys, ls, ps = [], [], [], []
    per_net = {}
    for net, rr in dc.rails.items():
        mesh = rr.mesh
        u, v, g = mesh.edge_arrays()
        if u.size == 0:
            continue
        x, y, l = _node_xyl(mesh)
        volts = np.full(x.size, np.nan)
        ids = np.fromiter(rr.results.keys(), dtype=np.int64, count=len(rr.results))
        vals = np.fromiter(rr.results.values(), dtype=np.float64, count=len(rr.results))
        volts[ids] = vals
        p = g * (volts[u] - volts[v]) ** 2
        p = np.nan_to_num(p)
        per_net[net] = float(p.sum())
        for end in (u, v):
            xs.append(x[end]); ys.append(y[end]); ls.append(l[end]); ps.append(p / 2)
    if not xs:
        return (np.empty(0), np.empty(0), np.empty(0, np.int64), np.empty(0)), per_net
    return (np.concatenate(xs), np.concatenate(ys), np.concatenate(ls), np.concatenate(ps)), per_net


def temperature_hook(solution):
    """mesh hook: copper conductances at the temperature of each connection."""
    def hook(_net, mesh):
        x, y, l = _node_xyl(mesh)
        t = solution.temperature_at(x, y, l)

        def factor(u, v):
            return 1.0 / (1.0 + ALPHA_COPPER * ((t[u] + t[v]) / 2 - T_REF_RESISTIVITY))
        mesh.scale_edges(factor)
    return hook


def run_electrothermal(board, rails, grid_mm, settings: ThermalSettings, components=None,
                       log=None, debug=False) -> ThermalSystemResult:
    from kibsim.kicad.extractor import GeometryExtractor
    from kibsim.simulation.process import slim_result
    from kibsim.thermal.board import extract_thermal_board

    log = log or print
    t0 = time.perf_counter()
    tb, from_fields, stack_source = extract_thermal_board(board, GeometryExtractor(board), log)
    model = ThermalModel(tb, settings, log)

    comps = merge_components(from_fields, components)
    auto = component_powers(rails, settings.loads_dissipate)
    warnings = []
    window_powers = {c.ref for c in components or [] if c.power_w is not None}
    for ref in sorted(set(comps) | set(auto)):
        comp = comps.get(ref, ComponentThermal(ref))
        if comp.role in ("heatsink", "fixed"):
            entry = model.add_component(comp, 0.0, comp.role)
        elif comp.power_w is not None:
            entry = model.add_component(comp, comp.power_w, "manual" if ref in window_powers else "field")
        elif ref in auto:
            entry = model.add_component(comp, sum(p for p, _o, _t in auto[ref]),
                                        "+".join(sorted({o for _p, o, _t in auto[ref]})))
            for p, _o, text in auto[ref]:
                log(f"  {ref}: {p:.3f} W ({text})")
        else:
            continue
        if entry["note"]:
            warnings.append(f"{ref}: {entry['note']}")

    sim = SystemSimulator(board, debug=debug, log_callback=log)
    sim.cache_meshes = True
    have_dc = bool(rails)
    dc = sim.run(rails, grid_size_mm=grid_mm) if have_dc else SystemResult(stackup={})
    warnings.extend(dc.warnings)
    history, prev, converged = [], None, True
    joule_w = {}
    for it in range(1, max(1, settings.max_coupling_iterations) + 1):
        joule, joule_w = joule_losses(dc)
        sol = model.solve(joule, t_start=None if prev is None and it == 1 else sol.T)
        history.append(sol.t_max)
        log(f"Thermal iteration {it}: copper {sum(joule_w.values()):.3f} W, components "
            f"{sum(e['power'] for e in model.components):.3f} W, T max {sol.t_max:.2f} °C "
            f"({sol.iterations} radiation steps)")
        if not settings.coupling or not have_dc:
            break
        if prev is not None and float(np.max(np.abs(sol.T - prev))) < settings.tolerance_c:
            break
        if it == settings.max_coupling_iterations:
            converged = False
            warnings.append(f"Electro-thermal coupling not converged after {it} iterations "
                            f"(last change above {settings.tolerance_c} °C).")
            break
        prev = sol.T
        sim.mesh_hook = temperature_hook(sol)
        log("Solving the power tree again with the copper resistance at temperature...")
        dc = sim.run(rails, grid_size_mm=grid_mm)

    if sol.lost_w > 1e-6:
        warnings.append(f"{sol.lost_w:.3f} W of copper loss fell outside the board outline and was ignored.")
    k = int(np.argmax(sol.T[: model.n_board]))
    layer_k, rest = divmod(k, model.n_per_layer)
    j, i = model._jj[rest], model._ii[rest]
    result = ThermalSystemResult(
        dc=slim_result(dc) if have_dc else dc,
        temperature=sol.layer_grids(), grid=(model.x0, model.y0, model.h), ambient_c=settings.ambient_c,
        components=sol.component_results(), history=history, joule_w=joule_w,
        component_w=sum(e["power"] for e in model.components), to_air_w=sol.to_air_w, t_max=sol.t_max,
        t_max_at=(model.layers[layer_k], model.x0 + i * model.h, model.y0 + j * model.h), converged=converged,
        eps_copper=model.eps_copper_used, finish=tb.finish, stack_source=stack_source, warnings=warnings)
    if not result.dc.stackup:
        result.dc.stackup = GeometryExtractor(board).get_board_stackup()
    if not result.dc.board_outline:
        from kibsim.kicad.outline import extract_board_outline
        result.dc.board_outline = extract_board_outline(board)
    result.elapsed_s = time.perf_counter() - t0
    log(f"Electro-thermal run finished in {result.elapsed_s:.1f} s")
    return result


def run_thermal(queue, rails, grid_size_mm, debug, expected_board=None, settings=None, components=None):
    """Child-process entry point (module level, for 'spawn'); messages as in simulation.process."""
    try:
        import kipy
        from kibsim.kicad.board_identity import board_identity, mismatch_message
        from kibsim.simulation.process import KICAD_TIMEOUT_MS
        board = kipy.KiCad(timeout_ms=KICAD_TIMEOUT_MS).get_board()
        found = board_identity(board)
        if expected_board and found != expected_board:
            queue.put(("error", "board", mismatch_message(expected_board, found), ""))
            return
        s = settings if isinstance(settings, ThermalSettings) else ThermalSettings.from_dict(settings or {})
        comps = [c if isinstance(c, ComponentThermal) else ComponentThermal.from_dict(c) for c in components or []]
        result = run_electrothermal(board, rails, grid_size_mm, s, comps,
                                    log=lambda m: queue.put(("log", m)), debug=debug)
        queue.put(("log", "Sending results to the window..."))
        queue.put(("result", result))
    except PowerTreeCycleError as e:
        queue.put(("error", "cycle", str(e), traceback.format_exc()))
    except BaseException as e:
        queue.put(("error", type(e).__name__, str(e), traceback.format_exc()))
