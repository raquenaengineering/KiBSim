"""Interactive result plots (pyqtgraph): per-layer voltage maps and a 3D view."""
import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QEvent, QPoint, QRectF, QSignalBlocker
from PySide6.QtGui import QVector4D
from PySide6.QtWidgets import QHBoxLayout, QLabel, QTabWidget, QVBoxLayout, QWidget

from kibsim.visualization.layer_grid import LayerGrid, mesh_to_layer_grids
from kibsim.kicad.overlay import F_CU as F_CU_LAYER  # KiCad API id of F.Cu: the mask is shown on its map

pg.setConfigOptions(imageAxisOrder="col-major", antialias=False)

# Drop colours: blue = least drop, then green, yellow, red = most drop (smooth transitions).
# On a supply rail the most drop is the LOWEST voltage; on a return net (e.g. GND) the
# "drop" is its rise, so there the HIGHEST voltage is red.
DROP_COLORS = [(25, 70, 230), (0, 180, 60), (250, 220, 0), (220, 20, 20)]   # least -> most drop

# Tab bars in the Results tab: the selected tab gets a strong colour so it is
# obvious which rail (red) and which view (blue) is shown.
_TAB_STYLE = """
QTabBar::tab {{
    background: #ececec; color: #202020;
    border: 1px solid #c4c4c4; border-bottom: none;
    border-top-left-radius: 4px; border-top-right-radius: 4px;
    padding: 4px 12px; margin-right: 2px;
}}
QTabBar::tab:hover:!selected {{ background: #dcdcdc; }}
QTabBar::tab:selected {{ background: {color}; color: white; border-color: {color}; font-weight: bold; }}
"""
RAIL_TAB_COLOR = "#c62828"  # red: active rail (bus)
VIEW_TAB_COLOR = "#1565c0"  # blue: active view (3D / layer)


def highlight_active_tab(tab_widget, color):
    """Give the selected tab of a QTabWidget a solid background colour."""
    tab_widget.tabBar().setStyleSheet(_TAB_STYLE.format(color=color))
OUTLINE_COLOR = (230, 230, 230)  # board outline: light grey, readable over the map and black
SILK_COLOR = (255, 255, 255, 230)  # front silkscreen: thin white lines over the map
MASK_RGBA = (20, 140, 60, 90)      # front solder mask: translucent green (~35 %), openings clear


def silk_xy(overlay):
    """(x, y) arrays of the front silkscreen polylines, NaN-separated (one plot item), or None."""
    silk = getattr(overlay, "silk", None) if overlay else None
    if not silk:
        return None
    return outline_xy(silk)


def mask_region_of(overlay, outline):
    """The front mask (board minus openings) as shapely geometry, cached on the overlay; None if none."""
    if not overlay or not outline or not getattr(overlay, "mask_openings", None):
        return None
    cache = overlay.__dict__.setdefault("_region_cache", {})
    key = id(outline)
    if key not in cache:
        try:
            cache[key] = overlay.mask_region(outline)
        except Exception:
            cache[key] = None
    return cache[key]


def mask_path_item(region):
    """A filled path item (odd-even: openings stay clear) for a 2D plot, or None."""
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QBrush, QColor, QPainterPath, QPolygonF
    from PySide6.QtWidgets import QGraphicsPathItem
    if region is None or region.is_empty:
        return None
    path = QPainterPath()
    path.setFillRule(Qt.FillRule.OddEvenFill)
    polys = getattr(region, "geoms", [region])
    for poly in polys:
        for ring in [poly.exterior, *poly.interiors]:
            path.addPolygon(QPolygonF([QPointF(x, y) for x, y in ring.coords]))
    item = QGraphicsPathItem(path)
    item.setBrush(QBrush(QColor(*MASK_RGBA)))
    item.setPen(Qt.PenStyle.NoPen)
    return item


