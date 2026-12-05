
import sys
import math
from itertools import repeat

from kibsim.kicad.padstack import copper_diameter_mm, copper_size_mm, drill_diameter_mm

# Use explicit check if needed, but we assume kipy objects are passed
def to_mm(val):
    return val / 1e6

try:
    import numpy as np
    import shapely
    from shapely.geometry import Point, box
except ImportError:
    np = shapely = None
    Point = box = None


# Faces with less copper than this fraction are treated as empty (slivers).
MIN_FACE_FRACTION = 1e-3

# Via / through-hole barrel plating thickness.
BARREL_PLATING_MM = 0.025
# Nodes inside a drill circle are tied to the barrel with this many times the
# layer's sheet conductance: effectively one potential, without making the
# matrix badly conditioned.
BARREL_TIE_FACTOR = 1e4


def _polygon_edges(geometry):
    """All boundary segments (outer rings and holes) as arrays x0, y0, x1, y1."""
    parts = shapely.get_parts(shapely.get_parts(geometry))
    polys = parts[shapely.get_type_id(parts) == 3]
    if len(polys) == 0:
        return (np.empty(0),) * 4
    rings = shapely.get_rings(polys)                 # outer ring and holes of every polygon
    coords, idx = shapely.get_coordinates(rings, return_index=True)
    same = idx[:-1] == idx[1:]
    a, b = coords[:-1][same], coords[1:][same]
    return a[:, 0], a[:, 1], b[:, 0], b[:, 1]


def _face_coverage(ax, ay, bx, by, c0, n_lines, w0, n_win, h):
    """Copper fraction of the grid faces lying on the lines c = c0 + k*h (k < n_lines).

    Scanline over the polygon edges (c: scan coordinate, w: coordinate along the
    line). Each line is cut into the copper intervals between successive edge
    crossings (even-odd rule; half-open vertex rule so no crossing is counted
    twice). The intervals are then spread over the windows
    [w0 + j*h, w0 + (j+1)*h], j < n_win. Returns an (n_lines, n_win) array in 0..1.
    """
    out = np.zeros((n_lines, n_win))
    if n_lines <= 0 or len(ax) == 0:
        return out
    cs = c0 + np.arange(n_lines) * h
    lo, hi = np.minimum(ax, bx), np.maximum(ax, bx)
    ks = np.clip(np.floor((lo - c0) / h).astype(np.int64) - 1, 0, n_lines - 1)
    ke = np.clip(np.ceil((hi - c0) / h).astype(np.int64) + 1, 0, n_lines - 1)
    n = np.where(hi > lo, ke - ks + 1, 0)
    e = np.repeat(np.arange(len(ax)), n)
    k = ks[e] + (np.arange(len(e)) - np.repeat(np.cumsum(n) - n, n))
    c = cs[k]
    hit = (lo[e] <= c) & (c < hi[e])            # same floats for both edges at a vertex
    e, k, c = e[hit], k[hit], c[hit]
    if len(e) == 0:
        return out
    w = ay[e] + (c - ax[e]) * (by[e] - ay[e]) / (bx[e] - ax[e])
    order = np.lexsort((w, k))
    k, w = k[order], w[order]
    # Pair crossings line by line: (1st, 2nd), (3rd, 4th), ...
    first = np.searchsorted(k, k, side="left")
    rank = np.arange(len(k)) - first
    start = np.nonzero((rank % 2 == 0)[:-1] & (k[1:] == k[:-1]))[0]
    lines, a, b = k[start], w[start], w[start + 1]
    # Coverage C(m) = copper length below window boundary w0 + m*h, m = 0..n_win:
    # sum of ramps (+ at interval start, - at interval end), built with cumulative sums.
    pts = np.concatenate([a, b])
    sign = np.concatenate([np.ones_like(a), -np.ones_like(b)])
    rows = np.concatenate([lines, lines])
    s = (pts - w0) / h
    kp = np.clip(np.ceil(s).astype(np.int64), 0, n_win + 1)
    width = n_win + 2
    flat = rows * width + kp
    slope = np.bincount(flat, weights=sign * h, minlength=n_lines * width).reshape(n_lines, width)
    offset = np.bincount(flat, weights=-sign * h * s, minlength=n_lines * width).reshape(n_lines, width)
    m = np.arange(n_win + 1)
    cov = m * np.cumsum(slope, axis=1)[:, :n_win + 1] + np.cumsum(offset, axis=1)[:, :n_win + 1]
    return np.clip(np.diff(cov, axis=1) / h, 0.0, 1.0)


