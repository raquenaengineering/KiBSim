import multiprocessing
import os
import queue
import re
import sys
import time
import traceback

from PySide6.QtCore import QElapsedTimer, QThread, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QKeySequence, QShortcut, QTextBlockFormat, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QDoubleSpinBox, QHBoxLayout, QLabel, QMainWindow,
    QMessageBox, QPlainTextEdit, QPushButton, QSplitter, QTabWidget,
    QVBoxLayout, QWidget,
)

from kibsim.simulation.estimate import Calibration, estimate_seconds, format_duration
from kibsim.simulation.process import run_simulation
from kibsim.simulation.system import PowerTreeCycleError, format_load_report, format_timings
from kibsim.ui.power_tree_panel import PowerTreePanel
from kibsim.ui.results_view import RAIL_TAB_COLOR, RailResultsWidget, highlight_active_tab
from kibsim.ui.results_io import ResultsFileMixin
from kibsim.kicad.board_identity import BoardMismatchError, board_identity
from kibsim.version import get_full_version, get_window_title


DEFAULT_SCALE_PCT = 5.0   # colour scale range below each rail's maximum (%)


def window_title(identity, subtitle=None):
    """'KiBSim v... - DC Drop — kipida_test_4l (C:\\...\\kipida_test_4l)' (default subtitle: Board Simulator)."""
    title = get_window_title(subtitle) if subtitle else get_window_title()
    if not identity:
        return f"{title} — no board connected"
    name = os.path.splitext(os.path.basename(identity))[0]
    folder = os.path.dirname(identity)
    return f"{title} — {name} ({folder})" if folder else f"{title} — {name}"


class _StreamToLog:
    """File-like object forwarding print()/stderr output to the log tab."""

    def __init__(self, log_func):
        self.log_func = log_func

    def write(self, msg):
        if msg.strip():
            self.log_func(msg.strip())

    def flush(self):
        pass


LOG_COLOURS = {"warning": "#e67e22", "error": "#d32f2f"}   # orange, red
_ERROR_RE = re.compile(r"\b(error|critical|traceback|exception)\b", re.IGNORECASE)
_WARNING_RE = re.compile(r"\bwarning\b", re.IGNORECASE)


def log_level(msg):
    """'error', 'warning' or None for a log message, from its wording."""
    if _ERROR_RE.search(msg):
        return "error"
    if _WARNING_RE.search(msg):
        return "warning"
    return None


class _LazyRailPage(QWidget):
    """Tab page for one rail: its plots are built the first time the tab is shown.

    Building every rail's 3D view and layer maps right after a run took longer
    than the simulation itself on large boards (15 rails: 9.4 s of plots for
    4.4 s of solving); now only the rail that is opened gets built.
    """

    def __init__(self, build, parent=None):
        super().__init__(parent)
        self._build = build
        self.view = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

    def ensure_built(self):
        if self.view is None:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                self.view = self._build()
            finally:
                QApplication.restoreOverrideCursor()
            self.layout().addWidget(self.view)
        return self.view


