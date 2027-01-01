"""Left-hand panels: the feature list (with rollback bar) and the parts list."""
from __future__ import annotations

import weakref

from PySide6.QtCore import Qt, Signal, QSize, QRect, QPointF
from PySide6.QtGui import QColor, QIcon, QPixmap, QPainter, QFont, QBrush, QPainterPath, QPen, QMouseEvent
from PySide6.QtWidgets import (
    QTabBar, QWidget, QVBoxLayout, QLabel, QListWidget, QListWidgetItem, QLineEdit, QFrame, QAbstractItemView,
    QMenu, QHBoxLayout, QToolButton, QStyledItemDelegate, QStyleOptionViewItem, QStyle,
)

from .. import kernel as K
from .. import features as F
from ..i18n import N_, tr
from ..features import part_kind
from .icons import icon
from . import theme, pyfeature_ui

ROLE_KIND = Qt.UserRole
ROLE_ID = Qt.UserRole + 1
ROLE_EYE = Qt.UserRole + 2        # None (no eye), "shown" or "hidden"
ROLE_INDENT = Qt.UserRole + 3     # True for a feature shown inside a folder
ROLE_OPEN = Qt.UserRole + 4       # a folder row: True if expanded
ROLE_RELATED = Qt.UserRole + 5    # a feature row: True while it made what's picked in the view (drawn as a band)
ROLE_EDITING = Qt.UserRole + 6    # a feature row: True while its dialog / sketch is open (shaded)
ROLE_MARK = Qt.UserRole + 7       # a feature row's dependency state ("live", "update available v2", ...), or None
CHEVRON_W = 16                    # px: the expand / collapse arrow at the left of a folder row
INDENT_W = 20                     # px: how far a folder's features are indented
STD_PLANES = ("Top", "Front", "Right")


def swatch(color, size=14):
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(QColor.fromRgbF(*color))
    p.setPen(QColor(90, 100, 115))
    p.drawRoundedRect(1, 1, size - 2, size - 2, 3, 3)
    p.end()
    return QIcon(pm)


EYE_SPACE = 28        # px kept clear at the right of a row for its eye


def eye_rect(row_rect, right=None):
    """Where a row's show / hide eye sits: at its right-hand end, like Onshape. `right` is the visible right edge
    of the list, so the eye stays in view even when a long name makes the row wider than the panel."""
    r = row_rect.right() if right is None else min(row_rect.right(), right)
    return QRect(r - 24, row_rect.center().y() - 8, 18, 16)


def paint_eye(p, r, hidden, hover):
    """An eye (shown) or a crossed-out eye (hidden)."""
    p.save()
    p.setRenderHint(QPainter.Antialiasing)
    col = QColor("#1f6fd1") if hover else QColor("#5f6b7a")
    if hidden and not hover:
        col = QColor("#a3acb8")
    pen = QPen(col, 1.6)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    cx, cy, w, h = r.center().x() + 0.5, r.center().y() + 0.5, r.width() - 2, r.height() * 0.55
    path = QPainterPath(QPointF(cx - w / 2, cy))
    path.quadTo(QPointF(cx, cy - h), QPointF(cx + w / 2, cy))
    path.quadTo(QPointF(cx, cy + h), QPointF(cx - w / 2, cy))
    p.drawPath(path)
    p.setBrush(col)
    p.drawEllipse(QPointF(cx, cy), 2.4, 2.4)
    if hidden:
        p.drawLine(QPointF(cx - w / 2 + 1, cy + h - 0.5), QPointF(cx + w / 2 - 1, cy - h + 0.5))
    p.restore()


def chevron_rect(row_rect):
    return QRect(row_rect.left() + 2, row_rect.center().y() - 6, CHEVRON_W - 4, 12)


