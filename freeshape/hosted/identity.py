"""Who is asking (I2.1): the person on a hosted request, taken from the proxy in front of `serve --hosted`.

FreeShape does not log anyone in. A proxy in front of it does, and tells serve who the person is in one of three
ways, chosen by the `[identity]` table of the hosted config (freeshape/hosted/config.py):

* ``jwt``: the proxy signs a JWT and sends it in the ``Cf-Access-Jwt-Assertion`` header. `JwtVerifier` checks it:
  RS256 only, the signature against the proxy's JWKS, ``aud``, ``iss``, and ``exp``/``nbf`` with 60 s of leeway.
  The forwarded-email headers are ignored in this mode, so a client cannot name itself.
* ``header``: oauth2-proxy on the same host sends ``X-Forwarded-Email`` and ``X-Forwarded-User``. They are trusted
  only from a loopback peer.
* ``dev``: everyone is one fixed person, or the person named by ``X-Dev-Person``. For tests and local work only;
  serve refuses it unless FREESHAPE_TEST=1 is set.

`authenticate` puts the `Identity` on the request (``request[REQUEST_KEY]``) or returns the 401 response
``{"error": "no identity"}``. Only ``/health`` is open. `middleware` wraps it for an aiohttp Application; serve's
low-level handler calls `authenticate` itself, before routing and before a WebSocket upgrade.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import time
from dataclasses import dataclass

import jwt
from aiohttp import ClientSession, ClientTimeout, web

JWT_HEADER = "Cf-Access-Jwt-Assertion"
EMAIL_HEADER = "X-Forwarded-Email"
USER_HEADER = "X-Forwarded-User"
DEV_HEADER = "X-Dev-Person"
OPEN_PATHS = frozenset({"/health"})                              # the only paths served without an identity
LEEWAY = 60.0                                                    # seconds of clock skew allowed on exp and nbf
REFETCH_INTERVAL = 60.0                                          # an unknown kid refetches the JWKS at most this often
FETCH_TIMEOUT = 10.0                                             # seconds a JWKS fetch may take
MAX_EMAIL = 320


class IdentityError(Exception):
    """The request carries no usable identity; the message says why (for logs, never for the client)."""


@dataclass(frozen=True)
class Identity:
    """The person on a request: their email (the key the person row is found by), a display name, and which mode
    found them ("jwt", "header" or "dev")."""
    email: str
    name: str
    source: str


REQUEST_KEY = web.RequestKey("identity", Identity)               # request[REQUEST_KEY] is the Identity


def _email(value) -> str:
    """`value` as an email address, or IdentityError."""
    if not isinstance(value, str):
        raise IdentityError("no email")
    value = value.strip()
    local, at, domain = value.rpartition("@")
    if not at or not local or not domain or len(value) > MAX_EMAIL \
            or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value):
        raise IdentityError("not an email address")
    return value


def _name(value, email) -> str:
    """A display name: `value` when it is a usable string, else the email's local part."""
    if isinstance(value, str):
        value = value.strip()
        if value and len(value) <= 200 and all(ord(c) >= 32 and ord(c) != 127 for c in value):
            return value
    return email.rpartition("@")[0]