def mask_rgba(region, bounds, max_pixels=4_000_000):
    """(nx, ny, 4) uint8 image of the mask over bounds (xmin, ymin, xmax, ymax), and its pixel step."""
    import shapely
    xmin, ymin, xmax, ymax = bounds
    step = max(0.1, ((xmax - xmin) * (ymax - ymin) / max_pixels) ** 0.5)
    xs = xmin + (np.arange(int(np.ceil((xmax - xmin) / step)) + 1)) * step
    ys = ymin + (np.arange(int(np.ceil((ymax - ymin) / step)) + 1)) * step
    X, Y = np.meshgrid(xs, ys, indexing="ij")
    shapely.prepare(region)
    inside = shapely.contains_xy(region, X, Y)
    img = np.zeros(X.shape + (4,), dtype=np.uint8)
    img[inside] = MASK_RGBA
    return np.ascontiguousarray(img), step


def drop_colormap(return_net=False):
    """Colour map from the lowest to the highest voltage of the scale.

    Supply rail: lowest voltage = most drop = red ... highest = blue.
    Return net: lowest (its 0 V reference) = blue ... highest rise = red.
    """
    colors = DROP_COLORS if return_net else DROP_COLORS[::-1]
    pos = np.linspace(0.0, 1.0, len(colors))
    return pg.ColorMap(pos, [c + (255,) for c in colors])


_colormap = drop_colormap   # default: a supply rail


def outline_xy(outline):
    """Join polylines into x, y arrays separated by NaN (one plot item, gaps between pieces)."""
    if not outline:
        return np.empty(0), np.empty(0)
    nan = np.array([[np.nan, np.nan]])
    pts = np.concatenate([np.vstack([p, nan]) for p in outline])
    return pts[:, 0], pts[:, 1]


def outline_segments_3d(outline, z):
    """(2*S, 3) vertex pairs for GL 'lines' mode, y flipped as in the 3D view."""
    pairs = [np.stack([p[:-1], p[1:]], axis=1).reshape(-1, 2) for p in outline if len(p) > 1]
    if not pairs:
        return np.empty((0, 3), np.float32)
    xy = np.concatenate(pairs)
    return np.column_stack([xy[:, 0], -xy[:, 1], np.full(len(xy), z)]).astype(np.float32)


def _bounds(grids, outline):
    """(xmin, ymin, xmax, ymax) in mm covering the copper and the board outline."""
    boxes = []
    for g in grids.values():
        x, y, w, h = g.rect
        boxes.append((x, y, x + w, y + h))
    for p in outline or []:
        if len(p):
            boxes.append((p[:, 0].min(), p[:, 1].min(), p[:, 0].max(), p[:, 1].max()))
    b = np.array(boxes)
    return b[:, 0].min(), b[:, 1].min(), b[:, 2].max(), b[:, 3].max()


FLAT_RANGE_V = 1e-9   # a rail whose voltages span less than this has no drop to show
# Auto (and return nets, always on their full range) would spread blue -> red over any
# difference, even a few uV of rounding or a negligible current. Below the readout's
# resolution (4 decimals = 0.1 mV) a net counts as having no drop: shown blue.
AUTO_MIN_SPAN_V = 1e-4


def flat_levels(v, return_net=False):
    """Scale for a net with no drop at all (all at voltage v): it must show blue.

    The scale is put just on the 'least drop' side of v, so v is beyond the blue
    end and clipped to it: below v on a supply rail (blue = highest), above v on a
    return net (blue = lowest). The margin is far larger than the rounding of the
    32-bit values the maps are drawn from (~1e-7 relative), which could otherwise
    put v past the RED end of a zero-width scale.
    """
    d = max(1e-6, abs(v) * 1e-5)
    return (v + d, v + 2 * d) if return_net else (v - 2 * d, v - d)


def drop_levels(v_max: float, drop_pct: float, v_min: float = None):
    """Colour scale: from (1 - scale range %) of the rail's max voltage up to the max.

    A percentage of ~0 V means nothing, so for ground-like rails (max ~ 0 V)
    the scale spans the rail's actual voltage range instead (needs v_min).
    """
    if abs(v_max) < 1e-6 and v_min is not None:
        lo, hi = v_min, v_max
    else:
        lo, hi = v_max * (1.0 - drop_pct / 100.0), v_max
    if hi - lo < FLAT_RANGE_V:  # no range (0 %, or a flat 0 V rail): all blue
        return flat_levels(v_max)
    return lo, hi


