from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel,
    QLineEdit, QListWidget, QMessageBox, QPushButton, QSplitter, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from kibsim.core.auto_loads import ComponentOnRail, classify, is_ground
from kibsim.core.config_manager import load_config, load_sections, save_config
from kibsim.core.models import ComponentRef, PowerRail, UnifiedLoad, UnifiedSource, VoltageRegulator
from kibsim.core.return_path import default_return_net, fill_return_pins, ground_nets

NO_RETURN = "(none)"
CONFIG_SUFFIX = ".kibsim.json"       # <project>.kibsim.json next to the .kicad_pro
OLD_CONFIG_SUFFIX = ".kipida.json"   # written by Ki-PIDA before the rename: still read
from kibsim.kicad.discovery import NetDiscoverer
from kibsim.ui.auto_loads_dialog import AutoLoadsDialog
from kibsim.ui.component_selector import ComponentSelectorDialog, pad_name
from kibsim.ui.regulator_dialog import RegulatorDialog


class NetSelectionDialog(QDialog):
    def __init__(self, parent, nets):
        super().__init__(parent)
        self.setWindowTitle("Select Net")
        self.resize(300, 400)

        layout = QVBoxLayout(self)
        self.lb = QListWidget()
        self.lb.addItems(sorted(nets))
        self.lb.itemDoubleClicked.connect(lambda _item: self.accept())
        layout.addWidget(self.lb)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def get_selected_net(self):
        item = self.lb.currentItem()
        return item.text() if item else None


def _rail_label(rail: PowerRail) -> str:
    return f"{rail.net_name} ({rail.nominal_voltage}V)" if rail.nominal_voltage else rail.net_name


