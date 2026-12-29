"""Files over `python -m freeshape serve` (slice S11, gate I11.12): no Qt, no network beyond loopback.

Part of the cumulative smoke gate (see s00_baseline.py for the convention; style as sw9_assembly_types.py). One server over
a Documents root and data directory of its own, holding a copy of the example bracket Document, started with
`--file-root lib=<a library folder this script builds: two STEP files and a manifest.csv>` and
`--export-root out=<an empty folder>`. It never reads /home/ncr/component-library or any path outside its temp folder and
the repo. One line per step, ending `ok`; a failed step prints why and the script exits 1 with no `SW11 OK`. The server is
stopped on success and on failure.

Steps:
  GET /files names the file root and the export root
  GET /files/lib?q= finds a part and shows its licence from the manifest
  import it into the bracket's Part Studio by {root, entry}: one more part, the volume of the file's box
  upload a box STEP into a new tab
  export the first part as STL and the Part Studio as STEP, read both back with the kernel
  save the STL into the export root, read the file back from the folder
  a second save without replace is 409; replace true replaces; a name ../x lands inside the folder
  download the .fsdoc, unpack it, open it with the desktop's document class: the same tabs, parts and volumes
  post the archive back: a second Document, listed, that opens with the same parts
  a traversal dir, a zip-slip archive and an over-size body are refused and change nothing

    both fs_py scripts/smoke/sw11_files.py
"""

import http.client
import json
import os
import io
import queue
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import struct
import traceback
import urllib.parse
import zipfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="sw11_files_")
os.environ["FREESHAPE_DATA_DIR"] = os.path.join(TMP, "appdata")     # nothing may touch a real user folder
os.environ["XDG_DATA_HOME"] = os.path.join(TMP, "xdg")
os.environ["HOME"] = os.path.join(TMP, "home")
os.environ["FREESHAPE_PLUGIN_DIR"] = os.path.join(TMP, "plugins")
for _d in ("appdata", "xdg", "home", "plugins"):
    os.makedirs(os.path.join(TMP, _d), exist_ok=True)

from freeshape import doc_registry as R  # noqa: E402

READY_TIMEOUT = 120
STOP_TIMEOUT = 60
HTTP_TIMEOUT = 120
DEADLINE = 120.0
CLIENT = "client-sw11-smoke"


class Fail(Exception):
    pass


def check(cond, msg):
    if not cond:
        raise Fail(msg)


STEPS = []
SERVERS = []         # every Server started, so the cleanup reaches them all


def step(name):
    """Run a step function; print `name ... ok`, or the reason and exit 1 (the servers are stopped by the caller)."""
    def deco(fn):
        try:
            fn()
        except BaseException as e:                   # noqa: BLE001 -- any failure fails the gate (asserts included)
            print(f"{name} ... FAILED: {e!r}", flush=True)
            if not isinstance(e, Fail):
                traceback.print_exc()
            raise SystemExit(1)
        STEPS.append(name)
        print(f"{name} ... ok", flush=True)
        return fn
    return deco


def wait_for(pred, what, deadline=DEADLINE):
    """Poll `pred` until it is true; a deadline, never a fixed sleep."""
    end = time.monotonic() + deadline
    while time.monotonic() < end:
        got = pred()
        if got:
            return got
        time.sleep(0.05)
    raise Fail(f"timed out waiting for {what}")


def server_env():
    return dict(os.environ, PYTHONPATH=ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""),
                QT_QPA_PLATFORM="offscreen")


