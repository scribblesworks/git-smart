"""Render batch plans and make local selections without executing Git changes."""

import os
from collections import Counter, defaultdict

from . import batch, commit, staging, ui
from .git import SmartError, decode
from .safety import safe_path

STATUS = {
    "review": "requires review", "blocked": "blocked", "dependency": "prerequisite skipped",
    "index": "existing staged changes need review", "limit": "commit limit reached",
    "skipped": "skipped by user", "eligible": "eligible",
}


class PlanView:
    def __init__(self, groups, snapshot, visible, *, withheld=None, excluded=(), ungrouped=(),
                 warnings=(), limit=6, display=None, unit_refs=None):
        self.groups, self.snapshot = groups, snapshot
        self.numbers = {group.id: number for number, group in enumerate(groups, 1)}
        self.number_width = len(str(len(groups))) + 2
        self.by_id = {group.id: group for group in groups}
        self.units = {unit.id: unit for unit in visible}
        self.by_reference = {ref: self.units[unit_id] for unit_id, ref in (unit_refs or {}).items()
                             if unit_id in self.units}
        self.totals = Counter(unit.path for unit in visible)
        self.withheld, self.excluded, self.ungrouped = withheld or {}, excluded, ungrouped
        self.warnings, self.limit = warnings, limit
        self.out = display or ui.Display()

    def files(self, group, compact):
        files = defaultdict(list)
        for key in group.units:
            files[self.units[key].path].append(self.units[key])
        # Keep index-only paths visible. A partially staged file can appear
        # here and among the selected working-tree hunks.
        staged = set(self.snapshot.staged_paths) if group.includes_staged else set()
        entries = []
        directories = defaultdict(list)
        for path in sorted(files.keys() | staged):
            units = files.get(path, [])
            suffix = ""
            if units and len(units) < self.totals[path]:
                suffix = f" ({len(units)} of {ui.count_label(self.totals[path], 'hunk')})"
            elif units and units[0].kind == "new":
                suffix = " (new)"
            elif units and b"\ndeleted file mode " in units[0].patch:
                suffix = " (deleted)"
            if path in staged:
                suffix += " (already staged)"
            directory = os.path.dirname(path)
            if directory and suffix in ("", " (new)"):
                directories[directory, suffix].append(path)
            entries.append((path, suffix))
        if compact and len(entries) > self.limit:
            collapsed = {path for paths in directories.values() if len(paths) >= 3 for path in paths}
            entries = [entry for entry in entries if entry[0] not in collapsed]
            for (directory, suffix), paths in directories.items():
                if len(paths) >= 3:
                    kind = "selected new file" if suffix else "selected file"
                    entries.append((directory + "/", f" ({ui.count_label(len(paths), kind)})"))
            entries.sort(key=lambda item: (not bool(item[1]), item[0]))
        return entries

    def file_list(self, group, *, compact=False, indent="    "):
        entries = self.files(group, compact)
        for path, suffix in entries[:self.limit] if compact else entries:
            self.out.text(ui.filename(path) + suffix, prefix=indent, role="file")
        if compact and len(entries) > self.limit:
            self.out.text(f"More paths available. Enter {self.numbers[group.id]} to inspect the complete list.",
                          prefix=indent, role="file")

    def dependencies(self, group, *, indent="    ", detail=False):
        for key in group.depends_on:
            target = self.by_id[key]
            description = target.message.splitlines()[0] if detail else target.description
            self.out.text(f"[{self.numbers[key]}] {description}",
                          prefix=indent if detail else indent + "Depends on ", role="dependency")

    def group_warnings(self, group, *, indent="    ", detail=False):
        for warning in group.warnings:
            self.out.warning(warning["severity"], warning["explanation"], indent=indent,
                             resolution=warning["resolution"] if detail else "")
            if detail:
                paths = {self.by_reference[ref].path for ref in warning["units"] if ref in self.by_reference}
                for path in sorted(paths):
                    self.out.text(ui.filename(path), prefix=indent + "  ", role="file")

    def plan(self, decisions, *, verbose=False, compact=True):
        out = self.out
        out.heading("Proposed commit plan", blank=True)
        out.text(ui.count_label(len(self.groups), "logical change group"))
        for group in self.groups:
            out.blank()
            number = f"[{self.numbers[group.id]}]"
            out.text(group.message.splitlines()[0], prefix=f"{number:<{self.number_width}} ",
                     indent=" " * (self.number_width + 1), role="subject", prefix_role="key")
            indent = " " * (self.number_width + 1)
            self.file_list(group, compact=compact and not verbose, indent=indent)
            status = decisions.get(group.id)
            if status in ("dependency", "index"):
                out.text(f"Deferred: {STATUS[status]}.", prefix=indent, role="dependency")
            if group.depends_on or group.warnings:
                out.blank()
            self.dependencies(group, indent=indent)
            self.group_warnings(group, indent=indent, detail=verbose)
        self.summary(decisions)

    def summary(self, decisions):
        out = self.out
        counts = Counter(decisions.values())
        out.heading("Plan summary", blank=True)
        out.blank()
        metrics = [("Eligible commits", counts["eligible"]), ("Requires review", counts["review"]),
                   ("Blocked", counts["blocked"] + counts["index"])]
        for label, size in (("Awaiting prerequisites", counts["dependency"]),
                            ("Beyond commit limit", counts["limit"]),
                            ("Excluded paths", len(self.excluded)), ("Withheld paths", len(self.withheld)),
                            ("Ungrouped paths", len(self.ungrouped))):
            if size:
                metrics.append((label, size))
        out.metrics(metrics)
        advisory = any(w["severity"] == "ADVISORY" for group in self.groups for w in group.warnings)
        if advisory or counts["review"]:
            out.blank()
        if advisory:
            out.text("Advisories do not prevent execution.")
        if counts["review"]:
            out.text("Groups requiring review remain unstaged unless explicitly approved.")
        if counts["blocked"] or counts["index"]:
            out.text("Blocked groups cannot be executed until the underlying issue is resolved.")
        if counts["dependency"]:
            out.text("A group cannot run until its prerequisites can run.")
        for warning in self.warnings:
            if warning["code"] != "withheld-content":
                out.warning(warning["severity"], warning["explanation"], resolution=warning["resolution"])
                if warning["code"] == "excluded-index":
                    for path in warning["units"]:
                        out.text(ui.filename(path), prefix="  ", role="file")
        if self.withheld:
            out.heading("Sensitive content withheld", blank=True)
            out.blank()
            for path, reason in self.withheld.items():
                explanation = ("matched a sensitive filename rule" if reason == "filename"
                               else "matched a possible credential pattern")
                out.text(f"{ui.filename(path)} ({explanation})", prefix="  ", role="file")
            out.blank()
            out.text("These paths were kept out of AI analysis and the commit plan. Inspect them locally. "
                     "Use --allow-sensitive only if you intend to authorize transmission.")
        for paths, label in ((self.excluded, "Excluded paths"), (self.ungrouped, "Ungrouped paths")):
            if paths:
                out.heading(label, blank=True)
                for path in sorted(paths):
                    out.text(ui.filename(path), prefix="  ", role="file")

    def detail(self, group, *, warnings_only=False):
        out = self.out
        out.heading(f"Group [{self.numbers[group.id]}]", blank=True)
        out.blank()
        out.text(group.message.splitlines()[0], role="subject")
        if not warnings_only:
            out.heading("Files", blank=True)
            out.blank()
            self.file_list(group, indent="  ")
            if group.depends_on:
                out.heading("Dependencies", blank=True)
                out.blank()
                self.dependencies(group, indent="  ", detail=True)
        if group.warnings:
            out.heading("Warnings", blank=True)
            out.blank()
            self.group_warnings(group, indent="  ", detail=True)
            if group.review:
                out.text("Approval applies to this group only. It does not authorize sending sensitive content.")

    def diff(self, repo, group):
        diff = self.snapshot.staged if group.includes_staged else b""
        units = [self.units[key] for key in group.units]
        diff += staging.selected_patch(units)
        additions = [f"{ui.filename(unit.path)}\n{decode(unit.preview)}" for unit in units if unit.kind == "new"]
        ui.pager(repo, safe_path("\n".join([decode(diff), *additions])))

    def hunks(self, group):
        self.out.heading("File and hunk details", blank=True)
        self.file_list(group, indent="  ")
        for key in group.units:
            unit = self.units[key]
            if unit.kind == "hunk":
                header = safe_path(decode(unit.patch).splitlines()[0])
                self.out.text(f"{ui.filename(unit.path)} {header}", prefix="  ", role="file")


