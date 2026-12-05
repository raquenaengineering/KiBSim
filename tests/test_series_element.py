"""Series elements (low-side switch, shunt...) on small fake boards, against hand calculations.

Circuit (like the heat test board): J1 input (pin 2 VIN on F.Cu, pin 1 GND on B.Cu) at x = 0;
load J2 at x = 50 (pin 1 VIN, pin 2 DRAIN, F.Cu); low-side MOSFET Q1 at x = 30 (pin 5 DRAIN on
F.Cu, pin 1 GND on B.Cu). Tracks: VIN 0-50 (F, y=0), DRAIN 30-50 (F, y=5), GND 0-30 (B, y=5);
between the 2 mm pads: VIN 48 mm, DRAIN 18 mm, GND 28 mm.
The 20 A of J2 go J1.2 -> VIN -> J2.1 | J2.2 -> DRAIN -> Q1 (R) -> GND -> J1.1.
"""
import unittest
from unittest import mock

from kibsim.core.config_manager import load_config, save_config
from kibsim.core.models import ComponentRef, PowerRail, SeriesElement, UnifiedLoad, UnifiedSource
from kibsim.simulation import system
from tests.test_pads_vias import B_CU, F_CU, Board, Footprint, Pad
from tests.test_return_path import GRID, RHO, T, W, Track, _Extractor

I = 20.0
R_Q1 = 1.4e-3


def r_track(length):
    return RHO * length / (W * T)


def switch_board(with_element=True, tc=0.0):
    j1 = Footprint([Pad("VIN", 0, 0, 2, 2, layers=(F_CU,), number="2"),
                    Pad("GND", 0, 5, 2, 2, layers=(B_CU,), number="1")])
    j1.reference = "J1"
    j2 = Footprint([Pad("VIN", 50, 0, 2, 2, layers=(F_CU,), number="1"),
                    Pad("DRAIN", 50, 5, 2, 2, layers=(F_CU,), number="2")])
    j2.reference = "J2"
    q1 = Footprint([Pad("DRAIN", 30, 5, 2, 2, layers=(F_CU,), number="5"),
                    Pad("GND", 30, 5, 2, 2, layers=(B_CU,), number="1")])
    q1.reference = "Q1"
    board = Board([j1, j2, q1])
    board.tracks = [Track("VIN", F_CU, 0, 50, y=0.0), Track("DRAIN", F_CU, 30, 50, y=5.0),
                    Track("GND", B_CU, 0, 30, y=5.0)]
    vin = PowerRail("VIN", 24.0, return_net_name="GND")
    vin.add_source(UnifiedSource(ComponentRef("J1"), ["2"], return_pad_names=["1"]))
    vin.add_load(UnifiedLoad(ComponentRef("J2"), total_current=I, pad_names=["1"], return_pad_names=["2"],
                             return_net="DRAIN"))
    if with_element:
        vin.series_elements.append(SeriesElement("Q1", "Q1", "DRAIN", ["5"], "GND", ["1"], R_Q1, temp_coeff=tc))
    return board, [vin]


def run(board, rails, temps=None):
    sim = system.SystemSimulator(board, log_callback=lambda m: None)
    sim.element_temperatures = temps or {}
    with mock.patch.object(system, "GeometryExtractor", _Extractor):
        return sim.run(rails, grid_size_mm=GRID)


