import time
from datetime import datetime, timedelta, timezone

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
    assert pulls[0]["merged_at"] is None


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


def _dummy_client(private_key_pem):
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=[]))
    http = httpx.AsyncClient(transport=transport, timeout=30.0)
    return GithubClient(
        org_id="executionai",
        login="ExecutionAI-net",
        app_id="12345",
        private_key_pem=private_key_pem,
        installation_id="999",
        http=http,
    )


def test_to_github_since_converts_relative_duration(private_key_pem):
    client = _dummy_client(private_key_pem)
    before = datetime.now(timezone.utc) - timedelta(days=7)

    result = client._to_github_since("7d")

    parsed = datetime.strptime(result, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    assert result.endswith("Z")
    assert abs((parsed - before).total_seconds()) < 30


def test_to_github_since_converts_relative_hours(private_key_pem):
    client = _dummy_client(private_key_pem)
    before = datetime.now(timezone.utc) - timedelta(hours=24)

    result = client._to_github_since("24h")

    parsed = datetime.strptime(result, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    assert abs((parsed - before).total_seconds()) < 30


def test_to_github_since_passes_through_absolute_iso_date(private_key_pem):
    client = _dummy_client(private_key_pem)

    result = client._to_github_since("2026-08-01T00:00:00Z")

    assert result == "2026-08-01T00:00:00Z"


def test_to_github_since_accepts_date_only_iso(private_key_pem):
    client = _dummy_client(private_key_pem)

    result = client._to_github_since("2026-08-01")

    assert result == "2026-08-01T00:00:00Z"


def test_to_github_since_converts_non_utc_offset_to_utc(private_key_pem):
    client = _dummy_client(private_key_pem)

    result = client._to_github_since("2026-08-01T10:00:00+05:00")

    assert result == "2026-08-01T05:00:00Z"


def test_to_github_since_invalid_string_raises_tool_error(private_key_pem):
    client = _dummy_client(private_key_pem)

    with pytest.raises(ToolError, match="invalid date/duration"):
        client._to_github_since("not-a-date")


def test_to_github_since_none_returns_none(private_key_pem):
    client = _dummy_client(private_key_pem)

    assert client._to_github_since(None) is None


@pytest.mark.asyncio
async def test_list_commits_sends_converted_since_not_raw_relative_string(private_key_pem):
    seen_params = {}

    def handler(request):
        if request.url.path.endswith("/access_tokens"):
            return _install_token_response()
        seen_params["since"] = request.url.params.get("since")
        return httpx.Response(200, json=[])

    client = make_client(handler, private_key_pem)
    before = datetime.now(timezone.utc) - timedelta(days=7)

    await client.list_commits("ExecutionAI-net/repo1", since="7d")

    sent = seen_params["since"]
    assert sent != "7d"
    parsed = datetime.strptime(sent, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    assert abs((parsed - before).total_seconds()) < 30


@pytest.mark.asyncio
async def test_list_workflow_runs_sends_converted_since_not_raw_relative_string(private_key_pem):
    seen_params = {}

    def handler(request):
        if request.url.path.endswith("/access_tokens"):
            return _install_token_response()
        seen_params["created"] = request.url.params.get("created")
        return httpx.Response(200, json={"workflow_runs": []})

    client = make_client(handler, private_key_pem)

    await client.list_workflow_runs("ExecutionAI-net/repo1", since="24h")

    created = seen_params["created"]
    assert created is not None
    assert "24h" not in created
    assert created.startswith(">=")
    # strip the ">=" prefix and make sure the rest parses as ISO8601 with Z suffix
    datetime.strptime(created[2:], "%Y-%m-%dT%H:%M:%SZ")
