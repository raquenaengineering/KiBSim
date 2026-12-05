"""Thermal model against analytic results: uniform heating with convection, radiation,
1D conduction along a copper strip, through the dielectric and a via barrel, and the
component models (junction, heatsink footprint, fixed temperature)."""
import math
import unittest

import numpy as np
from shapely.geometry import Point, box

from kibsim.thermal.model import (
    K_COPPER, SIGMA, ComponentThermal, ThermalBoard, ThermalModel, ThermalSettings, finish_emissivity,
)

F, B = 3, 34


def two_layer(t_diel=1.5, mask=False):
    st = []
    if mask:
        st.append({"type": "mask", "thickness_mm": 0.02, "epsilon_r": 3.3})
    st += [{"type": "copper", "layer": F, "thickness_mm": 0.035},
           {"type": "dielectric", "thickness_mm": t_diel, "epsilon_r": 4.5},
           {"type": "copper", "layer": B, "thickness_mm": 0.035}]
    if mask:
        st.append({"type": "mask", "thickness_mm": 0.02, "epsilon_r": 3.3})
    return st


def no_loss(**kw):
    """No convection, no radiation (bare copper with eps 0), no dielectric in-plane conduction."""
    base = dict(h_conv_top=0.0, h_conv_bottom=0.0, eps_copper=0.0, k_dielectric_xy=0.0, ambient_c=25.0)
    base.update(kw)
    return ThermalSettings(**base)


def uniform_joule(model, layer, power):
    """(x, y, layer, P) with `power` spread evenly over the layer's board nodes (weighted by board fraction)."""
    k = model.layer_index[layer]
    jj, ii = np.nonzero(model.node_id[k] >= 0)
    w = model.board_frac[jj, ii]
    p = power * w / w.sum()
    return (model.x0 + ii * model.h, model.y0 + jj * model.h, np.full(ii.size, layer), p)


class TestUniformBoard(unittest.TestCase):
    def test_convection_only(self):
        """Full copper both sides, eps 0: T = Ta + P / ((h_top + h_bottom) A) exactly."""
        outline = box(0, 0, 40, 30)
        board = ThermalBoard(two_layer(), {F: outline, B: outline}, outline)
        s = ThermalSettings(h_conv_top=10.0, h_conv_bottom=5.0, eps_copper=0.0, ambient_c=25.0, grid_mm=0.5,
                            k_dielectric_z=1e6)      # isothermal through the board, as the formula assumes
        m = ThermalModel(board, s)
        sol = m.solve(uniform_joule(m, F, 1.0))
        expected = 25.0 + 1.0 / (15.0 * 40e-3 * 30e-3)
        self.assertAlmostEqual(sol.t_max, expected, delta=0.02)
        self.assertAlmostEqual(sol.to_air_w, 1.0, delta=1e-6)        # energy balance

    def test_radiation_with_solder_mask(self):
        """Mask (eps 0.9) everywhere: P = A [h (T-Ta) + eps sigma (T^4 - Ta^4)] on both faces."""
        outline = box(0, 0, 40, 30)
        board = ThermalBoard(two_layer(mask=True), {F: outline, B: outline}, outline)
        s = ThermalSettings(h_conv_top=8.0, h_conv_bottom=8.0, ambient_c=25.0, grid_mm=0.5, k_mask=1e9,
                            k_dielectric_z=1e6)
        m = ThermalModel(board, s)
        sol = m.solve(uniform_joule(m, F, 1.0))
        area, ta = 2 * 40e-3 * 30e-3, 25.0 + 273.15

        def balance(t):
            return area * (8.0 * (t - ta) + 0.9 * SIGMA * (t ** 4 - ta ** 4)) - 1.0
        lo, hi = ta, ta + 200
        for _ in range(80):
            mid = (lo + hi) / 2
            lo, hi = (mid, hi) if balance(mid) < 0 else (lo, mid)
        self.assertAlmostEqual(sol.t_max + 273.15, lo, delta=0.05)

    def test_exposed_copper_runs_hotter_than_masked(self):
        outline = box(0, 0, 40, 30)
        masked = ThermalModel(ThermalBoard(two_layer(mask=True), {F: outline, B: outline}, outline),
                              ThermalSettings(grid_mm=1.0))
        opened = ThermalModel(ThermalBoard(two_layer(mask=True), {F: outline, B: outline}, outline,
                                           mask_open={"top": outline, "bottom": outline}, finish="ENIG"),
                              ThermalSettings(grid_mm=1.0))
        t_masked = masked.solve(uniform_joule(masked, F, 1.0)).t_max
        t_open = opened.solve(uniform_joule(opened, F, 1.0)).t_max
        self.assertGreater(t_open, t_masked + 5.0)

    def test_finish_emissivity(self):
        self.assertEqual(finish_emissivity("ENIG"), 0.05)
        self.assertEqual(finish_emissivity("HAL lead-free"), 0.12)
        self.assertEqual(finish_emissivity("None"), 0.1)