class PowerTreePanel(QWidget):
    """Rail list (left) and the selected rail's sources/loads/regulators (right)."""

    def __init__(self, board, project=None, log_callback=None, parent=None):
        super().__init__(parent)
        self.board = board
        self.project = project
        self.log_callback = log_callback
        self.discoverer = NetDiscoverer(board, log_callback=log_callback)

        self.rails = []  # List[PowerRail]
        self.active_rail = None
        self.default_ic_current = 0.010  # A, for auto-added IC loads (remembered between uses)
        self._nets = None                # all net names on the board (read once)
        # Settings of the simulation window saved in the same config file (set by the window):
        # get_settings() -> {"dc": {...}}, apply_settings(sections) restores them
        self.get_settings = None
        self.apply_settings = None
        self._pads_cache = {}            # net -> {ref: [pad names on that net]}

        self._init_ui()

    def log(self, msg):
        if self.log_callback:
            self.log_callback(msg)
        else:
            print(msg)

    # -- layout -------------------------------------------------------------

    def _init_ui(self):
        main = QVBoxLayout(self)
        main.setContentsMargins(0, 0, 0, 0)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        main.addWidget(splitter)

        # Left: rail list
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.addWidget(QLabel("Detected Power Rails"))
        self.rail_list = QListWidget()
        lv.addWidget(self.rail_list, 1)
        self.btn_add_rail = QPushButton("Add Manual Net")
        lv.addWidget(self.btn_add_rail)
        h_cfg = QHBoxLayout()
        self.btn_save_config = QPushButton("Save Config")
        self.btn_save_config.setToolTip("Save the power tree and settings to <project>.kibsim.json (Ctrl+S)")
        self.btn_load_config = QPushButton("Load Config")
        h_cfg.addWidget(self.btn_save_config)
        h_cfg.addWidget(self.btn_load_config)
        lv.addLayout(h_cfg)
        splitter.addWidget(left)

        # Right: details
        self.detail_panel = QWidget()
        dv = QVBoxLayout(self.detail_panel)
        dv.setContentsMargins(0, 0, 0, 0)

        props = QGroupBox("Rail Properties")
        form = QFormLayout(props)
        self.txt_voltage = QLineEdit()
        form.addRow("Nominal Voltage (V):", self.txt_voltage)
        self.cmb_return = QComboBox()
        self.cmb_return.setToolTip("Net this rail's current returns on (e.g. GND). It is simulated too, and each "
                                   "load's voltage is measured against its own return pins. (none): voltages "
                                   "absolute, no return path.")
        form.addRow("Return Net:", self.cmb_return)
        dv.addWidget(props)

        self.comp_list = QTreeWidget()
        self.comp_list.setHeaderLabels(["Role", "Ref", "Value", "Pads"])
        self.comp_list.setRootIsDecorated(False)
        self.comp_list.setUniformRowHeights(True)
        for col, width in enumerate((160, 120, 80, 100)):
            self.comp_list.setColumnWidth(col, width)
        dv.addWidget(self.comp_list, 1)

        h_act = QHBoxLayout()
        self.btn_add_src = QPushButton("+ Source")
        self.btn_add_load = QPushButton("+ Load")
        self.btn_auto_loads = QPushButton("Auto-add loads…")
        self.btn_auto_loads.setToolTip("Propose loads for every component on this rail that is not yet "
                                       "a source, load or regulator, and review them before adding")
        self.btn_add_reg = QPushButton("+ Regulator")
        self.btn_add_series = QPushButton("+ Series")
        self.btn_add_series.setToolTip("Add a part the rail's return current passes through: a low-side MOSFET "
                                       "switch, a shunt, a fuse (two nets and a resistance)")
        self.btn_del_comp = QPushButton("- Remove")
        for b in (self.btn_add_src, self.btn_add_load, self.btn_auto_loads, self.btn_add_reg, self.btn_add_series,
                  self.btn_del_comp):
            h_act.addWidget(b)
        h_act.addStretch(1)
        dv.addLayout(h_act)

        self.detail_panel.setEnabled(False)  # until a rail is selected
        splitter.addWidget(self.detail_panel)
        splitter.setSizes([200, 600])

        self.btn_add_rail.clicked.connect(self.on_add_rail)
        self.btn_save_config.clicked.connect(self.on_save_config)
        self.btn_load_config.clicked.connect(self.on_load_config)
        self.rail_list.currentRowChanged.connect(self.on_rail_select)
        self.txt_voltage.textEdited.connect(self.on_voltage_change)  # user edits only
        self.cmb_return.activated.connect(lambda _i: self.on_return_net_change(self.cmb_return.currentText()))

        self.btn_add_src.clicked.connect(lambda: self.on_add_component("SOURCE"))
        self.btn_add_load.clicked.connect(lambda: self.on_add_component("LOAD"))
        self.btn_auto_loads.clicked.connect(self.on_auto_add_loads)
        self.btn_add_reg.clicked.connect(self.on_add_regulator)
        self.btn_add_series.clicked.connect(self.on_add_series)
        self.btn_del_comp.clicked.connect(self.on_del_component)
        self.comp_list.itemActivated.connect(lambda _item, _col: self.on_edit_component())

    def _populate_rail_list(self, select_row=0):
        with QSignalBlocker(self.rail_list):
            self.rail_list.clear()
            self.rail_list.addItems([_rail_label(r) for r in self.rails])
            if self.rails:
                self.rail_list.setCurrentRow(select_row)
        self.on_rail_select(self.rail_list.currentRow())

    # -- rails --------------------------------------------------------------

    def auto_scan(self):
        """Load the project config if present, otherwise scan the board."""
        config_path = self._existing_config_path()
        if config_path:
            try:
                self.rails = load_config(str(config_path))
                self.log(f"Loaded configuration from {config_path.name} ({len(self.rails)} rails)")
                self._apply_sections(config_path)
            except Exception as e:
                self.log(f"Failed to load config: {e}. Running auto-scan instead.")
                self.rails = self.discoverer.discover_power_nets()
                self.log(f"Scan complete. Discovered {len(self.rails)} power rail candidates.")
        if config_path and not self.rails:
            # e.g. a file written by another simulation (Trace Impedance) before any power tree
            self.log("The configuration has no power rails: scanning the board.")
        if not config_path or not self.rails:
            self.rails = self.discoverer.discover_power_nets()
            self.log(f"Scan complete. Discovered {len(self.rails)} power rail candidates.")
            for rail in self.rails:
                self._set_default_return_net(rail)
        self._populate_rail_list(0)

    # -- return path --------------------------------------------------------

    def _all_nets(self):
        if self._nets is None:
            try:
                self._nets = sorted(n for n in self.discoverer.get_all_net_names() if n)
            except Exception as e:
                self.log(f"Could not list the board's nets: {e}")
                self._nets = []
        return self._nets

    def _pads_on(self, net):
        """{ref: [pad names]} of every component with pads on `net` (cached)."""
        if not net:
            return {}
        if net not in self._pads_cache:
            comps = self.discoverer.get_components_on_net(net)
            self._pads_cache[net] = {ref: [n for n in (pad_name(p) for p in pads) if n]
                                     for ref, pads in comps.items()}
        return self._pads_cache[net]

    def _return_net_for(self, rail_name):
        rail = self._find_rail(rail_name)
        return rail.return_net_name if rail else ""

    def _set_default_return_net(self, rail):
        """New rails: return on the board's ground net (not for ground / 0 V rails themselves)."""
        if rail.return_net_name or is_ground(rail.net_name) or not rail.nominal_voltage:
            return
        rail.return_net_name = default_return_net(self._all_nets())
        if rail.return_net_name:
            fill_return_pins(rail, self.rails, self._pads_on(rail.return_net_name))

    def _populate_return_combo(self):
        rail = self.active_rail
        nets = self._all_nets()
        grounds = ground_nets(nets)
        others = [n for n in nets if n not in grounds and n != rail.net_name]
        with QSignalBlocker(self.cmb_return):
            self.cmb_return.clear()
            self.cmb_return.addItems([NO_RETURN] + grounds + others)
            if rail.return_net_name and self.cmb_return.findText(rail.return_net_name) < 0:
                self.cmb_return.addItem(rail.return_net_name)    # e.g. a net not on this board
            self.cmb_return.setCurrentText(rail.return_net_name or NO_RETURN)

    def on_return_net_change(self, text):
        if not self.active_rail:
            return
        net = "" if text == NO_RETURN else text
        rail = self.active_rail
        if net == rail.return_net_name:
            return
        # Pins on the old return net are meaningless on the new one
        for item in list(rail.sources) + list(rail.loads):
            item.return_pad_names = []
        for owner in self.rails:
            for reg in owner.child_regulators:
                if reg.output_rail_name == rail.net_name:
                    reg.gnd_ref_des, reg.gnd_pad_names = "", []
        rail.return_net_name = net
        if net:
            n = fill_return_pins(rail, self.rails, self._pads_on(net))
            self.log(f"{rail.net_name}: return net {net}, return pins found for {n} source(s)/load(s)/regulator(s)")
        else:
            self.log(f"{rail.net_name}: no return net (voltages absolute)")
        self.refresh_comp_list()

    def on_add_rail(self):
        existing = {r.net_name for r in self.rails}
        all_nets = self.discoverer.get_all_net_names()
        self.log(f"Found {len(all_nets)} total nets on board.")
        candidates = [n for n in all_nets if n and n not in existing]

        dlg = NetSelectionDialog(self, candidates)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            net_name = dlg.get_selected_net()
            if net_name:
                rail = PowerRail(net_name=net_name)
                v = self.discoverer._estimate_voltage(net_name)
                if v:
                    rail.nominal_voltage = v
                self._set_default_return_net(rail)
                self.rails.append(rail)
                self._populate_rail_list(len(self.rails) - 1)
        dlg.deleteLater()

    def on_rail_select(self, idx):
        if idx is None or idx < 0 or idx >= len(self.rails):
            self.active_rail = None
            self.detail_panel.setEnabled(False)
            self.comp_list.clear()
            return
        self.active_rail = self.rails[idx]
        self.detail_panel.setEnabled(True)
        v = self.active_rail.nominal_voltage
        self.txt_voltage.setText(str(v) if v else "0.0")
        self._populate_return_combo()
        self.refresh_comp_list()

    def on_voltage_change(self, text):
        if not self.active_rail:
            return
        try:
            self.active_rail.nominal_voltage = float(text)
        except ValueError:
            pass

    # -- component list -----------------------------------------------------

    def _incoming_regulators(self):
        """(source_rail, regulator) pairs whose output feeds the active rail."""
        return [(r, reg) for r in self.rails if r is not self.active_rail
                for reg in r.child_regulators if reg.output_rail_name == self.active_rail.net_name]

    def refresh_comp_list(self):
        self.comp_list.clear()
        if not self.active_rail:
            return
        rows = []

        def pads(item):
            """'2', or '2 + 1 return' when it has return pins."""
            text = str(len(item.pad_names))
            return f"{text} + {len(item.return_pad_names)} return" if item.return_pad_names else text

        for s in self.active_rail.sources:
            rows.append(("SOURCE", s.component_ref.ref_des, "---", pads(s)))
        for l in self.active_rail.loads:
            ret = f" → {l.return_net}" if l.return_net else ""
            rows.append(("LOAD", l.component_ref.ref_des, f"{l.total_current} A", pads(l) + ret))
        for r in self.active_rail.child_regulators:
            rows.append((f"REG -> {r.output_rail_name}", r.name, "---", r.reg_type))
        for e in self.active_rail.series_elements:
            rows.append(("SERIES", e.name, f"{e.resistance_ohm * 1e3:g} mΩ", f"{e.from_net} → {e.to_net}"))
        for src_rail, reg in self._incoming_regulators():
            gnd = f" (GND {reg.gnd_ref_des}: {len(reg.gnd_pad_names)})" if reg.gnd_pad_names else ""
            rows.append((f"REG FROM {src_rail.net_name}", reg.name, "SOURCE", reg.reg_type + gnd))
        self.comp_list.addTopLevelItems([QTreeWidgetItem(list(row)) for row in rows])

    def _selected_row(self):
        items = self.comp_list.selectedItems()
        return self.comp_list.indexOfTopLevelItem(items[0]) if items else -1

    def _available_components(self, skip_source=None, skip_load=None):
        """Components on the active net with at least one pad not already used.

        skip_source/skip_load: index of the entry being edited (its pads count as free).
        Returns (all_components, available_components); all is {} if the net has none.
        """
        all_comps = self.discoverer.get_components_on_net(self.active_rail.net_name)
        used = set()
        for i, src in enumerate(self.active_rail.sources):
            if i != skip_source:
                used.update(f"{src.component_ref.ref_des}-{p}" for p in src.pad_names)
        for i, load in enumerate(self.active_rail.loads):
            if i != skip_load:
                used.update(f"{load.component_ref.ref_des}-{p}" for p in load.pad_names)
        available = {ref: pads for ref, pads in all_comps.items()
                     if any(f"{ref}-{pad_name(p)}" not in used for p in pads)}
        return all_comps, available

    def on_add_component(self, mode):
        if not self.active_rail:
            return
        all_comps, available = self._available_components()
        if not all_comps:
            QMessageBox.information(self, "KiBSim", "No components found on this net.")
            return
        if not available:
            QMessageBox.information(self, "KiBSim", "All components on this net have been assigned.")
            return

        dlg = self._selector("Select Component", available)
        dlg.set_mode(mode)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            ref_des, val, pads = dlg.get_selection()
            ref = ComponentRef(ref_des)
            ret = dlg.get_return_pads()
            if mode == "SOURCE":
                self.active_rail.add_source(UnifiedSource(ref, pads, return_pad_names=ret))
            else:
                self.active_rail.add_load(UnifiedLoad(ref, val, pads, return_pad_names=ret,
                                                      return_net=dlg.get_return_net()))
            self.refresh_comp_list()
        dlg.deleteLater()

    def _selector(self, title, available):
        """Component selector for the active rail, with return pins if it has a return net."""
        net = self.active_rail.return_net_name
        return ComponentSelectorDialog(self, title, self.active_rail.net_name, available,
                                       return_net=net, return_pads=self._pads_on(net),
                                       component_nets=lambda ref: self._footprint_nets().get(ref, {}))

    def _assigned_pads(self, rail):
        """'REF-PAD' strings already used on this rail by sources, loads or regulators."""
        used = set()
        for src in rail.sources:
            used.update(f"{src.component_ref.ref_des}-{p}" for p in src.pad_names)
        for load in rail.loads:
            used.update(f"{load.component_ref.ref_des}-{p}" for p in load.pad_names)
        for r in self.rails:
            for reg in r.child_regulators:
                if reg.input_rail_name == rail.net_name:
                    used.update(f"{reg.input_ref_des}-{p}" for p in reg.input_pad_names)
                if reg.output_rail_name == rail.net_name:
                    used.update(f"{reg.output_ref_des}-{p}" for p in reg.output_pad_names)
        return used

    def on_auto_add_loads(self):
        if not self.active_rail:
            return
        rail = self.active_rail
        if is_ground(rail.net_name) or not rail.nominal_voltage:
            QMessageBox.information(
                self, "Auto-add loads",
                f"{rail.net_name} is a ground / 0 V rail. Every component connects to it and its "
                "currents are return currents, so loads are not proposed automatically here.")
            return

        used = self._assigned_pads(rail)
        components = []
        for c in self.discoverer.get_component_details(rail.net_name):
            free = [p for p in c.rail_pads if f"{c.ref}-{p}" not in used]
            if free:
                components.append(ComponentOnRail(c.ref, c.value, free, c.other_nets))
        if not components:
            QMessageBox.information(self, "Auto-add loads",
                                    "Every component on this rail is already a source, load or regulator.")
            return

        proposals = classify(components, rail.nominal_voltage, self.default_ic_current)
        dlg = AutoLoadsDialog(self, rail.net_name, rail.nominal_voltage, proposals, self.default_ic_current)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.default_ic_current = dlg.spin_default.value()
            added = dlg.selected_loads()
            on_return = self._pads_on(rail.return_net_name)
            for ref, pads, amps in added:
                rail.add_load(UnifiedLoad(ComponentRef(ref), amps, pads,
                                          return_pad_names=list(on_return.get(ref, []))))
            total = sum(a for _r, _p, a in added)
            self.log(f"Auto-added {len(added)} load(s) on {rail.net_name}, total {total:.4g} A")
            self.refresh_comp_list()
        dlg.deleteLater()

    def on_edit_component(self):
        sel = self._selected_row()
        if sel == -1 or not self.active_rail:
            return
        n_src = len(self.active_rail.sources)
        n_load = len(self.active_rail.loads)
        n_reg = len(self.active_rail.child_regulators)

        n_ser = len(self.active_rail.series_elements)
        if sel < n_src:
            self._edit_source(sel)
        elif sel < n_src + n_load:
            self._edit_load(sel - n_src)
        elif sel < n_src + n_load + n_reg:
            reg = self.active_rail.child_regulators[sel - n_src - n_load]
            self._edit_regulator(reg, self.active_rail)
        elif sel < n_src + n_load + n_reg + n_ser:
            self._edit_series(sel - n_src - n_load - n_reg)
        else:
            incoming = self._incoming_regulators()
            idx = sel - n_src - n_load - n_reg - n_ser
            if idx >= len(incoming):
                QMessageBox.warning(self, "KiBSim", "Could not locate regulator.")
                return
            src_rail, reg = incoming[idx]
            self._edit_regulator(reg, src_rail)

    def _edit_source(self, idx):
        comp_obj = self.active_rail.sources[idx]
        all_comps, available = self._available_components(skip_source=idx)
        if not all_comps:
            QMessageBox.information(self, "KiBSim", "No components found on this net.")
            return
        dlg = self._selector("Edit Source", available)
        dlg.set_mode("SOURCE")
        dlg.prepopulate(comp_obj.component_ref.ref_des, 0.0, comp_obj.pad_names, comp_obj.return_pad_names)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            ref_des, _val, pads = dlg.get_selection()
            comp_obj.component_ref.ref_des = ref_des
            comp_obj.pad_names = pads
            comp_obj.return_pad_names = dlg.get_return_pads()
            self.refresh_comp_list()
        dlg.deleteLater()

    def _edit_load(self, idx):
        comp_obj = self.active_rail.loads[idx]
        all_comps, available = self._available_components(skip_load=idx)
        if not all_comps:
            QMessageBox.information(self, "KiBSim", "No components found on this net.")
            return
        dlg = self._selector("Edit Load", available)
        dlg.set_mode("LOAD")
        dlg.prepopulate(comp_obj.component_ref.ref_des, comp_obj.total_current, comp_obj.pad_names,
                        comp_obj.return_pad_names, return_net=comp_obj.return_net)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            ref_des, val, pads = dlg.get_selection()
            comp_obj.component_ref.ref_des = ref_des
            comp_obj.pad_names = pads
            comp_obj.total_current = val
            comp_obj.return_pad_names = dlg.get_return_pads()
            comp_obj.return_net = dlg.get_return_net()
            self.refresh_comp_list()
        dlg.deleteLater()

    def _footprint_nets(self):
        """{ref: {net: [pad names]}} of every footprint (cached; read from the board)."""
        if getattr(self, "_fp_nets", None) is None:
            self._fp_nets = {}
            if self.board is not None:
                try:
                    from kibsim.thermal.board import read_footprints
                    pad_nets, _fields = read_footprints(self.board)
                    for ref, pads in pad_nets.items():
                        nets = {}
                        for num, net in pads:
                            if net and num:
                                nets.setdefault(net, []).append(num)
                        self._fp_nets[ref] = nets
                except Exception as e:
                    self.log(f"Could not read the footprints' nets: {e}")
        return self._fp_nets

    def on_add_series(self):
        if not self.active_rail:
            return
        from kibsim.ui.series_element_dialog import SeriesElementDialog
        dlg = SeriesElementDialog(self, self._footprint_nets(), self.active_rail)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.active_rail.series_elements.append(dlg.get_element())
            self.refresh_comp_list()
        dlg.deleteLater()

    def _edit_series(self, idx):
        from kibsim.ui.series_element_dialog import SeriesElementDialog
        e = self.active_rail.series_elements[idx]
        dlg = SeriesElementDialog(self, self._footprint_nets(), self.active_rail, element=e)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.active_rail.series_elements[idx] = dlg.get_element()
            self.refresh_comp_list()
        dlg.deleteLater()

    def _find_rail(self, name):
        return next((r for r in self.rails if r.net_name == name), None)

    def _edit_regulator(self, reg, owner_rail):
        """Edit a regulator owned by owner_rail (its input rail)."""
        dlg = RegulatorDialog(self, "Edit Regulator", [r.net_name for r in self.rails], self.discoverer,
                              input_rail=reg.input_rail_name, output_rail=reg.output_rail_name,
                              return_net_for=self._return_net_for)
        dlg.prepopulate(reg)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            data = dlg.get_value()
            reg.name = data['name']
            reg.gnd_ref_des = data['gnd_ref_des']
            reg.gnd_pad_names = data['gnd_pads']
            reg.input_rail_name = data['input_rail']
            reg.input_ref_des = data['input_ref_des']
            reg.input_pad_names = data['input_pads']
            reg.output_rail_name = data['output_rail']
            reg.output_ref_des = data['output_ref_des']
            reg.output_pad_names = data['output_pads']
            reg.reg_type = data['type']
            reg.efficiency = data['efficiency']

            # Regulators are stored on their input rail: move it if that changed
            if data['input_rail'] != owner_rail.net_name:
                owner_rail.child_regulators.remove(reg)
                target = self._find_rail(data['input_rail'])
                if target:
                    target.add_child_regulator(reg)
                    self.log(f"Regulator moved to {target.net_name}")
            self.refresh_comp_list()
        dlg.deleteLater()

    def on_add_regulator(self):
        if not self.active_rail:
            return
        dlg = RegulatorDialog(self, "Add Regulator", [r.net_name for r in self.rails], self.discoverer,
                              input_rail=self.active_rail.net_name, return_net_for=self._return_net_for)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            data = dlg.get_value()
            reg = VoltageRegulator(
                name=data['name'],
                input_rail_name=data['input_rail'],
                input_ref_des=data['input_ref_des'],
                input_pad_names=data['input_pads'],
                output_rail_name=data['output_rail'],
                output_ref_des=data['output_ref_des'],
                output_pad_names=data['output_pads'],
                reg_type=data['type'],
                efficiency=data['efficiency'],
                gnd_ref_des=data['gnd_ref_des'],
                gnd_pad_names=data['gnd_pads'],
            )
            # The user may have changed the input rail in the dialog
            target = self._find_rail(data['input_rail'])
            if target:
                target.add_child_regulator(reg)
                self.refresh_comp_list()
                if target is not self.active_rail:
                    self.log(f"Regulator added to {target.net_name}")
            else:
                QMessageBox.critical(self, "KiBSim", "Error locating input rail.")
        dlg.deleteLater()

    def on_del_component(self):
        sel = self._selected_row()
        if sel == -1 or not self.active_rail:
            return
        n_src = len(self.active_rail.sources)
        n_load = len(self.active_rail.loads)
        n_reg = len(self.active_rail.child_regulators)
        if sel < n_src:
            self.active_rail.sources.pop(sel)
        elif sel < n_src + n_load:
            self.active_rail.loads.pop(sel - n_src)
        elif sel < n_src + n_load + n_reg:
            self.active_rail.child_regulators.pop(sel - n_src - n_load)
        elif sel < n_src + n_load + n_reg + len(self.active_rail.series_elements):
            self.active_rail.series_elements.pop(sel - n_src - n_load - n_reg)
        self.refresh_comp_list()

    # -- config persistence -------------------------------------------------

    def _get_config_path(self, suffix=CONFIG_SUFFIX):
        """<project dir>/<project name>.kibsim.json (where configs are saved), or None if unknown."""
        try:
            if self.project and hasattr(self.project, 'path') and hasattr(self.project, 'name'):
                return Path(self.project.path) / f"{self.project.name}{suffix}"

            # Fallback: derive from the board file name
            if hasattr(self.board, 'filename'):
                project_file = self.board.filename
            elif hasattr(self.board, 'get_filename'):
                project_file = self.board.get_filename()
            else:
                self.log("ERROR: Cannot determine project path - no project object and board has no filename attribute.")
                return None
            if not project_file:
                return None
            project_path = Path(project_file)
            return project_path.parent / f"{project_path.stem}{suffix}"
        except Exception as e:
            self.log(f"Error getting config path: {e}")
            return None

    def _existing_config_path(self):
        """The config to read: <project>.kibsim.json, else an older <project>.kipida.json
        (saved by Ki-PIDA before the rename; the next save writes .kibsim.json). None if neither."""
        new = self._get_config_path()
        if new and new.exists():
            return new
        old = self._get_config_path(OLD_CONFIG_SUFFIX)
        if old and old.exists():
            self.log(f"Reading the Ki-PIDA configuration {old.name}; saving will write {new.name}")
            return old
        return None

    def _apply_sections(self, config_path):
        """Hand the simulation settings in the config file (e.g. "dc") to the window."""
        if self.apply_settings:
            self.apply_settings(load_sections(str(config_path)))

    def on_save_config(self, quiet=False):
        """Save the power tree and the windows' settings. quiet (Ctrl+S): no success popup.
        Returns the path saved to, or None."""
        config_path = self._get_config_path()
        if not config_path:
            QMessageBox.critical(self, "Error", "Unable to determine project path. Cannot save config.")
            return None
        try:
            sections = self.get_settings() if self.get_settings else None
            save_config(self.rails, str(config_path), sections)
            self.log(f"Configuration saved to {config_path.name}")
            if not quiet:
                QMessageBox.information(self, "Success", f"Configuration saved successfully to:\n{config_path}")
            return config_path
        except Exception as e:
            self.log(f"Failed to save config: {e}")
            QMessageBox.critical(self, "Error", f"Failed to save configuration:\n{e}")
            return None

    def on_load_config(self):
        expected = self._get_config_path()
        if not expected:
            QMessageBox.critical(self, "Error", "Unable to determine project path. Cannot load config.")
            return
        config_path = self._existing_config_path()
        if config_path is None:
            QMessageBox.critical(self, "Error", f"Config file not found:\n{expected}")
            return
        try:
            self.rails = load_config(str(config_path))
            self.log(f"Loaded configuration from {config_path.name} ({len(self.rails)} rails)")
            self._apply_sections(config_path)
            self._populate_rail_list(0)
            QMessageBox.information(self, "Success", f"Configuration loaded successfully:\n{len(self.rails)} rails")
        except Exception as e:
            self.log(f"Failed to load config: {e}")
            QMessageBox.critical(self, "Error", f"Failed to load configuration:\n{e}")
