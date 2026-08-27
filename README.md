# execution-hub

Multi-account Slack, Gmail and GitHub read-access MCP server. See
`execution-hub-spec.md` in the parent repo for the full design.

## Setup

1. `pip install -e ".[dev]"`
2. `cp config.example.yaml config.yaml` and fill in real workspace/account/org ids
3. `cp .env.example .env` and fill in real credentials — see "Credential setup" below
4. `python -m execution_hub.server`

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
