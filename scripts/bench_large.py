#!/usr/bin/env python3
"""Benchmark loading a large STEP model through a running FreeShape serve (folder or hosted).

    python scripts/bench_large.py <base url> <step file> [--person NAME] [--label TEXT] [--pid N | --container NAME] [--debug-dir DIR]

It makes a Document, imports the file into its first Part Studio, and prints ONE JSON line:

    import_s            the import, seconds: POST .../import (it answers 202 with an Import job), then polling
                        GET /documents/<id>/import-jobs until the job is done, so until the Import feature is in the tab
    open_s              close the Document, open it again, until the tab's display request returns: POST .../open and
                        GET .../tabs/<tab>/display, the client's path since card I2.7
    open_outputs_s      the same, to the tab's outputs request (GET .../tabs/<tab>/outputs): what open_s meant before
                        card I4.7
    cold_open_s         close the Document and open it again, timing the second open (open + display): the open when the
                        tab's display is stored already (see open_s, which is the first open after the import)
    first_picture_s     headless WebKit (Playwright, run through node), with the Document already open on the server and
                        its display built once (POST .../open and GET .../tabs/<tab>/display through the API, as the same
                        person, after the home page is up): from tapping the Document to the first part drawn
    full_s              the same, to the last part drawn (both read from window.__fsLoadTimings, see
                        web/src/features/studioOutputs.ts, so a loader that draws in steps needs no edit here)
    cold_first_picture_s  the same as first_picture_s, but tapping the Document while it is closed on the server, so the
                        server's open and first display build are in it (what first_picture_s meant before card I2.8);
                        measured first, in a profile of its own, then Back closes the Document
    cold_full_s         the same, to the last part drawn
    wire_bytes          bytes on the wire from the tap on the Document onwards, in the warm-server load (a new browser
                        profile, nothing cached; the app's own files, loaded before the tap, are not counted)
    wire_bytes_reload   the whole load after a reload of that page, with the HTTP cache warm: the app resumes this Document,
                        now the only one open. Each load runs in a persistent context (webkit.launchPersistentContext on an
                        empty temporary profile): Playwright's ephemeral WebKit context keeps no HTTP cache, so a reload
                        there fetches every immutable mesh again
    peak_rss_mb         highest memory seen while the script ran: serve plus its worker processes (/proc, from --pid or
                        the process listening on the base url's port), or `docker stats` with --container
    orbit_ms_p95        the 95th percentile of the time between viewport frames, milliseconds, over a scripted 3 s orbit of the
                        opened Document in headless WebKit (one finger dragged round the view, a frame asked for on every
                        animation frame; the frames are counted by window.__freeshapeViewport.frames). Recorded, never gated:
                        headless WebKit draws in software, so its frame time is not the iPad's
    parts               parts the tab holds after the import (from GET .../outputs; the Document is new)
    label               --label, or ""

A step that fails is recorded as {"failed": "<reason>"} in its field and the line is still printed. Exit code 0 unless
the arguments are wrong. Only the standard library is needed, except node with web/node_modules/@playwright/test and its WebKit for the browser
fields; without them those fields say so.

--person is sent as X-Dev-Person (hosted serve in dev identity, e.g. behind the Caddy proxy of docker/run-hosted-big.sh).
"""
import argparse
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse

FIELDS = ("import_s", "open_s", "open_outputs_s", "cold_open_s", "first_picture_s", "full_s", "cold_first_picture_s",
          "cold_full_s", "wire_bytes", "wire_bytes_reload", "orbit_ms_p95", "peak_rss_mb", "parts")
BROWSER_FIELDS = ("first_picture_s", "full_s", "cold_first_picture_s", "cold_full_s", "wire_bytes", "wire_bytes_reload", "orbit_ms_p95")
BROWSER_WAIT_S = 600                 # per load; the browser step makes two loads and a reload
SAMPLE_EVERY_S = 0.25
JOB_POLL_S = 0.5                     # between looks at the Import job
JOB_WAIT_S = 3600                    # the longest an import is waited for
ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))


class Step(Exception):
    """A step that failed; the text goes in the field as {"failed": text}."""


# ---------------------------------------------------------------------------------------------------------- HTTP

