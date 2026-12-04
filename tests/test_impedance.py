"""Trace impedance: field solver against exact results, cross-sections from the stackup,
and the check of routed tracks over planes, slots, coplanar ground and differential pairs."""
import math
import unittest

import numpy as np
from scipy.special import ellipk
from shapely.geometry import box

from kibsim.impedance.board_check import (
    ImpedanceChecker, Layout, TrackSeg, pair_partner,
)
from kibsim.impedance.crosssection import (
    TraceGeometry, build_cross_section, reference_distance, solve_trace, structure_name,
)
from kibsim.impedance.fieldsolver import CrossSection, FieldSolver, Rect, graded_axis, solve

F, IN1, IN2, B = 0, 1, 2, 31

# 4-layer board: mask / F.Cu / 0.2 mm prepreg / In1 / 1.0 mm core / In2 / 0.2 mm prepreg / B.Cu / mask
STACK = [
    {"type": "mask", "thickness_mm": 0.01, "epsilon_r": 3.3},
    {"type": "copper", "layer": F, "name": "F.Cu", "thickness_mm": 0.035},
    {"type": "dielectric", "thickness_mm": 0.2, "epsilon_r": 4.4},
    {"type": "copper", "layer": IN1, "name": "In1.Cu", "thickness_mm": 0.035},
    {"type": "dielectric", "thickness_mm": 1.0, "epsilon_r": 4.6},
    {"type": "copper", "layer": IN2, "name": "In2.Cu", "thickness_mm": 0.035},
    {"type": "dielectric", "thickness_mm": 0.2, "epsilon_r": 4.4},
    {"type": "copper", "layer": B, "name": "B.Cu", "thickness_mm": 0.035},
    {"type": "mask", "thickness_mm": 0.01, "epsilon_r": 3.3},
]
NO_MASK = [e for e in STACK if e["type"] != "mask"]


def exact_stripline(w, b, er):
    """Centred zero-thickness stripline between planes b apart (Cohn, exact)."""
    k = 1 / np.cosh(np.pi * w / (2 * b))
    return 30 * np.pi / np.sqrt(er) * ellipk(k * k) / ellipk(1 - k * k)


def exact_coupled_stripline(w, s, b, er):
    """Edge-coupled zero-thickness stripline (Cohn, exact): (Zdiff, Zcomm)."""
    ke = np.tanh(np.pi * w / (2 * b)) * np.tanh(np.pi * (w + s) / (2 * b))
    ko = np.tanh(np.pi * w / (2 * b)) / np.tanh(np.pi * (w + s) / (2 * b))

    def z(k):
        return 30 * np.pi / np.sqrt(er) * ellipk(1 - k * k) / ellipk(k * k)
    return 2 * z(ko), z(ke) / 2


def hammerstad_jensen(w, h, er):
    """Zero-thickness microstrip (Hammerstad & Jensen 1980, ~0.2 % accurate): (Z0, eps_eff)."""
    u = w / h
    a = 1 + np.log((u ** 4 + (u / 52) ** 2) / (u ** 4 + 0.432)) / 49 + np.log(1 + (u / 18.1) ** 3) / 18.7
    b = 0.564 * ((er - 0.9) / (er + 3)) ** 0.053
    ee = (er + 1) / 2 + (er - 1) / 2 * (1 + 10 / u) ** (-a * b)
    f = 6 + (2 * np.pi - 6) * np.exp(-(30.666 / u) ** 0.7528)
    z_air = 60 * np.log(f / u + np.sqrt(1 + 4 / u ** 2))
    return z_air / np.sqrt(ee), ee


