"""Component thermal table as CSV: export, and import from a spreadsheet or BOM.

Columns (header names case-insensitive, any order, unknown columns ignored):
    ref, role, power_w, load_power, theta_jb, theta_jc, theta_cs, theta_sa, fixed_c, tj_max
Friendlier header spellings are accepted too ("Reference", "Power (W)", "RthJB", "Tj max", ...).
Separator: comma, semicolon or tab (detected); decimal comma accepted ("1,5"), as written by
spreadsheets in many locales. Empty cells mean "not given" (fields / power tree apply).
"""
import csv
import io
import re
from typing import List

from kibsim.thermal.model import ComponentThermal

COLUMNS = ["ref", "role", "power_w", "load_power", "theta_jb", "theta_jc", "theta_cs", "theta_sa",
           "fixed_c", "tj_max"]
NUMERIC = {"power_w", "theta_jb", "theta_jc", "theta_cs", "theta_sa", "fixed_c", "tj_max"}
ROLES = {"component", "heatsink", "fixed"}

_ALIASES = {
    "ref": "ref", "reference": "ref", "refdes": "ref", "designator": "ref",
    "role": "role", "type": "role",
    "power": "power_w", "powerw": "power_w", "p": "power_w", "thermalp": "power_w",
    "loadpower": "load_power", "loadvxi": "load_power", "loadvi": "load_power",
    "thetajb": "theta_jb", "rthjb": "theta_jb", "jb": "theta_jb",
    "thetajc": "theta_jc", "rthjc": "theta_jc", "jc": "theta_jc",
    "thetacs": "theta_cs", "rthcs": "theta_cs", "cs": "theta_cs",
    "thetasa": "theta_sa", "rthsa": "theta_sa", "sa": "theta_sa",
    "fixedc": "fixed_c", "fixedt": "fixed_c", "fixed": "fixed_c", "thermalt": "fixed_c",
    "tjmax": "tj_max", "tjmaxc": "tj_max", "maxtj": "tj_max",
}


def _key(header):
    """'Power (W)' -> 'power_w'; 'θJB (K/W)' -> 'theta_jb'; '' if unknown."""
    h = header.strip().lower().replace("θ", "theta")
    h = re.sub(r"\(.*?\)", "", h)                  # drop units in brackets
    h = re.sub(r"[^a-z0-9]", "", h)
    if h in _ALIASES:
        return _ALIASES[h]
    if h.startswith("theta") and h[5:] in ("jb", "jc", "cs", "sa"):
        return "theta_" + h[5:]
    return ""


def _number(text):
    text = (text or "").strip()
    if not text:
        return None
    m = re.search(r"[-+]?\d+(?:[.,]\d+)?(?:[eE][-+]?\d+)?", text)
    return float(m.group(0).replace(",", ".")) if m else None


def _bool(text):
    t = (text or "").strip().lower()
    if t in ("yes", "y", "true", "1", "on", "si", "sí", "ja"):
        return True
    if t in ("no", "n", "false", "0", "off", "nein"):
        return False
    return None


def components_to_csv(components: List[ComponentThermal]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(COLUMNS)
    for c in components:
        row = []
        for col in COLUMNS:
            v = getattr(c, col)
            if col == "load_power":
                row.append("" if v is None else ("yes" if v else "no"))
            elif col == "role":
                row.append(v or "component")
            else:
                row.append("" if v is None else f"{v:g}" if isinstance(v, float) else v)
        w.writerow(row)
    return buf.getvalue()


def components_from_csv(text: str) -> List[ComponentThermal]:
    """Rows with a reference; raises ValueError if there is no reference column."""
    text = text.lstrip("﻿")                   # BOM written by spreadsheets
    try:
        dialect = csv.Sniffer().sniff(text.splitlines()[0] if text else "", delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    rows = list(csv.reader(io.StringIO(text), dialect))
    if not rows:
        return []
    keys = [_key(h) for h in rows[0]]
    if "ref" not in keys:
        raise ValueError("no reference column (ref / Reference / Designator) in the CSV header")
    out = []
    for row in rows[1:]:
        values = dict(zip(keys, row))
        ref = (values.get("ref") or "").strip()
        if not ref:
            continue
        c = ComponentThermal(ref)
        for k, v in values.items():
            if k in NUMERIC:
                setattr(c, k, _number(v))
            elif k == "load_power":
                c.load_power = _bool(v)
            elif k == "role" and (v or "").strip().lower() in ROLES:
                c.role = v.strip().lower()
        out.append(c)
    return out
