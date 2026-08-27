from typing import Literal

from mcp.server.fastmcp import Context, FastMCP

from execution_hub.formatting import render
from execution_hub.health import ClientHealth


async def hub_health_impl(ctx, response_format: Literal["markdown", "json"] = "markdown") -> str:
    try:
        app_ctx = ctx if hasattr(ctx, "config") else ctx.request_context.lifespan_context
        config = app_ctx.config

        slack_entries = [
            {"id": ws.id, **_health_for(app_ctx.slack_clients, ws.id)}
            for ws in config.slack.workspaces
        ]
        gmail_entries = [
            {"id": acc.id, **_health_for(app_ctx.gmail_clients, acc.id)}
            for acc in config.gmail.accounts
        ]
        github_entries = [
            {"id": org.id, **_health_for(app_ctx.github_clients, org.id)}
            for org in config.github.orgs
        ]

        data = {
            "slack": slack_entries,
            "gmail": gmail_entries,
            "github": github_entries,
            "cache": app_ctx.cache.stats(),
        }
        return render(data, response_format)
    except Exception as exc:  # noqa: BLE001 - hub_health must never raise
        return f"Error: hub_health could not assemble a status report — {exc}"


def _health_for(registry: dict, target_id: str) -> dict:
    client = registry.get(target_id)
    if client is None:
        return ClientHealth(configured=True, authenticated=False).to_dict()
    return client.health.to_dict()


def register_hub_tools(mcp: FastMCP) -> None:
    @mcp.tool()
    async def hub_health(
        ctx: Context, response_format: Literal["markdown", "json"] = "markdown"
    ) -> str:
        """Per-integration status: configured, authenticated, last successful
        call, last error, cache stats. Never raises — use this tool first when
        any other tool looks broken."""
        return await hub_health_impl(ctx.request_context.lifespan_context, response_format)
