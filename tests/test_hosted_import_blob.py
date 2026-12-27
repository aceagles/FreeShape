"""Hosted imports keep the file in the blob store, not in the Microversion (ADR 0018), and an import edit may take
`import_timeout` (hosted.toml, default 1800 s) where every other edit takes `edit_timeout` (300 s).

POST .../import in hosted mode writes the STEP to the object store as a blob of the tab (a blob_ref row) and sends
an edit naming its key: an "import" feature's `params.blob`, or `insert_step`'s `blob`. The Microversion's `ops`
and `inverse` stay a few hundred bytes whatever the file's size. Rows written before this carry the base64 inline
and still reopen. Folder mode is unchanged: its import still carries base64 and waits `edit_timeout`."""
import hashlib
import http.client
import json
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
from freeshape.hosted.microversions import IMPORT_TIMEOUT, HostedSession
from freeshape.session import DocumentSession, SessionError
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
    hosted.config.write_text("import_timeout = 900\n" + hosted.config.read_text())   # a top-level key: before [identity]
    data = _step(tmp_path)
    key = hashlib.sha256(data).hexdigest()
    proc = hosted.start()
    doc = str(hosted.document)
    assert hosted.request("POST", f"/documents/{doc}/open")[0] == 200

    status, body = _post_file(hosted, f"/documents/{doc}/tabs/T1/import?name=box.step", data)
    assert status == 200, body
    made = json.loads(body)
    assert made["feature"]["error"] is None and len(made["parts"]) == 1
    ops, inverse = _last_row(hosted.dsn, hosted.document)
    assert len(ops) < SMALL and len(inverse) < SMALL, (len(ops), len(inverse))
    assert STEP_MAGIC_B64 not in ops and STEP_MAGIC_B64 not in inverse
    (op,) = json.loads(ops)
    assert op["op"] == "add_feature" and op["feature"]["params"] == {"blob": key, "filename": "box.step"}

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
    assert tabs == {"T1", asm}
    s3 = hosted.s3
    assert ObjectBlobStore(s3.url, s3.bucket, s3.access_key, s3.secret_key).get(key) == data
    assert inline == 0, "no tab's data holds the file inline"

    before = {t: _model(_outputs(hosted, doc, t)) for t in ("T1", asm)}
    hosted.stop(proc)                                      # a new process: nothing is held from the import
    hosted.start()
    assert hosted.request("POST", f"/documents/{doc}/open")[0] == 200
    after = {t: _model(_outputs(hosted, doc, t)) for t in ("T1", asm)}
    assert after == before
    assert len(after[asm][1]) == 1 and len(after[asm][0]) == 1 and made["parts"][0]["id"] in after["T1"][0]


def test_a_microversion_with_the_step_inline_still_reopens(env, tmp_path):
    """Rows written before the blob reference hold the base64 in `ops`; reopen reads the tab data, which named the
    blob key already, so the model is the same."""
    data = _step(tmp_path)
    s = env.session()
    feature = step_import.import_feature_base64("box.step", __import__("base64").b64encode(data).decode())
    s.submit_edit(TAB, {"op": "add_feature", "feature": feature})
    (ops,) = env.sql("SELECT m.ops::text FROM microversion m JOIN workspace w ON w.head = m.id "
                     "WHERE w.document = %s", (env.document,))[0]
    assert len(ops) > len(data) and STEP_MAGIC_B64 in ops          # the old shape: the file inline
    built = {p.id: p.hash for p in s.outputs(TAB).parts}
    s.close()
    again = env.session()
    assert {p.id: p.hash for p in again.outputs(TAB).parts} == built
    assert all(f.error is None for f in again.outputs(TAB).features)


# ------------------------------------------------------------------ how long an edit may take

class _Late:
    """An engine future that never finishes in time; it records the timeout it was given."""

    def __init__(self, seen):
        self.seen = seen

    def result(self, timeout=None):
        self.seen.append(timeout)
        raise FutureTimeout()


def _late_engine(monkeypatch, session):
    seen = []
    monkeypatch.setattr(session._eng, "submit", lambda tab, edit: _Late(seen))
    return seen


IMPORT_EDIT = {"op": "add_feature", "feature": step_import.import_feature_blob("box.step", "0" * 64)}
STEP_EDIT = {"op": "insert_step", "blob": "0" * 64, "filename": "box.step"}
OTHER_EDIT = {"op": "set_param", "feature": "F2", "key": "depth", "value": 13}


def test_hosted_imports_wait_import_timeout_and_other_edits_edit_timeout(env, monkeypatch):
    assert IMPORT_TIMEOUT == 1800.0
    s = env.session()
    assert s.import_timeout == 1800.0 and s.edit_timeout == 300.0
    seen = _late_engine(monkeypatch, s)
    for edit, wait in ((IMPORT_EDIT, 1800.0), (STEP_EDIT, 1800.0), (OTHER_EDIT, 300.0)):
        with pytest.raises(SessionError, match=f"did not finish in {wait} s"):
            s.submit_edit(TAB, edit)
    assert seen == [1800.0, 1800.0, 300.0]


def test_the_hosted_backend_gives_its_sessions_the_configured_import_timeout(env, pg_dsn, s3_endpoint, monkeypatch):
    backend = SV._HostedBackend(pg_dsn, s3_endpoint, import_timeout=42.0)
    s = backend.session(env.document)
    try:
        assert isinstance(s, HostedSession) and s.import_timeout == 42.0 and s.edit_timeout == 300.0
    finally:
        s.close()
    s = SV._HostedBackend(pg_dsn, s3_endpoint).session(env.document)
    try:
        assert s.import_timeout == IMPORT_TIMEOUT
    finally:
        s.close()


def test_hosted_toml_import_timeout(tmp_path):
    cfg = tmp_path / "hosted.toml"
    cfg.write_text('[identity]\nmode = "dev"\n')
    assert HC.load(cfg).import_timeout == 1800.0
    cfg.write_text('import_timeout = 60\n[identity]\nmode = "dev"\n')
    assert HC.load(cfg).import_timeout == 60.0
    for bad in ("0", "-5", '"long"', "true"):
        cfg.write_text(f'import_timeout = {bad}\n[identity]\nmode = "dev"\n')
        with pytest.raises(HC.ConfigError, match="import_timeout"):
            HC.load(cfg)


def test_folder_mode_imports_still_wait_edit_timeout(tmp_path, monkeypatch):
    """Folder mode is unchanged: an import edit waits `edit_timeout` (300 s by default), as every edit does."""
    folder = str(tmp_path / "Bracket")
    shutil.copytree(BRACKET, folder)
    s = DocumentSession(folder, spares=0, meshes=False)
    try:
        assert s.edit_timeout == 300.0 and not hasattr(s, "import_timeout")
        seen = _late_engine(monkeypatch, s)
        inline = {"op": "add_feature", "feature": step_import.import_feature_base64("box.step", "SVNP")}
        for edit in (inline, IMPORT_EDIT, STEP_EDIT, OTHER_EDIT):
            with pytest.raises(SessionError, match="did not finish in 300.0 s"):
                s.submit_edit(TAB, edit)
        assert seen == [300.0] * 4
    finally:
        s.close()
