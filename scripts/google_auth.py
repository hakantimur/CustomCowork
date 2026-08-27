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
    server.timeout = 120
    thread = threading.Thread(target=server.handle_request, daemon=True)
    thread.start()
    try:
        thread.join(timeout=120)
    finally:
        server.server_close()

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