def paint_chevron(p, r, open_):
    """The folder row's arrow: pointing right when closed, down when open."""
    p.save()
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QPen(QColor("#5f6b7a"), 1.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    c = QPointF(r.center().x() + 0.5, r.center().y() + 0.5)
    if open_:
        pts = [QPointF(c.x() - 4, c.y() - 2), QPointF(c.x(), c.y() + 2), QPointF(c.x() + 4, c.y() - 2)]
    else:
        pts = [QPointF(c.x() - 2, c.y() - 4), QPointF(c.x() + 2, c.y()), QPointF(c.x() - 2, c.y() + 4)]
    p.drawPolyline(pts)
    p.restore()


class _EyeDelegate(QStyledItemDelegate):
    """Draws the row as usual, plus Onshape's eye at the right: on the row under the mouse, and always (faint and
    crossed out) on rows that are hidden."""

    def __init__(self, view):
        super().__init__(view)
        self.view = view

    def paint(self, p, opt, index):
        state = index.data(ROLE_EYE)
        right = self.view.viewport().rect().right()
        # the row's background across its full (visible) width, then the icon and text in the space left of the
        # eye column, so a long name is shortened with "…" instead of running under (or pushing out) the eye
        o = QStyleOptionViewItem(opt)
        self.initStyleOption(o, index)
        o.rect = QRect(opt.rect.left(), opt.rect.top(), min(opt.rect.right(), right) - opt.rect.left() + 1,
                       opt.rect.height())
        style = self.view.style()
        style.drawPrimitive(QStyle.PE_PanelItemViewItem, o, p, self.view)
        if index.data(ROLE_EDITING):
            p.fillRect(o.rect, QColor(theme.SELECTED_ROW))      # the feature being edited (style sheet: see below)
        elif index.data(ROLE_RELATED) and not (opt.state & QStyle.State_Selected):
            # the feature that made what's picked in the view: a light band (painted here — the list's style
            # sheet styles rows itself, so a row's own background colour would never show)
            band = QColor(self.view.palette().highlight().color())
            band.setAlpha(70)
            p.fillRect(o.rect, band)
        is_folder = index.data(ROLE_KIND) in ("folder", "group")
        if is_folder:
            paint_chevron(p, chevron_rect(opt.rect), bool(index.data(ROLE_OPEN)))
            o.rect = o.rect.adjusted(CHEVRON_W, 0, 0, 0)
        elif index.data(ROLE_INDENT):
            o.rect = o.rect.adjusted(CHEVRON_W + INDENT_W, 0, 0, 0)
        if state:
            o.rect = o.rect.adjusted(0, 0, -EYE_SPACE, 0)
        o.textElideMode = Qt.ElideRight
        style.drawControl(QStyle.CE_ItemViewItem, o, p, self.view)
        if not state:
            return
        hover_row = getattr(self.view, "_eye_hover_row", -1) == index.row()
        if hover_row or state == "hidden":
            over = hover_row and getattr(self.view, "_eye_over", False)
            paint_eye(p, eye_rect(opt.rect, right), state == "hidden", over)


class _EyeMixin:
    """Gives a list the show / hide eye: hovering a row shows it, clicking it toggles that item's visibility."""

    def _eye_setup(self):
        self._eye_hover_row = -1
        self._eye_over = False
        self.setMouseTracking(True)
        self.setItemDelegate(_EyeDelegate(self))
        # names are shortened to fit rather than scrolled sideways, which would carry the eyes out of view
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setTextElideMode(Qt.ElideRight)

    def _eye_hit(self, pos):
        it = self.itemAt(pos)
        if it is None or not it.data(ROLE_EYE):
            return None
        r = eye_rect(self.visualItemRect(it), self.viewport().rect().right())
        return it if r.adjusted(-3, -3, 3, 3).contains(pos) else None

    def _eye_track(self, pos):
        it = self.itemAt(pos)
        row = self.row(it) if it is not None else -1
        over = self._eye_hit(pos) is not None
        if row != self._eye_hover_row or over != self._eye_over:
            self._eye_hover_row, self._eye_over = row, over
            self.viewport().update()
        if over:
            it = self.itemAt(pos)
            name = it.text()
            self.viewport().setToolTip((tr("Show {name}") if it.data(ROLE_EYE) == "hidden" else tr("Hide {name}"))
                                       .format(name=name))
            self.viewport().setCursor(Qt.PointingHandCursor)
        else:
            # a name shortened with "…" shows in full on hover
            it = self.itemAt(pos)
            self.viewport().setToolTip(it.toolTip() or it.text() if it is not None else "")
            self.viewport().unsetCursor()

    def _eye_leave(self):
        if self._eye_hover_row != -1:
            self._eye_hover_row, self._eye_over = -1, False
            self.viewport().update()


def adding_click(view, e):
    """Clicks in the feature and parts lists add to the selection, as in Onshape: a plain click on a row picks it as
    well (or drops it, if it was picked), like Ctrl+click. Shift+click still picks a run; a click on empty space
    still clears. Returns the event to hand on to the list."""
    if e.button() == Qt.LeftButton and e.modifiers() == Qt.NoModifier and \
            view.itemAt(e.position().toPoint()) is not None:
        return QMouseEvent(e.type(), e.position(), e.scenePosition(), e.globalPosition(), e.button(), e.buttons(),
                           Qt.ControlModifier)
    return e


class RollbackBar(QFrame):
    def __init__(self):
        super().__init__()
        self.setFixedHeight(8)
        self.setStyleSheet("background: #1f6fd1; border-radius: 2px; margin: 2px 4px;")
        self.setToolTip(tr("Rollback bar — drag to roll the model back"))
        self.setCursor(Qt.SizeVerCursor)


RECOVERED_TIP = N_("Recovered: a reference in this feature has no element name, so it was matched by its "
                 "shape and may point at the wrong element. Re-select it to store its name.")


def _warning_icon(size=32):
    """The warning marker of a feature whose reference was recovered by signature: an amber triangle."""
    ic = QIcon()
    for scale in (1, 2):
        pm = QPixmap(size * scale, size * scale)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        p.scale(size * scale / 32, size * scale / 32)
        p.setPen(QPen(QColor("#8a5100"), 1.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(QColor("#f9ab00"))
        p.drawPolygon([QPointF(16, 4), QPointF(29, 27), QPointF(3, 27)])
        p.setPen(QPen(QColor("#3c2600"), 2.4, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(16, 11), QPointF(16, 19))
        p.drawPoint(QPointF(16, 23.2))
        p.end()
        pm.setDevicePixelRatio(scale)
        ic.addPixmap(pm)
    return ic


ROLE_STATUS = Qt.UserRole + 8     # a Context row's status: "current", "out of date" or "assembly missing"


def _mark_context_row(it, status):
    """A Context feature's row: the status goes after the name unless it is current."""
    it.setData(ROLE_STATUS, status)
    if status and status != "current":
        it.setText(f"{it.text()} ({tr(status)})")
        it.setToolTip(tr("Context {status}: use Update context to recapture it from the Assembly").format(
            status=tr(status)) if status == "out of date"
            else tr("The Assembly or instance this Context came from is missing"))
        if it.foreground().color() != QColor("#d93025"):
            it.setForeground(QColor("#b06000"))


class _SpaceMixin:
    """Space in a list is handed on (as `spacePressed`) to clear the selection everywhere, as it does in the view.
    Qt's own use of it would only select the current row again."""

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Space and not e.modifiers() & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier):
            if not e.isAutoRepeat():
                self.spacePressed.emit()
            e.accept()
            return
        super().keyPressEvent(e)


class FeatureList(_EyeMixin, _SpaceMixin, QListWidget):
    spacePressed = Signal()
    eyeClicked = Signal(str)                 # "std_plane:Top" / "feature:F3"
    editRequested = Signal(str)
    contextRequested = Signal(str, object)   # kind+id, global pos
    orderChanged = Signal(list, int, dict)   # feature ids in order, rollback index, feature id -> folder id
    folderToggled = Signal(str)              # folder id: expand / collapse
    planeClicked = Signal(str)
    featureHovered = Signal(object)          # feature id under the mouse, or None

    def __init__(self):
        super().__init__()
        self.setMouseTracking(True)
        self._hover_fid = None
        self.itemEntered.connect(self._entered)
        self.setDragDropMode(QAbstractItemView.InternalMove)
        self.setDefaultDropAction(Qt.MoveAction)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setIconSize(QSize(18, 18))
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._ctx)
        self.itemDoubleClicked.connect(self._dbl)
        self.itemClicked.connect(self._clicked)
        self._filter = ""
        self.context_status = None       # callable(fid) -> status text of a Context feature (the main window sets it)
        self._folder_of = {}
        self._default_open = True            # the "Default geometry" group (origin and the three planes)
        self._related = set()                # features that made what's picked in the view (marked, not selected)
        self._editing = None
        self._eye_setup()
        # True from a press the eye or a folder's chevron took until its release: that press's moves and release
        # stay away from QListWidget, which would otherwise drag-select from its last anchor (every row above)
        self._press_taken = False
        # scroll position: kept across a refill, remembered per document across tab switches; a new document
        # opens scrolled to the bottom, where the newest features and the rollback bar are
        self._shown_doc = None           # weakref to the document the rows show
        self._shown_count = 0            # how many features it had then
        self._scroll_of = weakref.WeakKeyDictionary()   # document -> (scroll value, was at the bottom)

    def _at_bottom(self):
        sb = self.verticalScrollBar()
        return sb.value() >= sb.maximum()

    def _remember_scroll(self):
        doc = self._shown_doc() if self._shown_doc is not None else None
        if doc is not None:
            try:
                self._scroll_of[doc] = (self.verticalScrollBar().value(), self._at_bottom())
            except TypeError:            # a document that cannot be weakly referenced: nothing to remember
                pass
        return doc

    def _restore_scroll(self, doc, prev_doc):
        """After a refill: stay where the user was; jump to the end when a feature was added or this document
        has not been shown before; on a switch back to a document, go back to where it was left."""
        self.doItemsLayout()                         # the scroll range of the new rows, before setting a value
        sb = self.verticalScrollBar()
        n = len(doc.features)
        try:
            saved = self._scroll_of.get(doc)
        except TypeError:
            saved = None
        added = doc is prev_doc and n > self._shown_count
        if saved is None or added:
            rb = next((self.item(i) for i in range(self.count()) if self.item(i).data(ROLE_KIND) == "rollback"), None)
            if rb is not None and self.row(rb) < self.count() - 1:
                self.scrollToItem(rb)                # rolled back: keep the bar (and the new feature above it) in view
            else:
                self.scrollToBottom()
        elif saved[1]:
            self.scrollToBottom()
        else:
            sb.setValue(min(saved[0], sb.maximum()))
        try:
            self._shown_doc = weakref.ref(doc)
        except TypeError:
            self._shown_doc = None
        self._shown_count = n

    def resizeEvent(self, e):
        at_bottom = self._at_bottom()
        super().resizeEvent(e)
        if at_bottom:                                # the panel grew or shrank: the end stays in view
            self.scrollToBottom()

    def mark_related(self, fids):
        """Mark the features that made what's picked in the view — a light band on their rows, as Onshape does
        when you click a face or edge — without selecting them."""
        fids = set(fids)
        if fids != self._related:
            self._related = fids
            self._apply_related()

    def _apply_related(self):
        for i in range(self.count()):
            it = self.item(i)
            kind = it.data(ROLE_KIND)
            if kind in ("feature", "std_plane"):
                key = it.data(ROLE_ID) if kind == "feature" else f"std:{it.data(ROLE_ID)}"   # (Top, Front, Right)
                on = key in self._related and it.data(ROLE_ID) != self._editing
                if bool(it.data(ROLE_RELATED)) != on:
                    it.setData(ROLE_RELATED, on)
        self.viewport().update()

    def populate(self, doc, editing_id=None, marks=None, pending=None):
        """marks: feature id -> dependency state of a Derived, reference or Context row (I6.3).
        pending: (feature, index) of a feature that is being made (its dialog or sketch is open) — shown in
        bold where it will go, as Onshape does, though it isn't in the document until it's confirmed."""
        if isinstance(marks, tuple):     # populate(doc, editing, (feature, index)): a pending feature, not marks
            marks, pending = None, marks
        prev_doc = self._remember_scroll()
        # a refill of the same document (an eye toggled, a rename, a rebuild) keeps the rows that were selected
        keep = {(it.data(ROLE_KIND), it.data(ROLE_ID)) for it in self.selectedItems()
                if it.data(ROLE_ID) is not None} if prev_doc is doc else set()
        self.blockSignals(True)
        self._editing = editing_id
        self.clear()
        self._folder_of = {f["id"]: f.get("folder") for f in doc.features}
        bold = QFont()
        bold.setBold(True)
        # like Onshape: the origin and the three planes sit in a "Default geometry" group that folds away
        g = QListWidgetItem(tr("Default geometry"))
        g.setData(ROLE_KIND, "group")
        g.setData(ROLE_ID, "default")
        g.setData(ROLE_OPEN, self._default_open)
        g.setFlags(Qt.ItemIsEnabled)
        g.setToolTip(tr("The origin and the Top, Front and Right planes (click the arrow to fold them away)"))
        self.addItem(g)
        it = QListWidgetItem(icon("origin"), tr("Origin"))
        it.setData(ROLE_KIND, "origin")
        it.setData(ROLE_ID, "Origin")
        it.setData(ROLE_INDENT, True)
        it.setFlags(Qt.ItemIsEnabled)
        # its own eye, like the planes' (#92)
        it.setData(ROLE_EYE, "hidden" if "Origin" in doc.hidden_features else "shown")
        if "Origin" in doc.hidden_features:
            it.setForeground(QColor("#9aa3ae"))
        self.addItem(it)
        it.setHidden(not self._default_open)
        for name in STD_PLANES:
            it = QListWidgetItem(icon("plane"), name)
            it.setData(ROLE_KIND, "std_plane")
            it.setData(ROLE_ID, name)
            it.setData(ROLE_INDENT, True)
            it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            it.setData(ROLE_EYE, "hidden" if name in doc.hidden_features else "shown")
            if name in doc.hidden_features:
                it.setForeground(QColor("#9aa3ae"))
            self.addItem(it)
            it.setHidden(not self._default_open)
        active = doc.active_count()
        notices = pyfeature_ui.notices_for(doc)
        feats = doc.features
        folders = getattr(doc, "folders", {}) or {}
        flt = self._filter.lower()
        # a folder is shown open when it is expanded, the filter is on, the rollback bar or the feature being
        # edited is inside it — so neither is ever tucked out of sight
        forced = set()
        if 0 < active < len(feats) and feats[active].get("folder") and \
                feats[active].get("folder") == feats[active - 1].get("folder"):
            forced.add(feats[active]["folder"])
        for f in feats:
            if f["id"] == editing_id and f.get("folder"):
                forced.add(f["folder"])
        prev_folder = None
        new_at = None
        if pending is not None:
            new_at = min(max(int(pending[1]), 0), len(feats))
        for i, f in enumerate(feats):
            if i == new_at:
                self._add_pending(pending[0])
            if i == active:
                self._add_rollback()
            fo = f.get("folder") if f.get("folder") in folders else None
            name_hit = not flt or flt in f["name"].lower()
            folder_hit = bool(fo) and bool(flt) and flt in folders[fo]["name"].lower()
            if fo and fo != prev_folder:
                members = [g for g in feats if g.get("folder") == fo]
                if not flt or folder_hit or any(flt in g["name"].lower() for g in members):
                    self._add_folder(doc, fo, folders[fo], members, fo in forced or bool(flt))
            prev_folder = fo
            if not (name_hit or folder_hit):
                continue
            text = f["name"]
            if f["type"] == "measure_value":
                from ..measure_value import label as _mv_label
                text = _mv_label(f, doc.state)
            it = QListWidgetItem(icon(F.door_kind(f)), text)
            it.setData(ROLE_KIND, "feature")
            it.setData(ROLE_ID, f["id"])
            it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsDragEnabled)
            if fo:
                it.setData(ROLE_INDENT, True)
            if f["type"] in ("sketch", "plane", "axis", "canvas"):
                it.setData(ROLE_EYE, "hidden" if f["id"] in doc.hidden_features else "shown")
            err = doc.errors.get(f["id"])
            warn = getattr(doc, "warnings", {}).get(f["id"])
            if err:
                it.setForeground(QColor("#d93025"))
                it.setIcon(icon("error"))
                it.setToolTip(err)
            elif warn:                                   # it worked, but left something out (#111): what it left
                it.setForeground(QColor("#b45309"))      # out is said first, then that a reference was a best guess
                recovered = f["id"] in getattr(doc.state, "recovered", ()) and not f.get("suppressed")
                if recovered:
                    it.setIcon(_warning_icon())
                it.setToolTip("⚠ " + warn + ("\n" + tr(RECOVERED_TIP) if recovered else ""))
            elif f["id"] in getattr(doc.state, "recovered", ()) and not f.get("suppressed"):
                # a reference found only by its geometric signature: the result is a best guess
                it.setForeground(QColor("#b06000"))
                it.setIcon(_warning_icon())
                it.setToolTip(tr(RECOVERED_TIP))
            elif f.get("suppressed"):
                it.setForeground(QColor("#9aa3ae"))
                font = QFont()
                font.setStrikeOut(True)
                it.setFont(font)
                it.setToolTip(tr("Suppressed"))
            elif i >= active:
                it.setForeground(QColor("#9aa3ae"))
                it.setToolTip(tr("Rolled back"))
            elif f["id"] in doc.hidden_features:
                it.setForeground(QColor("#8a94a3"))
            if f["id"] in notices and not it.toolTip():      # plugin notice: not errored, suppressed or rolled back
                it.setForeground(QColor(pyfeature_ui.NOTICE_COLOR))
                it.setToolTip(notices[f["id"]])
            if f["type"] == "context" and self.context_status is not None and not err:
                _mark_context_row(it, self.context_status(f["id"]))
            if f["id"] == editing_id:
                it.setData(ROLE_EDITING, True)
                it.setFont(bold)
            mark = (marks or {}).get(f["id"])           # I6.3: the state of a Derived, reference or Context row
            if mark:
                it.setData(ROLE_MARK, mark)
                it.setText(f"{f['name']}   [{mark}]")
            self.addItem(it)
            if fo and not (folders[fo].get("open", True) or fo in forced or flt):
                it.setHidden(True)
        if new_at is not None and new_at >= len(feats):
            self._add_pending(pending[0])
        if active >= len(doc.features):
            self._add_rollback()
        if keep:
            for i in range(self.count()):
                it = self.item(i)
                if (it.data(ROLE_KIND), it.data(ROLE_ID)) in keep:
                    it.setSelected(True)
        self._related &= {f["id"] for f in doc.features} | {f"std:{n}" for n in STD_PLANES}
        if self._related:
            self._apply_related()
        self.blockSignals(False)
        self._restore_scroll(doc, prev_doc)

    def _add_pending(self, f):
        """The row of the feature being made: bold, like one being edited, but not yet a real row (it can't be
        dragged, picked or opened until it's confirmed)."""
        bold = QFont()
        bold.setBold(True)
        it = QListWidgetItem(icon(f["type"]), f.get("name") or f["type"].title())
        it.setData(ROLE_KIND, "pending")
        it.setData(ROLE_ID, f.get("id"))
        it.setData(ROLE_EDITING, True)
        it.setFont(bold)
        it.setFlags(Qt.ItemIsEnabled)
        it.setToolTip(tr("Being made — confirm (✓) to add it, or cancel"))
        self.addItem(it)

    def set_pending_name(self, name):
        """Follow a rename typed in the dialog of the feature being made."""
        for i in range(self.count()):
            it = self.item(i)
            if it.data(ROLE_KIND) == "pending" and name and it.text() != name:
                it.setText(name)

    def _add_folder(self, doc, fo, info, members, force_open):
        open_ = bool(info.get("open", True)) or force_open
        it = QListWidgetItem(icon("folder"), f"{info['name']} ({len(members)})")
        it.setData(ROLE_KIND, "folder")
        it.setData(ROLE_ID, fo)
        it.setData(ROLE_OPEN, open_)
        it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsDropEnabled)
        errs = [doc.errors[g["id"]] for g in members if g["id"] in doc.errors]
        if errs:
            it.setForeground(QColor("#d93025"))
            it.setIcon(icon("error"))
            it.setToolTip(tr("{n} feature(s) in this folder failed:").format(n=len(errs)) + "\n" + "\n".join(errs[:5]))
        elif members and all(g.get("suppressed") for g in members):
            it.setForeground(QColor("#9aa3ae"))
            font = QFont()
            font.setStrikeOut(True)
            it.setFont(font)
            it.setToolTip(tr("All suppressed"))
        self.addItem(it)

    def folder_layout(self):
        """Which folder each feature belongs to, read from the rows as they now stand (after a drag). A feature
        is in a folder when it sits right under the folder row, or between two of the folder's features;
        a feature dragged anywhere else leaves its folder."""
        rows = []
        for i in range(self.count()):
            it = self.item(i)
            k = it.data(ROLE_KIND)
            if k in ("feature", "folder"):
                rows.append((k, it.data(ROLE_ID)))
        old = self._folder_of
        out = {}
        for j, (k, ident) in enumerate(rows):
            if k != "feature":
                continue
            prev = rows[j - 1] if j > 0 else None
            nxt = next((r for r in rows[j + 1:] if r[0] == "feature"), None)
            prev_fo = None
            if prev is not None:
                prev_fo = prev[1] if prev[0] == "folder" else out.get(prev[1])
            mine = old.get(ident)
            if prev is not None and prev[0] == "folder":
                out[ident] = prev[1]
            elif prev_fo and nxt is not None and old.get(nxt[1]) == prev_fo:
                out[ident] = prev_fo                      # between two of the folder's features
            elif mine and mine == prev_fo:
                out[ident] = mine                         # still right after its own folder's features
            else:
                out[ident] = None
        return out

    def _entered(self, it):
        k = it.data(ROLE_KIND) if it is not None else None
        # a feature's id; the default planes and the origin are highlighted too ("std:Top", "origin")
        fid = it.data(ROLE_ID) if k == "feature" else f"std:{it.data(ROLE_ID)}" if k == "std_plane" else \
            "origin" if k == "origin" else None
        if fid != self._hover_fid:
            self._hover_fid = fid
            self.featureHovered.emit(fid)

    def toggle_default_geometry(self):
        self._default_open = not self._default_open
        for i in range(self.count()):
            it = self.item(i)
            k = it.data(ROLE_KIND)
            if k == "group":
                it.setData(ROLE_OPEN, self._default_open)
            elif k in ("origin", "std_plane"):
                it.setHidden(not self._default_open)
        self.viewport().update()

    def _chevron_hit(self, pos):
        it = self.itemAt(pos)
        if it is None or it.data(ROLE_KIND) not in ("folder", "group"):
            return None
        r = self.visualItemRect(it)
        return it if pos.x() < r.left() + CHEVRON_W + 2 else None

    def mousePressEvent(self, e):
        pos = e.position().toPoint()
        it = self._eye_hit(pos) if e.button() == Qt.LeftButton else None
        if it is not None:
            self._press_taken = True                 # the eye shows / hides; the selection is left as it was
            self.eyeClicked.emit(f"{it.data(ROLE_KIND)}:{it.data(ROLE_ID)}")
            e.accept()
            return
        it = self._chevron_hit(pos) if e.button() == Qt.LeftButton else None
        if it is None and e.button() == Qt.LeftButton:
            row = self.itemAt(pos)
            it = row if row is not None and row.data(ROLE_KIND) == "group" else None    # the whole row folds
        if it is not None:
            self._press_taken = True
            if it.data(ROLE_KIND) == "group":
                self.toggle_default_geometry()
            else:
                self.folderToggled.emit(it.data(ROLE_ID))
            e.accept()
            return
        self._press_taken = False
        if self.itemAt(pos) is None and e.button() == Qt.LeftButton:
            self.clearSelection()                    # a click on empty space below the rows clears the selection
        super().mousePressEvent(adding_click(self, e))

    def mouseReleaseEvent(self, e):
        if self._press_taken:
            self._press_taken = False
            e.accept()
            return
        super().mouseReleaseEvent(adding_click(self, e))

    def mouseDoubleClickEvent(self, e):
        pos = e.position().toPoint()
        if self._eye_hit(pos) is not None or self._chevron_hit(pos) is not None:
            e.accept()
            return
        it = self.itemAt(pos)
        if it is not None and it.data(ROLE_KIND) == "group":
            e.accept()
            return
        if it is not None and it.data(ROLE_KIND) == "folder":
            self.folderToggled.emit(it.data(ROLE_ID))
            e.accept()
            return
        super().mouseDoubleClickEvent(e)

    def mouseMoveEvent(self, e):
        if not (self._press_taken and e.buttons() & Qt.LeftButton):
            super().mouseMoveEvent(e)
        self._eye_track(e.position().toPoint())
        if self.itemAt(e.position().toPoint()) is None and self._hover_fid is not None:
            self._hover_fid = None
            self.featureHovered.emit(None)

    def leaveEvent(self, e):
        super().leaveEvent(e)
        self._eye_leave()
        if self._hover_fid is not None:
            self._hover_fid = None
            self.featureHovered.emit(None)

    def _add_rollback(self):
        it = QListWidgetItem()
        it.setData(ROLE_KIND, "rollback")
        it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsDragEnabled | Qt.ItemIsSelectable)
        it.setSizeHint(QSize(10, 12))
        self.addItem(it)
        self.setItemWidget(it, RollbackBar())

    def set_filter(self, text):
        self._filter = text

    def dropEvent(self, e):
        super().dropEvent(e)
        ids, rb, seen_bar = [], None, False
        for i in range(self.count()):
            it = self.item(i)
            k = it.data(ROLE_KIND)
            if k == "feature":
                ids.append(it.data(ROLE_ID))
            elif k == "rollback":
                rb = len(ids)
        if rb is None:
            rb = len(ids)
        self.orderChanged.emit(ids, rb, self.folder_layout())

    def _dbl(self, it):
        if it.data(ROLE_KIND) == "feature":
            self.editRequested.emit(it.data(ROLE_ID))

    def _clicked(self, it):
        if it.data(ROLE_KIND) == "std_plane":
            self.planeClicked.emit("std:" + it.data(ROLE_ID))
        elif it.data(ROLE_KIND) == "feature":
            self.planeClicked.emit("feature:" + it.data(ROLE_ID))

    def _ctx(self, pos):
        it = self.itemAt(pos)
        if it is None:
            return
        k = it.data(ROLE_KIND)
        if k in ("feature", "std_plane", "origin", "folder"):
            self.contextRequested.emit(f"{k}:{it.data(ROLE_ID)}", self.viewport().mapToGlobal(pos))

    def selected_feature_ids(self):
        """Selected features, in list order; a selected folder row counts as all of its features."""
        folders = {it.data(ROLE_ID) for it in self.selectedItems() if it.data(ROLE_KIND) == "folder"}
        out = []
        for i in range(self.count()):
            it = self.item(i)
            if it.data(ROLE_KIND) != "feature":
                continue
            fid = it.data(ROLE_ID)
            if it.isSelected() or self._folder_of.get(fid) in folders:
                out.append(fid)
        return out

    def selected_folder_ids(self):
        return [it.data(ROLE_ID) for it in self.selectedItems() if it.data(ROLE_KIND) == "folder"]