def scale_levels(rail_result, scale_pct, auto=False):
    """Colour range (lo, hi) of one rail's plots.

    auto: the simulated minimum to maximum. Otherwise a supply rail spans
    scale_pct % below its maximum; a return net (e.g. GND, from 0 V at its
    reference up to the ground rise) always uses its full range. On those full
    ranges, a span below AUTO_MIN_SPAN_V (0.1 mV) counts as no drop: blue.
    """
    r = rail_result
    is_return = getattr(r, "role", "supply") == "return"
    full = auto or is_return
    span = r.v_max - r.v_min
    if span < FLAT_RANGE_V or (full and span < AUTO_MIN_SPAN_V):
        # No (visible) drop: blue everywhere. The scale goes beyond the whole span, on the
        # least-drop side: below the lowest voltage of a supply rail, above the highest of a
        # return net.
        return flat_levels(r.v_max, return_net=True) if is_return else flat_levels(r.v_min)
    if full:
        return r.v_min, r.v_max
    return drop_levels(r.v_max, scale_pct, r.v_min)


def format_volts(v):
    return f"{v:.4f} V"


def format_celsius(v):
    return f"{v:.1f} °C"


class LayerPlot(QWidget):
    """2D voltage map of one copper layer, with hover readout and colour bar."""

    def __init__(self, grid: LayerGrid, layer_name: str, levels, outline=None, parent=None, cmap=None,
                 fmt=None, empty_text="no copper", quantity=("voltage", "Voltage (V)"), overlay=None,
                 show_mask=False, silk_visible=True, mask_visible=True):
        super().__init__(parent)
        self.fmt = fmt or format_volts
        self.empty_text = empty_text
        self.quantity = quantity          # (name in the hover hint, colour bar label)
        self.grid = grid
        cmap = cmap or _colormap()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.readout = QLabel(f"Hover over the {'copper' if empty_text == 'no copper' else 'board'} "
                              f"to read the {self.quantity[0]}")
        layout.addWidget(self.readout)

        self.plot = pg.PlotWidget()
        layout.addWidget(self.plot, 1)
        pi = self.plot.getPlotItem()
        pi.setTitle(f"Layer: {layer_name}")
        pi.setLabel("bottom", "X", units="mm")
        pi.setLabel("left", "Y", units="mm")
        pi.setAspectLocked(True)
        pi.invertY(True)  # KiCad orientation: y grows downwards
        pi.showGrid(x=True, y=True, alpha=0.2)

        self.image = pg.ImageItem(grid.values)
        self.image.setRect(QRectF(*grid.rect))
        self.image.setColorMap(cmap)
        pi.addItem(self.image)

        self.color_bar = pg.ColorBarItem(values=levels, colorMap=cmap, label=self.quantity[1],
                                         interactive=True)
        self.color_bar.setImageItem(self.image, insert_in=pi)

        # Board outline on top of the map, as a position reference
        self.outline_item = None
        if outline:
            x, y = outline_xy(outline)
            self.outline_item = pg.PlotDataItem(x, y, connect="finite",
                                                pen=pg.mkPen(OUTLINE_COLOR, width=1.5))
            self.outline_item.setZValue(10)
            pi.addItem(self.outline_item)
            pi.autoRange()  # frame the whole board, not just this rail's copper

        # Front solder mask (F.Cu map only) and front silkscreen, to locate the results
        self.mask_item = None
        region = mask_region_of(overlay, outline) if show_mask else None
        if region is not None:
            self.mask_item = mask_path_item(region)
            if self.mask_item is not None:
                self.mask_item.setZValue(8)
                pi.addItem(self.mask_item, ignoreBounds=True)
        self.silk_item = None
        sxy = silk_xy(overlay)
        if sxy is not None:
            self.silk_item = pg.PlotDataItem(*sxy, connect="finite", pen=pg.mkPen(SILK_COLOR, width=1))
            self.silk_item.setZValue(9)
            pi.addItem(self.silk_item, ignoreBounds=True)
        self.set_overlay_visible(silk_visible, mask_visible)

        # Voltage label that follows the mouse pointer over copper
        self.cursor_label = pg.TextItem(color=(255, 255, 255), fill=pg.mkBrush(0, 0, 0, 180),
                                        anchor=(-0.08, 1.15))  # just above-right of the pointer
        self.cursor_label.setZValue(20)
        self.cursor_label.hide()
        pi.addItem(self.cursor_label, ignoreBounds=True)  # must not affect auto-range / fit

        self.plot.scene().sigMouseMoved.connect(self._on_mouse_moved)
        self.plot.installEventFilter(self)  # hide the label when the pointer leaves

    def set_levels(self, lo, hi):
        self.color_bar.setLevels(values=(lo, hi))

    def set_overlay_visible(self, silk=True, mask=True):
        if self.silk_item is not None:
            self.silk_item.setVisible(bool(silk))
        if self.mask_item is not None:
            self.mask_item.setVisible(bool(mask))

    def fit_view(self):
        """Zoom so the board (outline and copper) fills the canvas."""
        self.plot.getPlotItem().vb.autoRange(padding=0.02)

    def readout_text(self, x_mm, y_mm):
        v = self.grid.value_at(x_mm, y_mm)
        x_mm, y_mm = round(x_mm, 2) + 0.0, round(y_mm, 2) + 0.0  # avoid "-0.00"
        where = f"X {x_mm:8.2f} mm   Y {y_mm:8.2f} mm"
        return f"{where}   |   {self.fmt(v)}" if v is not None else f"{where}   |   {self.empty_text}"

    def _on_mouse_moved(self, scene_pos):
        vb = self.plot.getPlotItem().vb
        if not vb.sceneBoundingRect().contains(scene_pos):
            self.cursor_label.hide()
            return
        p = vb.mapSceneToView(scene_pos)
        self.readout.setText(self.readout_text(p.x(), p.y()))
        v = self.grid.value_at(p.x(), p.y())
        if v is None:
            self.cursor_label.hide()
        else:
            self.cursor_label.setText(self.fmt(v))
            self.cursor_label.setPos(p.x(), p.y())
            self.cursor_label.show()

    def eventFilter(self, obj, event):
        # getattr: Qt can still deliver events while the widget is being torn down
        if obj is getattr(self, "plot", None) and event.type() == QEvent.Type.Leave:
            self.cursor_label.hide()
        return super().eventFilter(obj, event)


