"""Element naming: every face, edge and vertex of a shape carries a name built from the history of
the operation that made it. Headless -- no Qt, no UI, no document.

This is the port of FreeCAD 1.0's element map described in docs/reference/element-naming.md; the
section numbers in the comments below are that document's. A name is a plain structured string
whose fragments read oldest first, e.g.

    E2;SKT;:HF1:4,E;:G;XTR;:HF2:8,F;:M;CUT;:HF3:8,F

-- "the side face swept from edge 2 of sketch F1 by extrude F2, then modified by cut F3". There is
no string hasher (ADR 0003): names are stored expanded and every name is recomputed from scratch on
each rebuild, so nothing but the references themselves is ever persisted.

`NamedShape` is the shape plus that map. `name_result` is the naming step: hand it the result of a
kernel helper called with `with_history=True`, the helper's history and the `NamedShape`s it was
given, and it returns the result's own `NamedShape`. The kernel composes one history per helper
call, so one call is one operation and contributes one fragment per element, under the op code of
the helper (`OP_FOR`) and the feature id as the tag.
"""
from __future__ import annotations

import math
import re
import weakref
from dataclasses import dataclass, field

import numpy as np

from OCP.BRepTools import BRepTools
from OCP.TopAbs import TopAbs_VERTEX, TopAbs_EDGE, TopAbs_FACE, TopAbs_WIRE, TopAbs_SHAPE
from OCP.TopExp import TopExp

from . import kernel as K

# --------------------------------------------------------------------------- the grammar (§ 1)

PREFIX = ";"             # the element-map prefix: the one character that separates fragments
TAG = ";:H"              # the tag postfix, followed by the tag, ':' and the op text length in hex
GEN, MOD, MODGEN = ";:G", ";:M", ";:MG"      # how a new element relates to the source it came from
UPPER, LOWER = ";:U", ";:L"                  # named from a higher / from the lower elements
EXTRA = ";K"             # marks an additional source of one new element
DUP = ";D"               # disambiguates two elements that constructed the same name
PARALLEL, COPLANAR = "0", "00"               # the two reserved positions (§ 1, § 4)
MAX_EXTRA = 4            # how many additional sources a name records, to bound its length
MAX_DUP = 100            # how many times a duplicate name is retried

# Op codes, spelled as FreeCAD spells them, one per kernel helper.
OP_EXTRUDE, OP_REVOLVE = "XTR", "RVL"
OP_FUSE, OP_CUT, OP_COMMON = "FUS", "CUT", "CMN"
OP_SKETCH, OP_MIRROR, OP_MAKER = "SKT", "MIR", "MAK"
OP_CONTEXT = "CTX"       # a Context feature restoring a stored neighbour (ADR 0004); FreeShape only
OP_DERIVED = "DRV"       # a Derived feature bringing a part or sketch from another Part Studio; FreeShape only

OP_FOR = {
    "extrude": OP_EXTRUDE,
    "revolve": OP_REVOLVE,
    "fuse": OP_FUSE,
    "cut": OP_CUT,
    "common": OP_COMMON,
    "fuse_all": OP_FUSE,
    "mirror": OP_MIRROR,
    "chamfer": "CHF",
    "circular_pattern": "XFM",
    "delete_face": OP_MAKER,
    "derived": OP_DERIVED,
    "draft": "DFT",
    "enclose": "ENC",
    "fill": "FIL",
    "fillet": "FLT",
    "flat_pattern": "UNF",
    "import": "IMP",
    "linear_pattern": "XFM",
    "loft": "LFT",
    "move": "XFM",
    "offset_surface": "OFS",
    "thicken": "THK",
    "shell": "THK",
    "split": "SPT",
    "sweep": "PSH",
}

VERTEX, EDGE, FACE = "V", "E", "F"
KINDS = (VERTEX, EDGE, FACE)                 # low to high: the order every pass walks
_OCC_KIND = {VERTEX: TopAbs_VERTEX, EDGE: TopAbs_EDGE, FACE: TopAbs_FACE}
_RANK = {VERTEX: 0, EDGE: 1, FACE: 2}
_HIGH = 3                # sort offset of a high-level history report, so it sorts after the rest
_RESERVED = ";.:,|()#"   # characters a tag or a seed label may not contain
_ANGULAR, _CONFUSION = 1e-9, 1e-7            # OCCT's Precision::Angular / ::Confusion


class NamingError(Exception):
    """A shape could not be named (a bad tag, or an element no pass could reach)."""


# --------------------------------------------------------------------------- name encoding (§ 1, § 2)

def _tag_text(tag) -> str:
    """The tag as it is written into a name. FreeCAD hexes a numeric object id; a FreeShape feature
    id is a short string ("F3") and is written verbatim."""
    if isinstance(tag, bool) or tag is None or tag == "":
        raise NamingError(f"a name needs a feature id as its tag, got {tag!r}")
    if isinstance(tag, int):
        return f"-{-tag:x}" if tag < 0 else f"{tag:x}"
    text = str(tag)
    if text.split() != [text] or any(c in text for c in _RESERVED):
        raise NamingError(f"feature id {text!r} cannot go in an element name")
    return text


