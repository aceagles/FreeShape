"""document.set_id_policy (I1.6, ADR 0018): with no policy, feature and tab ids are F<n> / T<n> as before; with
the hosted policy they get a `-<4 base32 characters>` suffix, so two Workspaces do not mint the same ids. A
ProcessEngine passes the policy to its workers, which mint feature ids; a worker restart mints the same ids again."""
import json
import os
import re
import signal

import pytest

from conftest import block_doc
from freeshape import doc_folder as DF
from freeshape import docstore as DS
from freeshape import document as D
from freeshape.document import Document
from freeshape.engine import ProcessEngine
from freeshape.engine import process as P

FEATURE_ID = re.compile(r"^F\d+-[a-z2-7]{4}$")
TAB_ID = re.compile(r"^T\d+-[a-z2-7]{4}$")


@pytest.fixture(autouse=True)
def _default_policy():
    D.set_id_policy(None)
    yield
    D.set_id_policy(None)


@pytest.fixture(scope="module", autouse=True)
def _no_spares_left():
    yield
    P.SPARES.clear()


@pytest.fixture
def engine():
    """A hosted-policy ProcessEngine with no spare workers; its workers are ended when the test ends."""
    e = ProcessEngine(spares=0, id_policy="hosted")
    yield e
    pids = [t.pid for t in e._tabs.values() if t.pid]
    e.close()
    for p in pids:
        try:
            os.kill(p, signal.SIGKILL)
        except OSError:
            pass


def _folder():
    return DF.FolderDocument.create_on(DS.MemoryStore(), name="ids")


def hashes(out):
    return {p.id: p.hash for p in out.parts}


# =========================================================================== no policy: today's ids

def test_with_no_policy_ids_are_the_plain_counters():
    doc = Document()
    assert [doc.new_id(), doc.new_id()] == ["F1", "F2"]
    assert _folder().new_tab_id() == "T1"


def test_an_unknown_policy_name_is_refused():
    with pytest.raises(ValueError):
        D.set_id_policy("random")


# =========================================================================== the hosted policy

def test_hosted_feature_ids_are_suffixed_and_unique():
    D.set_id_policy("hosted")
    doc = Document()
    ids = [doc.new_id() for _ in range(10_000)]
    assert all(FEATURE_ID.match(i) for i in ids)
    assert len(set(ids)) == len(ids)


def test_hosted_tab_ids_are_suffixed_and_unique():
    D.set_id_policy("hosted")
    fd = _folder()
    tabs = [fd.add_tab("studio", f"S{n}") for n in range(3)]
    ids = [t.id for t in fd.tabs]
    assert all(TAB_ID.match(t.id) for t in tabs)
    assert len(set(ids)) == len(ids)


def test_a_seeded_policy_repeats_its_ids_and_another_seed_does_not():
    def mint(seed):
        D.set_id_policy("hosted", seed)
        doc = Document()
        return [doc.new_id() for _ in range(20)]
    assert mint("a") == mint("a")
    assert mint("a") != mint("b")


def test_the_counter_after_a_load_ignores_the_suffix():
    assert D.id_number("F12-ab3c") == 12 and D.id_number("F12") == 12 and D.id_number("T7-zz22") == 7


# =========================================================================== through the engine, save and reload

def test_a_suffixed_studio_round_trips_and_a_hosted_worker_mints_suffixed_ids(tmp_path, engine):
    D.set_id_policy("hosted")
    doc = block_doc()
    ids = [f["id"] for f in doc.features]
    assert len(ids) == 2 and all(FEATURE_ID.match(i) for i in ids)
    first, again = str(tmp_path / "first.fshape"), str(tmp_path / "again.fshape")
    doc.save(first)
    D.set_id_policy(None)                    # the parent's own policy plays no part in what the worker mints

    reloaded = Document.load(first)          # rebuilds
    assert [f["id"] for f in reloaded.features] == ids
    assert reloaded.errors == {}
    assert reloaded._counter == max(D.id_number(i) for i in ids)
    reloaded.save(again)

    a, b = engine.open_tab(first), engine.open_tab(again)
    want = hashes(engine.outputs(a))
    assert want and want == hashes(engine.outputs(b))
    assert all(pid.split("/")[0] in ids for pid in want)

    extrude = json.loads(open(first).read())["features"][1]
    engine.submit_edit(a, {"op": "add_feature", "feature": {k: v for k, v in extrude.items() if k != "id"}})
    minted = [f["id"] for f in json.loads(engine.tab_data(a))["features"]]
    assert minted[:2] == ids and FEATURE_ID.match(minted[2]) and minted[2] not in ids

    # a restart replays the edit log in a new worker, seeded the same: the feature keeps its id
    engine.restart(a)
    assert [f["id"] for f in json.loads(engine.tab_data(a))["features"]] == minted
    assert {k: v for k, v in hashes(engine.outputs(a)).items() if k.split("/")[0] in ids} == want
