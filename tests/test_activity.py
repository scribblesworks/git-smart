import io
import json
import os
import pty
import re
import select
import signal
import subprocess
import threading
import time
import unittest

import test_git_smart
from git_smart.activity import Activity, BRAILLE, CLEAR, RESTORE_TITLE, SAVE_TITLE, elapsed_label


class Terminal(io.StringIO):
    encoding = "utf-8"

    def __init__(self):
        super().__init__()
        self.shown = threading.Event()

    def write(self, text):
        if "\x1b]2;" in text or CLEAR in text:
            self.shown.set()
        return super().write(text)

    def isatty(self):
        return True


class ActivityTest(unittest.TestCase):
    def test_elapsed_and_cleanup_on_exception(self):
        self.assertEqual(elapsed_label(102.9), "01:42")
        self.assertEqual(elapsed_label(3601), "1:00:01")
        stream = Terminal()
        times = iter((0, 102))
        activity = Activity({"personality": "agent86"}, enabled=True, stream=stream,
                            env={"TERM": "xterm", "XTERM_VERSION": "XTerm(400)"},
                            clock=lambda: next(times, 103), delay=0)
        with self.assertRaises(ValueError):
            with activity.run("Analyzing"):
                self.assertTrue(stream.shown.wait(1))
                with activity.run("Nested"):
                    raise ValueError("test")
        output = stream.getvalue()
        self.assertIn("git-smart | Analyzing | 01:42", output)
        self.assertNotIn("Nested", output)
        self.assertEqual(output.count(SAVE_TITLE), 1)
        self.assertTrue(output.endswith(CLEAR + RESTORE_TITLE))
        self.assertFalse(activity.active)
        self.assertFalse(any(thread.name == "git-smart-activity" for thread in threading.enumerate()))

    def test_nested_suspension_stops_and_restores_animation(self):
        from git_smart.terminal import external

        stream = Terminal()
        activity = Activity(enabled=True, stream=stream, env={"TERM": "xterm", "XTERM_VERSION": "test"},
                            delay=0, interval=0.01)
        with activity.run("Waiting"):
            self.assertTrue(stream.shown.wait(1))
            with external(activity=activity):
                before = stream.getvalue()
                self.assertTrue(before.endswith(CLEAR + RESTORE_TITLE))
                stream.shown.clear()
                with external(activity=activity):
                    self.assertFalse(stream.shown.wait(0.07))
                self.assertFalse(stream.shown.wait(0.07))
                self.assertEqual(stream.getvalue(), before)
            self.assertTrue(stream.shown.wait(1))
        self.assertEqual(stream.getvalue().count(SAVE_TITLE), 2)
        self.assertEqual(stream.getvalue().count(RESTORE_TITLE), 2)

    def test_ascii_and_no_title_for_unknown_or_multiplexed_terminals(self):
        for env in ({"TERM": "xterm-256color"}, {"TERM": "xterm", "XTERM_VERSION": "test", "SSH_TTY": "test"},
                    {"TERM": "tmux-256color", "XTERM_VERSION": "test"},
                    {"TERM": "xterm", "XTERM_VERSION": "test", "WT_SESSION": "test"}):
            with self.subTest(env=env):
                stream = Terminal()
                stream.encoding = "ascii"
                activity = Activity({"show_elapsed_time": False}, enabled=True, stream=stream, env=env, delay=0)
                with activity.run("Waiting"):
                    self.assertTrue(stream.shown.wait(1))
                self.assertIn("| Waiting", stream.getvalue())
                self.assertNotIn("\x1b]2;", stream.getvalue())
                self.assertNotIn("00:00", stream.getvalue())
        stream = Terminal()
        with Activity(enabled=True, stream=stream, env={"TERM": "dumb"}).run("Waiting"):
            pass
        self.assertFalse(stream.getvalue())


