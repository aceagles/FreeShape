"""Assembly authoring over `python -m freeshape serve` (slice S10, gate I10.7): no Qt in the server, no network beyond loopback.

Part of the cumulative smoke gate (see s00_baseline.py for the convention; style as sw9_assembly_types.py). One server over a
Documents root and data directory of its own, holding a copy of the example hinge Document; nothing touches a real user
folder. One line per step, ending `ok`; a failed step prints why and the script exits 1 with no `SW10 OK`. The server is
stopped on success and on failure.

The slice claim: a hinge is assembled through the routes alone, and what is saved is what the desktop's own functions save for
the same steps. The Assembly is built in a new tab of a copy of the example hinge Document (the example's own Assembly tab is
left alone); its parts are the hinge Part Studio's Base plate and Arm.

Steps:
  create an empty Assembly tab and a Part Studio tab for the Derived feature
  insert the Base plate (fixed) and the Arm (free, beside it); add an origin connector to the Arm
  the mate session: a Revolute between the two circular pin edges, accepted; the Arm's pin hole is on the plate's
  move_begin, move_to 30 degrees about the pin, move_end: the Arm stands where 30 degrees puts it, the plate stays, the
    mate's residual (distance of its two frames, misalignment of their axes) stays under 1e-6, and the mate's value reads 30
  a Derived of the Arm in the new Part Studio: one part with the Arm's volume
  save, stop the server, reopen the folder through the desktop's FolderDocument: the same instances, mates, connectors and DOF
  the same steps through the desktop's own functions (FolderDocument, AssemblyDoc.insert_parts, add_instance_origin_connector,
    MateSession, doc.solve, and the desktop window's Derived dialog) on a second copy: the saved Assembly and the Derived tab's
    feature list equal the served ones (floats to 1e-6)

    both fs_py scripts/smoke/sw10_assembly_authoring.py

Entry points that start a ProcessEngine need the `__main__` guard: a worker imports this file again.
"""

import copy as copy_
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

TMP = tempfile.mkdtemp(prefix="sw10_assembly_authoring_")
os.environ["FREESHAPE_DATA_DIR"] = os.path.join(TMP, "appdata")     # nothing may touch a real user folder
os.environ["XDG_DATA_HOME"] = os.path.join(TMP, "xdg")
os.environ["HOME"] = os.path.join(TMP, "home")
os.environ["FREESHAPE_PLUGIN_DIR"] = os.path.join(TMP, "plugins")
for _d in ("appdata", "xdg", "home", "plugins"):
    os.makedirs(os.path.join(TMP, _d), exist_ok=True)

import numpy as np  # noqa: E402

from freeshape import assembly as A  # noqa: E402
from freeshape import doc_folder as DF  # noqa: E402
from freeshape import doc_registry as R  # noqa: E402
from freeshape import kernel as K  # noqa: E402
from freeshape import links  # noqa: E402
from freeshape.engine import wire  # noqa: E402
from freeshape.mate_session import MateSession  # noqa: E402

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
        got, payload = self.request(method, path, body, client=CLIENT)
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





HINGE = os.path.join(ROOT, "examples", "documents", "hinge")
CLIENT = "client-sw10-smoke"


def add_hinge(root, registry):
    """A copy of the example hinge Document in `root`, registered the way the desktop does; its id."""
    path = os.path.join(root, "Hinge")
    shutil.copytree(HINGE, path)
    with open(os.path.join(path, "document.json")) as fh:
        doc_id = json.load(fh)["id"]
    registry.register_created(doc_id, path)
    return doc_id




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
        print(f"SW10 OK: {len(STEPS)} steps")
    return code


def turn_about(origin, axis, deg):
    """The 4x4 world motion of `deg` degrees about the line through `origin` along `axis` (Rodrigues)."""
    a = np.asarray(axis, float) / np.linalg.norm(axis)
    o = np.asarray(origin, float)
    k = np.array([[0, -a[2], a[1]], [a[2], 0, -a[0]], [-a[1], a[0], 0]])
    t = math.radians(deg)
    r = np.eye(3) + math.sin(t) * k + (1 - math.cos(t)) * (k @ k)
    m = np.eye(4)
    m[:3, :3] = r
    m[:3, 3] = o - r @ o
    return m


