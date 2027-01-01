"""Floating, Onshape-style feature dialogs (green check / red X), built from small schemas."""
from __future__ import annotations

import copy
from types import SimpleNamespace
import json
import math

import numpy as np
from PySide6.QtCore import QSize, Qt, QTimer, Signal, QEvent, QObject
from PySide6.QtGui import QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QFrame, QVBoxLayout, QHBoxLayout, QBoxLayout, QLabel, QToolButton, QLineEdit, QComboBox, QCheckBox,
    QListWidget, QListWidgetItem, QWidget, QButtonGroup, QSizePolicy, QGraphicsDropShadowEffect, QTabWidget,
    QPushButton, QApplication, QStyledItemDelegate, QStyleOptionViewItem, QSlider,
)

from ..i18n import N_, tr
from .. import kernel as K
from .. import features as F
from .. import assembly as AS
from .icons import icon, dialog_button
from . import preview_rows as PR
from . import theme
from .valuebox import select_on_click
from .numparse import parse_number, fmt, has_vars
from .viewport import Pick
from ..picking import make_item, region_touching  # noqa: F401 -- region_touching: re-exported, tests import it here
from .. import dialog_schema as SCHEMA
from ..dialog_schema import (  # noqa: F401 -- moved to a Qt-free module (I5.1); tests and plugins import them here
    apply_preselection,
    on_field_set,
    connector_stamp,
    OP_LABELS,
    SURFACE_OP_LABELS,
    CREATE_LABELS,
    THIN_CREATE_LABELS,
    _thin_fields,
    _fill_item,
    _fill_edge,
    _split_item,
    _same,
    _isnum,
    _plane_info,
    _axis_info,
    _hole_info,
    _num,
    _choice,
    _check,
    _sel,
    _sel_list,
    SCOPE_OPS,
    SCOPE_FEATURES,
    SWEEP_CONTROLS,
    LOFT_CONDITIONS,
    LOFT_END_CHOICES,
    _LOFT_GUIDES_WHY,
    _LOFT_SURFACE_WHY,
    _BOUNDARY_TIP,
    _loft_surface,
    _loft_point,
    _loft_plain,
    _loft_unfold,
    _loft_fold,
    thicken_op_for,
    _scope,
    _ops,
    OWNER_PICK,
    OWNER_SAME,
    _pattern_of,
    _UP_TO_FIELDS,
    SCHEMAS,
    params_to_fields,
    fields_to_params,
)
# upstream v3.4's schema helpers (connectors made inside a dialog, Transform types, second ends, Frames, Thread):
# the dialog code and tests use them, so dialog_schema carries them with the rest of the schema
from ..dialog_schema import (  # noqa: F401,E402
    NEW_MC,
    MC_SLOTS,
    _new_mc,
    _new_mc_info,
    _axis_options,
    _connector_options,
    _mt,
    _second,
    _thread_info,
    _frame_corner_boxes,
)


from .. import units as U  # noqa: E402
from ..expr import with_unit  # noqa: E402


def _show(v):
    """Text for a number field: expressions stay as typed, numbers are tidied."""
    return v if isinstance(v, str) else fmt(v)


# ---------------------------------------------------------------------- pick <-> ref conversion

def _cross(c, s):
    """A three-axis cross of half-length `s` at point `c`, as one polyline."""
    c = np.asarray(c, float)
    pts = []
    for d in (np.array((s, 0, 0)), np.array((0, s, 0)), np.array((0, 0, s))):
        pts += [c - d, c + d, c]
    return np.array(pts)


def fill_gap_points(state, params):
    """The loose end points of the boundary a Fill's edges make (empty when it closes or an edge is missing)."""
    es = []
    try:
        for e in params.get("edges") or []:
            ref = e.get("ref") or {}
            if ref.get("kind") == "edge":
                es.append(F.resolve(state, ref["edge"], "edge")[1])
            else:
                es += [x for _, x in F._ref_edges(state, ref)[1]]
        return K.boundary_open_ends(es) if es else []
    except (K.KernelError, KeyError):
        return []



def pick_to_item(vp, pick: Pick, want: set, state=None):
    """Convert a viewport pick into a (kind, ref) item for a selection field.

    `state` is the ModelState the viewport is showing; with it a picked face, edge or vertex stores
    the element's name next to its signature (a part without a map gives a signature-only reference).
    The conversion itself is `picking.make_item`, which the server shares; the viewport gives it only its part
    shapes and its sketches."""
    sketches = {}
    for sfid, sr, _ in getattr(vp, "sketches", ()):       # a stand-in viewport may hold no sketches
        sketches.setdefault(sfid, sr)
    return make_item(getattr(vp, "part_shapes", {}), sketches, pick.kind, pick.key, want,
                     (lambda pid: state.named(pid)) if state is not None else None,
                     getattr(state, "engine_names", None))


class _PickState:
    """What `dialog_schema.apply_preselection` reads, for the desktop: the shapes and sketches the viewport shows,
    and everything else (parts, vars, named, engine_names) from the model state under the dialog."""

    def __init__(self, vp, base_state):
        self.part_shapes = getattr(vp, "part_shapes", {})
        self.sketches = {}
        for sfid, sr, _ in getattr(vp, "sketches", ()):
            self.sketches.setdefault(sfid, sr)
        self._base = base_state

    def __getattr__(self, name):
        return getattr(self._base, name)


def item_label(doc, item):
    kind, ref = item
    if kind == "region":
        return tr("Sketch region")
    if kind == "face":
        return tr("Face")
    if kind == "edge":
        return tr("Sketch curve") if isinstance(ref, dict) and ref.get("kind") == "sketch_curve" else tr("Edge")
    if kind == "vertex":
        return tr("Sketch point") if ref.get("kind") == "sketch_point" else tr("Vertex")
    if kind == "sketch" and isinstance(ref, dict):       # a Mate connector on sketch geometry (ADR 0011); a
        f = doc.feature(ref.get("sketch"))               # sketch id on its own is a Frame's path (below)
        what = {"point": N_("point"), "centre": N_("centre"), "end1": N_("end 1"), "end2": N_("end 2"),
                "mid": N_("middle")}
        role = ref.get("role")
        return f"{f['name'] if f else tr('Sketch')} {ref.get('entity')} ({tr(what[role]) if role in what else role})"
    if kind == "sketch_line":
        if ref.get("kind") == "sketch_line" or "line" in ref:     # the Axis tool's refs (sketch, line, etype)
            f = doc.feature(ref.get("sketch"))
            return f"{f['name'] if f else tr('Sketch')} {tr(ref.get('etype', 'line'))}"
        return tr("Sketch curve")                                 # one sketch curve on its own (Measure value)
    if kind == "part":
        p = doc.state.parts.get(ref)
        return p.name if p else ref
    if kind in ("feature", "sketch"):             # (sketch: a whole sketch as a Frame's path)
        f = doc.feature(ref)
        return f["name"] if f else ref
    if kind == "plane":
        if ref["kind"] == "std":
            return tr("{name} plane").format(name=ref["name"])        # (as the feature list names it)
        if ref["kind"] == "plane":
            f = doc.feature(ref["fid"])
            return f["name"] if f else tr("Plane")
        return tr("Planar face")
    if kind == "path":
        if ref["kind"] == "outline":
            return tr("Outline of sketch region") if ref.get("of") == "region" else tr("Outline of face")
        if ref["kind"] == "region_edge":
            return tr("Edge of sketch region")
        if ref["kind"] == "sketch_chain" and ref.get("only"):
            return tr("Sketch curve") if len(ref["only"]) == 1 else tr("{n} sketch curves").format(n=len(ref["only"]))
        return tr("Sketch curves") if ref["kind"] == "sketch_chain" else tr("Edge")
    if kind == "connector":
        f = doc.feature(ref.get("fid"))
        return f["name"] if f else tr("Mate connector")
    if kind == "axis":
        if ref["kind"] == "axis":        # an axis feature (the Axis tool)
            f = doc.feature(ref.get("fid"))
            return f["name"] if f else "Axis"
        if ref["kind"] == "connector":   # a mate connector's axis
            f = doc.feature(ref.get("fid"))
            return f"{f['name'] if f else 'Mate connector'} {(ref.get('axis') or 'z').upper()}"
        if ref["kind"] == "std":
            return tr("{name} axis").format(name=ref["name"])
        if ref["kind"] == "sketch_line":
            return tr("Sketch line")
        if ref["kind"] == "sketch_circle":
            return tr("Sketch circle")
        if ref["kind"] == "face":
            try:
                _, face = F.resolve(doc.state, ref["face"], "face")
                return tr("Cylinder axis") if K.face_axis(face) is not None and \
                    K.face_info(face).get("type") == int(K.GeomAbs_Cylinder) else tr("Face axis")
            except K.KernelError:
                return tr("Face axis")
        if ref["kind"] == "face_normal":
            return tr("Normal of flat face")
        if ref["kind"] == "plane_normal":
            return tr("Normal of {what}").format(what=item_label(doc, ("plane", ref.get("plane") or {})))
        return tr("Edge")
    return kind


def _in_sketch(mesh, ref):
    """Mark a pick's highlight with the sketch it lies in (mesh.sketch), if any: the view draws a pick in a sketch
    the open feature uses through the parts in front, as it does that sketch."""
    mesh.sketch = ref.get("sketch") if isinstance(ref, dict) and isinstance(ref.get("sketch"), str) else None
    return mesh


def item_geometry(state, item, plane_half=40.0, plane_rect=None):
    """World geometry used to highlight a selected item: ('mesh', Mesh) or ('poly', ndarray). plane_rect(ref):
    the (u0, u1, v0, v1) a picked plane is drawn over (its resized size), or None for ±plane_half."""
    kind, ref = item
    try:
        if kind == "region":
            face = F.resolve_regions(state, [ref])[0]
            return ("mesh", _in_sketch(K.tessellate(face), ref))
        if kind == "face":
            _, face = F.resolve(state, ref, "face")
            return ("mesh", K.tessellate(face))
        if kind == "edge":
            _, e = F.resolve(state, ref, "edge")
            return ("poly", K.discretize_edge(e))
        if kind == "vertex":
            c = F.resolve_point(state, ref)
            s = plane_half * 0.06
            seg = [np.array(a) for a in ((s, 0, 0), (0, s, 0), (0, 0, s))]
            pts = []
            for d in seg:
                pts += [c - d, c + d, c]
            return ("poly", np.array(pts))
        if kind == "part":
            p = state.parts.get(ref)
            return ("mesh", K.tessellate(p.shape)) if p else None
        if kind == "sketch_line":
            k2, shp = F.resolve_sketch_curve(state, ref)
            if k2 == "vertex":
                return item_geometry(state, ("vertex", {"kind": "sketch_point", "sketch": ref["sketch"],
                                                        "point": state.sketches[ref["sketch"]].sketch.entities[
                                                            ref["entity"]]["p"]}), plane_half)
            m = K.Mesh(np.zeros((0, 3), np.float32), np.zeros((0, 3), np.float32), np.zeros((0, 3), np.uint32),
                       np.zeros(0, np.int32), [], [K.discretize_edge(e) for e in K.edges(shp)])
            return ("mesh", _in_sketch(m, ref))
        if kind == "plane":
            pl = F.resolve_plane(state, ref)
            h = plane_half
            r = plane_rect(ref) if plane_rect is not None else None
            u0, u1, v0, v1 = r if r else (-h, h, -h, h)
            return ("poly", np.array([pl.to_world(u, v) for u, v in ((u0, v0), (u1, v0), (u1, v1), (u0, v1), (u0, v0))]))
        if kind == "path":
            if ref.get("kind") == "outline":
                from .. import body_options as BO
                es = [e for w in BO.outline_wires([F.outline_face(state, ref)]) for e in K.edges(w)]
                m = K.Mesh(np.zeros((0, 3), np.float32), np.zeros((0, 3), np.float32), np.zeros((0, 3), np.uint32),
                           np.zeros(0, np.int32), [], [K.discretize_edge(e) for e in es])
                return ("mesh", m)
            w = F._path_wire(state, [ref])
            m = K.Mesh(np.zeros((0, 3), np.float32), np.zeros((0, 3), np.float32), np.zeros((0, 3), np.uint32),
                       np.zeros(0, np.int32), [], [K.discretize_edge(e) for e in K.edges(w)])
            return ("mesh", _in_sketch(m, ref))
        if kind == "axis":
            a, d = F.resolve_axis(state, ref)
            if ref.get("kind") == "connector":       # short, from the connector origin along that axis
                return ("poly", np.array([a, a + d * plane_half * 0.5]))
            return ("poly", np.array([a - d * plane_half * 1.5, a + d * plane_half * 1.5]))
        if kind == "sketch_line":        # the Axis tool's refs
            a, d = F.resolve_axis(state, ref)
            return ("poly", np.array([a - d * plane_half * 1.5, a + d * plane_half * 1.5]))
        if kind == "sketch" and isinstance(ref, dict):       # (a sketch id on its own is a Frame's path: no mark)
            c = F._axis_point(state, kind, ref)
            s = plane_half * 0.06
            return ("poly", np.array([c - (s, 0, 0), c + (s, 0, 0), c, c - (0, s, 0), c + (0, s, 0), c,
                                      c - (0, 0, s), c + (0, 0, s)]))
        if kind == "connector":
            c, _d = F._connector_axis(state, ref.get("fid"), "z")
            s = plane_half * 0.06
            return ("poly", np.array([c - (s, 0, 0), c + (s, 0, 0), c, c - (0, s, 0), c + (0, s, 0), c,
                                      c - (0, 0, s), c + (0, 0, s)]))
    except K.KernelError:
        return None
    return None


def item_found(state, item) -> bool:
    """Can a pick's reference still be found in the model (#112: a lost one is shown in bold red in its box)?"""
    kind, ref = item[0], item[1]
    try:
        if kind in ("face", "edge"):
            F.resolve(state, ref, kind)
        elif kind == "region":
            F.resolve_regions(state, [ref])
        elif kind == "vertex":
            F.resolve_point(state, ref)
        elif kind == "part":
            return ref in state.parts
        elif kind == "sketch_line":
            F.resolve_sketch_curve(state, ref)
        elif kind == "plane":
            F.resolve_plane(state, ref)
        elif kind == "axis":
            F.resolve_axis(state, ref)
    except Exception:
        return False
    return True


# ---------------------------------------------------------------------- the mouse wheel on a number box

class _WheelSteps(QObject):
    """As Onshape (#75): the mouse wheel over a number box turns its value up or down — 1 of the box's unit a notch
    (Shift: 10, Ctrl: 0.1); whole numbers (counts) by 1. A box holding an expression (#variable …) is left alone."""

    def __init__(self, ed, step_done, whole=False, minimum=None):
        super().__init__(ed)
        self.ed, self.step_done, self.whole, self.minimum = ed, step_done, whole, minimum
        ed.installEventFilter(self)

    def eventFilter(self, obj, ev):
        if obj is self.ed and ev.type() == QEvent.Wheel:
            notches = ev.angleDelta().y() / 120.0
            if not notches:
                return False
            txt = self.ed.text().strip()
            if has_vars(txt):
                return True                         # (an expression: don't turn it into a number)
            v = parse_number(txt.split()[0] if txt else "0")
            if v is None:
                return True
            mods = ev.modifiers()
            step = 1.0 if self.whole else 10.0 if mods & Qt.ShiftModifier else 0.1 if mods & Qt.ControlModifier                 else 1.0
            nv = v + step * (1 if notches > 0 else -1) * max(1, round(abs(notches)))
            nv = round(nv) if self.whole else round(nv, 6)
            if self.minimum is not None and nv < self.minimum:
                nv = v if v >= self.minimum else self.minimum
            self.ed.setText(str(int(round(nv))) if self.whole else fmt(nv))
            self.step_done()
            return True
        return False


# ---------------------------------------------------------------------- selection field widget

class _RowWidget(QWidget):
    """A selection-list row that holds a number box; tells the field when the pointer enters it."""
    entered = Signal()

    def enterEvent(self, e):
        self.entered.emit()
        super().enterEvent(e)
class _PickList(QListWidget):
    """The picks in a selection box, one per row, each with a × at its right end to take it out again (as in
    Onshape): faint while the mouse is elsewhere, red under the mouse. Delete removes the highlighted row, and a
    double-click still works. The pick whose row is under the mouse is told to the dialog (rowHovered), which
    lights it up in the view: it is plain what the × would take out."""
    removeRequested = Signal(int)
    rowHovered = Signal(int)        # the pick (its index in the box) whose row the mouse is over; -1: none
    clicked = Signal()              # a click anywhere in the list but a row's ×: the box it is in becomes active
    spacePressed = Signal()
    X_W = 20

    def __init__(self):
        super().__init__()
        self.setMouseTracking(True)
        self._hover = -1
        self._mouse = None          # where the mouse is over the rows (None: not over them)
        self.setItemDelegate(_PickRowDelegate(self))

    def _x_rect(self, row):
        r = self.visualItemRect(self.item(row))
        right = min(r.right(), self.viewport().rect().right())
        sb = self.verticalScrollBar()
        if sb.isVisible():
            # keep the × clear of the scrollbar — also one drawn over the list (macOS and some Linux themes, #100)
            from PySide6.QtCore import QPoint
            vp_right = self.viewport().mapTo(self, QPoint(self.viewport().width(), 0)).x()
            over = vp_right - sb.mapTo(self, QPoint(0, 0)).x()
            right -= max(0, over) + 3
        from PySide6.QtCore import QRect
        return QRect(right - self.X_W + 1, r.top(), self.X_W, r.height())

    def removable(self, row):
        it = self.item(row)
        return it is not None and it.data(Qt.UserRole) is not None

    def _x_at(self, pos):
        it = self.itemAt(pos)
        if it is None:
            return -1
        row = self.row(it)
        return row if self.removable(row) and self._x_rect(row).contains(pos) else -1

    def mouseMoveEvent(self, e):
        super().mouseMoveEvent(e)
        it = self.itemAt(e.position().toPoint())
        self._mouse = e.position().toPoint()
        self._set_hover(self.row(it) if it is not None else -1)
        over = self._x_at(e.position().toPoint()) >= 0
        self.viewport().setCursor(Qt.PointingHandCursor if over else Qt.ArrowCursor)

    def leaveEvent(self, e):
        super().leaveEvent(e)
        self._mouse = None
        self._set_hover(-1)

    def _pick_at(self, row):
        it = self.item(row) if row >= 0 else None
        i = it.data(Qt.UserRole) if it is not None else None
        return -1 if i is None else int(i)

    def _set_hover(self, row, tell=False):
        if row != self._hover or tell:
            self._hover = row
            self.viewport().update()
            self.rowHovered.emit(self._pick_at(row))

    def sync_hover(self):
        """The rows changed under a still mouse (a pick was taken out, the next one moved up): look again at
        which row it is over."""
        it = self.itemAt(self._mouse) if self._mouse is not None else None
        self._set_hover(self.row(it) if it is not None else -1, tell=True)

    def mousePressEvent(self, e):
        row = self._x_at(e.position().toPoint()) if e.button() == Qt.LeftButton else -1
        if row >= 0:
            self.removeRequested.emit(int(self.item(row).data(Qt.UserRole)))
            e.accept()
            return
        self.clicked.emit()
        it = self.itemAt(e.position().toPoint())
        if it is None or it.data(Qt.UserRole) is None:
            e.accept()                   # (not a pick: nothing to highlight in the list)
            return
        super().mousePressEvent(e)

    def event(self, e):
        # Delete / Backspace on a pick belong to this list, not the window's Delete shortcut
        if e.type() == QEvent.ShortcutOverride and e.key() in (Qt.Key_Delete, Qt.Key_Backspace):
            it = self.currentItem()
            if it is not None and it.data(Qt.UserRole) is not None:
                e.accept()
                return True
        return super().event(e)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Delete, Qt.Key_Backspace):
            it = self.currentItem()
            if it is not None and it.data(Qt.UserRole) is not None:
                self.removeRequested.emit(int(it.data(Qt.UserRole)))
                return
        if e.key() == Qt.Key_Space and not e.modifiers() & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier):
            if not e.isAutoRepeat():
                self.spacePressed.emit()     # Space empties the box, as in the view (not Qt's "select this row")
            e.accept()
            return
        super().keyPressEvent(e)


class _PickRowDelegate(QStyledItemDelegate):
    def paint(self, p, opt, index):
        o = QStyleOptionViewItem(opt)
        from PySide6.QtWidgets import QStyle
        if index.data(Qt.ForegroundRole) is not None and opt.state & QStyle.State_Selected:
            # a lost pick's red stays red when its row is selected (#111: it turned black). The app's stylesheet
            # sets a selected row's text colour, over any palette, so the row's selected look is drawn here and the
            # row itself as not selected, which keeps its own red.
            p.save()
            p.setRenderHint(p.RenderHint.Antialiasing)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(theme.SELECTED_ROW))
            p.drawRoundedRect(opt.rect, 3, 3)
            p.restore()
            o.state &= ~QStyle.State_Selected
        view = self.parent()
        if index.data(Qt.UserRole) is not None:
            o.rect.setRight(min(opt.rect.right(), view._x_rect(index.row()).left() - 1))   # the name stops short of the ×
        else:
            o.rect = opt.rect.adjusted(0, 0, -_PickList.X_W, 0)
        super().paint(p, o, index)
        view = self.parent()
        if index.data(Qt.UserRole) is None:
            return
        hover = view._hover == index.row()
        r = view._x_rect(index.row())
        from PySide6.QtCore import QPointF
        from PySide6.QtGui import QPen
        c = QColor(theme.ERROR) if hover else QColor("#9aa3ae")
        if not hover:
            c.setAlpha(150)
        pen = QPen(c, 1.6)
        pen.setCapStyle(Qt.RoundCap)
        p.save()
        p.setRenderHint(p.RenderHint.Antialiasing)
        p.setPen(pen)
        cx, cy, h = r.center().x() + 0.5, r.center().y() + 0.5, 3.6
        p.drawLine(QPointF(cx - h, cy - h), QPointF(cx + h, cy + h))
        p.drawLine(QPointF(cx + h, cy - h), QPointF(cx - h, cy + h))
        p.restore()


# Colours for "Colour each pick" (#112): clear of the parts' blue, the selection's yellow / orange and the red of a
# broken pick, and easy to tell apart
PICK_COLORS = ["#2ca02c", "#c2185b", "#7b3fe4", "#00a6a6", "#8c564b", "#e377c2", "#6b8e00", "#1565c0",
               "#ff7f0e", "#5d4037", "#00897b", "#9c27b0"]


def settings_only(params) -> dict:
    """A feature's settings without its picks (#163, #164): the numbers, words and switches — sizes, types, options —
    leaving out references to edges, faces, sketches and parts (dicts, and lists of them), and the way it points
    (a flip only makes sense for what it was set against)."""
    def plain(v):
        if isinstance(v, (bool, int, float, str)) or v is None:
            return True
        return isinstance(v, (list, tuple)) and all(isinstance(x, (bool, int, float, str)) for x in v)
    skip = {"flip", "flip2", "scope", "op"}
    return {k: copy.deepcopy(v) for k, v in params.items() if k not in skip and plain(v)}


