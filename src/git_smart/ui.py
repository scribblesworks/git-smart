"""Terminal interaction and safe display of repository and model data."""

import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from . import commit
from .git import SmartError, decode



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


def pager(repo, value):
    value = clean(value)
    command = decode(repo.git("var", "GIT_PAGER", check=False)).strip()
    if command and command != "cat" and sys.stdout.isatty():
        subprocess.run(["sh", "-c", command], cwd=repo.root, input=value.encode(), check=False)
    else:
        print(value)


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
        with activity.run(label, phase="execute"):
            return commit.execute(repo, plan, message, output=results.append if output else None)
    finally:
        for result in results:
            output(result)