def _tag_of(name: str):
    """The tag of the name's last fragment, or None if it carries no operation."""
    pos = name.rfind(TAG)
    if pos < 0:
        return None
    rest = name[pos + len(TAG):]
    for i, c in enumerate(rest):
        if c in ":,":
            return rest[:i]
    return None


def _drop_tag(name: str) -> str:
    """The name with its last tag postfix cut off (the op text in front of it stays)."""
    pos = name.rfind(TAG)
    return name if pos < 0 else name[:pos]


def split_last(name: str):
    """One step back down a name (§ 2): (name before the last operation, that operation's text,
    its tag, the element type letter), or None when the name carries no operation. The length field
    in the tag postfix is what makes this possible -- op codes are not self-delimiting."""
    pos = name.rfind(TAG)
    if pos < 0:
        return None
    head, _, tail = name[pos + len(TAG):].partition(",")
    tag, _, length = head.partition(":")
    n = int(length, 16) if length else 0
    return name[:pos - n], name[pos - n:pos], tag, tail


def _encode(base: str, op_text: str, op, tag, letter: str) -> str:
    """`base` with one operation appended: the marker/index text, the op code, then the tag postfix
    carrying the tag, the length in hex of everything appended in front of it, and the element type."""
    text = op_text
    if text and not text.startswith(PREFIX):
        text = PREFIX + text
    if op:
        text += PREFIX + op
    tagtext = _tag_text(tag)
    if not text:
        if _tag_of(base) == tagtext:
            return base              # § 2: nothing to add and the tag is already there -- a no-op
    elif _tag_of(base) == tagtext and _tag_of(_drop_tag(base)) == tagtext:
        base = _drop_tag(base)       # § 2: one extra level per tag, not one per kernel step
    out = f"{base}{text}{TAG}{tagtext}"
    if text:
        out += f":{len(text):x}"
    return f"{out},{letter}"


def _index_text(index) -> str:
    """The 1-based position OCCT reported an element at: position 1 is written as nothing, so the
    one-to-one case stays short, and the two reserved positions are written as they are."""
    if isinstance(index, str):
        return index
    return str(index) if index > 1 else ""


def _marker(signs) -> str:
    if len(set(signs)) > 1:
        return MODGEN                # one source both generated and modified this element
    return MOD if signs[0] > 0 else GEN


# --------------------------------------------------------------------------- elements of a shape

def _kind_of(shape):
    """(the map a history image is named into, its sort offset). A maker may report a shape of a
    higher level than the element it really tells us about -- extruding a face reports the whole
    solid as generated. Those reports are explored down to faces and sorted last (§ 4)."""
    t = shape.ShapeType()
    if t == TopAbs_SHAPE:
        return None, 0               # not a shape type we can name anything from
    if t == TopAbs_VERTEX:
        return VERTEX, 0
    if t == TopAbs_EDGE:
        return EDGE, 0
    if t == TopAbs_FACE:
        return FACE, 0
    if t == TopAbs_WIRE:
        return EDGE, _HIGH
    return FACE, _HIGH


class _Elements:
    """A shape's vertices, edges and faces: index -> sub-shape and, through OCCT's own identity
    lookup, sub-shape -> index. Indices are this shape's own and are never stored anywhere."""

    def __init__(self, shape):
        self._lists, self._maps = {}, {}
        for letter, kind in _OCC_KIND.items():
            m = K.TopTools_IndexedMapOfShape()      # the kernel already picks the right OCP class
            if shape is not None:
                TopExp.MapShapes_s(shape, kind, m)
            self._maps[letter] = m
            self._lists[letter] = [m.FindKey(i) for i in range(1, m.Size() + 1)]

    def keys(self, letter=None):
        letters = KINDS if letter is None else (letter,)
        return [(ltr, i) for ltr in letters for i in range(1, len(self._lists[ltr]) + 1)]

    def shape(self, key):
        return self._lists[key[0]][key[1] - 1]

    def key(self, sub):
        """The key of a face, edge or vertex of this shape, or None when it is not one."""
        letter, offset = _kind_of(sub)
        if letter is None or offset:
            return None
        i = self._maps[letter].FindIndex(sub)
        return (letter, i) if i else None

    def subs(self, key, letter):
        """The sub-shapes of one element, as (key, sub-shape) in the parent's own order."""
        out = []
        for s in K._sub_shapes(self.shape(key), _OCC_KIND[letter]):
            k = self.key(s)
            if k is not None:
                out.append((k, s))
        return out

    def outer_edges(self, key):
        """The edges of a face's outer wire only -- punching a hole must not rename the face (§ 4)."""
        wire = BRepTools.OuterWire_s(K._as_face(self.shape(key)))
        out = []
        for s in K._sub_shapes(wire, TopAbs_EDGE):
            k = self.key(s)
            if k is not None:
                out.append((k, s))
        return out


