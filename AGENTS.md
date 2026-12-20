# AGENTS.md — `linux-configs`

Repo-local guidance for `/home/anon/Projects/linux-configs`. Global session rules (`~/.junie/AGENTS.md` / `~/.claude/CLAUDE.md`) still apply.

## Repository Layout

- `install.sh` + `installer-libs/` — root installer entrypoint and shared CLI/logging helpers (`common.sh`, `cli.sh`). Family sub-installers live in `fonts/`, `vim/`, `neovim/`, `scm-auth/`, `shell/`, and `python/`, and each can run standalone via `<family>/install.sh` or in registered order via `./install.sh`.
- `resources/agent-configs/` — canonical shared agent assets (`skills/`, `commands/`, `custom/{bin,docs,scripts}/`). Both `junie-cli/config/` and `claude-code/config/` symlink into this tree.
- `junie-cli/` & `claude-code/` — per-agent config overlays (`AGENTS.md`, `CLAUDE.*.md`, `settings.json`, `mcp/mcp.json`, `agents/`) and sync scripts (`junie-cli/sync.sh`, `claude-code/sync.sh`).

## Installer & Environment Invariants

1. **Dynamic family installers:** Do not hardcode editor-specific flags or assumptions into root `install.sh` or `installer-libs/cli.sh` that break non-editor families (`fonts`, `python`, `shell`, `scm-auth`). Keep family order (`fonts` before editors) intact and validate Bash edits with `shellcheck`.
2. **Vim / Neovim & `nvim-treesitter`:**
   - On machines where `vim` resolves to Neovim, `~/.vim` and `~/.vim/after` must stay on `runtimepath` before `vim-plug` runs.
   - `nvim-treesitter` parsers should be built during install, ignoring untrusted `mise` configs in cache directories, and installer checks must fail loudly on `] error:` parser build errors.
   - Preserve `vimpager`/`nvimpager` manpage and texinfo paging behavior when editing pager or statusbar themes.
3. **`uv` + `mise` Python integration:** `python/` configures `uv` (`~/.config/uv/uv.toml`, `only-system`) to use `mise`-managed Python interpreters rather than downloading standalone Pythons. Keep `mise` trust and non-login shell PATH behavior working across Ghostty/terminal shells.

## Syncing Agent Configs & MCP Definitions

- **Never hand-edit rendered files in `~/.junie` or `~/.claude` as the source of truth** when a managed equivalent exists in this repo — edit `resources/agent-configs/`, `junie-cli/config/`, or `claude-code/config/`, then sync:
  ```bash
  ./junie-cli/sync.sh -n && ./claude-code/sync.sh -n   # dry-run first
  ./junie-cli/sync.sh && ./claude-code/sync.sh         # apply
  ```
- **Sync preservation rules:**
  - `junie-cli/sync.sh` mirrors managed dirs with `--delete`, preserves `extensions/marketplaces/` and `models/inactive/`, and renders `commands/*.md` templates (`{{agent_home}}`, `{{agent}}`, `{{args}}`).
  - `claude-code/sync.sh` preserves `autoMode` in `~/.claude/settings.json`, generates `~/.claude/CLAUDE.md` from `junie-cli/config/AGENTS.md` (sections 0–5) + `CLAUDE.{security,workdir,agents}.md`, and syncs `claude-code/config/mcp/mcp.json` into `~/.claude.json` via `claude mcp`.
- **MCP config sync:** When adding user-level MCP entries from `~/.junie/mcp/mcp.json` back into the repo, keep both `junie-cli/config/mcp/mcp.json` and `claude-code/config/mcp/mcp.json` aligned (never commit API keys/secrets; keep repo-specific IDE MCP servers repo-local per skill `dev-agents-mcpConfig-manage`).

## Verification Before Finishing Changes

- Bash scripts (`install.sh`, `installer-libs/*.sh`, `*/install.sh`, `*/sync.sh`): `shellcheck <files>`
- Agent scripts:
  - `python3 resources/agent-configs/custom/scripts/histmgr/test_histmgr.py -v`
  - `python3 resources/agent-configs/custom/scripts/agentmgr/test_agentmgr.py -v`
  - `python3 resources/agent-configs/custom/scripts/handoff/test_handoff.py -v`
- Skills & commands:
  - `python3 resources/agent-configs/skills/dev-agents-skill-create/scripts/validate.py <skill-dir>`
  - `python3 resources/agent-configs/custom/scripts/agentmgr/agentmgr.py --agent junie commands lint --examples` (after syncing)
