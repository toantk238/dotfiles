# AGENTS.md — gittool

Guidance for AI coding agents working in `git/`. For what the commands do
from the user's side, read [README.md](README.md) first.

## Layout

```
gittool               entry point: sh/python polyglot, argparse CLI, dispatch to BigRepo
helper/
  __init__.py         exports BigRepo, NotARepository, logger
  big_repo.py         BigRepo: main repo + submodules; one public method per command
  repo.py             GitRepo: wrapper over one pygit2.Repository (main repo or a submodule)
  utils.py            branch/status helpers, Chooser type + console_chooser
  ai.py               AI tool registry, conflict prompt, terminal launcher
  github.py           `gh` CLI wrapper (find/create/edit PRs, PR template lookup)
  completion.py       zsh completion generated from the argparse parser
  log.py              coloured console logger + rotating file log
tests/                pytest; real git repos under tmp_path (conftest.py)
pyproject.toml/uv.lock  deps (pygit2; pytest in the dev group)
Justfile              test / build (optional PyInstaller binary) / clean
```

## How it fits together

- `gittool:main()` parses the args, builds `BigRepo(path, ai=...)`, and calls
  one method. **Every action returns a bool, and that bool becomes the exit
  code.** `ValueError`, `RuntimeError` and `pygit2.GitError` are logged and
  turned into exit 1. Raise one of these for user errors; do not call
  `sys.exit` from `helper/`.
- `BigRepo` holds the policy. `GitRepo` holds the git mechanics. Keep
  decisions such as which branch or whether to merge in `BigRepo`, and keep
  `GitRepo` methods small, reusable and free of policy.
- **pygit2 is preferred**. Use the `git` CLI (`GitRepo._git`, `_fetch`,
  `push`) only where libgit2 falls short: fetch and push (so ssh agents and
  credential helpers work), and `submodule deinit` / `rm`.
- **Interactivity is injected.** `BigRepo(chooser=...)` takes a
  `Chooser = (question, options) -> index | None`. Tests pass a scripted
  chooser. Never call `input()` from `helper/`. The only exception is the
  `remove_submodules` confirmation in `gittool`.
- `ai` mode: `None` means never use a tool, `"ask"` means offer the installed
  tools once per run and reuse the pick, and a name means use that tool. The
  CLI uses `"ask"` only when stdin is a TTY.

## `merge` design (keep these properties)

`BigRepo.merge` works submodules first, in three phases:

1. `_check_submodules` builds a plan of `_SubStep` entries (`checkout` /
   `fast-forward` / `keep` / `merge`) and a list of problems. Any problem
   aborts the whole merge **before anything is changed**. Keep validation
   ahead of mutation.
2. `_apply_submodule_step` runs each step. Submodule merges that conflict go
   through `_resolve_loop`.
3. `GitRepo.merge_commit(target, message, pinned)` merges the main repo with
   the submodule commits from phase 2. The message lists each submodule's
   note.

Resumability is a requirement: `_finish_pending_submodule_merges` runs first,
and `_advanced_submodules` excludes submodules already merged past the
recorded commit from the dirty check. A re-run after resolving by hand must
make progress and must not complain.

AI hand-off: the tool must run **interactively and visibly** (tmux split or
terminal window, or inline), never headless (`-p`). The user wants to watch
it. `_resolve_loop` repeats until no file conflicts are left. The prompt
(`ai.conflict_prompt`) tells the tool to stage files and not commit, abort or
reset, and not to touch submodule dirs; gittool does the commit. Submodule
pointer conflicts are never sent to the AI.

Branch selection (`GitRepo._pick_branch`): the branch named like the main
repo's branch (or the merged branch) wins, a single candidate is taken, and
otherwise the chooser asks. `_can_land_on` must never let a remote candidate
move a local branch backwards. `attach_head_to_branch` must never move the
commit.

## Conventions

- Python >= 3.12, `from __future__ import annotations`, type hints, and short
  docstrings that state behaviour and return values. Keep the existing
  terse style. Do not add new dependencies without a reason.
- Log through `helper.log.logger`. Use `info` for what happened, `warning`
  for skips, and `error` with a concrete next step (for example "run
  `gittool sync`"). Commands that touch many repos end with a one-line
  summary for each repo.
- CLI changes happen in `build_parser()` only. The zsh completion is
  generated from it, so do not edit completion by hand. `.git.sh` caches it
  and refreshes the cache when the sources change.
- Sub-command names use snake_case (`verify_before_push`) to match existing
  usage.
- When you change user-visible behaviour, update `README.md`, this file and
  the gittool section of the dotfiles root `CLAUDE.md`.

## Testing

```bash
cd git && uv run pytest          # or: just test
uv run pytest tests/test_big_repo.py -k resume
```

- Fixtures (`tests/conftest.py`) build bare remotes (`remote/main.git`,
  `remote/sub.git`), a recursive clone and a separate `sub_dev` checkout to
  publish submodule commits from. Helpers include `publish_sub_branch`,
  `point_sub_at`, `commit` and `git`.
- `fake_ai` puts a `fake-ai` executable on PATH and sets
  `GITTOOL_TERMINAL=inline`. Use it for anything that touches the AI loop.
  Never launch a real AI tool or terminal from tests.
- `create_prs` tests put a fake `gh` script on PATH (fixture `gh` in
  `test_create_prs.py`), which logs its argv. Never call the real GitHub API.
- Add a regression test with every behaviour change or bug fix, using real
  git operations rather than mocking pygit2. Run the full suite before you
  finish.
- When waiting on processes, wait on a PID or a file, never on a
  `pgrep -f` loop.