class ActivityTerminalTest(test_git_smart.GitFixture):
    def prepare(self, mode="slow"):
        for key in ("SSH_TTY", "SSH_CONNECTION", "WT_SESSION", "TMUX", "STY"):
            self.env.pop(key, None)
        self.env.update(TERM="xterm", XTERM_VERSION="XTerm(test)", PYTHONIOENCODING="utf-8")
        self.write("a", "fixture\n")
        self.mode.write_text(mode)

    def test_slow_backend_animates_cleans_before_prompt_and_makes_one_request(self):
        self.prepare()
        output = self.terminal("add", [("Selection [Q]", "q")], code=130)
        self.assertGreaterEqual(len({frame for frame in BRAILLE if frame in output}), 2)
        self.assertNotIn("Investigating suspected KAOS", output)
        self.assertIn("Backend: codex", output)
        self.assertLess(output.rfind(RESTORE_TITLE), output.index("Selection [Q]"))
        self.assertEqual(output.count(RESTORE_TITLE), output.count(SAVE_TITLE))
        self.assertEqual(self.capture.with_suffix(".calls").read_text(), "call\n")
        if self.show_demo:
            title = re.search(r"\x1b\]2;([^\x1b]+)\x1b\\", output)
            print("Captured terminal title:", title[1])
            rows = re.sub(r"\x1b\]2;[^\x1b]*\x1b\\|\x1b\[[0-9;]+t", "", output)
            print(rows.replace("\x1b[2K", "\n"))

    def test_effort_in_inline_activity_and_title(self):
        self.prepare("effort-demo")
        output = self.terminal("batch", [], args=("--dry-run", "--effort", "low"))
        self.assertIn("Effort: low (requested)", output)
        self.assertIn("git-smart | Preparing commit plan | low (requested) | 00:01", output)
        self.assertEqual(self.capture.with_suffix(".calls").read_text(), "call\n")
        if self.show_demo:
            title = re.search(r"\x1b\]2;([^\x1b]*00:01)\x1b\\", output)
            print("Captured reasoning title:", title[1])
            frames = [line for line in output.split(CLEAR.replace("\r", ""))
                      if "Effort: low (requested)" in line]
            last = re.sub(r"\x1b.*", "", frames[-1].splitlines()[0])
            print(last)

    def test_config_overrides_and_title_only_output(self):
        self.prepare()
        config = self.home / ".config/git-smart/config.toml"
        with config.open("a") as file:
            file.write("\n[ui]\nspinner = false\nterminal_title = false\nshow_elapsed_time = true\n")
        before = config.read_bytes()
        self.env["GIT_SMART_SPINNER"] = "false"
        baseline = self.terminal("add", [], args=("--dry-run",))
        self.assertNotIn("\x1b", baseline)
        overridden = self.terminal("add", [], args=("--dry-run", "--spinner", "--no-title",
                                                     "--no-elapsed-time", "--personality", "classic"))
        self.assertIn("\x1b[2K", overridden)
        self.assertNotIn("\x1b]2;", overridden)
        self.assertNotIn("00:00", overridden)
        self.env["GIT_SMART_SPINNER"] = "true"
        self.env["GIT_SMART_SHOW_ELAPSED_TIME"] = "false"
        title_only = self.terminal("add", [], args=("--dry-run", "--title", "--no-spinner",
                                                     "--elapsed-time", "--personality-source", "local"))
        self.assertIn("\x1b]2;", title_only)
        self.assertNotIn("\x1b[2K", title_only)
        self.assertIn("00:00", title_only)
        request = json.loads(self.capture.with_suffix(".request").read_text())
        self.assertNotIn("personality", request["schema"]["properties"])
        self.assertEqual(config.read_bytes(), before)
        if self.show_demo:
            print("Temporary override (--spinner --no-title --no-elapsed-time)")
            print(overridden.replace("\x1b[2K", "\n"))

    def test_backend_failure_timeout_and_noninteractive_cleanup(self):
        self.prepare("slow-fail")
        failed = self.terminal("add", [], args=("--dry-run",), code=2)
        self.assertIn(RESTORE_TITLE, failed)
        self.assertLess(failed.rfind(RESTORE_TITLE), failed.index("Error:"))
        config = self.home / ".config/git-smart/config.toml"
        with config.open("a") as file:
            file.write("\ntimeout = 0.35\n")
        self.mode.write_text("slow")
        timeout = self.terminal("add", [], args=("--dry-run",), code=2)
        self.assertIn(RESTORE_TITLE, timeout)
        self.assertIn("timed out", timeout)
        redirected = self.cli("add", "--json", "--spinner", "--title", code=2)
        self.assertNotIn("\x1b", redirected.stdout + redirected.stderr)
        self.assertEqual(json.loads(redirected.stdout)["status"], "error")
        quiet = self.terminal("add", [], args=("--dry-run", "--quiet"), code=2)
        self.assertNotIn("\x1b", quiet)
        self.assertIn("timed out", quiet)

    def test_interrupt_restores_title_and_ends_worker(self):
        self.prepare()
        master, slave = pty.openpty()
        command = [test_git_smart.ROOT / "bin/git-smart-add", "--dry-run"]
        process = subprocess.Popen(command, cwd=self.work, env=self.env, stdin=slave,
                                   stdout=slave, stderr=slave)
        os.close(slave)
        received = bytearray()
        deadline = time.monotonic() + 5
        interrupted = False
        try:
            while time.monotonic() < deadline:
                if not select.select([master], [], [], 0.1)[0]:
                    continue
                try:
                    received.extend(os.read(master, 4096))
                except OSError:
                    break
                if not interrupted and b"Backend: codex" in received:
                    process.send_signal(signal.SIGINT)
                    interrupted = True
            self.assertTrue(interrupted)
            self.assertEqual(process.wait(timeout=2), 130)
            self.assertIn(RESTORE_TITLE.encode(), received)
            self.assertLess(received.index(RESTORE_TITLE.encode()), received.index(b"Cancelled."))
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            os.close(master)

    def test_batch_commit_progress_uses_actual_group_position(self):
        self.prepare()
        self.write("b", "second\n")
        hook = self.write(".git/hooks/pre-commit", "#!/bin/sh\nsleep .35\n")
        hook.chmod(0o755)
        output = self.terminal("batch", [], args=("--auto",))
        self.assertIn("[1/2] fix(batch)", output)
        self.assertIn("[2/2] fix(batch)", output)
        self.assertEqual(output.count("Creating commit…"), 2)
        self.assertRegex(output, r"Commits created\s+2")
        self.assertEqual(self.capture.with_suffix(".calls").read_text(), "call\n")
