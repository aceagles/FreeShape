"""Hosted imports keep the file in the blob store, not in the Microversion (ADR 0018), and no import is an edit that
waits longer than `edit_timeout` (I4.7).

POST .../import in hosted mode is a wrapper: it stores the STEP as a blob and queues an Import job (202). The job
lands as an edit naming the blob's key (an "import" feature's `params.blob`, with its `set_stored_build`); an Assembly
tab's `insert_step` names it too. The Microversion's `ops` and `inverse` stay a few hundred bytes whatever the
file's size. The write path refuses an import edit that carries the base64 inline; rows written that way before still
reopen. An Import job has no edit limit, and an ordinary edit still has 300 s. Folder mode keeps its base64 edit
for an Assembly's insert_step and waits `edit_timeout`."""
import base64
import hashlib
import http.client
import json
import logging
import shutil
from concurrent.futures import TimeoutError as FutureTimeout

import pytest

from freeshape import kernel as K
from freeshape import serve as SV
from freeshape import step_import
from freeshape.engine import wire
from freeshape.hosted import config as HC
from freeshape.hosted import db
from freeshape.hosted.blobs import ObjectBlobStore
from freeshape import importjob as J
from freeshape.hosted.microversions import HostedSession
from freeshape.session import DocumentSession, SessionError
from importwait import wait_done
from test_hosted_microversions import BRACKET, TAB, env  # noqa: F401  (env is a fixture)
from test_serve_hosted import hosted  # noqa: F401  (hosted is a fixture)

SMALL = 4096                                    # bytes: an import Microversion's ops or inverse stays under this
STEP_MAGIC_B64 = "SVNPLTEwMzAzLTIxOw"           # base64 of "ISO-10303-21;": the start of an inline STEP


def _step(tmp_path, name="box.step"):
    """A small STEP file of one 10 mm box (the bytes)."""
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    path = str(tmp_path / name)
    K.export_step([BRepPrimAPI_MakeBox(gp_Pnt(0, 40, 0), 10.0, 10.0, 10.0).Shape()], path)
    with open(path, "rb") as fh:
        return fh.read()


def _post_file(h, path, data):
    c = http.client.HTTPConnection("127.0.0.1", h.port, timeout=120)
    try:
        c.request("POST", path, body=data, headers={"Content-Type": "application/octet-stream",
                                                    "Content-Length": str(len(data))})
        r = c.getresponse()
        return r.status, r.read()
    finally:
        c.close()


def _outputs(h, doc, tab):
    status, body = h.request("GET", f"/documents/{doc}/tabs/{tab}/outputs")
    assert status == 200, body
    return wire.from_wire(body)


def _model(out):
    """What a tab's outputs say the model is, decoded: a Part Studio's parts by id with hash (an Assembly's, the
    content hashes), instances by id with name, part and placement, features by id with their error."""
    parts = getattr(out, "parts", None) or []
    return (sorted(parts) if isinstance(parts, dict) else {p.id: p.hash for p in parts},   # an Assembly's: by hash
            {i.id: (i.name, i.part, [round(v, 9) for row in i.T for v in row]) for i in getattr(out, "instances", None) or []},
            {f.id: f.error for f in getattr(out, "features", None) or []})


def _last_row(dsn, document):
    with db.connect(dsn) as conn:
        return conn.execute("SELECT m.ops::text, m.inverse::text FROM microversion m JOIN workspace w ON w.head = m.id "
                            "WHERE w.document = %s AND w.name = 'main'", (document,)).fetchone()


