from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMessageBox, QVBoxLayout,
)


def pad_name(pad) -> str:
    """Pad number/name of a kipy pad object."""
    return str(getattr(pad, 'number', getattr(pad, 'name', '')) or '')


class ComponentSelectorDialog(QDialog):
    """Pick a component on a net (and its pads) to act as a source or load."""

    def __init__(self, parent, title, net_name, components, return_net="", return_pads=None,
                 component_nets=None):
        """return_net / return_pads ({ref: [pad names on the return net]}): show the return
        pins of the selected component (its pads on the rail's return net, e.g. GND).
        component_nets: ref -> {net: [pad names]} of every net of a component; with it, a load can
        return on another net than the rail's return net (e.g. a low-side switch's drain net)."""
        super().__init__(parent)
        self.setWindowTitle(title)
        self.net_name = net_name
        self.components = components  # { ref_des: [pad_objs] }
        self.return_net = return_net
        self.return_pads = return_pads or {}
        self.component_nets = component_nets
        self.mode = "LOAD"

        self._init_ui()
        self.resize(400, 600 if return_net else 500)

    def _init_ui(self):
        vbox = QVBoxLayout(self)

        self.lbl_instruction = QLabel("Select Component:")
        vbox.addWidget(self.lbl_instruction)

        self.lst_comps = QListWidget()
        self.lst_comps.setSortingEnabled(True)
        self.comp_map = {}
        if isinstance(self.components, dict):
            for ref, pads in self.components.items():
                self.lst_comps.addItem(ref)
                self.comp_map[ref] = pads
        else:  # legacy: list of objects
            for c in self.components:
                ref = getattr(c, 'ref_des', str(c))
                self.lst_comps.addItem(ref)
                self.comp_map[ref] = c
        vbox.addWidget(self.lst_comps, 2)

        h_val = QHBoxLayout()
        self.lbl_val = QLabel("Value:")
        self.txt_val = QLineEdit()
        h_val.addWidget(self.lbl_val)
        h_val.addWidget(self.txt_val, 1)
        vbox.addLayout(h_val)

        vbox.addWidget(QLabel("Select Pads:"))
        self.chk_all_pads = QCheckBox("Use all connected pads")
        self.chk_all_pads.setChecked(True)
        vbox.addWidget(self.chk_all_pads)

        self.pad_list = QListWidget()
        self.pad_list.setEnabled(False)  # enabled when "use all" is unchecked
        vbox.addWidget(self.pad_list, 1)

        # Return pins: the component's pads on the return net (where its current goes back)
        self.lbl_return = QLabel(f"Return pins on {self.return_net}:")
        self.lbl_return.setToolTip("Pads of this component on the rail's return net. The current goes back "
                                   "there, and the voltage is measured against them.")
        self.return_list = QListWidget()
        # Loads: the net the current returns on (default: the rail's return net)
        self.row_return_net = QHBoxLayout()
        self.lbl_return_net = QLabel("Return net:")
        self.cmb_return_net = QComboBox()
        self.cmb_return_net.setToolTip("Where this load's current goes back: the rail's return net, or another "
                                       "net of the component (e.g. the drain net of a low-side switch, which "
                                       "then needs a series element from that net to the return net).")
        self.row_return_net.addWidget(self.lbl_return_net)
        self.row_return_net.addWidget(self.cmb_return_net, 1)
        vbox.addLayout(self.row_return_net)
        vbox.addWidget(self.lbl_return)
        vbox.addWidget(self.return_list, 1)
        self.lbl_return.setVisible(bool(self.return_net))
        self.return_list.setVisible(bool(self.return_net))
        self._show_return_net(False)
        self.cmb_return_net.activated.connect(lambda _i: self._fill_return_list(self._selected_ref(), None))

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._on_ok)
        buttons.rejected.connect(self.reject)
        vbox.addWidget(buttons)

        self.lst_comps.currentRowChanged.connect(self.on_select)
        self.lst_comps.itemDoubleClicked.connect(lambda _item: self._on_ok())
        self.chk_all_pads.toggled.connect(lambda use_all: self.pad_list.setEnabled(not use_all))

    def set_mode(self, mode):
        self.mode = mode
        if mode == "SOURCE":
            self.lbl_instruction.setText("Select Component to use as Voltage Source:")
            # Voltage is set at rail level
            self.lbl_val.hide()
            self.txt_val.hide()
        else:
            self.lbl_instruction.setText("Select Component to use as Load:")
            self.lbl_val.setText("Current (A):")
            self.txt_val.setText("1.0")
            self.lbl_val.show()
            self.txt_val.show()
        self._show_return_net(mode == "LOAD" and self.component_nets is not None)

    def _show_return_net(self, on):
        self.lbl_return_net.setVisible(on)
        self.cmb_return_net.setVisible(on)
        if on:
            self.lbl_return.setVisible(True)
            self.return_list.setVisible(True)

    def _nets_of(self, ref):
        """{net: [pads]} of the component, other than the rail's own net."""
        if self.component_nets is None or not ref:
            return {}
        return {n: p for n, p in (self.component_nets(ref) or {}).items() if n and n != self.net_name}

    def _fill_return_net_combo(self, ref, current=None):
        self.cmb_return_net.clear()
        nets = self._nets_of(ref)
        choices = ([self.return_net] if self.return_net else []) + sorted(n for n in nets if n != self.return_net)
        self.cmb_return_net.addItems(choices)
        if current and self.cmb_return_net.findText(current) >= 0:
            self.cmb_return_net.setCurrentText(current)
        elif self.return_net and self.return_net in nets:
            self.cmb_return_net.setCurrentText(self.return_net)
        elif len(choices) > 1:
            self.cmb_return_net.setCurrentIndex(1)       # no pin on the return net: its other net

    def selected_return_net(self):
        if self.mode == "LOAD" and self.component_nets is not None and self.cmb_return_net.count():
            return self.cmb_return_net.currentText()
        return self.return_net

    def get_return_net(self):
        """The load's return net if it is not the rail's return net, else ""."""
        net = self.selected_return_net()
        return "" if net == self.return_net else net

    def _selected_ref(self):
        item = self.lst_comps.currentItem()
        return item.text() if item else None

    def _pad_names_of(self, ref):
        comp_data = self.comp_map.get(ref)
        pads = comp_data if isinstance(comp_data, list) else getattr(comp_data, 'pads', [])
        return [n for n in (pad_name(p) for p in pads) if n]

    def on_select(self, _row=None):
        """Refill the pad list for the selected component (all checked)."""
        self.pad_list.clear()
        ref = self._selected_ref()
        if not ref:
            return
        for name in self._pad_names_of(ref):
            item = QListWidgetItem(name)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
            self.pad_list.addItem(item)
        if self.component_nets is not None and self.mode == "LOAD":
            self._fill_return_net_combo(ref)
        self._fill_return_list(ref, None)

    def _fill_return_list(self, ref, checked):
        """Return pads of `ref` on the selected return net; all checked unless `checked` is given."""
        self.return_list.clear()
        net = self.selected_return_net()
        self.lbl_return.setText(f"Return pins on {net}:" if net else "Return pins:")
        pads = self.return_pads.get(ref, []) if net == self.return_net else self._nets_of(ref).get(net, [])
        for name in pads:
            item = QListWidgetItem(name)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            on = checked is None or name in checked
            item.setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
            self.return_list.addItem(item)

    def get_return_pads(self):
        """Checked return pins of the selected component ([] if no return net)."""
        return [self.return_list.item(i).text() for i in range(self.return_list.count())
                if self.return_list.item(i).checkState() == Qt.CheckState.Checked]

    def _on_ok(self):
        if not self._selected_ref():
            QMessageBox.warning(self, "Validation Error", "Please select a component.")
            return
        if self.mode == "LOAD":
            try:
                if float(self.txt_val.text()) < 0:
                    raise ValueError
            except ValueError:
                QMessageBox.warning(self, "Validation Error", "Current must be a number (A) >= 0.")
                return
        self.accept()

    def get_selection(self):
        """Returns (ref_des, value, [pad_names])."""
        ref = self._selected_ref()
        if not ref:
            return None, 0.0, []

        # Use mode, not widget visibility: widgets report hidden once the dialog closes
        val = 0.0
        if self.mode == "LOAD":
            try:
                val = float(self.txt_val.text())
            except ValueError:
                val = 0.0

        if self.chk_all_pads.isChecked():
            pads = self._pad_names_of(ref)
        else:
            pads = [self.pad_list.item(i).text() for i in range(self.pad_list.count())
                    if self.pad_list.item(i).checkState() == Qt.CheckState.Checked]
        return ref, val, pads

    def prepopulate(self, ref_des, value, pads, return_pads=None, return_net=""):
        """Pre-set the dialog state for editing (return_pads None: all checked)."""
        matches = self.lst_comps.findItems(ref_des, Qt.MatchFlag.MatchExactly)
        if not matches:
            return
        self.lst_comps.setCurrentItem(matches[0])  # triggers on_select -> pad list
        if return_net and self.component_nets is not None:
            self._fill_return_net_combo(ref_des, return_net)
            self._fill_return_list(ref_des, return_pads or None)
        if return_pads:
            self._fill_return_list(ref_des, return_pads)

        if self.mode == "LOAD":
            self.txt_val.setText(str(value))

        all_comp_pads = [self.pad_list.item(i).text() for i in range(self.pad_list.count())]
        if set(all_comp_pads) == set(pads):
            self.chk_all_pads.setChecked(True)
        else:
            self.chk_all_pads.setChecked(False)
            for i in range(self.pad_list.count()):
                item = self.pad_list.item(i)
                item.setCheckState(Qt.CheckState.Checked if item.text() in pads else Qt.CheckState.Unchecked)
