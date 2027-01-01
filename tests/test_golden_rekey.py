"""I1.4 renamed the part-id keys in tests/golden/ (scripts/rekey_goldens.py) without touching a value.
Check that: each golden file at the base commit, with tests/golden/rekey_map.json applied, equals the
committed file apart from `_meta` -- every value identical, no base key lost. Entries added since the base are allowed.

The one difference let through is the named exception table of scripts/smoke/s0_goldens.py (NAMED_EXCEPTIONS:
upstream #111 reworded one chamfer error message; owner's decision 2026-12-24). That script is the other frozen
check, and both use the same table through with_named_exceptions."""
import copy
import json
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts", "smoke"))

from s0_goldens import NAMED_EXCEPTIONS, with_named_exceptions  # noqa: E402

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
GOLDEN_DIR = os.path.join(ROOT, "tests", "golden")


def _git(*args):
    return subprocess.run(["git", "-C", ROOT, *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def _base_ref():
    for ref in ("harness-base", "origin/master"):
        if _git("rev-parse", "--verify", "--quiet", ref).returncode == 0:
            return ref
    pytest.fail("cannot find the base commit: neither 'harness-base' nor 'origin/master' resolves in this "
                "repo, so the golden files cannot be read at their base version (run with git available "
                "and one of those refs present)")


def _rename(x, table):
    if isinstance(x, dict):
        return {table.get(k, k): _rename(v, table) for k, v in x.items()}
    if isinstance(x, list):
        return [_rename(v, table) for v in x]
    return x


def _base_files(ref):
    out = _git("ls-tree", "--name-only", ref, "tests/golden/")
    assert out.returncode == 0, out.stderr
    return sorted(os.path.basename(p) for p in out.stdout.split() if p.endswith(".json"))


def _differences(name, base, current, rekey):
    """What is wrong with golden file `name` (`current`, parsed) against its `base` version: a list of
    messages, empty when every base entry is still there and equal after the rekey map and the named
    exceptions. Also the set of rekey-map entries used. Entries added since the base are allowed."""
    group = name[:-len(".json")]
    expected, seen = {}, set()
    got = {k: v for k, v in current.items() if k != "_meta"}
    for key, value in base.items():
        if key == "_meta":
            continue
        table = rekey.get(f"{group}/{key}", {})
        if table:
            seen.add(f"{group}/{key}")
        expected[key], _used = with_named_exceptions(name, key, _rename(value, table), got.get(key))
    lost = sorted(set(expected) - set(got))
    if lost:
        return [f"{name}: base entries lost: {lost}"], seen
    return [f"{name}/{key}: differs from the base after applying the rekey map"
            for key in expected if got[key] != expected[key]], seen


def test_rekeyed_goldens_equal_base_apart_from_part_id_keys():
    ref = _base_ref()
    with open(os.path.join(GOLDEN_DIR, "rekey_map.json")) as fh:
        rekey = json.load(fh)
    names = _base_files(ref)
    assert "features.json" in names
    seen_entries = set()
    for name in names:
        if name == "rekey_map.json":
            continue
        shown = _git("show", f"{ref}:tests/golden/{name}")
        assert shown.returncode == 0, f"git show {ref}:tests/golden/{name} failed: {shown.stderr}"
        base = json.loads(shown.stdout)
        with open(os.path.join(GOLDEN_DIR, name)) as fh:
            current = json.load(fh)
        problems, seen = _differences(name, base, current, rekey)
        seen_entries |= seen
        assert not problems, "; ".join(problems)
    assert seen_entries == {e for e in rekey if e.split("/")[0] + ".json" in names}, \
        "rekey_map.json names entries that are not in the base goldens"


def test_no_old_style_part_id_keys_remain():
    for name in sorted(os.listdir(GOLDEN_DIR)):
        if name == "rekey_map.json" or not name.endswith(".json"):
            continue
        with open(os.path.join(GOLDEN_DIR, name)) as fh:
            text = fh.read()
        import re
        assert not re.search(r'"F\d+:\d+', text), name


# --- the named exception is narrow (no git needed: made-up base and current files) -------------------------

_FILE, _ENTRY, _FIELD = "toponaming.json", "chamfer_suppressed_boss", "errors"
_OLD, _NEW = NAMED_EXCEPTIONS[(_FILE, _ENTRY, _FIELD)]
_SOLID = {"F2:1": {"volume": 7999.999999999998, "faces": 6}}
_REKEY = {"toponaming/chamfer_suppressed_boss": {"F2:1": "F2/1"}, "toponaming/fillet_suppressed_boss": {"F2:1": "F2/1"}}


def _base():
    return {"_meta": {"cadquery-ocp": "7.9.3.1.1"},
            _ENTRY: {"outcome": "error", "after": copy.deepcopy(_SOLID), "errors": list(_OLD)},
            "fillet_suppressed_boss": {"outcome": "error", "after": copy.deepcopy(_SOLID), "errors": list(_OLD)}}


def _current():
    out = _rename(_base(), {"F2:1": "F2/1"})
    out[_ENTRY]["errors"] = list(_NEW)
    return out


def _problems(current, name=_FILE, base=None):
    return _differences(name, base or _base(), current, _REKEY)[0]


def test_the_reworded_chamfer_message_is_let_through():
    assert _problems(_current()) == []
    assert _problems(_rename(_base(), {"F2:1": "F2/1"})) == []          # and the base wording still passes


def test_a_different_message_for_that_scenario_still_fails():
    for errors in (["Missing edge references"], [_NEW[0] + "."], [_NEW[0].replace("\u2014", "-")],
                   [_NEW[0], "Another error"], [], _NEW[0]):
        current = _current()
        current[_ENTRY]["errors"] = errors
        assert _problems(current) == [f"{_FILE}/{_ENTRY}: differs from the base after applying the rekey map"], errors


def test_the_same_rewording_on_another_scenario_or_file_still_fails():
    current = _current()
    current["fillet_suppressed_boss"]["errors"] = list(_NEW)
    assert _problems(current) == [f"{_FILE}/fillet_suppressed_boss: differs from the base after applying the rekey map"]
    rekey_named = {k.replace("toponaming/", "scenarios_naming/"): v for k, v in _REKEY.items()}
    assert _differences("scenarios_naming.json", _base(), _current(), rekey_named)[0] == \
        [f"scenarios_naming.json/{_ENTRY}: differs from the base after applying the rekey map"]


def test_anything_else_changed_in_that_scenario_still_fails():
    for change in (lambda e: e.update(outcome="resolved"), lambda e: e["after"]["F2/1"].update(faces=7),
                   lambda e: e.pop("after")):
        current = _current()
        change(current[_ENTRY])
        assert _problems(current) == [f"{_FILE}/{_ENTRY}: differs from the base after applying the rekey map"]


def test_the_exception_needs_the_old_text_at_the_base():
    base = _base()
    base[_ENTRY]["errors"] = ["Some other base message"]
    assert _problems(_current(), base=base) == [f"{_FILE}/{_ENTRY}: differs from the base after applying the rekey map"]
