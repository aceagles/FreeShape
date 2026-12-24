"""A relation dialog session, without Qt (I2.4): the relation being added or edited in an Assembly, its two mates and
its preview.

The desktop's RelationDialog (freeshape/ui/assembly_ui.py) keeps its widgets; the server keeps one RelationSession per
open relation dialog in the Assembly tab's engine worker (engine.executor.AssemblyTab, the `relation_dialog_*`
requests of contract.Engine) and serves it on .../tabs/<tab>/relations/dialog (serve.py), beside mate_session.py.

The session edits a deep copy of the relation. A relation's two sides are mates, each with the freedom of the kind the
type needs on that side (A.RELATION_TYPES: "rotation" or "translation"). `offered(side)` lists the mates a side can
take; `apply` refuses, naming the key, a mate that is not one of them. A same_mate type (screw) has one mate field,
`mate_a`; `mate_b` sets the same mate. `preview_detached()` adds the relation to the Assembly as accept would (its
phase captured at the current Mate values, so nothing moves), solves, reads what the solver says and puts everything
back, so the committed Assembly is never left in a preview. Accept is the caller's: `result()` gives the edit,
`add_relation` (new) or `replace_relation` (edited)."""
from __future__ import annotations

import copy
import math
import re

from . import assembly as A
from .mate_session import MAX_NAME, VALUE_LABELS, value_unit

NEED_BOTH = "Pick a mate for each side first."
NEED_ONE = "Pick a cylindrical mate first."
NEED_A_MATE = "Add a mate before adding a relation"

OPTIONS = ("type", "name", "mate_a", "mate_b", "dof_a", "dof_b", "ratio", "reverse")    # an update's keys, in order
SIDES = ("a", "b")
_DEFAULT = re.compile(r"^(.*) (\d+)$")


class RelationSessionError(Exception):
    """A request the dialog refuses; the message names the key it concerns."""


def mate_freedoms(mate, kind):
    """The freedoms of `mate` of one kind (A.DOF_KINDS), in MATE_VALUE_DOFS order."""
    return [d for d in A.MATE_VALUE_DOFS.get(mate["type"], ()) if A.dof_kind(d) == kind]


def can_start(doc):
    """Whether a relation dialog can open on `doc`: it needs a mate with a freedom."""
    return any(A.MATE_VALUE_DOFS.get(m["type"]) for m in doc.mates)


