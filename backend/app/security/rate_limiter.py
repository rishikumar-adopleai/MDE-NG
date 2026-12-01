from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from math import ceil
from threading import Lock
from time import monotonic

from app.security.errors import SecurityRejection


@dataclass
class Bucket:
    reset_at: float
    requests: int = 0


class RateLimiter:
    """Fixed windows with a bounded, separate key space for each policy."""

    def __init__(self, capacity: int, clock: Callable[[], float] = monotonic):
        self.capacity = capacity
        self.clock = clock
        self._buckets: dict[str, OrderedDict[str, Bucket]] = {}
        self._lock = Lock()

    def check(self, policy: str, key: str, limit: int, seconds: int = 60) -> None:
        with self._lock:
            now = self.clock()
            for entries in self._buckets.values():
                while entries and next(iter(entries.values())).reset_at <= now:
                    entries.popitem(last=False)

            entries = self._buckets.setdefault(policy, OrderedDict())
            bucket = entries.get(key)
            if bucket is None and len(entries) < self.capacity:
                bucket = entries[key] = Bucket(now + seconds)
            if bucket is not None and bucket.requests < limit:
                bucket.requests += 1
                return

            retry_at = (bucket or next(iter(entries.values()))).reset_at
            wait = max(1, ceil(retry_at - now))
        raise SecurityRejection(
            429,
            f"rate_{policy}",
            "Too many requests. Wait and try again.",
            {"Retry-After": str(wait)},
        )
