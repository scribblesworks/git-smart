import json
import unittest
from unittest.mock import Mock

import test_git_smart
from git_smart.models import validate
from git_smart.personality import Personality
from git_smart.personality_messages import MESSAGES


AI_LINE = "The Chief is studying the briefing in triplicate."


class PersonalityUnitTest(unittest.TestCase):
    def test_frequency_and_repeated_message_avoidance(self):
        write = Mock()
        presentation = Personality("agent86", "local", terminal=True,
                                   choose=lambda lines: lines[0], write=write)
        for event in ("automatic_start", "analysis_complete", "sensitive", "warning",
                      "commit_success", "batch_success"):
            presentation.remark(event)
        self.assertEqual([call.args[0] for call in write.call_args_list], [
            MESSAGES["automatic_start"][0], MESSAGES["sensitive"][0], MESSAGES["commit_success"][0],
        ])
        # Even if two semantic events share a line, prior lines remain excluded.
        self.assertEqual(len(presentation.seen), len(write.call_args_list))

    def test_malformed_and_unsafe_ai_fields_are_non_operational(self):
        schema = {"type": "object", "properties": {"ok": {"type": "boolean"}},
                  "required": ["ok"], "additionalProperties": False}
        write = Mock()
        personality = Personality("agent86", "ai", terminal=True, write=write)
        for display in (None, "plain text", {"event": "commit_success", "message": AI_LINE},
                        {"event": "analysis_complete", "message": "Agent 86 is reviewing the commit."},
                        {"event": "analysis_complete", "message": AI_LINE + "\nnew line"},
                        {"event": "analysis_complete", "message": AI_LINE + "\x1b[0m"},
                        {"event": "analysis_complete", "message": AI_LINE + "a" * 100},
                        {"event": "analysis_complete", "message": "\u202e" + AI_LINE}):
            with self.subTest(display=display):
                isolated = personality.separate({"ok": True, "personality": display})
                validate(isolated, schema)
                self.assertEqual(isolated, {"ok": True})
                personality.remark("analysis_complete")
        write.assert_not_called()
        self.assertEqual(personality.separate({"ok": True}), {"ok": True})


