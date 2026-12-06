"""Electro-thermal window: the DC Drop window plus a Thermal tab and temperature maps.

It reuses the DC window's power tree (the same rails, loads and regulators, in the same
config file), the run/stop machinery (the simulation runs in its own process, see
thermal.coupled.run_thermal), the log and the per-rail drop maps, which show the drops
with the copper resistance at temperature when the coupling is on.

The Thermal tab holds the cooling and material settings and a table of component thermal
data. A value left empty in the table falls back to the footprint's Thermal_* field
(Thermal_P, Thermal_RthJB, Thermal_RthJC, Thermal_RthCS, Thermal_RthSA, Thermal_Role,
Thermal_T), then to the power from the power tree. Everything is saved in the "thermal"
section of <project>.kibsim.json.
"""
from functools import partial

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QHeaderView,
    QInputDialog, QLabel, QMessageBox, QPushButton, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout,
    QWidget,
)

from kibsim.thermal.component_csv import components_from_csv, components_to_csv
from kibsim.thermal.coupled import run_thermal
from kibsim.thermal.model import ComponentThermal, ThermalSettings
from kibsim.ui.main_window import MainWindow, _LazyRailPage, window_title
from kibsim.ui.results_view import (
    F_CU_LAYER, VIEW_TAB_COLOR, LayerPlot, Rail3DView, drop_colormap, format_celsius, highlight_active_tab,
)
from kibsim.visualization.layer_grid import LayerGrid

COOLING_PRESETS = [   # (label, h top, h bottom) W/m²K
    ("Still air, board horizontal", 8.0, 4.0),
    ("Still air, board vertical", 6.0, 6.0),
    ("Forced air ~1 m/s", 15.0, 15.0),
    ("Forced air ~3 m/s", 30.0, 30.0),
]
ROLES = ["component", "heatsink", "fixed"]
TEMPERATURE = ("temperature", "Temperature (°C)")
COMP_COLS = ["Ref", "Role", "Power (W)", "Load V×I", "θJB (K/W)", "θJC (K/W)", "θCS (K/W)", "θSA (K/W)",
             "Fixed T (°C)", "Tj max (°C)"]
COMP_FIELDS = [None, "role", "power_w", "load_power", "theta_jb", "theta_jc", "theta_cs", "theta_sa", "fixed_c",
               "tj_max"]
COL_ROLE, COL_LOAD = 1, 3
NUMERIC_COLS = [(c, f) for c, f in enumerate(COMP_FIELDS) if f not in (None, "role", "load_power")]
LOAD_CHOICES = [("default", None), ("yes", True), ("no", False)]


HEAT_MARKER_COLOUR = (255, 255, 255)
HEATSINK_COLOUR = (0, 229, 255)          # contact area of a heatsink pressed on the board: dashed cyan
MISSING_MARKER_COLOUR = (255, 0, 255)


def add_component_markers(plot_widget, result, layer):
    """Outline and label, on one layer's map, the parts that carry heat ('Q43 1.2 W') and the parts
    the completeness check flagged ('? Q43', dashed magenta). Returns the items added."""
    import pyqtgraph as pg
    from PySide6.QtCore import Qt as _Qt
    heated = {c.ref: c.power_w for c in getattr(result, "components", []) if c.power_w and c.power_w > 0}
    flagged = {f.ref for f in getattr(result, "findings", []) if f.kind == "part"}
    items = []
    for ref, boxes in (getattr(result, "footprints", None) or {}).items():
        if ref not in heated and ref not in flagged:
            continue
        for lid, x0, y0, x1, y1 in boxes:
            if lid != layer:
                continue
            missing = ref in flagged
            colour = MISSING_MARKER_COLOUR if missing else HEAT_MARKER_COLOUR
            pen = pg.mkPen(colour, width=2, style=_Qt.PenStyle.DashLine if missing else _Qt.PenStyle.SolidLine)
            m = 0.3
            box = pg.PlotDataItem([x0 - m, x1 + m, x1 + m, x0 - m, x0 - m], [y0 - m, y0 - m, y1 + m, y1 + m, y0 - m],
                                  pen=pen)
            box.setZValue(20)
            text = f"? {ref}: no power" if missing else f"{ref} {heated[ref]:.2g} W"
            label = pg.TextItem(text, color=colour, anchor=(0, 1))
            label.setPos(x0 - m, y0 - m)
            label.setZValue(21)
            plot_widget.addItem(box)
            plot_widget.addItem(label)
            items.append((ref, box, label))
    return items


