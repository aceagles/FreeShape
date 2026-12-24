"""Metrics and JSON logs of `serve --hosted` (I7.3): GET /metrics for an admin or a bearer token, and one JSON log
line per request and per edit. Runs `serve --hosted` as a subprocess on the Hosted fixture of test_serve_hosted."""
import asyncio
import json
import os
import re
import signal

import aiohttp
import pytest

from freeshape.hosted import config as HC
from freeshape.hosted import metrics as M

from test_serve_hosted import CLIENT, EDIT, _next, hosted  # noqa: F401  (hosted is a fixture)

ADMIN = "ops@example.test"
TOKEN = "scrape-token-1234"


def _start(h):
    """Start serve with ADMIN as an admin and TOKEN as the bearer token (read from the environment)."""
    h.config.write_text(f'admins = ["{ADMIN}"]\nmetrics_token_env = "TEST_METRICS_TOKEN"\n' + h.config.read_text())
    os.environ["TEST_METRICS_TOKEN"] = TOKEN
    try:
        return h.start()
    finally:
        del os.environ["TEST_METRICS_TOKEN"]


def _edit_three_times(h, doc):
    async def go():
        async with aiohttp.ClientSession() as s, \
                s.ws_connect(f"http://127.0.0.1:{h.port}/ws?client={CLIENT}&document={doc}",
                             headers={"X-Dev-Person": ADMIN}) as ws:
            await _next(ws, "hello")
            for i in range(3):
                await ws.send_json({"type": "edit", "id": i, "document": doc, "tab": "T1",
                                    "edit": {**EDIT, "value": 13 + i}})
                assert (await _next(ws, "edited"))["id"] == i
    asyncio.run(asyncio.wait_for(go(), 120))


def test_metrics_for_an_admin_after_three_edits(hosted):
    proc = _start(hosted)
    doc = str(hosted.document)
    assert hosted.request("POST", f"/documents/{doc}/open")[0] == 200
    _edit_three_times(hosted, doc)
    status, body = hosted.request("GET", "/metrics", {"X-Dev-Person": ADMIN})
    text = body.decode()
    assert status == 200, text
    assert re.search(r"^freeshape_open_documents 1$", text, re.M)
    rss = re.findall(rf'^freeshape_worker_rss_bytes{{document="{doc}",tab="(\w+)"}} (\d+)$', text, re.M)
    assert [t for t, _ in rss] == ["T1"] and int(rss[0][1]) > 0, text
    assert re.search(r"^freeshape_workers 1$", text, re.M)
    assert re.search(r"^freeshape_edit_seconds_count 3$", text, re.M)
    assert re.search(r'^freeshape_edit_seconds_bucket\{le="\+Inf"\} 3$', text, re.M)
    assert re.search(r"^freeshape_clients [1-9]\d*$", text, re.M)
    hosted.stop(proc)


def test_metrics_is_403_for_a_non_admin_and_200_with_the_token(hosted):
    proc = _start(hosted)
    assert hosted.request("GET", "/metrics")[0] == 403                           # the dev person is no admin
    assert hosted.request("GET", "/metrics", {"X-Dev-Person": "someone@example.test"})[0] == 403
    assert hosted.request("GET", "/metrics", {"Authorization": "Bearer wrong"})[0] == 403
    status, body = hosted.request("GET", "/metrics", {"Authorization": f"Bearer {TOKEN}"})
    assert status == 200 and b"freeshape_open_documents 0" in body
    assert hosted.request("POST", "/metrics", {"X-Dev-Person": ADMIN})[0] == 405
    hosted.stop(proc)


def test_no_token_configured_means_no_bearer_access(hosted):
    proc = hosted.start()                                                        # no metrics_token_env value set
    assert hosted.request("GET", "/metrics", {"Authorization": "Bearer "})[0] == 403
    assert hosted.request("GET", "/metrics", {"Authorization": "Bearer"})[0] == 403
    hosted.stop(proc)


def test_one_edit_logs_a_json_line_naming_the_person_document_and_workspace(hosted):
    proc = _start(hosted)
    doc = str(hosted.document)
    hosted.grant("editor@example.test", "edit")                                 # I2.3: the Bracket is the dev person's
    assert hosted.request("POST", f"/documents/{doc}/open")[0] == 200
    async def go():
        async with aiohttp.ClientSession() as s, \
                s.ws_connect(f"http://127.0.0.1:{hosted.port}/ws?client={CLIENT}&document={doc}",
                             headers={"X-Dev-Person": "editor@example.test"}) as ws:
            await _next(ws, "hello")
            await ws.send_json({"type": "edit", "id": 1, "document": doc, "tab": "T1", "edit": EDIT})
            await _next(ws, "edited")
    asyncio.run(asyncio.wait_for(go(), 120))
    proc.send_signal(signal.SIGTERM)
    assert proc.wait(60) == 0
    lines = proc.stderr.read().splitlines()
    rows = [json.loads(ln) for ln in lines]                                      # every line is JSON, none is text
    assert all({"ts", "level", "msg", "person", "document", "workspace", "route", "status", "ms"} <= set(r)
               for r in rows)
    edits = [r for r in rows if r["msg"] == "edit"]
    assert len(edits) == 1
    e = edits[0]
    assert (e["person"], e["document"], e["workspace"], e["status"]) == ("editor@example.test", doc, "main", 200)
    assert e["level"] == "info" and e["route"] == "ws" and e["ms"] > 0
    open_row = next(r for r in rows if r["msg"].startswith("POST ") and r["route"] == "open")
    assert open_row["status"] == 200 and open_row["document"] == doc and open_row["person"]


def test_histogram_buckets_are_cumulative():
    h = M.EditHistogram((0.1, 1.0))
    for v in (0.05, 0.5, 5.0):
        h.observe(v)
    lines = h.lines("x")
    assert 'x_bucket{le="0.1"} 1' in lines and 'x_bucket{le="1"} 2' in lines and 'x_bucket{le="+Inf"} 3' in lines
    assert "x_count 3" in lines


def test_config_reads_admins_and_the_token_variable(tmp_path):
    f = tmp_path / "c.toml"
    f.write_text('admins = ["Ops@Example.test"]\nmetrics_token_env = "MY_TOKEN"\n')
    c = HC.load(f)
    assert c.admins == ("ops@example.test",) and c.metrics_token_env == "MY_TOKEN"
    f.write_text('admins = ["not-an-email"]\n')
    with pytest.raises(HC.ConfigError):
        HC.load(f)
    f.write_text('metrics_token = "secret"\n')                                   # a secret in the file is refused
    with pytest.raises(HC.ConfigError, match="unknown key"):
        HC.load(f)
