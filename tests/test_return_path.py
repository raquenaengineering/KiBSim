"""Supply + return path ("two-terminal") simulation, end to end on small fake boards.

Real extractor, mesher and solver; only the board is faked (kipy-shaped objects).
"""
import unittest
from unittest import mock

from kibsim.core.models import ComponentRef, PowerRail, UnifiedLoad, UnifiedSource, VoltageRegulator
from kibsim.kicad.extractor import GeometryExtractor
from kibsim.simulation import system
from tests.test_pads_vias import B_CU, F_CU, MM, Board, Footprint, Net, Pad, V

RHO, T = 1.68e-5, 0.035
STACKUP = {
    "copper": {F_CU: {"name": "F.Cu", "thickness_mm": T}, B_CU: {"name": "B.Cu", "thickness_mm": T}},
    "layer_order": [F_CU, B_CU],
    "substrate": [{"thickness_mm": 1.5, "between": [F_CU, B_CU]}],
    "resistivity": RHO,
}
GRID = 0.1
W = 1.0                      # track width, mm


class Track:
    def __init__(self, net, layer, x0, x1, y=0.0, width=W):
        self.net, self.layer = Net(net), layer
        self.start, self.end = V(x0, y), V(x1, y)
        self.width = int(width * MM)


class _Extractor(GeometryExtractor):
    def get_board_stackup(self):
        return STACKUP


def part(ref, x, pads):
    """Footprint `ref` at x with pads [(number, net, layer)], 2 x 2 mm, all at the same spot."""
    fp = Footprint([Pad(net, x, 0.0, 2.0, 2.0, layers=(layer,), number=num) for num, net, layer in pads])
    fp.reference = ref
    return fp


def run(board, rails):
    sim = system.SystemSimulator(board, log_callback=lambda m: None)
    with mock.patch.object(system, "GeometryExtractor", _Extractor):
        return sim, sim.run(rails, grid_size_mm=GRID)


def r_track(length):
    return RHO * length / (W * T)


def out_and_back(return_net="GND"):
    """VCC on F.Cu and GND on B.Cu, 50 mm each, J1 (source) at x=0, U1 (load, 2 A) at x=50."""
    board = Board([part("J1", 0, [("1", "VCC", F_CU), ("2", "GND", B_CU)]),
                   part("U1", 50, [("1", "VCC", F_CU), ("2", "GND", B_CU)])])
    board.tracks = [Track("VCC", F_CU, 0, 50), Track("GND", B_CU, 0, 50)]
    vcc = PowerRail("VCC", 5.0, return_net_name=return_net)
    vcc.add_source(UnifiedSource(ComponentRef("J1"), ["1"], return_pad_names=["2"]))
    vcc.add_load(UnifiedLoad(ComponentRef("U1"), total_current=2.0, pad_names=["1"], return_pad_names=["2"]))
    return board, [vcc]


class TestOutAndBack(unittest.TestCase):
    def test_load_sees_supply_drop_plus_return_rise(self):
        board, rails = out_and_back()
        _sim, res = run(board, rails)
        self.assertEqual(res.solve_order, ["GND", "VCC"])
        self.assertEqual(res.rails["GND"].role, "return")
        self.assertEqual(res.rails["VCC"].role, "supply")
        rep, = res.load_reports
        drop, rise = 5.0 - rep.v_supply, rep.v_return
        self.assertGreater(rise, 0)
        # Same geometry out and back: the ground rises as much as the supply drops
        self.assertAlmostEqual(rise / drop, 1.0, delta=0.01)
        self.assertAlmostEqual(rep.v_load, 5.0 - drop - rise, places=9)
        # ~2 A x 48 mm of 1 mm track (pad edge to pad edge) each way
        self.assertAlmostEqual(drop / (2.0 * r_track(48.0)), 1.0, delta=0.05)
        self.assertEqual(rep.return_net, "GND")
        self.assertIn("return +", system.format_load_report(rep))

    def test_without_return_net_behaves_as_before(self):
        board, rails = out_and_back(return_net="")
        _sim, res = run(board, rails)
        self.assertEqual(set(res.rails), {"VCC"})
        rep, = res.load_reports
        self.assertIsNone(rep.v_return)
        self.assertEqual(rep.v_load, rep.v_supply)
        # The supply drop is the same as with the return path (the GND side does not change it)
        board2, rails2 = out_and_back()
        _sim2, res2 = run(board2, rails2)
        self.assertAlmostEqual(res2.load_reports[0].v_supply, rep.v_supply, places=9)

    def test_return_net_without_reference_is_reported(self):
        board, rails = out_and_back()
        rails[0].sources[0].return_pad_names = []
        _sim, res = run(board, rails)
        self.assertNotIn("GND", res.rails)
        self.assertTrue(any("no 0 V reference" in w for w in res.warnings), res.warnings)
        self.assertIsNone(res.load_reports[0].v_return)


