"""Hosted-mode settings for `serve --hosted` (I1.8): the TOML config file and the environment secrets.

The file holds what is safe to keep in a repo: the public origins the server accepts (as `--allow-origin` does,
ADR 0020), how a request's person is found (I2.1, freeshape/hosted/identity.py) and, later, admins. Secrets come
from the environment, never from the file: `FS_S3_KEY`, `FS_S3_SECRET`, and a DSN without a password plus
`PGPASSWORD` (libpq reads that itself).

    # hosted.toml
    allow_origins = ["https://freeshape.example.com"]
    admins = ["ops@example.com"]                                   # emails that may read /metrics (I7.3)
    metrics_token_env = "FS_METRICS_TOKEN"                         # env var holding the /metrics bearer token
    import_timeout = 1800                                          # seconds an import edit may take (others: 300)
    import_memory_mb = 3000                                        # an Import job is killed past this resident memory

    [identity]
    mode = "jwt"                     # "jwt", "header" or "dev"
    jwks_url = "https://<team>.example.com/cdn-cgi/access/certs"   # jwt: the proxy's public keys
    aud = "<application audience tag>"                              # jwt: the token's aud must hold this
    iss = "https://<team>.example.com"                              # jwt: the token's iss must be this

`mode = "jwt"` verifies the Cf-Access-Jwt-Assertion header against `jwks_url`, `aud` and `iss`. `mode = "header"`
trusts oauth2-proxy's X-Forwarded-Email and X-Forwarded-User from a loopback peer. `mode = "dev"` gives everyone
`dev_email` (and `dev_name`), or the X-Dev-Person header; serve refuses it unless FREESHAPE_TEST=1 is set.
`serve --hosted` refuses to start with no `[identity]` table, so it never serves without an identity check.

An unknown key is refused, so a typo (or a secret put in the file) is not silently ignored.
"""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from ..importjob import IMPORT_MEMORY_MB

KNOWN_KEYS = {"allow_origins", "identity", "admins", "metrics_token_env", "import_timeout", "import_memory_mb"}
IMPORT_TIMEOUT = 1800.0          # seconds an import edit may take by default (microversions.IMPORT_TIMEOUT)
IDENTITY_MODES = ("jwt", "header", "dev")
IDENTITY_KEYS = {"jwt": {"mode", "jwks_url", "aud", "iss"}, "header": {"mode"},
                 "dev": {"mode", "dev_email", "dev_name"}}
DEV_EMAIL = "dev@freeshape.invalid"                              # dev mode's person when the file names none


class ConfigError(Exception):
    """The hosted config or its environment is not usable; the message says what to change."""


@dataclass(frozen=True)
class IdentityConfig:
    """How serve finds a request's person (freeshape/hosted/identity.py). Only the fields of `mode` are set."""
    mode: str
    jwks_url: str = ""
    aud: str = ""
    iss: str = ""
    dev_email: str = DEV_EMAIL
    dev_name: str = "Dev"


@dataclass(frozen=True)
class HostedConfig:
    allow_origins: tuple = ()
    identity: IdentityConfig | None = None                       # None: no [identity] table; serve --hosted refuses
    admins: tuple = ()                                           # emails (lower case) that may read /metrics (I7.3)
    metrics_token_env: str = "FS_METRICS_TOKEN"                  # the environment variable holding the bearer token
    import_timeout: float = IMPORT_TIMEOUT                       # seconds an import edit may take
    import_memory_mb: float = IMPORT_MEMORY_MB                   # an Import job's memory budget (importjob.py)


@dataclass(frozen=True)
class BlobTarget:
    """Where the blobs go: the S3 endpoint URL, the bucket, and the credentials."""
    url: str
    bucket: str
    access_key: str = field(repr=False)
    secret_key: str = field(repr=False)


