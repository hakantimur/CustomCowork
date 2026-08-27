import json
import os
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from pydantic import BaseModel, ValidationError
import yaml


class ConfigError(Exception):
    """Raised for any problem loading or validating execution-hub config. Always
    names the exact missing key or environment variable — never a bare traceback."""


class SlackWorkspaceConfig(BaseModel):
    id: str
    label: str
    domain: str
    token_env: str
    default: bool = False


class SlackConfig(BaseModel):
    workspaces: list[SlackWorkspaceConfig]
    bot_channels: dict[str, list[str]] = {}


class GmailAccountConfig(BaseModel):
    id: str
    address: str
    credentials_env: str
    default: bool = False


class GmailConfig(BaseModel):
    accounts: list[GmailAccountConfig]


class GithubOrgConfig(BaseModel):
    id: str
    login: str
    app_id_env: str
    private_key_env: str
    installation_id_env: str


class GithubConfig(BaseModel):
    orgs: list[GithubOrgConfig]


class IdentityConfig(BaseModel):
    slack_user_ids: dict[str, list[str]] = {}
    email_addresses: list[str] = []


class CacheConfig(BaseModel):
    ttl_seconds: int = 300
    directory: str = ".cache"


class ServerConfig(BaseModel):
    transport: Literal["stdio", "http"] = "stdio"
    host: str = "127.0.0.1"
    port: int = 8931


class AppConfig(BaseModel):
    slack: SlackConfig
    gmail: GmailConfig
    github: GithubConfig
    identity: IdentityConfig = IdentityConfig()
    cache: CacheConfig = CacheConfig()
    server: ServerConfig = ServerConfig()


def _config_path(explicit: Path | None) -> Path:
    if explicit is not None:
        return explicit
    env_path = os.environ.get("EXECUTION_HUB_CONFIG")
    if env_path:
        return Path(env_path)
    return Path("config.yaml")


def _validation_error_message(exc: ValidationError) -> str:
    first = exc.errors()[0]
    field = ".".join(str(part) for part in first["loc"])
    return f"config.yaml is invalid at '{field}': {first['msg']}"


def load_config(path: Path | None = None) -> AppConfig:
    load_dotenv()

    config_path = _config_path(path)
    if not config_path.exists():
        raise ConfigError(f"Config file not found: {config_path}")

    try:
        raw = yaml.safe_load(config_path.read_text()) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"config.yaml is not valid YAML: {exc}") from exc

    try:
        config = AppConfig(**raw)
    except ValidationError as exc:
        raise ConfigError(_validation_error_message(exc)) from exc

    _validate_env_vars(config)
    return config


def _validate_env_vars(config: AppConfig) -> None:
    missing: list[str] = []

    for workspace in config.slack.workspaces:
        if workspace.token_env not in os.environ:
            missing.append(workspace.token_env)
    for account in config.gmail.accounts:
        if account.credentials_env not in os.environ:
            missing.append(account.credentials_env)
        elif not _is_valid_gmail_blob(os.environ[account.credentials_env]):
            raise ConfigError(
                f"{account.credentials_env} is not valid JSON with client_id, "
                f"client_secret and refresh_token keys"
            )
    for org in config.github.orgs:
        for env_var in (org.app_id_env, org.private_key_env, org.installation_id_env):
            if env_var not in os.environ:
                missing.append(env_var)

    if missing:
        raise ConfigError(
            "Missing required environment variable(s): " + ", ".join(missing)
        )


def _is_valid_gmail_blob(value: str) -> bool:
    try:
        blob = json.loads(value)
    except json.JSONDecodeError:
        return False
    return isinstance(blob, dict) and {"client_id", "client_secret", "refresh_token"} <= blob.keys()


def resolve_default(items: list, id_field: str = "id") -> object:
    for item in items:
        if getattr(item, "default", False):
            return item
    if not items:
        raise ConfigError(f"No items configured to pick a default {id_field} from")
    return items[0]
