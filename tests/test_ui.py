"""Headless smoke tests for the PySide6 UI (QT_QPA_PLATFORM=offscreen, see conftest)."""
import unittest

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from kibsim.core.models import ComponentRef, PowerRail, UnifiedLoad, VoltageRegulator

app = QApplication.instance() or QApplication([])


class FakePad:
    def __init__(self, number):
        self.number = number


class FakeDiscoverer:
    nets = {
        "+5V": {"U1": [FakePad("1"), FakePad("2")], "J1": [FakePad("1")]},
        "+3V3": {"U1": [FakePad("5")], "U2": [FakePad("7"), FakePad("8")]},
        "GND": {"U1": [FakePad("3"), FakePad("EP")], "J1": [FakePad("2")]},
    }

    def get_components_on_net(self, net):
        return self.nets.get(net, {})


class TestComponentSelector(unittest.TestCase):
    def setUp(self):
        from kibsim.ui.component_selector import ComponentSelectorDialog
        self.dlg = ComponentSelectorDialog(None, "Select", "+5V", FakeDiscoverer.nets["+5V"])

    def test_load_all_pads(self):
        self.dlg.set_mode("LOAD")
        self.dlg.lst_comps.setCurrentItem(self.dlg.lst_comps.findItems("U1", Qt.MatchFlag.MatchExactly)[0])
        self.dlg.txt_val.setText("0.5")
        self.dlg.hide()  # get_selection must not depend on widget visibility
        self.assertEqual(self.dlg.get_selection(), ("U1", 0.5, ["1", "2"]))

    def test_source_subset_of_pads_via_prepopulate(self):
        self.dlg.set_mode("SOURCE")
        self.dlg.prepopulate("U1", 0.0, ["2"])
        self.assertFalse(self.dlg.chk_all_pads.isChecked())
        self.assertEqual(self.dlg.get_selection(), ("U1", 0.0, ["2"]))
        self.assertEqual(self.dlg.get_return_pads(), [])          # no return net: no return pins
        self.assertTrue(self.dlg.return_list.isHidden())


class TestComponentSelectorReturnPins(unittest.TestCase):
    def setUp(self):
        from kibsim.ui.component_selector import ComponentSelectorDialog
        self.dlg = ComponentSelectorDialog(None, "Select", "+5V", FakeDiscoverer.nets["+5V"], return_net="GND",
                                           return_pads={"U1": ["3", "EP"], "J1": ["2"]})

    def test_all_return_pins_checked_by_default(self):
        self.dlg.set_mode("LOAD")
        self.dlg.lst_comps.setCurrentItem(self.dlg.lst_comps.findItems("U1", Qt.MatchFlag.MatchExactly)[0])
        self.assertEqual(self.dlg.get_return_pads(), ["3", "EP"])
        self.dlg.lst_comps.setCurrentItem(self.dlg.lst_comps.findItems("J1", Qt.MatchFlag.MatchExactly)[0])
        self.assertEqual(self.dlg.get_return_pads(), ["2"])

    def test_prepopulate_keeps_chosen_return_pins(self):
        self.dlg.set_mode("LOAD")
        self.dlg.prepopulate("U1", 1.0, ["1", "2"], return_pads=["EP"])
        self.assertEqual(self.dlg.get_return_pads(), ["EP"])


class TestRegulatorDialog(unittest.TestCase):
    def test_prepopulate_round_trip(self):
        from kibsim.ui.regulator_dialog import RegulatorDialog
        reg = VoltageRegulator(name="old", input_rail_name="+5V", input_ref_des="U1", input_pad_names=["2"],
                               output_rail_name="+3V3", output_ref_des="U1", output_pad_names=["5"],
                               reg_type="SWITCHING", efficiency=0.9)
        dlg = RegulatorDialog(None, "Edit", ["+5V", "+3V3"], FakeDiscoverer(),
                              input_rail=reg.input_rail_name, output_rail=reg.output_rail_name)
        dlg.prepopulate(reg)
        self.assertEqual(dlg.get_value(), {
            'name': "U1 (+3V3)", 'input_rail': "+5V", 'input_ref_des': "U1", 'input_pads': ["2"],
            'output_rail': "+3V3", 'output_ref_des': "U1", 'output_pads': ["5"],
            'type': "SWITCHING", 'efficiency': 0.9, 'gnd_ref_des': "", 'gnd_pads': [],
        })
        self.assertTrue(dlg.txt_eff.isEnabled())
        self.assertFalse(dlg.box_gnd.isEnabled())            # output rail has no return net

    def test_gnd_pin_on_return_net(self):
        from kibsim.ui.regulator_dialog import RegulatorDialog
        reg = VoltageRegulator(name="old", input_rail_name="+5V", input_ref_des="U1", input_pad_names=["2"],
                               output_rail_name="+3V3", output_ref_des="U1", output_pad_names=["5"],
                               gnd_ref_des="U1", gnd_pad_names=["EP"])
        dlg = RegulatorDialog(None, "Edit", ["+5V", "+3V3"], FakeDiscoverer(), input_rail="+5V",
                              output_rail="+3V3", return_net_for=lambda rail: "GND")
        dlg.prepopulate(reg)
        v = dlg.get_value()
        self.assertEqual((v['gnd_ref_des'], v['gnd_pads']), ("U1", ["EP"]))     # the saved choice
        self.assertEqual(dlg.lbl_gnd_net.text(), "GND")
        # A new regulator: all of the part's GND pads proposed
        new = RegulatorDialog(None, "Add", ["+5V", "+3V3"], FakeDiscoverer(), input_rail="+5V",
                              output_rail="+3V3", return_net_for=lambda rail: "GND")
        self.assertEqual((new.get_value()['gnd_ref_des'], new.get_value()['gnd_pads']), ("U1", ["3", "EP"]))


