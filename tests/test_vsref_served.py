"""I1.4: the Variable Studio reference's dialog over HTTP, its rows described with standard kinds.

A Document with Variable Studio V (h = 12 mm, g = 5 mm, k = 2) and Part Studio A holding one sketch. Each test stands
up its own server on a temp copy and drives the dialog as the Browser client does. One test makes the same reference
with the desktop's own dialog in MainWindow(engine=True) and compares the saved tab file bytes."""
import json
import os
import shutil

import pytest

from conftest import rect_lines, region_refs, sketch_feature
from test_serve_derived_dialog import Server, field, value

from freeshape import dialog_schema as DSC
from freeshape import doc_folder as DF
from freeshape import doc_registry as R
from freeshape import kernel as K
from freeshape.engine import process as P

REF = "variable_studio_ref"
SCOPED = ("⚠ This reference reads another Document or a Version of this one: change that on the desktop. "
          "Choose a Variable Studio here to read this Document instead.")


def _base(tmp_path):
    """The Document folder: tabs V (Variable Studio) and A (Part Studio with a sketch). Returns (path, V id, A id,
    sketch id, the sketch's region refs)."""
    root = tmp_path / "base"
    os.makedirs(root)
    fd = DF.FolderDocument.create(str(root / "Doc"), registry=R.default_registry())
    v = fd.add_tab("variables", "V")
    for n, e in (("h", "12 mm"), ("g", "5 mm"), ("k", "2")):
        v.doc.add_row(n, e)
    a = fd.add_tab("studio", "A")
    sid = sketch_feature(a.doc, lambda s: rect_lines(s, 0, 0, 10, 10))
    regions = region_refs(a.doc, sid)
    fd.save()
    return fd.path, v.id, a.id, sid, regions


@pytest.fixture
def base(tmp_path):
    yield _base(tmp_path)
    P.SPARES.clear()


@pytest.fixture
def srv(tmp_path, base):
    path = base[0]
    s = Server(tmp_path / "srv", path)
    try:
        yield s
    finally:
        s.close()


def _new(s, tab):
    return s.call("POST", s.tab(tab, "features/dialog"), {"type": REF}, expect=201)


def _kinds(view):
    return {f["key"]: f["kind"] for f in view["description"]["fields"]}


def _saved_refs(s, tab):
    """The params of every reference in `tab`, as the saved tab file holds them."""
    s.call("POST", f"/documents/{s.doc}/save")
    return [f["params"] for f in json.loads(_tab_bytes(s.path, tab))["features"] if f["type"] == REF]


def _height(s, tab):
    out = s.outputs(tab)
    assert not out.errors, out.errors
    lo, hi = K.bbox(K.shape_from_brep(out.parts[0].brep))
    return round(float(hi[2] - lo[2]), 6)


def test_describe_through_the_session_gives_only_standard_kinds_and_the_type_is_served(srv, base):
    _path, v, a, _sid, _regions = base
    assert REF not in DSC.custom_feature_types()
    assert REF in DSC.SERVED_TYPES
    got = _new(srv, a)
    desc = got["description"]
    assert desc["custom"] == [] and all(f["standard"] for f in desc["fields"])
    assert _kinds(got) == {"source": "choice", "_note": "info", "names": "ticks"}
    assert field(got, "source")["options"] == [[v, "V"]]
    assert value(got, "source") == v, "the desktop's combo starts on the first Variable Studio"
    assert field(got, "names")["options"] == [["h", "h"], ["g", "g"], ["k", "k"]]
    assert value(got, "names") == ["h", "g", "k"]


def test_choosing_a_studio_and_ticking_h_saves_the_params_the_desktop_writes(srv, base):
    _path, v, a, _sid, _regions = base
    first = _new(srv, a)
    assert value(srv.update(first["dialog"], {"names": ["h"]}, tab=a), "names") == ["h"]
    got2 = _new(srv, a)
    srv.update(got2["dialog"], {"source": v}, tab=a)
    srv.update(got2["dialog"], {"names": ["h", "g", "k"]}, tab=a)
    srv.accept(got2["dialog"], tab=a)
    assert _saved_refs(srv, a) == [{"source": {"kind": "variables", "tab": v, "name": "V"}}], \
        "every name ticked: no names key"


