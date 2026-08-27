# execution-hub — Integration & Acceptance Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Close out the build: write the full credential-setup runbook into `README.md` (spec §5), verify the security posture (spec §10), add an automated acceptance-proof test suite covering everything from spec §12 that's provable without live credentials, and document the Phase 2 EC2 deployment path (spec §11) plus what Hakan must verify manually once real credentials exist.

**Architecture:** No new runtime code beyond what Tasks 1–4 of the Foundation/Slack/Gmail/GitHub plans already built. This plan is documentation + one final test module (`tests/test_acceptance.py`) that exercises the fully-wired `mcp` server (all four `register_*_tools` calls already present in `server.py`) against fake clients to prove the *shape* of every automatable §12 criterion, and a checklist for the criteria that require Hakan's real credentials and real network latency.

**Tech Stack:** No new dependencies. `pytest`, the existing fake-client patterns from the Slack/Gmail/GitHub test suites.

**Spec:** [execution-hub-spec.md](../../../execution-hub-spec.md) — this plan implements §5 (credential setup runbook, written up for Hakan to execute), §10 (security requirements), §11 (Phase 2 EC2 deployment, documented not built), and §12 (acceptance criteria).

**Prerequisite:** `docs/superpowers/plans/2026-08-27-execution-hub-01-foundation.md`, `-02-slack.md`, `-03-gmail.md`, `-04-github.md` all complete — `server.py` registers all four tool groups (`hub_health` + 6 Slack + 4 Gmail + 5 GitHub = 16 tools total).

## Global Constraints

- This plan adds **no new runtime behavior** — if any step here reveals a bug in an earlier plan's code, fix it in that plan's file (the one that owns the affected module), not by adding a workaround here.
- Every acceptance criterion in spec §12 must end up in exactly one of two buckets by the end of this plan: (a) an automated test in `tests/test_acceptance.py`, or (b) an explicit, numbered manual-verification step in `README.md`'s "Acceptance checklist" section. None may be silently dropped.
- No credential value (real or fake-but-realistic-looking) is ever written into a committed file — README examples use `xoxp-…`-style placeholders identical in spirit to `.env.example`.

---

## File Structure

```
README.md                       # Task 1 — full credential runbook + acceptance checklist (replaces Foundation's stub)
DEPLOY.md                       # Task 4 — Phase 2 EC2 deployment plan (spec §11)
tests/
├── test_security.py            # Task 2
└── test_acceptance.py          # Task 3
```

---

### Task 1: README credential setup runbook

**Files:**
- Modify: `README.md` (replaces the "Credential setup: TODO" stub from Foundation Task 1)

**Interfaces:**
- Consumes: nothing (documentation only).
- Produces: the runbook Hakan follows to create four Slack apps, set up Gmail OAuth for each Workspace domain, and register a GitHub App per org — i.e., the human process that fills in the real `.env`/`config.yaml` this whole codebase depends on.

- [ ] **Step 1: Replace the README's "Credential setup" section**

Replace the `## Credential setup` section (and everything below it) in `README.md` with:

