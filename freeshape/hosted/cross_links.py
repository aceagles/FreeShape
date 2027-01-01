"""Links between hosted Documents that a person drives (hosted-versions I4.1, US-32 to US-38): the Documents and
Versions a dialog offers, which Documents an edit links to, and the update of links when a newer Version exists.

A cross-Document source is `{..., "document": id, "version": name}` in a studio feature or an Assembly instance.
resolver.py reads it as the service. Choosing or changing one needs view on that Document: `LinkChoices` lists only
those the person may view, and serve refuses an edit naming another (`edit_targets`). Nothing here gives the name of a
Document the person may not view.
"""
from __future__ import annotations

import json

from .. import dialog_schema as DSC
from .. import kernel as K
from .. import links as L

HIDDEN = "you cannot view this Document"


class LinkChoices:
    """What `person` may link the Document `own` to. `access` is an access.Access, `resolver` the HostedResolver.
    Rights are read on every call, so a grant or its removal shows at the next one."""

    def __init__(self, access, resolver, person, own):
        self._access, self._resolver, self._person, self.own = access, resolver, person, own
        self._views = {}                     # (document, version) -> the resolver's view; a Version never changes

    def documents(self):
        """[(id, name)] of the other Documents the person may view, by name."""
        return [(d["id"], d["name"]) for d in self._access.list_documents(self._person) if d["id"] != self.own]

    def viewable(self, document):
        return self._access.role(self._person, document) is not None

    def name(self, document):
        return self._resolver.document(document) if self.viewable(document) else None

    def versions(self, document):
        """Version names of `document`, newest first; [] when there are none or the person may not view it."""
        if not self.viewable(document):
            return []
        try:
            return [v["name"] for v in self._resolver.versions(document)][::-1]
        except K.KernelError:
            return []

    def newest(self, document):
        return next(iter(self.versions(document)), "")

    def rows(self, src):
        """The dialog_schema.LinkRows of the source `src`."""
        document = src.get("document")
        viewable = not document or self.viewable(document)
        return DSC.LinkRows(self.documents(), self.versions(document) if document and viewable else [], viewable,
                            self.newest)

    def view(self, document, version):
        """The read-only view of a Version the person may view (KernelError when it cannot be read)."""
        key = (document, version)
        if key not in self._views:
            self._views[key] = self._resolver.open_version(document, version)
        return self._views[key]

    def variables(self, params, ctx):
        """`ctx` (the VsrefContext of this Document) with the link rows, and for a source in another Document its
        Version's Variable Studios and the names the chosen one defines."""
        src = params.get("source") or {}
        rows = self.rows(src)
        document, tab = src.get("document"), src.get("tab") or ""
        if not document or document == self.own:
            return ctx._replace(cross=rows)
        ctx = ctx._replace(studios=[], names=[], why="", cross=rows)
        if not rows.viewable:                # the stored Studio and names only: nothing is read from the Document
            return ctx._replace(studios=[(tab, src.get("name") or tab)] if tab else [],
                                names=list(params.get("names") or []), why="You cannot view the Document this reads")
        if not src.get("version"):
            return ctx._replace(why="That Document has no Versions")
        try:
            view = self.view(document, src["version"])
        except K.KernelError as e:
            return ctx._replace(why=str(e))
        ctx = ctx._replace(studios=[(t.id, t.name) for t in view.tabs if t.kind == "variables"])
        if not tab:
            return ctx
        studio = view.tab(tab)
        if studio is None or studio.kind != "variables" or studio.doc is None:
            return ctx._replace(why="That Variable Studio is not in this Version")
        return ctx._replace(names=DSC.vsref_names_of(studio.doc.rows, studio.doc.values()[0]))

    def derived(self, src, ctx):
        """`ctx` (the DerivedContext of this Document) with the link rows, and for a source in another Document its
        Version's Part Studios and what the chosen one publishes."""
        rows = self.rows(src)
        document, tab = src.get("document"), src.get("tab") or ""
        if not document or document == self.own:
            return ctx._replace(cross=rows)
        ctx = ctx._replace(studios=[], package=None, why="", configs=(), cross=rows)
        if not rows.viewable:                # the stored studio only: nothing is read from the Document
            return ctx._replace(studios=[(tab, src.get("studio_name") or tab)] if tab else [],
                                why="You cannot view the Document this reads")
        if not src.get("version"):
            return ctx._replace(why="That Document has no Versions")
        try:
            view = self.view(document, src["version"])
        except K.KernelError as e:
            return ctx._replace(why=str(e))
        ctx = ctx._replace(studios=[(t.id, t.name) for t in view.tabs if t.kind == "studio"])
        if not tab:
            return ctx
        studio = view.tab(tab)
        if studio is None or studio.kind != "studio" or studio.doc is None:
            return ctx._replace(why="That Part Studio is not in this Version")
        package = _published(studio.doc, src.get("config"))
        return ctx._replace(package=package, configs=tuple(package["config_names"]))


def version_studios(resolver, document, version):
    """The Insert picker's Part Studios of the Version `version` of `document`: [{tab, name, parts: [{id, name,
    color}], configs: [name], active}]. Parts are those of the active configuration; a Part Studio that cannot be read
    has none. The caller has checked that the person may view `document`."""
    view = resolver.open_version(document, version)
    out = []
    for t in view.tabs:
        if t.kind != "studio":
            continue
        entry = {"tab": t.id, "name": t.name, "parts": [], "configs": [], "active": 0}
        if t.doc is not None:
            names, active = list(t.doc.config_names()), t.doc.active_config()
            entry.update(parts=[{"id": str(p.id), "name": str(p.name), "color": [float(c) for c in p.color]}
                                for p in t.doc.state.parts.values()
                                if not p.reference and not K.is_surface(p.shape)],
                         configs=names,
                         active=names.index(active) if active in names else 0)
        out.append(entry)
    return out