class TestConduction(unittest.TestCase):
    def test_copper_strip_parabola(self):
        """Strip 50 x 2 mm, 35 um, uniformly heated, ends held at 25 °C, no cooling:
        dT_max = q' L^2 / (8 k A)."""
        L, w, t = 50.0, 2.0, 0.035
        strip = box(0, 0, L, w)
        stack = [{"type": "copper", "layer": F, "thickness_mm": t},
                 {"type": "dielectric", "thickness_mm": 1.5, "epsilon_r": 4.5}]
        pads = {"END1": [(F, box(-0.01, -0.01, 0.01, w + 0.01))], "END2": [(F, box(L - 0.01, -0.01, L + 0.01, w + 0.01))]}
        board = ThermalBoard(stack, {F: strip}, strip, pads=pads)
        m = ThermalModel(board, no_loss(grid_mm=0.25))
        for ref in pads:
            m.add_component(ComponentThermal(ref, role="fixed", fixed_c=25.0), 0.0, "fixed")
        p = 0.5
        # heat only the nodes strictly between the ends, evenly per unit length
        k = m.layer_index[F]
        jj, ii = np.nonzero(m.node_id[k] >= 0)
        x = m.x0 + ii * m.h
        inner = (x > 1e-6) & (x < L - 1e-6)
        wts = m.board_frac[jj, ii] * inner
        joule = (x, m.y0 + jj * m.h, np.full(x.size, F), p * wts / wts.sum())
        sol = m.solve(joule)
        expected = (p / (L * 1e-3)) * (L * 1e-3) ** 2 / (8 * K_COPPER * w * 1e-3 * t * 1e-3)
        self.assertAlmostEqual((sol.t_max - 25.0) / expected, 1.0, delta=0.03)

    def test_through_the_dielectric(self):
        """Heat on the top layer, only the bottom face cooled by a cold plate: dT = P d / (k_z A)."""
        outline = box(0, 0, 20, 20)
        board = ThermalBoard(two_layer(t_diel=1.0), {F: outline, B: outline}, outline,
                             pads={"PLATE": [(B, box(-1, -1, 21, 21))]})
        m = ThermalModel(board, no_loss(grid_mm=0.5))
        m.add_component(ComponentThermal("PLATE", role="fixed", fixed_c=25.0), 0.0, "fixed")
        sol = m.solve(uniform_joule(m, F, 2.0))
        k = m.layer_index[F]
        t_top = sol.T[m.node_id[k][m.node_id[k] >= 0]].mean()
        expected = 2.0 * 1e-3 / (0.3 * 20e-3 * 20e-3)
        self.assertAlmostEqual((t_top - 25.0) / expected, 1.0, delta=0.01)

    def test_via_barrel(self):
        """Heat in at the via on top, held at 25 °C at the via on the bottom, nothing else
        conducting (no dielectric): dT = P L / (k A_barrel)."""
        stack = two_layer(t_diel=1.5)
        pad = Point(10, 10).buffer(0.5)
        at_via = box(9.99, 9.99, 10.01, 10.01)     # its grid node only (no spreading in the pad copper)
        outline = box(0, 0, 20, 20)
        board = ThermalBoard(stack, {F: pad, B: pad}, outline, holes=[(10.0, 10.0, 0.3, [F, B])],
                             pads={"SINK": [(B, at_via)], "SRC": [(F, at_via)]})
        m = ThermalModel(board, no_loss(grid_mm=0.25, k_dielectric_z=1e-9))
        m.add_component(ComponentThermal("SINK", role="fixed", fixed_c=25.0), 0.0, "fixed")
        m.add_component(ComponentThermal("SRC"), 0.1, "manual")
        sol = m.solve()
        r, tp = 0.15e-3, 0.025e-3
        length = (1.5 + 0.035) * 1e-3
        expected = 0.1 * length / (K_COPPER * math.pi * ((r + tp) ** 2 - r ** 2))
        self.assertAlmostEqual((sol.t_max - 25.0) / expected, 1.0, delta=0.005)

    def test_dielectric_drop_between_faces(self):
        """Heat on top, both faces cooled equally: the top is hotter by about P_bottom d / (k_z A)."""
        outline = box(0, 0, 40, 30)
        board = ThermalBoard(two_layer(t_diel=1.5), {F: outline, B: outline}, outline)
        m = ThermalModel(board, ThermalSettings(h_conv_top=10.0, h_conv_bottom=10.0, eps_copper=0.0, grid_mm=0.5))
        sol = m.solve(uniform_joule(m, F, 1.0))
        top = sol.T[m.node_id[0][m.node_id[0] >= 0]].mean()
        bottom = sol.T[m.node_id[1][m.node_id[1] >= 0]].mean()
        p_bottom = 10.0 * 40e-3 * 30e-3 * (bottom - 25.0)
        self.assertAlmostEqual(top - bottom, p_bottom * 1.5e-3 / (0.3 * 40e-3 * 30e-3), delta=0.01)


class TestComponents(unittest.TestCase):
    def setUp(self):
        self.outline = box(0, 0, 50, 50)
        self.pads = {"U1": [(F, box(24, 24, 26, 26))], "HS1": [(F, box(30, 24, 34, 28))]}

    def model(self, **kw):
        board = ThermalBoard(two_layer(mask=True), {F: self.outline, B: self.outline}, self.outline,
                             pads=self.pads, body_area_mm2={"U1": 9.0})
        return ThermalModel(board, ThermalSettings(grid_mm=1.0, **kw))

    def test_junction_above_board_by_theta_jb(self):
        m = self.model()
        m.add_component(ComponentThermal("U1", theta_jb=20.0), 0.5, "manual")
        res, = m.solve().component_results()
        self.assertAlmostEqual(res.t_junction - res.t_board, 0.5 * 20.0, delta=1e-6)
        self.assertAlmostEqual(res.heat_to_board_w, 0.5, delta=1e-9)

    def test_top_path_takes_part_of_the_heat(self):
        m = self.model()
        m.add_component(ComponentThermal("U1", theta_jb=20.0, theta_jc=5.0, theta_cs=0.5, theta_sa=10.0), 1.0, "manual")
        res, = m.solve().component_results()
        self.assertLess(res.heat_to_board_w, 1.0)
        top = (res.t_junction - 25.0) / (5.0 + 0.5 + 10.0)
        self.assertAlmostEqual(res.heat_to_board_w + top, 1.0, delta=1e-6)

    def test_without_theta_jb_the_power_goes_into_the_pads(self):
        m = self.model()
        m.add_component(ComponentThermal("U1"), 0.5, "manual")
        sol = m.solve()
        res, = sol.component_results()
        self.assertIsNone(res.t_junction)
        self.assertGreater(res.t_board, 26.0)
        self.assertAlmostEqual(sol.to_air_w, 0.5, delta=1e-6)

    def test_heatsink_footprint_cools_the_board(self):
        plain = self.model()
        plain.add_component(ComponentThermal("U1"), 1.0, "manual")
        t_plain = plain.solve().t_max
        sunk = self.model()
        sunk.add_component(ComponentThermal("U1"), 1.0, "manual")
        sunk.add_component(ComponentThermal("HS1", role="heatsink", theta_sa=5.0), 0.0, "heatsink")
        sol = sunk.solve()
        self.assertLess(sol.t_max, t_plain - 2.0)
        self.assertAlmostEqual(sol.to_air_w, 1.0, delta=1e-6)
        hs = [r for r in sol.component_results() if r.ref == "HS1"][0]
        self.assertIn("heatsink at", hs.note)

    def test_component_without_pads_is_reported(self):
        m = self.model()
        e = m.add_component(ComponentThermal("NOPE"), 1.0, "manual")
        self.assertIn("no pads", e["note"])


