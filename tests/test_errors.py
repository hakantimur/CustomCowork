from execution_hub.errors import (
    auth_error,
    config_missing_error,
    not_found_error,
    rate_limited_error,
    scope_error,
    timeout_error,
)


def test_auth_error():
    msg = auth_error("vivibook")
    assert msg.startswith("Error:")
    assert "vivibook" in msg
    assert "expired" in msg


def test_scope_error():
    msg = scope_error("vivibook", "channels:history")
    assert "vivibook" in msg
    assert "channels:history" in msg


def test_scope_error_default_remediation_is_slack_text():
    msg = scope_error("x", "y")
    assert msg == (
        "Error: token for x lacks scope 'y'. "
        "Add it in api.slack.com → OAuth & Permissions and reinstall."
    )


def test_scope_error_custom_remediation_overrides_slack_text():
    msg = scope_error("x", "y", "custom remediation")
    assert "custom remediation" in msg
    assert "api.slack.com" not in msg


def test_rate_limited_error():
    msg = rate_limited_error("Slack")
    assert "Slack" in msg
    assert "3 retries" in msg


def test_not_found_error():
    msg = not_found_error("channel #dev-team", "vivibook")
    assert "channel #dev-team" in msg
    assert "vivibook" in msg


def test_timeout_error():
    msg = timeout_error("Gmail")
    assert "Gmail" in msg
    assert "timed out" in msg


def test_config_missing_error():
    msg = config_missing_error("SLACK_TOKEN_EXECUTION_AI")
    assert "SLACK_TOKEN_EXECUTION_AI" in msg