def face_fractions(geometry, x0, y0, nx, ny, h):
    """Copper fraction of every grid face, for an (ny+1) x (nx+1) node grid at pitch h.

    Finite-volume view: each node owns the h x h cell around it; two neighbours
    are joined through the face between their cells, and the conductance of that
    connection is proportional to the copper length on the face. So a track
    counts with its real width, whatever the grid size or position (no rounding
    to whole grid rows, no widening).

    Returns (fh, fv):
      fh[j, i]: face between nodes (j, i) and (j, i+1), shape (ny+1, nx)
      fv[j, i]: face between nodes (j, i) and (j+1, i), shape (ny, nx+1)
    """
    ax, ay, bx, by = _polygon_edges(geometry)
    # Faces of x-neighbours: vertical lines x = x0 + (i + 1/2) h, windows centred on the rows
    fh = _face_coverage(ax, ay, bx, by, x0 + h / 2, nx, y0 - h / 2, ny + 1, h).T
    # Faces of y-neighbours: horizontal lines y = y0 + (j + 1/2) h (swap the roles of x and y)
    fv = _face_coverage(ay, ax, by, bx, y0 + h / 2, ny, x0 - h / 2, nx + 1, h)
    return fh, fv

class Mesh:
    """Resistive mesh: nodes on a regular grid per layer, plus the conductance
    matrix in COO form.

    The matrix entries are stored as NumPy array blocks (one block per batch of
    edges) instead of Python lists of numbers: a large net has tens of millions
    of entries, and as individual Python objects they cost gigabytes and most of
    the meshing time. G_coo_row / G_coo_col / G_coo_data return the entries as
    arrays, in the same order the edges were added.
    """

    def __init__(self):
        self.nodes = [] # List of node_ids (integers)
        self.node_coords = {} # { node_id: (x_mm, y_mm, layer_id) }
        self.edges = [] # List of (node_a, node_b, conductance_G) - Legacy support
        self.node_map = {} # { (x_idx, y_idx, layer_id): node_id }
        self.grid_origin = (0, 0)
        self.grid_step = 0

        # Sparse matrix entries, as blocks of arrays
        self._rows, self._cols, self._data = [], [], []
        self.G_final_csr = None # To be filled by solver or mesher if configured

    def add_edges(self, u, v, g):
        """Add conductance g between node arrays u[i] and v[i] (g: scalar or array).

        Stamps G[u,u] += g, G[v,v] += g, G[u,v] -= g, G[v,u] -= g for every pair.
        """
        u = np.asarray(u, dtype=np.int64).ravel()
        v = np.asarray(v, dtype=np.int64).ravel()
        if u.size == 0:
            return
        g = np.broadcast_to(np.asarray(g, dtype=np.float64), u.shape)
        self._rows.append(np.concatenate([u, v, u, v]))
        self._cols.append(np.concatenate([u, v, v, u]))
        self._data.append(np.concatenate([g, g, -g, -g]))

    def add_edge_direct(self, u, v, g):
        """Add a single edge (vias, through-hole pads)."""
        self.add_edges([u], [v], g)

    def edge_arrays(self):
        """(u, v, g) of every edge, as added (each block stores [u, v, u, v] / [g, g, -g, -g])."""
        us, vs, gs = [], [], []
        for r, d in zip(self._rows, self._data):
            n = len(r) // 4
            us.append(r[:n])
            vs.append(r[n:2 * n])
            gs.append(d[:n])
        if not us:
            return np.empty(0, np.int64), np.empty(0, np.int64), np.empty(0)
        return np.concatenate(us), np.concatenate(vs), np.concatenate(gs)

    def scale_edges(self, factor):
        """Multiply every edge's conductance by factor(u, v) (arrays), always from the
        original values (e.g. copper resistance at each edge's temperature)."""
        if getattr(self, "_data0", None) is None:
            self._data0 = [d.copy() for d in self._data]
        for k, (r, d0) in enumerate(zip(self._rows, self._data0)):
            n = len(r) // 4
            g = d0[:n] * factor(r[:n], r[n:2 * n])
            self._data[k] = np.concatenate([g, g, -g, -g])

    @staticmethod
    def _joined(blocks, dtype):
        return np.concatenate(blocks) if blocks else np.empty(0, dtype=dtype)

    @property
    def G_coo_row(self):
        return self._joined(self._rows, np.int64)

    @property
    def G_coo_col(self):
        return self._joined(self._cols, np.int64)

    @property
    def G_coo_data(self):
        return self._joined(self._data, np.float64)

