import fcntl
import json
import os
import sys
import stat
import subprocess

import test_git_smart
from test_screens import Session


class SessionTest(test_git_smart.GitFixture):
    def prepare(self):
        self.seed({"base": "baseline\n"})
        for path in ("a", "b", "c"):
            self.write(path, f"working tree data for {path}\n")
        self.mode.write_text("behavioral")
        return self.work / ".git/git-smart-session.json"

    def save(self, *args):
        return self.terminal("batch", [("Selection [Q]", "v")], args=args)

    def calls(self):
        return self.capture.with_suffix(".calls").read_text().splitlines()

    def test_approval_and_warning_acknowledgment_are_saved_separately(self):
        self.prepare()
        output = self.terminal("batch", [
            ("Selection [Q]", "w"), ("Group number to review", "2"), ("Selection [B]", "k"),
            ("Acknowledge these warnings?", "y"),
            ("Selection [B]", "b"), ("Group number to review", ""), ("Selection [Q]", "i"),
            ("Selection [S]", "y"), ("Selection [S]", "b"), ("Selection [Q]", "v"),
        ])
        self.assertIn("✓ Acknowledged", output)
        preview = json.loads(self.cli("batch", "--resume", "--dry-run", "--json").stdout)
        self.assertEqual(preview["execution_approvals"], ["group-1"])
        self.assertEqual(preview["warning_acknowledgments"], ["group-2"])
        self.assertEqual(preview["eligibility"]["group-2"], "eligible")
        self.assertEqual(self.calls(), ["call"])

    def test_saved_review_resumes_without_backend_and_consumes_draft(self):
        path = self.prepare()
        before = self.git("status", "--porcelain")
        index = (self.work / ".git/index").read_bytes()
        editor = self.temp / "editor"
        editor.write_text("#!/bin/sh\nprintf 'fix: retain the edited subject\\n' > \"$1\"\n")
        editor.chmod(0o700)
        self.env["GIT_EDITOR"] = str(editor)
        output = self.terminal("batch", [
            ("Selection [Q]", "2"), ("Selection [B]", "a"),
            ("Approve this review-required group?", "y"), ("Selection [B]", "e"),
            ("Selection [B]", "b"), ("Selection [Q]", "1"), ("Selection [B]", "s"),
            ("Selection [B]", "b"), ("Selection [Q]", "s 2 3 1"), ("Selection [Q]", "v"),
        ])
        self.assertIn("Session saved", output)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual((self.work / ".git/index").read_bytes(), index)
        self.assertEqual(self.git("status", "--porcelain"), before)
        self.assertNotIn("working tree data", path.read_text())
        status = self.cli("batch", "session", "status").stdout
        self.assertIn("3 selected · 1 skipped · 1 approved", status)
        preview = json.loads(self.cli("batch", "--resume", "--dry-run", "--json").stdout)
        self.assertEqual(preview["ai_usage"], [])
        self.assertEqual(preview["eligibility"], {"group-1": "skipped", "group-2": "eligible", "group-3": "eligible"})
        self.terminal("batch", [("Selection [Q]", "q")], args=("--resume",), code=130)
        self.assertTrue(path.exists())
        result = json.loads(self.cli("batch", "--resume", "--auto", "--json").stdout)
        self.assertEqual(result["ai_usage"], [])
        self.assertEqual(self.calls(), ["call"])
        self.assertEqual(self.git("log", "-2", "--reverse", "--format=%s").splitlines(),
                         [b"fix: retain the edited subject", b"fix(batch): apply change 3"])
        self.assertEqual(self.git("status", "--porcelain"), b"?? a\n")
        self.assertFalse(path.exists())

    def test_cancel_fresh_plan_cleanup_and_stale_detection(self):
        path = self.prepare()
        self.terminal("batch", [("Selection [Q]", "q")], code=130)
        self.assertFalse(path.exists())
        self.save("--exclude", "a")
        self.assertIn("ready to resume", self.cli("batch", "session", "status").stdout)
        fresh = self.cli("batch", "--dry-run", "--json")
        self.assertEqual(json.loads(fresh.stdout)["exclusions"], [])
        self.assertTrue(path.exists())
        self.write("b", "new contents\n")
        failed = self.cli("batch", "--resume", "--auto", code=2)
        self.assertIn("stale", failed.stderr)
        self.assertFalse(path.exists())
        self.assertFalse(self.git("diff", "--cached"))
        self.assertIn("No saved session", self.cli("batch", "session", "clear").stdout)
        self.assertEqual(self.calls(), ["call", "call", "call"])

    def test_resume_requires_explicit_auto_even_with_auto_configured(self):
        path = self.prepare()
        self.save()
        self.cli("batch", "config", "set", "smart.mode", "auto", "--yes")
        self.terminal("batch", [("Selection [Q]", "q")], args=("--resume",), code=130)
        self.assertTrue(path.exists())
        self.assertEqual(self.calls(), ["call"])
        self.assertFalse(self.git("diff", "--cached"))

    def test_hook_failure_preserves_staging_and_recovers(self):
        path = self.prepare()
        self.save()
        head = self.git("rev-parse", "HEAD")
        hook = self.work / ".git/hooks/pre-commit"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o700)
        failed = self.cli("batch", "--resume", "--auto", code=2)
        self.assertIn("Git commit failed", failed.stderr)
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(self.git("diff", "--cached", "--name-only"), b"a\n")
        self.assertTrue(path.exists())
        status = self.cli("batch", "session", "status").stdout
        self.assertIn("Previous execution interrupted", status)
        self.assertIn("Changes remain staged", status)
        hook.unlink()
        recovered = self.cli("batch", "--resume", "--auto", "--json")
        self.assertEqual(json.loads(recovered.stdout)["ai_usage"], [])
        self.assertEqual(self.git("log", "-1", "--format=%s"), b"fix(batch): apply change 1\n")
        self.assertFalse(path.exists())
        self.assertEqual(self.calls(), ["call"])
        if self.show_demo:
            print("=== Failed commit ===\n" + failed.stdout + "\n=== Status ===\n" + status)

    def test_temporary_overrides_are_restored_without_reanalysis(self):
        self.prepare()
        self.save("--exclude", "c", "--effort", "low", "--max-commits", "1", "--model", "fixture-model")
        status = self.cli("batch", "session", "status").stdout
        self.assertIn("fixture-model · effort low", status)
        self.assertIn("Maximum commits: 1", status)
        self.assertIn("Excluded paths: c", status)
        conflict = self.cli("batch", "--resume", "--exclude", "b", code=2)
        self.assertIn("Exclusions differ", conflict.stderr)
        conflict = self.cli("batch", "--resume", "--max-commits", "2", code=2)
        self.assertIn("conflicts", conflict.stderr)
        self.cli("batch", "config", "set", "smart.reasoning_effort", "high")
        preview = json.loads(self.cli("batch", "--resume", "--dry-run", "--json").stdout)
        self.assertEqual(preview["exclusions"], ["c"])
        self.assertEqual(preview["ai_usage"], [])
        self.assertEqual(self.calls(), ["call"])
        if self.show_demo:
            print("=== Status using saved options ===\n" + status)

    def test_reconciles_commit_when_process_stops_before_checkpoint(self):
        path = self.prepare()
        self.mode.write_text("")
        self.save()
        command = ("import os,sys; sys.path.insert(0,sys.argv.pop(1)); "
                   "from git_smart import recovery,cli; "
                   "recovery.Journal.committed=lambda *a: os._exit(77); "
                   "sys.argv=['git-smart-batch','--resume','--auto']; cli.main('batch')")
        interrupted = subprocess.run([sys.executable, "-c", command, str(test_git_smart.ROOT / "src")],
                                     cwd=self.work, env=self.env, capture_output=True)
        self.assertEqual(interrupted.returncode, 77, interrupted.stderr)
        first = self.git("rev-parse", "HEAD")
        status = self.cli("batch", "session", "status").stdout
        self.assertIn("1 completed · 2 remaining", status)
        self.cli("batch", "--resume", "--auto")
        self.assertEqual(self.git("log", "--format=%H").splitlines()[-2] + b"\n", first)
        self.assertEqual(len(self.git("log", "--format=%H").splitlines()), 4)
        self.assertEqual(self.calls(), ["call"])
        self.assertFalse(path.exists())

    def test_linked_worktrees_and_malformed_drafts(self):
        path = self.prepare()
        self.save()
        alternate = self.temp / "alternate"
        self.git("worktree", "add", "-qb", "side", str(alternate))
        command = [test_git_smart.ROOT / "bin/git-smart-batch", "session", "status"]
        result = subprocess.run(command, cwd=alternate, env=self.env, text=True,
                                capture_output=True, check=True)
        self.assertIn("No saved session", result.stdout)
        self.assertTrue(path.exists())
        record = json.loads(path.read_bytes())
        record["approvals"] = {"group-2": "unmatched"}
        path.write_text(json.dumps(record))
        result = self.cli("batch", "--resume", "--auto", code=2)
        self.assertIn("decisions are invalid", result.stderr)
        self.assertFalse(self.git("diff", "--cached"))
        self.assertEqual(self.calls(), ["call"])

    def test_push_failure_preserves_publication_without_replaying(self):
        path = self.prepare()
        remote = self.temp / "remote.git"
        self.git("init", "--bare", "-q", str(remote))
        self.git("remote", "add", "origin", str(remote))
        self.git("push", "-qu", "origin", "HEAD")
        old = self.git("rev-parse", "HEAD")
        hook = self.work / ".git/hooks/pre-push"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o700)
        self.save()
        self.cli("batch", "--resume", "--auto", "--push", code=3)
        self.assertTrue(path.exists())
        head = self.git("rev-parse", "HEAD")
        self.assertNotEqual(head, old)
        status = self.cli("batch", "session", "status").stdout
        self.assertIn("Completed execution awaiting publication", status)
        self.cli("batch", "--resume", "--auto", code=2)
        hook.unlink()
        self.cli("batch", "--resume", "--auto", "--push")
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        ref = self.git("symbolic-ref", "HEAD").decode().strip()
        self.assertEqual(self.git("--git-dir", str(remote), "rev-parse", ref), head)
        self.assertFalse(path.exists())
        self.assertEqual(self.calls(), ["call"])

    def test_hook_modified_index_is_not_replayed(self):
        path = self.prepare()
        self.save()
        hook = self.work / ".git/hooks/pre-commit"
        hook.write_text("#!/bin/sh\ngit add -- b\nexit 1\n")
        hook.chmod(0o700)
        self.cli("batch", "--resume", "--auto", code=2)
        state = self.git("diff", "--cached", "--name-only")
        self.assertIn(b"b\n", state)
        self.assertIn("index changed", self.cli("batch", "session", "status", code=2).stdout)
        self.cli("batch", "--resume", "--auto", code=2)
        self.assertEqual(self.git("diff", "--cached", "--name-only"), state)
        self.assertTrue(path.exists())
        self.assertEqual(self.calls(), ["call"])

    def test_cached_analysis_does_not_restore_edits_or_approvals(self):
        path = self.prepare()
        self.terminal("batch", [
            ("Selection [Q]", "2"), ("Selection [B]", "a"),
            ("Approve this review-required group?", "y"), ("Selection [B]", "b"),
            ("Selection [Q]", "v"),
        ])
        cache = path.with_name("git-smart-plan-cache.json")
        self.assertTrue(cache.exists())
        fresh = json.loads(self.cli("batch", "--dry-run", "--json").stdout)
        self.assertEqual(fresh["eligibility"]["group-2"], "review")
        self.assertEqual(fresh["ai_usage"], [])
        resumed = json.loads(self.cli("batch", "--resume", "--dry-run", "--json").stdout)
        self.assertEqual(resumed["eligibility"]["group-2"], "eligible")
        self.assertEqual(self.calls(), ["call"])
        self.cli("batch", "session", "clear")
        self.assertFalse(cache.exists())
        self.assertFalse(path.exists())

    def test_signing_failure_and_worktree_execution_lock(self):
        path = self.prepare()
        self.save()
        self.git("config", "commit.gpgsign", "true")
        self.git("config", "gpg.program", "/bin/false")
        lock = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            blocked = self.cli("batch", "--resume", "--auto", code=2)
            self.assertIn("Another Git Smart execution", blocked.stderr)
        finally:
            os.close(lock)
        failed = self.cli("batch", "--resume", "--auto", code=2)
        self.assertIn("Git commit failed", failed.stderr)
        self.assertTrue(path.exists())
        self.assertEqual(self.git("config", "commit.gpgsign"), b"true\n")
        self.assertTrue(self.git("diff", "--cached", "--name-only"))
        self.assertEqual(self.calls(), ["call"])

    def test_cancelled_hook_prompt_keeps_checkpoint(self):
        path = self.prepare()
        self.save()
        hook = self.work / ".git/hooks/pre-commit"
        hook.write_text("#!/bin/sh\nexec 3<>/dev/tty\nprintf 'Mock authentication: ' >&3\nread answer <&3\n")
        hook.chmod(0o700)
        command = [test_git_smart.ROOT / "bin/git-smart-batch", "--resume", "--auto"]
        terminal = Session(command, {**self.env, "TERM": "xterm"}, self.work)
        try:
            terminal.read("Mock authentication: ")
            terminal.send("\x03", newline=False)
            terminal.read("Execution checkpoint saved")
            terminal.read()
        finally:
            code = terminal.close()
        self.assertEqual(code, 130)
        self.assertTrue(path.exists())
        self.assertIn("Changes remain staged", self.cli("batch", "session", "status").stdout)
        self.assertEqual(self.calls(), ["call"])

    def test_stale_cache_pruned_before_failed_replan(self):
        path = self.prepare()
        self.cli("batch", "--dry-run")
        cache = path.with_name("git-smart-plan-cache.json")
        self.assertTrue(cache.exists())
        self.write("b", "changed file contents\n")
        self.mode.write_text("fail")
        self.cli("batch", "--dry-run", code=2)
        self.assertFalse(cache.exists())
        self.assertEqual(self.calls(), ["call", "call"])

    def test_status_prunes_index_and_head_mismatches(self):
        path = self.prepare()
        self.save()
        self.git("add", "a")
        index_error = self.cli("batch", "session", "status", code=2)
        self.assertIn("The index changed", index_error.stderr)
        self.assertFalse(path.exists())
        self.git("restore", "--staged", "a")
        self.save()
        self.git("commit", "--allow-empty", "-qm", "chore: move the test HEAD")
        head_error = self.cli("batch", "session", "status", code=2)
        self.assertIn("HEAD changed", head_error.stderr)
        self.assertFalse(path.exists())