class SimulationWorker(QThread):
    """Runs the simulation in a separate process and relays its messages.

    The process can be killed at any moment with stop(), even in the middle of
    meshing or the sparse solve (a thread could not be stopped safely). This
    QThread only waits on the process's message queue, so the window stays
    responsive.
    """

    log_message = Signal(str)
    succeeded = Signal(object)          # SystemResult (slimmed, see simulation.process)
    failed = Signal(object, str)        # exception, formatted traceback
    cancelled = Signal()

    def __init__(self, rails, grid_size_mm, debug, target=None, parent=None, expected_board=None):
        super().__init__(parent)
        self.rails = rails
        self.grid_size_mm = grid_size_mm
        self.debug = debug
        self.target = target or run_simulation  # replaceable in tests
        self.expected_board = expected_board    # board identity the process must find (None: no check)
        self._process = None
        self._stop_requested = False

    def stop(self):
        """Kill the simulation process now. Safe to call from the GUI thread."""
        self._stop_requested = True
        proc = self._process
        if proc is not None and proc.is_alive():
            proc.kill()

    def run(self):
        ctx = multiprocessing.get_context("spawn")  # never fork a Qt process
        q = ctx.Queue()
        kwargs = {"expected_board": self.expected_board} if self.expected_board else {}
        self._process = ctx.Process(target=self.target, args=(q, self.rails, self.grid_size_mm, self.debug),
                                    kwargs=kwargs, name="kibsim-simulation", daemon=True)
        finished = False
        try:
            self._process.start()
            if self._stop_requested:  # Stop pressed while the process was starting
                self._process.kill()
            while not finished:
                try:
                    msg = q.get(timeout=0.1)
                except queue.Empty:
                    if self._stop_requested or not self._process.is_alive():
                        # Pick up anything sent just before the process ended
                        try:
                            msg = q.get(timeout=0.5)
                        except queue.Empty:
                            break
                    else:
                        continue
                finished = self._handle(msg)
        except Exception as e:  # e.g. the process could not be started
            if not self._stop_requested:
                self.failed.emit(e, traceback.format_exc())
            finished = True
        finally:
            if self._process.is_alive():
                self._process.kill()
            self._process.join(timeout=5)
            exitcode = self._process.exitcode
            q.close()
            q.cancel_join_thread()  # do not block on unread data from a killed process

        if self._stop_requested:
            self.cancelled.emit()
        elif not finished:
            self.failed.emit(RuntimeError(f"The simulation process ended unexpectedly (exit code {exitcode}). "
                                          "This can happen when it runs out of memory, e.g. on a very fine mesh."), "")

    def _handle(self, msg):
        """Process one queue message. Returns True when the run is over."""
        kind = msg[0]
        if kind == "log":
            self.log_message.emit(msg[1])
            return False
        if self._stop_requested:  # a result arriving after Stop is discarded
            return True
        if kind == "result":
            self.succeeded.emit(msg[1])
        elif kind == "error":
            _kind, err_type, text, tb = msg
            if err_type == "cycle":
                exc = PowerTreeCycleError(text)
            elif err_type == "board":
                exc = BoardMismatchError(text)
            elif err_type == "thermal":
                exc = ThermalSetupError(text)
            else:
                exc = RuntimeError(f"{err_type}: {text}")
            self.failed.emit(exc, tb)
        return True


class ThermalSetupError(RuntimeError):
    """The electro-thermal part of a run could not be set up or solved."""


