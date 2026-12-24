"""Sketch editing operations: fillet, chamfer, polygon, split, offset, slot, mirror and patterns.

Pure geometry on a Sketch (no Qt), so they can be tested headlessly and reused by scripts.
Each raises ValueError with a user-readable message when it can't be done.
"""
from __future__ import annotations

import math

import numpy as np

from .sketch import Sketch, ORIGIN

TOL = 1e-7


def _ang(c, p):
    return math.atan2(p[1] - c[1], p[0] - c[0])


def _ccw_contains(c, p1, p2, p3):
    a1 = _ang(c, p1)
    a2 = (_ang(c, p2) - a1) % (2 * math.pi)
    a3 = (_ang(c, p3) - a1) % (2 * math.pi)
    return a3 < a2


def _users(sk: Sketch, pid):
    return [eid for eid, e in sk.entities.items() if pid in sk.entity_points(eid) and e["type"] != "point"]


# --------------------------------------------------------------------------- fillet

def fillet_corner(sk: Sketch, pid: str, r: float) -> str:
    """Round the corner where exactly two lines meet at point `pid`. Returns the new arc id."""
    if r <= 0:
        raise ValueError("Radius must be positive")
    users = _users(sk, pid)
    lines = [u for u in users if sk.entities[u]["type"] == "line"]
    if len(users) != 2 or len(lines) != 2:
        raise ValueError("Click a corner where two lines meet")
    P = sk.P(pid)
    ends = []
    for lid in lines:
        e = sk.entities[lid]
        other = e["p2"] if e["p1"] == pid else e["p1"]
        ends.append((lid, "p1" if e["p1"] == pid else "p2", sk.P(other)))
    (l1, k1, A), (l2, k2, B) = ends
    la, lb = np.linalg.norm(A - P), np.linalg.norm(B - P)
    if la < TOL or lb < TOL:
        raise ValueError("Lines are too short")
    u1, u2 = (A - P) / la, (B - P) / lb
    phi = math.acos(float(np.clip(u1 @ u2, -1, 1)))
    if phi < 1e-3 or phi > math.pi - 1e-3:
        raise ValueError("The two lines are in line with each other")
    theta = phi / 2
    dist = r / math.tan(theta)
    if dist >= la - 1e-9 or dist >= lb - 1e-9:
        raise ValueError("Radius is too large for these lines")
    T1, T2 = P + u1 * dist, P + u2 * dist
    bis = (u1 + u2) / np.linalg.norm(u1 + u2)
    C = P + bis * (r / math.sin(theta))
    t1, t2, c = sk.add_point(*T1), sk.add_point(*T2), sk.add_point(*C)
    sk.entities[l1][k1] = t1
    sk.entities[l2][k2] = t2
    construction = sk.entities[l1].get("construction", False) and sk.entities[l2].get("construction", False)
    M = C + (P - C) / np.linalg.norm(P - C) * r
    aid = sk.add_arc(c, t1, t2, construction) if _ccw_contains(C, T1, T2, M) else sk.add_arc(c, t2, t1, construction)
    # Keep the old corner as a "virtual sharp": it stays on both lines, and any length
    # dimensions on those lines now measure to it — so a dimensioned shape keeps its size.
    far = {l1: sk.entities[l1]["p2" if k1 == "p1" else "p1"], l2: sk.entities[l2]["p2" if k2 == "p1" else "p1"]}
    for k in sk.constraints:
        if k["type"] in ("distance", "hdistance", "vdistance") and len(k["refs"]) == 1 and k["refs"][0] in far:
            k["refs"] = [far[k["refs"][0]], pid]
    if not any(e["type"] == "point" and e["p"] == pid for e in sk.entities.values()):
        vs = sk.add_point_entity(pid)
        sk.entities[vs]["virtual"] = True
    sk.add_constraint("point_on", pid, l1)
    sk.add_constraint("point_on", pid, l2)
    sk.add_constraint("tangent", aid, l1)
    sk.add_constraint("tangent", aid, l2)
    sk.add_constraint("normal_at", aid, l1, t1)
    sk.add_constraint("normal_at", aid, l2, t2)
    rc = sk.add_constraint("radius", aid, value=r)
    sk.place_dim(rc, M + (M - C) / np.linalg.norm(M - C) * max(r, 1.0) * 1.2)
    sk.solve()
    return aid


def _corner_lines(sk: Sketch, pid: str):
    """The two lines meeting at corner `pid`, each as (line id, key of its end at pid, its other end)."""
    users = _users(sk, pid)
    lines = [u for u in users if sk.entities[u]["type"] == "line"]
    if len(users) != 2 or len(lines) != 2:
        raise ValueError("Click a corner where two lines meet")
    out = []
    for lid in lines:
        e = sk.entities[lid]
        k = "p1" if e["p1"] == pid else "p2"
        out.append((lid, k, sk.P(e["p2" if k == "p1" else "p1"])))
    return out


def chamfer_corner(sk: Sketch, pid: str, d: float) -> str:
    """Cut the corner where exactly two lines meet at `pid` with a straight line, `d` back along each line
    (an equal-distance chamfer). Returns the new line id."""
    if d <= 0:
        raise ValueError("Distance must be positive")
    (l1, k1, A), (l2, k2, B) = _corner_lines(sk, pid)
    P = sk.P(pid)
    la, lb = np.linalg.norm(A - P), np.linalg.norm(B - P)
    if la < TOL or lb < TOL:
        raise ValueError("Lines are too short")
    u1, u2 = (A - P) / la, (B - P) / lb
    if abs(float(u1[0] * u2[1] - u1[1] * u2[0])) < 1e-6:
        raise ValueError("The two lines are in line with each other")
    if d >= la - 1e-9 or d >= lb - 1e-9:
        raise ValueError("Distance is too large for these lines")
    t1, t2 = sk.add_point(*(P + u1 * d)), sk.add_point(*(P + u2 * d))
    sk.entities[l1][k1] = t1
    sk.entities[l2][k2] = t2
    construction = sk.entities[l1].get("construction", False) and sk.entities[l2].get("construction", False)
    cid = sk.add_line(t1, t2, construction)
    # the old corner stays as a "virtual sharp" on both lines (as for a fillet), so length dimensions keep
    # measuring to it; two hidden legs from it, kept equal, carry the one chamfer dimension
    far = {l1: sk.entities[l1]["p2" if k1 == "p1" else "p1"], l2: sk.entities[l2]["p2" if k2 == "p1" else "p1"]}
    for k in sk.constraints:
        if k["type"] in ("distance", "hdistance", "vdistance") and len(k["refs"]) == 1 and k["refs"][0] in far:
            k["refs"] = [far[k["refs"][0]], pid]
    if not any(e["type"] == "point" and e["p"] == pid for e in sk.entities.values()):
        vs = sk.add_point_entity(pid)
        sk.entities[vs]["virtual"] = True
    sk.add_constraint("point_on", pid, l1)
    sk.add_constraint("point_on", pid, l2)
    legs = []
    for t in (t1, t2):
        leg = sk.add_line(pid, t, True)
        sk.entities[leg]["helper"] = True
        legs.append(leg)
    sk.add_constraint("equal", legs[0], legs[1])
    dc = sk.add_constraint("distance", legs[0], value=d)
    M = (sk.P(t1) + sk.P(t2)) / 2
    dc["pos"] = (P + (P - M) * 0.8).tolist() if np.linalg.norm(P - M) > TOL else P.tolist()
    sk.solve()
    return cid


# --------------------------------------------------------------------------- polygon

def _polygon_by_size(sk: Sketch, centre, first_corner_angle: float, size: float, sides: int, inscribed=True,
                     construction=False, centre_pid=None, level=None) -> dict:
    """A regular polygon with `sides` sides about `centre`.

    inscribed: `size` is the radius to the corners (the corners sit on a construction circle).
    Otherwise circumscribed: `size` is the radius to the middle of the sides (the sides touch a construction
    circle), so the circle's diameter is the across-flats size, handy for nut pockets.
    level: "flat" (one side level), "point" (a corner straight up) or None, adds the constraint that keeps it so.
    Returns {"points", "sides", "circle"}: "circle" is the construction circle to dimension."""
    n = int(sides)
    if n < 3:
        raise ValueError("A polygon needs at least 3 sides")
    if size <= TOL:
        raise ValueError("Size must be positive")
    c = np.asarray(centre, float)
    step = 2 * math.pi / n
    R = size if inscribed else size / math.cos(math.pi / n)
    ctr = centre_pid or sk.add_point(*c)
    angs = [first_corner_angle + k * step for k in range(n)]
    pts = [sk.add_point(c[0] + R * math.cos(a), c[1] + R * math.sin(a)) for a in angs]
    edges = [sk.add_line(pts[k], pts[(k + 1) % n], construction) for k in range(n)]
    # regular: corners on a circle and all sides the same length
    outer = sk.add_circle(ctr, R, True)
    for pid in pts:
        sk.add_constraint("point_on", pid, outer)
    for k in range(1, n):
        sk.add_constraint("equal", edges[0], edges[k])
    circle = outer
    if not inscribed:
        sk.entities[outer]["helper"] = True          # only holds the corners; the inner circle is the one shown
        circle = sk.add_circle(ctr, size, True)
        sk.add_constraint("tangent", edges[0], circle)

    def near(a, target):
        return abs((a - target + math.pi) % (2 * math.pi) - math.pi) < 1e-6

    if level == "flat":
        k = next((k for k in range(n) if near(angs[k] + step / 2, math.pi / 2) or near(angs[k] + step / 2, -math.pi / 2)),
                 None)
        if k is not None:
            sk.add_constraint("horizontal", edges[k])
    elif level == "point":
        k = next((k for k in range(n) if near(angs[k], math.pi / 2)), None)
        if k is not None:
            sk.add_constraint("vertical", ctr, pts[k])
    sk.solve()
    return {"points": pts, "sides": edges, "circle": circle}


def polygon_angle(d, sides: int, inscribed=True, snap_deg=4.0):
    """Angle of a polygon's first corner when the mouse is at offset `d` from the centre (on a corner when
    inscribed, on the middle of a side when circumscribed), and whether it snapped level: "flat" (a side
    level), "point" (a corner straight up) or None."""
    step = 360.0 / int(sides)
    deg = math.degrees(math.atan2(d[1], d[0])) - (0.0 if inscribed else step / 2)
    for level, target in (("flat", 90.0 - step / 2), ("point", 90.0)):
        k = (deg - target) % step
        if min(k, step - k) < snap_deg:
            return math.radians(deg - k if k < step / 2 else deg + step - k), level
    return math.radians(deg), None


# --------------------------------------------------------------------------- split

def split(sk: Sketch, eid: str, at) -> list:
    """Split a line or arc in two at the point nearest `at`. The halves share a new end point, stay in line
    (or on the same circle) and keep the original's constraints. Returns [first half, second half]."""
    e = sk.entities.get(eid)
    if e is None or e["type"] not in ("line", "arc"):
        raise ValueError("Split works on lines and arcs")
    at = np.asarray(at, float)
    cons = e.get("construction", False)
    p2 = e["p2"]
    if e["type"] == "line":
        a, b = sk.P(e["p1"]), sk.P(p2)
        d = b - a
        L2 = float(d @ d)
        if L2 < TOL:
            raise ValueError("The line is too short")
        t = float((at - a) @ d) / L2
        if not (1e-3 < t < 1 - 1e-3):
            raise ValueError("Click part-way along the line, not at an end")
        q = sk.add_point(*(a + t * d))
        # constraints that depend on the whole line's length or ends move to a hidden copy of the whole line
        whole = None
        for c in sk.constraints:
            if eid not in c["refs"]:
                continue
            if (c["type"] in ("distance", "hdistance", "vdistance") and c["refs"] == [eid]) or \
                    c["type"] in ("equal", "midpoint"):
                if whole is None:
                    whole = sk.add_line(e["p1"], p2, True)
                    sk.entities[whole]["helper"] = True
                c["refs"] = [whole if r == eid else r for r in c["refs"]]
        e["p2"] = q
        second = sk.add_line(q, p2, cons)
        hv = [c["type"] for c in sk.constraints if c["refs"] == [eid] and c["type"] in ("horizontal", "vertical")]
        for t_ in hv:
            sk.add_constraint(t_, second)
        if not hv:
            sk.add_constraint("parallel", eid, second)
    else:
        C = sk.P(e["c"])
        r = sk.radius(eid)
        a1, a2 = sk.arc_angles(eid)
        span = (a2 - a1) % (2 * math.pi)
        ang = (math.atan2(at[1] - C[1], at[0] - C[0]) - a1) % (2 * math.pi)
        if not (1e-3 < ang < span - 1e-3):
            raise ValueError("Click part-way along the arc, not at an end")
        q = sk.add_point(*(C + r * np.array([math.cos(a1 + ang), math.sin(a1 + ang)])))
        # A snapped midpoint belongs to the original span, not either half.
        # Keep its centre and original endpoints shared with the visible arcs.
        whole = None
        for c in sk.constraints:
            if c["type"] == "arc_midpoint" and c["refs"][1] == eid:
                if whole is None:
                    whole = sk.add_arc(e["c"], e["p1"], p2, True)
                    sk.entities[whole]["helper"] = True
                c["refs"][1] = whole
        e["p2"] = q
        second = sk.add_arc(e["c"], q, p2, cons)
    sk.solve()
    return [eid, second]


