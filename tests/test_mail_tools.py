import pytest

from execution_hub.config import GmailAccountConfig
from execution_hub.errors import ToolError
from execution_hub.server import AppContext
from execution_hub.tools.mail_tools import mail_get_thread_impl, mail_list_accounts_impl, mail_search_impl


class FakeGmailClient:
    def __init__(self, account_id, address, profile=None, threads=None, search_results=None, fail=None):
        from execution_hub.health import ClientHealth

        self.account_id = account_id
        self.address = address
        self.health = ClientHealth()
        self._profile = profile or {"email_address": address, "messages_total": 1}
        self._threads = threads or {}
        self._search_results = search_results or []
        self._fail = fail

    async def get_profile(self):
        if self._fail:
            raise ToolError(self._fail)
        self.health.record_success()
        return self._profile

    async def search(self, query, after, before, limit):
        if self._fail:
            raise ToolError(self._fail)
        return self._search_results

    async def get_thread(self, thread_id, include_bodies=True):
        if self._fail:
            raise ToolError(self._fail)
        return self._threads[thread_id]


def make_ctx(clients: dict):
    from execution_hub.cache import TTLCache
    from execution_hub.config import AppConfig, CacheConfig, GithubConfig, IdentityConfig, ServerConfig, SlackConfig, GmailConfig

    config = AppConfig(
        slack=SlackConfig(workspaces=[]),
        gmail=GmailConfig(
            accounts=[
                GmailAccountConfig(id=aid, address=c.address, credentials_env=f"E_{aid}", default=(aid == "execution"))
                for aid, c in clients.items()
            ]
        ),
        github=GithubConfig(orgs=[]),
        identity=IdentityConfig(),
        cache=CacheConfig(directory="/tmp"),
        server=ServerConfig(),
    )
    return AppContext(config=config, cache=TTLCache(directory="/tmp"), gmail_clients=clients)


@pytest.mark.asyncio
async def test_mail_list_accounts_all():
    ctx = make_ctx(
        {
            "execution": FakeGmailClient("execution", "h.timur@executionai.net"),
            "tmu": FakeGmailClient("tmu", "h.timur@trustmeup.com"),
        }
    )
    result = await mail_list_accounts_impl(ctx, response_format="json")

    assert "executionai.net" in result
    assert "trustmeup.com" in result


@pytest.mark.asyncio
async def test_mail_list_accounts_one_failing_does_not_block_others():
    ctx = make_ctx(
        {
            "execution": FakeGmailClient("execution", "h.timur@executionai.net"),
            "tmu": FakeGmailClient("tmu", "h.timur@trustmeup.com", fail="Error: h.timur@trustmeup.com token is invalid or expired."),
        }
    )
    result = await mail_list_accounts_impl(ctx, response_format="json")

    assert "executionai.net" in result
    assert "invalid or expired" in result


@pytest.mark.asyncio
async def test_mail_search_defaults_to_default_account():
    ctx = make_ctx(
        {"execution": FakeGmailClient("execution", "h.timur@executionai.net", search_results=[{"thread_id": "t1", "subject": "s"}])}
    )
    result = await mail_search_impl(ctx, account=None, query="deploy", after=None, before=None, limit=20, unread_only=False, response_format="json")

    assert "t1" in result


@pytest.mark.asyncio
async def test_mail_get_thread_unknown_account_is_actionable():
    ctx = make_ctx({"execution": FakeGmailClient("execution", "h.timur@executionai.net")})
    result = await mail_get_thread_impl(ctx, account="ghost", thread_id="t1", include_bodies=True, response_format="json")

    assert result.startswith("Error:")
    assert "ghost" in result


@pytest.mark.asyncio
async def test_mail_get_thread_rejects_account_all():
    """A thread id is account-scoped: 'all' must error, not silently read the
    default mailbox and pass it off as full coverage."""
    threads = {"t1": {"thread_id": "t1", "messages": [{"from": "other@x.com", "to": "me@x.com", "subject": "secret", "date": "Mon, 10 Aug 2026 10:00:00 +0000"}]}}
    ctx = make_ctx(
        {
            "execution": FakeGmailClient("execution", "h.timur@executionai.net", threads=threads),
            "tmu": FakeGmailClient("tmu", "h.timur@trustmeup.com", threads=threads),
        }
    )
    result = await mail_get_thread_impl(ctx, account="all", thread_id="t1", include_bodies=True, response_format="json")

    assert result.startswith("Error:")
    assert "all" in result
    assert "secret" not in result  # no data silently returned from the default account


from execution_hub.tools.mail_tools import extract_email, find_unanswered_threads, parse_date_ts


def test_extract_email_from_display_name():
    assert extract_email("Giacomo Bruno <giacomo@vivibook.com>") == "giacomo@vivibook.com"


def test_extract_email_bare_address():
    assert extract_email("giacomo@vivibook.com") == "giacomo@vivibook.com"


def test_parse_date_ts_valid():
    ts = parse_date_ts("Thu, 27 Aug 2026 10:00:00 +0000")
    assert ts is not None and ts > 0


def test_parse_date_ts_invalid_returns_none():
    assert parse_date_ts("not a date") is None


def test_find_unanswered_threads_excludes_own_sender():
    threads = [{"thread_id": "t1", "subject": "s", "last_message": {"from": "h.timur@executionai.net", "date_ts": 0.0}}]
    result = find_unanswered_threads(threads, own_addresses={"h.timur@executionai.net"}, now_ts=100000.0)
    assert result == []


def test_find_unanswered_threads_excludes_recent():
    threads = [{"thread_id": "t1", "subject": "s", "last_message": {"from": "a@x.com", "date_ts": 100000.0}}]
    result = find_unanswered_threads(threads, own_addresses=set(), now_ts=100000.0 + 3600)  # only 1h old
    assert result == []


def test_find_unanswered_threads_includes_old_inbound():
    threads = [{"thread_id": "t1", "subject": "s", "last_message": {"from": "a@x.com", "date_ts": 100000.0}}]
    now = 100000.0 + 2 * 86400
    result = find_unanswered_threads(threads, own_addresses=set(), now_ts=now)
    assert len(result) == 1
    assert result[0]["waiting_days"] == pytest.approx(2.0, rel=1e-3)


@pytest.mark.asyncio
async def test_mail_unanswered_impl_end_to_end():
    from execution_hub.tools.mail_tools import mail_unanswered_impl

    class FakeUnansweredClient(FakeGmailClient):
        async def search(self, query, after, before, limit):
            assert "newer_than:7d" in query
            return [{"thread_id": "t1"}]

        async def get_thread(self, thread_id, include_bodies=True):
            assert include_bodies is False
            return {"thread_id": "t1", "messages": [{"from": "giacomo@vivibook.com", "date": "Thu, 13 Aug 2026 10:00:00 +0000", "subject": "question"}]}

    ctx = make_ctx({"tmu": FakeUnansweredClient("tmu", "h.timur@trustmeup.com")})
    ctx.config.identity.email_addresses = ["h.timur@trustmeup.com"]

    result = await mail_unanswered_impl(ctx, account="tmu", since="7d", limit=20, response_format="json")

    assert "giacomo@vivibook.com" in result
    assert "waiting_days" in result
