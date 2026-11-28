"""Choosing return nets and finding return pins (pads on the return net of the same footprint)."""
from typing import Dict, Iterable, List

from kipida.core.auto_loads import is_ground
from kipida.core.models import PowerRail


def ground_nets(nets: Iterable[str]) -> List[str]:
    """Ground-like nets, the most likely return net first ('GND', then shorter names)."""
    found = [n for n in set(nets) if n and is_ground(n)]
    return sorted(found, key=lambda n: (n.upper() != "GND", len(n), n))


def default_return_net(nets: Iterable[str]) -> str:
    """'GND' if the board has it, else the most likely ground net, else '' (none)."""
    g = ground_nets(nets)
    return g[0] if g else ""


def fill_return_pins(rail: PowerRail, rails: List[PowerRail], pads_on_return: Dict[str, List[str]]) -> int:
    """Fill the missing return pins of `rail`'s sources, loads and the regulators feeding it.

    pads_on_return: {ref_des: [pad names on the rail's return net]}. Items that already
    have return pins are left alone. Returns how many items were filled.
    """
    filled = 0
    for item in list(rail.sources) + list(rail.loads):
        pads = pads_on_return.get(item.component_ref.ref_des, [])
        if pads and not item.return_pad_names:
            item.return_pad_names = list(pads)
            filled += 1
    for owner in rails:
        for reg in owner.child_regulators:
            if reg.output_rail_name != rail.net_name or reg.gnd_pad_names:
                continue
            # A regulator's GND pin is usually on the same part as its output (or input)
            for ref in dict.fromkeys(r for r in (reg.gnd_ref_des, reg.output_ref_des, reg.input_ref_des) if r):
                pads = pads_on_return.get(ref, [])
                if pads:
                    reg.gnd_ref_des, reg.gnd_pad_names = ref, list(pads)
                    filled += 1
                    break
    return filled
