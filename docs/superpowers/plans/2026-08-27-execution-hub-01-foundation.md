# execution-hub — Foundation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Stand up the execution-hub repo skeleton — packaging, config loading, shared error/formatting/cache/fan-out/health infrastructure, and a FastMCP server shell with lifespan-managed app state — so the Slack, Gmail and GitHub subsystem plans have a stable foundation to build on.

**Architecture:** A `FastMCP` server (`server.py`) owns a lifespan-scoped `AppContext` dataclass holding the validated config, a disk-backed TTL cache, and (initially empty) per-service client registries. Config is loaded once at module import time so a bad `config.yaml`/`.env` fails the process immediately, before the server starts accepting connections. Shared cross-cutting concerns (error formatting, markdown/json rendering, TTL caching, concurrent fan-out, client health tracking) live in single-purpose modules under `src/execution_hub/` so client and tool code (added by later plans) never reimplements them.

**Tech Stack:** Python 3.11+, `mcp[cli]` (official MCP Python SDK / FastMCP), `httpx`, `pydantic` v2, `pydantic-settings`, `pyyaml`, `python-dotenv`, `pytest` + `pytest-asyncio`.

**Spec:** [execution-hub-spec.md](../../../execution-hub-spec.md) — this plan implements §3 (repo layout), §4 (configuration), the shared-infra bullets of §7, the error contract of §8, and the `hub_health` row of §6.4.

## Global Constraints

- Python **3.11+** only (uses `tomllib`/modern typing; enforced via `requires-python` in `pyproject.toml`).
- No token, refresh token, PEM, or message body is ever written to logs — log tool names, parameter names (values redacted), durations, error codes only (spec §10).
- `.env` must be in `.gitignore` **before the first commit**. `config.yaml` (the real, filled-in one) is also gitignored — only `config.example.yaml` is committed.
- Timestamps are always rendered `YYYY-MM-DD HH:MM +03` (Europe/Istanbul), never epoch, never UTC-only (spec §7).
- Every tool (added in later plans) must never raise out of the MCP boundary — errors come back as actionable strings per the table in spec §8. This plan builds the `errors.py` helpers that make that possible; later plans are responsible for actually catching exceptions at the tool layer.
- Repo is private; this plan does not touch remote/GitHub repo creation — that is a manual step for Hakan.

---

## File Structure

```
execution-hub/
├── README.md                       # Task 1 — skeleton, filled in fully by the integration plan
├── pyproject.toml                  # Task 1
├── .env.example                    # Task 1
├── .gitignore                      # Task 1
├── config.example.yaml             # Task 1
├── src/execution_hub/
│   ├── __init__.py                 # Task 1
│   ├── config.py                   # Task 2 — pydantic models + loader
│   ├── errors.py                   # Task 3 — ConfigError + spec-§8 error strings
│   ├── formatting.py                # Task 4 — timestamps, user labels, truncation, render()
│   ├── cache.py                    # Task 5 — TTLCache (disk-backed)
│   ├── fanout.py                   # Task 6 — fan_out() concurrency helper
│   ├── health.py                   # Task 6 — ClientHealth dataclass + mixin, shared by all clients
│   ├── server.py                   # Task 7 — FastMCP instance, AppContext, lifespan, transport switch
│   ├── clients/__init__.py         # Task 1 — empty package, populated by later plans
│   └── tools/
│       ├── __init__.py             # Task 1
│       └── hub_tools.py            # Task 7 — hub_health tool
└── tests/
    ├── __init__.py                 # Task 1
    ├── conftest.py                 # Task 1 — tmp_path-based config/env fixtures
    ├── test_config.py              # Task 2
    ├── test_errors.py              # Task 3
    ├── test_formatting.py          # Task 4
    ├── test_cache.py               # Task 5
    ├── test_fanout.py              # Task 6
    └── test_hub_tools.py           # Task 7
```

`clients/slack.py`, `clients/gmail.py`, `clients/github.py` and `tools/slack_tools.py`, `tools/mail_tools.py`, `tools/github_tools.py` are **not** created by this plan — they belong to the Slack/Gmail/GitHub subsystem plans, which each modify `server.py` to wire themselves in.

---

### Task 1: Repo scaffolding

**Files:**
- Create: `pyproject.toml`
- Create: `.gitignore`
- Create: `.env.example`
- Create: `config.example.yaml`
- Create: `README.md`
- Create: `src/execution_hub/__init__.py`
- Create: `src/execution_hub/clients/__init__.py`
- Create: `src/execution_hub/tools/__init__.py`
- Create: `tests/__init__.py`
- Create: `tests/conftest.py`

**Interfaces:**
- Produces: an installable `execution_hub` package (`pip install -e ".[dev]"` succeeds); `tests/conftest.py` exposes two fixtures later tasks rely on: `make_env(tmp_path, monkeypatch, **env_vars)` and `write_config(tmp_path, yaml_text)`.

- [ ] **Step 1: Write `pyproject.toml`**