class TestFieldSolver(unittest.TestCase):
    def test_graded_axis_passes_through_every_key(self):
        x = graded_axis([0.0, 1.0, 1.035, 5.0], 0.001, 0.2)
        for k in (0.0, 1.0, 1.035, 5.0):
            self.assertAlmostEqual(np.min(np.abs(x - k)), 0.0, places=9)
        self.assertTrue(np.all(np.diff(x) > 0))
        self.assertLessEqual(np.diff(x).max(), 0.2 + 1e-9)

    def test_stripline_matches_exact_formula(self):
        for w, er in ((0.5, 4.4), (0.2, 3.5), (1.0, 4.0)):
            b, m = 1.0, 4.0
            xs = CrossSection((-m, m), (0, b), slabs=[(0, b, er)], signals=[Rect(-w / 2, w / 2, b / 2, b / 2)],
                              grounds=[Rect(-m, m, 0, 0), Rect(-m, m, b, b)])
            z = FieldSolver(xs, h_min=0.0005, ratio=1.15).solve().z0
            self.assertAlmostEqual(z / exact_stripline(w, b, er), 1.0, delta=0.006, msg=f"w={w}")

    def test_stripline_eps_eff_is_the_dielectric(self):
        xs = CrossSection((-4, 4), (0, 1), slabs=[(0, 1, 4.4)], signals=[Rect(-0.25, 0.25, 0.48, 0.52)],
                          grounds=[Rect(-4, 4, 0, 0), Rect(-4, 4, 1, 1)])
        self.assertAlmostEqual(solve(xs).eps_eff, 4.4, places=6)

    def test_microstrip_matches_hammerstad_jensen(self):
        h, er, m = 0.2, 4.5, 30
        for w in (0.1, 0.4, 1.0):
            xs = CrossSection((-m * h, m * h), (0, h + m * h), slabs=[(0, h, er)],
                              signals=[Rect(-w / 2, w / 2, h, h)], grounds=[Rect(-m * h, m * h, 0, 0)])
            r = FieldSolver(xs, h_min=w / 400, ratio=1.15).solve()
            z_ref, e_ref = hammerstad_jensen(w, h, er)
            self.assertAlmostEqual(r.z0 / z_ref, 1.0, delta=0.012, msg=f"w={w}")
            self.assertAlmostEqual(r.eps_eff / e_ref, 1.0, delta=0.01, msg=f"w={w}")

    def test_coupled_stripline_matches_exact_formula(self):
        w, s, b, er, m = 0.2, 0.2, 1.0, 4.0, 4.0
        xs = CrossSection((-m, m), (0, b), slabs=[(0, b, er)],
                          signals=[Rect(-s / 2 - w, -s / 2, b / 2, b / 2), Rect(s / 2, s / 2 + w, b / 2, b / 2)],
                          grounds=[Rect(-m, m, 0, 0), Rect(-m, m, b, b)])
        r = FieldSolver(xs, h_min=0.0005, ratio=1.15).solve()
        zdiff, zcomm = exact_coupled_stripline(w, s, b, er)
        self.assertAlmostEqual(r.zdiff / zdiff, 1.0, delta=0.008)
        self.assertAlmostEqual(r.zcomm / zcomm, 1.0, delta=0.008)

    def test_real_thickness_converges(self):
        """With copper thickness the default grid is within 0.2 % of a much finer one."""
        g = TraceGeometry(F, 0.35, ref_below=IN1)
        xs = build_cross_section(NO_MASK, g)
        z_default = FieldSolver(xs).solve().z0
        z_fine = FieldSolver(xs, h_min=0.035 / 160, ratio=1.1).solve().z0
        self.assertAlmostEqual(z_default / z_fine, 1.0, delta=0.002)

    def test_no_ground_is_an_error(self):
        xs = CrossSection((-1, 1), (0, 1), signals=[Rect(-0.1, 0.1, 0.5, 0.5)])
        with self.assertRaises(ValueError):
            solve(xs)


