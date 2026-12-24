#!/usr/bin/env python3
"""Summarise the drag timings the server collects: `drag_rtt.py <data dir>/diagnostics/drag-rtt.jsonl`.

One line per session (`session=<id> ua=<ua> n=<n> p50=<ms> p95=<ms> solve_p50=<ms>`), then all sessions together
(`all n=<n> p50=<ms> p95=<ms>`). Percentiles are nearest-rank: the value at rank ceil(p/100 * n) of the sorted samples.
"""
import json
import math
import sys


def nearest_rank(values, p):
    ordered = sorted(values)
    return ordered[max(1, math.ceil(p / 100 * len(ordered))) - 1]


def fmt(x):
    return f"{x:g}"


def main(argv):
    if len(argv) != 2:
        print("usage: drag_rtt.py <drag-rtt.jsonl>", file=sys.stderr)
        return 2
    sessions = {}
    with open(argv[1], encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            batch = json.loads(line)
            s = sessions.setdefault(batch["session"], {"ua": batch.get("ua", ""), "rtt": [], "solve": []})
            for x in batch["samples"]:
                s["rtt"].append(x["rtt_ms"])
                s["solve"].append(x["solve_ms"])
    everything = []
    for sid, s in sessions.items():
        if not s["rtt"]:
            continue
        everything += s["rtt"]
        print(f"session={sid} ua={s['ua']} n={len(s['rtt'])} p50={fmt(nearest_rank(s['rtt'], 50))} "
              f"p95={fmt(nearest_rank(s['rtt'], 95))} solve_p50={fmt(nearest_rank(s['solve'], 50))}")
    if everything:
        print(f"all n={len(everything)} p50={fmt(nearest_rank(everything, 50))} p95={fmt(nearest_rank(everything, 95))}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
