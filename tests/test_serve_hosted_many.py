"""Many open Documents per host (I3.1): `--max-open` bounds the open Documents (32 by default under --hosted), the
409 names the limit, and a Document no socket has been on for `--client-expiry` closes with nothing to write: every
edit is already a Microversion."""
import asyncio
import functools
import json
import os
import time
import uuid

import aiohttp

from freeshape.hosted import db
from freeshape.hosted.blobs import ObjectBlobStore
from freeshape.hosted.microversions import OP_FORMAT_VERSION
from freeshape.hosted.store_pg import PostgresStore
from test_serve_hosted import BRACKET, CLIENT, EDIT, _next, hosted  # noqa: F401  (hosted is a fixture)


def add_document(h, name):
    """A second Bracket Document (own id, own head) in the same database; its id."""
    doc = uuid.uuid4()
    with db.connect(h.dsn) as conn:
        conn.execute("INSERT INTO document (id, name, owner) VALUES (%s, %s, %s)", (doc, name, h.person))
        conn.execute("INSERT INTO workspace (id, document, name) VALUES (%s, %s, %s)", (uuid.uuid4(), doc, "main"))
        conn.commit()
    blobs = ObjectBlobStore(h.s3.url, h.s3.bucket, h.s3.access_key, h.s3.secret_key)
    seed = PostgresStore(functools.partial(db.connect, h.dsn), blobs, doc)
    with open(os.path.join(BRACKET, "document.json"), "rb") as fh:
        manifest = json.load(fh)
    manifest["id"] = str(doc)
    seed.write_manifest(json.dumps(manifest).encode())
    for t in manifest["tabs"]:
        seed.place_tab(t["id"], t["file"])
        with open(os.path.join(BRACKET, t["file"]), "rb") as fh:
            seed.write_tab(t["id"], fh.read())
    seed.commit([{"op": "import"}], h.person, "import the Bracket", OP_FORMAT_VERSION)
    seed.close()
    return str(doc)


SESSION_FIELDS = ("revision", "can_undo", "can_redo")


def _model(wire):
    """What a tab's outputs say of the model: (the StudioOutputs fields but the session's own, the buffers). The
    edit counter and the undo flags are the open session's, so a reopened Document starts them again, in folder mode
    as well; and since the header is padded to 8 bytes, "true" against "false" can move the body's length by 8, so
    neither the length nor a fixed byte range compares two sessions."""
    assert wire[:4] == b"FSW1", wire[:16]
    end = 8 + int.from_bytes(wire[4:8], "little")
    fields = json.loads(wire[8:end])["root"]["f"]
    assert set(SESSION_FIELDS) <= set(fields), sorted(fields)
    return {k: v for k, v in fields.items() if k not in SESSION_FIELDS}, wire[end:]


def test_the_open_limit_refuses_the_fourth_document_and_names_the_limit(hosted):
    docs = [str(hosted.document)] + [add_document(hosted, f"Copy {i}") for i in range(3)]
    hosted.start("--max-open", "3")
    for d in docs[:3]:
        status, body = hosted.request("POST", f"/documents/{d}/open")
        assert status == 200, body
    status, body = hosted.request("POST", f"/documents/{docs[3]}/open")
    refusal = json.loads(body)
    assert status == 409 and "3" in refusal["error"] and "--max-open" in refusal["error"], refusal
    assert refusal["limit"] == 3
    assert hosted.request("POST", f"/documents/{docs[0]}/open")[0] == 200       # one already open is not refused
    assert hosted.request("POST", f"/documents/{docs[0]}/close")[0] == 200
    assert hosted.request("POST", f"/documents/{docs[3]}/open")[0] == 200       # a slot is free again


def test_hosted_defaults_to_32_and_a_bad_limit_is_refused(hosted):
    done = hosted.run("--max-open", "0")
    assert done.returncode == 2 and "--max-open" in done.stderr
    docs = [str(hosted.document)] + [add_document(hosted, f"Copy {i}") for i in range(2)]
    hosted.start()
    for d in docs:                                                              # more than the folder-mode limit of 1
        assert hosted.request("POST", f"/documents/{d}/open")[0] == 200


def test_a_document_with_no_socket_closes_after_the_client_expiry_and_keeps_its_edit(hosted):
    hosted.start("--client-expiry", "1")
    doc = str(hosted.document)
    assert hosted.request("POST", f"/documents/{doc}/open")[0] == 200
    original = hosted.request("GET", f"/documents/{doc}/tabs/T1/outputs")[1]

    async def edit():
        async with aiohttp.ClientSession() as s, \
                s.ws_connect(f"http://127.0.0.1:{hosted.port}/ws?client={CLIENT}&document={doc}") as ws:
            await _next(ws, "hello")
            await ws.send_json({"type": "edit", "id": 1, "document": doc, "tab": "T1", "edit": EDIT})
            await _next(ws, "edited")
    asyncio.run(asyncio.wait_for(edit(), 120))
    before = hosted.microversions()
    status, edited = hosted.request("GET", f"/documents/{doc}/tabs/T1/outputs")
    assert status == 200, edited
    start = time.monotonic()
    while True:                                                                 # the session closed: /documents says so
        status, body = hosted.request("GET", "/documents")
        assert status == 200, body
        row = next(r for r in json.loads(body)["documents"] if r["id"] == doc)
        if not row["open"]:
            break
        assert time.monotonic() - start < 3, row
        time.sleep(0.1)
    assert hosted.microversions() == before                                     # nothing written on close
    status, body = hosted.request("POST", f"/documents/{doc}/open")
    assert status == 200, body
    status, body = hosted.request("GET", f"/documents/{doc}/tabs/T1/outputs")
    assert status == 200, body
    assert _model(body) == _model(edited), "reopening shows the last edit"
    assert _model(body) != _model(original), "the edit changed the model"
