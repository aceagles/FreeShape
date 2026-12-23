"""F38: POST /documents/<id>/tabs/<tab>/measure answers the measurement of a selection (freeshape/measure.py), through
the engine's `measure` request: what the desktop shows beside the view when the selection changes. The shapes are in
the serve.py docstring ("Measure"). Each test builds its own root, registry and server, so each passes alone."""
import http.client
import json
import os
import shutil
import threading

import pytest

from conftest import EXAMPLES_DIR
from freeshape import doc_lock
from freeshape import doc_registry as R
from freeshape import kernel as K
from freeshape import measure as M
from freeshape import picking as PK
from freeshape import serve as SV
from freeshape.engine import InProcessEngine, ProcessEngine
from freeshape.engine import process as P
from freeshape.engine import wire
from freeshape.engine.contract import BadPick, EngineError

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HINGE = os.path.join(ROOT, "examples", "documents", "hinge")
BRACKET = os.path.join(ROOT, "examples", "documents", "bracket")
BRACKET_FILE = os.path.join(EXAMPLES_DIR, "bracket.fshape")


class _Root:
    def __init__(self, tmp_path):
        self.root = str(tmp_path / "Documents")
        self.data = str(tmp_path / "data")
        os.makedirs(self.root)
        self.registry = R.DocRegistry(os.path.join(self.data, R.REGISTRY_NAME))
        self.server = SV.make_server(None, 0, registry=self.registry, root=self.root)
        self.port = self.server.port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        assert self.server.wait_started(30)

    def copy(self, source, name):
        path = os.path.join(self.root, name)
        shutil.copytree(source, path)
        with open(os.path.join(path, "document.json")) as fh:
            doc_id = json.load(fh)["id"]
        self.registry.register_created(doc_id, path)
        return doc_id, os.path.realpath(path)

    def request(self, method, path, body=None, raw=None):
        h = {"Host": f"127.0.0.1:{self.port}"}
        if method == "POST":
            h["Content-Type"] = "application/json"
        data = raw if raw is not None else (json.dumps(body if body is not None else {}).encode()
                                            if method == "POST" else None)
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=90)
        try:
            c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            for k, v in h.items():
                c.putheader(k, v)
            if data is not None:
                c.putheader("Content-Length", str(len(data)))
            c.endheaders(data)
            r = c.getresponse()
            payload = r.read()
            if r.getheader("Content-Type", "").startswith("application/json"):
                payload = json.loads(payload)
            return r.status, payload
        finally:
            c.close()

    def ok(self, method, path, body=None, expect=200):
        status, payload = self.request(method, path, body)
        assert status == expect, (method, path, status, payload)
        return payload

    def close(self):
        try:
            SV.close_all(self.server, None)
        finally:
            P.SPARES.clear()


@pytest.fixture
def root(tmp_path):
    made = []

    def make():
        r = _Root(tmp_path)
        made.append(r)
        return r
    try:
        yield make
    finally:
        for r in made:
            r.close()


def _open(root, source=BRACKET, name="Doc"):
    r = root()
    doc_id, folder = r.copy(source, name)
    r.ok("POST", f"/documents/{doc_id}/open")
    return r, doc_id, folder


def _outputs(r, doc_id, tab="T1"):
    return wire.from_wire(r.request("GET", f"/documents/{doc_id}/tabs/{tab}/outputs")[1])


def _measure(r, doc_id, picks, tab="T1", expect=200):
    status, payload = r.request("POST", f"/documents/{doc_id}/tabs/{tab}/measure", {"picks": picks})
    assert status == expect, (status, payload)
    return payload


def _pick(part, kind, index=None, **kw):
    p = {"part": part, "kind": kind, **kw}
    if index is not None:
        p["index"] = index
    return p


def _local():
    """The bracket built in this process: (engine, state, part id, its shape). The answer key for the route."""
    eng = InProcessEngine()
    tab = eng.open_tab(BRACKET_FILE)
    eng.outputs(tab)
    st = eng._get(tab).doc.state
    pid = next(iter(st.parts))
    return eng, st, pid, st.parts[pid].shape


def _plain(m):
    """`measure.measure`'s answer as the route sends it."""
    line = m["line"]
    return {"title": m["title"], "rows": [list(row) for row in m["rows"]],
            "line": None if line is None else [[float(c) for c in p] for p in line]}


def _same(got, want):
    assert got is not None and want is not None
    assert (got["title"], got["rows"]) == (want["title"], want["rows"])
    if want["line"] is None:
        assert got["line"] is None
    else:
        assert len(got["line"]) == 2 and all(len(p) == 3 for p in got["line"])
        for a, b in zip(got["line"], want["line"]):
            assert a == pytest.approx(b, abs=1e-6)


