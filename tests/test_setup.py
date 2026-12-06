import os
import re
import socket
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from test_git_smart import ROOT
from test_screens import Session
from git_smart.setup import local_models

CSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


class SetupTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.bin = self.home / "fixture-bin"
        self.bin.mkdir()
        (self.bin / "python3").symlink_to(sys.executable)
        self.config = self.home / "xdg/git-smart/config.toml"
        self.env = {**os.environ, "HOME": str(self.home), "XDG_CONFIG_HOME": str(self.home / "xdg"),
                    "GIT_CONFIG_GLOBAL": str(self.home / ".gitconfig"), "GIT_CONFIG_NOSYSTEM": "1",
                    "PATH": f"{self.bin}:/usr/bin:/bin", "TERM": "xterm-256color"}

    def fixture(self, *names):
        for name in names:
            fake = self.bin / name
            fake.write_text(f'#!/bin/sh\ntouch "{self.home / "backend-called"}"\nexit 99\n')
            fake.chmod(0o700)

    def install(self, *arguments):
        return subprocess.run([ROOT / "install.sh", *arguments], env=self.env, cwd=self.home,
                              text=True, capture_output=True, timeout=15)

    def interactive(self, *, width=80, no_color=False):
        env = dict(self.env)
        if no_color:
            env["NO_COLOR"] = "1"
        else:
            env.pop("NO_COLOR", None)
        term = Session([ROOT / "install.sh"], env, self.home, height=46, width=width)
        self.addCleanup(term.close)
        return term

    def test_interactive_capture_and_existing_configuration(self):
        self.fixture("codex", "claude")
        terminal = self.interactive()
        terminal.read("Selection [1]:")
        terminal.send("2")
        terminal.read("Selection [1]:")
        terminal.send("2")
        terminal.read()
        output = bytes(terminal.output).decode().replace("\r", "")
        self.assertIn("\x1b[", output)
        plain = CSI.sub("", output)
        self.assertIn("Claude Code CLI detected (authentication unknown)", plain)
        self.assertIn("[1]  Codex CLI (recommended)", plain)
        self.assertIn("Installation complete.", plain)
        self.assertNotIn("reporting for duty", plain)
        before = self.config.read_bytes() + b"\n# Keep this comment\n"
        self.config.write_bytes(before)
        values = tomllib.loads(before.decode())
        self.assertEqual(values["general"]["backend"], "claude")
        self.assertEqual(values["ui"], {"personality": "classic", "personality_source": "local"})
        upgrade = self.install("--non-interactive", "--backend", "ollama")
        self.assertEqual(upgrade.returncode, 0, upgrade.stderr)
        self.assertIn("Existing configuration preserved", upgrade.stdout)
        self.assertIn("git sm doctor Check backend setup", upgrade.stdout)
        self.assertNotIn("Selection [", upgrade.stdout)
        self.assertEqual(self.config.read_bytes(), before)
        self.assertFalse((self.home / "backend-called").exists())
        if os.getenv("GIT_SMART_SHOW_DEMO"):
            print("\n=== Fresh install · 80 columns ===\n" + output)
            print("\n=== Upgrade · redirected output ===\n" + upgrade.stdout)

    def test_single_cli_narrow_no_color(self):
        self.fixture("claude")
        terminal = self.interactive(width=43, no_color=True)
        opening = terminal.read("Selection [1]:")
        self.assertIn("Personality", opening)
        self.assertNotIn("Choose your AI backend", opening)
        terminal.send("")
        terminal.read()
        output = bytes(terminal.output).decode().replace("\r", "")
        self.assertNotIn("\x1b[", output)
        self.assertIn("Agent 86 reporting for duty.", output)
        self.assertEqual(tomllib.loads(self.config.read_text())["general"]["backend"], "claude")
        if os.getenv("GIT_SMART_SHOW_DEMO"):
            print("\n=== Single CLI · 43 columns · NO_COLOR ===\n" + output)

    def test_noninteractive_fresh_no_backend_and_doctor(self):
        result = self.install("--defaults")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("CLI executable not detected", result.stdout)
        self.assertEqual(tomllib.loads(self.config.read_text())["general"]["backend"], "codex")
        self.assertNotIn("review", tomllib.loads(self.config.read_text()))
        result = subprocess.run(["git", "sm", "doctor"], cwd=self.home, env=self.env,
                                text=True, capture_output=True, check=True)
        self.assertIn("Git aliases: Registered", result.stdout)
        self.assertIn("No AI inference requests were made", result.stdout)

    def test_opt_in_privacy_profile_on_install_and_upgrade(self):
        self.env["LOGNAME"] = "fixture-privacy-user"
        result = self.install("--defaults", "--backend", "disabled", "--privacy-profile")
        self.assertEqual(result.returncode, 0, result.stderr)
        privacy = tomllib.loads(self.config.read_text())["review"]["privacy"]
        self.assertEqual(privacy["usernames"], ["fixture-privacy-user"])
        self.assertEqual(privacy["paths"], [str(self.home) + "/"])
        hostname = socket.gethostname()
        if hostname.lower() not in ("localhost", "localhost.localdomain") and len(hostname) >= 2:
            self.assertEqual(privacy["hostnames"], [hostname])
            self.assertNotIn(hostname, result.stdout + result.stderr)
        self.assertNotIn("fixture-privacy-user", result.stdout + result.stderr)

        self.config.write_text('[review.privacy]\n# Intentional opt-out\nusernames = []\n')
        result = self.install("--non-interactive", "--privacy-profile")
        self.assertEqual(result.returncode, 0, result.stderr)
        before = self.config.read_text()
        self.assertIn("# Intentional opt-out", before)
        privacy = tomllib.loads(before)["review"]["privacy"]
        self.assertEqual(privacy["usernames"], [])
        self.assertEqual(privacy["paths"], [str(self.home) + "/"])
        self.assertEqual(self.install("--privacy-profile").returncode, 0)
        self.assertEqual(self.config.read_text(), before)

    def test_config_privacy_profile_outside_repository(self):
        self.fixture("codex")
        self.env["LOGNAME"] = "fixture-privacy-user"
        result = self.install("--defaults")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.config.unlink()
        for alias in ("smart", "sm"):
            result = subprocess.run(["git", alias, "config", "privacy-profile"], cwd=self.home, env=self.env,
                                    text=True, capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn("fixture-privacy-user", result.stdout + result.stderr)
            privacy = tomllib.loads(self.config.read_text())["review"]["privacy"]
            self.assertEqual(privacy["usernames"], ["fixture-privacy-user"])
            self.assertEqual(privacy["paths"], [str(self.home) + "/"])
        self.assertIn("Privacy profile unchanged.", result.stdout)
        self.assertFalse((self.home / "backend-called").exists())

    def test_http_setup_and_secret_redaction(self):
        bad = self.install("--non-interactive", "--backend", "openai_compatible",
                           "--endpoint", "https://example.com/v1?private=secret-sample")
        self.assertNotEqual(bad.returncode, 0)
        self.assertNotIn("secret-sample", bad.stdout + bad.stderr)
        self.assertFalse(self.config.exists())
        good = self.install("--defaults", "--backend", "ollama", "--model", "fixture")
        self.assertEqual(good.returncode, 0, good.stderr)
        self.assertEqual(tomllib.loads(self.config.read_text())["backends"]["ollama"]["model"], "fixture")
        with patch("git_smart.setup.build_opener") as opening:
            self.assertEqual(local_models("https://example.test/v1"), [])
            opening.assert_not_called()