def residual(mate):
    """How far a Revolute's two frames are from each other: their origins apart, their Z axes off line."""
    a, b = mate.a.world, mate.b.world
    gap = np.linalg.norm(np.asarray(a["o"], float) - np.asarray(b["o"], float))
    za, zb = np.asarray(a["z"], float), np.asarray(b["z"], float)
    return max(gap, np.linalg.norm(np.cross(za, zb)))


RANDOM_KEYS = ("uid", "_brep_blob")      # a tab's own uid, made afresh for each file; the key of a saved part copy (the same solid,
                                          # written by the server's worker or by the desktop: the BREP text differs, as test_serve_derived_dialog.py finds)


def same(a, b, path="", tol=1e-6):
    """Two parsed files equal, floats to `tol`, the keys of RANDOM_KEYS left out; the first difference is raised with where it is."""
    if isinstance(a, dict) and isinstance(b, dict):
        check(sorted(a) == sorted(b), f"{path}: keys {sorted(a)} != {sorted(b)}")
        for k in a:
            if k not in RANDOM_KEYS:
                same(a[k], b[k], f"{path}/{k}", tol)
    elif isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        check(len(a) == len(b), f"{path}: {len(a)} items != {len(b)}")
        for i, (x, y) in enumerate(zip(a, b)):
            same(x, y, f"{path}[{i}]", tol)
    elif isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        check(abs(a - b) <= tol, f"{path}: {a} != {b}")
    else:
        check(a == b, f"{path}: {a!r} != {b!r}")


def element_names(node, path="", found=None):
    """Take the persistent element name out of every mate reference of a parsed Assembly (a dict with `bb`, the signature's
    bounding box) and return {where: name}: what the file held, so a caller can say which side had it."""
    found = {} if found is None else found
    if isinstance(node, dict):
        if "bb" in node and "name" in node:
            found[path] = node.pop("name")
        for k, v in node.items():
            element_names(v, f"{path}/{k}", found)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            element_names(v, f"{path}[{i}]", found)
    return found


def tab_json(folder, tab_id):
    with open(os.path.join(folder, "document.json")) as fh:
        entry = next(t for t in json.load(fh)["tabs"] if t["id"] == tab_id)
    with open(os.path.join(folder, entry["file"]), "rb") as fh:
        return json.loads(fh.read())


def desktop_derived(folder, source_tab, part, into_tab):
    """The Derived made in the desktop window (MainWindow(engine=True), offscreen) the way a person does: the dialog's Part
    Studio choice and part tick, accept, save. `folder` is a copy of the Document with `into_tab` an empty Part Studio."""
    from PySide6.QtCore import QSettings, Qt
    from PySide6.QtWidgets import QApplication, QMessageBox
    from freeshape.ui import home as H
    from freeshape.ui import mainwindow as MW
    from freeshape.engine import process as P
    root = os.path.join(TMP, "desk-qt")
    for d in ("autosave", "thumbs", "appdata"):
        os.makedirs(os.path.join(root, d), exist_ok=True)
    os.environ["FREESHAPE_DATA_DIR"] = os.path.join(root, "appdata")
    os.environ["FREESHAPE_NO_RECOVERY"] = "1"
    os.environ["FREESHAPE_NO_HOME"] = "1"
    app = QApplication.instance() or QApplication([])
    MW.MainWindow.autosave_root = staticmethod(lambda: os.path.join(root, "autosave"))
    MW.MainWindow.autosave_dir = classmethod(lambda cls: os.path.join(root, "autosave"))
    H.thumbs_dir = lambda: os.path.join(root, "thumbs")
    for name in ("warning", "critical", "information"):
        setattr(QMessageBox, name, lambda *a, **k: QMessageBox.Ok)
    w = MW.MainWindow(engine=True)
    try:
        w.settings = QSettings(os.path.join(root, "settings.ini"), QSettings.IniFormat)
        w.open_document(folder)
        check(w.studio_engine.settle(240), "the desktop's engine did not settle")
        use = w.folder.tab(into_tab)
        w.tabs.setCurrentIndex(w._tab_index(use.doc))
        check(w.studio_engine.settle(60), "the desktop's engine did not settle on the new tab")
        w.start_feature("derived")
        combo = w.dialog.widgets["source"]
        combo.setCurrentIndex(combo.findData(source_tab))
        lst = w.dialog.widgets["parts"]
        for i in range(lst.count()):
            if lst.item(i).data(Qt.UserRole) == part:
                lst.item(i).setCheckState(Qt.Checked)
        w.commit_dialog()
        check(w.studio_engine.settle(120), "the desktop's engine did not settle on the Derived")
        check([f["type"] for f in use.doc.features] == ["derived"], "the desktop made no Derived")
        check(w.save(), "the desktop did not save")
        app.processEvents()
        return w.folder.path          # the desktop saves where it imported the folder
    finally:
        w.studio_engine.shutdown()
        w.close()
        P.SPARES.clear()


