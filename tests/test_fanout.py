import pytest

from execution_hub.errors import ToolError
from execution_hub.fanout import fan_out


@pytest.mark.asyncio
async def test_fan_out_all_succeed():
    async def call(target):
        return f"result-{target}"

    results = await fan_out(["a", "b"], call)

    assert {r["source"]: r["result"] for r in results if r["ok"]} == {
        "a": "result-a",
        "b": "result-b",
    }


@pytest.mark.asyncio
async def test_fan_out_one_failure_does_not_block_others():
    async def call(target):
        if target == "b":
            raise ToolError("Error: b token is invalid")
        return f"result-{target}"

    results = await fan_out(["a", "b", "c"], call)
    by_source = {r["source"]: r for r in results}

    assert by_source["a"]["ok"] is True
    assert by_source["c"]["ok"] is True
    assert by_source["b"]["ok"] is False
    assert by_source["b"]["error"] == "Error: b token is invalid"


@pytest.mark.asyncio
async def test_fan_out_respects_concurrency_cap():
    in_flight = 0
    max_in_flight = 0

    async def call(target):
        nonlocal in_flight, max_in_flight
        in_flight += 1
        max_in_flight = max(max_in_flight, in_flight)
        import asyncio

        await asyncio.sleep(0.01)
        in_flight -= 1
        return target

    await fan_out(["a", "b", "c", "d", "e", "f"], call, concurrency=2)

    assert max_in_flight <= 2