def indices(numbers, size):
    if (not numbers or any(not n.isascii() or not n.isdecimal() or len(n) > 5 for n in numbers)):
        return None
    result = [int(n) - 1 for n in numbers]
    return result if len(set(result)) == len(result) and all(0 <= n < size for n in result) else None


def edit_message(repo, group):
    try:
        group.message = commit.validate_message(ui.edit(repo, group.message))
    except SmartError as exc:
        ui.Display().warning("REVIEW_REQUIRED", str(exc))


def group_menu(repo, view, group, approvals, skipped, *, warning_only=False):
    while True:
        view.detail(group, warnings_only=warning_only)
        actions = [("D", "View complete diff"), ("F", "View file and hunk details")]
        if group.warnings and not warning_only:
            actions.append(("W", "Review warnings"))
        actions.append(("E", "Edit commit message"))
        if group.review and not group.blocked and group.id not in approvals and group.id not in skipped:
            actions.append(("A", "Approve this group for execution"))
        actions.append(("U", "Restore group") if group.id in skipped else ("S", "Skip group"))
        actions.append(("B", "Return to plan"))
        view.out.actions(actions)
        answer = ui.ask("Selection [B]: ", "b").lower()
        if answer in ("b", "q"):
            return
        if answer == "d":
            view.diff(repo, group)
        elif answer == "f":
            view.hunks(group)
        elif answer == "w" and group.warnings:
            warning_only = True
        elif answer == "e":
            edit_message(repo, group)
        elif answer == "a" and any(key == "A" for key, _ in actions):
            if ui.ask("Approve this review-required group? [y/N]: ", "n").lower() == "y":
                approvals.add(group.id)
                view.out.text("Group approved.")
        elif answer == "s" and group.id not in skipped:
            skipped.add(group.id)
            approvals.discard(group.id)
            view.out.text("Group marked to skip.")
        elif answer == "u" and group.id in skipped:
            skipped.remove(group.id)
            view.out.text("Group restored to selection.")
        else:
            view.out.text("Choose one of the available actions.")