def _apart(shape):
    """0-based indices of two faces of `shape` with a distance between them (so the measurement has a line)."""
    faces = K.faces(shape)
    for i in range(len(faces)):
        for j in range(i + 1, len(faces)):
            if M.measure([("face", faces[i]), ("face", faces[j])])["line"] is not None:
                return i, j
    raise AssertionError("the bracket has no two faces apart")


# ---------------------------------------------------------------------- the answers

def test_one_item_gives_its_own_facts(root):
    r, doc_id, _ = _open(root)
    eng, st, pid, shape = _local()
    with eng:
        reply = _measure(r, doc_id, [_pick(pid, "face", 1)])
        assert (reply["document"], reply["tab"]) == (doc_id, "T1") and isinstance(reply["revision"], int)
        _same(reply["measure"], _plain(M.measure([("face", K.faces(shape)[0])])))
        assert reply["measure"]["title"] == "Face" and reply["measure"]["rows"][0][0] == "Area"
        assert reply["measure"]["line"] is None
        # the index is 1-based: face 2 is the second face, not the third
        _same(_measure(r, doc_id, [_pick(pid, "face", 2)])["measure"], _plain(M.measure([("face", K.faces(shape)[1])])))
        edge = _measure(r, doc_id, [_pick(pid, "edge", 1)])["measure"]
        _same(edge, _plain(M.measure([("edge", K.edges(shape)[0])])))
        assert edge["title"] == "Edge" and edge["rows"][0][0] == "Length"
        # a part is named as the desktop names it: by the part's name
        part = _measure(r, doc_id, [_pick(pid, "part")])["measure"]
        _same(part, _plain(M.measure([("part", shape)], [st.parts[pid].name])))
        assert part["title"] == st.parts[pid].name and "Volume" in dict(part["rows"])
        sid = next(s for s, sr in st.sketches.items() if sr.regions)
        region = _measure(r, doc_id, [_pick(sid, "region", 1)])["measure"]
        _same(region, _plain(M.measure([("region", st.sketches[sid].regions[0])])))
        assert region["title"] == "Sketch region"


def test_two_items_give_a_distance_and_the_line_between_the_measured_points(root):
    r, doc_id, _ = _open(root)
    eng, _st, pid, shape = _local()
    with eng:
        i, j = _apart(shape)
        faces = K.faces(shape)
        got = _measure(r, doc_id, [_pick(pid, "face", i + 1), _pick(pid, "face", j + 1)])["measure"]
        want = _plain(M.measure([("face", faces[i]), ("face", faces[j])]))
        _same(got, want)
        assert got["title"] == "Measurement" and got["rows"][0][0] == "Minimum distance"
        assert got["line"] is not None and got["line"][0] != got["line"][1]
        assert all(isinstance(c, float) for p in got["line"] for c in p)
        # a face and an edge, in the order sent
        mixed = _measure(r, doc_id, [_pick(pid, "edge", 1), _pick(pid, "face", j + 1)])["measure"]
        _same(mixed, _plain(M.measure([("edge", K.edges(shape)[0]), ("face", faces[j])])))


def test_many_items_give_the_totals(root):
    r, doc_id, _ = _open(root)
    eng, _st, pid, shape = _local()
    with eng:
        faces, edges = K.faces(shape), K.edges(shape)
        got = _measure(r, doc_id, [_pick(pid, "face", n) for n in (1, 2, 3)])["measure"]
        _same(got, _plain(M.measure([("face", f) for f in faces[:3]])))
        assert got["title"] == "3 faces" and got["rows"][0][0] == "Total area" and got["line"] is None
        got = _measure(r, doc_id, [_pick(pid, "edge", n) for n in (1, 2, 3, 4)])["measure"]
        _same(got, _plain(M.measure([("edge", e) for e in edges[:4]])))
        assert got["title"] == "4 edges" and got["rows"][0][0] == "Total length"
        mixed = _measure(r, doc_id, [_pick(pid, "face", 1), _pick(pid, "edge", 1), _pick(pid, "part")])["measure"]
        assert mixed == {"title": "3 items selected", "rows": [], "line": None}
        full = _measure(r, doc_id, [_pick(pid, "face", 1)] * PK.MAX_PICKS)["measure"]
        assert full["title"] == f"{PK.MAX_PICKS} faces"


def test_nothing_to_measure_is_a_null_measure(root):
    r, doc_id, _ = _open(root)
    pid = _outputs(r, doc_id).parts[0].id
    reply = _measure(r, doc_id, [])
    assert reply["measure"] is None and reply["document"] == doc_id and reply["tab"] == "T1"
    # a vertex is not measured (the desktop leaves it out): alone it is nothing, beside a face the face is measured
    assert _measure(r, doc_id, [_pick(pid, "vertex", 1)])["measure"] is None
    assert _measure(r, doc_id, [_pick(pid, "vertex", 1), _pick(pid, "face", 1)])["measure"]["title"] == "Face"
    # it is still checked
    assert _measure(r, doc_id, [_pick(pid, "vertex", 99999)], expect=400)["error"].startswith("picks[0].index")