class Api:
    def __init__(self, base, person=None):
        u = urllib.parse.urlsplit(base)
        if u.scheme not in ("http", "https") or not u.hostname:
            raise ValueError(f"not an http(s) base url: {base!r}")
        self.base = f"{u.scheme}://{u.netloc}"
        self.scheme, self.host, self.port = u.scheme, u.hostname, u.port or (443 if u.scheme == "https" else 80)
        self.person = person

    def call(self, method, path, body=None, ctype=None, timeout=900):
        """(status, bytes). `body` bytes are sent as they are; a dict is sent as JSON."""
        headers = {"Origin": self.base}
        if self.person:
            headers["X-Dev-Person"] = self.person
        if isinstance(body, dict):
            body, ctype = json.dumps(body).encode(), "application/json"
        if ctype:
            headers["Content-Type"] = ctype
        cls = http.client.HTTPSConnection if self.scheme == "https" else http.client.HTTPConnection
        conn = cls(self.host, self.port, timeout=timeout)
        try:
            conn.request(method, path, body=body, headers=headers)
            r = conn.getresponse()
            return r.status, r.read()
        except OSError as e:
            raise Step(f"{method} {path}: {e}") from None
        finally:
            conn.close()

    def json(self, method, path, body=None, ctype=None, want=(200, 201)):
        status, raw = self.call(method, path, body, ctype)
        if status not in want:
            raise Step(f"{method} {path} -> {status} {raw[:200].decode('utf-8', 'replace')}")
        try:
            return json.loads(raw) if raw else {}
        except ValueError:
            raise Step(f"{method} {path}: reply is not JSON") from None


# ---------------------------------------------------------------------------------------------------------- memory

def _children():
    """{pid: [child pids]} from /proc."""
    kids = {}
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat") as f:
                stat = f.read()
        except OSError:
            continue
        ppid = int(stat.rsplit(")", 1)[1].split()[1])
        kids.setdefault(ppid, []).append(int(name))
    return kids


def tree_rss_mb(pid):
    """Resident memory, MB, of `pid` and every process under it (None when `pid` is gone)."""
    kids, todo, seen, total = _children(), [pid], set(), 0
    while todo:
        p = todo.pop()
        if p in seen:
            continue
        seen.add(p)
        todo.extend(kids.get(p, ()))
        try:
            with open(f"/proc/{p}/status") as f:
                m = re.search(r"VmRSS:\s+(\d+) kB", f.read())
        except OSError:
            continue
        total += int(m.group(1)) if m else 0
    return total / 1024 if total else None


def pid_listening_on(port):
    """The pid of a process listening on TCP `port` on this machine, or None."""
    inodes = set()
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(table) as f:
                rows = f.read().splitlines()[1:]
        except OSError:
            continue
        for row in rows:
            cols = row.split()
            if cols[3] == "0A" and int(cols[1].rsplit(":", 1)[1], 16) == port:
                inodes.add(cols[9])
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            for fd in os.listdir(f"/proc/{name}/fd"):
                link = os.readlink(f"/proc/{name}/fd/{fd}")
                if link.startswith("socket:[") and link[8:-1] in inodes:
                    return int(name)
        except OSError:
            continue
    return None


_UNITS = {"b": 1 / 1048576, "kib": 1 / 1024, "kb": 1 / 1000 * 0.953674, "mib": 1, "mb": 0.953674, "gib": 1024, "gb": 953.674}


def parse_mem(text):
    """MB from a docker stats figure such as '1.5GiB' or '812.3MiB'."""
    m = re.fullmatch(r"\s*([\d.]+)\s*([A-Za-z]+)\s*", text)
    if not m or m.group(2).lower() not in _UNITS:
        raise ValueError(f"cannot read memory figure {text!r}")
    return float(m.group(1)) * _UNITS[m.group(2).lower()]


def container_mb(name):
    out = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{.MemUsage}}", name],
                         capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        raise Step(f"docker stats {name}: {out.stderr.strip()[:200]}")
    return parse_mem(out.stdout.split("/")[0])