class Server:
    """`freeshape serve <root> --data-dir <data> ...` as a process of its own."""

    def __init__(self, root, data, *extra):
        self.stderr = []
        self.proc = subprocess.Popen([sys.executable, "-m", "freeshape", "serve", root, "--port", "0",
                                      "--data-dir", data, *extra],
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=TMP,
                                     env=server_env(), start_new_session=True)
        SERVERS.append(self)
        lines = queue.Queue()

        def pump(stream, sink):
            for line in iter(stream.readline, ""):          # drains for ever so a full pipe never stalls the server
                sink(line)

        threading.Thread(target=pump, args=(self.proc.stdout, lines.put), daemon=True).start()
        threading.Thread(target=pump, args=(self.proc.stderr, self.stderr.append), daemon=True).start()
        deadline = time.monotonic() + READY_TIMEOUT
        while True:
            try:
                line = lines.get(timeout=0.5)
            except queue.Empty:
                line = None
            if line is not None and line.startswith("FREESHAPE_SERVE_READY port="):
                self.port = int(line.split()[1].split("=")[1])
                return
            if line is not None:
                raise Fail(f"unexpected stdout before the ready line: {line!r}")
            if self.proc.poll() is not None:
                time.sleep(0.3)
                raise Fail(f"the server exited {self.proc.returncode} before the ready line; stderr: {''.join(self.stderr)}")
            if time.monotonic() > deadline:
                raise Fail(f"no ready line within {READY_TIMEOUT} s; stderr: {''.join(self.stderr)[-500:]}")

    def request(self, method, path, body=None, raw=None, ctype=None, length=None, client=CLIENT):
        """(status, reply as JSON or bytes). `body` is sent as JSON; `raw` is sent as it is with `ctype`; `length`
        overrides Content-Length (a header that promises more than is sent)."""
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=HTTP_TIMEOUT)
        try:
            data, kind = None, None
            if raw is not None:
                data, kind = raw, ctype
            elif method in ("POST", "DELETE"):
                data, kind = json.dumps(body if body is not None else {}).encode(), "application/json"
            c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            c.putheader("Host", f"127.0.0.1:{self.port}")
            c.putheader("X-Client-Id", client)
            if data is not None:
                c.putheader("Content-Type", kind)
                c.putheader("Content-Length", str(len(data) if length is None else length))
            c.endheaders()
            if data is not None:
                try:
                    c.send(data)
                except OSError:
                    pass                                    # the server answered a 413 before it read the body
            r = c.getresponse()
            payload = r.read()
            if r.getheader("Content-Type", "").startswith("application/json"):
                payload = json.loads(payload)
            return r.status, payload
        finally:
            c.close()

    def ok(self, method, path, body=None, status=200, **kw):
        got, payload = self.request(method, path, body, **kw)
        check(got == status, f"{method} {path} -> {got} {payload!r}")
        return payload

    def kill(self):
        """SIGKILL: nothing is saved, no lock released, no autosave written on the way out."""
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGKILL)
        self.proc.wait(STOP_TIMEOUT)

    def stop(self):
        """SIGTERM, bounded wait; whatever happens, kill what is left of the process group."""
        try:
            if self.proc.poll() is None:
                self.proc.send_signal(signal.SIGTERM)
                try:
                    self.proc.wait(STOP_TIMEOUT)
                except subprocess.TimeoutExpired:
                    pass
        finally:
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)    # a no-op when the group is already empty
            except (ProcessLookupError, PermissionError):
                pass
            self.proc.wait()
            for s in (self.proc.stdout, self.proc.stderr):
                try:
                    s.close()
                except Exception:                           # noqa: BLE001
                    pass


def new_area(name):
    """A Documents root and a data directory (with its registry) of their own."""
    root, data = os.path.join(TMP, name, "Documents"), os.path.join(TMP, name, "data")
    os.makedirs(root)
    return root, data, R.DocRegistry(os.path.join(data, R.REGISTRY_NAME))


BRACKET = os.path.join(ROOT, "examples", "documents", "bracket")
OCTET = "application/octet-stream"
MANIFEST = ("source,licence,path,bytes,authors,url\n"
            'bearings,CC-BY-4.0,skate-608.step,0,"Ann Author, Bo Writer",https://example.org/skate-608\n'
            "fasteners,CC0-1.0,nut-block.step,0,Cy Maker,https://example.org/nut-block\n")
SKATE = (22.0, 22.0, 7.0)       # the two library parts are boxes of these sizes (x, y, z, mm)
NUT = (10.0, 10.0, 5.0)


def box_step(size, path):
    """A STEP file of a box with the given sizes, written by the kernel; its bytes."""
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from freeshape import kernel as K
    K.export_step([BRepPrimAPI_MakeBox(*size).Shape()], path)
    with open(path, "rb") as fh:
        return fh.read()


def build_library(folder):
    """The library: bearings/skate-608.step, fasteners/nut-block.step and manifest.csv."""
    os.makedirs(os.path.join(folder, "bearings"))
    os.makedirs(os.path.join(folder, "fasteners"))
    box_step(SKATE, os.path.join(folder, "bearings", "skate-608.step"))
    box_step(NUT, os.path.join(folder, "fasteners", "nut-block.step"))
    with open(os.path.join(folder, "manifest.csv"), "w") as fh:
        fh.write(MANIFEST)


