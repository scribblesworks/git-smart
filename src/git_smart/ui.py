"""Terminal interaction and safe display of repository and model data."""

import os
from functools import lru_cache
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path
from tempfile import TemporaryDirectory

from . import commit, diff_display
from .git import SmartError, decode
from .safety import safe_path
from .terminal import external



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


def configured_pager(repo):
    # Shell commands from repository-local pager settings are not trusted.
    if "GIT_PAGER" in os.environ:
        return os.environ["GIT_PAGER"].strip()
    configured = repo.git("config", "--global", "--get", "core.pager", check=False)
    return decode(configured).strip() if configured else os.getenv("PAGER", "").strip()


def external_pager(repo, value, *, screens=None, command=None):
    if command is None:
        command = configured_pager(repo)
        value = clean(value)
    if not command or command == "cat" or not sys.stdout.isatty() or os.getenv("TERM") in (None, "", "dumb"):
        return False
    env = dict(os.environ)
    env.setdefault("LESS", "R")
    with external(screens=screens, restore_cursor=True):
        result = subprocess.run(["sh", "-c", command], cwd=repo.root,
                                input=value.encode(), env=env, check=False)
    return result.returncode == 0


def selected_diff(patch, additions):
    """Show untracked text as additions without constructing an operational patch."""
    sections = [decode(patch)] if patch else []
    for unit in additions:
        path = filename(unit.path)
        content = decode(unit.preview)
        lines = content.removesuffix("\n").split("\n")
        header = f"diff --git /dev/null {path}\n--- /dev/null\n+++ {path}"
        if not content or unit.preview == b"[binary content omitted]":
            detail = "Binary files differ" if content else "new file mode (empty file)"
            sections.append(f"{header}\n{detail}\n")
            continue
        body = "\n".join("+" + line for line in lines)
        suffix = "" if content.endswith("\n") else "\n\\ No newline at end of file"
        sections.append(f"{header}\n@@ -0,0 +1,{len(lines)} @@\n{body}{suffix}\n")
    return "".join(sections)


def review_diff(screens, repo, value, title="Complete diff", *, changes=True, local_only=False):
    preferences = screens.diff_preferences
    value = "\n".join(line.expandtabs(4) for line in clean(safe_path(value)).split("\n"))
    supported = screens.supported
    color_allowed = supported and "NO_COLOR" not in os.environ
    renderer = preferences.get("renderer", "auto")
    command = configured_pager(repo) if supported and not local_only else ""
    pager_available = bool(command and command != "cat")
    colors = None
    git_colors = True
    if changes and color_allowed and preferences.get("color", "auto") == "auto":
        git_colors = repo.git("config", "--get-colorbool", "color.diff", "true", check=False).strip() != b"false"

    def appearance():
        nonlocal colors
        color = preferences.get("color", "auto")
        enabled = changes and color_allowed and (color == "always" or (color == "auto" and git_colors))
        if enabled and colors is None:
            colors = diff_display.palette(repo)
        word = preferences.get("style", "standard") == "word"
        mode = "Plain" if not enabled else "Word" if word else "Standard"
        return mode, diff_display.render(value, colors if enabled else None, word=word) if changes else value

    if pager_available and renderer != "builtin":
        if external_pager(repo, appearance()[1], screens=screens, command=command):
            return

    while True:
        mode, body = appearance()

        def render(out):
            out.heading(title)
            out.blank()
            # Only the display renderer can add trusted SGR sequences.
            print(body or "No diff available.", file=out.stream)
            actions = []
            if changes:
                out.control_text(f"Diff style: {mode}")
                actions.extend((("W", "Toggle word highlighting"), ("C", "Toggle color")))
            if pager_available:
                actions.append(("P", "Open external pager"))
            out.actions([*actions, ("B", "Return")])

        answer = screens.ask(render, "Selection [B]: ", "b", key=("diff", title)).lower()
        if answer in ("b", "q"):
            return
        if changes and answer == "w":
            preferences["style"] = "standard" if preferences.get("style") == "word" else "word"
        elif changes and answer == "c":
            preferences["color"] = "always" if mode == "Plain" else "never"
        elif pager_available and answer == "p":
            external_pager(repo, body, screens=screens, command=command)


