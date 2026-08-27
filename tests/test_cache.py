import asyncio

import pytest

from execution_hub.cache import TTLCache


@pytest.mark.asyncio
async def test_miss_then_hit(tmp_path):
    cache = TTLCache(directory=str(tmp_path), ttl_seconds=300)
    calls = []

    async def fetch():
        calls.append(1)
        return {"value": 42}

    first = await cache.get_or_set("tool_a", {"x": 1}, fetch)
    second = await cache.get_or_set("tool_a", {"x": 1}, fetch)

    assert first == {"value": 42}
    assert second == {"value": 42}
    assert len(calls) == 1  # fetch only called once


@pytest.mark.asyncio
async def test_different_params_different_key(tmp_path):
    cache = TTLCache(directory=str(tmp_path), ttl_seconds=300)
    calls = []

    async def fetch():
        calls.append(1)
        return {"n": len(calls)}

    await cache.get_or_set("tool_a", {"x": 1}, fetch)
    await cache.get_or_set("tool_a", {"x": 2}, fetch)

    assert len(calls) == 2


@pytest.mark.asyncio
async def test_expired_entry_refetches(tmp_path):
    cache = TTLCache(directory=str(tmp_path), ttl_seconds=0)
    calls = []

    async def fetch():
        calls.append(1)
        return {"n": len(calls)}

    await cache.get_or_set("tool_a", {"x": 1}, fetch)
    await asyncio.sleep(0.01)
    await cache.get_or_set("tool_a", {"x": 1}, fetch)

    assert len(calls) == 2


@pytest.mark.asyncio
async def test_stats_track_hits_and_misses(tmp_path):
    cache = TTLCache(directory=str(tmp_path), ttl_seconds=300)

    async def fetch():
        return {"n": 1}

    await cache.get_or_set("tool_a", {}, fetch)  # miss
    await cache.get_or_set("tool_a", {}, fetch)  # hit

    stats = cache.stats()
    assert stats["hits"] == 1
    assert stats["misses"] == 1
    assert stats["entries"] == 1