```toml
[project]
name = "execution-hub"
version = "0.1.0"
description = "Multi-account Slack/Gmail/GitHub MCP server"
requires-python = ">=3.11"
dependencies = [
    "mcp[cli]>=1.2.0",
    "httpx>=0.27",
    "pydantic>=2.7",
    "pydantic-settings>=2.3",
    "pyyaml>=6.0",
    "python-dotenv>=1.0",
    "pyjwt[crypto]>=2.9",
    "tzdata>=2024.1",
]

[project.optional-dependencies]
dev = ["pytest>=8.0", "pytest-asyncio>=0.23"]

[project.scripts]
execution-hub = "execution_hub.server:main"

[tool.pytest.ini_options]
asyncio_mode = "auto"
testpaths = ["tests"]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/execution_hub"]
```

- [ ] **Step 2: Write `.gitignore`**

```gitignore
.env
*.pem
tokens/
.cache/
config.yaml

__pycache__/
*.pyc
.pytest_cache/
*.egg-info/
.venv/
build/
dist/
```

- [ ] **Step 3: Write `.env.example`**

```dotenv
# Slack — one User OAuth Token (xoxp-...) per workspace app.
# See README.md "Credential setup" before creating these apps.
SLACK_TOKEN_EXECUTION_AI=xoxp-REPLACE_ME
SLACK_TOKEN_VIVIBOOK=xoxp-REPLACE_ME
SLACK_TOKEN_SVOLGO=xoxp-REPLACE_ME
SLACK_TOKEN_DREEMLI=xoxp-REPLACE_ME

# Gmail — one JSON blob per account: {"client_id": "...", "client_secret": "...", "refresh_token": "..."}
# Generate with: python -m scripts.google_auth
GOOGLE_OAUTH_EXECUTION={"client_id":"REPLACE_ME","client_secret":"REPLACE_ME","refresh_token":"REPLACE_ME"}
GOOGLE_OAUTH_TMU={"client_id":"REPLACE_ME","client_secret":"REPLACE_ME","refresh_token":"REPLACE_ME"}

# GitHub App per org. *_KEY_* is the PEM, base64-encoded onto a single line.
GITHUB_APP_ID_EXECUTIONAI=REPLACE_ME
GITHUB_APP_KEY_EXECUTIONAI=REPLACE_ME
GITHUB_INSTALL_ID_EXECUTIONAI=REPLACE_ME
GITHUB_APP_ID_SECOND=REPLACE_ME
GITHUB_APP_KEY_SECOND=REPLACE_ME
GITHUB_INSTALL_ID_SECOND=REPLACE_ME
```

- [ ] **Step 4: Write `config.example.yaml`**

Copy verbatim from spec §4 (the full `slack:` / `gmail:` / `github:` / `identity:` / `cache:` / `server:` block starting at [execution-hub-spec.md:124](../../../execution-hub-spec.md)).

- [ ] **Step 5: Write `README.md` skeleton**

```markdown
# execution-hub

Multi-account Slack, Gmail and GitHub read-access MCP server. See
`execution-hub-spec.md` in the parent repo for the full design.

## Setup

1. `pip install -e ".[dev]"`
2. `cp config.example.yaml config.yaml` and fill in real workspace/account/org ids
3. `cp .env.example .env` and fill in real credentials — see "Credential setup" below
4. `python -m execution_hub.server`

## Credential setup

TODO — filled in by the integration plan (docs/superpowers/plans/2026-08-27-execution-hub-05-integration.md).

## Running tests

```bash
pytest
```
```

- [ ] **Step 6: Create empty package files**

`src/execution_hub/__init__.py`:
```python
```

`src/execution_hub/clients/__init__.py`:
```python
```

`src/execution_hub/tools/__init__.py`:
```python
```

`tests/__init__.py`:
```python
```

- [ ] **Step 7: Write `tests/conftest.py`**

```python
import json
import textwrap

import pytest


@pytest.fixture
def write_config(tmp_path):
    def _write(yaml_text: str):
        path = tmp_path / "config.yaml"
        path.write_text(textwrap.dedent(yaml_text))
        return path

    return _write


@pytest.fixture
def make_env(monkeypatch):
    def _set(**env_vars):
        for key, value in env_vars.items():
            if not isinstance(value, str):
                value = json.dumps(value)
            monkeypatch.setenv(key, value)

    return _set
```

- [ ] **Step 8: Verify the package installs**

Run: `pip install -e ".[dev]"`
Expected: exits 0, `execution-hub` installed in editable mode.

Run: `python -c "import execution_hub; print('ok')"`
Expected: prints `ok`.

- [ ] **Step 9: Commit**

```bash
git init
git add pyproject.toml .gitignore .env.example config.example.yaml README.md src tests
git commit -m "chore: scaffold execution-hub package"
```

---

### Task 2: Config loading (`config.py`)

**Files:**
- Create: `src/execution_hub/config.py`
- Test: `tests/test_config.py`

