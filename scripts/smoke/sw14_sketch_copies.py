"""Sketch mirror and patterns over `python -m freeshape serve`, against the desktop's functions (slice S14, gate I14.4): no Qt, no network beyond loopback.

Part of the cumulative smoke gate (see s00_baseline.py for the convention; style as sw7_sketch_session.py). One server
over a Documents root and data directory of its own, holding a copy of the example bracket Document; nothing touches a
real user folder. One line per step, ending `ok`; a failed step prints why and the script exits 1 with no `SW14 OK`. The
server is stopped on success and on failure.

The slice claim: a sketch made with sketch.mirror, sketch.linear_pattern and sketch.circular_pattern over the live
socket is the sketch the desktop makes, at the level of a saved Document.

Steps:
  over the socket: a new sketch on the Top plane with a centre rectangle 80 x 60 about the origin, a vertical construction
    line through the origin, a circle of radius 3 at (20, 0) and a circle of radius 2 at (30, 20); a circular pattern of
    the first circle (6 over 360), a mirror of the second about the line, a linear pattern of the mirrored pair along the
    right side of the rectangle (2 at 40, downwards), each previewed first (a preview changes nothing); committed
  no relation is stored twice in the served sketch (F25)
  the same sketch made with freeshape.sketch.Sketch and sketch_ops, called as Sketcher._ops_click calls them: the same
    ids, entities and constraints, positions within 1e-9
  over HTTP: extrude the plate with its ten holes 5 mm as a new part; the volume is
    (80 x 60 - 6 pi 3^2 - 4 pi 2^2) x 5 within 1e-6 relative
  save, close, open with doc_folder and the desktop's document class: the saved sketch is the desktop-made one, the part
    rebuilds to the same volume

    both fs_py scripts/smoke/sw14_sketch_copies.py
"""
import asyncio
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
import traceback

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="sw14_copies_")
os.environ["FREESHAPE_DATA_DIR"] = os.path.join(TMP, "appdata")     # nothing may touch a real user folder
os.environ["XDG_DATA_HOME"] = os.path.join(TMP, "xdg")
os.environ["HOME"] = os.path.join(TMP, "home")
os.environ["FREESHAPE_PLUGIN_DIR"] = os.path.join(TMP, "plugins")
for _d in ("appdata", "xdg", "home", "plugins"):
    os.makedirs(os.path.join(TMP, _d), exist_ok=True)

import aiohttp  # noqa: E402
import numpy as np  # noqa: E402

from freeshape import doc_folder as DF  # noqa: E402
from freeshape import doc_lock  # noqa: E402
from freeshape import doc_registry as R  # noqa: E402
from freeshape import kernel as K  # noqa: E402
from freeshape.engine import wire  # noqa: E402
from freeshape import sketch_ops as OPS  # noqa: E402
from freeshape.sketch import Sketch  # noqa: E402

READY_TIMEOUT = 120
STOP_TIMEOUT = 60
HTTP_TIMEOUT = 120
DEADLINE = 120.0
BRACKET = os.path.join(ROOT, "examples", "documents", "bracket")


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






CLIENT = "client-sw14-smoke"
TOP = {"kind": "std", "name": "Top"}
W, D, DEPTH = 80.0, 60.0, 5.0
R1, R2 = 3.0, 2.0
C1, C2 = (20.0, 0.0), (30.0, 20.0)
TAP = (W / 2, -20.0)          # a tap on the right side, below the mirrored pair: the copies go down
SPACING = 40.0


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
        print(f"SW14 OK: {len(STEPS)} steps")
    return code


def volume_of(part):
    return K.volume(K.shape_from_brep(part.brep))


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


def run_async(coro):
    return asyncio.run(asyncio.wait_for(coro, 180))


def same(a, b, path="sketch"):
    """The same dicts: the same keys and values, numbers within 1e-9."""
    if isinstance(a, dict):
        check(isinstance(b, dict) and sorted(a) == sorted(b), f"{path}: keys {sorted(a)} vs {sorted(b) if isinstance(b, dict) else b!r}")
        for k in a:
            same(a[k], b[k], f"{path}.{k}")
    elif isinstance(a, (list, tuple)):
        check(isinstance(b, (list, tuple)) and len(a) == len(b), f"{path}: {a} vs {b}")
        for i, (x, y) in enumerate(zip(a, b)):
            same(x, y, f"{path}[{i}]")
    elif isinstance(a, (bool, str)) or a is None:
        check(a == b, f"{path}: {a} vs {b}")
    else:
        check(abs(float(a) - float(b)) <= 1e-9, f"{path}: {a} vs {b}")