class TestSettings(unittest.TestCase):
    def test_loads_do_not_dissipate_by_default_even_in_old_configs(self):
        self.assertFalse(ThermalSettings().loads_dissipate_default)
        # configs saved before the new default had "loads_dissipate": true; it is not read
        self.assertFalse(ThermalSettings.from_dict({"loads_dissipate": True}).loads_dissipate_default)

    def test_round_trip(self):
        s = ThermalSettings(ambient_c=40.0, coupling=False)
        self.assertEqual(ThermalSettings.from_dict(s.to_dict()), s)
        self.assertEqual(ThermalSettings.from_dict({"ambient_c": 30.0, "unknown": 1}).ambient_c, 30.0)
        c = ComponentThermal("U1", power_w=0.3, theta_jb=12.0)
        self.assertEqual(c.to_dict(), {"ref": "U1", "power_w": 0.3, "theta_jb": 12.0})
        self.assertEqual(ComponentThermal.from_dict(c.to_dict()), c)


if __name__ == "__main__":
    unittest.main()


# -- coupling with the DC solution --------------------------------------------------

class _NoItemsBoard:
    vias, footprints = [], []


def _dc_strip(length=20.0, width=1.0, volts=0.1, h=0.1):
    """A copper strip meshed and solved as in DC Drop: ends at `volts` and 0 V."""
    from kibsim.simulation.mesh import Mesher
    from kibsim.simulation.solver import Solver
    from kibsim.simulation.system import RailResult, SystemResult
    stackup = {"copper": {F: {"thickness_mm": 0.035}}, "resistivity": 1.68e-5}
    mesh = Mesher(_NoItemsBoard()).generate_mesh("N", {F: box(0, 0, length, width)}, stackup, grid_size_mm=h)
    srcs = []
    for nid, (x, y, _l) in mesh.node_coords.items():
        if x <= 1e-9:
            srcs.append({"node_id": nid, "voltage": volts})
        elif x >= length - 1e-9:
            srcs.append({"node_id": nid, "voltage": 0.0})
    res = Solver().solve(mesh, srcs, [])
    dc = SystemResult(stackup=stackup)
    dc.rails["N"] = RailResult("N", mesh, res, min(res.values()), max(res.values()))
    return dc, mesh, srcs


class TestCoupling(unittest.TestCase):
    def test_joule_losses_equal_v2_over_r(self):
        from kibsim.thermal.coupled import joule_losses
        dc, _m, _s = _dc_strip()
        (x, y, l, p), per_net = joule_losses(dc)
        r = 1.68e-5 * 20.0 / (1.0 * 0.035)
        self.assertAlmostEqual(per_net["N"] / (0.1 ** 2 / r), 1.0, delta=0.01)
        self.assertAlmostEqual(p.sum(), per_net["N"], places=12)
        self.assertTrue(np.all(l == F))

    def test_temperature_raises_the_copper_resistance(self):
        from kibsim.simulation.solver import Solver
        from kibsim.thermal.coupled import joule_losses, temperature_hook
        dc, mesh, srcs = _dc_strip()
        _j, before = joule_losses(dc)

        class Hot:
            def temperature_at(self, x, y, layer):
                return np.full(np.shape(x), 70.0)
        temperature_hook(Hot())("N", mesh)
        res = Solver().solve(mesh, srcs, [])
        dc.rails["N"].results = res
        _j, after = joule_losses(dc)
        # same voltage: power falls by the resistance factor 1 + alpha (70 - 20)
        self.assertAlmostEqual(before["N"] / after["N"], 1 + 0.00393 * 50, delta=1e-6)
        temperature_hook(Hot())("N", mesh)          # applied again: from the original values, not compounded
        res2 = Solver().solve(mesh, srcs, [])
        self.assertAlmostEqual(max(res2.values()), max(res.values()))

    def test_component_powers_from_the_power_tree(self):
        from kibsim.core.models import ComponentRef, PowerRail, UnifiedLoad, UnifiedSource, VoltageRegulator
        from kibsim.thermal.coupled import component_powers
        r12 = PowerRail("12V", 12.0)
        r12.add_source(UnifiedSource(ComponentRef("J1"), ["1"]))
        r5 = PowerRail("5V", 5.0)
        r3 = PowerRail("3V3", 3.3)
        r3.add_load(UnifiedLoad(ComponentRef("U1"), 0.5, ["VDD"]))
        r5.add_load(UnifiedLoad(ComponentRef("U4"), 0.2, ["VDD"]))
        r12.add_child_regulator(VoltageRegulator("BUCK", "12V", "U2", ["VIN"], "5V", "C9", ["1"],
                                                 reg_type="SWITCHING", efficiency=0.9))
        r5.add_child_regulator(VoltageRegulator("LDO", "5V", "U3", ["IN"], "3V3", "U3", ["OUT"], reg_type="LINEAR"))
        passed = {}
        p = component_powers([r12, r5, r3], passed_on=passed)
        self.assertAlmostEqual(p["U3"][0][0], (5 - 3.3) * 0.5)                 # LDO: (Vin - Vout) I
        self.assertAlmostEqual(p["U2"][0][0], 5 * 0.7 * (1 / 0.9 - 1))         # buck on its input footprint
        # loads do not dissipate by default: their power is reported as passed on
        self.assertNotIn("U1", p)
        self.assertAlmostEqual(passed["U1"], 3.3 * 0.5)
        p_all = component_powers([r12, r5, r3], loads_dissipate=True)
        self.assertAlmostEqual(p_all["U1"][0][0], 3.3 * 0.5)
        self.assertEqual(p_all["U1"][0][1], "load")
        # per load: U1 on, U4 off, whatever the default
        p_one = component_powers([r12, r5, r3], loads_dissipate=False, load_power={"U1": True})
        self.assertIn("U1", p_one)
        self.assertNotIn("U4", p_one)
        self.assertNotIn("U4", component_powers([r12, r5, r3], loads_dissipate=True, load_power={"U4": False}))

    def test_merge_window_over_fields(self):
        from kibsim.thermal.coupled import merge_components
        fields = {"U1": ComponentThermal("U1", power_w=1.0, theta_jb=10.0), "HS1": ComponentThermal("HS1", role="heatsink", theta_sa=5.0)}
        window = [ComponentThermal("U1", theta_jb=7.0), ComponentThermal("U9", power_w=0.2)]
        m = merge_components(fields, window)
        self.assertEqual((m["U1"].power_w, m["U1"].theta_jb), (1.0, 7.0))
        self.assertEqual(m["HS1"].role, "heatsink")
        self.assertEqual(m["U9"].power_w, 0.2)


