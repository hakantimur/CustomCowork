import os
import time
from typing import Literal

import httpx
from mcp.server.fastmcp import Context, FastMCP

from execution_hub.clients.slack import SlackClient
from execution_hub.config import AppConfig, resolve_default
from execution_hub.errors import ToolError, config_missing_error, not_found_error
from execution_hub.fanout import fan_out
from execution_hub.formatting import render

ResponseFormat = Literal["markdown", "json"]


def build_slack_clients(config: AppConfig, http: httpx.AsyncClient) -> dict[str, SlackClient]:
    clients = {}
    for workspace in config.slack.workspaces:
        token = os.environ[workspace.token_env]
        bot_names = set(config.slack.bot_channels.get(workspace.id, []))
        clients[workspace.id] = SlackClient(
            workspace_id=workspace.id,
            label=workspace.label,
            token=token,
            http=http,
            bot_channel_names=bot_names,
        )
    return clients


def _get_client(ctx, workspace_id: str) -> SlackClient:
    client = ctx.slack_clients.get(workspace_id)
    if client is None:
        raise ToolError(not_found_error(f"workspace '{workspace_id}'", "Slack config"))
    return client


def _resolve_workspace(ctx, workspace: str | None) -> str:
    if workspace == "all":
        raise ToolError(
            "Error: workspace 'all' is not supported for this tool — a channel/thread is "
            "workspace-scoped; pass a single workspace id."
        )
    if workspace:
        return workspace
    default = resolve_default(ctx.config.slack.workspaces)
    return default.id


async def _run_single_or_all(ctx, workspace: str | None, call):
    if workspace == "all":
        results = await fan_out(list(ctx.slack_clients.keys()), lambda wid: call(_get_client(ctx, wid)))
        return [r if r["ok"] else {"source": r["source"], "error": r["error"]} for r in results]
    target = _resolve_workspace(ctx, workspace)
    client = _get_client(ctx, target)
    return await call(client)


async def slack_list_workspaces_impl(ctx, response_format: ResponseFormat = "markdown") -> str:
    async def call(client: SlackClient):
        auth = await client.auth_test()
        return {"workspace": client.workspace_id, **auth}

    try:
        results = await fan_out(list(ctx.slack_clients.keys()), lambda wid: call(_get_client(ctx, wid)))
        data = [r["result"] if r["ok"] else {"workspace": r["source"], "error": r["error"]} for r in results]
        return render(data, response_format)
    except Exception as exc:  # noqa: BLE001
        return f"Error: unexpected failure listing Slack workspaces — {exc}"


async def slack_list_channels_impl(
    ctx,
    workspace: str | None,
    only_member: bool = True,
    include_archived: bool = False,
    exclude_bot_channels: bool = True,
    response_format: ResponseFormat = "markdown",
) -> str:
    async def call(client: SlackClient):
        channels = await client.list_channels(only_member=only_member, include_archived=include_archived)
        if exclude_bot_channels:
            channels = [c for c in channels if not c["is_bot_channel"]]
        return channels

    try:
        data = await _run_single_or_all(ctx, workspace, call)
        return render(data, response_format)
    except ToolError as exc:
        return exc.message
    except Exception as exc:  # noqa: BLE001
        return f"Error: unexpected failure listing channels — {exc}"


async def slack_read_channel_impl(
    ctx,
    workspace: str | None,
    channel: str,
    since: str | None,
    until: str | None,
    limit: int = 50,
    include_bots: bool = False,
    response_format: ResponseFormat = "markdown",
) -> str:
    async def call(client: SlackClient):
        channel_id = await client.resolve_channel(channel)
        return await client.read_channel(channel_id, since, until, limit, include_bots)

    try:
        target = _resolve_workspace(ctx, workspace)
        client = _get_client(ctx, target)
        data = await call(client)
        return render(data, response_format)
    except ToolError as exc:
        return exc.message
    except Exception as exc:  # noqa: BLE001
        return f"Error: unexpected failure reading channel — {exc}"