def test_a_bad_pick_is_a_400_naming_the_field_never_a_500(root):
    r, doc_id, _ = _open(root)
    pid = _outputs(r, doc_id).parts[0].id
    path = f"/documents/{doc_id}/tabs/T1/measure"
    ok = _pick(pid, "face", 1)

    def post(body):
        status, payload = r.request("POST", path, body)
        assert status == 400, (str(body)[:100], status, payload)
        return payload["error"]
    assert post({}).startswith("picks:") and post({"picks": None}).startswith("picks:")
    assert post({"picks": "x"}).startswith("picks:") and post({"picks": {"0": ok}}).startswith("picks:")
    assert post({"picks": [ok] * (PK.MAX_PICKS + 1)}).startswith("picks:")
    assert post({"picks": [ok], "dialog": "0" * 16}).startswith("dialog: unknown field")
    assert post({"picks": [ok], "extra": 1}).startswith("extra: unknown field")
    assert post({"picks": [ok, "x"]}).startswith("picks[1]:")
    assert post({"picks": [ok, {"kind": "face"}]}).startswith("picks[1].part")
    assert post({"picks": [_pick(pid, "bogus", 1)]}).startswith("picks[0].kind")
    assert post({"picks": [_pick(pid, "face")]}).startswith("picks[0].index")
    assert post({"picks": [_pick(pid, "face", 0)]}).startswith("picks[0].index")
    assert post({"picks": [_pick(pid, "face", True)]}).startswith("picks[0].index")
    assert post({"picks": [_pick(pid, "face", 99999)]}).startswith("picks[0].index")
    assert post({"picks": [ok, _pick(pid, "edge", 99999)]}).startswith("picks[1].index")
    assert post({"picks": [_pick(pid, "part", 1)]}).startswith("picks[0].index")
    assert post({"picks": [_pick("nope", "face", 1)]}).startswith("picks[0].part")
    assert post({"picks": [_pick("../../etc/passwd", "part")]}).startswith("picks[0].part")
    assert post({"picks": [_pick("nope", "region", 1)]}).startswith("picks[0].part")
    assert post({"picks": [dict(ok, point=[1, 2])]}).startswith("picks[0].point")
    assert post({"picks": [dict(ok, colour="red")]}).startswith("picks[0].colour")
    # `want` belongs to the refs route: a measurement does not depend on a field
    assert post({"picks": [dict(ok, want=["face"])]}).startswith("picks[0].want")
    status, body = r.request("POST", path, raw=b"{not json")
    assert status == 400 and body["error"]
    assert _measure(r, doc_id, [ok])["measure"]["title"] == "Face"       # the server still answers


def test_unknown_document_tab_and_method(root):
    r, doc_id, _ = _open(root)
    pid = _outputs(r, doc_id).parts[0].id
    body = {"picks": [_pick(pid, "face", 1)]}
    assert r.request("POST", f"/documents/{doc_id}/tabs/T9/measure", body)[0] == 404
    assert r.request("POST", "/documents/nosuchdoc/tabs/T1/measure", body)[0] == 404
    assert r.request("GET", f"/documents/{doc_id}/tabs/T1/measure")[0] == 405
    assert r.request("POST", "/tabs/T1/measure", body)[0] == 404       # no un-prefixed alias for a new route
    assert r.request("POST", f"/documents/{doc_id}/tabs/T1/measure/x", body)[0] == 404


def test_measure_changes_nothing_and_a_read_only_document_answers(root):
    r = root()
    doc_id, folder = r.copy(BRACKET, "Doc")
    held = doc_lock.acquire(folder, "desktop")
    opened = r.ok("POST", f"/documents/{doc_id}/open")
    assert opened["read_only"] is True
    out = _outputs(r, doc_id)
    pid = out.parts[0].id
    reply = _measure(r, doc_id, [_pick(pid, "face", 1), _pick(pid, "face", 2)])
    assert reply["measure"]["title"] == "Measurement" and reply["revision"] == out.revision
    after = _outputs(r, doc_id)
    assert (after.revision, after.can_undo, after.can_redo) == (out.revision, out.can_undo, out.can_redo)
    assert doc_lock.holder(folder).instance == held.instance