def desktop_sketch():
    """The sketch as the desktop makes it: Sketch and sketch_ops called as Sketcher's tools call them (a pick that lands
    on a point is (uv, lambda: point id), the way its snap gives it; every operation is followed by a solve, as its
    changed() does). Returns (the sketch, the ids each operation made)."""
    sk = Sketch()
    made = {}
    ctr = (np.array([0.0, 0.0]), lambda: "origin")
    made["rect"] = OPS.center_rect(sk, ctr, np.array([W / 2, D / 2]), False)
    sk.solve()
    a, b = sk.add_point(0.0, -45.0), sk.add_point(0.0, 45.0)
    made["axis"] = line = sk.add_line(a, b, True)
    sk.add_constraint("vertical", line)
    sk.add_constraint("point_on", "origin", line)
    sk.solve()
    made["c1"] = OPS.circle(sk, np.array(C1), R1, False)
    sk.solve()
    made["c2"] = OPS.circle(sk, np.array(C2), R2, False)
    sk.solve()
    made["ring"] = OPS.circular_pattern(sk, [made["c1"]], list(sk.P("origin")), 6, 360.0)
    sk.solve()
    made["image"] = OPS.mirror(sk, [made["c2"]], line)
    sk.solve()
    side = made["rect"][1]                               # the right side, b -> c
    pair = [made["c2"], *made["image"]]
    d = OPS.pattern_direction(sk, pair, side, np.array(TAP))
    made["down"] = OPS.linear_pattern(sk, pair, d, 2, SPACING, along=side)   # the line clicked: kept parallel to it
    sk.solve()
    return sk, made


