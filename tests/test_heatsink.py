"""Solder-mask openings as KiCad makes them (kicad.mask), and a heatsink pressed on the board over
an area (paste / adhesive), checked against series-resistance formulas."""
import math
import unittest
from types import SimpleNamespace

import numpy as np
from shapely.geometry import box

from kibsim.kicad.mask import (
    B_MASK, F_MASK, SMM_MASKED, SMM_UNMASKED, ExposedPad, MaskSettings, mask_openings, parse_mask_settings,
)
from kibsim.thermal.model import (
    COURTYARD, ComponentThermal, ThermalBoard, ThermalModel, ThermalSettings, contact_area,
)

F, B = 3, 34
NM = 1e6


def v(x, y):
    return SimpleNamespace(x=int(round(x * NM)), y=int(round(y * NM)))


def ring(x0, y0, x1, y1):
    return np.array([(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)], float)


# ------------------------------------------------------------------ mask openings

def fake_pad(layers, rect, number="1", net="GND", mode=0, margin=None, drill=None, side="top"):
    from kipy.proto.board import board_types_pb2
    ps = board_types_pb2.PadStack()
    outer = ps.front_outer_layers if side == "top" else ps.back_outer_layers
    outer.solder_mask_mode = mode
    if margin is not None:
        outer.solder_mask_settings.solder_mask_margin.value_nm = int(margin * NM)
    padstack = SimpleNamespace(layers=layers, proto=ps,
                               drill=SimpleNamespace(diameter=v(drill, drill)) if drill else None)
    return SimpleNamespace(padstack=padstack, number=number, net=SimpleNamespace(name=net), rect=rect)


def fake_via(x, y, dia=0.6, front=0, back=0):
    from kipy.proto.board import board_types_pb2
    proto = board_types_pb2.Via()
    proto.pad_stack.front_outer_layers.solder_mask_mode = front
    proto.pad_stack.back_outer_layers.solder_mask_mode = back
    return SimpleNamespace(proto=proto, position=v(x, y),
                           padstack=SimpleNamespace(copper_layers=[SimpleNamespace(size=v(dia, dia))]))