@dataclass
class NamedShape:
    """An OCCT shape plus the name of each of its faces, edges and vertices.

    `names` is keyed by (type letter, 1-based index in this shape) -- a key is a handle into *this*
    build and means nothing after a rebuild. What a reference stores is the name."""

    shape: object
    names: dict = field(default_factory=dict)
    # (tag, the map before `stamp_all` stamped it with that tag, or None): this map is already stamped with `tag`
    stamped_from: object = None

    def __post_init__(self):
        self.el = _Elements(self.shape)

    # ------------------------------------------------------------------ lookups
    def keys(self, letter=None):
        return self.el.keys(letter)

    def named(self, letter):
        """[(sub-shape, name)] for the named elements of one kind, in index order."""
        return [(self.el.shape(k), self.names[k]) for k in self.el.keys(letter) if k in self.names]

    def name_of(self, sub):
        """The name of one face / edge / vertex of this shape, or None."""
        key = self.el.key(sub)
        return None if key is None else self.names.get(key)

    def shape_of(self, name):
        """The element a stored name refers to, or None when the name did not survive the rebuild.
        Per ADR 0003 a missing name is the caller's error to report; there is no nearest match."""
        for key, value in self.names.items():
            if value == name:
                return self.el.shape(key)
        return None

    def names_of(self, letter):
        return [self.names[k] for k in self.el.keys(letter) if k in self.names]

    def restrict(self, sub):
        """The map of `sub`, a solid or other part of this shape (e.g. one piece of a split result):
        every element of `sub` keeps the name it has here, matched by sub-shape identity."""
        out = NamedShape(sub, {})
        for letter in KINDS:
            for s, name in self.named(letter):
                key = out.el.key(s)
                if key is not None:
                    out.names[key] = name
        if self.stamped_from is not None:
            out.stamped_from = (self.stamped_from[0], None)
        return out

    def unnamed(self):
        """The keys of every element no pass could name (§ 6: a name is never invented)."""
        return [k for k in self.el.keys() if k not in self.names]


def seed(shape, tag, op=OP_SKETCH, labels=None) -> NamedShape:
    """The starting map for a shape no operation of ours made: a sketch's regions, a primitive, an
    import. Each element gets `labels[key]` (the caller's stable id for it, e.g. a sketch curve id)
    under `op` and `tag`, falling back to its position in this shape, which is all there is to go on
    before a sketch hands its ids over. FreeCAD seeds a sketch the same way, from the sketch
    geometry's own id rather than its position (§ 4)."""
    el = _Elements(shape)
    names = {}
    for key in el.keys():
        label = (labels or {}).get(key) or f"{key[0].lower()}{key[1]}"
        if label.split() != [label] or any(c in label for c in _RESERVED):
            raise NamingError(f"seed label {label!r} cannot go in an element name")
        names[key] = _encode(label, "", op, tag, key[0])
    return NamedShape(shape, names)


def name_context(shape, names, tag, label) -> NamedShape:
    """The map of a neighbour a Context feature restored (ADR 0004). Each element keeps the name it had when
    captured (`names`, by key in `shape`) and gains a CTX fragment under `tag`, the Context feature's id, so
    the name says it came from a stored shape. An element the capture left unnamed is seeded from `label`
    and its position, so every element of a Context body has a name."""
    el = _Elements(shape)
    out = {}
    for key in el.keys():
        base = names.get(key)
        if not base:
            base = f"{label}{key[0].lower()}{key[1]}"
            if any(c in base for c in _RESERVED) or base.split() != [base]:
                raise NamingError(f"context label {label!r} cannot go in an element name")
        out[key] = _encode(base, "", OP_CONTEXT, tag, key[0])
    return NamedShape(shape, out)


def name_derived(shape, names, tag) -> NamedShape:
    """The map of a part or sketch a Derived feature brought in. `names` is the source's map as a package
    publishes it ({"face": {i: name}, "edge": ..., "vertex": ...}, 1-based i into `shape`, which is the very
    shape the source named). Each element keeps its name one to one and gains a DRV fragment under `tag`, the
    Derived feature's id. The fragment is appended as it is, never folded into a same-tag fragment: feature
    ids repeat from studio to studio, so the source may hold an "F3" of its own. A source with no names at all
    gives a map with none (its references stay signature-only); an element a named source left unnamed is
    seeded from its position."""
    el = _Elements(shape)
    letter_of = {"face": FACE, "edge": EDGE, "vertex": VERTEX}
    given = {(letter_of[kind], int(i)): n for kind, per in (names or {}).items() if kind in letter_of
             for i, n in per.items() if n}
    if not given:
        return NamedShape(shape, {})
    text = PREFIX + OP_DERIVED
    tagtext = _tag_text(tag)
    out = {}
    for key in el.keys():
        base = given.get(key) or f"{key[0].lower()}{key[1]}"
        out[key] = f"{base}{text}{TAG}{tagtext}:{len(text):x},{key[0]}"
    return NamedShape(shape, out)


# --------------------------------------------------------------------------- history reading (§ 3)

