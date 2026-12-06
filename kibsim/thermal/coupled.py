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


class ThermalPartError(RuntimeError):
    """The thermal part (board model, components, temperature solve) could not be run."""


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
    findings: list = field(default_factory=list)              # completeness check (thermal.completeness)
    passed_on_w: Dict[str, float] = field(default_factory=dict)   # loads whose power is not heat here
    footprints: Dict[str, list] = field(default_factory=dict)     # ref -> [(layer, x0, y0, x1, y1)] of its pads
    heatsinks: list = field(default_factory=list)   # heatsinks pressed on the board: {ref, layer, rings, t, removed_w}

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

    @property
    def board_overlay(self):
        return self.dc.board_overlay


def contact_warnings(tb, ref, contact):
    """What a heatsink pressed on the board over an area touches that it should not: exposed copper
    of several nets (shorted through the heatsink, or a conductive paste) and through-hole pads (their
    soldered leads stick out: the heatsink cannot sit flat there). The model still assumes full contact."""
    if not contact:
        return []
    geom = contact["geom"]
    hits = [p for p in (tb.exposed_pads or {}).get(contact["side"], []) if p.polygon.intersects(geom)]
    out = []
    nets = sorted({p.net for p in hits if p.net})
    if len(nets) >= 2:
        out.append(f"{ref}: its contact area touches exposed copper of {len(nets)} nets ({', '.join(nets)}): "
                   f"they would be shorted through the heatsink - use an insulating interface, or keep the contact "
                   f"face (its courtyard) off the open pads.")
    tht = sorted({f"{p.ref}.{p.number}" if p.number else f"{p.ref} (mounting)"
                  for p in hits if p.through_hole})
    if tht:
        shown = ", ".join(tht[:8]) + (", ..." if len(tht) > 8 else "")
        out.append(f"{ref}: its contact area covers through-hole pads ({shown}): their soldered leads stick out, "
                   f"so the heatsink cannot sit flat there (the model assumes full contact) - draw the real "
                   f"contact face as the footprint's courtyard.")
    return out


def component_powers(rails, loads_dissipate=False, load_power=None, passed_on=None, element_temps=None):
    """{ref: [(watts, origin, text)]} from the power tree: regulator losses, series elements'
    I² R(T) (element_temps: {ref: °C}; missing: R at 25 °C), and V x I of the loads that
    dissipate it: load_power[ref] (True/False) if given, else loads_dissipate.
    passed_on: if a dict, collects {ref: watts} of the loads NOT counted as heat."""
    from kibsim.simulation.system import element_currents
    load_power = load_power or {}
    element_temps = element_temps or {}
    out: Dict[str, list] = {}
    if not rails:
        return out
    for rail in rails:
        currents, _problems = element_currents(rail)
        for e in rail.series_elements:
            i = currents.get(id(e), 0.0)
            if not i:
                continue
            t = element_temps.get(e.ref_des)
            r = e.resistance_at(t)
            where = f" at {t:.0f} °C" if t is not None and e.temp_coeff else ""
            out.setdefault(e.ref_des, []).append(
                (i * i * r, "series", f"{e.name}: {i:g} A² x {r * 1e3:.3f} mΩ{where}"))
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
        for load in rail.loads:
            if not load.total_current:
                continue
            ref = load.component_ref.ref_des
            p = rail.nominal_voltage * load.total_current
            if load_power.get(ref, loads_dissipate):
                out.setdefault(ref, []).append(
                    (p, "load", f"{rail.net_name}: {rail.nominal_voltage:g} V x {load.total_current:g} A"))
            elif passed_on is not None:
                passed_on[ref] = passed_on.get(ref, 0.0) + p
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


def next_temperatures(t_new, t_prev, prev_step, max_ratio=0.8):
    """Temperatures to take the copper resistance at for the next DC solve.

    The plain iteration (DC -> heat -> temperature -> DC...) closes a steady fraction of the
    remaining gap each round when the copper's self-heating is strong (e.g. 155, 213, 236, 244 ...
    on a 2 mm track at 20 A). When the last two steps shrink by a steady ratio r, the rest of that
    geometric series is added: t_new + r / (1 - r) x step (r capped at max_ratio)."""
    if t_prev is None or prev_step is None:
        return t_new
    step = t_new - t_prev
    d_prev = float(np.max(np.abs(prev_step)))
    if d_prev <= 0:
        return t_new
    r = float(np.max(np.abs(step))) / d_prev
    if not 0 < r < 1:
        return t_new
    r = min(r, max_ratio)
    return t_new + r / (1 - r) * step


class _Field:
    """A temperature field on the thermal grid, looked up like a ThermalSolution."""
    def __init__(self, model, T, ambient):
        self.model, self.T, self.ambient = model, T, ambient

    def temperature_at(self, x, y, layer):
        ids = self.model.node_of_points(x, y, layer)
        out = np.full(ids.shape, self.ambient)
        out[ids >= 0] = self.T[ids[ids >= 0]]
        return out


