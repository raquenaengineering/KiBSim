
import importlib.util
import pathlib
import unittest


class TestPluginStructure(unittest.TestCase):
    def test_imports(self):
        """test that the main modules can be imported"""
        try:
            from kibsim.core import models, config_manager
            from kibsim.kicad import discovery, extractor
            from kibsim.simulation import mesh, solver, system
            from kibsim.visualization import layer_grid
        except ImportError as e:
            self.fail(f"Failed to import Core Modules: {e}")

    def test_ui_import(self):
        """test that the UI modules can be imported (requires PySide6)"""
        try:
            from kibsim.ui import main_window, power_tree_panel, component_selector, regulator_dialog, results_view
            from kibsim import app
        except ImportError as e:
            self.fail(f"Failed to import UI Modules: {e}")

    def test_plugin_icons_exist_with_declared_sizes(self):
        """Every icon in plugin.json exists, and kibsim-<N>.png really is N x N."""
        import json
        import re
        from PySide6.QtGui import QImage
        root = pathlib.Path(__file__).resolve().parent.parent
        manifest = json.loads((root / "plugin.json").read_text(encoding="utf-8"))
        for action in manifest["actions"]:
            for key in ("icons-light", "icons-dark"):
                for rel in action[key]:
                    img = QImage(str(root / rel))
                    self.assertFalse(img.isNull(), f"{rel} missing or unreadable")
                    m = re.search(r"-(\d+)\.png$", rel)
                    if m:
                        self.assertEqual((img.width(), img.height()), (int(m[1]),) * 2, rel)

    def test_no_wx_left(self):
        """The plugin must not depend on wxPython (KiCad 11 ships none)."""
        root = pathlib.Path(__file__).resolve().parent.parent
        offenders = [str(p.relative_to(root)) for p in (root / "kibsim").rglob("*.py")
                     if "import wx" in p.read_text(encoding="utf-8")]
        self.assertEqual(offenders, [])


if __name__ == '__main__':
    unittest.main()