def _images(history, sub, generated):
    """What the operation did to one input element. An OCCT history failure degrades the names and
    never fails the operation, so an exception here reads as "nothing known" (§ 3)."""
    try:
        if history.IsRemoved(sub):
            return []                # § 6: a deleted element simply has no name
        found = history.Generated(sub) if generated else history.Modified(sub)
        # most elements have no image, and list() of an OCCT list costs ~0.3 ms even when it is empty: asking
        # first halves the time of a rebuild (F42)
        return [] if found.IsEmpty() else list(found)
    except Exception:
        return []


def _plane_pin(plane, face):
    """Whether a generated face is coplanar or merely parallel to its planar source face. These get
    the reserved fixed positions instead of an OCCT ordinal, which is what keeps the top and bottom
    face of an extrusion stable when the profile changes (§ 1, § 4)."""
    other = K.planar_face_plane(K._as_face(face))
    if other is None:
        return None
    if abs(float(np.dot(plane.normal, other.normal))) < 1.0 - _ANGULAR:
        return None
    gap = other.origin - plane.origin
    if abs(float(gap @ plane.normal)) <= _CONFUSION and abs(float(gap @ other.normal)) <= _CONFUSION:
        return COPLANAR
    return PARALLEL


@dataclass
class _Cand:
    """One source element's claim on one new element."""
    sort: tuple                  # (source kind + high-level offset, tag, source name)
    name: str
    letter: str                  # the source element's kind, which its fragment records
    sign: int                    # +1 the source was modified into this element, -1 it generated it
    index: object                # the position OCCT reported, or a reserved position
    deferred: bool               # a high-level report: used only if nothing better turns up


