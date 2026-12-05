"""Start window: choose which simulation to run on the connected board.

KiBSim opens here. Each simulation is a card; the available ones open their own
window (the start window hides meanwhile and comes back when that window is
closed, so another simulation can be chosen). Planned simulations are shown
greyed out, so the direction is visible without suggesting they work.

To add a simulation: add a Simulation entry to SIMULATIONS with a `window`
factory, factory(board, project) -> a QMainWindow with a `closed` signal.
"""
from dataclasses import dataclass
from typing import Callable, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QMainWindow, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from kibsim.kicad.board_identity import board_identity
from kibsim.version import get_window_title


@dataclass
class Simulation:
    key: str
    title: str
    description: str
    window: Optional[Callable] = None     # factory(board, project); None = planned, not available yet

    @property
    def available(self):
        return self.window is not None


def _dc_window(board, project):
    from kibsim.ui.main_window import MainWindow
    return MainWindow(board_adapter=board, project=project)


def _thermal_window(board, project):
    from kibsim.ui.thermal_window import ThermalWindow
    return ThermalWindow(board_adapter=board, project=project)


def _impedance_window(board, project):
    from kibsim.ui.impedance_window import ImpedanceWindow
    return ImpedanceWindow(board_adapter=board, project=project)


# In the order agreed for development (2026-11-29); EMI/EMC and reliability are out of scope.
SIMULATIONS = [
    Simulation("dc", "DC Drop (Power Integrity)",
               "Voltage drop on power rails and their return paths, through tracks, planes and vias; "
               "power trees with linear and switching regulators.", _dc_window),
    Simulation("thermal", "Electro-thermal",
               "Board and component temperatures from the copper's I²R losses and the components' power "
               "(regulators, loads, your own values), with convection and radiation; copper resistance "
               "at temperature.", _thermal_window),
    Simulation("trace_impedance", "Trace Impedance (Signal Integrity)",
               "Impedance of the routed tracks of selected nets against their targets: reference planes, "
               "slots, coplanar ground and differential pairs found on the board, solved from the stackup.",
               _impedance_window),
    Simulation("pdn", "AC Power Integrity (PDN)",
               "Impedance of the power distribution network against frequency; decoupling capacitors."),
]


class StartWindow(QMainWindow):
    """Hub: the connected board at the top, one card per simulation."""

    def __init__(self, board=None, project=None, simulations=None, parent=None):
        super().__init__(parent)
        self.board, self.project = board, project
        self.simulations = list(simulations if simulations is not None else SIMULATIONS)
        self.open_windows = {}            # key -> window of a simulation that is open
        self.initial_logs = []            # passed to the first simulation window (startup messages)
        identity = board_identity(board)
        self.setWindowTitle(_title(identity))
        self.resize(620, 480)

        central = QWidget()
        layout = QVBoxLayout(central)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        self.lbl_board = QLabel(_board_text(identity))
        layout.addWidget(self.lbl_board)
        # The full path on its own line: a path must not be wrapped like a sentence
        self.lbl_path = QLabel(identity or "")
        self.lbl_path.setStyleSheet("color: gray;")
        self.lbl_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.lbl_path.setVisible(bool(identity))
        layout.addWidget(self.lbl_path)

        heading = QLabel("Choose a simulation:")
        heading.setStyleSheet("font-weight: bold; margin-top: 6px;")
        layout.addWidget(heading)

        self.buttons = {}
        for sim in self.simulations:
            layout.addWidget(self._card(sim))
        layout.addStretch(1)
        self.setCentralWidget(central)

    def _card(self, sim):
        frame = QFrame()
        frame.setFrameShape(QFrame.Shape.StyledPanel)
        row = QHBoxLayout(frame)
        text = QVBoxLayout()
        title = QLabel(sim.title if sim.available else f"{sim.title}  (planned)")
        title.setStyleSheet("font-weight: bold;")
        desc = QLabel(sim.description)
        desc.setWordWrap(True)
        text.addWidget(title)
        text.addWidget(desc)
        row.addLayout(text, 1)

        btn = QPushButton("Open" if sim.available else "Planned")
        btn.setEnabled(sim.available)
        btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        btn.clicked.connect(lambda _checked=False, key=sim.key: self.open_simulation(key))
        row.addWidget(btn, 0, Qt.AlignmentFlag.AlignVCenter)
        frame.setEnabled(sim.available)
        self.buttons[sim.key] = btn
        return frame

    def open_simulation(self, key):
        """Open (or bring back) a simulation's window; this window hides until it closes."""
        sim = next(s for s in self.simulations if s.key == key)
        if not sim.available:
            return None
        win = self.open_windows.get(key)
        if win is None:
            win = sim.window(self.board, self.project)
            for msg in self.initial_logs:
                if hasattr(win, "log"):
                    win.log(f"[INIT] {msg}")
            self.initial_logs = []
            win.closed.connect(lambda key=key: self._on_simulation_closed(key))
            self.open_windows[key] = win
        win.show()
        win.raise_()
        win.activateWindow()
        self.hide()
        return win

    def _on_simulation_closed(self, key):
        win = self.open_windows.pop(key, None)
        if win is not None:
            win.deleteLater()
        if not self.open_windows:
            self.show()
            self.raise_()


def _title(identity):
    import os
    title = get_window_title()
    if not identity:
        return f"{title} — no board connected"
    return f"{title} — {os.path.splitext(os.path.basename(identity))[0]}"


def _board_text(identity):
    if not identity:
        return "No board connected."
    import os
    return f"Board: <b>{os.path.splitext(os.path.basename(identity))[0]}</b>"
