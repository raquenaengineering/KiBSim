"""Save / load simulation results in the simulation windows (see core.results_file).

Shared by the DC Drop and Electro-thermal windows (MainWindow) and the Trace Impedance window.
The window provides:

- RESULT_KIND: "dc", "thermal" or "impedance";
- results_project_dir(), results_project_name(): where results go, and their default name;
- settings_snapshot(): the inputs of a run (power tree, settings) as JSON-like data;
- compared_sections(): which snapshot keys matter for this window's results (None: all);
- restore_settings(snapshot): put saved inputs back into the window;
- display_saved(payload, header): show a result (header: text describing a loaded file);
- result_summary(payload): a few numbers for meta.json (optional).

After each finished run the window calls record_run_result(payload): the result is kept as
`kibsim-results/last_<kind>.kibsimres`, overwriting the previous run of that kind.
"""
from datetime import datetime
from pathlib import Path

from PySide6.QtWidgets import QFileDialog, QMessageBox, QPushButton

from kibsim.core import results_file as rf


class ResultsFileMixin:
    RESULT_KIND = "dc"
    _result_payload = None       # what the window shows: the last run's result or a loaded one
    _result_meta = None
    _run_inputs = None           # (settings, board fingerprint, start time) of the run in progress
    loaded_from = None           # path of the results file shown, None for a run of this session

    # -- hooks with defaults ----------------------------------------------------

    def compared_sections(self):
        return None

    def result_summary(self, payload):
        out = {}
        for name in ("elapsed_s", "t_max", "ambient_c", "converged"):
            v = getattr(payload, name, None)
            if isinstance(v, (int, float, bool)):
                out[name] = v
        return out

    # -- buttons ----------------------------------------------------------------

    def add_results_buttons(self, layout, index=0):
        """Save Results… / Load Results… at `index` of the window's button row."""
        self.btn_save_results = QPushButton("Save Results…")
        self.btn_save_results.setToolTip(
            "Save the results shown to a file, to look at them later without simulating. "
            f"The last run is also kept automatically in {rf.RESULTS_DIR}/last_{self.RESULT_KIND}{rf.SUFFIX}.")
        self.btn_save_results.setEnabled(False)
        self.btn_load_results = QPushButton("Load Results…")
        self.btn_load_results.setToolTip("Show saved results (e.g. the last run) instead of simulating.")
        layout.insertWidget(index, self.btn_save_results)
        layout.insertWidget(index + 1, self.btn_load_results)
        self.btn_save_results.clicked.connect(lambda: self.on_save_results())
        self.btn_load_results.clicked.connect(lambda: self.on_load_results())

    def set_results_buttons_busy(self, busy):
        if hasattr(self, "btn_load_results"):
            self.btn_load_results.setEnabled(not busy)
            self.btn_save_results.setEnabled(not busy and self._result_payload is not None)

    # -- paths ------------------------------------------------------------------

    def last_results_path(self):
        return rf.last_results_path(self.results_project_dir(), self.RESULT_KIND)

    def _dialog_dir(self):
        d = rf.results_dir(self.results_project_dir())
        if d is not None and d.exists():
            return d
        return Path(self.results_project_dir()) if self.results_project_dir() else Path.cwd()

    # -- run ------------------------------------------------------------------------

    def capture_run_inputs(self):
        """Call when a run starts (after the board was saved): its inputs go into the results file."""
        self._run_inputs = (self.settings_snapshot(), rf.board_fingerprint(self.board_identity), datetime.now())

    def record_run_result(self, payload):
        """A run finished: remember it for Save Results, and keep it as the last run."""
        settings, sha, when = self._run_inputs or (self.settings_snapshot(),
                                                   rf.board_fingerprint(self.board_identity), datetime.now())
        self._run_inputs = None
        self._result_payload = payload
        self._result_meta = rf.make_meta(self.RESULT_KIND, settings, self.board_identity, sha,
                                         self.result_summary(payload), when)
        self.loaded_from = None
        if hasattr(self, "btn_save_results"):
            self.btn_save_results.setEnabled(True)
        self.autosave_last()

    def autosave_last(self):
        path = self.last_results_path()
        if path is None:
            self.log("Note: no project folder known: the last results are not kept (use Save Results…).")
            return None
        try:
            rf.save_results(path, self.RESULT_KIND, self._result_payload, self._result_meta)
        except Exception as e:
            self.log(f"WARNING: Could not keep the last results in {path}: {e}")
            return None
        self.log(f"Results kept in {rf.RESULTS_DIR}/{path.name} (replaced by the next run; "
                 "Save Results… to keep them).")
        return path

    # -- save -----------------------------------------------------------------------

    def on_save_results(self, path=None):
        """Save the results shown; path None: ask. Returns the path saved, or None."""
        if self._result_payload is None:
            QMessageBox.information(self, "KiBSim", "No results to save yet: run the simulation or load results.")
            return None
        if path is None:
            name = rf.default_save_name(self.results_project_name(), self.RESULT_KIND)
            d = rf.results_dir(self.results_project_dir())
            start = (d / name) if d is not None else Path(name)
            chosen, _ = QFileDialog.getSaveFileName(self, "Save results", str(start), rf.FILE_FILTER)
            if not chosen:
                return None
            path = chosen
        path = Path(path)
        if path.suffix.lower() != rf.SUFFIX:
            path = path.with_name(path.name + rf.SUFFIX)
        try:
            rf.save_results(path, self.RESULT_KIND, self._result_payload, self._result_meta or {})
        except Exception as e:
            self.log(f"ERROR: Could not save the results to {path}: {e}")
            QMessageBox.critical(self, "Save results", f"Could not save the results:\n\n{e}")
            return None
        self.log(f"Results saved to {path}")
        self.statusBar().showMessage(f"Results saved to {path.name}", 4000)
        return path

    # -- load -----------------------------------------------------------------------

    def on_load_results(self, path=None):
        """Show a results file instead of simulating; path None: ask. Returns True if shown."""
        if path is None:
            last = self.last_results_path()
            start = last if last is not None and last.exists() else self._dialog_dir()
            chosen, _ = QFileDialog.getOpenFileName(self, "Load results", str(start), rf.FILE_FILTER)
            if not chosen:
                return False
            path = chosen
        path = Path(path)
        try:
            saved = rf.load_results(path, expected_kind=self.RESULT_KIND)
        except rf.ResultsFileError as e:
            self.log(f"ERROR: {e}")
            QMessageBox.warning(self, "Load results", str(e))
            return False
        board_notes = self.board_notes(saved.meta)
        diffs = rf.settings_differences(saved.settings, self.settings_snapshot(), self.compared_sections())
        header = self.loaded_header(path, saved.meta, board_notes, diffs)
        self._result_payload, self._result_meta = saved.result, saved.meta
        self.loaded_from = path
        self.display_saved(saved.result, header)
        self.btn_save_results.setEnabled(True)
        for line in header.splitlines():
            self.log(("WARNING: " + line.strip("! ")) if line.startswith("!") else line)
        if (board_notes or diffs) and self.confirm_loaded(board_notes, diffs):
            self.restore_settings(saved.settings)
            self.log("Settings of the saved run restored (not saved to the config file yet).")
        return True

    def board_notes(self, meta):
        """Warnings about the board: another board, or this board changed since the run."""
        notes = []
        saved_board, here = meta.get("board"), self.board_identity
        if saved_board and here and _norm_path(saved_board) != _norm_path(here):
            notes.append(f"These results are from another board: {saved_board}")
        elif meta.get("board_sha256") and here:
            now = rf.board_fingerprint(here)
            if now and now != meta["board_sha256"]:
                notes.append("The board has changed since this run (the saved board file differs).")
        return notes

    def loaded_header(self, path, meta, board_notes, diffs):
        lines = [f"LOADED RESULTS (not simulated now): {Path(path).name}",
                 f"Simulated {meta.get('simulated_at', '?').replace('T', ' ')} with KiBSim "
                 f"{meta.get('kibsim_version', '?')}"]
        lines += [f"! {n}" for n in board_notes]
        if diffs:
            lines.append("! The current settings differ from the ones of this run:")
            lines += [f"    {d}" for d in diffs]
        return "\n".join(lines)

    def confirm_loaded(self, board_notes, diffs):
        """Tell the user what differs; True: restore the saved run's settings."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Loaded results")
        text = "\n".join(board_notes)
        if diffs:
            text += ("\n\n" if text else "") + ("The current settings differ from the ones these results were "
                                                "simulated with (details below).")
        box.setText(text)
        if diffs:
            box.setDetailedText("\n".join(diffs))
            restore = box.addButton("Restore the saved settings", QMessageBox.ButtonRole.AcceptRole)
            box.addButton("Keep the current settings", QMessageBox.ButtonRole.RejectRole)
        else:
            restore = None
            box.addButton(QMessageBox.StandardButton.Ok)
        box.exec()
        return restore is not None and box.clickedButton() is restore


def _norm_path(p):
    import os
    return os.path.normcase(os.path.normpath(str(p)))
