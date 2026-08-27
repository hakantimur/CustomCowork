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
                    message = scope_error(
                        self.login,
                        "installation permission",
                        "Update the GitHub App's permissions in Org Settings → Developer settings → GitHub Apps, then accept the new permission request from the app's installation page.",
                    )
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