def test_an_assembly_measures_instances_where_they_are_placed(root):
    r, doc_id, _ = _open(root, HINGE, "Hinge")
    out = _outputs(r, doc_id, "T2")
    insts = [i for i in out.instances if i.part is not None]
    assert len(insts) >= 2, "the hinge example has two instances"
    a, b = insts[0], insts[1]
    # a part is named by its instance, as on the desktop
    one = _measure(r, doc_id, [_pick(a.id, "part")], tab="T2")["measure"]
    assert one["title"] == a.name and "Volume" in dict(one["rows"])
    face = _measure(r, doc_id, [_pick(a.id, "face", 1)], tab="T2")["measure"]
    assert face["title"] == "Face" and face["rows"][0][0] == "Area"
    two = _measure(r, doc_id, [_pick(a.id, "part"), _pick(b.id, "part")], tab="T2")["measure"]
    assert two["title"] == "Measurement" and two["rows"][0][0] == "Minimum distance"
    many = _measure(r, doc_id, [_pick(a.id, "part"), _pick(b.id, "part"), _pick(a.id, "part")], tab="T2")["measure"]
    assert many["title"] == "3 parts"
    assert _measure(r, doc_id, [], tab="T2")["measure"] is None
    # an element is read on the placed instance: a face of an instance moved 1000 mm is 1000 mm further away
    far = [[float(c) for c in row] for row in b.T]
    far[0][3] += 1000.0
    r.ok("POST", f"/documents/{doc_id}/tabs/T2/edit", {"op": "delete_mates", "ids": [m.id for m in out.mates]})
    for inst in (a, b):
        r.ok("POST", f"/documents/{doc_id}/tabs/T2/edit", {"op": "set_fixed", "instance": inst.id, "value": inst is a})
    r.ok("POST", f"/documents/{doc_id}/tabs/T2/edit", {"op": "move_instance", "instance": b.id, "T": far})
    moved = _measure(r, doc_id, [_pick(a.id, "part"), _pick(b.id, "part")], tab="T2")["measure"]
    gap = float(dict(moved["rows"])["Minimum distance"].split()[0])
    assert gap > 500 and moved["line"] is not None, moved
    # refusals name the field; a part id of the Part Studio is not an instance id
    for picks, field in (([_pick("nope", "part")], "picks[0].part"), ([_pick(a.id, "face", 99999)], "picks[0].index"),
                         ([_pick(a.id, "part"), _pick(a.id, "edge", 0)], "picks[1].index"),
                         # a kind an Assembly does not measure is still refused on an unknown instance (FS-78)
                         ([_pick("nope", "vertex", 1)], "picks[0].part"),
                         ([_pick(a.id, "part"), _pick("nope", "region", 1)], "picks[1].part")):
        assert _measure(r, doc_id, picks, tab="T2", expect=400)["error"].startswith(field)


def test_the_engine_request_is_a_query_on_both_executors():
    """The contract: `measure` on the in-process and on the process engine give one answer, move no revision, add
    nothing to the process engine's edit log, and refuse what it should."""
    sets = [[_pick("F2/1", "face", 1)], [_pick("F2/1", "face", 1), _pick("F2/1", "face", 2)],
            [_pick("F2/1", "edge", n) for n in (1, 2, 3)], [_pick("F2/1", "part")], [_pick("F1", "region", 1)],
            [_pick("F2/1", "vertex", 1)]]
    answers = []
    for make in (InProcessEngine, ProcessEngine):
        with make() as eng:
            tab = eng.open_tab(BRACKET_FILE)
            out = eng.outputs(tab)
            assert next(iter(out.parts)).id == "F2/1"
            before = (out.revision, out.can_undo, out.can_redo, eng.rebuild_counts())
            log = list(eng._get(tab).edits) if make is ProcessEngine else None
            got = [eng.measure(tab, picks) for picks in sets]
            assert json.loads(json.dumps(got)) == got                    # plain JSON values
            after = eng.outputs(tab)
            assert (after.revision, after.can_undo, after.can_redo, eng.rebuild_counts()) == before
            if log is not None:
                assert eng._get(tab).edits == log and eng._get(tab).revision == before[0]
            for bad in ([_pick("nope", "face", 1)], [_pick("F2/1", "face", 999)], [{"kind": "face"}], "x", [],
                        [dict(_pick("F2/1", "face", 1), want=["face"])]):
                with pytest.raises(BadPick):
                    eng.measure(tab, bad)
            answers.append(got)
    assert [a and a["title"] for a in answers[0]] == ["Face", "Measurement", "3 edges", answers[0][3]["title"],
                                                       "Sketch region", None]
    for a, b in zip(answers[0], answers[1]):
        if a is None:
            assert b is None
        else:
            _same(b, a)
    with ProcessEngine() as eng:
        t = eng.new_tab("variables")
        with pytest.raises(EngineError, match="Part Studio or an Assembly"):
            eng.measure(t, sets[0])