class Mesher:
    def __init__(self, board, debug=False, log_callback=None):
        self.board = board
        self.debug = debug
        self.log_callback = log_callback
        if np is None or shapely is None:
            raise ImportError("NumPy and Shapely are required for Meshing.")
    
    def _get_val(self, obj, attr_name, default=None):
        """Robustly get attribute value from object (property or getter)."""
        if obj is None: return default
        if hasattr(obj, attr_name):
            val = getattr(obj, attr_name)
            if val is not None: return val
        for prefix in ["get_", ""]:
            method_name = prefix + attr_name
            if hasattr(obj, method_name):
                try:
                    val = getattr(obj, method_name)()
                    if val is not None: return val
                except: pass
        return default

    def _get_board_items(self, attr_name):
        """Robustly get items from board (property or getter)."""
        if hasattr(self.board, attr_name):
            return getattr(self.board, attr_name)
        method_name = f"get_{attr_name}"
        if hasattr(self.board, method_name):
            try: return getattr(self.board, method_name)()
            except: pass
        return []

    def _log(self, msg):
        """Helper to log debug messages."""
        if self.debug and self.log_callback:
            self.log_callback(f"[MESH] {msg}")

    def generate_mesh(self, net_name, geometry_by_layer, stackup, grid_size_mm=0.5):
        """
        Generates a resistive mesh from the geometry using vectorized operations.
        """
        mesh = Mesh()
        mesh.grid_step = grid_size_mm
        
        # 1. Calculate Bounding Box
        min_x, min_y, max_x, max_y = float('inf'), float('inf'), float('-inf'), float('-inf')
        
        has_geometry = False
        valid_layers = []
        for lid, poly in geometry_by_layer.items():
            if poly.is_empty: continue
            has_geometry = True
            valid_layers.append(lid)
            b = poly.bounds
            min_x = min(min_x, b[0])
            min_y = min(min_y, b[1])
            max_x = max(max_x, b[2])
            max_y = max(max_y, b[3])
            
        if not has_geometry:
            return mesh

        # Pad bounds slightly
        pad = grid_size_mm
        min_x -= pad
        min_y -= pad
        max_x += pad
        max_y += pad
        
        mesh.grid_origin = (min_x, min_y)
        
        # 2. Create Grid Coordinates
        width_mm = max_x - min_x
        height_mm = max_y - min_y
        
        nx = int(math.ceil(width_mm / grid_size_mm))
        ny = int(math.ceil(height_mm / grid_size_mm))
        
        if self.debug:
            self._log(f"Grid setup: {nx+1}x{ny+1} points, bounds ({min_x:.1f},{min_y:.1f}) to ({max_x:.1f},{max_y:.1f})")

        # 3. Vectorized Rasterization
        # We will build a 3D boolean mask: presence[layer_idx, y_idx, x_idx]
        # But layer IDs are sparse (e.g. 0, 1, 31). So we map them.
        
        sorted_layers = sorted(valid_layers)
        layer_map = { lid: idx for idx, lid in enumerate(sorted_layers) }
        
        # node_indices: [layer, y, x] -> node_id (or -1 if empty)
        node_grid = np.full((len(sorted_layers), ny + 1, nx + 1), -1, dtype=int)
        
        node_counter = 0
        
        for lid in sorted_layers:
            poly = geometry_by_layer[lid]
            if poly.is_empty: continue
            
            # Copper fraction of each face between neighbouring cells; a node exists
            # where copper crosses at least one face of its cell.
            fh, fv = face_fractions(poly, min_x, min_y, nx, ny, grid_size_mm)
            right_mask = fh >= MIN_FACE_FRACTION
            top_mask = fv >= MIN_FACE_FRACTION
            mask_2d = np.zeros((ny + 1, nx + 1), dtype=bool)
            mask_2d[:, :-1] |= right_mask
            mask_2d[:, 1:] |= right_mask
            mask_2d[:-1, :] |= top_mask
            mask_2d[1:, :] |= top_mask

            # Assign Node IDs
            count_on_layer = np.count_nonzero(mask_2d)
            if count_on_layer > 0:
                # Get indices where mask is true
                y_idxs, x_idxs = np.nonzero(mask_2d)
                
                # Generate new IDs
                new_ids = np.arange(node_counter, node_counter + count_on_layer)
                node_grid[layer_map[lid], y_idxs, x_idxs] = new_ids
                
                # Node tables, built in bulk (plain Python ints/floats, no per-node loop)
                ids = new_ids.tolist()
                xs, ys = x_idxs.tolist(), y_idxs.tolist()
                layer = int(lid)
                mesh.nodes.extend(ids)
                mesh.node_map.update(zip(zip(xs, ys, repeat(layer)), ids))
                mesh.node_coords.update(zip(ids, zip((min_x + x_idxs * grid_size_mm).tolist(),
                                                     (min_y + y_idxs * grid_size_mm).tolist(),
                                                     repeat(layer))))

                node_counter += count_on_layer
                
                # 4. Generate Lateral Edges (Vectorized)
                # Physical props
                copper_info = stackup.get('copper', {}).get(lid, {})
                thick = copper_info.get('thickness_mm', 0.035)
                rho = stackup.get('resistivity', 1.7e-5)
                # Sheet conductance x (face length / node distance) = t/rho x copper fraction
                g_sheet = thick / rho

                # x-neighbours (y, x) <-> (y, x+1)
                if np.any(right_mask):
                    y_r, x_r = np.nonzero(right_mask)
                    u_ids = node_grid[layer_map[lid], y_r, x_r]
                    v_ids = node_grid[layer_map[lid], y_r, x_r + 1]
                    mesh.add_edges(u_ids, v_ids, g_sheet * fh[y_r, x_r])

                # y-neighbours (y, x) <-> (y+1, x)
                if np.any(top_mask):
                    y_t, x_t = np.nonzero(top_mask)
                    u_ids = node_grid[layer_map[lid], y_t, x_t]
                    v_ids = node_grid[layer_map[lid], y_t + 1, x_t]
                    mesh.add_edges(u_ids, v_ids, g_sheet * fv[y_t, x_t])

            if self.debug:
                self._log(f"  Layer {lid} vectorized mesh: {count_on_layer} nodes.")

        # 5. Vertical Connections (Vias & PTH)
        if self.log_callback:
            self.log_callback("Adding vertical interconnects...")
        
        # Helper to check if item matches net
        def match_net(item, name):
            net = self._get_val(item, 'net')
            n_name = self._get_val(net, 'name', "")
            return n_name == name

        # Get vias using proper API
        vias = self._get_board_items('vias')
        for via in vias:
            if match_net(via, net_name):
                self._add_vertical_link(mesh, via, stackup)
                    
        footprints = self._get_board_items('footprints')
        for fp in footprints:
            pads = self._get_val(fp, 'pads')
            if pads is None:
                defn = self._get_val(fp, 'definition')
                pads = self._get_val(defn, 'pads', [])
                
            for pad in pads:
                if match_net(pad, net_name):
                    # Check if PTH using numeric pad_type value
                    # pad_type: 0=SMD, 1=PTH, 2=CONN, 3=NPTH
                    p_type_val = self._get_val(pad, 'pad_type', None)
                    p_type_str = str(self._get_val(pad, 'type', ''))
                    
                    is_pth = (p_type_val == 1) or ('THROUGH' in p_type_str and 'NON' not in p_type_str)
                    
                    if is_pth:
                            pos = self._get_val(pad, 'position')

                            # Get layers from padstack
                            layers = self._get_val(pad, 'layers')
                            if not layers:
                                ps = self._get_val(pad, 'padstack')
                                if ps:
                                    layers = self._get_val(ps, 'layers')

                            # Barrel resistance from the drill; node search over the pad copper
                            size = copper_size_mm(pad)
                            pad_mm = min(size) if size else None
                            drill_mm = drill_diameter_mm(pad, default=pad_mm)
                            self._add_barrel(mesh, pos, layers, drill_mm or 0.0,
                                             max(pad_mm or 0.0, drill_mm or 0.0), stackup)

        return mesh

    def _calculate_vertical_g(self, layer_a, layer_b, stackup, diameter_mm):
        """Conductance of a plated barrel between two layers. diameter_mm: drill diameter.

        Barrel length runs from copper mid-plane to mid-plane: the dielectric in
        between, half of each end layer and every copper layer crossed on the way.
        """
        if layer_a == layer_b: return 1.0e9
        plating_thick = BARREL_PLATING_MM
        # Copper ring area: pi/4 * (d^2 - (d - 2t)^2) = pi * (d*t - t^2)
        area = math.pi * (diameter_mm * plating_thick - plating_thick**2)
        if area <= 0: return 1000.0
        rho = stackup.get('resistivity', 1.68e-5)
        h = 0
        l_min, l_max = min(layer_a, layer_b), max(layer_a, layer_b)
        for sub in stackup.get('substrate', []):
            sb = sub['between']
            if sb[0] is not None and sb[1] is not None:
                if min(sb) >= l_min and max(sb) <= l_max:
                    h += sub['thickness_mm']
        if h <= 0: h = 0.5
        for lid, info in stackup.get('copper', {}).items():
            t = info.get('thickness_mm', 0.035)
            if lid in (l_min, l_max):
                h += t / 2
            elif l_min < lid < l_max:
                h += t
        return area / (rho * h)

    def _barrel_nodes(self, mesh, x_mm, y_mm, layer, drill_r, search_r):
        """Nodes where a plated barrel meets one layer.

        Every node inside the drill circle (the barrel wall carries current all
        round, so the whole circle is joined to it). On a grid coarser than the
        drill: the node nearest the centre within search_r, or within one grid
        step. Returns (nodes, hub) with hub the node nearest the centre, or
        ([], None) if the layer has no copper there.
        """
        h = mesh.grid_step
        ox, oy = mesh.grid_origin
        reach = max(drill_r, search_r, h * 1.5)
        n = int(math.ceil(reach / h)) + 1
        cx, cy = int(round((x_mm - ox) / h)), int(round((y_mm - oy) / h))
        inside, nearest, best = [], None, None
        for ix in range(cx - n, cx + n + 1):
            for iy in range(cy - n, cy + n + 1):
                nid = mesh.node_map.get((ix, iy, layer))
                if nid is None:
                    continue
                d = math.hypot(ox + ix * h - x_mm, oy + iy * h - y_mm)
                if d <= drill_r + 1e-9:
                    inside.append(nid)
                if d <= reach + 1e-9 and (best is None or d < best):
                    nearest, best = nid, d
        if inside:
            return inside, min(inside, key=lambda k: math.hypot(mesh.node_coords[k][0] - x_mm,
                                                                mesh.node_coords[k][1] - y_mm))
        return ([nearest], nearest) if nearest is not None else ([], None)

    def _add_barrel(self, mesh, pos, layers, drill_mm, pad_mm, stackup):
        """Plated barrel (via or through-hole pad) through the given copper layers.

        On each layer the nodes inside the drill circle are tied to one hub node
        (the barrel is a copper cylinder: practically one potential all round),
        and consecutive layers' hubs are joined by the barrel resistance. Before,
        each layer was joined at a single grid point, so all the current was
        forced through one node: the via resistance grew without limit as the
        grid was refined (E1 on the validation board: +25 % at 0.1 mm, +37 % at
        0.025 mm).
        """
        if layers is None or len(layers) == 0:
            layers = stackup['copper'].keys()
        x_mm, y_mm = to_mm(pos.x), to_mm(pos.y)
        hubs = []
        for lid in sorted(layers):
            nodes, hub = self._barrel_nodes(mesh, x_mm, y_mm, lid, drill_mm / 2.0, pad_mm / 2.0)
            if hub is None:
                continue
            others = [k for k in nodes if k != hub]
            if others:
                t = stackup.get('copper', {}).get(lid, {}).get('thickness_mm', 0.035)
                g_tie = BARREL_TIE_FACTOR * t / stackup.get('resistivity', 1.68e-5)
                mesh.add_edges([hub] * len(others), others, g_tie)
            hubs.append(hub)

        if self.debug and len(hubs) < 2:
            self._log(f"      [VIA] Failed to connect layers @ ({x_mm:.2f}, {y_mm:.2f}): found nodes on layers {[mesh.node_coords[n][2] for n in hubs]}")

        for nid_a, nid_b in zip(hubs, hubs[1:]):
            la, lb = mesh.node_coords[nid_a][2], mesh.node_coords[nid_b][2]
            mesh.add_edge_direct(nid_a, nid_b, self._calculate_vertical_g(la, lb, stackup, drill_mm))

    def _add_vertical_link(self, mesh, via, stackup):
        """Adds vertical connectivity for a via."""
        layers = self._get_val(via, 'layers')
        if not layers:
            ps = self._get_val(via, 'padstack')
            if ps:
                layers = self._get_val(ps, 'layers')
        
        if not layers:
            lp = self._get_val(via, 'layer_pair')
            if lp:
                s_lid, e_lid = min(lp), max(lp)
                all_cu = sorted(stackup['copper'].keys())
                layers = [l for l in all_cu if s_lid <= l <= e_lid]
            else:
                # Default to all copper layers
                layers = list(stackup['copper'].keys())

        pos = getattr(via, 'start', None)
        if not pos: 
             pos = getattr(via, 'position', None)
             
        if not pos: return

        # Barrel resistance from the drill; fallback node search over the via pad
        pad_mm = copper_diameter_mm(via, default=0.6)
        drill_mm = drill_diameter_mm(via, default=pad_mm)
        self._add_barrel(mesh, pos, layers, drill_mm, pad_mm, stackup)