class PartsList(_EyeMixin, _SpaceMixin, QListWidget):
    spacePressed = Signal()
    eyeClicked = Signal(str)                 # part id
    partClicked = Signal(str, bool)
    contextRequested = Signal(str, object)
    groupEyeClicked = Signal(object)         # the ids of the heading's parts
    groupContextRequested = Signal(object, object)
    KINDS = (("solid", N_("Solids")), ("compound", N_("Compounds")), ("surface", N_("Surfaces")),
             ("curve", N_("Curves")))

    def __init__(self):
        super().__init__()
        self._closed = set()                 # the kinds whose heading is closed up
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setIconSize(QSize(14, 14))
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._ctx)
        self.itemClicked.connect(lambda it: self.partClicked.emit(it.data(ROLE_ID), False)
                                 if it.data(ROLE_KIND) == "part" else None)
        self._related = set()                # parts whose faces, edges … are picked in the view (marked, not selected)
        self._eye_setup()
        self._press_taken = False                    # as FeatureList: an eye press never drag-selects

    def mousePressEvent(self, e):
        it = self._eye_hit(e.position().toPoint()) if e.button() == Qt.LeftButton else None
        self._press_taken = it is not None
        if it is not None:
            if it.data(ROLE_KIND) == "group":
                self.groupEyeClicked.emit(self.group_ids(it))
            else:
                self.eyeClicked.emit(it.data(ROLE_ID))
            e.accept()
            return
        if self._group_pressed(e):
            return
        super().mousePressEvent(adding_click(self, e))

    def mouseDoubleClickEvent(self, e):
        # the second click of a quick pair: on an eye or a heading it counts as another click
        if self._eye_hit(e.position().toPoint()) is not None:
            self.mousePressEvent(e)
        elif not self._group_pressed(e):
            super().mouseDoubleClickEvent(e)

    def _group_pressed(self, e):
        """A click on a heading opens it or closes it up, and leaves the selection alone."""
        it = self.itemAt(e.position().toPoint())
        if it is None or it.data(ROLE_KIND) != "group":
            return False
        if e.button() == Qt.LeftButton:
            self._closed ^= {it.data(ROLE_ID)}
            self._apply_closed()
        e.accept()
        return True

    def _apply_closed(self):
        kind = None
        for i in range(self.count()):
            it = self.item(i)
            if it.data(ROLE_KIND) == "group":
                kind = it.data(ROLE_ID)
                it.setData(ROLE_OPEN, kind not in self._closed)
            else:
                it.setHidden(kind in self._closed)
        self._mark_headings()

    def _mark_headings(self):
        """A closed heading carries the light band for any related part inside it."""
        for it in self._headings():
            on = it.data(ROLE_ID) in self._closed and bool(self._related & set(self.group_ids(it)))
            if bool(it.data(ROLE_RELATED)) != on:
                it.setData(ROLE_RELATED, on)

    def _headings(self):
        return [self.item(i) for i in range(self.count()) if self.item(i).data(ROLE_KIND) == "group"]

    def group_ids(self, heading):
        """The ids of the parts under a heading row."""
        out = []
        for i in range(self.row(heading) + 1, self.count()):
            if self.item(i).data(ROLE_KIND) == "group":
                break
            out.append(self.item(i).data(ROLE_ID))
        return out

    def mouseReleaseEvent(self, e):
        if self._press_taken:
            self._press_taken = False
            e.accept()
            return
        super().mouseReleaseEvent(adding_click(self, e))

    def mouseMoveEvent(self, e):
        if not (self._press_taken and e.buttons() & Qt.LeftButton):
            super().mouseMoveEvent(e)
        self._eye_track(e.position().toPoint())

    def leaveEvent(self, e):
        super().leaveEvent(e)
        self._eye_leave()

    @staticmethod
    def is_surface_part(p):
        """A surface part: faces and no solid. A Context body is never listed as one (it keeps its marking under
        Parts, whatever its shape)."""
        return not p.reference and K.is_surface(p.shape)

    @staticmethod
    def kind_of(p):
        """The heading a part is listed under: its part_kind, except that a Context body is never listed as a
        surface or a curve (it keeps its marking among the solids, whatever its shape)."""
        kind = part_kind(p)
        return kind if not p.reference or kind in ("solid", "compound") else "solid"

    def select_parts(self, pids):
        """Show these parts as the selected ones (to match what's picked in the view), without signalling."""
        pids = set(pids)
        self.blockSignals(True)
        for i in range(self.count()):
            if self.item(i).data(ROLE_KIND) == "part":
                self.item(i).setSelected(self.item(i).data(ROLE_ID) in pids)
        self.blockSignals(False)
        self.viewport().update()

    def mark_related(self, pids):
        """Mark the parts that the faces, edges and vertices picked in the view belong to — the feature list's light
        band — without selecting them."""
        self._related = set(pids)
        for i in range(self.count()):
            it = self.item(i)
            if it.data(ROLE_KIND) != "part":
                continue
            on = it.data(ROLE_ID) in self._related
            if bool(it.data(ROLE_RELATED)) != on:
                it.setData(ROLE_RELATED, on)
        self._mark_headings()

    def populate(self, doc, state=None, made=()):
        """state: the model to list (default the document's); while a feature is being made, its preview, so
        the parts it makes show up straight away. made: ids of those new parts (shown in italics)."""
        self.blockSignals(True)
        self.clear()
        state = doc.state if state is None else state
        made = set(made)
        groups = {k: [] for k, _ in self.KINDS}
        for p in state.parts.values():
            groups[self.kind_of(p)].append(p)
        headed = sum(bool(g) for g in groups.values()) > 1       # a list of one kind needs no heading
        for kind, title in self.KINDS:
            parts = groups[kind]
            if headed and parts:
                it = QListWidgetItem(f"{tr(title)} ({len(parts)})")
                it.setData(ROLE_KIND, "group")
                it.setData(ROLE_ID, kind)
                it.setData(ROLE_EYE, "hidden" if all(p.id in doc.hidden_parts for p in parts) else "shown")
                it.setFlags(Qt.ItemIsEnabled)                    # (not selectable: it isn't a part)
                self.addItem(it)
            for p in parts:
                it = QListWidgetItem(swatch(p.color), p.name)
                it.setData(ROLE_KIND, "part")
                it.setData(ROLE_ID, p.id)
                it.setData(ROLE_INDENT, headed)
                it.setData(ROLE_EYE, "hidden" if p.id in doc.hidden_parts else "shown")
                if p.id in doc.hidden_parts:
                    it.setForeground(QColor("#9aa3ae"))
                    it.setToolTip(tr("Hidden"))
                if p.id in made:
                    font = QFont()
                    font.setItalic(True)
                    it.setFont(font)
                    it.setToolTip(tr("Being made by the feature you're editing"))
                if p.reference:             # a Context body: italic, named after its Context
                    cf = doc.feature(p.id.split("/")[0]) or {}
                    font = it.font()
                    font.setItalic(True)
                    it.setFont(font)
                    it.setToolTip(tr("Context body of {name}").format(name=cf.get("name") or tr("its Context"))
                                  + (": " + tr("hidden") if p.id in doc.hidden_parts else ""))
                    if cf.get("id") in doc.hidden_features:
                        it.setData(ROLE_EYE, "hidden")
                        it.setForeground(QColor("#9aa3ae"))
                        it.setToolTip(it.toolTip() + ": " + tr("the whole Context is hidden"))
                self.addItem(it)
        self._apply_closed()
        self.mark_related(self._related & set(state.parts))
        self.blockSignals(False)

    def _ctx(self, pos):
        it = self.itemAt(pos)
        if it is None:
            return
        if it.data(ROLE_KIND) == "group":
            self.groupContextRequested.emit(self.group_ids(it), self.viewport().mapToGlobal(pos))
        else:
            self.contextRequested.emit(it.data(ROLE_ID), self.viewport().mapToGlobal(pos))

    def selected_part_ids(self):
        return [it.data(ROLE_ID) for it in self.selectedItems() if it.data(ROLE_KIND) == "part"]


