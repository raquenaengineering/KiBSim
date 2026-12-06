"""Saved simulation results (`.kibsimres`): look at a result again without simulating.

A results file is a zip archive with two members:

- `meta.json` (readable in any editor): the simulation type, KiBSim version, when it was
  simulated and saved, the board file and a fingerprint of it as saved for the run, and the
  settings the run used (power tree, the window's settings, mesh grid);
- `result.pickle`: the result object, exactly as the window received it from the simulation.

Loading a pickle can run code, so only KiBSim's own classes, numpy arrays and shapely geometry
are accepted; anything else is refused (`ResultsFileError`).

Each window keeps its last result in `<project dir>/kibsim-results/last_<kind>.kibsimres`,
overwritten by the next finished run of the same kind; other results are saved only on request.
"""
import hashlib
import io
import json
import os
import pickle
import sys
import tempfile
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

FORMAT_VERSION = 1
SUFFIX = ".kibsimres"
RESULTS_DIR = "kibsim-results"
META_NAME = "meta.json"
RESULT_NAME = "result.pickle"
KINDS = {"dc": "DC Drop", "thermal": "Electro-thermal", "impedance": "Trace Impedance"}
FILE_FILTER = f"KiBSim results (*{SUFFIX})"


class ResultsFileError(RuntimeError):
    """The file cannot be read as KiBSim results (the message says why, for the user)."""


@dataclass
class SavedResults:
    kind: str
    result: object
    meta: dict = field(default_factory=dict)

    @property
    def settings(self) -> dict:
        return self.meta.get("settings") or {}


# -- paths -------------------------------------------------------------------

def results_dir(project_dir) -> Optional[Path]:
    return Path(project_dir) / RESULTS_DIR if project_dir else None


def last_results_path(project_dir, kind) -> Optional[Path]:
    """Where a window's last result is kept (overwritten by the next finished run)."""
    d = results_dir(project_dir)
    return d / f"last_{kind}{SUFFIX}" if d else None


def default_save_name(project_name, kind, when: Optional[datetime] = None) -> str:
    when = when or datetime.now()
    base = f"{project_name}_" if project_name else ""
    return f"{base}{kind}_{when:%Y-%m-%d_%H%M}{SUFFIX}"


# -- board fingerprint -------------------------------------------------------

