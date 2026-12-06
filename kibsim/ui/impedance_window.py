"""Trace Impedance window: check the impedance of the routed tracks of selected nets.

Tab 1 lists the nets with tracks (differential pairs recognised by their names), each
with a target impedance (Zdiff for pairs); tab 2 shows every section of track with its
structure, impedance and deviation from target, in a table and on a map of the board;
tab 3 is the log. The board is read when the window opens and again on every run.
Settings (selected nets, targets, tolerance) are saved in the common config file, in its
"impedance" section (see core.config_manager.save_sections).
"""
import os
import traceback
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QThread, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFontDatabase
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDoubleSpinBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QMainWindow, QMessageBox, QPlainTextEdit, QPushButton, QSplitter, QTableWidget, QTableWidgetItem,
    QTabWidget, QVBoxLayout, QWidget,
)

from kibsim.core.config_manager import load_sections, save_sections
from kibsim.impedance.board_check import Cancelled, ImpedanceChecker, extract_layout, pair_partner
from kibsim.kicad.board_identity import board_identity
from kibsim.ui.main_window import LOG_COLOURS, log_level, window_title
from kibsim.ui.results_io import ResultsFileMixin
from kibsim.ui.results_view import OUTLINE_COLOR, SILK_COLOR, outline_xy, silk_xy

CONFIG_SUFFIX = ".kibsim.json"
OLD_CONFIG_SUFFIX = ".kipida.json"
DEFAULT_TARGET_SINGLE = 50.0
DEFAULT_TARGET_DIFF = 100.0
DEFAULT_TOLERANCE_PCT = 10.0

STATUS_COLOURS = {            # map and table
    "ok": (0, 180, 60),
    "low": (25, 110, 240),
    "high": (220, 20, 20),
    "no reference": (200, 0, 200),
    "no target": (160, 160, 160),
}
HIGHLIGHT_COLOUR = (255, 220, 0)
CONTEXT_COLOUR = (90, 90, 90)      # the other tracks on the map

NET_COLS = ["", "Net", "Pair with", "Target (Ω)"]
RESULT_COLS = ["Net", "Layer", "Structure", "Width (mm)", "Gap (mm)", "Length (mm)", "Z (Ω)",
               "Target (Ω)", "Deviation", "εr eff", "Delay (ps/mm)", "Status"]


def _fmt(v, digits=2):
    return "" if v is None else f"{v:.{digits}f}"


class _NumItem(QTableWidgetItem):
    """Sorts by number (stored in UserRole + 1), shows text."""
    def __lt__(self, other):
        a, b = self.data(Qt.ItemDataRole.UserRole + 1), other.data(Qt.ItemDataRole.UserRole + 1)
        if a is None or b is None:
            return super().__lt__(other)
        return a < b


def _num_item(value, digits=2, suffix=""):
    it = _NumItem("" if value is None else f"{value:.{digits}f}{suffix}")
    it.setData(Qt.ItemDataRole.UserRole + 1, float("-inf") if value is None else float(value))
    return it


class CheckWorker(QThread):
    log_message = Signal(str)
    succeeded = Signal(object)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(self, layout, stack, nets, targets, tolerance, parent=None):
        super().__init__(parent)
        self.args = (layout, stack, nets, targets, tolerance)
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        layout, stack, nets, targets, tol = self.args
        try:
            checker = ImpedanceChecker(layout, stack, log=self.log_message.emit, should_stop=lambda: self._stop)
            self.succeeded.emit(checker.run(nets, targets, tol))
        except Cancelled:
            self.cancelled.emit()
        except Exception:
            self.failed.emit(traceback.format_exc())


