"""Repository discovery and Git snapshots."""

import os
import subprocess
from pathlib import Path

from .terminal import interactive_stderr


class SmartError(Exception):
    """An error safe to display to the user."""

    def __init__(self, message, *, code="repository-state", category="repository_state"):
        super().__init__(message)
        self.code = code
        self.category = category


def run_git(args, *, cwd=None, data=None, index=None, check=True, literal=True,
            interactive=False, local_objects=False, live_output=False):
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0")
    if local_objects:
        env.update(GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="")
    if index is not None:
        env["GIT_INDEX_FILE"] = os.fspath(index)
    if not literal:
        for key in ("GIT_LITERAL_PATHSPECS", "GIT_GLOB_PATHSPECS",
                    "GIT_NOGLOB_PATHSPECS", "GIT_ICASE_PATHSPECS"):
            env.pop(key, None)
    pathspec_options = ["--literal-pathspecs"] if literal else []
    result = subprocess.run(
        ["git", *pathspec_options, *args], cwd=cwd, env=env,
        input=data, stdout=None if live_output else subprocess.PIPE,
        stderr=None if live_output else interactive_stderr() if interactive else subprocess.PIPE,
    )
    if check and result.returncode:
        raise SmartError(f"Git {args[0]} failed (exit {result.returncode}).")
    return result


class Repo:
    def __init__(self):
        self.root = Path(os.fsdecode(
            run_git(["rev-parse", "--show-toplevel"]).stdout.removesuffix(b"\n")
        ))
        index = run_git(["rev-parse", "--path-format=absolute", "--git-path", "index"])
        self.index = Path(os.fsdecode(index.stdout.removesuffix(b"\n")))

    def git(self, *args, **kwargs):
        kwargs.setdefault("index", self.index)
        return run_git(args, cwd=self.root, **kwargs).stdout

    def revision(self, ref):
        return self.git("rev-parse", "--verify", "-q", ref, check=False).strip()

    def index_bytes(self):
        try:
            return self.index.read_bytes()
        except FileNotFoundError:
            return None

    def check_state(self):
        for state in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD",
                      "rebase-apply", "rebase-merge", "sequencer", "BISECT_START"):
            path = self.git("rev-parse", "--path-format=absolute", "--git-path", state)
            if Path(os.fsdecode(path.removesuffix(b"\n"))).exists():
                raise SmartError(f"Finish the Git operation marked by {state} first.")
        if self.git("ls-files", "--unmerged", "-z"):
            raise SmartError("Resolve index conflicts first.")

    def diff(self, *args, **kwargs):
        return self.git(
            "-c", "diff.mnemonicPrefix=false", "-c", "diff.noprefix=false",
            "-c", "diff.autoRefreshIndex=false",
            "diff", "--no-ext-diff", "--no-textconv", "--no-color",
            "--no-renames", "--src-prefix=a/", "--dst-prefix=b/",
            "--ignore-submodules=none", *args, **kwargs,
        )

    def paths(self, *args, **kwargs):
        return [os.fsdecode(path) for path in self.git(*args, **kwargs).split(b"\0") if path]


def decode(data):
    return data.decode("utf-8", "backslashreplace")
