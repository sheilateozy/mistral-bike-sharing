"""Object store contract: save once, refuse a second save, read back exact bytes, list by range.

Runs against the in-memory fake always. Runs against a real bucket too when
VELIB_TEST_BUCKET names one (manual only: the commit gate blocks the internet).
"""

import os
import uuid
from collections.abc import AsyncIterator

import pytest

from tests.fakes import MemoryObjectStore
from velib.storage import GcsObjectStore, ObjectStore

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


def test_gcs_store_builds_without_credentials_or_network() -> None:
    store = GcsObjectStore("any-bucket-name")
    assert store.bucket_name == "any-bucket-name"