# --------------------------------------------------------------------------- tangent arc

def end_direction(sk: Sketch, pid: str):
    """(curve id, direction) of the open curve that ends at point `pid`, the direction pointing on out of the
    curve past that end (the way a tangent arc started there would set off). None if no curve ends there."""
    for eid in _users(sk, pid):
        e = sk.entities[eid]
        ends = _ends(e)
        if not ends or pid not in ends:
            continue
        P = sk.P(pid)
        if e["type"] == "line":
            d = P - sk.P(e["p2"] if e["p1"] == pid else e["p1"])
        elif e["type"] == "arc":
            r = P - sk.P(e["c"])
            ccw = np.array([-r[1], r[0]])            # the way the arc runs, p1 → p2
            d = ccw if pid == e["p2"] else -ccw
        else:                                        # spline, elliptical arc: the last bit of its outline
            pts = sk.polyline(eid, 128)
            if pid == ends[1]:
                d = pts[-1] - pts[-2]
            else:
                d = pts[0] - pts[1]
        n = float(np.linalg.norm(d))
        if n > TOL:
            return eid, d / n
    return None


def tangent_arc(sk: Sketch, start_pid: str, end, end_pid=None, construction=False) -> str:
    """An arc that carries on smoothly (tangent) from the curve ending at `start_pid` and finishes at `end`
    (sketch coords; end_pid: an existing point to finish on). Returns the arc id."""
    found = end_direction(sk, start_pid)
    if found is None:
        raise ValueError("Start a tangent arc from the end of a line or arc")
    src, T = found
    P = sk.P(start_pid)
    Q = sk.P(end_pid) if end_pid else np.asarray(end, float)
    v = Q - P
    nrm = np.array([-T[1], T[0]])
    k = float(v @ nrm)
    if abs(k) < 1e-9 * max(1.0, float(np.linalg.norm(v))) or float(v @ v) < TOL:
        raise ValueError("The end is straight on from the start: use a line")
    r = float(v @ v) / (2 * abs(k))
    side = 1.0 if k > 0 else -1.0
    C = P + side * nrm * r
    c = sk.add_point(*C)
    q = end_pid or sk.add_point(*Q)
    aid = sk.add_arc(c, start_pid, q, construction) if side > 0 else sk.add_arc(c, q, start_pid, construction)
    s = sk.entities[src]
    if s["type"] == "line":
        sk.add_constraint("tangent", aid, src)
        sk.add_constraint("normal_at", aid, src, start_pid)
    elif s["type"] == "arc":
        dd = float(np.linalg.norm(C - sk.P(s["c"])))
        rs = sk.radius(src)
        internal = abs(dd - abs(r - rs)) < abs(dd - (r + rs))
        sk.add_constraint("tangent", aid, src, value=-1.0 if internal else 1.0)
    sk.solve()
    return aid


# --------------------------------------------------------------------------- extend

def _seg_hits(path, poly):
    """Where polyline `path` first crosses polyline `poly`: [(distance along path, point)]."""
    out = []
    path = np.asarray(path, float)
    poly = np.asarray(poly, float)
    if len(path) < 2 or len(poly) < 2:
        return out
    run = 0.0
    for i in range(len(path) - 1):
        a, d = path[i], path[i + 1] - path[i]
        L = float(np.linalg.norm(d))
        if L < 1e-15:
            continue
        c = poly[:-1]
        f = poly[1:] - c
        den = d[0] * f[:, 1] - d[1] * f[:, 0]
        ok = np.abs(den) > 1e-15
        w = c - a
        t = np.where(ok, (w[:, 0] * f[:, 1] - w[:, 1] * f[:, 0]) / np.where(ok, den, 1), -1)
        s = np.where(ok, (w[:, 0] * d[1] - w[:, 1] * d[0]) / np.where(ok, den, 1), -1)
        hit = ok & (t > 1e-9) & (t <= 1 + 1e-12) & (s >= -1e-9) & (s <= 1 + 1e-9)
        for tt in t[hit]:
            out.append((run + tt * L, a + tt * d))
        run += L
    return out


def _span(sk: Sketch) -> float:
    pts = np.array(list(sk.points.values()), float)
    return max(float(np.ptp(pts, axis=0).max()) if len(pts) > 1 else 0.0, 10.0)


def _extend_to_next(sk: Sketch, eid: str, at) -> str:
    """Lengthen a line (straight on) or an arc (round its circle) from the end nearer `at` until it meets the
    next curve; the new end stays on that curve. Returns the id of the end point moved."""
    e = sk.entities.get(eid)
    if e is None or e["type"] not in ("line", "arc"):
        raise ValueError("Extend works on lines and arcs")
    at = np.asarray(at, float)
    end = "p1" if np.linalg.norm(sk.P(e["p1"]) - at) < np.linalg.norm(sk.P(e["p2"]) - at) else "p2"
    E = sk.P(e[end])
    if e["type"] == "line":
        other = sk.P(e["p2" if end == "p1" else "p1"])
        d = E - other
        d = d / max(float(np.linalg.norm(d)), 1e-12)
        path = np.array([E, E + d * _span(sk) * 20])
    else:
        C = sk.P(e["c"])
        r = sk.radius(eid)
        a0 = math.atan2(E[1] - C[1], E[0] - C[0])
        a1, a2 = sk.arc_angles(eid)
        room = 2 * math.pi - (a2 - a1)               # round to the arc's other end, no further
        sgn = 1.0 if end == "p2" else -1.0           # p2 carries on anticlockwise, p1 clockwise
        a = a0 + sgn * np.linspace(0, room, 720)
        path = C + r * np.c_[np.cos(a), np.sin(a)]
    best = None
    for oid, o in sk.entities.items():
        if oid == eid or o["type"] in ("point", "text", "image") or o.get("helper"):
            continue
        for dist, q in _seg_hits(path, sk.polyline(oid, 256)):
            if dist > 1e-7 and (best is None or dist < best[0]):
                best = (dist, q, oid)
    if best is None:
        raise ValueError("Nothing for it to reach: extend runs straight on (or round the arc) to the next curve")
    _, q, target = best
    old = e[end]
    if old == ORIGIN or len(_users(sk, old)) > 1:
        e[end] = sk.add_point(*q)                   # the end is shared: give this curve its own end
    else:
        sk.points[old] = [float(q[0]), float(q[1])]
    if sk.entities[target]["type"] in ("line", "circle", "arc", "ellipse", "ellipse_arc"):
        sk.add_constraint("point_on", e[end], target)
    sk.solve()
    return e[end]


# --------------------------------------------------------------------------- transform

def transform(sk: Sketch, ids, dx: float, dy: float, angle_deg: float = 0.0, centre=(0.0, 0.0), copy=False):
    """Move (and turn by `angle_deg` about `centre`) the selected geometry, or with copy=True a copy of it,
    keeping the copy's shape constraints. Returns the ids of the geometry moved / made."""
    ents = [i for i in _geometry(sk, ids)]
    c = np.asarray(centre, float)
    a = math.radians(angle_deg)
    R = np.array([[math.cos(a), -math.sin(a)], [math.sin(a), math.cos(a)]])
    off = np.array([float(dx), float(dy)])

    def T(p):
        return c + R @ (np.asarray(p, float) - c) + off
    if copy:
        cons = SHAPE_CONS_LIN if abs(angle_deg) < 1e-12 else SHAPE_CONS_ROT
        _, emap = _copy(sk, ents, T, copy_cons=cons)
        sk.solve()
        return list(emap.values())
    pts = {p for i in ents for p in sk.entity_points(i)} - {ORIGIN}
    weights = {}
    for p in pts:
        sk.points[p] = T(sk.P(p)).tolist()
        weights[(p, 0)] = weights[(p, 1)] = 1e3
    for i in ents:
        if sk.entities[i]["type"] == "text":
            sk.entities[i]["angle"] = float(sk.entities[i].get("angle", 0.0)) + angle_deg
    sk.solve(weights=weights)
    return ents


# --------------------------------------------------------------------------- conic

def conic_weight(rho: float) -> float:
    """The middle weight of a conic drawn as a rational quadratic: rho < 0.5 ellipse, 0.5 parabola,
    > 0.5 hyperbola (as in other CAD programs)."""
    if not (0.0 < rho < 1.0):
        raise ValueError("Rho must be between 0 and 1")
    return rho / (1.0 - rho)


def conic(sk: Sketch, a, b, shoulder, rho: float, construction=False, a_pid=None, b_pid=None) -> str:
    """A conic from a to b, tangent at both ends to the lines towards the shoulder point."""
    w = conic_weight(rho)
    pa = a_pid or sk.add_point(*a)
    pb = b_pid or sk.add_point(*b)
    ps = sk.add_point(*shoulder)
    if np.linalg.norm(sk.P(pa) - sk.P(pb)) < TOL:
        raise ValueError("The ends are in the same place")
    eid = sk.add_spline([pa, ps, pb], False, construction)
    sk.entities[eid]["poles"] = True
    sk.entities[eid]["weights"] = [1.0, w, 1.0]
    sk.entities[eid]["rho"] = float(rho)
    sk.solve()
    return eid


# --------------------------------------------------------------------------- offset

def _ends(e, splines=True):
    """(start, end) point ids of an open curve: a line, arc or open spline; None for anything else."""
    if e["type"] in ("line", "arc", "ellipse_arc"):
        return e["p1"], e["p2"]
    if splines and e["type"] == "spline" and not e.get("closed") and len(e.get("pts", [])) >= 2:
        return e["pts"][0], e["pts"][-1]
    return None


def _chain(sk: Sketch, eid: str, splines=False):
    """Ordered list of (eid, forward) for the chain of connected lines/arcs (and open splines, with
    splines=True) containing eid."""
    ents = {k: dict(e, p1=_ends(e, splines)[0], p2=_ends(e, splines)[1]) if _ends(e, splines) else e
            for k, e in sk.entities.items()}
    adj = {}
    for k, e in ents.items():
        if _ends(sk.entities[k], splines):
            for p in (e["p1"], e["p2"]):
                adj.setdefault(p, []).append(k)
    chain = [(eid, True)]
    seen = {eid}
    closed = False
    cur, fwd = eid, True
    while True:
        e = ents[cur]
        end = e["p2"] if fwd else e["p1"]
        nb = [x for x in adj.get(end, []) if x != cur]
        if len(adj.get(end, [])) != 2 or not nb:
            break
        nxt = nb[0]
        if nxt == eid:
            closed = True
            break
        if nxt in seen:
            break
        seen.add(nxt)
        nf = ents[nxt]["p1"] == end
        chain.append((nxt, nf))
        cur, fwd = nxt, nf
    if not closed:
        cur = eid
        while True:
            start = ents[cur]["p1"] if chain[0][1] else ents[cur]["p2"]
            nb = [x for x in adj.get(start, []) if x != cur]
            if len(adj.get(start, [])) != 2 or not nb or nb[0] in seen:
                break
            prv = nb[0]
            seen.add(prv)
            pf = ents[prv]["p2"] == start
            chain.insert(0, (prv, pf))
            cur = prv
    return chain, closed


