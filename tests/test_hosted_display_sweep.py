"""I3.6: `sweep` lists, and with --apply deletes, objects under display/ that no manifest row refers to.
Run decision: the card's tests/hosted/test_display_sweep.py lives beside the other hosted tests."""
import functools
import subprocess
import sys

import pytest

from freeshape.hosted import db
from freeshape.hosted import display as DS
from freeshape.hosted.blobs import ObjectBlobStore
from test_hosted_display_store import _blobs, _edit_and_show, _head, _open, call
from test_serve_hosted import hosted  # noqa: F401  (a fixture)


def _connect(h):
    return functools.partial(db.connect, h.dsn)


def _after_one_edit(h):
    """Open, show, edit one shape, show again; returns the doc id and the head's display reply."""
    doc = _open(h)
    first = call(h, "GET", f"/documents/{doc}/tabs/T1/display")
    assert first[0] == 200
    return doc, _edit_and_show(h, doc, 11)


def _all(h):
    return {k for k, _, _ in _blobs(h).list()}


def _answers(h, doc, reply):
    from freeshape.engine import wire
    out = wire.from_wire(reply)
    assert call(h, "GET", f"/documents/{doc}/tabs/T1/display")[1] == reply
    for key in {p.mesh for p in out.parts}:
        assert call(h, "GET", f"/documents/{doc}/meshes/{key}")[0] == 200, key


def test_a_dry_run_lists_the_replaced_shape_and_deletes_nothing_then_apply_removes_it(hosted):
    doc, reply = _after_one_edit(hosted)
    before = _all(hosted)
    r = DS.sweep(_connect(hosted), _blobs(hosted), grace_days=0)
    assert (len(r["manifests"]), len(r["meshes"])) == (1, 1) and not r["deleted"]
    assert _all(hosted) == before                            # a dry run deletes nothing
    r = DS.sweep(_connect(hosted), _blobs(hosted), grace_days=0, apply=True)
    assert (len(r["manifests"]), len(r["meshes"])) == (1, 1) and r["deleted"]
    assert len(_all(hosted)) == len(before) - 2
    assert not ({k for k, _ in r["manifests"] + r["meshes"]} & _all(hosted))
    _answers(hosted, doc, reply)                             # the head's display and all its meshes still answer
    again = DS.sweep(_connect(hosted), _blobs(hosted), grace_days=0)
    assert (again["manifests"], again["meshes"]) == ([], [])


def test_the_default_grace_leaves_a_new_object_alone(hosted):
    _after_one_edit(hosted)
    r = DS.sweep(_connect(hosted), _blobs(hosted), grace_days=DS.DEFAULT_GRACE_DAYS, apply=True)
    assert (r["manifests"], r["meshes"]) == ([], [])


def test_a_pinned_microversion_keeps_its_manifest_and_meshes(hosted):
    doc = _open(hosted)
    _edit_and_show(hosted, doc, 11)
    second = _edit_and_show(hosted, doc, 12)
    _, pinned = _head(hosted)
    assert DS.pin(_connect(hosted), pinned) == 1
    _edit_and_show(hosted, doc, 13)
    workspace, _ = _head(hosted)
    kept = {r[1] for r in DS.rows(_connect(hosted), workspace, "T1")}
    assert len(kept) == 2
    DS.sweep(_connect(hosted), _blobs(hosted), grace_days=0, apply=True)
    assert all(_blobs(hosted).has(k) for k in kept)
    from freeshape.engine import wire
    for p in wire.from_wire(second).parts:
        assert _blobs(hosted).has(p.mesh)


def test_an_object_outside_display_is_never_listed(hosted):
    _after_one_edit(hosted)
    imports = ObjectBlobStore(hosted.s3.url, hosted.s3.bucket, hosted.s3.access_key, hosted.s3.secret_key)
    brep = imports.put(b"a stand-in for an import's BREP blob")
    assert imports.has(brep)
    assert brep not in _all(hosted)
    r = DS.sweep(_connect(hosted), _blobs(hosted), grace_days=0, apply=True)
    assert brep not in {k for k, _ in r["manifests"] + r["meshes"]}
    assert imports.has(brep)
    with pytest.raises(ValueError):                          # the sweep refuses a store that is not display/
        DS.sweep(_connect(hosted), imports, grace_days=0)


def test_the_command_prints_counts_and_applies(hosted):
    _after_one_edit(hosted)
    env = {"FS_S3_KEY": hosted.s3.access_key, "FS_S3_SECRET": hosted.s3.secret_key, "PATH": "/usr/bin:/bin"}
    cmd = [sys.executable, "-m", "freeshape.hosted.display", "sweep", "--grace-days", "0",
           "--db", hosted.dsn, "--blobs", f"{hosted.s3.url}/{hosted.s3.bucket}"]
    import os
    env = dict(os.environ, **env)
    dry = subprocess.run(cmd, env=env, capture_output=True, text=True)
    assert dry.returncode == 0, dry.stderr
    assert "would delete 1 manifest(s)" in dry.stdout and "would delete 1 mesh(es)" in dry.stdout
    done = subprocess.run(cmd + ["--apply"], env=env, capture_output=True, text=True)
    assert done.returncode == 0 and "deleted 1 manifest(s)" in done.stdout, done.stderr
