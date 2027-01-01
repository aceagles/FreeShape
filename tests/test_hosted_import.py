"""I6.3: import a git-folder Document into the hosted store with its history (freeshape/hosted/importer.py).

The test makes a copy of the Bracket example as a git folder: commit c1 tagged v1, then main deepens Extrude 1 to 13
(c3) and branch b deepens it to 20 (c2); c1 is shared by both. Imported, it has Versions [v1] and Workspaces
[main, b], each head building the same parts as the folder at that branch. A Project deriving the Bracket at v1,
imported after it with the same id_map, links to the Bracket's hosted id and rebuilds; imported alone, its report
names the missing Bracket. Runs against a throwaway Postgres and SeaweedFS (tests/hosted_fixtures.py)."""
import functools
import json
import os
import shutil
import uuid

import pytest

from freeshape import doc_folder as DF
from freeshape import doc_registry as R
from freeshape import gitstore as G
from freeshape import kernel as K
from freeshape.engine import process as P
from freeshape.hosted import db
from freeshape.hosted.blobs import ObjectBlobStore
from freeshape.hosted.importer import import_folder
from freeshape.hosted.resolver import HostedResolver
from freeshape.hosted.store_pg import PostgresStore, content_hash
from freeshape.session import DocumentSession

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BRACKET = os.path.join(ROOT, "examples", "documents", "bracket")
TAB, FILE = "T1", "bracket.fshape"

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")


def _set_depth(folder, depth):
    path = os.path.join(folder, FILE)
    with open(path) as fh:
        data = json.load(fh)
    next(f for f in data["features"] if f["id"] == "F2")["params"]["depth"] = depth
    with open(path, "w") as fh:
        json.dump(data, fh, indent=1)


def _make_bracket(folder):
    """The Bracket as a git folder: {name: commit} for c1 (tag v1, shared), c2 (branch b) and c3 (main)."""
    shutil.copytree(BRACKET, folder)
    G.init_repo(folder)
    c1 = G.commit_all(folder, "the bracket")
    G.tag(folder, "v1", "first")
    G.create_branch(folder, "b", c1)
    _set_depth(folder, 13)
    c3 = G.commit_all(folder, "main: extrude to 13")
    G.switch_branch(folder, "b")
    _set_depth(folder, 20)
    c2 = G.commit_all(folder, "b: extrude to 20\n\nA longer body line.")
    G.switch_branch(folder, "main")
    return {"c1": c1, "c2": c2, "c3": c3}


@pytest.fixture
def env(pg_dsn, s3_endpoint, tmp_path):
    with db.connect(pg_dsn) as conn:
        db.migrate(conn)
        person = uuid.uuid4()
        conn.execute("INSERT INTO person (id, email, name) VALUES (%s, %s, %s)",
                     (person, "owner@example.test", "Owner"))
        conn.commit()
    e = s3_endpoint
    blobs = ObjectBlobStore(e.url, e.bucket, e.access_key, e.secret_key)
    connect = functools.partial(db.connect, pg_dsn)
    sessions, stores, at = [], [], {}

    class Env:
        def sql(self, query, args=()):
            with connect() as conn:
                return conn.execute(query, args).fetchall()

        def import_(self, folder, id_map):
            return import_folder(str(folder), person, connect, blobs, id_map)

        def _session(self, store, **kw):
            s = DocumentSession(store, spares=0, **kw)
            sessions.append(s)
            return s

        def hosted(self, doc_id, workspace="main", sources=None):
            store = PostgresStore(connect, blobs, doc_id, workspace)
            stores.append(store)
            return self._session(store, sources=sources)

        def folder_at(self, folder, commit):
            """A session on a scratch copy of `folder`'s files at `commit` (one per commit)."""
            if commit in at:
                return at[commit]
            dest = tmp_path / f"at-{commit[:10]}"
            dest.mkdir()
            G.read_tree(str(folder), commit, str(dest))
            for name in os.listdir(dest):
                os.chmod(dest / name, 0o644)
            at[commit] = self._session(str(dest))
            return at[commit]

        def resolver(self):
            return HostedResolver(connect, blobs)

    env = Env()
    env.person, env.tmp = person, tmp_path
    env.bracket = tmp_path / "Bracket"
    env.commits = _make_bracket(str(env.bracket))
    with open(env.bracket / "document.json") as fh:
        env.bracket_id = json.load(fh)["id"]
    P.SPARES.clear()
    yield env
    for s in sessions:
        s.close()
    P.SPARES.clear()
    for s in stores:
        s.close()


def _hashes(session):
    return {p.id: p.hash for p in session.outputs(TAB).parts}


def _volume(part):
    return K.volume(K.shape_from_brep(part.brep))


def test_tags_and_branches_import_as_versions_and_workspaces_with_the_folders_parts(env):
    report = env.import_(env.bracket, {})
    assert report.versions == ["v1"] and list(report.workspaces) == ["main", "b"]
    doc = uuid.UUID(report.document_id)
    assert [r[0] for r in env.sql("SELECT name FROM version WHERE document = %s", (doc,))] == ["v1"]
    assert sorted(r[0] for r in env.sql("SELECT name FROM workspace WHERE document = %s", (doc,))) == ["b", "main"]
    assert env.sql("SELECT name, owner FROM document WHERE id = %s", (doc,)) == [("Bracket", env.person)]
    heads = {"main": env.commits["c3"], "b": env.commits["c2"]}
    seen = {}
    for ws, commit in heads.items():
        hosted = _hashes(env.hosted(report.document_id, ws))
        folder = _hashes(env.folder_at(env.bracket, commit))
        assert hosted == folder and hosted, ws
        seen[ws] = hosted
    assert seen["main"] != seen["b"]                     # the two heads really are different models