def volume(size):
    return size[0] * size[1] * size[2]


def wait_job(server, doc_id, job, timeout=300):
    """I4.7: POST .../import queues an Import job (202); wait until it is done, which is when its feature is in the tab."""
    import time
    deadline = time.monotonic() + timeout
    while True:
        found = next(j for j in server.ok("GET", f"/documents/{doc_id}/import-jobs")["jobs"] if j["id"] == job["id"])
        if found["state"] == "done":
            return found
        check(found["state"] in ("queued", "running") and time.monotonic() < deadline, f"import job: {found}")
        time.sleep(0.3)


def parts_of(server, doc_id, tab):
    """{part id: volume} of a tab, as the served outputs give them."""
    from freeshape import kernel as K
    from freeshape.engine import wire
    got, raw = server.request("GET", f"/documents/{doc_id}/tabs/{tab}/outputs")
    check(got == 200 and isinstance(raw, bytes), f"outputs of {tab}: {got}")
    return {p.id: K.volume(K.shape_from_brep(p.brep)) for p in wire.from_wire(raw).parts}


def folder_volumes(folder, registry):
    """[(tab id, kind, name, sorted part volumes)] of a Document folder, from the desktop's own document class."""
    from freeshape import doc_folder as DF
    from freeshape import kernel as K
    fd = DF.FolderDocument.open(folder, registry=registry)
    try:
        check(fd.errors == {}, f"{folder} opened with errors {fd.errors!r}")
        return [(t.id, t.kind, t.name, sorted(round(K.volume(p.shape), 3) for p in t.doc.state.parts.values()))
                for t in fd.tabs if t.kind == "studio"]
    finally:
        fd.close()


def write(path, data):
    with open(path, "wb") as fh:
        fh.write(data)


def main():
    code = 1
    try:
        run()
        code = 0
    except SystemExit as e:
        code = e.code
    except BaseException:                               # noqa: BLE001
        traceback.print_exc()
    finally:
        for s in SERVERS:
            s.stop()
        shutil.rmtree(TMP, ignore_errors=True)
    if code == 0:
        print(f"SW11 OK: {len(STEPS)} steps")
    return code


