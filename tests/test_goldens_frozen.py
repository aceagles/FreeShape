"""The comparison behind scripts/smoke/s0_goldens.py (the frozen-goldens check every later gate relies
on): a value present at the base commit must still be there in tests/golden/, unchanged; added keys and
new golden files are fine."""
import copy
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts", "smoke"))

from s0_goldens import NAMED_EXCEPTIONS, compare_entries, compare_golden_data  # noqa: E402

BASE = {
    "_meta": {"cadquery-ocp": "7.9.3.1.1"},
    "part": {
        "F2:1": {"volume": 7000.0, "faces": 6},
        "F4:2": {"volume": 500.0, "faces": 6},
    },
}


def test_changed_value_is_reported():
    current = copy.deepcopy(BASE)
    current["part"]["F2:1"]["volume"] = 6999.0
    problems, compared = compare_golden_data(BASE, current)
    assert problems == ["/part/F2:1/volume"]
    assert compared == 4        # every leaf is still visited; the mismatch just also lands in problems


def test_added_key_passes():
    current = copy.deepcopy(BASE)
    current["part"]["F6:3"] = {"volume": 1.0, "faces": 4}
    current["part"]["F2:1"]["new_field"] = "whatever"
    problems, compared = compare_golden_data(BASE, current)
    assert problems == []
    assert compared == 4


def test_removed_key_fails():
    current = copy.deepcopy(BASE)
    del current["part"]["F4:2"]["faces"]
    problems, compared = compare_golden_data(BASE, current)
    assert problems == ["/part/F4:2/faces"]
    assert compared == 3


def test_meta_block_is_ignored():
    current = copy.deepcopy(BASE)
    current["_meta"] = {"cadquery-ocp": "8.0.1.1.0", "note": "different build"}
    problems, compared = compare_golden_data(BASE, current)
    assert problems == []
    assert compared == 4


def test_rekey_map_matches_a_renamed_part_id():
    current = {"part": {"P1": BASE["part"]["F2:1"], "P2": BASE["part"]["F4:2"]}}
    problems, compared = compare_golden_data(BASE, current, rekey_map={"F2:1": "P1", "F4:2": "P2"})
    assert problems == []
    assert compared == 4


def test_missing_whole_file_entry_is_reported():
    current = {"part": {}}
    problems, _ = compare_golden_data(BASE, current)
    assert problems == ["/part/F2:1", "/part/F4:2"]


# --- named exceptions (NAMED_EXCEPTIONS): one reworded message, and nothing wider ---------------------------
# tests/test_golden_rekey.py proves the same for the other frozen check, which shares the table.

OLD_TEXT = "Missing edge reference"
NEW_TEXT = "None of the edges picked can be found any more (the part has changed) \u2014 edit it and pick them again"
REKEY = {"toponaming/chamfer_suppressed_boss": {"F2:1": "F2/1"}, "toponaming/fillet_suppressed_boss": {"F2:1": "F2/1"}}


def _topo_base():
    entry = {"outcome": "error", "after": {"F2:1": {"volume": 7999.999999999998, "faces": 6}}, "errors": [OLD_TEXT]}
    return {"_meta": {"cadquery-ocp": "7.9.3.1.1"}, "chamfer_suppressed_boss": copy.deepcopy(entry),
            "fillet_suppressed_boss": copy.deepcopy(entry)}


def _topo_current(errors=(NEW_TEXT,)):
    out = _topo_base()
    for entry in ("chamfer_suppressed_boss", "fillet_suppressed_boss"):
        out[entry]["after"] = {"F2/1": out[entry]["after"]["F2:1"]}
    out["chamfer_suppressed_boss"]["errors"] = list(errors)
    return out


def test_the_exception_table_is_exactly_the_one_reworded_message():
    assert NAMED_EXCEPTIONS == {("toponaming.json", "chamfer_suppressed_boss", "errors"): ([OLD_TEXT], [NEW_TEXT])}
    assert "\u2014" in NEW_TEXT and NEW_TEXT.count("\u2014") == 1          # an em dash, not a hyphen


