"""OpenGL 3D viewport: rendering, picking, navigation, view cube."""
from __future__ import annotations

import math
import time
from dataclasses import dataclass

import numpy as np
from OpenGL import GL
from PySide6.QtCore import Qt, Signal, QTimer, QPointF, QRectF, QPoint
from PySide6.QtGui import QPainter, QColor, QFont, QPen, QPolygonF, QSurfaceFormat, QCursor, QImage
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from PySide6.QtWidgets import QLabel

from .. import kernel as K
from . import theme
from . import boxsel
from . import navstyles
from . import cursors
from .camera import Camera, STANDARD_VIEWS, basis

PLANE_HALF = 75.0          # the default planes are 150 x 150 mm


def _default_popup(vp, x, y, rows, on_hover, on_choose, on_close):
    from .select_other import SelectOtherPopup
    p = SelectOtherPopup(rows, on_hover, on_choose, on_close, parent=vp)
    p.popup_at(vp.mapToGlobal(QPoint(int(x), int(y))))
    return p


@dataclass(frozen=True)
class Pick:
    kind: str           # face | edge | vertex | region | plane | sketch_line | part | sketch_point
    key: tuple          # identifying tuple, e.g. (part_id, face_index)

    def label(self):
        names = {"face": "Face", "edge": "Edge", "vertex": "Vertex", "region": "Sketch region", "plane": "Plane",
                 "axis": "Axis", "sketch_line": "Sketch line", "part": "Part", "sketch_point": "Sketch point",
                 "connector": "Mate connector", "canvas": "Canvas"}
        return names.get(self.kind, self.kind)


def _ray_tris(o, d, V, T):
    """Möller–Trumbore for many triangles. Returns (t, tri_index) of the nearest hit or (inf, -1)."""
    if len(T) == 0:
        return np.inf, -1
    v0 = V[T[:, 0]].astype(np.float64)
    e1 = V[T[:, 1]] - v0
    e2 = V[T[:, 2]] - v0
    p = np.cross(d, e2)
    det = np.einsum("ij,ij->i", e1, p)
    ok = np.abs(det) > 1e-12
    inv = np.zeros_like(det)
    inv[ok] = 1.0 / det[ok]
    s = o - v0
    u = np.einsum("ij,ij->i", s, p) * inv
    q = np.cross(s, e1)
    v = (q @ d) * inv
    t = np.einsum("ij,ij->i", e2, q) * inv
    hit = ok & (u >= -1e-9) & (v >= -1e-9) & (u + v <= 1 + 1e-9) & (t > 0)
    if not hit.any():
        return np.inf, -1
    idx = np.where(hit)[0]
    k = idx[np.argmin(t[idx])]
    return float(t[k]), int(k)


def _ray_tris_kept(o, d, V, T, kept):
    """Nearest ray hit whose point survives the section cut."""
    if len(T) == 0:
        return np.inf, -1
    v0 = V[T[:, 0]].astype(np.float64)
    e1 = V[T[:, 1]] - v0
    e2 = V[T[:, 2]] - v0
    p = np.cross(d, e2)
    det = np.einsum("ij,ij->i", e1, p)
    ok = np.abs(det) > 1e-12
    inv = np.zeros_like(det)
    inv[ok] = 1.0 / det[ok]
    s = o - v0
    u = np.einsum("ij,ij->i", s, p) * inv
    q = np.cross(s, e1)
    v = (q @ d) * inv
    t = np.einsum("ij,ij->i", e2, q) * inv
    hit = ok & (u >= -1e-9) & (v >= -1e-9) & (u + v <= 1 + 1e-9) & (t > 0)
    idx = np.where(hit)[0]
    if not len(idx):
        return np.inf, -1
    pts = o + np.outer(t[idx], d)
    good = idx[kept(pts)]
    if not len(good):
        return np.inf, -1
    k = good[np.argmin(t[good])]
    return float(t[k]), int(k)


def _ray_hits(o, d, V, T, kept=None):
    """Every ray hit on the triangles (optionally only those surviving the section cut), as (t, tri_index)
    arrays; _ray_tris and _ray_tris_kept keep just the nearest."""
    if len(T) == 0:
        return np.zeros(0), np.zeros(0, int)
    v0 = V[T[:, 0]].astype(np.float64)
    e1 = V[T[:, 1]] - v0
    e2 = V[T[:, 2]] - v0
    p = np.cross(d, e2)
    det = np.einsum("ij,ij->i", e1, p)
    ok = np.abs(det) > 1e-12
    inv = np.zeros_like(det)
    inv[ok] = 1.0 / det[ok]
    s = o - v0
    u = np.einsum("ij,ij->i", s, p) * inv
    q = np.cross(s, e1)
    v = (q @ d) * inv
    t = np.einsum("ij,ij->i", e2, q) * inv
    idx = np.where(ok & (u >= -1e-9) & (v >= -1e-9) & (u + v <= 1 + 1e-9) & (t > 0))[0]
    if kept is not None and len(idx):
        idx = idx[kept(o + np.outer(t[idx], d))]
    return t[idx], idx


def _seg_dist(px, py, A, B):
    """Distance from a screen point to many screen segments (n,2). Returns (dist, param)."""
    ab = B - A
    L2 = np.einsum("ij,ij->i", ab, ab)
    L2[L2 == 0] = 1e-12
    t = np.clip(((px - A[:, 0]) * ab[:, 0] + (py - A[:, 1]) * ab[:, 1]) / L2, 0, 1)
    cx = A[:, 0] + t * ab[:, 0]
    cy = A[:, 1] + t * ab[:, 1]
    return np.hypot(cx - px, cy - py), t


