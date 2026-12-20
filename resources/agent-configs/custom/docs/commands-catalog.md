# Global commands catalog (`~/.junie/commands/`, `~/.claude/commands/`)

User-level slash commands shared by Junie CLI and Claude Code. Project commands may also live in `.junie/commands/` or
`.claude/commands/`. `<agent>` below means `junie` or `claude`.

| Command | Script / target | Purpose |
|---------|-----------------|--------|
| **`/histmgr`** | `~/.<agent>/custom/scripts/histmgr/histmgr.py` | Session history (Junie or Claude Code): `list`, `show`, `mine`, `choose`, `delete`, `stats`, `patterns` |
| **`/agentmgr`** | `~/.<agent>/custom/scripts/agentmgr/agentmgr.py` | Agent mgmt: `status`, `docs`, `skills`, `commands` (`lint --examples`), `config`, `steer`, `sadkitti`, `test`, `mcp`, `audit` (cross-agent usage/subagent tiering); Junie-only `tune`, `workflow`, `models` |
| **`/handoff`** | `~/.<agent>/custom/scripts/handoff/handoff.py` | Cross-agent session handoffs (Junie CLI & Claude Code): `write` (live-state scaffold), `resume` (verify drift + excerpt), `list` |
| **`/sectool`** | `~/.<agent>/custom/scripts/sectools/sectool.py` | Security tools: `audit` (live GCP), `review` (IaC), `remediate`, `refactor` (non-interactive by default) |
| **`/find-housing`** | `~/.<agent>/custom/scripts/find-housing/find_housing.py` | Realtor.com (HomeHarvest), Craigslist and Zillow rental search (no LLM): `--city` (required unless in `~/.config/find_housing.cfg`), repeatable `--source`, rent/bed/bath/sqft/`--property-type` filters, search area by `--draw` (map in the browser) or `--area`, `--query`, `--details`, result cache, `--save`/`--list-saved`, `--watch`, `--format table\|json\|map`, `--source json:FILE`/`map:FILE` (filter, print or map an earlier result) |

**Direct (no agent) shims:** `~/.<agent>/custom/bin/{agentmgr,handoff,histmgr,sectool,find-housing}` (symlink onto `PATH` / `~/.local/bin` if desired). They resolve the script next to themselves, so either agent's copy works. Prefer these when you want zero-LLM latency.

**Target agent (`histmgr`, `agentmgr`):** `--agent junie|claude`, else `AGENT_TARGET`, else the agent that launched the process (Claude Code exports `CLAUDECODE`; Junie its session variables), else the only installed agent, else an interactive prompt when run standalone in a terminal; without a terminal the tools exit 2 asking for `--agent`. Inside an agent the command body already passes `--agent <that agent>`; a user `--agent` in the arguments wins. `--home PATH` overrides the selected agent's home. `sectool` and `find-housing` have no agent-specific state.

**`--check-args` (all scripts):** parse-only mode — prints the resolved argparse namespace as JSON, exits 0, touches no files/sessions/cloud and resolves no agent. `histmgr`/`agentmgr` take it as a global flag before the subcommand; `sectool --check-args <tool> [args]` forwards it to the tool. `agentmgr commands lint --examples` uses it to validate every example line in `~/.<agent>/commands/*.md`.

## Agent-agnostic command templates

The source files live in the linux-configs repo under `resources/agent-configs/commands/` and are **templates**: each agent's
`sync.sh` renders them into that agent's `commands/` dir. Use these placeholders instead of agent paths or argument syntax:

| Placeholder | Junie CLI | Claude Code |
|-------------|-----------|-------------|
| `{{agent_home}}` | `~/.junie` | `~/.claude` |
| `{{agent}}` | `junie` | `claude` |
| `{{args}}` | `$prompt` | `$ARGUMENTS` |

Keep both frontmatter keys: `allowPromptArgument: true` (Junie: optional free-form text) and `argument-hint` (Claude Code
completion hint); each agent ignores the other's key. Never write a literal dollar placeholder in a template — Junie
treats every `$name` other than `$prompt` as a **required** named argument.

## How Junie custom-command arguments work

Junie is **not** shell argv parsing and **not** Claude Code `$ARGUMENTS` (Claude Code substitutes `$ARGUMENTS` and `$1`…`$9`, all optional, and appends the text when neither appears). The `{{args}}` template placeholder renders to the right form for each agent.

