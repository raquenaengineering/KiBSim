"""Via connection to the copper: the result must not depend on the grid.

Regression test for E1-E3 on the validation board (kipida_test_4l): each via
was joined to each layer at one grid point, so all its current was squeezed
through a single node. That adds a spreading resistance that grows without
limit as the grid is refined (E1, one via: +25 % at 0.1 mm, +31 % at 0.05 mm,
+37 % at 0.025 mm). Now every node inside the drill circle is joined to the
barrel.
"""
import math
import unittest

import numpy as np
import scipy.sparse
import scipy.sparse.linalg
from shapely.geometry import box

from kipida.simulation.mesh import Mesher
from tests.test_pads_vias import Board, Via

F_CU, B_CU = 3, 34
RHO, T, H = 1.68e-5, 0.035, 1.5
STACKUP = {"copper": {F_CU: {"thickness_mm": T}, B_CU: {"thickness_mm": T}},
           "layer_order": [F_CU, B_CU], "substrate": [{"thickness_mm": H, "between": [F_CU, B_CU]}],
           "resistivity": RHO}
RS = RHO / T
DRILL = 0.3
R_BARREL = RHO * (H + T) / (math.pi * (DRILL * 0.025 - 0.025 ** 2))


def resistance(mesh, high, low):
    n = len(mesh.nodes)
    G = scipy.sparse.coo_matrix((mesh.G_coo_data, (mesh.G_coo_row, mesh.G_coo_col)), shape=(n, n)).tocsr()
    v = np.full(n, np.nan)
    for nid, (x, y, lid) in mesh.node_coords.items():
        if high(x, y, lid):
            v[nid] = 1.0
        elif low(x, y, lid):
            v[nid] = 0.0
    fixed, free = ~np.isnan(v), np.isnan(v)
    v[free] = scipy.sparse.linalg.spsolve(G[free][:, free].tocsc(), -G[free][:, fixed] @ v[fixed])
    return 1.0 / (G @ v)[v == 1.0].sum()


def e1_like(h, n_vias=1):
    """4 mm strip on F.Cu (x 0..10) and on B.Cu (x 8..18), joined by vias near x = 9."""
    ys = [2.013] if n_vias == 1 else list(np.linspace(0.6, 3.4, n_vias) + 0.013)
    vias = [Via("N", 9.037, y, pad=0.6, drill=DRILL) for y in ys]
    geo = {F_CU: box(0, 0, 10, 4), B_CU: box(8, 0, 18, 4)}
    mesh = Mesher(Board(vias=vias)).generate_mesh("N", geo, STACKUP, grid_size_mm=h)
    return resistance(mesh, lambda x, y, l: l == F_CU and x <= 1.0 + 1e-9,
                      lambda x, y, l: l == B_CU and x >= 17.0 - 1e-9)


class TestViaConvergence(unittest.TestCase):
    def test_single_via_converges_with_the_grid(self):
        r = {h: e1_like(h) for h in (0.1, 0.05, 0.025)}
        self.assertLess(abs(r[0.025] / r[0.05] - 1), 0.01, r)
        self.assertLess(abs(r[0.05] / r[0.1] - 1), 0.03, r)
        # Sanity: above the 1-D estimate (strips + barrel), below it plus a generous crowding allowance
        one_d = R_BARREL + RS * 8 / 4 * 2
        self.assertGreater(r[0.025], one_d)
        self.assertLess(r[0.025], one_d * 1.3, (r, one_d))

    def test_more_vias_lower_resistance_and_converge(self):
        r1, r4 = e1_like(0.05, 1), e1_like(0.05, 4)
        self.assertLess(r4, r1)
        self.assertLess(abs(e1_like(0.025, 4) / r4 - 1), 0.01)

    def test_coarse_grid_still_connects(self):
        # Grid coarser than the drill: no node inside the drill circle, the nearest one is used
        r = e1_like(0.5)
        self.assertTrue(math.isfinite(r) and r > 0)
        self.assertLess(abs(r / e1_like(0.025) - 1), 0.15)


if __name__ == "__main__":
    unittest.main()