class MemoryPeak:
    """Samples memory in a thread from start() to stop(); `peak` is the highest, MB, and `error` why it is not known."""

    def __init__(self, read):
        self.read, self.peak, self.error = read, None, None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def _loop(self):
        while not self._stop.is_set():
            try:
                v = self.read()
                if v is not None and (self.peak is None or v > self.peak):
                    self.peak = v
            except Step as e:
                self.error = str(e)
                return
            except (OSError, ValueError, subprocess.SubprocessError) as e:
                self.error = f"{type(e).__name__}: {e}"
                return
            self._stop.wait(SAMPLE_EVERY_S)

    def start(self):
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        self._thread.join(timeout=70)
        if self.peak is not None:
            return round(self.peak, 1)
        return {"failed": self.error or "no sample taken"}


def memory_reader(api, pid, container):
    """A function giving the current memory in MB, or raises Step."""
    if container:
        return lambda: container_mb(container)
    if pid is None:
        pid = pid_listening_on(api.port)
        if pid is None:
            raise Step(f"no process listening on port {api.port} here; give --pid or --container")
    return lambda: tree_rss_mb(pid)


# ---------------------------------------------------------------------------------------------------------- browser

# Playwright in the harness image is the Node one (web/node_modules), so the browser step is a small Node program run
# by `node`; it prints one JSON object. It reads window.__fsLoadTimings, which the client keeps (studioOutputs.ts).
BROWSER_JS = r"""
const { webkit } = require('@playwright/test')
const fs = require('fs')
const os = require('os')
const path = require('path')
const [base, person, name, parts, waitMs, debugDir, docId, tabId] = JSON.parse(process.argv[1])
// Bytes of the resource and navigation entries that started at or after `since` ms (performance.now() time).
const WIRE = (since) => performance.getEntriesByType('resource').concat(performance.getEntriesByType('navigation'))
  .filter((e) => e.startTime >= since).reduce((n, e) => n + (e.transferSize || e.encodedBodySize || 0), 0)
const t00 = Date.now()
let page = null
// --debug-dir: browser.log gets console messages, page errors, failed requests and the URL; a PNG is saved at the marks.
const log = (line) => { if (debugDir) fs.appendFileSync(debugDir + '/browser.log', `[${((Date.now() - t00) / 1000).toFixed(1)}s] ${line}\n`) }
let shots = 0
const snap = async (why) => {
  if (!debugDir || !page) return
  const file = `${debugDir}/${String(++shots).padStart(2, '0')}-${why}.png`
  try {
    await page.screenshot({ path: file, fullPage: true, timeout: 20000 })
    log(`${why}: screenshot ${file}; url ${page.url()}; timings ${JSON.stringify(await page.evaluate(() => window.__fsLoadTimings).catch(() => null))}`)
  } catch (e) { log(`${why}: screenshot failed: ${String(e.message).split('\n')[0]}`) }
}
const BACK = 'button[aria-label="Home"], button[aria-label="Back to Documents"]'
const profiles = []
// A persistent context on a new, empty profile folder: nothing cached at the start, and (unlike an ephemeral context,
// which keeps no HTTP cache in WebKit) a reload is served the immutable meshes from the cache.
const freshContext = async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'bench-webkit-'))
  profiles.push(dir)
  const ctx = await webkit.launchPersistentContext(dir, { viewport: { width: 1024, height: 768 }, hasTouch: true,
    extraHTTPHeaders: person ? { 'X-Dev-Person': person } : {} })
  page = ctx.pages()[0] || await ctx.newPage()
  await page.addInitScript(() => performance.setResourceTimingBufferSize(5000))
  page.on('console', (m) => log(`console.${m.type()}: ${m.text().slice(0, 300)}`))
  page.on('pageerror', (e) => log(`pageerror: ${String(e).slice(0, 500)}`))
  page.on('requestfailed', (r) => log(`requestfailed: ${r.method()} ${r.url()} ${r.failure() && r.failure().errorText}`))
  page.on('response', (r) => { if (r.status() >= 400) log(`response ${r.status()}: ${r.request().method()} ${r.url()}`) })
  page.on('framenavigated', (f) => { if (f === page.mainFrame()) log(`navigated: ${f.url()}`) })
  return ctx
}
// `since`: only timings from a part drawn at or after it count, so a Document the app resumed earlier never does.
const drawn = (ms, since) => page.waitForFunction(([n, s0]) => { const t = window.__fsLoadTimings; return !!t && t.parts >= n && t.firstPart >= s0 },
  [parts, since], { timeout: ms })
// The app resumes the Document when exactly one is open on the server (web/src/App.tsx), a trial left open by an
// earlier run included, so `/` may show that Document, not the list. Either the list or the Back control comes up
// first: Back leaves the Document (the server closes it) and the list follows. The row is then looked for by exact
// name in the list (there is no search box and no route per Document) and scrolled to; up to 3 tries.
const findRow = async () => {
  for (let attempt = 1; attempt <= 3; attempt++) {
    await page.goto(base + '/')
    const list = page.getByRole('list', { name: 'Documents' })
    const row = list.getByRole('button', { name: name }).first()
    try {
      const first = await Promise.race([
        row.waitFor({ state: 'attached', timeout: 30000 }).then(() => 'row'),
        page.locator(BACK).first().waitFor({ state: 'visible', timeout: 30000 }).then(() => 'back'),
      ])
      if (first === 'back') {
        log('the app resumed a Document: going back to the list')
        await snap('resumed')
        await page.locator(BACK).first().click({ timeout: 10000 })
      }
      await row.waitFor({ state: 'attached', timeout: 30000 })
      await row.scrollIntoViewIfNeeded({ timeout: 10000 })
      return row
    } catch (e) {
      log(`row not found (attempt ${attempt}): ${String(e.message).split('\n')[0]}`)
      await snap(`no-row-${attempt}`)
    }
  }
  throw new Error('the Document row was not found on the home page')
}
// Tap the row and wait for every part; returns [timings, t0] (t0: performance.now() at the tap).
const tapAndWait = async (row) => {
  await page.evaluate(() => { window.__fsLoadTimings = undefined })
  const t0 = await page.evaluate(() => performance.now())
  await row.tap()
  await snap('after-tap')
  // Wait in slices of 60 s: a snapshot each, and a second tap if the home page is still showing the row (the tap did not open it).
  const deadline = Date.now() + waitMs
  for (;;) {
    try { await drawn(Math.min(60000, Math.max(1000, deadline - Date.now())), t0); break } catch (e) {
      if (Date.now() >= deadline) throw e
      await snap('waiting')
      const again = await row.isVisible().catch(() => false)
      const started = await page.evaluate(() => !!window.__fsLoadTimings).catch(() => false)
      if (again && !started) { log('home page still shows the row: tapping again'); await row.tap({ timeout: 10000 }).catch((e2) => log(`re-tap failed: ${String(e2.message).split('\n')[0]}`)) }
    }
  }
  return [await page.evaluate(() => window.__fsLoadTimings), t0]
}
// A scripted 3 s orbit of the view (one finger dragged round the middle of the canvas, as web/e2e/support/pointer.ts does):
// the time between viewport frames (window.__freeshapeViewport.frames) is sampled on every animation frame, and the 95th
// percentile of those times is returned in ms. A frame the view did not draw leaves the previous time running, so a slow
// frame is one long gap, not several short ones.
const orbitP95 = (ms) => page.evaluate(async (ms) => {
  const canvas = document.querySelector('[data-region="viewport"] canvas')
  const r = canvas.getBoundingClientRect()
  const cx = r.left + r.width / 2, cy = r.top + r.height / 2
  const fire = (type, x, y) => canvas.dispatchEvent(new PointerEvent(type, { bubbles: true, cancelable: true, composed: true,
    pointerId: 71, pointerType: 'touch', isPrimary: true, clientX: x, clientY: y, button: type === 'pointermove' ? -1 : 0,
    buttons: type === 'pointerup' ? 0 : 1, pressure: type === 'pointerup' ? 0 : 0.5 }))
  const frames = () => window.__freeshapeViewport.frames
  const gaps = []
  const start = performance.now()
  fire('pointerdown', cx, cy)
  let last = start, seen = frames()
  await new Promise((done) => {
    const tick = (now) => {
      const t = now - start
      if (t >= ms) return done()
      const a = (t / ms) * Math.PI * 2
      fire('pointermove', cx + Math.sin(a) * r.width / 4, cy + (1 - Math.cos(a)) * r.height / 8)
      if (frames() !== seen) { gaps.push(now - last); last = now; seen = frames() }
      requestAnimationFrame(tick)
    }
    requestAnimationFrame(tick)
  })
  fire('pointerup', cx, cy)
  if (gaps.length < 3) throw new Error(`the orbit drew ${gaps.length} frames`)
  gaps.sort((p, q) => p - q)
  return gaps[Math.min(gaps.length - 1, Math.ceil(gaps.length * 0.95) - 1)]
}, ms)
// Open the Document and build its first tab's display on the server through the API, as the person the browser is.
const openOnServer = async () => {
  const doc = `${base}/documents/${encodeURIComponent(docId)}`
  const opened = await page.request.post(`${doc}/open`, { data: {}, headers: { Origin: base }, timeout: waitMs })
  if (!opened.ok()) throw new Error(`opening the Document through the API: ${opened.status()}`)
  const shown = await page.request.get(`${doc}/tabs/${encodeURIComponent(tabId)}/display`, { headers: { Origin: base }, timeout: waitMs })
  if (!shown.ok()) throw new Error(`building the display through the API: ${shown.status()}`)
  log(`opened through the API; display ${(await shown.body()).length} bytes`)
}
;(async () => {
  let ctx = null
  try {
    // 1. Cold: tap the Document while it is closed on the server (its open and first display build are timed too).
    ctx = await freshContext()
    const [cold, c0] = await tapAndWait(await findRow())
    // Back leaves the Document, so the server closes it; the next profile then sees the list, not a resumed Document.
    await page.locator(BACK).first().click({ timeout: 10000 })
    await page.getByRole('list', { name: 'Documents' }).waitFor({ timeout: 60000 })
    await ctx.close()
    // 2. Warm server, empty browser cache: find the row, open the Document through the API, then tap.
    ctx = await freshContext()
    const row = await findRow()
    await openOnServer()
    const [t, t0] = await tapAndWait(row)
    const wire = await page.evaluate(WIRE, t0)
    let orbit = null
    try { orbit = await orbitP95(3000) } catch (e) { log(`orbit failed: ${String(e && e.message || e).split('\n')[0]}`) }
    // This Document is now the one open on the server, so after a reload the app resumes it with no tap: the page's whole
    // load (app files and meshes from the cache, then the Document) is what wire_bytes_reload measures.
    await page.reload()
    await drawn(waitMs, 0)
    const again = await page.evaluate(WIRE, 0)
    console.log(JSON.stringify({ first_picture_s: (t.firstPart - t0) / 1000, full_s: (t.lastPart - t0) / 1000,
      cold_first_picture_s: (cold.firstPart - c0) / 1000, cold_full_s: (cold.lastPart - c0) / 1000, wire_bytes: wire,
      wire_bytes_reload: again, orbit_ms_p95: orbit }))
  } catch (e) {
    await snap('failure')
    log(`failed: ${String(e && e.message || e).split('\n')[0]}`)
    console.log(JSON.stringify({ failed: String(e && e.message || e).split('\n')[0] }))
  } finally {
    if (ctx) await ctx.close().catch(() => {})
    for (const d of profiles) fs.rmSync(d, { recursive: true, force: true })
  }
})().catch((e) => { console.log(JSON.stringify({ failed: String(e && e.message || e).split('\n')[0] })); process.exit(0) })
"""