async def slack_read_thread_impl(
    ctx, workspace: str | None, channel: str, thread_ts: str, response_format: ResponseFormat = "markdown"
) -> str:
    try:
        target = _resolve_workspace(ctx, workspace)
        client = _get_client(ctx, target)
        channel_id = await client.resolve_channel(channel)
        data = await client.read_thread(channel_id, thread_ts)
        return render(data, response_format)
    except ToolError as exc:
        return exc.message
    except Exception as exc:  # noqa: BLE001
        return f"Error: unexpected failure reading thread — {exc}"


async def slack_search_impl(
    ctx,
    workspace: str | None,
    query: str,
    after: str | None = None,
    before: str | None = None,
    limit: int = 20,
    response_format: ResponseFormat = "markdown",
) -> str:
    async def call(client: SlackClient):
        return await client.search(query, after, before, limit)

    try:
        data = await _run_single_or_all(ctx, workspace, call)
        return render(data, response_format)
    except ToolError as exc:
        return exc.message
    except Exception as exc:  # noqa: BLE001
        return f"Error: unexpected failure searching Slack — {exc}"


def find_unanswered(mentions: list[dict], user_ids: set[str], now_ts: float) -> list[dict]:
    """A mention counts as answered if ANY of the identity's user ids replied
    in-thread after it — one person can hold several ids across a workspace."""
    unanswered = []
    for mention in mentions:
        mention_ts = float(mention["ts"])
        replied = any(
            reply["author"].get("id") in user_ids and float(reply["ts"]) > mention_ts
            for reply in mention.get("thread_replies", [])
        )
        if not replied:
            unanswered.append({**mention, "waiting_days": (now_ts - mention_ts) / 86400})
    return unanswered


async def slack_unanswered_mentions_impl(
    ctx, workspace: str | None, since: str | None, user: str | None, response_format: ResponseFormat = "markdown"
) -> str:
    async def call(client: SlackClient):
        if user:
            target_ids = [user]
        else:
            target_ids = list(ctx.config.identity.slack_user_ids.get(client.workspace_id, []))
            if not target_ids:
                raise ToolError(
                    config_missing_error(
                        f"no identity.slack_user_ids configured for workspace '{client.workspace_id}'"
                    )
                )
        query = " OR ".join(f"<@{uid}>" for uid in target_ids)
        matches = await client.search(query, after=since, before=None, limit=50)
        enriched = []
        for match in matches:
            thread_ts = match.get("thread_ts", match["ts"])
            try:
                thread = await client.read_thread(match.get("channel_id", ""), thread_ts)
            except ToolError:
                # One unreadable thread (deleted message, DM the token can't see)
                # must not sink the other matches — skip just this one.
                continue
            enriched.append({**match, "thread_replies": thread["replies"]})
        return find_unanswered(enriched, set(target_ids), now_ts=time.time())

    try:
        data = await _run_single_or_all(ctx, workspace, call)
        return render(data, response_format)
    except ToolError as exc:
        return exc.message
    except Exception as exc:  # noqa: BLE001
        return f"Error: unexpected failure finding unanswered mentions — {exc}"


def summarize_channel_activity(channel: dict, messages: list[dict]) -> dict:
    humans = [m for m in messages if m["author"]["name"] != "bot"]
    bots = [m for m in messages if m["author"]["name"] == "bot"]
    participants = {m["author"]["id"] for m in humans}

    if humans:
        status = "active"
        last_human_ts = max(humans, key=lambda m: float(m["ts"]))["ts"]
    elif bots:
        status = "bot_only"
        last_human_ts = None
    else:
        status = "quiet"
        last_human_ts = None

    return {
        "channel": channel["name"],
        "human_count": len(humans),
        "bot_count": len(bots),
        "participants": len(participants),
        "last_human_ts": last_human_ts,
        "status": status,
    }