def run():
    root, data, registry = new_area("one")
    path = os.path.join(root, "Bracket")
    shutil.copytree(BRACKET, path)
    with open(os.path.join(path, "document.json")) as fh:
        doc_id = json.load(fh)["id"]
    registry.register_created(doc_id, path)
    folder = os.path.realpath(path)
    server = Server(root, data)
    check(server.ok("POST", f"/documents/{doc_id}/open")["read_only"] is False, "open for editing")
    tab = f"/documents/{doc_id}/tabs/T1"
    state = {}

    def outputs():
        status, body = server.request("GET", f"{tab}/outputs")
        check(status == 200, f"GET outputs -> {status}")
        return wire.from_wire(body)

    def revision():
        return server.ok("GET", f"/documents/{doc_id}/tabs")["tabs"][0]["revision"]

    def create(ftype, picks, values):
        before = revision()
        got = server.request("POST", f"{tab}/features/dialog", {"type": ftype, "picks": picks}, client=CLIENT)
        check(got[0] == 201, f"open {ftype} dialog -> {got}")
        dialog = got[1]
        for key, items in dialog["fields"].items():
            check(all(i["ok"] for i in items), (key, items))
        status, upd = server.request("POST", f"{tab}/dialog/{dialog['dialog']}/update", {"values": values}, client=CLIENT)
        check(status == 200 and not upd["errors"], (status, upd))
        status, done = server.request("POST", f"{tab}/dialog/{dialog['dialog']}/accept", {}, client=CLIENT)
        check(status == 200 and done["revision"] == before + 1, (status, done, before))

    @step("over the socket: the plate, the line, two circles, a circular pattern, a mirror and a linear pattern, each previewed first, committed")
    def _():
        async def go():
            async with Socket(server.port) as ws:
                opened = await ws.call({"type": "sketch.open", "document": doc_id, "tab": "T1", "plane": TOP}, "sketch.opened")
                check(opened["feature"] is None and opened["status"]["ok"], opened["status"])
                rect = (await ws.call({"type": "sketch.add", "shape": "center_rect",
                                       "picks": [{"at": [0, 0], "point": "origin"}, [W / 2, D / 2]]}, "sketch.changed"))["made"]
                axis = (await ws.call({"type": "sketch.add", "shape": "line", "construction": True, "picks": [[0, -45], [0, 45]],
                                       "constraints": [{"type": "vertical", "refs": ["$e0"]},
                                                       {"type": "point_on", "refs": ["origin", "$e0"]}]}, "sketch.changed"))["made"]
                c1 = (await ws.call({"type": "sketch.add", "shape": "circle", "picks": [list(C1)], "radius": R1}, "sketch.changed"))["made"]
                c2 = (await ws.call({"type": "sketch.add", "shape": "circle", "picks": [list(C2)], "radius": R2}, "sketch.changed"))["made"]
                (line,), (id1,), (id2,) = axis["entities"], c1["entities"], c2["entities"]
                state["ids"] = {"rect": rect["entities"], "axis": line, "c1": id1, "c2": id2}

                async def preview_then_make(kind, body, key):
                    """The preview names what the real call then makes and changes nothing; returns the real answer."""
                    before = (await ws.call({"type": "sketch.state"}, "sketch.state"))
                    got = await ws.call({"type": kind, **body, "preview": True}, "sketch.previewed")
                    after = (await ws.call({"type": "sketch.state"}, "sketch.state"))
                    check(before["sketch"] == after["sketch"] and before["can_undo"] == after["can_undo"], f"{kind} preview changed the sketch")
                    check(got["outlines"], f"{kind} preview drew nothing")
                    real = await ws.call({"type": kind, **body}, "sketch.changed")
                    check(real["made"]["entities"] == got["made"]["entities"], (kind, real["made"], got["made"]))
                    state["ids"][key] = real["made"]["entities"]
                    return real["made"]

                await preview_then_make("sketch.circular_pattern", {"ids": [id1], "centre": {"at": [0, 0], "point": "origin"},
                                                                    "count": 6, "angle": 360}, "ring")
                image = await preview_then_make("sketch.mirror", {"ids": [id2], "line": line}, "image")
                made = await preview_then_make("sketch.linear_pattern", {"ids": [id2, *image["entities"]], "line": rect["entities"][1],
                                                                         "at": list(TAP), "count": 2, "spacing": SPACING}, "down")
                check(made["direction"][0] == 0 or abs(made["direction"][0]) < 1e-9, made)
                check(made["direction"][1] < 0, f"the pattern runs {made['direction']}, not down")
                st = await ws.call({"type": "sketch.state"}, "sketch.state")
                state["served"] = st["sketch"]
                committed = await ws.call({"type": "sketch.commit"}, "sketch.committed")
                check(committed["rebuilt"], committed)
                state["feature"] = committed["feature"]
        run_async(go())
        check(len(state["ids"]["ring"]) == 5 and len(state["ids"]["image"]) == 1 and len(state["ids"]["down"]) == 2, state["ids"])

    @step("no relation is stored twice in the served sketch")
    def _():
        seen = {}
        for c in state["served"]["constraints"]:
            key = (c["type"], tuple(sorted(c["refs"])))
            if key in seen:
                raise Fail(f"{key} is stored twice: {seen[key]} and {c}")
            seen[key] = c
        check(sum(c["type"] == "symmetric" for c in state["served"]["constraints"]) >= 1, "the mirror stored no symmetric constraint")

    @step("the same sketch made with Sketch and sketch_ops: the same ids, entities and constraints within 1e-9")
    def _():
        sk, made = desktop_sketch()
        ids = state["ids"]
        check(made["rect"] == ids["rect"] and made["axis"] == ids["axis"] and made["c1"] == ids["c1"] and made["c2"] == ids["c2"], (made, ids))
        check(made["ring"] == ids["ring"] and made["image"] == ids["image"] and made["down"] == ids["down"], (made, ids))
        same(sk.to_dict(), state["served"])
        state["desktop"] = sk.to_dict()

    @step("over HTTP: extrude the plate with its ten holes 5 mm as a new part; the volume is (80 x 60 - 6 pi 3^2 - 4 pi 2^2) x 5")
    def _():
        before = {p.id for p in outputs().parts}
        sk = next(s for s in outputs().sketches if s.id == state["feature"])
        areas = sorted(r["area"] for r in sk.regions)
        check(len(areas) == 11, f"{len(areas)} regions, wanted the plate and ten holes: {areas}")
        plate = max(range(len(sk.regions)), key=lambda i: sk.regions[i]["area"]) + 1
        create("extrude", [{"part": state["feature"], "kind": "region", "index": plate, "want": ["region"]}],
               {"depth": DEPTH, "op": "new"})
        out = outputs()
        check(out.features[-1].type == "extrude" and out.features[-1].error is None, out.features[-1])
        (new,) = [p for p in out.parts if p.id not in before]
        want = (W * D - 6 * math.pi * R1 ** 2 - 4 * math.pi * R2 ** 2) * DEPTH
        v = volume_of(new)
        check(abs(v - want) <= 1e-6 * want, (v, want))
        state.update(part=new.id, volume=v)

    @step("save, close, open the folder with doc_folder and the desktop's document class: the saved sketch is the desktop-made one, the part has the same volume")
    def _():
        check(server.ok("POST", f"/documents/{doc_id}/save")["saved"], "nothing saved")
        check(server.ok("POST", f"/documents/{doc_id}/close") == {"closed": True}, "close")
        check(doc_lock.holder(folder) is None, "the lock is still there after close")
        fd = DF.FolderDocument.open(folder)
        try:
            doc = fd.tabs[0].doc
            check([f["type"] for f in doc.features][-2:] == ["sketch", "extrude"], [f["type"] for f in doc.features])
            check(not doc.errors, doc.errors)
            saved = next(f for f in doc.features if f["id"] == state["feature"])
            same(state["desktop"], saved["params"]["sketch"])
            same(TOP, saved["params"]["plane"])
            part = doc.state.parts[state["part"]]
            check(abs(K.volume(part.shape) - state["volume"]) <= 1e-6 * state["volume"], (K.volume(part.shape), state["volume"]))
        finally:
            fd.close()


if __name__ == "__main__":
    sys.exit(main())
