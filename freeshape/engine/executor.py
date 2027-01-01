"""The in-process executor: every tab runs in this process, wrapping the existing Part Studio
(document.PartStudioDoc), AssemblyDoc and DrawingDoc. I3.2 runs the same contract with one worker process per
tab (ADR 0002); everything `outputs` returns is plain data for that reason.

Staleness follows FreeCAD's touched-then-recompute idea at tab granularity: every applied edit bumps the
engine's generation, and a tab that consumes other tabs (an assembly, a drawing) re-reads its inputs on its
next edit or `outputs` if the generation moved since it last did. A Part Studio rebuilds on the edit itself.
"""
from __future__ import annotations

import copy
import hashlib
import itertools
import json
import os
import re
import sys
import traceback
from collections import OrderedDict
from concurrent.futures import Future
from dataclasses import replace
from types import SimpleNamespace

import numpy as np

from .. import assembly as A
from .. import drawing as D
from .. import features as F
from ..document import PartStudioDoc
from ..variable_studio import VariableStudioDoc
from .contract import (ASSEMBLY_OPS, BadPick, DRAWING_OPS, STUDIO_OPS, VARIABLES_OPS, AssemblyDisplay, AssemblyOutputs, ConnectorOut,
                       DrawingOutputs, Engine, EngineError, InstanceConnectorOut, InstanceOut, MateOut, RelationOut, StudioDisplay,
                       StudioOutputs,
                       VariablesOutputs, plain)
from .encode import Encoder, connector_out, element_names, feature_list, mesh_out, sketch_out
from .inputs import CrossTabInputs
from .linkgraph import live_package, package_digest, propagate
from .. import blobstore
from .. import dialog_schema as DSC
from .. import kernel as K
from .. import picking as PK
from .. import sketch_ops as OPS
from ..sketch import Sketch
from .. import links
from .. import mate_session as MS
from ..sources import as_resolver
from .. import relation_session as RS
from .. import tabkinds as TK

KINDS = TK.KINDS            # the registered tab kinds (freeshape/tabkinds.py), a live view


def file_kind(path):
    """The tab kind ("studio", "assembly", "drawing", "variables") from the file's own format tag."""
    try:
        with open(path) as fh:
            fmt = json.load(fh).get("format")
    except (OSError, ValueError, AttributeError) as e:
        raise EngineError(f"Cannot read {path}: {e}") from e
    kind = TK.kind_for_format(fmt)
    if kind is None:
        raise EngineError(f"{path} is not a FreeShape Part Studio, Assembly or Drawing")
    return kind


def read_data(kind, data, path=None):
    """The decoded JSON of a tab's bytes, checked to be a tab of `kind` (EngineError otherwise)."""
    label = path or f"this {kind} tab's data"
    if kind not in KINDS:
        raise EngineError(f"unknown tab kind {kind!r}")
    try:
        d = json.loads(bytes(data).decode("utf-8"))
        fmt = d.get("format")
    except (TypeError, ValueError, AttributeError) as e:
        raise EngineError(f"Cannot read {label}: {e}") from e
    if TK.kind_for_format(fmt) != kind:
        raise EngineError(f"{label} is not a FreeShape {TK.get(kind).label}")
    return d


_BLOB_KEY = re.compile(r"[0-9a-f]{64}")


def fetch_blobs(obj, lookup, have):
    """{key: bytes} of the blobs `lookup` holds that `obj` (decoded JSON: tab data or an edit) names and `have`
    does not hold yet, followed through blobs that are JSON themselves (a Context capture's listing names its
    neighbours' blobs). A blob key is any 64-hex string the lookup has, so a kind that adds blob keys to its data
    needs nothing here. Blobs are read with the import size limit (an imported STEP file is one of them): the tab
    itself still refuses any other blob over the usual limit when it reads it."""
    found, todo = {}, [obj]
    while todo:
        x = todo.pop()
        if isinstance(x, dict):
            todo.extend(x.keys())
            todo.extend(x.values())
        elif isinstance(x, (list, tuple)):
            todo.extend(x)
        elif isinstance(x, str) and len(x) == 64 and x not in have and x not in found \
                and _BLOB_KEY.fullmatch(x) and lookup.has(x):
            b = found[x] = bytes(lookup.get(x, max_bytes=blobstore.IMPORT_MAX_BYTES))   # an imported STEP file can be big; the tab reads every other blob with the usual limit
            if b[:1] in (b"{", b"["):
                try:
                    todo.append(json.loads(b.decode("utf-8")))
                except ValueError:
                    pass
    return found


def put_blobs(sink, blobs, tab):
    """Put {key: bytes} into `sink` (an object with `put`); EngineError if there are blobs and no sink."""
    if not blobs:
        return
    if sink is None:
        raise EngineError(f"tab {tab!r} has blobs to keep and no blob lookup: pass blobs= to tab_data")
    for b in blobs.values():
        sink.put(b)


def _drag_goal(edit):
    """The goal a move_to (or a move_begin that moves) carries, checked: ("point", local, target, P), ("T", M, turn)
    or ("amount", turn, axis, origin, amount). Raises EngineError for one that cannot be used; nothing is changed by
    looking."""
    if edit.get("exact") not in (None, True, False):
        raise EngineError("exact: true or false")
    for key, amount in (("turn", "angle"), ("slide", "distance")):
        if edit.get(key) is None:
            continue
        g, bad = edit[key], f"{key}: needs axis (3 numbers, not all zero){', origin (3 numbers)' * (key == 'turn')} and {amount}"
        try:
            axis = np.asarray(g["axis"], float)
            origin = np.asarray(g["origin"], float) if key == "turn" else np.zeros(3)
            value = float(g[amount])
        except (KeyError, TypeError, ValueError, AttributeError):
            raise EngineError(bad) from None
        if axis.shape != (3,) or origin.shape != (3,) or not (np.all(np.isfinite(axis)) and np.all(np.isfinite(origin))
                                                              and np.isfinite(value)) or np.linalg.norm(axis) < 1e-12:
            raise EngineError(bad)
        if key == "turn" and abs(value) > MAX_TYPED_TURN:
            raise EngineError(f"turn: at most {MAX_TYPED_TURN:g} degrees ({MAX_TYPED_TURN / 360:g} turns) in one move")
        return "amount", key == "turn", axis / np.linalg.norm(axis), origin, value
    if edit.get("point") is not None:
        pt, bad = edit["point"], "point: needs local and target (3 numbers each), and plane (rows of 3) if given"
        try:
            local, target = (np.asarray(pt[k], float) for k in ("local", "target"))
            P = np.asarray(pt["plane"], float) if pt.get("plane") is not None else np.eye(3)
        except (KeyError, TypeError, ValueError, AttributeError):
            raise EngineError(bad) from None
        if local.shape != (3,) or target.shape != (3,) or P.ndim != 2 or P.shape[1] != 3 or not (
                np.all(np.isfinite(local)) and np.all(np.isfinite(target)) and np.all(np.isfinite(P))):
            raise EngineError(bad)
        return "point", local, target, P
    try:
        M = np.asarray(_need(edit, "T"), float)
    except (TypeError, ValueError):
        raise EngineError("T must be a 4x4 matrix") from None
    if M.shape != (4, 4) or not np.all(np.isfinite(M)):
        raise EngineError("T must be a 4x4 matrix")
    goal = edit.get("goal")
    if goal not in (None, "turn", "slide"):
        raise EngineError("goal: 'turn' or 'slide'")
    return "T", M, (goal == "turn" if goal else not np.allclose(M[:3, :3], np.eye(3), atol=1e-12))


# A move of a drag (move_to): the solver's steps towards the goal, as many as the desktop's triad takes for a mouse
# move, and the time they may take. Each move starts from the pose the move before reached, so a goal one move does
# not get to is got to by the next; the sender keeps one move in flight, so a long one freezes the part on screen.
DRAG_ITERS = 10
# A typed turn is taken in steps (AssemblyDoc.follow_amount), so its cost grows with the angle: one move takes at most
# this many degrees. A cap on the amount, not on the time: where a typed value ends must not depend on the machine.
MAX_TYPED_TURN = 3600.0
MOVE_GOALS = ("T", "point", "turn", "slide")        # what a move_to carries, and a move_begin that moves


def _drag_budget():
    """Seconds a move of a drag may take (FREESHAPE_DRAG_BUDGET_S; "0" or "none": no limit, as the tests run, so
    that no pose they assert depends on how fast the machine is)."""
    raw = os.environ.get("FREESHAPE_DRAG_BUDGET_S", "0.5").strip().lower()
    try:
        return float(raw) if raw not in ("", "none") and float(raw) > 0 else None
    except ValueError:
        return 0.5


DRAG_BUDGET_S = _drag_budget()
# A move marked exact (a typed value) and the end of a drag: the desktop's steps for a typed value, no time limit, and
# again until the pose stops changing, so where a drag ends never depends on the budget.
EXACT_ITERS = 40
EXACT_ROUNDS = 6
_FREEDOMS_FAILED: set = set()      # (exception type, file, line) instance_freedoms failed at, already logged

class _Collect:
    """A blob sink that keeps what is put into it ({key: bytes})."""

    def __init__(self):
        self.blobs = {}

    def put(self, data):
        key = hashlib.sha256(data).hexdigest()
        self.blobs[key] = bytes(data)
        return key


def _need(edit, key):
    if key not in edit:
        raise EngineError(f"edit {edit.get('op')!r} needs {key!r}")
    return edit[key]


# =========================================================================== tabs

class _Tab:
    kind = ""
    OPS: dict = {}

    def __init__(self, engine, tab, doc, consumes=()):
        self.engine = engine
        self.tab = tab
        self.doc = doc
        self.revision = 0
        self.consumes = tuple(consumes)
        self.seen = engine.generation
        self._syncing = False
        self.blobs = None        # the blob lookup the tab was opened with (open_tab_data)

    @property
    def path(self):
        return self.doc.path

    def data(self):
        """(bytes, {key: bytes}): the tab's data as `save` writes it, and the blobs it names (a Part Studio's
        Python-feature builds and Context captures), without writing anything."""
        sink = _Collect()
        if hasattr(self.doc, "write_blobs"):
            self.doc.write_blobs(store=sink)
        return self.doc.to_data(), sink.blobs

    def sync(self):
        """Bring the tab up to date with the tabs it consumes."""

    def rebuild(self):
        """Re-read the tabs it consumes now: what the Link graph asks for when a consumed output changed."""

    def apply(self, edit):
        if not isinstance(edit, dict):
            raise EngineError("an edit is a dict with an 'op' key")
        op = edit.get("op")
        if op not in self.OPS:
            raise EngineError(f"a {self.kind} tab has no edit {op!r} (it has: {', '.join(self.OPS)})")
        self.sync()
        getattr(self, "_" + op)(edit)

    def _undo(self, edit):
        self.doc.undo()

    def _redo(self, edit):
        self.doc.redo()

    def _save(self, edit):
        path = edit.get("path") or self.doc.path
        if not path:
            raise EngineError("save needs a path for a tab that has never been saved")
        self.doc.save(os.path.abspath(path))

    def outputs(self):
        raise NotImplementedError

    def state(self):
        """`Engine.state` (I3.1): what a tab list shows of this tab, rebuilt but not encoded -- {"tab", "kind",
        "revision", "errors": the same {key: message} `outputs` carries, "features": the ids of the features the
        rebuild ran over (a Part Studio's; [] for any other kind)}. No part is encoded and no mesh is built. This
        fallback reads `outputs`; every tab kind with geometry overrides it."""
        out = self.outputs()
        return self._state_of(out.errors)

    def _state_of(self, errors, features=()):
        return {"tab": self.tab, "kind": self.kind, "revision": self.revision, "errors": plain(dict(errors)),
                "features": [str(f) for f in features]}

    def refs(self, picks, base=None):
        raise EngineError(f"only a Part Studio has elements to pick (this tab is a {self.kind})")

    def measure(self, picks):
        raise EngineError(f"only a Part Studio or an Assembly has elements to measure (this tab is a {self.kind})")

    def base_outputs(self, fid, at=None):
        raise EngineError(f"only a Part Studio has a feature dialog (this tab is a {self.kind})")

    def outputs_at(self, index):
        raise EngineError(f"only a Part Studio has a rollback bar (this tab is a {self.kind})")

    def display(self, known):
        """A tab with no part geometry (a Drawing, a Variable Studio) answers display with its ordinary outputs and
        no mesh blocks (I1.5); a Part Studio and an Assembly override this."""
        return self.outputs(), {}

    def hold_blob(self, data):
        raise EngineError(f"only a Part Studio holds images (this tab is a {self.kind})")

    def get_blob(self, key):
        raise EngineError(f"only a Part Studio holds images (this tab is a {self.kind})")

    def feature_info(self, fid):
        raise EngineError(f"only a Part Studio has features (this tab is a {self.kind})")

    def start_feature(self, ftype, picks, at=None):
        raise EngineError(f"only a Part Studio has features (this tab is a {self.kind})")

    def startable(self, picks):
        raise EngineError(f"only a Part Studio has features (this tab is a {self.kind})")

    def preview(self, fid, ftype, params, at=None):
        raise EngineError(f"only a Part Studio has a feature preview (this tab is a {self.kind})")

    def sketch_frame(self, plane, at=None):
        raise EngineError(f"only a Part Studio has sketch planes (this tab is a {self.kind})")

    def project_edge(self, plane, pick, at=None):
        raise EngineError(f"only a Part Studio has edges to project (this tab is a {self.kind})")

    def mate_dialog(self, verb, dialog, arg=None):
        raise EngineError(f"only an Assembly has mates (this tab is a {self.kind})")

    def relation_dialog(self, verb, dialog, arg=None):
        raise EngineError(f"only an Assembly has relations (this tab is a {self.kind})")

    def plan_standard(self, type_id, picks, params=None):
        raise EngineError(f"only an Assembly holds Standard parts (this tab is a {self.kind})")

    def export(self, fmt, parts, options):
        raise EngineError(f"a {self.kind} tab cannot be exported to STEP or STL")


def export_document(doc, fmt, parts, options):
    """`doc.export` (PartStudioDoc or AssemblyDoc, the call the desktop's export commands make) into a temporary
    file, and the file's bytes back: {"data": bytes, "skipped": [part names left out]}. `fmt` is "step" or "stl";
    `parts` the part ids to write (a Part Studio only; None for all), `options` the STL options {"defl", "angle",
    "ascii"}. The file is removed again."""
    import shutil
    import tempfile
    from .. import kernel as KN
    if fmt not in ("step", "stl"):
        raise EngineError(f"export format {fmt!r}: STEP or STL")
    if parts is not None:
        if isinstance(doc, A.AssemblyDoc):
            raise EngineError("an Assembly exports all its shown instances; parts is for a Part Studio")
        known = {k for k, p in doc.state.parts.items() if not p.reference}
        bad = [str(x) for x in parts if x not in known]
        if bad:
            raise EngineError(f"no such part: {', '.join(bad[:5])}")
        parts = set(parts)
    if fmt == "stl":
        # a shape keeps the finest triangulation made on it, and the display meshes are fine: clean them first, so a
        # Coarse export is Coarse, and the same bytes come out whether or not the tab was drawn before
        from OCP.BRepTools import BRepTools
        held = doc.parts.values() if isinstance(doc, A.AssemblyDoc) else doc.state.parts.values()
        for p in held:
            BRepTools.Clean_s(p.shape)
    work = tempfile.mkdtemp(prefix="freeshape-export-")
    try:
        path = os.path.join(work, "export." + fmt)
        try:
            doc.export(path, parts, options if fmt == "stl" else None)
        except KN.KernelError as e:
            raise EngineError(str(e)) from e
        with open(path, "rb") as fh:
            data = fh.read()
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return {"data": data, "skipped": list(getattr(doc, "last_export_skipped", None) or [])}


