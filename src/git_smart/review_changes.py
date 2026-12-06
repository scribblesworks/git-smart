"""Construct and validate worktree-only remediation patches."""

import difflib
import os
import re

from .git import SmartError
from .review import parent_fd, working_file
from .safety import sensitive_filename

PATH = re.compile(r"[A-Za-z0-9_.@+-]+(?:/[A-Za-z0-9_.@+-]+)*")
PROTECTED = {".git", ".gitconfig", ".gitmodules", ".gitattributes", "git-smart-session.json"}


def supports(path):
    return (PATH.fullmatch(path) and not any(part.casefold() in PROTECTED or part.casefold().endswith(".git")
                                              or part in (".", "..")
                                              for part in path.split("/"))
            and (path == ".env.example" or not sensitive_filename(path, ())))


def diff(edits):
    result = []
    for edit in edits:
        if not supports(edit.path):
            raise SmartError("This path cannot be changed by repository remediation.")
        old = "/dev/null" if edit.before is None else "a/" + edit.path
        result.append(f"diff --git a/{edit.path} b/{edit.path}\n")
        if edit.before is None:
            result.append("new file mode 100644\n")
        for line in difflib.unified_diff((edit.before or "").splitlines(keepends=True),
                                         edit.after.splitlines(keepends=True), old, "b/" + edit.path,
                                         n=max(len((edit.before or "").splitlines()), len(edit.after.splitlines()))):
            result.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    return "".join(result)


def apply(repo, edits, limit):
    repo.check_state()
    if len({edit.path for edit in edits}) != len(edits):
        raise SmartError("Selected fixes overlap. Apply one fix per file, then review again.")
    patch = diff(edits).encode()
    if not patch:
        raise SmartError("Select a proposed fix first.")
    for edit in edits:
        try:
            if edit.before is None:
                fd, name = parent_fd(repo.root, edit.path)
                try:
                    try:
                        os.stat(name, dir_fd=fd, follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    raise SmartError("A proposed new file already exists. Review again.")
                finally:
                    os.close(fd)
            actual, _ = working_file(repo.root, edit.path, limit)
        except (OSError, ValueError) as exc:
            raise SmartError("A proposed file changed or is no longer a regular file. Review again.") from exc
        if actual != edit.before:
            raise SmartError("The working tree changed after review. Review again before applying.")
    index = repo.index_bytes()
    repo.git("apply", "--check", "--whitespace=nowarn", "-", data=patch)
    # --index and --cached are deliberately absent. Git verifies the context
    # again during the real application and rejects symlink traversal.
    repo.git("apply", "--whitespace=nowarn", "-", data=patch)
    if repo.index_bytes() != index:
        raise SmartError("The index changed concurrently. Check the current Git state.")
    for edit in edits:
        if working_file(repo.root, edit.path, limit)[0] != edit.after:
            raise SmartError("Applied content differs from the approved fix. Inspect the working tree.")
