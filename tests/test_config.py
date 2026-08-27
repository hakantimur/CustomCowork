import pytest

from execution_hub.config import ConfigError, load_config


MINIMAL_YAML = """\
slack:
  workspaces:
    - id: execution_ai
      label: "Execution AI"
      domain: executionaiworkspace.slack.com
      token_env: SLACK_TOKEN_EXECUTION_AI
      default: true
gmail:
  accounts:
    - id: execution
      address: h.timur@executionai.net
      credentials_env: GOOGLE_OAUTH_EXECUTION
      default: true
github:
  orgs:
    - id: executionai
      login: ExecutionAI-net
      app_id_env: GITHUB_APP_ID_EXECUTIONAI
      private_key_env: GITHUB_APP_KEY_EXECUTIONAI
      installation_id_env: GITHUB_INSTALL_ID_EXECUTIONAI
identity:
  slack_user_ids:
    execution_ai: ["U0AJYURA3B5"]
  email_addresses:
    - h.timur@executionai.net
cache:
  ttl_seconds: 300
  directory: .cache
server:
  transport: stdio
  host: 127.0.0.1
  port: 8931
"""


def test_load_config_success(write_config, make_env, monkeypatch):
    path = write_config(MINIMAL_YAML)
    make_env(
        SLACK_TOKEN_EXECUTION_AI="xoxp-fake",
        GOOGLE_OAUTH_EXECUTION={"client_id": "x", "client_secret": "y", "refresh_token": "z"},
        GITHUB_APP_ID_EXECUTIONAI="123",
        GITHUB_APP_KEY_EXECUTIONAI="fake-pem",
        GITHUB_INSTALL_ID_EXECUTIONAI="456",
    )
    monkeypatch.setenv("EXECUTION_HUB_CONFIG", str(path))

    config = load_config()

    assert config.slack.workspaces[0].id == "execution_ai"
    assert config.gmail.accounts[0].default is True
    assert config.cache.ttl_seconds == 300


def test_load_config_missing_env_var_names_it(write_config, make_env, monkeypatch):
    path = write_config(MINIMAL_YAML)
    make_env(
        # SLACK_TOKEN_EXECUTION_AI intentionally omitted
        GOOGLE_OAUTH_EXECUTION={"client_id": "x", "client_secret": "y", "refresh_token": "z"},
        GITHUB_APP_ID_EXECUTIONAI="123",
        GITHUB_APP_KEY_EXECUTIONAI="fake-pem",
        GITHUB_INSTALL_ID_EXECUTIONAI="456",
    )
    monkeypatch.setenv("EXECUTION_HUB_CONFIG", str(path))

    with pytest.raises(ConfigError, match="SLACK_TOKEN_EXECUTION_AI"):
        load_config()


def test_load_config_missing_required_field_names_it(write_config, monkeypatch):
    path = write_config("slack:\n  workspaces: []\n")
    monkeypatch.setenv("EXECUTION_HUB_CONFIG", str(path))

    with pytest.raises(ConfigError, match="gmail"):
        load_config()


def test_load_config_missing_file(tmp_path, monkeypatch):
    monkeypatch.setenv("EXECUTION_HUB_CONFIG", str(tmp_path / "does_not_exist.yaml"))

    with pytest.raises(ConfigError, match="does_not_exist.yaml"):
        load_config()
