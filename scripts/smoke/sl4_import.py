"""Large-assembly smoke (slice S4, gate I4.8): the Import job over HTTP.

Starts `python -m freeshape serve` on loopback (FREESHAPE_TEST=1), makes a Document with an empty Part Studio and
queues imports of the I0.1 fixture (12 distinct solids x 20 placed copies = 240 parts) with POST .../import. Checks:

* budget (hosted only): with `import_memory_mb = 50` in hosted.toml the job ends failed with "this import needs more
  than 50 MB of memory", and the tab still answers GET .../display;
* queue: two imports at once show as one running and one queued (FS_IMPORT_JOB_DELAY keeps the first running);
* cancel: cancelling the running job and then the one that took its place leaves no feature in the tab;
* restart (hosted only): killing serve while a job runs gives a job that is failed with the restart reason after the
  next start, and its retry completes with the 240 parts.

    python scripts/smoke/sl4_import.py             folder mode: queue and cancel. The budget is hosted.toml's and the folder
                                                   server's job list is in memory (a job does not outlive serve), so the
                                                   budget and restart cases are skipped there, and the script says so
    python scripts/smoke/sl4_import.py --hosted    `serve --hosted` (dev identity) over scripts/hosted/services.sh: all four

Prints `SMOKE SL4 OK` and exits 0, or the reason and exits 1. The servers, the services and the temporary folder are
removed in a `finally`, whatever fails. Reuses the server and service helpers of sl1_display.py.
"""
import os
import shutil
import signal
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sl1_display as S                                  # noqa: E402  (its helpers; HOSTED comes from our argv too)

BUCKET = "fs-sl4"
JOB_DELAY = 25                                           # s a finished job waits, still running (FS_IMPORT_JOB_DELAY)
BUDGET_MB = 50
STATE_TIMEOUT = 240
RESTART_REASON = "the server restarted during this import; start it again"


def server_args(svc, budget_mb=None):
    if not S.HOSTED:
        return [os.path.join(S.TMP, "docs"), "--port", "0"], {"FREESHAPE_TEST": "1"}
    config = os.path.join(S.TMP, "hosted.toml")
    with open(config, "w") as fh:
        fh.write(("" if budget_mb is None else f"import_memory_mb = {budget_mb}\n") + '[identity]\nmode = "dev"\n')
    os.makedirs(os.path.join(S.TMP, "data"), exist_ok=True)
    argv = ["--hosted", "--db", svc["FS_PG_DSN"], "--blobs", f"{svc['FS_S3_URL']}/{BUCKET}",
            "--hosted-config", config, "--data-dir", os.path.join(S.TMP, "data"), "--port", "0"]
    return argv, {"FS_S3_KEY": svc["FS_S3_ACCESS_KEY"], "FS_S3_SECRET": svc["FS_S3_SECRET_KEY"], "FREESHAPE_TEST": "1"}


def new_document(port, name):
    """A new open Document and its first Part Studio: (document id, tab id)."""
    doc = S.call_json(port, "POST", "/documents", {"name": name}, want=(201,))["id"]
    S.call_json(port, "POST", f"/documents/{doc}/open", {})
    found = S.call_json(port, "GET", f"/documents/{doc}/tabs")["tabs"]
    tab = next((t["id"] for t in found if t.get("kind") == "studio"), None)
    if tab is None:
        tab = S.call_json(port, "POST", f"/documents/{doc}/tabs", {"kind": "studio"}, want=(201,))["tab"]["id"]
    return doc, tab


def queue_import(port, doc, tab, data, name="repeated.step"):
    return S.call_json(port, "POST", f"/documents/{doc}/tabs/{tab}/import?name={name}", data, "application/octet-stream",
                       want=(202,))


def jobs(port, doc):
    return S.call_json(port, "GET", f"/documents/{doc}/import-jobs")["jobs"]


def wait_for(port, doc, what, ok, timeout=STATE_TIMEOUT):
    """Poll the Document's jobs until `ok(jobs)`; the jobs. Fails with `what` and the last list on a timeout."""
    end = time.monotonic() + timeout
    while True:
        now = jobs(port, doc)
        if ok(now):
            return now
        S.check(time.monotonic() < end, f"{what}: still {[(j['state'], j.get('reason')) for j in now]} after {timeout} s")
        time.sleep(0.3)


def by_id(now, job):
    return next(j for j in now if j["id"] == job["id"])


def feature_count(port, doc, tab):
    from freeshape.engine import wire
    status, raw, _ = S.call(port, "GET", f"/documents/{doc}/tabs/{tab}/outputs")
    S.check(status == 200, f"GET outputs -> {status}")
    return len(wire.from_wire(raw).features)


