import asyncio
import base64
import re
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


def _find_mime_text(payload: dict, mime_type: str) -> str:
    if payload.get("mimeType") == mime_type and payload.get("body", {}).get("data"):
        return _decode_body(payload["body"]["data"])
    for part in payload.get("parts", []):
        found = _find_mime_text(part, mime_type)
        if found:
            return found
    return ""


def extract_text(payload: dict) -> str:
    """Prefer a text/plain leaf anywhere in the part tree; only fall back to
    text/html if no plain part exists. Gmail's multipart/alternative ordering
    is not guaranteed, so a single-pass recursion can otherwise return the
    html branch even when a cleaner plain one is present."""
    plain = _find_mime_text(payload, "text/plain")
    if plain:
        return plain
    html = _find_mime_text(payload, "text/html")
    if html:
        return _TAG_RE.sub("", html)
    return ""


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