def test_each_microversion_is_authored_by_import_with_its_commit_message_and_shared_commits_once(env):
    with open(env.bracket / FILE, "a") as fh:            # uncommitted: an edit and a new file
        fh.write("\n")
    (env.bracket / "notes.txt").write_text("not committed")
    report = env.import_(env.bracket, {})
    doc = uuid.UUID(report.document_id)
    assert env.sql("SELECT DISTINCT kind FROM microversion WHERE document = %s", (doc,)) == [("import",)]
    rows = env.sql("SELECT id, person, summary, ops, parents, tabs FROM microversion WHERE document = %s", (doc,))
    assert len(rows) == 3                                # c1, c2, c3: c1 is shared by main and b, imported once
    by_commit = {r[3][0]["commit"]: r for r in rows}
    assert set(by_commit) == set(env.commits.values())
    messages = {"c1": "the bracket", "c2": "b: extrude to 20\n\nA longer body line.", "c3": "main: extrude to 13"}
    for name, commit in env.commits.items():
        mv, person, summary, ops, parents, tabs = by_commit[commit]
        assert person is None and summary == messages[name] and ops == [{"op": "import", "commit": commit}]
        assert report.microversions[commit] == str(mv)
    c1 = by_commit[env.commits["c1"]][0]
    assert by_commit[env.commits["c1"]][4] == []
    assert by_commit[env.commits["c2"]][4] == [c1] and by_commit[env.commits["c3"]][4] == [c1]
    assert env.sql("SELECT microversion FROM version WHERE document = %s", (doc,)) == [(c1,)]
    # the uncommitted changes are listed and left out: main's head holds the committed tab bytes
    assert report.uncommitted == sorted([FILE, "notes.txt"])
    committed = G.read_file_at(str(env.bracket), env.commits["c3"], FILE)
    assert by_commit[env.commits["c3"]][5] == {TAB: content_hash(committed)}


def _make_project(env):
    """A folder Document whose Part Studio Use derives the Bracket's part at v1 (the Bracket is not registered: the
    folder Document saves the link, red, as it stands)."""
    reg = R.DocRegistry(str(env.tmp / "data" / "documents.json"))
    proj = DF.FolderDocument.create(str(env.tmp / "Project"), name="Project", registry=reg)
    use = proj.add_tab("studio", "Use")
    pid = next(iter(_hashes(env.folder_at(env.bracket, env.commits["c1"]))))
    f = use.doc.make_feature("derived")
    f["params"].update(source={"kind": "studio", "tab": TAB, "part": pid, "studio_name": "bracket",
                               "document": env.bracket_id, "version": "v1"},
                       parts=[pid], sketches=[], connectors=[])
    use.doc.add_feature(f)
    proj.save()
    G.commit_all(proj.path, "derive the bracket")
    return proj, use.id


def _stored_source(env, doc_id, tab):
    (tabs, _), = env.sql("SELECT m.tabs, m.manifest_hash FROM workspace w JOIN microversion m ON m.id = w.head "
                         "WHERE w.document = %s AND w.name = 'main'", (uuid.UUID(doc_id),))
    (data,), = env.sql("SELECT data FROM tab_content WHERE hash = %s", (tabs[tab],))
    feature = next(f for f in json.loads(data)["features"] if f["type"] == "derived")
    return feature["params"]["source"]


def test_a_deriving_document_imported_after_the_bracket_links_to_its_hosted_id_and_rebuilds(env):
    proj, tab = _make_project(env)
    id_map = {}
    bracket = env.import_(env.bracket, id_map)
    assert id_map == {env.bracket_id: bracket.document_id}
    report = env.import_(proj.path, id_map)
    assert report.missing_links == [] and id_map[proj.id] == report.document_id
    assert _stored_source(env, report.document_id, tab)["document"] == bracket.document_id
    v1 = env.folder_at(env.bracket, env.commits["c1"]).outputs(TAB).parts
    head = env.folder_at(env.bracket, env.commits["c3"]).outputs(TAB).parts
    out = env.hosted(report.document_id, sources=env.resolver()).outputs(tab)
    assert all(f.error is None for f in out.features if f.type == "derived"), [f.error for f in out.features]
    (part,) = out.parts
    assert _volume(part) == pytest.approx(_volume(v1[0]), rel=1e-9)
    assert abs(_volume(part) - _volume(head[0])) > 1      # pinned at v1, not main's head


def test_a_deriving_document_imported_alone_lists_the_missing_target_and_keeps_its_link(env):
    proj, tab = _make_project(env)
    report = env.import_(proj.path, {})
    assert report.missing_links == [{"document": env.bracket_id, "tab": tab, "version": "v1"}]
    assert _stored_source(env, report.document_id, tab)["document"] == env.bracket_id
