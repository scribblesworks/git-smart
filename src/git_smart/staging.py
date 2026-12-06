"""Create staging units from Git patches and publish a validated index."""

import hashlib
import os
import re
import stat
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from .git import SmartError, decode

HUNK = re.compile(rb"(?m)^@@ -(\d+)(?:,(\d+))? \+\d+(?:,(\d+))? @@[^\n]*\n")


@dataclass(frozen=True)
class Unit:
    id: str
    path: str
    kind: str
    preview: bytes
    patch: bytes = b""
    header: bytes = b""
    position: int = 0
    raw_digest: bytes = b""


def identify(path, kind, patch):
    digest = hashlib.sha256(os.fsencode(path) + b"\0" + patch).hexdigest()[:24]
    return f"{kind}-{digest}"


def tracked_units(repo, path):
    patch = repo.diff("--patch", "--binary", "--full-index", "--unified=0",
                      "--inter-hunk-context=0", "--submodule=short", "--", path)
    if not patch:
        return []
    if re.search(rb"(?m)^(?:(?:old |new |deleted file |new file )mode 160000|index [^\n]+ 160000)$", patch):
        raise SmartError("A changed submodule requires manual staging.")
    hunks = list(HUNK.finditer(patch))
    header = patch[:hunks[0].start()] if hunks else patch
    if not hunks or re.search(rb"(?m)^(?:(?:old mode|new mode|deleted file mode|new file mode) [0-9]+|index .* 120000)$", header):
        preview = patch.split(b"\nGIT binary patch\n", 1)[0]
        return [Unit(identify(path, "file", patch), path, "file", preview, patch)]
    # Index object IDs describe the full working-tree result and do not belong
    # in a patch that applies only some hunks.
    header = re.sub(rb"(?m)^index [^\n]+\n", b"", header)
    units = []
    for position, hunk in enumerate(hunks):
        end = hunks[position + 1].start() if position + 1 < len(hunks) else len(patch)
        chunk = patch[hunk.start():end]
        units.append(Unit(identify(path, "hunk", chunk), path, "hunk", chunk,
                          chunk, header, position))
    return units


def untracked_unit(repo, path, limit):
    target = repo.root / path
    mode = target.lstat().st_mode
    if stat.S_ISLNK(mode):
        content = os.fsencode(os.readlink(target))
    elif stat.S_ISREG(mode):
        fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise SmartError("Untracked path changed type. Reanalyze.")
            content = stream.read(limit + 1)
        if len(content) > limit:
            raise SmartError("An untracked file exceeds the context limit. Review and stage it manually.",
                             code="context-limit", category="context_limitations")
    else:
        raise SmartError("An untracked directory or special file requires manual review.")
    preview = b"[binary content omitted]" if b"\0" in content else content
    fingerprint = str(mode).encode() + b"\0" + content
    return Unit(identify(path, "new", fingerprint), path, "new", preview,
                raw_digest=hashlib.sha256(content).digest())


def scope_options(excluded):
    scope = ["--", *(
        ":(exclude,glob,top)**" if path == "." else f":(exclude,literal,top){path}"
        for path in excluded
    )]
    return scope, {"literal": not excluded}


def tracked_paths(repo, scope, options):
    return repo.paths("diff-files", "--name-only", "-z", "--ignore-submodules=none",
                      *scope, **options)


def untracked_paths(repo, scope, options):
    return repo.paths("ls-files", "--others", "--exclude-standard", "-z", *scope, **options)


def staged_paths(repo, scope, options):
    return tuple(os.fsdecode(path) for path in repo.diff(
        "--cached", "--name-only", "-z", *scope, **options
    ).split(b"\0") if path)


@dataclass(frozen=True)
class StagePlan:
    head: bytes
    index: bytes | None
    staged: bytes
    staged_paths: tuple[str, ...]
    units: tuple[Unit, ...]
    excluded: tuple[str, ...]

    @classmethod
    def capture(cls, repo, limit, excluded=()):
        repo.check_state()
        index = repo.index_bytes()
        head = repo.revision("HEAD")
        scope, options = scope_options(excluded)
        staged = repo.diff("--cached", "--patch", "--submodule=short", *scope, **options)
        paths = staged_paths(repo, scope, options)
        tracked = tracked_paths(repo, scope, options)
        untracked = untracked_paths(repo, scope, options)
        units = []
        try:
            for path in sorted(set(tracked)):
                units.extend(tracked_units(repo, path))
            for path in sorted(set(untracked)):
                units.append(untracked_unit(repo, path, limit))
        except OSError as exc:
            raise SmartError("Working-tree path changed or could not be read. Reanalyze.") from exc
        if index != repo.index_bytes() or head != repo.revision("HEAD"):
            raise SmartError("Repository changed during analysis. Reanalyze.")
        return cls(head, index, staged, paths, tuple(units), excluded)

    def context(self, seeds):
        return {
            "staged_diff": decode(self.staged),
            "starting_paths": seeds,
            "units": [{"id": unit.id, "path": unit.path, "kind": unit.kind,
                       "diff_or_content": decode(unit.preview)} for unit in self.units],
        }


