"""A photo placed, calibrated and sketched over, and opened in the desktop (slice S12, gate I12.7): no Qt, no network beyond loopback.

Part of the cumulative smoke gate (see s00_baseline.py for the convention; style as sw9_assembly_types.py). One server over a
Documents root and data directory of its own, holding a copy of the example bracket Document; nothing touches a real user
folder. One line per step, ending `ok`; a failed step prints why and the script exits 1 with no `SW12 OK`. The server is
stopped on success and on failure.

The slice claim: the browser's routes (upload, the standard canvas dialog, calibrate, accept, a sketch over it) save a Document
the desktop's own Document class opens with the same canvas, and the canvas changes no part.

Steps:
  upload a 64 x 32 PNG built here (1 pixel = 1 mm) and open the canvas dialog on the bracket's top face
  calibrate two points 40 mm apart to 50: 80 x 40 mm; the same numbers freeshape/canvas_calibrate.py gives for those params
  Opacity 30, accept; the canvas lies on the top face; no part has changed
  a sketch on the same plane with a line between the canvas's calibrated ends: its dimension reads 50, the typed distance
  save, close: the Document holds the image as one blob
  open the folder with the desktop's FolderDocument: one canvas, 80 x 40 on the top face, opacity 30, volumes unchanged
  change the extrude depth: the canvas on the end face follows the face, the one on the top face stays on it
  an image with an EXIF orientation: what the server sizes it from (reported, not asserted: a known open question)

    both fs_py scripts/smoke/sw12_canvas.py
"""
import asyncio
import hashlib
import http.client
import json
import math
import os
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
import zlib

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="sw12_canvas_")
os.environ["FREESHAPE_DATA_DIR"] = os.path.join(TMP, "appdata")     # nothing may touch a real user folder
os.environ["XDG_DATA_HOME"] = os.path.join(TMP, "xdg")
os.environ["HOME"] = os.path.join(TMP, "home")
os.environ["FREESHAPE_PLUGIN_DIR"] = os.path.join(TMP, "plugins")
for _d in ("appdata", "xdg", "home", "plugins"):
    os.makedirs(os.path.join(TMP, _d), exist_ok=True)

import aiohttp  # noqa: E402

from freeshape import blobstore  # noqa: E402
from freeshape import canvas_calibrate as CC  # noqa: E402
from freeshape import doc_folder as DF  # noqa: E402
from freeshape import doc_lock  # noqa: E402
from freeshape import doc_registry as R  # noqa: E402
from freeshape import features as F  # noqa: E402
from freeshape import image_info as II  # noqa: E402
from freeshape import kernel as K  # noqa: E402
from freeshape.engine import wire  # noqa: E402

READY_TIMEOUT = 120
STOP_TIMEOUT = 60
HTTP_TIMEOUT = 120
DEADLINE = 120.0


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

    def request(self, method, path, body=None, client=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=HTTP_TIMEOUT)
        try:
            data = json.dumps(body if body is not None else {}).encode() if method in ("POST", "DELETE") else None
            c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            c.putheader("Host", f"127.0.0.1:{self.port}")
            if client is not None:
                c.putheader("X-Client-Id", client)
            if data is not None:
                c.putheader("Content-Type", "application/json")
                c.putheader("Content-Length", str(len(data)))
            c.endheaders(data)
            r = c.getresponse()
            payload = r.read()
            if r.getheader("Content-Type", "").startswith("application/json"):
                payload = json.loads(payload)
            return r.status, payload
        finally:
            c.close()

    def ok(self, method, path, body=None, status=200):
        got, payload = self.request(method, path, body)
        check(got == status, f"{method} {path} -> {got} {payload!r}")
        return payload

    def row(self, doc_id):
        (row,) = [r for r in self.ok("GET", "/documents")["documents"] if r["id"] == doc_id]
        return row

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
CLIENT = "client-sw12-smoke"
MM = 25.4 / 96