| Mechanism | Frontmatter / body | Invocation | When it runs |
|-----------|-------------------|------------|--------------|
| Required named arg | Dollar-sign placeholder in body (e.g. `$file`) | `/explain file=src/main.kt` | Only after **all** named args are provided; Tab hints missing names |
| Optional free-form text | `allowPromptArgument: true` + optional `$prompt` in body | `/histmgr` or `/histmgr list --limit 10` | Bare command runs immediately; trailing text fills `$prompt` (or is appended as `User Input: ...` if `$prompt` is omitted) |
| Catch-all `ARGUMENTS` placeholder | **Do not use** | Tab shows `ARGUMENTS=` | Blocks bare run — this was the bug in early global commands |

### Fast CLI-wrapper pattern (recommended)

Keep the command body **small** (<~50 lines) and wire `{{args}}` straight into the script so the agent does one bash call on the happy path. Body shape (see `resources/agent-configs/commands/histmgr.md` as the reference):

- Frontmatter: `description` + `allowPromptArgument: true`
- Body line: `EXECUTE IMMEDIATELY — one shell call.`
- Body bash: `python3 {{agent_home}}/custom/scripts/<name>/<name>.py {{args}}` (add `--agent {{agent}}` when the script manages agent state)
- **Recovery rule:** only if the script exits 2 (argparse usage error, e.g. natural-language input) the agent runs `<script> <subcmd> -h`, maps the request onto real flags, echoes the resolved command and runs once more; destructive flags (`--yes`, `--write`, `--apply`) are never guessed.
- **Intent → argv** table (≤8 rows) so natural-language requests map onto real flags.
- **Preconditions / side effects** (cwd, credentials, files written) and **Next steps** (what to offer after the run).
- Trailing ```` ```text ```` block: one valid argv line per example — the **first** such block is what `agentmgr commands lint --examples` validates.

Rules:

1. YAML: `description` + `allowPromptArgument: true`.
2. Template bodies use **`{{args}}` only** for arguments (rendered to `$prompt` / `$ARGUMENTS`). Do **not** add `$HOME`, `$ARGS`, `$file`, etc. — in Junie every other `$name` becomes a **required** `name=value` arg and blocks bare `/cmd`.
3. Use `{{agent_home}}/...` for paths, never `~/.junie/...`, `~/.claude/...` or `$HOME/...`, inside command templates.
4. Script itself must default when argv is empty (bare `/cmd` → empty arguments).
5. For true zero-LLM runs, use the shim: `~/.<agent>/custom/bin/agentmgr status` (or on `PATH`).

**Authoring checklist for CLI-style commands**

1. Frontmatter: `description` + `allowPromptArgument: true`.
2. Body: **only** `{{args}}` as the argument placeholder (or none — trailing text becomes `User Input:` in Junie and is appended in Claude Code).
3. Document a **default** action for bare `/name` (implemented in the Python CLI).
4. Body contains the intent → argv table, preconditions/side effects, the exit-2 recovery rule and next-step hints.
5. Script supports `--check-args` (parse, print JSON namespace, exit 0, no side effects) and every example line passes `agentmgr commands lint --examples` (`failures: 0`).
6. Put non-trivial logic in `resources/agent-configs/custom/scripts/<name>/` (installed as `~/.<agent>/custom/scripts/<name>/`); mutating actions are non-interactive and need an explicit flag (`--yes`, `--write`, `--apply`), with `--dry-run` preview.
7. Add an optional `custom/bin/<name>` shim (link onto `PATH`) for direct execution; agent-aware tools must accept `--agent` and use `agent_target.resolve_agent`.

## `/histmgr`

**Command file:** `~/.<agent>/commands/histmgr.md` (template: `resources/agent-configs/commands/histmgr.md`)  
**Frontmatter:** `allowPromptArgument: true` + `argument-hint`; body `{{args}}`  
**Default (bare `/histmgr` or `histmgr`):** `mine --limit 20 --no-interactive`

```bash
python3 ~/.<agent>/custom/scripts/histmgr/histmgr.py <subcommand> [options]
# or: histmgr <subcommand> [options]
```

| Subcommand | Role |
|------------|------|
| `list` | Filter sessions (`--project`, `--query`, `--since`, `--until`, `--tag`, `--status`, `--min-kb`, `--limit`) |
| `show` | Metadata + optional transcript (`--transcript`, `--max-chars`) |
| `mine` | Rank reusable skill/command candidates; `--exclude-existing`, `--min-hits`, `--tag`, `--guidance`, `--no-interactive` |
| `choose` | Select candidates (`--ids`, `--as skill|command`, `--write`, `--guidance`) |
| `delete` | Remove sessions; always prefer `--dry-run` first; live session protected unless `--force-current` |
| `stats` | Project + pattern histograms (`--tag` supported) |
| `patterns` | Dump built-in mine regex rules |
| `--check-args` (global) | Parse-only; prints namespace JSON, no session access |

**Side effects:** only `delete` writes — Junie: session dirs + `index.jsonl` rows; Claude Code: `<id>.jsonl`, its `<id>/` sidecar, `file-history/<id>`, `session-env/<id>` (project `memory/` untouched). Typical flow: `mine --exclude-existing` → `choose --ids … --as skill|command --write /tmp/….json` → author the artifact.

**Examples**

```text
/histmgr
/histmgr list --project linux-configs --limit 30
histmgr --agent claude list -n 10
histmgr mine --tag kamailio --exclude-existing
/histmgr delete --dry-run --until 2025-01-01
histmgr --check-args list -p x -n 5
```

## `/agentmgr`

**Command file:** `~/.<agent>/commands/agentmgr.md` (template: `resources/agent-configs/commands/agentmgr.md`)  
**Frontmatter:** `allowPromptArgument: true` + `argument-hint`; body `{{args}}`  
**Default (bare `/agentmgr` or `agentmgr`):** `status`

```bash
python3 ~/.<agent>/custom/scripts/agentmgr/agentmgr.py <subcommand> [options]
# or: agentmgr <subcommand> [options]
```

| Subcommand | Role |
|------------|------|
| `status` / `paths` / `inventory` | Agent home overview, resolved paths, docs/skills/commands/models/mcp inventory |
| `docs` | Pretty-print agent docs (`show|list|tree|index`; formats `pretty|toc|outline|raw`) |
| `skills` | `list` / `show` / `validate` (wraps `validate.py`) |
| `commands` | `list` / `show` / `lint` custom slash commands (arg UX); `lint --examples` runs every ```` ```text ```` example through `<script> --check-args` and fails on drift |
| `config` | `show` / `get` / `set` for `config.json` + `settings.json` (Claude Code: `settings.json` only; set is dry-run unless `--write`) |
| `tune` | Junie only: tuning snapshot, recommendations, `effort`, convenience `set` |
| `steer` | Decision-routing templates, scan existing SAD KITTI blocks, scaffold steering docs |
| `workflow` | Junie only: audit session `events.jsonl` (tokens, tools, guideline interlock; `--mermaid`) |
| `sadkitti` | `scan` / `lint` / `graph` (text, mermaid, plantuml, optional png/svg/pandoc) |
| `test` | Combined sadkitti lint + skill sanity + optional workflow audit |
| `mcp` / `models` | List MCP servers (Claude Code: `~/.claude.json`, env/header values redacted) / Junie model configs |
| `--check-args` (global) | Parse-only; prints namespace JSON, no filesystem access |