def run():
    root, data, registry = new_area("one")
    doc_id = add_hinge(root, registry)
    folder = os.path.join(root, "Hinge")
    server = Server(root, data)
    check(server.ok("POST", f"/documents/{doc_id}/open")["read_only"] is False, "open for editing")
    base = f"/documents/{doc_id}"
    state = {}

    def outputs(tab):
        status, body = server.request("GET", f"{base}/tabs/{tab}/outputs")
        check(status == 200, f"GET outputs {tab} -> {status}")
        return wire.from_wire(body)

    def edit(tab, body):
        return server.ok("POST", f"{base}/tabs/{tab}/edit", body)

    def placements():
        return {i.id: np.array(i.T, float) for i in outputs(state["asm"]).instances}

    @step("add an empty Assembly tab and an empty Part Studio tab; the hinge's Part Studio names the Base plate and the Arm")
    def _():
        got = server.ok("POST", f"{base}/tabs", {"kind": "assembly", "name": "Authoring"}, status=201)
        state["asm"] = got["tab"]["id"]
        got = server.ok("POST", f"{base}/tabs", {"kind": "studio", "name": "Derived"}, status=201)
        state["derived"] = got["tab"]["id"]
        out = outputs(state["asm"])
        check(out.kind == "assembly" and out.instances == [] and out.mates == [], (out.kind, out.instances, out.mates))
        studio = next(t["id"] for t in server.ok("GET", f"{base}/tabs")["tabs"] if t["kind"] == "studio" and t["name"] == "hinge_parts")
        state["studio"] = studio
        parts = {p.name: p for p in outputs(studio).parts}
        check({"Base plate", "Arm"} <= set(parts), sorted(parts))
        state["plate"], state["arm"] = parts["Base plate"].id, parts["Arm"].id
        state["arm_volume"] = K.volume(K.shape_from_brep(parts["Arm"].brep))

    @step("insert the Base plate and the Arm: the plate is fixed at the origin, the Arm is free and lies beside it")
    def _():
        edit(state["asm"], {"op": "insert", "tab": state["studio"], "part": state["plate"]})
        edit(state["asm"], {"op": "insert", "tab": state["studio"], "part": state["arm"]})
        out = outputs(state["asm"])
        check([(i.id, i.name, i.fixed) for i in out.instances] == [("I1", "Base plate <1>", True), ("I2", "Arm <1>", False)],
              [(i.id, i.name, i.fixed) for i in out.instances])
        T = placements()
        check(np.allclose(T["I1"], np.eye(4), atol=1e-9), "the plate is not at the origin")
        check(abs(T["I2"][0][3]) > 1.0, f"the Arm was not put beside the plate: {T['I2'][:3, 3]}")
        check(out.dof > 0, f"two unmated parts have no freedom? dof {out.dof}")

    @step("add_origin_connector on the Arm: its instance offers an origin connector; asking twice adds nothing")
    def _():
        edit(state["asm"], {"op": "add_origin_connector", "instance": "I2"})
        edit(state["asm"], {"op": "add_origin_connector", "instance": "I2"})
        arm = next(i for i in outputs(state["asm"]).instances if i.id == "I2")
        check([c.kind for c in arm.connectors] == ["origin"], [(c.id, c.kind) for c in arm.connectors])

    @step("the mate session: a Revolute between the two pin edges is previewed (nothing stored), accepted, and puts the Arm's hole on the plate's")
    def _():
        state["start"] = placements()
        plate_edge = {"instance": "I1", "kind": "edge", "index": 15}      # 1-based: the circular pin edges of the hinge parts
        arm_edge = {"instance": "I2", "kind": "edge", "index": 14}
        tab = f"{base}/tabs/{state['asm']}"
        got = server.ok("POST", f"{tab}/mates/dialog", {"type": "revolute", "picks": [plate_edge]}, status=201)
        did = got["dialog"]
        check(got["a"]["what"] == "circular edge" and got["b"] is None, got)
        got = server.ok("POST", f"{tab}/mates/dialog/{did}/update", {"b": arm_edge})
        check(got["error"] is None and got["b"]["what"] == "circular edge" and [v["dof"] for v in got["values"]] == ["rz"], got)
        check(outputs(state["asm"]).mates == [], "an update stored the mate")
        acc = server.ok("POST", f"{tab}/mates/dialog/{did}/accept")
        state["mate"] = acc["mate"]
        out = outputs(state["asm"])
        (m,) = out.mates
        check(m.id == acc["mate"] and m.type == "revolute" and m.name == "Revolute 1", (m.id, m.type, m.name))
        check(np.allclose(m.a.world["o"], m.b.world["o"], atol=1e-6), "the two pin frames are not on each other")
        check(not np.allclose(placements()["I2"], state["start"]["I2"], atol=1e-3), "accepting did not move the Arm")
        check(residual(m) < 1e-6, f"residual {residual(m)}")
        state["dof"] = out.dof
        check(out.dof == 1, f"a revolute leaves one freedom; dof {out.dof}")

    @step("move_begin, move_to and move_end turn the Arm 30 degrees about the pin: the plate stays, the residual stays under 1e-6")
    def _():
        (m,) = outputs(state["asm"]).mates
        o, z = m.a.world["o"], m.a.world["z"]
        before = placements()
        edit(state["asm"], {"op": "move_begin", "instance": "I2"})
        edit(state["asm"], {"op": "move_to", "T": turn_about(o, z, 30).tolist()})
        edit(state["asm"], {"op": "move_end"})
        after = placements()
        want = turn_about(o, z, 30) @ before["I2"]
        check(np.allclose(after["I2"], want, atol=1e-3), "the Arm is not where a 30 degree turn about the pin puts it")
        check(np.allclose(after["I1"], before["I1"], atol=1e-9), "the plate moved")
        (m,) = outputs(state["asm"]).mates
        check(residual(m) < 1e-6, f"residual {residual(m)} after the move")
        state["turned"] = after

    @step("the mate's value: the mate dialog on the stored mate reads 30 degrees, and cancel changes nothing")
    def _():
        tab = f"{base}/tabs/{state['asm']}"
        got = server.ok("POST", f"{tab}/mates/dialog", {"mate": state["mate"]}, status=201)
        (v,) = got["values"]
        check(v["dof"] == "rz" and v["unit"] == "°" and abs(abs(v["value"]) - 30) < 1e-3, v)
        server.ok("POST", f"{tab}/mates/dialog/{got['dialog']}/cancel")
        check(np.allclose(placements()["I2"], state["turned"]["I2"], atol=1e-9), "cancel moved the Arm")

    @step("Derived in the new Part Studio: one part with the Arm's volume")
    def _():
        tab = f"{base}/tabs/{state['derived']}"
        got = server.ok("POST", f"{tab}/features/dialog", {"type": "derived"}, status=201)
        server.ok("POST", f"{tab}/dialog/{got['dialog']}/update", {"values": {"source": state["studio"]}})
        up = server.ok("POST", f"{tab}/dialog/{got['dialog']}/update", {"values": {"parts": [state["arm"]]}})
        check(not up["errors"], up["errors"])
        server.ok("POST", f"{tab}/dialog/{got['dialog']}/accept")
        out = outputs(state["derived"])
        check([f.type for f in out.features] == ["derived"] and out.features[0].error is None, [(f.type, f.error) for f in out.features])
        (part,) = out.parts
        vol = K.volume(K.shape_from_brep(part.brep))
        check(abs(vol - state["arm_volume"]) <= 1e-9 * state["arm_volume"], f"{vol} != {state['arm_volume']}")

    @step("save, stop the server, reopen the folder through the desktop's FolderDocument: the same instances, mates, connectors and DOF")
    def _():
        check(server.ok("POST", f"{base}/save")["saved"], "nothing was saved")
        server.stop()
        fd = DF.FolderDocument.open(folder)
        check(not fd.errors, fd.errors)
        doc = fd.tab(state["asm"]).doc
        check([(i["id"], i["name"], bool(i.get("fixed"))) for i in doc.instances] == [("I1", "Base plate <1>", True), ("I2", "Arm <1>", False)],
              doc.instances)
        check([(m["id"], m["type"], m["name"]) for m in doc.mates] == [(state["mate"], "revolute", "Revolute 1")], doc.mates)
        check([c["inst"] for c in doc.connectors] == ["I2"], doc.connectors)
        doc.solve()
        check(doc.dof == state["dof"], f"dof {doc.dof} != {state['dof']}")
        for i in doc.instances:
            check(np.allclose(np.array(i["T"], float), state["turned"][i["id"]], atol=1e-6), f"{i['id']} is not where it was saved")
        d = fd.tab(state["derived"]).doc
        check([f["type"] for f in d.features] == ["derived"], d.features)

    @step("the same steps through the desktop's own functions on a second copy: the saved Assembly is the served one")
    def _():
        deskdir = os.path.join(TMP, "desk", "Hinge")
        shutil.copytree(HINGE, deskdir)
        fd = DF.FolderDocument.open(deskdir)
        studio = fd.tab(state["studio"])
        asm = fd.add_tab("assembly", "Authoring")
        derived = fd.add_tab("studio", "Derived")
        check((asm.id, derived.id) == (state["asm"], state["derived"]), (asm.id, derived.id))
        doc = asm.doc
        for pid in (state["plate"], state["arm"]):
            src = links.studio_source(studio, pid)
            shape = fd.resolver.resolve_source(src).shape
            doc.insert_parts([(src, shape)], whole=False)                # AssemblyDoc.insert_parts: the Insert panel's call
        doc.add_instance_origin_connector("I2")                          # the instance menu's call
        session = MateSession.start(doc, "revolute")                     # the desktop mate dialog's engine
        session.pick_element("a", "I1", "edge", 14)                      # 0-based
        session.pick_element("b", "I2", "edge", 13)
        mate = session.result()
        doc.add_mate(mate)
        w = doc.world_frame(mate["a"])
        T0 = {i["id"]: copy_.deepcopy(i["T"]) for i in doc.instances}    # a drag as the desktop does it: a motion about the pin, then a solve
        inst = doc.instance("I2")
        inst["T"] = A.orthonormalize(turn_about(w["o"], w["z"], 30) @ np.array(T0["I2"], float)).tolist()
        doc.solve(keep="I2")
        fd.save()
        served = tab_json(folder, state["asm"])
        desk = tab_json(deskdir, asm.id)
        # A mate's reference to a picked face or edge may carry its persistent element name. The desktop's resolver gives one; the
        # engine's Assembly has no `resolve_named`, so a served mate holds the signature alone (found again by signature, flagged
        # recovered, after the Part Studio changes). Everything else must be equal; the difference is printed, not hidden.
        served_names, desk_names = element_names(served), element_names(desk)
        for where, name in served_names.items():
            check(desk_names.get(where) == name, f"{where}: served name {name!r}, desktop {desk_names.get(where)!r}")
        same(served, desk, "assembly")
        if set(desk_names) - set(served_names):
            print(f"  note: the desktop's mate references carry an element name where the served ones carry none: {sorted(set(desk_names) - set(served_names))}", flush=True)

    @step("the same Derived made in the desktop window on that copy: its saved feature list is the served one")
    def _():
        deskdir = os.path.join(TMP, "desk", "Hinge")
        saved = desktop_derived(deskdir, state["studio"], state["arm"], state["derived"])
        same(tab_json(folder, state["derived"])["features"], tab_json(saved, state["derived"])["features"], "features")


if __name__ == "__main__":
    sys.exit(main())