def apply_part_override(doc, edit):
    """The `set_part_override` edit on a Part Studio Document: a part's name / color (None puts it back) and
    `hidden` (the eye: true hides the part, false shows it; a view setting, no undo step) which also takes
    `parts`, a list, for a whole group in one request, or `colors`, a {part: color} for several parts in one undo step. The window runs this too, so both copies of a
    tab change the same way."""
    colors = edit.get("colors")
    if colors is not None:
        doc.set_part_colors(colors)
        return
    hidden = edit.get("hidden")
    if "parts" in edit:
        parts = edit["parts"]
        if "part" in edit:
            raise EngineError("set_part_override: give part or parts, not both")
        if not isinstance(parts, (list, tuple)) or not parts:
            raise EngineError("set_part_override: parts is a list of one or more part ids")
        if not isinstance(hidden, bool) or any(k in edit for k in ("name", "color")):
            raise EngineError("set_part_override: parts takes only hidden (true or false)")
        for p in parts:
            if p not in doc.state.parts:
                raise EngineError(f"no part {p!r} in “{doc.name}”")
        doc.set_parts_hidden(parts, hidden)
        return
    part = _need(edit, "part")
    if hidden is not None:
        if not isinstance(hidden, bool):
            raise EngineError("set_part_override: hidden is true or false")
        if part not in doc.state.parts:
            raise EngineError(f"no part {part!r} in “{doc.name}”")
    kw = {k: edit[k] for k in ("name", "color") if k in edit}
    gone = [k for k, v in kw.items() if v is None]
    if kw and not gone:
        doc.set_part_override(part, **kw)
    elif gone:
        doc.checkpoint()
        ov = doc.part_overrides.setdefault(part, {})
        ov.update({k: v for k, v in kw.items() if v is not None})
        for k in gone:
            ov.pop(k, None)
        if not ov:
            del doc.part_overrides[part]
        doc.rebuild()
    if hidden is not None:      # the eye: a view setting like the desktop's toggle, so no undo step
        doc.set_parts_hidden([part], hidden)


class StudioTab(_Tab):
    kind = "studio"
    OPS = STUDIO_OPS

    previews = 0             # previews built on this tab (I5.4): a test counts the rebuilds a run of requests made
    # outputs_at (I5.6): its prefix cache holds this many builds, and the counts a test reads
    AT_CACHE_SIZE = 8
    at_hits = 0              # outputs_at calls answered from the prefix cache
    at_builds = 0            # outputs_at calls that built (a miss)

    def __init__(self, engine, tab, doc, consumes=()):
        super().__init__(engine, tab, doc, consumes)
        self._at_cache = OrderedDict()      # outputs_at: prefix key -> (StudioOutputs, {feature id: error}), LRU
        # an import's stored build (#64) names the very BREP bytes the outputs wrote for each geometry: no second write
        doc.import_brep = lambda shape, enc=engine.encoder: enc.base(shape)[0]

    def export(self, fmt, parts, options):
        self.sync()
        return export_document(self.doc, fmt, parts, options)

    def _refs(self):
        return [f for f in self.doc.features if links.feature_source(f) is not None and not f.get("suppressed")]

    def _track(self):
        """Rebuild (cheap: cached) while recording which Variable Studio tabs the references read."""
        gen = self.engine.generation
        if not self._refs():
            self.consumes = ()
            self.engine.inputs.commit(self.tab, ())
        else:
            self._syncing = True
            try:
                with self.engine.inputs.recording(self.tab) as used:
                    self.doc.rebuild()
                self.consumes = tuple(used)
            finally:
                self._syncing = False
        self.seen = gen

    def rebuild(self):
        self._track()

    def sync(self):
        """Re-read the Variable Studios the references consume if any tab was edited since."""
        if not self._syncing and self.seen != self.engine.generation:
            self._track()

    def apply(self, edit):
        super().apply(edit)
        self._track()

    def _feature(self, fid):
        f = self.doc.feature(fid)
        if f is None:
            raise EngineError(f"no feature {fid!r} in “{self.doc.name}”")
        return f

    def _set_param(self, edit):
        f = copy.deepcopy(self._feature(_need(edit, "feature")))
        keys = _need(edit, "key")
        keys = list(keys) if isinstance(keys, (list, tuple)) else [keys]
        node = f["params"]
        for k in keys[:-1]:
            node = node[k]
        node[keys[-1]] = copy.deepcopy(_need(edit, "value"))
        self.doc.replace_feature(f)

    def _replace_feature(self, edit):
        f = copy.deepcopy(_need(edit, "feature"))
        self._feature(f.get("id"))
        self.doc.replace_feature(f)

    def _add_feature(self, edit):
        f = copy.deepcopy(_need(edit, "feature"))
        if not f.get("id") or self.doc.feature(f["id"]) is not None:
            # a new id is the feature's first key, where the desktop puts it, so the file saves the same bytes
            f = {"id": self.doc.new_id(), **{k: v for k, v in f.items() if k != "id"}}
        self.doc.add_feature(f, edit.get("index"))

    def _delete_features(self, edit):
        self.doc.delete_features(set(_need(edit, "ids")))

    def _set_suppressed(self, edit):
        self._feature(_need(edit, "feature"))
        self.doc.set_suppressed(edit["feature"], bool(_need(edit, "value")))

    def _set_rollback(self, edit):
        self.doc.set_rollback(edit.get("index"))

    def _rename_feature(self, edit):
        self._feature(_need(edit, "feature"))
        self.doc.rename_feature(edit["feature"], str(_need(edit, "name")))

    def _set_part_override(self, edit):
        apply_part_override(self.doc, edit)

    def _set_features_hidden(self, edit):
        ids = _need(edit, "ids")
        value = _need(edit, "value")
        if not isinstance(value, bool) or not isinstance(ids, (list, tuple)):
            raise EngineError("set_features_hidden: ids is a list, value is true or false")
        for i in ids:
            f = self.doc.feature(i)
            if f is None and i not in ("Top", "Front", "Right"):
                raise EngineError(f"no feature {i!r} in “{self.doc.name}”")
            if f is not None and f.get("type") not in ("sketch", "plane", "axis", "context"):
                raise EngineError(f"feature {i!r} has no eye (it is a {f.get('type')})")
        self.doc.set_features_hidden(ids, value)

    def _folder(self, edit):
        fo = _need(edit, "folder")
        if fo not in self.doc.folders:
            raise EngineError(f"no folder {fo!r} in “{self.doc.name}”")
        return fo

    def _make_folder(self, edit):
        want = edit.get("folder")
        if want and want in self.doc.folders:
            raise EngineError(f"“{self.doc.name}” already has a folder {want!r}")
        try:
            fo = self.doc.make_folder(list(_need(edit, "ids")), edit.get("name"))
        except ValueError as e:
            raise EngineError(str(e)) from e
        name = edit.get("name")
        if name:                    # make_folder gives a name another folder has a new one
            self.doc.folders[fo]["name"] = str(name)
        if want and want != fo:     # the window's own folder id, so later edits name the same folder
            self.doc.folders[want] = self.doc.folders.pop(fo)
            for f in self.doc.features:
                if f.get("folder") == fo:
                    f["folder"] = want

    def _ungroup_folder(self, edit):
        self.doc.ungroup_folder(self._folder(edit))

    def _remove_from_folder(self, edit):
        try:
            self.doc.remove_from_folder(list(_need(edit, "ids")))
        except ValueError as e:
            raise EngineError(str(e)) from e

    def _rename_folder(self, edit):
        self.doc.rename_folder(self._folder(edit), str(_need(edit, "name")))

    def _set_folder_open(self, edit):
        self.doc.set_folder_open(self._folder(edit), bool(_need(edit, "value")))

    def _set_folder_suppressed(self, edit):
        self.doc.set_folder_suppressed(self._folder(edit), bool(_need(edit, "value")))

    def _set_configs(self, edit):
        rows = _need(edit, "rows")
        if not isinstance(rows, (list, tuple)) or not all(isinstance(r, dict) and r.get("name") for r in rows):
            raise EngineError("set_configs needs rows: a list of {name, vars, suppress}")
        names = [r["name"] for r in rows]
        if len(set(names)) != len(names):
            raise EngineError("two configurations have the same name")
        active = edit.get("active", 0)
        if rows and not (isinstance(active, int) and 0 <= active < len(rows)):
            raise EngineError(f"no configuration {active!r} to make active")
        self.doc.set_configs(copy.deepcopy(list(rows)), active)

    def _set_active_config(self, edit):
        config = _need(edit, "config")
        names = self.doc.config_names()
        if not (config in names or isinstance(config, int) and 0 <= config < len(names)):
            raise EngineError(f"no configuration {config!r} in “{self.doc.name}”")
        self.doc.set_active_config(config)

    def _set_stored_build(self, edit):
        """Keep (or drop) a feature's stored build: what it shows while its plugin or source is missing. The
        entry names its blobs by key; the tab reads them through its blob lookup. Not a change the person made:
        no undo step, and nothing rebuilds until the features do. `build_blob` instead of `build` names a blob of the
        tab holding the entry as JSON (I4.4: an Import job's entry, kept out of the Microversion)."""
        fid = _need(edit, "feature")
        if "build_blob" in edit:
            key = edit["build_blob"]
            if not isinstance(key, str) or not _BLOB_KEY.fullmatch(key):
                raise EngineError("set_stored_build: build_blob must be a blob key")
            try:
                build = json.loads(bytes(self.doc._blob_get(key)).decode("utf-8"))
            except (blobstore.BlobError, ValueError, UnicodeDecodeError) as e:
                raise EngineError(f"set_stored_build: build_blob {key} cannot be read: {e}") from None
            if not isinstance(build, dict):
                raise EngineError("set_stored_build: build_blob does not hold an entry")
        else:
            build = _need(edit, "build")
        if not isinstance(fid, str) or not (build is None or isinstance(build, dict)):
            raise EngineError("set_stored_build needs feature (an id) and build (an entry or None)")
        if build is None:
            self.doc.python_builds.pop(fid, None)
        else:
            self.doc.python_builds[fid] = copy.deepcopy(build)

    def feature_info(self, fid):
        """`Engine.feature`: a copy of the stored feature, the variables defined before it and the defaults a
        feature of its type has now (settings added since it was saved). Reads only: the Document is not changed."""
        f = self._feature(fid)
        base = self.doc.state_before(self.doc.features.index(f))
        try:
            defaults = plain(F.default_params(f["type"], base))
        except Exception:                                     # noqa: BLE001  (as the desktop dialog: none then)
            defaults = {}
        return {"feature": copy.deepcopy(f), "variables": plain(dict(base.vars)), "defaults": defaults}

    def hold_blob(self, data):
        """`Engine.hold_blob`: the bytes go into the Document's in-memory blobs under their sha256; the next save
        writes them if a feature names the key (PartStudioDoc._import_blobs). Nothing else changes."""
        if not isinstance(data, (bytes, bytearray)) or not data:
            raise EngineError("hold_blob: data must be bytes")
        raw = bytes(data)
        key = blobstore.key_of(raw)
        self.doc._blob_bytes[key] = raw
        return key

    def get_blob(self, key):
        """`Engine.get_blob`: the bytes under `key`, held in memory or in the tab's blob store."""
        try:
            return bytes(self.doc._blob_get(key))
        except blobstore.BlobError as e:
            raise EngineError(f"no blob {str(key)[:64]!r} in this tab: {e}") from e

    def start_feature(self, ftype, picks, at=None):
        """`Engine.start_feature`: a new feature of `ftype` as a dialog starts it, its fields seeded from `picks` by
        dialog_schema.apply_preselection on this tab's built state. A query: nothing is changed, no id is taken.
        With `at` (I5.8) the feature goes at index `at`, and the picks read the model before it."""
        if not isinstance(ftype, str) or ftype not in DSC.startable_feature_types():
            raise EngineError(f"no feature type {ftype!r} can be started here")
        self.sync()
        doc = self.doc
        base = doc.state_before(self._insert_at(at))
        try:
            params = plain(F.default_params(ftype, base))
        except Exception as e:                                # noqa: BLE001
            raise EngineError(f"{ftype}: cannot make its default parameters: {e}") from e
        fields = DSC.params_to_fields(ftype, params)
        got = DSC.Preselected(fields, {})
        if picks:
            state, keys = _StudioStart(doc, None if at is None else base).state(picks)
            got = DSC.apply_preselection(ftype, fields, keys, state, params)
        return {"feature": {"type": ftype, "name": doc.next_name(ftype), "suppressed": False,
                            "params": params},
                "variables": plain(dict(base.vars)),
                "defaults": plain(params),
                "fields": {k: [[kind, plain(PK.jsonable(ref))] for kind, ref in v] for k, v in got.fields.items()
                           if not k.endswith("_numbers")},
                "params": plain(PK.jsonable(got.params))}

    def startable(self, picks):
        """`Engine.startable`: {feature type: bool}, whether a tool of that type can start with `picks`."""
        self.sync()
        doc = self.doc
        base = doc.state_before(doc.insert_index())
        out = {}
        read = _StudioStart(doc).state(picks) if picks else None
        for ftype in DSC.startable_feature_types():
            if read is None:
                out[ftype] = True
                continue
            try:
                params = plain(F.default_params(ftype, base))
                fields = DSC.params_to_fields(ftype, params)
                got = DSC.apply_preselection(ftype, fields, read[1], read[0], params)
                out[ftype] = any(got.fields.get(k) != fields.get(k) for k in got.fields)
            except Exception:                                 # noqa: BLE001  (a type that cannot start says no)
                out[ftype] = False
        return out

    def refs(self, picks, base=None):
        try:
            picks = PK.parse_picks(picks)
        except ValueError as e:
            raise BadPick(str(e)) from None
        if base is None:
            st = self.doc.state
        else:
            if not isinstance(base, dict) or set(base) - {"at"} != {"feature"} \
                    or not (base["feature"] is None or isinstance(base["feature"], str)):
                raise EngineError("base: must be {\"feature\": a feature id or None, \"at\"?: an index}")
            st = self._base_state(base["feature"], base.get("at"))
        reader = _StudioRefs(self.doc, st)
        return [reader.one(i, p) for i, p in enumerate(picks)]

    def measure(self, picks):
        """`Engine.measure` on the model as last built (the state `refs` reads): the desktop's `_measure_text`."""
        st, keys = _StudioStart(self.doc).state(_measure_picks(picks))
        shapes = _SubShapes(st.part_shapes)
        items, names = [], []
        for kind, key in keys:
            if kind == "region":
                items.append((kind, st.sketches[key[0]].regions[key[1]]))
                names.append(None)
            elif kind in MEASURED:
                items.append((kind, shapes.of(kind, key)))
                names.append(st.parts[key[0]].name if kind == "part" else None)
        return _measured(items, names)

    def _insert_at(self, at):
        """Where a new feature goes: the rollback bar, or with `at` (I5.8: one person's own bar in hosted mode) index
        `at`, clamped to the feature count."""
        if at is None:
            return self.doc.insert_index()
        if isinstance(at, bool) or not isinstance(at, int) or at < 0:
            raise EngineError(f"at: must be an int from 0 (got {at!r})")
        return min(at, len(self.doc.features))

    def _base_state(self, fid, at=None):
        """The model a dialog on feature `fid` picks against (F3): the state before it, or for None (a new feature)
        the state where a new feature goes (`_insert_at(at)`). Reads only (compute adds to the rebuild cache)."""
        self.sync()
        doc = self.doc
        index = self._insert_at(at) if fid is None else doc.features.index(self._feature(fid))
        return doc.state_before(index)

    def base_outputs(self, fid, at=None):
        return self._outputs_of(self._base_state(fid, at), {}, {})

    def outputs(self):
        self.sync()
        return self._outputs_of(self.doc.state, dict(self.doc.errors), getattr(self.doc, "error_refs", {}))

    def state(self):
        """`_Tab.state`: the studio brought up to date with its inputs; its errors as `outputs` has them, and the ids of
        the features before the rollback bar (the ones its rebuild ran)."""
        self.sync()
        doc = self.doc
        return self._state_of(doc.errors, [f["id"] for f in doc.features[:doc.active_count()]])

    def display(self, known):
        """`Engine.display`: (StudioDisplay, {mesh key: FSM1 bytes}) of the tab as `outputs` reads it, every part
        encoded placed, with a block only for each mesh key not in `known` (sent once, however many parts share it)."""
        self.sync()
        enc, have, blocks = self.engine.encoder, set(known), {}

        def encode(p, hidden):
            dp, block = enc.display_part(p, hidden=hidden, known=have)
            if block is not None:
                blocks[dp.mesh] = block
                have.add(dp.mesh)
            return dp

        out = self._outputs_of(self.doc.state, dict(self.doc.errors), getattr(self.doc, "error_refs", {}),
                               encode=encode, cls=StudioDisplay)
        return out, blocks

    # ------------------------------------------------------------------ one person's rollback view (I5.6)
    def _at_index(self, index):
        """`index` as outputs_at reads it: an int from 0, clamped to the feature count; None is every feature."""
        n = len(self.doc.features)
        if index is None:
            return n
        if isinstance(index, bool) or not isinstance(index, int) or index < 0:
            raise EngineError(f"outputs_at: index must be an int from 0 (got {index!r})")
        return min(index, n)

    def _at_key(self, index):
        """The prefix cache's key: a hash of features[:index] and of what else goes into those outputs -- the
        configuration table, part overrides and aliases, the eyes -- and, for a studio that reads other tabs, the
        engine generation it last synced at (an upstream edit may change what the prefix builds)."""
        doc = self.doc
        prefix = [{k: v for k, v in f.items() if k != "folder"} for f in doc.features[:index]]
        what = [prefix, doc.configs, doc.part_overrides, dict(doc.part_aliases), sorted(doc.hidden_parts),
                sorted(doc.hidden_features), self.seen if self._refs() else None]
        return hashlib.sha1(json.dumps(what, sort_keys=True, default=str).encode()).hexdigest()

    def outputs_at(self, index):
        """`Engine.outputs_at`: the studio built from features[:index], the stored rollback left where it is. A
        miss builds through `doc.compute`, so the doc's rebuild cache (ADR 0002) serves every feature it already
        built; the encoded outputs go into an LRU of AT_CACHE_SIZE builds. Reads only: doc.state, doc.errors and
        doc.rollback are not touched."""
        self.sync()
        doc = self.doc
        index = self._at_index(index)
        key = self._at_key(index)
        hit = self._at_cache.get(key)
        if hit is not None:
            self._at_cache.move_to_end(key)
            self.at_hits += 1
        else:
            errors = {}
            st = doc.compute(doc.features, index, errors).copy()
            refs = dict(getattr(doc, "_error_refs", {}))
            doc._apply_overrides(st)
            hit = (self._outputs_of(st, errors, refs), dict(errors))
            self._at_cache[key] = hit
            while len(self._at_cache) > self.AT_CACHE_SIZE:
                self._at_cache.popitem(last=False)
            self.at_builds += 1
        out, errors = hit
        # the feature list as this view shows it: the bar at `index`, each feature's error from this build
        view = SimpleNamespace(features=doc.features, folders=getattr(doc, "folders", {}), errors=errors,
                               hidden_features=doc.hidden_features, active_count=lambda: index)
        features, folders, rollback = feature_list(view)
        return replace(out, revision=self.revision, consumes=self.consumes, features=features, folders=folders,
                       rollback=rollback, can_undo=bool(doc.can_undo()), can_redo=bool(doc.can_redo()))

    # ------------------------------------------------------------------ the sketch session's queries (I7.1)
    def _sketch_plane(self, plane, at=None):
        """(the K.Plane, the model before the sketch) for `plane`: a plane reference dict (std / plane feature /
        face, as a sketch feature's `plane` param stores it) or the id of a sketch feature. Reads only. With `at`
        (I5.8, a new sketch only) the plane is found on the model before index `at`, which is returned."""
        self.sync()
        if isinstance(plane, str):
            f = self._feature(plane)
            if f.get("type") != "sketch":
                raise EngineError(f"feature {plane!r} is a {f.get('type')}, not a sketch")
            sr = self.doc.state.sketches.get(plane)
            if sr is None:
                raise EngineError(f"sketch {plane!r} has no plane (it did not build)")
            return sr.plane, self.doc.state_before(self.doc.features.index(f))
        if not isinstance(plane, dict):
            raise EngineError("plane: must be a plane reference (an object) or a sketch feature id (a string)")
        model = self.doc.state if at is None else self.doc.state_before(self._insert_at(at))
        try:
            return F.resolve_plane(model, plane), model
        except (K.KernelError, KeyError) as e:
            if str(e) == "Face is not planar":
                face = plane.get("face") or {}
                raise EngineError(f"face {face.get('name') or '(unnamed)'} of part {face.get('part') or '?'} is "
                                  f"not planar: a sketch needs a flat face") from None
            raise EngineError(f"plane: {e}") from None

    def sketch_frame(self, plane, at=None):
        at = None if isinstance(plane, str) else at
        pl, base = self._sketch_plane(plane, at)
        model = self.doc.state if at is None else base       # I5.8: a new sketch at `at` sees the model before it
        if not isinstance(plane, str) and at is None:         # a new sketch is inserted at the rollback bar
            base = self.doc.state_before(self.doc.insert_index())
        edges = []
        for pid, part in model.parts.items():
            seams = K.seam_edge_indices(part.shape)
            for i, e in enumerate(K.edges(part.shape)):
                if i in seams:
                    continue
                poly = np.asarray(K.discretize_edge(e), float)
                if not len(poly):
                    continue
                d = (poly - pl.origin) @ pl.normal
                edges.append({"pick": {"part": pid, "kind": "edge", "index": i + 1, "want": ["edge"]},
                              "points": [list(pl.to_local(q)) for q in poly],
                              "heights": [float(h) for h in d],
                              "height": float(np.abs(d).max())})
        return plain({"origin": pl.origin, "xdir": pl.xdir, "ydir": pl.ydir, "normal": pl.normal, "edges": edges,
                      "variables": dict(base.vars)})

    def project_edge(self, plane, pick, at=None):
        at = None if isinstance(plane, str) else at
        pl, base = self._sketch_plane(plane, at)
        model = self.doc.state if at is None else base
        try:
            pk = PK.parse_pick(0, {"want": ["edge"], **pick} if isinstance(pick, dict) else pick)
        except ValueError as e:
            raise BadPick(str(e)) from None
        if pk["kind"] != "edge":
            raise BadPick(f"picks[0].kind: project_edge takes an edge (got {pk['kind']})")
        part = model.parts.get(pk["part"])
        if part is None:
            raise BadPick(f"picks[0].part: no part {pk['part']!r} in this tab")
        edges = K.edges(part.shape)
        _need_index("picks[0]", f"part {pk['part']!r} has edges: it", len(edges), pk["index"])
        edge = edges[pk["index"] - 1]
        got = F.project_edge(pl, edge)
        if got is None:
            raise EngineError("that edge has no points to project")
        if got[0] == "curve":
            raise EngineError("Only straight or circular edges can be used here")
        sk = Sketch()                      # a scratch sketch: the entity the desktop's Use tool would add
        out, _ = OPS.add_projected_edge(sk, got, False)
        if got[0] == "point":
            ent = {"type": "point", "p": list(sk.P(out))}
        else:
            e = sk.entities[out]
            if e["type"] == "line":
                ent = {"type": "line", "a": list(sk.P(e["p1"])), "b": list(sk.P(e["p2"]))}
            elif e["type"] == "circle":
                ent = {"type": "circle", "c": list(sk.P(e["c"])), "r": sk.radius(out)}
            else:
                ent = {"type": "arc", "c": list(sk.P(e["c"])), "p1": list(sk.P(e["p1"])), "p2": list(sk.P(e["p2"]))}
        src = OPS.edge_src(base, pk["part"], edge, part.shape)
        return plain({"kind": got[0], "entity": dict(ent, fixed=True), "ref": src})

    def preview(self, fid, ftype, params, at=None):
        """`Engine.preview` without its number: the model rebuilt with the proposed params (PartStudioDoc.preview,
        the desktop dialog's replay). Reads only: the features, revision, undo stack and built state stay as they
        are (compute only adds to the doc's rebuild cache). A failure is an answer, never an exception."""
        self.sync()
        doc = self.doc
        if fid is None:
            if not isinstance(ftype, str) or not ftype:
                raise EngineError("preview: a new feature needs its type")
            index = self._insert_at(at)                   # I5.8: `at`, else the rollback bar
            used = {f["id"] for f in doc.features}
            new_id = next(f"P{n}" for n in itertools.count(1) if f"P{n}" not in used)
            feat = {"id": new_id, "type": ftype, "name": doc.next_name(ftype), "suppressed": False}
        else:
            stored = self._feature(fid)
            if ftype is not None and ftype != stored["type"]:
                raise EngineError(f"preview: feature {fid!r} is a {stored['type']}, not a {ftype}")
            index = doc.features.index(stored)
            feat = {k: v for k, v in stored.items() if k != "params"}
        if not isinstance(params, dict):
            raise EngineError("preview: params must be a dict")
        feat = copy.deepcopy(feat)
        feat["params"] = copy.deepcopy(params)
        name = str(feat.get("name") or feat["type"])
        self.previews += 1
        try:
            st, err = doc.preview(feat, index)
            errors = {feat["id"]: str(err)} if err else {}
            refs = {feat["id"]: doc._error_refs[feat["id"]]} if err and feat["id"] in getattr(doc, "_error_refs", {}) \
                else {}
            out = self._outputs_of(st, errors, refs)
            if not err:                              # I6.3: the dialog's drag arrows, read on the state before it
                out.manipulators = self._manipulators(feat, index, st)
                out.removed = self._removed(feat, index, st)
        except Exception as e:                       # noqa: BLE001  (a preview never takes the worker down)
            return {"feature": fid, "ok": False, "outputs": None, "error": f"{name}: {type(e).__name__}: {e}"}
        return {"feature": fid, "ok": not err, "outputs": out, "error": f"{name}: {err}" if err else None}

    def _manipulators(self, feat, index, built=None):
        """The drag arrows of a previewed feature, read on the model before it and, for the way an extrude went, on
        `built`, the previewed model. They are a hint: any failure is []."""
        try:
            return plain(DSC.manipulators(feat["type"], feat["params"], self.doc.state_before(index), built,
                                          feat["id"]))
        except Exception:                            # noqa: BLE001
            return []

    def _removed(self, feat, index, built):
        """The mesh of the material a previewed feature takes away (dialog_schema.removed_shape), or None. A hint
        like the drag arrows: any failure is None, and the preview still answers."""
        try:
            gone = DSC.removed_shape(feat["type"], feat["params"], self.doc.state_before(index), built)
            return mesh_out(gone) if gone is not None else None
        except Exception:                            # noqa: BLE001
            return None

    def _outputs_of(self, st, errors, error_refs, encode=None, cls=StudioOutputs):
        """The `cls` (StudioOutputs, or StudioDisplay for `display`) of built state `st`; `encode(part, hidden)`
        encodes each part (default: the PartOut of `Encoder.part`, placed as the engine says)."""
        doc, enc = self.doc, self.engine.encoder
        if encode is None:
            def encode(p, hidden):
                return enc.part(p, hidden=hidden, placed=enc.placed)
        # I1.2: caches big enough that this model stays in them (a preview's `st` may hold more parts than the tabs)
        enc.fit(max(self.engine.studio_part_count(), len(st.parts)))
        enc.set_model([p.shape for p in st.parts.values()])     # I2.3: small parts are meshed relative to it
        for p in st.parts.values():     # I3.7: hand each part its element-name map (encode.element_names reads it)
            if getattr(p, "named", None) is None:
                p.named = st.named(p.id)
        parts = [encode(p, p.id in doc.hidden_parts) for p in st.parts.values()
                 if not p.reference]     # I5.3: a Context body never leaves the studio ...
        context = [encode(p, p.id in doc.hidden_parts) for p in st.parts.values()
                   if p.reference]       # ... except to its own window, in `context`, so it can show and mark them
        sketches = []
        for fid, res in st.sketches.items():
            f = doc.feature(fid)
            sketches.append(sketch_out(fid, f["name"] if f else fid, res))
        connectors = [connector_out(fid, c) for fid, c in st.connectors.items()]
        planes = {str(fid): plain(pl.to_dict()) for fid, pl in st.planes.items()}
        axes = {str(fid): plain(dict(ax)) for fid, ax in getattr(st, "axes", {}).items()}
        from .contract import CanvasOut      # I12.1: the Canvas features' images, in feature order
        canvases = [CanvasOut(**plain(dict(c)), hidden=fid in doc.hidden_features)
                    for fid, c in getattr(st, "canvases", {}).items()]
        features, folders, rollback = feature_list(doc)
        rows = plain(list(doc.configs.get("rows", [])))      # I1.5: the configuration table
        active = min(max(int(doc.configs.get("active", 0)), 0), len(rows) - 1) if rows else 0
        return cls(tab=self.tab, kind=self.kind, name=str(doc.name), revision=self.revision,
                   errors=plain(dict(errors)), consumes=self.consumes, parts=parts, context=context,
                   sketches=sketches, connectors=connectors, variables=plain(dict(st.vars)),
                   planes=planes, axes=axes, error_refs=plain(dict(error_refs)),
                   features=features, folders=folders, rollback=rollback,
                   can_undo=bool(doc.can_undo()), can_redo=bool(doc.can_redo()), canvases=canvases,
                   configs=rows, config_names=list(doc.config_names()), active_config=active)


