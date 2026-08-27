import httpx
import pytest

from execution_hub.clients.gmail import GmailClient
from execution_hub.errors import ToolError


def make_client(handler):
    transport = httpx.MockTransport(handler)
    http = httpx.AsyncClient(transport=transport, timeout=30.0)
    return GmailClient(
        account_id="execution",
        address="h.timur@executionai.net",
        client_id="cid",
        client_secret="secret",
        refresh_token="refresh-token",
        http=http,
    )


def _token_response():
    return httpx.Response(200, json={"access_token": "at-1", "expires_in": 3600})


@pytest.mark.asyncio
async def test_get_profile_refreshes_token_then_calls_api():
    calls = []

    def handler(request):
        calls.append(request.url.host)
        if request.url.host == "oauth2.googleapis.com":
            return _token_response()
        assert request.headers["authorization"] == "Bearer at-1"
        return httpx.Response(200, json={"emailAddress": "h.timur@executionai.net", "messagesTotal": 42})

    client = make_client(handler)
    profile = await client.get_profile()

    assert profile == {"email_address": "h.timur@executionai.net", "messages_total": 42}
    assert calls[0] == "oauth2.googleapis.com"
    assert client.health.authenticated is True


@pytest.mark.asyncio
async def test_token_refresh_failure_raises_auth_error():
    def handler(request):
        if request.url.host == "oauth2.googleapis.com":
            return httpx.Response(400, json={"error": "invalid_grant"})
        raise AssertionError("should not reach the Gmail API without a token")

    client = make_client(handler)

    with pytest.raises(ToolError, match="invalid or expired"):
        await client.get_profile()


@pytest.mark.asyncio
async def test_token_cached_across_calls():
    token_calls = {"n": 0}

    def handler(request):
        if request.url.host == "oauth2.googleapis.com":
            token_calls["n"] += 1
            return _token_response()
        return httpx.Response(200, json={"emailAddress": "h.timur@executionai.net", "messagesTotal": 1})

    client = make_client(handler)
    await client.get_profile()
    await client.get_profile()

    assert token_calls["n"] == 1


@pytest.mark.asyncio
async def test_call_401_raises_auth_error():
    def handler(request):
        if request.url.host == "oauth2.googleapis.com":
            return _token_response()
        return httpx.Response(401, json={"error": {"message": "invalid credentials"}})

    client = make_client(handler)

    with pytest.raises(ToolError, match="invalid or expired"):
        await client.get_profile()


@pytest.mark.asyncio
async def test_call_403_raises_scope_error():
    def handler(request):
        if request.url.host == "oauth2.googleapis.com":
            return _token_response()
        return httpx.Response(403, json={"error": {"message": "insufficient scope"}})

    client = make_client(handler)

    with pytest.raises(ToolError, match="lacks scope"):
        await client.get_profile()


@pytest.mark.asyncio
async def test_call_retries_429_then_succeeds():
    attempts = {"n": 0}

    def handler(request):
        if request.url.host == "oauth2.googleapis.com":
            return _token_response()
        attempts["n"] += 1
        if attempts["n"] < 3:
            return httpx.Response(429, headers={"Retry-After": "0"})
        return httpx.Response(200, json={"emailAddress": "h.timur@executionai.net", "messagesTotal": 1})

    client = make_client(handler)
    await client.get_profile()

    assert attempts["n"] == 3


@pytest.mark.asyncio
async def test_call_exhausts_retries_and_raises_rate_limited():
    def handler(request):
        if request.url.host == "oauth2.googleapis.com":
            return _token_response()
        return httpx.Response(429, headers={"Retry-After": "0"})

    client = make_client(handler)

    with pytest.raises(ToolError, match="rate limited"):
        await client.get_profile()