def _chevron_icon(open_, size=16):
    """The section header's arrow, drawn like a folder row's: down when open, right when closed."""
    ic = QIcon()
    for scale in (1, 2):
        pm = QPixmap(size * scale, size * scale)
        pm.fill(Qt.transparent)
        pm.setDevicePixelRatio(scale)
        p = QPainter(pm)
        paint_chevron(p, QRect(0, 0, size, size), open_)
        p.end()
        ic.addPixmap(pm)
    return ic


class SectionHeader(QToolButton):
    """A left-panel section title that opens and closes its section on a click. `text()` stays the plain
    title; the arrow is the icon. `toggled(open)` fires on a change."""

    def __init__(self, title, open_=True):
        super().__init__()
        self.setObjectName("sectionHeader")
        self.setText(title)
        self.setCheckable(True)
        self.setAutoRaise(True)
        self.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.setCursor(Qt.PointingHandCursor)
        self.toggled.connect(self._arrow)
        self.setChecked(open_)
        self._arrow(open_)

    def _arrow(self, open_):
        self.setIcon(_chevron_icon(open_))
        name = self.text().split(' (')[0]
        self.setToolTip(tr("Hide {name}").format(name=name) if open_ else tr("Show {name}").format(name=name))

    def is_open(self):
        return self.isChecked()