class _Naming:
    """One naming step. Three passes in the order of § 2: history, then unnamed lower elements from
    the higher ones that contain them, then unnamed higher elements from their lower ones. If
    anything is still unnamed the whole loop runs again with the deferred high-level names allowed
    in."""

    def __init__(self, shape, history, sources, tag, op, stamp=True):
        self.stamp = stamp
        self.out = NamedShape(shape, {})
        self.el = self.out.el
        self.history = history
        self.sources = sources
        self.tag = tag
        self.op = op
        self.taken = {}                      # name -> key, so a name never points at two elements

    # ------------------------------------------------------------------ storing
    def _store(self, key, name):
        """Keep `name` for `key`, disambiguated if another element already built it (§ 1)."""
        candidate = name
        for i in range(1, MAX_DUP + 1):
            if candidate not in self.taken:
                self.out.names[key] = candidate
                self.taken[candidate] = key
                return
            candidate = _encode(name, f"{DUP}{i:x}", None, self.tag, key[0])
        raise NamingError(f"unresolved duplicate element name {name}")

    # ------------------------------------------------------------------ pass 1: history
    def _carry_forward(self):
        """An element the operation left alone keeps its name and only picks up the new op code and
        tag. Matched by sub-shape identity, so it survives renumbering (§ 2)."""
        for src in self.sources:
            for letter in KINDS:
                for sub, name in src.named(letter):
                    key = self.el.key(sub)
                    if key is not None and key not in self.out.names:
                        self._store(key, _encode(name, "", self.op, self.tag, key[0]) if self.stamp
                                    else name)

    def _claims(self):
        """key -> [_Cand] from the history: what every named input element turned into."""
        claims = {}
        for src in self.sources:
            for letter in KINDS:
                for sub, name in src.named(letter):
                    plane = K.planar_face_plane(K._as_face(sub)) if letter == FACE else None
                    for generated in (False, True):
                        for img in _images(self.history, sub, generated):
                            self._claim(claims, letter, name, plane, generated, img)
        return claims

    def _claim(self, claims, letter, name, plane, generated, img):
        kind, offset = _kind_of(img)
        if kind is None:
            return
        if not generated and (offset or kind != letter):
            return                   # a modified element keeps its type; anything else is noise
        pieces = [img] if not offset else K._sub_shapes(img, _OCC_KIND[kind])
        pinned = set()
        for position, piece in enumerate(pieces, 1):
            key = self.el.key(piece)
            if key is None:
                continue             # § 3: an entry naming a shape that is not in the result
            index = position
            if generated and plane is not None and kind == FACE:
                pin = _plane_pin(plane, piece)
                if pin is not None and pin not in pinned:
                    pinned.add(pin)
                    index = pin
                elif pin is not None and PARALLEL not in pinned:
                    pinned.add(PARALLEL)
                    index = PARALLEL
            claims.setdefault(key, []).append(
                _Cand((_RANK[letter] + offset, _tag_text(self.tag), name), name, letter,
                      -1 if generated else 1, index, bool(offset)))

    def _from_history(self, claims, delayed):
        """Name what the history accounts for: the first source in sort order supplies the name, the
        rest are appended as the parenthesised list of § 1, which is also the merge rule of § 5."""
        for key in sorted(claims, key=lambda k: (_RANK[k[0]], k[1])):
            cands = sorted(claims[key], key=lambda c: c.sort)
            first = cands[0]
            if not delayed and first.deferred and not isinstance(first.index, str):
                continue             # a high-level name, and the pinned ones are not delayed
            if key in self.out.names:
                if not delayed:
                    claims[key] = []
                continue
            signs, extras = [first.sign], []
            for other in cands[1:]:
                if other.deferred and not first.deferred:
                    break            # precise mappings are available, so drop the vague ones
                signs.append(other.sign)
                mark = "" if other.index == 1 else f"{EXTRA}{_index_text(other.index)}"
                extras.append(_encode(other.name, mark, None, self.tag, other.letter))
                if len(extras) == MAX_EXTRA:
                    break
            text = _marker(signs) + _index_text(first.index)
            if extras:
                text += "(" + "|".join(extras) + ")"
            self._store(key, _encode(first.name, text, self.op, self.tag, key[0]))
            if not delayed and not first.deferred:
                claims[key] = []

    # ------------------------------------------------------------------ pass 2: from the parents
    def _from_higher(self, claims, delayed):
        """An unnamed edge is named from the face that contains it, a vertex from its edge: the
        parent's name plus the position of the child inside it. A child of several parents collects
        several candidates, sorted so the choice is deterministic (§ 4)."""
        for parent, child in ((FACE, EDGE), (EDGE, VERTEX)):
            found = {}
            for key in self.el.keys(parent):
                if not delayed and claims.get(key):
                    continue         # its own name is still deferred; do not spread it yet
                name = self.out.names.get(key)
                if name is None:
                    continue
                position = 1
                for ckey, _ in self.el.subs(key, child):
                    if ckey in self.out.names:
                        continue
                    found.setdefault(ckey, {}).setdefault(name, position)
                    position += 1
            for ckey in sorted(found, key=lambda k: k[1]):
                name = sorted(found[ckey])[0]
                index = found[ckey][name]
                text = UPPER + (str(index) if index > 1 else "")
                self._store(ckey, _encode(name, text, self.op, self.tag, ckey[0]))

    # ------------------------------------------------------------------ pass 3: from the children
    def _from_lower(self, claims, delayed):
        """A still-unnamed face is named from the edges of its outer wire, an edge from its vertices:
        the lowest-sorting child name, then `;:L` and up to four more. Only if every child is named;
        otherwise the element waits for the next round (§ 4). True when something is still unnamed."""
        unnamed = False
        for child, parent in ((VERTEX, EDGE), (EDGE, FACE)):
            for key in self.el.keys(parent):
                if key in self.out.names:
                    continue
                children = self.el.outer_edges(key) if parent == FACE else self.el.subs(key, child)
                found = []
                for ckey, _ in children:
                    if (not delayed and claims.get(ckey)) or ckey not in self.out.names:
                        found = []
                        break
                    if self.out.names[ckey] not in found:
                        found.append(self.out.names[ckey])
                if not found:
                    unnamed = True
                    continue
                found.sort()
                text = LOWER
                if len(found) > 1:
                    text += "(" + "|".join(found[1:1 + MAX_EXTRA]) + ")"
                self._store(key, _encode(found[0], text, self.op, self.tag, key[0]))
        return unnamed

    # ------------------------------------------------------------------ roles
    def _from_roles(self, roles):
        """A new element named by what it is rather than by an ordinal: `role` in the reserved-position
        slot after the generated marker, under the name of the source element it is the role of. The
        up-to sweep's end cap is `<profile face>;:Gend`: nothing in the profile's history reaches the
        face on the target, and FreeCAD's MapperPrism likewise hand-names what BRepFeat_MakePrism does not
        report. Several elements with one role are told apart by the `;D` fragment (§ 1)."""
        for sub, source, role in roles or ():
            if not role or role.split() != [role] or any(c in role for c in _RESERVED):
                raise NamingError(f"role {role!r} cannot go in an element name")
            key = self.el.key(sub)
            name = next((n for n in (s.name_of(source) for s in self.sources) if n), None)
            if key is not None and name is not None and key not in self.out.names:
                self._store(key, _encode(name, GEN + role, self.op, self.tag, key[0]))

    # ------------------------------------------------------------------ the whole step
    def run(self, roles=None):
        claims = self._claims()
        self._from_roles(roles)
        self._carry_forward()
        delayed = False
        while True:
            self._from_history(claims, delayed)
            self._from_higher(claims, delayed)
            unnamed = self._from_lower(claims, delayed)
            if not unnamed or delayed or not any(claims.values()):
                return self.out
            delayed = True


def stamp_all(named: NamedShape, tag, op) -> NamedShape:
    """`named` with the pass-through stamp of operation `op` and feature `tag` on every name, as `name_result`
    gives an element the operation left alone (§ 2). A name that already ends in this tag stays as it is.
    The result remembers the unstamped map in `stamped_from`: if the same feature then runs on this piece too,
    `features.name_feature` names from that map, so the piece is stamped once, as a part the feature ran on."""
    op = OP_FOR.get(op, op)
    return NamedShape(named.shape, {k: _encode(v, "", op, tag, k[0]) for k, v in named.names.items()},
                      (tag, named))


