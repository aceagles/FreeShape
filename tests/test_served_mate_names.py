"""FS-78: a mate made through the engine (the browser client's path) stores the persistent Element name of each picked
face or edge, as a desktop-made mate does (LinkResolver.resolve_named). After the Part Studio is edited so its edges
renumber, the mate finds its edge by name and is not flagged recovered. Each test copies the hinge example and passes
alone by node id."""
import copy
import json
import os
import shutil

import pytest

from freeshape import mate_session as MS
from freeshape.engine import InProcessEngine, ProcessEngine

PLATE, ARM = "I1", "I2"
PLATE_PART, ARM_PART = "F2/1", "F4/1"
PLATE_PIN_EDGE, ARM_PIN_EDGE = 14, 13          # 0-based: the circular pin edges of the hinge's Revolute 1
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HINGE = os.path.join(ROOT, "examples", "documents", "hinge")
PICKS = [{"instance": PLATE, "kind": "edge", "index": PLATE_PIN_EDGE + 1},
         {"instance": ARM, "kind": "edge", "index": ARM_PIN_EDGE + 1}]


def _open(engine_class, tmp_path):
    """(engine, studio tab, assembly tab, the copy's folder) on a copy of the hinge Document."""
    folder = str(tmp_path / "Hinge")
    shutil.copytree(HINGE, folder)
    eng = engine_class()
    stab = eng.open_tab(os.path.join(folder, "hinge_parts.fshape"), tab="T1")
    tab = eng.open_tab(os.path.join(folder, "hinge.fasm"), tab="T2")
    return eng, stab, tab, folder


def _make_mate(eng, tab):
    """A Revolute on the pin edges through the engine's mate dialog: the served path. Returns the accepted mate."""
    eng.submit_edit(tab, {"op": "delete_mates", "ids": [m.id for m in eng.outputs(tab).mates]})
    eng.mate_dialog_open(tab, "d1", {"type": "revolute", "picks": MS.parse_picks(PICKS)})
    edit = eng.mate_dialog_result(tab, "d1")
    eng.submit_edit(tab, edit)
    eng.mate_dialog_close(tab, "d1")
    return edit["mate"]


def _studio_name(eng, stab, pid, index):
    """The Element name the Part Studio gives edge `index` (0-based) of part `pid`: what LinkResolver.resolve_named, the
    desktop's lookup, hands a desktop-made mate."""
    return next(p for p in eng.outputs(stab).parts if p.id == pid).names["edge"].get(index + 1)


def _notch_the_plate(eng, stab, folder):
    """A V notch in the Plate sketch's right side (its line l6 replaced by two through a new point): the plate gains
    faces and edges ahead of the pin hole's, so its edges renumber, and the pin hole (circle c10) keeps its name
    (section 9, "Sketch curve added")."""
    with open(os.path.join(folder, "hinge_parts.fshape")) as fh:
        plate = copy.deepcopy(next(f for f in json.load(fh)["features"] if f["id"] == "F1"))
    sk = plate["params"]["sketch"]
    sk["points"]["p90"] = [55.0, 20.0]
    sk["entities"]["l6"] = {"type": "line", "p1": "p2", "p2": "p90", "construction": False}
    sk["entities"]["l91"] = {"type": "line", "p1": "p90", "p2": "p3", "construction": False}
    eng.submit_edit(stab, {"op": "replace_feature", "feature": plate})
    assert not eng.outputs(stab).errors, eng.outputs(stab).errors


def _plate_end(eng, tab, mid):
    return next(m for m in eng.outputs(tab).mates if m.id == mid).a


@pytest.mark.parametrize("engine_class", [InProcessEngine, ProcessEngine], ids=["inprocess", "process"])
def test_an_engine_made_mate_stores_element_names_and_holds_by_name_after_the_studio_changes(tmp_path, engine_class):
    eng, stab, tab, folder = _open(engine_class, tmp_path)
    try:
        mate = _make_mate(eng, tab)
        # the stored references carry the names a desktop-made mate carries, in the saved data too
        assert mate["a"]["ref"].get("name") == _studio_name(eng, stab, PLATE_PART, PLATE_PIN_EDGE)
        assert mate["b"]["ref"].get("name") == _studio_name(eng, stab, ARM_PART, ARM_PIN_EDGE)
        assert mate["a"]["ref"]["name"] and mate["b"]["ref"]["name"]
        saved = next(m for m in json.loads(eng.tab_data(tab))["mates"] if m["id"] == mate["id"])
        assert (saved["a"]["ref"]["name"], saved["b"]["ref"]["name"]) == (mate["a"]["ref"]["name"],
                                                                         mate["b"]["ref"]["name"])
        before = _plate_end(eng, tab, mate["id"])
        assert before.index == PLATE_PIN_EDGE + 1

        _notch_the_plate(eng, stab, folder)
        out = eng.outputs(tab)
        assert mate["id"] not in out.errors, out.errors
        after = _plate_end(eng, tab, mate["id"])
        assert after.index != before.index, "the notch did not renumber the plate's edges: the test proves nothing"
        assert after.frame["what"] == before.frame["what"]
        assert all(abs(x - y) < 1e-6 for x, y in zip(after.frame["o"], before.frame["o"]))
        if engine_class is InProcessEngine:
            assert eng._get(tab).doc.recovered_connectors() == []       # found by name, not by signature
    finally:
        eng.close()


def test_a_mate_made_without_the_engines_name_resolver_is_nameless_and_recovered(tmp_path):
    """The control: the defect FS-78 fixed, reproduced by taking the resolver away while the mate is made. The mate is
    then read where the part's names are known (as on the desktop, or on the engine since the fix): found by signature
    and flagged recovered, which the test above shows does not happen to a mate made with the resolver."""
    eng, stab, tab, folder = _open(InProcessEngine, tmp_path)
    try:
        doc = eng._get(tab).doc
        resolver, doc.named_resolver = doc.named_resolver, None
        mate = _make_mate(eng, tab)
        assert "name" not in mate["a"]["ref"] and "name" not in mate["b"]["ref"]
        doc.named_resolver = resolver
        _notch_the_plate(eng, stab, folder)
        eng.outputs(tab)
        assert (mate["id"], "a") in eng._get(tab).doc.recovered_connectors()
    finally:
        eng.close()