class LeftPanel(QWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName("leftpanel")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.feat_header = QLabel(tr("Features"))
        self.feat_header.setObjectName("sectionHeader")
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 6, 0)
        row.setSpacing(0)
        row.addWidget(self.feat_header, 1)
        self.new_folder_btn = QToolButton()
        self.new_folder_btn.setIcon(icon("new_folder", 18))
        self.new_folder_btn.setAutoRaise(True)
        self.new_folder_btn.setToolTip(tr("New folder from the selected features"))
        row.addWidget(self.new_folder_btn)
        lay.addLayout(row)
        self.filter = QLineEdit()
        self.filter.setObjectName("filter")
        self.filter.setPlaceholderText(tr("Filter by name"))
        lay.addWidget(self.filter)
        self.features = FeatureList()
        lay.addWidget(self.features, 3)
        sep = QFrame()
        sep.setFixedHeight(1)
        sep.setStyleSheet("background:#d5d9de;")
        lay.addWidget(sep)
        self.parts_header = SectionHeader(tr("Parts"))      # click to hide the parts and give the features the room
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 6, 0)
        row.setSpacing(0)
        row.addWidget(self.parts_header, 0, Qt.AlignLeft)
        row.addStretch(1)
        self.parts_eye = QToolButton()
        self.parts_eye.setAutoRaise(True)
        self.parts_eye.setIconSize(QSize(18, 16))
        self.set_parts_eye(0, False)
        row.addWidget(self.parts_eye)
        lay.addLayout(row)
        self.parts = PartsList()
        lay.addWidget(self.parts, 2)
        self.parts_header.toggled.connect(self.parts.setVisible)
        self.setMinimumWidth(220)

    def set_parts_eye(self, count, hidden):
        """The eye beside the Parts heading: for every part at once (not there without parts)."""
        pm = QPixmap(36, 32)
        pm.setDevicePixelRatio(2)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        paint_eye(p, QRect(0, 0, 18, 16), hidden, False)
        p.end()
        self.parts_eye.setIcon(QIcon(pm))
        self.parts_eye.setToolTip(tr("Show all parts") if hidden else tr("Hide all parts"))
        self.parts_eye.setVisible(count > 0)