def add_bracket(root, registry):
    """A copy of the example bracket Document in `root`, registered the way the desktop does; its id and folder."""
    path = os.path.join(root, "Bracket")
    shutil.copytree(BRACKET, path)
    with open(os.path.join(path, "document.json")) as fh:
        doc_id = json.load(fh)["id"]
    registry.register_created(doc_id, path)
    return doc_id, path


def chunk(kind, body):
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)


def photo():
    """The 64 x 32 PNG of web/fixtures/make_canvas_fixture.py (red, a blue square bottom left) with a resolution of 25.4 dpi:
    one pixel is one millimetre."""
    w, h = 64, 32
    rows = b"".join(b"\x00" + b"".join(bytes((0, 0, 255)) if (x < 6 and y >= h - 6) else bytes((255, 0, 0)) for x in range(w))
                    for y in range(h))
    ppm = int(round(25.4 / 0.0254))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"pHYs", struct.pack(">IIB", ppm, ppm, 1)) + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b""))


def exif_jpeg(w, h, orientation):
    """The marker segments of a w x h baseline JPEG with an Exif APP1 that carries `orientation` (all image_info reads)."""
    tiff = b"MM\x00*" + struct.pack(">I", 8) + struct.pack(">H", 1) + struct.pack(">HHIHH", 0x0112, 3, 1, orientation, 0) + struct.pack(">I", 0)
    app1 = b"Exif\x00\x00" + tiff
    sof = struct.pack(">BHHB", 8, h, w, 1) + b"\x01\x11\x00"
    return (b"\xff\xd8" + b"\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1
            + b"\xff\xc0" + struct.pack(">H", len(sof) + 2) + sof + b"\xff\xd9")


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
        print(f"SW12 OK: {len(STEPS)} steps")
    return code


class Socket:
    """One WebSocket of the client id, speaking the sketch.* messages; each call returns the answer or fails on an error."""

    def __init__(self, port):
        self.port = port
        self.session = None
        self.ws = None

    async def __aenter__(self):
        self.session = aiohttp.ClientSession()
        self.ws = await self.session.ws_connect(f"http://127.0.0.1:{self.port}/ws?client={CLIENT}")
        return self

    async def __aexit__(self, *exc):
        await self.ws.close()
        await self.session.close()

    async def call(self, message, want):
        await self.ws.send_str(json.dumps(message))
        while True:
            msg = await asyncio.wait_for(self.ws.receive(), 60)
            check(msg.type == aiohttp.WSMsgType.TEXT, f"the socket gave {msg.type!r} while waiting for {want!r}")
            data = json.loads(msg.data)
            if data.get("type") == "error":
                raise Fail(f"{message['type']} refused: {data.get('message')}")
            if data.get("type") == want:
                return data


def dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def sub(a, b):
    return [x - y for x, y in zip(a, b)]


def near(a, b, tol=1e-6):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


def planar_face(part, pick):
    """(index, face_info) of the bracket's planar face that `pick` (face_info -> sort key) ranks highest; indexes from 1."""
    shape = K.shape_from_brep(part.brep) if hasattr(part, "brep") else part.shape
    best = max((i for i, f in enumerate(K.faces(shape), 1) if K.face_info(f).get("n") is not None),
               key=lambda i: pick(K.face_info(K.faces(shape)[i - 1])))
    return best, K.face_info(K.faces(shape)[best - 1])


def top_face(i):
    return (i["n"][2] > 0.99, i["c"][2])


def end_face(i):            # the extrude's end cap facing +Y
    return (i["n"][1] > 0.99, i["c"][1])


