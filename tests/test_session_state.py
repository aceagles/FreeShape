"""I3.1: a tab's state (ok / error and its text) comes from the worker's `state` request, which rebuilds the tab but
encodes no part and builds no mesh. Opening a Document and editing it tessellate nothing; `outputs` and `display`
are built only when asked for, and give the same bytes as when the session built them on open.

The tessellation count is the worker's own (`Encoder.meshes_built`, read through the `meshes_built` worker
request): the session always runs a ProcessEngine, so the encoder that would mesh lives in the tab's worker."""
import base64

import pytest
from conftest import TOP, rect_lines, region_refs, sketch_feature

from freeshape import doc_folder as DF
from freeshape import docstore as DS
from freeshape import links as L
from freeshape.engine import EngineError, TabErrored
from freeshape.engine import process as P
from freeshape.session import DocumentSession
from tests.fixtures import repeated_parts as RP

PARTS = 240
MISSING = "#nope"
GOLDEN = "Unknown variable #nope"      # the extrude's error text, as the tab list showed it before I3.1


def _old_refresh_state(self, tid):
    """DocumentSession._refresh_state as it was before I3.1: the tab's full outputs, meshes included."""
    if tid in self._failed or self._eng is None:
        return
    try:
        self._note(tid, self._eng.outputs(tid))
    except TabErrored as e:
        self._state[tid] = ("crashed", str(e))
    except EngineError as e:
        self._state[tid] = ("error", str(e))


def _box(studio, depth):
    """An extrude of a 20 x 10 sketch, `depth` deep; added as given, so a depth that fails stays in."""
    sid = sketch_feature(studio, lambda s: rect_lines(s, 0, 0, 20, 10), TOP)
    f = studio.make_feature("extrude")
    f["params"].update(regions=region_refs(studio, sid), depth=depth, op="new")
    studio.add_feature(f)
    return f


@pytest.fixture(scope="module")
def document(tmp_path_factory):
    """(store, tab ids, {"box", "bad": the extrude feature id of each}): a MemoryStore Document of the I0.1 fixture imported into a Part Studio, a box studio, an
    Assembly and a Drawing of the box, a Variable Studio, and a studio whose extrude names a missing variable."""
    step = RP.build(tmp_path_factory.mktemp("state") / "repeated.step")
    P.SPARES.clear()
    store = DS.MemoryStore()
    fd = DF.FolderDocument.create_on(store, name="state")
    big = fd.add_tab("studio", "Big")
    big.doc.add_feature({"id": "F1", "type": "import", "name": "Import 1", "suppressed": False,
                         "params": {"data": base64.b64encode(open(step, "rb").read()).decode(),
                                    "filename": "repeated.step"}})
    assert big.doc.errors == {} and len(big.doc.state.parts) == PARTS, big.doc.errors
    box = fd.add_tab("studio", "Box")
    boxf = _box(box.doc, 5)
    assert box.doc.errors == {}, box.doc.errors
    asm = fd.add_tab("assembly", "Asm")
    asm.doc.insert(L.studio_source(box, next(iter(box.doc.state.parts))), name="Box")
    asm.doc.refresh(solve=False, notify=False)
    dwg = fd.add_tab("drawing", "Dwg")
    dwg.doc.source = L.studio_source(box, next(iter(box.doc.state.parts)))
    dwg.doc.refresh(notify=False)
    var = fd.add_tab("variables", "Vars")
    var.doc.add_row("w", "20 mm")
    bad = fd.add_tab("studio", "Bad")
    broken = _box(bad.doc, MISSING)
    assert bad.doc.errors, "the extrude should fail on its missing variable"
    fd.save()
    yield store, {"big": big.id, "box": box.id, "asm": asm.id, "dwg": dwg.id, "vars": var.id, "bad": bad.id}, \
        {"box": boxf["id"], "bad": broken["id"]}
    P.SPARES.clear()


@pytest.fixture
def sessions():
    made = []

    def make(store, old=False):
        if old:
            mp = pytest.MonkeyPatch()
            mp.setattr(DocumentSession, "_refresh_state", _old_refresh_state)
            try:
                s = DocumentSession(store, spares=0)
            finally:
                mp.undo()
            s._refresh_state = _old_refresh_state.__get__(s)      # its edits keep the old behaviour too
        else:
            s = DocumentSession(store, spares=0)
        made.append(s)
        return s

    yield make
    for s in made:
        s.close()
    P.SPARES.clear()


def _meshes(s):
    """{tab id: tessellations its worker has run} for every open tab."""
    return {t["id"]: s._eng.meshes_built(t["id"]) for t in s.tabs() if t["state"] != "failed"}


def test_opening_the_document_builds_no_mesh_and_every_tab_has_its_state(document, sessions):
    store, ids, _ = document
    s = sessions(store)
    by = {t["id"]: t for t in s.tabs()}
    assert all(n == 0 for n in _meshes(s).values()), _meshes(s)
    assert by[ids["big"]]["state"] == "ok" and by[ids["big"]]["error"] is None
    assert [by[ids[k]]["state"] for k in ("box", "asm", "dwg", "vars")] == ["ok"] * 4
    assert by[ids["bad"]]["state"] == "error"
    assert set(s.errors()) == {ids["bad"]}
    st = s._eng.state(ids["big"])
    assert st["kind"] == "studio" and st["errors"] == {} and st["features"] == ["F1"]
    assert s._eng.state(ids["asm"])["features"] == []


def test_a_failing_feature_reports_the_same_error_text_as_before(document, sessions):
    store, ids, _ = document
    new, old = sessions(store), sessions(store, old=True)
    want = {t["id"]: (t["state"], t["error"]) for t in old.tabs()}
    assert old._eng.meshes_built(ids["big"]) > 0 and new._eng.meshes_built(ids["big"]) == 0    # the change itself
    got = {t["id"]: (t["state"], t["error"]) for t in new.tabs()}
    assert got == want
    state, err = got[ids["bad"]]
    assert state == "error" and err == GOLDEN
    # the golden: the first error of the tab's outputs, as the session reported it before I3.1
    out = new.outputs(ids["bad"])
    assert err == next(iter(out.errors.values()))
    assert new._eng.state(ids["bad"])["errors"] == out.errors


def test_an_edit_updates_the_tab_list_without_a_mesh_and_outputs_match_the_old_bytes(document, sessions):
    store, ids, fids = document
    new, old = sessions(store), sessions(store, old=True)
    edits = [(ids["big"], {"op": "rename_feature", "feature": "F1", "name": "Imported"}),
             (ids["box"], {"op": "set_param", "feature": fids["box"], "key": "depth", "value": 8}),
             (ids["bad"], {"op": "set_param", "feature": fids["bad"], "key": "depth", "value": 7})]
    for tab, edit in edits:
        assert new.submit_edit(tab, edit) == old.submit_edit(tab, edit)
    by = {t["id"]: t for t in new.tabs()}
    assert all(n == 0 for n in _meshes(new).values()), _meshes(new)
    assert by[ids["bad"]]["state"] == "ok" and by[ids["bad"]]["dirty"]
    assert [(t["id"], t["state"], t["error"], t["dirty"]) for t in new.tabs()] == \
        [(t["id"], t["state"], t["error"], t["dirty"]) for t in old.tabs()]
    for tid in ids.values():
        if tid in by:
            assert new.outputs_wire(tid) == old.outputs_wire(tid), tid
    assert new._eng.meshes_built(ids["big"]) > 0      # the outputs read did mesh: on request, not on open
