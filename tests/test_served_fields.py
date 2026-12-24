"""I3.11: the Hole's Sketch row and the Move dialog in the Browser client.

A Hole's sketch_choice row is served as a standard choice over the sketches above the Hole that hold points or circles
(the desktop's list and labels); choosing one stores what the desktop stores. Move has no hand-built row: its dialog is
standard rows only. The Hole is also made with the desktop's own dialog in MainWindow(engine=True) and the saved tab
files compared. Each test builds its own server on a temp copy of the bracket, so each passes alone by node id."""
import json
import os
import shutil

import pytest

from freeshape import dialog_schema as DSC
from freeshape.engine import process as P
from test_mate_connector_served import BRACKET, Server

PLAIN = DSC.STANDARD_KINDS + DSC.SIMPLE_KINDS
CIRCLE_SKETCH = {"points": {"origin": [0, 0], "c1": [10, 5], "r1": [12, 5]},
                 "entities": {"ci1": {"type": "circle", "c": "c1", "r": 2.0, "construction": False}},
                 "constraints": []}
EMPTY_SKETCH = {"points": {"origin": [0, 0], "p1": [0, 0], "p2": [5, 0]},
                "entities": {"l1": {"type": "line", "p1": "p1", "p2": "p2", "construction": False}}, "constraints": []}


@pytest.fixture
def bracket(tmp_path):
    s = Server(tmp_path, BRACKET)
    try:
        yield s
    finally:
        s.close()


def new_dialog(s, ftype):
    return s.call("POST", s.tab("T1", "features/dialog"), {"type": ftype}, expect=201)


def field(view, key):
    return next(f for f in view["description"]["fields"] if f["key"] == key)


def add_sketch(s, fid, name, sketch):
    feature = {"id": fid, "type": "sketch", "name": name, "suppressed": False,
               "params": {"plane": {"kind": "std", "name": "Top"}, "sketch": sketch}}
    s.edit("T1", {"op": "add_feature", "feature": feature})


def test_a_hole_dialog_has_only_standard_kinds_and_lists_the_sketches_with_points_above_it(bracket):
    s = bracket
    got = new_dialog(s, "hole")
    fields = got["description"]["fields"]
    assert got["description"]["custom"] == [] and all(f["standard"] and f["kind"] in PLAIN for f in fields)
    row = field(got, "sketch")
    assert row["kind"] == "choice" and row["options"] == [["", DSC.HOLE_NO_SKETCH], ["F4", "Hole positions"]]
    assert got["values"]["sketch"]["value"] == "F4"            # the desktop's combo opens on the last sketch listed
    types = {t["type"]: t for t in s.call("GET", s.tab("T1", "features/types"))["types"]}
    assert types["hole"]["standard"] is True and "hole" not in DSC.custom_feature_types()
    opened = s.call("POST", s.tab("T1", "features/F5/dialog"), {}, expect=201)      # the stored Hole sees what is above it
    assert field(opened, "sketch")["options"] == [["", DSC.HOLE_NO_SKETCH], ["F4", "Hole positions"]]
    assert opened["values"]["sketch"]["value"] == "F4"


def test_the_sketch_choice_lists_a_circle_sketch_a_hole_takes_its_size_from_and_skips_one_without_points(bracket):
    s = bracket
    add_sketch(s, "F9", "Bolt circle", CIRCLE_SKETCH)
    add_sketch(s, "F10", "Outline only", EMPTY_SKETCH)
    got = new_dialog(s, "hole")
    assert field(got, "sketch")["options"] == [["", DSC.HOLE_NO_SKETCH], ["F4", "Hole positions"], ["F9", "Bolt circle"]]
    assert got["values"]["sketch"]["value"] == "F9" and got["values"]["standard"]["value"] == "sketch"
    up = s.call("POST", s.tab("T1", f"dialog/{got['dialog']}/update"), {"values": {"sketch": "F4"}})
    assert up["values"]["sketch"]["value"] == "F4"
    up = s.call("POST", s.tab("T1", f"dialog/{got['dialog']}/update"), {"values": {"sketch": ""}})
    assert up["values"]["sketch"]["value"] == ""
    for bad in ("F10", "nope", 3):
        s.call("POST", s.tab("T1", f"dialog/{got['dialog']}/update"), {"values": {"sketch": bad}}, expect=400)


