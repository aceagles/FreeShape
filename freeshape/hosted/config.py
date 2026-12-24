"""Hosted-mode settings for `serve --hosted` (I1.8): the TOML config file and the environment secrets.

The file holds what is safe to keep in a repo: the public origins the server accepts (as `--allow-origin` does,
ADR 0020) and, later, identity settings and admins. Secrets come from the environment, never from the file:
`FS_S3_KEY`, `FS_S3_SECRET`, and a DSN without a password plus `PGPASSWORD` (libpq reads that itself).

    # hosted.toml
    allow_origins = ["https://freeshape.example.com"]

An unknown key is refused, so a typo (or a secret put in the file) is not silently ignored.
"""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from urllib.parse import urlsplit

KNOWN_KEYS = {"allow_origins"}


class ConfigError(Exception):
    """The hosted config or its environment is not usable; the message says what to change."""


@dataclass(frozen=True)
class HostedConfig:
    allow_origins: tuple = ()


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
    return HostedConfig(allow_origins=tuple(origins))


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
