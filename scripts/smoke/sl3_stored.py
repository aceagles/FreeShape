"""Large-assembly smoke (slice S3, gate I3.7): opening a Document shows its stored picture, over HTTP only.

Starts `python -m freeshape serve` on loopback, makes a Document, imports the I0.1 fixture (12 distinct solids x 20
placed copies) into a Part Studio, saves it and stops the server. A second server then opens the same Document with
every tab's load held back for LOAD_DELAY s (FREESHAPE_TEST=1, FS_TAB_LOAD_DELAY) and the smoke checks that:

* GET .../display answers in under 2 s, while the tab is still loading, with the 12 mesh keys, each GET .../meshes/<key> 200;
* once the tab has loaded, nothing was tessellated: the Document's `display_built` and its tabs' `meshes_built`
  are 0, and so is `step_reads` where the reply has it (read from GET /diagnostics/counters, a route that exists only under FREESHAPE_TEST=1);
* a measurement (centre of mass of two copies of one part) still works and gives `repeated_parts.spacing()`,
  and it tessellates nothing either.

    python scripts/smoke/sl3_stored.py             folder mode
    python scripts/smoke/sl3_stored.py --hosted    `serve --hosted` (dev identity) over scripts/hosted/services.sh

Prints `SMOKE SL3 OK` and exits 0, or the reason and exits 1. Reuses the server and service helpers of sl1_display.py.
"""
import os
import re
import shutil
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sl1_display as S                                  # noqa: E402  (its helpers; HOSTED comes from our argv too)

LOAD_DELAY = 5.0
MAX_DISPLAY_S = 2.0
LOAD_TIMEOUT = 180
BUCKET = "fs-sl3"


def tabs(port, doc):
    return S.call_json(port, "GET", f"/documents/{doc}/tabs")["tabs"]


def counters(port):
    status, raw, _ = S.call(port, "GET", "/diagnostics/counters")
    S.check(status == 200, f"GET /diagnostics/counters -> {status} {raw[:200]!r}")
    import json
    return json.loads(raw)["documents"]


def no_work(c):
    """True when every counter this smoke means is 0; counters added later do not matter."""
    return (c.get("display_built") == 0 and c.get("meshes_built") == 0
            and c.get("step_reads", 0) == 0)


def centre(port, doc, tab, part):
    import json
    status, raw, _ = S.call(port, "POST", f"/documents/{doc}/tabs/{tab}/measure",
                            {"picks": [{"part": part, "kind": "part"}]})
    S.check(status == 200, f"measure {part} -> {status} {raw[:200]!r}")
    rows = dict(json.loads(raw)["measure"]["rows"])
    return [float(v) for v in re.findall(r"-?\d+\.\d+|-?\d+", rows["Centre of mass"])]


def server_args(svc):
    if not S.HOSTED:
        return [os.path.join(S.TMP, "docs"), "--port", "0"], {"FREESHAPE_TEST": "1"}
    config = os.path.join(S.TMP, "hosted.toml")
    with open(config, "w") as fh:
        fh.write('[identity]\nmode = "dev"\n')
    os.makedirs(os.path.join(S.TMP, "data"), exist_ok=True)
    argv = ["--hosted", "--db", svc["FS_PG_DSN"], "--blobs", f"{svc['FS_S3_URL']}/{BUCKET}",
            "--hosted-config", config, "--data-dir", os.path.join(S.TMP, "data"), "--port", "0"]
    return argv, {"FS_S3_KEY": svc["FS_S3_ACCESS_KEY"], "FS_S3_SECRET": svc["FS_S3_SECRET_KEY"], "FREESHAPE_TEST": "1"}


