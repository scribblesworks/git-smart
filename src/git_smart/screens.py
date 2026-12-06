"""Own a terminal viewport during interactive review, with a plain fallback."""

import io
import os
import re
import select
import shutil
import sys
import termios
import tty
import unicodedata
from contextlib import contextmanager

from . import ui

ENTER = "\x1b[?1049h"
LEAVE = "\x1b[0m\x1b[?1049l"
REDRAW = "\x1b[H\x1b[2J"
TERMINALS = ("xterm", "tmux", "screen", "rxvt", "vte", "gnome", "alacritty", "kitty", "foot", "wezterm")
SGR = re.compile(r"\x1b\[[0-9;]*m")


def lines_at_width(text, width):
    """Split raw display lines at cell boundaries, preserving SGR colors."""
    for line in text.splitlines():
        cells = 0
        colors = []
        parts = []
        for token in re.split(r"(\x1b\[[0-9;]*m)", line):
            if SGR.fullmatch(token):
                if token in ("\x1b[0m", "\x1b[m"):
                    colors.clear()
                else:
                    colors.append(token)
                parts.append(token)
                continue
            for char in token.expandtabs(4):
                size = 0 if unicodedata.combining(char) else 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
                if cells and cells + size > width:
                    yield "".join(parts) + ("\x1b[0m" if colors else "")
                    parts, cells = list(colors), 0
                parts.append(char)
                cells += size
        yield "".join(parts) + ("\x1b[0m" if colors else "")


MOUSE_ON = "\x1b[?1000h\x1b[?1006h"
MOUSE_OFF = "\x1b[?1006l\x1b[?1000l"
ESCAPE = re.compile(rb"\x1b(?:\[[0-?]*[ -/]*[@-~]|O[A-Z])")
KEYS = {b"A": "up", b"B": "down", b"H": "home", b"F": "end",
        b"1~": "home", b"4~": "end", b"7~": "home", b"8~": "end",
        b"5~": "page-up", b"6~": "page-down"}


def scroll_action(sequence):
    if sequence.startswith(b"\x1b[<"):
        field = sequence[3:].split(b";", 1)[0]
        button = int(field) if len(field) <= 4 and field.isdigit() else -1
        if button >= 0 and sequence.endswith(b"M"):
            return {64: "wheel-up", 65: "wheel-down"}.get(button & ~28)
        return None
    key = sequence[2:]
    if key[-1:] in (b"A", b"B", b"H", b"F"):
        key = key[-1:]
    return KEYS.get(key)


def scroll_offset(action, offset, capacity, maximum):
    if action == "home":
        return 0
    if action == "end":
        return maximum
    delta = {"up": -1, "down": 1, "wheel-up": -3, "wheel-down": 3,
             "page-up": -max(1, capacity - 1), "page-down": max(1, capacity - 1)}
    return min(maximum, max(0, offset + delta.get(action, 0)))