class Viewport(QOpenGLWidget):
    MESH_CACHE_MIN = 600            # meshes the cache keeps at least; a bigger scene raises it (`fit_mesh_cache`)
    selectionChanged = Signal()
    hoverChanged = Signal(object)
    contextRequested = Signal(object, QPoint)       # Pick or None, global pos
    doubleClicked = Signal(object)
    pickFilterRejected = Signal(str)
    canvasPicked = Signal(str)                      # a click on a Selectable canvas: its feature id (I12.3)

    def __init__(self, parent=None):
        fmt = QSurfaceFormat()
        fmt.setSamples(4)
        fmt.setDepthBufferSize(24)
        super().__init__(parent)
        self.setFormat(fmt)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.cam = Camera()
        self.parts = []          # list of (pid, mesh, color)
        self.reference_ids = set()   # ids of reference (Context) bodies among self.parts
        self.transparent_ids = set() # ids the user made transparent (Shift+T): view state only, set by the window
        self.part_shapes = {}    # pid -> shape
        self.planes = []         # list of (key_tuple, Plane, label, half_size)
        self.axes = []           # list of (key_tuple, origin, direction, span or None, label); key = ("axis", fid)
        self.sketches = []       # list of (fid, SketchResult, region_meshes)
        self.hidden_sketch_regions = False
        self.sketch_see_through = True   # while sketching, draw solids translucent (setting `sketch_see_through`)
        self.preview_tool = None  # mesh of a translucent tool body
        self.overlays = []        # [((field_key, index), ("mesh", Mesh) | ("poly", ndarray))] dialog selections
        self.face_colors = {}     # part id -> {face index: (r, g, b)}
        self.section = None       # K.Plane when the section view is on (material on the -normal side is kept)
        self._section_cache_key = None
        self._section_meshes = {}
        self.measure_line = None  # (p1, p2) world points of a measured distance
        # drag arrows: dicts {origin, dir, value, on_drag(value), on_done()} — like Onshape's manipulators
        self.manipulators = []
        self._manip_drag = None
        self._manip_hover = None
        self.selection: list[Pick] = []
        self.hover: Pick | None = None
        self.hover_through = False                  # True only while the Select other list is open: hover ignores depth
        self._other_popup = None
        self.owner_name = None                      # Pick -> name of the part / sketch / plane it belongs to
        self.label_override = None                  # Pick -> the whole Select other row label, or None for the default
        self.popup_factory = None                   # (vp, x, y, rows, on_hover, on_choose, on_close); None = real popup
        self._cursor_xy = None                      # last mouse position, for the backtick key
        self.select_filter: set | None = None     # None = default selectable kinds
        self.user_filter: set | None = None       # kinds the user left switched on in the selection dropdown
        self._box_start = None                    # left-drag rubber-band selection: press point
        self._box = None                          # (x0, y0, x1, y1) while the box is being dragged
        self.sketcher = None                        # active sketch controller
        self.pick_handler = None                    # callable(Pick) while a feature dialog is open
        # how many things are selected, shown beside the mouse pointer like Onshape (a small widget that follows
        # the pointer, so moving the mouse doesn't redraw the 3D view)
        self.count_badge = QLabel(self)
        self.count_badge.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.count_badge.setStyleSheet("background: #e8891c; color: white; font-weight: 700; font-size: 12px; "
                                       "border-radius: 8px; padding: 1px 6px;")
        self.count_badge.hide()
        self.selectionChanged.connect(self._update_count_badge)
        self._mesh_cache = {}
        self._mesh_cache_limit = self.MESH_CACHE_MIN     # raised to fit the scene: a big import must not mesh itself again on every draw
        self._base_meshes = {}           # unplaced geometry -> its mesh, for parts placed many times (K.tessellate)
        self._placed_cache = {}
        self.progress_cb = None   # callable(i, n, text) while a long import fills the scene
        self.feature_hl = None    # {"faces": {pid: {i}}, "edges": {pid: {i}}, "polys": [pts]} from the feature list
        self._batch = None
        self._batch_version = 0
        self._gpu_version = -1
        self._vbos = {}
        self._use_vbo = True
        self._prog = None         # shiny shader (False if unavailable)
        self.shiny = True
        self._part_boxes = {}     # pid -> (lo, hi) of its mesh, to skip far-away parts when picking
        self._part_segs = {}      # pid -> (A, B, edge index) segment arrays for edge picking
        self.triads = []          # mate connectors: dicts {o, x, y, z, color, size_px}
        self.canvases = []        # Canvas images (I12.3): dicts of a CanvasOut's fields plus "image" (a QImage)
        self._canvas_tex = {}     # blob key -> GL texture id (made on first draw; the GL context's own)
        self.calibrating = None   # the Calibrate Canvas mode while it runs (calibrate_mode.CalibrateMode, I12.4)
        self.pick_points = []     # [(Pick, world point)]: drawn, pickable, not a mesh (connector triads)
        self.ghosts = []          # translucent highlight meshes: [(Mesh, (r, g, b, a))]
        self.drag_handler = None  # assemblies: object with press(x, y, e) -> bool, move(x, y, e), release(x, y, e)
        self._part_drag = False
        self._tp = None                # navigating with no button held (Touchpad style): (action, (x, y), pivot)
        self.orbit_mode = "cursor"     # what right-drag rotates about: cursor | centre | origin
        self.nav_style = navstyles.DEFAULT   # mouse style (View > Mouse style)
        self.zoom_speed = 1.0                # View > Zoom speed
        self._nav = None                     # what the current drag does: orbit / pan / zoom / None
        self._thumb = False            # drawing a clean picture for the home page
        self._orbiting = False
        self.last_click = None
        self.miss_handler = None        # callable() on a click that picks nothing while pick_handler is set
        # hover snap points (the mate dialog sets snap_provider: Pick -> [{"type", "pw", ...}])
        self.snap_provider = None
        self.snap_base: Pick | None = None
        self.snap_points: list = []
        self.snap_hi: dict | None = None
        self._press = None
        self._last = None
        self._moved = False
        self._pivot = None
        self._anim = None
        self._anim_timer = QTimer(self)
        self._anim_timer.timeout.connect(self._step_anim)
        self._zoom_left = 0.0
        self._zoom_at = (0.0, 0.0)
        self._zoom_timer = QTimer(self)
        self._zoom_timer.timeout.connect(self._step_zoom)
        self._segs = None
        self.show_planes = True
        from .viewcube import ViewCube
        self.cube = ViewCube()
        self.status_text = ""

    # ================================================================== scene
    def mesh_for(self, shape, kind="part"):
        # The cache keeps a reference to the shape so its memory (and hash) can't be reused by a new shape.
        key = (kind, hash(shape))
        hit = self._mesh_cache.get(key)
        if hit is not None and hit[0].IsSame(shape) and hit[0].IsEqual(shape):
            return hit[1]
        m = K.tessellate(shape, bases=self._base_meshes)
        if len(self._mesh_cache) > self._mesh_cache_limit:
            self._mesh_cache.clear()
        self._mesh_cache[key] = (shape, m)
        return m

    def fit_mesh_cache(self, n):
        """Make room in the mesh cache for a scene of `n` parts. Called before the engine seeds a scene's meshes:
        a cache that filled up halfway through would drop the first ones, and they would be meshed again here."""
        self._mesh_cache_limit = max(self.MESH_CACHE_MIN, 2 * n)

    def seed_mesh(self, shape, mesh, kind="part"):
        """Show `mesh` (made elsewhere: the engine's worker) for `shape` instead of meshing it here: the next
        set_scene finds it in the cache."""
        if len(self._mesh_cache) > self._mesh_cache_limit:
            self._mesh_cache.clear()
        self._mesh_cache[(kind, hash(shape))] = (shape, mesh)

    def forget_meshes(self, shapes, keep=()):
        """Drop the cached meshes of `shapes` (a closed tab's) and the shapes the caches hold with them, except
        those of `keep` (other open tabs) and of the scene shown now. Without this a closed tab's model stays in
        the caches until they overflow (#63)."""
        def unplaced(s):
            return s.Located(K.TopLoc_Location()) if not s.Location().IsIdentity() else s
        keep = [s for s in keep if s is not None] + [s for s in self.part_shapes.values() if s is not None]
        keep_h = {hash(s) for s in keep}
        drop_h = {hash(s) for s in shapes if s is not None} - keep_h
        gone = set()
        for key in [k for k in self._mesh_cache if k[1] in drop_h]:
            gone.add(id(self._mesh_cache.pop(key)[1]))
        for key in [k for k, hit in self._placed_cache.items() if id(hit[0]) in gone]:
            del self._placed_cache[key]
        keep_b = {hash(unplaced(s)) for s in keep}
        drop_b = {hash(unplaced(s)) for s in shapes if s is not None} - keep_b
        for key in [k for k in self._base_meshes if k[0] in drop_b]:
            del self._base_meshes[key]

    def placed_mesh(self, local_shape, M):
        """Mesh of a part placed by a 4x4 transform (assemblies): the part is tessellated once in its own
        coordinates and only the vertices move, so dragging stays fast."""
        m = self.mesh_for(local_shape)
        M = np.asarray(M, float)
        if np.allclose(M, np.eye(4), atol=1e-12):
            return m
        key = (id(m), M.tobytes())
        hit = self._placed_cache.get(key)
        if hit is not None and hit[0] is m:
            return hit[1]
        R, t = M[:3, :3], M[:3, 3]
        out = K.Mesh((m.verts @ R.T + t).astype(np.float32), (m.normals @ R.T).astype(np.float32), m.tris,
                     m.tri_face, m.face_ranges, [(np.asarray(e) @ R.T + t) for e in m.edge_polys],
                     (np.asarray(m.vertices, float) @ R.T + t).astype(np.float32), m.face_edges)
        if len(self._placed_cache) > 400:
            self._placed_cache.clear()
        self._placed_cache[key] = (m, out)
        return out

    def set_scene(self, parts, planes, sketches, axes=()):
        """parts: [(pid, shape, color, face_colors, transform, local_shape)] (the last three optional);
        planes: [(key, Plane, label)]; axes: [(key, origin, direction, span, label)]; sketches: [(fid, SketchResult)]."""
        parts = [tuple(x) + (None,) * (6 - len(x)) + (False,) * (7 - max(len(x), 6)) for x in parts]
        self.fit_mesh_cache(len(parts))
        if len(self._base_meshes) > self._mesh_cache_limit:
            self._base_meshes.clear()
        cb = self.progress_cb if len(parts) > 15 else None
        built = []
        for i, (pid, shape, color, _fc, M, local, _ref) in enumerate(parts):
            if cb is not None:
                cb(i, len(parts), "Preparing the 3D view")
            built.append((pid, self.mesh_for(shape) if M is None else self.placed_mesh(local, M), color))
        self.parts = built
        self.part_shapes = {pid: shape for pid, shape, *_ in parts}
        self.reference_ids = {x[0] for x in parts if x[6]}     # Context bodies: drawn translucent, still pickable
        self.face_colors = {pid: fc for pid, _s, _c, fc, *_ in parts if fc}
        self._build_batch(parts)
        self._part_boxes = {pid: (m.verts.min(0).astype(np.float64), m.verts.max(0).astype(np.float64))
                            for pid, m, _ in self.parts if len(m.verts)}
        self._part_segs = {}
        self._section_cache_key = None
        self.planes = planes
        self.axes = list(axes)
        self.canvases = []                      # the window sets them after (set_canvases); a scene has none by default
        self.sketches = [(fid, sr, [self.mesh_for(f, "region") for f in sr.regions]) for fid, sr in sketches]
        self._segs = None
        valid = []
        for p in self.selection:
            if self._pick_exists(p):
                valid.append(p)
        if len(valid) != len(self.selection):
            self.selection = valid
            self.selectionChanged.emit()
        if self.hover and not self._pick_exists(self.hover):
            self.hover = None
        self.update()

    def set_canvases(self, canvases):
        """The Canvas images to draw and pick (I12.3): dicts with a CanvasOut's fields (id, blob, origin, xdir, ydir,
        width, height, opacity, selectable) and "image", the decoded QImage (None while it cannot be read: not drawn).
        xdir and ydir already carry the rotation and the flips, so the picture maps along them as it is."""
        self.canvases = [c for c in canvases if c.get("image") is not None]
        live = {c["blob"] for c in self.canvases}
        if self._canvas_tex and not live >= set(self._canvas_tex):
            self._free_canvas_textures(live)
        self.update()

    def _free_canvas_textures(self, keep=()):
        for key in [k for k in self._canvas_tex if k not in keep]:
            tex = self._canvas_tex.pop(key)
            try:
                GL.glDeleteTextures([tex])
            except Exception:       # noqa: BLE001 -- no current GL context (offscreen): the texture goes with it
                pass

    def _canvas_texture(self, c):
        """The GL texture of a canvas's image, made on first use (row 0 of the QImage is the picture's top)."""
        tex = self._canvas_tex.get(c["blob"])
        if tex is not None:
            return tex
        img = c["image"].convertToFormat(QImage.Format_RGBA8888)
        w, h = img.width(), img.height()
        tex = GL.glGenTextures(1)
        GL.glBindTexture(GL.GL_TEXTURE_2D, tex)
        GL.glPixelStorei(GL.GL_UNPACK_ALIGNMENT, 1)
        GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MIN_FILTER, GL.GL_LINEAR)
        GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MAG_FILTER, GL.GL_LINEAR)
        GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_WRAP_S, GL.GL_CLAMP_TO_EDGE)
        GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_WRAP_T, GL.GL_CLAMP_TO_EDGE)
        GL.glTexImage2D(GL.GL_TEXTURE_2D, 0, GL.GL_RGBA, w, h, 0, GL.GL_RGBA, GL.GL_UNSIGNED_BYTE,
                        bytes(img.constBits()))
        self._canvas_tex[c["blob"]] = tex
        return tex

    @staticmethod
    def canvas_corners(c):
        """The four corners of a canvas, as ((x, y, z), (u, v)): the picture's bottom-left, bottom-right, top-right and
        top-left, with the texture coordinates of an image whose first row is its top."""
        o, x, y = (np.asarray(c[k], float) for k in ("origin", "xdir", "ydir"))
        hw, hh = float(c["width"]) / 2, float(c["height"]) / 2
        return [(o - hw * x - hh * y, (0.0, 1.0)), (o + hw * x - hh * y, (1.0, 1.0)),
                (o + hw * x + hh * y, (1.0, 0.0)), (o - hw * x + hh * y, (0.0, 0.0))]

    def _draw_canvases(self):
        """Each canvas as a textured quad in its frame at its stored opacity (I12.3): drawn after the solid parts, so
        a part in front hides it, and without writing depth, so a plane, a region or a sketch on the same plane
        draws over it. The blend is the scene's own (source alpha), the alpha being the opacity."""
        if not self.canvases:
            return
        GL.glEnable(GL.GL_DEPTH_TEST)
        GL.glDepthMask(GL.GL_FALSE)
        GL.glEnable(GL.GL_BLEND)
        GL.glBlendFuncSeparate(GL.GL_SRC_ALPHA, GL.GL_ONE_MINUS_SRC_ALPHA, GL.GL_ONE, GL.GL_ONE_MINUS_SRC_ALPHA)
        GL.glDisable(GL.GL_LIGHTING)
        GL.glEnable(GL.GL_POLYGON_OFFSET_FILL)
        GL.glPolygonOffset(1.0, 1.0)             # level with a face it lies on: the canvas comes out above the face
        GL.glEnable(GL.GL_TEXTURE_2D)
        GL.glTexEnvi(GL.GL_TEXTURE_ENV, GL.GL_TEXTURE_ENV_MODE, GL.GL_MODULATE)
        for c in self.canvases:
            GL.glBindTexture(GL.GL_TEXTURE_2D, self._canvas_texture(c))
            GL.glColor4f(1.0, 1.0, 1.0, min(100.0, max(0.0, float(c["opacity"]))) / 100.0)
            GL.glBegin(GL.GL_QUADS)
            for pt, (u, v) in self.canvas_corners(c):
                GL.glTexCoord2f(u, v)
                GL.glVertex3f(*[float(a) for a in pt])
            GL.glEnd()
        GL.glBindTexture(GL.GL_TEXTURE_2D, 0)
        GL.glDisable(GL.GL_TEXTURE_2D)
        GL.glDisable(GL.GL_POLYGON_OFFSET_FILL)
        GL.glDepthMask(GL.GL_TRUE)

    def _pick_canvas(self, o, d):
        """(distance along the ray, Pick) of the nearest Selectable, drawn canvas the ray meets inside its
        rectangle; (inf, None) when none."""
        best = (np.inf, None)
        for c in self.canvases:
            if not c.get("selectable", True):
                continue
            n = np.asarray(c["normal"], float)
            denom = float(d @ n)
            if abs(denom) < 1e-9:
                continue
            t = float((np.asarray(c["origin"], float) - o) @ n) / denom
            if t <= 0 or t >= best[0]:
                continue
            rel = o + t * d - np.asarray(c["origin"], float)
            if abs(rel @ np.asarray(c["xdir"], float)) <= c["width"] / 2 and \
                    abs(rel @ np.asarray(c["ydir"], float)) <= c["height"] / 2:
                best = (t, Pick("canvas", (c["id"],)))
        return best

    def set_transparent(self, ids):
        """Draw the parts with these ids translucent (Onshape's Shift+T). Only the drawing changes: they are
        still picked, measured and sectioned like any other part, and they are not reference bodies."""
        ids = set(ids)
        if ids == self.transparent_ids:
            return
        self.transparent_ids = ids
        self._build_batch(None)
        self.update()

    def _pick_exists(self, p: Pick):
        if p.kind in ("face", "edge", "part", "vertex"):
            return any(pid == p.key[0] for pid, _, _ in self.parts)
        if p.kind == "region":
            return any(fid == p.key[0] and p.key[1] < len(sr.regions) for fid, sr, _ in self.sketches)
        if p.kind in ("sketch_line", "sketch_point"):
            return any(fid == p.key[0] and p.key[1] in sr.sketch.entities for fid, sr, _ in self.sketches)
        if p.kind == "plane":
            return any(k == p.key for k, *_ in self.planes)
        if p.kind == "axis":
            return any(k[1:] == p.key for k, *_ in self.axes)
        return True

    def model_bounds(self):
        lo, hi = np.full(3, np.inf), np.full(3, -np.inf)
        for _, m, _ in self.parts:
            if len(m.verts):
                lo = np.minimum(lo, m.verts.min(0))
                hi = np.maximum(hi, m.verts.max(0))
        for _, sr, meshes in self.sketches:
            for m in meshes:
                if len(m.verts):
                    lo = np.minimum(lo, m.verts.min(0))
                    hi = np.maximum(hi, m.verts.max(0))
            for eid in sr.sketch.entities:
                for pts in sr.sketch.polylines(eid):
                    for u, v in pts:
                        w = sr.plane.to_world(u, v)
                        lo, hi = np.minimum(lo, w), np.maximum(hi, w)
        if self.sketcher is not None:
            sk = self.sketcher
            # only real geometry counts (the lone origin point has no size)
            pts = [sk.plane.to_world(*sk.sk.dim_pos(c)) for c in sk.sk.constraints if c.get("pos")]
            for eid in sk.sk.entities:
                pts += [sk.plane.to_world(u, v) for o in sk.sk.polylines(eid, 16) for u, v in o]
            for w in pts:
                lo, hi = np.minimum(lo, w), np.maximum(hi, w)
        if not np.all(np.isfinite(lo)):
            # nothing drawn yet: a sensible starting view about 80 mm across
            return np.array([-PLANE_HALF] * 3), np.array([PLANE_HALF] * 3)
        # never zoom in tighter than a few millimetres (e.g. a single point)
        centre, half = (lo + hi) / 2, np.maximum((hi - lo) / 2, 0.0)
        if half.max() < 2.5:
            half = np.full(3, 2.5)
        return centre - half, centre + half

    def plane_half(self):
        """Half-size of the default planes: fixed at 75 mm, so they're 150 x 150 mm whatever the model size."""
        return PLANE_HALF

    def axis_ends(self, origin, direction, span):
        """The two end points an axis is drawn between. The span is the stretch of the source geometry, drawn a
        tenth longer at each end; with no span the line is as long as the default planes are wide."""
        o, d = np.asarray(origin, float), np.asarray(direction, float)
        if span is not None and span[1] - span[0] > 1e-9:
            pad = 0.1 * (span[1] - span[0])
            t0, t1 = span[0] - pad, span[1] + pad
        else:
            t0, t1 = -self.plane_half(), self.plane_half()
        return o + t0 * d, o + t1 * d

    def _axes_live(self):
        """Axes are drawn and picked outside a sketch, and inside one only while the Use or Dimension tool
        (which project an axis into the sketch) is active."""
        sk = self.sketcher
        return self.show_planes and (sk is None or getattr(sk, "tool", None) in ("use", "dimension"))

    def _axis_hits(self, x, y):
        """[(screen distance, Pick, view z)] of the axes within the edge tolerance of a screen point."""
        out = []
        if not self._axes_live():
            return out
        for key, o, d, span, _label in self.axes:
            a, b = self.axis_ends(o, d, span)
            sa, sb = self.cam.to_screen(a), self.cam.to_screen(b)
            dist, t = _seg_dist(x, y, np.array([sa[:2]]), np.array([sb[:2]]))
            if dist[0] <= 7:
                out.append((float(dist[0]), Pick("axis", key[1:]), float(sa[2] + t[0] * (sb[2] - sa[2]))))
        return out

    # ================================================================== view control
    def animate_to(self, state, duration=0.35, pivot=None):
        """Animate the camera to `state`. With a pivot, that point stays put on screen while the view turns."""
        keep = None
        if pivot is not None:
            pivot = np.asarray(pivot, float)
            v = self.cam.R @ (pivot - self.cam.target)
            keep = (pivot, float(v[0]), float(v[1]))
        self._anim = (self.cam.state(), state, time.time(), duration, keep)
        self._anim_timer.start(15)

    def rotate_view_about(self, back, up, pivot, duration=0.4):
        """Turn the view to (back, up) about a point — the view cube's clicks and arrows use this."""
        R = basis(np.asarray(back, float), np.asarray(up, float))
        pivot = np.asarray(pivot, float)
        v = self.cam.R @ (pivot - self.cam.target)
        target = pivot - (v[0] * R[0] + v[1] * R[1])
        self.animate_to((target, R, self.cam.scale), duration, pivot=pivot)

    def _step_anim(self):
        if not self._anim:
            self._anim_timer.stop()
            return
        s0, s1, t0, dur, keep = self._anim
        t = min(1.0, (time.time() - t0) / dur)
        st = Camera.interpolate(s0, s1, t)
        if keep is not None:
            pv, vx, vy = keep
            Rt = st[1]
            st = (pv - (vx * Rt[0] + vy * Rt[1]), Rt, st[2])
        self.cam.set_state(st)
        if t >= 1:
            self._anim = None
            self._anim_timer.stop()
        self.update()

    def set_standard_view(self, name, fit=True, animate=True):
        back, up = STANDARD_VIEWS[name]
        self.set_view_dir(np.array(back, float), np.array(up, float), fit, animate)

    def set_view_dir(self, back, up, fit=True, animate=True):
        R = basis(back, up)
        if fit:
            lo, hi = self.model_bounds()
            target, scale = self.cam.fit_target(lo, hi, R)
        else:
            target, scale = self.cam.target, self.cam.scale
        st = (target, R, scale)
        if animate:
            self.animate_to(st)
        else:
            self.cam.set_state(st)
            self.update()

    def normal_to(self, plane: K.Plane, animate=True):
        R = basis(plane.normal, plane.ydir)
        lo, hi = self.model_bounds()
        target, scale = self.cam.fit_target(lo, hi, R)
        if animate:
            self.animate_to((target, R, scale))
        else:
            self.cam.set_state((target, R, scale))
            self.update()

    def look_along(self, normal=None, anchor=None, animate=True, axes=()):
        """N in the 3D view. With a flat thing's normal: look straight at it from whichever side is nearer, or
        from the other side if the view already is. With None: look from the opposite side (Right -> Left).
        Keeps the zoom; the view is turned so it sits square on screen — 'up' snaps to the nearest direction along
        or across `axes` (the face's longest straight edge, or a plane's X), or the X / Y / Z axes when there are
        none (a round face, or the flip). Centres on `anchor`."""
        R = self.cam.R
        back, up = np.asarray(R[2], float), np.asarray(R[1], float)
        if normal is None:
            nb = -back
        else:
            n = np.asarray(normal, float) / (np.linalg.norm(normal) + 1e-300)
            nb = n if float(n @ back) >= 0 else -n
            if float(nb @ back) > 1 - 1e-6:                  # already square to it: the other side
                nb = -nb
        u = up - (up @ nb) * nb
        if np.linalg.norm(u) < 1e-6:
            u = np.asarray(R[2], float) - (np.asarray(R[2], float) @ nb) * nb
        u = u / (np.linalg.norm(u) + 1e-300)
        best = None
        world = [np.array([1.0, 0, 0]), np.array([0, 1.0, 0]), np.array([0, 0, 1.0])]
        for a in (list(axes) or world):                     # the face's own edges first; else X / Y / Z
            a = np.asarray(a, float)
            a = a - (a @ nb) * nb                           # the axis as it lies across the screen
            L = np.linalg.norm(a)
            if L < 1e-6:
                continue
            a = a / L
            for cand in (a, -a, np.cross(nb, a), -np.cross(nb, a)):   # up, down, and the two square to it
                score = float(cand @ u)
                if best is None or score > best[0] + 1e-9:
                    best = (score, cand)
        if best is not None:
            u = best[1]
        R2 = basis(nb, u)
        target = self.cam.target.copy()
        if anchor is not None:
            a = np.asarray(anchor, float)
            target = a + ((target - a) @ nb) * nb             # bring the anchor to the middle of the view
        state = (target, R2, self.cam.scale)
        if animate:
            self.animate_to(state)
        else:
            self.cam.set_state(state)
            self.update()

    def fit(self, animate=True):
        lo, hi = self.model_bounds()
        target, scale = self.cam.fit_target(lo, hi)
        if animate:
            self.animate_to((target, self.cam.R.copy(), scale))
        else:
            self.cam.target, self.cam.scale = target, scale
            self.update()

    def fit_bounds(self, lo, hi, animate=True):
        """Frame the box lo..hi, keeping the view direction."""
        target, scale = self.cam.fit_target(lo, hi)
        if animate:
            self.animate_to((target, self.cam.R.copy(), scale))
        else:
            self.cam.target, self.cam.scale = target, scale
            self.update()

    # ================================================================== GL
    def initializeGL(self):
        GL.glClearColor(1, 1, 1, 1)

    def resizeGL(self, w, h):
        self.cam.w, self.cam.h = max(w, 1), max(h, 1)

    def paintGL(self):
        dpr = self.devicePixelRatioF()
        W, H = int(self.width() * dpr), int(self.height() * dpr)
        self.cam.w, self.cam.h = self.width(), self.height()
        GL.glViewport(0, 0, W, H)
        GL.glClear(GL.GL_COLOR_BUFFER_BIT | GL.GL_DEPTH_BUFFER_BIT)
        self._draw_background()
        self._setup_camera()
        self._draw_scene()
        if self._thumb:
            self._reset_gl()
            return
        self._reset_gl()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        self._draw_overlay(p)
        p.end()

    def _reset_gl(self):
        GL.glDisable(GL.GL_CLIP_PLANE0)
        GL.glBlendFunc(GL.GL_ONE, GL.GL_ONE_MINUS_SRC_ALPHA)
        GL.glDisable(GL.GL_LINE_SMOOTH)
        GL.glDisable(GL.GL_LINE_STIPPLE)
        GL.glDisable(GL.GL_COLOR_MATERIAL)
        GL.glDepthMask(GL.GL_TRUE)
        GL.glLineWidth(1.0)
        GL.glDisable(GL.GL_LIGHTING)
        GL.glDisable(GL.GL_DEPTH_TEST)
        GL.glDisable(GL.GL_BLEND)
        GL.glDisable(GL.GL_POLYGON_OFFSET_FILL)
        GL.glDisableClientState(GL.GL_VERTEX_ARRAY)
        GL.glDisableClientState(GL.GL_NORMAL_ARRAY)
        GL.glDepthRange(0, 1)
        GL.glMatrixMode(GL.GL_PROJECTION)
        GL.glLoadIdentity()
        GL.glMatrixMode(GL.GL_MODELVIEW)
        GL.glLoadIdentity()

    def _draw_background(self):
        GL.glDisable(GL.GL_DEPTH_TEST)
        GL.glDisable(GL.GL_LIGHTING)
        GL.glMatrixMode(GL.GL_PROJECTION)
        GL.glLoadIdentity()
        GL.glMatrixMode(GL.GL_MODELVIEW)
        GL.glLoadIdentity()
        GL.glBegin(GL.GL_QUADS)
        GL.glColor3f(*theme.BG_BOTTOM)
        GL.glVertex2f(-1, -1)
        GL.glVertex2f(1, -1)
        GL.glColor3f(*theme.BG_TOP)
        GL.glVertex2f(1, 1)
        GL.glVertex2f(-1, 1)
        GL.glEnd()

    def _setup_camera(self):
        c = self.cam
        hw, hh = c.w * c.scale / 2, c.h * c.scale / 2
        GL.glMatrixMode(GL.GL_PROJECTION)
        GL.glLoadIdentity()
        GL.glOrtho(-hw, hw, -hh, hh, -c.depth / 2, c.depth / 2)
        GL.glMatrixMode(GL.GL_MODELVIEW)
        GL.glLoadIdentity()
        # lights in eye space
        GL.glEnable(GL.GL_LIGHT0)
        GL.glEnable(GL.GL_LIGHT1)
        GL.glLightfv(GL.GL_LIGHT0, GL.GL_POSITION, (0.35, 0.6, 1.0, 0.0))
        GL.glLightfv(GL.GL_LIGHT0, GL.GL_DIFFUSE, (0.55, 0.55, 0.55, 1))
        GL.glLightfv(GL.GL_LIGHT0, GL.GL_SPECULAR, (0.25, 0.25, 0.25, 1))
        GL.glLightfv(GL.GL_LIGHT1, GL.GL_POSITION, (-0.7, -0.2, 0.6, 0.0))
        GL.glLightfv(GL.GL_LIGHT1, GL.GL_DIFFUSE, (0.30, 0.30, 0.32, 1))
        GL.glLightfv(GL.GL_LIGHT1, GL.GL_SPECULAR, (0, 0, 0, 1))
        GL.glLightModelfv(GL.GL_LIGHT_MODEL_AMBIENT, (0.45, 0.45, 0.47, 1))
        GL.glLightModeli(GL.GL_LIGHT_MODEL_TWO_SIDE, GL.GL_TRUE)
        GL.glLoadMatrixd(c.modelview().T.flatten())

    # ------------------------------------------------------------------ shiny part shading (per-pixel)
    _VERT = """
    #version 120
    varying vec3 N;
    varying vec4 C;
    void main() {
        vec4 ev = gl_ModelViewMatrix * gl_Vertex;
        N = gl_NormalMatrix * gl_Normal;
        C = gl_Color;
        gl_ClipVertex = ev;
        gl_Position = gl_ProjectionMatrix * ev;
    }
    """
    _FRAG = """
    #version 120
    uniform float shine;
    varying vec3 N;
    varying vec4 C;
    void main() {
        vec3 n = normalize(N);
        vec3 v = vec3(0.0, 0.0, 1.0);
        if (dot(n, v) < 0.0) n = -n;                    // always light the side we're looking at
        vec3 L1 = normalize(vec3(0.55, 0.12, 1.0));     // key light, near the viewer, from the right
        vec3 L2 = normalize(vec3(-0.6, 0.8, 0.3));      // soft top light
        float d1 = max(dot(n, L1), 0.0);
        float d2 = max(dot(n, L2), 0.0);
        vec3 base = C.rgb;
        vec3 col = base * (0.50 + 0.52 * d1 + 0.06 * d2);
        float s1 = pow(max(dot(n, normalize(L1 + v)), 0.0), 18.0);
        float s2 = pow(max(dot(n, normalize(L2 + v)), 0.0), 18.0);
        float rim = pow(1.0 - max(dot(n, v), 0.0), 4.0);
        col += shine * (0.36 * s1 + 0.08 * s2) * vec3(0.90, 0.96, 1.0) + shine * 0.05 * rim;
        gl_FragColor = vec4(min(col, vec3(1.0)), C.a);
    }
    """

    def _shader(self):
        """The per-pixel shiny shader (built once). None if this graphics driver can't do it."""
        if self._prog is False:
            return None
        if self._prog is None:
            try:
                from OpenGL.GL import shaders
                self._prog = shaders.compileProgram(shaders.compileShader(self._VERT, GL.GL_VERTEX_SHADER),
                                                    shaders.compileShader(self._FRAG, GL.GL_FRAGMENT_SHADER),
                                                    validate=False)
                self._u_shine = GL.glGetUniformLocation(self._prog, "shine")
            except Exception:
                self._prog = False
                return None
        return self._prog

    def _use_shiny(self, on):
        prog = self._shader() if on and self.shiny else None
        try:
            if prog:
                GL.glUseProgram(prog)
                GL.glUniform1f(self._u_shine, 1.0)
            else:
                GL.glUseProgram(0)
        except Exception:
            self._prog = False

    # ------------------------------------------------------------------ batched scene geometry
    def _build_batch(self, parts_full):
        """Concatenate every part's mesh into single vertex / normal / colour / index arrays (colours,
        including per-face STEP colours, baked in) plus one array of edge line segments."""
        V, N, C, T, E = [], [], [], [], []
        ranges = {}
        nv = nt = 0
        fcols = self.face_colors
        ref = self.reference_ids | self.transparent_ids      # both draw in the translucent pass
        nsolid = nctx = None
        # order: opaque, then Context bodies, then Shift+T bodies (a body in both counts as Context)
        shift_t = [x for x in self.parts if x[0] in ref and x[0] not in self.reference_ids]
        for pid, m, color in ([x for x in self.parts if x[0] not in ref]
                              + [x for x in self.parts if x[0] in self.reference_ids] + shift_t):
            if len(m.verts) == 0:
                continue
            if nsolid is None and pid in ref:
                nsolid = nt          # translucent bodies come last in the batch so they draw in a translucent pass
            if nctx is None and pid in ref and pid not in self.reference_ids:
                nctx = nt            # the Shift+T range starts here
            col = np.empty((len(m.verts), 3), np.float32)
            col[:] = color[:3]
            fc = fcols.get(pid)
            if fc:
                for fi, c in fc.items():
                    if fi < len(m.face_ranges):
                        a, b = m.face_ranges[fi]
                        if b > a:
                            col[m.tris[a:b].ravel()] = c[:3]
            V.append(m.verts)
            N.append(m.normals)
            C.append(col)
            T.append(m.tris.astype(np.uint32) + nv)
            ranges[pid] = (nt, m, color)
            nv += len(m.verts)
            nt += len(m.tris)
            for poly in m.edge_polys:
                poly = np.asarray(poly, np.float32)
                if len(poly) >= 2:
                    seg = np.empty((2 * (len(poly) - 1), 3), np.float32)
                    seg[0::2] = poly[:-1]
                    seg[1::2] = poly[1:]
                    E.append(seg)
        cat = lambda a, shape: np.ascontiguousarray(np.vstack(a), np.float32) if a else np.zeros(shape, np.float32)
        self._batch = {"V": cat(V, (0, 3)), "N": cat(N, (0, 3)), "C": cat(C, (0, 3)),
                       "T": np.ascontiguousarray(np.vstack(T), np.uint32) if T else np.zeros((0, 3), np.uint32),
                       "E": cat(E, (0, 3)), "ranges": ranges, "ntri": nt,
                       "nsolid": nt if nsolid is None else nsolid,
                       "nctx": nt if nctx is None else nctx, "nedge": sum(len(e) for e in E)}
        self._batch_version += 1

    def _upload_batch(self):
        """Put the batch in GPU buffers (once per scene change). Falls back to plain arrays if buffers fail."""
        if self._gpu_version == self._batch_version:
            return
        self._gpu_version = self._batch_version
        if self._vbos:
            try:
                GL.glDeleteBuffers(len(self._vbos), list(self._vbos.values()))
            except Exception:
                pass
            self._vbos = {}
        if not self._use_vbo or self._batch is None:
            return
        try:
            b = self._batch
            for key, target in (("V", GL.GL_ARRAY_BUFFER), ("N", GL.GL_ARRAY_BUFFER), ("C", GL.GL_ARRAY_BUFFER),
                                ("E", GL.GL_ARRAY_BUFFER), ("T", GL.GL_ELEMENT_ARRAY_BUFFER)):
                buf = int(GL.glGenBuffers(1))
                GL.glBindBuffer(target, buf)
                GL.glBufferData(target, b[key].nbytes, b[key] if b[key].size else None, GL.GL_STATIC_DRAW)
                self._vbos[key] = buf
            GL.glBindBuffer(GL.GL_ARRAY_BUFFER, 0)
            GL.glBindBuffer(GL.GL_ELEMENT_ARRAY_BUFFER, 0)
        except Exception:
            self._use_vbo = False
            self._vbos = {}

    def _bind_batch(self, colors=True):
        self._upload_batch()
        b = self._batch
        GL.glEnableClientState(GL.GL_VERTEX_ARRAY)
        GL.glEnableClientState(GL.GL_NORMAL_ARRAY)
        if colors:
            GL.glEnableClientState(GL.GL_COLOR_ARRAY)
        if self._vbos:
            GL.glBindBuffer(GL.GL_ARRAY_BUFFER, self._vbos["V"])
            GL.glVertexPointer(3, GL.GL_FLOAT, 0, None)
            GL.glBindBuffer(GL.GL_ARRAY_BUFFER, self._vbos["N"])
            GL.glNormalPointer(GL.GL_FLOAT, 0, None)
            if colors:
                GL.glBindBuffer(GL.GL_ARRAY_BUFFER, self._vbos["C"])
                GL.glColorPointer(3, GL.GL_FLOAT, 0, None)
            GL.glBindBuffer(GL.GL_ARRAY_BUFFER, 0)
            GL.glBindBuffer(GL.GL_ELEMENT_ARRAY_BUFFER, self._vbos["T"])
        else:
            GL.glVertexPointer(3, GL.GL_FLOAT, 0, b["V"])
            GL.glNormalPointer(GL.GL_FLOAT, 0, b["N"])
            if colors:
                GL.glColorPointer(3, GL.GL_FLOAT, 0, b["C"])

    def _idx_ptr(self, tri_start):
        """Index-data pointer for drawing from triangle `tri_start` (an offset into the GPU buffer, or a
        slice of the array when buffers aren't available)."""
        if self._vbos:
            import ctypes
            return ctypes.c_void_p(int(tri_start) * 12)
        return self._batch["T"][tri_start:]

    def _unbind_batch(self):
        if self._vbos:
            GL.glBindBuffer(GL.GL_ELEMENT_ARRAY_BUFFER, 0)
        GL.glDisableClientState(GL.GL_COLOR_ARRAY)
        GL.glDisableClientState(GL.GL_NORMAL_ARRAY)
        GL.glDisableClientState(GL.GL_VERTEX_ARRAY)

    def _draw_edge_batch(self):
        self._upload_batch()
        b = self._batch
        GL.glEnableClientState(GL.GL_VERTEX_ARRAY)
        if self._vbos:
            GL.glBindBuffer(GL.GL_ARRAY_BUFFER, self._vbos["E"])
            GL.glVertexPointer(3, GL.GL_FLOAT, 0, None)
            GL.glDrawArrays(GL.GL_LINES, 0, b["nedge"])
            GL.glBindBuffer(GL.GL_ARRAY_BUFFER, 0)
        else:
            GL.glVertexPointer(3, GL.GL_FLOAT, 0, b["E"])
            GL.glDrawArrays(GL.GL_LINES, 0, b["nedge"])
        GL.glDisableClientState(GL.GL_VERTEX_ARRAY)

    def _draw_mesh(self, m, tris=None):
        if len(m.verts) == 0:
            return
        T = m.tris if tris is None else tris
        if len(T) == 0:
            return
        GL.glEnableClientState(GL.GL_VERTEX_ARRAY)
        GL.glEnableClientState(GL.GL_NORMAL_ARRAY)
        GL.glVertexPointer(3, GL.GL_FLOAT, 0, m.verts)
        GL.glNormalPointer(GL.GL_FLOAT, 0, m.normals)
        GL.glDrawElements(GL.GL_TRIANGLES, T.size, GL.GL_UNSIGNED_INT, np.ascontiguousarray(T))
        GL.glDisableClientState(GL.GL_NORMAL_ARRAY)
        GL.glDisableClientState(GL.GL_VERTEX_ARRAY)

    def _draw_polyline(self, pts, closed=False):
        if len(pts) < 2:
            return
        GL.glBegin(GL.GL_LINE_LOOP if closed else GL.GL_LINE_STRIP)
        for p in pts:
            GL.glVertex3f(*map(float, p))
        GL.glEnd()

    def _hover_outline(self):
        """Polylines outlining the hovered face or part, or None if it has no drawable edges (a sphere, say),
        in which case it is filled as before."""
        pk = self.hover
        if pk is None or pk.kind not in ("face", "part"):
            return None
        m = next((m for pid, m, _ in self.parts if pid == pk.key[0]), None)
        if m is None:
            return None
        if pk.kind == "face":
            fe = getattr(m, "face_edges", None) or []
            if pk.key[1] >= len(fe):
                return None
            idx = fe[pk.key[1]]
        else:
            idx = range(len(m.edge_polys))
        polys = [m.edge_polys[i] for i in idx if i < len(m.edge_polys) and len(m.edge_polys[i]) >= 2]
        return polys or None

    def _sel_color(self, pick):
        if pick in self.selection:
            return theme.SELECT
        if pick == self.hover:
            return theme.HOVER
        return None

    def _depth(self, pick):
        """Switch the depth test off while drawing the hovered pick if the Select other list is open, so the
        highlight shows through what covers it. Call _depth(None) afterwards to switch it back on."""
        through = pick is not None and self.hover_through and pick == self.hover and pick not in self.selection
        (GL.glDisable if through else GL.glEnable)(GL.GL_DEPTH_TEST)

    SEE_THROUGH_FACE_ALPHA = 0.35
    REFERENCE_FACE_ALPHA = 0.3       # Shift+T bodies (the name predates the Context alpha)
    context_alpha = 0.3              # Context bodies: blend state only, so changing it needs update(), not a rebuild
    SEE_THROUGH_EDGE_ALPHA = 0.45

    def sketch_view_policy(self):
        """How _draw_scene draws solids: (face_alpha, face_depth_write, edge_alpha, sketch_on_top).
        The active sketch is always on top; solids go translucent only when see-through is on."""
        sketching = bool(self.sketcher)
        if sketching and self.sketch_see_through:
            return (self.SEE_THROUGH_FACE_ALPHA, False, self.SEE_THROUGH_EDGE_ALPHA, True)
        return (1.0, True, 1.0, sketching)

    def _fill_solid_depth(self, face_depth):
        """See-through faces write no depth, so every edge behind them would draw too (#22). Write the opaque
        solids' depth, colour off, so the edge batch shows only the edges facing the eye. True if it drew."""
        b = self._batch
        if face_depth or b is None or not b["nsolid"] or not b["nedge"]:
            return False
        GL.glColorMask(GL.GL_FALSE, GL.GL_FALSE, GL.GL_FALSE, GL.GL_FALSE)
        GL.glEnable(GL.GL_POLYGON_OFFSET_FILL)
        GL.glPolygonOffset(1.0, 1.0)              # as the face pass, so edges on the near face still win
        self._bind_batch(colors=False)
        GL.glDrawElements(GL.GL_TRIANGLES, b["nsolid"] * 3, GL.GL_UNSIGNED_INT, self._idx_ptr(0))
        self._unbind_batch()
        GL.glDisable(GL.GL_POLYGON_OFFSET_FILL)
        GL.glColorMask(GL.GL_TRUE, GL.GL_TRUE, GL.GL_TRUE, GL.GL_TRUE)
        return True

    def _draw_scene(self):
        face_alpha, face_depth, edge_alpha, sketch_on_top = self.sketch_view_policy()
        GL.glEnable(GL.GL_DEPTH_TEST)
        GL.glDepthFunc(GL.GL_LEQUAL)
        GL.glEnable(GL.GL_MULTISAMPLE)
        GL.glEnable(GL.GL_LINE_SMOOTH)
        GL.glHint(GL.GL_LINE_SMOOTH_HINT, GL.GL_NICEST)
        GL.glEnable(GL.GL_BLEND)
        # keep destination alpha at 1 so the widget compositor doesn't see a translucent framebuffer
        GL.glBlendFuncSeparate(GL.GL_SRC_ALPHA, GL.GL_ONE_MINUS_SRC_ALPHA, GL.GL_ONE, GL.GL_ONE_MINUS_SRC_ALPHA)

        # ---- section view: clip away the material in front of the plane
        if self.section is not None:
            n = np.asarray(self.section.normal, float)
            o = np.asarray(self.section.origin, float)
            GL.glClipPlane(GL.GL_CLIP_PLANE0, (-n[0], -n[1], -n[2], float(n @ o)))
            GL.glEnable(GL.GL_CLIP_PLANE0)

        # ---- solid parts: the whole scene is one batch on the graphics card (fast even with hundreds of parts)
        GL.glEnable(GL.GL_LIGHTING)
        GL.glEnable(GL.GL_COLOR_MATERIAL)
        GL.glColorMaterial(GL.GL_FRONT_AND_BACK, GL.GL_AMBIENT_AND_DIFFUSE)
        GL.glMaterialfv(GL.GL_FRONT_AND_BACK, GL.GL_SPECULAR, (0.35, 0.35, 0.35, 1))
        GL.glMaterialf(GL.GL_FRONT_AND_BACK, GL.GL_SHININESS, 40)
        GL.glEnable(GL.GL_POLYGON_OFFSET_FILL)
        GL.glPolygonOffset(1.0, 1.0)
        b = self._batch
        if face_alpha < 1.0:
            # constant-alpha blend works with the shader and the colour array alike
            GL.glBlendColor(0.0, 0.0, 0.0, face_alpha)
            GL.glBlendFuncSeparate(GL.GL_CONSTANT_ALPHA, GL.GL_ONE_MINUS_CONSTANT_ALPHA,
                                   GL.GL_ONE, GL.GL_ONE_MINUS_SRC_ALPHA)
        if not face_depth:
            GL.glDepthMask(GL.GL_FALSE)
        if b is not None and b["ntri"]:
            self._use_shiny(True)
            self._bind_batch(colors=True)
            GL.glDrawElements(GL.GL_TRIANGLES, b["nsolid"] * 3, GL.GL_UNSIGNED_INT, self._idx_ptr(0))
            if b["nsolid"] < b["ntri"]:        # Context, then Shift+T bodies: translucent, no depth write
                for t0, t1, alpha in ((b["nsolid"], b["nctx"], self.context_alpha),
                                      (b["nctx"], b["ntri"], self.REFERENCE_FACE_ALPHA)):
                    if t1 <= t0 or alpha <= 0.0:      # alpha 0: skip the faces, the edges still draw
                        continue
                    GL.glBlendColor(0.0, 0.0, 0.0, alpha)
                    GL.glBlendFuncSeparate(GL.GL_CONSTANT_ALPHA, GL.GL_ONE_MINUS_CONSTANT_ALPHA,
                                           GL.GL_ONE, GL.GL_ONE_MINUS_SRC_ALPHA)
                    GL.glDepthMask(GL.GL_FALSE)
                    GL.glDrawElements(GL.GL_TRIANGLES, (t1 - t0) * 3, GL.GL_UNSIGNED_INT, self._idx_ptr(t0))
                if face_depth:
                    GL.glDepthMask(GL.GL_TRUE)
                if face_alpha < 1.0:
                    GL.glBlendColor(0.0, 0.0, 0.0, face_alpha)
                else:
                    GL.glBlendFuncSeparate(GL.GL_SRC_ALPHA, GL.GL_ONE_MINUS_SRC_ALPHA, GL.GL_ONE,
                                           GL.GL_ONE_MINUS_SRC_ALPHA)
            GL.glDisableClientState(GL.GL_COLOR_ARRAY)
            # selected / hovered parts and faces drawn again on top in their highlight colour
            GL.glPolygonOffset(0.5, 0.5)
            picks = list(self.selection) + ([self.hover] if self.hover is not None else [])
            outline = self._hover_outline()
            for pk in picks:
                if pk.kind not in ("part", "face"):
                    continue
                if outline is not None and pk == self.hover and pk not in self.selection:
                    continue            # hovered (not selected): drawn as an outline below, not filled
                rng = b["ranges"].get(pk.key[0])
                if rng is None:
                    continue
                base, m, color = rng
                if pk.kind == "part":
                    a_, b_ = 0, len(m.tris)
                    col = theme.SELECT if pk in self.selection else \
                        tuple(0.6 * x + 0.4 * y for x, y in zip(color, theme.HOVER))
                else:
                    if pk.key[1] >= len(m.face_ranges):
                        continue
                    a_, b_ = m.face_ranges[pk.key[1]]
                    col = self._sel_color(pk)
                if b_ > a_ and col:
                    self._depth(pk)
                    GL.glColor4f(*col, 1.0)
                    GL.glDrawElements(GL.GL_TRIANGLES, (b_ - a_) * 3, GL.GL_UNSIGNED_INT, self._idx_ptr(base + a_))
                    self._depth(None)
            self._unbind_batch()
            self._use_shiny(False)
        GL.glDisable(GL.GL_POLYGON_OFFSET_FILL)
        GL.glDisable(GL.GL_LIGHTING)
        if not face_depth:
            GL.glDepthMask(GL.GL_TRUE)
        if face_alpha < 1.0:
            GL.glBlendFuncSeparate(GL.GL_SRC_ALPHA, GL.GL_ONE_MINUS_SRC_ALPHA, GL.GL_ONE, GL.GL_ONE_MINUS_SRC_ALPHA)

        self._draw_canvases()

        # ---- edges (one draw call), then highlighted ones
        occlude = self._fill_solid_depth(face_depth)
        GL.glLineWidth(1.4)
        GL.glColor4f(*theme.EDGE, edge_alpha)
        if b is not None and b["nedge"]:
            self._draw_edge_batch()
        if occlude:
            GL.glClear(GL.GL_DEPTH_BUFFER_BIT)      # back to see-through: nothing after this is hidden by solids
        hl = [pk for pk in list(self.selection) + ([self.hover] if self.hover is not None else []) if pk.kind == "edge"]
        if hl:
            meshes = {pid: m for pid, m, _ in self.parts}
            for pk in hl:
                m = meshes.get(pk.key[0])
                col = self._sel_color(pk)
                if m is None or not col or pk.key[1] >= len(m.edge_polys):
                    continue
                GL.glLineWidth(4.0)
                GL.glColor3f(*col)
                GL.glDepthRange(0, 0.99999)
                self._depth(pk)
                self._draw_polyline(m.edge_polys[pk.key[1]])
                self._depth(None)
                GL.glDepthRange(0, 1)
        GL.glLineWidth(1.4)

        # ---- the face or part under the mouse: an outline of its edges (Onshape-style), so it can't be mistaken
        # for a selected face, which is filled
        outline = self._hover_outline()
        if outline:
            GL.glLineWidth(4.0)
            GL.glColor3f(*theme.HOVER)
            GL.glDepthRange(0, 0.99998)
            for poly in outline:
                self._draw_polyline(poly)
            GL.glDepthRange(0, 1)
            GL.glLineWidth(1.4)

        # ---- hovered / selected vertices as dots
        hv = [pk for pk in list(self.selection) + ([self.hover] if self.hover is not None else [])
              if pk.kind == "vertex"]
        if hv:
            meshes = {pid: m for pid, m, _ in self.parts}
            GL.glPointSize(9.0)
            GL.glDepthRange(0, 0.99999)
            GL.glBegin(GL.GL_POINTS)
            for pk in hv:
                m = meshes.get(pk.key[0])
                col = self._sel_color(pk)
                if m is None or not col or pk.key[1] >= len(m.vertices):
                    continue
                GL.glColor3f(*col)
                GL.glVertex3f(*[float(c) for c in m.vertices[pk.key[1]]])
            GL.glEnd()
            GL.glDepthRange(0, 1)

        # ---- the feature picked in the feature list: its faces tinted, their edges and sketch curves outlined
        fh = self.feature_hl
        if fh:
            col = theme.HOVER
            b = self._batch
            if fh.get("faces") and b is not None and b["ntri"]:
                GL.glEnable(GL.GL_POLYGON_OFFSET_FILL)
                GL.glPolygonOffset(0.3, 0.3)
                GL.glDepthMask(GL.GL_FALSE)
                self._bind_batch(colors=False)
                GL.glDisableClientState(GL.GL_NORMAL_ARRAY)
                GL.glColor4f(*col, 0.35)
                for pid, fis in fh["faces"].items():
                    rng = b["ranges"].get(pid)
                    if rng is None:
                        continue
                    base, m, _c = rng
                    for fi in fis:
                        if fi < len(m.face_ranges):
                            a_, b_ = m.face_ranges[fi]
                            if b_ > a_:
                                GL.glDrawElements(GL.GL_TRIANGLES, (b_ - a_) * 3, GL.GL_UNSIGNED_INT,
                                                  self._idx_ptr(base + a_))
                self._unbind_batch()
                GL.glDepthMask(GL.GL_TRUE)
                GL.glDisable(GL.GL_POLYGON_OFFSET_FILL)
            meshes = {pid: m for pid, m, _ in self.parts}
            GL.glLineWidth(3.0)
            GL.glColor3f(*col)
            GL.glDepthRange(0, 0.99999)
            for pid, eis in (fh.get("edges") or {}).items():
                m = meshes.get(pid)
                if m is None:
                    continue
                for ei in eis:
                    if ei < len(m.edge_polys):
                        self._draw_polyline(m.edge_polys[ei])
            GL.glDepthRange(0, 1)
            if fh.get("polys"):
                GL.glDisable(GL.GL_DEPTH_TEST)
                GL.glLineWidth(2.6)
                for poly in fh["polys"]:
                    self._draw_polyline(poly)
                GL.glEnable(GL.GL_DEPTH_TEST)
            GL.glLineWidth(1.4)

        # ---- section caps (solid faces where the plane cuts)
        if self.section is not None:
            GL.glDisable(GL.GL_CLIP_PLANE0)
            caps = self._section_cap_meshes()
            GL.glEnable(GL.GL_LIGHTING)
            GL.glEnable(GL.GL_POLYGON_OFFSET_FILL)
            GL.glPolygonOffset(-1.0, -1.0)
            for pid, meshes in caps.items():
                base = next((c for p_, _m, c in self.parts if p_ == pid), (0.7, 0.7, 0.7))
                col = tuple(0.55 * x + 0.45 * y for x, y in zip(base, (0.95, 0.55, 0.20)))
                GL.glColor4f(*col, 1.0)
                for m in meshes:
                    self._draw_mesh(m)
            GL.glDisable(GL.GL_POLYGON_OFFSET_FILL)
            GL.glDisable(GL.GL_LIGHTING)
            GL.glLineWidth(1.6)
            GL.glColor3f(*theme.EDGE)
            for meshes in caps.values():
                for m in meshes:
                    for poly in m.edge_polys:
                        self._draw_polyline(poly)
            GL.glLineWidth(1.4)

        # ---- sketches (not being edited)
        GL.glDepthRange(0, 0.9995)
        for fid, sr, meshes in self.sketches:
            if self.sketcher and self.sketcher.fid == fid:
                continue
            sk = sr.sketch
            helpers = sk.helper_ids()
            for eid, e in sk.entities.items():
                if eid in helpers:
                    continue
                pk = Pick("sketch_line", (fid, eid))
                col = self._sel_color(pk) or (theme.SKETCH_CONSTRUCTION if e.get("construction") else theme.SKETCH_REMOTE)
                if e.get("construction"):
                    GL.glEnable(GL.GL_LINE_STIPPLE)
                    GL.glLineStipple(2, 0x0F0F)
                GL.glLineWidth(3.5 if col in (theme.SELECT, theme.HOVER) else 1.6)
                GL.glColor3f(*col)
                if e["type"] == "point":
                    pts = sk.polyline(eid)
                    GL.glPointSize(6)
                    GL.glBegin(GL.GL_POINTS)
                    GL.glVertex3f(*sr.plane.to_world(*pts[0]))
                    GL.glEnd()
                else:
                    self._depth(pk)
                    for pts in sk.polylines(eid):
                        self._draw_polyline([sr.plane.to_world(u, v) for u, v in pts])
                    self._depth(None)
                GL.glDisable(GL.GL_LINE_STIPPLE)
        GL.glDepthRange(0, 1)

        # ---- dialog selections (drawn on top of the preview)
        if self.overlays:
            GL.glDepthRange(0, 0.998)
            for key, (kind, g) in self.overlays:
                hov = self.hover is not None and self.hover.kind == "overlay" and self.hover.key == key
                col = theme.HOVER if hov else theme.SELECT
                if kind == "mesh":
                    GL.glEnable(GL.GL_POLYGON_OFFSET_FILL)
                    GL.glPolygonOffset(-1.0, -1.0)
                    GL.glColor4f(*col, 0.85)
                    self._draw_mesh(g)
                    GL.glDisable(GL.GL_POLYGON_OFFSET_FILL)
                    GL.glLineWidth(2.0)
                    GL.glColor3f(*col)
                    for poly in g.edge_polys:
                        self._draw_polyline(poly)
                else:
                    GL.glLineWidth(4.0)
                    GL.glColor3f(*col)
                    self._draw_polyline(g)
            GL.glDepthRange(0, 1)
            GL.glLineWidth(1.4)

        # ---- translucent things last
        GL.glDepthMask(GL.GL_FALSE)
        for fid, sr, meshes in self.sketches:
            if self.sketcher and self.sketcher.fid == fid and not self.sketcher.show_regions:
                continue
            for ri, m in enumerate(meshes):
                pk = Pick("region", (fid, ri))
                col = self._sel_color(pk)
                if col:
                    GL.glColor4f(*col, 0.75)
                else:
                    GL.glColor4f(*theme.REGION, 0.42 if (self.sketcher and self.sketcher.fid == fid) else 0.32)
                GL.glDepthRange(0, 0.9993)
                self._depth(pk)
                self._draw_mesh(m)
                self._depth(None)
                GL.glDepthRange(0, 1)
        if self.preview_tool is not None:
            GL.glColor4f(0.9, 0.25, 0.2, 0.25)
            self._draw_mesh(self.preview_tool)
        if self._axes_live() or (self.show_planes and self.sketcher is None):
            for key, pl, label, half in (self.planes if self.sketcher is None else ()):
                pk = Pick("plane", key)
                col = self._sel_color(pk)
                corners = [pl.to_world(u, v) for u, v in ((-half, -half), (half, -half), (half, half), (-half, half))]
                GL.glColor4f(*(col or theme.PLANE), 0.45 if col else 0.14)
                self._depth(pk)
                GL.glBegin(GL.GL_QUADS)
                for c in corners:
                    GL.glVertex3f(*c)
                GL.glEnd()
                GL.glColor4f(*(col or (0.35, 0.55, 0.85)), 0.9)
                GL.glLineWidth(2.5 if col else 1.0)
                self._draw_polyline(corners, closed=True)
                self._depth(None)
            for key, o, d, span, label in self.axes:
                pk = Pick("axis", key[1:])
                col = self._sel_color(pk) or tuple(0.8 * c for c in theme.PLANE)
                GL.glEnable(GL.GL_LINE_STIPPLE)
                GL.glLineStipple(2, 0x1C47)             # dash-dot
                GL.glLineWidth(3.5 if self._sel_color(pk) else 2.2)
                GL.glColor3f(*col)
                self._depth(pk)
                self._draw_polyline(list(self.axis_ends(o, d, span)))
                self._depth(None)
                GL.glDisable(GL.GL_LINE_STIPPLE)
        GL.glDepthMask(GL.GL_TRUE)

        # ---- measured distance
        if self.measure_line is not None and self.sketcher is None:
            a, b = (np.asarray(x, float) for x in self.measure_line)
            GL.glDisable(GL.GL_DEPTH_TEST)
            GL.glEnable(GL.GL_LINE_STIPPLE)
            GL.glLineStipple(2, 0x00FF)
            GL.glLineWidth(2.2)
            GL.glColor3f(0.93, 0.45, 0.10)
            GL.glBegin(GL.GL_LINES)
            GL.glVertex3f(*a)
            GL.glVertex3f(*b)
            GL.glEnd()
            GL.glDisable(GL.GL_LINE_STIPPLE)
            GL.glPointSize(8)
            GL.glBegin(GL.GL_POINTS)
            GL.glVertex3f(*a)
            GL.glVertex3f(*b)
            GL.glEnd()
            GL.glEnable(GL.GL_DEPTH_TEST)

        # ---- highlight meshes (e.g. interference) and mate connectors, on top
        if self.ghosts:
            GL.glDisable(GL.GL_DEPTH_TEST)
            GL.glDepthMask(GL.GL_FALSE)
            for m, rgba in self.ghosts:
                GL.glColor4f(*rgba)
                self._draw_mesh(m)
                GL.glLineWidth(2.0)
                GL.glColor4f(rgba[0] * 0.7, rgba[1] * 0.7, rgba[2] * 0.7, 1.0)
                for poly in m.edge_polys:
                    self._draw_polyline(poly)
            GL.glDepthMask(GL.GL_TRUE)
            GL.glEnable(GL.GL_DEPTH_TEST)
        if self.triads:
            GL.glDisable(GL.GL_DEPTH_TEST)
            for tr in self.triads:
                L_ = self.cam.scale * tr.get("size_px", 34)
                o = np.asarray(tr["o"], float)
                GL.glLineWidth(tr.get("width", 2.6))
                for key, col in (("x", (0.85, 0.2, 0.2)), ("y", (0.2, 0.65, 0.25)), ("z", (0.2, 0.4, 0.95))):
                    if tr.get("color"):
                        col = tuple(0.5 * a + 0.5 * b for a, b in zip(col, tr["color"]))
                    GL.glColor3f(*col)
                    GL.glBegin(GL.GL_LINES)
                    GL.glVertex3f(*o)
                    GL.glVertex3f(*(o + np.asarray(tr[key], float) * L_ * (1.25 if key == "z" else 0.8)))
                    GL.glEnd()
                GL.glPointSize(9)
                GL.glColor3f(*(tr.get("color") or (0.98, 0.62, 0.15)))
                GL.glBegin(GL.GL_POINTS)
                GL.glVertex3f(*o)
                GL.glEnd()
            GL.glEnable(GL.GL_DEPTH_TEST)

        # ---- origin triad
        if self._thumb:
            return
        GL.glDisable(GL.GL_DEPTH_TEST)
        L = self.cam.scale * 28
        GL.glLineWidth(2)
        for d, col in (((1, 0, 0), (0.85, 0.2, 0.2)), ((0, 1, 0), (0.2, 0.65, 0.25)), ((0, 0, 1), (0.2, 0.4, 0.9))):
            GL.glColor3f(*col)
            GL.glBegin(GL.GL_LINES)
            GL.glVertex3f(0, 0, 0)
            GL.glVertex3f(*(np.array(d) * L))
            GL.glEnd()
        GL.glPointSize(5)
        GL.glColor3f(0.25, 0.27, 0.3)
        GL.glBegin(GL.GL_POINTS)
        GL.glVertex3f(0, 0, 0)
        GL.glEnd()

        # ---- active sketch
        if self.sketcher:
            # never occluded by solids: depth test off and no depth writes, state restored afterwards
            GL.glDisable(GL.GL_DEPTH_TEST)
            GL.glDepthMask(GL.GL_FALSE)
            try:
                self.sketcher.draw_gl(self)
            finally:
                GL.glDepthMask(GL.GL_TRUE)
                GL.glEnable(GL.GL_DEPTH_TEST)
        GL.glLineWidth(1)

    # ------------------------------------------------------------------ view cube (see viewcube.py)
    def _cube_pick(self, x, y):
        return self.cube.pick(self.cam, self.width(), x, y)

    def _cube_click(self, key):
        if not key:
            return
        if key == "menu":
            from PySide6.QtWidgets import QMenu
            m = QMenu(self)
            for name in ("Isometric", "Front", "Back", "Left", "Right", "Top", "Bottom"):
                m.addAction(name, lambda n=name: self.set_standard_view(n))
            m.addSeparator()
            m.addAction("Zoom to fit", lambda: self.fit())
            r = self.cube.menu_rect(self.width())
            m.exec(self.mapToGlobal(QPoint(int(r.left()), int(r.bottom()) + 2)))
            return
        tv = self.cube.target_view(self.cam, key)
        if tv is not None:
            # turn about the origin / model centre (per the Rotate-around setting), not the middle of the screen
            pivot = np.zeros(3) if self.orbit_mode == "origin" else self.orbit_pivot(-1e6, -1e6)
            self.rotate_view_about(tv[0], tv[1], pivot)

    # ================================================================== overlay
    def _draw_overlay(self, p: QPainter):
        f = QFont()
        f.setPixelSize(11)
        p.setFont(f)
        # rotation centre while orbiting
        if self._orbiting and self._pivot is not None:
            sp = self.cam.to_screen(np.asarray(self._pivot, float))
            c = QPointF(float(sp[0]), float(sp[1]))
            p.setPen(QPen(QColor(255, 255, 255, 220), 4))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(c, 7, 7)
            p.setPen(QPen(QColor(31, 111, 209), 2))
            p.drawEllipse(c, 7, 7)
            p.setBrush(QColor(31, 111, 209))
            p.drawEllipse(c, 2.2, 2.2)
        # plane labels
        if self.show_planes and self.sketcher is None:
            for key, pl, label, half in self.planes:
                if not label:
                    continue
                corner = pl.to_world(-half, half)
                s = self.cam.to_screen(corner)
                col = QColor(theme.PLANE_LABEL)
                hidden_cache = self.__dict__.setdefault("_label_hidden", {})
                moving = self._orbiting or self._anim is not None
                if moving and label in hidden_cache:
                    behind = hidden_cache[label]             # the view is moving: skip the ray test this frame
                else:
                    hit = self.surface_point(s[0] + 4, s[1] + 10) if self.parts else None
                    behind = hit is not None and self.cam.to_view(hit)[2] > self.cam.to_view(corner)[2] + 1e-6
                    hidden_cache[label] = behind
                if behind:
                    col.setAlpha(55)            # the label is behind a part: just a hint of it
                p.setPen(col)
                p.drawText(QPointF(s[0] + 4, s[1] + 14), label)
        if self.show_planes and self.sketcher is None:
            for key, o, d, span, label in self.axes:
                if label:
                    s = self.cam.to_screen(self.axis_ends(o, d, span)[1])
                    p.setPen(QColor(theme.PLANE_LABEL))
                    p.drawText(QPointF(s[0] + 4, s[1] + 14), label)
        # view cube
        self.cube.hover = getattr(self, "_cube_hover", None)
        self.cube.draw(p, self.cam, self.width())
        f.setBold(False)
        p.setFont(f)
        if self.sketcher:
            self.sketcher.draw_overlay(self, p)
        if self._box is not None:
            boxsel.draw_box(p, self._box)
        if self.calibrating is not None:
            self.calibrating.draw(p)
        self._draw_manipulators(p)
        if self.drag_handler is not None and hasattr(self.drag_handler, "draw_overlay") and not self._thumb_on():
            self.drag_handler.draw_overlay(p)
        self._draw_snaps(p)
        self._draw_scale_bar(p)
        if self.status_text:
            f.setPixelSize(12)
            p.setFont(f)
            warn = self.status_text.startswith("⚠")
            if warn:
                f.setBold(True)
                p.setFont(f)
            p.setPen(QColor(theme.ERROR) if warn else QColor(theme.TEXT_MUTED))
            p.drawText(QRectF(12, self.height() - 26, self.width() - 24, 18), Qt.AlignLeft | Qt.AlignVCenter, self.status_text)

    # ------------------------------------------------------------------ section view
    def set_section(self, plane):
        self.section = plane
        self._section_cache_key = None
        self._segs = None
        self.update()

    def _section_cap_meshes(self):
        pl = self.section
        key = (tuple(np.round(pl.origin, 9)), tuple(np.round(pl.normal, 9)),
               tuple((pid, id(self.part_shapes.get(pid))) for pid, _m, _c in self.parts))
        if key != self._section_cache_key:
            out = {}
            for pid, _m, _c in self.parts:
                shape = self.part_shapes.get(pid)
                if shape is None:
                    continue
                fs = K.section_caps(shape, pl)
                if fs:
                    out[pid] = [K.tessellate(f) for f in fs]
            self._section_meshes = out
            self._section_cache_key = key
        return self._section_meshes

    def _kept(self, pts):
        """Boolean mask: which world points survive the section cut."""
        if self.section is None:
            return np.ones(len(pts), bool)
        return (np.asarray(pts) - self.section.origin) @ self.section.normal <= 1e-9

    # ------------------------------------------------------------------ drag arrows
    def _manip_screen(self, m):
        o = np.asarray(m["origin"], float)
        d = np.asarray(m["dir"], float)
        base = self.cam.to_screen(o)[:2]
        tip = self.cam.to_screen(o + d * m["value"])[:2]
        sd = self.cam.to_screen(o + d)[:2] - base
        n = np.linalg.norm(sd)
        sd = sd / n if n > 1e-9 else np.array([0.0, -1.0])
        if m["value"] < 0:
            sd = -sd
        return base, tip, sd

    def _draw_manipulators(self, p: QPainter):
        for i, m in enumerate(self.manipulators):
            base, tip, sd = self._manip_screen(m)
            active = self._manip_hover == i or (self._manip_drag and self._manip_drag["i"] == i)
            col = QColor(theme.HOVER[0] * 255, theme.HOVER[1] * 255, theme.HOVER[2] * 255) if active \
                else QColor(theme.ACCENT)
            p.setPen(QPen(col, 2.5, Qt.DashLine))
            p.drawLine(QPointF(*base), QPointF(*tip))
            # arrow head pointing along the drag direction
            q = np.array([-sd[1], sd[0]])
            head = [tip + sd * 22, tip + q * 9, tip - q * 9]
            p.setPen(QPen(col.darker(130), 1))
            p.setBrush(col)
            p.drawPolygon(QPolygonF([QPointF(*h) for h in head]))
            p.setBrush(Qt.NoBrush)
            if m.get("label"):
                f = QFont()
                f.setPixelSize(12)
                f.setBold(True)
                p.setFont(f)
                txt = m["label"]
                r = QRectF(tip[0] + sd[0] * 30 - 34, tip[1] + sd[1] * 30 - 10, 68, 20)
                p.setPen(QPen(col, 1))
                p.setBrush(QColor(255, 255, 255, 235))
                p.drawRoundedRect(r, 3, 3)
                p.setPen(QColor(theme.TEXT))
                p.drawText(r, Qt.AlignCenter, txt)
                p.setBrush(Qt.NoBrush)

    def _manip_hit(self, x, y):
        for i, m in enumerate(self.manipulators):
            base, tip, sd = self._manip_screen(m)
            centre = tip + sd * 10
            if np.hypot(centre[0] - x, centre[1] - y) < 16:
                return i
        return None

    def _manip_param(self, m, x, y):
        """Distance along the arrow's line closest to the mouse ray."""
        o, d = self.cam.ray(x, y)
        P = np.asarray(m["origin"], float)
        D = np.asarray(m["dir"], float)
        w0 = P - o
        a, b, c = D @ D, D @ d, d @ d
        den = a * c - b * b
        if abs(den) < 1e-9:
            return None
        return (b * (d @ w0) - c * (D @ w0)) / den

    def _draw_scale_bar(self, p: QPainter):
        """A map-style scale bar so sizes on screen are easy to judge."""
        target_px = 120
        raw = target_px * self.cam.scale
        mag = 10 ** np.floor(np.log10(raw))
        length = mag
        for m in (1, 2, 5, 10):
            if m * mag <= raw:
                length = m * mag
        px = length / self.cam.scale
        x0 = 16
        y0 = self.height() - (46 if self.status_text else 22)
        dark = QColor(theme.OVERLAY_TEXT)
        p.setPen(QPen(dark, 2))
        p.drawLine(QPointF(x0, y0), QPointF(x0 + px, y0))
        p.drawLine(QPointF(x0, y0 - 5), QPointF(x0, y0 + 1))
        p.drawLine(QPointF(x0 + px, y0 - 5), QPointF(x0 + px, y0 + 1))
        p.drawLine(QPointF(x0 + px / 2, y0 - 3), QPointF(x0 + px / 2, y0))
        f = QFont()
        f.setPixelSize(11)
        f.setBold(True)
        p.setFont(f)
        label = (f"{length / 1000:g} m" if length >= 1000 else
                 f"{length:g} mm" if length >= 1 else f"{length * 1000:g} µm")
        p.drawText(QPointF(x0 + px + 8, y0 + 4), label)

    # ================================================================== picking
    DEFAULT_KINDS = ("face", "edge", "region", "plane", "axis", "sketch_line")

    def _allowed(self, kind):
        if self.select_filter is not None:          # a feature dialog asked for specific kinds
            return kind in self.select_filter
        if self.user_filter is not None:            # the selection-type dropdown
            return kind in self.user_filter
        return kind in self.DEFAULT_KINDS

    # Select through context (I6.4): the Context bodies a click passes through. A Context body is marked by the 7th
    # element of the parts tuples given to set_parts, which fills reference_ids; I6.1 must keep that set filled.
    select_through = True           # the window's select_through_context setting

    @property
    def pick_through_ids(self):
        """Parts that pick() and box select look through when the option is on (Shift+T bodies are not among them)."""
        return self.reference_ids if self.select_through else frozenset()

    def _ray_parts(self, o, d, margin=0.0, skip=None):
        """Parts whose bounding box the pick ray passes through (or within `margin` of) — so picking only
        tests the triangles of parts actually under the cursor. Parts in `skip` are left out."""
        # all parts' boxes as two arrays (rebuilt when the scene changes): one vectorised slab test
        key = (id(self.parts), len(self.parts), id(self._part_boxes))
        bx = getattr(self, "_box_arrays", None)
        if bx is None or bx[0] != key:
            items = [(pid, m) for pid, m, _ in self.parts if pid in self._part_boxes]
            LO = np.array([self._part_boxes[pid][0] for pid, _m in items], float).reshape(-1, 3)
            HI = np.array([self._part_boxes[pid][1] for pid, _m in items], float).reshape(-1, 3)
            bx = self._box_arrays = (key, items, LO, HI)
        _k, items, LO, HI = bx
        if not items:
            return []
        with np.errstate(divide="ignore", invalid="ignore"):
            inv = 1.0 / d
            t1, t2 = (LO - margin - o) * inv, (HI + margin - o) * inv
            t1 = np.where(np.isnan(t1), -np.inf, t1)
            t2 = np.where(np.isnan(t2), np.inf, t2)
            tmin = np.max(np.minimum(t1, t2), axis=1)
            tmax = np.min(np.maximum(t1, t2), axis=1)
        hit = tmax >= np.maximum(tmin, 0.0)
        return [items[i] for i in np.nonzero(hit)[0] if not skip or items[i][0] not in skip]

    def _segments_near(self, o, d, skip=None):
        """Edge segments of the parts near the pick ray (except those in `skip`), plus all sketch segments."""
        A, B, owner = [], [], []
        margin = self.cam.scale * 10
        for pid, m in self._ray_parts(o, d, margin, skip):
            segs = self._part_segs.get(pid)
            if segs is None:
                a_, b_, ow = [], [], []
                for ei, poly in enumerate(m.edge_polys):
                    if len(poly) >= 2:
                        a_.append(poly[:-1])
                        b_.append(poly[1:])
                        ow += [("edge", (pid, ei))] * (len(poly) - 1)
                segs = (np.vstack(a_).astype(np.float64), np.vstack(b_).astype(np.float64), ow) if a_ else None
                self._part_segs[pid] = segs
            if segs is not None:
                A.append(segs[0])
                B.append(segs[1])
                owner += segs[2]
        sA, sB, sO = self._segments()
        if len(sO):
            A.append(sA)
            B.append(sB)
            owner += sO
        if not A:
            return np.zeros((0, 3)), np.zeros((0, 3)), []
        return np.vstack(A), np.vstack(B), owner

    def _segments(self):
        """Sketch-curve segments (part edges are handled per part, see _segments_near)."""
        if self._segs is None:
            A, B, owner = [], [], []
            for fid, sr, _ in self.sketches:
                if self.sketcher and self.sketcher.fid == fid:
                    continue
                helpers = sr.sketch.helper_ids()
                for eid, e in sr.sketch.entities.items():
                    if e["type"] == "point" or eid in helpers:
                        continue
                    for poly in sr.sketch.polylines(eid, 32):
                        if len(poly) < 2:
                            continue
                        pts = np.array([sr.plane.to_world(u, v) for u, v in poly], np.float32)
                        A.append(pts[:-1])
                        B.append(pts[1:])
                        owner += [("sketch_line", (fid, eid))] * (len(pts) - 1)
            if A:
                self._segs = (np.vstack(A).astype(np.float64), np.vstack(B).astype(np.float64), owner)
            else:
                self._segs = (np.zeros((0, 3)), np.zeros((0, 3)), [])
        return self._segs

    def pick(self, x, y, kinds=None, _skip=None) -> Pick | None:
        """What a click at (x, y) takes. With Select through context on, a first pass leaves the Context bodies out
        and its part geometry (face, edge, vertex, part) wins; otherwise the full pass decides. `_skip` is that
        pass's own argument: an empty set means the plain, unfiltered pick."""
        if _skip is None:
            through = self.pick_through_ids
            if through:
                hit = self.pick(x, y, kinds, through)
                if hit is not None and hit.kind in ("face", "edge", "vertex", "part"):
                    return hit
            return self.pick(x, y, kinds, frozenset())
        allowed = (lambda k: k in kinds) if kinds is not None else self._allowed
        o, d = self.cam.ray(x, y)
        if allowed("connector") and self.triads:        # a Part Studio dialog asked for mate connectors (Axis tool)
            best_c = (12.0, None)
            for tr in self.triads:
                if tr.get("id") is None:
                    continue
                s = self.cam.to_screen(np.asarray(tr["o"], float))
                dc = float(np.hypot(s[0] - x, s[1] - y))
                if dc < best_c[0]:
                    best_c = (dc, Pick("connector", (tr["id"],)))
            if best_c[1] is not None:
                return best_c[1]
        if self.overlays and kinds is None:
            hit = self._pick_overlay(x, y, o, d)
            if hit is not None:
                return hit
        best_face = (np.inf, None)
        part_ok = allowed("part")
        if allowed("face") or part_ok or allowed("edge") or allowed("vertex"):
            for pid, m in self._ray_parts(o, d, 0.0, _skip):
                t, ti = _ray_tris(o, d, m.verts, m.tris) if self.section is None else \
                    _ray_tris_kept(o, d, m.verts, m.tris, self._kept)
                if t < best_face[0]:
                    best_face = (t, Pick("part", (pid,)) if part_ok and not allowed("face")
                                 else Pick("face", (pid, int(m.tri_face[ti]))))
        face_z = self.cam.view_z_of_t(best_face[0]) if np.isfinite(best_face[0]) else -np.inf
        tol_z = self.cam.scale * 3 + 1e-6

        # vertices: the nearest corner within a few pixels of the cursor, on the visible side of the model
        if allowed("vertex"):
            best_v = (9.0, None)
            for pid, m in self._ray_parts(o, d, self.cam.scale * 10, _skip):
                V = getattr(m, "vertices", None)
                if V is None or len(V) == 0:
                    continue
                S = self.cam.to_screen(np.asarray(V, float))
                dv = np.hypot(S[:, 0] - x, S[:, 1] - y)
                for i in np.argsort(dv)[:3]:
                    if dv[i] >= best_v[0]:
                        break
                    if S[i, 2] >= face_z - tol_z * 4:
                        best_v = (float(dv[i]), Pick("vertex", (pid, int(i))))
                        break
            if best_v[1] is not None:
                return best_v[1]

        # sketch point entities (the Mate connector tool asks for them): the nearest within a few pixels
        if allowed("sketch_point"):
            best_s = (9.0, None)
            for fid, sr, _ in self.sketches:
                if self.sketcher and self.sketcher.fid == fid:
                    continue
                for eid, e in sr.sketch.entities.items():
                    if e["type"] != "point" or e["p"] not in sr.sketch.points:
                        continue
                    s = self.cam.to_screen(np.asarray(sr.plane.to_world(*sr.sketch.points[e["p"]]), float))
                    dv = float(np.hypot(s[0] - x, s[1] - y))
                    if dv < best_s[0]:
                        best_s = (dv, Pick("sketch_point", (fid, eid)))
            if best_s[1] is not None:
                return best_s[1]

        # edges & sketch lines (screen-space proximity)
        want_edge = allowed("edge")
        want_sl = allowed("sketch_line")
        if want_edge or want_sl:
            A, B, owner = self._segments_near(o, d, _skip)
            if len(owner):
                sa = self.cam.to_screen(A)
                sb = self.cam.to_screen(B)
                dist, t = _seg_dist(x, y, sa[:, :2], sb[:, :2])
                z = sa[:, 2] + t * (sb[:, 2] - sa[:, 2])
                order = np.argsort(dist)
                kept_a = self._kept(A) if self.section is not None else None
                for i in order[:40]:
                    if dist[i] > 7:
                        break
                    kind, key = owner[i]
                    if kept_a is not None and kind == "edge" and not kept_a[i]:
                        continue
                    if kind == "edge" and not want_edge:
                        continue
                    if kind == "sketch_line" and not want_sl:
                        continue
                    if kind == "edge" and z[i] < face_z - tol_z * 4:
                        continue      # hidden behind a face
                    return Pick(kind, key)

        # construction axes (screen-space proximity, like edges)
        if allowed("axis"):
            hits = [h for h in self._axis_hits(x, y) if h[2] >= face_z - tol_z * 4]
            if hits:
                return min(hits, key=lambda h: h[0])[1]

        # sketch regions (they lie on top of faces when sketching on a face)
        if allowed("region"):
            best = (np.inf, None)
            for fid, sr, meshes in self.sketches:
                if self.sketcher and self.sketcher.fid == fid:
                    continue
                for ri, m in enumerate(meshes):
                    tt, _ = _ray_tris(o, d, m.verts, m.tris)
                    if tt < best[0]:
                        best = (tt, Pick("region", (fid, ri)))
            # a dialog field that takes regions (Extrude's profiles) sees through bodies to them, as in Onshape:
            # a region inside or behind a part still wins over the face in front of it
            through_to_regions = self.select_filter is not None and "region" in self.select_filter
            if best[1] is not None and (through_to_regions or self.cam.view_z_of_t(best[0]) >= face_z - tol_z * 4):
                return best[1]

        # a Selectable canvas (I12.3): picked as its feature; behind a face in front of it, ahead of the plane it lies in
        if kinds is None and self.select_filter is None and self.pick_handler is None and self.sketcher is None \
                and self.canvases:
            t_c, hit_c = self._pick_canvas(o, d)
            if hit_c is not None and t_c <= best_face[0] + tol_z * 4:
                return hit_c

        # planes win when they're in front of, or level with, the nearest face
        plane_hit = (np.inf, None)
        if allowed("plane") and self.show_planes and self.sketcher is None:
            for key, pl, label, half in self.planes:
                denom = d @ pl.normal
                if abs(denom) < 1e-9:
                    continue
                tt = ((pl.origin - o) @ pl.normal) / denom
                if tt <= 0:
                    continue
                u, v = pl.to_local(o + tt * d)
                if abs(u) <= half and abs(v) <= half and tt < plane_hit[0]:
                    plane_hit = (tt, Pick("plane", key))
        if plane_hit[1] is not None and plane_hit[0] <= best_face[0] + tol_z * 4:
            return plane_hit[1]
        if best_face[1] is not None and (allowed("face") or part_ok):
            return best_face[1]
        return plane_hit[1]

    def pick_all(self, x, y, kinds=None) -> list[Pick]:
        """Everything under the cursor, front to back, including what other geometry hides. Same kinds, filter,
        section and tolerances as pick(); the pick_points (mate connector triads) join them, at their depth, as overlays
        do for pick(). Each element appears once. Ordered by
        depth; pick()'s own result comes first when it is level with the front-most element (it ignores depth for
        edges when faces are not asked for, so a hidden edge it happens to choose must not lead)."""
        allowed = (lambda k: k in kinds) if kinds is not None else self._allowed
        o, d = self.cam.ray(x, y)
        found = {}                                  # Pick -> view z (larger is nearer the eye)

        def add(pk, z):
            if pk not in found or z > found[pk]:
                found[pk] = z

        part_ok, face_ok = allowed("part"), allowed("face")
        if face_ok or part_ok:
            kept = self._kept if self.section is not None else None
            for pid, m in self._ray_parts(o, d):
                ts, ti = _ray_hits(o, d, m.verts, m.tris, kept)
                if part_ok and not face_ok:
                    if len(ts):
                        add(Pick("part", (pid,)), self.cam.view_z_of_t(ts.min()))
                    continue
                for t, i in zip(ts, ti):
                    add(Pick("face", (pid, int(m.tri_face[i]))), self.cam.view_z_of_t(t))

        if allowed("vertex"):
            for pid, m in self._ray_parts(o, d, self.cam.scale * 10):
                V = getattr(m, "vertices", None)
                if V is None or len(V) == 0:
                    continue
                V = np.asarray(V, float)
                S = self.cam.to_screen(V)
                near = np.nonzero(np.hypot(S[:, 0] - x, S[:, 1] - y) < 9.0)[0]
                if self.section is not None:
                    near = near[self._kept(V[near])]
                for i in near:
                    add(Pick("vertex", (pid, int(i))), float(S[i, 2]))

        if allowed("sketch_point"):
            for fid, sr, _ in self.sketches:
                if self.sketcher and self.sketcher.fid == fid:
                    continue
                for eid, e in sr.sketch.entities.items():
                    if e["type"] != "point" or e["p"] not in sr.sketch.points:
                        continue
                    s = self.cam.to_screen(np.asarray(sr.plane.to_world(*sr.sketch.points[e["p"]]), float))
                    if np.hypot(s[0] - x, s[1] - y) < 9.0:
                        add(Pick("sketch_point", (fid, eid)), float(s[2]))

        want_edge, want_sl = allowed("edge"), allowed("sketch_line")
        if want_edge or want_sl:
            A, B, owner = self._segments_near(o, d)
            if len(owner):
                sa = self.cam.to_screen(A)
                sb = self.cam.to_screen(B)
                dist, t = _seg_dist(x, y, sa[:, :2], sb[:, :2])
                z = sa[:, 2] + t * (sb[:, 2] - sa[:, 2])
                kept_a = self._kept(A) if self.section is not None else None
                for i in np.nonzero(dist <= 7)[0]:
                    kind, key = owner[i]
                    if (kind == "edge" and not want_edge) or (kind == "sketch_line" and not want_sl):
                        continue
                    if kept_a is not None and kind == "edge" and not kept_a[i]:
                        continue
                    add(Pick(kind, key), float(z[i]))

        if allowed("region"):
            for fid, sr, meshes in self.sketches:
                if self.sketcher and self.sketcher.fid == fid:
                    continue
                for ri, m in enumerate(meshes):
                    ts, _ = _ray_hits(o, d, m.verts, m.tris)
                    if len(ts):
                        add(Pick("region", (fid, ri)), self.cam.view_z_of_t(ts.min()))

        if allowed("plane") and self.show_planes and self.sketcher is None:
            for key, pl, label, half in self.planes:
                denom = d @ pl.normal
                if abs(denom) < 1e-9:
                    continue
                tt = ((pl.origin - o) @ pl.normal) / denom
                if tt <= 0:
                    continue
                u, v = pl.to_local(o + tt * d)
                if abs(u) <= half and abs(v) <= half:
                    add(Pick("plane", key), self.cam.view_z_of_t(tt))

        if allowed("axis"):
            for _dist, pk, z in self._axis_hits(x, y):
                add(pk, z)

        if kinds is None:
            for pk, pw in self.pick_points:
                s = self.cam.to_screen(np.asarray(pw, float))
                if np.hypot(s[0] - x, s[1] - y) <= 12.0:        # the tolerance the mate dialog's own triad pick uses
                    add(pk, float(s[2]))

        out = sorted(found, key=lambda pk: -found[pk])       # stable: equal depths keep discovery order
        head = self.pick(x, y, kinds, frozenset())      # pick_all lists everything: no Context filtering
        if head in found and found[head] >= found[out[0]] - self.cam.scale * 12 - 1e-6:    # pick's tie-break only
            out.remove(head)
            out.insert(0, head)
        return out

    def _pick_overlay(self, x, y, o, d):
        best_poly = (6.0, None)
        best_mesh = (np.inf, None)
        for key, (kind, g) in self.overlays:
            if kind == "poly":
                if len(g) < 2:
                    continue
                S = self.cam.to_screen(np.asarray(g, float))
                dist, _ = _seg_dist(x, y, S[:-1, :2], S[1:, :2])
                if dist.min() < best_poly[0]:
                    best_poly = (float(dist.min()), key)
            else:
                t, _ = _ray_tris(o, d, g.verts, g.tris)
                if t < best_mesh[0]:
                    best_mesh = (t, key)
        if best_poly[1] is not None:
            return Pick("overlay", best_poly[1])
        if best_mesh[1] is not None:
            # only if nothing solid is clearly in front of it
            front = np.inf
            for _, m in self._ray_parts(o, d):
                t, _ = _ray_tris(o, d, m.verts, m.tris)
                front = min(front, t)
            if best_mesh[0] <= front + self.cam.scale * 4:
                return Pick("overlay", best_mesh[1])
        return None

    def surface_point(self, x, y):
        o, d = self.cam.ray(x, y)
        best = np.inf
        for _, m in self._ray_parts(o, d):
            t, _ = _ray_tris(o, d, m.verts, m.tris)
            best = min(best, t)
        return o + best * d if np.isfinite(best) else None

    def ray_plane(self, x, y, plane: K.Plane):
        o, d = self.cam.ray(x, y)
        denom = d @ plane.normal
        if abs(denom) < 1e-12:
            return None
        t = ((plane.origin - o) @ plane.normal) / denom
        return o + t * d

    # ================================================================== box selection
    def _items_in_rect(self, rect, crossing):
        """Everything selectable (by the current filters) inside a screen rectangle: fully enclosed, or when
        `crossing` also anything partly inside."""
        want = self._allowed
        out = []
        through = self.pick_through_ids
        for pid, m, _c in self.parts:
            if pid in through:
                continue                # Select through context: a box never takes a Context body
            do_edge, do_face, do_part = want("edge"), want("face"), want("part") and not want("face")
            if want("vertex") and len(m.vertices):
                S = self.cam.to_screen(np.asarray(m.vertices, float))[:, :2]
                for vi in np.nonzero(boxsel.points_in_rect(S, rect))[0]:
                    out.append(Pick("vertex", (pid, int(vi))))
            if not (do_edge or do_face or do_part):
                continue
            if do_edge:
                for ei, poly in enumerate(m.edge_polys):
                    if len(poly) >= 2:
                        S = self.cam.to_screen(np.asarray(poly, float))[:, :2]
                        if boxsel.polyline_selected(S, rect, crossing):
                            out.append(Pick("edge", (pid, ei)))
            if do_face or do_part:
                S = self.cam.to_screen(np.asarray(m.verts, float))[:, :2]
                inside_v = boxsel.points_in_rect(S, rect)
                if do_face:
                    for fi, (a, b) in enumerate(m.face_ranges):
                        if boxsel.mesh_part_selected(S, m.tris[a:b], rect, crossing, inside_v):
                            out.append(Pick("face", (pid, fi)))
                elif boxsel.mesh_part_selected(S, m.tris, rect, crossing, inside_v):
                    out.append(Pick("part", (pid,)))
        want_sl, want_reg = want("sketch_line"), want("region") and not self.hidden_sketch_regions
        for fid, sr, meshes in self.sketches:
            if want_sl:
                helpers = sr.sketch.helper_ids()
                for eid, e in sr.sketch.entities.items():
                    if e["type"] == "point" or eid in helpers:
                        continue
                    hits = [boxsel.polyline_selected(self.cam.to_screen(np.array(
                        [sr.plane.to_world(u, v) for u, v in o], float))[:, :2], rect, crossing)
                        for o in sr.sketch.polylines(eid, 32) if len(o) >= 2]
                    if hits and (any(hits) if crossing else all(hits)):
                        out.append(Pick("sketch_line", (fid, eid)))
            if want_reg:
                for ri, m in enumerate(meshes):
                    S = self.cam.to_screen(np.asarray(m.verts, float))[:, :2]
                    if boxsel.mesh_part_selected(S, m.tris, rect, crossing):
                        out.append(Pick("region", (fid, ri)))
        return out

    def _box_select(self, x0, y0, x1, y1, additive):
        found = self._items_in_rect(boxsel.norm_rect(x0, y0, x1, y1), boxsel.is_crossing(x0, y0, x1, y1))
        keep = list(self.selection) if (additive or self.select_filter is not None) else []
        for pk in found:
            if pk not in keep:
                keep.append(pk)
        self.set_selection(keep)

    # ================================================================== selection api
    def set_selection(self, picks):
        self.selection = list(picks)
        self.selectionChanged.emit()
        self.update()

    def clear_selection(self):
        if self.selection:
            self.selection = []
            self.selectionChanged.emit()
            self.update()

    def toggle(self, pick: Pick):
        if pick in self.selection:
            self.selection.remove(pick)
        else:
            self.selection.append(pick)
        self.selectionChanged.emit()
        self.update()

    # ================================================================== events
    def start_calibrating(self, mode):
        """Hold `mode` (calibrate_mode.CalibrateMode): its two clicks are the only picking, with a crosshair cursor."""
        if self.calibrating is not None:
            self.calibrating.cancel()
        self.calibrating = mode
        self.set_hover_none()
        self.setCursor(Qt.CrossCursor)
        self.update()

    def end_calibrating(self):
        """End the mode without its cancel callback (the dialog is closing)."""
        mode, self.calibrating = self.calibrating, None
        if mode is not None:
            mode._close_editor()
            self.setCursor(Qt.ArrowCursor)
            self.update()

    def mousePressEvent(self, e):
        self._anim = None
        pos = e.position()
        if self.calibrating is not None and self.calibrating.press(pos.x(), pos.y(), e.button(), e.modifiers()):
            self.update()
            return
        # in a sketch the left button draws and selects (Alt+left still orbits in a style that orbits with left)
        action = navstyles.drag_action(self.nav_style, e.buttons(), e.modifiers(), editing=bool(self.sketcher))
        if self._press is not None and e.buttons() != e.button():
            # a second button joins a drag (a chord such as left + middle): switch to what the chord does
            if action is not None:
                self._nav = action
                self._box_start, self._box, self._part_drag = None, None, False
                if action == "orbit" and self._pivot is None:
                    self._pivot = self.orbit_pivot(pos.x(), pos.y())
            return
        self._press = (pos.x(), pos.y(), e.button())
        self._last = (pos.x(), pos.y())
        self._moved = False
        self._pivot = None
        self._nav = action
        if action == "orbit":
            self._pivot = self.orbit_pivot(pos.x(), pos.y())
        if e.button() == Qt.LeftButton and action is not None:
            # this style turns or moves the view with the left button: the cube and drag arrows still work,
            # a click without moving still selects, but a drag doesn't draw a box
            cube = self._cube_pick(pos.x(), pos.y())
            if cube is not None:
                self._press = None
                self._nav = None
                self._cube_click(cube)
                return
            mi = self._manip_hit(pos.x(), pos.y()) if self.manipulators else None
            if mi is not None:
                m = self.manipulators[mi]
                t = self._manip_param(m, pos.x(), pos.y())
                self._manip_drag = {"i": mi, "offset": (t - m["value"]) if t is not None else 0.0}
                self._nav = None
                return
            self._part_drag = False
            if self.drag_handler is not None and self.pick_handler is None and not self.sketcher and \
                    not (e.modifiers() & (Qt.ShiftModifier | Qt.ControlModifier | Qt.AltModifier)):
                self._part_drag = bool(self.drag_handler.press(pos.x(), pos.y(), e))   # a part under it wins
                if self._part_drag:
                    self._nav = None                     # dragging the part, not turning the view
            self._box_start, self._box = None, None
            return
        if e.button() == Qt.LeftButton:
            cube = self._cube_pick(pos.x(), pos.y())
            if cube is not None:
                self._press = None
                self._cube_click(cube)
                return
            mi = self._manip_hit(pos.x(), pos.y()) if self.manipulators else None
            if mi is not None:
                m = self.manipulators[mi]
                t = self._manip_param(m, pos.x(), pos.y())
                self._manip_drag = {"i": mi, "offset": (t - m["value"]) if t is not None else 0.0}
                return
            if self.sketcher and self.sketcher.mouse_press(self, pos.x(), pos.y(), e):
                self.update()
                return
            self._part_drag = False
            if self.drag_handler is not None and self.pick_handler is None and \
                    not (e.modifiers() & (Qt.ShiftModifier | Qt.ControlModifier)):
                self._part_drag = bool(self.drag_handler.press(pos.x(), pos.y(), e))
            self._box = None
            self._box_start = (pos.x(), pos.y()) if (not self._part_drag and self.pick_handler is None) else None

    def _update_count_badge(self):
        n = len(self.selection)
        xy = self._cursor_xy
        if n == 0 or xy is None or self.sketcher is not None:
            self.count_badge.hide()
            return
        self.count_badge.setText(str(n))
        self.count_badge.setToolTip("")
        self.count_badge.adjustSize()
        self.count_badge.setMinimumWidth(self.count_badge.height())
        self.count_badge.move(int(xy[0]) + 14, int(xy[1]) + 12)
        self.count_badge.show()
        self.count_badge.raise_()

    def mouseMoveEvent(self, e):
        pos = e.position()
        x, y = pos.x(), pos.y()
        if self.calibrating is not None and self._press is None:
            self._cursor_xy = (x, y)
            self.calibrating.move(x, y, e.modifiers())
            self.setCursor(Qt.CrossCursor)
            return
        self._cursor_xy = (x, y)
        if self.selection or self.count_badge.isVisible():
            self._update_count_badge()
        if self._last is not None and self._press is not None:
            dx, dy = x - self._last[0], y - self._last[1]
            if abs(x - self._press[0]) + abs(y - self._press[1]) > 3:
                self._moved = True
            btn = self._press[2]
            if btn == Qt.LeftButton and self._manip_drag is not None:
                md = self._manip_drag
                m = self.manipulators[md["i"]]
                t = self._manip_param(m, x, y)
                if t is not None:
                    v = t - md["offset"]
                    step = m.get("snap", 0.0)
                    if step and not (e.modifiers() & Qt.ShiftModifier):
                        v = round(v / step) * step
                    if m.get("min") is not None:
                        v = max(v, m["min"])
                    if abs(v) < 1e-6:
                        v = 1e-3 if m["value"] >= 0 else -1e-3
                    if v != m["value"]:
                        m["value"] = v
                        m["on_drag"](v)
                self._last = (x, y)
                self.update()
                return
            if self._nav is not None:
                if self._moved:
                    self.setCursor(cursors.nav_cursor(self._nav))
                if self._nav == "orbit":
                    if self._moved:
                        if self._pivot is None:   # the orbit began part-way through the drag (a chord)
                            self._pivot = self.orbit_pivot(x, y)
                        self.cam.orbit(dx, dy, self._pivot)
                        self._orbiting = True
                elif self._nav == "pan":
                    self.cam.pan(dx, dy)
                elif self._nav == "zoom":                    # drag up to zoom in, about where the drag began
                    self.cam.zoom(math.exp(dy * 0.01), self._press[0], self._press[1])
                self.update()
            elif btn == Qt.LeftButton and self.sketcher:
                self.sketcher.mouse_drag(self, x, y, e)
                self.update()
            elif btn == Qt.LeftButton and self._box_start is not None and self._moved:
                self._box = (self._box_start[0], self._box_start[1], x, y)
                self.update()
            elif btn == Qt.LeftButton and self._part_drag and self._moved:
                self.setCursor(Qt.ClosedHandCursor)
                self.drag_handler.move(x, y, e)
                self.update()
            self._last = (x, y)
            return
        if self._nav_hover_move(e, x, y):
            return
        # hover
        cube = self._cube_pick(x, y)
        if cube != getattr(self, "_cube_hover", None):
            self._cube_hover = cube
            self.update()
        if cube is not None:
            self.setCursor(Qt.PointingHandCursor)
            return
        mh = self._manip_hit(x, y) if self.manipulators else None
        if mh != self._manip_hover:
            self._manip_hover = mh
            self.update()
        if mh is not None:
            self.setCursor(Qt.OpenHandCursor)
            return
        if self.drag_handler is not None and hasattr(self.drag_handler, "hover") and not self.sketcher \
                and self.drag_handler.hover(x, y):
            self.setCursor(Qt.OpenHandCursor)
            if self.hover is not None:
                self.hover = None
                self.hoverChanged.emit(None)
                self.update()
            return
        self.refresh_cursor()
        if self.sketcher:
            self.sketcher.mouse_move(self, x, y, e)
            self.update()
            return
        # picking under the mouse can take a few ms on big models: do it once per event-loop turn with the latest
        # position, rather than for every mouse-move event in a burst
        self._hover_xy = (x, y)
        if not getattr(self, "_hover_pending", False):
            self._hover_pending = True
            QTimer.singleShot(0, self._do_hover)

    def _nav_hover_move(self, e, x, y):
        """Navigation with no button held (the Touchpad style: Shift+move pans, Alt+move orbits,
        Ctrl+move zooms). True when the move was consumed."""
        mode = navstyles.hover_action(self.nav_style, e.modifiers()) if e.buttons() == Qt.NoButton else None
        if mode is None:
            self._tp = None
            return False
        if self._tp is None or self._tp[0] != mode:
            pivot = self.orbit_pivot(x, y) if mode == "orbit" else None
            self._tp = (mode, (x, y), pivot)
            return True
        _, (lx, ly), pivot = self._tp
        dx, dy = x - lx, y - ly
        self._tp = (mode, (x, y), pivot)
        if mode == "pan":
            self.cam.pan(dx, dy)
        elif mode == "orbit":
            self.cam.orbit(dx, dy, pivot)
        else:
            self.cam.zoom(math.exp(dy * 0.01), x, y)
        self._anim = None
        self.update()
        return True

    def _do_hover(self):
        self._hover_pending = False
        xy = getattr(self, "_hover_xy", None)
        if xy is None or self._press is not None or self.sketcher or self.hover_through:
            return
        if self.snap_provider is not None and self.snap_points and self._snap_near(*xy) is not None:
            # a dot is under the cursor: keep the hovered face/edge so the dots do not vanish at its boundary
            self._update_snap_hi(*xy)
            self.update()
            return
        h = self.pick(*xy)
        if h is not None and h.kind == "canvas":        # a canvas is picked by a click, not hovered
            h = None
        if h != self.hover:
            self.hover = h
            self.hoverChanged.emit(h)
        self._update_snaps(h, *xy)
        self.update()

    SNAP_PX = 12.0          # a snap point this close to the cursor is taken
    SNAP_CENTER_BONUS = 5.0  # circle centres win over nearer dots within this many pixels

    def _snap_near(self, x, y):
        best, best_s = None, None
        for c in self.snap_points:
            sp = self.cam.to_screen(np.asarray(c["pw"], float))
            d = math.hypot(sp[0] - x, sp[1] - y)
            if d > self.SNAP_PX:
                continue
            sc = d - (self.SNAP_CENTER_BONUS if c.get("type") == "center" else 0.0)
            if best_s is None or sc < best_s:
                best, best_s = c, sc
        return best

    def _update_snap_hi(self, x, y):
        self.snap_hi = self._snap_near(x, y)

    def _update_snaps(self, h, x, y):
        """Refresh the snap dots for the hovered pick (only when the pick changed), then the highlighted one."""
        if self.snap_provider is None:
            return
        if h is None or h.kind not in ("face", "edge", "sketch_line", "sketch_point"):
            self.snap_base, self.snap_points = None, []
        elif h != self.snap_base:
            self.snap_base = h
            try:
                self.snap_points = list(self.snap_provider(h))
            except Exception:
                self.snap_points = []
        self._update_snap_hi(x, y)

    def clear_snaps(self):
        self.snap_base, self.snap_points, self.snap_hi = None, [], None

    def _draw_snaps(self, p: QPainter):
        if not self.snap_points:
            return
        for c in self.snap_points:
            sp = self.cam.to_screen(np.asarray(c["pw"], float))
            pt = QPointF(float(sp[0]), float(sp[1]))
            if c is self.snap_hi:
                continue
            p.setPen(QPen(QColor(255, 255, 255, 230), 1.5))
            p.setBrush(QColor(31, 111, 209))
            p.drawEllipse(pt, 3.5, 3.5)
        if self.snap_hi is not None:
            sp = self.cam.to_screen(np.asarray(self.snap_hi["pw"], float))
            pt = QPointF(float(sp[0]), float(sp[1]))
            p.setPen(QPen(QColor(255, 255, 255, 240), 2))
            p.setBrush(QColor(255, 150, 20))
            p.drawEllipse(pt, 6, 6)
            label = {"center": "Circle centre", "mid": "Edge midpoint", "vertex": "Vertex",
                     "centroid": "Face centre"}.get(self.snap_hi.get("type"), "")
            if label:
                f = QFont()
                f.setPixelSize(11)
                p.setFont(f)
                p.setPen(QColor(theme.TEXT_MUTED))
                p.drawText(QPointF(pt.x() + 10, pt.y() - 8), label)

    def _thumb_on(self):
        return bool(getattr(self, "_thumb", False))

    def render_thumbnail(self, w=480, h=300):
        """A clean isometric picture of the model (no planes, cube, highlights or labels) for the home page.
        Returns a QImage, or None when there's nothing to show."""
        if not self.parts and not self.sketches:
            return None
        saved = (self.cam.state(), self.show_planes, self.selection, self.hover, self.feature_hl,
                 self.measure_line, self.triads, self.ghosts, self.overlays, self.manipulators, self.sketches)
        try:
            self._thumb = True
            self.show_planes = False
            self.selection, self.hover, self.feature_hl, self.measure_line = [], None, None, None
            self.triads, self.ghosts, self.overlays, self.manipulators = [], [], [], []
            if self.parts:
                self.sketches = []          # just the parts, like Onshape's thumbnails
            back, up = STANDARD_VIEWS["Isometric"]
            R = basis(np.array(back, float), np.array(up, float))
            lo, hi = self.model_bounds()
            # fit into the middle part of the view with the thumbnail's shape, leaving a little margin
            vw, vh = max(self.width(), 1), max(self.height(), 1)
            aspect = w / h
            cw, ch = (vh * aspect, vh) if vw / vh > aspect else (vw, vw / aspect)
            target, _ = self.cam.fit_target(lo, hi, R)
            corners = np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
            v = corners @ R.T
            scale = max(np.ptp(v[:, 0]) / (cw * 0.86), np.ptp(v[:, 1]) / (ch * 0.86), 1e-6)
            self.cam.set_state((target, R, scale))
            img = self.grabFramebuffer()
        finally:
            self._thumb = False
            (st, self.show_planes, self.selection, self.hover, self.feature_hl, self.measure_line, self.triads,
             self.ghosts, self.overlays, self.manipulators, self.sketches) = saved
            self.cam.set_state(st)
            self.update()
        dpr = img.devicePixelRatio() or 1.0
        iw, ih = img.width(), img.height()
        cw_px, ch_px = (int(ih * aspect), ih) if iw / ih > aspect else (iw, int(iw / aspect))
        img = img.copy((iw - cw_px) // 2, (ih - ch_px) // 2, cw_px, ch_px)
        return img.scaled(w, h, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)

    def orbit_pivot(self, x, y):
        """The point the view rotates about, by the 'Rotate around' setting:
        cursor = the model point under the mouse (Onshape-style), or the model's centre over empty space;
        centre = always the centre of the model; origin = always the origin."""
        mode = self.orbit_mode
        if mode == "origin":
            return np.zeros(3)
        if mode == "cursor":
            p = self.surface_point(x, y)
            if p is not None:
                return p
        if self._part_boxes:
            lo = np.min([b[0] for b in self._part_boxes.values()], axis=0)
            hi = np.max([b[1] for b in self._part_boxes.values()], axis=0)
            return (lo + hi) / 2
        lo, hi = self.model_bounds()
        return (lo + hi) / 2 if (self.parts or self.sketches) else np.zeros(3)

    def mouseReleaseEvent(self, e):
        pos = e.position()
        press = self._press
        self._press = None
        self._last = None
        if self._orbiting:
            self._orbiting = False
            self.update()
        if press is None:
            return
        if self._manip_drag is not None:
            m = self.manipulators[self._manip_drag["i"]] if self._manip_drag["i"] < len(self.manipulators) else None
            self._manip_drag = None
            if m and m.get("on_done"):
                m["on_done"]()
            self.update()
            return
        nav, self._nav = self._nav, None
        if nav is not None:
            self.refresh_cursor()
        if nav is not None and self._moved:
            return                                       # the drag turned / moved / zoomed the view: not a click
        if press[2] == Qt.RightButton and not self._moved:
            pk = self.pick(pos.x(), pos.y(), kinds={"face", "edge", "region", "plane", "axis", "sketch_line"}) \
                if not self.sketcher else None
            self.contextRequested.emit(pk, e.globalPosition().toPoint())
            return
        if press[2] != Qt.LeftButton:
            return
        if self.sketcher:
            self.sketcher.mouse_release(self, pos.x(), pos.y(), e, self._moved)
            self.update()
            return
        if self._part_drag:
            self._part_drag = False
            self.drag_handler.release(pos.x(), pos.y(), e, self._moved)
            self.refresh_cursor()
            if self._moved:
                self.update()
                return
        if self._box is not None:
            x0, y0, x1, y1 = self._box
            self._box = None
            self._box_start = None
            self._box_select(x0, y0, x1, y1, bool(e.modifiers() & (Qt.ShiftModifier | Qt.ControlModifier)))
            return
        if self._moved:
            return
        self.last_click = (pos.x(), pos.y())
        self.click_pick(self.pick(pos.x(), pos.y()), e.modifiers())

    def click_pick(self, pk, mods=Qt.NoModifier):
        """What a left click on `pk` (None = empty space) does: an open feature dialog takes it, else it toggles in
        the selection. Select other calls this too, so a chosen row can't behave differently from a click."""
        if pk is not None and pk.kind == "connector" and self.pick_handler is None:
            return                                  # a connector is only ever picked as a mate end, never selected
        if self.pick_handler is not None:
            if pk is not None:
                self.pick_handler(pk)
            elif self.miss_handler is not None:
                self.miss_handler()
            self.update()
            return
        if pk is None:
            if not (mods & (Qt.ShiftModifier | Qt.ControlModifier)) and self.select_filter is None:
                self.clear_selection()
            return
        if pk.kind == "canvas":                     # a canvas is a feature, not a thing to select in the view
            self.clear_selection()
            self.canvasPicked.emit(pk.key[0])
            return
        self.toggle(pk)

    # ================================================================== select other
    def other_label(self, pk):
        """'Face of Part 1', 'Sketch region of Sketch 2', 'Plane Top': kind, then the owner as the left panel names
        it (owner_name is set by the main window)."""
        text = self.label_override(pk) if self.label_override else None
        if text:
            return text
        owner = self.owner_name(pk) if self.owner_name else None
        if pk.kind == "plane":
            return f"Plane {owner}" if owner else "Plane"
        return f"{pk.label()} of {owner}" if owner else pk.label()

    def select_other_rows(self, x, y):
        """[(label, Pick)] for everything under (x, y), front to back, filter honoured. Labels that repeat get a
        running number (Face of Part 1 (1), Face of Part 1 (2))."""
        picks = self.pick_all(x, y)
        labels = [self.other_label(pk) for pk in picks]
        total = {t: labels.count(t) for t in labels}
        seen = {}
        rows = []
        for pk, t in zip(picks, labels):
            if total[t] > 1:
                seen[t] = seen.get(t, 0) + 1
                t = f"{t} ({seen[t]})"
            rows.append((t, pk))
        return rows

    def open_select_other(self, x, y):
        """Pop up the list for (x, y); a list of fewer than two rows is not worth showing and returns None."""
        rows = self.select_other_rows(x, y)
        if len(rows) < 2:
            return None
        self._close_select_other()
        factory = self.popup_factory or _default_popup
        self._other_popup = factory(self, x, y, rows, self._other_hover, self._other_choose, self._other_closed)
        return self._other_popup

    def _close_select_other(self):
        p, self._other_popup = self._other_popup, None
        if p is not None and hasattr(p, "close"):
            p.close()

    def _other_hover(self, pk):
        self.hover_through = True
        if pk != self.hover:
            self.hover = pk
            self.hoverChanged.emit(pk)
        self.update()

    def _other_choose(self, pk, mods=Qt.NoModifier):
        self.last_click = None              # no pointer belongs to this pick: a triad under the cursor must not win
        self.click_pick(pk, mods)

    def _other_closed(self):
        """Runs before the choice when a row is chosen, so the highlight is already back to normal."""
        self._other_popup = None
        self.hover_through = False
        self.set_hover_none()
        self.update()

    def mouseDoubleClickEvent(self, e):
        pos = e.position()
        if self.sketcher:
            self.sketcher.double_click(self, pos.x(), pos.y(), e)
            self.update()
            return
        pk = self.pick(pos.x(), pos.y())
        self.doubleClicked.emit(pk)

    @staticmethod
    def wheel_notches(e):
        """Wheel travel in mouse notches (120 angle units = 1). High-resolution devices send many small deltas that
        add up to a notch; devices with only pixelDelta are taken as ~60 px per notch."""
        d = e.angleDelta().y()
        if d:
            return d / 120.0
        return e.pixelDelta().y() / 60.0

    def wheelEvent(self, e):
        """Zoom at the cursor, gliding over a few frames rather than jumping, like Onshape. A style whose `wheel`
        is "scroll" pans on a scroll and zooms on Ctrl+scroll (pinch) instead; no built-in style uses it now."""
        self._anim = None
        act = navstyles.wheel_action(self.nav_style, e.modifiers())
        if act == "pan":                                 # touchpad style: two-finger scroll moves the view
            px = e.pixelDelta()
            dx, dy = (px.x(), px.y()) if not px.isNull() else (e.angleDelta().x() / 4, e.angleDelta().y() / 4)
            self.cam.pan(dx, dy)
            self.update()
            return
        notches = self.wheel_notches(e)                  # a device that only sends pixel deltas still zooms
        if notches == 0:
            return
        pos = e.position()
        # high-resolution wheels and touchpads send many small steps, so the zoom follows the amount scrolled,
        # never more than one notch per event, times the zoom speed setting
        steps = max(-1.0, min(1.0, notches)) * self.zoom_speed
        if act == "zoom_reverse":
            steps = -steps
        self._zoom_left += steps * math.log(0.85)
        self._zoom_at = (pos.x(), pos.y())
        if not self._zoom_timer.isActive():
            self._zoom_timer.start(12)

    def _step_zoom(self):
        left = self._zoom_left
        if abs(left) < 1e-4:
            self._zoom_left = 0.0
            self._zoom_timer.stop()
            return
        step = left if abs(left) < 0.004 else left * 0.32
        self._zoom_left -= step
        self.cam.zoom(math.exp(step), *self._zoom_at)
        self.update()

    ARROW_STEP_DEG = 15.0
    ARROW_KEYS = {Qt.Key_Right: (-1, 0), Qt.Key_Left: (1, 0), Qt.Key_Up: (0, 1), Qt.Key_Down: (0, -1)}

    def rotate_step(self, sign_h, sign_v, deg=None):
        """Turn the view one step (15 degrees) with the arrow keys. Like turning the model: the right arrow brings
        the model's right side towards you, so from the Right view six taps reach the Front view. Repeated taps add
        up from where the turn is heading, not from the half-turned view."""
        from .camera import rot_axis
        deg = self.ARROW_STEP_DEG if deg is None else deg
        R = self._anim[1][1] if self._anim else self.cam.R
        Rr, Ru, Rb = R[0], R[1], R[2]
        if sign_h:
            M = rot_axis(Ru, math.radians(deg) * sign_h)
        else:
            M = rot_axis(Rr, math.radians(deg) * sign_v)
        pivot = np.zeros(3) if self.orbit_mode == "origin" else self.orbit_pivot(-1e6, -1e6)
        self.rotate_view_about(M @ Rb, M @ Ru, pivot, duration=0.15)

    def refresh_cursor(self):
        """The cursor for the mouse at rest: the active sketch tool's (cursors.tool_cursor), else the arrow."""
        tool = getattr(self.sketcher, "tool", "select") if self.sketcher else "select"
        self.setCursor(cursors.tool_cursor(tool))

    def keyPressEvent(self, e):
        if self.calibrating is not None and e.key() == Qt.Key_Escape:
            self.calibrating.cancel()
            return
        if self.sketcher and self.sketcher.key_press(self, e):
            self.update()
            return
        k = e.key()
        plain = not (e.modifiers() & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier))
        if k == Qt.Key_QuoteLeft and not self.sketcher and self._cursor_xy:      # Onshape's Select other key
            self.open_select_other(*self._cursor_xy)
            return
        if k == Qt.Key_Space and plain and not e.isAutoRepeat():
            self.clear_selection()                       # Space: deselect all, even what is off-screen
            self.set_hover_none()
            return
        if k in self.ARROW_KEYS and plain and not self.sketcher:
            self.rotate_step(*self.ARROW_KEYS[k])
            return
        mods = e.modifiers() & (Qt.ControlModifier | Qt.ShiftModifier | Qt.AltModifier | Qt.MetaModifier)
        if k in self.ARROW_KEYS and mods == (Qt.ControlModifier | Qt.ShiftModifier) and not self.sketcher:
            # Ctrl+Shift+arrow pans, as in Onshape: the model moves the way the arrow points, a tenth of the view
            # (not inside a sketch, where the arrows belong to the sketch)
            sx, sy = {Qt.Key_Right: (1, 0), Qt.Key_Left: (-1, 0), Qt.Key_Up: (0, -1), Qt.Key_Down: (0, 1)}[k]
            step = 0.1 * min(self.width(), self.height())
            self.cam.pan(sx * step, sy * step)
            self.update()
            return
        super().keyPressEvent(e)

    def highlighted_triangles(self):
        """[(part id, start, end)]: the triangle ranges (into that part's mesh) drawn in the selection / hover
        colour for face picks -- the same ranges the draw pass uses."""
        out = []
        for pk in list(self.selection) + ([self.hover] if self.hover is not None else []):
            if pk.kind != "face":
                continue
            m = next((m for pid, m, _c in self.parts if pid == pk.key[0]), None)
            if m is not None and pk.key[1] < len(m.face_ranges):
                out.append((pk.key[0], *m.face_ranges[pk.key[1]]))
        return out

    def event(self, e):
        # touchpad pinch zooms at the fingers
        from PySide6.QtCore import QEvent
        if e.type() == QEvent.NativeGesture:
            try:
                if e.gestureType() == Qt.ZoomNativeGesture:
                    p = e.position()
                    self.cam.zoom(math.exp(-float(e.value())), p.x(), p.y())
                    self.update()
                    return True
            except Exception:
                pass
        return super().event(e)

    def set_hover_none(self):
        if self.hover is not None:
            self.hover = None
            self.hoverChanged.emit(None)
            self.update()

    def leaveEvent(self, e):
        self.clear_snaps()
        self._cursor_xy = None
        self.count_badge.hide()
        if self.hover:
            self.hover = None
            self.hoverChanged.emit(None)
            self.update()