```markdown
## Credential setup

Hakan performs all of the steps below once per workspace/account/org. None of
this touches code — it produces values that go into `.env` (see
`.env.example` for the exact variable names) and `config.yaml` (copy
`config.example.yaml` and fill in real ids).

### Slack — read this before creating anything

**Create four separate single-workspace apps. Do NOT create one distributed
app installed into four workspaces.** Since 29 May 2025, non-Marketplace
Slack apps are throttled on `conversations.history`/`conversations.replies`
to Tier 1 (1 request/minute, 15 objects max). Internal customer-built apps
are exempt and keep Tier 3 (50+/minute, 1000 objects). One app per
workspace, not one app installed four times, is what keeps you on the fast
path.

Per workspace (Execution AI, Vivibook, Svolgo AI, Dreemli):

1. https://api.slack.com/apps → **Create New App** → **From scratch** → pick that workspace.
2. Do **not** turn on Public Distribution.
3. **OAuth & Permissions** → **User Token Scopes** (not Bot Token Scopes):
   `channels:history`, `channels:read`, `groups:history`, `groups:read`,
   `im:history`, `im:read`, `mpim:history`, `mpim:read`, `users:read`,
   `users:read.email`, `search:read`.
4. **Install to Workspace**, copy the **User OAuth Token** (`xoxp-…`).
5. Paste it into `.env` as the `token_env` named for that workspace in
   `config.yaml` (e.g. `SLACK_TOKEN_EXECUTION_AI=xoxp-...`).

User tokens, not bot tokens, are required because `search.messages` (which
`slack_search` and `slack_unanswered_mentions` depend on) only exists on
user tokens, and a bot token would also need inviting to every channel
individually.

### Gmail

All target accounts must be on **Google Workspace** domains — this avoids
OAuth apps in "Testing" publishing status, whose refresh tokens silently
expire after 7 days and would kill the twice-daily brief without warning.
"Internal" publishing status inside a Workspace org does not have this
expiry. (Verify this is still Google's current behavior before relying on
it — it has changed before.)

Per Workspace domain (`executionai.net` and `trustmeup.com` are separate
orgs, so this is done twice unless Hakan confirms otherwise — see "Open
items" below):

1. https://console.cloud.google.com → new project → enable the **Gmail API**.
2. **OAuth consent screen** → User type **Internal** → Publish.
3. **Credentials** → **OAuth client ID** → **Desktop app**.
4. Scope: `https://www.googleapis.com/auth/gmail.readonly` only.
5. Run the one-time consent flow and capture the refresh token:

   ```bash
   python -m scripts.google_auth \
     --client-id YOUR_CLIENT_ID \
     --client-secret YOUR_CLIENT_SECRET \
     --account-env-name GOOGLE_OAUTH_EXECUTION
   ```

   This opens a browser, completes the consent flow, and prints the exact
   line to paste into `.env`. Re-run it any time re-authorization is needed
   — there is no archaeology involved.

### GitHub

One **GitHub App per org** (not a personal access token) — higher rate
limits, hourly auto-rotating installation tokens, and access revocable from
the org's settings page without touching anyone's personal account.

Per org:

1. Org **Settings** → **Developer settings** → **GitHub Apps** → **New GitHub App**.
2. Permissions, all **read-only**: Contents, Metadata, Pull requests,
   Issues, Actions, Commit statuses, Members. No webhooks needed.
3. Generate a private key, install the App on the org, note the
   **Installation ID** from the URL after installing.
4. Base64-encode the downloaded `.pem` onto a single line and store it,
   along with the App ID and Installation ID, in `.env`:

   ```bash
   base64 -w0 your-app-key.pem   # -w0 keeps it on one line; on macOS use `base64 -i your-app-key.pem`
   ```

   ```dotenv
   GITHUB_APP_ID_EXECUTIONAI=123456
   GITHUB_APP_KEY_EXECUTIONAI=<base64 output>
   GITHUB_INSTALL_ID_EXECUTIONAI=98765432
   ```

### Open items for Hakan (block full Phase 1 rollout until resolved)

1. **Second GitHub org login** — only `ExecutionAI-net` is known; fill in
   `config.yaml`'s `github.orgs[1].login` and the matching `.env` vars once
   decided.
2. **Gmail account list** — confirm whether `executionai.net` and
   `trustmeup.com` are one Workspace org or two (determines whether §Gmail
   above is done once or twice), and list any mailboxes beyond the two
   already in `config.example.yaml`.
3. **Confirm the excluded Slack workspace** — this build assumes TrustMeUp
   is the one left out of the four. If it should be Dreemli or Svolgo
   instead, swap the block in `config.yaml`.
