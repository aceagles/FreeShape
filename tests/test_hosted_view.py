"""Per-person hidden items and open folders (I5.5): `set_features_hidden`, `set_part_override` with only `hidden` and
`set_folder_open` write the person's person_view row, make no Microversion and send no `changed`; the outputs and
mesh JSON a person fetches carry that person's settings over the shared ones."""
import asyncio
import http.client
import json

import aiohttp

from freeshape.engine import wire
from freeshape.hosted import db
from test_serve_hosted import CLIENT, _next, hosted  # noqa: F401  (hosted is a fixture)

B = {"X-Dev-Person": "b@example.test"}
EDIT_URL = "/documents/{}/tabs/T1/edit"


def _outputs(h, doc, headers=None):
    status, body = h.request("GET", f"/documents/{doc}/tabs/T1/outputs", headers)
    assert status == 200, body
    return wire.from_wire(body)


def _mesh(h, doc, headers=None):
    status, body = h.request("GET", f"/documents/{doc}/tabs/T1/mesh.json", headers)
    assert status == 200, body
    return json.loads(body)


def _edit(h, doc, edit, headers=None):
    status, body = h.request("POST", EDIT_URL.format(doc), headers, edit)
    assert status == 200, body
    return json.loads(body)


def _setup(hosted):
    """Open the Bracket as a Document A (dev default) and B may edit; a folder of F4..F5 exists (a shared edit)."""
    hosted.grant("b@example.test", "edit")
    hosted.start()
    doc = str(hosted.document)
    assert hosted.request("POST", f"/documents/{doc}/open")[0] == 200
    return doc


def _hidden_state(out):
    return ({p.id: p.hidden for p in out.parts}, {f.id: f.hidden for f in out.features},
            {fo.id: fo.open for fo in out.folders})


def test_a_hidden_part_is_hidden_for_its_person_only_and_makes_no_microversion_or_changed(hosted):
    doc = _setup(hosted)
    part = _outputs(hosted, doc).parts[0].id
    before = hosted.microversions()

    async def go():
        base = f"http://127.0.0.1:{hosted.port}/ws?document={doc}"
        async with aiohttp.ClientSession() as s, \
                s.ws_connect(f"{base}&client=bbbbbbb12", headers=B) as on_b, \
                s.ws_connect(f"{base}&client={CLIENT}") as on_a:
            await _next(on_b, "hello")
            await _next(on_a, "hello")
            await on_a.send_json({"type": "edit", "id": 1, "document": doc, "tab": "T1",
                                  "edit": {"op": "set_part_override", "part": part, "hidden": True}})
            assert (await _next(on_a, "view"))["tab"] == "T1"          # A's own sockets hear `view`, then the reply
            assert (await _next(on_a, "edited"))["rebuilt"] == []
            heard = []
            try:
                while True:
                    msg = await asyncio.wait_for(on_b.receive_json(), 1.5)
                    heard.append(msg["type"])
            except asyncio.TimeoutError:
                pass
            assert "changed" not in heard and "view" not in heard, heard
    asyncio.run(asyncio.wait_for(go(), 120))

    assert hosted.microversions() == before
    a, b = _mesh(hosted, doc), _mesh(hosted, doc, B)
    assert {m["id"]: m["hidden"] for m in a["meshes"]}[part] is True
    assert {m["id"]: m["hidden"] for m in b["meshes"]}[part] is False
    assert _outputs(hosted, doc).parts[0].hidden is True
    assert _outputs(hosted, doc, B).parts[0].hidden is False


def _display(h, doc, headers=None, etag=None):
    """GET the T1 display manifest: (status, decoded manifest or None, ETag)."""
    c = http.client.HTTPConnection("127.0.0.1", h.port, timeout=60)
    try:
        sent = dict(headers or {})
        if etag is not None:
            sent["If-None-Match"] = etag
        c.request("GET", f"/documents/{doc}/tabs/T1/display", headers=sent)
        r = c.getresponse()
        body = r.read()
        return r.status, (wire.from_wire(body) if r.status == 200 else None), r.getheader("ETag")
    finally:
        c.close()


