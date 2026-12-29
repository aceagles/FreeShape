"""I4.4: a finished Import job lands as one Import feature and one Microversion, under `serve --hosted` (the card's
tests/hosted/test_import_land.py, kept flat beside the other hosted tests). The feature's params.blob names the uploaded
file's blob and the Microversion holds no bytes; the feature builds from the stored build the job wrote and never reads
the STEP file, in the landing edit and again in a new serve process; the starter is its author and their undo removes
it. The tab is not locked while a job runs: another person's edit made meanwhile stays. A tab deleted mid-job, or a
starter who lost edit right, fails the job with the reason and adds nothing.

STEP reads and tessellations are counted in the tabs' worker processes and read through GET /diagnostics/counters
(FREESHAPE_TEST=1). FS_IMPORT_JOB_DELAY holds a done job, still running, before it lands."""
import functools
import json
import uuid

import pytest

from freeshape.engine import wire
from freeshape.hosted import db
from freeshape.hosted.blobs import ObjectBlobStore
from freeshape.hosted.store_pg import PostgresStore
from test_hosted_import_jobs import _json, _upload, _wait, _jobs
from test_hosted_uploads import _call, _open
from test_serve_hosted import EDIT, hosted  # noqa: F401  (hosted is a fixture)
from tests.fixtures import repeated_parts as RP

STARTER = "starter@example.test"
OTHER = "other@example.test"
PARTS = 240                                     # repeated_parts.build: 12 shapes, 20 copies each
MAX_MICROVERSION_BYTES = 10 * 1024


@pytest.fixture(scope="module")
def step_bytes(tmp_path_factory):
    with open(RP.build(tmp_path_factory.mktemp("fixture") / "repeated.step"), "rb") as fh:
        return fh.read()


def _add_tab(h, doc, name):
    status, out = _json(h, "POST", f"/documents/{doc}/tabs", {"kind": "studio", "name": name})
    assert status == 201, out
    return out["tab"]["id"]


def _job(h, doc, tab, blob, who):
    status, out = _json(h, "POST", f"/documents/{doc}/tabs/{tab}/import-jobs", {"blob": blob, "name": "repeated.step"},
                        who)
    assert status == 200, out
    return out


def _outputs(h, doc, tab):
    status, raw = _call(h, "GET", f"/documents/{doc}/tabs/{tab}/outputs")
    assert status == 200, raw
    return wire.from_wire(raw)


def _counters(h, doc):
    status, out = _call(h, "GET", "/diagnostics/counters")
    assert status == 200, out
    return out["documents"][doc]


def _display(h, doc, tab):
    status, out = _call(h, "GET", f"/documents/{doc}/tabs/{tab}/display")
    assert status == 200, out


def _microversions(h):
    """Every Microversion of the Document, oldest first: (person, ops, stored bytes of its row's text)."""
    with db.connect(h.dsn) as conn:
        return conn.execute(
            "SELECT person, ops, octet_length(ops::text) + coalesce(octet_length(inverse::text), 0) "
            "+ octet_length(summary) + octet_length(tabs::text) FROM microversion WHERE document = %s "
            "ORDER BY created", (h.document,)).fetchall()


def _head_tabs(h):
    """{tab id: features} of the Workspace head, read from the database."""
    blobs = ObjectBlobStore(h.s3.url, h.s3.bucket, h.s3.access_key, h.s3.secret_key)
    store = PostgresStore(functools.partial(db.connect, h.dsn), blobs, h.document)
    try:
        return {t: json.loads(bytes(store.read_tab(t)))["features"] for t in store.list_tabs()}
    finally:
        store.close()


def _imports(features):
    return [f for f in features if f["type"] == "import"]