def add_heatsink_outlines(plot_widget, result, layer):
    """Dashed outline and label ('HS1 61.2 °C, removes 3.10 W') of each heatsink pressed on the board,
    on the map of the copper layer it touches. Returns the items added."""
    import pyqtgraph as pg
    from PySide6.QtCore import Qt as _Qt
    items = []
    for hs in getattr(result, "heatsinks", None) or []:
        if hs.get("layer") != layer:
            continue
        pen = pg.mkPen(HEATSINK_COLOUR, width=2, style=_Qt.PenStyle.DashLine)
        for ring in hs.get("rings", []):
            line = pg.PlotDataItem(ring[:, 0], ring[:, 1], pen=pen)
            line.setZValue(19)
            plot_widget.addItem(line)
            items.append(line)
        if hs.get("rings"):
            r0 = hs["rings"][0]
            label = pg.TextItem(f"{hs['ref']} {hs['t']:.1f} °C, removes {hs['removed_w']:.2f} W",
                                color=HEATSINK_COLOUR, anchor=(0, 0))
            label.setPos(float(r0[:, 0].min()), float(r0[:, 1].min()))
            label.setZValue(21)
            plot_widget.addItem(label)
            items.append(label)
    return items


class TemperatureView(QTabWidget):
    """'3D View' plus one temperature map per copper layer (blue ambient ... red hottest)."""

    def __init__(self, result, parent=None, silk_visible=True, mask_visible=True):
        super().__init__(parent)
        highlight_active_tab(self, VIEW_TAB_COLOR)
        x0, y0, step = result.grid
        overlay = getattr(result, "board_overlay", None)
        vis = dict(overlay=overlay, silk_visible=silk_visible, mask_visible=mask_visible)
        copper = (result.stackup or {}).get("copper", {})
        stack_layers = [e["layer"] for e in (result.stackup or {}).get("stack", []) if e["type"] == "copper"]
        layer_order = [l for l in (stack_layers or list((result.stackup or {}).get("layer_order", [])))
                       if l in result.temperature]
        layer_order += [l for l in result.temperature if l not in layer_order]
        grids = {lid: LayerGrid(lid, vals, x0, y0, step) for lid, vals in result.temperature.items()}
        lo = result.ambient_c
        hi = max(result.t_max, lo + 0.1)
        self.cmap = drop_colormap(return_net=True)        # blue = coolest, red = hottest
        names = {lid: copper.get(lid, {}).get("name", str(lid)) for lid in grids}
        self.view_3d = Rail3DView(grids, layer_order, (lo, hi), outline=result.board_outline, layer_names=names,
                                  cmap=self.cmap, fmt=format_celsius, quantity=TEMPERATURE, **vis)
        self.addTab(self.view_3d, "3D View")
        self.layer_plots = []
        for lid in layer_order:
            plot = LayerPlot(grids[lid], names[lid], (lo, hi), outline=result.board_outline, cmap=self.cmap,
                             fmt=format_celsius, empty_text="outside the board", quantity=TEMPERATURE,
                             show_mask=lid == F_CU_LAYER, **vis)
            self.layer_plots.append(plot)
            self.addTab(plot, names[lid])
            self.markers = getattr(self, "markers", [])
            self.markers.extend(add_component_markers(plot.plot, result, lid))
            self.markers.extend(add_heatsink_outlines(plot.plot, result, lid))

    def set_overlay_visible(self, silk=True, mask=True):
        for view in [self.view_3d] + self.layer_plots:
            view.set_overlay_visible(silk, mask)

    def step_view(self, delta):
        target = self.currentIndex() + delta
        if 0 <= target < self.count():
            self.setCurrentIndex(target)

    def fit_current_view(self):
        page = self.currentWidget()
        if hasattr(page, "fit_view"):
            page.fit_view()


