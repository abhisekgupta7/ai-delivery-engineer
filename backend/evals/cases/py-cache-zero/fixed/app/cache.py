import time
from collections.abc import Callable
from typing import Any


class TTLCache:
    def __init__(
        self,
        ttl_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl = ttl_seconds
        self._clock = clock
        self._items: dict[str, tuple[float, Any]] = {}

    def set(self, key: str, value: Any) -> None:
        self._items[key] = (self._clock() + self._ttl, value)

    def get(self, key: str) -> Any | None:
        """Return the cached value, or None when missing or expired."""
        item = self._items.get(key)
        if item is None or item[0] <= self._clock():
            self._items.pop(key, None)
            return None
        return item[1]

    def get_or_load(self, key: str, load: Callable[[], Any]) -> Any:
        """Return the cached value, calling load only when it is missing."""
        value = self.get(key)
        if value is None:
            value = load()
            self.set(key, value)
        return value