def _need_index(at, what, n, index):
    if index > n:
        raise BadPick(f"{at}.index: {what} has {n} (got {index}, the first is 1)")


MEASURED = ("face", "edge", "part", "region")      # the kinds freeshape.measure reads; the desktop skips the rest


def _measure_picks(raw):
    """The picks of a measure request as `parse_picks` takes them: `want` is not part of one (BadPick if sent)."""
    if not isinstance(raw, list):
        return raw
    out = []
    for i, p in enumerate(raw):
        if isinstance(p, dict):
            if "want" in p:
                raise BadPick(f"picks[{i}].want: not used by measure")
            p = dict(p, want=["element"])
        out.append(p)
    return out


class _SubShapes:
    """The face, the edge or the whole of a part's shape for a 0-based key, the element lists read once per part."""

    def __init__(self, shapes):
        self.shapes, self.lists = shapes, {}

    def _list(self, kind, pid):
        at = (pid, kind)
        if at not in self.lists:
            self.lists[at] = (K.faces if kind == "face" else K.edges)(self.shapes[pid])
        return self.lists[at]

    def count(self, kind, pid):
        return len(self._list(kind, pid))

    def of(self, kind, key):
        return self.shapes[key[0]] if kind == "part" else self._list(kind, key[0])[key[1]]


def _measured(items, names):
    """`measure.measure(items, names)` as plain JSON values (`Engine.measure`), or None when there is nothing to
    measure or the measuring fails: the desktop shows nothing then."""
    from .. import measure as M
    if not items:
        return None
    try:
        m = M.measure(items, names)
    except Exception:                                         # noqa: BLE001  (the desktop's _measure_text does the same)
        return None
    if not m:
        return None
    line = m.get("line")
    return {"title": str(m["title"]), "rows": [[str(a), str(b)] for a, b in m["rows"]],
            "line": None if line is None else [[float(c) for c in p] for p in line]}