def lock_icon(locked: bool):
    """A selection box's lock (#112): shut and black when locked, open and grey when not, so its state shows at a
    glance."""
    from PySide6.QtCore import QRectF, QPointF
    from PySide6.QtGui import QIcon, QPainter, QPainterPath, QPen, QPixmap
    icon_ = QIcon()
    for scale in (1, 2):
        pm = QPixmap(16 * scale, 16 * scale)
        pm.setDevicePixelRatio(scale)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        ink = QColor(theme.TEXT) if locked else QColor("#9aa3ae")
        p.setPen(QPen(ink, 1.6))
        p.setBrush(Qt.NoBrush)
        shackle = QPainterPath()
        if locked:
            shackle.moveTo(QPointF(5, 8))
            shackle.lineTo(QPointF(5, 5.5))
            shackle.arcTo(QRectF(5, 2, 6, 7), 180, -180)
            shackle.lineTo(QPointF(11, 8))
        else:                                        # swung open: its right leg up out of the body
            shackle.moveTo(QPointF(5, 8))
            shackle.lineTo(QPointF(5, 4.5))
            shackle.arcTo(QRectF(5, 1, 6, 7), 180, -180)
            shackle.lineTo(QPointF(11, 5.5))
        p.drawPath(shackle)
        p.setBrush(ink if locked else Qt.NoBrush)
        p.drawRoundedRect(QRectF(3, 8, 10, 7), 1.5, 1.5)
        p.end()
        icon_.addPixmap(pm)
    return icon_


def pick_color(i):
    """The colour of pick i in a box with "Colour each pick" on, as (r, g, b) in 0..1."""
    c = QColor(PICK_COLORS[i % len(PICK_COLORS)])
    return (c.redF(), c.greenF(), c.blueF())


class SelectionField(QFrame):
    """A list of picked items. With `number` each row also has a number box (`numbers[i]`: a float, an expression
    string, or None for "the default", which the box shows as `default_text()`); `number_parser(text)` reads
    a box. Another field can reuse this: map `items` and `numbers` in params_to_fields / fields_to_params."""
    activated = Signal(object)
    changed = Signal()
    number_changed = Signal()
    hovered = Signal(int)           # a number row (variable fillet): the pick whose row the mouse is over; -1: none
    pickHovered = Signal(object, int)   # (this box, the pick whose row the mouse is over; -1: none)
    colorsChanged = Signal(object)  # (this box) "Colour each pick" switched on or off
    AUTO_COLOR = set()              # the boxes (by key) with "Colour each pick" on, kept while FreeShape runs

    def __init__(self, key, label, want, multi=True, parent=None, number=False):
        super().__init__(parent)
        self.setObjectName("selField")
        self.key, self.want, self.multi = key, set(want), multi
        self.items: list = []
        self.number = number
        self.numbers: list = []
        self.number_parser = None
        self.default_text = lambda: ""
        self.locked = False         # #112: clicks in the view only add to the box (the × still takes picks out)
        self.broken = None          # callable(i) -> True when pick i's reference can't be found (set by the dialog)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 4, 6, 4)
        lay.setSpacing(2)
        top = QHBoxLayout()
        self.title = QLabel(label)
        self.title.setWordWrap(True)
        self.title.setStyleSheet("color:#4b5563;")
        top.addWidget(self.title, 1)
        self.lock_btn = QToolButton()
        self.lock_btn.setCheckable(True)
        self.lock_btn.toggled.connect(self.set_locked)
        self.lock_btn.setVisible(False)
        top.addWidget(self.lock_btn)
        self._show_lock()
        self.clear_btn = QToolButton()
        self.clear_btn.setText("✕")
        self.clear_btn.setToolTip(tr("Clear selections"))
        self.clear_btn.clicked.connect(self.clear)
        top.addWidget(self.clear_btn)
        lay.addLayout(top)
        self.list = _PickList()
        self.list.setFixedHeight(22)
        self.extra = 0              # extra height (px) the dialog has been dragged taller by
        self._base_h = 22
        # (the whole box lights up under the mouse, not just one row of it)
        self.list.setStyleSheet("QListWidget { background: transparent; } "
                                "QListWidget::item:hover { background: transparent; }")
        self.list.itemDoubleClicked.connect(self._remove_item)
        if number:
            self.list.setMouseTracking(True)
            self.list.itemEntered.connect(lambda it: self.hovered.emit(self.list.row(it)))
        self.list.removeRequested.connect(self.remove_at)
        self.list.clicked.connect(lambda: self.activated.emit(self))
        self.list.spacePressed.connect(self.clear)
        self.list.rowHovered.connect(lambda i: self.pickHovered.emit(self, i))
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(lambda pos: self._menu(self.list.mapToGlobal(pos)))
        lay.addWidget(self.list)
        self.setProperty("hover", "false")
        self.set_active(False)

    def mousePressEvent(self, e):
        if e.button() == Qt.RightButton and self.items:
            self._menu(e.globalPosition().toPoint())
            return
        self.activated.emit(self)

    # ---- #112: lock, and a colour for each pick
    def set_locked(self, on):
        """Locked: a click in the view on something already in the box leaves it there (with overlapping parts,
        clicking the same edge of the next part no longer takes out the first), so picks only go in. The × on a
        row, Delete and Clear still take them out."""
        self.locked = bool(on)
        if self.lock_btn.isChecked() != self.locked:
            self.lock_btn.setChecked(self.locked)
        self._show_lock()

    def _show_lock(self):
        b = self.lock_btn
        b.setText("")
        b.setIcon(lock_icon(self.locked))            # a plain padlock: black and shut, or grey and open
        b.setIconSize(QSize(16, 16))
        b.setToolTip(tr("Locked: clicks in the view only add to this box. Click to unlock") if self.locked else
                     tr("Lock: clicks in the view only add to this box, never take a pick out"))
        b.setStyleSheet("")

    @property
    def auto_color(self):
        return self.key in SelectionField.AUTO_COLOR

    def set_auto_color(self, on):
        """Give each pick its own colour, in its row and in the view, so you can see which is which."""
        if on:
            SelectionField.AUTO_COLOR.add(self.key)
        else:
            SelectionField.AUTO_COLOR.discard(self.key)
        self.colorsChanged.emit(self)

    def _menu(self, at):
        from PySide6.QtWidgets import QMenu
        m = QMenu(self)
        a = m.addAction(tr("Colour each pick"))
        a.setCheckable(True)
        a.setChecked(self.auto_color)
        a.triggered.connect(lambda on: self.set_auto_color(on))
        b = m.addAction(tr("Lock: only add picks"))
        b.setCheckable(True)
        b.setChecked(self.locked)
        b.triggered.connect(lambda on: self.set_locked(on))
        m.addSeparator()
        lost = self.lost_picks()
        r = m.addAction(tr("Remove lost picks") + (f" ({len(lost)})" if lost else ""))
        r.triggered.connect(self.remove_lost)
        r.setEnabled(bool(lost))
        c = m.addAction(tr("Clear selections"))
        c.triggered.connect(self.clear)
        c.setEnabled(bool(self.items))
        m.exec(at)

    def lost_picks(self) -> list:
        """The picks whose references can't be found any more (the bold red rows)."""
        if self.broken is None:
            return []
        out = []
        for i in range(len(self.items)):
            try:
                if self.broken(i):
                    out.append(i)
            except Exception:
                pass
        return out

    def remove_lost(self):
        """Right-click ▸ Remove lost picks (#111): take out every pick that can't be found, in one go."""
        lost = set(self.lost_picks())
        if lost:
            self.items = [it for i, it in enumerate(self.items) if i not in lost]
            self.changed.emit()

    def _swatch(self, i):
        from PySide6.QtGui import QIcon, QPixmap
        pm = QPixmap(10, 10)
        pm.fill(QColor(PICK_COLORS[i % len(PICK_COLORS)]))
        return QIcon(pm)

    def _restyle(self):
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()

    def enterEvent(self, e):
        super().enterEvent(e)
        self.setProperty("hover", "true")
        self._restyle()

    def leaveEvent(self, e):
        if self.number:
            self.hovered.emit(-1)
        super().leaveEvent(e)
        self.setProperty("hover", "false")
        self._restyle()

    def set_active(self, a):
        self.setProperty("active", "true" if a else "false")
        self._restyle()

    def refresh(self, doc, missing=()):
        self.list.clear()
        # Like Onshape: an empty box shows just what it's for (no "click to select" row, no ✕) — a click anywhere
        # in it makes it the box being picked for
        if self.list.isVisibleTo(self) != bool(self.items):
            self.list.setVisible(bool(self.items))
            self.layout().invalidate()
            self.updateGeometry()
            dlg = self.parentWidget()
            if dlg is not None and hasattr(dlg, "adjustSize"):
                QTimer.singleShot(0, dlg.adjustSize)          # the dialog grows / shrinks with the box
        self.clear_btn.setVisible(bool(self.items))
        self.lock_btn.setVisible(bool(self.items) and self.multi or self.locked)
        if not self.items:
            it = QListWidgetItem("")
            self.list.addItem(it)
        if self.number:
            self.numbers = (self.numbers + [None] * len(self.items))[:len(self.items)]
        for i, item in enumerate(self.items):
            label = item_label(doc, item)
            it = QListWidgetItem("" if self.number else label)
            if not self.number:
                it.setData(Qt.UserRole, i)                      # which pick the row is (its × removes it)
            gone = i in missing
            if not gone and self.broken is not None:
                try:
                    gone = bool(self.broken(i))
                except Exception:
                    gone = False
            if self.auto_color:
                it.setIcon(self._swatch(i))
            if gone:
                it.setForeground(QColor("#d93025"))
                f = it.font()
                f.setBold(True)
                it.setFont(f)
                it.setToolTip(tr("{label} — its reference could not be found. Click × to remove it").format(label=label))
            else:
                it.setToolTip(tr("Click × to remove {label}").format(label=label))
            self.list.addItem(it)
            if self.number:                                     # a number row has its own box and ✕ (a widget)
                self._number_row(it, i, label)
        # as tall as its rows really are (#100: it assumed 20 px rows, so the last one was cut off and a scrollbar
        # crowded the ×s with only five picks); up to 8 rows before it scrolls
        n = max(1, len(self.items))
        row_h = self.list.sizeHintForRow(0) if self.list.count() else 0
        row_h = row_h if row_h > 0 else 22
        self._base_h = min(8, n) * row_h + 2 * self.list.frameWidth() + 2
        self.list.setFixedHeight(self._base_h + self.extra)
        self.list.sync_hover()

    def _number_row(self, it, i, text):
        w = _RowWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(2, 0, 2, 0)
        h.addWidget(QLabel(f"{text} {i + 1}"), 1)
        ed = QLineEdit(self.default_text() if self.numbers[i] is None else _show(self.numbers[i]))
        ed.setFixedWidth(80)
        ed.setAlignment(Qt.AlignRight)
        ed.setToolTip(tr("Radius at this vertex. Expressions and variables work: '#r * 2'. "
                         "Empty means the default radius. The radius changes smoothly between vertices."))
        ed.textEdited.connect(lambda t, i=i, ed=ed: self._number_edited(i, ed, t))
        h.addWidget(ed)
        h.addWidget(self._remove_button(i))
        w.entered.connect(lambda i=i: (self.hovered.emit(i), self.pickHovered.emit(self, i)))
        it.setSizeHint(QSize(0, 28))
        self.list.setItemWidget(it, w)

    def _remove_button(self, i):
        """The \u2715 at the end of row i: removes that pick alone (the header's \u2715 clears them all)."""
        b = QToolButton()
        b.setObjectName("rowRemove")
        b.setText("\u2715")
        b.setToolTip(tr("Remove"))
        b.setAutoRaise(True)
        b.setFixedSize(18, 18)
        b.clicked.connect(lambda _=False, i=i: self._remove_row(i))
        return b

    def _remove_row(self, row):
        self.remove_at(row)

    def _number_edited(self, i, ed, txt):
        txt = txt.strip()
        v = None if not txt else (self.number_parser(txt) if self.number_parser else parse_number(txt))
        bad = bool(txt) and (v is None or v <= 0)
        ed.setProperty("invalid", "true" if bad else "false")
        ed.style().unpolish(ed)
        ed.style().polish(ed)
        if bad or i >= len(self.numbers):
            return
        self.numbers[i] = None if not txt else (txt if has_vars(txt) else v)
        self.number_changed.emit()

    def set_extra(self, px):
        self.extra = max(0, int(px))
        self.list.setFixedHeight(self._base_h + self.extra)
        self.layout().invalidate()          # Qt re-lays nested widgets lazily; the dialog needs the new size now
        self.updateGeometry()

    def _remove_item(self, it):
        i = it.data(Qt.UserRole)
        if i is None and self.number and self.items:
            i = self.list.row(it)                                # (a number row: its widget carries no index)
        if i is not None:
            self.remove_at(int(i))

    def remove_at(self, i):
        """Take one pick out of the box (its row's ×, Delete, or a double-click)."""
        if 0 <= i < len(self.items):
            self.items.pop(i)
            if i < len(self.numbers):
                self.numbers.pop(i)
            self.changed.emit()

    def clear(self):
        self.items = []
        self.numbers = []
        self.activated.emit(self)           # an emptied field is the one the next click is meant for
        self.changed.emit()

    def has(self, item):
        return any(_same(ex, item) for ex in self.items)

    def toggle(self, item):
        kind, ref = item
        if kind == "edges":
            self.toggle_face(ref)
            return
        for i, ex in enumerate(self.items):
            if _same(ex, item):
                if self.number:             # a picked vertex already listed selects its row; its ✕ removes it
                    self.list.setCurrentRow(i)
                    return
                if self.locked:
                    return                       # (locked: what's in stays in)
                self.items.pop(i)
                self.changed.emit()
                return
        if not self.multi:
            self.items = []
        self.items.append(item)
        if self.number:
            self.numbers = (self.numbers + [None] * len(self.items))[:len(self.items)]
        self.changed.emit()

    def toggle_face(self, refs):
        """A face clicked in an edges box (Fillet, Chamfer; sheet metal's Flange, Hem and Jog) stands for all its
        edges, as in Onshape: if the box has every one of them already, the click takes them out; otherwise it adds
        the ones it hasn't got and leaves the rest. (#109: each edge used to be toggled on its own, so a click on a
        face whose edges were partly picked took the picked ones out and put the others in.)"""
        have = [{i for i, ex in enumerate(self.items) if _same(ex, ("edge", r))} for r in refs]
        if refs and all(have) and self.locked:
            return
        if refs and all(have):
            gone = set().union(*have)
            self.items = [it for i, it in enumerate(self.items) if i not in gone]
        else:
            for r, h in zip(refs, have):
                # an edge the box has at this place under another name (the face grew, so its edges were renamed):
                # the click's own reference replaces the old one, which no longer finds the edge
                for i in h:
                    old = self.items[i][1]
                    if isinstance(old, dict) and isinstance(r, dict) and r.get("name") \
                            and old.get("name") != r.get("name"):
                        self.items[i] = ("edge", r)
            self.items += [("edge", r) for r, h in zip(refs, have) if not h]
        self.changed.emit()


class GuideListField(SelectionField):
    """A selection list where one pick is one entry, shown as a numbered row with move-up, move-down and remove
    buttons. A loft's guides use it (`guides`: one inner list of references per entry); the Boundary surface's U
    and V lists can reuse it. `items` holds (kind, ref) as for any field; an entry that stands for several
    references (a saved guide of more than one path piece) is ("group", [refs]) and is kept as it is."""

    def __init__(self, key, label, want, multi=True, parent=None, number=False):
        super().__init__(key, label, want, True, parent, False)
        self.list.itemDoubleClicked.disconnect()
        self.list.setToolTip(tr("Each pick is one entry. Use the arrows to reorder and \u2715 to remove."))

    def move(self, row, delta):
        """Move an entry up (delta -1) or down (+1); False when it is already at that end."""
        new = row + delta
        if not (0 <= row < len(self.items) and 0 <= new < len(self.items)):
            return False
        self.items[row], self.items[new] = self.items[new], self.items[row]
        self.changed.emit()
        return True

    def _row_label(self, doc, item, i):
        kind, ref = item
        what = tr("{n} pieces").format(n=len(ref)) if kind == "group" else item_label(doc, item)
        return f"{i + 1}. {what}"

    def refresh(self, doc, missing=()):
        self.list.clear()
        if not self.items:
            it = QListWidgetItem(tr("Click to select") if self.property("active") == "true" else "—")
            it.setForeground(QColor("#8a94a3"))
            self.list.addItem(it)
        for i, item in enumerate(self.items):
            it = QListWidgetItem("")
            self.list.addItem(it)
            w = _RowWidget()
            h = QHBoxLayout(w)
            h.setContentsMargins(2, 0, 2, 0)
            lab = QLabel(self._row_label(doc, item, i))
            if i in missing:
                lab.setStyleSheet("color:#d93025;")
            h.addWidget(lab, 1)
            for text, tip, fn, on in (("\u25b2", N_("Move up"), lambda i=i: self.move(i, -1), i > 0),
                                      ("\u25bc", N_("Move down"), lambda i=i: self.move(i, 1), i < len(self.items) - 1),
                                      ("\u2715", N_("Remove"), lambda i=i: self._remove_row(i), True)):
                b = QToolButton()
                b.setText(text)
                b.setToolTip(tr(tip))
                b.setEnabled(on)
                b.clicked.connect(lambda _=False, fn=fn: fn())
                h.addWidget(b)
            it.setSizeHint(QSize(0, 28))
            self.list.setItemWidget(it, w)
        self._base_h = min(6, max(1, len(self.items))) * 28 + 4
        self.list.setFixedHeight(self._base_h + self.extra)


def fillet_vertex_ends(state, edge_refs):
    """Positions of the vertices a variable fillet of these edges can set a radius at: the ends of the edges and of
    the edges tangent to them that the fillet pulls into the contour. [] when the edges do not resolve."""
    from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
    out = []
    try:
        for pid, es in F._group_by_part(state, edge_refs, "edge").items():
            mk = BRepFilletAPI_MakeFillet(state.parts[pid].shape)
            for e in es:
                mk.Add(e)
            for ic in range(1, mk.NbContours() + 1):
                out += [K._vertex_xyz(v) for v in K._contour_vertices(mk, ic)]
    except Exception:
        return []
    return out




# ---------------------------------------------------------------------- Qt pieces of the schema rows
# (the schemas themselves live in freeshape/dialog_schema.py, which the browser client shares)

def _flip_look(b):
    """An arrow button's icon and tip for its state."""
    on = b.isChecked()
    b.setIcon(icon("dir_flipped" if on else "dir_normal"))
    b.setToolTip((tr("{label}: flipped — click to flip (or click the arrow in the view)") if on else
                  tr("{label}: not flipped — click to flip (or click the arrow in the view)"))
                 .format(label=b.property("flip_label")))


def _translated(spec):
    """A row's spec with what it says in the interface's language (the specs themselves, plugins' too, are kept as
    written). Options made while the dialog is open come translated."""
    out = dict(spec)
    for k in ("label", "placeholder"):
        if out.get(k):
            out[k] = tr(out[k])
    if isinstance(out.get("options"), (list, tuple)):
        out["options"] = [(v, tr(lab)) for v, lab in out["options"]]
    return out


class _SegmentRow(QWidget):
    """Button row with set_value, so code can change the choice like a combo box."""

    def set_value(self, value):
        for b in self.buttons:
            b.setChecked(b.property("value") == value)

# ---------------------------------------------------------------------- the dialog

