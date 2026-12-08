import json
import signal
import subprocess
import time

import test_git_smart


class BatchTest(test_git_smart.GitFixture):
    def batch(self, *args, code=0):
        return json.loads(self.cli("batch", "--json", *args, code=code).stdout)

    def edits(self):
        self.write("a", "first\n")
        self.write("b", "second\n")

    def hook(self, name, script):
        hook = self.write(f".git/hooks/{name}", "#!/bin/sh\n" + script + "\n")
        hook.chmod(0o755)
        return hook

    def bare(self, name="origin", track=True, new=False):
        remote = self.temp / f"{name}.git"
        subprocess.run(["git", "init", "-q", "--bare", str(remote)], env=self.env, check=True)
        self.git("remote", "add", name, str(remote))
        if track:
            flags = ["--set-upstream"] if not new else []
            self.git("push", "-q", *flags, name, "HEAD:refs/heads/master")
        return remote

    def remote_head(self, remote, branch="master"):
        return self.git("rev-parse", f"refs/heads/{branch}", cwd=remote)

    def test_batch_reuses_plan_for_sequential_hunks_and_separate_files(self):
        original = "first\n" + "keep\n" * 10 + "last\n"
        self.seed({"a": original, "b": "old\n"})
        self.write("a", original.replace("first", "first\ninserted").replace("last", "final"))
        self.write("b", "second file\n")
        dry = self.batch("--dry-run")
        self.assertEqual(len(dry["groups"]), 3)
        self.assertFalse(self.git("diff", "--cached"))
        self.capture.with_suffix(".calls").unlink()
        result = self.batch("--auto")
        self.assertEqual([item["status"] for item in result["results"]], ["committed"] * 3)
        self.assertFalse(self.capture.with_suffix(".calls").exists())
        self.assertEqual(result["ai_usage"], [])
        self.assertIn(b"last", self.git("show", f"{result['results'][0]['commit']}:a"))
        self.assertIn(b"final", self.git("show", f"{result['results'][1]['commit']}:a"))
        self.assertFalse(self.git("status", "--porcelain"))

    def test_batch_approval_and_reorder(self):
        original = "refresh = False\n" + "keep\n" * 10 + "diagnostics = 'verbose'\n"
        self.seed({"auth.py": original})
        self.write("auth.py", original.replace("False", "True").replace("verbose", "brief"))
        self.mode.write_text("demo")
        output = self.terminal("batch", [("Selection [Q]", "s 2 1"), ("Selection [Q]", "a")])
        self.assertRegex(output, r"Commits created\s+2")
        self.assertEqual(self.git("log", "-2", "--reverse", "--format=%s").splitlines(),
                         [b"chore(logging): simplify diagnostics",
                          b"fix(auth): preserve sessions during refresh"])
        if self.show_demo:
            print(output)

    def test_batch_staged_excluded_max_and_ungrouped(self):
        self.seed({"base": "old", "secret/file": "old"})
        self.write("base", "staged")
        self.git("add", "base")
        self.edits()
        self.write("secret/file", "excluded")
        self.write("other/.env", "excluded")
        data = self.batch("--auto", "--max-commits", "1", "--exclude", "secret", "--exclude", "other")
        self.assertEqual(data["excluded_changes"], ["other/.env", "secret/file"])
        self.assertEqual([item["status"] for item in data["results"]],
                         ["committed", "skipped", "skipped"])
        self.assertEqual(self.git("show", "HEAD:base"), b"staged")
        self.git("add", "secret/file")
        blocked = self.batch("--auto", "--exclude", "secret", code=2)
        self.assertEqual(blocked["warnings"][0]["code"], "excluded-index")
        self.assertEqual(self.git("diff", "--cached", "--name-only"), b"secret/file\n")
        self.git("restore", "--staged", "secret/file")
        self.mode.write_text("ungrouped")
        data = self.batch("--auto", "--exclude", "secret", "--exclude", "other")
        self.assertEqual(data["ungrouped"][0]["path"], "b")
        self.assertIn(b"?? b", self.git("status", "--porcelain"))

    def test_batch_review_dependency_advisory_and_sensitive(self):
        self.edits()
        self.write("c", "third\n")
        self.write(".env", 'token = "fixture_value_123"\n')
        self.mode.write_text("review")
        data = self.batch("--auto")
        self.assertEqual(data["withheld"], [".env"])
        self.assertNotIn(".env", self.capture.read_text())
        self.assertEqual([item["status"] for item in data["results"]],
                         ["skipped", "skipped", "committed"])
        self.assertIn("prerequisite", data["results"][1]["reason"])
        self.assertEqual(data["groups"][2]["warnings"][0]["severity"], "ADVISORY")

    def test_batch_hook_failure_retains_index_and_prior_commit(self):
        self.edits()
        hook = self.hook("pre-commit", 'if git diff --cached --name-only | grep -qx b; then exit 1; fi')
        data = self.batch("--auto", code=2)
        self.assertEqual([item["status"] for item in data["results"]], ["committed", "failed"])
        self.assertEqual(self.git("show", "HEAD:a"), b"first\n")
        self.assertEqual(self.git("diff", "--cached", "--name-only"), b"b\n")
        hook.unlink()
        self.assertEqual(self.batch("--auto")["results"][0]["status"], "committed")

    def test_batch_hook_changes_remaining_work(self):
        self.edits()
        self.hook("post-commit", "printf unexpected > b")
        data = self.batch("--auto", code=2)
        self.assertEqual([item["status"] for item in data["results"]], ["committed", "pending"])
        self.assertIn("Reanalyze", data["error"])
        self.assertEqual((self.work / "b").read_text(), "unexpected")

    def test_batch_rejects_invalid_or_unavailable_backend(self):
        self.edits()
        for mode in ("fail", "invalid", "cycle", "bad-message", "changed-index"):
            self.mode.write_text(mode)
            self.batch("--auto", code=2)
        self.assertEqual(self.git("diff", "--cached", "--name-only"), b"a\n")

    def test_batch_stale_head_and_worktree_preserve_changes(self):
        self.seed({"base": "initial"})
        self.edits()
        self.mode.write_text("changed-head")
        self.assertIn("Reanalyze", self.batch("--auto", code=2)["error"])
        self.assertEqual(self.git("log", "-1", "--format=%s"), b"test race\n")
        self.mode.write_text("changed-worktree")
        self.assertIn("Reanalyze", self.batch("--auto", code=2)["error"])
        self.assertEqual((self.work / "a").read_text(), "changed outside the plan")
        self.assertFalse(self.git("diff", "--cached"))

    def test_batch_regenerates_message_when_filter_changes_actual_diff(self):
        self.seed({".gitattributes": "a filter=fixture\n"})
        self.git("config", "filter.fixture.clean", "sed s/original/canonical/")
        self.write("a", "original\n")
        data = self.batch("--auto")
        self.assertTrue(data["results"][0]["message"].startswith("fix(auth):"))
        self.assertIn("canonical", json.loads(self.capture.read_text())["staged_diff"])
        self.assertEqual(len(self.capture.with_suffix(".calls").read_text().splitlines()), 2)
        self.assertEqual(self.git("show", "HEAD:a"), b"canonical\n")

    def test_batch_interrupt_preserves_first_commit_and_resumes(self):
        self.edits()
        marker = self.temp / "second-hook"
        hook = self.hook("pre-commit", f'''if git diff --cached --name-only | grep -qx b; then
touch "{marker}"
sleep 2
fi''')
        command = [test_git_smart.ROOT / "bin/git-smart-batch", "--auto", "--json"]
        with subprocess.Popen(command, cwd=self.work, env=self.env, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            deadline = time.monotonic() + 8
            while not marker.exists() and process.poll() is None and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(marker.exists())
            process.send_signal(signal.SIGINT)
            out, err = process.communicate(timeout=8)
        self.assertEqual(process.returncode, 130, err)
        data = json.loads(out)
        self.assertEqual(data["results"][0]["status"], "committed")
        self.assertEqual(data["status"], "interrupted")
        self.assertEqual(self.git("diff", "--cached", "--name-only"), b"b\n")
        hook.unlink()
        self.assertEqual(self.batch("--auto")["results"][0]["status"], "committed")

    def test_batch_config_precedence_and_detached_publication(self):
        self.seed({"base": "initial"})
        remote = self.bare()
        baseline = self.remote_head(remote)
        config = self.home / ".config/git-smart/config.toml"
        with config.open("a") as stream:
            stream.write('\n[smart]\nmode = "auto"\nmax_commits = 1\n[smart.push]\nenabled = true\n')
        self.edits()
        self.assertEqual(self.batch("--interactive")["status"], "analysis")
        self.assertFalse(self.git("diff", "--cached"))
        self.assertNotIn("publication", self.batch("--no-push"))
        self.assertEqual(self.remote_head(remote), baseline)
        self.git("checkout", "--detach", "-q")
        data = self.batch("--auto", "--push", code=3)
        self.assertIn("checked-out local branch", data["publication"]["reason"])
        self.assertEqual(self.remote_head(remote), baseline)

    def test_push_preview_default_and_success(self):
        self.seed({"base": "initial\n"})
        remote = self.bare()
        baseline = self.remote_head(remote)
        self.edits()
        preview = self.batch("--dry-run", "--push")
        self.assertEqual(preview["publication"]["basis"], "local tracking ref")
        self.assertEqual(self.remote_head(remote), baseline)
        self.assertNotIn("publication", self.batch("--auto"))
        self.assertEqual(self.remote_head(remote), baseline)
        self.batch("--auto", "--push", code=3)
        result = self.batch("--auto", "--push", "--include-existing-commits")
        self.assertEqual(result["publication"]["status"], "pushed")
        self.assertEqual(self.remote_head(remote), self.git("rev-parse", "HEAD"))

    def test_push_explicit_after_batch_with_skips_and_exclusions(self):
        self.seed({"base": "initial\n"})
        remote = self.bare(name="custom")
        self.edits()
        self.write("c", "third\n")
        self.write("excluded/.env", "leave it here")
        self.mode.write_text("review")
        data = self.batch("--auto", "--push", "--remote", "custom", "--exclude", "excluded")
        self.assertEqual(data["publication"]["status"], "pushed")
        self.assertEqual([item["status"] for item in data["results"]],
                         ["skipped", "skipped", "committed"])
        self.assertEqual(self.git("ls-tree", "--name-only", "HEAD", cwd=remote), b"base\nc\n")

    def test_push_interactive_approval_and_cancellation(self):
        self.seed({"base": "initial\n"})
        remote = self.bare()
        start = self.remote_head(remote)
        self.edits()
        for answer in ("l", "p"):
            output = self.terminal("batch", [("Selection [Q]", "a"), ("Selection [L]", answer)],
                                   args=("--push",))
            if answer == "l":
                self.assertIn("left_local", output)
                self.assertEqual(self.remote_head(remote), start)
            else:
                self.assertIn("Publication pushed", output)
                self.assertIn("Writing objects:", output)
                self.assertEqual(self.remote_head(remote), self.git("rev-parse", "HEAD"))
            self.write("c", "extra\n")

    def test_enable_publication_from_plan_without_push_flag(self):
        self.seed({"base": "initial\n"})
        remote = self.bare()
        self.edits()
        output = self.terminal("batch", [("Selection [Q]", "p"), ("Selection [Q]", "a"),
                                         ("Selection [L]", "p")])
        self.assertIn("Publication enabled for this run", output)
        self.assertIn("Publication pushed", output)
        self.assertEqual(self.remote_head(remote), self.git("rev-parse", "HEAD"))
        self.assertEqual(self.capture.with_suffix(".calls").read_text(), "call\n")

    def test_withheld_path_can_be_added_locally_without_ai_or_publication(self):
        self.seed({"base": "initial\n"})
        remote = self.bare()
        baseline = self.remote_head(remote)
        self.write("service/.env", "APP_TOKEN=opaque-fixture-value\n")
        output = self.terminal("batch", [
            ("Selection [Q]", "p"), ("Selection [Q]", "h"), ("Path number [B]", "1"),
            ("Selection [B]", "b"), ("Add this path for a local commit?", "y"), ("Selection [Q]", "v"),
            ("Selection [Q]", "a"),
        ], code=3)
        self.assertIn("Local only", output)
        self.assertIn("Push and Save and exit are unavailable for this run.", output)
        self.assertIn("Save and exit is unavailable after a withheld path is added locally.", output)
        self.assertIn("Publication blocked", output)
        self.assertEqual(self.git("show", "HEAD:service/.env"), b"APP_TOKEN=opaque-fixture-value\n")
        self.assertEqual(self.remote_head(remote), baseline)
        self.assertFalse(self.capture.exists())

    def test_withheld_path_stays_out_of_ai_context_in_a_mixed_plan(self):
        self.seed({"base": "initial\n"})
        self.write("ordinary.txt", "ordinary change\n")
        self.write(".env", "APP_TOKEN=opaque-fixture-value\n")
        self.terminal("batch", [
            ("Selection [Q]", "h"), ("Path number [B]", "1"), ("Selection [B]", "b"),
            ("Add this path for a local commit?", "y"), ("Selection [Q]", "a"),
        ])
        self.assertEqual(self.capture.with_suffix(".calls").read_text(), "call\n")
        self.assertNotIn("opaque-fixture-value", self.capture.read_text())
        self.assertNotIn('".env"', self.capture.read_text())
        self.assertEqual(self.git("log", "-2", "--format=%s").splitlines(),
                         [b"chore: apply locally reviewed change", b"fix(batch): apply change 1"])

    def test_native_push_shows_remote_rejection_and_keeps_commits_local(self):
        self.seed({"base": "initial\n"})
        remote = self.bare()
        original_tip = self.remote_head(remote)
        self.edits()
        hook = remote / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\necho 'Fixture rejected the update' >&2\nexit 1\n")
        hook.chmod(0o755)

        output = self.terminal("batch", [], args=("--auto", "--push"), code=3)
        self.assertIn("remote: Fixture rejected the update", output)
        self.assertIn("[remote rejected]", output)
        self.assertIn("Publication blocked", output)
        self.assertLess(output.index("[remote rejected]"), output.index("Publication blocked"))
        self.assertEqual(self.remote_head(remote), original_tip)
        self.assertEqual(self.git("show", "HEAD:b"), b"second\n")

    def test_quiet_and_json_push_suppress_transfer_progress_on_a_terminal(self):
        self.seed({"base": "initial\n"})
        remote = self.bare()
        for mode in ("--quiet", "--json"):
            with self.subTest(mode=mode):
                self.write("a", mode + "\n")
                output = self.terminal("batch", [], args=("--auto", "--push", mode))
                self.assertNotIn("Writing objects:", output)
                if mode == "--json":
                    # The PTY combines stdout with native Git commit output on stderr.
                    document, = (line for line in output.splitlines() if line.startswith("{"))
                    self.assertEqual(json.loads(document)["publication"]["status"], "pushed")
                else:
                    self.assertIn("Publication pushed", output)
                self.assertEqual(self.remote_head(remote), self.git("rev-parse", "HEAD"))

    def test_push_blocks_missing_remote_and_upstream_then_creates_explicitly(self):
        self.seed({"base": "initial\n"})
        self.edits()
        self.assertEqual(self.batch("--auto", "--push", code=3)["publication"]["status"], "blocked")
        remote = self.bare(track=False)
        self.assertIn("upstream", self.batch("--auto", "--push", code=3)["publication"]["reason"])
        data = self.batch("--auto", "--push", "--set-upstream", "--include-existing-commits")
        self.assertEqual(data["publication"]["status"], "pushed")
        self.assertEqual(self.git("rev-parse", "@{upstream}"), self.remote_head(remote))

    def test_push_pre_push_hook_and_commit_failure(self):
        self.seed({"base": "initial\n"})
        remote = self.bare()
        old = self.remote_head(remote)
        self.edits()
        self.hook("pre-push", "exit 1")
        data = self.batch("--auto", "--push", code=3)
        self.assertEqual(data["publication"]["status"], "blocked")
        self.assertEqual(self.remote_head(remote), old)
        self.assertEqual(self.git("show", "HEAD:b"), b"second\n")
        self.write("c", "third\n")
        self.hook("pre-commit", "exit 1")
        data = self.batch("--auto", "--push", "--include-existing-commits", code=2)
        self.assertEqual(data["publication"]["status"], "blocked")
        self.assertEqual(self.remote_head(remote), old)

    def test_push_ignores_broad_push_configuration(self):
        self.seed({"base": "initial\n"})
        remote = self.bare()
        self.git("branch", "unrelated")
        self.git("tag", "-am", "do not publish", "local-tag")
        self.git("config", "push.followTags", "true")
        self.git("config", "remote.origin.push", "refs/heads/*:refs/heads/*")
        self.git("config", "remote.origin.mirror", "true")
        self.edits()
        data = self.batch("--auto", "--push")
        self.assertEqual(data["publication"]["status"], "pushed")
        self.assertEqual(self.git("for-each-ref", "--format=%(refname)", cwd=remote), b"refs/heads/master\n")

    def test_push_detects_divergence_and_offline_auth_error(self):
        self.seed({"base": "initial"})
        remote = self.bare()
        other = self.temp / "other"
        self.git("clone", "-q", str(remote), str(other))
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
                 "commit", "--allow-empty", "-qm", "different remote", cwd=other)
        self.git("push", "-q", "origin", "master", cwd=other)
        divergent = self.remote_head(remote)
        self.edits()
        data = self.batch("--auto", "--push", code=3)
        self.assertIn("not a known ancestor", data["publication"]["reason"])
        self.assertEqual(self.remote_head(remote), divergent)
        self.git("config", "core.sshCommand", "false")
        self.git("remote", "set-url", "origin", "ssh://fixture@auth-test.invalid/repo")
        data = self.batch("--auto", "--push", "--include-existing-commits", code=3)
        self.assertIn("authentication", data["publication"]["reason"])
        self.assertNotIn("auth-test.invalid", json.dumps(data))

    def test_push_rejects_remote_change_in_pre_push_hook(self):
        self.seed({"base": "initial"})
        remote = self.bare()
        other = self.temp / "other"
        self.git("clone", "-q", str(remote), str(other))
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
                 "commit", "--allow-empty", "-qm", "advanced remotely", cwd=other)
        self.git("push", "-q", "origin", "HEAD:refs/heads/racing", cwd=other)
        new_remote = self.remote_head(remote, "racing")
        self.hook("pre-push", f'git --git-dir="{remote}" update-ref refs/heads/master refs/heads/racing')
        self.edits()
        data = self.batch("--auto", "--push", code=3)
        self.assertIn("failed or was rejected", data["publication"]["reason"])
        self.assertEqual(self.remote_head(remote), new_remote)
        self.assertEqual(self.git("show", "HEAD:b"), b"second\n")