def run():
    root, data, registry = new_area("one")
    doc_id, folder = add_bracket(root, registry)
    server = Server(root, data)
    check(server.ok("POST", f"/documents/{doc_id}/open")["read_only"] is False, "open for editing")
    tab = f"/documents/{doc_id}/tabs/T1"
    image = photo()
    key = hashlib.sha256(image).hexdigest()
    state = {}

    def call(method, path, body=None, status=200, ctype=None):
        c = http.client.HTTPConnection("127.0.0.1", server.port, timeout=HTTP_TIMEOUT)
        try:
            raw = body if isinstance(body, bytes) else json.dumps(body if body is not None else {}).encode()
            c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            c.putheader("Host", f"127.0.0.1:{server.port}")
            c.putheader("X-Client-Id", CLIENT)
            if method == "POST":
                c.putheader("Content-Type", "application/octet-stream" if isinstance(body, bytes) else "application/json")
                c.putheader("Content-Length", str(len(raw)))
            c.endheaders(raw if method == "POST" else None)
            r = c.getresponse()
            payload = r.read()
            if r.getheader("Content-Type", "").startswith("application/json"):
                payload = json.loads(payload)
        finally:
            c.close()
        check(r.status == status, f"{method} {path} -> {r.status} {payload!r}")
        return payload

    def outputs():
        status, body = server.request("GET", f"{tab}/outputs")
        check(status == 200, f"GET outputs -> {status}")
        return wire.from_wire(body)

    def volumes(out):
        return {p.id: round(K.volume(K.shape_from_brep(p.brep)), 6) for p in out.parts}

    def value(view, k):
        return view["values"][k]["value"]

    state["volumes"] = volumes(outputs())
    check(len(state["volumes"]) == 1 and outputs().canvases == [], state)

    @step("upload the PNG and open the canvas dialog on the bracket's top face")
    def _():
        up = call("POST", f"{tab}/images?name=photo.png", image)
        check(up["blob"] == key and up["format"] == "png" and up["pixels"] == [64, 32], up)
        check(abs(up["width"] - 64) < 1e-6 and abs(up["height"] - 32) < 1e-6, up)
        check(outputs().canvases == [], "an upload is not an edit")
        out = outputs()
        index, info = planar_face(out.parts[0], top_face)
        want = ["plane", "face"]
        dialog = call("POST", f"{tab}/features/dialog", {"type": "canvas", "params": {"blob": up["blob"], "filename": up["filename"]}}, status=201)
        pick = {"part": out.parts[0].id, "kind": "face", "index": index, "want": next(f for f in dialog["description"]["fields"] if f["key"] == "plane_sel")["want"]}
        item = call("POST", f"{tab}/refs", {"picks": [pick]})["items"][0]
        check(item["ok"] and item["kind"] == "plane", item)
        got = call("POST", f"{tab}/dialog/{dialog['dialog']}/update", {"values": {"plane_sel": [{"kind": item["kind"], "ref": item["ref"]}]}})
        check(not got["errors"], got["errors"])
        state.update(dialog=dialog["dialog"], plane=item["ref"], top=info, before=got, face=index)

    @step("calibrate two points 40 mm apart to 50: 80 x 40 mm, the numbers freeshape/canvas_calibrate.py gives")
    def _():
        d, before = state["dialog"], state["before"]
        check(abs(value(before, "width") - 64) < 1e-6 and abs(value(before, "height") - 32) < 1e-6, before["values"])
        params = {k: value(before, k) for k in ("width", "height", "x", "y", "rotation", "flip_h", "flip_v")}
        want = CC.calibrate(params, [-20, 0], [20, 0], 50)          # the Qt-free module the desktop's calibrate also calls
        got = call("POST", f"{tab}/dialog/{d}/calibrate", {"p0": [-20, 0], "p1": [20, 0], "distance": 50})
        check(not got["errors"] and got["preview"] is not None, got)
        for k in ("width", "height", "x", "y", "rotation"):
            check(abs(value(got, k) - want[k]) < 1e-9, (k, value(got, k), want[k]))
        check(abs(want["width"] - 80) < 1e-9 and abs(want["height"] - 40) < 1e-9, want)
        state["want"] = want

    @step("Opacity 30, accept: one canvas on the top face, 80 x 40; no part changed")
    def _():
        d = state["dialog"]
        got = call("POST", f"{tab}/dialog/{d}/update", {"values": {"opacity": 30}})
        check(not got["errors"] and value(got, "opacity") == 30, got)
        call("POST", f"{tab}/dialog/{d}/accept", {})
        out = outputs()
        (c,) = out.canvases
        check(c.blob == key and c.pixels == [64, 32] and c.opacity == 30, c)
        check(abs(c.width - 80) < 1e-9 and abs(c.height - 40) < 1e-9, (c.width, c.height))
        check(near(c.normal, [0, 0, 1]) and abs(c.origin[2] - state["top"]["c"][2]) < 1e-6, (c.normal, c.origin))
        check(near(c.origin, state["top"]["c"]), (c.origin, state["top"]["c"]))
        (feat,) = [f for f in out.features if f.type == "canvas"]
        check(feat.error is None, feat.error)
        check(volumes(out) == state["volumes"], (volumes(out), state["volumes"]))
        state.update(canvas=c, feature=feat.id)

    @step("a sketch on the same plane: a line between the calibrated ends; its dimension reads the typed 50")
    def _():
        c = state["canvas"]
        ends = [[a + s * 25 * b for a, b in zip(c.origin, c.xdir)] for s in (-1, 1)]

        async def go():
            async with Socket(server.port) as ws:
                opened = await ws.call({"type": "sketch.open", "document": doc_id, "tab": "T1", "plane": state["plane"]}, "sketch.opened")
                check(opened["status"]["ok"], opened["status"])
                f = opened["frame"]
                check(near(f["normal"], c.normal), (f["normal"], c.normal))
                uv = [[dot(sub(p, f["origin"]), f["xdir"]), dot(sub(p, f["origin"]), f["ydir"])] for p in ends]
                made = (await ws.call({"type": "sketch.add", "shape": "line", "picks": uv}, "sketch.changed"))["made"]
                (line,) = made["entities"]
                dim = (await ws.call({"type": "sketch.dimension", "picks": [line], "pos": [uv[0][0], uv[0][1] + 5]}, "sketch.changed"))["made"]
                check(dim["type"] == "distance" and abs(dim["value"] - 50) < 1e-6, dim)
                committed = await ws.call({"type": "sketch.commit"}, "sketch.committed")
                check(committed["rebuilt"], committed)
                state["sketch"] = committed["feature"]
        asyncio.run(asyncio.wait_for(go(), 180))
        out = outputs()
        check([f.type for f in out.features if f.id in (state["feature"], state["sketch"])] == ["canvas", "sketch"], [(f.id, f.type) for f in out.features])
        (sk,) = [x for x in out.sketches if x.id == state["sketch"]]
        check(near(sk.plane["normal"], state["canvas"].normal) and abs(dot(sub(sk.plane["origin"], state["canvas"].origin), state["canvas"].normal)) < 1e-6,
              ("the sketch is not on the canvas's plane", sk.plane))
        check(volumes(out) == state["volumes"], "the sketch changed a part")

    @step("EXIF: what the server sizes a JPEG with orientation 6 from (reported, not asserted)")
    def _():
        raw = exif_jpeg(40, 20, 6)
        up = call("POST", f"{tab}/images?name=turned.jpg", raw)
        check(up["format"] == "jpeg", up)
        # an upload is held in the tab worker until a dialog accepts it; nothing is saved
        print(f"  EXIF: a JPEG stored 40 x 20 with orientation 6 (a viewer shows it 20 x 40): the server answers pixels {up['pixels']},"
              f" {up['width']:.4f} x {up['height']:.4f} mm (raw pixels at 96 dpi: {40 * MM:.4f} x {20 * MM:.4f})", flush=True)
        check(up["pixels"] in ([40, 20], [20, 40]), up)

    @step("save, close: the Document holds the image as one blob")
    def _():
        check(server.ok("POST", f"/documents/{doc_id}/save")["saved"], "nothing saved")
        check(server.ok("POST", f"/documents/{doc_id}/close") == {"closed": True}, "close")
        check(doc_lock.holder(folder) is None, "the lock is still there after close")
        with open(os.path.join(folder, "document.json")) as fh:
            entry = next(e for e in json.load(fh)["tabs"] if e["id"] == "T1")
        tab_file = os.path.join(folder, entry["file"])
        with open(tab_file) as fh:
            feats = json.load(fh)["features"]
        (feat,) = [f for f in feats if f["type"] == "canvas"]
        p = feat["params"]
        check(p["blob"] == key and "data" not in p, p)
        check(abs(p["width"] - 80) < 1e-9 and abs(p["height"] - 40) < 1e-9 and p["opacity"] == 30, p)
        blobs = os.path.join(os.path.dirname(tab_file), "blobs")
        held = [n for n in os.listdir(blobs)] if os.path.isdir(blobs) else []
        check(held == [key], held)
        check(blobstore.store_for(tab_file).get(key) == image, "the blob is not the image")
        # the route and the module end at the same saved numbers
        want = state["want"]
        check(all(abs(p[k] - want[k]) < 1e-9 for k in ("width", "height", "x", "y", "rotation")), (p, want))

    @step("open with the desktop's FolderDocument: one canvas, 80 x 40 on the top face, opacity 30, volumes unchanged")
    def _():
        fd = DF.FolderDocument.open(folder)
        try:
            doc = fd.tabs[0].doc
            check(not doc.errors, doc.errors)
            (c,) = doc.state.canvases.values()
            check(abs(c["width"] - 80) < 1e-9 and abs(c["height"] - 40) < 1e-9 and c["opacity"] == 30, c)
            check(near(c["normal"], [0, 0, 1]) and near(c["origin"], state["top"]["c"]), (c["normal"], c["origin"]))
            check(near(c["xdir"], state["canvas"].xdir) and near(c["origin"], state["canvas"].origin), "the desktop's frame differs from the served one")
            vols = {pid: round(K.volume(p.shape), 6) for pid, p in doc.state.parts.items()}
            check(vols == state["volumes"], (vols, state["volumes"]))
        finally:
            fd.close()

    @step("change the extrude depth: a canvas on the end face follows the face, the one on the top face stays on its face")
    def _():
        fd = DF.FolderDocument.open(folder)
        try:
            doc = fd.tabs[0].doc
            ((pid, part),) = doc.state.parts.items()
            index, info = planar_face(part, end_face)
            ref = {"kind": "face", "face": F.make_ref(pid, K.faces(part.shape)[index - 1], "face", part.shape, doc.state.named(pid))}
            f = doc.make_feature("canvas")
            f["params"].update(blob=key, filename="photo.png", plane=ref)
            doc.add_feature(f)
            check(not doc.errors, doc.errors)
            end_before = list(doc.state.canvases[f["id"]]["origin"])
            check(near(end_before, info["c"]), (end_before, info["c"]))
            ext = json.loads(json.dumps(doc.feature("F2")))
            ext["params"]["depth"] = float(ext["params"]["depth"]) + 20.0       # symmetric: each end moves out 10 mm
            doc.replace_feature(ext)
            check(not doc.errors, doc.errors)
            end_after = list(doc.state.canvases[f["id"]]["origin"])
            check(abs(end_after[1] - end_before[1] - 10.0) < 1e-6 and near([end_after[0], end_after[2]], [end_before[0], end_before[2]]), (end_before, end_after))
            ((pid, part),) = doc.state.parts.items()
            top_index, top_info = planar_face(part, top_face)
            top = doc.state.canvases[state["feature"]]
            check(near(top["origin"], top_info["c"]) and near(top["normal"], [0, 0, 1]), (top["origin"], top_info["c"]))
            check(len(doc.state.canvases) == 2 and len(doc.state.parts) == 1, "a canvas changed the parts")
        finally:
            fd.close()


if __name__ == "__main__":
    sys.exit(main())
