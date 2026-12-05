"""Dialog: add / edit a series element of a rail (low-side switch, shunt, fuse...).

The part is picked from every footprint with pads on at least two nets; then the net the
current enters on (e.g. the MOSFET's drain), the net it leaves on towards the return net
(e.g. its source pins on GND), the pads on each side, the resistance and its temperature
coefficient.
"""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMessageBox, QVBoxLayout,
)

from kibsim.core.models import SeriesElement


class SeriesElementDialog(QDialog):
    def __init__(self, parent, footprint_nets, rail, element=None):
        """footprint_nets: {ref: {net: [pads]}}; rail: the PowerRail; element: to edit, or None."""
        super().__init__(parent)
        self.setWindowTitle("Edit Series Element" if element else "Add Series Element")
        self.rail = rail
        self.parts = {ref: {n: p for n, p in nets.items() if n} for ref, nets in footprint_nets.items()}
        self.parts = {ref: nets for ref, nets in self.parts.items() if len(nets) >= 2}
        self._init_ui()
        self.resize(460, 620)
        if element is not None:
            self._prepopulate(element)

    def _init_ui(self):
        v = QVBoxLayout(self)
        v.addWidget(QLabel("A part the rail's return current passes through: a low-side MOSFET switch, a shunt, a fuse.\n"
                           "The current enters on the 'from' net (e.g. the drain) and leaves on the 'to' net (e.g. the "
                           "source pins on GND), towards the rail's return net."))
        self.txt_filter = QLineEdit()
        self.txt_filter.setPlaceholderText("Filter parts...")
        v.addWidget(self.txt_filter)
        self.lst = QListWidget()
        self.lst.setSortingEnabled(True)
        for ref in self.parts:
            self.lst.addItem(ref)
        v.addWidget(self.lst, 2)

        form = QFormLayout()
        self.txt_name = QLineEdit()
        self.cmb_from = QComboBox()
        self.cmb_to = QComboBox()
        self.spin_r = QDoubleSpinBox()
        self.spin_r.setDecimals(3)
        self.spin_r.setRange(0.0, 1e6)
        self.spin_r.setSuffix(" mΩ")
        self.spin_r.setToolTip("Resistance at 25 °C: R_DS(on) of a MOSFET (at its gate voltage), a shunt's value...")
        self.spin_tc = QDoubleSpinBox()
        self.spin_tc.setDecimals(3)
        self.spin_tc.setRange(-5.0, 5.0)
        self.spin_tc.setSingleStep(0.05)
        self.spin_tc.setSuffix(" %/K")
        self.spin_tc.setToolTip("Resistance change per kelvin from 25 °C. A MOSFET's R_DS(on) typically rises "
                                "~0.4-0.6 %/K (about 1.5x at 125 °C: 0.5 %/K); a metal shunt ~0. Used by the "
                                "electro-thermal simulation.")
        form.addRow("Name:", self.txt_name)
        form.addRow("From net (current enters):", self.cmb_from)
        form.addRow("To net (towards the return net):", self.cmb_to)
        form.addRow("Resistance:", self.spin_r)
        form.addRow("Temperature coefficient:", self.spin_tc)
        v.addLayout(form)

        pads = QHBoxLayout()
        self.lst_from = QListWidget()
        self.lst_to = QListWidget()
        left, right = QVBoxLayout(), QVBoxLayout()
        self.lbl_from = QLabel("Pads (from):")
        self.lbl_to = QLabel("Pads (to):")
        left.addWidget(self.lbl_from)
        left.addWidget(self.lst_from)
        right.addWidget(self.lbl_to)
        right.addWidget(self.lst_to)
        pads.addLayout(left)
        pads.addLayout(right)
        v.addLayout(pads, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._on_ok)
        buttons.rejected.connect(self.reject)
        v.addWidget(buttons)

        self.txt_filter.textChanged.connect(self._filter)
        self.lst.currentItemChanged.connect(lambda *_: self._on_part())
        self.cmb_from.currentIndexChanged.connect(lambda *_: self._fill_pads(self.cmb_from, self.lst_from))
        self.cmb_to.currentIndexChanged.connect(lambda *_: self._fill_pads(self.cmb_to, self.lst_to))

    def _filter(self, text):
        t = text.strip().lower()
        for i in range(self.lst.count()):
            it = self.lst.item(i)
            it.setHidden(bool(t) and t not in it.text().lower())

    def ref(self):
        it = self.lst.currentItem()
        return it.text() if it else None

    def _on_part(self):
        ref = self.ref()
        nets = sorted(self.parts.get(ref, {}))
        if not self.txt_name.text() or self.txt_name.text() in self.parts:
            self.txt_name.setText(ref or "")
        for cmb in (self.cmb_from, self.cmb_to):
            cmb.blockSignals(True)
            cmb.clear()
            cmb.addItems(nets)
            cmb.blockSignals(False)
        # Defaults: to = the rail's return net; from = a net a load of the rail returns on, else the other
        ret = self.rail.return_net_name
        load_nets = {l.return_net for l in self.rail.loads if l.return_net}
        if ret in nets:
            self.cmb_to.setCurrentText(ret)
        frm = next((n for n in nets if n in load_nets), None) or next((n for n in nets if n != ret), None)
        if frm:
            self.cmb_from.setCurrentText(frm)
        self._fill_pads(self.cmb_from, self.lst_from)
        self._fill_pads(self.cmb_to, self.lst_to)

    def _fill_pads(self, cmb, lst, checked=None):
        lst.clear()
        for name in self.parts.get(self.ref(), {}).get(cmb.currentText(), []):
            it = QListWidgetItem(name)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            on = checked is None or name in checked
            it.setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
            lst.addItem(it)

    @staticmethod
    def _checked(lst):
        return [lst.item(i).text() for i in range(lst.count()) if lst.item(i).checkState() == Qt.CheckState.Checked]

    def _prepopulate(self, e):
        m = self.lst.findItems(e.ref_des, Qt.MatchFlag.MatchExactly)
        if m:
            self.lst.setCurrentItem(m[0])
        self.txt_name.setText(e.name)
        self.cmb_from.setCurrentText(e.from_net)
        self.cmb_to.setCurrentText(e.to_net)
        self._fill_pads(self.cmb_from, self.lst_from, e.from_pads)
        self._fill_pads(self.cmb_to, self.lst_to, e.to_pads)
        self.spin_r.setValue(e.resistance_ohm * 1e3)
        self.spin_tc.setValue(e.temp_coeff * 100.0)

    def _on_ok(self):
        if not self.ref():
            QMessageBox.warning(self, "Series element", "Select a part.")
            return
        if self.cmb_from.currentText() == self.cmb_to.currentText():
            QMessageBox.warning(self, "Series element", "The 'from' and 'to' nets must differ.")
            return
        if not self._checked(self.lst_from) or not self._checked(self.lst_to):
            QMessageBox.warning(self, "Series element", "Select at least one pad on each side.")
            return
        if self.spin_r.value() <= 0:
            QMessageBox.warning(self, "Series element", "Enter the resistance (e.g. R_DS(on) in mΩ).")
            return
        self.accept()

    def get_element(self) -> SeriesElement:
        return SeriesElement(name=self.txt_name.text().strip() or self.ref(), ref_des=self.ref(),
                             from_net=self.cmb_from.currentText(), from_pads=self._checked(self.lst_from),
                             to_net=self.cmb_to.currentText(), to_pads=self._checked(self.lst_to),
                             resistance_ohm=self.spin_r.value() / 1e3, temp_coeff=self.spin_tc.value() / 100.0)
