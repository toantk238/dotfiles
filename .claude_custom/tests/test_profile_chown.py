"""python3 -m unittest discover .claude_custom/tests"""
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "profile-chown.py"
S1, S2, S3 = ("%08d-0000-4000-8000-000000000000" % i for i in (1, 2, 3))


def slug(p):
    return re.sub(r"[^A-Za-z0-9]", "-", str(p))


class ChownTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = Path(tmp.name).resolve()
        self.home = self.top / "home"
        self.default = self.home / ".claude"
        self.work = self.home / ".claude-profiles/work"
        for d in (self.default, self.work):
            (d / "projects").mkdir(parents=True)
        (self.work / ".profile-mode").write_text("isolated\n")
        self.repo = self.top / "ws/my.repo"
        self.repo.mkdir(parents=True)

    def put(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def pdir(self, cfg, path):
        return cfg / "projects" / slug(path)

    def session(self, cfg, path, sid, extra=""):
        line = json.dumps({"type": "user", "cwd": str(path), "sessionId": sid}) + "\n"
        return self.put(self.pdir(cfg, path) / f"{sid}.jsonl", line + extra)

    def history(self, cfg, *rows):
        self.put(cfg / "history.jsonl", "".join(
            json.dumps({"display": d, "timestamp": t, "project": str(p), "pastedContents": pc}) + "\n"
            for d, t, p, pc in rows))

    def shown(self, cfg):
        f = cfg / "history.jsonl"
        return [json.loads(x)["display"] for x in f.read_text().splitlines()] if f.exists() else []

    def run_chown(self, target="work", where=None, *flags, ok=True):
        env = {**os.environ, "HOME": str(self.home)}
        env.pop("CLAUDE_PROFILE_ROOT", None)
        r = subprocess.run([sys.executable, str(SCRIPT), target, str(where or self.repo), *flags],
                           env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode == 0, ok, r.stdout + r.stderr)
        return r.stdout + r.stderr

    def snapshot(self):
        return {str(p): p.read_bytes() for p in self.home.rglob("*") if p.is_file()}

    def test_moves_sessions_memory_and_per_session_state(self):
        self.session(self.default, self.repo, S1)
        self.put(self.pdir(self.default, self.repo) / S1 / "subagents/a.jsonl", "x")
        self.put(self.pdir(self.default, self.repo) / "memory/MEMORY.md", "- [A](a.md)\n")
        self.put(self.default / "file-history" / S1 / "f@v1", "old")
        self.run_chown()
        dst = self.pdir(self.work, self.repo)
        self.assertTrue((dst / f"{S1}.jsonl").exists())
        self.assertTrue((dst / S1 / "subagents/a.jsonl").exists())
        self.assertTrue((dst / "memory/MEMORY.md").exists())
        self.assertTrue((self.work / "file-history" / S1 / "f@v1").exists())
        self.assertFalse(self.pdir(self.default, self.repo).exists())
        self.assertFalse((self.default / "file-history" / S1).exists())

    def test_moves_back_to_default(self):
        self.session(self.work, self.repo, S1)
        self.run_chown("default")
        self.assertTrue((self.pdir(self.default, self.repo) / f"{S1}.jsonl").exists())
        self.assertFalse(self.pdir(self.work, self.repo).exists())

    def test_tree_scope_leaves_siblings_and_other_pins(self):
        child, sibling, pinned = self.repo / "app", self.top / "ws/my.repo-two", self.repo / "mine"
        for p, s in ((child, S1), (sibling, S2), (pinned, S3)):
            p.mkdir()
            self.session(self.default, p, s)
        (pinned / ".envrc").write_text("use_claude_profile default\n")
        self.run_chown()
        self.assertTrue(self.pdir(self.work, child).exists())
        self.assertTrue(self.pdir(self.default, sibling).exists())
        self.assertTrue(self.pdir(self.default, pinned).exists())

    def test_memory_only_project_is_resolved_without_transcripts(self):
        child, sibling = self.repo / "a.b", self.top / "ws/my.repo-x"
        for p in (child, sibling):
            p.mkdir()
            self.put(self.pdir(self.default, p) / "memory/MEMORY.md", "m\n")
        self.run_chown()
        self.assertTrue(self.pdir(self.work, child).exists())
        self.assertTrue(self.pdir(self.default, sibling).exists())

    def test_memory_merge_keeps_both_versions(self):
        src, dst = (self.pdir(c, self.repo) / "memory" for c in (self.default, self.work))
        self.put(src / "MEMORY.md", "- [Same](same.md)\n- [Clash](clash.md) old\n- [New](new.md)\n")
        self.put(dst / "MEMORY.md", "- [Same](same.md)\n- [Clash](clash.md) work")
        for d, clash in ((src, "from default"), (dst, "from work")):
            self.put(d / "same.md", "same")
            self.put(d / "clash.md", clash)
        self.put(src / "new.md", "new")
        out = self.run_chown()
        self.assertEqual((dst / "clash.md").read_text(), "from work")
        self.assertEqual((dst / "clash.from-default.md").read_text(), "from default")
        self.assertEqual((dst / "MEMORY.md").read_text().splitlines(), [
            "- [Same](same.md)", "- [Clash](clash.md) work",
            "- [Clash](clash.from-default.md) old", "- [New](new.md)"])
        self.assertIn("clash.from-default.md", out)
        self.assertFalse(src.exists())

    def test_diverged_transcript_stays_and_longer_copy_wins(self):
        a = self.session(self.default, self.repo, S1, "default\n")
        b = self.session(self.work, self.repo, S1, "work\n")
        self.session(self.default, self.repo, S2, "more\n")
        longer = self.session(self.work, self.repo, S2)
        out = self.run_chown()
        self.assertIn("default", a.read_text())
        self.assertIn("work", b.read_text())
        self.assertIn(S1, out)
        self.assertIn("more", longer.read_text())

    def test_history_moves_in_time_order_with_pastes(self):
        other = self.top / "other"
        self.history(self.default, ("one", 1, self.repo, {"1": {"contentHash": "abc"}}),
                     ("keep", 2, other, {}), ("three", 3, self.repo, {}))
        self.history(self.work, ("two", 2, self.repo, {}))
        self.put(self.default / "paste-cache/abc.txt", "pasted")
        self.run_chown()
        self.assertEqual(self.shown(self.work), ["one", "two", "three"])
        self.assertEqual(self.shown(self.default), ["keep"])
        self.assertEqual((self.work / "paste-cache/abc.txt").read_text(), "pasted")

    def test_session_aliases_follow_the_move(self):
        child, outside = self.repo / "wt", self.top / "elsewhere"
        child.mkdir()
        self.session(self.default, self.repo, S1)
        self.session(self.default, child, S2)
        self.put(self.pdir(self.default, self.repo) / ".session-aliases",
                 f"{self.pdir(self.default, child)}\n{self.pdir(self.default, outside)}\n")
        self.run_chown()
        self.assertEqual((self.pdir(self.work, self.repo) / ".session-aliases").read_text().splitlines(),
                         [str(self.pdir(self.work, child)), str(self.pdir(self.default, outside))])

    def test_refuses_while_a_source_session_is_live(self):
        self.session(self.default, self.repo, S1)
        rec = self.put(self.default / "sessions/1.json",
                       json.dumps({"pid": os.getpid(), "cwd": str(self.repo), "sessionId": S1}))
        before = self.snapshot()
        self.assertIn(str(os.getpid()), self.run_chown(ok=False))
        self.assertEqual(self.snapshot(), before)
        rec.write_text(json.dumps({"pid": 2 ** 22 + 1, "cwd": str(self.repo), "sessionId": S1}))
        self.run_chown()

    def test_dry_run_changes_nothing_and_rerun_is_a_noop(self):
        self.session(self.default, self.repo, S1)
        self.put(self.pdir(self.default, self.repo) / "memory/a.md", "a")
        self.put(self.pdir(self.work, self.repo) / "memory/a.md", "b")
        self.history(self.default, ("one", 1, self.repo, {}))
        before = self.snapshot()
        out = self.run_chown("work", None, "--dry-run")
        self.assertIn("a.from-default.md", out)
        self.assertEqual(self.snapshot(), before)
        self.run_chown()
        after = self.snapshot()
        self.assertIn("nothing to move", self.run_chown())
        self.assertEqual(self.snapshot(), after)

    def test_refuses_home(self):
        self.run_chown("work", self.home, ok=False)


if __name__ == "__main__":
    unittest.main()
