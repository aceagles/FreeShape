"""F42: `freeshape serve` over a Documents root keeps one engine worker warm (`warm_worker`), so opening a Document
does not wait for a process to start and import OCP. Each test makes its own root, registry and server, so it
passes alone."""
import os

import pytest
from test_serve_open_timing import BRACKET, _Root

from freeshape import serve as SV
from freeshape.engine import process as P
from freeshape.engine import wire
from freeshape.engine import worker as W
from freeshape.session import DocumentSession

EDIT = {"op": "set_param", "feature": "F5", "key": "diameter", "value": 7.0}


@pytest.fixture
def root(tmp_path):
    made = []
    P.SPARES.clear()

    def make(**kw):
        r = _Root(tmp_path, **kw)
        made.append(r)
        return r
    try:
        yield make
    finally:
        for r in made:
            r.close()


def _spare_pids():
    """The process id of every warm spare (asking each one, so it has started when this returns)."""
    return [pool.submit(W.probe).result(120)[0] for pool in list(P.SPARES._ready)]


def _alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _gone(pid, seconds=10.0):
    import time
    end = time.monotonic() + seconds
    while _alive(pid) and time.monotonic() < end:
        time.sleep(0.05)
    return not _alive(pid)


def _wait_for(check, seconds=30.0):
    import time
    end = time.monotonic() + seconds
    while not check() and time.monotonic() < end:
        time.sleep(0.05)
    return bool(check())


def _copy(tmp_path):
    import shutil
    return shutil.copytree(BRACKET, str(tmp_path / "Bracket copy"))


def _open(r, doc):
    h, reply = r.ok("POST", f"/documents/{doc}/open")
    tab = reply["tabs"][0]["id"]
    assert r.server.wait_loaded(doc)             # I3.2: the tab's worker starts in the background load
    return tab, r.server.docs[doc].session.pids()[tab]


def test_the_server_starts_a_warm_worker_and_the_first_open_takes_it(root):
    r = root(warm_worker=True)
    doc = r.add(BRACKET, "Bracket")
    assert _wait_for(lambda: P.SPARES._ready)                    # started with the server, before any request
    spares = _spare_pids()
    assert len(spares) == 1
    _tab, pid = _open(r, doc)
    assert pid == spares[0]                                      # the tab was loaded in the worker that was waiting
    assert _spare_pids() not in ([], [pid])                      # and the next one is on its way


def test_closing_a_document_keeps_one_spare_and_the_next_open_reuses_it(root):
    r = root(warm_worker=True)
    doc = r.add(BRACKET, "Bracket")
    _tab, first = _open(r, doc)
    assert r.ok("POST", f"/documents/{doc}/close")[1] == {"closed": True}
    assert _gone(first)                                          # the Document's own worker ended with it
    spares = _spare_pids()
    assert len(spares) == 1 and _alive(spares[0])                # one worker stays, no pool of them
    _tab, second = _open(r, doc)
    assert second == spares[0] and second != first


def test_an_open_after_the_file_changed_on_disk_builds_the_new_file(root):
    r = root(warm_worker=True)
    doc = r.add(BRACKET, "Bracket")
    tab, _pid = _open(r, doc)
    before = wire.from_wire(r.ok("GET", f"/documents/{doc}/tabs/{tab}/outputs")[1])
    r.ok("POST", f"/documents/{doc}/close")
    spares = _spare_pids()
    with DocumentSession(os.path.join(r.root, "Bracket"), spares=0) as other:     # another program edits and saves it
        other.submit_edit(tab, EDIT)
        other.save()
    P.warm_spare()                                               # (that session's close ended the spare: start one again)
    tab, _pid = _open(r, doc)
    after = wire.from_wire(r.ok("GET", f"/documents/{doc}/tabs/{tab}/outputs")[1])
    assert after.parts[0].hash != before.parts[0].hash           # nothing of the first build was kept
    assert spares and len(_spare_pids()) == 1


def test_without_warm_worker_nothing_is_started_and_a_close_leaves_no_worker(root):
    r = root()
    doc = r.add(BRACKET, "Bracket")
    r.ok("GET", "/documents")
    r.server.pool.submit(lambda: None).result(30)
    assert P.SPARES._ready == []
    _tab, pid = _open(r, doc)
    r.ok("POST", f"/documents/{doc}/close")
    assert _gone(pid) and P.SPARES._ready == []


def test_stopping_the_server_ends_the_warm_worker(root):
    r = root(warm_worker=True)
    doc = r.add(BRACKET, "Bracket")
    _open(r, doc)
    r.ok("POST", f"/documents/{doc}/close")
    spares = _spare_pids()
    assert len(spares) == 1
    SV.close_all(r.server, None)
    assert P.SPARES._ready == [] and _gone(spares[0])


def test_a_single_document_server_ignores_warm_worker(tmp_path):
    P.SPARES.clear()
    session = DocumentSession(_copy(tmp_path), spares=0)
    server = SV.make_server(session, 0, warm_worker=True)
    try:
        assert server.warm_worker is False
    finally:
        SV.close_all(server, session)
        P.SPARES.clear()


def test_session_close_ends_the_spare_unless_it_is_told_to_keep_it(tmp_path):
    P.SPARES.clear()
    folder = _copy(tmp_path)
    try:
        s = DocumentSession(folder)
        s.close(keep_spares=True)
        spares = _spare_pids()
        assert len(spares) == 1 and _alive(spares[0])
        s2 = DocumentSession(folder)
        assert list(s2.pids().values()) == spares                # the kept worker serves the next session
        s2.close()
        assert P.SPARES._ready == [] and _gone(spares[0])
    finally:
        P.SPARES.clear()


def test_the_command_has_a_switch_to_turn_the_warm_worker_off(tmp_path, monkeypatch, capsys):
    seen = {}

    def fake_make_server(*a, **kw):
        seen.update(kw)
        raise OSError("stop here")
    monkeypatch.setattr(SV, "make_server", fake_make_server)
    root_dir = tmp_path / "Documents"
    root_dir.mkdir()
    args = [str(root_dir), "--port", "0", "--data-dir", str(tmp_path / "data")]
    assert SV.main(args) == 1 and seen["warm_worker"] is True
    assert SV.main(args + ["--no-warm-worker"]) == 1 and seen["warm_worker"] is False
    capsys.readouterr()