def grid_to_rgba(grid: LayerGrid, levels, cmap=None) -> np.ndarray:
    """(nx, ny, 4) uint8 colour image of a layer; cells without copper are transparent."""
    lo, hi = levels
    norm = np.clip((grid.values - lo) / (hi - lo), 0.0, 1.0)
    cmap = cmap or _colormap()
    rgba = cmap.map(np.nan_to_num(norm, nan=0.0).ravel(), mode="byte").reshape(grid.values.shape + (4,))
    rgba[..., 3] = np.where(np.isnan(grid.values), 0, 255)
    return np.ascontiguousarray(rgba, dtype=np.uint8)


class Rail3DView(QWidget):
    """All copper layers of a rail stacked in 3D (OpenGL); rotate with the mouse.

    Each layer is one textured plane (the same image as its 2D map), which is
    solid at any zoom and far lighter than drawing every node as a point.
    """

    def __init__(self, grids, layer_order, levels, outline=None, layer_names=None, parent=None, cmap=None,
                 fmt=None, quantity=("voltage", "Voltage (V)"), overlay=None, silk_visible=True,
                 mask_visible=True):
        super().__init__(parent)
        self.fmt = fmt or format_volts
        self.quantity = quantity
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.cmap = cmap or _colormap()
        self.planes = {}  # layer_id -> (GLImageItem, LayerGrid)
        self.outline_items = []
        self.silk_item = None
        self.mask_item = None
        self.color_bar = None
        self.layer_names = layer_names or {}
        try:
            import pyqtgraph.opengl as gl
            from OpenGL import GL
        except ImportError as e:  # PyOpenGL missing
            layout.addWidget(QLabel(f"3D view unavailable (OpenGL support missing: {e})"))
            return

        if not grids:
            layout.addWidget(QLabel("No mesh nodes to display."))
            return
        xmin, ymin, xmax, ymax = _bounds(grids, outline)
        span = max(xmax - xmin, ymax - ymin, 1e-3)

        # Top layer highest; layers spaced by a fraction of the board size
        order = [lid for lid in layer_order if lid in grids] + sorted(set(grids) - set(layer_order))
        spacing = span * 0.15
        layer_z = {lid: (len(order) - 1 - i) * spacing for i, lid in enumerate(order)}

        self.view = gl.GLViewWidget()
        self.view.setBackgroundColor("k")

        # Colour legend beside the 3D view (a GL scene has no axes of its own).
        # Interactive like the 2D maps: dragging its handles re-colours the planes.
        legend = pg.GraphicsLayoutWidget()
        legend.setFixedWidth(110)
        self.color_bar = pg.ColorBarItem(values=levels, colorMap=self.cmap, label=self.quantity[1],
                                         interactive=True)
        legend.addItem(self.color_bar)
        self.color_bar.sigLevelsChanged.connect(lambda bar: self._recolor(bar.levels()))

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        row.addWidget(self.view, 1)
        row.addWidget(legend)
        layout.addLayout(row, 1)
        layout.addWidget(QLabel("Drag to rotate, scroll to zoom. Top layer is highest. "
                                f"Hover over copper to read the {self.quantity[0]}."))

        # Alpha-blended, no depth test: planes are added bottom-up so upper
        # layers draw over lower ones, and copper-free cells stay see-through.
        gl_options = {GL.GL_DEPTH_TEST: False, GL.GL_BLEND: True,
                      'glBlendFunc': (GL.GL_SRC_ALPHA, GL.GL_ONE_MINUS_SRC_ALPHA)}
        for lid in reversed(order):
            g = grids[lid]
            item = gl.GLImageItem(grid_to_rgba(g, levels, self.cmap), glOptions=gl_options)
            # Texture pixel (i, j) -> mm; y flipped so the view matches KiCad's top view
            gx, gy, _gw, _gh = g.rect
            item.scale(g.step, -g.step, 1)
            item.translate(gx, -gy, layer_z[lid])
            self.view.addItem(item)
            self.planes[lid] = (item, g)

            # Board outline at this layer's height, drawn right after its plane
            seg = outline_segments_3d(outline or [], layer_z[lid])
            if len(seg):
                lines = gl.GLLinePlotItem(pos=seg, mode="lines", color=tuple(c / 255 for c in OUTLINE_COLOR) + (1.0,),
                                          width=1.5, antialias=True, glOptions=gl_options)
                self.view.addItem(lines)
                self.outline_items.append(lines)

        # Front solder mask and silkscreen on the top plane (F.Cu's height if this view has it).
        # Their blend keeps the framebuffer opaque (alpha: ONE, ONE_MINUS_SRC_ALPHA): with the plain
        # blend, translucent pixels lowered the stored alpha and Qt showed them magenta.
        z_top = layer_z.get(F_CU_LAYER, max(layer_z.values()))
        overlay_gl = {GL.GL_DEPTH_TEST: False, GL.GL_BLEND: True,
                      'glBlendFuncSeparate': (GL.GL_SRC_ALPHA, GL.GL_ONE_MINUS_SRC_ALPHA,
                                              GL.GL_ONE, GL.GL_ONE_MINUS_SRC_ALPHA)}
        region = mask_region_of(overlay, outline)
        if region is not None:
            try:
                img, step = mask_rgba(region, (xmin, ymin, xmax, ymax))
                self.mask_item = gl.GLImageItem(img, glOptions=overlay_gl)
                self.mask_item.scale(step, -step, 1)
                self.mask_item.translate(xmin - step / 2, -(ymin - step / 2), z_top)
                self.view.addItem(self.mask_item)
            except Exception:
                self.mask_item = None
        silk = getattr(overlay, "silk", None) if overlay else None
        if silk:
            seg = outline_segments_3d(silk, z_top)
            if len(seg):
                self.silk_item = gl.GLLinePlotItem(pos=seg, mode="lines", color=tuple(c / 255 for c in SILK_COLOR),
                                                   width=1.0, antialias=True, glOptions=overlay_gl)
                self.view.addItem(self.silk_item)
        self.set_overlay_visible(silk_visible, mask_visible)

        # Bounding box of everything drawn, in view coordinates (y flipped)
        self._bbox = ((xmin, xmax), (-ymax, -ymin), (0.0, (len(order) - 1) * spacing))
        cx, cy = (xmin + xmax) / 2, -(ymin + ymax) / 2
        cz = (len(order) - 1) * spacing / 2
        self.view.opts["center"] = pg.Vector(cx, cy, cz)
        self.view.setCameraPosition(distance=span * 2.0, elevation=28, azimuth=-60)

        # Voltage under the mouse pointer
        self._layer_z = layer_z
        self._top_first = order  # draw order reversed: the layer you see is the first hit
        self.cursor_label = QLabel(self.view)
        self.cursor_label.setStyleSheet("background: rgba(0, 0, 0, 180); color: white; padding: 2px 4px;")
        self.cursor_label.hide()
        self.view.setMouseTracking(True)
        self.view.installEventFilter(self)

    def pick(self, px, py):
        """What is under widget pixel (px, py): (layer_id, volts, x_mm, y_mm) or None.

        Casts the camera ray through the pixel and returns the first layer, from
        the top down, with copper where the ray crosses it. That matches what is
        drawn: upper planes are painted over lower ones.
        """
        if self.color_bar is None:
            return None
        w, h = max(self.view.width(), 1), max(self.view.height(), 1)
        mvp = self.view.projectionMatrix((0, 0, w, h), (0, 0, w, h)) * self.view.viewMatrix()
        inv, ok = mvp.inverted()
        if not ok:
            return None
        nx, ny = 2.0 * px / w - 1.0, 1.0 - 2.0 * py / h
        a, b = inv.map(QVector4D(nx, ny, -1.0, 1.0)), inv.map(QVector4D(nx, ny, 1.0, 1.0))
        a = np.array([a.x(), a.y(), a.z()]) / a.w()
        b = np.array([b.x(), b.y(), b.z()]) / b.w()
        d = b - a
        if abs(d[2]) < 1e-12:  # ray parallel to the layers
            return None
        for lid in self._top_first:
            t = (self._layer_z[lid] - a[2]) / d[2]
            if t < 0:
                continue
            x, y_view = a[0] + t * d[0], a[1] + t * d[1]
            _item, grid = self.planes[lid]
            v = grid.value_at(x, -y_view)  # the 3D view flips y
            if v is not None:
                return lid, v, x, -y_view
        return None

    def eventFilter(self, obj, event):
        # getattr: Qt can still deliver events while the widget is being torn down
        if getattr(self, "cursor_label", None) is not None and obj is getattr(self, "view", None):
            if event.type() == QEvent.Type.MouseMove:
                pos = event.position()
                hit = self.pick(pos.x(), pos.y())
                if hit is None:
                    self.cursor_label.hide()
                else:
                    lid, v, _x, _y = hit
                    self.cursor_label.setText(f"{self.layer_names.get(lid, lid)}  {self.fmt(v)}")
                    self.cursor_label.adjustSize()
                    self.cursor_label.move(QPoint(int(pos.x()) + 14, int(pos.y()) - 26))
                    self.cursor_label.show()
            elif event.type() == QEvent.Type.Leave:
                self.cursor_label.hide()
        return super().eventFilter(obj, event)

    def fit_view(self, margin=0.04):
        """Centre the board and move the camera as close as possible while all of
        it stays on screen, keeping the current rotation."""
        if self.color_bar is None:  # no 3D scene
            return
        (x0, x1), (y0, y1), (z0, z1) = self._bbox
        self.view.opts["center"] = pg.Vector((x0 + x1) / 2, (y0 + y1) / 2, (z0 + z1) / 2)
        corners = [QVector4D(x, y, z, 1.0) for x in (x0, x1) for y in (y0, y1) for z in (z0, z1)]
        w, h = max(self.view.width(), 1), max(self.view.height(), 1)
        limit = 1.0 - margin

        def fits(distance):
            self.view.opts["distance"] = distance
            mvp = self.view.projectionMatrix((0, 0, w, h), (0, 0, w, h)) * self.view.viewMatrix()
            for c in corners:
                p = mvp.map(c)
                if p.w() <= 0 or abs(p.x() / p.w()) > limit or abs(p.y() / p.w()) > limit:
                    return False
            return True

        # Closest distance at which everything is visible (fits() is monotonic in distance)
        span = max(x1 - x0, y1 - y0, z1 - z0, 1e-3)
        near, far = span * 0.01, span * 100.0
        for _ in range(40):
            mid = (near + far) / 2
            near, far = (near, mid) if fits(mid) else (mid, far)
        self.view.opts["distance"] = far
        self.view.update()

    def _recolor(self, levels):
        for item, g in self.planes.values():
            item.setData(grid_to_rgba(g, levels, self.cmap))

    def set_overlay_visible(self, silk=True, mask=True):
        if self.silk_item is not None:
            self.silk_item.setVisible(bool(silk))
        if self.mask_item is not None:
            self.mask_item.setVisible(bool(mask))

    def set_levels(self, lo, hi):
        if self.color_bar is None:
            return
        with QSignalBlocker(self.color_bar):  # recolour once, not again via the signal
            self.color_bar.setLevels(values=(lo, hi))
        self._recolor((lo, hi))