class TestFields(unittest.TestCase):
    def test_thermal_fields(self):
        from kibsim.thermal.board import component_from_fields, parse_number
        self.assertEqual(parse_number("35 K/W"), 35.0)
        self.assertEqual(parse_number("0,5W"), 0.5)
        self.assertIsNone(parse_number(""))
        c = component_from_fields("U3", {"Thermal_P": "1.2 W", "THERMAL_RTHJB": "18", "Value": "LM1117"})
        self.assertEqual((c.power_w, c.theta_jb, c.role), (1.2, 18.0, "component"))
        hs = component_from_fields("HS1", {"Thermal_Role": "Heatsink", "Thermal_RthSA": "6.5 °C/W"})
        self.assertEqual((hs.role, hs.theta_sa), ("heatsink", 6.5))
        self.assertIsNone(component_from_fields("R1", {"Value": "10k"}))

    def test_outline_polygon_with_cutout(self):
        from kibsim.thermal.board import outline_polygon
        outer = np.array([[0, 0], [30, 0], [30, 20], [0, 20], [0, 0]], float)
        hole = np.array([[10, 5], [15, 5], [15, 10], [10, 10], [10, 5]], float)
        poly = outline_polygon([outer, hole])
        self.assertAlmostEqual(poly.area, 600 - 25)

    def test_outline_polygon_separate_boards(self):
        """A panel of separate outlines keeps every board (not only the largest); an outline
        inside a cut-out is a board again."""
        from kibsim.thermal.board import outline_polygon

        def rect(x0, y0, x1, y1):
            return np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]], float)
        boards = outline_polygon([rect(0, 0, 60, 20), rect(70, 0, 130, 20), rect(0, 30, 60, 50)])
        self.assertEqual(boards.geom_type, "MultiPolygon")
        self.assertAlmostEqual(boards.area, 3 * 1200)
        nested = outline_polygon([rect(0, 0, 30, 30), rect(5, 5, 25, 25), rect(10, 10, 20, 20)])
        self.assertAlmostEqual(nested.area, 900 - 400 + 100)

    def test_separate_boards_do_not_share_heat(self):
        """Two boards 10 mm apart: heat on one leaves the other at ambient."""
        outline = box(0, 0, 40, 30).union(box(50, 0, 90, 30))
        hot = box(0, 0, 40, 30)
        board = ThermalBoard(two_layer(), {F: outline, B: outline}, outline)
        m = ThermalModel(board, ThermalSettings(h_conv_top=10.0, h_conv_bottom=5.0, eps_copper=0.0,
                                                ambient_c=25.0, grid_mm=0.5))
        k = m.layer_index[F]
        jj, ii = np.nonzero(m.node_id[k] >= 0)
        x, y = m.x0 + ii * m.h, m.y0 + jj * m.h
        on_hot = np.array([hot.buffer(0.3).contains(Point(a, b)) for a, b in zip(x, y)])
        w = m.board_frac[jj, ii] * on_hot
        sol = m.solve((x, y, np.full(ii.size, F), 1.0 * w / w.sum()))
        t_cold = sol.temperature_at(np.array([70.0]), np.array([15.0]), np.array([F]))[0]
        self.assertGreater(sol.t_max, 30.0)
        self.assertAlmostEqual(t_cold, 25.0, delta=1e-6)

    def test_copper_finish(self):
        from kibsim.kicad.stackup_file import parse_copper_finish
        self.assertEqual(parse_copper_finish('(stackup (copper_finish "ENIG") (dielectric_constraints no))'), "ENIG")
        self.assertEqual(parse_copper_finish("(stackup)"), "")


