"""ObjectBlobStore (freeshape/hosted/blobs.py) against a throwaway SeaweedFS S3 (tests/hosted_fixtures.py)."""
import hashlib
import os

import pytest

from freeshape.blobstore import BlobError
from freeshape.hosted.blobs import ObjectBlobStore


@pytest.fixture
def store(s3_endpoint):
    e = s3_endpoint
    return ObjectBlobStore(e.url, e.bucket, e.access_key, e.secret_key)


def _objects(s3_endpoint):
    resp = s3_endpoint.client().list_objects_v2(Bucket=s3_endpoint.bucket)
    return [o["Key"] for o in resp.get("Contents", [])]


def test_put_then_get(store):
    key = store.put(b"hello blob")
    assert key == hashlib.sha256(b"hello blob").hexdigest()
    assert store.has(key)
    assert store.get(key) == b"hello blob"


def test_second_put_makes_no_second_object(store, s3_endpoint):
    k1 = store.put(b"same bytes")
    k2 = store.put(b"same bytes")
    assert k1 == k2
    assert _objects(s3_endpoint) == ["blobs/" + k1]


def test_missing_and_has(store):
    key = "a" * 64
    assert not store.has(key)
    with pytest.raises(BlobError):
        store.get(key)


@pytest.mark.parametrize("bad", ["a" * 63, "A" * 64, "../" + "a" * 61, None, 5])
def test_bad_key(store, bad):
    with pytest.raises(BlobError):
        store.get(bad)
    assert store.has(bad) is False


def test_overwritten_object_fails_hash(store, s3_endpoint):
    key = store.put(b"original")
    s3_endpoint.client().put_object(Bucket=s3_endpoint.bucket, Key="blobs/" + key, Body=b"tampered")
    with pytest.raises(BlobError):
        store.get(key)


def test_over_max_bytes(store):
    key = store.put(b"x" * 100)
    assert store.get(key, max_bytes=100) == b"x" * 100
    with pytest.raises(BlobError):
        store.get(key, max_bytes=99)


def test_multipart_round_trip(store, s3_endpoint):
    data = os.urandom(20 * 2 ** 20)
    key = store.put(data)
    assert store.get(key, max_bytes=30 * 2 ** 20) == data
    assert store.put(data) == key
    assert _objects(s3_endpoint) == ["blobs/" + key]
