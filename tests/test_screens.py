import errno
import fcntl
import os
import pty
import re
import select
import signal
import struct
import sys
import termios
import time
import unittest
from pathlib import Path

import test_git_smart
from git_smart.screens import ENTER, LEAVE, MOUSE_OFF, MOUSE_ON, REDRAW

ESC = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


class Session:
    """Drive the application on a controlling PTY, including native less."""

    def __init__(self, command, env, cwd, *, height=86, width=94):
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            try:
                os.chdir(cwd)
                os.execvpe(os.fspath(command[0]), list(map(os.fspath, command)), env)
            finally:
                os._exit(127)
        self.output = bytearray()
        self.offset = 0
        self.resize(height, width)

    def resize(self, height, width):
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", height, width, 0, 0))

    def send(self, value, *, newline=True):
        os.write(self.fd, value.encode() + (b"\n" if newline else b""))

    def read(self, marker=None, timeout=6):
        match = marker.encode() if marker else None
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if match and (position := self.output.find(match, self.offset)) != -1:
                frame = bytes(self.output[self.offset:position + len(match)]).decode(errors="replace")
                self.offset = position + len(match)
                return frame
            if not select.select([self.fd], [], [], 0.15)[0]:
                continue
            try:
                self.output.extend(os.read(self.fd, 65536))
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
                break
        if match:
            raise AssertionError(f"Missing terminal marker {marker!r}: {self.output.decode(errors='replace')}")

    def close(self):
        status = os.waitpid(self.pid, os.WNOHANG)
        if not status[0]:
            os.kill(self.pid, signal.SIGKILL)
            status = os.waitpid(self.pid, 0)
        os.close(self.fd)
        return os.waitstatus_to_exitcode(status[1])


def viewport(frame):
    """Read the text on the active buffer after the most recent redraw."""
    return ESC.sub("", frame.split(REDRAW)[-1]).replace("\r", "")


