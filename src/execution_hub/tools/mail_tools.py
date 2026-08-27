import json
import os
from typing import Literal

import httpx
from mcp.server.fastmcp import Context, FastMCP

from execution_hub.clients.gmail import GmailClient
from execution_hub.config import AppConfig, resolve_default
from execution_hub.errors import ToolError, not_found_error
from execution_hub.fanout import fan_out
from execution_hub.formatting import render

ResponseFormat = Literal["markdown", "json"]


def build_gmail_clients(config: AppConfig, http: httpx.AsyncClient) -> dict[str, GmailClient]:
    clients = {}
    for account in config.gmail.accounts:
        creds = json.loads(os.environ[account.credentials_env])
        clients[account.id] = GmailClient(
            account_id=account.id,
            address=account.address,
            client_id=creds["client_id"],
            client_secret=creds["client_secret"],
            refresh_token=creds["refresh_token"],
            http=http,
        )
    return clients


def _get_client(ctx, account_id: str) -> GmailClient:
    client = ctx.gmail_clients.get(account_id)
    if client is None:
        raise ToolError(not_found_error(f"account '{account_id}'", "Gmail config"))
    return client


def _resolve_account(ctx, account: str | None) -> str:
    if account and account != "all":
        return account
    default = resolve_default(ctx.config.gmail.accounts)
    return default.id


async def _run_single_or_all(ctx, account: str | None, call):
    if account == "all":
        results = await fan_out(list(ctx.gmail_clients.keys()), lambda aid: call(_get_client(ctx, aid)))
        return [r if r["ok"] else {"source": r["source"], "error": r["error"]} for r in results]
    target = _resolve_account(ctx, account)
    client = _get_client(ctx, target)
    return await call(client)


async def mail_list_accounts_impl(ctx, response_format: ResponseFormat = "markdown") -> str:
    async def call(client: GmailClient):
        profile = await client.get_profile()
        return {"account": client.account_id, **profile}

    try:
        results = await fan_out(list(ctx.gmail_clients.keys()), lambda aid: call(_get_client(ctx, aid)))
        data = [r["result"] if r["ok"] else {"account": r["source"], "error": r["error"]} for r in results]
        return render(data, response_format)
    except Exception as exc:  # noqa: BLE001
        return f"Error: unexpected failure listing Gmail accounts — {exc}"


async def mail_search_impl(
    ctx,
    account: str | None,
    query: str,
    after: str | None,
    before: str | None,
    limit: int = 20,
    unread_only: bool = False,
    response_format: ResponseFormat = "markdown",
) -> str:
    async def call(client: GmailClient):
        full_query = f"{query} is:unread" if unread_only else query
        return await client.search(full_query, after, before, limit)

    try:
        data = await _run_single_or_all(ctx, account, call)
        return render(data, response_format)
    except ToolError as exc:
        return exc.message
    except Exception as exc:  # noqa: BLE001
        return f"Error: unexpected failure searching Gmail — {exc}"


async def mail_get_thread_impl(
    ctx, account: str | None, thread_id: str, include_bodies: bool = True, response_format: ResponseFormat = "markdown"
) -> str:
    try:
        target = _resolve_account(ctx, account)
        client = _get_client(ctx, target)
        data = await client.get_thread(thread_id, include_bodies)
        return render(data, response_format)
    except ToolError as exc:
        return exc.message
    except Exception as exc:  # noqa: BLE001
        return f"Error: unexpected failure reading thread — {exc}"


def register_mail_tools(mcp: FastMCP) -> None:
    @mcp.tool()
    async def mail_list_accounts(ctx: Context, response_format: ResponseFormat = "markdown") -> str:
        """Configured Gmail accounts, auth status, token health."""
        return await mail_list_accounts_impl(ctx.request_context.lifespan_context, response_format)

    @mcp.tool()
    async def mail_search(
        ctx: Context,
        query: str,
        account: str | None = None,
        after: str | None = None,
        before: str | None = None,
        limit: int = 20,
        unread_only: bool = False,
        response_format: ResponseFormat = "markdown",
    ) -> str:
        """Search Gmail (one account or 'all', Gmail query syntax): thread id, subject, from, to, date, snippet."""
        return await mail_search_impl(ctx.request_context.lifespan_context, account, query, after, before, limit, unread_only, response_format)

    @mcp.tool()
    async def mail_get_thread(
        ctx: Context, thread_id: str, account: str | None = None, include_bodies: bool = True, response_format: ResponseFormat = "markdown"
    ) -> str:
        """Full thread, bodies as plain text with quoted-reply chains stripped."""
        return await mail_get_thread_impl(ctx.request_context.lifespan_context, account, thread_id, include_bodies, response_format)
