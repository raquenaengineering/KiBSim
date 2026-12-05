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

    return_pad_names: pads of the same footprint where the load's current goes back: on the
    rail's return net (its GND pins), or on return_net. The load sees V(pads) - V(return pads).

    return_net: the net the return pads are on, if not the rail's return net – e.g. the drain
    net of a low-side switch. That net must lead to the rail's return net through series
    elements (SeriesElement) of the rail. "": the rail's return net.
    """
    component_ref: ComponentRef
    total_current: float = 0.0
    pad_names: List[str] = field(default_factory=list)
    distribution_mode: str = "UNIFORM"
    return_pad_names: List[str] = field(default_factory=list)
    return_net: str = ""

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
class SeriesElement:
    """A part the rail's return current passes through: a low-side MOSFET switch, a shunt
    resistor, a fuse... joining two nets with a resistance.

    The current enters at from_pads (on from_net, e.g. the MOSFET's drain) and leaves at
    to_pads (on to_net, e.g. its source pins on GND), towards the rail's return net. It carries
    the current of every load of the rail whose return passes through it; it dissipates
    I² R(T) in its footprint, with R(T) = resistance_ohm x (1 + temp_coeff x (T - 25 °C)).
    """
    name: str
    ref_des: str
    from_net: str
    from_pads: List[str]
    to_net: str
    to_pads: List[str]
    resistance_ohm: float
    temp_coeff: float = 0.0          # 1/K, e.g. 0.005 for +0.5 %/K (R_DS(on) ~1.5x at 125 °C)

    def resistance_at(self, temp_c: Optional[float]) -> float:
        if temp_c is None or not self.temp_coeff:
            return self.resistance_ohm
        return self.resistance_ohm * max(0.0, 1.0 + self.temp_coeff * (temp_c - 25.0))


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
    # Parts the rail's return current passes through (low-side switches, shunts...)
    series_elements: List[SeriesElement] = field(default_factory=list)
    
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