def name_result(shape, history, sources, tag, op=OP_MAKER, stamp=True, roles=None) -> NamedShape:
    """The names of a kernel helper's result.

    `shape` and `history` are what the helper returned with `with_history=True`, `sources` are the
    `NamedShape`s it was given (in the order it took them), `tag` is the feature id the operation
    belongs to and `op` its op code -- `OP_FOR[<helper name>]`.

    `stamp=False` is a FreeShape departure from § 2: an element the operation left alone keeps its
    name exactly, instead of gaining the new op code and tag. A part a later feature merely touches
    then keeps the names of its other faces, so they stay short and identical across the feature.

    `roles` is [(element of `shape`, element of a source, role)]: elements the history cannot name,
    named `<source element's name>;:G<role>` before any pass runs (the up-to end cap, role "end").
    """
    if shape is None:
        raise NamingError("nothing to name: the operation returned no shape")
    sources = [s for s in sources if s is not None]
    return _Naming(shape, history, sources, tag, op, stamp).run(roles)


# --------------------------------------------------------------------------- sketch roots (§ 4)

def name_sketch(regions, history, edges, tag, joins=None) -> NamedShape:
    """The names of a sketch's regions, their edges and their vertices.

    `regions`, `history` and `edges` are what `kernel.sketch_regions(..., with_history=True)` returns:
    the region faces, the Splitter's history and the (sketch entity id, edge) pairs it split the
    plane with. `tag` is the sketch feature's id.

    FreeCAD names a sketch's geometry by the sketch's own geometry ids before any solid exists (§ 4),
    so each input edge is seeded as `<entity id>;SKT;:H<tag>` and its vertices as
    `<entity id>v<n>;SKT;...`. The Splitter's history then carries those names onto the region
    edges: an edge the split left alone keeps its name, one it rebuilt gets `;:M`, and an edge cut
    in pieces gives `;:M`, `;:M2`, ... in the order OCCT reports them (§ 4 "An edge is split").
    Region faces have no history of their own, so the forward pass names each one from the edges of
    its outer wire, `;:L` -- the rule FreeCAD applies to a pad's faces, and why a hole in a region
    does not rename it. Only the regions are named; the unbounded pieces of the split plane are not
    part of the result, so their history entries are skipped (§ 3).

    `joins` is what `kernel.sketch_regions(..., joins=[])` noted: (region, the face the Splitter made, the
    join's history) for each region whose boundary pieces of one curve were joined afterwards (a circle's own
    start point is not a corner). Such a region is a new face the Splitter's history does not reach. The names
    are worked out on the faces the Splitter made, so they are the names the sketch had before regions were
    joined and a reference saved then still resolves; `_joined_names` then moves them onto the joined shapes.
    """
    seeds = []
    for i, (eid, edge) in enumerate(edges, 1):
        label = str(eid) if eid else f"n{i}"         # no entity id: only a caller outside a sketch
        el = _Elements(edge)
        labels = {(EDGE, 1): label}
        labels.update({(VERTEX, k): f"{label}v{k}" for _, k in el.keys(VERTEX)})
        seeds.append(seed(edge, tag, OP_SKETCH, labels))
    if not regions:
        return NamedShape(None, {})
    if not joins:
        return name_result(K.compound(regions), history, seeds, tag, op=None)
    made = {id(joined): (first, hist) for joined, first, hist in joins}
    firsts = [made[id(r)][0] if id(r) in made else r for r in regions]
    return _joined_names(regions, name_result(K.compound(firsts), history, seeds, tag, op=None), joins)


def _joined_names(regions, named, joins) -> NamedShape:
    """The names of a sketch's regions after some were joined: `named` names the faces the Splitter made,
    `joins` is [(joined region, the face it was made from, the join's history)].

    A joined region has the name of the face it was made from: it is still the same region. The join rebuilds
    every edge and vertex of the face, also those it does not join, and its history says which each came from.
    A copy has the name of the element it copies. So an edge the region shares with its neighbour is in this map
    twice under one name, once in each face, at the same place: one sketch edge, as it was before the join, and
    what is built on either copy (the wall of an extrude) is named as it was. An edge joined from pieces has the
    name of one piece, the first in sorting order that no other element has: the neighbour across a joined arc
    holds its own joined edge along it, made from the same pieces. Whatever the history does not reach stays
    unnamed."""
    out = NamedShape(K.compound(regions), {})
    used = set()
    for key in out.el.keys():
        name = named.name_of(out.el.shape(key))
        if name:
            out.names[key] = name
            used.add(name)
    for joined, first, hist in joins:
        key, name = out.el.key(joined), named.name_of(first)
        if key is None:
            continue                                     # (a region dropped after the join: a letter's hole)
        if name:
            out.names[key] = name
            used.add(name)
        sources = {}                                     # key of a rebuilt edge or vertex -> the names it came from
        for letter in (EDGE, VERTEX):
            for _, k in named.el.keys(letter):
                old = named.el.shape((letter, k))
                old_name = named.names.get((letter, k))
                if not old_name or not _within(first, old, letter):
                    continue
                for new in hist.Modified(old):
                    nk = out.el.key(new)
                    if nk is not None and nk not in out.names:
                        sources.setdefault(nk, []).append(old_name)
        for nk, names in sorted(sources.items()):
            names = sorted(set(names))
            free = [n for n in names if n not in used] if len(names) > 1 else names
            out.names[nk] = (free or names)[0]
            used.add(out.names[nk])
    return out


