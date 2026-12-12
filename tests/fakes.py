"""In-memory stand-ins for outside services, shared by all tests."""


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
