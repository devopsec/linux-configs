# IDE tool recipes

Load only the recipe for the task at hand. These are provider hints, not guarantees: verify the project is open in the selected endpoint and use the endpoint's `execute_tool` with the absolute workspace root in `projectPath`.

## Native compiler configuration (CLion)

To inspect the effective compiler, switches, defines, or include paths for a C/C++ file, route this command through a CLion endpoint:

```text
get_compiler_info --filePath src/example.cpp
```

Replace the example with an existing project-relative source or header path. If CLion is not enabled for the repository, the workspace is not open in it, or this command is unavailable, inspect the build's `compile_commands.json` when present. Otherwise use the project's build-system configuration or verbose compile output to find the corresponding compiler flags; don't enable another IDE just to obtain them.