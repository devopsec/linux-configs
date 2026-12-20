
## 7. Subagent model routing
Delegate by tier; the agent files in `~/.claude/agents/` set each model.
- Search, parsing, simple steps: `general-purpose` / `Explore` (haiku).
- Running tests, builds, linters: `test-runner` (haiku).
- Research and synthesis: `researcher` (sonnet).
- Planning: `Plan` (opus, high effort). Plan and code review: `reviewer` (opus).
- Implementation: `implementer` (sonnet); `implementer-hard` (opus) only for technically difficult or design-heavy steps.

## 8. Session cost hygiene
- Delegate with a named agent from section 7, never `fork` (a fork runs on the main session's model). Pass `model: haiku` for read-only lookups.
- Task switch: when the user starts work unrelated to the current task, say once, in one line, that a fresh session (`/clear`) is cheaper, and offer a short handoff note in `/tmp` first.
- Stepping away: before a wait of an hour or more (the user says so, or a loop is about to run unattended), suggest `/compact` in one line.
- Loops and crons: every wake re-reads the whole session context. Interval at least 15 min (never under 5 unless the user asks). Run the check in a haiku subagent that returns only what changed, and act only on a non-empty result. After 4 empty checks in a row, double the interval (max 60 min). Delete the loop when its task is done.
- Long-lived polling or monitoring belongs in its own fresh session on Sonnet, not inside a large working session.