def _num(text):
    text = (text or "").strip().replace(",", ".")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


class ThermalWindow(MainWindow):
    TAB_CONFIG, TAB_THERMAL, TAB_RESULTS, TAB_LOG = 0, 1, 2, 3
    SHOWS_THERMAL = True
    RESULT_KIND = "thermal"

    def __init__(self, board_adapter, project=None, parent=None):
        super().__init__(board_adapter, project=project, parent=parent)
        self.setWindowTitle(window_title(self.board_identity, "Electro-thermal"))
        # This window shows temperatures only: the DC display settings and the DC window's advanced
        # option do not apply (the power tree is still solved, for the copper's I²R heat)
        for w in (self.lbl_scale_pct, self.spin_scale_pct, self.chk_scale_auto, self.chk_electrothermal):
            w.hide()
        self._init_thermal_tab()
        self.btn_run.setToolTip("Run the electro-thermal simulation (R)")
        # Results banner: shown when heat sources are missing (completeness check)
        self.banner = QLabel()
        self.banner.setWordWrap(True)
        self.banner.setStyleSheet("background: #ffe08a; color: #5a3d00; padding: 6px; font-weight: bold;")
        self.banner.hide()
        page_layout = self.result_splitter.parentWidget().layout()
        page_layout.insertWidget(0, self.banner)

    # -- Thermal tab ---------------------------------------------------------------

    def _spin(self, lo, hi, value, decimals=1, step=1.0, suffix=""):
        s = QDoubleSpinBox()
        s.setRange(lo, hi)
        s.setDecimals(decimals)
        s.setSingleStep(step)
        s.setValue(value)
        if suffix:
            s.setSuffix(suffix)
        return s

    def _init_thermal_tab(self):
        d = ThermalSettings()
        page = QWidget()
        v = QVBoxLayout(page)
        row = QHBoxLayout()

        cool = QGroupBox("Cooling")
        f = QFormLayout(cool)
        self.spin_ambient = self._spin(-40, 150, d.ambient_c, suffix=" °C")
        self.combo_cooling = QComboBox()
        for label, _t, _b in COOLING_PRESETS:
            self.combo_cooling.addItem(label)
        self.combo_cooling.addItem("Custom")
        self.spin_h_top = self._spin(0, 500, d.h_conv_top, suffix=" W/m²K")
        self.spin_h_bottom = self._spin(0, 500, d.h_conv_bottom, suffix=" W/m²K")
        self.combo_cooling.currentIndexChanged.connect(self._on_cooling_preset)
        self.spin_eps_mask = self._spin(0, 1, d.eps_mask, decimals=2, step=0.05)
        self.chk_eps_auto = QCheckBox("from the copper finish")
        self.chk_eps_auto.setChecked(True)
        self.spin_eps_cu = self._spin(0, 1, 0.1, decimals=2, step=0.05)
        self.spin_eps_cu.setEnabled(False)
        self.chk_eps_auto.toggled.connect(lambda on: self.spin_eps_cu.setEnabled(not on))
        eps_row = QHBoxLayout()
        eps_row.addWidget(self.spin_eps_cu)
        eps_row.addWidget(self.chk_eps_auto)
        f.addRow("Ambient:", self.spin_ambient)
        f.addRow("Air:", self.combo_cooling)
        f.addRow("Convection, top:", self.spin_h_top)
        f.addRow("Convection, bottom:", self.spin_h_bottom)
        f.addRow("Emissivity, solder mask:", self.spin_eps_mask)
        f.addRow("Emissivity, exposed copper:", eps_row)
        row.addWidget(cool)

        mat = QGroupBox("Board and solver")
        g = QFormLayout(mat)
        self.spin_k_xy = self._spin(0.01, 50, d.k_dielectric_xy, decimals=2, step=0.1, suffix=" W/mK")
        self.spin_k_z = self._spin(0.01, 50, d.k_dielectric_z, decimals=2, step=0.1, suffix=" W/mK")
        self.spin_grid_th = self._spin(0.05, 5, d.grid_mm, decimals=2, step=0.1, suffix=" mm")
        self.spin_k_mask = self._spin(0.01, 10, d.k_mask, decimals=2, step=0.05, suffix=" W/mK")
        self.spin_k_mask.setToolTip("Solder mask conductivity (LPI mask ~0.2-0.3 W/mK). Its thickness comes from "
                                    "the board stackup: enter your fab's value over copper there.")
        self.spin_paste_um = self._spin(1, 2000, d.paste_thickness_mm * 1000, decimals=0, step=10, suffix=" µm")
        self.spin_k_paste = self._spin(0.01, 50, d.k_paste, decimals=2, step=0.1, suffix=" W/mK")
        for w in (self.spin_paste_um, self.spin_k_paste):
            w.setToolTip("Thermal paste / adhesive between the board and a heatsink pressed on it, used when the "
                         "heatsink's θCS is empty (θCS, if given, is the whole interface in K/W).")
        self.chk_coupling = QCheckBox("Copper resistance follows the temperature (iterate with DC)")
        self.chk_coupling.setChecked(d.coupling)
        self.chk_loads = QCheckBox("All loads dissipate V × I in their footprint (default: none)")
        self.chk_loads.setToolTip("Normally a load of the power tree only says where current goes (e.g. a connector "
                                  "passing power on). Turn this on, or set 'Load V×I' to yes per load, for parts that "
                                  "really burn what they draw (e.g. an IC).")
        self.chk_loads.setChecked(d.loads_dissipate_default)
        g.addRow("Dielectric k, in-plane:", self.spin_k_xy)
        g.addRow("Dielectric k, through:", self.spin_k_z)
        g.addRow("Solder mask k:", self.spin_k_mask)
        paste = QHBoxLayout()
        paste.addWidget(self.spin_paste_um)
        paste.addWidget(self.spin_k_paste)
        g.addRow("Heatsink paste (θCS empty):", paste)
        g.addRow("Thermal grid:", self.spin_grid_th)
        g.addRow(self.chk_coupling)
        g.addRow(self.chk_loads)
        row.addWidget(mat)
        v.addLayout(row)

        v.addWidget(QLabel("Components (empty cells use the footprint's Thermal_* fields, then the power tree: "
                           "regulator losses, and V × I of the loads set to dissipate it):"))
        self.comp_table = QTableWidget(0, len(COMP_COLS))
        self.comp_table.setHorizontalHeaderLabels(COMP_COLS)
        self.comp_table.verticalHeader().setVisible(False)
        self.comp_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        v.addWidget(self.comp_table, 1)
        btns = QHBoxLayout()
        self.btn_add_comp = QPushButton("Add component...")
        self.btn_add_tree = QPushButton("Add power-tree parts")
        self.btn_add_tree.setToolTip("Add a row for every regulator and load of the power tree")
        self.btn_remove_comp = QPushButton("Remove")
        self.btn_import_csv = QPushButton("Import CSV...")
        self.btn_import_csv.setToolTip("Read components from a CSV (spreadsheet / BOM): rows with the same reference "
                                       "are replaced, new ones added")
        self.btn_export_csv = QPushButton("Export CSV...")
        for b in (self.btn_add_comp, self.btn_add_tree, self.btn_remove_comp, self.btn_import_csv,
                  self.btn_export_csv):
            btns.addWidget(b)
        btns.addStretch(1)
        v.addLayout(btns)
        hint = QLabel("θJB: junction to board, θJC: junction to case top (datasheet thermal table; not θJA, which "
                      "already includes a test board). θCS + θSA: a heatsink on the part. Role 'heatsink': a heatsink "
                      "footprint (θSA only). Role 'fixed': pads held at a temperature (cold plate, chassis). "
                      "Tj max: checked against the junction temperature (the board's under the pads without θJB).")
        hint.setWordWrap(True)
        hint.setEnabled(False)
        v.addWidget(hint)

        self.btn_add_comp.clicked.connect(self._on_add_component)
        self.btn_add_tree.clicked.connect(self._on_add_power_tree)
        self.btn_remove_comp.clicked.connect(self._on_remove_component)
        self.btn_import_csv.clicked.connect(self._on_import_csv)
        self.btn_export_csv.clicked.connect(self._on_export_csv)
        self.tabs.insertTab(self.TAB_THERMAL, page, "Thermal")

    def _on_cooling_preset(self, index):
        if 0 <= index < len(COOLING_PRESETS):
            _l, top, bottom = COOLING_PRESETS[index]
            self.spin_h_top.setValue(top)
            self.spin_h_bottom.setValue(bottom)

    def add_component_row(self, comp: ComponentThermal, replace=False):
        """Add a row for comp (or, with replace, overwrite the row with the same reference)."""
        r = next((i for i in range(self.comp_table.rowCount()) if self.comp_table.item(i, 0).text() == comp.ref), None)
        if r is not None and not replace:
            return r
        if r is None:
            r = self.comp_table.rowCount()
            self.comp_table.insertRow(r)
        ref = QTableWidgetItem(comp.ref)
        ref.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        self.comp_table.setItem(r, 0, ref)
        role = QComboBox()
        role.addItems(ROLES)
        role.setCurrentText(comp.role or "component")
        self.comp_table.setCellWidget(r, COL_ROLE, role)
        load = QComboBox()
        for label, _v in LOAD_CHOICES:
            load.addItem(label)
        load.setCurrentIndex(next(i for i, (_l, v) in enumerate(LOAD_CHOICES) if v == comp.load_power))
        load.setToolTip("Only for loads of the power tree: does this part turn its V × I into heat? "
                        "default = the 'All loads' setting")
        self.comp_table.setCellWidget(r, COL_LOAD, load)
        for c, name in NUMERIC_COLS:
            val = getattr(comp, name)
            self.comp_table.setItem(r, c, QTableWidgetItem("" if val is None else f"{val:g}"))
        return r

    def components(self):
        out = []
        for r in range(self.comp_table.rowCount()):
            c = ComponentThermal(self.comp_table.item(r, 0).text())
            c.role = self.comp_table.cellWidget(r, COL_ROLE).currentText()
            c.load_power = LOAD_CHOICES[self.comp_table.cellWidget(r, COL_LOAD).currentIndex()][1]
            for col, name in NUMERIC_COLS:
                it = self.comp_table.item(r, col)
                setattr(c, name, _num(it.text() if it else ""))
            out.append(c)
        return out

    def import_csv(self, path):
        with open(path, "r", encoding="utf-8-sig", newline="") as f:
            comps = components_from_csv(f.read())
        for c in comps:
            self.add_component_row(c, replace=True)
        return len(comps)

    def export_csv(self, path):
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(components_to_csv(self.components()))

    def _csv_dir(self):
        return str(getattr(self.project, "path", "") or "")

    def _on_import_csv(self):
        path, _f = QFileDialog.getOpenFileName(self, "Import component thermal data", self._csv_dir(),
                                               "CSV files (*.csv *.txt);;All files (*)")
        if not path:
            return
        try:
            n = self.import_csv(path)
            self.log(f"Imported {n} components from {path}")
        except (OSError, ValueError) as e:
            QMessageBox.warning(self, "KiBSim", f"Could not import {path}:\n{e}")

    def _on_export_csv(self):
        path, _f = QFileDialog.getSaveFileName(self, "Export component thermal data", self._csv_dir(),
                                               "CSV files (*.csv)")
        if not path:
            return
        try:
            self.export_csv(path)
            self.log(f"Exported {self.comp_table.rowCount()} components to {path}")
        except OSError as e:
            QMessageBox.warning(self, "KiBSim", f"Could not write {path}:\n{e}")

    def _on_add_component(self):
        ref, ok = QInputDialog.getText(self, "Add component", "Reference (e.g. U3, HS1):")
        if ok and ref.strip():
            self.add_component_row(ComponentThermal(ref.strip()))

    def _on_add_power_tree(self):
        refs = []
        for rail in self.power_tree.rails:
            for reg in rail.child_regulators:
                refs.append(reg.input_ref_des or reg.output_ref_des)
            for load in rail.loads:
                refs.append(load.component_ref.ref_des)
        for ref in dict.fromkeys(r for r in refs if r):
            self.add_component_row(ComponentThermal(ref))

    def _on_remove_component(self):
        for r in sorted({i.row() for i in self.comp_table.selectedIndexes()}, reverse=True):
            self.comp_table.removeRow(r)

    # -- settings ----------------------------------------------------------------

    def thermal_settings(self) -> ThermalSettings:
        return ThermalSettings(
            ambient_c=self.spin_ambient.value(), h_conv_top=self.spin_h_top.value(),
            h_conv_bottom=self.spin_h_bottom.value(), eps_mask=self.spin_eps_mask.value(),
            eps_copper=None if self.chk_eps_auto.isChecked() else self.spin_eps_cu.value(),
            k_dielectric_xy=self.spin_k_xy.value(), k_dielectric_z=self.spin_k_z.value(),
            k_mask=self.spin_k_mask.value(), paste_thickness_mm=self.spin_paste_um.value() / 1000.0,
            k_paste=self.spin_k_paste.value(),
            grid_mm=self.spin_grid_th.value(), coupling=self.chk_coupling.isChecked(),
            loads_dissipate_default=self.chk_loads.isChecked())

    def dc_settings(self):
        """Saved with the power tree: the DC section and this window's thermal section."""
        out = super().dc_settings()
        out["thermal"] = {"settings": self.thermal_settings().to_dict(),
                          "cooling_preset": self.combo_cooling.currentText(),
                          "components": [c.to_dict() for c in self.components()]}
        return out

    def apply_settings(self, sections):
        super().apply_settings(sections)
        th = (sections or {}).get("thermal", {})
        s = ThermalSettings.from_dict(th.get("settings", {}))
        preset = th.get("cooling_preset")
        if preset and self.combo_cooling.findText(preset) >= 0:
            self.combo_cooling.blockSignals(True)
            self.combo_cooling.setCurrentText(preset)
            self.combo_cooling.blockSignals(False)
        self.spin_ambient.setValue(s.ambient_c)
        self.spin_h_top.setValue(s.h_conv_top)
        self.spin_h_bottom.setValue(s.h_conv_bottom)
        self.spin_eps_mask.setValue(s.eps_mask)
        self.chk_eps_auto.setChecked(s.eps_copper is None)
        if s.eps_copper is not None:
            self.spin_eps_cu.setValue(s.eps_copper)
        self.spin_k_xy.setValue(s.k_dielectric_xy)
        self.spin_k_z.setValue(s.k_dielectric_z)
        self.spin_k_mask.setValue(s.k_mask)
        self.spin_paste_um.setValue(s.paste_thickness_mm * 1000.0)
        self.spin_k_paste.setValue(s.k_paste)
        self.spin_grid_th.setValue(s.grid_mm)
        self.chk_coupling.setChecked(s.coupling)
        self.chk_loads.setChecked(s.loads_dissipate_default)
        self.comp_table.setRowCount(0)
        for d in th.get("components", []):
            try:
                self.add_component_row(ComponentThermal.from_dict(d))
            except TypeError:
                continue

    # -- run ---------------------------------------------------------------------

    def _run_target(self):
        if getattr(self, "_test_target", False):
            return self.simulation_target
        if not self.confirm_completeness():
            return False
        return partial(run_thermal, settings=self.thermal_settings().to_dict(),
                       components=[c.to_dict() for c in self.components()])

    def completeness_report(self):
        """The completeness check on the current board, power tree and component table (None: no board)."""
        if self.board is None:
            return None
        from kibsim.thermal.board import read_footprints
        from kibsim.thermal.completeness import check_completeness
        from kibsim.thermal.coupled import component_powers, merge_components
        try:
            pad_nets, fields = read_footprints(self.board)
        except Exception as e:
            self.log(f"WARNING: Could not read the footprints for the completeness check: {e}")
            return None
        comps = merge_components(fields, self.components())
        s = self.thermal_settings()
        auto = component_powers(self.power_tree.rails, s.loads_dissipate_default,
                                {r: c.load_power for r, c in comps.items() if c.load_power is not None})
        return check_completeness(self.power_tree.rails, pad_nets, comps, computed_refs=set(auto))

    def confirm_completeness(self):
        """Before a run: list missing heat sources; Edit components / Run anyway / Cancel."""
        report = self.completeness_report()
        if report is None or report.complete:
            return True
        from PySide6.QtWidgets import QMessageBox
        lines = "\n".join(f"• {f.text}" for f in report.findings)
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Incomplete heat sources")
        box.setText("The simulation would leave out heat that is probably there:")
        box.setInformativeText(lines + "\n\nThe results would look complete without it. Enter the missing "
                               "powers (0 W if negligible) in the Thermal tab, or run anyway.")
        edit = box.addButton("Edit components", QMessageBox.ButtonRole.AcceptRole)
        run = box.addButton("Run anyway", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(edit)
        box.exec()
        clicked = box.clickedButton()
        if clicked is run:
            self.log("Running with incomplete heat sources (confirmed): "
                     + "; ".join(f.text for f in report.findings))
            return True
        if clicked is edit:
            for ref in report.flagged_refs:
                self.add_component_row(ComponentThermal(ref))
            self.tabs.setCurrentIndex(self.TAB_THERMAL)
        return False

    def _on_sim_failed(self, exc, tb):
        from kibsim.ui.main_window import ThermalSetupError
        if isinstance(exc, ThermalSetupError):
            self.lbl_timing.setText("Failed")
            self.log(f"ERROR: The temperature simulation could not be run: {exc}")
            self.log(tb)
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.critical(self, "Electro-thermal simulation failed",
                                 f"The temperature simulation could not be run:\n\n{exc}")
            return
        super()._on_sim_failed(exc, tb)

    # -- results -----------------------------------------------------------------

    def _update_results_ui(self):
        """Temperatures of the whole board only (the DC drops are the DC window's business:
        its advanced option couples them with the temperature)."""
        res = self.system_result
        from kibsim.thermal.completeness import CompletenessReport
        banner = CompletenessReport(list(getattr(res, "findings", []))).banner_text()
        self.banner.setText(banner)
        self.banner.setVisible(bool(banner))
        self.result_text.setPlainText(self.thermal_summary(res))
        self._clear_results_tabs()
        self.results_tabs.addTab(_LazyRailPage(lambda: TemperatureView(
            res, silk_visible=self.chk_silk.isChecked(), mask_visible=self.chk_mask.isChecked())), "Temperature")
        self.results_tabs.setCurrentIndex(0)
        self._build_rail_tab(0)
        self.tabs.setCurrentIndex(self.TAB_RESULTS)

    def thermal_summary(self, res):
        layer_name = (res.stackup or {}).get("copper", {}).get(res.t_max_at[0], {}).get("name", "") if res.t_max_at else ""
        lines = ["Electro-thermal Results:", "========================",
                 f"Ambient {res.ambient_c:.1f} °C;  hottest {res.t_max:.1f} °C"
                 + (f" on {layer_name} at ({res.t_max_at[1]:.1f}, {res.t_max_at[2]:.1f}) mm" if res.t_max_at else ""),
                 f"Heat: copper {sum(res.joule_w.values()):.3f} W, components {res.component_w:.3f} W; "
                 f"to the air {res.to_air_w:.3f} W",
                 f"Exposed copper emissivity {res.eps_copper:.2f} (finish '{res.finish or 'unknown'}'); "
                 f"stackup from the {res.stack_source or 'KiCad API'}"]
        if len(res.history) > 1:
            lines.append("Coupling: T max per iteration " + ", ".join(f"{t:.2f}" for t in res.history) + " °C"
                         + ("" if res.converged else "  (not converged)"))
        for w in res.warnings:         # incl. the power tree's (they affect the copper heat)
            lines.append(f"WARNING: {w}" if not w.startswith("WARNING") else w)
        lines.append("")
        lines.extend(heat_source_lines(res))
        if res.components:
            lines.append("")
            lines.extend(limit_lines(res.components))
            lines.append("")
            lines.append("Components:")
            for c in sorted(res.components, key=lambda c: -(c.checked_temperature or 0)):
                parts = [f"  {c.ref:<8} {c.power_w:7.3f} W ({c.origin})"]
                if c.t_board is not None:
                    parts.append(f"board {c.t_board:6.1f} °C")
                if c.t_junction is not None:
                    parts.append(f"junction {c.t_junction:6.1f} °C")
                if c.tj_max is not None and c.margin_c is not None:
                    parts.append(f"Tj max {c.tj_max:g} °C: {'OVER by' if c.margin_c < 0 else 'margin'} "
                                 f"{abs(c.margin_c):.1f} °C")
                if c.note:
                    parts.append(c.note)
                lines.append("   ".join(parts))
        return "\n".join(lines) + "\n"

    def _on_sim_succeeded(self, result):
        super()._on_sim_succeeded(result)
        for c in getattr(result, "components", []):
            if c.status == "over":
                self.log(f"WARNING: {c.ref} at {c.checked_temperature:.1f} °C ({c.checked_basis}) is above its "
                         f"Tj max {c.tj_max:g} °C")


def limit_lines(components):
    """Pass/fail list against each component's Tj max (junction temperature, else the board's)."""
    over = [c for c in components if c.status == "over"]
    ok = [c for c in components if c.status == "ok"]
    none = [c for c in components if c.status == "no limit"]
    lines = [f"Temperature limits: {len(over)} over, {len(ok)} within, {len(none)} without Tj max"]
    for c in sorted(over, key=lambda c: c.margin_c):
        lines.append(f"  OVER    {c.ref:<8} {c.checked_temperature:6.1f} °C ({c.checked_basis}) > Tj max {c.tj_max:g} °C "
                     f"by {-c.margin_c:.1f} °C")
    for c in sorted(ok, key=lambda c: c.margin_c):
        lines.append(f"  ok      {c.ref:<8} {c.checked_temperature:6.1f} °C ({c.checked_basis}), Tj max {c.tj_max:g} °C, "
                     f"margin {c.margin_c:.1f} °C")
    if none:
        lines.append("  no Tj max: " + ", ".join(c.ref for c in none))
    return lines


def heat_source_lines(res):
    """Every heat source of the run, what was not counted, and what is missing."""
    lines = ["Heat sources:"]
    copper = {n: w for n, w in (res.joule_w or {}).items()}
    lines.append("  Copper (I²R): " + (", ".join(f"{n} {w:.3f} W" for n, w in sorted(copper.items(), key=lambda kv: -kv[1]))
                                       or "none (no power tree current)"))
    comps = [c for c in getattr(res, "components", []) if c.power_w]
    lines.append("  Components: " + (", ".join(f"{c.ref} {c.power_w:.3g} W ({c.origin})"
                                               for c in sorted(comps, key=lambda c: -c.power_w)) or "none"))
    total = sum(copper.values()) + sum(c.power_w for c in comps)
    lines.append(f"  Total: {total:.3f} W")
    passed = getattr(res, "passed_on_w", {}) or {}
    if passed:
        lines.append("  Not counted as heat (loads passing their power on): "
                     + ", ".join(f"{r} {w:.3g} W" for r, w in sorted(passed.items())))
    findings = list(getattr(res, "findings", []))
    if findings:
        lines.append("  MISSING – incomplete heat sources:")
        lines.extend(f"    - {f.text}" for f in findings)
    else:
        lines.append("  Completeness check: no missing heat source found.")
    return lines