class TestCrossSection(unittest.TestCase):
    def test_typical_50_ohm_microstrip(self):
        """0.35 mm on 0.2 mm FR4 (eps 4.4), 35 um copper: about 50 ohm (KiCad's calculator: 50.4)."""
        z = solve_trace(NO_MASK, TraceGeometry(F, 0.35, ref_below=IN1)).z0
        self.assertAlmostEqual(z, 50.2, delta=1.0)

    def test_top_and_bottom_mirror(self):
        top = solve_trace(STACK, TraceGeometry(F, 0.3, ref_below=IN1)).z0
        bottom = solve_trace(STACK, TraceGeometry(B, 0.3, ref_above=IN2)).z0
        self.assertAlmostEqual(top, bottom, delta=0.01)

    def test_solder_mask_lowers_microstrip_impedance(self):
        g = TraceGeometry(F, 0.35, ref_below=IN1)
        bare, masked = solve_trace(NO_MASK, g), solve_trace(STACK, g)
        self.assertLess(masked.z0, bare.z0)
        self.assertGreater(masked.z0, bare.z0 - 3.0)
        self.assertGreater(masked.eps_eff, bare.eps_eff)

    def test_coplanar_ground_lowers_impedance(self):
        plain = solve_trace(STACK, TraceGeometry(F, 0.35, ref_below=IN1)).z0
        far = solve_trace(STACK, TraceGeometry(F, 0.35, ref_below=IN1, cpw_left=0.5, cpw_right=0.5)).z0
        near = solve_trace(STACK, TraceGeometry(F, 0.35, ref_below=IN1, cpw_left=0.15, cpw_right=0.15)).z0
        self.assertLess(near, far)
        self.assertLess(far, plain)

    def test_pair_closer_lowers_zdiff(self):
        wide = solve_trace(STACK, TraceGeometry(F, 0.2, ref_below=IN1, pair_gap=0.4)).zdiff
        tight = solve_trace(STACK, TraceGeometry(F, 0.2, ref_below=IN1, pair_gap=0.12)).zdiff
        single = solve_trace(STACK, TraceGeometry(F, 0.2, ref_below=IN1)).z0
        self.assertLess(tight, wide)
        self.assertLess(wide, 2 * single)

    def test_reference_further_away_raises_impedance(self):
        near = solve_trace(STACK, TraceGeometry(F, 0.35, ref_below=IN1)).z0
        far = solve_trace(STACK, TraceGeometry(F, 0.35, ref_below=IN2)).z0
        self.assertGreater(far, near * 1.5)

    def test_inner_layer_between_planes_is_stripline(self):
        g = TraceGeometry(IN1, 0.2, ref_above=F, ref_below=IN2)
        r = solve_trace(STACK, g)
        self.assertGreater(r.eps_eff, 4.4)   # all dielectric: between the 4.4 prepreg and the 4.6 core
        self.assertLess(r.eps_eff, 4.6)
        self.assertEqual(structure_name(STACK, g), "asymmetric stripline")

    def test_structure_names(self):
        self.assertEqual(structure_name(STACK, TraceGeometry(F, 0.3, ref_below=IN1)), "microstrip")
        self.assertEqual(structure_name(STACK, TraceGeometry(IN1, 0.3, ref_below=IN2)), "embedded microstrip")
        self.assertEqual(structure_name(STACK, TraceGeometry(F, 0.3, ref_below=IN1, pair_gap=0.2)),
                         "differential microstrip")
        self.assertEqual(structure_name(STACK, TraceGeometry(F, 0.3, ref_below=IN1, cpw_left=0.2)),
                         "coplanar microstrip")
        self.assertEqual(structure_name(STACK, TraceGeometry(F, 0.3)), "no reference")
        sym = [e for e in STACK]
        self.assertEqual(structure_name(sym, TraceGeometry(IN1, 0.3, ref_above=F, ref_below=IN2)), "asymmetric stripline")

    def test_reference_distance(self):
        self.assertAlmostEqual(reference_distance(STACK, TraceGeometry(F, 0.3, ref_below=IN1)), 0.2)
        self.assertAlmostEqual(reference_distance(STACK, TraceGeometry(F, 0.3, ref_below=IN2)), 0.2 + 0.035 + 1.0)
        self.assertIsNone(reference_distance(STACK, TraceGeometry(F, 0.3)))


# -- board check ----------------------------------------------------------------------

def track(net, layer, x0, y0, x1, y1, w=0.35):
    return TrackSeg(net, layer, w, x0, y0, x1, y1)


class TestPairNames(unittest.TestCase):
    def test_kicad_naming(self):
        names = {"USB_D+", "USB_D-", "/LVDS_P", "/LVDS_N", "CLKP", "CLKN", "VBUS", "NRST"}
        self.assertEqual(pair_partner("USB_D+", names), "USB_D-")
        self.assertEqual(pair_partner("USB_D-", names), "USB_D+")
        self.assertEqual(pair_partner("/LVDS_P", names), "/LVDS_N")
        self.assertEqual(pair_partner("CLKN", names), "CLKP")
        self.assertIsNone(pair_partner("VBUS", names))
        self.assertIsNone(pair_partner("NRST", names))        # ends in T, not P/N
        self.assertIsNone(pair_partner("LONE_P", names))      # no partner on the board

    def test_can_h_l_naming(self):
        names = {"CANH", "CANL", "/CAN1_H", "/CAN1_L", "SWITCH", "VDD_H"}
        self.assertEqual(pair_partner("CANH", names), "CANL")
        self.assertEqual(pair_partner("CANL", names), "CANH")
        self.assertEqual(pair_partner("/CAN1_L", names), "/CAN1_H")
        self.assertIsNone(pair_partner("SWITCH", names))      # ends in H, but no SWITCL
        self.assertIsNone(pair_partner("VDD_H", names))       # no VDD_L on the board


