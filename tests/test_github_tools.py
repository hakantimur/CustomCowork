import pytest

from execution_hub.config import GithubOrgConfig
from execution_hub.errors import ToolError
from execution_hub.server import AppContext
from execution_hub.tools.github_tools import github_list_orgs_impl, github_open_prs_impl, github_repo_pulse_impl


class FakeGithubClient:
    def __init__(self, org_id, login, repos=None, commits=None, pulls=None, runs=None, fail=None):
        from execution_hub.health import ClientHealth

        self.org_id = org_id
        self.login = login
        self.health = ClientHealth()
        self._repos = repos or []
        self._commits = commits or []
        self._pulls = pulls or []
        self._runs = runs or []
        self._fail = fail

    async def list_repos(self):
        if self._fail:
            raise ToolError(self._fail)
        self.health.record_success()
        return self._repos

    async def list_commits(self, full_name, since):
        return self._commits

    async def list_pulls(self, full_name, state="open"):
        if self._fail:
            raise ToolError(self._fail)
        return self._pulls

    async def list_workflow_runs(self, full_name, since):
        return self._runs


def make_ctx(clients: dict):
    from execution_hub.cache import TTLCache
    from execution_hub.config import AppConfig, CacheConfig, GmailConfig, IdentityConfig, ServerConfig, SlackConfig, GithubConfig

    config = AppConfig(
        slack=SlackConfig(workspaces=[]),
        gmail=GmailConfig(accounts=[]),
        github=GithubConfig(
            orgs=[
                GithubOrgConfig(id=oid, login=c.login, app_id_env=f"A_{oid}", private_key_env=f"K_{oid}", installation_id_env=f"I_{oid}")
                for oid, c in clients.items()
            ]
        ),
        identity=IdentityConfig(),
        cache=CacheConfig(directory="/tmp"),
        server=ServerConfig(),
    )
    return AppContext(config=config, cache=TTLCache(directory="/tmp"), github_clients=clients)


@pytest.mark.asyncio
async def test_github_list_orgs_all():
    ctx = make_ctx(
        {
            "executionai": FakeGithubClient("executionai", "ExecutionAI-net", repos=[{"name": "r1"}]),
            "second_org": FakeGithubClient("second_org", "SecondOrg", repos=[{"name": "r2"}, {"name": "r3"}]),
        }
    )
    result = await github_list_orgs_impl(ctx, response_format="json")

    assert "ExecutionAI-net" in result
    assert "SecondOrg" in result


@pytest.mark.asyncio
async def test_github_list_orgs_one_failing_does_not_block_others():
    ctx = make_ctx(
        {
            "executionai": FakeGithubClient("executionai", "ExecutionAI-net", repos=[{"name": "r1"}]),
            "second_org": FakeGithubClient("second_org", "SecondOrg", fail="Error: SecondOrg token is invalid or expired."),
        }
    )
    result = await github_list_orgs_impl(ctx, response_format="json")

    assert "ExecutionAI-net" in result
    assert "invalid or expired" in result


@pytest.mark.asyncio
async def test_github_repo_pulse_reports_commit_counts():
    client = FakeGithubClient(
        "executionai",
        "ExecutionAI-net",
        repos=[{"name": "repo1", "full_name": "ExecutionAI-net/repo1", "default_branch": "main", "private": True}],
        commits=[{"sha": "a", "author_login": "htimur", "author_name": "Hakan Timur", "ts": "2026-08-27T10:00:00Z"}],
    )
    ctx = make_ctx({"executionai": client})

    result = await github_repo_pulse_impl(ctx, org="executionai", since="7d", limit=20, response_format="json")

    assert "repo1" in result
    assert '"commit_count": 1' in result


@pytest.mark.asyncio
async def test_github_open_prs_flags_stale():
    client = FakeGithubClient(
        "executionai",
        "ExecutionAI-net",
        repos=[{"name": "repo1", "full_name": "ExecutionAI-net/repo1", "default_branch": "main", "private": True}],
        pulls=[{"number": 1, "title": "Old PR", "author": "htimur", "created_at": "2020-01-01T00:00:00Z", "draft": False, "requested_reviewers_count": 0, "html_url": "https://x"}],
    )
    ctx = make_ctx({"executionai": client})

    result = await github_open_prs_impl(ctx, org="executionai", stale_days=2, response_format="json")

    assert '"is_stale": true' in result
