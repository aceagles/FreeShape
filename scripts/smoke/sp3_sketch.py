"""SP3 smoke (gate I3.14): every new sketch tool works through the sketch session over `python -m freeshape serve`.

One server over a Documents root and data directory of its own; nothing touches a real user folder. A Document is made
and a sketch opened on Top as the browser does it (sketch.open over the socket). Then, as one step each, with the closed
regions counted by the kernel after every step:

  polygon    a hexagon: 6 lines, 1 region
  slot       2 lines and 2 arcs round 1 more region (the centre line is construction)
  ellipse    1 ellipse entity, 1 more region
  spline     a closed five point spline, 1 more region; an open one adds none
  offset     the hexagon offset 2 mm outward: 6 more lines held by one offset dimension, 1 more region (the ring)
  extend     a line is lengthened to the line beyond it
  text       "FS" gives one text entity with outline loops
  DXF insert web/e2e/fixtures/square.dxf through POST .../sketch/import: 4 lines, 1 more region, one undo step

The sketch is then committed; the committed sketch holds the same regions. Prints "PARITY SP3 OK"
and exits 0, or the failing step and exit 1.

    both fs_py scripts/smoke/sp3_sketch.py
"""
import asyncio
import http.client
import json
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

TMP = tempfile.mkdtemp(prefix="sp3_sketch_")
os.environ["FREESHAPE_DATA_DIR"] = os.path.join(TMP, "appdata")     # nothing may touch a real user folder
os.environ["XDG_DATA_HOME"] = os.path.join(TMP, "xdg")
os.environ["HOME"] = os.path.join(TMP, "home")
os.environ["FREESHAPE_PLUGIN_DIR"] = os.path.join(TMP, "plugins")
for _d in ("appdata", "xdg", "home", "plugins"):
    os.makedirs(os.path.join(TMP, _d), exist_ok=True)

import aiohttp  # noqa: E402

from freeshape import doc_registry as R  # noqa: E402
from freeshape import kernel as K  # noqa: E402
from freeshape.engine import wire  # noqa: E402
from freeshape.sketch import Sketch  # noqa: E402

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



CLIENT = "client-sp3-smoke"
TOP = {"kind": "std", "name": "Top"}
FIXTURE = os.path.join(ROOT, "web", "e2e", "fixtures", "square.dxf")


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
        print(f"PARITY SP3 OK: {len(STEPS)} steps")
    return code


def regions_of(sketch):
    """The closed regions the kernel finds in a sketch dict (as the Part Studio view would draw them)."""
    return len(K.sketch_regions(K.std_plane("Top"), Sketch.from_dict(sketch).curves()))


def kinds(sketch, ids):
    return sorted(sketch["entities"][i]["type"] for i in ids)


def count(sketch, kind):
    return sum(1 for e in sketch["entities"].values() if e["type"] == kind)



def post_import(server, doc_id, name, data, query=""):
    """POST the file bytes to the import route as the client does; returns the parsed JSON of the answer."""
    c = http.client.HTTPConnection("127.0.0.1", server.port, timeout=HTTP_TIMEOUT)
    try:
        c.putrequest("POST", f"/documents/{doc_id}/tabs/T1/sketch/import?name={name}{query}", skip_host=True,
                     skip_accept_encoding=True)
        c.putheader("Host", f"127.0.0.1:{server.port}")
        c.putheader("X-Client-Id", CLIENT)
        c.putheader("Content-Type", "application/octet-stream")
        c.putheader("Content-Length", str(len(data)))
        c.endheaders(data)
        r = c.getresponse()
        return r.status, json.loads(r.read())
    finally:
        c.close()