class RailResultsWidget(QTabWidget):
    """Tabs for one rail: '3D View' plus one map per copper layer."""

    def __init__(self, rail_result, stackup, scale_pct, board_outline=None, parent=None, auto=False,
                 overlay=None, silk_visible=True, mask_visible=True):
        super().__init__(parent)
        highlight_active_tab(self, VIEW_TAB_COLOR)
        self.rail_result = rail_result
        copper = (stackup or {}).get("copper", {})
        layer_order = list((stackup or {}).get("layer_order", []))

        grids = mesh_to_layer_grids(rail_result.mesh, rail_result.results)
        levels = scale_levels(rail_result, scale_pct, auto)
        # Red = most drop: the lowest voltage on a supply rail, the highest rise on a return net
        self.cmap = drop_colormap(return_net=getattr(rail_result, "role", "supply") == "return")

        layer_names = {lid: copper.get(lid, {}).get("name", str(lid)) for lid in grids}
        vis = dict(silk_visible=silk_visible, mask_visible=mask_visible)
        self.view_3d = Rail3DView(grids, layer_order, levels, outline=board_outline, layer_names=layer_names,
                                  cmap=self.cmap, overlay=overlay, **vis)
        self.addTab(self.view_3d, "3D View")

        self.layer_plots = []
        ordered = [lid for lid in layer_order if lid in grids] + sorted(set(grids) - set(layer_order))
        for lid in ordered:
            name = copper.get(lid, {}).get("name", str(lid))
            plot = LayerPlot(grids[lid], name, levels, outline=board_outline, cmap=self.cmap, overlay=overlay,
                             show_mask=lid == F_CU_LAYER, **vis)
            self.layer_plots.append(plot)
            self.addTab(plot, name)

    def set_scale(self, scale_pct, auto=False):
        """Re-colour all views (Scale range % or Auto); no re-run needed."""
        lo, hi = scale_levels(self.rail_result, scale_pct, auto)
        self.view_3d.set_levels(lo, hi)
        for plot in self.layer_plots:
            plot.set_levels(lo, hi)

    def set_overlay_visible(self, silk=True, mask=True):
        """Show / hide the front silkscreen and solder mask on every view."""
        for view in [self.view_3d] + self.layer_plots:
            view.set_overlay_visible(silk, mask)

    def step_view(self, delta):
        """Next/previous view (3D, then layers). Does nothing past the first/last view."""
        target = self.currentIndex() + delta
        if 0 <= target < self.count():
            self.setCurrentIndex(target)

    def fit_current_view(self):
        page = self.currentWidget()
        if hasattr(page, "fit_view"):
            page.fit_view()