def test_a_scoped_source_shows_the_desktops_words_and_is_not_offered_here(srv, base):
    _path, v, a, _sid, _regions = base
    feat = {"id": "R1", "type": REF, "name": "Variables", "suppressed": False,
            "params": {"source": {"kind": "variables", "tab": "VX", "name": "Other", "document": "d-1",
                                  "version": "v1"}}}
    srv.edit(a, {"op": "add_feature", "feature": feat})
    got = srv.open("R1", tab=a)
    note = field(got, "_note")
    assert note["text"] == SCOPED
    src = field(got, "source")
    assert ["VX", "Other (Desktop only for now)"] in src["options"] and src["disabled"] == {"VX": "Desktop only for now"}
    assert value(srv.update(got["dialog"], {"names": []}, tab=a), "source") == "VX", "the scoped source is untouched"


def test_an_extrude_of_depth_h_builds_to_the_rows_value_and_a_later_local_variable_overrides_it(srv, base):
    _path, v, a, sid, regions = base
    got = _new(srv, a)
    srv.update(got["dialog"], {"names": ["h"]}, tab=a)
    srv.accept(got["dialog"], tab=a)
    assert [p["names"] for p in _saved_refs(srv, a)] == [["h"]]
    ext = {"id": "X1", "type": "extrude", "name": "Extrude", "suppressed": False,
           "params": {"regions": regions, "depth": "#h", "op": "new"}}
    srv.edit(a, {"op": "add_feature", "feature": ext})
    assert _height(srv, a) == 12
    local = {"id": "L1", "type": "variable", "name": "Local", "suppressed": False, "params": {"name": "h", "expr": "7"}}
    at = [f.id for f in srv.outputs(a).features].index("X1")
    srv.edit(a, {"op": "add_feature", "feature": local, "index": at})
    assert _height(srv, a) == 7


def _tab_bytes(path, tab):
    with open(os.path.join(path, "document.json")) as fh:
        entry = next(t for t in json.load(fh)["tabs"] if t["id"] == tab)
    with open(os.path.join(path, entry["file"]), "rb") as fh:
        return fh.read()


def _desktop_ref(tmp_path, path, tab, keep):
    """Add the reference to Part Studio `tab` with the desktop's own dialog, ticking only `keep`, then save."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtCore import QSettings, Qt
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
    for name in ("warning", "critical", "information"):
        mp.setattr(QMessageBox, name, lambda *a, **k: QMessageBox.Ok)
    w = MW.MainWindow(engine=True)
    try:
        w.settings = QSettings(str(root / "settings.ini"), QSettings.IniFormat)
        w.open_document(path)
        assert w.studio_engine.settle(240)
        use = w.folder.tab(tab)
        w.tabs.setCurrentIndex(w._tab_index(use.doc))
        assert w.studio_engine.settle(60)
        w.start_feature(REF)
        lst = w.dialog.widgets["names"]
        for i in range(lst.count()):
            if lst.item(i).data(Qt.UserRole) not in keep:
                lst.item(i).setCheckState(Qt.Unchecked)
        w.commit_dialog()
        assert w.studio_engine.settle(120)
        app.processEvents()
        assert w.save()
        app.processEvents()
        return w.folder.path
    finally:
        w.studio_engine.shutdown()
        w.close()
        P.SPARES.clear()
        mp.undo()


def test_the_browser_saves_the_bytes_the_desktop_saves_for_the_same_choices(tmp_path, base):
    path, v, a, _sid, _regions = base
    web, desk = str(tmp_path / "web" / "Doc"), str(tmp_path / "desk" / "Doc")
    shutil.copytree(path, web)
    shutil.copytree(path, desk)
    s = Server(tmp_path / "srv", web)
    try:
        got = _new(s, a)
        s.update(got["dialog"], {"source": v}, tab=a)
        s.update(got["dialog"], {"names": ["h"]}, tab=a)
        s.accept(got["dialog"], tab=a)
        s.call("POST", f"/documents/{s.doc}/save")
    finally:
        s.close()
    desk = _desktop_ref(tmp_path, desk, a, ("h",))
    made, want = json.loads(_tab_bytes(web, a)), json.loads(_tab_bytes(desk, a))
    assert made["features"][-1]["params"] == {"source": {"kind": "variables", "tab": v, "name": "V"}, "names": ["h"]}
    assert json.dumps(made["features"], indent=1) == json.dumps(want["features"], indent=1)
    assert _tab_bytes(web, a) == _tab_bytes(desk, a)
