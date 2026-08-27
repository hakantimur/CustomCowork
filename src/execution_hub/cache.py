import hashlib
import json
import time
from pathlib import Path
from typing import Any, Awaitable, Callable


class TTLCache:
    def __init__(self, directory: str, ttl_seconds: int = 300):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.ttl_seconds = ttl_seconds
        self._hits = 0
        self._misses = 0

    def _key(self, tool: str, params: dict) -> str:
        payload = json.dumps({"tool": tool, "params": params}, sort_keys=True, default=str)
        return hashlib.sha256(payload.encode()).hexdigest()

    def _path(self, key: str) -> Path:
        return self.directory / f"{key}.json"

    async def get_or_set(self, tool: str, params: dict, fetch: Callable[[], Awaitable[Any]]) -> Any:
        key = self._key(tool, params)
        path = self._path(key)

        if path.exists():
            entry = json.loads(path.read_text())
            if time.time() - entry["stored_at"] <= self.ttl_seconds:
                self._hits += 1
                return entry["value"]

        self._misses += 1
        value = await fetch()
        path.write_text(json.dumps({"stored_at": time.time(), "value": value}, default=str))
        return value

    def stats(self) -> dict:
        entries = len(list(self.directory.glob("*.json")))
        return {"hits": self._hits, "misses": self._misses, "entries": entries}
