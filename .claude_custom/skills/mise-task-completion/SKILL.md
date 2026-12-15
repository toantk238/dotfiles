---
name: mise-task-completion
description: How zsh Tab-completion of mise task arguments works for WhoIsIt (mise tasks + the `usage` CLI). Use when adding or renaming mise task args, when a task argument should complete to files/dirs/fixed values, or when debugging `mise run <task> <Tab>`. Other workspaces that still use Justfiles: justfile-param-completion.
---

# Typed completion for mise task arguments

mise builds completion from each task's `usage` spec. The spec comes from the
task's own declarations, so completion needs no dotfiles code (unlike `.just.sh`,
which only serves Justfile workspaces).

## Setup (once per machine)

- The `usage` CLI must be installed globally: `mise use -g usage`
  (check: `mise ls -g usage`, `command -v usage`). Without it, task names
  complete but their arguments do not.
- zsh: `eval "$(mise activate zsh)"` and mise completion loaded (`mise completion zsh`).

## Declaring args

- TOML task: `usage = '''...'''` (triple single quotes) with `arg`, `flag` lines.
- File task (`mise-tasks/<name>`): `#USAGE` comment lines after the shebang.
- The task body reads each value as `${usage_<name>}` (hyphens become `_`).

```sh
#!/usr/bin/env bash
#MISE description="Deploy the apps chart"
#USAGE arg "<env>" help="target" {
#USAGE   choices "staging" "v2"
#USAGE }
#USAGE arg "[config_file]"
#USAGE complete "config_file" type="file"
#USAGE arg "[out_dir]"
#USAGE complete "out_dir" type="dir"
```

## How a value gets completed

1. `choices "a" "b"` inside the arg block: fixed values.
2. `complete "<arg>" type="file"` / `type="dir"`: file or directory names.
3. `complete "<arg>" run="<shell command>"`: one value per output line.
4. Name suffix habits (carried over from the old skill) - name the arg by its
   type and add the matching `complete` line: `*_dir`/`*_dirs` -> dir,
   `*_apk`, `*_file`, `*_path` -> file.

## Rules

- Raw words that start with `-` go after `--`: `mise run <task> -- -h`.
- Dry run: use `-n`; in deploy_with_k3s `mise run --dry-run backup staging` was seen to fail where `-n` works.
- Renaming an arg also renames `${usage_<name>}` in the body and any `complete` line.

## Test

- Linux, zsh: `mise run <task> <Tab>` offers the choices.
- Without a terminal: `usage complete-word -f mise-tasks/<task> --shell zsh -- ""`
  prints the choices for the first arg (checked with a demo task: staging, v2).
- Task names: `mise __complete_word__ --shell zsh -- mise run ""`.