class TestResultsView(unittest.TestCase):
    def _rail_result(self):
        from kibsim.simulation.mesh import Mesh
        from kibsim.simulation.system import RailResult
        m = Mesh()
        m.grid_origin, m.grid_step = (0.0, 0.0), 1.0
        res = {}
        for nid, (xi, yi, lid) in enumerate([(0, 0, 0), (1, 0, 0), (0, 0, 2), (1, 0, 2)]):
            m.nodes.append(nid)
            m.node_map[(xi, yi, lid)] = nid
            m.node_coords[nid] = (float(xi), float(yi), lid)
            res[nid] = 3.3 - 0.01 * nid
        return RailResult("+3V3", m, res, min(res.values()), max(res.values()))

    def test_tabs_follow_stackup_order(self):
        from kibsim.ui.results_view import RailResultsWidget
        # KiCad 9+ ids: F.Cu=0, B.Cu=2 -> stackup order must win over id order
        stackup = {'copper': {0: {'name': 'F.Cu'}, 2: {'name': 'B.Cu'}}, 'layer_order': [0, 2]}
        view = RailResultsWidget(self._rail_result(), stackup, scale_pct=5.0)
        self.assertEqual([view.tabText(i) for i in range(view.count())], ["3D View", "F.Cu", "B.Cu"])

    def test_scale_range_updates_levels_and_hover(self):
        from kibsim.ui.results_view import RailResultsWidget, drop_levels
        view = RailResultsWidget(self._rail_result(), {'copper': {}, 'layer_order': []}, scale_pct=5.0)
        plot = view.layer_plots[0]
        self.assertEqual(tuple(round(v, 6) for v in plot.color_bar.levels()), tuple(round(v, 6) for v in drop_levels(3.3, 5.0)))
        view.set_scale(10.0)
        lo, hi = plot.color_bar.levels()
        self.assertAlmostEqual(lo, 3.3 * 0.9, places=6)
        self.assertAlmostEqual(hi, 3.3, places=6)
        self.assertIn("3.2900 V", plot.readout_text(1.0, 0.0))
        self.assertIn("no copper", plot.readout_text(5.0, 5.0))

    def test_3d_texture_transparent_outside_copper(self):
        from kibsim.ui.results_view import grid_to_rgba
        from kibsim.visualization.layer_grid import mesh_to_layer_grids
        r = self._rail_result()
        r.mesh.node_map[(3, 2, 0)] = 99  # widen the grid: cells in between have no copper
        r.results[99] = 3.3
        g = mesh_to_layer_grids(r.mesh, r.results)[0]
        rgba = grid_to_rgba(g, (3.2, 3.3))
        self.assertEqual(rgba.shape, g.values.shape + (4,))
        self.assertEqual(rgba.dtype.name, "uint8")
        self.assertEqual(rgba[0, 0, 3], 255)   # copper: opaque
        self.assertEqual(rgba[2, 1, 3], 0)     # no copper: transparent

    def test_board_outline_drawn_on_all_views(self):
        import numpy as np
        from kibsim.ui.results_view import RailResultsWidget
        outline = [np.array([(-5, -5), (20, -5), (20, 10), (-5, 10), (-5, -5)], float)]
        stackup = {'copper': {0: {'name': 'F.Cu'}, 2: {'name': 'B.Cu'}}, 'layer_order': [0, 2]}
        view = RailResultsWidget(self._rail_result(), stackup, scale_pct=5.0, board_outline=outline)
        for plot in view.layer_plots:
            self.assertIsNotNone(plot.outline_item)
            x, y = plot.outline_item.getData()
            self.assertEqual(len(x), 6)  # 5 points + NaN separator
            # The view is framed on the whole board, not only the small copper area
            (x0, x1), (y0, y1) = plot.plot.getPlotItem().vb.viewRange()
            self.assertLessEqual(x0, -5)
            self.assertGreaterEqual(x1, 20)
        if view.view_3d.planes:  # 3D needs PyOpenGL
            self.assertEqual(len(view.view_3d.outline_items), 2)  # one per layer

    def test_3d_view_has_linked_color_legend(self):
        import numpy as np
        from kibsim.ui.results_view import RailResultsWidget
        view = RailResultsWidget(self._rail_result(), {}, scale_pct=5.0)
        v3d = view.view_3d
        if not v3d.planes:
            self.skipTest("3D view needs PyOpenGL")
        self.assertIsNotNone(v3d.color_bar)

        # Scale range % moves the 3D legend like the 2D ones
        view.set_scale(10.0)
        lo, hi = v3d.color_bar.levels()
        self.assertAlmostEqual(lo, 3.3 * 0.9, places=6)

        # Dragging the legend handles (levels change + signal) re-colours the planes
        item, _g = next(iter(v3d.planes.values()))
        before = np.array(item.data, copy=True)
        v3d.color_bar.setLevels(values=(3.29, 3.30))
        v3d.color_bar.sigLevelsChanged.emit(v3d.color_bar)
        self.assertFalse(np.array_equal(before, item.data))

    def test_no_outline_is_fine(self):
        from kibsim.ui.results_view import RailResultsWidget
        view = RailResultsWidget(self._rail_result(), {}, scale_pct=5.0, board_outline=[])
        self.assertIsNone(view.layer_plots[0].outline_item)

    def test_ground_rail_uses_its_actual_range(self):
        from kibsim.ui.results_view import drop_levels
        # GND: max 0 V, min -1.1 mV. "5 % of 0 V" is no range at all; use the data range.
        self.assertEqual(drop_levels(0.0, 5.0, v_min=-0.0011), (-0.0011, 0.0))
        # Normal rails keep the Scale range % behaviour
        lo, hi = drop_levels(24.0, 0.1, v_min=23.99)
        self.assertAlmostEqual(lo, 23.976, places=9)
        self.assertEqual(hi, 24.0)

    def test_zero_drop_rail_does_not_break_levels(self):
        from kibsim.ui.results_view import drop_levels
        lo, hi = drop_levels(3.3, 0.0)
        self.assertLess(lo, hi)

    def test_drop_colours_blue_least_to_red_most(self):
        from kibsim.ui.results_view import DROP_COLORS, drop_colormap
        def ends(cmap):
            rgba = cmap.map([0.0, 1.0], mode="byte")
            return tuple(rgba[0][:3]), tuple(rgba[1][:3])
        blue, green, yellow, red = DROP_COLORS
        # Supply rail: the lowest voltage is the most drop -> red; the highest -> blue
        self.assertEqual(ends(drop_colormap()), (red, blue))
        # Return net: 0 V reference -> blue; the highest rise -> red
        self.assertEqual(ends(drop_colormap(return_net=True)), (blue, red))
        mid = drop_colormap().map([1 / 3, 2 / 3], mode="byte")
        self.assertEqual((tuple(mid[0][:3]), tuple(mid[1][:3])), (yellow, green))

    def _flat_rail(self, volts, role="supply"):
        """A rail with no drop at all: every node at `volts`."""
        from kibsim.simulation.mesh import Mesh
        from kibsim.simulation.system import RailResult
        m = Mesh()
        m.grid_origin, m.grid_step = (0.0, 0.0), 1.0
        res = {}
        for nid, (xi, yi) in enumerate((i, j) for i in range(4) for j in range(3)):
            m.nodes.append(nid)
            m.node_map[(xi, yi, 0)] = nid
            m.node_coords[nid] = (float(xi), float(yi), 0)
            res[nid] = volts
        return RailResult("R", m, res, volts, volts, role=role)

    def test_rail_without_drop_is_blue(self):
        """Regression: a flat rail came out red (32-bit rounding past a 1 uV wide scale)."""
        import numpy as np
        from kibsim.ui.results_view import (DROP_COLORS, RailResultsWidget, drop_colormap, flat_levels,
                                             grid_to_rgba, scale_levels)
        from kibsim.visualization.layer_grid import mesh_to_layer_grids
        blue = np.array(DROP_COLORS[0], dtype=np.uint8)
        # 32.1 V came out fully red with the old 1 uV scale, 1.3 V off-blue
        cases = [(v, "supply", auto) for v in (0.0, 1.3, 3.3, 5.0, 24.1, 32.1) for auto in (False, True)]
        cases += [(v, "return", auto) for v in (0.0, 0.0123) for auto in (False, True)]
        for volts, role, auto in cases:
            r = self._flat_rail(volts, role)
            levels = scale_levels(r, 5.0, auto)
            g = mesh_to_layer_grids(r.mesh, r.results)[0]
            rgba = grid_to_rgba(g, levels, drop_colormap(return_net=role == "return"))
            copper = ~np.isnan(g.values)
            self.assertTrue(np.all(rgba[copper][:, :3] == blue), (volts, role, auto, levels))
            # The 2D map uses the same scale
            view = RailResultsWidget(r, {}, scale_pct=5.0, auto=auto)
            got = tuple(round(v, 9) for v in view.layer_plots[0].color_bar.levels())
            want = tuple(round(v, 9) for v in flat_levels(volts, return_net=role == "return"))
            self.assertEqual(got, want, (volts, role, auto))

    def _ramp_rail(self, v_top, span, role="supply"):
        """Voltages from v_top down to v_top - span (supply), or 0 up to span (return net)."""
        r = self._flat_rail(v_top, role)
        n = len(r.mesh.nodes)
        for nid in r.mesh.nodes:
            f = nid / (n - 1)
            r.results[nid] = span * f if role == "return" else v_top - span * f
        r.v_min, r.v_max = min(r.results.values()), max(r.results.values())
        return r

    def test_auto_below_display_resolution_is_blue(self):
        """Regression: Auto spread blue..red over a few uV (rails reading 5.0000 V came out red)."""
        import numpy as np
        from kibsim.ui.results_view import AUTO_MIN_SPAN_V, DROP_COLORS, drop_colormap, grid_to_rgba, scale_levels
        from kibsim.visualization.layer_grid import mesh_to_layer_grids
        blue = np.array(DROP_COLORS[0], np.uint8)
        for role, v in (("supply", 5.0), ("supply", 32.1), ("return", 0.0)):
            for span in (3e-6, 5e-5, 0.9 * AUTO_MIN_SPAN_V):
                r = self._ramp_rail(v, span, role)
                g = mesh_to_layer_grids(r.mesh, r.results)[0]
                rgba = grid_to_rgba(g, scale_levels(r, 5.0, auto=True), drop_colormap(return_net=role == "return"))
                self.assertTrue(np.all(rgba[~np.isnan(g.values)][:, :3] == blue), (role, v, span))
            # From the display resolution up, Auto uses the full colour range again
            r = self._ramp_rail(v, 2 * AUTO_MIN_SPAN_V, role)
            self.assertEqual(scale_levels(r, 5.0, auto=True), (r.v_min, r.v_max))

    def test_flat_rail_blue_at_any_voltage(self):
        """Sweep 0.5-60 V and -60..-0.5 V in 0.1 V steps, values rounded to 32 bit like the maps."""
        import numpy as np
        from kibsim.ui.results_view import DROP_COLORS, drop_colormap, flat_levels
        for return_net in (False, True):
            cmap = drop_colormap(return_net=return_net)
            for v in np.round(np.concatenate([np.arange(0.5, 60, 0.1), -np.arange(0.5, 60, 0.1)]), 1):
                lo, hi = flat_levels(float(v), return_net=return_net)
                x = float(np.float32(v))
                n = min(max((x - lo) / (hi - lo), 0.0), 1.0)
                rgb = tuple(int(c) for c in cmap.map([n], mode="byte")[0][:3])
                self.assertEqual(rgb, DROP_COLORS[0], (float(v), return_net))

    def test_zero_percent_scale_is_blue(self):
        import numpy as np
        from kibsim.ui.results_view import DROP_COLORS, drop_levels, grid_to_rgba
        from kibsim.visualization.layer_grid import mesh_to_layer_grids
        r = self._flat_rail(3.3)
        g = mesh_to_layer_grids(r.mesh, r.results)[0]
        rgba = grid_to_rgba(g, drop_levels(3.3, 0.0))
        self.assertTrue(np.all(rgba[~np.isnan(g.values)][:, :3] == np.array(DROP_COLORS[0], np.uint8)))

    def test_auto_scale_uses_the_simulated_range(self):
        from kibsim.ui.results_view import RailResultsWidget, scale_levels
        r = self._rail_result()                                     # 3.27 .. 3.30 V
        self.assertEqual(scale_levels(r, 5.0, auto=True), (r.v_min, r.v_max))
        view = RailResultsWidget(r, {}, scale_pct=5.0, auto=True)
        lo, hi = view.layer_plots[0].color_bar.levels()
        self.assertAlmostEqual(lo, r.v_min, places=9)
        self.assertAlmostEqual(hi, r.v_max, places=9)
        view.set_scale(5.0, auto=False)                             # back to 5 % below the max
        lo, _hi = view.layer_plots[0].color_bar.levels()
        self.assertAlmostEqual(lo, 3.3 * 0.95, places=6)

    def test_return_net_scale_is_its_full_range(self):
        from kibsim.ui.results_view import scale_levels
        r = self._rail_result()
        r.role, r.v_min, r.v_max = "return", 0.0, 0.012
        self.assertEqual(scale_levels(r, 5.0, auto=False), (0.0, 0.012))