def run():
    from fixtures import repeated_parts
    from freeshape.engine import wire

    S.BUCKET = BUCKET
    step_file = repeated_parts.build(os.path.join(S.TMP, "repeated.step"), S.SHAPES, S.COPIES)
    print(f"fixture built: {os.path.getsize(step_file)} bytes ... ok", flush=True)
    svc = S.start_services() if S.HOSTED else None
    try:
        if not S.HOSTED:
            os.makedirs(os.path.join(S.TMP, "docs"))
        argv, env = server_args(svc)

        proc, port = S.start_server(argv, env)           # 1: make the Document, import, save, close
        try:
            doc = S.call_json(port, "POST", "/documents", {"name": "sl3"}, want=(201,))["id"]
            S.call_json(port, "POST", f"/documents/{doc}/open", {})
            found = tabs(port, doc)
            tab = next((t["id"] for t in found if t.get("kind") == "studio"), None)
            if tab is None:
                tab = S.call_json(port, "POST", f"/documents/{doc}/tabs", {"kind": "studio"}, want=(201,))["tab"]["id"]
            with open(step_file, "rb") as fh:
                reply = S.call_json(port, "POST", f"/documents/{doc}/tabs/{tab}/import?name=repeated.step", fh.read(),
                                    "application/octet-stream", want=(202,))
            n = S.wait_import(port, doc, tab, reply)
            S.check(n == S.PARTS, f"import made {n} parts")
            if not S.HOSTED:
                S.call_json(port, "POST", f"/documents/{doc}/save", {})
            S.call_json(port, "POST", f"/documents/{doc}/close", {})
            print(f"imported {S.PARTS} parts, saved and closed ... ok", flush=True)
        finally:
            S.stop_server(proc)
        print("serve stopped ... ok", flush=True)

        # A display built in the session that imported carries that session's history, so it is not what a load gives:
        # one more server loads the saved Document and stores its display, as the first open after a save does.
        proc, port = S.start_server(argv, env)
        try:
            S.call_json(port, "POST", f"/documents/{doc}/open", {})
            status, _, _ = S.call(port, "GET", f"/documents/{doc}/tabs/{tab}/display")
            S.check(status == 200, f"GET display of the loaded Document -> {status}")
            S.call_json(port, "POST", f"/documents/{doc}/close", {})
        finally:
            S.stop_server(proc)
        print("display stored by a first open ... ok", flush=True)

        proc, port = S.start_server(argv, dict(env, FS_TAB_LOAD_DELAY=str(LOAD_DELAY)))   # 2: the restart
        try:
            S.call_json(port, "POST", f"/documents/{doc}/open", {})
            states = {t["state"] for t in tabs(port, doc)}
            S.check(states == {"loading"}, f"after open the tabs are {states}, expected loading (is the load delay on?)")
            t0 = time.monotonic()
            status, raw, _ = S.call(port, "GET", f"/documents/{doc}/tabs/{tab}/display")
            took = time.monotonic() - t0
            S.check(status == 200, f"GET display -> {status} {raw[:200]!r}")
            S.check(took < MAX_DISPLAY_S, f"display took {took:.2f} s, limit {MAX_DISPLAY_S} s")
            shown = wire.from_wire(raw)
            keys = sorted({p.mesh for p in shown.parts})
            S.check(len(shown.parts) == S.PARTS and len(keys) == S.SHAPES,
                    f"display lists {len(shown.parts)} parts and {len(keys)} mesh keys")
            S.check({t["state"] for t in tabs(port, doc)} == {"loading"}, "the tab had loaded before the display answered")
            for key in keys:
                status, block, _ = S.call(port, "GET", f"/documents/{doc}/meshes/{key}")
                S.check(status == 200 and block[:4] == b"FSM1", f"mesh {key[:12]} -> {status}")
            print(f"display in {took:.2f} s while loading, {len(keys)} meshes 200 ... ok", flush=True)

            end = time.monotonic() + LOAD_TIMEOUT
            while {t["state"] for t in tabs(port, doc)} != {"ok"}:
                S.check(time.monotonic() < end, "the tab did not finish loading")
                time.sleep(0.2)
            S.check(S.call(port, "GET", f"/documents/{doc}/tabs/{tab}/display")[1] == raw,
                    "once loaded, the display is not the stored manifest")
            for c in counters(port).values():
                S.check(no_work(c), f"tessellations after open: {c}")
            print("tessellation counter 0 ... ok", flush=True)

            same = [p.id for p in shown.parts if p.mesh == shown.parts[1].mesh]
            a, b = (centre(port, doc, tab, pid) for pid in same[:2])
            gap = sum((x - y) ** 2 for x, y in zip(a, b)) ** 0.5
            S.check(abs(gap - repeated_parts.spacing()) < 0.05, f"measured spacing {gap}, expected {repeated_parts.spacing()}")
            for c in counters(port).values():
                S.check(no_work(c), f"tessellations after measuring: {c}")
            print(f"measurement returns spacing {gap:.3f} ... ok", flush=True)
        finally:
            S.stop_server(proc)
    finally:
        if svc is not None:
            S.stop_services()


def main():
    code = 0
    try:
        run()
    except S.Fail as e:
        print(f"SMOKE SL3 FAILED: {e}", flush=True)
        code = 1
    except BaseException:                               # noqa: BLE001
        import traceback
        traceback.print_exc()
        print("SMOKE SL3 FAILED: unexpected error", flush=True)
        code = 1
    finally:
        shutil.rmtree(S.TMP, ignore_errors=True)
    if code == 0:
        print("SMOKE SL3 OK", flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
