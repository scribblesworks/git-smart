import json
import stat
import subprocess
from pathlib import Path

import test_git_smart
from git_smart import config_file
from git_smart.git import SmartError


class ConfigurationTest(test_git_smart.GitFixture):
    def path(self):
        return self.home / ".config/git-smart/config.toml"

    def run_config(self, *args, code=0):
        command = [test_git_smart.ROOT / "bin/git-smart-batch", "config", *args]
        result = subprocess.run(command, cwd=self.temp, env=self.env, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        self.assertFalse(self.capture.exists())
        return result

    def test_toggle_default_env_override_reset_and_permissions(self):
        path = self.path()
        path.unlink()
        self.assertEqual(Path(self.run_config("path").stdout.strip()), path)
        self.env["GIT_SMART_TERMINAL_TITLE"] = "true"
        result = self.run_config("toggle", "ui.terminal_title")
        self.assertIn("enabled → disabled", result.stdout)
        self.assertIn("still overrides", result.stdout)
        values = json.loads(self.run_config("get", "ui.terminal_title", "--json").stdout)
        self.assertEqual(values["source"], "GIT_SMART_TERMINAL_TITLE")
        self.assertTrue(values["value"])
        self.assertFalse(values["persistent_value"])
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        path.chmod(0o640)
        self.run_config("reset", "ui.terminal_title")
        self.assertNotIn("terminal_title", path.read_text())
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o640)
        if self.show_demo:
            print(result.stdout)
            print(self.run_config("get", "ui.terminal_title").stdout)

    def test_validated_updates_preserve_comments_and_unknown_content(self):
        path = self.path()
        before = '''# local settings
[ui] # appearance
spinner = true # retain this comment
[general]
exclude = ["*.old"] # local patterns
[extra]
value = """
[ui]
spinner = true
"""
token = "fixture-private-value"
'''
        path.write_text(before)
        self.run_config("set", "ui.spinner", "false")
        self.run_config("set", "ui.personality_frequency", "subtle")
        self.run_config("set", "general.exclude", '["*.local"]', "--yes")
        self.assertIn("spinner = false # retain this comment", path.read_text())
        self.assertIn('exclude = ["*.local"] # local patterns', path.read_text())
        self.assertIn('[extra]\nvalue = """\n[ui]\nspinner = true', path.read_text())
        output = self.run_config("list", "--json").stdout
        self.assertNotIn("fixture-private-value", output)
        self.assertNotIn("*.local", output)
        self.assertFalse(any(entry["key"] == "extra.token" for entry in json.loads(output)["settings"]))
        for arguments in (("set", "ui.typo", "true"), ("set", "ui.spinner", "word"),
                          ("set", "ui.personality", "unknown"), ("toggle", "ui.personality"),
                          ("set", "smart.plan_repair_attempts", "6")):
            with self.subTest(args=arguments):
                before = path.read_bytes()
                self.run_config(*arguments, code=2)
                self.assertEqual(path.read_bytes(), before)

    def test_authorization_and_redaction_without_repo_or_available_backend(self):
        self.run_config("set", "backends.codex.command", "/missing/backend", "--yes")
        self.run_config("set", "backends.openai_compatible.base_url", "https://example.test/private", "--yes")
        self.run_config("set", "backends.openai_compatible.base_url", "https://user:pass@example.test/v1",
                        "--yes", code=2)
        self.assertNotIn("example.test", self.run_config("list").stdout)
        self.assertNotIn("/missing/backend", self.run_config("list").stdout)
        for arguments in (("set", "smart.mode", "auto"), ("toggle", "smart.push.enabled"),
                          ("set", "general.backend", "openai_compatible")):
            self.run_config(*arguments, code=2)
            self.run_config(*arguments, "--yes")

    def test_atomic_write_and_concurrent_change_detection(self):
        path = self.path()
        before, identity = config_file.load(path)
        path.write_text(before + "\n# concurrent change\n")
        update = config_file.update(before, "ui.spinner", False)
        with self.assertRaisesRegex(SmartError, "concurrently"):
            config_file.save(path, before, identity, update)
        self.assertTrue(path.read_text().endswith("# concurrent change\n"))
        before, identity = config_file.load(path)
        config_file.save(path, before, identity, config_file.update(before, "ui.spinner", False))
        self.assertNotEqual(path.stat().st_ino, identity[1])

    def test_edit_creates_and_validates_configuration(self):
        self.path().unlink()
        editor = self.temp / "editor"
        editor.write_text("#!/bin/sh\nprintf '[ui]\\nspinner = false\\n' > \"$1\"\n")
        editor.chmod(0o755)
        self.env["GIT_EDITOR"] = str(editor)
        self.run_config("edit")
        self.assertIn("spinner = false", self.path().read_text())
        before = self.path().read_bytes()
        editor.write_text("#!/bin/sh\nprintf '[ui\\n' > \"$1\"\n")
        self.run_config("edit", code=2)
        self.assertEqual(self.path().read_bytes(), before)
        self.path().write_text("[invalid\n")
        editor.write_text("#!/bin/sh\nprintf '[ui]\\nspinner = false\\n' > \"$1\"\n")
        self.run_config("edit")
        self.assertIn("spinner = false", self.path().read_text())

    def test_interactive_menu_toggles_and_enumerated_input(self):
        output = self.terminal("batch", [
            ("Selection [Q]", "4"), ("Selection [Q]", "1"),
            ("leave blank to cancel", "classic"), ("Selection [Q]", "q"),
        ], args=("config",))
        self.assertIn("Configuration", output)
        self.assertIn("Activity spinner: enabled → disabled", output)
        self.assertGreaterEqual(output.count("\nConfiguration\n"), 2)
        self.assertFalse(self.capture.exists())
        if self.show_demo:
            print(output)