def _two_rail_result():
    """SystemResult with rails +5V and +3V3 on F.Cu/B.Cu, plus a board outline."""
    import numpy as np
    from kibsim.simulation.mesh import Mesh
    from kibsim.simulation.system import RailResult, SystemResult
    result = SystemResult(stackup={'copper': {0: {'name': 'F.Cu'}, 2: {'name': 'B.Cu'}}, 'layer_order': [0, 2]})
    for name, v in (("+5V", 5.0), ("+3V3", 3.3)):
        m = Mesh()
        m.grid_origin, m.grid_step = (10.0, 10.0), 1.0
        res = {}
        for nid, (xi, yi, lid) in enumerate([(0, 0, 0), (5, 3, 0), (0, 0, 2), (5, 3, 2)]):
            m.nodes.append(nid)
            m.node_map[(xi, yi, lid)] = nid
            m.node_coords[nid] = (10.0 + xi, 10.0 + yi, lid)
            res[nid] = v - 0.01 * nid
        result.rails[name] = RailResult(name, m, res, min(res.values()), max(res.values()))
    result.board_outline = [np.array([(0, 0), (40, 0), (40, 25), (0, 25), (0, 0)], float)]
    return result


class TestScaleSettings(unittest.TestCase):
    def test_scale_settings_saved_and_restored_with_the_config(self):
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from kibsim.core.config_manager import load_sections
        from kibsim.ui.main_window import MainWindow
        with tempfile.TemporaryDirectory() as d:
            project = SimpleNamespace(path=d, name="myboard")
            win = MainWindow(board_adapter=None, project=project)
            try:
                panel = win.power_tree
                panel.rails = [PowerRail("+5V", 5.0)]
                win.spin_scale_pct.setValue(12.5)
                win.chk_scale_auto.setChecked(True)
                self.assertFalse(win.spin_scale_pct.isEnabled())       # Auto: the % does not apply
                from unittest import mock
                with mock.patch("kibsim.ui.power_tree_panel.QMessageBox"):
                    panel.on_save_config()
                self.assertEqual(load_sections(str(Path(d) / "myboard.kibsim.json")),
                                 {"dc": {"scale_range_pct": 12.5, "scale_auto": True, "electrothermal": False}})
                # Change them, then load the config again: restored
                win.spin_scale_pct.setValue(5.0)
                win.chk_scale_auto.setChecked(False)
                with mock.patch("kibsim.ui.power_tree_panel.QMessageBox"):
                    panel.on_load_config()
                self.assertEqual(win.spin_scale_pct.value(), 12.5)
                self.assertTrue(win.chk_scale_auto.isChecked())
            finally:
                win.close()

    def test_old_config_keeps_the_defaults(self):
        from kibsim.ui.main_window import DEFAULT_SCALE_PCT, MainWindow
        win = MainWindow(board_adapter=None, project=None)
        try:
            win.apply_settings({})                                     # no "dc" section
            self.assertEqual(win.spin_scale_pct.value(), DEFAULT_SCALE_PCT)
            self.assertFalse(win.chk_scale_auto.isChecked())
        finally:
            win.close()


