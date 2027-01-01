"""PartStudioDoc: the ordered feature list, rollback bar, undo/redo, save/load, and a cached rebuild."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import random
import re
import traceback

import numpy as np

from . import blobstore
from . import kernel as K
from . import migrate_upstream
from . import migrations as M
from .features import (RUNNERS, FEATURE_LABELS, ModelState, PartMap, default_params, Part, prepare,
                       carry_face_colors, context_blobs, context_listing, check_reference_parts, REFERENCE_ONLY,
                       saved_copy_key, saved_copy_record, saved_copy_notice)
from .expr import parse_number
from . import pyfeature   # registers the bundled Python-feature plugins in any process that rebuilds

# Upstream FreeShape's number for its Part Studio format (part ids "F4:p1"), which its scripts (script.py) still
# write. This fork saves M.latest_version("document"); a file in upstream's shape is recognised by that shape, not
# by this number, and converted on load (migrate_upstream.adopt_document).
FILE_VERSION = 2

# a part id as files before version 2 made it: feature id, ":", a number (and ".n" for the pieces of a split body)
_LEGACY_PART_ID = re.compile(r"^([A-Za-z_]+\d+:\d+)((?:\.\d+)*)$")


# Set by the window while it waits on a rebuild: callable(i, n, text). Lets the progress bar move feature by
# feature (only features that actually run are reported; cached ones are instant).
PROGRESS = None

_BIG_DIGESTS: dict = {}     # id of a big string (an imported STEP) -> (the string, its sha1)


def _digest(text: str) -> str:
    hit = _BIG_DIGESTS.get(id(text))
    if hit is None or hit[0] is not text:
        if len(_BIG_DIGESTS) > 64:
            _BIG_DIGESTS.clear()
        hit = (text, "sha1:" + hashlib.sha1(text.encode()).hexdigest())
        _BIG_DIGESTS[id(text)] = hit
    return hit[1]


def _feature_key(f) -> bytes:
    """A feature as bytes for the rebuild cache key. Big embedded files (an imported STEP can be tens of MB)
    are stood in for by their checksum, worked out once, so every rebuild doesn't re-serialise them. A feature's
    folder is where it sits in the list, not what it builds: kept out of the key."""
    p = f.get("params")
    if isinstance(p, dict) and any(isinstance(v, str) and len(v) > 100_000 for v in p.values()):
        f = dict(f, params={k: (_digest(v) if isinstance(v, str) and len(v) > 100_000 else v) for k, v in p.items()})
    return json.dumps({k: v for k, v in f.items() if k != "folder"}, sort_keys=True).encode()


# ------------------------------------------------------------------ id policy (hosted mode, ADR 0018)
_SUFFIX_CHARS = "abcdefghijklmnopqrstuvwxyz234567"     # lowercase base32
_id_policy = None


class HostedIds:
    """The hosted id policy: a new id gets a `-<4 base32 characters>` suffix, so two Workspaces do not mint the
    same ids. With a `seed` the suffixes are a repeatable stream (an engine worker replaying its edit log mints
    the same ids again); without one they come from the system's random source."""

    def __init__(self, seed=None):
        self._rng = random.SystemRandom() if seed is None else random.Random(seed)

    def __call__(self, base):
        return base + "-" + "".join(self._rng.choice(_SUFFIX_CHARS) for _ in range(4))


def set_id_policy(policy, seed=None):
    """How new feature and tab ids are made, for this process. None (the default): F<n> / T<n>. "hosted":
    F<n>-<suffix> (HostedIds, seeded with `seed`). Or any callable that takes the base id and returns the id."""
    global _id_policy
    if isinstance(policy, str) and policy != "hosted":
        raise ValueError(f"unknown id policy {policy!r}")
    _id_policy = HostedIds(seed) if policy == "hosted" else policy


def policy_id(base):
    """`base` (F<n>, T<n>) as the current id policy makes it."""
    return base if _id_policy is None else _id_policy(base)


def id_number(i):
    """The counter number in an id: F12 -> 12, F12-ab3c -> 12 (the policy suffix is not part of it)."""
    return int("".join(c for c in (i or "").split("-")[0] if c.isdigit()) or 0)


def _rewrite_part_ids(x, alias):
    """Replace every occurrence of an old-syntax part id (as a dict key or a string value) with its new one,
    recursively. `alias` only ever holds actual <fid>:<counter> ids, so this can't misfire on unrelated
    strings (feature/sketch ids never contain ':')."""
    if isinstance(x, str):
        return alias.get(x, x)
    if isinstance(x, dict):
        return {(alias.get(k, k) if isinstance(k, str) else k): _rewrite_part_ids(v, alias) for k, v in x.items()}
    if isinstance(x, list):
        return [_rewrite_part_ids(v, alias) for v in x]
    return x


def _migrate_part_ids(data):
    """FILE_VERSION 1 -> 2 (I1.4): part ids become <feature id>/<output index> instead of a replay-wide
    <feature id>:<counter>, so inserting an upstream feature no longer renumbers later parts that come
    after it. Replays the feature list once (the same way PartStudioDoc.compute does), rewriting every
    old-style id a feature's own params name as soon as its new id is known -- so later features still
    find their inputs -- and records the whole old -> new table as "part_aliases", so a .fasm/.fdwg that
    still names an old id can be translated by LinkResolver (see links.py) until it's next saved."""
    alias = dict(data.get("part_aliases") or {})
    state = ModelState()
    features = []
    for f in data.get("features", []):
        f = _rewrite_part_ids(f, alias)
        if not f.get("suppressed"):
            state = state.copy()
            try:
                RUNNERS[f["type"]](state, prepare(f, state))
            except Exception:
                pass
            else:
                for new_id, old_id in state.old_ids.items():
                    alias[old_id] = new_id
        features.append(f)
    data["features"] = features
    data["overrides"] = _rewrite_part_ids(data.get("overrides", {}), alias)
    data["hidden"] = _rewrite_part_ids(data.get("hidden", []), alias)
    data["part_aliases"] = alias
    return data


M.register("document", _migrate_part_ids)


# feature types that keep a file of their own as a held blob: an "import" its STEP file (I4.9), a "canvas" its
# image (I12.1). Each is added with the file inline (base64 `params.data`) and saved naming it by `params.blob`.
BLOB_FILE_TYPES = ("import", "canvas")


def _import_params_with_blob(params, key):
    """An "import" feature's params with its inline base64 `data` replaced, in place, by `blob`: its key."""
    return {("blob" if k == "data" else k): (key if k == "data" else v) for k, v in params.items()}


def _move_import_data_to_blobs(data):
    """FILE_VERSION 2 -> 3 (I4.9, ADR 0009): an "import" feature's STEP file moves to the store's blobs. Its
    base64 `params.data` becomes `params.blob`, the sha256 key of the decoded bytes. The bytes wait in
    `data[blobstore.HELD]` for `from_data`, which keeps them until the next save writes them out (see
    assembly._move_geometry_to_blobs). A value that is not base64 is left as it is; the import reports it."""
    for f in data.get("features", []):
        p = f.get("params") if isinstance(f, dict) and f.get("type") == "import" else None
        if isinstance(p, dict) and "blob" not in p:
            key = blobstore.hold_base64(data, p.get("data"))
            if key is not None:
                f["params"] = _import_params_with_blob(p, key)
    return data


M.register("document", _move_import_data_to_blobs)


def _adopt_upstream_2_0(data):
    """FILE_VERSION 3 -> 4 (the upstream 2.0 merge). From this version a Part Studio file may hold upstream's
    feature-list folders ("folders", and "folder" on a feature), configurations ("configs"), saved copies of
    plugin features ("plugin_copies") and the upstream feature types, which a build before the merge would
    drop or fail on: the version says so. One conversion: an extrude saved with this fork's up-to end
    (end "upto", target in "upto") takes upstream's shape (features.legacy_up_to). Upstream's in-file
    "versions" / "version_blobs" and "derived_copies" are not read: Versions are git tags of the Document
    (ADR 0001) and a Derived feature reads its source through links.py."""
    from .features import legacy_up_to
    for f in data.get("features", []):
        p = f.get("params") if isinstance(f, dict) and f.get("type") == "extrude" else None
        if isinstance(p, dict) and p.get("end") == "upto":
            f["params"] = legacy_up_to(p)
    return data


M.register("document", _adopt_upstream_2_0)