class FakeBoard:
    def __init__(self, pads, vias=(), shapes=(), fp_shapes=()):
        self.fp = SimpleNamespace(reference_field=SimpleNamespace(text=SimpleNamespace(value="U1")),
                                  definition=SimpleNamespace(pads=list(pads), shapes=list(fp_shapes)))
        self.vias, self.shapes = list(vias), list(shapes)

    def get_footprints(self):
        return [self.fp]

    def get_shapes(self):
        return self.shapes

    def get_vias(self):
        return self.vias

    def get_pad_shapes_as_polygons(self, pads, layer):
        out = []
        for p in pads:
            x0, y0, x1, y1 = p.rect
            nodes = [SimpleNamespace(has_arc=False, point=v(x, y)) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
            out.append(SimpleNamespace(outline=SimpleNamespace(nodes=nodes, closed=True)))
        return out


def area(polys):
    from shapely.ops import unary_union
    return unary_union(polys).area if polys else 0.0


class TestMaskSettings(unittest.TestCase):
    def test_kicad10_format(self):
        s = parse_mask_settings("(setup (pad_to_mask_clearance 0.05) (tenting (front yes) (back no)) (x))")
        self.assertEqual((s.pad_to_mask_clearance, s.tented_top, s.tented_bottom), (0.05, True, False))

    def test_older_formats_and_defaults(self):
        s = parse_mask_settings("(setup (tenting front) (pad_to_mask_clearance 0))")
        self.assertEqual((s.tented_top, s.tented_bottom), (True, False))
        s = parse_mask_settings("(setup (tenting none))")
        self.assertEqual((s.tented_top, s.tented_bottom), (False, False))
        self.assertEqual(parse_mask_settings(""), MaskSettings())


class TestMaskOpenings(unittest.TestCase):
    def test_pads_follow_the_mask_layer_not_the_copper(self):
        board = FakeBoard([
            fake_pad([F, F_MASK], (0, 0, 1, 1), "1"),                 # SMD pad: open
            fake_pad([F], (2, 0, 6, 4), "5", "DRAIN"),                # copper only: covered
            fake_pad([F_MASK], (1.9, -0.1, 6.1, 4.1), ""),            # mask-only pad: open, no copper
            fake_pad([F, F_MASK], (8, 0, 9, 1), "6", mode=SMM_MASKED),   # forced masked: covered
            fake_pad([F], (10, 0, 11, 1), "7", mode=SMM_UNMASKED),       # forced unmasked: open
        ])
        polys, exposed = mask_openings(board, "top")
        self.assertAlmostEqual(area(polys), 1 + 4.2 * 4.2 + 1, places=6)
        self.assertEqual(sorted(p.number for p in exposed), ["", "1", "7"])
        self.assertEqual(mask_openings(board, "bottom")[0], [])          # nothing on B.Mask

    def test_margins(self):
        board = FakeBoard([fake_pad([F, F_MASK], (0, 0, 1, 1), "1"),
                           fake_pad([F, F_MASK], (5, 0, 6, 1), "2", margin=0.0)])     # own margin wins
        polys, _ = mask_openings(board, "top", MaskSettings(pad_to_mask_clearance=0.1))
        grown = 1.2 * 1.2 - (4 - math.pi) * 0.1 ** 2                  # rounded corners
        self.assertAlmostEqual(area(polys), grown + 1.0, places=3)

    def test_vias_and_graphics(self):
        from tests.test_overlay import rect as shape_rect
        vias = [fake_via(0, 0), fake_via(5, 0, front=SMM_UNMASKED)]
        board = FakeBoard([], vias=vias, shapes=[shape_rect(F_MASK, 10, 10, 12, 12)],
                          fp_shapes=[shape_rect(B_MASK, 20, 20, 21, 21)])
        tented, _ = mask_openings(board, "top", MaskSettings())
        self.assertAlmostEqual(area(tented), math.pi * 0.09 + 4.0, places=2)     # forced-open via + graphic
        untented, _ = mask_openings(board, "top", MaskSettings(tented_top=False))
        self.assertAlmostEqual(area(untented), 2 * math.pi * 0.09 + 4.0, places=2)
        bottom, _ = mask_openings(board, "bottom", MaskSettings())
        self.assertAlmostEqual(area(bottom), 1.0, places=6)                     # footprint graphic on B.Mask

    def test_exposed_pad_details(self):
        board = FakeBoard([fake_pad([F, B, F_MASK, B_MASK], (0, 0, 2, 2), "1", "+24V", drill=1.0, side="bottom")])
        _, exposed = mask_openings(board, "bottom")
        self.assertEqual((exposed[0].ref, exposed[0].net, exposed[0].through_hole), ("U1", "+24V", True))


# ------------------------------------------------------------------ contact area

class TestContactArea(unittest.TestCase):
    def test_courtyard_preferred_and_clipped(self):
        outline = box(0, 0, 60, 20)
        g = [(COURTYARD["bottom"], ring(10, 5, 30, 15)), (17, ring(-20, -40, 80, 60))]
        self.assertAlmostEqual(contact_area("bottom", g, outline).area, 200.0)
        # no courtyard: the closed graphics (the 100 x 100 drawing), clipped to the board
        self.assertAlmostEqual(contact_area("bottom", g[1:], outline).area, 1200.0)
        # a courtyard on the other side does not count
        self.assertAlmostEqual(contact_area("top", g, outline).area, 1200.0)
        lines = [(17, np.array([(0, 0), (10, 0)], float)), (17, np.array([(10, 0), (10, 10)], float))]
        self.assertAlmostEqual(contact_area("top", lines, None).area, 50.0)   # convex hull of open lines
        self.assertIsNone(contact_area("top", [], outline))

    def test_holes_in_the_contact_face(self):
        """Outlines inside the courtyard are holes (clearances around through-hole pads); an outline
        inside a hole is contact again."""
        from shapely.geometry import Point
        outline = box(0, 0, 60, 20)
        circle = np.asarray(Point(10, 10).buffer(3, quad_segs=32).exterior.coords)
        cy = COURTYARD["bottom"]
        g = [(cy, ring(-20, -40, 80, 60)), (cy, circle), (cy, ring(40, 5, 50, 15)), (cy, ring(43, 8, 47, 12))]
        geom = contact_area("bottom", g, outline)
        hole = Point(10, 10).buffer(3, quad_segs=32).area
        self.assertAlmostEqual(geom.area, 1200 - hole - 100 + 16, places=6)
        # a hole around an exposed through-hole pad: no warning for it
        from kibsim.thermal.coupled import contact_warnings
        tb = SimpleNamespace(exposed_pads={"bottom": [ExposedPad("J1", "1", "GND", box(8, 8, 12, 12), True),
                                                      ExposedPad("J1", "2", "+24V", box(41, 6, 42, 7), True)]})
        self.assertEqual(contact_warnings(tb, "HS1", {"side": "bottom", "geom": geom}), [])


# ------------------------------------------------------------------ heatsink in the model

def stack(t_mask=0.02):
    return [{"type": "mask", "thickness_mm": t_mask},
            {"type": "copper", "layer": F, "thickness_mm": 0.035},
            {"type": "dielectric", "thickness_mm": 1.5},
            {"type": "copper", "layer": B, "thickness_mm": 0.035},
            {"type": "mask", "thickness_mm": t_mask}]


def settings(**kw):
    base = dict(h_conv_top=0.0, h_conv_bottom=0.0, eps_mask=0.0, eps_copper=0.0, ambient_c=25.0, grid_mm=0.5,
                k_dielectric_z=1e6)        # isothermal through the board, as the formulas assume
    base.update(kw)
    return ThermalSettings(**base)


def uniform(model, power):
    k = model.layer_index[F]
    jj, ii = np.nonzero(model.node_id[k] >= 0)
    w = model.board_frac[jj, ii]
    return (model.x0 + ii * model.h, model.y0 + jj * model.h, np.full(ii.size, F), power * w / w.sum())


OUTLINE = box(0, 0, 40, 30)
A = 40e-3 * 30e-3


def model_with_heatsink(contact_ring, mask_open_bottom=None, s=None, t_mask=0.02, pads=None):
    graphics = {"HS1": ("bottom", [(COURTYARD["bottom"], contact_ring)])}
    tb = ThermalBoard(stack(t_mask), {F: OUTLINE, B: OUTLINE}, OUTLINE,
                      mask_open={"top": None, "bottom": mask_open_bottom}, footprint_graphics=graphics,
                      pads=pads or {})
    return ThermalModel(tb, s or settings())


class TestHeatsinkModel(unittest.TestCase):
    def test_full_face_under_mask_with_default_paste(self):
        """T_board = Ta + P (θSA + (t_mask/k_mask + t_paste/k_paste) / A) exactly."""
        s = settings()
        m = model_with_heatsink(ring(-10, -10, 50, 40), s=s)
        e = m.add_component(ComponentThermal("HS1", role="heatsink", theta_sa=2.0), 0.0, "heatsink")
        self.assertIsNotNone(e["contact"])
        self.assertAlmostEqual(e["contact"]["area_mm2"], 1200.0, places=6)
        sol = m.solve(uniform(m, 1.0))
        r_area = 0.02e-3 / s.k_mask + s.paste_thickness_mm * 1e-3 / s.k_paste
        t_sink = sol.T[e["junction"]]
        self.assertAlmostEqual(t_sink, 25.0 + 2.0, places=6)
        self.assertAlmostEqual(sol.t_max, 25.0 + 2.0 + r_area / A, delta=1e-3)
        self.assertAlmostEqual(sol.to_air_w, 1.0, places=6)
        note = sol.component_results()[0].note
        self.assertIn("contact 1200 mm² on the bottom", note)
        self.assertIn("100 % under solder mask", note)

    def test_mask_open_and_given_theta_cs(self):
        m = model_with_heatsink(ring(0, 0, 40, 30), mask_open_bottom=OUTLINE)          # no mask under it
        e = m.add_component(ComponentThermal("HS1", role="heatsink", theta_sa=2.0, theta_cs=0.5), 0.0, "heatsink")
        sol = m.solve(uniform(m, 1.0))
        self.assertAlmostEqual(sol.t_max, 25.0 + 2.0 + 0.5, delta=1e-3)                 # θCS alone
        self.assertAlmostEqual(e["contact"]["mask_fraction"], 0.0, places=6)
        m2 = model_with_heatsink(ring(0, 0, 40, 30))                                    # mask covers
        m2.add_component(ComponentThermal("HS1", role="heatsink", theta_sa=2.0, theta_cs=0.5), 0.0, "heatsink")
        sol2 = m2.solve(uniform(m2, 1.0))
        r_mask = 0.02e-3 / m2.s.k_mask / A
        self.assertAlmostEqual(sol2.t_max, 25.0 + 2.0 + 0.5 + r_mask, delta=1e-3)

    def test_covered_face_loses_its_air_cooling(self):
        """θSA huge (no heatsink path): half the bottom pressed, so the air sees the top and half the bottom."""
        s = settings(h_conv_top=10.0, h_conv_bottom=5.0, k_dielectric_xy=1e6)   # isothermal board
        m = model_with_heatsink(ring(0, 0, 20, 30), s=s)
        m.add_component(ComponentThermal("HS1", role="heatsink", theta_sa=1e9), 0.0, "heatsink")
        sol = m.solve(uniform(m, 1.0))
        r_m = 0.02e-3 / s.k_mask                     # the mask on the cooled faces, in series with the air
        g = A / (1 / 10.0 + r_m) + (A / 2) / (1 / 5.0 + r_m)
        self.assertAlmostEqual(sol.t_max, 25.0 + 1.0 / g, delta=1e-3)

    def test_notes_and_pads(self):
        m = model_with_heatsink(ring(0, 0, 40, 30))
        e = m.add_component(ComponentThermal("HS1", role="heatsink"), 0.0, "heatsink")
        self.assertIn("without theta_SA", e["note"])
        e = m.add_component(ComponentThermal("HS9", role="heatsink", theta_sa=2.0), 0.0, "heatsink")
        self.assertIn("no pads and no outline", e["note"])
        # pads and no courtyard: pads only; pads and a courtyard: both
        pads = {"HS2": [(B, box(1, 1, 3, 3))]}
        tb = ThermalBoard(stack(), {F: OUTLINE, B: OUTLINE}, OUTLINE, pads=pads,
                          footprint_graphics={"HS2": ("bottom", [(17, ring(0, 0, 40, 30))])})
        m = ThermalModel(tb, settings())
        e = m.add_component(ComponentThermal("HS2", role="heatsink", theta_sa=2.0), 0.0, "heatsink")
        self.assertTrue(e["nodes"])
        self.assertIsNone(e["contact"])
        tb.footprint_graphics["HS2"] = ("bottom", [(COURTYARD["bottom"], ring(0, 0, 40, 30))])
        m = ThermalModel(tb, settings())
        e = m.add_component(ComponentThermal("HS2", role="heatsink", theta_sa=2.0), 0.0, "heatsink")
        self.assertTrue(e["nodes"])
        self.assertIsNotNone(e["contact"])

    def test_heatsinks_for_display(self):
        m = model_with_heatsink(ring(0, 0, 20, 30))
        m.add_component(ComponentThermal("HS1", role="heatsink", theta_sa=2.0), 0.0, "heatsink")
        hs = m.solve(uniform(m, 1.0)).heatsinks()
        self.assertEqual(hs[0]["ref"], "HS1")
        self.assertEqual(hs[0]["layer"], B)
        self.assertAlmostEqual(hs[0]["removed_w"], 1.0, places=6)


class TestContactWarnings(unittest.TestCase):
    def test_shorts_and_through_hole_pads(self):
        from kibsim.thermal.coupled import contact_warnings
        pads = [ExposedPad("J1", "1", "GND", box(1, 1, 3, 3), True),
                ExposedPad("J1", "2", "+24V", box(5, 1, 7, 3), True),
                ExposedPad("U1", "1", "SIG", box(50, 50, 51, 51), False)]           # outside the contact
        tb = SimpleNamespace(exposed_pads={"bottom": pads})
        out = contact_warnings(tb, "HS1", {"side": "bottom", "geom": box(0, 0, 40, 30)})
        self.assertEqual(len(out), 2)
        self.assertIn("2 nets (+24V, GND)", out[0])
        self.assertIn("J1.1, J1.2", out[1])
        self.assertEqual(contact_warnings(tb, "HS1", {"side": "top", "geom": box(0, 0, 40, 30)}), [])
        self.assertEqual(contact_warnings(tb, "HS1", None), [])


class TestUi(unittest.TestCase):
    def test_settings_round_trip(self):
        from PySide6.QtWidgets import QApplication
        QApplication.instance() or QApplication([])
        from kibsim.ui.thermal_window import ThermalWindow
        win = ThermalWindow(None, project=None)
        win.apply_settings({"thermal": {"settings": {"k_mask": 0.3, "paste_thickness_mm": 0.08, "k_paste": 2.5}}})
        s = win.thermal_settings()
        self.assertEqual((round(s.k_mask, 3), round(s.paste_thickness_mm, 3), s.k_paste), (0.3, 0.08, 2.5))
        win.close()

    def test_heatsink_outline_on_its_layer(self):
        import pyqtgraph as pg
        from PySide6.QtWidgets import QApplication
        QApplication.instance() or QApplication([])
        from kibsim.ui.thermal_window import add_heatsink_outlines
        res = SimpleNamespace(heatsinks=[{"ref": "HS1", "layer": B, "rings": [ring(0, 0, 20, 30)], "t": 61.2,
                                          "removed_w": 3.1}])
        w = pg.PlotWidget()
        self.assertEqual(len(add_heatsink_outlines(w, res, B)), 2)       # outline + label
        self.assertEqual(add_heatsink_outlines(w, res, F), [])


if __name__ == "__main__":
    unittest.main()