class PersonalityTerminalTest(test_git_smart.GitFixture):
    def configure(self, mode, source):
        config = self.home / ".config/git-smart/config.toml"
        config.write_text(config.read_text().split("\n[ui]")[0] + f'''
[ui]
personality = "{mode}"
personality_source = "{source}"
''')

    def request(self):
        return json.loads(self.capture.with_suffix(".request").read_text())

    def assert_request_count(self, count):
        self.assertEqual(self.capture.with_suffix(".calls").read_text().count("call\n"), count)

    def assert_no_display_request(self):
        self.assertNotIn("personality", self.request()["schema"]["properties"])
        self.assertNotIn("Agent 86", self.request()["prompt"])

    def test_local_mode_single_request_and_commit_success_after_git(self):
        self.configure("agent86", "local")
        self.mode.write_text("personality-valid")
        self.write("a", "new file")
        self.git("add", "a")
        result = self.terminal("commit", [("[Q] Cancel", "y")])
        self.assert_no_display_request()
        self.assert_request_count(1)
        self.assertNotIn(AI_LINE, result)
        self.assertTrue(any(line in result for line in MESSAGES["analysis_complete"]))
        closing = next(line for line in MESSAGES["commit_success"] if line in result)
        self.assertLess(result.index("Commit confirmed:"), result.index(closing))
        self.assertEqual(self.git("log", "-1", "--format=%s"),
                         b"fix(auth): preserve sessions during refresh\n")
        if self.show_demo:
            print(result)

    def test_default_hybrid_uses_ai_or_local_fallback_in_one_request(self):
        self.write("a", "first")
        for number, mode in enumerate(("personality-valid", "personality-invalid", ""), 1):
            self.mode.write_text(mode)
            result = self.terminal("add", [], args=("--dry-run",))
            self.assert_request_count(number)
            request = self.request()
            field = request["schema"]["properties"]["personality"]
            self.assertIn("personality", request["schema"]["required"])
            self.assertIn({"type": "null"}, field["anyOf"])
            self.assertIn("Agent 86", request["prompt"])
            self.assertNotIn("Surgical precision", request["prompt"])
            self.assertNotIn("ESCAPE", result)
            self.assertNotIn("NEWLINE", result)
            if mode == "personality-valid":
                self.assertIn(AI_LINE, result)
            else:
                self.assertTrue(any(line in result for line in MESSAGES["analysis_complete"]))
        self.assertFalse(self.git("ls-files"))

    def test_ai_mode_omits_local_fallback(self):
        self.configure("agent86", "ai")
        self.write("a", "first")
        result = self.terminal("add", [], args=("--dry-run",))
        self.assertFalse(any(line in result for line in MESSAGES["analysis_complete"]))
        self.mode.write_text("personality-valid")
        result = self.terminal("add", [], args=("--dry-run",))
        self.assertIn(AI_LINE, result)
        self.assert_request_count(2)

    def test_classic_silent_and_cli_precedence(self):
        self.configure("classic", "hybrid")
        self.mode.write_text("personality-valid")
        self.write("a", "first")
        result = self.terminal("add", [], args=("--dry-run",))
        self.assertNotIn(AI_LINE, result)
        self.assertIn("Analyzing", result)
        self.assert_no_display_request()
        result = self.terminal("add", [], args=("--dry-run", "--personality", "agent86"))
        self.assertIn(AI_LINE, result)
        self.configure("silent", "hybrid")
        result = self.terminal("add", [], args=("--dry-run",))
        self.assertNotIn("Analyzing", result)
        self.assertIn("Found 1 logical", result)
        self.assert_no_display_request()
        result = self.terminal("add", [], args=("--quiet", "--dry-run", "--verbose"))
        self.assertIn("Context:", result)
        self.assertNotIn(AI_LINE, result)
        self.assert_no_display_request()
        self.assert_request_count(4)

    def test_noninteractive_and_json_suppress_personality(self):
        self.configure("agent86", "hybrid")
        self.write("a", "first")
        self.mode.write_text("personality-valid")
        result = self.terminal("add", [], args=("--json",))
        self.assertEqual(json.loads(result.splitlines()[-1])["status"], "analysis")
        self.assertNotIn("personality", result)
        self.assertNotIn(AI_LINE, result)
        self.assert_no_display_request()
        result = self.cli("add", "--dry-run", "--personality", "agent86")
        self.assertNotIn(AI_LINE, result.stdout)
        self.assert_no_display_request()
        self.assert_request_count(2)

    def test_backend_error_precedes_remark_and_no_success_is_reported(self):
        self.configure("agent86", "local")
        self.write("a", "first")
        self.mode.write_text("fail")
        result = self.terminal("add", [], args=("--dry-run",), code=2)
        closing = next(line for line in MESSAGES["backend_failure"] if line in result)
        self.assertLess(result.index("Error: Codex analysis failed"), result.index(closing))
        self.assertNotIn("Staged", result)
        self.assertFalse(self.git("ls-files"))
        self.assert_request_count(1)
        if self.show_demo:
            print(result)

    def test_sensitive_error_precedes_remark_and_backend_is_not_called(self):
        self.configure("agent86", "local")
        self.write(".env", "test value")
        result = self.terminal("add", [], args=("--dry-run",), code=2)
        caution = next(line for line in MESSAGES["sensitive"] if line in result)
        self.assertLess(result.index("Potentially sensitive input withheld"), result.index(caution))
        self.assertIn("'.env'", result)
        self.assertFalse(self.capture.exists())

    def test_auto_batch_emits_remarks_once_for_multiple_commits(self):
        self.configure("agent86", "local")
        self.write("a", "first")
        self.write("b", "second")
        result = self.terminal("batch", [], args=("--auto",))
        remarks = MESSAGES["automatic_start"] + MESSAGES["batch_success"]
        self.assertEqual(sum(result.count(message) for message in remarks), 2)
        closing = next(line for line in MESSAGES["batch_success"] if line in result)
        self.assertLess(result.index("Commits created: 2"), result.index(closing))
        self.assert_request_count(1)
        self.assert_no_display_request()
        self.assertFalse(self.git("status", "--porcelain"))
