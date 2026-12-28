"""I3.6: a folder Document keeps display-cache/ under a cap (FS_DISPLAY_CACHE_MAX_MB, default 2048 MB): when the
Document opens, the least recently used entries go first, and the tab still displays (what was dropped is built again)."""
import os
from pathlib import Path

from freeshape import blobstore as B
from freeshape import serve as SV
from test_display_cache_open import _Again, _display, _wait_ready, saved  # noqa: F401  (saved is a fixture)
from test_serve_display import step  # noqa: F401  (a fixture)


def _size(folder):
    cache = os.path.join(folder, "display-cache")
    return sum(os.path.getsize(os.path.join(cache, n)) for n in os.listdir(cache))


def test_the_cap_defaults_to_2_gb_and_reads_the_environment(monkeypatch):
    monkeypatch.delenv("FS_DISPLAY_CACHE_MAX_MB", raising=False)
    assert SV._display_cache_cap() == 2 * 2 ** 30
    monkeypatch.setenv("FS_DISPLAY_CACHE_MAX_MB", "1")
    assert SV._display_cache_cap() == 2 ** 20
    monkeypatch.setenv("FS_DISPLAY_CACHE_MAX_MB", "lots")
    assert SV._display_cache_cap() == 2 * 2 ** 30


def test_trim_drops_the_least_recently_used_first(tmp_path):
    store = B.BlobStore(str(tmp_path / "display-cache"))
    keys = [store.put(b"x" * 100, key=f"{i:064x}") for i in range(4)]
    for age, k in enumerate(keys):                             # keys[0] oldest ... keys[3] newest
        os.utime(os.path.join(store.root, k), (1000 + age, 1000 + age))
    store.touch(keys[0])                                       # used just now: now the newest
    assert store.trim(250) == (2, 200)
    assert store.keys() == sorted([keys[0], keys[3]])
    assert store.trim(10 ** 6) == (0, 0)


def test_a_cache_over_the_cap_shrinks_when_the_document_opens_and_the_tab_still_displays(saved, monkeypatch):  # noqa: F811
    doc, folder, manifest, _ = saved
    cache = os.path.join(folder, "display-cache")
    real = os.listdir(cache)
    pad = [B.BlobStore(cache).put(os.urandom(300_000), key=f"{i + 1:064x}") for i in range(8)]   # ~2.4 MB of old blocks
    for k in pad:
        os.utime(os.path.join(cache, k), (1000, 1000))
    assert _size(folder) > 2 ** 20
    monkeypatch.setenv("FS_DISPLAY_CACHE_MAX_MB", "1")
    r = _Again(Path(folder).parent.parent)
    try:
        r.ok("POST", f"/documents/{doc}/open")
        assert _size(folder) <= 2 ** 20
        assert not os.path.exists(os.path.join(cache, pad[0]))                     # the old padding went first
        assert set(os.listdir(cache)) >= set(real)                                 # the newer real entries stayed
        _wait_ready(r, doc)
        status, raw, _ = _display(r, doc)
        assert status == 200 and raw
        r.ok("POST", f"/documents/{doc}/close")
    finally:
        r.close()
