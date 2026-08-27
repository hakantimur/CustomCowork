# Phase 2 deployment — EC2

Not needed for Phase 1 (local stdio). Read this once DevOps access is back
and Cowork's scheduled briefs need to reach all workspaces/mailboxes/orgs
instead of just one each.

## Instance

- `t4g.small` (ARM, ~$12/month) — this workload is network-bound and idle
  most of the day; don't over-provision.

## Transport switch

`server.py`'s `main()` branches on `config.yaml`'s `server.transport`, so the
switch itself is config-only:

```yaml
server:
  transport: http     # was: stdio
  host: 0.0.0.0
  port: 8931
```

Note the bind address and port are wired at **construction** time, not at
`run()` time — `FastMCP.run(self, transport, mount_path=None)` accepts no
`host`/`port` kwargs, so passing them there raises `TypeError` the moment the
HTTP branch is taken. `server.py` therefore reads:

```python
mcp = FastMCP(
    "execution-hub",
    lifespan=app_lifespan,
    host=CONFIG.server.host,
    port=CONFIG.server.port,
)
...
mcp.run(transport="streamable-http")
```

(An earlier draft of this doc claimed no code change was needed and showed
`mcp.run(transport="streamable-http", host=..., port=...)`. That form crashes
on startup; the code and this snippet were corrected together.)

## TLS + reverse proxy

Put Caddy in front (less manual work than nginx for automatic Let's Encrypt
certs):

```
your-domain.example.com {
    reverse_proxy localhost:8931
}
```

## Authentication — required, not optional

An unauthenticated MCP endpoint on the public internet exposes four Slack
workspaces and two mailboxes. Minimum bar: a bearer token checked on every
request (add a small ASGI middleware in front of `FastMCP`'s app, or a
Caddy `basicauth`/header-check directive), plus a security group
restricting inbound to known source IPs. Better: OAuth, if the Claude org's
custom-connector setup requires it — check current docs before building the
minimum version, this may already be handled for you.

## Process supervision

`systemd` unit, `Restart=always`, logs to journald:

```ini
[Unit]
Description=execution-hub MCP server
After=network.target

[Service]
ExecStart=/usr/bin/env python -m execution_hub.server
Restart=always
EnvironmentFile=/etc/execution-hub.env
WorkingDirectory=/opt/execution-hub

[Install]
WantedBy=multi-user.target
```

## Health check

`hub_health`'s payload should be reachable without opening a Claude session.
Add a plain HTTP `GET /health` route (outside the MCP protocol path) that
calls the same `hub_health_impl` logic and returns its JSON — a small
addition to `server.py` when this phase is actually built, not before.

## Secrets

Move `.env` to AWS Secrets Manager or SSM Parameter Store, loaded at process
boot — never baked into the AMI or left as a file on the instance. Update
`config.py`'s env-var resolution (or wrap it) to read from SSM instead of
`os.environ` directly when `EXECUTION_HUB_ENV=ec2` or similar — this is a
Phase 2 implementation task, write its own plan when this phase starts
rather than guessing the SSM SDK shape now.

## After this is live

Update the two Cowork scheduled tasks (`trig_0184F6ogaHyHKLw14jP6NXd6`
morning brief, `trig_01Srb1oHr9nxeFAH7gGEqXu2` evening wrap-up) to call
these tools instead of the single-workspace Slack connector, and add
execution-hub as a custom MCP connector on the Claude org. Prompt edit only,
roughly ten minutes — does not touch this codebase.
