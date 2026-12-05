"""Start window: choose the simulation; DC Drop opens its window, the planned ones are disabled."""
import os
import unittest
from types import SimpleNamespace

from PySide6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])

PROJ = os.path.normpath("C:/boards/myboard")


def board():
    return SimpleNamespace(name="myboard.kicad_pcb", document=SimpleNamespace(project=SimpleNamespace(path=PROJ)))


class TestStartWindow(unittest.TestCase):
    def setUp(self):
        from kibsim.ui.start_window import StartWindow
        self.win = StartWindow(board=board(), project=None)
        self.win.show()

    def tearDown(self):
        for w in list(self.win.open_windows.values()):
            w.close()
        self.win.close()

    def test_simulations_in_the_agreed_order_only_pdn_planned(self):
        from kibsim.ui.start_window import SIMULATIONS
        self.assertEqual([s.key for s in SIMULATIONS], ["dc", "thermal", "trace_impedance", "pdn"])
        for key in ("dc", "thermal", "trace_impedance"):
            self.assertTrue(self.win.buttons[key].isEnabled(), key)
        for key in ("pdn",):
            self.assertFalse(self.win.buttons[key].isEnabled(), key)
            self.assertEqual(self.win.buttons[key].text(), "Planned")

    def test_board_shown(self):
        self.assertIn("myboard", self.win.windowTitle())
        self.assertIn("myboard", self.win.lbl_board.text())
        self.assertIn(PROJ, self.win.lbl_path.text())

    def test_open_dc_then_back_to_the_start_window(self):
        from kibsim.ui.main_window import MainWindow
        self.win.initial_logs = ["KiBSim connected successfully."]
        dc = self.win.open_simulation("dc")
        self.assertIsInstance(dc, MainWindow)
        self.assertTrue(dc.isVisible())
        self.assertFalse(self.win.isVisible())
        self.assertIn("DC Drop", dc.windowTitle())
        self.assertIn("myboard", dc.windowTitle())
        self.assertIn("[INIT] KiBSim connected successfully.", dc.log_ctrl.toPlainText()
                      or _flush_log(dc))
        # Opening again brings back the same window
        self.assertIs(self.win.open_simulation("dc"), dc)
        # Closing it shows the start window again
        dc.close()
        app.processEvents()
        self.assertTrue(self.win.isVisible())
        self.assertEqual(self.win.open_windows, {})

    def test_open_impedance_then_back(self):
        from kibsim.ui.impedance_window import ImpedanceWindow
        win = self.win.open_simulation("trace_impedance")
        self.assertIsInstance(win, ImpedanceWindow)
        self.assertIn("Trace Impedance", win.windowTitle())
        self.assertFalse(self.win.isVisible())
        win.close()
        app.processEvents()
        self.assertTrue(self.win.isVisible())

    def test_open_thermal_then_back(self):
        from kibsim.ui.thermal_window import ThermalWindow
        win = self.win.open_simulation("thermal")
        self.assertIsInstance(win, ThermalWindow)
        self.assertIn("Electro-thermal", win.windowTitle())
        win.close()
        app.processEvents()
        self.assertTrue(self.win.isVisible())

    def test_planned_simulation_does_not_open(self):
        self.assertIsNone(self.win.open_simulation("pdn"))
        self.assertTrue(self.win.isVisible())


def _flush_log(win):
    """The log is appended through a queued signal: let it arrive."""
    app.processEvents()
    return win.log_ctrl.toPlainText()


if __name__ == "__main__":
    unittest.main()
