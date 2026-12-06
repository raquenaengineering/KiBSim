"""One line per KiBSim start and outcome, kept across runs: %TEMP%\\kibsim_starts.log.

Written first thing by the entry point, before anything heavy is imported, so the file
answers "did KiCad start KiBSim at all?": a click on the toolbar button that adds no
'start' line means KiCad never launched the plugin (a KiCad-side problem); a 'start' line
followed by 'no board' or 'failed' means KiBSim ran and the line says why it stopped.
The detailed log of the last run stays in kibsim_entry.log (rewritten on every start).

Standard library only, and it never raises: a broken log must not stop KiBSim.
"""
import os
import sys
import tempfile
from datetime import datetime

LOG_NAME = "kibsim_starts.log"
MAX_LINES = 500           # older lines are dropped when the file grows past this
_TRIM_CHECK_BYTES = 64 * 1024


def log_path():
    return os.path.join(tempfile.gettempdir(), LOG_NAME)


def launch_source(environ=None):
    """'KiCad button' when KiCad started the process (it passes the API socket / token),
    else 'manual' (Start_KiBSim.bat clears them, a command line usually has none)."""
    env = os.environ if environ is None else environ
    return "KiCad button" if env.get("KICAD_API_SOCKET") or env.get("KICAD_API_TOKEN") else "manual"


def record(event, detail="", path=None):
    """Append one line: time, process id, event, detail. Never raises."""
    path = path or log_path()
    try:
        stamp = datetime.now().isoformat(sep=" ", timespec="seconds")
        detail = " ".join(str(detail).split())          # one line, whatever the text
        line = f"{stamp}  pid {os.getpid():<6}  {event:<9}  {detail}".rstrip() + "\n"
        with open(path, "a", encoding="utf-8") as f:
            f.write(line)
        _trim(path)
    except Exception:
        pass


def record_start(path=None):
    from kibsim import __version__
    record("start", f"KiBSim {__version__}, {launch_source()}, Python {sys.version.split()[0]} "
                    f"({sys.executable})", path)


def _trim(path):
    try:
        if os.path.getsize(path) < _TRIM_CHECK_BYTES:
            return
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
        if len(lines) > MAX_LINES:
            with open(path, "w", encoding="utf-8") as f:
                f.writelines(lines[-MAX_LINES:])
    except Exception:
        pass
