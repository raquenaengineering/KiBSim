"""The physical stackup as saved in the .kicad_pcb file (setup > stackup).

KiCad 10's IPC API returns the stackup layers without their dielectric properties (no
epsilon_r, no sub-layers), so the impedance solver reads them from the board file. Only
the saved state is seen: changes to Board Setup take effect once the board is saved.
"""
import re
from typing import List, Optional

_NUM = r"(-?[0-9.]+(?:[eE][-+]?[0-9]+)?)"


def _block(text, start):
    """Text of the balanced (...) block that opens at text[start] == '('."""
    depth = 0
    in_str = False
    for i in range(start, len(text)):
        c = text[i]
        if c == '"' and text[i - 1] != "\\":
            in_str = not in_str
        elif not in_str:
            if c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
                if depth == 0:
                    return text[start:i + 1]
    return text[start:]


def _layer_blocks(stackup):
    """Top-level (layer "name" ...) blocks inside the stackup block."""
    out, i = [], 1
    while True:
        j = stackup.find('(layer "', i)
        if j < 0:
            return out
        blk = _block(stackup, j)
        out.append(blk)
        i = j + len(blk)


def _value(blk, key, pattern=_NUM):
    m = re.search(r"\(" + key + r"\s+" + pattern + r"\)", blk)
    return m.group(1) if m else None


def parse_stackup(text) -> List[dict]:
    """[{'type': 'copper'|'dielectric'|'mask', 'name', 'thickness_mm', 'epsilon_r', 'material'}],
    top to bottom; dielectric sub-layers ("addsublayer") are separate entries. [] if none."""
    k = text.find("(stackup")
    if k < 0:
        return []
    out = []
    for blk in _layer_blocks(_block(text, k)):
        name = re.match(r'\(layer "([^"]*)"', blk).group(1)
        kind = (_value(blk, "type", r'"([^"]*)"') or "").lower()
        if kind == "copper":
            out.append({"type": "copper", "name": name, "thickness_mm": float(_value(blk, "thickness") or 0.035)})
        elif "solder mask" in kind:
            eps = _value(blk, "epsilon_r")
            out.append({"type": "mask", "name": name, "thickness_mm": float(_value(blk, "thickness") or 0.01),
                        "epsilon_r": float(eps) if eps else 3.3})
        elif kind in ("core", "prepreg") or "dielectric" in name.lower():
            for sub in blk.split("addsublayer"):
                t = _value(sub, "thickness")
                if t is None:
                    continue
                eps = _value(sub, "epsilon_r")
                out.append({"type": "dielectric", "name": name, "thickness_mm": float(t),
                            "epsilon_r": float(eps) if eps else 4.5,
                            "material": _value(sub, "material", r'"([^"]*)"') or "FR4"})
    return out


def read_stackup(path) -> Optional[List[dict]]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            entries = parse_stackup(f.read())
    except OSError:
        return None
    return entries or None


def merge_with_api(api_stack, file_stack):
    """The file's stack with the API's copper layer ids (matched in order, top to bottom).
    None if the copper layers do not match (then the API's own stack is used)."""
    api_cu = [e for e in api_stack if e["type"] == "copper"]
    file_cu = [e for e in file_stack if e["type"] == "copper"]
    if not file_cu or len(api_cu) != len(file_cu):
        return None
    out, k = [], 0
    for e in file_stack:
        e = dict(e)
        if e["type"] == "copper":
            e["layer"] = api_cu[k]["layer"]
            e["name"] = api_cu[k].get("name") or e["name"]
            k += 1
        out.append(e)
    return out


def parse_copper_finish(text) -> str:
    """The copper finish of Board Setup (e.g. "ENIG", "HAL lead-free", "None"), "" if not set."""
    m = re.search(r'\(copper_finish\s+"([^"]*)"\)', text)
    return m.group(1) if m else ""


def read_copper_finish(path) -> str:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return parse_copper_finish(f.read())
    except OSError:
        return ""