def _left_normal(v):
    n = np.array([-v[1], v[0]])
    return n / max(np.linalg.norm(n), 1e-12)


def _intersections(c1, c2):
    """Intersections of two curves given as ('line', P, D) or ('circle', C, r)."""
    if c1[0] == "line" and c2[0] == "line":
        P, D = c1[1], c1[2]
        Q, E = c2[1], c2[2]
        den = D[0] * E[1] - D[1] * E[0]
        if abs(den) < 1e-12:
            return []
        w = Q - P
        t = (w[0] * E[1] - w[1] * E[0]) / den
        return [P + t * D]
    if c1[0] == "circle" and c2[0] == "line":
        c1, c2 = c2, c1
    if c1[0] == "line" and c2[0] == "circle":
        P, D = c1[1], c1[2] / np.linalg.norm(c1[2])
        C, r = c2[1], c2[2]
        f = P - C
        b = f @ D
        disc = b * b - (f @ f - r * r)
        if disc < -1e-9:
            return []
        s = math.sqrt(max(disc, 0))
        return [P + (-b - s) * D, P + (-b + s) * D]
    C1, r1, C2, r2 = c1[1], c1[2], c2[1], c2[2]
    d = np.linalg.norm(C2 - C1)
    if d < 1e-12 or d > r1 + r2 + 1e-9 or d < abs(r1 - r2) - 1e-9:
        return []
    a = (r1 * r1 - r2 * r2 + d * d) / (2 * d)
    h = math.sqrt(max(r1 * r1 - a * a, 0))
    m = C1 + a * (C2 - C1) / d
    perp = np.array([-(C2 - C1)[1], (C2 - C1)[0]]) / d
    return [m + h * perp, m - h * perp]


def _offset_dimension(sk: Sketch, pairs, dist: float, first=None):
    """The one `offset` dimension that holds every (new, source) pair `dist` apart, on the side each new entity
    was just placed. The pair of `first` (a source id) leads, so the dimension is drawn there."""
    pairs = sorted(pairs, key=lambda p: p[1] != first)
    refs, signs = [], []
    for new, src in pairs:
        es = sk.entities[src]
        if es["type"] == "line":
            a, b = sk.P(es["p1"]), sk.P(es["p2"])
            d, w = b - a, sk.P(sk.entities[new]["p1"]) - a
            side = d[0] * w[1] - d[1] * w[0]
        else:
            side = sk.radius(new) - sk.radius(src)
        refs += [new, src]
        signs.append(1.0 if side >= 0 else -1.0)
    c = sk.add_constraint("offset", *refs, value=abs(dist))
    c["signs"] = signs
    return c


_OFFSET_TOO_LARGE = "Offset is too large for this shape"


def _offset_side(sk: Sketch, chain, closed: bool, s: float):
    """Where the copy of `chain` lands when each segment moves `s` to its left (pure: nothing is added to the
    sketch). Returns (items, joints). Raises ValueError when an arc radius is not positive or a line would reverse."""
    items = []
    for k, fwd in chain:
        e = sk.entities[k]
        if e["type"] == "line":
            S, E = (sk.P(e["p1"]), sk.P(e["p2"])) if fwd else (sk.P(e["p2"]), sk.P(e["p1"]))
            n = _left_normal(E - S)
            items.append({"eid": k, "fwd": fwd, "type": "line", "S": S + s * n, "E": E + s * n,
                          "curve": ("line", S + s * n, E - S)})
        else:
            C = sk.P(e["c"])
            r = sk.radius(k)
            r2 = r - s if fwd else r + s
            if r2 <= TOL:
                raise ValueError(_OFFSET_TOO_LARGE)
            S, E = (sk.P(e["p1"]), sk.P(e["p2"])) if fwd else (sk.P(e["p2"]), sk.P(e["p1"]))
            items.append({"eid": k, "fwd": fwd, "type": "arc", "C": e["c"],
                          "S": C + (S - C) / np.linalg.norm(S - C) * r2,
                          "E": C + (E - C) / np.linalg.norm(E - C) * r2,
                          "curve": ("circle", C, r2)})
    n = len(items)
    joints = []          # new vertex positions; joint i is between item i-1 and item i
    for i in range(n):
        if i == 0 and not closed:
            joints.append(items[0]["S"])
            continue
        a, b = items[i - 1], items[i]
        guess = (a["E"] + b["S"]) / 2
        if np.linalg.norm(a["E"] - b["S"]) < 1e-6:
            joints.append(guess)
            continue
        cand = _intersections(a["curve"], b["curve"])
        joints.append(min(cand, key=lambda p: np.linalg.norm(p - guess)) if cand else guess)
    if not closed:
        joints.append(items[-1]["E"])
    for i, it in enumerate(items):
        if it["type"] == "line":
            a = joints[i]
            b = joints[(i + 1) % len(joints)] if closed else joints[i + 1]
            e = sk.entities[it["eid"]]
            src = sk.P(e["p2"]) - sk.P(e["p1"])
            if not it["fwd"]:
                src = -src
            if (b - a) @ src <= TOL * max(np.linalg.norm(src), 1.0):      # reversed or collapsed to a point
                raise ValueError(_OFFSET_TOO_LARGE)
    return items, joints


def _offset_build(sk: Sketch, items, joints, closed: bool, cons: bool):
    """Add one side's points and entities to the sketch. Returns (new ids, point ids)."""
    pids = [sk.add_point(*p) for p in joints]
    new = []
    for i, it in enumerate(items):
        a = pids[i]
        b = pids[(i + 1) % len(pids)] if closed else pids[i + 1]
        if it["type"] == "line":
            lid = sk.add_line(a, b, cons)
            sk.add_constraint("parallel", lid, it["eid"])
            new.append(lid)
        else:
            new.append(sk.add_arc(it["C"], a, b, cons) if it["fwd"] else sk.add_arc(it["C"], b, a, cons))
    return new, pids


def offset(sk: Sketch, eid: str, dist: float, both: bool = False, caps=None):
    """Offset the chain containing `eid`. Positive distance = outward for closed chains. The copy is held by one
    `offset` dimension of |dist|, so it follows its source and the gap can be edited.

    both=True also offsets to the other side, with the same dimension driving both. caps="round" on an open chain
    then closes the two copies with a half-disc round each end (arcs centred on the source end points, tangent
    to the copies) and makes the source chain construction, so the result is one region. A closed chain or a
    circle gives two loops and no caps. Raises ValueError when the offset is too large for the shape."""
    if abs(dist) < TOL:
        raise ValueError("Offset distance can't be zero")
    if caps not in (None, "none", "round"):
        raise ValueError("Caps must be 'none' or 'round'")
    e0 = sk.entities.get(eid)
    if e0 is None or e0["type"] in ("point", "spline", "ellipse", "ellipse_arc", "text", "image"):
        raise ValueError("Offset works on lines, arcs and circles")
    cons = e0.get("construction", False)
    if e0["type"] == "circle":
        radii = [e0["r"] + dist] + ([e0["r"] - dist] if both else [])
        if min(radii) <= TOL:
            raise ValueError(_OFFSET_TOO_LARGE)
        new = [sk.add_circle(e0["c"], r, cons) for r in radii]
        _offset_dimension(sk, [(n, eid) for n in new], dist)
        sk.solve()
        return new
    chain, closed = _chain(sk, eid)
    # orientation: positive offset = outward on a closed chain
    s = dist
    if closed:
        pts = []
        for k, fwd in chain:
            pl = sk.polyline(k, 32)
            pts.extend(pl if fwd else pl[::-1])
        pts = np.array(pts)
        area = 0.5 * np.sum(pts[:, 0] * np.roll(pts[:, 1], -1) - np.roll(pts[:, 0], -1) * pts[:, 1])
        s = -dist if area > 0 else dist          # CCW: outward is to the right
    sides = [_offset_side(sk, chain, closed, s)]
    if both:
        sides.append(_offset_side(sk, chain, closed, -s))      # validated before anything is added
    new, pairs, ends = [], [], []
    for items, joints in sides:
        ids, pids = _offset_build(sk, items, joints, closed, cons)
        new += ids
        pairs += [(k, it["eid"]) for k, it in zip(ids, items)]
        ends.append((ids, pids))
    if both and caps == "round" and not closed:
        (ids_p, pids_p), (ids_m, pids_m) = ends
        first, last = chain[0], chain[-1]
        e_first, e_last = sk.entities[first[0]], sk.entities[last[0]]
        c_start = e_first["p1"] if first[1] else e_first["p2"]
        c_end = e_last["p2"] if last[1] else e_last["p1"]
        # CCW arcs, as slot() draws them: the end cap runs minus -> plus round the front, the start cap plus -> minus
        cap_end = sk.add_arc(c_end, pids_m[-1], pids_p[-1], cons)
        cap_start = sk.add_arc(c_start, pids_p[0], pids_m[0], cons)
        for cap, a, b in ((cap_start, ids_p[0], ids_m[0]), (cap_end, ids_p[-1], ids_m[-1])):
            sk.add_constraint("tangent", cap, a)
            if sk.entities[a]["type"] == "arc":      # arc-to-arc tangency needs its internal/external sign
                d = np.linalg.norm(sk.P(sk.entities[cap]["c"]) - sk.P(sk.entities[a]["c"]))
                sk.constraints[-1]["value"] = -1.0 if d < max(sk.radius(cap), sk.radius(a)) else 1.0
            sk.add_constraint("tangent", cap, b)
            if sk.entities[b]["type"] == "arc":
                d = np.linalg.norm(sk.P(sk.entities[cap]["c"]) - sk.P(sk.entities[b]["c"]))
                sk.constraints[-1]["value"] = -1.0 if d < max(sk.radius(cap), sk.radius(b)) else 1.0
        for k, _fwd in chain:
            sk.entities[k]["construction"] = True
        new += [cap_start, cap_end]
    _offset_dimension(sk, pairs, dist, first=eid)
    sk.solve()
    return new


# --------------------------------------------------------------------------- slot

def slot(sk: Sketch, a, b, width: float, construction=False, a_pid=None, b_pid=None):
    """Straight slot between centre points a and b (sketch coords). Returns the new entity ids."""
    a, b = np.asarray(a, float), np.asarray(b, float)
    L = np.linalg.norm(b - a)
    if L < TOL:
        raise ValueError("Slot ends are in the same place")
    if width <= 0:
        raise ValueError("Width must be positive")
    w = width / 2
    d = (b - a) / L
    n = np.array([-d[1], d[0]])
    A = a_pid or sk.add_point(*a)
    B = b_pid or sk.add_point(*b)
    pa_l, pb_l = sk.add_point(*(a + n * w)), sk.add_point(*(b + n * w))
    pb_r, pa_r = sk.add_point(*(b - n * w)), sk.add_point(*(a - n * w))
    top = sk.add_line(pa_l, pb_l, construction)
    bot = sk.add_line(pb_r, pa_r, construction)
    end_b = sk.add_arc(B, pb_r, pb_l, construction)
    end_a = sk.add_arc(A, pa_l, pa_r, construction)
    centre = sk.add_line(A, B, True)
    for arc in (end_a, end_b):
        sk.add_constraint("tangent", arc, top)
        sk.add_constraint("tangent", arc, bot)
    sk.add_constraint("equal", end_a, end_b)
    rc = sk.add_constraint("radius", end_b, value=w)
    sk.place_dim(rc, b + d * w * 1.6 + n * w * 0.6)
    sk.solve()
    return [top, bot, end_a, end_b, centre]


# --------------------------------------------------------------------------- polygon

POLYGON_MIN_SIDES, POLYGON_MAX_SIDES = 3, 30