**Interfaces:**
- Consumes: nothing from earlier tasks except the `write_config` / `make_env` fixtures.
- Produces (used by every later task/plan):
  - `class SlackWorkspaceConfig(BaseModel)`: `id: str`, `label: str`, `domain: str`, `token_env: str`, `default: bool = False`
  - `class SlackConfig(BaseModel)`: `workspaces: list[SlackWorkspaceConfig]`, `bot_channels: dict[str, list[str]] = {}`
  - `class GmailAccountConfig(BaseModel)`: `id: str`, `address: str`, `credentials_env: str`, `default: bool = False`
  - `class GmailConfig(BaseModel)`: `accounts: list[GmailAccountConfig]`
  - `class GithubOrgConfig(BaseModel)`: `id: str`, `login: str`, `app_id_env: str`, `private_key_env: str`, `installation_id_env: str`
  - `class GithubConfig(BaseModel)`: `orgs: list[GithubOrgConfig]`
  - `class IdentityConfig(BaseModel)`: `slack_user_ids: dict[str, list[str]] = {}`, `email_addresses: list[str] = []`
  - `class CacheConfig(BaseModel)`: `ttl_seconds: int = 300`, `directory: str = ".cache"`
  - `class ServerConfig(BaseModel)`: `transport: Literal["stdio", "http"] = "stdio"`, `host: str = "127.0.0.1"`, `port: int = 8931`
  - `class AppConfig(BaseModel)`: `slack: SlackConfig`, `gmail: GmailConfig`, `github: GithubConfig`, `identity: IdentityConfig`, `cache: CacheConfig`, `server: ServerConfig`
  - `class ConfigError(Exception)`: raised with a message naming the exact missing key or env var
  - `def load_config(path: Path | None = None) -> AppConfig` — reads `config.yaml` (or `EXECUTION_HUB_CONFIG` env var, or `path`), loads `.env` via `python-dotenv`, validates shape, then validates every `*_env` field names a variable present in `os.environ`. Raises `ConfigError` (not a bare `pydantic.ValidationError`) on any problem, with a message naming the exact field/path or env var.
  - `def resolve_default(items: list, id_field: str = "id") -> object` — returns the item with `default=True`, or the first item if none is marked default, for tools that receive no explicit workspace/account/org.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_config.py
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_config.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'execution_hub.config'` (or `ImportError`).

- [ ] **Step 3: Write `config.py`**

```python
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


def resolve_default(items, id_field: str = "id"):
    for item in items:
        if getattr(item, "default", False):
            return item
    if not items:
        raise ConfigError(f"No items configured to pick a default {id_field} from")
    return items[0]
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_config.py -v`
Expected: PASS (4 tests).

- [ ] **Step 5: Commit**

```bash
git add src/execution_hub/config.py tests/test_config.py
git commit -m "feat: add pydantic config loader with fail-loud env validation"
```

---

### Task 3: Error formatting (`errors.py`)

**Files:**
- Create: `src/execution_hub/errors.py`
- Test: `tests/test_errors.py`

**Interfaces:**
- Consumes: nothing.
- Produces (used by every client/tool task in later plans):
  - `class ToolError(Exception)`: `.message: str` — the pre-formatted, agent-actionable string. Client/tool code raises this internally and callers convert it to a plain string; it never crosses the MCP boundary as a raised exception.
  - `def auth_error(target: str) -> str`
  - `def scope_error(target: str, scope: str) -> str`
  - `def rate_limited_error(service: str) -> str`
  - `def not_found_error(resource: str, target: str) -> str`
  - `def timeout_error(service: str) -> str`
  - `def config_missing_error(detail: str) -> str` (thin wrapper so tool code has one place to format `ConfigError` text consistently, even though `ConfigError` itself is raised at startup per spec §8's last row)

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_errors.py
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_errors.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'execution_hub.errors'`.

- [ ] **Step 3: Write `errors.py`**

```python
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


def scope_error(target: str, scope: str) -> str:
    return (
        f"Error: token for {target} lacks scope '{scope}'. "
        f"Add it in api.slack.com → OAuth & Permissions and reinstall."
    )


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
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_errors.py -v`
Expected: PASS (6 tests).

- [ ] **Step 5: Commit**

```bash
git add src/execution_hub/errors.py tests/test_errors.py
git commit -m "feat: add spec-§8 error string formatters"
```

---

### Task 4: Formatting (`formatting.py`)

**Files:**
- Create: `src/execution_hub/formatting.py`
- Test: `tests/test_formatting.py`

**Interfaces:**
- Consumes: nothing.
- Produces (used by every client/tool task in later plans):
  - `def format_timestamp(dt: datetime) -> str` — renders `"2026-08-27 13:45 +03"` in `Europe/Istanbul`. Accepts naive datetimes as UTC.
  - `def format_user(name: str, user_id: str) -> str` — renders `"Mustafa Şahin (U0AK8UHKV4L)"`.
  - `def truncate(text: str, limit: int = 1500) -> str` — returns `text` unchanged if `len(text) <= limit`, else `text[:limit] + f"…[truncated, {len(text)} chars total]"`.
  - `def render(data: dict | list, response_format: Literal["markdown", "json"]) -> str` — `json.dumps(data, indent=2, ensure_ascii=False)` for `"json"`; for `"markdown"` calls `render_markdown(data)`.
  - `def render_markdown(data: dict | list) -> str` — generic fallback renderer (bullet list of `key: value` for a dict, numbered list of `render_markdown(item)` for a list of dicts). Tool-specific renderers in later plans may bypass this and build their own markdown string; `render()` is the default path used when a tool doesn't need bespoke formatting.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_formatting.py