**Examples**

```text
/agentmgr
/agentmgr docs show agents --format toc
agentmgr skills validate dev-project-todo-implement
/agentmgr workflow audit latest --mermaid
/agentmgr commands lint --examples
```

Migrated workflow test tools live under `~/.<agent>/custom/scripts/agentmgr/lib/`.

## `/sectool`

**Command file:** `~/.<agent>/commands/sectool.md` (template: `resources/agent-configs/commands/sectool.md`)  
**Frontmatter:** `allowPromptArgument: true` + `argument-hint`; body `{{args}}`  
**Default (bare `/sectool` or `sectool`):** list tools + usage; bare tool name (`sectool review`) → that tool's `--help`

```bash
python3 ~/.<agent>/custom/scripts/sectools/sectool.py [--check-args] <tool> [args]
# or: sectool <tool> [args]
```

**Preconditions:** run from the **IaC repo root** — `review` scans `./platforms/**/*.tf` (no path argument exists); `review`/`audit` write `.audits/<id>/gcp-<subsystem>.json` into cwd. `audit` runs `gcloud` against the active project: needs `gcloud auth` and **explicit user OK** before running (credentials rule in `general-guidelines.md`). `review` is offline.

| Tool | Flags | Notes |
|------|-------|-------|
| `audit` | `-p gcp` `-s iam compute network storage functions databases analytics` `-i AUDIT_ID` | Live GCP scan; findings `fail`/`pass` with `remediation` commands |
| `review` | same `-p` / `-s` / `-i` | Static IaC scan of `platforms/`; same JSON schema as `audit` |
| `remediate` | `[AUDIT_ID] -l --apply ID... --skip ID... --skip-all --dry-run` | Live-system follow-up to `audit` |
| `refactor` | same as `remediate` | IaC follow-up to `review`/`audit` (adds file location) |