class TestConfigFileName(unittest.TestCase):
    def test_kibsim_config_preferred_old_kipida_config_still_read(self):
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from kibsim.ui.power_tree_panel import PowerTreePanel
        with tempfile.TemporaryDirectory() as d:
            panel = PowerTreePanel(board=None, project=SimpleNamespace(path=d, name="myboard"),
                                   log_callback=lambda m: None)
            new, old = Path(d) / "myboard.kibsim.json", Path(d) / "myboard.kipida.json"
            self.assertEqual(panel._get_config_path(), new)            # saves go here
            self.assertIsNone(panel._existing_config_path())
            old.write_text("{}")
            self.assertEqual(panel._existing_config_path(), old)       # older Ki-PIDA config
            new.write_text("{}")
            self.assertEqual(panel._existing_config_path(), new)       # the new one wins


class TestLogColours(unittest.TestCase):
    def test_levels_from_wording(self):
        from kibsim.ui.main_window import log_level
        cases = {
            "ERROR: No board object connected.": "error",
            "System Solve Error: singular matrix": "error",
            "Solver Exception: boom": "error",
            "CRITICAL: Failed to create MainWindow": "error",
            "Traceback (most recent call last):\n  File ...": "error",
            "  WARNING: Source J1 pads ['1'] found NO mesh nodes!": "warning",
            "  Warning: Island #2 (5 nodes) has no voltage source.": "warning",
            "Processing Rail: +5V (Sources: 1, Loads: 2)": None,
            "Building plots of the first rail...": None,
        }
        for msg, level in cases.items():
            self.assertEqual(log_level(msg), level, msg)

    def test_log_lines_coloured(self):
        from kibsim.ui.main_window import LOG_COLOURS, MainWindow
        win = MainWindow(board_adapter=None, project=None)
        try:
            win.log_ctrl.clear()
            for msg in ("plain line", "  WARNING: something odd", "ERROR: it broke", "plain again"):
                win._append_log(msg)
            doc = win.log_ctrl.document()
            self.assertEqual(win.log_ctrl.toPlainText(),
                             "plain line\n  WARNING: something odd\nERROR: it broke\nplain again")
            colour = lambda i: doc.findBlockByNumber(i).begin().fragment().charFormat().foreground().color().name()
            self.assertEqual(colour(1), LOG_COLOURS["warning"])
            self.assertEqual(colour(2), LOG_COLOURS["error"])
            self.assertNotIn(colour(0), LOG_COLOURS.values())
            self.assertNotIn(colour(3), LOG_COLOURS.values())
        finally:
            win.close()


