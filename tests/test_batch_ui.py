import io
import json
import re
import unittest
from unittest.mock import patch

import terminal_demo
import test_git_smart
from git_smart import batch, batch_view, ui


class BatchLayoutTest(unittest.TestCase):
    def render(self, width, colors=False):
        groups, snapshot, units = terminal_demo.fixture()
        stream = io.StringIO()
        view = batch_view.PlanView(groups, snapshot, units, display=ui.Display(stream, width, colors=colors),
                                   withheld={"gateway/.env.example": "filename"})
        plan = batch.schedule(groups, set(), False, None)
        view.plan(plan)
        batch_view.main_menu(view, sum(value == "eligible" for value in plan.values()))
        return stream.getvalue(), view

    def test_eight_group_design_at_multiple_widths(self):
        for width in (56, 92, 116):
            with self.subTest(width=width):
                output, _ = self.render(width)
                self.assertLessEqual(max(map(len, output.splitlines())), width)
                self.assertIn("Proposed commit plan\n8 logical change groups\n\n[1]", output)
                self.assertRegex(output, r"    \.gitignore\n    admin/compose.yaml\n\n[─-]+\n\n\[2\]")
                self.assertIn("    media/compose.yaml (1 of 7 hunks)", output)
                self.assertIn("    media/config/hooks/ (6 selected files)", output)
                self.assertNotIn("hook-1.sh", output)
                self.assertIn("    Depends on [5] Local inference services", output)
                self.assertIn("    Advisory: Expands", output)
                self.assertIn("    Review required: Some hook files", output)
                self.assertRegex(output, r"Eligible commits\s+7")
                self.assertRegex(output, r"Requires review\s+1")
                self.assertIn("[A]  Execute eligible commits (7)\n  [I]", output)
                self.assertNotIn("REVIEW_REQUIRED", output)
                self.assertNotIn("\x1b", output)

    def test_ansi_styles_and_complete_file_listing(self):
        plain, _ = self.render(92)
        colored, view = self.render(92, True)
        self.assertIn("\x1b[1mProposed commit plan\x1b[0m", colored)
        self.assertIn("\x1b[2m.gitignore\x1b[0m", colored)
        self.assertIn("\x1b[36m", colored)
        self.assertIn("\x1b[33m", colored)
        self.assertEqual(re.sub(r"\x1b\[[0-9;]+m", "", colored), plain)
        view.out.stream.truncate(0)
        view.out.stream.seek(0)
        view.detail(view.groups[-1])
        detail = view.out.stream.getvalue()
        for number in range(1, 7):
            self.assertIn(f"media/config/hooks/hook-{number}.sh", detail)
        self.assertIn("[8] ", detail)
        self.assertNotIn("─", detail)

    def test_group_rules_and_number_severity(self):
        with patch.dict("os.environ", {"TERM": "xterm"}):
            colored, _ = self.render(56, True)
        rule = "\x1b[2m" + "─" * 56 + "\x1b[0m"
        self.assertEqual(colored.count(rule), 7)
        self.assertIn("\x1b[1;33m[8] \x1b[0m\x1b[1m", colored)
        self.assertIn("\x1b[1m[1] \x1b[0m\x1b[1m", colored)
        with patch.dict("os.environ", {"TERM": "dumb"}):
            plain, _ = self.render(56)
        self.assertEqual(plain.splitlines().count("-" * 56), 7)

    def test_filenames_warnings_and_singular_counts(self):
        self.assertEqual(ui.filename("normal/a.yaml"), "normal/a.yaml")
        self.assertEqual(ui.filename("new\nfile"), "'new\\nfile'")
        stream = io.StringIO()
        out = ui.Display(stream, 53)
        out.warning("REVIEW_REQUIRED", "token = fixturesecret1234\x1b[31m Value")
        self.assertNotIn("fixturesecret1234", stream.getvalue())
        self.assertNotIn("\x1b", stream.getvalue())
        self.assertEqual(ui.count_label(1, "logical change group"), "1 logical change group")


