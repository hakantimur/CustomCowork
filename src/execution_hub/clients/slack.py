import asyncio
import re
from datetime import datetime, timedelta, timezone

import httpx

from execution_hub.errors import (
    ToolError,
    auth_error,
    not_found_error,
    rate_limited_error,
    scope_error,
    timeout_error,
)
from execution_hub.formatting import truncate
from execution_hub.health import ClientHealth

SLACK_API_BASE = "https://slack.com/api"

_AUTH_ERRORS = {"invalid_auth", "token_revoked", "account_inactive", "token_expired"}

_RELATIVE_DURATION_RE = re.compile(r"^(\d+)([dh])$")


class SlackClient:
    def __init__(
        self,
        workspace_id: str,
        label: str,
        token: str,
        http: httpx.AsyncClient,
        bot_channel_names: set[str],
    ):
        self.workspace_id = workspace_id
        self.label = label
        self.token = token
        self.http = http
        self.bot_channel_names = bot_channel_names
        self.health = ClientHealth()
        self._semaphore = asyncio.Semaphore(4)
        self._user_cache: dict[str, dict] = {}
        self._channel_cache: list[dict] | None = None
        self._bot_channel_ids: set[str] = set()

    async def _call(self, method: str, params: dict) -> dict:
        async with self._semaphore:
            attempt = 0
            while True:
                attempt += 1
                try:
                    response = await self.http.post(
                        f"{SLACK_API_BASE}/{method}",
                        data=params,
                        headers={"Authorization": f"Bearer {self.token}"},
                    )
                except httpx.TimeoutException as exc:
                    self.health.record_error(str(exc))
                    raise ToolError(timeout_error("Slack")) from exc

                if response.status_code == 429:
                    if attempt >= 3:
                        message = rate_limited_error("Slack")
                        self.health.record_error(message)
                        raise ToolError(message)
                    retry_after = float(response.headers.get("Retry-After", 2**attempt))
                    await asyncio.sleep(retry_after)
                    continue

                body = response.json()
                if not body.get("ok", False):
                    message = self._error_message(body.get("error", "unknown_error"), body)
                    self.health.record_error(message)
                    raise ToolError(message)

                self.health.record_success()
                return body

    def _error_message(self, error: str, body: dict) -> str:
        if error in _AUTH_ERRORS:
            return auth_error(self.label)
        if error == "missing_scope":
            return scope_error(self.label, body.get("needed", "unknown"))
        if error in ("channel_not_found", "thread_not_found"):
            return not_found_error(body.get("error", error), self.label)
        return f"Error: Slack call failed for {self.label}: {error}"

    async def auth_test(self) -> dict:
        body = await self._call("auth.test", {})
        return {"user": body["user"], "user_id": body["user_id"], "team": body["team"]}

    async def list_channels(self, only_member: bool = True, include_archived: bool = False) -> list[dict]:
        types = "public_channel,private_channel,im,mpim" if only_member else "public_channel,private_channel"
        body = await self._call(
            "conversations.list",
            {"types": types, "exclude_archived": str(not include_archived).lower(), "limit": 200},
        )
        channels = []
        for raw in body.get("channels", []):
            channels.append(
                {
                    "id": raw["id"],
                    "name": raw.get("name", raw["id"]),
                    "purpose": raw.get("purpose", {}).get("value", ""),
                    "num_members": raw.get("num_members", 0),
                    "is_archived": raw.get("is_archived", False),
                    "is_bot_channel": raw.get("name") in self.bot_channel_names,
                }
            )
        self._channel_cache = channels
        self._bot_channel_ids = {c["id"] for c in channels if c["is_bot_channel"]}
        return channels

    async def resolve_channel(self, channel: str) -> str:
        if not channel.startswith("#"):
            return channel
        name = channel[1:]
        channels = self._channel_cache or await self.list_channels(include_archived=True)
        for c in channels:
            if c["name"] == name:
                return c["id"]
        raise ToolError(not_found_error(f"channel {channel}", self.label))

    async def get_user(self, user_id: str) -> dict:
        if user_id in self._user_cache:
            return self._user_cache[user_id]
        body = await self._call("users.info", {"user": user_id})
        user = body["user"]
        email = user.get("profile", {}).get("email", "")
        domain = email.split("@")[-1] if "@" in email else ""
        result = {"id": user["id"], "name": user.get("name", user_id), "email_domain": domain}
        self._user_cache[user_id] = result
        return result

    def is_bot_message(self, message: dict, channel_id: str) -> bool:
        if message.get("bot_id"):
            return True
        if message.get("subtype") in ("bot_message", "channel_join", "channel_leave"):
            return True
        return False

    async def _describe_author(self, message: dict) -> dict:
        if message.get("bot_id"):
            return {"id": message["bot_id"], "name": "bot"}
        user_id = message.get("user")
        if not user_id:
            return {"id": "unknown", "name": "unknown"}
        user = await self.get_user(user_id)
        return {"id": user["id"], "name": user["name"]}

    def _parse_duration_or_iso(self, value: str) -> datetime:
        """Parse a relative duration ('7d', '24h') or an ISO date/datetime into
        an aware UTC datetime. Naive input is read as UTC; aware input is
        converted to UTC."""
        match = _RELATIVE_DURATION_RE.match(value)
        if match:
            amount = int(match.group(1))
            unit = match.group(2)
            delta = timedelta(days=amount) if unit == "d" else timedelta(hours=amount)
            return datetime.now(timezone.utc) - delta
        try:
            dt = datetime.fromisoformat(value)
        except ValueError as exc:
            raise ToolError(
                f"Error: invalid date/duration '{value}' for Slack — use an ISO date "
                "(e.g. '2026-08-01') or a relative duration (e.g. '7d', '24h')."
            ) from exc
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)

    def _to_slack_ts(self, value: str | None) -> str | None:
        """Unix-epoch string, the format conversations.history oldest/latest wants."""
        if value is None:
            return None
        return str(self._parse_duration_or_iso(value).timestamp())

    def _to_slack_date(self, value: str) -> str:
        """YYYY-MM-DD, the format search.messages' after:/before: modifiers want."""
        return self._parse_duration_or_iso(value).strftime("%Y-%m-%d")

    def _render_message(self, message: dict, author: dict) -> dict:
        return {
            "author": author,
            "text": truncate(message.get("text", "")),
            "ts": message["ts"],
            "thread_reply_count": message.get("reply_count", 0),
        }

    async def read_channel(
        self,
        channel_id: str,
        since: str | None,
        until: str | None,
        limit: int = 50,
        include_bots: bool = False,
    ) -> list[dict]:
        params = {"channel": channel_id, "limit": limit}
        if since:
            params["oldest"] = self._to_slack_ts(since)
        if until:
            params["latest"] = self._to_slack_ts(until)
        body = await self._call("conversations.history", params)

        results = []
        for message in body.get("messages", []):
            if not include_bots and self.is_bot_message(message, channel_id):
                continue
            author = await self._describe_author(message)
            results.append(self._render_message(message, author))
        return results

    async def read_thread(self, channel_id: str, thread_ts: str) -> dict:
        body = await self._call("conversations.replies", {"channel": channel_id, "ts": thread_ts})
        messages = body.get("messages", [])
        if not messages:
            raise ToolError(not_found_error(f"thread {thread_ts}", self.label))

        rendered = []
        for message in messages:
            author = await self._describe_author(message)
            rendered.append(self._render_message(message, author))
        return {"parent": rendered[0], "replies": rendered[1:]}

    async def search(self, query: str, after: str | None, before: str | None, limit: int = 20) -> list[dict]:
        full_query = query
        if after:
            full_query += f" after:{self._to_slack_date(after)}"
        if before:
            full_query += f" before:{self._to_slack_date(before)}"
        body = await self._call("search.messages", {"query": full_query, "count": limit})

        results = []
        for match in body.get("messages", {}).get("matches", []):
            results.append(
                {
                    "channel": match.get("channel", {}).get("name", match.get("channel", {}).get("id", "")),
                    "channel_id": match.get("channel", {}).get("id", ""),
                    "author": match.get("username") or match.get("user", ""),
                    "ts": match["ts"],
                    "text": truncate(match.get("text", "")),
                    "permalink": match.get("permalink", ""),
                }
            )
        return results
