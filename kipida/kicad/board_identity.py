"""Which board Ki-PIDA is working on.

Ki-PIDA can be started from KiCad's toolbar button or on its own (Start Ki-PIDA.bat,
when KiCad does not launch plugins). Started on its own it is not tied to one KiCad
window: it talks to whichever KiCad instance serves the API (on Windows only the
first instance started does). The board's identity - its file path - is shown in
the window title, and the simulation process checks it gets the same board.
"""
import os


class BoardMismatchError(RuntimeError):
    """The simulation reached a different board than the one Ki-PIDA was started on."""


def board_identity(board):
    """Full path of the board file ('<project dir>/<name>.kicad_pcb'), its name only, or None."""
    if board is None:
        return None
    name = getattr(board, "name", "") or ""
    path = ""
    try:
        path = board.document.project.path or ""
    except Exception:
        pass
    if path and name:
        return os.path.normpath(os.path.join(path, name))
    return name or None


def mismatch_message(expected, found):
    return (f"The simulation reached a different board ({found or 'none'}) than the one Ki-PIDA was "
            f"started on ({expected}). Several KiCad windows may be open: on Windows only the first KiCad "
            f"instance started serves plugins. Close the other KiCad windows, or start Ki-PIDA again "
            f"from the KiCad window with this board.")