class RelationSession:
    """See the module docstring. `relation` is copied; `is_new` says whether accept adds it or replaces the stored
    relation of its id."""

    def __init__(self, doc, relation, is_new):
        self.doc = doc
        self.rel = copy.deepcopy(relation)
        self.is_new = bool(is_new)
        self.sel = {s: (self.rel.get(s) or {}).get("mate") for s in SIDES}
        self.dof = {s: (self.rel.get(s) or {}).get("dof") for s in SIDES}
        for s in SIDES:
            if self.sel[s] is None or doc.mate(self.sel[s]) is None:
                self.sel[s] = self.dof[s] = None

    @classmethod
    def start(cls, doc, rtype=None, relation=None):
        """A session for a new relation of `rtype` or for the stored relation of id `relation` (then `rtype` is
        ignored). RelationSessionError for an unknown type or relation, or an Assembly with no mate to relate."""
        if relation is not None:
            r = doc.relation(relation)
            if r is None:
                raise RelationSessionError(f"no relation {relation!r} in “{doc.name}”")
            return cls(doc, r, False)
        if rtype not in A.RELATION_TYPES:
            raise RelationSessionError(f"type: not a relation type ({', '.join(A.RELATION_TYPES)})")
        if not can_start(doc):
            raise RelationSessionError(NEED_A_MATE)
        return cls(doc, doc.make_relation(rtype), True)

    # ------------------------------------------------------------------ what a side can take
    @property
    def spec(self):
        return A.RELATION_TYPES[self.rel["type"]]

    def _fits(self, mate, side, rtype=None):
        """Whether `mate` has a freedom for `side` of `rtype` (the session's own by default); a same_mate type needs
        a freedom of each kind, so a cylindrical mate is the one a screw takes."""
        spec = A.RELATION_TYPES[rtype or self.rel["type"]]
        sides = SIDES if spec.get("same_mate") else (side,)
        return all(mate_freedoms(mate, spec[s]) for s in sides)

    def offered(self, side):
        """[mate] the mates `side` can take under the session's type, in the Assembly's order."""
        return [m for m in self.doc.mates if self._fits(m, side)]

    def freedoms(self, side):
        """The freedoms of the mate on `side` of the kind that side needs ([] while it has none)."""
        m = self.doc.mate(self.sel[side]) if self.sel[side] else None
        return mate_freedoms(m, self.spec[side]) if m is not None else []

    def _fix_dofs(self):
        """Each side's freedom is its chosen one when the mate has it, else the first of its kind."""
        for s in SIDES:
            opts = self.freedoms(s)
            if self.dof[s] not in opts:
                self.dof[s] = opts[0] if opts else None

    # ------------------------------------------------------------------ changing it
    def set_type(self, t):
        """Change the type. A side whose mate does not fit the new type is cleared; leaving a same_mate type clears
        side b (the mate stays in a). A new relation whose name is still a default one takes the new type's."""
        if t not in A.RELATION_TYPES:
            raise RelationSessionError(f"type: not a relation type ({', '.join(A.RELATION_TYPES)})")
        old = self.rel["type"]
        self.rel["type"] = t
        spec = self.spec
        if spec.get("same_mate"):
            keep = next((m for m in (self.sel["a"], self.sel["b"]) if m and self._fits(self.doc.mate(m), "a")), None)
            self.sel = {"a": keep, "b": keep}
            self.dof = {"a": None, "b": None}
        else:
            if A.RELATION_TYPES[old].get("same_mate"):
                self.sel["b"] = self.dof["b"] = None
            for s in SIDES:
                if self.sel[s] and not self._fits(self.doc.mate(self.sel[s]), s):
                    self.sel[s] = self.dof[s] = None
        self._fix_dofs()
        if self.is_new:
            m = _DEFAULT.match(str(self.rel.get("name") or ""))
            if m is not None and m.group(1) in [v["label"] for v in A.RELATION_TYPES.values()]:
                self.rel["name"] = self._default_name(t)

    def _default_name(self, rtype):
        n = 1
        label = A.RELATION_TYPES[rtype]["label"]
        names = {r["name"] for r in self.doc.relations}
        while f"{label} {n}" in names:
            n += 1
        return f"{label} {n}"

    def set_mate(self, side, mid):
        """Use mate `mid` (or None, to clear) for `side`; for a same_mate type the one mate fills both sides.
        RelationSessionError naming `mate_<side>` when the mate does not exist or has no freedom of the kind the
        type needs there."""
        key = f"mate_{side}"
        if mid is None:
            for s in (SIDES if self.spec.get("same_mate") else (side,)):
                self.sel[s] = self.dof[s] = None
            return
        m = self.doc.mate(mid)
        if m is None:
            raise RelationSessionError(f"{key}: no mate {mid!r} in “{self.doc.name}”")
        if not self._fits(m, side):
            spec = self.spec
            need = "both a rotation and a translation freedom" if spec.get("same_mate") else f"a {spec[side]} freedom"
            raise RelationSessionError(f"{key}: {m['name']} ({m['type']}) lacks {need}, which a {spec['label']} "
                                       f"relation needs here")
        for s in (SIDES if self.spec.get("same_mate") else (side,)):
            self.sel[s] = mid
            self.dof[s] = None
        self._fix_dofs()

    def set_dof(self, side, dof):
        key = f"dof_{side}"
        opts = self.freedoms(side)
        if dof not in opts:
            have = ", ".join(opts) if opts else "none (pick the mate first)"
            raise RelationSessionError(f"{key}: {dof!r} is not a freedom to use here ({have})")
        self.dof[side] = dof

    def apply(self, changes):
        """Apply an update (`parse_changes`'s output) in OPTIONS order. All or nothing: a refusal raises
        RelationSessionError naming the key and leaves the session as it was."""
        keep = (copy.deepcopy(self.rel), dict(self.sel), dict(self.dof))
        try:
            for key in OPTIONS:
                if key not in changes:
                    continue
                v = changes[key]
                if key == "type":
                    self.set_type(v)
                elif key in ("mate_a", "mate_b"):
                    self.set_mate(key[-1], v)
                elif key in ("dof_a", "dof_b"):
                    self.set_dof(key[-1], v)
                else:
                    self.rel[key] = v
        except RelationSessionError:
            self.rel, self.sel, self.dof = keep
            raise

    # ------------------------------------------------------------------ the relation as it stands
    def complete(self):
        return bool(self.sel["a"] and self.sel["b"])

    def build(self):
        """The relation as the fields stand, checked as `add_relation` will. RelationSessionError (NEED_BOTH or
        NEED_ONE while a side is empty, else `_check_relation`'s message) when it can't be stored."""
        if not self.complete():
            raise RelationSessionError(NEED_ONE if self.spec.get("same_mate") else NEED_BOTH)
        r = copy.deepcopy(self.rel)
        r["a"] = {"mate": self.sel["a"], "dof": self.dof["a"]}
        r["b"] = {"mate": self.sel["b"], "dof": self.dof["b"]}
        r["ratio"] = float(r.get("ratio", 1.0))
        r["reverse"] = bool(r.get("reverse"))
        try:
            self.doc._check_relation(r)
        except (ValueError, TypeError, KeyError) as e:
            raise RelationSessionError(str(e)) from e
        return r

    def result(self):
        """The relation to store on accept (a deep copy)."""
        return self.build()

    # ------------------------------------------------------------------ preview
    _STATUS = ("errors", "dof", "_conflicts", "_limit_failed", "_limits_active", "_limit_holds", "_limit_holds_last")

    def preview_detached(self):
        """Add the relation to the Assembly as accept would, solve, read, and put the Assembly back exactly. Returns
        {"placements": {instance id: 4x4}, "error": why the relation can't be stored or the solver's message for it
        (None for none), "dof": the previewed degrees of freedom}. A relation moves no part when added (ADR 0005),
        so the placements differ from the committed ones only where the solver has to give."""
        doc = self.doc
        status = {k: copy.deepcopy(getattr(doc, k)) for k in self._STATUS if hasattr(doc, k)}
        saved = (copy.deepcopy(doc.instances), copy.deepcopy(doc.mates), copy.deepcopy(doc.relations))
        err = None
        try:
            if self.complete():
                try:
                    r = self.build()
                except RelationSessionError as e:
                    err = str(e)
                else:
                    doc._capture_phase(r)
                    doc.relations = [x for x in doc.relations if x["id"] != r["id"]] + [r]
                    doc.solve()
                    err = doc.errors.get(r["id"]) or None
            else:
                doc.solve()
            out = {"placements": {str(i["id"]): [[float(x) for x in row] for row in doc.T(i["id"])]
                                  for i in doc.instances},
                   "error": err, "dof": int(doc.dof)}
        finally:
            doc.instances, doc.mates, doc.relations = saved
            for k, v in status.items():
                setattr(doc, k, v)
        return out

    # ------------------------------------------------------------------ what a client sees
    def _mate_view(self, m):
        return {"mate": str(m["id"]), "name": str(m.get("name", "")), "type": str(m["type"]),
                "freedoms": {s: [self._dof_view(d) for d in mate_freedoms(m, self.spec[s])] for s in SIDES}}

    @staticmethod
    def _dof_view(d):
        return {"dof": d, "label": VALUE_LABELS.get(d, d), "unit": value_unit(d)}

    def view(self):
        """{"relation": id, "new", "type", "name", "ratio", "ratio_unit", "reverse", "same_mate",
        "mate_a", "mate_b" (mate ids or null), "dof_a", "dof_b" (freedom names or null), "freedoms": {"a", "b": [{"dof",
        "label", "unit"}] the chosen mate's freedoms of the kind that side needs}, "offered": {"a", "b": [{"mate",
        "name", "type"}] the mates a side can take}}."""
        r, spec = self.rel, self.spec
        return {"relation": str(r["id"]), "new": self.is_new, "type": r["type"], "name": str(r.get("name", "")),
                "ratio": float(r.get("ratio", 1.0)), "ratio_unit": spec["ratio_unit"],
                "reverse": bool(r.get("reverse")), "same_mate": bool(spec.get("same_mate")),
                "mate_a": self.sel["a"], "mate_b": self.sel["b"], "dof_a": self.dof["a"], "dof_b": self.dof["b"],
                "freedoms": {s: [self._dof_view(d) for d in self.freedoms(s)] for s in SIDES},
                "offered": {s: [{"mate": str(m["id"]), "name": str(m.get("name", "")), "type": str(m["type"])}
                                for m in self.offered(s)] for s in SIDES}}


