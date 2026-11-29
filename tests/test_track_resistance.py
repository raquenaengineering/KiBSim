"""Track resistance vs. the analytic value R = rho * L / (W * t).

Regression tests for the track widening found on the validation board
(kipida_test_4l): tracks came out 9-13 % (1 mm) to 20-29 % (0.5 mm) too
conductive, and the error did not shrink with a finer grid. Two causes:
* every track was buffered by 0.05 mm on each side;
* each grid row a track covered counted as a full grid pitch of width, so a
  1 mm track on a 0.1 mm grid (11 rows, edges included) acted 1.1 mm wide.
The mesher now weights each connection by the copper on the face between the
two grid cells (finite volume), so R must match for any grid and position.
"""
import math
import unittest

import numpy as np
import scipy.sparse
import scipy.sparse.linalg
from shapely.affinity import rotate
from shapely.geometry import LineString, Polygon, box

from kibsim.simulation.mesh import Mesher, face_fractions

RHO = 1.68e-5          # Ohm mm
T = 0.035              # mm
STACKUP = {"copper": {0: {"thickness_mm": T}}, "resistivity": RHO}


class _Board:
    vias, footprints = [], []


def mesh_of(poly, h):
    return Mesher(_Board()).generate_mesh("N", {0: poly}, STACKUP, grid_size_mm=h)


def resistance(mesh, at_high, at_low):
    """R between two node sets held at 1 V and 0 V (Dirichlet), from the total current."""
    n = len(mesh.nodes)
    G = scipy.sparse.coo_matrix((mesh.G_coo_data, (mesh.G_coo_row, mesh.G_coo_col)), shape=(n, n)).tocsr()
    v = np.full(n, np.nan)
    for nid, (x, y, _l) in mesh.node_coords.items():
        if at_high(x, y):
            v[nid] = 1.0
        elif at_low(x, y):
            v[nid] = 0.0
    fixed = ~np.isnan(v)
    free = ~fixed
    rhs = -G[free][:, fixed] @ v[fixed]
    v[free] = scipy.sparse.linalg.spsolve(G[free][:, free].tocsc(), rhs)
    current = (G @ v)[v == 1.0].sum()
    return 1.0 / current


def expected(length, width):
    return RHO * length / (width * T)


class TestFaceFractions(unittest.TestCase):
    def test_strip_width_is_exact_anywhere_on_the_grid(self):
        h = 0.1
        for y0 in (0.0, 0.03, 0.05, 0.077):
            for w in (0.05, 0.25, 0.5, 1.0):
                fh, fv = face_fractions(box(1.0, 1.0 + y0, 4.0, 1.0 + y0 + w), 0.0, 0.0, 50, 30, h)
                # Faces crossing the strip (x-neighbours, mid-strip): copper length = w
                self.assertAlmostEqual(fh[:, 25].sum() * h, w, places=9, msg=(y0, w))

    def test_hole_is_not_copper(self):
        ring = box(0, 0, 10, 10).difference(box(3, 3, 7, 7))
        fh, _fv = face_fractions(ring, 0.0, 0.0, 20, 20, 0.5)
        self.assertAlmostEqual(fh[:, 9].sum() * 0.5, 6.0)      # x = 4.75: 10 mm minus the 4 mm hole
        self.assertAlmostEqual(fh[:, 1].sum() * 0.5, 10.0)     # x = 0.75: solid


class TestTrackResistance(unittest.TestCase):
    def test_straight_track_any_width_grid_and_offset(self):
        for w in (0.2, 0.5, 1.0, 2.0):
            for h in (0.5, 0.1, 0.05, 0.025):
                if w / h > 40:
                    continue
                y0 = 3.0371                                     # deliberately off the grid
                mesh = mesh_of(box(0.0, y0, 20.0, y0 + w), h)
                xa, xb = 5.0, 15.0
                r = resistance(mesh, lambda x, y: x <= xa + 1e-9, lambda x, y: x >= xb - 1e-9)
                xs = sorted({round(x, 9) for x, _y, _l in mesh.node_coords.values()})
                ia = max(x for x in xs if x <= xa + 1e-9)
                ib = min(x for x in xs if x >= xb - 1e-9)
                self.assertAlmostEqual(r / expected(ib - ia, w), 1.0, delta=1e-6,
                                       msg=f"w={w} h={h}: {r:.6g} vs {expected(ib - ia, w):.6g}")

    def test_track_narrower_than_the_grid(self):
        # 0.2 mm track on a 0.5 mm grid: used to vanish (or become 0.5 mm wide)
        mesh = mesh_of(box(0.0, 1.13, 20.0, 1.33), 0.5)
        r = resistance(mesh, lambda x, y: x <= 5.0 + 1e-9, lambda x, y: x >= 15.0 - 1e-9)
        self.assertAlmostEqual(r / expected(10.0, 0.2), 1.0, places=6)

    def test_diagonal_track(self):
        # 1 mm track at 30 deg: the staircase boundary costs a little, and it shrinks with the grid
        length, w, ang = 30.0, 1.0, 30.0
        track = rotate(box(0.0, -w / 2, length, w / 2), ang, origin=(0, 0))
        ux, uy = math.cos(math.radians(ang)), math.sin(math.radians(ang))
        s_a, s_b = 8.0, 22.0
        errors = []
        for h in (0.1, 0.05):
            mesh = mesh_of(track, h)
            r = resistance(mesh, lambda x, y: x * ux + y * uy <= s_a, lambda x, y: x * ux + y * uy >= s_b)
            errors.append(r / expected(s_b - s_a, w) - 1.0)
        self.assertLess(abs(errors[0]), 0.03, errors)
        self.assertLess(abs(errors[1]), 0.015, errors)

    def test_neck_converges(self):
        # B1 on the validation board: 10 mm x 1 mm + 10 mm x 0.25 mm + 10 mm x 1 mm
        neck = box(0, 0, 10, 1).union(box(10, 0.375, 20, 0.625)).union(box(20, 0, 30, 1))
        simple = expected(8.0, 1.0) * 2 + expected(10.0, 0.25)  # measured from x=2 to x=28
        rs = []
        for h in (0.05, 0.025):
            mesh = mesh_of(neck, h)
            rs.append(resistance(mesh, lambda x, y: x <= 2.0 + 1e-9, lambda x, y: x >= 28.0 - 1e-9))
        self.assertAlmostEqual(rs[1] / rs[0], 1.0, delta=0.005, msg=rs)
        # Simple series formula; the real value is a little higher (crowding at the steps)
        self.assertGreater(rs[1], simple)
        self.assertLess(rs[1] / simple - 1.0, 0.03, rs)

    def test_round_capped_track_from_line_buffer(self):
        # As the extractor builds tracks: LineString.buffer(w/2), round caps, no extra widening
        w = 0.5
        mesh = mesh_of(LineString([(0, 2.21), (20, 2.21)]).buffer(w / 2), 0.05)
        r = resistance(mesh, lambda x, y: x <= 5.0 + 1e-9, lambda x, y: x >= 15.0 - 1e-9)
        self.assertAlmostEqual(r / expected(10.0, w), 1.0, delta=1e-3)


if __name__ == "__main__":
    unittest.main()