def test_a_hosted_import_keeps_the_step_in_the_blob_store_and_reopens_the_same_model(hosted, tmp_path):
    hosted.config.write_text("import_timeout = 900\n" + hosted.config.read_text())   # a retired key: accepted, with a warning
    data = _step(tmp_path)
    key = hashlib.sha256(data).hexdigest()
    proc = hosted.start()
    doc = str(hosted.document)
    assert hosted.request("POST", f"/documents/{doc}/open")[0] == 200
    studio_before = _model(_outputs(hosted, doc, "T1"))

    status, body = _post_file(hosted, f"/documents/{doc}/tabs/T1/import?name=box.step", data)
    assert status == 202, body
    job = json.loads(body)
    assert job["blob"] == key and job["tab"] == "T1" and job["name"] == "box.step"
    wait_done(lambda: json.loads(hosted.request("GET", f"/documents/{doc}/import-jobs")[1])["jobs"], job)
    ops, inverse = _last_row(hosted.dsn, hosted.document)
    assert len(ops) < SMALL and len(inverse) < SMALL, (len(ops), len(inverse))
    assert STEP_MAGIC_B64 not in ops and STEP_MAGIC_B64 not in inverse
    stored, added = json.loads(ops)
    assert stored["op"] == "set_stored_build" and "build_blob" in stored
    assert added["op"] == "add_feature" and added["feature"]["params"] == {"blob": key, "filename": "box.step"}

    status, body = hosted.request("POST", f"/documents/{doc}/tabs", body={"kind": "assembly", "name": "Asm"})
    assert status == 201, body
    asm = json.loads(body)["tab"]["id"]
    status, body = _post_file(hosted, f"/documents/{doc}/tabs/{asm}/import?name=box.step", data)
    assert status == 200, body
    assert len(json.loads(body)["instances"]) == 1
    ops, inverse = _last_row(hosted.dsn, hosted.document)
    assert len(ops) < SMALL and len(inverse) < SMALL, (len(ops), len(inverse))
    assert STEP_MAGIC_B64 not in ops and STEP_MAGIC_B64 not in inverse
    (op,) = json.loads(ops)
    assert op == {"op": "insert_step", "blob": key, "filename": "box.step"}

    with db.connect(hosted.dsn) as conn:
        tabs = {r[0] for r in conn.execute("SELECT tab FROM blob_ref WHERE document = %s AND key = %s",
                                           (hosted.document, key))}
        inline = conn.execute("SELECT count(*) FROM tab_content WHERE strpos(data, %s) > 0",
                              (STEP_MAGIC_B64,)).fetchone()[0]
    assert {"T1", asm} <= tabs <= {"", "T1", asm}           # the job's upload is a blob of the Document ("") first
    s3 = hosted.s3
    assert ObjectBlobStore(s3.url, s3.bucket, s3.access_key, s3.secret_key).get(key) == data
    assert inline == 0, "no tab's data holds the file inline"

    before = {t: _model(_outputs(hosted, doc, t)) for t in ("T1", asm)}
    assert len(before["T1"][0]) == len(studio_before[0]) + 1 and len(before["T1"][2]) == len(studio_before[2]) + 1
    hosted.stop(proc)                                      # a new process: nothing is held from the import
    hosted.start()
    assert hosted.request("POST", f"/documents/{doc}/open")[0] == 200
    after = {t: _model(_outputs(hosted, doc, t)) for t in ("T1", asm)}
    assert after == before
    assert len(after[asm][1]) == 1 and len(after[asm][0]) == 1


def test_a_microversion_with_the_step_inline_still_reopens(env, pg_dsn, tmp_path):
    """The fixture row: a Microversion written before ADR 0018 holds the base64 in `ops`. The write path refuses that
    form now, so the row is made by rewriting the ops of a blob-form import; reopen reads the tab data, which names the
    blob key already, so the model is the same."""
    data = _step(tmp_path)
    s = env.session()
    key = s.keep_import_blob(TAB, data)
    s.submit_edit(TAB, {"op": "add_feature", "feature": step_import.import_feature_blob("box.step", key)})
    inline = step_import.import_feature_base64("box.step", base64.b64encode(data).decode())
    inline["id"] = s.outputs(TAB).features[-1].id
    with db.connect(pg_dsn) as conn:
        conn.execute("UPDATE microversion SET ops = %s::jsonb WHERE id = (SELECT head FROM workspace WHERE document = %s)",
                     (json.dumps([{"op": "add_feature", "feature": inline}]), env.document))
        conn.commit()
    (ops,) = env.sql("SELECT m.ops::text FROM microversion m JOIN workspace w ON w.head = m.id "
                     "WHERE w.document = %s", (env.document,))[0]
    assert len(ops) > len(data) and STEP_MAGIC_B64 in ops          # the old shape: the file inline
    built = {p.id: p.hash for p in s.outputs(TAB).parts}
    s.close()
    again = env.session()
    assert {p.id: p.hash for p in again.outputs(TAB).parts} == built
    assert all(f.error is None for f in again.outputs(TAB).features)


def test_the_write_path_refuses_an_import_edit_that_carries_the_bytes(env):
    s = env.session()
    rows = env.rows()
    for edit in ({"op": "add_feature", "feature": step_import.import_feature_base64("box.step", "SVNP")},
                 {"op": "insert_step", "data": "SVNP", "filename": "box.step"}):
        with pytest.raises(SessionError, match="names its file by blob key"):
            s.submit_edit(TAB, edit)
    assert env.rows() == rows


# ------------------------------------------------------------------ how long an edit may take

class _Late:
    """An engine future for an edit that takes `took` seconds of a fake clock: it finishes only if `timeout` allows."""

    def __init__(self, clock, took, timeout_seen):
        self.clock, self.took, self.seen = clock, took, timeout_seen

    def result(self, timeout=None):
        self.seen.append(timeout)
        if timeout is not None and self.took > timeout:
            self.clock[0] += timeout
            raise FutureTimeout()
        self.clock[0] += self.took
        return None


