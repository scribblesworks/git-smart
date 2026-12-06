"""Terminal activity with one short-lived redraw worker per operation."""

import os
import sys
import threading
import time
from contextlib import contextmanager

BRAILLE = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
CLEAR = "\r\x1b[2K"
SAVE_TITLE = "\x1b[22;2t"
RESTORE_TITLE = "\x1b[23;2t"

THEME = {
    "repository": "Gathering intelligence",
    "add": "Investigating suspected KAOS",
    "batch": "CONTROL is preparing the mission",
    "commit": "Preparing the official report",
    "stage": "Securing the relevant evidence",
    "validate": "Verifying the mission briefing",
    "repair": "CONTROL is revising the operation",
    "execute": "Operation in progress",
    "remote": "Establishing contact with headquarters",
    "push": "Transmitting intelligence to headquarters",
}


SHORT_LABELS = {"add": "Smart add", "batch": "Batch plan", "commit": "Commit message"}


def elapsed_label(seconds):
    minutes, seconds = divmod(max(0, int(seconds)), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes:02}:{seconds:02}"


def title_stack_supported(env):
    # TERM=xterm-256color alone is often advertised by emulators with no
    # title stack. Multiplexers and remote shells can obscure the real terminal.
    if (any(env.get(key) for key in ("TMUX", "STY", "SSH_CONNECTION", "SSH_TTY", "WT_SESSION"))
            or env.get("TERM", "").startswith(("screen", "tmux"))):
        return False
    return bool(env.get("XTERM_VERSION") or env.get("VTE_VERSION")
                or env.get("TERM_PROGRAM") == "iTerm.app")


class Activity:
    def __init__(self, settings=None, *, enabled=False, stream=None, env=None,
                 clock=time.monotonic, delay=0.15, interval=0.12):
        values = settings or {}
        self.stream = stream if stream is not None else sys.stderr
        env = os.environ if env is None else env
        usable = (enabled and values.get("personality") != "silent"
                  and self.stream.isatty() and env.get("TERM", "") not in ("", "dumb"))
        self.inline = usable and values.get("spinner", True)
        self.title = usable and values.get("terminal_title", True) and title_stack_supported(env)
        self.elapsed = values.get("show_elapsed_time", True)
        self.themed = values.get("personality") == "agent86"
        self.clock, self.delay, self.interval = clock, delay, interval
        self.active = False
        encoding = (self.stream.encoding or "").lower().replace("-", "")
        unicode_ok = encoding == "utf8" and env.get("TERM") not in ("linux", "cons25")
        self.frames = BRAILLE if unicode_ok else "|/-" + chr(92)

    def width(self):
        try:
            return max(1, (os.get_terminal_size(self.stream.fileno()).columns or 80) - 1)
        except (AttributeError, OSError, ValueError):
            return 79

    def line(self, frame, label, theme, phase, detail, elapsed):
        width = self.width()
        elapsed = elapsed if len(elapsed) + 2 < width else ""
        room = width - len(elapsed)
        current = f"{frame} {label}"
        themed = f"{frame} {theme} | {label}" if theme != label else current
        details = detail.split(" / ") if detail else []
        essential = " | " + " / ".join(part for part in details if not part.startswith("timeout:")) if details else ""
        if len(themed + essential) <= room:
            current = themed
        elif theme != label and phase in SHORT_LABELS:
            abbreviated = f"{frame} {theme} | {SHORT_LABELS[phase]}"
            if len(abbreviated + essential) <= room:
                current = abbreviated
        if detail and len(current + " | " + detail) <= room:
            essential = " | " + detail
        return CLEAR + (current + essential)[:room] + elapsed

    def write(self, text):
        try:
            self.stream.write(text)
            self.stream.flush()
            return True
        except (OSError, UnicodeError, ValueError):
            return False

    @contextmanager
    def run(self, label, *, phase="", detail=""):
        if self.active or not (self.inline or self.title):
            yield lambda text: None
            return
        label = "".join(char for char in label if char.isprintable())
        stopped = threading.Event()
        start = self.clock()
        state = ["".join(char for char in detail if char.isprintable())]
        rendered = [False, False]

        def update(text):
            state[0] = "".join(char for char in text if char.isprintable())

        def animate():
            if stopped.wait(self.delay):
                return
            if self.title:
                rendered[1] = self.write(SAVE_TITLE)
            title_label = THEME.get(phase, label) if self.themed else label
            index = 0
            while not stopped.is_set():
                frame = self.frames[index % len(self.frames)]
                elapsed = f" | {elapsed_label(self.clock() - start)}" if self.elapsed else ""
                title_detail = f" | {label}" if title_label != label else ""
                updates = ""
                if rendered[1]:
                    updates += f"\x1b]2;{frame} git-smart | {title_label}{title_detail}{elapsed}\x1b\\"
                if self.inline:
                    updates += self.line(frame, label, title_label, phase, state[0], elapsed)
                    rendered[0] = True
                if not self.write(updates):
                    break
                index += 1
                stopped.wait(self.interval)

        self.active = True
        worker = threading.Thread(target=animate, name="git-smart-activity", daemon=True)
        try:
            worker.start()
            yield update
        finally:
            stopped.set()
            if worker.ident is not None:
                worker.join()
            self.active = False
            cleanup = (CLEAR if rendered[0] else "") + (RESTORE_TITLE if rendered[1] else "")
            if cleanup:
                self.write(cleanup)
