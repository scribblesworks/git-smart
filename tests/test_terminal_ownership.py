"""Controlling-PTY tests for native Git signing and publication helpers."""

import json
import re
import select
import subprocess
import termios

import test_git_smart
from test_screens import Session
from git_smart.activity import CLEAR, RESTORE_TITLE


class TerminalOwnershipTest(test_git_smart.GitFixture):
    def prepare(self, *, push=False):
        self.seed({"base": "initial\n"})
        self.write("a", "first change\n")
        self.write("b", "second change\n")
        self.mode.write_text("effort-demo")
        self.env.update(TERM="xterm", XTERM_VERSION="XTerm(test)", GPG_TTY="/fixture/original-tty")
        for key in ("TMUX", "SSH_CONNECTION", "SSH_TTY", "WT_SESSION", "STY"):
            self.env.pop(key, None)
        signer = self.write("ignored-tools/signer", """#!/bin/sh
[ "$GPG_TTY" = /fixture/original-tty ] || exit 12
cat >/dev/null
exec 3<>/dev/tty || exit 13
[ -t 3 ] || exit 14
printf 'Simulated pinentry — sign this commit? [y/N]: ' >&3
IFS= read -r answer <&3 || exit 15
[ "$answer" = y ] || exit 16
printf 'Signing accepted.\\n' >&3
printf '[GNUPG:] BEGIN_SIGNING H10\\n[GNUPG:] SIG_CREATED D 1 10 00 0 TEST\\n' >&2
printf '%s\\n' '-----BEGIN PGP SIGNATURE-----' '' 'fixture-signature' '-----END PGP SIGNATURE-----'
""")
        signer.chmod(0o755)
        self.git("config", "--local", "commit.gpgsign", "true")
        self.git("config", "--local", "gpg.program", str(signer))
        (self.work / ".git/info/exclude").write_text("ignored-tools/\n")
        if push:
            remote = self.temp / "remote.git"
            subprocess.run(["git", "init", "--bare", "-q", str(remote)], env=self.env, check=True)
            self.git("remote", "add", "origin", str(remote))
            self.git("push", "-u", "origin", "HEAD")
            hook = self.write(".git/hooks/pre-push", """#!/bin/sh
exec 3<>/dev/tty || exit 17
printf 'Simulated SSH — authorize publication? [y/N]: ' >&3
IFS= read -r answer <&3 || exit 18
[ "$answer" = y ] || exit 19
printf 'Publication authorized.\\n' >&3
""")
            hook.chmod(0o755)
            return remote

    def start(self, *args, shell_marker=False):
        command = [test_git_smart.ROOT / "bin/git-smart-batch", "--auto", *args]
        if shell_marker:
            command = ["sh", "-c", '"$@"; status=$?; printf "Fixture shell: terminal returned.\\n"; exit "$status"',
                       "fixture-shell", *command]
        return Session(command, self.env, self.work, height=32, width=90)

    def quiet_prompt(self, session, text):
        frame = session.read(text)
        self.assertFalse(select.select([session.fd], [], [], 0.45)[0], "unexpected terminal output during prompt")
        return frame

    def test_signing_and_push_prompts_own_terminal(self):
        remote = self.prepare(push=True)
        session = self.start("--push", shell_marker=True)
        try:
            first = self.quiet_prompt(session, "[y/N]: ")
            self.assertIn(RESTORE_TITLE, first)
            self.assertNotIn(CLEAR, first.split("Creating commit…")[-1])
            session.resize(25, 63)
            self.assertFalse(select.select([session.fd], [], [], 0.2)[0])
            session.send("y")
            second = self.quiet_prompt(session, "[y/N]: ")
            self.assertIn("Committed:", second)
            self.assertIn("[2/2]", second)
            session.send("y")
            push = self.quiet_prompt(session, "authorize publication? [y/N]: ")
            self.assertIn("Pushing to origin/", push)
            self.assertNotIn(CLEAR, push.split("Pushing to origin/")[-1])
            session.send("y")
            end = session.read("Publication pushed:")
            self.assertIn("Publication authorized.", end)
            for message in ("Enumerating objects:", "Counting objects:", "Compressing objects:",
                            "Writing objects:", "To ", "->"):
                self.assertIn(message, end)
            self.assertNotIn(CLEAR, end)
            session.read("Fixture shell: terminal returned.")
            session.read()
        finally:
            code = session.close()
        self.assertEqual(code, 0)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.git(
            "--git-dir", str(remote), "rev-parse", self.git("symbolic-ref", "HEAD").decode().strip()))
        self.assertIn(b"gpgsig -----BEGIN PGP SIGNATURE-----", self.git("cat-file", "commit", "HEAD"))
        self.assertEqual(self.git("config", "commit.gpgsign"), b"true\n")
        self.assertEqual(self.capture.with_suffix(".calls").read_text(), "call\n")
        if self.show_demo:
            text = session.output.decode(errors="replace")
            text = re.sub(r"\x1b\]2;[^\x1b]*\x1b\\|\x1b\[[0-9;?]*[A-Za-z]", "", text)
            print("\n".join(line for line in text.replace("\r", "\n").splitlines()
                            if line.strip() and "Backend: codex" not in line))

    def test_hook_uses_terminal_and_terminal_mode_is_restored(self):
        self.prepare()
        hook = self.write(".git/hooks/pre-commit", """#!/bin/sh
exec 3<>/dev/tty || exit 20
stty -echo <&3
printf 'Interactive commit hook: ' >&2
IFS= read -r answer <&3 || exit 21
test "$answer" = DECLINE_FIXTURE_HOOK && exit 22
exit 23
""")
        hook.chmod(0o755)
        session = self.start()
        try:
            frame = self.quiet_prompt(session, "Interactive commit hook: ")
            self.assertNotIn(CLEAR, frame.split("Creating commit…")[-1])
            self.assertFalse(termios.tcgetattr(session.fd)[3] & termios.ECHO)
            session.send("DECLINE_FIXTURE_HOOK")
            failed = session.read("Git commit failed")
            self.assertNotIn("DECLINE_FIXTURE_HOOK", failed)
            self.assertIn("\x1b[?25h", failed)
            self.assertTrue(termios.tcgetattr(session.fd)[3] & termios.ECHO)
            session.read()
        finally:
            code = session.close()
        self.assertEqual(code, 2)

    def test_signer_requiring_tty_fails_cleanly_in_json(self):
        self.prepare()
        result = subprocess.run([test_git_smart.ROOT / "bin/git-smart-batch", "--auto", "--json"],
                                cwd=self.work, env=self.env, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, start_new_session=True, timeout=10)
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("\x1b", result.stdout + result.stderr)
        data = json.loads(result.stdout)
        self.assertIn("Git commit failed", data["error"])
        self.assertIn("controlling TTY", data["error"])
        self.assertTrue(self.git("diff", "--cached", "--name-only"))

    def test_signing_rejection_and_interrupt_preserve_index(self):
        self.prepare()
        head = self.git("rev-parse", "HEAD")
        for reply, marker, expected in (("n", "Git commit failed", 2),
                                         ("\x03", "Batch interrupted", 130)):
            session = self.start()
            try:
                self.quiet_prompt(session, "sign this commit? [y/N]: ")
                session.send(reply, newline=reply != "\x03")
                session.read(marker)
                session.read()
            finally:
                code = session.close()
            self.assertEqual(code, expected)
            self.assertEqual(self.git("rev-parse", "HEAD"), head)
            self.assertTrue(self.git("diff", "--cached", "--name-only"))
