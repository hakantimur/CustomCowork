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
