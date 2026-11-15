"""Mesh step too coarse for the copper: gaps narrower than the step may be bridged."""
import unittest

from shapely.geometry import LineString, Point, box
from shapely.ops import unary_union

from kipida.simulation.grid_check import gap_warning, narrow_gaps
from kipida.simulation.mesh import Mesher


class _Board:
    vias, footprints = [], []


STACKUP = {"copper": {0: {"thickness_mm": 0.035}}, "resistivity": 1.68e-5}


def components(mesh):
    """Number of connected pieces of the mesh (lateral connections only)."""
    parent = {n: n for n in mesh.nodes}

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a
    for u, v in zip(mesh.G_coo_row, mesh.G_coo_col):
        if u != v:
            parent[find(int(u))] = find(int(v))
    return len({find(n) for n in mesh.nodes})


class TestNarrowGaps(unittest.TestCase):
    def test_gap_between_two_pieces(self):
        two = unary_union([box(0, 0, 10, 4), box(10.3, 0, 20, 4)])      # 0.3 mm gap
        gaps = narrow_gaps(two, 0.5)
        self.assertEqual(len(gaps), 1)
        self.assertAlmostEqual(gaps[0].width_mm, 0.3, delta=0.05)
        self.assertTrue(10.0 <= gaps[0].x <= 10.3)
        self.assertEqual(narrow_gaps(two, 0.25), [])                     # finer than the gap: fine

    def test_meander_legs_one_piece(self):
        # Like the H1 heater: one track folded back, legs 0.4 mm apart
        legs = LineString([(0, 0), (20, 0), (20, 0.6), (0, 0.6), (0, 1.2), (20, 1.2)]).buffer(0.1, cap_style=2,
                                                                                            join_style=2)
        self.assertEqual(len(narrow_gaps(legs, 0.5)), 2)
        self.assertEqual(narrow_gaps(legs, 0.1), [])

    def test_thermal_relief_slot(self):
        # Plane with a 0.3 mm clearance ring around a pad, joined by two spokes
        plane = box(0, 0, 10, 10).difference(Point(5, 5).buffer(1.3))
        pad = Point(5, 5).buffer(1.0)
        spokes = unary_union([box(3.5, 4.8, 6.5, 5.2)])
        copper = unary_union([plane, pad, spokes])
        self.assertTrue(narrow_gaps(copper, 0.5))
        self.assertEqual(narrow_gaps(copper, 0.2), [])

    def test_no_false_alarms(self):
        shapes = {
            "inside corner (L)": unary_union([box(0, 0, 10, 1), box(0, 0, 1, 10)]),
            "track into a round pad": unary_union([LineString([(0, 0), (10, 0)]).buffer(0.25),
                                                   Point(10, 0).buffer(1.0)]),
            "T junction": unary_union([box(0, 0, 20, 1), box(9.5, 0, 10.5, 8)]),
            "neck": unary_union([box(0, 0, 10, 1), box(10, 0.375, 20, 0.625), box(20, 0, 30, 1)]),
            "wide gap": unary_union([box(0, 0, 10, 4), box(11.6, 0, 20, 4)]),
        }
        for name, shape in shapes.items():
            self.assertEqual(narrow_gaps(shape, 0.5), [], name)

    def test_warning_text(self):
        gaps = narrow_gaps(unary_union([box(0, 0, 10, 4), box(10.3, 0, 20, 4)]), 0.5)
        msg = gap_warning("+5V", "F.Cu", gaps, 0.5)
        self.assertIn("+5V on F.Cu", msg)
        self.assertIn("0.5 mm", msg)
        self.assertIn("below 0.30 mm", msg)


class TestGapsAndMesh(unittest.TestCase):
    def test_warned_gap_is_really_bridged_and_a_wider_one_is_not(self):
        # 0.3 mm gap on a 0.5 mm grid (nodes at x = 10.0, 10.5, 11.0; faces at 10.25, 10.75),
        # placed so that no face line falls inside it: node 10.5 sits in the gap and joins both sides
        narrow = unary_union([box(0, 0, 10.3, 4), box(10.6, 0, 20, 4)])
        mesh = Mesher(_Board()).generate_mesh("N", {0: narrow}, STACKUP, grid_size_mm=0.5)
        self.assertEqual(components(mesh), 1, "expected the 0.3 mm gap to be bridged at 0.5 mm")
        self.assertTrue(narrow_gaps(narrow, 0.5))
        # No warning when the gap is at least one step: and indeed never bridged
        wide = unary_union([box(0, 0, 10, 4), box(10.5, 0, 20, 4)])
        for h in (0.5, 0.25, 0.1):
            mesh = Mesher(_Board()).generate_mesh("N", {0: wide}, STACKUP, grid_size_mm=h)
            self.assertEqual(components(mesh), 2, h)
            self.assertEqual(narrow_gaps(wide, h), [], h)


if __name__ == "__main__":
    unittest.main()