def measure_browser(base, person, doc_name, parts, doc_id, tab, debug_dir=None):
    """Time the first picture and the full picture of the Document `doc_name` (id `doc_id`, Part Studio `tab`) in
    headless WebKit, cold and with the Document already open on the server, and the bytes on the wire for a load and
    for a reload. Returns {field: value}; a failure is {"failed": reason} for each field."""
    def fail(why):
        return {k: {"failed": why} for k in BROWSER_FIELDS}
    if debug_dir:
        os.makedirs(debug_dir, exist_ok=True)
    node = shutil.which("node")
    modules = os.path.join(ROOT, "web", "node_modules")
    if not node or not os.path.isdir(os.path.join(modules, "@playwright", "test")):
        return fail("Playwright is not available (needs node and web/node_modules/@playwright/test)")
    try:
        r = subprocess.run([node, "-e", BROWSER_JS, json.dumps([base, person or "", doc_name, parts, BROWSER_WAIT_S * 1000, debug_dir or "", doc_id, tab])],
                           capture_output=True, text=True, timeout=3 * BROWSER_WAIT_S + 300,
                           env={**os.environ, "NODE_PATH": modules})
    except (OSError, subprocess.SubprocessError) as e:
        return fail(f"{type(e).__name__}: {e}")
    lines = r.stdout.strip().splitlines()
    try:
        got = json.loads(lines[-1])
    except (IndexError, ValueError):
        return fail(f"browser step gave no result (exit {r.returncode}): {(r.stderr or r.stdout).strip()[-200:]}")
    if "failed" in got:
        return fail(got["failed"])
    out = {}
    for k in BROWSER_FIELDS:
        if got.get(k) is None:       # the step that makes this one failed on its own (see browser.log with --debug-dir)
            out[k] = {"failed": "the orbit did not run"} if k == "orbit_ms_p95" else {"failed": f"{k} missing from the browser step"}
        else:
            out[k] = round(got[k], 3) if k.endswith("_s") else round(got[k], 1) if k == "orbit_ms_p95" else int(got[k])
    return out


