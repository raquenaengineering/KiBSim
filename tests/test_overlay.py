"""Front silkscreen and solder mask over the result views: extraction from (fake) KiCad API
objects, the mask region, the overlay items in the 2D/3D views and their check boxes, and the
"view" section of the config."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from PySide6.QtWidgets import QApplication

from kibsim.kicad.overlay import F_CU, F_MASK, F_SILKS, BoardOverlay, extract_front_overlay

app = QApplication.instance() or QApplication([])

NM = 1e6


def v(x, y):
    return SimpleNamespace(x=int(x * NM), y=int(y * NM))


def seg(layer, x0, y0, x1, y1):
    return SimpleNamespace(layer=layer, start=v(x0, y0), end=v(x1, y1))


def rect(layer, x0, y0, x1, y1):
    return SimpleNamespace(layer=layer, top_left=v(x0, y0), bottom_right=v(x1, y1))


class FakeText:
    """A board text / footprint field: proto with a base 'text' message (visible or not)."""

    def __init__(self, layer, visible=True, text="R1"):
        from kipy.proto.common.types import base_types_pb2
        self.layer = layer
        msg = base_types_pb2.Text()
        msg.text = text
        msg.attributes.visible = visible
        self.proto = SimpleNamespace(text=msg, HasField=lambda name: name == "text")


class FakeField:
    """A footprint field as KiCad 10 sends it: visibility on the field, the text's flag always True."""

    def __init__(self, layer, visible, text):
        from kipy.proto.board import board_types_pb2
        self.layer = layer
        self.text = FakeText(layer, True, text)
        self.proto = board_types_pb2.Field()
        self.proto.visible = visible


class FakeClient:
    """Answers GetTextAsShapes with one stroke per text (a 1 mm segment at x = index)."""

    def __init__(self):
        self.requests = 0

    def send(self, cmd, reply_type):
        self.requests += 1
        reply = reply_type()
        for i, _t in enumerate(cmd.text):
            e = reply.text_with_shapes.add()
            s = e.shapes.shapes.add()
            s.segment.start.x_nm, s.segment.start.y_nm = int(i * NM), 0
            s.segment.end.x_nm, s.segment.end.y_nm = int((i + 1) * NM), 0
        return reply


class FakePad:
    def __init__(self, layers, x0, y0, x1, y1):
        self.padstack = SimpleNamespace(layers=layers)
        self.box = (x0, y0, x1, y1)