def run():
    from freeshape import doc_archive as A
    from freeshape import kernel as K
    from OCP.RWStl import RWStl

    root, data, registry = new_area("one")
    lib, out = os.path.join(TMP, "lib"), os.path.join(TMP, "out")
    os.makedirs(out)
    build_library(lib)
    folder = os.path.join(root, "Bracket")
    shutil.copytree(BRACKET, folder)
    with open(os.path.join(folder, "document.json")) as fh:
        doc_id = json.load(fh)["id"]
    registry.register_created(doc_id, folder)
    server = Server(root, data, "--file-root", f"lib={lib}", "--export-root", f"out={out}")
    check(server.ok("POST", f"/documents/{doc_id}/open")["read_only"] is False, "open for editing")
    tab = "T1"
    state = {}

    @step("GET /files names the file root lib (2 files) and the export root out")
    def _():
        got = server.ok("GET", "/files")
        check([(r["name"], r["files"]) for r in got["roots"]] == [("lib", 2)], got)
        check([r["name"] for r in got["export_roots"]] == ["out"], got)

    @step("GET /files/lib?q=skate finds one entry and shows its licence, authors and url from the manifest")
    def _():
        got = server.ok("GET", "/files/lib?q=skate")
        check(got["total"] == 1, got)
        e = got["entries"][0]
        check((e["file"], e["licence"], e["authors"], e["url"]) ==
              ("skate-608.step", "CC-BY-4.0", "Ann Author, Bo Writer", "https://example.org/skate-608"), e)
        state["entry"] = e["id"]
        top = server.ok("GET", "/files/lib")
        check(sorted(d["name"] for d in top["dirs"]) == ["bearings", "fasteners"], top["dirs"])

    @step("import the entry into the bracket's Part Studio by {root, entry}: one more part, a box of the file's volume")
    def _():
        state["before"] = parts_of(server, doc_id, tab)
        reply = server.ok("POST", f"/documents/{doc_id}/tabs/{tab}/import", {"root": "lib", "entry": state["entry"]}, status=202)
        check(reply["name"] == "skate-608.step" and reply["tab"] == tab, reply)      # I4.7: the reply is the Import job
        wait_job(server, doc_id, reply)
        after = parts_of(server, doc_id, tab)
        added = [v for pid, v in after.items() if pid not in state["before"]]
        check(len(after) == len(state["before"]) + 1 and len(added) == 1, f"{state['before']} -> {after}")
        check(abs(added[0] - volume(SKATE)) < 1e-3, f"imported volume {added[0]}")
        state["parts"] = after

    @step("upload a box STEP into a new Part Studio tab (octet-stream, ?name=&new_tab=1)")
    def _():
        raw = box_step(NUT, os.path.join(TMP, "nut.step"))
        q = urllib.parse.urlencode({"name": "nut.step", "new_tab": "1"})
        reply = server.ok("POST", f"/documents/{doc_id}/tabs/{tab}/import?{q}", raw=raw, ctype=OCTET, status=202)
        made = next(t for t in reply["tabs"] if t["id"] == reply["tab"])
        check(made["name"] == "nut" and reply["tab"] != tab, made)
        state["new_tab"] = reply["tab"]
        wait_job(server, doc_id, reply)
        got = parts_of(server, doc_id, state["new_tab"])
        check(len(got) == 1 and abs(next(iter(got.values())) - volume(NUT)) < 1e-3, got)

    @step("export the first part as STL and the Part Studio as STEP; both read back with the kernel")
    def _():
        first = next(iter(state["parts"]))
        got, stl = server.request("GET", f"/documents/{doc_id}/tabs/{tab}/export?format=stl&parts={first}")
        check(got == 200 and isinstance(stl, bytes), f"stl -> {got}")
        state["stl"] = stl
        path = os.path.join(TMP, "part.stl")
        write(path, stl)
        triangles = struct.unpack("<I", stl[80:84])[0]
        check(len(stl) == 84 + 50 * triangles and triangles > 0, "not a binary STL")
        mesh = RWStl.ReadFile_s(path)
        check(mesh is not None and mesh.NbTriangles() == triangles, f"the kernel read {mesh and mesh.NbTriangles()}")
        got, step_bytes = server.request("GET", f"/documents/{doc_id}/tabs/{tab}/export?format=step")
        check(got == 200 and step_bytes.startswith(b"ISO-10303-21;"), f"step -> {got}")
        path = os.path.join(TMP, "studio.step")
        write(path, step_bytes)
        total = sum(K.volume(s) for s in K.import_step(path))
        check(abs(total - sum(state["parts"].values())) < 1e-2, f"STEP volume {total} vs {sum(state['parts'].values())}")

    @step("save the STL into the export root: 201, and the file in the folder is the download, read back with the kernel")
    def _():
        first = next(iter(state["parts"]))
        body = {"root": "out", "format": "stl", "parts": [first]}
        state["save"] = body
        reply = server.ok("POST", f"/documents/{doc_id}/tabs/{tab}/export", body, status=201)
        check(reply["root"] == "out" and reply["replaced"] is False and reply["name"].endswith(".stl"), reply)
        check(out not in json.dumps(reply), "the reply names the server's folder")
        saved = [f for f in os.listdir(out) if not f.startswith(".freeshape-export-")]
        check(saved == [reply["name"]], saved)
        with open(os.path.join(out, reply["name"]), "rb") as fh:
            check(fh.read() == state["stl"], "the saved file differs from the download")
        check(RWStl.ReadFile_s(os.path.join(out, reply["name"])).NbTriangles() > 0, "the kernel reads no triangles")
        state["saved_name"] = reply["name"]

    @step("a second save without replace is 409 and keeps the file; replace true replaces it")
    def _():
        got = server.ok("POST", f"/documents/{doc_id}/tabs/{tab}/export", state["save"], status=409)
        check(got["error"] == "exists" and got["name"] == state["saved_name"], got)
        got = server.ok("POST", f"/documents/{doc_id}/tabs/{tab}/export", dict(state["save"], replace=True), status=201)
        check(got["replaced"] is True, got)

    @step("a name ../x lands inside the export root as x.stl, and nothing lands beside it")
    def _():
        before = sorted(os.listdir(TMP))
        got = server.ok("POST", f"/documents/{doc_id}/tabs/{tab}/export", dict(state["save"], name="../x"), status=201)
        check(got["name"] == "x.stl", got)
        check(os.path.isfile(os.path.join(out, "x.stl")) and not os.path.exists(os.path.join(TMP, "x.stl")), "x.stl")
        check(sorted(os.listdir(TMP)) == before, "something was written outside the folder")
        check(sorted(f for f in os.listdir(out)) == sorted([state["saved_name"], "x.stl"]), os.listdir(out))

    @step("download the .fsdoc (save=1), unpack it, open it with the desktop's class: the same tabs, parts and volumes")
    def _():
        got, archive = server.request("GET", f"/documents/{doc_id}/archive?save=1")
        check(got == 200 and archive[:4] == b"PK\x03\x04", f"archive -> {got}")
        state["archive"] = archive
        reg2 = R.DocRegistry(os.path.join(TMP, "second", R.REGISTRY_NAME))
        parent = os.path.join(TMP, "second", "Documents")
        os.makedirs(parent)
        unpacked = A.unpack(archive, parent, "carried", registry=reg2)
        theirs = folder_volumes(unpacked, reg2)
        mine = folder_volumes(folder, registry)
        check(theirs == mine, f"{theirs} != {mine}")
        names = [t[2] for t in mine]
        check("nut" in names and len(mine) == 2, names)
        by_tab = {t[0]: t[3] for t in mine}
        check(by_tab[tab] == sorted(round(v, 3) for v in parts_of(server, doc_id, tab).values()), by_tab)
        check(len(by_tab[tab]) == len(state["before"]) + 1, by_tab)

    @step("post the archive back: a second Document, listed, that opens with the same parts")
    def _():
        reply = server.ok("POST", "/documents/archive?name=Carried", raw=state["archive"], ctype=OCTET, status=201)
        check(set(reply) == {"id", "name"} and reply["id"] != doc_id, reply)
        rows = {d["id"] for d in server.ok("GET", "/documents")["documents"]}
        check(rows == {doc_id, reply["id"]}, rows)
        server.ok("POST", f"/documents/{doc_id}/close")          # the server holds one open Document at a time
        server.ok("POST", f"/documents/{reply['id']}/open")
        got = parts_of(server, reply["id"], tab)
        check(sorted(round(v, 3) for v in got.values()) == sorted(round(v, 3) for v in state["parts"].values()), got)
        server.ok("POST", f"/documents/{reply['id']}/close")
        server.ok("POST", f"/documents/{doc_id}/open")
        state["documents"] = rows | {reply["id"]}

    @step("a traversal dir, a zip-slip archive and an over-size body are refused and change nothing")
    def _():
        for bad in ("../..", "/etc", "..", "lib1/../x", "%2e%2e%2f%2e%2e", "nope"):
            got, body = server.request("GET", f"/files/lib?dir={bad}")
            check(got == 404 and "Traceback" not in json.dumps(body), f"dir={bad!r} -> {got}")
        folders = sorted(os.listdir(root))
        slip = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(state["archive"])) as z, zipfile.ZipFile(slip, "w") as w:
            for n in z.namelist():
                w.writestr(n, z.read(n))
            w.writestr("../evil.fshape", b"x")
        got, body = server.request("POST", "/documents/archive?name=Slip", raw=slip.getvalue(), ctype=OCTET)
        check(got == 422 and ".." in body["error"], f"zip-slip -> {got} {body!r}")
        got, body = server.request("POST", "/documents/archive?name=Big", raw=b"x", ctype=OCTET, length=300 * 1024 * 1024)
        check(got == 413, f"over-size archive -> {got} {body!r}")
        got, body = server.request("POST", f"/documents/{doc_id}/tabs/{tab}/import?name=big.step", raw=b"x", ctype=OCTET,
                                   length=257 * 1024 * 1024)
        check(got == 413 and "256 MiB" in body["error"], f"over-size upload -> {got} {body!r}")
        check(sorted(os.listdir(root)) == folders and not os.path.exists(os.path.join(TMP, "evil.fshape")), "a folder changed")
        check({d["id"] for d in server.ok("GET", "/documents")["documents"]} == state["documents"], "a Document was added")
        server.ok("GET", "/health")


if __name__ == "__main__":
    sys.exit(main())
