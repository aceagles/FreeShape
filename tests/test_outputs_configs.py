"""I1.5: a Part Studio's outputs carry its configuration table (rows as stored, their names, the active index).
A payload recorded before the fields decodes with empty rows and index 0."""
import json
import struct

from conftest import TOP, add, rect_lines, region_refs, sketch_feature
from freeshape.document import Document
from freeshape.engine import InProcessEngine, StudioOutputs
from freeshape.engine import wire

ROWS = [{"name": "Short", "vars": {"len": "10"}, "suppress": []},
        {"name": "Long", "vars": {"len": "20"}, "suppress": ["F9"]}]


def _studio(tmp_path):
    doc = Document()
    add(doc, "variable", name="len", expr="40")
    sid = sketch_feature(doc, lambda s: rect_lines(s, 0, 0, 20, 10), TOP)
    add(doc, "extrude", regions=region_refs(doc, sid), depth="#len", op="new")
    path = str(tmp_path / "s.fshape")
    doc.save(path)
    return path


def test_outputs_report_the_rows_names_and_active_index(tmp_path):
    e = InProcessEngine()
    try:
        tab = e.open_tab(_studio(tmp_path))
        out = e.outputs(tab)
        assert (out.configs, out.config_names, out.active_config) == ([], [], 0)
        e.submit_edit(tab, {"op": "set_configs", "rows": ROWS, "active": 0})
        out = e.outputs(tab)
        assert out.config_names == ["Short", "Long"]
        assert [r["vars"] for r in out.configs] == [{"len": "10"}, {"len": "20"}]
        assert [r["suppress"] for r in out.configs] == [[], ["F9"]]
        assert out.active_config == 0
        e.submit_edit(tab, {"op": "set_active_config", "config": "Long"})
        out = e.outputs(tab)
        assert out.active_config == 1 and out.configs[1]["name"] == "Long"
        back = wire.from_wire(wire.to_wire(out))
        assert (back.configs, back.config_names, back.active_config) == (out.configs, out.config_names, 1)
    finally:
        e.close()


def test_a_payload_recorded_before_the_fields_decodes_with_defaults():
    new = StudioOutputs(tab="T1", kind="studio", name="S", revision=1, errors={}, consumes=(),
                        configs=list(ROWS), config_names=["Short", "Long"], active_config=1)
    payload = wire.to_wire(new)
    (hlen,) = struct.unpack_from("<I", payload, 4)
    header = json.loads(payload[8:8 + hlen])
    start = 8 + hlen + (-(8 + hlen) % 8)
    for k in ("configs", "config_names", "active_config"):
        del header["root"]["f"][k]                       # as an older engine wrote it
    text = json.dumps(header).encode()
    text += b" " * (-(8 + len(text)) % 8)
    back = wire.from_wire(wire.MAGIC + struct.pack("<I", len(text)) + text + payload[start:])
    assert (back.configs, back.config_names, back.active_config) == ([], [], 0)
