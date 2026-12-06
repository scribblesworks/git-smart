"""Analyze the commit Git would create from the current index."""

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from .git import SmartError, decode
from .terminal import interactive_stderr

TYPES = "feat|fix|refactor|perf|docs|test|build|ci|chore|style|revert"
HEADER = re.compile(rf"(?:{TYPES})(?:\([^()\s:]+\))?!?: \S.*")


@dataclass(frozen=True)
class CommitPlan:
    head: bytes
    branch: bytes
    index: bytes | None
    diff: bytes
    paths: tuple[str, ...]
    published: bool
    amend: bool

    @classmethod
    def capture(cls, repo, amend):
        repo.check_state()
        head = repo.revision("HEAD")
        branch = repo.git("symbolic-ref", "-q", "HEAD", check=False)
        index = repo.index_bytes()
        base = []
        published = False
        if amend:
            if not head:
                raise SmartError("There is no commit to amend.")
            parents = repo.git("rev-list", "--parents", "-n", "1", "HEAD").split()
            if len(parents) > 2:
                raise SmartError("Amending merge commits is unsupported.")
            parent = parents[1] if len(parents) == 2 else repo.git(
                "hash-object", "-t", "tree", "--stdin", data=b""
            ).strip()
            base = [parent.decode()]
            published = bool(repo.git("for-each-ref", "--contains", "HEAD", "refs/remotes"))
        diff = repo.diff("--cached", "--patch", "--submodule=short", *base, "--")
        paths = tuple(os.fsdecode(path) for path in repo.diff(
            "--cached", "--name-only", "-z", *base, "--"
        ).split(b"\0") if path)
        if index != repo.index_bytes() or head != repo.revision("HEAD"):
            raise SmartError("Repository changed during analysis. Reanalyze.")
        return cls(head, branch, index, diff, paths, published, amend)

    def context(self, repo):
        history = repo.git("log", "-12", "--format=%s", check=False) if self.head else b""
        return {"staged_diff": decode(self.diff), "recent_subjects": decode(history),
                "paths": self.paths, "amend": self.amend}


def message(response):
    scope = response["scope"]
    subject = response["subject"]
    breaking = response["breaking_change"].strip()
    if (scope and not re.fullmatch(r"[^()\s:!]+", scope)
            or "\n" in subject or subject != subject.strip()
            or "\n" in breaking):
        raise SmartError("AI response contains an invalid scope, subject, or breaking change.")
    header = response["type"] + (f"({scope})" if scope else "") + ("!" if breaking else "")
    parts = [f"{header}: {subject}"]
    if response["body"].strip():
        parts.append(response["body"].strip())
    footers = list(response["footers"])
    if any(not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]*: \S[^\n]*", item)
           or item.lower().startswith("breaking-change:") for item in footers):
        raise SmartError("AI response contains an invalid commit footer.")
    if breaking:
        footers.insert(0, f"BREAKING CHANGE: {breaking}")
    if footers:
        parts.append("\n".join(footers))
    return validate_message("\n\n".join(parts))


def validate_message(value):
    value = value.strip()
    first, _, body = value.partition("\n")
    if not HEADER.fullmatch(first) or len(first) > 100 or (body and not body.startswith("\n")):
        raise SmartError("Commit message must have a Conventional Commit header up to 100 characters and a blank line before the body.")
    if re.search(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff]", value):
        raise SmartError("Commit message contains control characters.")
    return value + "\n"


def execute(repo, plan, proposed, *, output=None):
    """Run native Git with the approved snapshot and commit message."""
    proposed = validate_message(proposed)
    if CommitPlan.capture(repo, plan.amend) != plan:
        raise SmartError("Repository changed since analysis. Reanalyze.")
    # Git reads the message from a private file and keeps its normal stdin.
    with TemporaryDirectory(prefix="git-smart-message-") as directory:
        message = Path(directory) / "message"
        message.write_text(proposed, encoding="utf-8")
        result = subprocess.run(
            ["git", "commit", *(["--amend"] if plan.amend else []), "-F", str(message)],
            cwd=repo.root, env=dict(os.environ, GIT_INDEX_FILE=os.fspath(repo.index)),
            stdout=subprocess.PIPE, stderr=interactive_stderr(),
        )
    if output:
        output(result)
    if result.returncode:
        raise SmartError(f"Git commit failed (exit {result.returncode}). Check signing and hooks. "
                         "Terminal authentication may require a controlling TTY.")
    head = repo.revision("HEAD").decode()
    actual = decode(repo.git("log", "-1", "--format=%B")).strip() + "\n"
    return head, actual