class ImpedanceWindow(ResultsFileMixin, QMainWindow):
    TAB_NETS, TAB_RESULTS, TAB_LOG = 0, 1, 2
    RESULT_KIND = "impedance"
    closed = Signal()
    _log_signal = Signal(str)

    def __init__(self, board_adapter, project=None, parent=None):
        super().__init__(parent)
        self.resize(1100, 750)
        self.board, self.project = board_adapter, project
        self.board_identity = board_identity(board_adapter)
        self.setWindowTitle(window_title(self.board_identity, "Trace Impedance"))
        self.layout_data = None
        self.stack = None
        self.result = None
        self._worker = None
        self._result_layout = None   # the board as read for the results shown
        self._targets = {}           # net -> target (Ω), from the config and the table
        self._selected = set()
        self._log_signal.connect(self._append_log, Qt.ConnectionType.QueuedConnection)
        self._init_ui()
        self._load_settings()
        # Ctrl+S: save this window's settings (the "impedance" section of the config file)
        from PySide6.QtGui import QKeySequence, QShortcut
        self.sc_save = QShortcut(QKeySequence(QKeySequence.StandardKey.Save), self)
        self.sc_save.activated.connect(self.save_config_shortcut)
        from kibsim.ui.save_state import SaveStateLabel
        self.lbl_saved = SaveStateLabel(self.config_is_saved, self)
        self.statusBar().addPermanentWidget(self.lbl_saved)
        QTimer.singleShot(0, self.reload_board)

    # -- layout ---------------------------------------------------------------

    def _init_ui(self):
        central = QWidget()
        main = QVBoxLayout(central)
        self.setCentralWidget(central)
        self.tabs = QTabWidget()
        main.addWidget(self.tabs, 1)

        # Tab 1: nets and targets
        page = QWidget()
        v = QVBoxLayout(page)
        row = QHBoxLayout()
        self.edit_filter = QLineEdit()
        self.edit_filter.setPlaceholderText("Filter nets...")
        self.edit_filter.textChanged.connect(self._apply_filter)
        row.addWidget(self.edit_filter, 1)
        self.btn_pairs = QPushButton("Select pairs")
        self.btn_pairs.setToolTip("Select every differential pair (nets named ...P/...N, ...+/...- or ...H/...L)")
        self.btn_all = QPushButton("Select shown")
        self.btn_none = QPushButton("Clear")
        self.btn_reload = QPushButton("Reload board")
        for b in (self.btn_pairs, self.btn_all, self.btn_none, self.btn_reload):
            row.addWidget(b)
        v.addLayout(row)

        self.net_table = QTableWidget(0, len(NET_COLS))
        self.net_table.setHorizontalHeaderLabels(NET_COLS)
        self.net_table.verticalHeader().setVisible(False)
        header = self.net_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(True)
        for col, width in ((1, 280), (2, 200), (3, 110)):
            self.net_table.setColumnWidth(col, width)
        self.net_table.itemChanged.connect(self._on_net_item_changed)
        v.addWidget(self.net_table, 1)

        sett = QHBoxLayout()
        self.spin_single = self._spin(DEFAULT_TARGET_SINGLE, "Target for single-ended nets without their own")
        self.spin_diff = self._spin(DEFAULT_TARGET_DIFF, "Target (Zdiff) for differential pairs without their own")
        self.spin_tol = QDoubleSpinBox()
        self.spin_tol.setRange(0.5, 50.0)
        self.spin_tol.setDecimals(1)
        self.spin_tol.setValue(DEFAULT_TOLERANCE_PCT)
        self.spin_tol.setSuffix(" %")
        self.spin_tol.valueChanged.connect(self._recolour_results)
        sett.addWidget(QLabel("Default target, single (Ω):"))
        sett.addWidget(self.spin_single)
        sett.addSpacing(12)
        sett.addWidget(QLabel("differential (Ω):"))
        sett.addWidget(self.spin_diff)
        sett.addSpacing(12)
        sett.addWidget(QLabel("Tolerance:"))
        sett.addWidget(self.spin_tol)
        sett.addStretch(1)
        v.addLayout(sett)

        self.stack_text = QPlainTextEdit()
        self.stack_text.setReadOnly(True)
        self.stack_text.setMaximumHeight(150)
        self.stack_text.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        v.addWidget(QLabel("Stackup used (from Board Setup):"))
        v.addWidget(self.stack_text)
        self.tabs.addTab(page, "Nets && Targets")

        # Tab 2: results
        res = QWidget()
        rv = QVBoxLayout(res)
        rv.setContentsMargins(0, 0, 0, 0)
        self.lbl_summary = QLabel("Run the check to see results.")
        self.lbl_summary.setWordWrap(True)
        rv.addWidget(self.lbl_summary)
        split = QSplitter(Qt.Orientation.Vertical)
        self.result_table = QTableWidget(0, len(RESULT_COLS))
        self.result_table.setHorizontalHeaderLabels(RESULT_COLS)
        self.result_table.verticalHeader().setVisible(False)
        self.result_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.result_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.result_table.itemSelectionChanged.connect(self._update_highlight)
        split.addWidget(self.result_table)

        map_page = QWidget()
        mv = QVBoxLayout(map_page)
        mv.setContentsMargins(0, 0, 0, 0)
        mrow = QHBoxLayout()
        mrow.addWidget(QLabel("Layer:"))
        self.combo_layer = QComboBox()
        self.combo_layer.currentIndexChanged.connect(self._draw_map)
        mrow.addWidget(self.combo_layer)
        legend = "   ".join(f"<span style='color: rgb{c}'>■</span> {s}" for s, c in STATUS_COLOURS.items())
        mrow.addWidget(QLabel(legend))
        mrow.addStretch(1)
        self.chk_silk = QCheckBox("Silkscreen")
        self.chk_silk.setChecked(True)
        self.chk_silk.setToolTip("Draw the front silkscreen (component outlines, references) over the map.")
        self.chk_silk.toggled.connect(self._on_silk_toggled)
        self._view_in_file = False
        self._silk_item = None
        mrow.addWidget(self.chk_silk)
        self.btn_fit_nets = QPushButton("Fit nets")
        self.btn_fit_nets.setToolTip("Zoom onto the checked tracks")
        self.btn_fit_nets.clicked.connect(lambda: self.zoom_to_nets())
        self.btn_fit_board = QPushButton("Whole board")
        self.btn_fit_board.clicked.connect(lambda: self.plot.autoRange())
        mrow.addWidget(self.btn_fit_nets)
        mrow.addWidget(self.btn_fit_board)
        mv.addLayout(mrow)
        self.plot = pg.PlotWidget()
        self.plot.setAspectLocked(True)
        self.plot.invertY(True)
        self.plot.setLabel("bottom", "x (mm)")
        self.plot.setLabel("left", "y (mm)")
        mv.addWidget(self.plot, 1)
        split.addWidget(map_page)
        split.setSizes([300, 400])
        rv.addWidget(split, 1)
        self.tabs.addTab(res, "Results")

        # Tab 3: log
        self.log_ctrl = QPlainTextEdit()
        self.log_ctrl.setReadOnly(True)
        self.tabs.addTab(self.log_ctrl, "Log")

        btns = QHBoxLayout()
        btns.addStretch(1)
        self.btn_run = QPushButton("Run Check")
        self.btn_stop = QPushButton("Stop")
        self.btn_stop.setEnabled(False)
        self.btn_close = QPushButton("Close")
        for b in (self.btn_run, self.btn_stop, self.btn_close):
            btns.addWidget(b)
        self.add_results_buttons(btns, 0)
        main.addLayout(btns)

        self.btn_pairs.clicked.connect(self.select_pairs)
        self.btn_all.clicked.connect(lambda: self._check_shown(True))
        self.btn_none.clicked.connect(lambda: self._check_shown(False))
        self.btn_reload.clicked.connect(self.reload_board)
        self.btn_run.clicked.connect(self.on_run)
        self.btn_stop.clicked.connect(self.on_stop)
        self.btn_close.clicked.connect(self.close)

    def _spin(self, value, tip):
        s = QDoubleSpinBox()
        s.setRange(1.0, 500.0)
        s.setDecimals(1)
        s.setValue(value)
        s.setToolTip(tip)
        return s

    # -- log ------------------------------------------------------------------

    def log(self, msg):
        self._log_signal.emit(str(msg))

    def _append_log(self, msg):
        colour = LOG_COLOURS.get(log_level(msg))
        if colour:
            self.log_ctrl.appendHtml(f"<span style='color:{colour}'>{_html(msg)}</span>")
        else:
            self.log_ctrl.appendPlainText(msg)

    # -- board ----------------------------------------------------------------

    def reload_board(self):
        """Read tracks, zone fills and the stackup from KiCad, and list the nets."""
        if self.board is None:
            self.log("ERROR: No board connected.")
            return False
        try:
            from kibsim.kicad.extractor import GeometryExtractor
            ex = GeometryExtractor(self.board)
            stackup = ex.get_board_stackup()
            self.stack = stackup.get("stack")
            self.stack_source = stackup.get("stack_source", "")
            self.layout_data = extract_layout(self.board, log=self.log)
            self.log(f"Stackup from the {self.stack_source}." if self.stack_source else "Stackup read.")
        except Exception as e:
            self.log(f"ERROR: Could not read the board: {e}")
            self.log(traceback.format_exc())
            return False
        if not self.stack:
            self.log("WARNING: The stackup has no layer details; impedances cannot be computed.")
        self._show_stack()
        self._populate_nets()
        return True

    def _show_stack(self):
        lines = []
        for e in self.stack or []:
            if e["type"] == "copper":
                lines.append(f"{e.get('name') or e['layer']:<12} copper      {e['thickness_mm'] * 1000:7.1f} µm")
            else:
                kind = "mask" if e["type"] == "mask" else e.get("material", "dielectric")
                lines.append(f"{'':<12} {kind:<11} {e['thickness_mm'] * 1000:7.1f} µm   εr {e.get('epsilon_r', 0):.2f}")
        if getattr(self, "stack_source", ""):
            lines.append(f"(from the {self.stack_source})")
        self.stack_text.setPlainText("\n".join(lines))

    def _all_net_names(self):
        if self.layout_data is None:
            return set()
        names = set(self.layout_data.nets_with_tracks())
        names |= {n for zs in self.layout_data.zones.values() for n, _p in zs}
        return names

    def _populate_nets(self):
        names = self._all_net_names()
        nets = self.layout_data.nets_with_tracks() if self.layout_data else []
        self.net_table.blockSignals(True)
        self.net_table.setRowCount(len(nets))
        for r, net in enumerate(nets):
            partner = pair_partner(net, names)
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            chk.setCheckState(Qt.CheckState.Checked if net in self._selected else Qt.CheckState.Unchecked)
            name = QTableWidgetItem(net)
            name.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            pw = QTableWidgetItem(partner or "")
            pw.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            tgt = self._targets.get(net)
            t_item = QTableWidgetItem("" if tgt is None else f"{tgt:g}")
            t_item.setToolTip("Leave empty to use the default target" + (" (Zdiff)" if partner else ""))
            for c, it in enumerate((chk, name, pw, t_item)):
                self.net_table.setItem(r, c, it)
        self.net_table.blockSignals(False)
        self.net_table.resizeColumnToContents(0)
        self._apply_filter()
        self.log(f"{len(nets)} nets with tracks; {sum(1 for n in nets if pair_partner(n, names))} in differential pairs.")

    def _row_net(self, r):
        return self.net_table.item(r, 1).text()

    def _on_net_item_changed(self, item):
        r, net = item.row(), self._row_net(item.row())
        if item.column() == 0:
            if item.checkState() == Qt.CheckState.Checked:
                self._selected.add(net)
            else:
                self._selected.discard(net)
        elif item.column() == 3:
            text = item.text().strip().replace("Ω", "")
            try:
                value = float(text) if text else None
            except ValueError:
                value = None
            if value is not None and value <= 0:
                value = None
            self._set_target(net, value)
            partner = self.net_table.item(r, 2).text()
            if partner:   # a pair has one Zdiff target: keep both nets the same
                self._set_target(partner, value)

    def _set_target(self, net, value):
        if value is None:
            self._targets.pop(net, None)
        else:
            self._targets[net] = value
        self.net_table.blockSignals(True)
        for r in range(self.net_table.rowCount()):
            if self._row_net(r) == net:
                self.net_table.item(r, 3).setText("" if value is None else f"{value:g}")
        self.net_table.blockSignals(False)

    def _apply_filter(self):
        text = self.edit_filter.text().strip().lower()
        for r in range(self.net_table.rowCount()):
            self.net_table.setRowHidden(r, bool(text) and text not in self._row_net(r).lower())

    def _set_checked(self, r, on):
        self.net_table.item(r, 0).setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)

    def _check_shown(self, on):
        for r in range(self.net_table.rowCount()):
            if not self.net_table.isRowHidden(r):
                self._set_checked(r, on)

    def select_pairs(self):
        for r in range(self.net_table.rowCount()):
            if self.net_table.item(r, 2).text():
                self._set_checked(r, True)

    def selected_nets(self):
        return [self._row_net(r) for r in range(self.net_table.rowCount())
                if self.net_table.item(r, 0).checkState() == Qt.CheckState.Checked]

    def effective_targets(self, nets):
        names = self._all_net_names()
        out = {}
        for n in nets:
            default = self.spin_diff.value() if pair_partner(n, names) else self.spin_single.value()
            out[n] = self._targets.get(n, default)
        return out

    # -- settings ---------------------------------------------------------------

    def config_path(self, suffix=CONFIG_SUFFIX):
        if self.project is not None and getattr(self.project, "path", None) and getattr(self.project, "name", None):
            return Path(self.project.path) / f"{self.project.name}{suffix}"
        if self.board_identity:
            return Path(os.path.splitext(self.board_identity)[0] + suffix)
        return None

    def impedance_settings(self):
        out = {"impedance": {
            "selected_nets": sorted(self._selected),
            "targets": dict(sorted(self._targets.items())),
            "default_target_single": self.spin_single.value(),
            "default_target_diff": self.spin_diff.value(),
            "tolerance_pct": self.spin_tol.value(),
        }}
        if self._view_in_file or not self.chk_silk.isChecked():
            # the "view" section is shared with the DC / thermal windows: keep their mask setting
            view = dict(getattr(self, "_view_section", {}) or {})
            view["silkscreen"] = self.chk_silk.isChecked()
            out["view"] = view
        return out

    def apply_settings(self, sections):
        view = (sections or {}).get("view")
        if isinstance(view, dict):
            self._view_in_file = True
            self._view_section = dict(view)
            self.chk_silk.setChecked(bool(view.get("silkscreen", True)))
        imp = (sections or {}).get("impedance", {})
        self._selected = set(imp.get("selected_nets", []))
        self._targets = {k: float(v) for k, v in imp.get("targets", {}).items()}
        if "default_target_single" in imp:
            self.spin_single.setValue(float(imp["default_target_single"]))
        if "default_target_diff" in imp:
            self.spin_diff.setValue(float(imp["default_target_diff"]))
        if "tolerance_pct" in imp:
            self.spin_tol.setValue(float(imp["tolerance_pct"]))

    def _load_settings(self):
        for suffix in (CONFIG_SUFFIX, OLD_CONFIG_SUFFIX):
            path = self.config_path(suffix)
            if path is not None and path.exists():
                try:
                    self.apply_settings(load_sections(str(path)))
                    self.log(f"Settings read from {path.name}")
                except Exception as e:
                    self.log(f"WARNING: Could not read {path.name}: {e}")
                return

    def save_settings(self):
        """Returns the path saved to, or None."""
        path = self.config_path()
        if path is None:
            return None
        try:
            save_sections(str(path), self.impedance_settings())
            return path
        except Exception as e:
            self.log(f"WARNING: Could not save the settings to {path}: {e}")
            return None

    def save_config_shortcut(self):
        path = self.save_settings()
        if path is not None:
            self.log(f"Settings saved to {path.name}")
            self.statusBar().showMessage(f"Settings saved to {path.name}", 4000)
        self.lbl_saved.refresh()

    def config_is_saved(self):
        """True: this window's settings equal the "impedance" section of the config file."""
        from kibsim.core.config_manager import read_config_json, same_content
        path = self.config_path()
        if path is None:
            return None
        saved = read_config_json(str(path))
        if saved is None or "impedance" not in saved:
            return False
        mine = self.impedance_settings()
        return all(name in saved and same_content(values, saved[name]) for name, values in mine.items())

    # -- run ------------------------------------------------------------------

    def is_running(self):
        return self._worker is not None and self._worker.isRunning()

    def on_run(self):
        nets = self.selected_nets()
        if not nets:
            QMessageBox.information(self, "KiBSim", "Select the nets to check first.")
            return
        from kibsim.kicad.unsaved import check_saved
        if not check_saved(self, self.board, self.log):     # always check the saved board
            return
        self.tabs.setCurrentIndex(self.TAB_LOG)
        self.log(f"--- Impedance check of {len(nets)} nets ---")
        if not self.reload_board() or not self.stack:
            return
        self.save_settings()
        self.capture_run_inputs()
        self._set_busy(True)
        self._run_layout = self.layout_data
        self._worker = CheckWorker(self.layout_data, self.stack, nets, self.effective_targets(nets),
                                   self.spin_tol.value(), parent=self)
        self._worker.log_message.connect(self.log)
        self._worker.succeeded.connect(self._on_done)
        self._worker.failed.connect(self._on_failed)
        self._worker.cancelled.connect(lambda: self.log("Check stopped."))
        self._worker.finished.connect(lambda: self._set_busy(False))
        self._worker.start()

    def on_stop(self):
        if self.is_running():
            self._worker.stop()

    def _set_busy(self, busy):
        self.btn_run.setEnabled(not busy)
        self.btn_stop.setEnabled(busy)
        self.btn_reload.setEnabled(not busy)
        self.set_results_buttons_busy(busy)

    def _on_failed(self, tb):
        self.log(f"ERROR: The impedance check failed:\n{tb}")

    def _on_done(self, result):
        self.result = result
        self._result_layout = getattr(self, "_run_layout", None) or self.layout_data
        self.log(f"Done in {result.elapsed_s:.1f} s ({result.solved} new cross-sections solved).")
        for w in result.warnings:
            self.log(f"WARNING: {w}")
        self._loaded_header = ""
        self._show_results()
        self.tabs.setCurrentIndex(self.TAB_RESULTS)
        # kept as kibsim-results/last_impedance.kibsimres: the result and the board as read for it (map)
        self.record_run_result({"result": result, "layout": self._result_layout})

    # -- results files (ui.results_io) ----------------------------------------------

    def results_project_dir(self):
        path = self.config_path()
        return path.parent if path is not None else None

    def results_project_name(self):
        if self.project is not None and getattr(self.project, "name", None):
            return self.project.name
        return os.path.splitext(os.path.basename(self.board_identity))[0] if self.board_identity else ""

    def settings_snapshot(self):
        return {"impedance": self.impedance_settings()["impedance"]}

    def compared_sections(self):
        return ["impedance"]

    def result_summary(self, payload):
        res = payload.get("result")
        return {"elapsed_s": getattr(res, "elapsed_s", None), "nets": len(getattr(res, "nets", []) or [])}

    def restore_settings(self, snapshot):
        self.apply_settings({"impedance": snapshot.get("impedance", {})})
        if self.layout_data is not None:
            self._populate_nets()
        self.lbl_saved.refresh()

    def display_saved(self, payload, header):
        self.result = payload["result"]
        self._result_layout = payload.get("layout")
        self._loaded_header = header
        self._show_results()
        self.tabs.setCurrentIndex(self.TAB_RESULTS)
        self.statusBar().showMessage(f"Loaded results: {self.loaded_from.name if self.loaded_from else ''}", 6000)

    # -- results ----------------------------------------------------------------

    def _sections(self):
        if self.result is None:
            return []
        return [(nc, s) for nc in self.result.nets for s in nc.sections]

    def _recolour_results(self):
        """Tolerance changed: re-evaluate the status of every section (no new solve)."""
        if self.result is None:
            return
        tol = self.spin_tol.value()
        self.result.tolerance_pct = tol
        for nc, s in self._sections():
            if s.deviation_pct is not None:
                s.status = "ok" if abs(s.deviation_pct) <= tol else ("low" if s.deviation_pct < 0 else "high")
        self._show_results()

    def _show_results(self):
        rows = self._sections()
        t = self.result_table
        t.setSortingEnabled(False)
        t.clearContents()
        t.setRowCount(len(rows))
        for r, (nc, s) in enumerate(rows):
            g = s.geometry
            gap = ""
            if g is not None:
                parts = []
                if g.pair_gap is not None:
                    parts.append(f"pair {g.pair_gap:.3f}")
                if g.cpw_left is not None or g.cpw_right is not None:
                    parts.append("gnd " + "/".join("–" if v is None else f"{v:.3f}" for v in (g.cpw_left, g.cpw_right)))
                gap = ", ".join(parts)
            items = [
                QTableWidgetItem(s.net), QTableWidgetItem(s.layer_name), QTableWidgetItem(s.structure),
                _num_item(s.width, 3), QTableWidgetItem(gap), _num_item(s.length_mm, 2),
                _num_item(s.z, 1), _num_item(nc.target, 1),
                _num_item(s.deviation_pct, 1, " %"), _num_item(s.eps_eff, 2), _num_item(s.delay_ps_per_mm, 2),
                QTableWidgetItem(s.status),
            ]
            items[0].setData(Qt.ItemDataRole.UserRole, r)
            colour = QColor(*STATUS_COLOURS.get(s.status, (0, 0, 0)))
            items[-1].setForeground(QBrush(colour))
            items[8].setForeground(QBrush(colour))
            for c, it in enumerate(items):
                t.setItem(r, c, it)
        t.setSortingEnabled(True)
        t.resizeColumnsToContents()

        nets = self.result.nets if self.result else []
        total = sum(nc.length_mm for nc in nets)
        bad = sum(nc.length_with("low") + nc.length_with("high") for nc in nets)
        noref = sum(nc.length_with("no reference") for nc in nets)
        failing = [nc.net for nc in nets if nc.length_with("low") + nc.length_with("high") + nc.length_with("no reference") > 0]
        txt = (f"{len(nets)} nets, {total:.1f} mm of track: {bad:.1f} mm outside ±{self.spin_tol.value():g} % "
               f"of target, {noref:.1f} mm without reference plane.")
        if failing:
            txt += "  Nets to look at: " + ", ".join(failing[:12]) + (" ..." if len(failing) > 12 else "")
        header = getattr(self, "_loaded_header", "")
        self.lbl_summary.setText(f"{header}\n\n{txt}" if header else txt)

        layers = sorted({s.layer for _nc, s in rows}, key=lambda l: list(self.result.layer_names).index(l)
                        if l in self.result.layer_names else 999)
        self.combo_layer.blockSignals(True)
        current = self.combo_layer.currentData()
        self.combo_layer.clear()
        self.combo_layer.addItem("All layers", None)
        for l in layers:
            self.combo_layer.addItem(self.result.layer_names.get(l, str(l)), l)
        idx = self.combo_layer.findData(current)
        self.combo_layer.setCurrentIndex(max(idx, 0))
        self.combo_layer.blockSignals(False)
        self._draw_map()

    def _draw_map(self, *_):
        self.plot.clear()
        self._highlight_item = None
        if self.result is None:
            return
        if self.result.outline:
            x, y = outline_xy(self.result.outline)
            self.plot.addItem(pg.PlotDataItem(x, y, connect="finite", pen=pg.mkPen(OUTLINE_COLOR, width=1)))
        layer = self.combo_layer.currentData()
        # The other tracks of the board, faint, as a position reference
        layout = self._result_layout or self.layout_data
        # Front silkscreen, on every layer, to locate the tracks on the board
        self._silk_item = None
        sxy = silk_xy(getattr(layout, "overlay", None))
        if sxy is not None:
            self._silk_item = pg.PlotDataItem(*sxy, connect="finite", pen=pg.mkPen(SILK_COLOR, width=1))
            self._silk_item.setZValue(-1)          # under the checked tracks
            self._silk_item.setVisible(self.chk_silk.isChecked())
            self.plot.addItem(self._silk_item, ignoreBounds=True)
        if layout is not None:
            ctx = [(s.x0, s.y0, s.x1, s.y1) for s in layout.segments if layer is None or s.layer == layer]
            if ctx:
                arr = np.asarray(ctx, dtype=float)
                self.plot.addItem(pg.PlotDataItem(arr[:, [0, 2]].ravel(), arr[:, [1, 3]].ravel(), connect="pairs",
                                                  pen=pg.mkPen(CONTEXT_COLOUR, width=1)))
        by_status = {}
        for _nc, s in self._sections():
            if layer is not None and s.layer != layer:
                continue
            by_status.setdefault(s.status, []).extend(s.pieces)
        for status, pieces in by_status.items():
            arr = np.asarray(pieces, dtype=float)
            xs = arr[:, [0, 2]].ravel()
            ys = arr[:, [1, 3]].ravel()
            self.plot.addItem(pg.PlotDataItem(xs, ys, connect="pairs",
                                              pen=pg.mkPen(STATUS_COLOURS.get(status, (255, 255, 255)), width=3)))
        self._update_highlight()
        self.zoom_to_nets()

    def _on_silk_toggled(self, on):
        if self._silk_item is not None:
            self._silk_item.setVisible(bool(on))

    def zoom_to_nets(self):
        """Zoom onto the checked tracks shown (the whole board if there are none)."""
        layer = self.combo_layer.currentData()
        pieces = [p for _nc, s in self._sections() if layer is None or s.layer == layer for p in s.pieces]
        if not pieces:
            self.plot.autoRange()
            return
        arr = np.asarray(pieces, dtype=float)
        x0, x1 = arr[:, [0, 2]].min(), arr[:, [0, 2]].max()
        y0, y1 = arr[:, [1, 3]].min(), arr[:, [1, 3]].max()
        pad = max(2.0, 0.15 * max(x1 - x0, y1 - y0))
        self.plot.setRange(xRange=(x0 - pad, x1 + pad), yRange=(y0 - pad, y1 + pad), padding=0)

    def _update_highlight(self):
        if getattr(self, "_highlight_item", None) is not None:
            self.plot.removeItem(self._highlight_item)
            self._highlight_item = None
        rows = {i.row() for i in self.result_table.selectedItems()}
        sections = self._sections()
        pieces = []
        for r in rows:
            it = self.result_table.item(r, 0)
            k = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
            if k is not None and k < len(sections):
                pieces.extend(sections[k][1].pieces)
        if not pieces:
            return
        arr = np.asarray(pieces, dtype=float)
        self._highlight_item = pg.PlotDataItem(arr[:, [0, 2]].ravel(), arr[:, [1, 3]].ravel(), connect="pairs",
                                               pen=pg.mkPen(HIGHLIGHT_COLOUR, width=7))
        self._highlight_item.setZValue(-1)     # under the coloured sections: a yellow halo
        self.plot.addItem(self._highlight_item)

    # -- lifecycle ----------------------------------------------------------------

    def closeEvent(self, event):
        if self.is_running():
            self._worker.stop()
            self._worker.wait(10000)
        self.save_settings()
        super().closeEvent(event)
        self.closed.emit()


def _html(text):
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
