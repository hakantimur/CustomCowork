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

    async def read_thread(self, channel_id, thread_ts):
        if self._fail:
            raise ToolError(self._fail)
        return {
            "parent": {"author": {"id": "U1", "name": "hakan"}, "text": "root", "ts": thread_ts, "thread_reply_count": 0},
            "replies": [],
        }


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


from execution_hub.tools.slack_tools import find_unanswered


def test_find_unanswered_excludes_mentions_with_later_reply_from_user():
    mentions = [
        {
            "ts": "1000.0",
            "text": "can you check this <@U1>?",
            "thread_replies": [{"author": {"id": "U1"}, "ts": "1100.0"}],
        }
    ]
    result = find_unanswered(mentions, user_ids={"U1"}, now_ts=2000.0)
    assert result == []


def test_find_unanswered_counts_reply_from_any_configured_id():
    """The identity can hold several ids in one workspace — a reply from the
    second one is still the user answering."""
    mentions = [
        {
            "ts": "1000.0",
            "text": "can you check this <@U1>?",
            "thread_replies": [{"author": {"id": "U2"}, "ts": "1100.0"}],
        }
    ]
    assert find_unanswered(mentions, user_ids={"U1", "U2"}, now_ts=2000.0) == []
    # ...and with only U1 configured, that same reply is a stranger's
    assert len(find_unanswered(mentions, user_ids={"U1"}, now_ts=2000.0)) == 1


def test_find_unanswered_includes_mentions_with_no_reply():
    mentions = [{"ts": "1000.0", "text": "can you check this <@U1>?", "thread_replies": []}]
    result = find_unanswered(mentions, user_ids={"U1"}, now_ts=1000.0 + 86400)
    assert len(result) == 1
    assert result[0]["waiting_days"] == pytest.approx(1.0, rel=1e-3)


def test_find_unanswered_ignores_reply_before_the_mention():
    mentions = [
        {
            "ts": "2000.0",
            "text": "ping <@U1>",
            "thread_replies": [{"author": {"id": "U1"}, "ts": "1000.0"}],  # earlier, doesn't count
        }
    ]
    result = find_unanswered(mentions, user_ids={"U1"}, now_ts=3000.0)
    assert len(result) == 1


@pytest.mark.asyncio
async def test_slack_unanswered_mentions_impl_end_to_end():
    from execution_hub.tools.slack_tools import slack_unanswered_mentions_impl

    read_thread_calls = []

    class FakeSearchClient(FakeSlackClient):
        async def search(self, query, after, before, limit):
            assert "<@U1>" in query
            return [
                {
                    "channel": "dev-team",
                    "channel_id": "C1",
                    "author": "giacomo",
                    "ts": "1000.0",
                    "text": "question <@U1>?",
                    "permalink": "https://x/p1",
                    "thread_ts": "1000.0",
                }
            ]

        async def read_thread(self, channel_id, thread_ts):
            read_thread_calls.append(channel_id)
            return {"parent": {"ts": thread_ts, "author": {"id": "giacomo"}}, "replies": []}

    ctx = make_ctx({"vivibook": FakeSearchClient("vivibook")})
    ctx.config.identity.slack_user_ids = {"vivibook": ["U1"]}

    result = await slack_unanswered_mentions_impl(ctx, workspace="vivibook", since="14d", user=None, response_format="json")

    assert "giacomo" in result
    assert "waiting_days" in result
    assert read_thread_calls == ["C1"]


@pytest.mark.asyncio
async def test_slack_unanswered_mentions_searches_every_configured_id():
    from execution_hub.tools.slack_tools import slack_unanswered_mentions_impl

    seen = {}

    class FakeSearchClient(FakeSlackClient):
        async def search(self, query, after, before, limit):
            seen["query"] = query
            return []

        async def read_thread(self, channel_id, thread_ts):
            raise AssertionError("no matches, should not be called")

    ctx = make_ctx({"execution_ai": FakeSearchClient("execution_ai")})
    ctx.config.identity.slack_user_ids = {"execution_ai": ["U1", "U2"]}

    await slack_unanswered_mentions_impl(ctx, workspace="execution_ai", since="14d", user=None, response_format="json")

    assert "<@U1>" in seen["query"]
    assert "<@U2>" in seen["query"]  # the second id is not silently dropped
    assert "OR" in seen["query"]


@pytest.mark.asyncio
async def test_slack_unanswered_mentions_unconfigured_workspace_is_actionable():
    """An unconfigured workspace must say so, not look like 'nothing waiting'."""
    from execution_hub.tools.slack_tools import slack_unanswered_mentions_impl

    class FakeSearchClient(FakeSlackClient):
        async def search(self, query, after, before, limit):
            raise AssertionError("should never search without a configured id")

    ctx = make_ctx({"execution_ai": FakeSearchClient("execution_ai")})
    ctx.config.identity.slack_user_ids = {}

    result = await slack_unanswered_mentions_impl(ctx, workspace="execution_ai", since="14d", user=None, response_format="json")

    assert result.startswith("Error:")
    assert "slack_user_ids" in result
    assert "execution_ai" in result