class _StudioRefs:
    """`StudioTab.refs`: the picks read against the model as last built, or against `st` (a dialog's base, F3).
    Reads, never writes: the tab's Document is not touched, nothing is rebuilt and no revision moves."""

    def __init__(self, doc, st=None):
        self.st = doc.state if st is None else st
        self.counts = {}

    def counts_of(self, pid, kind):
        key = (pid, kind)
        if key not in self.counts:
            shape = self.st.parts[pid].shape
            self.counts[key] = len((K.faces if kind == "face" else K.edges if kind == "edge" else K.vertex_points)(shape))
        return self.counts[key]

    def one(self, i, pick):
        st, at = self.st, f"picks[{i}]"
        kind, pid, want = pick["kind"], pick["part"], set(pick["want"])
        if kind in ("region", "sketch_line", "sketch_point"):
            sr = st.sketches.get(pid)
            if sr is None:
                raise BadPick(f"{at}.part: no sketch {pid!r} in this tab")
            if kind == "region":
                _need_index(at, "the sketch has regions: it", len(sr.regions), pick["index"])
                key = (pid, pick["index"] - 1)
            else:
                if pick["entity"] not in sr.sketch.entities:
                    raise BadPick(f"{at}.entity: no entity {pick['entity']!r} in sketch {pid!r}")
                key = (pid, pick["entity"])
        elif kind == "connector":        # I10.3: `part` is the mate_connector feature's id
            if pid not in st.connectors:
                raise BadPick(f"{at}.part: no mate connector {pid!r} in this tab")
            key = (pid,)
        elif pid not in st.parts:
            raise BadPick(f"{at}.part: no part {pid!r} in this tab")
        elif kind == "part":
            key = (pid,)
        else:
            _need_index(at, f"part {pid!r} has {kind}s: it", self.counts_of(pid, kind), pick["index"])
            key = (pid, pick["index"] - 1)
        if kind in ("sketch_line", "sketch_point") and "element" in want:
            # FS-78: a Mate connector on sketch geometry, as the desktop's dialog stores it (ADR 0011): the click
            # point says where on the entity. It has no click, snap or X reference of its own
            item = DSC.mate_sketch_item(sr, pid, pick["entity"], pick["point"])
            if item is not None:
                return dict(PK.result_of(item), stamp={k: None for k in DSC.MATE_STAMP_KEYS})
        part = st.parts.get(pid)
        names = {pid: element_names(SimpleNamespace(shape=part.shape, named=st.named(pid)))} if part else {}
        item = PK.make_item({p: q.shape for p, q in st.parts.items()}, st.sketches, kind, key, want,
                            st.named, names)
        if item is not None:
            got = PK.result_of(item)
            if kind in ("face", "edge") and "element" in want and item[0] == kind:
                # I10.4 (one block): a Mate connector's pick carries its stamp (click, snap, X reference), made
                # from the click point as the desktop's dialog makes it; a face keeps the click, an edge has none
                click = pick["point"] if kind == "face" else None
                got["stamp"] = DSC.connector_stamp(st, item, click, None, {p: q.shape for p, q in st.parts.items()},
                                                   pid)
            return got
        code, reason = PK.refusal(kind, want, shape=part.shape if kind == "face" and part else None)
        return {"ok": False, "code": code, "reason": reason}


class _StudioStart(_StudioRefs):
    """The picks of a new feature's start (`StudioTab.start_feature`), read against the model as last built: the
    refs route's pick format (1-based indices), turned into the viewport's keys (0-based) with the state
    dialog_schema.apply_preselection reads. A pick may leave `want` out. Reads only."""

    def state(self, raw):
        """(state, [(kind, key)]) for `raw` picks; BadPick for a pick the tab has no such element for."""
        raw = [dict(p, want=p.get("want", ["element"])) if isinstance(p, dict) else p for p in raw]
        try:
            picks = PK.parse_picks(raw)
        except ValueError as e:
            raise BadPick(str(e)) from None
        st = self.st
        keys, names = [], {}
        for i, pick in enumerate(picks):
            kind, pid, at = pick["kind"], pick["part"], f"picks[{i}]"
            if kind in ("region", "sketch_line", "sketch_point"):
                sr = st.sketches.get(pid)
                if sr is None:
                    raise BadPick(f"{at}.part: no sketch {pid!r} in this tab")
                if kind == "region":
                    _need_index(at, "the sketch has regions: it", len(sr.regions), pick["index"])
                    key = (pid, pick["index"] - 1)
                else:
                    if pick["entity"] not in sr.sketch.entities:
                        raise BadPick(f"{at}.entity: no entity {pick['entity']!r} in sketch {pid!r}")
                    key = (pid, pick["entity"])
            elif pid not in st.parts:
                raise BadPick(f"{at}.part: no part {pid!r} in this tab")
            elif kind == "part":
                key = (pid,)
            else:
                _need_index(at, f"part {pid!r} has {kind}s: it", self.counts_of(pid, kind), pick["index"])
                key = (pid, pick["index"] - 1)
            if pid in st.parts and pid not in names:
                names[pid] = element_names(SimpleNamespace(shape=st.parts[pid].shape, named=st.named(pid)))
            keys.append((kind, key))
        return _StartState(st, names), keys


class _StartState:
    """What apply_preselection reads on the worker: the built parts' shapes and sketches, with the rest of the
    model state (`named`, `parts`, `vars` ...) as it is."""

    def __init__(self, st, engine_names):
        self._st = st
        self.part_shapes = {p: q.shape for p, q in st.parts.items()}
        self.sketches = st.sketches
        self.engine_names = engine_names

    def __getattr__(self, name):
        return getattr(self._st, name)


def _put(node, path, value):
    """Set `value` at key path `path` (a list) inside dict `node`."""
    for k in path[:-1]:
        node = node[k]
    node[path[-1]] = value


class VariablesTab(_Tab):
    kind = "variables"
    OPS = VARIABLES_OPS

    def _row(self, edit):
        i = _need(edit, "index")
        if not isinstance(i, int) or not 0 <= i < len(self.doc.rows):
            raise EngineError(f"no row {i!r} in “{self.doc.name}”")
        return i

    def _add_row(self, edit):
        self.doc.add_row(str(edit.get("name", "")), str(edit.get("expression", "")), edit.get("index"))

    def _expected_row(self, edit):
        """The index of the row `edit` names, refused when its `expect` (if any) is not that row now."""
        i = self._row(edit)
        want = edit.get("expect")
        if want is not None:
            row = self.doc.rows[i]
            if not isinstance(want, dict) or any(str(want.get(k, "")) != row.get(k, "")
                                                 for k in ("name", "expression")):
                raise EngineError(f"row {i} of “{self.doc.name}” is not {want!r} now")
        return i

    def _set_row(self, edit):
        self.doc.set_row(self._expected_row(edit), name=edit.get("name"), expression=edit.get("expression"))

    def _remove_row(self, edit):
        self.doc.remove_row(self._expected_row(edit))

    def values(self):
        return self.doc.values()[0]

    def outputs(self):
        doc = self.doc
        values, errors = doc.values()
        return VariablesOutputs(tab=self.tab, kind=self.kind, name=str(doc.name), revision=self.revision,
                                errors={str(i): m for i, m in errors.items()}, consumes=(),
                                variables=plain(dict(values)), rows=plain([dict(r) for r in doc.rows]))


class _ConsumerTab(_Tab):
    """A tab that consumes other tabs' outputs through the engine's CrossTabInputs."""

    def _refresh(self):
        raise NotImplementedError

    def sync(self, force=False):
        if self._syncing or not (force or self.seen != self.engine.generation):
            return
        self._syncing = True
        try:
            with self.engine.inputs.recording(self.tab) as used:
                self._refresh()
            self.consumes = tuple(used)
            self.seen = self.engine.generation
        finally:
            self._syncing = False

    def rebuild(self):
        self.sync(force=True)

    def apply(self, edit):
        # the "refresh" edit is a forced sync (its name would otherwise dispatch to the _refresh hook)
        if isinstance(edit, dict) and edit.get("op") == "refresh":
            return self.sync(force=True)
        return super().apply(edit)

    def _save(self, edit):
        self.engine.inputs.repair(self.doc)
        super()._save(edit)

    def data(self):
        self.engine.inputs.repair(self.doc)      # as `_save` does before writing
        return super().data()


