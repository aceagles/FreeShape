"""FS-78: what a move of a drag costs the solver. A drag solves over the dragged part's own linkage only, an out-of-reach
goal ends when no step along the mates promises anything, and a move_begin that cannot be used opens no drag. Work is
counted in residual evaluations, which is what the time goes on, so the tests do not depend on the machine."""
import copy
import os
from types import SimpleNamespace

import numpy as np
import pytest

from conftest import EXAMPLES_DIR
from freeshape import assembly as A
from freeshape.engine import EngineError, InProcessEngine
from freeshape.engine import executor as EX
from test_golden_mates import _asm, _residual, _src
from test_mate_limits import _measured, _slider_at
from test_relation_errors import _gear

Z = [0.0, 0.0, 1.0]
NEAR, FAR = [2.0, 5.0, 0.0], [18.0, 5.0, 8.0]


def _joint(a, ia, pa, ib, pb):
    m = a.make_mate("revolute")
    m.update(a={"inst": ia, "frame": {"o": list(pa), "z": Z, "x": [1.0, 0.0, 0.0]}},
             b={"inst": ib, "frame": {"o": list(pb), "z": Z, "x": [1.0, 0.0, 0.0]}})
    a.add_mate(m)
    return m


def _chains(n):
    """A fixed plate with n chains of three blocks on revolutes; ([[block ids]], [[mates]]) by chain."""
    a = _asm()
    ip = a.insert(_src("plate"))
    a.set_fixed(ip, True)
    blocks, mates = [], []
    for c in range(n):
        prev, at = ip, [4.0 + 5.0 * c, 6.0 + 3.0 * (c % 5), 10.0]
        blocks.append([])
        mates.append([])
        for k in range(3):
            ib = a.insert(_src("block"))
            mates[-1].append(_joint(a, prev, at, ib, NEAR))
            assert a.drive_mate(mates[-1][-1]["id"], "rz", 25.0 + 15.0 * k)[1]
            blocks[-1].append(ib)
            prev, at = ib, FAR
    assert not a.errors
    return a, blocks, mates


@pytest.fixture
def counted(monkeypatch):
    """Residual evaluations, and the mates each solve step was given."""
    seen = SimpleNamespace(residuals=0, solved=[])
    real_r, real_s = A.AssemblyDoc._residuals, A.AssemblyDoc._solve_core

    def residuals(self, mates, *a, **k):
        seen.residuals += 1
        return real_r(self, mates, *a, **k)

    def solve_core(self, mates, drag, *a, **k):
        if drag is not None:
            seen.solved.append(sorted(m["id"] for m in mates))
        return real_s(self, mates, drag, *a, **k)
    monkeypatch.setattr(A.AssemblyDoc, "_residuals", residuals)
    monkeypatch.setattr(A.AssemblyDoc, "_solve_core", solve_core)
    return seen


def _tick(a, drag, M):
    """One move_to as the engine applies it (AssemblyTab._move_to), without a server."""
    EX.AssemblyTab._move_to(SimpleNamespace(doc=a, _drag=drag), {"op": "move_to", "T": np.asarray(M).tolist()})


def _begin(a, iid):
    return {"inst": iid, "undo_len": 0, "T": {i["id"]: copy.deepcopy(i["T"]) for i in a.instances}}


def _slide(x):
    M = np.eye(4)
    M[0, 3] = x
    return M


def test_a_drag_solves_the_dragged_parts_own_linkage_not_the_whole_assembly(counted):
    a, blocks, mates = _chains(3)
    others = {i["id"]: copy.deepcopy(i["T"]) for i in a.instances if i["id"] not in blocks[0]}
    _tick(a, _begin(a, blocks[0][2]), _slide(6.0))
    # the three mates of its chain: the plate is fixed, so nothing reaches the other chains through it
    assert counted.solved and all(ids == sorted(m["id"] for m in mates[0]) for ids in counted.solved)
    assert all(a.instance(k)["T"] == T for k, T in others.items())
    assert not a.errors and all(_residual(a, m) < 1e-5 for chain in mates for m in chain)


