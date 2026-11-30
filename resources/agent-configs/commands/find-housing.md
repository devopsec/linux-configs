---
description: "Search rentals on Realtor.com, Craigslist and Zillow without the LLM agent — city, rent/bedroom/bathroom/square-footage/property-type filters, search area drawn on a map, free-text query, saved listings, watch for new ones"
allowPromptArgument: true
argument-hint: "--city CITY [--source realtor|craigslist|zillow|all] [--draw [NAME]|--area NAME|POINTS] [--max-rent N] [--min-bedrooms N] [--limit N] [--page N] [--property-type TYPE] [--save REF|--watch|--list-saved] [...]"
---

EXECUTE IMMEDIATELY — one shell call. No planning, repo exploration or guideline loading.

```bash
python3 {{agent_home}}/custom/scripts/find-housing/find_housing.py --format json {{args}}
```

- Bare `/find-housing` → script prints usage and exits 2 unless `city` is set in `~/.config/find_housing.cfg`. If it exits 2 (usage error, e.g. natural-language input): run `python3 {{agent_home}}/custom/scripts/find-housing/find_housing.py -h`, map the request onto real flags using the table below, echo the resolved command, run once more.
- The body already passes `--format json` (the script's direct default is `table`). The arguments are appended after it, so a user's `--format table` wins (argparse: last value wins). Pass the arguments through **unchanged** as argv. Works the same from any agent (no agent-specific state).
- Shell metacharacters in the arguments are interpreted by bash. Quote multi-word values, and avoid `&`, `;`, `|` in `--query` (e.g. write `dogs and cats` rather than `dogs & cats`).
- `--city` is required for searches unless `city` is set in `~/.config/find_housing.cfg`. Add the state to disambiguate (`--city "portland, or"`) for Realtor.com and Zillow; Craigslist maps the name to its own subdomain (unknown cities fall back to the name with spaces removed), so run ambiguous cities one source at a time.
- `--area` limits the search to a polygon instead of the whole city: the name of an area saved by `--draw`, or its corners as `"lat,lon;lat,lon;lat,lon"` (3 to 200 points; the outline must not cross itself). Realtor.com searches exactly the polygon; Zillow is asked for the map section around it and results outside the polygon are dropped (a result without a known position stays in); both ignore the city then, so the area may cross city limits. Craigslist can only search a circle (whole miles) around the polygon, so some of its results lie outside. `--city` stays required: it picks the Craigslist site and centres the `--draw` map.
- `--draw [NAME]` lets the user draw that polygon: the script serves a map page on `127.0.0.1` and opens it in the user's default browser, where they press **Draw**, drag an outline around the area and press **Search this area**. The run blocks until then, for up to 300 s: tell the user a browser tab is opening, and give the shell call a timeout of at least 330 s. Cancel in the page or no drawing in time exits 1. The area is saved as NAME (default `last`); use `--area NAME` for every follow-up run (`--save`, `--watch`, other filters) instead of drawing again. `--draw NAME` shows an area already saved under NAME for redrawing. `--draw` cannot be combined with `--area` and takes the place of a config `area`. `--list-areas` prints the saved areas (JSON: `name`, `points` as `[lat, lon]` pairs) without searching.
- `--source` picks the data sources: `realtor` (default, through HomeHarvest), `craigslist`, `zillow`, or `all`. Repeat the option or separate names with commas (`--source zillow --source craigslist`); sources are searched in the order given.
- `--limit N` caps the results of the whole run (default 1000), filled from the sources in the order given: no source is asked for more than the limit, and a later source is skipped once earlier ones reached it. `--limit 0` returns every result the sources give. JSON output carries `page` and `next_page`; when `next_page` is a number, repeat the same argv with `--page N` to get the following results (table output says so on stderr). To tell whether a next page exists, one result more than the pages asked for is fetched. With several sources and a Realtor.com `--query`, pages can overlap or skip results, because the word match runs on a sample that grows with the page; use one source or `--limit 0` there. Per source there are ceilings no limit can lift: Realtor.com 10,000 results, Craigslist one search page (about 360), Zillow one page (about 40). Any failing source fails the whole run (exit 1; with several sources the message is prefixed with the source name).
- Every source returns the same listing fields: `source`, `title`, `url`, `rent`, `bedrooms`, `bathrooms`, `sqft`, `property_type`, `location`, `body`, `saved_at`, `watch`. A value the source does not provide is `null` (Craigslist search pages give no property type and rarely a size; Zillow gives no bathroom count or size for apartment buildings). A building or community is listed by its cheapest unit that matches the filters.
- Filters are sent to each source where it supports them and re-checked locally; a listing is dropped locally only when a known value violates a filter, so listings with a `null` value stay in. `--query` is a server-side search on Craigslist and Zillow; for Realtor.com every word must appear in the title, location or description, checked on the newest results fetched (three times the results wanted, at least 200).
- `zillow` loads the search page in Playwright's Chromium, by default in new headless mode (no window). Zillow usually answers a headless browser with a "Press & Hold" bot check; the run then exits 1 at once saying so. `--headed` opens a visible window instead (needs a display, takes focus briefly) and waits up to 180 s for the user to clear a check by hand; ask the user before adding it rather than retrying blindly. Results come from the first page (about 40). `--details` adds nothing for Zillow.
- Results are cached per source and per search for 30 minutes; a cached entry also serves a search with a smaller `--limit` or an earlier `--page` (`--cache-ttl MINUTES`, `0` turns it off; `--refresh` fetches again). A stderr line says when cached results are used. `--watch` always fetches fresh results.
- `--save REF...` saves listings from this search to the saved list, each given as its number in the results or its URL. Numbers refer to the rows of the run that does the saving: repeating the same search within the cache lifetime keeps the numbering, otherwise (`--cache-ttl 0`, `--refresh`, an expired entry) pass URLs. `--list-saved` and `--unsave REF...` work on the saved list without searching and need no `--city`. Saved listings show `saved_at` (table: `saved` in `STATUS`) in later searches.
- `--watch` compares the results with earlier `--watch` runs of the same search (same city, filters and sources; `--limit`, `--page` and `--details` may differ) and sets `watch` to `new`, `changed` (rent differs) or `seen`; `--new-only` prints only new or changed ones. Entries not seen for 90 days are forgotten.
- Defaults come from `~/.config/find_housing.cfg` (optional, section `[find_housing]`). Precedence: CLI flag > config file > built-in default. The body's `--format json` overrides a config `format = table`; a user `--format table` overrides both. Use `--no-details` to override a config `details = yes`. Config values `city`/`query`/`format`/`source`/`property_type` may be quoted; inline comments need ` #`/` ;` after whitespace. A config min/max bound that conflicts with the opposite CLI bound exits 2 naming both. Config errors exit 2 with the file path and key on stderr.
- Summarize the JSON in chat (rent, beds/baths, size, type, location, URL). Bulky output → `/tmp/find-housing-*.json`.

**Intent → argv**

| User wants | argv |
|------------|------|
| rentals in city X under R | `--city X --max-rent R --format json` |
| rent between A and B | `--city X --min-rent A --max-rent B --format json` |
| at least N bedrooms | `--city X --min-bedrooms N --format json` |
| between N and M bedrooms | `--city X --min-bedrooms N --max-bedrooms M --format json` |
| studios only | `--city X --max-bedrooms 0 --format json` |
| bathroom range | `--min-bathrooms A --max-bathrooms B` (add to the above) |
| size range in square feet | `--min-sqft A --max-sqft B` (add to the above) |
| only houses / condos / … | `--property-type house` (types: `apartment`, `house`, `condo`, `townhome`, `multi_family`, `manufactured`; repeat or comma-separate) |
| free-text match (pets, parking, …) | `--query "dog friendly"` (quote multi-word text) |
| full posting text for each result | add `--details` (Craigslist: one extra request per listing) |
| more or fewer results | `--limit N` (default 1000, over all sources) |
| every result | `--limit 0` |
| the next results (`next_page` was N) | repeat the argv and add `--page N` |
| Craigslist / Zillow listings / every source | `--source craigslist` / `--source zillow` / `--source all` |
| Zillow reports a bot check | ask the user, then add `--headed` (visible browser window) |
| fresh results instead of cached ones | add `--refresh` |
| save result 2 and 5 of the last search | repeat that search's argv and add `--save 2 5` (or `--save URL`) |
| show / remove saved listings | `--list-saved` / `--unsave 1` (number from `--list-saved`, or URL) |
| what is new since last time | repeat the search with `--watch` (or `--new-only`) |
| human-readable table in chat | `--format table` |
| draw the search area on a map | `--city X --draw` (or `--draw NAME` to keep several areas) |
| search the drawn area again | `--city X --area last` (or `--area NAME`) |
| search between given coordinates | `--city X --area "lat,lon;lat,lon;lat,lon"` |
| which areas are saved | `--list-areas` |
| which sources exist | `--list-sources` (no `--city` needed, no network; JSON lists `name`, `default`, `browser`, `description`) |

**Preconditions / side effects**

- Network per run and source, unless served from the cache: `realtor` — HomeHarvest's Realtor.com requests (location lookup plus one search page); `craigslist` — one search request, plus one posting request per listing only with `--details` (as many as Craigslist results are wanted, so combine `--details` with a small `--limit`); `zillow` — one Chromium page load (headless unless `--headed`). With `--draw`, the user's browser loads Leaflet 1.9.4 from unpkg.com (integrity-checked), map tiles from tile.openstreetmap.org, and looks the city up at nominatim.openstreetmap.org.
- Files written (owner-only): cached results in `~/.cache/find_housing/` (entries older than 7 days are removed), saved listings in `~/.local/share/find_housing/saved.json` (only with `--save`/`--unsave`), watch state in `~/.local/share/find_housing/watch.json` (only with `--watch`/`--new-only`), search areas in `~/.local/share/find_housing/areas.json` (only with `--draw`). `XDG_CACHE_HOME` and `XDG_DATA_HOME` are honoured. A malformed saved or watch file is never overwritten: `--save`/`--unsave`/`--list-saved` (saved file) and `--watch`/`--new-only` (watch file) exit 1 naming it before any request is made, while a plain search only warns that saved listings are not marked. Searches with no results are not cached.
- Requires `uv` on PATH for the first run: the script's inline PEP 723 deps (aiohttp, beautifulsoup4, homeharvest, playwright) are resolved on demand when the search path runs, on Python 3.11–3.13 (uv downloads one if needed). The `zillow` source also needs Playwright's Chromium once: `uv run --with playwright==1.65.1 playwright install chromium` (the error message repeats this command when the browser is missing). `--list-saved`, `--unsave`, `--list-sources`, `--list-areas` and `--check-args` need neither uv nor the network. `--draw` needs a desktop session with a browser (without one the address is printed on stderr to open by hand).
- Exit codes: 0 success (including zero results), 2 argument error, 1 network, parse, saved/watch/area-store or dependency-resolution failure, an unknown `--area` name, or a cancelled or timed-out `--draw` (message on stderr, empty stdout). A uv dependency failure is reported as 1, never 2.

**Next steps**

- Offer to re-run with `--details` for a specific listing, to narrow with `--max-rent` / `--property-type` / `--query` or to a drawn area (`--draw`), to `--save` listings the user likes, or to repeat the search later with `--new-only`.

Examples (each line is valid argv after `/find-housing`):

```text
--city "san francisco" --max-rent 3000 --min-bedrooms 1 --format json
--city "san francisco" --max-rent 3000 --query "dog friendly" --limit 5 --format json
--city austin --min-bedrooms 2 --max-bedrooms 3 --min-bathrooms 1 --details --format json
--city denver --min-rent 1500 --max-rent 2600 --min-sqft 900 --property-type house --property-type townhome --format json
--city "new york" --limit 20 --format table
--city "new york" --limit 20 --page 2 --format table
--city "san francisco" --source craigslist --source realtor --max-rent 3000 --limit 5 --format json
--city denver --max-rent 2000 --new-only --format json
--city denver --draw --max-rent 2500 --format json
--city denver --area last --max-rent 2500 --new-only --format json
--city denver --area "39.65,-105.05;39.65,-104.85;39.8,-104.85" --format json
--list-saved --format json
```
