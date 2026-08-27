# execution-hub — Gmail Subsystem Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement the multi-account Gmail client and all four Gmail tools from spec §6.2, plus the `scripts/google_auth.py` consent-flow helper from spec §5.2, wired into the FastMCP server.

**Architecture:** One `GmailClient` per configured account, all sharing the server's one `httpx.AsyncClient` (same instance Slack uses — spec §7's "shared `httpx.AsyncClient`"). Each client manages its own OAuth access-token refresh (manual REST against `oauth2.googleapis.com`, no `google-api-python-client` dependency — keeps every client on the same raw-httpx pattern), retries 429s, and tracks its own `ClientHealth`. Gmail-readonly scope only. Body extraction/quote-stripping/unanswered-detection are pure functions over plain dicts, unit-tested without live calls.

**Tech Stack:** `httpx.AsyncClient` (raw REST against `www.googleapis.com/gmail/v1` and `oauth2.googleapis.com`), Python stdlib `email.utils.parsedate_to_datetime` for date parsing, `pytest` + `pytest-asyncio`, `httpx.MockTransport`.

**Spec:** [execution-hub-spec.md](../../../execution-hub-spec.md) — this plan implements §6.2 (Gmail tool table), §5.2 (credential runbook + `google_auth.py`), and the Gmail rows of §8/§9.

**Prerequisite:** `docs/superpowers/plans/2026-08-27-execution-hub-01-foundation.md` complete. Does not depend on the Slack plan, but both modify `server.py` — if both are executed, apply them in either order; each only adds its own lines.

## Global Constraints

