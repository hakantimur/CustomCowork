# execution-hub — MCP Server Build Spec

**Owner:** Hakan Timur (Execution AI)
**Implementer:** Claude Code
**Language:** Python 3.11+ · FastMCP (official MCP Python SDK)
**Repo:** private GitHub repo, e.g. `ExecutionAI-net/execution-hub`
**Status:** ready to implement

---

## 0. Why this exists

Claude's hosted connectors authenticate **one account per connector**. Hakan works across
**5 Slack workspaces** and **multiple Gmail accounts**, so a single Slack connector sees
roughly one fifth of the picture, and one Gmail connector sees one mailbox.

This server closes exactly that gap: a multi-account data-access layer for Slack, Gmail
and GitHub, exposed as MCP tools. Everything else — scheduling, memory, dashboards,
draft-before-send behaviour — stays in Cowork and is **not** rebuilt here.

### Decisions already made

| Decision | Value |
|---|---|
| Language | Python |
| Jira | **Out of scope.** Atlassian Rovo connector already covers it |
| Slack workspaces | 4 of 5 (see §4) |
| Gmail accounts | All on Google Workspace domains — no personal gmail.com |
| GitHub orgs | 2 |
| Phase 1 host | Local, stdio transport |
| Phase 2 host | AWS EC2, streamable HTTP |

---

## 1. Scope

### In scope
- Read Slack across 4 workspaces: channels, threads, search, unanswered mentions
- Read Gmail across N Workspace-domain accounts: search, threads, unanswered
- Read GitHub across 2 orgs: commits, PRs, CI status, review queue
- Cross-source health check

### Out of scope — do not build
- **Jira / Confluence** — Atlassian Rovo already connected and working
- **Writing to Slack** (posting, reacting) — Cowork's Slack connector handles the DM;
  the user's standing rule is that outbound messages are drafts he approves
- **Sending email** — same reason
- **Scheduling, cron, report generation, dashboards** — Cowork does this
- **Any LLM calls** — this server is tools only, no model in the loop

### Design principle
The consumer of these tools is a **briefing agent** that runs twice a day and asks
questions like "what happened overnight", "who is waiting on me", "what is stuck".
Prefer workflow tools that answer those directly over thin API wrappers. Include
raw-access tools too, so the agent can drill down.

---

## 2. Architecture

### Phase 1 — local (this week)
```
Claude Code (local)  ──stdio──►  execution-hub  ──►  Slack ×4
                                                ──►  Gmail ×N
                                                ──►  GitHub ×2
```
Runs as a subprocess. Only reachable from Hakan's own machine.

**Known limitation, accept it:** the Cowork morning/evening briefs run in Anthropic's
cloud and **cannot reach a local stdio server**. During Phase 1 there are two worlds —
Claude Code sees 4 workspaces, the scheduled briefs still see 1. This resolves in Phase 2.

### Phase 2 — EC2 (after DevOps returns)
```
Cowork scheduled tasks ──HTTPS──►  EC2 (execution-hub, streamable HTTP)  ──►  APIs
Claude Code (local)    ──HTTPS──►  same
```
Added as a **custom MCP connector** on the Claude org. Requires TLS and authentication
(§11). Build Phase 1 so the transport is a one-line switch — no logic changes.

---

## 3. Repository layout

```
execution-hub/
├── README.md
├── pyproject.toml
├── .env.example                # documented, no real values
├── .gitignore                  # MUST contain .env, *.pem, tokens/, .cache/
├── config.example.yaml
├── config.yaml                 # gitignored — real workspace/org list
├── src/
│   └── execution_hub/
│       ├── __init__.py
│       ├── server.py           # FastMCP init, tool registration, transport switch
│       ├── config.py           # pydantic-settings, loads config.yaml + .env
│       ├── errors.py           # shared error formatting
│       ├── formatting.py       # markdown/json renderers, timestamp helpers
│       ├── cache.py            # TTL cache, disk-backed
│       ├── clients/
│       │   ├── slack.py        # multi-workspace Slack client
│       │   ├── gmail.py        # multi-account Gmail client
│       │   └── github.py       # multi-org GitHub client
│       └── tools/
│           ├── slack_tools.py
│           ├── mail_tools.py
│           ├── github_tools.py
│           └── hub_tools.py
└── tests/
    ├── test_config.py
    ├── test_formatting.py
    └── test_clients.py         # httpx mock transport, no live calls
```