def test_named_exception_lets_the_reworded_message_through():
    problems, compared = compare_entries("toponaming.json", _topo_base(), _topo_current(), REKEY)
    assert problems == []
    assert compared == 8
    assert compare_entries("toponaming.json", _topo_base(), _topo_current([OLD_TEXT]), REKEY)[0] == []


def test_named_exception_refuses_a_third_wording():
    for errors in (["Missing edge references"], [NEW_TEXT + "."], [NEW_TEXT.replace("\u2014", "-")], [NEW_TEXT.lower()]):
        problems, _ = compare_entries("toponaming.json", _topo_base(), _topo_current(errors), REKEY)
        assert problems == ["/chamfer_suppressed_boss/errors[0]"], errors
    for errors in ([NEW_TEXT, "Another error"], []):                       # more or fewer messages
        problems, _ = compare_entries("toponaming.json", _topo_base(), _topo_current(errors), REKEY)
        assert problems == ["/chamfer_suppressed_boss/errors"], errors


def test_named_exception_does_not_reach_another_scenario_or_file():
    current = _topo_current()
    current["fillet_suppressed_boss"]["errors"] = [NEW_TEXT]
    assert compare_entries("toponaming.json", _topo_base(), current, REKEY)[0] == ["/fillet_suppressed_boss/errors[0]"]
    other = {k.replace("toponaming/", "scenarios_naming/"): v for k, v in REKEY.items()}
    assert compare_entries("scenarios_naming.json", _topo_base(), _topo_current(), other)[0] == \
        ["/chamfer_suppressed_boss/errors[0]"]


def test_named_exception_covers_only_the_errors_field():
    current = _topo_current()
    current["chamfer_suppressed_boss"]["outcome"] = "resolved"
    current["chamfer_suppressed_boss"]["after"]["F2/1"]["faces"] = 7
    problems, _ = compare_entries("toponaming.json", _topo_base(), current, REKEY)
    assert sorted(problems) == ["/chamfer_suppressed_boss/after/F2:1/faces", "/chamfer_suppressed_boss/outcome"]


def test_named_exception_needs_the_old_text_at_the_base():
    base = _topo_base()
    base["chamfer_suppressed_boss"]["errors"] = ["Some other base message"]
    assert compare_entries("toponaming.json", base, _topo_current(), REKEY)[0] == ["/chamfer_suppressed_boss/errors[0]"]


def test_importing_conftest_loads_no_qt_and_leaves_plugins_on():
    """The headless smokes import tests/conftest.py for its helpers and assert no Qt was loaded
    (scripts/smoke/s0_headless.py). Upstream's test-wide QSettings isolation is applied from pytest_configure
    for that reason, not at import."""
    import subprocess
    here = os.path.dirname(os.path.abspath(__file__))
    code = ("import os, sys; sys.path.insert(0, %r); import conftest; "
            "print('QT', sorted(m for m in sys.modules if m.split('.')[0] in ('PySide6', 'shiboken6'))); "
            "print('NO_PLUGINS', os.environ.get('FREESHAPE_NO_PLUGINS'))" % here)
    env = {k: v for k, v in os.environ.items() if k != "FREESHAPE_NO_PLUGINS"}
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, env=env)
    assert out.returncode == 0, out.stderr[-2000:]
    assert "QT []" in out.stdout, out.stdout[-500:]
    # nor does it switch plugins off: scripts/smoke/su1_upstream_v2.py installs one after importing conftest
    assert "NO_PLUGINS None" in out.stdout, out.stdout[-500:]
    assert os.environ.get("FREESHAPE_NO_PLUGINS") == "1"            # while under pytest they are off


def test_qsettings_are_isolated_while_tests_run():
    from PySide6 import QtCore
    import conftest
    s = QtCore.QSettings("FreeShape", "FreeShape")
    assert os.path.abspath(s.fileName()) == os.path.abspath(conftest._SETTINGS)
