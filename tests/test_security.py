# tests/test_security.py
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_gitignore_covers_required_patterns():
    gitignore = (REPO_ROOT / ".gitignore").read_text()
    required = [".env", "*.pem", "tokens/", ".cache/", "config.yaml"]
    missing = [pattern for pattern in required if pattern not in gitignore]
    assert not missing, f".gitignore is missing required pattern(s): {missing}"


def test_env_example_documents_every_credential_variable_with_placeholder_only():
    env_example = (REPO_ROOT / ".env.example").read_text()
    required_vars = [
        "SLACK_TOKEN_EXECUTION_AI",
        "SLACK_TOKEN_VIVIBOOK",
        "SLACK_TOKEN_SVOLGO",
        "SLACK_TOKEN_DREEMLI",
        "GOOGLE_OAUTH_EXECUTION",
        "GOOGLE_OAUTH_TMU",
        "GITHUB_APP_ID_EXECUTIONAI",
        "GITHUB_APP_KEY_EXECUTIONAI",
        "GITHUB_INSTALL_ID_EXECUTIONAI",
    ]
    for var in required_vars:
        assert var in env_example, f"{var} is not documented in .env.example"
    assert "REPLACE_ME" in env_example  # placeholders, not real values


def test_config_example_never_contains_a_token_shaped_value():
    config_example = (REPO_ROOT / "config.example.yaml").read_text()
    assert "xoxp-" not in config_example
    assert "BEGIN" not in config_example  # no inline PEM
    assert "token:" not in config_example.replace("token_env:", "")  # only *_env pointers, never a literal token key


def test_config_yaml_is_gitignored_not_just_example():
    gitignore_lines = (REPO_ROOT / ".gitignore").read_text().splitlines()
    assert "config.yaml" in gitignore_lines
