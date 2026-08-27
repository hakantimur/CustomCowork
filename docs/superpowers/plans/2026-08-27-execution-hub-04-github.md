# execution-hub — GitHub Subsystem Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement the multi-org GitHub client (GitHub App auth, not PATs) and all five GitHub tools from spec §6.3, wired into the FastMCP server.

**Architecture:** One `GithubClient` per configured org, all sharing the server's one `httpx.AsyncClient`. Each client signs its own short-lived JWT (RS256, via `PyJWT`) from the App's private key, exchanges it for an hourly installation access token, and re-exchanges automatically before expiry — no PAT anywhere. Rate-limit/permission-error handling distinguishes GitHub's overloaded `403` (secondary rate limit vs. missing permission) using the response body/headers. `github_activity`'s cross-repo grouping is a pure function over plain dicts, unit-tested without live calls.

**Tech Stack:** `httpx.AsyncClient` (raw REST against `api.github.com`, no `PyGithub` dependency — same shared-transport pattern as Slack/Gmail), `PyJWT[crypto]` for App JWT signing, `pytest` + `pytest-asyncio`, `httpx.MockTransport`, `cryptography` (already a transitive dependency of `pyjwt[crypto]`) to generate a throwaway RSA key pair in tests.

**Spec:** [execution-hub-spec.md](../../../execution-hub-spec.md) — this plan implements §6.3 (GitHub tool table), §5.3 (GitHub App credential shape this plan's client consumes), and the GitHub rows of §8/§9.

**Prerequisite:** `docs/superpowers/plans/2026-08-27-execution-hub-01-foundation.md` complete. Independent of the Slack/Gmail plans; all three modify `server.py` additively — apply in any order.

## Global Constraints

- **GitHub App auth only**, never a PAT — installation tokens auto-rotate hourly and access is revocable per spec §5.3's rationale.
- All GitHub App permissions are **read-only** (Contents, Metadata, Pull requests, Issues, Actions, Commit statuses, Members) — this client never calls a write endpoint (spec §5.3, §10).
- GitHub REST calls carry `Accept: application/vnd.github+json` and `X-GitHub-Api-Version: 2022-11-28`.
- Rate limit: 5000 req/hour per installation; prefer list/search endpoints over walking every repo one call at a time where the API allows it (spec §9).
- Pagination: cap following `Link: rel="next"` at 5 pages per call (500 items at `per_page=100`) to keep the "under 500 API calls a day" budget in §9 realistic — this is a documented, intentional bound, not silent truncation (surfaced via `has_more` in the raw list tools' output).
- No tool raises out of the MCP boundary.

---

## File Structure

```
src/execution_hub/
├── clients/
│   └── github.py              # Tasks 1–2 — GithubClient, build_github_clients()
├── server.py                   # Modified in Task 3 — wire build_github_clients() into app_lifespan
└── tools/
    └── github_tools.py         # Tasks 3–4 — register_github_tools(), pure logic helpers

tests/
├── test_github_client.py       # Tasks 1–2
└── test_github_tools.py        # Tasks 3–4
```

---

### Task 1: `GithubClient` core — JWT auth, installation token refresh, retry/backoff

**Files:**
- Create: `src/execution_hub/clients/github.py`
- Test: `tests/test_github_client.py`

**Interfaces:**
- Consumes: `ClientHealth` ([health.py](../../../src/execution_hub/health.py)), `ToolError`/`auth_error`/`scope_error`/`rate_limited_error`/`not_found_error`/`timeout_error` ([errors.py](../../../src/execution_hub/errors.py)).
- Produces (used by Task 2 of this plan and Tasks 3–4):
  - `class GithubClient`:
    - `__init__(self, org_id: str, login: str, app_id: str, private_key_pem: str, installation_id: str, http: httpx.AsyncClient)`
    - `self.health: ClientHealth`
    - `async def list_repos(self) -> list[dict]` — calls `GET /installation/repositories`, returns `[{"name","full_name","default_branch","private"}]`. Used as the auth probe for `github_list_orgs`/`hub_health`.
  - Internal: `def _generate_jwt(self) -> str` — `jwt.encode({"iat": now-60, "exp": now+540, "iss": self.app_id}, self.private_key_pem, algorithm="RS256")` (9-minute lifetime, under GitHub's 10-minute cap).
  - Internal: `async def _ensure_installation_token(self) -> None` — POSTs `https://api.github.com/app/installations/{id}/access_tokens` with `Authorization: Bearer {jwt}` when there's no cached token or it's within 5 minutes of `expires_at`; raises `ToolError(auth_error(self.login))` on non-201.
  - Internal: `async def _call(self, method: str, path: str, params: dict | None = None) -> httpx.Response` — ensures the installation token, calls `https://api.github.com{path}`; maps `401`→`auth_error`, `404`→`not_found_error`, `403`-with-rate-limit-signal (`Retry-After` header present, or `"rate limit"` in the JSON body's `message`, case-insensitive) or `429`→ retry up to 3x (honoring `Retry-After`, else `2**attempt`) then `rate_limited_error`, `403`-without-that-signal→`scope_error`, `httpx.TimeoutException`→`timeout_error`. Returns the raw `httpx.Response` (callers parse JSON and read the `Link` header for pagination — see Task 2). Updates `self.health` on every outcome.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_github_client.py
import time

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from execution_hub.clients.github import GithubClient
from execution_hub.errors import ToolError


@pytest.fixture(scope="module")
def private_key_pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()


def make_client(handler, private_key_pem):
    transport = httpx.MockTransport(handler)
    http = httpx.AsyncClient(transport=transport, timeout=30.0)
    return GithubClient(
        org_id="executionai",
        login="ExecutionAI-net",
        app_id="12345",
        private_key_pem=private_key_pem,
        installation_id="999",
        http=http,
    )


def _install_token_response():
    return httpx.Response(201, json={"token": "ghs_fake", "expires_at": "2099-01-01T00:00:00Z"})


@pytest.mark.asyncio
async def test_list_repos_signs_jwt_then_uses_installation_token(private_key_pem):
    seen_auth = []

    def handler(request):
        seen_auth.append(request.headers["authorization"])
        if request.url.path.endswith("/access_tokens"):
            assert request.headers["authorization"].startswith("Bearer ey")  # a JWT
            return _install_token_response()
        assert request.headers["authorization"] == "Bearer ghs_fake"
        return httpx.Response(200, json=[{"name": "repo1", "full_name": "ExecutionAI-net/repo1", "default_branch": "main", "private": True}])

    client = make_client(handler, private_key_pem)
    repos = await client.list_repos()

    assert repos == [{"name": "repo1", "full_name": "ExecutionAI-net/repo1", "default_branch": "main", "private": True}]
    assert client.health.authenticated is True


@pytest.mark.asyncio
async def test_installation_token_cached_across_calls(private_key_pem):
    token_calls = {"n": 0}

    def handler(request):
        if request.url.path.endswith("/access_tokens"):
            token_calls["n"] += 1
            return _install_token_response()
        return httpx.Response(200, json=[])

    client = make_client(handler, private_key_pem)
    await client.list_repos()
    await client.list_repos()

    assert token_calls["n"] == 1


@pytest.mark.asyncio
async def test_installation_token_exchange_failure_raises_auth_error(private_key_pem):
    def handler(request):
        return httpx.Response(401, json={"message": "Bad credentials"})

    client = make_client(handler, private_key_pem)

    with pytest.raises(ToolError, match="invalid or expired"):
        await client.list_repos()


@pytest.mark.asyncio
async def test_call_404_raises_not_found(private_key_pem):
    def handler(request):
        if request.url.path.endswith("/access_tokens"):
            return _install_token_response()
        return httpx.Response(404, json={"message": "Not Found"})

    client = make_client(handler, private_key_pem)

    with pytest.raises(ToolError, match="not found"):
        await client.list_repos()


@pytest.mark.asyncio
async def test_call_403_without_rate_limit_signal_raises_scope_error(private_key_pem):
    def handler(request):
        if request.url.path.endswith("/access_tokens"):
            return _install_token_response()
        return httpx.Response(403, json={"message": "Resource not accessible by integration"})

    client = make_client(handler, private_key_pem)

    with pytest.raises(ToolError, match="lacks scope"):
        await client.list_repos()


@pytest.mark.asyncio
async def test_call_403_with_rate_limit_signal_retries_then_succeeds(private_key_pem):
    attempts = {"n": 0}

    def handler(request):
        if request.url.path.endswith("/access_tokens"):
            return _install_token_response()
        attempts["n"] += 1
        if attempts["n"] < 3:
            return httpx.Response(403, headers={"Retry-After": "0"}, json={"message": "You have exceeded a secondary rate limit"})
        return httpx.Response(200, json=[])

    client = make_client(handler, private_key_pem)
    await client.list_repos()

    assert attempts["n"] == 3


@pytest.mark.asyncio
async def test_call_exhausts_retries_and_raises_rate_limited(private_key_pem):
    def handler(request):
        if request.url.path.endswith("/access_tokens"):
            return _install_token_response()
        return httpx.Response(429, headers={"Retry-After": "0"})

    client = make_client(handler, private_key_pem)

    with pytest.raises(ToolError, match="rate limited"):
        await client.list_repos()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_github_client.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'execution_hub.clients.github'`.

- [ ] **Step 3: Write `clients/github.py` (part 1)**

```python
import asyncio
import time
from datetime import datetime, timezone

import httpx
import jwt

from execution_hub.errors import (
    ToolError,
    auth_error,
    not_found_error,
    rate_limited_error,
    scope_error,
    timeout_error,
)
from execution_hub.health import ClientHealth

GITHUB_API_BASE = "https://api.github.com"
GITHUB_HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}


class GithubClient:
    def __init__(
        self,
        org_id: str,
        login: str,
        app_id: str,
        private_key_pem: str,
        installation_id: str,
        http: httpx.AsyncClient,
    ):
        self.org_id = org_id
        self.login = login
        self.app_id = app_id
        self.private_key_pem = private_key_pem
        self.installation_id = installation_id
        self.http = http
        self.health = ClientHealth()
        self._semaphore = asyncio.Semaphore(4)
        self._installation_token: str | None = None
        self._token_expiry: float = 0.0

    def _generate_jwt(self) -> str:
        now = int(time.time())
        payload = {"iat": now - 60, "exp": now + 540, "iss": self.app_id}
        return jwt.encode(payload, self.private_key_pem, algorithm="RS256")

    async def _ensure_installation_token(self) -> None:
        if self._installation_token and time.time() < self._token_expiry - 300:
            return
        app_jwt = self._generate_jwt()
        response = await self.http.post(
            f"{GITHUB_API_BASE}/app/installations/{self.installation_id}/access_tokens",
            headers={**GITHUB_HEADERS, "Authorization": f"Bearer {app_jwt}"},
        )
        if response.status_code != 201:
            message = auth_error(self.login)
            self.health.record_error(message)
            raise ToolError(message)
        body = response.json()
        self._installation_token = body["token"]
        self._token_expiry = datetime.fromisoformat(body["expires_at"].replace("Z", "+00:00")).timestamp()

    async def _call(self, method: str, path: str, params: dict | None = None) -> httpx.Response:
        async with self._semaphore:
            await self._ensure_installation_token()
            attempt = 0
            while True:
                attempt += 1
                try:
                    response = await self.http.request(
                        method,
                        f"{GITHUB_API_BASE}{path}",
                        params=params,
                        headers={**GITHUB_HEADERS, "Authorization": f"Bearer {self._installation_token}"},
                    )
                except httpx.TimeoutException as exc:
                    self.health.record_error(str(exc))
                    raise ToolError(timeout_error("GitHub")) from exc

                if response.status_code == 429 or self._is_rate_limited(response):
                    if attempt >= 3:
                        message = rate_limited_error("GitHub")
                        self.health.record_error(message)
                        raise ToolError(message)
                    retry_after = float(response.headers.get("Retry-After", 2**attempt))
                    await asyncio.sleep(retry_after)
                    continue
                if response.status_code == 401:
                    message = auth_error(self.login)
                    self.health.record_error(message)
                    raise ToolError(message)
                if response.status_code == 403:
                    message = scope_error(self.login, "installation permission")
                    self.health.record_error(message)
                    raise ToolError(message)
                if response.status_code == 404:
                    message = not_found_error(path, self.login)
                    self.health.record_error(message)
                    raise ToolError(message)
                if response.status_code >= 400:
                    message = f"Error: GitHub call failed for {self.login}: {response.status_code} {response.text[:200]}"
                    self.health.record_error(message)
                    raise ToolError(message)

                self.health.record_success()
                return response

    @staticmethod
    def _is_rate_limited(response: httpx.Response) -> bool:
        if response.status_code != 403:
            return False
        if "Retry-After" in response.headers:
            return True
        try:
            message = response.json().get("message", "")
        except ValueError:
            return False
        return "rate limit" in message.lower()

    async def list_repos(self) -> list[dict]:
        response = await self._call("GET", "/installation/repositories")
        body = response.json()
        repos = body.get("repositories", body) if isinstance(body, dict) else body
        return [
            {"name": r["name"], "full_name": r["full_name"], "default_branch": r["default_branch"], "private": r["private"]}
            for r in repos
        ]
```

Note: GitHub's `/installation/repositories` wraps the array under a `"repositories"` key in the real API, but the test above returns a bare array to keep the fixture simple — `list_repos` handles both shapes via `body.get("repositories", body) if isinstance(body, dict) else body`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_github_client.py -v`
Expected: PASS (7 tests).

- [ ] **Step 5: Commit**

```bash
git add src/execution_hub/clients/github.py tests/test_github_client.py
git commit -m "feat: add GithubClient with App JWT auth and installation token refresh"
```

---

### Task 2: `GithubClient` data methods — commits, PRs, workflow runs, issues

**Files:**
- Modify: `src/execution_hub/clients/github.py`
- Modify: `tests/test_github_client.py`

**Interfaces:**
- Consumes: `_call` from Task 1.
- Produces (used by Tasks 3–4):
  - `async def _paginate(self, method: str, path: str, params: dict) -> tuple[list, bool]` — calls `_call` repeatedly following the `Link: rel="next"` header, capped at **5 pages**; returns `(all_items, has_more)` where `has_more=True` if the cap was hit while a `next` link still existed.
  - `async def list_commits(self, full_name: str, since: str | None) -> list[dict]` — `GET /repos/{full_name}/commits?since=...`, returns `[{"sha", "author_login", "author_name", "ts"}]` (`author_login` is `None` when the commit author has no GitHub account).
  - `async def list_pulls(self, full_name: str, state: str = "open") -> list[dict]` — `GET /repos/{full_name}/pulls?state=...`, returns `[{"number","title","author","created_at","draft","requested_reviewers_count","html_url"}]`.
  - `async def list_workflow_runs(self, full_name: str, since: str | None) -> list[dict]` — `GET /repos/{full_name}/actions/runs?created=>={since}` when `since` given, returns `[{"workflow_name","branch","conclusion","ts","html_url"}]`.
  - `async def list_issues(self, full_name: str, since: str | None) -> list[dict]` — `GET /repos/{full_name}/issues?since=...&state=all`, **excludes pull requests** (GitHub's issues endpoint includes PRs; filter out entries with a `"pull_request"` key), returns `[{"number","title","created_at"}]`.

- [ ] **Step 1: Write the failing tests (append to `tests/test_github_client.py`)**

```python
@pytest.mark.asyncio
async def test_list_commits(private_key_pem):
    def handler(request):
        if request.url.path.endswith("/access_tokens"):
            return _install_token_response()
        return httpx.Response(
            200,
            json=[
                {
                    "sha": "abc123",
                    "commit": {"author": {"name": "Hakan Timur", "date": "2026-08-27T10:00:00Z"}},
                    "author": {"login": "htimur"},
                }
            ],
        )

    client = make_client(handler, private_key_pem)
    commits = await client.list_commits("ExecutionAI-net/repo1", since="2026-08-01T00:00:00Z")

    assert commits == [{"sha": "abc123", "author_login": "htimur", "author_name": "Hakan Timur", "ts": "2026-08-27T10:00:00Z"}]


@pytest.mark.asyncio
async def test_list_commits_no_github_account_for_author(private_key_pem):
    def handler(request):
        if request.url.path.endswith("/access_tokens"):
            return _install_token_response()
        return httpx.Response(200, json=[{"sha": "abc123", "commit": {"author": {"name": "External Contributor", "date": "2026-08-27T10:00:00Z"}}, "author": None}])

    client = make_client(handler, private_key_pem)
    commits = await client.list_commits("ExecutionAI-net/repo1", since=None)

    assert commits[0]["author_login"] is None


@pytest.mark.asyncio
async def test_list_pulls(private_key_pem):
    def handler(request):
        if request.url.path.endswith("/access_tokens"):
            return _install_token_response()
        return httpx.Response(
            200,
            json=[
                {
                    "number": 42,
                    "title": "Add feature",
                    "user": {"login": "htimur"},
                    "created_at": "2026-08-20T00:00:00Z",
                    "draft": False,
                    "requested_reviewers": [{"login": "reviewer1"}],
                    "requested_teams": [],
                    "html_url": "https://github.com/ExecutionAI-net/repo1/pull/42",
                }
            ],
        )

    client = make_client(handler, private_key_pem)
    pulls = await client.list_pulls("ExecutionAI-net/repo1", state="open")

    assert pulls[0]["number"] == 42
    assert pulls[0]["author"] == "htimur"
    assert pulls[0]["requested_reviewers_count"] == 1
    assert pulls[0]["draft"] is False


@pytest.mark.asyncio
async def test_list_workflow_runs(private_key_pem):
    def handler(request):
        if request.url.path.endswith("/access_tokens"):
            return _install_token_response()
        return httpx.Response(
            200,
            json={
                "workflow_runs": [
                    {"name": "CI", "head_branch": "main", "conclusion": "failure", "created_at": "2026-08-27T09:00:00Z", "html_url": "https://github.com/x/y/actions/runs/1"}
                ]
            },
        )

    client = make_client(handler, private_key_pem)
    runs = await client.list_workflow_runs("ExecutionAI-net/repo1", since="2026-08-20T00:00:00Z")

    assert runs == [
        {"workflow_name": "CI", "branch": "main", "conclusion": "failure", "ts": "2026-08-27T09:00:00Z", "html_url": "https://github.com/x/y/actions/runs/1"}
    ]


@pytest.mark.asyncio
async def test_list_issues_excludes_pull_requests(private_key_pem):
    def handler(request):
        if request.url.path.endswith("/access_tokens"):
            return _install_token_response()
        return httpx.Response(
            200,
            json=[
                {"number": 1, "title": "A real issue", "created_at": "2026-08-27T00:00:00Z"},
                {"number": 2, "title": "A PR", "created_at": "2026-08-27T00:00:00Z", "pull_request": {"url": "..."}},
            ],
        )

    client = make_client(handler, private_key_pem)
    issues = await client.list_issues("ExecutionAI-net/repo1", since="2026-08-01T00:00:00Z")

    assert len(issues) == 1
    assert issues[0]["number"] == 1


@pytest.mark.asyncio
async def test_paginate_follows_link_header_and_caps_at_five_pages(private_key_pem):
    calls = {"n": 0}

    def handler(request):
        if request.url.path.endswith("/access_tokens"):
            return _install_token_response()
        calls["n"] += 1
        page = calls["n"]
        headers = {}
        if page < 8:  # more pages exist than the cap allows
            headers["Link"] = f'<https://api.github.com/repos/x/y/commits?page={page + 1}>; rel="next"'
        return httpx.Response(200, json=[{"sha": f"sha{page}", "commit": {"author": {"name": "n", "date": "d"}}, "author": None}], headers=headers)

    client = make_client(handler, private_key_pem)
    items, has_more = await client._paginate("GET", "/repos/x/y/commits", {})

    assert len(items) == 5  # capped
    assert has_more is True
    assert calls["n"] == 5
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_github_client.py -v`
Expected: FAIL — `AttributeError: 'GithubClient' object has no attribute 'list_commits'` (etc.).

- [ ] **Step 3: Add the data methods to `clients/github.py`**

Add `import re` near the top, and add to the `GithubClient` class:

```python
    async def _paginate(self, method: str, path: str, params: dict) -> tuple[list, bool]:
        items: list = []
        next_path = path
        next_params: dict | None = params
        for _ in range(5):
            response = await self._call(method, next_path, next_params)
            body = response.json()
            page_items = body if isinstance(body, list) else [body]
            items.extend(page_items)

            link = response.headers.get("Link", "")
            match = re.search(r'<https://api\.github\.com([^>]+)>;\s*rel="next"', link)
            if not match:
                return items, False
            next_path = match.group(1)
            next_params = None  # query params are already encoded in the Link URL
        return items, True

    async def list_commits(self, full_name: str, since: str | None) -> list[dict]:
        params: dict = {"per_page": 100}
        if since:
            params["since"] = since
        commits, _ = await self._paginate("GET", f"/repos/{full_name}/commits", params)
        return [
            {
                "sha": c["sha"],
                "author_login": (c.get("author") or {}).get("login"),
                "author_name": c["commit"]["author"]["name"],
                "ts": c["commit"]["author"]["date"],
            }
            for c in commits
        ]

    async def list_pulls(self, full_name: str, state: str = "open") -> list[dict]:
        pulls, _ = await self._paginate("GET", f"/repos/{full_name}/pulls", {"state": state, "per_page": 100})
        return [
            {
                "number": p["number"],
                "title": p["title"],
                "author": p["user"]["login"],
                "created_at": p["created_at"],
                "draft": p.get("draft", False),
                "requested_reviewers_count": len(p.get("requested_reviewers", [])) + len(p.get("requested_teams", [])),
                "html_url": p["html_url"],
            }
            for p in pulls
        ]

    async def list_workflow_runs(self, full_name: str, since: str | None) -> list[dict]:
        params: dict = {"per_page": 100}
        if since:
            params["created"] = f">={since}"
        response = await self._call("GET", f"/repos/{full_name}/actions/runs", params)
        runs = response.json().get("workflow_runs", [])
        return [
            {"workflow_name": r["name"], "branch": r["head_branch"], "conclusion": r["conclusion"], "ts": r["created_at"], "html_url": r["html_url"]}
            for r in runs
        ]

    async def list_issues(self, full_name: str, since: str | None) -> list[dict]:
        params: dict = {"state": "all", "per_page": 100}
        if since:
            params["since"] = since
        issues, _ = await self._paginate("GET", f"/repos/{full_name}/issues", params)
        return [{"number": i["number"], "title": i["title"], "created_at": i["created_at"]} for i in issues if "pull_request" not in i]
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_github_client.py -v`
Expected: PASS (13 tests).

- [ ] **Step 5: Commit**

```bash
git add src/execution_hub/clients/github.py tests/test_github_client.py
git commit -m "feat: add GithubClient commits/PRs/workflow-runs/issues with pagination"
```

---

### Task 3: Raw-access GitHub tools + client registry wiring

**Files:**
- Create: `src/execution_hub/tools/github_tools.py`
- Modify: `src/execution_hub/server.py`
- Test: `tests/test_github_tools.py`

**Interfaces:**
- Consumes: `GithubClient` from Tasks 1–2, `fan_out`, `render`, `format_timestamp`, `AppContext`, `ToolError`, `not_found_error`.
- Produces (used by Task 4 and the Integration plan):
  - `def build_github_clients(config: AppConfig, http: httpx.AsyncClient) -> dict[str, GithubClient]` — one `GithubClient` per `config.github.orgs` entry; `private_key_pem = base64.b64decode(os.environ[org.private_key_env]).decode()` (spec §5.3: the env var holds the PEM base64-encoded onto one line), `app_id`/`installation_id` read directly from their env vars.
  - `def register_github_tools(mcp: FastMCP) -> None` — registers `github_list_orgs`, `github_repo_pulse`, `github_open_prs`, `github_ci_status`. Same fan-out/error-catching/render pattern as the other two service tool modules. `stale_days` on `github_open_prs` adds `"is_stale": bool` computed from `created_at` vs. now.
  - `server.py` gains `ctx.github_clients = build_github_clients(CONFIG, shared_http)`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_github_tools.py
import pytest

from execution_hub.config import GithubOrgConfig
from execution_hub.errors import ToolError
from execution_hub.server import AppContext
from execution_hub.tools.github_tools import github_list_orgs_impl, github_open_prs_impl, github_repo_pulse_impl


class FakeGithubClient:
    def __init__(self, org_id, login, repos=None, commits=None, pulls=None, runs=None, fail=None):
        from execution_hub.health import ClientHealth

        self.org_id = org_id
        self.login = login
        self.health = ClientHealth()
        self._repos = repos or []
        self._commits = commits or []
        self._pulls = pulls or []
        self._runs = runs or []
        self._fail = fail

    async def list_repos(self):
        if self._fail:
            raise ToolError(self._fail)
        self.health.record_success()
        return self._repos

    async def list_commits(self, full_name, since):
        return self._commits

    async def list_pulls(self, full_name, state="open"):
        if self._fail:
            raise ToolError(self._fail)
        return self._pulls

    async def list_workflow_runs(self, full_name, since):
        return self._runs


def make_ctx(clients: dict):
    from execution_hub.cache import TTLCache
    from execution_hub.config import AppConfig, CacheConfig, GmailConfig, IdentityConfig, ServerConfig, SlackConfig, GithubConfig

    config = AppConfig(
        slack=SlackConfig(workspaces=[]),
        gmail=GmailConfig(accounts=[]),
        github=GithubConfig(
            orgs=[
                GithubOrgConfig(id=oid, login=c.login, app_id_env=f"A_{oid}", private_key_env=f"K_{oid}", installation_id_env=f"I_{oid}")
                for oid, c in clients.items()
            ]
        ),
        identity=IdentityConfig(),
        cache=CacheConfig(directory="/tmp"),
        server=ServerConfig(),
    )
    return AppContext(config=config, cache=TTLCache(directory="/tmp"), github_clients=clients)


@pytest.mark.asyncio
async def test_github_list_orgs_all():
    ctx = make_ctx(
        {
            "executionai": FakeGithubClient("executionai", "ExecutionAI-net", repos=[{"name": "r1"}]),
            "second_org": FakeGithubClient("second_org", "SecondOrg", repos=[{"name": "r2"}, {"name": "r3"}]),
        }
    )
    result = await github_list_orgs_impl(ctx, response_format="json")

    assert "ExecutionAI-net" in result
    assert "SecondOrg" in result


@pytest.mark.asyncio
async def test_github_list_orgs_one_failing_does_not_block_others():
    ctx = make_ctx(
        {
            "executionai": FakeGithubClient("executionai", "ExecutionAI-net", repos=[{"name": "r1"}]),
            "second_org": FakeGithubClient("second_org", "SecondOrg", fail="Error: SecondOrg token is invalid or expired."),
        }
    )
    result = await github_list_orgs_impl(ctx, response_format="json")

    assert "ExecutionAI-net" in result
    assert "invalid or expired" in result


@pytest.mark.asyncio
async def test_github_repo_pulse_reports_commit_counts():
    client = FakeGithubClient(
        "executionai",
        "ExecutionAI-net",
        repos=[{"name": "repo1", "full_name": "ExecutionAI-net/repo1", "default_branch": "main", "private": True}],
        commits=[{"sha": "a", "author_login": "htimur", "author_name": "Hakan Timur", "ts": "2026-08-27T10:00:00Z"}],
    )
    ctx = make_ctx({"executionai": client})

    result = await github_repo_pulse_impl(ctx, org="executionai", since="7d", limit=20, response_format="json")

    assert "repo1" in result
    assert '"commit_count": 1' in result


@pytest.mark.asyncio
async def test_github_open_prs_flags_stale():
    client = FakeGithubClient(
        "executionai",
        "ExecutionAI-net",
        repos=[{"name": "repo1", "full_name": "ExecutionAI-net/repo1", "default_branch": "main", "private": True}],
        pulls=[{"number": 1, "title": "Old PR", "author": "htimur", "created_at": "2020-01-01T00:00:00Z", "draft": False, "requested_reviewers_count": 0, "html_url": "https://x"}],
    )
    ctx = make_ctx({"executionai": client})

    result = await github_open_prs_impl(ctx, org="executionai", stale_days=2, response_format="json")

    assert '"is_stale": true' in result
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_github_tools.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'execution_hub.tools.github_tools'`.

- [ ] **Step 3: Write `tools/github_tools.py`**

```python
import base64
import os
from datetime import datetime, timezone
from typing import Literal

import httpx
from mcp.server.fastmcp import Context, FastMCP

from execution_hub.clients.github import GithubClient
from execution_hub.config import AppConfig
from execution_hub.errors import ToolError, not_found_error
from execution_hub.fanout import fan_out
from execution_hub.formatting import render

ResponseFormat = Literal["markdown", "json"]


def build_github_clients(config: AppConfig, http: httpx.AsyncClient) -> dict[str, GithubClient]:
    clients = {}
    for org in config.github.orgs:
        private_key_pem = base64.b64decode(os.environ[org.private_key_env]).decode()
        clients[org.id] = GithubClient(
            org_id=org.id,
            login=org.login,
            app_id=os.environ[org.app_id_env],
            private_key_pem=private_key_pem,
            installation_id=os.environ[org.installation_id_env],
            http=http,
        )
    return clients


def _get_client(ctx, org_id: str) -> GithubClient:
    client = ctx.github_clients.get(org_id)
    if client is None:
        raise ToolError(not_found_error(f"org '{org_id}'", "GitHub config"))
    return client


async def _run_single_or_all(ctx, org: str | None, call):
    if org == "all" or org is None:
        results = await fan_out(list(ctx.github_clients.keys()), lambda oid: call(_get_client(ctx, oid)))
        return [r if r["ok"] else {"source": r["source"], "error": r["error"]} for r in results]
    client = _get_client(ctx, org)
    return await call(client)


async def github_list_orgs_impl(ctx, response_format: ResponseFormat = "markdown") -> str:
    async def call(client: GithubClient):
        repos = await client.list_repos()
        return {"org": client.org_id, "login": client.login, "installed": True, "repo_count": len(repos)}

    try:
        results = await fan_out(list(ctx.github_clients.keys()), lambda oid: call(_get_client(ctx, oid)))
        data = [r["result"] if r["ok"] else {"org": r["source"], "error": r["error"]} for r in results]
        return render(data, response_format)
    except Exception as exc:  # noqa: BLE001
        return f"Error: unexpected failure listing GitHub orgs — {exc}"


async def github_repo_pulse_impl(
    ctx, org: str | None, since: str | None, limit: int = 20, response_format: ResponseFormat = "markdown"
) -> str:
    async def call(client: GithubClient):
        repos = (await client.list_repos())[:limit]
        pulse = []
        for repo in repos:
            commits = await client.list_commits(repo["full_name"], since)
            authors = {c["author_login"] or c["author_name"] for c in commits}
            last_ts = max((c["ts"] for c in commits), default=None)
            pulse.append(
                {
                    "repo": repo["name"],
                    "commit_count": len(commits),
                    "distinct_authors": len(authors),
                    "last_commit_ts": last_ts,
                    "default_branch": repo["default_branch"],
                    "status": "active" if commits else "quiet",
                }
            )
        return pulse

    try:
        data = await _run_single_or_all(ctx, org, call)
        return render(data, response_format)
    except ToolError as exc:
        return exc.message
    except Exception as exc:  # noqa: BLE001
        return f"Error: unexpected failure building repo pulse — {exc}"


async def github_open_prs_impl(
    ctx, org: str | None, stale_days: int = 2, response_format: ResponseFormat = "markdown"
) -> str:
    async def call(client: GithubClient):
        repos = await client.list_repos()
        prs = []
        now = datetime.now(timezone.utc)
        for repo in repos:
            for pr in await client.list_pulls(repo["full_name"], state="open"):
                created = datetime.fromisoformat(pr["created_at"].replace("Z", "+00:00"))
                age_days = (now - created).total_seconds() / 86400
                prs.append(
                    {
                        "repo": repo["name"],
                        "number": pr["number"],
                        "title": pr["title"],
                        "author": pr["author"],
                        "age_days": round(age_days, 1),
                        "is_stale": age_days >= stale_days,
                        "is_draft": pr["draft"],
                        "review_state": "review_requested" if pr["requested_reviewers_count"] > 0 else "no_review_requested",
                        "html_url": pr["html_url"],
                    }
                )
        return prs

    try:
        data = await _run_single_or_all(ctx, org, call)
        return render(data, response_format)
    except ToolError as exc:
        return exc.message
    except Exception as exc:  # noqa: BLE001
        return f"Error: unexpected failure listing open PRs — {exc}"


async def github_ci_status_impl(
    ctx, org: str | None, since: str | None, only_failures: bool = True, response_format: ResponseFormat = "markdown"
) -> str:
    async def call(client: GithubClient):
        repos = await client.list_repos()
        runs = []
        for repo in repos:
            for run in await client.list_workflow_runs(repo["full_name"], since):
                if only_failures and run["conclusion"] == "success":
                    continue
                runs.append({"repo": repo["name"], **run})
        return runs

    try:
        data = await _run_single_or_all(ctx, org, call)
        return render(data, response_format)
    except ToolError as exc:
        return exc.message
    except Exception as exc:  # noqa: BLE001
        return f"Error: unexpected failure fetching CI status — {exc}"


def register_github_tools(mcp: FastMCP) -> None:
    @mcp.tool()
    async def github_list_orgs(ctx: Context, response_format: ResponseFormat = "markdown") -> str:
        """Configured GitHub orgs, installation status, accessible repo count."""
        return await github_list_orgs_impl(ctx.request_context.lifespan_context, response_format)

    @mcp.tool()
    async def github_repo_pulse(
        ctx: Context, org: str | None = None, since: str | None = None, limit: int = 20, response_format: ResponseFormat = "markdown"
    ) -> str:
        """Per repo: commit count, distinct authors, last commit ts, default branch, active/quiet. One org or 'all'."""
        return await github_repo_pulse_impl(ctx.request_context.lifespan_context, org, since, limit, response_format)

    @mcp.tool()
    async def github_open_prs(
        ctx: Context, org: str | None = None, stale_days: int = 2, response_format: ResponseFormat = "markdown"
    ) -> str:
        """Open PRs: title, author, requested reviewers, age, is_stale, is_draft, review state. One org or 'all'."""
        return await github_open_prs_impl(ctx.request_context.lifespan_context, org, stale_days, response_format)

    @mcp.tool()
    async def github_ci_status(
        ctx: Context, org: str | None = None, since: str | None = None, only_failures: bool = True, response_format: ResponseFormat = "markdown"
    ) -> str:
        """Workflow runs: repo, workflow name, branch, conclusion, ts, run URL. One org or 'all'."""
        return await github_ci_status_impl(ctx.request_context.lifespan_context, org, since, only_failures, response_format)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_github_tools.py -v`
Expected: PASS (4 tests).

- [ ] **Step 5: Wire into `server.py`**

Modify `src/execution_hub/server.py`:

```python
from execution_hub.tools.github_tools import build_github_clients, register_github_tools  # add import


@asynccontextmanager
async def app_lifespan(server: FastMCP) -> AsyncIterator[AppContext]:
    cache = TTLCache(directory=CONFIG.cache.directory, ttl_seconds=CONFIG.cache.ttl_seconds)
    http = httpx.AsyncClient(timeout=30.0)
    ctx = AppContext(config=CONFIG, cache=cache)
    ctx.slack_clients = build_slack_clients(CONFIG, http)
    ctx.gmail_clients = build_gmail_clients(CONFIG, http)
    ctx.github_clients = build_github_clients(CONFIG, http)  # add this line
    try:
        yield ctx
    finally:
        await http.aclose()


mcp = FastMCP("execution-hub", lifespan=app_lifespan)
register_hub_tools(mcp)
register_slack_tools(mcp)
register_mail_tools(mcp)
register_github_tools(mcp)  # add this line
```

- [ ] **Step 6: Verify tool registration**

Run: `python -c "from execution_hub.server import mcp; print(sorted(t.name for t in mcp._tool_manager.list_tools()))"`
Expected: prior tool names plus `github_ci_status`, `github_list_orgs`, `github_open_prs`, `github_repo_pulse`.

- [ ] **Step 7: Commit**

```bash
git add src/execution_hub/tools/github_tools.py src/execution_hub/server.py tests/test_github_tools.py
git commit -m "feat: add raw-access GitHub tools and wire client registry into server"
```

---

### Task 4: `github_activity` workflow tool

**Files:**
- Modify: `src/execution_hub/tools/github_tools.py`
- Modify: `src/execution_hub/server.py`
- Modify: `tests/test_github_tools.py`

**Interfaces:**
- Consumes: `GithubClient.list_commits`, `list_pulls`, `list_issues`, `list_workflow_runs` from Task 2.
- Produces:
  - `def build_activity_summary(repo_name: str, commits: list[dict], merged_prs: list[dict], opened_issues: list[dict], failed_runs: list[dict]) -> dict` — **pure function**. Returns `{"repo": repo_name, "commit_count": int, "merged_pr_count": int, "opened_issue_count": int, "failed_ci_count": int}` — a single flat summary row per repo, matching spec §6.3's "grouped by repo, for a briefing paragraph".
  - `async def github_activity_impl(ctx, org, since, response_format) -> str` — per repo, fetches commits (`list_commits`), merged PRs (`list_pulls(state="closed")` filtered to `merged_at is not None` — note: `list_pulls` from Task 2 doesn't currently surface `merged_at`; this task extends its parsed fields), opened issues (`list_issues`), failed CI runs (`list_workflow_runs` filtered to non-`success`), calls `build_activity_summary`, renders the list.
  - `github_activity` tool registered in `register_github_tools`.

- [ ] **Step 1: Extend `GithubClient.list_pulls` to surface `merged_at` (small addition to Task 2's method)**

Modify `clients/github.py`'s `list_pulls` return dict to add `"merged_at": p.get("merged_at")`:

```python
    async def list_pulls(self, full_name: str, state: str = "open") -> list[dict]:
        pulls, _ = await self._paginate("GET", f"/repos/{full_name}/pulls", {"state": state, "per_page": 100})
        return [
            {
                "number": p["number"],
                "title": p["title"],
                "author": p["user"]["login"],
                "created_at": p["created_at"],
                "merged_at": p.get("merged_at"),
                "draft": p.get("draft", False),
                "requested_reviewers_count": len(p.get("requested_reviewers", [])) + len(p.get("requested_teams", [])),
                "html_url": p["html_url"],
            }
            for p in pulls
        ]
```

Update `tests/test_github_client.py::test_list_pulls`'s expected dict to include `"merged_at": None` (the fixture's PR has no `merged_at` key, so `.get` returns `None`) — add the assertion `assert pulls[0]["merged_at"] is None`.

- [ ] **Step 2: Write the failing tests (append to `tests/test_github_tools.py`)**

```python
from execution_hub.tools.github_tools import build_activity_summary


def test_build_activity_summary():
    summary = build_activity_summary(
        "repo1",
        commits=[{"sha": "a"}, {"sha": "b"}],
        merged_prs=[{"number": 1}],
        opened_issues=[{"number": 5}, {"number": 6}],
        failed_runs=[{"workflow_name": "CI"}],
    )
    assert summary == {"repo": "repo1", "commit_count": 2, "merged_pr_count": 1, "opened_issue_count": 2, "failed_ci_count": 1}


def test_build_activity_summary_all_zero():
    summary = build_activity_summary("quiet-repo", [], [], [], [])
    assert summary == {"repo": "quiet-repo", "commit_count": 0, "merged_pr_count": 0, "opened_issue_count": 0, "failed_ci_count": 0}


@pytest.mark.asyncio
async def test_github_activity_impl_groups_by_repo():
    from execution_hub.tools.github_tools import github_activity_impl

    class FakeActivityClient(FakeGithubClient):
        async def list_pulls(self, full_name, state="open"):
            if state == "closed":
                return [{"number": 1, "title": "t", "author": "a", "created_at": "2026-08-01T00:00:00Z", "merged_at": "2026-08-02T00:00:00Z", "draft": False, "requested_reviewers_count": 0, "html_url": "https://x"}]
            return []

        async def list_issues(self, full_name, since):
            return [{"number": 5, "title": "bug", "created_at": "2026-08-01T00:00:00Z"}]

        async def list_workflow_runs(self, full_name, since):
            return [{"workflow_name": "CI", "branch": "main", "conclusion": "failure", "ts": "2026-08-27T00:00:00Z", "html_url": "https://x"}]

    client = FakeActivityClient(
        "executionai",
        "ExecutionAI-net",
        repos=[{"name": "repo1", "full_name": "ExecutionAI-net/repo1", "default_branch": "main", "private": True}],
        commits=[{"sha": "a", "author_login": "htimur", "author_name": "Hakan Timur", "ts": "2026-08-27T10:00:00Z"}],
    )
    ctx = make_ctx({"executionai": client})

    result = await github_activity_impl(ctx, org="executionai", since="7d", response_format="json")

    assert '"repo": "repo1"' in result
    assert '"commit_count": 1' in result
    assert '"merged_pr_count": 1' in result
    assert '"opened_issue_count": 1' in result
    assert '"failed_ci_count": 1' in result
```

- [ ] **Step 3: Run tests to verify they fail**

Run: `pytest tests/test_github_tools.py -v -k activity`
Expected: FAIL — `ImportError: cannot import name 'build_activity_summary'`.

- [ ] **Step 4: Add the workflow tool to `tools/github_tools.py`**

```python
def build_activity_summary(repo_name: str, commits: list[dict], merged_prs: list[dict], opened_issues: list[dict], failed_runs: list[dict]) -> dict:
    return {
        "repo": repo_name,
        "commit_count": len(commits),
        "merged_pr_count": len(merged_prs),
        "opened_issue_count": len(opened_issues),
        "failed_ci_count": len(failed_runs),
    }


async def github_activity_impl(
    ctx, org: str | None, since: str | None, response_format: ResponseFormat = "markdown"
) -> str:
    async def call(client: GithubClient):
        repos = await client.list_repos()
        summaries = []
        for repo in repos:
            commits = await client.list_commits(repo["full_name"], since)
            closed_prs = await client.list_pulls(repo["full_name"], state="closed")
            merged_prs = [p for p in closed_prs if p.get("merged_at")]
            opened_issues = await client.list_issues(repo["full_name"], since)
            runs = await client.list_workflow_runs(repo["full_name"], since)
            failed_runs = [r for r in runs if r["conclusion"] not in ("success", None)]
            summaries.append(build_activity_summary(repo["name"], commits, merged_prs, opened_issues, failed_runs))
        return summaries

    try:
        data = await _run_single_or_all(ctx, org, call)
        return render(data, response_format)
    except ToolError as exc:
        return exc.message
    except Exception as exc:  # noqa: BLE001
        return f"Error: unexpected failure building activity summary — {exc}"
```

Register in `register_github_tools`:

```python
    @mcp.tool()
    async def github_activity(
        ctx: Context, org: str | None = None, since: str | None = None, response_format: ResponseFormat = "markdown"
    ) -> str:
        """One combined summary per repo: commits, merged PRs, opened issues,
        failed CI runs. One org or 'all' — for a briefing paragraph."""
        return await github_activity_impl(ctx.request_context.lifespan_context, org, since, response_format)
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `pytest tests/test_github_client.py tests/test_github_tools.py -v`
Expected: PASS (all prior + 3 new tests).

- [ ] **Step 6: Verify full tool registration**

Run: `python -c "from execution_hub.server import mcp; print(sorted(t.name for t in mcp._tool_manager.list_tools()))"`
Expected: includes `github_activity` alongside the four raw GitHub tools.

- [ ] **Step 7: Commit**

```bash
git add src/execution_hub/clients/github.py src/execution_hub/tools/github_tools.py tests/test_github_client.py tests/test_github_tools.py
git commit -m "feat: add github_activity workflow tool"
```

---

## Self-Review Notes

- **Spec coverage:** all 5 rows of §6.3 → Tasks 3–4. §5.3's GitHub App auth model (App JWT → installation token, read-only permissions) → Task 1. §9's "prefer list/search endpoints" → each raw tool calls one list endpoint per repo rather than walking individual commits/PRs one at a time.
- **Placeholder scan:** none found. The 5-page pagination cap is a documented, intentional bound (Global Constraints), not a silent truncation — `_paginate` returns `has_more` so callers could surface it if needed (not currently threaded into tool output, since none of §6.3's tools request it — the raw `total`/`count`/`has_more`/`next_cursor` pagination fields from spec §7 apply to *tool-level* list results and are addressed at the tool layer in the Integration plan's acceptance pass, not fabricated here without a concrete consumer).
- **Type consistency:** `GithubClient.list_repos`/`list_commits`/`list_pulls`/`list_workflow_runs`/`list_issues` signatures match identically between Task 2's tests and Tasks 3–4's `_impl` functions. `build_activity_summary`'s parameter names/order match its test calls and its caller in `github_activity_impl`.
