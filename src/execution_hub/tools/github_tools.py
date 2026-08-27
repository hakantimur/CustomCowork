import base64
import os
from datetime import datetime, timezone
from typing import Literal

import httpx
from mcp.server.fastmcp import Context, FastMCP

from execution_hub.clients.github import GithubClient
from execution_hub.config import AppConfig
from execution_hub.errors import ToolError, not_found_error
from execution_hub.fanout import fan_out
from execution_hub.formatting import render

ResponseFormat = Literal["markdown", "json"]


def build_github_clients(config: AppConfig, http: httpx.AsyncClient) -> dict[str, GithubClient]:
    clients = {}
    for org in config.github.orgs:
        private_key_pem = base64.b64decode(os.environ[org.private_key_env]).decode()
        clients[org.id] = GithubClient(
            org_id=org.id,
            login=org.login,
            app_id=os.environ[org.app_id_env],
            private_key_pem=private_key_pem,
            installation_id=os.environ[org.installation_id_env],
            http=http,
        )
    return clients


def _get_client(ctx, org_id: str) -> GithubClient:
    client = ctx.github_clients.get(org_id)
    if client is None:
        raise ToolError(not_found_error(f"org '{org_id}'", "GitHub config"))
    return client


async def _run_single_or_all(ctx, org: str | None, call):
    if org == "all" or org is None:
        results = await fan_out(list(ctx.github_clients.keys()), lambda oid: call(_get_client(ctx, oid)))
        return [r if r["ok"] else {"source": r["source"], "error": r["error"]} for r in results]
    client = _get_client(ctx, org)
    return await call(client)


async def github_list_orgs_impl(ctx, response_format: ResponseFormat = "markdown") -> str:
    async def call(client: GithubClient):
        repos = await client.list_repos()
        return {"org": client.org_id, "login": client.login, "installed": True, "repo_count": len(repos)}

    try:
        results = await fan_out(list(ctx.github_clients.keys()), lambda oid: call(_get_client(ctx, oid)))
        data = [r["result"] if r["ok"] else {"org": r["source"], "error": r["error"]} for r in results]
        return render(data, response_format)
    except Exception as exc:  # noqa: BLE001
        return f"Error: unexpected failure listing GitHub orgs — {exc}"


async def github_repo_pulse_impl(
    ctx, org: str | None, since: str | None, limit: int = 20, response_format: ResponseFormat = "markdown"
) -> str:
    async def call(client: GithubClient):
        repos = (await client.list_repos())[:limit]
        pulse = []
        for repo in repos:
            commits = await client.list_commits(repo["full_name"], since)
            authors = {c["author_login"] or c["author_name"] for c in commits}
            last_ts = max((c["ts"] for c in commits), default=None)
            pulse.append(
                {
                    "repo": repo["name"],
                    "commit_count": len(commits),
                    "distinct_authors": len(authors),
                    "last_commit_ts": last_ts,
                    "default_branch": repo["default_branch"],
                    "status": "active" if commits else "quiet",
                }
            )
        return pulse

    try:
        data = await _run_single_or_all(ctx, org, call)
        return render(data, response_format)
    except ToolError as exc:
        return exc.message
    except Exception as exc:  # noqa: BLE001
        return f"Error: unexpected failure building repo pulse — {exc}"


async def github_open_prs_impl(
    ctx, org: str | None, stale_days: int = 2, response_format: ResponseFormat = "markdown"
) -> str:
    async def call(client: GithubClient):
        repos = await client.list_repos()
        prs = []
        now = datetime.now(timezone.utc)
        for repo in repos:
            for pr in await client.list_pulls(repo["full_name"], state="open"):
                created = datetime.fromisoformat(pr["created_at"].replace("Z", "+00:00"))
                age_days = (now - created).total_seconds() / 86400
                prs.append(
                    {
                        "repo": repo["name"],
                        "number": pr["number"],
                        "title": pr["title"],
                        "author": pr["author"],
                        "age_days": round(age_days, 1),
                        "is_stale": age_days >= stale_days,
                        "is_draft": pr["draft"],
                        "review_state": "review_requested" if pr["requested_reviewers_count"] > 0 else "no_review_requested",
                        "html_url": pr["html_url"],
                    }
                )
        return prs

    try:
        data = await _run_single_or_all(ctx, org, call)
        return render(data, response_format)
    except ToolError as exc:
        return exc.message
    except Exception as exc:  # noqa: BLE001
        return f"Error: unexpected failure listing open PRs — {exc}"


