import unittest
import json
import tempfile
import os
from pathlib import Path

from kibsim.core.config_manager import save_config, load_config
from kibsim.core.models import PowerRail, UnifiedSource, UnifiedLoad, VoltageRegulator, ComponentRef

class TestConfigManager(unittest.TestCase):
    
    def setUp(self):
        """Create sample power network configuration."""
        # Create rails
        self.rail_12v = PowerRail(net_name="12V", nominal_voltage=12.0)
        self.rail_5v = PowerRail(net_name="5V", nominal_voltage=5.0)
        self.rail_3v3 = PowerRail(net_name="3V3", nominal_voltage=3.3)
        
        # Add source to 12V
        self.rail_12v.add_source(UnifiedSource(
            component_ref=ComponentRef(ref_des="J1"),
            pad_names=["1", "2"]
        ))
        
        # Add load to 5V
        self.rail_5v.add_load(UnifiedLoad(
            component_ref=ComponentRef(ref_des="U1"),
            total_current=1.5,
            pad_names=["VDD"],
            distribution_mode="UNIFORM"
        ))
        
        # Add regulator from 12V to 5V
        self.rail_12v.add_child_regulator(VoltageRegulator(
            name="Buck1",
            input_rail_name="12V",
            input_ref_des="U2",
            input_pad_names=["VIN"],
            output_rail_name="5V",
            output_ref_des="U2",
            output_pad_names=["VOUT"],
            reg_type="SWITCHING",
            efficiency=0.90
        ))
        
        # Add regulator from 5V to 3V3
        self.rail_5v.add_child_regulator(VoltageRegulator(
            name="LDO1",
            input_rail_name="5V",
            input_ref_des="U3",
            input_pad_names=["IN"],
            output_rail_name="3V3",
            output_ref_des="U3",
            output_pad_names=["OUT"],
            reg_type="LINEAR",
            efficiency=1.0
        ))
        
        self.rails = [self.rail_12v, self.rail_5v, self.rail_3v3]
    
    def test_serialization(self):
        """Test that PowerRail objects can be serialized to JSON."""
        with tempfile.NamedTemporaryFile(mode='w', delete=False, suffix='.json') as f:
            filepath = f.name
        
        try:
            save_config(self.rails, filepath)
            
            # Verify file exists
            self.assertTrue(Path(filepath).exists())
            
            # Load and verify JSON structure
            with open(filepath, 'r') as f:
                data = json.load(f)
            
            self.assertEqual(data["version"], "1.0")
            self.assertEqual(len(data["rails"]), 3)
            
            # Verify 12V rail
            rail_12v = data["rails"][0]
            self.assertEqual(rail_12v["net_name"], "12V")
            self.assertEqual(rail_12v["nominal_voltage"], 12.0)
            self.assertEqual(len(rail_12v["sources"]), 1)
            self.assertEqual(len(rail_12v["child_regulators"]), 1)
            
            # Verify source
            src = rail_12v["sources"][0]
            self.assertEqual(src["ref_des"], "J1")
            self.assertEqual(src["pad_names"], ["1", "2"])
            
            # Verify regulator
            reg = rail_12v["child_regulators"][0]
            self.assertEqual(reg["name"], "Buck1")
            self.assertEqual(reg["reg_type"], "SWITCHING")
            self.assertEqual(reg["efficiency"], 0.90)
            
        finally:
            if Path(filepath).exists():
                os.unlink(filepath)
    
    def test_deserialization(self):
        """Test that JSON can be deserialized to PowerRail objects."""
        with tempfile.NamedTemporaryFile(mode='w', delete=False, suffix='.json') as f:
            filepath = f.name
        
        try:
            save_config(self.rails, filepath)
            loaded_rails = load_config(filepath)
            
            # Verify rail count
            self.assertEqual(len(loaded_rails), 3)
            
            # Verify 12V rail
            rail_12v = loaded_rails[0]
            self.assertEqual(rail_12v.net_name, "12V")
            self.assertEqual(rail_12v.nominal_voltage, 12.0)
            self.assertEqual(len(rail_12v.sources), 1)
            self.assertEqual(len(rail_12v.child_regulators), 1)
            
            # Verify source
            src = rail_12v.sources[0]
            self.assertEqual(src.component_ref.ref_des, "J1")
            self.assertEqual(src.pad_names, ["1", "2"])
            
            # Verify load on 5V
            rail_5v = loaded_rails[1]
            self.assertEqual(len(rail_5v.loads), 1)
            load = rail_5v.loads[0]
            self.assertEqual(load.component_ref.ref_des, "U1")
            self.assertEqual(load.total_current, 1.5)
            self.assertEqual(load.pad_names, ["VDD"])
            
            # Verify regulator
            reg = rail_12v.child_regulators[0]
            self.assertEqual(reg.name, "Buck1")
            self.assertEqual(reg.input_rail_name, "12V")
            self.assertEqual(reg.output_rail_name, "5V")
            self.assertEqual(reg.reg_type, "SWITCHING")
            self.assertEqual(reg.efficiency, 0.90)
            
        finally:
            if Path(filepath).exists():
                os.unlink(filepath)
    
    def test_round_trip(self):
        """Test that save → load → save produces identical results."""
        with tempfile.NamedTemporaryFile(mode='w', delete=False, suffix='.json') as f:
            filepath1 = f.name
        with tempfile.NamedTemporaryFile(mode='w', delete=False, suffix='.json') as f:
            filepath2 = f.name
        
        try:
            # Save original
            save_config(self.rails, filepath1)
            
            # Load and save again
            loaded_rails = load_config(filepath1)
            save_config(loaded_rails, filepath2)
            
            # Compare JSON files
            with open(filepath1, 'r') as f:
                data1 = json.load(f)
            with open(filepath2, 'r') as f:
                data2 = json.load(f)
            
            self.assertEqual(data1, data2)
            
        finally:
            if Path(filepath1).exists():
                os.unlink(filepath1)
            if Path(filepath2).exists():
                os.unlink(filepath2)
    
    def test_empty_rails(self):
        """Test saving and loading empty rails list."""
        with tempfile.NamedTemporaryFile(mode='w', delete=False, suffix='.json') as f:
            filepath = f.name
        
        try:
            save_config([], filepath)
            loaded_rails = load_config(filepath)
            self.assertEqual(len(loaded_rails), 0)
        finally:
            if Path(filepath).exists():
                os.unlink(filepath)
    
    def test_file_not_found(self):
        """Test that FileNotFoundError is raised for missing file."""
        with self.assertRaises(FileNotFoundError):
            load_config("/nonexistent/path/config.json")
    
    def test_return_path_fields_round_trip(self):
        rail = PowerRail("5V", 5.0, return_net_name="GND")
        rail.add_source(UnifiedSource(ComponentRef("J1"), ["1"], return_pad_names=["2"]))
        rail.add_load(UnifiedLoad(ComponentRef("U1"), 1.0, ["VDD"], return_pad_names=["GND", "EP"]))
        rail.add_child_regulator(VoltageRegulator("LDO", "5V", "U3", ["IN"], "3V3", "U3", ["OUT"],
                                                  gnd_ref_des="U3", gnd_pad_names=["GND"]))
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "cfg.json")
            save_config([rail], path)
            r, = load_config(path)
        self.assertEqual(r.return_net_name, "GND")
        self.assertEqual(r.sources[0].return_pad_names, ["2"])
        self.assertEqual(r.loads[0].return_pad_names, ["GND", "EP"])
        self.assertEqual((r.child_regulators[0].gnd_ref_des, r.child_regulators[0].gnd_pad_names), ("U3", ["GND"]))

    def test_simulation_sections_round_trip(self):
        from kibsim.core.config_manager import load_sections
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "cfg.json")
            save_config(self.rails, path, {"dc": {"scale_range_pct": 2.5, "scale_auto": False}})
            self.assertEqual(len(load_config(path)), 3)                  # the rails are unaffected
            self.assertEqual(load_sections(path), {"dc": {"scale_range_pct": 2.5, "scale_auto": False}})
            save_config(self.rails, path)                                  # no sections: the file's are kept
            self.assertEqual(load_sections(path), {"dc": {"scale_range_pct": 2.5, "scale_auto": False}})

    def test_sections_of_other_simulations_are_kept(self):
        """Saving the DC power tree must not drop the impedance settings, and vice versa."""
        from kibsim.core.config_manager import load_sections, save_sections
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "cfg.json")
            save_sections(path, {"impedance": {"tolerance_pct": 10.0}})     # new file: no rails yet
            self.assertEqual(load_config(path), [])
            save_config(self.rails, path, {"dc": {"scale_auto": True}})
            self.assertEqual(load_sections(path), {"impedance": {"tolerance_pct": 10.0},
                                                   "dc": {"scale_auto": True}})
            save_sections(path, {"impedance": {"tolerance_pct": 5.0}})
            self.assertEqual(len(load_config(path)), 3)                   # rails untouched
            self.assertEqual(load_sections(path)["impedance"], {"tolerance_pct": 5.0})
            self.assertEqual(load_sections(path)["dc"], {"scale_auto": True})

    def test_old_config_without_return_fields(self):
        """Configs written before the return path load with it switched off."""
        old = {"version": "1.0", "rails": [{
            "net_name": "5V", "nominal_voltage": 5.0,
            "sources": [{"ref_des": "J1", "pad_names": ["1"]}],
            "loads": [{"ref_des": "U1", "total_current": 1.0, "pad_names": ["1"], "distribution_mode": "UNIFORM"}],
            "child_regulators": [{"name": "U3", "input_rail_name": "5V", "input_ref_des": "U3", "input_pad_names": ["1"],
                                  "output_rail_name": "3V3", "output_ref_des": "U3", "output_pad_names": ["2"],
                                  "reg_type": "LINEAR", "efficiency": 0.85}]}]}
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "old.json")
            with open(path, "w") as f:
                json.dump(old, f)
            r, = load_config(path)
        self.assertEqual(r.return_net_name, "")
        self.assertEqual(r.sources[0].return_pad_names, [])
        self.assertEqual(r.loads[0].return_pad_names, [])
        self.assertEqual(r.child_regulators[0].gnd_pad_names, [])

    def test_invalid_version(self):
        """Test that ValueError is raised for unsupported version."""
        with tempfile.NamedTemporaryFile(mode='w', delete=False, suffix='.json') as f:
            filepath = f.name
            json.dump({"version": "99.0", "rails": []}, f)
        
        try:
            with self.assertRaises(ValueError):
                load_config(filepath)
        finally:
            if Path(filepath).exists():
                os.unlink(filepath)

if __name__ == '__main__':
    unittest.main()
