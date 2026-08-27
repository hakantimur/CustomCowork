import json
import os
import re
import time
from email.utils import parsedate_to_datetime
from typing import Literal

import httpx
from mcp.server.fastmcp import Context, FastMCP

from execution_hub.clients.gmail import GmailClient
from execution_hub.config import AppConfig, resolve_default
from execution_hub.errors import ToolError, not_found_error
from execution_hub.fanout import fan_out
from execution_hub.formatting import render

ResponseFormat = Literal["markdown", "json"]

_EMAIL_RE = re.compile(r"<([^>]+)>")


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
    if account == "all":
        raise ToolError(
            "Error: account 'all' is not supported for this tool — a thread is "
            "account-scoped; pass a single account id."
        )
    if account:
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


def extract_email(header_value: str) -> str:
    match = _EMAIL_RE.search(header_value)
    email = match.group(1) if match else header_value
    return email.strip().lower()


def parse_date_ts(date_header: str) -> float | None:
    try:
        return parsedate_to_datetime(date_header).timestamp()
    except (TypeError, ValueError):
        return None


def find_unanswered_threads(threads: list[dict], own_addresses: set[str], now_ts: float) -> list[dict]:
    own = {a.lower() for a in own_addresses}
    unanswered = []
    for thread in threads:
        last = thread["last_message"]
        if extract_email(last["from"]) in own:
            continue
        age_seconds = now_ts - last["date_ts"]
        if age_seconds < 86400:
            continue
        unanswered.append({**thread, "waiting_days": age_seconds / 86400})
    return unanswered


async def mail_unanswered_impl(
    ctx, account: str | None, since: str | None, limit: int = 20, response_format: ResponseFormat = "markdown"
) -> str:
    async def call(client: GmailClient):
        query = f"in:inbox newer_than:{since or '7d'}"
        matches = await client.search(query, after=None, before=None, limit=limit)
        threads = []
        for match in matches:
            thread = await client.get_thread(match["thread_id"], include_bodies=False)
            if not thread["messages"]:
                continue
            last = thread["messages"][-1]
            date_ts = parse_date_ts(last["date"])
            if date_ts is None:
                continue
            threads.append(
                {
                    "thread_id": thread["thread_id"],
                    "subject": last["subject"],
                    "last_message": {"from": last["from"], "date_ts": date_ts},
                }
            )
        return find_unanswered_threads(threads, set(ctx.config.identity.email_addresses), now_ts=time.time())

    try:
        data = await _run_single_or_all(ctx, account, call)
        return render(data, response_format)
    except ToolError as exc:
        return exc.message
    except Exception as exc:  # noqa: BLE001
        return f"Error: unexpected failure finding unanswered mail — {exc}"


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

    @mcp.tool()
    async def mail_unanswered(
        ctx: Context, account: str | None = None, since: str | None = None, limit: int = 20, response_format: ResponseFormat = "markdown"
    ) -> str:
        """Threads whose newest message is inbound (not from identity.email_addresses)
        and older than 24h. One account or 'all'. Includes waiting-time in days."""
        return await mail_unanswered_impl(ctx.request_context.lifespan_context, account, since, limit, response_format)