class BatchUIIntegrationTest(test_git_smart.GitFixture):
    def changes(self):
        for path in ("a", "b", "c"):
            self.write(path, f"fixture {path}\n")

    def test_behavior_default_automatic_and_dependency_counts(self):
        self.changes()
        self.mode.write_text("behavioral")
        result = self.cli("batch", "--auto", "--json")
        data = json.loads(result.stdout)
        self.assertEqual(data["groups"][0]["warnings"][0]["severity"], "ADVISORY")
        self.assertEqual(data["groups"][1]["warnings"][0]["severity"], "REVIEW_REQUIRED")
        self.assertEqual(list(data["eligibility"].values()), ["eligible", "review", "dependency"])
        self.assertEqual([item["status"] for item in data["results"]], ["committed", "skipped", "skipped"])
        self.assertEqual(self.git("ls-files"), b"a\n")

    def test_automatic_advisory_terminal_demo(self):
        self.changes()
        self.mode.write_text("behavioral")
        output = self.cli("batch", "--auto", "--personality", "classic").stdout
        self.assertIn("Executing 1 eligible commit", output)
        self.assertIn("Advisory: Expands", output)
        self.assertIn("Skipped", output)
        self.assertRegex(output, r"Commits created\s+1")
        if self.show_demo:
            print(output)

    def test_policy_persists_and_only_valid_values_are_accepted(self):
        self.changes()
        self.mode.write_text("behavioral")
        self.cli("batch", "config", "set", "smart.warnings.behavioral_risk", "review_required")
        data = json.loads(self.cli("batch", "--auto", "--json").stdout)
        self.assertEqual(list(data["eligibility"].values()), ["review", "review", "dependency"])
        self.assertFalse(self.git("ls-files"))
        self.cli("batch", "config", "set", "smart.warnings.sensitive_content", "info", code=2)
        self.cli("batch", "config", "set", "smart.warnings.generated_files", "ignore", code=2)

    def test_missing_explanation_and_restatement(self):
        self.write("a", "fixture\n")
        self.mode.write_text("missing-warning")
        data = json.loads(self.cli("batch", "--json", "--repair-attempts", "0", code=2).stdout)
        self.assertEqual(data["validation"][0]["code"], "invalid-warning-explanation")
        self.mode.write_text("restatement")
        data = json.loads(self.cli("batch", "--json").stdout)
        self.assertFalse(data["groups"][0]["warnings"])

    def test_withheld_reason_and_sensitive_model_warning_redaction(self):
        self.write("a", "fixture\n")
        self.write("service/.env.example", "# Placeholder values only\n")
        self.write("other.txt", "token = 'fixturecredential43210'\n")
        self.mode.write_text("model-sensitive")
        data = json.loads(self.cli("batch", "--auto", "--json").stdout)
        self.assertEqual(data["withheld_reasons"], {"service/.env.example": "filename", "other.txt": "pattern"})
        self.assertEqual(data["groups"][0]["warnings"][0]["severity"], "REVIEW_REQUIRED")
        self.assertNotIn("fixture-unknown-value", json.dumps(data))
        self.assertNotIn(".env.example", self.capture.read_text())
        self.assertFalse(self.git("ls-files"))
        self.mode.write_text("misclassified-secret")
        data = json.loads(self.cli("batch", "--auto", "--json").stdout)
        self.assertEqual(data["groups"][0]["warnings"][0]["category"], "sensitive_content")
        self.assertNotIn("fixturecredential5566", json.dumps(data))
        self.assertFalse(self.git("ls-files"))

    def test_local_navigation_inspection_approval_edit_and_safe_default(self):
        self.changes()
        self.mode.write_text("behavioral")
        editor = self.temp / "editor"
        editor.write_text("#!/bin/sh\nprintf 'fix: edited fixture subject\\n' > \"$1\"\n")
        editor.chmod(0o755)
        self.env["GIT_EDITOR"] = str(editor)
        output = self.terminal("batch", [
            ("Selection [Q]", "garbage"),
            ("Selection [Q]", "W"),
            ("Group number to review", "2"),
            ("Selection [B]", "a"),
            ("Approve this review-required group?", "y"),
            ("Selection [B]", "E"),
            ("Selection [B]", "B"),
            ("Group number to review", ""),
            ("Selection [Q]", "S 2 3 1"),
            ("Selection [Q]", "3"),
            ("Selection [B]", "F"),
            ("Selection [B]", "B"),
            ("Selection [B]", "B"),
            ("Selection [Q]", ""),
        ], code=130, args=("--personality", "classic"))
        self.assertIn("Invalid selection", output)
        self.assertIn("Warning review", output)
        self.assertIn("Group approved.", output)
        self.assertIn("fix: edited fixture subject", output)
        self.assertIn("[A]  Execute eligible commits (3)", output)
        self.assertIn("[2] fix: edited fixture subject", output)
        self.assertIn("File and hunk details", output)
        self.assertEqual(self.capture.with_suffix(".calls").read_text(), "call\n")
        self.assertFalse(self.git("ls-files"))
        if self.show_demo:
            print(output)

    def test_personality_keeps_operational_labels_and_uses_one_request(self):
        self.changes()
        self.mode.write_text("behavioral")
        for mode in ("classic", "agent86", "silent"):
            output = self.terminal("batch", [("Selection [Q]", "q")], code=130,
                                   args=("--personality", mode))
            self.assertIn("Proposed commit plan", output)
            self.assertIn("Available actions", output)
            self.assertIn("Advisory: Expands", output)
            self.assertNotIn("Mission briefing", output)
            self.assertNotIn("identified the suspects.\nActivate the Cone", output)
        self.assertEqual(self.capture.with_suffix(".calls").read_text().splitlines(), ["call"] * 3)
