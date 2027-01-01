"""A sketch being edited by one client of `freeshape serve` (I7.3, ADR 0014, ADR 0015). No Qt, no kernel.

The server keeps one `SketchSession` per client id, in that client's registry entry (serve.py, "Sketch sessions"), so
it survives a reconnect. The session holds the sketch (freeshape.sketch.Sketch), the plane it lies on and the
undo and redo stacks. Every change is one step: the state is copied onto the undo stack, the change is applied,
the sketch is solved, and the changed sketch with its solve status is the answer. A step that cannot be done
(bad input, a degenerate shape, a solve that leaves a coordinate that is not a finite number) leaves the sketch
exactly as it was and raises SketchError with a sentence to show.

Shapes are made by the shared builders of freeshape.sketch_ops (I7.2), as the desktop's Sketcher calls them, and
never re-implemented here; a point and a line are a single `add_point` / `add_line`, as on the desktop.

Message bodies (the dicts `add`, `delete` and `construction` take) are checked here, field by field, and a bad one
is a SketchError naming the field. See `add` for the shapes, picks and constraints.

Imports only numpy and freeshape.sketch / freeshape.sketch_ops, which load the CAD kernel only for text, splines and
used model edges, never on the paths here (tests/test_sketch_session.py checks sys.modules).
"""
from __future__ import annotations

import copy
import math
import threading
import time

import numpy as np

from . import sketch_ops as OPS
from .expr import ExprError, has_vars, parse_number
from .sketch import DIMENSIONS, ORIGIN, Sketch
from .sketch_drag import SketchDrag

MAX_UNDO = 300                  # undo steps a session keeps (the desktop's limit)
MAX_ITEMS = 5000                # points plus entities one sketch may hold through a session
MAX_CONSTRAINTS = 5000          # constraints one sketch may hold through a session
MAX_STEP_CONSTRAINTS = 64       # constraints one add message may attach
MAX_EXPR = 200                  # characters of an expression a dimension or fillet may take
MAX_IDS = 1000                  # ids one delete or construction message may name
MAX_PATTERN_COUNT = 500         # instances one linear or circular pattern may make (the desktop has no limit)
MAX_TEXT = 200                  # characters one text entity may hold
MAX_FONT = 100                  # characters of a font family name
MAX_PATTERN_POINTS = 160        # copied points the patterns of a sketch may hold between them (copies x the points of
#                                 what is copied; a pattern made here is refused past it, a sketch that has more opens
#                                 as it is). Every
#                                 one is a constraint the solver meets on each step and each drag move: measured
#                                 with one BLAS thread, 156 points make in 0.13 s and drag in under 0.1 s a move.
#                                 (Larger figures once quoted here, seconds for 199 and 499 points, measured the
#                                 drag freeze fixed in 2c646f7 and 7ed613d, not the solver's cost.)
MAX_COORD = 1e9                 # largest absolute coordinate a pick may give (mm)

SHAPES = {                      # shape -> number of picks, in the order the desktop's tool is clicked
    "point": 1,                 # the point
    "line": 2,                  # start, end
    "rect": 2,                  # corner, opposite corner              (sketch_ops.rect)
    "center_rect": 2,           # centre, corner                       (sketch_ops.center_rect)
    "circle": 1,                # centre, plus "radius"                (sketch_ops.circle)
    "arc3": 3,                  # start, end, a point the arc passes   (sketch_ops.arc3)
    "arc_center": 3,            # centre, start, end direction, plus "sweep" (sketch_ops.arc_center)
    "polygon": 2,               # centre, corner, plus "sides" and "mode"  (sketch_ops.polygon)
    "slot": 2,                  # the two end centres, plus "width"        (sketch_ops.slot)
    "ellipse": 2,               # centre, major-axis end, plus "minor"    (Sketch.add_ellipse)
    "spline": (2, 200),         # 2 to 200 picks (a range), plus "closed"  (Sketch.add_spline)
}
POLYGON_MODES = ("inscribed", "circumscribed")

# The constraints an add message may attach: type -> the accepted ref kinds, one tuple per accepted form.
#   P  a point id                    L  a line             R  a circle or an arc
#   C  a circle, arc or ellipse, or a point (its centre is used)
#   Q  a point, or a circle, arc, ellipse or point entity (its centre / point is used)
#   K  a line, circle, arc, ellipse or spline (a curve a point can lie on)
CONSTRAINT_FORMS = {
    "coincident": [("P", "P")],
    "point_on": [("P", "K")],
    "horizontal": [("L",), ("P", "P")],
    "vertical": [("L",), ("P", "P")],
    "parallel": [("L", "L")],
    "perpendicular": [("L", "L")],
    "equal": [("L", "L"), ("R", "R")],
    "concentric": [("C", "C")],
    "midpoint": [("P", "L")],
    "tangent": [("L", "R"), ("R", "L"), ("R", "R")],
    "symmetric": [("P", "P", "L")],
    "fix": [("P",)],
    "distance": [("L",), ("Q", "Q"), ("P", "L"), ("L", "P")],
    "hdistance": [("L",), ("Q", "Q"), ("P", "L"), ("L", "P")],
    "vdistance": [("L",), ("Q", "Q"), ("P", "L"), ("L", "P")],
    "radius": [("R",)],
    "diameter": [("R",)],
    "angle": [("L", "L")],
}
POSITIVE = {"distance", "hdistance", "vdistance", "radius", "diameter"}      # value > 0
NEEDS_VALUE = POSITIVE | {"angle"}


class SketchError(ValueError):
    """A sketch message that cannot be applied; the message names the field or says why. Nothing changed."""


