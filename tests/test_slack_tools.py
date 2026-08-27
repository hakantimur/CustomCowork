import pytest

from execution_hub.clients.slack import SlackClient
from execution_hub.config import SlackWorkspaceConfig
from execution_hub.errors import ToolError
from execution_hub.server import AppContext
from execution_hub.tools.slack_tools import (
    slack_list_channels_impl,
    slack_list_workspaces_impl,
    slack_read_channel_impl,
)


class FakeSlackClient:
    def __init__(self, workspace_id, channels=None, auth=None, fail=None):
        from execution_hub.health import ClientHealth

        self.workspace_id = workspace_id
        self.label = workspace_id
        self.health = ClientHealth()
        self._channels = channels or []
        self._auth = auth or {"user": "hakan", "user_id": "U1", "team": workspace_id}
        self._fail = fail

    async def auth_test(self):
        if self._fail:
            raise ToolError(self._fail)
        self.health.record_success()
        return self._auth

    async def list_channels(self, only_member=True, include_archived=False):
        if self._fail:
            raise ToolError(self._fail)
        self.health.record_success()
        return self._channels

    async def resolve_channel(self, channel):
        return channel

    async def read_channel(self, channel_id, since, until, limit, include_bots):
        if self._fail:
            raise ToolError(self._fail)
        return [{"author": {"id": "U1", "name": "hakan"}, "text": "hi", "ts": "1.0", "thread_reply_count": 0}]


def make_ctx(clients: dict):
    from execution_hub.cache import TTLCache
    from execution_hub.config import AppConfig, CacheConfig, GithubConfig, GmailConfig, IdentityConfig, ServerConfig, SlackConfig

    config = AppConfig(
        slack=SlackConfig(
            workspaces=[
                SlackWorkspaceConfig(id=wid, label=wid, domain=f"{wid}.slack.com", token_env=f"T_{wid}", default=(wid == "execution_ai"))
                for wid in clients
            ]
        ),
        gmail=GmailConfig(accounts=[]),
        github=GithubConfig(orgs=[]),
        identity=IdentityConfig(),
        cache=CacheConfig(directory="/tmp"),
        server=ServerConfig(),
    )
    return AppContext(config=config, cache=TTLCache(directory="/tmp"), slack_clients=clients)


@pytest.mark.asyncio
async def test_slack_list_workspaces_all():
    ctx = make_ctx({"execution_ai": FakeSlackClient("execution_ai"), "vivibook": FakeSlackClient("vivibook")})
    result = await slack_list_workspaces_impl(ctx, response_format="json")

    assert "execution_ai" in result
    assert "vivibook" in result


@pytest.mark.asyncio
async def test_slack_list_workspaces_one_failing_does_not_block_others():
    ctx = make_ctx(
        {
            "execution_ai": FakeSlackClient("execution_ai"),
            "vivibook": FakeSlackClient("vivibook", fail="Error: vivibook token is invalid or expired."),
        }
    )
    result = await slack_list_workspaces_impl(ctx, response_format="json")

    assert '"execution_ai"' in result
    assert "invalid or expired" in result


@pytest.mark.asyncio
async def test_slack_list_channels_single_workspace():
    ctx = make_ctx(
        {
            "execution_ai": FakeSlackClient(
                "execution_ai", channels=[{"id": "C1", "name": "dev-team", "purpose": "", "num_members": 5, "is_archived": False, "is_bot_channel": False}]
            )
        }
    )
    result = await slack_list_channels_impl(ctx, workspace="execution_ai", response_format="json")

    assert "dev-team" in result


@pytest.mark.asyncio
async def test_slack_list_channels_unknown_workspace_is_actionable():
    ctx = make_ctx({"execution_ai": FakeSlackClient("execution_ai")})
    result = await slack_list_channels_impl(ctx, workspace="ghost", response_format="json")

    assert result.startswith("Error:")
    assert "ghost" in result


@pytest.mark.asyncio
async def test_slack_read_channel_defaults_to_default_workspace():
    ctx = make_ctx({"execution_ai": FakeSlackClient("execution_ai")})
    result = await slack_read_channel_impl(ctx, workspace=None, channel="C1", since=None, until=None, limit=50, include_bots=False, response_format="json")

    assert "hi" in result