def element_temperatures(model, T, entries):
    """{ref: °C} of series elements: the junction's if modelled (θJB), else the board under its pads."""
    out = {}
    for ref, e in entries.items():
        if e["junction"] is not None:
            out[ref] = float(T[e["junction"]])
        elif e["nodes"]:
            out[ref] = float(np.mean(T[e["nodes"]]))
    return out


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
                       log=None, debug=False, keep_dc=True) -> ThermalSystemResult:
    """keep_dc: return the DC solution too (the DC window's advanced option shows it; the
    Electro-thermal window shows only temperatures and does not need the meshes)."""
    from kibsim.kicad.extractor import GeometryExtractor
    from kibsim.simulation.process import slim_result
    from kibsim.thermal.board import extract_thermal_board, footprint_boxes

    log = log or print
    t0 = time.perf_counter()
    try:
        tb, from_fields, stack_source = extract_thermal_board(board, GeometryExtractor(board), log)
        model = ThermalModel(tb, settings, log)
    except Exception as e:
        raise ThermalPartError(f"board thermal model: {e}") from e

    comps = merge_components(from_fields, components)
    passed_on = {}
    auto = component_powers(rails, settings.loads_dissipate_default,
                            {r: c.load_power for r, c in comps.items() if c.load_power is not None}, passed_on)
    if passed_on:
        log("Loads not counted as heat (their power is used elsewhere, e.g. off the board): "
            + ", ".join(f"{r} {p:.3g} W" for r, p in sorted(passed_on.items())))
    warnings = []
    from kibsim.thermal.completeness import check_completeness
    report = check_completeness(rails, tb.pad_nets, comps, computed_refs=set(auto))
    for f in report.findings:
        log(f"WARNING: Incomplete heat sources: {f.text}")
    window_powers = {c.ref for c in components or [] if c.power_w is not None}
    for ref in sorted(set(comps) | set(auto)):
        comp = comps.get(ref, ComponentThermal(ref))
        if comp.role in ("heatsink", "fixed"):
            entry = model.add_component(comp, 0.0, comp.role)
        elif comp.power_w is not None:
            entry = model.add_component(comp, comp.power_w, "manual" if ref in window_powers else "field")
            computed = [p for p, o, _t in auto.get(ref, []) if o == "series"]
            if computed:
                log(f"  Note: {ref}: the entered {comp.power_w:g} W is used instead of its series element's "
                    f"computed {sum(computed):.3f} W (I² R); clear the power to use the computed value.")
        elif ref in auto:
            entry = model.add_component(comp, sum(p for p, _o, _t in auto[ref]),
                                        "+".join(sorted({o for _p, o, _t in auto[ref]})))
            for p, _o, text in auto[ref]:
                log(f"  {ref}: {p:.3f} W ({text})")
        elif comp.tj_max is not None or comp.theta_jb is not None:
            entry = model.add_component(comp, 0.0, "no power")     # still checked against its Tj max
        else:
            continue
        if entry["note"]:
            warnings.append(f"{ref}: {entry['note']}")
        for text in contact_warnings(tb, ref, entry.get("contact")):
            warnings.append(text)
            log(f"WARNING: {text}")

    # Series elements: their I² R(T) follows the temperature each round (unless a power was entered)
    series_entries = {e["comp"].ref: e for e in model.components
                      if "series" in e["origin"] and e["comp"].power_w is None}
    load_flags = {r: c.load_power for r, c in comps.items() if c.load_power is not None}

    sim = SystemSimulator(board, debug=debug, log_callback=log)
    sim.cache_meshes = True
    have_dc = bool(rails)
    dc = sim.run(rails, grid_size_mm=grid_mm) if have_dc else SystemResult(stackup={})
    warnings.extend(dc.warnings)
    history, prev, converged = [], None, True
    joule_w = {}
    t_used = None          # temperatures the copper resistance was last taken at (None: 20 °C)
    prev_sol, prev_step = None, None
    for it in range(1, max(1, settings.max_coupling_iterations) + 1):
        joule, joule_w = joule_losses(dc)
        try:
            sol = model.solve(joule, t_start=None if t_used is None else t_used)
        except Exception as e:
            raise ThermalPartError(f"temperature solve: {e}") from e
        if not np.all(np.isfinite(sol.T)):
            raise ThermalPartError("the temperature solve gave no valid result (a part of the board may be "
                                   "thermally isolated, e.g. a heatsink or fixed-temperature entry without pads)")
        history.append(sol.t_max)
        log(f"Thermal iteration {it}: copper {sum(joule_w.values()):.3f} W, components "
            f"{sum(e['power'] for e in model.components):.3f} W, T max {sol.t_max:.2f} °C "
            f"({sol.iterations} radiation steps)")
        if not settings.coupling or not have_dc:
            break
        # Self-consistent when the temperatures match those the copper resistance was taken at
        if t_used is not None and float(np.max(np.abs(sol.T - t_used))) < settings.tolerance_c:
            break
        if it == settings.max_coupling_iterations:
            converged = False
            warnings.append(f"Electro-thermal coupling not converged after {it} iterations "
                            f"(last change above {settings.tolerance_c} °C).")
            break
        t_used = next_temperatures(sol.T, prev_sol, prev_step)
        if t_used is sol.T:            # a plain step: it continues the series
            prev_step = None if prev_sol is None else sol.T - prev_sol
            prev_sol = sol.T
        else:                          # extrapolated: the next steps start a new series
            prev_sol, prev_step = None, None
        sim.mesh_hook = temperature_hook(_Field(model, t_used, settings.ambient_c))
        if series_entries:
            temps = element_temperatures(model, _Field(model, t_used, settings.ambient_c).T, series_entries)
            sim.element_temperatures = temps
            new = component_powers(rails, settings.loads_dissipate_default, load_flags, element_temps=temps)
            for ref, entry in series_entries.items():
                entry["power"] = sum(p for p, _o, _t in new.get(ref, []))
        log("Solving the power tree again with the copper resistance at temperature...")
        dc = sim.run(rails, grid_size_mm=grid_mm)

    if sol.lost_w > 1e-6:
        warnings.append(f"{sol.lost_w:.3f} W of copper loss fell outside the board outline and was ignored.")
    k = int(np.argmax(sol.T[: model.n_board]))
    layer_k, rest = divmod(k, model.n_per_layer)
    j, i = model._jj[rest], model._ii[rest]
    if have_dc and keep_dc:
        dc_out = slim_result(dc)
    else:
        dc_out = SystemResult(stackup=dc.stackup, board_outline=list(dc.board_outline), warnings=list(dc.warnings),
                              board_overlay=dc.board_overlay)
    result = ThermalSystemResult(
        dc=dc_out,
        temperature=sol.layer_grids(), grid=(model.x0, model.y0, model.h), ambient_c=settings.ambient_c,
        components=sol.component_results(), history=history, joule_w=joule_w,
        component_w=sum(e["power"] for e in model.components), to_air_w=sol.to_air_w, t_max=sol.t_max,
        t_max_at=(model.layers[layer_k], model.x0 + i * model.h, model.y0 + j * model.h), converged=converged,
        eps_copper=model.eps_copper_used, finish=tb.finish, stack_source=stack_source, warnings=warnings,
        findings=list(report.findings), passed_on_w=dict(passed_on), footprints=footprint_boxes(tb),
        heatsinks=sol.heatsinks())
    if not result.dc.stackup:
        result.dc.stackup = GeometryExtractor(board).get_board_stackup()
    if not result.dc.board_outline:
        from kibsim.kicad.outline import extract_board_outline
        result.dc.board_outline = extract_board_outline(board)
    if not result.dc.board_overlay:
        from kibsim.kicad.overlay import extract_front_overlay
        result.dc.board_overlay = extract_front_overlay(board, log)
    result.elapsed_s = time.perf_counter() - t0
    log(f"Electro-thermal run finished in {result.elapsed_s:.1f} s")
    return result


