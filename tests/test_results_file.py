"""Saved simulation results: the file format, the safe loader, the settings comparison, and the
windows' Save / Load Results and the automatic last-run file."""
import json
import os
import pickle
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
from PySide6.QtWidgets import QApplication, QMessageBox
from shapely.geometry import box

from kibsim.core import results_file as rf
from kibsim.core.models import ComponentRef, PowerRail, UnifiedLoad, UnifiedSource
from kibsim.simulation.system import SystemResult
from kibsim.thermal.coupled import ThermalSystemResult
from kibsim.thermal.model import ComponentResult

app = QApplication.instance() or QApplication([])
F = 3


def thermal_result(t_max=55.0):
    temps = np.full((21, 11), 30.0, dtype=np.float32)
    temps[10, 5] = t_max
    stackup = {"copper": {F: {"name": "F.Cu"}}, "stack": [{"type": "copper", "layer": F}], "layer_order": [F]}
    return ThermalSystemResult(dc=SystemResult(stackup=stackup, board_outline=[np.array([[0, 0], [20, 0], [20, 10]])]),
                               temperature={F: temps}, grid=(0.0, 0.0, 1.0), ambient_c=25.0,
                               components=[ComponentResult("U3", 1.0, "manual", 70.0, 50.0, 1.0, tj_max=60.0)],
                               history=[t_max], t_max=t_max, t_max_at=(F, 10.0, 5.0), elapsed_s=3.5,
                               heatsinks=[{"ref": "HS1", "layer": F, "t": 40.0, "removed_w": 1.0,
                                           "rings": [np.array([[0, 0], [5, 0], [5, 5], [0, 5], [0, 0]], float)]}])


def rails(current=1.0):
    r = PowerRail("+5V", 5.0, return_net_name="GND")
    r.sources.append(UnifiedSource(ComponentRef("J1"), pad_names=["1"]))
    r.loads.append(UnifiedLoad(ComponentRef("U1"), total_current=current, pad_names=["2"]))
    return [r]


class _Evil:
    def __reduce__(self):
        return (os.getcwd, ())


def write_raw(path, meta, payload_bytes):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(rf.META_NAME, json.dumps(meta))
        z.writestr(rf.RESULT_NAME, payload_bytes)


