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
    QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QGroupBox, QHBoxLayout, QHeaderView, QInputDialog,
    QLabel, QPushButton, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from kibsim.thermal.coupled import run_thermal
from kibsim.thermal.model import ComponentThermal, ThermalSettings
from kibsim.ui.main_window import MainWindow, _LazyRailPage, window_title
from kibsim.ui.results_view import (
    VIEW_TAB_COLOR, LayerPlot, Rail3DView, drop_colormap, format_celsius, highlight_active_tab,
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
COMP_COLS = ["Ref", "Role", "Power (W)", "θJB (K/W)", "θJC (K/W)", "θCS (K/W)", "θSA (K/W)", "Fixed T (°C)"]
COMP_FIELDS = [None, "role", "power_w", "theta_jb", "theta_jc", "theta_cs", "theta_sa", "fixed_c"]


class TemperatureView(QTabWidget):
    """'3D View' plus one temperature map per copper layer (blue ambient ... red hottest)."""

    def __init__(self, result, parent=None):
        super().__init__(parent)
        highlight_active_tab(self, VIEW_TAB_COLOR)
        x0, y0, step = result.grid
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
                                  cmap=self.cmap, fmt=format_celsius, quantity=TEMPERATURE)
        self.addTab(self.view_3d, "3D View")
        self.layer_plots = []
        for lid in layer_order:
            plot = LayerPlot(grids[lid], names[lid], (lo, hi), outline=result.board_outline, cmap=self.cmap,
                             fmt=format_celsius, empty_text="outside the board", quantity=TEMPERATURE)
            self.layer_plots.append(plot)
            self.addTab(plot, names[lid])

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

    def __init__(self, board_adapter, project=None, parent=None):
        super().__init__(board_adapter, project=project, parent=parent)
        self.setWindowTitle(window_title(self.board_identity, "Electro-thermal"))
        self._init_thermal_tab()
        self.btn_run.setToolTip("Run the electro-thermal simulation (R)")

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
        self.chk_coupling = QCheckBox("Copper resistance follows the temperature (iterate with DC)")
        self.chk_coupling.setChecked(d.coupling)
        self.chk_loads = QCheckBox("Loads dissipate V × I in their footprint")
        self.chk_loads.setChecked(d.loads_dissipate)
        g.addRow("Dielectric k, in-plane:", self.spin_k_xy)
        g.addRow("Dielectric k, through:", self.spin_k_z)
        g.addRow("Thermal grid:", self.spin_grid_th)
        g.addRow(self.chk_coupling)
        g.addRow(self.chk_loads)
        row.addWidget(mat)
        v.addLayout(row)

        v.addWidget(QLabel("Components (empty cells use the footprint's Thermal_* fields, then the power tree: "
                           "regulator losses and load V × I):"))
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
        for b in (self.btn_add_comp, self.btn_add_tree, self.btn_remove_comp):
            btns.addWidget(b)
        btns.addStretch(1)
        v.addLayout(btns)
        hint = QLabel("θJB: junction to board, θJC: junction to case top (datasheet thermal table; not θJA, which "
                      "already includes a test board). θCS + θSA: a heatsink on the part. Role 'heatsink': a heatsink "
                      "footprint (θSA only). Role 'fixed': pads held at a temperature (cold plate, chassis).")
        hint.setWordWrap(True)
        hint.setEnabled(False)
        v.addWidget(hint)

        self.btn_add_comp.clicked.connect(self._on_add_component)
        self.btn_add_tree.clicked.connect(self._on_add_power_tree)
        self.btn_remove_comp.clicked.connect(self._on_remove_component)
        self.tabs.insertTab(self.TAB_THERMAL, page, "Thermal")

    def _on_cooling_preset(self, index):
        if 0 <= index < len(COOLING_PRESETS):
            _l, top, bottom = COOLING_PRESETS[index]
            self.spin_h_top.setValue(top)
            self.spin_h_bottom.setValue(bottom)

    def add_component_row(self, comp: ComponentThermal):
        for r in range(self.comp_table.rowCount()):
            if self.comp_table.item(r, 0).text() == comp.ref:
                return r
        r = self.comp_table.rowCount()
        self.comp_table.insertRow(r)
        ref = QTableWidgetItem(comp.ref)
        ref.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        self.comp_table.setItem(r, 0, ref)
        combo = QComboBox()
        combo.addItems(ROLES)
        combo.setCurrentText(comp.role or "component")
        self.comp_table.setCellWidget(r, 1, combo)
        for c, name in enumerate(COMP_FIELDS[2:], start=2):
            val = getattr(comp, name)
            self.comp_table.setItem(r, c, QTableWidgetItem("" if val is None else f"{val:g}"))
        return r

    def components(self):
        out = []
        for r in range(self.comp_table.rowCount()):
            c = ComponentThermal(self.comp_table.item(r, 0).text())
            c.role = self.comp_table.cellWidget(r, 1).currentText()
            for col, name in enumerate(COMP_FIELDS[2:], start=2):
                it = self.comp_table.item(r, col)
                setattr(c, name, _num(it.text() if it else ""))
            out.append(c)
        return out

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
            grid_mm=self.spin_grid_th.value(), coupling=self.chk_coupling.isChecked(),
            loads_dissipate=self.chk_loads.isChecked())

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
        self.spin_grid_th.setValue(s.grid_mm)
        self.chk_coupling.setChecked(s.coupling)
        self.chk_loads.setChecked(s.loads_dissipate)
        self.comp_table.setRowCount(0)
        for d in th.get("components", []):
            try:
                self.add_component_row(ComponentThermal.from_dict(d))
            except TypeError:
                continue

    # -- run ---------------------------------------------------------------------

    def on_run(self):
        if not getattr(self, "_test_target", False):
            self.simulation_target = partial(run_thermal, settings=self.thermal_settings().to_dict(),
                                             components=[c.to_dict() for c in self.components()])
        super().on_run()

    # -- results -----------------------------------------------------------------

    def _update_results_ui(self):
        res = self.system_result
        self.system_result = res.dc          # the DC part: summary and rail tabs as in DC Drop
        try:
            super()._update_results_ui()
        finally:
            self.system_result = res
        self.result_text.setPlainText(self.thermal_summary(res) + "\n" + self.result_text.toPlainText())
        page = _LazyRailPage(lambda: TemperatureView(res))
        self.results_tabs.insertTab(0, page, "Temperature")
        for i in range(self.results_tabs.count()):
            text = self.results_tabs.tabText(i).split(": ", 1)[-1]
            self.results_tabs.setTabText(i, f"{i + 1}: {text}" if i < 9 else text)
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
        for w in (w for w in res.warnings if w not in getattr(res.dc, "warnings", [])):   # DC ones: below
            lines.append(f"WARNING: {w}" if not w.startswith("WARNING") else w)
        if res.components:
            lines.append("")
            lines.append("Components:")
            for c in sorted(res.components, key=lambda c: -(c.t_junction or c.t_board or 0)):
                parts = [f"  {c.ref:<8} {c.power_w:7.3f} W ({c.origin})"]
                if c.t_board is not None:
                    parts.append(f"board {c.t_board:6.1f} °C")
                if c.t_junction is not None:
                    parts.append(f"junction {c.t_junction:6.1f} °C")
                if c.note:
                    parts.append(c.note)
                lines.append("   ".join(parts))
        return "\n".join(lines) + "\n"