def _onshape_parity_2(data):
    """FILE_VERSION 4 -> 5 (the Onshape parity 2 run). A pass-through step: nothing in a version 4 file changes.
    The step takes one version for every key this plan saves, so a build before the plan refuses a file that
    holds one, rather than reading the key without error and building wrong. Version 5 may hold this plan's
    keys for: loft end conditions and guides, variable fillet radii, an extrude draft, and Context bodies under
    new ids. The format reference lists each key and the card that adds it."""
    return data


M.register("document", _onshape_parity_2)


CONTEXT_CURRENT, CONTEXT_OUT_OF_DATE, CONTEXT_ASSEMBLY_MISSING = "current", "out of date", "assembly missing"


def context_status(doc, fid, asm):
    """Whether the "context" feature `fid` of studio `doc` still matches the Assembly `asm` (the live
    AssemblyDoc, or None): "current", "out of date" or "assembly missing" (ADR 0004). Out of date means a
    captured neighbour's hash differs, its position relative to the edited instance moves by more than 1e-6,
    or a neighbour was added or removed. The edited instance's own shape is not compared. A query only:
    nothing is rebuilt, changed or acted on. A capture that cannot be read counts as out of date."""
    import numpy as np
    from .assembly import capture_context
    f = doc.feature(fid)
    if f is None or f.get("type") != "context":
        raise K.KernelError(f"No Context feature {fid}")
    p = f.get("params") or {}
    if asm is None or asm.instance(p.get("instance")) is None:
        return CONTEXT_ASSEMBLY_MISSING
    try:
        stored = {n["id"]: n for n in context_listing(doc._blob_get, p.get("capture"))["neighbours"]}
    except (blobstore.BlobError, ValueError):
        return CONTEXT_OUT_OF_DATE
    now = {n["id"]: n for n in capture_context(asm, p["instance"])["neighbours"]}
    if set(now) != set(stored):
        return CONTEXT_OUT_OF_DATE
    for k, n in now.items():
        if n["hash"] != stored[k]["hash"] or not np.allclose(n["T"], stored[k]["T"], rtol=0, atol=1e-6):
            return CONTEXT_OUT_OF_DATE
    return CONTEXT_CURRENT


CONTEXT_UNREADABLE = ("This Context's stored capture can't be read, so its bodies can't be re-identified. "
                      "Delete the Context and use Edit in context again.")


def _positional_context_ids(doc, f):
    """{"<fid>/<k>": "<fid>/<instance id>"} for a Context made before I6.1 (no "ids" param): k is the neighbour's
    position in the capture as stored in this file, which is how run_context numbered it. Raises KernelError
    CONTEXT_UNREADABLE when that listing can't be read, or holds instance ids run_context would refuse."""
    fid, key = f["id"], (f.get("params") or {}).get("capture")
    try:
        if not key:
            raise ValueError("no capture")
        iids = [n["id"] for n in context_listing(doc._blob_get, key)["neighbours"]]
    except (blobstore.BlobError, ValueError, TypeError) as e:
        raise K.KernelError(CONTEXT_UNREADABLE) from e
    if len(set(iids)) != len(iids) or not all(i and all(c.isalnum() or c == "_" for c in i) for i in iids):
        raise K.KernelError(CONTEXT_UNREADABLE)
    return {f"{fid}/{k}": f"{fid}/{iid}" for k, iid in enumerate(iids, 1)}


def update_context(doc, fid, asm):
    """Recapture the "context" feature `fid` from the Assembly `asm`: new blobs, a new capture key, one undoable
    param edit that rebuilds the studio. Raises KernelError when the Assembly or the instance is missing.

    A Context made before I6.1 (no "ids" param) is converted in the same undoable edit (I6.2): its bodies
    `<fid>/<k>` become `<fid>/<instance id>` by the capture stored in this file, every reference to one in this
    studio is renamed (feature params through features.rename_part_refs, part overrides, hidden parts) and the
    Context gets ids "instance". When that capture can't be read the update is refused with CONTEXT_UNREADABLE
    and nothing changes. Returns the map of renamed ids ({} when nothing was converted), so the window can rename
    its session state too."""
    from .assembly import capture_context
    f = doc.feature(fid)
    if f is None or f.get("type") != "context":
        raise K.KernelError(f"No Context feature {fid}")
    p = f.get("params") or {}
    if asm is None or asm.instance(p.get("instance")) is None:
        raise K.KernelError("Can't update the Context: its Assembly or instance is missing")
    ids = _positional_context_ids(doc, f) if "ids" not in p else {}
    key = doc.store_context(capture_context(asm, p["instance"]))
    new = copy.deepcopy(f)
    new["params"]["capture"] = key
    if not ids:
        doc.replace_feature(new)
        return {}
    from .features import rename_part_refs, renamed_part_id
    new["params"]["ids"] = "instance"
    doc.checkpoint()
    doc.features = [new if g["id"] == fid else rename_part_refs(g, ids) for g in doc.features]
    doc.part_overrides = {renamed_part_id(k, ids): v for k, v in doc.part_overrides.items()}
    doc.hidden_parts = {renamed_part_id(k, ids) for k in doc.hidden_parts}
    doc.rebuild()
    return ids


def config_row(configs, name=None):
    """The row of a configuration table ({"rows", "active"}) named `name`, the active row for None; None when the
    table has no rows or no row of that name."""
    rows = (configs or {}).get("rows", [])
    if not rows:
        return None
    if name is None:
        return rows[min(max(int(configs.get("active", 0)), 0), len(rows) - 1)]
    return next((r for r in rows if r["name"] == name), None)


class ErrorText(str):
    """A feature's error message that also carries `refs`: references to the edges and vertices where it failed
    (a fillet's), for the window to highlight. Behaves as the plain string; refs do not cross the engine's wire."""
    refs = None

    def __new__(cls, text, refs=None):
        self = super().__new__(cls, text)
        self.refs = refs
        return self


