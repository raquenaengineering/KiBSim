"""'Saved' / 'Unsaved changes' indicator for the windows' status bar.

The window passes a function returning True (what it would save equals the config file),
False (differs, or no file yet) or None (no project path: nothing to show). It is polled
once a second, so every kind of change counts (power tree, settings, component table) without
tracking each widget, and a save from another window or by hand is picked up too.
"""
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QLabel

SAVED_COLOUR = "#2e7d32"      # green
UNSAVED_COLOUR = "#d32f2f"    # red


class SaveStateLabel(QLabel):
    def __init__(self, is_saved, parent=None, interval_ms=1000):
        super().__init__(parent)
        self._is_saved = is_saved
        self.state = None
        self.setToolTip("Whether the power tree and settings match the project's config file "
                        "(<project>.kibsim.json). Save with Ctrl+S or Save Config.")
        self.timer = QTimer(self)
        self.timer.setInterval(interval_ms)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()
        self.refresh()

    def refresh(self):
        try:
            state = self._is_saved()
        except Exception:
            state = None
        self.set_state(state)

    def set_state(self, state):
        self.state = state
        if state is None:
            self.setText("")
            self.hide()
            return
        text, colour = ("Saved", SAVED_COLOUR) if state else ("Unsaved changes", UNSAVED_COLOUR)
        self.setText(text)
        self.setStyleSheet(f"color: {colour}; font-weight: bold; padding: 0 8px;")
        self.show()