def edit(repo, message, *, screens=None):
    command = decode(repo.git("var", "GIT_EDITOR", check=False)).strip()
    if not command:
        raise SmartError("Git editor is unavailable.")
    with TemporaryDirectory(prefix="git-smart-editor-") as directory:
        path = Path(directory) / "COMMIT_EDITMSG"
        path.write_text(message, encoding="utf-8")
        with external(screens=screens, restore_cursor=True):
            result = subprocess.run(
                ["sh", "-c", command + ' "$@"', "git-smart-editor", str(path)], cwd=repo.root
            )
        if result.returncode:
            raise SmartError("Git editor failed.")
        return path.read_text(encoding="utf-8")


def create_commit(activity, repo, plan, message, *, status="", output=None):
    with external(activity=activity, restore_cursor=output is not None):
        if status:
            Display().text(status)
            sys.stdout.flush()
        return commit.execute(repo, plan, message, output=output)


STYLES = {"heading": 1, "subject": 1, "key": 1, "file": 2,
          "review_number": "1;33", "approved_number": "1;32", "blocked_number": "1;31",
          "skipped_subject": "2;9",
          "acknowledged": "2;9", "dependency": 36,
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



@lru_cache(maxsize=1)
def supports_strikethrough(term):
    if not term or term == "dumb":
        return False
    try:
        import curses
    except ImportError:
        return False
    try:
        curses.setupterm(term=term)
        return curses.tigetstr("smxx") == b"\x1b[9m"
    except (OSError, curses.error):
        return False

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
        role = {"review": "review_number", "approved": "approved_number", "blocked": "blocked_number",
                "skipped": "file"}.get(status, "key")
        strike = status == "skipped" and self.colors and supports_strikethrough(os.getenv("TERM"))
        self.text(subject, prefix=prefix, indent=" " * len(prefix),
                  role="skipped_subject" if strike else "subject", prefix_role=role)

    def selection_badge(self, *, skipped=False, approved=False, indent="    "):
        if not (skipped or approved):
            return
        symbol, label = ("⊘", "Skipped by user") if skipped else ("✓", "Approved")
        encoding = getattr(self.stream, "encoding", None) or sys.stdout.encoding or "ascii"
        try:
            symbol.encode(encoding)
        except UnicodeEncodeError:
            symbol = ""
        self.text(f"{symbol} {label}" if symbol else f"[{label}]", prefix=indent,
                  role="file" if skipped else "success")

    def raw(self, value):
        print(clean(value), file=self.stream)

    def warning(self, severity, explanation, *, indent="", resolution="", approved=False, acknowledged_only=False):
        label = WARNING_LABELS[severity]
        if approved and severity == "REVIEW_REQUIRED":
            strike = self.colors and supports_strikethrough(os.getenv("TERM"))
            if not strike:
                label += " (acknowledged)"
            encoding = getattr(self.stream, "encoding", None) or sys.stdout.encoding or "ascii"
            status = "Acknowledged" if acknowledged_only else "Approved"
            try:
                "✓".encode(encoding)
                badge = f"✓ {status}"
            except UnicodeEncodeError:
                badge = f"[{status}]"
            role = "acknowledged" if strike else "file"
            if len(indent + label + "  " + badge) <= self.width:
                print(indent + self.style(label, role) + "  " + self.style(badge, "success"), file=self.stream)
            else:
                self.text(label, prefix=indent, role=role)
                self.text(badge, prefix=indent + "  ", role="success")
            self.text(safe_path(explanation), prefix=indent + "  ")
        else:
            self.text(safe_path(explanation), prefix=indent + label + ": ",
                      indent=indent + "  ", prefix_role=severity)
        if resolution:
            self.text(safe_path(resolution), prefix=indent + "  ", role="file")

    def control_text(self, value):
        if self.controls is None:
            self.blank()
            self.text(value)
        else:
            Display(self.controls, self.width, colors=self.colors).text(value)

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