class MainWindow(ResultsFileMixin, QMainWindow):
    """The DC Drop simulation window (opened from the start window, see ui.start_window)."""
    TAB_CONFIG, TAB_RESULTS, TAB_LOG = 0, 1, 2
    SHOWS_THERMAL = False      # the Electro-thermal window shows temperatures, not the DC part
    RESULT_KIND = "dc"         # results files (see ui.results_io)
    thermal_info = None        # set after an advanced (electro-thermal) DC run
    closed = Signal()   # emitted once the window has really closed

    # Thread-safe logging: any thread emits, the GUI thread appends
    _log_signal = Signal(str)

    def __init__(self, board_adapter, project=None, parent=None):
        super().__init__(parent)
        self.resize(1000, 700)
        self.setMinimumSize(800, 500)

        self.board = board_adapter
        self.project = project
        # The board this window works on: shown in the title, checked by every simulation run
        self.board_identity = board_identity(board_adapter)
        self.setWindowTitle(window_title(self.board_identity, "DC Drop"))
        self.system_result = None
        self._worker = None
        self.simulation_target = None  # None = simulation.process.run_simulation (tests may replace)
        self.calibration = None        # timing model from the last completed run (see simulation.estimate)
        self._run_grid_mm = None

        # Live elapsed-time display while a simulation runs
        self._run_clock = QElapsedTimer()
        self._run_ticker = QTimer(self)
        self._run_ticker.setInterval(100)
        self._run_ticker.timeout.connect(self._update_elapsed_display)

        self._log_signal.connect(self._append_log, Qt.ConnectionType.QueuedConnection)
        self._init_ui()

        # Redirect stdout/stderr to the log tab (restored on close)
        self._orig_stdout, self._orig_stderr = sys.stdout, sys.stderr
        sys.stdout = _StreamToLog(self.log)
        sys.stderr = _StreamToLog(self.log)

        self.log(f"KiBSim {get_full_version()} UI Initialized.")
        if not self.board:
            self.log("ERROR: No board object connected. Plugin will not function properly.")
        else:
            self.log(f"Board object connected: {type(self.board)}")
        if self.project:
            self.log(f"Project: {self.project.name} at {self.project.path}")
        else:
            self.log("WARNING: No project object available.")

        # Scan the board once the window is up
        QTimer.singleShot(0, self.power_tree.auto_scan)

    # -- layout -------------------------------------------------------------

    def _init_ui(self):
        central = QWidget()
        main = QVBoxLayout(central)
        self.setCentralWidget(central)

        self.tabs = QTabWidget()
        main.addWidget(self.tabs, 1)

        # Tab 1: power tree + global settings
        tab_config = QWidget()
        cv = QVBoxLayout(tab_config)
        self.power_tree = PowerTreePanel(self.board, project=self.project, log_callback=self.log)
        # The panel saves/loads the config file; these settings travel with it
        self.power_tree.get_settings = self.dc_settings
        self.power_tree.apply_settings = self.apply_settings
        cv.addWidget(self.power_tree, 1)

        sett = QHBoxLayout()
        self.spin_grid_size = QDoubleSpinBox()
        self.spin_grid_size.setDecimals(3)
        self.spin_grid_size.setRange(0.01, 10.0)
        self.spin_grid_size.setSingleStep(0.05)
        self.spin_grid_size.setValue(0.1)
        sett.addWidget(QLabel("Mesh Resolution (mm):"))
        sett.addWidget(self.spin_grid_size)
        sett.addSpacing(20)

        self.spin_scale_pct = QDoubleSpinBox()
        self.spin_scale_pct.setDecimals(1)
        self.spin_scale_pct.setRange(0.0, 100.0)
        self.spin_scale_pct.setValue(DEFAULT_SCALE_PCT)
        self.spin_scale_pct.setToolTip("Colour scale: from this % below each rail's maximum voltage (red) up to "
                                       "the maximum (blue). Lower voltages show red. Updates the plots live.")
        self.spin_scale_pct.valueChanged.connect(self._on_scale_changed)
        self.chk_scale_auto = QCheckBox("Auto")
        self.chk_scale_auto.setToolTip("Colour scale from each rail's simulated minimum (red) to maximum (blue), "
                                       "whatever the Scale range %.")
        self.chk_scale_auto.toggled.connect(self._on_scale_changed)
        self.lbl_scale_pct = QLabel("Scale range (%):")
        sett.addWidget(self.lbl_scale_pct)
        sett.addWidget(self.spin_scale_pct)
        sett.addWidget(self.chk_scale_auto)
        sett.addSpacing(20)

        # Front silkscreen / solder mask over the result views (a "view" section of the config)
        self.chk_silk = QCheckBox("Silkscreen")
        self.chk_silk.setChecked(True)
        self.chk_silk.setToolTip("Draw the front silkscreen (component outlines, references, board text) over "
                                 "every result view, to locate the results on the board.")
        self.chk_mask = QCheckBox("Solder mask")
        self.chk_mask.setChecked(True)
        self.chk_mask.setToolTip("Front solder mask as a translucent green layer on the F.Cu map and the 3D view; "
                                 "exposed copper (pads, mask openings) stays clear.")
        self._view_in_file = False
        for chk in (self.chk_silk, self.chk_mask):
            chk.toggled.connect(self._on_overlay_changed)
            sett.addWidget(chk)
        sett.addSpacing(20)

        self.chk_electrothermal = QCheckBox("Advanced: copper at its simulated temperature")
        self.chk_electrothermal.setToolTip(
            "Electro-thermal DC: the board temperature is simulated with the Electro-thermal settings saved "
            "in the project's config (cooling, component powers), the copper resistance follows it, and the "
            "power tree is solved again until it settles. Slower; the results show here as usual.")
        sett.addWidget(self.chk_electrothermal)
        sett.addSpacing(20)

        self.chk_debug = QCheckBox("Enable Debug Log")
        sett.addWidget(self.chk_debug)
        sett.addStretch(1)
        cv.addLayout(sett)
        self.tabs.addTab(tab_config, "Power Tree && Config")

        # Tab 2: results (stats text above, per-rail plot tabs below)
        self.result_splitter = QSplitter(Qt.Orientation.Vertical)
        self.result_text = QPlainTextEdit()
        self.result_text.setReadOnly(True)
        self.results_tabs = QTabWidget()
        highlight_active_tab(self.results_tabs, RAIL_TAB_COLOR)
        self.results_tabs.currentChanged.connect(self._build_rail_tab)
        self.result_splitter.addWidget(self.result_text)
        self.result_splitter.addWidget(self.results_tabs)
        self.result_splitter.setSizes([100, 500])
        results_page = QWidget()
        rv = QVBoxLayout(results_page)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.addWidget(self.result_splitter, 1)
        hint = QLabel("Keys:  R run   |   P stop   |   1-9 / Tab rail   |   ← / → view   |   C fit to canvas   |   F full screen (Esc to leave)")
        hint.setEnabled(False)  # greyed-out hint text
        rv.addWidget(hint)
        self.tabs.addTab(results_page, "Results")

        # Tab 3: log
        self.log_ctrl = QPlainTextEdit()
        self.log_ctrl.setReadOnly(True)
        self.tabs.addTab(self.log_ctrl, "Log")

        # Bottom buttons
        btns = QHBoxLayout()
        btns.addStretch(1)
        self.lbl_estimate = QLabel()
        btns.addWidget(self.lbl_estimate)
        btns.addSpacing(8)
        self.btn_run = QPushButton("Run Simulation")
        self.btn_run.setToolTip("Run the simulation (R)")
        self.btn_stop = QPushButton("Stop")
        self.btn_stop.setToolTip("Stop the running simulation immediately (P)")
        self.btn_stop.setEnabled(False)
        self.btn_close = QPushButton("Close")
        btns.addWidget(self.btn_run)
        btns.addWidget(self.btn_stop)
        btns.addWidget(self.btn_close)
        self.add_results_buttons(btns, 0)
        main.addLayout(btns)

        self.spin_grid_size.valueChanged.connect(self._update_estimate)
        self._update_estimate()

        self.btn_run.clicked.connect(self.on_run)
        self.btn_stop.clicked.connect(self.on_stop)
        self.btn_close.clicked.connect(self.close)

        self.lbl_timing = QLabel("")
        self.statusBar().addPermanentWidget(self.lbl_timing)
        # Saved / Unsaved changes (config file), polled
        from kibsim.ui.save_state import SaveStateLabel
        self.lbl_saved = SaveStateLabel(self.config_is_saved, self)
        self.statusBar().addPermanentWidget(self.lbl_saved)

        self._init_shortcuts()

    # -- keyboard shortcuts -------------------------------------------------

    def _init_shortcuts(self):
        """Results navigation keys. Only active on the Results tab, so they never
        steal typing or arrow keys from the power-tree editor."""
        self._results_shortcuts = []

        def add(key, slot):
            sc = QShortcut(QKeySequence(key), self)
            sc.setContext(Qt.ShortcutContext.WindowShortcut)
            sc.activated.connect(slot)
            self._results_shortcuts.append(sc)

        add(Qt.Key.Key_C, self.fit_current_view)
        add(Qt.Key.Key_Left, lambda: self.step_view(-1))
        add(Qt.Key.Key_Right, lambda: self.step_view(+1))
        add(Qt.Key.Key_Tab, lambda: self.step_rail(+1))
        add(QKeySequence(Qt.Modifier.SHIFT | Qt.Key.Key_Backtab), lambda: self.step_rail(-1))
        add(QKeySequence(Qt.Modifier.SHIFT | Qt.Key.Key_Tab), lambda: self.step_rail(-1))
        for n in range(1, 10):
            add(Qt.Key.Key_0 + n, lambda n=n: self.select_rail(n - 1))

        # Full screen (F) and leaving it (Esc) work on every tab. Text fields keep
        # the letter while typing (Qt gives a focused line edit priority).
        full = QShortcut(QKeySequence(Qt.Key.Key_F), self)
        full.activated.connect(self.toggle_full_screen)
        esc = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        esc.activated.connect(lambda: self.isFullScreen() and self.showNormal())

        # Ctrl+S: save the config file (power tree + settings), from any tab
        self.sc_save = QShortcut(QKeySequence(QKeySequence.StandardKey.Save), self)
        self.sc_save.activated.connect(self.save_config_shortcut)

        # Run / stop from any tab. Text fields keep these keys while typing
        # (Qt gives a focused line edit priority over single-letter shortcuts).
        run = QShortcut(QKeySequence(Qt.Key.Key_R), self)
        run.activated.connect(lambda: self.btn_run.isEnabled() and self.on_run())
        stop = QShortcut(QKeySequence(Qt.Key.Key_P), self)
        stop.activated.connect(lambda: self.btn_stop.isEnabled() and self.on_stop())

        self.tabs.currentChanged.connect(self._update_shortcuts_enabled)
        self._update_shortcuts_enabled(self.tabs.currentIndex())

    def _update_shortcuts_enabled(self, tab_index):
        on_results = tab_index == self.TAB_RESULTS
        for sc in self._results_shortcuts:
            sc.setEnabled(on_results)

    def _current_rail_view(self):
        page = self.results_tabs.currentWidget()
        return page.ensure_built() if isinstance(page, _LazyRailPage) else None

    def _build_rail_tab(self, index):
        page = self.results_tabs.widget(index)
        if isinstance(page, _LazyRailPage):
            page.ensure_built()

    @property
    def rail_views(self):
        """The rail views built so far (rails whose tab has been opened)."""
        pages = (self.results_tabs.widget(i) for i in range(self.results_tabs.count()))
        return [p.view for p in pages if isinstance(p, _LazyRailPage) and p.view is not None]

    def fit_current_view(self):
        view = self._current_rail_view()
        if view:
            view.fit_current_view()

    def step_view(self, delta):
        view = self._current_rail_view()
        if view:
            view.step_view(delta)

    def step_rail(self, delta):
        """Next/previous rail (Tab / Shift+Tab), keeping the view; nothing past the first/last."""
        self.select_rail(self.results_tabs.currentIndex() + delta)

    def select_rail(self, index):
        """Show rail number index+1, keeping the same view (e.g. F.Cu) if it has one."""
        if not 0 <= index < self.results_tabs.count():
            return
        old = self._current_rail_view()
        view_name = old.tabText(old.currentIndex()) if old else None
        self.results_tabs.setCurrentIndex(index)
        new = self._current_rail_view()
        if new and view_name:
            for i in range(new.count()):
                if new.tabText(i) == view_name:
                    new.setCurrentIndex(i)
                    break

    def config_file_path(self):
        """Where the config is saved (<project dir>/<project>.kibsim.json), None if unknown."""
        from pathlib import Path
        from kibsim.ui.power_tree_panel import CONFIG_SUFFIX
        p = self.project
        if p is not None and getattr(p, "path", None) and getattr(p, "name", None):
            return Path(p.path) / f"{p.name}{CONFIG_SUFFIX}"
        if self.board_identity:
            return Path(os.path.splitext(self.board_identity)[0] + CONFIG_SUFFIX)
        return None

    def config_is_saved(self):
        """True: the power tree and settings equal the config file; False: they differ (or no file
        yet); None: no project path."""
        from kibsim.core.config_manager import build_config, read_config_json, same_content
        path = self.config_file_path()
        if path is None or not hasattr(self, "power_tree"):
            return None
        saved = read_config_json(str(path))
        if saved is None:
            return False
        return same_content(build_config(self.power_tree.rails, str(path), self.dc_settings()), saved)

    def save_config_shortcut(self):
        path = self.power_tree.on_save_config(quiet=True)
        if path is not None:
            self.statusBar().showMessage(f"Configuration saved to {path.name}", 4000)
        self.lbl_saved.refresh()

    def toggle_full_screen(self):
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()

    # -- logging ------------------------------------------------------------

    def log(self, msg):
        """Safe to call from any thread."""
        self._log_signal.emit(str(msg))

    def _append_log(self, msg):
        """Append one message; warnings in orange, errors in red (see log_level)."""
        bar = self.log_ctrl.verticalScrollBar()
        follow = bar.value() == bar.maximum()       # keep following the end unless scrolled up
        fmt = QTextCharFormat()
        colour = LOG_COLOURS.get(log_level(msg))
        if colour:
            fmt.setForeground(QColor(colour))
        cursor = QTextCursor(self.log_ctrl.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        if not self.log_ctrl.document().isEmpty():
            cursor.insertBlock(QTextBlockFormat(), fmt)
        cursor.insertText(msg, fmt)
        if follow:
            bar.setValue(bar.maximum())

    # -- simulation ---------------------------------------------------------

    def _set_busy(self, busy):
        self.btn_run.setEnabled(not busy)
        self.btn_stop.setEnabled(busy)
        self.power_tree.setEnabled(not busy)  # rails must not change mid-solve
        self.set_results_buttons_busy(busy)
        if busy:
            self._run_clock.start()
            self._run_ticker.start()
            self._update_elapsed_display()
        else:
            self._run_ticker.stop()
            self.btn_run.setText("Run Simulation")

    def _update_elapsed_display(self):
        secs = self._run_clock.elapsed() / 1000.0
        self.btn_run.setText(f"Running... {secs:.1f} s")
        self.lbl_timing.setText(f"Simulating: {secs:.1f} s")

    def on_run(self):
        rails = self.power_tree.rails
        if not rails:
            QMessageBox.information(self, "KiBSim", "No power rails defined.")
            return

        from kibsim.kicad.unsaved import check_saved
        if not check_saved(self, self.board, self.log):     # always simulate the saved board
            return
        target = self._run_target()
        if target is False:       # refused (a message was shown)
            return
        self.capture_run_inputs()
        self.tabs.setCurrentIndex(self.TAB_LOG)
        self.log(f"--- Starting System Simulation ({len(rails)} rails) ---")
        self._set_busy(True)

        self._run_grid_mm = self.spin_grid_size.value()
        self._worker = SimulationWorker(rails, self._run_grid_mm, self.chk_debug.isChecked(),
                                        target=target, parent=self,
                                        expected_board=self.board_identity)
        self._worker.log_message.connect(self.log)
        self._worker.succeeded.connect(self._on_sim_succeeded)
        self._worker.failed.connect(self._on_sim_failed)
        self._worker.cancelled.connect(self._on_sim_cancelled)
        self._worker.finished.connect(self._on_worker_finished)
        self._worker.start()

    def _run_target(self):
        """The function the simulation process runs; False if the run is refused.

        With the advanced electro-thermal option, the DC run is coupled with the board
        temperature, using the Electro-thermal settings saved in the config file."""
        if not self.chk_electrothermal.isChecked():
            return self.simulation_target
        thermal = self._saved_thermal_section()
        if not thermal or "settings" not in thermal:
            QMessageBox.warning(
                self, "Electro-thermal settings missing",
                "The advanced option uses the Electro-thermal settings of this project (cooling, component "
                "powers), but none have been saved yet.\n\nOpen the Electro-thermal simulation, set it up, "
                "run it and save the configuration (Save Config) first.")
            return False
        from functools import partial
        from kibsim.thermal.coupled import run_dc_electrothermal
        self.log("Advanced: copper at its simulated temperature (Electro-thermal settings from the config).")
        return partial(run_dc_electrothermal, settings=thermal.get("settings", {}),
                       components=thermal.get("components", []))

    def _saved_thermal_section(self):
        from kibsim.core.config_manager import load_sections
        path = self.power_tree._existing_config_path()
        if path is None:
            return None
        try:
            return load_sections(str(path)).get("thermal")
        except Exception as e:
            self.log(f"WARNING: Could not read {path}: {e}")
            return None

    def is_simulating(self):
        return self._worker is not None and self._worker.isRunning()

    def on_stop(self):
        if self.is_simulating():
            self.log("Stopping simulation...")
            self.btn_stop.setEnabled(False)
            self._worker.stop()

    def _on_sim_cancelled(self):
        secs = self._run_clock.elapsed() / 1000.0
        self.lbl_timing.setText(f"Stopped after {secs:.2f} s")
        self.log(f"--- Simulation stopped by the user after {secs:.2f} s ---")

    def _on_sim_succeeded(self, result):
        self._run_ticker.stop()
        self.lbl_timing.setText(f"Simulation {result.elapsed_s:.2f} s | rendering plots...")
        payload = result
        plot_s = self._show_result(result)
        result = self.system_result
        total_s = self._run_clock.elapsed() / 1000.0
        summary = f"Simulation {result.elapsed_s:.2f} s | plots (1st rail) {plot_s:.2f} s | total {total_s:.2f} s"
        self.lbl_timing.setText(summary)
        self.log(summary)

        # Re-calibrate the time estimate from this run (only completed runs count)
        if result.rails:
            self.calibration = Calibration.from_run(result, self._run_grid_mm, total_s, plot_s)
            self._update_estimate()
        self.record_run_result(payload)      # kept as kibsim-results/last_<kind>.kibsimres

    def _show_result(self, result, header=""):
        """Show a result (a run's, or a loaded one with its header). Returns the plotting time (s)."""
        # Advanced electro-thermal DC: the result carries the temperatures; this window shows its DC part
        self.thermal_info = None
        if not self.SHOWS_THERMAL and hasattr(result, "temperature") and hasattr(result, "dc"):
            self.thermal_info = result
            result.dc.elapsed_s = result.elapsed_s
            result = result.dc
        self.system_result = result
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        t = time.perf_counter()
        try:
            self._update_results_ui()
        finally:
            QApplication.restoreOverrideCursor()
        if header:
            self.result_text.setPlainText(header + "\n\n" + self.result_text.toPlainText())
        return time.perf_counter() - t

    # -- results files (ui.results_io) ----------------------------------------

    def results_project_dir(self):
        path = self.config_file_path()
        return path.parent if path is not None else None

    def results_project_name(self):
        p = self.project
        if p is not None and getattr(p, "name", None):
            return p.name
        return os.path.splitext(os.path.basename(self.board_identity))[0] if self.board_identity else ""

    def settings_snapshot(self):
        """The inputs of a run: power tree, mesh grid, this window's settings (with the advanced
        option, also the Electro-thermal section of the config file it uses)."""
        from kibsim.core.config_manager import rails_to_dicts
        snap = {"rails": rails_to_dicts(self.power_tree.rails), "grid_mm": self.spin_grid_size.value()}
        snap.update(self.dc_settings())
        if not self.SHOWS_THERMAL and self.chk_electrothermal.isChecked():
            snap["thermal"] = self._saved_thermal_section() or {}
        return snap

    def compared_sections(self):
        """The inputs that change the results (the colour scale and overlays are display only)."""
        return ["rails", "grid_mm", "thermal"]

    def restore_settings(self, snapshot):
        from kibsim.core.config_manager import rails_from_dicts
        if "rails" in snapshot:
            self.power_tree.rails = rails_from_dicts(snapshot["rails"])
            self.power_tree._populate_rail_list(0)
        if "grid_mm" in snapshot:
            self.spin_grid_size.setValue(float(snapshot["grid_mm"]))
        self.apply_settings(snapshot)
        self.lbl_saved.refresh()

    def display_saved(self, payload, header):
        self._show_result(payload, header)
        self.lbl_timing.setText(f"Loaded results: {self.loaded_from.name if self.loaded_from else ''}")

    def _update_estimate(self):
        """Expected run time at the current Mesh Resolution, from the last completed run."""
        if self.calibration is None:
            self.lbl_estimate.setText("Estimate: run once to calibrate")
            self.lbl_estimate.setToolTip("The run-time estimate is calibrated from a completed simulation.")
            return
        grid = self.spin_grid_size.value()
        secs = estimate_seconds(self.calibration, grid)
        self.lbl_estimate.setText(f"Estimated: {format_duration(secs)}")
        self.lbl_estimate.setToolTip(
            f"Expected time at {grid:.3f} mm, scaled from the last run "
            f"({self.calibration.grid_mm:.3f} mm, {self.calibration.wall_s:.1f} s). "
            "Assumes the same board and power tree.")

    def _on_sim_failed(self, exc, tb):
        self.lbl_timing.setText(f"Failed after {self._run_clock.elapsed() / 1000.0:.2f} s")
        if isinstance(exc, PowerTreeCycleError):
            self.log(f"ERROR: {exc}")
            QMessageBox.critical(self, "Power Rail Cycle Detected", str(exc))
        elif isinstance(exc, BoardMismatchError):
            self.log(f"ERROR: {exc}")
            QMessageBox.critical(self, "Different board", str(exc))
        elif isinstance(exc, ThermalSetupError):
            self.log(f"ERROR: The electro-thermal part could not be run: {exc}")
            self.log(tb)
            QMessageBox.critical(
                self, "Electro-thermal part failed",
                f"The temperature simulation could not be run:\n\n{exc}\n\nFix it in the Electro-thermal "
                "window first (run it there), or switch off the advanced option.")
        else:
            self.log(f"System Solve Error: {exc}")
            self.log(tb)

    def _on_worker_finished(self):
        self._set_busy(False)
        self._worker.deleteLater()
        self._worker = None

    # -- results ------------------------------------------------------------

    def _clear_results_tabs(self):
        while self.results_tabs.count():
            page = self.results_tabs.widget(0)
            self.results_tabs.removeTab(0)
            page.deleteLater()

    def _on_scale_changed(self, *_args):
        """Re-colour existing plots live (Scale range % / Auto); no re-render or re-run needed.

        Rails not opened yet pick up the current values when they are built."""
        auto = self.chk_scale_auto.isChecked()
        self.spin_scale_pct.setEnabled(not auto)
        for view in self.rail_views:
            if hasattr(view, "set_scale"):          # the Electro-thermal window's temperature view has none
                view.set_scale(self.spin_scale_pct.value(), auto)

    def _on_overlay_changed(self, *_args):
        """Show / hide the silkscreen and solder mask on the views built so far (new views pick
        up the current state when they are built)."""
        for view in self.rail_views:
            if hasattr(view, "set_overlay_visible"):
                view.set_overlay_visible(self.chk_silk.isChecked(), self.chk_mask.isChecked())

    def view_settings(self):
        """The "view" section (shared by the windows); left out while it is the default and not in
        the file yet, so existing projects do not show unsaved changes."""
        s = {"silkscreen": self.chk_silk.isChecked(), "solder_mask": self.chk_mask.isChecked()}
        return {"view": s} if self._view_in_file or not all(s.values()) else {}

    # -- settings saved in the project config (section "dc") -------------------

    def dc_settings(self):
        """This simulation's settings for the config file."""
        out = {"dc": {"scale_range_pct": self.spin_scale_pct.value(),
                      "scale_auto": self.chk_scale_auto.isChecked(),
                      "electrothermal": self.chk_electrothermal.isChecked()}}
        out.update(self.view_settings())
        return out

    def apply_settings(self, sections):
        """Restore settings read from the config file (missing values keep their defaults)."""
        dc = (sections or {}).get("dc", {})
        if "scale_range_pct" in dc:
            self.spin_scale_pct.setValue(float(dc["scale_range_pct"]))
        if "scale_auto" in dc:
            self.chk_scale_auto.setChecked(bool(dc["scale_auto"]))
        if "electrothermal" in dc:
            self.chk_electrothermal.setChecked(bool(dc["electrothermal"]))
        view = (sections or {}).get("view")
        if isinstance(view, dict):
            self._view_in_file = True
            self.chk_silk.setChecked(bool(view.get("silkscreen", True)))
            self.chk_mask.setChecked(bool(view.get("solder_mask", True)))
        self._on_scale_changed()

    def _update_results_ui(self):
        result = self.system_result
        txt = "System Simulation Results:\n==========================\n"
        txt += f"Simulation time: {result.elapsed_s:.2f} s\n\n"
        info = self.thermal_info if not self.SHOWS_THERMAL else None
        if info is not None:
            txt += (f"Copper at its simulated temperature (electro-thermal): hottest {info.t_max:.1f} °C, "
                    f"ambient {info.ambient_c:.1f} °C, {len(info.history)} iteration(s)"
                    + ("" if info.converged else " - NOT converged") + "\n\n")
        for warning in getattr(result, "warnings", []):
            txt += f"{warning}\n\n"
        series = getattr(result, "series_reports", [])
        if series:
            from kibsim.simulation.system import format_series_report
            txt += "Series elements:\n"
            for rep in series:
                txt += f"  {rep.name} on {rep.rail}: {format_series_report(rep)}\n"
            txt += "\n"
        reports = [r for r in getattr(result, "load_reports", []) if r.v_load is not None]
        if reports:
            txt += "Voltage at the loads (supply pins - return pins):\n"
            for rep in reports:
                txt += f"  {rep.ref_des} on {rep.rail}: {format_load_report(rep)}\n"
            txt += "\n"
        for net, r in result.rails.items():
            is_return = getattr(r, "role", "supply") == "return"
            txt += f"{'Return net' if is_return else 'Rail'}: {net}\n"
            txt += f"  Range: {r.v_min:.4f} - {r.v_max:.4f} V\n"
            txt += f"  {'Rise' if is_return else 'Drop'}:  {r.drop:.4f} V\n"
            txt += f"  Time:  {r.elapsed_s:.2f} s ({format_timings(r.timings)}, {len(r.mesh.nodes):,} nodes)\n\n"
        self.result_text.setPlainText(txt)

        self._clear_results_tabs()
        if not result.rails:
            return

        self.log("Building plots of the first rail (the others when their tab is opened)...")

        def builder(r):
            return lambda: RailResultsWidget(r, result.stackup, self.spin_scale_pct.value(),
                                             board_outline=result.board_outline,
                                             auto=self.chk_scale_auto.isChecked(),
                                             overlay=getattr(result, "board_overlay", None),
                                             silk_visible=self.chk_silk.isChecked(),
                                             mask_visible=self.chk_mask.isChecked())

        # Supply rails first, then return nets (solved first, but looked at last).
        # Adding the first tab makes it current, which builds it (currentChanged).
        ordered = sorted(result.rails.items(), key=lambda kv: getattr(kv[1], "role", "supply") == "return")
        for i, (rail_name, r) in enumerate(ordered):
            label = f"{rail_name} (return)" if getattr(r, "role", "supply") == "return" else rail_name
            # Number the first 9 rails to match the 1-9 keys
            self.results_tabs.addTab(_LazyRailPage(builder(r)), f"{i + 1}: {label}" if i < 9 else label)

        self.tabs.setCurrentIndex(self.TAB_RESULTS)

    # -- lifecycle ----------------------------------------------------------

    def closeEvent(self, event):
        if self.is_simulating():
            answer = QMessageBox.question(
                self, "Simulation running",
                "A simulation is still running.\n\nStop it and close KiBSim?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            worker = self._worker
            worker.stop()        # kills the simulation process
            worker.wait(10000)   # the relay thread exits as soon as the process is gone
        sys.stdout, sys.stderr = self._orig_stdout, self._orig_stderr
        super().closeEvent(event)
        self.closed.emit()       # e.g. the start window shows itself again