# ---------------------------------------------------------------------------------------------- checks
def _finite(value, at, positive=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SketchError(f"{at}: must be a number")
    v = float(value)
    if not math.isfinite(v) or abs(v) > MAX_COORD:
        raise SketchError(f"{at}: must be a finite number")
    if positive and v <= 0:
        raise SketchError(f"{at}: must be more than 0")
    return v


def _uv(value, at):
    if not isinstance(value, list) or len(value) != 2:
        raise SketchError(f"{at}: must be [u, v], two numbers")
    return [_finite(value[0], f"{at}[0]"), _finite(value[1], f"{at}[1]")]


def _only(obj, allowed, at):
    if not isinstance(obj, dict):
        raise SketchError(f"{at}: must be an object")
    extra = sorted(str(k) for k in obj if k not in allowed)
    if extra:
        raise SketchError(f"{at}.{extra[0][:40]}: unknown field")


def _ids(value, at):
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_IDS:
        raise SketchError(f"{at}: must be a list of 1 to {MAX_IDS} ids")
    for i, x in enumerate(value):
        if not isinstance(x, str) or not 1 <= len(x) <= 64:
            raise SketchError(f"{at}[{i}]: must be an id")
    return list(dict.fromkeys(value))


_FONTS: list | None = None


def font_families() -> list:
    """The font families the server can draw, sorted, from OpenCascade's font manager. Read once and kept."""
    global _FONTS
    if _FONTS is None:
        from OCP.Font import Font_FontMgr
        names = {f.FontName().ToCString() for f in list(Font_FontMgr.GetInstance_s().GetAvailableFonts())}
        _FONTS = sorted(names, key=str.casefold)
    return list(_FONTS)


def font_used(font, bold=False, italic=False) -> str:
    """The family OpenCascade draws `font` with: itself when installed, else the fallback it picks."""
    from OCP.Font import Font_FontMgr, Font_FontAspect, Font_StrictLevel_Any
    from OCP.TCollection import TCollection_AsciiString
    aspect = (Font_FontAspect.Font_FA_BoldItalic if bold and italic else Font_FontAspect.Font_FA_Bold if bold else
              Font_FontAspect.Font_FA_Italic if italic else Font_FontAspect.Font_FA_Regular)
    got = Font_FontMgr.GetInstance_s().FindFont(TCollection_AsciiString(str(font)), Font_StrictLevel_Any, aspect)
    return got.FontName().ToCString() if got is not None else str(font)


def status_of(sk: Sketch):
    """The solve status of `sk` (after `sk.solve()`), per item, as the desktop colours it:
        {"ok": every constraint met, "dof": degrees of freedom left,
         "entities": {id: "free" | "defined" | "conflicting"}, "points": {id: same},
         "constraints": {id: "ok" | "conflicting"}}
    "conflicting": named by a constraint the solve could not meet; "free": it can still move; "defined": fully
    defined. Construction is not a status: it is the entity's own "construction" flag."""
    st = sk.status or {}
    bad = set(st.get("bad", ()))
    free = set(st.get("free", ()))
    refs = set()
    for c in sk.constraints:
        if c.get("id") in bad:
            refs.update(c.get("refs", ()))

    def one(i, moves):
        return "conflicting" if i in refs else ("free" if moves else "defined")
    return {"ok": bool(st.get("ok", True)), "dof": int(st.get("dof", 0)),
            "entities": {eid: one(eid, sk.is_entity_free(eid)) for eid in sk.entities},
            "points": {pid: one(pid, pid in free) for pid in sk.points},
            "constraints": {c["id"]: ("conflicting" if c["id"] in bad else "ok") for c in sk.constraints}}


# ---------------------------------------------------------------------------------------------- the session
class _Snap(dict):
    """One entry of the undo or redo stack: the sketch's dict (so an entry still compares as one), with the plane the
    sketch lay on and the used model geometry it held (`SketchSession.used`). A plane change is a step like any
    other, so undo and redo put the plane back together with what was drawn on it (FS-78)."""
    plane = None
    used = None


class SketchSession:
    """One client's sketch. `feature` is the id of the stored sketch feature being edited, or None for a new
    sketch; `plane` the plane reference the feature stores (its `plane` param); `frame` and `edges` what the
    engine's sketch_frame gave (I7.1). Use `lock` around every call (two sockets of one client may send at once)."""

    def __init__(self, document, tab, feature, plane, sketch=None, frame=None, edges=None, name=None):
        self.document = document
        self.tab = tab
        self.feature = feature
        self.plane = copy.deepcopy(plane)
        self.opened_plane = copy.deepcopy(plane)   # the plane at the open: a stored sketch's plane as built
        self.used = frozenset()                # ids of used model geometry that carries no `src` (use_edge)
        self.name = name
        self.frame = frame or {}
        self.edges = edges or []
        self.sk = Sketch.from_dict(sketch or {})
        self.undo_stack = []
        self.redo_stack = []
        self.lock = threading.Lock()
        self.stored = None                     # the stored feature dict of an existing sketch (the server sets it)
        self.committing = False                # a commit is on its way (the server sets it, under `lock`)
        self.variables = {}                    # #name -> number, the Document's variables an expression may use
        self.frame_revision = None             # the tab revision `frame`, `edges` and `variables` were read at
        self.drag = None                       # the drag in progress (drag_begin), or None
        self.drag_pending = None               # serve.py: the one move waiting for the solver (latest wins)
        self.drag_worker = None                # serve.py: the task that solves the waiting moves
        self.drag_solves = 0                   # moves solved so far (tests count them)
        self.changes = 0                       # steps, undos and redos so far (hosted drafts write when it moves, I4.4)
        work = self.sk.copy()                  # the stored sketch is shown as stored; its status from a solved copy
        work.solve()
        self._status = status_of(work)

    # ------------------------------------------------------------------ reading
    def view(self):
        """{"document", "tab", "feature", "name", "plane", "sketch": {points, entities, constraints}, "status",
        "can_undo", "can_redo"}."""
        out = {"document": self.document, "tab": self.tab, "feature": self.feature, "name": self.name,
               "plane": copy.deepcopy(self.plane), "sketch": self.sk.to_dict(), "status": self._status,
               "can_undo": bool(self.undo_stack), "can_redo": bool(self.redo_stack)}
        outlines = self._text_outlines()
        if outlines:
            out["outlines"] = outlines
        return out

    def _text_outlines(self):
        """{text entity id: [outline, ...]}, each outline a list of [u, v] (Sketch.polylines). Only when the sketch has
        text. Text a font cannot draw has an empty list."""
        out = {}
        for eid, e in self.sk.entities.items():
            if e["type"] == "text":
                try:
                    out[eid] = [[[round(float(x), 5), round(float(y), 5)] for x, y in loop]
                                for loop in self.sk.polylines(eid)]
                except Exception:                                # noqa: BLE001  (a font that cannot be drawn)
                    out[eid] = []
        return out

    def params(self):
        """The sketch feature's params to store at commit: {"plane", "sketch"}."""
        return {"plane": copy.deepcopy(self.plane), "sketch": self.sk.to_dict()}

    @property
    def replaned(self):
        """Whether the sketch lies on another plane than at the open (set_plane, or an undo across one)."""
        return self.plane != self.opened_plane

    def stored_as(self, feature, stored):
        """A save wrote the sketch as feature `feature` (its dict `stored`) and the session goes on editing it: the
        plane it is stored on is the plane "at the open" from here on, so `frame_ref` asks by id only while the
        sketch still lies there."""
        self.feature, self.stored = feature, stored
        self.opened_plane = copy.deepcopy((stored.get("params") or {}).get("plane"))

    def frame_ref(self):
        """What to ask the engine's sketch_frame for: a stored sketch by its feature id (its plane as built, the
        model before it), unless it was moved since; a new or a moved sketch by its plane reference."""
        return self.feature if self.feature is not None and not self.replaned else self.plane

    def _snap(self, sketch=None):
        """The sketch as it is now (or the dict `sketch` of it), with its plane, as an undo or redo entry."""
        snap = _Snap(self.sk.to_dict() if sketch is None else sketch)
        snap.plane, snap.used = self.plane, self.used
        return snap

    def _push_undo(self, snap):
        self.changes += 1
        self.undo_stack.append(snap)
        if len(self.undo_stack) > MAX_UNDO:
            self.undo_stack.pop(0)
        self.redo_stack.clear()

    def _uses_model(self):
        """Whether the sketch holds used model geometry (use_edge) of any kind: an entity that follows its edge
        (`src`), or a copy with no reference (`used`: an edge seen end-on is a fixed point, and an edge the engine
        gave no reference for is a fixed entity)."""
        sk = self.sk
        return any("src" in e for e in sk.entities.values()) or any(i in sk.points or i in sk.entities
                                                                    for i in self.used)

    def check_replane(self):
        """Whether the sketch can move to another plane now (sketch.plane); SketchError if not. Points are in plane
        coordinates, so what is drawn goes with the plane. Used model geometry does not: it is the edge as the old
        plane saw it, and only a rebuild projects it again (and a copy with no reference, never)."""
        self._not_dragging()
        if self._uses_model():
            raise SketchError("plane: this sketch uses edges of the model, which lie where the old plane saw them; "
                              "delete them first, then change the plane")

    def set_plane(self, plane):
        """Move the sketch to plane reference `plane` (sketch.plane) as ONE undo step: what is drawn keeps its
        coordinates and so goes with the plane. The step's entry holds the old plane, so undo puts plane and sketch
        back together, and the redo stack is dropped as after any step: a used edge that was undone cannot come back
        on a plane it was not projected on. The same plane again is no step. The caller gives the new plane's frame
        (serve._take_frame). Returns whether the plane changed."""
        self.check_replane()
        if plane == self.plane:
            return False
        self._push_undo(self._snap())
        self.plane = copy.deepcopy(plane)
        return True

    # ------------------------------------------------------------------ one step
    def _step(self, change):
        """Run `change()` as one undoable step, then solve. Any failure puts the sketch back as it was."""
        self._not_dragging()
        before = self.sk.to_dict()
        status = self._status
        try:
            out = change()
            self._check_size()
            self.sk.solve()
            self._check_finite()
        except SketchError:
            self.sk = Sketch.from_dict(before)
            self._status = status
            raise
        except (ValueError, KeyError, IndexError, TypeError, ZeroDivisionError, ArithmeticError) as e:
            self.sk = Sketch.from_dict(before)
            self._status = status
            raise SketchError(str(e) if isinstance(e, ValueError) and str(e) else
                              f"the change could not be made ({type(e).__name__})") from None
        self._status = status_of(self.sk)
        self._push_undo(self._snap(before))
        # an id of used geometry that the step removed is forgotten, so a later item with that id is not taken for it
        self.used = frozenset(i for i in self.used if i in self.sk.points or i in self.sk.entities)
        return out

    def _check_size(self, sk=None):
        sk = self.sk if sk is None else sk
        if len(sk.points) + len(sk.entities) > MAX_ITEMS:
            raise SketchError(f"a sketch edited here holds at most {MAX_ITEMS} points and entities")
        if len(sk.constraints) > MAX_CONSTRAINTS:
            raise SketchError(f"a sketch edited here holds at most {MAX_CONSTRAINTS} constraints")

    def _check_finite(self, sk=None):
        sk = self.sk if sk is None else sk
        for pid, p in sk.points.items():
            if not all(math.isfinite(float(x)) for x in p):
                raise SketchError("the solve did not converge to a finite position")
        for e in sk.entities.values():
            if "r" in e and not math.isfinite(float(e["r"])):
                raise SketchError("the solve did not converge to a finite radius")

    # ------------------------------------------------------------------ geometry
    def add(self, body):
        """Add one shape, with optional constraints, as one step. `body`:
            {"shape": one of SHAPES, "picks": [pick, ...] (as many as SHAPES says, in that order),
             "construction": bool (default false), "radius": number (circle only), "sweep": number (arc_center
             only: below 0 the pen went clockwise and the ends swap; default 1),
             "sides": whole number 3 to sketch_ops.POLYGON_MAX_SIDES and "mode": "inscribed" (default) or
             "circumscribed" (polygon only), "width": number > 0 (slot only), "minor": number > 0 (ellipse only,
             the minor radius), "closed": bool (spline only, default false; a spline takes 2 to 200 picks),
             "constraints": [{"type", "refs": [ref, ...], "value"?}, ...] (optional, at most 64)}
        A pick is [u, v] (a new point there, sketch coordinates) or {"at": [u, v], "point": id} (that existing
        point is used; "origin" is the sketch origin). A constraint's ref is an id already in the sketch or a
        placeholder for what this step makes: "$p<i>" the point of pick i, "$e<i>" the i-th entity of "made"
        (below). A coincident between a point this step made and one it did not merges the new point into the
        old one (the desktop's snap), so the shape shares that point; every other constraint is added as given.
        Returns {"points": [point id per pick], "entities": [entity ids the builder returned]}: rect four lines
        from the first corner round, center_rect those and the helper diagonal, circle/arc/line one id, point the
        point entity's id; polygon the n lines in order round from the corner, then its construction circle; slot
        the top line, bottom line, the arc at pick 0, the arc at pick 1, then the construction centre line; ellipse
        and spline one id."""
        _only(body, {"shape", "picks", "construction", "radius", "sweep", "sides", "mode", "width", "minor",
                     "closed", "constraints"}, "add")
        shape = body.get("shape")
        if shape not in SHAPES:
            raise SketchError(f"add.shape: must be one of {', '.join(SHAPES)}")
        picks = body.get("picks")
        need = SHAPES[shape]
        if isinstance(need, tuple):
            ok = isinstance(picks, list) and need[0] <= len(picks) <= need[1]
            if not ok:
                raise SketchError(f"add.picks: a {shape} takes {need[0]} to {need[1]} picks")
        elif not isinstance(picks, list) or len(picks) != need:
            raise SketchError(f"add.picks: a {shape} takes {need} pick(s)")
        parsed = [self._parse_pick(p, f"add.picks[{i}]") for i, p in enumerate(picks)]
        cons = body.get("construction", False)
        if not isinstance(cons, bool):
            raise SketchError("add.construction: must be true or false")
        radius = sweep = None
        if shape == "circle":
            radius = _finite(body.get("radius"), "add.radius", positive=True)
        elif "radius" in body:
            raise SketchError("add.radius: only a circle takes a radius")
        if shape == "arc_center":
            sweep = _finite(body.get("sweep", 1.0), "add.sweep")
        elif "sweep" in body:
            raise SketchError("add.sweep: only arc_center takes a sweep")
        extra = {}
        if shape == "polygon":
            sides = body.get("sides")
            lo, hi = OPS.POLYGON_MIN_SIDES, OPS.POLYGON_MAX_SIDES
            if isinstance(sides, bool) or not isinstance(sides, int) or not lo <= sides <= hi:
                raise SketchError(f"add.sides: must be a whole number from {lo} to {hi}")
            mode = body.get("mode", "inscribed")
            if mode not in POLYGON_MODES:
                raise SketchError("add.mode: must be inscribed or circumscribed")
            extra = {"sides": sides, "mode": mode}
        else:
            for f in ("sides", "mode"):
                if f in body:
                    raise SketchError(f"add.{f}: only a polygon takes {f}")
        if shape == "slot":
            extra = {"width": _finite(body.get("width"), "add.width", positive=True)}
        elif "width" in body:
            raise SketchError("add.width: only a slot takes a width")
        if shape == "ellipse":
            extra = {"minor": _finite(body.get("minor"), "add.minor", positive=True)}
        elif "minor" in body:
            raise SketchError("add.minor: only an ellipse takes a minor radius")
        if shape == "spline":
            closed = body.get("closed", False)
            if not isinstance(closed, bool):
                raise SketchError("add.closed: must be true or false")
            extra = {"closed": closed}
        elif "closed" in body:
            raise SketchError("add.closed: only a spline takes closed")
        wanted = body.get("constraints", [])
        if not isinstance(wanted, list) or len(wanted) > MAX_STEP_CONSTRAINTS:
            raise SketchError(f"add.constraints: must be a list of at most {MAX_STEP_CONSTRAINTS}")
        for i, c in enumerate(wanted):
            _only(c, {"type", "refs", "value"}, f"add.constraints[{i}]")
        return self._step(lambda: self._add(shape, parsed, cons, radius, sweep, wanted, extra))

    def _parse_pick(self, p, at):
        if isinstance(p, dict):
            _only(p, {"at", "point"}, at)
            uv = _uv(p.get("at"), f"{at}.at")
            pid = p.get("point")
            if not isinstance(pid, str) or pid not in self.sk.points:
                raise SketchError(f"{at}.point: no such point in the sketch")
            return uv, pid
        return _uv(p, at), None

    def _add(self, shape, parsed, cons, radius, sweep, wanted, extra=None):
        sk = self.sk
        got = [None] * len(parsed)            # point id per pick
        new = set()                           # point ids this step made

        def src(i):
            uv, pid = parsed[i]

            def make():
                if got[i] is None:
                    if pid is not None:
                        got[i] = pid
                    else:
                        got[i] = sk.add_point(*uv)
                        new.add(got[i])
                return got[i]
            return (uv, make)

        if shape == "point":
            ents = [sk.add_point_entity(src(0)[1]())]
        elif shape == "line":
            a, b = src(0)[1](), src(1)[1]()
            if a == b or float(math.dist(sk.points[a], sk.points[b])) < OPS.TOL:
                raise SketchError("The line's ends are in the same place")
            ents = [sk.add_line(a, b, cons)]
        elif shape == "rect":
            ents = OPS.rect(sk, src(0), src(1), cons)
        elif shape == "center_rect":
            ents = OPS.center_rect(sk, src(0), src(1), cons)
        elif shape == "circle":
            ents = [OPS.circle(sk, src(0), radius, cons)]
        elif shape == "arc3":
            ents = [OPS.arc3(sk, src(0), src(1), src(2), cons)]
        elif shape == "arc_center":
            ents = [OPS.arc_center(sk, src(0), src(1), src(2), sweep, cons)]
        elif shape == "polygon":
            lines, circ = OPS.polygon(sk, parsed[0][0], parsed[1][0], extra["sides"], extra["mode"], cons,
                                      centre_pid=src(0)[1]())
            ents = lines + [circ]
        elif shape == "slot":
            ents = OPS.slot(sk, parsed[0][0], parsed[1][0], extra["width"], cons,
                            a_pid=src(0)[1](), b_pid=src(1)[1]())
        elif shape == "ellipse":
            c, a = src(0)[1](), src(1)[1]()
            if float(math.dist(sk.points[c], sk.points[a])) < OPS.TOL:
                raise SketchError("The ellipse's major axis end is at its centre")
            ents = [sk.add_ellipse(c, a, extra["minor"], cons)]
        else:
            ents = [sk.add_spline([src(i)[1]() for i in range(len(parsed))], extra["closed"], cons)]
        for i in range(len(got)):              # a pick a builder never asked for (none today) still gets its point
            if got[i] is None:
                src(i)[1]()
        made = {"points": got, "entities": ents}
        for i, c in enumerate(wanted):
            self._attach(c, made, new, f"add.constraints[{i}]")
        return made

    def _resolve(self, ref, made, at):
        if isinstance(ref, str) and ref[:2] in ("$p", "$e") and ref[2:].isdigit() and len(ref) <= 6:
            table = made["points"] if ref[1] == "p" else made["entities"]
            n = int(ref[2:])
            if n >= len(table):
                raise SketchError(f"{at}: this step made no {ref}")
            return table[n]
        if not isinstance(ref, str) or not (ref in self.sk.points or ref in self.sk.entities):
            raise SketchError(f"{at}: no such point or entity in the sketch")
        return ref

    def _kind_ok(self, ref, kind):
        sk = self.sk
        e = sk.entities.get(ref)
        t = e["type"] if e is not None else None
        if kind == "P":
            return ref in sk.points
        if kind == "L":
            return t == "line"
        if kind == "R":
            return t in ("circle", "arc")
        if kind == "C":
            return ref in sk.points or t in ("circle", "arc", "ellipse")
        if kind == "Q":
            return ref in sk.points or t in ("circle", "arc", "ellipse", "point")
        if kind == "K":
            return t in ("line", "circle", "arc", "ellipse", "spline")
        return False

    def _attach(self, c, made, new, at):
        sk = self.sk
        ctype = c.get("type")
        forms = CONSTRAINT_FORMS.get(ctype) if isinstance(ctype, str) else None
        if forms is None:
            raise SketchError(f"{at}.type: must be one of {', '.join(CONSTRAINT_FORMS)}")
        refs = c.get("refs")
        if not isinstance(refs, list) or not 1 <= len(refs) <= 3:
            raise SketchError(f"{at}.refs: must be a list of 1 to 3 ids")
        refs = [self._resolve(r, made, f"{at}.refs[{i}]") for i, r in enumerate(refs)]
        if len(set(refs)) != len(refs):
            raise SketchError(f"{at}.refs: an item is named twice")
        if not any(len(f) == len(refs) and all(self._kind_ok(r, k) for r, k in zip(refs, f)) for f in forms):
            raise SketchError(f"{at}.refs: a {ctype} constraint does not take these items")
        value = c.get("value")
        if ctype in NEEDS_VALUE:
            value = _finite(value, f"{at}.value", positive=ctype in POSITIVE)
            if ctype == "angle" and not 0 <= value <= 180:
                raise SketchError(f"{at}.value: an angle is 0 to 180 degrees")
        elif ctype == "fix":
            value = list(sk.P(refs[0])) if value is None else _uv(value, f"{at}.value")
        elif ctype == "tangent" and value is not None:
            value = _finite(value, f"{at}.value")         # arc to arc: below 0 internal, else external
        elif value is not None:
            raise SketchError(f"{at}.value: a {ctype} constraint takes no value")
        if ctype == "coincident" and (refs[0] in new) != (refs[1] in new):
            keep, drop = (refs[1], refs[0]) if refs[0] in new else (refs[0], refs[1])
            sk.merge_points(keep, drop)
            made["points"] = [keep if p == drop else p for p in made["points"]]
            new.discard(drop)
            return
        sk.add_constraint(ctype, *refs, value=value)

    def delete(self, body):
        """{"ids": [id, ...]}: delete those entities, points or constraints, and what depends on them (the
        desktop's delete). The origin cannot be deleted."""
        _only(body, {"ids"}, "delete")
        ids = _ids(body.get("ids"), "delete.ids")
        known = set(self.sk.points) | set(self.sk.entities) | {c["id"] for c in self.sk.constraints}
        for i, x in enumerate(ids):
            if x == ORIGIN:
                raise SketchError(f"delete.ids[{i}]: the origin cannot be deleted")
            if x not in known:
                raise SketchError(f"delete.ids[{i}]: no such item in the sketch")
        return self._step(lambda: self.sk.delete(ids))

    def construction(self, body):
        """{"ids": [entity id, ...], "value": bool (optional)}: set those entities' construction flag to `value`,
        or, without it, turn each one's flag over. A point entity is always construction and is refused."""
        _only(body, {"ids", "value"}, "construction")
        ids = _ids(body.get("ids"), "construction.ids")
        value = body.get("value")
        if value is not None and not isinstance(value, bool):
            raise SketchError("construction.value: must be true or false")
        for i, x in enumerate(ids):
            e = self.sk.entities.get(x)
            if e is None or e["type"] == "point":
                raise SketchError(f"construction.ids[{i}]: not a line, curve or text of the sketch")

        def flip():
            for x in ids:
                e = self.sk.entities[x]
                e["construction"] = (not e.get("construction", False)) if value is None else value
        return self._step(flip)

    # ------------------------------------------------------------------ constraints (I7.5)
    def constrain(self, body):
        """{"tool": a name of OPS.FIT_TOOLS, "picks": [point or entity id, ...]}: what the desktop's constraint tool
        makes of those picks (sketch_ops.constraints_for), as one step. A pick that is not a point or entity of the
        sketch, or picks the tool cannot use, are a SketchError. If the solve cannot meet a new constraint (or the
        sketch was solvable and no longer is) the sketch, its status and the undo and redo stacks are left as they
        were. A relation the sketch already holds (same kind, same items, any order) is not added again; when every one
        is already there nothing changes (no step) and the answer is {"accepted": true, "already": true, "kind":
        the tool, "made": [], "conflicts": []}; when only some are, only the new ones are added. A new constraint
        the solver reports bad or skipped (no equation for those items) is refused like a conflicting one. Returns
        {"accepted": bool, "made": [constraint ids] (those added), "conflicts": [constraint ids] (the new ones the
        solve could not meet or skipped, when not accepted)}, plus "already" and "kind" as above."""
        _only(body, {"tool", "picks"}, "constrain")
        tool = body.get("tool")
        if tool not in OPS.FIT_TOOLS:
            raise SketchError(f"constrain.tool: must be one of {', '.join(OPS.FIT_TOOLS)}")
        picks = _ids(body.get("picks"), "constrain.picks")
        for i, x in enumerate(picks):
            if x not in self.sk.points and x not in self.sk.entities:
                raise SketchError(f"constrain.picks[{i}]: no such point or entity in the sketch")
        self._not_dragging()
        made = OPS.constraints_for(self.sk, tool, picks)
        if not made:
            raise SketchError(f"constrain.picks: a {tool} constraint does not take these items")
        # a pair holds at most one relation of each kind: asking again for what is there changes nothing
        made = OPS.new_relations(self.sk, made)
        if not made:
            return {"accepted": True, "already": True, "kind": tool, "made": [], "conflicts": []}
        before_ids = {c["id"] for c in self.sk.constraints}
        before, status, redo = self.sk.to_dict(), self._status, list(self.redo_stack)
        new = self._step(lambda: [c["id"] for c in OPS.apply_constraints(self.sk, tool, made)])
        bad = sorted(OPS.unmet(self.sk, [i for i in new if i not in before_ids]))
        if bad or (status["ok"] and not self._status["ok"]):
            self.sk = Sketch.from_dict(before)
            self._status = status
            self.undo_stack.pop()
            self.redo_stack[:] = redo
            return {"accepted": False, "made": [], "conflicts": bad}
        return {"accepted": True, "made": [i for i in new if i not in before_ids], "conflicts": []}

    def unconstrain(self, body):
        """{"constraint": constraint id}: remove that one constraint (nothing else), as one step. (Not "id": a
        message's own "id" is the request id the answer echoes.)"""
        _only(body, {"constraint"}, "unconstrain")
        self._not_dragging()
        cid = body.get("constraint")
        if not isinstance(cid, str) or not any(c["id"] == cid for c in self.sk.constraints):
            raise SketchError("unconstrain.constraint: no such constraint in the sketch")
        self._step(lambda: self.sk.delete([cid]))

    def fits(self, body):
        """{"selection": [point or entity id, ...]}: the constraint tools that take that selection
        (sketch_ops.fits), in OPS.FIT_TOOLS order; nothing is changed."""
        _only(body, {"selection"}, "fits")
        sel = body.get("selection")
        if not isinstance(sel, list) or len(sel) > MAX_IDS or not all(isinstance(x, str) for x in sel):
            raise SketchError(f"fits.selection: must be a list of at most {MAX_IDS} ids")
        for i, x in enumerate(sel):
            if x not in self.sk.points and x not in self.sk.entities:
                raise SketchError(f"fits.selection[{i}]: no such point or entity in the sketch")
        return OPS.fits(self.sk, sel)

    # ------------------------------------------------------------------ dimensions, fillet, trim, use edge (I7.6)
    def _number(self, value, at, angle=False, positive=True):
        """A number from a message value: a number, or the text of an expression (freeshape.expr, with this
        session's variables; `angle` reads a bare number as degrees). SketchError naming `at` when it cannot be read."""
        if isinstance(value, str):
            if not 1 <= len(value) <= MAX_EXPR:
                raise SketchError(f"{at}: an expression of 1 to {MAX_EXPR} characters")
            try:
                v = parse_number(value, angle=angle, variables=self.variables, strict=True)
            except ExprError as e:
                raise SketchError(f"{at}: {e}") from None
            return _finite(v, at, positive=positive)
        return _finite(value, at, positive=positive)

    def _label(self, body, at):
        return _uv(body["pos"], f"{at}.pos") if body.get("pos") is not None else None

    def dimension(self, body):
        """{"picks": [id] or [id, id], "pos"?: [u, v], "kind"?: name, "value"?: number or expression}: add a dimension
        between the picked points / entities as the desktop's Dimension tool does (sketch_ops.dim_spec), as one step.
        One line: its length; one circle: diameter; one arc: radius; two lines: the angle, or, parallel, their distance;
        a point and a line or two points: a distance; two circles or arcs about one centre: an offset, the gap between
        them (the larger radius less the smaller); two points far apart in both directions take a horizontal or
        vertical distance when `pos` (where the number sits) lies beside their box. `kind` names the dimension instead
        (a client's chooser): distance, hdistance or vdistance for two points; distance for two lines that are not
        parallel (one end of the second from the first, sketch_ops.dim_spec); otherwise it must be what the picks give
        (sketch_ops.dim_kinds). (Not "type": that is the message's own field.) `value` (angle in degrees) defaults to
        the current measure; given, the geometry follows. A dimension that the other dimensions and constraints
        already fix, or that cannot be met, is a SketchError and nothing changes.
        Returns {"constraint": id, "type", "value", "expr": the text when it names a #variable}."""
        _only(body, {"picks", "pos", "kind", "value"}, "dimension")
        picks = body.get("picks")
        if not isinstance(picks, list) or not 1 <= len(picks) <= 2 or not all(isinstance(x, str) for x in picks):
            raise SketchError("dimension.picks: must be a list of one or two ids")
        for i, x in enumerate(picks):
            if x not in self.sk.points and x not in self.sk.entities:
                raise SketchError(f"dimension.picks[{i}]: no such point or entity in the sketch")
        if len(picks) == 2 and picks[0] == picks[1]:
            raise SketchError("dimension.picks: an item is named twice")
        pos = self._label(body, "dimension")
        want = body.get("kind")
        if want is not None and want not in DIMENSIONS:
            raise SketchError(f"dimension.kind: must be one of {', '.join(sorted(DIMENSIONS - {'offset'}))}")
        value = body.get("value")
        first, second = picks[0], picks[1] if len(picks) == 2 else None
        kinds = OPS.dim_kinds(self.sk, first, second)
        if want == "offset" and "offset" not in kinds:
            raise SketchError("dimension.kind: an offset dimension is the gap between two circles or arcs about one "
                              "centre; any other is made by the offset, and set with dimension.set")
        if not kinds:
            raise SketchError("dimension.picks: these items take no dimension")
        if want is not None and want not in kinds:
            raise SketchError(f"dimension.kind: these items take {' or '.join(kinds)}, not {want}")
        ctype, refs, measured = OPS.dim_spec(self.sk, first, second, pos, kind=want)
        text = value if isinstance(value, str) and has_vars(value) else None
        target = self._number(value, "dimension.value", angle=(ctype == "angle"), positive=(ctype != "angle")) \
            if value is not None else None
        if target is None and ctype != "angle" and float(measured) <= 0:
            raise SketchError("dimension.picks: the items are in the same place, give a value")
        made = {}

        def change():
            sk = self.sk
            sk.solve()
            dof_before = sk.status.get("dof", 0)
            c = sk.add_constraint(ctype, *refs, value=float(measured))
            if pos is not None:
                sk.place_dim(c, pos)
            sk.solve()
            if not sk.status.get("ok", True) or sk.status.get("dof", 0) >= dof_before:
                raise SketchError("dimension.picks: this is already set by other dimensions or constraints "
                                  "(it would over-define the sketch)")
            if target is not None:
                self._set_value(c["id"], target, text)
            made.update({"constraint": c["id"], "type": ctype, "value": float(target if target is not None else measured)})
            if text:
                made["expr"] = text
        self._step(change)
        return made

    def _set_value(self, cid, v, text):
        """Give constraint `cid` the value `v` (and the expression `text` when it names a variable), solve, and say
        so when the sketch cannot be solved with it. Inside a step: the step puts everything back."""
        cc = next(c for c in self.sk.constraints if c["id"] == cid)
        cc["value"] = float(v)
        if text and has_vars(text):
            cc["expr"] = text
        else:
            cc.pop("expr", None)
        self.sk.solve()
        if not self.sk.status.get("ok", True):
            raise SketchError(f"value: can't make that {v:g}, it doesn't fit with the other dimensions and "
                              "constraints")

    def dimension_set(self, body):
        """{"constraint": a dimension's id, "value"?: number or expression, "pos"?: [u, v]}: change a dimension's value
        (an expression that names a #variable is kept as its text and follows the variable) and / or move its label,
        as one step. The geometry follows the value. A value the other dimensions and constraints do not allow is a
        SketchError and the sketch is exactly as before. Returns {"constraint", "value", "expr"?}."""
        _only(body, {"constraint", "value", "pos"}, "dimension.set")
        cid = body.get("constraint")
        c = next((c for c in self.sk.constraints if c["id"] == cid), None) if isinstance(cid, str) else None
        if c is None or c["type"] not in DIMENSIONS:
            raise SketchError("dimension.set.constraint: no such dimension in the sketch")
        if "value" not in body and "pos" not in body:
            raise SketchError("dimension.set: give a value or a pos")
        pos = self._label(body, "dimension.set")
        value = body.get("value")
        text = value if isinstance(value, str) else None
        v = self._number(value, "dimension.set.value", angle=(c["type"] == "angle"),
                         positive=(c["type"] != "angle")) if value is not None else None
        if v is not None and c["type"] == "angle" and abs(math.sin(math.radians(v))) < 1e-9 \
                and math.cos(math.radians(v)) > 0 and any(
                    set(c["refs"]) == {line, pat.get("line2")} for line, pat in OPS.pattern_lines(self.sk).items()):
            # the step of a circular pattern (the angle between its two lines): as when the pattern is made
            raise SketchError("dimension.set.value: a pattern's step of 0 would put every copy on its original")
        out = {}

        def change():
            cc = next(x for x in self.sk.constraints if x["id"] == cid)
            if pos is not None:
                self.sk.place_dim(cc, pos)
            if v is not None:
                self._set_value(cid, v, text)
            out.update({"constraint": cid, "value": float(cc["value"])})
            if cc.get("expr"):
                out["expr"] = cc["expr"]
        self._step(change)
        return out

    def fillet(self, body):
        """{"point": a corner point's id, "radius": number or expression}: round the corner where exactly two lines meet
        (sketch_ops.fillet_corner), as one step. The new arc is tangent to both lines and carries a radius dimension
        (which keeps the expression when it names a #variable). Returns {"arc": id, "constraint": the radius
        dimension's id}."""
        _only(body, {"point", "radius"}, "fillet")
        pid = body.get("point")
        if isinstance(pid, str) and pid in self.sk.entities and self.sk.entities[pid]["type"] == "point":
            pid = self.sk.entities[pid]["p"]                    # a point entity stands for its point
        if not isinstance(pid, str) or pid not in self.sk.points:
            raise SketchError("fillet.point: no such point in the sketch")
        radius = body.get("radius")
        r = self._number(radius, "fillet.radius")
        text = radius if isinstance(radius, str) and has_vars(radius) else None
        out = {}

        def change():
            aid = OPS.fillet_corner(self.sk, pid, r)
            rc = next(c for c in reversed(self.sk.constraints) if c["type"] == "radius" and c["refs"] == [aid])
            if text:
                rc["expr"] = text
            out.update({"arc": aid, "constraint": rc["id"]})
        self._step(change)
        return out

    def trim(self, body):
        """{"entity": an entity's id, "at": [u, v]}: remove the piece of the entity under `at` as the desktop's Trim tool
        does (sketch_ops.trim): a line is cut back to its neighbouring crossings with other lines, circles and arcs
        and the rest stays as up to two lines; a circle or arc goes whole. One step. Returns {"removed": id, "made":
        [ids of the lines left]}."""
        _only(body, {"entity", "at"}, "trim")
        eid = body.get("entity")
        e = self.sk.entities.get(eid) if isinstance(eid, str) else None
        if e is None or e["type"] == "point":
            raise SketchError("trim.entity: not a line or curve of the sketch")
        uv = _uv(body.get("at"), "trim.at")
        out = {}
        self._step(lambda: out.update(OPS.trim(self.sk, eid, uv)))
        return out

    def extend(self, body):
        """{"line": a line's id, "end": "p1" | "p2"}: lengthen that end of the line to the nearest crossing beyond it
        (sketch_ops.extend). One step. Returns {"point", "target", "from", "to"}. A line with nothing to reach is an
        error and the sketch stays as it was."""
        _only(body, {"line", "end"}, "extend")
        lid = body.get("line")
        e = self.sk.entities.get(lid) if isinstance(lid, str) else None
        if e is None or e["type"] != "line":
            raise SketchError("extend.line: not a line of the sketch")
        end = body.get("end")
        if end not in ("p1", "p2"):
            raise SketchError("extend.end: must be p1 or p2")
        out = {}

        def change():
            got = OPS.extend(self.sk, lid, end)
            if got is None:
                raise SketchError("extend: nothing lies beyond that end to reach")
            out.update(got)
        self._step(change)
        return out

    TEXT_FIELDS = {"text", "size", "font", "bold", "italic", "angle"}

    def _text_values(self, body, at, need_text):
        """The checked text fields of `body` that are present: text (1 to MAX_TEXT characters), size (> 0), font (a
        family name), bold, italic (bool), angle (degrees)."""
        vals = {}
        if "text" in body or need_text:
            t = body.get("text")
            if not isinstance(t, str) or not 1 <= len(t) <= MAX_TEXT:
                raise SketchError(f"{at}.text: must be text of 1 to {MAX_TEXT} characters")
            vals["text"] = t
        if "size" in body:
            vals["size"] = _finite(body["size"], f"{at}.size", positive=True)
        if "font" in body:
            f = body["font"]
            if not isinstance(f, str) or not 1 <= len(f) <= MAX_FONT or not f.isprintable():
                raise SketchError(f"{at}.font: must be a font family name of 1 to {MAX_FONT} characters")
            vals["font"] = f
        for k in ("bold", "italic"):
            if k in body:
                if not isinstance(body[k], bool):
                    raise SketchError(f"{at}.{k}: must be true or false")
                vals[k] = body[k]
        if "angle" in body:
            vals["angle"] = _finite(body["angle"], f"{at}.angle")
        return vals

    def _text_reply(self, eid):
        e = self.sk.entities[eid]
        used = font_used(e["font"], e["bold"], e["italic"])
        return {"entity": eid, "point": e["p"], "font": e["font"], "used": used,
                "fallback": used.casefold() != str(e["font"]).casefold()}

    def add_text(self, body):
        """{"at": [u, v], "text": 1 to MAX_TEXT characters, "size"?: mm > 0 (default 10), "font"?: family (default
        "Arial"), "bold"?, "italic"?: bool, "angle"?: degrees}: add a text with its bottom-left at `at` (a new point
        there), as one step. A font the server does not have draws with the fallback OpenCascade picks. Returns
        {"entity", "point", "font": as asked, "used": the family drawn, "fallback": bool}."""
        _only(body, {"at"} | self.TEXT_FIELDS, "add_text")
        uv = _uv(body.get("at"), "add_text.at")
        vals = self._text_values(body, "add_text", True)
        out = {}

        def change():
            eid = self.sk.add_text(self.sk.add_point(*uv), **vals)
            out.update(self._text_reply(eid))
        self._step(change)
        return out

    def set_text(self, body):
        """{"entity": a text's id, plus any of "text", "size", "font", "bold", "italic", "angle" as add_text takes
        them}: change those fields of the text, as one step. Returns as add_text."""
        _only(body, {"entity"} | self.TEXT_FIELDS, "set_text")
        eid = body.get("entity")
        e = self.sk.entities.get(eid) if isinstance(eid, str) else None
        if e is None or e["type"] != "text":
            raise SketchError("set_text.entity: not a text of the sketch")
        vals = self._text_values(body, "set_text", False)
        if not vals:
            raise SketchError("set_text: give at least one of text, size, font, bold, italic, angle")
        out = {}

        def change():
            self.sk.entities[eid].update(vals)
            out.update(self._text_reply(eid))
        self._step(change)
        return out

    USE_EDGE_FIELDS = {"pick", "construction"}

    IMPORT_KINDS = (".dxf", ".svg")

    def import_file(self, name, data, scale=1.0, origin=None):
        """Insert the curves of a DXF or SVG file into the sketch as one step (the desktop's Insert DXF/SVG, through
        sketchimport). `name` is shown and decides the reader by its extension: only what follows its last `/` or `\\`
        is used, and nothing is opened by name; `data` is the file's bytes. `scale` > 0 multiplies the file's
        millimetres; `origin` (u, v) puts the centre of the curves' box there, None keeps the file's own origin.
        A file that is neither readable nor of a kind we read, or that gives no curve, is a SketchError and the
        sketch stays as it was. Returns {"name", "entities": [ids], "made", "input", "dropped_short",
        "dropped_duplicate", "open_ends", "bbox", "skipped"}."""
        from . import sketchimport as SI
        base = "".join(ch for ch in str(name).replace("\\", "/").rsplit("/", 1)[-1] if ch.isprintable())[:100]
        ext = base[base.rfind("."):].lower() if "." in base else ""
        if ext not in self.IMPORT_KINDS:
            raise SketchError("import: the file must be a DXF or an SVG (a name ending in .dxf or .svg)")
        scale = self._number(scale, "import.scale")
        if origin is not None:
            origin = _uv(origin, "import.at")
        try:
            if ext == ".dxf":
                from . import dxfimport
                try:
                    text = data.decode("utf-8")
                except UnicodeDecodeError:
                    text = data.decode("cp1252", "replace")
                if "\n" not in text and "\r" not in text:
                    raise ValueError("Not a readable DXF file")
                prims, rep = dxfimport.read(text)
            else:
                from . import svgimport
                prims, rep = svgimport.read(data)
        except SketchError:
            raise
        except (ValueError, RuntimeError) as e:
            raise SketchError(f"import: {e}") from None
        if not prims:
            raise SketchError("import: the file has no curve to add")
        out = {"name": base}

        def change():
            ids, got = SI.insert(self.sk, prims, scale=scale, origin=origin or (0, 0), use_file_origin=origin is None)
            if not ids:
                raise SketchError("import: the file has no curve to add")
            out.update({"entities": list(ids), "made": got["made"], "input": got["input"],
                        "dropped_short": got["dropped_short"], "dropped_duplicate": got["dropped_duplicate"],
                        "open_ends": len(got["open_ends"]), "bbox": got["bbox"], "skipped": rep.get("skipped", {})})
        self._step(change)
        return self._json_safe(out)

    @staticmethod
    def _json_safe(x):
        if isinstance(x, dict):
            return {str(k): SketchSession._json_safe(v) for k, v in x.items()}
        if isinstance(x, (list, tuple)):
            return [SketchSession._json_safe(v) for v in x]
        if hasattr(x, "tolist"):
            return x.tolist()
        return x

    def use_edge_pick(self, body):
        """Check a sketch.use_edge body, as far as this session can, and give the edge pick to ask the engine's
        project_edge about: {"pick": {"part": id, "index": 1-based, "kind"?: "edge", "want"?: ["edge"]} (an
        `edges[].pick` of sketch.opened), "construction"?: bool (default true)}."""
        _only(body, self.USE_EDGE_FIELDS, "use_edge")
        pick = body.get("pick")
        _only(pick, {"part", "index", "kind", "want"}, "use_edge.pick")
        part, index = pick.get("part"), pick.get("index")
        if not isinstance(part, str) or not 1 <= len(part) <= 64:
            raise SketchError("use_edge.pick.part: must be a part id")
        if isinstance(index, bool) or not isinstance(index, int) or not 1 <= index <= 10 ** 6:
            raise SketchError("use_edge.pick.index: must be a whole number from 1")
        if pick.get("kind", "edge") != "edge":
            raise SketchError("use_edge.pick.kind: must be edge")
        if "construction" in body and not isinstance(body["construction"], bool):
            raise SketchError("use_edge.construction: must be true or false")
        return {"part": part, "kind": "edge", "index": index, "want": ["edge"]}

    def use_edge(self, body, got, plane=None):
        """Add the model edge the engine's project_edge answered (`got`: {"kind", "entity", "ref"}) as fixed geometry
        with its reference stored as `src`, so it follows the part, as the desktop's Use tool does
        (sketch_ops.add_projected_edge), as one step; `body` as use_edge_pick takes it. The copy is construction
        unless "construction" is false. An edge already in the sketch is not added twice: its entity is returned, with
        its construction flag set only if the message gave one; if that changes nothing there is no step.
        `plane` is the plane reference `got` was projected on: when the sketch has moved since (sketch.plane from
        another socket of the client while the engine worked), the edge is refused, not added where the old plane
        saw it. Returns {"entity": the id, "points": [its point ids], "reused": bool}."""
        self.use_edge_pick(body)
        if plane is not None and plane != self.plane:
            raise SketchError("pick: the sketch's plane has changed since this edge was picked; pick the edge again")
        cons = body.get("construction", True)
        kind, ent = got.get("kind"), got.get("entity") or {}
        if kind == "line":
            tup = ("line", np.array(ent["a"], float), np.array(ent["b"], float))
        elif kind == "circle":
            tup = ("circle", np.array(ent["c"], float), float(ent["r"]))
        elif kind == "arc":
            tup = ("arc", np.array(ent["c"], float), np.array(ent["p1"], float), np.array(ent["p2"], float))
        elif kind == "point":
            tup = ("point", np.array(ent["p"], float))
        else:
            raise SketchError("use_edge.pick: that edge cannot be used here")
        self._not_dragging()
        before, redo, used = self.sk.to_dict(), list(self.redo_stack), self.used
        out = {}

        def change():
            sk = self.sk
            eid, reused = OPS.add_projected_edge(sk, tup, cons)
            if reused is None and eid in sk.entities and got.get("ref") is not None:
                sk.entities[eid]["src"] = got["ref"]
            elif reused is None:                                 # a fixed point, or a copy with no reference
                out["used"] = eid
            if reused is not None and "construction" in body:
                e = sk.entities[reused]
                e["construction"] = bool(cons)
                e.pop("helper", None)
            e = sk.entities.get(eid)
            pts = [eid] if eid in sk.points else (sk.entity_points(eid) if e else [])
            out.update({"entity": eid, "points": list(pts), "reused": reused is not None})
        try:
            self._step(change)
        except SketchError:
            out.pop("used", None)
            raise
        made = out.pop("used", None)
        if made is not None:
            self.used = used | {made}
        if out["reused"] and self.sk.to_dict() == before:        # nothing changed: no step
            self.undo_stack.pop()
            self.redo_stack[:] = redo
        return out

    # ------------------------------------------------------------------ mirror and patterns (I14.1)
    def _copy_ids(self, body):
        """The entity ids a mirror or pattern copies: a list of 1 to MAX_IDS ids, each an entity of the sketch
        (a point id is refused: the desktop copies only the entities of its selection)."""
        ids = _ids(body.get("ids"), "ids")
        for i, x in enumerate(ids):
            if x not in self.sk.entities:
                raise SketchError(f"ids[{i}]: no such entity in the sketch")
        return ids

    def _copy_line(self, body, ids, what):
        """The mirror or direction line: a line of the sketch that is not one of `ids`, with a length."""
        lid = body.get("line")
        e = self.sk.entities.get(lid) if isinstance(lid, str) else None
        if e is None or e["type"] != "line":
            raise SketchError(f"line: must be the id of a line of the sketch to {what}")
        if lid in ids:
            raise SketchError(f"line: the line to {what} is one of the ids to copy")
        if float(np.linalg.norm(self.sk.P(e["p1"]) - self.sk.P(e["p2"]))) < 1e-9:
            raise SketchError("line: the line has no length")
        return lid

    def _copy_count(self, body, default):
        v = self._number(body.get("count", default), "count", positive=False)
        n = int(round(v))
        if not 2 <= n <= MAX_PATTERN_COUNT:
            raise SketchError(f"count: must be a whole number from 2 to {MAX_PATTERN_COUNT}")
        return n

    def _copy_room(self, ids, copies, extra=0):
        """Refuse, before anything is copied, a pattern whose copies (and the `extra` points and construction lines
        of its own a live pattern adds) would not fit MAX_ITEMS, or would bring what the sketch's patterns hold
        past MAX_PATTERN_POINTS points."""
        pts = {p for i in ids for p in self.sk.entity_points(i)}
        if len(self.sk.points) + len(self.sk.entities) + copies * (len(ids) + len(pts)) + extra > MAX_ITEMS:
            raise SketchError(f"count: the copies would make the sketch hold more than {MAX_ITEMS} points and "
                              "entities")
        # every pattern of the sketch is solved together, so what they hold between them is what counts
        held = sum(1 for c in self.sk.constraints if c["type"] in ("pattern", "cpattern"))
        if held + copies * len(pts) > MAX_PATTERN_POINTS:
            raise SketchError(f"count: the patterns of a sketch hold at most {MAX_PATTERN_POINTS} copied points "
                              f"between them, and {copies} {'copy' if copies == 1 else 'copies'} of this "
                              f"selection would make it "
                              f"{held + copies * len(pts)}; pattern fewer or simpler items")

    @staticmethod
    def _pattern_of(sk, new):
        """The id of the live pattern (its first construction line) whose copies are `new`."""
        return next(k for k, pat in OPS.pattern_lines(sk).items() if pat.get("copies") == new)

    def _copy_run(self, body, build):
        """Run `build(sk)` (which makes the copies on `sk` and returns the `made` dict) as one step, or, when
        body["preview"] is true, on a copy of the sketch: then nothing of the session changes (no step, no status,
        neither stack) and the answer is {"made", "outlines"}, the outline of each new entity (Sketch.polylines(eid, 24),
        sketch coordinates; text gives one per glyph outline), in the order of made["entities"]. Ids are the sketch's
        next free numbers either way, so a preview names the entities the real call makes."""
        preview = body.get("preview", False)
        if not isinstance(preview, bool):
            raise SketchError("preview: must be true or false")
        if not preview:
            def change():
                self.sk = Sketch.from_dict(self.sk.to_dict())      # next free numbers, as the preview has them
                return build(self.sk)
            return self._step(change)
        self._not_dragging()
        work = self.sk.copy()
        try:
            made = build(work)
            self._check_size(work)
            work.solve()
            self._check_finite(work)
            outlines = [[[float(x), float(y)] for x, y in line] for eid in made["entities"]
                        for line in work.polylines(eid, 24)]
        except SketchError:
            raise
        except (ValueError, KeyError, IndexError, TypeError, ZeroDivisionError, ArithmeticError) as e:
            raise SketchError(str(e) if isinstance(e, ValueError) and str(e) else
                              f"the change could not be made ({type(e).__name__})") from None
        return {"made": made, "outlines": outlines}

    def mirror(self, body):
        """{"ids": [entity id, ...], "line": a line's id, "preview"?: bool}: mirror the entities about the line
        (sketch_ops.mirror: linked to their sources by symmetric constraints, equal for circles, points on the line
        shared), as one step. Returns made {"entities": [the new ids]}; with preview true {"made", "outlines"} and
        nothing changes."""
        _only(body, {"ids", "line", "preview"}, "mirror")
        ids = self._copy_ids(body)
        line = self._copy_line(body, ids, "mirror about")
        return self._copy_run(body, lambda sk: {"entities": OPS.mirror(sk, ids, line)})

    def offset(self, body):
        """{"entity": a line's, arc's or circle's id, "distance": number or expression, "both"?: bool, "preview"?: bool}:
        offset the whole chain of lines and arcs the entity is in, or the circle (sketch_ops.offset, the desktop's
        Offset tool), as one step. A positive distance goes outward on a closed chain and a circle, and to the left of
        an open chain's direction; a negative one to the other side; `both` makes both sides, driven by the one
        dimension. The copies are held by one `offset` dimension of |distance| (which keeps the expression when it
        names a #variable and is positive). Returns made {"entities": [the new ids], "constraint": the offset
        dimension's id}; with preview true {"made", "outlines"} and nothing changes."""
        _only(body, {"entity", "distance", "both", "preview"}, "offset")
        eid = body.get("entity")
        e = self.sk.entities.get(eid) if isinstance(eid, str) else None
        if e is None or e["type"] not in ("line", "arc", "circle"):
            raise SketchError("offset.entity: must be the id of a line, arc or circle of the sketch")
        distance = body.get("distance")
        d = self._number(distance, "offset.distance", positive=False)
        if abs(d) < 1e-9:
            raise SketchError("offset.distance: must not be 0")
        both = body.get("both", False)
        if not isinstance(both, bool):
            raise SketchError("offset.both: must be true or false")
        text = distance if isinstance(distance, str) and has_vars(distance) and d > 0 else None

        def build(sk):
            try:
                new = OPS.offset(sk, eid, d, both=both)
            except ValueError as err:
                raise SketchError(f"offset.distance: {err}") from None
            c = next(c for c in reversed(sk.constraints) if c["type"] == "offset")
            if text:
                c["expr"] = text
            return {"entities": new, "constraint": c["id"]}
        return self._copy_run(body, build)

    def linear_pattern(self, body):
        """{"ids": [...], "line": the direction line, "at": [u, v] the tapped point (it picks the side of the line the
        copies go towards: sketch_ops.pattern_direction), "count"?: whole number or expression (default 3, 2 to
        MAX_PATTERN_COUNT, and no more copied points than MAX_PATTERN_POINTS), "spacing"?: number or expression
        (default sketch_ops.pattern_spacing with `floor`; negative goes the other way, zero is refused),
        "floor"?: number (default 0), "preview"?: bool}: a live pattern of count - 1 copies, spacing apart along
        the direction (sketch_ops.linear_pattern, as the desktop makes it), as one step: a construction line one
        step long from the first entity's first point, kept parallel to `line`, its length dimensioned, and every
        copied point held its number of steps along it from its original by a "pattern" constraint. Returns made
        {"entities": the copies, "count", "spacing", "direction": [du, dv], "pattern": the construction line's
        id}; with preview {"made", "outlines"}."""
        _only(body, {"ids", "line", "at", "count", "spacing", "floor", "preview"}, "linear_pattern")
        ids = self._copy_ids(body)
        line = self._copy_line(body, ids, "pattern along")
        uv = _uv(body.get("at"), "at")
        n = self._copy_count(body, 3)
        floor = self._number(body.get("floor", 0), "floor", positive=False)
        if floor < 0:
            raise SketchError("floor: must be 0 or more")
        d = OPS.pattern_direction(self.sk, ids, line, uv)
        spacing = self._number(body["spacing"], "spacing", positive=False) if "spacing" in body \
            else OPS.pattern_spacing(self.sk, ids, d, floor)
        if abs(spacing) < 1e-9:
            raise SketchError("spacing: must not be 0")
        self._copy_room(ids, n - 1, extra=2)                  # the pattern line and its far end
        direction = [float(d[0]), float(d[1])]

        def build(sk):
            new = OPS.linear_pattern(sk, ids, d, n, spacing, along=line)
            return {"entities": new, "count": n, "spacing": float(spacing), "direction": direction,
                    "pattern": self._pattern_of(sk, new)}
        return self._copy_run(body, build)

    def circular_pattern(self, body):
        """{"ids": [...], "centre": [u, v] or {"at": [u, v], "point": id} (the pattern turns about that point and
        follows it; a bare position gets a point of its own there, or the point already there), "count"?: (default
        6, 2 to MAX_PATTERN_COUNT, and no more copied points than MAX_PATTERN_POINTS), "angle"?: degrees, a number
        or expression (default 360; negative is clockwise; an angle that would put every copy on its original is
        refused), "preview"?: bool}: a live pattern of
        count - 1 copies turned about the centre (sketch_ops.circular_pattern, as the desktop makes it: 360 divides
        by the count, any other angle by the count less one), as one step: two construction lines from the centre,
        one step apart, with an angle dimension between them, and every copied point held its number of steps round
        from its original by a "cpattern" constraint. Returns made {"entities": the copies, "count", "angle",
        "centre": [u, v], "pattern": the first construction line's id}; with preview {"made", "outlines"}."""
        _only(body, {"ids", "centre", "count", "angle", "preview"}, "circular_pattern")
        ids = self._copy_ids(body)
        uv, pid = self._parse_pick(body.get("centre"), "centre")
        centre = [float(v) for v in self.sk.P(pid)] if pid is not None else uv
        n = self._copy_count(body, 6)
        angle = self._number(body.get("angle", 360.0), "angle", angle=True, positive=False)
        full = abs(abs(angle) - 360) < 1e-9
        step = math.radians(angle) / (n if full else n - 1)
        if abs(math.sin(step)) < 1e-9 and math.cos(step) > 0:
            raise SketchError("angle: the copies would all lie on top of each other, use a different angle")
        pts = [q for i in ids for q in self.sk.entity_points(i)]
        if all(float(np.linalg.norm(self.sk.P(q) - np.asarray(centre, float))) <= 1e-6 for q in pts):
            raise SketchError("centre: pick a centre away from the entities to pattern")
        self._copy_room(ids, n - 1, extra=4)                  # two construction lines, the centre, one far end

        def build(sk):
            new = OPS.circular_pattern(sk, ids, centre, n, angle, centre_point=pid)
            return {"entities": new, "count": n, "angle": float(angle), "centre": centre,
                    "pattern": self._pattern_of(sk, new)}
        return self._copy_run(body, build)

    # ------------------------------------------------------------------ undo
    def undo(self):
        self._not_dragging()
        if not self.undo_stack:
            raise SketchError("nothing to undo")
        self.redo_stack.append(self._snap())
        self._restore(self.undo_stack.pop())
        self.changes += 1

    def redo(self):
        self._not_dragging()
        if not self.redo_stack:
            raise SketchError("nothing to redo")
        self.undo_stack.append(self._snap())
        self._restore(self.redo_stack.pop())
        self.changes += 1

    def draft(self):
        """What a hosted draft keeps of the session (I4.4): {"name", "plane", "sketch"}, as sketch.state shows them."""
        return {"name": self.name, "plane": copy.deepcopy(self.plane), "sketch": self.sk.to_dict()}

    def restore_draft(self, data):
        """Put a hosted draft (`draft()`'s dict) into the session as ONE undo step, so undo goes back to the sketch as
        it was opened. Its plane comes with it (the caller asks for that plane's frame when it moved). A draft
        that shows what the session already shows adds no step. SketchError for a draft that is not a sketch."""
        self._not_dragging()
        if not isinstance(data, dict) or not isinstance(data.get("sketch"), dict):
            raise SketchError("the draft holds no sketch")
        plane = data.get("plane", self.plane)
        if data["sketch"] == self.sk.to_dict() and plane == self.plane:
            return False
        try:
            restored = Sketch.from_dict(data["sketch"])
        except (ValueError, KeyError, IndexError, TypeError) as e:
            raise SketchError(f"the draft holds no sketch ({type(e).__name__})") from None
        self._check_size(restored)
        self._push_undo(self._snap())
        self.sk, self.plane = restored, copy.deepcopy(plane)
        work = self.sk.copy()
        work.solve()
        self._status = status_of(work)
        return True

    def _restore(self, d):
        self.sk = Sketch.from_dict(d)          # exactly the state the step started from
        if isinstance(d, _Snap):               # and the plane it lay on then (the caller asks for its frame)
            self.plane, self.used = d.plane, d.used
        work = self.sk.copy()
        work.solve()
        self._status = status_of(work)


    # ------------------------------------------------------------------ drag (I7.4)
    def _not_dragging(self):
        if self.drag is not None:
            raise SketchError("a drag is in progress; end it first")

    def drag_begin(self, body):
        """{"point": id | "entity": id, "at": [u, v]}: start dragging a point or an entity from `at`. The sketch
        stays as it is until drag_end. Returns {"follow"}: how the sketch moves from here (see drag_move)."""
        _only(body, {"point", "entity", "at"}, "drag")
        self._not_dragging()
        if ("point" in body) == ("entity" in body):
            raise SketchError("drag: name either point or entity")
        start = _uv(body.get("at"), "drag.at")
        kind = "point" if "point" in body else "entity"
        item = body[kind]
        table = self.sk.points if kind == "point" else self.sk.entities
        if not isinstance(item, str) or item not in table:
            raise SketchError(f"drag.{kind}: no such {kind} in the sketch")
        if item == ORIGIN:
            raise SketchError("drag.point: the origin cannot be moved")
        if kind == "entity" and self.sk.entities[item]["type"] == "point":
            item = self.sk.entities[item].get("p", item)       # a point entity is dragged by its point
            kind = "point"
        solver = SketchDrag(self.sk, kind, item, start)
        self.drag = {"solver": solver, "orig": self.sk.to_dict(), "cur": None}
        return {"follow": self._follow(solver)}

    @staticmethod
    def _follow(solver):
        points, radii = solver.follow()
        return {"points": points, "radii": radii}

    def drag_move(self, body):
        """{"at": [u, v], "t"?: the client's send time}: move the dragged item to where the pointer is, or as near as the
        constraints let it, with what it is joined to (freeshape/sketch_drag.py; the desktop's Sketcher.mouse_drag does
        the same). Returns {"t", "at", "solve_ms", "points": {id: [u, v]}, "radii": {entity id: r}, "held": bool,
        "follow": {"points": {id: [du/dx, dv/dx, du/dy, dv/dy]}, "radii": {id: [dr/dx, dr/dy]}}}: `held` true when the
        item is not where the pointer has it; `follow` says how everything goes on moving with the pointer, so a client
        can draw the next moves before their answers. Does not change the sketch; drag_end keeps the last result."""
        _only(body, {"at", "t"}, "drag")
        d = self.drag
        if d is None:
            raise SketchError("no drag is in progress")
        uv = _uv(body.get("at"), "drag.at")
        t = body.get("t")
        if t is not None:
            t = _finite(t, "drag.t")
        began = time.perf_counter()
        solver = d["solver"]
        solver.move(uv)
        cur = d["cur"] = solver.result(Sketch.from_dict(d["orig"]))
        follow = self._follow(solver)
        self.drag_solves += 1
        return {"t": t, "at": uv, "solve_ms": max(time.perf_counter() - began, 1e-6) * 1000.0,
                "points": {k: [float(x) for x in p] for k, p in cur.points.items()},
                "radii": {k: float(e["r"]) for k, e in cur.entities.items() if "r" in e},
                "held": solver.held, "follow": follow}

    @staticmethod
    def _same(orig, cur):
        """True when `cur` (a solved Sketch) has every point and radius of `orig` (a dict) to within 1e-6 mm."""
        for k, p in orig["points"].items():
            if max(abs(float(a) - float(b)) for a, b in zip(p, cur.points[k])) > 1e-6:
                return False
        return all(abs(float(e["r"]) - float(cur.entities[k]["r"])) <= 1e-6
                   for k, e in orig["entities"].items() if "r" in e)

    def drag_end(self, cancel=False):
        """End the drag. The last solved position becomes the sketch as ONE undo step; a drag that never moved
        anything, or left everything where it was, changes nothing and adds no step. `cancel` drops the result."""
        d, self.drag = self.drag, None
        if d is None:
            raise SketchError("no drag is in progress")
        if cancel or d["cur"] is None or self._same(d["orig"], d["cur"]):
            return
        self._push_undo(self._snap())
        self.sk = d["cur"]
        self.sk.solve(iters=0)                                 # the status only: a drag leaves the constraints met
        self._status = status_of(self.sk)