class TestShortcuts(unittest.TestCase):
    def setUp(self):
        from PySide6.QtTest import QTest
        from kibsim.ui.main_window import MainWindow
        self.QTest = QTest
        self.win = MainWindow(board_adapter=None, project=None)
        self.win.system_result = _two_rail_result()
        self.win._update_results_ui()  # switches to the Results tab
        self.win.show()
        self.win.activateWindow()
        QTest.qWaitForWindowExposed(self.win)

    def tearDown(self):
        self.win.close()

    def press(self, key):
        self.QTest.keyClick(self.win.results_tabs, key)
        app.processEvents()

    def rail_and_view(self):
        rail = self.win._current_rail_view()
        return self.win.results_tabs.currentIndex(), rail.tabText(rail.currentIndex())

    def test_tabs_numbered(self):
        tabs = self.win.results_tabs
        self.assertEqual([tabs.tabText(i) for i in range(tabs.count())], ["1: +5V", "2: +3V3"])

    def test_arrows_step_views_and_numbers_pick_rail(self):
        self.assertEqual(self.rail_and_view(), (0, "3D View"))
        self.press(Qt.Key.Key_Left)                    # already the first view: ignored
        self.assertEqual(self.rail_and_view(), (0, "3D View"))
        self.press(Qt.Key.Key_Right)
        self.assertEqual(self.rail_and_view(), (0, "F.Cu"))
        self.press(Qt.Key.Key_2)                       # same view kept on the new rail
        self.assertEqual(self.rail_and_view(), (1, "F.Cu"))
        self.press(Qt.Key.Key_Right)
        self.assertEqual(self.rail_and_view(), (1, "B.Cu"))
        self.press(Qt.Key.Key_Right)                   # last view: ignored, no wrap-around
        self.assertEqual(self.rail_and_view(), (1, "B.Cu"))
        self.press(Qt.Key.Key_Left)
        self.assertEqual(self.rail_and_view(), (1, "F.Cu"))
        self.press(Qt.Key.Key_9)                       # no rail 9: nothing happens
        self.assertEqual(self.rail_and_view(), (1, "F.Cu"))

    def test_fit_2d_shows_whole_board(self):
        self.press(Qt.Key.Key_Right)                   # F.Cu map
        vb = self.win._current_rail_view().currentWidget().plot.getPlotItem().vb
        vb.setRange(xRange=(18, 19), yRange=(11, 12), padding=0)   # zoomed far in
        self.press(Qt.Key.Key_C)
        (x0, x1), (y0, y1) = vb.viewRange()
        # Whole 40 x 25 mm board visible ...
        self.assertTrue(x0 <= 0 and x1 >= 40 and y0 <= 0 and y1 >= 25, vb.viewRange())
        # ... and as large as possible: with the aspect ratio locked, the limiting
        # axis is tight (only the 2 % padding on each side)
        tight_x = (x1 - x0) <= 40 * 1.05
        tight_y = (y1 - y0) <= 25 * 1.05
        self.assertTrue(tight_x or tight_y, vb.viewRange())

    def test_full_screen_toggle_and_escape(self):
        self.press(Qt.Key.Key_F)
        self.assertTrue(self.win.isFullScreen())
        self.press(Qt.Key.Key_F)
        self.assertFalse(self.win.isFullScreen())
        self.press(Qt.Key.Key_F)
        self.press(Qt.Key.Key_Escape)
        self.assertFalse(self.win.isFullScreen())

    def test_rail_plots_built_when_tab_opened(self):
        tabs = self.win.results_tabs
        built = lambda: [tabs.widget(i).view is not None for i in range(tabs.count())]
        self.assertEqual(built(), [True, False])        # only the rail on show
        self.assertEqual(len(self.win.rail_views), 1)
        # A drop-% change before the second rail is opened is used when it is built
        self.win.spin_scale_pct.setValue(12.0)
        self.press(Qt.Key.Key_2)
        self.assertEqual(built(), [True, True])
        from kibsim.ui.results_view import drop_levels
        r = self.win.system_result.rails["+3V3"]
        plot = self.win._current_rail_view().layer_plots[0]
        self.assertEqual(tuple(round(v, 6) for v in plot.color_bar.levels()),
                         tuple(round(v, 6) for v in drop_levels(r.v_max, 12.0, r.v_min)))
        first = self.win.rail_views[0]
        self.press(Qt.Key.Key_1)                        # built once, then reused
        self.assertIs(self.win._current_rail_view(), first)

    def test_tab_steps_rails_keeping_view(self):
        self.press(Qt.Key.Key_Right)
        self.assertEqual(self.rail_and_view(), (0, "F.Cu"))
        self.press(Qt.Key.Key_Tab)
        self.assertEqual(self.rail_and_view(), (1, "F.Cu"))
        self.press(Qt.Key.Key_Tab)                     # last rail: ignored, no wrap-around
        self.assertEqual(self.rail_and_view(), (1, "F.Cu"))
        self.QTest.keyClick(self.win.results_tabs, Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier)
        app.processEvents()
        self.assertEqual(self.rail_and_view(), (0, "F.Cu"))

    def test_results_keys_inactive_outside_results_tab(self):
        self.win.tabs.setCurrentIndex(self.win.TAB_CONFIG)
        app.processEvents()
        self.press(Qt.Key.Key_2)
        self.press(Qt.Key.Key_Tab)
        self.assertEqual(self.win.results_tabs.currentIndex(), 0)

    def test_full_screen_works_on_every_tab(self):
        for tab in (self.win.TAB_CONFIG, self.win.TAB_RESULTS, self.win.TAB_LOG):
            self.win.tabs.setCurrentIndex(tab)
            app.processEvents()
            self.press(Qt.Key.Key_F)
            self.assertTrue(self.win.isFullScreen(), tab)
            self.press(Qt.Key.Key_F)
            self.assertFalse(self.win.isFullScreen(), tab)

    def test_f_typed_in_a_text_field_stays_text(self):
        from kibsim.core.models import PowerRail
        self.win.tabs.setCurrentIndex(self.win.TAB_CONFIG)
        self.win.power_tree.rails = [PowerRail("+5V", 5.0)]
        self.win.power_tree._populate_rail_list(0)
        field = self.win.power_tree.txt_voltage
        field.setFocus()
        self.QTest.keyClicks(field, "f")
        app.processEvents()
        self.assertFalse(self.win.isFullScreen())
        self.assertTrue(field.text().endswith("f"))


