"""The browser client's decoder (web/src/wire/decode.ts) reads what wire.py writes (FS-78): the fixtures its Vitest
tests decode are written by the real writer, and the tags fixture holds every tag wire.py knows.

The client lacked "share" and "ref" for five weeks after #74 added them, so every imported STEP whose solids named
their elements alike left the viewport blank. Nothing compared the two sides. Now a new tag in wire.py fails
`test_the_tags_fixture_holds_every_tag_wire_py_knows` until web/fixtures/make_tags_fixture.py sends one, the
regenerated tags.fsw then reaches the Vitest test, and that fails until decode.ts reads the tag."""
import importlib.util
import inspect
import os
import re
import sys

import pytest

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, ROOT)

from freeshape.engine import wire  # noqa: E402

FIXTURES = os.path.join(ROOT, "web", "fixtures")


def _maker(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(FIXTURES, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _committed(mod):
    with open(mod.FSW, "rb") as fh:
        data = fh.read()
    with open(mod.EXPECTED) as fh:
        return data, fh.read()


def _text(expected):
    import json
    return json.dumps(expected, indent=1, sort_keys=True) + "\n"


def _reader_tags():
    """Every tag `from_wire` reads: the `tag == "..."` branches of _Reader.tagged."""
    return set(re.findall(r'tag == "(\w+)"', inspect.getsource(wire._Reader.tagged)))


def _writer_tags():
    """Every tag `to_wire` writes: the `"$": "..."` literals of _Writer (both arms of an inline `a if .. else b`)."""
    found = re.findall(r'"\$": "(\w+)"(?: if [^,}]*? else "(\w+)")?', inspect.getsource(wire._Writer))
    return {t for pair in found for t in pair if t}


def test_the_reader_and_the_writer_know_the_same_tags():
    assert _reader_tags() == _writer_tags()
    assert {"share", "ref", "dc", "ndarray", "set", "frozenset"} <= _writer_tags()     # the two scans find tags at all


def test_the_tags_fixture_holds_every_tag_wire_py_knows():
    mod = _maker("make_tags_fixture")
    data, expected = mod.build()
    sent = set(mod.count_tags(mod.header(data)["root"], {}))
    assert sent == _reader_tags() | _writer_tags(), (
        "wire.py and web/fixtures/make_tags_fixture.py sample() differ: add a value for the new tag to sample(), run "
        "the script, and teach web/src/wire/decode.ts to read the tag")
    assert set(expected["tags"]) == sent


def test_the_committed_tags_fixture_is_what_the_writer_gives_now():
    mod = _maker("make_tags_fixture")
    data, expected = mod.build()
    assert _committed(mod) == (data, _text(expected)), "run web/fixtures/make_tags_fixture.py and commit its files"


@pytest.mark.needs_occt8       # the committed files come from OCP 8.0, like the other web fixtures
def test_the_committed_two_boxes_fixture_is_what_an_import_gives_now_and_shares_its_names():
    mod = _maker("make_two_boxes_fixture")
    data, expected = mod.build()
    assert expected["one_names_dict"] and expected["share"] >= 1 and expected["ref"] >= 1
    assert _committed(mod) == (data, _text(expected)), "run web/fixtures/make_two_boxes_fixture.py and commit its files"
    back = wire.from_wire(data)
    assert len(back.parts) == 2 and back.parts[0].names is back.parts[1].names