@pytest.mark.asyncio
async def test_slack_unanswered_mentions_all_isolates_unconfigured_workspace():
    """workspace='all': the unconfigured workspace reports its config error as
    its own entry, the configured one still returns its mentions."""
    from execution_hub.tools.slack_tools import slack_unanswered_mentions_impl

    class FakeSearchClient(FakeSlackClient):
        async def search(self, query, after, before, limit):
            return [
                {"channel": "dev-team", "channel_id": "C1", "author": "marta", "ts": "1000.0", "text": "q <@U1>?", "permalink": "https://x/p1"}
            ]

        async def read_thread(self, channel_id, thread_ts):
            return {"parent": {"ts": thread_ts, "author": {"id": "marta"}}, "replies": []}

    ctx = make_ctx({"execution_ai": FakeSearchClient("execution_ai"), "vivibook": FakeSearchClient("vivibook")})
    ctx.config.identity.slack_user_ids = {"execution_ai": ["U1"]}  # vivibook deliberately absent

    result = await slack_unanswered_mentions_impl(ctx, workspace="all", since="14d", user=None, response_format="json")

    assert not result.startswith("Error:")
    assert "marta" in result                 # execution_ai's data survived
    assert "slack_user_ids" in result        # vivibook's misconfiguration is reported
    assert "vivibook" in result


@pytest.mark.asyncio
async def test_slack_unanswered_mentions_one_bad_thread_does_not_sink_the_rest():
    """A single unreadable thread must not cost us the other matches."""
    from execution_hub.tools.slack_tools import slack_unanswered_mentions_impl

    class FakeSearchClient(FakeSlackClient):
        async def search(self, query, after, before, limit):
            return [
                {"channel": "dev-team", "channel_id": "C_BAD", "author": "giacomo", "ts": "1000.0", "text": "boom <@U1>", "permalink": "https://x/p0"},
                {"channel": "dev-team", "channel_id": "C_OK", "author": "marta", "ts": "1000.0", "text": "question <@U1>?", "permalink": "https://x/p1"},
            ]

        async def read_thread(self, channel_id, thread_ts):
            if channel_id == "C_BAD":
                raise ToolError("Error: thread 1000.0 not found in execution_ai.")
            return {"parent": {"ts": thread_ts, "author": {"id": "marta"}}, "replies": []}

    ctx = make_ctx({"execution_ai": FakeSearchClient("execution_ai")})
    ctx.config.identity.slack_user_ids = {"execution_ai": ["U1"]}

    result = await slack_unanswered_mentions_impl(ctx, workspace="execution_ai", since="14d", user=None, response_format="json")

    assert not result.startswith("Error:")
    assert "marta" in result       # the good match survived
    assert "giacomo" not in result  # the unreadable one was skipped, not fatal


@pytest.mark.asyncio
async def test_slack_read_channel_rejects_workspace_all():
    """A channel is workspace-scoped: 'all' must error, not silently become
    the default workspace's #general."""
    ctx = make_ctx({"execution_ai": FakeSlackClient("execution_ai"), "vivibook": FakeSlackClient("vivibook")})
    result = await slack_read_channel_impl(
        ctx, workspace="all", channel="C1", since=None, until=None, limit=50, include_bots=False, response_format="json"
    )

    assert result.startswith("Error:")
    assert "all" in result
    # no message payload silently returned from the default workspace
    assert '"text"' not in result and '"thread_reply_count"' not in result


@pytest.mark.asyncio
async def test_slack_read_thread_rejects_workspace_all():
    from execution_hub.tools.slack_tools import slack_read_thread_impl

    ctx = make_ctx({"execution_ai": FakeSlackClient("execution_ai"), "vivibook": FakeSlackClient("vivibook")})
    result = await slack_read_thread_impl(ctx, workspace="all", channel="C1", thread_ts="1.0", response_format="json")

    assert result.startswith("Error:")
    assert "all" in result
    # the fake would happily have served a thread — prove none was returned
    assert '"parent"' not in result and '"replies"' not in result


from execution_hub.tools.slack_tools import summarize_channel_activity


def test_summarize_channel_activity_active():
    channel = {"id": "C1", "name": "dev-team"}
    messages = [
        {"author": {"id": "U1", "name": "hakan"}, "ts": "100.0"},
        {"author": {"id": "U2", "name": "giacomo"}, "ts": "200.0"},
        {"author": {"id": "B1", "name": "bot"}, "ts": "150.0"},
    ]
    result = summarize_channel_activity(channel, messages)

    assert result["human_count"] == 2
    assert result["bot_count"] == 1
    assert result["participants"] == 2
    assert result["last_human_ts"] == "200.0"
    assert result["status"] == "active"


def test_summarize_channel_activity_bot_only():
    channel = {"id": "C2", "name": "deploy-notifications"}
    messages = [{"author": {"id": "B1", "name": "bot"}, "ts": "100.0"}]
    result = summarize_channel_activity(channel, messages)

    assert result["status"] == "bot_only"
    assert result["human_count"] == 0


def test_summarize_channel_activity_quiet():
    result = summarize_channel_activity({"id": "C3", "name": "empty"}, [])
    assert result["status"] == "quiet"
    assert result["last_human_ts"] is None


@pytest.mark.asyncio
async def test_slack_activity_digest_impl():
    from execution_hub.tools.slack_tools import slack_activity_digest_impl

    class FakeDigestClient(FakeSlackClient):
        async def list_channels(self, only_member=True, include_archived=False):
            return [{"id": "C1", "name": "dev-team", "purpose": "", "num_members": 2, "is_archived": False, "is_bot_channel": False}]

        async def read_channel(self, channel_id, since, until, limit, include_bots):
            return [{"author": {"id": "U1", "name": "hakan"}, "text": "hi", "ts": "100.0", "thread_reply_count": 0}]

    ctx = make_ctx({"execution_ai": FakeDigestClient("execution_ai")})
    result = await slack_activity_digest_impl(ctx, workspace="execution_ai", since="7d", response_format="json")

    assert "dev-team" in result
    assert "active" in result