IMPORT_EDIT = {"op": "add_feature", "feature": step_import.import_feature_blob("box.step", "0" * 64)}
STEP_EDIT = {"op": "insert_step", "blob": "0" * 64, "filename": "box.step"}
OTHER_EDIT = {"op": "set_param", "feature": "F2", "key": "depth", "value": 13}
EDIT_SECONDS = 310.0                            # longer than the 300 s edit limit


def test_an_ordinary_hosted_edit_taking_310_s_gets_the_edit_limit_error_and_an_import_edit_is_no_exception(env, monkeypatch):
    s = env.session()
    assert s.edit_timeout == 300.0 and not hasattr(s, "import_timeout")
    now, seen = [0.0], []
    monkeypatch.setattr(s._eng, "submit", lambda tab, edit: _Late(now, EDIT_SECONDS, seen))
    for edit in (OTHER_EDIT, IMPORT_EDIT, STEP_EDIT):
        with pytest.raises(SessionError, match="did not finish in 300.0 s"):
            s.submit_edit(TAB, edit)
    assert seen == [300.0] * 3 and now[0] == 900.0


def test_an_import_job_taking_310_s_of_fake_clock_is_done_and_lands():
    """The job runs in a child process and is bound by no edit limit: 310 s of fake clock pass in `wait` and it ends
    done, is landed, and is kept done."""
    store = J.MemoryJobStore()
    now = [0.0]
    landed = []

    class Slow:
        def __init__(self, blob, istore, budget, filename=None):
            self.report = None

        def start(self):
            return self

        def cancel(self):
            pass

        def wait(self):
            for _ in range(31):                                  # 31 progress lines, 10 s apart: 310 s
                now[0] += 10.0
                self.report({"stage": "meshes", "done": 1, "total": 31})
            return J.ImportResult("done", entry={"parts": []}, meshes=[], model_diag=1.0)

    runner = J.JobRunner(store, lambda job: None, clock=lambda: now[0], job_class=Slow,
                         land=lambda job, keep: landed.append(job["id"]) and None)
    job = store.add("d", "T1", "me", "a.step", "k" * 64)
    runner._run(store.claim())
    assert now[0] == EDIT_SECONDS
    assert store.get(job["id"])["state"] == "done" and store.get(job["id"])["reason"] == ""
    assert landed == [job["id"]]


def test_the_hosted_backend_makes_sessions_with_the_edit_limit_only(env, pg_dsn, s3_endpoint):
    s = SV._HostedBackend(pg_dsn, s3_endpoint, import_memory_mb=1000.0).session(env.document)
    try:
        assert isinstance(s, HostedSession) and s.edit_timeout == 300.0 and not hasattr(s, "import_timeout")
    finally:
        s.close()


def test_hosted_toml_still_setting_the_retired_import_timeout_is_accepted_with_a_warning(tmp_path, caplog):
    cfg = tmp_path / "hosted.toml"
    cfg.write_text('[identity]\nmode = "dev"\n')
    with caplog.at_level(logging.WARNING):
        HC.load(cfg)
    assert not caplog.records                                    # nothing to warn of without the key
    for value in ("60", '"long"', "-5"):                         # whatever it held, it is ignored
        caplog.clear()
        cfg.write_text(f'import_timeout = {value}\n[identity]\nmode = "dev"\n')
        with caplog.at_level(logging.WARNING):
            cfg_loaded = HC.load(cfg)
        assert not hasattr(cfg_loaded, "import_timeout")
        assert [r.getMessage() for r in caplog.records if "import_timeout" in r.getMessage() and "retired" in r.getMessage()]
    cfg.write_text('imprt_timeout = 60\n[identity]\nmode = "dev"\n')
    with pytest.raises(HC.ConfigError, match="unknown key"):     # a typo is still refused
        HC.load(cfg)


def test_folder_mode_imports_still_wait_edit_timeout(tmp_path, monkeypatch):
    """Folder mode is unchanged: an import edit waits `edit_timeout` (300 s by default), as every edit does."""
    folder = str(tmp_path / "Bracket")
    shutil.copytree(BRACKET, folder)
    s = DocumentSession(folder, spares=0, meshes=False)
    try:
        assert s.edit_timeout == 300.0 and not hasattr(s, "import_timeout")
        now, seen = [0.0], []
        monkeypatch.setattr(s._eng, "submit", lambda tab, edit: _Late(now, EDIT_SECONDS, seen))
        inline = {"op": "add_feature", "feature": step_import.import_feature_base64("box.step", "SVNP")}
        for edit in (inline, IMPORT_EDIT, STEP_EDIT, OTHER_EDIT):
            with pytest.raises(SessionError, match="did not finish in 300.0 s"):
                s.submit_edit(TAB, edit)
        assert seen == [300.0] * 4
    finally:
        s.close()