class ScreenTest(test_git_smart.GitFixture):
    def start(self, *args, height=86, width=94, term="xterm-256color", extra=None):
        command = [test_git_smart.ROOT / "bin/git-smart-batch", *args]
        session = Session(command, {**self.env, "TERM": term, "GIT_PAGER": "cat", **(extra or {})},
                          self.work, height=height, width=width)
        self.addCleanup(session.close)
        return session

    def setup_changes(self):
        for name in ("a", "b", "c"):
            self.write(name, f"content for {name}\n")
        self.mode.write_text("behavioral")

    def test_descent_native_pager_editor_and_complete_restoration(self):
        self.setup_changes()
        editor = self.temp / "editor"
        editor.write_text("#!/bin/sh\nprintf 'fix: edited in the fixture\\n' > \"$1\"\n")
        editor.chmod(0o755)
        shell_pager = "less"
        session = self.start(extra={"GIT_PAGER": shell_pager, "GIT_EDITOR": str(editor)})
        initial = session.read("Selection [Q]:")
        self.assertIn(ENTER, initial)
        self.assertEqual(viewport(initial).count("Proposed commit plan"), 1)
        session.send("2")
        group = session.read("Selection [B]:")
        self.assertIn("[2] fix(batch): apply change 2", viewport(group))
        self.assertNotIn("Proposed commit plan", viewport(group))
        session.send("D")
        pager = session.read("(END)")
        self.assertIn(LEAVE, pager)
        self.assertIn("content for b", pager)
        session.send("q", newline=False)
        restored = session.read("Selection [B]:")
        self.assertIn("[2] fix(batch): apply change 2", viewport(restored))
        session.send("F")
        self.assertIn("File and hunk details", viewport(session.read("Selection [B]:")))
        session.send("B")
        self.assertIn("[2] fix(batch): apply change 2", viewport(session.read("Selection [B]:")))
        session.send("E")
        self.assertIn("fix: edited in the fixture", viewport(session.read("Selection [B]:")))
        session.send("A")
        session.read("Approve this review-required group?")
        session.send("y")
        self.assertIn("✓ Approved", viewport(session.read("Selection [B]:")))
        session.send("B")
        plan = viewport(session.read("Selection [Q]:"))
        self.assertIn("Proposed commit plan", plan)
        self.assertIn("fix: edited in the fixture", plan)
        self.assertIn("✓ Approved", plan)
        self.assertIn("Execute eligible commits (3)", plan)
        session.send("q")
        final = session.read("No changes were staged or committed")
        self.assertIn(LEAVE, final)
        self.assertEqual(self.capture.with_suffix(".calls").read_text(), "call\n")
        self.assertFalse(self.git("ls-files"))

    def test_scroll_resize_fallback_and_interrupt(self):
        self.setup_changes()
        session = self.start(height=12, width=55)
        prompt = "Selection [Q]:"
        first = session.read(prompt)
        self.assertIn(MOUSE_ON, first)
        self.assertIn("Lines 1–", viewport(first))
        self.assertIn("Keys A I S W D E R P V Q", viewport(first))
        for sequence, line in (("\x1b[B", 2), ("\x1b[<65;1;1M", 5), ("\x1b[<64;1;1M", 2),
                               ("\x1b[A", 1), ("\x1b[6~", 7), ("\x1b[5~", 1)):
            session.send(sequence, newline=False)
            self.assertIn(f"Lines {line}–", viewport(session.read(prompt)))
        session.send("\x1b[F", newline=False)
        bottom = viewport(session.read(prompt))
        self.assertIn("remain unstaged", bottom)
        self.assertNotIn("Lines 1–", bottom)
        session.send("\x1b[H", newline=False)
        self.assertIn("Lines 1–", viewport(session.read(prompt)))
        session.resize(90, 72)
        resized = viewport(session.read(prompt))
        self.assertIn("Proposed commit plan", resized)
        self.assertIn("Plan summary", resized)
        self.assertIn("─" * 71, resized.splitlines())
        session.send("\x03", newline=False)
        interrupted = session.read("Cancelled.")
        self.assertIn(LEAVE, interrupted)
        self.assertIn(MOUSE_OFF, interrupted)
        for args, term in ((("--navigation-style", "append"), "xterm"), ((), "dumb")):
            fallback = self.start(*args, term=term)
            shown = fallback.read("Selection [Q]:")
            self.assertNotIn(ENTER, shown)
            self.assertIn("Proposed commit plan", shown)
            fallback.send("q")
            fallback.read("Batch cancelled.")

    def test_cat_diff_and_warning_back_restore_immediate_parent(self):
        self.setup_changes()
        session = self.start()
        session.read("Selection [Q]:")
        session.send("W")
        self.assertIn("Warning review", viewport(session.read("Group number to review")))
        session.send("2")
        session.read("Selection [B]:")
        session.send("D")
        diff = viewport(session.read("Selection [B]:"))
        self.assertIn("Complete diff for group [2]", diff)
        self.assertIn("content for b", diff)
        session.send("B")
        self.assertIn("[2] fix(batch): apply change 2", viewport(session.read("Selection [B]:")))
        session.send("B")
        self.assertIn("Warning review", viewport(session.read("Group number to review")))
        session.send("")
        self.assertIn("Proposed commit plan", viewport(session.read("Selection [Q]:")))
        session.send("")
        session.read("Batch cancelled.")

    def test_long_fixture_restores_scroll_and_keeps_controls_visible(self):
        command = [sys.executable, str(Path(__file__).with_name("navigation_demo.py"))]
        session = Session(command, {**self.env, "TERM": "xterm-256color", "GIT_PAGER": "cat"},
                          self.temp, height=27, width=90)
        self.addCleanup(session.close)
        prompt = "Selection [Q]:"
        frames = [("Initial plan", session.read(prompt))]
        session.send("\x1b[6~", newline=False)
        frames.append(("Page Down within the document", session.read(prompt)))
        session.send("\x1b[<65;18;12M", newline=False)
        frames.append(("Wheel down", session.read(prompt)))
        before = viewport(frames[-1][1])
        self.assertIn("Execute eligible commits (7)", before)
        self.assertNotIn("Lines 1–", before)
        for keys, marker, label in (("8", "Selection [B]:", "Group details"),
                                    ("w", "Selection [B]:", "Warnings"),
                                    ("b", "Selection [B]:", "Back to group"),
                                    ("d", "Selection [B]:", "Complete diff"),
                                    ("b", "Selection [B]:", "Back from diff"),
                                    ("b", prompt, "Restored plan at saved offset")):
            session.send(keys)
            frames.append((label, session.read(marker)))
        self.assertEqual(viewport(frames[-1][1]), before)
        session.resize(22, 63)
        frames.append(("Resized viewport", session.read(prompt)))
        session.send("\x1b[H", newline=False)
        frames.append(("Home", session.read(prompt)))
        self.assertIn("Lines 1–", viewport(frames[-1][1]))
        session.send("q")
        frames.append(("Normal terminal", session.read("No changes were staged or committed by Git Smart.")))
        self.assertIn(MOUSE_OFF, frames[-1][1])
        if self.show_demo:
            for label, frame in frames:
                # Strip screen and mouse controls from the capture and keep terminal colors.
                active = frame.split(REDRAW)[-1]
                print(f"\n=== {label} ===\n" + ESC.sub(
                    lambda match: match[0] if match[0].endswith("m") else "", active).replace("\r", ""))

    def test_group_boundaries_in_plan_and_warning_review(self):
        command = [sys.executable, str(Path(__file__).with_name("navigation_demo.py"))]
        for width, colored in ((92, True), (48, False)):
            env = {**self.env, "TERM": "xterm-256color", "GIT_PAGER": "cat"}
            if colored:
                env.pop("NO_COLOR", None)
            session = Session(command, env, self.temp, height=110, width=width)
            self.addCleanup(session.close)
            plan = session.read("Selection [Q]:")
            session.send("w")
            review = session.read("Group number to review, or Enter to return:")
            plain = viewport(review)
            rule = "─" * (width - 1)
            self.assertEqual(viewport(plan).splitlines().count(rule), 7)
            self.assertEqual(plain.splitlines().count(rule), 2)
            self.assertIn("Warning review", plain)
            self.assertNotIn("\n    Warnings\n", plain)
            self.assertRegex(plain, r"\n\[8\] feat\(media\):")
            self.assertIn("\n    Review required: Some hook files", plain)
            self.assertIn("\n      worker/compose.yaml", plain)
            if colored:
                self.assertIn("\x1b[2m" + rule, review)
                self.assertIn("\x1b[1;33m[8] ", review)
            else:
                self.assertNotIn("\x1b[1m", review)
            session.send("")
            session.read("Selection [Q]:")
            session.send("q")
            session.read("Batch cancelled.")
            if self.show_demo:
                for label, frame in (("Commit plan", plan), ("Warning review", review)):
                    active = frame.split(REDRAW)[-1]
                    print(f"\n=== {label} · {width} columns · {'color' if colored else 'no color'} ===\n"
                          + ESC.sub(lambda match: match[0] if match[0].endswith("m") else "",
                                    active).replace("\r", ""))

    def test_selection_states_in_actual_terminal(self):
        command = [sys.executable, str(Path(__file__).with_name("navigation_demo.py")), "--selection-demo"]
        env = {**self.env, "TERM": "xterm-256color"}
        env.pop("NO_COLOR", None)
        term = Session(command, env, self.temp, height=110, width=92)
        self.addCleanup(term.close)
        plan, detail, individual = "Selection [Q]:", "Selection [B]:", "Selection [S]:"
        before = term.read(plan)
        self.assertIn("Execute eligible commits (6)", before)
        self.assertIn("\x1b[1;31m[2] ", before)
        self.assertIn("\x1b[1;33m[8] ", before)
        term.send("i")
        term.read(individual)
        for _ in range(3):
            term.send("y")
            term.read(individual)
        term.send("s")
        term.read(individual)
        term.send("b")
        after = term.read(plan)
        self.assertIn("\x1b[1;32m[1] ", after)
        self.assertIn("\x1b[2m[5] \x1b[0m\x1b[2;9mfeat(inference)", after)
        self.assertIn("⊘ Skipped by user", after)
        self.assertIn("Deferred: prerequisite unavailable.", after)
        self.assertIn("Execute eligible commits (3)", after)
        term.send("s")
        choices = term.read("Group numbers in execution order")
        self.assertIn("⊘ Skipped by user", choices)
        term.send("b")
        term.read(plan)
        term.send("8")
        term.read(detail)
        term.send("s")
        skipped_detail = term.read(detail)
        self.assertIn("⊘ Skipped by user", skipped_detail)
        self.assertIn("Review required:", viewport(skipped_detail))
        term.send("u")
        term.read(detail)
        term.send("b")
        term.read(plan)
        term.send("5")
        term.read(detail)
        term.send("u")
        term.read(detail)
        term.send("b")
        restored = term.read(plan)
        self.assertIn("Execute eligible commits (6)", restored)
        self.assertNotIn("Skipped by user", viewport(restored))
        term.send("q")
        term.read("Batch cancelled.")
        if self.show_demo:
            for label, frame in (("Before selection", before), ("After individual review", after),
                                 ("Skipped group with unresolved warnings", skipped_detail),
                                 ("After restoring groups", restored)):
                active = frame.split(REDRAW)[-1]
                print(f"\n=== {label} ===\n" + ESC.sub(
                    lambda match: match[0] if match[0].endswith("m") else "", active).replace("\r", ""))

    def test_warning_approval_redraw_and_revoke(self):
        command = [sys.executable, str(Path(__file__).with_name("navigation_demo.py")), "--approval-demo"]
        env = {**self.env, "TERM": "xterm-256color", "GIT_PAGER": "cat"}
        env.pop("NO_COLOR", None)
        session = Session(command, env, self.temp, height=72, width=86)
        self.addCleanup(session.close)
        plan_prompt = "Selection [Q]:"
        group_prompt = "Selection [B]:"
        review_prompt = "Group number to review, or Enter to return:"
        session.read(plan_prompt)
        session.send("w")
        before = session.read(review_prompt)
        self.assertIn("Group review: 0 approved · 2 require review", before)
        self.assertIn("\x1b[1;33m[8] ", before)
        session.send("8")
        session.read(group_prompt)
        session.send("a")
        session.read("Approve this review-required group?")
        session.send("y")
        session.read(group_prompt)
        session.send("b")
        after = session.read(review_prompt)
        self.assertIn("Group review: 1 approved · 1 requires review", after)
        self.assertIn("\x1b[1;32m[8] ", after)
        self.assertIn("\x1b[1;33m[7] ", after)
        self.assertIn("\x1b[2;9mReview required\x1b[0m  \x1b[32m✓ Approved", after)
        self.assertIn("media/compose.yaml", after)
        self.assertIn("    Advisory: Automatically imports", viewport(after))
        session.resize(22, 72)
        session.read(review_prompt)
        session.send("\x1b[B", newline=False)
        scrolled = viewport(session.read(review_prompt))
        self.assertIn("Lines 2–", scrolled)
        session.send("8")
        session.read(group_prompt)
        session.send("b")
        self.assertEqual(viewport(session.read(review_prompt)), scrolled)
        session.resize(72, 86)
        session.read(review_prompt)
        session.send("8")
        session.read(group_prompt)
        session.send("s")
        session.read(group_prompt)
        session.send("u")
        session.read(group_prompt)
        session.send("b")
        revoked = session.read(review_prompt)
        self.assertIn("Group review: 0 approved · 2 require review", revoked)
        self.assertNotIn("✓ Approved", revoked)
        session.send("")
        session.read(plan_prompt)
        session.send("q")
        session.read("Batch cancelled.")
        if self.show_demo:
            for label, frame in (("Before approval", before), ("After approval", after), ("After revocation", revoked)):
                active = frame.split(REDRAW)[-1]
                print(f"\n=== {label} ===\n" + ESC.sub(
                    lambda match: match[0] if match[0].endswith("m") else "", active).replace("\r", ""))

    def test_fixture_capture(self):
        command = [sys.executable, str(Path(__file__).with_name("navigation_demo.py"))]
        env = {**self.env, "TERM": "xterm-256color", "GIT_PAGER": "cat"}
        session = Session(command, env, self.temp)
        self.addCleanup(session.close)
        captures = [("Initial plan", viewport(session.read("Selection [Q]:")))]
        transitions = (
            ("8", "Selection [B]:", "Group details"),
            ("w", "Selection [B]:", "Warning details"),
            ("b", "Selection [B]:", "Returned to group"),
            ("d", "Selection [B]:", "Complete diff"),
            ("b", "Selection [B]:", "Returned after diff"),
            ("a", "Approve this review-required group?", "Approval prompt"),
            ("y", "Selection [B]:", "Approved group"),
            ("b", "Selection [Q]:", "Restored plan"),
            ("q", "No changes were staged or committed by Git Smart.", "Normal buffer"),
        )
        for key, prompt, label in transitions:
            session.send(key)
            captures.append((label, viewport(session.read(prompt))))
        self.assertIn("8 logical change groups", captures[-2][1])
        self.assertIn("Execute eligible commits (8)", captures[-2][1])
        self.assertIn(LEAVE.encode(), session.output)
        if self.show_demo:
            for label, text in captures:
                print(f"\n=== {label} ===\n{text}")
