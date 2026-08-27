from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

import httpx
from mcp.server.fastmcp import FastMCP

from execution_hub.cache import TTLCache
from execution_hub.config import AppConfig, load_config
from execution_hub.tools.github_tools import build_github_clients, register_github_tools
from execution_hub.tools.hub_tools import register_hub_tools
from execution_hub.tools.mail_tools import build_gmail_clients, register_mail_tools
from execution_hub.tools.slack_tools import build_slack_clients, register_slack_tools

CONFIG: AppConfig = load_config()


@dataclass
class AppContext:
    config: AppConfig
    cache: TTLCache
    slack_clients: dict[str, Any] = field(default_factory=dict)
    gmail_clients: dict[str, Any] = field(default_factory=dict)
    github_clients: dict[str, Any] = field(default_factory=dict)


@asynccontextmanager
async def app_lifespan(server: FastMCP) -> AsyncIterator[AppContext]:
    cache = TTLCache(directory=CONFIG.cache.directory, ttl_seconds=CONFIG.cache.ttl_seconds)
    http = httpx.AsyncClient(timeout=30.0)
    ctx = AppContext(config=CONFIG, cache=cache)
    ctx.slack_clients = build_slack_clients(CONFIG, http)
    ctx.gmail_clients = build_gmail_clients(CONFIG, http)
    ctx.github_clients = build_github_clients(CONFIG, http)
    try:
        yield ctx
    finally:
        await http.aclose()


mcp = FastMCP(
    "execution-hub",
    lifespan=app_lifespan,
    host=CONFIG.server.host,
    port=CONFIG.server.port,
)
register_hub_tools(mcp)
register_slack_tools(mcp)
register_mail_tools(mcp)
register_github_tools(mcp)


def main() -> None:
    if CONFIG.server.transport == "stdio":
        mcp.run(transport="stdio")
    else:
        mcp.run(transport="streamable-http")


if __name__ == "__main__":
    main()
