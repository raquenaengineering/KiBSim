"""Which board Ki-PIDA works on: window title, and the simulation process's board check."""
import os
import unittest
from types import SimpleNamespace
from unittest import mock

from PySide6.QtWidgets import QApplication

from kipida.kicad.board_identity import BoardMismatchError, board_identity

app = QApplication.instance() or QApplication([])

PROJ = os.path.normpath("C:/boards/kipida_test_4l")


def board(name="kipida_test_4l.kicad_pcb", path=PROJ):
    return SimpleNamespace(name=name, document=SimpleNamespace(project=SimpleNamespace(path=path)))


class _Queue(list):
    put = list.append


class TestIdentity(unittest.TestCase):
    def test_identity_is_the_board_file_path(self):
        self.assertEqual(board_identity(board()), os.path.join(PROJ, "kipida_test_4l.kicad_pcb"))
        self.assertEqual(board_identity(board(path="")), "kipida_test_4l.kicad_pcb")
        self.assertIsNone(board_identity(None))

    def test_window_title(self):
        from kipida.ui.main_window import window_title
        t = window_title(board_identity(board()))
        self.assertTrue(t.endswith(f"— kipida_test_4l ({PROJ})"), t)
        self.assertTrue(window_title(None).endswith("— no board connected"))

    def test_main_window_shows_and_passes_the_board(self):
        from kipida.ui.main_window import MainWindow
        win = MainWindow(board_adapter=board(), project=None)
        try:
            self.assertIn("kipida_test_4l", win.windowTitle())
            self.assertEqual(win.board_identity, os.path.join(PROJ, "kipida_test_4l.kicad_pcb"))
        finally:
            win.close()


class TestSimulationBoardCheck(unittest.TestCase):
    def _run(self, found_board, expected):
        from kipida.simulation import process
        q = _Queue()
        fake_kicad = mock.MagicMock()
        fake_kicad.return_value.get_board.return_value = found_board
        with mock.patch("kipy.KiCad", fake_kicad), \
             mock.patch.object(process, "SystemSimulator") as sim:
            sim.return_value.run.side_effect = RuntimeError("simulated run")
            process.run_simulation(q, [], 0.1, False, expected_board=expected)
        return q

    def test_other_board_stops_the_run(self):
        expected = board_identity(board())
        q = self._run(board(name="other.kicad_pcb", path="C:/elsewhere"), expected)
        self.assertEqual(len(q), 1)
        kind, err_type, text, _tb = q[0]
        self.assertEqual((kind, err_type), ("error", "board"))
        self.assertIn("other.kicad_pcb", text)
        self.assertIn("kipida_test_4l.kicad_pcb", text)

    def test_same_board_runs(self):
        q = self._run(board(), board_identity(board()))
        self.assertEqual(q[-1][:3], ("error", "RuntimeError", "simulated run"))   # got to sim.run()

    def test_worker_reports_a_board_mismatch(self):
        from kipida.ui.main_window import SimulationWorker
        w = SimulationWorker([], 0.1, False, expected_board="x")
        got = []
        w.failed.connect(lambda exc, tb: got.append(exc))
        self.assertTrue(w._handle(("error", "board", "different board", "")))
        self.assertIsInstance(got[0], BoardMismatchError)


class TestConnect(unittest.TestCase):
    def test_no_kicad_gives_an_error_text(self):
        from kipida import app as app_mod
        logs = []
        with mock.patch.object(app_mod.kipy, "KiCad", side_effect=ConnectionError("Connection refused")):
            b, p, err = app_mod._connect("ipc://nowhere", logs.append)
        self.assertIsNone(b)
        self.assertIn("Connection refused", err)


if __name__ == "__main__":
    unittest.main()
