class ToolError(Exception):
    """Internal signal carrying an already-formatted, agent-actionable error
    string. Client/tool code catches HTTP/auth failures and raises this;
    the tool boundary converts it to a plain returned string, never a raise."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def auth_error(target: str) -> str:
    return (
        f"Error: {target} token is invalid or expired. "
        f"Re-run the OAuth flow for {target}; see README §Credentials."
    )


def scope_error(target: str, scope: str, remediation: str | None = None) -> str:
    remediation = remediation or "Add it in api.slack.com → OAuth & Permissions and reinstall."
    return f"Error: token for {target} lacks scope '{scope}'. {remediation}"


def rate_limited_error(service: str) -> str:
    return (
        f"Error: rate limited by {service} after 3 retries. "
        f"Narrow the time window or reduce channel count."
    )


def not_found_error(resource: str, target: str) -> str:
    return (
        f"Error: {resource} not found in {target}. "
        f"Check the id, or the authenticated user may not be a member."
    )


def timeout_error(service: str) -> str:
    return f"Error: {service} timed out. Retry with a smaller limit or narrower date range."


def config_missing_error(detail: str) -> str:
    return f"Error: configuration problem — {detail}. Fix config.yaml/.env and restart the server."
