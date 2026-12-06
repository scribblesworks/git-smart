"""Own a terminal viewport during interactive review, with a plain fallback."""

import io
import os
import re
import select
import shutil
import sys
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


class Screens:
    """Draw only on the alternate buffer. Do not change terminal input modes."""

    def __init__(self, style="screen"):
        self.stream = sys.stdout
        self.enabled = (style == "screen" and self.stream.isatty() and sys.stdin.isatty()
                        and os.getenv("TERM", "").startswith(TERMINALS))
        self.active = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def write(self, value):
        self.stream.write(value)
        self.stream.flush()

    def close(self):
        if self.active:
            self.active = False
            self.write(LEAVE)

    @contextmanager
    def suspended(self):
        self.close()
        yield
        # Enter again only when the next view is actually drawn.

    def size(self):
        try:
            size = os.get_terminal_size(self.stream.fileno())
        except OSError:
            size = shutil.get_terminal_size((80, 24))
        return size.columns or 80, size.lines or 24

    def ask(self, render, label, default="q"):
        if not self.enabled:
            render(ui.Display())
            return ui.ask(label, default)
        fd = sys.stdin.fileno()
        page = 0
        last_size = None
        pages = 1
        while True:
            columns, height = self.size()
            # An exceptionally small viewport cannot show content plus a prompt.
            # Show the full screen in the normal buffer until the next usable draw.
            if columns < 16 or height < 5:
                with self.suspended():
                    render(ui.Display())
                    return ui.ask(label, default)
            if (columns, height) != last_size:
                if not self.active:
                    self.active = True
                    self.write(ENTER)
                width = columns - 1
                buffer = io.StringIO()
                render(ui.Display(buffer, width=width, colors=ui.Display().colors))
                rows = list(lines_at_width(buffer.getvalue(), width))
                prompt = list(lines_at_width(label, width))
                if len(prompt) >= height - 2:
                    prompt = ["Selection: "]
                capacity = max(1, height - len(prompt) - 2)
                pages = max(1, (len(rows) + capacity - 1) // capacity)
                page = min(page, pages - 1)
                shown = rows[page * capacity:(page + 1) * capacity]
                if pages > 1:
                    footer = f"Page {page + 1}/{pages}  + next  - previous"
                    if len(footer) > width:
                        footer = f"{page + 1}/{pages}  +/-"
                    shown.extend(("", footer))
                self.write(REDRAW + "\n".join([*shown, *prompt]))
                last_size = (columns, height)
            if not select.select([fd], [], [], 0.15)[0]:
                continue
            raw = os.read(fd, 4096)
            if not raw:
                return "q"
            answer = raw.decode(sys.stdin.encoding or "utf-8", errors="replace").strip()
            if pages > 1 and answer in ("+", "-"):
                page = min(pages - 1, max(0, page + (1 if answer == "+" else -1)))
                last_size = None
                continue
            return answer or default
