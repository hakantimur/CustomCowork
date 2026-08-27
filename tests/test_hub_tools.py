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
