"""Auto-add loads: value parsing, classification, review dialog, panel integration."""
import unittest
from unittest import mock

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from kipida.core.auto_loads import (
    CONNECTOR, IGNORED, LINK, LOAD, UNKNOWN, ComponentOnRail, classify, is_ground, parse_resistance,
)

app = QApplication.instance() or QApplication([])


class TestParseResistance(unittest.TestCase):
    def test_values_seen_on_a_real_board(self):
        cases = {"10K": 10e3, "4K7": 4.7e3, "31K2": 31.2e3, "100R": 100, "1M": 1e6, "0R": 0.0,
                 "2R5m": 2.5e-3, "1R": 1, "680K": 680e3, "4.7k": 4.7e3, "10k 1%": 10e3, "100": 100,
                 "2R2": 2.2, "10kΩ": 10e3}
        for text, ohms in cases.items():
            with self.subTest(text=text):
                self.assertAlmostEqual(parse_resistance(text), ohms, places=9)

    def test_not_a_resistance(self):
        for text in ("OPT", "DNP", "", "n.c."):
            with self.subTest(text=text):
                self.assertIsNone(parse_resistance(text))


def C(ref, value, others, pads=("1",)):
    return ComponentOnRail(ref, value, list(pads), list(others))


class TestClassify(unittest.TestCase):
    def roles(self, comps, v=3.3):
        return {p.ref: p for p in classify(comps, v, default_ic_current=0.02)}

    def test_rules(self):
        p = self.roles([
            C("C1", "100n", ["GND"]),                 # decoupling cap
            C("C2", "1u", ["SIG"]),                   # any capacitor: no DC current
            C("TP1", "", []),                         # test point
            C("R1", "10K", ["GND"]),                  # pull-down: 0.33 mA
            C("R2", "10K", ["ESP_EN"]),               # pull-up to a signal: link
            C("R3", "0R", ["GND"]),                   # 0 ohm to ground: suspicious
            C("R4", "OPT", ["GND"]),                  # unknown value
            C("D1", "SMAJ5", ["GND"]),                # TVS to ground
            C("D2", "SS34", ["VOUT"]),                # series diode
            C("FB1", "600R", ["+3V3_A"]),             # ferrite to another rail
            C("J1", "CONN", ["GND"]),                 # connector
            C("U1", "ESP32", ["GND", "IO1"], pads=("2", "3")),  # IC with two supply pins
            C("Y1", "8MHz", ["XI"]),                  # something else
        ])
        self.assertEqual(p["C1"].role, IGNORED)
        self.assertEqual(p["C2"].role, IGNORED)
        self.assertEqual(p["TP1"].role, IGNORED)
        self.assertEqual((p["R1"].role, p["R1"].selected), (LOAD, True))
        self.assertAlmostEqual(p["R1"].current, 3.3 / 10e3)
        self.assertEqual(p["R2"].role, LINK)
        self.assertEqual((p["R3"].role, p["R3"].selected), (LINK, False))
        self.assertEqual((p["R4"].role, p["R4"].current, p["R4"].selected), (LOAD, None, False))
        self.assertEqual(p["D1"].role, IGNORED)
        self.assertEqual(p["D2"].role, LINK)
        self.assertEqual(p["FB1"].role, LINK)
        self.assertEqual((p["J1"].role, p["J1"].selected), (CONNECTOR, False))
        self.assertEqual((p["U1"].role, p["U1"].current, p["U1"].selected, p["U1"].pads), (LOAD, 0.02, True, ["2", "3"]))
        self.assertTrue(p["U1"].default_current)
        self.assertEqual((p["Y1"].role, p["Y1"].selected), (UNKNOWN, False))

    def test_sorted_loads_first(self):
        out = classify([C("C1", "1u", ["GND"]), C("U2", "X", []), C("U10", "X", []), C("R1", "1K", ["GND"])], 5.0)
        self.assertEqual([p.ref for p in out], ["R1", "U2", "U10", "C1"])

    def test_ground_names(self):
        for n in ("GND", "PGND", "GND_ISO", "AGND", "VSS", "0V"):
            self.assertTrue(is_ground(n), n)
        for n in ("+3V3", "VCC", "VIN"):
            self.assertFalse(is_ground(n), n)


