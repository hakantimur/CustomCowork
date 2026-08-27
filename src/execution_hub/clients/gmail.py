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
                    message = scope_error(
                        self.address,
                        "gmail.readonly",
                        "Re-run the OAuth consent flow with that scope granted (see README §Credentials — Gmail).",
                    )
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
