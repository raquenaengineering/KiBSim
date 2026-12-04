"""Quasi-static 2D field solver for transmission-line cross-sections.

The cross-section (x across the board, y up, in mm) is made of dielectric slabs,
dielectric blocks (e.g. solder mask over a trace) and rectangular conductors:
signal conductors and grounded ones (reference planes, coplanar ground).

Laplace's equation div(eps grad phi) = 0 is solved by finite volumes on a
rectilinear grid graded towards every edge (where the field is singular). Each
grid connection is weighted by the permittivity of the cells on its face, so
dielectric interfaces are exact and need no special treatment. The outer box
is a zero-flux (Neumann) boundary: it is placed far enough away that the
result does not depend on it (see default margins in crosssection).

The charge on each conductor comes from the discrete Gauss law (the residual of
the system at its nodes), which gives the Maxwell capacitance matrix C per unit
length. Solving again with every dielectric replaced by air gives C0; then
    L = mu0 eps0 C0^-1,   Z0 = 1 / (c0 sqrt(C C0)),   eps_eff = C / C0
for one conductor, and the even/odd modes for a symmetric pair:
    C_odd = C11 - C12,  C_even = C11 + C12,  Zdiff = 2 Z_odd,  Zcomm = Z_even / 2.
"""
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

import numpy as np
import scipy.sparse
import scipy.sparse.linalg

EPS0 = 8.8541878128e-12      # F/m
C0 = 299792458.0              # m/s


@dataclass
class Rect:
    x0: float
    x1: float
    y0: float
    y1: float

    def contains(self, x, y, tol):
        return (x >= self.x0 - tol) & (x <= self.x1 + tol) & (y >= self.y0 - tol) & (y <= self.y1 + tol)


@dataclass
class CrossSection:
    """Everything in mm. Signals are numbered in the order given; grounds are at 0 V."""
    x_range: Tuple[float, float]
    y_range: Tuple[float, float]
    slabs: List[Tuple[float, float, float]] = field(default_factory=list)   # (y0, y1, eps_r); elsewhere air
    blocks: List[Tuple[Rect, float]] = field(default_factory=list)        # (rect, eps_r), over the slabs
    signals: List[Rect] = field(default_factory=list)
    grounds: List[Rect] = field(default_factory=list)


@dataclass
class LineResult:
    z0: float                         # single conductor: its impedance; pair: odd-mode Z (half of Zdiff)
    eps_eff: float
    zdiff: Optional[float] = None
    zcomm: Optional[float] = None
    eps_eff_even: Optional[float] = None
    c_matrix: Optional[np.ndarray] = None      # F/m, with the dielectrics
    c0_matrix: Optional[np.ndarray] = None     # F/m, all air

    @property
    def delay_ps_per_mm(self):
        return np.sqrt(self.eps_eff) / C0 * 1e9   # s/m -> ps/mm: 1e12 / 1e3


def graded_axis(keys, h_min, h_max, ratio=1.25):
    """Grid coordinates through every key coordinate, fine (h_min) next to each key and
    growing geometrically by `ratio` up to h_max away from them."""
    keys = np.unique(np.round(np.asarray(keys, dtype=float), 9))
    pts = [keys[0]]
    for a, b in zip(keys[:-1], keys[1:]):
        span = b - a
        # steps growing from both ends towards the middle
        steps, h = [], h_min
        total = 0.0
        while total + h < span / 2:
            steps.append(h)
            total += h
            h = min(h * ratio, h_max)
        rest = span - 2 * total
        mids = max(1, int(np.ceil(rest / h_max))) if rest > 1e-12 else 0
        seq = steps + [rest / mids] * mids + steps[::-1] if mids else steps + steps[::-1]
        if not seq:
            seq = [span]
        seq = np.asarray(seq) * (span / sum(seq))      # exact fit to the interval
        pts.extend(a + np.cumsum(seq))
    pts = np.asarray(pts)
    pts[-1] = keys[-1]
    return np.unique(np.round(pts, 9))