class AssemblyTab(_ConsumerTab):
    kind = "assembly"
    OPS = ASSEMBLY_OPS

    def export(self, fmt, parts, options):
        self.sync()
        return export_document(self.doc, fmt, parts, options)

    def _refresh(self):
        self.doc.refresh(solve=True, notify=False)

    def measure(self, picks):
        """`Engine.measure` in an Assembly: `part` is an instance id and its shape is read where the instance is
        placed (`AssemblyDoc.world_shape`, what the desktop's Assembly view measures); a part is named by its
        instance. An Assembly draws no sketch regions, so only faces, edges and parts are measured."""
        try:
            picks = PK.parse_picks(_measure_picks(picks))
        except ValueError as e:
            raise BadPick(str(e)) from None
        self.sync()
        doc, world = self.doc, {}
        for i, pick in enumerate(picks):
            iid = pick["part"]
            if doc.instance(iid) is None:      # refused for every kind, a skipped one too
                raise BadPick(f"picks[{i}].part: no instance {iid!r} with a part in this tab")
            if pick["kind"] not in ("face", "edge", "part"):
                continue
            if iid not in world:
                world[iid] = doc.world_shape(iid)
            if world[iid] is None:
                raise BadPick(f"picks[{i}].part: no instance {iid!r} with a part in this tab")
        shapes = _SubShapes(world)
        items, names = [], []
        for i, pick in enumerate(picks):
            kind, iid = pick["kind"], pick["part"]
            if kind not in ("face", "edge", "part"):
                continue
            if kind != "part":
                _need_index(f"picks[{i}]", f"instance {iid!r} has {kind}s: it", shapes.count(kind, iid), pick["index"])
            items.append((kind, shapes.of(kind, (iid, pick.get("index", 1) - 1))))
            names.append(doc.instance(iid).get("name") if kind == "part" else None)
        return _measured(items, names)

    def _instance(self, iid):
        if self.doc.instance(iid) is None:
            raise EngineError(f"no instance {iid!r} in “{self.doc.name}”")
        return iid

    def _mate(self, mid):
        if self.doc.mate(mid) is None:
            raise EngineError(f"no mate {mid!r} in “{self.doc.name}”")
        return mid

    def _move_instance(self, edit):
        T = np.asarray(_need(edit, "T"), float)
        if T.shape != (4, 4):
            raise EngineError("T must be a 4x4 matrix")
        self.doc.move_instance(self._instance(_need(edit, "instance")), T, solve=bool(edit.get("solve", True)))

    def _set_hidden(self, edit):
        self.doc.set_hidden(self._instance(_need(edit, "instance")), bool(_need(edit, "value")))

    def _set_fixed(self, edit):
        self.doc.set_fixed(self._instance(_need(edit, "instance")), bool(_need(edit, "value")))

    def _set_suppressed(self, edit):
        self.doc.set_suppressed(self._mate(_need(edit, "mate")), bool(_need(edit, "value")))

    def _insert_pinned(self, tab, document, version, config):
        """(the package of the Part Studio `tab` of `document` at `version` in configuration `config`, its name, the
        keys an instance's source carries for them)."""
        if not (isinstance(tab, str) and isinstance(document, str) and document and isinstance(version, str)
                and version):
            raise EngineError("insert: another Document needs its id, one of its Version names and a tab")
        if document == self.engine.inputs.resolver.own_id:
            raise EngineError("insert: leave out document and version for a Part Studio of this Document")
        src = {"kind": "studio", "tab": tab, "part": None, "document": document, "version": version,
               **({"config": config} if config else {})}
        try:
            view = self.engine.inputs.external(src, "studio")
            if config and config not in view.config_names():
                raise EngineError(f"insert: “{view.name}” has no configuration {config!r}")
            package = self.engine.inputs.studio(src)
        except K.KernelError as e:
            raise EngineError(f"insert: {e}") from e
        return package, str(view.name), {"document": document, "version": version}

    def _insert(self, edit):
        """Parts of a Part Studio tab of this Document, or of another one at a pinned Version, in one undo step
        (AssemblyDoc.insert_parts: the desktop's Insert panel runs the same code)."""
        tab, part = _need(edit, "tab"), edit.get("part")
        T = edit.get("T")
        if T is not None:
            T = np.asarray(T, float)
            if T.shape != (4, 4):
                raise EngineError("T must be a 4x4 matrix")
        config = edit.get("config")
        if edit.get("document") is not None or edit.get("version") is not None:
            if config not in (None, "") and not isinstance(config, str):
                raise EngineError(f"insert: {config!r} is not a configuration name")
            package, name, pin = self._insert_pinned(tab, edit.get("document"), edit.get("version"), config)
            parts = package.parts                              # what that Version publishes
        else:
            hit = self.engine.provide("studio", tab=tab) if isinstance(tab, str) else None
            if hit is None:
                raise EngineError(f"insert: {tab!r} is not a Part Studio of this Document")
            studio = hit[1]
            name, pin = studio.name, {}
            if config not in (None, "") and not (isinstance(config, str) and config in studio.config_names()):
                raise EngineError(f"insert: “{name}” has no configuration {config!r}")
            st = studio.state_for(config) if config else studio.state   # I1.8: the parts as that configuration has them
            parts = st.parts
        insertable = {pid: p for pid, p in parts.items()
                      if not getattr(p, "reference", False) and not K.is_surface(p.shape)}
        if part is None:
            pids = list(insertable)
            if not pids:
                raise EngineError(f"insert: “{name}” has no parts to insert")
        elif isinstance(part, str) and part in insertable:
            pids = [part]
        elif isinstance(part, str) and part in parts:
            raise EngineError(f"insert: “{parts[part].name}” is a reference body or surface, which is not inserted")
        else:
            raise EngineError(f"insert: “{name}” has no part {part!r}")
        entries = [({**links.studio_source(SimpleNamespace(id=tab, name=name), pid, **pin),
                     **({"config": config} if config else {})}, insertable[pid].shape)     # as insert_studio_parts
                   for pid in pids]
        ids, errors = self.doc.insert_parts(entries, whole=part is None, T=T)
        if errors:                                     # all or nothing: put back what was there
            self.doc.undo()
            self.doc._redo.clear()
            raise EngineError("; ".join(errors))
        self.sync(force=True)                          # records the new links in the Link graph

    def _insert_step(self, edit):
        """The solids of a STEP file, one instance each, in one undo step (AssemblyDoc.insert_step_parts: the desktop's
        Insert from file runs the same code). The file is held as a blob only if it is inserted."""
        import base64
        import binascii
        from .. import step_import
        doc = self.doc
        kept = set(doc.blobs)
        if ("data" in edit) == ("blob" in edit):
            raise EngineError("insert_step needs data (the file, base64) or blob (its key among the tab's blobs)")
        if "blob" in edit:                               # hosted mode: the file is in the tab's blobs already
            key = edit["blob"]
            try:
                raw = doc._blob_get(key, blobstore.IMPORT_MAX_BYTES) if isinstance(key, str) else None
            except blobstore.BlobError as e:
                raise EngineError(f"insert_step: no STEP file under blob {str(key)[:64]!r}: {e}") from e
            if raw is None or step_import.sniff(raw) != "step":
                if isinstance(key, str) and key not in kept:
                    doc.blobs.pop(key, None)             # read_held kept it; it is not inserted
                raise EngineError("insert_step: the blob is not a STEP file (ISO-10303-21;)")
        else:
            text = edit["data"]
            try:
                raw = base64.b64decode(text, validate=True) if isinstance(text, str) else None
            except (binascii.Error, ValueError):
                raw = None
            if raw is None or step_import.sniff(raw) != "step":
                raise EngineError("insert_step: the data is not a STEP file (ISO-10303-21;)")
        fname = step_import.clean_file_name(edit.get("filename"), "step")
        key = doc.add_step_blob(raw)

        def refuse(text):
            if key not in kept:
                doc.blobs.pop(key, None)
            raise EngineError(text)
        try:
            n = len(doc._step_parts({"blob": key}))
        except Exception as e:                           # noqa: BLE001 -- the kernel's reader says why
            refuse(f"insert_step: couldn't read {fname}: {e}")
        if not n:
            refuse(f"insert_step: {fname} has no solid to insert")
        ids, errors = doc.insert_step_parts(key, fname)
        if errors:                                       # all or nothing: put back what was there
            doc.undo()
            doc._redo.clear()
            refuse("; ".join(errors))

    # -- I10.4 (one block): the origin connector edit
    def _add_origin_connector(self, edit):
        """A mate connector at the origin of an instance's part (AssemblyDoc.add_instance_origin_connector, which the
        desktop's context menu runs): one undo step, none when the instance has one already."""
        name = edit.get("name")
        if name is not None and (not isinstance(name, str) or not name.strip() or len(name) > 200):
            raise EngineError("name must be text of 1 to 200 characters")
        self.doc.add_instance_origin_connector(self._instance(_need(edit, "instance")), name.strip() if name else None)

    # -- I2.6 (one block): Standard parts, freeshape/standard_insert.py
    def _standard_picks(self, picks):
        """The edit's hole picks ([{instance, kind, index (1-based), point?}]) as standard_insert takes them
        ({inst, kind, index (0-based), click}). BadPick naming the pick for a malformed one, or one naming an instance
        without a part or an element past the end."""
        if picks is None:
            return []
        if not isinstance(picks, list) or len(picks) > PK.MAX_PICKS:
            raise BadPick(f"picks: must be a list of at most {PK.MAX_PICKS} face or edge picks")
        out = []
        for n, p in enumerate(picks):
            where = f"picks[{n}]"
            if not isinstance(p, dict):
                raise BadPick(f"{where}: must be an object")
            iid, kind, index, point = p.get("instance"), p.get("kind"), p.get("index"), p.get("point")
            part = self.doc.parts.get(iid) if isinstance(iid, str) else None
            if part is None or self.doc.instance(iid) is None:
                raise BadPick(f"{where}.instance: no instance {iid!r} with a part in this tab")
            if kind not in ("face", "edge"):
                raise BadPick(f"{where}.kind: must be \"face\" or \"edge\"")
            count = len(K.faces(part.shape) if kind == "face" else K.edges(part.shape))
            if isinstance(index, bool) or not isinstance(index, int) or not 1 <= index <= count:
                raise BadPick(f"{where}.index: must be a whole number from 1 to {count} (the instance's {kind}s)")
            if point is not None:
                if (not isinstance(point, (list, tuple)) or len(point) != 3
                        or not all(isinstance(v, (int, float)) and not isinstance(v, bool) and np.isfinite(v)
                                   for v in point)):
                    raise BadPick(f"{where}.point: must be [x, y, z], three numbers")
                point = [float(v) for v in point]
            out.append({"inst": iid, "kind": kind, "index": index - 1, "click": point})
        return out

    @staticmethod
    def _standard_cls(type_id):
        from ..pyfeature import registry
        cls = registry.standard_part(type_id)
        if cls is None:
            raise EngineError(f"no Standard part {type_id!r} is installed")
        return cls

    @staticmethod
    def _standard_params(params):
        if params is None:
            return {}
        if not isinstance(params, dict):
            raise EngineError("params must be an object")
        return copy.deepcopy(params)

    def _plan(self, type_id, picks, base):
        from .. import standard_insert as SI
        try:
            return SI.plan_insert(self.doc, type_id, picks, base)
        except K.KernelError as e:
            raise EngineError(str(e)) from e

    def _insert_standard(self, edit):
        """Standard parts (the desktop's Standard parts pane runs the same code): with picks that find holes the type
        fits, one instance and one fastened Mate per hole (standard_insert.plan_insert, apply_insert); otherwise
        `quantity` free instances (standard_insert.insert_free). One undo step; a refusal changes nothing."""
        from .. import standard_insert as SI
        type_id = _need(edit, "type")
        self._standard_cls(type_id)
        params = self._standard_params(edit.get("params"))
        picks = self._standard_picks(edit.get("picks"))
        lengths = edit.get("lengths")
        if lengths is not None and not isinstance(lengths, dict):
            raise EngineError("lengths must be an object {size: length}")
        try:
            if picks:
                base = {k: v for k, v in params.items() if k not in ("size", "length")}
                plan = self._plan(type_id, picks, base)
                if plan["groups"]:
                    by_size = dict(lengths or {})
                    if not by_size and params.get("size") is not None and params.get("length") is not None:
                        by_size = {params["size"]: params["length"]}
                    SI.apply_insert(self.doc, plan, by_size, base)
                    return
            quantity = edit.get("quantity", 1)
            if isinstance(quantity, bool):
                raise EngineError(f"Quantity must be a whole number of at least 1, not {quantity!r}")
            SI.insert_free(self.doc, type_id, params, quantity)
        except K.KernelError as e:
            raise EngineError(str(e)) from e

    def _set_standard_params(self, edit):
        """Change Standard part instances' params (AssemblyDoc.set_standard_params, which the desktop's Standard parts
        dialog runs): one undo step. All or nothing: when any instance refuses, the ones that took it are put back."""
        ids = _need(edit, "ids")
        if not isinstance(ids, list) or not ids or not all(isinstance(i, str) for i in ids):
            raise EngineError("ids must be a list of instance ids")
        changes = _need(edit, "params")
        if not isinstance(changes, dict) or not changes:
            raise EngineError("params must be an object with at least one param")
        res = self.doc.set_standard_params(ids, copy.deepcopy(changes))
        if res["rejected"]:
            if res["changed"]:
                self.doc.undo()
                self.doc._redo.clear()
            iid, why = next(iter(res["rejected"].items()))
            inst = self.doc.instance(iid)
            raise EngineError(f"{inst['name'] if inst else iid}: {why}")

    def plan_standard(self, type_id, picks, params=None):
        """`Engine.plan_standard`: standard_insert.plan_insert on the tab as it is, its targets in the edit's terms
        (instance ids, 1-based edge indices). Changes nothing."""
        self._standard_cls(type_id)
        params = self._standard_params(params)
        picks = self._standard_picks(picks)
        self.sync()
        base = {k: v for k, v in params.items() if k not in ("size", "length")}
        plan = self._plan(type_id, picks, base) if picks else {"type": type_id, "groups": [], "unmatched": []}

        def target(t):
            return {"instance": str(t["inst"]), "edge": int(t["edge"]) + 1, "diameter": float(t["diameter"]),
                    "centre": [float(v) for v in t["centre"]]}
        return {"type": type_id,
                "groups": [{"size": str(g["size"]), "targets": [target(t) for t in g["targets"]],
                            "lengths": plain(list(g["lengths"])), "default_length": plain(g["default_length"])}
                           for g in plan["groups"]],
                "unmatched": [target(t) for t in plan["unmatched"]]}

    def _rename(self, edit):
        oid = _need(edit, "id")
        if self.doc.instance(oid) is None and self.doc.mate(oid) is None:
            raise EngineError(f"no instance or mate {oid!r} in “{self.doc.name}”")
        self.doc.rename(oid, str(_need(edit, "name")))

    def _delete_instances(self, edit):
        self.doc.delete_instances(set(_need(edit, "ids")))

    def _delete_mates(self, edit):
        self.doc.delete_mates(set(_need(edit, "ids")))

    def _solve(self, edit):
        self.doc.solve()

    # -- I5.3: raw restore edits (the ops an inverse is made of, hosted/inverse.py). Each checks against the tab's data
    # as `data()` gives it (what an inverse was computed from), changes the doc's lists as given, then re-reads parts as
    # AssemblyDoc.undo does, without a solve.
    _ITEM_LISTS = ("instances", "mates", "groups", "relations", "connectors", "patterns")
    _ROOT_KEYS = ("name", "uid", "explode")

    def _list(self, edit):
        lst = _need(edit, "list")
        if lst not in self._ITEM_LISTS:
            raise EngineError(f"list must be one of {', '.join(self._ITEM_LISTS)}")
        return lst

    def _seen(self):
        """The tab's data as `data()` gives it, parsed (its blobs left out)."""
        self.engine.inputs.repair(self.doc)
        return json.loads(self.doc.to_data())

    def _seen_item(self, seen, iid):
        for lst in self._ITEM_LISTS:
            for x in seen.get(lst) or []:
                if x.get("id") == iid:
                    return lst, x
        raise EngineError(f"no item {iid!r} in “{self.doc.name}”")

    def _raw_done(self):
        doc = self.doc
        for i in doc.instances:                  # as AssemblyDoc._restore: parts of instances that came back
            if i["id"] not in doc.parts:
                try:
                    doc.parts[i["id"]] = doc._resolve(i)
                except Exception:
                    pass
        doc.refresh(solve=False)

    def _set_value(self, edit):
        iid, key = edit.get("item"), _need(edit, "key")
        if not isinstance(key, list) or not key:
            raise EngineError("key must be a list of keys")
        seen = self._seen()
        if iid is None:
            if key[0] not in self._ROOT_KEYS:
                raise EngineError(f"the tab's own keys are {', '.join(self._ROOT_KEYS)}")
            # the data leaves out an explode with no steps; the doc always has one
            node = {k: seen.get(k, getattr(self.doc, k)) for k in self._ROOT_KEYS}
            target = {k: getattr(self.doc, k) for k in self._ROOT_KEYS}
        else:
            lst, node = self._seen_item(seen, iid)
            target = next(x for x in getattr(self.doc, lst) if x["id"] == iid)
        for k in key:
            if not isinstance(node, dict) or k not in node:
                raise EngineError(f"no key {key!r} in {iid or 'the tab'!r}")
            node = node[k]
        if "expect" in edit and json.dumps(node, sort_keys=True) != json.dumps(edit["expect"], sort_keys=True):
            raise EngineError(f"{iid or 'the tab'!r} {key!r} has changed since")
        self.doc.checkpoint()
        _put(target, key, copy.deepcopy(edit.get("value")))
        if iid is None:
            setattr(self.doc, key[0], target[key[0]])
        self._raw_done()

    def _add_item(self, edit):
        lst, item = self._list(edit), _need(edit, "item")
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            raise EngineError("item must be a dict with an id")
        seen = self._seen()
        if any(x.get("id") == item["id"] for x in sum((seen.get(k) or [] for k in self._ITEM_LISTS), [])):
            raise EngineError(f"id {item['id']!r} is taken in “{self.doc.name}”")
        items = getattr(self.doc, lst)
        index = edit.get("index")
        if index is not None and (not isinstance(index, int) or not 0 <= index <= len(items)):
            raise EngineError(f"index must be 0 to {len(items)}")
        self.doc.checkpoint()
        items.insert(len(items) if index is None else index, copy.deepcopy(item))
        self._raw_done()

    def _expect_hash(self, item, want, what):
        """Refused when `want` is given and is not sha256 of `item` as canonical JSON (inverse.item_hash)."""
        text = json.dumps(item, sort_keys=True, separators=(",", ":"), default=str)
        if want is not None and hashlib.sha256(text.encode("utf-8")).hexdigest() != want:
            raise EngineError(f"{what} has changed since")

    def _remove_items(self, edit):
        lst, ids = self._list(edit), _need(edit, "ids")
        if not isinstance(ids, list):
            raise EngineError("ids must be a list")
        seen = {x["id"]: x for x in self._seen().get(lst) or []}
        hashes = edit.get("expect_hashes") or {}
        for iid in ids:
            if iid not in seen:
                raise EngineError(f"no {lst[:-1]} {iid!r} in “{self.doc.name}”")
            self._expect_hash(seen[iid], hashes.get(iid), repr(iid))
        self.doc.checkpoint()
        setattr(self.doc, lst, [x for x in getattr(self.doc, lst) if x["id"] not in set(ids)])
        self._raw_done()

    def _replace_item(self, edit):
        lst, item = self._list(edit), _need(edit, "item")
        if not isinstance(item, dict):
            raise EngineError("item must be a dict with an id")
        seen = next((x for x in self._seen().get(lst) or [] if x["id"] == item.get("id")), None)
        if seen is None:
            raise EngineError(f"no {lst[:-1]} {item.get('id')!r} in “{self.doc.name}”")
        self._expect_hash(seen, edit.get("expect_hash"), repr(item["id"]))
        self.doc.checkpoint()
        items = getattr(self.doc, lst)
        items[next(i for i, x in enumerate(items) if x["id"] == item["id"])] = copy.deepcopy(item)
        self._raw_done()

    def _connector(self, c):
        frame = c.get("frame") or {}
        world = {}
        if frame:
            world = A.frame_to_json(self.doc.world_frame(c))
        index = c.get("index")
        return ConnectorOut(instance=str(c.get("inst")), kind=str(c.get("kind")),
                            index=None if index is None else int(index) + 1,
                            frame=plain(dict(frame)), world=plain(world))

    # -- I10.3: the connectors an instance offers (block 1 of 1 in this file; the other piece is one keyword in the
    #    InstanceOut call of outputs below)
    def _instance_connectors(self, iid):
        """[InstanceConnectorOut] for instance `iid`: what its Part Studio publishes plus its origin connector, each with
        its frame placed by the instance's transform. One that cannot be placed is left out, as the desktop does."""
        out = []
        for pc in self.doc.published_connectors(iid) or []:
            try:
                end = self.doc.named_connector(iid, pc["id"])
                world = A.frame_to_json(self.doc.world_frame(end))
            except Exception:
                continue
            frame = {k: [float(v) for v in pc["frame"][k]] for k in ("o", "z", "x")}
            out.append(InstanceConnectorOut(id=str(pc["id"]), name=str(pc.get("name", "")), frame=frame,
                                            world={k: [float(v) for v in world[k]] for k in ("o", "z", "x")},
                                            kind=str(end.get("kind", "connector"))))
        return out

    def apply(self, edit):
        self._travel = None                 # (only the outputs after a move that carried an amount say how far it went)
        try:
            super().apply(edit)
        finally:
            # the freedoms are held only while the last edit was a move of the open drag (see _freedoms): any other
            # edit, move_end or one from elsewhere while a drag was never closed, has them worked out afresh. The
            # drag itself stays open as it was: a later move_to still moves from the placements at its move_begin.
            self._free_held = (isinstance(edit, dict) and edit.get("op") in ("move_begin", "move_to")
                               and getattr(self, "_drag", None) is not None)

    def _freedoms(self):
        """AssemblyDoc.instance_freedoms for the outputs, worked out once per state of the Assembly it depends on
        (placements, fixed and suppressed, the parts' shapes, mates, Relations, Groups, conflicts and errors) and
        not for the moves of a drag: every move_to builds the outputs several times. While the last edit was a
        move of the open drag the outputs carry the freedoms worked out before it, each instance's moved with the
        instance (its axes and origins by the change of its placement since): a hinge's ring stays on its pin, a
        sliding part's goes with it. That is exact when the axis is the instance's own or one it turns about; where
        the axis belongs to the other part and the instance slides off it (a slot sliding over a fixed pin), the
        ring goes with the instance until the drag's next other edit, move_end included, works it out again."""
        doc = self.doc
        cached = getattr(self, "_free_cache", None)
        if cached is not None and getattr(self, "_free_held", False):
            return self._carried(*cached[1:])
        digest = lambda p: None if p is None else self.engine.encoder.brep(p.shape)[1]     # (kept by the encoder)
        key = json.dumps([[(i["id"], i["T"], bool(i.get("fixed")), bool(i.get("suppressed")), digest(doc.parts.get(i["id"])))
                           for i in doc.instances],
                          doc.mates, doc.relations, doc.groups, sorted(doc._conflicts), sorted(doc.errors.items())],
                         sort_keys=True, default=str)
        if cached is not None and cached[0] == key:
            return cached[1]
        try:
            value = doc.instance_freedoms()
        except Exception as e:                               # noqa: BLE001  (the handles fall back to the part's axes)
            value = {}
            at = traceback.extract_tb(e.__traceback__)[-1]
            cause = (type(e).__name__, at.filename, at.lineno)       # not the message: its numbers differ every time
            if cause not in _FREEDOMS_FAILED:                # said once per cause: every outputs build would repeat it
                _FREEDOMS_FAILED.add(cause)
                print(f"[engine] instance_freedoms failed, Drag handles fall back to the part's axes: "
                      f"{type(e).__name__}: {e}\n{traceback.format_exc()}", file=sys.stderr, flush=True)
        self._free_cache = (key, value, {i["id"]: np.array(i["T"], float) for i in doc.instances})
        return value

    def _carried(self, value, Ts):
        """Freedoms worked out at the placements Ts, each instance's moved rigidly to where the instance is now."""
        out = {}
        for iid, free in value.items():
            inst = self.doc.instance(iid)
            if inst is None or iid not in Ts:
                continue
            D = np.array(inst["T"], float) @ np.linalg.inv(Ts[iid])
            if np.allclose(D, np.eye(4), atol=1e-12):
                out[iid] = free
                continue
            turn = lambda v: [float(a) for a in D[:3, :3] @ np.asarray(v, float)]
            out[iid] = {"turn": [{"axis": turn(t["axis"]),
                                  "origin": [float(a) for a in D[:3, :3] @ np.asarray(t["origin"], float) + D[:3, 3]]}
                                 for t in free["turn"]],
                        "slide": [{"axis": turn(t["axis"])} for t in free["slide"]]}
        return out

    def outputs(self):
        return self._outputs_of(None, AssemblyOutputs)

    def state(self):
        """`_Tab.state`: the Assembly re-read from its inputs and solved, as `outputs` does first; its errors."""
        self.sync()
        return self._state_of(self.doc.errors)

    def display(self, known):
        """`Engine.display`: (AssemblyDisplay, {mesh key: FSM1 bytes}) of the tab as `outputs` reads it, every distinct
        part encoded placed as a DisplayPart, with a block only for each mesh key not in `known`. The mesh key
        carries the encoder's model size as it stands (an Assembly does not set it, as `outputs` does not)."""
        enc, have, blocks = self.engine.encoder, set(known), {}

        def encode(p):
            dp, block = enc.display_part(p, hidden=False, known=have)
            if block is not None:
                blocks[dp.mesh] = block
                have.add(dp.mesh)
            return dp

        return self._outputs_of(encode, AssemblyDisplay), blocks

    def _outputs_of(self, encode, cls):
        """The `cls` (AssemblyOutputs, or AssemblyDisplay for `display`) of the tab; `encode(part)` makes each
        distinct part's entry (default: the PartOut of `Encoder.part`)."""
        self.sync()
        doc, enc = self.doc, self.engine.encoder
        parts, instances, mates = {}, [], []
        freedoms = self._freedoms()
        for inst in doc.instances:
            p = doc.parts.get(inst["id"])
            key = None
            if p is not None:
                po = enc.part(p) if encode is None else encode(p)
                if po.hash not in parts:
                    # the part's Element names, as the Part Studio it links to has them (a STEP part has none)
                    src = inst.get("source") or {}
                    named = getattr(p, "named", None)
                    # a worker's parts carry the names the parent sent (worker._part); in this process the studio hands
                    # them out only once it has produced its own outputs, so ask it
                    if named is None and not hasattr(self.engine, "upstream") \
                            and src.get("kind") not in ("step", "standard") and not A.is_sketch_source(src):
                        named = self.engine.inputs.named(src)
                    po.names = element_names(SimpleNamespace(named=named, shape=p.shape))
                    parts[po.hash] = po
                key = po.hash
            instances.append(InstanceOut(
                id=str(inst["id"]), name=str(inst.get("name", "")), part=key,
                T=[[float(x) for x in row] for row in doc.T(inst["id"])], hidden=bool(inst.get("hidden")),
                fixed=bool(inst.get("fixed")), color=tuple(float(c) for c in doc.instance_color(inst)),
                source=plain(copy.deepcopy(inst.get("source") or {})),
                connectors=self._instance_connectors(inst["id"]), free=plain(freedoms.get(inst["id"]))))
        for m in doc.mates:
            rest = {k: v for k, v in m.items() if k not in ("id", "name", "type", "suppressed", "a", "b")}
            mates.append(MateOut(id=str(m["id"]), name=str(m.get("name", "")), type=str(m.get("type")),
                                 suppressed=bool(m.get("suppressed")), a=self._connector(m["a"]),
                                 b=self._connector(m["b"]), params=plain(rest)))
        relations = [RelationOut(id=str(r["id"]), name=str(r.get("name", "")), type=str(r.get("type")),
                                 a=plain({k: r["a"][k] for k in ("mate", "dof")}),
                                 b=plain({k: r["b"][k] for k in ("mate", "dof")}),
                                 ratio=float(r.get("ratio", 1.0)), reverse=bool(r.get("reverse")),
                                 suppressed=bool(r.get("suppressed")), error=doc.errors.get(r["id"]))
                     for r in doc.relations]
        return cls(tab=self.tab, kind=self.kind, name=str(doc.name), revision=self.revision,
                   errors=plain(dict(doc.errors)), consumes=self.consumes, parts=parts,
                   instances=instances, mates=mates, relations=relations, dof=int(doc.dof),
                   travel=getattr(self, "_travel", None))

    # -- a drag by a Drag handle (I8.2): move_to is absolute against the placements move_begin remembered, so a
    # dropped (stale) move_to loses nothing; move_begin opens the one undo step and move_end closes it.
    def _drag_close(self):
        d, self._drag = getattr(self, "_drag", None), None
        if self.doc._defer_status:
            self.doc._defer_status = False
            self.doc._update_status()           # the per-mate status and freedom count the drag's moves left out
        if d is not None and len(self.doc._undo) == d["undo_len"] and not any(
                not np.allclose(i["T"], d["T"][i["id"]], atol=1e-9) for i in self.doc.instances if i["id"] in d["T"]):
            self.doc._undo.pop()                      # nothing moved (or the mates put everything back): no undo step
        return d

    def _move_begin(self, edit):
        iid = self._instance(_need(edit, "instance"))
        # the first position, sent with the press (one round trip less): checked before the drag is opened, so one
        # that is refused leaves no drag open and no undo step behind
        goal = _drag_goal(edit) if any(k in edit for k in MOVE_GOALS) else None
        self._drag_close()
        redo = list(self.doc._redo)                 # (the checkpoint clears it; a drag that is given up puts it back)
        self.doc.checkpoint()
        self.doc._defer_status = True               # the status of every mate is worked out once, when the drag ends
        self._drag = {"inst": iid, "undo_len": len(self.doc._undo), "redo": redo,
                      "T": {i["id"]: copy.deepcopy(i["T"]) for i in self.doc.instances}}
        if goal is not None:
            self._move_to(edit)

    def _move_to(self, edit):
        """The drag's goal, absolute against the placements at move_begin (FS-78): the dragged instance goes as
        near it as its mates allow, by the rules the desktop's triad and body drag use (AssemblyDoc.follow_motion
        and follow_point). T: a 4x4 world motion, a turn when it rotates and a slide when it does not ("goal":
        "turn" | "slide" says which outright). Or point: {"local": the grabbed point in the instance's own
        space, "target": the world point it should reach, "plane": two world directions the miss is measured
        along, e.g. the view's right and up; without it, all three}. exact (a typed value): solved until the pose
        stops changing, with no time limit; a move without it takes a drag's few steps, and move_end finishes it."""
        d = getattr(self, "_drag", None)
        if d is None:
            raise EngineError("move_to without move_begin")
        goal = _drag_goal(edit)
        exact = edit.get("exact") is True or goal[0] == "amount"
        self.doc._drag_cut = False
        self._travel = AssemblyTab._follow(self, d, goal, exact)
        # what move_end needs to know: the goal, whether the time budget cut it short, and the revision it was made at
        d["goal"], d["cut"], d["rev"] = goal, bool(self.doc._drag_cut) and not exact, getattr(self, "revision", None)
        self.doc.notify()

    def _follow(self, d, goal, exact, budget=False):
        """Take the open drag `d` towards `goal` (_drag_goal): a drag's few steps within its time (`budget`: seconds,
        None for no limit, False for DRAG_BUDGET_S), or exactly. Returns the amount done for a goal that is an
        amount (a typed value), else None."""
        doc, iid = self.doc, d["inst"]
        iters, budget = (EXACT_ITERS, None) if exact else (DRAG_ITERS, DRAG_BUDGET_S if budget is False else budget)
        if goal[0] != "point" and "pts" not in d:
            # the points that pin the pose down: the instance's middle (the point a slide carries) and its
            # own X and Y from there, a part's size long (the directions a turn aims)
            lo, hi = (np.asarray(v, float) for v in K.bbox(doc.world_shape(iid)))
            Ti = np.linalg.inv(np.array(doc.instance(iid)["T"], float))
            o = Ti[:3, :3] @ ((lo + hi) / 2) + Ti[:3, 3]
            size = max(float(np.linalg.norm(hi - lo)) / 2, 1.0)
            d["pts"] = [o, o + np.array([size, 0.0, 0.0]), o + np.array([0.0, size, 0.0])]
        if goal[0] == "amount":
            _, turn, axis, origin, amount = goal

            def motion_at(a):
                M = np.eye(4)
                if turn:
                    M[:3, :3] = A.rodrigues(axis * np.radians(a))
                    M[:3, 3] = origin - M[:3, :3] @ origin
                else:
                    M[:3, 3] = axis * a
                return M
            T0s = {k: np.array(T, float) for k, T in d["T"].items()}
            return doc.follow_amount(iid, motion_at, amount, T0s, d["pts"], turn, iters=iters)
        for _ in range(EXACT_ROUNDS if exact else 1):
            before = [copy.deepcopy(i["T"]) for i in doc.instances]
            if goal[0] == "point":
                _, local, target, P = goal
                if not any(doc.instance(i).get("fixed") for i in doc.moves_with(iid)):
                    for i in doc.instances:               # the free set slides from where it started: absolute
                        if i["id"] in d["T"]:
                            i["T"] = copy.deepcopy(d["T"][i["id"]])
                doc.follow_point(iid, local, target, P, iters=iters, budget=budget, fine=exact)
            else:
                _, M, turn = goal
                T0s = {k: np.array(T, float) for k, T in d["T"].items()}
                doc.follow_motion(iid, M, T0s, d["pts"], turn=turn, iters=iters, budget=budget, fine=exact)
            if all(np.allclose(i["T"], T, atol=1e-10) for i, T in zip(doc.instances, before)):
                break
        return None

    def _move_end(self, edit):
        """Close the drag. A last move that its time budget cut short is given its steps first, without the budget, so
        where a drag ends does not depend on how fast the machine was; a move that had its steps stands as it was
        seen (nothing shifts on release, and the end costs no solve). Not when any edit came in between (an undo, a
        limit set): the drag's goal is not followed under a state the user has changed since."""
        d = getattr(self, "_drag", None)
        if edit.get("cancel") not in (None, True, False):
            raise EngineError("cancel: true or false")
        if d is not None and edit.get("cancel") is True:
            # given up (the pointer was taken away, Escape): everything as move_begin found it, and no trace of the
            # drag on the undo or the redo stack (what could be redone before the press can be redone after it)
            self._drag = None
            self.doc._defer_status = False
            doc, redo = self.doc, d.get("redo", [])
            if len(doc._undo) == d["undo_len"]:
                doc._restore(doc._undo.pop())
                doc._redo[:] = redo
                doc.refresh(solve=False)
            else:
                if doc._redo and len(doc._undo) + len(doc._redo) == d["undo_len"]:
                    # nothing but undos since the press: the first took the drag's step off the undo stack, put
                    # everything back and left the dragged poses to be redone; those go, and what could be redone
                    # before the press comes back under whatever the undos added
                    doc._redo[:] = redo + doc._redo[1:]
                doc._update_status()
            return
        rev = getattr(self, "revision", None)
        if d is not None and d.get("cut") and rev is not None and d.get("rev") is not None and rev == d["rev"] + 1:
            self._follow(d, d["goal"], False, budget=None)
            self.doc.notify()
        self._drag_close()

    # -- mates from a mate dialog (I10.5): the edits its accept sends, checked here because any client may send them
    def _checked_mate(self, edit):
        m = _need(edit, "mate")
        if not isinstance(m, dict) or not isinstance(m.get("id"), str) or m.get("type") not in A.MATE_TYPES:
            raise EngineError("mate: must be a mate dict with an id and a mate type")
        m = copy.deepcopy(m)
        for side in ("a", "b"):
            c = m.get(side)
            fr = c.get("frame") if isinstance(c, dict) else None
            if not isinstance(fr, dict) or not all(isinstance(fr.get(k), (list, tuple)) and len(fr[k]) == 3
                                                   for k in ("o", "z", "x")):
                raise EngineError(f"mate.{side}: must be a connector with a frame")
            self._instance(c.get("inst"))
        if m["a"]["inst"] == m["b"]["inst"]:
            raise EngineError(MS.SAME_PART)
        m.setdefault("name", A.MATE_TYPES[m["type"]][0])
        return m

    def _add_mate(self, edit):
        m = self._checked_mate(edit)
        if self.doc.mate(m["id"]) is not None or self.doc.instance(m["id"]) is not None:
            raise EngineError(f"mate.id: {m['id']!r} is in use")
        self.doc.add_mate(m)

    def _replace_mate(self, edit):
        m = self._checked_mate(edit)
        self._mate(m["id"])
        self.doc.replace_mate(m)

    # -- I2.3: relations (one block; the other piece is the `relations` keyword in outputs above)
    def _checked_relation(self, edit):
        r = _need(edit, "relation")
        if not isinstance(r, dict) or not isinstance(r.get("id"), str) or r.get("type") not in A.RELATION_TYPES:
            raise EngineError("relation: must be a relation dict with an id and a relation type")
        r = copy.deepcopy(r)
        spec = A.RELATION_TYPES[r["type"]]
        r.setdefault("name", spec["label"])
        r.setdefault("ratio", 1.0)
        r.setdefault("reverse", False)
        r.setdefault("phase", 0.0)
        r["suppressed"] = bool(r.get("suppressed", False))
        try:
            self.doc._check_relation(r)
        except (ValueError, TypeError, KeyError) as e:
            raise EngineError(f"relation: {e}") from e
        return r

    def _relation(self, rid):
        if not isinstance(rid, str) or self.doc.relation(rid) is None:
            raise EngineError(f"no relation {rid!r} in “{self.doc.name}”")
        return rid

    def _add_relation(self, edit):
        r = self._checked_relation(edit)
        if self.doc.relation(r["id"]) is not None:
            raise EngineError(f"relation.id: {r['id']!r} is in use")
        self.doc.add_relation(r)

    def _replace_relation(self, edit):
        r = self._checked_relation(edit)
        self._relation(r["id"])
        self.doc.replace_relation(r)

    def _set_relation_suppressed(self, edit):
        self.doc.set_relation_suppressed(self._relation(_need(edit, "relation")), bool(_need(edit, "value")))

    def _delete_relation(self, edit):
        self.doc.delete_relation(self._relation(_need(edit, "relation")))

    # -- mate dialog sessions (I10.5): {dialog id: MateSession}, kept here, never in the saved data
    def mate_dialog(self, verb, dialog, arg=None):
        sessions = self.__dict__.setdefault("mate_sessions", {})
        if verb == "close":
            sessions.pop(dialog, None)
            return None
        self.sync()
        if verb == "open":
            if dialog in sessions:
                raise EngineError(f"mate dialog {dialog!r} is already open")
            try:
                s = MS.MateSession.start(self.doc, arg.get("type"), arg.get("mate"),
                                         [tuple(p) for p in arg.get("picks") or ()])
            except MS.MateSessionError as e:
                raise EngineError(str(e)) from e
            sessions[dialog] = s
            return {**s.view(), **s.preview_detached()}
        s = sessions.get(dialog)
        if s is None:
            raise EngineError(f"no mate dialog {dialog!r} on this tab")
        if verb == "update":
            try:
                refused = s.apply(arg)
            except MS.MateSessionError as e:
                raise EngineError(str(e)) from e
            got = s.preview_detached()
            if refused:
                got["error"] = refused
            return {**s.view(), **got}
        if verb == "result":
            if not s.is_new and self.doc.mate(s.mate["id"]) is None:
                raise EngineError(f"the mate {s.mate.get('name')!r} was deleted")
            try:
                m = s.result()
            except MS.MateSessionError as e:
                raise EngineError(str(e)) from e
            return {"op": "add_mate" if s.is_new else "replace_mate", "mate": plain(m)}
        raise EngineError(f"unknown mate dialog request {verb!r}")

    # -- relation dialog sessions (I2.4): {dialog id: RelationSession}, kept here, never in the saved data
    def relation_dialog(self, verb, dialog, arg=None):
        sessions = self.__dict__.setdefault("relation_sessions", {})
        if verb == "close":
            sessions.pop(dialog, None)
            return None
        self.sync()
        if verb == "open":
            if dialog in sessions:
                raise EngineError(f"relation dialog {dialog!r} is already open")
            try:
                s = RS.RelationSession.start(self.doc, arg.get("type"), arg.get("relation"))
            except RS.RelationSessionError as e:
                raise EngineError(str(e)) from e
            sessions[dialog] = s
            return {**s.view(), **s.preview_detached()}
        s = sessions.get(dialog)
        if s is None:
            raise EngineError(f"no relation dialog {dialog!r} on this tab")
        if verb == "update":
            try:
                s.apply(arg)
            except RS.RelationSessionError as e:
                raise EngineError(str(e)) from e
            return {**s.view(), **s.preview_detached()}
        if verb == "result":
            if not s.is_new and self.doc.relation(s.rel["id"]) is None:
                raise EngineError(f"the relation {s.rel.get('name')!r} was deleted")
            try:
                r = s.result()
            except RS.RelationSessionError as e:
                raise EngineError(str(e)) from e
            return {"op": "add_relation" if s.is_new else "replace_relation", "relation": plain(r)}
        raise EngineError(f"unknown relation dialog request {verb!r}")