---

## 4. Configuration

Two files. **Structure** in `config.yaml` (gitignored but non-secret in shape),
**secrets** in `.env` only. Never put a token in `config.yaml`.

### config.example.yaml
```yaml
slack:
  workspaces:
    - id: execution_ai
      label: "Execution AI"
      domain: executionaiworkspace.slack.com
      token_env: SLACK_TOKEN_EXECUTION_AI
      default: true                 # used when a tool omits `workspace`
    - id: vivibook
      label: "Vivibook"
      domain: vivibook.slack.com
      token_env: SLACK_TOKEN_VIVIBOOK
    - id: svolgo
      label: "Svolgo AI"
      domain: svolgoai.slack.com
      token_env: SLACK_TOKEN_SVOLGO
    - id: dreemli
      label: "Dreemli"
      domain: dreemli.slack.com
      token_env: SLACK_TOKEN_DREEMLI
    # TrustMeUp (trustmeup.slack.com) deliberately excluded — the delivery team are
    # already full members of Execution_Ai. Add a block here if that turns out wrong.

  # Channels that are bot-only. Tools should be able to skip these cheaply.
  bot_channels:
    execution_ai:
      - dreemli-deploy-notifications
      - danza-classica-notifications
      - vivibook-deploy-notifications
      - hubcr-deploy-notifications
      - pensione-exit-deploy-notifications
      - cla-deploy-notifications
      - cla-sentry-notifications
      - clamalta-deploy-notifications
      - site-health-checks

gmail:
  accounts:
    - id: execution
      address: h.timur@executionai.net
      credentials_env: GOOGLE_OAUTH_EXECUTION
      default: true
    - id: tmu
      address: h.timur@trustmeup.com
      credentials_env: GOOGLE_OAUTH_TMU

github:
  orgs:
    - id: executionai
      login: ExecutionAI-net
      app_id_env: GITHUB_APP_ID_EXECUTIONAI
      private_key_env: GITHUB_APP_KEY_EXECUTIONAI
      installation_id_env: GITHUB_INSTALL_ID_EXECUTIONAI
    - id: second_org
      login: TODO_SECOND_ORG          # Hakan to fill in
      app_id_env: GITHUB_APP_ID_SECOND
      private_key_env: GITHUB_APP_KEY_SECOND
      installation_id_env: GITHUB_INSTALL_ID_SECOND

identity:
  # Used by the "is this aimed at me / did I reply" workflow tools.
  slack_user_ids:
    execution_ai: [U0AJYURA3B5, U0AK8URQV5J]
  email_addresses:
    - h.timur@executionai.net
    - h.timur@trustmeup.com

cache:
  ttl_seconds: 300
  directory: .cache

server:
  transport: stdio                    # stdio | http
  host: 127.0.0.1
  port: 8931
```

`config.py` must validate this with Pydantic and **fail loudly at startup** naming the
exact missing key or env var. A server that starts with three of four workspaces broken
and says nothing is worse than one that refuses to start.

---

## 5. Credential setup runbook

Hakan performs these; the implementer documents them in README.md.

### 5.1 Slack — ⚠️ read this before creating anything

**Create four separate single-workspace apps. Do NOT create one distributed app
installed into four workspaces.**

Since 29 May 2025, non-Marketplace Slack apps are throttled on `conversations.history`
and `conversations.replies` to **Tier 1: 1 request per minute, max 15 objects per
request**. At that rate, scanning 20 channels is not feasible. **Internal
customer-built apps are explicitly exempt** and keep 50+ requests/minute and up to 1000
objects. Four internal apps, one per workspace, stay on the fast path. One distributed
app does not.

Per workspace:
1. api.slack.com → Create New App → From scratch → pick that workspace
2. Do **not** enable distribution / "Public Distribution"
3. OAuth & Permissions → **User Token Scopes** (not bot scopes):
   `channels:history`, `channels:read`, `groups:history`, `groups:read`,
   `im:history`, `im:read`, `mpim:history`, `mpim:read`,
   `users:read`, `users:read.email`, `search:read`
