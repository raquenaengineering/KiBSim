"""KiCad IPC plugin entry point (referenced by plugin.json).

KiCad runs this file directly, so it must stay at the plugin root. All logic
lives in the ``kibsim`` package; this launcher only makes the package
importable, records the start (%TEMP%\\kibsim_starts.log, before anything heavy
is imported) and starts the app.
"""
import os
import sys

plugin_dir = os.path.dirname(os.path.abspath(__file__))
if plugin_dir not in sys.path:
    sys.path.insert(0, plugin_dir)

from kibsim import startlog  # standard library only

if __name__ == "__main__":
    startlog.record_start()
    try:
        from kibsim.app import main
        main()
    except BaseException as e:
        if not isinstance(e, SystemExit) or e.code not in (0, None):
            startlog.record("failed", f"{type(e).__name__}: {e}")
        raise