def _polygon_by_corner(sk: Sketch, centre, corner, sides: int, mode: str = "inscribed", construction=False,
                      centre_pid=None):
    """Regular polygon about `centre` (sketch coords). Returns (line ids, construction circle id).

    mode "inscribed": `corner` is a vertex; every vertex is point_on the circle through it.
    mode "circumscribed": `corner` is where the circle meets the first side's mid-point; the circle
    (radius = |corner - centre|) is tangent to every side; a second construction circle through the corners
    keeps the polygon regular.
    One point per corner, shared by the two lines that meet there, so the region closes. Inscribed: n
    point_on plus n-1 `equal` constraints. The circle's centre point is `centre_pid` when given."""
    if mode not in ("inscribed", "circumscribed"):
        raise ValueError("Polygon mode must be inscribed or circumscribed")
    if isinstance(sides, bool) or int(sides) != sides:
        raise ValueError("Sides must be a whole number")
    sides = int(sides)
    if not POLYGON_MIN_SIDES <= sides <= POLYGON_MAX_SIDES:
        raise ValueError(f"Polygon needs {POLYGON_MIN_SIDES} to {POLYGON_MAX_SIDES} sides")
    c = np.asarray(centre, float)
    v = np.asarray(corner, float) - c
    r = float(np.linalg.norm(v))
    if r < TOL:
        raise ValueError("Polygon corner is at the centre")
    a0 = math.atan2(v[1], v[0])
    step = 2 * math.pi / sides
    if mode == "inscribed":
        ang, R = [a0 + k * step for k in range(sides)], r
    else:
        ang, R = [a0 - step / 2 + k * step for k in range(sides)], r / math.cos(step / 2)
    C = centre_pid or sk.add_point(*c)
    circ = sk.add_circle(C, r, True)
    pids = [sk.add_point(*(c + R * np.array([math.cos(a), math.sin(a)]))) for a in ang]
    lines = [sk.add_line(pids[i], pids[(i + 1) % sides], construction) for i in range(sides)]
    outer = circ
    if mode == "circumscribed":
        # tangent sides + equal sides leave a free shape for even n (a rhombus-like family), so the corners
        # also sit on a second construction circle about the same centre; that fixes the polygon as regular
        outer = sk.add_circle(C, R, True)
    for i in range(sides):
        if mode == "circumscribed":
            sk.add_constraint("tangent", lines[i], circ)
        sk.add_constraint("point_on", pids[i], outer)
        if i and mode == "inscribed":
            sk.add_constraint("equal", lines[i - 1], lines[i])
    sk.solve()
    return lines, circ


# --------------------------------------------------------------------------- drawing tools
# The Qt-free body of the sketcher's rectangle, centre rectangle, circle and three-point / centre arc tools.
# Each takes picks: a position (sketch coords), or (position, src) where src says which point the pick is:
# None to make a new one, a point id to reuse, or a callable returning a point id (the desktop's snapping, which
# is called at the moment the point is needed so point ids come out in the order the tools always made them).

def _pick(p):
    if isinstance(p, tuple) and len(p) == 2 and not np.isscalar(p[0]) and not isinstance(p[0], float):
        return np.asarray(p[0], float), p[1]
    return np.asarray(p, float), None


def _pid(sk: Sketch, uv, src):
    if src is None:
        return sk.add_point(*uv)
    return src() if callable(src) else src


def circumcenter(a, b, c):
    """Centre of the circle through three points, or None when they are in line."""
    a, b, c = map(np.asarray, (a, b, c))
    d = 2 * (a[0] * (b[1] - c[1]) + b[0] * (c[1] - a[1]) + c[0] * (a[1] - b[1]))
    if abs(d) < 1e-12:
        return None
    ux = ((a @ a) * (b[1] - c[1]) + (b @ b) * (c[1] - a[1]) + (c @ c) * (a[1] - b[1])) / d
    uy = ((a @ a) * (c[0] - b[0]) + (b @ b) * (a[0] - c[0]) + (c @ c) * (b[0] - a[0])) / d
    return np.array([ux, uy])


def _four_lines(sk: Sketch, a, b, c, d, construction):
    l1 = sk.add_line(a, b, construction)
    l2 = sk.add_line(b, c, construction)
    l3 = sk.add_line(c, d, construction)
    l4 = sk.add_line(d, a, construction)
    sk.add_constraint("horizontal", l1)
    sk.add_constraint("horizontal", l3)
    sk.add_constraint("vertical", l2)
    sk.add_constraint("vertical", l4)
    return [l1, l2, l3, l4]


def rect(sk: Sketch, corner, opposite, construction=False):
    """Axis-aligned rectangle between two opposite corners: four lines, two horizontal and two vertical.
    Returns the line ids, from the first corner round to it."""
    (u0, s0), (u1, s1) = _pick(corner), _pick(opposite)
    if np.linalg.norm(u1 - u0) < TOL:
        raise ValueError("Rectangle corners are in the same place")
    a = _pid(sk, u0, s0)
    c = _pid(sk, u1, s1)
    b = sk.add_point(u1[0], u0[1])
    d = sk.add_point(u0[0], u1[1])
    return _four_lines(sk, a, b, c, d, construction)


def center_rect(sk: Sketch, centre, corner, construction=False):
    """Rectangle about `centre` through `corner`. As rect, plus a construction diagonal marked helper with the
    centre as its midpoint, so the centre stays in the middle when a side is dragged. Returns the four line
    ids and then the diagonal's."""
    (u0, s0), (u1, s1) = _pick(centre), _pick(corner)
    if np.linalg.norm(u1 - u0) < TOL:
        raise ValueError("Rectangle corner is at the centre")
    ctr = _pid(sk, u0, s0)
    half = u1 - u0
    a = sk.add_point(*(u0 - half))
    c = _pid(sk, u1, s1)
    b = sk.add_point(u0[0] + half[0], u0[1] - half[1])
    d = sk.add_point(u0[0] - half[0], u0[1] + half[1])
    lines = _four_lines(sk, a, b, c, d, construction)
    diag = sk.add_line(a, c, True)
    sk.entities[diag]["helper"] = True
    sk.add_constraint("midpoint", ctr, diag)
    return lines + [diag]


def circle(sk: Sketch, centre, radius: float, construction=False) -> str:
    """Circle about `centre`. Returns its id."""
    u0, s0 = _pick(centre)
    if radius < 1e-6:
        raise ValueError("Radius is too small")
    return sk.add_circle(_pid(sk, u0, s0), radius, construction)


def arc3(sk: Sketch, start, end, through, construction=False) -> str:
    """Arc between two end picks passing through a third (the order the tool is clicked in). The centre is the
    circumcentre; the ends are swapped when the counter-clockwise arc start-end would miss `through` (a clockwise
    pick). The third pick is kept as a real point, point_on the arc, so the arc stays defined by its three points.
    Returns the arc id."""
    (p1, s1), (p2, s2), (p3, s3) = _pick(start), _pick(end), _pick(through)
    ctr = circumcenter(p1, p2, p3)
    if ctr is None:
        raise ValueError("The three points are in line")
    if not _ccw_contains(ctr, p1, p2, p3):
        p1, s1, p2, s2 = p2, s2, p1, s1
    c = sk.add_point(*ctr)
    a = _pid(sk, p1, s1)
    b = _pid(sk, p2, s2)
    aid = sk.add_arc(c, a, b, construction)
    m = _pid(sk, p3, s3)
    if m not in (a, b, c):
        sk.add_constraint("point_on", m, aid)
        if m not in sk.points or not any(m in sk.entity_points(e) for e in sk.entities):
            sk.add_point_entity(m)
    return aid


def arc_center(sk: Sketch, centre, start, end, sweep: float = 1.0, construction=False) -> str:
    """Arc about `centre` from `start`; `end` only gives the direction of the arc's far end (it is moved onto
    the circle through `start` unless it is an existing point). sweep < 0: the pen went clockwise, so the ends
    swap. Returns the arc id."""
    (cu, cs), (p1, s1), (p2, s2) = _pick(centre), _pick(start), _pick(end)
    r = float(np.linalg.norm(p1 - cu))
    if r < 1e-9:
        raise ValueError("Arc radius is too small")
    v = p2 - cu
    if np.linalg.norm(v) > 1e-9:
        p2 = cu + v / np.linalg.norm(v) * r
    c = _pid(sk, cu, cs)
    a = _pid(sk, p1, s1)
    b = _pid(sk, p2, s2)
    if sweep < 0:
        a, b = b, a
    return sk.add_arc(c, a, b, construction)


# --------------------------------------------------------------------------- extend

def _crossings_along(sk: Sketch, oid, a, d):
    """Parameters t where entity `oid` crosses the infinite line a + t*d, only where the crossing lies on
    the entity itself (a line's own span, an arc's own sweep; a whole circle)."""
    o = sk.entities[oid]
    out = []
    if o["type"] == "line":
        c, e = sk.P(o["p1"]), sk.P(o["p2"])
        f = e - c
        den = d[0] * f[1] - d[1] * f[0]
        if abs(den) < 1e-12:
            return out
        w = c - a
        t = (w[0] * f[1] - w[1] * f[0]) / den
        s = (w[0] * d[1] - w[1] * d[0]) / den
        if -1e-9 <= s <= 1 + 1e-9:
            out.append(t)
    elif o["type"] in ("circle", "arc"):
        c = sk.P(o["c"])
        r = sk.radius(oid)
        f = a - c
        A, B, C = d @ d, 2 * f @ d, f @ f - r * r
        disc = B * B - 4 * A * C
        if disc < 0 or A < 1e-12:
            return out
        for sgn in (-1, 1):
            t = (-B + sgn * math.sqrt(disc)) / (2 * A)
            if o["type"] == "arc":
                a1, a2 = sk.arc_angles(oid)
                pt = a + t * d
                ang = math.atan2(pt[1] - c[1], pt[0] - c[0])
                while ang < a1 - 1e-9:
                    ang += 2 * math.pi
                if ang > a2 + 1e-9:
                    continue
            out.append(t)
    elif o["type"] == "ellipse":
        c, major, r = sk.ellipse_axes(oid)
        ra = float(np.linalg.norm(major))
        if ra < 1e-12 or r < 1e-12:
            return out
        ex = major / ra
        ey = np.array([-ex[1], ex[0]])
        f = a - c
        # in the ellipse's own axes, scaled so it is the unit circle
        p0 = np.array([f @ ex / ra, f @ ey / r])
        dd = np.array([d @ ex / ra, d @ ey / r])
        A, B, C = dd @ dd, 2 * p0 @ dd, p0 @ p0 - 1.0
        disc = B * B - 4 * A * C
        if disc < 0 or A < 1e-12:
            return out
        for sgn in (-1, 1):
            out.append((-B + sgn * math.sqrt(disc)) / (2 * A))
    elif o["type"] == "spline":
        S = sk.polyline(oid)                          # the sampled curve the solver holds points to
        for c, e in zip(S[:-1], S[1:]):
            f = e - c
            den = d[0] * f[1] - d[1] * f[0]
            if abs(den) < 1e-12:
                continue
            w = c - a
            s = (w[0] * d[1] - w[1] * d[0]) / den
            if -1e-9 <= s <= 1 + 1e-9:
                out.append((w[0] * f[1] - w[1] * f[0]) / den)
    return out