def _within(shape, sub, letter) -> bool:
    """Is `sub` (an edge or a vertex) one of `shape`'s own?"""
    return any(sub.IsSame(x) for x in (K.edges(shape) if letter == EDGE else K._sub_shapes(shape, K.TopAbs_VERTEX)))


# --------------------------------------------------------------------------- split pieces (ported from upstream)

# An op-less modification fragment: what `name_sketch` (the only caller of `name_result` with op=None) writes on
# an edge the sketch split rebuilt or cut in pieces, `;:M` / `;:M2` / ... under the sketch's tag (§ 4 "An edge is
# split"). Nothing else names without an op code, so dropping these fragments gives the name of the whole curve.
# The first piece of a cut curve keeps the fragment as it is; each later piece built the same name, so `_store`
# put a duplicate marker in it and the tag postfix then counts the marker: `;:M;D1;:HF1:3,E` beside `;:M;:HF1:3,E`.
_SPLIT_FRAGMENT = re.compile(r";:M(\d*)(;D[0-9a-f]+)?;:H([^;:,]+):([0-9a-f]+),([A-Z])")


def unsplit(name: str) -> str:
    """`name` with every sketch-split piece fragment taken out: the name the element would have had if the curve
    it came from had not been cut in pieces. Two pieces of one split edge (and the edge before it was split) give
    the same text. The tag postfix length of each later fragment counts only that fragment's own text, so the
    rest of the name stays well formed."""
    def drop(m):
        own = m.group(2) or f";:M{m.group(1)}"          # what the postfix length counts (see _SPLIT_FRAGMENT)
        return "" if int(m.group(4), 16) == len(own) else m.group(0)
    prev = None
    while prev != name:
        prev, name = name, _SPLIT_FRAGMENT.sub(drop, name)
    return name


def split_pieces(named: "NamedShape", name: str, letter=None) -> list:
    """Upstream's "fillet both pieces of a split edge" on the element map: the elements of `named` that are
    pieces of the element `name` referred to, [(sub-shape, its name)], because a curve of the sketch they come
    from was cut in pieces (a notch drawn across an edge) or joined back since the name was made. Empty when the
    name itself is still there (resolve it exactly) or nothing shares its origin. Only for a name whose exact
    element is gone; the caller still decides whether to accept the pieces (same line or circle) and marks the
    feature recovered. Never a nearest guess: every piece returned descends from the same sketch curve."""
    if named is None or not name or named.shape_of(name) is not None:
        return []
    return split_siblings(named, name, letter)


def split_siblings(named: "NamedShape", name: str, letter=None) -> list:
    """The other elements of `named` that come from the sketch curve `name` comes from, [(sub-shape, its name)]:
    the rest of a curve cut in pieces when `name` is one piece of it (the first piece keeps the name the whole
    curve had). Unlike `split_pieces`, this answers whether or not `name` itself is still there."""
    if named is None or not name:
        return []
    letter = letter or (name.rsplit(",", 1)[-1] if "," in name else None)
    want = unsplit(name)
    out = []
    for sub, nm in named.named(letter) if letter in KINDS else []:
        if nm != name and unsplit(nm) == want:
            out.append((sub, nm))
    return out


# --------------------------------------------------------------------------- names saved by upstream FreeShape

def is_foreign_name(name) -> bool:
    """Is this a reference name upstream FreeShape (v3.x, Onshape-style heuristic naming) saved, rather than an
    element-map name of ours? Ours always carry a tag postfix (`;:H`); upstream's look like `F2|F1.e3`,
    `F2|start` or `A&B` and never do. Detected by shape, not by file version: both call their format 2."""
    return isinstance(name, str) and bool(name) and TAG not in name


def strip_foreign_names(obj) -> int:
    """Turn every reference in `obj` (feature params: nested dicts and lists) that carries an upstream-style name
    into a legacy reference, by dropping the name, in place. A legacy reference is matched by its signature and
    its feature marked recovered (docs/reference/element-naming.md, section 6), which is the nearest we can come
    to what upstream's name meant. Returns how many names were dropped."""
    n = 0
    if isinstance(obj, dict):
        if "part" in obj and is_foreign_name(obj.get("name")):
            obj.pop("name")
            n += 1
        for v in obj.values():
            if isinstance(v, (dict, list)):
                n += strip_foreign_names(v)
    elif isinstance(obj, list):
        for v in obj:
            if isinstance(v, (dict, list)):
                n += strip_foreign_names(v)
    return n


# --------------------------------------------------------------------------- upstream's naming API, adapted
#
# Upstream FreeShape names faces with a heuristic (naming.Names, carried to later features by matching surface
# and box). That model and ours both write a reference's `name` and both keep `state.names`, with different
# grammars and types, so they cannot run side by side (merge card 1). Upstream code that merged cleanly still
# calls the names below; each answers from our element map instead. `carry`, `note` and `note_sweep` do nothing:
# our names are made by each feature's runner (features.name_feature) and stored through ModelState.set_named,
# and upstream's carry would overwrite state.names with records of another type.