class TestFit3D(unittest.TestCase):
    def test_board_fills_view_and_stays_inside(self):
        from PySide6.QtGui import QVector4D
        from kibsim.ui.results_view import RailResultsWidget
        result = _two_rail_result()
        view = RailResultsWidget(result.rails["+5V"], result.stackup, 5.0, board_outline=result.board_outline)
        v3d = view.view_3d
        if v3d.color_bar is None:
            self.skipTest("3D view needs PyOpenGL")
        view.resize(800, 500)
        view.show()
        app.processEvents()
        v3d.view.setCameraPosition(distance=1e4)       # far away: board tiny
        v3d.fit_view()
        w, h = v3d.view.width(), v3d.view.height()
        mvp = v3d.view.projectionMatrix((0, 0, w, h), (0, 0, w, h)) * v3d.view.viewMatrix()
        (x0, x1), (y0, y1), (z0, z1) = v3d._bbox
        ndc = []
        for x in (x0, x1):
            for y in (y0, y1):
                for z in (z0, z1):
                    p = mvp.map(QVector4D(x, y, z, 1.0))
                    ndc.append(max(abs(p.x() / p.w()), abs(p.y() / p.w())))
        self.assertLessEqual(max(ndc), 1.0)            # everything visible
        self.assertGreater(max(ndc), 0.9)              # and as large as possible
        view.close()