class DocTabBar(QTabBar):
    """Bottom document tabs styled like Onshape's: flat, icon + name, blue underline on the active tab.
    No close buttons — close from the right-click menu, with a middle-click or with Ctrl+W."""
    middleClicked = Signal(int)
    LOOSE_BADGE = N_("Loose file")
    tabsChanged = Signal()          # a tab was taken away (the tab groups drop it)

    STYLE = """
    QTabBar { background: transparent; }
    QTabBar::tab {
        background: #eef0f3; color: #3b4250;
        border: none; border-right: 1px solid #d5d9de; border-bottom: 3px solid transparent;
        padding: 6px 14px 4px 10px; margin: 0; min-width: 48px; max-width: 230px;
    }
    QTabBar::tab:hover:!selected { background: #e3e8ef; }
    QTabBar::tab:selected { background: #ffffff; color: #1f2328; border-bottom: 3px solid #1f6fd1; }
    QTabBar::scroller { width: 26px; }
    QTabBar QToolButton { background: #eef0f3; border: none; }
    """

    def __init__(self):
        super().__init__()
        self.setDrawBase(False)
        self.setMovable(True)
        self.setExpanding(False)
        self.setUsesScrollButtons(True)
        self.setElideMode(Qt.ElideRight)
        self.setIconSize(QSize(16, 16))
        self.setStyleSheet(self.STYLE)
        self.setDocumentMode(True)

    def set_loose(self, i, loose):
        """Badge tab `i` as a loose file, or take the badge off. The badge is a widget on the tab, so it stays
        with the tab when tabs are dragged about."""
        if loose == self.is_loose(i):
            return
        old = self.tabButton(i, QTabBar.LeftSide)
        badge = None
        if loose:
            badge = QLabel(tr(self.LOOSE_BADGE))
            badge.setStyleSheet("color: #6b7280; background: #dfe3e8; border-radius: 3px; padding: 1px 5px;"
                                " margin-left: 6px; font-size: 11px;")
            badge.setAttribute(Qt.WA_TransparentForMouseEvents)     # a click on the badge is a click on the tab
        self.setTabButton(i, QTabBar.LeftSide, badge)
        if old is not None:
            old.deleteLater()

    def is_loose(self, i):
        return self.tabButton(i, QTabBar.LeftSide) is not None

    def tabRemoved(self, index):
        super().tabRemoved(index)
        self.tabsChanged.emit()

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MiddleButton:
            i = self.tabAt(e.position().toPoint())
            if i >= 0:
                self.middleClicked.emit(i)
                return
        super().mouseReleaseEvent(e)


