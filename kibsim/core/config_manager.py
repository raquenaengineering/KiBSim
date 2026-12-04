import json
from typing import List, Optional
from pathlib import Path

from kibsim.core.models import PowerRail, UnifiedSource, UnifiedLoad, VoltageRegulator, ComponentRef

CONFIG_VERSION = "1.0"

def save_config(rails: List[PowerRail], filepath: str, sections: Optional[dict] = None):
    """
    Save power network configuration to JSON file.

    Args:
        rails: List of PowerRail objects to serialize (shared by all simulations)
        filepath: Path to save JSON file
        sections: settings of individual simulations, one section each,
            e.g. {"dc": {"scale_range_pct": 5.0, "scale_auto": False}}
    """
    config = {
        "version": CONFIG_VERSION,
        "rails": [_rail_to_dict(rail) for rail in rails]
    }
    # Keep the sections of the other simulations already in the file
    config.update(_existing_sections(filepath))
    for name, values in (sections or {}).items():
        if name not in ("version", "rails"):
            config[name] = values

    with open(filepath, 'w') as f:
        json.dump(config, f, indent=2)


def _existing_sections(filepath) -> dict:
    try:
        return load_sections(filepath)
    except (OSError, ValueError):
        return {}


def save_sections(filepath: str, sections: dict):
    """Write simulation settings sections into the config file, leaving the rails and the
    other sections as they are (a new file gets an empty rail list)."""
    try:
        with open(filepath, 'r') as f:
            config = json.load(f)
    except (OSError, ValueError):
        config = {"version": CONFIG_VERSION, "rails": []}
    for name, values in sections.items():
        if name not in ("version", "rails"):
            config[name] = values
    with open(filepath, 'w') as f:
        json.dump(config, f, indent=2)

def load_config(filepath: str) -> List[PowerRail]:
    """
    Load power network configuration from JSON file.
    
    Args:
        filepath: Path to JSON config file
        
    Returns:
        List of PowerRail objects
        
    Raises:
        FileNotFoundError: If config file doesn't exist
        ValueError: If config file is invalid
    """
    if not Path(filepath).exists():
        raise FileNotFoundError(f"Config file not found: {filepath}")
    
    with open(filepath, 'r') as f:
        config = json.load(f)
    
    # Validate version
    version = config.get("version", "unknown")
    if version != CONFIG_VERSION:
        raise ValueError(f"Unsupported config version: {version}")
    
    # Deserialize rails
    rails = [_dict_to_rail(rail_dict) for rail_dict in config.get("rails", [])]
    return rails


def load_sections(filepath: str) -> dict:
    """Settings sections of the individual simulations (e.g. "dc"), {} if none.

    Files written before sections existed simply have none: defaults apply.
    """
    with open(filepath, 'r') as f:
        config = json.load(f)
    return {k: v for k, v in config.items() if k not in ("version", "rails") and isinstance(v, dict)}

def _rail_to_dict(rail: PowerRail) -> dict:
    """Convert PowerRail to dictionary."""
    return {
        "net_name": rail.net_name,
        "nominal_voltage": rail.nominal_voltage,
        "return_net_name": rail.return_net_name,
        "sources": [_source_to_dict(src) for src in rail.sources],
        "loads": [_load_to_dict(load) for load in rail.loads],
        "child_regulators": [_regulator_to_dict(reg) for reg in rail.child_regulators]
    }

def _dict_to_rail(data: dict) -> PowerRail:
    """Convert dictionary to PowerRail."""
    rail = PowerRail(
        net_name=data["net_name"],
        nominal_voltage=data.get("nominal_voltage", 0.0),
        return_net_name=data.get("return_net_name", ""),   # older configs: no return path
    )
    
    # Deserialize sources
    for src_dict in data.get("sources", []):
        rail.sources.append(_dict_to_source(src_dict))
    
    # Deserialize loads
    for load_dict in data.get("loads", []):
        rail.loads.append(_dict_to_load(load_dict))
    
    # Deserialize regulators
    for reg_dict in data.get("child_regulators", []):
        rail.child_regulators.append(_dict_to_regulator(reg_dict))
    
    return rail

def _source_to_dict(source: UnifiedSource) -> dict:
    """Convert UnifiedSource to dictionary."""
    return {
        "ref_des": source.component_ref.ref_des,
        "pad_names": source.pad_names,
        "return_pad_names": source.return_pad_names,
    }

def _dict_to_source(data: dict) -> UnifiedSource:
    """Convert dictionary to UnifiedSource."""
    return UnifiedSource(
        component_ref=ComponentRef(ref_des=data["ref_des"]),
        pad_names=data.get("pad_names", []),
        return_pad_names=data.get("return_pad_names", []),
    )

def _load_to_dict(load: UnifiedLoad) -> dict:
    """Convert UnifiedLoad to dictionary."""
    return {
        "ref_des": load.component_ref.ref_des,
        "total_current": load.total_current,
        "pad_names": load.pad_names,
        "distribution_mode": load.distribution_mode,
        "return_pad_names": load.return_pad_names,
    }

def _dict_to_load(data: dict) -> UnifiedLoad:
    """Convert dictionary to UnifiedLoad."""
    return UnifiedLoad(
        component_ref=ComponentRef(ref_des=data["ref_des"]),
        total_current=data.get("total_current", 0.0),
        pad_names=data.get("pad_names", []),
        distribution_mode=data.get("distribution_mode", "UNIFORM"),
        return_pad_names=data.get("return_pad_names", []),
    )

def _regulator_to_dict(reg: VoltageRegulator) -> dict:
    """Convert VoltageRegulator to dictionary."""
    return {
        "name": reg.name,
        "input_rail_name": reg.input_rail_name,
        "input_ref_des": reg.input_ref_des,
        "input_pad_names": reg.input_pad_names,
        "output_rail_name": reg.output_rail_name,
        "output_ref_des": reg.output_ref_des,
        "output_pad_names": reg.output_pad_names,
        "reg_type": reg.reg_type,
        "efficiency": reg.efficiency,
        "gnd_ref_des": reg.gnd_ref_des,
        "gnd_pad_names": reg.gnd_pad_names,
    }

def _dict_to_regulator(data: dict) -> VoltageRegulator:
    """Convert dictionary to VoltageRegulator."""
    return VoltageRegulator(
        name=data["name"],
        input_rail_name=data["input_rail_name"],
        input_ref_des=data["input_ref_des"],
        input_pad_names=data.get("input_pad_names", []),
        output_rail_name=data["output_rail_name"],
        output_ref_des=data["output_ref_des"],
        output_pad_names=data.get("output_pad_names", []),
        reg_type=data.get("reg_type", "LINEAR"),
        efficiency=data.get("efficiency", 0.85),
        gnd_ref_des=data.get("gnd_ref_des", ""),
        gnd_pad_names=data.get("gnd_pad_names", []),
    )
