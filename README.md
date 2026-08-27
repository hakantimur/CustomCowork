# execution-hub

Multi-account Slack, Gmail and GitHub read-access MCP server. See
`execution-hub-spec.md` in the parent repo for the full design.

## Setup

1. `pip install -e ".[dev]"`
2. `cp config.example.yaml config.yaml` and fill in real workspace/account/org ids
3. `cp .env.example .env` and fill in real credentials — see "Credential setup" below
4. `python -m execution_hub.server`

## Credential setup

TODO — filled in by the integration plan (docs/superpowers/plans/2026-08-27-execution-hub-05-integration.md).

## Running tests

```bash
pytest
```
