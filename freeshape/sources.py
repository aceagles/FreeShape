"""Where a cross-Document link finds the Document it names (fork-only).

A link to another Document holds its id and a Version name, never a place. A `SourceResolver` turns those into
something the link can read: the Document's name, its Versions, and a read-only view of one Version whose tabs
the link reads (`view.tab(tab_id)` -> a tab with `kind`, `name` and `doc`; `view.errors` -> {tab id: why it did
not open}). `links.LinkResolver` and the engines (`use_document`) resolve every cross-Document source through one.

`FolderRegistryResolver` is the folder-mode one: the Document registry (doc_registry) names the trusted folder of
each id, and `FolderDocument.open_version` reads a Version from its git history. A hosted store implements the
same interface over its own tables.
"""

from . import kernel as K


class SourceResolver:
    """Finds another Document by id and reads its Versions. Read-only: nothing here changes a Document."""

    def document(self, doc_id):
        """The name of Document `doc_id`, or None when this resolver does not know it."""
        raise NotImplementedError

    def versions(self, doc_id):
        """The Versions of Document `doc_id`, oldest first: [{"name": ..., ...}]. Raises KernelError naming the id
        when the Document is unknown."""
        raise NotImplementedError

    def open_version(self, doc_id, name):
        """A read-only view of Version `name` of Document `doc_id`: `view.tab(tab_id)` and `view.errors`. Raises
        KernelError when the Document or the Version is unknown."""
        raise NotImplementedError

    def source_key(self, doc_id):
        """A value that changes when `doc_id` comes to name other content, for keying caches of opened Versions.
        A Version never changes, so by default the id alone."""
        return doc_id

    def bind(self, own_id, own=None):
        """Say which Document holds the links being resolved (`own`: its open document object, if any). A
        resolver that could open that Document again uses it to avoid doing so; by default nothing."""


class FolderRegistryResolver(SourceResolver):
    """A SourceResolver over the Document registry: each id resolves to the registry's trusted folder, opened in
    place (never cloned), and a Version is read through `FolderDocument.open_version`. A record the app did not
    make trusted, or whose folder is gone, resolves to nothing."""

    def __init__(self, registry):
        self.registry = registry       # doc_registry.DocRegistry, or None (no other Document resolves)
        self._own_id = None            # the Document holding the links (`bind`)
        self._own = None               # its open FolderDocument, if any
        self._others = {}              # Document id -> (folder path, trusted FolderDocument opened in place)

    def __eq__(self, other):
        return isinstance(other, FolderRegistryResolver) and other.registry is self.registry

    def __hash__(self):
        return hash(id(self.registry))

    def bind(self, own_id, own=None):
        self._own_id, self._own = own_id, own

    def _folder(self, doc_id):
        """(folder path, FolderDocument) of `doc_id`, or None when the registry has no trusted folder for it.
        Raises KernelError when that folder holds a different Document."""
        own = self._own
        if own is not None and own.trusted and own.path and doc_id == own.id:
            return own.path, own
        reg = self.registry
        if not isinstance(doc_id, str) or reg is None:
            return None
        path = reg.trusted_path(doc_id)
        if path is None:
            return None
        hit = self._others.get(doc_id)
        if hit is None or hit[0] != path:
            from .doc_folder import FolderDocument
            if doc_id == self._own_id:
                # The Document itself, read only for its Versions: not opened as a Document, which would load its tabs
                # and resolve this very pin again without end (a view and a Document still opening are not trusted).
                other = FolderDocument()
                other.id, other.path, other.trusted, other.registry = doc_id, path, True, reg
                other.name = getattr(own, "name", None) or other.name
            else:
                other = FolderDocument.open_document(path, registry=reg)     # trusted: opens in place, no clone
            if other.id != doc_id:
                raise K.KernelError(f"The folder registered for Document “{doc_id}” holds a different Document")
            hit = self._others[doc_id] = (path, other)
        return hit

    def _need(self, doc_id):
        hit = self._folder(doc_id)
        if hit is not None:
            return hit[1]
        if not isinstance(doc_id, str) or self.registry is None:
            raise K.KernelError(f"Document “{doc_id}” is not in the Document registry")
        raise K.KernelError(f"Document “{doc_id}” is not in the Document registry (or is not one the app "
                            f"created or imported); import it to link to it")

    def document(self, doc_id):
        hit = self._folder(doc_id)
        return hit[1].name if hit is not None else None

    def versions(self, doc_id):
        return self._need(doc_id).versions()

    def open_version(self, doc_id, name):
        return self._need(doc_id).open_version(name)

    def source_key(self, doc_id):
        """The trusted folder's path: a Document imported again lives in a new folder, so a cached view misses."""
        own = self._own
        if own is not None and own.trusted and own.path and doc_id == own.id:
            return own.path
        reg = self.registry
        return reg.trusted_path(doc_id) if isinstance(doc_id, str) and reg is not None else None


def as_resolver(source):
    """`source` as a SourceResolver: None stays None, a SourceResolver is returned as is, and anything else is
    taken for a Document registry and wrapped in a FolderRegistryResolver."""
    if source is None or isinstance(source, SourceResolver):
        return source
    return FolderRegistryResolver(source)