**Non-interactive contract (`remediate`/`refactor`):** `--help` always works (no `.audits/` needed). Without a TTY (Junie) and without action flags the tool **lists** pending finding IDs read-only and exits 0. Status is only changed by `--apply ID...` (then the agent performs the listed fix), `--skip ID...` or `--skip-all`; `--dry-run` previews; unknown ID → exit 1, nothing written. The interactive `[a]pply/[s]kip/[d]iscuss` loop only runs on a real terminal. `AUDIT_ID` defaults to the newest audit when the script is called directly; via the dispatcher pass it explicitly (bare tool name shows help).

**Examples**

```text
/sectool
/sectool review -s iam network
sectool refactor -l
/sectool refactor 20260101-000000-review
/sectool remediate 20260101-000000-audit --dry-run --skip gcp-iam-001
sectool --check-args review -s iam
```

**Agent duties:** narrow scope (`-s`); redact secrets; ask before `audit` and before any `--apply`; summarize by severity; bulky output under `/tmp/sectool-*.log`.

## `/find-housing`

**Command file:** `~/.<agent>/commands/find-housing.md` (template: `resources/agent-configs/commands/find-housing.md`)  
**Frontmatter:** `allowPromptArgument: true` + `argument-hint`; body `{{args}}`  
**Default (bare `/find-housing`):** usage on stderr, exit 2 (`--city` is required unless set in the config file). The command body passes `--format json` before the arguments, so a user `--format table` overrides it (last value wins); direct CLI default is `table`.

```bash
python3 ~/.<agent>/custom/scripts/find-housing/find_housing.py --format json <args>
```

