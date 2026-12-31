#!/usr/bin/env python3
"""Make one Claude profile the owner of a directory tree.

usage: profile-chown.py <profile|default> <dir> [--dry-run]

Moves what Claude Code stores per project (transcripts, memory, file history,
prompt history) for every project at or under <dir> from all other profiles
into <profile>. Nested dirs whose .envrc pins another profile are left alone.
Settings, plugins, logins and folder trust stay with each profile.

Nothing is overwritten: a memory file that differs on both sides arrives as
<name>.from-<profile>.md, a transcript that diverged stays where it was.
Called by `claude-profile chown` (.claude-profile.sh).
"""
import filecmp
import json
import os
import re
import shutil
import sys
from pathlib import Path

HOME = Path.home()
ROOT = Path(os.environ.get("CLAUDE_PROFILE_ROOT") or HOME / ".claude-profiles")
PIN = re.compile(r"^\s*use[ _]claude_profile\s+[\"']?([\w.-]+)", re.M)
UUID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
PER_SESSION = ("file-history", "session-env", "tasks", "todos")


def slug(path):
    return re.sub(r"[^A-Za-z0-9]", "-", str(path))


def load(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def rows(path):
    """[(raw line, parsed dict or {})] of a jsonl file."""
    try:
        lines = path.read_bytes().splitlines(keepends=True)
    except OSError:
        return []
    out = []
    for raw in lines:
        try:
            row = json.loads(raw)
        except ValueError:
            row = {}
        out.append((raw if raw.endswith(b"\n") else raw + b"\n", row if isinstance(row, dict) else {}))
    return out


def alive(pid):
    try:
        os.kill(int(pid), 0)
    except PermissionError:
        return True
    except (OSError, OverflowError, TypeError, ValueError):
        return False
    return True


def is_prefix(short, long):
    """True if file `long` starts with everything in file `short`."""
    left = short.stat().st_size
    if left > long.stat().st_size:
        return False
    with short.open("rb") as a, long.open("rb") as b:
        while left:
            chunk = a.read(min(left, 1 << 20))
            if not chunk or chunk != b.read(len(chunk)):
                return False
            left -= len(chunk)
    return True


class Chown:
    def __init__(self, target, root, dry):
        self.target, self.root, self.dry = target, root, dry
        self.profiles = {"default": HOME / ".claude"}
        if ROOT.is_dir():
            self.profiles.update({d.name: d for d in sorted(ROOT.iterdir()) if d.is_dir()})
        self.dst = self.profiles[target]
        self.notes = []
        self.known = {}
        for name, cfg in self.profiles.items():
            state = HOME / ".claude.json" if name == "default" else cfg / ".claude.json"
            paths = list(load(state).get("projects") or {})
            paths += [r["project"] for _, r in rows(cfg / "history.jsonl") if isinstance(r.get("project"), str)]
            for p in paths:
                self.known.setdefault(slug(p), p)

    # --- which projects are in scope

    def owns(self, path):
        """path is in the tree and no nested .envrc gives it to someone else."""
        path = Path(path)
        if path != self.root and self.root not in path.parents:
            return False
        while path != self.root:
            try:
                pins = PIN.findall((path / ".envrc").read_text())
            except OSError:
                pins = []
            if pins:
                return pins[-1] == self.target
            path = path.parent
        return True

    def project_path(self, pdir):
        """The directory a projects/<slug> folder belongs to (slugs are lossy)."""
        for f in sorted(pdir.glob("*.jsonl")):
            with f.open("rb") as fh:
                for _, raw in zip(range(50), fh):
                    try:
                        cwd = json.loads(raw).get("cwd")
                    except (ValueError, AttributeError):
                        continue
                    if isinstance(cwd, str) and slug(cwd)[:200] == pdir.name[:200]:
                        return cwd
        return self.known.get(pdir.name) or self.search(self.root, pdir.name)

    def search(self, base, name):
        have = slug(base)
        if have == name:
            return str(base)
        if not name.startswith(have + "-"):
            return None
        try:
            subs = [e.path for e in os.scandir(base) if e.is_dir(follow_symlinks=False)]
        except OSError:
            return None
        return next((hit for s in sorted(subs) if (hit := self.search(s, name))), None)

    def in_scope(self, cfg):
        found, base = [], cfg / "projects"
        for pdir in sorted(base.iterdir()) if base.is_dir() else []:
            if not pdir.is_dir() or pdir.is_symlink():
                continue
            path = self.project_path(pdir)
            if path and self.owns(path):
                found.append((pdir, path))
            elif not path and pdir.name.startswith(slug(self.root) + "-"):
                self.notes.append(f"skipped {pdir}: cannot tell which directory it belongs to")
        return found

    # --- moving

    def rename(self, src, dst):
        if not self.dry:
            dst.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            shutil.move(src, dst)

    def drop(self, path):
        if not self.dry:
            path.unlink()

    def write(self, path, data, mode=0o600):
        tmp = path.with_name(path.name + ".chown-tmp")
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode), "wb") as f:
            f.write(data)
        os.replace(tmp, path)

    def merge(self, src, dst):
        """Move src to dst; where both exist keep both sides' data."""
        if not os.path.lexists(dst):
            return self.rename(src, dst)
        if src.is_dir() and dst.is_dir() and not src.is_symlink():
            for entry in sorted(src.iterdir()):
                self.merge(entry, dst / entry.name)
            if not self.dry and not any(src.iterdir()):
                src.rmdir()
        elif src.is_file() and dst.is_file() and is_prefix(src, dst):
            self.drop(src)
        elif src.is_file() and dst.is_file() and src.suffix == ".jsonl" and is_prefix(dst, src):
            if not self.dry:
                os.replace(src, dst)
        else:
            self.notes.append(f"conflict: {src} differs from {self.target}'s copy; left in place")

    def merge_memory(self, src, dst, owner):
        if not dst.exists():
            return self.rename(src, dst)
        renamed = {}
        for f in sorted(src.iterdir()):
            to = dst / f.name
            if f.name == "MEMORY.md":
                continue
            if f.is_file() and to.is_file() and not filecmp.cmp(f, to, shallow=False):
                n, to = 1, dst / f"{f.stem}.from-{owner}{f.suffix}"
                while to.exists():
                    n, to = n + 1, dst / f"{f.stem}.from-{owner}-{n}{f.suffix}"
                renamed[f.name] = to.name
                self.notes.append(f"memory differs on both sides, kept both: {dst / f.name} and {to.name}")
            self.merge(f, to)
        index = src / "MEMORY.md"
        if index.is_file():
            have = (dst / index.name).read_text() if (dst / index.name).exists() else ""
            seen, add = set(have.splitlines()), []
            for line in index.read_text().splitlines():
                for old, new in renamed.items():
                    line = line.replace(f"({old})", f"({new})")
                if line.strip() and line not in seen:
                    add.append(line)
            if add and not self.dry:
                have += "" if not have or have.endswith("\n") else "\n"
                self.write(dst / index.name, (have + "\n".join(add) + "\n").encode(), 0o644)
            self.drop(index)
        if not self.dry and not any(src.iterdir()):
            src.rmdir()

    def move_project(self, cfg, owner, pdir):
        # Per-session state first: its ids come from pdir, so an interrupted
        # run can simply be repeated.
        for sid in sorted({m.group() for e in pdir.iterdir() if (m := UUID.match(e.name))}):
            for kind in PER_SESSION:
                for f in sorted((cfg / kind).glob(sid + "*")):
                    self.merge(f, self.dst / kind / f.name)
        to = self.dst / "projects" / pdir.name
        if (pdir / "memory").is_dir():
            self.merge_memory(pdir / "memory", to / "memory", owner)
        aliases = pdir / ".session-aliases"
        if aliases.is_file() and (to / aliases.name).is_file():
            both = (to / aliases.name).read_text().splitlines() + aliases.read_text().splitlines()
            if not self.dry:
                self.write(to / aliases.name, ("\n".join(dict.fromkeys(both)) + "\n").encode())
            self.drop(aliases)
        if not self.dry or not to.exists():
            if pdir.exists():
                self.merge(pdir, to)
        else:
            for f in sorted(pdir.iterdir()):
                if f.name not in ("memory", aliases.name):
                    self.merge(f, to / f.name)

    def fix_aliases(self, moved):
        """.session-aliases lists absolute projects/<slug> dirs; follow the move."""
        swap = {str(p): str(self.dst / "projects" / p.name) for p in moved}
        for p in moved:
            f = self.dst / "projects" / p.name / ".session-aliases"
            if f.is_file():
                old = f.read_text()
                new = "\n".join(dict.fromkeys(swap.get(x, x) for x in old.splitlines())) + "\n"
                if new != old:
                    self.write(f, new.encode())

    def move_history(self, cfg):
        """Move prompt-history lines. Other sessions may append to these files
        meanwhile, so re-read when one changed before replacing it."""
        src, dst = cfg / "history.jsonl", self.dst / "history.jsonl"
        mine = [r for r in rows(src) if isinstance(r[1].get("project"), str) and self.owns(r[1]["project"])]
        if self.dry or not mine:
            return len(mine)
        for _, row in mine:
            pasted = row.get("pastedContents")
            for item in pasted.values() if isinstance(pasted, dict) else []:
                h = item.get("contentHash") if isinstance(item, dict) else None
                f = cfg / "paste-cache" / f"{h}.txt"
                if h and f.is_file() and not (self.dst / "paste-cache" / f.name).exists():
                    (self.dst / "paste-cache").mkdir(exist_ok=True, mode=0o700)
                    shutil.copy2(f, self.dst / "paste-cache" / f.name)
        taken = {raw for raw, _ in mine}

        def when(r):
            t = r[1].get("timestamp")
            return t if isinstance(t, (int, float)) else 0

        def add(cur):
            have = {raw for raw, _ in cur}
            return sorted(cur + [r for r in mine if r[0] not in have], key=when)

        self.replace_rows(dst, add)
        self.replace_rows(src, lambda cur: [r for r in cur if r[0] not in taken])
        return len(mine)

    def replace_rows(self, path, change):
        def stamp():
            try:
                st = path.stat()
                return st.st_size, st.st_mtime_ns
            except OSError:
                return None
        for _ in range(20):
            before = stamp()
            data = b"".join(raw for raw, _ in change(rows(path)))
            if stamp() == before:
                return self.write(path, data)
        raise SystemExit(f"claude-profile: {path} keeps changing; run chown again")

    # --- entry point

    def run(self):
        plan, live = [], []
        for owner, cfg in self.profiles.items():
            if owner == self.target:
                continue
            projects = self.in_scope(cfg)
            plan.append((owner, cfg, projects))
            ids = {e.name[:36] for p, _ in projects for e in p.iterdir()}
            for f in sorted((cfg / "sessions").glob("*.json")):
                s = load(f)
                if alive(s.get("pid")) and (s.get("sessionId") in ids or self.owns(s.get("cwd") or "/")):
                    live.append(f"  pid {s['pid']} ({owner}) in {s.get('cwd')}")
        if live:
            print("claude-profile: these sessions still run here under another profile"
                  + (" (a real run would stop here):" if self.dry else "; exit them first:"),
                  *live, sep="\n", file=sys.stderr)
            if not self.dry:
                return 1
        total = 0
        for owner, cfg, projects in plan:
            for pdir, path in projects:
                n = len(list(pdir.glob("*.jsonl")))
                mem = [f for f in (pdir / "memory").glob("*") if f.name != "MEMORY.md"]
                print(f"  {owner} -> {self.target}  {path}: {n} session(s), {len(mem)} memory file(s)")
                self.move_project(cfg, owner, pdir)
            if not self.dry:
                self.fix_aliases([p for p, _ in projects])
            prompts = self.move_history(cfg)
            if prompts:
                print(f"  {owner} -> {self.target}  {prompts} prompt-history line(s)")
            total += len(projects) + prompts
        if not total:
            print(f"  nothing to move: no other profile has data under {self.root}")
        for note in self.notes:
            print("  ! " + note)
        return 0


def main():
    args = [a for a in sys.argv[1:] if a != "--dry-run"]
    if len(args) != 2:
        raise SystemExit(__doc__)
    target, root = args[0], Path(args[1]).resolve()
    if root == HOME.resolve() or root in HOME.resolve().parents:
        raise SystemExit(f"claude-profile: {root} is too broad; run chown in a project or workspace dir")
    if target != "default" and not (ROOT / target).is_dir():
        raise SystemExit(f"claude-profile: no profile '{target}'")
    sys.exit(Chown(target, root, "--dry-run" in sys.argv).run())


if __name__ == "__main__":
    main()
