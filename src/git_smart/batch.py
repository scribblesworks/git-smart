"""Validate a batch schedule and reconcile it with fresh Git snapshots."""

import re
from collections import Counter, defaultdict
from dataclasses import dataclass

from . import commit, staging, warning_policy
from .git import SmartError, decode
from .safety import contains_secret, safe_path, sensitive_change, sensitive_filename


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

    @property
    def blocked(self):
        return any(w["severity"] == "BLOCKING" for w in self.warnings)


def warning(code, severity, category, explanation, *, group="", units=(), resolution=""):
    return dict(code=code, severity=severity, category=category,
                groups=[group] if group else [], units=sorted(set(units)),
                explanation=explanation, resolution=resolution)


@dataclass(frozen=True)
class PlanIssue:
    code: str
    message: str
    groups: tuple[int, ...] = ()
    unit: str = ""

    def as_dict(self):
        return {"code": self.code, "groups": self.groups, "unit": self.unit, "message": self.message}

    def text(self):
        if not self.groups:
            return self.message
        label = "Group" if len(self.groups) == 1 else "Groups"
        return f"{label} {', '.join(map(str, self.groups))}: {self.message}"


@dataclass
class Validation:
    issues: list[PlanIssue]
    normalized: list[PlanIssue]
    groups: list[Group]
    ungrouped: set[str]


class UnitCatalog:
    def __init__(self, units, visible, excluded):
        self.references = {f"U{number:03}": unit for number, unit in enumerate(units, 1)}
        self.ids = {unit.id: key for key, unit in self.references.items()}
        visible_ids = {unit.id for unit in visible}
        self.visible = {key: unit for key, unit in self.references.items() if unit.id in visible_ids}
        counts = Counter(signature(unit) for unit in units)
        self.conflicts = {key for key, unit in self.visible.items() if counts[signature(unit)] > 1}
        self.excluded = excluded

    def reference_issue(self, key, group):
        if key in self.conflicts:
            return PlanIssue("conflicting-staging-units",
                             "Referenced hunk cannot be matched uniquely. Leave it ungrouped.",
                             (group,), key)
        if key in self.visible:
            return None
        if key in self.references:
            return PlanIssue("omitted-unit", "References a staging unit withheld from analysis.", (group,))
        if any(key == path or key.startswith(path + "/") for path in self.excluded):
            return PlanIssue("excluded-unit", "References an excluded path. Use only supplied unit IDs.", (group,))
        return PlanIssue("unknown-unit", "References an unknown staging unit. Use only supplied unit IDs.", (group,))