def test_the_display_carries_each_persons_hidden_parts_and_sketches_and_a_view_edit_is_no_304(hosted):
    """The browser draws from /display (I2.7), so a person's eye must be laid over it as over /outputs: the ETag
    held from before the hide is not a 304, A's manifest has the part hidden, B's does not, and the mesh keys stay."""
    doc = _setup(hosted)
    status, before, etag = _display(hosted, doc)
    assert status == 200 and etag
    part = before.parts[0].id
    assert before.parts[0].hidden is False
    sketch = {f.id: f.hidden for f in before.features}["F4"]
    _edit(hosted, doc, {"op": "set_part_override", "part": part, "hidden": True})
    _edit(hosted, doc, {"op": "set_features_hidden", "ids": ["F4"], "value": not sketch})

    status, mine, my_etag = _display(hosted, doc, etag=etag)
    assert status == 200, "a view edit must not leave the held manifest current (a stale 304)"
    assert my_etag != etag
    assert {p.id: p.hidden for p in mine.parts}[part] is True
    assert {f.id: f.hidden for f in mine.features}["F4"] is (not sketch)
    assert [p.mesh for p in mine.parts] == [p.mesh for p in before.parts]     # laid over, not built again
    assert _display(hosted, doc, etag=my_etag)[0] == 304                      # unchanged view: 304 again

    status, theirs, their_etag = _display(hosted, doc, B)
    assert status == 200 and their_etag == etag
    assert {p.id: p.hidden for p in theirs.parts}[part] is False
    assert {f.id: f.hidden for f in theirs.features}["F4"] is sketch

    _edit(hosted, doc, {"op": "set_part_override", "part": part, "hidden": False})
    status, shown, _ = _display(hosted, doc, etag=my_etag)
    assert status == 200 and {p.id: p.hidden for p in shown.parts}[part] is False


def test_a_hidden_sketch_is_hidden_for_its_person_only(hosted):
    doc = _setup(hosted)
    before = hosted.microversions()
    shared = {f.id: f.hidden for f in _outputs(hosted, doc).features}["F4"]
    reply = _edit(hosted, doc, {"op": "set_features_hidden", "ids": ["F4"], "value": not shared})
    assert reply["rebuilt"] == [] and hosted.microversions() == before
    assert {f.id: f.hidden for f in _outputs(hosted, doc).features}["F4"] is (not shared)
    assert {f.id: f.hidden for f in _outputs(hosted, doc, B).features}["F4"] is shared
    _edit(hosted, doc, {"op": "set_features_hidden", "ids": ["F4"], "value": shared})
    assert {f.id: f.hidden for f in _outputs(hosted, doc).features}["F4"] is shared


def test_a_closed_folder_is_closed_for_its_person_only_and_kept_after_a_reopen(hosted):
    doc = _setup(hosted)
    _edit(hosted, doc, {"op": "make_folder", "ids": ["F4", "F5"], "name": "Holes", "folder": "FO1"})
    shared = _outputs(hosted, doc)
    assert [fo.id for fo in shared.folders] == ["FO1"] and shared.folders[0].open is True
    before = hosted.microversions()
    assert _edit(hosted, doc, {"op": "set_folder_open", "folder": "FO1", "value": False})["rebuilt"] == []
    assert hosted.microversions() == before
    assert _outputs(hosted, doc).folders[0].open is False
    assert _outputs(hosted, doc, B).folders[0].open is True

    assert hosted.request("POST", f"/documents/{doc}/close")[0] == 200
    assert hosted.request("POST", f"/documents/{doc}/open")[0] == 200
    assert _outputs(hosted, doc).folders[0].open is False, "A's state is kept after a reopen"
    assert _outputs(hosted, doc, B).folders[0].open is True
    with db.connect(hosted.dsn) as conn:
        rows = conn.execute("SELECT count(*) FROM person_view WHERE document = %s", (hosted.document,)).fetchone()[0]
    assert rows == 1 and hosted.microversions() == before


def test_a_view_edit_naming_nothing_real_is_refused_and_writes_nothing(hosted):
    doc = _setup(hosted)
    for edit in ({"op": "set_part_override", "part": "nope", "hidden": True},
                 {"op": "set_features_hidden", "ids": ["F2"], "value": True},        # an extrude has no eye
                 {"op": "set_folder_open", "folder": "nope", "value": False}):
        status, body = hosted.request("POST", EDIT_URL.format(doc), None, edit)
        assert status == 400, (edit, status, body)
    with db.connect(hosted.dsn) as conn:
        assert conn.execute("SELECT count(*) FROM person_view").fetchone()[0] == 0