class FieldSolver:
    def __init__(self, xs: CrossSection, h_min=None, h_max=None, ratio=1.2):
        self.xs = xs
        feats = [r for r in xs.signals + xs.grounds]
        xk = [*xs.x_range] + [v for r in feats for v in (r.x0, r.x1)] + [v for r, _ in xs.blocks for v in (r.x0, r.x1)]
        yk = [*xs.y_range] + [v for r in feats for v in (r.y0, r.y1)] + [v for r, _ in xs.blocks for v in (r.y0, r.y1)]
        yk += [v for y0, y1, _ in xs.slabs for v in (y0, y1)]
        xk = [v for v in xk if xs.x_range[0] <= v <= xs.x_range[1]]
        yk = [v for v in yk if xs.y_range[0] <= v <= xs.y_range[1]]
        # The smallest conductor feature (width, gap, copper thickness) sets the finest step:
        # 1/40 of it converges to ~0.1 % for real (non-zero thickness) traces. Thin dielectric
        # layers (solder mask) are resolved by the grid lines through their faces.
        ck = ([*xs.x_range] + [v for r in feats for v in (r.x0, r.x1)],
              [*xs.y_range] + [v for r in feats for v in (r.y0, r.y1)])
        gaps = [d for k in ck for d in np.diff(np.unique(np.round(k, 9))) if d > 1e-6]
        small = min(gaps) if gaps else 0.1
        self.h_min = h_min if h_min is not None else small / 40
        span = max(xs.x_range[1] - xs.x_range[0], xs.y_range[1] - xs.y_range[0])
        self.h_max = h_max if h_max is not None else span / 40
        self.x = graded_axis(xk, self.h_min, self.h_max, ratio)
        self.y = graded_axis(yk, self.h_min, self.h_max, ratio)

    @property
    def n_nodes(self):
        return len(self.x) * len(self.y)

    def _cell_eps(self, air=False):
        xc = (self.x[:-1] + self.x[1:]) / 2
        yc = (self.y[:-1] + self.y[1:]) / 2
        eps = np.ones((len(xc), len(yc)))
        if air:
            return eps
        for y0, y1, e in self.xs.slabs:
            eps[:, (yc > y0) & (yc < y1)] = e
        X, Y = np.meshgrid(xc, yc, indexing="ij")
        for r, e in self.xs.blocks:
            eps[(X > r.x0) & (X < r.x1) & (Y > r.y0) & (Y < r.y1)] = e
        return eps

    def _laplacian(self, eps):
        nx, ny = len(self.x), len(self.y)
        dx, dy = np.diff(self.x), np.diff(self.y)
        idx = np.arange(nx * ny).reshape(nx, ny)
        # cell permittivity padded with zeros outside (Neumann boundary)
        e = np.zeros((nx + 1, ny + 1))
        e[1:-1, 1:-1] = eps
        dyp = np.concatenate([[0.0], dy, [0.0]])
        dxp = np.concatenate([[0.0], dx, [0.0]])
        # horizontal edges (i,j)-(i+1,j): face spans half the cells below and above
        gh = (e[1:-1, :-1] * dyp[None, :-1] / 2 + e[1:-1, 1:] * dyp[None, 1:] / 2) / dx[:, None]
        # vertical edges (i,j)-(i,j+1)
        gv = (e[:-1, 1:-1] * dxp[:-1, None] / 2 + e[1:, 1:-1] * dxp[1:, None] / 2) / dy[None, :]
        a = np.concatenate([idx[:-1, :].ravel(), idx[:, :-1].ravel()])
        b = np.concatenate([idx[1:, :].ravel(), idx[:, 1:].ravel()])
        g = np.concatenate([gh.ravel(), gv.ravel()])
        n = nx * ny
        off = scipy.sparse.coo_matrix((-g, (a, b)), shape=(n, n))
        lap = off + off.T
        diag = -np.asarray(lap.sum(axis=1)).ravel()
        return (lap + scipy.sparse.diags(diag)).tocsr()

    def _conductor_nodes(self):
        X, Y = np.meshgrid(self.x, self.y, indexing="ij")
        X, Y = X.ravel(), Y.ravel()
        tol = 1e-9
        owner = np.full(X.size, -2)                 # -2 free, -1 ground, k signal k
        for r in self.xs.grounds:
            owner[r.contains(X, Y, tol)] = -1
        for k, r in enumerate(self.xs.signals):
            owner[r.contains(X, Y, tol)] = k
        return owner

    def capacitance(self, air=False):
        """Maxwell capacitance matrix (F/m) of the signal conductors."""
        lap = self._laplacian(self._cell_eps(air))
        owner = self._conductor_nodes()
        free = owner == -2
        fixed = ~free
        nsig = len(self.xs.signals)
        if not np.any(owner == -1):
            raise ValueError("cross-section has no ground conductor")
        for k in range(nsig):
            if not np.any(owner == k):
                raise ValueError(f"signal conductor {k} has no grid node")
        a_ff = lap[free][:, free].tocsc()
        a_fc = lap[free][:, fixed]
        lu = scipy.sparse.linalg.splu(a_ff)
        c = np.zeros((nsig, nsig))
        for k in range(nsig):
            phi = np.zeros(owner.size)
            phi[owner == k] = 1.0
            phi[free] = lu.solve(-(a_fc @ phi[fixed]))
            q = lap @ phi
            for m in range(nsig):
                c[m, k] = q[owner == m].sum() * EPS0
        return (c + c.T) / 2

    def solve(self):
        c = self.capacitance(air=False)
        c0 = self.capacitance(air=True)
        if len(self.xs.signals) == 1:
            z = 1.0 / (C0 * np.sqrt(c[0, 0] * c0[0, 0]))
            return LineResult(z0=z, eps_eff=c[0, 0] / c0[0, 0], c_matrix=c, c0_matrix=c0)
        if len(self.xs.signals) != 2:
            raise ValueError("only single lines and pairs are supported")
        # symmetric pair (equal widths): even/odd modes from the averaged self terms
        c11, c12 = (c[0, 0] + c[1, 1]) / 2, c[0, 1]
        a11, a12 = (c0[0, 0] + c0[1, 1]) / 2, c0[0, 1]
        c_odd, c_even = c11 - c12, c11 + c12
        a_odd, a_even = a11 - a12, a11 + a12
        z_odd = 1.0 / (C0 * np.sqrt(c_odd * a_odd))
        z_even = 1.0 / (C0 * np.sqrt(c_even * a_even))
        return LineResult(z0=z_odd, eps_eff=c_odd / a_odd, zdiff=2 * z_odd, zcomm=z_even / 2,
                          eps_eff_even=c_even / a_even, c_matrix=c, c0_matrix=c0)


def solve(xs: CrossSection, **kw) -> LineResult:
    return FieldSolver(xs, **kw).solve()
