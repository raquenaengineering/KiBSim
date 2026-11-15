"""Propose loads for a rail from the components connected to it (DC view).

Every component with a pad on the rail is classified from its reference
designator prefix, its value and the nets of its other pads. The result is a
list of proposals for the user to review; nothing is added automatically.

Rules (DC simulation):
* capacitors carry no DC current                      -> ignored
* test points, mounting holes, fiducials              -> ignored
* diodes to ground (TVS/ESD)                          -> ignored
* resistor to ground                                  -> load, I = V / R from its value
* series parts to another net (R, L, ferrite, fuse, diode, switch,
  transistor, jumper, net tie)                        -> link (current flows on to that net)
* connectors                                          -> could be an input or an off-board load: ask
* ICs, modules, relays, motors                        -> load with a default current
* anything else                                       -> unknown, not selected
"""
import re
from dataclasses import dataclass, field
from typing import List, Optional

LOAD, UNKNOWN, CONNECTOR, LINK, IGNORED = "load", "unknown", "connector", "link", "ignored"
ROLE_ORDER = {LOAD: 0, UNKNOWN: 1, CONNECTOR: 2, LINK: 3, IGNORED: 4}

CAPACITOR = {"C"}
MECHANICAL = {"TP", "MH", "H", "FID", "MK", "LOGO", "G"}
DIODE = {"D", "TVS", "ESD", "LED"}
RESISTOR = {"R", "RN", "RV"}
SERIES = {"L", "FB", "F", "SW", "Q", "JP", "NT", "S"}
CONNECTOR_PREFIX = {"J", "P", "CN", "CON", "X"}
ACTIVE = {"U", "IC", "M", "K", "MOD", "A"}


@dataclass
class ComponentOnRail:
    ref: str
    value: str
    rail_pads: List[str]                                 # this component's pads on the rail
    other_nets: List[str] = field(default_factory=list)  # nets of its other pads


@dataclass
class LoadProposal:
    ref: str
    value: str
    pads: List[str]
    role: str
    reason: str
    current: Optional[float] = None  # amps; None = unknown
    selected: bool = False
    default_current: bool = False    # current came from the IC default (follows the default setting)


def ref_prefix(ref: str) -> str:
    m = re.match(r"[A-Za-z]+", ref or "")
    return m.group(0).upper() if m else ""


def is_ground(net: str) -> bool:
    n = (net or "").upper()
    return "GND" in n or n.startswith("VSS") or n in ("0V", "EARTH", "PE")


_MULT = {"R": 1.0, "K": 1e3, "M": 1e6, "G": 1e9}
_SUFFIX = {"k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9, "m": 1e-3}


def parse_resistance(text: str) -> Optional[float]:
    """Ohms from a value like 10K, 4K7, 4.7k, 100R, 2R2, 1M, 0R, 2R5m (2.5 mOhm), '10k 1%'.

    Returns None if the value is not a resistance (e.g. 'OPT', 'DNP').
    """
    tokens = (text or "").replace("Ω", "").replace("ohm", "").replace("Ohm", "").split()
    if not tokens:
        return None
    m = re.fullmatch(r"(\d+)(?:([RrKkMG])(\d*)|\.(\d+))?([kKMGm])?", tokens[0])
    if not m:
        return None
    whole, letter, after, decimals, suffix = m.groups()
    digits = after if letter else (decimals or "")
    number = float(f"{whole}.{digits}" if digits else whole)
    if letter:
        number *= _MULT[letter.upper()]
    if suffix:
        number *= _SUFFIX[suffix]
    return number


def classify(components: List[ComponentOnRail], rail_voltage: float,
             default_ic_current: float = 0.010) -> List[LoadProposal]:
    """One proposal per component (pads already assigned must be filtered out beforehand)."""
    out = []
    for c in components:
        if not c.rail_pads:
            continue
        prefix = ref_prefix(c.ref)
        others = [n for n in c.other_nets if n]
        to_ground = bool(others) and all(is_ground(n) for n in others)
        to_other = [n for n in others if not is_ground(n)]
        p = LoadProposal(c.ref, c.value, list(c.rail_pads), UNKNOWN, "")

        if prefix in CAPACITOR:
            p.role, p.reason = IGNORED, "Capacitor: no DC current"
        elif prefix in MECHANICAL:
            p.role, p.reason = IGNORED, "Test point / mechanical part"
        elif prefix in RESISTOR and to_ground:
            ohms = parse_resistance(c.value)
            if ohms is None:
                p.role, p.reason = LOAD, f"Resistor to ground, value '{c.value}' not understood: enter the current"
            elif ohms == 0:
                p.role, p.reason = LINK, "0 Ω to ground (jumper / short?)"
            else:
                p.role, p.current, p.selected = LOAD, rail_voltage / ohms, True
                p.reason = f"Resistor to ground: {rail_voltage:g} V / {ohms:g} Ω"
        elif prefix in DIODE and to_ground:
            p.role, p.reason = IGNORED, "Diode to ground (TVS/ESD): ~0 A in normal operation"
        elif (prefix in RESISTOR or prefix in DIODE or prefix in SERIES) and to_other:
            p.role, p.reason = LINK, f"Series part to {', '.join(sorted(set(to_other)))}: current flows on to that net"
        elif prefix in CONNECTOR_PREFIX:
            p.role, p.reason = CONNECTOR, "Connector: power input or off-board load?"
        elif prefix in ACTIVE:
            p.role, p.current, p.selected, p.default_current = LOAD, default_ic_current, True, True
            p.reason = "IC / active part: default current, adjust to its datasheet"
        else:
            p.role, p.reason = UNKNOWN, f"Unrecognised part type '{prefix or c.ref}'"
        out.append(p)

    out.sort(key=lambda p: (ROLE_ORDER[p.role], ref_prefix(p.ref), _ref_number(p.ref)))
    return out


def _ref_number(ref: str) -> int:
    m = re.search(r"\d+", ref or "")
    return int(m.group(0)) if m else 0