4. Install to workspace, copy the **User OAuth Token** (`xoxp-…`)
5. Store as the `token_env` named in config.yaml

**Why user tokens, not bot tokens:** `search.messages` is only available on user tokens.
The "what question is still unanswered" workflow depends on search. A bot token cannot
do it, and a bot would also have to be invited to every channel individually.

### 5.2 Gmail

All target accounts are on Google Workspace domains, which avoids the worst trap:
OAuth apps in **Testing** publishing status have refresh tokens that expire after 7 days,
silently killing any unattended daily job. Apps published as **Internal** within a
Workspace organization do not have this expiry.

Per Workspace domain (note: `executionai.net` and `trustmeup.com` are likely two
separate Workspace orgs — if so, this is done **twice**, once in each):
1. Google Cloud Console → new project → enable Gmail API
2. OAuth consent screen → User type: **Internal** → publish
3. Credentials → OAuth client ID → Desktop app (Phase 1) — revisit for Phase 2
4. Scope: `https://www.googleapis.com/auth/gmail.readonly` only. Nothing broader.
5. Run a one-time local consent flow per account, store the refresh token in `.env`

Verify Google's current documentation on refresh-token expiry before relying on it —
this behaviour has changed before.

Ship a small `scripts/google_auth.py` helper that performs the consent flow and prints
the refresh token, so re-authorising later is not archaeology.

### 5.3 GitHub

One **GitHub App per org** — better than PATs: higher rate limits, installation tokens
auto-rotate hourly, and access is revocable from the org settings page.

Per org:
1. Org Settings → Developer settings → GitHub Apps → New GitHub App
2. Permissions (all **read-only**): Contents, Metadata, Pull requests, Issues,
   Actions, Commit statuses, Members
3. No webhooks needed for v1
4. Generate a private key, install the App on the org, note the installation ID
5. Store App ID, installation ID and the PEM (base64-encoded, single line) in `.env`

---

## 6. Tool specification

Naming: `{service}_{action}`, snake_case. Every tool takes a Pydantic input model.
Every tool supports `response_format: "markdown" | "json"`, default `markdown`.

Where a tool accepts a `workspace` / `account` / `org` parameter, it must also accept
the literal `"all"` to fan out across every configured target and merge results, tagging
each result with its source. This is the whole point of the server — make it the easy path.

### 6.1 Slack

