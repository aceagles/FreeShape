"""I2.1: the person on a hosted request, from the proxy in front (freeshape/hosted/identity.py).

Keys are generated here and served as a JWKS by a small aiohttp app on loopback; nothing leaves the box. The
middleware is tested on its own aiohttp Application (the handler reads the person), and on `serve` itself (a server
made with a stub hosted backend, and the `serve --hosted` command for the dev-mode refusal).
"""
import asyncio
import base64
import hashlib
import hmac
import json
import os
import subprocess
import sys
import threading
import time
import uuid
from types import SimpleNamespace

import aiohttp
import jwt
import pytest
from aiohttp import web
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from freeshape import serve as SV
from freeshape.hosted import config as HC
from freeshape.hosted import identity as ID
from freeshape.hosted.people import Person

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AUD = "test-audience-0123"
ISS = "https://proxy.example.test"
EMAIL = "ada@example.test"


def _rsa():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


KEY, OTHER = _rsa(), _rsa()                                      # 2048-bit keys take a moment: make two, once


def _jwk(private, kid):
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private.public_key()))
    return {**jwk, "kid": kid, "alg": "RS256", "use": "sig"}


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _claims(**over):
    now = int(time.time())
    claims = {"email": EMAIL, "name": "Ada", "aud": [AUD], "iss": ISS, "iat": now, "nbf": now, "exp": now + 300}
    claims.update(over)
    return {k: v for k, v in claims.items() if v is not None}


def _token(private=KEY, kid="k1", **over):
    return jwt.encode(_claims(**over), private, algorithm="RS256", headers={"kid": kid})


def _unsigned(header, claims, sign=None):
    """A token built by hand, for the algorithms PyJWT will not encode with these keys."""
    head = _b64(json.dumps(header).encode()) + "." + _b64(json.dumps(claims).encode())
    return head + "." + (_b64(sign(head.encode())) if sign else "")


class Jwks:
    """A JWKS served on loopback from its own thread; `keys` can be changed, `hits` counts the fetches."""

    def __init__(self, *keys):
        self.keys = list(keys)
        self.hits = 0
        self._ready = threading.Event()
        self._thread = threading.Thread(target=lambda: asyncio.run(self._main()), daemon=True)
        self._thread.start()
        assert self._ready.wait(30)
        self.url = f"http://127.0.0.1:{self.port}/certs"

    async def _certs(self, request):
        self.hits += 1
        return web.json_response({"keys": self.keys})

    async def _main(self):
        app = web.Application()
        app.router.add_get("/certs", self._certs)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]
        self._stop = asyncio.Event()
        self._loop = asyncio.get_running_loop()
        self._ready.set()
        await self._stop.wait()
        await runner.cleanup()

    def close(self):
        self._loop.call_soon_threadsafe(self._stop.set)
        self._thread.join(30)


@pytest.fixture
def jwks():
    j = Jwks(_jwk(KEY, "k1"))
    yield j
    j.close()


def _jwt_resolver(jwks, **kw):
    return ID.Resolver("jwt", ID.JwtVerifier(jwks.url, AUD, ISS, **kw))


async def _app_get(resolver, headers=None, path="/thing"):
    """GET `path` on an aiohttp app with the identity middleware; the handler answers with the person it sees."""
    async def handler(request):
        p = request[ID.REQUEST_KEY]
        return web.json_response({"email": p.email, "name": p.name, "source": p.source})

    async def health(request):
        return web.json_response({"ok": ID.REQUEST_KEY not in request})

    app = web.Application(middlewares=[ID.middleware(resolver)])
    app.router.add_get("/thing", handler)
    app.router.add_get("/health", health)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    try:
        async with aiohttp.ClientSession() as http:
            async with http.get(f"http://127.0.0.1:{port}{path}", headers=headers or {}) as r:
                return r.status, await r.json()
    finally:
        await runner.cleanup()


def _get(resolver, headers=None, path="/thing"):
    return asyncio.run(_app_get(resolver, headers, path))