class TestBoardCheck(unittest.TestCase):
    def check(self, segments, zones, nets, targets=None, tol=10.0):
        layout = Layout(segments, zones)
        return ImpedanceChecker(layout, STACK).run(nets, targets or {}, tol)

    def test_track_over_plane_is_a_microstrip_on_target(self):
        zones = {IN1: [("GND", box(-5, -5, 25, 5))]}
        res = self.check([track("SIG", F, 0, 0, 20, 0)], zones, ["SIG"], {"SIG": 50.0})
        net, = res.nets
        sec, = net.sections
        self.assertEqual(sec.structure, "microstrip")
        self.assertAlmostEqual(sec.length_mm, 20.0, places=6)
        self.assertEqual(sec.geometry.ref_below, IN1)
        self.assertEqual(sec.status, "ok")
        self.assertAlmostEqual(sec.z, solve_trace(STACK, TraceGeometry(F, 0.35, ref_below=IN1)).z0)

    def test_slot_in_the_plane_is_found(self):
        """A 2 mm slot across the plane: the track over it (plus the margin) has no reference."""
        from shapely.geometry import Polygon
        plane = box(-5, -5, 25, 5).difference(box(9, -6, 11, 6))   # cut fully across
        res = self.check([track("SIG", F, 0, 0, 20, 0)], {IN1: [("GND", plane)]}, ["SIG"], {"SIG": 50.0})
        net, = res.nets
        noref = net.length_with("no reference")
        # slot 2 mm + margin (w/2 + 0.2 mm) on each side = 3.15 mm, within the 0.1 mm step
        self.assertAlmostEqual(noref, 2 + 2 * (0.175 + 0.2), delta=0.2)
        self.assertTrue(any("without a reference plane" in w for w in res.warnings))

    def test_further_plane_used_when_the_adjacent_layer_has_none(self):
        zones = {IN2: [("GND", box(-5, -5, 25, 5))]}
        res = self.check([track("SIG", F, 0, 0, 20, 0)], zones, ["SIG"], {"SIG": 50.0})
        sec, = res.nets[0].sections
        self.assertEqual(sec.geometry.ref_below, IN2)
        self.assertEqual(sec.status, "high")

    def test_own_net_zone_is_not_a_reference(self):
        zones = {IN1: [("SIG", box(-5, -5, 25, 5))]}
        res = self.check([track("SIG", F, 0, 0, 20, 0)], zones, ["SIG"])
        self.assertEqual(res.nets[0].sections[0].status, "no reference")

    def test_stripline_between_two_planes(self):
        zones = {F: [("GND", box(-5, -5, 25, 5))], IN2: [("VCC", box(-5, -5, 25, 5))]}
        res = self.check([track("SIG", IN1, 0, 0, 20, 0, w=0.2)], zones, ["SIG"])
        sec, = res.nets[0].sections
        self.assertEqual((sec.geometry.ref_above, sec.geometry.ref_below), (F, IN2))
        self.assertEqual(sec.status, "no target")
        self.assertIsNone(sec.deviation_pct)

    def test_coplanar_ground_beside_the_track(self):
        plane = {IN1: [("GND", box(-5, -5, 25, 5))]}
        pour = box(-5, -5, 25, 5).difference(box(-6, -0.175 - 0.2, 26, 0.175 + 0.2))   # 0.2 mm gaps
        res = self.check([track("SIG", F, 0, 0, 20, 0)], {**plane, F: [("GND", pour)]}, ["SIG"])
        sec, = res.nets[0].sections
        self.assertAlmostEqual(sec.geometry.cpw_left, 0.2, delta=0.006)
        self.assertAlmostEqual(sec.geometry.cpw_right, 0.2, delta=0.006)
        self.assertTrue(sec.structure.startswith("coplanar"))

    def test_far_pour_is_ignored(self):
        plane = {IN1: [("GND", box(-5, -5, 25, 5))]}
        pour = box(-5, -5, 25, 5).difference(box(-6, -2, 26, 2))      # 1.8 mm > 3 x 0.2 mm
        res = self.check([track("SIG", F, 0, 0, 20, 0)], {**plane, F: [("GND", pour)]}, ["SIG"])
        self.assertIsNone(res.nets[0].sections[0].geometry.cpw_left)

    def test_differential_pair(self):
        """Coupled over 16 mm, the ends fan out 1 mm apart: those parts count as uncoupled."""
        w, s = 0.2, 0.15
        off = (w + s) / 2
        segs = [track("D_P", F, 2, off, 18, off, w), track("D_N", F, 2, -off, 18, -off, w),
                track("D_P", F, 0, 1.0, 2, off, w), track("D_N", F, 0, -1.0, 2, -off, w)]
        zones = {IN1: [("GND", box(-5, -5, 25, 5))]}
        res = self.check(segs, zones, ["D_P", "D_N"], {"D_P": 100.0, "D_N": 100.0})
        p, n = res.nets
        self.assertEqual(p.partner, "D_N")
        coupled = [x for x in p.sections if x.coupled]
        self.assertTrue(coupled)
        main = max(coupled, key=lambda x: x.length_mm)
        self.assertAlmostEqual(main.geometry.pair_gap, s, delta=0.006)
        self.assertGreaterEqual(main.length_mm, 16.0 - 0.2)
        expected = solve_trace(STACK, TraceGeometry(F, w, ref_below=IN1, pair_gap=s)).zdiff
        self.assertAlmostEqual(main.z, expected, places=6)
        self.assertEqual(main.structure, "differential microstrip")
        # the N side sees the same pair
        self.assertAlmostEqual(max((x for x in n.sections if x.coupled), key=lambda x: x.length_mm).z, main.z, places=6)
        # sections of the pair compare Zdiff; uncoupled ones use 2 x Z0
        unc = [x for x in p.sections if not x.coupled and x.geometry is not None]
        for x in unc:
            self.assertAlmostEqual(x.zdiff, 2 * x.z0)
            self.assertIn("uncoupled", x.structure)

    def test_pieces_cover_the_track(self):
        res = self.check([track("SIG", F, 0, 0, 3, 4)], {IN1: [("GND", box(-5, -5, 25, 25))]}, ["SIG"])
        sec, = res.nets[0].sections
        total = sum(math.hypot(x1 - x0, y1 - y0) for x0, y0, x1, y1 in sec.pieces)
        self.assertAlmostEqual(total, 5.0, places=6)
        self.assertAlmostEqual(sec.pieces[0][0], 0.0, places=6)
        self.assertAlmostEqual(sec.pieces[-1][3], 4.0, places=6)

    def test_cancel(self):
        from kibsim.impedance.board_check import Cancelled
        layout = Layout([track("SIG", F, 0, 0, 20, 0)], {IN1: [("GND", box(-5, -5, 25, 5))]})
        with self.assertRaises(Cancelled):
            ImpedanceChecker(layout, STACK, should_stop=lambda: True).run(["SIG"], {})


