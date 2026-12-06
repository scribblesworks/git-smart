"""Durable batch checkpoints and conservative Git history reconciliation."""

from collections import defaultdict
from copy import deepcopy
from types import SimpleNamespace

from . import batch, commit, session
from .git import SmartError, decode


def unit_digest(unit):
    return session.digest([value.hex() if isinstance(value, bytes) else value
                           for value in batch.signature(unit)])


def repository_state(repo, branch, snapshot):
    return {
        "head": snapshot.head.hex(), "branch": branch.hex(),
        "index": session.checksum(repo.git("ls-files", "--stage", "-v", "-z")),
        "staged": session.checksum(snapshot.staged),
        "units": sorted(unit.id for unit in snapshot.units),
    }


def match_units(expected, snapshot):
    candidates = defaultdict(list)
    for unit in snapshot.units:
        candidates[unit_digest(unit)].append(unit)
    if sorted(expected.values()) != sorted(unit_digest(unit) for unit in snapshot.units):
        raise SmartError("Remaining working-tree changes differ from the execution checkpoint.")
    return {key: candidates[stamp][0] for key, stamp in expected.items() if len(candidates[stamp]) == 1}


def catalog(record, excluded):
    result = batch.UnitCatalog((), (), excluded)
    for ref, entry in record["catalog"].items():
        unit = SimpleNamespace(id=entry["id"], path=entry["path"])
        result.references[ref] = unit
        result.visible[ref] = unit
        result.ids[unit.id] = ref
    return result


class Journal:
    def __init__(self, store, record):
        self.store = store
        self.record = record
        self.data = deepcopy(record.get("execution"))

    def write(self):
        updated = {**self.record, "execution": deepcopy(self.data)}
        self.store.save(updated, self.record)
        self.record = updated

    def begin(self, repo, branch, snapshot, runnable, items, publication):
        self.data = {
            "phase": "ready", "current": None, "results": deepcopy(items),
            "queue": [group.id for group in runnable],
            "remaining": {unit.id: unit_digest(unit) for unit in snapshot.units},
            "expected": repository_state(repo, branch, snapshot),
            "publication": publication,
        }
        self.write()

    def staging(self, group):
        self.data.update(phase="staging", current=group.id, failure=None)
        self.write()

    def committing(self, repo, branch, snapshot, group, entries, message):
        self.data.update(phase="commit", current=group.id, failure=None,
                         expected=repository_state(repo, branch, snapshot),
                         entries=session.checksum(entries), message=message)
        for key in group.units:
            self.data["remaining"].pop(key)
        self.write()

    def committed(self, repo, branch, snapshot, key, head, message):
        self.data["results"][key] = {"id": key, "status": "committed", "commit": head, "message": message}
        self.data.update(phase="ready", current=None, failure=None,
                         expected=repository_state(repo, branch, snapshot))
        self.data.pop("message", None)
        self.write()

    def failed(self, operation, repo):
        current = self.data.get("current")
        if current and self.data["results"][current]["status"] != "committed":
            self.data["results"][current]["status"] = "failed"
        self.data["failure"] = {
            "operation": operation, "head": repo.revision("HEAD").hex(),
            "index": session.checksum(repo.index_bytes()),
            "staged": bool(repo.diff("--cached", "--name-only", check=False)),
        }
        self.write()

    def validate_history(self, repo, starting_head, snapshot):
        parent = bytes.fromhex(starting_head)
        prefix_complete = True
        for key in self.data["queue"]:
            entry = self.data["results"][key]
            if entry["status"] != "committed":
                prefix_complete = False
                continue
            head = entry["commit"].encode()
            if not prefix_complete or len(head) not in (40, 64) or not all(
                    digit in b"0123456789abcdef" for digit in head):
                raise SmartError("Completed groups are not a valid prefix of the saved execution.")
            parents = repo.git("rev-list", "--parents", "-n", "1", head.decode()).split()
            if parents != [head, *([parent] if parent else [])]:
                raise SmartError("Completed commits do not match Git history.")
            parent = head
        if parent != snapshot.head:
            raise SmartError("HEAD differs from the last verified commit.")

    def reconcile(self, repo, branch, snapshot):
        actual = repository_state(repo, branch, snapshot)
        expected = self.data["expected"]
        if actual == expected:
            return match_units(self.data["remaining"], snapshot), False
        if self.data["phase"] == "commit" and actual["branch"] == expected["branch"] and (
                actual["head"] != expected["head"] and not snapshot.staged):
            entries = repo.git("ls-files", "--stage", "-z")
            head = snapshot.head.decode()
            if actual["units"] != expected["units"]:
                raise SmartError("Working-tree changes differ from the pending commit checkpoint.")
            if not head or session.checksum(entries) != self.data["entries"] or actual["index"] != expected["index"]:
                raise SmartError("HEAD or the index differs from the pending commit checkpoint.")
            batch.verify_commit(repo, bytes.fromhex(expected["head"]), head, branch, entries)
            message = decode(repo.git("log", "-1", "--format=%B")).strip() + "\n"
            if commit.validate_message(message) != self.data["message"]:
                raise SmartError("The new commit message differs from the pending checkpoint. Review it manually.")
            matched = match_units(self.data["remaining"], snapshot)
            key = self.data["current"]
            self.data["results"][key] = {"id": key, "status": "committed", "commit": head, "message": message}
            self.data.update(phase="ready", current=None, failure=None, expected=actual)
            self.data.pop("message", None)
            return matched, True
        if actual["branch"] != expected["branch"] or actual["head"] != expected["head"]:
            raise SmartError("Branch or HEAD changed since the execution checkpoint.")
        if actual["index"] != expected["index"] or actual["staged"] != expected["staged"]:
            raise SmartError("The index changed since the execution checkpoint. Review staged changes before reanalyzing.")
        raise SmartError("Working-tree changes differ from the execution checkpoint.")