def _extend_line_end(sk: Sketch, lid: str, end: str):
    """Lengthen one end of line `lid` ("p1" or "p2") along its own direction to the nearest crossing with
    another line, circle, arc, ellipse or spline. The end point moves there and gets a point_on constraint to that curve.
    Returns {"point", "target", "from", "to"}, or None (sk untouched) when nothing lies beyond the end.
    Raises ValueError (sk untouched) when the end point is shared with other geometry, or when the
    constraints already on the line, such as a length dimension, would not let the end move."""
    e = sk.entities.get(lid)
    if e is None or e["type"] != "line":
        raise ValueError("Extend works on a line")
    if end not in ("p1", "p2"):
        raise ValueError("end must be p1 or p2")
    pid = e[end]
    a, b = sk.P(e["p1"]), sk.P(e["p2"])
    d = b - a
    L = float(np.linalg.norm(d))
    if L < TOL:
        raise ValueError("That line has no length")
    beyond = []                                       # (distance beyond the end, entity id)
    for oid, o in sk.entities.items():
        if oid == lid or o["type"] == "point":
            continue
        for t in _crossings_along(sk, oid, a, d):
            if end == "p2" and (t - 1) * L > 1e-6:
                beyond.append((t, oid))
            elif end == "p1" and -t * L > 1e-6:
                beyond.append((-t, oid))
    if not beyond:
        return None
    best, oid = min(beyond, key=lambda x: x[0])
    t = best if end == "p2" else -best
    if any(o != lid and pid in sk.entity_points(o) for o in sk.entities):
        raise ValueError("Can't extend: that end is shared with other geometry")
    work = sk.copy()
    old = [float(v) for v in work.points[pid]]
    new = a + t * d
    work.points[pid] = [float(new[0]), float(new[1])]
    work.add_constraint("point_on", pid, oid)
    ok = work.solve()
    moved = np.linalg.norm(work.P(pid) - new)
    drift = max((np.linalg.norm(work.P(q) - sk.P(q)) for q in sk.points if q != pid), default=0.0)
    if not ok or moved > 1e-6 or drift > 1e-6:
        raise ValueError("Can't extend: a dimension or constraint on this line holds its length")
    sk.points, sk.constraints, sk.status = work.points, work.constraints, work.status
    return {"point": pid, "target": oid, "from": old, "to": [float(v) for v in work.P(pid)]}


# --------------------------------------------------------------------------- mirror & patterns

def _geometry(sk: Sketch, ids):
    ents = [i for i in ids if i in sk.entities]
    if not ents:
        raise ValueError("Select the sketch geometry first")
    return ents


def _copy(sk: Sketch, ents, transform, keep=frozenset(), orient_flip=False, copy_cons=(), known=None,
          src: Sketch | None = None):
    """Copy entities with transform(uv)->uv. Points in `keep` map to themselves; points in `known` map to the copy
    already made of them (so a copy joins up with an earlier copy at a shared end). With `src`, the entities (and
    the constraints copied with them) are `src`'s, copied into `sk` (a paste from another sketch, #145)."""
    known = known or {}
    S = sk if src is None else src
    pmap = {}

    def P(pid):
        if pid in keep:
            return pid
        if pid in known and known[pid] in sk.points:
            return known[pid]
        if pid not in pmap:
            pmap[pid] = sk.add_point(*transform(S.P(pid)))
        return pmap[pid]

    emap = {}
    for eid in ents:
        e = S.entities[eid]
        c = e.get("construction", False)
        t = e["type"]
        if t == "line":
            emap[eid] = sk.add_line(P(e["p1"]), P(e["p2"]), c)
        elif t == "circle":
            emap[eid] = sk.add_circle(P(e["c"]), e["r"], c)
        elif t == "arc":
            p1, p2 = P(e["p1"]), P(e["p2"])
            emap[eid] = sk.add_arc(P(e["c"]), p2, p1, c) if orient_flip else sk.add_arc(P(e["c"]), p1, p2, c)
        elif t == "point":
            emap[eid] = sk.add_point_entity(P(e["p"]))
        elif t == "spline":
            emap[eid] = sk.add_spline([P(q) for q in e["pts"]], e.get("closed", False), c)
            for k in ("poles", "weights"):
                if k in e:
                    sk.entities[emap[eid]][k] = list(e[k]) if k == "weights" else e[k]
        elif t == "ellipse":
            emap[eid] = sk.add_ellipse(P(e["c"]), P(e["a"]), e["r"], c)
        elif t == "ellipse_arc":
            p1, p2 = P(e["p1"]), P(e["p2"])
            if orient_flip:
                p1, p2 = p2, p1
            emap[eid] = sk.add_ellipse_arc(P(e["c"]), P(e["a"]), e["r"], p1, p2, c)
        elif t == "image":
            p1, p2 = P(e["p1"]), P(e["p2"])
            emap[eid] = sk.add_image(p1, p2, e["data"], e.get("aspect", 1.0))
        elif t == "text":
            # text keeps reading left to right: it moves and turns with the copy but is never mirrored
            o = np.asarray(S.P(e["p"]), float)
            d = np.asarray(transform(o + np.array([1.0, 0.0])), float) - np.asarray(transform(o), float)
            turn = 0.0 if orient_flip else math.degrees(math.atan2(d[1], d[0]))
            vals = {k: e[k] for k in ("text", "size", "font", "bold", "italic") if k in e}
            emap[eid] = sk.add_text(P(e["p"]), angle=e.get("angle", 0.0) + turn, **vals)
    if copy_cons:
        allmap = {**pmap, **emap}
        inside = set(ents) | set(pmap)
        for k in list(S.constraints):
            if k["type"] in copy_cons and all(r in inside or r in keep for r in k["refs"]) \
                    and any(r in inside for r in k["refs"]):
                c2 = sk.add_constraint(k["type"], *[allmap.get(r, r) for r in k["refs"]], value=k.get("value"))
                if k.get("expr"):
                    c2["expr"] = k["expr"]
                if k.get("sides"):
                    c2["sides"] = list(k["sides"])          # (an angle's corner, #138)
    return pmap, emap


def copy_for_clipboard(sk: Sketch, ids):
    """What Ctrl+C keeps of a sketch's selected geometry (#145): a snapshot of the sketch, the entities picked, and
    the middle of what they span (the point that follows the mouse when pasted). None if nothing is picked."""
    ents = [i for i in ids if i in sk.entities]
    if not ents:
        return None
    pts = np.array([sk.P(p) for i in ents for p in sk.entity_points(i)], float)
    if not len(pts):
        return None
    mid = (pts.min(axis=0) + pts.max(axis=0)) / 2
    return {"sketch": sk.to_dict(), "ents": ents, "anchor": [float(mid[0]), float(mid[1])]}


def paste(sk: Sketch, clip, at) -> list:
    """Ctrl+V: a copy of the clipboard's geometry in `sk`, its middle at `at` (u, v), with the constraints and
    dimensions between its own pieces (not those tying it to anything else). Returns the new entity ids."""
    src = Sketch.from_dict(clip["sketch"])
    ents = [e for e in clip["ents"] if e in src.entities]
    if not ents:
        return []
    off = np.asarray(at, float) - np.asarray(clip["anchor"], float)
    _pm, emap = _copy(sk, ents, lambda q: np.asarray(q, float) + off, copy_cons=PASTE_CONS, src=src)
    return list(emap.values())


SHAPE_CONS_ROT = ("coincident", "point_on", "parallel", "perpendicular", "equal", "tangent", "concentric", "midpoint", "arc_midpoint")
SHAPE_CONS_LIN = SHAPE_CONS_ROT + ("horizontal", "vertical")
# what a paste keeps between its own pieces: their shape, and their sizes
PASTE_CONS = SHAPE_CONS_LIN + ("distance", "hdistance", "vdistance", "radius", "diameter", "angle")


def mirror(sk: Sketch, ids, axis_line: str):
    """Mirror selected geometry about a line, linked with symmetric constraints."""
    ents = [i for i in _geometry(sk, ids) if i != axis_line]
    ax = sk.entities.get(axis_line)
    if ax is None or ax["type"] != "line":
        raise ValueError("Pick a line to mirror about")
    A, B = sk.P(ax["p1"]), sk.P(ax["p2"])
    d = (B - A) / max(np.linalg.norm(B - A), 1e-12)

    def refl(p):
        v = p - A
        return A + 2 * (v @ d) * d - v

    pts = {p for e in ents for p in sk.entity_points(e)}
    on_axis = {p for p in pts if abs((sk.P(p) - A)[0] * d[1] - (sk.P(p) - A)[1] * d[0]) < 1e-7}
    # a point that already has a mirror image about this line (an earlier mirror, picked one entity at a time)
    # reuses it, so mirrored chains stay joined
    known = {}
    for c in sk.constraints:
        r = c.get("refs", ())
        if c["type"] == "symmetric" and len(r) == 3 and r[2] == axis_line:
            known.setdefault(r[0], r[1])
            known.setdefault(r[1], r[0])
    pmap, emap = _copy(sk, ents, refl, keep=frozenset(on_axis), orient_flip=True, known=known)
    for old, new in pmap.items():
        sk.add_constraint("symmetric", old, new, axis_line)
    for old, new in emap.items():
        if sk.entities[new]["type"] == "circle":
            sk.add_constraint("equal", old, new)
    sk.solve()
    return list(emap.values())


def linear_pattern(sk: Sketch, ids, direction, count: int, spacing: float, direction2=None, count2: int = 1,
                   spacing2: float = 0.0, along=None, along2=None):
    """Copies along a direction; with a second direction, a grid (every step one way with every step the other).

    The pattern stays live: a construction line from the first selected item's first point gives the direction
    and the step (its length is dimensioned), and every copied point is held one step further along it by a
    "pattern" constraint. Turn or re-dimension the line — or delete its dimension and dimension between two
    copies instead — and every copy follows; the counts can be changed later (set_pattern_counts).
    along / along2: a sketch line the direction was taken from (the pattern line is kept parallel to it)."""
    ents = _geometry(sk, ids)
    count, count2 = int(count), int(count2)
    if count < 1 or count2 < 1:
        raise ValueError("Count must be at least 1")
    if count * count2 < 2:
        raise ValueError("Count must be at least 2")
    pat = {"source": list(ents), "count": count, "count2": 1}
    line = _pattern_line(sk, ents, direction, spacing, along)
    if direction2 is not None:
        line2 = _pattern_line(sk, ents, direction2, spacing2, along2)
        sk.entities[line2]["pattern_of"] = line
        pat.update(line2=line2, count2=count2)
    sk.entities[line]["pattern"] = pat
    new = _build_pattern(sk, line)
    sk.solve()
    return new


def _pattern_line(sk: Sketch, ents, direction, spacing, along=None):
    """The construction line that drives one direction of a pattern: from the first point of the first item,
    one step long, its length dimensioned."""
    d = np.asarray(direction, float)
    d = d / max(np.linalg.norm(d), 1e-12)
    if abs(float(spacing)) < 1e-9:
        raise ValueError("Spacing can't be zero")
    anchor = sk.entity_points(ents[0])[0]
    line = sk.add_line(anchor, sk.add_point(*(sk.P(anchor) + d * float(spacing))), construction=True)
    sk.add_constraint("distance", line, value=abs(float(spacing)))
    if along in sk.entities and sk.entities[along]["type"] == "line":
        sk.add_constraint("parallel", line, along)
    return line


def pattern_lines(sk: Sketch):
    """{line id: pattern} for every live sketch pattern (keyed by its first construction line; a circular one has
    "kind": "circular")."""
    return {k: e["pattern"] for k, e in sk.entities.items() if e["type"] == "line" and isinstance(e.get("pattern"), dict)}


def _build_pattern(sk: Sketch, line):
    """Make a pattern's copies from its source as it is now, each point tied to its original."""
    pat = sk.entities[line]["pattern"]
    src = [e for e in pat["source"] if e in sk.entities]
    if not src:
        pat["copies"] = []
        return []
    if pat.get("kind") == "circular":
        return _build_circular(sk, line, src)
    line2 = pat.get("line2") if pat.get("line2") in sk.entities else None
    n1, n2 = int(pat.get("count", 1)), int(pat.get("count2", 1)) if line2 else 1

    def step(lid):
        e = sk.entities[lid]
        return sk.P(e["p2"]) - sk.P(e["p1"])
    v1 = step(line)
    v2 = step(line2) if line2 else np.zeros(2)
    lines = [line] + ([line2] if line2 else [])
    new = []
    for j in range(n2):
        for i in range(n1):
            if not (i or j):
                continue
            off = v1 * i + v2 * j
            pmap, emap = _copy(sk, src, lambda p, off=off: p + off)
            for old, cp in pmap.items():
                sk.add_constraint("pattern", old, cp, *lines, value=[i, j])
            for old, cp in emap.items():
                if sk.entities[cp]["type"] in ("circle", "ellipse", "ellipse_arc"):
                    sk.add_constraint("equal", old, cp)        # the radius isn't a point: keep it the same
            new += list(emap.values())
    pat["copies"] = new
    return new


