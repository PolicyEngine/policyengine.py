import logging
from collections import OrderedDict
from typing import Generic, Optional, TypeVar

import psutil

logger = logging.getLogger(__name__)

_MEMORY_THRESHOLDS_GIB = [16, 32]
_warned_thresholds: set[int] = set()

T = TypeVar("T")


class LRUCache(Generic[T]):
    """Least-recently-used cache with configurable size limit and memory monitoring."""

    def __init__(self, max_size: int = 100):
        self._max_size = max_size
        self._cache: OrderedDict[str, T] = OrderedDict()

    def get(self, key: str) -> Optional[T]:
        """Get item from cache, marking it as recently used."""
        if key not in self._cache:
            return None
        self._cache.move_to_end(key)
        return self._cache[key]

    def add(self, key: str, value: T) -> None:
        """Store or replace a value and mark its key as most recently used.

        A new key evicts the least recently used entry if the cache is full.
        """
        if key in self._cache:
            self._cache[key] = value
            self._cache.move_to_end(key)
        else:
            self._cache[key] = value
            if len(self._cache) > self._max_size:
                self._cache.popitem(last=False)

        self._check_memory_usage()

    def clear(self) -> None:
        """Clear all items from cache."""
        self._cache.clear()
        _warned_thresholds.clear()

    def __len__(self) -> int:
        return len(self._cache)

    def _check_memory_usage(self) -> None:
        """Check memory usage and warn at threshold crossings."""
        process = psutil.Process()
        memory_gb = process.memory_info().rss / (1024**3)

        for threshold in _MEMORY_THRESHOLDS_GIB:
            if memory_gb >= threshold and threshold not in _warned_thresholds:
                logger.warning(
                    f"Memory usage has reached {memory_gb:.2f} GiB "
                    f"(threshold: {threshold} GiB). "
                    f"Cache contains {len(self._cache)} items."
                )
                _warned_thresholds.add(threshold)
