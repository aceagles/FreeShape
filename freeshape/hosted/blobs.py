"""Content-addressed blob store on S3 (SeaweedFS in Hosted Mode): the hosted twin of `blobstore.BlobStore`.

Same three calls, same key rule (64 lowercase hex = sha256 of the bytes), same refusals (`BlobError`):
a bad key, a missing object, an object over `max_bytes`, and content whose sha256 is not the key. Objects live
at `<prefix><key>` in one bucket. A body is hostile until its hash is checked, as for the file store.

`put` skips the upload when the key exists. Bodies over the multipart threshold go up in parts (boto3
`upload_fileobj`) from a `memoryview`, so a large STEP is never copied a second time in memory.
"""
from __future__ import annotations

import hashlib
import io

from ..blobstore import DEFAULT_MAX_BYTES, BlobError, _check_key

_MULTIPART_THRESHOLD = 8 * 2 ** 20
_PART_SIZE = 8 * 2 ** 20
_READ_CHUNK = 1 << 20


class ObjectBlobStore:
    def __init__(self, url: str, bucket: str, access_key: str, secret_key: str, prefix: str = "blobs/"):
        import boto3
        from botocore.config import Config
        from boto3.s3.transfer import TransferConfig

        self.bucket = bucket
        self.prefix = prefix
        self._client = boto3.client(
            "s3", endpoint_url=url, aws_access_key_id=access_key, aws_secret_access_key=secret_key,
            region_name="us-east-1",
            config=Config(signature_version="s3v4", s3={"addressing_style": "path"}, retries={"max_attempts": 3}))
        self._transfer = TransferConfig(multipart_threshold=_MULTIPART_THRESHOLD, multipart_chunksize=_PART_SIZE)

    def _name(self, key) -> str:
        return self.prefix + _check_key(key)

    def _head(self, key):
        """The object's head, or None when it is absent."""
        from botocore.exceptions import ClientError
        try:
            return self._client.head_object(Bucket=self.bucket, Key=self._name(key))
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
                return None
            raise BlobError(f"object store error: {e}") from None

    def has(self, key) -> bool:
        """True when an object of this (valid) key is present. Content is not hashed."""
        try:
            return self._head(key) is not None
        except BlobError:
            return False

    def list(self):
        """[(key, size, last modified)] of every object under this store's prefix whose name is a valid key (stray
        names are skipped), oldest first (I3.6). Never looks outside the prefix."""
        from botocore.exceptions import BotoCoreError, ClientError
        found, token = [], None
        try:
            while True:
                args = {"Bucket": self.bucket, "Prefix": self.prefix}
                if token:
                    args["ContinuationToken"] = token
                page = self._client.list_objects_v2(**args)
                for o in page.get("Contents", []):
                    name = o["Key"][len(self.prefix):]
                    try:
                        found.append((_check_key(name), o["Size"], o["LastModified"]))
                    except BlobError:
                        pass
                if not page.get("IsTruncated"):
                    break
                token = page.get("NextContinuationToken")
        except (ClientError, BotoCoreError) as e:
            raise BlobError(f"object store error: {e}") from None
        return sorted(found, key=lambda f: (f[2], f[0]))

    def delete(self, key) -> None:
        """Remove the object of a valid key (no error when it is absent)."""
        from botocore.exceptions import BotoCoreError, ClientError
        try:
            self._client.delete_object(Bucket=self.bucket, Key=self._name(key))
        except (ClientError, BotoCoreError) as e:
            raise BlobError(f"object store error: {e}") from None

    def put(self, data: bytes, key: str | None = None) -> str:
        """Store `data`; returns its key. Idempotent: an existing key is not uploaded again. With no `key` it is the
        sha256 hex of `data`. A caller-chosen `key` (a valid one) names derived data whose key is not its bytes' hash,
        such as a display mesh block; read it back with `get(key, verify=False)`."""
        view = memoryview(data)
        key = hashlib.sha256(view).hexdigest() if key is None else _check_key(key)
        if self._head(key) is not None:
            return key
        from botocore.exceptions import BotoCoreError, ClientError
        try:
            if len(view) <= _MULTIPART_THRESHOLD:
                self._client.put_object(Bucket=self.bucket, Key=self._name(key), Body=view.tobytes())
            else:
                self._client.upload_fileobj(_ViewReader(view), self.bucket, self._name(key), Config=self._transfer)
        except (ClientError, BotoCoreError) as e:
            raise BlobError(f"object store error: {e}") from None
        return key

    def get(self, key, max_bytes: int = DEFAULT_MAX_BYTES, verify: bool = True) -> bytes:
        name = self._name(key)
        head = self._head(key)
        if head is None:
            raise BlobError(f"no blob {key}")
        size = head.get("ContentLength", 0)
        if size > max_bytes:
            raise BlobError(f"blob is {size} bytes, over the {max_bytes} byte limit")
        from botocore.exceptions import BotoCoreError, ClientError
        try:
            body = self._client.get_object(Bucket=self.bucket, Key=name)["Body"]
            try:
                data = body.read(max_bytes + 1)  # the object may have grown since the head
            finally:
                body.close()
        except (ClientError, BotoCoreError) as e:
            raise BlobError(f"cannot read blob: {e}") from None
        if len(data) > max_bytes:
            raise BlobError(f"blob is over the {max_bytes} byte limit")
        if verify and hashlib.sha256(data).hexdigest() != key:
            raise BlobError("blob content does not match its key")
        return data


