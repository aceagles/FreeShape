"""Run with:  python -m freeshape [file.fshape]"""
import os
import sys


def _deps_ok():
    import importlib.util
    return all(importlib.util.find_spec(m) is not None for m in ("OCP", "PySide6", "OpenGL", "numpy", "ezdxf"))


def _self_test_plugins_and_worker(timeout=180.0):
    """None when the bundled plugins loaded and a worker process rebuilt an example part, else what failed.
    The worker runs on a thread with a time limit: a packaged build that cannot start its workers hangs."""
    import threading
    from freeshape import kernel as K
    from freeshape import pyfeature
    have = {p.id for p in pyfeature.plugins()}
    missing = {"fasteners", "gears", "hardware"} - have
    if missing:
        return "FAILED: bundled plugins missing: " + ", ".join(sorted(missing))
    if not pyfeature.standard_parts():
        return "FAILED: no standard parts registered"
    root = os.path.dirname(os.path.dirname(os.path.abspath(K.__file__)))
    from freeshape import tabkinds
    example = os.path.join(root, "examples", "bracket" + tabkinds.get("studio").ext)
    if not os.path.exists(example):
        return "FAILED: the bracket example is not in the build"
    got = {}

    def run():
        try:
            from freeshape.engine import ProcessEngine
            with ProcessEngine(meshes=False, spares=0) as eng:
                got["parts"] = len(eng.outputs(eng.open_tab(example)).parts)
        except Exception as e:
            import traceback
            got["error"] = "".join(traceback.format_exception(e))

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        return f"FAILED: a worker process did not rebuild a part within {timeout:.0f} s"
    if "error" in got:
        return "FAILED: worker process: " + got["error"]
    if not got.get("parts"):
        return "FAILED: the worker process built no parts"
    return None


def _self_test(out_path):
    """Quick check that the geometry engine and the display libraries load (used after building the .exe)."""
    try:
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
        from freeshape import kernel as K
        box = BRepPrimAPI_MakeBox(10, 20, 30).Shape()
        m = K.tessellate(box)
        from PySide6.QtWidgets import QApplication  # noqa: F401
        from PySide6 import QtOpenGLWidgets, QtSvg  # noqa: F401
        from OpenGL import GL  # noqa: F401
        from freeshape.ui import mainwindow, splash, drawing_ui  # noqa: F401
        from freeshape import drawing, dxf, hlr_worker, interference_worker, sheetmetal  # noqa: F401
        assets = os.path.join(os.path.dirname(os.path.abspath(K.__file__)), "assets", "freeshape.ico")
        ok = abs(K.volume(box) - 6000) < 1e-6 and len(m.tris) > 0 and os.path.exists(assets)
        msg = "OK" if ok else "FAILED: wrong result"
        if ok:
            msg = _self_test_plugins_and_worker() or "OK"
    except Exception as e:
        import traceback
        msg = "FAILED: " + "".join(traceback.format_exception(e))
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write(msg)
    return 0 if msg == "OK" else 1


def _snapshot(w, path):
    """Save the main window, including its OpenGL view, as a picture."""
    try:
        from PySide6.QtCore import QPoint
        from PySide6.QtGui import QPainter
        from PySide6.QtWidgets import QWidget
        img = w.grab().toImage()
        vp = getattr(w, "viewport", None)
        if vp is not None and vp.isVisible():
            p = QPainter(img)
            p.drawImage(vp.mapTo(w, QPoint(0, 0)), vp.grabFramebuffer())
            for ch in vp.findChildren(QWidget):
                if ch.isVisible() and ch.parent() is vp:
                    p.drawPixmap(vp.mapTo(w, ch.pos()), ch.grab())
            p.end()
        img.save(path)
        print(f"[FreeShape] snapshot saved: {path}", flush=True)
    except Exception as e:
        print(f"[FreeShape] snapshot failed: {e}", flush=True)


class _FileOpener:
    """Opens files that macOS hands over with a FileOpen event (Finder double-click, Dock drop)."""

    def __init__(self, app):
        from PySide6.QtCore import QObject, QEvent

        outer = self
        self.pending, self.window = [], None

        class _Filter(QObject):
            def eventFilter(self, obj, ev):
                if ev.type() == QEvent.FileOpen:
                    path = ev.file()
                    if path:
                        if outer.window is not None:
                            outer.window.open_file(path)
                        else:
                            outer.pending.append(path)
                    return True
                return False

        self._filter = _Filter(app)
        app.installEventFilter(self._filter)

    def attach(self, window):
        self.window = window
        while self.pending:
            window.open_file(self.pending.pop(0))