class Screens:
    """Own the alternate buffer and terminal input only during review."""

    def __init__(self, style="screen", *, diff=None):
        self.diff_preferences = {} if diff is None else diff
        self.stream = sys.stdout
        self.supported = (self.stream.isatty() and sys.stdin.isatty()
                          and os.getenv("TERM", "").startswith(TERMINALS))
        self.enabled = style == "screen" and self.supported
        self.terminal = None
        self.offsets = {}
        self.pending = b""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def write(self, value):
        self.stream.write(value)
        self.stream.flush()

    def open(self, fd):
        if self.terminal is None:
            self.terminal = fd, termios.tcgetattr(fd)
            tty.setcbreak(fd)
            self.write(ENTER + MOUSE_ON)

    def close(self):
        if self.terminal is not None:
            fd, attrs = self.terminal
            self.terminal = None
            self.pending = b""
            try:
                self.write(MOUSE_OFF + LEAVE + "\x1b[?25h")
            finally:
                termios.tcsetattr(fd, termios.TCSANOW, attrs)

    @contextmanager
    def suspended(self):
        self.close()
        yield

    def size(self):
        try:
            size = os.get_terminal_size(self.stream.fileno())
        except OSError:
            size = shutil.get_terminal_size((80, 24))
        return size.columns or 80, size.lines or 24

    def layout(self, render, label, width, height, compact_actions):
        body, controls = io.StringIO(), io.StringIO()
        out = ui.Display(body, width=width, colors=ui.Display().colors, controls=controls)
        render(out)
        rows = list(lines_at_width(body.getvalue().strip("\n"), width))
        heading = rows[:1]
        rows = rows[1:]
        footer = list(lines_at_width(controls.getvalue().strip("\n"), width))
        prompt = list(lines_at_width(label, width))
        if len(prompt) > 2 or height < 8:
            prompt = ["Selection: "]
        available = height - len(heading) - len(prompt) - 2
        summary = list(lines_at_width(out.screen_summary, width))
        if summary and len(rows) + len(footer) > available and height >= 9:
            footer = [*summary, *footer]
        use_compact = len(footer) > max(0, available - 3)
        if use_compact:
            if compact_actions:
                rows = footer
            if out.action_keys:
                shortcuts = " ".join(out.action_keys)
                footer = [("Keys " + shortcuts)[:width - 4] + " · ?"]
            else:
                footer = []
        return heading, rows, footer, prompt, max(1, available - len(footer)), use_compact

    def ask(self, render, label, default="q", *, key=None):
        if not self.enabled:
            render(ui.Display())
            return ui.ask(label, default)
        fd = sys.stdin.fileno()
        key = key if key is not None else (render.__code__, label)
        typed = bytearray()
        dimensions = None
        view = None
        action_view = False
        dirty = True
        while True:
            columns, height = self.size()
            if columns < 16 or height < 5:
                with self.suspended():
                    render(ui.Display())
                    return ui.ask(label, default)
            self.open(fd)
            if dimensions != (columns, height) or view is None:
                dimensions = columns, height
                view = self.layout(render, label, columns - 1, height, action_view)
                dirty = True
            heading, rows, footer, prompt, capacity, compact = view
            offset_key = (key, action_view)
            maximum = max(len(rows) - capacity, 0)
            offset = min(self.offsets.get(offset_key, 0), maximum)
            self.offsets[offset_key] = offset
            if dirty and not self.pending:
                shown = rows[offset:offset + capacity]
                if maximum:
                    shown.extend([""] * (capacity - len(shown)))
                detail = f"Lines {offset + 1}–{offset + len(shown)} of {len(rows)}" if maximum else ""
                answer = ui.clean(typed.decode("utf-8", errors="ignore"))
                entered = answer[-max(1, columns - 2 - len(prompt[-1])):]
                self.write(REDRAW + "\n".join([*heading, *shown, detail, *footer, "", *prompt[:-1],
                                               prompt[-1] + entered]))
                dirty = False
            if not self.pending:
                if not select.select([fd], [], [], 0.15)[0]:
                    continue
                self.pending = os.read(fd, 4096)
                if not self.pending:
                    return "q"
            if self.pending.startswith(b"\x1b"):
                sequence = ESCAPE.match(self.pending)
                if sequence:
                    self.pending = self.pending[sequence.end():]
                    new_offset = scroll_offset(scroll_action(sequence[0]), offset, capacity, maximum)
                    self.offsets[offset_key] = new_offset
                    dirty = new_offset != offset
                    continue
                if len(self.pending) < 64 and select.select([fd], [], [], 0.04)[0]:
                    self.pending += os.read(fd, 4096)
                    continue
                self.pending = b""
                continue
            char, self.pending = self.pending[0], self.pending[1:]
            if char in (10, 13):
                return typed.decode("utf-8", errors="replace").strip() or default
            if char == 4 and not typed:
                return "q"
            if char == ord("?") and not typed and compact and footer:
                action_view = not action_view
                view = None
            elif char in (8, 127):
                if typed:
                    while len(typed) > 1 and typed[-1] & 0xc0 == 0x80:
                        typed.pop()
                    typed.pop()
            elif char == 21:
                typed.clear()
            elif char >= 32 and len(typed) < 8192:
                typed.append(char)
            dirty = True