class PreviewSlider(QWidget):
    """The Preview slider at the foot of a feature's dialog (#94), as Onshape's: how the view shows the feature, from
    the model before it (left end) to the model after it (right end). Each feature's dialog starts it in the middle:
    the feature's result see-through over the parts as they were before it. Double-click it to put it back there."""
    STEPS = 100

    def __init__(self, main):
        super().__init__()
        self.main = main
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 2, 0, 0)
        h.setSpacing(6)
        name = QLabel(tr("Preview"))
        name.setStyleSheet("color:#4b5563;")          # (colours from theme.INLINE_MAP: readable in the dark theme)
        h.addWidget(name)
        self.before, self.after = QLabel(tr("Before")), QLabel(tr("After"))
        for lab in (self.before, self.after):
            lab.setStyleSheet("color:#6a737d; font-size:11px;")
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, self.STEPS)
        self.slider.setSingleStep(5)
        self.slider.setPageStep(25)
        self.slider.setTickPosition(QSlider.TicksBelow)
        self.slider.setTickInterval(self.STEPS // 2)
        main.viewport.set_preview_mix(main.viewport.DEFAULT_PREVIEW_MIX)
        self.slider.setValue(round(main.viewport.preview_mix * self.STEPS))
        self.slider.setToolTip(tr("Slide left to see the model before this feature, right to see it after "
                               "(double-click: back to the middle)"))
        self.slider.setAccessibleName(tr("Preview, from before this feature to after it"))
        self.slider.valueChanged.connect(self._moved)
        self.slider.installEventFilter(self)
        h.addWidget(self.before)
        h.addWidget(self.slider, 1)
        h.addWidget(self.after)

    def _moved(self, v):
        self.main.viewport.set_preview_mix(v / self.STEPS)

    def reset(self):
        self.slider.setValue(round(self.main.viewport.DEFAULT_PREVIEW_MIX * self.STEPS))

    def eventFilter(self, obj, e):
        if obj is self.slider and e.type() == QEvent.MouseButtonDblClick:
            self.reset()
            return True
        return False


class _OnResize(QObject):
    """Calls `fn` when `widget` changes size; it goes when `owner` does."""

    def __init__(self, widget, fn, owner):
        super().__init__(owner)
        self._fn = fn
        widget.installEventFilter(self)

    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.Resize:
            try:
                self._fn()
            except RuntimeError:                    # (the dialog has gone)
                obj.removeEventFilter(self)
        return False


class _ResizableFrame(QFrame):
    """A floating panel over the viewport that can be resized by dragging its right edge, bottom edge or
    bottom-right corner. Extra height goes to the selection lists (see adjustSize); the width is remembered
    for the next dialog."""
    GRIP = 9                    # px inside the edge that grabs the resize
    _remembered_width: dict = {}

    def _init_resizable(self, default_width, min_width=240):
        self._w = self._remembered_width.get(type(self).__name__, default_width)
        self._min_w = min_width
        self._user_h = 0
        self._rz = None
        self.setMouseTracking(True)
        self.setFixedWidth(self._w)

    def _widen_for_ticks(self):
        """Unless you've set a width by dragging: wide enough for the longest tick box (their text can't wrap)."""
        if type(self).__name__ not in self._remembered_width:
            m = self.layout().contentsMargins()
            need = max((cb.sizeHint().width() for cb in self.findChildren(QCheckBox)), default=0)
            self._w = max(self._w, min(500, need + m.left() + m.right() + 2))
            self.setFixedWidth(self._w)

    def _fit(self):
        lay = self.layout()
        sc = getattr(self, "_scroll", None)
        if sc is not None:
            # the settings at their full height, unless that runs the dialog past the bottom of the view: then as
            # much as fits, and they scroll (#166). (A scroll area's own idea of its height stops at about 24
            # lines, so it's set here.)
            bl = self._body.layout()
            bl.invalidate()
            bl.activate()
            need = self._body.sizeHint().height()
            sc.setFixedHeight(max(need, 1))
            if lay is not None:
                lay.invalidate()
                lay.activate()
            QFrame.adjustSize(self)
            par = self.parentWidget()
            if par is not None:
                room = par.height() - max(self.y(), 0) - 12
                over = self.height() - room
                if over > 0:
                    sc.setFixedHeight(max(60, need - over))
        if lay is not None:
            lay.invalidate()
            lay.activate()
        QFrame.adjustSize(self)

    def _refit_on_resize(self):
        """Fit to the view again when it changes size (a window made smaller: the settings start to scroll)."""
        par = self.parentWidget()
        if par is None or getattr(self, "_refitter", None) is not None:
            return
        self._refitter = _OnResize(par, self.adjustSize, self)

    def adjustSize(self):
        fields = getattr(self, "fields", {})
        for f in fields.values():
            f.set_extra(0)
        self._fit()
        if self._user_h > self.height():
            vis = [f for f in fields.values() if f.isVisibleTo(self)]
            if vis:
                extra = (self._user_h - self.height()) // len(vis)
                for f in vis:
                    f.set_extra(extra)
                self._fit()

    def _grip_at(self, pos):
        return pos.x() >= self.width() - self.GRIP, pos.y() >= self.height() - self.GRIP

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            right, bottom = self._grip_at(e.position())
            if right or bottom:
                self._rz = (right, bottom, e.globalPosition(), self.width(), self.height())
                e.accept()
                return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._rz is not None:
            right, bottom, g0, w0, h0 = self._rz
            d = e.globalPosition() - g0
            par = self.parentWidget()
            if right:
                maxw = max(self._min_w, (par.width() - self.x() - 12) if par else 4000)
                self._w = int(max(self._min_w, min(maxw, w0 + d.x())))
                self.setFixedWidth(self._w)
            if bottom:
                maxh = max(120, (par.height() - self.y() - 12) if par else 4000)
                self._user_h = int(max(0, min(maxh, h0 + d.y())))
            self.adjustSize()
            e.accept()
            return
        right, bottom = self._grip_at(e.position())
        self.setCursor(Qt.SizeFDiagCursor if (right and bottom) else Qt.SizeHorCursor if right
                       else Qt.SizeVerCursor if bottom else Qt.ArrowCursor)
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if self._rz is not None:
            self._rz = None
            self._remembered_width[type(self).__name__] = self._w
            e.accept()
            return
        super().mouseReleaseEvent(e)

    def leaveEvent(self, e):
        if self._rz is None:
            self.unsetCursor()
        super().leaveEvent(e)


class FeatureDialog(_ResizableFrame):
    accepted = Signal()
    rejected = Signal()

    def __init__(self, main, feature, is_new, index, preselection=()):
        super().__init__(main.viewport)
        self.setObjectName("featureDialog")
        self._init_resizable(300)
        self.fields: dict = {}
        self.main = main
        self.doc = main.doc
        self.feature = copy.deepcopy(feature)
        self.ftype = feature["type"]
        self.is_new = is_new
        self.index = index
        self.base_state = self.doc.state_before(index)
        # settings added in later versions get their defaults when an older feature is edited
        try:
            from ..features import default_params
            for k_, v_ in default_params(self.ftype, self.base_state).items():
                self.feature["params"].setdefault(k_, v_)
        except Exception:
            pass
        if self.ftype == "loft":
            _loft_unfold(self.feature["params"])
            if F.front_kind(self.feature):
                self.feature["params"]["guides_on"] = True       # the V list is always there: _loft_fold keeps it
        if self.ftype in ("circular_pattern", "revolve", "move"):
            p_ = self.feature["params"]
            ax = p_.get("axis") or {}
            if is_new and self.ftype == "circular_pattern":
                p_["axis"], p_["axis_std"] = {}, ""      # ask for an axis rather than quietly turn about world Z
            elif not is_new and ax.get("kind") in ("std", "mate_connector"):
                # show the one it was saved with (or the new mate connector made in it)
                p_["axis_std"] = NEW_MC if "inline" in ax else (ax.get("name") or ax.get("fid"))
        self.schema = SCHEMAS.get(F.front_kind(self.feature) or self.ftype, [])
        if self.ftype.startswith("plugin:"):
            from .. import plugins
            self.schema = plugins.dialog_schema(self.ftype)
        self.fields: dict[str, SelectionField] = {}
        self.widgets = {}
        self._field_errors = {}          # param key -> why the number typed in its box can't be used
        self._info_rows = []
        self.rows = []
        self._folded = set()             # the groups (#166) folded away
        self.active_field = None
        self._mc_hover = None                            # (the face / edge / vertex under the mouse, its places)
        self._mc_lock = False
        if self._mc_on():                                 # Shift steps to the next point on the face
            QApplication.instance().installEventFilter(self)
            main.viewport.hoverChanged.connect(self._mc_hovered)
        self._op_chosen = not is_new     # New / Add follow what the shape touches until you pick one yourself
        self._auto_busy = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._do_preview)
        sh = QGraphicsDropShadowEffect(self)
        sh.setBlurRadius(18)
        sh.setOffset(0, 3)
        sh.setColor(QColor(0, 0, 0, 60))
        self.setGraphicsEffect(sh)
        self._build()
        self._widen_for_ticks()
        if is_new and self.ftype == "hole":
            # with parts hidden, a new hole drills the ones you can see (#80) — the box shows which, and a hidden
            # part can be added to it. (Otherwise none picked: all of them, as before.)
            hidden = getattr(self.doc, "hidden_parts", set()) or set()
            seen = [pid for pid, pt in self.base_state.parts.items() if pid not in hidden and K.faces(pt.shape)]
            if seen and any(pid in hidden for pid in self.base_state.parts):
                self.feature["params"]["scope"] = seen
        # initial field contents from params, then from the preselection
        for k, items in params_to_fields(self.ftype, self.feature["params"]).items():
            if k in self.fields:
                self.fields[k].items = list(items)
            elif k.endswith("_numbers") and k[:-8] in self.fields:
                self.fields[k[:-8]].numbers = list(items)
        if is_new and preselection:
            self._apply_preselection(preselection)
            if self.ftype == "measure_value":
                self._prefill_measure()
        if is_new and self.ftype == "measure_value":
            pr = self.feature["params"]
            if pr.get("mtype") == "fixed_length" and pr.get("unit", "mm") == "mm" and U.unit() != "mm":
                pr["unit"] = U.unit()                   # a new Length is in the document's unit
                self._show_value("unit", pr["unit"])
            base, n, taken = pr.get("name") or "v", 1, set(self.base_state.vars)
            while pr.get("name") in taken:                  # v, v2, v3 … — never overwrite a #variable
                n += 1
                pr["name"] = f"{base}{n}"
            self._show_value("name", pr["name"])
        if self.ftype in ("extrude", "revolve", "sweep") and \
                self.feature["params"].get("creation", "solid") != "solid":
            # a Thin / Surface feature (e.g. made in 2.1) whose regions sit in the hidden faces box: show them as
            # outlines in the curves box instead — the same geometry
            self._move_profiles_for("solid", self.feature["params"]["creation"])
            fields_to_params(self.ftype, {k: f.items for k, f in self.fields.items()}, self.feature["params"])
        if self.ftype == "rib" and is_new:
            self._default_rib_part()
        if self.ftype == "mate_connector":       # hover a face or edge: the same snap points the Assembly offers
            main.viewport.snap_provider = self.snap_candidates
        # only boxes the current choices show (not hidden "Up to" / feature ones, nor ones in a folded group)
        cands = [f for f in self.fields.values() if self._field_shown(f)]
        first = next((f for f in cands if not f.items), None) or next(iter(cands), None)
        if first:
            self.activate(first)
        self._sync_visibility()
        self.schedule_preview()
        self.move(12, 12)
        self.adjustSize()
        self._refit_on_resize()
        self.show()

    # ------------------------------------------------------------------ ui
    def _build(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 10)
        lay.setSpacing(6)
        head = QHBoxLayout()
        ic = QLabel()
        ic.setPixmap(icon(F.door_kind(self.feature)).pixmap(20, 20))
        head.addWidget(ic)
        self.title = QLineEdit(self.feature["name"])
        self.title.setStyleSheet("QLineEdit { border: none; font-weight: 700; background: transparent; }"
                                 "QLineEdit:focus { border: 1px solid #1f6fd1; background: white; }")
        head.addWidget(self.title, 1)
        ok = dialog_button(QToolButton(), "ok")
        ok.setToolTip(tr("Accept (Enter)"))
        ok.clicked.connect(self.accept)
        self.ok_button = ok
        cancel = dialog_button(QToolButton(), "cancel")
        cancel.setToolTip(tr("Cancel (Esc)"))
        cancel.clicked.connect(self.reject)
        head.addWidget(ok)
        head.addWidget(cancel)
        lay.addLayout(head)
        line = QFrame()
        line.setFrameShape(QFrame.HLine)
        line.setStyleSheet("color:#e3e6ea;")
        lay.addWidget(line)
        p = self.feature["params"]
        # the settings scroll when the dialog would run off the bottom of the view (#166: a plugin feature with
        # twenty settings on a small screen); the title, the message and the Preview slider stay put
        from PySide6.QtWidgets import QScrollArea
        self._body = QWidget()
        body = QVBoxLayout(self._body)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(6)
        self._scroll = QScrollArea()
        self._scroll.setWidget(self._body)
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet("QScrollArea { background: transparent; } "
                                   "QScrollArea > QWidget > QWidget { background: transparent; }")
        lay.addWidget(self._scroll)
        self._inline = []                                 # (flip spec, its arrow button) sitting in another row
        inline = {s["inline"]: s for s in self.schema if s["t"] == "flip" and s.get("inline")}
        for spec in self.schema:
            if spec["t"] == "flip" and spec.get("inline"):
                continue                                  # made with the row it sits in
            w = self._make_row(spec, p)
            if w is not None:
                body.addWidget(w)
                self.rows.append((spec, w))
                fs = inline.get(spec.get("key"))
                if fs is not None and w.layout() is not None:
                    btn = self._flip_button(fs, p)
                    w.layout().addWidget(btn)
                    self._inline.append((fs, btn))
        if self.ftype == "canvas":                       # I12.4
            self._add_calibrate(lay)
        self.err = QLabel("")
        self.err.setObjectName("dialogError")
        self.err.setWordWrap(True)
        self.err.hide()
        lay.addWidget(self.err)
        # "Create #name = …": shown when a box uses a variable that doesn't exist yet (Enter does it too)
        self._create_offer = None
        self.create_btn = QToolButton()
        self.create_btn.setObjectName("createVariable")
        self.create_btn.setCursor(Qt.PointingHandCursor)
        self.create_btn.setStyleSheet("QToolButton#createVariable { color: #1f6fd1; font-weight: 600; border: 1px "
                                      "solid #9cc3f0; border-radius: 4px; padding: 3px 8px; background: #eef5fd; }")
        self.create_btn.clicked.connect(self._do_create)
        self.create_btn.hide()
        lay.addWidget(self.create_btn)
        # the Preview slider, from the model before the feature to after it (#94)
        line = QFrame()
        line.setFrameShape(QFrame.HLine)
        line.setStyleSheet("color:#e3e6ea;")
        lay.addWidget(line)
        self.preview_slider = PreviewSlider(self.main)
        lay.addWidget(self.preview_slider)

    def _add_calibrate(self, lay):
        """Canvas: the Calibrate button and its two checkboxes (I12.4), as FreeCAD's task panel has them."""
        btn = QPushButton(tr("Calibrate"))
        btn.setObjectName("calibrateButton")
        btn.setToolTip(tr("Click the two ends of a distance you know on the image, then type its real length"))
        btn.clicked.connect(self.start_calibrate)
        self.calibrate_button = btn
        lay.addWidget(btn)
        self.calibrate_centre = QCheckBox(tr("Centre on midpoint"))
        self.calibrate_centre.setToolTip(tr("Move the image so the middle of the line stays where it is"))
        self.calibrate_snap = QCheckBox(tr("Snap rotation to line"))
        self.calibrate_snap.setToolTip(tr("Turn the image so the line lies along an axis"))
        for cb in (self.calibrate_centre, self.calibrate_snap):
            cb.setChecked(False)
            lay.addWidget(cb)

    def start_calibrate(self):
        """Put the 3D view in its two-click mode on this canvas (calibrate_mode.CalibrateMode)."""
        from .calibrate_mode import CalibrateMode
        vp = self.main.viewport
        self._timer.stop()
        self._do_preview()                               # the view holds this canvas as the dialog has it now
        if not any(c["id"] == self.feature["id"] for c in vp.canvases):
            self.main.status.showMessage(tr("The canvas is not shown yet: fix what the dialog reports first"), 5000)
            return
        vp.start_calibrating(CalibrateMode(
            vp, self.feature["id"], self.apply_calibration, lambda: self.main.status.showMessage(tr("Calibrate cancelled"), 3000),
            variables=self.base_state.vars, say=lambda t: self.main.status.showMessage(t, 0)))
        self.main.status.showMessage(tr("Click one end of a distance you know on the image"), 0)

    def apply_calibration(self, p0, p1, distance):
        """Scale (and with the checkboxes move and turn) the canvas in this dialog so the line p0 -> p1 measures
        `distance` mm: freeshape.canvas_calibrate.calibrate on the dialog's params, the same call the served dialog
        makes. Nothing is committed: accepting the dialog is the one undo step. Returns True when it was applied."""
        from .. import canvas_calibrate as CC
        p = self.feature["params"]
        have = {}
        for key in ("width", "height", "x", "y", "rotation"):
            raw = p.get(key)
            have[key] = parse_number(raw, angle=key == "rotation", variables=self.base_state.vars) \
                if raw is not None else None
        try:
            got = CC.calibrate(dict(p, **have), p0, p1, distance, self.calibrate_centre.isChecked(),
                               self.calibrate_snap.isChecked())
        except CC.CalibrateError as e:
            self.main.status.showMessage(str(e), 6000)
            return False
        for key in ("width", "height", "x", "y", "rotation"):
            if got[key] != have[key]:
                p[key] = got[key]
                if key in self.widgets:
                    self.widgets[key].setText(_show(got[key]))
                    self.widgets[key].setProperty("invalid", "false")
        self._sync_visibility()
        self.schedule_preview()
        self.main.status.showMessage(tr("Calibrated"), 3000)
        return True

    def _make_row(self, spec, p):
        written = spec
        spec = _translated(spec)
        t = spec["t"]
        if t == "ops":
            w = _SegmentRow()
            w.buttons = []
            h = QHBoxLayout(w)
            h.setContentsMargins(0, 0, 0, 0)
            h.setSpacing(0)
            grp = QButtonGroup(w)
            cur = p.get(spec["key"], spec.get("default"))
            for val, lab in spec["options"]:
                b = QToolButton()
                b.setObjectName("segment")
                b.setText(lab)
                b.setProperty("value", val)
                b.setCheckable(True)
                b.setChecked(cur == val)
                b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
                b.clicked.connect(lambda _=False, v=val: self._set(spec["key"], v))
                grp.addButton(b)
                h.addWidget(b)
                w.buttons.append(b)
            if spec["key"] != "op":
                self.widgets[spec["key"]] = w
            return w
        if t == "group":                                  # a heading that folds its settings away (#166)
            return self._group_heading(spec, written["label"])
        if t == "split_tools":
            box = QWidget()
            v = QVBoxLayout(box)
            v.setContentsMargins(0, 0, 0, 0)
            v.setSpacing(2)
            self._split_box, self._split_sig = box, None
            return box
        if t == "fill_rows":
            box = QWidget()
            v = QVBoxLayout(box)
            v.setContentsMargins(0, 0, 0, 0)
            v.setSpacing(2)
            self._fill_box, self._fill_sig = box, None
            return box
        if t == "button":
            row = QWidget()
            h = QHBoxLayout(row)
            h.setContentsMargins(0, 0, 0, 0)
            b = QPushButton(spec["label"])
            b.clicked.connect(lambda _=False, fn=spec["on"], a=tuple(spec.get("args", ())): getattr(self, fn)(*a))
            h.addWidget(b)
            h.addStretch(1)
            self.widgets[spec["key"]] = b
            return row
        if t == "widget":                                 # a row the feature draws itself (Frame's profile picture)
            w = spec["make"](self)
            self.widgets[spec["key"]] = w
            return w
        if t == "info":
            lab = QLabel("")
            lab.setWordWrap(True)
            lab.setStyleSheet("color:#2e9e44; font-weight:600;")
            self.widgets[spec["key"]] = lab
            self._info_rows.append((spec, lab))
            return lab
        if t == "sel":
            f = (GuideListField if spec.get("list") else SelectionField)(
                spec["key"], spec["label"], spec["want"], spec["multi"], number=spec.get("number", False))
            f.activated.connect(self.activate)
            f.changed.connect(self._fields_changed)
            if spec.get("tip"):
                f.setToolTip(spec["tip"])
            if f.number:
                f.number_parser = lambda t: parse_number(t, variables=self.base_state.vars)
                f.default_text = lambda: _show(self.feature["params"].get("radius", 0))
                f.number_changed.connect(self._numbers_changed)
                f.hovered.connect(self._hover_row)
            f.pickHovered.connect(self._row_hovered)
            f.broken = lambda i, fl=f: 0 <= i < len(fl.items) and not item_found(self.base_state, fl.items[i])
            f.colorsChanged.connect(self._field_colors_changed)
            self.fields[spec["key"]] = f
            return f
        if t == "derived_tabs":
            return self._make_derived_tabs(spec, p)
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        if t == "flip":                                   # an arrow button on a row of its own
            lab = QLabel(spec["label"])
            lab.setWordWrap(True)
            lab.setStyleSheet("color:#4b5563;")
            h.addWidget(lab, 1)
            h.addWidget(self._flip_button(spec, p))
            return row
        if t == "check":
            cb = QCheckBox(spec["label"])
            cb.setChecked(bool(p.get(spec["key"], spec.get("default"))))     # absent: the row's default (draft2)
            cb.toggled.connect(lambda v, k=spec["key"]: self._set(k, v))
            h.addWidget(cb)
            self.widgets[spec["key"]] = cb
            return row
        lab = QLabel(spec["label"])
        lab.setWordWrap(True)                             # (a long one goes on two lines rather than being cut off)
        lab.setStyleSheet("color:#4b5563;")
        h.addWidget(lab, 1)
        if t == "num":
            unit = spec["unit"]
            if unit == "mm" and not spec.get("dims"):      # a length: shown and typed in the document's unit
                self.__dict__.setdefault("_len_keys", set()).add(spec["key"])
                unit = U.unit()
            ed = QLineEdit(self._num_text(spec["key"], p.get(spec["key"], 0)))
            ed.setFixedWidth(110)
            ed.setAlignment(Qt.AlignRight)
            select_on_click(ed)                 # a click takes the whole value, to type over it (Onshape)
            if unit:
                ed.setPlaceholderText(unit)
                ed.setToolTip(tr("Value in {unit}. Expressions, units and variables work: '25/2', '1 in', '25 mm', "
                              "'#wall * 2'.").format(unit=unit))

            want = spec.get("dims") or ("length" if spec["key"] in self.__dict__.get("_len_keys", ()) else
                                        {"deg": "angle", "": "number"}.get(unit, "any"))

            def done(ed=ed, k=spec["key"], unit=unit, mn=spec.get("min"), whole=bool(spec.get("int")),
                     label=spec.get("label", ""), want=want, signed=spec.get("signed"), mx=spec.get("max")):
                txt = ed.text()
                if k in self.__dict__.get("_len_keys", ()):     # bare numbers are in the document's unit
                    txt = with_unit(txt, U.unit(), getattr(self.base_state, "var_kinds", {}))
                why = self._number_problem(txt, want, unit, mn, mx, signed)
                ed.setProperty("invalid", "true" if why else "false")
                ed.style().unpolish(ed)
                ed.style().polish(ed)
                ed.setToolTip(why or "")
                if why:
                    # keep what was typed and say why — never quietly fall back to the old value
                    self._field_errors[k] = f"{label.split('(')[0].strip()}: {why}"
                    self._show_field_errors()
                    # an unknown #name: offer to make it, just before this feature, with the value the box had
                    from .varcomplete import missing_variable
                    name = missing_variable(txt, self.base_state.vars)
                    kind = want if want in ("length", "angle", "number") else "any"
                    self._offer_create(k, name, kind, ed, done) if name else self._offer_create(k, None)
                    return
                self._field_errors.pop(k, None)
                self._offer_create(k, None)
                v = parse_number(txt, angle=(unit == "deg"), variables=self.base_state.vars)
                if has_vars(txt):
                    self._set(k, txt.strip())        # keep the expression so it follows the variable
                else:
                    self._set(k, int(round(v)) if k in ("count", "count2") or whole else v)
            self.widgets[spec["key"]] = ed
            from .varcomplete import attach
            attach(ed, lambda: self.base_state.vars, lambda: getattr(self.base_state, "var_kinds", {}))
            ed.textEdited.connect(lambda _t, f=done: f())
            mn = spec.get("min")
            _WheelSteps(ed, done, whole=spec["key"] in ("count", "count2") or bool(spec.get("int")),
                        minimum=(1 if spec["key"] in ("count", "count2") else mn))
            ed.editingFinished.connect(
                lambda ed=ed, k=spec["key"]: None if k in self._field_errors
                else ed.setText(self._num_text(k, self.feature["params"].get(k, 0))))
            h.addWidget(ed)
            if unit:
                u = QLabel(unit)
                u.setStyleSheet("color:#8a94a3;")
                u.setFixedWidth(24)
                h.addWidget(u)
            return row
        if t == "text":
            ed = QLineEdit(str(p.get(spec["key"], "")))
            ed.setPlaceholderText(spec.get("placeholder", ""))
            ed.setFixedWidth(150)
            self.widgets[spec["key"]] = ed
            if spec.get("expr"):
                select_on_click(ed)
                from .varcomplete import attach
                attach(ed, lambda: self.base_state.vars, lambda: getattr(self.base_state, "var_kinds", {}))

            def text_done(_t=None, ed=ed, k=spec["key"], is_expr=spec.get("expr")):
                txt = ed.text().strip()
                bad = False
                if is_expr:
                    bad = parse_number(txt, variables=self.base_state.vars) is None
                ed.setProperty("invalid", "true" if bad else "false")
                ed.style().unpolish(ed)
                ed.style().polish(ed)
                self._set(k, txt)
            ed.textEdited.connect(text_done)
            h.addWidget(ed)
            return row
        if t == "choice":
            cb = QComboBox()
            opts = spec["options"](self) if callable(spec["options"]) else spec["options"]
            for val, lab2 in opts:
                cb.addItem(lab2, val)
            idx = max(0, cb.findData(p.get(spec["key"], opts[0][0])))
            cb.setCurrentIndex(idx)
            cb.currentIndexChanged.connect(lambda i, cb=cb, k=spec["key"]: self._set(k, cb.itemData(i)))
            h.addWidget(cb)
            self.widgets[spec["key"]] = cb
            return row
        if t == "sketch_choice":
            cb = QComboBox()
            cb.addItem(tr("— none —"), None)
            for fid, sr in self.base_state.sketches.items():
                f = self.doc.feature(fid)
                if f and any(e["type"] in ("point", "circle") for e in sr.sketch.entities.values()):
                    cb.addItem(f["name"], fid)
            if self.is_new and p.get(spec["key"]) is None:
                # #79: only a sketch you selected (in the feature list) is taken — never just the latest one
                try:
                    chosen = [fid for fid in self.main.left.features.selected_feature_ids()
                              if cb.findData(fid) > 0]
                except Exception:
                    chosen = []
                if chosen:
                    p[spec["key"]] = chosen[-1]
                    self._default_hole_size(p)
            cb.setCurrentIndex(max(0, cb.findData(p.get(spec["key"]))))
            cb.currentIndexChanged.connect(lambda i, cb=cb, k=spec["key"]: self._choose_sketch(cb.itemData(i)))
            cb.setToolTip(tr("Holes go at this sketch's points and circle centres. You can also just click the sketch."))
            self._sketch_cb = cb
            h.addWidget(cb)
            return row
        if t == "owner_part":
            cb = QComboBox()
            cb.addItem(OWNER_PICK if (p.get("ref") or {}).get("origin") else OWNER_SAME, None)
            for pid, part in self.base_state.parts.items():
                cb.addItem(getattr(part, "name", pid), pid)
            for sid in self.base_state.sketches:          # a sketch can own the origin connector too (I1.6)
                sf = self.doc.feature(sid)
                cb.addItem(tr("{name} (sketch)").format(name=sf['name'] if sf else sid), sid)
            cb.setCurrentIndex(max(0, cb.findData(p.get(spec["key"]))))
            cb.currentIndexChanged.connect(lambda i, cb=cb, k=spec["key"]: self._set(k, cb.itemData(i)))
            cb.setToolTip(tr("The part or sketch the connector belongs to: Assemblies mate it as that part's or "
                          "sketch's own connector. A connector on a face or edge belongs to that element's part "
                          "unless you choose another; the origin connector always needs an owner."))
            self.widgets[spec["key"]] = cb
            h.addWidget(cb)
            return row
        if t == "studio_choice":
            return self._make_studio_choice(spec, p, row, h)
        if t == "studio_names":
            return self._make_studio_names(spec, p, row, h)
        if t == "variable_document":
            return self._make_variable_document(spec, p, row, h)
        if t == "derived_document":
            return self._make_derived_document(spec, p, row, h)
        if t == "derived_source":
            return self._make_derived_source(spec, p, row, h)
        if t == "derived_checks":
            return self._make_derived_checks(spec, p, row, h)
        if t == "derived_connectors":
            return self._make_derived_connectors(spec, p, row, h)
        if t == "derived_location":
            return self._make_derived_location(spec, p, row, h)
        if t == "derived_base":
            return self._make_derived_base(spec, p, row, h)
        return None

    # ------------------------------------------------------------------ Derived rows (I1.9)
    # Shared state: `self._derived_fills` holds one refill callback per tick list; a change of source clears the
    # params the lists own and calls each. A later row that lists the source's output (Mate connectors) appends
    # its own callback and registers its params key in `_derived_owned`.
    def _doc_registry(self):
        """The Document registry the pickers list from: the open Document's, or the default one when the window has
        no Document folder (a loose Part Studio: the rows are still built, e.g. when a saved feature is opened)."""
        fd = getattr(self.main, "folder", None)
        if fd is not None and getattr(fd, "registry", None) is not None:
            return fd.registry
        from .. import doc_registry
        return doc_registry.default_registry()

    def _derived_tabs(self):
        """The Part Studio tabs of the open Document's manifest other than this one, open or not; with another
        Document chosen (`_derived_scope` = (document id, Version)), the Part Studio tabs of that Version."""
        scope = getattr(self, "_derived_scope", None)
        if scope is not None:
            if scope[1] is None:
                return []
            try:
                tabs = self._doc_registry().describe(scope[0], scope[1])["tabs"]
            except K.KernelError:
                return []
            return [SimpleNamespace(id=t["id"], name=t["name"], kind=t["kind"]) for t in tabs
                    if t.get("kind") == "studio"]
        fd = getattr(self.main, "folder", None)
        pin = getattr(self, "_derived_pin", None)
        if pin and fd is not None:                      # pinned to a Version of this Document: that Version's tabs
            try:
                tabs = fd.registry.describe(fd.id, pin)["tabs"]
                return [SimpleNamespace(id=t["id"], name=t["name"], kind=t["kind"]) for t in tabs
                        if t.get("kind") == "studio"]
            except (K.KernelError, AttributeError):
                pass
        mine = self.main._folder_tab(self.doc) if hasattr(self.main, "_folder_tab") else None
        return [t for t in (fd.tabs if fd is not None else []) if t.kind == "studio" and t is not mine]

    def _derived_package(self):
        """(links.StudioPackage of the chosen source, "") or (None, why not): read from the source's current state."""
        src = self.feature["params"].get("source") or {}
        if not src.get("tab"):
            return None, ""
        try:
            return self.main.folder.resolver.resolve_studio(src), ""
        except Exception as e:          # source not found, in error, or not loadable: the list stays empty
            return None, str(e)

    def _derived_pending(self):
        """Another Document is chosen but no Version yet: the Derived cannot be committed (a link to another
        Document is always pinned)."""
        scope = getattr(self, "_derived_scope", None)
        return scope is not None and scope[1] is None

    def _derived_gate(self):
        pending = self._derived_pending()
        self.ok_button.setEnabled(not pending)
        self.ok_button.setToolTip(tr("Choose a Version of the Document first") if pending else tr("Accept (Enter)"))

    def _make_derived_document(self, spec, p, row, h):
        """`This Document`, or another Document and one of its Versions (ui.document_picker). The chosen scope decides
        which Part Studio tabs `derived_source` lists; the source is re-read when it changes."""
        from .document_picker import DocumentVersionPicker
        fd = getattr(self.main, "folder", None)
        def local_versions():                   # I1.11: newest first; none for a Document without Versions
            try:
                return [v["name"] for v in reversed(fd.versions())] if fd is not None else []
            except K.KernelError:
                return []
        pk = DocumentVersionPicker(self._doc_registry(), exclude_id=getattr(fd, "id", None), local_label="This Document",
                                   local_versions=local_versions)
        pk.setObjectName("derived_document")
        src = p.get(spec["key"]) or {}
        self._derived_scope = None
        self._derived_pin = None                # the Version of This Document the source is pinned to, if any
        if src.get("document") and src["document"] != getattr(fd, "id", None):
            pk.select(src["document"], src.get("version"))
            self._derived_scope = (src["document"], src.get("version"))
        elif src.get("version"):
            pk.set_local_pin(src["version"])
            self._derived_pin = src["version"]
        self._derived_picker = pk

        def scope_changed():
            was_local = self._derived_scope is None
            self._derived_scope = None if pk.is_local() else (pk.doc_combo.currentData(), pk.version_combo.currentData())
            self._derived_pin = pk.local_pin()
            refill = getattr(self, "_derived_refill_tabs", None)
            if refill is not None:
                refill(keep=was_local and pk.is_local())        # only the pin changed: keep the source and parts
            self._derived_gate()
        pk.changed.connect(scope_changed)
        h.setDirection(QBoxLayout.TopToBottom)
        h.addWidget(pk)
        self.widgets["document"] = pk
        return row

    def _make_derived_source(self, spec, p, row, h):
        from .. import links as L
        self._derived_fills = []
        self._derived_owned = ["parts", "sketches", "connectors"]      # params keys that belong to the source and are cleared with it
        cb = QComboBox()
        key = spec["key"]
        cur = (p.get(key) or {}).get("tab")

        def fill_tabs(keep=None):
            cb.blockSignals(True)
            cb.clear()
            cb.addItem(tr("— choose a Part Studio —"), None)
            for t_ in self._derived_tabs():
                cb.addItem(t_.name, t_.id)
            if keep and cb.findData(keep) < 0:     # the source tab is gone: say so instead of silently changing it
                cb.addItem(tr("{name} (not in this Document)").format(name=p[key].get('studio_name') or keep), keep)
            cb.setCurrentIndex(max(0, cb.findData(keep)))
            cb.blockSignals(False)
        fill_tabs(cur)
        self._derived_note = QLabel("")
        self._derived_note.setWordWrap(True)
        self._derived_note.setStyleSheet("color:#8a94a3;")
        if not self._derived_tabs():
            self._derived_note.setText(tr("This Document has no other Part Studio to derive from."))

        def chosen(i, cb=cb):
            tid = cb.itemData(i)
            tab = next((x for x in self._derived_tabs() if x.id == tid), None)
            for k_ in self._derived_owned:
                self.feature["params"][k_] = []          # another source: its own parts and sketches
            scope = getattr(self, "_derived_scope", None)
            if tab is not None:
                self.feature["params"][key] = (L.studio_source(tab) if scope is None else
                                               L.studio_source(tab, document=scope[0], version=scope[1]))
                if scope is None and getattr(self, "_derived_pin", None):
                    self.feature["params"][key]["version"] = self._derived_pin
            elif tid is None:
                self.feature["params"][key] = {}
            for fill in self._derived_fills:
                fill()
            self._set_unlisted()
        cb.currentIndexChanged.connect(chosen)

        def scope_changed(keep=False):
            """Another Document or Version: its own tabs, so no source, parts or sketches carry over. `keep`: only the
            pin of This Document changed, so the source stays on the same tab and takes the new pin (or none)."""
            cur_src = self.feature["params"].get(key) or {}
            if keep and cur_src.get("tab"):
                if self._derived_pin:
                    cur_src["version"] = self._derived_pin
                else:
                    cur_src.pop("version", None)
                fill_tabs(cur_src["tab"])
                for fill in self._derived_fills:
                    fill()
                self._set_unlisted()
                return
            for k_ in self._derived_owned:
                self.feature["params"][k_] = []
            self.feature["params"][key] = {}
            fill_tabs()
            for fill in self._derived_fills:
                fill()
            self._set_unlisted()
        self._derived_refill_tabs = scope_changed
        self._derived_gate()
        h.addWidget(cb)
        h.setDirection(QBoxLayout.TopToBottom)
        h.addWidget(self._derived_note)
        self.widgets[key] = cb
        return row

    DERIVED_TABS_STYLE = """
    QTabWidget::pane { border: none; }
    QTabBar::tab {
        background: transparent; color: #4b5563; border: none; border-bottom: 2px solid #e3e6ea;
        padding: 4px 8px; margin: 0;
    }
    QTabBar::tab:hover:!selected { color: #1f2328; }
    QTabBar::tab:selected { color: #1f2328; font-weight: 600; border-bottom: 2px solid #1f6fd1; }
    """

    def _make_derived_tabs(self, spec, p):
        """Parts, Sketches and Mate connectors as the tabs of one row, so one tick list shows at a time. Each tab is
        built by its own `_make_derived_*` builder. A tab's title carries how many of its rows are ticked, so a
        hidden list still says what it brings in; the dialog opens on the first tab with a tick."""
        tabs = QTabWidget()
        tabs.setObjectName("derived_tabs")
        tabs.setDocumentMode(True)
        tabs.tabBar().setUsesScrollButtons(False)
        tabs.tabBar().setExpanding(True)
        tabs.setStyleSheet(self.DERIVED_TABS_STYLE)
        lists = []
        for sub in spec["tabs"]:
            page = QWidget()
            v = QVBoxLayout(page)
            v.setContentsMargins(0, 4, 0, 0)
            make = self._make_derived_connectors if sub["t"] == "derived_connectors" else self._make_derived_checks
            make(sub, p, page, v)
            tabs.addTab(page, sub["label"])
            lists.append((sub["label"], self.widgets[sub["key"]]))

        def ticked(lst):
            return sum(lst.item(i).checkState() == Qt.Checked for i in range(lst.count()))

        def titles(*_):
            for i, (label, lst) in enumerate(lists):
                n = ticked(lst)
                tabs.setTabText(i, f"{label} ({n})" if n else label)
        for _label, lst in lists:               # connected after the lists' own handlers, which may untick rows
            lst.itemChanged.connect(titles)
        self._derived_fills.append(titles)
        titles()
        for pf in getattr(self, "_derived_fillers", []):    # a list on a hidden tab still gets its previews
            pf.watch(tabs)
        tabs.setCurrentIndex(next((i for i, (_l, lst) in enumerate(lists) if ticked(lst)), 0))
        self.widgets["derived_tabs"] = tabs
        return tabs

    def _make_derived_checks(self, spec, p, row, h):
        """A tick list of what the source publishes under `spec["key"]` ("parts" or "sketches"): the ticked ids are
        the params list. Rows are the published part ids / sketch ids, shown by name."""
        h.setDirection(QBoxLayout.TopToBottom)
        key = spec["key"]
        lst = QListWidget()
        lst.setMaximumHeight(240)
        h.addWidget(lst)
        self.widgets[key] = lst
        previews = self._derived_previews(lst)

        def read():
            self.feature["params"][key] = [lst.item(i).data(Qt.UserRole) for i in range(lst.count())
                                           if lst.item(i).checkState() == Qt.Checked]
            self._set_unlisted()

        def fill():
            pkg, why = self._derived_package()
            err = why or (pkg.error if pkg is not None else "")
            self._derived_note.setText("⚠ " + err if err else "" if self._derived_tabs()
                                       else tr("This Document has no other Part Studio to derive from."))
            published = ({} if pkg is None else
                         {i: v for i, v in (pkg.parts if key == "parts" else pkg.sketches).items()})
            ticked = list(self.feature["params"].get(key) or [])
            lst.blockSignals(True)
            lst.clear()
            previews.reset()
            for i, v in list(published.items()) + [(i, None) for i in ticked if i not in published]:
                it = QListWidgetItem(v.name if v is not None else tr("{name}  (no longer published)").format(name=i))
                it.setData(Qt.UserRole, i)
                it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
                it.setCheckState(Qt.Checked if i in ticked else Qt.Unchecked)
                lst.addItem(it)
                if v is None or err:                  # nothing published to draw, or the source is in error
                    it.setIcon(PR.placeholder_icon(PR.DERIVED_SIZE))
                    it.setToolTip(err or "no longer published")
                else:
                    jk, jm = (PR.part_job if key == "parts" else PR.sketch_job)(v, PR.DERIVED_SIZE)
                    previews.add(it.setIcon, jk, jm)
            lst.blockSignals(False)
        lst.itemChanged.connect(lambda _it: read())
        self._derived_fills.append(fill)
        fill()
        return row

    def _make_derived_connectors(self, spec, p, row, h):
        """The Mate connectors tick list (I3.6): the source's published connectors, shown "name (part)". A connector
        arrives on its part, so ticking one whose part is not ticked is refused, and unticking a part unticks its
        connectors; the note under the source says which."""
        h.setDirection(QBoxLayout.TopToBottom)
        key = spec["key"]
        lst = QListWidget()
        lst.setMaximumHeight(240)
        h.addWidget(lst)
        self.widgets[key] = lst
        previews = self._derived_previews(lst)
        owner = {}                      # connector id -> its source part id (resolved through aliases)

        def part_ticked(cid):
            pkg_ids = self.feature["params"].get("parts") or []
            return owner.get(cid) is None or owner[cid] in [self._derived_alias(i) for i in pkg_ids]

        def read():
            self.feature["params"][key] = [lst.item(i).data(Qt.UserRole) for i in range(lst.count())
                                           if lst.item(i).checkState() == Qt.Checked]
            self._set_unlisted()

        def changed(it):
            cid = it.data(Qt.UserRole)
            if it.checkState() == Qt.Checked and not part_ticked(cid):
                lst.blockSignals(True)
                it.setCheckState(Qt.Unchecked)
                lst.blockSignals(False)
                self._derived_note.setText("⚠ " + tr("Tick part {part} first: a connector comes in with its part.").format(
                    part=owner[cid]))
                return
            read()

        def parts_changed(_it=None):
            dropped = False
            lst.blockSignals(True)
            for i in range(lst.count()):
                it = lst.item(i)
                if it.checkState() == Qt.Checked and not part_ticked(it.data(Qt.UserRole)):
                    it.setCheckState(Qt.Unchecked)
                    dropped = True
            lst.blockSignals(False)
            if dropped:
                self._derived_note.setText(tr("⚠ Connectors on a part you unticked were unticked too."))
                read()

        def fill():
            pkg, _why = self._derived_package()
            err = _why or (pkg.error if pkg is not None else "")
            self._derived_aliases = dict(pkg.aliases) if pkg is not None else {}
            published = {} if pkg is None else dict(pkg.connectors)
            owner.clear()
            owner.update({i: self._derived_alias(c["part"]) for i, c in published.items()})
            ticked = list(self.feature["params"].get(key) or [])
            lst.blockSignals(True)
            lst.clear()
            previews.reset()
            parts = {} if pkg is None else {i: v.name for i, v in pkg.parts.items()}
            for i, c in list(published.items()) + [(i, None) for i in ticked if i not in published]:
                it = QListWidgetItem(f"{c['name']}  ({parts.get(c['part'], c['part'])})" if c is not None
                                     else tr("{name}  (no longer published)").format(name=i))
                it.setData(Qt.UserRole, i)
                it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
                it.setCheckState(Qt.Checked if i in ticked else Qt.Unchecked)
                lst.addItem(it)
                if c is None or err:
                    it.setIcon(PR.placeholder_icon(PR.DERIVED_SIZE))
                    it.setToolTip(err or "no longer published")
                else:
                    jk, jm = PR.connector_job(pkg, c, PR.DERIVED_SIZE)
                    previews.add(it.setIcon, jk, jm)
            lst.blockSignals(False)
        lst.itemChanged.connect(changed)
        if "parts" in self.widgets:
            self.widgets["parts"].itemChanged.connect(parts_changed)
        self._derived_fills.append(fill)
        fill()
        return row

    def _derived_previews(self, lst):
        """A PreviewFiller for one Derived tick list (previews drawn once the list is shown; see ui.preview_rows)."""
        lst.setIconSize(QSize(PR.DERIVED_SIZE, PR.DERIVED_SIZE))
        pf = PR.PreviewFiller(lst, PR.DERIVED_SIZE)
        self._derived_fillers = getattr(self, "_derived_fillers", []) + [pf]
        return pf

    def drain_previews(self):
        """Draw every pending Derived preview now (they are otherwise drawn one row per event-loop turn)."""
        for pf in getattr(self, "_derived_fillers", []):
            pf.drain()

    def _derived_alias(self, pid):
        return getattr(self, "_derived_aliases", {}).get(pid, pid)

    # Location and Placement base (I4.2): both write params["placement"] = {"location", "base"} through
    # `_derived_write_placement`; no Location means no `placement` key at all.
    def _derived_write_placement(self):
        p = self.feature["params"]
        loc = self._derived_loc.currentData()
        if loc is None:
            p.pop("placement", None)
        else:
            p["placement"] = {"location": loc, "base": self._derived_base.currentData() or "origin"}
        self._derived_base.setEnabled(loc is not None)
        self._set_unlisted()

    def _derived_location_candidates(self):
        """{connector id: connector} of this studio defined above the Derived (state.connectors of the state
        before it), in feature order."""
        return dict(getattr(self.base_state, "connectors", {}) or {})

    def _make_derived_location(self, spec, p, row, h):
        """Location: a mate connector of this studio defined above the Derived, from a list or by clicking its
        axes in the viewport (`overlays` draws them pickable, `_pick_location` takes the click)."""
        h.setDirection(QBoxLayout.TopToBottom)
        cb = QComboBox()
        cb.setObjectName("derived_location")
        cb.addItem(tr("— not placed —"), None)
        cands = self._derived_location_candidates()
        want = (p.get(spec["key"]) or {}).get("location")
        for cid, c in cands.items():
            cb.addItem(str(c.get("name") or cid), cid)
        if want and want not in cands:      # defined below the Derived now, or gone: say so, the build reports it
            cb.addItem(tr("{name}  (not defined above this feature)").format(name=want), want)
        cb.setCurrentIndex(max(0, cb.findData(want)))
        cb.setToolTip(tr("Put everything this Derived brings in so that its Placement base lands on this Mate connector."))
        hint = QLabel(tr("Pick from the list, or click a connector's axes in the viewport."))
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#8a94a3;")
        self._derived_loc = cb
        cb.currentIndexChanged.connect(lambda _i: self._derived_write_placement())
        h.addWidget(cb)
        h.addWidget(hint)
        self.widgets["location"] = cb
        return row

    def _pick_location(self, pick):
        """A click on a connector's axes (an overlay keyed ("placement_loc", id)) sets the Location."""
        if self.ftype != "derived" or pick.kind != "overlay" or pick.key[0] != "placement_loc":
            return False
        i = self._derived_loc.findData(pick.key[1])
        if i >= 0:
            self._derived_loc.setCurrentIndex(i)
        return True

    def _derived_location_overlays(self):
        """One short polyline (X axis end, origin, Z axis end) per candidate Location, pickable in the viewport."""
        scale = self.main.viewport.cam.scale * 34
        out = []
        for cid, c in self._derived_location_candidates().items():
            fr = c["frame"]
            o, z, x = (np.asarray(fr[k], float) for k in ("o", "z", "x"))
            out.append((("placement_loc", cid), ("poly", np.array([o + x * scale * 0.8, o, o + z * scale * 1.25]))))
        return out

    def _make_derived_base(self, spec, p, row, h):
        """Placement base: Base origin, or one of the source's TICKED mate connectors. It refills when the source
        or the connector ticks change; a base that is no longer ticked goes back to Base origin."""
        cb = QComboBox()
        cb.setObjectName("derived_base")
        want = [(p.get(spec["key"]) or {}).get("base") or "origin"]
        self._derived_base = cb

        def fill():
            pkg, _why = self._derived_package()
            ticked = list(self.feature["params"].get("connectors") or [])
            keep = want[0]
            parts = {} if pkg is None else {i: v.name for i, v in pkg.parts.items()}
            cb.blockSignals(True)
            cb.clear()
            cb.addItem(tr("Base origin"), "origin")
            for cid in ticked:
                c = None if pkg is None else pkg.connectors.get(cid)
                cb.addItem(f"{c['name']}  ({parts.get(c['part'], c['part'])})" if c is not None
                           else tr("{name}  (no longer published)").format(name=cid), cid)
            i = cb.findData(keep)
            cb.setCurrentIndex(max(0, i))
            cb.blockSignals(False)
            want[0] = cb.currentData()
            if hasattr(self, "_derived_loc"):
                self._derived_write_placement()

        def chosen(_i):
            want[0] = cb.currentData()
            self._derived_write_placement()
        cb.currentIndexChanged.connect(chosen)
        self._derived_fills.append(fill)
        for k_ in ("connectors", "parts"):
            if k_ in self.widgets:      # runs after the tick list's own handler, so params already hold the ticks
                self.widgets[k_].itemChanged.connect(lambda _it: fill())
        cb.setEnabled(bool((p.get("placement") or {}).get("location")))
        h.addWidget(cb)
        self.widgets["base"] = cb
        fill()
        return row

    # ------------------------------------------------------------------ Variable Studio reference rows
    def _variable_tabs(self):
        """The Variable Studio tabs of the open Document's manifest (none for a loose file); with another Document
        chosen (`_ref_scope` = (document id, Version)), the Variable Studio tabs of that Version."""
        scope = getattr(self, "_ref_scope", None)
        if scope is not None:
            if scope[1] is None:
                return []
            try:
                tabs = self._doc_registry().describe(scope[0], scope[1])["tabs"]
            except K.KernelError:
                return []
            return [SimpleNamespace(id=t["id"], name=t["name"], kind=t["kind"]) for t in tabs
                    if t.get("kind") == "variables"]
        fd = getattr(self.main, "folder", None)
        return [t for t in (fd.tabs if fd is not None else []) if t.kind == "variables"]

    def _ref_pending(self):
        """Another Document is chosen but no Version yet: the reference cannot be committed (a link to another
        Document is always pinned)."""
        scope = getattr(self, "_ref_scope", None)
        return scope is not None and scope[1] is None

    def _ref_gate(self):
        pending = self._ref_pending()
        self.ok_button.setEnabled(not pending)
        self.ok_button.setToolTip(tr("Choose a Version of the Document first") if pending else tr("Accept (Enter)"))

    def _ref_source(self, tab):
        """The source dict of a Variable Studio tab of the chosen scope (pinned when it is another Document's)."""
        src = {"kind": "variables", "tab": tab.id, "name": tab.name}
        scope = getattr(self, "_ref_scope", None)
        if scope is not None:
            src.update(document=scope[0], version=scope[1])
        return src

    def _studio_variable_names(self):
        """The names the chosen Variable Studio defines now, in table order (empty if it is not found)."""
        src = self.feature["params"].get("source") or {}
        if src.get("document") and src.get("version"):          # a pinned Version of another Document, read-only
            try:
                vs = self.main.folder.resolver._cross_doc(src, "variables")
            except K.KernelError:
                return []
            values, rows = vs.values()[0], vs.rows
        else:
            tab = next((t for t in self._variable_tabs() if t.id == src.get("tab")), None)
            if tab is None or getattr(tab, "doc", None) is None:
                return []
            values, rows = tab.doc.values()[0], tab.doc.rows
        return [n for n in dict.fromkeys(str(r.get("name") or "").strip() for r in rows) if n in values]

    def _make_variable_document(self, spec, p, row, h):
        """`This Document`, or another Document and one of its Versions (ui.document_picker). The chosen scope decides
        which Variable Studios `studio_choice` lists; changing it clears the source and the ticked names."""
        from .document_picker import DocumentVersionPicker
        fd = getattr(self.main, "folder", None)
        pk = DocumentVersionPicker(self._doc_registry(), exclude_id=getattr(fd, "id", None), local_label="This Document")
        pk.setObjectName("variable_document")
        src = p.get(spec["key"]) or {}
        self._ref_scope = None
        if src.get("document") and src["document"] != getattr(fd, "id", None):
            pk.select(src["document"], src.get("version"))
            self._ref_scope = (src["document"], src.get("version"))

        def scope_changed():
            self._ref_scope = None if pk.is_local() else (pk.doc_combo.currentData(), pk.version_combo.currentData())
            refill = getattr(self, "_ref_refill_tabs", None)
            if refill is not None:
                refill()
            self._ref_gate()
        pk.changed.connect(scope_changed)
        h.setDirection(QBoxLayout.TopToBottom)
        h.addWidget(pk)
        self.widgets["document"] = pk
        return row

    def _make_studio_choice(self, spec, p, row, h):
        cb = QComboBox()                 # the row's label is already in `h`
        key = spec["key"]

        def fill_tabs():
            tabs = self._variable_tabs()
            cb.blockSignals(True)
            cb.clear()
            for t_ in tabs:
                cb.addItem(t_.name, t_.id)
            if not tabs:
                cb.addItem(tr("— no Variable Studio in this Document —") if getattr(self, "_ref_scope", None) is None
                           else tr("— choose a Version first —") if self._ref_pending()
                           else tr("— no Variable Studio in this Version —"), None)
            cb.blockSignals(False)
            return tabs

        tabs = fill_tabs()
        cur = (p.get(key) or {}).get("tab")
        if cur is None and tabs:
            p[key] = self._ref_source(tabs[0])
        cb.setCurrentIndex(max(0, cb.findData((p.get(key) or {}).get("tab"))))

        def chosen(i, cb=cb):
            tid = cb.itemData(i)
            t_ = next((x for x in self._variable_tabs() if x.id == tid), None)
            if t_ is not None:
                self.feature["params"].pop("names", None)           # another Studio: its own names
                self._set(key, self._ref_source(t_))
                self._fill_names()
        cb.currentIndexChanged.connect(chosen)

        def scope_changed():
            """Another Document or Version: its own Variable Studios, so no source and no names carry over."""
            self.feature["params"].pop("names", None)
            tabs = fill_tabs()
            self.feature["params"][key] = self._ref_source(tabs[0]) if tabs else {}
            cb.setCurrentIndex(0)
            self._fill_names()
            self._set_unlisted()
        self._ref_refill_tabs = scope_changed
        self._ref_gate()
        h.addWidget(cb)
        self.widgets[key] = cb
        return row

    def _make_studio_names(self, spec, p, row, h):
        """"All variables" (no names key) or a tick list of the Studio's variables (a names list)."""
        h.setDirection(QBoxLayout.TopToBottom)
        all_cb = QCheckBox(tr("All variables"))
        lst = QListWidget()
        lst.setMaximumHeight(140)
        h.addWidget(all_cb)
        h.addWidget(lst)
        self.widgets["names_all"], self.widgets["names"] = all_cb, lst
        key = spec["key"]
        busy = []

        def read():
            ticked = [lst.item(i).data(Qt.UserRole) for i in range(lst.count())
                      if lst.item(i).checkState() == Qt.Checked]
            if len(ticked) == lst.count():
                self.feature["params"].pop(key, None)
            else:
                self.feature["params"][key] = ticked
            self._set_unlisted()
            busy.append(1)
            all_cb.setChecked(key not in self.feature["params"])
            busy.pop()

        def fill():
            names = self._studio_variable_names()
            listed = self.feature["params"].get(key)
            lst.blockSignals(True)
            lst.clear()
            for n in names + [n for n in (listed or []) if n not in names]:
                it = QListWidgetItem(n if n in names else tr("{name}  (not in the Studio)").format(name=n))
                it.setData(Qt.UserRole, n)
                it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
                it.setCheckState(Qt.Checked if listed is None or n in listed else Qt.Unchecked)
                lst.addItem(it)
            lst.blockSignals(False)
            busy.append(1)
            all_cb.setChecked(listed is None)
            busy.pop()

        def all_toggled(on):
            if busy:
                return
            lst.blockSignals(True)
            for i in range(lst.count()):
                lst.item(i).setCheckState(Qt.Checked if on else Qt.Unchecked)
            lst.blockSignals(False)
            read()

        lst.itemChanged.connect(lambda _it: None if busy else read())
        all_cb.toggled.connect(all_toggled)
        self._fill_names = fill
        fill()
        return row

    def _set_unlisted(self):
        """The names key changed (or was dropped): refresh the dialog and the preview."""
        self._sync_visibility()

    def _flip_button(self, spec, p):
        """The direction arrow: points up normally, down when flipped. Click it (or the arrow in the view)."""
        b = QToolButton()
        b.setObjectName("flipButton")
        b.setCheckable(True)
        b.setAutoRaise(True)
        b.setIconSize(QSize(20, 20))
        b.setChecked(bool(p.get(spec["key"])))
        b.setProperty("flip_label", tr(spec["label"]))
        _flip_look(b)
        b.toggled.connect(lambda v, b=b, k=spec["key"]: (_flip_look(b), self._set(k, v)))
        self.widgets[spec["key"]] = b
        return b

    def _split_rows(self):
        """One row per Split tool: its name, Keep both sides, and Flip (which side stays) when not."""
        box = getattr(self, "_split_box", None)
        if box is None:
            return
        tools = F.split_tools(self.feature["params"])
        sig = tuple((t["kind"], bool(t.get("both", True)), bool(t.get("trim")),
                     json.dumps(t["ref"], sort_keys=True, default=str)) for t in tools)
        if sig == self._split_sig:
            return
        self._split_sig = sig
        lay = box.layout()
        while lay.count():
            w = lay.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        for i, t in enumerate(tools):
            row = QWidget()
            h = QHBoxLayout(row)
            h.setContentsMargins(4, 0, 0, 0)
            name = QLabel(f"{i + 1}. {item_label(self.doc, _split_item(t))}")
            name.setStyleSheet("color:#4b5563;")
            h.addWidget(name, 1)
            if t["kind"] == "face":
                trim_cb = QCheckBox(tr("Trim to face boundaries"))
                trim_cb.setToolTip(tr("Split only as far as the face reaches. Off: the face is extended to cut right "
                                      "through."))
                trim_cb.setChecked(bool(t.get("trim")))
                trim_cb.toggled.connect(lambda on, i=i: self._split_set(i, "trim", on))
                h.addWidget(trim_cb)
            cb = QCheckBox(tr("Keep both sides"))
            cb.setChecked(bool(t.get("both", True)))
            cb.toggled.connect(lambda on, i=i: self._split_set(i, "both", on))
            h.addWidget(cb)
            fl = QToolButton()
            fl.setText(tr("⇅ Flip"))
            fl.setToolTip(tr("Keep the other side (or drag the arrow across)"))
            fl.setVisible(not t.get("both", True))
            fl.clicked.connect(lambda _=False, i=i: self._split_set(i, "flip", None))
            h.addWidget(fl)
            lay.addWidget(row)

    def _fill_rows(self):
        """One row per Fill edge with a Tangency tick (the per-row mechanism Split uses for Trim). A sketch curve
        has no face beside it, so its row says Position and has no tick."""
        box = getattr(self, "_fill_box", None)
        if box is None:
            return
        edges = self.feature["params"].get("edges") or []
        sig = tuple((e.get("continuity"), json.dumps(e.get("ref"), sort_keys=True, default=str)) for e in edges)
        if sig == self._fill_sig:
            return
        self._fill_sig = sig
        lay = box.layout()
        while lay.count():
            w = lay.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        for i, e in enumerate(edges):
            row = QWidget()
            h = QHBoxLayout(row)
            h.setContentsMargins(4, 0, 0, 0)
            name = QLabel(f"{i + 1}. {item_label(self.doc, _fill_item(e))}")
            name.setStyleSheet("color:#4b5563;")
            h.addWidget(name, 1)
            if (e.get("ref") or {}).get("kind") == "edge":
                tg = QCheckBox(tr("Tangency"))
                tg.setToolTip(tr("Aim the fill along the face beside this edge. Off: Position, the fill meets the edge only."))
                tg.setChecked(e.get("continuity") == "tangency")
                tg.toggled.connect(lambda on, i=i: self._fill_set(i, on))
                h.addWidget(tg)
            else:
                pos = QLabel(tr("Position"))
                pos.setToolTip(tr("A sketch curve has no face beside it, so the fill meets it at Position only"))
                pos.setStyleSheet("color:#8a94a3;")
                h.addWidget(pos)
            lay.addWidget(row)

    def _fill_set(self, i, tangency):
        p = self.feature["params"]
        edges = [dict(e) for e in p.get("edges") or []]
        if i >= len(edges):
            return
        edges[i]["continuity"] = "tangency" if tangency else "position"
        p["edges"] = edges
        QTimer.singleShot(0, self._sync_visibility)
        self.schedule_preview()

    def _split_set(self, i, key, value):
        tools = F.split_tools(self.feature["params"])
        if i >= len(tools):
            return
        tools = [dict(t) for t in tools]
        tools[i][key] = (not tools[i].get("flip")) if key == "flip" else bool(value)
        if key == "trim" and not value:
            tools[i].pop("trim", None)                # an extended face saves as it always did
        p = self.feature["params"]
        p["tools"] = tools
        p.pop("plane", None)
        p.pop("keep", None)
        QTimer.singleShot(0, self._sync_visibility)
        self.schedule_preview()

    def _sync_visibility(self):
        p = self.feature["params"]
        if self.ftype == "mate_connector" and self.widgets.get("owner") is not None:
            self.widgets["owner"].setItemText(0, OWNER_PICK if (p.get("ref") or {}).get("origin") else OWNER_SAME)
        if self.ftype == "split":
            self._split_rows()
        if self.ftype == "fill":
            self._fill_rows()
        for spec, lab in self._info_rows:
            txt = tr(spec["text"](p, self) if spec.get("dialog") else spec["text"](p))
            lab.setText(txt)
            w_ = max(min(lab.width() if lab.width() > 50 else 10 ** 6, self.width() - 24), 200)
            lab.setMinimumHeight(lab.heightForWidth(w_) if txt else 0)     # wrapped text gets all its lines
            if spec["key"] == "_info":           # warnings in red, hints in green
                lab.setStyleSheet("color:#d93025; font-weight:600;" if txt.startswith("⚠")
                                  else "color:#2e9e44; font-weight:600;")
        for spec, w in self.rows + getattr(self, "_inline", []):
            w.setVisible(self._row_shown(spec, p))
            if spec.get("live") and spec["t"] == "choice":
                self._refresh_choice(spec)
            if spec.get("enabled"):             # greyed with the reason when another setting rules it out
                ok = bool(spec["enabled"](p))
                w.setEnabled(ok)
                why_if = spec.get("why_if")          # (test, text): a more specific reason when `test(p)`
                w.setToolTip("" if ok else tr(why_if[1]) if why_if and why_if[0](p) else tr(spec["why"]))
            if spec["t"] == "ops":            # the buttons show the params (Surface limits the operation to New / Add)
                for (val, _), b in zip(spec["options"], w.findChildren(QToolButton)):
                    b.setChecked(p.get(spec["key"], spec.get("default")) == val)
        for spec, w in self.rows:                         # (after the live choices: they may have changed a setting)
            if spec["t"] == "widget" and hasattr(w, "refresh"):
                w.refresh()
        # clicks go to the active field, so it must be one the user can see: on open, or when a row has just
        # been hidden (Merge scope when the operation becomes New), the first visible field that can still take
        # a click gets it. A list that takes several picks keeps it even when it already holds some (a
        # preselected region leaves the regions field active, as in Onshape); a filled single pick hands on.
        af = self.active_field
        if af is None or not af.isVisibleTo(self):
            shown = [f for f in self.fields.values() if f.isVisibleTo(self)]
            nxt = next((f for f in shown if f.multi or not f.items), None) or (shown[0] if shown else None)
            if nxt is not None:
                self.activate(nxt)
        for f in self.fields.values():
            f.refresh(self.doc)
        self.adjustSize()

    def _refresh_choice(self, spec):
        """A drop-down whose options follow the other choices ("live": Frame's Alignment lists the points of the
        tagged sketch profile picked). If the value it had is no longer offered, it takes the first one."""
        cb, p = self.widgets.get(spec["key"]), self.feature["params"]
        if cb is None or not callable(spec["options"]):
            return
        opts = [(v, lab) for v, lab in spec["options"](self)]
        if opts == [(cb.itemData(i), cb.itemText(i)) for i in range(cb.count())]:
            return
        cb.blockSignals(True)
        cb.clear()
        for v, lab in opts:
            cb.addItem(lab, v)
        i = cb.findData(p.get(spec["key"]))
        if i < 0 and opts:
            i, p[spec["key"]] = 0, opts[0][0]
            self.schedule_preview()
        cb.setCurrentIndex(max(0, i))
        cb.blockSignals(False)

    def _count_step(self, key, step, lo, hi, boxes=()):
        """The + Add / − Remove buttons of a list whose rows are numbered settings (Frame trim's groups, Tag
        profile's columns, Cut list's column overrides): `key` counts the rows shown. A row taken away is emptied
        (`boxes`: its settings, "{}" standing for the row number); a row added gets the next click."""
        p = self.feature["params"]
        n = max(lo, min(hi, int(p.get(key, lo) or lo)))
        new = max(lo, min(hi, n + step))
        if new == n:
            return
        if new < n:
            for pattern in boxes:
                k = pattern.format(n)
                if k in self.fields:
                    self.fields[k].items = []
                elif isinstance(p.get(k), str):
                    p[k] = ""
                    self._show_value(k, "")
        self._set(key, new)
        first = next((self.fields[b.format(new)] for b in boxes if b.format(new) in self.fields), None)
        if new > n and first is not None and self._field_shown(first):
            self.activate(first)
        elif self.active_field is not None and not self._field_shown(self.active_field):
            shown = self._first_visible_field()
            if shown is not None:
                self.activate(shown)

    # ------------------------------------------------------------------ variables made on the fly
    def _offer_create(self, key, name, kind=None, ed=None, redo=None):
        """Show (or, with name None, hide) the 'Create #name' button for the box `key`."""
        if name is None:
            if self._create_offer and self._create_offer["key"] == key:
                self._create_offer = None
                self.create_btn.hide()
                self.adjustSize()
            return
        value = self.feature["params"].get(key)
        if value is None or (not isinstance(value, str) and kind == "length" and float(value) <= 0):
            value = 10.0 if kind != "angle" else 90.0
        if isinstance(value, (int, float)):
            shown = U.length(float(value)) if kind == "length" else (f"{fmt(float(value))}°" if kind == "angle"
                                                                       else fmt(float(value)))
        else:
            shown = str(value)
        self._create_offer = {"key": key, "name": name, "kind": kind, "value": value, "redo": redo, "ed": ed}
        self.create_btn.setText(tr("+  Create #{name} = {shown}   (Enter)").format(name=name, shown=shown))
        self.create_btn.setToolTip(tr("Add a Variable #{name} just before this feature, set to {shown} (what this "
                                   "box had) — change its value later in the feature list").format(name=name, shown=shown))
        self.create_btn.show()
        self.adjustSize()

    def _do_create(self):
        """Make the offered variable before this feature, then use it in the box."""
        offer, self._create_offer = self._create_offer, None
        self.create_btn.hide()
        if not offer:
            return
        self.main.create_variable_before(self.index, offer["name"], offer["kind"], offer["value"])
        self.index += 1                                  # this feature now comes one later
        self.base_state = self.doc.state_before(self.index)
        if offer.get("redo"):
            offer["redo"]()                              # the box's text is fine now: use it
        self.schedule_preview()
        if offer.get("ed") is not None:
            offer["ed"].setFocus()

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Return, Qt.Key_Enter) and self._create_offer is not None:
            self._do_create()                            # Enter on "#newname": make it, don't accept yet
            return
        if e.key() in (Qt.Key_Return, Qt.Key_Enter):
            if e.modifiers() & Qt.ShiftModifier and self.is_new:
                # Shift+Enter, as Onshape: keep this one and start another of the same kind straight away
                main, ftype = self.main, self.ftype
                keep = settings_only(self.feature["params"])     # (#163: its settings, not its picks)
                self.accept()
                QTimer.singleShot(0, lambda: main.start_feature(ftype, settings=keep))
            else:
                self.accept()
        elif e.key() == Qt.Key_Escape:
            self.reject()
        elif e.key() == Qt.Key_Space and not e.modifiers() & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier) \
                and not isinstance(QApplication.focusWidget(), (QLineEdit, QComboBox)):
            if not e.isAutoRepeat():
                self.clear_active()
        else:
            super().keyPressEvent(e)

    # ------------------------------------------------------------------ selection
    def clear_active(self):
        """Space (in the view, a list or the dialog): deselect everything — empty the box being picked for."""
        f = self.active_field
        if f is not None and f.items and self._field_shown(f):
            f.clear()

    def activate(self, field):
        prev = self.active_field
        if self.active_field is not None:
            self.active_field.set_active(False)
        self.active_field = field
        field.set_active(True)
        want = field.want
        kinds = set()
        if "region" in want:
            kinds |= {"region", "sketch_line"}
        if "face" in want or "plane" in want:
            kinds.add("face")
        if "element" in want:
            kinds |= {"face", "edge", "sketch_line", "sketch_point"}
        if "edge" in want:
            kinds |= {"edge", "face"}
        if "edge_only" in want:
            kinds.add("edge")
        if "axis" in want or "path" in want or "direction" in want:
            kinds |= {"edge", "sketch_line"}
        if "axis" in want or "direction" in want:
            kinds.add("face")                            # (a round face: its axis; a flat one: its normal)
        if "direction" in want:
            kinds.add("plane")
        if "plane" in want:
            kinds.add("plane")
        if "sketch_line" in want:
            kinds.add("sketch_line")
        if "sketch_point" in want:
            kinds.add("sketch_point")
        if "axis_feature" in want or "axis" in want or "direction" in want:
            kinds.add("axis")                            # (an Axis feature or a connector's Z gives a direction too)
        if "connector" in want or "axis" in want or "axis_connector" in want or "direction" in want:
            kinds.add("connector")
        if "part" in want:
            kinds.add("part")
        if "vertex" in want:
            kinds |= {"vertex", "sketch_point"}
        if "sketch_vertex" in want:
            kinds.add("sketch_point")
            if self.ftype == "hole":
                kinds |= {"region", "sketch_line"}       # a click on a sketch's area or curve: the whole sketch
        if "sketch_line" in want or "sketch_edge" in want:
            kinds.add("sketch_line")
        if "outline" in want:
            kinds |= {"region", "face"}
        self.main.viewport.select_filter = kinds
        sync = getattr(self.main, "sync_xray", None)
        if sync is not None:
            sync()                                       # (what's clicked through the parts: this box's sketches)
        for f in self.fields.values():
            f.refresh(self.doc)
        if prev is not field and any(k == "part" for f in self.fields.values() for k, _r in f.items):
            self.schedule_preview()                  # part highlights follow the active box
        if self.ftype == "frame" and prev is not None and prev is not field \
                and {prev.key, field.key} & set(_frame_corner_boxes()):
            self._show_overlays()                    # a corner box takes corners only: the other highlights go quiet
        self.main.viewport.update()

    def _default_hole_size(self, p):
        """A new hole on a sketch that has circles but no points: take the circles' size — what you drew."""
        if not self.is_new or self.ftype != "hole":
            return
        sr = self.base_state.sketches.get(p.get("sketch"))
        if sr is None:
            return
        _c, sizes = F.hole_centres(sr.sketch)
        if sizes and all(sizes):
            p["standard"] = "sketch"

    def _choose_sketch(self, fid):
        p = self.feature["params"]
        p["sketch"] = fid
        self._default_hole_size(p)
        w = self.widgets.get("standard") if hasattr(self, "widgets") else None
        if w is not None and hasattr(w, "findData"):
            w.blockSignals(True)
            w.setCurrentIndex(max(0, w.findData(p.get("standard"))))
            w.blockSignals(False)
        self._sync_visibility()
        self.schedule_preview()

    def _pick_sketch(self, pick):
        """Clicking a sketch (its region or a curve) picks it for features that take a whole sketch."""
        cb = getattr(self, "_sketch_cb", None)
        if cb is None or pick.kind not in ("region", "sketch_line"):
            return False
        i = cb.findData(pick.key[0])
        if i < 0:
            return False
        cb.setCurrentIndex(i)          # -> _choose_sketch
        return True

    def handle_pick(self, pick: Pick):
        """Called by the main window when the user clicks in the viewport."""
        if self._pick_sketch(pick) or self._pick_location(pick):
            return
        if self.ftype == "mate_connector" and pick.kind in ("sketch_line", "sketch_point"):
            self._pick_sketch_connector(pick)
            return
        if self.ftype == "mate_connector" and pick.kind != "overlay":
            self._pick_connector(pick)
            return
        if self.ftype == "frame":
            from . import frames_ui
            if frames_ui.corner_click(self, pick):       # a corner dot: into the active corner box (corners only)
                return
            pick = frames_ui.through_highlight(self, pick)    # another box's highlight: what's under it, for this box
            if pick is None:
                return
        if pick.kind == "overlay":
            key, i = pick.key
            if key == "_mc_point":                       # a click on one of the mate connector's places: go there
                self._mc_params(self._mc_slot())["point"] = i
                self._mc_refresh_params()
                self._sync_visibility()
                self.schedule_preview()
                return
            if key == "_mc_hover" and self._mc_hover:   # one of the places on the face under the mouse (or locked)
                self._mc_place(self._mc_hover[0], i, self._mc_slot())
                return
            fld = self.fields.get(key)
            act = self.active_field
            if fld and i < len(fld.items) and act is not None and act is not fld and self._field_shown(act):
                item = fld.items[i]
                kind = item[0]
                takes = kind in act.want or (kind == "vertex" and "sketch_vertex" in act.want
                                             and isinstance(item[1], dict) and item[1].get("kind") == "sketch_point")
                if takes:
                    # a pick another box already has, clicked while this box is the active one: it goes in here too
                    # (e.g. a hole's point into "Drill these the other way") rather than out of the other box
                    act.toggle(item)
                    return
            if fld and i < len(fld.items):
                if fld.number:                  # a listed vertex clicked in the view selects its row
                    fld.list.setCurrentRow(i)
                    return
                if fld.locked:                           # locked: never out; try what's under it instead
                    under = self._pick_through(fld, i)
                    if under is not None and under.kind != "overlay":
                        self.handle_pick(under)
                    return
                fld.items.pop(i)
                self._fields_changed()
            return
        fld = self.active_field
        if fld is not None and not self._field_shown(fld):
            fld = self._first_visible_field()            # (e.g. Surface chosen while the faces box was active)
            if fld is not None:
                self.activate(fld)
        if fld is None:
            return
        item = pick_to_item(self.main.viewport, pick, fld.want, self.base_state)
        if item is not None and self.ftype == "fillet" and fld.key == "vertices" and not self._fillet_vertex_ok(item):
            try:
                self.main.status.showMessage(
                    tr("That vertex is not at the end of a selected edge (or an edge tangent to it), so it cannot "
                    "take a radius. Pick a vertex where a selected edge ends."), 8000)
            except Exception:
                pass
            return
        if item is not None and self.ftype == "axis" and item[0] == "face" and fld.key == "refs_sel" \
                and not any(_same(ex, item) for ex in fld.items) and self.main.viewport.last_click \
                and (self.feature["params"].get("type") == "face_point"
                     or F.axis_role(*item) != "plane"):
            # the point clicked on the face. A flat face alone gives an axis at its centre (as a mate connector
            # sits), so its click is kept only for "Perpendicular to face at click"; a curved face alone gives
            # an axis at the click, along the normal there.
            click = self.main.viewport.surface_point(*self.main.viewport.last_click)
            self.feature["params"]["click"] = [float(a) for a in click] if click is not None else None
        if item is None and self.ftype == "canvas" and pick.kind == "face":
            from ..picking import refusal
            try:                                  # "That face is not flat", as the Browser client says
                self.main.status.showMessage(refusal("face", fld.want, self.main.viewport.part_shapes.get(pick.key[0]))[1],
                                             8000)
            except Exception:
                pass
            return
        if item is None:
            if pick.kind == "sketch_line" and "region" in fld.want:
                try:
                    self.main.status.showMessage(
                        tr("That sketch isn't a closed shape, so it has no area to use. Close its outline "
                        "(the inside turns blue) and pick it again."), 8000)
                except Exception:
                    pass
            if pick.kind == "face" and fld.want == {"axis"}:
                self.main.status.showMessage(tr("That face has no axis: pick a round face, an edge or a sketch line."),
                                             8000)
            return
        if ((self.ftype == "mate_connector" and fld.key == "on_sel") or fld.key.endswith("_mc_sel")) \
                and item[0] in ("face", "edge", "vertex"):
            # a click on a face: the mate connector goes at the place on it nearest the click (as Onshape)
            on = {"kind": item[0], "ref": item[1]}
            slot = None if fld.key == "on_sel" else fld.key[:-len("_mc_sel")]
            self._mc_place(on, self._mc_nearest(self._mc_candidates(on), self.main.viewport.last_click), slot)
            return
        if (pick.kind == "sketch_line" and fld.key == "curves" and self.ftype in ("extrude", "revolve", "sweep")
                and item[0] == "path"):
            self._toggle_sketch_line(fld, *pick.key)
            return
        fld.toggle(item)

    def _fillet_vertex_ok(self, item):
        try:
            pos = F.resolve_point(self.base_state, item[1])
        except K.KernelError:
            return False
        ends = fillet_vertex_ends(self.base_state, self.feature["params"].get("edges", []))
        return any(float(np.linalg.norm(np.asarray(pos, float) - q)) < 1e-6 for q in ends)

    # ------------------------------------------------------------------ mate connector
    def snap_candidates(self, pick: Pick):
        """Snap points the viewport draws while hovering a face or edge (assembly.snap_candidates, as in the
        Assembly); the studio's coordinates are the world's, so "pw" is the point itself."""
        if pick.kind in ("sketch_line", "sketch_point"):
            return self._sketch_snaps(pick)
        shape = self.main.viewport.part_shapes.get(pick.key[0]) if pick.kind in ("face", "edge") else None
        if shape is None:
            return []
        return [dict(c, pw=np.asarray(c["p"], float)) for c in AS.snap_candidates(shape, pick.kind, pick.key[1])]

    def _sketch_of(self, pick):
        """(plane dict, sketch dict, SketchResult) of the shown sketch a sketch pick is on, or None."""
        for sfid, sr, _ in self.main.viewport.sketches:
            if sfid == pick.key[0]:
                plane = {"origin": sr.plane.origin, "xdir": sr.plane.xdir, "normal": sr.plane.normal}
                return plane, sr.sketch.to_dict(), sr
        return None

    def _sketch_snaps(self, pick: Pick):
        """Snap points of a hovered sketch line, circle, arc or point: one per role (end 1, middle, end 2, centre,
        the point). "type" picks the label the viewport draws; "role" is what a click on the dot stores."""
        from .. import sketchref
        found = self._sketch_of(pick)
        if found is None:
            return []
        plane, sk, _sr = found
        eid = pick.key[1]
        kind = {"end1": "vertex", "end2": "vertex", "point": "vertex", "mid": "mid", "centre": "center"}
        out = []
        for role in sketchref.roles(sk, eid):
            o = np.asarray(sketchref.frame(plane, sk, eid, role)["o"], float)
            out.append({"type": kind[role], "p": o, "pw": o, "role": role, "sketch": pick.key[0], "entity": eid})
        return out

    def _pick_sketch_connector(self, pick: Pick):
        """A click on a sketch point, line, circle or arc: the ref I1.3 accepts. A highlighted snap dot gives its role;
        otherwise the role is the one nearest the click on screen (a line: end 1, middle or end 2)."""
        from .. import sketchref
        vp = self.main.viewport
        snap, base = vp.snap_hi, vp.snap_base
        if snap is not None and snap.get("role") and base is not None and base.kind in ("sketch_line", "sketch_point"):
            pick, role = base, snap["role"]
        else:
            role = None
        vp.clear_snaps()
        found = self._sketch_of(pick)
        if found is None:
            return
        plane, sk, _sr = found
        fid, eid = pick.key
        try:
            roles = sketchref.roles(sk, eid)
            if role not in roles:
                role = None
            if role is None:
                if vp.last_click and len(roles) > 1:
                    cx, cy = vp.last_click

                    def gap(r):
                        s = vp.cam.to_screen(np.asarray(sketchref.frame(plane, sk, eid, r)["o"], float))
                        return (s[0] - cx) ** 2 + (s[1] - cy) ** 2
                    role = min(roles, key=gap)
                else:
                    role = "mid" if "mid" in roles else roles[0]
            d = sketchref.describe(sk, eid, role)
        except K.KernelError:
            return
        ref = {"sketch": fid, "entity": eid, "role": role, "etype": d["etype"], "sig": d["sig"]}
        self.fields["element"].items = [("sketch", ref)]
        self._fields_changed()
        p = self.feature["params"]
        p["click"], p["snap"], p["x_ref"] = None, None, None
        self.schedule_preview()

    def _pick_connector(self, pick: Pick):
        """A click on a face or edge: a highlighted snap point wins over whatever is under the cursor (the
        Assembly's rule). The click point and the snap are stored with the reference, as the Assembly stores them."""
        vp = self.main.viewport
        snap, base = vp.snap_hi, vp.snap_base
        if snap is not None and base is not None and base.kind in ("face", "edge"):
            pick = base
        else:
            snap = None
        vp.clear_snaps()
        if pick.kind not in ("face", "edge"):
            return
        item = pick_to_item(vp, pick, {"element"}, self.base_state)
        if item is None:
            return
        click = None
        if pick.kind == "face" and vp.last_click:
            click = vp.surface_point(*vp.last_click)
        fld = self.fields["element"]
        fld.items = [item]
        self._fields_changed()
        self._stamp_connector(item, pick, click, snap)

    def _stamp_connector(self, item, pick, click, snap):
        """Store click, snap and the frame's X reference (the run rebuilds the frame from them)."""
        self.feature["params"].update(connector_stamp(
            self.base_state, item, click, snap, self.main.viewport.part_shapes, pick.key[0]))
        self.schedule_preview()

    def _field_shown(self, f):
        """Does the dialog show this selection box for the current choices (and not folded away in a group)?"""
        spec = next((sp for sp, _w in self.rows if sp.get("key") == f.key), None)
        return spec is None or self._row_shown(spec, self.feature["params"])

    def _row_shown(self, spec, p, folded=True):
        """Is a row shown: its settings call for it, and the group it's in isn't folded. A group's heading shows
        while any of its rows would."""
        vis = spec.get("visible")
        if vis is not None and not vis(p):
            return False
        if spec.get("t") == "group":
            return any(self._row_shown(sp, p, folded=False) for sp, _w in self.rows
                       if sp.get("group") == spec["key"])
        g = spec.get("group")
        return not (folded and g and g in self._folded)

    def _group_key(self, spec):
        return f"dialog_groups/{self.ftype}/{spec.get('written', spec['label'])}"

    def _group_heading(self, spec, written):
        """A group's heading: an arrow and its name, bold; a click folds its rows away or brings them back, and the
        dialog remembers which way it was left for next time."""
        from PySide6.QtCore import QSettings
        spec = {**spec, "written": written}            # (remembered by the name as the plugin wrote it)
        folded = QSettings("FreeShape", "FreeShape").value(self._group_key(spec), None)
        folded = bool(spec.get("collapsed")) if folded is None else str(folded).lower() in ("true", "1")
        if folded:
            self._folded.add(spec["key"])
        b = QToolButton()
        b.setObjectName("dialogGroup")
        b.setText(spec["label"])
        b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        b.setArrowType(Qt.RightArrow if folded else Qt.DownArrow)
        b.setAutoRaise(True)
        b.setCursor(Qt.PointingHandCursor)
        b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        b.setStyleSheet("QToolButton#dialogGroup { font-weight: 700; border: none; border-top: 1px solid #e3e6ea; "
                        "padding: 5px 0 1px 0; text-align: left; }")
        b.clicked.connect(lambda _=False, sp=spec, btn=b: self._toggle_group(sp, btn))
        self.widgets[spec["key"]] = b
        return b

    def _toggle_group(self, spec, btn):
        from PySide6.QtCore import QSettings
        k = spec["key"]
        folded = k not in self._folded
        (self._folded.add if folded else self._folded.discard)(k)
        btn.setArrowType(Qt.RightArrow if folded else Qt.DownArrow)
        QSettings("FreeShape", "FreeShape").setValue(self._group_key(spec), folded)
        if folded and self.active_field is not None and not self._field_shown(self.active_field):
            nxt = self._first_visible_field()     # the box taking clicks was folded away: the next one shown does
            if nxt is not None:
                self.activate(nxt)
        self._sync_visibility()

    def _first_visible_field(self):
        return next((f for f in self.fields.values() if self._field_shown(f)), None)

    def _apply_preselection(self, picks):
        fields = self._field_values()
        default = list(fields.get("plane_sel", ())) if self.ftype == "canvas" else None
        if default:
            fields["plane_sel"] = []         # a new Canvas starts on Top: the pick of a plane or face replaces that
        got = apply_preselection(self.ftype, fields, picks,
                                 _PickState(self.main.viewport, self.base_state), self.feature["params"])
        if default and not got.fields.get("plane_sel"):
            got.fields["plane_sel"] = default            # nothing picked fits: it stays on Top
        for key, items in got.fields.items():
            if key in self.fields and not key.endswith("_numbers"):
                self.fields[key].items = items
        fid = got.params.get("sketch")
        if fid is not None and getattr(self, "_sketch_cb", None) is not None:
            self._sketch_cb.setCurrentIndex(self._sketch_cb.findData(fid))          # -> _choose_sketch
        self._fields_changed()
        stamp = {k: v for k, v in got.params.items() if k != "sketch"}
        if stamp:
            self.feature["params"].update(stamp)
            self.schedule_preview()
        self.main.viewport.clear_selection()
        prof, curves = self.fields.get("profiles"), self.fields.get("curves")
        if curves is not None and self.ftype in ("extrude", "revolve", "sweep"):
            self._exact_sketch_curves(picks, curves)
        if (self.ftype in ("extrude", "revolve", "sweep") and prof is not None and curves is not None
                and not prof.items and curves.items
                and self.feature["params"].get("creation", "solid") == "solid"):
            # edges or sketch curves picked before opening: they make a surface (like Onshape)
            self._set_creation_widget("surface")
            self._set("creation", "surface")

    def _default_rib_part(self):
        """The Rib's part field is filled when one part is the obvious choice: the only part in the studio, or
        the only part the sketch plane of the picked curves cuts. A part the user picked is never replaced."""
        fld = self.fields.get("parts")
        if fld is None or fld.items:
            return
        parts = self.base_state.parts
        pid = next(iter(parts)) if len(parts) == 1 else None
        if pid is None and self.fields["path"].items:
            sr = self.base_state.sketches.get(self.fields["path"].items[0][1].get("sketch"))
            if sr is not None:
                n = np.asarray(sr.plane.normal, float)
                o = np.asarray(sr.plane.origin, float)
                cut = []
                for i, part in parts.items():
                    lo, hi = K.bbox(part.shape)
                    c, h = (lo + hi) / 2, (hi - lo) / 2
                    if abs(float(n @ (c - o))) <= float(np.abs(n) @ h) + 1e-9:
                        cut.append(i)
                pid = cut[0] if len(cut) == 1 else None
        if pid is not None:
            fld.items = [("part", pid)]
            self.feature["params"]["parts"] = [pid]

    def _exact_sketch_curves(self, picks, curves):
        """Sketch lines picked before opening the feature mean exactly those lines (a click in the dialog
        takes the whole chain): group them into connected runs, one curve item per run."""
        lines = {}
        for pk in picks:
            if pk.kind == "sketch_line":
                lines.setdefault(pk.key[0], []).append(pk.key[1])
        if not lines:
            return
        self._set_sketch_lines(curves, lines)

    def _set_sketch_lines(self, curves, lines):
        """Put exactly these sketch curves ({sketch id: [curve ids]}) in the curves box, in place of whatever it had
        from those sketches: one item per connected run (so two sides of a U, not joined, stay two surfaces)."""
        from .. import sketch_ops
        keep = [(k, r) for k, r in curves.items if not (r.get("kind") == "sketch_chain" and r.get("sketch") in lines)]
        for fid, eids in lines.items():
            sr = self.base_state.sketches.get(fid)
            if sr is None:
                continue
            eids = [e for e in dict.fromkeys(eids) if e in sr.sketch.entities]
            parent = {e: e for e in eids}

            def root(e):
                while parent[e] != e:
                    e = parent[e]
                return e
            ends = {e: sketch_ops._ends(sr.sketch.entities[e]) for e in eids}
            for i, a in enumerate(eids):
                for b in eids[i + 1:]:
                    if ends[a] and ends[b] and set(ends[a]) & set(ends[b]):
                        parent[root(b)] = root(a)
            groups = {}
            for e in eids:
                groups.setdefault(root(e), []).append(e)
            for g in groups.values():
                keep.append(("path", {"kind": "sketch_chain", "sketch": fid, "entity": g[0], "only": g}))
        curves.items = keep
        curves.refresh(self.doc)
        fields_to_params(self.ftype, {k: f.items for k, f in self.fields.items()}, self.feature["params"])

    def _toggle_sketch_line(self, curves, fid, eid):
        """#85: a click on a sketch curve in the curves box (Surface / Thin) adds or takes out just that curve, as in
        Onshape — not the whole chain it belongs to."""
        from .. import sketch_ops
        sr = self.base_state.sketches.get(fid)
        if sr is None or eid not in sr.sketch.entities:
            return
        have = []
        for _k, r in curves.items:
            if r.get("kind") != "sketch_chain" or r.get("sketch") != fid:
                continue
            if r.get("only"):
                have += list(r["only"])
            elif r.get("entity") in sr.sketch.entities:
                e0 = sr.sketch.entities[r["entity"]]
                if e0["type"] == "circle" or sketch_ops._ends(e0) is None:
                    have.append(r["entity"])
                else:                                     # an older whole-chain pick: the curves it stands for
                    chain, _closed = sketch_ops._chain(sr.sketch, r["entity"], splines=True)
                    have += [k for k, _ in chain]
        if eid in have:
            have = [e for e in have if e != eid]
        else:
            have.append(eid)
        self._set_sketch_lines(curves, {fid: have})
        self._fields_changed_from(curves)

    def _fields_changed_from(self, fld):
        """What a change in a box sets off (as its changed signal would)."""
        self._auto_op()
        self._sync_visibility()
        self.schedule_preview()

    def _prefill_measure(self):
        """Measure value opened with a selection: choose what to measure from what was picked."""
        from .. import measure_value as MV
        p = self.feature["params"]
        items = self.fields["entities"].items
        if not items:
            return
        pre = MV.prefill(items, self.base_state)
        taken = set(self.base_state.vars)
        base, n = pre["name"], 1
        while pre["name"] in taken:                     # don't overwrite an existing #variable by accident
            n += 1
            pre["name"] = f"{base}{n}"
        for k in ("name", "mtype", "method", "component", "axis_c"):
            p[k] = pre[k]
            self._show_value(k, pre[k])
        self._sync_visibility()

    def _show_value(self, key, value):
        w = self.widgets.get(key)
        if isinstance(w, QComboBox):
            w.blockSignals(True)
            w.setCurrentIndex(max(0, w.findData(value)))
            w.blockSignals(False)
        elif isinstance(w, QLineEdit):
            w.setText(str(value))

    def _set_creation_widget(self, value):
        w = self.widgets.get("creation") if hasattr(self, "widgets") else None
        if w is None:
            return
        if hasattr(w, "findData"):
            w.blockSignals(True)
            w.setCurrentIndex(max(0, w.findData(value)))
            w.blockSignals(False)
        elif hasattr(w, "set_value"):
            w.set_value(value)

    def _fields_changed(self):
        if self._auto_busy:
            return
        if self.sender() is self._scope_box() and self._scope_box() is not None:
            self._op_chosen = True                       # you set the merge scope yourself: leave it alone
        self._line_or_points(self.sender())
        fields = self._field_values()
        before = thicken_op_for(self.base_state, self.feature["params"]) if self.ftype == "thicken" else None
        fields_to_params(self.ftype, fields, self.feature["params"])
        if self.ftype == "thicken":
            # the picks choose the operation (a solid's face: Add; surface parts: New) when what is picked changes
            now = thicken_op_for(self.base_state, self.feature["params"])
            if now is not None and now != before:
                self.feature["params"]["op"] = now
        if self.ftype == "rib" and not self.fields["parts"].items:
            self._default_rib_part()
            fields["parts"] = self.fields["parts"].items
            fields_to_params(self.ftype, fields, self.feature["params"])
        cb = self.widgets.get("axis_std")
        if cb is not None and not self.feature["params"].get("axis_std") and cb.currentIndex() != 0:
            cb.blockSignals(True)                        # an axis was picked: the world axis box lets go
            cb.setCurrentIndex(0)
            cb.blockSignals(False)
        self._auto_keep_solids()
        self._auto_op()
        snd = self.sender()
        for which, keys in ((1, ("upto_face", "upto_vertex", "upto_part")),
                            (2, ("upto2_face", "upto2_vertex", "upto2_part"))):
            if any(snd is self.fields.get(k) for k in keys):
                self._auto_direction(which)                # a face / vertex / part to go up to: turn towards it
        self._sync_visibility()
        self.schedule_preview()

    def _line_or_points(self, snd):
        """Transform, Translate by line: the first box takes a line or a point. A point opens the box for the point to
        move to (and goes on to it); a line needs nothing more, so that box empties."""
        if self.ftype != "move" or _mt(self.feature["params"]) != "line":
            return
        first, to = self.fields.get("line_sel"), self.fields.get("line_to_sel")
        if first is None or to is None or snd is not first:
            return
        if first.items and first.items[0][0] == "vertex":
            if not to.items:
                QTimer.singleShot(0, lambda: (self._sync_visibility(), self.activate(to)))
        elif to.items:
            to.items = []
            to.refresh(self.main.doc) if hasattr(to, "refresh") else None

    def _auto_direction(self, which=1):
        """Like Onshape: for an "Up to …" end, point the arrow the way that reaches what it goes up to (for the
        first end and, unlike Onshape, the second too). You can still flip it back with the arrow."""
        if self.ftype not in ("extrude", "revolve"):
            return
        try:
            pp = F.prepare(self.feature, self.base_state)["params"]
        except K.KernelError:
            return
        side = F.up_to_side(self.base_state, self.ftype, pp, which)
        if not side:
            return
        p = self.feature["params"]
        cur = -1 if p.get("flip") else 1
        if which == 1:
            if side != cur:
                self._toggle_flip()
        else:
            # the second end has its own arrow: it runs opposite the first unless that is flipped too
            cur2 = cur if p.get("flip2") else -cur
            if side != cur2:
                self._toggle_flip("flip2")

    # ------------------------------------------------------------------ mate connectors
    def _mc_on(self):
        """Does this dialog place mate connectors (a Mate connector feature, or a feature that can make one)?"""
        return self.ftype == "mate_connector" or bool(MC_SLOTS.get(self.ftype))

    def _mc_slot(self):
        """Which new mate connector (#67) is being placed: the choice key of the one whose box is active (or the
        only one shown), None for a Mate connector feature or when none is."""
        if self.ftype == "mate_connector":
            return None
        af = self.active_field
        if af is not None and af.key.endswith("_mc_sel"):
            return af.key[:-len("_mc_sel")]
        p = self.feature["params"]
        shown = [sl for sl in MC_SLOTS.get(self.ftype, ()) if p.get(sl) == NEW_MC
                 and self.fields.get(f"{sl}_mc_sel") is not None and self._field_shown(self.fields[f"{sl}_mc_sel"])]
        return shown[0] if len(shown) == 1 else None

    def _mc_params(self, slot=None):
        """The settings of the mate connector being placed: the feature's own, or a new one's (#67)."""
        p = self.feature["params"]
        if slot is None:
            return p
        return p.setdefault("new_mc", {}).setdefault(slot, {"on": None, "point": 0})

    def _mc_sel_key(self, slot=None):
        return "on_sel" if slot is None else f"{slot}_mc_sel"

    def _mc_candidates(self, on=None, slot=None):
        """The points the mate connector being edited can go at (cached per picked face / edge / vertex) — or those
        of `on` ({"kind", "ref"}), e.g. the face under the mouse."""
        if on is None:
            on = self.feature["params"].get("on") if slot is None else _new_mc(self.feature["params"], slot).get("on")
        if not on:
            return []
        key = json.dumps(on, sort_keys=True, default=str)
        cache = self.__dict__.setdefault("_mc_cache", {})
        if key not in cache:
            from .. import mate_connectors as MC
            try:
                cache[key] = MC.candidates(self.base_state, on)
            except (K.KernelError, KeyError, IndexError):
                cache[key] = []
        return cache[key]

    def _mc_hovered(self, pk):
        """#87, as Onshape: the face / edge / vertex under the mouse shows every place a mate connector can go on it
        (small crosses). Holding Shift keeps them (the face is locked) while you move to the one you want."""
        if self._mc_lock or (pk is not None and pk.kind == "overlay"):
            return
        on = None
        if pk is not None and pk.kind in ("face", "edge", "vertex", "sketch_point"):
            try:
                item = pick_to_item(self.main.viewport, pk, {"face", "edge", "vertex"})
            except Exception:
                item = None
            if item is not None and item[0] in ("face", "edge", "vertex"):
                on = {"kind": item[0], "ref": item[1]}
        slot = self._mc_slot()
        if self.ftype != "mate_connector" and slot is None:
            on = None                                    # (no new mate connector being placed)
        if on is not None and on == (self._mc_params(slot).get("on") if slot is None
                                     else _new_mc(self.feature["params"], slot).get("on")):
            on = None                                    # (its places already show)
        if self.active_field is not None and self.active_field.key != self._mc_sel_key(slot):
            on = None                                    # (picking what to align an axis with: no places)
        old = self._mc_hover[0] if self._mc_hover else None
        if on == old:
            return
        cands = self._mc_candidates(on) if on else []
        self._mc_hover = (on, cands) if cands else None
        self._show_overlays()

    def _show_overlays(self):
        vp = self.main.viewport
        vp.overlays = self.overlays()
        vp.overlay_item_colors = {(k, i): pick_color(i) for k, f in self.fields.items() if f.auto_color
                                  for i in range(len(f.items))}
        vp.update()

    def _field_colors_changed(self, fld):
        """ "Colour each pick" switched on or off in a box: its rows and the view follow."""
        fld.refresh(self.doc)
        self._show_overlays()

    def _pick_through(self, fld, i):
        """A click on pick i of a locked box (#112): the same kind of thing under the click, other than what the box
        already has — e.g. the same edge of the next part, where two parts overlap. None if there's nothing else
        there (not the face under a picked edge: that would add all its edges)."""
        vp = self.main.viewport
        xy = getattr(vp, "last_click", None)
        if xy is None:
            return None
        kinds = set(vp.select_filter) if vp.select_filter else \
            {"face", "edge", "vertex", "part", "sketch_line", "sketch_point", "region", "plane"}
        same = {"edge": {"edge"}, "face": {"face"}, "vertex": {"vertex", "sketch_point"}, "part": {"part"},
                "sketch_line": {"sketch_line"}, "region": {"region"}}.get(fld.items[i][0])
        if same:
            kinds &= same
        if not kinds:
            return None

        def skip(pk):
            item = pick_to_item(vp, pk, fld.want)
            return item is not None and fld.has(item)
        try:
            return vp.pick(xy[0], xy[1], kinds=kinds, skip=skip)
        except Exception:
            return None

    def _row_hovered(self, fld, i):
        """The mouse is over the row of pick i in a selection box (-1: over none): that pick lights up in the
        view, so it is plain what the row's × (or Delete) would take out."""
        cur = self.__dict__.get("_row_hover")
        if i < 0 and (cur is None or cur[0] != fld.key):
            return                                       # (another box's rows were rebuilt: not ours to clear)
        self._row_hover = (fld.key, i) if i >= 0 else None
        vp = self.main.viewport
        vp.overlay_focus = self.row_geometry(fld.key, i) if i >= 0 else []
        vp.update()

    def row_geometry(self, key, i):
        """What pick i of the box `key` is in the model, as the view draws it: [("mesh" | "poly" | "point", …)]."""
        fld = self.fields.get(key)
        if fld is None or not 0 <= i < len(fld.items):
            return []
        item = tuple(fld.items[i])
        try:
            if item[0] == "vertex":                      # a dot of a fixed size on screen, as a sketch point
                return [("point", (np.asarray(F.resolve_point(self.base_state, item[1]), float), 11.0, None))]
            g = item_geometry(self.base_state, item, self.main.viewport.plane_half())
        except Exception:                                # (a pick whose reference is gone: nothing to show)
            return []
        return [g] if g is not None else []

    def _mc_nearest(self, cands, xy):
        """The place (index) nearest the screen point xy."""
        if not cands or xy is None:
            return 0
        S = self.main.viewport.cam.to_screen(np.array([c["o"] for c in cands], float))
        return int(np.argmin(np.hypot(S[:, 0] - xy[0], S[:, 1] - xy[1])))

    def _mc_place(self, on, k, slot=None):
        """Put the mate connector (slot: the new one for that choice, #67) on `on` at its place k."""
        fld = self.fields.get(self._mc_sel_key(slot))
        if fld is None:
            return
        fld.items = [(on["kind"], on["ref"])]
        self._fields_changed_by(fld)
        self._mc_params(slot)["point"] = int(k)
        self._mc_refresh_params()
        self._mc_hover = None
        self._sync_visibility()
        self.schedule_preview()

    def _mc_refresh_params(self):
        """Params from the boxes again (an axis made from a new mate connector follows its place)."""
        if self.ftype in MC_SLOTS:
            fields_to_params(self.ftype, {k_: f_.items for k_, f_ in self.fields.items()}, self.feature["params"])

    def _fields_changed_by(self, fld):
        fld.changed.emit()                               # (as a pick in the box would)

    def _mc_next_point(self, slot=None):
        """Shift (or Next point): the next place on the same face / edge for the mate connector (slot: the new one
        for that choice, #67)."""
        if slot is None and self.ftype != "mate_connector":
            slot = self._mc_slot()
            if slot is None:
                return
        n = len(self._mc_candidates(slot=slot))
        if n < 2:
            return
        p = self._mc_params(slot)
        p["point"] = (int(p.get("point", 0) or 0) + 1) % n
        self._mc_refresh_params()
        self._sync_visibility()
        self.schedule_preview()

    def eventFilter(self, obj, ev):
        if self._mc_on() and ev.type() == QEvent.MouseMove and self._mc_hover \
                and obj is self.main.viewport:
            # the place nearest the mouse is the one a click takes: show it as a mate connector (#87)
            pos = ev.position()
            k = self._mc_nearest(self._mc_hover[1], (pos.x(), pos.y()))
            if k != self.__dict__.get("_mc_hover_k"):
                self._mc_hover_k = k
                self._show_overlays()
        # Onshape moves a mate connector between the points of a face with Shift: a tap of Shift (not while
        # typing in a box) steps to the next one
        if self._mc_on() and ev.type() == QEvent.KeyPress and ev.key() == Qt.Key_Shift \
                and not ev.isAutoRepeat():
            fw = QApplication.focusWidget()
            if not isinstance(fw, (QLineEdit, QComboBox)) and not self.__dict__.get("_shift_seen"):
                # the same key press reaches every parent widget in turn: count it once
                self._shift_seen = True
                QTimer.singleShot(0, lambda: self.__dict__.update(_shift_seen=False))
                if self._mc_hover and self.main.viewport.underMouse():
                    # Onshape: Shift over a face locks it — its places stay while you move to one and click it
                    self._mc_lock = True
                    try:
                        self.main.status.showMessage(tr("Face locked — click the place you want (let go of Shift to "
                                                     "unlock)"), 6000)
                    except Exception:
                        pass
                else:
                    self._mc_next_point()
        if self._mc_on() and ev.type() == QEvent.KeyRelease and ev.key() == Qt.Key_Shift \
                and not ev.isAutoRepeat() and self._mc_lock:
            self._mc_lock = False
            QTimer.singleShot(0, lambda: self._mc_hovered(self.main.viewport.hover))
        return super().eventFilter(obj, ev)

    def _toggle_flip(self, key="flip"):
        """Flip the direction (the arrow button, or a click on the arrow in the view)."""
        w = self.widgets.get(key)
        if isinstance(w, QToolButton) and w.isCheckable():
            w.setChecked(not w.isChecked())              # its toggled signal sets the param and previews
        else:
            self._set(key, not self.feature["params"].get(key, False))

    def _show_op(self, op):
        """Show `op` as the chosen New / Add / Remove / Intersect button."""
        for spec, w in self.rows:
            if spec.get("t") == "ops" and spec.get("key") == "op":
                for b in getattr(w, "buttons", []):
                    b.setChecked(b.property("value") == op)

    AUTO_OP_TYPES = ("extrude", "revolve", "sweep")

    def _scope_box(self):
        """The Merge scope box: keyed "scope" (the fork's schema) or "scope_sel" (upstream's); None without one."""
        return self.fields.get("scope_sel") or self.fields.get("scope")

    def _auto_op(self):
        """For a new Extrude / Revolve / Sweep, like Onshape: New when the shape touches no part, otherwise Add
        with the parts it touches as the merge scope. Stops once you choose New/Add/Remove/… or a scope."""
        from .. import body_options as BO
        if self._op_chosen or self.ftype not in self.AUTO_OP_TYPES or self._scope_box() is None:
            return
        p = self.feature["params"]
        if BO.creation(p) == "surface" or p.get("op", "new") not in ("new", "add"):
            return
        hidden = getattr(self.doc, "hidden_parts", set()) or set()
        # hidden parts are left out (#96): a new extrude touching only a part you've hidden is New, not merged into it
        parts = {pid: pt for pid, pt in self.base_state.parts.items() if K.faces(pt.shape) and pid not in hidden}
        key = json.dumps({k: v for k, v in p.items() if k not in ("op", "scope")}, sort_keys=True, default=str)
        if key == getattr(self, "_auto_key", None):
            return                                       # nothing that moves the shape has changed
        touching = []
        if parts:
            tools = self._tool_shapes()
            if tools is None:
                if any(f.items for f in self.fields.values() if f is not self._scope_box() and self._field_shown(f)):
                    return                               # it fails as it is: leave the choice as it was
                tools = []          # everything taken out again (#88): nothing to merge with — back to New, no scope
            touching = [pid for pid, pt in parts.items() if any(K.touches_or_intersects(pt.shape, t) for t in tools)]
        op = "add" if touching else "new"
        self._auto_key = key
        self._auto_busy = True
        try:
            p["op"] = op
            p["scope"] = touching or None
            fld = self._scope_box()
            fld.items = [("part", pid) for pid in touching]
            fld.refresh(self.doc)
            for spec, w in self.rows:
                if spec.get("t") == "ops" and spec.get("key") == "op":
                    for b in getattr(w, "buttons", []):
                        b.setChecked(b.property("value") == op)
        finally:
            self._auto_busy = False

    def _tool_shapes(self):
        """The solids this feature would make on its own (as New), or None if it can't be made yet."""
        st = copy.copy(self.base_state)
        st.parts = dict(self.base_state.parts)
        before = set(st.parts)
        f = copy.deepcopy(self.feature)
        f["params"]["op"] = "new"
        f["params"].pop("scope", None)
        try:
            f = F.prepare(f, self.base_state)
            F.RUNNERS[self.ftype](st, f)
        except Exception:
            return None
        made = [pt.shape for pid, pt in st.parts.items() if pid not in before]
        return made or None

    def _move_profiles_for(self, old, new):
        """Switching Solid <-> Thin / Surface keeps the selection: each face or region becomes its edges, one item
        each, in the curves box (so you can take one away: a square's four edges, less one, make a C), and back
        again. The box for the chosen type is always the active one, so a click can't land in a hidden box."""
        prof, curves = self.fields.get("profiles"), self.fields.get("curves")
        if prof is None or curves is None:
            return
        if (old == "solid") != (new == "solid"):
            if new != "solid":
                add = []
                for k, r in prof.items:
                    add += self._edge_items(k, r)
                curves.items = list(curves.items) + add
                prof.items = []
            else:
                back, groups, legacy = [], {}, []
                for k, r in curves.items:
                    src = r.get("from")
                    if r.get("kind") == "outline":
                        legacy.append((r["of"], r["ref"]))
                    elif src:
                        groups.setdefault(json.dumps(src, sort_keys=True), []).append(r)
                    else:
                        back.append((k, r))
                restored, dropped = list(legacy), 0
                for key, rs in groups.items():
                    src = json.loads(key)
                    if len(rs) >= src.get("n", 0):
                        restored.append((src["of"], src["ref"]))      # all its edges still there: the area again
                    else:
                        dropped += 1
                curves.items = back
                prof.items = prof.items + restored
                if dropped:
                    try:
                        self.main.status.showMessage(
                            f"{dropped} area(s) had edges taken away, so they can't make a solid — pick the "
                            "faces or regions again", 8000)
                    except Exception:
                        pass
            for f in (prof, curves):
                f.refresh(self.doc)
        target = curves if new != "solid" else prof
        QTimer.singleShot(0, lambda t=target: self.activate(t))

    def _edge_items(self, kind, ref):
        """A region or face as curve items, one per edge of its boundary (holes included), each remembering
        where it came from. Falls back to one 'outline' item if the edges can't be listed."""
        from .. import body_options as BO
        src = {"of": kind, "ref": copy.deepcopy(ref)}
        out = []
        try:
            if kind == "region":
                face = F.resolve_regions(self.base_state, [ref])[0]
                es = K.edges(face)
                src["n"] = len(es)
                for e in es:
                    out.append(("path", {"kind": "region_edge", "region": copy.deepcopy(ref),
                                         "c": [float(x) for x in K.edge_info(e)["c"]], "from": src}))
            elif kind == "face":
                pid, face = F.resolve(self.base_state, ref, "face")
                shape = self.base_state.parts[pid].shape
                es = K.edges(face)
                src["n"] = len(es)
                for e in es:
                    out.append(("path", {"kind": "edge", "edge": F.make_ref(pid, e, "edge", shape), "from": src}))
        except (K.KernelError, KeyError, IndexError):
            out = []
        return out or [("path", BO.outline_ref(kind, ref))]

    def _keep_second_end(self, key, value):
        """The first end's arrow turns only the first end (#72): the second end stays on the side it is on, so
        its own Opposite direction changes with it (the second end is kept relative to the first)."""
        p = self.feature["params"]
        if key == "flip" and self.ftype == "extrude" and _second(p) and bool(p.get("flip")) != bool(value):
            self._set_quiet("flip2", not p.get("flip2"))

    def _auto_keep_solids(self):
        """Enclose (#101): picking a solid part ticks Keep tools — you'd want the part kept, with its spaces filled
        as new parts — unless you've set Keep tools yourself."""
        p = self.feature["params"]
        if self.ftype != "enclose" or self.__dict__.get("_keep_chosen") or p.get("keep_tools"):
            return
        parts = getattr(self.base_state, "parts", {})
        if any(k == "part" and r in parts and K.solids(parts[r].shape) for k, r in p.get("items") or []):
            p["keep_tools"] = True
            w = self.widgets.get("keep_tools")
            if w is not None:
                w.blockSignals(True)
                w.setChecked(True)
                w.blockSignals(False)

    def _set(self, key, value):
        p = self.feature["params"]
        before = dict(p)
        self._keep_second_end(key, value)
        if key == "op":
            self._op_chosen = True
        if key == "keep_tools":
            self._keep_chosen = True                     # you set it yourself: picking a solid leaves it alone
        if key == "creation" and self.ftype in ("extrude", "revolve", "sweep"):
            self._move_profiles_for(p.get("creation", "solid"), value)
        # the parameter rules (shared with the browser client): params, boxes and the box to pick in next
        got = on_field_set(self.ftype, key, value, self._field_values(), p)
        p.clear()
        p.update(got.params)
        if key == "separate" and value and before.get("op", "new") != "new":
            # separate parts only makes sense for New: switch to it (and stop choosing the op automatically).
            # (The shared rule above has already set the op: compare with what it was.)
            p["op"] = "new"
            p.pop("scope", None)
            self._op_chosen = True
            self._show_op("new")
        for k in ("thickness1", "thickness2", "draft_angle"):      # seeded by the change: show them
            if k in self.widgets and p.get(k) != before.get(k):
                self.widgets[k].setText(_show(p[k]))
        if self.ftype == "canvas":              # Keep aspect ratio: the other size follows (not the one being typed in)
            for k in ("width", "height"):
                if k in self.widgets and k != key and p.get(k) != before.get(k):
                    self.widgets[k].setText(_show(p[k]))
        for k, items in got.fields.items():
            if k in self.fields and self.fields[k].items != items:
                self.fields[k].items = items
        if got.active in self.fields:
            fld = self.fields[got.active]
            QTimer.singleShot(0, lambda: self.activate(fld))
        if key == "type" and self.ftype in ("curve_pattern", "point_pattern"):
            fk = value if value in ("features", "faces") else "parts"
            if fk in self.fields:
                QTimer.singleShot(0, lambda fk=fk: self.activate(self.fields[fk]))
        if key == "end" and self.ftype in ("extrude", "revolve", "hole"):
            # choosing an "Up to …" end makes its pick box the active one, so the next click fills it
            fk = {"up_to_face": "upto_face", "up_to_vertex": "upto_vertex", "up_to_part": "upto_part"}.get(value)
            if fk in self.fields:
                QTimer.singleShot(0, lambda fk=fk: self.activate(self.fields[fk]))
            if value in F.UP_TO:
                QTimer.singleShot(0, lambda: self._auto_direction(1))     # up to next, or one already picked
        if key == "end2" and self.ftype == "extrude":
            fk = {"up_to_face": "upto2_face", "up_to_vertex": "upto2_vertex", "up_to_part": "upto2_part"}.get(value)
            if fk in self.fields:
                QTimer.singleShot(0, lambda fk=fk: self.activate(self.fields[fk]))
            if value in F.UP_TO:
                QTimer.singleShot(0, lambda: self._auto_direction(2))
        if key == "own_direction" and value and self.ftype == "extrude" and "dir_sel" in self.fields:
            QTimer.singleShot(0, lambda: self.activate(self.fields["dir_sel"]))      # next click: the direction
        if key == "dir2_std" and value and self.fields.get("dir2_sel") is not None and self.fields["dir2_sel"].items:
            self.fields["dir2_sel"].items = []           # choosing a world axis replaces a picked axis
            fields_to_params(self.ftype, self._field_values(), p)
        if key in MC_SLOTS.get(self.ftype, ()) and value == NEW_MC and f"{key}_mc_sel" in self.fields:
            QTimer.singleShot(0, lambda k_=key: self.activate(self.fields[f"{k_}_mc_sel"]))   # next click: its place
        self._sync_visibility()
        self.schedule_preview()

    def _field_values(self):
        """{key: items}, plus {key_numbers: numbers} for a field with a number box."""
        out = {k: f.items for k, f in self.fields.items()}
        out.update({k + "_numbers": f.numbers for k, f in self.fields.items() if f.number})
        return out

    def _numbers_changed(self):
        """A number box was edited: store it and rebuild the preview without redrawing the list being typed in."""
        fields_to_params(self.ftype, self._field_values(), self.feature["params"])
        self.schedule_preview()

    def _hover_row(self, row):
        self._hover = row
        self.main.viewport.overlays = self.overlays()
        self.main.viewport.update()

    def overlays(self):
        """Geometry of the current selections, in the pre-feature model, for highlighting."""
        out = []
        half = self.main.viewport.plane_half()

        def rect(ref):
            """A picked plane's outline matches the plane as drawn: its resized size, else its default."""
            doc = self.doc
            if not hasattr(doc, "plane_rect"):
                return None
            if ref.get("kind") == "std":
                return doc.plane_rect(("std", ref.get("name")), half)
            if ref.get("kind") == "plane":
                return doc.plane_rect(("plane", ref.get("fid")), half * 0.6)
            return None
        if self.ftype in MC_SLOTS:
            # #67: each new mate connector made in this dialog, drawn as one (Z the longest axis)
            params = self.feature["params"]
            for sl in MC_SLOTS[self.ftype]:
                mc = _new_mc(params, sl)
                if params.get(sl) != NEW_MC or not mc.get("on") or not self._field_shown(self.fields[f"{sl}_mc_sel"]):
                    continue
                try:
                    fr = F.inline_connector(self.base_state, mc)
                except (K.KernelError, KeyError, IndexError, ValueError):
                    continue
                L, o = half * 0.15, np.asarray(fr["o"], float)
                pts = []
                for d_, f_ in ((fr["x"], 0.6), (fr["y"], 0.6), (fr["z"], 1.0)):
                    pts += [o, o + np.asarray(d_, float) * L * f_, o]
                out.append((("_mc_new", sl), ("poly", np.array(pts))))
        if self.ftype == "mate_connector" or self._mc_slot() is not None:
            # the places it can go on the picked face: small crosses, the chosen one larger
            slot = self._mc_slot()
            cur = int(self._mc_params(slot).get("point", 0) or 0) if slot is None                 else int(_new_mc(self.feature["params"], slot).get("point", 0) or 0)
            cands = self._mc_candidates(slot=slot)
            for k, c in enumerate(cands):
                s = half * (0.05 if k == cur % max(len(cands), 1) else 0.025)
                o = np.asarray(c["o"], float)
                pts = []
                for d_ in (np.array([s, 0, 0]), np.array([0, s, 0]), np.array([0, 0, s])):
                    pts += [o - d_, o + d_, o]
                out.append((("_mc_point", k), ("poly", np.array(pts))))
            if self._mc_hover:
                near = self.__dict__.get("_mc_hover_k")
                for k, c in enumerate(self._mc_hover[1]):          # the places on the face under the mouse
                    s = half * (0.035 if self._mc_lock else 0.025)
                    o = np.asarray(c["o"], float)
                    pts = []
                    if k == near:
                        # the one a click would take (#87): drawn as the mate connector it would be — its axes,
                        # Z the longest
                        L = half * 0.12
                        for d_, f_ in ((c.get("x"), 0.6), (np.cross(c["z"], c["x"]) if c.get("x") is not None
                                                           else None, 0.6), (c.get("z"), 1.0)):
                            if d_ is None:
                                continue
                            d_ = np.asarray(d_, float) / max(np.linalg.norm(d_), 1e-12)
                            pts += [o, o + d_ * L * f_, o]
                        pts += [o - np.array([s, 0, 0]), o + np.array([s, 0, 0]), o]
                    else:
                        for d_ in (np.array([s, 0, 0]), np.array([0, s, 0]), np.array([0, 0, s])):
                            pts += [o - d_, o + d_, o]
                    out.append((("_mc_hover", k), ("poly", np.array(pts))))
        params = self.feature["params"]
        hidden = {spec.get("key") for spec, _w in self.rows + getattr(self, "_inline", [])
                  if spec.get("visible") is not None and not spec["visible"](params)}
        for key, fld in self.fields.items():
            if key in hidden:
                continue                  # a box that's switched off (Second end unticked …): its picks don't count
            if self.ftype == "split" and key == "parts" and self.fields.get("tools") and self.fields["tools"].items:
                continue                  # the preview shows what's kept; a highlight of the whole part would hide it
            for i, item in enumerate(fld.items):
                if item[0] == "part" and fld is not self.active_field:
                    continue              # a whole part (merge scope, parts to act on) lights up only while its box
                    #                       is the one you're picking in — otherwise it hides the preview, as Onshape
                g = item_geometry(self.base_state, item, half, rect)
                if g is not None:
                    out.append(((key, i), g))
                    if fld.number and i == getattr(self, "_hover", -1):      # the hovered row's vertex, larger
                        out.append((("hover", i), item_geometry(self.base_state, item, half * 2.5)))
        if self.ftype == "derived":
            out += self._derived_location_overlays()
        for i, c in enumerate(getattr(self, "_gap_points", [])):     # a Fill's open ends, a cross each
            out.append((("gap", i), ("poly", _cross(c, half * 0.15))))
        if self.ftype == "frame":
            from . import frames_ui
            out = frames_ui.frame_overlays(self, out)    # a face or part by its edges; a dot at each path corner
        return out

    # ------------------------------------------------------------------ drag arrows
    def _set_quiet(self, key, value):
        """Set a param from a drag and update its widget without re-triggering edits."""
        self._keep_second_end(key, value)
        self.feature["params"][key] = value
        w = self.widgets.get(key)
        if isinstance(w, QLineEdit):
            w.setText(self._num_text(key, value))
        elif isinstance(w, (QCheckBox, QToolButton)) and w.isCheckable():
            w.blockSignals(True)
            w.setChecked(bool(value))
            w.blockSignals(False)
            if w.property("flip_label"):
                _flip_look(w)

    def _snap_step(self):
        raw = self.main.viewport.cam.scale * 6        # roughly 6 px per step
        mag = 10 ** np.floor(np.log10(max(raw, 1e-6)))
        for m in (1, 2, 5, 10):
            if m * mag >= raw:
                return float(m * mag)
        return float(mag * 10)

    def _split_arrows(self, p):
        """An arrow on each Split tool that keeps one side, pointing at the side that stays; drag it across to
        keep the other side."""
        if p.get("type", "part") == "face":
            return []                                  # (a face split keeps everything)
        st = self.base_state
        ids = [i for i in p.get("parts", []) if i in st.parts]
        if not ids:
            return []
        lo, hi = np.full(3, 1e18), np.full(3, -1e18)
        for pid in ids:
            a, b = K.bbox(st.parts[pid].shape)
            lo, hi = np.minimum(lo, a), np.maximum(hi, b)
        size = float(np.linalg.norm(hi - lo)) * 2 + 10
        centre = (lo + hi) / 2
        length = max(float(np.linalg.norm(hi - lo)) * 0.25, 1.0)
        out = []
        for i, t in enumerate(F.split_tools(p)):
            if t.get("both", True):
                continue
            try:
                got = K._tool_normal_at(centre, F.split_tool_shape(st, t, centre, size))
            except Exception:
                got = None
            if got is None:
                continue
            _d, q, n = got
            flip0 = bool(t.get("flip"))

            def on_drag(v, i=i, flip0=flip0):
                want = flip0 if v >= 0 else not flip0
                tools = F.split_tools(self.feature["params"])
                if i < len(tools) and bool(tools[i].get("flip")) != want:
                    self._split_set(i, "flip", None)
            out.append({"origin": q, "dir": -n if flip0 else n, "value": length, "on_drag": on_drag,
                        "on_done": self.schedule_preview, "label": f"Keep {i + 1}"})
        return out

    def manipulators(self):
        """Onshape-style arrows: drag to set extrude depth / plane offset."""
        try:
            p = F.prepare(self.feature, self.base_state)["params"]      # expressions -> numbers
        except K.KernelError:
            return []
        try:
            if self.ftype == "fillet":
                return self._fillet_arrow(p)
            if self.ftype == "split":
                return self._split_arrows(p)
            if self.ftype == "revolve":
                return self._revolve_arrow(p)
            if self.ftype == "extrude":
                a = SCHEMA.extrude_arrow(p, self.base_state, getattr(self.main, "preview_state", None),
                                         self.feature["id"])
                if a is None:
                    return []
                symmetric, depth, flip = a["symmetric"], a["depth"], a["flip"]
                origin, went = np.asarray(a["origin"], float), np.asarray(a["went"], float)
                value = depth / 2 if symmetric else depth       # the arrow points the way the extrude went
                # the second end goes the other way from where the first went (its own flip2 aside)
                second = self._second_arrow(p, origin, -went if p.get("flip") else went)
                if p.get("end") in F.UP_TO:
                    # up to something: the arrow only shows (and flips) the way it goes; click it to flip
                    reach = self.main.viewport.cam.scale * 70
                    return [{"origin": origin, "dir": went, "value": reach,
                             "drag": False, "on_drag": lambda v: None, "on_done": self.schedule_preview,
                             "on_click": self._toggle_flip, "label": tr(dict(F.UP_TO_LABELS)[p["end"]])}] + second

                first = {"origin": origin, "dir": went, "value": value, "on_done": self.schedule_preview,
                         "snap": self._snap_step(), "on_click": None if symmetric else self._toggle_flip,
                         "min": 1e-3 if symmetric else None, "label": U.length(depth, 4)}

                def on_drag(v, symmetric=symmetric, flip=flip, first=first):
                    if symmetric:
                        self._set_quiet("depth", round(abs(v) * 2, 6))
                    else:                    # dragged back past the start: the other way from where it went
                        self._set_quiet("depth", round(abs(v), 6))
                        self._set_quiet("flip", flip if v >= 0 else not flip)   # (the second end stays put)
                    first["label"] = U.length(self.feature["params"]["depth"], 4)
                    self.schedule_preview()
                first["on_drag"] = on_drag
                return [first] + second
            if self.ftype == "plane":
                out = []
                for m in SCHEMA.manipulators(self.ftype, self.feature["params"], self.base_state):
                    fld = m["field"]

                    def on_drag(v, fld=fld):
                        self._set_quiet(fld, round(abs(v), 6))
                        self._set_quiet("flip", v < 0)
                        self.main.viewport.manipulators[0]["label"] = U.length(abs(v), 4)
                        self.schedule_preview()
                    out.append({"origin": np.asarray(m["origin"]), "dir": np.asarray(m["dir"]), "value": m["value"],
                                "on_drag": on_drag, "on_done": self.schedule_preview, "snap": self._snap_step(),
                                "on_click": self._toggle_flip, "min": m["min"], "label": U.length(abs(m["value"]), 4)})
                return out
        except (K.KernelError, KeyError, IndexError, ValueError):
            return []
        return []

    def _cut_ghost(self):
        """A red see-through ghost of the material a Remove or Intersect extrude takes away, as Onshape shows it."""
        main, vp = self.main, self.main.viewport
        ghosts = []
        st = getattr(main, "preview_state", None)
        if self.ftype == "extrude" and self.feature["params"].get("op") in ("remove", "intersect") and st is not None:
            try:
                gone = F.removed_material(self.base_state, st)
                if gone is not None:
                    from .. import history as H
                    ghosts = [(K.tessellate(gone), H.GHOST_COLORS["removed"])]
            except Exception:
                ghosts = []
        mine = getattr(main, "_cut_ghosts", None)
        if ghosts:
            if mine is None or vp.ghosts is mine or not vp.ghosts:
                main._cut_ghosts = vp.ghosts = ghosts
        elif mine is not None and vp.ghosts is mine:
            vp.ghosts = []
            main._cut_ghosts = None

    def _first_fillet_edge(self, p):
        """(part shape, edge) of the first edge picked for a fillet, in the model before it; or None."""
        for ref in p.get("edges", []):
            try:
                pid, e = F.resolve(self.base_state, ref, "edge")
            except K.KernelError:
                continue
            return self.base_state.parts[pid].shape, e
        return None

    def _fillet_arrow(self, p):
        """An arrow on the round at the first picked edge, as Onshape's: its tip sits on the middle of the round
        and points into the corner it cuts away, so dragging it in makes the radius bigger."""
        got = self._first_fillet_edge(p)
        if got is None:
            return []
        fr = K.fillet_frame(*got)
        if fr is None:
            return []
        pt, _t, n1, n2, convex = fr
        inward = -(n1 + n2) if convex else (n1 + n2)       # from the edge towards the ball's centre
        if np.linalg.norm(inward) < 1e-9:
            return []
        inward = inward / np.linalg.norm(inward)
        # the middle of a round of radius r is r * (1 / sin(half the angle between the faces) - 1) in from the edge
        half = 0.5 * (math.pi - math.acos(max(-1.0, min(1.0, float(np.dot(n1, n2))))))
        k = 1.0 / max(math.sin(half), 1e-6) - 1.0
        if k < 1e-6:
            return []                                      # (faces almost flat to each other: no corner to show)
        r = float(p.get("radius", 1) or 1)
        arrow = {"origin": pt, "dir": inward, "value": r * k, "on_done": self.schedule_preview,
                 "snap": self._snap_step() * k, "min": 1e-3 * k, "on_click": None, "label": U.length(r, 4)}

        def on_drag(v):
            radius = round(abs(v) / k, 6)
            self._set_quiet("radius", radius)
            arrow["label"] = U.length(radius, 4)
            self.schedule_preview()
        arrow["on_drag"] = on_drag
        return [arrow]

    def fillet_failure_outlines(self):
        """When the fillet can't be made: where its rounds would run, in purple, and its edges in red (Onshape)."""
        try:
            p = F.prepare(self.feature, self.base_state)["params"]
        except K.KernelError:
            return []
        r = float(p.get("radius", 1) or 1)
        purple, red = (0.78, 0.18, 0.86), (0.86, 0.15, 0.13)
        out = []
        for ref in p.get("edges", [])[:40]:
            try:
                pid, e = F.resolve(self.base_state, ref, "edge")
            except K.KernelError:
                continue
            shape = self.base_state.parts[pid].shape
            out += [(poly, purple, 2.5) for poly in K.fillet_outline(shape, e, r)]
            out.append((np.asarray(K.discretize_edge(e), float), red, 3.5))
        return out

    def _second_arrow(self, p, origin, n):
        """Extrude with a second end position: a second arrow, the other way to the first unless its own Opposite
        direction is on. At a Blind depth it drags the Second depth (it can't cross over the sketch — click it to
        turn it round); up to something, it only shows the way and turns round when clicked."""
        end2 = p.get("end2", "blind")
        if not (p.get("second") and p.get("end") not in ("symmetric", "through")
                and end2 not in ("symmetric", "through")):
            return []
        d1 = -n if p.get("flip") else n
        d2 = d1 if p.get("flip2") else -d1
        flip2 = lambda: self._toggle_flip("flip2")
        if end2 in F.UP_TO:
            reach = self.main.viewport.cam.scale * 55
            return [{"origin": origin, "dir": d2, "value": reach, "drag": False, "on_drag": lambda v: None,
                     "on_done": self.schedule_preview, "on_click": flip2,
                     "label": "2nd: " + dict(F.UP_TO_LABELS)[end2]}]
        depth2 = float(p.get("depth2", 0) or 0)
        arrow = {"origin": origin, "dir": d2, "value": max(depth2, 1e-3),
                 "on_done": self.schedule_preview, "snap": self._snap_step(), "min": 1e-3, "on_click": flip2,
                 "label": U.length(depth2, 4)}

        def on_drag(v, arrow=arrow):
            self._set_quiet("depth2", round(abs(v), 6))
            arrow["label"] = U.length(self.feature["params"]["depth2"], 4)
            self.schedule_preview()
        arrow["on_drag"] = on_drag
        return [arrow]

    def _revolve_arrow(self, p):
        """A curved-way arrow on a Revolve that turns one way (one direction, two directions, up to …): it points
        the way the profile turns; click it to turn the other way."""
        end = p.get("end", "full")
        if not (end in ("one", "two") or end in F.UP_TO):
            return []
        profs = [f for f in F._profiles(self.base_state, p) if f.ShapeType() == 4]
        if not profs:
            return []
        a, d = F.resolve_axis(self.base_state, p.get("axis", {}))
        d = np.asarray(d, float) / np.linalg.norm(d)
        if p.get("flip"):
            d = -d
        infos = [K.face_info(f) for f in profs]
        area = sum(i["area"] for i in infos) or 1.0
        c = sum(np.array(i["c"]) * i["area"] for i in infos) / area
        r = c - np.asarray(a, float)
        r = r - (r @ d) * d
        if np.linalg.norm(r) < 1e-9:
            return []
        way = np.cross(d, r / np.linalg.norm(r))           # the way the profile sets off turning
        label = dict(F.UP_TO_LABELS).get(end) or f"{fmt(float(p.get('angle', 180)))}°"
        return [{"origin": c, "dir": way, "value": self.main.viewport.cam.scale * 70, "drag": False,
                 "on_drag": lambda v: None, "on_done": self.schedule_preview, "on_click": self._toggle_flip,
                 "label": label}]

    # ------------------------------------------------------------------ preview / commit
    def schedule_preview(self):
        self._timer.start(90)

    def _num_text(self, key, v):
        """A number box's text: a length in the document's unit; expressions as typed."""
        if key in self.__dict__.get("_len_keys", ()) and not isinstance(v, str):
            try:
                return U.num(v)
            except (TypeError, ValueError):
                return _show(v)
        return _show(v)

    def _number_problem(self, txt, want, unit, mn, mx=None, signed=False):
        """Why a number box's text can't be used (None if it can): unreadable, an undefined variable, the wrong
        kind of quantity (an angle in a length box), below the minimum or above the maximum, or zero in a signed
        box (a signed depth: negative goes the other way, zero goes nowhere)."""
        from ..expr import check_units, var_names
        if not str(txt).strip():
            return "enter a value"
        from ..expr import text_problem
        tp = text_problem(txt, self.base_state.vars)
        if tp:
            return tp
        v = parse_number(txt, angle=(unit == "deg"), variables=self.base_state.vars)
        if v is None:
            missing = [n for n in var_names(txt) if n not in self.base_state.vars]
            if missing:
                return f"#{missing[0]} isn't defined before this feature"
            return f"can't read '{txt.strip()}'"
        why = check_units(txt, want, getattr(self.base_state, "var_kinds", {}))
        if why:
            return why
        if mn is not None and v < mn:
            return f"must be at least {U.length(mn) if want == 'length' else fmt(mn)}"
        if mx is not None and v > mx:
            return tr("must be at most {mx}").format(mx=U.length(mx) if want == "length" else fmt(mx))
        if signed and abs(v) < 1e-6:
            return tr("can't be zero (a negative value goes the other way)")
        return None

    def _show_field_errors(self):
        if self._field_errors:
            self.err.setText("⚠ " + "\n⚠ ".join(self._field_errors.values()))
            self.err.setStyleSheet("color:#d93025; font-weight:600;")
            self.err.show()
            self.adjustSize()

    def _do_preview(self):
        if getattr(self.main, "dialog", None) is not self:
            return              # closed (or another feature's open now): its preview would draw over that one's
        self.feature["name"] = self.title.text().strip() or self.feature["name"]
        vp = self.main.viewport
        if self.ftype == "fill":
            self._gap_points = []
        if not self._op_chosen and vp._manip_drag is None:
            self._auto_op()                     # a longer extrude may reach a part now (or no longer)
            self._sync_visibility()
        err = self.main.show_preview(self.feature, self.index, self.overlays())
        if self.ftype == "extrude" and getattr(self.main, "preview_turned", False) and vp._manip_drag is None:
            # a cut that missed everything the way it was set goes the other way (as Onshape): say so with
            # "Opposite direction", so the arrow and the preview point where it really cuts (#143)
            self._set_quiet("flip", not bool(self.feature["params"].get("flip")))
            err = self.main.show_preview(self.feature, self.index, self.overlays())
        if vp._manip_drag is None:          # don't rebuild the arrow while it's being dragged
            vp.manipulators = self.manipulators()     # after the preview: the arrow follows the way it went
        self._cut_ghost()
        # a fillet too big to make: show where it would run (purple) and its edges (red), as Onshape does
        vp.outlines = self.fillet_failure_outlines() if (err and self.ftype == "fillet") else []
        vp.update()
        if self.ftype == "fill":             # an open boundary: mark the two open ends and hold OK back
            gap = bool(err) and err.startswith(K.FILL_GAP)
            if gap:
                self._gap_points = fill_gap_points(self.base_state, self.feature["params"])
                self.main.viewport.overlays = self.overlays()
                self.main.viewport.update()
            self.ok_button.setEnabled(not gap)
            self.ok_button.setToolTip(tr("The boundary has a gap: close it before accepting") if gap
                                      else tr("Accept (Enter)"))
        if self._field_errors:
            self._show_field_errors()
        elif err:
            self.err.setText("⚠ " + err)
            self.err.setStyleSheet("")
            self.err.show()
        elif getattr(self.main, "preview_warning", None):
            # it works, but left something out: lost picks (#111) — they're the bold red rows in the box
            self.err.setText("⚠ " + self.main.preview_warning)
            self.err.setStyleSheet("color: #b45309;")
            self.err.show()
        elif self.ftype == "measure_value":
            from .. import measure_value as MV
            p = self.feature["params"]
            try:
                pp = F.prepare(self.feature, self.base_state)["params"]
                val, line = MV.measure(self.base_state, pp)
                if pp.get("mtype") not in MV.FIXED:
                    val = MV.rounded(val, pp.get("round_to", 0))
                self.main.viewport.measure_line = None if pp.get("hide_preview") else line
                kind = MV.kind_of(self.base_state, pp)
                self.err.setText(f"#{str(p.get('name', '')).lstrip('#')} = {MV.value_text(pp, val, kind)}")
            except K.KernelError as ex:
                val = None
                self.main.viewport.measure_line = None
                self.err.setText(str(ex))
            self.err.setStyleSheet("color:#2e9e44; font-weight:600;" if val is not None else "color:#6a737d;")
            self.err.setVisible(True)
        elif self.ftype == "variable":
            p = self.feature["params"]
            val = parse_number(p.get("expr", ""), variables=self.base_state.vars)
            self.err.setText(f"#{str(p.get('name', '')).lstrip('#')} = {fmt(val)}" if val is not None else "")
            self.err.setStyleSheet("color:#2e9e44; font-weight:600;")
            self.err.setVisible(val is not None)
        else:
            self.err.hide()
        self.adjustSize()

    def use_origin(self):
        """Mate connector at origin: the reference is the studio origin; one part is the owner without asking."""
        p = self.feature["params"]
        p["ref"], p["kind"], p["click"], p["snap"], p["x_ref"] = {"origin": True}, "origin", None, None, None
        cb = self.widgets.get("owner")
        if cb is not None and p.get("owner") is None and len(self.base_state.parts) == 1:
            p["owner"] = next(iter(self.base_state.parts))
        if cb is not None:
            cb.setCurrentIndex(max(0, cb.findData(p.get("owner"))))
        self._sync_visibility()
        self.schedule_preview()

    def accept(self):
        if self._field_errors:
            self._show_field_errors()                 # a box can't be used: say so rather than accept it
            return
        if self.ftype == "derived" and self._derived_pending():
            return                              # another Document without a Version: nothing to pin yet
        if self.ftype == "variable_studio_ref" and self._ref_pending():
            return                              # likewise a Variable Studio reference
        self._timer.stop()
        self._stop_shift_filter()
        if self.ftype == "measure_value":
            self.main.viewport.measure_line = None
        if self.ftype == "mate_connector" and (self.feature["params"].get("ref") or {}).get("origin") \
                and self.feature["params"].get("owner") not in self.base_state.parts \
                and self.feature["params"].get("owner") not in self.base_state.sketches:
            self.err.setText("⚠ " + tr("Pick the part or sketch that owns the origin connector"))
            self.err.show()
            return
        self.feature["name"] = self.title.text().strip() or self.feature["name"]
        if self.ftype == "loft":
            _loft_fold(self.feature["params"], strip=True)
        if self.ftype == "hole":
            import re as _re
            try:
                label = F.hole_dims(self.feature["params"])[3]
                base = _re.sub(r"\s*\(.*\)$", "", self.feature["name"])
                self.feature["name"] = f"{base} ({label})"
            except Exception:
                pass
        if self.ftype == "measure_value":
            p = self.feature["params"]
            p["name"] = str(p.get("name", "")).strip().lstrip("#")
        if self.ftype == "variable":
            p = self.feature["params"]
            name = str(p.get("name", "")).strip().lstrip("#")
            p["name"] = name
            if self.feature["name"].startswith(("Variable", "#")):
                self.feature["name"] = f"#{name} = {p.get('expr', '')}"
        self.accepted.emit()

    def reject(self):
        self._timer.stop()
        self._stop_shift_filter()
        if self.ftype == "measure_value":
            self.main.viewport.measure_line = None
        self.rejected.emit()

    def _stop_shift_filter(self):
        """Let go of the app-wide key filter and the view's hover signal (a closed dialog may live on until Qt
        deletes it later: it mustn't keep listening meanwhile)."""
        if self._mc_on() and not self.__dict__.get("_mc_stopped"):
            self._mc_stopped = True
            try:
                QApplication.instance().removeEventFilter(self)
            except Exception:
                pass
            try:
                self.main.viewport.hoverChanged.disconnect(self._mc_hovered)
            except (RuntimeError, TypeError):
                pass


