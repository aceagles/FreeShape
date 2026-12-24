"""I6.1: cross-Document links resolve through a SourceResolver. FolderRegistryResolver is the folder-mode one: it
finds a Document through the registry, lists its Versions and opens one read-only, and knows nothing of an id the
registry does not have."""
import shutil

import pytest

from conftest import TOP, add, rect_lines, region_refs, sketch_feature
from freeshape import doc_folder as DF
from freeshape import doc_registry as R
from freeshape import gitstore as G
from freeshape import kernel as K
from freeshape import links as L
from freeshape import sources as S

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")


def _lib(tmp_path, reg):
    """Document "Library": one studio with one box, Versions v1 then v2."""
    a = DF.FolderDocument.create(str(tmp_path / "Library"), name="Library", registry=reg)
    st = a.add_tab("studio", "Plate")
    sid = sketch_feature(st.doc, lambda s: rect_lines(s, 0, 0, 20.0, 20.0), TOP)
    add(st.doc, "extrude", regions=region_refs(st.doc, sid), depth=10.0, op="new")
    assert not st.doc.errors, st.doc.errors
    a.create_version("v1", "first")
    ext = next(f for f in st.doc.features if f["type"] == "extrude")
    ext["params"]["depth"] = 25.0
    st.doc.replace_feature(ext)
    a.create_version("v2", "bigger")
    return a, st


def test_folder_registry_resolver_lists_and_opens_versions_read_only(tmp_path):
    reg = R.DocRegistry(str(tmp_path / "data" / "documents.json"))
    a, st = _lib(tmp_path, reg)
    res = S.FolderRegistryResolver(reg)
    assert isinstance(res, S.SourceResolver)
    assert res.document(a.id) == "Library"
    assert [v["name"] for v in res.versions(a.id)] == ["v1", "v2"]
    view = res.open_version(a.id, "v1")
    assert view.read_only
    tab = view.tab(st.id)
    assert tab.kind == "studio" and tab.doc is not None and not view.errors
    ext = next(f for f in tab.doc.features if f["type"] == "extrude")
    assert ext["params"]["depth"] == 10.0                  # as it was at v1, not the folder's current 25
    with pytest.raises(K.KernelError, match="v9"):
        res.open_version(a.id, "v9")


def test_folder_registry_resolver_returns_none_for_an_unknown_id(tmp_path):
    reg = R.DocRegistry(str(tmp_path / "data" / "documents.json"))
    _lib(tmp_path, reg)
    res = S.FolderRegistryResolver(reg)
    with G.recording() as calls:
        assert res.document("no-such-document-id") is None
        with pytest.raises(K.KernelError, match="no-such-document-id"):
            res.versions("no-such-document-id")
        with pytest.raises(K.KernelError, match="no-such-document-id"):
            res.open_version("no-such-document-id", "v1")
    assert calls == [] and not res._others                 # nothing opened, nothing run
    assert S.FolderRegistryResolver(None).document("anything") is None


def test_link_resolver_and_engines_take_a_resolver_or_a_registry(tmp_path):
    reg = R.DocRegistry(str(tmp_path / "data" / "documents.json"))
    a, st = _lib(tmp_path, reg)
    res = S.FolderRegistryResolver(reg)
    assert S.as_resolver(res) is res and S.as_resolver(None) is None
    assert S.as_resolver(reg) == res and S.as_resolver(reg).registry is reg     # a bare registry is wrapped
    lr = L.LinkResolver(registry=res)
    assert lr.sources is res and lr.registry is reg
    pid = next(iter(st.doc.state.parts))
    src = L.studio_source(st, pid, document=a.id, version="v1")
    assert [v["name"] for v in lr.link_versions(src)] == ["v1", "v2"]
    assert lr.link_status(src)["update_available"] is True
    assert lr._cross_doc(src, "studio").features            # read through res.open_version