from datetime import datetime, timezone

from execution_hub.formatting import format_timestamp, format_user, render, truncate


def test_format_timestamp_naive_is_treated_as_utc():
    dt = datetime(2026, 8, 27, 10, 45)  # 10:45 UTC -> 13:45 +03
    assert format_timestamp(dt) == "2026-08-27 13:45 +03"


def test_format_timestamp_aware():
    dt = datetime(2026, 8, 27, 10, 45, tzinfo=timezone.utc)
    assert format_timestamp(dt) == "2026-08-27 13:45 +03"


def test_format_user():
    assert format_user("Mustafa Şahin", "U0AK8UHKV4L") == "Mustafa Şahin (U0AK8UHKV4L)"


def test_truncate_short_text_unchanged():
    assert truncate("short", limit=1500) == "short"


def test_truncate_long_text():
    text = "x" * 2000
    result = truncate(text, limit=1500)
    assert result.startswith("x" * 1500)
    assert result.endswith("…[truncated, 2000 chars total]")
    assert len(result) < len(text)


def test_render_json():
    out = render({"a": 1}, "json")
    assert out == '{\n  "a": 1\n}'


def test_render_markdown_dict():
    out = render({"channel": "#dev-team", "count": 3}, "markdown")
    assert "channel: #dev-team" in out
    assert "count: 3" in out


def test_render_markdown_list():
    out = render([{"a": 1}, {"a": 2}], "markdown")
    assert "1." in out
    assert "2." in out
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_formatting.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'execution_hub.formatting'`.

- [ ] **Step 3: Write `formatting.py`**

```python
import json
from datetime import datetime, timezone
from typing import Literal
from zoneinfo import ZoneInfo

ISTANBUL = ZoneInfo("Europe/Istanbul")


