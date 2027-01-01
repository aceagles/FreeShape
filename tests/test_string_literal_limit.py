"""pyside6-lupdate (tools/update_translations.py, tests/test_languages_148.py) dies with SIGSEGV on a Python string
literal longer than about 64 KiB: 65,000 characters parse, 66,000 crash (PySide6 6.12, measured 2027-01-01). serve.py's
module docstring grew to 91 KB on the hosted line and took the translation check down with it, so every literal in the
sources lupdate reads stays under the limit. Split a long description into several strings instead."""
import ast
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIMIT = 64_000      # characters; lupdate's crash starts between 65,000 and 66,000


def _long_literals(path):
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read(), path)
    return [(n.lineno, len(n.value)) for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and len(n.value) > LIMIT]


def test_no_string_literal_in_freeshape_is_too_long_for_lupdate():
    found = []
    for dirpath, _dirs, files in os.walk(os.path.join(ROOT, "freeshape")):
        for name in files:
            if name.endswith(".py"):
                path = os.path.join(dirpath, name)
                found += [(os.path.relpath(path, ROOT), line, n) for line, n in _long_literals(path)]
    assert not found, f"string literals over {LIMIT} characters (pyside6-lupdate crashes on them): {found}"
