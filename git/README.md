# gittool

A CLI for working with a main repository and its git submodules as one
project. It keeps every submodule on a branch, makes sure nothing is pushed that
others cannot fetch, merges branches submodules first, hands merge conflicts to
an AI coding tool you can watch, and opens GitHub PRs for every submodule
branch that is not merged yet.

## Install

There is no build step. `gittool` is a sh/Python polyglot: the shell runs
`uv run --project <this dir> python gittool ...`, so uv creates and syncs
`git/.venv` from `pyproject.toml` / `uv.lock` on first use. Requirements:

- [uv](https://docs.astral.sh/uv/) (Python >= 3.12 is fetched by uv)
- `git` on PATH (fetch, push and submodule removal go through the CLI, so your
  ssh agent and credential helpers work)
- `gh`, logged in, for `create_prs` only
- optionally `claude`, `agy` or another AI CLI for conflict resolution

`./install.sh` in the dotfiles root links it to `~/.local/bin/gittool`.
`.git.sh` adds the alias `gst2` (`gittool verify_before_push .`) and loads
zsh completion from a cache in `~/.cache/gittool/completion.zsh`. The cache
is rebuilt when `gittool` or `helper/*.py` is newer than it.

A standalone binary is optional: `just build` writes `dist/gittool` with
PyInstaller, for this OS and architecture only.

## Commands

Every command takes an optional `path` to the main repo (default: current
directory). The exit code is 0 on success and 1 otherwise, so the commands
work in scripts and hooks.

### `sync`

```bash
gittool sync [path]
```

Inits and updates every submodule to the commit the main repo records. Then
each **detached** submodule is put on a branch **without moving the commit**:

- candidates are the local or remote branches whose tip is exactly HEAD;
- the branch named like the main repo's current branch wins, a single
  candidate is taken as is, and with several you are asked to pick one;
- a remote-only candidate becomes a local branch that tracks it.

A submodule that has no branch at its commit stays detached and is reported.
Submodules already on a branch are left alone.

### `verify_before_push`

```bash
gittool verify_before_push [path]     # alias: gst2
```

Fails when any submodule has uncommitted changes, when any submodule's HEAD
is not on a remote branch, or when the main repo has uncommitted changes. Run
it before pushing the main repo, so that you never publish a submodule
pointer nobody else can fetch.

### `merge`

```bash
gittool merge [path] -b <branch> [--ai TOOL | --no-ai]
# e.g. gittool merge -b origin/dev --ai claude
```

Merges `<branch>` (local or remote-tracking) into the current branch. It works
on the submodules first:

1. **Check everything first.** For each submodule whose recorded commit
   differs between HEAD and `<branch>`, the submodule must be initialised and
   clean, and it must have `<branch>`'s commit (gittool fetches when the
   commit is missing). If any check fails, the merge stops before changing
   anything and lists every problem.
2. **Update each changed submodule**, picking one of these steps:
   - **checkout**: `<branch>`'s commit already contains the submodule's
     checkout, and a branch points exactly at that commit. That branch is
     checked out; a branch named like `<branch>` is picked first.
   - **checkout + fast-forward** (detached submodule, no branch at that
     commit): a branch between HEAD and the commit is checked out and
     fast-forwarded.
   - **fast-forward**: as above, but there is no such branch either, so the
     detached HEAD moves to the commit.
   - **keep**: the submodule's branch already contains the commit.
   - **merge**: the commit is merged into the submodule's current branch. A
     detached submodule is refused at step 1, so run `sync` or check out a
     branch first.
3. **Merge the main repo**, recording the submodule commits from step 2. The
   merge commit message has a `Submodules:` section that lists what happened
   in each submodule.

File conflicts, in a submodule or in the main repo, go to the **AI loop**:

- The AI tool opens **interactively** with a prepared prompt. It runs in a
  tmux split when you are in tmux, otherwise in a new kitty, gnome-terminal or
  xterm window, otherwise in the current terminal. You watch it work and
  exit it when it is done.
- If conflicts are left after it exits, gittool asks whether to run the tool
  again or to re-check after you fixed files by hand. When none are left,
  gittool commits.
- `--ai TOOL` picks the tool. Without it, gittool asks when stdin is a
  terminal and never uses a tool otherwise. `--no-ai` turns the AI off.

