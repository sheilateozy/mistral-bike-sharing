"""Where raw feed files are kept: a write-once object store.

Two collector copies fetch the same feed on the same beat and both try to save
it under the same name. The store accepts the first save and refuses the second,
and that refusal means "already done", not an error.
"""

import asyncio
import threading
from typing import Protocol

import google.api_core.exceptions
import google.auth.exceptions
import google.cloud.storage
import google.cloud.storage.retry

# Each HTTP request may take up to REQUEST_TIMEOUT_SECONDS, and retries stop once
# CALL_DEADLINE_SECONDS have passed in all (Google's default retries go on for
# 120 s). The slowest feed fetch takes 37 seconds, so a save that follows it
# normally still ends inside the minute fetch's 55-second run limit, and its
# outcome gets logged.
REQUEST_TIMEOUT_SECONDS = 10
CALL_DEADLINE_SECONDS = 15
# Retrying the upload is safe: if_generation_match=0 makes a repeat a refused no-op.
RETRY = google.cloud.storage.retry.DEFAULT_RETRY.with_timeout(CALL_DEADLINE_SECONDS)

# What a store call raises when the bucket can't be reached, refuses, or the
# program can't prove who it is. A job that must never crash catches these.
# Google's login library has its own error family, separate from its API errors.
STORE_ERRORS = (
    google.api_core.exceptions.GoogleAPIError,
    google.auth.exceptions.GoogleAuthError,
    OSError,
    TimeoutError,
)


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
        """The object's bytes exactly as saved.

        Reading a name that doesn't exist is an error; each store raises its own
        exception type, so read only names you have just listed.
        """
        ...


class GcsObjectStore:
    """An `ObjectStore` on a Google Cloud Storage bucket.

    Google's client is synchronous and may block on the network even while being
    built (it looks up credentials), so every Google call, client creation
    included, runs in a worker thread. The client is made on first use, so
    building this store needs no credentials. Objects are saved as gzip bytes
    with no Content-Encoding, so Google never unzips them on download.
    """

    def __init__(self, bucket_name: str, client: google.cloud.storage.Client | None = None) -> None:
        self.bucket_name = bucket_name
        self._client = client
        self._client_lock = threading.Lock()

    def _bucket(self) -> google.cloud.storage.Bucket:
        """The bucket handle, making the one shared client first if needed (worker thread only)."""
        with self._client_lock:
            if self._client is None:
                # Reading and writing objects needs a bucket name, not a project.
                # `project=None` says so; left out, the client insists on finding
                # one and fails wherever the environment doesn't name it.
                self._client = google.cloud.storage.Client(project=None)
            client = self._client
        return client.bucket(self.bucket_name)

    def _create(self, name: str, data: bytes) -> bool:
        """Blocking body of `create`.

        Google answers 412 when the name is taken. A 412 can also come from a
        retry of an upload that did succeed but whose reply was lost; either way
        the object exists, so False is still right.
        """
        try:
            self._bucket().blob(name).upload_from_string(
                data,
                content_type="application/gzip",
                if_generation_match=0,
                timeout=REQUEST_TIMEOUT_SECONDS,
                retry=RETRY,
            )
        except google.api_core.exceptions.PreconditionFailed:
            return False
        return True

    def _list_names(self, prefix: str, start: str | None, end: str | None) -> list[str]:
        """Blocking body of `list_names`."""
        blobs = self._bucket().list_blobs(
            prefix=prefix,
            start_offset=start,
            end_offset=end,
            timeout=REQUEST_TIMEOUT_SECONDS,
            retry=RETRY,
        )
        return sorted(blob.name for blob in blobs)

    def _read(self, name: str) -> bytes:
        """Blocking body of `read`; raw_download keeps the bytes exactly as saved."""
        return (
            self._bucket()
            .blob(name)
            .download_as_bytes(raw_download=True, timeout=REQUEST_TIMEOUT_SECONDS, retry=RETRY)
        )

    async def create(self, name: str, data: bytes) -> bool:
        """Upload `data` under `name` unless the name is taken; False means it was taken."""
        return await asyncio.to_thread(self._create, name, data)

    async def list_names(
        self, prefix: str, *, start: str | None = None, end: str | None = None
    ) -> list[str]:
        """Names that begin with `prefix`, sorted, with start <= name < end when given."""
        return await asyncio.to_thread(self._list_names, prefix, start, end)

    async def read(self, name: str) -> bytes:
        """The object's bytes exactly as saved; google.api_core.exceptions.NotFound if missing."""
        return await asyncio.to_thread(self._read, name)
