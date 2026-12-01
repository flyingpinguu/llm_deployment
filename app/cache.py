"""Point 2: a tiny in-memory cache with a time-to-live (TTL).

This cache is PROCESS-LOCAL: it lives in one Python process's memory. Two server
instances would each have their own cache (and duplicate provider calls), and a
restart empties it. A shared cache (e.g. Redis) would fix that, but is not needed for one instance.
"""

import hashlib
import json
import time
from collections import OrderedDict

from app.models import GenerateRequest, ProviderResult


def make_key(
    model: str, request: GenerateRequest, *, provider: str = "", policy: str = ""
) -> str:
    # Include the approved policy so changing it cannot reuse an old answer.
    raw = json.dumps(
        {
            "model": model,
            "provider": provider,
            "policy": policy,
            **request.model_dump(),
        },
        sort_keys=True,
    )
    return hashlib.sha256(raw.encode()).hexdigest()


class TTLCache:
    def __init__(self, ttl_seconds: float, max_entries: int = 1024) -> None:
        if ttl_seconds <= 0 or max_entries < 1:
            raise ValueError("Cache TTL and capacity must be positive")
        self.ttl = ttl_seconds
        self.max_entries = max_entries
        self.items: OrderedDict[str, tuple[float, ProviderResult]] = OrderedDict()

    def get(self, key: str) -> ProviderResult | None:
        entry = self.items.get(key)
        if entry is None:
            return None
        expires_at, result = entry
        if time.monotonic() >= expires_at:  # too old -> treat as a miss
            del self.items[key]
            return None
        self.items.move_to_end(key)
        return result

    def set(self, key: str, result: ProviderResult) -> None:
        now = time.monotonic()
        for expired in [
            key for key, (expiry, _) in self.items.items() if expiry <= now
        ]:
            del self.items[expired]
        self.items[key] = (now + self.ttl, result)
        self.items.move_to_end(key)
        while len(self.items) > self.max_entries:
            self.items.popitem(last=False)
