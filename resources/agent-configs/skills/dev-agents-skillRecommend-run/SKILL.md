---
name: "dev-agents-skillRecommend-run"
description: "Audit a project repository and its recent session history to recommend which existing global skills apply and which new repo-local or global skills, commands, or AGENTS.md instructions should be added. Use when onboarding a repo to agent tooling, identifying skill gaps, or deciding whether a workflow belongs globally or repo-locally."
---

# Repository Skill Gap & Placement Analysis

Inspect a target repository's stack, scripts, configs, and recent session history to produce an actionable, non-duplicative recommendation of global vs. repo-local agent artifacts.

## Workflow

### 1. Gather Repository Signals (Read-Only)

Inspect the target repository without broad recursive dumps:

1. **Existing agent configs:** check for `AGENTS.md`, `CLAUDE.md`, `.junie/`, `.claude/`, `.agents/`, and any existing local `skills/` or `commands/`.
2. **Stack & tooling markers:** top-level manifests (`pyproject.toml`, `Cargo.toml`, `go.mod`, `package.json`, `*.tf`, `Justfile`, `Makefile`, `mise.toml`, `Jenkinsfile`, `.github/workflows/`, `scripts/`).
3. **Recurring repo workflows (if history is available):** mine recent sessions for that project across both agents:
   ```bash
   python3 ~/.junie/custom/scripts/histmgr/histmgr.py --agent junie mine --project "<repo-name>" --mode all --no-interactive
   python3 ~/.junie/custom/scripts/histmgr/histmgr.py --agent claude mine --project "<repo-name>" --mode all --no-interactive
   ```
4. **Installed global catalog:** check what is already covered globally so you never recommend duplicates:
   ```bash
   agentmgr skills list --json
   ```

### 2. Classify Findings Into the Right Artifact Type & Scope

Apply this placement matrix strictly:

| Signal | Recommended Artifact | Scope |
|---|---|---|
| Repo layout, build/test commands, local invariants, gotchas needed on *every* task | `AGENTS.md` (+ `CLAUDE.md` pointer) | Repo-local |
| Multi-step domain workflow specific to one repo or org (custom deploy scripts, DNS zones, internal APIs) | Local skill (`.junie/skills/<name>/` + `.claude/skills/<name>/`) | Repo-local |
| Repeated explicit CLI invocation with flags/templates | Slash command (`.junie/commands/` + `.claude/commands/` or global template) | Repo-local or global |
| Reusable workflow seen across 2+ unrelated repositories | Global skill (`resources/agent-configs/skills/<name>/`) | Global (`linux-configs`) |
| Workflow already well-covered by an installed global skill | Reference existing skill (or note narrow local override only if repo deviates) | Existing global |

### 3. Present Ranked Recommendations

Output a concise decision table with:
1. **Already Covered Globally** — existing installed skills that match the repo's stack (no action needed).
2. **Recommended Repo-Local Additions** — proposed artifact (`AGENTS.md` / local skill / local command), exact target path, and concrete evidence from repo files or session clusters.
3. **Recommended Global Additions** — only workflows proven reusable beyond this single repo.
4. **Noise / Do Not Automate** — one-off tasks or test-harness sessions explicitly excluded.

Ask the user to pick which recommendations to implement and confirm each destination before creating any files.