class TestLowSideSwitch(unittest.TestCase):
    def test_current_flows_through_drain_switch_and_gnd(self):
        res = run(*switch_board())
        self.assertEqual(set(res.rails), {"VIN", "GND", "DRAIN"})
        self.assertEqual(res.rails["DRAIN"].role, "return")
        rep, = res.series_reports
        self.assertEqual((rep.ref_des, rep.current), ("Q1", I))
        self.assertAlmostEqual(rep.power_w, I ** 2 * R_Q1)
        self.assertAlmostEqual(rep.v_from - rep.v_to, I * R_Q1, places=12)
        # GND rises from 0 V at J1.1 to Q1's source over 28 mm of track (pad edge to edge)
        self.assertAlmostEqual(rep.v_to / (I * r_track(28.0)), 1.0, delta=0.05)
        load, = res.load_reports
        self.assertEqual(load.return_net, "DRAIN")
        # The drain at J2.2 is above Q1's drain by the drain track drop
        drain_rise = load.v_return - rep.v_from
        self.assertAlmostEqual(drain_rise / (I * r_track(18.0)), 1.0, delta=0.05)
        # The load sees 24 V minus every drop round the loop
        supply_drop = 24.0 - load.v_supply
        self.assertAlmostEqual(supply_drop / (I * r_track(48.0)), 1.0, delta=0.05)
        self.assertAlmostEqual(load.v_load, 24.0 - supply_drop - load.v_return, places=9)
        expected = 24.0 - I * (r_track(48.0) + r_track(18.0) + r_track(28.0) + R_Q1)
        self.assertAlmostEqual(load.v_load, expected, delta=0.05 * (24.0 - expected))

    def test_gnd_and_drain_copper_dissipate(self):
        from kibsim.thermal.coupled import joule_losses
        res = run(*switch_board())
        _j, per_net = joule_losses(res)
        for net, length in (("GND", 28.0), ("DRAIN", 18.0), ("VIN", 48.0)):
            self.assertAlmostEqual(per_net[net] / (I ** 2 * r_track(length)), 1.0, delta=0.06, msg=net)

    def test_resistance_follows_temperature(self):
        res = run(*switch_board(tc=0.005), temps={"Q1": 125.0})
        rep, = res.series_reports
        self.assertAlmostEqual(rep.resistance_ohm, R_Q1 * 1.5)
        self.assertEqual(rep.temperature_c, 125.0)
        self.assertAlmostEqual(rep.power_w, I ** 2 * R_Q1 * 1.5)

    def test_without_the_element_the_return_is_not_simulated(self):
        res = run(*switch_board(with_element=False))
        self.assertNotIn("DRAIN", res.rails)
        self.assertTrue(any("does not lead to GND" in w for w in res.warnings), res.warnings)
        self.assertIsNone(res.load_reports[0].v_return)

    def test_gnd_gets_no_current_at_the_loads_own_pin(self):
        """The load's return pad is on DRAIN: GND must not take its current at J2."""
        res = run(*switch_board())
        rep, = res.series_reports
        self.assertGreater(rep.v_to, 0.0)          # Q1's source is above J1's 0 V: the current is in GND


class TestElementCurrents(unittest.TestCase):
    def test_chain_and_sum(self):
        rail = PowerRail("VIN", 12.0, return_net_name="GND")
        rail.add_load(UnifiedLoad(ComponentRef("A"), 2.0, ["1"], ["2"], return_net="D1"))
        rail.add_load(UnifiedLoad(ComponentRef("B"), 3.0, ["1"], ["2"], return_net="D1"))
        rail.add_load(UnifiedLoad(ComponentRef("C"), 1.0, ["1"], ["2"]))            # straight to GND
        q = SeriesElement("Q", "Q", "D1", ["3"], "S1", ["2"], 0.01)
        rs = SeriesElement("RS", "RS", "S1", ["1"], "GND", ["2"], 0.002)              # shunt after the switch
        rail.series_elements = [q, rs]
        currents, problems = system.element_currents(rail)
        self.assertEqual((currents[id(q)], currents[id(rs)]), (5.0, 5.0))
        self.assertEqual(problems, [])

    def test_broken_chain(self):
        rail = PowerRail("VIN", 12.0, return_net_name="GND")
        rail.add_load(UnifiedLoad(ComponentRef("A"), 2.0, ["1"], ["2"], return_net="D1"))
        rail.series_elements = [SeriesElement("Q", "Q", "D1", ["3"], "S1", ["2"], 0.01)]
        _c, problems = system.element_currents(rail)
        self.assertEqual(len(problems), 1)

    def test_config_round_trip(self):
        import os
        import tempfile
        _b, rails = switch_board(tc=0.005)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "c.json")
            save_config(rails, path)
            r, = load_config(path)
        self.assertEqual(r.loads[0].return_net, "DRAIN")
        self.assertEqual(r.series_elements, rails[0].series_elements)

    def test_old_configs_unchanged(self):
        """Without series elements or load return nets, nothing new is written."""
        from kibsim.core.config_manager import _rail_to_dict
        rail = PowerRail("5V", 5.0, return_net_name="GND")
        rail.add_load(UnifiedLoad(ComponentRef("U1"), 1.0, ["1"], ["2"]))
        d = _rail_to_dict(rail)
        self.assertNotIn("series_elements", d)
        self.assertNotIn("return_net", d["loads"][0])


if __name__ == "__main__":
    unittest.main()


