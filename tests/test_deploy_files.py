"""The deploy files (I7.2): deploy/compose.yml, deploy/.env.example and Dockerfile.hosted.

PyYAML is not in the test image, so `parse_yaml` reads the small YAML subset compose.yml uses: block mappings and
lists, inline `[...]` lists, quoted and plain scalars, and comments. It raises on anything else.
"""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
COMPOSE = ROOT / "deploy" / "compose.yml"
ENV_EXAMPLE = ROOT / "deploy" / ".env.example"
DOCKERFILE = ROOT / "Dockerfile.hosted"
SECRET_WORDS = ("PASSWORD", "TOKEN", "SECRET", "KEY")


def _scalar(text):
    text = text.strip()
    if text.startswith("[") and text.endswith("]"):
        return [_scalar(p) for p in _split_flow(text[1:-1])]
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1]
    return text


def _split_flow(text):
    parts, depth, quote, cur = [], 0, None, ""
    for ch in text:
        if quote:
            quote = None if ch == quote else quote
        elif ch in "\"'":
            quote = ch
        elif ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(cur)
            cur = ""
            continue
        cur += ch
    if cur.strip():
        parts.append(cur)
    return parts


def _strip_comment(line):
    quote = None
    for i, ch in enumerate(line):
        if quote:
            quote = None if ch == quote else quote
        elif ch in "\"'":
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            return line[:i]
    return line


def parse_yaml(text):
    lines = []
    for raw in text.splitlines():
        line = _strip_comment(raw).rstrip()
        if line.strip():
            lines.append((len(line) - len(line.lstrip(" ")), line.strip()))
    pos = 0

    def block(indent):
        nonlocal pos
        if lines[pos][1].startswith("- "):
            out = []
            while pos < len(lines) and lines[pos][0] == indent and lines[pos][1].startswith("- "):
                out.append(_scalar(lines[pos][1][2:]))
                pos += 1
            return out
        out = {}
        while pos < len(lines) and lines[pos][0] == indent:
            m = re.match(r"([^:\s][^:]*):(?:\s+(.*))?$", lines[pos][1])
            assert m, f"unsupported YAML line: {lines[pos][1]!r}"
            key, value = m.group(1), m.group(2)
            pos += 1
            if value is None or value == "":
                if pos < len(lines) and lines[pos][0] > indent:
                    out[key] = block(lines[pos][0])
                else:
                    out[key] = None
            else:
                out[key] = _scalar(value)
        assert pos >= len(lines) or lines[pos][0] < indent, f"bad indent at {lines[pos][1]!r}"
        return out

    return block(lines[0][0])


@pytest.fixture(scope="module")
def compose():
    return parse_yaml(COMPOSE.read_text())


def test_parser_reads_the_subset():
    got = parse_yaml("a:\n  b: [x, \"y z\"]  # c\n  d:\n    - 1\n    - '2'\n  e:\n    f: g\n")
    assert got == {"a": {"b": ["x", "y z"], "d": ["1", "2"], "e": {"f": "g"}}}


def test_compose_has_the_services(compose):
    assert set(compose["services"]) == {"serve", "cloudflared", "oauth2-proxy", "postgres", "seaweedfs"}
    assert {"pgdata", "seaweed-data", "serve-data"} <= set(compose["volumes"])


def test_proxies_share_serves_network(compose):
    for name in ("cloudflared", "oauth2-proxy"):
        assert compose["services"][name]["network_mode"] == "service:serve", name


def test_oauth2_proxy_is_optional(compose):
    assert compose["services"]["oauth2-proxy"]["profiles"]
    assert "profiles" not in compose["services"]["cloudflared"]


def test_serve_publishes_no_port(compose):
    for name, svc in compose["services"].items():
        assert "ports" not in svc, f"{name} publishes a port"
    assert "ports" not in compose["services"]["serve"]


def test_serve_runs_hosted_with_the_config(compose):
    cmd = compose["services"]["serve"]["command"]
    for flag in ("--db", "--blobs", "--hosted-config", "--data-dir"):
        assert flag in cmd
    assert not any(a.startswith("--host") and a != "--hosted-config" for a in cmd), "serve must stay on loopback"


def test_no_secret_has_a_literal_value(compose):
    seen = 0
    for name, svc in compose["services"].items():
        env = svc.get("environment") or {}
        assert isinstance(env, dict), f"{name}: write environment as a mapping"
        for var, value in env.items():
            if any(w in var.upper() for w in SECRET_WORDS):
                seen += 1
                assert re.fullmatch(r"\$\{[A-Z0-9_]+\}", value or ""), f"{name}.{var} has a literal value"
    assert seen >= 8
    for name, svc in compose["services"].items():
        assert "env_file" not in svc or "example" not in str(svc["env_file"])
    # a password or key inside the command line or a URL would also be a literal secret
    text = COMPOSE.read_text()
    assert not re.search(r"://[^/\s@]+:[^/\s@]+@", text), "a URL carries credentials"


def _env_example_names():
    names = []
    for line in ENV_EXAMPLE.read_text().splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            name, _, value = line.partition("=")
            assert value == "", f"{name} has a value in .env.example"
            names.append(name)
    return names


def test_every_compose_variable_is_in_env_example():
    used = set(re.findall(r"\$\{([A-Za-z_][A-Za-z0-9_]*)[^}]*\}", COMPOSE.read_text()))
    assert used
    missing = used - set(_env_example_names())
    assert not missing, f"missing from .env.example: {sorted(missing)}"


def test_env_example_names_are_unique():
    names = _env_example_names()
    assert len(names) == len(set(names))


def test_dockerfile_installs_no_pyside6():
    text = DOCKERFILE.read_text()
    code = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
    assert "pyside" not in code.lower()
    assert "--no-deps" in code
    assert "--hosted" in code