def board_fingerprint(board_path) -> Optional[str]:
    """SHA-256 of the saved board file (the runs always simulate the saved board), None if unknown."""
    if not board_path:
        return None
    try:
        h = hashlib.sha256()
        with open(board_path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


# -- meta --------------------------------------------------------------------

def make_meta(kind, settings=None, board=None, board_sha256=None, summary=None,
              simulated_at: Optional[datetime] = None) -> dict:
    from kibsim.version import get_full_version
    return {
        "format": FORMAT_VERSION,
        "kind": kind,
        "simulation": KINDS.get(kind, kind),
        "kibsim_version": get_full_version(),
        "python": sys.version.split()[0],
        "simulated_at": (simulated_at or datetime.now()).isoformat(timespec="seconds"),
        "board": board,
        "board_sha256": board_sha256,
        "summary": summary or {},
        "settings": settings or {},
    }


# -- save / load -------------------------------------------------------------

def save_results(path, kind, result, meta: dict) -> Path:
    """Write the results file; an existing file is replaced only once the new one is complete."""
    if kind not in KINDS:
        raise ValueError(f"unknown simulation kind {kind!r}")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    meta = dict(meta, kind=kind, format=FORMAT_VERSION, saved_at=datetime.now().isoformat(timespec="seconds"))
    data = pickle.dumps(result, protocol=4)
    fd, tmp = tempfile.mkstemp(prefix=path.stem + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as f, zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            z.writestr(META_NAME, json.dumps(meta, indent=2, default=str))
            z.writestr(RESULT_NAME, data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    return path


def read_meta(path) -> dict:
    """meta.json of a results file (no result is unpickled)."""
    try:
        with zipfile.ZipFile(path) as z:
            return json.loads(z.read(META_NAME).decode("utf-8"))
    except (OSError, KeyError, ValueError, zipfile.BadZipFile) as e:
        raise ResultsFileError(f"{Path(path).name} is not a KiBSim results file ({e}).") from e


def load_results(path, expected_kind=None) -> SavedResults:
    meta = read_meta(path)
    kind = meta.get("kind")
    name = Path(path).name
    if kind not in KINDS:
        raise ResultsFileError(f"{name}: unknown simulation type {kind!r}.")
    if int(meta.get("format", 0)) > FORMAT_VERSION:
        raise ResultsFileError(f"{name} was saved by a newer KiBSim ({meta.get('kibsim_version', '?')}); "
                               "update KiBSim to open it, or run the simulation again.")
    if expected_kind and kind != expected_kind:
        raise ResultsFileError(f"{name} holds {KINDS[kind]} results; open it in the {KINDS[kind]} window.")
    try:
        with zipfile.ZipFile(path) as z:
            data = z.read(RESULT_NAME)
    except (OSError, KeyError, zipfile.BadZipFile) as e:
        raise ResultsFileError(f"{name}: the result is missing or damaged ({e}).") from e
    try:
        result = _SafeUnpickler(io.BytesIO(data)).load()
    except ResultsFileError:
        raise
    except Exception as e:
        raise ResultsFileError(
            f"{name} cannot be read by this KiBSim version ({e}). It was saved by KiBSim "
            f"{meta.get('kibsim_version', '?')}: run the simulation again.") from e
    return SavedResults(kind, result, meta)


# Only these globals may be loaded besides KiBSim's own classes
_ALLOWED = {
    ("builtins", n) for n in ("set", "frozenset", "complex", "slice", "range", "bytearray", "bytes",
                              "list", "dict", "tuple", "int", "float", "str", "bool")
} | {
    ("collections", "OrderedDict"), ("collections", "defaultdict"),
    ("numpy", "ndarray"), ("numpy", "dtype"),
    ("numpy._core.multiarray", "_reconstruct"), ("numpy._core.multiarray", "scalar"),
    ("numpy.core.multiarray", "_reconstruct"), ("numpy.core.multiarray", "scalar"),
    ("shapely.io", "from_wkb"), ("shapely.wkb", "loads"),
    ("pathlib", "Path"), ("pathlib", "PurePath"), ("pathlib", "WindowsPath"), ("pathlib", "PosixPath"),
    ("pathlib", "PureWindowsPath"), ("pathlib", "PurePosixPath"),
} | {("pathlib._local", n) for n in ("Path", "PurePath", "WindowsPath", "PosixPath", "PureWindowsPath",
                                      "PurePosixPath")}


class _SafeUnpickler(pickle.Unpickler):
    def find_class(self, module, name):
        if (module, name) in _ALLOWED:
            return super().find_class(module, name)
        if module == "numpy.dtypes" and "." not in name:       # numpy's dtype classes (Float32DType...)
            obj = super().find_class(module, name)
            if isinstance(obj, type):
                return obj
        if (module == "kibsim" or module.startswith("kibsim.")) and "." not in name:
            obj = super().find_class(module, name)
            # classes defined by KiBSim only: no functions, no modules or names it merely imported
            if isinstance(obj, type) and (obj.__module__ or "").startswith("kibsim"):
                return obj
        raise ResultsFileError(f"refused to load {module}.{name}: not a KiBSim result type "
                               "(the file may have been tampered with)")


# -- comparing settings ------------------------------------------------------

_ITEM_KEYS = ("ref", "net_name", "name", "ref_des")


def _key_of(item):
    if isinstance(item, dict):
        for k in _ITEM_KEYS:
            if k in item:
                return str(item[k])
    return None


def _norm(value):
    return json.loads(json.dumps(value, default=str))


def _short(value, limit=40):
    text = json.dumps(value, default=str) if not isinstance(value, str) else value
    return text if len(text) <= limit else text[:limit - 3] + "..."


def settings_differences(saved, current, sections=None, limit=15):
    """['thermal.components[HS201].theta_sa: run 5.0, now 1.5', ...]: what changed from the saved
    run's settings (saved) to the window's (current).
    sections: top-level keys to compare (default: all but "view", which is display only)."""
    saved, current = _norm(saved or {}), _norm(current or {})
    if sections is None:
        sections = sorted((set(saved) | set(current)) - {"view"})
    out = []

    def walk(a, b, path):
        if len(out) > limit:
            return
        if isinstance(a, dict) and isinstance(b, dict):
            for k in sorted(set(a) | set(b), key=str):
                sub = f"{path}.{k}" if path else str(k)
                if k not in a:
                    out.append(f"{sub}: added since the run ({_short(b[k])})")
                elif k not in b:
                    out.append(f"{sub}: removed since the run (was {_short(a[k])})")
                else:
                    walk(a[k], b[k], sub)
            return
        if isinstance(a, list) and isinstance(b, list):
            ka, kb = [_key_of(x) for x in a], [_key_of(x) for x in b]
            if all(ka) and all(kb) and len(set(ka)) == len(ka) and len(set(kb)) == len(kb):
                da, db = dict(zip(ka, a)), dict(zip(kb, b))
                for k in list(dict.fromkeys(ka + kb)):
                    sub = f"{path}[{k}]"
                    if k not in da:
                        out.append(f"{sub}: added since the run")
                    elif k not in db:
                        out.append(f"{sub}: removed since the run")
                    else:
                        walk(da[k], db[k], sub)
                return
            if len(a) != len(b):
                out.append(f"{path}: run {len(a)} items, now {len(b)}")
                return
            for i, (x, y) in enumerate(zip(a, b)):
                walk(x, y, f"{path}[{i}]")
            return
        if a != b:
            out.append(f"{path}: run {_short(a)}, now {_short(b)}")

    for s in sections:
        if s not in saved and s in current:
            out.append(f"{s}: not in the saved run")
        elif s in saved and s not in current:
            out.append(f"{s}: not in the current settings")
        else:
            walk(saved.get(s), current.get(s), s)
    if len(out) > limit:
        out = out[:limit] + ["..."]
    return out