class TestSeriesThermal(unittest.TestCase):
    def test_component_power_from_the_element(self):
        from kibsim.thermal.coupled import component_powers
        _b, rails = switch_board(tc=0.005)
        p = component_powers(rails)
        (w, origin, _t), = p["Q1"]
        self.assertEqual(origin, "series")
        self.assertAlmostEqual(w, I ** 2 * R_Q1)
        (w_hot, _o, text), = component_powers(rails, element_temps={"Q1": 125.0})["Q1"]
        self.assertAlmostEqual(w_hot, I ** 2 * R_Q1 * 1.5)
        self.assertIn("125 °C", text)

    def test_element_temperatures(self):
        import numpy as np
        from kibsim.thermal.coupled import element_temperatures
        T = np.array([30.0, 40.0, 50.0, 90.0])
        entries = {"Q1": {"junction": 3, "nodes": [0, 1]}, "R1": {"junction": None, "nodes": [1, 2]}}
        self.assertEqual(element_temperatures(None, T, entries), {"Q1": 90.0, "R1": 45.0})

    def test_completeness_with_the_element(self):
        from kibsim.thermal.completeness import check_completeness
        _b, rails = switch_board()
        pads = {"J1": [("1", "GND"), ("2", "VIN")], "J2": [("1", "VIN"), ("2", "DRAIN")],
                "Q1": [("1", "GND"), ("4", "GATE"), ("5", "DRAIN")], "R2": [("1", "GND"), ("2", "GATE")]}
        self.assertTrue(check_completeness(rails, pads).complete)
        _b, no_el = switch_board(with_element=False)
        rep = check_completeness(no_el, pads)
        self.assertTrue(any("does not reach GND" in f.text for f in rep.findings))


class TestSeriesUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    NETS = {"Q1": {"GND": ["1", "2", "3"], "GATE": ["4"], "DRAIN": ["5"]},
            "J2": {"VIN": ["1"], "DRAIN": ["2"]}, "R5": {"GND": ["1"]}}

    def test_dialog_defaults_and_result(self):
        from kibsim.ui.series_element_dialog import SeriesElementDialog
        _b, rails = switch_board(with_element=False)
        dlg = SeriesElementDialog(None, self.NETS, rails[0])
        self.assertEqual(sorted(dlg.lst.item(i).text() for i in range(dlg.lst.count())), ["J2", "Q1"])  # 2+ nets
        from PySide6.QtCore import Qt
        dlg.lst.setCurrentItem(dlg.lst.findItems("Q1", Qt.MatchFlag.MatchExactly)[0])
        self.assertEqual(dlg.cmb_to.currentText(), "GND")        # the rail's return net
        self.assertEqual(dlg.cmb_from.currentText(), "DRAIN")    # where J2 returns
        dlg.spin_r.setValue(1.4)
        dlg.spin_tc.setValue(0.5)
        e = dlg.get_element()
        self.assertEqual((e.ref_des, e.from_net, e.from_pads, e.to_net, e.to_pads),
                         ("Q1", "DRAIN", ["5"], "GND", ["1", "2", "3"]))
        self.assertAlmostEqual(e.resistance_ohm, 1.4e-3)
        self.assertAlmostEqual(e.temp_coeff, 0.005)
        edit = SeriesElementDialog(None, self.NETS, rails[0], element=e)
        self.assertEqual(edit.get_element(), e)

    def test_load_return_net_choice(self):
        from PySide6.QtCore import Qt
        from kibsim.ui.component_selector import ComponentSelectorDialog
        dlg = ComponentSelectorDialog(None, "Load", "VIN", {"J2": []}, return_net="GND", return_pads={},
                                      component_nets=lambda ref: self.NETS.get(ref, {}))
        dlg.set_mode("LOAD")
        dlg.lst_comps.setCurrentItem(dlg.lst_comps.findItems("J2", Qt.MatchFlag.MatchExactly)[0])
        self.assertEqual(dlg.cmb_return_net.currentText(), "DRAIN")    # J2 has no GND pin
        self.assertEqual(dlg.get_return_net(), "DRAIN")
        self.assertEqual(dlg.get_return_pads(), ["2"])
        # with GND available it is the default, and "" means the rail's return net
        dlg2 = ComponentSelectorDialog(None, "Load", "VIN", {"Q1": []}, return_net="GND", return_pads={"Q1": ["1"]},
                                       component_nets=lambda ref: self.NETS.get(ref, {}))
        dlg2.set_mode("LOAD")
        dlg2.lst_comps.setCurrentItem(dlg2.lst_comps.findItems("Q1", Qt.MatchFlag.MatchExactly)[0])
        self.assertEqual(dlg2.get_return_net(), "")

    def test_power_tree_rows_edit_remove(self):
        from kibsim.ui.power_tree_panel import PowerTreePanel
        panel = PowerTreePanel(None)
        _b, rails = switch_board()
        panel.rails = rails
        panel._populate_rail_list(0)
        rows = [panel.comp_list.topLevelItem(i).text(0) for i in range(panel.comp_list.topLevelItemCount())]
        self.assertEqual(rows, ["SOURCE", "LOAD", "SERIES"])
        series_row = panel.comp_list.topLevelItem(2)
        self.assertEqual((series_row.text(1), series_row.text(2), series_row.text(3)), ("Q1", "1.4 mΩ", "DRAIN → GND"))
        self.assertIn("→ DRAIN", panel.comp_list.topLevelItem(1).text(3))
        panel.comp_list.setCurrentItem(series_row)
        panel.on_del_component()
        self.assertEqual(rails[0].series_elements, [])
