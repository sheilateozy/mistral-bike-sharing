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


class VirtualClock:
    """A clock for several timer loops at once: time moves only when the test moves it.

    `wait` really waits, until the test moves time past its wake-up or a stop is
    requested. `FakeClock` above jumps time on every wait, which only makes sense
    for a single loop.
    """

    def __init__(self, start: datetime.datetime) -> None:
        self.time = start
        self._sleepers: list[tuple[datetime.datetime, asyncio.Future[None]]] = []
        self._parked = asyncio.Condition()

    def now(self) -> datetime.datetime:
        """The fake current time."""
        return self.time

    async def wait(self, stop: asyncio.Event, seconds: float) -> bool:
        """Wait until time has moved `seconds` on (False), or a stop comes first (True)."""
        if stop.is_set():
            return True
        woken: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        sleeper = (self.time + datetime.timedelta(seconds=seconds), woken)
        self._sleepers.append(sleeper)
        async with self._parked:
            self._parked.notify_all()
        stopped = asyncio.ensure_future(stop.wait())
        try:
            await asyncio.wait({woken, stopped}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            stopped.cancel()
            self._sleepers.remove(sleeper)
        # Time reaching the beat wins over a stop that arrives at the same moment.
        return not woken.done()

    def wake_times(self) -> list[datetime.datetime]:
        """When each waiting loop is due to wake, earliest first."""
        return sorted(wake_at for wake_at, woken in self._sleepers if not woken.done())

    async def until_parked(self, count: int) -> None:
        """Wait until `count` loops are waiting on this clock for a time still to come."""
        async with self._parked:
            await self._parked.wait_for(lambda: len(self.wake_times()) >= count)

    def advance_to(self, moment: datetime.datetime) -> None:
        """Move time to `moment` and wake every loop whose beat has arrived."""
        self.time = moment
        for wake_at, woken in self._sleepers:
            if wake_at <= moment and not woken.done():
                woken.set_result(None)
