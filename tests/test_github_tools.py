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


from execution_hub.tools.github_tools import build_activity_summary


def test_build_activity_summary():
    summary = build_activity_summary(
        "repo1",
        commits=[{"sha": "a"}, {"sha": "b"}],
        merged_prs=[{"number": 1}],
        opened_issues=[{"number": 5}, {"number": 6}],
        failed_runs=[{"workflow_name": "CI"}],
    )
    assert summary == {"repo": "repo1", "commit_count": 2, "merged_pr_count": 1, "opened_issue_count": 2, "failed_ci_count": 1}


def test_build_activity_summary_all_zero():
    summary = build_activity_summary("quiet-repo", [], [], [], [])
    assert summary == {"repo": "quiet-repo", "commit_count": 0, "merged_pr_count": 0, "opened_issue_count": 0, "failed_ci_count": 0}


@pytest.mark.asyncio
async def test_github_activity_impl_groups_by_repo():
    from execution_hub.tools.github_tools import github_activity_impl

    class FakeActivityClient(FakeGithubClient):
        async def list_pulls(self, full_name, state="open"):
            if state == "closed":
                return [{"number": 1, "title": "t", "author": "a", "created_at": "2026-08-01T00:00:00Z", "merged_at": "2026-08-02T00:00:00Z", "draft": False, "requested_reviewers_count": 0, "html_url": "https://x"}]
            return []

        async def list_issues(self, full_name, since):
            return [{"number": 5, "title": "bug", "created_at": "2026-08-01T00:00:00Z"}]

        async def list_workflow_runs(self, full_name, since):
            return [{"workflow_name": "CI", "branch": "main", "conclusion": "failure", "ts": "2026-08-27T00:00:00Z", "html_url": "https://x"}]

    client = FakeActivityClient(
        "executionai",
        "ExecutionAI-net",
        repos=[{"name": "repo1", "full_name": "ExecutionAI-net/repo1", "default_branch": "main", "private": True}],
        commits=[{"sha": "a", "author_login": "htimur", "author_name": "Hakan Timur", "ts": "2026-08-27T10:00:00Z"}],
    )
    ctx = make_ctx({"executionai": client})

    result = await github_activity_impl(ctx, org="executionai", since="7d", response_format="json")

    assert '"repo": "repo1"' in result
    assert '"commit_count": 1' in result
    assert '"merged_pr_count": 1' in result
    assert '"opened_issue_count": 1' in result
    assert '"failed_ci_count": 1' in result
