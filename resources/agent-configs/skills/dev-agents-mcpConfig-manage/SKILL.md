---
name: "dev-agents-mcpConfig-manage"
description: "Configure, audit, and troubleshoot MCP server definitions for Junie CLI and Claude Code, including repo-local `.junie/mcp/mcp.json` and `.mcp.json`, JetBrains IDE MCP router-only hidden-tool mode (`execute_tool`), and selective per-repo IDE server enablement. Use when adding, syncing, hiding, routing, or debugging MCP servers or tools."
---

# Agent MCP Configuration & Router-Only Mode

Configure minimal, repo-scoped MCP servers across Junie CLI and Claude Code without bloating context with unused tool schemas.

## Core Principles

1. **Keep IDE MCP servers repo-local:** Enable only the 1 (or minimal set of) IDE MCP server(s) matching the repository's primary stack rather than advertising every JetBrains IDE globally.
2. **Prefer router-only (hidden) mode for bulky toolsets:** Keep `execute_tool` advertised and move infrequently used or verbose IDE tools to **Router-only** so they remain callable explicitly without consuming context tokens on every turn.
3. **Never hardcode secrets in repo MCP configs:** Reference environment variables or local user-level overrides instead of committing tokens or headers.
4. **Redacted inspection:** Use `agentmgr mcp` (`--agent junie` or `--agent claude`) to inspect configured user-level servers safely without leaking env/header values.

## Where MCP Configs Live

| Scope | Junie CLI | Claude Code |
|---|---|---|
| User / global | `~/.junie/mcp/mcp.json` | `~/.claude.json` (`mcpServers`, managed via `claude mcp`) |
| Project / repo-local | `<repo>/.junie/mcp/mcp.json` | `<repo>/.mcp.json` (and `.claude/settings*.json` allowlists) |

- When updating Claude Code user-scope servers, prefer `claude mcp add-json --scope user` / `claude mcp remove --scope user` rather than hand-editing `~/.claude.json`.
- Always validate JSON syntax (`python3 -m json.tool <file>`) after editing any `mcp.json` / `.mcp.json`.

## JetBrains IDE Router-Only (Hidden) Mode

For the full routing policy and command recipes, read the agent's installed routing docs (`~/.junie/custom/docs/ide-tool-routing.md` or `~/.claude/custom/docs/ide-tool-routing.md`, plus `ide-tool-recipes.md` for native/CLion workflows).

### Setup & Verification Checklist (Once per IDE)

1. In the IDE: **Settings → Tools → MCP Server → Exposed Tools**:
   - Keep `execute_tool` **Enabled** and **Directly visible**.
   - Mark callable-on-demand tools **Enabled** + **Router-only**.
   - Disable tools you do not want callable.
   - Set **Enable router-only mode for → All agents** so non-ACP clients can use it.
2. Reconnect the agent's MCP client and verify two things:
   - The hidden tool (e.g. `get_all_open_file_paths`) is **absent** from the advertised direct tool list, while `execute_tool` is present.
   - Calling `execute_tool` succeeds with the **unprefixed** command and absolute `projectPath`:
     ```json
     {"command": "get_all_open_file_paths", "projectPath": "/absolute/path/to/workspace"}
     ```

### Calling Rules

- If a tool is advertised directly, call it directly.
- If a tool is router-only, invoke `execute_tool` on the matching workspace IDE endpoint with the unprefixed command string and exact workspace root in `projectPath`.
- Do not probe unknown commands with `--help` or fan out across multiple IDE endpoints for routine reads; fall back to standard workspace search/read tools if the router is unavailable.

## Troubleshooting

- **Server fails to start:** Verify the binary/command is on `PATH` in non-interactive shells (`which <cmd>`), check stdio vs. HTTP/SSE URL, and confirm the target IDE has the workspace open on the expected port.
- **Hidden tool returns project mismatch:** Pass the exact canonical workspace root opened in that IDE as `projectPath`.
- **Unwanted tool bloat:** Audit advertised tools across user + project configs, move non-essential IDE tools to router-only, and remove unused servers from repo-local `mcp.json`.