def run_thermal(queue, rails, grid_size_mm, debug, expected_board=None, settings=None, components=None,
                keep_dc=False, force_coupling=False):
    """Child-process entry point (module level, for 'spawn'); messages as in simulation.process.
    A failure of the thermal part is reported as error kind "thermal"."""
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
        if force_coupling:
            s.coupling = True
        comps = [c if isinstance(c, ComponentThermal) else ComponentThermal.from_dict(c) for c in components or []]
        result = run_electrothermal(board, rails, grid_size_mm, s, comps,
                                    log=lambda m: queue.put(("log", m)), debug=debug, keep_dc=keep_dc)
        queue.put(("log", "Sending results to the window..."))
        queue.put(("result", result))
    except PowerTreeCycleError as e:
        queue.put(("error", "cycle", str(e), traceback.format_exc()))
    except ThermalPartError as e:
        queue.put(("error", "thermal", str(e), traceback.format_exc()))
    except BaseException as e:
        queue.put(("error", type(e).__name__, str(e), traceback.format_exc()))


def run_dc_electrothermal(queue, rails, grid_size_mm, debug, expected_board=None, settings=None, components=None):
    """The DC window's advanced option: DC with the copper at its simulated temperature (coupling
    always on); the result carries the DC solution, shown in the DC window."""
    run_thermal(queue, rails, grid_size_mm, debug, expected_board=expected_board, settings=settings,
                components=components, keep_dc=True, force_coupling=True)