def select_groups(response, units):
    available = {unit.id for unit in units}
    groups = {group["id"]: group for group in response["groups"]}
    selected = [unit for group in groups.values() for unit in group["units"]]
    if (len(groups) != len(response["groups"]) or "" in groups
            or (response["recommended"] and response["recommended"] not in groups)
            or len(set(selected)) != len(selected)
            or not set(selected + response["ambiguous"]) <= available):
        raise SmartError("AI response contains invalid groups or staging unit references.")
    for group in groups.values():
        dependencies = set(group["depends_on"])
        if not group["units"] or group["id"] in dependencies or not dependencies <= groups.keys():
            raise SmartError("AI response contains empty groups or invalid dependencies.")
    return groups


def selected_patch(units):
    by_path = defaultdict(list)
    for unit in units:
        if unit.patch:
            by_path[unit.path].append(unit)
    patches = []
    for members in by_path.values():
        first = members[0]
        if first.kind == "file":
            patches.append(first.patch)
            continue
        patches.append(first.header)
        offset = 0
        for unit in sorted(members, key=lambda unit: unit.position):
            match = HUNK.match(unit.patch)
            old_start = int(match[1])
            old_count = int(match[2] or b"1")
            new_count = int(match[3] or b"1")
            new_start = old_start + offset + (old_count == 0) - (new_count == 0)
            patches.append(f"@@ -{old_start},{old_count} +{new_start},{new_count} @@\n".encode()
                           + unit.patch[match.end():])
            offset += new_count - old_count
    return b"".join(patches)


@dataclass(frozen=True)
class StageResult:
    entries: bytes
    diff: bytes
    transformed: bool


def transformed_files(repo, entries, units, limit):
    new_by_path = {os.fsencode(unit.path): unit for unit in units if unit.kind == "new"}
    for entry in entries.rstrip(b"\0").split(b"\0"):
        metadata, _, path = entry.partition(b"\t")
        if path not in new_by_path:
            continue
        object_id = metadata.split()[1].decode()
        size = int(repo.git("cat-file", "-s", object_id))
        if size > limit or hashlib.sha256(repo.git("cat-file", "blob", object_id)).digest() != new_by_path[path].raw_digest:
            return True
    return False


def stage(repo, plan, ids, limit, *, capture_result=False):
    units = [unit for unit in plan.units if unit.id in ids]
    if not units or {unit.id for unit in units} != set(ids):
        raise SmartError("Select valid staging units first.")
    if StagePlan.capture(repo, limit, plan.excluded) != plan:
        raise SmartError("Repository changed since analysis. Reanalyze.")
    patch = selected_patch(units)
    with TemporaryDirectory(prefix="git-smart-index-", dir=repo.index.parent) as directory:
        index = Path(directory) / "index"
        if plan.index is not None:
            index.write_bytes(plan.index)
        if patch:
            try:
                repo.git("apply", "--cached", "--check", "--unidiff-zero",
                         "--whitespace=nowarn", "-", data=patch, index=index)
                repo.git("apply", "--cached", "--unidiff-zero",
                         "--whitespace=nowarn", "-", data=patch, index=index)
                repo.git("apply", "--cached", "--reverse", "--check", "--unidiff-zero",
                         "--whitespace=nowarn", "-", data=patch, index=index)
            except SmartError as exc:
                raise SmartError("Staging patch validation failed. No changes were staged.",
                                 code="invalid-patch", category="patch_validation") from exc
        for unit in units:
            if unit.kind == "new":
                repo.git("-c", "core.splitIndex=false", "add", "--", unit.path, index=index)
        original = repo.git("ls-files", "--stage", "-z")
        result = repo.git("ls-files", "--stage", "-z", index=index)
        changed = set(original.split(b"\0")) ^ set(result.split(b"\0"))
        actual = {os.fsdecode(entry.split(b"\t", 1)[1]) for entry in changed if entry}
        if actual != {unit.path for unit in units}:
            raise SmartError("Validated index contains unexpected changes.")
        prepared = None
        if capture_result:
            diff = repo.diff("--cached", "--patch", "--submodule=short", "--", index=index)
            prepared = StageResult(result, diff, transformed_files(repo, result, units, limit))
        lock = repo.index.with_name(repo.index.name + ".lock")
        try:
            fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
        except FileExistsError as exc:
            raise SmartError("Git index is locked. Reanalyze after the other operation finishes.") from exc
        try:
            with os.fdopen(fd, "wb") as stream:
                os.fchmod(stream.fileno(), stat.S_IMODE(repo.index.stat().st_mode)
                          if plan.index is not None else 0o644)
                stream.write(index.read_bytes())
                stream.flush()
                os.fsync(stream.fileno())
            if StagePlan.capture(repo, limit, plan.excluded) != plan:
                raise SmartError("Repository changed during staging. Reanalyze.")
            os.replace(lock, repo.index)
            return prepared
        except BaseException:
            lock.unlink(missing_ok=True)
            raise