def _published(doc, config):
    """What a Derived's tick lists read of a Part Studio document (ProcessEngine.published's shape, names only)."""
    state = doc.state_for(config)
    return {"parts": [{"id": str(p.id), "name": str(p.name)} for p in state.parts.values()
                      if not p.reference and not K.is_surface(p.shape)],
            "sketches": [{"id": str(i), "name": str((doc.feature(i) or {}).get("name", i))} for i in state.sketches],
            "connectors": [{"id": str(i), "name": str(c["name"]), "part": str(c["part"] or "")}
                           for i, c in state.connectors.items()],
            "aliases": dict(doc.part_aliases), "error": "", "config_names": list(doc.config_names())}


# --------------------------------------------------------------------------- the view rule

def _edits(edit):
    return [e for e in (edit if isinstance(edit, list) else [edit]) if isinstance(e, dict)]


def _item(edit):
    """The id of the feature or item a nested write changes."""
    got = edit.get("feature") if edit.get("op") == "set_param" else edit.get("item")
    return got if isinstance(got, str) else None


def writes_inside(edit):
    """Whether any edit writes inside a source, so the Document it names is read from the tab."""
    return any(e.get("op") in ("set_param", "set_value") and isinstance(e.get("key"), list) and len(e["key"]) > 1
               and e["key"][0] == "source" for e in _edits(edit))


def edit_targets(edit, own, held):
    """The ids of the other Documents whose link `edit` (one edit or a batch) creates or changes. `held` is
    held_sources of the tab, needed when writes_inside."""
    out = []
    for e in _edits(edit):
        base = held.get(_item(e))
        sources = L.edit_sources(e, [base] if base else [])
        if e.get("op") == "insert" and e.get("document"):
            sources.append(e)
        out += [s["document"] for s in sources if L.is_cross_link(s, own) and s["document"] not in out]
    return out


def _tab_items(session, tab, kind):
    """[(feature or instance id, source)] of a studio or Assembly tab, as its Workspace's head holds it."""
    if kind not in ("studio", "assembly") or not session.store.has_tab(tab):
        return []
    data = json.loads(bytes(session.store.read_tab(tab)).decode("utf-8"))
    if kind == "studio":
        got = [(f.get("id"), L.feature_source(f)) for f in data.get("features") or []]
    else:
        got = [(i.get("id"), i.get("source")) for i in data.get("instances") or []]
    return [(i, s) for i, s in got if isinstance(s, dict)]


def held_sources(session, tab):
    """{feature or instance id: source} of one tab. Session lock held, as for the other reads of the store here."""
    return dict(_tab_items(session, tab, session.tab_kind(tab)))


# --------------------------------------------------------------------------- link updates

def cross_sources(session):
    """[(tab, tab kind, feature or instance id, source)] of every link to another Document in the Workspace."""
    out = []
    for t in session.tabs():
        out += [(t["id"], t["kind"], i, s) for i, s in _tab_items(session, t["id"], t["kind"])
                if L.is_cross_link(s, session.id)]
    return out


def statuses(choices, found):
    """One status per linked Document of `found` (cross_sources), from LinkResolver.link_status: {document, name,
    pinned, latest, update_available, error, tabs, sources}. `pinned` is the oldest Version any source pins."""
    resolver = L.LinkResolver(registry=choices._resolver)
    resolver.own_id = choices.own
    linked = {}
    for tab, _kind, item, src in found:
        linked.setdefault(str(src["document"]), []).append((tab, item, src))
    out = []
    for document, uses in linked.items():
        entry = {"document": document, "name": choices.name(document), "pinned": uses[0][2].get("version"),
                 "latest": None, "update_available": False, "error": None,
                 "tabs": list(dict.fromkeys(tab for tab, _, _ in uses))}
        if choices.viewable(document):
            got = [resolver.link_status(src) for _, _, src in uses]
            order = choices.versions(document)[::-1]
            pins = [s["pinned"] for s in got if s["pinned"] in order]
            if pins:
                entry["pinned"] = min(pins, key=order.index)
            entry.update(latest=order[-1] if order else None,
                         update_available=any(s["update_available"] for s in got),
                         error=next((s["error"] for s in got if s["error"]), None))
        else:
            got = [{"pinned": src.get("version"), "update_available": False} for _, _, src in uses]
            entry["error"] = HIDDEN
        entry["sources"] = [{"tab": tab, "id": item, "pinned": s["pinned"],
                             "update_available": s["update_available"]} for (tab, item, _), s in zip(uses, got)]
        out.append(entry)
    return out


def repins(choices, found, document):
    """(newest Version name, [(tab, edits)]) that moves every source of `found` from `document` to that Version: a
    set_param (a studio feature) or set_value (an Assembly instance) on the source's version key."""
    latest = choices.newest(document)
    batches = {}
    for tab, kind, item, src in found:
        if str(src["document"]) != document or not latest or src.get("version") == latest:
            continue
        edit = {"op": "set_param", "feature": item} if kind == "studio" else {"op": "set_value", "item": item}
        batches.setdefault(tab, []).append({**edit, "key": ["source", "version"], "value": latest})
    return latest or None, list(batches.items())