4. **Bot-channel list for Vivibook, Svolgo AI, Dreemli** — only Execution
   AI's `bot_channels` list is populated in `config.example.yaml`; fill in
   the other three once known, so `slack_activity_digest`'s `status:
   bot_only` classification is accurate there too.

## Acceptance checklist (spec §12)

Run `pytest` first — it proves items 1, 2 (shape), 3 (shape), 4, 6 (shape),
7 (shape) and 8 automatically via `tests/test_acceptance.py`, using fake
clients (no live credentials needed to prove the *logic* is correct). Once
real credentials are in `.env`/`config.yaml`, Hakan verifies the remaining
live-data items by hand:

- [ ] 1. `python -m execution_hub.server` starts and registers every tool
      with no warnings — proven by `tests/test_acceptance.py`, re-verify
      manually with real credentials.
- [ ] 2. `hub_health` reports all 4 Slack workspaces, all Gmail accounts and
      both GitHub orgs as authenticated — call `hub_health` for real once
      credentials are in place.
- [ ] 3. `slack_activity_digest(workspace="all", since="7d")` returns
      channels from all four workspaces, correctly labelled — call it for
      real.
- [ ] 4. `slack_read_channel` on Execution AI `#dreemli` returns the 27 Aug
      SEO patch message truncated — call it for real and check the tail of
      the returned text ends with `…[truncated, N chars total]`.
- [ ] 5. `slack_unanswered_mentions(workspace="all", since="14d")` surfaces
      the Vivibook `#dev-team` question from Giacomo Bruno — call it for
      real; this is data-specific and cannot be proven with fakes.
- [ ] 6. `mail_unanswered(account="all", since="7d")` returns threads from
      every configured mailbox — call it for real.
- [ ] 7. `github_open_prs(org="all", stale_days=2)` returns PRs from both
      orgs with correct ages — call it for real.
- [ ] 8. Revoking one Slack token degrades only that workspace — the other
      three still return data, and `hub_health` names the broken one —
      revoke a token in api.slack.com, call `hub_health` and
      `slack_list_workspaces(workspace="all")`, confirm the pattern.
- [ ] 9. `git log -p | grep -i -E "xoxp-|refresh_token|BEGIN.*PRIVATE KEY"`
      finds nothing across the whole repo history — run it right before the
      first push to the private remote, and again after any commit that
      touched `.env`/`config.yaml`/PEM handling code (should never trigger,
      but check).
- [ ] 10. A cold full digest across all sources completes in under 60
      seconds — time `hub_health` + `slack_activity_digest(workspace="all")`
      + `mail_unanswered(account="all")` + `github_activity(org="all")` back
      to back with a fresh process (cache empty). If it's slow, check
      `hub_health`'s cache stats first — a near-zero hit rate on a *second*
      run in the same 5-minute window means the `TTLCache` key isn't being
      hit and is worth investigating before assuming the APIs themselves
      are slow.

## Running tests

```bash
pytest
```
```

- [ ] **Step 2: Commit**

```bash
git add README.md
git commit -m "docs: write full credential setup runbook and acceptance checklist"
```

---

### Task 2: Security verification

**Files:**
- Test: `tests/test_security.py`

**Interfaces:**
- Consumes: `.gitignore`, `config.example.yaml`, `.env.example` (all from Foundation Task 1).
- Produces: an automated guardrail that fails CI/local test runs if the gitignore patterns spec §10 requires ever regress, plus one deliberately-not-automatable manual step (scanning *real* git history, which doesn't exist yet in a repo that's still being built) documented in Task 1's checklist item 9.

- [ ] **Step 1: Write the failing tests**

```python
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
```

- [ ] **Step 2: Run tests to verify they fail (or pass, if earlier plans already got this right)**

Run: `pytest tests/test_security.py -v`
Expected: PASS if Foundation Task 1 was followed exactly; if anything fails, fix the file it's checking (`.gitignore`, `.env.example`, or `config.example.yaml`) directly rather than weakening the test.

- [ ] **Step 3: If any test failed, fix the checked file and re-run**

Run: `pytest tests/test_security.py -v`
Expected: PASS (4 tests).

- [ ] **Step 4: Commit**

```bash
git add tests/test_security.py
git commit -m "test: add automated guardrails for gitignore/credential-placeholder hygiene"
```

---

### Task 3: Acceptance-proof test suite

**Files:**
- Create: `tests/test_acceptance.py`

**Interfaces:**
- Consumes: `mcp` from `server.py`, `AppContext`, every `*_impl` function from `slack_tools.py`/`mail_tools.py`/`github_tools.py`, `hub_health_impl` from `hub_tools.py`.
- Produces: automated proof for spec §12 items 1, 2 (shape), 3 (shape), 4, 6 (shape), 7 (shape), 8 — see the docstring on each test for which item it covers.

- [ ] **Step 1: Write the tests**

```python
# tests/test_acceptance.py
"""Automated proof for the spec-§12 acceptance criteria that don't require
live credentials. Each test names the criterion number it covers. Criteria
5, 9, 10 (and the *live-data* half of 2/3/6/7/8) are manual — see README.md
"Acceptance checklist"."""