class SketchDialog(_ResizableFrame):
    """The small Sketch panel: plane selection and display toggles."""
    accepted = Signal()
    rejected = Signal()
    planePicked = Signal(object)

    def __init__(self, main, feature, has_plane):
        super().__init__(main.viewport)
        self.setObjectName("featureDialog")
        self._init_resizable(260)
        self.main = main
        self.feature = feature
        sh = QGraphicsDropShadowEffect(self)
        sh.setBlurRadius(18)
        sh.setOffset(0, 3)
        sh.setColor(QColor(0, 0, 0, 60))
        self.setGraphicsEffect(sh)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 10)
        lay.setSpacing(6)
        head = QHBoxLayout()
        ic = QLabel()
        ic.setPixmap(icon("sketch").pixmap(20, 20))
        head.addWidget(ic)
        self.title = QLineEdit(feature["name"])
        self.title.setStyleSheet("QLineEdit { border: none; font-weight: 700; background: transparent; }"
                                 "QLineEdit:focus { border: 1px solid #1f6fd1; background: white; }")
        head.addWidget(self.title, 1)
        ok = dialog_button(QToolButton(), "ok")
        ok.setToolTip(tr("Finish sketch"))
        ok.clicked.connect(self.accepted.emit)
        cancel = dialog_button(QToolButton(), "cancel")
        cancel.setToolTip(tr("Cancel sketch"))
        cancel.clicked.connect(self.rejected.emit)
        head.addWidget(ok)
        head.addWidget(cancel)
        lay.addLayout(head)
        self.plane_field = SelectionField("plane", tr("Sketch plane"), {"plane"}, multi=False)
        self.plane_field.activated.connect(self._activate)
        # its plane taken out (the ×): the box waits for another one straight away (#88)
        self.plane_field.changed.connect(lambda: None if self.plane_field.items else self._activate(self.plane_field))
        lay.addWidget(self.plane_field)
        # the display toggles keep their last setting from one sketch to the next (MainWindow._sketch_display_toggles)
        self.show_cons = QCheckBox(tr("Show constraints"))
        self.show_cons.setChecked(str(main.settings.value("sketch_show_constraints", "true")).lower() != "false")
        self.show_regions = QCheckBox(tr("Show sketch regions"))
        self.show_regions.setChecked(str(main.settings.value("sketch_show_regions", "true")).lower() != "false")
        self.see_through = QCheckBox(tr("See through solids while sketching"))
        self.see_through.setChecked(str(main.settings.value("sketch_see_through", "true")).lower() != "false")
        lay.addWidget(self.show_cons)
        lay.addWidget(self.show_regions)
        lay.addWidget(self.see_through)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setStyleSheet("color:#4b5563;")
        lay.addWidget(self.status)
        self.plane_field.items = [("plane", feature["params"]["plane"])] if has_plane else []
        self.plane_field.refresh(main.doc)
        if not has_plane:
            self._activate(self.plane_field)
        self.adjustSize()
        self.move(12, 12)
        self.show()

    def _activate(self, f):
        f.set_active(True)
        f.refresh(self.main.doc)
        main = self.main
        main.viewport.select_filter = {"plane", "face"}
        main.viewport.sketcher = None
        main.sketch_waiting_for_plane = True
        if getattr(main, "sketcher", None) is not None:
            # already sketching (its plane was taken out, #88): what's drawn is kept, and the next plane or flat
            # face clicked — in the view or the feature list — is the one it goes on
            main.sketcher = None
            main.viewport.pick_handler = self.handle_pick
            main.viewport.status_text = "Select a plane or planar face to sketch on"
            self.set_status(tr("Select a plane or a planar face in the graphics area."))
            main.viewport.update()

    def handle_pick(self, pick):
        item = pick_to_item(self.main.viewport, pick, {"plane", "sketch_plane"}, getattr(self.main.doc, "state", None))
        if item:
            self.plane_field.items = [item]
            self.plane_field.set_active(False)
            self.plane_field.refresh(self.main.doc)
            self.planePicked.emit(item[1])

    def set_status(self, text, ok=False):
        self.status.setText(text)
        self.status.setStyleSheet("color:%s;" % (theme.OK_GREEN if ok else theme.TEXT_MUTED))