class TestResultsFile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_round_trip_keeps_arrays_and_geometry(self):
        res = thermal_result()
        meta = rf.make_meta("thermal", {"rails": []}, board="b.kicad_pcb", board_sha256="abc")
        path = rf.save_results(self.dir / "r.kibsimres", "thermal", res, meta)
        saved = rf.load_results(path, expected_kind="thermal")
        self.assertEqual(saved.kind, "thermal")
        self.assertEqual(saved.meta["board_sha256"], "abc")
        self.assertIn("saved_at", saved.meta)
        np.testing.assert_array_equal(saved.result.temperature[F], res.temperature[F])
        self.assertEqual(saved.result.temperature[F].dtype, np.float32)
        self.assertEqual(saved.result.components[0].ref, "U3")
        self.assertEqual(saved.result.heatsinks[0]["rings"][0].shape, (5, 2))
        # shapely geometry (the impedance layout's zones) too
        rf.save_results(self.dir / "g.kibsimres", "impedance", {"zones": [box(0, 0, 5, 5)]}, rf.make_meta("impedance"))
        self.assertTrue(rf.load_results(self.dir / "g.kibsimres").result["zones"][0].equals(box(0, 0, 5, 5)))
        self.assertEqual(rf.read_meta(path)["simulation"], "Electro-thermal")    # readable without unpickling

    def test_real_dc_result(self):
        """A real simulator run (fake board), slimmed as the window gets it: every class it holds loads."""
        from kibsim.simulation.process import slim_result
        from tests.test_series_element import run, switch_board
        res = slim_result(run(*switch_board()))
        path = rf.save_results(self.dir / "dc.kibsimres", "dc", res, rf.make_meta("dc"))
        back = rf.load_results(path).result
        self.assertEqual(set(back.rails), {"VIN", "GND", "DRAIN"})
        self.assertEqual(back.series_reports[0].ref_des, "Q1")
        self.assertAlmostEqual(back.load_reports[0].v_load, res.load_reports[0].v_load)
        np.testing.assert_array_equal(back.rails["VIN"].mesh.node_volts, res.rails["VIN"].mesh.node_volts)

    def test_wrong_kind_and_newer_format_refused(self):
        path = rf.save_results(self.dir / "r.kibsimres", "dc", SystemResult(stackup={}), rf.make_meta("dc"))
        with self.assertRaisesRegex(rf.ResultsFileError, "DC Drop window"):
            rf.load_results(path, expected_kind="thermal")
        write_raw(self.dir / "new.kibsimres", {"kind": "dc", "format": rf.FORMAT_VERSION + 1}, b"")
        with self.assertRaisesRegex(rf.ResultsFileError, "newer KiBSim"):
            rf.load_results(self.dir / "new.kibsimres")
        (self.dir / "junk.kibsimres").write_bytes(b"not a zip")
        with self.assertRaisesRegex(rf.ResultsFileError, "not a KiBSim results file"):
            rf.load_results(self.dir / "junk.kibsimres")

    def test_foreign_code_refused(self):
        meta = {"kind": "dc", "format": 1}
        write_raw(self.dir / "evil.kibsimres", meta, pickle.dumps(_Evil(), protocol=4))
        with mock.patch("os.getcwd") as called:
            with self.assertRaisesRegex(rf.ResultsFileError, "refused to load"):
                rf.load_results(self.dir / "evil.kibsimres")
            called.assert_not_called()
        # a name a KiBSim module merely imports (here: the os module) is not a KiBSim class either
        payload = b"\x80\x04\x95\x00\x00\x00\x00\x00\x00\x00\x00\x8c\x18kibsim.core.results_file\x94\x8c\x02os\x94\x93\x94."
        write_raw(self.dir / "evil2.kibsimres", meta, payload)
        with self.assertRaisesRegex(rf.ResultsFileError, "refused to load"):
            rf.load_results(self.dir / "evil2.kibsimres")

    def test_overwrite_replaces_whole_file(self):
        path = self.dir / "last_thermal.kibsimres"
        rf.save_results(path, "thermal", thermal_result(50.0), rf.make_meta("thermal"))
        rf.save_results(path, "thermal", thermal_result(80.0), rf.make_meta("thermal"))
        self.assertEqual(rf.load_results(path).result.t_max, 80.0)
        self.assertEqual([p.name for p in self.dir.iterdir()], ["last_thermal.kibsimres"])   # no temp files left

    def test_board_fingerprint(self):
        pcb = self.dir / "b.kicad_pcb"
        pcb.write_text("(kicad_pcb 1)")
        a = rf.board_fingerprint(pcb)
        pcb.write_text("(kicad_pcb 2)")
        self.assertNotEqual(a, rf.board_fingerprint(pcb))
        self.assertIsNone(rf.board_fingerprint(self.dir / "missing.kicad_pcb"))
        self.assertIsNone(rf.board_fingerprint(None))

    def test_settings_differences(self):
        saved = {"rails": [{"net_name": "+5V", "loads": [{"ref_des": "U1", "total_current": 1.0}]}],
                 "thermal": {"components": [{"ref": "HS1", "theta_sa": 5.0}, {"ref": "Q1", "theta_jb": 2.2}]},
                 "view": {"silkscreen": True}}
        current = {"rails": [{"net_name": "+5V", "loads": [{"ref_des": "U1", "total_current": 2.0}]}],
                   "thermal": {"components": [{"ref": "Q1", "theta_jb": 2.2}, {"ref": "HS1", "theta_sa": 1.5}]},
                   "view": {"silkscreen": False}}
        self.assertEqual(rf.settings_differences(saved, current),
                         ["rails[+5V].loads[U1].total_current: run 1.0, now 2.0",
                          "thermal.components[HS1].theta_sa: run 5.0, now 1.5"])     # order and view don't count
        self.assertEqual(rf.settings_differences(saved, saved), [])
        self.assertEqual(rf.settings_differences({"thermal": {}}, {}, ["thermal"]),
                         ["thermal: not in the current settings"])

    def test_paths(self):
        self.assertEqual(rf.last_results_path(self.dir, "dc"), self.dir / "kibsim-results" / "last_dc.kibsimres")
        self.assertIsNone(rf.last_results_path(None, "dc"))
        from datetime import datetime
        self.assertEqual(rf.default_save_name("board", "thermal", datetime(2026, 12, 6, 9, 5)),
                         "board_thermal_2026-12-06_0905.kibsimres")