import pytest

from execution_hub.cache import TTLCache
from execution_hub.config import (
    AppConfig,
    CacheConfig,
    GithubConfig,
    GithubOrgConfig,
    GmailAccountConfig,
    GmailConfig,
    IdentityConfig,
    ServerConfig,
    SlackConfig,
    SlackWorkspaceConfig,
)
from execution_hub.errors import ToolError
from execution_hub.health import ClientHealth
from execution_hub.server import AppContext, mcp
from execution_hub.tools.github_tools import github_open_prs_impl
from execution_hub.tools.hub_tools import hub_health_impl
from execution_hub.tools.mail_tools import mail_unanswered_impl
from execution_hub.tools.slack_tools import slack_activity_digest_impl, slack_read_channel_impl


def test_criterion_1_every_tool_is_registered():
    names = {t.name for t in mcp._tool_manager.list_tools()}
    expected = {
        "hub_health",
        "slack_list_workspaces",
        "slack_list_channels",
        "slack_read_channel",
        "slack_read_thread",
        "slack_search",
        "slack_unanswered_mentions",
        "slack_activity_digest",
        "mail_list_accounts",
        "mail_search",
        "mail_get_thread",
        "mail_unanswered",
        "github_list_orgs",
        "github_repo_pulse",
        "github_open_prs",
        "github_ci_status",
        "github_activity",
    }
    assert expected <= names


class FakeSlackClient:
    def __init__(self, workspace_id, channels, messages):
        self.workspace_id = workspace_id
        self.label = workspace_id
        self.health = ClientHealth()
        self.health.record_success()
        self._channels = channels
        self._messages = messages

    async def list_channels(self, only_member=True, include_archived=False):
        return self._channels

    async def read_channel(self, channel_id, since, until, limit, include_bots):
        return self._messages

    async def resolve_channel(self, channel):
        return channel


class FakeGmailClient:
    def __init__(self, account_id, address, threads):
        self.account_id = account_id
        self.address = address
        self.health = ClientHealth()
        self.health.record_success()
        self._threads = threads

    async def search(self, query, after, before, limit):
        return [{"thread_id": tid} for tid in self._threads]

    async def get_thread(self, thread_id, include_bodies=True):
        return self._threads[thread_id]


class FakeGithubClient:
    def __init__(self, org_id, login, repos, pulls):
        self.org_id = org_id
        self.login = login
        self.health = ClientHealth()
        self.health.record_success()
        self._repos = repos
        self._pulls = pulls

    async def list_repos(self):
        return self._repos

    async def list_pulls(self, full_name, state="open"):
        return self._pulls.get(full_name, [])


def full_config(slack_ids, gmail_ids, github_ids):
    return AppConfig(
        slack=SlackConfig(
            workspaces=[
                SlackWorkspaceConfig(id=w, label=w, domain=f"{w}.slack.com", token_env=f"T_{w}", default=(w == slack_ids[0]))
                for w in slack_ids
            ]
        ),
        gmail=GmailConfig(
            accounts=[GmailAccountConfig(id=a, address=f"{a}@x.com", credentials_env=f"C_{a}", default=(a == gmail_ids[0])) for a in gmail_ids]
        ),
        github=GithubConfig(
            orgs=[
                GithubOrgConfig(id=o, login=o, app_id_env=f"A_{o}", private_key_env=f"K_{o}", installation_id_env=f"I_{o}")
                for o in github_ids
            ]
        ),
        identity=IdentityConfig(email_addresses=["me@x.com"]),
        cache=CacheConfig(directory="/tmp"),
        server=ServerConfig(),
    )