def main():
    if len(sys.argv) >= 2 and sys.argv[1] == "serve":
        # headless: one Document over loopback HTTP (ADR 0010); never imports Qt
        from .serve import main as serve_main
        sys.exit(serve_main(sys.argv[2:]))
    if len(sys.argv) >= 2 and sys.argv[1] == "hosted":
        # operator commands for the hosted store; headless, never imports Qt
        from .hosted.cli import main as hosted_main
        sys.exit(hosted_main(sys.argv[2:]))
    if len(sys.argv) >= 4 and sys.argv[1] == "--step-worker":
        # the packaged .exe runs its own STEP reader this way (there's no separate python.exe to use)
        from .step_worker import run
        run(sys.argv[2], sys.argv[3])
        return
    if len(sys.argv) >= 2 and sys.argv[1] == "--step-thumb-worker":
        from .step_thumb_worker import main as thumb_main
        thumb_main()
        return
    if len(sys.argv) >= 6 and sys.argv[1] == "--hlr-worker":
        from .hlr_worker import run as hlr_run
        hlr_run(*sys.argv[2:6])
        return
    if len(sys.argv) >= 3 and sys.argv[1] == "--interference-worker":
        from .interference_worker import run as interference_run
        interference_run(sys.argv[2])
        return
    if len(sys.argv) >= 3 and sys.argv[1] == "--self-test":
        sys.exit(_self_test(sys.argv[2]))
    if len(sys.argv) >= 4 and sys.argv[1] == "--import-timing":
        from .import_timing import run as import_timing
        sys.exit(import_timing(sys.argv[2], *sys.argv[3:]))
    if len(sys.argv) >= 3 and sys.argv[1] == "--open-timing":
        from .open_timing import run as open_timing
        sys.exit(open_timing(sys.argv[2], *(float(a) for a in sys.argv[3:4])))
    if not getattr(sys, "frozen", False) and not _deps_ok():
        if os.environ.get("FREESHAPE_BOOTSTRAPPED"):
            print("[FreeShape] Requirements are still missing after setup; delete the .venv folder and try again.")
            sys.exit(1)
        # missing requirements: set up the private environment and relaunch from there
        from .bootstrap import launch
        launch(sys.argv[1:])
        return
    os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")
    if sys.platform.startswith("linux") and not os.environ.get("QT_QPA_PLATFORM") and os.environ.get("DISPLAY"):
        # on Wayland desktops use X11 (XWayland): FreeShape's OpenGL drawing goes through GLX there, which works
        # on every Linux graphics driver
        os.environ["QT_QPA_PLATFORM"] = "xcb"
    from PySide6.QtWidgets import QApplication
    from PySide6.QtGui import QSurfaceFormat
    fmt = QSurfaceFormat()
    fmt.setSamples(4)
    fmt.setDepthBufferSize(24)
    QSurfaceFormat.setDefaultFormat(fmt)
    app = QApplication(sys.argv)
    app.setApplicationName("FreeShape")
    from . import gui_gc
    gui_gc.install()            # Qt objects must be freed on this thread: no garbage collection on worker threads
    if sys.platform.startswith("linux"):
        # PyOpenGL must talk to the same OpenGL as Qt: GLX under X11, EGL under Wayland. Left to itself it picks EGL
        # whenever the desktop session is Wayland — even when Qt runs on X11 — and then every drawing call fails
        # with "Attempt to retrieve context when no valid context" (the 3D view goes blank).
        os.environ.setdefault("PYOPENGL_PLATFORM", "egl" if app.platformName().startswith("wayland") else "glx")
    # macOS sends files double-clicked in Finder (or dropped on the Dock icon) as events, not arguments
    opener = _FileOpener(app)
    if sys.platform == "win32":
        # so Windows shows FreeShape's icon in the taskbar instead of Python's
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("FreeShape.App")
        except Exception:
            pass
    # splash first: the geometry kernel takes a few seconds to load, so show something straight away
    splash = None
    if not os.environ.get("FREESHAPE_NO_SPLASH"):
        from .ui.splash import show_splash
        splash = show_splash()

    def step(text, frac):
        if splash is not None:
            splash.step(text, frac)
    step("Loading the geometry kernel…", 0.15)
    from . import kernel  # noqa: F401  (the slow import: OpenCascade)
    step("Loading the interface…", 0.6)
    from .ui.mainwindow import app_icon
    app.setWindowIcon(app_icon())
    from .ui.mainwindow import MainWindow
    from . import pyfeature
    pyfeature.load_user_plugins()
    for where, why in pyfeature.problems():
        print(f"[FreeShape] plugin problem: {where}: {why}", file=sys.stderr)
    path = sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("-psn") else None
    app.processEvents()             # collect a Finder "open this file" event that arrived during start-up
    if path is None and opener.pending:
        path = opener.pending.pop(0)
    step(f"Opening {os.path.basename(path)}…" if path else "Getting the workspace ready…", 0.8)
    w = MainWindow(path, engine=os.environ.get("FREESHAPE_ENGINE") != "0")     # "0": rebuild in the window
    w.show()
    opener.attach(w)
    snap = os.environ.get("FREESHAPE_SNAPSHOT")
    if snap:
        # for automatic tests (e.g. the Mac build on GitHub): save a picture of the window after a while, then quit
        from PySide6.QtCore import QTimer
        delay = int(os.environ.get("FREESHAPE_SNAPSHOT_DELAY", "20000"))
        QTimer.singleShot(delay, lambda: (_snapshot(w, snap), app.quit()))
    if splash is not None:
        splash.finish(w)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