| Option | Role |
|--------|------|
| `--city` (required for searches unless `city` is in the config) | Free-form city; Realtor.com (HomeHarvest) and Zillow resolve it themselves, Craigslist maps it to a subdomain (unknown cities fall back to the name without spaces) |
| `--area NAME\|POINTS` | Search inside a polygon instead of the whole city: the name of an area saved by `--draw`, or `"lat,lon;lat,lon;lat,lon[;...]"` (3 to 200 points, rounded to 5 decimals; a crossing, touching or empty outline exits 2). An unknown name exits 1 before any request. `--city` stays required (Craigslist site, map centre) |
| `--draw [NAME]` | Serves `draw_area.html` on a random `127.0.0.1` port under a one-time token path, opens it in the default browser and waits up to 300 s for the outline drawn there (freehand drag; **Search this area** submits, **Cancel** aborts). The polygon is validated by the script, saved as NAME (default `last`) and searched. An area already saved as NAME is shown for redrawing. Cancel or timeout exits 1; not combinable with `--area`; replaces a config `area` |
| `--list-areas` | Prints the saved areas (table: name, point count, bounding box; JSON: `name`, `points`), no search, no `--city`, no network |
| `--source SOURCE` | Where the listings come from, repeatable, in the order given; a value given on the command line replaces the default and the config value. Sites: `realtor` (default, through HomeHarvest), `craigslist`, `zillow`, `all`, optionally prefixed `s:`, `svc:` or `site:`. Listing files: `json:FILE` (`j:FILE`, or a bare path ending in `.json`), written by `--format json` or exported from a map page; `map:FILE` (`m:FILE`, or a bare path ending in `.html`/`.htm`), a page written by `--format map`, whose embedded data is read. One value per option (no comma lists; the config key `source` takes a comma-separated list). The sites are searched together where the first of them stands; any failing site fails the run (exit 1; with several sites the message is prefixed with the site). Listings from files pass the rent, bedroom, bathroom, size, property type and `--query` filters (a listing lacking a value passes, as on the sites), then `--limit`/`--page` apply to all listings together; with a file among the sources a listing found twice (same URL) is kept once, the first time. Files only: no `--city`, no `uv`, no network. `--watch`/`--new-only` need sites only; `--draw` needs a site. `--area` and file listings: `--format map` drops nothing and puts the polygon into the page data (`area`), where it is applied like an area drawn with the Draw tool (chip, **Remove drawn area**, **Clear filters**); the other formats drop a listing whose stored `place` lies outside the polygon and keep one without a `place` (stderr counts them). Unknown keys in a file are ignored; per listing the script keeps `fit` (the map shows `area` and `flags`, `zip` is a geocoding fallback), `review` (`status` included/excluded, `rating` 1-5, `notes`, `updated`) and `place` (`lat`, `lon`, `approximate`, `label`: used as the map position instead of geocoding), and `--format json` writes them out again. An unreadable file or a listing with a wrongly typed field exits 1 |
| `--min/max-rent`, `--min/max-bedrooms`, `--min/max-bathrooms`, `--min/max-sqft` | Numeric filters; 0 means no filter, except `--max-bedrooms 0`, which lists studios only; min above max exits 2 |
| `--property-type` | `apartment`, `house`, `condo`, `townhome`, `multi_family`, `manufactured`; repeatable and/or comma-separated (`multi-family` is accepted) |
| `--query` | Free-text search; server-side on Craigslist and Zillow, for `realtor` matched locally (every word in title, location or description) against the newest results fetched (three times the results wanted, at least 200) |
| `--limit N` | Cap on the results of the whole run, default 1000; `0` returns everything. Sources are filled in the order given: none is asked for more than the results wanted (plus one, which tells whether a next page exists) and later sources are skipped once earlier ones delivered them. Source ceilings: Realtor.com 10,000, Craigslist one search page, Zillow one page |
| `--page N` | Prints results `(N-1)*limit+1` to `N*limit` of the same search (default 1); needs a limit above 0. The run fetches the first `N*limit+1` results and cuts the page out, so pages stay consistent with local filtering |
| `--details` / `--no-details` | Adds each posting body (Craigslist: one request per Craigslist result wanted, so use a small `--limit`; Realtor.com: no extra request; Zillow: no body); `--no-details` overrides a config `details = yes` |
| `--headed` / `--no-headed` | `zillow` runs in Playwright's Chromium (needs `uv run --with playwright==1.65.1 playwright install chromium` once); default is Chromium's new headless mode (no window), which Zillow usually refuses with a bot check (exit 1 at once); `--headed` opens a visible window and waits up to 180 s so the check can be cleared by hand |
| `--cache-ttl MINUTES`, `--refresh` | Results are cached per source and identical search (default 30 minutes, `0` disables); `--refresh` ignores the cached entry and stores the fresh one |
| `--save REF...` | Saves listings of this search, each given as its result number (as printed by the run that saves; stable while the search is served from the cache) or URL; unknown references exit 1 and save nothing |
| `--list-saved`, `--unsave REF...` | Print the saved listings / remove some (number from `--list-saved` or URL); no search, no `--city`, no network |
| `--watch`, `--new-only` | Flag each listing as `new`, `changed` (rent differs) or `seen` against earlier `--watch` runs of the same search; `--new-only` prints only new or changed ones; both always fetch fresh results |
| `--format table\|json` | Output; JSON is `{city, page, next_page, count, listings[]}` with `next_page` `null` on the last page (`{count, listings[]}` for the saved list); the table prints a next-page hint on stderr |
| `--format map`, `--rent-bands RENT[,RENT...]` | Without `--output`: serves the page on `http://127.0.0.1:<free port>/<random token>/` (the address is on stderr; other paths answer 404), opens it in the default browser like `--draw` and blocks until Ctrl+C, then exits 0; stdout stays empty. With `--output FILE` (or `-`): writes the page instead and returns. The page is one standalone HTML page built from `map_view.html`: one pin per building (listings at the same position share a pin and a popup), coloured by the cheapest rent at the pin in up to six bands (`--rent-bands`, 1 to 5 upper limits; default: the quartiles of the rents, rounded to $50), a side menu and map tools (see Map page below). Addresses are geocoded at nominatim.openstreetmap.org (see Geocoding below); stderr reports `mapped N listing(s) exactly and N approximately on N pin(s); N not mapped` |
| `--output FILE` | Writes what any action prints (results in any format, `--list-saved`, `--unsave`, `--list-sources`, `--list-areas`, `--check-args`) to FILE instead of stdout (stderr names the file); `-` is stdout; an unwritable path exits 1 |
| `--list-sources` | Prints the available sources (`name`, `default`, `browser`, `description`; table or JSON per `--format`), exit 0, no network, no `--city` needed |
| `--check-args` | Parse-only; prints the fully merged namespace JSON (CLI + config + defaults), exit 0, no network |

