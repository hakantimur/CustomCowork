import time
from datetime import datetime, timedelta, timezone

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
async def test_read_channel_converts_iso_date_since_to_slack_ts():
    seen = {}

    def handler(request):
        if request.url.path.endswith("conversations.history"):
            params = httpx.QueryParams(request.content.decode())
            seen["oldest"] = params.get("oldest")
            return httpx.Response(200, json={"ok": True, "messages": []})
        return httpx.Response(200, json={"ok": True})

    client = make_client(handler)
    await client.read_channel("C1", since="2026-08-01", until=None, limit=50, include_bots=False)

    assert seen["oldest"] != "2026-08-01"
    assert float(seen["oldest"]) > 0


def test_to_slack_ts_relative_days():
    client = make_client(lambda r: httpx.Response(200, json={}))
    result = client._to_slack_ts("7d")

    assert abs(float(result) - (time.time() - 7 * 86400)) < 5


def test_to_slack_ts_relative_hours():
    client = make_client(lambda r: httpx.Response(200, json={}))
    result = client._to_slack_ts("24h")

    assert abs(float(result) - (time.time() - 24 * 3600)) < 5


def test_to_slack_ts_absolute_iso_date_still_works():
    client = make_client(lambda r: httpx.Response(200, json={}))
    result = client._to_slack_ts("2026-08-01")

    assert float(result) > 0


def test_to_slack_ts_invalid_string_raises_tool_error():
    client = make_client(lambda r: httpx.Response(200, json={}))

    with pytest.raises(ToolError, match="invalid date/duration"):
        client._to_slack_ts("not-a-date")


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
    assert results[0]["channel_id"] == "C1"
    assert results[0]["permalink"].endswith("/p1")


@pytest.mark.asyncio
async def test_search_converts_relative_duration_to_slack_date():
    """Slack's after:/before: search modifiers only understand YYYY-MM-DD —
    a raw '14d' is silently not a date and breaks the search."""
    seen = {}

    def handler(request):
        seen["query"] = httpx.QueryParams(request.content.decode()).get("query")
        return httpx.Response(200, json={"ok": True, "messages": {"matches": []}})

    client = make_client(handler)
    await client.search("<@U1>", after="14d", before=None, limit=50)

    assert "after:14d" not in seen["query"]
    expected = (datetime.now(timezone.utc) - timedelta(days=14)).strftime("%Y-%m-%d")
    assert f"after:{expected}" in seen["query"]
    # and it really is a parseable calendar date, not just a lookalike string
    sent = seen["query"].split("after:")[1].split()[0]
    assert datetime.strptime(sent, "%Y-%m-%d")


def test_to_slack_date_passes_through_iso_date_unchanged():
    client = make_client(lambda r: httpx.Response(200, json={}))
    assert client._to_slack_date("2026-08-01") == "2026-08-01"


def test_to_slack_date_invalid_string_raises_tool_error():
    client = make_client(lambda r: httpx.Response(200, json={}))

    with pytest.raises(ToolError, match="invalid date/duration"):
        client._to_slack_date("not-a-date")