class _ViewReader(io.RawIOBase):
    """A read-only file object over a memoryview, so multipart parts are sliced, not copied up front."""

    def __init__(self, view: memoryview):
        self._view = view.cast("B")
        self._pos = 0

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self._pos

    def seek(self, offset, whence=io.SEEK_SET):
        base = {io.SEEK_SET: 0, io.SEEK_CUR: self._pos, io.SEEK_END: len(self._view)}[whence]
        self._pos = max(0, base + offset)
        return self._pos

    def readinto(self, buf):
        chunk = self._view[self._pos:self._pos + len(buf)]
        buf[:len(chunk)] = chunk
        self._pos += len(chunk)
        return len(chunk)

    def read(self, size=-1):
        end = len(self._view) if size is None or size < 0 else self._pos + size
        chunk = self._view[self._pos:end].tobytes()
        self._pos += len(chunk)
        return chunk


class ObjectStaging(ObjectBlobStore):
    """Staging for chunked uploads (I4.1, freeshape/uploads.py): objects under `uploads/<doc>/<upload>/<name>`. It is
    its own store instance on its own prefix, so the blob store's `list` and `delete` never see a chunk. Names and
    ids are checked by the caller's rules (`uploads._ID`); a name here never contains `/`."""

    def __init__(self, url: str, bucket: str, access_key: str, secret_key: str, prefix: str = "uploads/"):
        super().__init__(url, bucket, access_key, secret_key, prefix=prefix)

    def _object(self, doc, up, name):
        from ..uploads import _ID, UploadError
        if not _ID.match(doc) or not _ID.match(up) or "/" in name:
            raise UploadError(404, "not found")
        return f"{self.prefix}{doc}/{up}/{name}"

    def write(self, doc, up, name, data):
        from botocore.exceptions import BotoCoreError, ClientError
        try:
            self._client.put_object(Bucket=self.bucket, Key=self._object(doc, up, name), Body=bytes(data))
        except (ClientError, BotoCoreError) as e:
            raise BlobError(f"object store error: {e}") from None

    def read(self, doc, up, name):
        from botocore.exceptions import BotoCoreError, ClientError
        try:
            body = self._client.get_object(Bucket=self.bucket, Key=self._object(doc, up, name))["Body"]
            try:
                return body.read()
            finally:
                body.close()
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
                return None
            raise BlobError(f"object store error: {e}") from None
        except BotoCoreError as e:
            raise BlobError(f"object store error: {e}") from None

    def _list(self, prefix):
        """[(object key, size, last modified as seconds)] under `prefix` (inside this store's prefix)."""
        from botocore.exceptions import BotoCoreError, ClientError
        found, token = [], None
        try:
            while True:
                args = {"Bucket": self.bucket, "Prefix": prefix}
                if token:
                    args["ContinuationToken"] = token
                page = self._client.list_objects_v2(**args)
                found.extend((o["Key"], o["Size"], o["LastModified"].timestamp()) for o in page.get("Contents", []))
                if not page.get("IsTruncated"):
                    return found
                token = page.get("NextContinuationToken")
        except (ClientError, BotoCoreError) as e:
            raise BlobError(f"object store error: {e}") from None

    def files(self, doc, up):
        """{name: (size, modification time)} of the upload's objects."""
        base = self._object(doc, up, "x")[:-1]
        return {key[len(base):]: (size, t) for key, size, t in self._list(base)}

    def uploads(self, doc=None):
        """[(doc, upload)] held, for one Document or all."""
        from ..uploads import _ID
        base = self.prefix + (f"{doc}/" if doc is not None else "")
        seen = set()
        for key, _, _ in self._list(base):
            parts = key[len(self.prefix):].split("/")
            if len(parts) == 3 and _ID.match(parts[0]) and _ID.match(parts[1]):
                seen.add((parts[0], parts[1]))
        return sorted(seen)

    def remove(self, doc, up):
        from botocore.exceptions import BotoCoreError, ClientError
        base = self._object(doc, up, "x")[:-1]
        try:
            for key, _, _ in self._list(base):
                self._client.delete_object(Bucket=self.bucket, Key=key)
        except (ClientError, BotoCoreError) as e:
            raise BlobError(f"object store error: {e}") from None

    def close(self):
        pass