**Data model:** every source receives the same `SearchCriteria` and returns the same `Listing` record: `source`, `title`, `url`, `rent`, `bedrooms`, `bathrooms`, `sqft`, `property_type`, `location`, `body`, `saved_at`, `watch`. Values a source does not provide are `null`. The same record is used in the JSON output, the cache and the saved list; the table has one fixed column set (`# SOURCE RENT BR BA SQFT TYPE STATUS LOCATION TITLE URL`). Filters are sent to each source where it supports them (Craigslist: all; Realtor.com: all but `--query`; Zillow: all but `--max-bathrooms`) and re-checked locally for Realtor.com and Zillow, where a listing is dropped only when a known value violates a filter and a building or community is listed by its cheapest matching unit. A search area (`SearchCriteria.area`, `(latitude, longitude)` corners) is sent to Realtor.com as a GeoJSON `boundary` in place of the location lookup (HomeHarvest has no argument for it, so the script swaps in a scraper subclass that rewrites the `GetHomeSearch` query and fails loudly if that query changes or Realtor.com rejects the polygon), to Zillow as `mapBounds` of the bounding box without the city slug, and to Craigslist as `lat`/`lon`/`search_distance` of the covering circle; Realtor.com and Zillow results with a known position outside the polygon are dropped locally, Craigslist search pages carry no position.