async def slack_activity_digest_impl(
    ctx, workspace: str | None, since: str | None, response_format: ResponseFormat = "markdown"
) -> str:
    async def call(client: SlackClient):
        channels = await client.list_channels(include_archived=False)
        digest = []
        for channel in channels:
            messages = await client.read_channel(channel["id"], since=since, until=None, limit=200, include_bots=True)
            digest.append(summarize_channel_activity(channel, messages))
        return digest

    try:
        data = await _run_single_or_all(ctx, workspace, call)
        return render(data, response_format)
    except ToolError as exc:
        return exc.message
    except Exception as exc:  # noqa: BLE001
        return f"Error: unexpected failure building activity digest — {exc}"


def register_slack_tools(mcp: FastMCP) -> None:
    @mcp.tool()
    async def slack_list_workspaces(ctx: Context, response_format: ResponseFormat = "markdown") -> str:
        """Configured Slack workspaces, auth status, authenticated user per workspace."""
        return await slack_list_workspaces_impl(ctx.request_context.lifespan_context, response_format)

    @mcp.tool()
    async def slack_list_channels(
        ctx: Context,
        workspace: str | None = None,
        only_member: bool = True,
        include_archived: bool = False,
        exclude_bot_channels: bool = True,
        response_format: ResponseFormat = "markdown",
    ) -> str:
        """Channels in one workspace or 'all': id, name, purpose, member count, is_bot_channel."""
        return await slack_list_channels_impl(
            ctx.request_context.lifespan_context, workspace, only_member, include_archived, exclude_bot_channels, response_format
        )

    @mcp.tool()
    async def slack_read_channel(
        ctx: Context,
        channel: str,
        workspace: str | None = None,
        since: str | None = None,
        until: str | None = None,
        limit: int = 50,
        include_bots: bool = False,
        response_format: ResponseFormat = "markdown",
    ) -> str:
        """Messages in a channel (id or #name): author, text (truncated), ts, thread reply count."""
        return await slack_read_channel_impl(
            ctx.request_context.lifespan_context, workspace, channel, since, until, limit, include_bots, response_format
        )

    @mcp.tool()
    async def slack_read_thread(
        ctx: Context, channel: str, thread_ts: str, workspace: str | None = None, response_format: ResponseFormat = "markdown"
    ) -> str:
        """Parent message plus all replies in a thread."""
        return await slack_read_thread_impl(ctx.request_context.lifespan_context, workspace, channel, thread_ts, response_format)

    @mcp.tool()
    async def slack_search(
        ctx: Context,
        query: str,
        workspace: str | None = None,
        after: str | None = None,
        before: str | None = None,
        limit: int = 20,
        response_format: ResponseFormat = "markdown",
    ) -> str:
        """Search Slack (one workspace or 'all'): channel, author, ts, permalink per match."""
        return await slack_search_impl(ctx.request_context.lifespan_context, workspace, query, after, before, limit, response_format)

    @mcp.tool()
    async def slack_unanswered_mentions(
        ctx: Context,
        workspace: str | None = None,
        since: str | None = None,
        user: str | None = None,
        response_format: ResponseFormat = "markdown",
    ) -> str:
        """Messages mentioning the user (or direct questions) with no reply from
        them since, across one workspace or 'all'. Includes waiting-time in days."""
        return await slack_unanswered_mentions_impl(ctx.request_context.lifespan_context, workspace, since, user, response_format)

    @mcp.tool()
    async def slack_activity_digest(
        ctx: Context, workspace: str | None = None, since: str | None = None, response_format: ResponseFormat = "markdown"
    ) -> str:
        """Per channel: human/bot message counts, distinct participants, last
        human message ts, status (active/quiet/bot_only). One workspace or 'all'."""
        return await slack_activity_digest_impl(ctx.request_context.lifespan_context, workspace, since, response_format)
