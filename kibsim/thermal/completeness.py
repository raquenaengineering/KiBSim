"""Are the heat sources of an electro-thermal run complete?

The thermal model only heats what it is told about: copper I²R where the power tree makes
current flow, and components with a power (entered, Thermal_P field, regulator loss, load
V x I). A part that carries the current but has no power (e.g. a MOSFET switch) is silently
cold, and the result looks complete. This check finds such gaps from data KiBSim already has:

1. **Incomplete current path**: a load whose current does not come back on a simulated return
   net – its other pins sit on a net that is not simulated (e.g. a low-side switch's drain net),
   or its return pins are not set although the rail has a return net; a return net without a
   source return pin (no 0 V reference: not simulated).
2. **Parts on the current path without a power**: power-relevant parts (Q, D, U, L, F, R, K, T)
   joining two nets of the current path (simulated nets, and the unsimulated return nets of 1),
   with no power given and none computed.
3. **Unknown is not 0 W**: an explicit 0 W (table or Thermal_P = 0) means "checked, negligible"
   and silences rule 2 for that part; an empty value stays unknown.
"""
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

POWER_PREFIXES = ("Q", "D", "U", "L", "F", "R", "K", "T", "IC")


@dataclass
class Finding:
    kind: str            # "path" (incomplete current path), "return" (return net unused), "part"
    text: str
    ref: str = ""
    nets: Tuple[str, ...] = ()


@dataclass
class CompletenessReport:
    findings: List[Finding] = field(default_factory=list)

    @property
    def complete(self):
        return not self.findings

    @property
    def flagged_refs(self):
        return [f.ref for f in self.findings if f.kind == "part"]

    def banner_text(self):
        if self.complete:
            return ""
        parts = self.flagged_refs
        bits = []
        if parts:
            bits.append(f"{len(parts)} part(s) on the current path without a power: {', '.join(parts)}")
        others = [f for f in self.findings if f.kind != "part"]
        if others:
            bits.append("; ".join(f.text for f in others))
        return "Incomplete heat sources – " + " | ".join(bits)


def _prefix(ref):
    m = re.match(r"[A-Za-z]+", ref or "")
    return m.group(0).upper() if m else ""


def check_completeness(rails, pad_nets: Dict[str, List[Tuple[str, str]]], components=None,
                       computed_refs=()) -> CompletenessReport:
    """rails: the power tree; pad_nets: {ref: [(pad number, net name)]} of every footprint;
    components: {ref: ComponentThermal} (window + fields merged); computed_refs: refs whose power
    is computed (regulators, loads set to dissipate)."""
    components = components or {}
    report = CompletenessReport()
    rails = list(rails or [])
    rail_nets = {r.net_name for r in rails}
    return_nets = {r.return_net_name for r in rails if r.return_net_name}
    # nets that are actually solved: supply rails with a source or a regulator feeding them,
    # return nets with a source return pin (the 0 V reference)
    fed = {reg.output_rail_name for r in rails for reg in r.child_regulators}
    solved = {r.net_name for r in rails if (r.sources or r.net_name in fed) and r.net_name not in return_nets}
    for net in return_nets:
        users = [r for r in rails if r.return_net_name == net]
        if any(s.return_pad_names for r in users for s in r.sources):
            solved.add(net)
        else:
            report.findings.append(Finding(
                "return", f"{net} carries no return current (no source has a return pin on it)", nets=(net,)))

    path_nets = set(solved)
    load_refs = set()
    element_refs = {e.ref_des for r in rails for e in getattr(r, "series_elements", [])}
    for rail in rails:
        by_from = {}
        for e in getattr(rail, "series_elements", []):
            by_from.setdefault(e.from_net, []).append(e)
        for load in rail.loads:
            ref = load.component_ref.ref_des
            load_refs.add(ref)
            if not load.total_current:
                continue
            if load.return_net and load.return_net != rail.return_net_name and load.return_pad_names:
                # returns through series elements: complete if the chain reaches a solved return net
                net, chain, seen = load.return_net, [], set()
                while net != rail.return_net_name and len(by_from.get(net, [])) == 1 and net not in seen:
                    seen.add(net)
                    chain.append(net)
                    net = by_from[net][0].to_net
                if net == rail.return_net_name and rail.return_net_name in solved:
                    path_nets.update(chain)
                    continue
                report.findings.append(Finding(
                    "path", f"{ref} ({load.total_current:g} A on {rail.net_name}): its return on "
                            f"{load.return_net} does not reach {rail.return_net_name or 'a return net'} through "
                            f"series elements", ref=ref, nets=(load.return_net,)))
                path_nets.add(load.return_net)
                continue
            own = set(load.pad_names) | set(load.return_pad_names)
            others = {(num, net) for num, net in pad_nets.get(ref, []) if net and num not in own}
            other_nets = sorted({net for _n, net in others if net != rail.net_name})
            if rail.return_net_name and load.return_pad_names and rail.return_net_name in solved:
                continue                                   # its current comes back on a simulated return net
            if rail.return_net_name and rail.return_net_name in other_nets:
                report.findings.append(Finding(
                    "path", f"{ref} ({load.total_current:g} A on {rail.net_name}): its return pins on "
                            f"{rail.return_net_name} are not set", ref=ref, nets=(rail.return_net_name,)))
                continue
            unsimulated = [n for n in other_nets if n not in solved]
            if unsimulated:
                pins = sorted(num for num, net in others if net in unsimulated)
                report.findings.append(Finding(
                    "path", f"{ref} ({load.total_current:g} A on {rail.net_name}): the current returns "
                            f"via pin {', '.join(pins)} on {', '.join(unsimulated)}, which is not simulated",
                    ref=ref, nets=tuple(unsimulated)))
                path_nets.update(unsimulated)

    sources = {s.component_ref.ref_des for r in rails for s in r.sources}
    regulators = {x for r in rails for reg in r.child_regulators
                  for x in (reg.input_ref_des, reg.output_ref_des) if x}
    for ref, pads in sorted(pad_nets.items()):
        if (_prefix(ref) not in POWER_PREFIXES or ref in sources or ref in load_refs or ref in regulators
                or ref in element_refs):
            continue
        nets = sorted({net for _n, net in pads if net in path_nets})
        if len(nets) < 2:
            continue
        comp = components.get(ref)
        if ref in computed_refs or (comp is not None and (comp.power_w is not None or comp.role != "component")):
            continue
        report.findings.append(Finding(
            "part", f"{ref} joins {', '.join(nets)} (on the current path) but has no power: enter it "
                    f"(0 W if negligible)", ref=ref, nets=tuple(nets)))
    return report