**Resuming.** A submodule merge left in progress is finished first on the
next run. So after you resolve conflicts by hand and `git add` them, run the
same `gittool merge -b <branch>` again. Submodules that were already merged
past the recorded commit do not count as dirty.

### `resolve_conflicts`

```bash
gittool resolve_conflicts [path] [--ai TOOL | --no-ai]
```

Finishes a **main-repo** merge that stopped on conflicts, including one you
started with plain `git merge`. A conflicting submodule pointer is resolved
when the submodule's checkout contains both sides; otherwise you have to
merge inside the submodule and `git add` it first. Conflicted files go
through the AI loop, and then the merge is committed. You can run it again
safely.

### `create_prs`

```bash
gittool create_prs [path] [--base B] [--push] [--title T] [--draft]
                   [--repos-json F] [--no-edit] [-n] [--include-main]
```

Uses `gh` to open a PR into the default branch for each submodule whose
current branch is not merged into it yet. With `--include-main`, the main
repo is included too.

- **Default branch**: `--base`, else `origin/HEAD`, else the `.gitmodules`
  `branch`, else `main` or `master`.
- **Already merged, skipped**: the default branch contains HEAD, or a
  merged PR has exactly HEAD as its head (this covers squash merges).
- **PR already open**: reported, not opened again. Unless you pass
  `--no-edit`, wrong `<KEY>_BRANCH=` lines in its body are fixed, and a
  missing parameters block is appended.
- **Not pushed**: an error, unless you pass `--push`. A branch that has
  diverged from origin is always an error.
- **Title**: `--title`, else the commit subject when the branch has one
  commit, else the branch name.
- **Body**: the repo's PR template, or empty when there is none. Each
  `<KEY>_BRANCH=` line is set to the branch CI should build that dependency
  from. That is the dependency submodule's current branch when it has
  unmerged work on origin, and its default branch otherwise. Keys are mapped
  to submodules through `repos.json` (`branch_name_in_env` → `path`), else
  through the submodule's folder name.
- `-n` / `--dry-run` reports what it would do and changes nothing.

### `checkout_default`

```bash
gittool checkout_default [path] [--repos-json F] [-n] [--no-fetch]
```

Puts each submodule on its default branch (the `default_branch` from
`repos.json`, else the same rules as `create_prs`), but **only** when that
branch already has the code of the current revision. That means HEAD is
reachable from it, or merging HEAD into it would change nothing (squash
merges or cherry-picks). Submodules with local changes, or with work that is
not on the default branch yet, are left alone. The main repo is not
committed: the moved pointers show up in it as changes.

### `remove_submodules`

```bash
gittool remove_submodules [path] [--yes]
```

**Destructive.** Deinits, unstages and deletes every submodule, including
`.git/modules/<name>`. It asks for confirmation unless you pass `--yes`, and
refuses to run without `--yes` when not on a terminal.

### `completion`

```bash
eval "$(gittool completion zsh)"   # after compinit
```

Prints a zsh completion script generated from the argparse parser, so the
completion always matches the CLI.

## `repos.json`

`create_prs` and `checkout_default` read `buildPlugin/root/repos.json` when
it exists, or the file given with `--repos-json`:

```json
{"items": [
  {"path": "core", "default_branch": "develop", "branch_name_in_env": "CORE_BRANCH"}
]}
```

## Environment

| Variable | Effect |
|---|---|
| `LOG_LEVEL` | Console log level (default `INFO`; `DEBUG` shows details) |
| `GITTOOL_LOG_FILE` | Log file path; empty turns the file log off. Default `$XDG_STATE_HOME/gittool/gittool.log` (`~/.local/state/...`), rotated, always at DEBUG |
| `GITTOOL_AI_TOOLS` | Extra AI tool names, comma separated, each run as `<name> <prompt>`. Built-in tools: `claude`, `agy -i` |
| `GITTOOL_TERMINAL` | `tmux`, `kitty`, `gnome-terminal`, `xterm` or `inline`: where the AI tool runs |

## Development

```bash
just test                 # = uv run pytest (run inside git/)
uv run --project git pytest -k merge
uv add --project git <pkg>
```

The tests build real repos with the git CLI under `tmp_path`: bare remotes, a
recursive clone and a separate submodule checkout to publish from. See
`tests/conftest.py`. AI tools are replaced by a fake executable that runs
inline. See [AGENTS.md](AGENTS.md) for the code layout and conventions.