def run():
    root, data, _registry = new_area("one")
    server = Server(root, data)
    made = server.ok("POST", "/documents", {"name": "Sketch tools"}, status=201)
    doc_id = made["id"]
    check(server.ok("POST", f"/documents/{doc_id}/open")["read_only"] is False, "open for editing")
    state = {"regions": 0, "ws": None}
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    ws = Socket(server.port)
    loop.run_until_complete(ws.__aenter__())

    def call(message, want="sketch.changed"):
        return loop.run_until_complete(asyncio.wait_for(ws.call(message, want), 120))

    def add(shape, picks, **extra):
        got = call({"type": "sketch.add", "shape": shape, "picks": picks, **extra})
        return got["sketch"], got["made"]

    def more_regions(sketch, want):
        n = regions_of(sketch)
        check(n - state["regions"] == want, f"regions went {state['regions']} -> {n}, wanted +{want}")
        state["regions"] = n

    @step("sketch.open on Top")
    def _():
        opened = call({"type": "sketch.open", "document": doc_id, "tab": "T1", "plane": TOP}, "sketch.opened")
        check(opened["feature"] is None and opened["status"]["ok"], opened["status"])

    @step("polygon: a six sided hexagon is 6 lines and 1 region")
    def _():
        sk, made_ = add("polygon", [[0, 0], [10, 0]], sides=6, mode="inscribed")
        check(kinds(sk, made_["entities"]).count("line") == 6 and count(sk, "line") == 6, kinds(sk, made_["entities"]))
        more_regions(sk, 1)
        state["hex_line"] = [i for i in made_["entities"] if sk["entities"][i]["type"] == "line"][0]

    @step("slot: 2 lines and 2 arcs round 1 region, the centre line construction")
    def _():
        sk, made_ = add("slot", [[40, 0], [60, 0]], width=6)
        solid = [i for i in made_["entities"] if not sk["entities"][i].get("construction")]
        check(kinds(sk, solid) == ["arc", "arc", "line", "line"], kinds(sk, solid))
        more_regions(sk, 1)

    @step("ellipse: one entity, 1 region")
    def _():
        sk, made_ = add("ellipse", [[0, 40], [12, 40]], minor=4)
        check(kinds(sk, made_["entities"]) == ["ellipse"], kinds(sk, made_["entities"]))
        more_regions(sk, 1)

    @step("spline: a closed five point spline is 1 region, an open one none")
    def _():
        pts = [[40, 30], [50, 24], [58, 32], [52, 40], [42, 38]]
        sk, made_ = add("spline", pts, closed=True)
        check(kinds(sk, made_["entities"]) == ["spline"], kinds(sk, made_["entities"]))
        more_regions(sk, 1)
        sk, made_ = add("spline", [[80, 0], [86, 5], [92, 0], [98, 5], [104, 0]])
        check(count(sk, "spline") == 2, count(sk, "spline"))
        more_regions(sk, 0)

    @step("offset: the hexagon 2 mm outward is 6 more lines, one offset dimension and 1 more region")
    def _():
        before = count(call({"type": "sketch.state"}, "sketch.state")["sketch"], "line")
        got = call({"type": "sketch.offset", "entity": state["hex_line"], "distance": 2})
        sk = got["sketch"]
        check(len(got["made"]["entities"]) == 6 and count(sk, "line") == before + 6, (got["made"], before, count(sk, "line")))
        dims = [c for c in sk["constraints"] if c["type"] == "offset"]
        check(len(dims) == 1 and dims[0]["id"] == got["made"]["constraint"] and abs(dims[0]["value"] - 2.0) < 1e-9, dims)
        more_regions(sk, 1)

    @step("extend: a line is lengthened to the line beyond it")
    def _():
        sk0 = call({"type": "sketch.add", "shape": "line", "picks": [[0, -40], [10, -40]]})
        line = sk0["made"]["entities"][0]
        call({"type": "sketch.add", "shape": "line", "picks": [[30, -50], [30, -30]]})
        got = call({"type": "sketch.extend", "line": line, "end": "p2"})
        sk = got["sketch"]
        xs = [sk["points"][sk["entities"][line][k]][0] for k in ("p1", "p2")]
        check(abs(max(xs) - 30.0) < 1e-6, xs)
        state["regions"] = regions_of(sk)

    @step("text: FS is one text entity with outline loops")
    def _():
        got = call({"type": "sketch.text", "at": [0, -80], "text": "FS", "size": 10})
        sk = got["sketch"]
        eid = got["made"]["entity"]
        check(sk["entities"][eid]["type"] == "text" and sk["entities"][eid]["text"] == "FS", sk["entities"][eid])
        check(len(got["outlines"][eid]) >= 2, got.get("outlines"))
        state["regions"] = regions_of(sk)             # the letters' own closed outlines count as regions

    @step("DXF insert: the fixture square is 4 lines, 1 region and one undo step")
    def _():
        with open(FIXTURE, "rb") as f:
            payload = f.read()
        lines_before = count(call({"type": "sketch.state"}, "sketch.state")["sketch"], "line")
        status, got = post_import(server, doc_id, "square.dxf", payload, "&x=-60&y=-60")
        check(status == 200 and got["type"] == "sketch.changed", (status, got))
        sk = got["sketch"]
        check(count(sk, "line") == lines_before + 4 and len(got["made"]["entities"]) == 4, got["made"])
        more_regions(sk, 1)
        check(got["can_undo"] is True, "no undo step")

    @step("commit: the committed sketch keeps its regions")
    def _():
        committed = call({"type": "sketch.commit"}, "sketch.committed")
        check(committed["feature"] == "F1" and committed["rebuilt"], committed)
        status, body = server.request("GET", f"/documents/{doc_id}/tabs/T1/outputs")
        check(status == 200, f"GET outputs -> {status}")
        out = wire.from_wire(body)
        (sk,) = out.sketches
        check(len(sk.regions) == state["regions"], (len(sk.regions), state["regions"]))

    loop.run_until_complete(ws.__aexit__(None, None, None))
    loop.close()


if __name__ == "__main__":
    sys.exit(main())
