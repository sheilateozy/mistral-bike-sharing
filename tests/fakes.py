"""In-memory stand-ins for outside services and the clock, shared by all tests."""

import asyncio
import datetime


class MemoryObjectStore:
    """An `ObjectStore` held in a dict, with the same write-once rules as the real bucket."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    async def create(self, name: str, data: bytes) -> bool:
        """Save `data` under `name` unless the name is taken; False means it was taken."""
        if name in self.objects:
            return False
        self.objects[name] = bytes(data)
        return True

    async def list_names(
        self, prefix: str, *, start: str | None = None, end: str | None = None
    ) -> list[str]:
        """Names that begin with `prefix`, sorted, with start <= name < end when given."""
        return sorted(
            name
            for name in self.objects
            if name.startswith(prefix)
            and (start is None or name >= start)
            and (end is None or name < end)
        )

    async def read(self, name: str) -> bytes:
        """The saved bytes; KeyError if there is no such object."""
        return self.objects[name]


class FakeClock:
    """A clock tests control: waiting moves time forward at once, with no real delay."""

    def __init__(self, start: datetime.datetime) -> None:
        self.time = start

    def now(self) -> datetime.datetime:
        """The fake current time."""
        return self.time

    async def wait(self, stop: asyncio.Event, seconds: float) -> bool:
        """Jump forward by `seconds`, unless a stop was already requested."""
        if stop.is_set():
            return True
        self.time += datetime.timedelta(seconds=seconds)
        return False
