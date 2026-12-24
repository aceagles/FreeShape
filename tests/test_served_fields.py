"""I3.11: the Hole's Sketch row and the Move dialog in the Browser client.

A Hole's sketch_choice row is served as a standard choice over the sketches above the Hole that hold points or circles
(the desktop's list and labels); choosing one stores what the desktop stores. Move has no hand-built row: its dialog is
standard rows only. The Hole is also made with the desktop's own dialog in MainWindow(engine=True) and the saved tab
files compared. Each test builds its own server on a temp copy of the bracket, so each passes alone by node id."""
import json
import os
import re
import shutil

import pytest

from freeshape import dialog_schema as DSC
from freeshape.engine import process as P
from freeshape.engine import wire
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


# ---------------------------------------------------------------------- I3.12: the Split tools row

from test_serve_feature_coverage import Studio, pick, near, BOX, FRONT   # noqa: E402

RIGHT = {"kind": "std", "name": "Right"}


@pytest.fixture
def studio(tmp_path):
    s = Studio(tmp_path)
    try:
        yield s
    finally:
        s.close()


def split_dialog(s, pid, face_index):
    """A new Split dialog with the box as its part and two tools: the Right plane and one face of the box."""
    face = s.item(pick(pid, "face", face_index), ["face"])
    got = s.start("split", [{"part": pid, "kind": "part"}])
    up = s.call("POST", s.tab(f"dialog/{got['dialog']}/update"),
                {"values": {"tools": [{"kind": "plane", "ref": RIGHT}, face]}})
    assert not up["errors"]
    return got["dialog"], up


def rows_of(up, group):
    return [f for f in up["description"]["fields"] if f.get("group") == group]


def test_a_split_with_a_plane_and_a_face_tool_describes_two_groups_of_standard_rows(studio):
    s = studio
    pid = s.box()
    dialog, up = split_dialog(s, pid, s.face(pid, (1, 0, 0)))
    d = up["description"]
    assert d["custom"] == [] and all(f["standard"] and f["kind"] in PLAIN for f in d["fields"])
    one, two = rows_of(up, "split_tool_0"), rows_of(up, "split_tool_1")
    assert [(f["key"], f["kind"]) for f in one] == [("tool0_name", "info"), ("tool0_both", "check"), ("tool0_flip", "check")]
    assert [(f["key"], f["kind"]) for f in two] == [("tool1_name", "info"), ("tool1_trim", "check"),
                                                    ("tool1_both", "check"), ("tool1_flip", "check")]
    assert one[0]["text"] == "1. Right plane" and two[0]["text"] == "2. Face"
    assert [f["visible"] for f in one[1:]] == [True, False]                  # Flip shows once a side is dropped
    assert up["values"]["tool0_both"]["value"] is True and up["values"]["tool1_trim"]["value"] is False
    types = {t["type"]: t for t in s.types()}
    assert types["split"]["standard"] is True and "split" not in DSC.custom_feature_types()
    gone = s.call("POST", s.tab(f"dialog/{dialog}/update"), {"values": {"tools": [{"kind": "plane", "ref": RIGHT}]}})
    assert [f["key"] for f in gone["description"]["fields"] if re.fullmatch(r"tool\d+_.*", f["key"])] == \
        ["tool0_name", "tool0_both", "tool0_flip"]                           # the rows follow the tools
    s.call("POST", s.tab(f"dialog/{dialog}/update"), {"values": {"tool1_both": False}}, expect=400)