_REG: "weakref.WeakValueDictionary[int, NamedShape]" = weakref.WeakValueDictionary()
_KIND_LETTER = {"face": FACE, "edge": EDGE, "vertex": VERTEX, FACE: FACE, EDGE: EDGE, VERTEX: VERTEX}


def register(named: "NamedShape"):
    """Note `named` as the element map of its shape, so `lookup(shape)` finds it. ModelState.set_named calls this
    for every part's map; the entry goes when the map does."""
    if named is not None and named.shape is not None:
        _REG[hash(named.shape)] = named
    return named


def lookup(shape) -> "NamedShape | None":
    """The registered element map of `shape` (a NamedShape is returned as it is), or None."""
    if shape is None:
        return None
    if isinstance(shape, NamedShape):
        return shape
    rec = _REG.get(hash(shape))
    return rec if rec is not None and rec.shape is not None and rec.shape.IsSame(shape) else None


def sub_name(shape, sub, kind):
    """The element-map name of one face / edge / vertex `sub` of `shape` (a shape or its NamedShape), or None."""
    try:
        rec = lookup(shape)
        return rec.name_of(sub) if rec is not None else None
    except Exception:
        return None


def face_name(shape, face):
    return sub_name(shape, face, "face")


def edge_name(shape, edge):
    return sub_name(shape, edge, "edge")


def named(shape, name, kind):
    """The faces (or edges, vertices) of `shape` (a shape or its NamedShape) with that name: the one element whose
    name it is, or, when that is gone, every piece of it a sketch split made (split_pieces). [] when the shape
    has no map or nothing has the name -- the caller reports the lost reference (ADR 0003)."""
    rec = lookup(shape)
    if rec is None or not name:
        return []
    letter = _KIND_LETTER.get(kind)
    hit = rec.shape_of(name)
    if hit is not None:
        k = _kind_of(hit)[0]
        return [hit] if letter is None or k == letter else []
    return [s for s, _ in split_pieces(rec, name, letter)]


def carry(state, before):
    """Upstream's pass of face names to the next feature. Not used here: see the section comment."""
    return None


def note(state, rec):
    """Upstream's note of a feature's tool body for carry. Not used here."""
    return None


def note_sweep(state, fid, body, p, normal=None, axis=None):
    """Upstream's naming of an Extrude / Revolve body. Not used here: run_extrude / run_revolve name their result
    through name_feature with OP_EXTRUDE / OP_REVOLVE."""
    return None


# --------------------------------------------------------------------------- sketch curve locator (from upstream)

class CurveLocator:
    """Which sketch curve a point (u, v) of the sketch lies on (None: none within a hair)."""

    def __init__(self, sk):
        owners, starts, ends = [], [], []
        for eid, e in sk.entities.items():
            if e.get("construction") or e["type"] in ("point", "image", "text"):
                continue
            try:
                pts = np.asarray(sk.polyline(eid, 64), float).reshape(-1, 2)
            except (KeyError, IndexError, ValueError):
                continue
            if len(pts) < 2:
                continue
            starts.append(pts[:-1])
            ends.append(pts[1:])
            owners += [eid] * (len(pts) - 1)
        self.owners = owners
        if not owners:
            return
        A, B = np.vstack(starts), np.vstack(ends)
        self.A, self.AB = A, B - A
        self.L2 = np.maximum((self.AB * self.AB).sum(axis=1), 1e-18)
        self.lo = np.minimum(A, B).min(axis=0)
        size = float(np.ptp(np.vstack([A, B]), axis=0).max()) or 1.0
        # a curve's polyline is within about 1/1000 of the sketch's size of the curve (64 steps round a circle as
        # big as the sketch); a point is matched to the nearest curve within twice that
        self.tol = 2e-3 * size + 1e-6
        n = max(1, min(256, int(math.sqrt(len(owners))) * 2))
        self.cell = size / n + 1e-12
        self.grid = {}
        c0 = np.floor((np.minimum(A, B) - self.tol - self.lo) / self.cell).astype(int)
        c1 = np.floor((np.maximum(A, B) + self.tol - self.lo) / self.cell).astype(int)
        for i in range(len(owners)):
            for gx in range(c0[i, 0], c1[i, 0] + 1):
                for gy in range(c0[i, 1], c1[i, 1] + 1):
                    self.grid.setdefault((gx, gy), []).append(i)

    def find(self, uv):
        if not self.owners:
            return None
        uv = np.asarray(uv, float)
        g = np.floor((uv - self.lo) / self.cell).astype(int)
        near = self.grid.get((int(g[0]), int(g[1])))
        if not near:
            return None
        near = np.asarray(near)
        a, ab = self.A[near], self.AB[near]
        t = np.clip(((uv - a) * ab).sum(axis=1) / self.L2[near], 0.0, 1.0)
        d = np.linalg.norm(a + ab * t[:, None] - uv, axis=1)
        k = int(np.argmin(d))
        return self.owners[near[k]] if d[k] <= self.tol else None
