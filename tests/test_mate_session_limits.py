"""Mate limits in the served mate dialog (I2.1): `limit.<dof>.min|max` update keys of freeshape/mate_session.py. No Qt.
Each test opens its own copy of the hinge example's Assembly, so each passes alone by node id."""
import os

import pytest

from conftest import EXAMPLES_DIR
from freeshape import mate_session as MS
from freeshape.engine import InProcessEngine

HINGE_ASM = os.path.join(EXAMPLES_DIR, "hinge.fasm")
PLATE_EDGE = {"instance": "I1", "kind": "edge", "index": 15}      # the hinge's pin edges, 1-based
ARM_EDGE = {"instance": "I2", "kind": "edge", "index": 14}


def _open():
    eng = InProcessEngine()
    tab = eng.open_tab(HINGE_ASM)
    eng.submit_edit(tab, {"op": "delete_mates", "ids": [m.id for m in eng.outputs(tab).mates]})
    return eng, tab, eng._get(tab).doc


def _revolute(doc):
    s = MS.MateSession.start(doc, "revolute")
    s.pick_element("a", "I1", "edge", 14)
    s.pick_element("b", "I2", "edge", 13)
    return s


def test_revolute_limits_are_stored_as_set_limits_stores_them():
    eng, _tab, doc = _open()
    try:
        s = _revolute(doc)
        assert s.view()["limits"] == [{"dof": "rz", "label": "Rotation", "unit": "°", "min": None, "max": None}]
        assert s.apply(MS.parse_changes({"limit.rz.min": 0, "limit.rz.max": 90})) is None
        assert s.mate["limits"] == {"rz": [0.0, 90.0]}
        # the desktop's own write on a stored copy of the mate
        m = doc.make_mate("revolute")
        doc.mates.append(m)
        doc.set_limits(m["id"], "rz", 0.0, 90.0)
        assert m["limits"] == s.mate["limits"]
        v = s.view()["limits"][0]
        assert (v["min"], v["max"]) == (0.0, 90.0)
        s.apply({"limit.rz.max": None})                  # an end not named keeps its value; null drops one end
        assert s.mate["limits"] == {"rz": [0.0, None]}
        s.apply({"limit.rz.min": None})
        assert "limits" not in s.mate
        assert s.result()["type"] == "revolute"
    finally:
        eng.close()


def test_a_limit_key_for_a_freedom_the_type_lacks_is_refused_naming_the_key():
    eng, _tab, doc = _open()
    try:
        s = _revolute(doc)
        with pytest.raises(MS.MateSessionError, match=r"limit\.tz\.min"):
            s.apply(MS.parse_changes({"name": "Hinge", "limit.tz.min": 1}))
        assert s.mate.get("name") != "Hinge" and "limits" not in s.mate          # nothing was applied
        with pytest.raises(ValueError, match=r"limit\.zz\.min"):
            MS.parse_changes({"limit.zz.min": 1})
        with pytest.raises(ValueError, match=r"limit\.rz\.mid"):
            MS.parse_changes({"limit.rz.mid": 1})
        s.apply({"type": "cylindrical", "limit.tz.min": 1})                      # valid for the type it leaves
        assert s.mate["limits"] == {"tz": [1.0, None]}
        with pytest.raises(MS.MateSessionError, match=r"limit\.rz\.min"):
            s.apply({"limit.rz.min": 50, "limit.rz.max": 10})
    finally:
        eng.close()


def test_changing_the_type_to_fastened_drops_the_limits():
    eng, tab, doc = _open()
    try:
        eng.mate_dialog_open(tab, "d1", {"type": "revolute", "picks": MS.parse_picks([PLATE_EDGE, ARM_EDGE])})
        got = eng.mate_dialog_update(tab, "d1", MS.parse_changes({"limit.rz.min": 0, "limit.rz.max": 90}))
        assert got["limits"][0]["min"] == 0.0 and got["limits"][0]["max"] == 90.0
        assert got["limit_failed"] is False and set(got) >= {"limits_active", "limit_holds"}
        fas = eng.mate_dialog_update(tab, "d1", {"type": "fastened"})
        assert fas["limits"] == []
        edit = eng.mate_dialog_result(tab, "d1")
        assert "limits" not in edit["mate"]
    finally:
        eng.close()


def test_a_limit_that_is_not_a_number_is_refused():
    for bad in ("90", True, [1], {"a": 1}, float("nan")):
        with pytest.raises(ValueError, match=r"limit\.rz\.max: must be a number"):
            MS.parse_changes({"limit.rz.max": bad})
    assert MS.parse_changes({"limit.rz.max": None, "limit.rz.min": 5}) == {"limit.rz.max": None, "limit.rz.min": 5.0}
