"""Dragging in a sketch, for the browser client (SketchSession.drag_*) and the desktop (Sketcher.mouse_drag). FS-78.

Sketch.solve() looks for any place where the constraints are met. That is wrong for a drag: when the pointer is somewhere
the constraints do not allow, the answer it finds can be on the other side of the sketch or thousands of mm away. A
SketchDrag instead walks along the places where the constraints ARE met, from the last answer:

  1. Linearise the constraints there. What is left free is the null space of their Jacobian.
  2. In it, move the dragged item as near the pointer as it can go. A direction in which some point would have to travel
     more than MAX_LEVER times as far as the dragged item is not used: that is how a sketch used to fly apart.
  3. Use the freedom that does not move the dragged item to keep everything else at its `home`: its place at the press,
     or, for something loose on a line or curve, its place along that line or curve (#77).
  4. Put the constraints right again. When that takes more than a small correction the step was too long to trust (it could
     land on a mirrored solution), so it is shortened.

`home` is measured from the press, so dragging out and back ends where it began.
"""
from __future__ import annotations

import math

import numpy as np

from .sketch import ORIGIN, Sketch

MAX_LEVER = 12.0        # a point may move at most this many times as far as the dragged item
MAX_STEPS = 20          # steps one move may take
MAX_TRIES = 80          # tries one move may make, with the steps that were too long for their linearisation
MAX_CHORD = 5           # corrections on one linearisation
MAX_SETTLE = 3.0        # what is not dragged may settle at most this many times as far as the pointer moved
SETTLES = 3             # steps spent on that once the item is at the pointer
MET = 1e-9              # residual at which the constraints count as met
WAS_MET = 1e-4          # a constraint further off than this at the press already failed: the drag leaves it out
NEAR = 1e-3             # mm from the pointer's place that counts as there
POSITION = ("point_on", "distance", "tangent", "hdistance", "vdistance")