**Map page (`--format map`):** no zoom buttons (scroll wheel, pinch, keyboard). *Side menu*: a fixed heading (title, collapse button) and below it the scroll area: a stack of raised cards that move as whole units, without a scrollbar, and snap to their tops; each card folds at its title; the listings card takes the room the other cards leave (all of the scroll area when that is under 320 px) and scrolls its own list; the menu width is dragged at its right edge (double-click resets, arrow keys on the focused edge; kept in localStorage). Cards: *summary* (shown of total, median rent, size and rent per sqft with their ranges, counts per bedroom number, type and source, marks, positions); *filters* (a removable chip per filter in use with the number of listings it hides and **Clear all**; ranges for rent, size, bedrooms and bathrooms; text search over title, place, description and notes; rating; the view Open/Shortlist/Undecided/Dismissed with counts; property type; source; saved only; exact position only; **Keep unknowns**: a listing that lacks the value a filter looks at is hidden unless this is on); *legend* (rent colours with counts, each row a toggle); *listings* (the shown listings sorted by rent, size, rent per sqft, bedrooms, rating or title, 60 at a time, in as many columns as the menu width allows). *Marks*: a listing is undecided, on the shortlist or dismissed (stored as `status` null, `included`, `excluded`; CSV exports say `shortlisted`/`dismissed`), set by **Shortlist**/**Dismiss** on a listing (press again to undo) or for a selection; dismissed listings leave the default view Open. Per listing also 1-5 stars and notes. *Map toolbars*: top left the tools Move, Select (click a pin or drag a box: the new selection replaces the old one, with Shift held it is added, and a Shift-click takes a pin out again), Area (drag around an area, only listings inside stay; the tool stays on and the next stroke replaces the area) and fit-to-shown (keys H/S/D/F, Esc); top right, icons only, the file actions import (takes marks, ratings and notes from an exported JSON file for listings of this map, the newer review stays), export JSON (loadable with `--source`, keeps `fit`, `review`, `place`), export CSV and save to `saved.json` (served page only), each working on the selection, else on the listings shown, and last the settings button (see Settings); at the bottom, only while the Select tool, a selection, the Area tool or a drawn area is there, select all shown, shortlist, dismiss or undecide the selection, clear it, remove the area. *Pins and listings*: clicking a pin with the Move tool opens its popup, folds the other cards, opens the listings card and puts the pin's first listing at the top of its list; a hovered pin and its listings (and a hovered listing and its pin) get a highlighted border, selected listings a magenta one, and while pins are selected the other pins and listings fade. *Settings* (kept in localStorage `find-housing-settings`): pin click shows the listing in the menu, pin click opens a popup, hover highlight, fading while selecting, snapping of the menu; all on by default. When the script serves the page (no `--output`), marks, ratings and notes are stored at once in `~/.local/share/find_housing/reviews.json` by listing URL (POST `<token>/review`) and shown on every later map (the newer of the stored review and the one in a source file wins), saving goes to `saved.json` (POST `<token>/save`), and a reloaded page asks GET `<token>/state` for what changed; requests are limited to 64 KiB and to the listings of that map. A written page (`--output`) keeps reviews in the browser's localStorage only and cannot save; export from it instead. The page's content security policy allows `connect-src 'self'` for these requests.

**Geocoding (`--format map`):** each listing is looked up by, in turn, the street address in its title (unit, second house number and trailing text dropped), the address in a Realtor.com style URL (`.../<street>_<city>_<ST>_<zip>_...`), the first street address written out in its description, and its title as a community name; the first answer that is a building wins. A street address with a direction ("888 N Logan St") that gets no building is asked for again without the direction, and that answer counts only when it is a building in the listing's ZIP code. Otherwise the listing is pinned approximately (dashed pin, noted in the popup) at the first street-level answer, else at the centre of its ZIP code (from the URL or `fit.zip`), else of its town; with no answer at all it is listed as not mapped. Requests go to `https://nominatim.openstreetmap.org/search` with User-Agent `find-housing/1.0`, at most one per 1.1 s, each distinct query once; answers, including "not found", are kept in `~/.cache/find_housing/geocode.json` (keyed by the lower-cased query; never pruned, delete the file to look everything up again). A failed request is not cached and leaves that query unanswered for the run; after three failures in a row the run stops asking and maps from the cache only. The written page loads Leaflet 1.9.4 from unpkg.com (integrity-checked) and tiles from tile.openstreetmap.org when opened. That server answers 403 to requests without a Referer, which a page opened from a file never sends, so the page must be served over HTTP (`python3 -m http.server --bind 127.0.0.1 8000` in its folder; it sends only its origin as Referer); opened as a file it draws the pins without tiles and shows that instruction; everything else is inline, under a content security policy that allows no other source.

**Files:** cache `~/.cache/find_housing/<source>-<digest>.json` (entries older than 7 days are pruned); saved listings `~/.local/share/find_housing/saved.json`; listing reviews `~/.local/share/find_housing/reviews.json` (written by a served map); watch state `~/.local/share/find_housing/watch.json` (entries not seen for 90 days are dropped); search areas `~/.local/share/find_housing/areas.json` (`--draw` adds or replaces one; a malformed file is never overwritten and fails `--draw`, `--area NAME` and `--list-areas` with exit 1). `XDG_CACHE_HOME` / `XDG_DATA_HOME` are honoured; files are owner-only. An unreadable cache entry is ignored with a warning, and searches with no results are not cached. A malformed saved or watch file is never overwritten: the options that update it (`--save`/`--unsave`/`--list-saved`, `--watch`/`--new-only`) exit 1 naming it before any request is made; a plain search only warns that saved listings are not marked. Updates of both files are serialised with a lock file, so parallel runs do not lose each other's changes. The cache key leaves the limit out: an entry records the limit it was fetched with and serves any search wanting no more than that. Cache and watch keys ignore the case and spacing of the city and the order of property types; they include the area's points, so a named and an inline area with the same corners share a key, and a search without an area keeps the key it had before areas existed.

**Config file (optional):** `~/.config/find_housing.cfg`, one section `[find_housing]`. Keys mirror the CLI flags: `city`, `min_rent`, `max_rent`, `min_bedrooms`, `max_bedrooms`, `min_bathrooms`, `max_bathrooms`, `min_sqft`, `max_sqft`, `property_type`, `query`, `limit`, `details`, `format`, `source`, `headed`, `cache_ttl`, `area` (a saved name or `lat,lon;lat,lon;...` without spaces before a `;`). Precedence: CLI flag > config file > built-in default (`limit` 1000, `format` table, `details` no, `source` realtor, `headed` no, `cache_ttl` 30). A missing file behaves as before. `query =` (empty) means no query; an empty `source =` or `property_type =` is an error. Values are not interpolated (`%` is literal). `city`, `query`, `format`, `source`, `property_type` and `area` may be wrapped in one matching pair of single or double quotes (removed); an unmatched quote stays literal. Inline comments start at ` #` or ` ;` (whitespace required before the marker), so `city = boston # home` means `boston`; other punctuation such as `query = dog & cat` is kept as-is. Cross-source rule: a CLI flag replaces the config value for the same key only (a CLI `--source`/`--property-type` replaces the whole config list); if a config `min_*`/`max_*` then conflicts with the opposite CLI bound (config `min_bedrooms = 3` plus `--max-bedrooms 2`), exit 2 with a message naming the config path/value and the CLI flag/value; nothing is dropped silently. Booleans accept yes/no, on/off, true/false, 1/0.

```ini
[find_housing]
city = san francisco
min_rent = 1500
max_rent = 3000
min_bedrooms = 1
max_bedrooms = 3
min_bathrooms = 1
max_bathrooms = 2.5
min_sqft = 600
property_type = apartment, condo
query = dog friendly
limit = 50
details = no
format = table
source = realtor, craigslist
cache_ttl = 30
```

Unknown sections or keys, duplicate keys, bad numbers, negative values, min greater than max, or an invalid `format`/`details`/`headed`/`city`/`source`/`property_type`/`area` exit 2 with the file path and key on stderr (no traceback, no network). Unreadable paths (for example a directory) also exit 2. Lint `--examples` runs with the real `~/.config` file, so a broken config or a config min above an example's `--max-*` value will make lint fail.

**Dependencies:** PEP 723 inline (aiohttp, beautifulsoup4, homeharvest, playwright), `requires-python >=3.11,<3.14` because aiohttp 3.12 and pandas 2.3 (a HomeHarvest dependency) have no wheels for newer interpreters; uv downloads a matching Python when needed. The script re-runs itself under `uv run --quiet` (via `subprocess`, one level only, guarded by `FIND_HOUSING_UV_REEXEC`) on the search path when those are missing, so plain `python3` works for `--check-args`, `--list-sources`, `--list-areas`, `--list-saved`, `--unsave` and usage errors. The `--draw` page uses only the standard library on the script side; in the browser it loads Leaflet 1.9.4 from unpkg.com with subresource integrity, OpenStreetMap tiles and the Nominatim place search, under a nonce-based Content-Security-Policy. homeharvest and playwright are imported only when their source is searched. uv's stdout/stderr pass through; if uv exits 2 the script reports the failure and exits 1.

**Exit codes:** 0 success (incl. zero results), 2 argument error, 1 network, parse, saved/watch/area-store or dependency-resolution failure, unknown `--area` name, or cancelled/timed-out `--draw` (stderr message, empty stdout). A uv dependency failure is reported as 1, never 2.

**Examples**

```text
--city "san francisco" --max-rent 3000 --min-bedrooms 1 --format json
--city austin --min-bedrooms 2 --max-bedrooms 3 --min-bathrooms 1 --details --format json
--city denver --min-rent 1500 --max-rent 2600 --min-sqft 900 --property-type house --source realtor --source craigslist --format json
--city denver --draw --max-rent 2500 --format json
--city denver --area last --max-rent 2000 --new-only --format json
--list-saved --format table
```

## Authoring new commands

1. Add the template `resources/agent-configs/commands/<name>.md` (linux-configs repo) with YAML frontmatter:
   - `description` (required)
   - `allowPromptArgument: true` when trailing text should be optional (recommended for script wrappers)
   - `argument-hint` for Claude Code's completion hint
2. Prompt body: **EXECUTE IMMEDIATELY** + one bash line with `{{args}}` only; default bare behavior in the script; intent table, preconditions, exit-2 recovery rule, next steps, ```` ```text ```` examples (see "Fast CLI-wrapper pattern").
3. Put non-trivial logic in `resources/agent-configs/custom/scripts/<name>/` (Python/Bash); implement `--check-args`.
4. Optional: wrapper in `resources/agent-configs/custom/bin/<name>` (link onto `PATH`) for direct runs.
4a. Run `junie-cli/sync.sh` and `claude-code/sync.sh` to render and install it for both agents.
5. Document the command in this catalog.
6. Prefer idempotent, non-interactive CLIs (`--yes`, `--dry-run`); never mutate on EOF/no-TTY.
7. Run `agentmgr commands lint --examples` → `failures: 0`.
8. After editing commands, start a **new agent session** (Junie: or re-open `/commands`) so the CLI reloads definitions.

### Agent-session PATH (custom/bin shims)

`~/.<agent>/custom/bin` is **not** added to global login PATH by default. For shim access inside one agent only:

1. **Launch wrapper (process-wide PATH):** a `junie()` / `claude()` function in `~/.profile` (and/or `~/.bashrc` / `~/.zshrc`) that prepends that agent's `custom/bin` only for its process tree via `PATH=… command junie` (or an absolute binary path). Avoid `export PATH=…/custom/bin` unless you want shims in every shell — run standalone, `histmgr`/`agentmgr` then ask which agent to target.
2. **One-shot:** `PATH="$HOME/.junie/custom/bin:$PATH" junie` or `PATH="$HOME/.claude/custom/bin:$PATH" claude`

