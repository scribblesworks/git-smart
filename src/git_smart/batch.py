"""Validate a batch schedule and reconcile it with fresh Git snapshots."""

import re
from collections import Counter, defaultdict
from dataclasses import dataclass

from . import commit, staging
from .git import SmartError, decode
from .safety import contains_secret, sensitive_path


@dataclass
class Group:
    id: str
    description: str
    units: tuple[str, ...]
    depends_on: tuple[str, ...]
    includes_staged: bool
    message: str
    warnings: list[dict]

    @property
    def review(self):
        return any(w["severity"] == "REVIEW_REQUIRED" for w in self.warnings)


def warning(code, severity, category, explanation, *, group="", units=(), resolution=""):
    return dict(code=code, severity=severity, category=category,
                groups=[group] if group else [], units=sorted(set(units)),
                explanation=explanation, resolution=resolution)


def prepare(response, units, has_staged):
    items = response["groups"]
    use_staged = [item["id"] for item in items if item["includes_staged"]]
    if len(use_staged) > 1 or (use_staged and not has_staged):
        raise SmartError("Batch plan has invalid assignments for the existing index.")
    available = {unit.id for unit in units}
    used = set()
    groups = {}
    for item in items:
        key = item["id"]
        ids = set(item["units"])
        if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", key) or key in groups
                or not ids <= available or ids & used or len(ids) != len(item["units"])
                or not (ids or item["includes_staged"])):
            raise SmartError("Batch plan has invalid groups or unit references.")
        used.update(ids)
        warnings = []
        for entry in item["warnings"]:
            if (not set(entry["units"]) <= ids
                    or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", entry["code"])):
                raise SmartError("Batch plan has invalid warning references.")
            entry = warning(**entry, group=key)
            if entry["category"] == "sensitive_content":
                entry["severity"] = "REVIEW_REQUIRED"
            if entry not in warnings:
                warnings.append(entry)
        groups[key] = Group(key, item["description"], tuple(item["units"]),
                            tuple(item["depends_on"]), item["includes_staged"],
                            commit.message(item["message"]), warnings)
    for group in groups.values():
        if not set(group.depends_on) <= groups.keys():
            raise SmartError("Batch plan references an unknown dependency.")
    first = use_staged[0] if use_staged else None
    if first and groups[first].depends_on:
        raise SmartError("The group using the existing index must run first.")
    remaining = list(groups)
    order = []
    if first:
        remaining.remove(first)
        order.append(first)
    while remaining:
        ready = next((key for key in remaining if set(groups[key].depends_on) <= set(order)), None)
        if ready is None:
            raise SmartError("Batch plan contains a dependency cycle.")
        remaining.remove(ready)
        order.append(ready)
    return [groups[key] for key in order], available - used


def filter_units(units, patterns):
    withheld = {
        unit.path for unit in units
        if sensitive_path(unit.path, patterns)
        or contains_secret(decode(unit.preview))
    }
    return tuple(unit for unit in units if unit.path not in withheld), withheld


def signature(unit):
    if unit.kind == "hunk":
        # Ignore hunk coordinates and function headings. Match the precise
        # removed/added lines and file header from the fresh Git diff.
        return unit.path, unit.kind, unit.header, unit.patch[staging.HUNK.match(unit.patch).end():]
    return unit.path, unit.kind, unit.id


def reconcile(remaining, snapshot):
    current = defaultdict(list)
    for unit in snapshot.units:
        current[signature(unit)].append(unit)
    if Counter(signature(unit) for unit in remaining.values()) != {
        key: len(units) for key, units in current.items()
    }:
        raise SmartError("Remaining working-tree changes differ from the plan. Reanalyze.")
    return {key: current[signature(unit)][0] for key, unit in remaining.items()
            if len(current[signature(unit)]) == 1}


def verify_commit(repo, previous, head, branch, entries):
    parents = repo.git("rev-list", "--parents", "-n", "1", head).split()
    expected = [head.encode(), *([previous] if previous else [])]
    tree = repo.git("ls-tree", "-r", "-z", head)
    tree_index = set()
    for entry in tree.split(b"\0"):
        if entry:
            metadata, path = entry.split(b"\t", 1)
            mode, _, object_id = metadata.split()
            tree_index.add(mode + b" " + object_id + b" 0\t" + path)
    if (parents != expected or repo.revision("HEAD") != head.encode()
            or repo.git("symbolic-ref", "-q", "HEAD", check=False) != branch
            or {entry for entry in entries.split(b"\0") if entry} != tree_index
            or repo.git("ls-files", "--stage", "-z") != entries):
        raise SmartError("Commit, branch or index differs from the approved state. Reanalyze.")