class DrawingTab(_ConsumerTab):
    kind = "drawing"
    OPS = DRAWING_OPS

    def _refresh(self):
        self.doc.refresh(notify=False)

    def _set_source(self, edit):
        source = _need(edit, "source")
        if not isinstance(source, dict):
            raise EngineError("set_source: source is a dict")
        if links.is_cross_link(source, self.engine.document_id):
            raise EngineError("set_source: a drawing shows a part of this Document, not another Document's")
        self.doc.checkpoint()
        self.doc.source = copy.deepcopy(source)
        self.sync(force=True)

    def _set_sheet(self, edit):
        sheet = self.doc.sheet
        new = {}
        if "size" in edit:
            if edit["size"] not in D.SHEETS:
                raise EngineError(f"set_sheet: no sheet size {edit['size']!r} (it is one of {', '.join(D.SHEETS)})")
            new["size"] = edit["size"]
        if "orientation" in edit:
            if edit["orientation"] not in ("landscape", "portrait"):
                raise EngineError("set_sheet: orientation is landscape or portrait")
            new["portrait"] = edit["orientation"] == "portrait"
        if "scale" in edit:
            s = edit["scale"]
            if isinstance(s, bool) or not isinstance(s, (int, float)) or not 0 < s < float("inf"):
                raise EngineError("set_sheet: scale is a number above 0")
            new["scale"] = float(s)
        if "projection" in edit:
            if edit["projection"] not in ("first", "third"):
                raise EngineError("set_sheet: projection is first or third")
            new["projection"] = edit["projection"]
        if not new:
            raise EngineError("set_sheet needs a size, orientation, scale or projection")
        self.doc.checkpoint()
        sheet.update(new)
        self.doc.changed()

    @staticmethod
    def _nums(edit, key, n, op):
        v = _need(edit, key)
        if (not isinstance(v, (list, tuple)) or len(v) != n
                or any(isinstance(x, bool) or not isinstance(x, (int, float)) or x != x or abs(x) == float("inf")
                       for x in v)):
            raise EngineError(f"{op}: {key} is {n} finite numbers")
        return [float(x) for x in v]

    @staticmethod
    def _positive(edit, key, op, default=None):
        v = edit.get(key, default)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 < v < float("inf"):
            raise EngineError(f"{op}: {key} is a number above 0")
        return float(v)

    def _parent_view(self, edit, op):
        parent = self.doc.view(_need(edit, "parent"))
        if parent is None:
            raise EngineError(f"{op}: no view {edit['parent']!r} on this drawing")
        return parent

    def _add_base_view(self, edit):
        d = self._nums(edit, "direction", 3, "add_base_view")
        up = self._nums(edit, "up", 3, "add_base_view")
        centre = self._nums(edit, "centre", 2, "add_base_view")
        scale = None if edit.get("scale") is None else self._positive(edit, "scale", "add_base_view")
        if self.doc.shape is None:
            raise EngineError("add_base_view: the drawing has no part to show")
        if not any(d) or not any(up) or abs(sum(a * b for a, b in zip(d, up))) > 0.999 * (
                sum(a * a for a in d) * sum(a * a for a in up)) ** 0.5:
            raise EngineError("add_base_view: direction and up are different, non-zero directions")
        self.doc.checkpoint()
        v = self.doc.add_view(d, up, centre, checkpoint=False)
        v["scale"] = scale
        lo, hi = self.doc.model_extent(v["d"], v["up"])
        v["o"] = (np.asarray(centre, float) - self.doc.view_scale(v) * (lo + hi) / 2).tolist()
        self.doc.changed()

    def _add_projected_view(self, edit):
        parent = self._parent_view(edit, "add_projected_view")
        pt = self._nums(edit, "point", 2, "add_projected_view")
        if self.doc.add_projected(parent, pt) is None:
            raise EngineError("add_projected_view: point is on the parent's centre; put it to one side")

    def _add_section_view(self, edit):
        parent = self._parent_view(edit, "add_section_view")
        a = self._nums(edit, "a", 2, "add_section_view")
        b = self._nums(edit, "b", 2, "add_section_view")
        place = self._nums(edit, "place", 2, "add_section_view")
        try:
            self.doc.add_section(parent, a, b, place)
        except ValueError as ex:
            raise EngineError(f"add_section_view: {ex}") from ex

    def _add_detail_view(self, edit):
        parent = self._parent_view(edit, "add_detail_view")
        c = self._nums(edit, "centre", 2, "add_detail_view")
        place = self._nums(edit, "place", 2, "add_detail_view")
        radius = self._positive(edit, "radius", "add_detail_view")
        factor = self._positive(edit, "factor", "add_detail_view", 2.0)
        try:
            self.doc.add_detail(parent, c, radius, place, factor)
        except ValueError as ex:
            raise EngineError(f"add_detail_view: {ex}") from ex

    def _move_view(self, edit):
        v = self._parent_view(dict(edit, parent=_need(edit, "view")), "move_view")
        delta = self._nums(edit, "delta", 2, "move_view")
        self.doc.checkpoint()
        self.doc.move_view(v, delta)

    def _delete_items(self, edit):
        ids = _need(edit, "ids")
        if not isinstance(ids, (list, tuple)) or not ids or not all(isinstance(i, str) for i in ids):
            raise EngineError("delete_items: ids is a list of view and annotation ids")
        for i in ids:
            if self.doc.view(i) is None and self.doc.annot(i) is None:
                raise EngineError(f"delete_items: nothing with id {i!r} on this drawing")
        self.doc.delete(ids)

    def _set_title(self, edit):
        fields = _need(edit, "fields")
        editable = [c[4] for c in self.doc.title_cells() if c[4] in self.doc.title]
        if not isinstance(fields, dict) or not fields:
            raise EngineError("set_title: fields is a dict of title block cell keys to text")
        for k, val in fields.items():
            if k not in editable:
                raise EngineError(f"set_title: no editable title cell {k!r} (they are {', '.join(editable)})")
            if not isinstance(val, str):
                raise EngineError(f"set_title: the text of {k!r} is a string")
        self.doc.checkpoint()
        for k, val in fields.items():
            self.doc.title[k] = val.strip()
        self.doc.changed()

    def _set_view(self, edit):
        v = self._parent_view(dict(edit, parent=_need(edit, "view")), "set_view")
        keys = [k for k in ("scale", "hidden", "tangent", "centre_marks") if k in edit]
        if not keys:
            raise EngineError("set_view needs a scale, hidden, tangent or centre_marks")
        scale = edit.get("scale")
        if "scale" in edit and scale is not None:
            scale = self._positive(edit, "scale", "set_view")
        for k in ("hidden", "tangent", "centre_marks"):
            if k in edit and not isinstance(edit[k], bool):
                raise EngineError(f"set_view: {k} is true or false")
        doc = self.doc
        doc.checkpoint()
        x0, y0, x1, y1 = doc.view_box(v)
        c = np.array([(x0 + x1) / 2, (y0 + y1) / 2])
        old = doc.view_scale(v)
        if "scale" in edit:
            v["scale"] = scale
        for k in ("hidden", "tangent", "centre_marks"):
            if k in edit:
                v[k] = edit[k]
        new = doc.view_scale(v)
        if new != old:      # grow or shrink about the view's centre, as the desktop's view dialog does
            v["o"] = (c + (np.asarray(v["o"], float) - c) * new / old).tolist()
            for ch in doc.views:
                if ch.get("parent") == v["id"]:
                    if not ch.get("scale") or ch.get("scale") == old:
                        ch["scale"] = v["scale"]
                    doc._line_up(ch)
            doc._line_up(v)
        doc.changed()

    # ---- I4.7 (one block): dimensions. Notes, balloons and parts lists (I4.9) go in a block of their own below.
    DIM_TYPES = {"lin": ("a", "b"), "pl": ("a", "b", "b2"), "ang": ("a", "b", "c", "d"), "dia": ("a",), "rad": ("a",)}
    DIM_ALIASES = {"linear": ("lin", None), "aligned": ("lin", "a"), "point_line": ("pl", None),
                   "angle": ("ang", None), "diameter": ("dia", None), "radius": ("rad", None)}

    def _dim_end(self, v, sd, key, ref, op):
        """A dimension end as DrawingDoc stores it, from a reference into the view's snap data (see DRAWING_OPS)."""
        doc = self.doc
        if not isinstance(ref, dict) or len(ref) != 1 or next(iter(ref)) not in ("point", "circle", "at"):
            raise EngineError(f"{op}: end {key} is {{\"point\": k}}, {{\"circle\": k}} or {{\"at\": [x, y]}}")
        if "at" in ref:
            q = np.asarray(self._nums(ref, "at", 2, f"{op}: end {key}"), float)
            tol = 1e-3 * max(doc.view_scale(v), 1e-9) + 1e-6       # the desktop's: a drawn line's end on a corner
            vx = [(k, it) for k, it in enumerate(sd["items"]) if it[0] == "vertex"]
            if vx:
                dd = np.linalg.norm(np.array([it[2] for _k, it in vx], float) - q, axis=1)
                j = int(np.argmin(dd))
                if dd[j] <= tol:
                    return self._dim_end(v, sd, key, {"point": vx[j][0]}, op)
            ends = np.concatenate([sd["LA"], sd["LB"]])
            if not len(ends) or float(np.linalg.norm(ends - q, axis=1).min()) > tol:
                raise EngineError(f"{op}: end {key} at {q.tolist()} is not a corner or a line's end in this view")
            return {"kind": "uv", "uv": [float(c) for c in doc.from_paper(v, q)]}
        name = next(iter(ref))
        k = ref[name]
        pool = sd["items"] if name == "point" else sd["circ"]
        if isinstance(k, bool) or not isinstance(k, int) or not 0 <= k < len(pool):
            raise EngineError(f"{op}: end {key}: {name} {k!r} is not in the view's snap data "
                              f"(it has {len(pool)} {name}s)")
        if name == "point":
            kind, P3, _xy, extra = pool[k]
            end = {"kind": kind, "p": [float(c) for c in P3], "i": int(extra["i"]), "n": int(extra["n"])}
            if kind == "centre" and extra.get("r"):
                end["r"] = float(extra["r"])
            return end
        P3, r, _xy, ci = pool[k]
        return {"kind": "centre", "p": [float(c) for c in P3], "r": float(r), "i": int(ci),
                "n": len(doc._snapdata()[1])}

    @staticmethod
    def _dim_orient(A, B, P):
        """lin's orient when none is given: the desktop dimension tool's rule (drawing_ui _orient)."""
        if abs(A[1] - B[1]) < 1e-6:
            return "h"
        if abs(A[0] - B[0]) < 1e-6:
            return "v"
        lo, hi = np.minimum(A, B), np.maximum(A, B)
        if lo[0] <= P[0] <= hi[0] and not (lo[1] <= P[1] <= hi[1]):
            return "h"
        if lo[1] <= P[1] <= hi[1] and not (lo[0] <= P[0] <= hi[0]):
            return "v"
        return "a"

    def _dim_options(self, src, a, op):
        """The optional text settings of a dimension (dp, text, prefix, suffix) from `src` into `a`."""
        if "dp" in src:
            dp = src["dp"]
            if dp is not None and (isinstance(dp, bool) or not isinstance(dp, int) or not 0 <= dp <= 4):
                raise EngineError(f"{op}: dp is 0 .. 4, or null for automatic")
            a["dp"] = dp
        for k in ("text", "prefix", "suffix"):
            if k in src:
                if not isinstance(src[k], str):
                    raise EngineError(f"{op}: {k} is a string")
                if src[k].strip():
                    a[k] = src[k]
                else:
                    a.pop(k, None)

    def _add_dimension(self, edit):
        op = "add_dimension"
        spec = _need(edit, "dimension")
        if not isinstance(spec, dict):
            raise EngineError(f"{op}: dimension is a dict")
        t, orient = spec.get("type"), spec.get("orient")
        if t in self.DIM_ALIASES:
            t, forced = self.DIM_ALIASES[t]
            orient = forced or orient
        if t not in self.DIM_TYPES:
            raise EngineError(f"{op}: type {spec.get('type')!r} is not one of {', '.join(self.DIM_TYPES)}, "
                              f"{', '.join(self.DIM_ALIASES)}")
        v = self._parent_view(dict(spec, parent=_need(spec, "view")), op)
        pos = self._nums(spec, "pos", 2, op)
        if orient is not None and (t != "lin" or orient not in ("h", "v", "a")):
            raise EngineError(f"{op}: orient is h, v or a, and only for a linear dimension")
        sd = self.doc.snap_data(v)
        a = {"type": t, "view": v["id"], "pos": pos}
        for k in self.DIM_TYPES[t]:
            a[k] = self._dim_end(v, sd, k, _need(spec, k), op)
        if t in ("dia", "rad") and (a["a"]["kind"] != "centre" or not a["a"].get("r")):
            raise EngineError(f"{op}: a {t} dimension's end is a circle, or a hole centre that has a radius")
        if t == "lin":
            P = lambda e: self.doc.to_paper(v, self.doc.end_uv(v, e))  # noqa: E731
            a["orient"] = orient or self._dim_orient(P(a["a"]), P(a["b"]), pos)
        self._dim_options(spec, a, op)
        g = self.doc.dim_geometry(a)
        if g is None or not np.isfinite(g[2]):
            raise EngineError(f"{op}: those ends give no {t} dimension (two parallel lines for an angle?)")
        if t in ("lin", "pl") and g[2] < 1e-9:
            raise EngineError(f"{op}: the two ends are the same point")
        self.doc.add_annot(a)                   # one undo step; names the ends after their elements

    def _set_dimension(self, edit):
        op = "set_dimension"
        a = self.doc.annot(_need(edit, "id"))
        if a is None or a.get("type") not in self.DIM_TYPES:
            raise EngineError(f"{op}: no dimension {edit['id']!r} on this drawing")
        if not any(k in edit for k in ("pos", "dp", "text")):
            raise EngineError(f"{op} needs a pos, dp or text")
        new = dict(a)
        if "pos" in edit:
            new["pos"] = self._nums(edit, "pos", 2, op)
        self._dim_options({k: edit[k] for k in ("dp", "text") if k in edit}, new, op)
        self.doc.checkpoint()
        a.clear()
        a.update(new)
        self.doc.changed()
    # ---- end of the I4.7 block

    # ---- I4.9 (one block): notes, balloons and the parts list
    def _add_note(self, edit):
        op = "add_note"
        text = _need(edit, "text")
        if not isinstance(text, str) or not text.strip():
            raise EngineError(f"{op}: text is a non-empty string")
        pos = self._nums(edit, "pos", 2, op)
        height = self._positive(edit, "height", op, D.TEXT_H)
        self.doc.add_annot({"type": "note", "text": text.strip(), "pos": pos, "height": height})

    def _need_bom(self, op):
        if not self.doc.bom:
            raise EngineError(f"{op}: this drawing's model has no parts list (draw an Assembly, or all the parts "
                              f"of a Part Studio)")

    def _add_balloon(self, edit):
        op = "add_balloon"
        v = self._parent_view(dict(edit, parent=_need(edit, "view")), op)
        pos = self._nums(edit, "pos", 2, op)
        self._need_bom(op)
        if "at" in edit:
            hit = self.doc.part_at(v, self._nums(edit, "at", 2, op))
            if hit is None:
                raise EngineError(f"{op}: no part of the parts list is at {edit['at']!r} in view {v['id']}")
            item, anchor = self.doc.bom[hit[0]]["item"], [float(c) for c in hit[1]]
        else:
            item = _need(edit, "item")
            if isinstance(item, bool) or not isinstance(item, int) or not any(r["item"] == item for r in self.doc.bom):
                raise EngineError(f"{op}: item {item!r} is not an item of the parts list "
                                  f"(1 .. {len(self.doc.bom)})")
            anchor = self._nums(edit, "anchor", 3, op)
        self.doc.add_balloon(v, item, anchor, pos)

    def _auto_balloons(self, edit):
        op = "auto_balloons"
        v = self._parent_view(dict(edit, parent=_need(edit, "view")), op)
        self._need_bom(op)
        if not self.doc.auto_balloons(v):
            raise EngineError(f"{op}: every part seen in view {v['id']} has a balloon there already")

    def _add_bom(self, edit):
        op = "add_bom"
        pos = self._nums(edit, "pos", 2, op) if edit.get("pos") is not None else None
        self._need_bom(op)
        if any(a["type"] == "bom" for a in self.doc.annots):
            raise EngineError(f"{op}: this drawing has its parts list already")
        self.doc.add_bom_table(pos)
    # ---- end of the I4.9 block

    def _auto_layout(self, edit):
        self.doc.auto_layout()

    # -- the restore edits a per-person undo applies (freeshape/hosted/drawing_inverse.py)
    def _restore_edit(self, edit):
        from ..hosted import drawing_inverse      # here: folder mode loads nothing of the hosted package
        source = edit.get("key") == ["source"] and edit.get("item") is None
        if source and links.is_cross_link(edit.get("value") or {}, self.engine.document_id):
            raise EngineError("set_value: a drawing shows a part of this Document, not another Document's")
        try:
            drawing_inverse.apply(self.doc, edit)
        except ValueError as ex:
            raise EngineError(f"{edit['op']}: {ex}") from ex
        if source:
            self.sync(force=True)

    _move_item = _set_value = _add_item = _remove_items = _restore_edit

    def export(self, fmt, parts, options):
        """The sheet as it is now as SVG, DXF or PDF bytes (I4.10, I4.11, freeshape/drawing_export.py)."""
        from .. import drawing_export
        if fmt not in ("svg", "dxf", "pdf"):
            raise EngineError("a drawing tab exports to svg, dxf or pdf")
        self.sync()
        return drawing_export.export_bytes(self.doc, fmt)

    def state(self):
        """`_Tab.state`: the Drawing's source fetched again, as `outputs` does first; no view is projected."""
        self.sync()
        return self._state_of({"": str(self.doc.error)} if self.doc.error else {})

    def outputs(self):
        self.sync()
        doc = self.doc
        model = None if doc.shape is None else self.engine.encoder.brep(doc.shape)[1]
        curves = {str(v["id"]): plain(doc.curves(v)) for v in doc.views}
        return DrawingOutputs(tab=self.tab, kind=self.kind, name=str(doc.name), revision=self.revision,
                              errors={"": str(doc.error)} if doc.error else {}, consumes=self.consumes,
                              source=plain(copy.deepcopy(doc.source)), sheet=plain(dict(doc.sheet)),
                              title=plain(dict(doc.title)), views=plain(copy.deepcopy(doc.views)),
                              annots=plain(copy.deepcopy(doc.annots)), curves=curves, model=model,
                              items=[{"owner": owner, "items": [_item_out(it) for it in lst]}
                                     for owner, lst in doc.items_by_owner().items()],
                              paper=[float(x) for x in doc.sheet_size()],
                              snap={str(v["id"]): _snap_out(doc.snap_data(v)) for v in doc.views})


