"""Main window: ties the document, viewport, panels, toolbars and dialogs together."""
from __future__ import annotations

import base64
import copy
import os
import sys
import threading
import weakref

import numpy as np
from PySide6.QtCore import Qt, QSize, QTimer, QEvent
from PySide6.QtGui import QAction, QKeyEvent, QKeySequence, QShortcut, QColor
from PySide6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QToolButton, QLabel, QFrame, QSplitter, QMenu,
    QStackedWidget, QFileDialog, QMessageBox, QInputDialog, QColorDialog, QTabBar, QApplication, QDialog,
    QComboBox, QPushButton,
)

from .. import kernel as K
from .. import measure as M
from .. import units as U
from .. import features as F
from .. import step_import
from .. import frames as FR
from .. import i18n
from ..i18n import N_, filled, tr
from ..document import PartStudioDoc
from ..assembly import AssemblyDoc
from ..drawing import DrawingDoc
from .. import blobstore
from .. import doc_archive
from .. import doc_folder
from .. import doc_lock
from .. import docstore
from .. import doc_registry
from .. import tabkinds as TK
from .. import links
from .. import timing
from ..sketch import Sketch, DIMENSIONS
from . import theme, navstyles
from . import filedlg
from .icons import icon
from .menus import submenu
from .viewport import Viewport, Pick, plane_corners
from .panels import LeftPanel, STD_PLANES, DocTabBar, DependenciesPanel, ROLE_KIND, ROLE_ID
from .dialogs import FeatureDialog, SketchDialog, pick_to_item
from .section import SectionPanel
from .context_bar import ContextBar
from .sketcher import Sketcher, CONSTRAINT_TOOLS
from .numparse import fmt
from .assembly_ui import AssemblyController
from ..engine.executor import apply_part_override
from .partstudio_engine import StudioEngine, element_index
from .variable_panel import VariableTabs, DefinedVariables

APP_NAME = "FreeShape"
DERIVED_LOOSE = "Add this Part Studio to a Document to use Derived for a loose .fshape."
# the standard views, by the names the viewport knows them by (Shift+1 to 7 for the first seven)
VIEWS = (N_("Front"), N_("Back"), N_("Left"), N_("Right"), N_("Top"), N_("Bottom"), N_("Isometric"), N_("Dimetric"),
         N_("Trimetric"))
ASSETS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets")


def app_icon():
    from PySide6.QtGui import QIcon
    ic = QIcon()
    for size in (16, 32, 48, 64, 128, 256, 512):
        path = os.path.join(ASSETS, f"logo_{size}.png")
        if os.path.exists(path):
            ic.addFile(path)
    return ic


def regions_of_sketch(state, fid):
    """Region picks for every closed region of sketch `fid` (empty if it has none)."""
    sr = state.sketches.get(fid)
    return [Pick("region", (fid, i)) for i in range(len(sr.regions))] if sr is not None else []


class _TopBar(QWidget):
    """The top bar. It reports its width, so wide controls can shrink to icons in a narrow window."""

    def __init__(self, on_resize):
        super().__init__()
        self._on_resize = on_resize

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._on_resize(e.size().width())


class _DocChip(QToolButton):
    """The top bar's Document chip: the Document name, then the current Workspace when the Document has Workspaces.
    setText() takes the name alone, as the label it replaced did. The menu (switch, new, merge) is attached only
    while there is a Document and the chip is not `plain` (Home is showing)."""

    def __init__(self):
        super().__init__()
        self._name, self._workspace, self._menu, self._plain = "", None, None, False
        self.setPopupMode(QToolButton.InstantPopup)

    def setText(self, name):
        self._name = name
        self._compose()

    def name(self):
        return self._name

    def workspace(self):
        return self._workspace

    def set_workspace(self, workspace, menu):
        self._workspace, self._menu = workspace, menu
        self._compose()

    def set_plain(self, plain):
        self._plain = bool(plain)
        self._compose()

    def _compose(self):
        live = self._menu is not None and not self._plain
        ws = self._workspace if live else None
        super().setText(f"{self._name}   /   {ws}  ▾" if ws else self._name)
        self.setMenu(self._menu if live else None)
        if self.property("plain") != (not live):
            self.setProperty("plain", not live)
            self.style().unpolish(self)
            self.style().polish(self)


class _LockHold:
    """The Document lock this window holds and the plain thread that keeps its heartbeat fresh.

    The thread is not the Qt event loop: a rebuild, an import or a hidden-line view can stall the window for longer
    than the lock timeout, and the server would then see the lock as stale. It touches no widget. When a refresh
    finds the lock gone it sets `lost` and stops; the window polls `lost` from a QTimer on the Qt thread."""

    def __init__(self, lock, interval):
        self.lock = lock
        self.lost = threading.Event()
        self._stop = threading.Event()
        self._interval = interval
        self._thread = threading.Thread(target=self._run, name="freeshape-doc-lock", daemon=True)
        self._thread.start()

    def _run(self):
        while not self._stop.wait(self._interval):
            try:
                if not self.lock.refresh():
                    self.lost.set()
                    return
            except OSError:
                pass            # a failed write (share briefly unreachable): try again at the next beat

    def close(self, release=True):
        """Stop the thread (joined, so it cannot write after this returns), then release the lock."""
        self._stop.set()
        if self._thread is not threading.current_thread():
            self._thread.join(10)
        if release:
            try:
                self.lock.release()
            except OSError:
                pass

    def running(self):
        return self._thread.is_alive()


def _sep():
    f = QFrame()
    f.setObjectName("sep")
    f.setFixedWidth(1)
    f.setFixedHeight(26)
    return f


LIVE_REGIONS_BUDGET = 0.008       # seconds a drag in a sketch spends on its areas at a time


class _ToolStrip(QWidget):
    """A toolbar row that never makes the window wider than the screen: when its buttons don't fit, it scrolls
    sideways (mouse wheel over it, or the ‹ › buttons at its ends)."""

    def __init__(self, inner):
        super().__init__()
        from PySide6.QtWidgets import QScrollArea, QFrame as _QF
        self.inner = inner
        self.menu_hook = None             # () -> the right-click QMenu
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.area = QScrollArea()
        self.area.setFrameShape(_QF.NoFrame)
        self.area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.area.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.area.setWidgetResizable(True)
        self.area.setWidget(inner)
        self.area.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }")
        self.left_btn, self.right_btn = QToolButton(), QToolButton()
        for b, txt, step in ((self.left_btn, "‹", -1), (self.right_btn, "›", 1)):
            b.setText(txt)
            b.setAutoRaise(True)
            b.setFixedWidth(18)
            b.setAutoRepeat(True)
            b.clicked.connect(lambda _=False, st=step: self.scroll_by(st * 160))
            b.hide()
        lay.addWidget(self.left_btn)
        lay.addWidget(self.area, 1)
        lay.addWidget(self.right_btn)
        self.area.horizontalScrollBar().valueChanged.connect(lambda _v: self._arrows())
        self.area.horizontalScrollBar().rangeChanged.connect(lambda _a, _b: self._arrows())

    def scroll_by(self, dx):
        sb = self.area.horizontalScrollBar()
        sb.setValue(sb.value() + dx)

    def _arrows(self):
        sb = self.area.horizontalScrollBar()
        over = sb.maximum() > 0
        self.left_btn.setVisible(over)
        self.right_btn.setVisible(over)
        self.left_btn.setEnabled(sb.value() > 0)
        self.right_btn.setEnabled(sb.value() < sb.maximum())

    def wheelEvent(self, e):
        d = e.angleDelta()
        self.scroll_by(-(d.y() or d.x()) // 2)
        e.accept()

    def contextMenuEvent(self, e):
        # right-click a toolbar (a tool on it, or between them): Customize toolbar… (#45)
        if self.menu_hook is not None:
            self.menu_hook().exec(e.globalPos())
            e.accept()
        else:
            super().contextMenuEvent(e)

    def minimumSizeHint(self):
        return QSize(200, self.inner.minimumSizeHint().height())

    def sizeHint(self):
        return self.inner.sizeHint()



TOOLBAR_ICON = 26           # the toolbar's icon size; its ▾ menus show their tools as big (as Onshape's do)


def _menu_with_big_icons(parent):
    """A QMenu whose icons are as big as the toolbar's (Qt draws menu icons small by default)."""
    from PySide6.QtWidgets import QProxyStyle, QStyle

    class _Style(QProxyStyle):
        def pixelMetric(self, metric, option=None, widget=None):
            if metric == QStyle.PM_SmallIconSize:
                return TOOLBAR_ICON
            return super().pixelMetric(metric, option, widget)
    m = QMenu(parent)
    st = _Style(QApplication.style().name() if hasattr(QApplication.style(), "name") else None)
    st.setParent(m)
    m.setStyle(st)
    return m


def sketches_used(params, sketches):
    """The sketches a feature's params pick from (its regions', profiles', path's, axis's, points' sketches …):
    the ids, among `sketches`, of every "sketch" a pick in them names."""
    out = set()

    def walk(v):
        if isinstance(v, dict):
            fid = v.get("sketch")
            if isinstance(fid, str) and fid in sketches:
                out.add(fid)
            for x in v.values():
                walk(x)
        elif isinstance(v, (list, tuple)):
            for x in v:
                walk(x)
    walk(params)
    return out


class MainWindow(QMainWindow):
    def __init__(self, path=None, engine=False):
        super().__init__()
        self.setStyleSheet(theme.STYLESHEET)
        self.setWindowIcon(app_icon())
        scr = QApplication.primaryScreen()
        avail = scr.availableGeometry() if scr is not None else None
        if avail is not None and avail.width() > 400:      # fit a small or scaled-up screen
            self.resize(min(1440, avail.width() - 40), min(900, avail.height() - 60))
        else:
            self.resize(1440, 900)
        self.doc = None             # the document in the current tab
        self.docs = {}              # tab key -> Document
        self.folder = None          # the open folder Document (doc_folder.FolderDocument), if any
        self._lock_hold = None      # the Document lock this window holds, with its heartbeat thread (_LockHold)
        self._lock_ro = None        # {"holder": doc_lock.Holder | None, "lost": bool} while the open Document is read-only
        self._lock_path = None      # the folder _lock_hold / _lock_ro are about
        self._lock_takeover = None  # (folder, Lock) handed from take_over to the reopen that follows it
        self._views = {}            # tab key -> saved camera state
        self._studio_counter = 0
        self.mode = "idle"          # idle | dialog | sketch | simulation
        self.dialog = None
        self.sim_panel = None       # the Simulation panel while it's open (mode "simulation")
        self.sketcher = None
        self.sk_ctx = None
        self._parked = {}           # tab key -> the sketch left open in that tab (see _park_sketch)
        self.sketch_waiting_for_plane = False
        self._sketch_buttons = {}
        self._menu_actions = []               # (menu action, icon name) for the ▾ menus
        self._tool_specs = {}                 # toolbar button -> the tools it runs (Customize toolbar rebuilds ▾s, #45)
        self.section_panel = None
        self.studio_interf = None   # the Interference detection panel of a Part Studio while open
        # view state of the visibility keys: none of it is saved with the file. Planes, axes and connectors on or
        # off is kept in the app settings (_load_construction_view), so a restart does not show them again
        self.show_axes = True                               # construction axes (Shift+P)
        self.show_connectors = True                         # a Part Studio's mate connectors (K, Shift+P)
        self._transparent = weakref.WeakKeyDictionary()     # document -> ids of the parts made transparent (Shift+T)
        self.tool_transparent = set()   # ids a tool made transparent: session state, never saved, merged into the above
        self.view_only_ids = None       # a set: show only these part / instance ids; None shows all. View only, no undo
        self._passing_key = False
        self._shown = None                                  # what _show_state last drew in a Part Studio
        from PySide6.QtCore import QSettings
        self.settings = QSettings("FreeShape", "FreeShape")
        self.resolver = links.LinkResolver(find_open_studio=self._find_open_studio,
                                           find_open_assembly=self._find_open_assembly,
                                           flat_pattern_of=self.flat_pattern_of,
                                           load_document=lambda p: self._load_link(p, PartStudioDoc.load),
                                           load_assembly=lambda p: self._load_link(p, lambda q: AssemblyDoc.load(
                                               q, resolver=self.resolver.resolve_source)))
        self.studio_engine = StudioEngine(self) if engine else None    # Part Studio tabs rebuild in the engine
        from .update_ui import UpdateChecker
        self.updates = UpdateChecker(self)
        # upstream's file-linked derived parts (params uid/path) reach their source through the window; the fork's
        # Derived (params source) goes through self.resolver instead
        F.LINKER = self._derived_link
        F.LINK_SOURCE_STAMP = self._derived_source_stamp
        from .. import plugins as _plugins
        _plugins.attach_host(self)                 # api.host: what plugins see of this window
        if not os.environ.get("FREESHAPE_NO_PLUGINS"):
            _plugins.load_all()
        self._build_ui()
        self.var_tabs = VariableTabs(self)      # Variable Studio tabs (I3.8)
        self._bind_shortcuts()
        self.set_theme(str(self.settings.value("theme", "light")), save=False)
        self.set_orbit_mode(str(self.settings.value("orbit", "cursor")), save=False)
        self.set_turntable(str(self.settings.value("turntable", "false")).lower() == "true", save=False)
        # "mouse_style" is the name this setting had before the mouse styles came from upstream
        self.set_nav_style(str(self.settings.value("nav_style", self.settings.value("mouse_style", "onshape"))),
                           save=False)
        self.set_zoom_speed(str(self.settings.value("zoom_speed", "normal")), save=False)
        self.set_shiny(str(self.settings.value("shiny", "true")).lower() != "false", save=False)
        self.set_select_through_context(
            str(self.settings.value("select_through_context", "true")).lower() != "false", save=False)
        self.set_context_alpha(self.settings.value("view/context_alpha", 0.3), save=False)
        self._load_construction_view()
        self._load_display_settings()
        self._add_tab(self._new_document())
        self._autosave_timer = QTimer(self)
        self._autosave_timer.timeout.connect(self.autosave)
        self._autosave_timer.start(int(os.environ.get("FREESHAPE_AUTOSAVE_MS", "60000")))
        if not os.environ.get("FREESHAPE_NO_RECOVERY"):
            QTimer.singleShot(500, self.offer_recovery)
        if path:
            self.open_any(path)
        elif not os.environ.get("FREESHAPE_NO_HOME"):
            self.show_home()
        QTimer.singleShot(50, self._fresh_view)
        QTimer.singleShot(0, self._plugins_ready)      # once the event loop runs: shown, first document open

    def _plugins_ready(self):
        from .. import plugins as _plugins
        if _plugins._HOST["main"] is self:
            _plugins.host_ready()

    # ================================================================== UI construction
    def _build_ui(self):
        self.asm = AssemblyController(self)
        from .drawing_ui import DrawingController
        self.dwg = DrawingController(self)
        central = QWidget()
        central.setObjectName("central")
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._build_topbar())
        root.addWidget(self._build_lock_banner())
        self.main_stack = QStackedWidget()
        self.main_stack.currentChanged.connect(lambda i: self.doc_label.set_plain(i != 0))   # Home: the name alone
        work = QWidget()
        root_outer = root
        root = QVBoxLayout(work)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.tool_stack = QStackedWidget()
        self.tool_stack.setObjectName("toolbar")
        from . import toolbar_layout
        for page, build in enumerate((self._build_feature_toolbar, self._build_sketch_toolbar,
                                      self._build_assembly_toolbar, self._build_drawing_toolbar)):
            strip = _ToolStrip(build())                            # scrolls sideways on a narrow screen
            strip.menu_hook = lambda pg=page: toolbar_layout.toolbar_menu(self, pg)
            self.tool_stack.addWidget(strip)
        toolbar_layout.load_all(self)                              # in your order (#45)
        self.tool_stack.setFixedHeight(44)
        root.addWidget(self.tool_stack)

        split = QSplitter(Qt.Horizontal)
        split.setHandleWidth(1)
        self.left = LeftPanel()
        self.defined_vars_header = QLabel(tr("Variables"))      # a Part Studio's variables, overridden ones marked
        self.defined_vars_header.setObjectName("sectionHeader")
        self.defined_vars = DefinedVariables()
        self.defined_vars.setMaximumHeight(150)
        self.left.layout().addWidget(self.defined_vars_header)
        self.left.layout().addWidget(self.defined_vars)
        self.left_stack = QStackedWidget()
        self.left_stack.addWidget(self.left)
        self.left_stack.addWidget(self.asm.panel)
        self.left_stack.addWidget(self.dwg.panel)
        self.dependencies = DependenciesPanel()                 # I6.3: what this tab uses / what uses it
        self.dependencies.tabRequested.connect(self._open_dependency_tab)
        # open / closed sections of the left column are remembered between sessions
        self.dependencies.set_open(str(self.settings.value("panels/dependencies_open", "false")).lower() == "true")
        self.dependencies.header.toggled.connect(
            lambda on: self.settings.setValue("panels/dependencies_open", "true" if on else "false"))
        self.left.parts_header.setChecked(str(self.settings.value("panels/parts_open", "true")).lower() != "false")
        self.left.parts_header.toggled.connect(
            lambda on: self.settings.setValue("panels/parts_open", "true" if on else "false"))
        left_col = QWidget()
        lcl = QVBoxLayout(left_col)
        lcl.setContentsMargins(0, 0, 0, 0)
        lcl.setSpacing(0)
        lcl.addWidget(self.left_stack, 1)
        lcl.addWidget(self.dependencies)
        split.addWidget(left_col)
        center = QWidget()
        cl = QVBoxLayout(center)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)
        self.viewport = Viewport()
        self.context_bar = ContextBar(self)       # shown over the 3D view of a Part Studio with a Context
        self.viewport.cube_menu_hook = self._fill_cube_menu
        self.view_stack = QStackedWidget()       # the 3D view, or the drawing sheet
        self.view_stack.addWidget(self.viewport)
        self.view_stack.addWidget(self.dwg.canvas)
        cl.addWidget(self.view_stack, 1)
        self.tabs = DocTabBar()
        self.tabs.currentChanged.connect(self._switch_tab)
        self.tabs.middleClicked.connect(self.close_tab)
        self.tabs.tabBarDoubleClicked.connect(self._rename_tab)
        self.tabs.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tabs.customContextMenuRequested.connect(self._tab_context)
        tabwrap = QWidget()
        tabwrap.setObjectName("tabstrip")
        tabwrap.setStyleSheet("QWidget#tabstrip { background: #eef0f3; border-top: 1px solid %s; }" % theme.BORDER)
        tl = QHBoxLayout(tabwrap)
        tl.setContentsMargins(0, 0, 8, 0)
        tl.setSpacing(0)
        plus = QToolButton()
        plus.setText("+")
        plus.setToolTip(tr("Create a Part Studio, an Assembly, a Drawing or a Group of tabs"))
        plus.setFixedSize(40, 32)
        plus.setStyleSheet("QToolButton { font-size: 20px; color: #3b4250; border: none; border-right: 1px solid #d5d9de;"
                           " border-radius: 0; background: #eef0f3; }"
                           "QToolButton:hover { background: #e3e8ef; }")
        plus.setPopupMode(QToolButton.InstantPopup)
        pm = QMenu(plus)
        pm.addAction(icon("part", 16), tr("Create Part Studio"), self.new_doc)
        pm.addAction(icon("assembly", 16), tr("Create Assembly"), self.new_assembly)
        pm.addAction(icon("drawing", 16), tr("Create Drawing…"), lambda: self.new_drawing())
        pm.addSeparator()
        pm.addAction(icon("new_folder", 16), tr("Create Group…"), lambda: self.tab_groups.new_group())
        plus.setMenu(pm)
        self._lock_plus = plus
        self._plus_menu = pm
        tl.addWidget(plus)
        from .tab_groups import TabGroups
        self.tab_groups = TabGroups(self)          # groups of tabs: buttons beside the +, their tabs off the strip
        tl.addWidget(self.tab_groups.strip)
        # which Document the tabs that follow belong to; hidden while only loose files are open
        self.tab_document = QLabel()
        self.tab_document.setObjectName("tabDocument")
        self.tab_document.setMaximumWidth(240)
        self.tab_document.setStyleSheet("QLabel#tabDocument { color: #1f2328; font-weight: 600; padding: 0 12px;"
                                        " background: #e3e8ef; border-right: 1px solid #d5d9de; }")
        self.tab_document.hide()
        tl.addWidget(self.tab_document)
        tl.addWidget(self.tabs, 1)
        tl.addStretch(0)
        self.units_label = QToolButton()               # Units: millimetre ▾ — this document's length unit
        self.units_label.setObjectName("unitsButton")
        self.units_label.setText(tr("Units: {unit} ▾").format(unit=tr("millimetre")))
        self.units_label.setToolTip(tr("The unit lengths are shown and typed in, for this document. A bare number you "
                                    "type is in this unit; '25 mm' or '1 in' always work."))
        self.units_label.setPopupMode(QToolButton.InstantPopup)
        um = QMenu(self.units_label)
        um.aboutToShow.connect(lambda m=um: self._fill_units_menu(m))
        self.units_label.setMenu(um)
        tl.addWidget(self.units_label)
        self._tabwrap = tabwrap
        split.addWidget(center)
        split.setStretchFactor(1, 1)
        split.setSizes([270, 1170])
        root.addWidget(split, 1)
        root.addWidget(self._tabwrap)
        from .home import HomePage
        self.home = HomePage()
        self.main_stack.addWidget(work)
        self.main_stack.addWidget(self.home)
        root_outer.addWidget(self.main_stack, 1)
        hp = self.home
        hp.openPath.connect(self.open_any)
        hp.newStudio.connect(self._home_new_studio)
        hp.newAssembly.connect(self.new_assembly)
        hp.newDocument.connect(self._home_new_document)
        hp.openDocument.connect(self.open_document_dialog)
        hp.openDialog.connect(self.open_dialog)
        hp.importStep.connect(self.import_step)
        hp.backToWork.connect(self.show_workspace)
        hp.removeRecent.connect(self._remove_recent)
        hp.clearRecent.connect(self._clear_recent)
        self.setAcceptDrops(True)
        self.setCentralWidget(central)
        self.main_stack.currentChanged.connect(lambda _i: self._apply_lock_state())     # the banner shows on the work page

        self.measure = _MeasurePanel(self.viewport, lambda: self.start_feature("measure_value"))
        self.measure.hide()
        self.status = self.statusBar()
        self.status.showMessage("Ready")

        lp = self.left
        lp.features.editRequested.connect(self.edit_feature)
        lp.features.contextRequested.connect(self._tree_context)
        lp.features.context_status = self._context_status_of
        lp.features.orderChanged.connect(self._tree_reordered)
        lp.features.planeClicked.connect(self._tree_plane_clicked)
        lp.features.featureHovered.connect(self._feature_hovered)
        lp.features.itemSelectionChanged.connect(self._update_feature_hl)
        lp.features.itemSelectionChanged.connect(self._refresh_context_bar)
        self._hl_hover = None
        self._hl_cache = {}
        lp.filter.textChanged.connect(lambda t: (lp.features.set_filter(t), self._populate_lists()))
        lp.features.eyeClicked.connect(self._tree_eye)
        lp.features.folderToggled.connect(self._toggle_folder)
        lp.new_folder_btn.clicked.connect(lambda: self._new_folder(self.left.features.selected_feature_ids()))
        lp.parts.eyeClicked.connect(lambda pid: self.doc.toggle_part_hidden(pid) if self.doc is not None else None)
        lp.parts.partClicked.connect(self._part_clicked)
        lp.parts.groupEyeClicked.connect(self._toggle_parts)
        lp.parts.groupContextRequested.connect(self._part_group_context)
        lp.parts_eye.clicked.connect(lambda _=False: self._toggle_parts(list(self.doc.state.parts))
                                     if self.doc is not None and not (self.is_asm or self.is_dwg) else None)
        for lst in (lp.features, lp.parts):
            lst.spacePressed.connect(self._list_space)
        lp.parts.itemSelectionChanged.connect(self._parts_list_selection)
        lp.parts.contextRequested.connect(self._part_context)
        self.viewport.selectionChanged.connect(self._selection_changed)
        self.viewport.contextRequested.connect(self._viewport_context)
        self.viewport.owner_name = self._pick_owner_name
        self.viewport.label_override = lambda pk: self.asm.row_label(pk) if self.is_asm else None
        self.viewport.on_plane_resized = self._plane_resized
        self.viewport.can_resize_planes = lambda: (self.mode == "idle" and not self.is_asm and not self.is_dwg
                                                  and hasattr(self.doc, "set_plane_rect"))
        self.viewport.doubleClicked.connect(self._viewport_double)
        self.viewport.canvasPicked.connect(self._canvas_picked)
        self.viewport.hoverChanged.connect(self._hover_changed)

    def _build_topbar(self):
        # left: the logo (Home) and the menus; centre: the Document chip; right: versions, Search tools, help
        bar = _TopBar(self._topbar_resized)
        bar.setObjectName("topbar")
        bar.setFixedHeight(44)
        h = QHBoxLayout(bar)
        h.setContentsMargins(8, 0, 12, 0)
        h.setSpacing(2)
        home_btn = QToolButton()
        home_btn.setObjectName("logoButton")
        home_btn.setIcon(app_icon())
        home_btn.setIconSize(QSize(28, 28))
        home_btn.setText("freeshape")
        home_btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        home_btn.setToolTip(tr("Home — new projects and recent files"))
        home_btn.clicked.connect(lambda: self.show_home() if self.main_stack.currentIndex() == 0 else self.show_workspace())
        self.home_btn = home_btn
        h.addWidget(home_btn)
        h.addSpacing(8)
        menu_btn = QToolButton()
        menu_btn.setObjectName("menuButton")
        menu_btn.setText(tr("Document"))
        menu_btn.setPopupMode(QToolButton.InstantPopup)
        m = QMenu(menu_btn)
        self._add_action(m, "New Part Studio", self.new_doc, "Ctrl+N")
        self._add_action(m, "New Assembly", self.new_assembly, "Ctrl+Shift+N")
        self._add_action(m, "New Drawing…", lambda: self.new_drawing())
        self._add_action(m, "Open…", self.open_dialog, "Ctrl+O")
        self._add_action(m, "New Document folder…", self._home_new_document)
        self._add_action(m, "Open Document folder…", self.open_document_dialog)
        self._add_action(m, "Open Document archive…", self.open_document_archive)
        self._add_action(m, "Add files to Document…", self.add_to_document)
        self.recent_menu = submenu(m, "Open recent")
        self.recent_menu.aboutToShow.connect(self._fill_recent)
        self._add_action(m, "Close tab", lambda: self.close_tab(self.tabs.currentIndex()), "Ctrl+W")
        m.addSeparator()
        self._add_action(m, "Save", self.save, "Ctrl+S")
        self._add_action(m, "Save as…", self.save_as, "Ctrl+Shift+S")
        self._add_action(m, "Save Document archive…", self.save_document_archive)
        m.addSeparator()
        self._add_action(m, "Import STEP / BREP / STL (new tab)…", self.import_step)
        self._add_action(m, "Import STEP / BREP / STL into this tab…", lambda: self.import_step(into_current=True))
        self._add_action(m, "Insert canvas…", lambda: self.insert_canvas())
        self._add_action(m, "Component library…", self.open_step_library, "Ctrl+Shift+L")
        self._add_action(m, "Export STEP…", lambda: self.export(None, "step"))
        self._add_action(m, "Export STL…", lambda: self.export(None, "stl"))
        self._add_action(m, "Export BREP…", lambda: self.export(None, "brep"))
        self._add_action(m, "Export DXF (selected sketches / flat faces)…", lambda: self.export_dxf())
        self._add_action(m, "Save image (PNG)…", self.save_image)
        self._add_action(m, "Nest sheet metal for cutting…", self.nest_for_cutting)
        m.addSeparator()
        self._add_action(m, "Export as Python script…", self.export_script)
        self._add_action(m, "Run Python script…", self.run_script)
        m.addSeparator()
        # upstream's per-file version history is the fork's Document Versions: same items, same key
        self._add_action(m, "Create version…", lambda: self.create_version_dialog())
        self._add_action(m, "Version history…", lambda: self.versions_ui.compare(), "Ctrl+Alt+H")
        plm = submenu(m, "Plugins")
        from . import plugin_ui as _pui
        plm.aboutToShow.connect(lambda mm=plm: _pui.fill_menu(mm, self))
        m.addSeparator()
        rm = submenu(m, "Add relation (Assembly)")
        from ..assembly import RELATION_TYPES as _RT
        for t, spec in _RT.items():
            rm.addAction(icon("r_" + t, 16), tr(spec["label"]),
                         lambda tt=t: self.asm.start_relation(tt) if self.is_asm else None)
        m.addSeparator()
        self._add_action(m, "Quit", self.close, "Ctrl+Q")
        menu_btn.setMenu(m)
        self._lock_actions = [a for a in m.actions() if a.text() in (
            "New Part Studio", "New Assembly", "New Drawing…", "Add files to Document…", "Save", "Save as…",
            "Save Document archive…", "Import STEP / BREP / STL (new tab)…",
            "Import STEP / BREP / STL into this tab…",
            "Insert canvas…")]
        h.addWidget(menu_btn)
        view_btn = QToolButton()
        view_btn.setObjectName("menuButton")
        view_btn.setText(tr("View"))
        view_btn.setPopupMode(QToolButton.InstantPopup)
        vm = QMenu(view_btn)
        for i, name in enumerate(VIEWS[:7], 1):
            self._add_action(vm, name, lambda _=False, n=name: self.viewport.set_standard_view(n), f"Shift+{i}")
        for name in VIEWS[7:]:
            self._add_action(vm, name, lambda _=False, n=name: self.viewport.set_standard_view(n))
        vm.addSeparator()
        self.act_prev_view = self._add_action(vm, "Previous view", lambda: self.viewport.previous_view(), "Alt+Left")
        self._add_action(vm, "Zoom to window", lambda: self.viewport.start_zoom_window(), "Shift+Z")
        self._add_action(vm, "Named views…", self.named_views_dialog)
        dm = submenu(vm, "Display")
        dm.aboutToShow.connect(lambda: self._fill_display_menu(dm))
        vm.aboutToShow.connect(lambda: self.act_prev_view.setEnabled(self.viewport.has_previous_view()))
        vm.addSeparator()
        self.act_section = self._add_action(vm, "Section view", self.toggle_section, "Ctrl+Shift+X")
        self.act_section.setCheckable(True)
        self._add_action(vm, "Zoom to fit", lambda: self.dwg.canvas.fit() if self.is_dwg else self.viewport.fit(), "F")
        self.act_planes = self._add_action(vm, tr("Show planes") + "\tP", self._toggle_planes)
        self.act_planes.setCheckable(True)
        self.act_planes.setChecked(True)
        self._add_action(vm, "Show all parts", self._show_all_parts)
        self.act_shiny = self._add_action(vm, "Shiny surfaces", lambda on: self.set_shiny(on))
        self.act_shiny.setCheckable(True)
        self.act_select_through = self._add_action(vm, "Select through context",
                                                   lambda on: self.set_select_through_context(on))
        self.act_select_through.setCheckable(True)
        self.act_select_through.setToolTip(tr("Clicks and hover go through Context bodies to the part you are "
                                              "editing; a Context body is still picked where nothing of the part "
                                              "lies under the cursor. Select other lists everything."))
        rm = submenu(vm, "Rotate around")
        from PySide6.QtGui import QActionGroup as _AG
        rgrp = _AG(self)
        self.orbit_actions = {}
        for mode, label in (("cursor", N_("The point under the mouse (model centre over empty space)")),
                            ("centre", N_("The centre of the model")), ("origin", N_("The origin"))):
            a = QAction(tr(label), self)
            a.setCheckable(True)
            a.triggered.connect(lambda _=False, md=mode: self.set_orbit_mode(md))
            rgrp.addAction(a)
            rm.addAction(a)
            self.orbit_actions[mode] = a
        self.act_turntable = self._add_action(vm, "Keep Z up when rotating (turntable)",
                                              lambda on: self.set_turntable(on))
        self.act_turntable.setCheckable(True)
        mm = submenu(vm, "Mouse style")
        mm.setToolTipsVisible(True)
        mgrp = _AG(self)
        self.nav_actions = {}
        for key, st in navstyles.STYLES.items():
            a = QAction(tr(st["label"]), self)
            a.setToolTip(navstyles.help_line(key))          # how this style orbits, pans and zooms
            a.setStatusTip(navstyles.help_line(key))
            a.setCheckable(True)
            a.triggered.connect(lambda _=False, k=key: self.set_nav_style(k))
            mgrp.addAction(a)
            mm.addAction(a)
            self.nav_actions[key] = a
        zm = submenu(vm, "Zoom speed")
        zgrp = _AG(self)
        self.zoom_actions = {}
        for key, label, _v in navstyles.ZOOM_SPEEDS:
            a = QAction(tr(label), self)
            a.setCheckable(True)
            a.triggered.connect(lambda _=False, k=key: self.set_zoom_speed(k))
            zgrp.addAction(a)
            zm.addAction(a)
            self.zoom_actions[key] = a
        vm.addSeparator()
        tm = submenu(vm, "Theme")
        from PySide6.QtGui import QActionGroup
        grp = QActionGroup(self)
        self.theme_actions = {}
        for mode, label in (("light", N_("Light")), ("dark", N_("Dark"))):
            a = QAction(tr(label), self)
            a.setCheckable(True)
            a.triggered.connect(lambda _=False, md=mode: self.set_theme(md))
            grp.addAction(a)
            tm.addAction(a)
            self.theme_actions[mode] = a
        lm = submenu(vm, "Language")
        lgrp = QActionGroup(self)
        self.language_actions = {}
        for code in i18n.languages():
            a = QAction(i18n.menu_name(code), self)
            a.setCheckable(True)
            a.setChecked(code == i18n.chosen(self.settings))
            a.triggered.connect(lambda _=False, c=code: self.set_language(c))
            lgrp.addAction(a)
            lm.addAction(a)
            self.language_actions[code] = a
        vm.addSeparator()
        self._add_action(vm, "Customize toolbar…", self.customize_toolbar)
        self._add_action(vm, "Customize the S menu…", self.customize_s_menu)
        im = submenu(vm, "Icons")
        im.addAction(tr("Open my icons folder…"), self.open_icons_folder)
        im.addAction(tr("Save the built-in icons there (to start from)"), self.export_icons)
        im.addAction(tr("Reload icons"), self.reload_icons)
        view_btn.setMenu(vm)
        h.addWidget(view_btn)
        # ---- what a click / box selection may pick: vertices, edges, faces, solids, sketches, planes
        self.sel_btn = QToolButton()
        self.sel_btn.setObjectName("menuButton")
        self.sel_btn.setText(tr("Select"))
        self.sel_btn.setToolTip(tr("Choose which kinds of things can be selected (vertices, edges, faces …)"))
        self.sel_btn.setPopupMode(QToolButton.InstantPopup)
        selm = QMenu(self.sel_btn)
        self.sel_actions = {}
        for key, label, kinds, on in (
                ("vertex", N_("Vertices"), ("vertex", "sketch_point"), True), ("edge", N_("Edges"), ("edge",), True),
                ("face", N_("Faces"), ("face",), True), ("part", N_("Solids (whole parts)"), ("part",), False),
                ("sketch", N_("Sketches"), ("sketch_line", "region"), True), ("plane", N_("Planes"), ("plane",), True),
                ("axis", N_("Axes"), ("axis",), True)):
            a = QAction(tr(label), self)
            a.setCheckable(True)
            a.setChecked(on)
            a.setData(kinds)
            a.toggled.connect(self._selection_filter_changed)
            selm.addAction(a)
            self.sel_actions[key] = a
        selm.addSeparator()
        ra = QAction(tr("Reset to default"), self)
        ra.triggered.connect(self._reset_selection_filter)
        selm.addAction(ra)
        self.sel_btn.setMenu(selm)
        h.addWidget(self.sel_btn)
        h.addStretch(1)
        self._build_workspace_switcher(h)
        h.addStretch(1)
        self._build_versions_bar(h)
        h.addSpacing(6)
        h.addWidget(_sep())
        h.addSpacing(6)
        search_btn = QPushButton(tr("Search tools"))
        search_btn.setObjectName("searchField")
        search_btn.setIcon(icon("search"))
        search_btn.setIconSize(QSize(16, 16))
        search_btn.setToolTip(tr("Find a tool by name (Alt+C or Ctrl+Space)"))
        search_btn.setFocusPolicy(Qt.NoFocus)
        search_btn.clicked.connect(self.open_command_search)
        sl = QHBoxLayout(search_btn)
        sl.setContentsMargins(0, 0, 8, 0)
        sl.addStretch(1)
        self.search_kbd = QLabel(QKeySequence("Ctrl+Space").toString(QKeySequence.NativeText))
        self.search_kbd.setObjectName("kbd")
        self.search_kbd.setAttribute(Qt.WA_TransparentForMouseEvents)
        sl.addWidget(self.search_kbd)
        self.search_btn = search_btn
        h.addWidget(search_btn)
        # the fork's "?" button is upstream's Help menu: shortcuts, update check, About (the mouse hint is its tip)
        self.help_btn = QToolButton()
        self.help_btn.setObjectName("menuButton")
        self.help_btn.setText("?")
        self.help_btn.setToolTip(tr("Right-drag: rotate · Middle-drag: pan · Wheel: zoom") + "\n"
                                 + tr("Help: all mouse and keyboard shortcuts, updates, About"))
        self.help_btn.setPopupMode(QToolButton.InstantPopup)
        hm = QMenu(self.help_btn)
        self._add_action(hm, "Keyboard shortcuts", self.show_shortcuts)
        hm.addSeparator()
        self._add_action(hm, "Check for updates…", self.updates.check_now)
        ua = self._add_action(hm, "Check for updates at startup", lambda on=False: self.updates.set_enabled(on))
        ua.setCheckable(True)
        hm.aboutToShow.connect(lambda: ua.setChecked(self.updates.enabled()))
        hm.addSeparator()
        self._add_action(hm, "About FreeShape", self.show_about)
        self.help_btn.setMenu(hm)
        h.addWidget(self.help_btn)
        self._topbar_narrow = None
        self._topbar_resized(bar.width())
        return bar

    def _topbar_resized(self, width):
        """Below 1180 px the logo, Create version and Search tools show their icons only, so nothing is cut off."""
        narrow = width < 1180
        if narrow == self._topbar_narrow:
            return
        self._topbar_narrow = narrow
        style = Qt.ToolButtonIconOnly if narrow else Qt.ToolButtonTextBesideIcon
        self.home_btn.setToolButtonStyle(style)
        self.versions_ui.create_btn.setToolButtonStyle(style)
        self.search_btn.setText("" if narrow else tr("Search tools"))
        self.search_kbd.setVisible(not narrow)
        self.search_btn.setFixedWidth(34 if narrow else 230)

    # ------------------------------------------------------------------ command search
    def _palette_commands(self):
        from .palette import Command
        F_ = self.start_feature
        # (translated here; the English name still finds the tool)
        C = lambda key, name, desc, fn, kw="", grp="Feature": Command(      # noqa: E731
            key, tr(name), tr(desc), fn, kw if tr(name) == name else f"{kw} {name}", tr(grp))
        if self.var_tabs.is_variables(self.doc):
            return self._palette_variable_commands(C)
        if self.is_dwg:
            return self.dwg.palette_commands(C)
        if self.is_asm:
            return self.asm.palette_commands(C)
        if self.mode == "sketch":
            return self._palette_sketch_commands(C)
        cmds = [
            C("sketch", "Sketch", "Draw 2D profiles on a plane or a flat face. With vertices, edges or faces selected "
              "that define a plane, the plane is made for you.", lambda: self.start_sketch(), "draw 2d profile"),
            C("extrude", "Extrude", "Add or remove material by extending sketch regions or flat faces. Blind, "
              "symmetric or through all.", lambda: F_("extrude"), "boss cut pad pocket draft taper surface extrude thin extrude wall"),
            C("revolve", "Revolve", "Spin a sketch region around an axis to make round parts.",
              lambda: F_("revolve"), "lathe turn surface revolve thin revolve wall"),
            C("sweep", "Sweep", "Move a profile along a path to make a pipe or rail.", lambda: F_("sweep"), "pipe path surface sweep thin sweep profile orientation"),
            C("loft", "Loft", "Blend smoothly between two or more profiles.", lambda: F_("loft"),
              "blend transition end condition loft tangent normal to profile guide curves guided loft "
              "boundary surface ruled surface surface loft"),
            C("boundary_surface", "Boundary surface", "A surface through curves in a U direction and, optionally, "
              "a V direction. V curves need OpenCascade 8.0.", lambda: F_("boundary_surface"),
              "boundary surface gordon network surface uv surface curve network surface"),
            C("fillet", "Fillet", "Round off edges or faces with a radius.", lambda: F_("fillet"),
              "round blend corner variable fillet variable radius"),
            C("variable_fillet", "Variable fillet", "Round off edges with a radius that changes from vertex to vertex.",
              lambda: self.start_variable_fillet(), "fillet variable radius round blend corner"),
            C("chamfer", "Chamfer", "Create beveled edges or faces with a distance.", lambda: F_("chamfer"),
              "bevel"),
            C("draft", "Draft", "Angle side faces so a part releases from a mould.", lambda: F_("draft"), "taper"),
            C("shell", "Shell", "Hollow a part, leaving walls of a thickness; chosen faces are left open.",
              lambda: F_("shell"), "hollow"),
            C("thicken", "Thicken", "Turn surfaces or faces into solids of a thickness (one side, the other, both "
              "or two thicknesses).", lambda: F_("thicken"), "surface solid wall skin"),
            C("enclose", "Enclose", "A solid from the space that surfaces, faces and planes close off between them.",
              lambda: F_("enclose"), "surface solid close fill volume"),
            C("fill", "Fill", "A surface patch over a closed loop of edges or sketch curves, just meeting or "
              "tangent to the surfaces around it, through any points you pick.", lambda: F_("fill"),
              "surface patch cap boundary hole"),
            C("constrained_surface", "Constrained surface", "A smooth surface fitted through points, or through a "
              "part's vertices (a point cloud or scan), within a tolerance.", lambda: F_("constrained_surface"),
              "surface fit points cloud scan"),
            C("rib", "Rib", "A wall of a thickness from sketch lines, grown out until it meets the part.",
              lambda: F_("rib"), "gusset stiffener web support"),
            C("delete_part", "Delete part", "Remove parts from the model from this point on.",
              lambda: F_("delete_part"), "remove body"),
            C("frame", "Frame", "Structural members (tubes, angles, channels, beams or your own sketch profile) "
              "along sketch curves and edges, with miter, butt or coped corners.", lambda: F_("frame"),
              "weldment structural member tube profile beam truss steel"),
            C("frame_trim", "Frame trim", "Trim frame segments against each other in ordered groups, or back to a "
              "face or plane.", lambda: F_("frame_trim"), "weldment cut cope trim extend member"),
            C("gusset", "Gusset", "Triangular or rectangular plates in the corners where frame segments meet.",
              lambda: F_("gusset"), "weldment corner plate stiffener bracket"),
            C("end_cap", "End cap", "Plates that close the open ends of frame segments: the profile's shape, a "
              "rectangle, a circle or a plug inside the tube.", lambda: F_("end_cap"),
              "weldment cap plate close tube end plug"),
            C("tag_profile", "Tag profile", "Give a sketch profile its description, standard, alignment points "
              "and cut list columns, for the frames made with it.", lambda: F_("tag_profile"),
              "weldment custom profile standard description alignment points"),
            C("cut_list", "Cut list", "A table of the frame segments: quantity, cut length, end angles, description "
              "and standard, with your own columns.", lambda: F_("cut_list"),
              "weldment table bom lengths saw quantity csv"),
            C("cut_list_table", "Cut list table", "Open the cut list table: move or hide columns, copy it or export "
              "CSV.", self.show_cut_list, "weldment table bom lengths csv export"),
            C("helix", "Helix", "A helix curve around an axis, a circle or a cylinder — sweep a profile along it "
              "for springs.", lambda: F_("helix"), "spiral spring coil thread curve"),
            C("compound", "Compound", "Several solids as one part, sharing the faces where they touch (glue "
              "faces, as in SALOME) — a conformal assembly for meshing.", lambda: F_("compound"),
              "glue faces partition salome conformal shared mesh fea"),
            C("explode_part", "Explode", "Split a part into its solids (a compound back apart), or into its faces "
              "(surfaces) or edges (curves).", lambda: F_("explode_part"), "split separate solids faces edges salome"),
            C("bounding_box", "Bounding box", "A box part around parts, with optional clearance (stock size, "
              "packaging).", lambda: F_("bounding_box"), "stock envelope size"),
            C("hole", "Hole", "Custom holes or ISO clearance, tapped, counterbore and countersink holes at sketch "
              "points.", lambda: F_("hole"), "drill tap counterbore countersink screw"),
            C("thread", "Thread", "Model real ISO metric threads on holes and shafts.", lambda: F_("thread"),
              "screw bolt"),
            C("delete_face", "Delete face", "Remove faces from a part. Heal closes the gap by extending the "
              "surrounding faces, Cap covers it with a flat face, or leave the void open. Useful for imported "
              "parts: removes fillets, chamfers, bosses and holes.", lambda: F_("delete_face"),
              "defeature remove fillet chamfer protrusion step import heal cap"),
            C("move_face", "Move face", "Push or pull flat faces along their normal to resize a part.",
              lambda: F_("move_face"), "offset face resize push pull direct edit"),
            C("offset_surface", "Offset surface", "Make a new surface a set distance from selected faces (flat or "
              "curved). The result is a surface body you can use as a reference or delete faces from.",
              lambda: F_("offset_surface"), "offset face surface copy shell skin"),
            C("thicken", "Thicken", "Turn surfaces or faces into a solid of a set thickness, on one or both sides or "
              "about the middle. Picking a solid's face adds to it; picking a surface makes a new part.",
              lambda: F_("thicken"), "thicken surface to solid offset solid"),
            C("enclose", "Enclose", "Make a solid from surfaces, faces and planes that surround a volume. The "
              "surfaces are used up unless you keep them.",
              lambda: F_("enclose"), "enclose solid from surfaces sew stitch knit"),
            C("fill", "Fill", "Make a surface across a closed ring of edges or sketch curves, to patch or cap a "
              "hole. Each edge can take Tangency; guide points pull the surface through them.",
              lambda: F_("fill"), "fill patch cap hole fill surface"),
            C("delete_part", "Delete part", "Remove the selected parts from the model from this point on.",
              lambda: F_("delete_part"), "remove erase discard body"),
            C("sm_base", "Sheet metal", "A flat sheet from a sketch with thickness, bend radius and K-factor.",
              lambda: F_("sm_base"), "bracket enclosure"),
            C("sm_flange", "Flange", "Bend the sheet up along edges.", lambda: F_("sm_flange"), "sheet metal bend"),
            C("sm_hem", "Hem", "Fold sheet metal edges right back (180°).", lambda: F_("sm_hem"), "sheet metal fold"),
            C("sm_jog", "Jog", "Step sheet metal up or down from an edge.", lambda: F_("sm_jog"),
              "sheet metal joggle offset step"),
            C("sm_tab", "Tab", "Add sheet in a panel's plane from a sketch.", lambda: F_("sm_tab"), "sheet metal extend"),
            C("sm_convert", "Convert to sheet metal", "Make a flat plate into sheet metal.", lambda: F_("sm_convert"),
              "sheet metal plate import"),
            C("plane", "Plane", "Make a datum plane: offset, through a point, line and angle, three points, mid "
              "plane, normal to a curve or tangent to a surface.", lambda: F_("plane"), "datum"),
            C("axis", "Axis", "Make a construction axis: through an edge, a cylinder, two points or two planes, "
              "or perpendicular to a face.", lambda: F_("axis"), "datum construction centreline"),
            C("mirror", "Mirror", "Copy parts across a plane.", lambda: F_("mirror"), "symmetry"),
            C("linear_pattern", "Linear pattern", "Repeat parts along a direction.", lambda: F_("linear_pattern"),
              "array copies"),
            C("circular_pattern", "Circular pattern", "Repeat parts around an axis.",
              lambda: F_("circular_pattern"), "array copies polar"),
            C("curve_pattern", "Curve pattern", "Repeat parts, features or faces along a path, turning with it.",
              lambda: F_("curve_pattern"), "array copies path along curve"),
            C("point_pattern", "Point pattern", "A copy of parts, features or faces at each picked point.",
              lambda: F_("point_pattern"), "array copies points vertices locations"),
            C("boolean", "Boolean", "Add, subtract or intersect parts.", lambda: F_("boolean"),
              "union subtract intersect combine merge"),
            C("split", "Split", "Cut parts with planes, faces (flat or curved) or sketch curves; keep both sides or one.", lambda: F_("split"), "cut split with surface cut with surface"),
            C("move", "Transform", "Move, rotate, scale or copy parts: by XYZ, along a line, a distance, point to "
              "point, or one mate connector onto another.", lambda: F_("move"), "translate move rotate scale copy"),
            C("mate_connector", "Mate connector", "A frame (origin and X / Y / Z) on a face, edge or vertex; Shift "
              "moves it between the points of the face. Assemblies and Derived can mate to it.",
              lambda: F_("mate_connector"), "mate connector frame triad origin snap mate"),
            C("update_context", "Update context", "Recapture the selected Context feature from its Assembly, so "
              "the neighbouring parts match the Assembly again.", lambda: self.update_context(),
              "context assembly refresh recapture out of date"),
            C("variable", "Variable", "A #name to use in any dimension: a length, angle, number or expression "
              "with its unit, or measured from the model (distance, area, volume…) so it follows the model.",
              lambda: F_("measure_value"), "parameter measure value distance area volume angle unit"),
            C("variable_studio_ref", "Variable Studio reference", "Use the variables of a Variable Studio tab "
              "of this Document: all of them or the ones you tick.", lambda: F_("variable_studio_ref"),
              "variables studio link import parameter"),
            Command("derived", tr("Derived"), tr("Bring parts and sketches from another Part Studio of this Document "
                    "into this one; they follow the source when it changes."), self._start_derived,
                    "link import reference skeleton master", tr("Feature"), self._derived_blocked() or ""),
            C("configs", "Configurations", "Sizes or versions of this Part Studio from a table of variable values.",
              self.edit_configs, "configuration family table sizes variants"),
            C("new_folder", "New folder", "Put the features selected in the feature list into a folder.",
              lambda: self._new_folder(self.left.features.selected_feature_ids()), "group organise collapse"),
            C("nest", "Nest for cutting", "Lay several flat patterns out on stock sheets and export one DXF.",
              self.nest_for_cutting, "sheet metal dxf laser plasma layout stock", "File"),
            C("import", "Import STEP / STL", "Open a STEP, BREP or STL file in a new tab.", lambda: self.import_step(),
              "open file mesh stl", "File"),
            C("canvas", "Insert canvas", "Place a PNG or JPEG image on a plane or flat face, to sketch over.",
              lambda: self.insert_canvas(), "image photo picture trace reference drawing", "File"),
            C("import", "Component library", "Search a folder of STEP parts, see their previews and insert one.",
              self.open_step_library, "step parts browse servo motor bearing standard catalogue insert", "File"),
            C("export", "Export", "Export the model as STEP, STL, 3MF, OBJ or BREP.",
              lambda: self.export(None, None), "save stl step 3mf obj brep", "File"),
            C("dxf", "Export DXF", "Export the selected sketches and flat faces as a DXF for laser cutting, with "
              "the layers and colours of the profile you choose (e.g. K40 Whisperer).",
              lambda: self.export_dxf(), "laser cut engrave k40 whisperer outline sketch face profile colour", "File"),
            C("export", "Save image", "Save the 3D view as a PNG, with a transparent background if you like.",
              self.save_image, "png picture screenshot render print transparent", "File"),
            Command("history", tr("Compare Versions"), tr("What changed between two Versions of this Document, or "
                    "since one: the features added, removed and changed in each Part Studio."),
                    lambda: self.versions_ui.compare(), "version history what changed diff", tr("File"),
                    self.versions_ui.compare_blocked()),
            C("plane", "Hide planes and sketches", "Hide every plane and sketch, or show them all again if they're "
              "all hidden. (Shift+P hides planes, axes and mate connectors.)", self.toggle_construction_geometry,
              "construction geometry show hide planes sketches", "View"),
            C("part", "Auto colour all parts", "Give each part a different colour; again for a different set.",
              lambda: self._auto_color(list(self.doc.state.parts)), "color colours appearance", "View"),
            C("undo", "Undo", "Undo the last change (Ctrl+Z).", self.undo, "", "Edit"),
            C("redo", "Redo", "Redo what was undone (Ctrl+Y).", self.redo, "", "Edit"),
            C("section", "Section view", "Cut the model open with a plane to see inside (Shift+X).",
              self.toggle_section, "cross", "View"),
            Command("interference", "Interference detection", "Show where parts overlap.",
                    lambda: self.toggle_studio_interference(), "interference clash collision overlap check", "View",
                    "" if self.mode == "idle" else "Finish or cancel the open feature first"),
            C("hide", "Show or hide planes", "Show or hide the default planes and the planes you made (P).",
              lambda: self.vis_command("planes"), "visibility datum", "View"),
            C("hide", "Show or hide construction geometry", "Show or hide planes, axes and mate connectors "
              "together (Shift+P).", lambda: self.vis_command("construction"), "visibility planes axes datum", "View"),
            C("hide", "Show or hide mate connectors", "Show or hide the mate connectors (K).",
              lambda: self.vis_command("connectors"), "visibility triad", "View"),
            C("hide", "Show or hide sketches", "Hide every sketch, or show them all when none is showing "
              "(Shift+H).", lambda: self.vis_command("sketches"), "visibility", "View"),
            C("hide", "Hide", "Hide the selected parts, sketches, planes and axes (Y).",
              lambda: self.vis_command("hide"), "visibility", "View"),
            C("hide", "Isolate", "Hide every part but the selected ones (Shift+I).",
              lambda: self.vis_command("isolate"), "only visibility", "View"),
            C("hide", "Show all parts", "Show every hidden part (Shift+Y).",
              lambda: self.vis_command("show_all"), "unhide visibility", "View"),
            C("hide", "Make transparent", "Make the selected parts see-through, or solid again (Shift+T).",
              lambda: self.vis_command("transparent"), "see through translucent visibility", "View"),
            C("hide", "Hide context", "Hide every body of a Context (the selected one, or all of them); again to show "
              "it.", self.toggle_context_hidden, "hide context instances ghost visibility neighbours", "View"),
            C("hide", "Select through context", "Clicks go through Context bodies to the part you are editing "
              "(on by default); tick or untick it.", lambda: self.set_select_through_context(
                  not self.viewport.select_through),
              "select transparent geometry click through context pick see through", "View"),
            C("fit", "Zoom to fit", "Fit the whole model in the view (F).", lambda: self.viewport.fit(), "", "View"),
            C("iso", "Isometric view", "Look at the model from the isometric corner (Shift+7).",
              lambda: self.viewport.set_standard_view("Isometric"), "", "View"),
        ]
        for i, name in enumerate(VIEWS[:6], 1):
            cmds.append(C("iso", filled(N_("{name} view"), name=tr(name)),
                          filled(N_("Look at the model from the {name} (Shift+{i})."), name=tr(name).lower(), i=i),
                          lambda n=name: self.viewport.set_standard_view(n), "", "View"))
        for name in VIEWS[7:]:
            cmds.append(C("iso", filled(N_("{name} view"), name=tr(name)),
                          filled(N_("Look at the model from the {name} corner."), name=tr(name).lower()),
                          lambda n=name: self.viewport.set_standard_view(n), "", "View"))
        cmds += [
            C("iso", "Previous view", "Go back to the view before (Alt+Left).", lambda: self.viewport.previous_view(),
              "back undo view", "View"),
            C("fit", "Zoom to window", "Drag a box around the area to fill the view with (Shift+Z).",
              lambda: self.viewport.start_zoom_window(), "zoom box area", "View"),
            C("iso", "Named views", "Save the view under a name, or go back to a saved one.",
              self.named_views_dialog, "saved views camera", "View"),
            C("iso", "Perspective view", "Switch between perspective and parallel projection.",
              lambda: self.set_display("perspective", not self.viewport.cam.perspective), "projection", "View"),
            C("iso", "Graphics preferences", "Translucency, mesh quality and other display settings.",
              self.graphics_preferences, "display settings render", "View"),
        ]
        for key, label in RENDER_MODES:
            cmds.append(C("iso", label, filled(N_("Draw the parts {mode}."), mode=tr(label).lower()),
                          lambda k=key: self.set_display("render_mode", k), "render display mode", "View"))
        if self.context_bar.context_fid() is not None:
            cmds.append(C("assembly", "Go to assembly", "Switch to the Assembly this Part Studio's Context was "
                          "captured from.", self.context_bar.go_to_assembly, "context tab", "View"))
        from . import pyfeature_ui, plugin_ui
        return cmds + pyfeature_ui.palette_commands(self) + plugin_ui.palette_commands(self, C)

    # the sketch toolbar's tools and constraints, in toolbar order: (key, name, extra match words)
    SKETCH_PALETTE = (
        ("select", "Select", "pointer arrow"), ("line", "Line", "segment"), ("rect", "Corner rectangle", "box"),
        ("center_rect", "Center rectangle", "centre box"), ("circle", "Circle", "round"),
        ("polygon", "Polygon", "hexagon pentagon regular sides"), ("arc3", "3-point arc", "three point"),
        ("arc_center", "Center-point arc", "centre point"), ("spline", "Spline", "curve through points"),
        ("ellipse", "Ellipse", "oval"), ("text", "Text", "letters font engrave"), ("point", "Point", "vertex"),
        ("dimension", "Dimension", "smart dimension size measure"),
        ("sk_fillet", "Sketch fillet", "round corner radius"), ("offset", "Offset", "parallel copy both sides"),
        ("slot", "Slot", "obround stadium offset both sides bi-directional offset wall and slot from curve"), ("sk_mirror", "Mirror", "symmetry"),
        ("sk_lpattern", "Linear pattern", "array copies"), ("sk_cpattern", "Circular pattern", "array copies polar"),
        ("use", "Use", "project convert intersect part edges"), ("trim", "Trim", "cut remove"),
        ("sk_extend", "Extend", "lengthen"),
        ("insert_file", "Insert DXF or SVG", "insert dxf or dwg import dxf import svg logo dwg file drawing"))

    def _palette_sketch_commands(self, C):
        """Search tools entries while a sketch is open: the sketch toolbar's tools, constraints and view commands."""
        from .sketcher import CONSTRAINT_TOOLS, TOOL_HINTS
        grp = "Sketch"
        cmds = [C("undo", "Undo", "Undo the last sketch change (Ctrl+Z).", self.undo, "", "Edit"),
                C("redo", "Redo", "Redo what was undone (Ctrl+Y).", self.redo, "", "Edit")]
        for key, name, kw in self.SKETCH_PALETTE:
            act = (lambda: self._sk("insert_file")) if key == "insert_file" else (lambda k=key: self._sk_tool(k))
            cmds.append(C({"select": "point", "text": "sk_text", "insert_file": "import"}.get(key, key), name,
                          TOOL_HINTS.get(key) or filled(N_("{name} — sketch tool."), name=tr(name)), act, kw, grp))
        cmds.append(C("construction", "Construction", "Turn the selected geometry into construction geometry, or "
                      "back (Q).", lambda: self._sk("toggle_construction"), "toggle reference helper", grp))
        for name, tip in CONSTRAINT_TOOLS.items():
            cmds.append(C(name, name.capitalize(), tip + ".", lambda n=name: self._sk_tool(n), "constraint relation",
                          "Constraint"))
        cmds += [C("delete", "Delete selected", "Delete the selected sketch geometry (Del).",
                   lambda: self._sk("delete_selection"), "remove erase", grp),
                 C("normal_to", "Normal to sketch", "Turn the view to look straight at the sketch plane (N).",
                   self._normal_to_sketch, "view perpendicular plane", "View"),
                 C("fit", "Zoom to fit", "Fit the whole model in the view (F).", lambda: self.viewport.fit(), "",
                   "View"),
                 C("iso", "Isometric view", "Look at the model from the isometric corner (Shift+7).",
                   lambda: self.viewport.set_standard_view("Isometric"), "", "View")]
        for i, name in enumerate(VIEWS[:6], 1):
            cmds.append(C("iso", filled(N_("{name} view"), name=tr(name)),
                          filled(N_("Look at the model from the {name} (Shift+{i})."), name=tr(name).lower(), i=i),
                          lambda n=name: self.viewport.set_standard_view(n), "", "View"))
        cmds.append(C("sketch", "Finish sketch", "Save the sketch and leave sketch mode.", self.finish_sketch,
                      "done accept exit close ok", grp))
        return cmds

    def _palette_variable_commands(self, C):
        """Search tools entries for a Variable Studio tab: only what needs no 3D view."""
        return [
            C("part", "New Part Studio", "Create a Part Studio tab (Ctrl+N).", self.new_doc, "create tab", "File"),
            C("assembly", "New Assembly", "Create an Assembly tab (Ctrl+Shift+N).", self.new_assembly,
              "create tab", "File"),
            C("drawing", "New Drawing", "Create a Drawing tab.", lambda: self.new_drawing(), "create tab", "File"),
            C("import", "Import STEP", "Open a STEP file in a new tab.", lambda: self.import_step(), "open file",
              "File"),
            C("import", "Component library", "Search a folder of STEP parts, see their previews and insert one.",
              self.open_step_library, "step parts browse servo motor bearing standard catalogue insert", "File"),
            C("export", "Save", "Save this tab (Ctrl+S).", self.save, "write store", "File"),
            C("export", "Save as", "Save this tab under a new name (Ctrl+Shift+S).", self.save_as, "write store",
              "File"),
            C("export", "Keyboard shortcuts", "List the keyboard shortcuts.", self.show_shortcuts,
              "keys help hotkeys", "Help"),
        ]

    def _derived_blocked(self):
        """Why Derived cannot start in the current tab (None when it can): a Part Studio outside a Document has
        no other tab to read from (decision d-i1-7-loose)."""
        if self._folder_tab(self.doc) is None:
            return DERIVED_LOOSE
        return None

    def _start_derived(self):
        why = self._derived_blocked()
        if why:
            self.status.showMessage(why, 6000)
            return
        self.start_feature("derived")

    def open_command_search(self):
        if self.mode == "dialog":
            self.status.showMessage("Finish or cancel the open tool first, then search tools.", 5000)
            return
        host = self.view_stack.currentWidget()      # the 3D view, the drawing sheet or the variables table
        if getattr(self, "_palette", None) is None:
            from .palette import CommandPalette
            self._palette = CommandPalette(host, self._palette_commands)
        elif self._palette.parentWidget() is not host:
            self._palette.setParent(host)
        self._palette.open()

    def open_s_menu(self):
        """S: a grid of your favourite tools for where you are (sketch, Part Studio, assembly, drawing) at the
        mouse."""
        if self.main_stack.currentWidget() is getattr(self, "home", None):
            return                                         # on the Home page: no tools to offer
        from .shortcut_menu import ShortcutPopup, current_context
        self._s_popup = ShortcutPopup(self, current_context(self))
        self._s_popup.popup_at()

    def customize_toolbar(self):
        """View → Customize toolbar… (or right-click a toolbar): the toolbar shown, in your order (#45)."""
        from . import toolbar_layout
        return toolbar_layout.customize(self)

    def customize_s_menu(self):
        from .shortcut_menu import CustomizeDialog, current_context
        CustomizeDialog(self, current_context(self)).exec()

    SELECT_DEFAULTS = {"vertex": True, "edge": True, "face": True, "part": False, "sketch": True, "plane": True,
                       "axis": True}

    def _selection_filter_changed(self, _checked=None):
        kinds = set()
        for a in self.sel_actions.values():
            if a.isChecked():
                kinds.update(a.data())
        vp = self.viewport
        is_default = all(a.isChecked() == self.SELECT_DEFAULTS[k] for k, a in self.sel_actions.items())
        vp.user_filter = None if is_default else kinds
        self.sel_btn.setText(tr("Select") + ("" if is_default else " •"))
        # drop anything already selected that can no longer be selected
        managed = {k for a in self.sel_actions.values() for k in a.data()}
        keep = [pk for pk in vp.selection if pk.kind not in managed or vp._allowed(pk.kind)]
        if len(keep) != len(vp.selection):
            vp.set_selection(keep)
        vp.hover = None
        vp.update()

    def _reset_selection_filter(self):
        for k, a in self.sel_actions.items():
            a.blockSignals(True)
            a.setChecked(self.SELECT_DEFAULTS[k])
            a.blockSignals(False)
        self._selection_filter_changed()

    def _add_action(self, menu, text, slot, shortcut=None):
        """A menu entry; its text is translated here."""
        a = QAction(tr(text), self)
        if shortcut:
            a.setShortcut(QKeySequence(shortcut))
            a.setShortcutContext(Qt.WindowShortcut)
            self.addAction(a)
        a.triggered.connect(slot)
        menu.addAction(a)
        return a

    def _tb(self, layout, name, tip, slot, checkable=False):
        """A toolbar button; its tip is translated here."""
        tip = tr(tip)
        b = QToolButton()
        b.setIcon(icon(name))
        b.setProperty("icon_name", name)
        b.setIconSize(QSize(26, 26))
        b.setToolTip(tip)
        b.setCheckable(checkable)
        b.setAutoRaise(True)
        b.clicked.connect(slot)
        layout.addWidget(b)
        self._tool_specs[b] = [{"name": name, "tip": tip, "run": slot, "checkable": checkable}]
        return b

    def _tb_group(self, layout, items):
        """A toolbar button with a ▾ menu, like Onshape's: the arrow lists the tools, and the button shows and runs
        the one picked from it last (at first, the first one). items: (icon name, tooltip, slot). Returns it."""
        items = [(n, tr(tip), slot) for n, tip, slot in items]
        name0, tip0, slot0 = items[0]
        current = {"slot": slot0}
        b = self._tb(layout, name0, tip0, lambda: current["slot"]())
        b.setPopupMode(QToolButton.MenuButtonPopup)
        m = _menu_with_big_icons(b)
        for name, tip, slot in items:
            label = tip.split(" — ")[0]
            a = m.addAction(icon(name), label)
            a.setToolTip(tip)
            a.setProperty("icon_name", name)
            a.triggered.connect(lambda _=False, n=name, t=tip, sl=slot: self._group_pick(b, current, n, t, sl))
            self._menu_actions.append((a, name))
        m.setToolTipsVisible(True)
        b.setMenu(m)
        b.setProperty("group", [n for n, _t, _s in items])
        self._tool_specs[b] = [{"name": n, "tip": t, "run": sl} for n, t, sl in items]
        return b

    @staticmethod
    def _group_pick(b, current, name, tip, slot):
        """A tool picked from a ▾ menu: the button now shows it and runs it, and it starts."""
        current["slot"] = slot
        b.setProperty("icon_name", name)
        b.setIcon(icon(name))
        b.setToolTip(tip)
        slot()

    def _build_feature_toolbar(self):
        """Part Studio tools in Onshape's order: Sketch first (with its name), then features in groups, with
        related tools under a ▾ (patterns, direct edits, sheet metal …)."""
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(8, 2, 8, 2)
        h.setSpacing(2)
        self._menu_actions = getattr(self, "_menu_actions", [])
        F_ = lambda n: (lambda: self.start_feature(n))      # noqa: E731
        self.btn_undo = self._tb(h, "undo", "Undo (Ctrl+Z)", self.undo)
        self.btn_redo = self._tb(h, "redo", "Redo (Ctrl+Y)", self.redo)
        h.addWidget(_sep())
        sk = self._tb(h, "sketch", "Sketch (Shift+S) — select a plane or flat face first, or pick one after",
                      lambda: self.start_sketch())
        sk.setText(tr("Sketch"))
        sk.setProperty("command_id", "sketch")
        sk.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        sk.setObjectName("sketchButton")
        h.addWidget(_sep())
        # make solids and surfaces
        self._tb(h, "extrude", "Extrude (Shift+E)", F_("extrude"))
        self._tb(h, "revolve", "Revolve (Shift+W)", F_("revolve"))
        self._tb(h, "sweep", "Sweep — a profile along a path", F_("sweep"))
        self._tb(h, "loft", "Loft — blend between profiles", F_("loft"))
        self._tb_group(h, [("thicken", "Thicken — surfaces or faces into solids", F_("thicken")),
                           ("enclose", "Enclose — a solid from the space surfaces and planes close off",
                            F_("enclose"))])
        h.addWidget(_sep())
        # change them
        self._tb(h, "fillet", "Fillet (Shift+F)", F_("fillet"))
        self._tb(h, "chamfer", "Chamfer", F_("chamfer"))
        self._tb(h, "draft", "Draft — angle side faces", F_("draft"))
        self._tb(h, "rib", "Rib — a wall from sketch lines out to the part", F_("rib"))
        self._tb(h, "shell", "Shell", F_("shell"))
        self._tb_group(h, [("hole", "Hole — custom or ISO clearance / tapped", F_("hole")),
                           ("thread", "Thread — real ISO threads on holes and shafts", F_("thread"))])
        h.addWidget(_sep())
        # copy them
        self._tb_group(h, [("linear_pattern", "Linear pattern", F_("linear_pattern")),
                           ("circular_pattern", "Circular pattern", F_("circular_pattern")),
                           ("curve_pattern", "Curve pattern — copies along a path, turning with it",
                            F_("curve_pattern")),
                           ("point_pattern", "Point pattern — a copy at each picked point", F_("point_pattern"))])
        self._tb(h, "mirror", "Mirror", F_("mirror"))
        h.addWidget(_sep())
        # combine, cut up and move parts
        self._tb(h, "boolean", "Boolean — union, subtract or intersect parts", F_("boolean"))
        self._tb(h, "split", "Split — parts with planes, faces or sketch curves", F_("split"))
        self._tb_group(h, [("move", "Transform — by XYZ, a line, a distance, point to point, rotate, mate connectors "
                                    "or scale; move or copy parts", F_("move")),
                           ("mate_connector", "Mate connector — a frame on a face, edge or vertex (Shift: the next "
                                              "point on the face)", F_("mate_connector"))])
        self._tb(h, "delete_part", "Delete part — remove parts from here on", F_("delete_part"))
        self._tb_group(h, [("compound", "Compound — solids as one part that share the faces where they touch "
                                        "(glue faces)", F_("compound")),
                           ("explode_part", "Explode — a part into its solids (a compound back apart), faces or "
                                            "edges", F_("explode_part"))])
        self._tb_group(h, [("delete_face", "Delete face — remove fillets, chamfers, bosses and holes from imported "
                                           "parts (heal, cap or leave open)", F_("delete_face")),
                           ("move_face", "Move face — push or pull flat faces", F_("move_face"))])
        # surfaces, as Onshape groups them: Offset surface on the button, the rest under its ▾
        self._tb_group(h, [("offset_surface", "Offset surface — a new surface a set distance from faces (0: a copy)",
                            F_("offset_surface")),
                           ("fill", "Fill — a surface patch over a closed loop of edges or sketch curves",
                            F_("fill")),
                           ("constrained_surface", "Constrained surface — a surface fitted through points",
                            F_("constrained_surface")),
                           ("boundary_surface", "Boundary surface — a surface through U and V curves",
                            F_("boundary_surface"))])
        h.addWidget(_sep())
        # construction
        self._tb(h, "plane", "Plane", F_("plane"))
        self._tb(h, "axis", "Axis", F_("axis"))
        self._tb(h, "helix", "Helix — a helix curve (a path for springs and threads)", F_("helix"))
        h.addWidget(_sep())
        # frames (structural members), as Onshape groups them: Frame on the button, the rest under its ▾ (they
        # share the sheet metal tools' section: a divider of their own would renumber the ones after it, which
        # saved toolbar layouts name, #45)
        self._tb_group(h, [
            ("frame", "Frame — structural members along sketch curves and edges (tubes, angles, beams or a sketch "
                      "profile)", F_("frame")),
            ("frame_trim", "Frame trim — trim segments against each other, or back to a face or plane",
             F_("frame_trim")),
            ("gusset", "Gusset — a plate in the corner where two segments meet", F_("gusset")),
            ("end_cap", "End cap — close the open ends of segments", F_("end_cap")),
            ("tag_profile", "Tag profile — a sketch profile's description, standard and alignment points",
             F_("tag_profile")),
            ("cut_list", "Cut list — a table of the segments: quantity, length, end angles", F_("cut_list")),
            ("cut_list_table", "Cut list table — move or hide columns, copy the table or export CSV",
             self.show_cut_list)])
        # sheet metal
        self._tb_group(h, [
            ("sm_base", "Sheet metal — a flat sheet from a sketch (thickness, bend radius, K-factor)", F_("sm_base")),
            ("sm_flange", "Flange — bend the sheet up along edges", F_("sm_flange")),
            ("sm_hem", "Hem — fold edges right back over the sheet", F_("sm_hem")),
            ("sm_jog", "Jog — step the sheet up or down from an edge and carry on", F_("sm_jog")),
            ("sm_tab", "Tab — more sheet in a panel's plane, from a sketch on its face", F_("sm_tab")),
            ("sm_convert", "Convert — make a flat plate (an imported one, say) into sheet metal", F_("sm_convert")),
            ("flat_dxf", "Export flat pattern DXF — for laser / plasma cutting", lambda: self.export_flat_dxf()),
            ("nest", "Nest for cutting — lay several flat patterns out on stock sheets, one DXF",
             self.nest_for_cutting)])
        self.btn_flat = self._tb(h, "flat", "Flat pattern — show sheet metal parts unfolded", self.toggle_flat,
                                 checkable=True)
        h.addWidget(_sep())
        self.btn_sim = self._tb(h, "simulation", "Simulation — stress and deflection of a part under load, or how hot "
                                "it runs with heat going in (a heatsink)", lambda: self.toggle_simulation(),
                                checkable=True)
        h.addWidget(_sep())
        # the Part Studio itself: variables, configurations, linked parts, history, plugins
        self._tb_group(h, [("variable", "Variable — a #name for any dimension: a length, angle, number or text, or "
                            "measured from the model (it follows the model)", F_("measure_value")),
                           ("variables_table", "Variables table — every variable, its value and what uses it; "
                            "change values and names in place", self.show_variables),
                           ("variable_studio_ref", "Variable Studio reference — use the variables of a Variable "
                            "Studio tab", F_("variable_studio_ref"))])
        # one ▾ for the tools about this Part Studio as a whole (three buttons made the toolbar wider than a 1920
        # screen): Configurations on the button, the fork's Derived and Compare Versions under it
        self._tb_group(h, [("configs", "Configurations — sizes / versions of this part from a table of variable "
                            "values", self.edit_configs),
                           ("derived", "Derived — parts and sketches from another Part Studio of this Document",
                            self._start_derived),
                           ("history", "Compare Versions — what changed between two Versions of this Document",
                            lambda: self.versions_ui.compare())])
        self.plugin_btn = self._tb(h, "plugin", "Plugins — features and commands added by Python plugins",
                                   lambda: None)
        self.plugin_btn.setPopupMode(QToolButton.InstantPopup)
        pm = QMenu(self.plugin_btn)
        from . import plugin_ui
        pm.aboutToShow.connect(lambda m=pm: plugin_ui.fill_menu(m, self))
        self.plugin_btn.setMenu(pm)
        self.config_box = QComboBox()
        self.config_box.setToolTip(tr("The configuration shown"))
        self.config_box.setMinimumWidth(110)
        self.config_box.activated.connect(lambda i: self.doc.set_active_config(i) if self.doc is not None and
                                          hasattr(self.doc, "set_active_config") else None)
        self.config_box.hide()
        h.addWidget(self.config_box)
        h.addWidget(_sep())
        from . import pyfeature_ui
        pyfeature_ui.install()
        pyfeature_ui.toolbar_button(self, h)               # one ▾ button per Python feature plugin (gears, …)
        self._tb(h, "import", "Import STEP / STL (opens in a new tab)", lambda: self.import_step())
        self._tb(h, "canvas", "Canvas — place a PNG or JPEG image on a plane or flat face, to sketch over",
                 lambda: self.insert_canvas())
        self._tb(h, "export", "Export STEP / STL / 3MF / OBJ / BREP", lambda: self.export(None, None))
        h.addStretch(1)
        self.btn_section = self._tb(h, "section", "Section view (Shift+X) — select a face or plane first to cut there",
                                    self.toggle_section, checkable=True)
        self.btn_pinterf = self._tb(h, "interference", "Interference detection — show where parts overlap",
                                    lambda checked=False: self.toggle_studio_interference(checked), checkable=True)
        self._tb(h, "fit", "Zoom to fit (F)", lambda: self.viewport.fit())
        self._tb(h, "iso", "Isometric (Shift+7)", lambda: self.viewport.set_standard_view("Isometric"))
        return w

    def _build_assembly_toolbar(self):
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(8, 2, 8, 2)
        h.setSpacing(2)
        a = self.asm
        self.btn_aundo = self._tb(h, "undo", "Undo (Ctrl+Z)", self.undo)
        self.btn_aredo = self._tb(h, "redo", "Redo (Ctrl+Y)", self.redo)
        h.addWidget(_sep())
        self._tb(h, "insert", "Insert — add parts from your Part Studios or a file (I)", a.toggle_insert)
        h.addWidget(_sep())
        from ..assembly import MATE_TYPES, RELATION_TYPES
        for t, (label, tip) in MATE_TYPES.items():
            key = {"fastened": " (Shift+F)", "revolute": " (Shift+R)", "slider": " (Shift+L)"}.get(t, "")
            self._tb(h, "m_" + t, tr("{name} mate").format(name=tr(label)) + f"{key} — {tr(tip)}", lambda _=False, tt=t: a.start_mate(tt))
        h.addWidget(_sep())
        for t, spec in RELATION_TYPES.items():
            self._tb(h, "r_" + t, tr("{label} relation — {help}").format(label=tr(spec['label']), help=tr(spec['help'])),
                     lambda _=False, tt=t: a.start_relation(tt))
        h.addWidget(_sep())
        self._tb(h, "move", "Move / rotate the selected parts by exact amounts", lambda: a.start_move())
        self._tb(h, "fix", "Fix / unfix the selected parts", self._asm_toggle_fix)
        self.btn_group = self._tb(h, "group", "Group the selected parts so they move as one body", self._asm_group)
        h.addWidget(_sep())
        self.btn_interf = self._tb(h, "interference", "Interference detection — show where parts overlap",
                                   lambda: a.toggle_interference(), checkable=True)
        self._tb(h, "linear_pattern", "Linear pattern of the selected parts", lambda: a.pattern_dialog("linear"))
        self._tb(h, "circular_pattern", "Circular pattern of the selected parts", lambda: a.pattern_dialog("circular"))
        self._tb(h, "bom", "Bill of materials", a.show_bom)
        self._tb(h, "explode", "Exploded view — slide the parts apart for pictures and drawings", a.toggle_explode)
        self._tb(h, "export", "Export the assembly (STEP keeps the parts, names and colours)",
                 lambda: self.export(None, None))
        h.addStretch(1)
        self.btn_asection = self._tb(h, "section", "Section view (Shift+X)", self.toggle_section, checkable=True)
        self._tb(h, "fit", "Zoom to fit (F)", lambda: self.viewport.fit())
        self._tb(h, "iso", "Isometric (Shift+7)", lambda: self.viewport.set_standard_view("Isometric"))
        return w

    def _build_drawing_toolbar(self):
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(8, 2, 8, 2)
        h.setSpacing(2)
        d = self.dwg
        self._tb(h, "undo", "Undo (Ctrl+Z)", self.undo)
        self._tb(h, "redo", "Redo (Ctrl+Y)", self.redo)
        h.addWidget(_sep())
        self._tb(h, "base_view", "Insert view — front, top, side, isometric …", d.insert_view)
        self._dwg_buttons = {}
        self._dwg_buttons["projected"] = self._tb(h, "proj_view", "Projected view — pick a view, then click beside "
                                                  "it (off a corner for an isometric)", lambda: d.set_tool("projected"),
                                                  checkable=True)
        self._dwg_buttons["section"] = self._tb(h, "section_view", "Section view — draw the cutting line across a "
                                                "view, then place the section", lambda: d.set_tool("section"),
                                                checkable=True)
        self._dwg_buttons["detail"] = self._tb(h, "detail_view", "Detail view — circle an area to show it larger",
                                               lambda: d.set_tool("detail"), checkable=True)
        h.addWidget(_sep())
        self._dwg_buttons["dim"] = self._tb(h, "dim", "Dimension (D) — click an edge, a circle, or two points, then "
                                            "where it goes", lambda: d.set_tool("dim"), checkable=True)
        self._dwg_buttons["note"] = self._tb(h, "note", "Note (N)", lambda: d.set_tool("note"), checkable=True)
        h.addWidget(_sep())
        self._tb(h, "bom", "Parts list — the bill of materials as a table on the sheet", d.add_parts_list)
        self._dwg_buttons["balloon"] = self._tb(h, "balloon", "Balloon — click a part, then where its number goes",
                                                lambda: d.set_tool("balloon"), checkable=True)
        self._tb(h, "auto_balloon", "Auto balloon — number every part in the selected view", lambda: d.auto_balloon())
        h.addWidget(_sep())
        self._tb(h, "sheet", "Sheet size, scale, projection and title block", d.sheet_setup)
        h.addWidget(_sep())
        self._tb(h, "dxf", "Export DXF — opens in AutoCAD", lambda: d.export("dxf"))
        self._tb(h, "pdf", "Export PDF", lambda: d.export("pdf"))
        h.addStretch(1)
        self._tb(h, "fit", "Zoom to fit (F)", lambda: d.canvas.fit())
        return w

    def dwg_tool_changed(self, tool):
        for name, b in getattr(self, "_dwg_buttons", {}).items():
            b.setChecked(name == tool)

    @property
    def is_dwg(self):
        return getattr(self.doc, "kind", "studio") == "drawing"

    def _asm_group(self):
        if not self.asm.can_group():
            self.status.showMessage("Select two or more parts that are not already in a group", 4000)
            return
        self.asm.group_selected()

    def _asm_toggle_fix(self):
        ids = self.asm.selected_instance_ids()
        if not ids:
            self.status.showMessage("Select a part first (in the list or the graphics area)", 4000)
            return
        fix = not all(self.doc.instance(i).get("fixed") for i in ids)
        self.doc.checkpoint()
        for i in ids:
            self.doc.instance(i)["fixed"] = fix
        self.doc.solve()
        self.doc.notify()

    @property
    def is_asm(self):
        return getattr(self.doc, "kind", "studio") == "assembly"

    def _build_sketch_toolbar(self):
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(8, 2, 8, 2)
        h.setSpacing(2)
        self._tb(h, "undo", "Undo (Ctrl+Z)", lambda: self._sk("undo"))
        self._tb(h, "redo", "Redo (Ctrl+Y)", lambda: self._sk("redo"))
        h.addWidget(_sep())
        b = self._tb(h, "point", "Select (Esc)", lambda: self._sk_tool("select"), checkable=True)
        b.setIcon(self._arrow_icon())
        b.setProperty("icon_name", "__arrow")
        self._sketch_buttons["select"] = b
        # like Onshape, variants of a tool share a button: it shows (and repeats) the one used last, ▾ lists them
        self._sk_group(h, [("line", "Line (L)"),
                           ("line_mid", "Midpoint line — click the middle, then one end")])
        self._sk_group(h, [("rect", "Corner rectangle (G)"), ("center_rect", "Center rectangle (R)"),
                           ("rect3", "Aligned rectangle — two corners for one side, then the width")])
        self._sk_group(h, [("polygon", "Inscribed polygon — corners on a circle; type the number of "
                                       "sides (6 to start: a hexagon)"),
                           ("polygon_out", "Circumscribed polygon — sides touch a circle (size across flats); "
                                           "type the number of sides")])
        self._sk_group(h, [("circle", "Circle (C)"), ("ellipse", "Ellipse")])
        self._sk_group(h, [("arc3", "3-point arc (A)"), ("arc_center", "Center-point arc"),
                           ("arc_tan", "Tangent arc (Shift+A) — carry on smoothly from the end of a line or arc"),
                           ("ellipse_arc", "Elliptical arc — centre, long axis, width, then start and end"),
                           ("conic", "Conic — start, end, shoulder point, then rho")])
        self._sk_group(h, [("spline", "Spline — through the points you click; double-click or Enter to finish"),
                           ("spline_cp", "Control-point spline — the points pull the curve (Bézier style)")])
        self._sketch_buttons["point"] = self._tb(h, "point", "Point (Shift+S)", lambda: self._sk_tool("point"),
                                                 checkable=True)
        self._sketch_buttons["text"] = self._tb(h, "sk_text", "Text", lambda: self._sk_tool("text"), checkable=True)
        h.addWidget(_sep())
        b = self._tb(h, "construction", "Construction (Q)", lambda: self._sk("toggle_construction"), checkable=True)
        self._sketch_buttons["construction"] = b
        b = self._tb(h, "dimension", "Dimension (D)", lambda: self._sk_tool("dimension"), checkable=True)
        self._sketch_buttons["dimension"] = b
        h.addWidget(_sep())
        for name in ("coincident", "horizontal", "vertical", "parallel", "perpendicular", "tangent",
                     "equal", "midpoint", "concentric", "symmetric", "fix", "normal"):
            label = name.capitalize()
            keys = {"coincident": " (I)", "horizontal": " (H)", "vertical": " (V)", "equal": " (E)", "tangent": " (T)",
                    "parallel": " (B)", "perpendicular": " (Shift+L)", "concentric": " (Shift+O)",
                    "midpoint": " (Shift+M)", "symmetric": " (Shift+Q)", "fix": " (Shift+J)"}
            b = self._tb(h, name, tr(label) + keys.get(name, "") + " — " + tr(CONSTRAINT_TOOLS[name]),
                         lambda _=False, n=name: self._sk_tool(n), checkable=True)
            self._sketch_buttons[name] = b
        h.addWidget(_sep())
        self._sk_group(h, [("sk_fillet", "Sketch fillet (Shift+F) — round a corner"),
                           ("sk_chamfer", "Sketch chamfer — cut a corner straight")])
        self._sk_group(h, [("offset", "Offset (O)"), ("slot", "Slot — two end centres, then the width")])
        b = QToolButton()
        b.setText(tr("Both sides"))
        b.setProperty("command_id", "offset_both")      # a stable id for saved toolbar layouts (not its position),
        b.setProperty("icon_name", "offset")            # and an icon for its row in Customize toolbar
        b.setToolTip(tr("Offset to both sides of the line, arc or chain at once"))
        b.setCheckable(True)
        b.setAutoRaise(True)
        b.toggled.connect(self._set_offset_both)
        b.setVisible(False)
        h.addWidget(b)
        self._offset_both_btn = b
        self._sketch_buttons["sk_mirror"] = self._tb(h, "sk_mirror", "Mirror — select the mirror line, then the "
                                                     "entities to mirror", lambda: self._sk_tool("sk_mirror"),
                                                     checkable=True)
        self._sk_group(h, [("sk_transform", "Transform — select geometry, then move and turn it"),
                           ("sk_copy", "Copy — select geometry, then place a moved / turned copy")])
        self._sk_group(h, [("sk_lpattern", "Linear pattern — select geometry, then a direction line"),
                           ("sk_cpattern", "Circular pattern — select geometry, then the centre point")])
        h.addWidget(_sep())
        self._sk_group(h, [("use", "Use (project) part edges (U)"),
                           ("use_intersect", "Intersect — where part faces cross the sketch plane")])
        self._sk_group(h, [("trim", "Trim (M)"), ("sk_split", "Split — cut a line or arc in two where you click"),
                           ("sk_extend", "Extend (X) — lengthen a line or arc to the next curve")])
        self._tb(h, "delete", "Delete selected (Del)", lambda: self._sk("delete_selection"))
        self._tb_group(h, [("insert_dxf", "Insert DXF — bring a drawing's lines, arcs and curves into the sketch",
                            self._sketch_insert_dxf),
                           ("import", "Insert DXF or SVG — put a drawing or logo file into this sketch, with its "
                            "size and layers", lambda: self._sk("insert_file")),
                           ("insert_image", "Insert image — a picture to trace over", self._sketch_insert_image)])
        h.addStretch(1)
        self._tb(h, "normal_to", "Normal to sketch (N)", self._normal_to_sketch)
        self._tb(h, "fit", "Zoom to fit (F, or double-click the middle button)", lambda: self.viewport.fit())
        h.addWidget(_sep())
        # straight on to 3D: finish the sketch and start the feature with its regions already picked
        self._tb_group(h, [(f, tip, lambda _=False, f=f: self._feature_from_sketch(f)) for f, tip in (
            ("extrude", "Extrude this sketch (Shift+E)"),
            ("revolve", "Revolve this sketch (Shift+W) — a straight line picked first is the axis"),
            ("sweep", "Sweep this sketch — curves picked first (joined end to end) are the path"))])
        done = QToolButton()
        done.setText(tr("✓  Finish sketch"))
        done.setProperty("command_id", "finish_sketch")
        done.setStyleSheet("QToolButton { background:%s; color:white; font-weight:600; padding:5px 12px; border-radius:4px; }"
                           "QToolButton:hover { background:%s; }" % (theme.ACCENT, theme.ACCENT_DARK))
        done.clicked.connect(self.finish_sketch)
        h.addWidget(done)
        return w

    def _sketch_insert_dxf(self):
        if not self.sketcher:
            return
        path, _ = filedlg.getOpenFileName(self, "Insert DXF into the sketch", "", "DXF drawings (*.dxf)")
        if not path:
            return
        try:
            rep = self.sketcher.insert_dxf(path)
        except Exception as err:
            QMessageBox.warning(self, APP_NAME, f"Couldn't read that DXF: {err}")
            return
        skipped = ", ".join(f"{n} {t.lower()}" for t, n in sorted(rep["skipped"].items()))
        self.status.showMessage(f"Inserted {rep['added']} item(s) from {os.path.basename(path)}"
                                + (f" (skipped {skipped})" if skipped else ""), 8000)
        self.viewport.fit()

    def _sketch_insert_image(self):
        if not self.sketcher:
            return
        path, _ = filedlg.getOpenFileName(self, "Insert image into the sketch", "",
                                          "Pictures (*.png *.jpg *.jpeg *.bmp *.gif *.webp)")
        if not path:
            return
        try:
            self.sketcher.insert_image(path)
        except ValueError as err:
            QMessageBox.warning(self, APP_NAME, str(err))
            return
        self.status.showMessage("Image inserted, 100 mm wide: dimension between its bottom corners to set its "
                                "size", 8000)
        self.viewport.fit()

    def _sk_group(self, layout, items):
        """Sketch tools that share one button (rectangle / centre rectangle / hexagon …): the button shows the
        variant used last and clicking it starts that one again; ▾ lists them all."""
        items = [(n, tr(tip)) for n, tip in items]
        icon_of = {"text": "sk_text"}
        b = self._tb(layout, icon_of.get(items[0][0], items[0][0]), items[0][1],
                     lambda: self._sk_tool(b.property("current")), checkable=True)
        b.setProperty("current", items[0][0])
        b.setPopupMode(QToolButton.MenuButtonPopup)
        m = _menu_with_big_icons(b)
        for name, tip in items:
            a = m.addAction(icon(icon_of.get(name, name)), tip.split(" — ")[0])
            a.setToolTip(tip)
            a.triggered.connect(lambda _=False, n=name: self._sk_tool(n))
            self._menu_actions.append((a, icon_of.get(name, name)))
            self._sketch_buttons[name] = b
        m.setToolTipsVisible(True)
        b.setMenu(m)
        b.setProperty("tips", {n: t for n, t in items})
        self._tool_specs[b] = [{"name": icon_of.get(n, n), "tip": t, "sk": n} for n, t in items]
        return b

    def _arrow_icon(self):
        from PySide6.QtGui import QPixmap, QPainter, QPolygonF, QIcon
        from PySide6.QtCore import QPointF
        pm = QPixmap(64, 64)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        p.scale(2, 2)
        p.setBrush(QColor(theme.ICON_INK))
        p.setPen(Qt.NoPen)
        p.drawPolygon(QPolygonF([QPointF(10, 5), QPointF(10, 25), QPointF(15, 20), QPointF(19, 28),
                                 QPointF(22, 26.5), QPointF(18, 19), QPointF(24, 19)]))
        p.end()
        pm.setDevicePixelRatio(2)
        return QIcon(pm)

    def _bind_shortcuts(self):
        def sc(key, fn):
            s = QShortcut(QKeySequence(key), self)
            s.setContext(Qt.WindowShortcut)
            s.activated.connect(fn)
            return s
        sc("Alt+C", self.open_command_search)
        sc("Ctrl+Space", self.open_command_search)
        sc("Alt+`", self.open_command_search)
        sc("Ctrl+Z", self.undo)
        sc("Ctrl+C", self.copy_features)
        sc("Ctrl+V", self.paste_features)
        sc("Ctrl+Y", self.redo)
        sc("Ctrl+Shift+Z", self.redo)
        sc("Shift+S", lambda: self._sk_key("Shift+S") or (
            self.start_sketch() if self.mode == "idle" and not self.is_dwg else None))
        sc("Shift+E", lambda: self._feature_from_sketch("extrude"))
        sc("Shift+W", lambda: self._feature_from_sketch("revolve"))
        sc("Shift+F", lambda: self._sk_key("Shift+F") or self._refuse_edit() or (
            self.asm.start_mate("fastened") if self.is_asm else self.start_feature("fillet")))
        # ---- Onshape's 3D view keys (in a sketch, letters the sketch uses go to its tools instead). P, Shift+P,
        # Shift+H, Y, Shift+Y, Shift+I, Shift+X, Shift+T, K and J are the visibility keys (VIS_KEYS, below)
        sc("Shift+V", self.named_views_dialog)
        sc("Shift+R", lambda: (self.asm.start_mate("revolute") if self.mode == "idle" else None) if self.is_asm
           else self.set_display("high_quality", not self.viewport.high_quality))
        sc("Z", lambda: self.viewport.zoom_step(1.4))
        sc("W", lambda: self.viewport.start_zoom_window())
        sc("Shift+N", self.rename_selected)
        sc("?", self.show_shortcuts)
        sc("Shift+?", self.show_shortcuts)
        self._backtick_shortcut = sc("`", self.select_other_at_cursor)
        sc("M", lambda: self._sk_key("M") or (self.asm.start_mate("fastened") if self.is_asm else None))
        sc("B", lambda: self._sk_key("B"))
        sc("X", lambda: self._sk_key("X"))

        sc("N", lambda: self._refuse_edit() or self.dwg.set_tool("note") if self.is_dwg else self._normal_key())
        sc("S", self.open_s_menu)                    # Onshape's S menu, in a sketch too (Select is Esc there)
        # Onshape's visibility keys. Window shortcuts, so they work with the focus in a list as well as in the
        # 3D view; where a key does not apply (_vis_key) the widget that would have had it gets it instead.
        self._vis_shortcuts = {}
        for key, what in self.VIS_KEYS:
            s = sc(key, lambda k=key, n=what: self._vis_key(k, n))
            s.setAutoRepeat(False)
            self._vis_shortcuts[key] = s
        sc("Delete", self._delete_key)
        sc("Escape", self._escape)

    # ------------------------------------------------------------------ keys (Onshape's set)
    def _sk_key(self, seq: str) -> bool:
        """In a sketch, a key the sketch uses picks its tool (P point, M trim, Shift+F fillet …). True if it did."""
        if self.mode != "sketch" or not self.sketcher:
            return False
        from .sketcher import Sketcher
        mods = Qt.ShiftModifier if seq.startswith("Shift+") else Qt.NoModifier
        tool = Sketcher.key_tool(ord(seq[-1]), mods)
        if tool:
            self._sk_tool(tool)
        return True                                      # in a sketch, never the 3D meaning

    def _target_parts(self):
        """Parts a key acts on: the selected ones, else the one under the mouse."""
        vp = self.viewport
        ids = []
        for pk in vp.selection:
            if pk.kind in ("face", "edge", "part", "vertex") and pk.key[0] in self.doc.state.parts \
                    and pk.key[0] not in ids:
                ids.append(pk.key[0])
        if not ids and vp.hover is not None and vp.hover.kind in ("face", "edge", "part", "vertex") \
                and vp.hover.key[0] in self.doc.state.parts:
            ids = [vp.hover.key[0]]
        return ids

    def hide_selected_parts(self):
        """Y: hide the selected parts (or the one under the mouse)."""
        if self.is_dwg or self.is_asm or self.mode == "sketch":
            return
        ids = self._target_parts()
        if ids:
            self.viewport.clear_selection()
            self.doc.set_parts_hidden(ids, True)

    def isolate_selected_parts(self):
        """Shift+I: show only the selected parts (or the one under the mouse); Shift+Y shows the rest again."""
        if self.is_dwg or self.is_asm or self.mode == "sketch":
            return
        ids = self._target_parts()
        if ids:
            self._isolate(ids)

    def _construction_ids(self, kinds=("sketch", "plane")):
        if self.is_dwg or self.is_asm or self.doc is None:
            return []
        return [f["id"] for f in self.doc.features if f.get("type") in kinds]

    def toggle_sketches(self):
        """Shift+H: hide every sketch, or show them all again if they're all hidden."""
        fids = self._construction_ids(("sketch",))
        if fids:
            shown = any(f not in self.doc.hidden_features for f in fids)
            self.doc.set_features_hidden(fids, shown)

    def toggle_construction_geometry(self):
        """Shift+P: hide all construction geometry — the default planes, your planes and sketches — or show it all
        again if it's all hidden."""
        if self.is_dwg or self.is_asm:
            return
        fids = list(STD_PLANES) + self._construction_ids()
        shown = any(f not in self.doc.hidden_features for f in fids)
        self.doc.set_features_hidden(fids, shown)

    def rename_selected(self):
        """Shift+N: rename the feature selected in the list, else the selected part."""
        if self.is_dwg or self.is_asm or self.mode != "idle":
            return
        fids = self.left.features.selected_feature_ids()
        if len(fids) == 1:
            self._rename_feature(fids[0])
            return
        ids = self._target_parts()
        if len(ids) == 1:
            self._rename_part(ids[0])

    # ------------------------------------------------------------------ Select other…, selection tools
    def _pick_label(self, pk) -> str:
        """A readable name for anything that can be picked, for Select other…"""
        st = self.doc.state if hasattr(self.doc, "state") else None
        vp = self.viewport

        def part_name(pid):
            p = st.parts.get(pid) if st else None
            return p.name if p else str(pid)
        try:
            if pk.kind in ("face", "edge", "vertex"):
                shape = vp.part_shapes.get(pk.key[0])
                where = part_name(pk.key[0])
                if pk.kind == "face":
                    face = K.faces(shape)[pk.key[1]]
                    info = K.face_info(face)
                    kind = {0: "flat", 1: f"cylinder Ø{U.num(2 * info.get('r', 0))}", 2: "cone", 3: "sphere",
                            4: "torus"}.get(info.get("type"), "curved")
                    n = K.outward_normal(face)
                    if n is not None:                    # which way a flat face looks, to tell them apart
                        n = np.asarray(n, float)
                        i = int(np.argmax(np.abs(n)))
                        kind += (f", facing {'-' if n[i] < 0 else '+'}{'XYZ'[i]}" if abs(n[i]) > 0.999
                                 else f", facing ({n[0]:.2f}, {n[1]:.2f}, {n[2]:.2f})")
                    return f"Face — {kind} — {where}"
                if pk.kind == "edge":
                    info = K.edge_info(K.edges(shape)[pk.key[1]])
                    kind = {0: f"line {U.length(info['len'])}", 1: f"circle Ø{U.num(2 * info.get('r', 0))}"}.get(
                        info.get("type"), "curve")
                    return f"Edge — {kind} — {where}"
                return f"Vertex — {where}"
            if pk.kind == "part":
                return f"Part — {part_name(pk.key[0])}"
            if pk.kind == "plane":
                if pk.key[0] == "std":
                    return f"Plane — {pk.key[1]}"
                f = self.doc.feature(pk.key[1])
                return f"Plane — {f['name'] if f else pk.key[1]}"
            if pk.kind in ("region", "sketch_line", "sketch_point"):
                f = self.doc.feature(pk.key[0])
                what = {"region": "area", "sketch_line": "curve", "sketch_point": "point"}[pk.kind]
                return f"{f['name'] if f else 'Sketch'} — {what}"
        except Exception:
            pass
        return pk.label()

    def _select_other_menu(self, x, y, parent=None):
        """The menu of everything under (x, y); hovering an entry highlights it, choosing it adds it to the
        selection — or, with a feature open, does what a click on it would: into (or, if it's there, out of) the
        box being picked for (#112). None if there is nothing (or only one thing) there."""
        vp = self.viewport
        dlg = self.dialog if self.mode == "dialog" and self.dialog is not None else None
        kinds = set(vp.select_filter) if dlg is not None and vp.select_filter else None
        items = vp.pick_all(x, y, kinds)                 # (with kinds given, the boxes' own highlights are left out)
        if not items:
            return None
        m = QMenu(parent or self)
        m.setTitle(tr("Select other…"))
        acts = {}
        box = getattr(dlg, "active_field", None) if dlg is not None else None
        for pk in items:
            label = self._pick_label(pk)
            if box is not None:
                item = pick_to_item(vp, pk, box.want)
                if item is not None and box.has(item):
                    label = "✓ " + label                 # already in the box (choosing it takes it out, as a click)
            a = m.addAction(label)
            acts[id(a)] = pk

        def hovered(a):
            pk = acts.get(id(a))
            if pk is not None and pk != vp.hover:
                vp.hover = pk
                vp.hover_xray = True
                vp.hoverChanged.emit(pk)
                vp.update()

        def chosen(a):
            pk = acts.get(id(a))
            if pk is None:
                return
            if dlg is not None:
                if self.dialog is dlg and vp.pick_handler is not None:
                    vp.last_click = (float(x), float(y))
                    vp.pick_handler(pk)
                return
            if pk not in vp.selection:
                vp.set_selection(list(vp.selection) + [pk])
        m.hovered.connect(hovered)
        m.triggered.connect(chosen)
        m.aboutToHide.connect(vp.set_hover_none)
        return m

    def select_other_at_cursor(self):
        """` (back quote), as Onshape: list everything selectable under the mouse. The key goes to the 3D view, so
        the fork's Select other popup opens (Part Studio, Assembly, an open feature) and inside a sketch the
        sketcher has it (card 11). The window shortcut is off while the key is delivered, so it isn't taken again."""
        if self.is_dwg:
            return
        s = getattr(self, "_backtick_shortcut", None)
        if s is not None:
            s.setEnabled(False)
        try:
            for kind in (QEvent.KeyPress, QEvent.KeyRelease):
                QApplication.sendEvent(self.viewport, QKeyEvent(kind, Qt.Key_QuoteLeft, Qt.NoModifier, "`"))
        finally:
            if s is not None:
                s.setEnabled(True)

    def _add_selection_tools(self, m, pk):
        """Right-click selection tools on a face or edge, as in Onshape: tangent-connected, loops, same size."""
        from .. import selection_tools as ST
        shape = self.viewport.part_shapes.get(pk.key[0])
        if shape is None:
            return
        pid, i = pk.key

        def add(kind, ids):
            vp = self.viewport
            sel = list(vp.selection)
            for k in ids:
                q = Pick(kind, (pid, int(k)))
                if q not in sel:
                    sel.append(q)
            vp.set_selection(sel)
        if pk.kind == "face":
            m.addAction(tr("Select tangent-connected faces"), lambda: add("face", ST.tangent_faces(shape, i)))
            m.addAction(tr("Select adjacent faces"), lambda: add("face", ST.connected_faces(shape, i)))
            m.addAction(tr("Select faces of the same size"), lambda: add("face", ST.same_faces(shape, i)))
            m.addAction(tr("Select edges of this face"), lambda: add("edge", ST.face_edges(shape, i)))
        elif pk.kind == "edge":
            m.addAction(tr("Select tangent-connected edges"), lambda: add("edge", ST.tangent_edges(shape, i)))
            m.addAction(tr("Select loop"), lambda: add("edge", ST.edge_loop(shape, i)))
            m.addAction(tr("Select edges of the same size"), lambda: add("edge", ST.same_edges(shape, i)))

    # ================================================================== doc → view
    def _dependency_view(self):
        """links.dependency_view of the current tab, or None (a loose file, no Document)."""
        tab = self._folder_tab(self.doc) if self.doc is not None else None
        if tab is None:
            return None
        try:
            return links.dependency_view(self.folder, tab.id)
        except K.KernelError:
            return None

    def _dependency_marks(self):
        """{feature id: state label} for the Derived, Variable Studio reference and Context rows of this studio."""
        view = self._dependency_view()
        return {e["feature"]: e["label"] for e in view["uses"] if e.get("feature")} if view else {}

    def _open_dependency_tab(self, tab_id):
        tab = self.folder.tab(tab_id) if self.folder is not None else None
        i = self._tab_index(tab.doc) if tab is not None and tab.doc is not None else -1
        if i >= 0:
            self.tabs.setCurrentIndex(i)

    def _on_doc_changed(self):
        self._refresh_context_bar()
        self.dependencies.populate(self._dependency_view())
        if self.var_tabs.is_variables(self.doc):
            self.var_tabs.on_changed(self.doc)
            return
        if self.is_dwg:
            self.dwg.on_changed()
            name = self.doc.name
            self.doc_label.setText(name + ("  •" if self.doc.dirty else ""))
            self.setWindowTitle(f"{name} — {APP_NAME}")
            self._refresh_tab_title(self.doc)
            return
        if self.is_asm:
            self.asm.on_changed()
            self.btn_aundo.setEnabled(self.doc.can_undo())
            self.btn_aredo.setEnabled(self.doc.can_redo())
            name = self.doc.name
            self.doc_label.setText(name + ("  •" if self.doc.dirty else ""))
            self.setWindowTitle(f"{name} — {APP_NAME}")
            self._refresh_tab_title(self.doc)
            return
        self._populate_lists()
        shown = getattr(self, "_interference_state", None)
        if shown is not None and shown is not self.doc.state:
            # the model changed since Check interference: its red overlaps no longer describe it
            self._interference_state = None
            self.viewport.ghosts = []
        if self.mode == "idle":
            self._show_state(self.doc.state)
        elif self.mode == "dialog" and hasattr(self.dialog, "schedule_preview"):
            # e.g. a sketch or part shown/hidden from the lists while a feature dialog is open: redraw the preview
            # so a hidden part leaves the view (and stops catching clicks meant for what is behind it)
            self.dialog.schedule_preview()
        elif self.mode == "sketch" and self.sk_ctx and self.sketcher:
            self._sketch_changed(True)
        elif self.mode == "simulation" and self.sim_panel is not None:
            self.sim_panel.model_changed()
            self._show_state(self.doc.state)
        self._update_feature_hl()
        self.btn_undo.setEnabled(self.doc.can_undo())
        self.btn_redo.setEnabled(self.doc.can_redo())
        name = self.doc.name
        self.doc_label.setText(name + ("  •" if self.doc.dirty else ""))
        self.setWindowTitle(f"{name} — {APP_NAME}")
        self._refresh_tab_title(self.doc)
        n_surf = sum(1 for p in self.doc.state.parts.values() if self.left.parts.is_surface_part(p))
        n = len(self.doc.state.parts) - n_surf
        self.left.parts_header.setText(tr("Parts ({n})").format(n=n)
                                       + (tr(" · Surfaces ({n})").format(n=n_surf) if n_surf else ""))
        self.left.set_parts_eye(len(self.doc.state.parts), len(self.doc.state.parts) > 0
                                and set(self.doc.state.parts) <= set(self.doc.hidden_parts))
        self._refresh_config_box()
        self.left.feat_header.setText(tr("Features ({n})").format(n=len(self.doc.features)))
        errs = len(self.doc.errors)
        if errs:
            self.status.showMessage(f"{errs} feature(s) failed to regenerate — hover them in the feature list for details")

    def _populate_lists(self):
        if self.is_dwg:
            self.dwg.on_changed()
            return
        if self.is_asm:
            self.asm.panel.populate(self.doc)
            return
        editing = None
        if self.mode == "dialog" and self.dialog and not self.dialog.is_new:
            editing = self.dialog.feature["id"]
        if self.mode == "sketch" and self.sk_ctx and not self.sk_ctx["is_new"]:
            editing = self.sk_ctx["feature"]["id"]
        # a feature or sketch being made shows in the list where it will go, and the parts it makes in Parts (#98)
        pending = None
        if self.mode == "dialog" and self.dialog and self.dialog.is_new:
            pending = (self.dialog.feature, self.dialog.index)
        if self.mode == "sketch" and self.sk_ctx and self.sk_ctx["is_new"]:
            pending = (self.sk_ctx["feature"], self.sk_ctx["index"])
        self.left.features.populate(self.doc, editing, marks=self._dependency_marks(), pending=pending)
        state, made = getattr(self, "_preview_parts", None) or (None, ())
        self.left.parts.populate(self.doc, state, made)
        parts = (state or self.doc.state).parts
        n_surf = sum(1 for p in parts.values() if self.left.parts.is_surface_part(p))
        self.left.parts_header.setText(tr("Parts ({n})").format(n=len(parts) - n_surf)
                                       + (tr(" · Surfaces ({n})").format(n=n_surf) if n_surf else ""))
        # (no _sync_planes_action: P is view state in the app settings here, not per-plane flags in the document)
        self.defined_vars.populate(self.doc, self._studio_variables)
        self.defined_vars_header.setVisible(self.defined_vars.rowCount() > 0)
        self.defined_vars.setVisible(self.defined_vars.rowCount() > 0)

    def _studio_variables(self, src):
        """{name: value} of the Variable Studio tab a reference's source names (live, as the table shows it)."""
        tab = self.folder.tab(src.get("tab")) if self.folder is not None and src.get("tab") else None
        return None if tab is None or tab.doc is None or not hasattr(tab.doc, "values") else dict(tab.doc.values()[0])

    def _connector_triads(self, state):
        """The Part Studio's mate connectors as the triads the Assembly draws (viewport.triads); a connector
        whose feature row is selected or hovered in the feature list is drawn larger and thicker."""
        picked = set(self.left.features.selected_feature_ids())
        if self._hl_hover:
            picked.add(self._hl_hover)
        # switched off (K): only the ones picked in the list or used by the open feature dialog still show
        keep = None if self.show_connectors else picked | self._dialog_feature_ids()
        out = []
        for fid, c in getattr(state, "connectors", {}).items():
            if fid in self.doc.hidden_features or c["part"] in self.doc.hidden_parts:
                continue
            if keep is not None and fid not in keep:
                continue
            fr = c["frame"]
            z, x = np.asarray(fr["z"], float), np.asarray(fr["x"], float)
            tri = {"o": np.asarray(fr["o"], float), "x": x, "y": np.cross(z, x), "z": z, "id": fid}
            if fid in picked:
                tri.update(size_px=56, width=5.0)
            out.append(tri)
        return out

    def _dialog_feature_ids(self):
        """The open feature dialog's own feature id and every id its parameters name."""
        feat = getattr(self.dialog, "feature", None) if self.mode == "dialog" else None
        if not isinstance(feat, dict):
            return set()
        out, todo = {feat.get("id")}, [feat.get("params")]
        while todo:
            v = todo.pop()
            if isinstance(v, str):
                out.add(v)
            elif isinstance(v, dict):
                todo.extend(v.values())
            elif isinstance(v, (list, tuple)):
                todo.extend(v)
        return out

    def _planes_for(self, state):
        half = self.viewport.plane_half()
        self.viewport.hide_origin = "Origin" in self.doc.hidden_features
        planes = []
        if not self.act_planes.isChecked():         # View > Show planes (P): the default planes and your own
            return planes
        for name in STD_PLANES:
            if name not in self.doc.hidden_features:
                planes.append((("std", name), K.std_plane(name), name,
                               self.doc.plane_rect(("std", name), half)))
        for fid, pl in state.planes.items():
            if fid not in self.doc.hidden_features:
                f = self.doc.feature(fid)
                planes.append((("plane", fid), pl, f["name"] if f else "",
                               self.doc.plane_rect(("plane", fid), half * 0.6)))
        return planes

    def _canvases_for(self, state):
        """The Canvas images the 3D view draws (I12.3): each Canvas feature's placed image with its decoded picture,
        none for a hidden one (the eye in the feature list). The picture is decoded once per blob."""
        out = []
        for fid, c in getattr(state, "canvases", {}).items():
            if fid in self.doc.hidden_features:
                continue
            key, img = c.get("blob"), None
            if not key:                         # a new Canvas dialog still holds its picture inline (I12.4: to calibrate on)
                key, img = self._dialog_canvas_image(fid)
            else:
                img = self._canvas_image(key)
            out.append(dict(c, id=fid, blob=key, image=img))
        return out

    def _dialog_canvas_image(self, fid):
        """(blob key, QImage) of the picture a new Canvas dialog for feature `fid` holds as base64 `data`, else
        ("", None). The key is the picture's SHA-256, as the blob it becomes on accept."""
        import base64
        import binascii
        import hashlib
        d = self.dialog
        data = d.feature["params"].get("data") if d is not None and d.ftype == "canvas" and d.feature["id"] == fid \
            else None
        if not isinstance(data, str):
            return "", None
        try:
            raw = base64.b64decode(data, validate=True)
        except (binascii.Error, ValueError):
            return "", None
        key = hashlib.sha256(raw).hexdigest()
        cache = self.__dict__.setdefault("_canvas_images", {})
        if key not in cache:
            from .canvas_image import decode
            cache[key] = decode(raw)                # upright by its Exif orientation (FS-78)
        return key, cache[key]

    def _canvas_image(self, key):
        """The QImage of the blob `key` of this tab (None when it is missing or no image); kept per window."""
        if not key:
            return None
        cache = self.__dict__.setdefault("_canvas_images", {})
        if key not in cache:
            from .canvas_image import decode
            try:
                img = decode(self.doc._blob_get(key))  # upright by its Exif orientation (FS-78)
            except (blobstore.BlobError, ValueError, TypeError, AttributeError):
                img = None
            cache[key] = img
            while len(cache) > 16:                  # the oldest picture goes
                cache.pop(next(iter(cache)))
        return cache[key]

    def _axes_for(self, state):
        axes = []
        if not self.show_axes:
            return axes
        for fid, ax in getattr(state, "axes", {}).items():
            if fid not in self.doc.hidden_features:
                f = self.doc.feature(fid)
                axes.append((("axis", fid), np.asarray(ax["o"], float), np.asarray(ax["d"], float), ax.get("span"),
                             f["name"] if f else ""))
        return axes

    def _context_body_hidden(self, p, also_show=()):
        """True for a Context body whose whole Context is hidden (its feature id is in hidden_features), unless
        a feature dialog holds a reference to it (`also_show` lists part ids too). View only: the rebuild is
        untouched, so references to it still resolve."""
        return bool(p.reference) and p.id.split("/")[0] in self.doc.hidden_features and p.id not in also_show

    def _plane_resized(self, key, rect):
        """A plane's corner handle was dragged: keep its new size in the document (undoable, saved)."""
        if self.doc is not None and hasattr(self.doc, "set_plane_rect"):
            self.doc.set_plane_rect(key, rect)

    def _show_state(self, state, active_sketch=None, also_show=(), before=None):
        """Show a state. before: the parts as they were before an open feature (its dialog's base_state). Those are
        what the view shows solid and what clicks land on, as in Onshape; the parts the feature makes or changes
        (viewport.see_through) are drawn over them, see-through (#109)."""
        if self.is_dwg:
            return
        self.viewport.transparent_ids = set(self._transparent.get(self.doc, ())) | set(self.tool_transparent)
        if self.is_asm:
            self.asm.show_scene()
            return
        self._shown = (self.doc, state, active_sketch, also_show, before)      # (_reshow draws it again)
        hidden = set(self.doc.hidden_parts)
        if self.mode == "simulation" and self.sim_panel is not None:
            hidden |= self.sim_panel.hidden_parts()          # its results are drawn in its place
        solid = before if before is not None else state
        parts = [(p.id, self._flat_or_folded(solid, p), p.color,
                  None if self._flat_on(solid, p) else p.face_colors, None, None, p.reference)
                 for p in solid.parts.values() if p.id not in hidden
                 and (self.view_only_ids is None or p.id in self.view_only_ids)
                 and not self._context_body_hidden(p, also_show)]
        sketches = []
        for fid, sr in state.sketches.items():
            if fid in self.doc.hidden_features and fid != active_sketch and fid not in also_show:
                continue
            sketches.append((fid, sr))
        self.viewport.set_scene(parts, self._planes_for(state), sketches, self._axes_for(state))
        self.viewport.set_canvases(self._canvases_for(state))
        made = self.viewport.see_through if before is not None else ()
        self.viewport.set_preview([(p.id, self._flat_or_folded(state, p), p.color)
                                   for p in state.parts.values() if p.id in made and p.id not in hidden])
        # mate connectors (the fork's model, card 8): triads, larger for the one picked in the feature list
        self.viewport.triads = self._connector_triads(state)

    # ================================================================== feature dialogs
    REMEMBERED = ("fillet", "chamfer")             # #164: new ones start with the last one's sizes

    def _remembered(self, ftype) -> dict:
        import json
        try:
            got = json.loads(str(self.settings.value("last/" + ftype, "") or "{}"))
        except (TypeError, ValueError):
            return {}
        return got if isinstance(got, dict) else {}

    def start_feature(self, ftype, edit_fid=None, preselect=None, params=None, settings=None):
        if self._refuse_edit():
            return
        if self.is_asm or self.is_dwg:
            return
        if self.mode == "simulation":
            self.close_simulation()            # editing the model: the setup is kept, Run again afterwards
        door = ftype if ftype in F.FRONT_DOORS else None        # a front door (I7.9): its type plus a marker
        if door:
            ftype = F.FRONT_DOORS[door][0]
        if ftype == "derived" and edit_fid:
            old = (self.doc.feature(edit_fid) or {}).get("params") or {}
            if "uid" in old and "source" not in old:     # a Derived saved by upstream (file-linked): its own dialog
                self._derived_dialog(edit_fid)
                return
        if self.mode != "idle":
            if self.mode == "dialog" and self.dialog and self.dialog.is_new \
                    and F.door_kind(self.dialog.feature) != (door or ftype) and edit_fid is None:
                self.cancel_dialog()
            else:
                return
        if edit_fid:
            feat = copy.deepcopy(self.doc.feature(edit_fid))
            index = self.doc.feature_index(edit_fid)
            is_new = False
            pre = []
        else:
            feat = self.doc.make_feature(ftype)
            if door:
                feat["params"].update(creation="surface", front=door)
                taken = {g["name"] for g in self.doc.features}
                n = next(i for i in range(1, len(taken) + 2) if f"{F.FRONT_DOORS[door][1]} {i}" not in taken)
                feat["name"] = f"{F.FRONT_DOORS[door][1]} {n}"
            if params:                                   # e.g. a Canvas's image (insert_canvas)
                feat["params"].update(params)
            if settings is None and ftype in self.REMEMBERED:
                settings = self._remembered(ftype)
            for k, v in (settings or {}).items():
                if k in feat["params"]:                      # (only settings this feature type has)
                    feat["params"][k] = copy.deepcopy(v)
            index = self.doc.insert_index()
            is_new = True
            pre = list(preselect) if preselect else list(self.viewport.selection)
        self.mode = "dialog"
        self.viewport.feature_hl = self.viewport.feature_sel = None
        self._dialog_sketches = set()        # (the fork's name; upstream's viewport.xray_sketches now keeps them)
        self.dialog = FeatureDialog(self, feat, is_new, index, pre)
        self._adapt_tree(self.dialog)
        self.dialog.accepted.connect(self.commit_dialog)
        self.dialog.rejected.connect(self.cancel_dialog)
        self.viewport.pick_handler = self.dialog.handle_pick
        self.measure.hide()
        self._populate_lists()

    def start_variable_fillet(self):
        """The Fillet dialog with Type set to Variable radius."""
        self.start_feature("fillet")
        d = self.dialog
        if self.mode == "dialog" and d is not None and d.ftype == "fillet":
            cb = d.widgets["fillet_type"]
            cb.setCurrentIndex(cb.findData("variable"))

    def show_preview(self, feature, index, overlays):
        st, err = self.doc.preview(feature, index)
        self.preview_state = st          # the feature dialog reads its drag arrow and cut ghost from it (#57)
        self.preview_turned = feature.get("id") in getattr(st, "turned", ())     # a cut that went the other way (#143)
        self.preview_warning = None if err else getattr(st, "warnings", {}).get(feature.get("id"))     # (#111)
        # what the feature makes or changes is drawn see-through while it's open, over the parts as they were before
        # it, which are what a click lands on (#109): a fillet's own round, or a copy a pattern has just made, can't
        # be picked into that feature
        base = getattr(self.dialog, "base_state", None)
        if base is not None:
            self.viewport.see_through = {pid for pid, pt in st.parts.items()
                                         if pid not in base.parts or not pt.shape.IsSame(base.parts[pid].shape)}
            # the parts before it that it changes or removes: the Preview slider fades them out towards After (#94)
            self.viewport.replaced = {pid for pid in base.parts
                                      if pid not in st.parts or pid in self.viewport.see_through}
        # the parts a Frame's path lies on are see-through, so members that sit inside them show
        self.viewport.glass = FR.path_parts(feature["params"]) if feature["type"] == "frame" else set()
        if self.dialog is not None and getattr(self.dialog, "is_new", False):
            # Parts lists what the new feature would make, as the view shows it (#98)
            made = {pid for pid in st.parts if base is None or pid not in base.parts}
            self._preview_parts = (st, made)
            self.left.parts.populate(self.doc, st, made)
            self.left.parts_header.setText(tr("Parts ({n})").format(n=len(st.parts)))
            self.left.features.set_pending_name(feature.get("name"))
        # sketches a feature uses stay visible while it is open (one whose picks have all been taken out too, so
        # they can be picked again), and are seen and clicked through the parts in front of them: a cut's circle on
        # a plane inside the block it cuts can be unpicked and picked again
        p = feature["params"]
        show = self.viewport.xray_sketches | sketches_used(p, st.sketches)
        if feature["type"] == "frame":                     # (a whole sketch as a Frame's path)
            show |= {r for k, r in p.get("path") or [] if k == "sketch" and r in st.sketches}
        self.viewport.xray_sketches = show
        self.sync_xray()
        also = set(show)
        if feature["type"] in ("mate_connector", "axis"):      # every sketch below it, so its geometry can be picked (I1.6)
            also |= set(st.sketches)
        also |= self._referenced_part_ids(p)        # a hidden Context body a field refers to keeps its highlight
        self._dialog_sketches = show
        self._show_state(st, also_show=also, before=base)
        self.viewport.overlays = overlays
        self.viewport.update()
        return err

    @staticmethod
    def _referenced_part_ids(params):
        """Every part id a feature's references name (the "part" of each reference dict, at any depth)."""
        out, todo = set(), [params]
        while todo:
            v = todo.pop()
            if isinstance(v, dict):
                if isinstance(v.get("part"), str):
                    out.add(v["part"])
                todo.extend(v.values())
            elif isinstance(v, (list, tuple)):
                todo.extend(v)
        return out

    def commit_dialog(self):
        d = self.dialog
        if d is None:
            return
        f = d.feature
        self._close_dialog()
        if d.is_new:
            # like Onshape, sketches consumed by a new feature are hidden to keep the view clean
            used = {r["sketch"] for r in f["params"].get("regions", [])}
            if f["type"] == "hole" and f["params"].get("sketch"):
                used.add(f["params"]["sketch"])
            if f["type"] == "hole":
                used |= {r["sketch"] for r in f["params"].get("points") or [] if r.get("sketch")}
            for item in f["params"].get("profiles", []) if f["type"] == "loft" else []:
                if item.get("kind") == "region":
                    used.add(item["ref"]["sketch"])
            for r in f["params"].get("path", []) if f["type"] == "sweep" else []:
                if r.get("kind") == "sketch_chain":
                    used.add(r["sketch"])
            self.doc.hidden_features |= used
            self.doc.add_feature(f, d.index)
            if f["type"] in self.REMEMBERED and not self.doc.errors.get(f["id"]):
                import json
                from .dialogs import settings_only
                self.settings.setValue("last/" + f["type"], json.dumps(settings_only(f["params"])))
        else:
            self.doc.replace_feature(f)
        err = self.doc.errors.get(f["id"])
        self.status.showMessage(f"{f['name']}: {err}" if err else f"{f['name']} created" if d.is_new
                                else f"{f['name']} updated", 6000)
        if f["type"] == "cut_list" and d.is_new and not err:
            self.show_cut_list(f["id"])                  # a new cut list: its table opens

    def cancel_dialog(self):
        self._close_dialog()
        self._show_state(self.doc.state)

    def sync_xray(self):
        """Which of the open feature's sketches can be clicked through the parts in front of them: those the box
        being picked for has had picks in while it's open (#113). So with the profiles box active, the cut's circle
        inside the block is unpicked and picked again; with another box active (Direction, say), a click there
        takes the block's face as usual."""
        vp = self.viewport
        d = self.dialog
        f = getattr(d, "active_field", None)
        if f is None or not vp.xray_sketches:
            vp.xray_pick, vp.overlay_box = set(), getattr(f, "key", None)
            return
        seen = d.__dict__.setdefault("_xray_seen", {})
        box = seen.setdefault(f.key, set())
        box |= sketches_used(list(f.items), vp.xray_sketches)
        vp.xray_pick, vp.overlay_box = set(box), f.key

    def _close_dialog(self):
        if self.dialog:
            stop = getattr(self.dialog, "_stop_shift_filter", None)
            if stop is not None:
                stop()                                   # (its app-wide listeners go now, not when Qt deletes it)
            timer = getattr(self.dialog, "_timer", None)
            if timer is not None:
                timer.stop()     # a preview it had queued mustn't run once it's closed: it would draw over the view
            self.dialog.hide()
            self.dialog.deleteLater()
        self.dialog = None
        self.mode = "idle"
        self._preview_parts = None
        vp = self.viewport
        vp.end_calibrating()
        vp.pick_handler = None
        vp.select_filter = None
        vp.snap_provider = None
        vp.clear_snaps()
        vp.overlays = []
        vp.overlay_item_colors = {}
        vp.overlay_focus = []
        vp.xray_sketches = set()
        vp.xray_pick = set()
        vp.overlay_box = None
        vp.outlines = []
        vp.manipulators = []
        vp.see_through = set()
        vp.replaced = set()
        vp.preview_mix = vp.DEFAULT_PREVIEW_MIX
        vp.glass = set()
        vp.set_preview([])
        vp._manip_drag = None
        if getattr(self, "_cut_ghosts", None) is not None and vp.ghosts is self._cut_ghosts:
            vp.ghosts = []           # the dialog's removed-material ghost; another panel's ghosts are left alone
        self._cut_ghosts = None
        self.preview_state = None
        vp.clear_selection()
        self._populate_lists()

    def _after_plugin(self, rebuild=False):
        """After a plugin command / script ran, or plugins were reloaded: show what changed."""
        doc = self.doc
        if doc is None:
            return
        if rebuild and hasattr(doc, "features"):
            doc._cache.clear()
            doc.rebuild()
        if hasattr(doc, "notify"):
            doc.notify()
        self._populate_lists()

    def edit_feature(self, fid):
        if self._refuse_edit():
            return
        f = self.doc.feature(fid)
        if f is not None and self.mode == "simulation":
            self.close_simulation()            # editing the model: the setup is kept, Run again afterwards
        if f is not None and self.mode in ("dialog", "sketch") and not self._accept_for(fid):
            return
        if f is None or self.mode != "idle":
            return
        from .. import plugins as _plugins
        if _plugins.is_plugin_type(f["type"]) and f["type"] not in _plugins.FEATURES:
            QMessageBox.information(self, APP_NAME, f"“{f['name']}” was made with the "
                                    f"“{_plugins.plugin_of(f)}” plugin, which isn't installed. It keeps the shape "
                                    "saved in the file; install the plugin (Document ▸ Plugins) to change it.")
            return
        if f["type"] == "sketch":
            self.start_sketch(fid)
        elif f["type"] == "import":
            QMessageBox.information(self, APP_NAME, "Imported geometry has no editable parameters.")
        else:
            self.start_feature(f["type"], fid)

    def _accept_for(self, fid):
        """#107, as Onshape: another feature double-clicked in the list while a sketch or feature is being edited —
        accept that edit (as its ✓ does) so the other one can be opened. False, and nothing done, when it's the one
        being edited, when the open dialog's box takes that feature (a feature pattern's features, an Extrude's
        sketch, a plane), or when the edit can't be accepted (it says why, as ✓ would)."""
        if self.mode == "sketch":
            ctx = self.sk_ctx or {}
            if (ctx.get("feature") or {}).get("id") == fid:
                return False
            self.finish_sketch()
        else:
            d = self.dialog
            if d is None or not hasattr(d, "accept") or (getattr(d, "feature", None) or {}).get("id") == fid:
                return False
            if self._dialog_takes(fid):
                return False
            d.accept()
        return self.mode == "idle"

    def _dialog_takes(self, fid):
        """Would the open dialog's active box take this feature when it's clicked in the list?"""
        fld = getattr(self.dialog, "active_field", None)
        f = self.doc.feature(fid)
        if fld is None or f is None:
            return False
        want = fld.want
        return "feature" in want or ("region" in want and f["type"] == "sketch") or             (bool({"plane", "face"} & set(want)) and f["type"] == "plane")

    # ================================================================== sketch mode
    def start_sketch(self, edit_fid=None):
        if self.mode == "simulation" and not self.is_asm and not self.is_dwg:
            self.close_simulation()            # (as start_feature)
        if self._refuse_edit():
            return
        if self.mode != "idle" or self.is_asm or self.is_dwg:
            return
        extra, base = [], None
        if edit_fid:
            feat = copy.deepcopy(self.doc.feature(edit_fid))
            index = self.doc.feature_index(edit_fid)
            is_new = False
            has_plane = True
        else:
            feat = self.doc.make_feature("sketch")
            index = self.doc.insert_index()
            is_new = True
            has_plane = False
            auto_plane = self._plane_for_selection(index)
            if auto_plane is not None:
                # e.g. three vertices are selected: make the plane they define and sketch on it
                pf, base = auto_plane
                extra = [pf]
                feat["params"]["plane"] = {"kind": "plane", "fid": pf["id"]}
                has_plane = True
            else:
                for pk in self.viewport.selection:
                    item = pick_to_item(self.viewport, pk, {"plane", "sketch_plane"}, getattr(self.doc, "state", None))
                    if item:
                        feat["params"]["plane"] = item[1]
                        has_plane = True
                        break
        self.mode = "sketch"
        self.viewport.feature_hl = self.viewport.feature_sel = None
        self.sk_ctx = {"feature": feat, "index": index, "is_new": is_new,
                       "extra": extra, "base": base if base is not None else self.doc.state_before(index)}
        self.viewport.clear_selection()
        self.measure.hide()
        self._show_state(self.sk_ctx["base"])
        self.dialog = SketchDialog(self, feat, has_plane)
        self._adapt_tree(self.dialog)
        self.dialog.accepted.connect(self.finish_sketch)
        self.dialog.rejected.connect(self.cancel_sketch)
        self.dialog.planePicked.connect(self._sketch_plane_picked)
        self.dialog.show_cons.toggled.connect(self._sketch_display_toggles)
        self.dialog.show_regions.toggled.connect(self._sketch_display_toggles)
        self.dialog.see_through.toggled.connect(self._sketch_see_through_toggled)
        self.viewport.sketch_see_through = self.dialog.see_through.isChecked()
        self.viewport.pick_handler = self.dialog.handle_pick
        if has_plane:
            self._enter_sketcher(animate=True)            # new or edited: face it (if that option is on)
        else:
            self.viewport.status_text = "Select a plane or planar face to sketch on"
            self.dialog.set_status("Select a plane or a planar face in the graphics area.")
        self._populate_lists()

    # selections that define a plane by themselves, so Sketch can make the plane for you
    AUTO_SKETCH_PLANES = {"three_point", "plane_point", "point_normal", "curve_point", "mid_plane", "tangent"}

    def highlight_element(self, name, kind="face", part=None, hover=False):
        """Show the face / edge / vertex called `name` as selected (or hovered): name -> 1-based index through
        the engine's element-name map -> the viewport pick, whose mesh triangles (faces) are then drawn.
        Returns the Pick, or None when no part has that name."""
        st = getattr(self.doc, "state", None)
        for pid in ([part] if part else list(getattr(st, "engine_names", None) or {})):
            i = element_index(st, pid, kind, name)
            if i is not None:
                pk = Pick(kind, (pid, i - 1))
                if hover:
                    self.viewport.hover = pk
                    self.viewport.update()
                else:
                    self.viewport.set_selection([pk])
                return pk
        return None

    def _plane_for_selection(self, index):
        """When what is selected defines a plane (three vertices, a face and a vertex, two faces …), a new plane
        feature for it and the model state with that plane, so a sketch can start on it. None otherwise —
        including for a single plane or face, which is simply sketched on."""
        vp = self.viewport
        want = {"plane", "face", "edge", "vertex"}
        items = [it for it in (pick_to_item(vp, pk, want, getattr(self.doc, "state", None)) for pk in vp.selection) if it]
        if len(items) < 2:
            return None
        roles = [F.plane_role(k, r) for k, r in items]
        typ = F.detect_plane_type(roles)
        if typ not in self.AUTO_SKETCH_PLANES or (typ == "tangent" and "point" not in roles):
            return None
        pf = self.doc.make_feature("plane")
        pf["params"].update(type="auto", refs=[{"k": k, "ref": r} for k, r in items])
        st, err = self.doc.preview(pf, index)
        if err or pf["id"] not in st.planes:
            return None
        return pf, st

    def _sketch_plane_picked(self, ref):
        self.sk_ctx["feature"]["params"]["plane"] = ref
        self._enter_sketcher(animate=True)

    def _enter_sketcher(self, animate=True):
        ctx = self.sk_ctx
        feat = ctx["feature"]
        try:
            plane = F.resolve_plane(ctx["base"], feat["params"]["plane"])
        except K.KernelError as e:
            self.dialog.set_status(f"Can't use that plane: {e}")
            return
        sk = Sketch.from_dict(feat["params"]["sketch"])
        # show the part edges this sketch uses where the part has them now, as a rebuild would. One whose edge
        # is gone is cut loose here (a fixed copy again), so the sketch can be opened and repaired.
        lost = []
        F.refresh_used_edges(ctx["base"], plane, sk, lost)
        for eid in lost:
            sk.entities[eid].pop("src", None)
        # upstream's projected edges (#123) keep their link on the fix constraints, not the entity: a sketch made
        # either way is moved by its own code
        from ..sketch_links import follow_links
        try:
            if follow_links(sk, ctx["base"], plane):      # projected edges where their part's edges are now (#123)
                sk.solve()
        except K.KernelError:
            pass
        self.sketcher = Sketcher(plane, sk, feat["id"], self._sketch_changed, self._sketch_tool_changed)
        self.sketcher.on_status = lambda m: self.status.showMessage(m, 20000)
        self.sketcher.variables = dict(ctx["base"].vars)
        self.sketcher.base_state = ctx["base"]
        self.sketcher.variable_kinds = dict(getattr(ctx["base"], "var_kinds", {}))
        self.sketcher.on_new_variable = self._sketch_new_variable
        base = ctx["base"]

        def source_name(pid, base=base):
            part = base.parts.get(pid)
            if part is None:
                return None
            made = self.doc.feature(pid.split("/")[0]) if "/" in pid else None     # (this fork's ids: "F2/1")
            return f"{part.name} ({made['name']})" if made else part.name

        def source_shape(ref, kind, base=base):
            if kind == "part":
                part = base.parts.get(ref.get("part"))
                return part.shape if part else None
            return F.resolve(base, ref, kind)[1]
        self.sketcher.source_name = source_name          # what a projected / intersected badge names (#123)
        self.sketcher.source_shape = source_shape
        self._sketch_display_toggles()
        vp = self.viewport
        vp.sketcher = self.sketcher
        vp.pick_handler = None
        vp.select_filter = None
        self.sketch_waiting_for_plane = False
        self.tool_stack.setCurrentIndex(1)
        self._sketch_tool_changed("select")
        if animate and self.orient_on_sketch:
            self._view_before_sketch = vp.cam.state()   # (turning the option off goes back to this)
            vp.normal_to(plane)
        self._sketch_changed(True)
        if lost:
            n = len(lost)
            self.status.showMessage(f"{n} used edge{'s are' if n > 1 else ' is'} no longer on the part: "
                                    f"{'they stay' if n > 1 else 'it stays'} where {'they were' if n > 1 else 'it was'}"
                                    f" and no longer follow{'' if n > 1 else 's'} the part", 10000)
        vp.setFocus()
        if ctx["is_new"]:
            self._sk_tool("line")

    def _sketch_display_toggles(self):
        if isinstance(self.dialog, SketchDialog):
            for key, cb in (("sketch_show_constraints", self.dialog.show_cons),
                            ("sketch_show_regions", self.dialog.show_regions)):
                self.settings.setValue(key, "true" if cb.isChecked() else "false")
        if self.sketcher and self.dialog:
            self.sketcher.show_constraints = self.dialog.show_cons.isChecked()
            self.sketcher.show_regions = self.dialog.show_regions.isChecked()
            self.viewport.update()

    def _sketch_see_through_toggled(self, on):
        self.settings.setValue("sketch_see_through", "true" if on else "false")
        self.viewport.sketch_see_through = bool(on)
        self.viewport.update()

    def _sketch_changed(self, final):
        ctx = self.sk_ctx
        if not ctx or not self.sketcher:
            return
        ctx["feature"]["params"]["sketch"] = self.sketcher.sk.to_dict()
        if final:
            self._live_regions_job = None
            st, err = self.doc.preview(ctx["feature"], ctx["index"], ctx.get("extra", ()))
            self._show_state(st, active_sketch=ctx["feature"]["id"])
        else:
            self._live_regions(LIVE_REGIONS_BUDGET)
        st = self.sketcher.sk.status
        if not st.get("ok", True):
            msg, ok = "Conflicting constraints (shown in red)", False
        elif not self.sketcher.sk.entities:
            msg, ok = "", False
        elif st.get("dof", 0) == 0:
            msg, ok = "Sketch is fully defined", True
        else:
            msg, ok = f"Under-defined — {st.get('dof', 0)} degree(s) of freedom (blue geometry can move)", False
        if self.dialog and isinstance(self.dialog, SketchDialog):
            self.dialog.set_status(msg, ok)
        self.viewport.status_text = self.sketcher.hint()
        self.viewport.update()

    def _live_regions(self, budget=None):
        """While dragging in a sketch, its filled regions follow the geometry (#99) — just this sketch's: the model
        itself updates when the mouse is let go. budget: about how long to spend on it now (seconds; None: all it
        takes). A big sketch's areas take several goes, so that none of them holds the drag up; the timer does what's
        left when the mouse stops."""
        import time
        now = time.monotonic()
        if self.sketcher is None or now < getattr(self, "_live_regions_next", 0.0):
            return
        fid = self.sketcher.fid
        shown = next((ms for f_, _sr, ms in self.viewport.sketches if f_ == fid), None)
        job = getattr(self, "_live_regions_job", None)
        try:
            if job is None or job["for"] is not self.sketcher or budget is None:
                curves = self.sketcher.sk.curves()
                last = getattr(self, "_live_regions_last", None)
                if last is not None and last[0] is shown and last[1] == repr(curves):
                    self._live_regions_job = None
                    return                             # (only a dimension's label moved)
                job = self._live_regions_job = {"for": self.sketcher, "curves": repr(curves), "meshes": [],
                                                "left": K.sketch_regions(self.sketcher.plane, curves)[::-1]}
            while job["left"] and (budget is None or time.monotonic() - now < budget):
                job["meshes"].append(self.viewport.region_mesh(job["left"].pop()))
        except Exception:
            self._live_regions_job = None
            return
        if not job["left"]:
            self._live_regions_job = None
            meshes = job["meshes"]
            self.viewport.sketches = [(f_, sr, meshes if f_ == fid else ms) for f_, sr, ms in self.viewport.sketches]
            self._live_regions_last = (meshes, job["curves"])
            self.viewport.update()
        if budget is not None:
            self._live_regions_next = now + 3 * (time.monotonic() - now)
            t = getattr(self, "_live_regions_timer", None)
            if t is None:
                t = self._live_regions_timer = QTimer(self)
                t.setSingleShot(True)
                t.timeout.connect(self._live_regions_rest)
            t.start(60)

    def _live_regions_rest(self):
        """The mouse has stopped part way through a drag: bring the areas up to date with where it is."""
        if self.sketcher is not None and self.sketcher._drag is not None:
            self._live_regions(LIVE_REGIONS_BUDGET)

    def _sketch_tool_changed(self, tool):
        on = {}
        for name, b in self._sketch_buttons.items():
            if name == "construction":
                b.setChecked(bool(self.sketcher and self.sketcher.construction))
                continue
            on.setdefault(id(b), [b, False])
            if name == tool:
                on[id(b)][1] = True
                tips = b.property("tips")
                if tips:                                   # a shared button: show the variant now in use
                    b.setProperty("current", name)
                    b.setProperty("icon_name", name)
                    b.setIcon(icon(name))
                    b.setToolTip(tips[name])
        for b, checked in on.values():
            b.setChecked(checked)
        b = getattr(self, "_offset_both_btn", None)
        if b is not None:
            b.setVisible(tool == "offset")
            if self.sketcher:
                b.setChecked(self.sketcher.offset_both)
        if self.sketcher:
            self.viewport.status_text = self.sketcher.hint()
            self.viewport.update()
        self.viewport.refresh_cursor()

    def _set_offset_both(self, on):
        if self.sketcher:
            self.sketcher.offset_both = bool(on)

    def _sk(self, method):
        if self.sketcher:
            getattr(self.sketcher, method)()
            self.viewport.update()
            self.viewport.setFocus()

    def _sk_tool(self, tool):
        if self.sketcher:
            self.sketcher.set_tool(tool)
            self.viewport.update()
            self.viewport.setFocus()

    def finish_sketch(self):
        if self.mode != "sketch":
            return
        ctx = self.sk_ctx
        feat = ctx["feature"]
        if self.sketcher:
            self.sketcher._close_editor()
            self.sketcher.drop_unused_line_start()          # (a line begun but not drawn: #116)
            feat["params"]["sketch"] = self.sketcher.sk.to_dict()
        if isinstance(self.dialog, SketchDialog):
            feat["name"] = self.dialog.title.text().strip() or feat["name"]
        self._exit_sketch()
        if self.sketcher is None and ctx["is_new"] and not feat["params"]["sketch"]["entities"]:
            self._show_state(self.doc.state)
            return
        if ctx["is_new"]:
            extra = ctx.get("extra", [])
            for k, ex in enumerate(extra):          # the plane made for this sketch goes in first
                self.doc.add_feature(ex, ctx["index"] + k)
            self.doc.add_feature(feat, ctx["index"] + len(extra))
        else:
            self.doc.replace_feature(feat)
        self.status.showMessage(f"{feat['name']} saved", 5000)

    def cancel_sketch(self):
        self._exit_sketch()
        self._show_state(self.doc.state)

    def _exit_sketch(self):
        if self.sketcher:
            self.sketcher._close_editor()
        self.sketcher = None
        vp = self.viewport
        vp.sketcher = None
        vp.refresh_cursor()
        vp.overlay_focus = []                            # (a projected badge's source, lit while hovered: #123)
        if any(pk.kind in ("edge", "vertex", "face") for pk in vp.selection):
            # parts' edges / faces picked inside the sketch were for Use (U): they mustn't carry into the next
            # feature as its pre-picks (#121)
            vp.selection = [pk for pk in vp.selection if pk.kind not in ("edge", "vertex", "face")]
            vp.selectionChanged.emit()
        vp.pick_handler = None
        vp.select_filter = None
        vp.status_text = ""
        if self.dialog:
            self.dialog.hide()
            self.dialog.deleteLater()
        self.dialog = None
        self.mode = "idle"
        self.tool_stack.setCurrentIndex(0)
        self._populate_lists()

    def _leave_tab(self):
        """Before another tab is shown: an open sketch is kept for when its tab is shown again (as Onshape
        does); anything else that is open is cancelled."""
        if self.mode != "sketch" or not self._park_sketch():
            self._leave_modes()

    def _park_sketch(self):
        """Set the open sketch aside whole (the sketcher, with its undo history and tool, and the Sketch panel)
        and leave the window idle for the tab about to be shown. Nothing goes into the document: its undo
        history and the tabs that follow it never see a half-drawn sketch. False for a new sketch with
        nothing drawn, which has nothing to keep."""
        ctx, skr = self.sk_ctx, self.sketcher
        if skr is None or (ctx["is_new"] and not skr.sk.entities):
            return False
        skr._close_editor()
        skr._close_select_other()
        self._parked[id(self.doc)] = {"doc": self.doc, "ctx": ctx, "sketcher": skr, "dialog": self.dialog}
        self.dialog.hide()
        self.sketcher = self.dialog = None      # so that _exit_sketch only detaches them
        self._exit_sketch()
        self._show_state(self.doc.state)
        return True

    def _resume_sketch(self):
        """The tab just shown had a sketch open when it was left: open it again as it was."""
        for key in [k for k, p in self._parked.items() if self.docs.get(k) is not p["doc"]]:
            self._parked.pop(key)["dialog"].deleteLater()         # its tab was closed meanwhile
        p = self._parked.pop(id(self.doc), None)
        if p is None:
            return
        ctx, skr = p["ctx"], p["sketcher"]
        # the model below the sketch may have been rebuilt while its tab was away (a Variable Studio it uses
        # edited in another tab): sketch on it as it is now
        if not ctx["extra"]:
            ctx["base"] = self.doc.state_before(ctx["index"])
        else:
            st, err = self.doc.preview(ctx["extra"][0], ctx["index"])
            if not err:
                ctx["base"] = st
        skr.variables = dict(ctx["base"].vars)
        skr.base_state = ctx["base"]
        try:
            skr.plane = F.resolve_plane(ctx["base"], ctx["feature"]["params"]["plane"])
        except K.KernelError:
            pass                                # the plane is gone: keep drawing where it was
        self.mode = "sketch"
        self.sk_ctx, self.sketcher, self.dialog = ctx, skr, p["dialog"]
        vp = self.viewport
        vp.feature_hl = None
        vp.sketcher = skr
        vp.sketch_see_through = self.dialog.see_through.isChecked()
        self.tool_stack.setCurrentIndex(1)
        self._sketch_tool_changed(skr.tool)
        self.dialog.show()
        self._populate_lists()
        self._sketch_changed(True)
        vp.setFocus()

    def edit_configs(self):
        if self.doc is None or self.is_asm or self.is_dwg:
            return
        self._leave_modes()
        from .config_ui import ConfigDialog
        ConfigDialog(self, self.doc).exec()

    def _refresh_config_box(self):
        box = getattr(self, "config_box", None)
        if box is None:
            return
        names = self.doc.config_names() if hasattr(self.doc, "config_names") else []
        box.blockSignals(True)
        box.clear()
        box.addItems(names)
        if names:
            box.setCurrentIndex(names.index(self.doc.active_config()))
        box.setVisible(bool(names))
        box.blockSignals(False)

    def _feature_from_sketch(self, ftype):
        """Shift+E / Shift+W and the Extrude / Revolve / Sweep buttons on the sketch toolbar: in a sketch, finish
        it and open the feature with its areas picked; otherwise just open the feature. Ignored while a dimension
        is being typed, so the letter goes to the box."""
        if self.mode == "sketch" and self.sk_ctx:
            if self.sketcher is not None and getattr(self.sketcher, "_editor", None) is not None:
                return
            fid = self.sk_ctx["feature"]["id"]
            # the areas picked in it, if any (#121): just those; none picked, all of them
            points = self.sketcher.area_points() if self.sketcher is not None else []
            # the sketch curves picked (#121): one straight line is Revolve's axis, curves joined end to end Sweep's path
            curves = [i for i in (self.sketcher.selection if self.sketcher is not None else [])
                      if i in self.sketcher.sk.entities and self.sketcher.sk.entities[i].get("type") != "point"]
            self.finish_sketch()
            if self.mode != "idle" or self.doc.feature(fid) is None:
                return
            if points:                                   # areas picked in the sketch (#121): just those
                self.start_feature(ftype)
                if self.dialog is not None and not self._sketch_areas_to_dialog(fid, points):
                    self._tree_sketch_to_dialog(fid)
            else:                                        # none picked: all of its areas, as preselected picks
                self.start_feature(ftype, preselect=regions_of_sketch(self.doc.state, fid))
            if self.dialog is not None and curves:
                self._sketch_curves_to_dialog(fid, curves)
            return
        self.start_feature(ftype)

    def _normal_key(self):
        """N: inside a sketch, look straight at it (as before). In the 3D view: look straight at the flat face,
        plane or sketch under the mouse (or else the selected one) from the nearer side — again for the other
        side; with nothing flat there, look from the opposite side. A curved face under the mouse: nothing."""
        if self.mode == "sketch" and self.sketcher:
            self._normal_to_sketch()
            return
        vp = self.viewport
        kinds = {"face", "plane", "region", "sketch_line"}
        pk = None
        xy = getattr(vp, "_cursor_xy", None)
        if xy is not None:
            pk = vp.pick(xy[0], xy[1], kinds=kinds)
        if pk is None:
            pk = next((q for q in vp.selection if q.kind in kinds), None)
        if pk is None:
            vp.look_along(None)
            return
        try:
            plane = self._flat_plane_of(pk)
        except Exception:
            plane = None
        if plane is None:
            return                                         # curved: nothing to square up to
        vp.look_along(plane[0], plane[1], axes=plane[2] if len(plane) > 2 else ())

    def _flat_plane_of(self, pk):
        """(normal, a point on it) for a flat face, a plane or a sketch; None if it isn't flat."""
        if pk.kind == "face":
            shape = self.viewport.part_shapes.get(pk.key[0])
            if shape is None:
                return None
            face = K.faces(shape)[pk.key[1]]
            pl = K.planar_face_plane(face, outward=True)
            if pl is None:
                return None
            # the face's straight edges, longest first: the view lines up with them
            dirs = []
            for e in K.edges(face):
                info = K.edge_info(e)
                if "p0" in info and "p1" in info:
                    d = np.subtract(info["p1"], info["p0"])
                    if np.linalg.norm(d) > 1e-9:
                        dirs.append((float(np.linalg.norm(d)), d / np.linalg.norm(d)))
            dirs.sort(key=lambda t: -t[0])
            return pl.normal, K.interior_point(face), [d for _l, d in dirs[:1]]
        if pk.kind in ("region", "sketch_line"):
            sr = self.doc.state.sketches.get(pk.key[0]) if not self.is_asm else None
            return None if sr is None else (sr.plane.normal, None, [sr.plane.xdir])
        if pk.kind == "plane":
            item = pick_to_item(self.viewport, pk, {"plane"})
            if item:
                pl = F.resolve_plane(self.doc.state, item[1])
                return pl.normal, None, [pl.xdir]
        return None

    def _normal_to_sketch(self):
        if self.sketcher:
            self.viewport.normal_to(self.sketcher.plane)
            return
        for pk in self.viewport.selection:
            item = pick_to_item(self.viewport, pk, {"plane"}, getattr(self.doc, "state", None))
            if item:
                try:
                    self.viewport.normal_to(F.resolve_plane(self.doc.state, item[1]))
                except K.KernelError:
                    pass
                return

    # ------------------------------------------------------------------ display options (view cube menu)
    DISPLAY_DEFAULTS = {"render_mode": "shaded_edges", "hidden_edges": "removed", "tangent_edges": "visible",
                        "highlight_boundary": False, "show_seams": False, "high_quality": False, "perspective": False,
                        "orient_on_sketch": True, "translucency": 0.3,
                        "select_color": theme.rgb_hex(theme.DEFAULT_SELECT),
                        "hover_color": theme.rgb_hex(theme.DEFAULT_HOVER)}

    def _load_display_settings(self):
        self.orient_on_sketch = True
        for k, dflt in self.DISPLAY_DEFAULTS.items():
            v = self.settings.value("display/" + k, dflt)
            if isinstance(dflt, bool):
                v = str(v).lower() in ("true", "1")
            elif isinstance(dflt, float):
                try:
                    v = float(v)
                except (TypeError, ValueError):
                    v = dflt
            else:
                v = str(v)
            self.set_display(k, v, save=False)

    def set_display(self, key, value, save=True):
        """Change a display option (render mode, hidden / tangent edges, perspective …) and remember it."""
        vp = self.viewport
        if key == "perspective":
            vp.set_perspective(value)
        elif key == "orient_on_sketch":
            was = self.orient_on_sketch
            self.orient_on_sketch = bool(value)
            if self.mode == "sketch" and self.sketcher is not None and was != self.orient_on_sketch:
                # as Onshape: switching it on faces the sketch now; off goes back to the view you had
                if self.orient_on_sketch:
                    self._view_before_sketch = vp.cam.state()
                    vp.normal_to(self.sketcher.plane)
                elif getattr(self, "_view_before_sketch", None) is not None:
                    vp.animate_to(self._view_before_sketch)
        elif key == "translucency":
            vp.translucency = float(min(max(value, 0.05), 0.95))
            vp.update()
        elif key in ("select_color", "hover_color"):
            theme.set_highlight(**{key[:-6]: value})
            vp.update()
        else:
            old = getattr(vp, key)
            setattr(vp, key, value)
            if old != value:
                if key == "high_quality":
                    vp.refresh_display(remesh=True)
                elif key in ("tangent_edges", "highlight_boundary"):
                    vp.refresh_display()
                else:
                    vp.update()
        if save:
            self.settings.setValue("display/" + key, value)

    def _fill_cube_menu(self, m):
        """The view cube's menu, as Onshape's: views, preferences, named / previous views, zoom, projection,
        render mode, hidden and tangent edges, quality, boundary edges and the section view."""
        vp = self.viewport
        for name in VIEWS[6:]:
            m.addAction(tr(name), lambda _=False, n=name: vp.set_standard_view(n))
        m.addSeparator()
        m.addAction(tr("Graphics preferences…"), self.graphics_preferences)
        m.addSeparator()
        m.addAction(tr("Named views…"), self.named_views_dialog)
        a = m.addAction(tr("Previous view"), lambda: vp.previous_view())
        a.setEnabled(vp.has_previous_view())
        m.addSeparator()
        m.addAction(tr("Zoom to fit"), lambda: vp.fit())
        m.addAction(tr("Zoom to window"), lambda: vp.start_zoom_window())
        m.addSeparator()
        self._fill_display_menu(m, clear=False)
        if not self.is_asm and not self.is_dwg:
            m.addSeparator()
            m.addAction(icon("section"), tr("Section view…"), self.toggle_section)

    def _fill_display_menu(self, m, clear=True):
        """Projection, sketch orientation, render mode, hidden / tangent edges, quality, boundary and seam edges."""
        vp = self.viewport
        if clear:
            m.clear()
            for old in m.findChildren(QMenu, options=Qt.FindDirectChildrenOnly):
                old.deleteLater()          # submenus from the last fill (they're owned by m, so clear() keeps them)

        def check(menu, text, on, slot):
            a = menu.addAction(tr(text))
            a.setCheckable(True)
            a.setChecked(bool(on))
            a.triggered.connect(lambda _=False: slot())
            return a
        check(m, "Perspective view", vp.cam.perspective,
              lambda: self.set_display("perspective", not vp.cam.perspective))
        check(m, "Orient normal to sketch on edit", self.orient_on_sketch,
              lambda: self.set_display("orient_on_sketch", not self.orient_on_sketch))
        m.addSeparator()
        rm = submenu(m, dict(RENDER_MODES)[vp.render_mode])
        for key, label in RENDER_MODES:
            check(rm, label, vp.render_mode == key, lambda k=key: self.set_display("render_mode", k))
        if vp.render_mode != "translucent":          # (see-through already shows every edge)
            hm = submenu(m, dict(HIDDEN_EDGES)[vp.hidden_edges])
            for key, label in HIDDEN_EDGES:
                check(hm, label, vp.hidden_edges == key, lambda k=key: self.set_display("hidden_edges", k))
        tm = submenu(m, dict(TANGENT_EDGES)[vp.tangent_edges])
        for key, label in TANGENT_EDGES:
            check(tm, label, vp.tangent_edges == key, lambda k=key: self.set_display("tangent_edges", k))
        check(m, "View in high quality", vp.high_quality,
              lambda: self.set_display("high_quality", not vp.high_quality))
        check(m, "Highlight boundary edges", vp.highlight_boundary,
              lambda: self.set_display("highlight_boundary", not vp.highlight_boundary))
        check(m, "Show seam edges", vp.show_seams, lambda: self.set_display("show_seams", not vp.show_seams))

    def named_views_dialog(self):
        """Save the current view under a name (in the file, or for all files), go back to one, or delete one."""
        doc = self.doc
        if self.is_dwg or doc is None:
            return
        if not hasattr(doc, "named_views"):
            doc.named_views = {}
        from .named_views import NamedViewsDialog
        NamedViewsDialog(self).exec()

    def drawing_views(self, src):
        """label -> (direction, up) of the named views a drawing of `src` can look from: the model's and the shared
        ones. (A flat pattern lies flat whatever the part's views are, so it has none.)"""
        from . import named_views as NV
        src = src or {}
        if src.get("flat"):
            return {}
        try:
            model = self.resolver._assembly_for(src) if src.get("kind") == "assembly" else \
                self.studio_by_uid(src.get("uid"), src.get("path"), load=True)
        except Exception:                        # the model isn't open and can't be read: just the shared ones
            model = None
        return NV.for_drawing(getattr(model, "named_views", None), self.settings)

    def save_image(self):
        """Document ▸ Save image: the 3D view as a PNG."""
        if self.is_dwg:
            self.status.showMessage("Save image is for parts and assemblies — use Export for a drawing.", 8000)
            return
        if self.mode != "idle":
            self.status.showMessage("Finish or cancel what you're editing first.", 8000)
            return
        if not self.viewport.parts and not self.viewport.sketches:
            QMessageBox.information(self, APP_NAME, "There is nothing to save a picture of yet.")
            return
        from .image_ui import ImageDialog
        dlg = ImageDialog(self)
        if dlg.exec() != QDialog.Accepted:
            return
        path, _ = filedlg.getSaveFileName(self, "Save image", self.doc.name.replace(" ", "_") + ".png",
                                          "PNG image (*.png)")
        if not path:
            return
        if not path.lower().endswith(".png"):
            path += ".png"
            if os.path.exists(path) and QMessageBox.question(
                    self, APP_NAME, f"{os.path.basename(path)} already exists. Replace it?") != QMessageBox.Yes:
                return
        try:
            img = self.viewport.render_image(dlg.size.currentData(), dlg.transparent.isChecked(),
                                             dlg.clean.isChecked())
            if not img.save(path, "PNG"):
                raise OSError(f"couldn't write {path}")
        except Exception as e:
            QMessageBox.critical(self, APP_NAME, f"The image couldn't be saved:\n{e}")
            return
        self.status.showMessage(f"Saved {path}", 5000)

    def graphics_preferences(self):
        """Display settings in one place: render mode, edges, translucency, quality, projection, shine."""
        vp = self.viewport
        dlg = QDialog(self)
        dlg.setWindowTitle(tr("Graphics preferences"))
        from PySide6.QtWidgets import QCheckBox, QFormLayout, QSlider
        form = QFormLayout(dlg)

        def combo(options, current, key):
            cb = QComboBox()
            for k, label in options:
                cb.addItem(tr(label), k)
            cb.setCurrentIndex(max(0, cb.findData(current)))
            cb.currentIndexChanged.connect(lambda _i: self.set_display(key, cb.currentData()))
            return cb
        form.addRow(tr("Render mode"), combo(RENDER_MODES, vp.render_mode, "render_mode"))
        form.addRow(tr("Hidden edges"), combo(HIDDEN_EDGES, vp.hidden_edges, "hidden_edges"))
        form.addRow(tr("Tangent edges"), combo(TANGENT_EDGES, vp.tangent_edges, "tangent_edges"))
        sl = QSlider(Qt.Horizontal)
        sl.setRange(5, 95)
        sl.setValue(int(round(vp.translucency * 100)))
        sl.valueChanged.connect(lambda v: self.set_display("translucency", v / 100.0))
        form.addRow(tr("Translucent opacity"), sl)
        for label, key, cur in ((N_("View in high quality"), "high_quality", vp.high_quality),
                                (N_("Highlight boundary edges"), "highlight_boundary", vp.highlight_boundary),
                                (N_("Show seam edges"), "show_seams", vp.show_seams),
                                (N_("Perspective view"), "perspective", vp.cam.perspective),
                                (N_("Orient normal to sketch on edit"), "orient_on_sketch", self.orient_on_sketch)):
            c = QCheckBox(tr(label))
            c.setChecked(bool(cur))
            c.toggled.connect(lambda on, k=key: self.set_display(k, bool(on)))
            form.addRow("", c)
        sh = QCheckBox(tr("Shiny surfaces"))
        sh.setChecked(vp.shiny)
        sh.toggled.connect(lambda on: self.set_shiny(on))
        form.addRow("", sh)
        # #112: the highlight colours, for more contrast (Onshape's yellow and orange are hard to tell apart)
        from PySide6.QtWidgets import QColorDialog
        swatches = {}

        def show(key):
            c = theme.rgb_hex(theme.SELECT if key == "select_color" else theme.HOVER)
            swatches[key].setStyleSheet(f"QPushButton {{ background: {c}; min-width: 60px; border: 1px solid #888; }}")
            swatches[key].setToolTip(c)

        def choose(key, title):
            cur = QColor(theme.rgb_hex(theme.SELECT if key == "select_color" else theme.HOVER))
            c = QColorDialog.getColor(cur, dlg, title)
            if c.isValid():
                self.set_display(key, c.name())
                show(key)
        for key, label in (("select_color", N_("Selected colour")), ("hover_color", N_("Under the mouse colour"))):
            b = QPushButton()
            b.clicked.connect(lambda _=False, k=key, t=tr(label): choose(k, t))
            swatches[key] = b
            show(key)
            form.addRow(tr(label), b)

        def reset():
            for k in swatches:
                self.set_display(k, self.DISPLAY_DEFAULTS[k])
                show(k)
        rb = QPushButton(tr("Default highlight colours"))
        rb.clicked.connect(reset)
        form.addRow("", rb)
        close = QPushButton(tr("Close"))
        close.clicked.connect(dlg.accept)
        form.addRow("", close)
        dlg.exec()

    def set_shiny(self, on, save=True):
        self.viewport.shiny = bool(on)
        self.act_shiny.blockSignals(True)
        self.act_shiny.setChecked(bool(on))
        self.act_shiny.blockSignals(False)
        self.viewport.update()
        if save:
            self.settings.setValue("shiny", "true" if on else "false")

    def set_select_through_context(self, on, save=True):
        """The pick rule of I6.4: a Context body never takes a click from, nor hides, geometry of the edited studio."""
        self.viewport.select_through = bool(on)
        self._refresh_context_bar()
        self.act_select_through.blockSignals(True)
        self.act_select_through.setChecked(bool(on))
        self.act_select_through.blockSignals(False)
        self.viewport.update()
        if save:
            self.settings.setValue("select_through_context", "true" if on else "false")

    def set_context_alpha(self, alpha, save=True):
        """How see-through the Context is, 0 (invisible faces) to 1 (opaque). A window setting, not Document state."""
        try:
            a = min(1.0, max(0.0, float(alpha)))
        except (TypeError, ValueError):
            a = 0.3
        self.viewport.context_alpha = a
        self._refresh_context_bar()
        self.viewport.update()
        if save:
            self.settings.setValue("view/context_alpha", a)

    def set_nav_style(self, key, save=True):
        NS = navstyles
        key = key if key in NS.STYLES else NS.DEFAULT
        self.viewport.nav_style = key
        for k, a in getattr(self, "nav_actions", {}).items():
            a.setChecked(k == key)
        if save:
            self.settings.setValue("nav_style", key)
            self.status.showMessage(f"Mouse style: {NS.STYLES[key]['label']}", 4000)

    def set_zoom_speed(self, key, save=True):
        NS = navstyles
        speeds = {k: v for k, _l, v in NS.ZOOM_SPEEDS}
        key = key if key in speeds else "normal"
        self.viewport.zoom_speed = speeds[key]
        for k, a in getattr(self, "zoom_actions", {}).items():
            a.setChecked(k == key)
        if save:
            self.settings.setValue("zoom_speed", key)

    def set_turntable(self, on, save=True):
        self.viewport.turntable = bool(on)
        self.act_turntable.blockSignals(True)
        self.act_turntable.setChecked(bool(on))
        self.act_turntable.blockSignals(False)
        if save:
            self.settings.setValue("turntable", "true" if on else "false")

    def set_orbit_mode(self, mode, save=True):
        mode = mode if mode in ("cursor", "centre", "origin") else "cursor"
        self.viewport.orbit_mode = mode
        for m_, a in self.orbit_actions.items():
            a.setChecked(m_ == mode)
        if save:
            self.settings.setValue("orbit", mode)

    # ================================================================== your own icons
    def icon_names(self):
        """Every icon name the toolbars use, plus every feature type (for the feature list)."""
        names = {b.property("icon_name") for b in self.findChildren(QToolButton)}
        names |= {nm for _a, nm in getattr(self, "_menu_actions", [])}
        names |= set(F.FEATURE_LABELS)
        names |= {"part", "assembly", "drawing", "error", "folder", "new_folder", "origin", "search", "iso_view"}
        from .icons import builtin_names
        names |= builtin_names()            # and those no toolbar shows: the direction arrows, constraint glyphs …
        try:
            from .. import plugins as P
            names |= {"plugin:" + k.split(":", 1)[-1] for k in P.FEATURES}
        except Exception:
            pass
        # (a Python feature's icon, "py:gears/spur", is its addon's own SVG file: not one of FreeShape's drawings)
        return sorted(n for n in names if n and not str(n).startswith(("__", "py:")))

    def open_icons_folder(self):
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        from .icons import user_icons_dir
        d = user_icons_dir()
        os.makedirs(d, exist_ok=True)
        readme = os.path.join(d, "README.txt")
        if not os.path.exists(readme):
            with open(readme, "w", encoding="utf-8") as fh:
                fh.write("Your own FreeShape icons\n\nPut an .svg or .png here named like a tool to use it instead of the "
                         "built-in icon: extrude.svg, fillet.png, sketch.svg ... A plugin feature's icon is "
                         "plugin_<id>, e.g. plugin_gridfinity.svg.\n\nView > Icons > Save the built-in icons there writes "
                         "every built-in icon as a PNG with the right name, to see the names or to start from.\n"
                         "Then View > Icons > Reload icons (or restart). Delete a file to get the built-in icon back.\n")
        QDesktopServices.openUrl(QUrl.fromLocalFile(d))

    def export_icons(self):
        from .icons import export_builtin, user_icons_dir
        d = os.path.join(user_icons_dir(), "built-in")
        n = export_builtin(self.icon_names(), d)
        QMessageBox.information(self, APP_NAME, f"Saved {n} built-in icons (64 × 64 PNG) to<br><b>{d}</b><br><br>"
                                "To change one, copy it up into the icons folder (or make an .svg with the same "
                                "name there), edit it, then View ▸ Icons ▸ Reload icons.")

    @staticmethod
    def _tab_icon(doc):
        return icon({"assembly": "assembly", "drawing": "drawing"}.get(getattr(doc, "kind", ""), "part"), 16)

    def reload_icons(self):
        from . import icons as ICONS, toolbar_layout
        ICONS.icon.cache_clear()
        self.set_theme(theme.MODE, save=False)
        toolbar_layout.refresh_dialog(self)                    # (the Customize toolbar window's list too)
        self.status.showMessage("Icons reloaded", 4000)

    # ================================================================== theme
    def set_theme(self, mode, save=True):
        from . import icons as ICONS
        theme.apply(mode)
        ICONS.set_ink(theme.ICON_INK)
        QApplication.instance().setPalette(theme.palette())    # file dialogs, message boxes follow the theme (#103)
        theme.match_icon_theme(theme.MODE)                     # … and their buttons' icons
        self.setStyleSheet(theme.stylesheet())
        self._adapt_tree(self, include_root=False)
        for b in self.findChildren(QToolButton):
            nm = b.property("icon_name")
            if nm == "__arrow":
                b.setIcon(self._arrow_icon())
            elif nm:
                b.setIcon(icon(nm))
        for a, nm in getattr(self, "_menu_actions", []):
            a.setIcon(icon(nm))
        for i in range(self.tabs.count()):
            d = self.docs.get(self.tabs.tabData(i))
            self.tabs.setTabIcon(i, self._tab_icon(d))
        for mode_, a in getattr(self, "theme_actions", {}).items():
            a.setChecked(mode_ == theme.MODE)
        if self.doc is not None:
            self._populate_lists()
        self.viewport.update()
        if save:
            self.settings.setValue("theme", theme.MODE)

    def set_language(self, code):
        """View ▸ Language: kept for the next start (the windows already open stay as they are)."""
        i18n.choose(self.settings, code)
        if code != i18n.language():
            QMessageBox.information(self, APP_NAME, tr("FreeShape will be in {language} the next time you start it.")
                                    .format(language=i18n.language_name(code)))

    def _adapt_tree(self, root, include_root=True):
        """Re-colour inline widget styles (written with light colours) for the current theme."""
        widgets = ([root] if include_root else []) + root.findChildren(QWidget)
        for w_ in widgets:
            css = w_.property("light_css")
            if css is None:
                css = w_.styleSheet()
                if not css:
                    continue
                w_.setProperty("light_css", css)
            w_.setStyleSheet(theme.adapt(css))

    # ================================================================== recent files
    def _recent(self):
        v = self.settings.value("recent", [])
        if isinstance(v, str):
            v = [v]
        return [x for x in (v or []) if isinstance(x, str)]

    def _recent_times(self):
        import json
        try:
            return json.loads(str(self.settings.value("recent_times", "{}")))
        except Exception:
            return {}

    def _add_recent(self, path):
        import json, time
        if not path:
            return
        path = os.path.abspath(path)
        lst = [path] + [x for x in self._recent() if os.path.abspath(x) != path]
        lst = lst[:30]
        self.settings.setValue("recent", lst)
        times = self._recent_times()
        times[path] = time.time()
        self.settings.setValue("recent_times", json.dumps({k: v for k, v in times.items() if k in lst}))
        if self.main_stack.currentIndex() == 1:
            self._refresh_home()

    def _remove_recent(self, path):
        self.settings.setValue("recent", [x for x in self._recent() if os.path.abspath(x) != os.path.abspath(path)])
        self._refresh_home()

    def _clear_recent(self):
        if QMessageBox.question(self, APP_NAME, "Clear the list of recent files? (The files themselves are kept.)") \
                == QMessageBox.Yes:
            self.settings.setValue("recent", [])
            self._refresh_home()

    # ------------------------------------------------------------------ home page
    def _refresh_home(self):
        times = self._recent_times()
        items = [(p, times.get(os.path.abspath(p), 0), self._document_info(p)) for p in self._recent()]
        back = None
        for i in range(self.tabs.count()):
            d = self.docs.get(self.tabs.tabData(i))
            if d is not None and (self._has_content(d) or d.path):
                back = self.doc.name if self.doc is not None and (self._has_content(self.doc) or self.doc.path) \
                    else d.name
                break
        self.home.set_recent(items, back)

    def show_home(self):
        if self.main_stack.currentIndex() == 0:
            self._leave_modes()
            self._update_thumbnail()
        self._refresh_home()
        self.main_stack.setCurrentIndex(1)
        self.doc_label.setText(tr("Home"))
        self.setWindowTitle(APP_NAME)

    def show_workspace(self):
        if self.main_stack.currentIndex() != 0:
            self.main_stack.setCurrentIndex(0)
            if self.doc is not None:
                self.setWindowTitle(f"{self.doc.name} — {APP_NAME}")
                self.doc_label.setText(self.doc.name + ("  •" if self.doc.dirty else ""))
                self.viewport.update()

    def _home_new_studio(self):
        if self._is_pristine(self.doc) and self.doc.kind == "studio":
            self.show_workspace()
        else:
            self.new_doc()

    def open_any(self, path):
        """Open a FreeShape document, or import a STEP / BREP / STL file — whatever the file is."""
        timing.begin(f"open: {os.path.basename(os.path.normpath(path))}")
        if not os.path.exists(path):
            QMessageBox.information(self, APP_NAME, f"“{os.path.basename(path)}” can't be found — it may have "
                                    "been moved or deleted.")
            return
        if os.path.isdir(path):
            if self.open_document(path):
                self.show_workspace()
            return
        from .home import IMPORT_EXTS
        ext = os.path.splitext(path)[1].lower()
        if ext in IMPORT_EXTS:
            if self.mode != "idle":
                self._leave_modes()
            self.import_step_file(path)
        elif TK.kind_for_ext(ext) is not None or ext == ".fcad":
            self.open_file(path)
        else:
            QMessageBox.information(self, APP_NAME, tr("FreeShape opens {exts} documents, and STEP, BREP and STL "
                                                       "files.").format(exts=TK.extension_list()))
            return
        self.show_workspace()

    def _thumb_key(self, doc):
        return self._doc_key(doc) or doc.path or getattr(doc, "_thumb_for", None)

    def _update_thumbnail(self, doc=None):
        """Save a picture of the current model for its card on the home page."""
        from .home import thumb_path
        doc = doc or self.doc
        if doc is None or doc is not self.doc or self.mode != "idle" or self.main_stack.currentIndex() != 0:
            return
        key = self._thumb_key(doc)
        if not key:
            return
        if isinstance(key, tuple):
            self._note_document_tab(self.folder, key[1])     # the tab its recent card shows
        if doc.dirty and (isinstance(key, tuple) or doc.path):
            # The card opens the saved file, so it shows the saved model: a picture of unsaved work would
            # show what is not there if the work is then discarded or lost. Saving draws the card again.
            return
        try:
            img = self.dwg.thumbnail() if doc.kind == "drawing" else self.viewport.render_thumbnail()
            if img is not None:
                if isinstance(key, tuple):               # a Document tab: keyed by Document id + tab id
                    from .home import keyed_thumb_path
                    img.save(keyed_thumb_path(*key))
                else:
                    img.save(thumb_path(key))
        except Exception:
            pass

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        for url in e.mimeData().urls():
            if url.toLocalFile():
                self.open_any(url.toLocalFile())

    def _fill_recent(self):
        m = self.recent_menu
        m.clear()
        lst = [x for x in self._recent() if os.path.exists(x)]
        if not lst:
            a = m.addAction(tr("No recent documents"))
            a.setEnabled(False)
            return
        for path in lst:
            a = m.addAction(os.path.basename(path), lambda p=path: self.open_any(p))
            a.setToolTip(path)
        m.addSeparator()
        m.addAction(tr("Clear list"), self._clear_recent)

    # ================================================================== folder Documents
    def _folder_tab(self, doc):
        """The manifest tab (doc_folder.Tab) this document is, or None for a loose file."""
        tid = getattr(doc, "tab_id", None)
        if self.folder is None or tid is None:
            return None
        tab = self.folder.tab(tid)
        return tab if tab is not None and tab.doc is doc else None

    def _doc_key(self, doc):
        """(Document id, tab id) for a Document tab -- what recents, thumbnails and autosaves are keyed by."""
        tab = self._folder_tab(doc)
        return (self.folder.id, tab.id) if tab is not None else None

    def _resolver_for(self, doc):
        return self.folder.resolver if self._folder_tab(doc) is not None else self.resolver

    def studio_link(self, studio, part=None, **extra):
        """The source an assembly instance or drawing stores for a Part Studio tab: tab id + part inside a
        Document, uid + path for a loose file."""
        tab = self._folder_tab(studio)
        if tab is not None:
            return {**links.studio_source(tab, part), **extra}
        return {"kind": "studio", "uid": studio.uid, "part": part, "path": studio.path,
                "studio_name": studio.name, **extra}

    def assembly_link(self, asm):
        tab = self._folder_tab(asm)
        if tab is not None:
            return links.assembly_source(tab)
        return {"kind": "assembly", "uid": asm.uid, "path": asm.path, "name": asm.name}

    def show_linked_studio(self, src):
        """The Part Studio a source names, switched to (a Document tab by id, else the loose uid + path way)."""
        if src.get("tab") is not None and self.folder is not None:
            tab = self.folder.tab(src["tab"])
            if tab is None or tab.doc is None:
                return None
            if self._tab_index(tab.doc) < 0:
                self._add_tab(tab.doc)
            else:
                self.tabs.setCurrentIndex(self._tab_index(tab.doc))
            return tab.doc
        return self.studio_by_uid(src.get("uid"), src.get("path"), load=True, show=True)

    def _register_in_document(self, doc, like=None):
        """A tab made while a Document is open goes into that Document (`like`: the tab it copies, else the
        current one)."""
        ref = like if like is not None else self.doc
        if ref is None or self._folder_tab(ref) is None:
            return
        tab = self.folder.adopt_tab(doc, doc.kind)
        doc.tab_id = tab.id
        if doc.kind == "assembly":
            doc.refresh(solve=False, notify=False)
        elif doc.kind == "drawing":
            doc.refresh(notify=False)
        self._refresh_tab_document()

    def _document_info(self, path):
        """{"id", "name", "tab"} for a recent entry that is a Document folder, else None."""
        data = doc_folder.FolderDocument.peek_manifest(path)
        if data is None:
            return None
        did = data.get("id")
        info = self._recent_documents().get(did, {}) if isinstance(did, str) else {}
        return {"id": did, "name": data.get("name") or os.path.basename(path), "tab": info.get("tab")}

    def _recent_documents(self):
        import json
        try:
            v = json.loads(str(self.settings.value("recent_documents", "{}")))
        except Exception:
            return {}
        return v if isinstance(v, dict) else {}

    def _note_document_tab(self, fd, tab_id):
        """Remember which tab of a Document was worked on last, keyed by Document id (its card's thumbnail)."""
        import json
        if fd is None:
            return
        docs = self._recent_documents()
        docs[fd.id] = {"path": os.path.abspath(fd.path), "name": fd.name, "tab": tab_id}
        self.settings.setValue("recent_documents", json.dumps(docs))

    def _pick_new_document_path(self):
        path, _ = filedlg.getSaveFileName(self, "New Document (a folder)", "Document 1", "Document folder",
                                          doc_path=self._doc_path())
        return path

    def _pick_document_path(self):
        return filedlg.getExistingDirectory(self, "Open Document folder", doc_path=self._doc_path())

    def _pick_files_to_add(self):
        paths, _ = filedlg.getOpenFileNames(self, "Add to Document", "",
                                            "FreeShape files (" + " ".join(TK.glob(k) for k in TK.kinds()) + ")",
                                            doc_path=self._doc_path())
        return paths

    def _home_new_document(self):
        self._leave_modes()
        path = self._pick_new_document_path()
        if path:
            self.create_document(path)

    def open_document_dialog(self):
        self._leave_modes()
        path = self._pick_document_path()
        if path:
            self.open_any(path)

    # ------------------------------------------------------------------ the .fsdoc archive (ADR 0017)
    def _pick_archive_to_open(self):
        path, _ = filedlg.getOpenFileName(self, "Open Document archive", "",
                                          f"FreeShape Document archives (*{doc_archive.EXTENSION})",
                                          doc_path=self._doc_path())
        return path

    def _pick_archive_save_path(self, name):
        path, _ = filedlg.getSaveFileName(self, "Save Document archive", f"{name}{doc_archive.EXTENSION}",
                                          f"FreeShape Document archives (*{doc_archive.EXTENSION})",
                                          doc_path=self._doc_path())
        return path

    def open_document_archive(self, path=None):
        """Unpack a `.fsdoc` archive into a new Document folder in the managed folder and open it. Returns the
        opened FolderDocument, or None."""
        self._leave_modes()
        path = path or self._pick_archive_to_open()
        if not path:
            return None
        if not self._close_document():
            return None
        try:
            if os.path.getsize(path) > doc_archive.MAX_BYTES:
                raise doc_archive.ArchiveError(f"the file is over {doc_archive.MAX_BYTES} bytes")
            with open(path, "rb") as fh:
                data = fh.read()
            name = os.path.splitext(os.path.basename(path))[0]
            folder = doc_archive.unpack(data, doc_registry.managed_root(), name,
                                        registry=doc_registry.default_registry())
        except (K.KernelError, OSError) as e:
            QMessageBox.critical(self, APP_NAME, f"Could not open the Document archive {path}:\n{e}")
            return None
        return self.open_document(folder)

    def save_document_archive(self, path=None):
        """Save the open Document, then write it as a `.fsdoc` archive. True when the archive was written."""
        fd = self.folder
        if fd is None:
            QMessageBox.information(self, APP_NAME, "Open or create a Document first, then save it as an archive.")
            return False
        self._leave_modes()
        if self.versions_ui.refuse_save() or not self._save_document():
            return False
        path = path or self._pick_archive_save_path(fd.name)
        if not path:
            return False
        if not path.lower().endswith(doc_archive.EXTENSION):
            path += doc_archive.EXTENSION
        tmp = path + ".tmp"
        try:
            data = doc_archive.pack(fd.path)
            with open(tmp, "wb") as fh:
                fh.write(data)
            os.replace(tmp, path)
        except (K.KernelError, OSError) as e:
            try:
                os.remove(tmp)
            except OSError:
                pass
            QMessageBox.critical(self, APP_NAME, f"Could not save the Document archive:\n{e}")
            return False
        self.status.showMessage(f"Saved the Document archive {path}", 4000)
        return True

    def create_document(self, path, name=None):
        """Make a new Document folder with one empty Part Studio tab and open it."""
        if os.path.isdir(path) and os.listdir(path):
            QMessageBox.warning(self, APP_NAME, f"“{os.path.basename(path)}” already has files in it. "
                                "Pick a new folder name for the Document.")
            return None
        if not self._close_document():
            return None
        try:
            fd = doc_folder.FolderDocument.create(path, name or os.path.basename(os.path.normpath(path)))
            tab = fd.add_tab("studio", "Part Studio 1")
            tab.doc.rebuild()
            fd.save()
        except (K.KernelError, OSError) as e:
            QMessageBox.critical(self, APP_NAME, f"Could not create the Document:\n{e}")
            return None
        self._adopt_document(fd)
        self.show_workspace()
        self._note_git_problem(fd)
        return fd

    def open_document(self, path, quiet=False):
        """Open a Document folder: one tab per manifest entry. quiet: raise errors instead of showing them (for
        plugins)."""
        if self.folder is not None and os.path.abspath(self.folder.path) == os.path.abspath(path):
            return self.folder
        if not self._close_document():
            return None
        unbuilt = self._engine_takes_studios()      # its Part Studios are built by the engine, not here (#64)
        try:
            fd = doc_folder.FolderDocument.open_document(path, registry=doc_registry.default_registry(),
                                                         build=not unbuilt)
        except (K.KernelError, OSError, ValueError) as e:
            if quiet:
                raise
            QMessageBox.critical(self, APP_NAME, f"Could not open the Document {path}:\n{e}")
            return None
        timing.mark("open: document read (manifest, tabs, git)")
        self._adopt_document(fd)
        if unbuilt and [self._build_unless_engine_took(fd.tab(t).doc) for t in fd.unbuilt_studios()].count(True):
            fd.refresh_links()          # some were built here after all: what reads them reads them now
        timing.mark("open: tabs added")
        self.show_workspace()
        self._note_git_problem(fd)
        timing.mark("open: workspace shown")
        if fd.errors and not quiet:
            QMessageBox.warning(self, APP_NAME, "Some tabs could not be opened:\n\n" + "\n".join(
                f"• {fd.tab(t).name if fd.tab(t) else t}: {m}" for t, m in fd.errors.items()))
        return fd

    def _adopt_document(self, fd):
        """Show every tab of an opened Document and make it the open Document."""
        self.folder = fd
        self._lock_document(fd)
        fd.resolver.flat_pattern_of = self.flat_pattern_of
        loose_blank = [d for d in self.docs.values() if self._is_pristine(d)]
        for tab in fd.tabs:
            if tab.doc is not None:
                tab.doc.tab_id = tab.id
                tab.doc.name = tab.name or tab.doc.name         # the manifest names the tab
                self._add_tab(tab.doc, switch=False)
        last = self._recent_documents().get(fd.id, {}).get("tab")
        active = fd.tab(last) if fd.tab(last) is not None and fd.tab(last).doc is not None else \
            next((t for t in fd.tabs if t.doc is not None), None)
        if active is not None:
            self.tabs.setCurrentIndex(self._tab_index(active.doc))
        for d in loose_blank:
            i = self._tab_index(d)
            if i >= 0:
                self.tabs.removeTab(i)
            self.docs.pop(id(d), None)
            self._views.pop(id(d), None)
        self._note_document_tab(fd, active.id if active is not None else None)
        self._add_recent(fd.path)
        self._apply_lock_state()
        self._refresh_workspaces()

    def _close_document(self):
        """Close the open Document's tabs (asking about unsaved ones). False if the person cancelled."""
        fd = self.folder
        if fd is None:
            return True
        self._leave_modes()
        self.versions_ui.close_view()
        shown = [t.doc for t in fd.tabs if t.doc is not None and self._tab_index(t.doc) >= 0]
        for doc in shown:
            if doc.dirty and self._has_content(doc):
                self.tabs.setCurrentIndex(self._tab_index(doc))
                if not self._confirm_discard(doc):
                    return False
        if self.tabs.count() == len(shown):
            self._add_tab(self._new_document(), switch=False)
            self.tabs.setCurrentIndex(self.tabs.count() - 1)
        for doc in shown:
            self._drop_autosave(doc)
            self._remove_tab_silently(doc)
        self.folder = None
        self._unlock_document()
        self._refresh_workspaces()
        return True

    def _remove_tab_silently(self, doc):
        i = self._tab_index(doc)
        if i >= 0:
            self.tabs.removeTab(i)
        self.docs.pop(id(doc), None)
        self._views.pop(id(doc), None)

    def add_to_document(self, paths=None):
        """Copy loose tab files (see tabkinds) into the open Document and rewrite the links in the copies
        to tab ids. The originals are not touched. Saves the Document, since the copies are new files."""
        if self.folder is None:
            QMessageBox.information(self, APP_NAME, "Open or create a Document first, then add files to it.")
            return []
        if self.lock_refusal("add files", write=True):
            return []
        if paths is None:
            paths = self._pick_files_to_add()
        if not paths:
            return []
        self._leave_modes()
        for tab in self.folder.tabs:                          # the folder save below writes every dirty tab
            if tab.doc is not None:
                tab.name = tab.doc.name
        try:
            added = self.folder.add_files(paths)
        except (K.KernelError, OSError, ValueError) as e:
            QMessageBox.warning(self, APP_NAME, f"Couldn't add to the Document:\n{e}")
            return []
        for tab in added:
            tab.doc.tab_id = tab.id
            self._add_tab(tab.doc, switch=False)
        for tab in self.folder.tabs:
            if tab.doc is not None:
                self._refresh_tab_title(tab.doc)
        self.tabs.setCurrentIndex(self._tab_index(added[0].doc))
        self._on_doc_changed()
        self.status.showMessage(f"Added {len(added)} file(s) to the Document", 5000)
        return added

    def _save_document(self):
        fd = self.folder
        if self.lock_refusal("save", write=True):
            return False
        for tab in fd.tabs:
            if tab.doc is not None:
                tab.name = tab.doc.name
                if tab.kind in ("assembly", "drawing"):
                    links.repair_links(fd.resolver, tab.doc)
        try:
            fd.save()
        except OSError as e:
            QMessageBox.critical(self, APP_NAME, f"Could not save:\n{e}")
            return False
        for tab in fd.tabs:
            if tab.doc is not None:
                self._refresh_tab_title(tab.doc)
                self._drop_autosave(tab.doc)
        self._on_doc_changed()
        self._update_thumbnail()
        self._add_recent(fd.path)
        self.status.showMessage(f"Saved {fd.path}", 4000)
        self._refresh_versions()
        return True

    # ================================================================== Document lock (one program edits a Document)
    LOCK_PROGRAM = "desktop"                    # the name the server's banner shows; the server's own is "browser"
    LOCK_TIMEOUT = doc_lock.DEFAULT_TIMEOUT
    LOCK_INTERVAL = doc_lock.REFRESH_INTERVAL
    _LOCK_PROGRAMS = {"browser": "the browser client", "desktop": "another FreeShape desktop window"}

    def _holder_label(self, holder):
        if holder is None:
            return "another program"
        return self._LOCK_PROGRAMS.get(holder.program, holder.program)

    def _lock_reason(self):
        """One line on why the open Document is read-only (the banner and the refusals use it)."""
        ro = self._lock_ro
        name = self.folder.name if self.folder is not None else "The Document"
        if ro is None:
            return ""
        who = self._holder_label(ro["holder"])
        if ro["lost"]:
            if ro["holder"] is None:
                return f"The lock on “{name}” was removed, so this window is read-only now."
            return f"{who[:1].upper() + who[1:]} took over “{name}”, so this window is read-only now."
        return f"“{name}” is being edited in {who}, so it is open read-only here."

    def _lock_document(self, fd):
        """Take the lock of the Document folder `fd` (a Document under the same folder keeps what it has), or mark
        the Document read-only when another program holds it. A folder where the lock file cannot be written opens
        as it always did, with no lock."""
        path = fd.path and os.path.abspath(fd.path)
        if not path or fd.read_only:
            return
        if self._lock_path == path and (self._lock_hold is not None or self._lock_ro is not None):
            return
        self._unlock_document()
        pending, self._lock_takeover = self._lock_takeover, None
        try:
            if pending is not None and pending[0] == path:
                lock = pending[1]
            else:
                lock = doc_lock.acquire(path, self.LOCK_PROGRAM, self.LOCK_TIMEOUT)
        except doc_lock.LockHeld as e:
            self._lock_path = path
            self._lock_ro = {"holder": e.holder, "lost": False}
            return
        except OSError:
            return
        self._lock_path = path
        self._hold_lock(lock)

    def _hold_lock(self, lock):
        hold = self._lock_hold = _LockHold(lock, self.LOCK_INTERVAL)
        self.destroyed.connect(lambda *_a, h=hold: h.close())      # a window deleted without closing lets go too
        timer = getattr(self, "_lock_timer", None)
        if timer is None:
            timer = self._lock_timer = QTimer(self)
            timer.timeout.connect(self._poll_lock)
            timer.start(500)

    def _unlock_document(self):
        """Stop the heartbeat thread and release the lock (if it is still ours); forget the read-only state."""
        hold, self._lock_hold = self._lock_hold, None
        if hold is not None:
            hold.close()
        self._lock_ro = None
        self._lock_path = None
        self._apply_lock_state()

    def _poll_lock(self):
        """On the Qt thread: has the heartbeat thread found the lock taken from us?"""
        hold = self._lock_hold
        if hold is not None and hold.lost.is_set():
            self._lost_lock()

    def _lost_lock(self):
        """The lock is no longer ours: stop the heartbeat, leave any open tool and turn the window read-only."""
        hold, self._lock_hold = self._lock_hold, None
        if hold is None or self._lock_path is None:
            return
        hold.close(release=False)
        holder = doc_lock.holder(self._lock_path, self.LOCK_TIMEOUT)
        self._lock_ro = {"holder": holder, "lost": True}
        self._leave_modes()
        self._apply_lock_state()
        self._refresh_workspaces()
        self.status.showMessage(self._lock_reason(), 15000)

    def lock_refusal(self, what, write=False):
        """The reason `what` is refused (also put on the status bar), or None when the open Document is ours.
        `write` first reads the lock file, so a lock taken since the last heartbeat is noticed before a write."""
        if self.folder is None:
            return None
        hold = self._lock_hold
        if write and hold is not None and not hold.lock.still_mine():
            self._lost_lock()
        if self._lock_ro is None:
            return None
        msg = f"Can't {what}: {self._lock_reason()}"
        self.status.showMessage(msg, 15000)
        return msg

    def _edit_locked(self):
        """The current tab is a tab of a Document this window may not edit."""
        return self._lock_ro is not None and self.doc is not None and self._folder_tab(self.doc) is not None

    def _refuse_edit(self, doc=None):
        """True (with a note on the status bar) when `doc`, default the current tab, may not be edited now."""
        doc = doc or self.doc
        if self._lock_ro is None or doc is None or self._folder_tab(doc) is None:
            return False
        self.status.showMessage(f"Can't edit: {self._lock_reason()}", 8000)
        return True

    def _build_lock_banner(self):
        bar = QWidget()
        bar.setObjectName("lockBanner")
        bar.setStyleSheet("QWidget#lockBanner { background: #fff4dc; border-bottom: 1px solid #d5d9de; }"
                          "QWidget#lockBanner QLabel { background: transparent; color: #1f2328; }")
        h = QHBoxLayout(bar)
        h.setContentsMargins(12, 6, 12, 6)
        h.setSpacing(10)
        self.lock_label = QLabel()
        self.lock_label.setObjectName("lockBannerText")
        self.lock_label.setWordWrap(True)
        h.addWidget(self.lock_label, 1)
        self.lock_take_over = QToolButton()
        self.lock_take_over.setObjectName("outlineButton")
        self.lock_take_over.setText(tr("Take over"))
        self.lock_take_over.setToolTip(tr("Edit this Document here instead. The other program stops being able to save."))
        self.lock_take_over.clicked.connect(lambda _c=False: self.take_over_lock())
        h.addWidget(self.lock_take_over)
        bar.setVisible(False)
        self.lock_banner = bar
        return bar

    def _apply_lock_state(self):
        """Show or hide the banner and enable or disable the editing controls for the current tab."""
        banner = getattr(self, "lock_banner", None)
        if banner is None or getattr(self, "viewport", None) is None:
            return
        ro = self._edit_locked()
        banner.setVisible(self._lock_ro is not None and self.folder is not None
                          and self.main_stack.currentIndex() == 0)
        if self._lock_ro is not None:
            self.lock_label.setText(self._lock_reason() + " " + tr("Editing, saving and Versions are off."))
        self.tool_stack.setEnabled(not ro)
        for a in self._lock_actions:
            a.setEnabled(not ro)
        self._lock_plus.setEnabled(not ro)
        if self.is_asm:
            self.viewport.drag_handler = None if ro else self.asm

    def take_over_lock(self):
        """Ask, then take the Document's lock from whoever holds it. With nothing unsaved here the Document is read
        again from disk first-hand (the other program may have saved); with unsaved changes they stay as they are and
        a save here overwrites what the other program saved."""
        fd = self.folder
        if fd is None or self._lock_ro is None:
            return False
        who = self._holder_label(self._lock_ro["holder"])
        unsaved = fd.unsaved_tabs()
        text = (f"Take over “{fd.name}” from {who}?\n\n{who[:1].upper() + who[1:]} may still be editing it: whatever "
                "it has not saved is lost, and it cannot save again until it takes the Document back.")
        if unsaved:
            text += ("\n\nThis window has unsaved changes to " + ", ".join(f"“{n}”" for n in unsaved) +
                     ". They are kept, and saving them replaces what the other program saved.")
        if QMessageBox.question(self, APP_NAME, text, QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return False
        path = self._lock_path
        try:
            lock = doc_lock.take_over(path, self.LOCK_PROGRAM, self.LOCK_TIMEOUT)
        except OSError as e:
            QMessageBox.warning(self, APP_NAME, f"Could not take over the Document:\n{e}")
            return False
        self._lock_ro = None
        self._hold_lock(lock)
        if not unsaved:
            old = [t.doc for t in fd.tabs if t.doc is not None and self._tab_index(t.doc) >= 0]
            cur = self._folder_tab(self.doc)
            try:
                fd.reload()
            except (K.KernelError, OSError, ValueError) as e:
                QMessageBox.warning(self, APP_NAME, f"The Document is yours now, but reading it again failed:\n{e}")
            else:
                self._reload_document_tabs(old, cur.id if cur is not None else None)
        self._apply_lock_state()
        self._refresh_workspaces()
        self.status.showMessage(f"Editing “{fd.name}” here now", 6000)
        return True

    # ================================================================== Workspaces (git branches of the Document)
    def _build_workspace_switcher(self, layout):
        """The top-bar Document chip: the Document's name and current Workspace. Its menu switches Workspace, starts
        a new one from a version and merges another one in."""
        self.doc_label = _DocChip()
        self.doc_label.setObjectName("docChip")
        self.doc_label.setText(tr("Untitled document"))
        self.workspace_menu = QMenu(self.doc_label)
        self.workspace_actions = {}                 # Workspace name -> its checkable menu entry
        self.workspace_new = QAction(tr("New Workspace from a version…"), self)
        self.workspace_new.triggered.connect(lambda: self.new_workspace_dialog())
        self._build_merge_button()
        layout.addWidget(self.doc_label)

    def _refresh_workspaces(self):
        """Fill the Document chip and its menu from the open Document (a bare name, no menu, when there is none)."""
        fd = self.folder
        menu = self.workspace_menu
        menu.clear()
        self.workspace_actions = {}
        names, current = [], None
        problem = fd.git_problem() if fd is not None else None
        if fd is not None and problem is None:
            try:
                names, current = fd.workspaces(), fd.current_workspace()
            except K.KernelError as e:
                names, current, problem = [], None, str(e)
        if problem:
            menu.addAction(tr("Workspaces are unavailable: {problem}").format(problem=problem)).setEnabled(False)
        else:
            menu.addAction(tr("Workspaces")).setEnabled(False)
            for name in names:
                a = menu.addAction(name)
                a.setCheckable(True)
                a.setChecked(name == current)
                a.triggered.connect(lambda _=False, n=name: self._workspace_chosen(n))
                self.workspace_actions[name] = a
            menu.addSeparator()
            menu.addAction(self.workspace_new)
            menu.addAction(self.merge_action)
        self.workspace_new.setEnabled(fd is not None and problem is None and self._lock_ro is None)
        self.merge_action.setText(tr("Merge another Workspace into “{name}”…").format(name=current) if current
                                  else tr("Merge another Workspace…"))
        self.doc_label.set_workspace(current, menu if fd is not None else None)
        self._refresh_tab_document()                  # the open Document changed, so which tabs are its own did too
        if problem:
            self.doc_label.setToolTip(tr("Workspaces are unavailable: {problem}").format(problem=problem))
        else:
            self.doc_label.setToolTip(tr("Workspace: a line of work in this Document") if fd is not None else "")
        self._refresh_merge_ui()
        self._refresh_versions()

    def _note_git_problem(self, fd):
        """Tell the person, without a dialog, when a Document has no repository (git missing, or none in the folder)."""
        problem = fd.git_problem() if fd is not None else None
        if problem:
            self.status.showMessage(f"Versions and Workspaces are off for this Document: {problem}", 15000)

    def _workspace_chosen(self, name):
        if self.folder is None:
            return
        if name != self.doc_label.workspace():
            self.switch_workspace(name)
        # a click toggles the entry; put the ticks back on the Workspace that is current (the switch may have been cancelled)
        for n, a in self.workspace_actions.items():
            a.setChecked(n == self.doc_label.workspace())

    def _workspace_dirty_choice(self, what):
        """How to treat unsaved tabs before a Workspace change: "raise" (none to worry about), "discard", or None
        when the person cancelled (or chose Save and the save failed). Save is done here."""
        fd = self.folder
        unsaved = fd.unsaved_tabs()
        if not unsaved:
            return "raise"
        r = QMessageBox.question(self, APP_NAME, f"Save changes to {', '.join(f'“{n}”' for n in unsaved)} before "
                                 f"{what}?", QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
        if r == QMessageBox.Save:
            return "raise" if self._save_document() else None
        return "discard" if r == QMessageBox.Discard else None

    def _workspace_op(self, what, op):
        """Run a Workspace change (`op(dirty)` on the Document) behind the dirty guard, then reload the tabs."""
        fd = self.folder
        if self.lock_refusal("change Workspace", write=True):
            return False
        try:
            if fd is None:
                return False
            self._leave_modes()
            self.versions_ui.close_view()
            dirty = self._workspace_dirty_choice(what)
            if dirty is None:
                return False
            old = [t.doc for t in fd.tabs if t.doc is not None and self._tab_index(t.doc) >= 0]
            cur = self._folder_tab(self.doc)
            before = fd.current_workspace()
            try:
                op(dirty)
            except doc_folder.DirtyWorkspaceError as e:
                QMessageBox.warning(self, APP_NAME, str(e))
                return False
            except (K.KernelError, OSError) as e:
                QMessageBox.warning(self, APP_NAME, f"Couldn't change Workspace:\n{e}")
                return False
            if fd.current_workspace() != before:
                self._reload_document_tabs(old, cur.id if cur is not None else None)
                self.status.showMessage(f"Workspace: {fd.current_workspace()}", 5000)
            return True
        finally:
            self._refresh_workspaces()

    def _reload_document_tabs(self, old_docs, tab_id):
        """Replace every shown tab of the open Document with the freshly loaded ones, keeping the same tab current."""
        fd = self.folder
        if self.studio_engine is not None:
            self.studio_engine.live.reset(old_docs)      # close the old tabs' engine tabs: the Link graph starts again
        for doc in old_docs:
            self._drop_autosave(doc)
        self._note_document_tab(fd, tab_id)
        self._adopt_document(fd)
        for doc in old_docs:
            self._remove_tab_silently(doc)
        self._on_doc_changed()

    def switch_workspace(self, name):
        """Switch the open Document to Workspace `name`. Unsaved tabs bring up Save / Discard / Cancel first."""
        fd = self.folder
        if fd is None or name == fd.current_workspace():
            self._refresh_workspaces()
            return fd is not None
        return self._workspace_op(f"switching to Workspace “{name}”", lambda dirty: fd.switch_workspace(name, dirty))

    def create_workspace(self, name, version):
        """Start Workspace `name` from version `version` of the open Document and switch to it."""
        fd = self.folder
        if fd is None:
            return False
        return self._workspace_op(f"starting Workspace “{name}”",
                                  lambda dirty: fd.create_workspace(name, version, dirty=dirty))

    def new_workspace_dialog(self):
        """Ask for a version and a name, then create the Workspace."""
        fd = self.folder
        if fd is None or self.lock_refusal("start a Workspace", write=True):
            return False
        try:
            versions = fd.versions()
        except K.KernelError as e:
            QMessageBox.warning(self, APP_NAME, f"Workspaces are unavailable:\n{e}")
            return False
        if not versions:
            QMessageBox.information(self, APP_NAME, "A Workspace starts from a version. Create a version first.")
            return False
        labels = [v["name"] + (f" — {v['note']}" if v["note"] and v["note"] != v["name"] else "") for v in versions]
        label, ok = QInputDialog.getItem(self, APP_NAME, "Start from version:", labels, len(labels) - 1, False)
        if not ok:
            return False
        name, ok = QInputDialog.getText(self, APP_NAME, "Workspace name:")
        if not ok or not name.strip():
            return False
        return self.create_workspace(name.strip(), versions[labels.index(label)]["name"])

    # ================================================================== Versions (create, list, read-only view, link updates)
    def _build_versions_bar(self, layout):
        """Top-bar buttons next to the Workspace switcher; the dialogs and the read-only view live in versions_ui.py."""
        from .versions_ui import VersionsUI
        self.versions_ui = VersionsUI(self)
        self.versions_ui.build(layout)

    def _refresh_versions(self):
        """Recompute the Versions buttons and the update badge (on open, close, save and Workspace change)."""
        self.versions_ui.refresh()
        if self._lock_ro is not None and self.folder is not None:      # a read-only Document makes no Version
            self.versions_ui.create_btn.setEnabled(False)
            self.versions_ui.create_btn.setToolTip(tr("Unavailable: {why}").format(why=self._lock_reason()))
            self.versions_ui.updates_btn.setEnabled(False)

    def create_version_dialog(self):
        if self.lock_refusal("create a Version", write=True):
            return False
        return self.versions_ui.create_dialog()

    def versions_dialog(self):
        return self.versions_ui.list_dialog()

    def updates_dialog(self):
        if self.lock_refusal("update links", write=True):
            return None
        return self.versions_ui.updates_dialog()

    # ================================================================== Merge (another Workspace into this one)
    def _build_merge_button(self):
        """The Merge entry of the Document chip's menu."""
        self.merge_action = QAction(tr("Merge another Workspace…"), self)
        self.merge_action.triggered.connect(lambda: self.merge_dialog())
        self.merge_action.setVisible(False)
        self._show_document_warnings(None)

    def _refresh_merge_ui(self):
        """Show the Merge entry with a Document that has Workspaces, and the open Document's warnings."""
        fd = self.folder
        btn = getattr(self, "merge_action", None)
        if btn is not None:
            btn.setVisible(fd is not None)
            btn.setEnabled(fd is not None and not fd.read_only and fd.git_problem() is None and self._lock_ro is None)
        self._show_document_warnings(fd)

    def _show_document_warnings(self, fd):
        """Put the Document's warnings (found on open: dangling links, tab files missing from the manifest or the
        folder) in a label on the status bar; the tooltip lists them all. Hidden when there are none."""
        lab = getattr(self, "doc_warnings", None)
        if lab is None:
            lab = self.doc_warnings = QLabel()
            lab.setObjectName("documentWarnings")
            lab.setStyleSheet(f"color: {theme.ERROR}; padding: 0 6px;")
            lab.setMaximumWidth(720)
            self.statusBar().addPermanentWidget(lab)
        warns = getattr(fd, "warnings", None) or []
        if not warns:
            lab.clear()
            lab.setToolTip("")
            lab.setVisible(False)
            return
        lab.setText("⚠ " + (tr("{n} Document warnings:").format(n=len(warns)) if len(warns) > 1
                            else tr("1 Document warning:")) + " " +
                    "; ".join(w["message"] for w in warns))
        lab.setToolTip("\n".join(f"• {w['message']}" for w in warns))
        lab.setVisible(True)

    def merge_dialog(self):
        """Ask which Workspace to merge into the current one, then preview and merge it."""
        fd = self.folder
        if fd is None or self.lock_refusal("merge a Workspace", write=True):
            return False
        try:
            current = fd.current_workspace()
            names = [n for n in fd.workspaces() if n != current]
        except K.KernelError as e:
            QMessageBox.warning(self, APP_NAME, f"Merging is unavailable:\n{e}")
            return False
        if not names:
            QMessageBox.information(self, APP_NAME, "There is no other Workspace to merge. Make one with + Workspace.")
            return False
        name, ok = QInputDialog.getItem(self, APP_NAME, f"Merge into “{current}” from Workspace:", names, 0, False)
        if not ok:
            return False
        return self.merge_workspace(name)

    def merge_workspace(self, name, choose=None):
        """Merge Workspace `name` into the current one: preview it, let the person pick ours or theirs for each tab
        changed on both sides (the Merge button stays off while the merged tree has a problem such as a dangling
        link), then commit and reload the tabs. `choose(preview)` stands in for the dialog (tests): it makes the
        choices and returns True to merge."""
        from .. import doc_merge
        fd = self.folder
        if fd is None or self.lock_refusal("merge a Workspace", write=True):
            return False
        self._leave_modes()
        try:
            dirty = self._workspace_dirty_choice(f"merging Workspace “{name}”")
            if dirty is None:
                return False
            try:
                preview = fd.merge_preview(name, dirty)
            except (K.KernelError, OSError) as e:
                QMessageBox.warning(self, APP_NAME, f"Couldn't preview the merge:\n{e}")
                return False
            if preview.up_to_date:
                QMessageBox.information(self, APP_NAME, f"“{preview.ours}” already has everything in “{name}”.")
                return False
            if choose is not None:
                ok = choose(preview)
            else:
                ok = self._merge_preview_dialog(preview).exec() == QDialog.Accepted
            if not ok:
                return False
            old = [t.doc for t in fd.tabs if t.doc is not None and self._tab_index(t.doc) >= 0]
            cur = self._folder_tab(self.doc)
            try:
                fd.merge_workspace(name, preview.choices, dirty)
            except doc_merge.MergeRefused as e:
                QMessageBox.warning(self, APP_NAME, str(e))
                return False
            except (K.KernelError, OSError) as e:
                QMessageBox.warning(self, APP_NAME, f"Couldn't merge:\n{e}")
                return False
            self._reload_document_tabs(old, cur.id if cur is not None else None)
            self.status.showMessage(f"Merged Workspace “{name}” into “{preview.ours}”", 5000)
            return True
        finally:
            self._refresh_workspaces()

    def _merge_preview_dialog(self, preview):
        """The merge preview: tabs taken from one side, an ours / theirs choice per tab changed on both sides, and
        the problems that block the merge. Merge is enabled only when there are none."""
        from PySide6.QtWidgets import QButtonGroup, QDialogButtonBox, QGridLayout, QRadioButton
        p = preview
        dlg = QDialog(self)
        dlg.setWindowTitle(tr("Merge “{theirs}” into “{ours}”").format(theirs=p.theirs, ours=p.ours))
        v = QVBoxLayout(dlg)
        v.addWidget(QLabel(tr("Merge Workspace “{theirs}” into “{ours}”.").format(theirs=p.theirs, ours=p.ours)))
        if p.auto:
            side = {"ours": tr("from “{name}”").format(name=p.ours), "theirs": tr("from “{name}”").format(name=p.theirs),
                    "both": tr("from both")}
            v.addWidget(QLabel(tr("Taken without asking:") + "\n" + "\n".join(
                f"• {a['name']} — {a['detail']} ({side[a['side']]})" for a in p.auto)))
        dlg.radios = {}
        if p.conflicts:
            v.addWidget(QLabel(tr("Changed in both Workspaces — choose which to keep:")))
            grid = QGridLayout()
            for row, c in enumerate(p.conflicts):
                grid.addWidget(QLabel(f"{c.name}  ({c.detail})"), row, 0)
                group = QButtonGroup(dlg)
                for col, which, text in ((1, "ours", f"Keep “{p.ours}”"), (2, "theirs", f"Take “{p.theirs}”")):
                    rb = QRadioButton(text)
                    rb.setChecked(p.choices.get(c.key) == which)
                    group.addButton(rb)
                    grid.addWidget(rb, row, col)
                    rb.toggled.connect(lambda on, k=c.key, s=which: on and (p.choose(k, s), update()))
                    dlg.radios[(c.key, which)] = rb
            v.addLayout(grid)
        problems = QLabel()
        problems.setObjectName("mergeProblems")
        problems.setWordWrap(True)
        v.addWidget(problems)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        merge = buttons.button(QDialogButtonBox.Ok)
        merge.setText(tr("Merge"))
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        v.addWidget(buttons)

        def update():
            blocking = p.blocking
            problems.setStyleSheet(f"color: {theme.ERROR};" if blocking else "")
            problems.setText(tr("Can't merge yet:") + "\n" + "\n".join(f"• {b}" for b in blocking) if blocking
                             else tr("Ready to merge."))
            merge.setEnabled(p.clean)

        update()
        dlg.preview, dlg.problems_label, dlg.merge_button = p, problems, merge
        return dlg

    def _recover_document_tab(self, path, meta):
        """Put an autosaved Document tab back into its Document. False if the Document is gone (the caller then
        recovers it as a loose file)."""
        info = meta["document"]
        folder = info.get("path")
        if not folder or not doc_folder.FolderDocument.has_manifest_at(folder):
            return False
        if self.folder is None or self.folder.id != info.get("id"):
            self.open_document(folder)
            if self.folder is None or self.folder.id != info.get("id"):
                return False
        if self._lock_ro is not None:            # someone else holds the Document: recover the tab as a loose file
            return False
        kind = info.get("kind")
        if kind not in doc_folder.LOADERS:
            return False
        unbuilt = kind == "studio" and self._engine_takes_studios()      # built by the engine, not here (#64)
        doc = self.folder.recover_tab(kind, os.path.basename(path), info.get("tab"), os.path.dirname(path),
                                      build=not unbuilt)
        doc.name = info.get("tab_name") or meta.get("name") or doc.name
        doc.dirty = True
        old = None
        tab = self.folder.tab(info.get("tab"))
        if tab is None:
            tab = self.folder.adopt_tab(doc, kind, info.get("tab"), doc.name, info.get("file"))
        else:
            old, tab.doc = tab.doc, doc
            self.folder._attach(tab)
        doc.tab_id = tab.id
        self._add_tab(doc)
        if old is not None:
            self._remove_tab_silently(old)
        waits = unbuilt and not self._build_unless_engine_took(doc)
        self.folder.refresh_links(pending=[tab.id] if waits else ())
        return True

    # ================================================================== autosave & recovery
    @staticmethod
    def autosave_root():
        from PySide6.QtCore import QStandardPaths
        # a fixed location (not tied to the app name Qt was given) so every start finds the same folder;
        # FREESHAPE_AUTOSAVE_DIR moves it (the tests use their own, so they never touch yours)
        d = os.environ.get("FREESHAPE_AUTOSAVE_DIR")
        if d:
            os.makedirs(d, exist_ok=True)
            return d
        generic = QStandardPaths.writableLocation(QStandardPaths.GenericDataLocation)
        base = os.path.join(generic, "FreeShape") if generic else os.path.expanduser("~/.freeshape")
        d = os.path.join(base, "autosave")
        os.makedirs(d, exist_ok=True)
        return d

    @classmethod
    def autosave_dir(cls):
        """This running copy's own folder, so two FreeShape windows never touch each other's autosaves."""
        d = os.path.join(cls.autosave_root(), str(os.getpid()))
        os.makedirs(d, exist_ok=True)
        return d

    @staticmethod
    def _process_alive(pid):
        if pid == os.getpid():
            return True
        if sys.platform == "win32":
            import ctypes
            h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return False
            code = ctypes.c_ulong()
            ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
            ctypes.windll.kernel32.CloseHandle(h)
            return bool(ok) and code.value == 259                       # STILL_ACTIVE
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    def _orphaned_autosaves(self):
        """Autosave files left behind by FreeShape windows that are no longer running (i.e. crashed)."""
        root = self.autosave_root()
        out = []
        for name in os.listdir(root):
            full = os.path.join(root, name)
            if name.endswith(TK.extensions()) and os.path.isfile(full):
                out.append(full)                                          # older single-folder layout
            elif os.path.isdir(full) and name.isdigit() and not self._process_alive(int(name)):
                out += [os.path.join(full, f) for f in os.listdir(full) if f.endswith(TK.extensions())]
                docstore.sweep_side_blobs(full)            # blobs no autosave there names
                if not os.listdir(full):
                    try:
                        os.rmdir(full)
                    except OSError:
                        pass
        return sorted(out)

    def _autosave_path(self, doc):
        import re
        import uuid
        key = self._doc_key(doc)
        if key:                                          # a Document tab: one file per Document id + tab id
            doc._autosave_id = ".".join(re.sub(r"[^A-Za-z0-9_-]", "_", str(k)) for k in key)
        elif not getattr(doc, "_autosave_id", None):
            doc._autosave_id = uuid.uuid4().hex
        ext = (TK.find(doc.kind) or TK.get("studio")).ext
        return os.path.join(self.autosave_dir(), doc._autosave_id + ext)

    def autosave(self):
        import json, time
        for doc in list(self.docs.values()):
            if not (doc.dirty and self._has_content(doc)):
                continue
            if self._lock_ro is not None and self._folder_tab(doc) is not None:
                continue            # a read-only Document is not ours to write, not even to the autosave folder
            try:
                links.repair_links(self._resolver_for(doc), doc)
                if hasattr(doc, "write_blobs"):         # the blobs its data names go first (I4.9)
                    doc.write_blobs(store=self._autosave_blobs(doc))
                d = json.loads(doc.to_json())
                d["autosave"] = {"path": doc.path, "name": doc.name, "time": time.time()}
                tab = self._folder_tab(doc)
                if tab is not None:
                    d["autosave"]["document"] = {"id": self.folder.id, "name": self.folder.name,
                                                 "path": self.folder.path, "tab": tab.id, "kind": tab.kind,
                                                 "file": tab.file, "tab_name": tab.name}
                if tab is not None:
                    doc._autosave_id = self.folder.autosave_id(tab.id)
                    self.folder.autosave_tab(tab.id, tab.kind, json.dumps(d).encode("utf-8"),
                                             where=self.autosave_dir())
                    continue
                tmp = self._autosave_path(doc) + ".tmp"
                with open(tmp, "w") as fh:
                    json.dump(d, fh)
                os.replace(tmp, self._autosave_path(doc))
            except Exception:
                pass

    def _autosave_blobs(self, doc):
        """Where a doc's autosave keeps the blobs its data names, each written once: the store's side blobs for a
        Document tab (FolderDocument.autosave_blobs), `blobs/` beside the autosave file for a loose file -- the
        same folder for a Document in a folder. Recovery reads them there; dropping the autosave sweeps them."""
        if self._folder_tab(doc) is not None:
            return self.folder.autosave_blobs(self.autosave_dir())
        return docstore.NewBlobsOnly(blobstore.store_for(self._autosave_path(doc)))

    def _drop_autosave(self, doc):
        if doc is not None and getattr(doc, "_autosave_id", None):
            try:
                tab = self._folder_tab(doc)
                if tab is not None:
                    self.folder.drop_autosave(tab.id, tab.kind, where=self.autosave_dir())
                    return
                os.remove(self._autosave_path(doc))
                docstore.sweep_side_blobs(self.autosave_dir())
            except OSError:
                pass

    def offer_recovery(self):
        import json, time
        files = self._orphaned_autosaves()
        if not files:
            return
        names = []
        for f in files:
            try:
                with open(f) as fh:
                    meta = json.load(fh).get("autosave", {})
                where = meta.get("document")
                label = f"{meta.get('name', 'Untitled')}" + (
                    f" (tab “{where.get('tab_name')}” of Document “{where.get('name')}”)" if where else "")
                names.append(f"• {label}  —  saved {time.strftime('%d %b %H:%M', time.localtime(meta.get('time', 0)))}")
            except Exception:
                names.append("• (unreadable)")
        r = QMessageBox.question(
            self, APP_NAME, "FreeShape didn't close properly last time. Recover these unsaved documents?\n\n"
            + "\n".join(names), QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
        for f in files:
            if r == QMessageBox.Yes:
                try:
                    with open(f) as fh:
                        meta = json.load(fh).get("autosave", {})
                    if meta.get("document") and self._recover_document_tab(f, meta):
                        self.folder.discard_autosave(os.path.basename(f), os.path.dirname(f))
                        continue
                    kind = TK.kind_for_path(f)
                    unbuilt = kind in (None, "studio") and self._engine_takes_studios()     # built by the engine
                    doc = AssemblyDoc.load(f, resolver=self._resolve_source) if kind == "assembly" \
                        else DrawingDoc.load(f, resolver=self._resolve_drawing_source,
                                                      hlr_async=self.dwg.request_exact) if kind == "drawing" \
                        else TK.get(kind or "studio").load(f, **({"build": False} if unbuilt else {}))
                    doc_folder.hold_blobs(doc)                  # its blobs are beside `f`, removed below
                    doc.path = meta.get("path")
                    doc.name = (meta.get("name") or "Recovered") + " (recovered)"
                    doc.dirty = True
                    self._open_in_tab(doc)
                    if unbuilt:
                        self._build_unless_engine_took(doc)
                except Exception as e:
                    QMessageBox.warning(self, APP_NAME, f"Couldn't recover {os.path.basename(f)}:\n{e}")
            try:
                os.remove(f)
                folder = os.path.dirname(f)
                docstore.sweep_side_blobs(folder)
                if folder != self.autosave_root() and not os.listdir(folder):
                    os.rmdir(folder)
            except OSError:
                pass

    # ================================================================== section view
    def toggle_section(self, *_):
        if self.is_dwg and self.section_panel is None:
            return
        if self.section_panel is None:
            self.section_panel = SectionPanel(self)
            self._adapt_tree(self.section_panel)
            self.section_panel.closed.connect(self.toggle_section)
            chosen = None
            for pk in self.viewport.selection if self.is_asm else ():
                if pk.kind == "face":
                    shp = self.viewport.part_shapes.get(pk.key[0])
                    if shp is not None:
                        chosen = K.planar_face_plane(K.faces(shp)[pk.key[1]], outward=True)
                        if chosen is not None:
                            break
            for pk in self.viewport.selection if not self.is_asm else ():
                item = pick_to_item(self.viewport, pk, {"plane"}, getattr(self.doc, "state", None))
                if item:
                    try:
                        chosen = F.resolve_plane(self.doc.state, item[1])
                    except K.KernelError:
                        chosen = None
                    break
            if chosen is not None:
                self.section_panel.use_selection(chosen)
            else:
                self.section_panel._plane_changed()
            self.section_panel.place()
        else:
            self.section_panel.hide()
            self.section_panel.deleteLater()
            self.section_panel = None
            self.viewport.set_section(None)
        on = self.section_panel is not None
        for w_ in (self.act_section, self.btn_section, self.btn_asection):
            w_.blockSignals(True)
            w_.setChecked(on)
            w_.blockSignals(False)

    def toggle_studio_interference(self, on=None):
        """Open or close the Interference detection panel of a Part Studio (toolbar button and palette command)."""
        btn = self.btn_pinterf
        if on is None:
            on = self.studio_interf is None
        if not on:
            self.close_studio_interference()
            return
        if self.studio_interf is not None:
            return
        if self.mode != "idle" or self.is_asm or self.is_dwg or self.var_tabs.is_variables(self.doc):
            btn.setChecked(False)
            return
        from .interference_ui import InterferencePanel, StudioHost
        self.studio_interf = InterferencePanel(StudioHost(self))
        self.studio_interf.closed.connect(self.close_studio_interference)
        btn.setChecked(True)

    def close_studio_interference(self):
        p, self.studio_interf = self.studio_interf, None
        if p is not None:
            p.shutdown()
            p.hide()
            p.deleteLater()
        self.btn_pinterf.setChecked(False)

    # ================================================================== sheet metal
    def _flat_on(self, state, p):
        return getattr(self, "_flat_view", False) and p.id in getattr(state, "sheet", {})

    def flat_pattern_of(self, state, pid):
        """The flat pattern of a sheet metal part (cached while the part is unchanged)."""
        from .. import sheetmetal as SM
        part = state.parts[pid]
        cache = self.__dict__.setdefault("_flat_cache", {})
        hit = cache.get(pid)
        if hit is not None and hit[0] is part.shape:
            return hit[1]
        fp = SM.flat_pattern(part.shape, state.sheet[pid], state.named(pid))
        if len(cache) > 32:
            cache.clear()
        cache[pid] = (part.shape, fp)
        return fp

    def _flat_or_folded(self, state, p):
        if not self._flat_on(state, p):
            return p.shape
        try:
            return self.flat_pattern_of(state, p.id).solid()
        except Exception as e:
            self.status.showMessage(f"Couldn't unfold {p.name}: {e}", 6000)
            return p.shape

    # ------------------------------------------------------------------ simulation
    def toggle_simulation(self, kind=None):
        """Open the Simulation panel (in `kind`, "stress" or "heat", else as it was left), switch it to the other
        kind, or close it when it's already showing that kind."""
        if self.mode == "simulation" and self.sim_panel is not None:
            if kind is None or kind == self.sim_panel.kind:
                self.close_simulation()
            else:
                self.sim_panel.set_kind(kind)
            return
        if self.is_asm or self.is_dwg or self.doc is None:
            self._sync_sim_buttons()
            return
        if self.mode != "idle":
            self._leave_modes()
        try:
            import gmsh  # noqa: F401
            import skfem  # noqa: F401
        except ImportError:
            self._sync_sim_buttons()
            QMessageBox.information(self, APP_NAME, "Simulation needs the gmsh, scipy and scikit-fem packages, "
                                    "which this copy of FreeShape doesn't have.\n\npip install gmsh scipy scikit-fem")
            return
        from .simulation_ui import SimulationPanel
        self.mode = "simulation"
        self.viewport.feature_hl = self.viewport.feature_sel = None
        self.viewport.clear_selection()
        self.sim_panel = SimulationPanel(self)
        self._adapt_tree(self.sim_panel)
        self.sim_panel.closed.connect(self.close_simulation)
        self.viewport.pick_handler = self.sim_panel.handle_pick
        if kind is not None:
            self.sim_panel.set_kind(kind)
        self._sync_sim_buttons()
        self.measure.hide()

    def _sync_sim_buttons(self):
        """The Simulation toolbar button shows whether the panel is open."""
        self.btn_sim.setChecked(self.mode == "simulation" and self.sim_panel is not None)

    def close_simulation(self):
        panel, self.sim_panel = self.sim_panel, None
        if panel is not None:
            panel.shutdown()
            panel.hide()
            panel.deleteLater()
        if self.mode == "simulation":
            self.mode = "idle"
        vp = self.viewport
        vp.pick_handler = None
        vp.select_filter = None
        self._sync_sim_buttons()
        if self.doc is not None and not self.is_asm and not self.is_dwg:
            self._show_state(self.doc.state)
        vp.update()

    def toggle_flat(self, *_):
        self._flat_view = not getattr(self, "_flat_view", False)
        self.btn_flat.setChecked(self._flat_view)
        if self.is_asm or self.is_dwg:
            return
        if self.mode == "idle":
            self._show_state(self.doc.state)
        if self._flat_view and not getattr(self.doc.state, "sheet", None):
            self.status.showMessage("No sheet metal parts here yet — make one with Sheet metal first", 5000)
        else:
            self.status.showMessage("Showing sheet metal parts flat" if self._flat_view else
                                    "Showing parts folded", 3000)

    def nest_for_cutting(self):
        if self.is_asm or self.is_dwg or self.doc is None:
            return
        state = self.doc.state
        if not [i for i in getattr(state, "sheet", {}) if i in state.parts]:
            QMessageBox.information(self, APP_NAME, "There are no sheet metal parts to nest — make one with the Sheet "
                                    "metal tool first.")
            return
        from .nest_ui import NestDialog
        self._leave_modes()
        NestDialog(self, self.doc).exec()

    def export_flat_dxf(self, pid=None):
        from .. import sheetmetal as SM
        if self.is_asm or self.is_dwg:
            return
        state = self.doc.state
        ids = [i for i in getattr(state, "sheet", {}) if i in state.parts]
        if not ids:
            QMessageBox.information(self, APP_NAME, "There are no sheet metal parts — make one with the Sheet metal "
                                    "tool first.")
            return
        if pid is None:
            sel = [pk.key[0] for pk in self.viewport.selection if pk.kind in ("face", "edge", "part")]
            sel = [i for i in sel if i in ids]
            pid = sel[0] if sel else (ids[0] if len(ids) == 1 else None)
        if pid is None:
            names = [state.parts[i].name for i in ids]
            name, ok = QInputDialog.getItem(self, "Export flat pattern", "Which part?", names, 0, False)
            if not ok:
                return
            pid = ids[names.index(name)]
        part = state.parts[pid]
        from .export_dialog import DxfExportDialog
        opts = DxfExportDialog.ask(self, self.settings)
        if not opts:
            return
        path, _ = filedlg.getSaveFileName(self, "Export flat pattern", part.name.replace(" ", "_") + "_flat.dxf",
                                          "DXF (*.dxf)", kind="export", doc_path=self._doc_path())
        if not path:
            return
        if not path.lower().endswith(".dxf"):
            path += ".dxf"
        try:
            fp = self.flat_pattern_of(state, pid)
            _n, nb = SM.flat_dxf(fp, path, part.name, profile=opts["profile"])
            self.status.showMessage(f"Exported the flat pattern of {part.name} ({nb} bend line(s)): {path}", 8000)
        except Exception as e:
            QMessageBox.critical(self, APP_NAME, f"Couldn't export the flat pattern:\n{e}")

    # ------------------------------------------------------------------ DXF of sketches and flat faces
    DXF_PICK_KINDS = ("face", "region", "sketch_line")

    def dxf_sources(self, picks=None, sketches=()):
        """What a DXF export would write: [{"label", "kind": "sketch" | "face", "plane", "sketch" | "face"}] for
        the flat faces and the sketches among `picks` (the selection by default) and the sketch features
        `sketches`. A sketch is taken whole, once, however many of its lines or regions are picked.
        dxfexport.DxfExportError for a curved face."""
        from .. import dxfexport as DX
        state = self.doc.state
        out, seen = [], set()

        def add_sketch(fid):
            sr = state.sketches.get(fid)
            if sr is None or fid in seen:
                return
            seen.add(fid)
            f = self.doc.feature(fid)
            out.append({"label": f["name"] if f else str(fid), "kind": "sketch", "plane": sr.plane,
                        "sketch": sr.sketch})

        for pk in (self.viewport.selection if picks is None else picks):
            if pk.kind == "face":
                face = self._sub(pk)
                if face is None:
                    continue
                part = state.parts.get(pk.key[0])
                out.append({"label": f"{part.name if part else 'Part'} face", "kind": "face",
                            "plane": DX.face_plane(face), "face": face})
            elif pk.kind in ("region", "sketch_line"):
                add_sketch(pk.key[0])
        for fid in sketches:
            add_sketch(fid)
        return out

    def write_dxf(self, sources, path, profile=None, roles=None, construction=None):
        """Write `sources` (from dxf_sources) as one DXF, each where it is in the model, seen square-on to the
        first one. `roles` gives a role per source ("cut" by default); `construction` the role a sketch's
        construction lines get (None: left out). Returns {role: entities written}."""
        from .. import dxfexport as DX
        parts = []
        for i, src in enumerate(sources):
            role = roles[i] if roles and i < len(roles) else "cut"
            if src["kind"] == "sketch":
                g = DX.sketch_geometry(src["sketch"], role, construction)
            else:
                g = DX.face_geometry(src["face"], role, src["plane"])
            parts.append((g, src["plane"]))
        return DX.write(DX.combine(parts), path, profile)

    def export_dxf(self, picks=None, sketches=()):
        """Export the selected sketches and flat faces (or the given ones) as a DXF, asking for the profile and
        what each one is for."""
        from .. import dxfexport as DX
        from .export_dialog import DxfExportDialog
        if self.is_asm or self.is_dwg or self.doc is None:
            return
        try:
            sources = self.dxf_sources(picks, sketches)
        except DX.DxfExportError as e:
            QMessageBox.information(self, APP_NAME, str(e))
            return
        if not sources:
            QMessageBox.information(self, APP_NAME, "Select the sketches or flat faces to export first (click them "
                                    "in the model, or right-click one and choose Export DXF).")
            return
        opts = DxfExportDialog.ask(self, self.settings, [(s["label"], s["kind"]) for s in sources])
        if not opts:
            return
        name = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in sources[0]["label"]) or "export"
        path, _ = filedlg.getSaveFileName(self, "Export DXF", name + ".dxf", "DXF (*.dxf)", kind="export",
                                          doc_path=self._doc_path())
        if not path:
            return
        if not path.lower().endswith(".dxf"):
            path += ".dxf"
        try:
            counts = self.write_dxf(sources, path, opts["profile"], opts["roles"], opts["construction"])
        except (DX.DxfExportError, K.KernelError, OSError) as e:
            QMessageBox.critical(self, APP_NAME, f"Couldn't export the DXF:\n{e}")
            return
        what = ", ".join(f"{n} {DX.ROLE_LABELS[r].lower()}" for r, n in counts.items())
        self.status.showMessage(f"Exported DXF for {opts['profile'].name} ({what}): {path}", 8000)

    def _is_flat_face(self, pk):
        face = self._sub(pk)
        return face is not None and K.planar_face_plane(face) is not None

    def _dxf_picks(self, pk):
        """The picks an Export DXF on `pk` acts on: every face / sketch selected if pk is one of them, else pk."""
        sel = [p for p in self.viewport.selection if p.kind in self.DXF_PICK_KINDS]
        if pk in sel:
            return sel
        if pk.kind in ("region", "sketch_line") and any(p.kind != "face" and p.key[0] == pk.key[0] for p in sel):
            return sel
        return [pk]

    # ================================================================== undo / misc
    def undo(self):
        if self._refuse_edit():
            return
        if self.mode == "sketch":
            self._sk("undo")
        elif self.mode == "idle":
            self.doc.undo()

    def redo(self):
        if self._refuse_edit():
            return
        if self.mode == "sketch":
            self._sk("redo")
        elif self.mode == "idle":
            self.doc.redo()

    def _escape(self):
        if self.viewport.calibrating is not None:        # Calibrate Canvas (I12.4): Esc ends it, not the dialog
            self.viewport.calibrating.cancel()
            return
        if self.is_dwg:
            self.dwg.key(_FakeKey(Qt.Key_Escape))
            return
        if self.is_asm:
            self.asm.escape()
            return
        if self.mode == "sketch":
            if self.sketcher:
                self.sketcher.escape()
                self.viewport.status_text = self.sketcher.hint()
                self.viewport.update()
                self.viewport.setFocus()     # a closed value box leaves the focus nowhere: tool keys go dead
            return
        if self.mode == "dialog":
            self.cancel_dialog()
        elif self.mode == "idle":
            # everything selected goes in one press: the model and the feature and parts lists
            self.viewport.clear_selection()
            self.left.features.clearSelection()
            self.left.parts.clearSelection()

    def _delete_key(self):
        if self._refuse_edit():
            return
        if self.is_dwg:
            if self.dwg.selection:
                self.doc.delete(self.dwg.selection)
                self.dwg.selection = []
            return
        if self.mode == "sketch":
            self._sk("delete_selection")
            return
        if self.mode != "idle":
            return
        if self.is_asm:
            self.asm.delete_selected()
            return
        ids = self.left.features.selected_feature_ids()
        if ids:
            self._delete_features(ids)
            return
        pids = [pk.key[0] for pk in self.viewport.selection if pk.kind == "part"]
        if pids:
            self._delete_parts(pids)

    def _delete_parts(self, pids):
        """Open the Delete part dialog with these parts picked: a part is removed by a feature, not erased."""
        self.start_feature("delete_part", preselect=[Pick("part", (pid,)) for pid in pids])

    def _delete_features(self, ids):
        names = ", ".join(self.doc.feature(i)["name"] for i in ids)
        if len(ids) > 4:
            names = f"these {len(ids)} features"
        if QMessageBox.question(self, APP_NAME, f"Delete {names}?") == QMessageBox.Yes:
            self.doc.delete_features(ids)

    # ================================================================== tree interactions
    def _tree_reordered(self, ids, rollback, folders=None):
        if self._refuse_edit():
            self._populate_lists()
            return
        if self.mode != "idle":
            self._populate_lists()
            return
        folders = folders or {}
        order = {fid: i for i, fid in enumerate(ids)}
        new = sorted(self.doc.features, key=lambda f: order.get(f["id"], 1e9))
        moved_folders = any(f.get("folder") != folders[f["id"]] for f in new if f["id"] in folders)
        if [f["id"] for f in new] != [f["id"] for f in self.doc.features] or rollback != self.doc.active_count() \
                or moved_folders:
            self.doc.checkpoint()
            for f in new:
                if f["id"] in folders:
                    if folders[f["id"]]:
                        f["folder"] = folders[f["id"]]
                    else:
                        f.pop("folder", None)
            self.doc.features = new
            self.doc.set_rollback(rollback if rollback < len(new) else None)
            self.doc.rebuild()
        else:
            self._populate_lists()

    # ------------------------------------------------------------------ feature-list folders
    def _toggle_folder(self, fo):
        info = self.doc.folders.get(fo) if self.doc is not None else None
        if info is not None:
            self.doc.set_folder_open(fo, not info.get("open", True))

    def _new_folder(self, ids):
        if self._refuse_edit():
            return
        if self.doc is None or self.is_asm or self.is_dwg or self.mode != "idle":
            return
        if not ids:
            self.status.showMessage("Select the features to put in a folder first (Shift- or Ctrl-click to "
                                    "select several), then click New folder.", 8000)
            return
        try:
            fo = self.doc.make_folder(ids)
        except ValueError as e:
            QMessageBox.information(self, APP_NAME, str(e))
            return
        self._rename_folder(fo, first=True)

    def _rename_folder(self, fo, first=False):
        if self._refuse_edit():
            return
        info = self.doc.folders.get(fo)
        if info is None:
            return
        name, ok = QInputDialog.getText(self, "Name folder" if first else "Rename folder", "Name:",
                                        text=info["name"])
        if ok and name.strip() and name.strip() != info["name"]:
            if first:                    # naming a new folder is part of making it: one undo step
                info["name"] = name.strip()
                self.doc.notify()
            else:
                self.doc.rename_folder(fo, name.strip())

    def _remove_from_folder(self, ids):
        try:
            self.doc.remove_from_folder(ids)
        except ValueError as e:
            QMessageBox.information(self, APP_NAME, str(e))

    def _folder_context(self, fo, gpos):
        info = self.doc.folders.get(fo)
        if info is None or self.mode != "idle":
            return
        members = self.doc.folder_members(fo)
        m = QMenu(self)
        m.addAction(tr("Collapse") if info.get("open", True) else tr("Expand"), lambda: self._toggle_folder(fo))
        m.addAction(tr("Rename…"), lambda: self._rename_folder(fo))
        m.addSeparator()
        all_sup = all((self.doc.feature(i) or {}).get("suppressed") for i in members)
        m.addAction(tr("Unsuppress all") if all_sup else tr("Suppress all"),
                    lambda: self.doc.set_folder_suppressed(fo, not all_sup))
        m.addAction(tr("Ungroup (keep the features)"), lambda: self.doc.ungroup_folder(fo))
        m.addSeparator()
        m.addAction(tr("Delete folder and its {n} feature(s)").format(n=len(members)), lambda: self._delete_features(members))
        m.exec(gpos)

    # ------------------------------------------------------------------ feature-list highlighting (like Onshape)
    def _std_plane_shown(self, name):
        return self.doc is not None and name not in self.doc.hidden_features

    def _feature_hovered(self, fid):
        self._hl_hover = fid
        vp = self.viewport
        # a default plane hovered in the list lights up in the view just as when the mouse is over it there
        mine = getattr(self, "_list_plane_hover", None)
        if mine is not None and vp.hover == mine:
            vp.hover = None
        self._list_plane_hover = None
        if fid and str(fid).startswith("std:") and self._std_plane_shown(fid[4:]):
            self._list_plane_hover = vp.hover = Pick("plane", ("std", fid[4:]))
        self._update_feature_hl()

    def _update_feature_hl(self):
        """Show what the features made: the ones selected in the list exactly as selected faces are drawn (as in
        Onshape), the one under the mouse tinted (its faces, or a sketch's curves)."""
        vp = self.viewport
        if self.is_asm or self.mode != "idle":
            if vp.feature_hl is not None or vp.feature_sel is not None:
                vp.feature_hl = vp.feature_sel = None
                vp.update()
            return

        def geometry(fids):
            faces, polys = {}, []
            for fid in fids:
                try:
                    f_, p_ = self._feature_geometry(fid)
                except Exception:
                    continue
                for pid, fis in f_.items():
                    faces.setdefault(pid, set()).update(fis)
                polys += p_
            return faces, polys
        sel = list(self.left.features.selected_feature_ids())
        faces, polys = geometry(sel)
        vp.feature_sel = {"faces": faces, "polys": polys} if (faces or polys) else None
        hover = [self._hl_hover] if self._hl_hover and self._hl_hover not in sel else []
        faces, polys = geometry(hover)
        edges = {}
        many = sum(len(v) for v in faces.values()) > 3000      # huge imports: tint the faces, skip outlines
        for pid, fis in ({} if many else faces).items():
            shp = vp.part_shapes.get(pid)
            if shp is not None:
                edges[pid] = K.face_edge_indices(shp, fis)
        for pid, eis in self._error_hl_edges().items():       # where a failed fillet failed (edges only)
            edges.setdefault(pid, set()).update(eis)
        vp.feature_hl = {"faces": faces, "edges": edges, "polys": polys} if (faces or polys or edges) else None
        vp.triads = self._connector_triads(getattr(self.doc, "state", None))
        vp.update()

    def error_hl_refs(self):
        """The references (edges and vertices) where the features now in error failed, e.g. a fillet's failing
        contour: [] when no feature has failed there. Cleared when the feature is fixed, because the list is read
        from the Document's current errors."""
        doc = getattr(self, "doc", None)
        if doc is None or self.is_asm or self.is_dwg:
            return []
        refs = getattr(doc, "error_refs", None) or {}
        return [r for fid in getattr(doc, "errors", {}) for r in refs.get(fid, ())]

    def _error_hl_edges(self):
        """{part id: {edge index}} in the viewport's shapes for the edge references of `error_hl_refs`."""
        out = {}
        for r in self.error_hl_refs():
            if r.get("kind") != "edge" or r.get("part") not in self.viewport.part_shapes:
                continue
            for i, e in enumerate(K.edges(self.viewport.part_shapes[r["part"]])):
                info = K.edge_info(e)
                if info["type"] == r["type"] and np.linalg.norm(np.asarray(info["c"]) - np.asarray(r["c"])) < 1e-6 \
                        and abs(info["len"] - r["len"]) < 1e-6:
                    out.setdefault(r["part"], set()).add(i)
        return out
    def _feature_of_pick(self, pk):
        """The feature that made what's picked in the view — a face, an edge, a part, a sketch's curve or area, a
        plane — or None. A face belongs to the last feature that made or remade it; an edge to the last feature
        that made either face it borders (so a fillet's edge is the fillet's)."""
        doc = self.doc
        kind = pk.kind
        if kind in ("region", "sketch_line", "sketch_point"):
            return pk.key[0]
        if kind == "plane":                              # a plane feature, or a default plane ("std:Front")
            return pk.key[1] if pk.key[0] == "plane" else f"std:{pk.key[1]}"
        if kind not in ("face", "edge", "part", "vertex"):
            return None
        pid = pk.key[0]
        if kind == "part":
            fid = str(pid).split(":", 1)[0]
            return fid if doc.feature(fid) is not None else None
        shape = self.viewport.part_shapes.get(pid)
        if shape is None:
            return None
        if kind == "face":
            wanted = {pk.key[1]}
        elif kind == "edge":
            edge = K.edges(shape)[pk.key[1]]
            all_faces = K.faces(shape)
            wanted = {i for i, f in enumerate(all_faces)
                      if any(f.IsSame(g) for g in K._faces_at_edge(shape, edge))}
        else:
            return None
        found = None
        for f in doc.features[:doc.active_count()]:
            if f.get("suppressed") or f["type"] in ("sketch", "plane", "variable", "measure_value"):
                continue
            hist = getattr(doc.state, "history", {}).get(f["id"])     # (none in an engine-built state)
            if hist is not None:                         # skip features that left the picked part alone
                base = str(pid).split(".")[0]
                a = hist[1].parts.get(pid) or hist[1].parts.get(base)
                b = hist[0].parts.get(pid) or hist[0].parts.get(base)
                if a is None or (b is not None and a.shape.IsSame(b.shape)):
                    continue
            try:
                faces, _p = self._feature_geometry(f["id"])
            except Exception:
                continue
            if wanted & set(faces.get(pid, ())):
                found = f["id"]                          # the last one wins
        return found

    def _feature_geometry(self, fid):
        """(faces by part in the model shown now, world polylines) for one feature — cached per model state."""
        doc = self.doc
        key = (fid, id(doc.state), doc.active_count(), tuple(getattr(doc, "plane_sizes", {}).get(fid, ())))
        hit = self._hl_cache.get(key)
        if hit is not None:
            return hit
        if len(self._hl_cache) > 200:
            self._hl_cache.clear()
        faces, polys = {}, []
        if fid == "origin" or str(fid).startswith("std:"):
            h = self.viewport.plane_half()
            if fid == "origin":                         # a small ring round the origin in each default plane
                r = h * 0.06
                a = np.linspace(0, 2 * np.pi, 33)
                for name in ("Top", "Front", "Right"):
                    pl = K.std_plane(name)
                    polys.append(np.array([pl.to_world(r * np.cos(t), r * np.sin(t)) for t in a]))
            elif self._std_plane_shown(fid[4:]):
                pass                                    # shown: it lights up like a hovered plane (above)
            else:                                       # hidden: just its outline
                pl = K.std_plane(fid[4:])
                cs = plane_corners(doc.plane_rect(("std", fid[4:]), h))
                polys.append(np.array([pl.to_world(u, v) for u, v in cs + cs[:1]]))
            return faces, polys                          # (not cached: it depends on the plane being shown)
        f = doc.feature(fid)
        idx = doc.feature_index(fid)
        if f is None or f.get("suppressed") or idx is None or idx >= doc.active_count():
            pass
        elif f["type"] == "sketch":
            sr = doc.state.sketches.get(fid)
            if sr is not None:
                for eid, e in sr.sketch.entities.items():
                    if e["type"] == "point":
                        continue
                    for poly in sr.sketch.polylines(eid, 48):
                        polys.append(np.array([sr.plane.to_world(u, v) for u, v in poly]))
        elif f["type"] == "plane":
            pl = doc.state.planes.get(fid)
            if pl is not None:
                h = self.viewport.plane_half() * 0.6
                cs = plane_corners(doc.plane_rect(("plane", fid), h))
                polys.append(np.array([pl.to_world(u, v) for u, v in cs + cs[:1]]))
        elif f["type"] == "axis":
            ax = doc.state.axes.get(fid)
            if ax is not None:
                polys.append(np.array(self.viewport.axis_ends(ax["o"], ax["d"], ax.get("span"))))
        elif f["type"] == "mate_connector":
            pass                              # its triad is drawn by _connector_triads
        elif f["type"] not in ("variable", "measure_value"):
            # the model state already holds every feature's before/after pair: no replay needed (an engine-built
            # state may have none: then replay)
            hist = getattr(doc.state, "history", {}).get(fid)
            before, after = hist if hist is not None else (doc.state_before(idx), doc.state_before(idx + 1))
            new = F.feature_new_faces(before, after)
            faces = F.map_faces_to(after, new, doc.state) if idx + 1 < doc.active_count() else new
            faces = {pid: fis for pid, fis in faces.items() if pid not in doc.hidden_parts}
        self._hl_cache[key] = (faces, polys)
        return faces, polys

    def _tree_plane_clicked(self, key):
        """A plane clicked in the feature list acts like clicking it in the graphics area."""
        kind, ident = key.split(":", 1)
        if kind == "std":
            pick = Pick("plane", ("std", ident))
        else:
            f = self.doc.feature(ident)
            if f is not None and self._tree_feature_to_dialog(ident):
                return
            if f is not None and f["type"] == "sketch" and self._tree_sketch_to_dialog(ident):
                return
            if f is not None and f["type"] == "axis" and ident in self.doc.state.axes:
                pick = Pick("axis", (ident,))
            elif f is None or f["type"] != "plane" or ident not in self.doc.state.planes:
                return
            else:
                pick = Pick("plane", ("plane", ident))
        if self.mode == "idle":
            # as in Onshape, a click in the list adds the plane to what's picked (or takes it out again)
            row_selected = any(it.data(ROLE_KIND) in ("std_plane", "feature") and
                               it.data(ROLE_ID) == ident and it.isSelected()
                               for it in self.left.features.selectedItems())
            others = [pk for pk in self.viewport.selection if pk != pick]
            self.viewport.set_selection(others + [pick] if row_selected else others)
        elif self.viewport.pick_handler is not None:
            # an open dialog (e.g. a new sketch waiting for its plane) takes the plane
            self.viewport.pick_handler(pick)

    def _tree_feature_to_dialog(self, fid):
        """A feature clicked in the list while a dialog wants features (feature pattern / mirror): add it, or
        take it out again. Returns True if the click was used."""
        d = self.dialog
        fld = getattr(d, "active_field", None) if d is not None else None
        if fld is None or "feature" not in fld.want or self.mode != "dialog":
            return False
        if fid == d.feature.get("id"):
            return True
        idx = self.doc.feature_index(fid)
        if idx is None or idx >= d.index:
            self.status.showMessage("Pick a feature from above this one in the list.", 6000)
            return True
        fld.toggle(("feature", fid))
        return True

    def _tree_sketch_to_dialog(self, fid):
        """A sketch clicked in the feature list while a feature dialog wants sketch areas (Extrude, Loft …): use the
        sketch's closed areas, like Onshape. A loft profile is one area, so for Loft the sketch's biggest area (its
        outline, with any holes in it) is used. Returns True if the click was used."""
        d = self.dialog
        fld = getattr(d, "active_field", None) if d is not None else None
        if fld is not None and "sketch" in fld.want and self.mode == "dialog":
            # a Frame's path: the sketch as one pick — the frame follows all of its curves, as they are after edits
            if fid not in d.base_state.sketches:
                self.status.showMessage("Pick a sketch from above this feature in the list.", 6000)
            else:
                fld.toggle(("sketch", fid))
            return True
        if fld is None or "region" not in fld.want:
            return False
        sr = self.doc.state.sketches.get(fid)
        if sr is None or not sr.regions:
            self.status.showMessage("That sketch isn't a closed shape, so it has no area to use. Close its outline "
                                    "(the inside turns blue) and pick it again.", 8000)
            return True
        idx = list(range(len(sr.regions)))
        if d.feature.get("type") == "loft" and len(idx) > 1:
            idx = [max(idx, key=lambda i: K.face_info(sr.regions[i]).get("area", 0.0))]
        for i in idx:
            item = ("region", F.region_ref(sr, fid, sr.regions[i]))
            if not any(ex[0] == "region" and ex[1].get("sketch") == fid and ex[1] == item[1] for ex in fld.items):
                fld.toggle(item)
        return True

    def _sketch_curves_to_dialog(self, fid, eids):
        """Revolve / Sweep started from inside a sketch with curves picked (#121), as in Onshape: one straight line
        goes in the axis box; curves that join end to end into one path go in the path box. Anything else: nothing
        (the dialog asks for it, as before). The areas next to the axis line still go in as the profile."""
        d = self.dialog
        sr = d.base_state.sketches.get(fid) if d is not None else None
        if sr is None or any(e not in sr.sketch.entities for e in eids):
            return False
        ents = sr.sketch.entities
        if d.ftype == "revolve":
            fld = d.fields.get("axis_sel")
            if fld is None or len(eids) != 1 or ents[eids[0]].get("type") != "line":
                return False
            fld.toggle(("axis", {"kind": "sketch_line", "sketch": fid, "line": eids[0]}))
            return True
        if d.ftype == "sweep":
            fld = d.fields.get("path")
            if fld is None or not self._one_sketch_path(sr.sketch, eids):
                return False
            fld.toggle(("path", {"kind": "sketch_chain", "sketch": fid, "entity": eids[0], "only": list(eids)}))
            return True
        return False

    @staticmethod
    def _one_sketch_path(sk, eids):
        """Do these sketch curves join end to end into one path (open or closed, no branches)? A closed curve on its
        own (circle, ellipse, closed spline) is one too."""
        from .. import sketch_ops
        eids = list(dict.fromkeys(eids))
        ends = {e: sketch_ops._ends(sk.entities[e]) for e in eids}
        if len(eids) == 1:
            return True
        if any(v is None for v in ends.values()):
            return False
        # the sweep follows the chain the first curve is in (through points where just two curves meet): it must take
        # in every curve picked, in one unbroken run
        chain, closed = sketch_ops._chain(sk, eids[0], splines=True)
        order = [k for k, _ in chain]
        if not set(eids) <= set(order):
            return False
        picked = [k in set(eids) for k in order]
        if all(picked):
            return True
        starts = sum(1 for i, p in enumerate(picked) if p and not (picked[i - 1] if (i or closed) else False))
        return starts == 1

    def _sketch_areas_to_dialog(self, fid, points):
        """Put the areas of sketch fid that contain these points (world) into the dialog's box for sketch areas:
        the areas picked inside the sketch before Extrude / Revolve / Sweep (#121). False if none of them was
        found (then all the sketch's areas are used, as before)."""
        from OCP.BRepClass import BRepClass_FaceClassifier
        from OCP.TopAbs import TopAbs_IN
        from OCP.gp import gp_Pnt
        d = self.dialog
        fld = getattr(d, "active_field", None) if d is not None else None
        sr = self.doc.state.sketches.get(fid)
        if fld is None or "region" not in fld.want or sr is None or not sr.regions:
            return False
        found = []
        for q in points:
            p = gp_Pnt(*(float(v) for v in q))
            for i, face in enumerate(sr.regions):
                try:
                    inside = BRepClass_FaceClassifier(face, p, 1e-6).State() == TopAbs_IN
                except Exception:
                    inside = False
                if inside and i not in found:
                    found.append(i)
                    break
        for i in found:
            item = ("region", F.region_ref(sr, fid, sr.regions[i]))
            if not any(ex[0] == "region" and ex[1] == item[1] for ex in fld.items):
                fld.toggle(item)
        return bool(found)

    def _tree_eye(self, key):
        """The eye in the feature list: show / hide a sketch or plane."""
        _kind, fid = key.split(":", 1)
        if self.doc is not None and hasattr(self.doc, "toggle_feature_hidden"):
            self.doc.toggle_feature_hidden(fid)

    def _tree_context(self, key, gpos):
        kind, fid = key.split(":", 1)
        if kind == "folder":
            self._folder_context(fid, gpos)
            return
        m = QMenu(self)
        if kind == "origin":
            if self.mode == "idle":
                self._add_origin_connector_action(m)
                m.exec(gpos)
            return
        if kind == "std_plane":
            m.addAction(tr("New sketch"), lambda: (self.viewport.set_selection([Pick("plane", ("std", fid))]),
                                               self.start_sketch()))
            m.addAction(tr("Normal to"), lambda: self.viewport.normal_to(K.std_plane(fid)))
            m.addAction(tr("Show") if fid in self.doc.hidden_features else tr("Hide"),
                        lambda: self.doc.toggle_feature_hidden(fid))
            m.exec(gpos)
            return
        f = self.doc.feature(fid)
        if f is None or self.mode != "idle":
            return
        m.addAction(tr("Edit…"), lambda: self.edit_feature(fid))
        if f["type"] == "cut_list":
            m.addAction(tr("Open table"), lambda: self.show_cut_list(fid))
        m.addAction(tr("Rename…"), lambda: self._rename_feature(fid))
        sel_ids = self.left.features.selected_feature_ids()
        copy_ids = sel_ids if fid in sel_ids else [fid]
        m.addAction((tr("Copy {n} features").format(n=len(copy_ids)) if len(copy_ids) > 1 else tr("Copy")) + "\tCtrl+C",
                    lambda: self.copy_features(copy_ids))
        if self._clipboard_features() is not None:
            idx_after = self.doc.feature_index(fid) + 1
            m.addAction(tr("Paste after this") + "\tCtrl+V", lambda: self.paste_features(index=idx_after))
        if f["type"] == "context":
            m.addAction(tr("Update context"), lambda: self.update_context(fid))
            self._add_context_hide_action(m, fid)
        if f["type"] in ("sketch", "plane", "axis", "canvas"):
            sel = [i for i in self.left.features.selected_feature_ids()
                   if (self.doc.feature(i) or {}).get("type") in ("sketch", "plane", "axis", "canvas")]
            vis = sel if fid in sel and len(sel) > 1 else [fid]
            hide = any(i not in self.doc.hidden_features for i in vis)
            if len(vis) > 1:
                text = (tr("Hide {n} items") if hide else tr("Show {n} items")).format(n=len(vis))
            else:
                text = tr("Hide") if hide else tr("Show")
            m.addAction(text, lambda: self.doc.set_features_hidden(vis, hide))
        if f["type"] == "plane":
            m.addAction(tr("New sketch on plane"), lambda: (self.viewport.set_selection([Pick("plane", ("plane", fid))]),
                                                        self.start_sketch()))
        if f["type"] == "sketch" and fid in self.doc.state.sketches:
            sks = [i for i in self.left.features.selected_feature_ids()
                   if (self.doc.feature(i) or {}).get("type") == "sketch" and i in self.doc.state.sketches]
            sks = sks if fid in sks else [fid]
            m.addAction(icon("dxf", 16), tr("Export {n} sketches as DXF…").format(n=len(sks)) if len(sks) > 1 else tr("Export DXF…"),
                        lambda: self.export_dxf([], sks))
        m.addSeparator()
        m.addAction(tr("Unsuppress") if f.get("suppressed") else tr("Suppress"),
                    lambda: self.doc.set_suppressed(fid, not f.get("suppressed")))
        idx = self.doc.feature_index(fid)
        m.addAction(tr("Roll to here"), lambda: (self.doc.checkpoint(), self.doc.set_rollback(idx + 1)))
        if self.doc.rollback is not None:
            m.addAction(tr("Roll to end"), lambda: (self.doc.checkpoint(), self.doc.set_rollback(None)))
        m.addSeparator()
        ids = self.left.features.selected_feature_ids() or [fid]
        if fid not in ids:
            ids = [fid]
        many = len(ids) > 1
        m.addAction(icon("new_folder", 16), tr("Add {n} features to new folder").format(n=len(ids)) if many
                    else tr("Add to new folder"), lambda: self._new_folder(ids))
        if any((self.doc.feature(i) or {}).get("folder") for i in ids):
            m.addAction(tr("Remove {n} features from folder").format(n=len(ids)) if many
                        else tr("Remove from folder"), lambda: self._remove_from_folder(ids))
        m.addSeparator()
        m.addAction(tr("Delete"), lambda: self._delete_features(ids))
        err = self.doc.errors.get(fid)
        if err:
            m.addSeparator()
            a = m.addAction("⚠ " + err)
            a.setEnabled(False)
        m.exec(gpos)

    # ------------------------------------------------------------------ Context features (ADR 0004)
    def _context_status_of(self, fid):
        """context_status of Context feature `fid` of the current studio, or None outside a Document."""
        tab = self._folder_tab(self.doc)
        if tab is None:
            return None
        try:
            return self.folder.context_status(tab.id, fid)
        except K.KernelError:
            return None

    def _refresh_context_bar(self):
        bar = getattr(self, "context_bar", None)
        if bar is not None and getattr(self, "left", None) is not None:
            bar.refresh()

    def update_context(self, fid=None):
        """Recapture a Context feature of the current studio from its Assembly (one undoable edit). Acts on `fid`,
        else the selected Context row, else the studio's only Context feature."""
        if self._refuse_edit():
            return
        tab = self._folder_tab(self.doc)
        if self.is_asm or self.is_dwg or tab is None:
            return
        ctxs = [f["id"] for f in self.doc.features if f["type"] == "context"]
        if fid is None:
            sel = [i for i in self.left.features.selected_feature_ids() if i in ctxs]
            fid = sel[0] if sel else (ctxs[0] if len(ctxs) == 1 else None)
        if fid is None:
            self.status.showMessage("Select a Context feature to update", 5000)
            return
        try:
            self.rename_session_parts(self.doc, self.folder.update_context(tab.id, fid))
        except K.KernelError as e:
            self.status.showMessage(str(e), 6000)
        self._populate_lists()              # the row's status text

    def rename_session_parts(self, doc, ids):
        """Rename, by the map `ids` (old part id -> new), the parts of `doc` made transparent this session (Shift+T):
        Update context converting an old Context's body ids (I6.2) keeps them see-through under their new ids."""
        from ..features import renamed_part_id
        cur = self._transparent.get(doc)
        if not ids or not cur:
            return
        new = {renamed_part_id(pid, ids) for pid in cur}
        cur.clear()
        cur.update(new)
        if doc is self.doc:
            self.viewport.set_transparent(cur | self.tool_transparent)

    def _add_origin_connector_action(self, m):
        a = m.addAction(tr("Mate connector at origin"), self.mate_connector_at_origin)
        a.setObjectName("mate_connector_at_origin")
        return a

    def mate_connector_at_origin(self):
        """Open the Mate connector dialog with the origin preselected and an Owner part row."""
        self.start_feature("mate_connector")
        if self.mode == "dialog" and self.dialog is not None and self.dialog.ftype == "mate_connector":
            self.dialog.use_origin()

    def _rename_feature(self, fid):
        if self._refuse_edit():
            return
        f = self.doc.feature(fid)
        name, ok = QInputDialog.getText(self, "Rename feature", "Name:", text=f["name"])
        if ok and name.strip():
            self.doc.rename_feature(fid, name.strip())

    # ================================================================== parts interactions
    def _part_clicked(self, pid, _):
        # (idle: the parts list's selection is the view's — see _parts_list_selection)
        if self.mode == "dialog" and self.dialog:
            base = getattr(self.dialog, "base_state", None)
            if base is not None and pid not in base.parts:
                # a part the open feature makes (the list shows them, #98): it isn't there before the feature, so
                # it can't be picked into it, as in the view (#109)
                self.status.showMessage("That part is made by this feature, so it can't be picked for it", 5000)
                return
            self.dialog.handle_pick(Pick("part", (pid,)))

    def _list_space(self):
        """Space in the feature or parts list does what it does in the view: deselects everything."""
        if self.mode == "sketch" and self.viewport.sketcher:
            self.viewport.sketcher.selection = []
            self.viewport.sketcher.cons_picks = []
            self.viewport.update()
            return
        self.viewport.clear_selection()
        if self.mode == "dialog" and hasattr(self.dialog, "clear_active"):
            self.dialog.clear_active()

    def _parts_list_selection(self):
        """The parts list and the view pick the same parts, as in Onshape: a click in the list adds the part to (or
        takes it out of) the view's selection; other picks — faces, edges, planes — stay picked."""
        if self.mode != "idle" or self.is_dwg or self.is_asm:
            return
        pids = self.left.parts.selected_part_ids()
        keep = [pk for pk in self.viewport.selection if pk.kind != "part"]
        self.viewport.set_selection(keep + [Pick("part", (pid,)) for pid in pids])

    def _part_context(self, pid, gpos):
        p = self.doc.state.parts.get(pid)
        if p is None:
            return
        m = QMenu(self)
        ids = self._menu_parts(pid, self.left.parts.selected_part_ids())
        if len(ids) > 1:
            # several parts selected and one of them right-clicked: the menu acts on all of them, like Onshape
            self._add_hide_actions(m, ids)
            m.addAction(tr("Isolate {n} parts").format(n=len(ids)), lambda: self._isolate(ids))
            m.addAction(tr("Auto colour {n} parts").format(n=len(ids)), lambda: self._auto_color(ids))
            m.addAction(tr("Check interference"), lambda: self.check_interference(ids))
            m.addSeparator()
            m.addAction(tr("Export {n} parts as STEP…").format(n=len(ids)), lambda: self.export(ids, "step"))
            m.addAction(tr("Export {n} parts as STL…").format(n=len(ids)), lambda: self.export(ids, "stl"))
            m.addAction(tr("Export {n} parts as BREP…").format(n=len(ids)), lambda: self.export(ids, "brep"))
            m.exec(gpos)
            return
        m.addAction(tr("Rename…"), lambda: self._rename_part(pid))
        m.addAction(tr("Change colour…"), lambda: self._recolor_part(pid))
        m.addAction(tr("Material…"), lambda: self._set_part_material(pid))
        m.addAction(tr("Show") if pid in self.doc.hidden_parts else tr("Hide"), lambda: self.doc.toggle_part_hidden(pid))
        m.addAction(tr("Isolate"), lambda: self._isolate(pid))
        m.addSeparator()
        m.addAction(tr("Mass properties"), lambda: self._mass_props(pid))
        m.addAction(tr("Shape info…"), lambda: self._shape_info(pid))
        if F.is_compound_part(self.doc.state.parts.get(pid)):
            m.addAction(icon("explode_part", 16), tr("Explode into solids"), lambda: self._explode_part(pid))
        m.addAction(icon("drawing", 16), tr("Create drawing…"), lambda: self.new_drawing(
            self.studio_link(self.doc, pid)))
        if pid in getattr(self.doc.state, "sheet", {}):
            m.addAction(icon("flat_dxf", 16), tr("Export flat pattern (DXF)…"), lambda: self.export_flat_dxf(pid))
            m.addAction(icon("nest", 16), tr("Nest for cutting…"), self.nest_for_cutting)
            m.addAction(icon("drawing", 16), tr("Create drawing of the flat pattern…"), lambda: self.new_drawing(
                self.studio_link(self.doc, pid, flat=True)))
        m.addAction(tr("Export STEP…"), lambda: self.export([pid], "step"))
        m.addAction(tr("Export STL…"), lambda: self.export([pid], "stl"))
        m.addAction(tr("Export BREP…"), lambda: self.export([pid], "brep"))
        m.addSeparator()
        m.addAction(icon("delete_part", 16), tr("Delete part…"), lambda: self._delete_parts([pid]))
        m.exec(gpos)

    def _rename_part(self, pid):
        if self._refuse_edit():
            return
        p = self.doc.state.parts[pid]
        name, ok = QInputDialog.getText(self, "Rename part", "Name:", text=p.name)
        if ok and name.strip():
            self.doc.set_part_override(pid, name=name.strip())

    def _recolor_part(self, pid):
        p = self.doc.state.parts[pid]
        c = QColorDialog.getColor(QColor.fromRgbF(*p.color), self, "Part colour")
        if c.isValid():
            self.doc.set_part_override(pid, color=[c.redF(), c.greenF(), c.blueF()])

    def _auto_color(self, pids):
        """Give each part a different colour. Doing it again moves along the palette, so a second go gives a
        new set of colours."""
        if self._refuse_edit():
            return
        pids = [p for p in pids if p in self.doc.state.parts]
        if not pids:
            return
        self._auto_color_turn = getattr(self, "_auto_color_turn", -1) + 1
        cols = F.auto_colors(len(pids), shift=self._auto_color_turn * 5)
        apply_part_override(self.doc, {"op": "set_part_override", "colors": dict(zip(pids, cols))})
        self.status.showMessage(f"Coloured {len(pids)} parts — choose Auto colour again for a different "
                                "set, or Undo to go back", 6000)

    def _isolate(self, pids):
        keep = {pids} if isinstance(pids, str) else set(pids)
        self.doc.hidden_parts = {p for p in self.doc.state.parts if p not in keep}
        self.doc.notify()

    def _menu_parts(self, pid, list_sel=()):
        """The parts a context menu opened on part `pid` should act on: the whole selection (in the parts list
        or the graphics area) when pid is part of it, otherwise just pid."""
        list_sel = [p for p in list_sel if p in self.doc.state.parts]
        if pid in list_sel and len(list_sel) > 1:
            return list_sel
        view_sel = []
        for pk in self.viewport.selection:
            if pk.kind in ("face", "edge", "part", "vertex") and pk.key[0] not in view_sel \
                    and pk.key[0] in self.doc.state.parts:
                view_sel.append(pk.key[0])
        return view_sel if pid in view_sel else [pid]

    def _menu_features(self, fid, kinds):
        """Sketches / planes a viewport context menu on `fid` acts on: all the selected ones if fid is selected."""
        sel = []
        for pk in self.viewport.selection:
            if pk.kind in kinds:
                f = pk.key[1] if pk.kind == "plane" else pk.key[0]
                if f not in sel:
                    sel.append(f)
        return sel if fid in sel else [fid]

    def check_interference(self, pids):
        """Right-click ▸ Check interference on several parts: where any two of them overlap, shown in red in the
        view (until the model next changes), with each pair and its overlap volume listed."""
        from ..interference import overlaps
        from PySide6.QtWidgets import QProgressDialog, QApplication
        parts = self.doc.state.parts
        pids = [p for p in pids if p in parts]
        if len(pids) < 2:
            return []
        prog = QProgressDialog("Checking for interference…", None, 0, 0, self)
        prog.setWindowModality(Qt.WindowModal)
        prog.setMinimumDuration(400)

        def step(n, total):
            prog.setMaximum(max(total, 1))
            prog.setValue(n)
            QApplication.processEvents()
        try:
            # strict=False: a pair whose boolean failed comes back in res.failed, and is reported as not checked
            res = overlaps({p: parts[p].shape for p in pids}, step, strict=False)
        finally:
            prog.close()
        unchecked = [tr("• could not check {a}  ×  {b}").format(a=parts[c.a].name, b=parts[c.b].name)
                     for c in getattr(res, "failed", ())]
        ghosts = []
        for _a, _b, _v, ov in res:
            try:
                ghosts.append((K.tessellate(ov), (0.92, 0.15, 0.12, 0.55)))
            except Exception:
                pass
        self.viewport.ghosts = ghosts
        self._interference_state = self.doc.state if ghosts else None
        self.viewport.update()
        n = len(pids)
        title = tr("Check interference")
        if unchecked and not res:                           # never "No interference" for a pair that was not checked
            self.status.showMessage(tr("Interference could not be checked for {k} pair(s).").format(k=len(unchecked)),
                                    8000)
            QMessageBox.warning(self, title, tr("Interference could not be checked for {k} pair(s) of parts:")
                                .format(k=len(unchecked)) + "\n\n" + "\n".join(unchecked[:30]))
            return res
        if not res:
            self.status.showMessage(f"No interference between the {n} parts.", 6000)
            QMessageBox.information(self, title, f"No interference — none of the {n} parts overlap.")
            return res
        lines = [f"• {parts[a].name}  ×  {parts[b].name}:  {fmt(v, 2)} mm³" for a, b, v, _ov in res]
        self.status.showMessage(f"{len(res)} interference(s) found — shown in red until the model changes.", 8000)
        text = f"{len(res)} pair(s) of parts overlap (shown in red):\n\n" + "\n".join(lines[:30])
        if unchecked:
            text += "\n\n" + tr("Not checked:") + "\n" + "\n".join(unchecked[:30])
        (QMessageBox.warning if unchecked else QMessageBox.information)(self, title, text)
        return res

    def _add_hide_actions(self, m, pids):
        """Hide / show for several parts: Hide if any of them is showing, Show if they are all hidden."""
        n = len(pids)
        if any(p not in self.doc.hidden_parts for p in pids):
            m.addAction(tr("Hide {n} parts").format(n=n) if n > 1 else tr("Hide part"), lambda: self.doc.set_parts_hidden(pids, True))
        else:
            m.addAction(tr("Show {n} parts").format(n=n) if n > 1 else tr("Show part"), lambda: self.doc.set_parts_hidden(pids, False))

    def _toggle_parts(self, pids):
        """An eye for several parts: hides them if any is showing, shows them if all are hidden."""
        if self.doc is not None and pids:
            self.doc.set_parts_hidden(pids, any(p not in self.doc.hidden_parts for p in pids))

    def _part_group_context(self, pids, gpos):
        """Right-click on a heading of the parts list: for all its parts."""
        m = QMenu(self)
        if self.mode == "idle":
            m.addAction(tr("Select all"), lambda: self.viewport.set_selection([Pick("part", (p,)) for p in pids]))
        self._add_hide_actions(m, pids)
        m.addAction(tr("Isolate"), lambda: self._isolate(pids))
        m.exec(gpos)

    def _show_all_parts(self):
        self.doc.hidden_parts = set()
        self.doc.hidden_features = self.doc.hidden_features - set(self._context_fids())   # a hidden Context too
        self.doc.notify()

    def _context_fids(self):
        return [f["id"] for f in self.doc.features if f["type"] == "context"]

    def _add_context_hide_action(self, m, fid):
        """Hide context / Show context on a Context row's menu: the whole Context, every body of it. The choice
        of single instances (hidden_parts) is not touched, so it comes back as it was."""
        hide = fid not in self.doc.hidden_features
        m.addAction(tr("Hide context") if hide else tr("Show context"), lambda: self.set_context_hidden([fid], hide))

    def set_context_hidden(self, fids, hidden):
        """Hide or show whole Contexts (one undo step). View only: no rebuild, no change to context_status."""
        self.doc.checkpoint()
        self.doc.set_features_hidden(fids, hidden)

    def _add_context_instance_actions(self, m, pids):
        """Hide context instance(s) for the Context bodies among `pids` (the viewport right-click on one)."""
        ids = [i for i in pids if i in self.doc.state.parts and self.doc.state.parts[i].reference]
        if ids:
            m.addAction(tr("Hide context instances") if len(ids) > 1 else tr("Hide context instance"),
                        lambda: self.hide_context_instances(ids))
        return ids

    def hide_context_instances(self, pids):
        self.doc.checkpoint()
        self.doc.set_parts_hidden(pids, True)
        self.status.showMessage(f"Hid {self._count(len(pids), 'context instance')}: Shift+Y shows all parts", 6000)

    def toggle_context_hidden(self):
        """The Hide context command: the Contexts of the selected rows or bodies (or the body under the mouse),
        else every Context of the Part Studio. Hides them, or shows them when none is showing."""
        if self.doc is None or getattr(self.doc, "kind", None) != "studio":
            return
        fids = [f for f in self.left.features.selected_feature_ids() if (self.doc.feature(f) or {}).get("type") == "context"]
        parts, _ = self._vis_targets()
        for pid in parts:
            part = self.doc.state.parts.get(pid)
            if part is not None and part.reference and pid.split("/")[0] not in fids:
                fids.append(pid.split("/")[0])
        fids = fids or self._context_fids()
        if not fids:
            self.status.showMessage("This Part Studio has no Context", 6000)
            return
        hide = any(f not in self.doc.hidden_features for f in fids)
        self.set_context_hidden(fids, hide)
        self.status.showMessage("Context hidden: Shift+Y shows it again" if hide else "Context shown", 6000)
    def _all_plane_ids(self):
        """The default planes and the planes you made (Plane features)."""
        return list(STD_PLANES) + self._construction_ids(("plane",))

    def _toggle_planes(self):
        self._save_construction_view()
        self._reshow()

    # app settings for P, Shift+P and K: (setting, attribute of the window or None for the planes action)
    CONSTRUCTION_VIEW = (("view/show_planes", None), ("view/show_axes", "show_axes"),
                         ("view/show_connectors", "show_connectors"))

    def _load_construction_view(self):
        """Planes, axes and mate connectors shown or hidden as they were left: hiding them with P, Shift+P or K
        lasts until they are shown again, across restarts too."""
        for key, attr in self.CONSTRUCTION_VIEW:
            on = str(self.settings.value(key, "true")).lower() != "false"
            if attr is None:
                self.act_planes.setChecked(on)
            else:
                setattr(self, attr, on)

    def _save_construction_view(self):
        for key, attr in self.CONSTRUCTION_VIEW:
            on = self.act_planes.isChecked() if attr is None else getattr(self, attr)
            self.settings.setValue(key, "true" if on else "false")

    def _reshow(self):
        """Draw the 3D view again after a view switch changed (planes, axes, connectors): the same state as
        before, so an open feature dialog keeps its preview and a sketch being edited stays on screen."""
        if self.doc is None or getattr(self.doc, "kind", None) not in ("studio", "assembly"):
            return
        shown = self._shown
        if self.is_asm or self.mode == "idle" or shown is None or shown[0] is not self.doc:
            self._show_state(getattr(self.doc, "state", None))
        else:
            self._show_state(*shown[1:])
        self.viewport.update()

    # ================================================================== Onshape's visibility keys
    # (key, command): bound in _bind_shortcuts
    VIS_KEYS = (("P", "planes"), ("Shift+P", "construction"), ("Y", "hide"), ("Shift+Y", "show_all"),
                ("Shift+I", "isolate"), ("Shift+T", "transparent"), ("Shift+X", "section"),
                ("K", "connectors"), ("Shift+H", "sketches"), ("J", "mates"))

    def _vis_keys_apply(self):
        """The visibility keys act in the 3D view of a Part Studio or an Assembly, except inside a sketch
        (the sketch tools own those letters)."""
        return (self.doc is not None and self.mode != "sketch"
                and getattr(self.doc, "kind", None) in ("studio", "assembly")
                and self.view_stack.currentWidget() is self.viewport)

    def _vis_key(self, seq, what):
        if seq == "P" and self.is_dwg:            # P in a Drawing: the projected-view tool (upstream)
            self.dwg.set_tool("projected")
            return
        if what != "section" and not self._vis_keys_apply():
            self._pass_key(seq)
            return
        self.vis_command(what)

    def _pass_key(self, seq):
        """A window shortcut took a key that is not ours here: give it to the widget that would have had it.
        Qt looks a key event sent from code up in the shortcuts again and would swallow it there, so this key's
        shortcut is switched off while the event is delivered; the flag stops any loop regardless."""
        if self._passing_key:
            return
        if self.is_dwg:
            target = self.dwg.canvas
        elif self.mode == "sketch":
            target = self.viewport
        else:
            target = QApplication.focusWidget()
        if target is None:
            return
        combo = QKeySequence(seq)[0]
        key, mods = combo.key(), combo.keyboardModifiers()
        text = seq.split("+")[-1]                   # "Shift+P" types P, "P" types p
        if not mods & Qt.ShiftModifier:
            text = text.lower()
        shortcut = self._vis_shortcuts[seq]
        self._passing_key = True
        shortcut.setEnabled(False)
        try:
            for kind in (QEvent.KeyPress, QEvent.KeyRelease):
                QApplication.sendEvent(target, QKeyEvent(kind, key, mods, text))
        finally:
            shortcut.setEnabled(True)
            self._passing_key = False

    def vis_command(self, what):
        """Run a visibility command (the keys and Search tools both call this) and say in the status bar what
        happened and how to get back."""
        if what == "section":
            before = self.section_panel is not None
            self.toggle_section()
            after = self.section_panel is not None
            msg = None if before == after else \
                "Section view on: Shift+X closes it" if after else "Section view off: Shift+X opens it again"
        elif self.doc is None or getattr(self.doc, "kind", None) not in ("studio", "assembly"):
            return
        elif what == "transparent":
            msg = self._vis_transparent()
        else:
            msg = getattr(self, ("_avis_" if self.is_asm else "_svis_") + what)()
        if msg:
            self.status.showMessage(msg, 6000)

    def _pick_target(self, pk):
        """("part", id) or ("feature", id): what a pick in the 3D view stands for when hiding it; None if nothing.
        In an Assembly the part id is the instance's."""
        if pk is None:
            return None
        k = pk.kind
        if self.is_asm:
            if k in ("face", "edge", "vertex", "part", "region", "sketch_line", "sketch_point") \
                    and self.doc.instance(pk.key[0]) is not None:
                return ("part", pk.key[0])
            return None
        if k in ("face", "edge", "vertex", "part"):
            return ("part", pk.key[0]) if pk.key[0] in self.doc.state.parts else None
        if k == "plane":
            return ("feature", pk.key[1])
        if k in ("region", "sketch_line", "sketch_point", "axis", "connector"):
            return ("feature", pk.key[0])
        return None

    def _vis_targets(self):
        """What Y, Shift+I and Shift+T act on, as ([part or instance ids], [feature ids]): the selection (in the
        3D view and the lists) or, when nothing selected is still showing, the thing under the mouse. While a
        feature dialog is open the selection is the dialog's picks, so only the thing under the mouse counts."""
        doc, vp = self.doc, self.viewport
        parts, feats = [], []

        def add(t):
            into = parts if t and t[0] == "part" else feats
            if t is not None and t[1] not in into:
                into.append(t[1])
        if self.mode != "dialog":
            if self.is_asm:
                for i in self.asm.selected_instance_ids():
                    add(("part", i))
            else:
                for pid in self.left.parts.selected_part_ids():
                    if pid in doc.state.parts:
                        add(("part", pid))
                for fid in self.left.features.selected_feature_ids():
                    if (doc.feature(fid) or {}).get("type") in ("sketch", "plane", "axis", "mate_connector"):
                        add(("feature", fid))
            for pk in vp.selection:
                add(self._pick_target(pk))
            if self.is_asm:
                parts[:] = [i for i in parts if not doc.instance(i).get("hidden")]
            else:
                parts[:] = [p for p in parts if p not in doc.hidden_parts]
                feats[:] = [f for f in feats if f not in doc.hidden_features]
        if not parts and not feats:
            add(self._pick_target(vp.hover))
        return parts, feats

    @staticmethod
    def _count(n, noun="part"):
        return f"{n} {noun}" + ("" if n == 1 else "s")

    def _vis_transparent(self):
        parts, _ = self._vis_targets()
        if not self.is_asm:
            ctx = [p for p in parts if getattr(self.doc.state.parts.get(p), "reference", False)]
            if ctx:
                parts = [p for p in parts if p not in ctx]
                if not parts:
                    return "Context bodies use the transparency slider, not Shift+T"
        cur = self._transparent.setdefault(self.doc, set())
        if not parts:
            if not cur:
                return "Nothing to make transparent: select a part or point at it, then press Shift+T"
            cur.clear()
            msg = "No part is transparent now"
        elif all(p in cur for p in parts):
            cur.difference_update(parts)
            msg = f"{self._count(len(parts))} solid again"
        else:
            cur.update(parts)
            msg = f"{self._count(len(parts))} transparent: Shift+T with nothing selected or under the mouse " \
                  "makes every part solid again"
        self.viewport.set_transparent(cur | self.tool_transparent)
        return msg

    # ---- in a Part Studio
    def _svis_planes(self):
        on = not self.act_planes.isChecked()
        self.act_planes.setChecked(on)
        self._save_construction_view()
        self._reshow()
        return "Planes shown: P hides them again" if on else "Planes hidden: P shows them again"

    def _svis_construction(self):
        on = not (self.act_planes.isChecked() or self.show_axes or self.show_connectors)
        self.act_planes.setChecked(on)
        self.show_axes = self.show_connectors = on
        self._save_construction_view()
        self._reshow()
        return ("Planes, axes and mate connectors shown: Shift+P hides them again" if on else
                "Planes, axes and mate connectors hidden: Shift+P shows them again")

    def _svis_connectors(self):
        self.show_connectors = on = not self.show_connectors
        self._save_construction_view()
        self._reshow()
        return "Mate connectors shown: K hides them again" if on else "Mate connectors hidden: K shows them again"

    def _svis_sketches(self):
        fids = list(self.doc.state.sketches)
        if not fids:
            return "There are no sketches to show or hide"
        hide = any(f not in self.doc.hidden_features for f in fids)
        self.doc.set_features_hidden(fids, hide)
        return "Sketches hidden: Shift+H shows them again" if hide else "Sketches shown: Shift+H hides them again"

    def _svis_mates(self):
        return "J shows or hides mates in an Assembly: there are none in a Part Studio"

    def _svis_hide(self):
        parts, feats = self._vis_targets()
        if not parts and not feats:
            return "Nothing to hide: select something or point at it, then press Y"
        self.doc.hidden_features = self.doc.hidden_features | set(feats)
        self.doc.set_parts_hidden(parts, True)
        back = []
        if parts:
            back.append("Shift+Y shows all parts")
        if feats:
            back.append("right-click a sketch, plane or axis in the feature list to show it again")
        what = " and ".join(([self._count(len(parts))] if parts else [])
                            + ([self._count(len(feats), "sketch, plane or axis item")] if feats else []))
        return f"Hid {what}: " + "; ".join(back)

    def _svis_show_all(self):
        self._show_all_parts()
        return "All parts shown"

    def _svis_isolate(self):
        parts, _ = self._vis_targets()
        if not parts:
            return "Nothing to isolate: select a part or point at it, then press Shift+I"
        self._isolate(parts)
        return f"Isolated {self._count(len(parts))}: Shift+Y shows the others again"

    # ---- in an Assembly
    def _avis_switch(self, keys, label, key_name):
        """Tick or untick entries of the Assembly's Show dropdown: any ticked -> untick them all, else tick all."""
        acts = [self.asm.panel.vis_actions[k] for k in keys]
        on = not any(a.isChecked() for a in acts)
        for a in acts:
            a.setChecked(on)
        return f"{label} shown: {key_name} hides them again" if on else \
            f"{label} hidden: {key_name} shows them again"

    def _avis_planes(self):
        return "An Assembly shows no planes: P does nothing here"

    def _avis_construction(self):
        return self._avis_switch(("connectors", "mates"), "Mate connectors and mates", "Shift+P")

    def _avis_connectors(self):
        return self._avis_switch(("connectors",), "Mate connectors", "K")

    def _avis_sketches(self):
        return self._avis_switch(("sketches",), "Sketches", "Shift+H")

    def _avis_mates(self):
        return self._avis_switch(("mates",), "Mates", "J")

    def _avis_hide(self):
        ids, _ = self._vis_targets()
        if not ids:
            return "Nothing to hide: select a part or point at it, then press Y"
        self.asm.hide_instances(ids, True)
        return f"Hid {self._count(len(ids))}: Shift+Y shows all parts"

    def _avis_show_all(self):
        self.asm.show_all()
        return "All parts shown"

    def _avis_isolate(self):
        ids, _ = self._vis_targets()
        if not ids:
            return "Nothing to isolate: select a part or point at it, then press Shift+I"
        self.asm.isolate_selected(ids)
        return f"Isolated {self._count(len(ids))}: Shift+Y shows the others again"

    def _explode_part(self, pid):
        """Right-click ▸ Explode into solids: open Explode with this part picked."""
        self.viewport.set_selection([Pick("part", (pid,))])
        self.start_feature("explode_part")

    def _shape_info(self, pid):
        """How the part is built — vertices, edges, wires, faces, shells, solids (shared ones counted once) — as
        SALOME's 'What is'. Shows whether the solids of a compound share their touching faces."""
        p = self.doc.state.parts[pid]
        n = K.topology_counts(p.shape)
        kind = "Compound of solids" if n["SOLID"] > 1 else "Solid" if n["SOLID"] else \
            "Surface" if n["FACE"] else "Curve"
        rows = "".join(f"<tr><td>{k}</td><td align=right>&nbsp;&nbsp;<b>{v}</b></td></tr>" for k, v in n.items())
        QMessageBox.information(self, tr("Shape info"), f"<b>{p.name}</b> — {kind}<br><br><table>{rows}</table>")

    def _mass_props(self, pid):
        p = self.doc.state.parts[pid]
        self._mass_props_shape(p.name, p.shape, self.doc.part_overrides.get(pid, {}).get("material"))

    def _set_part_material(self, pid):
        """Ask for a part's material and store it as a part override (saved with the file)."""
        if self._refuse_edit():
            return
        names = ["(none: weighed as PLA)"] + list(M.MATERIALS)
        cur = M.material_name(self.doc.part_overrides.get(pid, {}).get("material"))
        name, ok = QInputDialog.getItem(self, "Material", "Material of this part:", names,
                                        names.index(cur) if cur else 0, False)
        if ok:
            self.doc.set_part_override(pid, material=None if name == names[0] else name)

    def _mass_props_shape(self, name, shape, material=None):
        """Mass properties of one shape. The mass is for `material` (PLA when none); "Other material…" gives a
        one-off reading with another one and changes nothing in the document."""
        mp = K.mass_props(shape)
        lo, hi = K.bbox(shape)
        c = mp["centroid"]
        if K.is_surface(shape):         # a surface body has an area, no volume and no mass
            box = QMessageBox(self)
            box.setWindowTitle(tr("Mass properties"))
            box.setText(self._surface_mass_text(name, mp, lo, hi))
            box.addButton(QMessageBox.Ok)
            box.exec()
            return
        while True:
            mat = M.material_name(material) or M.DEFAULT_MATERIAL
            box = QMessageBox(self)
            box.setWindowTitle(tr("Mass properties"))
            box.setText(        # (document units, as upstream's mass properties)
                f"<b>{name}</b><br><br>{tr('Volume')}: {U.volume(mp['volume'], 3)}<br>"
                f"{tr('Surface area')}: {U.area(mp['area'], 3)}<br>"
                f"{tr('Mass')} ({mat}, {M.MATERIALS[mat]:g} g/cm³): {fmt(M.mass_g(mp['volume'], mat), 2)} g<br>"
                f"{tr('Centre of mass')}: ({U.num(c[0], 3)}, {U.num(c[1], 3)}, {U.num(c[2], 3)}) {U.unit()}<br>"
                f"{tr('Bounding box')}: {U.num(hi[0] - lo[0], 3)} × {U.num(hi[1] - lo[1], 3)} × "
                f"{U.num(hi[2] - lo[2], 3)} {U.unit()}")
            other = box.addButton(tr("Other material…"), QMessageBox.ActionRole)
            box.addButton(QMessageBox.Ok)
            box.exec()
            if box.clickedButton() is not other:
                return
            names = list(M.MATERIALS)
            pick, ok = QInputDialog.getItem(self, "Mass properties", "Weigh as:", names, names.index(mat), False)
            if ok:
                material = pick

    @staticmethod
    def _surface_mass_text(name, mp, lo, hi):
        c = mp["centroid"]
        return (f"<b>{name}</b> ({tr('surface')})<br><br>{tr('Surface area')}: {U.area(mp['area'], 3)}<br>"
                f"{tr('Centre of area')}: ({U.num(c[0], 3)}, {U.num(c[1], 3)}, {U.num(c[2], 3)}) {U.unit()}<br>"
                f"{tr('Bounding box')}: {U.num(hi[0] - lo[0], 3)} × {U.num(hi[1] - lo[1], 3)} × "
                f"{U.num(hi[2] - lo[2], 3)} {U.unit()}")

    def _mass_props_assembly(self, doc):
        """Mass properties of the visible instances of an Assembly: mass by material, total, centre of mass."""
        s = doc.mass_summary()
        if not s["by_material"]:
            QMessageBox.information(self, "Mass properties", "Nothing visible to weigh.")
            return
        rows = "".join(f"{k}: {fmt(v, 2)} g<br>" for k, v in sorted(s["by_material"].items()))
        c = s["com"]
        QMessageBox.information(
            self, "Mass properties",
            f"<b>{doc.name}</b> ({tr('visible instances')})<br><br>{rows}<b>{tr('Total')}: {fmt(s['mass'], 2)} g</b><br>"
            f"{tr('Centre of mass')}: ({U.num(c[0], 3)}, {U.num(c[1], 3)}, {U.num(c[2], 3)}) {U.unit()}")

    # ================================================================== viewport interactions
    def _hover_changed(self, pk):
        if self.mode == "idle":
            self.status.showMessage(pk.label() if pk else "", 0)

    def _viewport_double(self, pk):
        if self.mode != "idle" or pk is None or self.is_asm:
            return
        if pk.kind in ("region", "sketch_line", "canvas"):
            self.edit_feature(pk.key[0])
        elif pk.kind == "plane" and pk.key[0] == "plane":
            self.edit_feature(pk.key[1])

    def _pick_owner_name(self, pk):
        """The name the left panel shows for what a pick belongs to: its part, its sketch, or the plane itself."""
        if self.is_asm and self.doc is not None and pk.kind in ("face", "edge", "vertex", "part"):
            inst = self.doc.instance(pk.key[0])         # the name the Instances list shows
            return inst["name"] if inst else None
        if self.doc is None or not hasattr(self.doc, "state"):
            return None
        if pk.kind in ("face", "edge", "vertex", "part"):
            p = self.doc.state.parts.get(pk.key[0])
            return p.name if p is not None else None
        if pk.kind == "axis":
            f = self.doc.feature(pk.key[0])
            return f["name"] if f else None
        if pk.kind == "plane":
            if pk.key[0] == "std":
                return pk.key[1]
            f = self.doc.feature(pk.key[1])
            return f["name"] if f else None
        f = self.doc.feature(pk.key[0])            # region, sketch_line, sketch_point: the sketch
        return f["name"] if f else None

    def _viewport_context(self, pk, gpos):
        if self.is_asm:
            if self.mode == "idle":
                self.asm.viewport_menu(pk, gpos)
            return
        m = QMenu(self)
        if self.mode == "sketch":
            if self.viewport.sketcher:
                lp_ = self.viewport.mapFromGlobal(gpos)
                self.viewport.sketcher.add_context_actions(m, self.viewport, lp_.x(), lp_.y())
            sk_ = self.sketcher
            hov = getattr(sk_, "hover", None) if sk_ is not None else None
            dim = next((c for c in sk_.sk.constraints if c.get("id") == hov and c.get("type") in DIMENSIONS), None) \
                if sk_ is not None and isinstance(hov, str) else None
            if dim is not None:                          # #131: switch a dimension between driving and driven
                if dim.get("driven"):
                    m.addAction(tr("Make driving"), lambda: (sk_.set_driven(dim["id"], False, self.viewport),
                                                             self.viewport.update()))
                else:
                    m.addAction(tr("Make driven (reference)"), lambda: (sk_.set_driven(dim["id"], True, self.viewport),
                                                                        self.viewport.update()))
                m.addSeparator()
            m.addAction(tr("Normal to sketch"), self._normal_to_sketch)
            m.addAction(tr("Finish sketch"), self.finish_sketch)
            m.addAction(tr("Cancel sketch"), self.cancel_sketch)
            m.exec(gpos)
            return
        lp = self.viewport.mapFromGlobal(gpos)
        if self.mode == "dialog":
            # an open feature dialog: only Select other (the fork's popup, card 11), and the row goes to the
            # dialog's box being picked for as a click would (#112: overlapping parts)
            if len(self.viewport.pick_all(lp.x(), lp.y())) >= 2:
                m.addAction(tr("Select other…"), lambda: self.viewport.open_select_other(lp.x(), lp.y()))
                m.exec(gpos)
            return
        if self.mode != "idle":
            return
        osp = self.viewport.cam.to_screen(np.zeros(3))
        if abs(osp[0] - lp.x()) <= 10 and abs(osp[1] - lp.y()) <= 10:      # right-click on the Origin
            self._add_origin_connector_action(m)
            m.addSeparator()
        if len(self.viewport.pick_all(lp.x(), lp.y())) >= 2:
            m.addAction(tr("Select other…"), lambda: self.viewport.open_select_other(lp.x(), lp.y()))
            m.addSeparator()
        if pk is not None:
            # (upstream's Select other… submenu is the fork's popup entry above: card 11)
            if pk.kind in ("face", "edge") and pk.key[0] in self.doc.state.parts:
                self._add_selection_tools(m, pk)
            m.addSeparator()
            if pk.kind in ("plane", "face"):
                item = pick_to_item(self.viewport, pk, {"plane"}, getattr(self.doc, "state", None))
                if item:
                    m.addAction(tr("New sketch"), lambda: (self.viewport.set_selection([pk]), self.start_sketch()))

                    def nt(item=item):
                        try:
                            self.viewport.normal_to(F.resolve_plane(self.doc.state, item[1]))
                        except K.KernelError:
                            pass
                    m.addAction(tr("Normal to"), nt)
                if pk.kind == "plane" and self.doc.plane_sizes.get(self.doc.plane_key(pk.key)):
                    m.addAction(tr("Reset plane size"), lambda: self.doc.set_plane_rect(pk.key, None))
            if pk.kind in ("face", "edge", "part", "vertex"):
                pid = pk.key[0]
                ids = self._menu_parts(pid)
                if not self._add_context_instance_actions(m, ids) or len(ids) > 1 and any(
                        not self.doc.state.parts[i].reference for i in ids if i in self.doc.state.parts):
                    self._add_hide_actions(m, ids)
                if len(ids) > 1:
                    m.addAction(tr("Isolate {n} parts").format(n=len(ids)), lambda: self._isolate(ids))
                    m.addAction(tr("Auto colour {n} parts").format(n=len(ids)), lambda: self._auto_color(ids))
                    m.addAction(tr("Check interference"), lambda: self.check_interference(ids))
                else:
                    m.addAction(tr("Isolate part"), lambda: self._isolate(pid))
                    m.addAction(tr("Select part"), lambda: self.viewport.set_selection([Pick("part", (pid,))]))
                    m.addAction(tr("Mass properties"), lambda: self._mass_props(pid))
                    m.addAction(tr("Shape info…"), lambda: self._shape_info(pid))
                    m.addAction(icon("delete_part", 16), tr("Delete part…"), lambda: self._delete_parts([pid]))
            if pk.kind in self.DXF_PICK_KINDS and (pk.kind != "face" or self._is_flat_face(pk)):
                m.addAction(icon("dxf", 16), tr("Export DXF…"), lambda: self.export_dxf(self._dxf_picks(pk)))
            if pk.kind in ("region", "sketch_line"):
                fid = pk.key[0]
                m.addAction(tr("Edit sketch"), lambda: self.edit_feature(fid))
                fids = self._menu_features(fid, ("region", "sketch_line"))
                m.addAction(tr("Hide {n} sketches").format(n=len(fids)) if len(fids) > 1 else tr("Hide sketch"),
                            lambda: self.doc.set_features_hidden(fids, True))
            if pk.kind == "plane":
                hid = pk.key[1]
                fids = self._menu_features(hid, ("plane",))
                m.addAction(tr("Hide {n} planes").format(n=len(fids)) if len(fids) > 1 else tr("Hide plane"),
                            lambda: self.doc.set_features_hidden(fids, True))
            if pk.kind == "axis":
                aid = pk.key[0]
                m.addAction(tr("Hide axis"), lambda: self.doc.toggle_feature_hidden(aid))
            m.addSeparator()
        m.addAction(tr("Zoom to fit"), lambda: self.viewport.fit())
        vm = submenu(m, "Views")
        for name in ("Front", "Back", "Left", "Right", "Top", "Bottom", "Isometric"):
            vm.addAction(name, lambda _=False, n=name: self.viewport.set_standard_view(n))
        if self.doc.hidden_parts:
            m.addAction(tr("Show all parts"), self._show_all_parts)
        if len(self.doc.state.parts) > 1:
            m.addAction(tr("Auto colour all parts"), lambda: self._auto_color(list(self.doc.state.parts)))
        m.exec(gpos)

    def _selection_changed(self):
        if self.mode != "idle":
            return
        sel = self.viewport.selection
        if not self.is_asm and not self.is_dwg:
            # the parts list shows the parts picked in the view; nothing picked (Esc, a click on empty space)
            # clears the feature list's selection too, as in Onshape
            self.left.parts.select_parts(pk.key[0] for pk in sel if pk.kind == "part")
            self.left.parts.mark_related(pk.key[0] for pk in sel if pk.kind in ("face", "edge", "vertex"))
            if not sel:
                self.left.features.blockSignals(True)
                self.left.features.clearSelection()
                self.left.features.blockSignals(False)
                self.left.features.viewport().update()
                self._update_feature_hl()
            # and, as Onshape does, the feature that made what's picked is marked in the feature list
            made_by = set()
            for pk in sel[:50]:
                try:
                    fid = self._feature_of_pick(pk)
                except Exception:
                    fid = None
                if fid:
                    made_by.add(fid)
            self.left.features.mark_related(made_by)
        if self.is_asm:
            self.asm.panel.select_instances({pk.key[0] for pk in sel if pk.kind in ("face", "edge", "part")})
        text = self._measure_text(sel)
        if not sel:
            self.viewport.measure_line = None
            self.viewport.update()
        if text:
            head = None if self.is_asm else self._measure_headline(sel)
            self.measure.set_measure(head, text)
            self.measure.move(self.viewport.width() - self.measure.width() - 14,
                              self.viewport.height() - self.measure.height() - 14)
            self.measure.show()
            self.measure.raise_()
        else:
            self.measure.hide()

    def _measure_headline(self, sel):
        """(label, value) for the corner bar — the measurement its (x) button turns into a variable — or None."""
        from .. import measure_value as MV
        from .dialogs import pick_to_item
        want = {"vertex", "edge", "face", "part", "region", "sketch_line"}
        # ask first whether the picks make one measurement at all (a sketch point picks as a vertex): a box round a
        # whole part picks its vertices, edges and faces, and a reference for each of them took seconds
        if MV.picks_measure("vertex" if pk.kind == "sketch_point" else pk.kind for pk in sel) is None:
            return None
        items = []
        try:
            for pk in sel:
                it = pick_to_item(self.viewport, pk, want)
                if it is None:
                    return None
                items.append(it)
            h = MV.headline(self.doc.state, items)
        except Exception:
            return None
        return (h[0], h[1]) if h else None

    def _sub(self, pk, lists=None):
        """The shape a pick stands for. `lists`, a dict kept across the calls for one selection, holds each part's
        faces, edges and vertex points, so a box of hundreds of picks lists them once per part, not once per pick."""
        if pk.kind in ("sketch_point", "sketch_line"):
            for fid, sr, _ in self.viewport.sketches:
                if fid != pk.key[0]:
                    continue
                if pk.kind == "sketch_point":
                    from ..measure_value import _vertex
                    return _vertex(sr.plane.to_world(*sr.sketch.points[pk.key[1]])) \
                        if pk.key[1] in sr.sketch.points else None
                from types import SimpleNamespace
                try:
                    return F.resolve_sketch_curve(SimpleNamespace(sketches={fid: sr}),
                                                  {"sketch": fid, "entity": pk.key[1]})[1]
                except K.KernelError:
                    return None
            return None
        shape = self.viewport.part_shapes.get(pk.key[0])
        if shape is None:
            return None

        def listed(make):
            if lists is None:
                return make(shape)
            key = (pk.key[0], pk.kind)
            if key not in lists:
                lists[key] = make(shape)
            return lists[key]
        if pk.kind == "vertex":
            from ..measure_value import _vertex
            pts = listed(K.vertex_points)
            return _vertex(pts[pk.key[1]]) if pk.key[1] < len(pts) else None
        if pk.kind == "face":
            return listed(K.faces)[pk.key[1]]
        if pk.kind == "edge":
            return listed(K.edges)[pk.key[1]]
        if pk.kind == "part":
            return shape
        return None

    def _measure_text(self, sel):
        from .. import measure as MEAS
        items, names, lists = [], [], {}
        for pk in sel:
            if pk.kind in ("sketch_point", "sketch_line"):
                shp = self._sub(pk)
                if shp is not None:
                    from OCP.TopAbs import TopAbs_VERTEX
                    items.append(("vertex" if shp.ShapeType() == TopAbs_VERTEX else "edge", shp))
                    names.append(None)
            elif pk.kind in ("face", "edge", "part", "vertex"):
                items.append((pk.kind, self._sub(pk, lists)))
                p = self.doc.state.parts.get(pk.key[0])
                if self.is_asm and pk.kind == "part":
                    inst = self.doc.instance(pk.key[0])
                    names.append(inst["name"] if inst else None)
                else:
                    names.append(p.name if p and pk.kind == "part" else None)
            elif pk.kind == "region":
                for fid, sr, _ in self.viewport.sketches:
                    if fid == pk.key[0] and pk.key[1] < len(sr.regions):
                        items.append(("region", sr.regions[pk.key[1]]))
                        names.append(None)
        if not items:
            self.viewport.measure_line = None
            return f"{len(sel)} items selected" if sel else ""
        try:
            m = MEAS.measure(items, names)
        except Exception:
            self.viewport.measure_line = None
            return ""
        self.viewport.measure_line = m.get("line") if m else None
        self.viewport.update()
        return MEAS.to_html(m)

    # ================================================================== files
    @staticmethod
    def _has_content(doc):
        return bool(doc.features) or bool(getattr(doc, "instances", None)) or bool(getattr(doc, "views", None)) \
            or bool(getattr(doc, "annots", None))

    def _confirm_discard(self, doc=None):
        doc = doc or self.doc
        if not doc.dirty or not self._has_content(doc):
            return True
        r = QMessageBox.question(self, APP_NAME, f"Save changes to “{doc.name}” first?",
                                 QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
        if r == QMessageBox.Save:
            return self.save()
        return r == QMessageBox.Discard

    def _leave_modes(self):
        if self.is_dwg:
            self.dwg.leave()
            self.mode = "idle"
            return
        if self.is_asm:
            self.asm.leave()
            self.mode = "idle"
            return
        if self.mode == "dialog":
            self.cancel_dialog()
        elif self.mode == "sketch":
            self.cancel_sketch()
        elif self.mode == "simulation":
            self.close_simulation()

    # ------------------------------------------------------------------ tabs
    # ------------------------------------------------------------------ units
    def default_units(self):
        from .. import units as U
        u = str(self.settings.value("default_units", "mm"))
        return u if u in U.FACTORS else "mm"

    def _apply_units(self):
        """Lengths are shown and typed in the unit of the document on screen."""
        from .. import units as U
        u = getattr(self.doc, "units", "mm") if self.doc is not None and self.doc.kind != "drawing" else "mm"
        U.set_unit(u)
        self.units_label.setText(tr("Units: {unit} ▾").format(unit=tr(U.NAMES[U.unit()])))
        self.units_label.setEnabled(self.doc is not None and self.doc.kind != "drawing")

    def _fill_units_menu(self, m):
        from PySide6.QtGui import QActionGroup
        from .. import units as U
        m.clear()
        m.addSection(tr("This document"))
        grp = QActionGroup(m)
        cur = getattr(self.doc, "units", "mm")
        for u in U.ORDER:
            a = m.addAction(f"{tr(U.NAMES[u]).capitalize()} ({u})")
            a.setCheckable(True)
            a.setChecked(u == cur)
            grp.addAction(a)
            a.triggered.connect(lambda _=False, uu=u: self.set_doc_units(uu))
        m.addSection(tr("New documents"))
        dm = submenu(m, tr("Default: {unit}").format(unit=tr(U.NAMES[self.default_units()])))
        for u in U.ORDER:
            a = dm.addAction(tr(U.NAMES[u]).capitalize())
            a.setCheckable(True)
            a.setChecked(u == self.default_units())
            a.triggered.connect(lambda _=False, uu=u: self.settings.setValue("default_units", uu))

    def set_doc_units(self, u):
        """Change the unit this document shows and takes lengths in. The model doesn't change: a 25.4 mm block is
        a 1 in block."""
        if self.doc is None or self.doc.kind == "drawing" or getattr(self.doc, "units", "mm") == u:
            return
        self._leave_modes()
        self.doc.units = u
        self.doc.dirty = True
        self._apply_units()
        if self.doc.kind == "studio":
            self._populate_lists()
        self._refresh_tab_title(self.doc)
        self.measure.hide()
        self.viewport.update()

    def _new_document(self, name=None):
        self._studio_counter += 1
        doc = PartStudioDoc()
        doc.units = self.default_units()
        doc.name = name or f"Part Studio {self._studio_counter}"
        doc.rebuild()
        return doc

    def _tab_index(self, doc):
        for i in range(self.tabs.count()):
            if self.docs.get(self.tabs.tabData(i)) is doc:
                return i
        return -1

    def _refresh_tab_title(self, doc):
        i = self._tab_index(doc)
        if i >= 0:
            self.tabs.setTabText(i, doc.name + (" •" if doc.dirty else ""))
            where = ""
            if self.folder is not None:
                where = f"\nIn the Document “{self.folder.name}”" if self._folder_tab(doc) is not None else \
                    f"\nLoose file: not part of the Document “{self.folder.name}”"
            self.tabs.setTabToolTip(i, (doc.path or doc.name) + where
                                    + "\nDouble-click to rename · right-click or middle-click to close")

    def _refresh_tab_document(self):
        """Show which tabs belong to the open Document: its name at the left of the tab strip, its tabs together
        straight after it, and every other tab after those with a "Loose file" badge. With no Document open
        every tab is a loose file and nothing is marked. Only moves and marks tabs; never closes one."""
        fd = self.folder
        self.tab_document.setVisible(fd is not None)
        self.tab_document.setText(fd.name if fd is not None else "")
        self.tab_document.setToolTip(tr("Document “{name}”").format(name=fd.name) + f"\n{fd.path}\n"
                                     + tr("The tabs up to the first “{badge}” one are this Document's").format(
                                         badge=self.tabs.LOOSE_BADGE) if fd is not None else "")
        own = 0
        for i in range(self.tabs.count()):
            if self._folder_tab(self.docs.get(self.tabs.tabData(i))) is not None:
                if i != own:
                    self.tabs.moveTab(i, own)        # the loose tabs it passes keep their order
                own += 1
        for i in range(self.tabs.count()):
            self.tabs.set_loose(i, fd is not None and i >= own)
            doc = self.docs.get(self.tabs.tabData(i))
            if doc is not None:
                self._refresh_tab_title(doc)         # the tooltip says where the tab belongs

    def _add_tab(self, doc, switch=True):
        if switch and hasattr(self, "main_stack"):
            self.show_workspace()
        self.var_tabs.prepare(doc)
        key = id(doc)
        self.docs[key] = doc
        if self.studio_engine is not None:
            self.studio_engine.attach(doc)         # Part Studio, Variable Studio, Assembly or Drawing tab
        doc.listeners.append(lambda d=doc: self._doc_changed_from(d))
        if doc.kind == "assembly" and self._folder_tab(doc) is None:
            doc.resolver = self._resolve_source
            doc.asm_resolver = self._resolve_assembly
        if doc.kind == "drawing":
            if self._folder_tab(doc) is None:
                doc.resolver = self._resolve_drawing_source
            doc.hlr_async = self.dwg.request_exact
            doc.bom_resolver = self._resolver_for(doc).resolve_drawing_bom
            doc._update_bom()
            doc.changed(notify=False)
        i = self.tabs.addTab(self._tab_icon(doc), doc.name)
        self.tabs.setTabData(i, key)
        if not switch:
            self._refresh_tab_document()
            return
        if self.tabs.currentIndex() == i:
            self._switch_tab(i)
        else:
            self.tabs.setCurrentIndex(i)
        self._refresh_tab_document()

    def _doc_changed_from(self, doc):
        if doc is self.doc:
            self._on_doc_changed()
        else:
            self._refresh_tab_title(doc)
        self._update_derived_from(doc)

    # ------------------------------------------------------------------ derived parts (upstream's, file-linked)
    # Upstream's Derived links a Part Studio by uid / path. The fork's Derived (params "source", inside a Document)
    # replaces it for new features (a loose studio is refused: d-i1-7-loose); these keep a Derived saved by upstream
    # rebuilding (F.LINKER, F.LINK_SOURCE_STAMP) and editable (start_feature routes it to _derived_dialog).
    def _derived_link(self, params):
        """The parts a derived feature brings in: [(name, shape, colour, face colours)]."""
        studio = self.studio_by_uid(params.get("uid"), params.get("path"), load=True)
        if studio is None:
            raise K.KernelError(tr("Part Studio “{name}” isn't open").format(name=params.get('studio_name') or '?'))
        if getattr(self, "_deriving", None) and studio.uid in self._deriving:
            raise K.KernelError(tr("A Part Studio can't derive from itself (directly or round a loop)"))
        st = studio.state_for(params.get("config"))
        want = [studio.part_id(w) if hasattr(studio, "part_id") else w for w in (params.get("parts") or ["*"])]
        parts = [p for p in st.parts.values() if "*" in want or p.id in want]
        return [(p.name, p.shape, p.color, p.face_colors) for p in parts]

    def _derived_source_stamp(self, params, for_save=False):
        """Identifies the saved source file of a derived feature (path + modification time), so a document can
        use the copy of the parts saved in it rather than load and rebuild the whole source when nothing changed.
        None when the saved copy can't be trusted: the source is open in a tab (live or with unsaved edits)."""
        uid, path = params.get("uid"), params.get("path")
        studios = self.studio_docs()
        doc = next((d for d in studios if uid and d.uid == uid), None)
        if doc is None and path:
            ap = os.path.abspath(path)
            doc = next((d for d in studios if d.path and os.path.abspath(d.path) == ap), None)
        if doc is not None:
            if not for_save or doc.dirty or not doc.path or not os.path.exists(doc.path):
                return None
            ap = os.path.abspath(doc.path)
            return f"{ap}|{os.path.getmtime(ap)!r}"
        if not path or not os.path.exists(path):
            return None
        ap = os.path.abspath(path)
        if for_save:
            hit = self.__dict__.get("_linked_docs", {}).get(ap)
            if hit is not None:                       # the parts came from this load of the file
                return f"{ap}|{hit[0]!r}"
        return f"{ap}|{os.path.getmtime(ap)!r}"

    def _update_derived_from(self, src_doc):
        """A Part Studio changed: rebuild the ones that derive parts from it."""
        if getattr(src_doc, "kind", None) != "studio" or getattr(self, "_derive_busy", False):
            return
        self._derive_busy = True
        try:
            for d in self.studio_docs():
                if d is src_doc:
                    continue
                if any(f.get("type") == "derived" and f["params"].get("uid")             # (upstream-shaped only)
                       and f["params"].get("uid") == src_doc.uid for f in d.features):
                    self._deriving = {d.uid}
                    try:
                        d.rebuild()
                    finally:
                        self._deriving = None
        finally:
            self._derive_busy = False

    def _derived_dialog(self, edit_fid=None):
        from PySide6.QtWidgets import QDialog, QFormLayout, QDialogButtonBox, QListWidget, QListWidgetItem
        doc = self.doc
        if doc is None or self.mode != "idle":
            return
        others = [d for d in self.studio_docs() if d is not doc and d.state.parts]
        f = doc.feature(edit_fid) if edit_fid else None
        if not others and f is None:
            QMessageBox.information(self, APP_NAME, tr("Open (or make) the other Part Studio first — derived parts "
                                                       "come from another Part Studio tab or file."))
            return
        dlg = QDialog(self)
        dlg.setWindowTitle(tr("Derived parts"))
        form = QFormLayout(dlg)
        studio = QComboBox()
        for d in others:
            studio.addItem(d.name, d.uid)
        cfg = QComboBox()
        parts = QListWidget()
        parts.setSelectionMode(QListWidget.ExtendedSelection)
        form.addRow(tr("From:"), studio)
        cfg_label = QLabel(tr("Configuration:"))
        form.addRow(cfg_label, cfg)
        form.addRow(tr("Parts (none picked = all):"), parts)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        form.addRow(bb)

        def fill():
            d = self.studio_by_uid(studio.currentData())
            cfg.blockSignals(True)
            cfg.clear()
            names = d.config_names() if d else []
            for n in names:
                cfg.addItem(n, n)
            if names:
                cfg.setCurrentIndex(names.index(d.active_config()))
            cfg.setVisible(bool(names))
            cfg_label.setVisible(bool(names))
            cfg.blockSignals(False)
            fill_parts()

        def fill_parts():
            parts.clear()
            d = self.studio_by_uid(studio.currentData())
            if d is None:
                return
            for p in d.state_for(cfg.currentData()).parts.values():
                it = QListWidgetItem(p.name)
                it.setData(Qt.UserRole, p.id)
                parts.addItem(it)
        studio.currentIndexChanged.connect(fill)
        cfg.currentIndexChanged.connect(fill_parts)
        fill()
        if f is not None:
            i = studio.findData(f["params"].get("uid"))
            if i >= 0:
                studio.setCurrentIndex(i)
                fill()
            if f["params"].get("config"):
                cfg.setCurrentIndex(max(0, cfg.findData(f["params"]["config"])))
            for k in range(parts.count()):
                parts.item(k).setSelected(parts.item(k).data(Qt.UserRole) in f["params"].get("parts", []))
        if dlg.exec() != QDialog.Accepted or studio.currentData() is None:
            return
        src = self.studio_by_uid(studio.currentData())
        picked = [it.data(Qt.UserRole) for it in parts.selectedItems()] or ["*"]
        params = {"uid": src.uid, "path": src.path or "", "studio_name": src.name, "parts": picked,
                  "config": cfg.currentData() if cfg.count() else None}
        if f is None:
            feat = doc.make_feature("derived")
            feat["params"] = params
            feat["name"] = tr("Derived from ") + src.name + (f" ({params['config']})" if params["config"] else "")
            self._deriving = {doc.uid}
            try:
                doc.add_feature(feat)
            finally:
                self._deriving = None
            err = doc.errors.get(feat["id"])
        else:
            feat = dict(f, params=params)
            doc.replace_feature(feat)
            err = doc.errors.get(feat["id"])
        if err:
            QMessageBox.warning(self, APP_NAME, err)

    def _is_pristine(self, doc):
        return doc is not None and not self._has_content(doc) and not doc.path and not doc.dirty

    def _fresh_view(self):
        """The first view of a document: isometric, fitted, with nothing for Previous view to go back to. It runs
        a moment after a tab opens; if the view is already on its way somewhere (a sketch opened straight away
        turns to face it) or a sketch is open, it leaves the view alone rather than snapping it back."""
        if self.viewport._anim is not None or self.mode == "sketch":
            return
        self.viewport.set_standard_view("Isometric", animate=False)
        self.viewport.reset_view_history()

    def _switch_tab(self, i):
        if i < 0:
            return
        doc = self.docs.get(self.tabs.tabData(i))
        if doc is None or doc is self.doc:
            return
        self.viewport.reset_view_history()            # Previous view stays within one document
        self._leave_tab()
        if self.section_panel is not None:
            self.toggle_section()
        self.close_studio_interference()
        if self.doc is not None and self.doc.kind != "variables":
            self._update_thumbnail()
            if self.doc.kind != "drawing":
                self._views[id(self.doc)] = self.viewport.cam.state()
        self.doc = doc
        self._apply_lock_state()
        self._refresh_context_bar()
        self.viewport.transparent_ids = set(self._transparent.get(doc, ())) | set(self.tool_transparent)
        self._apply_units()
        self.viewport.clear_selection()
        self.measure.hide()
        if self.var_tabs.is_variables(doc):
            self.var_tabs.show(doc)
            return
        asm = doc.kind == "assembly"
        if doc.kind == "drawing":
            self.tool_stack.setCurrentIndex(3)
            self.left_stack.setCurrentIndex(2)
            self.view_stack.setCurrentIndex(1)
            self.viewport.drag_handler = None
            self.dwg.activate()
            self._on_doc_changed()
            return
        self.view_stack.setCurrentIndex(0)
        self.tool_stack.setCurrentIndex(2 if asm else 0)
        self.left_stack.setCurrentIndex(1 if asm else 0)
        self.viewport.drag_handler = self.asm if asm and not self._edit_locked() else None
        self.viewport.triads = []
        self.viewport.ghosts = []
        self._on_doc_changed()                 # (an Assembly or Drawing is refreshed when its inputs change: LiveTabs)
        saved = self._views.get(id(doc))
        if saved is not None:
            self.viewport.cam.set_state(saved)
            self.viewport.update()
        else:
            QTimer.singleShot(0, self._fresh_view)
        if not asm:
            self._resume_sketch()

    def close_tab(self, i):
        if i < 0:
            return
        doc = self.docs.get(self.tabs.tabData(i))
        if doc is None:
            return
        if doc is not self.doc:
            self.tabs.setCurrentIndex(i)
        self._leave_modes()
        if not self._confirm_discard(doc):
            return
        drawn = self._tab_shapes(doc)
        if self.tabs.count() == 1:
            self._add_tab(self._new_document())        # always keep one tab open
            i = self._tab_index(doc)
        key = self.tabs.tabData(i)
        self.tabs.removeTab(i)
        self._drop_autosave(self.docs.get(key))
        self.docs.pop(key, None)
        self._views.pop(key, None)
        self._forget_closed_tab(doc, key, drawn)
        if self.studio_engine is not None:
            self.studio_engine.prune()

    def _tab_shapes(self, doc):
        """The shapes a Part Studio tab put in the window's caches: its parts and sketch regions, and what the
        3D view draws for it (a flat pattern, say) when it is the tab shown."""
        if getattr(doc, "kind", None) != "studio" or doc.state is None:
            return []
        out = [p.shape for p in doc.state.parts.values()]
        out += [f for sr in doc.state.sketches.values() for f in (getattr(sr, "regions", None) or ())]
        if doc is self.doc and not self.is_asm and not self.is_dwg:
            out += list(self.viewport.part_shapes.values())
        return out

    def _forget_closed_tab(self, doc, key, shapes):
        """Let go of what the window keeps of a closed tab besides self.docs (#63): the studio state drawn last
        (`_shown`, which an Assembly or Drawing shown next does not replace), a sketch parked in it, and the
        meshes and volumes cached for its shapes."""
        if self._shown is not None and self._shown[0] is doc:
            self._shown = None
        parked = self._parked.pop(key, None)
        if parked is not None:
            parked["dialog"].deleteLater()
        if shapes:
            keep = [s for d in self.docs.values() if d is not doc for s in self._tab_shapes(d)]
            self.viewport.forget_meshes(shapes, keep)
            K.forget_volumes(shapes, keep)

    def _rename_tab(self, i):
        if i < 0:
            return
        doc = self.docs.get(self.tabs.tabData(i))
        if doc is not None and self._lock_ro is not None and self._folder_tab(doc) is not None:
            self._refuse_edit(doc)
            return
        name, ok = QInputDialog.getText(self, "Rename tab", "Name:", text=doc.name)
        if ok and name.strip():
            doc.name = name.strip()
            doc.dirty = True
            doc.notify()

    def _tab_context(self, pos):
        i = self.tabs.tabAt(pos)
        if i < 0:
            return
        m = QMenu(self)
        m.addAction(tr("Rename…"), lambda: self._rename_tab(i))
        m.addAction(tr("Duplicate"), lambda: self._duplicate_tab(i))
        key = self.tabs.tabData(i)
        if self._folder_tab(self.docs.get(key)) is None:      # upstream's session groups: loose tabs only (card 13)
            self.tab_groups.fill_tab_menu(m, key)
        m.addSeparator()
        m.addAction(tr("Close"), lambda: self.close_tab(i))
        m.exec(self.tabs.mapToGlobal(pos))

    def _duplicate_tab(self, i):
        src = self.docs.get(self.tabs.tabData(i))
        if src is None:
            return
        if self._lock_ro is not None and self._folder_tab(src) is not None:
            self._refuse_edit(src)
            return
        import json
        if src.kind == "drawing":
            g = DrawingDoc()
            d = json.loads(src.to_json(embed=False))
            g.source, g.sheet, g.title = d["source"], d["sheet"], d["title"]
            g.views, g.annots = d["views"], d["annots"]
            g._counter = src._counter
            g._fallback = src._fallback
            g.name = src.name + " (copy)"
            g.resolver = self._resolve_drawing_source
            g.refresh(notify=False)
            g.dirty = True
            self._register_in_document(g, like=src)
            self._add_tab(g)
            return
        if src.kind == "assembly":
            d = json.loads(src.to_json(embed=False))
            a = AssemblyDoc()
            a.instances, a.mates, a.blobs = d["instances"], d["mates"], dict(src.blobs)
            a.subs = d.get("subs", [])
            a.relations, a.patterns = d.get("relations", []), d.get("patterns", [])
            a._counter = src._counter
            a.name = src.name + " (copy)"
            a.resolver = self._resolve_source
            a.refresh(solve=False, notify=False)
            a.dirty = True
            self._register_in_document(a, like=src)
            self._add_tab(a)
            return
        doc = PartStudioDoc()
        d = json.loads(src.to_json())
        doc.features, doc.rollback = d["features"], d["rollback"]
        doc.part_overrides, doc.hidden_parts = d["overrides"], set(d["hidden"])
        doc.hidden_features = set(d.get("hidden_features", []))
        doc._counter = src._counter
        doc.name = src.name + " (copy)"
        doc.rebuild()
        doc.dirty = True
        self._register_in_document(doc, like=src)
        self._add_tab(doc)

    def new_doc(self):
        if self._refuse_edit():
            return
        self._leave_tab()
        doc = self._new_document()
        self._register_in_document(doc)
        self._add_tab(doc)

    def new_assembly(self):
        if self._refuse_edit():
            return
        self._leave_tab()
        self._asm_counter = getattr(self, "_asm_counter", 0) + 1
        a = AssemblyDoc()
        a.name = f"Assembly {self._asm_counter}"
        a.units = self.default_units()
        a.resolver = self._resolve_source
        self._register_in_document(a)
        self._add_tab(a)
        QTimer.singleShot(0, self._fresh_view)
        if self.studio_docs() and any(d.state.parts for d in self.studio_docs()):
            QTimer.singleShot(50, self.asm.toggle_insert)

    def drawing_sources(self):
        """Everything a drawing can show: each open Part Studio (all parts, or one part) and each Assembly."""
        out = []
        for i in range(self.tabs.count()):
            d = self.docs.get(self.tabs.tabData(i))
            if d is None:
                continue
            if d.kind == "studio" and any(not p.reference for p in d.state.parts.values()):
                # one group per configuration (as the Assembly insert panel lists them), or just the studio
                for cfg in (d.config_names() or [None]):
                    st = d.state_for(cfg) if cfg else d.state
                    own = [p for p in st.parts.values() if not p.reference]
                    if not own:
                        continue
                    base = self.studio_link(d, **({"config": cfg} if cfg else {}))
                    entries = []
                    if len(own) > 1:
                        entries.append(("All parts", {**base, "part": "*"}))
                    for p in own:
                        entries.append((p.name, {**base, "part": p.id, "part_name": p.name}))
                        if p.id in getattr(st, "sheet", {}):
                            entries.append((p.name + " — flat pattern", {**base, "part": p.id, "part_name": p.name,
                                                                          "flat": True}))
                    out.append((d.name + (f" · {cfg}" if cfg else ""), "configs" if cfg else "part", entries))
            elif d.kind == "assembly" and d.instances:
                out.append((d.name, "assembly", [("Whole assembly", self.assembly_link(d))]))
        return out

    def new_drawing(self, preselect=None):
        """Create a Drawing tab of a part, a Part Studio or an Assembly."""
        if self._refuse_edit():
            return
        self._leave_modes()
        from .drawing_ui import NewDrawingDialog
        sources = self.drawing_sources()
        if not sources:
            QMessageBox.information(self, APP_NAME, "Make (or open) a part or an assembly first — a drawing shows "
                                    "one of your open Part Studios or Assemblies.")
            return
        if preselect is None and self.doc is not None and self.doc.kind in ("studio", "assembly"):
            if self.doc.kind == "studio":
                own = [i for i, p in self.doc.state.parts.items() if not p.reference]
                only = own[0] if len(own) == 1 else "*"
                preselect = self.studio_link(self.doc, only, **(
                    {"config": self.doc.active_config()} if self.doc.config_names() else {}))
            else:
                preselect = self.assembly_link(self.doc)
        dlg = NewDrawingDialog(self, sources, preselect, self.settings)
        if dlg.exec() != QDialog.Accepted:
            return
        src = dlg.chosen()
        if src is None:
            return
        if preselect and preselect.get("exploded") and src.get("kind") == "assembly":
            src = dict(src, exploded=True)
        g = DrawingDoc()
        self._dwg_counter = getattr(self, "_dwg_counter", 0) + 1
        g.name = (src.get("part_name") or src.get("name") or src.get("studio_name") or f"Drawing {self._dwg_counter}")
        if src.get("config"):
            g.name += f" · {src['config']}"
        if src.get("exploded"):
            g.name += " exploded"
        if src.get("flat"):
            g.name += " flat pattern"
        g.source = dict(src)
        g.sheet.update(size=dlg.size.currentData(), portrait=bool(dlg.orient.currentData()),
                       projection=dlg.proj.currentData())
        g.title.update(drawn=dlg.drawn.text().strip(), company=dlg.company.text().strip(), title=g.name)
        for k, v in (("dwg_size", g.sheet["size"]), ("dwg_proj", g.sheet["projection"]),
                     ("dwg_drawn", g.title["drawn"]), ("dwg_company", g.title["company"])):
            self.settings.setValue(k, v)
        g.resolver = self._resolve_drawing_source
        g.hlr_async = self.dwg.request_exact
        if src.get("tab") is not None and self.folder is not None:       # a Document tab: resolve by tab id
            g.resolver = self.folder.resolver.resolve_drawing_source
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            g.refresh(notify=False)
            if dlg.views.isChecked():
                g.auto_layout()
        finally:
            QApplication.restoreOverrideCursor()
        g.dirty = True
        if src.get("tab") is not None:
            self._register_in_document(g, like=self._source_tab_doc(src))
        self._add_tab(g)

    def _source_tab_doc(self, src):
        tab = self.folder.tab(src.get("tab")) if self.folder is not None and src.get("tab") else None
        return tab.doc if tab is not None else None

    def _resolve_drawing_source(self, src):
        return self.resolver.resolve_drawing_source(src)

    # ------------------------------------------------------------------ links between tabs
    def assembly_docs(self):
        return [d for d in (self.docs.get(self.tabs.tabData(i)) for i in range(self.tabs.count()))
                if d is not None and d.kind == "assembly"]

    def _resolve_assembly(self, source):
        """The assembly a sub-assembly comes from: its open tab (by id, then by file), else its file (loaded once
        and kept while the file is unchanged). None if it can't be found."""
        uid, path = source.get("uid"), source.get("path")
        open_ = self.assembly_docs()
        doc = next((d for d in open_ if uid and d.uid == uid), None)
        if doc is None and path:
            ap = os.path.abspath(path)
            doc = next((d for d in open_ if d.path and os.path.abspath(d.path) == ap), None)
            if doc is None and os.path.exists(ap) and self._may_load_link(ap):
                cache = self.__dict__.setdefault("_asm_file_cache", {})
                stamp = os.path.getmtime(ap)
                hit = cache.get(ap)
                if hit is not None and hit[0] == stamp:
                    return hit[1]
                depth = self.__dict__.get("_asm_load_depth", 0)
                if depth > 8:
                    return None                       # (a file loop: give up)
                self._asm_load_depth = depth + 1
                try:
                    doc = AssemblyDoc.load(ap, resolver=self._resolve_source)
                    doc.asm_resolver = self._resolve_assembly
                    doc.refresh(solve=False, notify=False)
                finally:
                    self._asm_load_depth = depth
                cache[ap] = (stamp, doc)
        return doc

    def studio_docs(self):
        out = []
        for i in range(self.tabs.count()):
            d = self.docs.get(self.tabs.tabData(i))
            if d is not None and d.kind == "studio":
                out.append(d)
        return out

    def _may_load_link(self, path):
        """Whether a linked file may be read from disk. A plugin's host.open(path, allow=...) checks every link it
        loads; a file it refuses stays refused for the session (later rebuilds don't quietly load it) until it's
        opened from the app. (Upstream's; the fork's links.LinkResolver does the loading: see NEEDS links.py.)"""
        ap = os.path.normcase(os.path.abspath(path))
        blocked = self.__dict__.setdefault("_blocked_links", set())
        check = getattr(self, "_link_check", None)
        if check is not None and ap not in blocked and not check(os.path.abspath(path)):
            blocked.add(ap)
        return ap not in blocked

    def _load_link(self, path, loader):
        """The resolver's file loader: a linked file a plugin's host.open refused is not read (upstream b6ebc59);
        the resolver then treats it as missing."""
        if not self._may_load_link(path):
            raise PermissionError(f"{path}: refused by a plugin's host.open check")
        return loader(path)

    def _find_open_studio(self, uid, path):
        studios = self.studio_docs()
        doc = next((d for d in studios if uid and d.uid == uid), None)
        if doc is None and path:
            ap = os.path.abspath(path)
            doc = next((d for d in studios if d.path and os.path.abspath(d.path) == ap), None)
        return doc

    def _find_open_assembly(self, uid, path):
        asms = [d for d in self.docs.values() if d.kind == "assembly"]
        doc = next((d for d in asms if uid and d.uid == uid), None)
        if doc is None and path:
            ap = os.path.abspath(path)
            doc = next((d for d in asms if d.path and os.path.abspath(d.path) == ap), None)
        return doc

    def studio_by_uid(self, uid, path=None, load=False, show=False):
        """The Part Studio an assembly instance links to: an open tab (by id, then by file), else the file."""
        if show:
            return self._show_studio(uid, path, load)
        return self.resolver.studio_by_uid(uid, path, load=load)

    def _show_studio(self, uid, path, load):
        """studio_by_uid(show=True): switch to the tab if it's already open, else open it in one."""
        doc = self.resolver.studio_by_uid(uid, path)
        if doc is not None:
            self.tabs.setCurrentIndex(self._tab_index(doc))
            return doc
        if load and path and os.path.exists(path):
            self.open_file(path)
            return self.resolver.studio_by_uid(uid, path)
        return None

    def _resolve_source(self, src):
        return self.resolver.resolve_source(src)

    def open_studio_for_link(self, path):
        """Open a Part Studio file in a background tab (keeping the current tab), for inserting from it."""
        self.__dict__.get("_blocked_links", set()).discard(os.path.normcase(os.path.abspath(path)))
        for d in self.studio_docs():
            if d.path and os.path.abspath(d.path) == os.path.abspath(path):
                return d
        build = not self._engine_takes_studios()
        try:
            doc = PartStudioDoc.load(path, build=build)
        except Exception as e:
            QMessageBox.critical(self, APP_NAME, f"Could not open {path}:\n{e}")
            return None
        doc.name = os.path.splitext(os.path.basename(path))[0]
        self._add_tab(doc, switch=False)
        if not build and not self._build_unless_engine_took(doc):
            # the caller inserts its parts next: wait for the worker's build, with the window live
            from .progress import ImportProgress
            prog = ImportProgress(self, f"Opening {os.path.basename(path)}")
            try:
                prog.stage("Building the parts…")
                label = prog.d.labelText()
                self.studio_engine.wait(doc, tick=lambda t: prog.d.setLabelText(f"{label}  ({int(t)} s)"))
            finally:
                prog.close()
        self._add_recent(path)
        return doc

    def _engine_takes_studios(self):
        """True when a Part Studio opened now is built by the engine, not here (#64): the engine is on and has
        not failed. Its file is then loaded unbuilt (`PartStudioDoc.load(build=False)`) and attached at once."""
        eng = self.studio_engine
        return eng is not None and not eng.broken and not eng._closed

    def _build_unless_engine_took(self, doc):
        """After `_add_tab` of a document loaded unbuilt: a Part Studio the engine did not take (a read-only
        version, or the engine failed meanwhile) is built here, as with the engine off. True if it was."""
        if getattr(doc, "kind", "studio") != "studio":
            return False
        eng = self.studio_engine
        if eng is not None and eng.attached(doc):
            return False
        doc.rebuild()
        return True

    def open_dialog(self):
        self._leave_modes()
        from .home import open_dialog_filter
        path, _ = filedlg.getOpenFileName(self, "Open", "", open_dialog_filter(), doc_path=self._doc_path())
        if path:
            self.open_any(path)

    def _doc_path(self):
        """The open tab's file, so a file dialog with no folder remembered starts beside it."""
        return getattr(self.doc, "path", None)

    def open_file(self, path, quiet=False):
        """Open a document in a tab and return it (None if it couldn't be). quiet: raise errors instead of showing
        them (for plugins)."""
        if not quiet:                                  # opened from the app: a plugin's refusal no longer applies
            self.__dict__.get("_blocked_links", set()).discard(os.path.normcase(os.path.abspath(path)))
        # already open? just switch to it
        for key, d in self.docs.items():
            if d.path and os.path.abspath(d.path) == os.path.abspath(path):
                self.tabs.setCurrentIndex(self._tab_index(d))
                return d
        from .progress import ImportProgress
        prog = ImportProgress(self, f"Opening {os.path.basename(path)}")
        try:
            kind = TK.kind_for_path(path)
            # with the engine on, a Part Studio is attached before it builds: its worker builds it, never the window
            unbuilt = kind in (None, "studio") and self._engine_takes_studios()
            prog.stage("Rebuilding the model…")
            self.viewport.progress_cb = prog.step
            from .. import document as _D
            _D.PROGRESS = prog.step
            try:
                if kind == "assembly":
                    doc = AssemblyDoc.load(path, resolver=self._resolve_source)
                elif kind == "drawing":
                    prog.stage("Working out the views…")
                    doc = DrawingDoc.load(path, resolver=self._resolve_drawing_source,
                                          hlr_async=self.dwg.request_exact)
                else:
                    doc = TK.get(kind or "studio").load(path, **({"build": False} if unbuilt else {}))
            except Exception as e:
                prog.close()
                prog = None
                if quiet:
                    raise
                QMessageBox.critical(self, APP_NAME, f"Could not open {path}:\n{e}")
                return None
            doc.name = os.path.splitext(os.path.basename(path))[0]
            self._open_in_tab(doc)
            if unbuilt:
                self._build_unless_engine_took(doc)
            QTimer.singleShot(400, lambda d=doc: self._update_thumbnail(d))
        finally:
            self.viewport.progress_cb = None
            from .. import document as _D
            _D.PROGRESS = None
            if prog is not None:
                prog.close()
        self._add_recent(path)
        return doc

    def _open_in_tab(self, doc):
        """New tab — or reuse the current one if it's still empty."""
        old = self.doc
        if self._is_pristine(old):
            old_key = id(old)
            self._add_tab(doc)
            self.tabs.removeTab(self._tab_index(old))
            self.docs.pop(old_key, None)
            self._views.pop(old_key, None)
        else:
            self._add_tab(doc)
        QTimer.singleShot(60, self._fresh_view)

    def save(self):
        if self.versions_ui.refuse_save():
            return False
        if self._folder_tab(self.doc) is not None:
            return self._save_document()       # refuses by itself while the Document is read-only
        if not self.doc.path:
            return self.save_as()
        if self.is_asm or self.is_dwg:
            links.repair_links(self.resolver, self.doc)
        if self.is_asm:
            unsaved = sorted({s.name for s in self.studio_docs() if not s.path and any(
                i["source"].get("uid") == s.uid for i in self.doc.instances)})
            if unsaved:
                self.status.showMessage("Note: " + ", ".join(unsaved) + " isn't saved yet — the assembly keeps a "
                                        "copy of its parts, but save the Part Studio too so it stays linked", 10000)
        try:
            self.doc.save()
        except OSError as e:
            QMessageBox.critical(self, APP_NAME, f"Could not save:\n{e}")
            return False
        self._on_doc_changed()
        self._update_thumbnail()
        self._add_recent(self.doc.path)
        self._drop_autosave(self.doc)
        self.status.showMessage(f"Saved {self.doc.path}", 4000)
        return True

    def save_as(self):
        if self.versions_ui.refuse_save():
            return False
        if self._folder_tab(self.doc) is not None:       # a Document's tabs save with the Document
            return self._save_document()
        rec = TK.find(getattr(self.doc, "kind", "studio")) or TK.get("studio")
        ext = rec.ext
        filt = f"FreeShape {rec.plural.lower() if rec.kind != 'studio' else 'documents'} (*{ext})"
        path, _ = filedlg.getSaveFileName(self, "Save as", self.doc.path or f"{self.doc.name}{ext}", filt)
        if not path:
            return False
        if not path.lower().endswith(ext):
            path += ext
        self.doc.path = path
        return self.save()

    def import_step(self, into_current=False):
        if self.mode != "idle":
            self._leave_modes()
        path, _ = filedlg.getOpenFileName(self, tr("Import"), "", tr("STEP, BREP or STL files") + " (*.step *.stp *.brep *.brp *.stl);;"
                                          + tr("STEP files") + " (*.step *.stp);;" + tr("BREP files") + " (*.brep *.brp);;"
                                          + tr("STL meshes") + " (*.stl);;" + tr("All files") + " (*)",
                                          doc_path=self._doc_path())
        if path:
            self.import_step_file(path, into_current)

    def insert_canvas(self, path=None):
        """Canvas (I12.3): pick a PNG or JPEG, then the Canvas dialog for it, on the selected plane or flat face (Top
        when none is selected). The dialog is the generic FeatureDialog built from SCHEMAS["canvas"], the one the
        Browser client serves. I12.4's Calibrate button attaches to that dialog (FeatureDialog._build, after the
        schema's rows)."""
        if self._refuse_edit():
            return
        if self.is_asm or self.is_dwg or self.doc is None or getattr(self.doc, "kind", "studio") != "studio":
            self.status.showMessage("A canvas goes in a Part Studio", 5000)
            return
        if self.mode != "idle":
            self._leave_modes()
        path = path or self._pick_canvas_image()
        if not path:
            return
        got = self.read_canvas_image(path)
        if got is None:
            return
        self.start_feature("canvas", preselect=list(self.viewport.selection), params=got)

    def _pick_canvas_image(self):
        """The image file to place (a method of its own, so a test can answer for the file dialog)."""
        path, _ = filedlg.getOpenFileName(self, "Insert canvas", "", "Images (*.png *.jpg *.jpeg);;All files (*)",
                                          doc_path=self._doc_path())
        return path

    def read_canvas_image(self, path):
        """The params a new Canvas starts with for the image file at `path` ({data, filename, width, height}), or None
        after telling the person why it is refused. The refusals are the server's: the byte limit, then
        image_info.check_upload (a PNG or JPEG read from its header, at most MAX_PIXELS); an image the header check
        refuses is never decoded."""
        from .. import image_info as II
        from ..serve import MAX_IMAGE
        try:
            size = os.path.getsize(path)
            if size > MAX_IMAGE:
                raise II.ImageError(f"The image is over {MAX_IMAGE // (1024 * 1024)} MiB")
            with open(path, "rb") as fh:
                raw = fh.read()
            info = II.check_upload(raw)
        except II.ImageError as e:
            QMessageBox.warning(self, APP_NAME, str(e))
            return None
        except OSError as e:
            QMessageBox.warning(self, APP_NAME, f"Cannot read {os.path.basename(path)}: {e.strerror or e}")
            return None
        width, height = info.default_size_mm()
        return {"data": base64.b64encode(raw).decode("ascii"),
                "filename": II.clean_file_name(os.path.basename(path), info.format), "width": width, "height": height}

    def _canvas_picked(self, fid):
        """A click on a Selectable canvas in the 3D view: its row in the feature list is selected."""
        if self.mode != "idle" or self.is_asm or self.is_dwg:
            return
        lst = self.left.features
        for i in range(lst.count()):
            it = lst.item(i)
            if it.data(ROLE_KIND) == "feature" and it.data(ROLE_ID) == fid:
                lst.clearSelection()
                lst.setCurrentItem(it)
                it.setSelected(True)
                lst.scrollToItem(it)
                return

    def open_step_library(self):
        """The Component library browser: one window, kept so its search and scroll position survive."""
        from .step_library_ui import StepLibraryDialog
        d = getattr(self, "_step_library", None)
        if d is None:
            d = self._step_library = StepLibraryDialog(self.settings, self._insert_library_part, self)
        d.show()
        d.raise_()
        d.activateWindow()
        return d

    def _insert_library_part(self, path, into_current):
        """Insert a library part into this tab when it is a Part Studio or an Assembly, else in a new tab."""
        if self._refuse_edit():
            return
        if self.mode != "idle":
            self._leave_modes()
        can_take = self.doc is not None and getattr(self.doc, "kind", "studio") in ("studio", "assembly")
        self.import_step_file(path, into_current and can_take)

    def import_step_file(self, path, into_current=False):
        """Import a STEP, BREP or STL file as an Import feature (in a new tab, or into this one). An STL mesh is
        turned into solids once and kept as exact geometry (upstream); a STEP or BREP is held as the file's blob
        (I4.9) and its build is stored (#74)."""
        if self._refuse_edit():
            return
        from .progress import ImportProgress, read_step_in_background
        fname = os.path.basename(path)
        stl = fname.lower().endswith(".stl")
        if into_current and self.is_asm:
            if stl:
                QMessageBox.information(self, APP_NAME, "An STL mesh goes into a Part Studio: import it there (it "
                                        "becomes a solid part), then insert that part into the assembly.")
                return
            n = self.asm.insert_step(path)
            self.status.showMessage(f"Inserted {n} part(s) from {fname}", 5000)
            return
        if not stl:
            with open(path, "rb") as fh:
                raw = fh.read()
        prog = ImportProgress(self, f"Importing {fname}")
        eng = self.studio_engine
        in_engine = eng is not None and not eng.broken and not into_current
        try:
            if stl:
                try:
                    items = K.import_stl(path, prog.stage)
                except Exception as e:
                    prog.close()
                    QMessageBox.warning(self, APP_NAME, tr("Couldn't import {name}:").format(name=fname) + f"\n{e}")
                    return
                b64, meta = K.pack_import(items)
                doc = self.doc if into_current else step_import.new_studio(fname)
                f = doc.make_feature("import")
                f["name"] = "Import " + fname                 # (a feature name is saved: not translated)
                f["params"] = {"brep": b64, "meta": meta, "filename": fname}
            else:
                # the background read warms this process's STEP cache for a build here; an engine tab's worker
                # reads the file itself, so on that path it would only read a big file twice
                if not in_engine and not F.is_brep_name(fname) and not read_step_in_background(raw, prog, self):
                    self.status.showMessage(tr("Import cancelled"), 5000)
                    return
                doc = self.doc if into_current else step_import.new_studio(fname)
                f = step_import.import_feature(fname, raw, doc)   # holds the file as a blob in doc (I4.9)
            if not into_current:
                doc.units = self.default_units()
            prog.stage("Building the parts…")
            self.viewport.progress_cb = prog.step
            if not into_current:
                doc._thumb_for = os.path.abspath(path)
            if in_engine:
                self._open_in_tab(doc)      # an engine tab first: the import then builds in its worker, not here
            if eng is not None and eng.attached(doc):
                how = self._build_import_in_engine(eng, doc, f, prog)
                if how != "ok":
                    self.status.showMessage("Import cancelled" if how == "cancelled" else "Import failed", 5000)
                    return
            else:
                doc.add_feature(f)
                if not into_current:
                    self._open_in_tab(doc)
        finally:
            self.viewport.progress_cb = None
            prog.close()
        if doc.errors.get(f["id"]):
            QMessageBox.warning(self, APP_NAME, doc.errors[f["id"]])
        QTimer.singleShot(80, self._fresh_view)
        n = len(doc.state.parts)
        self.status.showMessage(f"Imported {fname} — {n} part{'s' if n != 1 else ''}", 5000)
        if not doc.errors.get(f["id"]):
            self._add_recent(path)
            QTimer.singleShot(500, lambda d=doc: self._update_thumbnail(d))

    def _build_import_in_engine(self, eng, doc, f, prog):
        """Add the import feature `f` to `doc`, an engine tab, and wait for its worker to build it with the window
        live: the progress window counts the time and Cancel stops the worker. Should the engine fail meanwhile,
        the import takes itself out before the tabs fall back to building in the window, and says why (a 300 MB
        assembly is not rebuilt on the window's thread behind the person's back). "ok", "cancelled" or "failed"."""
        failed = []

        def drop(why):
            if f in doc.features:
                doc.features.remove(f)
            failed.append(why)
        eng.fail_hooks.append(drop)
        try:
            doc.add_feature(f)
            prog.stage("Building the parts…", cancellable=True)
            label = prog.d.labelText()
            ok = eng.wait(doc, cancelled=prog.d.wasCanceled,
                          tick=lambda s: prog.d.setLabelText(f"{label}  ({int(s)} s)"))
        finally:
            eng.fail_hooks.remove(drop)
        if not ok:
            if f in doc.features:
                doc.features.remove(f)
                doc.rebuild()
            return "cancelled"
        if failed:
            QMessageBox.warning(self, APP_NAME, f"The import stopped: the engine failed ({failed[0]})")
            return "failed"
        return "ok"

    def _stl_options(self, path):
        """Mesh options from the dialog for STL, 3MF and OBJ (no ASCII choice for the last two); None for any
        other file type, False if cancelled."""
        ext = os.path.splitext(path)[1].lower()
        if ext not in (".stl", ".3mf", ".obj"):
            return None
        from .export_dialog import StlOptionsDialog
        return StlOptionsDialog.ask(self, self.settings, ext[1:].upper())

    EXPORT_FORMATS = (("step", "STEP (*.step *.stp)", ".step"), ("stl", "STL (*.stl)", ".stl"),
                      ("3mf", "3MF (*.3mf)", ".3mf"), ("obj", "OBJ (*.obj)", ".obj"),
                      ("brep", "BREP — OpenCascade, exact (*.brep *.brp)", ".brep"))

    def _export_path(self, title, base, fmt_):
        """Ask where to save; returns a path with the chosen format's extension, or None."""
        fmt_ = fmt_ if fmt_ in [k for k, _f, _e in self.EXPORT_FORMATS] else "step"
        filters = ";;".join(f for _k, f, _e in self.EXPORT_FORMATS)
        sel = next(f for k, f, _e in self.EXPORT_FORMATS if k == fmt_)
        ext = next(e for k, _f, e in self.EXPORT_FORMATS if k == fmt_)
        path, chosen = filedlg.getSaveFileName(self, title, base + ext, filters, sel, kind="export",
                                               doc_path=self._doc_path())
        if not path:
            return None
        if not os.path.splitext(path)[1]:
            path += next((e for _k, f, e in self.EXPORT_FORMATS if f == chosen), ".step")
        return path

    def export(self, part_ids, fmt_=None):
        if self.is_dwg:
            self.dwg.export(fmt_ if fmt_ in ("dxf", "pdf", "svg", "png") else None)
            return
        if self.is_asm:
            if not self.doc.instances:
                QMessageBox.information(self, APP_NAME, "Insert some parts first.")
                return
            path = self._export_path("Export assembly", self.doc.name.replace(" ", "_"), fmt_)
            if not path:
                return
            opts = self._stl_options(path)
            if opts is False:
                return
            try:
                self.doc.export(path, options=opts)
                self.status.showMessage(f"Exported {path}", 5000)
            except Exception as e:
                QMessageBox.critical(self, APP_NAME, f"Export failed:\n{e}")
            return
        if not self.doc.state.parts:
            QMessageBox.information(self, APP_NAME, "There are no parts to export yet.")
            return
        base = "part"
        if part_ids and len(part_ids) == 1:
            base = self.doc.state.parts[part_ids[0]].name.replace(" ", "_")
        path = self._export_path("Export", base, fmt_)
        if not path:
            return
        opts = self._stl_options(path)
        if opts is False:
            return
        try:
            self.doc.export(path, part_ids, options=opts)
            skipped = getattr(self.doc, "last_export_skipped", None)
            self.status.showMessage(tr("Exported {path}").format(path=path) + (
                (" (" + (tr("left out 1 surface body: meshes need a solid") if len(skipped) == 1 else
                         tr("left out {n} surface bodies: meshes need a solid").format(n=len(skipped))) + ")")
                if skipped else ""), 5000)
        except Exception as e:
            QMessageBox.critical(self, APP_NAME, f"Export failed:\n{e}")

    def show_about(self):
        from .. import __version__
        QMessageBox.about(self, "About FreeShape", (
            f"<h3>FreeShape {__version__}</h3>"
            "<p>Free, offline, Onshape-style parametric CAD — parts, assemblies, drawings and sheet metal.</p>"
            "<p>Copyright © 2026 Richard Willmott</p>"
            "<p>This program is free software: you can redistribute it and/or modify it under the terms of the "
            "GNU General Public License, version 3 or any later version. It comes with ABSOLUTELY NO WARRANTY. "
            "See the LICENSE file for details.</p>"
            "<p>Built on open-source libraries including the Open CASCADE Technology geometry kernel (LGPL 2.1) "
            "and Qt / PySide6 (LGPL 3) — see THIRD-PARTY-NOTICES.txt.</p>"
            "<p>This build is the aceagles fork — releases and issues: "
            "<a href='https://github.com/aceagles/FreeShape'>github.com/aceagles/FreeShape</a></p>"
            "<p>Based on Richard Willmott's FreeShape: "
            "<a href='https://github.com/richiewillmott/FreeShape'>github.com/richiewillmott/FreeShape</a></p>"))

    # ------------------------------------------------------------------ variables table
    def show_variables(self):
        """Variable ▾ → Variables table: every variable in this Part Studio, editable in place."""
        if self.is_asm or self.is_dwg or self.doc is None:
            return
        from .variables_ui import VariablesTable
        t = getattr(self, "_variables_table", None)
        if t is not None and t.doc is not self.doc:
            t.close()
            t = None
        if t is None:
            t = self._variables_table = VariablesTable(self)
        t.show()
        t.raise_()
        t.activateWindow()

    # ------------------------------------------------------------------ cut list table
    def show_cut_list(self, fid=None):
        """Frame ▾ → Cut list table: the table a Cut list feature made (fid: which one; none: the latest)."""
        if self.is_asm or self.is_dwg or self.doc is None:
            return None
        from .frames_ui import CutListTable
        t = getattr(self, "_cut_list_table", None)
        if t is not None and (t.doc is not self.doc or not t.isVisible()):
            t.close()
            t = None
        if t is None:
            t = self._cut_list_table = CutListTable(self, fid)
        elif fid:
            t._choose(fid)
        t.show()
        t.raise_()
        t.activateWindow()
        return t

    # ------------------------------------------------------------------ copy / paste features
    def copy_features(self, fids=None):
        """Ctrl+C: the features selected in the feature list go on the clipboard (the system one too, so another
        FreeShape window can paste them)."""
        from .. import feature_clipboard as FC
        if self.mode == "sketch" and self.sketcher is not None:
            n = self.sketcher.copy_selection()          # in a sketch: its selected curves (#145)
            self.status.showMessage(tr("Copied {n} sketch item(s) — Ctrl+V pastes them, following the mouse").format(n=n)
                                    if n else tr("Select sketch curves or points to copy them"), 4000)
            return
        if self.is_asm or self.is_dwg or self.mode != "idle" or self.doc is None:
            return
        fids = list(fids) if fids else self.left.features.selected_feature_ids()
        if not fids:
            self.status.showMessage("Select features in the feature list to copy them", 4000)
            return
        payload = FC.copy_features(self.doc, fids)
        self._feature_clip = payload
        QApplication.clipboard().setText(FC.to_text(payload))
        n = len(payload["features"])
        self.status.showMessage(f"Copied {n} feature{'s' if n != 1 else ''} — Ctrl+V pastes them at the rollback "
                                "bar (here or in another Part Studio)", 5000)

    def _clipboard_features(self):
        from .. import feature_clipboard as FC
        got = FC.from_text(QApplication.clipboard().text())
        return got if got is not None else getattr(self, "_feature_clip", None)

    def paste_features(self, index=None):
        """Ctrl+V: copies of the copied features, at the rollback bar (or `index`), one step to undo."""
        from .. import feature_clipboard as FC
        if self.mode == "sketch" and self.sketcher is not None:
            if self.sketcher.paste(self.viewport):      # in a sketch: the copied curves, following the mouse (#145)
                self.status.showMessage(tr("Click to place the copy — Esc takes it away"), 4000)
                self.viewport.update()
            return
        if self.is_asm or self.is_dwg or self.mode != "idle" or self.doc is None:
            return
        payload = self._clipboard_features()
        if payload is None:
            return
        new = FC.paste(self.doc, payload, index)
        if not new:
            return
        bad = [f["name"] for f in new if self.doc.errors.get(f["id"])]
        msg = f"Pasted {len(new)} feature{'s' if len(new) != 1 else ''}"
        if bad:
            msg += f" — {len(bad)} need attention (red in the feature list: pick what they use again)"
        self.status.showMessage(msg, 8000)

    # ------------------------------------------------------------------ variables made on the fly
    def create_variable_before(self, index, name, kind, value):
        """Type an unknown #name in a box → this makes it: a Variable feature inserted at `index` (just before the
        feature being edited), holding `value` (mm / degrees / a number, or an expression text). kind: length,
        angle, number or any. Returns the new feature."""
        from .numparse import fmt
        f = self.doc.make_feature("measure_value")
        mtype = {"length": "fixed_length", "angle": "fixed_angle", "number": "fixed_number"}.get(kind, "expression")
        if isinstance(value, str):
            expr = value
        elif mtype == "fixed_length":
            expr = U.num(float(value))                   # in the document's unit (the variable's unit below)
        else:
            expr = fmt(float(value))
        f["params"].update(name=name, mtype=mtype, expr=expr, unit=U.unit(), aunit="deg")
        f["name"] = f"#{name}"
        self.doc.insert_feature(f, index)
        self.status.showMessage(f"Variable #{name} = {expr}{(' ' + U.unit()) if mtype == 'fixed_length' else ''} "
                                "added before this feature — edit it in the feature list", 8000)
        return f

    def _sketch_new_variable(self, name, kind, value):
        """A sketch dimension used an unknown #name and you said make it: insert it before this sketch."""
        ctx = self.sk_ctx
        if not ctx or self.sketcher is None:
            return None
        self.create_variable_before(ctx["index"], name, kind, value)
        ctx["index"] += 1                                # the sketch now comes one later
        ctx["base"] = self.doc.state_before(ctx["index"])
        self.sketcher.variable_kinds = dict(getattr(ctx["base"], "var_kinds", {}))
        return dict(ctx["base"].vars)

    # ------------------------------------------------------------------ Python scripts
    def _open_docs(self):
        return [d for d in (self.docs.get(self.tabs.tabData(i)) for i in range(self.tabs.count())) if d is not None]

    def _show_error(self, text):
        """An error box that does not stop the program while it is up: shown over the window (and said in the
        status bar), but the call returns at once, so nothing waits on it — a script export that fails half way
        can't leave the window stuck behind a box nobody can answer. Returns the box."""
        box = QMessageBox(QMessageBox.Critical, APP_NAME, text, QMessageBox.Ok, self)
        box.setAttribute(Qt.WA_DeleteOnClose)
        self.status.showMessage(text.replace("\n", " "), 10000)
        box.open()
        return box

    def export_script(self):
        """Document → Export as Python script…: this tab and the tabs linked to it (the Part Studios its assembly
        uses, its drawings …) as one script that builds them all again, variables first."""
        from .. import script as S
        if self.doc is None:
            return
        if self.mode == "sketch":
            self.finish_sketch()
        elif self.mode == "dialog":
            self.status.showMessage("Finish or cancel the feature you're editing first", 5000)
            return
        docs = S.linked(self._open_docs(), self.doc)
        base = self.doc.name.replace(" ", "_") + ".py"
        if getattr(self.doc, "path", None):
            base = os.path.join(os.path.dirname(self.doc.path), os.path.splitext(os.path.basename(self.doc.path))[0]
                                + ".py")
        path, _ = filedlg.getSaveFileName(self, "Export as Python script", base, "Python script (*.py)")
        if not path:
            return
        if not path.lower().endswith(".py"):
            path += ".py"
        try:
            text = S.dump(docs)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
        except Exception as e:
            self._show_error(f"Couldn't write the script:\n{e}")
            return
        names = ", ".join(d.name for d in docs)
        self.status.showMessage(f"Script saved: {os.path.basename(path)} ({names})", 8000)

    def run_script(self, path=None):
        """Document → Run Python script…: run a FreeShape script and open what it builds as new tabs."""
        from .. import script as S
        if not path:
            path, _ = filedlg.getOpenFileName(self, "Run Python script", "", "Python script (*.py)")
            if not path:
                return
            if not getattr(self, "_script_ok", False):
                ok = QMessageBox.question(
                    self, APP_NAME, "A script is a Python program: it can do anything a program on your computer can. "
                    "Only run scripts you trust (ones you exported yourself, say).\n\nRun it?")
                if ok != QMessageBox.Yes:
                    return
                self._script_ok = True
        from .plugin_ui import is_project_script
        if not is_project_script(path):
            # an older-style script that works on the open Part Studio (see PLUGINS.md): run it that way
            from .. import plugins as P
            try:
                P.run_script(path, self)
                self.status.showMessage(f"Ran {os.path.basename(path)}", 5000)
            except Exception as e:
                QMessageBox.warning(self, APP_NAME, f"{os.path.basename(path)} failed:\n\n{type(e).__name__}: {e}")
            self._after_plugin()
            return
        self.status.showMessage(f"Running {os.path.basename(path)}…")
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            ws = S.run_file(path)
            docs = ws.documents()
        except Exception as e:
            QApplication.restoreOverrideCursor()
            import traceback
            tb = traceback.format_exc(limit=6)
            QMessageBox.critical(self, APP_NAME, f"The script stopped with an error:\n{e}\n\n{tb[-1500:]}")
            self.status.clearMessage()
            return
        finally:
            if QApplication.overrideCursor() is not None:
                QApplication.restoreOverrideCursor()
        self._fresh_uids(docs)
        for d in docs:
            self._add_tab(d)
            if getattr(d, "kind", "") in ("assembly", "drawing"):
                d.refresh()                              # now linked through the app's tabs
        errs = ws.errors()
        msg = f"Script built {len(docs)} document(s): " + ", ".join(d.name for d in docs)
        if errs:
            msg += " — some features failed: " + "; ".join(f"{n}: {len(e)}" for n, e in errs.items())
        self.status.showMessage(msg, 10000)
        return docs

    def _fresh_uids(self, docs):
        """Documents a script built get new ids if the originals are open too, so links stay inside the script's
        set (an assembly links to the Part Studio the script made, not the one already open)."""
        import uuid
        open_uids = {getattr(d, "uid", None) for d in self._open_docs()}
        remap = {}
        for d in docs:
            if getattr(d, "uid", None) in open_uids:
                remap[d.uid] = uuid.uuid4().hex
                d.uid = remap[d.uid]
        if not remap:
            return
        for d in docs:
            kind = getattr(d, "kind", "")
            if kind == "assembly":
                for inst in d.instances:
                    src = inst.get("source", {})
                    if src.get("uid") in remap:
                        src["uid"] = remap[src["uid"]]
                for sub in d.subs:
                    src = sub.get("source", {})
                    if src.get("uid") in remap:
                        src["uid"] = remap[src["uid"]]
            elif kind == "drawing" and d.source and d.source.get("uid") in remap:
                d.source["uid"] = remap[d.source["uid"]]

    def show_shortcuts(self):
        """Help → Keyboard shortcuts (or ?): every key, in a table you can search."""
        from .shortcuts_help import ShortcutsDialog
        ShortcutsDialog(self).exec()

    def closeEvent(self, e):
        self._leave_modes()
        self._update_thumbnail()
        for i in range(self.tabs.count()):
            doc = self.docs.get(self.tabs.tabData(i))
            if doc is not None and doc.dirty and self._has_content(doc):
                self.tabs.setCurrentIndex(i)
                if not self._confirm_discard(doc):
                    e.ignore()
                    return
        for doc in self.docs.values():
            self._drop_autosave(doc)
        try:
            os.rmdir(self.autosave_dir())        # only succeeds if it's empty
        except OSError:
            pass
        from .. import plugins as _plugins
        if _plugins._HOST["main"] is self:
            _plugins.host_shutdown()               # plugins' on_shutdown: stop listeners and timers
        if self.studio_engine is not None:
            self.studio_engine.shutdown()
        self._unlock_document()
        e.accept()

    def keyPressEvent(self, e):
        if self.viewport.zoom_window_mode and e.key() == Qt.Key_Escape:
            self.viewport._end_zoom_window()
            return
        # assembly keys (plain shortcuts would steal the same letters from the sketcher)
        if self.is_asm and self.mode == "idle" and not self._edit_locked():
            k, mods = e.key(), e.modifiers()
            if k == Qt.Key_I and not mods:
                self.asm.toggle_insert()
                return
            gz = self.asm.gizmo
            txt = e.text()
            if gz.active() and gz.last is not None and gz.editor is None and txt and txt in "0123456789-.+":
                gz.open_editor(initial=txt)          # typing a number after a drag sets it, no click needed
                return
            if k == Qt.Key_Escape and self.asm.gizmo.inst is not None:
                self.asm.gizmo.clear()
                return
            if mods == Qt.ShiftModifier and k in (Qt.Key_R, Qt.Key_L):
                self.asm.start_mate("revolute" if k == Qt.Key_R else "slider")
                return
        super().keyPressEvent(e)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.section_panel is not None:
            self.section_panel.place()
        if not self.context_bar.isHidden():
            self.context_bar.place()
        if self.measure.isVisible():
            self._selection_changed()


RENDER_MODES = [("shaded_edges", "Shaded with edges"), ("shaded", "Shaded without edges"), ("unshaded", "Unshaded"),
                ("translucent", "Translucent")]
HIDDEN_EDGES = [("removed", "Hidden edges removed"), ("visible", "Hidden edges visible")]
TANGENT_EDGES = [("visible", "Tangent edges visible"), ("hidden", "Tangent edges hidden"),
                 ("phantom", "Tangent edges as phantom lines")]


class _MeasurePanel(QFrame):
    """The measure bar in the bottom-right corner of the graphics area, as in Onshape: the main measurement
    ("Min dist: 107.521 mm") and an (x) button that turns it into a Measure value feature — a #variable driven by
    the picked vertices, edges, faces, parts or sketch entities, re-measured on every rebuild. Clicking the value
    shows every measurement of the selection (angle, ΔX·ΔY·ΔZ, centre to centre …)."""

    def __init__(self, parent, on_create):
        super().__init__(parent)
        self.setObjectName("measurePanel")
        self.setStyleSheet(
            "#measurePanel { background: rgba(255,255,255,235); border: 1px solid %s; border-radius: 5px; }"
            " QLabel { color: %s; }"
            " QToolButton#measureVar { border: 1px solid transparent; border-radius: 4px; padding: 0 4px;"
            "   font-style: italic; font-weight: 600; color: %s; }"
            " QToolButton#measureVar:hover { border-color: %s; background: rgba(0,0,0,18); }"
            % (theme.BORDER, theme.TEXT, theme.TEXT, theme.BORDER))
        v = QVBoxLayout(self)
        v.setContentsMargins(10, 4, 6, 4)
        v.setSpacing(3)
        self.label = QLabel()                # every measurement of the selection (shown on demand)
        v.addWidget(self.label)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.value = QLabel()
        self.value.setCursor(Qt.PointingHandCursor)
        self.value.setToolTip(tr("Click to show all the measurements of the selection"))
        self.value.mousePressEvent = lambda _e: self._toggle()
        row.addWidget(self.value)
        self.create = QToolButton()
        self.create.setObjectName("measureVar")
        self.create.setText("(x)")
        self.create.setToolTip(tr("Create a variable from this measurement — a Measure value feature, driven by the "
                               "selection, that updates when the model changes"))
        self.create.setCursor(Qt.PointingHandCursor)
        self.create.clicked.connect(on_create)
        row.addWidget(self.create)
        v.addLayout(row)
        self.expanded = False
        self._has_head = False

    def enterEvent(self, e):
        # the selection-count badge follows the pointer over the 3D view; it would sit on top of (x) here
        badge = getattr(self.parentWidget(), "count_badge", None)
        if badge is not None:
            badge.hide()
        super().enterEvent(e)

    def _toggle(self):
        self.expanded = not self.expanded
        self.label.setVisible(self.expanded or not self._has_head)
        self._fit()
        p = self.parentWidget()
        if p is not None:
            self.move(p.width() - self.width() - 14, p.height() - self.height() - 14)

    def set_measure(self, head, details_html):
        """head = (label, value text) of the main measurement, or None (then only the details are shown)."""
        self._has_head = head is not None
        self.label.setText(details_html)
        self.label.setVisible(self.expanded or not self._has_head)
        self.value.setVisible(self._has_head)
        self.create.setVisible(self._has_head)
        if head:
            self.value.setText(f"<span style='color:#6a737d'>{head[0]}:</span> <b>{head[1]}</b>")
        self._fit()

    def _fit(self):
        """Resize to the new contents now: the layout is otherwise recalculated later, so a longer value
        (after a shorter one) would be cut off."""
        for wdg in (self.label, self.value, self.create):
            wdg.updateGeometry()
        lay = self.layout()
        lay.invalidate()
        lay.activate()
        self.adjustSize()

    def setText(self, text):
        self.set_measure(None, text)

class _FakeKey:
    """Lets window shortcuts hand a key to the drawing tools."""

    def __init__(self, key):
        self._k = key

    def key(self):
        return self._k

    def modifiers(self):
        return Qt.NoModifier
