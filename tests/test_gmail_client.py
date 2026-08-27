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


import base64


def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode()


@pytest.mark.asyncio
async def test_search_dedupes_threads_and_skips_body_fetch():
    calls = {"messages.get": 0}

    def handler(request):
        if request.url.host == "oauth2.googleapis.com":
            return _token_response()
        if request.url.path.endswith("/messages") and request.method == "GET":
            return httpx.Response(
                200,
                json={"messages": [{"id": "m1", "threadId": "t1"}, {"id": "m2", "threadId": "t1"}, {"id": "m3", "threadId": "t2"}]},
            )
        if "/messages/" in request.url.path:
            calls["messages.get"] += 1
            return httpx.Response(
                200,
                json={
                    "snippet": "hello there",
                    "payload": {"headers": [{"name": "Subject", "value": "Re: deploy"}, {"name": "From", "value": "a@x.com"}, {"name": "To", "value": "h.timur@executionai.net"}, {"name": "Date", "value": "Thu, 27 Aug 2026 10:00:00 +0000"}]},
                },
            )
        raise AssertionError(request.url.path)

    client = make_client(handler)
    results = await client.search("deploy", after="2026-08-01", before=None, limit=20)

    assert len(results) == 2  # deduped to 2 threads
    assert calls["messages.get"] == 2  # one metadata fetch per unique thread, no body fetch
    assert results[0]["subject"] == "Re: deploy"
    assert results[0]["snippet"] == "hello there"


@pytest.mark.asyncio
async def test_get_thread_strips_quotes_and_decodes_body():
    body_text = "Sure, on it.\n\nOn Wed, wrote:\n> original message\n> more quoted text"

    def handler(request):
        if request.url.host == "oauth2.googleapis.com":
            return _token_response()
        return httpx.Response(
            200,
            json={
                "messages": [
                    {
                        "id": "m1",
                        "payload": {
                            "mimeType": "text/plain",
                            "headers": [{"name": "From", "value": "h.timur@executionai.net"}, {"name": "To", "value": "a@x.com"}, {"name": "Subject", "value": "deploy"}, {"name": "Date", "value": "Thu, 27 Aug 2026 10:00:00 +0000"}],
                            "body": {"data": _b64(body_text)},
                        },
                    }
                ]
            },
        )

    client = make_client(handler)
    thread = await client.get_thread("t1", include_bodies=True)

    assert thread["messages"][0]["body"] == "Sure, on it."


@pytest.mark.asyncio
async def test_get_thread_without_bodies_omits_body_key():
    def handler(request):
        if request.url.host == "oauth2.googleapis.com":
            return _token_response()
        return httpx.Response(
            200,
            json={"messages": [{"id": "m1", "payload": {"headers": [{"name": "From", "value": "a@x.com"}, {"name": "To", "value": "b@x.com"}, {"name": "Subject", "value": "s"}, {"name": "Date", "value": "Thu, 27 Aug 2026 10:00:00 +0000"}]}}]},
        )

    client = make_client(handler)
    thread = await client.get_thread("t1", include_bodies=False)

    assert "body" not in thread["messages"][0]


def test_strip_quoted_reply_cuts_at_on_wrote_and_gt_lines():
    from execution_hub.clients.gmail import strip_quoted_reply

    text = "My reply.\n\nOn Wed, Aug 26, 2026 at 3:00 PM, A wrote:\n> quoted line 1\n> quoted line 2"
    assert strip_quoted_reply(text) == "My reply."


def test_strip_quoted_reply_no_quote_block_unchanged():
    from execution_hub.clients.gmail import strip_quoted_reply

    assert strip_quoted_reply("Just a plain reply.") == "Just a plain reply."


def test_extract_text_prefers_plain_over_html():
    from execution_hub.clients.gmail import extract_text

    payload = {
        "mimeType": "multipart/alternative",
        "parts": [
            {"mimeType": "text/html", "body": {"data": _b64("<p>hi</p>")}},
            {"mimeType": "text/plain", "body": {"data": _b64("hi")}},
        ],
    }
    assert extract_text(payload) == "hi"


def test_extract_text_prefers_plain_even_when_content_differs():
    """The old single-pass recursion returned whichever branch came first.
    With genuinely different text in each part, only a real plain-first
    search can pass — the html branch here is not a coincidental match."""
    from execution_hub.clients.gmail import extract_text

    payload = {
        "mimeType": "multipart/alternative",
        "parts": [
            {"mimeType": "text/html", "body": {"data": _b64("<div class=x><p>HTML VERSION with debris</p></div>")}},
            {"mimeType": "text/plain", "body": {"data": _b64("PLAIN VERSION")}},
        ],
    }
    assert extract_text(payload) == "PLAIN VERSION"
    assert "HTML VERSION" not in extract_text(payload)


def test_extract_text_finds_plain_nested_deeper_than_html():
    """text/plain wins even when it sits one level further down the tree."""
    from execution_hub.clients.gmail import extract_text

    payload = {
        "mimeType": "multipart/mixed",
        "parts": [
            {"mimeType": "text/html", "body": {"data": _b64("<p>HTML VERSION</p>")}},
            {
                "mimeType": "multipart/alternative",
                "parts": [{"mimeType": "text/plain", "body": {"data": _b64("PLAIN VERSION")}}],
            },
        ],
    }
    assert extract_text(payload) == "PLAIN VERSION"


def test_extract_text_falls_back_to_html_stripped():
    from execution_hub.clients.gmail import extract_text

    payload = {"mimeType": "text/html", "body": {"data": _b64("<p>hello <b>world</b></p>")}}
    assert extract_text(payload) == "hello world"