def prepare(response, catalog, has_staged, policy=None):
    items = response["groups"]
    issues, normalized = [], []
    positions = defaultdict(list)
    ownership = defaultdict(list)
    path_owners = defaultdict(set)
    for number, item in enumerate(items, 1):
        positions[item["id"]].append(number)
        for unit in dict.fromkeys(item["units"]):
            if unit in catalog.visible:
                ownership[unit].append(number)
                path_owners[catalog.visible[unit].path].add(number)
    for owners in positions.values():
        if len(owners) > 1:
            issues.append(PlanIssue("duplicate-group-id", "Share a group identifier. Assign unique IDs.",
                                    tuple(owners)))
    for unit, owners in ownership.items():
        if len(owners) > 1:
            issues.append(PlanIssue("duplicate-unit-assignment", "Assign the same staging unit to multiple groups.",
                                    tuple(owners), unit))

    for path, owners in path_owners.items():
        ancestor, _, _ = path.rpartition("/")
        while ancestor:
            parent_owners = path_owners.get(ancestor, set())
            if parent_owners and any(owners != {owner} for owner in parent_owners):
                issues.append(PlanIssue(
                    "conflicting-staging-paths",
                    "A file and changes below that path must be handled together or left for manual staging.",
                    tuple(sorted(owners | parent_owners)),
                ))
            ancestor, _, _ = ancestor.rpartition("/")

    staged = tuple(number for number, item in enumerate(items, 1) if item["includes_staged"])
    if len(staged) > 1 or (staged and not has_staged):
        issues.append(PlanIssue("invalid-staged-assignment",
                                "Only one first group may include an existing staged diff.", staged))
    groups = {}
    for number, item in enumerate(items, 1):
        key = item["id"]
        ids = tuple(dict.fromkeys(item["units"]))
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", key):
            issues.append(PlanIssue("invalid-group-id", "Use a short group ID with letters, digits, _ or -.", (number,)))
        if not (ids or item["includes_staged"]):
            issues.append(PlanIssue("empty-group", "Has no units or existing staged changes.", (number,)))
        if len(ids) != len(item["units"]):
            normalized.append(PlanIssue("duplicate-unit-in-group", "Collapsed identical references within this group.",
                                        (number,)))
        for unit in ids:
            problem = catalog.reference_issue(unit, number)
            if problem and problem not in issues:
                issues.append(problem)
        warnings = []
        for entry in item["warnings"]:
            for unit in entry["units"]:
                problem = catalog.reference_issue(unit, number)
                if problem and problem not in issues:
                    issues.append(problem)
            if (not set(entry["units"]) <= set(ids)
                    or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", entry["code"])):
                issues.append(PlanIssue("invalid-warning-reference",
                                        "Warning codes and referenced units must belong to this group.", (number,)))
            explanation = " ".join(entry["explanation"].split())
            if not explanation or len(explanation) > 320 or not any(char.isalnum() for char in explanation):
                issues.append(PlanIssue("invalid-warning-explanation",
                                        "Provide a specific warning explanation up to 320 characters.", (number,)))
                continue
            category = entry["category"]
            if contains_secret(explanation) or contains_secret(entry["resolution"]):
                category = "sensitive_content"
            if category in ("behavioral_risk", "operational_concern"):
                restatements = (item["description"], item["message"]["subject"])
                if explanation.casefold().rstrip(".") in {
                    " ".join(text.split()).casefold().rstrip(".") for text in restatements
                }:
                    continue
            entry = warning(**{**entry, "category": category, "explanation": safe_path(explanation),
                               "resolution": safe_path(entry["resolution"]),
                               "severity": warning_policy.severity(category, policy or {})}, group=key)
            if category == "sensitive_content":
                # The model may repeat a value the heuristic does not recognize.
                entry["explanation"] = "Analysis flagged a possible credential in this group."
                entry["resolution"] = "Inspect the affected changes locally before approving this group."
            if entry not in warnings:
                warnings.append(entry)
        for dependency in dict.fromkeys(item["depends_on"]):
            if len(positions.get(dependency, ())) != 1:
                issues.append(PlanIssue("invalid-dependency",
                                        "A prerequisite must identify one existing group.", (number,)))
        if item["includes_staged"] and item["depends_on"]:
            issues.append(PlanIssue("staged-group-dependency",
                                    "The group using the existing index must run first.", (number,)))
        try:
            message = commit.message(item["message"])
        except SmartError:
            issues.append(PlanIssue("invalid-commit-message", "Supply a valid Conventional Commit message.", (number,)))
            message = ""
        groups[key] = Group(key, item["description"],
                            tuple(catalog.visible[unit].id for unit in ids if unit in catalog.visible),
                            tuple(item["depends_on"]), item["includes_staged"], message, warnings)
    if issues:
        return Validation(list(dict.fromkeys(issues)), normalized, [], set())
    first = items[staged[0] - 1]["id"] if staged else None
    remaining = list(groups)
    order = []
    done = set()
    if first:
        remaining.remove(first)
        order.append(first)
        done.add(first)
    while remaining:
        ready = next((key for key in remaining if set(groups[key].depends_on) <= done), None)
        if ready is None:
            blocked = tuple(positions[key][0] for key in remaining)
            issues.append(PlanIssue("dependency-cycle", "A dependency cycle prevents an execution order.", blocked))
            return Validation(issues, normalized, [], set())
        remaining.remove(ready)
        order.append(ready)
        done.add(ready)
    ungrouped = {unit.id for ref, unit in catalog.visible.items() if ref not in ownership}
    return Validation([], normalized, [groups[key] for key in order], ungrouped)


def filter_units(units, patterns):
    withheld = {}
    for unit in units:
        if contains_secret(unit.path) or sensitive_change(unit.path, decode(unit.preview), env_examples=True):
            withheld[unit.path] = "pattern"
        elif sensitive_filename(unit.path, patterns, env_examples=True):
            withheld.setdefault(unit.path, "filename")
    return tuple(unit for unit in units if unit.path not in withheld), withheld


def schedule(groups, approved, has_staged, maximum, skipped=()):
    """Calculate eligibility in the proposed order, before any Git operation."""
    decisions = {}
    eligible = set()
    for group in groups:
        if group.id in skipped:
            status = "skipped"
        elif group.blocked:
            status = "blocked"
        elif group.review and group.id not in approved:
            status = "review"
        elif set(group.depends_on) - eligible:
            status = "dependency"
        elif has_staged and not group.includes_staged:
            status = "index"
        elif maximum is not None and len(eligible) >= maximum:
            status = "limit"
        else:
            status = "eligible"
            eligible.add(group.id)
            has_staged = False
        decisions[group.id] = status
    return decisions


def plan_decisions(groups, selected, approved, has_staged, maximum, skipped):
    chosen = schedule(selected, approved, has_staged, maximum, skipped)
    return {group.id: "skipped" if group.id in skipped else chosen.get(group.id, "unselected")
            for group in groups}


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