# ---------------------------------------------------------------------------------------------------------- the run

def first_studio(tabs):
    """The id of the first Part Studio in a tab list from the server, or None."""
    return next((t["id"] for t in tabs or [] if isinstance(t, dict) and t.get("kind") == "studio"), None)


def wait_for_job(api, doc_id, job_id, wait_s=JOB_WAIT_S, poll_s=JOB_POLL_S, sleep=time.sleep, clock=time.monotonic):
    """Poll GET /documents/<id>/import-jobs until job `job_id` is done; Step for a job that failed or was cancelled
    (with its reason), vanished from the list, or is not done in `wait_s` seconds."""
    deadline = clock() + wait_s
    while True:
        jobs = api.json("GET", f"/documents/{doc_id}/import-jobs").get("jobs", [])
        job = next((j for j in jobs if j.get("id") == job_id), None)
        if job is None:
            raise Step(f"import job {job_id} is not in the Document's list")
        if job.get("state") == "done":
            return job
        if job.get("state") in ("failed", "cancelled"):
            raise Step(f"import job {job.get('state')}: {job.get('reason') or 'no reason given'}")
        if clock() >= deadline:
            raise Step(f"import job still {job.get('state')} after {wait_s} s")
        sleep(poll_s)


def count_parts(raw):
    """The parts a tab's outputs (GET .../outputs, the wire format of freeshape/engine/wire.py) hold."""
    sys.path.insert(0, ROOT)
    try:
        from freeshape.engine import wire
        out = wire.from_wire(raw)
    except Exception as e:  # noqa: BLE001 -- say what it was
        raise Step(f"reading the tab's outputs: {type(e).__name__}: {e}") from None
    finally:
        sys.path.remove(ROOT)
    parts = out.get("parts") if isinstance(out, dict) else getattr(out, "parts", None)
    return len(parts or [])