def _build_circular(sk: Sketch, line, src):
    pat = sk.entities[line]["pattern"]
    line2 = pat.get("line2")
    if line2 not in sk.entities:
        pat["copies"] = []
        return []
    th = _pattern_step(sk, line)
    c = sk.P(sk.entities[line]["p1"])
    new = []
    for i in range(1, int(pat.get("count", 1))):
        a = th * i
        R = np.array([[math.cos(a), -math.sin(a)], [math.sin(a), math.cos(a)]])
        pmap, emap = _copy(sk, src, lambda p, R=R: c + R @ (p - c))
        for old, cp in pmap.items():
            sk.add_constraint("cpattern", old, cp, line, line2, value=[i])
        for old, cp in emap.items():
            if sk.entities[cp]["type"] in ("circle", "ellipse", "ellipse_arc"):
                sk.add_constraint("equal", old, cp)        # the radius isn't a point: keep it the same
        new += list(emap.values())
    pat["copies"] = new
    return new


def set_pattern_counts(sk: Sketch, line, count=None, count2=None):
    """Change how many copies a live sketch pattern has (1 in a direction drops that direction's copies; a circular
    pattern keeps the angle it spans).
    The old copies are replaced by new ones made from the source as it is now."""
    e = sk.entities.get(line)
    if e is None or not isinstance(e.get("pattern"), dict):
        raise ValueError("That isn't a sketch pattern")
    pat = e["pattern"]
    n1 = int(pat.get("count", 1) if count is None else count)
    n2 = int(pat.get("count2", 1) if count2 is None else count2)
    if n1 < 1 or n2 < 1:
        raise ValueError("Count must be at least 1")
    old = [c for c in pat.get("copies", []) if c in sk.entities]
    if old:
        sk.delete(old)
    if pat.get("kind") == "circular":
        _set_circular_count(sk, line, n1)
    pat.update(count=n1, count2=n2)
    new = _build_pattern(sk, line)
    sk.solve()
    return new


def circular_pattern(sk: Sketch, ids, centre, count: int, total_angle: float = 360.0, centre_point=None):
    """Copies turned about a centre: `count` in all, spread over `total_angle` degrees (360: all the way round,
    evenly; negative: clockwise).

    The pattern stays live, like a linear one: two construction lines run from the centre — the first to the first
    selected item, the second one step further round — with an angle dimension between them, and every copied point
    is held its number of steps round from the point it was copied from by a "cpattern" constraint. Change the angle
    (or move the centre, or the items) and every copy follows; the count can be changed later (set_pattern_counts).
    centre_point: the sketch point at the centre, if one was picked (the pattern then follows it)."""
    ents = _geometry(sk, ids)
    count = int(count)
    if count < 2:
        raise ValueError("Count must be at least 2")
    c = np.asarray(centre, float)
    full = abs(abs(float(total_angle)) - 360) < 1e-9
    step = math.radians(float(total_angle)) / (count if full else count - 1)
    if abs(math.sin(step)) < 1e-9 and math.cos(step) > 0:
        raise ValueError("The copies would all lie on top of each other — use a different angle")
    if centre_point not in sk.points:
        centre_point = next((k for k, q in sk.points.items() if np.linalg.norm(np.asarray(q, float) - c) < 1e-9),
                            None) or sk.add_point(*c)
    c = np.asarray(sk.P(centre_point), float)
    pts = [q for e in ents for q in sk.entity_points(e)]
    anchor = next((q for q in pts if np.linalg.norm(sk.P(q) - c) > 1e-6), None)
    if anchor is None:
        raise ValueError("Pick a centre away from the items to pattern")
    line = sk.add_line(centre_point, anchor, construction=True)
    R = np.array([[math.cos(step), -math.sin(step)], [math.sin(step), math.cos(step)]])
    line2 = sk.add_line(centre_point, sk.add_point(*(c + R @ (sk.P(anchor) - c))), construction=True)
    sk.add_constraint("equal", line, line2)
    sk.add_constraint("angle", line, line2, value=math.degrees(abs(math.atan2(math.sin(step), math.cos(step)))))
    sk.entities[line2]["pattern_of"] = line
    sk.entities[line]["pattern"] = {"kind": "circular", "source": list(ents), "count": count, "full": full,
                                    "line2": line2, "centre": centre_point}
    new = _build_pattern(sk, line)
    sk.solve()
    return new


def _pattern_step(sk: Sketch, line):
    """A circular pattern's step: the signed turn (radians) from its first construction line to its second."""
    pat = sk.entities[line]["pattern"]
    e1, e2 = sk.entities[line], sk.entities[pat["line2"]]
    u = sk.P(e1["p2"]) - sk.P(e1["p1"])
    w = sk.P(e2["p2"]) - sk.P(e2["p1"])
    return math.atan2(u[0] * w[1] - u[1] * w[0], u @ w)


def _set_circular_count(sk: Sketch, line, n):
    """A circular pattern's new count, keeping the angle it spans (all the way round stays all the way round)."""
    pat = sk.entities[line]["pattern"]
    old_n = int(pat.get("count", 2))
    full = bool(pat.get("full"))
    th = _pattern_step(sk, line)
    if n >= 2 and old_n >= 2:
        total = th * (old_n if full else old_n - 1)
        th2 = total / (n if full else n - 1)
        if abs(math.sin(th2)) < 1e-9 and math.cos(th2) > 0:
            raise ValueError("The copies would all lie on top of each other")
        e1, e2 = sk.entities[line], sk.entities[pat["line2"]]
        c = sk.P(e1["p1"])
        u = sk.P(e1["p2"]) - c
        R = np.array([[math.cos(th2), -math.sin(th2)], [math.sin(th2), math.cos(th2)]])
        sk.points[e2["p2"]] = list(map(float, c + R @ u))
        for k in sk.constraints:
            if k["type"] == "angle" and set(k["refs"]) == {line, pat["line2"]}:
                k["value"] = math.degrees(abs(math.atan2(math.sin(th2), math.cos(th2))))
                k.pop("expr", None)


def extent_along(sk: Sketch, ids, d):
    d = np.asarray(d, float) / max(np.linalg.norm(d), 1e-12)
    vals = []
    for eid in ids:
        if eid in sk.entities:
            vals += [float(p @ d) for p in sk.polyline(eid, 24)]
    return (max(vals) - min(vals)) if vals else 0.0


def pattern_direction(sk: Sketch, ids, line: str, uv):
    """The direction of a linear pattern: the picked line's p2 - p1, turned towards the side `uv` was clicked on
    (away from the middle of the selection), not the way the line happened to be drawn."""
    e = sk.entities[line]
    d = sk.P(e["p2"]) - sk.P(e["p1"])
    pts = np.vstack([o for i in ids for o in sk.polylines(i, 16)])
    if d @ (np.asarray(uv, float) - pts.mean(axis=0)) < 0:
        d = -d
    return d


def pattern_spacing(sk: Sketch, ids, d, floor: float):
    """The spacing a linear pattern opens with: 1.25 times the selection's extent along `d`, at least `floor`."""
    return round(max(extent_along(sk, ids, d) * 1.25, floor), 3)


# --------------------------------------------------------------------------- used (projected) model edges
# The Qt-free half of the sketcher's Use tool (I7.1). The desktop's Sketcher and the engine's `project_edge`
# request both go through these, so an edge is brought into a sketch the same way in both.

def is_fixed(sk: Sketch, pid) -> bool:
    return any(c["type"] == "fix" and c["refs"][0] == pid for c in sk.constraints)


def used_line(sk: Sketch, a, b):
    """The line already projected into the sketch from a part edge running a-b (both ends fixed there), or None."""
    a, b = np.asarray(a, float), np.asarray(b, float)
    tol = 1e-6 * max(1.0, float(np.linalg.norm(b - a)))
    for eid, e in sk.entities.items():
        if e["type"] != "line":
            continue
        p, q = sk.P(e["p1"]), sk.P(e["p2"])
        same = (np.linalg.norm(p - a) < tol and np.linalg.norm(q - b) < tol) or \
               (np.linalg.norm(p - b) < tol and np.linalg.norm(q - a) < tol)
        if same and is_fixed(sk, e["p1"]) and is_fixed(sk, e["p2"]):
            return eid
    return None


def used_circle(sk: Sketch, c, r):
    """The circle already projected from a part edge of centre c and radius r (centre fixed), or None."""
    for eid, e in sk.entities.items():
        if e["type"] == "circle" and abs(sk.radius(eid) - r) < 1e-6 * max(1.0, r) \
                and np.linalg.norm(sk.P(e["c"]) - np.asarray(c, float)) < 1e-6 * max(1.0, r) \
                and is_fixed(sk, e["c"]):
            return eid
    return None


def add_used_line(sk: Sketch, a, b, cons) -> str:
    pa, pb = sk.add_point(*a), sk.add_point(*b)
    eid = sk.add_line(pa, pb, cons)
    sk.add_constraint("fix", pa, value=[float(v) for v in a])
    sk.add_constraint("fix", pb, value=[float(v) for v in b])
    return eid


def edge_src(state, pid, edge, shape):
    """The reference a used edge stores so it follows the part (features.refresh_used_edges), or None when
    the edge has no element name in the model before this sketch (`state`, None when unknown). It is kept only
    when that name finds this same edge there: an edge of a later feature, or of a part with no names, stays
    a frozen copy."""
    if state is None:
        return None
    from . import features as F          # OCP: loaded only when an edge is used, so this module stays numpy-only
    from . import kernel as K
    try:
        ref = F.make_ref(pid, edge, "edge", shape, state.named(pid))
        if not ref.get("name"):
            return None
        _, found = F.resolve(state, ref, "edge")
        a, b = K.edge_info(found), K.edge_info(edge)
    except (K.KernelError, KeyError):
        return None
    tol = 1e-6 * max(1.0, float(a.get("len", 1.0)))
    if a.get("type") != b.get("type") or abs(a["len"] - b["len"]) > tol \
            or float(np.linalg.norm(np.asarray(a["c"], float) - np.asarray(b["c"], float))) > tol:
        return None
    return ref


def add_projected_edge(sk: Sketch, got, cons):
    """Add what `features.project_edge` returned (`got`, not None and not "curve") to the sketch as fixed
    geometry. Returns (entity or point id, reused), `reused` being the id of the entity already projected from
    the same edge (nothing is added then) or None."""
    kind = got[0]
    reused = None
    if kind == "circle":
        c, r = got[1], got[2]
        reused = used_circle(sk, c, r)
        if reused is not None:
            out = reused
        else:
            pc = sk.add_point(*c)
            sk.add_constraint("fix", pc, value=c.tolist())
            out = sk.add_circle(pc, r, cons)
            sk.add_constraint("radius", out, value=r)
    elif kind == "arc":
        c = got[1]                                         # partial circular edge: an arc
        pc = sk.add_point(*c)
        sk.add_constraint("fix", pc, value=c.tolist())
        a, b = sk.add_point(*got[2]), sk.add_point(*got[3])
        out = sk.add_arc(pc, a, b, cons)
        for p_ in (a, b):
            sk.add_constraint("fix", p_, value=list(sk.P(p_)))
    elif kind == "point":
        a = got[1]
        out = sk.add_point(*a)                             # the edge points straight at you: a point
        sk.add_constraint("fix", out, value=a.tolist())
    else:
        a, b = got[1], got[2]                              # a line between the outline's two extreme points
        reused = used_line(sk, a, b)
        out = reused or add_used_line(sk, a, b, cons)
    return out, reused


# --------------------------------------------------------------------------- constraint tools (I7.5)
# One mapping from a constraint tool and the picked items to constraints, used by the desktop's Sketcher and by the
# sketch session of `freeshape serve`. A client sends the tool and the picks; it never copies these rules.

_CURVES = ("circle", "arc")