class TestRegulatorGround(unittest.TestCase):
    """12 V in at J1 (x=0); regulator U2 at x=20; 1 A load U3 on 5 V at x=40.

    GND runs along B.Cu from J1 to U3 past the regulator's GND pin. Ground current
    J1 <- U2 is the input current, U2 <- U3 the load current; the regulator's GND pin
    takes the difference I_out - I_in.
    """

    def _run(self, reg_type, eff=0.9):
        board = Board([part("J1", 0, [("1", "VIN", F_CU), ("2", "GND", B_CU)]),
                       part("U2", 20, [("1", "VIN", F_CU), ("3", "GND", B_CU)]),
                       part("U2B", 22, [("2", "V5", F_CU)]),          # regulator output pad (own footprint)
                       part("U3", 40, [("1", "V5", F_CU), ("2", "GND", B_CU)])])
        board.tracks = [Track("VIN", F_CU, 0, 20), Track("V5", F_CU, 22, 40), Track("GND", B_CU, 0, 40)]
        vin = PowerRail("VIN", 12.0, return_net_name="GND")
        vin.add_source(UnifiedSource(ComponentRef("J1"), ["1"], return_pad_names=["2"]))
        v5 = PowerRail("V5", 5.0, return_net_name="GND")
        v5.add_load(UnifiedLoad(ComponentRef("U3"), total_current=1.0, pad_names=["1"], return_pad_names=["2"]))
        vin.add_child_regulator(VoltageRegulator(
            name="U2", input_rail_name="VIN", input_ref_des="U2", input_pad_names=["1"],
            output_rail_name="V5", output_ref_des="U2B", output_pad_names=["2"], reg_type=reg_type,
            efficiency=eff, gnd_ref_des="U2", gnd_pad_names=["3"]))
        sim, res = run(board, [vin, v5])
        gnd = res.rails["GND"]
        v_gnd = {ref: sim._mean_voltage(gnd, ref, [pad]) for ref, pad in (("J1", "2"), ("U2", "3"), ("U3", "2"))}
        v_out = sim._mean_voltage(res.rails["V5"], "U2B", ["2"])
        return res, v_gnd, v_out

    def test_linear_regulator_draws_no_ground_current(self):
        _res, g, v_out = self._run("LINEAR")
        self.assertAlmostEqual(g["J1"], 0.0, places=9)                    # the reference
        # 1 A in and out: the whole 1 A flows J1 <- U2 <- U3 on GND
        self.assertAlmostEqual((g["U3"] - g["U2"]) / g["U2"], 1.0, delta=0.05)    # 18 mm vs ~18 mm
        # The output sits on the regulator's own ground
        self.assertAlmostEqual(v_out, 5.0 + g["U2"], places=9)

    def test_switching_regulator_ground_current_is_i_out_minus_i_in(self):
        _res, g, v_out = self._run("SWITCHING", eff=0.9)
        i_in = 5.0 * 1.0 / (0.9 * 12.0)                                    # 0.463 A
        # J1 <- U2 carries I_in, U2 <- U3 carries I_out = 1 A (similar lengths)
        self.assertAlmostEqual(g["U2"] / (g["U3"] - g["U2"]), i_in / 1.0, delta=0.03)
        self.assertAlmostEqual(v_out, 5.0 + g["U2"], places=9)

    def test_load_report(self):
        res, g, v_out = self._run("LINEAR")
        rep, = [r for r in res.load_reports if r.ref_des == "U3"]
        self.assertAlmostEqual(rep.v_return, g["U3"], places=9)
        # The output is regulated against U2's ground, the load sits on its own ground further
        # along: it loses the V5 track drop plus the ground difference between the two
        lost = 5.0 - rep.v_load
        self.assertAlmostEqual(lost, (v_out - rep.v_supply) + (g["U3"] - g["U2"]), places=9)
        expected = 1.0 * (r_track(16.0) + r_track(18.0))      # V5 22..40 (pad edges 23..39), GND 20..40
        self.assertAlmostEqual(lost / expected, 1.0, delta=0.1)


