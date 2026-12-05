"""Does the board open in KiCad have unsaved changes?

Simulations must run on the board as saved: parts of it are read from the .kicad_pcb file
(the stackup's dielectric data, the copper finish), the rest through the IPC API.

* KiCad 11 API: the editor's own "modified" state (Board.is_document_modified, if kipy has it).
* KiCad 10: no such command. The board as KiCad currently holds it (SaveDocumentToString) is
  compared with the file on disk. The two are written with different formatting (compact vs
  expanded expressions, version/generator lines inside footprints), so both are normalised:
  those lines dropped, whitespace collapsed and removed around parentheses. An unmodified
  board then matches exactly; any edit changes the content.
"""
import re
from typing import Optional

_VERSION_TOKENS = re.compile(r"\((?:generator_version|generator|version)\s+[^()]*\)")
_SPACES = re.compile(r"\s+")
_AROUND_PARENS = re.compile(r"\s*([()])\s*")


def normalise(text: str) -> str:
    text = _VERSION_TOKENS.sub("", text)
    text = _SPACES.sub(" ", text)
    return _AROUND_PARENS.sub(r"\1", text).strip()


def board_has_unsaved_changes(board, path: Optional[str] = None) -> Optional[bool]:
    """True: unsaved changes; False: the open board is the saved file; None: cannot tell
    (no board, no file, API unavailable)."""
    if board is None:
        return None
    is_modified = getattr(board, "is_document_modified", None)
    if callable(is_modified):
        try:
            return bool(is_modified())
        except Exception:
            pass
    if path is None:
        from kibsim.kicad.board_identity import board_identity
        path = board_identity(board)
    if not path or not str(path).lower().endswith(".kicad_pcb"):
        return None
    get_text = getattr(board, "get_as_string", None)
    if not callable(get_text):
        return None
    try:
        current = get_text()
        with open(path, "r", encoding="utf-8") as f:
            saved = f.read()
    except Exception:
        return None
    return normalise(current) != normalise(saved)


UNSAVED_MESSAGE = ("The board has unsaved changes in KiCad.\n\nSave it (Ctrl+S in the PCB Editor) and run "
                   "again, so the simulation uses the latest version: parts of the board (e.g. the stackup) "
                   "are read from the saved file.")


def check_saved(window, board, log=None) -> bool:
    """For a window about to run: False (and a message) if the board has unsaved changes."""
    state = board_has_unsaved_changes(board)
    if state:
        from PySide6.QtWidgets import QMessageBox
        if log:
            log("ERROR: The board has unsaved changes in KiCad: save it and run again.")
        QMessageBox.warning(window, "Board not saved", UNSAVED_MESSAGE)
        return False
    if state is None and board is not None and log:
        log("WARNING: Could not check whether the board is saved; make sure it is.")
    return True