| Tool | Parameters | Returns |
|---|---|---|
| `slack_list_workspaces` | — | Configured workspaces, auth status, authenticated user per workspace |
| `slack_list_channels` | `workspace`, `only_member=true`, `include_archived=false`, `exclude_bot_channels=true` | Channel id, name, purpose, member count, last activity, `is_bot_channel` |
| `slack_read_channel` | `workspace`, `channel` (id or #name), `since`, `until`, `limit=50`, `include_bots=false` | Messages: author (name + id + email domain), text, ts, thread reply count |
| `slack_read_thread` | `workspace`, `channel`, `thread_ts` | Parent plus all replies |
| `slack_search` | `workspace \| "all"`, `query`, `after`, `before`, `limit=20` | Matches with channel, author, ts, permalink |
| `slack_unanswered_mentions` | `workspace \| "all"`, `since`, `user` (defaults to `identity.slack_user_ids`) | **Workflow tool.** Messages mentioning the user, or direct questions in channels he is in, where he has not posted afterwards in that thread/channel. Include waiting-time in days |
| `slack_activity_digest` | `workspace \| "all"`, `since` | **Workflow tool.** Per channel: human message count, bot message count, distinct participants, last human message ts, `status: active \| quiet \| bot_only` |

**Truncation is mandatory.** Real messages in these workspaces include multi-hundred-line
feedback tables and full git patches. Any single message body longer than
~1500 characters must be truncated with a clear `…[truncated, N chars total]` marker.
Without this, one `slack_read_channel` call can blow the consuming agent's context.

**Bot detection:** treat a message as a bot message if it has `bot_id`, or `subtype` in
(`bot_message`, `channel_join`, `channel_leave`), or the channel is listed in
`config.slack.bot_channels`.

### 6.2 Gmail

| Tool | Parameters | Returns |
|---|---|---|
| `mail_list_accounts` | — | Configured accounts, auth status, token health |
| `mail_search` | `account \| "all"`, `query` (Gmail syntax), `after`, `before`, `limit=20`, `unread_only=false` | Thread id, subject, from, to, date, snippet |
| `mail_get_thread` | `account`, `thread_id`, `include_bodies=true` | Full thread, bodies as plain text, quoted-reply chains stripped |
| `mail_unanswered` | `account \| "all"`, `since`, `limit=20` | **Workflow tool.** Threads where the newest message is *inbound* (not from any address in `identity.email_addresses`) and older than 24h. Include waiting-time in days |

Strip HTML to text. Strip quoted reply chains (`On … wrote:` blocks and `>` prefixes) —
otherwise every thread returns the entire history N times over.

### 6.3 GitHub

| Tool | Parameters | Returns |
|---|---|---|
| `github_list_orgs` | — | Configured orgs, installation status, accessible repo count |
| `github_repo_pulse` | `org \| "all"`, `since`, `limit=20` | Per repo: commit count, distinct authors, last commit ts, default branch, `status: active \| quiet` |
| `github_open_prs` | `org \| "all"`, `stale_days=2` | Open PRs: title, author, requested reviewers, age, `is_stale`, `is_draft`, review state |
| `github_ci_status` | `org \| "all"`, `since`, `only_failures=true` | Workflow runs: repo, workflow name, branch, conclusion, ts, run URL |
| `github_activity` | `org \| "all"`, `since` | **Workflow tool.** One combined summary: commits, merged PRs, opened issues, failed CI runs — grouped by repo, for a briefing paragraph |

### 6.4 Health

| Tool | Parameters | Returns |
|---|---|---|
| `hub_health` | — | Per integration: configured, authenticated, last successful call, last error, cache stats. Must never raise — this is the tool used to diagnose the others |

---

## 7. Shared infrastructure

Extract these once; no tool implements its own.

- **`clients/*.py`** — one class per service, constructed per workspace/account/org from
  config. Shared `httpx.AsyncClient` with 30s timeout and connection pooling.
- **Fan-out helper** — a single utility that takes `target: str | "all"` and an async
  callable, runs it concurrently with `asyncio.gather(return_exceptions=True)`, and
  returns results tagged by source. A failure on one target must **not** fail the others;
  it appears as an error entry in the merged result.
- **Pagination** — every list tool returns `total`, `count`, `has_more`, `next_cursor`.
- **`formatting.py`** — timestamps rendered as `2026-08-27 13:45 +03` (Europe/Istanbul,
  never epoch, never UTC-only); users as `Mustafa Şahin (U0AK8UHKV4L)`; the truncation
  helper from §6.1.
- **`cache.py`** — TTL cache keyed on `(tool, params)`, default 300s, disk-backed under
  `config.cache.directory`. Two brief runs in the same window must not re-hit the API.

---

## 8. Error handling contract

Never raise out of a tool. Return an actionable string. The consumer is an agent that
must decide what to do next.

| Condition | Response |
|---|---|
| 401 / `invalid_auth` | `Error: <workspace> token is invalid or expired. Re-run the OAuth flow for <workspace>; see README §Credentials.` |
| 403 / `missing_scope` | `Error: token for <workspace> lacks scope '<scope>'. Add it in api.slack.com → OAuth & Permissions and reinstall.` |
| 429 | Retry with exponential backoff honouring `Retry-After`, max 3 attempts, then: `Error: rate limited by <service> after 3 retries. Narrow the time window or reduce channel count.` |
| 404 | `Error: <resource> not found in <workspace>. Check the id, or the authenticated user may not be a member.` |
| Timeout | `Error: <service> timed out. Retry with a smaller limit or narrower date range.` |
| Config missing | Fail at **startup**, not at call time, naming the missing key |

---

## 9. Rate limits and caching

- **Slack:** `search.messages` is Tier 2 (~20 req/min). `conversations.history` is
  Tier 3 (50+/min) **only for internal apps** — see §5.1. Never fan out unbounded:
  cap concurrency at 4 requests in flight per workspace.
- **Gmail:** 250 quota units/user/second; `messages.list` is 5 units, `messages.get` is 5.
  Batch thread fetches; do not fetch full bodies during search.
- **GitHub:** 5000 req/hour per installation. Prefer the search and list endpoints over
  walking every repo.

A full two-brief day should cost well under 500 API calls total. If a naive
implementation exceeds that, add caching rather than raising limits.

---

## 10. Security requirements

Non-negotiable. Six days before this spec was written, a plaintext production database
password was posted into a Slack channel in this org.

- `.env` in `.gitignore` **before the first commit**. Verify with `git status` that no
  credential file is ever staged.
- `.env.example` documents every variable name with placeholder values only.
- Repo is **private**.
- No token, refresh token, PEM or message body is ever written to logs. Log tool names,
  parameters with values redacted, durations and error codes.
- All scopes read-only. This server has no write path by design — if a future version
  adds one, it goes behind an explicit config flag defaulting to off.
- Phase 2: credentials move to AWS Secrets Manager or SSM Parameter Store. They do not
  live in a `.env` on the instance.

---

## 11. Phase 2 — EC2 deployment

- `t4g.small` (ARM, ~$12/month) is sufficient. This workload is network-bound and idle
  most of the day.
- `mcp.run(transport="streamable_http", host="0.0.0.0", port=8931)`, behind nginx or
  Caddy terminating TLS. Caddy is less work for automatic certificates.
- **Authentication is required** — an unauthenticated MCP endpoint on the public internet
  exposes four Slack workspaces and two mailboxes. Minimum: a bearer token checked on
  every request, plus a security group restricting inbound to known sources. Better: OAuth,
  if adding it as a Claude custom connector requires it.
- `systemd` unit with `Restart=always`. Log to journald.
- Health endpoint `GET /health` returning the `hub_health` payload, so a failure is
  visible without opening a Claude session.
- Secrets from SSM Parameter Store at boot, not baked into the AMI or a file.

---

## 12. Acceptance criteria

Phase 1 is done when all of these pass:

1. `python -m execution_hub.server` starts and registers every tool with no warnings
2. `hub_health` reports all 4 Slack workspaces, all Gmail accounts and both GitHub orgs
   as authenticated
3. `slack_activity_digest(workspace="all", since="7d")` returns channels from all four
   workspaces in one response, correctly labelled by workspace
4. `slack_read_channel` on Execution_Ai `#dreemli` returns the 27 Aug SEO patch message
   **truncated**, not in full
5. `slack_unanswered_mentions(workspace="all", since="14d")` surfaces the Vivibook
   `#dev-team` question from Giacomo Bruno — the message that is invisible to Cowork today
6. `mail_unanswered(account="all", since="7d")` returns threads from every configured
   mailbox
7. `github_open_prs(org="all", stale_days=2)` returns PRs from both orgs with correct ages
8. Revoking one Slack token degrades only that workspace — the other three still return
   data, and `hub_health` names the broken one
9. `git log -p | grep -i` finds no token, key or password anywhere in history
10. A cold full digest across all sources completes in under 60 seconds

Unit tests use `httpx.MockTransport`. No test makes a live API call.

---

## 13. Open items for Hakan

1. **Second GitHub org login** — only `ExecutionAI-net` is known
2. **Gmail account list** — which mailboxes beyond the two in §4, and are
   `executionai.net` and `trustmeup.com` one Workspace org or two? (Determines whether
   the OAuth setup in §5.2 is done once or twice)
3. **Confirm the excluded Slack workspace** — this spec assumes TrustMeUp is the one
   left out. If it should be Dreemli or Svolgo instead, swap the block in `config.yaml`
4. **Bot-channel list for the other three workspaces** — only Execution_Ai's is known

---

## 14. After Phase 2 — Cowork wiring

Once the server is live on EC2 and added as a custom connector, the two existing
scheduled tasks need their prompts updated to call these tools instead of the
single-workspace Slack connector. That is a prompt edit, roughly ten minutes, and does
not touch this codebase.

Scheduled tasks to update:
- `Morning brief (weekdays 08:30)` — `trig_0184F6ogaHyHKLw14jP6NXd6`
- `Evening wrap-up (weekdays 18:30)` — `trig_01Srb1oHr9nxeFAH7gGEqXu2`
