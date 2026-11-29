"""Review dialog for automatically proposed loads on a rail."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QDialogButtonBox, QDoubleSpinBox, QHBoxLayout, QHeaderView,
    QLabel, QMessageBox, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from kibsim.core.auto_loads import CONNECTOR, IGNORED, LINK, LOAD, UNKNOWN

ROLE_LABEL = {LOAD: "Load", UNKNOWN: "Unknown", CONNECTOR: "Connector", LINK: "Link", IGNORED: "Ignored"}
ROLE_COLOR = {LOAD: None, UNKNOWN: "#8a5a00", CONNECTOR: "#8a5a00", LINK: "#777777", IGNORED: "#9a9a9a"}

COL_ADD, COL_REF, COL_VALUE, COL_PADS, COL_KIND, COL_CURRENT, COL_REASON = range(7)


def _fmt_current(amps):
    return "" if amps is None else f"{amps:.6g}"


class AutoLoadsDialog(QDialog):
    """Lists every proposal; the user ticks rows and edits currents, then adds them."""

    def __init__(self, parent, rail_name, rail_voltage, proposals, default_ic_current=0.010):
        super().__init__(parent)
        self.setWindowTitle(f"Auto-add loads: {rail_name}")
        self.resize(900, 560)
        self.proposals = proposals
        self._updating = False

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(
            f"Components on <b>{rail_name}</b> ({rail_voltage:g} V) not yet used as source, load or regulator. "
            "Ticked rows are added as loads. Edit currents as needed.<br>"
            "Capacitors, test points and diodes to ground are ignored (no DC current); "
            "series parts are links to other nets, not loads."))

        top = QHBoxLayout()
        top.addWidget(QLabel("Default IC current (A):"))
        self.spin_default = QDoubleSpinBox()
        self.spin_default.setDecimals(4)
        self.spin_default.setRange(0.0, 100.0)
        self.spin_default.setSingleStep(0.001)
        self.spin_default.setValue(default_ic_current)
        self.spin_default.setToolTip("Applied to IC rows whose current you have not edited")
        top.addWidget(self.spin_default)
        top.addStretch(1)
        btn_all = QPushButton("Select proposed loads")
        btn_none = QPushButton("Select none")
        top.addWidget(btn_all)
        top.addWidget(btn_none)
        layout.addLayout(top)

        self.table = QTableWidget(len(proposals), 7)
        self.table.setHorizontalHeaderLabels(["Add", "Ref", "Value", "Pads", "Kind", "Current (A)", "Reason"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        header = self.table.horizontalHeader()
        for col in range(COL_REASON):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(COL_REASON, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.table, 1)

        for row, p in enumerate(proposals):
            self._fill_row(row, p)

        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self._on_ok)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)

        self.spin_default.valueChanged.connect(self._apply_default_current)
        self.table.itemChanged.connect(self._on_item_changed)
        btn_all.clicked.connect(lambda: self._select(lambda p: p.role == LOAD))
        btn_none.clicked.connect(lambda: self._select(lambda p: False))
        self._update_ok_text()

    def _fill_row(self, row, p):
        self._updating = True
        check = QTableWidgetItem()
        check.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
        check.setCheckState(Qt.CheckState.Checked if p.selected else Qt.CheckState.Unchecked)
        self.table.setItem(row, COL_ADD, check)
        for col, text in ((COL_REF, p.ref), (COL_VALUE, p.value), (COL_PADS, ", ".join(p.pads)),
                          (COL_KIND, ROLE_LABEL[p.role]), (COL_REASON, p.reason)):
            item = QTableWidgetItem(text)
            item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            if ROLE_COLOR[p.role]:
                item.setForeground(QBrush(QColor(ROLE_COLOR[p.role])))
            self.table.setItem(row, col, item)
        current = QTableWidgetItem(_fmt_current(p.current))
        current.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEditable)
        self.table.setItem(row, COL_CURRENT, current)
        self._updating = False

    def _apply_default_current(self, value):
        self._updating = True
        for row, p in enumerate(self.proposals):
            if p.default_current:
                p.current = value
                self.table.item(row, COL_CURRENT).setText(_fmt_current(value))
        self._updating = False

    def _on_item_changed(self, item):
        if self._updating:
            return
        p = self.proposals[item.row()]
        if item.column() == COL_CURRENT:
            p.default_current = False  # the user's value wins over the default from now on
        elif item.column() == COL_ADD:
            p.selected = item.checkState() == Qt.CheckState.Checked
            self._update_ok_text()

    def _select(self, predicate):
        for row, p in enumerate(self.proposals):
            self.table.item(row, COL_ADD).setCheckState(
                Qt.CheckState.Checked if predicate(p) else Qt.CheckState.Unchecked)

    def _update_ok_text(self):
        n = sum(p.selected for p in self.proposals)
        ok = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        ok.setText(f"Add {n} load{'s' if n != 1 else ''}")
        ok.setEnabled(n > 0)

    def _on_ok(self):
        problems = []
        for row, p in enumerate(self.proposals):
            if not p.selected:
                continue
            text = self.table.item(row, COL_CURRENT).text().strip()
            try:
                amps = float(text)
                if amps < 0:
                    raise ValueError
                p.current = amps
            except ValueError:
                problems.append(p.ref)
        if problems:
            QMessageBox.warning(self, "Missing current",
                                "Enter a current (A, >= 0) for: " + ", ".join(problems))
            return
        self.accept()

    def selected_loads(self):
        """[(ref, pads, current_A)] for the ticked rows (after the dialog was accepted)."""
        return [(p.ref, list(p.pads), float(p.current)) for p in self.proposals if p.selected]
