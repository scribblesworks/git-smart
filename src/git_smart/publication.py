"""Preview and publish one branch with native non-forced Git push."""

import re
from contextlib import nullcontext
from dataclasses import dataclass, field

from .git import SmartError, decode, run_git


@dataclass(frozen=True)
class Destination:
    remote: str
    branch: bytes
    ref: str
    upstream: bool
    url: str = field(repr=False)

    def label(self):
        return f"{self.remote}/{self.ref.removeprefix('refs/heads/')}"


def destination(repo, remote, set_upstream):
    branch = repo.git("symbolic-ref", "-q", "HEAD", check=False).strip()
    if not branch.startswith(b"refs/heads/"):
        raise SmartError("Publication requires a checked-out local branch.")
    if remote.startswith("-") or remote not in decode(repo.git("remote")).splitlines():
        raise SmartError("The selected Git remote does not exist.")
    name = decode(branch.removeprefix(b"refs/heads/"))
    remotes = repo.git("config", "--get-all", f"branch.{name}.remote", check=False).splitlines()
    refs = repo.git("config", "--get-all", f"branch.{name}.merge", check=False).splitlines()
    if not remotes and not refs and set_upstream:
        ref = decode(branch)
    elif len(remotes) != 1 or len(refs) != 1:
        raise SmartError("A single upstream is required. Use --set-upstream for a branch without one.")
    elif decode(remotes[0]) != remote:
        raise SmartError("The selected remote differs from the upstream remote. Explicitly select the upstream remote.")
    else:
        ref = decode(refs[0])
    if not ref.startswith("refs/heads/") or run_git(
        ["check-ref-format", ref], cwd=repo.root, check=False
    ).returncode:
        raise SmartError("The upstream destination is not a valid branch ref.")
    urls = repo.git("remote", "get-url", "--push", "--all", remote).splitlines()
    if len(urls) != 1 or not urls[0]:
        raise SmartError("Publication requires exactly one configured push URL.")
    return Destination(remote, branch, ref, bool(remotes), decode(urls[0]))


def advertised(repo, target):
    result = run_git(["ls-remote", "--refs", "--exit-code", "--", target.url, target.ref],
                     cwd=repo.root, check=False)
    if result.returncode == 2:
        return b""
    if result.returncode:
        raise SmartError("Could not inspect the remote branch. Check Git authentication and connectivity.")
    fields = result.stdout.rstrip(b"\n").split(b"\t")
    if (len(fields) != 2 or fields[1] != target.ref.encode()
            or not re.fullmatch(rb"[a-f0-9]{40}|[a-f0-9]{64}", fields[0])):
        raise SmartError("Remote returned an unexpected branch advertisement.")
    return fields[0]


def outgoing(repo, base, head):
    if base:
        result = run_git(["merge-base", "--is-ancestor", base.decode(), head.decode()],
                         cwd=repo.root, check=False) if head else None
        if not result or result.returncode:
            raise SmartError("Remote tip is not a known ancestor of the local branch. Review divergence manually.")
    if not head:
        return []
    revisions = [head.decode()] + (["^" + base.decode()] if base else [])
    return decode(repo.git("log", "--reverse", "--format=%H %s", *revisions, "--")).splitlines()


def publish(repo, target, expected_base, head, set_upstream, *,
            validation_context=nullcontext, push_context=nullcontext):
    with validation_context():
        if destination(repo, target.remote, set_upstream) != target or repo.revision("HEAD") != head:
            raise SmartError("Publication target or local HEAD changed. Review the branch before pushing.")
        if advertised(repo, target) != expected_base:
            raise SmartError("Remote changed after publication review. Review the outgoing commits again.")
    if not expected_base and not set_upstream:
        raise SmartError("Remote branch is missing. Use --set-upstream to authorize creation.")
    with push_context():
        result = run_git(
            ["-c", f"remote.{target.remote}.mirror=false", "-c", "push.pushOption=",
             "push", "--porcelain", "--no-force", "--no-follow-tags", "--recurse-submodules=no",
             "--", target.remote, f"{head.decode()}:{target.ref}"],
            cwd=repo.root, check=False,
        )
    if result.returncode:
        raise SmartError("Git push failed or was rejected. Check the remote, authentication and pre-push hook.")
    with validation_context():
        if advertised(repo, target) != head:
            raise SmartError("Git reported a successful push but the remote tip could not be verified.")
    if set_upstream and not target.upstream:
        result = run_git(
            ["branch", "--set-upstream-to", target.label(),
             decode(target.branch.removeprefix(b"refs/heads/"))], cwd=repo.root, check=False
        )
        if result.returncode:
            raise SmartError("Push verified, but Git could not configure upstream tracking.")