class TestStackupExtraction(unittest.TestCase):
    """The extractor keeps every dielectric sub-layer and the solder masks ('stack')."""

    def test_stack_from_kipy_stackup(self):
        from types import SimpleNamespace as NS
        from kibsim.kicad.extractor import GeometryExtractor

        def cu(lid, name):
            return NS(type=1, layer=lid, user_name=name, thickness=35_000, enabled=True)

        def diel(*subs):
            return NS(type=2, layer=0, user_name="", thickness=sum(t for t, _e in subs), enabled=True,
                      dielectric=NS(layers=[NS(thickness=t, epsilon_r=e, material_name="FR4") for t, e in subs]))

        mask = NS(type=4, layer=0, user_name="F.Mask", thickness=10_000, enabled=True,
                  soldermask=NS(epsilon_r=3.8), dielectric=None)
        stackup = NS(layers=[mask, cu(3, "F.Cu"), diel((100_000, 4.1), (110_000, 4.3)), cu(34, "B.Cu")])
        board = NS(get_stackup=lambda: stackup)
        ex = GeometryExtractor(board)
        st = ex._get_stackup_protobuf()
        kinds = [(e["type"], round(e["thickness_mm"], 3), e.get("epsilon_r")) for e in st["stack"]]
        self.assertEqual(kinds, [("mask", 0.01, 3.8), ("copper", 0.035, None), ("dielectric", 0.1, 4.1),
                                 ("dielectric", 0.11, 4.3), ("copper", 0.035, None)])
        # the DC data is unchanged: one substrate between the coppers, its thicknesses summed
        self.assertAlmostEqual(st["substrate"][0]["thickness_mm"], 0.21)


