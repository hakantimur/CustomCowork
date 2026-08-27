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