def _layered_result():
    """F.Cu (id 0) copper only at cell (0,0); B.Cu (id 2) at (0,0) and (1,0). 1 mm grid."""
    from kibsim.simulation.mesh import Mesh
    from kibsim.simulation.system import RailResult
    m = Mesh()
    m.grid_origin, m.grid_step = (0.0, 0.0), 1.0
    volts = {(0, 0, 0): 3.30, (0, 0, 2): 3.28, (1, 0, 2): 3.25}
    res = {}
    for nid, ((xi, yi, lid), v) in enumerate(volts.items()):
        m.nodes.append(nid)
        m.node_map[(xi, yi, lid)] = nid
        m.node_coords[nid] = (float(xi), float(yi), lid)
        res[nid] = v
    return RailResult("+3V3", m, res, min(res.values()), max(res.values()))


STACKUP_2L = {'copper': {0: {'name': 'F.Cu'}, 2: {'name': 'B.Cu'}}, 'layer_order': [0, 2]}


class TestCursorReadout(unittest.TestCase):
    def test_2d_label_follows_cursor_over_copper_only(self):
        from PySide6.QtCore import QPointF
        from kibsim.ui.results_view import RailResultsWidget
        view = RailResultsWidget(_layered_result(), STACKUP_2L, 5.0)
        view.resize(700, 500)
        view.show()
        view.setCurrentIndex(2)  # B.Cu map
        app.processEvents()
        plot = view.layer_plots[1]
        vb = plot.plot.getPlotItem().vb
        plot._on_mouse_moved(vb.mapViewToScene(QPointF(1.0, 0.0)))
        self.assertTrue(plot.cursor_label.isVisible())
        self.assertEqual(plot.cursor_label.textItem.toPlainText(), "3.2500 V")
        pos = plot.cursor_label.pos()
        self.assertAlmostEqual(pos.x(), 1.0, places=9)
        self.assertAlmostEqual(pos.y(), 0.0, places=9)
        plot._on_mouse_moved(vb.mapViewToScene(QPointF(1.0, 5.0)))  # no copper there
        self.assertFalse(plot.cursor_label.isVisible())
        view.close()

    def test_3d_pick_returns_visible_layer(self):
        from PySide6.QtGui import QVector4D
        from kibsim.ui.results_view import RailResultsWidget
        view = RailResultsWidget(_layered_result(), STACKUP_2L, 5.0)
        v3d = view.view_3d
        if v3d.color_bar is None:
            self.skipTest("3D view needs PyOpenGL")
        view.resize(700, 500)
        view.show()
        app.processEvents()
        v3d.view.setCameraPosition(elevation=90, azimuth=-90)  # looking straight down
        v3d.fit_view()

        def to_pixel(x_mm, y_mm, lid):
            w, h = v3d.view.width(), v3d.view.height()
            mvp = v3d.view.projectionMatrix((0, 0, w, h), (0, 0, w, h)) * v3d.view.viewMatrix()
            p = mvp.map(QVector4D(x_mm, -y_mm, v3d._layer_z[lid], 1.0))
            return (p.x() / p.w() + 1) * w / 2, (1 - p.y() / p.w()) * h / 2

        # Cell (0,0): both layers have copper -> the top one (F.Cu) is what you see
        lid, v, x, y = v3d.pick(*to_pixel(0.0, 0.0, 0))
        self.assertEqual((lid, round(v, 4)), (0, 3.30))
        self.assertAlmostEqual(x, 0.0, delta=0.5)
        # Cell (1,0): F.Cu has no copper there -> the ray reaches B.Cu
        lid, v, _x, _y = v3d.pick(*to_pixel(1.0, 0.0, 2))
        self.assertEqual((lid, round(v, 4)), (2, 3.25))
        # Off the board: nothing
        self.assertIsNone(v3d.pick(*to_pixel(30.0, 30.0, 0)))
        view.close()


class TestEstimateLabel(unittest.TestCase):
    def test_label_before_and_after_calibration(self):
        from kibsim.simulation.estimate import Calibration
        from kibsim.ui.main_window import MainWindow
        win = MainWindow(board_adapter=None, project=None)
        try:
            self.assertIn("run once to calibrate", win.lbl_estimate.text())
            win.calibration = Calibration(grid_mm=0.1, rails={"A": (200_000, {"geometry": 0.2, "mesh": 0.4,
                                                                               "setup": 0.2, "solve": 1.0})},
                                          plots_s=1.0, overhead_s=2.0, wall_s=4.8)
            win.spin_grid_size.setValue(0.1)
            win._update_estimate()
            self.assertEqual(win.lbl_estimate.text(), "Estimated: ~5 s")
            # 16x the nodes: 2.0 overhead + 11.5 plots + 0.4 fixed + 4.9 mesh + 14.2 solve = 33.0 s
            win.spin_grid_size.setValue(0.025)   # label follows the spin box
            self.assertEqual(win.lbl_estimate.text(), "Estimated: ~35 s")
        finally:
            win.close()


class TestMainWindow(unittest.TestCase):
    def test_build_and_show_rails(self):
        from kibsim.ui.main_window import MainWindow
        win = MainWindow(board_adapter=None, project=None)
        try:
            self.assertTrue(win.windowTitle().startswith("KiBSim v"), win.windowTitle())
            rail = PowerRail("+5V", 5.0)
            rail.add_load(UnifiedLoad(ComponentRef("U2"), 1.5, ["1"]))
            panel = win.power_tree
            panel.rails = [rail, PowerRail("+3V3", 3.3)]
            panel._populate_rail_list(0)
            self.assertIs(panel.active_rail, rail)
            self.assertTrue(panel.detail_panel.isEnabled())
            self.assertEqual(panel.comp_list.topLevelItemCount(), 1)
            self.assertEqual(panel.comp_list.topLevelItem(0).text(2), "1.5 A")

            panel.on_voltage_change("4.8")
            self.assertEqual(rail.nominal_voltage, 4.8)

            win.log("hello from test")
            app.processEvents()
            self.assertIn("hello from test", win.log_ctrl.toPlainText())
        finally:
            win.close()


