"""Thicken, Enclose, Rib and Fill exist on both sides of the upstream v3.4 merge with different saved params.
A feature saved in upstream's form (`items`; a rib's `curves` / `direction`; a fill's `continuity` / `points`) runs
upstream's runner (more_features.py); every other one runs this fork's, which names its faces."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest  # noqa: E402

from freeshape import features as F  # noqa: E402
from freeshape import more_features as MF  # noqa: E402

FORK = {
    "thicken": {"faces": [], "parts": [], "thickness1": 2.0, "thickness2": 0.0, "mid_plane": False},
    "enclose": {"entities": [], "keep_tools": False, "op": "new", "scope": []},
    "rib": {"path": [], "parts": [], "thickness": 2.0, "mode": "parallel", "flip": False},
    "fill": {"edges": [{"part": "F2/1", "kind": "edge"}, {"ref": {"part": "F2/1", "kind": "edge"},
                                                          "continuity": "tangency"}],
             "guides": [], "op": "new", "scope": []},
}
UPSTREAM = {
    "thicken": [{"items": [], "thickness": 2.0, "side": "one"}],
    "enclose": [{"items": [], "voids": True}],
    "rib": [{"curves": [], "parts": []}, {"path": [], "direction": "parallel"}],
    "fill": [{"edges": [], "continuity": "position"}, {"edges": [], "points": []},
             {"edges": [["edge", {"part": "F2/1", "kind": "edge"}]]}],
}


def _routed(ftype, params, monkeypatch):
    """Which side's runner F.RUNNERS[ftype] hands a feature with these params to."""
    ran = []
    run = F._by_form(ftype, lambda state, f: ran.append("fork"), lambda state, f: ran.append("upstream"))
    run(None, {"id": "F9", "type": ftype, "params": params})
    return ran


@pytest.mark.parametrize("ftype", sorted(FORK))
def test_a_fork_shaped_feature_runs_the_fork_runner(ftype, monkeypatch):
    assert _routed(ftype, FORK[ftype], monkeypatch) == ["fork"]
    assert _routed(ftype, {}, monkeypatch) == ["fork"]


@pytest.mark.parametrize("ftype,params", [(k, p) for k in sorted(UPSTREAM) for p in UPSTREAM[k]])
def test_an_upstream_shaped_feature_runs_upstreams_runner(ftype, params, monkeypatch):
    assert _routed(ftype, params, monkeypatch) == ["upstream"]


@pytest.mark.parametrize("ftype", sorted(FORK))
def test_the_registered_runner_dispatches_and_each_sides_defaults_go_home(ftype):
    assert set(F._UPSTREAM_FORM) == set(FORK)
    assert F.RUNNERS[ftype] is not MF.RUNNERS[ftype]                     # the dispatcher, not upstream's runner
    upstream_form = F._UPSTREAM_FORM[ftype]
    assert not upstream_form(F.default_params(ftype))                   # a new feature here is fork-shaped
    assert upstream_form(MF.DEFAULTS[ftype])                            # a feature upstream made is upstream's
    # a feature made from this fork's defaults and then given upstream's keys (as upstream's tests and plugins
    # do) is upstream-shaped
    assert all(upstream_form(dict(F.default_params(ftype), **p)) for p in UPSTREAM[ftype])