# ------------------------------------------------------------------ Dependencies panel (I6.3)
DEP_BAD_STATES = ("missing", "error", "out of date", "assembly missing")
DEP_ATTENTION_STATES = ("update available",)


class DependenciesPanel(QWidget):
    """What the current tab uses and what uses it, from links.dependency_view. Clicking an entry in this Document
    emits `tabRequested(tab id)`."""
    tabRequested = Signal(str)

    def __init__(self):
        super().__init__()
        self.setObjectName("dependencies")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        # starts closed: it is seldom needed, and open it takes about half the column from the feature list
        self.header = SectionHeader(tr("Dependencies"), open_=False)
        lay.addWidget(self.header, 0, Qt.AlignLeft)
        self.body = QWidget()
        bl = QVBoxLayout(self.body)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(0)
        self.uses_list = QListWidget()
        self.used_by_list = QListWidget()
        for title, lst in ((N_("Uses"), self.uses_list), (N_("Used by"), self.used_by_list)):
            lab = QLabel(tr(title))
            lab.setObjectName("sectionHeader")
            bl.addWidget(lab)
            lst.setMaximumHeight(110)
            lst.itemClicked.connect(self._clicked)
            bl.addWidget(lst)
        lay.addWidget(self.body)
        self.body.setVisible(False)
        self.header.toggled.connect(self.body.setVisible)

    def set_open(self, open_):
        self.header.setChecked(bool(open_))

    def is_open(self):
        return self.header.is_open()

    def populate(self, view):
        """`view` is links.dependency_view's {uses, used_by}, or None (no tab of a Document)."""
        view = view or {"uses": [], "used_by": []}
        for lst, entries in ((self.uses_list, view["uses"]), (self.used_by_list, view["used_by"])):
            lst.clear()
            for e in entries:
                where = f"{e['document_name'] or e['document']} / " if e.get("document") else ""
                it = QListWidgetItem(f"{where}{e['name']}  ·  {e['kind']}  ·  {e['label']}")
                it.setData(ROLE_ID, e["tab"] if not e.get("document") else None)
                tip = e.get("error")
                if tip:
                    it.setToolTip(tip)
                if e["state"] in DEP_BAD_STATES:
                    it.setForeground(QColor("#d93025"))
                elif e["state"] in DEP_ATTENTION_STATES:
                    it.setForeground(QColor("#b06000"))
                lst.addItem(it)
        n = len(view["uses"]) + len(view["used_by"])
        self.header.setText(tr("Dependencies") + (f" ({n})" if n else ""))    # a count, so a closed section still says

    def entries(self):
        """The rows as text: (uses, used_by)."""
        return ([self.uses_list.item(i).text() for i in range(self.uses_list.count())],
                [self.used_by_list.item(i).text() for i in range(self.used_by_list.count())])

    def _clicked(self, it):
        tab_id = it.data(ROLE_ID)
        if tab_id:
            self.tabRequested.emit(tab_id)
