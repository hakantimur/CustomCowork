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