class TestThermalWindow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        import tempfile
        from types import SimpleNamespace
        from kibsim.ui.thermal_window import ThermalWindow
        self.tmp = tempfile.TemporaryDirectory()
        self.win = ThermalWindow(None, project=SimpleNamespace(path=self.tmp.name, name="b"))

    def tearDown(self):
        self.win.close()
        self.tmp.cleanup()

    def test_dc_display_settings_hidden(self):
        self.win.show()
        for w in (self.win.spin_scale_pct, self.win.chk_scale_auto, self.win.chk_electrothermal):
            self.assertFalse(w.isVisible())
        self.assertTrue(self.win.spin_grid_size.isVisible())      # the power tree is still meshed

    def test_tabs(self):
        names = [self.win.tabs.tabText(i) for i in range(self.win.tabs.count())]
        self.assertEqual(names[self.win.TAB_THERMAL], "Thermal")
        self.assertEqual(names[self.win.TAB_RESULTS], "Results")
        self.assertEqual(names[self.win.TAB_LOG], "Log")
        self.assertIn("Electro-thermal", self.win.windowTitle())

    def test_settings_round_trip(self):
        w = self.win
        w.spin_ambient.setValue(40.0)
        w.combo_cooling.setCurrentIndex(2)                  # forced air preset
        w.chk_eps_auto.setChecked(False)
        w.spin_eps_cu.setValue(0.3)
        w.add_component_row(ComponentThermal("U3", power_w=1.5, theta_jb=12.0))
        w.add_component_row(ComponentThermal("HS1", role="heatsink", theta_sa=4.0))
        sections = w.dc_settings()
        self.assertIn("dc", sections)
        th = sections["thermal"]
        self.assertEqual(th["settings"]["ambient_c"], 40.0)
        self.assertEqual(th["settings"]["h_conv_top"], 15.0)
        self.assertEqual(th["settings"]["eps_copper"], 0.3)
        self.assertEqual(th["components"], [{"ref": "U3", "power_w": 1.5, "theta_jb": 12.0},
                                            {"ref": "HS1", "theta_sa": 4.0, "role": "heatsink"}])
        self.assertFalse(th["settings"]["loads_dissipate_default"])
        from types import SimpleNamespace
        from kibsim.ui.thermal_window import ThermalWindow
        other = ThermalWindow(None, project=SimpleNamespace(path=self.tmp.name, name="b"))
        try:
            other.apply_settings(sections)
            self.assertEqual(other.thermal_settings(), w.thermal_settings())
            self.assertEqual([c.to_dict() for c in other.components()], th["components"])
            self.assertEqual(other.combo_cooling.currentIndex(), 2)
        finally:
            other.close()

    def test_per_load_and_tj_max_columns(self):
        self.win.add_component_row(ComponentThermal("J1", power_w=0.0, load_power=False))
        self.win.add_component_row(ComponentThermal("U7", load_power=True, tj_max=125.0))
        j1, u7 = self.win.components()
        self.assertEqual((j1.load_power, j1.power_w), (False, 0.0))
        self.assertEqual((u7.load_power, u7.tj_max), (True, 125.0))

    def test_csv_import_and_export(self):
        import os
        path = os.path.join(self.tmp.name, "parts.csv")
        with open(path, "w", encoding="utf-8") as f:
            f.write("ref;power_w;tj_max\nQ43;1,2;150\nJ1;0;\n")
        self.win.add_component_row(ComponentThermal("Q43", power_w=9.0, theta_jb=1.5))
        self.assertEqual(self.win.import_csv(path), 2)
        comps = {c.ref: c for c in self.win.components()}
        self.assertEqual((comps["Q43"].power_w, comps["Q43"].tj_max), (1.2, 150.0))   # row replaced
        self.assertIsNone(comps["Q43"].theta_jb)
        self.assertEqual(comps["J1"].power_w, 0.0)
        out = os.path.join(self.tmp.name, "out.csv")
        self.win.export_csv(out)
        from kibsim.thermal.component_csv import components_from_csv
        with open(out, encoding="utf-8") as f:
            self.assertEqual(components_from_csv(f.read()), self.win.components())

    def test_results(self):
        from kibsim.simulation.system import SystemResult
        from kibsim.thermal.coupled import ThermalSystemResult
        from kibsim.thermal.model import ComponentResult
        temps = np.full((21, 11), 30.0, dtype=np.float32)
        temps[10, 5] = 55.0
        stackup = {"copper": {F: {"name": "F.Cu"}}, "stack": [{"type": "copper", "layer": F}], "layer_order": [F]}
        res = ThermalSystemResult(dc=SystemResult(stackup=stackup), temperature={F: temps}, grid=(0.0, 0.0, 1.0),
                                  ambient_c=25.0, components=[ComponentResult("U3", 1.0, "manual", 70.0, 50.0, 1.0,
                                                                              tj_max=60.0)],
                                  history=[54.0, 55.0], joule_w={"5V": 0.1}, component_w=1.0, to_air_w=1.1,
                                  t_max=55.0, t_max_at=(F, 10.0, 5.0), finish="ENIG", eps_copper=0.05)
        self.win.system_result = res
        self.win._update_results_ui()
        text = self.win.result_text.toPlainText()
        self.assertIn("hottest 55.0 °C on F.Cu", text)
        self.assertIn("junction   70.0 °C", text)
        self.assertIn("Temperature limits: 1 over", text)
        self.assertIn("OVER by 10.0 °C", text)
        self.assertEqual([self.win.results_tabs.tabText(i) for i in range(self.win.results_tabs.count())],
                         ["Temperature"])                  # temperatures only, no DC rail tabs
        self.assertNotIn("System Simulation Results", text)
        view = self.win.results_tabs.widget(0).view
        self.assertEqual(view.layer_plots[0].readout_text(10.0, 5.0).split("|")[-1].strip(), "55.0 °C")