class SketchDrag:
    """One drag of `kind` "point" or "entity" with id `item` in the solved Sketch `sk` (not changed), pressed at `start`."""

    def __init__(self, sk: Sketch, kind: str, item: str, start):
        self.base = sk.copy()
        self.kind, self.item = kind, item
        self.start = (float(start[0]), float(start[1]))
        self._setup()

    # ---------------------------------------------------------------- the equations
    def _setup(self):
        sk = self.base
        idx, n = sk._layout()
        x = sk._get_x(idx, n)
        # Sketch.solve() (upstream v3.4) solves a radius as x with r = r0 * exp(x / r0). A drag works with the radius
        # itself (its goal, its floor and its answer are radii), so this copy's equations are told to read it plainly
        sk._r0 = {}
        for (k, j), i in idx.items():
            if j == "r":
                x[i] = float(sk.entities[k]["r"])
        at = {(ORIGIN, 0): 0.0, (ORIGIN, 1): 0.0, **{k: float(x[i]) for k, i in idx.items()}}
        eqs = []
        ties = {c["id"] for c in sk.constraints if c["type"] in ("pattern", "cpattern")}
        tied = set()                             # the equations of a live pattern's ties (sketch_ops: one a copied point)
        for cid, f, keys in sk._equations():
            r = np.atleast_1d(np.asarray(f(at.__getitem__), float))
            if np.all(np.isfinite(r)) and float(np.max(np.abs(r))) <= WAS_MET:
                eqs.append((f, sorted({k for k in keys if k in idx}, key=idx.get), len(r)))
                if cid in ties:
                    tied.add(id(f))
        ent = sk.entities[self.item] if self.kind == "entity" else None
        rim = ent is not None and ent["type"] == "circle"
        if self.kind == "point":
            pids = [self.item]
        else:
            pids = [ent["c"]] if rim else list(dict.fromkeys(sk.entity_points(self.item)))
        seed = [(p, j) for p in pids for j in (0, 1)] + ([(self.item, "r")] if rim else [])
        # only what the constraints join to the dragged item can move, so only that is solved
        eqs, keys = self._joined(eqs, [k for k in seed if k in idx])
        self.eqs, self.idx, self.n = eqs, {k: i for i, k in enumerate(keys)}, len(keys)
        self.patterned = any(id(f) in tied for f, _ks, _m in eqs)       # a live pattern moves with this drag
        self._at = at
        self.x = self.x0 = np.array([at[k] for k in keys], float)
        self.m = sum(m for _f, _k, m in eqs)
        self.radii = [i for k, i in self.idx.items() if k[1] == "r"]
        self._floor = {}                         # radii that may not shrink further in this move
        self.rim = rim and not self._radius_held()
        if self.rim:
            self.cols = [self.idx[(self.item, "r")]]
        else:
            self.cols = [self.idx[(p, j)] for p in pids for j in (0, 1) if (p, j) in self.idx]
        self.axis = np.array([k[1] for k in self.idx if self.idx[k] in set(self.cols)]) if not self.rim else None
        self.loose = self._loose()
        # lines whose two ends can move, with a quarter of their length: going home may not fold them shorter than that
        ends = [tuple(self.idx.get((e[k], j)) for k in ("p1", "p2") for j in (0, 1))
                for e in sk.entities.values() if e["type"] == "line"]
        self.lines = [(e, self._length(self.x0, e) / 4.0) for e in ends if None not in e]
        self.goal = self.x0[self.cols].copy()
        self.pointer = self.start
        self.held = False
        self._line = None                        # the linearisation at self.x, when known
        self._stopped = False                    # a radius was just added to _floor
        self._folds = False                      # going home would have folded a line up
        self._straight = False                   # the last step needed no correction: its linearisation still holds
        self._pull = self._rest = self._rested = 0.0     # what the last step had left to go: to the pointer, and home
        self._fit = 1.0                          # the length the next step should have

    @staticmethod
    def _joined(eqs, seed):
        by_key = {}
        for q, (_f, ks, _m) in enumerate(eqs):
            for k in ks:
                by_key.setdefault(k, []).append(q)
        keys, used, todo = dict.fromkeys(seed), set(), list(seed)
        while todo:
            for q in by_key.get(todo.pop(), ()):
                if q not in used:
                    used.add(q)
                    for k in eqs[q][1]:
                        if k not in keys:
                            keys[k] = None
                            todo.append(k)
        # both coordinates of a point: its home is a place, not a number
        for k in list(keys):
            if k[1] in (0, 1):
                keys.setdefault((k[0], 1 - k[1]))
        return [eqs[q] for q in sorted(used)], list(keys)

    def _residual(self, x):
        self._at.update(zip(self.idx, x.tolist()))
        get, out = self._at.__getitem__, []
        for f, _ks, _m in self.eqs:
            out.extend(np.atleast_1d(f(get)).tolist())
        return np.array(out, float)

    def _jacobian(self, x):
        at, get = self._at, self._at.__getitem__
        at.update(zip(self.idx, x.tolist()))
        J, row = np.zeros((self.m, self.n)), 0
        for f, ks, m in self.eqs:
            r = np.atleast_1d(f(get))
            for k in ks:
                was = at[k]
                h = 1e-7 * max(1.0, abs(was))
                at[k] = was + h
                J[row:row + m, self.idx[k]] = (np.atleast_1d(f(get)) - r) / h
                at[k] = was
            row += m
        return J

    def _linearise(self, x, cols):
        """(fix, reach, stay) at `x`: `fix` @ residual puts the constraints right with the least movement, `reach` @ offset
        moves the items of `cols` by as much of `offset` as they can go, `stay` projects on what moves none of them."""
        n = self.n
        if self.m:
            J = self._jacobian(x)
            J[:, list(self._floor)] = 0.0
            for i in self._floor:
                J = np.vstack([J, np.eye(n)[i]])
            u, s, vt = np.linalg.svd(J, full_matrices=True)
            rank = int(np.sum(s > 1e-6 * max(1.0, float(s[0]) if len(s) else 1.0)))
            fix = -(vt[:rank].T / s[:rank]) @ u[:self.m, :rank].T
            if rank < len(s) and self.patterned:
                # Something counted as no constraint, by its size against the largest. That size is the units of a row
                # as much as what the row holds: an angle between two long lines changes little per mm, and the largest
                # grows with every row that shares a point. So in a live pattern of some tens of copies the angle that
                # sets its step fell under the cut, and the drag was led along a way the constraints do not allow (every
                # step failed: nothing moved). Look again with every row at length 1, which has the same rank and the
                # same null space. Rows that really say nothing new stay out; when none comes back the first answer
                # stands, as it was. Only with a pattern in the drag: any other sketch is cut as it always was.
                size = np.linalg.norm(J, axis=1)
                scale = 1.0 / np.where(size > 1e-12, size, 1.0)
                un, sn, vtn = np.linalg.svd(J * scale[:, None], full_matrices=True)
                again = int(np.sum(sn > 1e-6 * max(1.0, float(sn[0]))))
                if again > rank:
                    rank, vt = again, vtn
                    fix = -(vtn[:rank].T / sn[:rank]) @ (un[:self.m, :rank].T * scale[:self.m])
            null = vt[rank:].T
        else:
            fix, null = np.zeros((n, 0)), np.eye(n)
        if not null.shape[1]:
            return fix, np.zeros((n, len(cols))), np.zeros((n, 0))
        u, s, vt = np.linalg.svd(null[cols], full_matrices=True)
        reach, moves = np.zeros((n, len(cols))), len(s)
        for i in range(len(s)):
            if s[i] < 1e-9:
                moves = i
                break
            field = null @ vt[i] / s[i]
            if float(np.max(np.abs(field))) <= MAX_LEVER:
                reach += np.outer(field, u[:, i])
        return fix, reach, null @ vt[moves:].T

    # ---------------------------------------------------------------- what is dragged and what stays
    def _radius_held(self):
        """True when the circle cannot change size: the rim then moves the circle. An `equal` counts, so a drag on one of
        several equal circles moves it and resizes none."""
        if any(c["type"] in ("radius", "diameter", "equal") and self.item in c.get("refs", ())
               for c in self.base.constraints):
            return True
        col = self.idx[(self.item, "r")]
        _fix, reach, _stay = self._linearise(self.x0, [col])
        return float(reach[col, 0]) < 0.5

    def _goal(self, at):
        """Where the dragged variables would be with the pointer at `at` and no constraints."""
        dx, dy = at[0] - self.start[0], at[1] - self.start[1]
        if self.rim:
            # by how far the pointer has gone from the centre since the press: the press may be off the rim (a Drag handle)
            c = self.base.P(self.base.entities[self.item]["c"])
            grown = math.hypot(at[0] - c[0], at[1] - c[1]) - math.hypot(self.start[0] - c[0], self.start[1] - c[1])
            return np.maximum(self.x0[self.cols] + grown, 1e-3)
        return self.x0[self.cols] + np.where(self.axis == 0, dx, dy)

    def _loose(self):
        """(point, host line/circle/arc or point) for what sits on or is dimensioned from something and may slide along it:
        it goes where its host goes. A line's own ends count only when they lie on the host (a chamfer); a shape is never
        carried by a circle that touches it, or by a hole dimensioned from it."""
        sk, out, seen = self.base, [], set()
        drawn = {p for eid, e in sk.entities.items() if e["type"] in ("line", "arc", "spline")
                 for p in sk.entity_points(eid) if p != e.get("c")}

        def spot(ref):
            e = sk.entities.get(ref)
            return ref if e is None else e.get("c", e.get("p"))
        for c in sk.constraints:
            t, refs = c["type"], c.get("refs", ())
            if t not in POSITION or len(refs) != 2:
                continue
            for a, b in ((refs[0], refs[1]), (refs[1], refs[0])):
                host = sk.entities.get(b)
                if t == "point_on" and (a not in sk.points or host is None or host["type"] not in ("line", "circle", "arc")):
                    continue
                if t != "point_on":
                    p = spot(a)
                    if p is None or p in drawn or (host is None and (t == "distance" or b not in drawn)) \
                            or (host is not None and host["type"] != "line"):
                        continue
                else:
                    p = a
                if p in seen or (p, 0) not in self.idx or self.idx[(p, 0)] in self.cols \
                        or (host is not None and p in sk.entity_points(b)):
                    continue
                seen.add(p)
                out.append((p, b))
                break
        return out

    def _point(self, x, pid):
        if (pid, 0) in self.idx:
            return np.array([x[self.idx[(pid, 0)]], x[self.idx[(pid, 1)]]])
        return np.array(self.base.P(pid), float)

    def _home(self, x):
        home = self.x0.copy()
        for p, host in self.loose:
            q, e = self._point(self.x0, p), self.base.entities.get(host)
            if e is None:
                new = q + self._point(x, host) - self._point(self.x0, host)
            elif e["type"] == "line":
                a0, b0, a1, b1 = (self._point(y, e[k]) for y in (self.x0, x) for k in ("p1", "p2"))
                l0, l1 = float(np.linalg.norm(b0 - a0)), float(np.linalg.norm(b1 - a1))
                if l0 < 1e-9 or l1 < 1e-9:
                    continue
                u0, u1 = (b0 - a0) / l0, (b1 - a1) / l1
                along, off = float((q - a0) @ u0), float(u0[0] * (q - a0)[1] - u0[1] * (q - a0)[0])
                if abs(along) < l0 / 4:                           # near an end (a chamfer): keep the gap to that end
                    along = math.copysign(min(abs(along), l1 / 2), along)
                elif abs(l0 - along) < l0 / 4:
                    along = l1 - math.copysign(min(abs(l0 - along), l1 / 2), l0 - along)
                else:
                    along *= l1 / l0
                new = a1 + along * u1 + off * np.array([-u1[1], u1[0]])
            else:
                c0, c1 = self._point(self.x0, e["c"]), self._point(x, e["c"])
                r0, r1 = self._radius(self.x0, host), self._radius(x, host)
                new = c1 + (q - c0) * (r1 / r0 if r0 > 1e-9 else 1.0)
            home[self.idx[(p, 0)]], home[self.idx[(p, 1)]] = new
        return home

    def _radius(self, x, eid):
        e = self.base.entities[eid]
        if e["type"] == "arc":
            return float(np.linalg.norm(self._point(x, e["p1"]) - self._point(x, e["c"])))
        return float(x[self.idx[(eid, "r")]]) if (eid, "r") in self.idx else float(e["r"])

    # ---------------------------------------------------------------- moving
    def move(self, at) -> bool:
        """Follow the pointer to `at`. True when the item is where the pointer has it; False (and `held` is set) when the
        constraints keep it from there, and it is then as near as it can go."""
        if not self.cols:
            self.held = True
            return False
        self.pointer = (float(at[0]), float(at[1]))
        goal = self._goal(self.pointer)
        # how far the rest may settle in this move, so that nothing leaps when it gets the room to
        slack = MAX_SETTLE * float(np.max(np.abs(goal - self.goal))) + 1e-6
        self.goal = goal
        x, line = self._walk(self.x, self._line, goal, slack)
        short = self._short(goal, x)
        if short > NEAR and self._pull > 0.2 * short:
            # stuck, not at the limit: a line with an angle on it squeezed to nothing leaves no way on from there. There
            # may be one from where the drag began
            y, other = self._walk(self.x0, None, goal, math.inf)
            if self._short(goal, y) < 0.5 * short:
                x, line = y, other
        self.x, self._line = x, line
        self.held = self._short(goal, x) > NEAR
        return not self.held

    def _short(self, goal, x):
        return float(np.max(np.abs(goal - x[self.cols])))

    def _walk(self, start, line, goal, slack):
        """Step from `start` towards `goal`: (where it got to with the constraints met, the linearisation there or None)."""
        x, fresh, settling, self._floor = start, False, 0, {}
        good = x                                 # the last place that met the constraints closely
        part, ease = 1.0, 1.0                    # how much of the way to the pointer, and of the way home, a step takes
        steps = 0
        for _ in range(MAX_TRIES):
            if steps >= MAX_STEPS:
                break
            try:
                if line is None:
                    line, fresh = self._linearise(x, self.cols), True
                y = self._step(x, goal, line, part, ease, slack)
            except (ArithmeticError, ValueError, np.linalg.LinAlgError):
                y = None
            if y is None:
                if not fresh or self._stopped:   # an old linearisation, or a radius just reached its floor: look again
                    line, self._stopped = None, False
                    continue
                if self._folds:                  # the way home folds a line up: not that way in this move
                    slack, self._folds = 0.0, False
                elif part * self._pull < self._rested:       # going home is what bends it: slower with that first
                    ease *= 0.25
                else:
                    part, ease = part * 0.4, ease * 0.4
                if max(part * self._pull, min(slack, ease * self._rest)) < 1e-5:
                    break
                continue
            x, line, steps = y, line if self._straight else None, steps + 1
            slack -= self._rested
            if self._off(x) < 1e-4:
                good = x
            if self._pull < 1e-4:
                settling += 1
            if self._straight and part == ease == 1.0 or self._pull < 1e-4 and (
                    self._rest < 1e-3 or slack <= 0.0 or settling > SETTLES):
                break
            part, ease = min(self._fit, part * 4.0), min(1.0, ease * 4.0)
        if self._off(x) > MET:
            line = None
            for x in (x, good, start):           # (start: no way on from here, it stays there)
                try:
                    x = self._put_right(x)
                except (ArithmeticError, ValueError, np.linalg.LinAlgError):
                    x = None
                if x is not None:
                    break
            x = start if x is None else x
        return x, line

    def _step(self, x, goal, line, part, ease, slack):
        """One step from `x`: `part` of the way to where the linearisation has the pointer reached and `ease` of the way
        home, no more than `slack`. The new place, or None when it is too long for the linearisation. It meets the
        constraints nearly; the next step, on its own linearisation, starts by putting that right."""
        fix, reach, stay = line
        off = goal - x[self.cols]
        pull, back = reach @ off, fix @ self._residual(x)
        rest = stay @ (stay.T @ (self._home(x) - x)) if stay.shape[1] else np.zeros(self.n)
        self._pull, self._rest = float(np.max(np.abs(pull))), float(np.max(np.abs(rest)))
        ease = min(ease, max(slack, 0.0) / max(self._rest, 1e-9))
        self._rested = ease * self._rest
        first = part * pull + ease * rest + back
        want = x[self.cols] + part * pull[self.cols]
        y, fixed, size = x + first, np.zeros(self.n), 0.0
        for turn in range(MAX_CHORD):
            back = fix @ self._residual(y)
            d = reach @ (want - y[self.cols]) + back
            if stay.shape[1] and ease == 1.0 and turn < 3:
                d = d + stay @ (stay.T @ (self._home(y) - y))
            y, fixed = y + d, fixed + back
            size = float(np.max(np.abs(d)))
            low = [i for i in self.radii if y[i] < 0.02 * self.x0[i]]
            if low:
                self._stopped = True
                self._floor.update((i, x[i]) for i in low)
                return None
            gone = float(np.linalg.norm(y - x))
            if not math.isfinite(size) or float(np.linalg.norm(fixed)) > 0.3 * gone + 1e-6:
                return None
            if size < 1e-9:
                break
        if self._rested > 1e-6 and any(self._length(y, e) < min(k, self._length(x, e)) for e, k in self.lines):
            self._folds = True
            return None
        if size > 0.03 * float(np.max(np.abs(first))) + 1e-9:
            return None                                           # not settling
        self._straight = float(np.linalg.norm(fixed)) < 1e-6 * gone + 1e-9
        # the gain against what the linearisation promised: with the pointer beyond reach a full step swings past the
        # nearest place, so the next one is as long as this one should have been
        self._fit, lead = 1.0, float(pull[self.cols] @ pull[self.cols])
        if lead > 1e-10:
            gain = float(off @ off) - float(np.sum((goal - y[self.cols]) ** 2))
            curve = (2.0 * part * lead - gain) / (part * part * lead)
            self._fit = min(1.0, 1.0 / curve) if curve > 1.0 else 1.0
            if gain < -1e-9 and self._pull > 1e-4:
                self._fit = max(self._fit, 0.02)
        return y

    def _length(self, x, e):
        a, b, c, d = e
        return math.hypot(x[c] - x[a], x[d] - x[b])

    def _off(self, x):
        return float(np.max(np.abs(self._residual(x)))) if self.m else 0.0

    def _put_right(self, x):
        """`x` with the constraints met exactly, or None when that takes more than a touch."""
        y = x
        for _ in range(6):
            if self._off(y) <= MET:
                return y
            y = y + self._linearise(y, self.cols)[0] @ self._residual(y)
            if not np.all(np.isfinite(y)) or float(np.max(np.abs(y - x))) > 0.5:
                return None
        return y if self._off(y) <= 10 * MET else None

    # ---------------------------------------------------------------- the answer
    def result(self, sk: Sketch):
        """Write where everything is now into `sk`, a copy of the sketch the drag began with."""
        for (k, j), i in self.idx.items():
            if j == "r":
                sk.entities[k]["r"] = float(self.x[i])
            else:
                p = sk.points[k] = list(sk.points[k])
                p[j] = float(self.x[i])
        return sk

    def follow(self):
        """How the sketch moves as the pointer goes on from here, to draw it before the next answer: ({point: [du/dx, dv/dx,
        du/dy, dv/dy]}, {circle: [dr/dx, dr/dy]}), x and y the pointer's. What stays put is left out."""
        if not self.cols:
            return {}, {}
        self._line = self._line or self._linearise(self.x, self.cols)
        reach = self._line[1]
        if self.rim:
            c = self._point(self.x, self.base.entities[self.item]["c"])
            d = np.array(self.pointer) - c
            by = reach @ (d / max(float(np.linalg.norm(d)), 1e-9))[None, :]
        else:
            by = np.stack([reach[:, self.axis == 0].sum(1), reach[:, self.axis == 1].sum(1)], 1)
        points, radii = {}, {}
        for (k, j), i in self.idx.items():
            if float(np.max(np.abs(by[i]))) < 1e-6:
                continue
            if j == "r":
                radii[k] = [float(by[i, 0]), float(by[i, 1])]
            else:
                m = points.setdefault(k, [0.0] * 4)
                m[j], m[2 + j] = float(by[i, 0]), float(by[i, 1])
        return points, radii
