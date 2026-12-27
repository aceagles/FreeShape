"""I6.4: `python -m freeshape hosted import` (freeshape/hosted/cli.py).

A registry holding the Bracket and a Project deriving it imports both (sources first): two `imported` lines, exit
0, and the Project's link names the Bracket's hosted id. A registry entry whose folder is gone makes the command
exit 1 naming it, and the other Documents are still imported. Runs against a throwaway Postgres and SeaweedFS."""
import json
import shutil
import uuid

import pytest

from freeshape import doc_folder as DF
from freeshape import doc_registry as R
from freeshape import gitstore as G
from freeshape.hosted import cli, db
from test_hosted_import import FILE, TAB, _make_bracket, _hashes  # noqa: F401

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")


@pytest.fixture
def world(pg_dsn, s3_endpoint, tmp_path, monkeypatch):
    monkeypatch.setenv("FS_S3_KEY", s3_endpoint.access_key)
    monkeypatch.setenv("FS_S3_SECRET", s3_endpoint.secret_key)
    bracket = tmp_path / "Bracket"
    _make_bracket(str(bracket))
    with open(bracket / "document.json") as fh:
        bracket_id = json.load(fh)["id"]
    reg = R.DocRegistry(str(tmp_path / "documents.json"))
    reg.register_created(bracket_id, str(bracket))
    proj = DF.FolderDocument.create(str(tmp_path / "Project"), name="Project", registry=reg)
    use = proj.add_tab("studio", "Use")
    f = use.doc.make_feature("derived")
    f["params"].update(source={"kind": "studio", "tab": TAB, "part": "p", "studio_name": "bracket",
                               "document": bracket_id, "version": "v1"}, parts=[], sketches=[], connectors=[])
    use.doc.add_feature(f)
    proj.save()
    G.commit_all(proj.path, "derive the bracket")
    reg.register_created(proj.id, proj.path)
    args = ["import", "--owner", "Owner@Example.test", "--db", pg_dsn,
            "--blobs", f"{s3_endpoint.url}/{s3_endpoint.bucket}"]
    return dict(args=args, reg=str(tmp_path / "documents.json"), bracket_id=bracket_id, proj=proj, pg=pg_dsn,
                tmp=tmp_path)


def _sql(dsn, query, args=()):
    with db.connect(dsn) as conn:
        return conn.execute(query, args).fetchall()


def test_a_registry_imports_both_documents_sources_first_and_the_link_names_the_hosted_bracket(world, capsys):
    code = cli.main(world["args"] + ["--registry", world["reg"]])
    out = capsys.readouterr().out
    lines = [l for l in out.splitlines() if l.startswith("imported ")]
    assert code == 0 and len(lines) == 2, out
    assert lines[0].startswith("imported Bracket ") and lines[1].startswith("imported Project ")
    ids = {l.split()[1]: l.split("id=")[1].split()[0] for l in lines}
    bracket_hosted = ids["Bracket"]
    (tabs,), = _sql(world["pg"], "SELECT m.tabs FROM workspace w JOIN microversion m ON m.id = w.head "
                    "WHERE w.document = %s AND w.name = 'main'", (uuid.UUID(ids["Project"]),))
    (tab_id,) = tabs
    (data,), = _sql(world["pg"], "SELECT data FROM tab_content WHERE hash = %s", (tabs[tab_id],))
    feature = next(f for f in json.loads(data)["features"] if f["type"] == "derived")
    assert feature["params"]["source"]["document"] == bracket_hosted != world["bracket_id"]
    (owners,) = _sql(world["pg"], "SELECT count(DISTINCT p.email) FROM document d JOIN person p ON p.id = d.owner")[0:1]
    assert owners[0] == 1
    assert _sql(world["pg"], "SELECT email FROM person") == [("owner@example.test",)]


def test_a_missing_folder_exits_1_naming_it_and_the_others_are_still_imported(world, capsys):
    shutil.rmtree(world["tmp"] / "Bracket")
    code = cli.main(world["args"] + ["--registry", world["reg"]])
    cap = capsys.readouterr()
    assert code == 1
    assert "Bracket" in cap.err and str(world["tmp"] / "Bracket") in cap.err
    assert [l for l in cap.out.splitlines() if l.startswith("imported ")][0].startswith("imported Project ")
    assert "not imported" in cap.out                 # the Project's link to the missing Bracket is a warning


def test_one_folder_imports_one_document(world, capsys):
    code = cli.main(world["args"] + [str(world["tmp"] / "Bracket")])
    out = capsys.readouterr().out
    assert code == 0 and out.startswith("imported Bracket id=") and "versions=1 workspaces=2" in out


def test_main_dispatches_hosted_without_qt(world, monkeypatch, capsys):
    import sys
    from freeshape import __main__ as M
    monkeypatch.setattr(sys, "argv", ["freeshape", "hosted", *world["args"], str(world["tmp"] / "Bracket")])
    with pytest.raises(SystemExit) as e:
        M.main()
    assert e.value.code == 0