def kill_server(proc):
    """SIGKILL the server and its process group, as a crash would: no shutdown handler runs."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    proc.wait()
    for s in (proc.stdout, proc.stderr):
        try:
            s.close()
        except Exception:                               # noqa: BLE001
            pass


def run():
    from fixtures import repeated_parts

    S.BUCKET = BUCKET
    step_file = repeated_parts.build(os.path.join(S.TMP, "repeated.step"), S.SHAPES, S.COPIES)
    with open(step_file, "rb") as fh:
        data = fh.read()
    print(f"fixture built: {len(data)} bytes ... ok", flush=True)
    svc = S.start_services() if S.HOSTED else None
    try:
        if not S.HOSTED:
            os.makedirs(os.path.join(S.TMP, "docs"))

        # 1. budget: a job that needs more than import_memory_mb fails alone, naming why, and the tab still answers
        if S.HOSTED:
            argv, env = server_args(svc, BUDGET_MB)
            proc, port = S.start_server(argv, env)
            try:
                doc, tab = new_document(port, "sl4 budget")
                job = queue_import(port, doc, tab, data)
                now = wait_for(port, doc, "the job under a 50 MB budget", lambda js: by_id(js, job)["state"] in ("done", "failed", "cancelled"))
                got = by_id(now, job)
                S.check(got["state"] == "failed", f"the job under a {BUDGET_MB} MB budget ended {got['state']}, expected failed")
                want = f"this import needs more than {BUDGET_MB} MB of memory"
                S.check(got["reason"] == want, f"the budget reason is {got['reason']!r}, expected {want!r}")
                t0 = time.monotonic()
                status, raw, _ = S.call(port, "GET", f"/documents/{doc}/tabs/{tab}/display")
                S.check(status == 200, f"GET display after the budget failure -> {status} {raw[:200]!r}")
                S.check(feature_count(port, doc, tab) == 0, "a failed job left a feature")
                print(f"import_memory_mb={BUDGET_MB}: failed with {want!r}; display answers 200 in "
                      f"{time.monotonic() - t0:.2f} s ... ok", flush=True)
            finally:
                S.stop_server(proc)
        else:
            print("budget case skipped: import_memory_mb is a hosted.toml key, there is none in folder mode", flush=True)

        # 2. queue and cancel: the default budget, and a job that waits JOB_DELAY s, still running, once it is done
        argv, env = server_args(svc)
        proc, port = S.start_server(argv, dict(env, FS_IMPORT_JOB_DELAY=str(JOB_DELAY)))
        try:
            doc, tab = new_document(port, "sl4 queue")
            first = queue_import(port, doc, tab, data)
            second = queue_import(port, doc, tab, data)
            now = wait_for(port, doc, "one running and one queued",
                           lambda js: by_id(js, first)["state"] == "running" and by_id(js, second)["state"] == "queued")
            S.check([j["state"] for j in now] == ["running", "queued"], f"jobs are {[j['state'] for j in now]}")
            print("two imports: running and queued ... ok", flush=True)

            S.call_json(port, "POST", f"/documents/{doc}/import-jobs/{first['id']}/cancel", {})
            wait_for(port, doc, "the running job cancelled and the queued one taking its place",
                     lambda js: by_id(js, first)["state"] == "cancelled" and by_id(js, second)["state"] == "running")
            S.call_json(port, "POST", f"/documents/{doc}/import-jobs/{second['id']}/cancel", {})
            wait_for(port, doc, "both jobs cancelled", lambda js: {j["state"] for j in js} == {"cancelled"})
            time.sleep(1.0)                              # a cancelled job must not land late
            S.check({j["state"] for j in jobs(port, doc)} == {"cancelled"}, "a cancelled job changed state afterwards")
            S.check(feature_count(port, doc, tab) == 0, "a cancelled job left a feature")
            print("cancelled jobs leave no feature ... ok", flush=True)

            if S.HOSTED:                                 # 3. restart: kill serve while a job runs
                running = queue_import(port, doc, tab, data)
                wait_for(port, doc, "the job running", lambda js: by_id(js, running)["state"] == "running")
                kill_server(proc)
                proc = None
        finally:
            if proc is not None:
                S.stop_server(proc)

        if S.HOSTED:
            argv, env = server_args(svc)
            proc, port = S.start_server(argv, env)       # no delay: the retry runs to the end
            try:
                S.call_json(port, "POST", f"/documents/{doc}/open", {})
                now = wait_for(port, doc, "the killed job failed", lambda js: by_id(js, running)["state"] != "running")
                got = by_id(now, running)
                S.check(got["state"] == "failed" and got["reason"] == RESTART_REASON,
                        f"after the restart the job is {got['state']} ({got.get('reason')!r}), expected failed with the restart reason")
                S.check(feature_count(port, doc, tab) == 0, "the killed job left a feature")
                print("killed mid-job: failed with the restart reason ... ok", flush=True)
                S.call_json(port, "POST", f"/documents/{doc}/import-jobs/{running['id']}/retry", {})
                wait_for(port, doc, "the retry done", lambda js: by_id(js, running)["state"] in ("done", "failed", "cancelled"))
                S.check(by_id(jobs(port, doc), running)["state"] == "done", f"the retry ended {by_id(jobs(port, doc), running)}")
                from freeshape.engine import wire
                status, raw, _ = S.call(port, "GET", f"/documents/{doc}/tabs/{tab}/outputs")
                S.check(status == 200 and len(wire.from_wire(raw).parts) == S.PARTS, f"the retry made another number than {S.PARTS} parts")
                print(f"retry completes with {S.PARTS} parts ... ok", flush=True)
            finally:
                S.stop_server(proc)
        else:
            print("restart case skipped: the folder server keeps its job list in memory, so a job does not outlive serve", flush=True)
    finally:
        if svc is not None:
            S.stop_services()


def main():
    code = 0
    try:
        run()
    except S.Fail as e:
        print(f"SMOKE SL4 FAILED: {e}", flush=True)
        code = 1
    except BaseException:                               # noqa: BLE001
        import traceback
        traceback.print_exc()
        print("SMOKE SL4 FAILED: unexpected error", flush=True)
        code = 1
    finally:
        shutil.rmtree(S.TMP, ignore_errors=True)
    if code == 0:
        print("SMOKE SL4 OK", flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