class TestDialog(unittest.TestCase):
    def make(self):
        from kipida.ui.auto_loads_dialog import AutoLoadsDialog
        proposals = classify([C("U1", "MCU", ["GND"]), C("U2", "LDO", ["GND"]), C("R1", "1K", ["GND"]),
                              C("C1", "1u", ["GND"])], 3.3, default_ic_current=0.01)
        return AutoLoadsDialog(None, "+3V3", 3.3, proposals, 0.01)

    def row(self, dlg, ref):
        return next(i for i, p in enumerate(dlg.proposals) if p.ref == ref)

    def test_default_current_follows_spin_unless_edited(self):
        from kipida.ui.auto_loads_dialog import COL_CURRENT
        dlg = self.make()
        dlg.table.item(self.row(dlg, "U2"), COL_CURRENT).setText("0.25")   # user edit
        dlg.spin_default.setValue(0.05)
        self.assertEqual(dlg.table.item(self.row(dlg, "U1"), COL_CURRENT).text(), "0.05")
        self.assertEqual(dlg.table.item(self.row(dlg, "U2"), COL_CURRENT).text(), "0.25")
        self.assertEqual(dlg.table.item(self.row(dlg, "R1"), COL_CURRENT).text(), "0.0033")

    def test_ok_returns_ticked_rows(self):
        from kipida.ui.auto_loads_dialog import COL_ADD
        dlg = self.make()
        dlg.table.item(self.row(dlg, "R1"), COL_ADD).setCheckState(Qt.CheckState.Unchecked)
        dlg._on_ok()
        self.assertEqual(dlg.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(sorted(r for r, _p, _a in dlg.selected_loads()), ["U1", "U2"])

    def test_missing_current_blocks_ok(self):
        from kipida.ui.auto_loads_dialog import COL_ADD, COL_CURRENT
        dlg = self.make()
        c1 = self.row(dlg, "C1")
        dlg.table.item(c1, COL_ADD).setCheckState(Qt.CheckState.Checked)   # ticked an ignored part, no current
        self.assertEqual(dlg.table.item(c1, COL_CURRENT).text(), "")
        with mock.patch.object(QMessageBox, "warning") as warn:
            dlg._on_ok()
        warn.assert_called_once()
        self.assertNotEqual(dlg.result(), QDialog.DialogCode.Accepted)


class FakeDiscoverer:
    def __init__(self, comps):
        self.comps = comps

    def get_component_details(self, net):
        return self.comps


class TestPanel(unittest.TestCase):
    def setUp(self):
        from kipida.core.models import ComponentRef, PowerRail, UnifiedLoad, UnifiedSource, VoltageRegulator
        from kipida.ui.power_tree_panel import PowerTreePanel
        self.panel = PowerTreePanel(board=None)
        r33 = PowerRail("+3V3", 3.3)
        r33.add_source(UnifiedSource(ComponentRef("J1"), ["1"]))
        r33.add_load(UnifiedLoad(ComponentRef("U1"), 0.1, ["5"]))
        r5 = PowerRail("+5V", 5.0)
        r5.add_child_regulator(VoltageRegulator("U9", "+5V", "U9", ["1"], "+3V3", "U9", ["3"]))
        self.panel.rails = [r33, r5, PowerRail("GND", 0.0)]
        self.panel._populate_rail_list(0)
        self.panel.discoverer = FakeDiscoverer([
            C("J1", "CONN", ["GND"], pads=("1",)),        # already the source
            C("U1", "MCU", ["GND"], pads=("5", "6")),     # pad 5 already a load, pad 6 free
            C("U9", "LDO", ["+5V"], pads=("3",)),         # regulator output
            C("R1", "10K", ["GND"]),
            C("C1", "100n", ["GND"]),
        ])

    def test_proposes_only_unassigned_pads_and_adds_loads(self):
        seen = {}

        def fake_exec(dlg):
            seen.update({p.ref: p.pads for p in dlg.proposals})
            dlg._on_ok()
            return QDialog.DialogCode.Accepted

        with mock.patch("kipida.ui.auto_loads_dialog.AutoLoadsDialog.exec", fake_exec):
            self.panel.on_auto_add_loads()
        self.assertEqual(seen, {"U1": ["6"], "R1": ["1"], "C1": ["1"]})
        loads = {(l.component_ref.ref_des, tuple(l.pad_names)): l.total_current for l in self.panel.rails[0].loads}
        self.assertIn(("U1", ("6",)), loads)
        self.assertAlmostEqual(loads[("R1", ("1",))], 3.3 / 10e3)
        self.assertNotIn(("C1", ("1",)), loads)

    def test_ground_rail_is_explained_not_proposed(self):
        self.panel._populate_rail_list(2)  # GND
        with mock.patch.object(QMessageBox, "information") as info, \
             mock.patch("kipida.ui.auto_loads_dialog.AutoLoadsDialog.exec") as ex:
            self.panel.on_auto_add_loads()
        info.assert_called_once()
        ex.assert_not_called()


if __name__ == "__main__":
    unittest.main()
