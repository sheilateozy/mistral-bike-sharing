"""Where raw feed files are kept: a write-once object store.

Two collector copies fetch the same feed on the same beat and both try to save
it under the same name. The store accepts the first save and refuses the second,
and that refusal means "already done", not an error.
"""

import asyncio
import functools
from typing import Protocol

import google.api_core.exceptions
import google.cloud.storage

TIMEOUT_SECONDS = 30


class ObjectStore(Protocol):
    """A bucket of named, write-once objects."""

    async def create(self, name: str, data: bytes) -> bool:
        """Save `data` under `name` only if that name is free.

        True means it was saved. False means the name already exists: not an
        error, and the existing object is left untouched.
        """
        ...

    async def list_names(
        self, prefix: str, *, start: str | None = None, end: str | None = None
    ) -> list[str]:
        """Names that begin with `prefix`, sorted, with start <= name < end when given.

        `start` and `end` are full object names, not suffixes after the prefix.
        """
        ...

    async def read(self, name: str) -> bytes:
        """The object's bytes exactly as saved."""
        ...


class GcsObjectStore:
    """An `ObjectStore` on a Google Cloud Storage bucket.

    Google's client is synchronous, so each call runs in a worker thread. The
    client is made on first use, so building this store needs no credentials.
    Objects are saved as gzip bytes with no Content-Encoding, so Google never
    unzips them on download.
    """

    def __init__(self, bucket_name: str, client: google.cloud.storage.Client | None = None) -> None:
        self.bucket_name = bucket_name
        self._client = client

    @functools.cached_property
    def _bucket(self) -> google.cloud.storage.Bucket:
        """The bucket handle; makes a client from the ambient credentials if none was given."""
        client = self._client or google.cloud.storage.Client()
        return client.bucket(self.bucket_name)

    async def create(self, name: str, data: bytes) -> bool:
        """Upload `data` under `name` unless the name is taken (Google's 412 means taken).

        A 412 can also come from the client's own retry of an upload that did
        succeed but whose reply was lost; either way the object exists, so False
        is still right.
        """
        blob = self._bucket.blob(name)
        try:
            await asyncio.to_thread(
                blob.upload_from_string,
                data,
                content_type="application/gzip",
                if_generation_match=0,
                timeout=TIMEOUT_SECONDS,
            )
        except google.api_core.exceptions.PreconditionFailed:
            return False
        return True

    async def list_names(
        self, prefix: str, *, start: str | None = None, end: str | None = None
    ) -> list[str]:
        """Names that begin with `prefix`, sorted, with start <= name < end when given."""

        def names() -> list[str]:
            blobs = self._bucket.list_blobs(
                prefix=prefix, start_offset=start, end_offset=end, timeout=TIMEOUT_SECONDS
            )
            return sorted(blob.name for blob in blobs)

        return await asyncio.to_thread(names)

    async def read(self, name: str) -> bytes:
        """The object's bytes exactly as saved, never unzipped."""
        blob = self._bucket.blob(name)
        return await asyncio.to_thread(
            blob.download_as_bytes, raw_download=True, timeout=TIMEOUT_SECONDS
        )
