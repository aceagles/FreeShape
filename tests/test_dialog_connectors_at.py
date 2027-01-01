"""The upstream 3.4 sync meets hosted I5.8. A Revolve's axis (and any choice made from the model) lists the Mate
connectors made before the feature (DocumentSession._connectors_before, from the 3.4 sync). Under `serve --hosted` a new
feature goes in at the person's own rollback bar (`at`), so the list must come from the model before that bar, as the
hole sketches, mate owners and derived context already do. Folder mode (no `at`) calls the engine as before."""
from types import SimpleNamespace

from freeshape import dialog_schema as DSC
from freeshape.session import DocumentSession


class _Engine:
    """A stand-in engine whose base model holds one Mate connector, except before index 1, where there is none."""

    def __init__(self):
        self.calls = []

    def base_outputs(self, tab, fid, **kw):
        self.calls.append((tab, fid, kw))
        at = kw.get("at")
        connectors = [] if at is not None and at < 1 else [SimpleNamespace(id="F1", name="Connector 1")]
        return SimpleNamespace(connectors=connectors)


def _session():
    s = object.__new__(DocumentSession)     # only the engine is read; no store, no workers
    s._eng = _Engine()
    return s


def test_revolve_has_a_choice_made_from_the_model():
    rows = DSC._schema_for("revolve", {})
    assert any(callable(r.get("options")) for r in rows)


def test_folder_mode_asks_the_engine_without_an_index():
    s = _session()
    got = s._connectors_before("T1", None, {"type": "revolve", "params": {}})
    assert got == [("F1", "Connector 1")]
    assert s._eng.calls == [("T1", None, {})]


def test_a_new_feature_at_a_persons_bar_lists_the_connectors_before_that_bar():
    s = _session()
    assert s._connectors_before("T1", None, {"type": "revolve", "params": {}}, at=0) == []
    assert s._connectors_before("T1", None, {"type": "revolve", "params": {}}, at=3) == [("F1", "Connector 1")]
    assert [c[2] for c in s._eng.calls] == [{"at": 0}, {"at": 3}]


def test_a_type_with_no_model_choice_does_not_read_the_model():
    s = _session()
    assert s._connectors_before("T1", None, {"type": "extrude", "params": {}}, at=2) is None
    assert s._eng.calls == []
