"""#87: the Mate connector dialog, as Onshape's — the face under the mouse shows every place a connector can go
on it; a click on the face puts it at the place nearest the click; Shift over a face locks it so you can move to a
place and click it."""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

import numpy as np  # noqa: E402

from freeshape import kernel as K  # noqa: E402


def _open():
    from test_nav import _window
    app, w, vp = _window()
    w.show()
    pid = next(iter(w.doc.state.parts))
    shape = w.doc.state.parts[pid].shape
    top = next(i for i, f in enumerate(K.faces(shape)) if K.face_info(f).get("n") and K.face_info(f)["n"][2] > .99)
    w.start_feature("mate_connector")
    app.processEvents()
    return app, w, vp, w.dialog, pid, top


def _hover(vp, pick, xyz):
    """The mouse comes over the face at a point: its snap dots show."""
    sx, sy, _ = vp.cam.to_screen(np.array(xyz, float))
    vp._hover_xy = (float(sx), float(sy))
    vp._update_snaps(pick, float(sx), float(sy))


def _connector_origin(w):
    f = next(g for g in w.doc.features if g["type"] == "mate_connector")
    assert w.doc.errors.get(f["id"]) is None, w.doc.errors
    return np.array(w.doc.state.connectors[f["id"]]["frame"]["o"], float)


# The fork's Mate connector dialog (card 8: its connector model is the base). The places a connector can go on the
# hovered face are the viewport's snap dots (dialog.snap_candidates); the dot under the mouse is the one a click takes.

def test_hovering_a_face_shows_its_places_and_a_click_takes_the_one_under_the_mouse():
    from freeshape.ui.viewport import Pick
    app, w, vp, d, pid, top = _open()
    pick = Pick("face", (pid, top))
    _hover(vp, pick, (20, 15, 10))
    assert len(vp.snap_points) >= 5                        # corners, edge middles, centre … of the top face
    corner = min(vp.snap_points, key=lambda c: np.linalg.norm(np.asarray(c["pw"], float) - [40, 30, 10.0]))
    sx, sy, _ = vp.cam.to_screen(np.asarray(corner["pw"], float))
    vp._hover_xy = (float(sx) + 2, float(sy) + 2)          # the mouse moves to the corner at (40, 30): its dot lights
    vp._do_hover()
    assert vp.snap_hi is corner
    vp.last_click = vp._hover_xy
    d.handle_pick(pick)
    assert d.fields["element"].items[0][0] == "face" and d.feature["params"]["snap"] is not None
    w.commit_dialog()
    app.processEvents()
    assert np.allclose(_connector_origin(w), [40, 30, 10])  # the connector is on that corner, not the default place


def test_shift_locks_the_hovered_face_and_a_place_can_be_clicked():
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import QApplication
    from freeshape.ui.viewport import Pick
    app, w, vp, d, pid, top = _open()
    pick = Pick("face", (pid, top))
    _hover(vp, pick, (20, 15, 10))
    dots = list(vp.snap_points)
    QApplication.sendEvent(vp, QKeyEvent(QEvent.KeyPress, Qt.Key_Shift, Qt.ShiftModifier))
    assert vp.snap_lock
    vp._hover_xy = (1.0, 1.0)                              # moving off the face doesn't lose it while locked
    vp._do_hover()
    assert vp.snap_base == pick and len(vp.snap_points) == len(dots)
    dot = vp.snap_points[2]
    sx, sy, _ = vp.cam.to_screen(np.asarray(dot["pw"], float))
    vp._hover_xy = (float(sx), float(sy))
    vp._do_hover()
    assert vp.snap_hi is not None
    want = np.asarray(vp.snap_hi["pw"], float)
    vp.last_click = vp._hover_xy
    d.handle_pick(pick)
    QApplication.sendEvent(vp, QKeyEvent(QEvent.KeyRelease, Qt.Key_Shift, Qt.NoModifier))
    app.processEvents()
    assert not vp.snap_lock
    w.commit_dialog()
    app.processEvents()
    assert np.allclose(_connector_origin(w), want)