class TestReturnPinHelpers(unittest.TestCase):
    def test_default_return_net(self):
        from kibsim.core.return_path import default_return_net, ground_nets
        self.assertEqual(default_return_net(["+5V", "AGND", "GND", "VCC"]), "GND")
        self.assertEqual(default_return_net(["+5V", "PGND", "AGND_SENSE"]), "PGND")
        self.assertEqual(default_return_net(["+5V", "VCC"]), "")
        self.assertEqual(ground_nets(["GND", "+5V", "AGND"]), ["GND", "AGND"])

    def test_fill_return_pins(self):
        from kibsim.core.return_path import fill_return_pins
        v5 = PowerRail("5V", 5.0, return_net_name="GND")
        v5.add_source(UnifiedSource(ComponentRef("J1"), ["1"]))
        v5.add_load(UnifiedLoad(ComponentRef("U1"), 1.0, ["VDD"]))
        v5.add_load(UnifiedLoad(ComponentRef("R9"), 0.1, ["1"], return_pad_names=["kept"]))
        v12 = PowerRail("12V", 12.0)
        reg = VoltageRegulator("U3", "12V", "U3", ["VIN"], "5V", "U3", ["VOUT"])
        v12.add_child_regulator(reg)
        pads = {"J1": ["2"], "U1": ["GND", "EP"], "R9": ["2"], "U3": ["GND"]}
        self.assertEqual(fill_return_pins(v5, [v12, v5], pads), 3)
        self.assertEqual(v5.sources[0].return_pad_names, ["2"])
        self.assertEqual(v5.loads[0].return_pad_names, ["GND", "EP"])
        self.assertEqual(v5.loads[1].return_pad_names, ["kept"])        # already set: left alone
        self.assertEqual((reg.gnd_ref_des, reg.gnd_pad_names), ("U3", ["GND"]))


class TestPanelReturnNet(unittest.TestCase):
    def test_choosing_a_return_net_fills_the_return_pins(self):
        from PySide6.QtWidgets import QApplication
        QApplication.instance() or QApplication([])
        from kibsim.ui.power_tree_panel import NO_RETURN, PowerTreePanel

        class Pad:
            def __init__(self, n):
                self.number = n

        class Discoverer:
            def get_all_net_names(self):
                return ["5V", "GND", "AGND"]

            def get_components_on_net(self, net):
                return {"GND": {"J1": [Pad("2")], "U1": [Pad("3")]}}.get(net, {})

        panel = PowerTreePanel(board=None, log_callback=lambda m: None)
        panel.discoverer = Discoverer()
        rail = PowerRail("5V", 5.0)
        rail.add_source(UnifiedSource(ComponentRef("J1"), ["1"]))
        rail.add_load(UnifiedLoad(ComponentRef("U1"), 1.0, ["1"]))
        panel.rails = [rail]
        panel._populate_rail_list(0)
        items = [panel.cmb_return.itemText(i) for i in range(panel.cmb_return.count())]
        self.assertEqual(items[:3], [NO_RETURN, "GND", "AGND"])              # ground nets first
        panel.on_return_net_change("GND")
        self.assertEqual(rail.return_net_name, "GND")
        self.assertEqual(rail.sources[0].return_pad_names, ["2"])
        self.assertEqual(rail.loads[0].return_pad_names, ["3"])
        self.assertEqual(panel.comp_list.topLevelItem(1).text(3), "1 + 1 return")
        panel.on_return_net_change(NO_RETURN)
        self.assertEqual((rail.return_net_name, rail.loads[0].return_pad_names), ("", []))


if __name__ == "__main__":
    unittest.main()
