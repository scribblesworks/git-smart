import json

import test_git_smart
from git_smart import review, review_changes
from git_smart.git import Repo, SmartError
from test_screens import Session, viewport


class ReviewTest(test_git_smart.GitFixture):
    def prepare(self):
        self.seed({
            "package.json": '{"name":"fixture-service","scripts":{"test":"node test.js"}}\n',
            "setup.md": "Sometimes commence testing with npm test.\n",
            "install.sh": 'cd "/home/example-user/work"\n',
            "compose.yaml": "services:\n  service:\n    environment:\n      API_HOST: fixture-lan.internal\n",
            "test.js": "console.log('ok');\n",
            "person.txt": "example-user\n",
            "blob.bin": b"\0\xff",
        })
        self.cli("batch", "config", "set", "review.privacy.usernames", '["example-user"]', "--yes")

    def result(self, *args):
        return json.loads(self.cli("review", "--json", *args).stdout)

    def test_empty_privacy_profile_suggests_config_command_in_text_output(self):
        self.seed({"README.md": "# Fixture\n"})
        args = ("--privacy", "--backend", "disabled")
        output = self.cli("review", *args).stdout
        self.assertIn("Privacy profile is empty", output)
        self.assertIn("git smart config privacy-profile", output)
        self.assertNotIn("git smart config privacy-profile", json.dumps(self.result(*args)))

        self.cli("batch", "config", "set", "review.privacy.hostnames", '["fixture-host"]', "--yes")
        self.assertNotIn("git smart config privacy-profile", self.cli("review", *args).stdout)

    def test_disabled_alias_config_local_findings_and_clean_tree(self):
        self.prepare()
        disabled = self.result("--public-ready", "--backend", "disabled")
        alias = self.result("--public-ready", "--backend", "none")
        self.assertEqual(disabled, alias)
        self.assertEqual(disabled["coverage"]["tracked"], 7)
        self.assertEqual(disabled["coverage"]["binary"], 1)
        self.assertTrue(any(item["title"] == "License not detected" for item in disabled["findings"]))
        self.assertTrue(any(item["path"] == "README.md" and item["edits"] for item in disabled["findings"]))
        self.assertTrue(any(item["path"] == "compose.yaml" and item["edits"] for item in disabled["findings"]))
        self.assertFalse(self.capture.exists())
        self.assertEqual(self.git("status", "--porcelain"), b"")
        self.cli("batch", "config", "set", "review.backend", "none", "--yes")
        self.assertEqual(self.result("--privacy")["backend"], "disabled")
        self.assertIn('"disabled"', self.cli("batch", "config", "get", "review.backend").stdout)

    def test_ai_is_local_first_and_generates_documents_and_writing_fix(self):
        self.prepare()
        self.write("token.txt", "token = SYNTHETIC_fixture_value\n")
        self.git("add", "token.txt")
        self.mode.write_text("review-repair")
        report = self.result("--public-ready")
        self.assertEqual(len(report["ai_usage"]), 2)
        context = self.capture.read_text()
        for secret in ("example-user", "fixture-lan.internal", "SYNTHETIC_fixture_value", "token.txt"):
            self.assertNotIn(secret, context)
        self.assertGreater(report["coverage"]["ai_files"], 0)
        titles = {item["title"] for item in report["findings"]}
        self.assertTrue({"Create README.md", "Create AGENTS.md", "Clarify the test procedure"} <= titles)
        self.assertEqual(sum(item["path"] == "README.md" for item in report["findings"]), 1)
        self.assertIn("Local scan", next(item["source"] for item in report["findings"]
                                         if item["path"] == "README.md"))

    def test_docs_repairs_an_omitted_document_and_uses_selected_standard(self):
        self.prepare()
        self.mode.write_text("review-omits-doc")
        report = self.result("--docs", "--writing-standard", "plain")
        drafts = {edit["path"]: edit["after"] for finding in report["findings"] for edit in finding["edits"]}
        self.assertIn("## Tests", drafts["README.md"])
        self.assertIn("## Verification", drafts["AGENTS.md"])
        self.assertEqual(len(report["ai_usage"]), 2)
        context = json.loads(self.capture.read_text())
        self.assertEqual(context["writing_standard"], "plain")
        self.assertEqual({doc["path"] for doc in context["missing_documents"] if doc["required"]},
                         {"README.md", "AGENTS.md"})

    def test_missing_only_generates_and_applies_new_files_without_rewriting(self):
        self.prepare()
        original = (self.work / "setup.md").read_bytes()
        args = ("--docs", "--missing-only")
        self.mode.write_text("review-rewrites-existing")
        rejected = self.result(*args)
        self.assertEqual(len(rejected["ai_usage"]), 2)
        self.assertFalse(any(edit["path"] == "setup.md" for finding in rejected["findings"]
                             for edit in finding["edits"]))
        self.mode.write_text("")
        report = self.result(*args)
        paths = {edit["path"]: number for number, finding in enumerate(report["findings"], 1)
                 for edit in finding["edits"]}
        self.assertEqual(set(paths), {"README.md", "AGENTS.md", "CONTRIBUTING.md", ".gitignore"})
        steps = []
        for path in ("README.md", "AGENTS.md"):
            steps.extend((("Selection [Q]", str(paths[path])), ("Selection [B]", "d"),
                          ("Selection [B]", "b"), ("Selection [B]", "a"), ("Selection [B]", "b")))
        steps.extend((("Selection [Q]", "a"), ("Selection [B]", "y"),
                      ("Selection [B]", "b"), ("Selection [Q]", "v")))
        self.env["GIT_PAGER"] = "cat"
        output = self.terminal("review", steps, args=args)
        self.assertIn("Applied and verified 2 worktree edits", output)
        self.assertIn("## Tests", (self.work / "README.md").read_text())
        self.assertIn("## Verification", (self.work / "AGENTS.md").read_text())
        self.assertEqual((self.work / "setup.md").read_bytes(), original)
        self.assertFalse((self.work / "CONTRIBUTING.md").exists())
        self.assertFalse(self.git("diff", "--cached"))

    def test_missing_only_skips_ai_when_documentation_is_already_present(self):
        self.seed({"package.json": '{"name":"fixture"}\n', "README.rst": "Fixture\n=======\n",
                   "AGENTS.md": "# Guidelines\n", ".github/CONTRIBUTING.md": "# Contribute\n",
                   ".gitignore": ".env\n"})
        report = self.result("--missing-only")
        self.assertEqual(report["findings"], [])
        self.assertEqual(report["ai_usage"], [])
        self.assertFalse(self.capture.exists())

    def test_missing_only_treats_release_data_as_evidence_not_a_changelog(self):
        self.seed({"README.md": "# Fixture\n", "AGENTS.md": "# Guidelines\n",
                   ".gitignore": ".env\n", "changes/changelog.json": '{"version": "1.0"}\n'})
        report = self.result("--missing-only")
        self.assertTrue(any(edit["path"] == "CHANGELOG.md" for item in report["findings"] for edit in item["edits"]))
        self.write("docs/CHANGELOG.rst", "Changes\n=======\n")
        self.git("add", "docs/CHANGELOG.rst")
        self.capture.unlink()
        self.assertEqual(self.result("--missing-only")["findings"], [])
        self.assertFalse(self.capture.exists())

    def test_missing_only_rejects_explicitly_requested_other_checks(self):
        self.seed({"README.md": "# Fixture\n"})
        for flag in ("--privacy", "--portability", "--public-ready", "--history"):
            with self.subTest(flag=flag):
                report = json.loads(self.cli("review", "--json", "--missing-only", flag, code=2).stdout)
                self.assertIn("--missing-only cannot be combined with " + flag, report["error"])
        self.assertFalse(self.capture.exists())

    def test_evidence_masks_credentials_and_explains_manual_review(self):
        fake_credential = "notARealCredential_12345"
        self.seed({"service.txt": f"Service setup\npassword = {fake_credential}\nAfter the setting\n",
                   "README.md": "Examples: /home/example-user/work and user@example.test\n",
                   "settings.toml": 'endpoint = "http://127.0.0.1:8080"\n'})
        args = ("--privacy", "--backend", "disabled")
        report = self.result(*args)
        self.assertEqual([item["title"] for item in report["findings"]], ["Potential credential"])
        self.assertEqual(report["coverage"]["withheld"], 2)
        captured = self.terminal("review", [
            ("Selection [Q]", "1"), ("Selection [B]", "b"), ("Selection [Q]", "q"),
        ], code=130, args=args)
        for text in ("Inspect finding", "Local evidence", "Service setup", "After the setting",
                     "credential-like line withheld", "No proposed fix"):
            self.assertIn(text, captured)
        self.assertNotIn(fake_credential, captured)
        self.assertFalse(self.capture.exists())
        if self.show_demo:
            print("=== Credential evidence and manual review ===\n" + captured)

    def test_manage_exact_privacy_exception_from_findings(self):
        self.seed({"note.txt": "fixture-workstation\n"})
        self.cli("batch", "config", "set", "review.privacy.hostnames", '["fixture-workstation"]', "--yes")
        output = self.terminal("review", [
            ("Selection [Q]", "p"), ("Finding number [B]", "1"), ("Selection [B]", "x"),
            ("Save exception? [y/N]", "y"), ("Selection [B]", "x"),
            ("Remove exceptions? [y/N]", "y"), ("Selection [B]", "b"), ("Selection [Q]", "q"),
        ], code=130, args=("--privacy", "--backend", "disabled"))
        self.assertIn("Accepted exception", output)
        self.assertIn("Remove saved exceptions", output)
        self.assertEqual(len(self.result("--privacy", "--backend", "disabled")["findings"]), 1)
        self.assertFalse(self.capture.exists())

    def test_contextual_classification_batches_only_fixed_metadata_and_retains_credentials(self):
        strong = "ghp_" + "FixtureTokenNotIssuedByGitHub12345"
        weak = "OpaqueFixtureValue12345"
        endpoint = "workstation.example-lan.internal"
        self.seed({
            "tests/auth.py": ('FAKE_API_KEY = "example-api-key"\n'
                              'TEST_PASSWORD = "test-password"\n'
                              'MOCK_TOKEN = "dummy-token"\n'
                              f'LIVE_TOKEN = "{strong}"\n'),
            "config.ini": f"# Example: mock login\npassword = {weak}\n",
            "notes.md": f"Example: private endpoint for an integration sample\n{endpoint}\n",
            "README.md": "Contact user@example.org. Local default http://localhost:8080.\n",
        })
        disabled = self.result("--privacy", "--backend", "disabled")
        self.assertIn("classification skipped", disabled["privacy_note"])
        self.assertEqual(disabled["privacy_analysis"]["retained"], 3)
        self.assertGreaterEqual(disabled["privacy_analysis"]["local_dismissals"], 4)
        self.assertFalse(self.capture.exists())

        self.mode.write_text("review-classify")
        classified = self.result("--privacy")
        self.assertEqual(classified["privacy_analysis"]["semantic_dismissals"], 1)
        self.assertEqual([item["title"] for item in classified["findings"]], ["Potential credential"] * 2)
        context = json.loads(self.capture.read_text())
        self.assertEqual(len(context["privacy_candidates"]), 2)
        for value in (strong, weak, endpoint, "notes.md", "config.ini", "tests/auth.py"):
            self.assertNotIn(value, self.capture.read_text())
        self.assertEqual(self.capture.with_suffix(".calls").read_text(), "call\n")

        self.mode.write_text("review-invalid-classification")
        invalid = self.result("--privacy")
        self.assertEqual(invalid["privacy_analysis"]["semantic_dismissals"], 0)
        self.assertEqual(invalid["privacy_analysis"]["retained"], 3)
        self.assertEqual(len(invalid["ai_usage"]), 2)

    def test_warning_navigation_restores_review_scroll_positions(self):
        self.seed({f"service-{index:02}.ini": f"endpoint = http://192.168.10.{index}:8080\n"
                   for index in range(1, 13)})
        command = [test_git_smart.ROOT / "bin/git-smart-review", "--privacy", "--backend", "disabled"]
        term = Session(command, {**self.env, "TERM": "xterm"}, self.work, height=27, width=95)
        self.addCleanup(term.close)
        prompt = "Selection [Q]:"
        term.read(prompt)
        term.send("\x1b[6~", newline=False)
        main = viewport(term.read(prompt))
        self.assertNotIn("Lines 1–", main)
        term.send("w")
        term.read("Finding number [B]:")
        term.send("\x1b[6~", newline=False)
        warnings = viewport(term.read("Finding number [B]:"))
        term.send("3")
        self.assertIn("Return to warning review", term.read("Selection [B]:"))
        term.send("b")
        self.assertEqual(viewport(term.read("Finding number [B]:")), warnings)
        term.send("b")
        self.assertEqual(viewport(term.read(prompt)), main)
        term.send("q")
        term.read()
        self.assertFalse(self.capture.exists())
        if self.show_demo:
            print("=== Scrolled repository review ===\n" + main)
            print("=== Warning review ===\n" + warnings)

    def test_explicit_reanalysis_keeps_saved_review_until_replaced(self):
        self.seed({"README.md": "# Fixture\n"})
        options = ("--docs", "--backend", "disabled")
        self.terminal("review", [("Selection [Q]", "v")], args=options)
        draft = self.work / ".git/git-smart-review.json"
        before = draft.read_bytes()
        self.write("README.md", "# Changed fixture\n")
        self.terminal("review", [
            ("Selection [Q]", "r"), ("Reanalyze? [y/N]", "y"), ("Selection [Q]", "q"),
        ], code=130, args=options)
        self.assertEqual(draft.read_bytes(), before)
        self.terminal("review", [("Selection [Q]", "v")], args=options)
        self.assertNotEqual(draft.read_bytes(), before)
        self.assertFalse(self.capture.exists())

    def test_selective_preview_save_resume_apply_preserves_existing_index(self):
        self.prepare()
        self.write("other", "previously staged\n")
        self.git("add", "other")
        index = (self.work / ".git/index").read_bytes()
        self.env["GIT_PAGER"] = "cat"
        self.env["TERM"] = "xterm"
        self.env.pop("NO_COLOR", None)
        captured = self.terminal("review", [
            ("Selection [Q]", "3"), ("Selection [B]", "d"), ("Selection [B]", "w"),
            ("Selection [B]", "b"), ("Selection [B]", "b"),
            ("Selection [Q]", "2"), ("Selection [B]", "d"), ("Selection [B]", "b"),
            ("Selection [B]", "s"), ("Selection [B]", "b"),
            ("Selection [Q]", "s"), ("Finding number [B]", "1"),
            ("Selection [B]", "d"), ("Selection [B]", "w"),
            ("Selection [B]", "b"), ("Selection [B]", "a"), ("Selection [B]", "b"),
            ("Selection [Q]", "w"), ("Finding number [B]", "1"),
            ("Selection [B]", "b"), ("Finding number [B]", "b"), ("Selection [Q]", "v"),
        ], args=("--docs",))
        self.assertIn("Proposed remediation", captured)
        self.assertIn("Select fixes to approve", captured)
        self.assertIn("Review and apply approved fixes (1)", captured)
        self.assertIn("Warning review", captured)
        self.assertIn("Create README.md", captured)
        self.assertIn("Create AGENTS.md", captured)
        self.assertIn("Clarify the test procedure", captured)
        self.assertIn("\x1b[32m+", captured)
        self.assertFalse((self.work / "README.md").exists())
        self.assertIn("Saved review validated · 1 approved", self.cli("review", "--session-status").stdout)
        resumed = self.terminal("review", [
            ("Selection [Q]", "a"), ("Selection [B]", "y"), ("Selection [B]", "b"),
            ("Selection [Q]", "v"),
        ], args=("--resume", "--backend", "disabled"))
        self.assertIn("Saved results", resumed)
        self.assertIn("Applied and verified 1 worktree edit", resumed)
        self.assertTrue((self.work / "README.md").exists())
        self.assertFalse((self.work / "AGENTS.md").exists())
        self.assertEqual((self.work / ".git/index").read_bytes(), index)
        self.assertEqual(self.capture.with_suffix(".calls").read_text(), "call\n")
        self.cli("review", "--clear-session")
        if self.show_demo:
            print("=== Inspect and save a proposed README ===\n" + captured)
            print("=== Resume and apply with AI disabled ===\n" + resumed)

    def test_history_ignored_tracked_content_and_symlinks(self):
        self.prepare()
        outside = self.temp / "outside"
        outside.write_text("token = synthetic_never_read\n")
        (self.work / "link.md").symlink_to(outside)
        self.write(".gitignore", "*.key\n")
        self.write("archived.key", "token = synthetic_old_credential\n")
        self.git("add", ".gitignore", "link.md")
        self.git("add", "-f", "archived.key")
        self.git("commit", "-qm", "test: save historical fixture")
        report = self.result("--privacy", "--backend", "disabled")
        self.assertTrue(any(item["path"] == "archived.key" for item in report["findings"]))
        self.assertEqual(report["coverage"]["special"], 1)
        self.git("rm", "archived.key")
        self.git("commit", "-qm", "test: remove historical fixture")
        report = self.result("--privacy", "--history", "--backend", "disabled")
        self.assertTrue(any(item["path"] == "archived.key" and item["commit"] for item in report["findings"]))
        self.assertNotIn("synthetic_old_credential", json.dumps(report))
        self.assertFalse(self.capture.exists())

    def test_stale_overlap_and_traversal_rejected(self):
        self.prepare()
        repo = Repo()
        old = (self.work / "install.sh").read_text()
        fix = review.Edit("install.sh", old, 'cd "${HOME}/work"\n')
        for edits in ([fix, fix], [review.Edit("../outside", None, "changed")]):
            with self.assertRaises(SmartError):
                review_changes.apply(repo, edits, 4096)
        self.write("install.sh", old + "# user change\n")
        with self.assertRaisesRegex(SmartError, "changed"):
            review_changes.apply(repo, [fix], 4096)
        self.assertIn("# user change", (self.work / "install.sh").read_text())


    def test_custom_style_budget_committed_scope_and_exact_privacy_exception(self):
        self.prepare()
        guidance = self.temp / "writing.md"
        guidance.write_text("Use direct technical instructions.\n")
        self.cli("batch", "config", "set", "review.documentation.instructions_file", str(guidance), "--yes")
        report = self.result("--docs", "--writing-standard", "project", "--no-writing-review")
        self.assertFalse(any(item["title"] == "Clarify the test procedure" for item in report["findings"]))
        context = json.loads(self.capture.read_text())
        self.assertIn("Use direct technical instructions.", context["writing_instructions"])
        self.assertEqual(context["writing_standard"], "project")
        self.write("test.js", "token = synthetic_dirty_secret\n")
        committed = self.result("--committed", "--privacy", "--backend", "disabled")
        current = self.result("--privacy", "--backend", "disabled")
        self.assertFalse(any(item["path"] == "test.js" for item in committed["findings"]))
        self.assertTrue(any(item["path"] == "test.js" for item in current["findings"]))
        occurrence = next(item for item in current["findings"]
                          if item["path"] == "person.txt" and item["exception"])
        self.cli("batch", "config", "set", "review.privacy.exceptions", json.dumps([occurrence["exception"]]))
        excepted = self.result("--privacy", "--backend", "disabled")
        self.assertFalse(any(item["path"] == "person.txt" for item in excepted["findings"]))
        self.assertTrue(any(item["path"] == "test.js" for item in excepted["findings"]))
        self.cli("batch", "config", "set", "review.file_limit", "1")
        self.assertGreater(self.result("--backend", "disabled")["coverage"]["budget"], 0)

    def test_public_release_clean_terminal_and_transition_to_commit_planning(self):
        self.prepare()
        self.env["TERM"] = "xterm"
        report = self.terminal("review", [("Selection [Q]", "q")],
                               args=("--public-ready", "--backend", "disabled"), code=130)
        self.assertIn("Working tree: Clean", report)
        self.assertIn("Deterministic checks only", report)
        self.assertIn("License not detected", report)
        self.assertFalse(self.capture.exists())
        self.cli("batch", "config", "set", "smart.mode", "auto", "--yes")
        self.env["GIT_PAGER"] = "cat"
        transition = self.terminal("review", [
            ("Selection [Q]", "1"), ("Selection [B]", "a"), ("Selection [B]", "b"),
            ("Selection [Q]", "a"), ("Selection [B]", "y"), ("Selection [B]", "c"),
            ("Selection [Q]", "q"),
        ], args=("--docs", "--backend", "disabled"), code=130)
        self.assertIn("Opening Git Smart commit planning", transition)
        self.assertIn("Proposed commit plan", transition)
        self.assertFalse(self.git("diff", "--cached"))
        self.assertTrue((self.work / "README.md").exists())
        if self.show_demo:
            print("=== Clean public-release review with AI disabled ===\n" + report)
            print("=== Apply a local fix and enter commit planning ===\n" + transition)

    def test_environment_example_keeps_only_names(self):
        self.prepare()
        self.write(".env", "API_TOKEN=synthetic_fixture_token\nPORT=8080\n")
        self.git("add", ".env")
        result = self.result("--public-ready", "--backend", "disabled")
        expected = next(item for item in result["findings"] if item["title"] == "Missing environment example")
        self.assertIn("API_TOKEN=\nPORT=\n", expected["edits"][0]["after"])
        self.assertNotIn("synthetic_fixture_token", json.dumps(result))