class TestLimits(unittest.TestCase):
    def test_status_against_tj_max(self):
        from kibsim.thermal.model import ComponentResult
        hot = ComponentResult("Q1", 2.0, "manual", t_junction=160.0, t_board=110.0, tj_max=150.0)
        self.assertEqual((hot.status, hot.checked_basis), ("over", "junction"))
        self.assertAlmostEqual(hot.margin_c, -10.0)
        board_only = ComponentResult("U1", 0.5, "manual", t_board=80.0, tj_max=125.0)
        self.assertEqual((board_only.status, board_only.checked_basis, board_only.margin_c), ("ok", "board", 45.0))
        self.assertEqual(ComponentResult("R1", 0.1, "manual", t_board=50.0).status, "no limit")

    def test_tj_max_reaches_the_results(self):
        outline = box(0, 0, 50, 50)
        board = ThermalBoard(two_layer(mask=True), {F: outline, B: outline}, outline,
                             pads={"Q1": [(F, box(24, 24, 27, 27))]})
        m = ThermalModel(board, ThermalSettings(grid_mm=1.0))
        m.add_component(ComponentThermal("Q1", theta_jb=2.0, tj_max=40.0), 2.0, "manual")
        res, = m.solve().component_results()
        self.assertEqual(res.tj_max, 40.0)
        self.assertEqual(res.status, "over")

    def test_limit_lines(self):
        from kibsim.thermal.model import ComponentResult
        from kibsim.ui.thermal_window import limit_lines
        lines = limit_lines([ComponentResult("Q1", 2.0, "manual", t_junction=160.0, tj_max=150.0),
                             ComponentResult("U1", 0.5, "manual", t_board=80.0, tj_max=125.0),
                             ComponentResult("R1", 0.1, "manual", t_board=50.0)])
        self.assertEqual(lines[0], "Temperature limits: 1 over, 1 within, 1 without Tj max")
        self.assertTrue(lines[1].startswith("  OVER    Q1"))
        self.assertIn("no Tj max: R1", lines[-1])

    def test_tj_max_field(self):
        from kibsim.thermal.board import component_from_fields
        c = component_from_fields("Q43", {"Thermal_TjMax": "150 °C", "Thermal_P": "1.2"})
        self.assertEqual((c.tj_max, c.power_w), (150.0, 1.2))


class TestComponentCsv(unittest.TestCase):
    def test_round_trip(self):
        from kibsim.thermal.component_csv import components_from_csv, components_to_csv
        comps = [ComponentThermal("Q43", power_w=1.2, theta_jb=1.5, tj_max=150.0),
                 ComponentThermal("J1", power_w=0.0, load_power=False),
                 ComponentThermal("HS1", role="heatsink", theta_sa=6.5),
                 ComponentThermal("U7", load_power=True)]
        self.assertEqual(components_from_csv(components_to_csv(comps)), comps)

    def test_spreadsheet_style(self):
        """Semicolons, decimal commas, friendly headers with units, extra columns, a BOM mark."""
        from kibsim.thermal.component_csv import components_from_csv
        text = ("\ufeffReference;Value;Power (W);RthJB (K/W);Tj max (°C);Load V×I\n"
                "Q43;TPQN3109M6N;1,2;1,5;150;\n"
                "J1;XT60;0;;;no\n"
                ";empty;;;;\n")
        q, j = components_from_csv(text)
        self.assertEqual((q.ref, q.power_w, q.theta_jb, q.tj_max, q.load_power), ("Q43", 1.2, 1.5, 150.0, None))
        self.assertEqual((j.ref, j.power_w, j.load_power), ("J1", 0.0, False))

    def test_no_reference_column(self):
        from kibsim.thermal.component_csv import components_from_csv
        with self.assertRaises(ValueError):
            components_from_csv("power,theta_jb\n1,2\n")


class TestDcAdvancedElectrothermal(unittest.TestCase):
    """The DC window's advanced option: DC with the copper at temperature, shown in the DC window."""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        import tempfile
        from types import SimpleNamespace
        from kibsim.ui.main_window import MainWindow
        self.tmp = tempfile.TemporaryDirectory()
        self.win = MainWindow(None, project=SimpleNamespace(path=self.tmp.name, name="b"))

    def tearDown(self):
        self.win.close()
        self.tmp.cleanup()

    def _save(self, sections):
        import os
        from kibsim.core.config_manager import save_sections
        save_sections(os.path.join(self.tmp.name, "b.kibsim.json"), sections)

    def test_off_runs_the_plain_dc(self):
        self.assertIsNone(self.win._run_target())                    # default target: run_simulation

    def test_refused_without_saved_thermal_settings(self):
        from unittest import mock
        self.win.chk_electrothermal.setChecked(True)
        with mock.patch("kibsim.ui.main_window.QMessageBox") as box:
            self.assertIs(self.win._run_target(), False)
            box.warning.assert_called_once()
        self._save({"dc": {"scale_auto": True}})                     # a config, but no thermal section
        with mock.patch("kibsim.ui.main_window.QMessageBox") as box:
            self.assertIs(self.win._run_target(), False)

    def test_uses_the_saved_thermal_settings(self):
        from kibsim.thermal.coupled import run_dc_electrothermal
        self._save({"thermal": {"settings": {"ambient_c": 40.0, "coupling": False},
                                "components": [{"ref": "Q1", "power_w": 1.0}]}})
        self.win.chk_electrothermal.setChecked(True)
        t = self.win._run_target()
        self.assertIs(t.func, run_dc_electrothermal)
        self.assertEqual(t.keywords["settings"]["ambient_c"], 40.0)
        self.assertEqual(t.keywords["components"], [{"ref": "Q1", "power_w": 1.0}])

    def test_option_saved_in_the_dc_section(self):
        self.win.chk_electrothermal.setChecked(True)
        self.assertTrue(self.win.dc_settings()["dc"]["electrothermal"])
        self.win.apply_settings({"dc": {"electrothermal": False}})
        self.assertFalse(self.win.chk_electrothermal.isChecked())

    def test_result_shown_as_dc_with_the_temperature_line(self):
        from kibsim.simulation.system import SystemResult
        from kibsim.thermal.coupled import ThermalSystemResult
        res = ThermalSystemResult(dc=SystemResult(stackup={}), temperature={}, grid=(0, 0, 1), ambient_c=25.0,
                                  history=[60.0, 61.0], t_max=61.0, elapsed_s=3.0)
        self.win._run_clock.start()
        self.win._on_sim_succeeded(res)
        self.assertIsInstance(self.win.system_result, SystemResult)
        text = self.win.result_text.toPlainText()
        self.assertIn("Copper at its simulated temperature (electro-thermal): hottest 61.0 °C", text)
        self.assertIn("2 iteration(s)", text)

    def test_thermal_failure_pops_up(self):
        from unittest import mock
        from kibsim.ui.main_window import ThermalSetupError
        self.win._run_clock.start()
        with mock.patch("kibsim.ui.main_window.QMessageBox") as box:
            self.win._on_sim_failed(ThermalSetupError("board thermal model: no outline"), "")
            box.critical.assert_called_once()
            self.assertIn("Fix it in the Electro-thermal", box.critical.call_args[0][2])

    def test_worker_maps_the_thermal_error(self):
        from kibsim.ui.main_window import SimulationWorker, ThermalSetupError
        w = SimulationWorker([], 0.1, False)
        got = []
        w.failed.connect(lambda e, tb: got.append(e))
        w._handle(("error", "thermal", "temperature solve: singular", "tb"))
        self.assertIsInstance(got[0], ThermalSetupError)


