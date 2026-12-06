"""Hand the terminal to a native process without changing its environment."""

import os
import subprocess
import sys
import termios
from contextlib import ExitStack, contextmanager


@contextmanager
def external(*, activity=None, screens=None, restore_cursor=False):
    # Leave the active viewport after the animation worker has stopped.
    with ExitStack() as stack:
        if activity is not None:
            stack.enter_context(activity.suspended())
        if screens is not None:
            stack.enter_context(screens.suspended())
        sys.stdout.flush()
        sys.stderr.flush()
        tty = next((stream for stream in (sys.stdin, sys.stderr, sys.stdout) if stream.isatty()), None)
        fd, mode = None, None
        if tty is not None:
            try:
                fd = tty.fileno()
                mode = termios.tcgetattr(fd)
            except (OSError, ValueError, termios.error):
                pass
        try:
            yield
        finally:
            if mode is not None:
                try:
                    termios.tcsetattr(fd, termios.TCSANOW, mode)
                except (OSError, termios.error):
                    pass
            if screens is not None and screens.enabled:
                screens.write("\x1b[?25h")
            elif restore_cursor and sys.stderr.isatty() and os.getenv("TERM") not in (None, "", "dumb"):
                sys.stderr.write("\x1b[?25h")
                sys.stderr.flush()


def interactive_stderr():
    # Let native prompts reach the terminal. Keep remote diagnostics out of
    # redirected logs and preserve the caller's structured stdout.
    return None if sys.stderr.isatty() else subprocess.PIPE