class JwtVerifier:
    """Verifies the proxy's JWT against its JWKS (`jwks_url`), audience `aud` and issuer `iss`.

    Keys are cached by kid. A token whose kid is not cached refetches the JWKS, at most once per `refetch_interval`
    seconds, so a flood of made-up kids cannot turn into a flood of fetches. `clock` (monotonic seconds) is for tests.
    """

    def __init__(self, jwks_url, aud, iss, *, leeway=LEEWAY, refetch_interval=REFETCH_INTERVAL,
                 fetch_timeout=FETCH_TIMEOUT, clock=time.monotonic):
        self.jwks_url, self.aud, self.iss = jwks_url, aud, iss
        self.leeway, self.refetch_interval, self.fetch_timeout = leeway, refetch_interval, fetch_timeout
        self.clock = clock
        self.keys = {}                                           # kid -> RSA public key
        self.fetches = 0                                         # JWKS fetches tried (tests read it)
        self._fetched_at = None                                  # clock() of the last fetch tried
        self._lock = None                                        # asyncio.Lock, made on the loop that first needs it

    async def verify(self, token) -> Identity:
        """The Identity in `token`, or IdentityError."""
        if not isinstance(token, str) or not token:
            raise IdentityError("no token")
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as e:
            raise IdentityError(f"malformed token: {e}") from None
        if header.get("alg") != "RS256":                         # none, HS256 and the rest are refused up front
            raise IdentityError(f"algorithm {header.get('alg')!r} is not RS256")
        kid = header.get("kid")
        if not isinstance(kid, str) or not kid:
            raise IdentityError("the token names no key (kid)")
        key = await self._key(kid)
        try:
            claims = jwt.decode(token, key, algorithms=["RS256"], audience=self.aud, issuer=self.iss,
                                leeway=self.leeway, options={"require": ["exp", "aud", "iss"]})
        except jwt.PyJWTError as e:
            raise IdentityError(f"token refused: {type(e).__name__}: {e}") from None
        email = _email(claims.get("email"))
        return Identity(email, _name(claims.get("name"), email), "jwt")

    async def _key(self, kid):
        if kid in self.keys:
            return self.keys[kid]
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:                                   # one fetch at a time; waiters see its result
            if kid in self.keys:
                return self.keys[kid]
            now = self.clock()
            if self._fetched_at is None or now - self._fetched_at >= self.refetch_interval:
                self._fetched_at = now
                self.fetches += 1
                try:
                    self.keys = await self._fetch()
                except IdentityError:
                    raise
                except Exception as e:                           # noqa: BLE001 -- unreachable, not JSON, ...
                    raise IdentityError(f"cannot fetch the JWKS: {type(e).__name__}: {e}") from None
        if kid not in self.keys:
            raise IdentityError(f"no key {kid!r} in the JWKS")
        return self.keys[kid]

    async def _fetch(self):
        """kid -> RSA public key for every usable RSA key of the JWKS at `jwks_url`."""
        async with ClientSession(timeout=ClientTimeout(total=self.fetch_timeout)) as http:
            async with http.get(self.jwks_url) as resp:
                if resp.status != 200:
                    raise IdentityError(f"the JWKS answered {resp.status}")
                body = json.loads(await resp.read())
        keys = {}
        for k in body.get("keys", []) if isinstance(body, dict) else []:
            if not isinstance(k, dict) or k.get("kty") != "RSA" or not isinstance(k.get("kid"), str) \
                    or k.get("alg", "RS256") != "RS256" or k.get("use", "sig") != "sig":
                continue
            try:
                keys[k["kid"]] = jwt.PyJWK(k, algorithm="RS256").key
            except jwt.PyJWTError:
                continue                                         # one bad key does not hide the good ones
        return keys


def _loopback(peer) -> bool:
    try:
        return ipaddress.ip_address((peer or "").split("%", 1)[0]).is_loopback
    except ValueError:
        return False


class Resolver:
    """Finds the Identity of a request in one mode ("jwt", "header" or "dev"). Build it with `from_config`."""

    def __init__(self, mode, verifier=None, dev_email=None, dev_name=None):
        if mode not in ("jwt", "header", "dev") or (mode == "jwt") != (verifier is not None):
            raise ValueError(f"bad identity mode {mode!r}")
        self.mode, self.verifier = mode, verifier
        self.dev = Identity(_email(dev_email), _name(dev_name, dev_email), "dev") if mode == "dev" else None

    @classmethod
    def from_config(cls, cfg):
        """A Resolver for an `IdentityConfig` (freeshape/hosted/config.py)."""
        if cfg.mode == "jwt":
            return cls("jwt", JwtVerifier(cfg.jwks_url, cfg.aud, cfg.iss))
        if cfg.mode == "dev":
            return cls("dev", dev_email=cfg.dev_email, dev_name=cfg.dev_name)
        return cls(cfg.mode)

    async def resolve(self, request) -> Identity:
        """The Identity of `request` (anything with `.headers` and `.remote`), or IdentityError."""
        headers = request.headers
        if self.mode == "jwt":                                   # X-Forwarded-* are ignored here
            return await self.verifier.verify(headers.get(JWT_HEADER))
        if self.mode == "header":
            if not _loopback(request.remote):
                raise IdentityError(f"identity headers from a peer that is not loopback ({request.remote!r})")
            email = _email(headers.get(EMAIL_HEADER))
            return Identity(email, _name(headers.get(USER_HEADER), email), "header")
        named = headers.get(DEV_HEADER)
        if named is not None:
            email = _email(named)
            return Identity(email, _name(None, email), "dev")
        return self.dev


def _no_identity():
    resp = web.Response(status=401, body=json.dumps({"error": "no identity"}).encode(),
                        content_type="application/json", charset="utf-8")
    resp.force_close()
    return resp


async def authenticate(resolver, request, path=None):
    """Put the Identity of `request` on it as request[REQUEST_KEY] and return None; or return the 401 response.
    `path` defaults to the raw request path; OPEN_PATHS pass with no identity."""
    path = request.raw_path.split("?", 1)[0] if path is None else path
    if path in OPEN_PATHS:
        return None
    try:
        request[REQUEST_KEY] = await resolver.resolve(request)
    except IdentityError:
        return _no_identity()
    return None


def middleware(resolver):
    """An aiohttp middleware that runs `authenticate` before every handler."""

    @web.middleware
    async def identity_middleware(request, handler):
        refused = await authenticate(resolver, request)
        return refused if refused is not None else await handler(request)

    return identity_middleware