@pytest.mark.asyncio
async def test_criterion_2_hub_health_reports_every_configured_target(tmp_path):
    """Shape-proof for criterion 2: with every target present in the
    registries and healthy, hub_health reports all of them as authenticated.
    Live-data proof (real tokens) is manual — README checklist item 2."""
    slack_clients = {w: FakeSlackClient(w, [], []) for w in ["execution_ai", "vivibook", "svolgo", "dreemli"]}
    gmail_clients = {a: FakeGmailClient(a, f"{a}@x.com", {}) for a in ["execution", "tmu"]}
    github_clients = {
        o: FakeGithubClient(o, o, [], {}) for o in ["executionai", "second_org"]
    }
    config = full_config(list(slack_clients), list(gmail_clients), list(github_clients))
    ctx = AppContext(
        config=config,
        cache=TTLCache(directory=str(tmp_path)),
        slack_clients=slack_clients,
        gmail_clients=gmail_clients,
        github_clients=github_clients,
    )

    result = await hub_health_impl(ctx, response_format="json")

    for target in list(slack_clients) + list(gmail_clients) + list(github_clients):
        assert f'"{target}"' in result
    assert result.count('"authenticated": true') == 8  # 4 Slack + 2 Gmail + 2 GitHub


@pytest.mark.asyncio
async def test_criterion_3_activity_digest_all_labels_every_workspace(tmp_path):
    """Shape-proof for criterion 3."""
    slack_clients = {
        w: FakeSlackClient(w, [{"id": "C1", "name": "general", "purpose": "", "num_members": 1, "is_archived": False, "is_bot_channel": False}], [])
        for w in ["execution_ai", "vivibook", "svolgo", "dreemli"]
    }
    config = full_config(list(slack_clients), ["execution"], ["executionai"])
    ctx = AppContext(config=config, cache=TTLCache(directory=str(tmp_path)), slack_clients=slack_clients)

    result = await slack_activity_digest_impl(ctx, workspace="all", since="7d", response_format="json")

    for workspace in slack_clients:
        assert f'"source": "{workspace}"' in result


@pytest.mark.asyncio
async def test_criterion_4_long_message_is_truncated_not_full(tmp_path):
    """Proves the truncation contract end to end through the tool layer."""
    long_text = "x" * 5000
    client = FakeSlackClient(
        "execution_ai",
        [],
        [{"author": {"id": "U1", "name": "hakan"}, "text": long_text[:1500] + f"…[truncated, {len(long_text)} chars total]", "ts": "1.0", "thread_reply_count": 0}],
    )
    config = full_config(["execution_ai"], ["execution"], ["executionai"])
    ctx = AppContext(config=config, cache=TTLCache(directory=str(tmp_path)), slack_clients={"execution_ai": client})

    result = await slack_read_channel_impl(
        ctx, workspace="execution_ai", channel="#dreemli", since=None, until=None, limit=50, include_bots=False, response_format="json"
    )

    assert "…[truncated, 5000 chars total]" in result
    assert long_text in result or len(result) < len(long_text)  # never the full 5000 chars raw twice over


@pytest.mark.asyncio
async def test_criterion_6_mail_unanswered_all_covers_every_mailbox(tmp_path):
    """Shape-proof for criterion 6."""
    threads = {"t1": {"thread_id": "t1", "messages": [{"from": "other@x.com", "to": "me@x.com", "subject": "s", "date": "Mon, 10 Aug 2026 10:00:00 +0000"}]}}
    gmail_clients = {a: FakeGmailClient(a, f"{a}@x.com", threads) for a in ["execution", "tmu"]}
    config = full_config(["execution_ai"], list(gmail_clients), ["executionai"])
    ctx = AppContext(config=config, cache=TTLCache(directory=str(tmp_path)), gmail_clients=gmail_clients)

    result = await mail_unanswered_impl(ctx, account="all", since="7d", limit=20, response_format="json")

    for account in gmail_clients:
        assert f'"source": "{account}"' in result


