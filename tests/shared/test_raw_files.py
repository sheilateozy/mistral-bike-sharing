"""Object store contract: save once, refuse a second save, read back exact bytes, list by range.

Runs against the in-memory fake always. Runs against a real bucket too when
VELIB_TEST_BUCKET names one (manual only: the commit gate blocks the internet).
"""

import asyncio
import os
import pathlib
import threading
import uuid
from collections.abc import AsyncIterator
from typing import ClassVar, Self

import google.cloud.storage
import pytest

from tests.support.fakes import MemoryObjectStore
from velib.shared.raw_files import GcsObjectStore, ObjectStore

GZIP_BYTES = b"\x1f\x8b\x08\x00raw feed bytes\x00\xff"


@pytest.fixture(params=["memory", "gcs"])
async def contract_store(request: pytest.FixtureRequest) -> AsyncIterator[tuple[ObjectStore, str]]:
    """Each store under test, with a prefix no earlier run has used."""
    prefix = f"contract-test/{uuid.uuid4().hex}/"
    if request.param == "memory":
        yield MemoryObjectStore(), prefix
        return
    bucket = os.environ.get("VELIB_TEST_BUCKET")
    if not bucket:
        pytest.skip("set VELIB_TEST_BUCKET to run the contract against a real bucket")
    yield GcsObjectStore(bucket), prefix


async def test_create_saves_once_and_keeps_the_first_content(
    contract_store: tuple[ObjectStore, str],
) -> None:
    store, prefix = contract_store
    name = f"{prefix}station_status/2026-12-12T14:00:00Z.json.gz"

    assert await store.create(name, GZIP_BYTES) is True
    assert await store.create(name, b"a different second save") is False
    assert await store.read(name) == GZIP_BYTES


async def test_list_names_filters_by_prefix_and_range_sorted(
    contract_store: tuple[ObjectStore, str],
) -> None:
    store, prefix = contract_store
    for minute in ("03", "01", "02", "04"):
        await store.create(f"{prefix}a/{minute}", minute.encode())
    await store.create(f"{prefix}b/02", b"other feed")

    assert await store.list_names(f"{prefix}a/") == [
        f"{prefix}a/{m}" for m in ("01", "02", "03", "04")
    ]
    assert await store.list_names(f"{prefix}a/", start=f"{prefix}a/02", end=f"{prefix}a/04") == [
        f"{prefix}a/02",
        f"{prefix}a/03",
    ]
    assert await store.list_names(f"{prefix}a/", start=f"{prefix}a/03") == [
        f"{prefix}a/03",
        f"{prefix}a/04",
    ]
    assert await store.list_names(f"{prefix}c/") == []


def test_gcs_store_builds_without_credentials_or_network(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    # An eager google.cloud.storage.Client() would fail here, even on a machine with gcloud set up.
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(tmp_path / "missing.json"))

    store = GcsObjectStore("any-bucket-name")

    assert store.bucket_name == "any-bucket-name"


class ThreadRecordingClient:
    """Stands in for google.cloud.storage.Client; notes the thread of every call into Google."""

    made_on: ClassVar[list[str]] = []
    calls_on: ClassVar[list[str]] = []
    second_build_started: ClassVar[threading.Event] = threading.Event()

    projects: ClassVar[list[str | None]] = []

    def __init__(self, project: str | None) -> None:
        # No default: the store must say "no project" itself. Left out, the real
        # client insists on finding one and fails where the environment names none.
        self.projects.append(project)
        self.made_on.append(threading.current_thread().name)
        if len(self.made_on) > 1:
            self.second_build_started.set()
            return
        # Hold the first build open, as the real client's credential lookup does, so
        # that without a lock a second worker thread starts building a client too
        # (and ends this wait at once). With the lock no second build can start, so
        # the wait runs to its timeout.
        self.second_build_started.wait(timeout=0.5)

    def bucket(self, _name: str) -> Self:
        """Return itself, since the fake bucket and blob behave the same."""
        self.calls_on.append(threading.current_thread().name)
        return self

    def blob(self, _name: str) -> Self:
        """Return itself as the blob."""
        self.calls_on.append(threading.current_thread().name)
        return self

    def upload_from_string(self, _data: bytes, **_options: object) -> None:
        """Pretend to upload."""
        self.calls_on.append(threading.current_thread().name)

    def download_as_bytes(self, **_options: object) -> bytes:
        """Pretend to download."""
        self.calls_on.append(threading.current_thread().name)
        return GZIP_BYTES

    def list_blobs(self, **_options: object) -> list[object]:
        """Pretend the bucket is empty."""
        self.calls_on.append(threading.current_thread().name)
        return []


async def test_gcs_store_builds_one_client_and_calls_google_off_the_event_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(google.cloud.storage, "Client", ThreadRecordingClient)
    monkeypatch.setattr(ThreadRecordingClient, "made_on", [])
    monkeypatch.setattr(ThreadRecordingClient, "calls_on", [])
    monkeypatch.setattr(ThreadRecordingClient, "projects", [])
    monkeypatch.setattr(ThreadRecordingClient, "second_build_started", threading.Event())
    store = GcsObjectStore("any-bucket-name")
    loop_thread = threading.current_thread().name

    await asyncio.gather(
        *(store.read(f"name-{i}") for i in range(10)),
        *(store.create(f"name-{i}", GZIP_BYTES) for i in range(10)),
        *(store.list_names("name-") for _ in range(10)),
    )

    assert len(ThreadRecordingClient.made_on) == 1
    assert ThreadRecordingClient.projects == [None]
    assert loop_thread not in ThreadRecordingClient.made_on
    assert ThreadRecordingClient.calls_on
    assert loop_thread not in ThreadRecordingClient.calls_on