# ------------------------------------------------------------------ JWT mode


def test_a_valid_token_gets_200_and_the_handler_sees_its_email(jwks):
    status, body = _get(_jwt_resolver(jwks), {ID.JWT_HEADER: _token()})
    assert status == 200 and body == {"email": EMAIL, "name": "Ada", "source": "jwt"}


def _hs256_with_public_key():
    pem = KEY.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    return _unsigned({"alg": "HS256", "typ": "JWT", "kid": "k1"}, _claims(),
                     lambda data: hmac.new(pem, data, hashlib.sha256).digest())


BAD_TOKENS = {
    "expired": lambda: _token(exp=int(time.time()) - 120, iat=int(time.time()) - 600, nbf=int(time.time()) - 600),
    "wrong aud": lambda: _token(aud=["some-other-app"]),
    "wrong iss": lambda: _token(iss="https://elsewhere.example.test"),
    "bad signature": lambda: _token(private=OTHER, kid="k1"),
    "alg none": lambda: _unsigned({"alg": "none", "typ": "JWT", "kid": "k1"}, _claims()),
    "HS256 signed with the public key": _hs256_with_public_key,
    "not yet valid": lambda: _token(nbf=int(time.time()) + 600),
    "no exp": lambda: _token(exp=None),
    "no email": lambda: _token(email=None),
    "garbage": lambda: "not.a.token",
}


@pytest.mark.parametrize("case", list(BAD_TOKENS))
def test_a_bad_token_gets_401(jwks, case):
    status, body = _get(_jwt_resolver(jwks), {ID.JWT_HEADER: BAD_TOKENS[case]()})
    assert (status, body) == (401, {"error": "no identity"})


def test_exp_and_nbf_have_60_seconds_of_leeway(jwks):
    now = int(time.time())
    r = _jwt_resolver(jwks)
    assert _get(r, {ID.JWT_HEADER: _token(exp=now - 30, iat=now - 600, nbf=now - 600)})[0] == 200
    assert _get(r, {ID.JWT_HEADER: _token(nbf=now + 30, iat=now)})[0] == 200
    assert _get(r, {ID.JWT_HEADER: _token(exp=now - 90, iat=now - 600, nbf=now - 600)})[0] == 401


def test_keys_are_cached_by_kid_and_an_unknown_kid_refetches_at_most_once_a_minute(jwks):
    now = [1000.0]
    v = ID.JwtVerifier(jwks.url, AUD, ISS, clock=lambda: now[0])

    async def go():
        assert (await v.verify(_token())).email == EMAIL
        assert (await v.verify(_token())).email == EMAIL
        assert jwks.hits == 1                                    # the second token used the cached key
        jwks.keys.append(_jwk(OTHER, "k2"))                     # the proxy rotates in a new key
        now[0] += 10
        with pytest.raises(ID.IdentityError):                    # unknown kid within the minute: no refetch
            await v.verify(_token(private=OTHER, kid="k2"))
        with pytest.raises(ID.IdentityError):
            await v.verify(_token(private=OTHER, kid="made-up"))
        assert jwks.hits == 1
        now[0] += 60
        assert (await v.verify(_token(private=OTHER, kid="k2"))).email == EMAIL
        assert jwks.hits == 2
        with pytest.raises(ID.IdentityError):                    # a made-up kid now waits another minute
            await v.verify(_token(private=OTHER, kid="made-up"))
        assert jwks.hits == 2
        assert (await v.verify(_token())).email == EMAIL         # the old key is still in the set

    asyncio.run(go())


def test_an_unreachable_jwks_gives_401_not_500():
    r = ID.Resolver("jwt", ID.JwtVerifier("http://127.0.0.1:1/certs", AUD, ISS, fetch_timeout=5))
    assert _get(r, {ID.JWT_HEADER: _token()}) == (401, {"error": "no identity"})


