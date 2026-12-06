import json

import test_git_smart


class BatchRecoveryTest(test_git_smart.GitFixture):
    def edits(self):
        self.seed({"base": "initial\n"})
        self.write("a", "first edit\n")
        self.write("b", "second edit\n")

    def batch(self, *args, code=0):
        result = self.cli("batch", "--json", *args, code=code)
        return json.loads(result.stdout), result.stderr

    def calls(self):
        file = self.capture.with_suffix(".calls")
        return len(file.read_text().splitlines()) if file.exists() else 0

    def test_invalid_plans_have_distinct_diagnostics_and_do_not_stage(self):
        self.edits()
        index = (self.work / ".git/index").read_bytes()
        head = self.git("rev-parse", "HEAD")
        for mode, diagnostic in (
            ("unknown-unit", "unknown-unit"),
            ("cross-group", "duplicate-unit-assignment"),
            ("duplicate-group", "duplicate-group-id"),
            ("empty-group", "empty-group"),
            ("invalid-group", "invalid-group-id"),
            ("invalid-dependency", "invalid-dependency"),
            ("cycle", "dependency-cycle"),
            ("missing-field", "missing-required-field"),
            ("bad-message", "invalid-commit-message"),
        ):
            with self.subTest(mode=mode):
                self.mode.write_text(mode)
                result, _ = self.batch("--auto", "--repair-attempts", "0", code=2)
                self.assertIn(diagnostic, [issue["code"] for issue in result["validation"]])
                self.assertNotIn("publication", result)
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual((self.work / ".git/index").read_bytes(), index)
        self.assertEqual((self.work / "a").read_text(), "first edit\n")
        self.assertEqual((self.work / "b").read_text(), "second edit\n")

    def test_unit_omitted_or_excluded_is_never_eligible(self):
        self.edits()
        self.write("private/content", "private test data\n")
        self.write(".env", "fixture\n")
        for mode in ("excluded-unit", "omitted-unit"):
            self.mode.write_text(mode)
            result, err = self.batch("--auto", "--exclude", "private",
                                     "--repair-attempts", "0", "--diagnostics", code=2)
            self.assertEqual(result["validation"][0]["code"], mode)
            self.assertNotIn("private/content", err)
            self.assertNotIn(".env", self.capture.read_text())
            self.assertNotIn("private test data", self.capture.read_text())
        self.assertFalse(self.git("diff", "--cached"))

    def test_context_limit_refuses_instead_of_sending_truncated_input(self):
        self.edits()
        self.env["GIT_SMART_CONTEXT_BYTES"] = "128"
        result, err = self.batch("--auto", "--diagnostics", code=2)
        self.assertEqual(result["warnings"][0]["code"], "context-limit")
        self.assertIn('"limit_bytes": 128', err)
        self.assertEqual(self.calls(), 0)
        self.assertFalse(self.git("diff", "--cached"))

    def test_deterministic_same_group_deduplication_needs_one_request(self):
        self.edits()
        self.mode.write_text("duplicate-unit")
        result, err = self.batch("--auto", "--diagnostics")
        self.assertEqual(result["repair_attempts"], 0)
        self.assertEqual(self.calls(), 1)
        self.assertIn("duplicate-unit-in-group", err)
        self.assertEqual([group["units"] for group in result["groups"]], [["U001"], ["U002"]])
        self.assertFalse(self.git("status", "--porcelain"))

    def test_targeted_repair_preserves_valid_groups_and_uses_compact_references(self):
        self.edits()
        self.mode.write_text("recover")
        result, _ = self.batch("--auto")
        self.assertEqual(result["repair_attempts"], 1)
        self.assertEqual(self.calls(), 2)
        request = json.loads(self.capture.with_suffix(".request").read_text())
        schema = request["schema"]["properties"]["groups"]["items"]["properties"]
        self.assertEqual(schema["units"]["items"]["enum"], ["U001", "U002"])
        context = json.loads(self.capture.read_text())
        self.assertEqual(context["protected_groups"], ["group-2"])
        self.assertEqual(context["validation_failures"][0]["code"], "unknown-unit")
        self.assertNotIn("first edit", self.capture.read_text())
        self.assertNotIn("second edit", self.capture.read_text())
        self.assertEqual(result["groups"][1]["message"], "fix(batch): apply change 2\n")
        self.assertTrue(all(item["status"] == "committed" for item in result["results"]))

    def test_repair_exhaustion_and_changes_to_protected_groups(self):
        self.edits()
        self.mode.write_text("damage-valid")
        config = self.home / ".config/git-smart/config.toml"
        with config.open("a") as stream:
            stream.write("\n[smart]\nplan_repair_attempts = 1\n")
        result, _ = self.batch("--auto", code=2)
        self.assertEqual(result["repair_attempts"], 1)
        self.assertEqual(self.calls(), 2)
        self.assertEqual(result["validation"][0]["code"], "repair-changed-valid-group")
        self.mode.write_text("unknown-unit")
        result, _ = self.batch("--auto", "--repair-attempts", "2", code=2)
        self.assertEqual(result["repair_attempts"], 2)
        self.assertEqual(self.calls(), 5)
        self.assertFalse(self.git("diff", "--cached"))
        self.assertEqual(self.git("rev-list", "--count", "HEAD"), b"1\n")

    def test_backend_failure_during_repair_leaves_index_untouched(self):
        self.edits()
        self.mode.write_text("repair-fail")
        result, _ = self.batch("--auto", code=2)
        self.assertEqual(result["repair_attempts"], 1)
        self.assertEqual(self.calls(), 2)
        self.assertEqual(result["validation"][-1]["code"], "repair-request-failed")
        self.assertFalse(self.git("diff", "--cached"))

    def test_diagnostics_redact_untrusted_reference_and_stop_sensitive_repair(self):
        self.edits()
        self.mode.write_text("redacted")
        result, err = self.batch("--auto", "--debug", "--diagnostics", code=2)
        self.assertIn('"schema_version": 1', err)
        self.assertIn("unknown-unit", err)
        self.assertNotIn("fixturecredential", err + json.dumps(result))
        self.assertNotIn("first edit", err)
        self.assertEqual(self.calls(), 1)
        self.assertEqual(result["validation"][-1]["code"], "repair-request-failed")

    def test_ambiguous_identical_hunks_are_rejected_before_staging(self):
        original = "old\n" + "same\n" * 10 + "old\n"
        self.seed({"a": original})
        self.write("a", original.replace("old", "new"))
        result, _ = self.batch("--auto", "--repair-attempts", "0", code=2)
        self.assertEqual(result["validation"][0]["code"], "conflicting-staging-units")
        self.assertFalse(self.git("diff", "--cached"))

    def test_file_and_descendant_assignments_conflict_before_staging(self):
        self.seed({"layout": "file\n"})
        (self.work / "layout").unlink()
        self.write("layout/data", "directory replacement\n")
        result, _ = self.batch("--auto", "--push", "--repair-attempts", "0", code=2)
        self.assertEqual(result["validation"][0]["code"], "conflicting-staging-paths")
        self.assertNotIn("publication", result)
        self.assertEqual(self.git("show", "HEAD:layout"), b"file\n")
        self.assertFalse(self.git("diff", "--cached"))

    def test_interactive_recovery_and_safe_fallback(self):
        self.edits()
        self.mode.write_text("recover")
        output = self.terminal("batch", [], args=("--dry-run",))
        self.assertIn("Requesting a targeted correction (attempt 1 of 2)", output)
        self.assertIn("Plan validation passed.", output)
        self.assertIn("2 logical change groups", output)
        if self.show_demo:
            print(output)
        self.mode.write_text("unknown-unit")
        output = self.terminal("batch", [
            ("Single-group smart add", "s"), ("Selection [Q]", "q"),
        ], args=("--replan", "--repair-attempts", "0", "--personality", "agent86"), code=130)
        self.assertIn("No changes have been staged or committed by Git Smart.", output)
        self.assertIn("Analyzing working tree and index", output)
        self.assertTrue(any(remark in output for remark in (
            "Sorry about that, Chief.", "The shoe phone appears to be out of range.",
        )))
        self.assertFalse(self.git("diff", "--cached"))