def test_a_relation_brings_the_linkage_it_ties_into_the_drag(counted):
    a, blocks, mates = _chains(3)
    _gear(a, mates[0][0], mates[1][0], ratio=1.0)
    assert a.solve() and not a.errors
    before = np.array(a.instance(blocks[1][0])["T"], float)
    drag = _begin(a, blocks[0][0])
    for x in (3.0, 6.0):
        _tick(a, drag, _slide(x))
    want = sorted(m["id"] for m in mates[0] + mates[1])
    assert all(ids == want for ids in counted.solved)
    # the geared chain turned with it
    assert np.abs(np.array(a.instance(blocks[1][0])["T"], float) - before).max() > 1e-3
    assert not a.errors


def test_a_pull_out_of_reach_ends_when_nothing_more_is_to_be_had(counted):
    a, blocks, mates = _chains(3)
    drag = _begin(a, blocks[0][2])
    spent = []
    for x in (170.0, 340.0, 500.0):                   # half a metre off: the chain reaches about 50 mm
        n = counted.residuals
        _tick(a, drag, _slide(x))
        spent.append(counted.residuals - n)
    # stretched out towards the pull, on its mates
    T = np.array(a.instance(blocks[0][2])["T"], float)
    assert T[0, 3] - np.array(drag["T"][blocks[0][2]], float)[0, 3] > 3.0
    assert not a.errors and all(_residual(a, m) < 1e-5 for m in mates[0])
    # the first move does the travelling; the moves after it find nothing to gain and say so at once
    assert max(spent) < WORK_FIRST and max(spent[1:]) < WORK_REST, spent


# residual evaluations: measured 578 for the first move and 253 for each after (2051 and 527 before the drag was
# scoped to its linkage and told when to stop)
WORK_FIRST, WORK_REST = 1000, 400


def test_a_drag_past_a_mate_limit_stops_at_the_limit_and_stays_cheap(counted):
    a, m, _ip, ipin = _slider_at(10.0)
    a.set_fixed(_ip, True)
    a.set_limits(m["id"], "tz", 0.0, 50.0)
    z = np.asarray(a.world_frame(m["a"])["z"], float)
    drag = _begin(a, ipin)
    spent = []
    for dist in (30.0, 70.0, 120.0, 120.0):
        M = np.eye(4)
        M[:3, 3] = z * dist
        n = counted.residuals
        _tick(a, drag, M)
        spent.append(counted.residuals - n)
    assert m["values"]["tz"] == pytest.approx(50.0, abs=1e-4)
    assert _measured(a, m)["tz"] == pytest.approx(50.0, abs=1e-4)
    assert _residual(a, m) < 1e-5 and not a.errors and not a._conflicts
    assert max(spent) < WORK_LIMIT, spent


WORK_LIMIT = 200         # measured 115 at most


@pytest.mark.parametrize("bad", [{"point": None, "T": None}, {"T": [[float("nan")] * 4] * 4}, {"T": [[1, 0], [0, 1]]},
                                 {"point": {"local": [0, 0, 0]}}, {"T": np.eye(4).tolist(), "goal": "spin"}])
def test_a_move_begin_whose_first_position_is_refused_opens_no_drag(bad):
    eng = InProcessEngine()
    tab = eng.open_tab(os.path.join(EXAMPLES_DIR, "hinge.fasm"))
    doc = eng._get(tab).doc
    undo = len(doc._undo)
    with pytest.raises(EngineError):
        eng.submit_edit(tab, {"op": "move_begin", "instance": "I2", **bad})
    # no undo step was pushed and no drag is open
    assert len(doc._undo) == undo
    with pytest.raises(EngineError, match="without move_begin"):
        eng.submit_edit(tab, {"op": "move_to", "T": np.eye(4).tolist()})
