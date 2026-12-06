"""Terminal interaction and safe display of repository and model data."""

import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path
from tempfile import TemporaryDirectory

from . import commit
from .git import SmartError, decode
from .safety import safe_path



def clean(value):
    return "".join(char if char in "\n\t" or char.isprintable()
                   else ascii(char)[1:-1] for char in value)


def color(value, code):
    if sys.stdout.isatty() and "NO_COLOR" not in os.environ and os.getenv("TERM") != "dumb":
        return f"\033[{code}m{value}\033[0m"
    return value


def ask(label, default=""):
    try:
        return input(label).strip() or default
    except EOFError:
        return "q"


def external_pager(repo, value):
    command = decode(repo.git("var", "GIT_PAGER", check=False)).strip()
    if not command or command == "cat" or not sys.stdout.isatty():
        return False
    env = dict(os.environ)
    env.setdefault("LESS", "R")
    result = subprocess.run(["sh", "-c", command], cwd=repo.root,
                            input=clean(value).encode(), env=env, check=False)
    return result.returncode == 0


def pager(repo, value):
    if not external_pager(repo, value):
        print(clean(value))


def review_diff(screens, repo, value, title="Complete diff"):
    # Check whether an external pager exists before suspending the application.
    command = decode(repo.git("var", "GIT_PAGER", check=False)).strip()
    if command and command != "cat" and sys.stdout.isatty():
        with screens.suspended():
            if external_pager(repo, value):
                return
    def render(out):
        out.heading(title)
        out.blank()
        out.raw(value or "No diff available.")
        out.actions((("B", "Return"),))

    while screens.ask(render, "Selection [B]: ", "b", key=("diff", title)).lower() not in ("b", "q"):
        pass


def edit(repo, message):
    command = decode(repo.git("var", "GIT_EDITOR", check=False)).strip()
    if not command:
        raise SmartError("Git editor is unavailable.")
    with TemporaryDirectory(prefix="git-smart-editor-") as directory:
        path = Path(directory) / "COMMIT_EDITMSG"
        path.write_text(message, encoding="utf-8")
        result = subprocess.run(
            ["sh", "-c", command + ' "$@"', "git-smart-editor", str(path)], cwd=repo.root
        )
        if result.returncode:
            raise SmartError("Git editor failed.")
        return path.read_text(encoding="utf-8")


def active_commit(activity, label, repo, plan, message, *, output=None):
    results = []
    try:
        with activity.run(label):
            return commit.execute(repo, plan, message, output=results.append if output else None)
    finally:
        for result in results:
            output(result)


STYLES = {"heading": 1, "subject": 1, "key": 1, "file": 2,
          "review_number": "1;33", "blocked_number": "1;31", "dependency": 36,
          "INFO": 36, "ADVISORY": 36, "REVIEW_REQUIRED": 33, "BLOCKING": 31, "success": 32}
WARNING_LABELS = {
    "INFO": "Info", "ADVISORY": "Advisory", "REVIEW_REQUIRED": "Review required",
    "BLOCKING": "Blocked",
}


def count_label(count, singular, plural=None):
    return f"{count} {singular if count == 1 else plural or singular + 's'}"


def filename(path):
    path = safe_path(path)
    if path and all(c.isascii() and (c.isalnum() or c in "/._@+-[]") for c in path):
        return path
    return ascii(path)


class Display:
    """Width-aware, theme-native terminal typography."""

    def __init__(self, stream=None, width=None, *, colors=None, controls=None):
        self.stream = sys.stdout if stream is None else stream
        self.controls = controls
        self.action_keys = []
        self.screen_summary = ""
        self.width = width or shutil.get_terminal_size((80, 24)).columns
        self.colors = (self.stream.isatty() and "NO_COLOR" not in os.environ
                       and os.getenv("TERM") != "dumb") if colors is None else colors

    def style(self, value, role):
        return f"\x1b[{STYLES[role]}m{value}\x1b[0m" if self.colors and role in STYLES else value

    def blank(self):
        print(file=self.stream)

    def text(self, value, *, prefix="", indent=None, role="", prefix_role=""):
        value = " ".join(clean(value).split())
        indent = " " * len(prefix) if indent is None else indent
        lines = textwrap.TextWrapper(width=max(self.width, 16), initial_indent=prefix,
                                     subsequent_indent=indent, break_on_hyphens=False).wrap(value)
        for index, line in enumerate(lines or [prefix.rstrip()]):
            leader = prefix if index == 0 else indent
            content = line[len(leader):]
            rendered = self.style(leader, prefix_role) + self.style(content, role)
            print(rendered, file=self.stream)

    def heading(self, value, *, blank=False):
        if blank:
            self.blank()
        self.text(value, role="heading")

    def group_gap(self, index):
        self.blank()
        if index:
            encoding = getattr(self.stream, "encoding", None) or sys.stdout.encoding or "ascii"
            rule = "─"
            try:
                rule.encode(encoding)
            except UnicodeEncodeError:
                rule = "-"
            if os.getenv("TERM") == "dumb":
                rule = "-"
            print(self.style(rule * self.width, "file"), file=self.stream)
            self.blank()

    def group_heading(self, number, subject, *, width=3, status=""):
        prefix = f"{f'[{number}]':<{width}} "
        role = {"review": "review_number", "blocked": "blocked_number"}.get(status, "key")
        self.text(subject, prefix=prefix, indent=" " * len(prefix), role="subject", prefix_role=role)

    def raw(self, value):
        print(clean(value), file=self.stream)

    def warning(self, severity, explanation, *, indent="", resolution=""):
        prefix = indent + WARNING_LABELS[severity] + ": "
        self.text(safe_path(explanation), prefix=prefix, indent=indent + "  ", prefix_role=severity)
        if resolution:
            self.text(safe_path(resolution), prefix=indent + "  ", role="file")

    def actions(self, actions):
        if self.controls is not None:
            self.action_keys.extend(key for key, _ in actions)
            Display(self.controls, self.width, colors=self.colors).actions(actions)
            return
        self.heading("Available actions", blank=True)
        self.blank()
        for key, label in actions:
            recommended = key == "A" and label.startswith("Execute eligible")
            self.text(label, prefix=f"  [{key}]  ", prefix_role="key",
                      role="subject" if recommended else "")
        self.blank()

    def metrics(self, pairs):
        width = max(len(label) for label, _ in pairs)
        levels = {"Requires review": "REVIEW_REQUIRED", "Withheld paths": "REVIEW_REQUIRED",
                  "Blocked": "BLOCKING", "Groups failed": "BLOCKING",
                  "Awaiting prerequisites": "dependency", "Commits created": "success"}
        for label, value in pairs:
            self.text(str(value), prefix=f"  {label:<{width}}  ", role=levels.get(label, "") if value else "")


def remark(message, *, flush=False):
    print(color(message, 2), flush=flush)