def test_unticking_keep_both_sides_and_flipping_changes_the_split_and_the_arrow_flips_it(studio):
    s = studio
    pid = s.box()
    dialog, _up = split_dialog(s, pid, s.face(pid, (1, 0, 0)))
    up = s.call("POST", s.tab(f"dialog/{dialog}/update"), {"values": {"tool0_both": False}})
    assert rows_of(up, "split_tool_0")[2]["visible"] is True
    up = s.call("POST", s.tab(f"dialog/{dialog}/update"), {"values": {"tool0_flip": True}})
    assert up["values"]["tool0_both"]["value"] is False and up["values"]["tool0_flip"]["value"] is True
    import time
    deadline = time.monotonic() + 120                # the preview is built off the request; poll for its answer
    while True:
        status, raw = s.request("GET", s.tab(f"dialog/{dialog}/preview"))
        if status == 200 and wire.from_wire(raw).manipulators:
            break
        assert time.monotonic() < deadline, (status, raw)
        time.sleep(0.2)
    (arrow,) = wire.from_wire(raw).manipulators                  # one arrow: the Right plane keeps one side, the face both
    assert arrow["field"] == "tool0_arrow" and arrow["flip"] == "tool0_flip" and arrow["label"] == "Keep 1"
    assert arrow["value"] < 0                                    # drawn on the flipped side
    up = s.call("POST", s.tab(f"dialog/{dialog}/update"), {"values": {"tool0_arrow": 5, "tool0_flip": False}})
    assert up["errors"] == {} and up["values"]["tool0_flip"]["value"] is False       # a drag sends length and side


def _desktop_split(tmp_path, path, pid, items, steps):
    """Make the Split with the desktop's own dialog in MainWindow(engine=True), then save."""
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
        w.start_feature("split")
        d = w.dialog
        d.fields["parts"].items = [("part", pid)]
        d.fields["tools"].items = [(k, r) for k, r in items]
        d._fields_changed()
        for i, key, value in steps:
            d._split_set(i, key, value)
        app.processEvents()
        d.accept()
        assert w.studio_engine.settle(120)
        assert [f["type"] for f in w.doc.features][-1] == "split"
        app.processEvents()
        assert w.save()
        app.processEvents()
        return w.folder.path
    finally:
        w.studio_engine.shutdown()
        w.close()
        P.SPARES.clear()
        mp.undo()


def test_a_split_made_in_the_browser_saves_the_bytes_the_desktop_saves(tmp_path):
    s = Studio(tmp_path / "web")
    try:
        pid = s.box()
        face = s.item(pick(pid, "face", s.face(pid, (1, 0, 0))), ["face"])
        s.call("POST", f"/documents/{s.doc}/save")
        shutil.copytree(os.path.join(s.root, "Doc"), str(tmp_path / "desk0"),
                        ignore=shutil.ignore_patterns(".freeshape-lock*"))       # the server holds the lock
        dialog, _up = split_dialog(s, pid, s.face(pid, (1, 0, 0)))
        for change in ({"tool0_both": False}, {"tool0_flip": True}):
            s.call("POST", s.tab(f"dialog/{dialog}/update"), {"values": change})
        s.call("POST", s.tab(f"dialog/{dialog}/update"), {"values": {"tool1_trim": True}})
        s.call("POST", s.tab(f"dialog/{dialog}/accept"))
        s.call("POST", f"/documents/{s.doc}/save")
        web_path = os.path.join(s.root, "Doc")
    finally:
        s.close()
    desk_path = _desktop_split(tmp_path, str(tmp_path / "desk0"), pid,
                               [("plane", RIGHT), (face["kind"], face["ref"])],
                               [(0, "both", False), (0, "flip", None), (1, "trim", True)])
    made, want = _tab_text(web_path)["features"][-1], _tab_text(desk_path)["features"][-1]
    assert made["type"] == "split" and made["params"]["tools"][0] == {"kind": "plane", "ref": RIGHT, "both": False, "flip": True}
    assert json.dumps(made, indent=1) == json.dumps(want, indent=1)


# ---------------------------------------------------------------------- I3.13: the Fill edges row

def open_box(s):
    """A box with its top face removed (a surface part), and the four edges of the opening as selection items."""
    pid = s.box()
    s.drive("delete_face", [pick(pid, "face", s.face(pid, (0, 0, 1)))], {"mode": "open"})
    rim = [s.item(pick(pid, "edge", i), ["edge"]) for i in s.edges_where(pid, (1, 0, 0), lambda c: c[2] > 19)
           + s.edges_where(pid, (0, 1, 0), lambda c: c[2] > 19)]
    assert len(rim) == 4
    return pid, rim


def fill_dialog(s, rim):
    got = s.start("fill")
    up = s.call("POST", s.tab(f"dialog/{got['dialog']}/update"), {"values": {"edges": rim}})
    assert not up["errors"]
    return got["dialog"], up