class FakeBoard:
    def __init__(self):
        self.client = FakeClient()
        self.pads_asked = None
        self.pads = [FakePad([F_CU, F_MASK], 10, 10, 12, 12),      # SMD pad: opening
                     FakePad([F_CU], 20, 10, 24, 14),               # copper only (mask drawn apart)
                     FakePad([F_MASK], 19.9, 9.9, 24.1, 14.1)]      # mask-only pad: opening
        fields_ref = FakeField(F_SILKS, True, "Q1")
        fields_val = FakeField(50, True, "BSC")                  # F.Fab: not silk
        hidden = FakeField(F_SILKS, False, "x")                  # hidden field (its text's own flag stays True)
        self.fp = SimpleNamespace(
            reference_field=fields_ref, value_field=fields_val,
            definition=SimpleNamespace(shapes=[seg(F_SILKS, 9, 9, 25, 9), seg(52, 0, 0, 1, 1)],
                                       texts=[hidden], pads=self.pads))

    def get_shapes(self):
        return [seg(F_SILKS, 0, 0, 5, 0), seg(44, 0, 0, 50, 0), rect(F_MASK, 30, 30, 32, 32)]

    def get_text(self):
        return [FakeText(F_SILKS, True, "REV A"), FakeText(36, True, "back")]

    def get_footprints(self):
        return [self.fp]

    def get_pad_shapes_as_polygons(self, pads, layer):
        self.pads_asked = (list(pads), layer)

        def poly(p):
            x0, y0, x1, y1 = p.box
            nodes = [SimpleNamespace(has_arc=False, point=v(x, y)) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
            return SimpleNamespace(outline=SimpleNamespace(nodes=nodes, closed=True))
        return [poly(p) for p in pads]


class TestExtraction(unittest.TestCase):
    def test_front_silk_and_mask_openings(self):
        board = FakeBoard()
        ov = extract_front_overlay(board)
        # silk: board segment, footprint segment, and 2 texts (board "REV A", reference "Q1") as strokes
        self.assertEqual(len(ov.silk), 4)
        self.assertEqual(board.client.requests, 1)                       # all texts in one request
        # mask: the F.Mask rectangle + the 2 pads on F.Mask (not the copper-only pad)
        self.assertEqual(len(ov.mask_openings), 3)
        self.assertEqual(len(board.pads_asked[0]), 2)
        self.assertEqual(board.pads_asked[1], F_MASK)
        self.assertTrue(ov)

    def test_no_board_or_failing_api_gives_empty_overlay(self):
        self.assertFalse(extract_front_overlay(None))

        class Broken:
            def get_shapes(self):
                raise RuntimeError("API down")

            def get_footprints(self):
                raise RuntimeError("API down")
        logs = []
        ov = extract_front_overlay(Broken(), log=logs.append)
        self.assertFalse(ov)
        self.assertTrue(any("unavailable" in l for l in logs))

    def test_mask_region_is_board_minus_openings(self):
        outline = [np.array([(0, 0), (40, 0), (40, 20), (0, 20), (0, 0)], float)]
        ov = BoardOverlay(mask_openings=[np.array([(5, 5), (10, 5), (10, 10), (5, 10), (5, 5)], float),
                                         np.array([(8, 8), (12, 8), (12, 12), (8, 12), (8, 8)], float)])
        region = ov.mask_region(outline)
        self.assertAlmostEqual(region.area, 800 - (25 + 16 - 4))
        self.assertIsNone(BoardOverlay().mask_region([]))


def _overlay():
    return BoardOverlay(silk=[np.array([(1, 1), (3, 1)], np.float32), np.array([(1, 2), (3, 2)], np.float32)],
                        mask_openings=[np.array([(0.5, -0.5), (1.5, -0.5), (1.5, 0.5), (0.5, 0.5), (0.5, -0.5)])])


def _rail_result():
    from kibsim.simulation.mesh import Mesh
    from kibsim.simulation.system import RailResult
    m = Mesh()
    m.grid_origin, m.grid_step = (0.0, 0.0), 1.0
    res = {}
    for nid, (xi, yi, lid) in enumerate([(0, 0, F_CU), (1, 0, F_CU), (0, 0, 34), (1, 0, 34)]):
        m.nodes.append(nid)
        m.node_map[(xi, yi, lid)] = nid
        m.node_coords[nid] = (float(xi), float(yi), lid)
        res[nid] = 3.3 - 0.01 * nid
    return RailResult("+3V3", m, res, min(res.values()), max(res.values()))


OUTLINE = [np.array([(-1, -1), (4, -1), (4, 3), (-1, 3), (-1, -1)], float)]
STACKUP = {"copper": {F_CU: {"name": "F.Cu"}, 34: {"name": "B.Cu"}}, "layer_order": [F_CU, 34]}


class TestViews(unittest.TestCase):
    def test_silk_on_every_map_mask_only_on_fcu(self):
        from kibsim.ui.results_view import RailResultsWidget
        view = RailResultsWidget(_rail_result(), STACKUP, 5.0, board_outline=OUTLINE, overlay=_overlay())
        f_cu, b_cu = view.layer_plots
        self.assertIsNotNone(f_cu.silk_item)
        self.assertIsNotNone(b_cu.silk_item)
        self.assertIsNotNone(f_cu.mask_item)
        self.assertIsNone(b_cu.mask_item)
        self.assertTrue(f_cu.silk_item.isVisible() and f_cu.mask_item.isVisible())
        view.set_overlay_visible(silk=False, mask=True)
        self.assertFalse(f_cu.silk_item.isVisible() or b_cu.silk_item.isVisible())
        self.assertTrue(f_cu.mask_item.isVisible())
        view.set_overlay_visible(silk=True, mask=False)
        self.assertFalse(f_cu.mask_item.isVisible())
        v3d = view.view_3d
        if v3d.color_bar is not None:                     # 3D needs PyOpenGL
            self.assertIsNotNone(v3d.silk_item)
            self.assertIsNotNone(v3d.mask_item)
            self.assertFalse(v3d.mask_item.visible())

    def test_initial_visibility_and_no_overlay(self):
        from kibsim.ui.results_view import RailResultsWidget
        view = RailResultsWidget(_rail_result(), STACKUP, 5.0, board_outline=OUTLINE, overlay=_overlay(),
                                 silk_visible=False, mask_visible=False)
        self.assertFalse(view.layer_plots[0].silk_item.isVisible())
        self.assertFalse(view.layer_plots[0].mask_item.isVisible())
        bare = RailResultsWidget(_rail_result(), STACKUP, 5.0, board_outline=OUTLINE)
        self.assertIsNone(bare.layer_plots[0].silk_item)
        self.assertIsNone(bare.layer_plots[0].mask_item)
        bare.set_overlay_visible(False, False)            # nothing to hide: no error

    def test_mask_image_for_3d(self):
        from kibsim.ui.results_view import MASK_RGBA, mask_rgba
        region = BoardOverlay(mask_openings=[np.array([(0, 0), (5, 0), (5, 5), (0, 5), (0, 0)], float)]).mask_region(
            [np.array([(0, 0), (10, 0), (10, 10), (0, 10), (0, 0)], float)])
        img, step = mask_rgba(region, (0, 0, 10, 10))
        self.assertEqual(img.shape[2], 4)
        i_open, i_mask = int(2.5 / step), int(7.5 / step)
        self.assertEqual(img[i_open, i_open, 3], 0)                  # opening: clear
        self.assertEqual(tuple(img[i_mask, i_mask]), MASK_RGBA)      # mask: translucent green

    def test_slim_result_keeps_the_overlay(self):
        from kibsim.simulation.process import slim_result
        from kibsim.simulation.system import SystemResult
        ov = _overlay()
        slim = slim_result(SystemResult(stackup={}, board_overlay=ov))
        self.assertIs(slim.board_overlay, ov)


class TestCheckBoxesAndConfig(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.project = SimpleNamespace(path=self.tmp.name, name="board")

    def tearDown(self):
        self.tmp.cleanup()

    def test_dc_window_view_section(self):
        from kibsim.ui.main_window import MainWindow
        win = MainWindow(board_adapter=None, project=None)
        self.assertNotIn("view", win.dc_settings())                  # default, not in the file: left out
        win.chk_mask.setChecked(False)
        self.assertEqual(win.dc_settings()["view"], {"silkscreen": True, "solder_mask": False})
        other = MainWindow(board_adapter=None, project=None)
        other.apply_settings({"view": {"silkscreen": False, "solder_mask": True}})
        self.assertFalse(other.chk_silk.isChecked())
        self.assertTrue(other.chk_mask.isChecked())
        other.chk_silk.setChecked(True)                               # back to default, but in the file
        self.assertIn("view", other.dc_settings())
        for w in (win, other):
            w.close()

    def test_dc_window_toggles_built_views(self):
        from kibsim.ui.main_window import MainWindow, _LazyRailPage
        from kibsim.ui.results_view import RailResultsWidget
        win = MainWindow(board_adapter=None, project=None)
        page = _LazyRailPage(lambda: RailResultsWidget(_rail_result(), STACKUP, 5.0, board_outline=OUTLINE,
                                                       overlay=_overlay()))
        win.results_tabs.addTab(page, "+3V3")
        page.ensure_built()
        win.chk_silk.setChecked(False)
        self.assertFalse(page.view.layer_plots[0].silk_item.isVisible())
        win.chk_silk.setChecked(True)
        self.assertTrue(page.view.layer_plots[0].silk_item.isVisible())
        win.close()

    def test_impedance_window_silk_setting(self):
        from kibsim.core.config_manager import read_config_json, save_sections
        from kibsim.ui.impedance_window import ImpedanceWindow
        path = Path(self.tmp.name) / "board.kibsim.json"
        save_sections(str(path), {"view": {"silkscreen": True, "solder_mask": False}})
        win = ImpedanceWindow(None, project=self.project)
        self.assertTrue(win.chk_silk.isChecked())
        win.chk_silk.setChecked(False)
        win.save_settings()
        saved = read_config_json(str(path))
        # the DC windows' mask setting in the shared section is kept
        self.assertEqual(saved["view"], {"silkscreen": False, "solder_mask": False})
        self.assertTrue(win.config_is_saved())
        win.close()


if __name__ == "__main__":
    unittest.main()