class TestThermalPartError(unittest.TestCase):
    def test_process_reports_thermal_failures_as_thermal(self):
        """run_thermal sends error kind 'thermal' when the thermal part fails."""
        import queue as _q
        from unittest import mock
        from kibsim.thermal import coupled
        q = _q.Queue()
        fake_kipy = mock.MagicMock()
        with mock.patch.dict("sys.modules", {"kipy": fake_kipy}),                 mock.patch.object(coupled, "run_electrothermal", side_effect=coupled.ThermalPartError("no outline")):
            coupled.run_thermal(q, [], 0.1, False)
        kind = q.get_nowait()
        self.assertEqual(kind[:3], ("error", "thermal", "no outline"))


class TestCouplingAcceleration(unittest.TestCase):
    def test_geometric_series_extrapolated(self):
        from kibsim.thermal.coupled import next_temperatures
        # steps 60, 24 (ratio 0.4): the limit of the series is 100 + 60/(1-0.4) = 200... from 184: +16
        t0, t1, t2 = np.array([100.0]), np.array([160.0]), np.array([184.0])
        out = next_temperatures(t2, t1, t1 - t0)
        self.assertAlmostEqual(out[0], 200.0)

    def test_no_extrapolation_without_history_or_when_diverging(self):
        from kibsim.thermal.coupled import next_temperatures
        t = np.array([50.0])
        self.assertIs(next_temperatures(t, None, None), t)
        grow = next_temperatures(np.array([300.0]), np.array([200.0]), np.array([50.0]))   # ratio 2: as is
        self.assertEqual(grow[0], 300.0)


def _switch_board():
    """The low-side switch of the test board: J2 in (+24V/GND), J1 out (+24V / drain), Q1 to GND."""
    from kibsim.core.models import ComponentRef, PowerRail, UnifiedLoad, UnifiedSource
    r24 = PowerRail("+24V", 24.0, return_net_name="GND")
    r24.add_source(UnifiedSource(ComponentRef("J2"), ["2"], return_pad_names=["1"]))
    r24.add_load(UnifiedLoad(ComponentRef("J1"), 20.0, ["1"]))
    pad_nets = {"J1": [("1", "+24V"), ("2", "DRAIN"), ("3", "")],
                "J2": [("1", "GND"), ("2", "+24V")],
                "Q1": [("1", "GND"), ("2", "GND"), ("3", "GND"), ("4", "GATE"), ("5", "DRAIN")],
                "R2": [("1", "GND"), ("2", "GATE")],
                "C1": [("1", "+24V"), ("2", "GND")]}
    return [r24], pad_nets


class TestCompleteness(unittest.TestCase):
    def test_low_side_switch(self):
        from kibsim.thermal.completeness import check_completeness
        rails, pads = _switch_board()
        rep = check_completeness(rails, pads)
        kinds = {(f.kind, f.ref) for f in rep.findings}
        self.assertEqual(kinds, {("path", "J1"), ("part", "Q1")})
        path = next(f for f in rep.findings if f.kind == "path")
        self.assertIn("pin 2 on DRAIN, which is not simulated", path.text)
        self.assertEqual(rep.flagged_refs, ["Q1"])                 # not R2 (gate), not C1 (capacitor)
        self.assertIn("Q1", rep.banner_text())

    def test_explicit_zero_acknowledges_the_part(self):
        from kibsim.thermal.completeness import check_completeness
        rails, pads = _switch_board()
        rep = check_completeness(rails, pads, {"Q1": ComponentThermal("Q1", power_w=0.0)})
        self.assertEqual(rep.flagged_refs, [])
        self.assertFalse(rep.complete)                             # the return path is still missing
        rep2 = check_completeness(rails, pads, {"Q1": ComponentThermal("Q1", theta_jb=2.0)})   # data, no power
        self.assertEqual(rep2.flagged_refs, ["Q1"])

    def test_complete_return_path(self):
        from kibsim.thermal.completeness import check_completeness
        rails, pads = _switch_board()
        rails[0].loads[0].return_pad_names = ["2"]
        pads["J1"] = [("1", "+24V"), ("2", "GND")]
        pads["Q1"] = [("1", "GND"), ("4", "GATE"), ("5", "GATE")]
        self.assertTrue(check_completeness(rails, pads).complete)

    def test_return_pins_not_set(self):
        from kibsim.thermal.completeness import check_completeness
        rails, pads = _switch_board()
        pads["J1"] = [("1", "+24V"), ("2", "GND")]
        rep = check_completeness(rails, pads)
        self.assertTrue(any("return pins on GND are not set" in f.text for f in rep.findings))

    def test_return_net_without_reference(self):
        from kibsim.thermal.completeness import check_completeness
        rails, pads = _switch_board()
        rails[0].sources[0].return_pad_names = []
        rep = check_completeness(rails, pads)
        self.assertTrue(any(f.kind == "return" and "GND carries no return current" in f.text for f in rep.findings))

    def test_computed_power_counts(self):
        from kibsim.thermal.completeness import check_completeness
        rails, pads = _switch_board()
        self.assertEqual(check_completeness(rails, pads, computed_refs={"Q1"}).flagged_refs, [])