if __name__ == "__main__":
    unittest.main()


class TestImpedanceWindow(unittest.TestCase):
    """The window with a board read beforehand (no KiCad): nets, targets, results, settings."""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        import tempfile
        from types import SimpleNamespace
        from kibsim.ui.impedance_window import ImpedanceWindow
        self.tmp = tempfile.TemporaryDirectory()
        project = SimpleNamespace(path=self.tmp.name, name="board")
        self.win = ImpedanceWindow(None, project=project)
        w, s = 0.2, 0.15
        off = (w + s) / 2
        self.win.layout_data = Layout(
            [track("D+", F, 0, off, 20, off, w), track("D-", F, 0, -off, 20, -off, w),
             track("SIG", F, 0, 3, 20, 3)],
            {IN1: [("GND", box(-5, -5, 25, 5))]})
        self.win.stack = STACK
        self.win._populate_nets()

    def tearDown(self):
        self.win.close()
        self.tmp.cleanup()

    def test_nets_listed_with_pairs(self):
        rows = {self.win._row_net(r): self.win.net_table.item(r, 2).text() for r in range(self.win.net_table.rowCount())}
        self.assertEqual(rows, {"D+": "D-", "D-": "D+", "SIG": ""})
        self.win.select_pairs()
        self.assertEqual(sorted(self.win.selected_nets()), ["D+", "D-"])

    def test_targets_default_and_pair_mirrored(self):
        self.assertEqual(self.win.effective_targets(["D+", "SIG"]), {"D+": 100.0, "SIG": 50.0})
        row = next(r for r in range(self.win.net_table.rowCount()) if self.win._row_net(r) == "D+")
        self.win.net_table.item(row, 3).setText("90")
        self.assertEqual(self.win.effective_targets(["D+", "D-"]), {"D+": 90.0, "D-": 90.0})

    def test_results_table_and_map(self):
        self.win.select_pairs()
        nets = self.win.selected_nets()
        res = ImpedanceChecker(self.win.layout_data, STACK).run(nets, self.win.effective_targets(nets), 10.0)
        self.win._on_done(res)
        t = self.win.result_table
        self.assertGreaterEqual(t.rowCount(), 2)
        structures = {t.item(r, 2).text() for r in range(t.rowCount())}
        self.assertIn("differential microstrip", structures)
        self.assertGreater(len(self.win.plot.listDataItems()), 0)
        t.selectRow(0)
        self.assertIsNotNone(self.win._highlight_item)
        self.win.combo_layer.setCurrentIndex(1)            # one layer only
        self.assertGreater(len(self.win.plot.listDataItems()), 0)

    def test_tolerance_change_restatuses_without_solving(self):
        nets = ["SIG"]
        res = ImpedanceChecker(self.win.layout_data, STACK).run(nets, {"SIG": 40.0}, 10.0)
        self.win._on_done(res)
        sec = res.nets[0].sections[0]
        self.assertEqual(sec.status, "high")                 # ~50 ohm against 40
        self.win.spin_tol.setValue(30.0)
        self.assertEqual(sec.status, "ok")

    def test_settings_saved_and_read_back(self):
        import os
        from types import SimpleNamespace
        from kibsim.core.config_manager import load_sections
        from kibsim.ui.impedance_window import ImpedanceWindow
        self.win.select_pairs()
        row = next(r for r in range(self.win.net_table.rowCount()) if self.win._row_net(r) == "D+")
        self.win.net_table.item(row, 3).setText("90")
        self.win.spin_tol.setValue(5.0)
        self.win.save_settings()
        path = os.path.join(self.tmp.name, "board.kibsim.json")
        imp = load_sections(path)["impedance"]
        self.assertEqual(imp["selected_nets"], ["D+", "D-"])
        self.assertEqual(imp["targets"], {"D+": 90.0, "D-": 90.0})
        self.assertEqual(imp["tolerance_pct"], 5.0)
        other = ImpedanceWindow(None, project=SimpleNamespace(path=self.tmp.name, name="board"))
        try:
            self.assertEqual(other.spin_tol.value(), 5.0)
            self.assertEqual(other._targets, {"D+": 90.0, "D-": 90.0})
            self.assertEqual(other._selected, {"D+", "D-"})
        finally:
            other.close()


