"""The start log (%TEMP%\\kibsim_starts.log): one line per start and outcome, kept across runs."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from kibsim import startlog

ROOT = Path(__file__).resolve().parents[1]


class TestStartLog(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, startlog.LOG_NAME)

    def tearDown(self):
        self.tmp.cleanup()

    def lines(self):
        with open(self.path, encoding="utf-8") as f:
            return f.read().splitlines()

    def test_lines_are_appended_not_overwritten(self):
        startlog.record_start(self.path)
        startlog.record("connected", "board x.kicad_pcb", self.path)
        startlog.record_start(self.path)
        lines = self.lines()
        self.assertEqual(len(lines), 3)
        self.assertIn("start", lines[0])
        self.assertIn(f"pid {os.getpid()}", lines[0])
        self.assertIn("connected", lines[1])
        self.assertIn("board x.kicad_pcb", lines[1])

    def test_detail_kept_on_one_line(self):
        startlog.record("no board", "KiCad returned error:\n  no handler", self.path)
        self.assertEqual(self.lines(), [self.lines()[0]])
        self.assertTrue(self.lines()[0].endswith("KiCad returned error: no handler"))

    def test_trimmed_to_the_last_lines(self):
        with open(self.path, "w", encoding="utf-8") as f:
            f.writelines(f"old line {i} " + "x" * 200 + "\n" for i in range(startlog.MAX_LINES + 300))
        startlog.record("start", "new", self.path)
        lines = self.lines()
        self.assertEqual(len(lines), startlog.MAX_LINES)
        self.assertIn("new", lines[-1])

    def test_never_raises(self):
        startlog.record("start", "x", path=os.path.join(self.tmp.name, "missing", "dir", "log"))

    def test_launch_source(self):
        self.assertEqual(startlog.launch_source({"KICAD_API_SOCKET": "ipc://x"}), "KiCad button")
        self.assertEqual(startlog.launch_source({"KICAD_API_TOKEN": "t"}), "KiCad button")
        self.assertEqual(startlog.launch_source({"KICAD_API_SOCKET": ""}), "manual")

    def test_entry_point_records_start_and_failure(self):
        """ipc_entry.py writes 'start' before importing the app, and 'failed' if it cannot run
        (here the app import is made to fail)."""
        env = dict(os.environ, TEMP=self.tmp.name, TMP=self.tmp.name, TMPDIR=self.tmp.name,
                   KICAD_API_SOCKET="ipc://kibsim-test")
        # A stub 'kibsim.app' whose main() raises, registered ahead of the real one
        script = (
            "import sys, types, runpy\n"
            "m = types.ModuleType('kibsim.app')\n"
            "def _boom(): raise RuntimeError('stub failure')\n"
            "m.main = _boom\n"
            "sys.modules['kibsim.app'] = m\n"
            f"runpy.run_path(r'{ROOT / 'ipc_entry.py'}', run_name='__main__')\n")
        proc = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, cwd=str(ROOT), timeout=60)   # KiCad's Python: no stdin handle
        self.assertNotEqual(proc.returncode, 0)
        lines = self.lines()
        self.assertEqual(len(lines), 2, lines)
        self.assertIn("start", lines[0])
        self.assertIn("KiCad button", lines[0])
        self.assertIn("failed", lines[1])
        self.assertIn("RuntimeError: stub failure", lines[1])


if __name__ == "__main__":
    unittest.main()