class PartStudioDoc:
    kind = "studio"

    def __init__(self):
        import uuid
        self.uid = uuid.uuid4().hex                 # lets assemblies find this Part Studio again
        self.name = "Part Studio 1"
        self.features: list[dict] = []
        self.rollback: int | None = None          # number of active features; None = all
        self.part_overrides: dict = {}            # part id -> {"name":..., "color":...}
        self.part_aliases: dict = {}               # old (pre-I1.4) part id -> its new id, from a v1 load
        # Python feature id -> its stored last build {"plugin", "parts": [{"id", "brep", "names"}]} (from the
        # file; hostile data, see pyfeature.host.restore). Shown when the feature's plugin is not installed.
        self.python_builds: dict = {}
        self._blob_bytes: dict = {}                 # blob key -> bytes read while restoring a stored build
        self._build_memo: dict = {}                 # feature id -> (state, entry, blobs) of its last record
        self._import_keys: dict = {}                # id(base64 text) -> (text, key) of an inline import; memory only
        self._import_built: dict = {}               # (import feature id, its stamp) -> the state right after it ran here
        self.hidden_parts: set = set()
        self.hidden_features: set = set()         # sketches / planes hidden in the view
        # how big each plane is drawn, if you've resized it (its corner handles): "std:Top" / plane feature id ->
        # [u0, u1, v0, v1] in the plane's own axes, mm
        self.plane_sizes: dict = {}
        # feature-list folders: id -> {"name": str, "open": bool}; a feature in one has f["folder"] = that id.
        # A folder groups a run of features that sit next to each other in the list (like Onshape).
        self.folders: dict = {}
        # configurations: named rows that set variables (by name) and suppress features (by id), like Onshape's
        # configuration table: {"rows": [{"name", "vars": {name: expr}, "suppress": [fid]}], "active": index}
        self.configs: dict = {"rows": [], "active": 0}
        self._on_copy: dict = {}                  # derived feature id -> True while its last build used the saved copy
        self.named_views: dict = {}               # name -> {"target", "R", "scale", "perspective"} (View ▸ Named views)
        # the Simulation panel's setup: {"material", "mesh", "fixed": [face refs], "force": {"faces", "value",
        # "direction"}, "pressure": {"faces", "value"}} — face refs as features keep them, found again after edits
        self.simulation: dict = {}
        self.units = "mm"                         # what lengths are shown and typed in: mm cm m in ft
        self.path = None
        self.blob_view = None     # this tab's blobs in a Document store (docstore.DocumentStore.blobs), for no path
        self.dirty = False
        self._undo: list[str] = []
        self._redo: list[str] = []
        self._cache: dict[str, ModelState] = {}
        self.errors: dict[str, str] = {}
        self.error_refs: dict = {}                # feature id -> refs to where it failed (a fillet's), for the window
        self.warnings: dict[str, str] = {}     # features that worked but left something out (#111)
        self.state = ModelState()
        self._counter = 0
        self.listeners = []

    # ------------------------------------------------------------------ ids / names
    def new_id(self, prefix="F"):
        ids = {f["id"] for f in self.features}
        while True:
            self._counter += 1
            fid = policy_id(f"{prefix}{self._counter}")
            if fid not in ids:
                return fid

    def next_name(self, ftype):
        label = FEATURE_LABELS.get(ftype, ftype.title())
        n = 1
        names = {f["name"] for f in self.features}
        while f"{label} {n}" in names:
            n += 1
        return f"{label} {n}"

    def make_feature(self, ftype, state=None):
        if pyfeature.is_python_type(ftype):
            info = pyfeature.plugin_for(ftype)
            if info is None:
                raise KeyError(ftype)
            return {"id": self.new_id(), "type": ftype, "name": self.next_name(ftype), "suppressed": False,
                    "params": pyfeature.default_params(ftype), "plugin": {"id": info.id, "version": info.version}}
        return {"id": self.new_id(), "type": ftype, "name": self.next_name(ftype),
                "suppressed": False, "params": default_params(ftype, state or self.state)}

    # ------------------------------------------------------------------ undo / redo
    _BLOB_TAG = "\u0000blob:"

    def _snapshot(self) -> str:
        # Big embedded files (an imported STEP) are left out and referred to by checksum: they never change, and
        # copying tens of MB into every undo step made each edit slow and could fill memory (up to 200 steps).
        blobs = self.__dict__.setdefault("_blobs", {})
        feats = []
        for f in self.features:
            p = f.get("params")
            if isinstance(p, dict) and any(isinstance(v, str) and len(v) > 100_000 for v in p.values()):
                q = {}
                for k, v in p.items():
                    if isinstance(v, str) and len(v) > 100_000:
                        d = _digest(v)
                        blobs[d] = v
                        v = self._BLOB_TAG + d
                    q[k] = v
                f = dict(f, params=q)
            feats.append(f)
        return json.dumps({"features": feats, "rollback": self.rollback,
                           "overrides": self.part_overrides, "hidden": sorted(self.hidden_parts),
                           "hidden_features": sorted(self.hidden_features), "folders": self.folders,
                           "configs": self.configs, "plane_sizes": self.plane_sizes,
                           "simulation": self.simulation})

    def _restore(self, snap: str):
        d = json.loads(snap)
        blobs = self.__dict__.get("_blobs", {})
        for f in d["features"]:
            p = f.get("params")
            if isinstance(p, dict):
                for k, v in p.items():
                    if isinstance(v, str) and v.startswith(self._BLOB_TAG):
                        p[k] = blobs[v[len(self._BLOB_TAG):]]
        self.features = d["features"]
        self.rollback = d["rollback"]
        self.part_overrides = d["overrides"]
        self.hidden_parts = set(d["hidden"])
        self.hidden_features = set(d.get("hidden_features", []))
        self.folders = d.get("folders", {})
        self.configs = d.get("configs", {"rows": [], "active": 0})
        self.plane_sizes = dict(d.get("plane_sizes", {}))
        self.simulation = d.get("simulation", {})

    def checkpoint(self):
        """Call before any user-visible change."""
        self._undo.append(self._snapshot())
        if len(self._undo) > 200:
            self._undo.pop(0)
        self._redo.clear()
        self.dirty = True

    def can_undo(self):
        return bool(self._undo)

    def can_redo(self):
        return bool(self._redo)

    def undo(self):
        if self._undo:
            self._redo.append(self._snapshot())
            self._restore(self._undo.pop())
            self.dirty = True
            self.rebuild()

    def redo(self):
        if self._redo:
            self._undo.append(self._snapshot())
            self._restore(self._redo.pop())
            self.dirty = True
            self.rebuild()

    # ------------------------------------------------------------------ editing
    def active_count(self):
        return len(self.features) if self.rollback is None else min(self.rollback, len(self.features))

    def insert_index(self):
        return self.active_count()

    def _hold_import(self, feat):
        """An "import" feature made with its STEP file inline (base64 `params.data`, as the Import command makes
        it) is turned, in place and before it first builds, into the form the file keeps: `params.blob`, the
        bytes held until the next save (I4.9). A "canvas" is held the same way (I12.1), and a width or height it
        leaves as None is filled in from the image (features.canvas_size) when the image can be read."""
        stored = self._file_feature(feat)
        if stored is not feat:
            feat["params"] = stored["params"]
        if feat.get("type") == "canvas":
            self._size_canvas(feat)
        return feat

    def _size_canvas(self, feat):
        p = feat.get("params")
        if not isinstance(p, dict) or (p.get("width") is not None and p.get("height") is not None):
            return
        from . import image_info
        from .features import canvas_size
        key = p.get("blob")
        try:
            info = image_info.read_info(self._blob_get(key) if isinstance(key, str) and key else None)
        except (image_info.ImageError, blobstore.BlobError, ValueError, TypeError):
            return                  # unreadable: the feature builds red and says why
        try:
            p["width"], p["height"] = canvas_size(p, info)
        except (TypeError, ValueError, ZeroDivisionError):
            return

    def add_feature(self, feat, index=None):
        self._hold_import(feat)
        self.checkpoint()
        if index is None:
            index = self.insert_index()
        self.features.insert(index, feat)
        if self.rollback is not None:
            self.rollback = index + 1
            if self.rollback >= len(self.features):
                self.rollback = None
        self.rebuild()

    def insert_features(self, feats, index):
        """Put several features in at `index`, in order, as one undo step (Paste)."""
        if not feats:
            return
        for feat in feats:
            self._hold_import(feat)
        self.checkpoint()
        self.features[index:index] = list(feats)
        if self.rollback is not None and self.rollback >= index:
            self.rollback += len(feats)
        self.rebuild()

    def insert_feature(self, feat, index):
        """Put a feature in at `index` (before the one there), leaving the rollback bar where it was relative to
        the other features — for a variable made on the fly while another feature is open."""
        self._hold_import(feat)
        self.checkpoint()
        self.features.insert(index, feat)
        if self.rollback is not None and self.rollback > index:
            self.rollback += 1
        self.rebuild()

    def replace_feature(self, feat):
        from . import variables as _V
        self._hold_import(feat)
        self.checkpoint()
        old = self.feature(feat["id"])
        rn = _V.renamed(self, old, feat)
        for i, f in enumerate(self.features):
            if f["id"] == feat["id"]:
                self.features[i] = feat
                break
        if rn:
            # a Variable given a new name in its dialog: everything using it follows (as in the Variables table),
            # rather than every use breaking with "Unknown variable"; so does its "#name" label in the list
            _V.rename_refs(self, *rn)
            g = self.feature(feat["id"])
            if g.get("name") == "#" + rn[0]:
                g["name"] = "#" + rn[1]
        self.rebuild()

    @staticmethod
    def _sketches_used(feat):
        """Ids of the sketches a feature uses (its regions, profiles, path, hole positions …)."""
        out = set()

        def walk(x):
            if isinstance(x, dict):
                for k, v in x.items():
                    if k == "sketch" and isinstance(v, str):
                        out.add(v)
                    else:
                        walk(v)
            elif isinstance(x, (list, tuple)):
                for v in x:
                    walk(v)
        if feat.get("type") != "sketch":
            walk(feat.get("params", {}))
        return out

    def delete_features(self, ids):
        self.checkpoint()
        idx = [i for i, f in enumerate(self.features) if f["id"] in ids]
        freed = set()
        for f in self.features:
            if f["id"] in ids:
                freed |= self._sketches_used(f)
        self.features = [f for f in self.features if f["id"] not in ids]
        # sketches were hidden when a feature used them: show them again once nothing uses them any more
        still = set()
        for f in self.features:
            still |= self._sketches_used(f)
        self.hidden_features -= (freed - still)
        if self.rollback is not None:
            self.rollback -= sum(1 for i in idx if i < self.rollback)
            if self.rollback >= len(self.features):
                self.rollback = None
        self.rebuild()

    def set_suppressed(self, fid, value):
        self.checkpoint()
        for f in self.features:
            if f["id"] == fid:
                f["suppressed"] = value
        self.rebuild()

    def acknowledge_plugin_version(self, fid):
        """Record the installed plugin version in a Python feature (clears its version notice). Undoable.
        Returns False when there is nothing to change."""
        f = self.feature(fid)
        info = pyfeature.plugin_for(f.get("type")) if f else None
        if info is None or f.get("plugin") == {"id": info.id, "version": info.version}:
            return False
        new = copy.deepcopy(f)
        new["plugin"] = {"id": info.id, "version": info.version}
        self.replace_feature(new)
        return True

    def rename_feature(self, fid, name):
        from . import variables as _V
        f = self.feature(fid)
        if f is not None and f.get("type") in _V.VAR_TYPES:
            # a variable's name in the list is its #name: renaming it there renames the variable, and its uses
            new = str(name).strip().lstrip("#")
            rn = _V.renamed(self, f, dict(f, params=dict(f.get("params", {}), name=new)))
            if rn:
                self.checkpoint()
                _V.rename_refs(self, *rn)
                g = self.feature(fid)
                g["name"] = "#" + rn[1]
                self.rebuild()
                return
        self.checkpoint()
        for f in self.features:
            if f["id"] == fid:
                f["name"] = name
        self.notify()

    def move_feature(self, fid, new_index):
        self.checkpoint()
        i = next(i for i, f in enumerate(self.features) if f["id"] == fid)
        f = self.features.pop(i)
        self.features.insert(min(new_index, len(self.features)), f)
        self.rebuild()

    def set_rollback(self, n):
        n = None if n is None or n >= len(self.features) else max(0, n)
        if n != self.rollback:
            self.rollback = n
            self.rebuild()

    def feature(self, fid):
        return next((f for f in self.features if f["id"] == fid), None)

    def feature_index(self, fid):
        return next((i for i, f in enumerate(self.features) if f["id"] == fid), None)

    def set_part_override(self, pid, **kw):
        self.checkpoint()
        self.part_overrides.setdefault(pid, {}).update(kw)
        self._apply_overrides(self.state)
        self.notify()

    def set_part_colors(self, colors: dict):
        """Give several parts new colours in one undo step. colors: part id -> (r, g, b) in 0..1."""
        if not colors:
            return
        self.checkpoint()
        for pid, c in colors.items():
            self.part_overrides.setdefault(pid, {})["color"] = [float(x) for x in c]
        self._apply_overrides(self.state)
        self.notify()

    def toggle_part_hidden(self, pid):
        self.hidden_parts ^= {pid}
        self.notify()

    def toggle_feature_hidden(self, fid):
        self.hidden_features ^= {fid}
        self.notify()

    def set_parts_hidden(self, pids, hidden: bool):
        """Hide (or show) several parts at once — one redraw for the whole selection."""
        pids = set(pids)
        self.hidden_parts = (self.hidden_parts | pids) if hidden else (self.hidden_parts - pids)
        self.notify()

    @staticmethod
    def plane_key(key) -> str:
        """The plane_sizes key for a plane pick key: ("std", "Top") -> "std:Top", ("plane", fid) -> fid."""
        return f"std:{key[1]}" if key[0] == "std" else str(key[1])

    def plane_rect(self, key, half: float) -> tuple:
        """(u0, u1, v0, v1) a plane is drawn over: the size you gave it, else ±half."""
        r = self.plane_sizes.get(self.plane_key(key))
        return tuple(r) if r else (-half, half, -half, half)

    def set_plane_rect(self, key, rect):
        """Resize a plane (its corner handles); None goes back to the default size. Undoable."""
        k = self.plane_key(key)
        new = None if rect is None else [float(x) for x in rect]
        if self.plane_sizes.get(k) == new:
            return
        self.checkpoint()
        if new is None:
            self.plane_sizes.pop(k, None)
        else:
            self.plane_sizes[k] = new
        self.notify()

    def set_features_hidden(self, fids, hidden: bool):
        """Hide (or show) several sketches / planes at once."""
        fids = set(fids)
        self.hidden_features = (self.hidden_features | fids) if hidden else (self.hidden_features - fids)
        self.notify()

    # ------------------------------------------------------------------ rebuild
    var_inputs = None   # (source dict) -> {name: value} of the Variable Studio it names, or None; the engine sets it

    link_inputs = None  # (source dict) -> links.StudioPackage of the Part Studio it names; raises KernelError if none

    import_brep = None  # (shape) -> its compressed BREP for a stored import build; an engine worker sets its encoder's

    def _ref_inputs(self, f):
        """The variables a "variable_studio_ref" feature consumes (None if its link finds nothing)."""
        src = (f.get("params") or {}).get("source")
        vals = self.var_inputs(src) if self.var_inputs is not None and isinstance(src, dict) else None
        names = (f.get("params") or {}).get("names")
        if vals is not None and names is not None:     # a subset: unticked names never reach the cache key
            vals = {k: v for k, v in vals.items() if k in names}
        return None if vals is None else {str(k): float(v) for k, v in vals.items()}

    def variable_table(self):
        """One row per variable definition in history order (suppressed and rolled-back features skipped):
        {"name", "value", "feature" (id of the defining feature), "overridden"}. A definition is overridden
        when a later "variable" feature or Variable Studio reference defines the same name; the last one is
        the value the model uses."""
        rows, running = [], {}
        for f in self.features[:self.active_count()]:
            if f.get("suppressed"):
                continue
            p = f.get("params") or {}
            if f.get("type") == "variable":
                name = str(p.get("name", "")).strip().lstrip("#")
                val = parse_number(p.get("expr", ""), variables=running)
                defs = {name: val} if name and val is not None else {}
            elif f.get("type") == "variable_studio_ref":
                defs = self._ref_inputs(f) or {}
                if p.get("names") is not None:
                    defs = {n: defs[n] for n in p["names"] if n in defs}
            else:
                continue
            for name, val in defs.items():
                for r in rows:
                    if r["name"] == name:
                        r["overridden"] = True
                rows.append({"name": name, "value": val, "feature": f["id"], "overridden": False})
                running[name] = val
        return rows

    def _with_consumed_inputs(self, h, f):
        """Cache-key step for cross-tab inputs: mixes what a feature of links.SOURCE_FEATURES reads into the
        running hash `h`, so a changed input misses from that feature on. A "variable_studio_ref" reads the
        variables of its Variable Studio; any other such feature reads the StudioPackage of its source, and its
        digest for the part it names goes into the key. Returns the feature to run (with what it read as
        params["resolved"]; None if the link found nothing); any other feature comes back unchanged."""
        from . import links
        if f.get("type") == "context" and not f.get("suppressed"):
            key = (f.get("params") or {}).get("capture")
            h.update(b"1" if self._has_blob(key) else b"0")      # a capture blob that appears on a save rebuilds
            return dict(f, params=dict(f["params"], resolved=self._blob_get))
        if f.get("type") == "import" and not f.get("suppressed") and (f.get("params") or {}).get("blob"):
            # the STEP file's blob (I4.9), or the stored build that stands in for it (#64): either gives the same
            # parts, so which one is used stays out of the key
            entry = self._stored_import(f)
            h.update(b"1" if entry is not None or self._has_blob(f["params"]["blob"]) else b"0")
            params = dict(f["params"], resolved=self._import_get)
            if entry is not None:
                params.update(stored=entry, stored_get=self._blob_get)
            return dict(f, params=params)
        if f.get("type") in BLOB_FILE_TYPES and not f.get("suppressed") and (f.get("params") or {}).get("blob"):
            h.update(b"1" if self._has_blob(f["params"]["blob"]) else b"0")   # a canvas's image blob
            return dict(f, params=dict(f["params"], resolved=self._blob_get))
        if f.get("type") not in links.SOURCE_FEATURES or f.get("suppressed"):
            return f
        if f.get("type") == "variable_studio_ref":
            ref = self._ref_inputs(f)
            h.update(json.dumps(ref, sort_keys=True).encode())
            return dict(f, params=dict(f["params"], resolved=ref))
        src = links.feature_source(f)
        pkg = None
        if src is not None and self.link_inputs is not None:
            try:
                pkg = self.link_inputs(src)
            except K.KernelError:
                pass
        h.update(json.dumps(None if pkg is None else pkg.digest_for(src.get("part"))).encode())
        entry = self._saved_copy(f) if pkg is None and f.get("type") == "derived" else None
        if f.get("type") == "derived":
            self._on_copy[f["id"]] = entry is not None
        if entry is not None:       # the source is missing: build from the copy saved with the file (I1.3)
            h.update(json.dumps(entry, sort_keys=True).encode())
            return dict(f, params=dict(f["params"], resolved=None, saved=entry, saved_get=self._blob_get))
        return dict(f, params=dict(f["params"], resolved=pkg))

    def _saved_copy(self, f):
        """The saved copy of the derived feature `f` (its entry in python_builds) when it was made for the
        feature as it is now -- same source (configuration included), parts and placement -- else None."""
        entry = self.python_builds.get(f.get("id"))
        if isinstance(entry, dict) and entry.get("key") == saved_copy_key(f):
            return entry
        return None

    def _stored_import(self, f):
        """The stored build of the "import" feature `f` that it builds from instead of its file (#64): one whose
        stamp matches `f` as it is now and whose blobs are all here; else None."""
        from .features import stored_import_build
        return stored_import_build(f, self.python_builds.get(f.get("id")), self._has_blob)

    def _has_blob(self, key):
        if key in self._blob_bytes:
            return True
        store = self._blob_store()
        return bool(store is not None and isinstance(key, str) and store.has(key))

    def _blob_get(self, key, max_bytes=blobstore.DEFAULT_MAX_BYTES):
        """Bytes of one blob: held in memory (a capture not yet saved), else read from the blob store
        beside the tab file (hash-checked) and kept so a save elsewhere can write it. Raises BlobError."""
        data = self._blob_bytes.get(key)
        if data is None:
            store = self._blob_store()
            if store is None:
                raise blobstore.BlobError("the Part Studio has no folder")
            data = self._blob_bytes[key] = store.get(key, max_bytes=max_bytes)
        return data

    def _import_get(self, key):
        """An imported STEP file's bytes: `_blob_get` with the import size limit."""
        return self._blob_get(key, max_bytes=blobstore.IMPORT_MAX_BYTES)

    def store_context(self, capture):
        """Keep a capture (assembly.capture_context) as blobs, written by the next save; returns the blob key
        for a "context" feature's params["capture"]."""
        key, blobs = context_blobs(capture)
        self._blob_bytes.update(blobs)
        return key

    def _context_blobs(self):
        """{key: bytes} of every blob a context feature names that can be read now (a feature whose blobs are
        gone is red and contributes what is left)."""
        out = {}
        for f in self.features:
            key = (f.get("params") or {}).get("capture") if f.get("type") == "context" else None
            if not key:
                continue
            try:
                out[key] = self._blob_get(key)
                for n in context_listing(self._blob_get, key)["neighbours"]:
                    for k in (n["brep"], n["names"]):
                        out[k] = self._blob_get(k)
            except (blobstore.BlobError, ValueError):
                continue
        return out

    @staticmethod
    def _key(prefix_json: str) -> str:
        return hashlib.sha1(prefix_json.encode()).hexdigest()

    # ------------------------------------------------------------------ configurations
    def config_names(self):
        return [r["name"] for r in self.configs.get("rows", [])]

    def active_config(self):
        rows = self.configs.get("rows", [])
        if not rows:
            return None
        return rows[min(max(int(self.configs.get("active", 0)), 0), len(rows) - 1)]["name"]

    def _config_row(self, name=None):
        return config_row(self.configs, name)

    @staticmethod
    def _configured(f, row):
        """Feature f as the configuration `row` has it: its variable value and whether it's suppressed."""
        if row is None:
            return f
        if f["id"] in row.get("suppress", []) and not f.get("suppressed"):
            f = dict(f, suppressed=True)
        if f.get("type") == "variable":
            name = str(f["params"].get("name", "")).strip().lstrip("#")
            val = row.get("vars", {}).get(name)
            if val not in (None, ""):
                f = dict(f, params=dict(f["params"], expr=str(val)))
        return f

    def set_configs(self, rows, active=0):
        """Replace the configuration table (one undo step) and rebuild in the active configuration."""
        self.checkpoint()
        self.configs = {"rows": [dict(r) for r in rows], "active": int(active) if rows else 0}
        self.rebuild()

    def set_active_config(self, name_or_index):
        rows = self.configs.get("rows", [])
        i = name_or_index if isinstance(name_or_index, int) else next(
            (k for k, r in enumerate(rows) if r["name"] == name_or_index), None)
        if i is None or not (0 <= i < len(rows)) or i == self.configs.get("active", 0):
            return
        self.checkpoint()            # one undo step, so undo switches back
        self.configs["active"] = i
        self.rebuild()

    def state_for(self, config=None):
        """The model in another configuration (for assemblies, drawings and derived parts), without changing
        this tab. None or unknown: the active one."""
        if not config or self._config_row(config) is None or config == self.active_config():
            return self.state
        st = self.compute(self.features, self.active_count(), None, config=config).copy()
        self._apply_overrides(st)
        return st

    def compute(self, features, upto=None, errors=None, config=None):
        """Replay features (with caching). Returns the resulting ModelState."""
        state = ModelState()
        self._error_refs = {}
        from . import plugins as _P      # upstream's plugin features ("plugin:<id>"); loads no Qt
        _P.CURRENT_DOC[0] = self.uid
        h = hashlib.sha1()
        n = len(features) if upto is None else upto
        new_cache = {}
        row = self._config_row(config)
        for idx, f in enumerate(features[:n]):
            f = self._configured(f, row)
            h.update(_feature_key(f))
            if pyfeature.is_python_type(f.get("type")):
                h.update(self._python_key(f).encode())
            elif str(f.get("type", "")).startswith(_P.PREFIX):
                _P.ensure_loaded()                                      # an engine worker loads the folder here
                h.update(b"P" if f["type"] in _P.FEATURES else b"-")    # rebuild once the plugin is (un)installed
                f = dict(f, _raw_stamp=_P.stamp(f))
                fb = self.python_builds.get(f["id"])
                if _P.is_copy(fb):                        # its saved copy, read through the blob store
                    f = dict(f, _fallback=fb, _fallback_get=self._blob_get)
                    if f["type"] not in _P.FEATURES:      # still work out its expressions without the plugin
                        from . import features as _F
                        _F.EXTRA_NUMERIC.setdefault(f["type"], set(fb.get("numeric", [])))
            f = self._with_consumed_inputs(h, f)
            key = h.hexdigest()
            if key in self._cache:
                state, err = self._cache[key]
            else:
                prior = state
                state = state.copy()
                err = None
                if PROGRESS is not None:
                    try:
                        PROGRESS(idx, n, f"Rebuilding {self.name or 'the model'}: {f.get('name', f['type'])}")
                    except Exception:
                        pass
                if not f.get("suppressed"):
                    before = dict(state.parts)
                    try:
                        if pyfeature.is_python_type(f.get("type")):
                            # the type is only a registry key: never imported or evaluated. host.run loads
                            # the user plugins once if it is unregistered, then reports the missing plugin.
                            # It evaluates its own expressions, so prepare() is skipped. Still unregistered
                            # with a stored build: lock on that build (I4.7).
                            entry = self._stored_build(f)
                            if entry is not None:
                                self._blob_bytes.update(pyfeature.host.restore(state, f, entry, self._blob_store()))
                            else:
                                pyfeature.host.run(state, f)
                        else:
                            run = RUNNERS.get(f["type"])
                            if run is None and str(f["type"]).startswith(_P.PREFIX):
                                run = _P.run_feature
                            if run is None:
                                raise K.KernelError(f"Unknown feature type '{f['type']}' (made by a newer FreeShape?)")
                            run(state, prepare(f, state))
                        check_reference_parts(before, state)
                        for pid, part in list(state.parts.items()):
                            old = before.get(pid) or before.get(pid.split(".")[0])
                            if old is not None and old.face_colors and part.shape is not old.shape \
                                    and part.face_colors is None:
                                state.parts[pid] = Part(part.id, part.name, part.shape, part.color,
                                                        carry_face_colors(old, part.shape))
                    except K.KernelError as e:
                        err = ErrorText(str(e), getattr(e, "refs", None))
                        if err == REFERENCE_ONLY:
                            state = prior.copy()      # nothing the feature did to a Context body stays
                    except Exception as e:  # never let one feature kill the model
                        traceback.print_exc()
                        err = f"{type(e).__name__}: {e}"
                    if err is None:
                        # remembered so later features (feature patterns, mirror) can repeat what this one did
                        state.history[f["id"]] = (prior, state)
                    else:
                        # a feature that fails has no effect: drop whatever it changed before it failed (a fillet
                        # done on one part of two), so the model never shows a half-applied feature marked as failed
                        state = prior.copy()
            new_cache[key] = (state, err)
            if f.get("type") == "import" and not f.get("suppressed") and err is None:
                self._remember_import(f, state)
            if errors is not None and err:
                errors[f["id"]] = str(err)
                if getattr(err, "refs", None):
                    self._error_refs[f["id"]] = err.refs
        self._cache.update(new_cache)
        # the limit grows with the model: with a flat one, any partial replay of a model of more features than that
        # (state_before(), say) would throw the whole cache away
        if len(self._cache) > max(400, 3 * len(features)):
            self._cache = new_cache
        return state

    def _remember_import(self, f, state):
        """Keep `state`, the model right after the "import" feature `f` built in this process, as what a save stores
        as that import's build (#64); only the latest file of each import is kept."""
        from .features import import_stamp
        key = (f["id"], import_stamp(f.get("params") or {}))
        if self._import_built.get(key) is not state:
            self._import_built = {k: v for k, v in self._import_built.items() if k[0] != f["id"]}
            self._import_built[key] = state

    def _stored_build(self, f):
        """The stored build to lock `f` on: only when its plugin is (still) not installed."""
        if pyfeature.get(f.get("type")) is not None:
            return None
        return self.python_builds.get(f.get("id"))

    def _blob_store(self):
        return blobstore.store_for(self.path) if self.path else self.blob_view

    def _python_key(self, f):
        """What a Python feature's result depends on besides its JSON: the plugin that builds it (so
        registering or removing a plugin rebuilds), or, while it is missing, the stored build it is locked on."""
        if pyfeature.get(f.get("type")) is None:
            pyfeature.load_user_plugins()
        info = pyfeature.plugin_for(f.get("type"))
        if info is not None:
            return json.dumps(["plugin", info.id, info.version, info.path])
        entry = self.python_builds.get(f.get("id"))
        return json.dumps(["missing", entry, self.path], sort_keys=True, default=str)

    def locked_builds(self) -> dict:
        """{feature id: stored-build entry} of the Python features shown on their stored last build: the
        plugin is not installed, there is a stored build, and the last rebuild reported no error for it."""
        out = {}
        for f in self.features:
            if pyfeature.is_python_type(f.get("type")) and not f.get("suppressed") \
                    and f["id"] not in self.errors:
                entry = self._stored_build(f)
                if entry is not None:
                    out[f["id"]] = entry
        return out

    def notices(self) -> dict:
        """{feature id: text}: pyfeature.notices for this Part Studio, locked features included."""
        out = pyfeature.notices(self.features, self.locked_builds())
        for f in self.features:
            if f.get("type") == "derived" and not f.get("suppressed") and f["id"] not in self.errors \
                    and self._derived_on_copy(f):
                out[f["id"]] = saved_copy_notice(f)
        return out

    def _derived_on_copy(self, f):
        """True while the derived feature `f` builds from its saved copy (its source is missing). A build here
        records it (`_with_consumed_inputs`); a Part Studio the engine builds (opened with `build=False`, #64)
        has had none, so it is worked out the same way once."""
        if f["id"] not in self._on_copy:
            from . import links
            src, pkg = links.feature_source(f), None
            if src is not None and self.link_inputs is not None:
                try:
                    pkg = self.link_inputs(src)
                except K.KernelError:
                    pass
            self._on_copy[f["id"]] = pkg is None and self._saved_copy(f) is not None
        return self._on_copy[f["id"]]

    # ------------------------------------------------------------------ folders
    def folder_members(self, folder_id):
        return [f["id"] for f in self.features if f.get("folder") == folder_id]

    def is_run(self, fids):
        """True if the features sit next to each other in the list (a folder holds one unbroken run)."""
        idx = sorted(i for i, f in enumerate(self.features) if f["id"] in set(fids))
        return bool(idx) and idx[-1] - idx[0] + 1 == len(idx)

    def make_folder(self, fids, name=None):
        """Put a run of features into a new folder (taking them out of any folder they were in).
        Returns the folder id, or raises ValueError if the features aren't next to each other."""
        fids = [f["id"] for f in self.features if f["id"] in set(fids)]
        if not fids:
            raise ValueError("Select the features to put in the folder")
        if not self.is_run(fids):
            raise ValueError("A folder holds features that are next to each other in the list. "
                             "Drag them together first, or select a run of features.")
        self.checkpoint()
        n = 1
        while f"D{n}" in self.folders:
            n += 1
        fo = f"D{n}"
        names = {v["name"] for v in self.folders.values()}
        k = 1
        while name is None or name in names:
            name, k = f"Folder {k}", k + 1
        self.folders[fo] = {"name": name, "open": True}
        for f in self.features:
            if f["id"] in fids:
                f["folder"] = fo
        self._prune_folders()
        self.notify()
        return fo

    def rename_folder(self, fo, name):
        if fo in self.folders and name:
            self.checkpoint()
            self.folders[fo]["name"] = name
            self.notify()

    def set_folder_open(self, fo, open_):
        """Expand / collapse a folder in the list (a view setting: no undo step)."""
        if fo in self.folders and self.folders[fo].get("open", True) != open_:
            self.folders[fo]["open"] = bool(open_)
            self.dirty = True
            self.notify()

    def ungroup_folder(self, fo):
        """Remove a folder, keeping its features where they are."""
        if fo not in self.folders:
            return
        self.checkpoint()
        for f in self.features:
            if f.get("folder") == fo:
                f.pop("folder", None)
        self.folders.pop(fo, None)
        self.notify()

    def remove_from_folder(self, fids):
        """Take features out of their folder. Ones at either end just leave it; ones from the middle move to
        just after the folder, so it stays one unbroken run. If that move would break the model (a later member
        uses a moved feature), nothing changes and ValueError is raised."""
        fids = set(fids)
        if not any(f["id"] in fids and f.get("folder") for f in self.features):
            return
        snap = self._snapshot()
        errs_before = set(self.errors)
        self.checkpoint()
        for fo in {f["folder"] for f in self.features if f["id"] in fids and f.get("folder")}:
            run = [i for i, f in enumerate(self.features) if f.get("folder") == fo]
            span = self.features[run[0]:run[-1] + 1]
            out = [f["id"] in fids for f in span]
            # leading and trailing features just leave the folder
            lo, hi = 0, len(span)
            while lo < hi and out[lo]:
                lo += 1
            while hi > lo and out[hi - 1]:
                hi -= 1
            for f in span:
                if f["id"] in fids:
                    f.pop("folder", None)
            middle = [f for f in span[lo:hi] if f["id"] in fids]
            if middle:
                inner = [f for f in span[lo:hi] if f["id"] not in fids]
                self.features[run[0]:run[-1] + 1] = span[:lo] + inner + middle + span[hi:]
        self._prune_folders()
        self.rebuild()
        if set(self.errors) - errs_before:
            self._undo.pop()
            self._restore(snap)
            self.rebuild()
            raise ValueError("Those features are used by later features in the folder, so they can't be moved "
                             "out of its middle. Take them out from the top or bottom of the folder instead.")

    def set_folder_suppressed(self, fo, value):
        self.checkpoint()
        for f in self.features:
            if f.get("folder") == fo:
                f["suppressed"] = bool(value)
        self.rebuild()

    def _prune_folders(self):
        """Drop empty folders and forget folders features point at that no longer exist."""
        used = {f.get("folder") for f in self.features}
        for fo in [k for k in self.folders if k not in used]:
            del self.folders[fo]
        for f in self.features:
            if f.get("folder") and f["folder"] not in self.folders:
                f.pop("folder", None)

    def rebuild(self):
        self._prune_folders()
        errors = {}
        self.state = self.compute(self.features, self.active_count(), errors).copy()
        self.errors = errors
        self.error_refs = self._error_refs
        self.warnings = {k: v for k, v in self.state.warnings.items() if k not in errors}
        self._apply_overrides(self.state)
        self.notify()

    def preview(self, feat, index, extra=()):
        """Model state with `feat` inserted (or replacing its old self) at index. `extra` are not-yet-saved
        features (e.g. a plane made for a new sketch) that go in just before it."""
        feats = [f for f in self.features if f["id"] != feat["id"]]
        index = min(index, len(feats))
        feats = feats[:index] + list(extra) + [feat]
        errors = {}
        st = self.compute(feats, None, errors).copy()
        self._apply_overrides(st)
        return st, errors.get(feat["id"])

    def state_before(self, index):
        st = self.compute(self.features, index).copy()
        self._apply_overrides(st)
        return st

    def _apply_overrides(self, state):
        if self.part_aliases and not isinstance(state.parts, PartMap):
            state.parts = PartMap(state.parts, aliases=self.part_aliases)
        for pid, ov in self.part_overrides.items():
            p = state.parts.get(pid)
            if p:
                state.parts[pid] = Part(p.id, ov.get("name", p.name), p.shape, tuple(ov.get("color", p.color)),
                                        None if "color" in ov else p.face_colors, p.reference)
                # Part (features.py) has no material field; the assembly reads it from this attribute
                state.parts[pid].material = ov.get("material") or None

    def notify(self):
        for cb in list(self.listeners):
            cb()

    # ------------------------------------------------------------------ files
    def _python_builds(self):
        """({feature id: entry}, {blob key: bytes}) of the stored last build of every Python feature in the
        full feature list: each one that builds without error now, and each one locked on its stored build
        (kept as it is). A feature's parts are those with id `<fid>/...` in the (cached) state right after it."""
        from . import plugins as _P
        builds, blobs = {}, {}
        for i, f in enumerate(self.features):
            if f.get("type") == "derived" and not f.get("suppressed"):
                self._derived_build(f, i, builds, blobs)
                continue
            if _P.is_plugin_type(f.get("type")) and not f.get("suppressed"):
                self._plugin_build(f, builds, blobs)
                continue
            if f.get("type") == "import":      # suppressed or rolled back too: the build it holds is kept
                self._import_build(self._file_feature(f), builds, blobs)
                continue
            if not pyfeature.is_python_type(f.get("type")) or f.get("suppressed"):
                continue
            fid = f["id"]
            errors = {}
            state = self.compute(self.features, i + 1, errors)
            if fid in errors:
                continue
            entry = self._stored_build(f)
            if entry is not None:            # locked: keep the entry, and its bytes for a save elsewhere
                builds[fid] = entry
                for rec in entry.get("parts", []):
                    for k in (rec.get("brep"), rec.get("names")):
                        if k in self._blob_bytes:
                            blobs[k] = self._blob_bytes[k]
                continue
            info = pyfeature.plugin_for(f.get("type"))
            if info is None:
                continue
            memo = self._build_memo.get(fid)
            if memo is None or memo[0] is not state:
                rec = pyfeature.host.build_record(state, fid, {"id": info.id, "version": info.version})
                memo = self._build_memo[fid] = (state, *rec)
            if memo[1]["parts"]:
                builds[fid] = memo[1]
                blobs.update(memo[2])
        return builds, blobs

    def _derived_build(self, f, i, builds, blobs):
        """Add the saved copy of the derived feature `f` (index `i`) to `builds` and `blobs`: the parts it builds
        now, or, while its source is missing and it shows its copy, that copy as it is. A feature in error
        keeps no entry."""
        fid, errors = f["id"], {}
        state = self.compute(self.features, i + 1, errors)
        if fid in errors:
            return
        if self._on_copy.get(fid):
            entry = builds[fid] = self.python_builds[fid]
            for rec in entry["parts"]:
                for k in (rec["brep"], rec["names"]):
                    if k in self._blob_bytes:
                        blobs[k] = self._blob_bytes[k]
            return
        memo = self._build_memo.get(fid)
        if memo is None or memo[0] is not state:
            memo = self._build_memo[fid] = (state, *(saved_copy_record(state, fid, saved_copy_key(f)) or (None, {})))
        if memo[1] is not None:
            builds[fid] = memo[1]
            blobs.update(memo[2])

    def _plugin_build(self, f, builds, blobs):
        """Add the saved copy of the plugin feature `f` to `builds` and `blobs`: the one this process built for
        `f` as it is now, else the one held (read from the file, or brought back from the engine worker that
        built it, `take_plugin_copies`), kept as it is."""
        from . import plugins as _P
        got = _P.saved_copy(f, self.uid)
        if got is None:
            entry = self.python_builds.get(f["id"])
            if not _P.is_copy(entry):
                return
            got = entry, {}
        entry, new = got
        builds[f["id"]] = entry
        blobs.update(new)
        for k in entry["breps"]:
            if k not in blobs:
                try:
                    blobs[k] = self._blob_get(k)
                except (blobstore.BlobError, ValueError, TypeError):
                    pass

    def _import_build(self, f, builds, blobs):
        """Add the stored build of the "import" feature `f` to `builds` and `blobs` (#64): the one held (read from
        the file, or brought back from the engine worker that built it) while its stamp matches and its blobs read,
        else one made from the parts this process built from the file as it is now. Nothing when neither exists:
        this process never reads the file just to store a build."""
        from .features import import_build_record, import_stamp
        fid = f["id"]
        entry = self._stored_import(f)
        if entry is not None:
            try:
                got = {k: self._blob_get(k) for k in entry["bases"]}
            except (blobstore.BlobError, ValueError, TypeError):
                entry = None
            else:
                builds[fid] = entry
                blobs.update(got)
                return
        stamp = import_stamp(f.get("params") or {})
        state = self._import_built.get((fid, stamp))
        if state is None:
            return
        memo = self._build_memo.get(fid)
        if memo is None or memo[0] is not state:
            try:
                rec = import_build_record(state, fid, stamp, self.import_brep)
            except Exception:       # noqa: BLE001 -- a part that will not write: the file stays the only source
                traceback.print_exc()
                rec = None
            memo = self._build_memo[fid] = (state, *(rec or (None, {})))
        if memo[1] is not None:
            builds[fid] = memo[1]
            blobs.update(memo[2])

    def import_build_blobs(self):
        """{key: bytes} that the engine worker needs to build this tab's imports: an import's stored build's BREP
        blobs when they all read (#64), else its STEP file. The STEP file is only read when it is needed."""
        from .features import stored_import_build
        out = {}
        for f in self.features:
            f = self._file_feature(f)
            key = (f.get("params") or {}).get("blob") if f.get("type") == "import" else None
            if not isinstance(key, str):
                continue
            entry = stored_import_build(f, self.python_builds.get(f["id"]), self._has_blob)
            if entry is not None:
                try:
                    out.update({k: self._blob_get(k) for k in entry["bases"]})
                    continue
                except (blobstore.BlobError, ValueError, TypeError):
                    pass
            try:
                out[key] = self._import_get(key)
            except blobstore.BlobError:
                continue
        return out

    def take_plugin_copies(self, entries, blobs):
        """Keep the saved copies of plugin features that another process built ({feature id: entry}, their
        {blob key: bytes}): an engine worker, whose tab data brings them back. The next save writes them."""
        from . import plugins as _P
        from .features import is_import_build
        self._blob_bytes.update(blobs)
        for fid, entry in entries.items():
            if _P.is_copy(entry) or is_import_build(entry):     # an import's stored build comes back this way too
                self.python_builds[fid] = entry

    def _import_key(self, text):
        """The blob key of an "import" feature's inline base64 STEP file (as a feature made by the Import command
        holds it in memory), its bytes held for the next save; None when it is not base64. Decoded once."""
        hit = self._import_keys.get(id(text))
        if hit is not None and hit[0] is text:
            return hit[1]
        import base64
        import binascii
        try:
            raw = base64.b64decode(text)
        except (binascii.Error, ValueError, TypeError):
            return None
        key = blobstore.key_of(raw)
        self._blob_bytes[key] = raw
        self._import_keys[id(text)] = (text, key)
        return key

    def _file_feature(self, f):
        """`f` as the file holds it: an "import" feature names its STEP file by blob key (I4.9), a "canvas" its
        image (I12.1)."""
        p = f.get("params")
        if f.get("type") in BLOB_FILE_TYPES and isinstance(p, dict) and isinstance(p.get("data"), str) and p["data"]:
            key = self._import_key(p["data"])
            if key is not None:
                return dict(f, params=_import_params_with_blob(p, key))
        return f

    def _import_blobs(self, has=None):
        """{key: bytes} of the STEP file of every "import" feature, and the image of every "canvas", that can be
        read now (a missing one stays missing; its feature is red). One that `has(key)` says is there already, and
        is not held in memory, is left out rather than read (#64: a save to the folder that holds it never loads
        the file)."""
        out = {}
        for f in self.features:
            key = (self._file_feature(f).get("params") or {}).get("blob") if f.get("type") in BLOB_FILE_TYPES \
                else None
            if isinstance(key, str):
                if key not in self._blob_bytes and has is not None and has(key):
                    continue
                try:                # a STEP file is read with the import size limit, an image with the usual one
                    out[key] = self._import_get(key) if f.get("type") == "import" else self._blob_get(key)
                except blobstore.BlobError:
                    continue
        return out

    def to_json(self):
        data = {"format": "freeshape", "version": M.latest_version("document"), "name": self.name,
                "uid": self.uid, "features": [self._file_feature(f) for f in self.features],
                "rollback": self.rollback,
                "overrides": self.part_overrides, "hidden": sorted(self.hidden_parts),
                "hidden_features": sorted(self.hidden_features),
                "part_aliases": self.part_aliases}
        builds, _ = self._python_builds()
        if builds:
            data["python_builds"] = builds
        # upstream keys, written only when there is something to keep (a file that uses none of them is
        # byte for byte what it was, apart from the version)
        if self.folders:
            data["folders"] = self.folders
        if self.configs.get("rows"):
            data["configs"] = self.configs
        if self.plane_sizes:
            data["plane_sizes"] = self.plane_sizes
        if self.named_views:
            data["named_views"] = self.named_views
        if self.units != "mm":
            data["units"] = self.units
        if self.simulation:
            data["simulation"] = self.simulation
        return json.dumps(data, indent=1)

    def to_data(self) -> bytes:
        """The tab's data as a Document store holds it (the bytes `save` writes)."""
        return self.to_json().encode("utf-8")

    def write_blobs(self, path=None, store=None):
        """Put the stored last build of every Python feature into `store` (an object with `put`; by default the
        blob store beside `path`, the tab file about to be written), before the JSON that names the keys.
        Returns the builds."""
        builds, blobs = self._python_builds()
        blobs.update(self._context_blobs())
        where = store if store is not None else blobstore.store_for(path or self.path) if (path or self.path) else None
        blobs.update(self._import_blobs(getattr(where, "has", None)))
        if blobs and where is not None:     # nowhere to write: they stay held
            for data in blobs.values():
                where.put(data)
        self.python_builds = builds
        return builds

    def save(self, path=None, version=True):
        """Write the studio to `path` (its own path by default). `version` is upstream's: there a save also adds a
        version inside the file. Here a Version is a git tag of the whole Document (ADR 0001), so it is accepted
        and has no effect."""
        path = path or self.path
        self.write_blobs(path)
        # write the whole file next to the old one and swap it in, so a failed or interrupted save never leaves a
        # truncated file behind (the old one stays as it was)
        txt = self.to_data().decode("utf-8")
        tmp = os.fspath(path) + ".tmp"
        try:
            with open(tmp, "w") as fh:
                fh.write(txt)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        except BaseException:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
        self.path = path
        self.dirty = False

    @staticmethod
    def load(path, build=True) -> "PartStudioDoc":
        with open(path, "rb") as fh:
            data = fh.read()
        return PartStudioDoc.from_data(data, path=path, build=build)

    @staticmethod
    def from_data(data, path=None, blobs=None, build=True) -> "PartStudioDoc":
        """A Part Studio from its bytes. `path` is the file they came from, if any: it names the file in errors,
        becomes the studio's `path` and places its blobs beside it. Without one, `blobs` (an object with
        `get`, `has` and `put`, see docstore.DocumentStore.blobs) holds them. `build=False` (#64) leaves it unbuilt,
        with no parts: only a window that attaches it to the engine at once asks for that, so the worker builds
        it and the window never does; the window must build it itself (`rebuild`) if the engine does not take it."""
        d = json.loads(bytes(data).decode("utf-8"))
        return PartStudioDoc.from_dict(d, path=path, blobs=blobs, build=build)

    @staticmethod
    def from_dict(d, path=None, blobs=None, build=True) -> "PartStudioDoc":
        """A Part Studio from its file contents, as a dict (what from_data reads, and what a FreeShape script
        builds, see script.py). A file in upstream FreeShape's shape is converted first (migrate_upstream)."""
        fmt = d.get("format") if isinstance(d, dict) else None
        kinds = {"freeshape-assembly": "an Assembly", "freeshape-drawing": "a Drawing",
                 "freeshape-variables": "a Variable Studio"}
        if fmt in kinds:
            raise K.KernelError(f"This file is {kinds[fmt]}, not a FreeShape Part Studio")
        if fmt is not None and fmt != "freeshape":
            raise K.KernelError("Not a FreeShape Part Studio")
        if not isinstance(d, dict) or not isinstance(d.get("features"), list):
            raise K.KernelError("Not a FreeShape Part Studio (no features list)")
        d = migrate_upstream.adopt_document(d)
        d = M.migrate("document", d, path if path is not None else "This Part Studio")
        doc = PartStudioDoc()
        doc._blob_bytes.update(blobstore.take_held(d))     # STEP files an old file carried inline (I4.9)
        doc.name = d.get("name", "Part Studio 1")
        doc.uid = d.get("uid") or doc.uid
        doc.features = d["features"]
        doc.rollback = d.get("rollback")
        doc.part_overrides = d.get("overrides", {})
        doc.part_aliases = d.get("part_aliases", {})
        doc.hidden_parts = set(d.get("hidden", []))
        doc.hidden_features = set(d.get("hidden_features", []))
        builds = d.get("python_builds")
        doc.python_builds = {k: v for k, v in builds.items() if isinstance(k, str)} if isinstance(builds, dict) else {}
        folders, configs, copies = d.get("folders"), d.get("configs"), d.get("plugin_copies")
        doc.folders = folders if isinstance(folders, dict) else {}
        if isinstance(configs, dict) and isinstance(configs.get("rows"), list):
            doc.configs = configs
        if isinstance(copies, dict):          # upstream's inline copies: blobs held for the next save
            from . import plugins as _P
            for fid, fb in copies.items():
                entry = _P.adopt_inline_copy(fb, doc._blob_bytes) if isinstance(fid, str) else None
                if entry is not None and fid not in doc.python_builds:
                    doc.python_builds[fid] = entry
        sizes = d.get("plane_sizes")
        doc.plane_sizes = {k: [float(x) for x in v] for k, v in sizes.items()
                           if isinstance(v, list) and len(v) == 4} if isinstance(sizes, dict) else {}
        views = d.get("named_views")
        doc.named_views = views if isinstance(views, dict) else {}
        doc.units = d.get("units") if isinstance(d.get("units"), str) else "mm"
        doc.simulation = d.get("simulation", {}) if isinstance(d.get("simulation"), dict) else {}
        doc.part_aliases = dict(doc.part_aliases) if isinstance(doc.part_aliases, dict) else {}
        doc.path = path
        doc.blob_view = blobs
        doc._counter = max([id_number(f["id"]) for f in doc.features] + [0])
        if build:
            doc.rebuild()
        else:
            doc._prune_folders()           # what `rebuild` does first, so the engine gets the same snapshot
        return doc

    # ------------------------------------------------------------------ part ids
    def part_id(self, pid):
        """The id a part has now, for an id saved elsewhere (an assembly, drawing or derived feature) that may be
        from before part ids were per feature, or in upstream FreeShape's form."""
        if not isinstance(pid, str):
            return pid
        pid = migrate_upstream.part_id(pid)          # an upstream id ("F4:p1") -> this fork's ("F4/1")
        if not self.part_aliases:
            return pid
        if pid in self.part_aliases:
            return self.part_aliases[pid]
        m = _LEGACY_PART_ID.match(pid)
        if m and m.group(1) in self.part_aliases:
            return self.part_aliases[m.group(1)] + m.group(2)
        return pid

    def visible_parts(self):
        return [p for p in self.state.parts.values() if p.id not in self.hidden_parts and not p.reference]

    def export(self, path, part_ids=None, options=None, stl=None):
        """options: the export dialog's mesh settings (kernel.export_stl / meshexport keywords: defl in mm, angle
        in degrees, ascii). stl: upstream's (deviation mm, angle degrees) for STL files (api.save_stl's
        resolution), used when `options` is not given: options win, as in AssemblyDoc.export. The kernel's
        default (medium) if neither."""
        if options is None and stl is not None:
            options = {"defl": float(stl[0]), "angle": float(stl[1])}
        parts = [p for p in self.state.parts.values() if (part_ids is None or p.id in part_ids) and not p.reference]
        if not parts:
            raise K.KernelError("Nothing to export")
        self.last_export_skipped = []
        if str(path).lower().endswith((".stl", ".3mf", ".obj")):
            # I2.4: a surface body is an open mesh a slicer rejects; STEP and BREP still write it
            self.last_export_skipped = [p.name for p in parts if K.is_surface(p.shape)]
            parts = [p for p in parts if not K.is_surface(p.shape)]
            if not parts:
                raise K.KernelError("Nothing to export: surface bodies are not written to STL, 3MF or OBJ")
        shapes = [p.shape for p in parts]
        if str(path).lower().endswith((".stl",)):
            K.export_stl(shapes, path, **(options or {}))
        elif str(path).lower().endswith((".3mf", ".obj")):
            from . import meshexport as ME
            ME.export_parts([(p.shape, p.name, p.color) for p in parts], path, **(options or {}))
        elif str(path).lower().endswith((".brep", ".brp")):
            K.export_brep(shapes, path)
        else:
            return K.export_step_named([(p.shape, np.eye(4), p.name, p.color) for p in parts], path, self.name)


Document = PartStudioDoc   # the old name of this class, kept so existing imports and tests still work