BOARD_FILE_STACKUP = '''(kicad_pcb (setup
  (stackup
    (layer "F.SilkS" (type "Top Silk Screen"))
    (layer "F.Mask" (type "Top Solder Mask") (thickness 0.01))
    (layer "F.Cu" (type "copper") (thickness 0.035))
    (layer "dielectric 1" (type "prepreg") (thickness 0.1) (material "FR4") (epsilon_r 4.5) (loss_tangent 0.02)
      addsublayer (thickness 0.05) (material "7628") (epsilon_r 4.2) (loss_tangent 0.02))
    (layer "B.Cu" (type "copper") (thickness 0.018))
    (layer "B.Mask" (type "Bottom Solder Mask") (thickness 0.02) (epsilon_r 3.8))
    (copper_finish "None")
  )))'''


class TestStackupFile(unittest.TestCase):
    """KiCad 10's API gives no dielectric properties: they come from the saved board file."""

    def test_parse(self):
        from kibsim.kicad.stackup_file import parse_stackup
        st = parse_stackup(BOARD_FILE_STACKUP)
        self.assertEqual([(e["type"], e["thickness_mm"], e.get("epsilon_r")) for e in st],
                         [("mask", 0.01, 3.3), ("copper", 0.035, None), ("dielectric", 0.1, 4.5),
                          ("dielectric", 0.05, 4.2), ("copper", 0.018, None), ("mask", 0.02, 3.8)])

    def test_no_stackup(self):
        from kibsim.kicad.stackup_file import parse_stackup
        self.assertEqual(parse_stackup("(kicad_pcb (setup))"), [])

    def test_merge_keeps_the_api_layer_ids(self):
        from kibsim.kicad.stackup_file import merge_with_api, parse_stackup
        api = [{"type": "copper", "layer": 3, "name": "TOP"}, {"type": "dielectric", "thickness_mm": 0.15, "epsilon_r": 4.4},
               {"type": "copper", "layer": 34, "name": "BOT"}]
        merged = merge_with_api(api, parse_stackup(BOARD_FILE_STACKUP))
        cu = [e for e in merged if e["type"] == "copper"]
        self.assertEqual([(e["layer"], e["name"], e["thickness_mm"]) for e in cu], [(3, "TOP", 0.035), (34, "BOT", 0.018)])
        self.assertIsNone(merge_with_api(api[:1], parse_stackup(BOARD_FILE_STACKUP)))   # copper count differs

    def test_extractor_reads_the_file_when_the_api_has_no_dielectric_data(self):
        import os
        import tempfile
        from types import SimpleNamespace as NS
        from kibsim.kicad.extractor import GeometryExtractor
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "b.kicad_pcb")
            with open(path, "w", encoding="utf-8") as f:
                f.write(BOARD_FILE_STACKUP)
            layers = [NS(type=4, layer=0, user_name="F.Mask", thickness=10_000, enabled=False, soldermask=None),
                      NS(type=1, layer=3, user_name="F.Cu", thickness=35_000, enabled=False),
                      NS(type=2, layer=1, user_name="", thickness=150_000, enabled=False, dielectric=NS(layers=[])),
                      NS(type=1, layer=34, user_name="B.Cu", thickness=18_000, enabled=False)]
            board = NS(get_stackup=lambda: NS(layers=layers), name="b.kicad_pcb",
                       document=NS(project=NS(path=d)))
            st = GeometryExtractor(board)._get_stackup_protobuf()
        self.assertIn("board file", st["stack_source"])
        self.assertEqual([e.get("epsilon_r") for e in st["stack"] if e["type"] == "dielectric"], [4.5, 4.2])
        self.assertEqual([e["layer"] for e in st["stack"] if e["type"] == "copper"], [3, 34])