if __name__ == "__main__":
    unittest.main()


class TestSaveShortcut(unittest.TestCase):
    """Ctrl+S saves the config file from the simulation windows (no success popup)."""

    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def _project(self):
        from types import SimpleNamespace
        return SimpleNamespace(path=self.tmp.name, name="b")

    def test_dc_and_thermal_windows(self):
        from unittest import mock
        import os
        from PySide6.QtGui import QKeySequence
        from kibsim.core.config_manager import load_sections
        from kibsim.core.models import PowerRail
        from kibsim.ui.main_window import MainWindow
        from kibsim.ui.thermal_window import ThermalWindow
        for cls, section in ((MainWindow, "dc"), (ThermalWindow, "thermal")):
            win = cls(None, project=self._project())
            try:
                self.assertEqual(win.sc_save.key(), QKeySequence(QKeySequence.StandardKey.Save))
                win.power_tree.rails = [PowerRail("5V", 5.0)]
                with mock.patch("kibsim.ui.power_tree_panel.QMessageBox") as box:
                    win.sc_save.activated.emit()
                    box.information.assert_not_called()          # quiet: no popup
                path = os.path.join(self.tmp.name, "b.kibsim.json")
                self.assertIn(section, load_sections(path))
                self.assertIn("saved", win.statusBar().currentMessage())
            finally:
                win.close()

    def test_impedance_window(self):
        import os
        from kibsim.core.config_manager import load_sections
        from kibsim.ui.impedance_window import ImpedanceWindow
        win = ImpedanceWindow(None, project=self._project())
        try:
            win.spin_tol.setValue(7.0)
            win.sc_save.activated.emit()
            self.assertEqual(load_sections(os.path.join(self.tmp.name, "b.kibsim.json"))["impedance"]["tolerance_pct"], 7.0)
            self.assertIn("saved", win.statusBar().currentMessage())
        finally:
            win.close()


class TestSaveStateIndicator(unittest.TestCase):
    """Bottom bar: 'Unsaved changes' (red) until the config file matches, then 'Saved' (green)."""

    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def _project(self):
        from types import SimpleNamespace
        return SimpleNamespace(path=self.tmp.name, name="b")

    def test_dc_window(self):
        from unittest import mock
        from kibsim.core.models import PowerRail
        from kibsim.ui.main_window import MainWindow
        win = MainWindow(None, project=self._project())
        try:
            win.power_tree.rails = [PowerRail("5V", 5.0)]
            win.lbl_saved.refresh()
            self.assertEqual(win.lbl_saved.text(), "Unsaved changes")      # no file yet
            self.assertIn("#d32f2f", win.lbl_saved.styleSheet())
            with mock.patch("kibsim.ui.power_tree_panel.QMessageBox"):
                win.sc_save.activated.emit()
            self.assertEqual(win.lbl_saved.text(), "Saved")
            self.assertIn("#2e7d32", win.lbl_saved.styleSheet())
            win.spin_scale_pct.setValue(12.0)                               # a setting
            win.lbl_saved.refresh()
            self.assertEqual(win.lbl_saved.text(), "Unsaved changes")
            win.spin_scale_pct.setValue(5.0)                                # back to the saved value
            win.lbl_saved.refresh()
            self.assertEqual(win.lbl_saved.text(), "Saved")
            win.power_tree.rails[0].nominal_voltage = 3.3                   # the power tree
            win.lbl_saved.refresh()
            self.assertEqual(win.lbl_saved.text(), "Unsaved changes")
        finally:
            win.close()

    def test_thermal_window_component_table(self):
        from unittest import mock
        from kibsim.thermal.model import ComponentThermal
        from kibsim.ui.thermal_window import ThermalWindow
        win = ThermalWindow(None, project=self._project())
        try:
            with mock.patch("kibsim.ui.power_tree_panel.QMessageBox"):
                win.sc_save.activated.emit()
            self.assertEqual(win.lbl_saved.text(), "Saved")
            win.add_component_row(ComponentThermal("Q1", power_w=0.5))
            win.lbl_saved.refresh()
            self.assertEqual(win.lbl_saved.text(), "Unsaved changes")
        finally:
            win.close()

    def test_impedance_window(self):
        from kibsim.ui.impedance_window import ImpedanceWindow
        win = ImpedanceWindow(None, project=self._project())
        try:
            win.lbl_saved.refresh()
            self.assertEqual(win.lbl_saved.text(), "Unsaved changes")
            win.sc_save.activated.emit()
            self.assertEqual(win.lbl_saved.text(), "Saved")
            win.spin_tol.setValue(3.0)
            win.lbl_saved.refresh()
            self.assertEqual(win.lbl_saved.text(), "Unsaved changes")
        finally:
            win.close()

    def test_no_project_shows_nothing(self):
        from kibsim.ui.main_window import MainWindow
        win = MainWindow(None, project=None)
        try:
            win.lbl_saved.refresh()
            self.assertIsNone(win.lbl_saved.state)
            self.assertTrue(win.lbl_saved.isHidden())
        finally:
            win.close()