# =========================================================================== checking a request

def _mate_id(key, v):
    if v is None:
        return None
    if not isinstance(v, str) or not 1 <= len(v) <= 64:
        raise ValueError(f"{key}: must be a mate id or null")
    return v


def parse_changes(body):
    """An update body checked and made plain: {key: value} for the OPTIONS keys it names. Raises ValueError naming
    the field for an unknown key or a value of the wrong type (a ratio is a finite non-zero number). Whether a mate
    fits a side is `apply`'s check."""
    if not isinstance(body, dict):
        raise ValueError("an update is an object")
    extra = sorted(str(k) for k in body if k not in OPTIONS)
    if extra:
        raise ValueError(f"{extra[0][:40]}: unknown field")
    out = {}
    for key, v in body.items():
        if key == "type":
            if v not in A.RELATION_TYPES:
                raise ValueError(f"type: not a relation type ({', '.join(A.RELATION_TYPES)})")
            out[key] = v
        elif key == "name":
            if not isinstance(v, str) or not v.strip() or len(v) > MAX_NAME:
                raise ValueError(f"name: must be text of 1..{MAX_NAME} characters")
            out[key] = v.strip()
        elif key == "reverse":
            if not isinstance(v, bool):
                raise ValueError("reverse: must be true or false")
            out[key] = v
        elif key == "ratio":
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or abs(v) > 1e9:
                raise ValueError("ratio: must be a number")
            if v == 0:
                raise ValueError("ratio: must be a non-zero number")
            out[key] = float(v)
        elif key in ("dof_a", "dof_b"):
            if not isinstance(v, str) or not 1 <= len(v) <= 8:
                raise ValueError(f"{key}: must be a freedom name")
            out[key] = v
        else:
            out[key] = _mate_id(key, v)
    return out