def test_jwt_mode_ignores_the_forwarded_headers(jwks):
    headers = {ID.EMAIL_HEADER: EMAIL, ID.USER_HEADER: "ada"}
    assert _get(_jwt_resolver(jwks), headers) == (401, {"error": "no identity"})
    assert jwks.hits == 0                                        # no token: no fetch either


def test_health_is_open_and_carries_no_person(jwks):
    assert _get(_jwt_resolver(jwks), path="/health") == (200, {"ok": True})


# ------------------------------------------------------------------ header and dev modes


def test_header_mode_accepts_the_forwarded_email_from_a_loopback_peer():
    status, body = _get(ID.Resolver("header"), {ID.EMAIL_HEADER: EMAIL, ID.USER_HEADER: "ada"})
    assert status == 200 and body == {"email": EMAIL, "name": "ada", "source": "header"}
    assert _get(ID.Resolver("header"), {ID.USER_HEADER: "ada"})[0] == 401          # no email
    assert _get(ID.Resolver("header"), {ID.EMAIL_HEADER: "not an email"})[0] == 401


@pytest.mark.parametrize("peer", ["10.0.0.5", "192.168.1.2", "::ffff:10.0.0.5", "", None])
def test_header_mode_refuses_a_peer_that_is_not_loopback(peer):
    request = SimpleNamespace(headers={ID.EMAIL_HEADER: EMAIL}, remote=peer)
    with pytest.raises(ID.IdentityError):
        asyncio.run(ID.Resolver("header").resolve(request))
    for loop in ("127.0.0.1", "::1", "127.8.9.10"):
        assert asyncio.run(ID.Resolver("header").resolve(SimpleNamespace(headers=request.headers, remote=loop))).email \
            == EMAIL


def test_dev_mode_gives_the_fixed_person_or_the_x_dev_person_header():
    r = ID.Resolver("dev", dev_email="dev@example.test", dev_name="Dev")
    assert _get(r) == (200, {"email": "dev@example.test", "name": "Dev", "source": "dev"})
    assert _get(r, {ID.DEV_HEADER: "bo@example.test"}) == (200, {"email": "bo@example.test", "name": "bo",
                                                                 "source": "dev"})


# ------------------------------------------------------------------ the config


def test_the_identity_table_is_checked(tmp_path):
    f = tmp_path / "hosted.toml"

    def load(text):
        f.write_text(text)
        return HC.load(f)

    cfg = load(f'[identity]\nmode = "jwt"\njwks_url = "https://proxy.example.test/certs"\naud = "{AUD}"\n'
               f'iss = "{ISS}"\n')
    assert cfg.identity == HC.IdentityConfig("jwt", "https://proxy.example.test/certs", AUD, ISS)
    assert load('[identity]\nmode = "header"\n').identity.mode == "header"
    assert load('allow_origins = []\n').identity is None
    for bad in ('[identity]\nmode = "jwt"\naud = "a"\niss = "b"\n',                     # no jwks_url
                '[identity]\nmode = "jwt"\njwks_url = "ftp://x/certs"\naud = "a"\niss = "b"\n',
                '[identity]\nmode = "header"\njwks_url = "https://x/certs"\n',         # not a header-mode key
                '[identity]\nmode = "magic"\n', 'identity = "jwt"\n',
                '[identity]\nmode = "dev"\ndev_email = "nobody"\n'):
        with pytest.raises(HC.ConfigError):
            load(bad)


# ------------------------------------------------------------------ on serve


class _Backend:
    """A hosted backend that holds no Documents: enough for routes that open none."""

    def session(self, doc_id, folder):
        raise AssertionError("no Document is opened in these tests")

    def exists(self, doc_id):
        return False

    def list(self, person):                                  # I2.3: the Documents the person may view
        return []

    def check(self, person, action, doc_id):                 # I2.3: there are none, so none may be seen
        from freeshape.hosted.access import NotFound
        raise NotFound()

    def person(self, identity):                              # I2.2: the person row, none here
        return Person(uuid.uuid4(), identity.email, identity.name)


