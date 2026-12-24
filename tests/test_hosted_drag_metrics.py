"""I7.4: under `serve --hosted` the samples posted to POST /diagnostics/drag feed the /metrics histograms
freeshape_drag_rtt_seconds and freeshape_drag_solve_seconds, and the route needs an identity."""
import re

from test_hosted_metrics import ADMIN, _start
from test_serve_hosted import hosted  # noqa: F401  (hosted is a fixture)

BODY = {"session": "s", "client": "c", "ua": "test",
        "samples": [{"rtt_ms": r, "solve_ms": r / 10, "t": i} for i, r in enumerate((15, 50, 90))]}


def _count(text, name, le):
    m = re.search(rf'^{name}_bucket{{le="{re.escape(le)}"}} (\d+)$', text, re.M)
    assert m, text
    return int(m.group(1))


def test_three_samples_land_in_the_rtt_buckets(hosted):
    proc = _start(hosted)
    assert hosted.request("POST", "/diagnostics/drag", {"X-Dev-Person": ADMIN}, BODY)[0] == 204
    status, body = hosted.request("GET", "/metrics", {"X-Dev-Person": ADMIN})
    text = body.decode()
    assert status == 200, text
    rtt = "freeshape_drag_rtt_seconds"
    assert [_count(text, rtt, le) for le in ("0.01", "0.02", "0.04", "0.08", "0.16", "0.32", "0.64", "+Inf")] \
        == [0, 1, 1, 2, 3, 3, 3, 3]                       # 15 ms, 50 ms and 90 ms; the counts are cumulative
    assert re.search(rf"^{rtt}_count 3$", text, re.M)
    assert re.search(r"^freeshape_drag_solve_seconds_count 3$", text, re.M)
    assert _count(text, "freeshape_drag_solve_seconds", "0.01") == 3     # 1.5, 5 and 9 ms
    hosted.stop(proc)


def test_a_post_with_no_identity_is_401(hosted):
    hosted.config.write_text(hosted.config.read_text().replace('mode = "dev"', 'mode = "header"'))   # no dev person
    proc = hosted.start()
    assert hosted.request("POST", "/diagnostics/drag", None, BODY)[0] == 401
    assert hosted.request("POST", "/diagnostics/drag", {"X-Forwarded-Email": ADMIN}, BODY)[0] == 204
    hosted.stop(proc)
