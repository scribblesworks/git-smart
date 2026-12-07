"""Private, worktree-local drafts. Git remains the source of executable changes."""

import fcntl
import hashlib
import json
import os
import stat
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import commit
from .git import SmartError, decode
from .safety import contains_secret

VERSION = 2
LIMIT = 2_000_000
NAME = "git-smart-session.json"
CACHE = "git-smart-plan-cache.json"


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True).encode()).hexdigest()


def checksum(value):
    return None if value is None else hashlib.sha256(value).hexdigest()


def material(store, config, policy, schema, prompt):
    return digest([VERSION, str(store.path), store.identity, config[2:], policy, schema, prompt])


def fingerprint(branch, snapshot, context, settings):
    return {
        "material": settings, "branch": branch.hex(), "head": snapshot.head.hex(),
        "index": checksum(snapshot.index), "staged": checksum(snapshot.staged),
        "worktree": digest([[unit.id for unit in snapshot.units], context]),
    }


def changed(saved, current):
    if not isinstance(saved, dict):
        return "Saved session fingerprint is invalid."
    for key, description in (("material", "Material planning settings or worktree identity changed."),
                             ("branch", "The checked-out branch changed."), ("head", "HEAD changed."),
                             ("index", "The index changed."), ("staged", "Staged changes differ."),
                             ("worktree", "Working-tree changes differ.")):
        if saved.get(key) != current[key]:
            return description
    return ""


class Store:
    def __init__(self, repo, name=NAME, *, validator=None):
        directory = Path(decode(repo.git("rev-parse", "--absolute-git-dir")).removesuffix("\n")).resolve()
        self.path = directory / name
        self.identity = (str(repo.root.resolve()), str(repo.index.resolve()))
        self._held = False
        self.validator = validator

    @contextmanager
    def locked(self):
        if self._held:
            yield
            return
        # A directory flock coordinates Git Smart processes without a second
        # persistent file. Native Git still uses its own index lock.
        fd = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise SmartError("Another Git Smart execution owns this worktree session.") from exc
            self._held = True
            yield
        finally:
            self._held = False
            os.close(fd)

    def read(self):
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise SmartError("Could not open the saved session safely. Use git sm session clear.") from exc
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise SmartError("Saved sessions must be private regular files owned by the current user.")
            blob = stream.read(LIMIT + 1)
        try:
            if len(blob) > LIMIT:
                raise ValueError
            record = json.loads(blob)
            if self.validator is not None:
                if not self.validator(record) or contains_secret(record):
                    raise ValueError
                return record
            if (not isinstance(record, dict) or record.get("version") != VERSION
                    or not isinstance(record.get("excluded"), list)
                    or any(not isinstance(path, str) for path in record["excluded"])
                    or not isinstance(record.get("saved_at"), str)
                    or not isinstance(record.get("options"), dict)
                    or not {"backend", "model", "effort", "maximum"} <= record["options"].keys()
                    or not isinstance(record.get("state"), dict)
                    or ("execution" in record and not isinstance(record["execution"], dict))
                    or contains_secret(record)):
                raise ValueError
            datetime.fromisoformat(record["saved_at"])
            return record
        except (UnicodeError, ValueError, RecursionError) as exc:
            raise SmartError("Saved session has an invalid or unsupported format. Use git sm session clear.") from exc

    def read_checked(self):
        try:
            return self.read()
        except SmartError:
            with self.locked():
                try:
                    return self.read()
                except SmartError as exc:
                    info = self.path.lstat()
                    if info.st_uid != os.getuid() or not (stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)):
                        raise
                    self.path.unlink()
                    self.sync_directory()
                    raise SmartError("Invalid saved metadata was removed. Reanalyze to create a new plan.") from exc

    def save(self, record, previous):
        if contains_secret(record):
            raise SmartError("This plan may contain sensitive content and cannot be saved.")
        data = json.dumps(record, ensure_ascii=True).encode()
        if len(data) > LIMIT:
            raise SmartError("The plan exceeds the saved session size limit.")
        with self.locked():
            if self.read() != previous:
                raise SmartError("A saved session already exists or changed. Resume or clear it first.")
            with NamedTemporaryFile(dir=self.path.parent, prefix=".git-smart-session-", delete=False) as file:
                temporary = Path(file.name)
                try:
                    file.write(data)
                    file.flush()
                    os.fsync(file.fileno())
                    os.replace(temporary, self.path)
                    self.sync_directory()
                finally:
                    temporary.unlink(missing_ok=True)

    def sync_directory(self):
        fd = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def consume(self, expected):
        with self.locked():
            if self.read() != expected:
                raise SmartError("The saved session changed after review. Resume it again.")
            self.path.unlink()
            self.sync_directory()

    def remove_cache(self):
        with self.locked():
            path = self.path.with_name(CACHE)
            try:
                path.unlink()
            except OSError:
                return
            self.sync_directory()

    def clear(self):
        with self.locked():
            removed = False
            paths = (self.path, self.path.with_name(CACHE)) if self.path.name == NAME else (self.path,)
            for path in paths:
                try:
                    path.unlink()
                    removed = True
                except FileNotFoundError:
                    pass
            if removed:
                self.sync_directory()
            return removed


def approval(group, state):
    return digest([state, asdict(group)])


def plan_record(response, state, excluded, options):
    plan = {**response, "groups": [{**item, "reasoning": ""} for item in response["groups"]]}
    return {"version": VERSION, "saved_at": datetime.now(timezone.utc).isoformat(),
            "state": state, "excluded": list(excluded), "plan": plan, "options": options}


def record(groups, response, selection, skipped, approved, original, state, excluded, options, *, explicit):
    return {
        **plan_record(response, state, excluded, options),
        "selection": [group.id for group in selection], "skipped": sorted(skipped),
        "approvals": {group.id: original[group.id][1] for group in groups
                      if group.id in approved and not group.blocked},
        "execution_approvals": {group.id: original[group.id][1] for group in groups
                                if group.id in explicit and not group.blocked},
        "edits": {group.id: group.message for group in groups if group.message != original[group.id][0]},
    }


def restore(record, groups, original, *, executing=False):
    by_id = {group.id: group for group in groups}
    try:
        selection, skipped = record["selection"], record["skipped"]
        approvals, edits = record["approvals"], record["edits"]
        explicit = record.get("execution_approvals", approvals)
        if (not isinstance(selection, list) or not selection or not isinstance(skipped, list)
                or not isinstance(approvals, dict) or not isinstance(explicit, dict) or not isinstance(edits, dict)):
            raise ValueError
        if (len(set(selection)) != len(selection) or len(set(skipped)) != len(skipped)
                or not (set(selection) | set(skipped) | approvals.keys() | explicit.keys() | edits.keys()) <= by_id.keys()
                or (approvals.keys() | explicit.keys()) & set(skipped)):
            raise ValueError
        selected = [by_id[key] for key in selection]
        prior = set()
        for group in selected:
            if not executing and (set(group.depends_on) - prior or (group.includes_staged and prior)):
                raise ValueError
            prior.add(group.id)
        for stamps in (approvals, explicit):
            for key, stamp in stamps.items():
                if by_id[key].blocked or stamp != original[key][1]:
                    raise ValueError
        if any(by_id[key].review and key not in approvals for key in explicit):
            raise ValueError
        for key, message in edits.items():
            if not isinstance(message, str):
                raise ValueError
            by_id[key].message = commit.validate_message(message)
        return selected, set(skipped), set(approvals), set(explicit)
    except (KeyError, TypeError, ValueError, SmartError) as exc:
        raise SmartError("Saved review decisions are invalid. Clear the session and reanalyze.") from exc