@pytest.fixture
def served(jwks):
    server = SV.make_server(None, 0, hosted=_Backend(), identity=_jwt_resolver(jwks))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    assert server.wait_started(30)
    yield server
    SV.close_all(server)
    thread.join(30)


def _serve_get(server, path, headers=None):
    async def go():
        async with aiohttp.ClientSession() as http:
            async with http.get(f"http://127.0.0.1:{server.port}{path}", headers=headers or {}) as r:
                return r.status, await r.read()
    return asyncio.run(go())


def test_serve_health_needs_no_identity_and_other_routes_do(served):
    status, body = _serve_get(served, "/health")
    assert status == 200 and json.loads(body)["ok"] is True
    assert _serve_get(served, "/documents") == (401, b'{"error": "no identity"}')
    assert _serve_get(served, "/documents", {ID.EMAIL_HEADER: EMAIL, ID.USER_HEADER: "ada"})[0] == 401
    assert _serve_get(served, "/documents", {ID.JWT_HEADER: _token(aud=["other"])})[0] == 401
    assert _serve_get(served, "/documents", {ID.JWT_HEADER: _token()})[0] == 200


def test_serve_refuses_a_websocket_upgrade_with_no_identity(served):
    async def go():
        async with aiohttp.ClientSession() as http:
            with pytest.raises(aiohttp.WSServerHandshakeError) as refused:
                await http.ws_connect(f"http://127.0.0.1:{served.port}/ws")
            assert refused.value.status == 401
            ws = await http.ws_connect(f"http://127.0.0.1:{served.port}/ws", headers={ID.JWT_HEADER: _token()})
            await ws.close()
    asyncio.run(go())


def test_serve_in_header_mode_takes_the_person_from_a_loopback_peer():
    server = SV.make_server(None, 0, hosted=_Backend(), identity=ID.Resolver("header"))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        assert server.wait_started(30)
        assert _serve_get(server, "/documents", {ID.EMAIL_HEADER: EMAIL, ID.USER_HEADER: "ada"})[0] == 200
        assert _serve_get(server, "/documents")[0] == 401
    finally:
        SV.close_all(server)
        thread.join(30)


def _serve_hosted(config, **env):
    """`serve --hosted` over a database that does not exist, with `config` as --hosted-config (None: no flag)."""
    full = dict(os.environ, PYTHONPATH=ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""),
                QT_QPA_PLATFORM="offscreen", FS_S3_KEY="k", FS_S3_SECRET="s")
    full.pop("FREESHAPE_TEST", None)
    full.update(env)
    return subprocess.run([sys.executable, "-m", "freeshape", "serve", "--hosted",
                           "--db", "postgresql://nobody@127.0.0.1:1/none?connect_timeout=5",
                           "--blobs", "http://127.0.0.1:1/bucket", "--port", "0",
                           *(["--hosted-config", str(config)] if config is not None else [])],
                          capture_output=True, text=True, timeout=120, env=full)


def test_serve_in_dev_mode_without_freeshape_test_exits_before_listening(tmp_path):
    config = tmp_path / "hosted.toml"
    config.write_text('[identity]\nmode = "dev"\n')
    done = _serve_hosted(config)
    assert done.returncode == 2 and done.stdout == ""            # no ready line: it never listened
    assert "FREESHAPE_TEST=1" in done.stderr, done.stderr
    done = _serve_hosted(config, FREESHAPE_TEST="1")             # past the check, it stops at the missing database
    assert done.returncode == 1 and done.stdout == "" and "cannot reach the hosted database" in done.stderr, \
        done.stderr


def test_serve_hosted_with_no_identity_table_exits_before_listening(tmp_path):
    config = tmp_path / "hosted.toml"
    config.write_text('allow_origins = ["https://freeshape.example.test"]\n')
    for given in (config, None):                                 # a config with no [identity], and no config at all
        done = _serve_hosted(given, FREESHAPE_TEST="1")
        assert done.returncode == 2 and done.stdout == "", done.stderr
        assert "[identity]" in done.stderr and "cannot reach the hosted database" not in done.stderr, done.stderr
