# execution-hub — Slack Subsystem Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement the multi-workspace Slack client and all seven Slack tools from spec §6.1, wired into the FastMCP server built by the Foundation plan.

**Architecture:** One `SlackClient` instance per configured workspace (using **User OAuth Tokens**, not bot tokens — `search.messages` requires it, per spec §5.1), all sharing one `httpx.AsyncClient`. Each client owns retry/backoff on 429, a per-workspace concurrency cap of 4, its own `ClientHealth`, and a small in-memory cache for channel-name→id and user-id→profile lookups (on top of the shared `TTLCache` for tool-level results). Business logic for the two workflow tools (`slack_unanswered_mentions`, `slack_activity_digest`) is written as pure functions over plain message dicts so it is unit-testable without live Slack calls or `httpx.MockTransport` fixtures.

**Tech Stack:** `httpx.AsyncClient` (raw REST against `slack.com/api`, no `slack_sdk` dependency — keeps every client on the same shared-transport pattern per spec §7), `pytest` + `pytest-asyncio`, `httpx.MockTransport` for client tests.

**Spec:** [execution-hub-spec.md](../../../execution-hub-spec.md) — this plan implements §6.1 (Slack tool table), the Slack rows of §5.1 (credential setup — documented in this plan's README task, executed by Hakan), §8 error rows, and the Slack-specific rate-limit/truncation/bot-detection rules under §6.1 and §9.

**Prerequisite:** `docs/superpowers/plans/2026-08-27-execution-hub-01-foundation.md` complete — this plan imports `AppContext`, `TTLCache`, `ClientHealth`, `fan_out`, `errors.py` helpers, and `formatting.py` helpers from it, and modifies `server.py`.

## Global Constraints

- **User tokens only** (`xoxp-…`), never bot tokens — `search.messages` and channel access without per-channel bot invites both require it (spec §5.1).
- Any single message body longer than **1500 characters** must be truncated with `…[truncated, N chars total]` (spec §6.1) — reuse `formatting.truncate()`, do not reimplement.
- Bot detection: a message is a bot message if it has `bot_id`, or `subtype` in (`bot_message`, `channel_join`, `channel_leave`), or its channel is listed in `config.slack.bot_channels[workspace_id]` (spec §6.1).
- Concurrency cap: **max 4 requests in flight per workspace** (spec §9). Retry 429 with exponential backoff honoring `Retry-After`, max 3 attempts, then return `errors.rate_limited_error("Slack")` (spec §8).
- Every `workspace` parameter accepts the literal `"all"` and fans out via `fanout.fan_out()`, tagging each result by workspace id (spec §6, §7).
- No tool raises out of the MCP boundary — every tool function catches `ToolError` and generic exceptions and returns a formatted string instead.
- Timestamps rendered via `formatting.format_timestamp()`; users via `formatting.format_user()`.

---

## File Structure

```
src/execution_hub/
├── clients/
│   └── slack.py             # Tasks 1–2 — SlackClient, build_slack_clients()
├── server.py                 # Modified in Task 3 — wire build_slack_clients() into app_lifespan
└── tools/
    └── slack_tools.py        # Tasks 3–5 — register_slack_tools(), pure logic helpers

tests/
├── test_slack_client.py      # Tasks 1–2
└── test_slack_tools.py       # Tasks 3–5
```

---

### Task 1: `SlackClient` core — auth, retry/backoff, channel listing, user lookup

**Files:**
- Create: `src/execution_hub/clients/slack.py`
- Test: `tests/test_slack_client.py`

**Interfaces:**
- Consumes: `ClientHealth` ([health.py](../../../src/execution_hub/health.py) from Foundation Task 6), `ToolError`/`auth_error`/`scope_error`/`rate_limited_error`/`not_found_error`/`timeout_error` ([errors.py](../../../src/execution_hub/errors.py) from Foundation Task 3), `SlackWorkspaceConfig` ([config.py](../../../src/execution_hub/config.py) from Foundation Task 2).
- Produces (used by Task 2 of this plan, and by every Slack tool in Tasks 3–5):
  - `class SlackClient`:
    - `__init__(self, workspace_id: str, label: str, token: str, http: httpx.AsyncClient, bot_channel_names: set[str])`
    - `self.health: ClientHealth`
    - `async def auth_test(self) -> dict` — calls `auth.test`, returns `{"user": str, "user_id": str, "team": str}`.
    - `async def list_channels(self, only_member: bool = True, include_archived: bool = False) -> list[dict]` — calls `conversations.list`, returns `[{"id", "name", "purpose", "num_members", "is_archived", "is_bot_channel"}]`.
    - `async def resolve_channel(self, channel: str) -> str` — accepts a channel id (`C0123...`) unchanged, or a `#name` (looked up via a cached `list_channels()` call, raising `ToolError(not_found_error(...))` if no match).
    - `async def get_user(self, user_id: str) -> dict` — calls `users.info`, cached in-memory for the client's lifetime, returns `{"id", "name", "email_domain"}`.
    - `def is_bot_message(self, message: dict, channel_id: str) -> bool` — pure classifier per the Global Constraints bot-detection rule (channel-name membership checked via `self._bot_channel_ids`, populated lazily from `bot_channel_names` the first time `list_channels()` runs).
  - Internal: `async def _call(self, method: str, params: dict) -> dict` — POSTs to `https://slack.com/api/{method}` with `Authorization: Bearer {token}`, `Content-Type: application/x-www-form-urlencoded`; on HTTP 429 retries up to 3 times honoring `Retry-After` (falls back to `2 ** attempt` seconds if the header is absent); on a JSON body with `"ok": false`, raises `ToolError` via the matching `errors.py` helper (`"invalid_auth"`/`"token_revoked"` → `auth_error`, `"missing_scope"`→ `scope_error`, `"channel_not_found"`/`"thread_not_found"` → `not_found_error`, exhausted retries → `rate_limited_error`); on `httpx.TimeoutException` raises `ToolError(timeout_error("Slack"))`. Every call updates `self.health` via `record_success()`/`record_error()`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_slack_client.py
import httpx
import pytest

from execution_hub.clients.slack import SlackClient
from execution_hub.errors import ToolError


def make_client(handler, bot_channel_names=frozenset()):
    transport = httpx.MockTransport(handler)
    http = httpx.AsyncClient(transport=transport, timeout=30.0)
    return SlackClient(
        workspace_id="execution_ai",
        label="Execution AI",
        token="xoxp-fake",
        http=http,
        bot_channel_names=set(bot_channel_names),
    )


@pytest.mark.asyncio
async def test_auth_test_success_records_health():
    def handler(request):
        assert request.headers["authorization"] == "Bearer xoxp-fake"
        return httpx.Response(200, json={"ok": True, "user": "hakan", "user_id": "U1", "team": "Execution AI"})

    client = make_client(handler)
    result = await client.auth_test()

    assert result == {"user": "hakan", "user_id": "U1", "team": "Execution AI"}
    assert client.health.authenticated is True
    assert client.health.last_error is None


@pytest.mark.asyncio
async def test_call_invalid_auth_raises_tool_error_and_records_it():
    def handler(request):
        return httpx.Response(200, json={"ok": False, "error": "invalid_auth"})

    client = make_client(handler)

    with pytest.raises(ToolError, match="invalid or expired"):
        await client.auth_test()
    assert client.health.last_error is not None


@pytest.mark.asyncio
async def test_call_missing_scope_raises_tool_error():
    def handler(request):
        return httpx.Response(200, json={"ok": False, "error": "missing_scope", "needed": "channels:history"})

    client = make_client(handler)

    with pytest.raises(ToolError, match="lacks scope"):
        await client._call("conversations.history", {"channel": "C1"})


@pytest.mark.asyncio
async def test_call_retries_429_then_succeeds():
    attempts = {"n": 0}

    def handler(request):
        attempts["n"] += 1
        if attempts["n"] < 3:
            return httpx.Response(429, headers={"Retry-After": "0"}, json={"ok": False, "error": "rate_limited"})
        return httpx.Response(200, json={"ok": True, "channels": []})

    client = make_client(handler)
    result = await client._call("conversations.list", {})

    assert attempts["n"] == 3
    assert result == {"ok": True, "channels": []}


@pytest.mark.asyncio
async def test_call_exhausts_retries_and_raises_rate_limited():
    def handler(request):
        return httpx.Response(429, headers={"Retry-After": "0"}, json={"ok": False, "error": "rate_limited"})

    client = make_client(handler)

    with pytest.raises(ToolError, match="rate limited"):
        await client._call("conversations.list", {})


@pytest.mark.asyncio
async def test_list_channels_flags_bot_channels():
    def handler(request):
        return httpx.Response(
            200,
            json={
                "ok": True,
                "channels": [
                    {"id": "C1", "name": "dreemli-deploy-notifications", "purpose": {"value": ""}, "num_members": 3, "is_archived": False},
                    {"id": "C2", "name": "dev-team", "purpose": {"value": "eng chat"}, "num_members": 10, "is_archived": False},
                ],
            },
        )

    client = make_client(handler, bot_channel_names={"dreemli-deploy-notifications"})
    channels = await client.list_channels()

    by_name = {c["name"]: c for c in channels}
    assert by_name["dreemli-deploy-notifications"]["is_bot_channel"] is True
    assert by_name["dev-team"]["is_bot_channel"] is False


@pytest.mark.asyncio
async def test_resolve_channel_by_name():
    def handler(request):
        return httpx.Response(
            200,
            json={"ok": True, "channels": [{"id": "C2", "name": "dev-team", "purpose": {"value": ""}, "num_members": 1, "is_archived": False}]},
        )

    client = make_client(handler)
    channel_id = await client.resolve_channel("#dev-team")

    assert channel_id == "C2"


@pytest.mark.asyncio
async def test_resolve_channel_by_id_passthrough():
    client = make_client(lambda r: httpx.Response(200, json={"ok": True}))
    channel_id = await client.resolve_channel("C999")

    assert channel_id == "C999"


@pytest.mark.asyncio
async def test_resolve_channel_not_found():
    def handler(request):
        return httpx.Response(200, json={"ok": True, "channels": []})

    client = make_client(handler)

    with pytest.raises(ToolError, match="not found"):
        await client.resolve_channel("#ghost-channel")


@pytest.mark.asyncio
async def test_get_user_is_cached():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(200, json={"ok": True, "user": {"id": "U1", "name": "hakan", "profile": {"email": "h@executionai.net"}}})

    client = make_client(handler)
    first = await client.get_user("U1")
    second = await client.get_user("U1")

    assert calls["n"] == 1
    assert first == {"id": "U1", "name": "hakan", "email_domain": "executionai.net"}
    assert second == first


def test_is_bot_message_by_bot_id():
    client = make_client(lambda r: httpx.Response(200, json={}))
    assert client.is_bot_message({"bot_id": "B1", "text": "deployed"}, "C1") is True


def test_is_bot_message_by_subtype():
    client = make_client(lambda r: httpx.Response(200, json={}))
    assert client.is_bot_message({"subtype": "channel_join", "text": "joined"}, "C1") is True


def test_is_bot_message_human():
    client = make_client(lambda r: httpx.Response(200, json={}))
    assert client.is_bot_message({"user": "U1", "text": "hi"}, "C1") is False
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_slack_client.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'execution_hub.clients.slack'`.

- [ ] **Step 3: Write `clients/slack.py` (part 1 — through Task 1's interface)**

```python
import asyncio

import httpx

from execution_hub.errors import (
    ToolError,
    auth_error,
    not_found_error,
    rate_limited_error,
    scope_error,
    timeout_error,
)
from execution_hub.health import ClientHealth

SLACK_API_BASE = "https://slack.com/api"

_AUTH_ERRORS = {"invalid_auth", "token_revoked", "account_inactive", "token_expired"}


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
```

Note: the third bot-detection condition ("the channel is listed in `config.slack.bot_channels`") is channel-*id*-based at the caller level (the config lists channel *names*, resolved once via `list_channels()`), so `is_bot_message` here only covers message-level signals; Task 3's `slack_read_channel` tool additionally checks `channel["is_bot_channel"]` from `list_channels()` before calling this method, per the constructor comment above. Confirm this split in Task 3's tests.

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_slack_client.py -v`
Expected: PASS (11 tests).

- [ ] **Step 5: Commit**

```bash
git add src/execution_hub/clients/slack.py tests/test_slack_client.py
git commit -m "feat: add SlackClient with retry/backoff, channel resolution, user cache"
```

---

### Task 2: `SlackClient` message methods — history, threads, search

**Files:**
- Modify: `src/execution_hub/clients/slack.py`
- Modify: `tests/test_slack_client.py`

**Interfaces:**
- Consumes: `formatting.truncate` ([formatting.py](../../../src/execution_hub/formatting.py) from Foundation Task 4).
- Produces (used by Tasks 3–5):
  - `async def read_channel(self, channel_id: str, since: str | None, until: str | None, limit: int = 50, include_bots: bool = False) -> list[dict]` — calls `conversations.history` with `oldest`/`latest` (Slack `ts` floats — this method accepts ISO date strings and converts), returns `[{"author": {"id","name"}, "text": <truncated>, "ts", "thread_reply_count"}]`, filtering out bot messages when `include_bots=False` using `is_bot_message` plus author display resolved via `get_user`.
  - `async def read_thread(self, channel_id: str, thread_ts: str) -> dict` — calls `conversations.replies`, returns `{"parent": {...}, "replies": [{...}, ...]}` with the same per-message shape as `read_channel`, each `text` truncated.
  - `async def search(self, query: str, after: str | None, before: str | None, limit: int = 20) -> list[dict]` — calls `search.messages` with a query string built from `query` plus `after:`/`before:` qualifiers when given, returns `[{"channel", "author", "ts", "text": <truncated>, "permalink"}]`.

- [ ] **Step 1: Write the failing tests (append to `tests/test_slack_client.py`)**

```python
@pytest.mark.asyncio
async def test_read_channel_filters_bots_and_truncates():
    def handler(request):
        if request.url.path.endswith("conversations.history"):
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "messages": [
                        {"user": "U1", "text": "x" * 2000, "ts": "1719480000.000100", "reply_count": 2},
                        {"bot_id": "B1", "text": "deployed", "ts": "1719480010.000100"},
                    ],
                },
            )
        if request.url.path.endswith("users.info"):
            return httpx.Response(200, json={"ok": True, "user": {"id": "U1", "name": "hakan", "profile": {"email": "h@executionai.net"}}})
        raise AssertionError(f"unexpected call: {request.url.path}")

    client = make_client(handler)
    messages = await client.read_channel("C1", since=None, until=None, limit=50, include_bots=False)

    assert len(messages) == 1
    assert messages[0]["author"]["name"] == "hakan"
    assert messages[0]["thread_reply_count"] == 2
    assert messages[0]["text"].endswith("…[truncated, 2000 chars total]")


@pytest.mark.asyncio
async def test_read_channel_includes_bots_when_requested():
    def handler(request):
        if request.url.path.endswith("conversations.history"):
            return httpx.Response(
                200,
                json={"ok": True, "messages": [{"bot_id": "B1", "text": "deployed", "ts": "1719480010.000100"}]},
            )
        return httpx.Response(200, json={"ok": True})

    client = make_client(handler)
    messages = await client.read_channel("C1", since=None, until=None, limit=50, include_bots=True)

    assert len(messages) == 1
    assert messages[0]["author"]["name"] == "bot"


@pytest.mark.asyncio
async def test_read_thread_returns_parent_and_replies():
    def handler(request):
        if request.url.path.endswith("conversations.replies"):
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "messages": [
                        {"user": "U1", "text": "root question?", "ts": "1719480000.000100"},
                        {"user": "U2", "text": "an answer", "ts": "1719480100.000100"},
                    ],
                },
            )
        return httpx.Response(200, json={"ok": True, "user": {"id": request.url.params.get("user", "U1"), "name": "person", "profile": {}}})

    client = make_client(handler)
    thread = await client.read_thread("C1", "1719480000.000100")

    assert thread["parent"]["text"] == "root question?"
    assert len(thread["replies"]) == 1
    assert thread["replies"][0]["text"] == "an answer"


@pytest.mark.asyncio
async def test_search_builds_query_qualifiers():
    seen = {}

    def handler(request):
        seen["query"] = httpx.QueryParams(request.content.decode()).get("query")
        return httpx.Response(
            200,
            json={
                "ok": True,
                "messages": {
                    "matches": [
                        {
                            "channel": {"id": "C1", "name": "dev-team"},
                            "user": "U1",
                            "ts": "1719480000.000100",
                            "text": "found me",
                            "permalink": "https://x.slack.com/archives/C1/p1",
                        }
                    ]
                },
            },
        )

    client = make_client(handler)
    results = await client.search("deploy", after="2026-08-01", before="2026-08-27", limit=20)

    assert "after:2026-08-01" in seen["query"]
    assert "before:2026-08-27" in seen["query"]
    assert results[0]["channel"] == "dev-team"
    assert results[0]["permalink"].endswith("/p1")
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_slack_client.py -v`
Expected: FAIL — `AttributeError: 'SlackClient' object has no attribute 'read_channel'` (and similarly for `read_thread`/`search`).

- [ ] **Step 3: Add the message methods to `clients/slack.py`**

Append to the `SlackClient` class (import `truncate` at the top of the file: `from execution_hub.formatting import truncate`):

```python
    async def _describe_author(self, message: dict) -> dict:
        if message.get("bot_id"):
            return {"id": message["bot_id"], "name": "bot"}
        user_id = message.get("user")
        if not user_id:
            return {"id": "unknown", "name": "unknown"}
        user = await self.get_user(user_id)
        return {"id": user["id"], "name": user["name"]}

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
            params["oldest"] = since
        if until:
            params["latest"] = until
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
            full_query += f" after:{after}"
        if before:
            full_query += f" before:{before}"
        body = await self._call("search.messages", {"query": full_query, "count": limit})

        results = []
        for match in body.get("messages", {}).get("matches", []):
            results.append(
                {
                    "channel": match.get("channel", {}).get("name", match.get("channel", {}).get("id", "")),
                    "author": match.get("username") or match.get("user", ""),
                    "ts": match["ts"],
                    "text": truncate(match.get("text", "")),
                    "permalink": match.get("permalink", ""),
                }
            )
        return results
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_slack_client.py -v`
Expected: PASS (15 tests).

- [ ] **Step 5: Commit**

```bash
git add src/execution_hub/clients/slack.py tests/test_slack_client.py
git commit -m "feat: add SlackClient history/thread/search with truncation"
```

---

### Task 3: Raw-access Slack tools + client registry wiring

**Files:**
- Create: `src/execution_hub/tools/slack_tools.py`
- Modify: `src/execution_hub/server.py`
- Test: `tests/test_slack_tools.py`

**Interfaces:**
- Consumes: `SlackClient` from Task 2, `fan_out` ([fanout.py](../../../src/execution_hub/fanout.py)), `render`/`format_user`/`format_timestamp` ([formatting.py](../../../src/execution_hub/formatting.py)), `resolve_default` ([config.py](../../../src/execution_hub/config.py)), `AppContext` ([server.py](../../../src/execution_hub/server.py) from Foundation Task 7).
- Produces (used by Tasks 4–5 of this plan, and the final Integration plan's acceptance tests):
  - `def build_slack_clients(config: AppConfig, http: httpx.AsyncClient) -> dict[str, SlackClient]` — one `SlackClient` per `config.slack.workspaces` entry, token read from `os.environ[workspace.token_env]`, `bot_channel_names` from `config.slack.bot_channels.get(workspace.id, [])`.
  - `def register_slack_tools(mcp: FastMCP) -> None` — registers `slack_list_workspaces`, `slack_list_channels`, `slack_read_channel`, `slack_read_thread`, `slack_search`. Every tool: resolves `"all"` vs a single workspace id via `fan_out`/direct lookup, catches `ToolError` and returns `exc.message`, catches any other `Exception` and returns a generic `f"Error: unexpected failure — {exc}"`, and formats successful results with `formatting.render(data, response_format)`.
  - `server.py`'s `app_lifespan` gains one shared `httpx.AsyncClient` (30s timeout, used by all three service clients — Slack now, Gmail/GitHub in their own plans) and one line populating `ctx.slack_clients = build_slack_clients(CONFIG, shared_http)`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_slack_tools.py
import pytest

from execution_hub.clients.slack import SlackClient
from execution_hub.config import SlackWorkspaceConfig
from execution_hub.errors import ToolError
from execution_hub.server import AppContext
from execution_hub.tools.slack_tools import (
    slack_list_channels_impl,
    slack_list_workspaces_impl,
    slack_read_channel_impl,
)


class FakeSlackClient:
    def __init__(self, workspace_id, channels=None, auth=None, fail=None):
        from execution_hub.health import ClientHealth

        self.workspace_id = workspace_id
        self.label = workspace_id
        self.health = ClientHealth()
        self._channels = channels or []
        self._auth = auth or {"user": "hakan", "user_id": "U1", "team": workspace_id}
        self._fail = fail

    async def auth_test(self):
        if self._fail:
            raise ToolError(self._fail)
        self.health.record_success()
        return self._auth

    async def list_channels(self, only_member=True, include_archived=False):
        if self._fail:
            raise ToolError(self._fail)
        self.health.record_success()
        return self._channels

    async def resolve_channel(self, channel):
        return channel

    async def read_channel(self, channel_id, since, until, limit, include_bots):
        if self._fail:
            raise ToolError(self._fail)
        return [{"author": {"id": "U1", "name": "hakan"}, "text": "hi", "ts": "1.0", "thread_reply_count": 0}]


def make_ctx(clients: dict):
    from execution_hub.cache import TTLCache
    from execution_hub.config import AppConfig, CacheConfig, GithubConfig, GmailConfig, IdentityConfig, ServerConfig, SlackConfig

    config = AppConfig(
        slack=SlackConfig(
            workspaces=[
                SlackWorkspaceConfig(id=wid, label=wid, domain=f"{wid}.slack.com", token_env=f"T_{wid}", default=(wid == "execution_ai"))
                for wid in clients
            ]
        ),
        gmail=GmailConfig(accounts=[]),
        github=GithubConfig(orgs=[]),
        identity=IdentityConfig(),
        cache=CacheConfig(directory="/tmp"),
        server=ServerConfig(),
    )
    return AppContext(config=config, cache=TTLCache(directory="/tmp"), slack_clients=clients)


@pytest.mark.asyncio
async def test_slack_list_workspaces_all():
    ctx = make_ctx({"execution_ai": FakeSlackClient("execution_ai"), "vivibook": FakeSlackClient("vivibook")})
    result = await slack_list_workspaces_impl(ctx, response_format="json")

    assert "execution_ai" in result
    assert "vivibook" in result


@pytest.mark.asyncio
async def test_slack_list_workspaces_one_failing_does_not_block_others():
    ctx = make_ctx(
        {
            "execution_ai": FakeSlackClient("execution_ai"),
            "vivibook": FakeSlackClient("vivibook", fail="Error: vivibook token is invalid or expired."),
        }
    )
    result = await slack_list_workspaces_impl(ctx, response_format="json")

    assert '"execution_ai"' in result
    assert "invalid or expired" in result


@pytest.mark.asyncio
async def test_slack_list_channels_single_workspace():
    ctx = make_ctx(
        {
            "execution_ai": FakeSlackClient(
                "execution_ai", channels=[{"id": "C1", "name": "dev-team", "purpose": "", "num_members": 5, "is_archived": False, "is_bot_channel": False}]
            )
        }
    )
    result = await slack_list_channels_impl(ctx, workspace="execution_ai", response_format="json")

    assert "dev-team" in result


@pytest.mark.asyncio
async def test_slack_list_channels_unknown_workspace_is_actionable():
    ctx = make_ctx({"execution_ai": FakeSlackClient("execution_ai")})
    result = await slack_list_channels_impl(ctx, workspace="ghost", response_format="json")

    assert result.startswith("Error:")
    assert "ghost" in result


@pytest.mark.asyncio
async def test_slack_read_channel_defaults_to_default_workspace():
    ctx = make_ctx({"execution_ai": FakeSlackClient("execution_ai")})
    result = await slack_read_channel_impl(ctx, workspace=None, channel="C1", since=None, until=None, limit=50, include_bots=False, response_format="json")

    assert "hi" in result
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_slack_tools.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'execution_hub.tools.slack_tools'`.

- [ ] **Step 3: Write `tools/slack_tools.py`**

```python
import os
from typing import Literal

import httpx
from mcp.server.fastmcp import Context, FastMCP

from execution_hub.clients.slack import SlackClient
from execution_hub.config import AppConfig, resolve_default
from execution_hub.errors import ToolError, not_found_error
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
    if workspace and workspace != "all":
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
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_slack_tools.py -v`
Expected: PASS (5 tests).

- [ ] **Step 5: Wire into `server.py`**

Modify `src/execution_hub/server.py`:

```python
import httpx  # add to imports

from execution_hub.tools.slack_tools import build_slack_clients, register_slack_tools  # add import


@asynccontextmanager
async def app_lifespan(server: FastMCP) -> AsyncIterator[AppContext]:
    cache = TTLCache(directory=CONFIG.cache.directory, ttl_seconds=CONFIG.cache.ttl_seconds)
    http = httpx.AsyncClient(timeout=30.0)
    ctx = AppContext(config=CONFIG, cache=cache)
    ctx.slack_clients = build_slack_clients(CONFIG, http)
    try:
        yield ctx
    finally:
        await http.aclose()


mcp = FastMCP("execution-hub", lifespan=app_lifespan)
register_hub_tools(mcp)
register_slack_tools(mcp)  # add this line
```

(The shared `httpx.AsyncClient` created here is the one later Gmail/GitHub plans also receive — do not create a second one.)

- [ ] **Step 6: Verify the server registers all tools**

Run: `python -c "from execution_hub.server import mcp; print(sorted(t.name for t in mcp._tool_manager.list_tools()))"`
Expected: `['hub_health', 'slack_list_channels', 'slack_list_workspaces', 'slack_read_channel', 'slack_read_thread', 'slack_search']` (requires the throwaway local `.env`/`config.yaml` from Foundation Task 7 Step 6 to still be present, or recreate them).

- [ ] **Step 7: Commit**

```bash
git add src/execution_hub/tools/slack_tools.py src/execution_hub/server.py tests/test_slack_tools.py
git commit -m "feat: add raw-access Slack tools and wire client registry into server"
```

---

### Task 4: `slack_unanswered_mentions` workflow tool

**Files:**
- Modify: `src/execution_hub/tools/slack_tools.py`
- Modify: `src/execution_hub/server.py`
- Modify: `tests/test_slack_tools.py`

**Interfaces:**
- Consumes: `SlackClient.search`, `SlackClient.read_thread`, `SlackClient.read_channel` from Task 2.
- Produces:
  - `def find_unanswered(mentions: list[dict], user_id: str, now_ts: float) -> list[dict]` — **pure function**. Input: a list of search-result-shaped dicts, each augmented with `"thread_replies": list[dict]` (the replies already fetched for that match's thread — empty list if not threaded). A mention counts as unanswered if none of its `thread_replies` has `author["id"] == user_id` with a `ts` greater than the mention's own `ts`. Output: same dicts, filtered to only-unanswered, each with an added `"waiting_days": float` computed as `(now_ts - float(ts)) / 86400`.
  - `async def slack_unanswered_mentions_impl(ctx, workspace, since, user, response_format) -> str` — resolves `user` to `identity.slack_user_ids[workspace_id]` (first entry) when not given, runs `client.search(f"<@{user_id}>", after=since, ...)` per target workspace (via `_run_single_or_all`), fetches `client.read_thread(...)` for every match that has a thread, calls `find_unanswered`, renders the result.
  - `slack_unanswered_mentions` tool registered in `register_slack_tools`.

- [ ] **Step 1: Write the failing tests (append to `tests/test_slack_tools.py`)**

```python
from execution_hub.tools.slack_tools import find_unanswered


def test_find_unanswered_excludes_mentions_with_later_reply_from_user():
    mentions = [
        {
            "ts": "1000.0",
            "text": "can you check this <@U1>?",
            "thread_replies": [{"author": {"id": "U1"}, "ts": "1100.0"}],
        }
    ]
    result = find_unanswered(mentions, user_id="U1", now_ts=2000.0)
    assert result == []


def test_find_unanswered_includes_mentions_with_no_reply():
    mentions = [{"ts": "1000.0", "text": "can you check this <@U1>?", "thread_replies": []}]
    result = find_unanswered(mentions, user_id="U1", now_ts=1000.0 + 86400)
    assert len(result) == 1
    assert result[0]["waiting_days"] == pytest.approx(1.0, rel=1e-3)


def test_find_unanswered_ignores_reply_before_the_mention():
    mentions = [
        {
            "ts": "2000.0",
            "text": "ping <@U1>",
            "thread_replies": [{"author": {"id": "U1"}, "ts": "1000.0"}],  # earlier, doesn't count
        }
    ]
    result = find_unanswered(mentions, user_id="U1", now_ts=3000.0)
    assert len(result) == 1


@pytest.mark.asyncio
async def test_slack_unanswered_mentions_impl_end_to_end():
    from execution_hub.tools.slack_tools import slack_unanswered_mentions_impl

    class FakeSearchClient(FakeSlackClient):
        async def search(self, query, after, before, limit):
            assert "<@U1>" in query
            return [{"channel": "dev-team", "author": "giacomo", "ts": "1000.0", "text": "question <@U1>?", "permalink": "https://x/p1", "thread_ts": "1000.0"}]

        async def read_thread(self, channel_id, thread_ts):
            return {"parent": {"ts": thread_ts, "author": {"id": "giacomo"}}, "replies": []}

    ctx = make_ctx({"vivibook": FakeSearchClient("vivibook")})
    ctx.config.identity.slack_user_ids = {"vivibook": ["U1"]}

    result = await slack_unanswered_mentions_impl(ctx, workspace="vivibook", since="14d", user=None, response_format="json")

    assert "giacomo" in result
    assert "waiting_days" in result
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_slack_tools.py -v -k unanswered`
Expected: FAIL — `ImportError: cannot import name 'find_unanswered'`.

- [ ] **Step 3: Add the workflow tool to `tools/slack_tools.py`**

```python
def find_unanswered(mentions: list[dict], user_id: str, now_ts: float) -> list[dict]:
    unanswered = []
    for mention in mentions:
        mention_ts = float(mention["ts"])
        replied = any(
            reply["author"].get("id") == user_id and float(reply["ts"]) > mention_ts
            for reply in mention.get("thread_replies", [])
        )
        if not replied:
            unanswered.append({**mention, "waiting_days": (now_ts - mention_ts) / 86400})
    return unanswered


async def slack_unanswered_mentions_impl(
    ctx, workspace: str | None, since: str | None, user: str | None, response_format: ResponseFormat = "markdown"
) -> str:
    import time

    async def call(client: SlackClient):
        target_user = user or (ctx.config.identity.slack_user_ids.get(client.workspace_id) or [None])[0]
        if not target_user:
            return []
        matches = await client.search(f"<@{target_user}>", after=since, before=None, limit=50)
        enriched = []
        for match in matches:
            thread_ts = match.get("thread_ts", match["ts"])
            thread = await client.read_thread(match.get("channel_id", ""), thread_ts)
            enriched.append({**match, "thread_replies": thread["replies"]})
        return find_unanswered(enriched, target_user, now_ts=time.time())

    try:
        data = await _run_single_or_all(ctx, workspace, call)
        return render(data, response_format)
    except ToolError as exc:
        return exc.message
    except Exception as exc:  # noqa: BLE001
        return f"Error: unexpected failure finding unanswered mentions — {exc}"
```

Register in `register_slack_tools`:

```python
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
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_slack_tools.py -v`
Expected: PASS (all prior + 4 new tests).

- [ ] **Step 5: Commit**

```bash
git add src/execution_hub/tools/slack_tools.py tests/test_slack_tools.py
git commit -m "feat: add slack_unanswered_mentions workflow tool"
```

---

### Task 5: `slack_activity_digest` workflow tool

**Files:**
- Modify: `src/execution_hub/tools/slack_tools.py`
- Modify: `src/execution_hub/server.py`
- Modify: `tests/test_slack_tools.py`

**Interfaces:**
- Consumes: `SlackClient.list_channels`, `SlackClient.read_channel` from Tasks 1–2.
- Produces:
  - `def summarize_channel_activity(channel: dict, messages: list[dict]) -> dict` — **pure function**. Returns `{"channel": channel["name"], "human_count": int, "bot_count": int, "participants": int, "last_human_ts": str | None, "status": "active" | "quiet" | "bot_only"}`. `messages` here are `read_channel(..., include_bots=True)`-shaped dicts (so bot messages are distinguishable by `author["name"] == "bot"` — this function does not call Slack, so it relies on the caller having fetched with `include_bots=True`). `status` is `"bot_only"` if `human_count == 0` and `bot_count > 0`; `"quiet"` if `human_count == 0` and `bot_count == 0`; else `"active"`.
  - `async def slack_activity_digest_impl(ctx, workspace, since, response_format) -> str` — lists channels (excluding archived), reads each with `include_bots=True`, calls `summarize_channel_activity` per channel, renders the list.
  - `slack_activity_digest` tool registered in `register_slack_tools`.

- [ ] **Step 1: Write the failing tests (append to `tests/test_slack_tools.py`)**

```python
from execution_hub.tools.slack_tools import summarize_channel_activity


def test_summarize_channel_activity_active():
    channel = {"id": "C1", "name": "dev-team"}
    messages = [
        {"author": {"id": "U1", "name": "hakan"}, "ts": "100.0"},
        {"author": {"id": "U2", "name": "giacomo"}, "ts": "200.0"},
        {"author": {"id": "B1", "name": "bot"}, "ts": "150.0"},
    ]
    result = summarize_channel_activity(channel, messages)

    assert result["human_count"] == 2
    assert result["bot_count"] == 1
    assert result["participants"] == 2
    assert result["last_human_ts"] == "200.0"
    assert result["status"] == "active"


def test_summarize_channel_activity_bot_only():
    channel = {"id": "C2", "name": "deploy-notifications"}
    messages = [{"author": {"id": "B1", "name": "bot"}, "ts": "100.0"}]
    result = summarize_channel_activity(channel, messages)

    assert result["status"] == "bot_only"
    assert result["human_count"] == 0


def test_summarize_channel_activity_quiet():
    result = summarize_channel_activity({"id": "C3", "name": "empty"}, [])
    assert result["status"] == "quiet"
    assert result["last_human_ts"] is None


@pytest.mark.asyncio
async def test_slack_activity_digest_impl():
    from execution_hub.tools.slack_tools import slack_activity_digest_impl

    class FakeDigestClient(FakeSlackClient):
        async def list_channels(self, only_member=True, include_archived=False):
            return [{"id": "C1", "name": "dev-team", "purpose": "", "num_members": 2, "is_archived": False, "is_bot_channel": False}]

        async def read_channel(self, channel_id, since, until, limit, include_bots):
            return [{"author": {"id": "U1", "name": "hakan"}, "text": "hi", "ts": "100.0", "thread_reply_count": 0}]

    ctx = make_ctx({"execution_ai": FakeDigestClient("execution_ai")})
    result = await slack_activity_digest_impl(ctx, workspace="execution_ai", since="7d", response_format="json")

    assert "dev-team" in result
    assert "active" in result
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_slack_tools.py -v -k activity_digest`
Expected: FAIL — `ImportError: cannot import name 'summarize_channel_activity'`.

- [ ] **Step 3: Add the workflow tool to `tools/slack_tools.py`**

```python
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
```

Register in `register_slack_tools`:

```python
    @mcp.tool()
    async def slack_activity_digest(
        ctx: Context, workspace: str | None = None, since: str | None = None, response_format: ResponseFormat = "markdown"
    ) -> str:
        """Per channel: human/bot message counts, distinct participants, last
        human message ts, status (active/quiet/bot_only). One workspace or 'all'."""
        return await slack_activity_digest_impl(ctx.request_context.lifespan_context, workspace, since, response_format)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_slack_tools.py -v`
Expected: PASS (all prior + 4 new tests).

- [ ] **Step 5: Verify full tool registration**

Run: `python -c "from execution_hub.server import mcp; print(sorted(t.name for t in mcp._tool_manager.list_tools()))"`
Expected: `['hub_health', 'slack_activity_digest', 'slack_list_channels', 'slack_list_workspaces', 'slack_read_channel', 'slack_read_thread', 'slack_search', 'slack_unanswered_mentions']`.

- [ ] **Step 6: Commit**

```bash
git add src/execution_hub/tools/slack_tools.py tests/test_slack_tools.py
git commit -m "feat: add slack_activity_digest workflow tool"
```

---

## Self-Review Notes

- **Spec coverage:** all 7 rows of §6.1's table → Tasks 3–5. §5.1 credential-setup content is documented in the Integration plan's README task, not here (this plan only *consumes* the resulting env vars). §9's "cap concurrency at 4 per workspace" → `SlackClient._semaphore` in Task 1. §6.1 truncation → `formatting.truncate()` applied in Task 2. Bot detection three-way rule → `is_bot_message` (message-level) + caller-side `is_bot_channel` filtering in `slack_list_channels`/`slack_activity_digest` (channel-level).
- **Placeholder scan:** none found — every step has runnable code.
- **Type consistency:** `SlackClient` methods referenced by tool code (`list_channels`, `read_channel`, `read_thread`, `search`, `resolve_channel`, `auth_test`) match their Task 1/2 signatures exactly. `find_unanswered`/`summarize_channel_activity` signatures used identically in their tests and in the `_impl` functions that call them.