def timed_open(api, doc_id, tab, path):
    """Close the Document, then time POST .../open plus GET `path` of the tab; seconds. The Document is left open."""
    api.json("POST", f"/documents/{doc_id}/close", {})
    t0 = time.perf_counter()
    api.json("POST", f"/documents/{doc_id}/open", {})
    status, raw = api.call("GET", f"/documents/{doc_id}/tabs/{tab}/{path}")
    if status != 200:
        raise Step(f"GET {path} -> {status}")
    return round(time.perf_counter() - t0, 3)


def run(base, step_file, person=None, label="", pid=None, container=None, browser=measure_browser, debug_dir=None):
    """Do the whole benchmark; returns the dict that is printed."""
    out = {k: None for k in FIELDS}
    out["label"] = label
    try:
        api = Api(base, person)
    except ValueError as e:
        return {**{k: {"failed": str(e)} for k in FIELDS}, "label": label}
    memory = None
    try:
        memory = MemoryPeak(memory_reader(api, pid, container)).start()
    except Step as e:
        out["peak_rss_mb"] = {"failed": str(e)}
    doc_id = tab = saved = None
    name = f"bench-{int(time.time())}"
    try:
        try:
            doc_id = api.json("POST", "/documents", {"name": name}, want=(201,))["id"]
            opened = api.json("POST", f"/documents/{doc_id}/open", {})
            # Folder mode starts a Document with a Part Studio; hosted starts with none, so one is added (as the
            # browser specs do): look in the open reply, then the tab list, then make one.
            tab = first_studio(opened.get("tabs"))
            if tab is None:
                tab = first_studio(api.json("GET", f"/documents/{doc_id}/tabs").get("tabs"))
            if tab is None:
                tab = api.json("POST", f"/documents/{doc_id}/tabs", {"kind": "studio"}, want=(201,))["tab"]["id"]
        except Step as e:
            raise Step(f"making the Document: {e}") from None
        except Exception as e:  # a reply of an unexpected shape: say what it was
            raise Step(f"making the Document: {type(e).__name__}: {e}") from None
        try:
            with open(step_file, "rb") as f:
                data = f.read()
        except OSError as e:
            raise Step(f"reading {step_file}: {e}") from None
        t0 = time.perf_counter()
        job = api.json("POST", f"/documents/{doc_id}/tabs/{tab}/import?name={urllib.parse.quote(os.path.basename(step_file))}",
                       data, "application/octet-stream", want=(202,))
        wait_for_job(api, doc_id, job.get("id"))
        out["import_s"] = round(time.perf_counter() - t0, 3)
        status, raw = api.call("GET", f"/documents/{doc_id}/tabs/{tab}/outputs")
        if status != 200:
            raise Step(f"GET outputs after the import -> {status}")
        out["parts"] = count_parts(raw)
        try:                     # saved, so opening it later does not ask about recovering an autosave
            api.json("POST", f"/documents/{doc_id}/save", {})
        except Step as e:
            saved = f"save after import: {e}"
    except Step as e:
        for k in ("import_s", "parts"):
            if out[k] is None:
                out[k] = {"failed": str(e)}
    reopen = ("open_s", "open_outputs_s", "cold_open_s")
    if saved:
        out.update({k: {"failed": saved} for k in reopen})
        out["parts"] = {"failed": saved} if out["parts"] is None else out["parts"]
    elif doc_id is not None and out["import_s"] is not None and not isinstance(out["import_s"], dict):
        # Each figure closes the Document first. open_s is the first open after the import (it builds the display),
        # cold_open_s the second (the display is stored by then), open_outputs_s the old figure: open + outputs.
        for key, path in (("open_s", "display"), ("cold_open_s", "display"), ("open_outputs_s", "outputs")):
            try:
                out[key] = timed_open(api, doc_id, tab, path)
            except Step as e:
                out[key] = {"failed": str(e)}
        try:
            api.json("POST", f"/documents/{doc_id}/close", {})
        except Step:
            pass
    else:
        out.update({k: {"failed": "no imported Document to reopen"} for k in reopen})
    if isinstance(out["parts"], int) and not saved:
        args = (api.base, person, name, out["parts"], doc_id, tab)
        out.update(browser(*args, debug_dir) if debug_dir else browser(*args))
    else:
        out.update({k: {"failed": saved or "no imported Document to load"} for k in BROWSER_FIELDS})
    if memory is not None:
        out["peak_rss_mb"] = memory.stop()
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("base", help="base url of a running serve, e.g. http://127.0.0.1:8765")
    ap.add_argument("step", help="the STEP file to import")
    ap.add_argument("--person", help="sent as X-Dev-Person (hosted serve in dev identity)")
    ap.add_argument("--label", default="", help="text copied to the label field")
    ap.add_argument("--debug-dir", metavar="DIR", help="on the browser step: save screenshots (PNG) and browser.log "
                    "(console, page errors, failed requests, url) here; the JSON line is unchanged")
    where = ap.add_mutually_exclusive_group()
    where.add_argument("--pid", type=int, help="serve's pid (default: the process listening on the base url's port)")
    where.add_argument("--container", help="read memory from `docker stats` for this container instead of /proc")
    a = ap.parse_args(argv)
    print(json.dumps(run(a.base, a.step, a.person, a.label, a.pid, a.container, debug_dir=a.debug_dir)), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
