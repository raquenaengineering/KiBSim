from dataclasses import dataclass, field
from typing import List, Optional

@dataclass
class ComponentRef:
    """Reference to a specific footprint component on the board."""
    ref_des: str
    
    def __hash__(self):
        return hash(self.ref_des)
    
    def __eq__(self, other):
        if not isinstance(other, ComponentRef):
            return False
        return self.ref_des == other.ref_des

@dataclass
class UnifiedSource:
    """
    Represents a component acting as a voltage source.
    Voltage is defined by the parent PowerRail.

    return_pad_names: pads of the same footprint on the rail's return net (e.g. the GND
    pin of the input connector). The source's voltage is relative to them; on a top-level
    source they are the 0 V reference of the return net. Empty: no return path simulated.
    """
    component_ref: ComponentRef
    pad_names: List[str] = field(default_factory=list)
    return_pad_names: List[str] = field(default_factory=list)

@dataclass
class UnifiedLoad:
    """
    Represents a component acting as a current load.
    distribution_mode: 'UNIFORM' divides current equally among enabled pads.

    return_pad_names: pads of the same footprint on the rail's return net, where the
    load's current goes back (its GND pins). The load sees V(pads) - V(return pads).
    """
    component_ref: ComponentRef
    total_current: float = 0.0
    pad_names: List[str] = field(default_factory=list)
    distribution_mode: str = "UNIFORM"
    return_pad_names: List[str] = field(default_factory=list)

@dataclass
class VoltageRegulator:
    """
    Represents a voltage regulator connecting two PowerRails.
    Input/Output are defined by component RefDes and specific pads.
    """
    name: str  # Name of the regulator instance (e.g. "Buck 1")
    
    input_rail_name: str
    input_ref_des: str
    input_pad_names: List[str]
    
    output_rail_name: str
    output_ref_des: str
    output_pad_names: List[str]
    
    reg_type: str = "LINEAR"  # "LINEAR" or "SWITCHING"
    efficiency: float = 0.85  # Only used if SWITCHING. 0.0-1.0

    # GND pin(s): the output voltage is regulated relative to them, and the regulator
    # draws I_out - I_in from the return net there (Kirchhoff: I_in + I_gnd = I_out;
    # ~0 for a linear regulator). Empty: no return path simulated for this regulator.
    gnd_ref_des: str = ""
    gnd_pad_names: List[str] = field(default_factory=list)

@dataclass
class PowerRail:
    """
    High-level representation of a power domain.

    return_net_name: net the rail's current returns on (e.g. "GND"). Several rails can
    share it; it is simulated once with all their return currents. Empty: the rail is
    simulated on its own, voltages absolute (no return path).
    """
    net_name: str
    nominal_voltage: float = 0.0
    return_net_name: str = ""
    sources: List[UnifiedSource] = field(default_factory=list)
    loads: List[UnifiedLoad] = field(default_factory=list)
    # Regulators where this rail is the INPUT
    child_regulators: List[VoltageRegulator] = field(default_factory=list)
    
    def add_source(self, source: UnifiedSource):
        self.sources.append(source)
    
    def add_load(self, load: UnifiedLoad):
        self.loads.append(load)
    
    def add_child_regulator(self, reg: VoltageRegulator):
        self.child_regulators.append(reg)

def generate_regulator_name(input_ref_des: str, output_ref_des: str, output_rail_name: str = "") -> str:
    """
    Generate a regulator name based on input and output components and rails.
    If input == output, name is "input (output_rail)".
    Otherwise, name is "input -> output (output_rail)".
    """
    name = ""
    if not input_ref_des:
        name = output_ref_des if output_ref_des else ""
    elif not output_ref_des:
        name = input_ref_des
    elif input_ref_des == output_ref_des:
        name = input_ref_des
    else:
        name = f"{input_ref_des} -> {output_ref_des}"
        
    if output_rail_name:
        name += f" ({output_rail_name})"
        
    return name