# Which selections each tool takes, as the kinds of the picked items, in any order: "point", "line", "circle",
# "arc"; "curve" stands for circle or arc, and a trailing "+" for one or more of that kind. Read off the branches of
# constraints_for. Where the old card text and the code differed, the code is followed:
#   horizontal / vertical also take several lines (each made so); concentric also takes a point with a curve and two
#   points; there is no point_on tool (coincident makes it); symmetric also takes three lines (the third is the axis) and a circle with an arc; fix takes any items.
FITS = {
    "coincident": [("point", "point"), ("point", "line"), ("point", "curve"), ("curve", "curve")],
    "horizontal": [("line+",), ("point", "point")],
    "vertical": [("line+",), ("point", "point")],
    "parallel": [("line", "line")],
    "perpendicular": [("line", "line")],
    "tangent": [("line", "curve"), ("curve", "curve")],
    "equal": [("line", "line"), ("curve", "curve")],
    "midpoint": [("point", "line")],
    "concentric": [("curve", "curve"), ("point", "curve"), ("point", "point")],
    "symmetric": [("point", "point", "line"), ("curve", "curve", "line"), ("line", "line", "line")],
    "fix": [("any+",)],
    "normal": [("line", "curve")],
}
FIT_TOOLS = tuple(FITS)


def sketch_etype(sk: Sketch, i):
    """The kind of item `i`: "point" (a point or a point entity), an entity's type, or None."""
    if i in sk.points:
        return "point"
    if i in sk.entities:
        return sk.entities[i]["type"]
    return None


def _as_point(sk: Sketch, i):
    if i in sk.entities and sk.entities[i]["type"] == "point":
        return sk.entities[i]["p"]
    return i


def _shape_fits(kinds, row):
    """Does the multiset of `kinds` match `row` (see FITS)?"""
    kinds = list(kinds)
    if len(row) == 1 and row[0].endswith("+"):
        base = row[0][:-1]
        return bool(kinds) and all(base == "any" or k == base or (base == "curve" and k in _CURVES) for k in kinds)
    if len(kinds) != len(row):
        return False
    rest = list(kinds)
    for want in sorted(row, key=lambda w: w == "curve"):          # exact kinds first, then "curve"
        for k in rest:
            if k == want or (want == "curve" and k in _CURVES):
                rest.remove(k)
                break
        else:
            return False
    return True


def constraints_for(sk: Sketch, tool: str, picks) -> list:
    """What the constraint `tool` makes of the picked items (point ids, entity ids), as a list of
    (type, refs, value) to give to `apply_constraints`; empty when the picks do not fit the tool. Pure: `sk` is
    only read. `picks` are already resolved to points and entities (the desktop resolves a picked constraint to
    its point first), without repeats. The rules:
      coincident   two points; a point and a line or curve is point_on; two curves are concentric
      tangent      line and curve; two curves carry value 1 (external) or -1 (internal, centre distance < a radius)
      fix          every point of the item at its place (not the origin), and a circle's radius
      normal       point_on of the curve's centre on the line, flagged "normal" by `apply_constraints`
      symmetric    the axis is the third pick (else the last line); two curves also become equal"""
    picks = list(picks)
    types = [sketch_etype(sk, p) for p in picks]
    curves = _CURVES
    made = []
    if tool == "fix" and picks:
        for p, t in zip(picks, types):
            if t is None:
                continue
            for pid in ([_as_point(sk, p)] if t == "point" else sk.entity_points(p)):
                if pid != ORIGIN:
                    made.append(("fix", [pid], list(sk.points[pid])))
            if p in sk.entities and sk.entities[p]["type"] == "circle":
                made.append(("radius", [p], sk.entities[p]["r"]))
    elif tool in ("horizontal", "vertical") and picks and all(t == "line" for t in types):
        for p in picks:                        # one or several lines: each one made horizontal / vertical
            made.append((tool, [p], None))
    elif len(picks) == 2:
        a, b = picks
        ta, tb = types
        if tool == "coincident":
            if ta == "point" and tb == "point":
                made.append(("coincident", [_as_point(sk, a), _as_point(sk, b)], None))
            elif ta == "point" and tb in ("line",) + curves:
                made.append(("point_on", [_as_point(sk, a), b], None))
            elif tb == "point" and ta in ("line",) + curves:
                made.append(("point_on", [_as_point(sk, b), a], None))
            elif ta in curves and tb in curves:
                made.append(("concentric", [a, b], None))
        elif tool in ("horizontal", "vertical") and ta == "point" and tb == "point":
            made.append((tool, [_as_point(sk, a), _as_point(sk, b)], None))
        elif tool in ("parallel", "perpendicular") and ta == "line" and tb == "line":
            made.append((tool, [a, b], None))
        elif tool == "equal" and ((ta == tb == "line") or (ta in curves and tb in curves)):
            made.append(("equal", [a, b], None))
        elif tool == "concentric" and ta in curves + ("point",) and tb in curves + ("point",):
            made.append(("concentric", [a if ta in curves else _as_point(sk, a),
                                        b if tb in curves else _as_point(sk, b)], None))
        elif tool == "midpoint":
            if ta == "point" and tb == "line":
                made.append(("midpoint", [_as_point(sk, a), b], None))
            elif tb == "point" and ta == "line":
                made.append(("midpoint", [_as_point(sk, b), a], None))
        elif tool == "tangent":
            if (ta == "line" and tb in curves) or (tb == "line" and ta in curves) or (ta in curves and tb in curves):
                val = None
                if ta in curves and tb in curves:
                    d = np.linalg.norm(sk.P(sk.entities[a]["c"]) - sk.P(sk.entities[b]["c"]))
                    internal = d < max(sk.radius(a), sk.radius(b))
                    val = -1.0 if internal else 1.0
                if tb == "line":
                    a, b = b, a                 # stored line first, so the solver always takes it
                made.append(("tangent", [a, b], val))
    if tool == "normal" and len(picks) == 2:
        a, b = picks
        ta, tb = types
        if ta == "line" and tb in curves:
            a, b = b, a
        elif not (tb == "line" and ta in curves):
            a = None
        if a is not None:
            # point-on-line residual on the curve's centre, flagged so the badge reads "normal"
            made.append(("point_on", [sk.entities[a]["c"], b], None))
    if tool == "symmetric" and len(picks) == 3:
        lines_ = [p for p, t in zip(picks, types) if t == "line"]
        axis = picks[2] if types[2] == "line" else (lines_[-1] if lines_ else None)
        others = [(p, t) for p, t in zip(picks, types) if p != axis]
        if axis and len(others) == 2:
            (a, ta), (b, tb) = others
            if ta == "point" and tb == "point":
                made.append(("symmetric", [_as_point(sk, a), _as_point(sk, b), axis], None))
            elif ta in curves and tb in curves:
                made.append(("symmetric", [sk.entities[a]["c"], sk.entities[b]["c"], axis], None))
                made.append(("equal", [a, b], None))
            elif ta == "line" and tb == "line":
                ea, eb = sk.entities[a], sk.entities[b]
                A0, A1 = sk.P(sk.entities[axis]["p1"]), sk.P(sk.entities[axis]["p2"])
                d = (A1 - A0) / max(np.linalg.norm(A1 - A0), 1e-12)
                refl = lambda q: A0 + 2 * ((q - A0) @ d) * d - (q - A0)
                straight = np.linalg.norm(refl(sk.P(ea["p1"])) - sk.P(eb["p1"]))
                crossed = np.linalg.norm(refl(sk.P(ea["p1"])) - sk.P(eb["p2"]))
                q1, q2 = (eb["p1"], eb["p2"]) if straight <= crossed else (eb["p2"], eb["p1"])
                made.append(("symmetric", [ea["p1"], q1, axis], None))
                made.append(("symmetric", [ea["p2"], q2, axis], None))
    return made


def fits(sk: Sketch, selection) -> list:
    """The constraint tools (FIT_TOOLS order) that take this selection: its shape is a row of FITS and
    `constraints_for` makes something of it."""
    sel = list(dict.fromkeys(selection))
    kinds = [sketch_etype(sk, p) for p in sel]
    if not sel or None in kinds:
        return []
    return [t for t, rows in FITS.items()
            if any(_shape_fits(kinds, r) for r in rows) and constraints_for(sk, t, sel)]


def _hv_pair(sk: Sketch, refs):
    """The two points a horizontal / vertical constraint lines up (from a line, or two points), unordered."""
    if len(refs) == 1 and refs[0] in sk.entities and sk.entities[refs[0]].get("type") == "line":
        e = sk.entities[refs[0]]
        return frozenset((e["p1"], e["p2"]))
    return frozenset(refs[:2])


def _swing_to(sk: Sketch, pair, t):
    """Turn two points about their midpoint so they line up horizontally / vertically, keeping their distance.
    Without this a vertical line made horizontal is squashed to a dot (the smallest move that satisfies the
    solver), instead of being turned."""
    a, b = sorted(pair)
    if ORIGIN in (a, b) or a not in sk.points or b not in sk.points:
        return
    A, B = sk.P(a), sk.P(b)
    d = B - A
    L = float(np.linalg.norm(d))
    along = abs(d[0]) if t == "horizontal" else abs(d[1])
    across = abs(d[1]) if t == "horizontal" else abs(d[0])
    if L < 1e-9 or along >= across:
        return                              # already more that way than the other: the solver just nudges it
    m = (A + B) / 2
    sgn = 1.0 if (d[1] if t == "horizontal" else d[0]) >= 0 else -1.0
    half = np.array([sgn * L / 2, 0.0]) if t == "horizontal" else np.array([0.0, sgn * L / 2])
    sk.points[a] = (m - half).tolist()
    sk.points[b] = (m + half).tolist()


def apply_constraints(sk: Sketch, tool: str, made) -> list:
    """Add what `constraints_for` returned to `sk` (the caller solves). A line can't be both horizontal and
    vertical: one replaces the other, and asking again for what it already is changes nothing. Returns the new
    constraint dicts."""
    out = []
    for t, refs, val in made:
        if t in ("horizontal", "vertical"):
            pair = _hv_pair(sk, refs)
            other = "vertical" if t == "horizontal" else "horizontal"
            if any(c["type"] == t and _hv_pair(sk, c["refs"]) == pair for c in sk.constraints):
                continue
            sk.constraints = [c for c in sk.constraints
                              if not (c["type"] == other and _hv_pair(sk, c["refs"]) == pair)]
            _swing_to(sk, pair, t)
        c = sk.add_constraint(t, *refs, value=val)
        if tool == "normal":
            c["normal"] = True
        out.append(c)
    return out


def new_relations(sk: Sketch, made) -> list:
    """`made` (from `constraints_for`) without the relations `sk` already holds: a pair has at most one relation of
    each kind (Sketch.find_constraint). Empty when every one is already there. The desktop and the served sketch
    session both filter with this."""
    return [m for m in made if sk.find_constraint(m[0], m[1]) is None]


def unmet(sk: Sketch, ids) -> set:
    """Which of the constraints `ids` the last solve of `sk` did not meet: the ones it reports bad (they fight what
    is there) and the ones it skipped (no equation for that pair). A new constraint in this set is rolled back."""
    st = sk.status or {}
    return set(ids) & (set(st.get("bad", ())) | set(st.get("skipped", ())))


# --------------------------------------------------------------------------- dimensions and trim (I7.6)
# Moved out of the desktop's Sketcher (_dim_spec, _trim); the desktop and the sketch session of `freeshape serve` both
# call these.

def _cross2(a, b):
    return float(a[0] * b[1] - a[1] * b[0])


def _pt_line_dist(p, a, b):
    d = b - a
    n = np.linalg.norm(d)
    if n < 1e-12:
        return float(np.linalg.norm(p - a))
    return float(abs(d[0] * (p - a)[1] - d[1] * (p - a)[0]) / n)


