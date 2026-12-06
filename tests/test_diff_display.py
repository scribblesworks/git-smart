import json
import os
import re
import sys
from pathlib import Path
from unittest.mock import patch

import diff_demo
import test_git_smart
from test_screens import Session, viewport
from git_smart import diff_display, ui
from git_smart.cli import parser
from git_smart.config import ui_settings
from git_smart.screens import LEAVE, REDRAW, lines_at_width


class DiffDisplayTest(test_git_smart.GitFixture):
    def start(self, command, *, width=83, height=22, colors=True, extra=None):
        env = {**self.env, "TERM": "xterm-256color", "GIT_PAGER": "cat", **(extra or {})}
        if colors:
            env.pop("NO_COLOR", None)
        session = Session(command, env, self.work, height=height, width=width)
        self.addCleanup(session.close)
        return session

    def test_rendering_preserves_markers_canonical_patch_and_width(self):
        original = diff_demo.PATCH
        plain = diff_display.render(original)
        standard = diff_display.render(original, diff_display.FALLBACK)
        words = diff_display.render(original, diff_display.FALLBACK, word=True)
        self.assertIn("\x1b[31m-      APP_URL", standard)
        self.assertIn("\x1b[36m@@", standard)
        self.assertIn("\x1b[1;4mARCANE_", words)
        self.assertIn("\x1b[1;4m4", words)
        self.assertEqual(diff_display.SGR.sub("", words), plain)
        self.assertEqual(diff_display.SGR.sub("", standard), plain)
        for line in lines_at_width(words, 41):
            self.assertLessEqual(len(diff_display.SGR.sub("", line)), 41)
        self.assertEqual(original, diff_demo.PATCH)

    def test_config_precedence_and_preview_sanitization(self):
        config = {"ui": {"diff": {"style": "word", "color": "never"}}}
        with patch.dict(os.environ, {"GIT_SMART_DIFF_STYLE": "standard"}):
            options = parser("add").parse_args(["--word-diff", "--color", "--diff-renderer", "builtin"])
            appearance = ui_settings(options, config)
            self.assertEqual((appearance["diff.style"], appearance["diff.color"],
                              appearance["diff.renderer"]), ("word", "always", "builtin"))
        self.cli("batch", "config", "set", "ui.diff.style", "word")
        got = self.cli("batch", "config", "get", "ui.diff.style", "--json")
        self.assertEqual(json.loads(got.stdout)["value"], "word")
        self.cli("batch", "config", "reset", "ui.diff.style")
        got = self.cli("batch", "config", "get", "ui.diff.style", "--json")
        self.assertEqual(json.loads(got.stdout)["value"], "standard")
        text = ui.clean("@@ -0,0 +1 @@\n+\x1b[2Junsafe\x07\n")
        self.assertNotIn("\x1b[2J", diff_display.render(text, diff_display.FALLBACK))

    def test_styles_resize_and_keep_position_on_real_terminal(self):
        command = [sys.executable, Path(diff_demo.__file__)]
        session = self.start(command, height=28)
        prompt = "Selection [B]:"
        frames = [("Standard · 83 columns", session.read(prompt))]
        self.assertIn("Diff style: Standard", frames[0][1])
        self.assertIn("\x1b[31m-      APP_URL", frames[0][1])
        session.send("w")
        frames.append(("Word · same viewport", session.read(prompt)))
        self.assertIn("Diff style: Word", frames[-1][1])
        self.assertIn("\x1b[1;4mARCANE_", frames[-1][1])
        session.send("\x1b[B", newline=False)
        scrolled = session.read(prompt)
        self.assertIn("Lines 2–", viewport(scrolled))
        session.send("c")
        frames.append(("Plain · scroll position retained", session.read(prompt)))
        self.assertIn("Diff style: Plain", frames[-1][1])
        self.assertIn("Lines 2–", viewport(frames[-1][1]))
        self.assertNotIn("\x1b[31m", frames[-1][1])
        session.resize(23, 46)
        frames.append(("Plain · resized to 46 columns", session.read(prompt)))
        session.send("b")
        self.assertIn(LEAVE, session.read("Returned to shell."))
        if self.show_demo:
            for label, frame in frames:
                print(f"\n=== {label} ===\n" + frame.split(REDRAW)[-1].replace("\r", ""))

    def test_git_colors_no_color_and_local_pager_is_ignored(self):
        self.git("config", "color.diff.old", "magenta")
        self.git("config", "core.pager", "touch PAGER_WAS_EXECUTED")
        command = [sys.executable, Path(diff_demo.__file__), "auto"]
        for enabled in (True, False):
            session = self.start(command, colors=enabled)
            frame = session.read("Selection [B]:")
            self.assertEqual("\x1b[35m-      APP_URL" in frame, enabled)
            self.assertEqual("Diff style: Standard" in frame, enabled)
            session.send("b")
            session.read("Returned to shell.")
        self.assertFalse((self.work / "PAGER_WAS_EXECUTED").exists())

    def test_smart_add_shows_only_selected_hunk_and_uses_one_request(self):
        original = "refresh = False\n" + "keep\n" * 8 + "logging = 'quiet'\n"
        self.seed({"auth.py": original})
        self.write("auth.py", original.replace("False", "True").replace("quiet", "verbose"))
        output = self.terminal("add", [("Selection [Q]", "d"), ("Selection [B]", "w"),
                                       ("Selection [B]", "b"), ("Selection [Q]", "q")],
                               args=("--diff-renderer", "builtin"), code=130)
        self.assertIn("Proposed staging changes", output)
        self.assertIn("+refresh = True", output)
        self.assertNotIn("+logging = 'verbose'", output)
        self.assertEqual(self.capture.with_suffix(".calls").read_text(), "call\n")
        self.assertFalse(self.git("diff", "--cached"))

    def test_staged_diff_sanitizes_controls_and_keeps_index_unchanged(self):
        self.write("data.yaml", "name: \x1b[2Jfixture\x07\n")
        self.git("add", "data.yaml")
        before = self.git("diff", "--cached")
        session = self.start([test_git_smart.ROOT / "bin/git-smart-commit", "--diff-renderer", "builtin"])
        session.read("Selection [Q]:")
        session.send("d")
        frame = session.read("Selection [B]:").split(REDRAW)[-1]
        self.assertIn("Currently staged changes", frame)
        self.assertIn(r"\x1b[2Jfixture\x07", frame)
        self.assertNotIn("\x1b[2J", frame)
        session.send("b")
        session.read("Selection [Q]:")
        session.send("q")
        session.read("Commit cancelled.")
        self.assertEqual(self.git("diff", "--cached"), before)
        self.assertEqual(self.capture.with_suffix(".calls").read_text(), "call\n")

    def test_external_less_view_preserves_originating_diff(self):
        command = [sys.executable, Path(diff_demo.__file__)]
        session = self.start(command, extra={"GIT_PAGER": "less -R"}, height=34)
        session.read("Selection [B]:")
        session.send("p")
        external = session.read("(END)")
        self.assertIn(LEAVE, external)
        self.assertIn("ARCANE_APP_URL", external)
        session.send("q", newline=False)
        returned = session.read("Selection [B]:")
        self.assertIn("Proposed changes · Group [1]", returned)
        session.send("b")
        session.read("Returned to shell.")
        if self.show_demo:
            print("\n=== Explicit external pager · less -R ===\n" + external.replace("\r", ""))