async def github_ci_status_impl(
    ctx, org: str | None, since: str | None, only_failures: bool = True, response_format: ResponseFormat = "markdown"
) -> str:
    async def call(client: GithubClient):
        repos = await client.list_repos()
        runs = []
        for repo in repos:
            for run in await client.list_workflow_runs(repo["full_name"], since):
                if only_failures and run["conclusion"] == "success":
                    continue
                runs.append({"repo": repo["name"], **run})
        return runs

    try:
        data = await _run_single_or_all(ctx, org, call)
        return render(data, response_format)
    except ToolError as exc:
        return exc.message
    except Exception as exc:  # noqa: BLE001
        return f"Error: unexpected failure fetching CI status — {exc}"


def build_activity_summary(repo_name: str, commits: list[dict], merged_prs: list[dict], opened_issues: list[dict], failed_runs: list[dict]) -> dict:
    return {
        "repo": repo_name,
        "commit_count": len(commits),
        "merged_pr_count": len(merged_prs),
        "opened_issue_count": len(opened_issues),
        "failed_ci_count": len(failed_runs),
    }


async def github_activity_impl(
    ctx, org: str | None, since: str | None, response_format: ResponseFormat = "markdown"
) -> str:
    async def call(client: GithubClient):
        repos = await client.list_repos()
        summaries = []
        for repo in repos:
            commits = await client.list_commits(repo["full_name"], since)
            closed_prs = await client.list_pulls(repo["full_name"], state="closed")
            merged_prs = [p for p in closed_prs if p.get("merged_at")]
            opened_issues = await client.list_issues(repo["full_name"], since)
            runs = await client.list_workflow_runs(repo["full_name"], since)
            failed_runs = [r for r in runs if r["conclusion"] not in ("success", None)]
            summaries.append(build_activity_summary(repo["name"], commits, merged_prs, opened_issues, failed_runs))
        return summaries

    try:
        data = await _run_single_or_all(ctx, org, call)
        return render(data, response_format)
    except ToolError as exc:
        return exc.message
    except Exception as exc:  # noqa: BLE001
        return f"Error: unexpected failure building activity summary — {exc}"


def register_github_tools(mcp: FastMCP) -> None:
    @mcp.tool()
    async def github_list_orgs(ctx: Context, response_format: ResponseFormat = "markdown") -> str:
        """Configured GitHub orgs, installation status, accessible repo count."""
        return await github_list_orgs_impl(ctx.request_context.lifespan_context, response_format)

    @mcp.tool()
    async def github_repo_pulse(
        ctx: Context, org: str | None = None, since: str | None = None, limit: int = 20, response_format: ResponseFormat = "markdown"
    ) -> str:
        """Per repo: commit count, distinct authors, last commit ts, default branch, active/quiet. One org or 'all'."""
        return await github_repo_pulse_impl(ctx.request_context.lifespan_context, org, since, limit, response_format)

    @mcp.tool()
    async def github_open_prs(
        ctx: Context, org: str | None = None, stale_days: int = 2, response_format: ResponseFormat = "markdown"
    ) -> str:
        """Open PRs: title, author, requested reviewers, age, is_stale, is_draft, review state. One org or 'all'."""
        return await github_open_prs_impl(ctx.request_context.lifespan_context, org, stale_days, response_format)

    @mcp.tool()
    async def github_ci_status(
        ctx: Context, org: str | None = None, since: str | None = None, only_failures: bool = True, response_format: ResponseFormat = "markdown"
    ) -> str:
        """Workflow runs: repo, workflow name, branch, conclusion, ts, run URL. One org or 'all'."""
        return await github_ci_status_impl(ctx.request_context.lifespan_context, org, since, only_failures, response_format)

    @mcp.tool()
    async def github_activity(
        ctx: Context, org: str | None = None, since: str | None = None, response_format: ResponseFormat = "markdown"
    ) -> str:
        """One combined summary per repo: commits, merged PRs, opened issues,
        failed CI runs. One org or 'all' — for a briefing paragraph."""
        return await github_activity_impl(ctx.request_context.lifespan_context, org, since, response_format)