class TestWindows(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.project = SimpleNamespace(path=self.tmp.name, name="board")
        self.windows = []

    def tearDown(self):
        for w in self.windows:
            w.close()
        self.tmp.cleanup()

    def window(self, cls):
        with mock.patch("kibsim.ui.power_tree_panel.PowerTreePanel.auto_scan"):
            w = cls(None, project=self.project)
        app.processEvents()
        self.windows.append(w)
        return w

    def finish_run(self, win, result):
        win.capture_run_inputs()
        win._run_clock.start()
        win._on_sim_succeeded(result)

    def test_dc_last_run_kept_overwritten_and_loaded(self):
        from kibsim.ui.main_window import MainWindow
        win = self.window(MainWindow)
        win.power_tree.rails = rails(1.0)
        self.assertFalse(win.btn_save_results.isEnabled())
        self.finish_run(win, SystemResult(stackup={}, elapsed_s=1.0, warnings=["first"]))
        last = self.dir / "kibsim-results" / "last_dc.kibsimres"
        self.assertTrue(last.exists())
        self.assertTrue(win.btn_save_results.isEnabled())
        self.finish_run(win, SystemResult(stackup={}, elapsed_s=2.0, warnings=["second"]))
        saved = rf.load_results(last)
        self.assertEqual(saved.result.warnings, ["second"])                 # the new run replaced it
        self.assertEqual(saved.settings["rails"][0]["net_name"], "+5V")
        self.assertEqual(list((self.dir / "kibsim-results").iterdir()), [last])   # nothing else autosaved

        # Explicit save: another file, kept
        kept = win.on_save_results(self.dir / "kibsim-results" / "keep")
        self.assertEqual(kept.name, "keep.kibsimres")

        # Load into a fresh window whose power tree differs: header, and the saved settings restored
        other = self.window(MainWindow)
        other.power_tree.rails = rails(3.0)
        with mock.patch.object(type(other), "confirm_loaded", return_value=True) as ask:
            self.assertTrue(other.on_load_results(last))
        board_notes, diffs = ask.call_args[0]
        self.assertEqual(diffs, ["rails[+5V].loads[U1].total_current: run 1.0, now 3.0"])
        self.assertEqual(board_notes, [])
        text = other.result_text.toPlainText()
        self.assertTrue(text.startswith("LOADED RESULTS (not simulated now): last_dc.kibsimres"))
        self.assertIn("second", text)
        self.assertEqual(other.power_tree.rails[0].loads[0].total_current, 1.0)
        self.assertEqual(other.loaded_from, last)
        self.assertIsNone(other.calibration)                  # a loaded result does not calibrate the estimate

    def test_same_settings_no_question(self):
        from kibsim.ui.main_window import MainWindow
        win = self.window(MainWindow)
        win.power_tree.rails = rails()
        self.finish_run(win, SystemResult(stackup={}))
        with mock.patch.object(type(win), "confirm_loaded") as ask:
            win.on_load_results(win.last_results_path())
        ask.assert_not_called()

    def test_board_changed_noted(self):
        from kibsim.ui.main_window import MainWindow
        pcb = self.dir / "board.kicad_pcb"
        pcb.write_text("(kicad_pcb 1)")
        win = self.window(MainWindow)
        win.board_identity = str(pcb)
        win.power_tree.rails = rails()
        self.finish_run(win, SystemResult(stackup={}))
        self.assertEqual(rf.read_meta(win.last_results_path())["board_sha256"], rf.board_fingerprint(pcb))
        pcb.write_text("(kicad_pcb 2)")
        with mock.patch.object(type(win), "confirm_loaded", return_value=False) as ask:
            win.on_load_results(win.last_results_path())
        self.assertIn("The board has changed", ask.call_args[0][0][0])
        self.assertIn("! The board has changed", win.result_text.toPlainText())
        win.board_identity = str(self.dir / "other.kicad_pcb")
        self.assertIn("another board", win.board_notes(rf.read_meta(win.last_results_path()))[0])

    def test_thermal_window(self):
        from kibsim.ui.main_window import MainWindow
        from kibsim.ui.thermal_window import ThermalWindow
        win = self.window(ThermalWindow)
        win.power_tree.rails = rails()
        self.finish_run(win, thermal_result(55.0))
        last = self.dir / "kibsim-results" / "last_thermal.kibsimres"
        self.assertEqual(rf.read_meta(last)["summary"]["t_max"], 55.0)
        self.assertIn("thermal", rf.read_meta(last)["settings"])

        other = self.window(ThermalWindow)
        other.power_tree.rails = rails()
        other.spin_ambient.setValue(40.0)
        with mock.patch.object(type(other), "confirm_loaded", return_value=True) as ask:
            other.on_load_results(last)
        self.assertIn("thermal.settings.ambient_c: run 25.0, now 40.0", ask.call_args[0][1])
        self.assertEqual(other.spin_ambient.value(), 25.0)
        self.assertIn("hottest 55.0 °C on F.Cu", other.result_text.toPlainText())
        self.assertEqual(other.results_tabs.tabText(0), "Temperature")

        # a thermal file is refused by the DC window, with a message
        dc = self.window(MainWindow)
        with mock.patch.object(QMessageBox, "warning") as warn:
            self.assertFalse(dc.on_load_results(last))
        self.assertIn("Electro-thermal window", warn.call_args[0][2])

    def test_impedance_window(self):
        from kibsim.ui.impedance_window import ImpedanceWindow
        from tests.test_impedance import IN1, STACK, track
        from kibsim.impedance.board_check import ImpedanceChecker, Layout
        layout = Layout([track("SIG", 0, 0, 3, 20, 3)], {IN1: [("GND", box(-5, -5, 25, 5))]})
        win = self.window(ImpedanceWindow)
        win.layout_data, win.stack = layout, STACK
        win._populate_nets()
        win._run_layout = layout
        win.capture_run_inputs()
        win._on_done(ImpedanceChecker(layout, STACK).run(["SIG"], {"SIG": 50.0}, 10.0))
        last = self.dir / "kibsim-results" / "last_impedance.kibsimres"
        self.assertTrue(last.exists())

        other = self.window(ImpedanceWindow)
        with mock.patch.object(type(other), "confirm_loaded", return_value=False):
            self.assertTrue(other.on_load_results(last))
        self.assertEqual([nc.net for nc in other.result.nets], ["SIG"])
        self.assertEqual(len(other._result_layout.segments), 1)
        self.assertTrue(other.lbl_summary.text().startswith("LOADED RESULTS"))
        self.assertGreater(other.result_table.rowCount(), 0)


if __name__ == "__main__":
    unittest.main()