def main_menu(view, eligible):
    actions = []
    if eligible:
        actions.append(("A", f"Execute eligible commits ({eligible})"))
    actions.extend((("I", "Approve commits individually"), ("S", "Select and reorder groups")))
    if any(group.warnings for group in view.groups) or view.warnings:
        actions.append(("W", "Review warnings"))
    actions.extend((("D", "Inspect diff"), ("E", "Edit commit message"),
                    ("R", "Reanalyze changes"), ("Q", "Cancel")))
    view.out.actions(actions)
    view.out.text("Enter a group number to inspect it.")
    view.out.blank()


def approve(repo, groups, view, maximum):
    approvals, skipped = set(), set()
    selected = groups
    while True:
        decisions = batch.schedule(selected, approvals, bool(view.snapshot.staged), maximum, skipped)
        eligible = sum(status == "eligible" for status in decisions.values())
        main_menu(view, eligible)
        answer = ui.ask("Selection [Q]: ", "q").lower().split()
        action, *numbers = answer or ["q"]
        if action in ("q", "r") and not numbers:
            return action, set()
        if action == "a" and eligible and not numbers:
            return [group for group in selected if group.id not in skipped], approvals
        if action == "i" and not numbers:
            for group in selected:
                if group.blocked or group.id in skipped:
                    continue
                view.detail(group)
                while True:
                    view.out.actions((("Y", "Approve group"), ("E", "Edit commit message"),
                                      ("S", "Skip group"), ("B", "Return to plan")))
                    choice = ui.ask("Selection [S]: ", "s").lower()
                    if choice in ("b", "q"):
                        break
                    if choice == "e":
                        edit_message(repo, group)
                    elif choice in ("y", "s"):
                        if choice == "y":
                            approvals.add(group.id)
                        else:
                            skipped.add(group.id)
                            approvals.discard(group.id)
                        break
                    else:
                        view.out.text("Choose approve, edit, skip, or back.")
                if choice in ("b", "q"):
                    break
            continue
        if action == "w" and not numbers:
            view.out.heading("Warning review", blank=True)
            view.summary(decisions)
            warned = [group for group in groups if group.warnings]
            for group in warned:
                view.detail(group, warnings_only=True)
            value = ui.ask("Group number to review, or Enter to return: ", "b").split()
            if value == ["b"] or value == ["q"]:
                continue
            picked = indices(value, len(groups))
            if picked is not None and len(picked) == 1 and groups[picked[0]].warnings:
                group_menu(repo, view, groups[picked[0]], approvals, skipped, warning_only=True)
            else:
                view.out.text("Enter a displayed group number with warnings.")
            continue
        if action in ("d", "e", "s") and not numbers:
            prompt = ("Group numbers in execution order [B to return]: " if action == "s"
                      else "Group number [B to return]: ")
            numbers = ui.ask(prompt, "b").lower().split()
            if numbers in (["b"], ["q"]):
                continue
        if not numbers and action.isascii() and action.isdecimal():
            picked = indices([action], len(groups))
            if picked:
                group_menu(repo, view, groups[picked[0]], approvals, skipped)
                continue
        picked = indices(numbers, len(groups))
        if action in ("d", "e") and picked is not None:
            for index in picked:
                if action == "d":
                    view.diff(repo, groups[index])
                else:
                    edit_message(repo, groups[index])
            continue
        if action == "s" and picked is not None:
            reordered = [groups[index] for index in picked]
            prior = set()
            for group in reordered:
                if set(group.depends_on) - prior or (group.includes_staged and prior):
                    view.out.text("Select prerequisites first. Put the group with existing staged changes first.")
                    break
                prior.add(group.id)
            else:
                selected = reordered
                view.out.heading("Selected execution order", blank=True)
                for group in selected:
                    view.out.text(group.message.splitlines()[0], prefix=f"  [{view.numbers[group.id]}] ")
                continue
            continue
        view.out.text("Invalid selection. Choose an action or enter a displayed group number.")