def test_a_done_job_lands_as_one_small_microversion_by_the_starter_and_never_reads_the_step(hosted, step_bytes):
    proc = hosted.start()
    doc = _open(hosted)
    starter = hosted.grant(STARTER, "edit")
    tab = _add_tab(hosted, doc, "Imported")
    blob = _upload(hosted, doc, step_bytes)
    before, mvs = _outputs(hosted, doc, tab), len(_microversions(hosted))
    base = _counters(hosted, doc)
    job = _job(hosted, doc, tab, blob, STARTER)
    jobs, _ = _wait(hosted, doc, [job["id"]], ("done", "failed"))
    assert jobs[job["id"]]["state"] == "done", jobs[job["id"]]

    landed = _counters(hosted, doc)
    assert landed["meshes_built"] == base["meshes_built"] and landed["step_reads"] == 0, (base, landed)
    # built from the stored build: no STEP read in the workers; an empty tab meshes nothing for its display (the
    # job's meshes have the keys it asks for). Read before the full outputs, which mesh every part for the desktop.
    _display(hosted, doc, tab)
    now = _counters(hosted, doc)
    assert now["step_reads"] == base["step_reads"] == 0, (base, now)
    assert now["meshes_built"] - base["meshes_built"] == 0, (base, now)

    # one more feature, an Import naming the blob, at the end; its parts built
    after = _outputs(hosted, doc, tab)
    assert len(after.features) == len(before.features) + 1
    made = after.features[-1]
    assert made.type == "import" and made.error is None, made
    assert len(after.parts) == PARTS
    # exactly one more Microversion: the starter's, under 10 KB, holding the blob key and no bytes
    rows = _microversions(hosted)
    assert len(rows) == mvs + 1
    person, ops, size = rows[-1]
    assert person == starter and size < MAX_MICROVERSION_BYTES, (person, size)
    assert [o["op"] for o in ops] == ["set_stored_build", "add_feature"]
    assert ops[1]["feature"]["params"] == {"blob": blob, "filename": "repeated.step"} and ops[0]["feature"] == made.id
    assert _counters(hosted, doc)["step_reads"] == 0

    # a new serve process: the stored build outlived the old one; opening and building reads no STEP either
    hosted.stop(proc)
    hosted.start()
    doc = _open(hosted)
    again = _outputs(hosted, doc, tab)
    assert [f.id for f in again.features] == [f.id for f in after.features] and again.features[-1].error is None
    assert len(again.parts) == PARTS
    assert _counters(hosted, doc)["step_reads"] == 0

    # the starter's undo removes the Import feature
    status, out = _call(hosted, "POST", f"/documents/{doc}/tabs/{tab}/edit", json.dumps({"op": "undo"}).encode(),
                        "application/json", STARTER)
    assert status == 200, out
    assert [f.id for f in _outputs(hosted, doc, tab).features] == [f.id for f in before.features]
    assert not _imports(_head_tabs(hosted)[tab])


def test_an_edit_by_another_person_while_the_job_runs_stays_beside_the_import(hosted, step_bytes, monkeypatch,
                                                                              record_property):
    monkeypatch.setenv("FS_IMPORT_JOB_DELAY", "8")
    hosted.start()
    doc = _open(hosted)
    hosted.grant(STARTER, "edit")
    hosted.grant(OTHER, "edit")
    blob = _upload(hosted, doc, step_bytes)
    _display(hosted, doc, "T1")
    base = _counters(hosted, doc)
    job = _job(hosted, doc, "T1", blob, STARTER)
    _wait(hosted, doc, [job["id"]], ("running",))
    status, out = _call(hosted, "POST", f"/documents/{doc}/tabs/T1/edit", json.dumps(EDIT).encode(), "application/json",
                        OTHER)
    assert status == 200, out                                     # the tab is not locked by the job
    assert _jobs(hosted, doc)[job["id"]]["state"] == "running"   # made while the job ran
    jobs, _ = _wait(hosted, doc, [job["id"]], ("done", "failed"))
    assert jobs[job["id"]]["state"] == "done", jobs[job["id"]]
    features = _head_tabs(hosted)["T1"]
    assert len(_imports(features)) == 1 and features[-1]["type"] == "import"
    assert next(f for f in features if f["id"] == EDIT["feature"])["params"][EDIT["key"]] == EDIT["value"]
    # a tab at another size step may mesh again: record how many
    _display(hosted, doc, "T1")
    now = _counters(hosted, doc)
    meshed = now["meshes_built"] - base["meshes_built"]
    record_property("tessellations_landing_in_the_bracket_tab", meshed)
    print(f"landing in the Bracket tab made {meshed} tessellations")
    assert meshed >= 0 and now["step_reads"] == 0


