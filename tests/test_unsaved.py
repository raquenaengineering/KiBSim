"""Simulations refuse to run while the board has unsaved changes in KiCad."""
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from kibsim.kicad.unsaved import board_has_unsaved_changes, normalise

SAVED = '''(kicad_pcb
\t(version 20260206)
\t(generator "pcbnew")
\t(footprint "R_0603"
\t\t(layer "F.Cu")
\t\t(property "Reference" "R1"
\t\t\t(effects
\t\t\t\t(font
\t\t\t\t\t(size 1 1)
\t\t\t\t\t(thickness 0.15)
\t\t\t\t)
\t\t\t)
\t\t)
\t)
)
'''
# What KiCad 10's SaveDocumentToString returns for the same board: compact, version lines in the footprint
SAME_FROM_API = '''(kicad_pcb (version 20260206) (generator "pcbnew") (generator_version "10.0")
  (footprint "R_0603" (version 20260206) (generator "pcbnew") (generator_version "10.0") (layer "F.Cu")
    (property "Reference" "R1" (effects (font (size 1 1) (thickness 0.15))))))
'''
EDITED_FROM_API = SAME_FROM_API.replace('"R1"', '"R2"')


class TestUnsaved(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "b.kicad_pcb")
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(SAVED)

    def tearDown(self):
        self.tmp.cleanup()

    def board(self, text):
        return SimpleNamespace(get_as_string=lambda: text)

    def test_formatting_differences_are_not_changes(self):
        self.assertEqual(normalise(SAVED), normalise(SAME_FROM_API))
        self.assertFalse(board_has_unsaved_changes(self.board(SAME_FROM_API), self.path))

    def test_an_edit_is_a_change(self):
        self.assertTrue(board_has_unsaved_changes(self.board(EDITED_FROM_API), self.path))

    def test_kicad_11_modified_state_is_used_when_available(self):
        b = SimpleNamespace(is_document_modified=lambda: True, get_as_string=lambda: SAME_FROM_API)
        self.assertTrue(board_has_unsaved_changes(b, self.path))

    def test_unknown(self):
        self.assertIsNone(board_has_unsaved_changes(None))
        self.assertIsNone(board_has_unsaved_changes(SimpleNamespace(), self.path))         # no API
        self.assertIsNone(board_has_unsaved_changes(self.board(SAVED), os.path.join(self.tmp.name, "x.kicad_pcb")))

    def test_dc_window_refuses_to_run(self):
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        from kibsim.core.models import PowerRail
        from kibsim.ui.main_window import MainWindow
        win = MainWindow(None, project=None)
        try:
            win.power_tree.rails = [PowerRail("5V", 5.0)]
            with mock.patch("kibsim.kicad.unsaved.board_has_unsaved_changes", return_value=True), \
                    mock.patch("PySide6.QtWidgets.QMessageBox.warning") as warn:
                win.on_run()
                warn.assert_called_once()
            self.assertIsNone(win._worker)                      # nothing started
        finally:
            win.close()

    def test_impedance_window_refuses_to_run(self):
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        from kibsim.ui.impedance_window import ImpedanceWindow
        win = ImpedanceWindow(None, project=SimpleNamespace(path=self.tmp.name, name="b"))
        try:
            win._selected = {"SIG"}
            with mock.patch.object(win, "selected_nets", return_value=["SIG"]), \
                    mock.patch("kibsim.kicad.unsaved.board_has_unsaved_changes", return_value=True), \
                    mock.patch("PySide6.QtWidgets.QMessageBox.warning") as warn, \
                    mock.patch.object(win, "reload_board") as reload:
                win.on_run()
                warn.assert_called_once()
                reload.assert_not_called()
        finally:
            win.close()


if __name__ == "__main__":
    unittest.main()
