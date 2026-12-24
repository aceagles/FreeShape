"""I5.6: the engine's `outputs_at` request (contract.Engine.outputs_at): a Part Studio built from features[:index], one
person's rollback view, without moving the stored rollback bar. Each test opens its own engine, so each passes alone."""
import os

import pytest

from freeshape.engine import InProcessEngine, ProcessEngine
from freeshape.engine import process as P
from freeshape.engine import worker as W
from freeshape.engine.contract import EngineError

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BRACKET_FILE = os.path.join(ROOT, "examples", "documents", "bracket", "bracket.fshape")
KINDS = pytest.mark.parametrize("kind", [ProcessEngine, InProcessEngine], ids=["process", "in_process"])


@pytest.fixture
def engines():
    made = []

    def make(kind):
        eng = kind()
        made.append(eng)
        return eng
    try:
        yield make
    finally:
        for eng in made:
            eng.close()
        P.SPARES.clear()


def _counts_here(engine, tab):
    t = engine._get(tab)
    return t.at_hits, t.at_builds


def _worker_counts(tab):
    """Run in the worker: (prefix cache hits, builds) of its Part Studio's outputs_at."""
    return _counts_here(W.current().engine, tab)


def _counts(eng, tab):
    if isinstance(eng, ProcessEngine):
        return tuple(eng.run_in_worker(tab, _worker_counts, tab))
    return _counts_here(eng, tab)


def _committed(eng, tab):
    out = eng.outputs(tab)
    return {"revision": out.revision, "rollback": out.rollback, "undo": (out.can_undo, out.can_redo),
            "hashes": [p.hash for p in out.parts], "errors": dict(out.errors), "data": eng.tab_data(tab)}


@KINDS
def test_outputs_at_matches_set_rollback_and_leaves_the_stored_rollback(engines, kind):
    eng = engines(kind)
    tab = eng.open_tab(BRACKET_FILE)
    before = _committed(eng, tab)
    assert before["rollback"] == 8
    at = eng.outputs_at(tab, 3)
    assert at.rollback == 3 and at.revision == before["revision"]
    assert [f.id for f in at.features] == [f"F{i}" for i in range(1, 9)]   # the whole list, the bar at 3
    assert _committed(eng, tab) == before          # the stored bar, the outputs, the revision and the bytes
    eng.submit_edit(tab, {"op": "set_rollback", "index": 3})
    rolled = eng.outputs(tab)
    assert rolled.rollback == 3
    assert [p.hash for p in at.parts] == [p.hash for p in rolled.parts]
    assert [p.hash for p in at.parts] != before["hashes"]
    assert [s.hash for s in at.sketches] == [s.hash for s in rolled.sketches]
    assert at.errors == rolled.errors


@KINDS
def test_a_repeat_is_a_cache_hit_and_an_edit_in_the_prefix_rebuilds(engines, kind):
    eng = engines(kind)
    tab = eng.open_tab(BRACKET_FILE)
    first = eng.outputs_at(tab, 3)
    assert _counts(eng, tab) == (0, 1)
    again = eng.outputs_at(tab, 3)
    assert _counts(eng, tab) == (1, 1)
    assert [p.hash for p in again.parts] == [p.hash for p in first.parts]
    # an edit past the prefix leaves it as it was: still a hit, with the tab's new revision
    eng.submit_edit(tab, {"op": "rename_feature", "feature": "F8", "name": "Edge break"})
    later = eng.outputs_at(tab, 3)
    assert _counts(eng, tab) == (2, 1)
    assert later.revision == first.revision + 1
    # an edit to feature 2 (F2, the extrude) changes the prefix: the next call builds
    eng.submit_edit(tab, {"op": "set_param", "feature": "F2", "key": "depth", "value": 80.0})
    edited = eng.outputs_at(tab, 3)
    assert _counts(eng, tab) == (2, 2)
    assert [p.hash for p in edited.parts] != [p.hash for p in first.parts]
    assert eng.outputs(tab).rollback == 8


@KINDS
def test_the_prefix_cache_keeps_eight_builds(engines, kind):
    eng = engines(kind)
    tab = eng.open_tab(BRACKET_FILE)
    for i in range(9):                              # 0 .. 8: nine prefixes, the first falls out
        eng.outputs_at(tab, i)
    assert _counts(eng, tab) == (0, 9)
    eng.outputs_at(tab, 8)
    assert _counts(eng, tab) == (1, 9)
    eng.outputs_at(tab, 0)
    assert _counts(eng, tab) == (1, 10)
    assert eng.outputs_at(tab, None).rollback == 8 and eng.outputs_at(tab, 99).rollback == 8


def test_a_bad_index_or_a_tab_with_no_rollback_is_refused(engines):
    eng = engines(InProcessEngine)
    tab = eng.open_tab(BRACKET_FILE)
    for bad in (-1, 2.5, "3", True):
        with pytest.raises(EngineError, match="outputs_at: index"):
            eng.outputs_at(tab, bad)
    other = eng.new_tab("assembly")
    with pytest.raises(EngineError, match="rollback bar"):
        eng.outputs_at(other, 1)
