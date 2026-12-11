# IDE tool routing

Use only IDE endpoints already enabled for this repository; server selection remains repo-local in its MCP configuration. If one IDE endpoint is enabled, use it when the workspace is open there. If several are enabled, prefer an IDE specified by the repo's local instructions; otherwise choose a workspace-matching endpoint with the capability the task needs. For ordinary reads, use one suitable endpoint rather than querying several. Ask if an IDE-specific action (such as debugging a particular session) is ambiguous.

If a tool is listed directly, call it normally. If it is router-only, call that IDE's advertised `execute_tool`: put the **unprefixed** tool name and arguments in `command`, and the absolute workspace root in `projectPath`. The command is for the IDE router, not a shell. The direct tool list is not a catalog of router-only commands, so absence from that list does not prove a command is unsupported. Don't enumerate servers or attempt discovery via `--help`; use a task-specific recipe below or in a linked reference.

The commands below are candidate recipes, not a promise that every IDE implements them. Provider notes are hints; versions, plugins, and exposure settings can differ.

| Task | Candidate read-only workflow |
| --- | --- |
| Locate a symbol | `search_symbol --q MyClass --limit 5`; replace `MyClass` with the identifier. |
| Navigate a large file | Use `get_file_structure` if the client provides it. It is not a standard PyCharm router command. Otherwise locate the declaration with symbol search (or search the file for a heading or identifier), then open just the matching range. |
| Inspect one file | `get_file_problems --filePath src/example.py`; replace the path with an existing project-relative file. |
| Inspect native compiler configuration | See [native tooling recipes](ide-tool-recipes.md) for a CLion candidate and fallback. |

Handle failures by cause: a project mismatch means choose the correct workspace endpoint; an unknown command means that operation is unavailable on that endpoint, so use another already-enabled matching IDE or the documented fallback; an argument error means correct the call. Don't switch endpoints to bypass a denial or automatically retry a mutation. Remember successful routes for this session only. If the router is unavailable, use workspace search and targeted reads or the project's linter for inspections. Don't substitute an unrelated project or enable other IDEs. Keep approvals specific to the underlying action: the same router can also edit files and run commands.

For a repo-specific IDE preference or an important IDE-only workflow, add a short local instruction rather than a global server manifest or a copy of the tool catalog. Link specialized recipes and load them only when their task arises.

## Configure and verify once per IDE

1. In **Settings → Tools → MCP Server → Exposed Tools**, keep `execute_tool` enabled and directly visible. For tools you want callable but not advertised, select **Enabled** and **Router-only**. Disable tools you don't want callable. Choose **Enable router-only mode for → All agents** to include non-ACP clients. This is an IDE setting, not an `mcp.json` change. See [JetBrains: Supported tools](https://www.jetbrains.com/help/idea/mcp-server.html#supported-tools).
2. Mark `get_all_open_file_paths` router-only, open a file in the workspace, and reconnect the client. Verify the direct tool list includes `execute_tool` but not `get_all_open_file_paths` for that IDE.
3. Call `execute_tool` with the following arguments, substituting the open workspace root. The result should include the file you opened:

   ```json
   {"command":"get_all_open_file_paths","projectPath":"/absolute/path/to/workspace"}
   ```

For a different MCP gateway, use its documented dispatcher and argument format. Apply the same two checks: the target is absent from the advertised list and its explicit call succeeds. Hiding a listing alone does not establish a callable route.