def test_a_fill_over_a_four_edge_hole_describes_four_continuity_choices(studio):
    s = studio
    _pid, rim = open_box(s)
    dialog, up = fill_dialog(s, rim)
    d = up["description"]
    assert d["custom"] == [] and all(f["standard"] and f["kind"] in PLAIN for f in d["fields"])
    for i in range(4):
        rows = rows_of(up, f"fill_edge_{i}")
        assert [(f["key"], f["kind"]) for f in rows] == [(f"edge{i}_name", "info"), (f"edge{i}_continuity", "choice")]
        assert rows[0]["text"] == f"{i + 1}. Edge" and rows[1]["options"] == [["position", "Position"], ["tangency", "Tangency"]]
        assert up["values"][f"edge{i}_continuity"]["value"] == "position"
    types = {t["type"]: t for t in s.types()}
    assert types["fill"]["standard"] is True and not {"fill", "hole", "split"} & set(DSC.custom_feature_types())
    up = s.call("POST", s.tab(f"dialog/{dialog}/update"), {"values": {"edge1_continuity": "tangency"}})
    assert [up["values"][f"edge{i}_continuity"]["value"] for i in range(4)] == ["position", "tangency", "position", "position"]
    s.call("POST", s.tab(f"dialog/{dialog}/update"), {"values": {"edge0_continuity": "curvature"}}, expect=400)
    s.call("POST", s.tab(f"dialog/{dialog}/update"), {"values": {"edge4_continuity": "tangency"}}, expect=400)
    up = s.call("POST", s.tab(f"dialog/{dialog}/update"), {"values": {"edges": rim[1:]}})       # the rows follow the edges
    assert [f["key"] for f in up["description"]["fields"] if re.fullmatch(r"edge\d+_.*", f["key"])] == \
        [f"edge{i}_{w}" for i in range(3) for w in ("name", "continuity")]
    assert [up["values"][f"edge{i}_continuity"]["value"] for i in range(3)] == ["tangency", "position", "position"]
    s.call("POST", s.tab(f"dialog/{dialog}/update"), {"values": {"edge3_continuity": "tangency"}}, expect=400)


def _desktop_fill(tmp_path, path, items, ticks):
    """Make the Fill with the desktop's own dialog in MainWindow(engine=True), then save."""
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
        w.start_feature("fill")
        d = w.dialog
        d.fields["edges"].items = [(k, r) for k, r in items]
        d._fields_changed()
        for i, on in ticks:
            d._fill_set(i, on)
        app.processEvents()
        d.accept()
        assert w.studio_engine.settle(120)
        assert [f["type"] for f in w.doc.features][-1] == "fill"
        app.processEvents()
        assert w.save()
        app.processEvents()
        return w.folder.path
    finally:
        w.studio_engine.shutdown()
        w.close()
        P.SPARES.clear()
        mp.undo()


def test_a_fill_made_in_the_browser_saves_the_bytes_the_desktop_saves(tmp_path):
    s = Studio(tmp_path / "web")
    try:
        _pid, rim = open_box(s)
        s.call("POST", f"/documents/{s.doc}/save")
        shutil.copytree(os.path.join(s.root, "Doc"), str(tmp_path / "desk0"),
                        ignore=shutil.ignore_patterns(".freeshape-lock*"))       # the server holds the lock
        dialog, _up = fill_dialog(s, rim)
        s.call("POST", s.tab(f"dialog/{dialog}/update"), {"values": {"edge0_continuity": "tangency"}})
        s.call("POST", s.tab(f"dialog/{dialog}/accept"))
        s.call("POST", f"/documents/{s.doc}/save")
        web_path = os.path.join(s.root, "Doc")
    finally:
        s.close()
    desk_path = _desktop_fill(tmp_path, str(tmp_path / "desk0"), [(i["kind"], i["ref"]) for i in rim], [(0, True)])
    made, want = _tab_text(web_path)["features"][-1], _tab_text(desk_path)["features"][-1]
    assert made["type"] == "fill" and made["params"]["edges"][0]["continuity"] == "tangency"
    assert [e["continuity"] for e in made["params"]["edges"]] == ["tangency", "position", "position", "position"]
    assert json.dumps(made, indent=1) == json.dumps(want, indent=1)