def _intersections_with_line(sk, oid, a, b):
    """Parameters t in [0,1] along segment a->b where entity oid crosses it."""
    o = sk.entities[oid]
    d = b - a
    out = []
    if o["type"] == "line":
        c, e = sk.P(o["p1"]), sk.P(o["p2"])
        f = e - c
        den = d[0] * f[1] - d[1] * f[0]
        if abs(den) < 1e-12:
            return out
        w = c - a
        t = (w[0] * f[1] - w[1] * f[0]) / den
        s = (w[0] * d[1] - w[1] * d[0]) / den
        if -1e-9 <= s <= 1 + 1e-9:
            out.append(t)
    elif o["type"] in ("circle", "arc"):
        c = sk.P(o["c"])
        r = sk.radius(oid)
        f = a - c
        A = d @ d
        B = 2 * f @ d
        C = f @ f - r * r
        disc = B * B - 4 * A * C
        if disc < 0 or A < 1e-12:
            return out
        for sgn in (-1, 1):
            t = (-B + sgn * math.sqrt(disc)) / (2 * A)
            pt = a + t * d
            if o["type"] == "arc":
                a1, a2 = sk.arc_angles(oid)
                ang = math.atan2(pt[1] - c[1], pt[0] - c[0])
                while ang < a1:
                    ang += 2 * math.pi
                if ang > a2:
                    continue
            out.append(t)
    return out


def _dim_options(sk: Sketch, a, b, pos):
    """(the kind the picks take by themselves, {kind: (refs, current value)} of every kind they can take, in the order
    a chooser lists them), or None when the picks take no dimension. See dim_spec."""
    def etype(i):
        if i in sk.points:
            return "point"
        if i in sk.entities:
            t = sk.entities[i]["type"]
            return "point" if t == "point" else t
        return None

    def as_point(i):
        if i in sk.entities and sk.entities[i]["type"] == "point":
            return sk.entities[i]["p"]
        return i

    ta = etype(a)
    tb = etype(b) if b else None
    if b is None:
        if ta == "line":
            e = sk.entities[a]
            return "distance", {"distance": ([a], float(np.linalg.norm(sk.P(e["p2"]) - sk.P(e["p1"]))))}
        if ta == "circle":
            return "diameter", {"diameter": ([a], 2 * sk.radius(a))}
        if ta in ("arc", "ellipse", "ellipse_arc"):    # an ellipse: half its width; the length is set with its dashed axis line
            return "radius", {"radius": ([a], sk.radius(a))}
        return None

    def ptof(i, t):
        if t == "point":
            return as_point(i)
        if t in ("circle", "arc", "ellipse", "ellipse_arc"):
            return sk.entities[i]["c"]
        if t == "text":
            return sk.entities[i]["p"]          # where the text starts
        return None
    if ta == "line" and tb == "line":
        e1, e2 = sk.entities[a], sk.entities[b]
        d1 = sk.P(e1["p2"]) - sk.P(e1["p1"])
        d2 = sk.P(e2["p2"]) - sk.P(e2["p1"])
        cr = abs(_cross2(d1 / np.linalg.norm(d1), d2 / np.linalg.norm(d2)))
        la, lb = sk.P(e1["p1"]), sk.P(e1["p2"])
        if cr < 1e-3:
            return "distance", {"distance": ([e2["p1"], a], _pt_line_dist(sk.P(e2["p1"]), la, lb))}
        dt = (d1 @ d2) / (np.linalg.norm(d1) * np.linalg.norm(d2))
        # not parallel, a distance is still that of one end of the second line from the first line: the end that is
        # farther from it (its first end when they are equally far), so two lines that share a corner measure the
        # free end, never 0. No parallel constraint is added: the other end stays free.
        q1, q2 = _pt_line_dist(sk.P(e2["p1"]), la, lb), _pt_line_dist(sk.P(e2["p2"]), la, lb)
        far, val = (e2["p2"], q2) if q2 > q1 + 1e-9 else (e2["p1"], q1)
        return "angle", {"angle": ([a, b], math.degrees(math.atan2(cr, dt))), "distance": ([far, a], val)}
    if "line" in (ta, tb):
        line, other, to = (a, b, tb) if ta == "line" else (b, a, ta)
        p = ptof(other, to)
        if p is None:
            return None
        e = sk.entities[line]
        return "distance", {"distance": ([p, line], _pt_line_dist(sk.P(p), sk.P(e["p1"]), sk.P(e["p2"])))}
    pa, pb = ptof(a, ta), ptof(b, tb)
    if pa is None or pb is None:
        return None
    A, B = sk.P(pa), sk.P(pb)
    if ta in ("circle", "arc") and tb in ("circle", "arc") and np.linalg.norm(A - B) < 1e-6:
        # two circles or arcs about one centre: the centres are no distance apart, so the dimension is the gap
        # between the curves. It is the offset dimension the Offset tool makes, refs [larger, smaller], which holds
        # radius(larger) - radius(smaller) (its sign is +1 when the constraint has no "signs"). No concentric
        # constraint is added. Equal radii have no larger one: they fall through to the centres' distance.
        ra, rb = sk.radius(a), sk.radius(b)
        if abs(ra - rb) > 1e-6:
            return "offset", {"offset": ([a, b] if ra > rb else [b, a], abs(ra - rb))}
    lo, hi = np.minimum(A, B), np.maximum(A, B)
    ctype = "distance"
    if pos is not None and abs(A[0] - B[0]) > 1e-6 and abs(A[1] - B[1]) > 1e-6:
        if lo[0] <= pos[0] <= hi[0] and not (lo[1] <= pos[1] <= hi[1]):
            ctype = "hdistance"
        elif lo[1] <= pos[1] <= hi[1] and not (lo[0] <= pos[0] <= hi[0]):
            ctype = "vdistance"
    refs = [pa, pb]
    return ctype, {"distance": (refs, np.linalg.norm(A - B)), "hdistance": (refs, abs(A[0] - B[0])),
                   "vdistance": (refs, abs(A[1] - B[1]))}


def dim_kinds(sk: Sketch, a, b):
    """The kinds of dimension the picks `a` and `b` (as dim_spec's) can take, in the order a chooser lists them; []
    when they take none. Two points (or centres): distance, hdistance, vdistance. Two circles or arcs about one centre
    (and not the same size): offset, the gap between them. Two lines: angle, distance; parallel, only distance.
    Anything else: the one kind dim_spec gives."""
    got = _dim_options(sk, a, b, None)
    return list(got[1]) if got else []


def dim_spec(sk: Sketch, a, b, pos, kind=None):
    """(type, refs, current value) of the dimension between picks `a` and `b` (ids of points or entities; `b` None
    for a dimension of one item) with its label at `pos` (u, v) or None, or None when the picks take no dimension.
    Two points far apart in both directions take a horizontal or vertical distance when `pos` lies beside their box.
    Two circles or arcs about one centre take an offset, refs [larger, smaller]: the gap between the two curves.
    `kind` asks for one of dim_kinds(sk, a, b) instead of the kind the picks and `pos` give (None when the picks
    cannot take it): distance, hdistance or vdistance for two points; for two lines that are not parallel, distance
    (refs [point, line]: the end of `b` farther from the line `a`, its first end when equally far, from `a`) instead
    of the angle."""
    got = _dim_options(sk, a, b, pos)
    if got is None:
        return None
    ctype, options = got
    if kind is not None:
        if kind not in options:
            return None
        ctype = kind
    refs, val = options[ctype]
    return ctype, refs, val


def trim(sk: Sketch, eid: str, uv):
    """Trim the entity `eid` at the point `uv` (u, v): a line is cut back to its neighbouring intersections with the
    other lines, circles and arcs, on each side of `uv`, and what is left of it stays as one or two lines (with the
    old end points where they remain); a circle, arc or anything else that is not a line is deleted whole. The
    solve is left to the caller. Returns {"removed": eid, "made": [ids of the lines left]}."""
    e = sk.entities[eid]
    if e["type"] != "line":
        sk.delete([eid])
        return {"removed": eid, "made": []}
    uv = np.asarray(uv, float)
    a, b = sk.P(e["p1"]), sk.P(e["p2"])
    d = b - a
    ts = []
    for oid, o in sk.entities.items():
        if oid == eid or o["type"] == "point":
            continue
        for t in _intersections_with_line(sk, oid, a, b):
            if 1e-6 < t < 1 - 1e-6:
                ts.append(t)
    t_click = float(np.clip(((uv - a) @ d) / max(d @ d, 1e-12), 0, 1))
    lo = max([t for t in ts if t < t_click], default=0.0)
    hi = min([t for t in ts if t > t_click], default=1.0)
    p1, p2 = e["p1"], e["p2"]
    cons = e.get("construction", False)
    sk.delete([eid])
    made = []
    if lo > 1e-6:
        q = sk.add_point(*(a + lo * d))
        if p1 not in sk.points:
            p1 = sk.add_point(*a)
        made.append(sk.add_line(p1, q, cons))
    if hi < 1 - 1e-6:
        q = sk.add_point(*(a + hi * d))
        if p2 not in sk.points:
            p2 = sk.add_point(*b)
        made.append(sk.add_line(q, p2, cons))
    return {"removed": eid, "made": made}


# --------------------------------------------------------------------------- polygon / extend: both forms
# The fork and upstream each added a polygon and an extend with different arguments; both are kept and the call's
# arguments say which is meant.

def polygon(sk: Sketch, centre, *args, **kw):
    """A regular polygon. Two forms:
    polygon(sk, centre, first_corner_angle, size, sides, inscribed=True, construction=False, centre_pid=None,
            level=None) -> {"points", "sides", "circle"}   (upstream: an angle and a size)
    polygon(sk, centre, corner, sides, mode="inscribed", construction=False, centre_pid=None)
            -> (line ids, construction circle id)            (the fork: a corner point)"""
    first = args[0] if args else kw.get("first_corner_angle", kw.get("corner"))
    if "first_corner_angle" in kw or "size" in kw or np.ndim(first) == 0:
        return _polygon_by_size(sk, centre, *args, **kw)
    return _polygon_by_corner(sk, centre, *args, **kw)


def extend(sk: Sketch, eid: str, at):
    """Extend a line or arc. extend(sk, lid, "p1" | "p2") lengthens that end of a line to the nearest crossing and
    returns {"point", "target", "from", "to"} or None (the fork); extend(sk, eid, (u, v)) lengthens a line or an
    arc from the end nearer (u, v) to the next curve and returns the moved end's point id (upstream)."""
    if isinstance(at, str):
        return _extend_line_end(sk, eid, at)
    return _extend_to_next(sk, eid, at)


# --------------------------------------------------------------------------- plain patterns (the server's)
# The browser client's sketch session (freeshape/sketch_session.py, I14.1) makes count - 1 plain copies, with no
# pattern line, dimension or pattern constraints, and accepts a zero or negative spacing. linear_pattern and
# circular_pattern above make upstream's live patterns, which the desktop uses.

def linear_pattern_plain(sk: Sketch, ids, direction, count: int, spacing: float):
    """count - 1 plain copies of `ids`, each `spacing` further along `direction`. Returns the new entity ids."""
    ents = _geometry(sk, ids)
    count = int(count)
    if count < 2:
        raise ValueError("Count must be at least 2")
    d = np.asarray(direction, float)
    d = d / max(np.linalg.norm(d), 1e-12)
    new = []
    for k in range(1, count):
        off = d * spacing * k
        _, emap = _copy(sk, ents, lambda p, off=off: p + off, copy_cons=SHAPE_CONS_LIN)
        new += list(emap.values())
    sk.solve()
    return new


def circular_pattern_plain(sk: Sketch, ids, centre, count: int, total_angle: float = 360.0):
    """count - 1 plain copies of `ids` turned about `centre`, spread over `total_angle` degrees (360: evenly all the
    way round). Returns the new entity ids."""
    ents = _geometry(sk, ids)
    count = int(count)
    if count < 2:
        raise ValueError("Count must be at least 2")
    c = np.asarray(centre, float)
    full = abs(abs(total_angle) - 360) < 1e-9
    step = math.radians(total_angle) / (count if full else count - 1)
    new = []
    for k in range(1, count):
        a = step * k
        R = np.array([[math.cos(a), -math.sin(a)], [math.sin(a), math.cos(a)]])
        _, emap = _copy(sk, ents, lambda p, R=R: c + R @ (p - c), copy_cons=SHAPE_CONS_ROT)
        new += list(emap.values())
    sk.solve()
    return new