def format_timestamp(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    local = dt.astimezone(ISTANBUL)
    return local.strftime("%Y-%m-%d %H:%M %z")[:-2].rstrip() + local.strftime("%z")[:3]


def format_user(name: str, user_id: str) -> str:
    return f"{name} ({user_id})"


def truncate(text: str, limit: int = 1500) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"…[truncated, {len(text)} chars total]"


def render(data, response_format: Literal["markdown", "json"] = "markdown") -> str:
    if response_format == "json":
        return json.dumps(data, indent=2, ensure_ascii=False)
    return render_markdown(data)


def render_markdown(data) -> str:
    if isinstance(data, list):
        lines = []
        for i, item in enumerate(data, start=1):
            lines.append(f"{i}. " + render_markdown(item).replace("\n", "\n   "))
        return "\n".join(lines) if lines else "(no results)"
    if isinstance(data, dict):
        return "\n".join(f"- {key}: {value}" for key, value in data.items())
    return str(data)
```

`format_timestamp`'s `%z` slicing is fiddly to get exactly `+03` (not `+0300` or `+03:00`) — implement it directly with `strftime("%Y-%m-%d %H:%M")` plus a manual offset instead:

```python
def format_timestamp(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    local = dt.astimezone(ISTANBUL)
    offset = local.utcoffset()
    total_minutes = int(offset.total_seconds() // 60)
    sign = "+" if total_minutes >= 0 else "-"
    hours = abs(total_minutes) // 60
    return local.strftime("%Y-%m-%d %H:%M") + f" {sign}{hours:02d}"
```

Use this second version of `format_timestamp` in the file (it replaces the first draft above — the first was scratch work showing why the naive `%z` approach is wrong).

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_formatting.py -v`
Expected: PASS (8 tests).

- [ ] **Step 5: Commit**

```bash
git add src/execution_hub/formatting.py tests/test_formatting.py
git commit -m "feat: add timestamp/user/truncation formatting helpers"
```

---

### Task 5: TTL disk-backed cache (`cache.py`)

**Files:**
- Create: `src/execution_hub/cache.py`
- Test: `tests/test_cache.py`

**Interfaces:**
- Consumes: nothing.
- Produces (used by all client tasks in later plans, and by `server.py` in Task 7):
  - `class TTLCache`: `__init__(self, directory: str, ttl_seconds: int = 300)`
  - `async def get_or_set(self, tool: str, params: dict, fetch: Callable[[], Awaitable[Any]]) -> Any` — key is a stable hash of `(tool, sorted params)`; on hit within `ttl_seconds`, returns the cached JSON-decoded value without calling `fetch`; on miss, calls `fetch()`, stores the JSON-encoded result, returns it.
  - `def stats(self) -> dict` — `{"hits": int, "misses": int, "entries": int}`, used by `hub_health` (spec §6.4 "cache stats").

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_cache.py
import asyncio

import pytest

from execution_hub.cache import TTLCache


@pytest.mark.asyncio
async def test_miss_then_hit(tmp_path):
    cache = TTLCache(directory=str(tmp_path), ttl_seconds=300)
    calls = []

    async def fetch():
        calls.append(1)
        return {"value": 42}

    first = await cache.get_or_set("tool_a", {"x": 1}, fetch)
    second = await cache.get_or_set("tool_a", {"x": 1}, fetch)

    assert first == {"value": 42}
    assert second == {"value": 42}
    assert len(calls) == 1  # fetch only called once


@pytest.mark.asyncio
async def test_different_params_different_key(tmp_path):
    cache = TTLCache(directory=str(tmp_path), ttl_seconds=300)
    calls = []

    async def fetch():
        calls.append(1)
        return {"n": len(calls)}

    await cache.get_or_set("tool_a", {"x": 1}, fetch)
    await cache.get_or_set("tool_a", {"x": 2}, fetch)

    assert len(calls) == 2


@pytest.mark.asyncio
async def test_expired_entry_refetches(tmp_path):
    cache = TTLCache(directory=str(tmp_path), ttl_seconds=0)
    calls = []

    async def fetch():
        calls.append(1)
        return {"n": len(calls)}

    await cache.get_or_set("tool_a", {"x": 1}, fetch)
    await asyncio.sleep(0.01)
    await cache.get_or_set("tool_a", {"x": 1}, fetch)

    assert len(calls) == 2


@pytest.mark.asyncio
async def test_stats_track_hits_and_misses(tmp_path):
    cache = TTLCache(directory=str(tmp_path), ttl_seconds=300)

    async def fetch():
        return {"n": 1}

    await cache.get_or_set("tool_a", {}, fetch)  # miss
    await cache.get_or_set("tool_a", {}, fetch)  # hit

    stats = cache.stats()
    assert stats["hits"] == 1
    assert stats["misses"] == 1
    assert stats["entries"] == 1
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_cache.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'execution_hub.cache'`.

- [ ] **Step 3: Write `cache.py`**

```python
import hashlib
import json
import time
from pathlib import Path
from typing import Any, Awaitable, Callable


class TTLCache:
    def __init__(self, directory: str, ttl_seconds: int = 300):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.ttl_seconds = ttl_seconds
        self._hits = 0
        self._misses = 0

    def _key(self, tool: str, params: dict) -> str:
        payload = json.dumps({"tool": tool, "params": params}, sort_keys=True, default=str)
        return hashlib.sha256(payload.encode()).hexdigest()

    def _path(self, key: str) -> Path:
        return self.directory / f"{key}.json"

    async def get_or_set(self, tool: str, params: dict, fetch: Callable[[], Awaitable[Any]]) -> Any:
        key = self._key(tool, params)
        path = self._path(key)

        if path.exists():
            entry = json.loads(path.read_text())
            if time.time() - entry["stored_at"] <= self.ttl_seconds:
                self._hits += 1
                return entry["value"]

        self._misses += 1
        value = await fetch()
        path.write_text(json.dumps({"stored_at": time.time(), "value": value}, default=str))
        return value

    def stats(self) -> dict:
        entries = len(list(self.directory.glob("*.json")))
        return {"hits": self._hits, "misses": self._misses, "entries": entries}
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_cache.py -v`
Expected: PASS (4 tests).

- [ ] **Step 5: Commit**

```bash
git add src/execution_hub/cache.py tests/test_cache.py
git commit -m "feat: add disk-backed TTL cache"
```

---

### Task 6: Fan-out helper and client health tracking (`fanout.py`, `health.py`)

**Files:**
- Create: `src/execution_hub/fanout.py`
- Create: `src/execution_hub/health.py`
- Test: `tests/test_fanout.py`
- Test: `tests/test_health.py`

**Interfaces:**
- Consumes: nothing.
- Produces (used by every workflow/`"all"`-fan-out tool in the Slack/Gmail/GitHub plans, and by `hub_tools.py` in Task 7):
  - `async def fan_out(targets: list[str], call: Callable[[str], Awaitable[Any]], concurrency: int = 4) -> list[dict]` — runs `call(target)` for every `target` concurrently (bounded by `concurrency` via `asyncio.Semaphore`), and returns one dict per target: `{"source": target, "ok": True, "result": <value>}` on success or `{"source": target, "ok": False, "error": "<message>"}` on any exception (the exception's `str()`, or `.message` if it's a `ToolError`). One target's failure never prevents the others from returning.
  - `class ClientHealth`: mutable per-client health record with fields `configured: bool = True`, `authenticated: bool = False`, `last_success: datetime | None = None`, `last_error: str | None = None`. Methods: `record_success(self) -> None` (sets `authenticated=True`, `last_success=now`, clears `last_error`), `record_error(self, message: str) -> None` (sets `last_error=message`; does not touch `authenticated`), `to_dict(self) -> dict` (renders `last_success` through `format_timestamp`, or `None`).

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_fanout.py
import pytest

from execution_hub.errors import ToolError
from execution_hub.fanout import fan_out


@pytest.mark.asyncio
async def test_fan_out_all_succeed():
    async def call(target):
        return f"result-{target}"

    results = await fan_out(["a", "b"], call)

    assert {r["source"]: r["result"] for r in results if r["ok"]} == {
        "a": "result-a",
        "b": "result-b",
    }


@pytest.mark.asyncio
async def test_fan_out_one_failure_does_not_block_others():
    async def call(target):
        if target == "b":
            raise ToolError("Error: b token is invalid")
        return f"result-{target}"

    results = await fan_out(["a", "b", "c"], call)
    by_source = {r["source"]: r for r in results}

    assert by_source["a"]["ok"] is True
    assert by_source["c"]["ok"] is True
    assert by_source["b"]["ok"] is False
    assert by_source["b"]["error"] == "Error: b token is invalid"


@pytest.mark.asyncio
async def test_fan_out_respects_concurrency_cap():
    in_flight = 0
    max_in_flight = 0

    async def call(target):
        nonlocal in_flight, max_in_flight
        in_flight += 1
        max_in_flight = max(max_in_flight, in_flight)
        import asyncio

        await asyncio.sleep(0.01)
        in_flight -= 1
        return target

    await fan_out(["a", "b", "c", "d", "e", "f"], call, concurrency=2)

    assert max_in_flight <= 2
```

```python
# tests/test_health.py
from execution_hub.health import ClientHealth


def test_initial_state():
    health = ClientHealth()
    assert health.configured is True
    assert health.authenticated is False
    assert health.last_success is None
    assert health.last_error is None


def test_record_success_clears_error():
    health = ClientHealth()
    health.record_error("boom")
    health.record_success()

    assert health.authenticated is True
    assert health.last_error is None
    assert health.last_success is not None


def test_record_error_does_not_clear_authenticated():
    health = ClientHealth()
    health.record_success()
    health.record_error("boom again")

    assert health.authenticated is True
    assert health.last_error == "boom again"


def test_to_dict_formats_timestamp():
    health = ClientHealth()
    health.record_success()

    data = health.to_dict()
    assert data["last_success"] is not None
    assert " " in data["last_success"]  # formatted, not epoch float
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_fanout.py tests/test_health.py -v`
Expected: FAIL — `ModuleNotFoundError` for both `execution_hub.fanout` and `execution_hub.health`.

- [ ] **Step 3: Write `fanout.py`**

```python
import asyncio
from typing import Any, Awaitable, Callable

from execution_hub.errors import ToolError


async def fan_out(
    targets: list[str],
    call: Callable[[str], Awaitable[Any]],
    concurrency: int = 4,
) -> list[dict]:
    semaphore = asyncio.Semaphore(concurrency)

    async def _run(target: str) -> dict:
        async with semaphore:
            try:
                result = await call(target)
                return {"source": target, "ok": True, "result": result}
            except ToolError as exc:
                return {"source": target, "ok": False, "error": exc.message}
            except Exception as exc:  # noqa: BLE001 - fan-out must never propagate
                return {"source": target, "ok": False, "error": str(exc)}

    return await asyncio.gather(*(_run(t) for t in targets))
```

- [ ] **Step 4: Write `health.py`**

```python
from dataclasses import dataclass
from datetime import datetime, timezone

from execution_hub.formatting import format_timestamp


@dataclass
class ClientHealth:
    configured: bool = True
    authenticated: bool = False
    last_success: datetime | None = None
    last_error: str | None = None

    def record_success(self) -> None:
        self.authenticated = True
        self.last_success = datetime.now(timezone.utc)
        self.last_error = None

    def record_error(self, message: str) -> None:
        self.last_error = message

    def to_dict(self) -> dict:
        return {
            "configured": self.configured,
            "authenticated": self.authenticated,
            "last_success": format_timestamp(self.last_success) if self.last_success else None,
            "last_error": self.last_error,
        }
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `pytest tests/test_fanout.py tests/test_health.py -v`
Expected: PASS (7 tests).

- [ ] **Step 6: Commit**

```bash
git add src/execution_hub/fanout.py src/execution_hub/health.py tests/test_fanout.py tests/test_health.py
git commit -m "feat: add concurrent fan-out helper and client health tracking"
```

---

### Task 7: FastMCP server shell + `hub_health` (`server.py`, `tools/hub_tools.py`)

**Files:**
- Create: `src/execution_hub/server.py`
- Create: `src/execution_hub/tools/hub_tools.py`
- Test: `tests/test_hub_tools.py`

**Interfaces:**
- Consumes: `AppConfig`/`load_config` from `config.py` (Task 2), `TTLCache` from `cache.py` (Task 5), `ClientHealth` from `health.py` (Task 6), `render`/`format_timestamp` from `formatting.py` (Task 4).
- Produces (relied on by every later plan — this is the most important interface in the whole project):
  - `src/execution_hub/server.py` module-level `CONFIG: AppConfig` — loaded once at import time; import failure is the "fail at startup" behaviour from spec §4/§8.
  - `@dataclass class AppContext`: `config: AppConfig`, `cache: TTLCache`, `slack_clients: dict[str, Any] = field(default_factory=dict)`, `gmail_clients: dict[str, Any] = field(default_factory=dict)`, `github_clients: dict[str, Any] = field(default_factory=dict)`. Later plans add a `build_slack_clients(config, cache) -> dict[str, SlackClient]`-style function in their own client module, import it into `server.py`, and call it inside `app_lifespan` to populate the corresponding field — **this task leaves all three dicts empty**.
  - `mcp = FastMCP("execution-hub", lifespan=app_lifespan)` — the shared server instance every later plan imports and calls `mcp.tool()` on (directly, or via a `register_*_tools(mcp)` function it defines).
  - `def main() -> None` — reads `CONFIG.server.transport` and calls `mcp.run(transport="stdio")` or `mcp.run(transport="streamable-http", host=..., port=...)`. This is the one line that changes for the Phase 2 EC2 switch (spec §2).
  - `src/execution_hub/tools/hub_tools.py`: `def register_hub_tools(mcp: FastMCP) -> None` — registers `hub_health`, which reads `ctx.request_context.lifespan_context` (an `AppContext`), builds one health entry per configured Slack workspace / Gmail account / GitHub org from each client's `.health: ClientHealth` attribute (if the client exists in the registry) or a default "not yet connected" `ClientHealth(configured=True, authenticated=False)` (if the registry is empty, as it will be until later plans populate it), plus `cache.stats()`, and renders with `formatting.render()`. **Never raises** — wraps its body in `try/except Exception` and falls back to a plain error string, per spec §6.4 ("Must never raise — this is the tool used to diagnose the others").

- [ ] **Step 1: Write the failing test**

```python
# tests/test_hub_tools.py
import pytest
from mcp.server.fastmcp import Context

from execution_hub.cache import TTLCache
from execution_hub.server import AppContext
from execution_hub.tools.hub_tools import hub_health_impl


class FakeSlackClient:
    def __init__(self):
        from execution_hub.health import ClientHealth

        self.health = ClientHealth()
        self.health.record_success()


@pytest.mark.asyncio
async def test_hub_health_reports_empty_registries(tmp_path):
    from execution_hub.config import (
        AppConfig,
        CacheConfig,
        GithubConfig,
        GmailConfig,
        IdentityConfig,
        ServerConfig,
        SlackConfig,
    )

    config = AppConfig(
        slack=SlackConfig(workspaces=[]),
        gmail=GmailConfig(accounts=[]),
        github=GithubConfig(orgs=[]),
        identity=IdentityConfig(),
        cache=CacheConfig(directory=str(tmp_path)),
        server=ServerConfig(),
    )
    cache = TTLCache(directory=str(tmp_path))
    ctx = AppContext(config=config, cache=cache)

    result = await hub_health_impl(ctx, response_format="json")

    assert '"cache"' in result
    assert '"slack": []' in result or '"slack":[]' in result


@pytest.mark.asyncio
async def test_hub_health_reports_configured_client(tmp_path):
    from execution_hub.config import (
        AppConfig,
        CacheConfig,
        GithubConfig,
        GmailConfig,
        IdentityConfig,
        ServerConfig,
        SlackConfig,
        SlackWorkspaceConfig,
    )

    config = AppConfig(
        slack=SlackConfig(
            workspaces=[
                SlackWorkspaceConfig(
                    id="execution_ai",
                    label="Execution AI",
                    domain="x.slack.com",
                    token_env="SLACK_TOKEN_EXECUTION_AI",
                    default=True,
                )
            ]
        ),
        gmail=GmailConfig(accounts=[]),
        github=GithubConfig(orgs=[]),
        identity=IdentityConfig(),
        cache=CacheConfig(directory=str(tmp_path)),
        server=ServerConfig(),
    )
    cache = TTLCache(directory=str(tmp_path))
    ctx = AppContext(
        config=config,
        cache=cache,
        slack_clients={"execution_ai": FakeSlackClient()},
    )

    result = await hub_health_impl(ctx, response_format="json")

    assert '"execution_ai"' in result
    assert '"authenticated": true' in result


@pytest.mark.asyncio
async def test_hub_health_never_raises(tmp_path):
    class ExplodingContext:
        config = None  # accessing .slack on None will raise AttributeError

    result = await hub_health_impl(ExplodingContext(), response_format="json")

    assert result.startswith("Error:")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_hub_tools.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'execution_hub.server'`.

- [ ] **Step 3: Write `server.py`**

```python
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

from mcp.server.fastmcp import FastMCP

from execution_hub.cache import TTLCache
from execution_hub.config import AppConfig, load_config
from execution_hub.tools.hub_tools import register_hub_tools

CONFIG: AppConfig = load_config()


@dataclass
class AppContext:
    config: AppConfig
    cache: TTLCache
    slack_clients: dict[str, Any] = field(default_factory=dict)
    gmail_clients: dict[str, Any] = field(default_factory=dict)
    github_clients: dict[str, Any] = field(default_factory=dict)


@asynccontextmanager
async def app_lifespan(server: FastMCP) -> AsyncIterator[AppContext]:
    cache = TTLCache(directory=CONFIG.cache.directory, ttl_seconds=CONFIG.cache.ttl_seconds)
    ctx = AppContext(config=CONFIG, cache=cache)
    # Later plans (Slack/Gmail/GitHub) each add one line here, e.g.:
    #   ctx.slack_clients = build_slack_clients(CONFIG, cache)
    try:
        yield ctx
    finally:
        pass


mcp = FastMCP("execution-hub", lifespan=app_lifespan)
register_hub_tools(mcp)


def main() -> None:
    if CONFIG.server.transport == "stdio":
        mcp.run(transport="stdio")
    else:
        mcp.run(transport="streamable-http", host=CONFIG.server.host, port=CONFIG.server.port)


if __name__ == "__main__":
    main()
```

- [ ] **Step 4: Write `tools/hub_tools.py`**

```python
from typing import Literal

from mcp.server.fastmcp import Context, FastMCP

from execution_hub.formatting import render
from execution_hub.health import ClientHealth


async def hub_health_impl(ctx, response_format: Literal["markdown", "json"] = "markdown") -> str:
    try:
        app_ctx = ctx if hasattr(ctx, "config") else ctx.request_context.lifespan_context
        config = app_ctx.config

        slack_entries = [
            {"id": ws.id, **_health_for(app_ctx.slack_clients, ws.id)}
            for ws in config.slack.workspaces
        ]
        gmail_entries = [
            {"id": acc.id, **_health_for(app_ctx.gmail_clients, acc.id)}
            for acc in config.gmail.accounts
        ]
        github_entries = [
            {"id": org.id, **_health_for(app_ctx.github_clients, org.id)}
            for org in config.github.orgs
        ]

        data = {
            "slack": slack_entries,
            "gmail": gmail_entries,
            "github": github_entries,
            "cache": app_ctx.cache.stats(),
        }
        return render(data, response_format)
    except Exception as exc:  # noqa: BLE001 - hub_health must never raise
        return f"Error: hub_health could not assemble a status report — {exc}"


def _health_for(registry: dict, target_id: str) -> dict:
    client = registry.get(target_id)
    if client is None:
        return ClientHealth(configured=True, authenticated=False).to_dict()
    return client.health.to_dict()


def register_hub_tools(mcp: FastMCP) -> None:
    @mcp.tool()
    async def hub_health(
        ctx: Context, response_format: Literal["markdown", "json"] = "markdown"
    ) -> str:
        """Per-integration status: configured, authenticated, last successful
        call, last error, cache stats. Never raises — use this tool first when
        any other tool looks broken."""
        return await hub_health_impl(ctx.request_context.lifespan_context, response_format)
```

- [ ] **Step 5: Run test to verify it passes**

Run: `pytest tests/test_hub_tools.py -v`
Expected: PASS (3 tests).

- [ ] **Step 6: Verify the server boots end-to-end**

Create a throwaway local config to smoke-test startup (do **not** commit this — it's local verification only):

```bash
cp config.example.yaml config.yaml
cat >> .env <<'EOF'
SLACK_TOKEN_EXECUTION_AI=xoxp-smoketest
SLACK_TOKEN_VIVIBOOK=xoxp-smoketest
SLACK_TOKEN_SVOLGO=xoxp-smoketest
SLACK_TOKEN_DREEMLI=xoxp-smoketest
GOOGLE_OAUTH_EXECUTION={"client_id":"x","client_secret":"y","refresh_token":"z"}
GOOGLE_OAUTH_TMU={"client_id":"x","client_secret":"y","refresh_token":"z"}
GITHUB_APP_ID_EXECUTIONAI=1
GITHUB_APP_KEY_EXECUTIONAI=fake
GITHUB_INSTALL_ID_EXECUTIONAI=1
GITHUB_APP_ID_SECOND=1
GITHUB_APP_KEY_SECOND=fake
GITHUB_INSTALL_ID_SECOND=1
EOF
python -c "from execution_hub.server import mcp; print(sorted(t.name for t in mcp._tool_manager.list_tools()))"
```

Expected: prints `['hub_health']` with no exceptions. Then delete the throwaway `config.yaml`/`.env` entries if this machine isn't meant to hold real secrets yet (`config.yaml` and `.env` are already gitignored per Task 1, so this is a local-safety step, not a git-safety one).

- [ ] **Step 7: Commit**

```bash
git add src/execution_hub/server.py src/execution_hub/tools/hub_tools.py tests/test_hub_tools.py
git commit -m "feat: add FastMCP server shell with lifespan AppContext and hub_health"
```

---

## Self-Review Notes

- **Spec coverage:** §3 repo layout → Task 1 (plus `health.py`/`fanout.py` as documented additions to the layout, needed for the shared fan-out/health infra §7 calls for but doesn't name a file for). §4 config → Task 2. §7 shared infra (clients get their own plans; cache/fan-out/formatting here) → Tasks 4–6. §8 error contract strings → Task 3 (the *catching* of real HTTP errors happens in the Slack/Gmail/GitHub plans, which consume these formatters). §6.4 `hub_health` → Task 7. §2 transport switch → Task 7's `main()`.
- **Deferred to later plans (by design, not a gap):** `clients/slack.py`, `clients/gmail.py`, `clients/github.py`, `tools/slack_tools.py`, `tools/mail_tools.py`, `tools/github_tools.py`, `scripts/google_auth.py`, the full README credential runbook (§5), and the acceptance-criteria test pass (§12).
- **Type consistency check:** `AppContext.slack_clients`/`gmail_clients`/`github_clients` are typed `dict[str, Any]` here because their concrete client classes don't exist yet; the Slack/Gmail/GitHub plans should treat `dict[str, Any]` as the contract and are free to narrow it locally (e.g. `dict[str, SlackClient]`) without needing to modify this file's type hints.