def _item_out(x):
    """A drawing item (DrawingOutputs.items) as plain data, its tuples as lists: a list is a plain JSON array on the
    wire, where a tuple is a tagged object several times its size."""
    if isinstance(x, (tuple, list, np.ndarray)):
        return [_item_out(v) for v in x]
    return plain(x)


def _snap_out(sd):
    """DrawingDoc.snap_data(view) as DrawingOutputs.snap carries it (I4.7): plain lists of floats in paper mm."""
    return {"points": sd["xy"].tolist(), "centre": [bool(c) for c in sd["centre"]],
            "lines": np.concatenate([sd["LA"], sd["LB"]], axis=1).tolist(),
            "circles": np.concatenate([sd["cC"], sd["cR"].reshape(-1, 1)], axis=1).tolist()}


_TAB_CLASS = {"studio": StudioTab, "assembly": AssemblyTab, "drawing": DrawingTab, "variables": VariablesTab}


# =========================================================================== the engine

class InProcessEngine(Engine):
    LINKS = True         # record the Link graph and rebuild dependents (off in a worker: the parent owns the graph)

    def __init__(self, meshes=True, placed=False):
        self.generation = 0
        self.encoder = Encoder(meshes=meshes, placed=placed)
        self.inputs = CrossTabInputs(self)
        self.links = self.inputs.resolver
        self.document_id = None        # the Document these tabs belong to (`use_document`)
        self.cross = None              # resolves a source naming another Document, pinned to a Version
        self.by_tab_id = False         # a tab was opened by data with no path: tab-id sources match by id only
        self._tabs: dict[str, _Tab] = {}
        self._counter = 0

    def studio_part_count(self):
        """Parts in every Part Studio tab this engine holds: what the shared Encoder must keep (Encoder.fit)."""
        return sum(len(getattr(t.doc.state, "parts", None) or ()) for t in self._tabs.values()
                   if isinstance(t, StudioTab))

    def use_document(self, document_id, registry=None):
        """Say which Document the tabs belong to: a source naming another Document is then never matched to a
        tab, and is read at its pinned Version through `registry`, a sources.SourceResolver (the rule of
        ProcessEngine.use_document)."""
        registry = as_resolver(registry)
        self.document_id = document_id
        self.links.own_id = document_id
        self.cross = links.LinkResolver(registry=registry) if registry is not None else None
        if self.cross is not None:
            self.cross.own_id = document_id

    # ------------------------------------------------------------------ tab registry
    def _new_id(self):
        self._counter += 1
        while f"T{self._counter}" in self._tabs:
            self._counter += 1
        return f"T{self._counter}"

    def _get(self, tab) -> _Tab:
        t = self._tabs.get(tab)
        if t is None:
            raise EngineError(f"no tab {tab!r}")
        return t

    def _register(self, kind, doc, tab, consumes=()):
        if tab is not None and tab in self._tabs:
            raise EngineError(f"tab id {tab!r} is already open")
        tab = tab or self._new_id()
        self._tabs[tab] = _TAB_CLASS[kind](self, tab, doc, consumes)
        return tab

    def _by_path(self, path):
        ap = os.path.abspath(path)
        return next((t for t in self._tabs.values() if t.path and os.path.abspath(t.path) == ap), None)

    def open_tab(self, path, tab=None):
        open_already = self._by_path(path)
        if open_already is not None:
            return open_already.tab
        kind = file_kind(path)
        path = os.path.abspath(path)
        with open(path, "rb") as fh:
            data = fh.read()
        return self.open_tab_data(kind, data, tab, path=path)

    def open_tab_data(self, kind, data, tab=None, name=None, blobs=None, path=None):
        read_data(kind, data, path)
        if tab is not None and tab in self._tabs:
            raise EngineError(f"tab id {tab!r} is already open")
        if path is None:
            self.by_tab_id = True
        with self.inputs.recording() as used:
            if kind == "studio":
                doc = PartStudioDoc.from_data(data, path=path, blobs=blobs)
                doc.var_inputs = self.inputs.variables
                doc.link_inputs = self.inputs.studio
                if any(links.feature_source(f) is not None for f in doc.features):
                    doc.rebuild()            # the load ran without the resolver
            elif kind == "variables":
                doc = VariableStudioDoc.from_data(data, path=path, blobs=blobs)
            elif kind == "assembly":
                doc = A.AssemblyDoc.from_data(data, path=path, resolver=self.inputs.part, blobs=blobs)
                doc.connector_resolver = self.inputs.connectors
                doc.named_resolver = self.inputs.part_named     # mate ends store Element names, as on the desktop
            else:
                doc = D.DrawingDoc.from_data(data, path=path, resolver=self.inputs.drawing_shape, blobs=blobs)
                doc.named_resolver = self.inputs.drawing_named    # dimension ends store Element names (I4.7)
                doc.bom_resolver = self.inputs.drawing_bom        # the parts list and its balloons (I4.9)
        if name:
            doc.name = str(name)
        tab = self._register(kind, doc, tab, used)
        self._tabs[tab].blobs = blobs
        self.inputs.commit(tab, used)
        return tab

    def tab_data(self, tab, blobs=None):
        t = self._get(tab)
        data, named = t.data()
        sink = blobs if blobs is not None else t.blobs
        if sink is None and named and t.path:
            sink = blobstore.store_for(t.path)
        put_blobs(sink, named, tab)
        return data

    def new_tab(self, kind, name=None, tab=None, sources=(), blobs=None):
        if kind not in KINDS:
            raise EngineError(f"unknown tab kind {kind!r}")
        if kind == "studio":
            doc = PartStudioDoc()
            doc.var_inputs = self.inputs.variables
            doc.link_inputs = self.inputs.studio
            doc.blob_view = blobs
        elif kind == "variables":
            doc = VariableStudioDoc()
        elif kind == "assembly":
            doc = A.AssemblyDoc()
            doc.resolver = self.inputs.part
            doc.connector_resolver = self.inputs.connectors
            doc.named_resolver = self.inputs.part_named
            doc.blob_view = blobs          # as from_data: a STEP file an edit names by key is read from here
        else:
            doc = D.DrawingDoc()
            doc.resolver = self.inputs.drawing_shape
            doc.named_resolver = self.inputs.drawing_named
            doc.bom_resolver = self.inputs.drawing_bom
        if name:
            doc.name = str(name)
        tab = self._register(kind, doc, tab)
        self._tabs[tab].blobs = blobs
        return tab

    def close_tab(self, tab):
        self._get(tab)
        del self._tabs[tab]
        self.links.forget_tab(tab)
        self.generation += 1          # whatever consumed it re-reads its inputs

    def tabs(self):
        return [(t.tab, t.kind, str(t.doc.name), t.path) for t in self._tabs.values()]

    def provide(self, kind, uid=None, path=None, tab=None):
        """(tab id, live document) for a link -- by tab id, then uid, then file path -- opening the file as a
        tab of its own if no tab has it yet. None if nothing matches. The parent half of CrossTabInputs."""
        t = self._tabs.get(tab) if tab else None
        if t is not None and t.kind != kind:
            t = None
        if t is None and uid:
            t = next((x for x in self._tabs.values() if x.kind == kind and getattr(x.doc, "uid", None) == uid), None)
        if t is None and path and not (tab and self.by_tab_id):     # a tab id names it: never a path
            t = self._by_path(path)
            if t is None and os.path.exists(path):
                try:
                    if file_kind(path) == kind:
                        t = self._tabs[self.open_tab(path)]
                except Exception:
                    t = None
        if t is None or t.kind != kind:
            return None
        t.sync()
        return t.tab, t.doc

    # ------------------------------------------------------------------ the contract
    def submit_edit(self, tab, edit):
        t = self._get(tab)
        t.apply(edit)
        t.revision += 1
        self.generation += 1
        t.seen = self.generation
        if self.LINKS:
            self.rebuild_dependents(tab)
        return t.revision

    # ------------------------------------------------------------------ the Link graph
    def make_edge(self, tab, keys):
        """The edge for a consumer that read `keys` of tab `tab` just now (None if the tab is gone)."""
        u = self._tabs.get(tab)
        if u is None:
            return None
        return links.Edge(u.kind, keys, package_digest(u.kind, live_package(u.kind, u.doc, self.encoder, keys), keys))

    def _digest_now(self, tab, edge):
        u = self._tabs.get(tab)
        if u is None:
            return edge.digest                    # closed: its consumers keep the version they have
        u.sync()
        return package_digest(u.kind, live_package(u.kind, u.doc, self.encoder, edge.keys), edge.keys)

    def _label(self, tab):
        t = self._tabs.get(tab)
        return f"{tab} “{t.doc.name}”" if t is not None else str(tab)

    def rebuild_dependents(self, tab):
        self._get(tab)
        return propagate(self.links.graph, tab, self._digest_now, lambda x: self._tabs[x].rebuild(), self._label)

    def outputs(self, tab):
        return self._get(tab).outputs()

    def state(self, tab):
        """What a tab list shows of `tab` (I3.1, `_Tab.state`): rebuilt, nothing encoded, no mesh built."""
        return self._get(tab).state()

    def refs(self, tab, picks, base=None):
        return self._get(tab).refs(picks, base)

    def measure(self, tab, picks):
        return self._get(tab).measure(picks)

    def base_outputs(self, tab, feature, at=None):
        return self._get(tab).base_outputs(feature, at)

    def outputs_at(self, tab, index):
        return self._get(tab).outputs_at(index)

    def display(self, tab, known):
        return self._get(tab).display(known)

    def hold_blob(self, tab, data):
        return self._get(tab).hold_blob(data)

    def get_blob(self, tab, key):
        return self._get(tab).get_blob(key)

    def sketch_frame(self, tab, plane, at=None):
        return self._get(tab).sketch_frame(plane, at)

    def project_edge(self, tab, plane, pick, at=None):
        return self._get(tab).project_edge(plane, pick, at)

    def feature(self, tab, feature):
        return self._get(tab).feature_info(feature)

    def export(self, tab, fmt, parts, options):
        return self._get(tab).export(fmt, parts, options)

    def mate_dialog_open(self, tab, dialog, spec):
        return self._get(tab).mate_dialog("open", dialog, spec)

    def mate_dialog_update(self, tab, dialog, changes):
        return self._get(tab).mate_dialog("update", dialog, changes)

    def mate_dialog_result(self, tab, dialog):
        return self._get(tab).mate_dialog("result", dialog)

    def mate_dialog_close(self, tab, dialog):
        return self._get(tab).mate_dialog("close", dialog)

    def relation_dialog_open(self, tab, dialog, spec):
        return self._get(tab).relation_dialog("open", dialog, spec)

    def relation_dialog_update(self, tab, dialog, changes):
        return self._get(tab).relation_dialog("update", dialog, changes)

    def relation_dialog_result(self, tab, dialog):
        return self._get(tab).relation_dialog("result", dialog)

    def relation_dialog_close(self, tab, dialog):
        return self._get(tab).relation_dialog("close", dialog)

    def plan_standard(self, tab, type, picks, params=None):
        return self._get(tab).plan_standard(type, picks, params)

    def start_feature(self, tab, type, picks, at=None):
        return self._get(tab).start_feature(type, picks, at)

    def startable(self, tab, picks):
        return self._get(tab).startable(picks)

    def submit_preview(self, tab, feature, type, params, at=None):
        """Built here and now (the in-process executor has no queue to supersede in)."""
        t = self._get(tab)
        got = t.preview(feature, type, params, at)
        t.preview_count = n = getattr(t, "preview_count", 0) + 1
        fut = Future()
        fut.set_result({"preview": n, **got})
        return n, fut