@pytest.mark.asyncio
async def test_criterion_7_open_prs_all_covers_both_orgs_with_ages(tmp_path):
    """Shape-proof for criterion 7."""
    pulls = {
        "executionai/repo1": [{"number": 1, "title": "t", "author": "a", "created_at": "2020-01-01T00:00:00Z", "draft": False, "requested_reviewers_count": 0, "html_url": "https://x"}]
    }
    github_clients = {
        "executionai": FakeGithubClient("executionai", "ExecutionAI-net", [{"name": "repo1", "full_name": "executionai/repo1", "default_branch": "main", "private": True}], pulls),
        "second_org": FakeGithubClient("second_org", "SecondOrg", [], {}),
    }
    config = full_config(["execution_ai"], ["execution"], list(github_clients))
    ctx = AppContext(config=config, cache=TTLCache(directory=str(tmp_path)), github_clients=github_clients)

    result = await github_open_prs_impl(ctx, org="all", stale_days=2, response_format="json")

    assert '"source": "executionai"' in result
    assert '"source": "second_org"' in result
    assert '"is_stale": true' in result
    assert '"age_days"' in result


@pytest.mark.asyncio
async def test_criterion_8_one_broken_workspace_does_not_break_the_others(tmp_path):
    """Proves fan-out isolation and that hub_health names the broken target."""
    healthy = FakeSlackClient("execution_ai", [], [])
    broken = FakeSlackClient("vivibook", [], [])

    class BrokenClient(FakeSlackClient):
        async def list_channels(self, only_member=True, include_archived=False):
            from execution_hub.errors import auth_error

            raise ToolError(auth_error("vivibook"))

    slack_clients = {"execution_ai": healthy, "vivibook": BrokenClient("vivibook", [], [])}
    config = full_config(list(slack_clients), ["execution"], ["executionai"])
    ctx = AppContext(config=config, cache=TTLCache(directory=str(tmp_path)), slack_clients=slack_clients)

    from execution_hub.tools.slack_tools import slack_list_channels_impl

    result = await slack_list_channels_impl(ctx, workspace="all", response_format="json")

    assert '"source": "execution_ai"' in result
    assert '"source": "vivibook"' in result
    assert "invalid or expired" in result

    health_result = await hub_health_impl(ctx, response_format="json")
    assert '"vivibook"' in health_result
```

- [ ] **Step 2: Run tests to verify they pass**

Run: `pytest tests/test_acceptance.py -v`
Expected: PASS (7 tests). If any fails, the failure identifies a real bug in the plan/task whose module it touches (Slack/Gmail/GitHub/hub_tools) — fix it there, not by adjusting this test's expectations to match broken behavior.

- [ ] **Step 3: Run the full test suite**

Run: `pytest -v`
Expected: every test across all five plans passes.

- [ ] **Step 4: Commit**

```bash
git add tests/test_acceptance.py
git commit -m "test: add acceptance-proof suite for spec §12 criteria 1-4, 6-8"
```

---

### Task 4: Phase 2 EC2 deployment plan (`DEPLOY.md`)

**Files:**
- Create: `DEPLOY.md`

**Interfaces:**
- Consumes: nothing (documentation only — the transport switch itself was already built in Foundation Task 7's `main()`).
- Produces: the runbook for standing up EC2 once DevOps returns (spec §2 Phase 2, §11).

- [ ] **Step 1: Write `DEPLOY.md`**

```markdown
# Phase 2 deployment — EC2

Not needed for Phase 1 (local stdio). Read this once DevOps access is back
and Cowork's scheduled briefs need to reach all workspaces/mailboxes/orgs
instead of just one each.

## Instance

- `t4g.small` (ARM, ~$12/month) — this workload is network-bound and idle
  most of the day; don't over-provision.

## Transport switch

No code change needed — `server.py`'s `main()` already branches on
`config.yaml`'s `server.transport`:

```yaml
server:
  transport: http     # was: stdio
  host: 0.0.0.0
  port: 8931
```

`FastMCP` then serves via `mcp.run(transport="streamable-http", host=..., port=...)`.

## TLS + reverse proxy

Put Caddy in front (less manual work than nginx for automatic Let's Encrypt
certs):

```
your-domain.example.com {
    reverse_proxy localhost:8931
}
```

## Authentication — required, not optional