def load(path) -> HostedConfig:
    """The HostedConfig in the TOML file `path`. Raises ConfigError for a file that is unreadable, not TOML, has an
    unknown key, or has a value of the wrong type. Origins are checked by the caller (serve.parse_allow_origin)."""
    try:
        with open(path, "rb") as fh:
            raw = tomllib.load(fh)
    except OSError as e:
        raise ConfigError(f"cannot read {os.fspath(path)!r}: {e.strerror or e}") from None
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{os.fspath(path)!r} is not valid TOML: {e}") from None
    unknown = sorted(set(raw) - KNOWN_KEYS)
    if unknown:
        raise ConfigError(f"{os.fspath(path)!r}: unknown key(s) {', '.join(unknown)}; "
                          f"known: {', '.join(sorted(KNOWN_KEYS))}")
    origins = raw.get("allow_origins", [])
    if not isinstance(origins, list) or not all(isinstance(o, str) for o in origins):
        raise ConfigError(f"{os.fspath(path)!r}: allow_origins must be a list of strings")
    identity = None
    if "identity" in raw:
        identity = _identity(os.fspath(path), raw["identity"])
    admins = raw.get("admins", [])
    if not isinstance(admins, list) or not all(isinstance(a, str) and "@" in a for a in admins):
        raise ConfigError(f"{os.fspath(path)!r}: admins must be a list of email addresses")
    env_name = raw.get("metrics_token_env", "FS_METRICS_TOKEN")
    if not isinstance(env_name, str) or not env_name.isidentifier():
        raise ConfigError(f"{os.fspath(path)!r}: metrics_token_env must name an environment variable")
    import_timeout = raw.get("import_timeout", IMPORT_TIMEOUT)
    if isinstance(import_timeout, bool) or not isinstance(import_timeout, (int, float)) or not import_timeout > 0:
        raise ConfigError(f"{os.fspath(path)!r}: import_timeout must be a number of seconds above 0")
    memory = raw.get("import_memory_mb", IMPORT_MEMORY_MB)
    if isinstance(memory, bool) or not isinstance(memory, (int, float)) or not memory > 0:
        raise ConfigError(f"{os.fspath(path)!r}: import_memory_mb must be a number of MB above 0")
    return HostedConfig(allow_origins=tuple(origins), identity=identity,
                        admins=tuple(a.strip().lower() for a in admins), metrics_token_env=env_name,
                        import_timeout=float(import_timeout), import_memory_mb=float(memory))


def _identity(where, table) -> IdentityConfig:
    """The [identity] table checked: a known mode, only that mode's keys, each a non-empty string."""
    if not isinstance(table, dict):
        raise ConfigError(f"{where!r}: identity must be a table ([identity])")
    mode = table.get("mode")
    if mode not in IDENTITY_MODES:
        raise ConfigError(f"{where!r}: identity.mode must be one of {', '.join(IDENTITY_MODES)}")
    unknown = sorted(set(table) - IDENTITY_KEYS[mode])
    if unknown:
        raise ConfigError(f"{where!r}: unknown key(s) {', '.join('identity.' + k for k in unknown)} for "
                          f"mode {mode!r}; known: {', '.join(sorted(IDENTITY_KEYS[mode]))}")
    for key, value in table.items():
        if not isinstance(value, str) or not value.strip():
            raise ConfigError(f"{where!r}: identity.{key} must be a non-empty string")
    if mode == "jwt":
        missing = [k for k in ("jwks_url", "aud", "iss") if k not in table]
        if missing:
            raise ConfigError(f"{where!r}: identity mode \"jwt\" needs {', '.join('identity.' + k for k in missing)}")
        url = urlsplit(table["jwks_url"])
        if url.scheme not in ("http", "https") or not url.netloc or url.username or url.password:
            raise ConfigError(f"{where!r}: identity.jwks_url must be an http(s) URL with no credentials in it")
    if mode == "dev" and "@" not in table.get("dev_email", DEV_EMAIL):
        raise ConfigError(f"{where!r}: identity.dev_email must be an email address")
    return IdentityConfig(**{k: v for k, v in table.items()})


def blob_target(url, environ=None) -> BlobTarget:
    """Split `--blobs` (`http(s)://host[:port]/<bucket>`) and read the credentials from `environ`
    (default os.environ). Raises ConfigError."""
    environ = os.environ if environ is None else environ
    parts = urlsplit(url)
    bucket = parts.path.strip("/")
    if parts.scheme not in ("http", "https") or not parts.netloc or not bucket or "/" in bucket \
            or parts.query or parts.fragment or parts.username or parts.password:
        raise ConfigError("--blobs must look like https://host[:port]/<bucket>, with no credentials in it")
    key, secret = environ.get("FS_S3_KEY"), environ.get("FS_S3_SECRET")
    if not key or not secret:
        raise ConfigError("set FS_S3_KEY and FS_S3_SECRET in the environment for --blobs")
    return BlobTarget(f"{parts.scheme}://{parts.netloc}", bucket, key, secret)
