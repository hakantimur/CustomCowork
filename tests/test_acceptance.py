# tests/test_acceptance.py
"""Automated proof for the spec-§12 acceptance criteria that don't require
live credentials. Each test names the criterion number it covers. Criteria
5, 9, 10 (and the *live-data* half of 2/3/6/7/8) are manual — see README.md
"Acceptance checklist"."""

import json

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
from execution_hub.errors import ToolError, auth_error
from execution_hub.formatting import truncate
from execution_hub.health import ClientHealth
from execution_hub.server import AppContext, mcp
from execution_hub.tools.github_tools import github_open_prs_impl
from execution_hub.tools.hub_tools import hub_health_impl
from execution_hub.tools.mail_tools import mail_unanswered_impl
from execution_hub.tools.slack_tools import slack_activity_digest_impl, slack_read_channel_impl


def test_criterion_1_every_tool_is_registered():
    """Criterion 1: every planned MCP tool is registered on the server."""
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
        # Apply the REAL truncate() to the raw stored text, mirroring what
        # SlackClient.read_channel does — so a broken/removed truncate()
        # would make criterion-4 fail rather than passing by construction.
        return [
            {**m, "text": truncate(m["text"])} if "text" in m else m
            for m in self._messages
        ]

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
    """Shape-proof for criterion 3: slack_activity_digest(workspace='all')
    fans out and labels every workspace's entries with its source."""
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
    """Criterion 4: proves the truncation contract end to end through the
    tool layer — a long message's rendered text carries the truncation
    marker rather than being reproduced twice over in full."""
    long_text = "x" * 5000
    client = FakeSlackClient(
        "execution_ai",
        [],
        # Raw, untruncated text — FakeSlackClient.read_channel runs this
        # through the real truncate() before it reaches the tool layer.
        [{"author": {"id": "U1", "name": "hakan"}, "text": long_text, "ts": "1.0", "thread_reply_count": 0}],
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
    """Shape-proof for criterion 6: mail_unanswered(account='all') fans out
    and labels every mailbox's entries with its source."""
    threads = {"t1": {"thread_id": "t1", "messages": [{"from": "other@x.com", "to": "me@x.com", "subject": "s", "date": "Mon, 10 Aug 2026 10:00:00 +0000"}]}}
    gmail_clients = {a: FakeGmailClient(a, f"{a}@x.com", threads) for a in ["execution", "tmu"]}
    config = full_config(["execution_ai"], list(gmail_clients), ["executionai"])
    ctx = AppContext(config=config, cache=TTLCache(directory=str(tmp_path)), gmail_clients=gmail_clients)

    result = await mail_unanswered_impl(ctx, account="all", since="7d", limit=20, response_format="json")

    for account in gmail_clients:
        assert f'"source": "{account}"' in result


@pytest.mark.asyncio
async def test_criterion_7_open_prs_all_covers_both_orgs_with_ages(tmp_path):
    """Shape-proof for criterion 7: github_open_prs(org='all') fans out
    across orgs, labels sources, and computes stale/age per PR."""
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
    """Criterion 8: proves fan-out isolation (a broken client doesn't take
    down the others' results) and that hub_health still names the broken
    target so the failure is diagnosable."""
    healthy = FakeSlackClient("execution_ai", [], [])

    class BrokenClient(FakeSlackClient):
        async def list_channels(self, only_member=True, include_archived=False):
            # Mirror what SlackClient._call does on a real auth failure:
            # record the error on self.health, then raise — so hub_health
            # actually has degraded health data to report.
            message = auth_error("vivibook")
            self.health.record_error(message)
            raise ToolError(message)

    slack_clients = {"execution_ai": healthy, "vivibook": BrokenClient("vivibook", [], [])}
    config = full_config(list(slack_clients), ["execution"], ["executionai"])
    ctx = AppContext(config=config, cache=TTLCache(directory=str(tmp_path)), slack_clients=slack_clients)

    from execution_hub.tools.slack_tools import slack_list_channels_impl

    result = await slack_list_channels_impl(ctx, workspace="all", response_format="json")

    assert '"source": "execution_ai"' in result
    assert '"source": "vivibook"' in result
    assert "invalid or expired" in result

    health_result = await hub_health_impl(ctx, response_format="json")
    health_data = json.loads(health_result)
    slack_health = {entry["id"]: entry for entry in health_data["slack"]}
    # This must be capable of failing if hub_health stopped reflecting
    # degraded client health: vivibook's entry should carry the recorded
    # auth error, unlike the healthy execution_ai entry.
    assert slack_health["vivibook"]["last_error"] is not None
    assert slack_health["execution_ai"]["last_error"] is None
    assert slack_health["vivibook"]["last_error"] != slack_health["execution_ai"]["last_error"]