- Scope is **`https://www.googleapis.com/auth/gmail.readonly` only** — nothing broader (spec §5.2).
- Strip HTML to text, and strip quoted-reply chains (`On … wrote:` blocks and `>`-prefixed lines) from every body — otherwise a thread returns its own history N times over (spec §6.2).
- Gmail quota: 250 units/user/second; `messages.list` and `messages.get` are 5 units each. Do not fetch full bodies during search (spec §9's Gmail row).
- Concurrency cap: reuse the same 4-in-flight-per-client discipline as Slack (`asyncio.Semaphore(4)`), even though Gmail's quota is more generous — consistency, and it keeps the "under 500 API calls a day" budget in §9 realistic.
- No tool raises out of the MCP boundary.
- `mail_unanswered`'s "inbound" test compares the sender address against `identity.email_addresses` from config, not a hardcoded value.

---

## File Structure

```
src/execution_hub/
├── clients/
│   └── gmail.py              # Tasks 1–2 — GmailClient, build_gmail_clients()
├── server.py                  # Modified in Task 3 — wire build_gmail_clients() into app_lifespan
└── tools/
    └── mail_tools.py          # Tasks 3–4 — register_mail_tools(), pure logic helpers

scripts/
└── google_auth.py             # Task 5 — one-time OAuth consent flow CLI

tests/
├── test_gmail_client.py       # Tasks 1–2
├── test_mail_tools.py         # Tasks 3–4
└── test_google_auth.py        # Task 5
```

---

### Task 1: `GmailClient` core — token refresh, retry/backoff, profile

**Files:**
- Create: `src/execution_hub/clients/gmail.py`
- Test: `tests/test_gmail_client.py`

**Interfaces:**
- Consumes: `ClientHealth` ([health.py](../../../src/execution_hub/health.py)), `ToolError`/`auth_error`/`scope_error`/`rate_limited_error`/`not_found_error`/`timeout_error` ([errors.py](../../../src/execution_hub/errors.py)).
- Produces (used by Task 2 of this plan and Tasks 3–4):
  - `class GmailClient`:
    - `__init__(self, account_id: str, address: str, client_id: str, client_secret: str, refresh_token: str, http: httpx.AsyncClient)`
    - `self.health: ClientHealth`
    - `async def get_profile(self) -> dict` — calls `GET users/me/profile`, returns `{"email_address": str, "messages_total": int}`. Used as the cheap auth probe for `mail_list_accounts` and `hub_health`.
  - Internal: `async def _ensure_token(self) -> None` — POSTs to `https://oauth2.googleapis.com/token` with `grant_type=refresh_token` when there's no cached access token or it's within 60s of expiry; raises `ToolError(auth_error(self.address))` on a non-200 response (refresh token revoked/invalid).
  - Internal: `async def _call(self, http_method: str, path: str, params: dict | None = None) -> dict` — calls `self._ensure_token()` first, then `GET/POST https://www.googleapis.com/gmail/v1/users/me/{path}`; maps `401`→`auth_error`, `403`→`scope_error`, `404`→`not_found_error`, `429` (retry up to 3x honoring `Retry-After`, else `rate_limited_error`), `httpx.TimeoutException`→`timeout_error`. Updates `self.health` on every outcome.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_gmail_client.py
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_gmail_client.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'execution_hub.clients.gmail'`.

- [ ] **Step 3: Write `clients/gmail.py` (part 1)**

```python
import asyncio
import time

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

TOKEN_URL = "https://oauth2.googleapis.com/token"
GMAIL_API_BASE = "https://www.googleapis.com/gmail/v1/users/me"


class GmailClient:
    def __init__(
        self,
        account_id: str,
        address: str,
        client_id: str,
        client_secret: str,
        refresh_token: str,
        http: httpx.AsyncClient,
    ):
        self.account_id = account_id
        self.address = address
        self.client_id = client_id
        self.client_secret = client_secret
        self.refresh_token = refresh_token
        self.http = http
        self.health = ClientHealth()
        self._semaphore = asyncio.Semaphore(4)
        self._access_token: str | None = None
        self._token_expiry: float = 0.0

    async def _ensure_token(self) -> None:
        if self._access_token and time.time() < self._token_expiry - 60:
            return
        response = await self.http.post(
            TOKEN_URL,
            data={
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "refresh_token": self.refresh_token,
                "grant_type": "refresh_token",
            },
        )
        if response.status_code != 200:
            message = auth_error(self.address)
            self.health.record_error(message)
            raise ToolError(message)
        body = response.json()
        self._access_token = body["access_token"]
        self._token_expiry = time.time() + body.get("expires_in", 3600)

    async def _call(self, http_method: str, path: str, params: dict | None = None) -> dict:
        async with self._semaphore:
            await self._ensure_token()
            attempt = 0
            while True:
                attempt += 1
                try:
                    response = await self.http.request(
                        http_method,
                        f"{GMAIL_API_BASE}/{path}",
                        params=params,
                        headers={"Authorization": f"Bearer {self._access_token}"},
                    )
                except httpx.TimeoutException as exc:
                    self.health.record_error(str(exc))
                    raise ToolError(timeout_error("Gmail")) from exc

                if response.status_code == 429:
                    if attempt >= 3:
                        message = rate_limited_error("Gmail")
                        self.health.record_error(message)
                        raise ToolError(message)
                    retry_after = float(response.headers.get("Retry-After", 2**attempt))
                    await asyncio.sleep(retry_after)
                    continue
                if response.status_code == 401:
                    message = auth_error(self.address)
                    self.health.record_error(message)
                    raise ToolError(message)
                if response.status_code == 403:
                    message = scope_error(self.address, "gmail.readonly")
                    self.health.record_error(message)
                    raise ToolError(message)
                if response.status_code == 404:
                    message = not_found_error(path, self.address)
                    self.health.record_error(message)
                    raise ToolError(message)
                if response.status_code >= 400:
                    message = f"Error: Gmail call failed for {self.address}: {response.status_code} {response.text[:200]}"
                    self.health.record_error(message)
                    raise ToolError(message)

                self.health.record_success()
                return response.json()

    async def get_profile(self) -> dict:
        body = await self._call("GET", "profile")
        return {"email_address": body["emailAddress"], "messages_total": body["messagesTotal"]}
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_gmail_client.py -v`
Expected: PASS (7 tests).

- [ ] **Step 5: Commit**

```bash
git add src/execution_hub/clients/gmail.py tests/test_gmail_client.py
git commit -m "feat: add GmailClient with OAuth refresh and retry/backoff"
```

---

### Task 2: `GmailClient` search + thread fetching with quote-stripping

**Files:**
- Modify: `src/execution_hub/clients/gmail.py`
- Modify: `tests/test_gmail_client.py`

**Interfaces:**
- Consumes: nothing new.
- Produces (used by Tasks 3–4):
  - `def strip_quoted_reply(text: str) -> str` — **pure function**. Cuts the text at the first `On ... wrote:` line, then drops any remaining `>`-prefixed lines.
  - `def extract_text(payload: dict) -> str` — **pure function**. Walks a Gmail message `payload` (possibly nested `parts`), preferring `text/plain`, falling back to tag-stripped `text/html`, decoding the `base64url` body data.
  - `async def search(self, query: str, after: str | None, before: str | None, limit: int = 20) -> list[dict]` — calls `messages.list` with `q` built from `query` + `after:`/`before:` qualifiers, dedupes by `threadId`, and for each unique thread calls `messages.get(format="metadata")` for `Subject`/`From`/`To`/`Date` headers plus `snippet` — **never fetches full bodies** (spec §9). Returns `[{"thread_id", "subject", "from", "to", "date", "snippet"}]`.
  - `async def get_thread(self, thread_id: str, include_bodies: bool = True) -> dict` — calls `threads.get(format="full")`, returns `{"thread_id", "messages": [{"id","from","to","subject","date", "body"?}]}` — `"body"` present and quote-stripped only when `include_bodies=True`.

- [ ] **Step 1: Write the failing tests (append to `tests/test_gmail_client.py`)**

```python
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


def test_extract_text_falls_back_to_html_stripped():
    from execution_hub.clients.gmail import extract_text

    payload = {"mimeType": "text/html", "body": {"data": _b64("<p>hello <b>world</b></p>")}}
    assert extract_text(payload) == "hello world"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_gmail_client.py -v`
Expected: FAIL — `AttributeError`/`ImportError` for `search`, `get_thread`, `strip_quoted_reply`, `extract_text`.

- [ ] **Step 3: Add to `clients/gmail.py`**

Add near the top (module-level, after imports):

```python
import base64
import re

_ON_WROTE_RE = re.compile(r"^On .{0,120} wrote:\s*$", re.MULTILINE)
_TAG_RE = re.compile(r"<[^>]+>")


def strip_quoted_reply(text: str) -> str:
    match = _ON_WROTE_RE.search(text)
    if match:
        text = text[: match.start()]
    lines = [line for line in text.splitlines() if not line.lstrip().startswith(">")]
    return "\n".join(lines).strip()


def _decode_body(data: str) -> str:
    padded = data + "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(padded).decode("utf-8", errors="replace")


def extract_text(payload: dict) -> str:
    mime = payload.get("mimeType", "")
    body = payload.get("body", {})
    if mime == "text/plain" and body.get("data"):
        return _decode_body(body["data"])
    if mime == "text/html" and body.get("data"):
        return _TAG_RE.sub("", _decode_body(body["data"]))
    for part in payload.get("parts", []):
        text = extract_text(part)
        if text:
            return text
    return ""
```

Add to the `GmailClient` class:

```python
    async def search(self, query: str, after: str | None, before: str | None, limit: int = 20) -> list[dict]:
        full_query = query
        if after:
            full_query += f" after:{after}"
        if before:
            full_query += f" before:{before}"
        body = await self._call("GET", "messages", params={"q": full_query, "maxResults": limit})

        seen_threads: set[str] = set()
        results = []
        for message in body.get("messages", []):
            thread_id = message["threadId"]
            if thread_id in seen_threads:
                continue
            seen_threads.add(thread_id)
            detail = await self._call(
                "GET",
                f"messages/{message['id']}",
                params={"format": "metadata", "metadataHeaders": ["Subject", "From", "To", "Date"]},
            )
            headers = {h["name"]: h["value"] for h in detail.get("payload", {}).get("headers", [])}
            results.append(
                {
                    "thread_id": thread_id,
                    "subject": headers.get("Subject", ""),
                    "from": headers.get("From", ""),
                    "to": headers.get("To", ""),
                    "date": headers.get("Date", ""),
                    "snippet": detail.get("snippet", ""),
                }
            )
        return results

    async def get_thread(self, thread_id: str, include_bodies: bool = True) -> dict:
        body = await self._call("GET", f"threads/{thread_id}", params={"format": "full"})
        messages = []
        for raw in body.get("messages", []):
            payload = raw.get("payload", {})
            headers = {h["name"]: h["value"] for h in payload.get("headers", [])}
            entry = {
                "id": raw["id"],
                "from": headers.get("From", ""),
                "to": headers.get("To", ""),
                "subject": headers.get("Subject", ""),
                "date": headers.get("Date", ""),
            }
            if include_bodies:
                entry["body"] = strip_quoted_reply(extract_text(payload))
            messages.append(entry)
        return {"thread_id": thread_id, "messages": messages}
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_gmail_client.py -v`
Expected: PASS (13 tests).

- [ ] **Step 5: Commit**

```bash
git add src/execution_hub/clients/gmail.py tests/test_gmail_client.py
git commit -m "feat: add GmailClient search and quote-stripped thread fetching"
```

---

### Task 3: Raw-access Gmail tools + client registry wiring

**Files:**
- Create: `src/execution_hub/tools/mail_tools.py`
- Modify: `src/execution_hub/server.py`
- Test: `tests/test_mail_tools.py`

**Interfaces:**
- Consumes: `GmailClient` from Tasks 1–2, `fan_out`, `render`, `resolve_default`, `AppContext`, `ToolError`, `not_found_error`.
- Produces (used by Task 4 and the Integration plan):
  - `def build_gmail_clients(config: AppConfig, http: httpx.AsyncClient) -> dict[str, GmailClient]` — one `GmailClient` per `config.gmail.accounts` entry, credentials parsed from `json.loads(os.environ[account.credentials_env])` (`client_id`/`client_secret`/`refresh_token` keys — the shape `config.py`'s `_is_valid_gmail_blob` already validates at startup).
  - `def register_mail_tools(mcp: FastMCP) -> None` — registers `mail_list_accounts`, `mail_search`, `mail_get_thread`. Same `"all"`-fan-out / `ToolError`-catching / `render()` pattern as `slack_tools.py`.
  - `server.py` gains `ctx.gmail_clients = build_gmail_clients(CONFIG, shared_http)` inside `app_lifespan`, using the **same** `httpx.AsyncClient` Slack's wiring created (do not construct a second one).

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_mail_tools.py
import pytest

from execution_hub.config import GmailAccountConfig
from execution_hub.errors import ToolError
from execution_hub.server import AppContext
from execution_hub.tools.mail_tools import mail_get_thread_impl, mail_list_accounts_impl, mail_search_impl


class FakeGmailClient:
    def __init__(self, account_id, address, profile=None, threads=None, search_results=None, fail=None):
        from execution_hub.health import ClientHealth

        self.account_id = account_id
        self.address = address
        self.health = ClientHealth()
        self._profile = profile or {"email_address": address, "messages_total": 1}
        self._threads = threads or {}
        self._search_results = search_results or []
        self._fail = fail

    async def get_profile(self):
        if self._fail:
            raise ToolError(self._fail)
        self.health.record_success()
        return self._profile

    async def search(self, query, after, before, limit):
        if self._fail:
            raise ToolError(self._fail)
        return self._search_results

    async def get_thread(self, thread_id, include_bodies=True):
        if self._fail:
            raise ToolError(self._fail)
        return self._threads[thread_id]


def make_ctx(clients: dict):
    from execution_hub.cache import TTLCache
    from execution_hub.config import AppConfig, CacheConfig, GithubConfig, IdentityConfig, ServerConfig, SlackConfig, GmailConfig

    config = AppConfig(
        slack=SlackConfig(workspaces=[]),
        gmail=GmailConfig(
            accounts=[
                GmailAccountConfig(id=aid, address=c.address, credentials_env=f"E_{aid}", default=(aid == "execution"))
                for aid, c in clients.items()
            ]
        ),
        github=GithubConfig(orgs=[]),
        identity=IdentityConfig(),
        cache=CacheConfig(directory="/tmp"),
        server=ServerConfig(),
    )
    return AppContext(config=config, cache=TTLCache(directory="/tmp"), gmail_clients=clients)


@pytest.mark.asyncio
async def test_mail_list_accounts_all():
    ctx = make_ctx(
        {
            "execution": FakeGmailClient("execution", "h.timur@executionai.net"),
            "tmu": FakeGmailClient("tmu", "h.timur@trustmeup.com"),
        }
    )
    result = await mail_list_accounts_impl(ctx, response_format="json")

    assert "executionai.net" in result
    assert "trustmeup.com" in result


@pytest.mark.asyncio
async def test_mail_list_accounts_one_failing_does_not_block_others():
    ctx = make_ctx(
        {
            "execution": FakeGmailClient("execution", "h.timur@executionai.net"),
            "tmu": FakeGmailClient("tmu", "h.timur@trustmeup.com", fail="Error: h.timur@trustmeup.com token is invalid or expired."),
        }
    )
    result = await mail_list_accounts_impl(ctx, response_format="json")

    assert "executionai.net" in result
    assert "invalid or expired" in result


@pytest.mark.asyncio
async def test_mail_search_defaults_to_default_account():
    ctx = make_ctx(
        {"execution": FakeGmailClient("execution", "h.timur@executionai.net", search_results=[{"thread_id": "t1", "subject": "s"}])}
    )
    result = await mail_search_impl(ctx, account=None, query="deploy", after=None, before=None, limit=20, unread_only=False, response_format="json")

    assert "t1" in result


@pytest.mark.asyncio
async def test_mail_get_thread_unknown_account_is_actionable():
    ctx = make_ctx({"execution": FakeGmailClient("execution", "h.timur@executionai.net")})
    result = await mail_get_thread_impl(ctx, account="ghost", thread_id="t1", include_bodies=True, response_format="json")

    assert result.startswith("Error:")
    assert "ghost" in result
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_mail_tools.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'execution_hub.tools.mail_tools'`.

- [ ] **Step 3: Write `tools/mail_tools.py`**

```python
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
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_mail_tools.py -v`
Expected: PASS (4 tests).

- [ ] **Step 5: Wire into `server.py`**

Modify `src/execution_hub/server.py`:

```python
from execution_hub.tools.mail_tools import build_gmail_clients, register_mail_tools  # add import


@asynccontextmanager
async def app_lifespan(server: FastMCP) -> AsyncIterator[AppContext]:
    cache = TTLCache(directory=CONFIG.cache.directory, ttl_seconds=CONFIG.cache.ttl_seconds)
    http = httpx.AsyncClient(timeout=30.0)
    ctx = AppContext(config=CONFIG, cache=cache)
    ctx.slack_clients = build_slack_clients(CONFIG, http)
    ctx.gmail_clients = build_gmail_clients(CONFIG, http)  # add this line
    try:
        yield ctx
    finally:
        await http.aclose()


mcp = FastMCP("execution-hub", lifespan=app_lifespan)
register_hub_tools(mcp)
register_slack_tools(mcp)
register_mail_tools(mcp)  # add this line
```

- [ ] **Step 6: Verify tool registration**

Run: `python -c "from execution_hub.server import mcp; print(sorted(t.name for t in mcp._tool_manager.list_tools()))"`
Expected: prior Slack tool names plus `mail_get_thread`, `mail_list_accounts`, `mail_search`.

- [ ] **Step 7: Commit**

```bash
git add src/execution_hub/tools/mail_tools.py src/execution_hub/server.py tests/test_mail_tools.py
git commit -m "feat: add raw-access Gmail tools and wire client registry into server"
```

---

### Task 4: `mail_unanswered` workflow tool

**Files:**
- Modify: `src/execution_hub/tools/mail_tools.py`
- Modify: `src/execution_hub/server.py`
- Modify: `tests/test_mail_tools.py`

**Interfaces:**
- Consumes: `GmailClient.search`, `GmailClient.get_thread` from Tasks 1–2.
- Produces:
  - `def extract_email(header_value: str) -> str` — **pure function**. Returns the lowercased email address out of `"Name <email@x.com>"` or a bare `"email@x.com"`.
  - `def parse_date_ts(date_header: str) -> float | None` — **pure function**. Wraps `email.utils.parsedate_to_datetime(date_header).timestamp()`, returning `None` on unparseable input instead of raising.
  - `def find_unanswered_threads(threads: list[dict], own_addresses: set[str], now_ts: float) -> list[dict]` — **pure function**. Each `thread` has `{"thread_id", "subject", "last_message": {"from": str, "date_ts": float}}`. A thread is unanswered if `extract_email(thread["last_message"]["from"])` is not in `own_addresses` (case-insensitive) and `now_ts - date_ts >= 86400`. Output adds `"waiting_days": float`.
  - `async def mail_unanswered_impl(ctx, account, since, limit, response_format) -> str` — searches `in:inbox newer_than:{since or '7d'}`, fetches each match's thread (`include_bodies=False`), builds the `last_message` shape via `parse_date_ts`, skips threads whose date is unparseable, calls `find_unanswered_threads` against `ctx.config.identity.email_addresses`.
  - `mail_unanswered` tool registered in `register_mail_tools`.

- [ ] **Step 1: Write the failing tests (append to `tests/test_mail_tools.py`)**

```python
from execution_hub.tools.mail_tools import extract_email, find_unanswered_threads, parse_date_ts


def test_extract_email_from_display_name():
    assert extract_email("Giacomo Bruno <giacomo@vivibook.com>") == "giacomo@vivibook.com"


def test_extract_email_bare_address():
    assert extract_email("giacomo@vivibook.com") == "giacomo@vivibook.com"


def test_parse_date_ts_valid():
    ts = parse_date_ts("Thu, 27 Aug 2026 10:00:00 +0000")
    assert ts is not None and ts > 0


def test_parse_date_ts_invalid_returns_none():
    assert parse_date_ts("not a date") is None


def test_find_unanswered_threads_excludes_own_sender():
    threads = [{"thread_id": "t1", "subject": "s", "last_message": {"from": "h.timur@executionai.net", "date_ts": 0.0}}]
    result = find_unanswered_threads(threads, own_addresses={"h.timur@executionai.net"}, now_ts=100000.0)
    assert result == []


def test_find_unanswered_threads_excludes_recent():
    threads = [{"thread_id": "t1", "subject": "s", "last_message": {"from": "a@x.com", "date_ts": 100000.0}}]
    result = find_unanswered_threads(threads, own_addresses=set(), now_ts=100000.0 + 3600)  # only 1h old
    assert result == []


def test_find_unanswered_threads_includes_old_inbound():
    threads = [{"thread_id": "t1", "subject": "s", "last_message": {"from": "a@x.com", "date_ts": 100000.0}}]
    now = 100000.0 + 2 * 86400
    result = find_unanswered_threads(threads, own_addresses=set(), now_ts=now)
    assert len(result) == 1
    assert result[0]["waiting_days"] == pytest.approx(2.0, rel=1e-3)


@pytest.mark.asyncio
async def test_mail_unanswered_impl_end_to_end():
    from execution_hub.tools.mail_tools import mail_unanswered_impl

    class FakeUnansweredClient(FakeGmailClient):
        async def search(self, query, after, before, limit):
            assert "newer_than:7d" in query
            return [{"thread_id": "t1"}]

        async def get_thread(self, thread_id, include_bodies=True):
            assert include_bodies is False
            return {"thread_id": "t1", "messages": [{"from": "giacomo@vivibook.com", "date": "Thu, 13 Aug 2026 10:00:00 +0000", "subject": "question"}]}

    ctx = make_ctx({"tmu": FakeUnansweredClient("tmu", "h.timur@trustmeup.com")})
    ctx.config.identity.email_addresses = ["h.timur@trustmeup.com"]

    result = await mail_unanswered_impl(ctx, account="tmu", since="7d", limit=20, response_format="json")

    assert "giacomo@vivibook.com" in result
    assert "waiting_days" in result
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_mail_tools.py -v -k unanswered`
Expected: FAIL — `ImportError: cannot import name 'extract_email'`.

- [ ] **Step 3: Add the workflow tool to `tools/mail_tools.py`**

```python
import re
import time
from email.utils import parsedate_to_datetime

_EMAIL_RE = re.compile(r"<([^>]+)>")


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
```

Register in `register_mail_tools`:

```python
    @mcp.tool()
    async def mail_unanswered(
        ctx: Context, account: str | None = None, since: str | None = None, limit: int = 20, response_format: ResponseFormat = "markdown"
    ) -> str:
        """Threads whose newest message is inbound (not from identity.email_addresses)
        and older than 24h. One account or 'all'. Includes waiting-time in days."""
        return await mail_unanswered_impl(ctx.request_context.lifespan_context, account, since, limit, response_format)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_mail_tools.py -v`
Expected: PASS (all prior + 7 new tests).

- [ ] **Step 5: Verify full tool registration**

Run: `python -c "from execution_hub.server import mcp; print(sorted(t.name for t in mcp._tool_manager.list_tools()))"`
Expected: includes `mail_unanswered` alongside the three raw Gmail tools.

- [ ] **Step 6: Commit**

```bash
git add src/execution_hub/tools/mail_tools.py tests/test_mail_tools.py
git commit -m "feat: add mail_unanswered workflow tool"
```

---

### Task 5: `scripts/google_auth.py` — one-time OAuth consent flow helper

**Files:**
- Create: `scripts/google_auth.py`
- Create: `scripts/__init__.py`
- Test: `tests/test_google_auth.py`

**Interfaces:**
- Consumes: nothing from earlier tasks (standalone CLI script).
- Produces (used by Hakan when running the credential runbook — not imported by any other execution-hub code):
  - `def build_auth_url(client_id: str) -> str` — **pure function**, builds the `accounts.google.com/o/oauth2/v2/auth` URL with `scope=gmail.readonly`, `access_type=offline`, `prompt=consent`, and the loopback `redirect_uri`.
  - `def exchange_code(code: str, client_id: str, client_secret: str, http: httpx.Client) -> str` — POSTs to the token endpoint, returns the `refresh_token`; raises `RuntimeError` with an actionable message if the response has no `refresh_token` (the common failure mode: an existing active grant for that account/client).
  - `def run_consent_flow(client_id: str, client_secret: str) -> str` — orchestrates: opens the system browser at `build_auth_url(...)`, runs a one-shot local HTTP server on `localhost:8765` to catch the redirect's `code` parameter, calls `exchange_code`. Not unit-tested (inherently interactive: real browser + real network) — Step 1 below tests only the two pure/injectable pieces.
  - `main()` — CLI entrypoint: `python -m scripts.google_auth --client-id ... --client-secret ... --account-env-name GOOGLE_OAUTH_EXECUTION`, prints the `.env` line to paste in.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_google_auth.py
import httpx
import pytest

from scripts.google_auth import build_auth_url, exchange_code


def test_build_auth_url_contains_required_params():
    url = build_auth_url("client-123")

    assert "client_id=client-123" in url
    assert "scope=" in url and "gmail.readonly" in url
    assert "access_type=offline" in url
    assert "prompt=consent" in url


def test_exchange_code_returns_refresh_token():
    def handler(request):
        return httpx.Response(200, json={"access_token": "at", "refresh_token": "rt-123", "expires_in": 3600})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    token = exchange_code("auth-code", "cid", "secret", http)

    assert token == "rt-123"


def test_exchange_code_missing_refresh_token_raises():
    def handler(request):
        return httpx.Response(200, json={"access_token": "at", "expires_in": 3600})

    http = httpx.Client(transport=httpx.MockTransport(handler))

    with pytest.raises(RuntimeError, match="No refresh_token"):
        exchange_code("auth-code", "cid", "secret", http)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_google_auth.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'scripts.google_auth'`.

- [ ] **Step 3: Write `scripts/__init__.py` and `scripts/google_auth.py`**

`scripts/__init__.py`:
```python
```

`scripts/google_auth.py`:
```python
"""One-time Gmail OAuth consent flow. Run:

    python -m scripts.google_auth --client-id ... --client-secret ... --account-env-name GOOGLE_OAUTH_EXECUTION

Prints the .env line to paste in. See README.md "Credential setup" -> Gmail.
"""

import argparse
import http.server
import json
import threading
import urllib.parse
import webbrowser

import httpx

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
REDIRECT_PORT = 8765
REDIRECT_URI = f"http://localhost:{REDIRECT_PORT}/"


def build_auth_url(client_id: str) -> str:
    params = {
        "client_id": client_id,
        "redirect_uri": REDIRECT_URI,
        "response_type": "code",
        "scope": SCOPE,
        "access_type": "offline",
        "prompt": "consent",
    }
    return f"{AUTH_URL}?{urllib.parse.urlencode(params)}"


def exchange_code(code: str, client_id: str, client_secret: str, http: httpx.Client) -> str:
    response = http.post(
        TOKEN_URL,
        data={
            "code": code,
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": REDIRECT_URI,
            "grant_type": "authorization_code",
        },
    )
    response.raise_for_status()
    tokens = response.json()
    if "refresh_token" not in tokens:
        raise RuntimeError(
            "No refresh_token in the token response — this Google account may "
            "already have an active grant for this OAuth client. Revoke it at "
            "https://myaccount.google.com/permissions and run this script again."
        )
    return tokens["refresh_token"]


class _CallbackHandler(http.server.BaseHTTPRequestHandler):
    code: str | None = None

    def do_GET(self):
        params = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        _CallbackHandler.code = params.get("code", [None])[0]
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(b"Authorization complete. You can close this tab.")

    def log_message(self, format, *args):  # noqa: A002 - stdlib signature
        pass


def run_consent_flow(client_id: str, client_secret: str) -> str:
    _CallbackHandler.code = None
    url = build_auth_url(client_id)
    print(f"Opening browser for consent:\n{url}\n")
    webbrowser.open(url)

    server = http.server.HTTPServer(("localhost", REDIRECT_PORT), _CallbackHandler)
    thread = threading.Thread(target=server.handle_request)
    thread.start()
    thread.join(timeout=120)

    if not _CallbackHandler.code:
        raise RuntimeError("Timed out waiting for the OAuth redirect — did the browser flow complete?")

    with httpx.Client() as http_client:
        return exchange_code(_CallbackHandler.code, client_id, client_secret, http_client)


def main() -> None:
    parser = argparse.ArgumentParser(description="One-time Gmail OAuth consent flow.")
    parser.add_argument("--client-id", required=True)
    parser.add_argument("--client-secret", required=True)
    parser.add_argument("--account-env-name", required=True, help="e.g. GOOGLE_OAUTH_EXECUTION")
    args = parser.parse_args()

    refresh_token = run_consent_flow(args.client_id, args.client_secret)
    blob = json.dumps({"client_id": args.client_id, "client_secret": args.client_secret, "refresh_token": refresh_token})
    print(f"\nAdd this line to .env:\n{args.account_env_name}={blob}")


if __name__ == "__main__":
    main()
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_google_auth.py -v`
Expected: PASS (3 tests).

- [ ] **Step 5: Commit**

```bash
git add scripts/__init__.py scripts/google_auth.py tests/test_google_auth.py
git commit -m "feat: add one-time Gmail OAuth consent flow script"
```

---

## Self-Review Notes

- **Spec coverage:** all 4 rows of §6.2 → Tasks 3–4. §5.2's `scripts/google_auth.py` requirement → Task 5. §6.2's HTML-strip/quote-strip requirement → `extract_text`/`strip_quoted_reply` in Task 2. §9's "do not fetch full bodies during search" → `search()` in Task 2 only ever calls `messages.get(format="metadata")`, never `format="full"`.
- **Placeholder scan:** none found.
- **Type consistency:** `GmailClient.search`/`get_thread`/`get_profile` signatures used identically across Tasks 2–4's tests and `_impl` functions. `find_unanswered_threads`'s `thread["last_message"]` shape is produced identically by `mail_unanswered_impl` and consumed identically by the pure function and its tests.
- **Known gap flagged, not silently dropped:** `run_consent_flow` (the interactive browser+local-server orchestration) is intentionally not unit-tested — it requires a real browser and real network I/O. Its two extractable pure/injectable pieces (`build_auth_url`, `exchange_code`) are fully tested; verify `run_consent_flow` manually once during the actual credential setup (spec §5.2, executed by Hakan, documented in the Integration plan's README).
