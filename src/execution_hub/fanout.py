import asyncio
from typing import Any, Awaitable, Callable

from execution_hub.errors import ToolError


async def fan_out(
    targets: list[str],
    call: Callable[[str], Awaitable[Any]],
    concurrency: int = 4,
) -> list[dict]:
    semaphore = asyncio.Semaphore(concurrency)

    async def _run(target: str) -> dict:
        async with semaphore:
            try:
                result = await call(target)
                return {"source": target, "ok": True, "result": result}
            except ToolError as exc:
                return {"source": target, "ok": False, "error": exc.message}
            except Exception as exc:  # noqa: BLE001 - fan-out must never propagate
                return {"source": target, "ok": False, "error": str(exc)}

    return await asyncio.gather(*(_run(t) for t in targets))
