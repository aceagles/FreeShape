"""Metrics and JSON logs for `serve --hosted` (I7.3, US-28).

`GET /metrics` serves the Prometheus text format (version 0.0.4) to an admin person or to a request carrying the
bearer token. Admins are the emails in the hosted config's `admins` list; the token is the value of the environment
variable the config names in `metrics_token_env` (default FS_METRICS_TOKEN), never a value in the file. It reports:

    freeshape_open_documents            gauge      Documents open in this server
    freeshape_workers                   gauge      engine worker processes of the open Documents (one per tab)
    freeshape_worker_rss_bytes{document,tab}  gauge   resident memory of each tab's worker (VmRSS; Linux); a worker of
                                                      a Workspace other than main also has workspace=<name>
    freeshape_edit_seconds              histogram  time to apply and commit one edit
    freeshape_clients                   gauge      clients the live channel knows (connected or inside their expiry)
    freeshape_drag_rtt_seconds          histogram  round trip of each sketch drag move, from POST /diagnostics/drag (I7.4)
    freeshape_drag_solve_seconds        histogram  the host's solve time of each drag move, from the same samples

In hosted mode a log line is a JSON object on stderr: `ts` (UTC, ISO 8601), `level`, `msg`, and `person`,
`document`, `workspace`, `route`, `status`, `ms` (null where a line has no such thing). Folder mode keeps its text.
"""
from __future__ import annotations

import hmac
import json
import threading
import time

METRICS_PATH = "/metrics"
DEFAULT_TOKEN_ENV = "FS_METRICS_TOKEN"
EDIT_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)   # seconds
DRAG_BUCKETS = (0.01, 0.02, 0.04, 0.08, 0.16, 0.32, 0.64)                       # seconds: 10 ms to 640 ms
LOG_FIELDS = ("person", "document", "workspace", "route", "status", "ms")


class EditHistogram:
    """A thread-safe Prometheus histogram of edit durations in seconds."""

    def __init__(self, buckets=EDIT_BUCKETS):
        self.buckets = tuple(buckets)
        self._counts = [0] * len(self.buckets)               # per bucket, not cumulative
        self._count = 0
        self._sum = 0.0
        self._lock = threading.Lock()

    def observe(self, seconds):
        with self._lock:
            self._count += 1
            self._sum += seconds
            for i, le in enumerate(self.buckets):
                if seconds <= le:
                    self._counts[i] += 1
                    break

    def lines(self, name):
        with self._lock:
            counts, total, count = list(self._counts), self._sum, self._count
        out, running = [], 0
        for le, n in zip(self.buckets, counts):
            running += n
            out.append(f'{name}_bucket{{le="{le:g}"}} {running}')
        out.append(f'{name}_bucket{{le="+Inf"}} {count}')
        out.append(f"{name}_sum {total:.6f}")
        out.append(f"{name}_count {count}")
        return out


def _label(value):
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def render(histogram, open_documents, workers, clients, drag_rtt=None, drag_solve=None):
    """The exposition text. `workers` is [(document id, Workspace name, tab id, rss bytes or None)], one per worker
    process. A series names its Workspace only when it is not main, so main's keep their labels."""
    out = ["# HELP freeshape_open_documents Documents open in this server.",
           "# TYPE freeshape_open_documents gauge",
           f"freeshape_open_documents {open_documents}",
           "# HELP freeshape_workers Engine worker processes of the open Documents.",
           "# TYPE freeshape_workers gauge",
           f"freeshape_workers {len(workers)}",
           "# HELP freeshape_worker_rss_bytes Resident memory of a tab's engine worker.",
           "# TYPE freeshape_worker_rss_bytes gauge"]
    for document, workspace, tab, rss in workers:
        if rss is not None:
            where = "" if workspace == "main" else f',workspace="{_label(workspace)}"'
            out.append(f'freeshape_worker_rss_bytes{{document="{_label(document)}"{where},tab="{_label(tab)}"}} {rss}')
    out += ["# HELP freeshape_edit_seconds Time to apply and commit one edit.",
            "# TYPE freeshape_edit_seconds histogram", *histogram.lines("freeshape_edit_seconds"),
            "# HELP freeshape_clients Clients known to the live channel.",
            "# TYPE freeshape_clients gauge",
            f"freeshape_clients {clients}"]
    for name, hist, help_ in (("freeshape_drag_rtt_seconds", drag_rtt, "Round trip of a sketch drag move."),
                              ("freeshape_drag_solve_seconds", drag_solve, "Solve time of a sketch drag move.")):
        if hist is not None:
            out += [f"# HELP {name} {help_}", f"# TYPE {name} histogram", *hist.lines(name)]
    return "\n".join(out) + "\n"


def rss_bytes(pid):
    """VmRSS of process `pid` in bytes, or None where /proc has no such process or file."""
    try:
        with open(f"/proc/{int(pid)}/status") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def may_read(identity, authorization, admins, token):
    """True when the person is one of `admins` (emails, compared case-insensitively) or `authorization` is
    `Bearer <token>` for a non-empty `token`."""
    if identity is not None and identity.email.strip().lower() in admins:
        return True
    if token and isinstance(authorization, str):
        scheme, _, given = authorization.partition(" ")
        if scheme.lower() == "bearer" and hmac.compare_digest(given.strip().encode(), token.encode()):
            return True
    return False


def log_line(level, msg, **fields):
    """One JSON log line (no newline): ts, level, msg, then LOG_FIELDS (null when not given) and any extras."""
    row = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + f".{int(time.time() * 1000) % 1000:03d}Z",
           "level": level, "msg": msg}
    for k in LOG_FIELDS:
        row[k] = fields.pop(k, None)
    row.update(fields)
    return json.dumps(row, separators=(",", ":"), default=str)