def test_deleting_the_tab_mid_job_fails_the_job_naming_the_tab_and_adds_nothing(hosted, step_bytes, monkeypatch):
    monkeypatch.setenv("FS_IMPORT_JOB_DELAY", "6")
    hosted.start()
    doc = _open(hosted)
    tab = _add_tab(hosted, doc, "Doomed")
    blob = _upload(hosted, doc, step_bytes)
    job = _job(hosted, doc, tab, blob, None)
    _wait(hosted, doc, [job["id"]], ("running",))
    status, out = _call(hosted, "DELETE", f"/documents/{doc}/tabs/{tab}")
    assert status == 200, out
    mvs = len(_microversions(hosted))
    jobs, _ = _wait(hosted, doc, [job["id"]], ("done", "failed"))
    failed = jobs[job["id"]]
    assert failed["state"] == "failed" and tab in failed["reason"] and "deleted" in failed["reason"], failed
    assert len(_microversions(hosted)) == mvs
    assert all(not _imports(features) for features in _head_tabs(hosted).values())


def test_a_starter_who_lost_edit_right_mid_job_fails_the_job_and_nothing_is_added(hosted, step_bytes, monkeypatch):
    monkeypatch.setenv("FS_IMPORT_JOB_DELAY", "6")
    hosted.start()
    doc = _open(hosted)
    hosted.grant(STARTER, "edit")
    blob = _upload(hosted, doc, step_bytes)
    mvs = len(_microversions(hosted))
    job = _job(hosted, doc, "T1", blob, STARTER)
    _wait(hosted, doc, [job["id"]], ("running",))
    hosted.grant(STARTER, "view")
    jobs, _ = _wait(hosted, doc, [job["id"]], ("done", "failed"))
    failed = jobs[job["id"]]
    assert failed["state"] == "failed" and "may no longer edit" in failed["reason"], failed
    assert len(_microversions(hosted)) == mvs
    assert not _imports(_head_tabs(hosted)["T1"])


def test_person_by_id_finds_the_row_and_none_for_another(hosted):
    from freeshape.serve import _HostedBackend
    who = hosted.grant(STARTER, "edit")
    backend = _HostedBackend.__new__(_HostedBackend)
    backend._connect = functools.partial(db.connect, hosted.dsn)
    assert backend.person_by_id(str(who)).email == STARTER
    assert backend.person_by_id(str(uuid.uuid4())) is None and backend.person_by_id("nope") is None


def _listed_open(h, doc):
    status, out = _call(h, "GET", "/documents")
    assert status == 200, out
    rows = out["documents"] if isinstance(out, dict) else out
    return next(x for x in rows if x["id"] == doc)["open"]


def _until(fn, what, timeout=240):
    import time
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if fn():
            return
        time.sleep(0.2)
    raise AssertionError(f"not in time: {what}")


def test_a_job_that_lands_into_a_closed_document_closes_it_again_and_one_that_lands_into_an_open_one_does_not(
        hosted, step_bytes, monkeypatch):
    monkeypatch.setenv("FS_IMPORT_JOB_DELAY", "6")
    hosted.start()
    doc = _open(hosted)
    hosted.grant(STARTER, "edit")
    tab = _add_tab(hosted, doc, "Imported")
    blob = _upload(hosted, doc, step_bytes)
    # landing while it is open: it stays open
    job = _job(hosted, doc, tab, blob, STARTER)
    jobs, _ = _wait(hosted, doc, [job["id"]], ("done", "failed"))
    assert jobs[job["id"]]["state"] == "done", jobs[job["id"]]
    assert _listed_open(hosted, doc)

    # landing into a closed Document: opened to land, closed again, the Import kept
    _job(hosted, doc, tab, blob, STARTER)
    assert _json(hosted, "POST", f"/documents/{doc}/close", {})[0] == 200
    assert not _listed_open(hosted, doc)
    _until(lambda: len(_imports(_head_tabs(hosted)[tab])) == 2, "the second Import landed")
    _until(lambda: not _listed_open(hosted, doc), "the Document closed again")
    doc = _open(hosted)
    assert [f.type for f in _outputs(hosted, doc, tab).features].count("import") == 2
