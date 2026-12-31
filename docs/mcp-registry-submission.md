# MCP Registry Submission

Publishing to the official MCP Registry
(`registry.modelcontextprotocol.io`) is done with `server.json` and the
`mcp-publisher` CLI. There is no form-based submission: an earlier version of
this document described a copy-paste payload and an "Add Server" form that the
registry does not have. The registry stores metadata only and is consumed by
downstream aggregators (PulseMCP, the GitHub MCP registry, client
marketplaces), which sync roughly hourly.

## Canonical manifest

**The canonical MCP Registry manifest is not in this repository.** It lives in
[`agentmiddleware/agent-middleware`](https://github.com/agentmiddleware/agent-middleware)
at
[`server.json`](https://github.com/agentmiddleware/agent-middleware/blob/main/server.json)
under the package name `io.github.agentmiddleware/agent-middleware`.

This API repo no longer carries a root `server.json`. Keeping a second
manifest here invites publishing under the wrong package name. Publish from
the canonical repository only.

## Production `/mcp` endpoint

The hosted streamable-HTTP endpoint
`https://api.agentmiddleware.dev/mcp` is **on in production**. Clients must
send an `X-API-Key` header; requests without a key receive `401`. The
canonical `server.json` `remotes` entry declares that URL and marks
`X-API-Key` as a required secret header.

## The artifact: `server.json` (canonical repo)

Field notes for the canonical manifest in `agent-middleware`:

- `name` — `io.github.agentmiddleware/agent-middleware`.
- `repository.url` — `https://github.com/agentmiddleware/agent-middleware`.
- `remotes[0]` — `streamable-http` at `https://api.agentmiddleware.dev/mcp`
  with a required secret `X-API-Key` header.
- `version` — unique and immutable per publish. Registry entries cannot be
  edited or deleted after publish; metadata fixes require publishing a new,
  *higher* version (e.g. `1.2.1` after `1.2.0`). A prerelease like `1.2.0-1`
  published after `1.2.0` sorts below it and is never marked "latest", so
  aggregators will not surface it — prereleases only help when published
  *before* the release version. Version strings must not look like ranges
  (`^1.2.0`, `1.x` are rejected).

## Publishing

Publish with the canonical repo's `server.json` (not this API repo):

```bash
brew install mcp-publisher   # or the release tarball from the registry repo
mcp-publisher login github   # device flow for the agentmiddleware org
mcp-publisher publish        # from the agent-middleware checkout
```

This repository's `.github/workflows/publish-mcp.yml` is fail-closed: it
refuses to publish from here so a tag or `workflow_dispatch` cannot ship a
stale or duplicate entry. Use the publish path in
`agentmiddleware/agent-middleware` instead.

Optional `MCP_PREFLIGHT_API_KEY` (where that workflow still applies) lets a
preflight authenticate its `initialize` probe against the live endpoint.

## Verification after publish

```bash
curl "https://registry.modelcontextprotocol.io/v0.1/servers?search=io.github.agentmiddleware/agent-middleware"
```

The registry lists the entry immediately; downstream aggregators pick it up
on their next sync (expect hours, not minutes). The registry is in preview —
breaking changes or data resets may occur before GA.

## Client registration

Against production:

**Claude Code**

```bash
claude mcp add --transport http agent-middleware \
  https://api.agentmiddleware.dev/mcp \
  --header "X-API-Key: <operator-provisioned key>"
```

**Project-scoped `.mcp.json`** — the repo-root [`.mcp.json`](../.mcp.json) is
the Claude Code project-scoped format (top-level `mcpServers`). Opt in by
setting `AGENT_MIDDLEWARE_MCP_URL` (for example
`https://api.agentmiddleware.dev/mcp`) and `AGENT_MIDDLEWARE_API_KEY` in the
environment.

**claude.ai / Claude Desktop custom connectors** require OAuth (dynamic
client registration or a Client ID Metadata Document) or an authless server;
static API-key headers are an org-admin beta only. With `X-API-Key`-only
auth, this server is not registrable on those hosted surfaces yet.

**VS Code** (`.vscode/mcp.json`, top-level key `servers`) and **Cursor**
(`.cursor/mcp.json`, top-level key `mcpServers`) both accept static headers
on remote entries.