def _desktop_hole(tmp_path, path, sketch):
    """Make the Hole with the desktop's own dialog in MainWindow(engine=True), choosing `sketch` in its combo, then save."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication, QMessageBox
    from freeshape.ui import home as H
    from freeshape.ui import mainwindow as MW
    mp = pytest.MonkeyPatch()
    root = tmp_path / "desk"
    for d in ("autosave", "thumbs", "appdata"):
        os.makedirs(root / d, exist_ok=True)
    mp.setenv("FREESHAPE_DATA_DIR", str(root / "appdata"))
    mp.setenv("FREESHAPE_NO_RECOVERY", "1")
    mp.setenv("FREESHAPE_NO_HOME", "1")
    app = QApplication.instance() or QApplication([])
    mp.setattr(MW.MainWindow, "autosave_root", staticmethod(lambda: str(root / "autosave")))
    mp.setattr(MW.MainWindow, "autosave_dir", classmethod(lambda cls: str(root / "autosave")))
    mp.setattr(H, "thumbs_dir", lambda: str(root / "thumbs"))
    for n in ("warning", "critical", "information"):
        mp.setattr(QMessageBox, n, lambda *a, **k: QMessageBox.Ok)
    w = MW.MainWindow(engine=True)
    try:
        w.settings = QSettings(str(root / "settings.ini"), QSettings.IniFormat)
        w.open_document(path)
        assert w.studio_engine.settle(240)
        w.start_feature("hole")
        w.dialog._choose_sketch(sketch)
        w.dialog.accept()                       # the dialog's own Add: names the Hole by its size, then commits
        assert w.studio_engine.settle(120)
        assert [f["type"] for f in w.doc.features][-1] == "hole"
        app.processEvents()
        assert w.save()
        app.processEvents()
        return w.folder.path
    finally:
        w.studio_engine.shutdown()
        w.close()
        P.SPARES.clear()
        mp.undo()


def _tab_text(path):
    with open(os.path.join(path, "document.json")) as fh:
        entry = next(t for t in json.load(fh)["tabs"] if t["id"] == "T1")
    with open(os.path.join(path, entry["file"])) as fh:
        return json.load(fh)


def test_a_hole_made_in_the_browser_saves_the_bytes_the_desktop_saves(tmp_path):
    web, desk = tmp_path / "web", tmp_path / "desk0"
    s = Server(web, BRACKET)
    shutil.copytree(BRACKET, str(desk))
    try:
        got = new_dialog(s, "hole")
        s.call("POST", s.tab("T1", f"dialog/{got['dialog']}/update"), {"values": {"sketch": "F4"}})
        s.call("POST", s.tab("T1", f"dialog/{got['dialog']}/accept"))
        s.call("POST", f"/documents/{s.doc}/save")
        web_path = s.path
    finally:
        s.close()
    desk_path = _desktop_hole(tmp_path, str(desk), "F4")
    made, want = _tab_text(web_path)["features"][-1], _tab_text(desk_path)["features"][-1]
    assert made["type"] == "hole" and made["params"]["sketch"] == "F4"
    assert json.dumps(made, indent=1) == json.dumps(want, indent=1)


def test_a_move_dialog_has_only_standard_kinds(bracket):
    s = bracket
    types = {t["type"]: t for t in s.call("GET", s.tab("T1", "features/types"))["types"]}
    assert types["move"]["standard"] is True and "move" not in DSC.custom_feature_types()
    got = new_dialog(s, "move")
    assert got["description"]["custom"] == [] and all(f["standard"] and f["kind"] in PLAIN for f in got["description"]["fields"])