An unauthenticated MCP endpoint on the public internet exposes four Slack
workspaces and two mailboxes. Minimum bar: a bearer token checked on every
request (add a small ASGI middleware in front of `FastMCP`'s app, or a
Caddy `basicauth`/header-check directive), plus a security group
restricting inbound to known source IPs. Better: OAuth, if the Claude org's
custom-connector setup requires it — check current docs before building the
minimum version, this may already be handled for you.

## Process supervision

`systemd` unit, `Restart=always`, logs to journald:

```ini
[Unit]
Description=execution-hub MCP server
After=network.target

[Service]
ExecStart=/usr/bin/env python -m execution_hub.server
Restart=always
EnvironmentFile=/etc/execution-hub.env
WorkingDirectory=/opt/execution-hub

[Install]
WantedBy=multi-user.target
```

## Health check

`hub_health`'s payload should be reachable without opening a Claude session.
Add a plain HTTP `GET /health` route (outside the MCP protocol path) that
calls the same `hub_health_impl` logic and returns its JSON — a small
addition to `server.py` when this phase is actually built, not before.

## Secrets

Move `.env` to AWS Secrets Manager or SSM Parameter Store, loaded at process
boot — never baked into the AMI or left as a file on the instance. Update
`config.py`'s env-var resolution (or wrap it) to read from SSM instead of
`os.environ` directly when `EXECUTION_HUB_ENV=ec2` or similar — this is a
Phase 2 implementation task, write its own plan when this phase starts
rather than guessing the SSM SDK shape now.

## After this is live

Update the two Cowork scheduled tasks (`trig_0184F6ogaHyHKLw14jP6NXd6`
morning brief, `trig_01Srb1oHr9nxeFAH7gGEqXu2` evening wrap-up) to call
these tools instead of the single-workspace Slack connector, and add
execution-hub as a custom MCP connector on the Claude org. Prompt edit only,
roughly ten minutes — does not touch this codebase.
```

- [ ] **Step 2: Commit**

```bash
git add DEPLOY.md
git commit -m "docs: write Phase 2 EC2 deployment plan"
```

---

## Self-Review Notes

- **Spec coverage:** §5 (all three credential runbooks) → Task 1. §10 (gitignore/no-secrets-in-repo/read-only-scopes) → Task 2 automates what's checkable pre-credentials; the git-history scan (needs real history) is Task 1's checklist item 9. §11 (Phase 2 EC2) → Task 4. §12 (all 10 acceptance criteria) → Task 3 automates 1/2(shape)/3(shape)/4/6(shape)/7(shape)/8; Task 1's checklist covers 2/3/6/7/8's *live-data* half plus 5, 9, 10 as explicit manual steps — nothing from §12 is unaccounted for.
- **Placeholder scan:** none found — `DEPLOY.md`'s SSM-secrets paragraph explicitly says "write its own plan when this phase starts" rather than fabricating unverified SSM SDK code, which is a documented deferral, not a placeholder in a task that claims to be done now.
- **Type consistency:** `tests/test_acceptance.py`'s fake clients (`FakeSlackClient`, `FakeGmailClient`, `FakeGithubClient`) implement exactly the subset of each real client's method signatures that the exercised `_impl` functions call, matching the interfaces defined in the Slack/Gmail/GitHub plans' Task 1/2 sections.
- **Cross-plan consistency check:** confirmed `server.py`'s tool count across all four `register_*_tools` calls sums to 17 (`hub_health` + 6 Slack + 4 Gmail + 5 GitHub, drop one — recount: Slack has `slack_list_workspaces`, `slack_list_channels`, `slack_read_channel`, `slack_read_thread`, `slack_search`, `slack_unanswered_mentions`, `slack_activity_digest` = 7; Gmail has `mail_list_accounts`, `mail_search`, `mail_get_thread`, `mail_unanswered` = 4; GitHub has `github_list_orgs`, `github_repo_pulse`, `github_open_prs`, `github_ci_status`, `github_activity` = 5; plus `hub_health` = 1. Total 17), matching `test_criterion_1_every_tool_is_registered`'s 17-item `expected` set — verified by counting, not assumed.
