"""Mapping source/load pads onto the mesh (SystemSimulator.get_mesh_nodes).

Regression tests for three bugs:
* only layers 0..31 were searched: B.Cu (id 34 in KiCad 9/10) pads were never found;
* a pad grabbed mesh nodes on *every* layer under it (e.g. an inner plane of the
  same net), injecting current where the pad has no copper;
* only the 3 x 3 nodes around the pad centre were used, not the whole pad.
"""
import unittest

from shapely.geometry import box

from kipida.kicad.extractor import GeometryExtractor
from kipida.simulation.mesh import Mesher
from kipida.simulation.system import SystemSimulator
from tests.test_pads_vias import B_CU, F_CU, Board, Footprint, Pad

IN1_CU = 4
STACKUP = {
    "copper": {F_CU: {"name": "F.Cu", "thickness_mm": 0.035}, IN1_CU: {"name": "In1.Cu", "thickness_mm": 0.0152},
               B_CU: {"name": "B.Cu", "thickness_mm": 0.035}},
    "layer_order": [F_CU, IN1_CU, B_CU],
    "substrate": [{"thickness_mm": 0.2, "between": [F_CU, IN1_CU]}, {"thickness_mm": 1.3, "between": [IN1_CU, B_CU]}],
    "resistivity": 1.68e-5,
}
STEP = 0.5
PLANE = box(0, 0, 10, 10)


def make(pads, layers=(F_CU, IN1_CU, B_CU)):
    """Simulator + mesh: a 10 x 10 mm plane of net N on each given layer, one footprint J1."""
    fp = Footprint(pads)
    fp.reference = "J1"
    board = Board([fp])
    sim = SystemSimulator(board, log_callback=lambda m: None)
    sim._extractor = GeometryExtractor(board)
    sim._extractor._stackup_cache = STACKUP
    mesh = Mesher(board).generate_mesh("N", {lid: PLANE for lid in layers}, STACKUP, grid_size_mm=STEP)
    return sim, mesh


def layers_of(mesh, nodes):
    return {mesh.node_coords[n][2] for n in nodes}


class TestPadMapping(unittest.TestCase):
    def test_bottom_pad_is_found_on_b_cu_only(self):
        sim, mesh = make([Pad("N", 5, 5, 2, 2, layers=(B_CU,))])
        nodes = sim.get_mesh_nodes(mesh, "J1", ["1"])
        self.assertTrue(nodes, "B.Cu pad not mapped")
        self.assertEqual(layers_of(mesh, nodes), {B_CU})

    def test_top_pad_does_not_touch_inner_plane_below(self):
        sim, mesh = make([Pad("N", 5, 5, 2, 2, layers=(F_CU,))])
        self.assertEqual(layers_of(mesh, sim.get_mesh_nodes(mesh, "J1", ["1"])), {F_CU})

    def test_whole_pad_area_is_used(self):
        # 2 x 2 mm pad centred on a grid point, 0.5 mm grid: 5 x 5 points (edges included)
        sim, mesh = make([Pad("N", 5, 5, 2, 2, layers=(F_CU,))], layers=(F_CU,))
        nodes = sim.get_mesh_nodes(mesh, "J1", ["1"])
        self.assertEqual(len(nodes), 25)
        xs = sorted({mesh.node_coords[n][0] for n in nodes})
        self.assertAlmostEqual(xs[0], 4.0)
        self.assertAlmostEqual(xs[-1], 6.0)

    def test_rotated_pad_footprint_on_mesh(self):
        # 1 x 3 mm pad rotated 90 deg -> 3 mm wide (x), 1 mm tall (y)
        sim, mesh = make([Pad("N", 5, 5, 1, 3, shape=2, angle=90, layers=(F_CU,))], layers=(F_CU,))
        nodes = sim.get_mesh_nodes(mesh, "J1", ["1"])
        xs = [mesh.node_coords[n][0] for n in nodes]
        ys = [mesh.node_coords[n][1] for n in nodes]
        self.assertAlmostEqual(max(xs) - min(xs), 3.0)
        self.assertAlmostEqual(max(ys) - min(ys), 1.0)

    def test_pad_smaller_than_grid_gets_nearest_node(self):
        sim, mesh = make([Pad("N", 5.2, 5.2, 0.1, 0.1, layers=(B_CU,))])
        nodes = sim.get_mesh_nodes(mesh, "J1", ["1"])
        self.assertEqual(len(nodes), 1)
        x, y, lid = mesh.node_coords[nodes[0]]
        self.assertEqual((x, y, lid), (5.0, 5.0, B_CU))

    def test_through_hole_pad_uses_all_its_layers(self):
        sim, mesh = make([Pad("N", 5, 5, 1.7, 1.7, shape=1, layers=(F_CU, IN1_CU, B_CU), drill=1.0, pad_type=1)])
        self.assertEqual(layers_of(mesh, sim.get_mesh_nodes(mesh, "J1", ["1"])), {F_CU, IN1_CU, B_CU})

    def test_pad_name_filter(self):
        sim, mesh = make([Pad("N", 2, 2, 1, 1, layers=(F_CU,), number="1"),
                          Pad("N", 8, 8, 1, 1, layers=(F_CU,), number="2")], layers=(F_CU,))
        nodes = sim.get_mesh_nodes(mesh, "J1", ["2"])
        self.assertTrue(all(mesh.node_coords[n][0] > 7 for n in nodes))
        self.assertEqual(len(sim.get_mesh_nodes(mesh, "J1", [])), 2 * len(nodes))  # no filter: all pads

    def test_unknown_footprint(self):
        sim, mesh = make([Pad("N", 5, 5, 1, 1, layers=(F_CU,))])
        self.assertEqual(sim.get_mesh_nodes(mesh, "J99", ["1"]), [])


if __name__ == "__main__":
    unittest.main()