class TestCompletenessInTheWindow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        import tempfile
        from types import SimpleNamespace
        from kibsim.ui.thermal_window import ThermalWindow
        self.tmp = tempfile.TemporaryDirectory()
        self.win = ThermalWindow(None, project=SimpleNamespace(path=self.tmp.name, name="b"))
        rails, self.pads = _switch_board()
        self.win.power_tree.rails = rails
        self.win.board = object()                                  # any board: footprints are patched

    def tearDown(self):
        self.win.board = None
        self.win.close()
        self.tmp.cleanup()

    def _dialog(self, choice):
        """Patch QMessageBox so that the dialog 'clicks' choice: 'edit', 'run' or 'cancel'."""
        from unittest import mock
        box = mock.MagicMock()
        buttons = {}
        box.addButton.side_effect = lambda *a: buttons.setdefault(a[0] if isinstance(a[0], str) else "cancel",
                                                                  mock.sentinel.__getattr__(str(len(buttons))))
        box.clickedButton.side_effect = lambda: buttons.get({"edit": "Edit components", "run": "Run anyway"}.get(choice, "cancel"))
        cls = mock.MagicMock(return_value=box)
        return mock.patch("PySide6.QtWidgets.QMessageBox", cls), box

    def test_pre_run_dialog(self):
        from unittest import mock
        with mock.patch("kibsim.thermal.board.read_footprints", return_value=(self.pads, {})):
            patch, box = self._dialog("run")
            with patch:
                self.assertTrue(self.win.confirm_completeness())
            self.assertIn("Q1", box.setInformativeText.call_args[0][0])
            patch, _box = self._dialog("cancel")
            with patch:
                self.assertFalse(self.win.confirm_completeness())
            patch, _box = self._dialog("edit")
            with patch:
                self.assertFalse(self.win.confirm_completeness())
            self.assertEqual([c.ref for c in self.win.components()], ["Q1"])     # row added to fill in
            self.assertEqual(self.win.tabs.currentIndex(), self.win.TAB_THERMAL)
            # Q1 given 0 W explicitly: only the return-path finding is left, the dialog still asks
            self.win.comp_table.item(0, 2).setText("0")
            report = self.win.completeness_report()
            self.assertEqual(report.flagged_refs, [])
            self.assertEqual(len(report.findings), 1)

    def test_no_dialog_when_complete(self):
        from unittest import mock
        pads = dict(self.pads, J1=[("1", "+24V"), ("2", "GND")], Q1=[("1", "GND")])
        self.win.power_tree.rails[0].loads[0].return_pad_names = ["2"]
        with mock.patch("kibsim.thermal.board.read_footprints", return_value=(pads, {})), \
                mock.patch("PySide6.QtWidgets.QMessageBox") as cls:
            self.assertTrue(self.win.confirm_completeness())
            cls.assert_not_called()

    def test_banner_markers_and_heat_sources(self):
        from kibsim.simulation.system import SystemResult
        from kibsim.thermal.completeness import Finding
        from kibsim.thermal.coupled import ThermalSystemResult
        from kibsim.thermal.model import ComponentResult
        temps = np.full((21, 11), 30.0, dtype=np.float32)
        stackup = {"copper": {F: {"name": "F.Cu"}}, "stack": [{"type": "copper", "layer": F}], "layer_order": [F]}
        res = ThermalSystemResult(
            dc=SystemResult(stackup=stackup), temperature={F: temps}, grid=(0.0, 0.0, 1.0), ambient_c=25.0,
            components=[ComponentResult("U3", 0.65, "regulator", t_board=40.0)], joule_w={"+24V": 0.49},
            t_max=30.0, t_max_at=(F, 1.0, 1.0), passed_on_w={"J1": 480.0},
            findings=[Finding("part", "Q1 joins GND, DRAIN (on the current path) but has no power", ref="Q1"),
                      Finding("path", "J1 (20 A on +24V): the current returns via pin 2 on DRAIN", ref="J1")],
            footprints={"Q1": [(F, 5.0, 3.0, 8.0, 6.0)], "U3": [(F, 12.0, 4.0, 14.0, 6.0)], "R9": [(F, 1, 1, 2, 2)]})
        self.win.system_result = res
        self.win._update_results_ui()
        self.assertFalse(self.win.banner.isHidden())
        self.assertIn("Q1", self.win.banner.text())
        text = self.win.result_text.toPlainText()
        self.assertIn("Copper (I²R): +24V 0.490 W", text)
        self.assertIn("U3 0.65 W (regulator)", text)
        self.assertIn("Not counted as heat (loads passing their power on): J1 480 W", text)
        self.assertIn("MISSING", text)
        view = self.win.results_tabs.widget(0).view
        labels = {ref: lab.textItem.toPlainText() for ref, _box, lab in view.markers}
        self.assertEqual(labels, {"Q1": "? Q1: no power", "U3": "U3 0.65 W"})   # R9: neither heated nor flagged
        # a complete run hides the banner
        res.findings = []
        self.win._update_results_ui()
        self.assertTrue(self.win.banner.isHidden())
        self.assertIn("no missing heat source found", self.win.result_text.toPlainText())
